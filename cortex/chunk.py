# Modified 2026 by the RuralNative/cortex contributors (see NOTICE, CHANGELOG.md):
# added CHUNKER_VERSION / chunker_signature for the embedding cache key.
# Original: Gustav-Proxi/cortex, Apache License 2.0.
"""Markdown -> chunks, heading-aware.

Strategy: strip YAML frontmatter (kept as metadata), walk the note splitting on
ATX headings so each chunk carries its nearest heading path for context, then
pack heading sections into ~CHUNK_CHARS windows with a small overlap so a
sentence straddling a boundary is still retrievable.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from typing import Iterator

from . import config, memory
from .markdown import Structure, parse

# Bump when chunking output changes for the same input; it is part of the
# embedding reuse key, so a bump invalidates every cached vector.
CHUNKER_VERSION = "2"


def chunker_signature(markdown: bool) -> str:
    kind = "md" if markdown else "text"
    return (f"{kind}-v{CHUNKER_VERSION}|chars={config.CHUNK_CHARS}"
            f"|overlap={config.CHUNK_OVERLAP}")


@dataclass
class Chunk:
    path: str          # vault-relative path
    heading: str       # breadcrumb like "Session State > Mission"
    text: str
    chunk_index: int
    start_line: int = 0
    end_line: int = 0


def _sections(md: str, st: Structure):
    lines = md.splitlines(keepends=True)
    start = st.frontmatter[1] if st.frontmatter else 0
    end = st.headings[0].line - 1 if st.headings else len(lines)
    yield "", "".join(lines[start:end]), start + 1
    for h in st.headings:
        body = "".join(lines[h.line:h.body_end_line])
        if body.strip():
            yield h.breadcrumb, body, h.line + 1
        else:
            yield h.breadcrumb, h.title, h.line


def _pack(text: str, size: int, overlap: int) -> Iterator[tuple[int, str]]:
    if not 0 <= overlap < size:
        raise ValueError("chunk size must exceed nonnegative overlap")
    origin = len(text) - len(text.lstrip())
    text = text.strip()
    if len(text) <= size:
        if text:
            yield origin, text
        return
    start = 0
    n = len(text)
    while start < n:
        end = min(start + size, n)
        # Prefer to break on a paragraph/sentence boundary near the window edge.
        if end < n:
            window = text[start:end]
            for sep in ("\n\n", "\n", ". "):
                cut = window.rfind(sep)
                if cut > size * 0.5:
                    end = start + cut + len(sep)
                    break
        window = text[start:end]
        yield origin + start + len(window) - len(window.lstrip()), window.strip()
        if end >= n:
            break
        start = max(end - overlap, start + 1)


def chunk_markdown(path: str, md: str, *, structure: Structure | None = None) -> list[Chunk]:
    out = []
    cost = 0
    for heading, section, start in _sections(md, structure or parse(md)):
        offsets = [0]
        for line in section.splitlines(keepends=True):
            offsets.append(offsets[-1] + len(line))
        for offset, piece in _pack(section, config.CHUNK_CHARS, config.CHUNK_OVERLAP):
            if piece:
                cost += 2048 + 16*(len(heading) + len(piece))
                memory.check("chunks", cost, config.MEMORY_BYTES // 8)
                first = start + bisect_right(offsets, offset) - 1
                last = start + bisect_right(offsets, offset+len(piece)-1) - 1
                out.append(Chunk(path, heading, piece, len(out), first, last))
    return out


def chunk_text(path: str, text: str) -> list[Chunk]:
    """Chunk arbitrary text — PDF text, source code, plain text — with no frontmatter
    or heading parsing (the markdown chunker would mis-split code). Just packs the
    raw text into ~CHUNK_CHARS windows. Used for everything that isn't markdown."""
    out: list[Chunk] = []
    cost = 0
    for idx, (_, piece) in enumerate(_pack(text, config.CHUNK_CHARS, config.CHUNK_OVERLAP)):
        if piece.strip():
            cost += 2048 + 16*len(piece)
            memory.check("chunks", cost, config.MEMORY_BYTES // 8)
            out.append(Chunk(path=path, heading="", text=piece, chunk_index=idx))
    return out
