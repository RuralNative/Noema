# Modified 2026 by the RuralNative/cortex contributors (see NOTICE, CHANGELOG.md):
# bounded reads, outlines, fence-aware sections, search context, locked and
# version-checked writes.
# Original: Gustav-Proxi/cortex, Apache License 2.0.
"""In-house vault operations — the headless half of the "one brain".

Everything the old Obsidian plugins did over their REST API, done by reading and
writing the vault's markdown directly: file CRUD, listing, frontmatter, the
wiki-link graph, text + property search, templates, daily notes, and a gated
shell-exec escape hatch. No Obsidian process is required.

The *only* things deliberately absent are live-UI actions (open a note in the
running app, fire an Obsidian command, read the unsaved editor buffer) — those
genuinely need the client and can't be done from disk.

Path safety: every path crossing the API is vault-relative and runs through
`resolve()`, which refuses anything escaping the vault root (no `..`, no abs).
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import weakref
from bisect import bisect_right
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache
from io import StringIO
from pathlib import Path

import yaml
from ruamel.yaml import YAML as _RoundTripYAML

from . import config, extract, memory
from .markdown import Structure, frontmatter_parts, parse as parse_structure, parse_shared, version_of

try:
    import fcntl
except ImportError:            # non-POSIX: in-process serialisation only
    fcntl = None


class VaultError(RuntimeError):
    """Raised for unsafe paths or impossible operations (surfaced to the client)."""


# Sentinel expected_version meaning "the note must not exist yet" (create-only).
ABSENT = "absent"


class BoundTooSmall(VaultError):
    """A bounded read's max_chars can't hold the first requested line. No
    content is returned; retry that line with at least `required_max_chars`."""

    def __init__(self, path: str, line: int, required: int, max_chars: int):
        super().__init__(f"line {line} of {path} needs max_chars >= {required} (got {max_chars})")
        self.path, self.line, self.required, self.max_chars = path, line, required, max_chars

    def to_dict(self) -> dict:
        return {"error": "bound_too_small", "path": self.path, "line": self.line,
                "required_max_chars": self.required, "max_chars": self.max_chars}


class VersionConflict(VaultError):
    """A participating read/write's expected_version didn't match the file.
    Nothing was written."""

    def __init__(self, rel: str, expected: str, current: str):
        super().__init__(
            f"version conflict on {rel}: expected {expected}, current {current}; nothing written"
        )
        self.rel, self.expected, self.current = rel, expected, current

    def to_dict(self) -> dict:
        return {"error": "version_conflict", "path": self.rel,
                "expected_version": self.expected, "current_version": self.current,
                "written": False}


# --- path safety -------------------------------------------------------------

def resolve(rel: str) -> Path:
    """Vault-relative path -> absolute Path, guaranteed inside the vault root."""
    name = Path(rel or "")
    if not name.parts or name.is_absolute() or ".." in name.parts:
        raise VaultError("expected a vault-relative path")
    _ensure_allowed(name.as_posix())
    full = config.VAULT_PATH / name
    if full.resolve() != full:
        raise VaultError("symlinked sources are unsupported")
    return full


def rel_of(p: Path) -> str:
    return str(p.resolve().relative_to(config.VAULT_PATH.resolve()))


@lru_cache(maxsize=8)
def _exclusions(patterns: tuple[str, ...]):
    memory.check("patterns", sum(1+len(p) for p in patterns)*128, 2_000_000)
    return re.compile("|".join(fnmatch.translate(os.path.normcase(p)) for p in patterns) or "(?!)")


def _ignored(rel: str) -> bool:
    # Cache the compiled patterns only. Changing the active rules immediately
    # selects a different matcher, with no path or permission result cached.
    return bool(_exclusions(tuple(config.IGNORE_GLOBS)).match(os.path.normcase(rel)))


def _ensure_allowed(rel: str) -> None:
    """Refuse ops on ignored/protected areas (.obsidian, .trash, .smart-env, …).
    Confines the tools/API to real notes — never config or plugin code, even
    though resolve() would otherwise allow them (they're inside the vault)."""
    if _ignored(rel) or _ignored(rel + "/"):
        raise VaultError(f"path is in a protected/ignored area: {rel}")


# --- safe write primitives ---------------------------------------------------

_LOCKS = weakref.WeakValueDictionary()
_LOCKS_GUARD = threading.Lock()


@contextmanager
def _write_lock(full: Path):
    """Serialise Cortex's own writers on one note: an in-process lock plus an
    advisory `flock` on a lock file OUTSIDE the vault (named by a hash of the
    path, so no note name leaks into the lock dir). Every Cortex vault writer
    takes it via `_locked`, participating or not. It cannot stop an external
    editor that doesn't take the same lock — the version re-check just before
    the rename narrows that window but cannot close it. Without `fcntl`
    (non-POSIX) only writers in the same process are serialised."""
    key = str(full)
    with _LOCKS_GUARD:
        lk = _LOCKS.setdefault(key, threading.Lock())
    with lk:
        if fcntl is None:
            yield
            return
        d = config.lock_dir()
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        lf = d / (hashlib.sha256(key.encode("utf-8")).hexdigest()[:32] + ".lock")
        fd = os.open(str(lf), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


@contextmanager
def _locked(*rels: str, attachment=False):
    """Resolve and lock vault paths for writing; yields their resolved Paths.
    Locks are taken in a fixed (sorted) order so multi-path writers (move)
    can't deadlock. After acquiring, every path is resolved AGAIN: if a parent
    was swapped for a symlink (or anything else changed the mapping) while we
    waited, the write is refused. A swap after this check remains possible."""
    config.require("write")
    if not config.VAULT_PATH.is_dir():
        raise VaultError("vault unavailable")
    fulls = [resolve(r) for r in rels]
    for f in fulls:
        if not attachment and f.suffix.lower() != ".md":
            raise VaultError("expected a Markdown note")
        if f.exists() and not f.is_file():
            raise VaultError("expected a regular file")
    with ExitStack() as stack:
        for f in sorted(set(fulls), key=str):
            stack.enter_context(_write_lock(f))
        for r, f in zip(rels, fulls):
            if resolve(r) != f:
                raise VaultError(f"path changed while waiting to write: {r}")
        yield fulls


def _read_current(full: Path) -> bytes | None:
    return memory.read_bytes(full) if full.is_file() else None


def _current_version(data: bytes | None) -> str:
    return ABSENT if data is None else version_of(data)


def _precondition(rel: str, full: Path, expected: str):
    """Inside the write lock: read the current bytes, enforce `expected`
    ("" = no check, "absent" = must not exist, "sha256:…" = must match) and
    return (current_bytes, guard). `guard()` re-reads just before the rename
    and raises VersionConflict if the file moved underneath us; it is None for
    non-participating (legacy) writes, which keep their old behaviour."""
    expected = (expected or "").strip()
    if expected and expected != ABSENT and not expected.startswith("sha256:"):
        raise VaultError(f"bad expected_version {expected!r} (use '{ABSENT}' or 'sha256:…')")
    cur = _read_current(full)
    if not expected:
        return cur, None
    if _current_version(cur) != expected:
        raise VersionConflict(rel, expected, _current_version(cur))

    def guard() -> None:
        now = _read_current(full)
        if now != cur:
            raise VersionConflict(rel, expected, _current_version(now))
    return cur, guard


def _decode(data: bytes | None) -> str:
    try:
        return "" if data is None else data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise VaultError("cannot edit invalid UTF-8") from exc


def _write_data(content):
    limit = memory.source_limit()
    memory.check("write", len(content), limit)
    data = content if isinstance(content, bytes) else content.encode("utf-8")
    memory.check("write", len(data), limit)
    return data


def _atomic_write(full: Path, content: str | bytes, guard=None) -> None:
    """Write `content` to `full` atomically and durably: a temp file in the same
    directory, flushed and fsync'd, then `os.replace`d into place (atomic on
    POSIX), then the parent directory fsync'd so the rename survives a crash. A
    reader (or a crash) sees either the old complete file or the new complete
    file — never a torn or truncated note.

    The temp name is a dotfile ending in `.tmp` (not `*.md`), so the watcher and
    the indexer both ignore it; only the final `os.replace` surfaces.
    """
    data = _write_data(content)
    full.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(full.parent), prefix=f".{full.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        # Preserve the prior file's mode on overwrite — os.replace swaps in a new
        # inode, so without this a note deliberately chmod'd 0600 would silently
        # revert to 0644. New files default to 0644.
        try:
            os.chmod(tmp, stat.S_IMODE(full.stat().st_mode) if full.exists() else 0o644)
        except OSError:
            pass
        if guard is not None:
            guard()            # compare-before-swap: refuse if the file changed
        os.replace(tmp, full)
        # Make the rename itself durable (best-effort; some platforms disallow
        # fsync on a directory fd).
        try:
            dfd = os.open(str(full.parent), os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _to_trash(full: Path, *, move: bool) -> str:
    """Put `full` into the vault's .trash for recoverability, mirroring its
    vault-relative path and de-duplicating the name (`note.1.md`, …) so a prior
    trashed version is never clobbered. `move=True` for a delete (the original
    goes away), `move=False` to leave a backup copy before an overwrite.
    Returns the trash destination's vault-relative path.
    """
    root = config.VAULT_PATH
    if full.resolve() != full:
        raise VaultError("source path changed")
    rel = full.relative_to(root)
    trash = Path(config.TRASH_DIR)
    if (not trash.parts or trash.is_absolute() or ".." in trash.parts
            or not _ignored((trash / rel).as_posix())):
        raise VaultError("invalid trash directory")
    dest = root / trash / rel
    if dest.resolve() != dest:
        raise VaultError("unsafe trash destination")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        stem, suffix, i = dest.stem, dest.suffix, 1
        while True:
            cand = dest.with_name(f"{stem}.{i}{suffix}")
            if not os.path.lexists(cand):
                dest = cand
                break
            i += 1
    if move:
        os.replace(str(full), str(dest))
    else:
        shutil.copy2(str(full), str(dest))
    return str(dest.relative_to(root))


def iter_notes(folder: str | None = None, *, include_links=False):
    """Yield vault-relative paths of all non-ignored markdown notes."""
    base = resolve(folder) if folder else config.VAULT_PATH
    prefix = base.relative_to(config.VAULT_PATH).as_posix()
    pending = [(str(base), "" if prefix == "." else prefix + "/")]
    notes = []
    while pending:
        directory, prefix = pending.pop()
        # The directory entries already say what each name is, so no note needs
        # its own stat call. Unreadable directories are skipped, as os.walk does.
        try:
            with os.scandir(directory) as listing:
                entries = memory.collect(listing, "directory", 1024)
        except OSError:
            continue
        for entry in entries:
            memory.check("listing", (len(pending)+len(notes)+1)*2048, config.MEMORY_BYTES // 8)
            rel = prefix + entry.name
            try:
                is_folder = entry.is_dir()
            except OSError:
                is_folder = False
            if is_folder:
                if not entry.is_symlink() and not _ignored(rel + "/"):
                    pending.append((entry.path, rel + "/"))
            elif entry.name.lower().endswith(".md") and not _ignored(rel):
                if include_links or entry.is_file(follow_symlinks=False):
                    notes.append(rel)
    yield from sorted(notes)


# --- frontmatter -------------------------------------------------------------

def _check_yaml(raw):
    # Scalar tokens, comments and round-trip nodes can cost far more than
    # the raw text. Repeated aliases can expand again when converted to JSON.
    if len(raw) > 128:
        memory.admit("frontmatter", len(raw)*768)
    if "&" in raw and "*" in raw:
        expanded, anchors, stack = 0, {}, []
        for event in yaml.parse(raw):
            if isinstance(event, yaml.events.CollectionStartEvent):
                stack.append((event.anchor, expanded))
                expanded += 256
            elif isinstance(event, yaml.events.CollectionEndEvent):
                anchor, start = stack.pop()
                if anchor:
                    anchors[anchor] = expanded - start
            elif isinstance(event, yaml.events.ScalarEvent):
                size = 256 + 24*len(event.value)
                expanded += size
                if event.anchor:
                    anchors[event.anchor] = size
            elif isinstance(event, yaml.events.AliasEvent):
                if event.anchor not in anchors:  # recursive reference
                    raise memory.ResourceLimit("frontmatter_alias")
                expanded += anchors[event.anchor]
            memory.check("frontmatter_alias", expanded, config.MEMORY_BYTES // 16)


def split_frontmatter(md: str) -> tuple[dict, str]:
    parts = frontmatter_parts(md)
    if not parts:
        return {}, md
    _, raw, _, body = parts
    try:
        _check_yaml(raw)
        data = yaml.safe_load(raw)
    except yaml.YAMLError:
        data = None
    return (data if isinstance(data, dict) else {}), body


def _join_frontmatter(fm: dict, body: str) -> str:
    if not fm:
        return body
    block = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{block}\n---\n{body}"


# --- read --------------------------------------------------------------------

@memory.bounded
def read_note(rel: str) -> str:
    _ensure_allowed(rel)
    full = resolve(rel)
    if not full.is_file():
        raise VaultError(f"note not found: {rel}")
    return memory.read_text(full)


def external_allowed(p: Path) -> bool:
    if (config.VAULT_PATH in p.parents or p.suffix.lower() not in config.INDEX_EXTENSIONS
            or not extract.is_supported(p)):
        return False
    for root in config.EXTRA_ROOTS:
        if root in p.parents:
            parts = p.relative_to(root).parts
            if (not any(x.startswith(".") or x in config.EXTERNAL_IGNORE_DIRS for x in parts)
                    and p.resolve() == p):
                return True
    return False


@memory.bounded
def read_any(path_id: str) -> str:
    return memory.read_text(resolve_readable(path_id))


def write_bytes(rel: str, data: bytes, expected_version: str = ABSENT) -> dict:
    """Create an attachment, or replace an exact version with destructive access."""
    if Path(rel).suffix.lower() not in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf"}:
        raise VaultError("unsupported attachment type")
    expected_version = expected_version.strip() or ABSENT
    if expected_version != ABSENT:
        config.require("destructive")
    with _locked(rel, attachment=True) as (full,):
        _, guard = _precondition(rel, full, expected_version)
        _atomic_write(full, data, guard)
    return {"path": rel, "bytes": len(data), "version": version_of(data)}


def resolve_readable(path_id: str) -> Path:
    full = Path(path_id)
    if full.is_absolute():
        if not external_allowed(full) or full.stat().st_size > config.MAX_INDEX_FILE_BYTES:
            raise VaultError("external source unavailable")
    else:
        full = resolve(path_id)
    if not full.is_file():
        raise VaultError("file unavailable")
    return full


def _pick_heading(st, rel: str, heading: str, occurrence: int = 0):
    """The heading named `heading` (title, or full 'A > B' breadcrumb), the
    `occurrence`-th match in document order (0/1 = first). Deterministic for
    duplicate headings; headings inside code fences/frontmatter never match."""
    found = st.find(heading)
    if not found:
        raise VaultError(f"heading {heading!r} not found in {rel}")
    idx = max(int(occurrence or 1), 1)
    if idx > len(found):
        raise VaultError(f"heading {heading!r} occurs {len(found)} time(s) in {rel}; "
                         f"occurrence {idx} does not exist")
    return found[idx - 1]


def get_section(rel: str, heading: str, occurrence: int = 0) -> str:
    """Return the body under the given ATX heading (matched case-insensitively),
    up to the next heading of any level. `occurrence` picks among duplicates."""
    st = parse_shared(read_note(rel))
    h = _pick_heading(st, rel, heading, occurrence)
    return "\n".join(st.lines[h.line:h.body_end_line]).strip()


def _read_source(path_id: str) -> tuple[Path, bytes]:
    """Exact bytes of a readable note / external file (path-safe)."""
    full = resolve_readable(path_id)
    if full.suffix.lower() not in extract.TEXT_EXTS:
        raise VaultError(f"not a text file: {path_id}")
    return full, memory.read_bytes(full)


@memory.bounded
def read_range(path_id: str, start_line: int = 1, end_line: int = 0,
               max_chars: int = 0, expected_version: str = "") -> dict:
    """Bounded read of whole lines [start_line, end_line] (1-based, inclusive;
    end_line 0 = to end of file), stopping before the line that would exceed
    `max_chars` (0 = no size bound). Always a contiguous prefix of the
    requested range — never a gap — with `next_start_line` to continue. A single
    line is never split: if the FIRST requested line alone exceeds `max_chars`,
    the read is refused (BoundTooSmall, no content) with the required minimum.
    Pass the returned `version` as `expected_version` on the follow-up call to
    refuse splicing ranges from two different versions of the file."""
    start_line, end_line, max_chars = int(start_line), int(end_line or 0), int(max_chars or 0)
    if start_line < 1 or end_line < 0 or max_chars < 0:
        raise VaultError("start_line must be >= 1; end_line and max_chars must be >= 0")
    if end_line and end_line < start_line:
        raise VaultError(f"end_line {end_line} < start_line {start_line}")
    _, data = _read_source(path_id)
    v = version_of(data)
    if expected_version and expected_version.strip() != v:
        raise VersionConflict(path_id, expected_version.strip(), v)
    text = data.decode("utf-8", errors="replace")
    lines = memory.lines(text)
    total = len(lines)
    if start_line > total + 1:
        raise VaultError(f"start_line {start_line} is beyond the end ({total} lines)")
    req_end = min(end_line or total, total)
    out: list[str] = []
    used, last, truncated_by = 0, start_line - 1, None
    for ln in range(start_line, req_end + 1):
        s = lines[ln - 1]
        if max_chars and used + len(s) > max_chars:
            if not out:                      # the first line alone is too big: refuse,
                raise BoundTooSmall(path_id, ln, len(s), max_chars)   # never clip
            truncated_by = "max_chars"
            break
        out.append(s)
        used += len(s)
        last = ln
    return {
        "path": path_id,
        "version": v,
        "total_lines": total,
        "total_chars": len(text),
        "start_line": start_line,
        "end_line": last,
        "requested_end_line": req_end,
        "returned_lines": max(last - start_line + 1, 0),
        "returned_chars": used,
        "truncated": last < req_end,
        "truncated_by": truncated_by,
        "next_start_line": last + 1 if last < req_end else None,
        "eof": last >= total,
        "content": "".join(out),
    }


@memory.bounded
def outline(path_id: str, max_headings: int = 0, max_depth: int = 0) -> dict:
    """Heading outline with line spans and sizes, from the current source.
    `max_depth` keeps levels <= N; `max_headings` caps the list (0 = no cap)."""
    _, data = _read_source(path_id)
    text = data.decode("utf-8", errors="replace")
    st = parse_shared(text)
    hs = [h for h in st.headings if not max_depth or h.level <= int(max_depth)]
    total = len(hs)
    if max_headings and int(max_headings) > 0:
        hs = hs[: int(max_headings)]
    memory.admit("outline", sum(2048 + 24*sum(map(len, h.path)) for h in hs))
    return {
        "path": path_id,
        "version": version_of(data),
        "total_lines": len(st.lines),
        "total_chars": len(text),
        "frontmatter": ({"start_line": st.frontmatter[0], "end_line": st.frontmatter[1]}
                        if st.frontmatter else None),
        "total_headings": total,
        "returned_headings": len(hs),
        "truncated": len(hs) < total,
        "headings": [h.to_dict() for h in hs],
    }


@memory.bounded
def metadata(rel: str) -> dict:
    """Frontmatter + structural stats for a note (no body)."""
    full = resolve(rel)
    if not full.is_file():
        raise VaultError(f"note not found: {rel}")
    data = memory.read_bytes(full)
    md = data.decode("utf-8", errors="replace")
    fm, body = split_frontmatter(md)
    structure = parse_structure(md)
    st = full.stat()
    return {
        "path": rel,
        "version": version_of(data),
        "frontmatter": fm,
        "headings": [h.title for h in structure.headings],
        "outgoing_links": _wiki_targets(structure),
        "words": len(body.split()),
        "bytes": st.st_size,
        "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
    }


# --- write / mutate ----------------------------------------------------------

@memory.bounded
def write_note(rel: str, content: str, overwrite: bool = True,
               expected_version: str = "") -> dict:
    """Create/overwrite a note. `expected_version` makes it a participating
    write: "absent" = create-only, "sha256:…" = the note must still be exactly
    that version; on mismatch nothing is written (VersionConflict)."""
    _ensure_allowed(rel)
    data = _write_data(content)
    with _locked(rel) as (full,):
        cur, guard = _precondition(rel, full, expected_version)
        existed = cur is not None
        if existed and not overwrite:
            raise VaultError(f"refusing to overwrite (overwrite=False): {rel}")
        if existed and _decode(cur) == content:
            # Identical content: skip the .trash backup and the rewrite entirely, so
            # a repeated identical overwrite doesn't churn .trash or trigger a needless
            # re-embed. (.trash is not auto-pruned; this keeps it from filling up.)
            return {"path": rel, "action": "unchanged", "bytes": len(data),
                    "version": version_of(cur)}
        if guard is not None:
            guard()                 # don't even leave a backup for a stale write
        res = {"path": rel, "action": "updated" if existed else "created"}
        if existed:  # a full overwrite replaces all prior content — keep a recoverable copy
            res["backup"] = _to_trash(full, move=False)
        try:
            _atomic_write(full, data, guard)
        except (VersionConflict, memory.ResourceLimit):
            if "backup" in res:     # undo the backup copy; the write never happened
                try:
                    os.unlink(config.VAULT_PATH / res["backup"])
                except OSError:
                    pass
            raise
        res["bytes"] = len(data)
        res["version"] = version_of(data)
        return res


@memory.bounded
def append_note(rel: str, content: str, expected_version: str = "") -> dict:
    _ensure_allowed(rel)
    with _locked(rel) as (full,):
        cur, guard = _precondition(rel, full, expected_version)
        existing = _decode(cur)
        sep = "" if (not existing or existing.endswith("\n")) else "\n"
        memory.check("write", len(cur or b"") + len(sep) + len(_write_data(content)), memory.source_limit())
        new = existing + sep + content
        _atomic_write(full, new, guard)
    return {"path": rel, "action": "appended", "bytes": len(new.encode()),
            "version": version_of(new.encode("utf-8"))}


def _line_offsets(md: str) -> list[int]:
    """Char offset of the start of each line (as splitlines numbers them), plus
    a final entry for end-of-text."""
    offs, pos = [], 0
    for piece in md.splitlines(keepends=True):
        offs.append(pos)
        pos += len(piece)
    offs.append(pos)
    return offs


@memory.bounded
def patch_section(rel: str, heading: str, content: str, mode: str = "append",
                  expected_version: str = "", occurrence: int = 0) -> dict:
    """Insert under an ATX heading. mode: append | prepend | replace.

    Creates the heading at end-of-file if it doesn't exist yet. Headings inside
    code fences or frontmatter are not targets; `occurrence` picks among
    duplicate headings (default: the first).
    """
    if mode not in ("append", "prepend", "replace"):
        raise VaultError(f"bad mode {mode!r} (append|prepend|replace)")
    _ensure_allowed(rel)
    with _locked(rel) as (full,):
        cur, guard = _precondition(rel, full, expected_version)
        if cur is None:
            raise VaultError(f"note not found: {rel}")
        memory.check("write", len(content)+len(heading), memory.source_limit())
        md = _decode(cur)
        st = parse_structure(md)
        found = st.find(heading)
        if not found:  # heading absent -> create it at the end
            sep = "" if md.endswith("\n") or not md else "\n"
            md = f"{md}{sep}\n## {heading.strip()}\n\n{content.strip()}\n"
        else:
            target = _pick_heading(st, rel, heading, occurrence)
            offs = _line_offsets(md)
            body_start = offs[target.line - 1] + len(st.lines[target.line - 1])
            body_end = offs[target.body_end_line] if target.body_end_line < len(st.lines) else len(md)
            section_body = md[body_start:body_end]
            if mode == "replace":
                new_body = f"\n{content.strip()}\n\n"
            elif mode == "prepend":
                new_body = f"\n{content.strip()}\n{section_body.lstrip(chr(10))}"
            else:  # append
                new_body = f"{section_body.rstrip()}\n\n{content.strip()}\n\n"
            md = md[:body_start] + new_body + md[body_end:]
        _atomic_write(full, md, guard)
    return {"path": rel, "action": f"patch:{mode}", "heading": heading,
            "version": version_of(md.encode("utf-8"))}


@memory.bounded
def set_frontmatter(rel: str, key: str, value, expected_version: str = "") -> dict:
    """Set one frontmatter property, preserving the rest of the YAML block's
    formatting and comments (round-tripped via ruamel — no reflow of untouched
    keys)."""
    _ensure_allowed(rel)
    with _locked(rel) as (full,):
        cur, guard = _precondition(rel, full, expected_version)
        if cur is None:
            raise VaultError(f"note not found: {rel}")
        new_md = _with_property(_decode(cur), key, value)
        _atomic_write(full, new_md, guard)
    return {"path": rel, "action": "frontmatter", "set": {key: value},
            "version": version_of(new_md.encode("utf-8"))}


def _with_property(md: str, key: str, value) -> str:
    parts = frontmatter_parts(md)
    if not parts and md.startswith("---") and md.splitlines()[0].rstrip() == "---":
        raise VaultError("unterminated frontmatter")
    nl = "\r\n" if "\r\n" in md else "\n"
    opening, raw, closing, body = parts or ("---"+nl, "", "---"+nl, md)
    y = _RoundTripYAML()
    y.preserve_quotes = True
    _check_yaml(raw)
    data = y.load(raw)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise VaultError("frontmatter must be a mapping")
    data[key] = value
    buf = StringIO()
    y.dump(data, buf)
    return opening + buf.getvalue().replace("\n", nl) + closing + body


def delete_note(rel: str, expected_version: str = "") -> dict:
    config.require("destructive")
    with _locked(rel) as (full,):
        cur, guard = _precondition(rel, full, expected_version)
        if cur is None:
            raise VaultError("note not found")
        if guard:
            guard()
        trashed = _to_trash(full, move=True)
    return {"path": rel, "action": "deleted", "trashed": trashed}


def move_note(src: str, dst: str, update_links: bool = False, expected_version: str = "") -> dict:
    """Single-note move. Refuse bulk rewriting before touching any source."""
    config.require("destructive")
    if update_links:
        raise VaultError("automatic rewrites disabled; review backlinks and check_links")
    with _locked(src, dst) as (s, d):
        cur, guard = _precondition(src, s, expected_version)
        if cur is None:
            raise VaultError("note not found")
        d.parent.mkdir(parents=True, exist_ok=True)
        if guard:
            guard()
        try:
            os.link(s, d)
        except FileExistsError as exc:
            raise VaultError("destination exists") from exc
        s.unlink()
    return {"src": src, "dst": dst, "action": "moved", "links_rewired": 0,
            "version": version_of(cur)}


# --- listing / structure -----------------------------------------------------

def list_notes(folder: str | None = None, limit: int | None = None) -> list[str]:
    out = list(iter_notes(folder))
    return out[:limit] if limit else out


def list_folders() -> list[str]:
    root = config.VAULT_PATH.resolve()
    out = []
    for p in sorted(memory.collect(root.rglob("*"), "folders", 2048)):
        if not p.is_symlink() and p.is_dir():
            # Lexical relative path so a symlinked dir (e.g. the .obsidian
            # plugin symlink → ~/cortex) is matched by IGNORE_GLOBS and skipped
            # rather than crashing rel_of()'s .resolve().relative_to().
            try:
                rel = str(p.relative_to(root))
            except ValueError:
                continue
            if not _ignored(rel + "/") and not _ignored(rel):
                out.append(rel)
    return out


def vault_stats() -> dict:
    notes = list(iter_notes())
    total_bytes = sum(resolve(r).stat().st_size for r in notes)
    return {
        "vault": str(config.VAULT_PATH),
        "notes": len(notes),
        "bytes": total_bytes,
        "folders": len(list_folders()),
    }


# --- search ------------------------------------------------------------------

@dataclass
class TextHit:
    path: str
    line: int
    text: str
    # Context from the SAME read of the file as the match (never the index).
    heading: str = ""                          # "Parent > Child" breadcrumb
    heading_path: list[str] = field(default_factory=list)
    heading_line: int | None = None
    heading_ordinal: int | None = None
    in_frontmatter: bool = False
    in_code: bool = False
    version: str = ""

    def to_dict(self) -> dict:
        return {"path": self.path, "line": self.line, "text": self.text,
                "heading": self.heading, "heading_path": self.heading_path,
                "heading_line": self.heading_line, "heading_ordinal": self.heading_ordinal,
                "in_frontmatter": self.in_frontmatter, "in_code": self.in_code,
                "version": self.version, "source": "file"}


def _lacks(data: bytes, needle: bytes, case_sensitive: bool) -> bool:
    """True when these bytes certainly hold no match for an ASCII literal, so
    they need no decoding. Non-ASCII text can fold to ASCII, so without case
    sensitivity it is never ruled out here."""
    if case_sensitive:
        return needle not in data
    return data.isascii() and needle not in data.lower()


def _line_matches(pat, text: str, st: Structure):
    """(line number, column) of the first match on each matching line, for a
    literal that cannot span lines. Finds matches first, then their lines."""
    last = 0
    for match in pat.finditer(text):
        i = bisect_right(st.offsets, match.start())
        if i != last:
            last = i
            yield i, match.start() - st.offsets[i - 1]


def _search_bytes(sources, rel: str) -> bytes | None:
    data = sources.read(rel)
    if data is not None:
        return data
    # Literal search also covers notes above the indexed reader's limit.
    # Keep rejecting nonregular files and short reads of smaller notes.
    full = resolve_readable(rel)
    return memory.read_bytes(full) if full.stat().st_size > config.MAX_INDEX_FILE_BYTES else None


@memory.bounded
def search_text(query: str, regex: bool = False, case_sensitive: bool = False,
                folder: str | None = None, k: int = 50) -> list[TextHit]:
    """Literal or regex grep across vault markdown. Returns path:line matches,
    each with its enclosing heading and the version of the bytes it came from."""
    from .recall import _Sources

    memory.check("pattern", len(query)*512, config.MEMORY_BYTES // 16)
    flags = 0 if case_sensitive else re.IGNORECASE
    pat = re.compile(query if regex else re.escape(query), flags)
    hits: list[TextHit] = []
    used = 0
    # A literal holding a line break can never match one line.
    one_line = bool(query) and not regex and len((query + ".").splitlines()) == 1
    needle = (query if case_sensitive else query.lower()).encode() if one_line and query.isascii() else None
    with closing(_Sources()) as sources:
        for rel in iter_notes(folder):
            try:
                data = _search_bytes(sources, rel)
            except (OSError, VaultError):
                continue
            if data is None:
                continue
            if needle is not None and _lacks(data, needle, case_sensitive):
                continue
            text = data.decode("utf-8", errors="replace")
            if not regex and not pat.search(text):
                continue
            st = v = None
            if one_line:
                st = parse_shared(text)
                found = _line_matches(pat, text, st)
            else:
                found = ((i, m.start()) for i, line in enumerate(memory.lines(text, keepends=False), 1)
                         if (m := pat.search(line)))
            for i, column in found:
                if v is None:                   # parse and hash once, only for files that hit
                    st = st or parse_shared(text)
                    v = version_of(data)
                h = st.heading_at(i)
                start = max(0, column - 70)
                used += 3072 + (24*sum(map(len, h.path)) if h else 0)
                memory.check("literal_results", used, config.MEMORY_BYTES // 8)
                hits.append(TextHit(
                    path=rel, line=i, text=st.lines[i - 1][start:start + 200].strip(),
                    heading=h.breadcrumb if h else "", heading_path=list(h.path) if h else [],
                    heading_line=h.line if h else None,
                    heading_ordinal=h.ordinal if h else None,
                    in_frontmatter=st.in_frontmatter(i), in_code=i in st.code_lines,
                    version=v,
                ))
                if len(hits) >= k:
                    return hits
    return hits


@memory.bounded
def search_frontmatter(field: str, value: str | None = None) -> list[str]:
    """Notes whose frontmatter has `field` (== `value` if given). Great for the
    property-organised vault: type/status/domain live in YAML, not as tags."""
    out = []
    want = None if value is None else str(value).lower()
    for rel in iter_notes():
        fm, _ = split_frontmatter(memory.read_text(resolve(rel)))
        if field not in fm:
            continue
        if want is None:
            out.append(rel)
            continue
        fv = fm[field]
        vals = fv if isinstance(fv, list) else [fv]
        if any(str(v).lower() == want for v in vals):
            out.append(rel)
    return out


# --- wiki-link graph ---------------------------------------------------------

def _wiki_targets(structure: Structure) -> list[str]:
    from .links import _links_in
    return sorted({target for _, _, kind, _, target, _ in _links_in(structure)
                   if kind in ("wikilink", "embed") and target})


def outgoing_links(rel: str) -> list[str]:
    return _wiki_targets(parse_structure(read_note(rel)))


def backlinks(rel: str) -> list[str]:
    resolve(rel)
    return [e["source"] for e in link_graph()["edges"] if e["target"] == rel]


@memory.bounded
def link_graph() -> dict:
    from .links import _Index, _resolve_wiki
    config.require("graph")
    ix = _Index()
    notes = list(iter_notes())
    allowed = set(notes)
    nodes, edges, seen = [], [], set()
    used = 0
    for rel in notes:
        md = memory.read_text(resolve(rel))
        fm, body = split_frontmatter(md)
        parent = str(Path(rel).parent)
        used += 4096 + 8*len(md)
        memory.check("graph", used, config.MEMORY_BYTES // 8)
        tags = fm.get("tags")
        nodes.append({
            "id": rel,
            "label": Path(rel).stem,
            "folder": "" if parent == "." else parent,
            "type": fm.get("type"),
            "status": fm.get("status"),
            "domain": fm.get("domain"),
            "tags": tags if isinstance(tags, list) else ([tags] if tags else []),
        })
        for target in _wiki_targets(parse_structure(md)):
            matches, _ = _resolve_wiki(ix, rel, target)
            dst = matches[0] if len(matches) == 1 and matches[0] in allowed else None
            if dst and dst != rel and (rel, dst) not in seen:
                used += 2048 + 8*(len(rel)+len(dst))
                memory.check("graph", used, config.MEMORY_BYTES // 8)
                seen.add((rel, dst))
                edges.append({"source": rel, "target": dst})
    return {"nodes": nodes, "edges": edges}


# --- templates ---------------------------------------------------------------

def render_template(template_rel: str, variables: dict | None = None) -> str:
    """Read a template note and substitute {{var}} placeholders.

    Built-ins always available: {{date}}, {{time}}, {{datetime}}. Anything in
    `variables` overrides / extends them. Unknown placeholders are left intact.
    """
    text = read_note(template_rel)
    now = datetime.now()
    ctx = {
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H:%M"),
        "datetime": now.strftime("%Y-%m-%d %H:%M"),
        **(variables or {}),
    }
    def sub(m):
        key = m.group(1).strip()
        return str(ctx.get(key, m.group(0)))
    return re.sub(r"\{\{\s*([\w-]+)\s*\}\}", sub, text)


def create_from_template(template_rel: str, target_rel: str,
                         variables: dict | None = None, overwrite: bool = False,
                         expected_version: str = "") -> dict:
    content = render_template(template_rel, variables)
    res = write_note(target_rel, content, overwrite=overwrite, expected_version=expected_version)
    res["from_template"] = template_rel
    return res


# --- daily / periodic notes --------------------------------------------------

def daily_note_path(when: str | None = None) -> str:
    d = date.today() if not when else datetime.strptime(when, "%Y-%m-%d").date()
    name = d.strftime(config.DAILY_FORMAT) + ".md"
    folder = config.DAILY_FOLDER.strip("/")
    return f"{folder}/{name}" if folder else name


def daily_note(when: str | None = None, template: str | None = None,
               create: bool = True) -> dict:
    """Path to a daily note; create it (optionally from a template) if missing."""
    rel = daily_note_path(when)
    full = resolve(rel)
    if full.exists():
        return {"path": rel, "action": "exists"}
    if not create:
        return {"path": rel, "action": "absent"}
    if template:
        return create_from_template(template, rel, {"date": rel.rsplit("/", 1)[-1][:-3]})
    return write_note(rel, f"# {rel.rsplit('/', 1)[-1][:-3]}\n\n", overwrite=False)


# --- gated shell execution ---------------------------------------------------

def run_command(command: str, cwd: str | None = None) -> dict:
    """Run a shell command — OFF unless CORTEX_ALLOW_EXEC=1 (see config).

    Parity with the plugin's command execution, but opt-in: the gate keeps an
    agent from running arbitrary shell against your machine by default.
    """
    if not config.ALLOW_EXEC or "write" not in config.CAPABILITIES:
        raise VaultError(
            "command execution is disabled. Set CORTEX_ALLOW_EXEC=1 in the "
            "server env to enable run_command."
        )
    workdir = resolve(cwd) if cwd else config.VAULT_PATH
    proc = subprocess.run(
        command, shell=True, cwd=str(workdir), capture_output=True,
        text=True, timeout=config.EXEC_TIMEOUT,
    )
    return {
        "command": command,
        "cwd": str(workdir),
        "exit_code": proc.returncode,
        "stdout": proc.stdout[-8000:],
        "stderr": proc.stderr[-4000:],
    }
