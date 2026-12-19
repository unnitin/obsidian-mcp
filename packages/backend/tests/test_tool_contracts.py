"""The tool surface a model sees: names, titles, annotations, descriptions, schemas.

A model picks a tool from these alone, so they are held to a contract: every tool
says what it does and when to use it in a few sentences, every parameter is
described, fixed choices are enums, and the annotations say honestly whether a
tool changes anything.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest
from obsidian_search.config import Settings
from obsidian_search.embedding.embedder import Embedder
from obsidian_search.ingestion.pipeline import IndexingPipeline
from obsidian_search.mcp.server import INSTRUCTIONS, _build_mcp_server, instructions
from obsidian_search.store.vector_store import VectorStore

READ_ONLY = {
    "search_notes",
    "get_note_content",
    "list_indexed_files",
    "get_index_status",
    "recent_notes",
    "find_related",
    "get_links",
    "list_tags",
}
DESTRUCTIVE = {"remove_from_index"}
OPEN_WORLD = {"index_url"}
SOURCE_TYPES = {"markdown", "pdf", "web"}


def _server(tmp_path: Path, **settings: Any) -> Any:  # noqa: ANN401
    s = Settings(vault_path=str(tmp_path), **settings)
    store = VectorStore(tmp_path / "t.db")
    store.initialize(dims=8)
    embedder = Embedder.__new__(Embedder)
    embedder.dims = 8
    pipeline = IndexingPipeline(settings=s, store=store, embedder=embedder)
    return _build_mcp_server(settings=s, store=store, embedder=embedder, pipeline=pipeline)


@pytest.fixture()
def tools(tmp_path: Path) -> dict[str, Any]:
    mcp = _server(tmp_path)
    listed = asyncio.run(mcp.list_tools())
    return {t.name: t.to_mcp_tool() for t in listed}


def _enums(schema: dict[str, Any]) -> list[set[str]]:
    found: list[set[str]] = []
    if "enum" in schema:
        found.append(set(schema["enum"]))
    for value in schema.values():
        if isinstance(value, dict):
            found += _enums(value)
        elif isinstance(value, list):
            found += [e for v in value if isinstance(v, dict) for e in _enums(v)]
    return found


def test_the_tool_set(tools: dict[str, Any]) -> None:
    assert set(tools) == READ_ONLY | {
        "index_url",
        "index_file",
        "remove_from_index",
        "create_note",
        "append_to_note",
    }


def test_every_tool_has_a_title_and_honest_annotations(tools: dict[str, Any]) -> None:
    for name, tool in tools.items():
        a = tool.annotations
        assert tool.title, name
        assert a is not None and a.readOnlyHint == (name in READ_ONLY), name
        assert a.openWorldHint == (name in OPEN_WORLD), name
        if name not in READ_ONLY:
            assert a.destructiveHint == (name in DESTRUCTIVE), name
            assert a.idempotentHint is not None, name


def test_descriptions_are_contracts_not_one_liners(tools: dict[str, Any]) -> None:
    for name, tool in tools.items():
        text = tool.description or ""
        sentences = [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]
        assert len(sentences) >= 3, f"{name}: say what it does, when to use it, what it returns"
        assert len(text.split()) >= 40, name
        assert "Use it" in text, f"{name}: say when to use it"
        shouting = re.findall(r"\b(IMPORTANT|ALWAYS|NEVER|MUST|CRITICAL)\b", text)
        assert not shouting, f"{name}: state the contract plainly, not {shouting}"


def test_every_parameter_is_described(tools: dict[str, Any]) -> None:
    for name, tool in tools.items():
        for param, schema in tool.inputSchema.get("properties", {}).items():
            assert schema.get("description"), f"{name}.{param}"


def test_source_types_are_an_enum(tools: dict[str, Any]) -> None:
    for name in ("search_notes", "list_indexed_files"):
        assert SOURCE_TYPES in _enums(tools[name].inputSchema), name


def test_instructions_describe_the_vault_without_naming_tools(tools: dict[str, Any]) -> None:
    for name in tools:
        assert name not in INSTRUCTIONS, f"routing belongs in {name}'s own description"


def test_the_vault_guide_is_added_to_the_instructions(tmp_path: Path) -> None:
    assert instructions(Settings(vault_path=str(tmp_path))) == INSTRUCTIONS
    guided = Settings(vault_path=str(tmp_path), vault_guide="Weekly notes are named Mon-Fri.")
    assert instructions(guided).endswith("About this vault: Weekly notes are named Mon-Fri.")
    assert _server(tmp_path, vault_guide="X marks the spot.").instructions.endswith(
        "About this vault: X marks the spot."
    )
