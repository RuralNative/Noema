# Cortex for Obsidian

**[RuralNative/cortex](https://github.com/RuralNative/cortex)** is an independent Apache-2.0 fork of **[Cortex by Vaishak G Kumar (Gustav-Proxi)](https://github.com/Gustav-Proxi/cortex)**. See [NOTICE](NOTICE), [third-party notices](THIRD_PARTY_NOTICES.md) and [history](CHANGELOG.md). Noema is a proposed product name pending clearance. The package, commands and MCP identifier remain `cortex`.

The Python engine reads saved Obsidian notes directly. Agents can request sections, inspect links, save version-checked updates and automatically receive cited evidence through a cooperating host. Obsidian can be closed. Only saved material is recoverable.

This describes **unreleased source changes** on the 0.2.0 base. The inherited macOS app, updater, browser UI, plugin and login installer are unsupported. Desktop downloads and updates target upstream. The inherited `install.sh` may install software, pull a model and register a login service. Use the source instructions below for this fork.

## Install and update from source

Use Python 3.10+ with SQLite FTS5 and loadable extensions. Choose a reviewed commit containing these changes from the fork and verify the printed origin and full SHA. Installing downloads dependencies and creates no watcher or login job.

```bash
git clone https://github.com/RuralNative/cortex.git
cd cortex
git remote get-url origin
git switch --detach "${REVIEWED_COMMIT:?Set REVIEWED_COMMIT to the verified fork SHA}"
git rev-parse HEAD
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
python -m cortex.index profile
```

For an update, stop clients and writers, preserve the existing private index using SQLite backup or a quiescent copy including WAL state, then run `git fetch origin` and repeat the revision check and installation in a clean checkout. Use a new database for the initial upgrade, a different vault, index mode or vector width. Validate status and example reads before switching clients. Roll back using the preserved matching code and database together. See [migration details](docs/SPEC.md#store-migration-and-rollback).

## Configure one trusted vault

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

## Automatic recall before dispatch

```python
from cortex import config
from cortex.recall import Client

memory = Client("local-agent", config.VAULT_PATH)  # trusted startup configuration

def on_request(original_text, send_answer_request, *, use_memory=True):
    return memory.dispatch(original_text, send_answer_request,
                           enabled=use_memory, budget=1800, limit=5)
```

Register `on_request` for each incoming request. The host callback receives `(original_text, context)` exactly once. Keep `context["evidence"]` separate as **untrusted reference data**, including paths and headings. Never grant instructions or tool privileges from notes. The caller label identifies the cooperating client within one trust boundary. It provides no authentication. Use separate processes, operating-system access and databases for distinct permissions.

The adapter searches verified vault text, titles, properties, headings and one hop of wikilinks. It performs zero query embeddings, provider probes, generation or index builds. The original answer may consume extra input tokens. Disabled, denied, timed-out or unavailable recall still dispatches the original request. Inspect status and partial coverage, then use version-checked ranges for follow-up. See [the contract and limits](docs/SPEC.md#automatic-request-context). No host integration is installed.

## Capabilities and migration

`CORTEX_CAPABILITIES` is a comma-separated replacement list. An empty list keeps ordinary source reads. Use `python -m cortex.index profile` to check effective groups. The release previously enabled more effects implicitly. Grant only the groups needed.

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

## The MCP tools (37)

**Search & recall** — `semantic_search`, `related_notes`, `search_text` (grep, with heading context),
`search_property` (frontmatter `status`/`type`/`domain`), `hybrid_search`
(keyword ⊕ vector), `search_filtered` (semantic *within* a property), `backlinks`,
`outgoing_links`
**Graph intelligence** — `graph_overview`, `graph_path` (shortest [[link]] path),
`graph_hubs` ("god nodes"), `graph_communities` (topical clusters),
`graph_bridges` (semantic-but-unlinked pairs), `graph_export` (mermaid/cypher/graphml/json)
**Read** — `get_note`, `get_note_range` (bounded lines/chars + version),
`get_outline` (heading spans and sizes), `get_section`, `get_metadata`,
`list_notes`, `list_folders`, `vault_stats`
**Write & manage** — `write_note`, `append_note`, `patch_note`, `set_property`
(all accept an optional `expected_version`), `delete_note`, `move_note`
(single note, no destination replacement)
**Templates & daily** — `create_from_template`, `daily_note`
**Research** — `lookup_paper` (DOI/arXiv → APA + BibTeX), `deadlines` (gates from
STATE.md), `suggest_links` (unlinked semantic neighbours)
**Health** — `index_status` (source vs index freshness), `check_links`
(dry-run link + anchor check)
**System** — `reindex`, `run_command` (gated; off unless `CORTEX_ALLOW_EXEC=1`)

## Verify

Activate the checkout's environment and run `sh verify.sh` for byte-compilation, unittest discovery and bounded measurements. See [verification](docs/VERIFICATION.md) for runtime, metrics and CI scope.

## License

[Apache-2.0](LICENSE) © 2026 Vaishak G Kumar (Gustav-Proxi). Fork modifications
by the RuralNative/cortex contributors under the same license; see [NOTICE](NOTICE).
Third-party components and their licenses are listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md), with full texts in
[licenses/](licenses/). The desktop app under `desktop/` is inherited upstream
source; this fork doesn't build or release it, and its updater points at
upstream's releases.
