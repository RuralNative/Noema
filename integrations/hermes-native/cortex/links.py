# Copyright 2026 the RuralNative/cortex contributors.
# Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).
"""Dry-run link validation: note targets, heading anchors and block refs.

Checks `[[wikilinks]]`, `![[embeds]]` and relative markdown links
`[text](path/to/note.md#anchor)` in vault notes against the CURRENT files on
disk. Reports problems; never rewrites, moves or deletes anything.

Resolution rules (docs/SPEC.md §8):
  * Matching of note names/paths is case-insensitive, as in Obsidian.
  * `[[Name]]` matches any note whose file stem is Name (or any file whose name
    is Name, if Name has a non-.md extension). More than one match is
    `ambiguous_target` (Obsidian would silently pick one).
  * `[[folder/Name]]` matches the vault-root path first, then the note-relative
    path, then any note whose path ends with `/folder/Name`.
  * `[text](rel/path.md)` resolves relative to the linking note's folder, then
    from the vault root; a leading `/` means vault root. `.md` may be omitted.
    URL-escapes (`%20`) are decoded. Links with a scheme (`https:`, `mailto:`,
    `obsidian:` …) are counted as external and not checked.
  * Every resolved target — note or asset, with or without an anchor — must
    really live inside the vault root. A path that leaves the root lexically
    (`../..`) or through a symlink (file or folder) is `escapes_vault`; such
    targets are never opened.
  * Wikilink `#Heading` matches heading text (case/Unicode-normalisation-
    insensitive; Obsidian's link-unsafe characters `# ^ [ ] |` ignored).
    `#A#B` requires B to be nested under A.
  * Markdown-link `#anchor` is matched FIRST against the unique GitHub-style
    slugs (`#x-1` is the second "X" heading even if a heading titled "X-1"
    exists — its slug is `x-1-1`), then against heading text (`#X%201`).
  * A heading-text anchor matching several headings is `duplicate_anchor` (a
    warning: it resolves to the first).
  * `#^id` must match a `^id` block marker at the end of a line in the target.
  * An anchor with an empty component (`[[Note#]]`, `[[Note# ]]`,
    `[[Note##]]`, `[[Note#A##B]]`) is `malformed_anchor`.
  * Links inside fenced code blocks and inline code spans are ignored.

The report says exactly what was checked: `notes_checked` counts sources whose
links were read; sources that could not be read (permissions, encoding errors,
a symlink leaving the vault) are listed in `skipped` and make
`complete: false`.
"""
from __future__ import annotations

import os
import posixpath
import re
from pathlib import Path
from urllib.parse import unquote

from . import config, memory, vault
from .markdown import Heading, Structure, fold, parse_shared, slugify

_WIKI = re.compile(r"(!?)\[\[([^\[\]\n]+?)\]\]")
_MDLINK = re.compile(
    r"(!?)\[(?:[^\[\]\n]|\[[^\[\]\n]*\])*\]\(\s*(<[^>\n]+>|[^)\s]+)(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'))?\s*\)")
_INLINE_CODE = re.compile(r"(`+)(?:(?!\1).)+?\1")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
_LINK_UNSAFE = re.compile(r"[#^\[\]|]")

ERROR, WARNING = "error", "warning"
_SEVERITY = {
    "missing_target": ERROR, "escapes_vault": ERROR, "missing_anchor": ERROR,
    "missing_block": ERROR, "malformed_anchor": ERROR, "unreadable_target": ERROR,
    "ambiguous_target": WARNING, "duplicate_anchor": WARNING,
}


def _norm_heading(s: str) -> str:
    return " ".join(_LINK_UNSAFE.sub(" ", fold(s)).split())


class _Index:
    """Every non-ignored file in the vault, for case-insensitive resolution.
    Files whose real location is outside the vault (symlinks) are kept in
    `escaping` so links to them are reported, never followed."""

    def __init__(self) -> None:
        self.root = config.VAULT_PATH.resolve()
        self.by_rel: dict[str, list[str]] = {}
        self.by_stem: dict[str, list[str]] = {}
        self.by_name: dict[str, list[str]] = {}
        self.escaping: set[str] = set()
        for p in sorted(memory.collect(self.root.rglob("*"), "links", 4096)):
            try:
                rel = str(p.relative_to(self.root))
            except ValueError:
                continue
            if vault._ignored(rel) or not (p.is_file() or p.is_symlink()):
                continue
            if not self.inside(p):
                self.escaping.add(rel)
            elif not p.is_file():
                continue
            self.by_rel.setdefault(rel.lower(), []).append(rel)
            self.by_name.setdefault(p.name.lower(), []).append(rel)
            if p.suffix.lower() == ".md":
                self.by_stem.setdefault(p.stem.lower(), []).append(rel)

    def inside(self, p: Path) -> bool:
        """Does `p`'s real (symlink-resolved) location stay inside the vault?"""
        try:
            real = p.resolve()
        except OSError:
            return False
        return real == p and self.root in real.parents

    def lexical_escape(self, rel: str) -> bool:
        """Is there something at vault-relative `rel` (or `rel`.md) that only
        exists by leaving the vault — e.g. a file under a symlinked folder,
        which rglob does not descend into? Checked with stat only, never read."""
        for cand in (rel, rel + ".md"):
            p = self.root / cand
            if os.path.lexists(p) and not self.inside(p):
                return True
        return False

    def exact(self, rel: str) -> list[str]:
        hits = self.by_rel.get(rel.lower(), [])
        if not hits and not rel.lower().endswith(".md"):
            hits = self.by_rel.get(rel.lower() + ".md", [])
        return hits

    def structure(self, rel: str) -> Structure:
        return parse_shared(memory.read_text(vault.resolve(rel), errors="strict"))


def _inside(rel: str) -> bool:
    return rel not in ("", ".") and not rel.startswith("../") and rel != ".."


def _resolve_wiki(ix: _Index, src: str, target: str) -> tuple[list[str], str | None]:
    t = target.strip()
    if not t:
        return [src], None
    if "/" in t:
        hits = ix.exact(t.lstrip("/"))
        if not hits:
            rel = posixpath.normpath(posixpath.join(posixpath.dirname(src), t))
            if not _inside(rel):
                return [], "escapes_vault"
            hits = ix.exact(rel)
            if not hits and (ix.lexical_escape(t.lstrip("/")) or ix.lexical_escape(rel)):
                return [], "escapes_vault"
        if not hits:
            tl = t.lower().lstrip("/")
            want = tl if Path(tl).suffix else tl + ".md"
            hits = sorted({r for k, v in ix.by_rel.items() if k.endswith("/" + want) for r in v})
        return hits, None
    suffix = Path(t).suffix.lower()
    if suffix and suffix != ".md":
        return ix.by_name.get(t.lower(), []) or ix.by_stem.get(t.lower(), []), None
    stem = t[:-3] if t.lower().endswith(".md") else t
    return ix.by_stem.get(stem.lower(), []), None


def _resolve_md(ix: _Index, src: str, target: str) -> tuple[list[str], str | None]:
    if not target:
        return [src], None
    if target.startswith("/"):
        rel = posixpath.normpath(target.lstrip("/"))
        if not _inside(rel):
            return [], "escapes_vault"
        hits = ix.exact(rel)
        return hits, ("escapes_vault" if not hits and ix.lexical_escape(rel) else None)
    rel = posixpath.normpath(posixpath.join(posixpath.dirname(src), target))
    if not _inside(rel):
        return [], "escapes_vault"
    hits = ix.exact(rel)
    if not hits and ix.lexical_escape(rel):
        return [], "escapes_vault"
    if not hits:                      # Obsidian's "absolute path in vault" style
        root_rel = posixpath.normpath(target)
        if _inside(root_rel):
            hits = ix.exact(root_rel)
            if not hits and ix.lexical_escape(root_rel):
                return [], "escapes_vault"
    return hits, None


def _match_anchor(st: Structure, parts: list[str], md_link: bool) -> tuple[str | None, list[Heading]]:
    """(issue kind or None, matching headings). Block refs return no headings."""
    stripped = [p.strip() for p in parts]
    if not stripped or any(not p for p in stripped):
        return "malformed_anchor", []
    last = stripped[-1]
    if last.startswith("^"):
        if len(last) == 1:
            return "malformed_anchor", []
        pat = re.compile(rf"(?:^|\s)\^{re.escape(last[1:])}\s*$")
        first, end = 1, len(st.lines)
        if len(parts) > 1:
            issue, headings = _match_anchor(st, parts[:-1], md_link)
            if issue:
                return issue, headings
            first, end = headings[0].line, headings[0].end_line
        ok = any(pat.search(st.lines[i-1]) for i in range(first, end+1)
                 if i not in st.code_lines and not st.in_frontmatter(i))
        return (None, []) if ok else ("missing_block", [])
    if md_link and len(stripped) == 1:
        # Explicit GitHub slug first: slugs are unique, so this is exact even
        # when another heading's TEXT equals the anchor ("X-1" vs 2nd "X").
        exact = [h for h in st.headings if h.anchor == last.lower()]
        if exact:
            return None, exact
    want = [_norm_heading(p) for p in stripped]
    if not all(want):                 # e.g. "#[]" — nothing left after normalising
        return "malformed_anchor", []
    matches = []
    for h in st.headings:
        if _norm_heading(h.title) != want[-1]:
            continue
        if len(want) > 1:            # nested #A#B: ancestors must appear in order
            anc, j = [_norm_heading(p) for p in h.path[:-1]], 0
            for a in anc:
                if j < len(want) - 1 and a == want[j]:
                    j += 1
            if j < len(want) - 1:
                continue
        matches.append(h)
    if not matches and md_link and len(stripped) == 1:
        matches = [h for h in st.headings if h.anchor == slugify(last)]
    if not matches:
        return "missing_anchor", []
    return ("duplicate_anchor" if len(matches) > 1 else None), matches


def _check_anchor(ix: _Index, dst: str, parts: list[str], md_link: bool) -> str | None:
    if not parts:
        return None
    if not dst.lower().endswith(".md"):
        # Anchors on assets aren't headings; only reject obviously empty ones.
        return "malformed_anchor" if any(not p.strip() for p in parts) else None
    try:
        st = ix.structure(dst)
    except vault.VaultError:
        return "escapes_vault"
    except (OSError, UnicodeDecodeError):
        return "unreadable_target"
    return _match_anchor(st, parts, md_link)[0]


def _links_in(st: Structure):
    """Yield (line, column, kind, raw, target, anchor_parts) for every link."""
    for i, line in enumerate(st.lines, 1):
        if i in st.code_lines:
            continue
        clean = _INLINE_CODE.sub(lambda m: " " * len(m.group(0)), line)
        for m in _WIKI.finditer(clean):
            inner = m.group(2)
            target_part = re.split(r"\\?\|", inner, maxsplit=1)[0]
            target, *anchors = target_part.split("#")
            yield i, m.start() + 1, "embed" if m.group(1) else "wikilink", m.group(0), target, anchors
        if st.in_frontmatter(i):
            continue
        for m in _MDLINK.finditer(clean):
            url = m.group(2)
            if url.startswith("<") and url.endswith(">"):
                url = url[1:-1]
            if _SCHEME.match(url):
                yield i, m.start() + 1, "external", m.group(0), url, []
                continue
            path_part, hash_, frag = url.partition("#")
            # "[x](note.md#)" links the note itself: no anchor to check.
            yield (i, m.start() + 1, "markdown", m.group(0), unquote(path_part),
                   [unquote(frag)] if frag else [])


@memory.bounded
def check_links(path: str | None = None, folder: str | None = None, limit: int = 200) -> dict:
    """Validate links in one note, a folder, or the whole vault. Dry run only."""
    ix = _Index()
    if path:
        vault._ensure_allowed(path)
        if not vault.resolve(path).is_file():
            raise vault.VaultError(f"note not found: {path}")
        sources = [path]
    else:
        sources = list(vault.iter_notes(folder, include_links=True))
    issues: list[dict] = []
    used = 0
    skipped: list[dict] = []
    by_kind: dict[str, int] = {}
    n_links = n_external = n_checked = 0
    for src in sources:
        try:
            st = ix.structure(src)
        except vault.VaultError:
            skipped.append({"source": src, "reason": "escapes_vault"})
            continue
        except (OSError, UnicodeDecodeError) as e:
            skipped.append({"source": src, "reason": type(e).__name__})
            continue
        n_checked += 1
        for line, col, kind, raw, target, anchors in _links_in(st):
            if kind == "external":
                n_external += 1
                continue
            n_links += 1
            resolver = _resolve_md if kind == "markdown" else _resolve_wiki
            hits, problem = resolver(ix, src, target)
            anchor_txt = "#".join(anchors) if anchors else None
            issue_kind, candidates = problem, []
            if not problem and any(h in ix.escaping for h in hits):
                issue_kind, candidates = "escapes_vault", [h for h in hits if h in ix.escaping]
            elif not problem:
                if not hits:
                    issue_kind = "missing_target"
                elif len(hits) > 1:
                    issue_kind, candidates = "ambiguous_target", hits[:5]
                else:
                    issue_kind, candidates = _check_anchor(ix, hits[0], anchors, kind == "markdown"), hits
            if issue_kind:
                by_kind[issue_kind] = by_kind.get(issue_kind, 0) + 1
                used += 2048 + 8*(len(target)+len(anchor_txt or "")+len(src))
                memory.check("link_issues", used, config.MEMORY_BYTES // 8)
                issues.append({
                    "source": src, "line": line, "column": col, "link_type": kind,
                    "link": raw[:200], "target": target, "anchor": anchor_txt,
                    "kind": issue_kind, "severity": _SEVERITY[issue_kind],
                    "candidates": candidates,
                })
    lim = max(int(limit or 0), 0)
    return {
        "dry_run": True,
        "files_modified": 0,
        "notes_considered": len(sources),
        "notes_checked": n_checked,
        "notes_skipped": len(skipped),
        "skipped": skipped,
        "complete": not skipped,
        "links_checked": n_links,
        "external_links_skipped": n_external,
        "issues_total": len(issues),
        "errors": sum(1 for x in issues if x["severity"] == ERROR),
        "warnings": sum(1 for x in issues if x["severity"] == WARNING),
        "by_kind": by_kind,
        "truncated": bool(lim) and len(issues) > lim,
        "issues": issues[:lim] if lim else issues,
    }
