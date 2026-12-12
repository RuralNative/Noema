# licenses/

License texts for third-party material **vendored in this repository**
(`webapp/vendor/`). The assets themselves are unchanged from upstream Cortex
(`Gustav-Proxi/cortex` @ `6f43e67`); this folder only adds the notices they
lacked. Summary table: [`../THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md).

| File | Covers |
|---|---|
| `webapp-vendor-js.txt` | Every package identified inside `3d-force-graph.min.js`, `force-graph.min.js`, `d3-force.min.js` and `cm6.js` |
| `fonts/SchibstedGrotesk-OFL.txt` | `webapp/vendor/fonts/schibsted-{400,500,600,700}.woff2` |
| `fonts/SplineSansMono-OFL.txt` | `webapp/vendor/fonts/spline-mono-{400,500}.woff2` |

## How the bundle contents were established (audit, December 2026)

**`3d-force-graph.min.js`**
- The header `// Version 1.80.0 3d-force-graph - https://github.com/vasturiano/3d-force-graph`
  identifies the release. Its `rollup.config.js` at tag `v1.80.0` builds the
  UMD file with node-resolve + commonjs and **no externals**, so every runtime
  dependency is inlined. terser keeps only `/Version/` comments, which is why
  the bundle carries no notices.
- Bundled packages are the `sources` list of the source map
  `dist/3d-force-graph.js.map` published with the npm package 3d-force-graph
  1.80.0. The list was read in full: the last entry, `../src/3d-force-graph.js`,
  is followed by `],"sourcesContent"`. It names these 30 packages:
  @babel/runtime, @tweenjs/tween.js, accessor-fn, d3-array, d3-binarytree,
  d3-dispatch, d3-force-3d, d3-octree, d3-quadtree, d3-scale,
  d3-scale-chromatic, d3-selection, d3-timer, data-bind-mapper, float-tooltip,
  internmap, kapsule, lodash-es, ngraph.events, ngraph.forcelayout,
  ngraph.graph, ngraph.merge, ngraph.random, polished, preact, style-inject,
  three, three-forcegraph, three-render-objects, tinycolor2.
- The embedded three.js revision is **183** (`s="183"` in the bundle, assigned
  to `REVISION` and `window.__THREE__`).

**`force-graph.min.js`**
- The header identifies force-graph 1.51.4. The `sources` list of the npm
  package's `dist/force-graph.js.map` was read in full in the same way (last
  entry `../src/force-graph.js`). It names these 28 packages: @tweenjs/tween.js,
  accessor-fn, bezier-js, canvas-color-tracker, d3-array, d3-binarytree,
  d3-color, d3-dispatch, d3-drag, d3-ease, d3-force-3d, d3-interpolate,
  d3-octree, d3-quadtree, d3-scale, d3-scale-chromatic, d3-selection, d3-timer,
  d3-transition, d3-zoom, float-tooltip, index-array-by, internmap, kapsule,
  lodash-es, preact, style-inject, tinycolor2.

**`d3-force.min.js`**
- The header names d3-force v3.0.0, copyright 2010-2021 Mike Bostock. Its UMD
  wrapper `require`s d3-quadtree, d3-dispatch and d3-timer as **externals**, so
  only d3-force itself is in the file.

**`cm6.js`**
- Built by upstream's `webapp/vendor/_cm6` recipe (esbuild,
  `--legal-comments=none`). There is **no lockfile and no source map**. The
  package set was established from `entry.js` imports, the declared
  dependencies, and markers found in the bundle:
  - `cm-tooltip-autocomplete` → @codemirror/autocomplete;
  - `"html"`, `"css"`, `"javascript"`, `"typescript"`, `"jsx"` dialect →
    @codemirror/lang-html, lang-css, lang-javascript and @lezer/html, css,
    javascript;
  - CodeMirror's own runtime dependencies → @lezer/common, highlight, lr,
    markdown, style-mod, w3c-keyname, crelt, @marijn/find-cluster-break.
- `@codemirror/lint` markers (`cm-lint`, `cm-diagnostic`) are absent, so it is
  treated as tree-shaken out.

**Fonts**
- Family names come from `webapp/vendor/fonts.css` ("Schibsted Grotesk",
  "Spline Sans Mono"). Each notice is the canonical family `OFL.txt` from the
  Google Fonts repository: `google/fonts` @ `main`, `ofl/schibstedgrotesk/OFL.txt`
  and `ofl/splinesansmono/OFL.txt`.

## Where each license text came from

Each text was fetched from the package's official GitHub repository via
raw.githubusercontent.com; the repo and ref are printed next to every
package in `webapp-vendor-js.txt`. Exact release tags were used for
3d-force-graph (`v1.80.0`), force-graph (`v1.51.4`), d3-force (`v3.0.0`) and
three.js (`r183`). All other packages came from their default branch.

## Known limits (not resolved; stated rather than guessed)

1. **Versions of most embedded packages are not pinned.** The source maps
   name packages, not versions, and the upstream projects commit no
   lockfile. The license *types* above were taken from current upstream
   files. Copyright year ranges in the bundled releases may differ from the
   default-branch files reproduced here (e.g. `2010-2026` vs an earlier end
   year).
2. **Byte identity with the npm releases was not verified.** The vendored
   bundles match the released versions by header, and their package lists
   come from those releases' source maps. Hashing the npm tarball contents
   wasn't possible in this audit environment.
3. **`cm6.js` package set is inferred**, not read from a manifest. A
   CodeMirror dependency that leaves no recognisable marker could be missing
   from the list; all CodeMirror/Lezer packages examined are MIT by the same
   author.
4. **Font binaries were not inspected internally.** woff2 is
   Brotli-compressed and no decoder was available, so the embedded name-table
   copyright fields were not compared with the notices above.
5. **@babel/runtime** text is the Babel monorepo root `LICENSE`; a
   package-level file at `packages/babel-runtime/LICENSE` was not found.
6. **Whitespace in the font notices:** upstream has one trailing space at the
   end of the line `fonts, including any derivative works, can be bundled,
   embedded, `, which the editing tools used here strip. Each copy here is
   exactly one byte shorter than upstream (4405 vs 4406 and 4402 vs 4403
   bytes), which is consistent with that single space; a full byte comparison
   was not possible. For byte-exact copies, fetch them directly:
   `curl -fsSL https://raw.githubusercontent.com/google/fonts/main/ofl/schibstedgrotesk/OFL.txt -o licenses/fonts/SchibstedGrotesk-OFL.txt`
   and the same for `splinesansmono` → `SplineSansMono-OFL.txt`.
