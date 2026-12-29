# Noema for Hermes

This is the native runtime package. Install only a reviewed immutable commit of `https://github.com/RuralNative/Noema.git#integrations/hermes-native`. Keep Hermes’s installer checks enabled. Installation does not select a vault or start a service.

After enabling the plugin, run `hermes noema setup --vault /absolute/path/to/vault`. Setup proposes a private index outside the vault, then uses Hermes’s native side-environment manager for Noema’s MCP 1.x dependencies. Indexing and retrieval can retain private source text or pass excerpts to the conversation model; approve the scope before proceeding. Read-only lexical retrieval is the default. Embeddings, local HTTP, authoring, destructive changes, external calls, and session-bound automatic recall each have separate gates. Shell remains standalone-only.

The bundled loopback Web UI includes the current editor, graph, fonts and offline assets. The Obsidian client and inherited macOS desktop, installer and launchd sources remain separately available in the Noema repository; they are not automatically installed or proof of runtime support. The package does not fetch JavaScript from a CDN.

See the [Noema Hermes operator guide](https://github.com/RuralNative/Noema/blob/main/docs/HERMES.md) for the full capability inventory, operation, permission boundaries and rollback. Until the guide reaches main, use the guide at the same reviewed commit as this package. This subdirectory is generated from canonical sources by `bash integrations/refresh-hermes-package.sh`.
