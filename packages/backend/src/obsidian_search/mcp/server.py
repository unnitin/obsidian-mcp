"""FastMCP server — exposes obsidian-search tools to Claude and other MCP clients."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field

from obsidian_search.config import Settings
from obsidian_search.embedding.embedder import Embedder
from obsidian_search.ingestion.pipeline import IndexingPipeline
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
                "these tags (frontmatter or inline #tags), written without the #."
            ),
        ] = None,
    ) -> list[dict[str, Any]]:
        """Find passages in the user's vault that match a question or topic by meaning
        rather than exact wording.

        Use it first for any question the user's notes might answer, and to find a
        note's path before reading or appending to it. Each result is one passage:
        its note's path (or a web page's URL), the headings above it, its kind, a
        score from 0 to 1 where higher is closer, and the passage text. Results come
        best first, and several can come from the same note. A passage can stop
        mid-thought, so read the whole note when it doesn't settle the question. The
        index follows saved changes within seconds while the server runs.
        """
        kinds = list[str](source_types) if source_types else None
        results = searcher.search(query=query, top_k=top_k, source_types=kinds, tags=tags)
        return [
            {
                "file_path": rel(r.file_path),
                "header_path": r.header_path,
                "source_type": r.source_type,
                "url": r.url,
                "score": round(r.score, 4),
                "content": r.content,
            }
            for r in results
        ]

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
        return path.read_text(encoding="utf-8")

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
        """Report how much of the vault is searchable and how fresh the index is.

        Use it when the user asks about the index, or to check whether indexing has
        caught up when a search misses something saved moments ago. Returns the
        number of documents and passages indexed, the index size in bytes, and when
        anything was last indexed in Unix seconds. It doesn't list documents;
        list_indexed_files does.
        """
        return store.stats()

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
    settings.db_dir.mkdir(parents=True, exist_ok=True)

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
    watcher.start()
    logging.info("VaultWatcher started")

    mcp = _build_mcp_server(settings=settings, store=store, embedder=embedder, pipeline=pipeline)
    try:
        mcp.run(transport="stdio")
    finally:
        watcher.stop()
        store.close()


if __name__ == "__main__":
    main()
