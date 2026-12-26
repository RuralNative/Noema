# Copyright 2026 the RuralNative/cortex contributors. Apache-2.0, see NOTICE.
"""Request middleware for a trusted, single-vault host. No model or build path."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
import time
from collections import defaultdict
from contextlib import closing
from datetime import date
from pathlib import Path

from . import config, markdown, memory, store, vault
from .markdown import fold, frontmatter_parts, version_of

_STOP = set("a an the is are do does did what which where when who how why i we our my "
            "please about on to and in for of at from with it me can you".split())
_POOL = 64
_WORD = re.compile(r"[^\W_]+")
_STAMP = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_KEY = re.compile(r"\w+(?:[./-]\w+)*")
_FENCE = re.compile(r"(?m)^ {0,3}(?:```|~~~)")


def _terms(text):
    return set(_WORD.findall(fold(text))) - _STOP


def _result(status, evidence=None, continuation=None, *, reason=None):
    result = dict(untrusted=True, status=status, evidence=evidence or [],
                  partial=status in {"partial", "timeout", "unavailable"},
                  coverage="bounded", continuation=continuation)
    if reason:
        result["reason"] = reason
    return result


def _candidates(db, terms, query, deadline, ranges=None):
    """Body and catalog have independent pools. Diversify before packing."""
    expr = " OR ".join(f'"{t}"' for t in sorted(terms))
    scores = {}
    # Round-robin ranks stop one long document from crowding out other
    # projects and later decisions. Source authorization is rechecked on read.
    # Consecutive FTS hits often belong to one file. Reuse only the last
    # lexical path check on this request's connection, never a source read.
    # Keep exclusions ahead of the relevance sort even for dense matches.
    previous = None
    allowed = 0

    def permitted(path):
        nonlocal previous, allowed
        key = path, tuple(config.IGNORE_GLOBS)
        if key != previous:
            allowed = int(not os.path.isabs(path) and not vault._ignored(path))
            previous = key
        return allowed

    db.create_function("permitted", 1, permitted)
    # Stream authorized IDs in relevance order. Within a round the first
    # hit of each path keeps that order, then the second, and so on. Once
    # round zero fills, later hits cannot enter the pool or its overflow.
    cursor = db.execute(
        "SELECT c.path,c.id FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid "
        "JOIN files f ON f.path=c.path WHERE chunks_fts MATCH ? AND permitted(c.path) "
        "AND f.signature IS NOT NULL ORDER BY rank,c.id", (expr,))
    rounds = defaultdict(list)
    positions = defaultdict(int)
    for path, ident in cursor:
        if time.monotonic() >= deadline:
            cursor.close()
            raise TimeoutError
        position = positions[path]
        if position <= _POOL:
            rounds[position].append(ident)
            positions[path] += 1
            if len(rounds[0]) > _POOL:
                break
    cursor.close()
    # Rounds are created in increasing position order. Bound both the
    # parameter list and the number of chunk bodies materialized.
    ids = []
    for group in rounds.values():
        ids.extend(group[:_POOL+1-len(ids)])
        if len(ids) > _POOL:
            break
    matches = []
    omitted = len(ids) > _POOL
    if ids:
        ids = ids[:_POOL]
        placeholders = ",".join("?" for _ in ids)
        rows = db.execute(
            "SELECT c.id,c.path,c.chunk_index,c.text,c.heading,f.version,c.start_line,c.end_line "
            "FROM chunks c JOIN files f ON f.path=c.path WHERE c.id IN (" + placeholders + ")", ids)
        by_id = {row[0]: row[1:] for row in rows}
        matches = [by_id[ident] for ident in ids]
    dates = {}
    for path, i, text, heading, version, start, end in matches:
        if ranges is not None:
            ranges[path, i] = version, heading, start, end
        normalized = fold(text)
        body = set(_WORD.findall(normalized)) - _STOP
        overlap = terms & (body | _terms(heading) | _terms(Path(path).stem))
        if overlap:
            scores[path, i] = len(overlap)*10 + 2*(query in normalized)
            # Prefer explicit ISO dates on otherwise tied passages. Keep both
            # sides of a conflict, never use filesystem timestamps as dates.
            date = _STAMP.search(text)
            if date:
                dates[path, i] = int("".join(date.groups()))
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
            if fold(title) == query:
                titles.append(path)
            first = -1 if prop_match else 0
            scores[path, first] = max(scores.get((path, first), 0),
                                      10 * len(title_match | prop_match) + 1)
        for heading, idx in json.loads(headings).items():
            common = terms & _terms(heading)
            if common:
                scores[path, idx] = max(scores.get((path, idx), 0), 10*len(common)+1)
    # Incidental mentions (including backlinks) cannot disambiguate a bare title.
    if len(titles) > 1:
        return [], True
    keys = sorted(scores, key=lambda k: (-scores[k], -dates.get(k, 0)))
    return keys, omitted


_SEARCH = getattr(os, "O_PATH", getattr(os, "O_SEARCH", None))
_DIRECTORY_READS = (os.name == "posix" and _SEARCH is not None and hasattr(os, "O_NOFOLLOW")
                    and hasattr(os, "O_DIRECTORY") and os.open in os.supports_dir_fd
                    and os.stat in os.supports_dir_fd and os.stat in os.supports_follow_symlinks)


class _Sources(dict):
    """Source lines and index ranges for just one read transaction."""

    def __init__(self):
        super().__init__()
        self.ranges = {}
        self.used = 0
        self.root = None

    def load_ranges(self, db, keys):
        # The path index alone cannot seek a chunk number. Collect missing
        # heading ranges in one pass when several belong to the same file.
        missing = defaultdict(set)
        for path, i in keys:
            index = max(0, i)
            if (path, index) not in self.ranges:
                missing[path].add(index)
        for path, indices in missing.items():
            if len(indices) < 2:
                continue
            placeholders = ",".join("?" for _ in indices)
            rows = db.execute(
                "SELECT c.chunk_index,f.version,c.heading,c.start_line,c.end_line "
                "FROM files f JOIN chunks c ON f.path=c.path "
                "WHERE f.path=? AND f.signature IS NOT NULL AND c.chunk_index IN ("
                + placeholders + ")", (path, *indices))
            for row in rows:
                self.ranges.setdefault((path, row[0]), row[1:])

    def close(self):
        if self.root is not None:
            os.close(self.root)

    def read(self, path):
        limit = config.MAX_INDEX_FILE_BYTES
        if not _DIRECTORY_READS:
            full = vault.resolve_readable(path)
            return memory.read_bytes(full) if full.stat().st_size <= limit else None

        # Index paths are normalized, relative POSIX names. Anchor the
        # directory once per request, never follow a symlink at any step.
        parts = path.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise vault.VaultError("expected a vault-relative path")
        vault._ensure_allowed(path)
        flags = _SEARCH | os.O_DIRECTORY | os.O_NOFOLLOW
        if self.root is None:
            root = config.VAULT_PATH
            # The root must still name the directory bound by the host.
            # Compare its physical identity on subsequent reads as well.
            if root.resolve(strict=True) != root:
                raise vault.VaultError("symlinked sources are unsupported")
            fd = os.open(root, flags)
            try:
                self.identity = os.fstat(fd)
            except OSError:
                os.close(fd)
                raise
            self.root = fd
        if not os.path.samestat(self.identity, os.stat(config.VAULT_PATH, follow_symlinks=False)):
            raise vault.VaultError("vault changed during read")
        parent = self.root
        try:
            for part in parts[:-1]:
                child = os.open(part, flags, dir_fd=parent)
                if parent != self.root:
                    os.close(parent)
                parent = child
            name = parts[-1]
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                return None
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with open(fd, "rb", buffering=0) as source:
                current = os.fstat(fd)
                if (not stat.S_ISREG(current.st_mode) or not os.path.samestat(info, current)
                        or current.st_size > limit):
                    return None
                memory.check("source", current.st_size, memory.source_limit())
                if current.st_size > 65536:
                    memory.admit("source", current.st_size*12)
                data = source.read(current.st_size + 1)
                return data if len(data) == current.st_size else None
        except FileNotFoundError as exc:
            raise vault.VaultError("file unavailable") from exc
        finally:
            if parent != self.root:
                os.close(parent)


def _read(db, key, cache, terms):
    path, i = key
    # A body hit already carries its range in this snapshot. Metadata-only
    # hits and linked notes can still require a separate range lookup.
    row = cache.ranges.get((path, max(0, i)))
    if row is None:
        row = db.execute(
            "SELECT f.version,c.heading,c.start_line,c.end_line FROM files f LEFT JOIN chunks c "
            "ON f.path=c.path AND c.chunk_index=? WHERE f.path=? AND f.signature IS NOT NULL",
            (max(0, i), path)).fetchone()
    if not row or not row[0] or os.path.isabs(path):
        return None
    version, heading, first, last = row
    if path not in cache:
        data = cache.read(path)
        if data is None or version_of(data) != version:
            return None
        text = data.decode("utf-8")
        cache.used += 12*len(text) + 160*memory.line_count(text)
        memory.check("recall_sources", cache.used, config.MEMORY_BYTES // 8)
        cache[path] = text.splitlines(keepends=True)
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
        first = max(first, min(best-2, last-4))
        last = first+4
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


# Keep the distinction between a subject match and a requested field. These
# are evidence signals, not an assertion about the actual value of a field.
_FIELDS = (
    (re.compile(r"\b(?:owner|owns|owned by|ownership)\b"),
     re.compile(r"\b(?:own(?:s|ed|er|ership)?|proprietor|belongs to)\b")),
    (re.compile(r"\b(?:price|costs?|how much (?:is|was))\b"),
     re.compile(r"[$€£¥]|\b(?:price|costs?|fees?|free|fare|charge[ds]?|paid|budget|usd|eur)\b")),
)
_FILLER = frozenset("was were has had have been both give include including according".split())
_RELATION = re.compile(
    r"\b([^\W\d_]+) ([A-Z0-9]+) (?:replaces|replaced|supersedes|superseded) \1 ([A-Z0-9]+)(?![\w/-])")


def _field_matches(field, terms, evidence, bodies):
    """A missing lexical signal warrants caution, even if a topic matched."""
    subject = {t for t in terms if t != "much" and not field.fullmatch(t)}
    scores = []
    for row in evidence:
        body = fold(row["text"])
        # Preserve the original normalization order for non-ASCII case folds.
        hits = bodies[row["text"]] if row["text"].isascii() else _terms(body)
        tokens = hits | _terms(row["heading"]) | _terms(Path(row["path"]).stem)
        scores.append((len(subject & tokens), bool(field.search(body))))
    peak = max(score for score, _ in scores)
    return [row for row, (score, signal) in zip(evidence, scores)
            if signal and score == peak and (peak or not subject)]


_SIMPLE_FIELD = re.compile(
    r"(?:who owns|what (?:is|was) the (?:price|cost) of|how much (?:is|was)) "
    r"(?:the )?([\w -]+)\??")
_DIVIDER = re.compile(r"\|(?:\s*:?-+:?\s*\|)+")
_UNIT = re.compile(r"\([^()\n]+\)")


def _measurement(row, subject):
    """Recognize a numeric Markdown table, possibly with a short caption."""
    lines = row["text"].strip().splitlines()
    if not lines:
        return False
    if not lines[0].startswith("|"):
        # Free prose could express ownership indirectly. Require a caption
        # starting with the requested name and containing a measurement.
        caption = lines.pop(0)
        if not fold(caption).startswith(subject + " "):
            return False
        suffix = caption[len(subject):]
        if not re.search(r"\b\d+(?:\.\d+)?\s+[a-z]+\b", suffix) or any(c.isupper() for c in suffix):
            return False
    if len(lines) < 3 or not _UNIT.search(lines[0]) or not _DIVIDER.fullmatch(lines[1]):
        return False
    for line in lines[2:]:
        if not line.startswith("|"):
            return False
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        # A text column could itself name a holder or carry a qualification.
        if not all(any(c.isdigit() for c in cell) for cell in cells):
            return False
        if not any(re.fullmatch(r"[+-]?\d+(?:\.\d+)?", cell) for cell in cells):
            return False
    return True


def _code_only(text):
    if not _FENCE.match(text):
        return False
    block = markdown.parse(text)
    return len(block.code_lines) == len(block.lines)


def _screen(query, signal, rows):
    """Conservative handling of a simple field request with no strong match."""
    question = _SIMPLE_FIELD.fullmatch(query)
    if not question or re.search(r"\b(?:and|or)\b", query):
        return rows
    subject = question[1].strip()
    words = _terms(subject)
    if len(words) < 2 or any("[[" in r["text"] or "](" in r["text"] for r in rows):
        return rows
    # Compare explicit sibling headings. Retain cross-references and
    # passages mentioning the distinguishing part of the requested name.
    def heading(row):
        return fold(row["heading"].partition(" > ")[0])

    anchors = {r["path"] for r in rows if heading(r) == subject}
    if not anchors:
        return rows
    protected = anchors | {r["path"] for r in rows if subject in fold(r["text"])}
    references = [fold(r["text"]) for r in rows if r["path"] in protected]
    noun = subject.split()[-1]
    keep = []
    for row in rows:
        other = heading(row)
        if row["path"] not in protected and other and other.split()[-1] == noun:
            different = words - _terms(other)
            body = fold(row["text"])
            if (different and not different.intersection(_terms(body))
                    and other in body and signal.search(body)
                    and not any(other in ref for ref in references)):
                continue
        keep.append(row)
    # Withhold measurement-only results for a named owner request.
    # A price or quantity could be in the numbers themselves.
    if query.startswith("who owns ") and all(heading(r) == subject for r in keep):
        tables = [r for r in keep if not _code_only(r["text"])]
        if (tables and not any(signal.search(fold(r["heading"] + " " + r["text"])) for r in keep)
                and all(_measurement(r, subject) for r in tables)):
            return []
    return keep


def _table_keys(query):
    # Preserve separators. A shared prefix or the same number in a different
    # series does not identify a row.
    return {key for key in _KEY.findall(query)
            if any(c.isalpha() for c in key) and any(c.isdigit() for c in key)}


def _select(query, terms, evidence, bodies):
    """Rank verified passages without discarding indirect or linked context."""
    if len(terms) < 2 or len(evidence) < 2:
        return evidence
    if bodies is None:
        matches = [(row, terms & _terms(row["text"])) for row in evidence]
    else:
        matches = [(row, bodies[row["text"]]) for row in evidence]
    first, lead = matches[0]
    guarded = bool(_RELATION.search(first["text"]))
    keys = _table_keys(query) if any(c.isdigit() for c in query) else ()
    strength = {}
    for _, hits in matches:
        for term in hits:
            strength[term] = max(strength.get(term, 0), len(hits))
    peak = max(strength.values(), default=0)
    metadata = {r["path"] for r, hits in matches
                if hits and r["start_line"] == 1 and r["text"].startswith("---")}
    minimum = max(2, peak-1)
    primary, support, rest = [], [], []
    covered = set(lead)
    for row, hits in matches:
        text = row["text"]
        owner = row["path"] == first["path"]
        # Do not promote an example with a visible code fence as table data.
        # A clipped passage may lack its fence, so this is only a ranking hint.
        if keys and owner and _FENCE.search(text):
            rest.append(row)
            continue
        keyed = keys and owner and any(
            fold(cell) in keys for line in text.splitlines() if line.lstrip().startswith("|")
            for cell in line.split("|"))
        strong = len(hits) >= minimum
        novel = strong and any(strength[t] == len(hits) for t in hits - covered)
        properties = row["path"] in metadata and row["start_line"] == 1
        if row is first or keyed or properties or novel:
            primary.append(row)
            covered.update(hits)
        elif guarded:
            rest.append(row)
        elif strong and owner and row["path"] in metadata:
            primary.append(row)
        elif strong or (metadata and hits):
            # Prefer direct body matches when adding a property window.
            # Otherwise keep links in rotation with weak lexical matches.
            support.append(row)
        else:
            rest.append(row)
    return primary + support + rest


def _historical_companion(request, lead, remaining):
    """Find a unique dated predecessor of an explicit, scoped replacement."""
    query = fold(request[:2048])
    if not (re.search(r"\b(originally|previously|formerly|prior|earlier)\b", query)
            and re.search(r"\b(replaced|superseded|replacement)\b", query)):
        return None

    # Require an active relation between two identifiers of the same kind.
    # A date alone, a heading or a mention of the subject is insufficient.
    relations = _RELATION.findall(lead["text"])
    if len(relations) != 1:
        return None
    kind, successor, prior = relations[0]

    def reference(code):
        return re.compile(r"\b" + re.escape(fold(f"{kind} {code}")) + r"(?![\w/-])")

    ref, replacement = reference(prior), reference(successor)
    if prior == successor or not ref.search(query) or replacement.search(query):
        return None

    # Only use a scope stated in the question and in both bodies.
    scopes = re.findall(r"\b(?:at|in|for) (?:the )?([^,?.!;]+)", query)
    if len(scopes) != 1:
        return None
    scope = scopes[0].partition(" and ")[0].strip()
    place = re.compile(r"\b" + re.escape(scope) + r"\b")
    if not scope or not place.search(fold(lead["text"])):
        return None

    found = None
    for row in remaining:
        text = fold(row["text"])
        if replacement.search(text) and row["path"] != lead["path"]:
            return None  # An independent correction could be displaced.
        if not ref.search(text):
            continue
        if (found is not None or row["path"] != lead["path"] or row["version"] != lead["version"]
                or not (row["end_line"] < lead["start_line"] or row["start_line"] > lead["end_line"])
                or not place.search(text)):
            return None
        stamp = re.search(r"\b\d{4}-\d{2}-\d{2}\b", text)
        if not stamp:
            return None
        try:
            date.fromisoformat(stamp[0])
        except ValueError:
            return None
        found = row
    return found


def _pack(evidence, budget, limit):
    rows = []
    used = 2
    for row in evidence:
        if len(rows) >= limit:
            break
        cost = len(json.dumps(row, ensure_ascii=False, separators=(",", ":"))) + bool(rows)
        if used + cost <= budget:
            rows.append(row)
            used += cost
    return rows


class Client:
    """Bind once from trusted host settings. Never derive a scope from prompt text."""

    def __init__(self, caller: str, vault_path: Path, *, enabled=True, selective=None):
        if not caller.strip():
            raise ValueError("trusted caller required")
        self.caller = caller
        self.root = Path(vault_path).resolve()
        self.enabled = enabled
        self.selective = selective

    def retrieve(self, request: str, *, timeout_ms=250):
        try:
            with memory.operation():
                return self._retrieve(request, timeout_ms=timeout_ms)
        except memory.ResourceLimit as exc:
            return {**_result("unavailable", reason="resource_limit"), **exc.to_dict()}

    def _retrieve(self, request: str, *, timeout_ms=250):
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
            # Two read-only openers can briefly race WAL recovery. Let SQLite
            # wait for a fraction of the deadline, never restart the request.
            wait = min(.025, max(0, deadline - time.monotonic()))
            with closing(sqlite3.connect(uri, uri=True, timeout=wait)) as db, closing(_Sources()) as cache:
                db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
                db.execute("BEGIN")
                store.validate(db, lexical=True)
                keys, limited = _candidates(db, terms, query, deadline, cache.ranges)
                if limited and not keys:
                    return _result("partial", reason="ambiguous_title")
                partial |= limited or len(keys) > _POOL
                keys = keys[:_POOL]
                cache.load_ranges(db, keys)
                direct = len(keys)
                rows, spans = [], defaultdict(list)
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
                    # Property hits include a short opening section. If the
                    # body was already read, keep the distinct metadata prefix.
                    if key[1] == -1 and spans[path]:
                        b = min(b, min(start for start, _ in spans[path])-1)
                        if b < a:
                            partial = True
                            continue
                        row = dict(row, end_line=b, text="".join(cache[path][a-1:b]))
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
        except (sqlite3.Error, OSError, RuntimeError, ValueError) as exc:
            if time.monotonic() >= deadline:
                return _result("timeout")
            # sqlite_errorname is unavailable on Python 3.10.
            busy = getattr(exc, "sqlite_errorname", "").startswith(("SQLITE_BUSY", "SQLITE_LOCKED"))
            if isinstance(exc, sqlite3.OperationalError) and str(exc) == "database is locked":
                busy = True
            return _result("unavailable", reason="index_busy" if busy else "index_unavailable")

    def dispatch(self, request, receiver, *, enabled=True, budget=1800, limit=5, timeout_ms=250):
        """Invoke the original receiver exactly once, including on recall failure.

        budget counts compact JSON characters of the untrusted evidence array.
        Status and a single continuation handle stay outside that array.
        """
        if not enabled or not self.enabled or "recall" not in config.CAPABILITIES:
            return receiver(request, _result("disabled"))
        ctx = self.retrieve(request, timeout_ms=timeout_ms)
        evidence = ctx["evidence"]
        budget, limit = min(budget, 32000), min(limit, 20)
        if not evidence:
            return receiver(request, ctx)
        query = fold(request[:2048])
        signal = next((pattern for intent, pattern in _FIELDS if intent.search(query)), None)
        terms = set(sorted(_terms(query))[:24]) - _FILLER
        # Share only the query overlap for a verified window within this call.
        bodies = {r["text"]: terms & _terms(r["text"]) for r in evidence} if signal else None
        selected = _select(query, terms, evidence, bodies)
        field = _field_matches(signal, terms, selected, bodies) if signal else None
        if self.selective and field is not None:
            selected = field
        elif self.selective is None and field == [] and len(request) <= 2048:
            selected = _screen(query, signal, selected)
        rows = _pack(selected, budget, limit)
        if len(rows) < len(evidence):
            ctx["partial"], ctx["status"] = True, "partial"
            if len(rows) >= 2 and rows[0] is evidence[0]:
                companion = _historical_companion(request, rows[0], evidence[1:])
                if companion is not None and companion not in rows:
                    # Never introduce a second new passage or evict the lead.
                    rows = _pack([rows[0], companion, *rows[1:]], budget, limit)
            if not ctx["continuation"]:
                omitted = next(r for r in evidence if r not in rows)
                ctx["continuation"] = {k: omitted[k] for k in ("path", "version", "start_line", "end_line")}
        if field is not None and not any(row in field for row in rows):
            ctx["partial"], ctx["status"] = True, "partial"
            ctx["reason"] = "attribute_unverified"
        ctx["evidence"] = rows
        return receiver(request, ctx)
