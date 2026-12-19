"""The retrieval evaluation: question files, note-level ranking, metrics, the run."""

from __future__ import annotations

import json
import zlib
from pathlib import Path

import numpy as np
import pytest
from obsidian_search import evaluation
from obsidian_search.config import Settings
from obsidian_search.embedding.embedder import Embedder
from obsidian_search.evaluation import (
    Question,
    evaluate,
    format_report,
    load_questions,
    rank_documents,
)
from obsidian_search.models import SearchResult, SourceType

DIMS = 512


def _result(path: str, score: float = 0.5) -> SearchResult:
    return SearchResult(
        chunk_id=f"{path}:0",
        content="x",
        score=score,
        source_type=SourceType.MARKDOWN,
        file_path=path,
    )


def _word_embedder() -> Embedder:
    """Bag-of-words vectors: a question shares words with the note it is about."""

    def encode(texts: list[str]) -> np.ndarray:
        vecs = np.zeros((len(texts), DIMS), dtype=np.float32)
        for i, text in enumerate(texts):
            for word in text.lower().split():
                # crc32, not hash(): str hashes change between runs.
                vecs[i, zlib.crc32(word.strip(".,?#").encode()) % DIMS] += 1.0
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        return vecs / np.where(norms == 0, 1, norms)

    e = Embedder.__new__(Embedder)
    e.dims = DIMS
    e.encode = encode  # type: ignore[method-assign]
    e.encode_documents = encode  # type: ignore[method-assign]
    e.encode_query = lambda q: encode([q])[0]  # type: ignore[method-assign]
    return e


class TestLoadQuestions:
    def test_reads_json_lines(self, tmp_path: Path) -> None:
        f = tmp_path / "q.jsonl"
        f.write_text(
            json.dumps({"question": " where? ", "expected": ["a.md"]})
            + "\n\n"
            + json.dumps({"question": "who?", "expected": ["b.md", "c.md"]})
            + "\n"
        )
        assert load_questions(f) == [
            Question("where?", ("a.md",)),
            Question("who?", ("b.md", "c.md")),
        ]

    @pytest.mark.parametrize(
        ("line", "message"),
        [
            ("not json", "not JSON"),
            ('{"expected": ["a.md"]}', "question"),
            ('{"question": "q", "expected": []}', "expected"),
            ('{"question": "q", "expected": "a.md"}', "expected"),
        ],
    )
    def test_says_which_line_is_wrong(self, tmp_path: Path, line: str, message: str) -> None:
        f = tmp_path / "q.jsonl"
        f.write_text(json.dumps({"question": "fine", "expected": ["a.md"]}) + "\n" + line)
        with pytest.raises(ValueError, match=rf"q\.jsonl:2: .*{message}"):
            load_questions(f)

    def test_an_empty_file_is_an_error(self, tmp_path: Path) -> None:
        f = tmp_path / "q.jsonl"
        f.write_text("\n")
        with pytest.raises(ValueError, match="no questions"):
            load_questions(f)


class TestRanking:
    def test_documents_are_distinct_relative_and_in_order(self, tmp_path: Path) -> None:
        s = Settings(vault_path=tmp_path)
        results = [
            _result(str(tmp_path / "b.md")),
            _result(str(tmp_path / "a.md")),
            _result(str(tmp_path / "b.md")),
        ]
        assert rank_documents(results, s) == ["b.md", "a.md"]

    def test_metrics(self, tmp_path: Path) -> None:
        s = Settings(vault_path=tmp_path)
        answers = {
            "first": ["a.md", "x.md"],
            "third": ["x.md", "y.md", "a.md"],
            "missing": ["x.md"],
        }

        class Searcher:
            def search(self, query: str, top_k: int | None = None) -> list[SearchResult]:
                return [_result(str(tmp_path / p)) for p in answers[query]]

        questions = [Question(q, ("a.md",)) for q in answers]
        hits, mrr, ranked = evaluate(questions, Searcher(), s)
        assert [a.rank for a in ranked] == [1, 3, None]
        assert hits == {"hit@1": 1 / 3, "hit@3": 2 / 3, "hit@5": 2 / 3, "hit@10": 2 / 3}
        assert mrr == pytest.approx((1 + 1 / 3) / 3)


class TestRun:
    def test_scores_a_vault_without_touching_its_index(self, tmp_path: Path) -> None:
        vault = tmp_path / "vault"
        (vault / "Garden").mkdir(parents=True)
        (vault / "Garden/Tomatoes.md").write_text(
            "# Tomatoes\n\nStake the tomatoes and water them deeply twice a week.\n"
        )
        (vault / "Boiler.md").write_text(
            "# Boiler\n\nThe boiler service is booked every October with the plumber.\n"
        )
        questions = [
            Question("when is the boiler service booked", ("Boiler.md",)),
            Question("how often to water the tomatoes", ("Garden/Tomatoes.md",)),
        ]
        settings = Settings(vault_path=vault, chunk_min_tokens=1)
        report = evaluation.run(vault, questions, settings=settings, embedder=_word_embedder())

        assert report.index.documents == 2 and not report.index.failed
        assert report.hits["hit@1"] == 1.0 and report.mrr == 1.0
        assert not (vault / ".obsidian-search").exists()
        assert "2 questions" in format_report(report)

    def test_a_file_that_fails_is_reported_not_fatal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        vault = tmp_path / "vault"
        vault.mkdir()
        (vault / "ok.md").write_text("# Fine\n\nA perfectly ordinary note about nothing.\n")
        (vault / "bad.md").write_text("# Bad\n\nThis one will fail.\n")
        real = evaluation.IndexingPipeline.index_file

        def flaky(self: object, path: Path) -> object:
            if path.name == "bad.md":
                raise RuntimeError("boom")
            return real(self, path)  # type: ignore[arg-type]

        monkeypatch.setattr(evaluation.IndexingPipeline, "index_file", flaky)
        report = evaluation.run(
            vault,
            [Question("ordinary note", ("ok.md",))],
            settings=Settings(vault_path=vault, chunk_min_tokens=1),
            embedder=_word_embedder(),
        )
        assert report.index.failed == ["bad.md"]
        assert "1 failed" in format_report(report)


class TestMain:
    def test_a_bad_questions_file_exits_2(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        f = tmp_path / "q.jsonl"
        f.write_text("nope")
        assert evaluation.main(["--vault", str(tmp_path), "--questions", str(f)]) == 2
        assert "not JSON" in capsys.readouterr().err

    def test_prints_and_writes_the_report(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        vault = tmp_path / "vault"
        vault.mkdir()
        (vault / "n.md").write_text("# Note\n\nSomething worth finding again later on.\n")
        q = tmp_path / "q.jsonl"
        q.write_text(json.dumps({"question": "worth finding", "expected": ["n.md"]}))
        out = tmp_path / "report.json"
        real_run = evaluation.run
        monkeypatch.setattr(
            evaluation,
            "run",
            lambda v, qs, label: real_run(
                v,
                qs,
                label=label,
                settings=Settings(vault_path=v, chunk_min_tokens=1),
                embedder=_word_embedder(),
            ),
        )
        argv = ["--vault", str(vault), "--questions", str(q), "--label", "t", "--json", str(out)]
        assert evaluation.main(argv) == 0
        assert "t: 1 questions" in capsys.readouterr().out
        assert json.loads(out.read_text())["hits"]["hit@1"] == 1.0
