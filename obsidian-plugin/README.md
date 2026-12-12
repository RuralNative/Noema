# Cortex — Obsidian plugin

Inherited desktop-only client. Follow [the fork setup](../README.md) for the
Python engine. Saved Obsidian notes are authoritative. The watcher does not
serve HTTP. Start the separate loopback API only on a trusted machine.
Search and connections require `http,semantic`. Capture also requires
`write,http-write` and refuses an existing path. Automatic connections default
off for new setups. Check existing settings before opening a vault because
automatic connections send note contents to the configured engine.

## Features

- **Semantic search pane** — embeddings query lookup across the whole vault.
- **Auto-connections** — embedding-nearest notes for the note you're viewing,
  refreshing as you navigate (the in-house equivalent of Smart Connections).
  Toggle in settings.
- **Look up selection** — semantic search on highlighted editor text.
- **Capture** — create a note straight into the vault via the engine (`＋` in the
  pane, or the "Capture a note" command).

Commands: *Open search*, *Connections for current note*, *Look up selection
(semantic)*, *Capture a note*. Ribbon: the brain-circuit icon.
