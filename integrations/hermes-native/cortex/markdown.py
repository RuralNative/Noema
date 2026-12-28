# Copyright 2026 the RuralNative/cortex contributors.
# Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).
"""Line-accurate markdown structure: frontmatter span, fenced code, ATX headings.

One parser shared by the outline, bounded-read, literal-search-context and
link-check features, so they all agree on what is (and isn't) a heading:

  * Line numbers are 1-based over the WHOLE file as `str.splitlines()` sees it
    (frontmatter included) — the same numbering `search_text` has always used.
  * A leading `---` … `---` (or `...`) block is frontmatter; nothing inside it
    is a heading.
  * Lines inside fenced code (``` or ~~~, 3+ chars, closed by a fence of the
    same char and at least the same length) are never headings or links. An
    unclosed fence runs to end of file, as in CommonMark.
  * An ATX heading is 0-3 spaces, 1-6 `#`, then whitespace or end of line. A
    closing run of `#` is stripped. Setext headings are not recognised.
  * Titles are kept verbatim (Unicode untouched); comparisons use `fold()`
    (NFC + casefold), so "Café" matches "CAFÉ" regardless of composition.

Duplicate headings are addressed deterministically by `ordinal` (1-based
document order, unique) and `occurrence` (1-based among headings with the same
breadcrumb path). `anchor` is a GitHub-style slug, made unique with `-1`,
`-2`, … in document order, for markdown `[x](note.md#anchor)` links.
"""
from __future__ import annotations

from bisect import bisect_right
import hashlib
import re
import unicodedata
from dataclasses import dataclass, field

from . import memory

_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_CLOSING_HASHES = re.compile(r"(?:^|[ \t]+)#+[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def version_of(data: bytes) -> str:
    """Content version of a file: a hash of its exact bytes. The optimistic
    concurrency token for bounded reads and participating writes."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def fold(s: str) -> str:
    """Case- and normalisation-insensitive key for comparing heading text."""
    return unicodedata.normalize("NFC", s).casefold().strip()


def slugify(title: str) -> str:
    """GitHub-style anchor slug: lowercase, drop punctuation except `-`/`_`,
    spaces to `-`. Unicode letters and digits are kept."""
    s = unicodedata.normalize("NFC", title).strip().lower()
    s = "".join(ch for ch in s if ch.isalnum() or ch in " -_")
    return s.replace(" ", "-")


@dataclass
class Heading:
    ordinal: int            # 1-based, document order, unique
    level: int              # 1-6
    title: str
    path: list[str]         # breadcrumb titles, outermost first, ending with title
    occurrence: int         # 1-based among headings with an identical path
    anchor: str             # de-duplicated GitHub-style slug
    line: int               # the heading's own line
    body_end_line: int      # last line before the next heading of ANY level
    end_line: int           # last line of the section incl. sub-sections
    chars: int = 0          # characters from the heading line to end_line

    @property
    def breadcrumb(self) -> str:
        return " > ".join(self.path)

    def to_dict(self) -> dict:
        return {
            "ordinal": self.ordinal, "level": self.level, "title": self.title,
            "path": list(self.path), "breadcrumb": self.breadcrumb,
            "occurrence": self.occurrence, "anchor": self.anchor,
            "start_line": self.line, "body_end_line": self.body_end_line,
            "end_line": self.end_line, "lines": self.end_line - self.line + 1,
            "chars": self.chars,
        }


@dataclass
class Structure:
    lines: list[str]
    frontmatter: tuple[int, int] | None          # (start_line, end_line)
    code_lines: set[int] = field(default_factory=set)
    headings: list[Heading] = field(default_factory=list)
    offsets: list[int] = field(default_factory=list)   # char offset of each line, then end of text

    def in_frontmatter(self, line: int) -> bool:
        return bool(self.frontmatter) and self.frontmatter[0] <= line <= self.frontmatter[1]

    def heading_at(self, line: int) -> Heading | None:
        """Innermost heading whose section contains `line` (None in the
        preamble or frontmatter)."""
        pos = bisect_right(self.headings, line, key=lambda h: h.line)
        if pos and line <= self.headings[pos-1].end_line:
            return self.headings[pos-1]
        return None

    def find(self, title: str) -> list[Heading]:
        """Headings whose title equals `title` (case/normalisation-insensitive),
        or whose full breadcrumb equals it when `title` contains ' > '."""
        want = fold(title)
        if " > " in title:
            return [h for h in self.headings if fold(h.breadcrumb) == want]
        return [h for h in self.headings if fold(h.title) == want]


def _frontmatter_end(lines: list[str]) -> int:
    if lines and lines[0].rstrip() == "---":
        for j in range(1, len(lines)):
            if lines[j].rstrip() in ("---", "..."):
                return j + 1
    return 0


def frontmatter_parts(text: str):
    if not text.startswith("---"):
        return None
    lines = memory.lines(text)
    end = _frontmatter_end(lines)
    if end:
        return lines[0], "".join(lines[1:end-1]), lines[end-1], "".join(lines[end:])
    return None


def parse(text: str) -> Structure:
    # Lines, offsets, integers, sets, Unicode copies and temporary parser maps.
    peak = 4096 + 32*len(text) + 384*memory.line_count(text)
    if peak > 65536:
        memory.admit("parse", peak)
    lines = text.splitlines()
    n = len(lines)
    i = _frontmatter_end(lines)
    fm = (1, i) if i else None

    code: set[int] = set()
    raw: list[tuple[int, int, str]] = []          # (line, level, title)
    fence: tuple[str, int] | None = None
    while i < n:
        ln = i + 1
        line = lines[i]
        # Most lines are neither a fence nor a heading. Skip those patterns.
        m = _FENCE.match(line) if "```" in line or "~~~" in line else None
        if fence is not None:
            code.add(ln)
            if (m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1]
                    and not m.group(2).strip()):
                fence = None
        elif m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            fence = (m.group(1)[0], len(m.group(1)))
            code.add(ln)
        elif "#" in line:
            h = _ATX.match(line)
            if h:
                title = _CLOSING_HASHES.sub("", h.group(2) or "").strip()
                raw.append((ln, len(h.group(1)), title))
        i += 1

    # A long parent title repeated in thousands of normalized child paths
    # can otherwise dwarf the note itself.
    lengths = [0] * 7
    expanded = 0
    for _, level, title in raw:
        lengths[level:] = [len(title)] + [0] * (6-level)
        expanded += sum(lengths)
    if raw:
        memory.admit("headings", peak + 2048*len(raw) + 24*expanded)
    headings: list[Heading] = []
    stack: list[tuple[int, str]] = []
    seen_paths: dict[tuple, int] = {}
    used_slugs: set[str] = set()
    slug_counts: dict[str, int] = {}
    offsets = [0]
    for line in text.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    ends = {}
    following = [n + 1] * 7
    for ln, level, _ in reversed(raw):
        ends[ln] = min(following[1:level+1]) - 1
        following[level] = ln
    for k, (ln, level, title) in enumerate(raw):
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        path = [t for _, t in stack]
        key = tuple(fold(p) for p in path)
        seen_paths[key] = seen_paths.get(key, 0) + 1
        # Unique even when a title collides with an earlier suffix ("X", "X",
        # "X-1" -> x, x-1, x-1-1), as GitHub's slugger does.
        base = anchor = slugify(title)
        if anchor in used_slugs:
            suffix = slug_counts.get(base, 0)
            while anchor in used_slugs:
                suffix += 1
                anchor = f"{base}-{suffix}"
            slug_counts[base] = suffix
        used_slugs.add(anchor)
        body_end = raw[k + 1][0] - 1 if k + 1 < len(raw) else n
        end = ends[ln]
        headings.append(Heading(
            ordinal=k + 1, level=level, title=title, path=path,
            occurrence=seen_paths[key], anchor=anchor,
            line=ln, body_end_line=body_end, end_line=end,
            chars=offsets[end] - offsets[ln-1],
        ))
    return Structure(lines=lines, frontmatter=fm, code_lines=code, headings=headings, offsets=offsets)


_SHARED_CHARS = 256_000


def parse_shared(text: str) -> Structure:
    """Only share structure for freshly authorized, identical text."""
    if len(text) > _SHARED_CHARS:
        return parse(text)
    previous = memory.lookup(parse_shared, text)
    if previous is not None:
        return previous
    # Source, split lines, slugs and titles at up to four bytes per character,
    # offsets, code-line sets, dataclass fields, path pointers and LRU nodes.
    count = memory.line_count(text)
    charge = 4096 + 32*len(text) + 384*count + 1536*min(count, text.count("#"))
    return memory.cached(parse_shared, text, charge, lambda: parse(text))
