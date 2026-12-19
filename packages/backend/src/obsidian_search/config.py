"""Application configuration via pydantic-settings."""

import re
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class VaultPathError(ValueError):
    """Raised when a caller-supplied path resolves outside the vault."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OBSIDIAN_SEARCH_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        populate_by_name=True,
    )

    # Core — accepts VAULT_PATH or OBSIDIAN_SEARCH_VAULT_PATH
    vault_path: Path = Field(
        validation_alias=AliasChoices("vault_path", "VAULT_PATH", "OBSIDIAN_SEARCH_VAULT_PATH"),
    )

    # Embedding
    # BAAI/bge-small-en-v1.5 (~130 MB, 384 dims) is the default for low memory usage.
    # nomic-ai/nomic-embed-text-v1.5 (~1.5 GB, 768 dims) gives higher quality at the cost of RAM.
    # Changing models on an existing vault requires deleting the DB to rebuild the index.
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_batch_size: int = 32

    # Torch device for both the embedder and the reranker. CPU is the default
    # deliberately: bge-small is fast enough on CPU for single-query work, and
    # MPS permanently maps model weights into both CPU and GPU address space on
    # Apple Silicon, costing ~1 GB per model. Override only if you have a GPU
    # worth the memory.
    device: str = "cpu"

    # Reranking — disabled by default; ANN scores from nomic-embed-text are
    # more discriminative than cross-encoder logits for personal notes.
    # Set OBSIDIAN_SEARCH_RERANKER_ENABLED=true to enable.
    reranker_enabled: bool = False
    reranker_model: str = "BAAI/bge-reranker-base"

    # Chunking
    # 300 measured best with obsidian-search-eval on a 268-note vault: shorter
    # chunks match a question more precisely (512 → 300 lifted hit@1 from 68% to
    # 82% with keyword search on), and 300 keeps passages long enough to read.
    # Never more than the embedding model reads, whatever is set here.
    chunk_max_tokens: int = 300
    chunk_min_tokens: int = 64
    chunk_overlap_tokens: int = 45

    # Search
    default_top_k: int = 10
    rerank_candidates: int = 50

    # Hybrid search: rank by meaning and by keywords (BM25), and merge the two
    # lists. Keywords catch names, acronyms and exact phrases a small embedding
    # model blurs. Off means meaning only.
    keyword_search: bool = True

    # Results: at most this many passages from one note, so a list of ten
    # covers more notes instead of ten slices of the same one.
    max_passages_per_note: int = 2

    # This machine's name, for its own folder inside the vault's index folder
    # (its question log and index). Defaults to the computer's network name.
    machine_name: str = ""

    # Opt-in: append every tool call (never note text) to this machine's
    # queries.jsonl, to turn real questions into test questions.
    query_log: bool = False

    # Watcher
    watcher_debounce_seconds: float = 2.0

    # Indexing
    excluded_folders: list[str] = []

    # Conventions of this vault that help a model find its way around it (how
    # notes are named, what the folders hold), added to the MCP server's
    # instructions. Set per vault, e.g. in the MCP client's env block.
    vault_guide: str = ""

    # URL ingestion — private, loopback, and link-local targets are refused by
    # default so the index_url tool cannot be pointed at the local network or a
    # cloud metadata endpoint. Enable for an intranet wiki you trust.
    allow_private_urls: bool = False

    @field_validator("vault_path", mode="before")
    @classmethod
    def resolve_vault_path(cls, v: str | Path) -> Path:
        return Path(v)

    @property
    def machine(self) -> str:
        """This machine's folder name: machine_name, else the computer's name."""
        import platform

        raw = self.machine_name or platform.node().removesuffix(".local") or "this-mac"
        return re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-.") or "this-mac"

    @property
    def machine_dir(self) -> Path:
        """This machine's own folder in the vault's index folder."""
        return self.db_dir / self.machine

    @property
    def query_log_path(self) -> Path | None:
        return self.machine_dir / "queries.jsonl" if self.query_log else None

    @property
    def db_dir(self) -> Path:
        return self.vault_path / ".obsidian-search"

    @property
    def db_path(self) -> Path:
        """This machine's index, in its own folder inside the vault.

        Each Mac builds and writes only its own index, so two machines never
        write one synced file, while the index still lives with the vault.
        """
        return self.machine_dir / "semantic-search.db"

    @property
    def shared_db_path(self) -> Path:
        """Where every machine kept one index before 0.6; no longer used."""
        return self.db_dir / "semantic-search.db"

    def relative_path(self, file_path: str) -> str:
        """*file_path* relative to the vault root; URLs and outside paths unchanged."""
        if file_path.startswith(("http://", "https://")):
            return file_path
        path = Path(file_path)
        for root in (self.vault_path, self.vault_path.resolve()):
            try:
                return path.relative_to(root).as_posix()
            except ValueError:
                continue
        return file_path

    def folder_prefix(self, folder: str) -> str:
        """The stored-path prefix of a vault folder, for filtering by folder.

        "Work", "/Work/" and the folder's absolute path all mean the same folder.

        Raises:
            VaultPathError: for a path that climbs out of the vault with "..".
        """
        path = Path(folder.strip())
        if path.is_absolute():
            try:
                path = path.relative_to(self.vault_path)
            except ValueError:
                path = Path(*path.parts[1:])  # "/Work" means the vault's Work folder
        if ".." in path.parts:
            raise VaultPathError(f"Folder must be inside the vault: {folder!r}")
        return str(self.vault_path.joinpath(*path.parts)) + "/"

    def resolve_in_vault(self, file_path: str | Path) -> Path:
        """Resolve *file_path* and confirm it stays inside the vault.

        Relative paths are resolved against the vault root.  Symlinks are
        followed on both sides before comparing, so a link inside the vault
        cannot be used to reach a file outside it.

        Raises:
            VaultPathError: if the resolved path escapes the vault.
        """
        path = Path(file_path).expanduser()
        if not path.is_absolute():
            path = self.vault_path / path

        resolved = path.resolve()
        vault = self.vault_path.resolve()
        if resolved != vault and not resolved.is_relative_to(vault):
            raise VaultPathError(f"Path is outside the vault: {str(file_path)!r}")
        return resolved

    def is_ignored_path(self, path: Path) -> bool:
        """Return True if path should be excluded from indexing."""
        parts = path.parts
        # Always ignore Obsidian system directories
        for system_dir in (".obsidian", ".obsidian-search"):
            if system_dir in parts:
                return True
        # Ignore user-configured excluded folders
        return any(folder in parts for folder in self.excluded_folders)
