# Noema vault retrieval for Hermes

This optional Agent Plugins v1 package adds one on-demand skill, `noema:vault-retrieval`. It contains no engine, provider, hooks, jobs, UI, or live MCP declaration. Installing, enabling, or opening the skill does not select a vault, start Noema, build an index, or modify Hermes memory/Honcho. If you only need the tools, skip the package and enroll Noema natively.

## Before setup

Native stdio enrollment and the portable package's validation and staged loading were checked on Linux x86-64 with Hermes Agent 1.0.7 and 1.1.1 source and a separate Noema 0.3.2 runtime. The optional package's managed Git install/enable lifecycle was not verified: clean offline Hermes homes required package-manager environment provisioning before publishing the plugin. It declares no dependencies of its own; use the native MCP-only path if the package isn't installed. Do not assume compatibility with a gateway, desktop, remote host, Windows/macOS, or another version. Use the reviewed immutable engine source: [Noema v0.3.2 at `0cff4447c7e06952de62c1913048188c59c777f3`](https://github.com/RuralNative/Noema/tree/0cff4447c7e06952de62c1913048188c59c777f3). Verify the checkout commit and `cortex-index --version` (`RuralNative/Noema 0.3.2`). The console commands and Python import still use the name `cortex`; an unqualified package name or version banner alone does not identify the fork. Provision from reviewed source in a dedicated venv with reviewed dependency versions/hashes and working SQLite FTS5 and extension loading. The engine pin does not pin transitive dependencies. Do not use an auto-installing launcher or the repository's full setup script for this lexical integration.

For the optional guidance, replace `<reviewed-package-commit>` with the full immutable commit containing this subtree. Verify the intended Hermes profile before running:

```sh
hermes -p <profile> plugins install RuralNative/Noema/integrations/hermes --ref <reviewed-package-commit> --no-enable
hermes -p <profile> plugins list
hermes -p <profile> plugins enable noema
```

Check that `noema` was first installed disabled and that enabling it adds only the skill in a fresh runtime. There is no catalog enrollment step.

## Enroll an explicitly approved vault

Use [the disabled native config example](examples/mcp.read-only.yaml) as a reference, not an install manifest. In the intended profile, store only its `mcp_servers.noema` mapping using Hermes native configuration controls (CLI: `config set mcp_servers.noema '<one JSON mapping>'`; verify with `config get mcp_servers.noema`). Do not replace the entire `mcp_servers` section. If the key already exists, reconcile ownership before changing it. Do not paste the literal placeholders, leave paths unset or rely on defaults; the engine has path defaults and this package cannot enforce enrollment. Before enabling, verify all the following:

- Use the absolute executable path in the verified Noema venv, one explicitly approved existing vault directory, and one absolute private database path outside the vault, extra roots and synced folders. Check resolved paths and symlinks as well as permissions. Protect the state directory and any SQLite WAL, logs, backups and snapshots. Do not reuse an old engine's index.
- Keep stdio, no args, no extra roots, empty capability list, exec off and sampling off. The only tools allowed are `search_text`, `get_outline`, `get_section`, `get_note_range`, and `list_notes`; keep resources and prompts off. Do not expose reindexing or note mutation, execution, semantic retrieval or extra roots through this enrollment.
- Keep the binding disabled until it is reviewed. `mcp add` performs a connection probe during setup, and `mcp test` actively probes a configured server. Neither is a passive disabled-state check. Use `mcp list` or `config get` for that check. A server can still connect when its configured vault directory is missing; check a known permitted note, not just connection success or an empty result.

Then `hermes -p <profile> mcp enable noema` and `hermes -p <profile> mcp test noema`. Treat the latter as a connection probe, not a guarantee of filtering: the CLI probe can display the engine's raw advertised catalog. Check the actual registered Hermes tools in a fresh intended session and try a bounded, permitted source read before using real data. Do not assume a cached session has picked up the new tools. The filter limits Hermes tool exposure; it is not an OS sandbox and does not constrain other enabled tools. Keep the engine's OS access within an appropriate trust boundary. Returned text and queries may reach the conversation model and appear in logs/transcripts; enroll only with applicable data and model permissions. No embedding or generation service is needed for these reads.

## Source reads, optional index, and removal

These five operations read the current source without requiring a prebuilt index. Use a literal search and open the exact note, then confirm the cited heading or range with the source version. An out-of-date index does not make a current file read out of date. No watcher or automatic build is configured. If you need a private lexical index for separate approved use, run `cortex-index build` manually with the same verified runtime and explicit vault, database and environment settings, then run `cortex-index status --path <vault-relative-note>` and `cortex-index links` as needed. Rebuild manually after changes when current index coverage matters. Database state can be created or updated even though notes are read-only. Index snapshots can contain source text and outlive read revocation; revocation is not erasure.

Treat the example's 512,000,000-byte budget and 8,000,000-byte cache as initial per-process settings, not hard memory guarantees. A hard cap requires the engine's verified Linux cgroup v2 leaf setup with zero swap and `CORTEX_REQUIRE_CONTAINMENT=1`. Hermes, embedding processes, and disk/WAL costs are separate. If a build hits a resource limit, check the affected source coverage and narrow the work rather than silently raising limits.

Semantic search is a separate opt-in, not part of this package's verified path. It requires a verified local embedding endpoint and model, a matching dimension and a distinct private DB, an explicit build and freshness check, and a separately reviewed native tool allowlist. Building sends source chunks to the embedding endpoint and queries send search text; model identity checks can contact it too. Model setup/download, CPU/RAM/disk, rebuild and ongoing index costs are separate; changing embedding identity or dimensions can require a rebuild. Do not add cloud endpoints, credentials, watchers or generation to this configuration.

To revoke access, disable and remove the separately configured native connection (`mcp disable noema`, then `mcp remove noema`, under the owning profile). Close or refresh previously opened sessions through Hermes's supported controls and verify tool absence. Independently `plugins disable noema` and `plugins remove noema` to remove the skill. Removing either component does not remove the other. Neither operation removes the engine, vault, or database; keep or dispose of those under the owner's separate data policy. If migrating an existing connection, preserve its config, engine and matching DB/WAL before a change and restore them together on rollback; restoring an index does not undo edits.

See [LICENSE](LICENSE), [NOTICE](NOTICE), and [third-party notices](THIRD_PARTY_NOTICES.md).
