# Modified 2026 by the RuralNative/cortex contributors (see NOTICE, CHANGELOG.md):
# transaction-safe per-file indexing, exact reuse, freshness status, private logs.
# Original: Gustav-Proxi/cortex, Apache License 2.0.
"""Indexer + CLI.

  python -m cortex.index build            # embed everything new/changed (incremental)
  python -m cortex.index build --full     # re-chunk every file (reuses exact vectors)
  python -m cortex.index build --full --no-reuse   # …and re-embed every chunk
  python -m cortex.index search "query text"
  python -m cortex.index stats
  python -m cortex.index status           # source/index freshness report
  python -m cortex.index links            # dry-run link + anchor check

Incremental: a file is re-indexed only if its mtime/size differ from the last
committed snapshot (or its last attempt failed); files deleted from disk are
pruned from the store.

Per-file safety (docs/SPEC.md §5): the file is read ONCE, chunked, and every
vector is prepared (reused or embedded) BEFORE the store is touched. The swap
is one short transaction that re-checks the source version just before COMMIT;
an embedding failure, a source that changed mid-run, or an interruption leaves
the previous snapshot exactly as it was, and the attempt is recorded.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import config, embed, extract, store
from .chunk import chunk_markdown, chunk_text, chunker_signature
from .markdown import version_of

# Per-file outcomes.
INDEXED, UNCHANGED, EMPTY = "indexed", "unchanged", "empty"
FAILED, CHANGED, IGNORED, MISSING = "failed", "changed_during_run", "ignored", "missing"


def _ignored(rel: str) -> bool:
    return any(fnmatch.fnmatch(rel, pat) for pat in config.IGNORE_GLOBS)


def _log(msg: str, *, err: bool = False) -> None:
    print(msg, file=sys.stderr if err else sys.stdout, flush=True)


def _label(pid: str) -> str:
    """How a file appears in default logs: nothing, unless CORTEX_LOG_PATHS=1."""
    return f" {pid}" if config.LOG_PATHS else ""


def _short_error(e: BaseException) -> str:
    """A privacy-safe failure reason for logs and the `files` table: exception
    class plus a content-free code. Never the message — provider and OS errors
    can echo note text, URLs or file paths."""
    if isinstance(e, embed.EmbedError):
        return f"EmbedError(code={e.code})"
    if isinstance(e, OSError):
        return f"{type(e).__name__}(errno={e.errno})"
    return type(e).__name__


def path_id(p: Path) -> str:
    """Stable index key for a file: vault-relative for vault notes (unchanged,
    backward-compatible), absolute for files under an external root. The leading
    "/" is how the rest of the engine tells an external file from a vault note."""
    rp = p.resolve()
    try:
        return str(rp.relative_to(config.VAULT_PATH))
    except ValueError:
        return str(rp)


def iter_notes() -> list[Path]:
    out = []
    for p in config.VAULT_PATH.rglob("*.md"):
        rel = str(p.relative_to(config.VAULT_PATH))
        if not _ignored(rel):
            out.append(p)
    return out


def iter_external() -> list[Path]:
    """Files to index from CORTEX_EXTRA_ROOTS: only INDEX_EXTENSIONS, never
    descending into system/dependency/cache dirs or hidden dirs, size-capped."""
    out: list[Path] = []
    for root in config.EXTRA_ROOTS:
        for dirpath, dirnames, filenames in os.walk(root):
            # Prune ignored + hidden dirs in place so os.walk never descends them.
            dirnames[:] = [d for d in dirnames
                           if d not in config.EXTERNAL_IGNORE_DIRS and not d.startswith(".")]
            for fn in filenames:
                if fn.startswith("."):
                    continue
                if os.path.splitext(fn)[1].lower() not in config.INDEX_EXTENSIONS:
                    continue
                p = Path(dirpath) / fn
                try:
                    if p.stat().st_size > config.MAX_INDEX_FILE_BYTES:
                        continue
                except OSError:
                    continue
                out.append(p)
    return out


def _belongs_to_reconciled(path_str: str) -> bool:
    """Is this stored path within a root THIS run reconciles? Vault-relative
    paths always are. Absolute (external) paths only if under a configured
    EXTRA_ROOT — so a watcher running without CORTEX_EXTRA_ROOTS prunes stale
    vault notes but never wipes an external index built by a CLI run that had
    the roots set."""
    if not path_str.startswith("/"):
        return True
    p = Path(path_str)
    return any(p == r or r in p.parents for r in config.EXTRA_ROOTS)


@dataclass
class FileResult:
    status: str
    chunks: int = 0        # chunks in the committed snapshot after this call
    embedded: int = 0      # vectors freshly requested from the provider
    reused: int = 0        # vectors reused by exact key
    error: str | None = None


class _ChangedDuringRun(Exception):
    pass


def file_signature(path: Path, identity: str) -> str:
    return embed.index_signature(identity, chunker_signature(extract.is_markdown(path)))


def _snapshot_current(rec: dict | None, version: str, signature: str, identity: str) -> bool:
    """A committed snapshot is current only if it was built from these exact
    bytes with this exact signature by an identifiable model. mtime/size are
    never trusted on their own (same-size, same-mtime edits exist)."""
    return (bool(rec) and rec["status"] in (INDEXED, EMPTY) and rec["version"] == version
            and rec["signature"] == signature and embed.is_verifiable(identity))


def index_file_report(db, path: Path, *, force: bool = False, reuse: bool = True,
                      identity: str | None = None) -> FileResult:
    """Index one file. `identity` is the embedding identity for this run (the
    build passes one fresh value for all files); defaults to the cached one."""
    pid = path_id(path)
    # Never embed ignored vault paths (.obsidian, .trash, …). The watcher enqueues
    # any touched *.md by name, so without this guard a note moved into .trash —
    # or an edit under .obsidian — would slip into the index and drift from what a
    # full rebuild (which filters IGNORE_GLOBS) produces. (Vault-relative ids only;
    # external files are already filtered by iter_external.) Prune any stale entry.
    if not pid.startswith("/") and _ignored(pid):
        store.forget_file(db, pid)
        db.commit()
        return FileResult(IGNORED)
    try:
        st = path.stat()
    except FileNotFoundError:
        return FileResult(MISSING)
    rec = store.file_record(db, pid)
    md = extract.is_markdown(path)
    try:
        data = path.read_bytes()
        version = version_of(data)
        identity = identity or embed.model_identity()
        sig = chunker_signature(md)
        signature = embed.index_signature(identity, sig)
        verifiable = embed.is_verifiable(identity)
        # Snapshots from schema-v1 code have no record: they are kept until a
        # replacement commits, but never trusted as current, so they rebuild.
        if not force and _snapshot_current(rec, version, signature, identity):
            if rec["mtime"] != st.st_mtime or rec["size"] != st.st_size:
                store.touch_file(db, pid, st.st_mtime, st.st_size)   # same bytes, new stat
            return FileResult(UNCHANGED, chunks=rec["chunks"])
        if md:
            chunks = chunk_markdown(pid, data.decode("utf-8", errors="replace"))
        else:                               # PDF / source code / plain text from extra roots
            text = extract.extract_text(path)
            chunks = chunk_text(pid, text) if text else []
        inputs = [embed.document_input(c.heading, c.text) for c in chunks]
        # Unknown model digest: no key is stored and nothing is reused, now or later.
        keys = [embed.document_key(identity, sig, i) if verifiable else None for i in inputs]
        cached = store.lookup_embeddings(db, keys) if (reuse and verifiable and keys) else {}
        todo = [i for i, k in enumerate(keys) if k is None or k not in cached]
        fresh = embed.embed_documents([inputs[i] for i in todo]) if todo else []
        if len(fresh) != len(todo):
            raise embed.EmbedError(f"provider returned {len(fresh)} vectors for {len(todo)} chunks",
                                   code="bad_batch_count")
        vectors: list = [cached.get(k) if k else None for k in keys]
        for i, vec in zip(todo, fresh):
            vectors[i] = vec
    except (KeyboardInterrupt, SystemExit):
        raise                                # nothing written; last snapshot intact
    except Exception as e:                   # one bad file never kills the run
        store.record_attempt(db, pid, FAILED, _short_error(e))
        return FileResult(FAILED, chunks=(rec or {}).get("chunks") or 0, error=_short_error(e))

    def precommit() -> None:
        try:
            st2 = path.stat()
            same = (st2.st_mtime == st.st_mtime and st2.st_size == st.st_size
                    and version_of(path.read_bytes()) == version)
        except FileNotFoundError:
            same = False
        if not same:
            raise _ChangedDuringRun()

    rows = [(c.path, c.heading, c.text, st.st_mtime, c.chunk_index) for c in chunks]
    try:
        store.replace_file(db, pid, rows, vectors, keys, version=version, mtime=st.st_mtime,
                           size=st.st_size, model=identity, signature=signature,
                           status=INDEXED if chunks else EMPTY, precommit=precommit)
    except _ChangedDuringRun:
        store.record_attempt(db, pid, CHANGED, "source changed while indexing")
        return FileResult(CHANGED, chunks=(rec or {}).get("chunks") or 0,
                          embedded=len(todo), reused=len(chunks) - len(todo))
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception as e:
        store.record_attempt(db, pid, FAILED, _short_error(e))
        return FileResult(FAILED, chunks=(rec or {}).get("chunks") or 0, error=_short_error(e))
    return FileResult(INDEXED if chunks else EMPTY, chunks=len(chunks),
                      embedded=len(todo), reused=len(chunks) - len(todo))


def index_file(db, path: Path, *, force: bool = False) -> int:
    """Backward-compatible wrapper: number of chunks written (0 if nothing
    changed or the attempt failed — see index_file_report for why)."""
    r = index_file_report(db, path, force=force)
    return r.chunks if r.status == INDEXED else 0


def build(full: bool = False, reuse: bool = True, quiet: bool = False) -> dict:
    """Reconcile the store with disk; returns a run report (counts only).

    Every file is hashed and compared with its snapshot's version and indexing
    signature; the model identity (incl. digest) is re-queried once per build.
    `full` re-chunks every file regardless (exact vectors are still reused
    unless `reuse=False`). Unlike upstream, a full build never wipes first: each
    file's old snapshot stays until its replacement commits."""
    db = store.connect()
    try:
        return _build(db, full, reuse, quiet)
    finally:
        db.close()


def _build(db, full: bool, reuse: bool, quiet: bool) -> dict:
    files = iter_notes() + iter_external()      # vault notes + configured external roots
    on_disk = {path_id(p) for p in files}
    known = store.all_paths(db) | set(store.all_file_records(db))
    pruned = 0
    for stale in known - on_disk:               # vanished from disk (reconciled roots only)
        if _belongs_to_reconciled(stale):
            store.forget_file(db, stale)
            pruned += 1
    db.commit()

    report = {"files_seen": len(files), INDEXED: 0, UNCHANGED: 0, EMPTY: 0, FAILED: 0,
              CHANGED: 0, IGNORED: 0, MISSING: 0, "pruned": pruned,
              "chunks_embedded": 0, "chunks_reused": 0, "started_at": time.time()}
    identity = embed.model_identity(refresh=True)
    report["model_identity_verified"] = embed.is_verifiable(identity)
    for i, path in enumerate(files, 1):
        r = index_file_report(db, path, force=full, reuse=reuse, identity=identity)
        report[r.status] += 1
        report["chunks_embedded"] += r.embedded
        report["chunks_reused"] += r.reused
        if quiet or r.status == UNCHANGED:
            continue
        if r.status == FAILED:
            _log(f"  ! [{i}/{len(files)}] failed{_label(path_id(path))}: {r.error}", err=True)
        else:
            _log(f"  [{i}/{len(files)}] {r.status}{_label(path_id(path))}: "
                 f"{r.chunks} chunks ({r.embedded} embedded, {r.reused} reused)")
    report["finished_at"] = time.time()
    report["index"] = store.stats(db)
    if not quiet:
        s = report["index"]
        ext_n = len(config.EXTRA_ROOTS)
        extra = f" ({s.get('external', 0)} external from {ext_n} root(s))" if ext_n else ""
        _log(f"\nDone. {s['notes']} files / {s['chunks']} chunks indexed{extra}. "
             f"This run: {report[INDEXED]} indexed, {report[FAILED]} failed, "
             f"{report[CHANGED]} changed during run, {report['pruned']} pruned; "
             f"{report['chunks_embedded']} embedded, {report['chunks_reused']} reused.")
        if report[FAILED] or report[CHANGED]:
            _log("Some files kept their previous snapshot; see `python -m cortex.index status`.")
    return report


# --- freshness ---------------------------------------------------------------

FRESH, DIRTY, NOT_INDEXED, ORPHANED = "fresh", "dirty", "not_indexed", "orphaned"
STALE_SIGNATURE, UNVERIFIED = "stale_signature", "unverified"


def index_status(path: str = "", limit: int = 50) -> dict:
    """Source/index coverage as of now. Hashes each source file and compares
    it with the version and indexing signature of its last committed snapshot
    (mtime/size alone are never trusted). Never re-embeds and never loops; a
    note being edited continuously can be dirty again by the time you read it."""
    files = iter_notes() + iter_external()
    disk: dict[str, tuple[Path, str | None]] = {}
    for p in files:
        try:
            disk[path_id(p)] = (p, version_of(p.read_bytes()))
        except OSError:
            disk[path_id(p)] = (p, None)
    db = store.connect()
    try:
        recs = store.all_file_records(db)
        counts = store.chunk_counts(db)
    finally:
        db.close()
    identity = embed.model_identity(refresh=True)
    verifiable = embed.is_verifiable(identity)

    def state_of(pid: str) -> dict:
        rec, src = recs.get(pid), disk.get(pid)
        item = {"path": pid, "chunks": counts.get(pid, 0),
                "source_version": src[1] if src else None,
                "index_version": rec["version"] if rec else None}
        if rec:
            item.update(indexed_at=rec["indexed_at"], last_attempt=rec["status"],
                        error=rec["error"])
        if src is not None and rec and rec["version"]:
            item["index_signature_current"] = (
                rec["signature"] == file_signature(src[0], identity) if verifiable else None)
        if src is None:
            item["state"] = ORPHANED
        elif rec is None:
            item["state"] = "legacy" if pid in counts else NOT_INDEXED
        elif rec["status"] in (FAILED, CHANGED):
            item["state"] = rec["status"]
            item["has_snapshot"] = rec["version"] is not None
            item["snapshot_current"] = rec["version"] == src[1]
        elif rec["version"] != src[1]:
            item["state"] = DIRTY
        elif not verifiable:
            item["state"] = UNVERIFIED          # model digest unknown right now
        elif not item.get("index_signature_current"):
            item["state"] = STALE_SIGNATURE     # model/chunker/settings changed
        else:
            item["state"] = EMPTY if rec["status"] == EMPTY else FRESH
        return item

    if path:
        pid = path if path in disk or path in recs or path in counts else path_id(config.VAULT_PATH / path)
        if pid not in disk and pid not in recs and pid not in counts:
            return {"as_of": time.time(), "path": path, "state": "unknown", "chunks": 0}
        return {"as_of": time.time(), **state_of(pid)}

    universe = set(disk) | {p for p in set(recs) | set(counts) if _belongs_to_reconciled(p)}
    tally: dict[str, int] = {}
    attention = []
    for pid in sorted(universe):
        it = state_of(pid)
        tally[it["state"]] = tally.get(it["state"], 0) + 1
        if it["state"] not in (FRESH, EMPTY):
            attention.append(it)
    on_disk = len(disk)
    current = tally.get(FRESH, 0) + tally.get(EMPTY, 0)
    lim = max(int(limit or 0), 0)
    return {
        "as_of": time.time(),
        "model_identity_verified": verifiable,
        "files_on_disk": on_disk,
        "chunks_indexed": sum(counts.values()),
        "states": tally,
        "coverage": round(current / on_disk, 4) if on_disk else 1.0,
        "complete": current == on_disk and not tally.get(ORPHANED),
        "items": attention[:lim] if lim else attention,
        "items_total": len(attention),
        "truncated": bool(lim) and len(attention) > lim,
        "note": "Point-in-time comparison of disk vs the committed index; "
                "files edited after as_of may already differ.",
    }


def search(query: str, k: int) -> None:
    db = store.connect()
    qvec = embed.embed_query(query)
    for h in store.search(db, qvec, k):
        loc = f"{h.path}" + (f"  ›  {h.heading}" if h.heading else "")
        snippet = " ".join(h.text.split())[:200]
        print(f"\n[{h.score:.3f}] {loc}\n    {snippet}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="cortex.index")
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="index new/changed notes")
    b.add_argument("--full", action="store_true", help="re-chunk and re-check every file")
    b.add_argument("--no-reuse", action="store_true",
                   help="re-embed every chunk instead of reusing exact cached vectors")

    s = sub.add_parser("search", help="semantic search")
    s.add_argument("query")
    s.add_argument("-k", type=int, default=8)

    sub.add_parser("stats", help="show index stats")

    st = sub.add_parser("status", help="source/index freshness report (JSON)")
    st.add_argument("--path", default="")
    st.add_argument("--limit", type=int, default=50)

    lk = sub.add_parser("links", help="dry-run link/anchor check (JSON); exit 1 on errors")
    lk.add_argument("--path", default="")
    lk.add_argument("--folder", default="")
    lk.add_argument("--limit", type=int, default=200)

    args = p.parse_args(argv)
    if args.cmd == "build":
        r = build(full=args.full, reuse=not args.no_reuse)
        return 1 if r[FAILED] else 0
    elif args.cmd == "search":
        search(args.query, args.k)
    elif args.cmd == "stats":
        print(store.stats(store.connect()))
    elif args.cmd == "status":
        print(json.dumps(index_status(args.path, args.limit), indent=2, default=str))
    elif args.cmd == "links":
        from . import links
        r = links.check_links(path=args.path or None, folder=args.folder or None, limit=args.limit)
        print(json.dumps(r, indent=2, ensure_ascii=False))
        return 1 if r["errors"] else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
