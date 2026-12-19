"""Retrieval evaluation: how often search puts the right note near the top.

    obsidian-search-eval --vault PATH --questions FILE [--json OUT]

The questions file is JSON Lines, one object per line::

    {"question": "when did I service the boiler?", "expected": ["Home/Boiler.md"],
     "type": "lookup"}

``expected`` lists vault-relative paths (or URLs). A question is answered at
rank *r* when one of them is the *r*-th distinct document in the results; the
report gives hit@1/3/5/10 and the mean reciprocal rank over the top 10, overall
and per ``type`` when questions carry one (person, timeline, lookup, ...).

``--draft-from-logs FILE`` turns the server's opt-in question logs into drafts
of such lines, with a guess at the expected notes for a person to check.

The index is built from scratch in a temporary directory, never in the vault,
so the vault's own index is untouched and every run measures the chunking and
embedding code as it is now. Keep the questions file outside the repository:
it describes your notes.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from obsidian_search.config import Settings
from obsidian_search.ingestion.pipeline import IndexingPipeline, iter_vault_files
from obsidian_search.models import SearchResult
from obsidian_search.store.vector_store import VectorStore

CUTOFFS = (1, 3, 5, 10)


class _Searches(Protocol):
    def search(self, query: str, top_k: int | None = None) -> list[SearchResult]: ...


@dataclass(frozen=True)
class Question:
    question: str
    expected: tuple[str, ...]
    type: str | None = None


@dataclass
class IndexReport:
    documents: int = 0
    chunks: int = 0
    failed: list[str] = field(default_factory=list)
    seconds: float = 0.0
    over_limit: int = 0
    token_limit: int | None = None


@dataclass
class Answer:
    question: str
    expected: list[str]
    rank: int | None
    top: list[str]
    type: str | None = None


@dataclass
class Report:
    label: str
    questions: int
    hits: dict[str, float]
    mrr: float
    index: IndexReport
    answers: list[Answer]
    by_type: dict[str, dict[str, float]] = field(default_factory=dict)


def load_questions(path: Path) -> list[Question]:
    """Read and check a JSON Lines questions file; blank lines are skipped."""
    questions: list[Question] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{number}: not JSON ({exc.msg})") from exc
        question, expected = row.get("question"), row.get("expected")
        if not isinstance(question, str) or not question.strip():
            raise ValueError(f"{path}:{number}: needs a non-empty 'question'")
        if (
            not isinstance(expected, list)
            or not expected
            or not all(isinstance(e, str) and e for e in expected)
        ):
            raise ValueError(f"{path}:{number}: 'expected' must be a list of paths")
        kind = row.get("type")
        if kind is not None and not isinstance(kind, str):
            raise ValueError(f"{path}:{number}: 'type' must be text")
        questions.append(Question(question.strip(), tuple(expected), kind or None))
    if not questions:
        raise ValueError(f"{path}: no questions")
    return questions


def rank_documents(results: Iterable[SearchResult], settings: Settings) -> list[str]:
    """Distinct documents in the order their best passage appears."""
    seen: dict[str, None] = {}
    for result in results:
        seen.setdefault(settings.relative_path(result.url or result.file_path), None)
    return list(seen)


def evaluate(
    questions: Sequence[Question],
    searcher: _Searches,
    settings: Settings,
    candidates: int = 50,
) -> tuple[dict[str, float], float, list[Answer]]:
    """Ask every question; return hit rates per cutoff, MRR@10 and each answer."""
    answers: list[Answer] = []
    for q in questions:
        documents = rank_documents(searcher.search(q.question, top_k=candidates), settings)
        expected = {e.lstrip("/") for e in q.expected}
        rank = next((i for i, d in enumerate(documents, 1) if d in expected), None)
        answers.append(Answer(q.question, sorted(expected), rank, documents[:5], q.type))
    return _hits(answers), _mrr(answers), answers


def _hits(answers: Sequence[Answer]) -> dict[str, float]:
    n = len(answers) or 1
    return {
        f"hit@{k}": sum(1 for a in answers if a.rank is not None and a.rank <= k) / n
        for k in CUTOFFS
    }


def _mrr(answers: Sequence[Answer]) -> float:
    n = len(answers) or 1
    return sum(1 / a.rank for a in answers if a.rank is not None and a.rank <= 10) / n


def by_type(answers: Sequence[Answer]) -> dict[str, dict[str, float]]:
    """hit@1, hit@5 and MRR@10 for each question type, when questions have types."""
    groups: dict[str, list[Answer]] = {}
    for a in answers:
        if a.type:
            groups.setdefault(a.type, []).append(a)
    return {
        kind: {
            "questions": len(group),
            "hit@1": _hits(group)["hit@1"],
            "hit@5": _hits(group)["hit@5"],
            "mrr": _mrr(group),
        }
        for kind, group in sorted(groups.items())
    }


def build_index(
    settings: Settings,
    pipeline: IndexingPipeline,
    store: VectorStore,
    count_tokens: Callable[[str], int] | None = None,
    token_limit: int | None = None,
) -> IndexReport:
    """Index every vault file into *store*; a file that fails is recorded, not fatal."""
    report = IndexReport(token_limit=token_limit)
    started = time.monotonic()
    for path in iter_vault_files(settings):
        try:
            pipeline.index_file(path)
        except Exception:  # noqa: BLE001 — the report says which files failed
            report.failed.append(settings.relative_path(str(path)))
    report.seconds = round(time.monotonic() - started, 1)
    stats = store.stats()
    report.documents, report.chunks = stats["total_documents"], stats["total_chunks"]
    if count_tokens is not None and token_limit is not None:
        report.over_limit = sum(1 for t in store.chunk_texts() if count_tokens(t) > token_limit)
    return report


def format_report(report: Report) -> str:
    idx = report.index
    lines = [
        f"{report.label}: {report.questions} questions",
        "  "
        + "  ".join(f"{k} {v:.0%}" for k, v in report.hits.items())
        + f"  MRR@10 {report.mrr:.3f}",
        f"  index: {idx.documents} documents, {idx.chunks} chunks in {idx.seconds}s"
        + (f", {len(idx.failed)} failed" if idx.failed else ""),
    ]
    if idx.token_limit is not None:
        lines.append(f"  chunks longer than the model's {idx.token_limit} tokens: {idx.over_limit}")
    for kind, m in report.by_type.items():
        lines.append(
            f"  {kind}: {m['questions']:.0f} questions, hit@1 {m['hit@1']:.0%}, "
            f"hit@5 {m['hit@5']:.0%}, MRR@10 {m['mrr']:.3f}"
        )
    missed = [a for a in report.answers if a.rank is None or a.rank > 5]
    if missed:
        lines.append(f"  not in the top 5 ({len(missed)}):")
        lines += [f"    [{a.rank or '-'}] {a.question}" for a in missed]
    return "\n".join(lines)


def run(
    vault: Path,
    questions: Sequence[Question],
    label: str = "current",
    settings: Settings | None = None,
    embedder: Any = None,  # noqa: ANN401 — an Embedder, or a stand-in in tests
) -> Report:
    """Build a throwaway index of *vault* and score *questions* against it."""
    from obsidian_search.search.searcher import Searcher

    settings = settings or Settings(vault_path=vault)
    if embedder is None:
        from obsidian_search.embedding.embedder import Embedder

        embedder = Embedder(
            model_name=settings.embedding_model,
            device=settings.device,
            batch_size=settings.embedding_batch_size,
        )
        model = embedder.load()
        count_tokens = lambda text: len(model.tokenizer(text)["input_ids"])  # noqa: E731
        token_limit: int | None = model.max_seq_length
    else:
        count_tokens, token_limit = None, None

    with tempfile.TemporaryDirectory(prefix="obsidian-search-eval-") as tmp:
        store = VectorStore(Path(tmp) / "eval.db")
        store.initialize(
            dims=embedder.dims,
            profile=getattr(embedder, "profile", None),
            legacy_profile=getattr(embedder, "legacy_profile", None),
        )
        try:
            pipeline = IndexingPipeline(settings=settings, store=store, embedder=embedder)
            index = build_index(settings, pipeline, store, count_tokens, token_limit)
            searcher = Searcher(settings=settings, store=store, embedder=embedder)
            hits, mrr, answers = evaluate(questions, searcher, settings, settings.rerank_candidates)
        finally:
            store.close()
    return Report(label, len(questions), hits, mrr, index, answers, by_type(answers))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="obsidian-search-eval",
        description="Score retrieval on a vault with a file of questions and expected notes.",
    )
    parser.add_argument("--vault", type=Path, required=True, help="the Obsidian vault")
    parser.add_argument("--questions", type=Path, help="JSON Lines file")
    parser.add_argument("--label", default="current", help="a name for this run")
    parser.add_argument("--json", type=Path, help="also write the full report here")
    parser.add_argument(
        "--draft-from-logs",
        type=Path,
        metavar="FILE",
        help="write test-question drafts from the vault's question logs to FILE, and stop",
    )
    args = parser.parse_args(argv)
    if args.draft_from_logs:
        return _draft(args.vault, args.draft_from_logs)
    if args.questions is None:
        parser.error("--questions is required unless --draft-from-logs is given")
    try:
        questions = load_questions(args.questions)
    except (OSError, ValueError) as exc:
        print(f"obsidian-search-eval: {exc}", file=sys.stderr)
        return 2
    report = run(args.vault, questions, label=args.label)
    print(format_report(report))
    if args.json:
        args.json.write_text(json.dumps(asdict(report), indent=1), encoding="utf-8")
    return 0


def _draft(vault: Path, out: Path) -> int:
    from obsidian_search.querylog import draft_questions, read_logs

    index_dir = Settings(vault_path=vault).db_dir
    drafts = draft_questions(list(read_logs(index_dir)))
    if not drafts:
        print(f"obsidian-search-eval: no logged searches under {index_dir}", file=sys.stderr)
        return 1
    out.write_text("".join(json.dumps(d, ensure_ascii=False) + "\n" for d in drafts), "utf-8")
    print(f"{len(drafts)} drafts written to {out}: check each 'expected' before using them")
    return 0


if __name__ == "__main__":
    sys.exit(main())
