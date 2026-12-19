"""sqlite-vec vector store — single .db file, iCloud-safe."""

from __future__ import annotations

import json
import re
import sqlite3
import struct
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import sqlite_vec

from obsidian_search.models import Chunk, SourceType


def _pack(v: np.ndarray) -> bytes:
    arr = v.astype(np.float32).flatten()
    return struct.pack(f"{len(arr)}f", *arr)


#: Words too common to help a keyword match; BM25 discounts them anyway, but
#: dropping them keeps a long question from matching every chunk.
_STOPWORD_TEXT = """
    a an and are as at be but by can did do does for from had has have how i if
    in into is it its me my of on or our so than that the their them then there
    these they this to was we were what when where which who why will with would
    you your about after all also any been before being both could each few more
    most other same should some such only own very just over under again further
    once here
"""
_STOPWORDS = frozenset(_STOPWORD_TEXT.split())


@dataclass(frozen=True)
class Filters:
    """What a search may return: kinds, tags, a folder, a range of note dates.

    Folder and dates are compared as text: ``path_prefix`` against the stored
    path, and ISO dates against each chunk's ``note_date``.
    """

    source_types: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    path_prefix: str | None = None
    date_from: str | None = None
    date_to: str | None = None

    @property
    def active(self) -> bool:
        return bool(
            self.source_types or self.tags or self.path_prefix or self.date_from or self.date_to
        )

    def admits(self, source_type: str, file_path: str, meta: dict[str, Any]) -> bool:
        if self.source_types and source_type not in self.source_types:
            return False
        if self.tags and not any(t in meta.get("tags", []) for t in self.tags):
            return False
        if self.path_prefix and not file_path.startswith(self.path_prefix):
            return False
        date = str(meta.get("note_date") or "")
        if self.date_from and (not date or date < self.date_from):
            return False
        return not (self.date_to and (not date or date > self.date_to))


def _filters(
    source_types: list[str] | None,
    tags: list[str] | None,
    path_prefix: str | None,
    date_from: str | None,
    date_to: str | None,
) -> Filters:
    return Filters(tuple(source_types or ()), tuple(tags or ()), path_prefix, date_from, date_to)


def fts_query(text: str) -> str | None:
    """A full-text query matching any meaningful word of *text*, or None if none.

    Each word is quoted, so punctuation and FTS operators in a user's question
    are taken literally instead of as query syntax.
    """
    words = dict.fromkeys(
        w for w in re.findall(r"\w+", text.lower()) if len(w) > 1 and w not in _STOPWORDS
    )
    return " OR ".join(f'"{w}"' for w in words) or None


class VectorStore:
    """SQLite-backed vector store.

    The connection is shared across threads (``check_same_thread=False``) because
    MCP tool calls, the watcher's debounce timers, and its startup reconciliation
    all write through the same instance.  A single connection has one transaction
    slot, so every write is serialised through ``_write_lock``; without it,
    concurrent ``BEGIN IMMEDIATE`` calls raise "cannot start a transaction within
    a transaction" and a loser's ``rollback()`` discards the winner's work.

    Reads deliberately do not take the lock — they are safe on a shared
    connection and must not block behind a long reindex batch.
    """

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: sqlite3.Connection | None = None
        self._dims: int | None = None
        self._write_lock = threading.RLock()

    # ── Connection ────────────────────────────────────────────────────────────

    def _conn_(self) -> sqlite3.Connection:
        if self._conn is None:
            with self._write_lock:
                # Re-check under the lock: two threads can race the outer test.
                if self._conn is None:
                    self.db_path.parent.mkdir(parents=True, exist_ok=True)
                    conn = sqlite3.connect(self.db_path, check_same_thread=False)
                    conn.row_factory = sqlite3.Row
                    conn.enable_load_extension(True)
                    sqlite_vec.load(conn)
                    conn.enable_load_extension(False)
                    # Rollback journal, not WAL. The DB lives inside an
                    # iCloud-synced vault, and WAL keeps a -wal sidecar that
                    # iCloud can upload out of step with the .db, producing a
                    # torn database on another Mac. DELETE mode removes its
                    # journal at the end of every transaction, so at rest there
                    # is exactly one file to sync.
                    conn.execute("PRAGMA journal_mode=DELETE")
                    # INSERT OR REPLACE deletes the row it replaces; without
                    # this, that delete skips the trigger that keeps the
                    # keyword index in step, leaving stale entries behind.
                    conn.execute("PRAGMA recursive_triggers=ON")
                    # FULL, not NORMAL: in rollback-journal mode NORMAL skips
                    # the commit fsync, which is the case that corrupts.
                    conn.execute("PRAGMA synchronous=FULL")
                    # The API and MCP processes can both hold the DB open, so a
                    # writer must wait for the other's transaction rather than
                    # failing immediately with "database is locked".
                    conn.execute("PRAGMA busy_timeout=10000")
                    self._conn = conn
        return self._conn

    @contextmanager
    def _write_txn(self) -> Iterator[sqlite3.Connection]:
        """Hold the write lock for one IMMEDIATE transaction; commit or roll back.

        Stamps ``last_indexed_at`` on the way out, so the recorded time is when
        the index actually changed.
        """
        with self._write_lock:
            conn = self._conn_()
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.rollback()
                raise
            conn.execute(
                "INSERT OR REPLACE INTO metadata(key, value) VALUES('last_indexed_at', ?)",
                (repr(time.time()),),
            )
            conn.commit()

    # ── Schema ────────────────────────────────────────────────────────────────

    def initialize(
        self,
        dims: int,
        profile: str | None = None,
        legacy_profile: str | None = None,
    ) -> None:
        """Create the schema and verify the index matches the current embedder.

        Args:
            dims: Vector dimensionality of the current embedding model.
            profile: Identity of the embedder (model plus task-prefix
                convention). Stored on first use and compared on every later
                open, so changing either invalidates the index loudly instead
                of silently mixing incompatible vectors.
            legacy_profile: What a populated index carrying no recorded profile
                must contain, given how older versions embedded. Without this,
                an index predating profile tracking passes unchecked — which is
                exactly the population that needs rebuilding.
        """
        self._dims = dims
        with self._write_lock:
            conn = self._conn_()
            self._create_schema(conn, dims, profile, legacy_profile)

    def _create_schema(
        self,
        conn: sqlite3.Connection,
        dims: int,
        profile: str | None = None,
        legacy_profile: str | None = None,
    ) -> None:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS chunks (
                id            TEXT PRIMARY KEY,
                source_type   TEXT NOT NULL,
                file_path     TEXT NOT NULL,
                url           TEXT,
                header_path   TEXT,
                content       TEXT NOT NULL,
                mtime         REAL NOT NULL,
                chunk_index   INTEGER NOT NULL,
                metadata_json TEXT DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_chunks_file_path ON chunks(file_path);
            CREATE INDEX IF NOT EXISTS idx_chunks_mtime     ON chunks(mtime);
            CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT);
        """)

        stored = conn.execute("SELECT value FROM metadata WHERE key = 'embedding_dims'").fetchone()
        if stored is not None and int(stored[0]) != dims:
            raise RuntimeError(
                f"Embedding dimension mismatch: DB was built with {stored[0]}-dim vectors "
                f"but current model produces {dims}-dim vectors. "
                f"Delete {self.db_path} to rebuild the index."
            )

        conn.execute(
            f"""CREATE VIRTUAL TABLE IF NOT EXISTS chunk_embeddings USING vec0(
                    chunk_id  TEXT PRIMARY KEY,
                    embedding FLOAT[{dims}]
                )"""
        )
        conn.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES('embedding_dims', ?)",
            (str(dims),),
        )
        self._create_keyword_index(conn)

        if profile is not None:
            row = conn.execute(
                "SELECT value FROM metadata WHERE key = 'embedding_profile'"
            ).fetchone()
            stored_profile: str | None = row[0] if row is not None else None
            has_chunks = conn.execute("SELECT 1 FROM chunks LIMIT 1").fetchone() is not None

            if has_chunks:
                # An index with no recorded profile predates profile tracking.
                # Fall back to what such an index must contain rather than
                # waving it through — that silently queries stale vectors.
                effective = stored_profile if stored_profile is not None else legacy_profile
                if effective is not None and effective != profile:
                    provenance = (
                        "the index was built with"
                        if stored_profile is not None
                        else "the index records no profile, and one built by an earlier "
                        "version would contain"
                    )
                    raise RuntimeError(
                        f"Embedding profile mismatch: {provenance} {effective!r} "
                        f"but this process uses {profile!r}. Queries and stored "
                        f"vectors would not be comparable, so results would be "
                        f"quietly wrong rather than obviously broken. "
                        f"Delete {self.db_path} to rebuild the index."
                    )

            conn.execute(
                "INSERT OR REPLACE INTO metadata(key, value) VALUES('embedding_profile', ?)",
                (profile,),
            )

        conn.commit()

    @staticmethod
    def _create_keyword_index(conn: sqlite3.Connection) -> None:
        """A full-text (BM25) index over chunk text, kept in step by triggers.

        It catches what a small embedding model blurs: names, acronyms, ticket
        numbers, exact phrases. It reads the text from the chunks table itself
        (external content), so the only extra storage is the index.
        """
        existed = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chunks_fts'"
        ).fetchone()
        conn.executescript(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                content, content='chunks', content_rowid='rowid',
                tokenize='porter unicode61 remove_diacritics 2'
            );
            CREATE TRIGGER IF NOT EXISTS chunks_fts_insert AFTER INSERT ON chunks BEGIN
                INSERT INTO chunks_fts(rowid, content) VALUES (new.rowid, new.content);
            END;
            CREATE TRIGGER IF NOT EXISTS chunks_fts_delete AFTER DELETE ON chunks BEGIN
                INSERT INTO chunks_fts(chunks_fts, rowid, content)
                VALUES ('delete', old.rowid, old.content);
            END;
            CREATE TRIGGER IF NOT EXISTS chunks_fts_update AFTER UPDATE ON chunks BEGIN
                INSERT INTO chunks_fts(chunks_fts, rowid, content)
                VALUES ('delete', old.rowid, old.content);
                INSERT INTO chunks_fts(rowid, content) VALUES (new.rowid, new.content);
            END;
            """
        )
        if not existed:  # an index built before keyword search: fill it once
            conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('rebuild')")

    # ── Write ─────────────────────────────────────────────────────────────────

    def upsert_chunks(self, chunks: list[Chunk], embeddings: np.ndarray) -> None:
        if not chunks:
            return
        with self._write_txn() as conn:
            for chunk, vec in zip(chunks, embeddings, strict=True):
                conn.execute(
                    """INSERT OR REPLACE INTO chunks
                       (id, source_type, file_path, url, header_path,
                        content, mtime, chunk_index, metadata_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        chunk.id,
                        str(chunk.source_type),
                        chunk.file_path,
                        chunk.url,
                        chunk.header_path,
                        chunk.content,
                        chunk.mtime,
                        chunk.chunk_index,
                        json.dumps(chunk.metadata, default=str),
                    ),
                )
                # sqlite-vec virtual tables don't support INSERT OR REPLACE;
                # delete the old row first, then insert.
                conn.execute("DELETE FROM chunk_embeddings WHERE chunk_id = ?", (chunk.id,))
                conn.execute(
                    "INSERT INTO chunk_embeddings (chunk_id, embedding) VALUES (?, ?)",
                    (chunk.id, _pack(vec)),
                )

    def delete_by_file(self, file_path: str) -> int:
        with self._write_txn() as conn:
            ids = [
                r[0]
                for r in conn.execute(
                    "SELECT id FROM chunks WHERE file_path = ?", (file_path,)
                ).fetchall()
            ]
            if not ids:
                return 0
            placeholders = ",".join("?" * len(ids))
            conn.execute(f"DELETE FROM chunk_embeddings WHERE chunk_id IN ({placeholders})", ids)
            conn.execute("DELETE FROM chunks WHERE file_path = ?", (file_path,))
        return len(ids)

    # ── Read ──────────────────────────────────────────────────────────────────

    def list_files(self) -> list[str]:
        """Return distinct file paths for all vault files (markdown and PDF) in the index."""
        cur = self._conn_().execute(
            "SELECT DISTINCT file_path FROM chunks WHERE source_type != 'web'"
        )
        return [row[0] for row in cur]

    def chunk_texts(self) -> list[str]:
        """Every stored chunk's text, in no particular order (used by the evaluation)."""
        return [row[0] for row in self._conn_().execute("SELECT content FROM chunks")]

    def list_documents(self, source_type: str | None = None) -> list[dict[str, Any]]:
        """One row per indexed document, with chunk count and newest mtime.

        Lives here rather than in the MCP layer, which used to hold the private
        connection and write this SQL itself — the shortest path to the next
        concurrency bug.
        """
        sql = """
            SELECT file_path, source_type, COUNT(*) AS chunk_count,
                   MAX(mtime) AS last_mtime
            FROM chunks
            {where}
            GROUP BY file_path, source_type
            ORDER BY file_path
        """
        params: tuple[str, ...] = ()
        if source_type:
            sql = sql.format(where="WHERE source_type = ?")
            params = (source_type,)
        else:
            sql = sql.format(where="")

        return [
            {
                "file_path": row["file_path"],
                "source_type": row["source_type"],
                "chunk_count": row["chunk_count"],
                "last_mtime": row["last_mtime"],
            }
            for row in self._conn_().execute(sql, params)
        ]

    def get_mtime(self, file_path: str) -> float | None:
        row = (
            self._conn_()
            .execute("SELECT MAX(mtime) FROM chunks WHERE file_path = ?", (file_path,))
            .fetchone()
        )
        return float(row[0]) if row and row[0] is not None else None

    def search(
        self,
        query_vector: np.ndarray,
        top_k: int = 50,
        source_types: list[str] | None = None,
        tags: list[str] | None = None,
        path_prefix: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> list[tuple[Chunk, float]]:
        """Return the *top_k* nearest chunks matching the filters, closest first.

        sqlite-vec applies its ``k`` inside the ANN index, before we can see
        source type or tags, so filtering can only happen after retrieval. A
        fixed candidate count therefore under-returns whenever the filtered
        subset is rare: ask for PDFs when the 250 nearest chunks are all
        markdown and you get nothing, even with a vault full of matching PDFs.

        When filters are present we widen ``k`` until either enough survive or
        the whole table has been considered, so a filtered search returns what
        it should — at the cost of extra passes for a narrow filter.
        """
        conn = self._conn_()
        filters = _filters(source_types, tags, path_prefix, date_from, date_to)
        filtered = filters.active
        k = min(top_k * 5, 500)
        total: int | None = None
        results: list[tuple[Chunk, float]] = []

        while True:
            results = self._nearest(conn, query_vector, k, filters)
            if len(results) >= top_k or not filtered:
                break
            if total is None:
                total = int(conn.execute("SELECT COUNT(*) FROM chunk_embeddings").fetchone()[0])
            if k >= total:
                break
            k = min(k * 4, total)

        results.sort(key=lambda x: x[1])
        return results[:top_k]

    def _nearest(
        self,
        conn: sqlite3.Connection,
        query_vector: np.ndarray,
        k: int,
        filters: Filters,
    ) -> list[tuple[Chunk, float]]:
        """One ANN pass at *k*, hydrated into Chunks and filtered."""
        dist_map: dict[str, float] = {
            r[0]: float(r[1])
            for r in conn.execute(
                """SELECT ce.chunk_id, ce.distance
                   FROM chunk_embeddings ce
                   WHERE ce.embedding MATCH ?
                     AND ce.k = ?
                   ORDER BY ce.distance""",
                (_pack(query_vector), k),
            )
        }

        if not dist_map:
            return []

        hydrated = self._hydrate(conn, list(dist_map), filters)
        return [(chunk, dist_map[chunk.id]) for chunk in hydrated]

    def keyword_search(
        self,
        query: str,
        top_k: int = 50,
        source_types: list[str] | None = None,
        tags: list[str] | None = None,
        path_prefix: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> list[tuple[Chunk, float]]:
        """The *top_k* chunks ranked by BM25 on *query*'s words, best first.

        Returns each chunk with its BM25 score (lower is better). Filters work
        as in :meth:`search`: applied after ranking, with the window widened
        while too few survive.
        """
        match = fts_query(query)
        if match is None:
            return []
        conn = self._conn_()
        filters = _filters(source_types, tags, path_prefix, date_from, date_to)
        filtered = filters.active
        k = top_k * 5 if filtered else top_k
        while True:
            rows = conn.execute(
                """SELECT c.id, bm25(chunks_fts) AS rank
                   FROM chunks_fts JOIN chunks c ON c.rowid = chunks_fts.rowid
                   WHERE chunks_fts MATCH ? ORDER BY rank LIMIT ?""",
                (match, k),
            ).fetchall()
            ranks = {row["id"]: float(row["rank"]) for row in rows}
            hits = self._hydrate(conn, list(ranks), filters)
            if len(hits) >= top_k or len(rows) < k or not filtered:
                break
            k *= 4
        hits.sort(key=lambda c: ranks[c.id])
        return [(chunk, ranks[chunk.id]) for chunk in hits[:top_k]]

    def recent_documents(
        self, since_mtime: float, path_prefix: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        """Vault documents changed since *since_mtime*, most recently changed first."""
        sql = """
            SELECT file_path, source_type, COUNT(*) AS chunk_count, MAX(mtime) AS last_mtime,
                   MAX(json_extract(metadata_json, '$.note_date')) AS note_date
            FROM chunks
            WHERE source_type != 'web'
              AND (? IS NULL OR substr(file_path, 1, length(?)) = ?)
            GROUP BY file_path, source_type
            HAVING last_mtime >= ?
            ORDER BY last_mtime DESC
            LIMIT ?
        """
        rows = self._conn_().execute(
            sql, (path_prefix, path_prefix, path_prefix, since_mtime, limit)
        )
        return [dict(row) for row in rows]

    def document_vectors(self, file_path: str) -> np.ndarray:
        """Every stored vector of one document, one row per passage (maybe none)."""
        ids = [
            r[0]
            for r in self._conn_().execute(
                "SELECT id FROM chunks WHERE file_path = ? ORDER BY chunk_index", (file_path,)
            )
        ]
        vectors = self.embeddings_for(ids)
        return np.stack([vectors[i] for i in ids if i in vectors]) if vectors else np.empty((0, 0))

    def passages_around(self, file_path: str, chunk_index: int, span: int = 1) -> dict[int, str]:
        """Text of the passages within *span* of *chunk_index* in one document."""
        rows = self._conn_().execute(
            """SELECT chunk_index, content FROM chunks
               WHERE file_path = ? AND chunk_index BETWEEN ? AND ?""",
            (file_path, chunk_index - span, chunk_index + span),
        )
        return {int(r[0]): r[1] for r in rows}

    def tag_counts(self, limit: int = 200) -> list[dict[str, Any]]:
        """Tags across the index with how many documents carry each, most used first."""
        rows = self._conn_().execute(
            """SELECT t.value AS tag, COUNT(DISTINCT c.file_path) AS notes
               FROM chunks c, json_each(c.metadata_json, '$.tags') t
               WHERE t.type = 'text'
               GROUP BY t.value ORDER BY notes DESC, tag LIMIT ?""",
            (limit,),
        )
        return [dict(row) for row in rows]

    def embeddings_for(self, chunk_ids: list[str]) -> dict[str, np.ndarray]:
        """Stored vectors for *chunk_ids* (those that exist)."""
        if not chunk_ids:
            return {}
        placeholders = ",".join("?" * len(chunk_ids))
        rows = self._conn_().execute(
            f"SELECT chunk_id, embedding FROM chunk_embeddings WHERE chunk_id IN ({placeholders})",
            chunk_ids,
        )
        return {r[0]: np.frombuffer(r[1], dtype=np.float32) for r in rows}

    def _hydrate(
        self,
        conn: sqlite3.Connection,
        chunk_ids: list[str],
        filters: Filters = Filters(),  # noqa: B008 — frozen, so a shared default is safe
    ) -> list[Chunk]:
        """Chunks for *chunk_ids* that pass the filters, in no particular order."""
        if not chunk_ids:
            return []
        placeholders = ",".join("?" * len(chunk_ids))
        chunk_rows = conn.execute(
            f"""SELECT id, source_type, file_path, url, header_path,
                       content, mtime, chunk_index, metadata_json
                FROM chunks WHERE id IN ({placeholders})""",
            chunk_ids,
        )

        results: list[Chunk] = []
        for row in chunk_rows:  # cursor — rows streamed, not held in a list
            meta: dict[str, Any] = json.loads(row["metadata_json"] or "{}")

            if not filters.admits(str(row["source_type"]), row["file_path"], meta):
                continue

            results.append(
                Chunk(
                    id=row["id"],
                    source_type=SourceType(row["source_type"]),
                    file_path=row["file_path"],
                    url=row["url"],
                    header_path=row["header_path"],
                    content=row["content"],
                    mtime=row["mtime"],
                    chunk_index=row["chunk_index"],
                    metadata=meta,
                )
            )
        return results

    def stats(self) -> dict[str, Any]:
        conn = self._conn_()
        total_chunks: int = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        total_docs: int = conn.execute("SELECT COUNT(DISTINCT file_path) FROM chunks").fetchone()[0]
        size = self.db_path.stat().st_size if self.db_path.exists() else 0
        return {
            "total_chunks": total_chunks,
            "total_documents": total_docs,
            "last_indexed_at": self.last_indexed_at(),
            "index_size_bytes": size,
        }

    def last_indexed_at(self) -> float | None:
        """When the index last changed, as an epoch timestamp.

        None for an index written before this was recorded — previously this
        reported MAX(mtime), the newest *note's* modification time, so /status
        looked fresh whenever a note was recently edited even if indexing had
        not run for days. Better to admit not knowing than to report a number
        that means something else.
        """
        row = (
            self._conn_()
            .execute("SELECT value FROM metadata WHERE key = 'last_indexed_at'")
            .fetchone()
        )
        return float(row[0]) if row is not None else None

    def close(self) -> None:
        with self._write_lock:
            if self._conn:
                self._conn.close()
                self._conn = None
