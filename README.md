# obsidian-mcp

Semantic search for your Obsidian vault. Index notes, PDFs, and web pages — then search, read, and write them from Claude and other LLMs via the Model Context Protocol.

---

## What it does

| | |
|---|---|
| **Semantic search** | Find notes by meaning, not just keywords. Ask "what did I write about attention mechanisms?" and get the right notes back. |
| **MCP server** | Claude (and any MCP-compatible LLM) can search your vault, read notes, create and append notes, and index new URLs on your behalf. |
| **iCloud sync** | Each Mac keeps its own index, a single SQLite file in its own folder inside the vault — synced with the vault, and never written by two Macs. |
| **Fully local** | Embeddings run on-device via Apple MPS (Apple Silicon). No API keys, no data leaving your machine. |
| **Auto-reindex** | A file watcher detects changes as you write and incrementally updates the index in the background. |

---

## Architecture

```
┌─────────────────────────────────────────────────────────┐
│                 Obsidian Vault (iCloud)                  │
│  ├── Notes/*.md                                          │
│  └── .obsidian-search/<mac>/semantic-search.db  ← index  │
└─────────────────────────────────────────────────────────┘
                    ▲ reads / writes
                    │
┌───────────────────┴─────────────────────────────────────┐
│             Python Backend  (local process)              │
│  FastMCP  stdio   ◄─── Claude Desktop / LLMs             │
│                                                          │
│  bge-small-en-v1.5  (sentence-transformers, CPU)         │
│  file watcher — incremental reindex on save              │
└──────────────────────────────────────────────────────────┘

Obsidian edits notes on disk; the watcher picks the changes up. Nothing is
installed into Obsidian itself.
```

See [`docs/userflows.md`](docs/userflows.md) for detailed Mermaid diagrams of every interaction path.

---

## Features

### Indexing

- **Markdown notes** — header-hierarchy chunking with YAML frontmatter stored as metadata; Obsidian tags used for filtering
- **Context in every chunk** — each chunk starts with its note's folder path and title, then its headings, so a passage from the middle of a note still says where it came from
- **Sized by the model** — chunks are measured with the embedding model's own tokenizer and never run past what it reads; text without sentence breaks (long bullet lists) is split by line
- **Tables** — kept as atomic chunks; oversized tables split on row boundaries with header repeated
- **Mermaid diagrams** — DSL text indexed as-is with surrounding context
- **Figure embeds** (`![[image.png]]`) — surrounding paragraph and caption indexed
- **Callout blocks** (`> [!note]`) — atomic chunks with callout type in metadata
- **PDFs** — converted to structured Markdown via `pymupdf4llm` (preserves tables, columns, infers headings)
- **Web pages** — fetched with `httpx`, cleaned with `trafilatura`, chunked the same way as Markdown

### Search

- **Hybrid:** the query is matched by meaning (embedding ANN search) and by keywords (BM25 over the same chunks, in SQLite FTS5); the two rankings are merged by reciprocal rank fusion, then optionally reranked
- Keywords catch names, acronyms and exact phrases a small embedding model blurs
- Filter by source type (`markdown`, `pdf`, `web`), Obsidian tags, folder, or the note's date
- Every note has a date: frontmatter `date`/`created`, else a date in its file name (including weekly `1116-1120` and daily `0122` names), else when it last changed
- At most two passages per note in a result list, each with its note's title and date
- ~50–120 ms end-to-end on Apple Silicon

### Vector storage

- `sqlite-vec` and an FTS5 keyword index — one `.db` file, no companion WAL/SHM files, safe for iCloud sync
- Stored at `{vault}/.obsidian-search/<mac>/semantic-search.db`: one per Mac, so two Macs never write the same synced file
- Indexing runs in the background when the server starts; `get_index_status` shows its progress and any files that failed
- Incremental updates: mtime-based deduplication skips unchanged chunks

---

## Project structure

```
obsidian-mcp/
├── packages/
│   └── backend/                  # Python — FastMCP server
│       └── src/obsidian_search/
│           ├── config.py         # pydantic-settings (VAULT_PATH, model, …)
│           ├── models.py         # Chunk, SearchResult, WriteResult, …
│           ├── ingestion/        # chunker_markdown, chunker_pdf, chunker_web
│           ├── embedding/        # embedding model singleton
│           ├── store/            # sqlite-vec CRUD + ANN search
│           ├── search/           # searcher + optional cross-encoder reranker
│           ├── vault/            # note writes (create / append)
│           ├── watcher/          # watchdog FSEventsObserver
│           └── mcp/              # FastMCP tools for Claude
├── docs/
│   ├── userflows.md              # Mermaid diagrams for all user flows
│   └── branch-protection.md      # GitHub branch protection setup guide
├── .github/workflows/ci.yml      # Lint + typecheck + tests gate
└── PLAN.md                       # Architecture decisions and implementation plan
```

---

## Prerequisites

- macOS (Apple Silicon recommended)
- [uv](https://docs.astral.sh/uv/) — Python package manager
- Obsidian desktop app (to edit the vault; no plugin required)

---

## Setup

### 1. Install the backend

```bash
git clone https://github.com/unnitin/obsidian-mcp.git
cd obsidian-mcp
uv sync --all-extras
```

This creates `.venv/` and installs all Python dependencies including the embedding model runtime.

### 2. Configure your vault path

```bash
cp .env.example .env
# Edit .env and set VAULT_PATH to the absolute path of your Obsidian vault
```

**If your vault is in iCloud** (the default for Obsidian on macOS), the path contains a space. Find it with:

```bash
ls "$HOME/Library/Mobile Documents/iCloud~md~obsidian/Documents/"
```

Then set:

```dotenv
VAULT_PATH=/Users/yourname/Library/Mobile Documents/iCloud~md~obsidian/Documents/YourVaultName
```

The backend reads this folder directly from your local iCloud Drive cache — macOS keeps it in sync automatically. No special iCloud configuration is needed.

### 3. Connect Claude Desktop

Add to `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "obsidian-search": {
      "command": "uv",
      "args": [
        "run",
        "--project", "/path/to/obsidian-mcp/packages/backend",
        "python", "-m", "obsidian_search.mcp.server"
      ],
      "env": {
        "VAULT_PATH": "/path/to/your/vault"
      }
    }
  }
}
```

Restart Claude Desktop. You'll see the 🔌 icon indicating the MCP server is connected.

There is no separate server to start: Claude Desktop starts the MCP server, a
**local Python process** on the same Mac as your vault. The first start downloads
the embedding model (~130 MB, one-time) and indexes your vault. While it runs, a
file watcher keeps the index up to date; the next start catches up on anything
that changed in between.

### Or: Claude Code, as a plugin

The plugin bundles the server and five skills. In Claude Code (2.1.275 or later):

```
/plugin install obsidian-search --marketplace unnitin/obsidian-mcp
```

It asks for your vault's folder when you enable it, and optionally for notes on
your vault's conventions and whether to log questions. It starts the server with
`uvx` straight from this repository, so it needs [uv](https://docs.astral.sh/uv/)
and nothing else installed.

| Skill | Use it for |
|-------|-----------|
| `vault-research` | Answering from your notes, searching a few ways, reading before concluding, citing notes |
| `meeting-prep` | A brief before a meeting or 1:1: last conversations, open items, commitments, what to raise |
| `weekly-review` | What changed this week: decisions, open loops, follow-ups |
| `capture` | Saving something where it belongs, following your vault's conventions |
| `topic-timeline` | How a topic or decision evolved across dated notes |

For Claude Desktop or claude.ai, `bash scripts/package-skills.sh` zips each
skill into `dist/skills/`; upload them under Settings → Capabilities → Skills,
alongside the MCP server configured above.

### Using a Mac mini as the host

The vault and the index can live on a Mac mini that stays on, with Claude
Desktop on another Mac starting the MCP server there over SSH. The server reads
the vault from the Mac mini's local iCloud Drive folder, which macOS keeps in
sync. Nothing leaves your home network.

#### iCloud vault path

Obsidian iCloud vaults are stored in a macOS-managed folder with a space in the path. Find yours:

```bash
ls "$HOME/Library/Mobile Documents/iCloud~md~obsidian/Documents/"
```

Your vault path will be:

```
/Users/yourname/Library/Mobile Documents/iCloud~md~obsidian/Documents/YourVaultName
```

Always wrap this path in quotes in shell commands.

#### Prevent the Mac mini from sleeping

SSH can't reach the Mac mini while it sleeps. Open **System Settings → Energy → Power Adapter** and set:

- **"Prevent automatic sleeping when the display is off"** → On
- **"Wake for network access"** → On (optional, for Wake-on-LAN)

Or apply the setting from the terminal:

```bash
sudo pmset -c sleep 0 disksleep 0
```

#### Turn on SSH

On the Mac mini, turn on **System Settings → General → Sharing → Remote Login**.
Claude Desktop can't answer a password prompt, so log in with a key: from the
other Mac, run `ssh-copy-id yourname@192.168.1.42` (find the Mac mini's address
with `ipconfig getifaddr en0` on it), then check that `ssh yourname@192.168.1.42 true`
returns without asking for anything.

#### Point Claude Desktop at it

On the other Mac, in `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "obsidian-search": {
      "command": "ssh",
      "args": [
        "yourname@192.168.1.42",
        "VAULT_PATH='/Users/yourname/Library/Mobile Documents/iCloud~md~obsidian/Documents/YourVaultName' /Users/yourname/.local/bin/uv run --project /Users/yourname/obsidian-mcp/packages/backend python -m obsidian_search.mcp.server"
      ]
    }
  }
}
```

The SSH session doesn't read your shell profile, hence the full path to `uv` and
the vault path on the command line.

---

## Usage

### Claude

Once connected, Claude can:

```
"What did I write about the CAP theorem?"
"Summarise my notes on async Rust"
"Index this article for me: https://..."
"Start a note in Projects/ for the migration plan"
"Add today's standup notes to my weekly log"
"How many documents are in my vault index?"
```

Available MCP tools:

| Tool | Description |
|------|-------------|
| `search_notes` | Search by meaning and keywords; filters by kind, tag, folder and date; optional nearby passages |
| `recent_notes` | Notes changed in the last N days, newest first |
| `find_related` | Notes closest in meaning to a given note |
| `get_links` | A note's `[[wikilinks]]` and the notes linking to it |
| `list_tags` | Tags in use, with how many notes carry each |
| `get_note_content` | Read a full note by vault-relative path |
| `create_note` | Create a new markdown note and index it (never overwrites) |
| `append_to_note` | Append to an existing note and reindex it |
| `index_url` | Fetch, chunk, and index a URL |
| `index_file` | Re-index one note or PDF now (saved files are indexed automatically) |
| `get_index_status` | Total chunks, documents, last indexed time |
| `list_indexed_files` | All indexed documents with chunk counts |
| `remove_from_index` | Remove a document from the index (leaves the file on disk) |

Paths are relative to the vault root, and confined to it; writes are additive
only — no tool can overwrite, move, or delete a note.

Each tool tells the model what it does, when to use it and what it returns, and
carries MCP annotations (read-only, destructive, reaches the internet) that
clients can use to decide what needs your permission. The server's instructions
describe the vault in general terms; add your vault's own conventions with
`OBSIDIAN_SEARCH_VAULT_GUIDE`, for example how weekly notes are named.

### Measuring search quality

`obsidian-search-eval` scores search against a file of questions and the notes
that should answer them, using a throwaway index (the vault's own index is not
touched):

```bash
uv run obsidian-search-eval --vault "/path/to/vault" \
  --questions ~/.config/obsidian-search/eval-questions.jsonl
```

One JSON object per line: `{"question": "...", "expected": ["Folder/Note.md"]}`.
It reports how often the right note comes first, in the top 3, 5 and 10, the
mean reciprocal rank, files that failed to index, and chunks longer than the
embedding model reads. Add `"type"` to a question (`person`, `timeline`,
`lookup`, …) for the same figures per type. Keep the questions file outside the
repository — it describes your notes.

With `OBSIDIAN_SEARCH_QUERY_LOG=true`, each Mac logs what it was asked to its own
file in the vault's index folder, so iCloud gathers every Mac's questions without
two machines writing one file. Turn them into test questions to review:

```bash
uv run obsidian-search-eval --vault "/path/to/vault" --draft-from-logs drafts.jsonl
```

Each draft guesses the expected notes from the ones read right after the search;
check them before adding the drafts to your questions file.

---

## Development

### Run tests

```bash
uv run pytest packages/backend/tests/ -v
```

### Run tests with coverage

```bash
uv run pytest packages/backend/tests/ --cov=packages/backend/src --cov-report=term-missing
```

### Lint and format

```bash
uv run ruff check packages/backend/
uv run ruff format packages/backend/
```

### Type check

```bash
uv run mypy packages/backend/src/
```

Pre-commit hooks run ruff and mypy automatically on every commit.

### CI

GitHub Actions runs lint, typecheck, and tests on every PR to `main`. A PR cannot be merged unless the `All checks passed` gate job succeeds. See [`docs/branch-protection.md`](docs/branch-protection.md) for setup instructions.

---

## Configuration reference

All settings can be set via environment variables or a `.env` file in the project root.

| Variable | Default | Description |
|----------|---------|-------------|
| `VAULT_PATH` | *(required)* | Absolute path to your Obsidian vault |
| `OBSIDIAN_SEARCH_ALLOW_PRIVATE_URLS` | `false` | Allow `index_url` to fetch private/loopback addresses |
| `OBSIDIAN_SEARCH_VAULT_GUIDE` | *(empty)* | Conventions of your vault, added to the server's instructions for the model |
| `OBSIDIAN_SEARCH_KEYWORD_SEARCH` | `true` | Merge keyword (BM25) matches with matches by meaning; `false` for meaning only |
| `OBSIDIAN_SEARCH_MAX_PASSAGES_PER_NOTE` | `2` | Most passages from one note in a result list (`0` for no limit) |
| `OBSIDIAN_SEARCH_QUERY_LOG` | `false` | Log every tool call (never note text) to `.obsidian-search/<machine>/queries.jsonl` in the vault |
| `OBSIDIAN_SEARCH_MACHINE_NAME` | *(computer name)* | This Mac's folder name inside `.obsidian-search/` |
| `OBSIDIAN_SEARCH_EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | HuggingFace model ID |
| `OBSIDIAN_SEARCH_DEVICE` | `cpu` | Torch device for the embedder and reranker. MPS costs ~1 GB of address space per model |
| `OBSIDIAN_SEARCH_DEFAULT_TOP_K` | `10` | Result count when a caller omits `top_k` |
| `OBSIDIAN_SEARCH_RERANK_CANDIDATES` | `50` | ANN candidates fetched before filtering and optional reranking |
| `OBSIDIAN_SEARCH_CHUNK_MAX_TOKENS` | `300` | Maximum tokens per chunk (never more than the embedding model reads) |
| `OBSIDIAN_SEARCH_CHUNK_MIN_TOKENS` | `64` | Minimum tokens before merging |
| `OBSIDIAN_SEARCH_EXCLUDED_FOLDERS` | `[]` | JSON array of folder names to skip |
| `OBSIDIAN_SEARCH_WATCHER_DEBOUNCE_SECONDS` | `2.0` | Debounce delay for file watcher |

---

## Tech stack

| Layer | Technology |
|-------|-----------|
| Embeddings | `sentence-transformers` — bge-small-en-v1.5 (384d), CPU by default |
| Reranking | `sentence-transformers` CrossEncoder — ms-marco-MiniLM-L-6-v2 |
| Vector store | `sqlite-vec` — single-file, iCloud-safe |
| PDF parsing | `pymupdf4llm` |
| Web extraction | `trafilatura` + `httpx` |
| Markdown parsing | hand-rolled header/block chunker + `python-frontmatter` for YAML |
| MCP server | `fastmcp` (stdio transport) |
| File watcher | `watchdog` (FSEvents on macOS) |
| Package manager | `uv` |

---

## License

MIT: see [LICENSE](LICENSE).

PDF support uses [PyMuPDF](https://github.com/pymupdf/PyMuPDF) (through `pymupdf4llm`), which is licensed under the AGPL-3.0, or commercially by Artifex. It's installed from PyPI as a dependency and isn't part of this repository. If you redistribute this server bundled with its dependencies (an app bundle or a container image, say), the AGPL's terms apply to PyMuPDF in that bundle. The other dependencies are MIT, BSD or Apache-2.0.
