"""An opt-in record of what was asked of the server, for measuring search.

With ``OBSIDIAN_SEARCH_QUERY_LOG=true`` every tool call is appended as one JSON
line to ``<vault>/.obsidian-search/<machine>/queries.jsonl``: when, which tool,
its arguments (never note text: ``content`` is left out) and, for searches,
the documents returned. Each Mac writes only its own file, so the vault's sync
brings them together without two machines ever writing the same one.
``obsidian-search-eval --draft-from-logs`` turns them into test questions.
"""

from __future__ import annotations

import datetime
import json
import logging
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: Arguments never written to the log: the text of a note being written.
PRIVATE_ARGUMENTS = frozenset({"content"})


class QueryLog:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.path is not None

    def record(
        self,
        tool: str,
        arguments: dict[str, Any],
        results: list[str] | None = None,
        ms: float | None = None,
    ) -> None:
        """Append one call; a failure to write is logged, never raised."""
        if self.path is None:
            return
        entry: dict[str, Any] = {
            "at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
            "tool": tool,
            "arguments": {
                k: v for k, v in arguments.items() if v is not None and k not in PRIVATE_ARGUMENTS
            },
        }
        if results is not None:
            entry["results"] = results[:10]
        if ms is not None:
            entry["ms"] = round(ms)
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as exc:
            logger.warning("Could not write the query log %s: %s", self.path, exc)


def read_logs(index_dir: Path) -> Iterator[dict[str, Any]]:
    """Every logged call from every machine's log under *index_dir*, oldest first."""
    entries: list[dict[str, Any]] = []
    for path in sorted(index_dir.glob("*/queries.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue  # a line cut short by a sync or a crash
            if isinstance(entry, dict):
                entry["machine"] = path.parent.name
                entries.append(entry)
    yield from sorted(entries, key=lambda e: str(e.get("at", "")))


def draft_questions(entries: list[dict[str, Any]], window_s: int = 600) -> list[dict[str, Any]]:
    """Test-question drafts from logged searches, most asked first.

    The expected notes are a guess for a person to check: the notes read with
    get_note_content within *window_s* after the search on the same machine, or
    else the search's top result.
    """
    drafts: dict[str, dict[str, Any]] = {}
    for i, entry in enumerate(entries):
        if entry.get("tool") != "search_notes":
            continue
        query = str(entry.get("arguments", {}).get("query", "")).strip()
        if not query:
            continue
        at = _time(entry)
        read: list[str] = []
        for later in entries[i + 1 :]:
            if later.get("machine") != entry.get("machine") or _time(later) - at > window_s:
                break
            if later.get("tool") == "search_notes":
                break
            path = later.get("arguments", {}).get("file_path")
            if later.get("tool") == "get_note_content" and path and path not in read:
                read.append(path)
        guess = read or list(entry.get("results", []))[:1]
        draft = drafts.setdefault(
            query.lower(), {"question": query, "expected": [], "asked": 0, "source": "log"}
        )
        draft["asked"] += 1
        draft["expected"] = list(dict.fromkeys([*draft["expected"], *guess]))
    return sorted(drafts.values(), key=lambda d: -int(d["asked"]))


def _time(entry: dict[str, Any]) -> float:
    try:
        return datetime.datetime.fromisoformat(str(entry["at"])).timestamp()
    except (KeyError, ValueError):
        return 0.0
