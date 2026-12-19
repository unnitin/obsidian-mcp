"""Note dates, folder and date filters, the per-note cap, the question log, and the
recent_notes / find_related / get_links / list_tags tools."""

from __future__ import annotations

import datetime
import json
import os
import time
import zlib
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from obsidian_search import evaluation
from obsidian_search.config import Settings, VaultPathError
from obsidian_search.embedding.embedder import Embedder
from obsidian_search.ingestion.dates import note_date
from obsidian_search.ingestion.pipeline import IndexingPipeline
from obsidian_search.querylog import QueryLog, draft_questions, read_logs
from obsidian_search.search.searcher import Searcher
from obsidian_search.store.vector_store import VectorStore

DIMS = 256


def _ts(day: str) -> float:
    return datetime.datetime.fromisoformat(day + "T12:00:00").timestamp()


def _embedder() -> Embedder:
    """Bag-of-words vectors, stable across runs."""

    def encode(texts: list[str]) -> np.ndarray:
        vecs = np.zeros((len(texts), DIMS), dtype=np.float32)
        for i, text in enumerate(texts):
            for word in text.lower().split():
                vecs[i, zlib.crc32(word.strip(".,?#/").encode()) % DIMS] += 1.0
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        return vecs / np.where(norms == 0, 1, norms)

    e = Embedder.__new__(Embedder)
    e.dims = DIMS
    e.encode_documents = encode  # type: ignore[method-assign]
    e.encode_query = lambda q: encode([q])[0]  # type: ignore[method-assign]
    return e


def _vault(tmp_path: Path, notes: dict[str, str], mtimes: dict[str, str] | None = None) -> Path:
    vault = tmp_path / "vault"
    for rel, text in notes.items():
        path = vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if mtimes and rel in mtimes:
            os.utime(path, (_ts(mtimes[rel]), _ts(mtimes[rel])))
    return vault


def _index(vault: Path, **settings: Any) -> tuple[Settings, VectorStore, Searcher]:  # noqa: ANN401
    s = Settings(vault_path=vault, chunk_min_tokens=1, **settings)
    store = VectorStore(vault.parent / "index.db")
    store.initialize(dims=DIMS)
    pipeline = IndexingPipeline(settings=s, store=store, embedder=_embedder())
    for path in sorted(vault.rglob("*.md")):
        pipeline.index_file(path)
    return s, store, Searcher(settings=s, store=store, embedder=_embedder())


# ── Note dates ──────────────────────────────────────────────────────────────


class TestNoteDate:
    def test_frontmatter_first(self) -> None:
        assert note_date("anything", {"date": "2026-03-04"}, _ts("2026-12-01")) == "2026-03-04"
        assert note_date("x", {"created": "2026-03-05T09:00"}, _ts("2026-12-01")) == "2026-03-05"

    def test_then_an_iso_date_in_the_name(self) -> None:
        assert note_date("2026-11-04 security", {}, _ts("2026-12-01")) == "2026-11-04"

    def test_weekly_and_daily_names_take_the_year_from_the_file(self) -> None:
        assert note_date("1116-1120", {}, _ts("2026-11-21")) == "2026-11-16"
        assert note_date("0122", {}, _ts("2026-02-01")) == "2026-01-22"

    def test_a_late_december_note_changed_in_january_is_from_the_year_before(self) -> None:
        assert note_date("1228-0101", {}, _ts("2027-01-03")) == "2026-12-28"

    def test_otherwise_the_day_it_last_changed(self) -> None:
        assert note_date("Ideas", {}, _ts("2026-06-30")) == "2026-06-30"
        assert note_date("1399", {"date": "not a date"}, _ts("2026-06-30")) == "2026-06-30"

    def test_indexed_passages_carry_it(self, tmp_path: Path) -> None:
        vault = _vault(
            tmp_path,
            {"Weekly/1116-1120.md": "Shipped the release."},
            {"Weekly/1116-1120.md": "2026-11-21"},
        )
        _, store, searcher = _index(vault)
        assert searcher.search("release")[0].note_date == "2026-11-16"


# ── Filters and result spread ───────────────────────────────────────────────


NOTES = {
    "Work/Plan.md": "---\ndate: 2026-03-01\ntags: [plan]\n---\nThe budget plan for spring.",
    "Work/Old.md": "---\ndate: 2025-01-01\n---\nAn old budget from last year.",
    "Home/Garden.md": "---\ndate: 2026-04-01\n---\nBudget for garden tools.",
}


class TestFilters:
    def test_folder(self, tmp_path: Path) -> None:
        _, _, searcher = _index(_vault(tmp_path, NOTES))
        paths = {Path(r.file_path).name for r in searcher.search("budget", folder="Work")}
        assert paths == {"Plan.md", "Old.md"}

    def test_dates(self, tmp_path: Path) -> None:
        _, _, searcher = _index(_vault(tmp_path, NOTES))
        found = searcher.search("budget", date_from="2026-01-01", date_to="2026-03-31")
        assert [Path(r.file_path).name for r in found] == ["Plan.md"]

    def test_folder_forms_and_refusal(self, tmp_path: Path) -> None:
        s = Settings(vault_path=tmp_path)
        for same in ("Work", "/Work/", f"{tmp_path}/Work"):
            assert s.folder_prefix(same) == f"{tmp_path}/Work/"
        for bad in ("../elsewhere", "Work/../../x"):
            with pytest.raises(VaultPathError):
                s.folder_prefix(bad)

    def test_at_most_two_passages_per_note(self, tmp_path: Path) -> None:
        long_note = "\n\n".join(f"## Part {i}\n\nThe budget detail number {i}." for i in range(8))
        vault = _vault(tmp_path, {"Long.md": long_note, "Other.md": "A budget elsewhere."})
        _, _, searcher = _index(vault)
        found = [Path(r.file_path).name for r in searcher.search("budget", top_k=10)]
        assert found.count("Long.md") == 2 and "Other.md" in found


# ── The tools, through the MCP server ───────────────────────────────────────


async def _call(mcp: Any, tool: str, **kwargs: Any) -> Any:  # noqa: ANN401
    result = await mcp.call_tool(tool, kwargs)
    sc = result.structured_content
    if sc is not None:
        return sc["result"] if isinstance(sc, dict) and list(sc) == ["result"] else sc
    return json.loads(result.content[0].text)


def _server(vault: Path, **settings: Any) -> tuple[Any, Settings]:  # noqa: ANN401
    from obsidian_search.mcp.server import _build_mcp_server

    s, store, _ = _index(vault, **settings)
    pipeline = IndexingPipeline(settings=s, store=store, embedder=_embedder())
    return _build_mcp_server(settings=s, store=store, embedder=_embedder(), pipeline=pipeline), s


class TestTools:
    async def test_search_results_carry_title_date_and_nearby_passages(
        self, tmp_path: Path
    ) -> None:
        note = (
            "## One\n\nFirst part on apples.\n\n"
            "## Two\n\nSecond part on budget.\n\n"
            "## Three\n\nThird."
        )
        mcp, _ = _server(
            _vault(tmp_path, {"Notes/Fruit.md": "---\ndate: 2026-02-02\n---\n" + note})
        )
        hit = (await _call(mcp, "search_notes", query="budget", top_k=1, nearby=True))[0]
        assert hit["title"] == "Fruit" and hit["date"] == "2026-02-02"
        assert "apples" in hit["before"] and "Third" in hit["after"]

    async def test_recent_notes(self, tmp_path: Path) -> None:
        today = datetime.date.today()
        mtimes = {
            "a.md": today.isoformat(),
            "Work/b.md": (today - datetime.timedelta(days=2)).isoformat(),
            "c.md": (today - datetime.timedelta(days=40)).isoformat(),
        }
        mcp, _ = _server(_vault(tmp_path, {k: f"Note {k}." for k in mtimes}, mtimes))
        recent = await _call(mcp, "recent_notes", days=7)
        assert [n["file_path"] for n in recent] == ["a.md", "Work/b.md"]
        assert recent[0]["title"] == "a" and recent[0]["passages"] == 1
        assert [n["file_path"] for n in await _call(mcp, "recent_notes", folder="Work")] == [
            "Work/b.md"
        ]

    async def test_find_related(self, tmp_path: Path) -> None:
        notes = {
            "Tomatoes.md": "Water tomatoes deeply and stake tomatoes in the garden.",
            "Peppers.md": "Water peppers deeply in the garden.",
            "Taxes.md": "File the tax return before April.",
        }
        mcp, _ = _server(_vault(tmp_path, notes))
        related = await _call(mcp, "find_related", file_path="Tomatoes.md")
        assert related[0]["file_path"] == "Peppers.md"
        assert "Tomatoes.md" not in [r["file_path"] for r in related]

    async def test_get_links(self, tmp_path: Path) -> None:
        notes = {
            "People/Ada.md": "Works on [[Engine]] and [[Nothing Yet]].",
            "Projects/Engine.md": "Owner: [[Ada]] (see [[People/Ada|her page]]).",
            "Top.md": "Plain note.",
        }
        mcp, _ = _server(_vault(tmp_path, notes))
        links = await _call(mcp, "get_links", file_path="People/Ada.md")
        assert {(lk["target"], lk["file_path"]) for lk in links["links"]} == {
            ("Engine", "Projects/Engine.md"),
            ("Nothing Yet", None),
        }
        assert links["backlinks"] == [{"file_path": "Projects/Engine.md", "count": 2}]

    async def test_list_tags(self, tmp_path: Path) -> None:
        notes = {"a.md": "#work #urgent first", "b.md": "#work second", "c.md": "none"}
        mcp, _ = _server(_vault(tmp_path, notes))
        assert await _call(mcp, "list_tags") == [
            {"tag": "work", "notes": 2},
            {"tag": "urgent", "notes": 1},
        ]


# ── The question log ────────────────────────────────────────────────────────


class TestQueryLog:
    async def test_off_by_default(self, tmp_path: Path) -> None:
        mcp, s = _server(_vault(tmp_path, {"a.md": "Some budget."}))
        await _call(mcp, "search_notes", query="budget")
        assert s.query_log_path is None and not s.db_dir.exists()

    async def test_records_calls_without_note_text(self, tmp_path: Path) -> None:
        vault = _vault(tmp_path, {"a.md": "Some budget."})
        mcp, s = _server(vault, query_log=True, machine_name="Test Mac.local")
        await _call(mcp, "search_notes", query="budget")
        await _call(mcp, "create_note", file_path="New", content="secret text")
        log = (vault / ".obsidian-search" / "Test-Mac.local" / "queries.jsonl").read_text()
        entries = [json.loads(line) for line in log.splitlines()]
        assert [e["tool"] for e in entries] == ["search_notes", "create_note"]
        assert entries[0]["arguments"] == {"query": "budget"}
        assert entries[0]["results"] == ["a.md"]
        assert "secret" not in log

    def test_a_write_failure_never_breaks_a_call(self, tmp_path: Path) -> None:
        blocker = tmp_path / "file"
        blocker.write_text("not a folder")
        QueryLog(blocker / "queries.jsonl").record("search_notes", {"query": "x"})

    def test_logs_from_every_machine_are_read_in_time_order(self, tmp_path: Path) -> None:
        for machine, at in (
            ("mini", "2026-12-02T10:00:00+00:00"),
            ("laptop", "2026-12-01T10:00:00+00:00"),
        ):
            path = tmp_path / machine / "queries.jsonl"
            path.parent.mkdir()
            path.write_text(json.dumps({"at": at, "tool": "search_notes"}) + "\n{cut off")
        assert [e["machine"] for e in read_logs(tmp_path)] == ["laptop", "mini"]

    def test_drafts_guess_from_the_notes_read_after_a_search(self) -> None:
        def entry(at: str, tool: str, **kw: Any) -> dict[str, Any]:  # noqa: ANN401
            return {"at": f"2026-12-01T10:{at}+00:00", "tool": tool, "machine": "m", **kw}

        entries = [
            entry("00:00", "search_notes", arguments={"query": "Boiler service"}, results=["x.md"]),
            entry("01:00", "get_note_content", arguments={"file_path": "Home/Boiler.md"}),
            entry("30:00", "search_notes", arguments={"query": "boiler service"}, results=["y.md"]),
            entry("31:00", "search_notes", arguments={"query": "taxes"}, results=["Tax.md"]),
        ]
        drafts = draft_questions(entries)
        assert drafts[0] == {
            "question": "Boiler service",
            "expected": ["Home/Boiler.md", "y.md"],
            "asked": 2,
            "source": "log",
        }
        assert drafts[1]["expected"] == ["Tax.md"]


# ── Evaluation: types and drafts ────────────────────────────────────────────


class TestEvaluationAdditions:
    def test_results_per_question_type(self, tmp_path: Path) -> None:
        vault = _vault(
            tmp_path,
            {"Boiler.md": "The boiler service is in October.", "Tax.md": "Taxes in April."},
        )
        questions = [
            evaluation.Question("boiler service", ("Boiler.md",), "lookup"),
            evaluation.Question("taxes", ("Tax.md",), "lookup"),
            evaluation.Question("garden", ("Garden.md",), "person"),
        ]
        s = Settings(vault_path=vault, chunk_min_tokens=1)
        report = evaluation.run(vault, questions, settings=s, embedder=_embedder())
        assert report.by_type["lookup"]["hit@1"] == 1.0
        assert report.by_type["person"]["hit@5"] == 0.0
        assert "lookup: 2 questions" in evaluation.format_report(report)

    def test_a_type_must_be_text(self, tmp_path: Path) -> None:
        f = tmp_path / "q.jsonl"
        f.write_text(json.dumps({"question": "q", "expected": ["a.md"], "type": 3}))
        with pytest.raises(ValueError, match="'type' must be text"):
            evaluation.load_questions(f)

    def test_draft_from_logs(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        log = tmp_path / ".obsidian-search" / "mini" / "queries.jsonl"
        out = tmp_path / "drafts.jsonl"
        assert evaluation.main(["--vault", str(tmp_path), "--draft-from-logs", str(out)]) == 1
        log.parent.mkdir(parents=True)
        log.write_text(
            json.dumps(
                {
                    "at": "2026-12-01T10:00:00+00:00",
                    "tool": "search_notes",
                    "arguments": {"query": "q"},
                    "results": ["a.md"],
                }
            )
            + "\n"
        )
        assert evaluation.main(["--vault", str(tmp_path), "--draft-from-logs", str(out)]) == 0
        assert json.loads(out.read_text())["expected"] == ["a.md"]
        assert "1 drafts" in capsys.readouterr().out

    def test_questions_are_required_otherwise(self, tmp_path: Path) -> None:
        with pytest.raises(SystemExit):
            evaluation.main(["--vault", str(tmp_path)])


def test_store_helpers_on_an_empty_document(tmp_path: Path) -> None:
    store = VectorStore(tmp_path / "t.db")
    store.initialize(dims=DIMS)
    assert store.document_vectors("/nowhere.md").size == 0
    assert store.passages_around("/nowhere.md", 0) == {}
    assert store.recent_documents(time.time() - 60) == []
