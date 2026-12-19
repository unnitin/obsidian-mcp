# Changelog

All notable changes to obsidian-mcp are documented here.

---

## [Unreleased]

### Added

- **A Claude Code plugin** (`plugin/`, listed in `.claude-plugin/marketplace.json`):
  the MCP server, started with `uvx` from this repository, asks for the vault's
  folder (and optionally its conventions and question logging) when enabled,
  plus five skills: `vault-research`, `meeting-prep`, `weekly-review`,
  `capture` and `topic-timeline`. `scripts/package-skills.sh` zips the skills
  for Claude Desktop and claude.ai. A test holds every tool a skill names to
  the server's actual tools.

- **Four tools:** `recent_notes` (notes changed in the last N days),
  `find_related` (notes closest in meaning to a note), `get_links` (a note's
  `[[wikilinks]]`, resolved as Obsidian resolves them, and its backlinks) and
  `list_tags` (tags with note counts).
- **`search_notes` filters by folder and date** (`folder`, `date_from`,
  `date_to`), and can return the passages around each result (`nearby`). Each
  result carries its note's title and date.
- **Every note has a date**: frontmatter `date`/`created`, else a date in the
  file name (ISO, weekly `1116-1120`, daily `0122`, with the year from when the
  file last changed), else when it last changed.
- **At most two passages per note** in a result list
  (`OBSIDIAN_SEARCH_MAX_PASSAGES_PER_NOTE`), so ten results cover more notes.
- **An opt-in question log** (`OBSIDIAN_SEARCH_QUERY_LOG=true`): each machine
  appends its tool calls, never note text, to
  `.obsidian-search/<machine>/queries.jsonl`; `obsidian-search-eval
  --draft-from-logs` turns them into test questions to review. Questions can
  carry a `type`, and the report gives figures per type.

- **`obsidian-search-eval`**: scores search against a file of questions and the
  notes that should answer them (hit@1/3/5/10, mean reciprocal rank), on a
  throwaway index, and reports files that fail to index and chunks longer than
  the embedding model reads.
- **`OBSIDIAN_SEARCH_VAULT_GUIDE`**: your vault's conventions, added to the MCP
  server's instructions.

### Fixed — notes that never reached the index

- **A date in a note's frontmatter** (`updated: 2026-10-25`) stopped the note
  from indexing: YAML loads it as a `date`, which the metadata column couldn't
  store as JSON. Frontmatter values are now made JSON-safe (dates become ISO
  strings), and the store no longer fails a note over metadata.
- **Frontmatter that isn't valid YAML** stopped the note from indexing. The
  block is now dropped with a warning and the note indexed without it.
- **Chunks longer than the embedding model reads** were silently cut off at its
  limit (512 tokens for the default model). Sizes were estimated as characters
  ÷ 4, and tables, callouts, diagrams and sentence-less text (bullet lists) were
  never split. Chunks are now measured with the model's own tokenizer and capped
  at what it reads, splitting by sentence, then line, then word.

### Changed — where the index lives, and startup

- **Each Mac keeps its own index**, at `.obsidian-search/<mac>/semantic-search.db`
  inside the vault (`<mac>` is the computer's name, or
  `OBSIDIAN_SEARCH_MACHINE_NAME`). It syncs with the vault, but only its own
  Mac writes it, so iCloud never reconciles two versions of one database.
- **Indexing at startup runs in the background**, so the client connects at
  once instead of waiting minutes on a first build. `get_index_status` reports
  the machine, the state (`indexing` with files done of total, then
  `watching`) and files that failed to index.

### Changed — search

- **Every chunk starts with its note's place in the vault**, "Folder / Sub /
  Title", then its headings, so a passage from the middle of a note still says
  what it belongs to, in its embedding and in the keyword index.
- **Hybrid search:** queries are matched by meaning and by keywords (BM25 over
  an FTS5 index of the same chunks, in the same database file), and the two
  rankings merged by reciprocal rank fusion. `OBSIDIAN_SEARCH_KEYWORD_SEARCH=false`
  turns keywords off. Passages only keywords found still report their
  similarity in meaning as their score.
- **Chunks default to 300 tokens** (from 512) with 45 of overlap (from 50).

Measured with `obsidian-search-eval` on a 268-note vault and 22 questions
(rank of the expected note):

| | hit@1 | hit@3 | hit@5 | hit@10 | MRR@10 |
|---|---|---|---|---|---|
| 0.5.0 | 55% | 77% | 77% | 86% | 0.672 |
| + indexing fixes | 50% | 77% | 86% | 91% | 0.658 |
| + context in chunks | 68% | 82% | 82% | 91% | 0.745 |
| + 300-token chunks | 77% | 86% | 91% | 95% | 0.830 |
| + keyword search (now the default) | 82% | 95% | 95% | 95% | 0.879 |

### Changed — the tools a model sees

- **Server instructions** describe the vault, its paths and that writes only
  add; tool routing stays in each tool's description.
- **Every tool description is a contract**: what it does, when to use it, what
  it returns and its limits, in place of one-liners and "IMPORTANT: Always…"
  steering. Every parameter is described; source types are an enum; `top_k` is
  bounded 1–50.
- **MCP annotations and titles** on every tool: read-only, destructive,
  idempotent and open-world hints a client can use for permission prompts.
- **Paths are relative to the vault** in every result, and accepted back as
  such. Absolute paths inside the vault are still accepted.
- **`index_note` and `index_pdf` are one tool, `index_file`.**
- **`get_note_content` refuses a PDF** with a pointer to searching it, instead
  of failing to decode it.
- The weekly-note naming hint in `get_note_content` described one person's
  vault; that belongs in `OBSIDIAN_SEARCH_VAULT_GUIDE`.

### Removed

- **The HTTP API.** `obsidian-search-api` (FastAPI on port 51234) is gone, with
  everything that existed only for it: the `/search`, `/status`, `/health`,
  `/ingest/*`, `/reindex` and `/index/document` routes, the bearer token, the
  `OBSIDIAN_SEARCH_HOST`, `_PORT` and `_API_TOKEN` settings,
  `scripts/start-backend.sh`, `docs/server-hosting.md`, and the `fastapi`
  dependency. MCP is the only way in. The MCP server already runs its own file
  watcher, and its startup reconciliation catches up on anything that changed
  while it wasn't running. The docs now show reaching a Mac mini's vault from
  another Mac by having Claude Desktop start the server over SSH.

### Migration

- **Nothing to rebuild by hand.** Each Mac builds a new index in its own folder
  the first time this version starts, in the background, and never opens the
  old shared `.obsidian-search/semantic-search.db`. Delete that file once every
  Mac runs this version. (Chunks are also built differently now, which the
  index profile records: an index built the old way is refused, never mixed.)
- **Remove `OBSIDIAN_SEARCH_HOST`, `OBSIDIAN_SEARCH_PORT` and
  `OBSIDIAN_SEARCH_API_TOKEN` from any `.env` file.** An `OBSIDIAN_SEARCH_` entry
  in `.env` that isn't a setting stops the server at startup. Set as environment
  variables, they are ignored.
- **Unload any launchd job or systemd service that ran `obsidian-search-api`.**
  The command no longer exists, so the job would fail and restart forever.

---

## [0.5.0] — 2026-09-04

Sixteen PRs (#24–#39) from a full review of the codebase. Two changes need
action on upgrade — see **Migration** at the end of this section.

### Fixed — correctness

- **A legacy index was accepted as though verified.** The profile guard only
  compared against a *previously recorded* profile, and an index built before
  that key existed has none — so the server adopted the new profile and went on
  answering queries from vectors embedded with the old prefixes. It now falls
  back to what such an index must contain, refusing an incompatible one while
  still accepting an index that was genuinely nomic all along. (#36)
- **Tag filtering matched substrings.** A scalar `tags: work` in frontmatter
  stayed the string `"work"` rather than becoming a list, so filtering for the
  tag `or` matched it. Tags are now normalised from whatever YAML produced —
  scalars, comma-joined strings, lists, numbers. (#37)
- **Inline `#tags` were never indexed** — only frontmatter was read, though
  inline tagging is how most vaults are organised. Body tags are now extracted
  and merged, skipping code blocks, headings, all-numeric tags and URL
  fragments. (#37)
- **Special blocks only registered when alone in their section.** One line of
  prose above a table meant the table fell through to sentence splitting and
  its rows were shredded across chunks; same for diagrams and callouts.
  Sections are now split into runs of one block type each — a 200-row table
  preceded by a sentence keeps all 200 rows with the header repeated. (#37)
- **Small chunks merged across section boundaries**, inheriting the previous
  chunk's heading, so search reported the wrong breadcrumb. Merging now
  requires the same section — and, after a follow-up, still coalesces
  different block kinds within one section, since requiring an identical kind
  turned an alternating prose-and-table note into thirty ~36-character
  fragments. (#37)
- **`EMBEDDING_BATCH_SIZE` never reached the model** (`encode()` hardcoded 32),
  and **`DEFAULT_TOP_K` was unreachable** because both entry points always sent
  an explicit `top_k`. Both settings now work. (#38)
- **The watcher trusted whatever path an event carried.** `on_moved` forwarded
  `dest_path` unchecked, so a note moved out of the vault was indexed at its
  new location outside it. Events are now confined to the vault. (#38)
- **A failed NLTK tokeniser download aborted indexing.** The download runs on
  first use, inside indexing, on watcher threads — and the retry was unguarded,
  so an offline or proxied first run propagated a LookupError instead of
  falling back to regex sentence splitting. (#39)
- **The reranker silently dropped candidates** if the model returned a
  different number of scores than pairs (`zip(strict=False)`). It now raises.
  Its docstring also claimed ANN distance was a secondary sort key; ties
  actually rely on sort stability, which the comment now says. (#39)


- **Concurrent index writes were failing silently.** `VectorStore` shares one
  SQLite connection across threads, and both write paths issued a bare
  `BEGIN IMMEDIATE` with no lock. A single connection has one transaction slot,
  so overlapping writes raised *"cannot start a transaction within a
  transaction"* — and the loser's `rollback()` discarded the winner's work.
  Reachable whenever two notes were saved at once. A 4-thread × 60-write repro
  failed 129 of 240 writes; writes now serialise through a lock and it passes
  clean. (#24)
- **Embedding prefixes belonged to a different model.** The nomic task prefixes
  (`search_document: ` / `search_query: `) were applied unconditionally, but
  the default model became `BAAI/bge-small-en-v1.5` in 0.4.0 — so every chunk
  and query since then was embedded with another model's instruction text
  prepended. Prefixes are now per-model, and the index records an embedding
  profile so a mismatch fails loudly instead of returning quietly wrong
  rankings. (#27)
- **Filtered searches silently under-returned.** `source_types` and `tags`
  were applied after a fixed ANN candidate window, so a rare filter returned
  nothing — searching for PDFs when the 250 nearest chunks were all markdown
  gave no results despite matching PDFs existing. The search now widens `k`
  until enough results survive the filter. (#30)
- **`/reindex` skipped every PDF** and indexed markdown inside `.obsidian/`,
  because it globbed `*.md` and never applied the exclusion rules that startup
  reconciliation did. Both now share one definition of an indexable file. (#27)
- **`last_indexed_at` reported a note's mtime**, not when indexing ran, so
  `/status` looked fresh whenever a note was edited. It is now stamped on
  write, and is `null` on an index built before this. (#30)
- **Two processes each claimed the vault.** The API and MCP servers both start
  a watcher, so running both meant two startup reconciliations and two writers
  on every save. They now take an exclusive per-vault lock; the loser stands
  down and reports `is_watching: false`. (#27)

### Fixed — security

- **Path confinement was implemented in one place out of six.** MCP's
  `get_note_content` checked that a path stayed inside the vault;
  `/ingest/pdf`, `/ingest/file`, `/index/document`, and MCP
  `index_pdf`/`remove_from_index` did not, so any local client could index an
  arbitrary file and read it back through `/search`. One shared check now
  guards every path that crosses the boundary, resolving symlinks on both
  sides. Out-of-vault paths return `403`. (#24)
- **The HTTP API had no authentication**, while the docs instructed
  `HOST=0.0.0.0` for Mac mini hosting — so the documented deployment exposed
  note contents and file indexing to the whole network.
  `OBSIDIAN_SEARCH_API_TOKEN` now gates every route except `/health`, and the
  server refuses to start on a non-loopback host without one. `/health` no
  longer returns `vault_path`. (#29)
- **`/ingest/url` was an unrestricted fetcher** — "index this article" could
  be pointed at a router admin page or `169.254.169.254`, with the response
  readable through search. Non-http(s) schemes and private, loopback, and
  link-local targets are now refused, every redirect hop is re-validated, and
  bodies over 10 MB are rejected. (#29)

### Changed

- The reindex query behind `list_indexed_files` moved from the MCP layer onto
  `VectorStore`, which was reaching into the store's private connection and
  writing its own SQL. (#38)
- **`journal_mode=DELETE` + `synchronous=FULL`, reversing the WAL switch made
  in 0.4.0.** WAL keeps `-wal`/`-shm` sidecars beside the DB, which lives
  inside the iCloud-synced vault — iCloud can upload the `.db` and its `-wal`
  at different moments and materialise a torn database on another Mac. The
  concurrency WAL bought is no longer needed now that one process owns the
  watcher, and a rollback journal leaves exactly one file to sync. Existing WAL
  indexes convert on first open with their rows intact. (#28)
- **The Obsidian plugin is removed.** In-editor search is no longer the
  direction; MCP is the only client surface. Obsidian now participates as an
  ordinary editor — it saves files and the watcher notices. The HTTP API is
  kept for local scripts. (#26)
- **`OBSIDIAN_SEARCH_DEVICE` replaces per-model device guesswork.** The
  reranker chose MPS on its own, undoing the CPU default the embedder adopted
  in 0.4.7 to avoid ~1 GB of address-space overhead. Both now honour one
  setting, defaulting to `cpu`. (#31)
- Reindex jobs are owned by the router rather than module globals, so two apps
  in one process no longer report each other's progress. (#31)
- The app version served at `/openapi.json` is read from package metadata; it
  had been hardcoded to `0.1.0` since 0.1.0.

### Added

- **Vault writes over MCP** — `create_note` and `append_to_note`. Additive
  only: create refuses to touch an existing file, append refuses to create
  one, so no tool call can destroy existing writing. Markdown only,
  vault-confined, and indexed inline so new content is searchable
  immediately. (#25)
- `index_note` MCP tool, replacing the plugin's "reindex current note". (#26)
- CI runs on **every** pull request, not only those targeting `main` — a PR
  stacked on another PR's branch previously got no checks at all. (#32)

### Removed

- `IndexStatus` and `IndexedFile` models, referenced only by their own tests —
  the API uses its own response schema and the MCP tools return plain dicts.
- 30 redundant `@pytest.mark.asyncio` markers, since `asyncio_mode = "auto"`
  is configured.
- `markdown-it-py` — declared as a dependency but never imported; the chunker
  is a hand-rolled header/block scanner.
- The CORS middleware, which existed only for the Obsidian Electron origin.

### Migration

**Rebuild the index.** The embedding-prefix fix changes the vectors the default
model produces, so an index built before this release is not comparable with
new queries. The server detects this and refuses to start — including for
indexes predating profile tracking, where it falls back to what such an index
must contain rather than assuming the best. If you were running the nomic model
throughout, your index is genuinely compatible and will be accepted as-is.

```bash
rm /path/to/vault/.obsidian-search/semantic-search.db
```

It re-indexes automatically on next startup, and search quality should improve.

**Set a token if you bind beyond loopback.** `OBSIDIAN_SEARCH_HOST` other than
`127.0.0.1` now requires `OBSIDIAN_SEARCH_API_TOKEN` or the server exits at
startup:

```bash
python -c 'import secrets; print(secrets.token_urlsafe(32))'
```

---

## [0.4.7] — 2026-05-31

- Force the CPU device for the embedder, avoiding ~1 GB of permanent MPS
  address-space overhead on Apple Silicon (unified memory maps model weights
  into both CPU and GPU space)

## [0.4.5] — 2026-05-30

- Flush the MPS/CUDA allocator cache after each `encode()` so device memory is
  returned to the OS rather than held by the caching allocator

---

## [0.4.0] — 2026-05-29

### Performance

- **~10× memory reduction** — default embedding model switched from
  `nomic-ai/nomic-embed-text-v1.5` (~1.5 GB, 768 dims) to
  `BAAI/bge-small-en-v1.5` (~130 MB, 384 dims). Idle process memory drops
  from ~1.4 GB to ~200–300 MB. The previous model remains available via
  `OBSIDIAN_SEARCH_EMBEDDING_MODEL=nomic-ai/nomic-embed-text-v1.5`.
- **SQLite WAL mode** — `journal_mode=WAL` + `synchronous=NORMAL` replaces
  `DELETE` + `FULL`. Search queries can now run concurrently with background
  indexing without full-DB write locks, and fsync overhead is reduced.
- **Bounded batch embedding** — the ingestion pipeline now embeds and upserts
  in 256-chunk batches instead of one allocation per file, capping peak numpy
  memory during large PDF or web-page ingestion.
- **Streaming vault reconciliation** — startup no longer materialises two full
  path lists for the entire vault; files are streamed directly from `rglob`
  generators into the indexing loop.

### Resource Management

- **Serialised embedding** — all `encode()` calls are serialised behind a
  `threading.Semaphore(1)`. Concurrent watcher events and parallel reindex
  threads queue rather than competing for CPU, preventing CPU spikes during
  vault syncs.
- **`store.close()` on MCP shutdown** — the SQLite connection is now
  explicitly closed in the MCP server's `finally` block. The API server
  already had this; now both paths are consistent.
- **Cursor iteration** — `search()` and `list_files()` now stream rows from
  the SQLite cursor rather than loading full result sets with `fetchall()`.

### New Features

- **Reindex cancellation** — `DELETE /reindex/{job_id}` cancels a running
  reindex job cleanly between files, setting status to `cancelled`. Each job
  now carries a `threading.Event` stop flag.
- **Completed job eviction** — the in-memory job registry evicts all but the
  20 most recent completed/failed/cancelled jobs on each new reindex start,
  preventing unbounded growth.
- **Model quality comparison script** — `scripts/demo.py` gains a `--compare`
  flag that builds indexes for two models side-by-side and prints ranked
  results for a standard eval query set, making it easy to validate search
  quality when switching models.

### Safety

- **Embedding dimension mismatch guard** — `VectorStore.initialize()` stores
  the configured embedding dimensions in a `metadata` table. If the server
  starts with a model whose dimensions differ from the existing index, it
  raises a clear `RuntimeError` with instructions to delete and rebuild the
  index, rather than silently producing wrong results.
- **Dynamic dims** — `Embedder.dims` is now derived from
  `model.get_sentence_embedding_dimension()` after loading, replacing the
  hardcoded `768`. Both server startup paths load the embedder before
  initialising the store so the real dims flow through.
- **`trust_remote_code` scoped to nomic** — `trust_remote_code=True` is now
  only passed for models that require it (`nomic-ai/*`). All other models,
  including the new default, load without it.

### Migration

Switching from v0.3.0 requires rebuilding the search index because the default
embedding dimensions changed from 768 to 384:

```bash
rm /path/to/vault/.obsidian-search/semantic-search.db
```

The server will re-index the vault automatically on next startup. To keep the
previous model instead, set the environment variable before starting:

```bash
OBSIDIAN_SEARCH_EMBEDDING_MODEL=nomic-ai/nomic-embed-text-v1.5
```

---

## [0.3.0] — 2025-04-14

- VaultWatcher wired into MCP server; deleted files are evicted from the index
- Versioned release workflow and bump-version script added

## [0.2.0] — 2025-04-07

- Initial public release with semantic search over Obsidian markdown vaults
- PDF and web-page ingestion via FastAPI backend
- Obsidian plugin for in-editor search *(removed in Unreleased, see #26)*
