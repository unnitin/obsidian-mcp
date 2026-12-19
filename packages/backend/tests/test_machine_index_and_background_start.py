"""Each machine's own index inside the vault, and indexing in the background."""

from __future__ import annotations

import asyncio
import logging
import unittest.mock as mock
from pathlib import Path
from typing import Any

import pytest
from obsidian_search.config import Settings
from obsidian_search.embedding.embedder import Embedder
from obsidian_search.ingestion.pipeline import IndexingPipeline
from obsidian_search.mcp import server
from obsidian_search.store.vector_store import VectorStore
from obsidian_search.watcher.vault_watcher import VaultWatcher


class TestMachineIndex:
    def test_each_machine_has_its_own_index_in_the_vault(self, tmp_path: Path) -> None:
        mini = Settings(vault_path=tmp_path, machine_name="Mac mini")
        laptop = Settings(vault_path=tmp_path, machine_name="MacBook Air.local")
        assert mini.db_path == tmp_path / ".obsidian-search" / "Mac-mini" / "semantic-search.db"
        assert laptop.db_path.parent.name == "MacBook-Air.local"
        assert mini.db_path != laptop.db_path
        assert mini.shared_db_path == tmp_path / ".obsidian-search" / "semantic-search.db"

    def test_the_machine_name_defaults_to_the_computers(self, tmp_path: Path) -> None:
        with mock.patch("platform.node", return_value="Nitins-Mac-mini.local"):
            assert Settings(vault_path=tmp_path).machine == "Nitins-Mac-mini"
        with mock.patch("platform.node", return_value=""):
            assert Settings(vault_path=tmp_path).machine == "this-mac"

    def test_the_store_creates_its_folder(self, tmp_path: Path) -> None:
        store = VectorStore(tmp_path / "a" / "b" / "index.db")
        store.initialize(dims=4)
        assert (tmp_path / "a" / "b" / "index.db").exists()
        store.close()


def _watcher(vault: Path, fail: str | None = None) -> VaultWatcher:
    pipeline = mock.MagicMock()
    pipeline.store.list_files.return_value = []

    def index(path: Path) -> object:
        if fail and path.name == fail:
            raise RuntimeError("boom")
        return mock.MagicMock(status="ok")

    pipeline.index_file.side_effect = index
    return VaultWatcher(settings=Settings(vault_path=vault), pipeline=pipeline)


class TestProgress:
    def test_states_counts_and_failures(self, tmp_path: Path) -> None:
        for name in ("a.md", "b.md", "c.md"):
            (tmp_path / name).write_text("x")
        w = _watcher(tmp_path, fail="b.md")
        assert w.state == "starting"
        with mock.patch.object(w, "_start_observer"):
            w.start()
        assert (w.state, w.done, w.total) == ("watching", 3, 3)
        assert [Path(p).name for p in w.failed] == ["b.md"]
        w.stop()
        assert w.state == "stopped"

    def test_a_second_process_reports_that_it_stood_down(self, tmp_path: Path) -> None:
        first, second = _watcher(tmp_path), _watcher(tmp_path)
        with mock.patch.object(first, "_start_observer"):
            first.start()
        second.start()
        assert second.state == "not_owner"
        first.stop()

    def test_background_start_logs_a_failure_instead_of_raising(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        w = _watcher(tmp_path)
        with (
            mock.patch.object(w, "_reconcile", side_effect=RuntimeError("disk gone")),
            caplog.at_level(logging.ERROR),
        ):
            server._watch(w)
        assert "Indexing the vault failed" in caplog.text
        assert w.state == "stopped"


def test_index_status_reports_progress_and_machine(tmp_path: Path) -> None:
    settings = Settings(vault_path=tmp_path, machine_name="mini")
    store = VectorStore(settings.db_path)
    store.initialize(dims=8)
    embedder = Embedder.__new__(Embedder)
    embedder.dims = 8
    pipeline = IndexingPipeline(settings=settings, store=store, embedder=embedder)
    watcher = VaultWatcher(settings=settings, pipeline=pipeline)
    watcher.state, watcher.done, watcher.total = "indexing", 40, 268
    watcher.failed = [str(tmp_path / "Bad.md")]
    mcp = server._build_mcp_server(
        settings=settings, store=store, embedder=embedder, pipeline=pipeline, watcher=watcher
    )
    result: Any = asyncio.run(mcp.call_tool("get_index_status", {})).structured_content
    assert result["machine"] == "mini"
    assert result["indexing"] == {
        "state": "indexing",
        "done": 40,
        "total": 268,
        "failed": ["Bad.md"],
    }
