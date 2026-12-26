# Changelog

## 0.3.2 — Noema

- Set a default memory budget of 2,000,000,000 bytes per launch. Bound cache
  retention, working sets and concurrency, and report resource refusals.
  [Linux cgroup v2 setup](docs/MEMORY.md) provides hard containment.
  Other launches use preventive checks. Allow separate memory for embeddings.
- Keep the first two manual semantic hits and order later near ties by query
  coverage and the size of each complete cited passage. The optional Python
  helper `store.semantic_context` reports which hits did not fit. See the
  [semantic evidence contract](docs/SPEC.md#semantic-evidence-under-a-character-budget).
- Target 6 MiB of SQLite page cache per connection and avoid loading an old
  vector when a single replacement row cannot match. Keep exact verification
  for possible matches and retain the existing WAL and sync policy. Short
  edit times still vary, and memory checks add cost to small reads.
- Keep the `cortex` package, commands and index schema. Existing v0.3.1
  databases need no migration.

## 0.3.1 — Noema

- Embed repeated sections of a note once, rewrite only the index rows an edit
  changes, and leave the database file alone when nothing changed.
- Reuse the parsed structure of an unchanged note for outlines, sections and
  literal search. Check the vault root once per search where supported,
  then check each file against that directory. New texts and questions
  still use the same embedding service.

## 0.3.0 — Noema

Noema retains the `cortex` distribution, import, console scripts and MCP
server name. The CLI version banner and profile now identify
`RuralNative/Noema`. See the [upgrade checklist](docs/MIGRATION.md) before
opening an older index or granting write access.

- Added automatic, bounded, source-verified lexical request context for cooperating Python hosts.
- Added a vault-bound SQLite catalog, source line references and a provider-free indexing mode.
- Changed defaults to read-only notes and explicit semantic, network, generation and HTTP capabilities. The watcher runs separately and retries settled work.
- Hardened path checks, backups, attachments, move/delete preconditions and inherited client writes. Disabled automatic bulk link rewriting and implicit semantic graph startup.
- Aligned Markdown sections, YAML boundaries and anchor checks. Added bounded synthetic measurements and regressions.
- Prioritized complementary passages, table identifiers and properties. Added limited historical pairing, ambiguity and weak-field warnings, and an experimental stricter field filter.
- Reduced repeated ranking, range lookups and path resolution within a request. Added a short SQLite busy wait and failure reasons. Timing gains vary by workload.
- Added optional, scoped query-vector reuse for manual semantic searches with live provider identity checks.
- Kept all 37 MCP tool names. Added optional version checks for moves, deletes and template targets. Moves default to leaving links alone and refuse automatic rewrites.
- Kept schema 2 and introduced catalog revision 1. Pre-catalog rows need an explicit rebuild before retrieval. Use a separate database and preserve the old one for rollback.

## 0.2.0 — first release of the RuralNative fork

Forked from Gustav-Proxi/cortex at `6f43e67`. Contracts and acceptance
criteria are in [docs/SPEC.md](docs/SPEC.md).

### Added
- `get_note_range` — bounded line/size reads with `version` and
  `next_start_line`. Lines are never split: a bound smaller than the first line
  is refused with `bound_too_small` and the required minimum (also
  `GET /note?start=&end=&max_chars=`).
- `get_outline` — heading outline with ordinals, duplicate occurrence,
  unique anchors, line spans and sizes (also `GET /outline`).
- `search_text` hits now include the enclosing heading breadcrumb, heading
  line, `in_frontmatter`/`in_code` and the file `version`.
- `expected_version` on `write_note`, `append_note`, `patch_note`,
  `set_property`, `POST /write` and `POST /append`: stale writes are refused
  with a `version_conflict` (HTTP 409) and nothing is written. Every Cortex
  writer (including move, delete and attachments) is serialised per note and
  re-checks its path after acquiring the lock.
- Exact embedding reuse keyed on provider, host, model name and digest,
  dimension, endpoint, chunker settings and the embedded input. Reuse is
  disabled when the model digest is unknown. Opt-in batching via
  `CORTEX_EMBED_BATCH=1`.
- `index_status` tool / `cortex.index status` / `GET /index_status`, with
  source and index versions per file.
- `check_links` tool / `cortex.index links` / `GET /links`: dry-run
  validation of wikilinks, embeds, markdown links and heading/block anchors,
  with root-boundary checks on every target (including symlinks) and an honest
  checked/skipped/complete report.
- `get_section` / `patch_note` accept `occurrence` and `"A > B"` breadcrumbs.
- Test suite (`python -m unittest discover -s tests`) and GitHub Actions CI.

### Changed
- Indexing hashes every file and re-indexes when the bytes or the indexing
  signature (model identity, chunker, settings) changed, even with an
  unchanged mtime/size and without `--full`.
- Indexing prepares all vectors before touching the store and swaps a
  file's chunks in one explicit `BEGIN IMMEDIATE` transaction that re-checks
  the source. Failures and interruptions keep the previous snapshot.
- `build --full` no longer wipes the index first; `--no-reuse` forces fresh
  embeddings.
- Headings inside code fences are ignored by `get_section`, `patch_note` and
  `get_metadata`.
- Index and watch logs no longer print note names (`CORTEX_LOG_PATHS=1` to
  opt in) or exception messages (codes only).
- `reindex` no longer prints to stdout (which broke the stdio MCP stream).
- Dependency pinned to `mcp>=1.2.0,<2` (mcp 2.x removed `mcp.server.fastmcp`).

- Embedding vectors must be lists of finite numbers (no NaN/Infinity, strings,
  booleans or nulls); bad vectors fail the file before the store is touched,
  and non-finite stored vectors are never reused.
- `THIRD_PARTY_NOTICES.md` and `licenses/`: copyright notices and license
  texts for every identified component of the vendored web bundles and fonts
  (which upstream shipped without them), with documented provenance limits.

### Fixed
- FTS backfill never ran for databases created before keyword search existed,
  so re-indexing such rows failed with "database disk image is malformed".
  `connect()` now detects and rebuilds the keyword index.

### Migration
- The index schema moves to v2 additively on first open: new `files` and
  `meta` tables, a nullable `chunks.embed_key` column and `files.signature`.
  Existing vectors are kept and stay searchable as `legacy`, but they are
  re-embedded once on the next build, because nothing records which bytes or
  model produced them. Older Cortex can still open the database. See "Store
  migration and rollback" in the spec.
