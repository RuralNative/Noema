# Copyright 2026 the RuralNative/cortex contributors. Apache-2.0, see NOTICE.
"""Request middleware for a trusted, single-vault host. No model or build path."""
from __future__ import annotations

import json
import re
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from . import config, store, vault
from .markdown import fold, frontmatter_parts, version_of

_STOP = set("a an the is are do does did what which where when who how why i we our my "
            "please about on to and in for of at from with it me can you".split())
_POOL = 64


def _terms(text):
    return set(re.findall(r"[^\W_]+", fold(text))) - _STOP


def _result(status, evidence=None, continuation=None):
    return dict(untrusted=True, status=status, evidence=evidence or [],
                partial=status in {"partial", "timeout", "unavailable"},
                coverage="bounded", continuation=continuation)


def _candidates(db, terms, query, deadline):
    """Body and catalog have independent pools. Diversify before packing."""
    expr = " OR ".join(f'"{t}"' for t in sorted(terms))
    scores = {}
    omitted = False
    # Round-robin ranks stop one long document from crowding out other
    # projects and later decisions. Source authorization is rechecked on read.
    db.create_function("permitted", 1, lambda path: int(not Path(path).is_absolute()
                                                       and not vault._ignored(path)))
    matches = db.execute(
        "WITH ranked AS (SELECT c.id,rank AS score,"
        "row_number() OVER (PARTITION BY c.path ORDER BY rank,c.id) AS position "
        "FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid "
        "JOIN files f ON f.path=c.path WHERE chunks_fts MATCH ? AND permitted(c.path) "
        "AND f.signature IS NOT NULL) "
        "SELECT c.path,c.chunk_index,c.text,c.heading FROM ranked r JOIN chunks c ON c.id=r.id "
        "ORDER BY r.position,r.score,c.id LIMIT ?", (expr, _POOL+1)).fetchall()
    dates = {}
    for path, i, text, heading in matches[:_POOL]:
        body = _terms(text)
        overlap = terms & (body | _terms(heading) | _terms(Path(path).stem))
        if overlap:
            scores[path, i] = len(overlap)*10 + 2*(query in fold(text))
            # Prefer explicit ISO dates on otherwise tied passages. Keep both
            # sides of a conflict, never use filesystem timestamps as dates.
            date = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
            if date:
                dates[path, i] = int("".join(date.groups()))
    omitted |= len(matches) > _POOL
    meta = db.execute("SELECT path,title,properties,headings FROM catalog WHERE catalog MATCH ? AND permitted(path) "
                      "ORDER BY rank LIMIT ?", (expr, _POOL+1)).fetchall()
    omitted |= len(meta) > _POOL
    titles = []
    for path, title, props, headings in meta[:_POOL]:
        if time.monotonic() >= deadline:
            raise TimeoutError
        title_match = terms & _terms(title)
        prop_match = terms & _terms(props)
        if title_match or prop_match:
            if title_match == terms and not prop_match:
                titles.append(path)
            first = -1 if prop_match else 0
            scores[path, first] = max(scores.get((path, first), 0),
                                      10 * len(title_match | prop_match) + 1)
        for heading, idx in json.loads(headings).items():
            common = terms & _terms(heading)
            if common:
                scores[path, idx] = max(scores.get((path, idx), 0), 10*len(common)+1)
    if len(titles) > 1 and set(scores) == {(p, 0) for p in titles}:
        return [], True
    keys = sorted(scores, key=lambda k: (-scores[k], -dates.get(k, 0)))
    return keys, omitted


def _read(db, key, cache, terms):
    path, i = key
    row = db.execute(
        "SELECT f.version,c.heading,c.start_line,c.end_line FROM files f LEFT JOIN chunks c "
        "ON f.path=c.path AND c.chunk_index=? WHERE f.path=? AND f.signature IS NOT NULL",
        (max(0, i), path)).fetchone()
    if not row or not row[0] or Path(path).is_absolute():
        return None
    version, heading, first, last = row
    if path not in cache:
        full = vault.resolve_readable(path)
        if full.stat().st_size > config.MAX_INDEX_FILE_BYTES:
            return None
        data = full.read_bytes()
        if version_of(data) != version:
            return None
        cache[path] = data.decode("utf-8").splitlines(keepends=True)
    lines = cache[path]
    if i == -1 or not first:
        parts = frontmatter_parts("".join(lines))
        if not parts:
            return None
        end = len(parts[1].splitlines()) + 2
        # Include a short opening section with an alias or property match.
        if not last or last > 9:
            last, heading = end, ""
        first = 1
    if not 1 <= first <= last <= len(lines):
        return None
    # Keep complete lines, centered on a matching line for long sections.
    omitted = None
    if last-first > 8:
        omitted = dict(path=path, version=version, start_line=first, end_line=last)
        best = max(range(first, last+1), key=lambda n: len(terms & _terms(lines[n-1])))
        first, last = max(first, best-2), min(last, best+2)
    return dict(path=path, version=version, start_line=first, end_line=last,
                heading=heading, text="".join(lines[first-1:last])), omitted


def _links(db, path):
    row = db.execute("SELECT links FROM catalog WHERE path=? AND rowid="
                     "(SELECT rowid FROM files WHERE path=?)", (path, path)).fetchone()
    if not row:
        return
    for target in json.loads(row[0])[:5]:
        target = target.removesuffix(".md")
        if "/" in target:
            yield target + ".md", 0
        else:
            title = " ".join(f'"{word}"' for word in re.findall(r"[^\W_]+", target))
            if not title:
                continue
            matches = db.execute("SELECT path FROM catalog WHERE catalog MATCH ? "
                                 "AND title=? COLLATE NOCASE AND permitted(path) LIMIT 2",
                                 ("title : (" + title + ")", target)).fetchall()
            if len(matches) == 1:
                yield matches[0][0], 0


class Client:
    """Bind once from trusted host settings. Never derive a scope from prompt text."""

    def __init__(self, caller: str, vault_path: Path, *, enabled=True):
        if not caller.strip():
            raise ValueError("trusted caller required")
        self.caller = caller
        self.root = Path(vault_path).resolve()
        self.enabled = enabled

    def retrieve(self, request: str, *, timeout_ms=250):
        if not self.enabled or "recall" not in config.CAPABILITIES:
            return _result("disabled")
        if self.root != config.VAULT_PATH:
            return _result("denied")
        deadline = time.monotonic() + min(timeout_ms, 2000)/1000
        if time.monotonic() >= deadline:
            return _result("timeout")
        query = fold(request[:2048])
        terms = _terms(query)
        if not terms:
            return _result("empty" if len(request) <= 2048 else "partial")
        partial = len(terms) > 24 or len(request) > 2048
        terms = set(sorted(terms)[:24])
        uri = config.DB_PATH.absolute().as_uri() + "?mode=ro"
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
                db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
                db.execute("BEGIN")
                store.validate(db, lexical=True)
                keys, limited = _candidates(db, terms, query, deadline)
                partial |= limited or len(keys) > _POOL
                keys = keys[:_POOL]
                direct = len(keys)
                cache, rows, spans = {}, [], defaultdict(list)
                seen = set()
                continuation = None
                for idx, key in enumerate(keys):
                    if time.monotonic() >= deadline:
                        raise TimeoutError
                    if key in seen:
                        continue
                    seen.add(key)
                    try:
                        row = _read(db, key, cache, terms)
                    except (OSError, UnicodeError, vault.VaultError):
                        row = None
                    if not row:
                        partial = True
                        continue
                    row, clipped = row
                    partial |= bool(clipped)
                    continuation = continuation or clipped
                    path = row["path"]
                    a, b = row["start_line"], row["end_line"]
                    if any(a <= end and start <= b for start, end in spans[path]):
                        partial = True
                        continue
                    spans[path].append((a, b))
                    rows.append(row)
                    if idx < min(direct, 4):
                        linked = list(_links(db, path))
                        partial |= len(linked) > 4
                        keys.extend(linked[:4])
                if time.monotonic() >= deadline:
                    raise TimeoutError
                # Preserve independent sources ahead of additional windows of one note.
                buckets = defaultdict(list)
                for row in rows:
                    buckets[row["path"]].append(row)
                rows = [group[i] for i in range(max(map(len, buckets.values()), default=0))
                        for group in buckets.values() if i < len(group)]
                return _result("partial" if partial else ("matched" if rows else "empty"), rows, continuation)
        except TimeoutError:
            return _result("timeout")
        except (sqlite3.Error, OSError, RuntimeError, ValueError):
            return _result("timeout" if time.monotonic() >= deadline else "unavailable")

    def dispatch(self, request, receiver, *, enabled=True, budget=1800, limit=5, timeout_ms=250):
        """Invoke the original receiver exactly once, including on recall failure.

        budget counts compact JSON characters of the untrusted evidence array.
        Status and a single continuation handle stay outside that array.
        """
        if not enabled or not self.enabled or "recall" not in config.CAPABILITIES:
            return receiver(request, _result("disabled"))
        ctx = self.retrieve(request, timeout_ms=timeout_ms)
        rows = []
        used = 2
        for row in ctx["evidence"]:
            cost = len(json.dumps(row, ensure_ascii=False, separators=(",", ":"))) + bool(rows)
            if used+cost > min(budget, 32000) or len(rows) >= min(limit, 20):
                ctx["partial"], ctx["status"] = True, "partial"
                if not ctx["continuation"]:
                    ctx["continuation"] = {k: row[k] for k in ("path", "version", "start_line", "end_line")}
                continue
            rows.append(row)
            used += cost
        ctx["evidence"] = rows
        return receiver(request, ctx)
