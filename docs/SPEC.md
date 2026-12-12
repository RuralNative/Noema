# Cortex 0.2 — reliability and structure specification

Status: implemented in 0.2.0. Scope: the Python engine (`cortex/`), its MCP
tools and the loopback JSON API. The Obsidian plugin, web UI and macOS app are
unchanged.

## Goals

Make Cortex safe to use as the shared read/write layer for agents working on a
markdown vault:

1. Bounded note reads.
2. Useful bounded heading outlines.
3. Source-backed literal search context.
4. Safe participating writes.
5. Transaction-safe incremental indexing.
6. Exact unchanged-chunk embedding reuse.
7. Source/index freshness and privacy-safe progress.
8. Link and anchor validation (dry run).

## Non-goals

- No change of embedding provider or model; Ollama + `nomic-embed-text` stay the
  default. No paid or remote service, no new monitoring framework.
- No locking of editors that don't participate (Obsidian, vim, sync clients).
- No automatic link rewriting, deletion or moving as part of link checks.
- No wider file access: no new delete/move capabilities, no new roots, no
  writes outside the vault, no change to the `run_command` gate.
- No guarantee of zero index lag for notes that are being edited continuously.
- Setext headings are not recognised (they never were).

## Shared definitions

- **Line numbers** are 1-based over the whole file as Python's
  `str.splitlines()` splits it, frontmatter included — the numbering
  `search_text` has always used.
- **Version**: `"sha256:" + sha256(file bytes).hexdigest()`. It's computed from
  the exact bytes read, in the same read that produced the returned content.
- **Structure** (`cortex/markdown.py`): a leading `---` … `---`/`...` block is
  frontmatter. Fenced code is ```` ``` ```` or `~~~` (3+), closed by the same
  character with at least the same length; an unclosed fence runs to end of
  file. ATX headings are 0–3 spaces + 1–6 `#` + whitespace; a closing `#` run is
  stripped. Nothing inside frontmatter or fences is a heading or a link.
- **Heading matching** is NFC-normalised and case-folded (`"Café"` matches
  `"CAFÉ"` in either Unicode composition). Titles are returned verbatim.
- **Duplicates**: every heading has a unique `ordinal` (document order) and an
  `occurrence` (1-based among headings with the same breadcrumb path). `anchor`
  is a GitHub-style slug (lowercase, punctuation dropped, Unicode letters kept,
  spaces → `-`), made unique in document order by appending `-1`, `-2`, … until
  the slug is unused. So `X, X, X-1` gives `x, x-1, x-1-1`, as GitHub's slugger
  does.

## 1. Bounded note reads

`get_note_range(path, start_line=1, end_line=0, max_chars=0, expected_version="")`
(MCP) and `GET /note?path=&start=&end=&max_chars=&version=` (HTTP; the old
`/note?path=` response is unchanged when none of those parameters is present).

- Returns whole lines `start_line..end_line` inclusive (`end_line=0`: to end of
  file). With `max_chars>0` it stops **before** the first line that would push the
  output over `max_chars`.
- The result is always a contiguous prefix of the requested range. There are
  never gaps. `next_start_line` is the first line not returned (or `null` when
  the requested range is complete).
- Lines are never split. If the **first** requested line alone is longer than
  `max_chars`, the read is refused with
  `{"error": "bound_too_small", "line", "required_max_chars", "max_chars"}`
  and **no content** (HTTP 400). The caller retries that line with at least
  `required_max_chars`, or uses `get_note`.
- Fields: `path, version, total_lines, total_chars, start_line, end_line`
  (last returned line), `requested_end_line, returned_lines, returned_chars,
  truncated, truncated_by` (`"max_chars"` or `null`), `next_start_line, eof,
  content`.
- `expected_version`: if given and different from the file's current version,
  the call fails with `version_conflict`. Pass the previous page's `version` so
  pages from two different versions of a note are never spliced together.
- Errors: `start_line < 1`, `end_line < start_line`, negative bounds,
  `start_line > total_lines + 1`, non-text files, and every existing path rule
  (vault escape, symlink escape, protected folders, external files only under
  configured roots).
- `get_note` is unchanged (unbounded raw text).

Acceptance (`tests/test_structure_reads.py::BoundedReadTests`): unbounded result
equals `get_note`; line ranges are exact; paging with `max_chars=40` reassembles
the file byte-for-byte with every page within the bound; a bound smaller than the
first line is refused without content and the retry with `required_max_chars`
succeeds; stale `expected_version` is refused; bad bounds and escapes are
rejected.

## 2. Heading outlines

`get_outline(path, max_headings=0, max_depth=0)` (MCP), `GET /outline` (HTTP).

Returns `path, version, total_lines, total_chars, frontmatter`
(`{start_line, end_line}` or `null`), `total_headings` (after the depth filter),
`returned_headings, truncated` and `headings[]`, each with: `ordinal, level,
title, path` (breadcrumb list), `breadcrumb` (`"A > B"`), `occurrence, anchor,
start_line, body_end_line` (before the next heading of any level), `end_line`
(end of the section including sub-sections), `lines, chars`.

`get_section(path, heading, occurrence=0)` now accepts an `"A > B"` breadcrumb
and an `occurrence` selector. Both it and `patch_note` use the same parser.

**Compatibility change:** `get_section`, `patch_note` and `get_metadata`
no longer treat `# lines` inside code fences as headings. Upstream did, which
let a shell comment in a code block hijack a section edit.

Acceptance (`StructureTests`, `OutlineTests`): frontmatter span, fenced and
`~~~` blocks ignored, closing hashes stripped, duplicate `occurrence`/`anchor`,
Unicode matching, section spans and depth/count bounds.

## 3. Literal search context

`search_text` keeps its arguments, `k` limit, `folder` scoping and the
`path, line, text` fields. Each hit adds, from the **same read** of the file:
`heading` (breadcrumb), `heading_path, heading_line, heading_ordinal,
in_frontmatter, in_code, version` and `source: "file"`.

Semantic tools (`semantic_search`, `hybrid_search`, …) return indexed
snapshot text. A hit whose source changed since it was embedded is marked
`[indexed snapshot; source changed since indexing]`, and a hit whose source is
gone is marked `[indexed snapshot; source missing]`.

Acceptance (`SearchTextContextTests`, MCP test): breadcrumb and heading line are
correct, the version equals the hash of the file bytes, frontmatter and code hits
are flagged, and `folder`/`k` behave as before.

## 4. Safe participating writes

`write_note`, `append_note`, `patch_note`, `set_property` (MCP) and
`POST /write`, `POST /append` (HTTP) take an optional `expected_version`:

| value | meaning |
|---|---|
| `""` (default) | unconditional — the upstream behaviour |
| `"absent"` | create-only: the note must not exist |
| `"sha256:…"` | the note must currently be exactly this version |

Mechanism, per note:

1. Resolve the path, then take an in-process lock and an advisory `flock` on a
   lock file **outside** the vault (`CORTEX_LOCK_DIR`, default
   `<index dir>/locks`; the file name is a hash of the path, so no note names
   appear there). **Every** Cortex vault writer takes this lock, participating
   or not: write/append/patch/property, delete, attachments (`write_bytes`),
   `move_note` (source **and** destination, locked in sorted order, so moves
   can't deadlock) and each note rewired by a move. After the lock is acquired,
   the path is resolved **again**; if the mapping changed while waiting (e.g. a
   parent folder was swapped for a symlink), the write is refused.
2. Read the current bytes and compare their version with `expected_version`.
   On mismatch, raise `version_conflict` and write nothing, including no
   `.trash` backup.
3. Build the new content, write it to a temp file in the same directory and
   fsync it.
4. Re-read the target just before `os.replace`. If it changed, the temp file is
   removed, any backup copy is removed, and `version_conflict` is raised.
5. `os.replace`, fsync the directory, and return the new `version`.

Conflict response: MCP returns JSON `{"error": "version_conflict", "path",
"expected_version", "current_version", "written": false}`; HTTP returns 409 with
the same body.

Limits:
- The advisory lock binds only Cortex processes. An external editor can still
  write between step 4 and step 5, a window of microseconds. The atomic rename
  alone is not compare-and-swap, and Cortex doesn't claim it is.
- A parent folder swapped for a symlink *after* the post-lock re-check (step 1)
  isn't detected. Cortex then writes to the path it validated; it never
  resolves a link a second time.
- `flock` is POSIX-only. Where `fcntl` is unavailable (Windows), writers are
  serialised only within one process. `flock` on network filesystems is
  advisory and may not be honoured across hosts.

Unchanged: `resolve()` vault confinement (symlinks resolved, `..`/absolute paths
refused), protected folders, file-mode preservation, `.trash` backup on
overwrite, and the existing delete/move semantics (which now also take the lock).

Acceptance (`tests/test_writes.py`): every tool refuses a stale version with the
bytes unchanged and no backup; matching versions chain correctly; create-only;
legacy calls unchanged; a change injected between check and rename is refused;
8 concurrent writers with the same version produce exactly one write; `0600` is
preserved; escapes are refused; lock names don't leak note names; HTTP returns
409. `LockParticipationTests`: move (both ends), delete and attachment writes
wait for the note lock, and a parent folder swapped for an out-of-vault symlink
while a writer waits is refused with nothing written outside.

## 5. Transaction-safe incremental indexing

Per file (`index.index_file_report`):

1. Stat, then read the bytes **once**; compute the version and the file's
   **indexing signature** (§6). The file is `unchanged` only if its committed
   snapshot has the **same version and the same signature** and the model
   identity is verifiable. mtime/size alone are never trusted. If the bytes are
   identical but the stat differs, only the recorded stat is refreshed.
2. Chunk, then prepare every vector: reuse exact cached ones (§6) and embed the
   rest. A failure or interrupt here touches nothing in the store.
3. `store.replace_file` refuses to run inside an already-open transaction
   (`TransactionError`): it never commits or absorbs a caller's pending work.
   It then opens one explicit `BEGIN IMMEDIATE` transaction (the write lock is
   taken up front), deletes the old rows, inserts the new rows and upserts the
   `files` record. Just before COMMIT it re-stats and re-hashes the source. If
   the source changed, it rolls back and reports `changed_during_run`. Any
   exception rolls back.
4. Failed and changed attempts are recorded on the `files` row (`status`,
   short `error`, `attempt_at`) **without** touching the committed snapshot.

`build --full` no longer wipes the index first. It re-checks every file, and each
old snapshot survives until its replacement commits. Files that vanished from
disk are pruned, as before, only within the roots this run reconciles.

Outcomes: `indexed, unchanged, empty, failed, changed_during_run, ignored,
missing`. `build()` returns a counts-only report, and the `reindex` tool includes
it. `index_file()` keeps its old `int` return for callers.

The `reindex` MCP tool now runs the build quietly. Upstream printed progress to
stdout, which corrupts the stdio MCP stream.

Acceptance (`TransactionSafetyTests`): an embedding failure, a failure during
`build --full`, a `KeyboardInterrupt` during embedding and an injected SQLite
error halfway through insertion each leave the previous chunks and vectors
byte-identical. A source edited during embedding is reported, not committed,
and converges on the next run. Deleted notes are pruned. The swap issues
`BEGIN IMMEDIATE` and refuses (without committing it) a caller's open
transaction. `IncrementalCorrectnessTests`: same-size, same-mtime byte changes,
model digest changes and chunker-setting changes are re-indexed without
`--full`; an unknown digest re-embeds every run and stores no reuse keys; the
host is part of the identity. `test_store_migration.py`: rows from a pre-FTS database
can be replaced.

## 6. Exact embedding reuse

Each stored chunk carries `embed_key = sha256(json([key version, model identity,
chunker signature, "search_document: ", exact embedded input]))`, where:

- **model identity** = provider (`ollama`), host (`OLLAMA_HOST`), model name,
  the model digest reported by Ollama's `/api/tags`, `EMBED_DIM` and the
  endpoint used. It is re-queried once per `build()` and once per watcher batch;
- **chunker signature** = markdown/text chunker, `CHUNKER_VERSION`,
  `CHUNK_CHARS` and `CHUNK_OVERLAP`;
- **embedded input** = heading breadcrumb + chunk text, exactly as embedded.

Each file's `files.signature` records everything except the text (key version,
model identity, chunker signature, prefix). A changed signature re-indexes the
file on the next incremental build, without `--full`.

A vector is reused only on an exact key match, and only if its blob is exactly
`4 × EMBED_DIM` bytes. If the model digest is **unknown** (Ollama doesn't list
the model), the weights can't be identified: nothing is reused, no key is
stored (so later runs can't reuse those vectors either), and no snapshot counts
as current, so every build re-embeds. Vectors from schema-v1 rows have no key
and are never reused. `build --no-reuse` forces fresh embeddings.

**Batching.** Ollama's `/api/embed` accepts a list of inputs; the legacy
`/api/embeddings` takes one. Batching is **opt-in**
(`CORTEX_EMBED_BATCH=1`, `CORTEX_EMBED_BATCH_SIZE`, default 16):

- each request carries at most `BATCH_SIZE` inputs;
- the response must contain exactly one vector per input, each `EMBED_DIM` long,
  or the whole file fails and keeps its previous snapshot;
- order is taken from Ollama's documented contract (embeddings follow input
  order). Cortex can check count and width but can't verify order;
- `/api/embed` may return differently normalised vectors from
  `/api/embeddings`. The endpoint is therefore part of the key, queries use the
  same endpoint, and **switching modes requires `index build --full`**.

No concurrency was added: files are still embedded one request at a time.

Provider contract and its public source:
- Ollama API reference (official docs in the Ollama GitHub repository,
  https://github.com/ollama/ollama/blob/main/docs/api.md): `POST /api/embed`
  takes `input` as a string **or a list of strings** and returns `embeddings`
  as the corresponding list. The legacy `POST /api/embeddings` takes one
  `prompt` and returns one `embedding`. `GET /api/tags` lists local models with
  a `digest`. The list-input / corresponding-output contract was confirmed
  against the official raw docs during review.
- nomic-embed-text task prefixes (`search_document:` / `search_query:`):
  https://huggingface.co/nomic-ai/nomic-embed-text-v1.5

**Trust assumption:** Cortex relies on the documented correspondence, so the
i-th returned vector is stored for the i-th input. It verifies the count, the
width and that every value is a finite number, but it **cannot verify order**.
Normalisation differences between the two endpoints aren't relied on either
way: the endpoint is part of the key. Batching therefore stays opt-in with
bounded batch size and no concurrency.

**Vector validation (both modes):** every vector must be a list of exactly
`EMBED_DIM` finite numbers. `NaN`, `±Infinity`, strings, booleans, `null` and
nested lists are refused with `EmbedError(code=bad_value)` **before** the store
is touched, so the file keeps its previous snapshot. Stored vectors containing
non-finite values are never reused.

Acceptance (`ReuseTests`): only changed chunks are sent to the provider; reused
blobs are identical to fresh ones; a heading rename, a model digest change, a
chunk-setting change and `--no-reuse` each invalidate; a wrong dimension is never
reused; batch mode uses bounded requests, a short batch response fails the file
and keeps its snapshot.

## 7. Freshness and progress

`index_status(path="", limit=50)` (MCP), `python -m cortex.index status`,
`GET /index_status`. It **hashes every source file** and compares it with the
committed `files` records. It returns `as_of, model_identity_verified,
files_on_disk, chunks_indexed, states, coverage, complete, items` (files needing
attention, capped by `limit`), `items_total` and `truncated`. Each item carries
`source_version` (hash of the current bytes), `index_version` (hash of the
bytes the snapshot was built from) and `index_signature_current`.

States: `fresh`, `empty`, `dirty` (source bytes differ from the snapshot, even
with identical mtime and size), `stale_signature` (same bytes, but the
model/chunker/settings changed), `unverified` (same bytes, but the model digest
is unknown right now), `not_indexed`, `failed` / `changed_during_run` (with
`has_snapshot` and `snapshot_current`), `orphaned` (indexed but gone from disk),
and `legacy` (indexed by schema-v1 code; kept but not trusted, so the next
build re-indexes it).

It's a point-in-time comparison and makes no zero-lag promise. Nothing re-embeds
from a status call. `build()` never retries in a loop, and the watcher indexes
once per settled burst of filesystem events.

Logs: index and watch logs, and the `files.error` column, carry counts, states
and content-free error codes only: `EmbedError(code=unreachable|http_<n>|
bad_response|no_embedding|bad_dimension|bad_batch_count)`,
`<OSError class>(errno=…)`, or a bare exception class. Exception messages are
never logged, because provider and OS messages can echo note text, URLs or
paths. Note names appear only with `CORTEX_LOG_PATHS=1`, and note text never
does. The `DB:` path line was dropped from build output.

Acceptance (`MigrationAndStatusTests`, `test_error_text_is_privacy_safe`): each
state is detected, including a same-mtime, same-size edit; source and index
versions are reported; coverage and limits are correct; default logs and stored
errors contain no note names, note text or URLs, and logs do contain names with
`CORTEX_LOG_PATHS=1`. Every test also asserts that it leaked no SQLite
connections.

## 8. Link validation

`check_links(path="", folder="", limit=200)` (MCP), `python -m cortex.index
links` (exit 1 on errors), `GET /links`. The full resolution rules are in the
`cortex/links.py` docstring. In summary:

- It checks `[[wikilinks]]`, `![[embeds]]` (including in frontmatter properties)
  and markdown links `[t](rel/path.md#anchor)`, but not links inside code
  fences or inline code. Links with a URL scheme are counted and skipped.
- Errors: `missing_target`, `escapes_vault`, `missing_anchor`, `missing_block`,
  `malformed_anchor` (an empty component: `[[N#]]`, `[[N# ]]`, `[[N##]]`,
  `[[N#A##B]]`, `[[N#^]]`), and `unreadable_target` (the target exists but
  can't be read as UTF-8 text, so its anchors can't be checked).
  Warnings: `ambiguous_target` (several notes share the name; candidates are
  listed) and `duplicate_anchor` (heading text matching several headings;
  resolves to the first).
- Root boundary: **every** resolved target, whether a note or an asset and with
  or without an anchor, must really live inside the vault. Targets that leave
  the root lexically (`../`), through a symlinked file, or through a symlinked
  folder are `escapes_vault`. Detection uses `stat`/`realpath` only, so such
  targets are never read.
- Anchors: wikilinks match heading text (case/Unicode-insensitive, nested
  `#A#B`). Markdown links match the **unique GitHub slug first**, then heading
  text (`%20` decoded). With headings `X, X, X-1` (slugs `x, x-1, x-1-1`),
  `[t](n.md#x-1)` and `[t](n.md#X-1)` both mean the **second "X"**, as on
  GitHub; the heading titled "X-1" is `#x-1-1` in a markdown link, or
  `[[n#X-1]]` as a wikilink. `#^id` matches block ids. `[t](n.md#)` links the
  note itself.
- Honest coverage: the report has `notes_considered`, `notes_checked`,
  `notes_skipped` and a `skipped` list of `{source, reason}` (e.g.
  `PermissionError`, `UnicodeDecodeError`, `escapes_vault` for a symlinked
  note). `complete` is true only when nothing was skipped. `truncated` refers
  only to the issue list being capped by `limit`.
- It's a dry run: `files_modified` is always 0 and nothing is rewritten.

The existing `outgoing_links`/`backlinks` behaviour is unchanged.

Acceptance (`tests/test_links.py`): every issue kind is found with correct line
numbers, valid links of every form pass, relative links from subfolders
resolve, the vault bytes are unchanged afterwards, and limits and path safety
hold. `LinkEdgeCaseTests`: empty and malformed anchors produce findings, not
crashes; symlinked note, asset and folder targets (with and without anchors)
are `escapes_vault`; unreadable and non-UTF-8 sources are counted as skipped
with `complete: false`, and as targets they are `unreadable_target`; markdown
slug precedence resolves `#x-1` to the second "X".

## API compatibility

- Every upstream MCP tool keeps its name, required arguments and output shape.
  New arguments are optional and default to the old behaviour. New fields are
  additive (`version` on write results and `get_metadata`, context fields on
  `search_text`).
- New tools: `get_note_range`, `get_outline`, `index_status`, `check_links`.
- HTTP: `/note`, `/write` and `/append` are unchanged without the new
  parameters. New routes: `/outline`, `/index_status`, `/links`. Conflicts return 409.
- Behaviour changes: fence-aware headings (§2); `build --full` no longer
  wipes first (§5); every build hashes every file (one read per file, no
  embedding) instead of trusting mtime; upgrading a v1 index re-embeds once
  (§migration); logs no longer print note names by default (§7);
  `get_note_range` rejects `start_line=0`.
- Dependency: `mcp>=1.2.0,<2`. mcp 2.x removed `mcp.server.fastmcp`, so the
  unpinned upstream install failed to start.

## Store migration and rollback

Schema v2 is **additive**. On first `connect()` it adds a nullable
`chunks.embed_key` column and its index, a `files` table and a `meta` table
(`schema_version=2`). Nothing is dropped or rewritten, and existing vectors are
kept. Existing (v1) snapshots are **not** trusted as current, because nothing
records which bytes or model built them. They stay searchable as `legacy` until
the next build re-embeds each file, and a file whose re-embedding fails keeps its
v1 chunks. Upgrading therefore costs one full re-embed of the vault.

`connect()` also repairs an upstream FTS bug. The old backfill check used
`count(*)` on the external-content FTS5 table, which reads `chunks`, so rows
indexed before FTS existed were never added to the keyword index, and deleting
them later failed with "database disk image is malformed". `connect()` now
compares FTS5's `chunks_fts_docsize` count with `chunks` and runs FTS5
`'rebuild'` if they differ. Nothing is re-embedded.

Rollback: older Cortex (schema v1) can open a v2 database unchanged. It ignores
the new column and tables, and its inserts leave `embed_key` NULL, so those rows
are never reused. If old code re-indexes a file, the v2 `files` record goes stale
and the file shows as `dirty` until v2 re-indexes it. To remove v2 entirely, keep
a copy of the DB before upgrading, or rebuild with the old version. Deleting the
DB and rebuilding is never required.

## Security and privacy

- Path confinement is unchanged: every path goes through `resolve()` /
  `resolve_readable()`, and external roots stay read-only. Link checks never read
  outside the vault (`escapes_vault` is reported without opening anything).
- Lock files live outside the vault, are mode `0600` in a `0700` directory, and
  are named by hash.
- Default logs and stored errors carry no note names, note text, URLs or paths,
  only exception classes and content-free codes (§7).
- Writes re-resolve their path after taking the lock (§4). Links are checked
  only against files inside the vault.
- The index still contains full note text. Keep `CORTEX_DB` private.
- Tests use only synthetic notes, temporary directories and a fake Ollama on an
  ephemeral loopback port. They never touch `~/.cortex` or a real vault.
