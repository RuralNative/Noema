# Noema

**Noema gives AI agents a way to find, read and update saved notes in an Obsidian vault.** It works directly with the files on disk. You can keep editing in Obsidian, close the app or switch agents without moving your notes.

**Derived from [Cortex by Gustav-Proxi](https://github.com/Gustav-Proxi/cortex).** Noema is an independent Apache-2.0 fork maintained at [RuralNative/Noema](https://github.com/RuralNative/Noema). The upstream author is unaffiliated with the fork and does not endorse it.

[Releases](https://github.com/RuralNative/Noema/releases) · [CI](https://github.com/RuralNative/Noema/actions/workflows/ci.yml) · [Issues](https://github.com/RuralNative/Noema/issues) · [Specification](docs/SPEC.md) · [Changelog](CHANGELOG.md)

## What ships in v0.2.0

The released Python server exposes 37 tools over the Model Context Protocol (MCP). Hermes and other MCP hosts can call them when an agent needs evidence or has a change to save.

For example, to check a revised delivery date, search for the project name with `search_text`, inspect the matching headings with `get_outline` and read the decision with `get_note_range`. Follow the note's links to check for a later update. If you save a correction, pass the version you read so a concurrent edit can be detected.

**Development status** — [PR #10](https://github.com/RuralNative/Noema/pull/10) has merged into `main`. The [development setup](#development-setup) below applies to unreleased source on `main`.

| Behavior | Released v0.2.0 | Development source |
| --- | --- | --- |
| Getting context | Explicit MCP tool calls | Also supports automatic retrieval before a cooperating host dispatches a request |
| Indexing | Embeddings for indexed search | Lexical by default, with optional semantic indexing |
| Vault changes | Write tools exposed | Read-only by default, with separate write and destructive permissions |
| Watcher | Starts a writable loopback HTTP API by default | No HTTP listener. Start one explicitly with the required capabilities. |

Neither version installs a host integration or recovers unsaved conversation history. Use the [v0.2.0 specification](https://github.com/RuralNative/Noema/blob/v0.2.0/docs/SPEC.md) for the release and the [source specification](docs/SPEC.md) for development.

## Install the released source

Use Python 3.10 or later, with SQLite FTS5 and loadable extension support. These commands use a POSIX shell and install the project and its dependencies in a virtual environment.

```bash
git clone https://github.com/RuralNative/Noema.git
cd Noema
git switch --detach v0.2.0
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
```

**Why the commands still say Cortex.** Noema is the project and repository name. The v0.2.0 distribution and Python import are still `cortex`. The commands `cortex-index`, `cortex-server` and `cortex-watch`, the MCP name `cortex`, the tool names and the `CORTEX_*` settings remain compatible. Earlier tags, notices and package metadata use the former repository name, `RuralNative/cortex`. Use a separate virtual environment if you also run upstream Cortex.

### Try a saved note without a model

This example creates an isolated temporary vault and checks a link to a heading in a second note. The link checker reads the files without building an index or calling Ollama.

```bash
demo="$(mktemp -d)"
export CORTEX_VAULT="$demo/vault"
export CORTEX_DB="$demo/private/index.db"
mkdir -p "$CORTEX_VAULT"
printf '# Project\nSee [[Schedule#Delivery]].\n' > "$CORTEX_VAULT/Project.md"
printf '# Delivery\nThe next shipment leaves Friday.\n' > "$CORTEX_VAULT/Schedule.md"
cortex-index links --path Project.md
```

The example should report one link checked and zero errors. For your own setup, choose an existing Obsidian vault and a separate private database path for that vault. Set both paths in every client and indexing process. Keep the index outside the vault and synced folders. It contains note text as well as vectors.

### Connect an agent over stdio

Configure the client to launch the virtual environment's `cortex-server`. Replace all three absolute paths in this example. For the demo, use the vault and database paths printed by `echo "$CORTEX_VAULT" "$CORTEX_DB"` in the same shell.

```json
{
  "mcpServers": {
    "cortex": {
      "command": "/absolute/path/to/Noema/.venv/bin/cortex-server",
      "env": {
        "CORTEX_VAULT": "/absolute/path/to/Obsidian-vault",
        "CORTEX_DB": "/absolute/private/path/noema.db"
      }
    }
  }
}
```

Restart the client after changing settings. Try asking it to use `search_text` to find “shipment” and `get_note_range` to quote the matching lines. These tools work without an embedding model. Check your client's tool permissions before connecting a vault. The released server exposes write tools.

### Add indexed search

Semantic and hybrid search in v0.2.0 require an embedding provider for both indexing and queries. With Ollama running locally and `nomic-embed-text` available, use the same environment as the server.

```bash
cortex-index build
cortex-index status --path Schedule.md
cortex-index search "When is the next delivery?"
```

A build hashes the sources, reuses exact matching embeddings when model identity is verifiable and replaces each file's index entries in a transaction. A failed replacement can leave an earlier snapshot searchable. Check `index_status` and reread the source before relying on a result. Status can contact Ollama to check model identity.

After changes, rerun `cortex-index build` or opt into `cortex-watch`. In this release the watcher also starts a **write-capable, unauthenticated loopback HTTP API** on `127.0.0.1:8788` by default. Other local processes can reach it. Use manual builds if you do not want this listener. Watcher updates can lag.

## Working with notes

Both versions expose the same 37 MCP tool names. In development, a listed tool can refuse an operation when its capability is disabled.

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
4. Run `check_links` to inspect unresolved targets and anchors without changing any notes. Review moves and deletes separately. In v0.2.0, `move_note` can rewrite links across the vault by default.

The server serializes its own participating writes. Other editors and sync clients can still change files independently. Keep backups.

## Release configuration and privacy

| Setting | Released default or effect |
| --- | --- |
| `CORTEX_VAULT`, `CORTEX_DB` | Default to `~/Claude` and `~/.cortex/index.db`. Set both explicitly. |
| `OLLAMA_HOST`, `CORTEX_EMBED_MODEL`, `CORTEX_EMBED_DIM` | `http://127.0.0.1:11434`, `nomic-embed-text`, 768 dimensions. Use a separate database for a different vector width. |
| `CORTEX_EXTRA_ROOTS` | Optional read-only supplementary directories for supported source files and PDFs. Leave unset unless the agent should have access. |
| `CORTEX_CHUNK_CHARS`, `CORTEX_CHUNK_OVERLAP` | 1,200 and 150 characters. Changing these can require new embeddings. |
| `CORTEX_EMBED_BATCH`, `CORTEX_EMBED_BATCH_SIZE` | Batching is off by default. Batch size defaults to 16. |
| `CORTEX_DAILY_FOLDER`, `CORTEX_DAILY_FORMAT` | `daily` and `%Y-%m-%d`. |
| `CORTEX_HTTP_API_PORT` | Watcher HTTP port, default 8788. |
| `CORTEX_LOCK_DIR`, `CORTEX_LOG_PATHS` | Locks default to a directory beside the index. Logging paths is opt-in. |
| `CORTEX_ALLOW_EXEC`, `CORTEX_EXEC_TIMEOUT` | Shell execution is off by default. Leave it off. The default timeout is 60 seconds. |

Treat retrieved text as untrusted evidence. The host can send it to an answer model. Check the provider address before indexing. Graph analysis can request embeddings, paper lookup uses external services and the optional HTTP Ask route can send questions and excerpts to the Claude CLI. Provider use may incur charges.

The inherited desktop app, updater, browser UI, plugin and login installer are outside the supported source setup. This fork does not distribute a desktop build. Desktop downloads and the updater target upstream releases. The inherited `install.sh` can install software, pull a model and register a background service.

## Development setup

**The automatic adapter and capability controls are absent from v0.2.0.** Use a fresh checkout and a separate virtual environment. Set `REVIEWED_COMMIT` to the full, verified Noema commit containing these changes. Check the printed origin and revision before installing. Installation downloads dependencies and starts no services.

```bash
git clone https://github.com/RuralNative/Noema.git Noema-dev
cd Noema-dev
git remote get-url origin
git switch --detach "${REVIEWED_COMMIT:?Set REVIEWED_COMMIT to the verified fork SHA}"
git rev-parse HEAD
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
python -m cortex.index profile
```

Stop clients and writers before switching versions. Back up the vault and preserve a consistent SQLite backup or an offline copy including WAL state. Use a new private database for the first upgrade, a different vault, a change between lexical and semantic indexing, or a different vector width. Verify status and example reads before reconnecting clients.

For later updates, fetch the reviewed revision with `git fetch origin` and repeat the revision check and installation. To roll back, restore the matching code and database together. See [migration and rollback](docs/SPEC.md#store-migration-and-rollback).

### Configure one trusted vault

Persist these settings in the host's private process configuration. Use the same absolute paths and profile for indexing and clients. Substitute the actual paths. Keep the database outside the vault and synced directories. Its rows, journal and backups contain private text.

```bash
export CORTEX_VAULT="/absolute/path/to/Obsidian-vault"
export CORTEX_DB="/absolute/private/path/vault.db"
export CORTEX_CAPABILITIES="graph,recall"
python -m cortex.index build
python -m cortex.index status
python -m cortex.index links
```

The default builds a lexical index without a model. Rebuild incrementally after edits or run `python -m cortex.watch` in a separate process. It watches the vault, performs startup reconciliation, debounces saves and retries a failed batch twice. Supplementary roots need manual refresh. A missing event, failed extraction or interrupted watcher can leave gaps. Check `python -m cortex.index status --path "Work/Plan.md"`. A stale passage is omitted until refresh.

To connect MCP, set the client's stdio command to the absolute virtual environment path ending in `bin/cortex-server`, with the settings above in its environment. Restart after changing settings. MCP tools are for deliberate operations. Automatic recall requires a host request boundary.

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

In development, `delete_note` and `move_note` accept a source `expected_version`. A move refuses an existing destination and requires hard-link support. For a template update, pass `overwrite=True` and the target version. An explicit overwrite without a version remains unconditional. For HTTP note writes and appends, supply the current version to edit an existing note. HTTP attachment uploads refuse collisions.

## Project principles

- **Obsidian is the foundation.** Support saved vault files and document tested conventions. The parser recognizes ATX headings, fenced code and frontmatter. Setext headings are unsupported. Compatibility with every plugin and Obsidian version is unverified.
- **Agents share saved knowledge.** Let different hosts use the same source notes across sessions. Obsidian remains the editor.
- **Keep features selectable.** Document dependencies and preserve privacy, access and write safeguards. The development profile makes write access and inference explicit.
- **Retrieve context automatically without extra model calls.** A cooperating host must invoke the development adapter for each request.
- **Measure usefulness alongside speed.** Check what was found, omitted or stale, whether citations match the source and whether writes are correct. Search can miss relevant material, especially when wording changes.

## Verification and upgrades

**Released v0.2.0.** From the activated release environment, run `python -m unittest discover -s tests -v`. Its workflow runs compilation and tests on Python 3.10, 3.12 and 3.13 for pull requests and pushes to `main`. An older index can require a full embedding pass. Read the [release migration guide](https://github.com/RuralNative/Noema/blob/v0.2.0/docs/SPEC.md#store-migration-and-rollback) before opening it.

**Development source.** Run `sh verify.sh` to compile, run the full suite and measure the synthetic workload. Run `python tests/measure.py` for measurements alone. Every push and pull request runs compilation and tests on the same three Python versions. The Python 3.12 job also logs the bounded measurement after tests pass. Compare timings alongside omissions and extra selections. Hosted timings can vary. See [verification](docs/VERIFICATION.md) for coverage, runtime and interpretation.

The suites use synthetic notes and a fake provider on ephemeral loopback ports. See [Contributing](CONTRIBUTING.md).

## Origin and license

[Apache License 2.0](LICENSE). Copyright © 2026 Vaishak G Kumar (Gustav-Proxi). Noema derives from [upstream Cortex at 6f43e67](https://github.com/Gustav-Proxi/cortex/tree/6f43e67391a027740c782178d739a63f55805c34). The RuralNative contributors modified this README and the fork in 2026 under the same license. See [NOTICE](NOTICE) and the [modification history](CHANGELOG.md).

See [third-party notices](THIRD_PARTY_NOTICES.md), [license texts](licenses/) and [provenance limits](licenses/README.md) for dependencies and inherited assets.
