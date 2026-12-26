# Moving from Cortex to Noema 0.3.2

Start in a separate Python environment with a disposable vault and a new,
private index. No note conversion is required for ordinary Markdown. Keep
the original checkout, environment, notes and index together for rollback.
The supported product is the Python source. A source release installs no
host adapter, desktop client, watcher or service.

## Identify the package

Use [the Noema checkout](../README.md#install-from-source) and verify the
full commit against the intended release. A package name alone cannot
identify the fork. The v0.2.0 tag even reports `0.1.0` in
`cortex.__version__` despite its `0.2.0` distribution metadata.

- Distribution, Python import and MCP server name remain `cortex`.
  Keep upstream and fork in different environments to avoid collisions.
- `cortex-index`, `cortex-server` and `cortex-watch` invoke
  `cortex.index:main`, `cortex.server:main` and `cortex.watch:main`.
  Module equivalents are `python -m cortex.index`,
  `python -m cortex.server` and `python -m cortex.watch`. Run `cortex-index --version` and
  `cortex-index profile` before opening a database. Expect
  `RuralNative/Noema` and `0.3.2`.
- Use Python 3.10+ with SQLite FTS5 and loadable extensions, including
  for lexical builds. [Package metadata](../pyproject.toml) requires
  `sqlite-vec>=0.1.6`, `mcp>=1.2.0,<2`, `watchdog>=4.0.0`,
  `pyyaml>=6.0`, `ruamel.yaml>=0.18` and `pypdf>=4.0`. The build
  backend is Hatchling. The server uses FastMCP from MCP 1.x.
- Noema derives from [Cortex](https://github.com/Gustav-Proxi/cortex)
  under [Apache-2.0](../LICENSE). Preserve [NOTICE](../NOTICE) and
  [third-party notices](../THIRD_PARTY_NOTICES.md) when redistributing.

## Compare clients and permissions

Discovery advertises 37 tools. The following comparisons used FastMCP
from MCP 1.30.0 against the three source trees. Existing required inputs
were unchanged. Refresh cached schemas and check returned content,
errors and permissions before relying on an older client.

| Starting point | Input changes |
| --- | --- |
| [Upstream 6f43e67](https://github.com/Gustav-Proxi/cortex/tree/6f43e67391a027740c782178d739a63f55805c34) | All 33 names remain. Added `get_note_range`, `get_outline`, `index_status` and `check_links`. Optional `occurrence` selects a duplicate heading in `get_section` and `patch_note`. Optional `expected_version` on `write_note`, `append_note`, `patch_note` and `set_property` protects edits. The next row also applies. |
| [Fork v0.2.0](https://github.com/RuralNative/Noema/tree/v0.2.0) | 34 of 37 input schemas unchanged. `delete_note`, `move_note` and `create_from_template` gain optional `expected_version`. The `move_note` parameter `update_links` now defaults to false. Explicit true is refused. |

Old read calls such as `get_note(path)`, `search_text(query)` and
`get_section(path, heading)` still work on ordinary notes. Search results
can include additional fields, source lines and versions. Tool discovery
does not grant permission. Handle refusals and inspect any returned error
or conflict before assuming an operation succeeded.

Set environment variables **before importing** the package. Use absolute
`CORTEX_VAULT` and `CORTEX_DB` paths in every participating process.
Keep the database outside the vault, supplementary roots and sync folders.
`CORTEX_CAPABILITIES` replaces the whole list. The default `graph,recall`
allows local graph analysis and host-driven retrieval. An empty string
retains ordinary reads. Neither allows note writes. Index operations can
still write database files. See [all capability dependencies](../README.md#capabilities-and-migration).

The vault scan covers Markdown and skips symlinks and configured ignores,
including root `.obsidian`, `.trash`, the configured trash directory,
`.git`, `.smart-env`, `.claude` and template patterns. See
[the exact globs](../cortex/config.py). Check access to ordinary files
separately from indexing. A directory inside the vault is not private
simply because its contents were never indexed. Only grant trusted,
disjoint `CORTEX_EXTRA_ROOTS` for manual read-only access. Supported
extensions, hidden directories and size limits also affect coverage.
Automatic retrieval only uses vault sources and skips files larger than
`CORTEX_MAX_INDEX_FILE_BYTES` (default 2 MiB).

## Indexes and models

1. Before an upgrade, stop participating writers and watchers. Preserve
   the source notes separately. Back up SQLite with its backup facility
   or take a consistent offline copy including any WAL state. Even status
   or statistics can open a database for writing and initialize its schema.
2. Prefer a new `CORTEX_DB`. Run `cortex-index build`, then
   `cortex-index status` and `cortex-index links`. Check the build exit,
   coverage, per-file states, errors and warnings. A failed file can leave
   an older snapshot on disk. A completed scan alone cannot prove freshness.
3. Reuse an existing catalog only for the same trusted vault and compatible
   settings. Normal store opens check the canonical path, schema 2, catalog
   revision 1, lexical or semantic mode and vector width. Unknown revisions
   are refused. Use a separate database after moving or replacing the
   vault, changing mode or changing width. Strict read-only dispatch can
   read the lexical content of a semantic catalog for the same vault.
4. On a disposable copy, a first writable open can upgrade the upstream
   pre-catalog layout or v0.2.0 schema 2. It retains old rows and vectors
   but clears reuse keys and unverified snapshot identity. **Rebuild
   explicitly** before retrieval. Strict dispatch never migrates a database.
   Removing a source grant can leave text on disk. To purge, rebuild into
   a new location and retire old copies and backups privately.

Lexical builds need no provider. Manual semantic and hybrid search require
`semantic`. Verify the selected Ollama host, model, digest, width and
endpoint before use. Non-loopback providers also require `network`.
Builds may send note text and searches may send queries. Status can check
model identity. The defaults are listed in the [configuration table](../README.md#configuration-and-privacy).

A compatible semantic build can reuse exact document inputs with a verified
matching identity, prefix and chunk settings. Changed signatures cause
reindexing. An unknown digest prevents reuse and manual vector ranking.
When switching between single and batch endpoints, run
`cortex-index build --full`. Add `--no-reuse` for fresh embeddings.
Budget for a full pass when upgrading. The optional Python
`with cortex.embed.query_cache():` scope holds up to 64 query vectors
for one trusted batch. Each hit still checks live identity and search
rechecks source permissions and versions. The scope is off by default.

## Validate on synthetic notes

Use [the two-note example](../README.md#try-a-saved-note-without-a-model)
in a clean environment. From the same shell, run this check against that
temporary vault only.

```python
from cortex import config
from cortex.recall import Client

client = Client("example", config.VAULT_PATH)

def receive(request, context):
    return context

context = client.dispatch("shipment", receive)
assert context["untrusted"]
assert any(row["path"] == "Schedule.md" and "Friday" in row["text"]
           for row in context["evidence"])
assert client.dispatch("shipment", receive, enabled=False)["status"] == "disabled"
```

A host must call `Client.dispatch` for each original request, including
after a restart or history compression. Swapping MCP servers alone does
not invoke it. Keep evidence separate from instructions. Check status,
partial results, reasons and any continuation. Verify the cited version
and lines with `get_note_range`. A match can be unrelated and an empty
result cannot prove absence. Test a changed note before and after
reindexing. Old text must disappear and the rebuilt version must match.

## Writes, watching and rollback

- Start read-only. On disposable notes, test `write` separately with
  `expected_version="absent"` for creation and the last read version for
  edits. A stale version must return `version_conflict` without changing
  bytes. Reread and reconcile. Omitting a version on ordinary MCP edits
  can overwrite concurrent changes. Template updates also need
  `overwrite=True`. Set `daily_note(create=False)` for a lookup only.
- Deletes and moves also require `destructive`. Use the source version.
  A move requires hard links, refuses an existing target and leaves
  backlinks untouched. Check both paths after interruption. A full
  overwrite or delete keeps a trash copy. Trash is no substitute for
  independent backups.
- Participating writers need the same private `CORTEX_LOCK_DIR`, normally
  `locks` beside the database. POSIX advisory locks cannot serialize an
  editor or sync tool that ignores them. Without `fcntl`, locks cover
  only one process. New notes normally use mode `0644`. Restrict access
  to the parent directory. Replacement tries to preserve file mode.
  Prefer trusted local filesystems. The strict reader
  falls back to the vault resolver where directory-relative no-follow
  opens are unavailable.
- `cortex-watch` watches the vault and reconciles on startup. It can lag
  or miss events. Check status and rebuild after failures. Semantic
  watching requires `semantic-watch`, `semantic` and a successful
  compatible manual build. Refresh supplementary roots manually.
- Prefer stdio. The watcher starts no HTTP server. MCP `--http` uses
  loopback port 8787. The separate JSON API defaults to loopback port
  8788. Both require `http` and have no user authentication. HTTP writes
  also need `write,http-write`. JSON note writes and appends without a
  version are create-only. A conflict returns 409. Keep shell execution off.
- If any check fails, stop the new processes and select the preserved
  environment, settings and matching old index together. Never run older
  writers against the upgraded database. Reconcile any changed notes
  separately before resuming. Restoring an index cannot undo note edits.
