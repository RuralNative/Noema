#!/usr/bin/env bash
# Produce the native Hermes runtime subdirectory; preserve vendored bytes.
set -euo pipefail
cd -- "$(git rev-parse --show-toplevel)"
out=integrations/hermes-native
mkdir -p -- "$out"
# Only executing runtime files, their shipped offline assets and notices.
# The repository retains tests, legacy clients, old bundles and build inputs.
cp -p -- __init__.py hermes_setup.py hermes_recall.py plugin.yaml LICENSE NOTICE THIRD_PARTY_NOTICES.md "$out/"
mkdir -p -- "$out/cortex" "$out/webapp/vendor/fonts" "$out/licenses/fonts"
cp -p -- cortex/*.py "$out/cortex/"
cp -p -- webapp/{index.html,cortex.css,cortex-app.js,graph-engine.js} "$out/webapp/"
cp -p -- webapp/vendor/{3d-force-graph.min.js,fonts.css} "$out/webapp/vendor/"
cp -p -- webapp/vendor/fonts/*.woff2 "$out/webapp/vendor/fonts/"
cp -p -- licenses/webapp-vendor-js.txt "$out/licenses/"
cp -p -- licenses/fonts/*.txt "$out/licenses/fonts/"
