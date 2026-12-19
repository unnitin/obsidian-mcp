"""Indexing pipeline — orchestrates chunking, embedding, and storage."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from obsidian_search.config import Settings
from obsidian_search.embedding.embedder import Embedder
from obsidian_search.ingestion.chunker_markdown import MarkdownChunker
from obsidian_search.ingestion.dates import note_date
from obsidian_search.models import IngestResult
from obsidian_search.store.vector_store import VectorStore

#: File types index_file() knows how to chunk.
INDEXABLE_SUFFIXES = (".md", ".pdf")


def iter_vault_files(settings: Settings) -> Iterator[Path]:
    """Yield every indexable file in the vault, skipping ignored paths.

    The one definition of which files belong in the index, used by the
    watcher's startup reconciliation.
    """
    for suffix in INDEXABLE_SUFFIXES:
        for path in settings.vault_path.rglob(f"*{suffix}"):
            if settings.is_ignored_path(path):
                continue
            yield path


def context_line(settings: Settings, path: Path) -> str:
    """Where a file sits in the vault, as a line heading each of its chunks.

    "Job Hunt / Conversations / Sam Liu  Bain": the folders say what kind of note
    it is and the title often names its subject, which the text of a passage
    from the middle of the note may never mention.
    """
    relative = PurePosixPath(settings.relative_path(str(path)))
    return " / ".join([*relative.parent.parts, relative.stem]) if relative.parts else ""


class IndexingPipeline:
    def __init__(
        self,
        settings: Settings,
        store: VectorStore,
        embedder: Embedder,
    ) -> None:
        self.settings = settings
        self.store = store
        self.embedder = embedder
        # Measure chunks as the model will, and never past what it reads.
        self._count = embedder.token_counter()
        limit = embedder.max_input_tokens
        self._max_tokens = min(settings.chunk_max_tokens, limit or settings.chunk_max_tokens)
        self._md_chunker = MarkdownChunker(
            max_tokens=self._max_tokens,
            min_tokens=settings.chunk_min_tokens,
            overlap_tokens=settings.chunk_overlap_tokens,
            count_tokens=self._count,
        )

    def index_file(self, path: Path) -> IngestResult:
        """Chunk, embed, and store a single file (markdown or PDF)."""
        if not path.exists():
            return IngestResult(chunks_added=0, status="not_found")

        mtime = path.stat().st_mtime
        file_path = str(path)

        # Dedup: skip if mtime unchanged
        stored_mtime = self.store.get_mtime(file_path)
        if stored_mtime is not None and abs(stored_mtime - mtime) < 0.01:
            return IngestResult(chunks_added=0, status="ok")

        suffix = path.suffix.lower()
        if suffix == ".md":
            chunks = self._md_chunker.chunk(
                content=path.read_text(encoding="utf-8"),
                file_path=file_path,
                mtime=mtime,
                context=context_line(self.settings, path),
            )
        elif suffix == ".pdf":
            from obsidian_search.ingestion.chunker_pdf import PDFChunker

            pdf_chunker = PDFChunker(
                max_tokens=self._max_tokens,
                min_tokens=self.settings.chunk_min_tokens,
                overlap_tokens=self.settings.chunk_overlap_tokens,
                count_tokens=self._count,
            )
            chunks = pdf_chunker.chunk(path, mtime, context=context_line(self.settings, path))
        else:
            return IngestResult(chunks_added=0, status="unsupported")

        if not chunks:
            return IngestResult(chunks_added=0, status="ok")

        # Every passage carries the date its note is about, for date filters
        # and for answering "latest" questions.
        date = note_date(path.stem, chunks[0].metadata, mtime)
        chunks = [
            c.model_copy(update={"metadata": {**c.metadata, "note_date": date}}) for c in chunks
        ]

        # Remove stale chunks for this file before upserting
        removed = self.store.delete_by_file(file_path)

        # Embed and upsert in bounded batches to cap peak memory for large docs.
        batch_size = self.settings.embedding_batch_size * 8  # 256 by default
        for i in range(0, len(chunks), batch_size):
            batch = chunks[i : i + batch_size]
            embeddings = self.embedder.encode_documents([c.content for c in batch])
            self.store.upsert_chunks(batch, embeddings)

        return IngestResult(chunks_added=len(chunks), chunks_removed=removed, status="ok")

    def index_url(self, url: str, tags: list[str] | None = None) -> IngestResult:
        """Fetch, extract, chunk, embed, and store content from a URL."""
        from obsidian_search.ingestion.chunker_web import WebChunker

        web_chunker = WebChunker(
            max_tokens=self._max_tokens,
            min_tokens=self.settings.chunk_min_tokens,
            overlap_tokens=self.settings.chunk_overlap_tokens,
            allow_private_urls=self.settings.allow_private_urls,
            count_tokens=self._count,
        )
        chunks = web_chunker.chunk(url, tags=tags)
        if not chunks:
            return IngestResult(chunks_added=0, status="failed")

        removed = self.store.delete_by_file(url)
        batch_size = self.settings.embedding_batch_size * 8
        for i in range(0, len(chunks), batch_size):
            batch = chunks[i : i + batch_size]
            embeddings = self.embedder.encode_documents([c.content for c in batch])
            self.store.upsert_chunks(batch, embeddings)
        return IngestResult(chunks_added=len(chunks), chunks_removed=removed, status="ok")
