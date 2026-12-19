"""Obsidian wikilinks: parse them, resolve them to vault files, find backlinks.

``[[Note]]``, ``[[Folder/Note]]``, ``[[Note#Heading]]``, ``[[Note|shown text]]``
and embeds ``![[image.png]]``. A bare name resolves the way Obsidian resolves it:
to the file with that name, preferring one in the linking note's own folder and
then the shortest path when several share it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath

_FENCE = re.compile(r"^(```|~~~).*?^\1[ \t]*$", re.M | re.S)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_WIKILINK = re.compile(r"(!?)\[\[([^\[\]|#^\n]+)(?:#([^\[\]|\n]*))?(?:\|([^\[\]\n]*))?\]\]")


@dataclass(frozen=True)
class Link:
    target: str
    heading: str | None = None
    alias: str | None = None
    embed: bool = False


def parse_links(text: str) -> list[Link]:
    """Every wikilink in *text*, in order, ignoring code blocks and inline code."""
    text = _INLINE_CODE.sub("", _FENCE.sub("", text))
    return [
        Link(
            target=m.group(2).strip(),
            heading=(m.group(3) or "").strip() or None,
            alias=(m.group(4) or "").strip() or None,
            embed=m.group(1) == "!",
        )
        for m in _WIKILINK.finditer(text)
        if m.group(2).strip()
    ]


class LinkResolver:
    """Resolves link targets against the vault's files (vault-relative paths)."""

    def __init__(self, files: Iterable[str]) -> None:
        self._by_name: dict[str, list[str]] = {}
        self._by_path: dict[str, str] = {}
        for path in files:
            p = PurePosixPath(path)
            for key in (p.name.lower(), p.stem.lower() if p.suffix.lower() == ".md" else None):
                if key:
                    self._by_name.setdefault(key, []).append(path)
            self._by_path[path.lower()] = path
            if p.suffix.lower() == ".md":
                self._by_path[str(p.with_suffix("")).lower()] = path

    def resolve(self, target: str, source: str = "") -> str | None:
        """The file *target* points to from the note at *source*, or None."""
        key = target.strip().lstrip("/").lower()
        if "/" in key:
            exact = self._by_path.get(key)
            if exact:
                return exact
            # A partial path matches any file whose path ends with it.
            ends = [p for k, p in self._by_path.items() if k.endswith("/" + key)]
            return min(ends, key=lambda p: (p.count("/"), p)) if ends else None
        candidates = self._by_name.get(key, [])
        if not candidates:
            return None
        folder = str(PurePosixPath(source).parent)
        return min(
            candidates,
            key=lambda p: (str(PurePosixPath(p).parent) != folder, p.count("/"), p),
        )


def backlinks(
    target: str, notes: Iterable[tuple[str, str]], resolver: LinkResolver
) -> list[tuple[str, int]]:
    """Notes linking to *target* and how many times, most first.

    *notes* is (vault-relative path, text) pairs.
    """
    found: list[tuple[str, int]] = []
    for path, text in notes:
        if path == target:
            continue
        count = sum(
            1 for link in parse_links(text) if resolver.resolve(link.target, path) == target
        )
        if count:
            found.append((path, count))
    return sorted(found, key=lambda item: (-item[1], item[0]))
