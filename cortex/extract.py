# Modified 2026 by the RuralNative/cortex contributors. See NOTICE and CHANGELOG.md.
"""Turn a file into indexable text. Markdown/plain text and source code are read
verbatim; PDFs go through pypdf. Incomplete extraction fails closed. This is what lets Cortex index a papers folder or a project's codebase
(via CORTEX_EXTRA_ROOTS) alongside the markdown vault, not just `.md`.
"""
from __future__ import annotations

from pathlib import Path

from . import memory

# Read-as-is: plain text / markup / source code / config. The generic text chunker
# windows these; only markdown gets the heading-aware chunker.
TEXT_EXTS = {
    ".md", ".markdown", ".txt", ".rst", ".org", ".tex", ".bib",
    ".py", ".pyi", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs",
    ".swift", ".go", ".rs", ".java", ".kt", ".scala", ".dart",
    ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".m", ".mm",
    ".rb", ".php", ".pl", ".lua", ".r", ".jl", ".ex", ".exs",
    ".sh", ".bash", ".zsh", ".fish", ".ps1",
    ".sql", ".graphql", ".proto",
    ".json", ".jsonc", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".html", ".htm", ".css", ".scss", ".sass", ".less", ".vue", ".svelte",
    ".gradle", ".cmake", ".dockerfile",
}


def is_markdown(path: Path) -> bool:
    return path.suffix.lower() in (".md", ".markdown")


def is_supported(path: Path) -> bool:
    s = path.suffix.lower()
    return s == ".pdf" or s in TEXT_EXTS


def extract_text(path: Path, data: bytes | None = None) -> str:
    """A partial PDF or decoding failure must never replace a good snapshot."""
    if data is None:
        data = memory.read_bytes(path)
    if path.suffix.lower() in TEXT_EXTS:
        return data.decode("utf-8")
    if path.suffix.lower() != ".pdf":
        raise ValueError("unsupported extraction")
    from io import BytesIO
    from pypdf import PdfReader
    pages = []
    size = 0
    for page in PdfReader(BytesIO(data)).pages:
        text = page.extract_text()
        size += len(text or "") + 128
        memory.check("pdf_text", size, memory.source_limit())
        pages.append(text)
    if not pages or any(not page or not page.strip() for page in pages):
        raise ValueError("incomplete PDF extraction")
    return "\n\n".join(pages)
