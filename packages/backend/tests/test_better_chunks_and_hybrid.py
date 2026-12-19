"""Chunks that carry their note's context and fit the model, notes that no longer
fail to index, and keyword search merged with search by meaning."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import numpy as np
import pytest
from obsidian_search.config import Settings
from obsidian_search.embedding.embedder import Embedder
from obsidian_search.ingestion.chunker_markdown import (
    MarkdownChunker,
    _hard_split,
    _json_safe,
    _read_frontmatter,
    _tokens,
)
from obsidian_search.ingestion.pipeline import IndexingPipeline, context_line
from obsidian_search.models import Chunk, ChunkId, SourceType
from obsidian_search.search.searcher import Searcher, fuse
from obsidian_search.store.vector_store import VectorStore, fts_query

DIMS = 8
FILE, MTIME = "/vault/a.md", 1_700_000_000.0


def _unit(seed: int) -> np.ndarray:
    v = np.random.default_rng(seed).random(DIMS).astype(np.float32)
    return v / np.linalg.norm(v)


def _store(tmp_path: Path) -> VectorStore:
    store = VectorStore(tmp_path / "t.db")
    store.initialize(dims=DIMS)
    return store


def _chunk(i: int, content: str, file_path: str = "/vault/n.md", **meta: object) -> Chunk:
    return Chunk(
        id=ChunkId.generate(file_path, i),
        source_type=SourceType.MARKDOWN,
        file_path=file_path,
        content=content,
        mtime=MTIME,
        chunk_index=i,
        metadata={"tags": [], **meta},
    )


def _fake_embedder(query_vec: np.ndarray | None = None) -> Embedder:
    e = Embedder.__new__(Embedder)
    e.dims = DIMS
    e.encode_documents = lambda texts: np.stack([_unit(len(t)) for t in texts])  # type: ignore[method-assign]
    e.encode_query = lambda q: query_vec if query_vec is not None else _unit(99)  # type: ignore[method-assign]
    return e


# ── Frontmatter that used to stop a note from indexing ──────────────────────


class TestFrontmatter:
    def test_dates_become_iso_strings(self) -> None:
        body, meta = _read_frontmatter(
            "---\nupdated: 2026-10-25\nwhen: 2026-10-25 09:30:00\n---\n# Body\n", FILE
        )
        assert meta == {"updated": "2026-10-25", "when": "2026-10-25T09:30:00"}
        assert body.strip() == "# Body"
        json.dumps(meta)  # the store must be able to write it

    def test_nested_values_are_made_json_safe(self) -> None:
        value = {"a": [datetime.date(2026, 1, 2), {1, 2}], 3: object}
        assert json.loads(json.dumps(_json_safe(value)))["a"][0] == "2026-01-02"

    def test_invalid_yaml_is_dropped_and_the_body_kept(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        content = "---\ntitle: a: b: c\n  - broken\n---\nThe body still matters.\n"
        body, meta = _read_frontmatter(content, FILE)
        assert meta == {}
        assert body.strip() == "The body still matters."
        assert "not valid YAML" in caplog.text

    def test_a_note_with_a_date_indexes_end_to_end(self, tmp_path: Path) -> None:
        (tmp_path / "Dated.md").write_text("---\nupdated: 2026-10-25\n---\n# Dated\n\nText.\n")
        store = _store(tmp_path)
        pipeline = IndexingPipeline(
            settings=Settings(vault_path=tmp_path), store=store, embedder=_fake_embedder()
        )
        assert pipeline.index_file(tmp_path / "Dated.md").status == "ok"
        assert store.stats()["total_chunks"] == 1


# ── Chunk size and context ──────────────────────────────────────────────────


class TestChunkSize:
    def test_hard_split_breaks_lines_then_words(self) -> None:
        bullets = "\n".join(f"- item {i} with a few words in it" for i in range(40))
        pieces = _hard_split(bullets, 30)
        assert len(pieces) > 1 and all(_tokens(p) <= 30 for p in pieces)
        one_line = " ".join(["word"] * 400)
        assert all(_tokens(p) <= 30 for p in _hard_split(one_line, 30))
        assert all(len(p) <= 30 for p in _hard_split("x" * 200, 30))

    def test_a_bullet_list_without_full_stops_never_exceeds_the_limit(self) -> None:
        note = "# Log\n\n" + "\n".join(f"- point {i} about the project status" for i in range(200))
        chunks = MarkdownChunker(max_tokens=100, min_tokens=10).chunk(note, FILE, MTIME)
        assert len(chunks) > 3
        assert all(_tokens(c.content) <= 100 for c in chunks)

    def test_the_model_tokenizer_is_used_when_given(self) -> None:
        words = MarkdownChunker(max_tokens=50, min_tokens=5, count_tokens=lambda t: len(t.split()))
        chunks = words.chunk("# H\n\n" + " ".join(["alpha."] * 300), FILE, MTIME)
        assert all(len(c.content.split()) <= 50 for c in chunks)


class TestContext:
    def test_context_line_is_the_folder_path_and_title(self, tmp_path: Path) -> None:
        s = Settings(vault_path=tmp_path)
        line = context_line(s, tmp_path / "Job Hunt" / "Conversations" / "Sam Liu  Bain.md")
        assert line == "Job Hunt / Conversations / Sam Liu  Bain"
        assert context_line(s, tmp_path / "Top.md") == "Top"

    def test_every_chunk_starts_with_its_context_then_heading(self) -> None:
        note = "# Plan\n\n" + "A sentence about the plan. " * 60
        chunks = MarkdownChunker(max_tokens=80, min_tokens=10).chunk(
            note, FILE, MTIME, context="Projects / Roadmap"
        )
        assert len(chunks) > 1
        for c in chunks:
            assert c.content.startswith("Projects / Roadmap\n\nPlan\n\n")
            assert _tokens(c.content) <= 80

    def test_merging_does_not_repeat_the_context_or_heading(self) -> None:
        note = "# Data\n\nOne short line.\n\n| a | b |\n|---|---|\n| 1 | 2 |\n"
        chunks = MarkdownChunker(max_tokens=200, min_tokens=50).chunk(
            note, FILE, MTIME, context="Folder / Note"
        )
        assert len(chunks) == 1
        assert chunks[0].content.count("Folder / Note") == 1
        assert chunks[0].content.count("Data") == 1

    def test_the_pipeline_heads_chunks_with_the_notes_place(self, tmp_path: Path) -> None:
        (tmp_path / "People").mkdir()
        (tmp_path / "People" / "Ada.md").write_text("Met to talk about engines.\n")
        store = _store(tmp_path)
        IndexingPipeline(
            settings=Settings(vault_path=tmp_path), store=store, embedder=_fake_embedder()
        ).index_file(tmp_path / "People" / "Ada.md")
        assert store.chunk_texts() == ["People / Ada\n\nMet to talk about engines."]


# ── Keyword search ──────────────────────────────────────────────────────────


class TestFtsQuery:
    def test_words_are_quoted_and_common_ones_dropped(self) -> None:
        assert fts_query("When did we talk to Databricks?") == '"talk" OR "databricks"'

    def test_query_syntax_is_taken_literally(self, tmp_path: Path) -> None:
        tricky = 'NEAR(alpha beta) "gamma" -delta* AND'
        assert fts_query(tricky) == '"near" OR "alpha" OR "beta" OR "gamma" OR "delta"'
        store = _store(tmp_path)
        store.upsert_chunks([_chunk(0, "gamma rays")], np.stack([_unit(1)]))
        assert store.keyword_search(tricky)  # no FTS syntax error

    def test_nothing_meaningful_is_none(self) -> None:
        assert fts_query("what is the ?") is None


class TestKeywordSearch:
    def test_finds_an_exact_rare_word(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        chunks = [_chunk(0, "Notes on the Databricks proof of concept"), _chunk(1, "Lunch")]
        store.upsert_chunks(chunks, np.stack([_unit(1), _unit(2)]))
        hits = store.keyword_search("databricks POC")
        assert [c.content for c, _ in hits] == ["Notes on the Databricks proof of concept"]

    def test_stemming_matches_other_forms(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.upsert_chunks([_chunk(0, "She was interviewing candidates")], np.stack([_unit(1)]))
        assert store.keyword_search("interview")

    def test_the_index_follows_deletes_and_replacements(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.upsert_chunks([_chunk(0, "original wording")], np.stack([_unit(1)]))
        store.upsert_chunks([_chunk(0, "replacement wording")], np.stack([_unit(1)]))
        assert not store.keyword_search("original")
        assert store.keyword_search("replacement")
        store.delete_by_file("/vault/n.md")
        assert not store.keyword_search("replacement")

    def test_filters_apply(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.upsert_chunks(
            [_chunk(i, f"budget item {i}", tags=["work"] if i == 7 else []) for i in range(10)],
            np.stack([_unit(i) for i in range(10)]),
        )
        hits = store.keyword_search("budget", top_k=3, tags=["work"])
        assert [c.chunk_index for c, _ in hits] == [7]

    def test_an_index_from_before_keyword_search_is_filled(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.upsert_chunks([_chunk(0, "an older passage")], np.stack([_unit(1)]))
        conn = store._conn_()
        conn.executescript(
            "DROP TRIGGER chunks_fts_insert; DROP TRIGGER chunks_fts_delete;"
            "DROP TRIGGER chunks_fts_update; DROP TABLE chunks_fts;"
        )
        store.initialize(dims=DIMS)
        assert store.keyword_search("older")

    def test_stored_vectors_can_be_read_back(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        chunk = _chunk(0, "x")
        store.upsert_chunks([chunk], np.stack([_unit(5)]))
        np.testing.assert_allclose(store.embeddings_for([chunk.id])[chunk.id], _unit(5))
        assert store.embeddings_for([]) == {}


class TestHybridSearch:
    def test_fusion_rewards_agreement(self) -> None:
        assert fuse(["a", "b", "c"], ["c", "d"])[0] == "c"
        assert fuse(["a"], []) == ["a"]

    def _searcher(self, tmp_path: Path, keyword_search: bool) -> Searcher:
        store = _store(tmp_path)
        query = _unit(1)
        # Twenty passages close in meaning to the query, none naming the thing asked about,
        # and one that names it but is far from the query in vector space.
        near = [_chunk(i, f"general musing number {i}") for i in range(20)]
        store.upsert_chunks(near, np.stack([query] * 20))
        far = -query
        store.upsert_chunks([_chunk(20, "Invoice INV-4471 from Acme")], np.stack([far]))
        settings = Settings(vault_path=tmp_path, keyword_search=keyword_search, rerank_candidates=5)
        return Searcher(settings=settings, store=store, embedder=_fake_embedder(query))

    def test_a_passage_only_keywords_find_is_returned(self, tmp_path: Path) -> None:
        results = self._searcher(tmp_path, keyword_search=True).search("INV-4471", top_k=5)
        assert any("INV-4471" in r.content for r in results)
        assert all(0.0 <= r.score <= 1.0 for r in results)

    def test_meaning_only_when_keyword_search_is_off(self, tmp_path: Path) -> None:
        results = self._searcher(tmp_path, keyword_search=False).search("INV-4471", top_k=5)
        assert not any("INV-4471" in r.content for r in results)
