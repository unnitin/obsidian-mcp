"""FastMCP server — exposes obsidian-search tools to Claude and other MCP clients."""

from __future__ import annotations

import datetime
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal

from pydantic import Field

from obsidian_search.config import Settings
from obsidian_search.embedding.embedder import Embedder
from obsidian_search.ingestion.pipeline import IndexingPipeline, iter_vault_files
from obsidian_search.querylog import QueryLog
from obsidian_search.store.vector_store import VectorStore
from obsidian_search.vault.writer import VaultWriter
from obsidian_search.watcher.vault_watcher import VaultWatcher

INSTRUCTIONS = """\
This server searches and adds to the user's Obsidian vault: their own markdown notes, \
PDFs kept in the vault, and web pages they asked to have indexed. Use it whenever the \
user refers to their notes, vault or past writing, or asks something their own notes \
are likely to answer, such as what was said in a meeting or what they decided about a \
project.

Search works by meaning and returns passages, not whole notes: several passages can \
come from one note, and a passage may need the rest of its note to make sense. Paths \
are relative to the vault root, for example "Projects/Roadmap.md"; tools return them \
that way and accept them back. Web pages are identified by their URL.

Nothing here deletes, moves or overwrites the user's writing: notes can only be \
created or appended to."""

SourceTypeName = Literal["markdown", "pdf", "web"]

IsoDay = Annotated[
    str | None,
    Field(
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="A day as YYYY-MM-DD. A note's date comes from its frontmatter "
        "(date or created), else a date in its file name, else when it last changed.",
    ),
]

Folder = Annotated[
    str | None,
    Field(
        description='A folder relative to the vault root, e.g. "Projects/2026"; only '
        "notes inside it (at any depth) are included."
    ),
]

VaultPath = Annotated[
    str,
    Field(
        description=(
            "Path relative to the vault root, as other tools return it, e.g. "
            '"Projects/Roadmap.md". An absolute path inside the vault also works; '
            "paths outside the vault are refused."
        )
    ),
]


def instructions(settings: Settings) -> str:
    """The server instructions, with the vault's own conventions when configured."""
    guide = settings.vault_guide.strip()
    return f"{INSTRUCTIONS}\n\nAbout this vault: {guide}" if guide else INSTRUCTIONS


def _hints(**hints: bool) -> Any:  # noqa: ANN401 — an mcp.types.ToolAnnotations
    """MCP tool annotations from their protocol names (readOnlyHint, ...).

    Validated from a dict because mcp releases spell the model's fields
    differently (camelCase, or snake_case with camelCase aliases).
    """
    from mcp.types import ToolAnnotations

    return ToolAnnotations.model_validate(hints)


def _build_mcp_server(
    settings: Settings,
    store: VectorStore,
    embedder: Embedder,
    pipeline: IndexingPipeline,
    watcher: VaultWatcher | None = None,
) -> Any:  # noqa: ANN401
    """Construct and return the FastMCP server instance."""
    from fastmcp import FastMCP

    from obsidian_search.search.reranker import Reranker
    from obsidian_search.search.searcher import Searcher

    reranker = (
        Reranker(model_name=settings.reranker_model, device=settings.device)
        if settings.reranker_enabled
        else None
    )
    searcher = Searcher(settings=settings, store=store, embedder=embedder, reranker=reranker)
    writer = VaultWriter(settings=settings, pipeline=pipeline)

    mcp = FastMCP("obsidian-search", instructions=instructions(settings))
    rel = settings.relative_path
    qlog = QueryLog(settings.query_log_path)

    read_only = _hints(readOnlyHint=True, idempotentHint=True, openWorldHint=False)

    # ── Read tools ─────────────────────────────────────────────────────────

    @mcp.tool(title="Search notes", annotations=read_only)
    def search_notes(
        query: Annotated[
            str,
            Field(
                min_length=1,
                description="What to look for, in plain language: a question, topic, "
                "name or phrase.",
            ),
        ],
        top_k: Annotated[
            int | None,
            Field(
                ge=1,
                le=50,
                description="How many passages to return, 1-50. Omit for the server's "
                "default (10 unless configured).",
            ),
        ] = None,
        source_types: Annotated[
            list[SourceTypeName] | None,
            Field(description="Only return passages from these kinds of document."),
        ] = None,
        tags: Annotated[
            list[str] | None,
            Field(
                description="Only return passages from notes carrying at least one of "
                "these tags (frontmatter or inline #tags), written without the #. "
                "list_tags shows which exist."
            ),
        ] = None,
        folder: Folder = None,
        date_from: Annotated[
            IsoDay, Field(description="Only notes dated on or after this day.")
        ] = None,
        date_to: Annotated[
            IsoDay, Field(description="Only notes dated on or before this day.")
        ] = None,
        nearby: Annotated[
            bool,
            Field(
                description="Also return the passages just before and after each result "
                "in its note, for context without reading the whole note."
            ),
        ] = False,
    ) -> list[dict[str, Any]]:
        """Find passages in the user's vault that match a question or topic, by meaning
        and by exact words (names, acronyms, numbers) together.

        Use it first for any question the user's notes might answer, and to find a
        note's path before reading or appending to it. Narrow it with folder or a
        date range when the question names a period ("in March", "last week"). Each
        result is one passage with its note's path (or a web page's URL), title,
        date, the headings above it, its kind, a score from 0 to 1 where higher is
        closer in meaning, and the text. Results come best first, at most two from
        any one note. A passage can stop mid-thought: ask for nearby passages, or
        read the whole note, when it doesn't settle the question.
        """
        started = time.monotonic()
        kinds = list[str](source_types) if source_types else None
        results = searcher.search(
            query=query,
            top_k=top_k,
            source_types=kinds,
            tags=tags,
            folder=folder,
            date_from=date_from,
            date_to=date_to,
        )
        found: list[dict[str, Any]] = []
        for r in results:
            item: dict[str, Any] = {
                "file_path": rel(r.file_path),
                "title": r.url or PurePosixPath(rel(r.file_path)).stem,
                "date": r.note_date,
                "header_path": r.header_path,
                "source_type": r.source_type,
                "url": r.url,
                "score": round(r.score, 4),
                "content": r.content,
            }
            if nearby and r.chunk_index is not None:
                around = store.passages_around(r.file_path, r.chunk_index)
                item["before"] = around.get(r.chunk_index - 1)
                item["after"] = around.get(r.chunk_index + 1)
            found.append(item)
        qlog.record(
            "search_notes",
            {
                "query": query,
                "top_k": top_k,
                "source_types": kinds,
                "tags": tags,
                "folder": folder,
                "date_from": date_from,
                "date_to": date_to,
            },
            [f["file_path"] for f in found],
            (time.monotonic() - started) * 1000,
        )
        return found

    @mcp.tool(title="Read a note", annotations=read_only)
    def get_note_content(file_path: VaultPath) -> str:
        """Return the full text of one note in the vault, frontmatter included.

        Use it when a search passage isn't enough to answer, or when the user names a
        note whose path you already have from search_notes or list_indexed_files.
        Pass the path as those tools return it. PDFs can't be read whole this way:
        their text is available only as passages from search_notes.
        """
        path = settings.resolve_in_vault(file_path)
        if path.suffix.lower() == ".pdf":
            raise ValueError(
                f"{file_path!r} is a PDF, which can't be read whole. Search for what you "
                "need from it with search_notes and source_types=['pdf']."
            )
        if not path.is_file():
            raise FileNotFoundError(
                f"No note at {file_path!r}. Find the right path with search_notes or "
                "list_indexed_files."
            )
        qlog.record("get_note_content", {"file_path": rel(str(path))})
        return path.read_text(encoding="utf-8")

    @mcp.tool(title="Recent notes", annotations=read_only)
    def recent_notes(
        days: Annotated[
            int, Field(ge=1, le=3650, description="How far back to look, in days.")
        ] = 7,
        folder: Folder = None,
        limit: Annotated[int, Field(ge=1, le=100, description="At most this many notes.")] = 20,
    ) -> list[dict[str, Any]]:
        """List the notes changed in the last few days, most recently changed first.

        Use it for what the user has been writing or working on lately ("what did I
        note this week?", "what changed in Projects?"); for notes about a topic, use
        search_notes, with date_from for a topic within a period. Each entry has the
        note's path, title, date, when it last changed (ISO time) and how many
        passages it has. Only vault notes and PDFs are listed, not web pages.
        """
        since = time.time() - days * 86400
        prefix = settings.folder_prefix(folder) if folder else None
        notes = [
            {
                "file_path": rel(d["file_path"]),
                "title": PurePosixPath(rel(d["file_path"])).stem,
                "date": d["note_date"],
                "modified": datetime.datetime.fromtimestamp(d["last_mtime"]).isoformat(
                    timespec="minutes"
                ),
                "passages": d["chunk_count"],
            }
            for d in store.recent_documents(since, prefix, limit)
        ]
        qlog.record(
            "recent_notes",
            {"days": days, "folder": folder, "limit": limit},
            [n["file_path"] for n in notes],
        )
        return notes

    @mcp.tool(title="Related notes", annotations=read_only)
    def find_related(
        file_path: VaultPath,
        limit: Annotated[int, Field(ge=1, le=30, description="At most this many notes.")] = 10,
    ) -> list[dict[str, Any]]:
        """Find the notes closest in meaning to a given note, most related first.

        Use it when the user asks what else they have written on the same subject as
        a note, or to widen a search once one relevant note is found; for a topic
        described in words, search_notes is the tool. Each result has the related
        note's path, title, date, a score from 0 to 1 and the passage of it that
        matched best. The note itself is left out, and a note that isn't indexed yet
        returns an empty list.
        """
        path = settings.resolve_in_vault(file_path)
        if not path.is_file():
            raise FileNotFoundError(f"No note at {file_path!r}.")
        related = [
            {
                "file_path": rel(chunk.file_path),
                "title": chunk.url or PurePosixPath(rel(chunk.file_path)).stem,
                "date": chunk.metadata.get("note_date"),
                "score": round(score, 4),
                "passage": chunk.content,
            }
            for chunk, score in searcher.related(str(path), limit)
        ]
        qlog.record(
            "find_related",
            {"file_path": rel(str(path)), "limit": limit},
            [str(r["file_path"]) for r in related],
        )
        return related

    @mcp.tool(title="Links of a note", annotations=read_only)
    def get_links(file_path: VaultPath) -> dict[str, Any]:
        """List a note's [[wikilinks]] and the notes that link to it.

        Use it to follow how a note connects to people, projects and other notes,
        for example to gather everything linked to a person's page. Outgoing links
        come with the vault path each resolves to (null when no file matches, such
        as a note not written yet), the heading it points at and whether it embeds
        the target; backlinks list each linking note with how many times it links.
        It reads the vault's files, so it reflects saved changes at once.
        """
        from obsidian_search.vault.links import LinkResolver, backlinks, parse_links

        path = settings.resolve_in_vault(file_path)
        if not path.is_file():
            raise FileNotFoundError(f"No note at {file_path!r}.")
        source = rel(str(path))
        root = settings.vault_path
        files = [
            rel(str(p))
            for p in root.rglob("*")
            if p.is_file() and not any(part.startswith(".") for part in p.relative_to(root).parts)
        ]
        resolver = LinkResolver(files)
        outgoing = [
            {
                "target": link.target,
                "file_path": resolver.resolve(link.target, source),
                "heading": link.heading,
                "embed": link.embed,
            }
            for link in parse_links(path.read_text(encoding="utf-8"))
        ]
        notes = (
            (rel(str(p)), p.read_text(encoding="utf-8", errors="replace"))
            for p in iter_vault_files(settings)
            if p.suffix.lower() == ".md"
        )
        incoming = [{"file_path": p, "count": n} for p, n in backlinks(source, notes, resolver)]
        qlog.record("get_links", {"file_path": source})
        return {"file_path": source, "links": outgoing, "backlinks": incoming}

    @mcp.tool(title="Tags", annotations=read_only)
    def list_tags(
        limit: Annotated[int, Field(ge=1, le=500, description="At most this many tags.")] = 100,
    ) -> list[dict[str, Any]]:
        """List the tags used across the indexed notes, most used first.

        Use it before filtering search_notes by tags, so the filter names tags that
        exist, or when the user asks how their notes are organised. Each entry has
        the tag, written without the #, and how many notes carry it. Tags come from
        both frontmatter and inline #tags.
        """
        return store.tag_counts(limit)

    @mcp.tool(title="List indexed documents", annotations=read_only)
    def list_indexed_files(
        source_type: Annotated[
            SourceTypeName | None, Field(description="Only list documents of this kind.")
        ] = None,
    ) -> list[dict[str, Any]]:
        """List every document in the search index: notes, PDFs and web pages.

        Use it to see or count what is searchable, or to find a note's exact path when
        the user names it rather than its content; to find notes about a topic,
        search_notes is the better tool. Each entry has the path (or URL), the kind,
        the number of passages and the last-modified time in Unix seconds. The list
        covers the whole vault, so filter by kind where you can.
        """
        return [{**d, "file_path": rel(d["file_path"])} for d in store.list_documents(source_type)]

    @mcp.tool(title="Index status", annotations=read_only)
    def get_index_status() -> dict[str, Any]:
        """Report how much of the vault is searchable and whether indexing is still
        catching up.

        Use it when the user asks about the index, or when a search misses something
        that should be there: right after the server starts it indexes in the
        background, and searches see only what is done so far. Returns the numbers
        of documents and passages indexed, the index size in bytes, when anything
        was last indexed (Unix seconds), this machine's name, and the indexing
        state ("indexing" with files done of total, or "watching" once current)
        with any files that failed to index. It doesn't list documents;
        list_indexed_files does.
        """
        status: dict[str, Any] = {**store.stats(), "machine": settings.machine}
        if watcher is not None:
            status["indexing"] = {
                "state": watcher.state,
                "done": watcher.done,
                "total": watcher.total,
                "failed": [rel(p) for p in watcher.failed[:20]],
            }
        return status

    # ── Index maintenance ──────────────────────────────────────────────────

    @mcp.tool(
        title="Index a web page",
        annotations=_hints(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True
        ),
    )
    def index_url(
        url: Annotated[str, Field(description="The page's full http or https address.")],
        tags: Annotated[
            list[str] | None,
            Field(description="Tags to attach, so searches can filter on them later."),
        ] = None,
    ) -> dict[str, Any]:
        """Fetch a web page, extract its main text and add it to the search index, so
        later searches find it alongside the user's notes.

        Use it when the user asks to save, remember or index a page. The page is kept
        in the index under its URL, not written to the vault, and indexing the same
        URL again replaces its passages. Addresses on the local network, localhost and
        other private ranges are refused unless the server is configured to allow
        them. Returns how many passages were added and a status: "ok", or "failed"
        when the page couldn't be fetched or had no readable text.
        """
        return pipeline.index_url(url, tags=tags).model_dump()

    @mcp.tool(
        title="Re-index a file",
        annotations=_hints(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
        ),
    )
    def index_file(file_path: VaultPath) -> dict[str, Any]:
        """Index one note or PDF in the vault now, replacing what the index held for it.

        Use it only when a change isn't showing up in search, for example in a file
        written while the server was stopped: files saved in the vault are indexed
        automatically within seconds while the server runs. Returns how many
        passages were added and removed, and a status: "ok" (indexed, or already up
        to date), "not_found", or "unsupported" for anything but .md and .pdf files.
        """
        return pipeline.index_file(settings.resolve_in_vault(file_path)).model_dump()

    @mcp.tool(
        title="Remove from index",
        annotations=_hints(
            readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False
        ),
    )
    def remove_from_index(
        file_path: Annotated[
            str,
            Field(
                description="The document's path relative to the vault, or a web "
                "page's URL, as list_indexed_files returns it."
            ),
        ],
    ) -> dict[str, Any]:
        """Remove one document's passages from the search index without touching the
        file itself.

        Use it mainly for a web page indexed earlier that the user no longer wants in
        results. A note that still exists in the vault is indexed again the next time
        it changes or the server starts; to keep a note out of search for good, the
        user moves it to a folder listed in OBSIDIAN_SEARCH_EXCLUDED_FOLDERS. Returns
        the path or URL and how many passages were removed.
        """
        # Web sources are keyed by URL, not by a vault path — pass those through.
        key = file_path
        if not key.startswith(("http://", "https://")):
            key = str(settings.resolve_in_vault(key))
        removed = store.delete_by_file(key)
        return {"file_path": rel(key), "chunks_removed": removed}

    # ── Write tools ────────────────────────────────────────────────────────
    # Additive only: neither tool can overwrite or delete existing writing.

    writes = _hints(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
    )

    @mcp.tool(title="Create a note", annotations=writes)
    def create_note(
        file_path: Annotated[
            str,
            Field(
                description="Path for the new note, relative to the vault root, e.g. "
                '"Projects/Roadmap.md". ".md" is added if missing.'
            ),
        ],
        content: Annotated[
            str,
            Field(
                description="The note's full markdown. Put YAML frontmatter at the top "
                "if the vault's notes use it."
            ),
        ],
    ) -> dict[str, Any]:
        """Create a new markdown note in the vault and index it.

        Use it when the user asks for a new note. It refuses a path where a note
        already exists and never overwrites; to add to an existing note, use
        append_to_note. Parent folders are created as needed. Returns the note's
        path, the action ("created"), the bytes written and the passages indexed.
        """
        result = writer.create_note(file_path, content).model_dump()
        qlog.record("create_note", {"file_path": rel(result["file_path"])})
        return {**result, "file_path": rel(result["file_path"])}

    @mcp.tool(title="Append to a note", annotations=writes)
    def append_to_note(
        file_path: VaultPath,
        content: Annotated[str, Field(description="The markdown to add at the end.")],
    ) -> dict[str, Any]:
        """Add markdown to the end of an existing note and re-index it.

        Use it to extend a note the user means, once you have its path from
        search_notes or list_indexed_files. It refuses a path with no note there;
        create_note makes new notes. Existing text is never changed: the new text
        follows a blank line. Returns the note's path, the action ("appended"), the
        bytes written and the passages indexed.
        """
        result = writer.append_to_note(file_path, content).model_dump()
        qlog.record("append_to_note", {"file_path": rel(result["file_path"])})
        return {**result, "file_path": rel(result["file_path"])}

    return mcp


# ── CLI entry point ───────────────────────────────────────────────────────────


def main() -> None:
    """Start the MCP server over stdio (used by obsidian-search-mcp script)."""
    import logging

    # Log to a file so crashes are visible even when stdio is captured by Claude Desktop.
    log_path = Path.home() / "Library" / "Logs" / "obsidian-search-mcp.log"
    logging.basicConfig(
        filename=str(log_path),
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    logging.info("obsidian-search-mcp starting")

    settings = Settings()  # type: ignore[call-arg]  # vault_path read from env
    settings.machine_dir.mkdir(parents=True, exist_ok=True)
    if settings.shared_db_path.exists():
        logging.info(
            "%s is the index from before each machine kept its own; once every Mac "
            "runs this version it can be deleted",
            settings.shared_db_path,
        )

    # Load the model first — dims are derived from it, needed to initialize the store.
    embedder = Embedder(
        model_name=settings.embedding_model,
        device=settings.device,
        batch_size=settings.embedding_batch_size,
    )
    # Warm up the embedding model now so the first tool call isn't slow.
    # Claude Desktop can time out if the first response takes >10s.
    embedder.load()

    store = VectorStore(settings.db_path)
    store.initialize(
        dims=embedder.dims,
        profile=embedder.profile,
        legacy_profile=embedder.legacy_profile,
    )
    logging.info("store and embedder ready, vault=%s", settings.vault_path)

    pipeline = IndexingPipeline(settings=settings, store=store, embedder=embedder)
    watcher = VaultWatcher(settings=settings, pipeline=pipeline)
    # Index in the background: a first build takes minutes on a large vault, and
    # the client would time out waiting. Searches meanwhile see what is done,
    # and get_index_status reports the progress.
    threading.Thread(target=_watch, args=(watcher,), name="vault-index", daemon=True).start()

    mcp = _build_mcp_server(
        settings=settings, store=store, embedder=embedder, pipeline=pipeline, watcher=watcher
    )
    try:
        mcp.run(transport="stdio")
    finally:
        watcher.stop()
        store.close()


def _watch(watcher: VaultWatcher) -> None:
    import logging

    try:
        watcher.start()
        logging.info("VaultWatcher started")
    except Exception:
        logging.exception("Indexing the vault failed; searches use the index as it is")


if __name__ == "__main__":
    main()
