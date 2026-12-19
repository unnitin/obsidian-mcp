"""Header-hierarchy markdown chunker with special block detection."""

from __future__ import annotations

import datetime
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import frontmatter

from obsidian_search.models import Chunk, ChunkId, SourceType

logger = logging.getLogger(__name__)

# Rough token estimate: 1 token ≈ 4 characters
_CHARS_PER_TOKEN = 4

_TABLE_ROW = re.compile(r"^\s*\|")
_MERMAID_OPEN = re.compile(r"^```mermaid\s*$")
_FENCE_CLOSE = re.compile(r"^```\s*$")
_CALLOUT = re.compile(r"^>\s*\[!([\w-]+)\]")
_FIGURE = re.compile(r"!\[\[([^\]]+)\]\]")
_HEADER = re.compile(r"^(#{1,6})\s+(.+)")
_FENCE_OPEN = re.compile(r"^```")
_INLINE_CODE = re.compile(r"`[^`]*`")
_FRONTMATTER = re.compile(r"\A---[ \t]*\n.*?\n---[ \t]*(?:\n|\Z)", re.S)

TokenCounter = Callable[[str], int]

# Obsidian inline tags: letters, digits, _, -, / — and at least one character
# that is not a digit, so "#2024" is not a tag but "#q1-2024" is. The lookbehind
# keeps "foo#bar", "##heading" and "page#fragment" from matching.
_INLINE_TAG = re.compile(r"(?<![\w#/])#([\w/-]*[A-Za-z_/-][\w/-]*)")


def _normalize_tags(value: Any) -> list[str]:  # noqa: ANN401
    """Coerce a frontmatter tags value into a clean list of tag strings.

    YAML gives us whatever the note author wrote: ``tags: work`` is a string,
    ``tags: [a, b]`` a list, ``tags: a, b`` a single comma-joined string. The
    old code annotated the value as list[str] without converting it, so a
    scalar stayed a string and tag filtering did substring matching against it
    — filtering for "or" matched a note tagged "work".
    """
    if value is None:
        return []
    if isinstance(value, str):
        parts = re.split(r"[,\s]+", value)
    elif isinstance(value, list | tuple | set):
        parts = []
        for item in value:
            if item is None:
                continue
            parts.extend(re.split(r"[,\s]+", str(item)))
    else:
        parts = [str(value)]

    tags: list[str] = []
    seen: set[str] = set()
    for part in parts:
        tag = part.strip().lstrip("#").strip("/")
        if tag and tag not in seen:
            seen.add(tag)
            tags.append(tag)
    return tags


def _without_code(body: str) -> str:
    """Drop fenced blocks and inline code, so they cannot yield phantom tags."""
    kept: list[str] = []
    in_fence = False
    for line in body.splitlines():
        if _FENCE_OPEN.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            kept.append(_INLINE_CODE.sub(" ", line))
    return "\n".join(kept)


def _inline_tags(body: str) -> list[str]:
    """Tags written inline in the note body, e.g. "about #machine-learning".

    This is the dominant way Obsidian notes are tagged, and it was not indexed
    at all — only frontmatter was read.
    """
    return _normalize_tags(_INLINE_TAG.findall(_without_code(body)))


@dataclass
class _Section:
    header_path: str
    lines: list[str] = field(default_factory=list)
    level: int = 0


@dataclass
class _Piece:
    """A chunk's text before its context and heading are put in front of it."""

    header: str
    text: str
    meta: dict[str, Any]


@dataclass
class _Block:
    """A homogeneous run of lines within a section."""

    kind: str  # "mermaid" | "table" | "callout" | "prose"
    lines: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(self.lines).strip()


def _tokens(text: str) -> int:
    return max(1, len(text) // _CHARS_PER_TOKEN)


def _json_safe(value: Any) -> Any:  # noqa: ANN401
    """Frontmatter as JSON can store it: YAML dates become ISO strings, sets lists."""
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, datetime.date | datetime.time):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [_json_safe(v) for v in value]
    return str(value)


def _read_frontmatter(content: str, file_path: str) -> tuple[str, dict[str, Any]]:
    """Split a note into its body and its frontmatter, made JSON-safe.

    Frontmatter that isn't valid YAML used to raise, and the note was never
    indexed at all. Its body is still worth finding, so the block is dropped
    and the note indexed without metadata.
    """
    try:
        post = frontmatter.loads(content)
    except Exception as exc:  # yaml raises several unrelated error types
        logger.warning("Ignoring frontmatter that is not valid YAML in %s: %s", file_path, exc)
        return _FRONTMATTER.sub("", content, count=1), {}
    metadata = post.metadata if isinstance(post.metadata, dict) else {}
    return post.content, {str(k): _json_safe(v) for k, v in metadata.items()}


def _compose(*parts: str) -> str:
    """Join the non-empty parts of a chunk's text with blank lines."""
    return "\n\n".join(p for p in parts if p)


def _hard_split(text: str, max_tokens: int, count: TokenCounter = _tokens) -> list[str]:
    """Cut *text* into pieces of at most *max_tokens*: by line, then by word.

    The last resort for text with no sentence boundaries to split on, such as a
    long bullet list, a table row or a diagram, so no chunk runs past what the
    embedding model reads.
    """
    if count(text) <= max_tokens:
        return [text]
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) > 1:
        units, sep = lines, "\n"
    else:
        units, sep = text.split(), " "
    if len(units) <= 1:  # a single enormous word: cut by characters
        return [text[i : i + max_tokens] for i in range(0, len(text), max_tokens)]
    pieces: list[str] = []
    current: list[str] = []
    for unit in units:
        if current and count(sep.join([*current, unit])) > max_tokens:
            pieces.append(sep.join(current))
            current = []
        current.append(unit)
    if current:
        pieces.append(sep.join(current))
    return [part for piece in pieces for part in _hard_split(piece, max_tokens, count)]


def _split_sentences(
    text: str, max_tokens: int, overlap_tokens: int, count: TokenCounter = _tokens
) -> list[str]:
    """Split text into overlapping sentence-boundary chunks of at most *max_tokens*."""
    sentences: list[str] | None = None
    try:
        import nltk

        try:
            sentences = nltk.sent_tokenize(text)
        except LookupError:
            # First use downloads the tokeniser. This runs inside indexing, on
            # watcher threads, so a failure here (offline, proxy, read-only
            # cache) must degrade rather than abort the whole file — the retry
            # used to be unguarded and its LookupError propagated out.
            try:
                nltk.download("punkt_tab", quiet=True)
                sentences = nltk.sent_tokenize(text)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "NLTK sentence tokeniser unavailable; falling back to "
                    "regex sentence splitting for this document"
                )
    except ImportError:
        pass

    if sentences is None:
        # Fallback: split on sentence-ending punctuation
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]

    # A "sentence" can be a whole bullet list with no full stops in it.
    sentences = [piece for s in sentences for piece in _hard_split(s, max_tokens, count)]

    chunks: list[str] = []
    current: list[str] = []
    current_tokens = 0
    overlap_buf: list[str] = []

    for sent in sentences:
        st = count(sent)
        if current_tokens + st > max_tokens and current:
            chunks.append(" ".join(current))
            # Keep overlap
            overlap_buf = []
            overlap_total = 0
            for s in reversed(current):
                if overlap_total + count(s) <= overlap_tokens:
                    overlap_buf.insert(0, s)
                    overlap_total += count(s)
                else:
                    break
            current = overlap_buf[:]
            current_tokens = overlap_total
        current.append(sent)
        current_tokens += st

    if current:
        chunks.append(" ".join(current))

    return chunks or [text]


class MarkdownChunker:
    def __init__(
        self,
        max_tokens: int = 512,
        min_tokens: int = 64,
        overlap_tokens: int = 50,
        count_tokens: TokenCounter | None = None,
    ) -> None:
        self.max_tokens = max_tokens
        self.min_tokens = min_tokens
        self.overlap_tokens = overlap_tokens
        # The embedding model's own tokenizer when there is one; the 4-characters
        # estimate undercounts markdown, links and numbers.
        self._count: TokenCounter = count_tokens or _tokens

    def chunk(self, content: str, file_path: str, mtime: float, context: str = "") -> list[Chunk]:
        """Chunk a note. *context* (the note's folder and title) heads every chunk,
        so a passage carries where it came from into its embedding and into the
        keyword index; the size limit counts it."""
        body, metadata = _read_frontmatter(content, file_path)

        # Frontmatter and inline tags both count, and both need normalising.
        tags: list[str] = _normalize_tags(metadata.get("tags"))
        for tag in _inline_tags(body):
            if tag not in tags:
                tags.append(tag)

        pieces: list[_Piece] = []
        for section in self._split_sections(body):
            text = "\n".join(section.lines).strip()
            if not text:
                continue
            header = section.header_path
            budget = self._budget(context, header)
            for ct, block_meta in self._process_block(text, header, budget):
                ct = ct.strip()
                if ct:
                    pieces.append(_Piece(header, ct, block_meta))

        # Merge tiny trailing pieces into their predecessor
        return [
            Chunk(
                id=ChunkId.generate(file_path, idx),
                source_type=SourceType.MARKDOWN,
                file_path=file_path,
                header_path=piece.header or None,
                content=_compose(context, piece.header, piece.text),
                mtime=mtime,
                chunk_index=idx,
                metadata={
                    "tags": tags,
                    **{k: v for k, v in metadata.items() if k != "tags"},
                    **piece.meta,
                },
            )
            for idx, piece in enumerate(self._merge_small(pieces, context))
        ]

    def _budget(self, context: str, header: str) -> int:
        """Tokens left for a chunk's text once its context and heading are counted."""
        prefix = _compose(context, header)
        room = self.max_tokens - (self._count(prefix) + 2 if prefix else 0)
        return max(room, self.max_tokens // 4)

    # ── Internals ─────────────────────────────────────────────────────────────

    def _split_sections(self, body: str) -> list[_Section]:
        """Walk lines and split on ATX headers, building breadcrumb paths."""
        lines = body.splitlines()
        sections: list[_Section] = []
        current = _Section(header_path="", level=0)
        header_stack: list[tuple[int, str]] = []  # (level, title)

        in_fence = False

        for line in lines:
            # Track fenced code blocks — don't parse headers inside them
            if _FENCE_CLOSE.match(line) and in_fence:
                in_fence = False
                current.lines.append(line)
                continue
            if re.match(r"^```", line) and not in_fence:
                in_fence = True
                current.lines.append(line)
                continue
            if in_fence:
                current.lines.append(line)
                continue

            m = _HEADER.match(line)
            if m:
                if current.lines or current.header_path:
                    sections.append(current)
                level = len(m.group(1))
                title = m.group(2).strip()
                # Pop stack to current level
                header_stack = [(lvl, t) for lvl, t in header_stack if lvl < level]
                header_stack.append((level, title))
                path = " > ".join(t for _, t in header_stack)
                current = _Section(header_path=path, level=level)
            else:
                current.lines.append(line)

        if current.lines or current.header_path:
            sections.append(current)

        return sections

    def _split_blocks(self, text: str) -> list[_Block]:
        """Split a section into runs of one block type each.

        Detection used to run against the whole section, so a table or diagram
        only registered when it was the *only* thing in that section. One line
        of prose above a table meant the table fell through to sentence
        splitting and its rows were shredded across chunks.
        """
        lines = text.splitlines()
        blocks: list[_Block] = []
        i = 0
        n = len(lines)

        def _starts_special(line: str) -> bool:
            return bool(
                _MERMAID_OPEN.match(line)
                or _FENCE_OPEN.match(line)
                or _TABLE_ROW.match(line)
                or _CALLOUT.match(line)
            )

        while i < n:
            line = lines[i]

            if _MERMAID_OPEN.match(line):
                j = i + 1
                while j < n and not _FENCE_CLOSE.match(lines[j]):
                    j += 1
                blocks.append(_Block("mermaid", lines[i : min(j + 1, n)]))
                i = j + 1
                continue

            if _FENCE_OPEN.match(line):
                # A non-mermaid code fence belongs with the prose around it, and
                # must be consumed whole so a "|" inside it is not read as a table.
                j = i + 1
                while j < n and not _FENCE_CLOSE.match(lines[j]):
                    j += 1
                end = min(j + 1, n)
                while end < n and not _starts_special(lines[end]):
                    end += 1
                blocks.append(_Block("prose", lines[i:end]))
                i = end
                continue

            if _TABLE_ROW.match(line):
                j = i
                while j < n and _TABLE_ROW.match(lines[j]):
                    j += 1
                blocks.append(_Block("table", lines[i:j]))
                i = j
                continue

            if _CALLOUT.match(line):
                j = i
                while j < n and lines[j].lstrip().startswith(">"):
                    j += 1
                blocks.append(_Block("callout", lines[i:j]))
                i = j
                continue

            j = i + 1
            while j < n and not _starts_special(lines[j]):
                j += 1
            blocks.append(_Block("prose", lines[i:j]))
            i = j

        return [b for b in blocks if b.text]

    def _process_block(
        self, text: str, header: str, budget: int | None = None
    ) -> list[tuple[str, dict[str, Any]]]:
        """Chunk one section, handling each block inside it on its own terms.

        Returns a list of (chunk_text, extra_metadata) pairs. extra_metadata is
        merged into the chunk's metadata dict, carrying chunk_type, callout_type,
        and figure_name where applicable.
        """
        budget = budget or self.max_tokens
        pairs: list[tuple[str, dict[str, Any]]] = []
        for block in self._split_blocks(text):
            for piece, meta in self._process_single_block(block, budget):
                # Whatever the block kind, no piece may run past the budget.
                pairs.extend((part, meta) for part in _hard_split(piece, budget, self._count))
        return pairs

    def _process_single_block(
        self, block: _Block, budget: int | None = None
    ) -> list[tuple[str, dict[str, Any]]]:
        budget = budget or self.max_tokens
        text = block.text

        # Mermaid diagram — index DSL as atomic chunk
        if block.kind == "mermaid":
            return [(text, {"chunk_type": "mermaid"})]

        # Table — atomic; split on row boundaries if oversized
        if block.kind == "table":
            return [(t, {"chunk_type": "table"}) for t in self._split_table(text, budget)]

        # Callout block
        if block.kind == "callout":
            m = _CALLOUT.match(block.lines[0])
            meta: dict[str, Any] = {"chunk_type": "callout"}
            if m:
                meta["callout_type"] = m.group(1).lower()
            return [(text, meta)]

        # Figure embed — keep surrounding context
        fig = _FIGURE.search(text)
        if fig:
            return [(text, {"chunk_type": "figure_context", "figure_name": fig.group(1)})]

        # Regular text — split if too long
        if self._count(text) <= budget:
            return [(text, {})]

        return [(t, {}) for t in _split_sentences(text, budget, self.overlap_tokens, self._count)]

    def _split_table(self, text: str, budget: int | None = None) -> list[str]:
        budget = budget or self.max_tokens
        lines = text.splitlines()
        if not lines:
            return [text]
        header_rows = lines[:2]  # header + separator
        data_rows = lines[2:]

        if self._count(text) <= budget or not data_rows:
            return [text]

        # Split data rows into pages, always repeating the header
        chunks: list[str] = []
        page: list[str] = header_rows[:]
        for row in data_rows:
            if len(page) > len(header_rows) and self._count("\n".join([*page, row])) > budget:
                chunks.append("\n".join(page))
                page = header_rows[:]
            page.append(row)
        if len(page) > len(header_rows):
            chunks.append("\n".join(page))
        return chunks or [text]

    def _merge_small(self, pieces: list[_Piece], context: str = "") -> list[_Piece]:
        """Fold undersized pieces into the previous piece of the same section.

        Merging used to reach across section boundaries, so a short trailing
        section was appended to whatever preceded it and inherited that chunk's
        header_path and chunk_type — search then reported the wrong breadcrumb
        and attributed the text to the wrong heading. Merging text (not whole
        chunks) also keeps the heading from being repeated inside one chunk.
        """
        merged: list[_Piece] = []
        for piece in pieces:
            prev = merged[-1] if merged else None
            can_merge = (
                prev is not None
                and prev.header == piece.header
                and self._count(piece.text) < self.min_tokens
                and self._count(_compose(context, piece.header, prev.text, piece.text))
                <= self.max_tokens
            )
            if prev is None or not can_merge:
                merged.append(piece)
                continue

            meta = prev.meta
            # Blocks of different kinds may merge — a two-row table does not
            # need a chunk of its own — but the result must not keep a label
            # that now describes only part of it.
            if prev.meta.get("chunk_type") != piece.meta.get("chunk_type"):
                meta = {
                    k: v for k, v in prev.meta.items() if k not in ("chunk_type", "callout_type")
                }
            merged[-1] = _Piece(prev.header, _compose(prev.text, piece.text), meta)
        return merged
