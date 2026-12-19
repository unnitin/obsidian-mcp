"""The Claude Code plugin: its skills are well-formed and name only real tools."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from obsidian_search.config import Settings
from obsidian_search.embedding.embedder import Embedder
from obsidian_search.ingestion.pipeline import IndexingPipeline
from obsidian_search.mcp.server import _build_mcp_server
from obsidian_search.store.vector_store import VectorStore

PLUGIN = Path(__file__).resolve().parents[3] / "plugin"
SKILLS = sorted((PLUGIN / "skills").glob("*/SKILL.md"))


def _tool_names(tmp_path: Path) -> set[str]:
    settings = Settings(vault_path=tmp_path)
    store = VectorStore(tmp_path / "t.db")
    store.initialize(dims=8)
    embedder = Embedder.__new__(Embedder)
    embedder.dims = 8
    pipeline = IndexingPipeline(settings=settings, store=store, embedder=embedder)
    mcp = _build_mcp_server(settings=settings, store=store, embedder=embedder, pipeline=pipeline)
    return {t.name for t in asyncio.run(mcp.list_tools())}


def _frontmatter(text: str) -> dict[str, str]:
    m = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
    assert m, "SKILL.md must start with --- frontmatter ---"
    return dict(line.split(": ", 1) for line in m.group(1).splitlines() if ": " in line)


def test_there_are_skills() -> None:
    assert {p.parent.name for p in SKILLS} >= {
        "vault-research",
        "meeting-prep",
        "weekly-review",
        "capture",
        "topic-timeline",
    }


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
def test_frontmatter_names_the_skill_and_says_when_to_use_it(skill: Path) -> None:
    meta = _frontmatter(skill.read_text())
    assert meta["name"] == skill.parent.name
    assert "Use when" in meta["description"]
    assert 100 <= len(meta["description"]) <= 1024


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
def test_every_tool_a_skill_names_exists(skill: Path, tmp_path: Path) -> None:
    named = set(re.findall(r"`([a-z]+(?:_[a-z]+)+)`", skill.read_text()))
    tools = _tool_names(tmp_path)
    parameters = {"date_from", "date_to", "top_k", "source_types"}
    assert named - parameters <= tools, f"unknown tools: {sorted(named - parameters - tools)}"


def test_the_plugin_starts_this_server_with_the_users_vault() -> None:
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    server = manifest["mcpServers"]["obsidian-search"]
    assert "obsidian-search-mcp" in server["args"]
    assert server["env"]["VAULT_PATH"] == "${user_config.vault_path}"
    assert manifest["userConfig"]["vault_path"]["required"] is True
