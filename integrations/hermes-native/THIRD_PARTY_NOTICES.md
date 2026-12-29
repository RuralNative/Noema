# Third-party notices

Cortex (RuralNative/cortex) is licensed under Apache-2.0 (see `LICENSE` and
`NOTICE`). This file lists the third-party material **inside this repository**
and the Python packages it installs. Full license texts for the vendored
assets are in [`licenses/`](licenses/). How each item was identified, and the
limits of that evidence, are in [`licenses/README.md`](licenses/README.md).

Audit: December 2026, fork release 0.2.0. Every file under `webapp/vendor/`
and `desktop/` was inspected. Python dependency licenses were read from the
installed wheels used by the test suite.

## 1. Vendored web assets (redistributed with the source)

These come unchanged from upstream Cortex (`Gustav-Proxi/cortex` @
`6f43e67`). This fork added only the license texts.

| File | Identified as | License(s) | Notice text |
|---|---|---|---|
| `webapp/vendor/3d-force-graph.min.js` | 3d-force-graph **1.80.0** (header). Embeds 30 packages, including three.js **r183**, per the release's source map | MIT (3d-force-graph, three.js and most embedded packages); ISC (d3 packages, internmap); ISC + Apache-2.0 (d3-scale-chromatic / ColorBrewer); BSD-3-Clause (ngraph.graph, ngraph.events, ngraph.random); lodash-es license (MIT + CC0 for docs samples) | `licenses/webapp-vendor-js.txt` |
| `webapp/vendor/force-graph.min.js` | force-graph **1.51.4** (header). Embeds 28 packages per the release's source map | MIT; ISC (d3 packages, internmap); ISC + Apache-2.0 (d3-scale-chromatic); BSD-3-Clause (d3-ease, incl. Robert Penner); lodash-es license | `licenses/webapp-vendor-js.txt` |
| `webapp/vendor/d3-force.min.js` | d3-force **3.0.0** (header; dependencies external) | ISC | `licenses/webapp-vendor-js.txt` |
| `webapp/vendor/cm6.js` | CodeMirror 6 + Lezer bundle from `webapp/vendor/_cm6/` (versions unknown: no lockfile) | MIT | `licenses/webapp-vendor-js.txt` |
| `webapp/vendor/_cm6/entry.js`, `package.json` | Upstream Cortex build recipe | Apache-2.0 (upstream Cortex) | `LICENSE` |
| `webapp/vendor/fonts/schibsted-{400,500,600,700}.woff2` | Schibsted Grotesk (family named in `fonts.css`) | SIL OFL 1.1 — © 2023 The Schibsted-Grotesk Project Authors | `licenses/fonts/SchibstedGrotesk-OFL.txt` |
| `webapp/vendor/fonts/spline-mono-{400,500}.woff2` | Spline Sans Mono (family named in `fonts.css`) | SIL OFL 1.1 — © 2022 The Spline Sans Mono Project Authors | `licenses/fonts/SplineSansMono-OFL.txt` |
| `webapp/vendor/fonts.css` | Upstream Cortex `@font-face` rules | Apache-2.0 (upstream Cortex) | `LICENSE` |

Only `3d-force-graph.min.js` and the fonts are loaded by the current web UI
(`webapp/index.html`). `force-graph.min.js`, `d3-force.min.js` and `cm6.js` are
shipped but not referenced; they are kept as inherited, with notices.

Upstream projects: 3d-force-graph https://github.com/vasturiano/3d-force-graph ·
force-graph https://github.com/vasturiano/force-graph · three.js
https://github.com/mrdoob/three.js · d3 https://github.com/d3 · CodeMirror
https://github.com/codemirror · Lezer https://github.com/lezer-parser ·
Schibsted Grotesk https://github.com/schibsted/schibsted-grotesk · Spline Sans
Mono https://github.com/SorkinType/SplineSansMono

### Remaining limits (not resolved)

Details are in `licenses/README.md`:

- Versions of most embedded packages aren't pinned by any lockfile or source
  map. License texts come from release tags for 3d-force-graph, force-graph,
  d3-force and three.js, and from default branches for everything else.
- The vendored bundles weren't hashed against the npm release files.
- The package set in `cm6.js` is inferred from markers, not from a manifest.
- The font binaries' internal copyright fields weren't read (woff2 is
  compressed).
- The two OFL copies differ from upstream by one stripped trailing space;
  byte-exact `curl` commands are given in `licenses/README.md`.

## 2. Desktop app (`desktop/`) — inherited, unsupported source

The Swift sources import only Apple system frameworks (Foundation, SwiftUI,
AppKit, Cocoa, WebKit, CoreServices, UniformTypeIdentifiers); no third-party
code is vendored. The provenance of `Cortex.icns` isn't documented upstream
and wasn't audited here.

This fork **does not build, test, sign or release the desktop app**; it's kept
as inherited upstream source. Be aware that `desktop/Updater.swift` checks
**`Gustav-Proxi/cortex`** GitHub releases (`static let repo =
"Gustav-Proxi/cortex"`), so an app built from this source would offer
*upstream's* release binaries, not this fork's. The app's "open repository"
menu also points at upstream, and its setup flow can run Ollama's official
install script.

## 3. Python dependencies (installed by pip, not redistributed here)

Read from the `*.dist-info` license files of the wheels used by the test suite:

| Package (tested version) | License | Copyright line(s) in the shipped license file |
|---|---|---|
| mcp 1.30.0 | MIT | Copyright (c) 2024 Anthropic, PBC |
| watchdog 7.1.1 | Apache-2.0 (`LICENSE`, `COPYING`, `AUTHORS`) | Copyright 2018-2026 Mickaël Schoentgen & contributors; 2014-2018 Thomas Amland & contributors; 2012-2014 Google, Inc.; 2011-2012 Yesudeep Mangalapilly |
| PyYAML 6.0.4 | MIT | Copyright (c) 2017-2021 Ingy döt Net; Copyright (c) 2006-2016 Kirill Simonov |
| ruamel.yaml 0.19.1 | MIT | Copyright (c) 2014-2026 Anthon van der Neut, Ruamel bvba |
| pypdf 7.3.1 | BSD-3-Clause | Copyright (c) 2006-2008, Mathieu Fenniak (plus listed contributors) |
| sqlite-vec 0.1.9 | Metadata declares "MIT License, Apache License, Version 2.0" | **The wheel ships no license file**; metadata only. Upstream: https://github.com/asg017/sqlite-vec |

Transitive dependencies of `mcp` (pydantic, anyio, httpx, starlette, uvicorn,
…) carry their licenses in their own wheels and weren't individually audited.

## 4. External services and models (not distributed)

Cortex talks to a user-installed Ollama over local HTTP and, by default, the
`nomic-embed-text` model the user pulls. Neither is distributed with this
repository.
