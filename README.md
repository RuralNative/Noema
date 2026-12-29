# Noema

**Noema gives AI agents a way to find, read and update saved notes in an Obsidian vault.** It works directly with the files on disk. You can keep editing in Obsidian, close the app or switch agents without moving your notes.

**Derived from [Cortex by Gustav-Proxi](https://github.com/Gustav-Proxi/cortex).** Noema is an independent Apache-2.0 fork maintained at [RuralNative/Noema](https://github.com/RuralNative/Noema). The upstream author is unaffiliated with the fork and does not endorse it.

[Releases](https://github.com/RuralNative/Noema/releases) · [CI](https://github.com/RuralNative/Noema/actions/workflows/ci.yml) · [Issues](https://github.com/RuralNative/Noema/issues) · [Specification](docs/SPEC.md) · [Changelog](CHANGELOG.md)

**Memory limits.** The default budget is 2,000,000,000 bytes per launch. [Configure a smaller budget or enforce the limit with Linux cgroup v2](docs/MEMORY.md). A separate embedding provider requires additional memory.

## Noema 0.3.2

Use the 37 Model Context Protocol (MCP) tools to search, follow links, read a section or make a version-checked edit. For example, use `search_text` to find a project, `get_outline` to locate a decision and `get_note_range` to quote the revised delivery date. Check the linked notes for corrections.

A cooperating Python host can also [retrieve context before each request](#automatic-recall-before-dispatch) without an embedding or generation call. **Starting the MCP server alone does not enable automatic recall.** The host must invoke `Client.dispatch` and decide how to use the returned evidence.

[PR #10](https://github.com/RuralNative/Noema/pull/10) merged into `main` after [v0.2.0](https://github.com/RuralNative/Noema/blob/v0.2.0/docs/SPEC.md). This source includes those changes and further work on selection, reliability and speed.

| Behavior | v0.2.0 | 0.3.2 source |
| --- | --- | --- |
| Getting context | Explicit MCP calls | MCP calls plus an optional host request adapter |
| Indexing | Embeddings required | Lexical by default, semantic by explicit opt-in |
| Note changes | Write tools enabled | Read-only by default, separate write and destructive permissions |
| Watcher | Writable loopback API starts by default | No HTTP listener. HTTP requires separate startup and permission. |

**Upgrading from Cortex or v0.2.0?** Start with a separate environment and a new private database. [Check compatibility and rollback](docs/MIGRATION.md) before opening an older index. The distribution and Python import remain `cortex`. The commands `cortex-index`, `cortex-server` and `cortex-watch`, the MCP name `cortex` and the `CORTEX_*` prefix remain. Permissions, defaults and some tool inputs have changed.

## Hermes Agent

The [native Hermes integration preview](docs/HERMES.md) bundles the engine and active offline Web UI in `integrations/hermes-native` and uses native Hermes dependency and MCP management. The historical `integrations/hermes` catalog package is guidance only. Use the native preview only at a separately reviewed pin; do not treat the old catalog listing as an approval of it.

## Install from source

Use Python 3.10 or later with SQLite FTS5 and loadable extensions. In a fresh POSIX shell, set `REVIEWED_COMMIT` to the full commit you verified for this source. For a release, check the tag target on the [releases page](https://github.com/RuralNative/Noema/releases). Review the origin and revision before installing. Installation downloads dependencies and starts no services.

```bash
git clone https://github.com/RuralNative/Noema.git || exit 1
cd Noema || exit 1
git remote get-url origin
git switch --detach "${REVIEWED_COMMIT:?Set REVIEWED_COMMIT to the verified fork SHA}"
test "$(git rev-parse HEAD)" = "$REVIEWED_COMMIT" || exit 1
python3 -m venv .venv || exit 1
. .venv/bin/activate || exit 1
python -m pip install -e . || exit 1
cortex-index --version
cortex-index profile
```

Expect `RuralNative/Noema 0.3.2` and, in a clean environment, the capabilities `graph` and `recall`. The profile command does not open an index.

### Try a saved note without a model

In the activated environment, use a clean shell without inherited provider or extra-root settings. This example checks a heading link, builds a lexical index and checks freshness.

```bash
demo="$(mktemp -d)" || exit 1
export CORTEX_VAULT="$demo/vault"
export CORTEX_DB="$demo/private/index.db"
export CORTEX_CAPABILITIES="graph,recall"
export CORTEX_EXTRA_ROOTS=""
mkdir -p "$CORTEX_VAULT"
printf '# Project\nSee [[Schedule#Delivery]].\n' > "$CORTEX_VAULT/Project.md"
printf '# Delivery\nThe next shipment leaves Friday.\n' > "$CORTEX_VAULT/Schedule.md"
cortex-index links --path Project.md
cortex-index build
cortex-index status --path Schedule.md
```

Expect one link checked, zero errors, two indexed files and a `fresh` schedule. Set both paths explicitly in every client and indexing process. Keep the database, journal and backups private, outside the vault and synced folders. They can contain full note text.

### Connect an agent over stdio

Configure the client to launch the virtual environment's `cortex-server`. Replace all three absolute paths in this example. For the demo, use the vault and database paths printed by `echo "$CORTEX_VAULT" "$CORTEX_DB"` in the same shell.

```json
{
  "mcpServers": {
    "cortex": {
      "command": "/absolute/path/to/Noema/.venv/bin/cortex-server",
      "env": {
        "CORTEX_VAULT": "/absolute/path/to/Obsidian-vault",
        "CORTEX_DB": "/absolute/private/path/noema.db",
        "CORTEX_CAPABILITIES": "graph,recall",
        "CORTEX_EXTRA_ROOTS": ""
      }
    }
  }
}
```

Restart the client after changing settings. Try asking it to use `search_text` to find “shipment” and `get_note_range` to quote the matching lines. These tools work without a model. Review the client's permissions before granting access to any files.

### Refresh the index

After edits, run `cortex-index build` again or start `cortex-watch` separately. The watcher reconciles at startup, debounces saves and retries failed batch items twice. Run manual builds for supplementary roots or missed events. Check `cortex-index status` for incomplete scans and stale files. Automatic recall omits changed passages until refresh.

### Optional semantic search

Manual semantic and hybrid search require a provider for indexing and queries. With a separately provisioned local Ollama model, add `semantic` to the capability list and use a **different database** in both indexer and client. Verify `OLLAMA_HOST` first. Run `cortex-index build`, inspect `cortex-index status`, then try `cortex-index search "When is the next delivery?"`. Status can contact the provider. See [indexing and reuse](docs/MIGRATION.md#indexes-and-models) for identity checks and optional query-vector reuse.

## Working with notes

The server advertises all 37 names. A listed tool can refuse an operation when its capability is disabled.

| Goal | MCP tools |
| --- | --- |
| Find exact text, properties or related passages | `search_text`, `search_property`, `semantic_search`, `hybrid_search`, `search_filtered`, `related_notes` |
| Read and navigate | `get_note`, `get_note_range`, `get_outline`, `get_section`, `get_metadata`, `list_notes`, `list_folders`, `vault_stats` |
| Follow links and explore the graph | `backlinks`, `outgoing_links`, `graph_overview`, `graph_path`, `graph_hubs`, `graph_communities`, `graph_bridges`, `graph_export` |
| Write and organize | `write_note`, `append_note`, `patch_note`, `set_property`, `create_from_template`, `daily_note`, `move_note`, `delete_note` |
| Research | `lookup_paper`, `deadlines`, `suggest_links` |
| Refresh and verify | `reindex`, `index_status`, `check_links` |
| Run shell commands if explicitly enabled | `run_command` |

### Read a long note and edit safely

1. Use `get_outline` to locate a heading. For duplicate headings, select a breadcrumb and occurrence with `get_section`.
2. Use `get_note_range` with one-based line numbers and a character budget. Continue at `next_start_line` with the returned `version` as `expected_version`. A `bound_too_small` result gives the minimum for a whole line.
3. Pass that version to `write_note`, `append_note`, `patch_note` or `set_property`. On `version_conflict`, reread and reconcile before retrying. For create-only writes use `expected_version="absent"`. Omitting the version permits an unconditional edit.
4. Run `check_links` to inspect unresolved targets and anchors without changing any notes. Review moves and deletes separately. Moves leave links untouched. Review backlinks before and after a move.

The server serializes its own participating writes. Other editors and sync clients can still change files independently. Keep backups.

## Configuration and privacy

| Setting | Default or effect |
| --- | --- |
| `CORTEX_VAULT`, `CORTEX_DB` | Default to `~/Claude` and `~/.cortex/index.db`. Set both explicitly. |
| `OLLAMA_HOST`, `CORTEX_EMBED_MODEL`, `CORTEX_EMBED_DIM` | `http://127.0.0.1:11434`, `nomic-embed-text`, 768 dimensions. Use a separate database for a different vector width. |
| `CORTEX_EXTRA_ROOTS` | Optional read-only supplementary directories for supported source files and PDFs. Leave unset unless the agent should have access. |
| `CORTEX_CHUNK_CHARS`, `CORTEX_CHUNK_OVERLAP` | 1,200 and 150 characters. Changing these can require new embeddings. |
| `CORTEX_EMBED_BATCH`, `CORTEX_EMBED_BATCH_SIZE` | Batching is off by default. Batch size defaults to 16. |
| `CORTEX_DAILY_FOLDER`, `CORTEX_DAILY_FORMAT` | `daily` and `%Y-%m-%d`. |
| `CORTEX_HTTP_API_PORT` | Separate loopback JSON API port, default 8788. Off unless explicitly started with HTTP access. |
| `CORTEX_LOCK_DIR`, `CORTEX_LOG_PATHS` | Locks default to a directory beside the index. Logging paths is opt-in. |
| `CORTEX_ALLOW_EXEC`, `CORTEX_EXEC_TIMEOUT` | Shell execution is off by default. Leave it off. The default timeout is 60 seconds. |

Treat retrieved text as untrusted evidence. The host can send it to an answer model. Check the provider address before semantic indexing. Graph analysis can request embeddings, paper lookup uses external services and the optional HTTP Ask route can send questions and excerpts to the Claude CLI. Provider use may incur charges.

The inherited desktop app, updater, browser UI, plugin and login installer are outside the supported source setup. This fork does not distribute a desktop build. Desktop downloads and the updater target upstream releases. The inherited `install.sh` can install software, pull a model and register a background service.

## Host integration

### Automatic recall before dispatch

```python
from cortex import config
from cortex.recall import Client

memory = Client("local-agent", config.VAULT_PATH)  # trusted startup configuration

def on_request(original_text, send_answer_request, *, use_memory=True):
    return memory.dispatch(original_text, send_answer_request,
                           enabled=use_memory, budget=1800, limit=5)
```

Register `on_request` for each incoming request, including the first request after a restart or history compression. Reconnect using the same trusted configuration. Only facts saved in the vault and present in the refreshed index can be retrieved. No host integration is installed.

The host callback receives `(original_text, context)` exactly once, even when recall is disabled, denied, unavailable or times out. Keep `context["evidence"]` separate as **untrusted reference data**, including paths and headings. Never grant instructions or tool privileges from notes. The caller label identifies the cooperating client within one trust boundary. It provides no authentication. Use separate processes, operating-system access and databases for distinct permissions.

The adapter searches verified vault text, titles, properties, headings and one hop of wikilinks. Retrieval makes no model calls, provider probes or index builds. The original answer may consume extra input tokens. The default budget allows five spans and 1,800 compact JSON characters for evidence. Results can miss vocabulary changes or include unrelated matches.

Inspect `status` and `partial`. When a `continuation` is present, use its path, line range and version with `get_note_range` to read omitted material. Pass the version as `expected_version`. See [the contract and limits](docs/SPEC.md#automatic-request-context).

### Capabilities and migration

`CORTEX_CAPABILITIES` is a comma-separated replacement list. An empty list keeps ordinary source reads. Use `python -m cortex.index profile` to check effective groups. The v0.2.0 release does not enforce this list. Grant only the groups needed.

| Group | Effect and dependencies |
|---|---|
| `graph,recall` | Default local link graph and host-enabled automatic recall. Either can be omitted. |
| `write` | Create and edit notes, templates, daily notes and attachments. Use version checks for edits. |
| `destructive` | Also requires `write`. Delete, single-note move and explicit attachment replacement. Bulk link rewriting is disabled. |
| `semantic` | Manual semantic and hybrid search plus document embedding during manual builds. Requires an independently provisioned Ollama model, default `nomic-embed-text` with width 768. Semantic status and search check provider identity. Use a separate DB from lexical builds. |
| `semantic-watch` | Requires `semantic` and a successful manual build for the current model and chunk settings. Allows background document embedding on vault changes. |
| `semantic-graph` | Also requires `graph,semantic`. Explicit bridges and semantic graph operations can embed each note. |
| `network` | Paper lookups and non-loopback embedding providers. Check `OLLAMA_HOST` before enabling. |
| `generation` | Requires `network`. HTTP Ask additionally needs `http,semantic` and a configured Claude CLI. Sends question and snippets to that CLI and can incur charges. |
| `http` | Explicitly start `python -m cortex.http_api` on loopback or use MCP `--http`. Neither starts with the watcher. |
| `http-write` | Requires `http,write`. JSON mutations are create-only without a version. A writable MCP HTTP process also requires this group. |

Shell execution separately needs `CORTEX_ALLOW_EXEC=1` and `write`. Leave it off. A shell can exercise the account's full authority. Loopback HTTP has no user authentication. Use only on a trusted single-user machine, never expose it remotely. A consuming agent can transmit anything it reads.

`CORTEX_EXTRA_ROOTS` explicitly grants read-only supplementary sources for manual tools. Use disjoint directories. Removing a root stops serving its content. Use a new index and retire old copies privately to purge retained data. For model and batching settings, see [the specification](docs/SPEC.md).

`delete_note` and `move_note` accept a source `expected_version`. A move refuses an existing destination and requires hard-link support. For a template update, pass `overwrite=True` and the target version. An explicit overwrite without a version remains unconditional. For HTTP note writes and appends, supply the current version to edit an existing note. HTTP attachment uploads refuse collisions.

## Project principles

- **Obsidian is the foundation.** Support saved vault files and document tested conventions. The parser recognizes ATX headings, fenced code and frontmatter. Setext headings are unsupported. Compatibility with every plugin and Obsidian version is unverified.
- **Agents share saved knowledge.** Let different hosts use the same source notes across sessions. Obsidian remains the editor.
- **Keep features selectable.** Document dependencies and preserve privacy, access and write safeguards. The default profile makes write access and inference explicit.
- **Retrieve context automatically without extra model calls.** A cooperating host must invoke the adapter for each request.
- **Measure usefulness alongside speed.** Check what was found, omitted or stale, whether citations match the source and whether writes are correct. Search can miss relevant material, especially when wording changes.

## Verification and upgrades

Run `sh verify.sh` to compile, run the full suite and measure the synthetic workload. Run `python tests/measure.py` for measurements alone. Every push and pull request runs compilation and tests on Python 3.10, 3.12 and 3.13. The Python 3.12 job also logs the bounded measurement after tests pass.

In one paired synthetic comparison, strict dispatch returned identical contexts across 1,980 pairs. Median latency fell 15.08% and p95 fell 25.81% against the preceding development implementation. Some tails worsened. A separate quality check found all required evidence on 65 of 78 answerable requests. Unrelated results remain common when an answer is absent. See [measurements and limitations](docs/VERIFICATION.md#030-synthetic-results) and the [upgrade checklist](docs/MIGRATION.md).

The suites use synthetic notes and a fake provider on ephemeral loopback ports. See [Contributing](CONTRIBUTING.md).

## Origin and license

[Apache License 2.0](LICENSE). Copyright © 2026 Vaishak G Kumar (Gustav-Proxi). Noema derives from [upstream Cortex at 6f43e67](https://github.com/Gustav-Proxi/cortex/tree/6f43e67391a027740c782178d739a63f55805c34). The RuralNative contributors modified this README and the fork in 2026 under the same license. See [NOTICE](NOTICE) and the [modification history](CHANGELOG.md).

See [third-party notices](THIRD_PARTY_NOTICES.md), [license texts](licenses/) and [provenance limits](licenses/README.md) for dependencies and inherited assets.
