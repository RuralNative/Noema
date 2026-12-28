# Modified 2026 by the RuralNative/cortex contributors (see NOTICE, CHANGELOG.md):
# new read/outline/status/link tools, versioned writes, quiet reindex.
# Original: Gustav-Proxi/cortex, Apache License 2.0.
"""Cortex MCP server (FastMCP, stdio) — the single in-house brain.

One local process that gives any MCP client (Claude Code / desktop) the whole
vault: semantic + literal search, the wiki-link graph, full file management,
frontmatter, templates, daily notes, and a gated shell escape hatch. It reads
and writes the vault's markdown directly — no Obsidian plugin, no REST bridge,
no bearer token. The optional watcher updates the index after saves. Check freshness separately.

Not here (needs the running app): opening a note in the UI, firing Obsidian
commands, the unsaved editor buffer.

Run:
  python -m cortex.server          # stdio (Claude desktop / Code)
  python -m cortex.server --http   # streamable-http on 127.0.0.1:8787
"""
from __future__ import annotations

import argparse
import json
import re
from contextlib import contextmanager
from functools import wraps

from mcp.server.fastmcp import FastMCP

from . import config, embed, graphintel, index, links, memory, papers, research, store, vault

mcp = FastMCP("cortex")


def _tool(fn):
    @wraps(fn)
    def invoke(*args, **kwargs):
        try:
            with memory.operation():
                return fn(*args, **kwargs)
        except memory.ResourceLimit as exc:
            return _json(exc.to_dict())
    return mcp.tool()(invoke)


# --- formatting helpers ------------------------------------------------------

def _fmt_hits(hits) -> str:
    if not hits:
        return "No matches in the vault index. Run the reindex tool if it's empty."
    out = []
    for h in hits:
        loc = h.path + (f"  ›  {h.heading}" if h.heading else "")
        span = f" lines {h.start_line}-{h.end_line}" if h.start_line else " extracted text"
        out.append(f"### [{h.score:.3f}] {loc} {h.version}{span}\n{h.text}")
    return "\n\n".join(out)


def _json(obj) -> str:
    return json.dumps(obj, indent=2, default=str, ensure_ascii=False)


def _coerce(value: str):
    """Light typing for frontmatter values passed as strings."""
    v = value.strip()
    low = v.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "none", "~"):
        return None
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if ", " in v:
        return [p.strip() for p in v.split(",") if p.strip()]
    return v


def _safe(fn, *a, **kw) -> str:
    """Run a vault op, turning VaultError into a clean client-facing message."""
    try:
        return _json(fn(*a, **kw))
    except (vault.VersionConflict, vault.BoundTooSmall) as e:
        return _json(e.to_dict())
    except (vault.VaultError, PermissionError) as e:
        return f"Error: {e}"


@contextmanager
def _db():
    db = store.connect()
    try:
        yield db
    finally:
        db.close()


# ============================================================================
# Search & recall
# ============================================================================

@_tool
def semantic_search(query: str, k: int = 8) -> str:
    """Meaning-based search across the entire vault (embeddings, not keywords).

    Use for conceptual questions — "what did I decide about baselines?",
    "notes about hallucination" — where the wording won't match literally.
    Returns ranked passages with path, heading breadcrumb and similarity score.
    """
    config.require("semantic")
    with _db() as db:
        return _fmt_hits(store.search(db, embed.embed_query(query), k))


@_tool
def related_notes(path: str, k: int = 8) -> str:
    """Notes semantically related to a given note (vault-relative path).

    Embeds the note's content and returns the nearest other passages, excluding
    the note itself — like Smart Connections' "related notes" pane.
    """
    config.require("semantic")
    try:
        text = vault.read_any(path)
    except (vault.VaultError, PermissionError) as e:
        return f"Error: {e}"
    with _db() as db:
        hits = [h for h in store.search(db, embed.embed_query(text[:4000]), k + 6) if h.path != path]
    return _fmt_hits(hits[:k])


@_tool
def search_text(query: str, regex: bool = False, case_sensitive: bool = False,
                folder: str = "", k: int = 50) -> str:
    """Literal or regex grep across vault markdown (exact strings, not meaning).

    Use when you need precise matches — a function name, an exact phrase, a date.
    Returns up to `k` path:line hits. Scope to a subfolder with `folder`. Each hit
    also carries its enclosing heading breadcrumb + heading line and the file
    `version`, all read from the current file (source="file"), not the index.
    """
    try:
        hits = vault.search_text(query, regex=regex, case_sensitive=case_sensitive,
                                 folder=folder or None, k=k)
    except (vault.VaultError, re.error) as e:
        return f"Error: {e}"
    return _json([h.to_dict() for h in hits])


@_tool
def search_property(field: str, value: str = "") -> str:
    """Find notes by a YAML frontmatter property (e.g. type=project-context,
    status=active, domain=nlp). This vault organises by properties, not #tags —
    use this to answer "all active projects", "every literature note", etc.
    Omit `value` to find every note that simply has the field.
    """
    return _json(vault.search_frontmatter(field, value or None))


@_tool
def backlinks(path: str) -> str:
    """Notes that link TO this note via [[wikilinks]] (incoming edges)."""
    return _safe(vault.backlinks, path)


@_tool
def outgoing_links(path: str) -> str:
    """[[wikilink]] targets this note points to (outgoing edges)."""
    return _safe(vault.outgoing_links, path)


# ============================================================================
# Read
# ============================================================================

@_tool
def get_note(path: str) -> str:
    """Full text of a note. Accepts a vault-relative path, or the absolute path
    of an indexed external file (from CORTEX_EXTRA_ROOTS) as returned by search —
    external files are read-only."""
    try:
        return vault.read_any(path)
    except (vault.VaultError, PermissionError) as e:
        return f"Error: {e}"


@_tool
def get_note_range(path: str, start_line: int = 1, end_line: int = 0, max_chars: int = 0,
                   expected_version: str = "") -> str:
    """Bounded read: whole lines start_line..end_line (1-based, inclusive; 0 = to
    the end), stopping before `max_chars` would be exceeded (0 = no size cap).
    Returns JSON with content, version, total_lines/total_chars, the returned
    end_line, truncated/truncated_by and next_start_line to continue. Pass the
    returned version as expected_version when continuing, to refuse mixing two
    versions of a file. Never skips or splits lines: if the first requested line
    alone exceeds max_chars, returns {"error": "bound_too_small",
    "required_max_chars": N} with no content — retry with a larger bound."""
    return _safe(vault.read_range, path, start_line, end_line, max_chars, expected_version)


@_tool
def get_outline(path: str, max_headings: int = 0, max_depth: int = 0) -> str:
    """Heading outline of a note: level, title, breadcrumb path, ordinal,
    occurrence (for duplicates), anchor slug, start/body_end/end line and section
    size. Headings in code fences/frontmatter are excluded. Bound it with
    max_headings (0 = all) and max_depth (keep levels <= N)."""
    return _safe(vault.outline, path, max_headings, max_depth)


@_tool
def get_section(path: str, heading: str, occurrence: int = 0) -> str:
    """Just the body under a given heading in a note (case-insensitive match).
    `heading` may be a title or an 'A > B' breadcrumb; `occurrence` picks the
    Nth duplicate (default the first)."""
    try:
        return vault.get_section(path, heading, occurrence)
    except (vault.VaultError, PermissionError) as e:
        return f"Error: {e}"


@_tool
def get_metadata(path: str) -> str:
    """Frontmatter + structure for a note: properties, headings, outgoing links,
    word/byte counts, last-modified. No body — cheap to call before reading."""
    return _safe(vault.metadata, path)


@_tool
def list_notes(folder: str = "", limit: int = 0) -> str:
    """List vault-relative note paths, optionally under `folder`, capped at
    `limit` (0 = all). Ignores .obsidian, .trash and other configured globs."""
    return _json(vault.list_notes(folder or None, limit or None))


@_tool
def list_folders() -> str:
    """List every folder in the vault (the structural skeleton)."""
    return _json(vault.list_folders())


@_tool
def vault_stats() -> str:
    """Counts: notes, folders, total bytes, vault path — plus index stats."""
    s = vault.vault_stats()
    try:
        with _db() as db:
            s["index"] = store.stats(db)
    except (memory.ResourceLimit, MemoryError):
        raise
    except Exception as e:  # index optional / Ollama down
        s["index"] = f"unavailable: {e}"
    return _json(s)


# ============================================================================
# Write & manage. Refresh via an explicit build or the optional watcher.
# ============================================================================

# expected_version (all write tools): "" = unconditional (legacy behaviour);
# "absent" = create-only; "sha256:…" (from get_note_range / get_outline /
# search_text / a previous write) = write only if the note is still exactly that
# version. On mismatch nothing is written and a JSON version_conflict with the
# current_version is returned. Cortex serialises its own writers per note; it
# cannot lock other editors (e.g. Obsidian) that write the file directly.

@_tool
def write_note(path: str, content: str, overwrite: bool = True,
               expected_version: str = "") -> str:
    """Create or overwrite a note with `content`. Makes parent folders. Set
    overwrite=False to refuse clobbering an existing note. Optional
    expected_version ("absent" or "sha256:…") refuses stale writes."""
    return _safe(vault.write_note, path, content, overwrite, expected_version)


@_tool
def append_note(path: str, content: str, expected_version: str = "") -> str:
    """Append `content` to a note (creating it if absent), with a clean newline.
    Optional expected_version refuses stale writes."""
    return _safe(vault.append_note, path, content, expected_version)


@_tool
def patch_note(path: str, heading: str, content: str, mode: str = "append",
               expected_version: str = "", occurrence: int = 0) -> str:
    """Insert `content` under an ATX `heading`. mode: append | prepend | replace.
    Creates the heading at end-of-file if it doesn't exist. `occurrence` picks
    among duplicate headings; optional expected_version refuses stale writes."""
    return _safe(vault.patch_section, path, heading, content, mode, expected_version, occurrence)


@_tool
def set_property(path: str, key: str, value: str, expected_version: str = "") -> str:
    """Set one frontmatter property (creating the YAML block if needed). Values
    are lightly typed: true/false→bool, integers→int, "a, b"→list, else string.
    Optional expected_version refuses stale writes."""
    return _safe(vault.set_frontmatter, path, key, _coerce(value), expected_version)


@_tool
def delete_note(path: str, expected_version: str = "") -> str:
    """Delete a note from the vault (and the watcher prunes it from the index)."""
    return _safe(vault.delete_note, path, expected_version)


@_tool
def move_note(src: str, dst: str, update_links: bool = False, expected_version: str = "") -> str:
    """Move one note without replacing the destination. Link rewriting is disabled."""
    return _safe(vault.move_note, src, dst, update_links, expected_version)


# ============================================================================
# Templates & daily notes
# ============================================================================

@_tool
def create_from_template(template: str, target: str, variables: str = "",
                         overwrite: bool = False, expected_version: str = "") -> str:
    """Create `target` from a template note, substituting {{placeholders}}.
    {{date}}/{{time}}/{{datetime}} are built in; pass more as a JSON object in
    `variables` (e.g. '{"title": "Project Alpha", "lead": "Alice"}').
    For updates pass overwrite=True and the target's expected_version."""
    try:
        vars_dict = json.loads(variables) if variables.strip() else {}
    except json.JSONDecodeError as e:
        return f"Error: variables must be a JSON object ({e})"
    return _safe(vault.create_from_template, template, target, vars_dict, overwrite, expected_version)


@_tool
def daily_note(date: str = "", template: str = "", create: bool = True) -> str:
    """Path to a daily note (default today; `date` as YYYY-MM-DD), creating it if
    missing — optionally from a `template`. Honors CORTEX_DAILY_FOLDER/FORMAT."""
    return _safe(vault.daily_note, date or None, template or None, create)


# ============================================================================
# Sharper search & research
# ============================================================================

@_tool
def search_filtered(query: str, field: str, value: str = "", k: int = 8) -> str:
    """Semantic search constrained to notes whose frontmatter matches a property —
    e.g. field='status' value='active', or field='type' value='literature'. Pairs
    meaning-based ranking with this vault's property organisation."""
    config.require("semantic")
    allowed = set(vault.search_frontmatter(field, value or None))
    if not allowed:
        return f"No notes with {field}={value or '(any)'}."
    with _db() as db:
        hits = store.search(db, embed.embed_query(query), k, allowed=allowed)
    return _fmt_hits(hits[:k])


@_tool
def hybrid_search(query: str, k: int = 8) -> str:
    """Hybrid keyword + semantic search (BM25 ⊕ vector, rank-fused). Beats pure
    semantic when exact terms matter — a method name, an acronym, a file name."""
    config.require("semantic")
    with _db() as db:
        return _fmt_hits(store.search_hybrid(db, query, embed.embed_query(query), k))


@_tool
def lookup_paper(identifier: str) -> str:
    """Resolve a DOI or arXiv id/URL to paper metadata + an APA citation + BibTeX
    (via CrossRef / arXiv). For building literature notes."""
    return _json(papers.lookup(identifier))


@_tool
def deadlines(days_ahead: int = 21) -> str:
    """Upcoming dated gates/deadlines parsed from STATE.md within the window,
    soonest first — surfaces what's due without re-reading the whole file."""
    return _json(research.upcoming_deadlines(days_ahead))


@_tool
def suggest_links(path: str, k: int = 8) -> str:
    """Notes semantically near this one that it does NOT already [[link]] to —
    candidate wikilinks to add, to keep the graph connected."""
    return _safe(research.suggest_links, path, k)


# ============================================================================
# Graph intelligence  (analytics over the wiki-link + semantic graph)
# ============================================================================

@_tool
def graph_overview() -> str:
    """A one-shot map of the vault's shape: size, top hubs, communities, orphans,
    and link counts. Request graph_bridges separately for semantic inference. Start here to understand structure."""
    return _safe(graphintel.overview)


@_tool
def graph_path(a: str, b: str) -> str:
    """Shortest [[wikilink]] path between two notes (by name or vault path) — how an
    idea connects to another, and through which notes."""
    return _safe(graphintel.shortest_path, a, b)


@_tool
def graph_hubs(k: int = 15) -> str:
    """The most-connected notes ('god nodes') — the vault's gravitational centres."""
    return _safe(graphintel.hubs, k)


@_tool
def graph_communities() -> str:
    """Cluster the vault into communities of densely-linked notes (topical groups),
    each named by its central hub."""
    return _safe(graphintel.communities)


@_tool
def graph_bridges(k: int = 20, min_score: float = 0.0) -> str:
    """Surprising connections: notes that read as related (embedding similarity) but
    are NOT [[wikilinked]], prioritising cross-cluster pairs — candidate links to add."""
    return _safe(graphintel.bridges, k, min_score)


@_tool
def graph_export(fmt: str = "mermaid") -> str:
    """Export the vault's link graph as `mermaid` | `cypher` | `graphml` | `json`."""
    try:
        return graphintel.export(fmt)
    except (memory.ResourceLimit, MemoryError):
        raise
    except Exception as e:  # noqa: BLE001
        return f"Error: {e}"


# ============================================================================
# Index & system
# ============================================================================

@_tool
def reindex() -> str:
    """Refresh the index incrementally. Semantic mode can call a provider.
    Returns index stats plus this run's per-state counts (indexed / unchanged /
    failed / changed_during_run / pruned, chunks embedded vs reused)."""
    if config.INDEX_READ_ONLY:
        return _json({"error": "shared_index_read_only"})
    # quiet: build's progress lines must never reach stdout in stdio mode.
    run = index.build(full=False, quiet=True)
    with _db() as db:
        out = dict(store.stats(db))
    out["run"] = {k: v for k, v in run.items() if k != "index"}
    return _json(out)


@_tool
def index_status(path: str = "", limit: int = 50) -> str:
    """Source/index freshness: files on disk vs committed snapshots, per-state
    counts (fresh, dirty, not_indexed, failed, changed_during_run, orphaned,
    legacy), coverage, and up to `limit` files needing attention. Pass `path`
    for one file. A point-in-time check — notes edited continuously may change
    again right after."""
    return _safe(index.index_status, path, limit)


@_tool
def check_links(path: str = "", folder: str = "", limit: int = 200) -> str:
    """Dry-run link check for one note, a folder, or the whole vault: wikilinks,
    embeds and relative markdown links, including #heading / #A#B / #^block
    anchors. Reports missing, ambiguous and vault-escaping targets and missing or
    duplicate anchors. Never edits, moves or deletes anything."""
    return _safe(links.check_links, path or None, folder or None, limit)


@_tool
def run_command(command: str, cwd: str = "") -> str:
    """Run a shell command in the vault (or `cwd` subfolder). DISABLED unless the
    server was started with CORTEX_ALLOW_EXEC=1 — a deliberate gate so an agent
    can't run arbitrary shell by default. Returns exit code, stdout, stderr."""
    return _safe(vault.run_command, command, cwd or None)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="cortex.server")
    p.add_argument("--http", action="store_true", help="serve streamable-http instead of stdio")
    args = p.parse_args(argv)
    if args.http:
        config.require("http")
        if "write" in config.CAPABILITIES:
            config.require("http-write")
        mcp.settings.host = "127.0.0.1"
        mcp.settings.port = 8787
        mcp.run(transport="streamable-http")
    else:
        mcp.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
