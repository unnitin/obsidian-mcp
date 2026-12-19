# Obsidian Semantic Search — Setup Guide

## Prerequisites

| Tool | Minimum version | Install |
|------|----------------|---------|
| Python | 3.12 | [python.org](https://www.python.org/) or `pyenv install 3.12` |
| uv | any | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |

---

## 1. Install everything

```bash
git clone https://github.com/your-org/obsidian-mcp.git
cd obsidian-mcp
bash scripts/install.sh
```

This installs Python backend dependencies via `uv` and pre-commit hooks.

---

## 2. Connect Claude Desktop

See [mcp-setup.md](./mcp-setup.md). There is no separate server to start:
Claude Desktop starts the MCP server. On its first start it downloads the
`bge-small-en-v1.5` embedding model (~130 MB, one-time only) into
`~/.cache/huggingface` — this is not stored in the vault.

The server indexes your vault on startup and, while it runs, watches for file
changes, reindexing modified notes within 2 seconds. Settings are listed under
[Environment variables](#6-environment-variables).

---

## 3. Verifying the installation

Ask Claude: *"How many documents are in my vault index?"* It answers with the
`get_index_status` tool (total chunks, documents, last indexed time). Then try a
search: *"What did I write about quantum entanglement?"*

---

## 4. iCloud sync notes

Each Mac keeps its own index at `your-vault/.obsidian-search/<mac>/semantic-search.db`,
where `<mac>` is the computer's name (or `OBSIDIAN_SEARCH_MACHINE_NAME`). It
lives with the vault and syncs with it, but only its own Mac ever writes it, so
iCloud never has two versions of one file to reconcile. A Mac builds its index
the first time its server starts, in the background: searches work at once and
cover more of the vault as indexing proceeds (`get_index_status` shows how far
it has got).

It uses `journal_mode=DELETE`, not WAL, so the journal is removed at the end of
every transaction and there is exactly one file to sync at rest — no `-wal` or
`-shm` sidecars that iCloud could upload out of step with the `.db`.

On a single machine it is safe to have more than one MCP
server running (Claude Desktop and Claude Code, say): they take an exclusive
per-vault lock, so only the first one watches and reindexes. The others still
answer searches and can write notes. The lock lives in `~/.cache/obsidian-search/`,
keyed by a hash of the resolved vault path; it is per-machine and deliberately
outside the vault, so two Macs sharing an iCloud vault each watch their own copy.

---

## 5. Troubleshooting

| Symptom | Likely cause | Fix |
|---------|-------------|-----|
| Claude shows no obsidian-search tools | MCP server not starting | Check `~/Library/Logs/obsidian-search-mcp.log` |
| Search returns no results | Vault not indexed | Wait for startup reconciliation to finish |
| `ModuleNotFoundError: No module named 'sqlite_vec'` | Outdated install | Re-run `cd packages/backend && uv sync` |
| Model download hangs | Slow internet | Wait; model is ~130 MB one-time |
| Search misses notes right after starting | Indexing still running in the background | Check `get_index_status`; wait for `watching` |
| A `semantic-search.db` directly in `.obsidian-search/` | The shared index from before 0.6 | Delete it once every Mac runs this version |

---

## 6. Environment variables

Set them in the `env` block of the Claude Desktop config, or in a `.env` file in
the directory the server starts in. `VAULT_PATH` may also be written
`OBSIDIAN_SEARCH_VAULT_PATH`; every other setting needs the `OBSIDIAN_SEARCH_`
prefix.

| Variable | Default | Description |
|----------|---------|-------------|
| `VAULT_PATH` | *(required)* | Absolute path to your Obsidian vault |
| `OBSIDIAN_SEARCH_ALLOW_PRIVATE_URLS` | `false` | Let `index_url` fetch private/loopback/link-local addresses |
| `OBSIDIAN_SEARCH_VAULT_GUIDE` | *(empty)* | Conventions of your vault (how notes are named, what folders hold), added to the server's instructions for the model |
| `OBSIDIAN_SEARCH_KEYWORD_SEARCH` | `true` | Merge keyword (BM25) matches with matches by meaning; `false` for meaning only |
| `OBSIDIAN_SEARCH_MAX_PASSAGES_PER_NOTE` | `2` | Most passages from one note in a result list (`0` for no limit) |
| `OBSIDIAN_SEARCH_QUERY_LOG` | `false` | Log every tool call (never note text) to `.obsidian-search/<machine>/queries.jsonl` |
| `OBSIDIAN_SEARCH_MACHINE_NAME` | *(computer name)* | This Mac's folder name inside `.obsidian-search/` |
| `OBSIDIAN_SEARCH_EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | HuggingFace model ID (~130 MB, 384 dims) |
| `OBSIDIAN_SEARCH_DEVICE` | `cpu` | Torch device for the embedder and the reranker |
| `OBSIDIAN_SEARCH_EMBEDDING_BATCH_SIZE` | `32` | Texts per model batch; also sizes the indexing transaction (×8) |
| `OBSIDIAN_SEARCH_CHUNK_MAX_TOKENS` | `300` | Max tokens per chunk (never more than the embedding model reads) |
| `OBSIDIAN_SEARCH_CHUNK_MIN_TOKENS` | `64` | Min tokens (smaller chunks are merged) |
| `OBSIDIAN_SEARCH_CHUNK_OVERLAP_TOKENS` | `45` | Token overlap between chunks |
| `OBSIDIAN_SEARCH_DEFAULT_TOP_K` | `10` | Result count when a caller omits `top_k` |
| `OBSIDIAN_SEARCH_RERANK_CANDIDATES` | `50` | ANN candidates fetched before filtering/reranking |
| `OBSIDIAN_SEARCH_RERANKER_ENABLED` | `false` | Enable the cross-encoder reranker |
| `OBSIDIAN_SEARCH_RERANKER_MODEL` | `BAAI/bge-reranker-base` | Cross-encoder model ID |
| `OBSIDIAN_SEARCH_WATCHER_DEBOUNCE_SECONDS` | `2.0` | File change debounce delay |
| `OBSIDIAN_SEARCH_EXCLUDED_FOLDERS` | `[]` | JSON array of folder names to skip |

**Example `.env` file:**
```dotenv
# iCloud vault (note: path contains a space — no quotes needed in .env files)
VAULT_PATH=/Users/yourname/Library/Mobile Documents/iCloud~md~obsidian/Documents/YourVaultName
OBSIDIAN_SEARCH_EXCLUDED_FOLDERS=["Templates","Archive","Attachments"]
```

An `OBSIDIAN_SEARCH_` entry in `.env` that isn't a setting stops the server at
startup, so remove `OBSIDIAN_SEARCH_HOST`, `_PORT` and `_API_TOKEN` if an older
`.env` still has them.

---

## 7. Performance tuning

Settings are shown without their `OBSIDIAN_SEARCH_` prefix.

| Scenario | Recommendation |
|----------|---------------|
| Large vault (> 10k notes) | Increase `EMBEDDING_BATCH_SIZE` to 64 |
| Slow search responses | Decrease `RERANK_CANDIDATES` to 20 |
| Passages too short to answer from | Increase `CHUNK_MAX_TOKENS` (up to the model's limit); measure with `obsidian-search-eval` |
| Poor recall on short notes | Decrease `CHUNK_MIN_TOKENS` to 32 |
| Filtered searches feel slow | Expected: a rare `source_types`/`tags` filter widens the ANN search until enough results survive |
| Apple Silicon (M1/M2/M3) | Both models run on **CPU by default**, deliberately — MPS maps model weights into both CPU and GPU address space, costing ~1 GB per model. Set `DEVICE=mps` only if you want that trade |
