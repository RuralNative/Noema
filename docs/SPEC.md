# Noema reliability and request context

Version 0.3.2 extends the eight 0.2 contracts below. Five principles apply to
the engine and future changes.

1. Obsidian vaults are the supported foundation. State tested conventions and limits.
2. Give cooperating AI agents a common interface to memory in saved notes.
3. Keep useful defaults and explicit optional capabilities. Always enforce access and integrity.
4. Retrieve relevant evidence automatically before dispatch with zero query-time model calls.
5. Measure completeness, precision, source accuracy, freshness and latency together, including fast correct writes.

See [setup and capability dependencies](../README.md) and the [verification
contract](VERIFICATION.md). The Python process operates in one trusted profile
per vault. The host owns authentication and must keep that configuration
outside transient chat.

## Automatic request context

A host routes each original request through `cortex.recall.Client.dispatch`.
The receiver gets the unchanged request and a separate untrusted evidence
object. Global, client or request opt-out skips retrieval. Failure continues
without evidence and a status. Exceptions from the receiver propagate and
never trigger a second dispatch. No query, transcript or answer is persisted.
Restarting a client with the same trusted setup recovers indexed saved facts.
A host omitting this boundary or removing context after dispatch can lose
that benefit. Unsaved facts cannot be reconstructed.

Only read-only SQLite queries and source verification run here. There is no
provider, readiness probe, semantic graph, generation, query rewriting or
hidden build. The request path requires a previously built catalog. Manual
semantic tools are explicit and may contact a provider. They check identity
and omit incompatible or changed passages. Property-constrained search ranks
within the matching paths. General manual vector expansion stops at 4,096
candidates. Manual scores are distances transformed to similarities or
reciprocal rank scores, never confidence probabilities.

Strict dispatch uses a new read-only transaction for each request. SQLite
orders authorized body hits by rank and row ID. The reader takes one hit
per file in that order, then a second per file, continuing up to 64 hits
with a separate overflow check. It fetches the selected chunk ranges in
one query. Multiple missing heading ranges on the same path share a
lookup. Single metadata hits and links can require additional lookups.
A broad match can still require sorting many IDs or scanning many sections
of a single file.

On systems with directory-relative opens, search-only directory handles
and no-follow support, the reader anchors the vault directory for one
request. It checks the root identity, exclusions, individual path components,
file type, size and exact content version before using a source. Other
systems use the existing vault resolver. Neither branch retains source
text, candidate IDs or a database connection across dispatches. These
checks do not provide a filesystem snapshot across concurrent edits.

For a batch of related manual searches inside one trusted caller, a Python
host can wrap its calls in `with cortex.embed.query_cache():`. The default
outside this scope is still one embedding per query. Inside the scope up
to 64 distinct vectors are held in memory in least-recently-used order, keyed by
the verified model identity and a digest of the exact prefixed input.
Treat these vectors as sensitive. Do not share a scope across users.
Copied execution contexts inherit the batch until it closes. Independent
threads start without it. Concurrent misses can both call the provider.
Closing the scope drops the cache, including for inherited contexts.

A hit still checks the live model digest. A miss checks again after embedding.
An unknown or changing identity fails closed. Pass the returned vector
directly to search so the store can compare its identity at ranking time.
Converting it to an ordinary list loses that additional check. Every search
still runs against the index and rechecks source versions and access.
Queries seen only once may cost more owing to the extra identity checks.
This option never enables model access or changes automatic recall.

Automatic recall matches up to 24 lexical terms from the first 2,048 request
characters. It considers up to 64 body and 64 metadata matches and verifies
up to 64 ranked candidates plus a limited first hop of precomputed wikilinks.
It prefers more matching terms, exact phrasing and explicit ISO dates on
ties. Dates are hints. Competing decisions may both matter. Duplicate titles
can lead to abstention. Retrieval gives each source a turn before a second
window from another round. Vocabulary changes without shared terms or aliases, repeated
headings, short requests and ambiguous names can yield misses or noise.
Automatic evidence is vault-only. It excludes oversized sources (default
2 MiB), stale, absent, ignored and unverified records.

Dispatch gives priority to passages adding distinct request terms,
matching properties and exact alphanumeric table cells from the leading
source. Table identifiers may include periods, slashes and hyphens. A
visible code fence lowers confidence in a table match. A clipped example
can still be mistaken for data. Long windows keep up to five whole lines
around the best match. A property hit can supply the nonoverlapping
prefix when the opening section already appears. Linked and indirect
matches remain eligible within the same budget. Ranking can still crowd
out relevant passages, including independent corrections.

For some English ownership and price questions, dispatch checks for
a corresponding signal in the best subject matches. The trusted host
can set the client's `selective` option.

- The default (`None`) warns on weak support. For simple requests naming
  a heading, it can omit a competing subject's field claim when the
  visible passages do not connect those subjects. For a direct ownership
  question it can withhold numeric measurement tables and accompanying
  code samples when there is no holder signal or separate prose.
- `False` keeps the broader topical results with the same warnings.
- `True` is experimental. It limits candidates for recognized fields to
  strong matches with a field signal and can suppress indirect answers,
  exceptions or parts of compound questions.

These checks cover visible windows. They can miss an indirect reference,
a qualification outside a clipped table or an identifier that represents a
person. A price can be expressed without a currency or a numeral. Inspect
the source when a question remains open. No setting relaxes source
checks or enables a model.

When a request explicitly asks about both a prior state and its replacement,
dispatch can pair the leading transition with one otherwise omitted dated
passage. This requires an active replacement statement with matching reference
types and distinct uppercase or numeric codes. The earlier reference must
occur in the request. Both passages must contain the requested scope and
come from nonoverlapping lines of the same verified file version. Competing
references, ambiguous matches or insufficient room retain ordinary packing.
The companion competes only with already selected passages. Retrieval order
and manual search are unchanged. This narrow English wording check cannot
establish a chronology, authenticate a source or resolve conflicting records.

The default budget is five complete spans and 1,800 characters of compact
JSON evidence, with maxima of 20 and 32,000. Control metadata, including a
single omitted range handle, is separate. Use at least two characters for
the empty array. The default 250 ms deadline is cooperative, capped at 2 s.
A blocking filesystem call can outlast it. `coverage` is always bounded.
Statuses are `matched`, `empty`, `partial`, `disabled`, `denied`, `timeout`
and `unavailable`. Pool, stale-source and context omissions can mark a result
partial. Oversized lines are omitted intact. Follow up through `get_note_range`
with path, start/end line and `expected_version` from the citation or
continuation. A conflict requires a fresh lookup. A successful response
cannot prove the absence of other relevant notes or pending edits.

An optional `reason` distinguishes some partial responses. For
`ambiguous_title`, request a path or narrower scope. For
`attribute_unverified`, the returned passages lack a strong match for
the requested field. Inspect any topical evidence before relying on it.
Treat explicit statements of
uncertainty, corrections and contradictory claims as evidence in their
own right. Never infer a settled answer from `matched` or absence from
`empty`. The host decides whether to clarify or follow a citation.

Read-only SQLite opens allow a busy wait of at most 25 ms, limited by
the remaining retrieval budget at open. A sustained lock can still yield
`unavailable` with reason `index_busy`. For `index_unavailable`, check
the configured index, permissions and compatibility. No raw error, request
or filesystem path is included in the reason. A timeout or failure never
causes a second dispatch. These request optimizations use the same
revision 1 catalog as the initial automatic adapter.

## Obsidian compatibility

These are synthetic on-disk tests. No Obsidian application version or plugin
matrix is certified.

| Area | Supported scope and limits |
|---|---|
| Notes | UTF-8 Markdown, LF/CRLF, no final newline, fenced code, ATX and duplicate headings. Setext, live buffers, Canvas and Bases are outside scope. |
| Properties | Initial YAML mapping, empty blocks, quoted values, lists and closing `---` or `...`. Round-trip edits may change formatting. Unsupported YAML can fail. |
| Links | See §8 for wiki links, aliases, Markdown, blocks, assets and slug conventions. Automatic expansion uses simple wiki targets. No broad rewrite or plugin resolver. |
| Files | Regular files under canonical roots. Symlink aliases are refused. Config, trash and ignored templates are excluded. Use a readable template note outside ignored folders. Single-note moves require hard-link support. |
| Supplementary sources | Explicit external roots for manual tools. Hidden, excluded, oversized and unsupported files are denied. PDFs require successful text extraction for every page. No OCR. |

## Goals

Make Cortex safe to use as the shared read/write layer for agents working on a
saved Obsidian vault:

1. Bounded note reads.
2. Useful bounded heading outlines.
3. Source-backed literal search context.
4. Safe participating writes.
5. Transaction-safe incremental indexing.
6. Exact unchanged-chunk embedding reuse.
7. Source/index freshness and privacy-safe progress.
8. Link and anchor validation (dry run).

## Non-goals

- Semantic mode uses the existing Ollama provider. Lexical mode is the default.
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
(MCP) and `GET /note?path=&start=&end=&max_chars=&version=` (HTTP). The simple
`/note?path=` response includes version and line metadata.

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

Outlines, sections and literal search keep the parsed structure of up to 16
recently read notes (256,000 characters each at most) in process memory.
These structures and scoped query vectors share the [byte budget](MEMORY.md). Every
call still checks access and reads the current file. A structure is reused only
when the complete text is identical, so an edit is always parsed again.
On systems with directory-relative reads, literal and regex searches use
the same per-request directory handle and symlink checks as strict recall.
Notes above the indexing size limit remain searchable through the regular
vault resolver.

Semantic tools verify source versions before returning indexed matches.
They omit changed, deleted, foreign and revoked sources. Markdown results
include the complete source lines covering the hit. External extracted
documents may lack line handles.

Acceptance (`SearchTextContextTests`, MCP test): breadcrumb and heading line are
correct, the version equals the hash of the file bytes, frontmatter and code hits
are flagged, and `folder`/`k` behave as before.

## 4. Safe participating writes

`write_note`, `append_note`, `patch_note` and `set_property` (MCP) take an optional `expected_version`. HTTP write and append default to `absent`. Move and delete also accept a source version. Template creation defaults to refusing existing files. For a template update, pass `overwrite=True` and the target's `expected_version`. Omitting the version on an explicit overwrite retains unconditional legacy behavior.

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
   can't deadlock). After the lock is acquired,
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
- A parent directory replaced after validation can redirect pathname operations.
  Use trusted local directories. The locks cannot protect against a hostile filesystem.
- `flock` is POSIX-only. Where `fcntl` is unavailable (Windows), writers are
  serialised only within one process. `flock` on network filesystems is
  advisory and may not be honoured across hosts.

Resolve rejects absolute vault paths, traversal and symlink aliases.
Overwrite backups stay inside the configured trash. Attachments are create-only
unless a destructive caller supplies the current version. The HTTP attachment
endpoint only creates. Moves fail on a collision. A crash between creating the
new hard link and unlinking the old path can leave both names. Review
backlinks before a move and run link checks afterward.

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
2. Extract from the hashed bytes. Chunk and prepare the lexical catalog. In semantic mode prepare every vector: reuse exact cached ones (§6) and embed the
   rest. A failure preserves the committed snapshot.
3. `store.replace_file` refuses to run inside an already-open transaction
   (`TransactionError`): it never commits or absorbs a caller's pending work.
   It then opens one explicit `BEGIN IMMEDIATE` transaction (the write lock is
   taken up front), deletes rows that no longer match, inserts new ones and
   updates the `files` record when the snapshot or status changes. A full
   rebuild that finds an identical snapshot keeps its previous `indexed_at`
   and `attempt_at`. A stored row stays in place only if its key,
   heading, text and vector bytes all equal the new row's; its line numbers,
   order and mtime are updated. The committed content equals a full rewrite.
   Row ids, and so the order of equally ranked results, can differ from a new
   index after an edit. Just before COMMIT it re-stats and re-hashes the source. If
   the source changed, it rolls back and reports `changed_during_run`. Any
   exception rolls back.
4. Failed and changed attempts are recorded on the `files` row (`status`,
   short `error`, `attempt_at`) **without** touching the committed snapshot.

`build --full` no longer wipes the index first. It re-checks every file, and each
old snapshot survives until its replacement commits. Files that vanished from
disk are pruned only after a completed scan and a fresh absence check.
Incomplete discovery reports incomplete coverage and skips pruning. A build
with a failed, changed or missing input exits unsuccessfully.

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

In semantic mode each verifiable stored chunk carries `embed_key = sha256(json([key version, model identity,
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

Chunks in one file with the same key are embedded once and share the vector.
Build reports count the repeats as reused. `--no-reuse` and an unknown digest
turn this off. It only helps notes that repeat a heading and its text exactly.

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

Acceptance (`RewriteOnlyChangesTests`): repeated sections are embedded once, an
edit replaces only its own rows, a damaged stored vector is never kept, random
edits leave the same rows, vectors, keywords and catalog as a new index, and an
unchanged build does not modify the database file.

Acceptance (`ReuseTests`): only changed chunks are sent to the provider; reused
blobs are identical to fresh ones; a heading rename, a model digest change, a
chunk-setting change and `--no-reuse` each invalidate; a wrong dimension is never
reused; batch mode uses bounded requests, a short batch response fails the file
and keeps its snapshot.

## 7. Freshness and progress

`index_status(path="", limit=50)` (MCP), `python -m cortex.index status`,
`GET /index_status`. Without a path it hashes each discovered file. A targeted check reads only that path. It computes the source version and compares it with the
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
up to 64 ready paths per batch with two retries per settled burst. Startup
and directory moves/deletions trigger reconciliation. Semantic watchers
require explicit `semantic-watch` access and a successful compatible manual
build. Changed model or chunk settings require another deliberate build. Use an explicit build for
lost events, unavailable roots or exhausted retries. HTTP health covers API
access, independent of watcher or provider readiness.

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

Outgoing links and backlinks now ignore fenced and inline code. The link
graph skips ambiguous targets and backlinks require the graph capability.

Acceptance (`tests/test_links.py`): every issue kind is found with correct line
numbers, valid links of every form pass, relative links from subfolders
resolve, the vault bytes are unchanged afterwards, and limits and path safety
hold. `LinkEdgeCaseTests`: empty and malformed anchors produce findings, not
crashes; symlinked note, asset and folder targets (with and without anchors)
are `escapes_vault`; unreadable and non-UTF-8 sources are counted as skipped
with `complete: false`, and as targets they are `unreadable_target`; markdown
slug precedence resolves `#x-1` to the second "X".

## API compatibility

All 37 MCP tool names from v0.2.0 remain. See the [upgrade checklist](MIGRATION.md)
for input changes, including the changed move default. New capabilities gate effects even if a tool
is advertised. Disabled semantic searches are refused before opening or
migrating an index. HTTP starts independently, requires JSON for JSON mutations,
and bounds bodies at 8 MiB. A version conflict returns 409. The HTTP note
response includes a source version. Inherited clients should migrate to
create-only capture and versioned edits. Graph overview omits automatic
semantic computation. See [capabilities](../README.md) for opt-ins.

## Store migration and rollback

The SQLite schema keeps v2 plus catalog revision 1, with line columns,
title/property/heading FTS, precomputed links, a canonical vault path and
index mode. A first writable connection serializes migration and repairs
pre-FTS count mismatches. It retains legacy chunks and vectors while clearing
unverified signatures, versions and reuse keys. Legacy text is unavailable
to retrieval until an explicit build verifies sources. A semantic upgrade
can involve a full embedding pass. The request adapter never migrates.

Use a separate new database for upgrades and one per trusted profile. Verify
the profile, source paths, status and citations. A different canonical vault,
index mode, unknown schema/catalog or incompatible vector width fails closed
on normal opens. A lexical reader can consume a semantic catalog for the
same vault. Path binding assumes trusted local vault directories. Replacing
the vault at the same path requires a new index. Old writers and sharing
between unrelated trust boundaries are unsupported. Chunk mutations invalidate
signatures. Legacy raw rows and revoked sources can remain on disk. To purge,
build privately into a new location and retire prior copies and backups.

Before migration, stop writers and preserve the complete database with SQLite
backup or a consistent offline copy including WAL state. Keep the prior
checkout and settings. Roll back by selecting the matching preserved database,
never by running an old writer on an upgraded file.

## Security and privacy

- Path confinement applies across operations. every path goes through `resolve()` /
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


## Semantic evidence under a character budget

For manual semantic search using the vector returned by `embed_query`, the first two hits anchor the result. Among subsequent hits within 2% of the group's best similarity, prefer more distinct query terms in the body, then a shorter complete cited JSON row, then higher similarity. This gives supporting evidence a chance to fit beside the lead passages. The overlap comparison uses the first 2,048 query characters and one configured chunk of body text. It never cuts returned text. Scores remain raw similarities and can be out of order within a group. The top-k membership, raw numeric-vector order, hybrid fusion and strict recall policy are unchanged. The query vector carries its input until released. Treat it as sensitive.

Python callers can use `store.semantic_context(db, query, k=5, budget=1800)`. The budget counts Unicode characters in the compact evidence array including delimiters, paths, headings, text, versions and available ranges. Accepted bounds are 2 through 32,000 characters and 1 through 100 hits. A complete row either fits or goes on the omitted list. The outer status and continuation records are separate from this budget. Check `partial`, `chars` and `omitted` for each response. Coverage is limited to the retrieved top k. Each omitted record gives the minimum array size for that hit alone. Use `vault.read_range` with its path, lines and expected version for a text source. Requery after a conflict. Extracted sources without lines require another search with enough space or separate authorized access. A small context cannot guarantee every fact or both sides of a conflict.
