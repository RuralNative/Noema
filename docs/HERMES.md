# Native Hermes integration — development preview

The repository root is the native Hermes plugin. The old `integrations/hermes` package is the separate, historical guide and does not carry the engine. Use only an independently reviewed immutable root commit; the existing catalog entry may still point to the old guide. Do not install this preview over a working deployment.

## Set up a test vault

1. Install the reviewed root with `hermes plugins install https://github.com/RuralNative/Noema.git --ref REVIEWED_COMMIT --no-enable`. Review the native package/dependency prompt, then enable `noema` through `hermes plugins enable noema --no-allow-tool-override`. Installation does not select any sources or start a watcher.
2. Run `hermes noema setup --vault /absolute/path/to/test-vault`. Review the displayed roots, capabilities and index location before proceeding. The index is outside the vault, in a private `noema-data` directory under the current Hermes profile unless you pass `--state-dir`. SQLite may retain full source text; do not put its files in a synced/public folder. Search results can go to the model servicing the chat. Default setup requires no model or external connection.
3. Run `hermes mcp test noema` and verify the actual registered tool set and a bounded read in a fresh Hermes session. A probe may list server tools regardless of Hermes’ model-facing allowlist.

For hybrid and semantic search, run setup with `--capability graph --capability recall --capability semantic` using an already running local Ollama with `nomic-embed-text` (768 dimensions). Use `--pull-local-model` only to approve a download into the existing Ollama store. Noema does not provision or start the Ollama daemon. Additional `--capability` arguments replace the default set, not append to it. `--extra-root` is repeatable and adds explicit read-only index inputs; do not include credentials or unrelated source folders.

## Capability inventory

Noema’s underlying FastMCP engine registers 37 tools. Hermes selects a narrower set at connection setup; engine permissions remain a separate boundary.

- Basic/read: `search_text`, `search_property`, `get_note`, `get_note_range`, `get_outline`, `get_section`, `get_metadata`, `list_notes`, `list_folders`, `vault_stats`, `deadlines`, `index_status`, `check_links`, `reindex` (rebuilds derived state, not notes).
- `graph`: `backlinks`, `outgoing_links`, `graph_overview`, `graph_path`, `graph_hubs`, `graph_communities`, `graph_bridges`, `graph_export`. `semantic-graph` adds semantic graph behavior and requires both `graph` and `semantic`.
- `semantic`: `semantic_search`, `related_notes`, `search_filtered`, `hybrid_search`, `suggest_links`. Semantic watch additionally requires `semantic-watch`.
- `write`: `write_note`, `append_note`, `patch_note`, `set_property`, `create_from_template`, `daily_note`. Use expected versions where supported; don’t overwrite notes unconditionally.
- `destructive` plus `write`: `move_note`, `delete_note`. Do not enable these for read-only profiles.
- `network`: `lookup_paper` sends selected identifiers to external services.
- Standalone-only `run_command`: remains available in the standalone engine with explicit `CORTEX_ALLOW_EXEC`, but the Hermes route forces it off and does not select it. Use Hermes’s normal terminal/approval route for shell actions; Noema must not become a way around those protections.
- Extra engine surfaces: explicit/manual indexing and foreground watching; local JSON/web and streamable HTTP MCP with `http` (unauthenticated, loopback only); `http-write` plus `write` for HTTP mutation; generation via the engine’s Claude Code path requires `generation`, `network`, `http` and `semantic`, can disclose excerpts and incur provider usage. Do not expose the API outside the trusted machine. `recall` grants the Python host-adapter capability; the current Hermes preview does not automatically inject context. A host must invoke the actual `Client.dispatch` boundary; merely connecting MCP does not do so.

## Refresh, recovery and upgrades

`hermes noema status` reports saved setup. `refresh` reconciles the current index; `repair` also re-establishes the owned MCP entry. Re-run the same setup after a failed initial build; the new route is not activated by an incomplete build. Setup refuses unrelated entries named `noema`, and does not take over old `cortex` connections. Treat the latter as a separately verified migration, with source scopes, tool grants, and watchers reconciled per profile. Never start a second watcher for the same vault/index.

`hermes noema disconnect` disables its MCP entry while retaining vault and index. Stop separately running foreground watch/API commands, then use native `hermes plugins disable noema` or `hermes plugins remove noema`. Refresh any existing session whose MCP state is cached. The private index is retained and is not a notes backup. Native plugin updates require a newly reviewed pin; verify on a separate index before changing a working binding, and preserve the old code and its matching index. Rolling back code does not undo note writes or reverse an index migration. See [engine migration](MIGRATION.md).

## Companion components

- Repository `webapp/` is bundled with the plugin source and served by `hermes noema web`. The ordinary Python wheel is engine-only. The Web UI is not a separate desktop package.
- [Obsidian client](../obsidian-plugin/README.md) is inherited desktop source (manifest, JavaScript and CSS). It is not automatically installed into a vault. It uses the optional loopback JSON API; do not turn it on merely to use native MCP. A real Obsidian acceptance check is required before calling it supported.
- `desktop/`, `install.sh` and `launchd/` are retained inherited reference source, not supported installation paths. The desktop updater no longer contacts or installs upstream Cortex. No macOS app build, signing, notarization, or installation has been verified. No Windows acceptance is claimed.
