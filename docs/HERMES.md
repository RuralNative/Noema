# Native Hermes integration — development preview

The native package is `integrations/hermes-native`, generated from the canonical engine, the live offline Web UI, and their notices. The whole development repository is not an installable distribution. The old `integrations/hermes` package is the separate, historical guide and does not carry the engine. Use only an independently reviewed commit. Do not install this preview over a working deployment.

## Set up a test vault

1. Install with `hermes plugins install 'https://github.com/RuralNative/Noema.git#integrations/hermes-native' --ref REVIEWED_COMMIT --no-enable`. Preserve the native scanner and confirm the package is admitted, then enable `noema` through `hermes plugins enable noema --no-allow-tool-override`. Installation does not select any sources or start a watcher. The setup command provisions Noema’s dependencies through Hermes’s native side-environment manager, separately from Hermes’s MCP 2 runtime; Noema uses FastMCP 1.x.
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
- Extra engine surfaces: explicit/manual indexing and foreground watching; local JSON/web and streamable HTTP MCP with `http` (unauthenticated, loopback only); `http-write` plus `write` for HTTP mutation; generation via the engine’s Claude Code path requires `generation`, `network`, `http` and `semantic`, can disclose excerpts and incur provider usage. Do not expose the API outside the trusted machine.

## Optional automatic recall

Connecting MCP does not turn on recall. With the `recall` engine capability, `hermes noema recall-on PLATFORM VERIFIED_SENDER EXACT_HERMES_SESSION --yes` authorizes one explicitly selected messaging session where source excerpts are approved for the requester, other participants, the conversation model and applicable transcript storage. Verify all three identifiers before opting in. Never opt a shared room into private vault recall. Omitted or mismatched identity, subagents, surfaces without those fields, unavailable indexes and worker timeouts do not add context. `recall-off` or `disconnect` clears the saved opt-in.

The native `pre_llm_call` hook uses the same read-only `Client.dispatch` selection and passage budgeting in a bounded local worker, not a similarity search or a second model call. The worker receives the current request, not conversation history, and its output is labelled untrusted evidence. Hermes continues with the original request regardless of recall outcome. The hook does not run arbitrary shell commands. Platform-specific identity and delivery still need acceptance on the intended surface; do not enable this on a private production vault solely because the isolated test works.

## Refresh, recovery and upgrades

`hermes noema status` reports saved setup. `refresh` reconciles the current index; `repair` also re-establishes the side environment and owned MCP entry. Re-run the same setup after a failed initial build; the new route is not activated by an incomplete build. `--alias cortex` preserves historical tool names on an empty binding, but setup refuses to overwrite an unrelated `cortex` or `noema` connection or adopt an unowned index. Treat an existing connection as a separately verified migration, with source scopes, tool grants, and watchers reconciled per profile. Never start a second watcher for the same vault/index.

`hermes noema disconnect` disables its MCP entry while retaining vault and index. Stop separately running foreground watch/API commands, then use native `hermes plugins disable noema` or `hermes plugins remove noema`. Refresh any existing session whose MCP state is cached. The private index is retained and is not a notes backup. Native plugin updates require a newly reviewed pin; verify on a separate index before changing a working binding, and preserve the old code and its matching index. Rolling back code does not undo note writes or reverse an index migration. See [engine migration](MIGRATION.md).

For a shared deployment, the owner initializes and refreshes the private state directory. A reader can attach to it with `--shared-index --state-dir PATH` and explicit matching vault, indexing mode and approved source roots; supply `--tool NAME` for each exact existing grant. Reader engines open the SQLite index in query-only mode and cannot rebuild it or start a watcher. Do not point readers at private sources they are not permitted to retrieve; account-level isolation is separate. Match the provider identity and verify freshness on a staged index before switching an existing deployment; schema compatibility does not prove provenance, freshness or safe coexistence of different writer versions.

An existing installation needs a controlled cutover. Save its exact native MCP entries and service definitions privately. Check the deployed engine, SQLite layout, index roots and embedding digest/dimension/chunk signature. A semantic shared-reader setup also checks the current provider against the stored watcher signature before admitting the route. Respect the old connection's timeout (`--connect-timeout`) and, for a writer, use the same existing private note-write lock directory (`--lock-dir`) if a previous writer used a non-default path. Do not use these locks as a substitute for retiring previous index writers. Keep one distinct rollback copy of the old index and matching engine; do not repoint a writer at an unowned live index with `setup`. Freeze old MCP reindex activity, drain old watch/API workers before introducing their replacements, keep only one approved index owner, and read back each fresh session separately before retiring the rollback route. Leave recall off unless separately opted in for a specific authorized session.

Pinned installs deliberately do not follow upstream `update`. Choose a reviewed replacement pin through the native installer (with its normal approvals), verify the new executable and bindings, and test rollback to the old reviewed pin before production. Native branch-tracking updates can be exercised against a private disposable source and index; they are not a substitute for reviewing release/catalog pins or verifying real data compatibility.

## Companion components

- Repository `webapp/` is bundled with the plugin source and served by `hermes noema web`. The ordinary Python wheel is engine-only. The Web UI is not a separate desktop package.
- [Obsidian client](../obsidian-plugin/README.md) is inherited desktop source (manifest, JavaScript and CSS). It is not automatically installed into a vault. It uses the optional loopback JSON API; do not turn it on merely to use native MCP. A real Obsidian acceptance check is required before calling it supported.
- `desktop/`, `install.sh` and `launchd/` are retained inherited reference source, not supported installation paths. The desktop updater no longer contacts or installs upstream Cortex. No macOS app build, signing, notarization, or installation has been verified. No Windows acceptance is claimed.

## Native scanner review

The inherited CodeMirror bundle triggers `inline_shell_exec` at `webapp/vendor/cm6.js:15` in a quoted serialized Lezer parser table. It is not loaded by the current Web UI, which has its own editor. The build recipe, bundle and notices remain in the repository, alongside tests and historical clients; the native runtime package excludes these non-runtime inputs. The running graph bundle and fonts ship unchanged and offline. Keep the native guard enabled; validation and admission are separate checks.
