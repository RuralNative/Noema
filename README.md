# Noema

**Noema gives AI agents a way to find, read and update saved notes in an Obsidian vault.** It works directly with the files on disk. You can keep editing in Obsidian, close the app or switch agents without moving your notes.

**Derived from [Cortex by Gustav-Proxi](https://github.com/Gustav-Proxi/cortex).** Noema is an independent Apache-2.0 fork maintained at [RuralNative/Noema](https://github.com/RuralNative/Noema). The upstream author is unaffiliated with the fork and does not endorse it.

[Releases](https://github.com/RuralNative/Noema/releases) · [CI](https://github.com/RuralNative/Noema/actions/workflows/ci.yml) · [Issues](https://github.com/RuralNative/Noema/issues) · [Specification](docs/SPEC.md) · [Changelog](CHANGELOG.md)

## What ships in v0.2.0

The released Python server exposes 37 tools over the Model Context Protocol (MCP). Hermes and other MCP hosts can call them when an agent needs evidence or has a change to save.

For example, to check a revised delivery date, search for the project name with `search_text`, inspect the matching headings with `get_outline` and read the decision with `get_note_range`. Follow the note's links to check for a later update. If you save a correction, pass the version you read so a concurrent edit can be detected.

**Automatic recall is under development in [unmerged PR #10](https://github.com/RuralNative/Noema/pull/10).** That branch lets a cooperating host retrieve cited passages before dispatching a request, without a query embedding or other model call for retrieval. The release described here requires explicit tool calls. It does not install a host integration or recover unsaved conversation history.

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

## Configuration and privacy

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

The inherited desktop app, updater, plugin and login installer are outside the supported source setup. This fork does not distribute a desktop build. The updater targets upstream releases. The inherited `install.sh` can install software, pull a model and register a background service.

## Project principles

- **Obsidian is the foundation.** Support saved vault files and document tested conventions. The parser recognizes ATX headings, fenced code and frontmatter. Setext headings are unsupported. Compatibility with every plugin and Obsidian version is unverified.
- **Agents share saved knowledge.** Let different hosts use the same source notes across sessions. Obsidian remains the editor.
- **Keep features selectable.** Document dependencies and preserve privacy, access and write safeguards. The finer capability controls in PR #10 are unreleased.
- **Retrieve context automatically without extra model calls.** This is the goal of the request adapter in PR #10. A host must invoke it.
- **Measure usefulness alongside speed.** Check what was found, omitted or stale, whether citations match the source and whether writes are correct. Search can miss relevant material, especially when wording changes.

## Verification and upgrades

From the activated environment, run `python -m unittest discover -s tests -v`. The v0.2.0 suite uses temporary notes and a fake provider on ephemeral loopback ports. Its CI runs on Python 3.10, 3.12 and 3.13 for pull requests and pushes to `main`. See [Contributing](CONTRIBUTING.md).

Before upgrading, stop writers, back up the vault and take a consistent SQLite backup. An older index can require a full embedding pass. Check the [migration and rollback guide](docs/SPEC.md#store-migration-and-rollback) before opening it with another version.

## Origin and license

[Apache License 2.0](LICENSE). Copyright © 2026 Vaishak G Kumar (Gustav-Proxi). Noema derives from [upstream Cortex at 6f43e67](https://github.com/Gustav-Proxi/cortex/tree/6f43e67391a027740c782178d739a63f55805c34). The RuralNative contributors modified this README and the fork in 2026 under the same license. See [NOTICE](NOTICE) and the [modification history](CHANGELOG.md).

See [third-party notices](THIRD_PARTY_NOTICES.md), [license texts](licenses/) and [provenance limits](licenses/README.md) for dependencies and inherited assets.
