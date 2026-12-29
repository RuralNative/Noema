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

Incremental builds compare source hashes and indexing signatures. Only
confirmed deletions after successful discovery may prune snapshots.

Per-file safety (docs/SPEC.md §5): the file is read ONCE, chunked, and every
vector is prepared (reused or embedded) BEFORE the store is touched. The swap
is one short transaction that re-checks the source version just before COMMIT;
an embedding failure, a source that changed mid-run, or an interruption leaves
the previous snapshot exactly as it was, and the attempt is recorded.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import config, embed, extract, markdown, memory, store, vault
from .chunk import chunk_markdown, chunk_text, chunker_signature
from .markdown import version_of

# Per-file outcomes.
INDEXED, UNCHANGED, EMPTY = "indexed", "unchanged", "empty"
FAILED, CHANGED, IGNORED, MISSING = "failed", "changed_during_run", "ignored", "missing"


def _log(msg: str, *, err: bool = False) -> None:
    print(msg, file=sys.stderr if err else sys.stdout, flush=True)


def _label(pid: str) -> str:
    """How a file appears in default logs: nothing, unless CORTEX_LOG_PATHS=1."""
    return f" {pid}" if config.LOG_PATHS else ""


def _short_error(e: BaseException) -> str:
    """A privacy-safe failure reason for logs and the `files` table: exception
    class plus a content-free code. Never the message — provider and OS errors
    can echo note text, URLs or file paths."""
    if isinstance(e, memory.ResourceLimit):
        return "resource_limit"
    if isinstance(e, embed.EmbedError):
        return f"EmbedError(code={e.code})"
    if isinstance(e, OSError):
        return f"{type(e).__name__}(errno={e.errno})"
    return type(e).__name__


def path_id(p: Path) -> str:
    """Stable index key for a file: vault-relative for vault notes (unchanged,
    backward-compatible), absolute for files under an external root. The leading
    "/" is how the rest of the engine tells an external file from a vault note."""
    return p.relative_to(config.VAULT_PATH).as_posix() if config.VAULT_PATH in p.parents else str(p)


def _belongs_to_reconciled(pid: str) -> bool:
    try:
        if Path(pid).is_absolute():
            return vault.external_allowed(Path(pid))
        return vault.resolve(pid).suffix.lower() == ".md"
    except (vault.VaultError, OSError, RuntimeError):
        return False


def _scan(root, external):
    if root.resolve() != root or not root.is_dir():
        raise OSError("root unavailable")
    out, pending = [], [root]
    while pending:
        base = pending.pop()
        if base.is_symlink():
            continue
        folders = []
        with os.scandir(base) as listing:
            for entry in listing:
                if entry.is_symlink():
                    continue
                p = base/entry.name
                directory = entry.is_dir()
                if directory:
                    if external:
                        if entry.name.startswith(".") or entry.name in config.EXTERNAL_IGNORE_DIRS:
                            continue
                    elif vault._ignored(path_id(p)+"/"):
                        continue
                elif external:
                    if not vault.external_allowed(p) or p.stat().st_size > config.MAX_INDEX_FILE_BYTES:
                        continue
                elif p.suffix.lower() != ".md" or vault._ignored(path_id(p)):
                    continue
                count = len(out) + len(pending) + len(folders) + 1
                memory.check("discovery", count*8192, config.MEMORY_BYTES // 8)
                (folders if directory else out).append(p)
        pending.extend(reversed(folders))
    return out


def iter_notes():
    return _scan(config.VAULT_PATH, False)


def iter_external():
    return memory.collect((p for root in config.EXTRA_ROOTS for p in _scan(root, True)),
                          "external_roots", 8192)


def _discover():
    try:
        return iter_notes() + iter_external(), True
    except OSError:
        return [], False


def identity_for_run(refresh=True):
    return embed.model_identity(refresh=refresh) if "semantic" in config.CAPABILITIES else "lexical"


def watcher_identity(db):
    if "semantic" not in config.CAPABILITIES:
        return "lexical"
    config.require("semantic-watch")
    identity = identity_for_run()
    expected = db.execute("SELECT value FROM meta WHERE key='watch_signature'").fetchone()
    if (not embed.is_verifiable(identity) or not expected
            or expected[0] != file_signature(Path("note.md"), identity)):
        raise RuntimeError("watcher needs an explicit compatible index build")
    return identity


def prune_missing(db, pid):
    """Absence must still be observable from an available root under the write lock."""
    if not _belongs_to_reconciled(pid):
        return False
    path = config.VAULT_PATH / pid
    root = next((r for r in config.EXTRA_ROOTS if r in path.parents), config.VAULT_PATH)
    if not root.is_dir():
        return False
    db.execute("BEGIN IMMEDIATE")
    try:
        try:
            path.lstat()
        except FileNotFoundError:
            if root.is_dir():
                store.forget_file(db, pid)
                db.commit()
                return True
        return False
    finally:
        db.rollback()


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


@memory.bounded
def index_file_report(db, path: Path, *, force: bool = False, reuse: bool = True,
                      identity: str | None = None) -> FileResult:
    """Index one file. `identity` is the embedding identity for this run (the
    build passes one fresh value for all files); defaults to the cached one."""
    if db.in_transaction:
        raise store.TransactionError("index_file_report requires its own transaction")
    store.validate(db)
    pid = path_id(path)
    if not path.is_absolute() or not _belongs_to_reconciled(pid):
        return FileResult(IGNORED)
    try:
        st = path.stat()
        if not path.is_file() or (Path(pid).is_absolute() and st.st_size > config.MAX_INDEX_FILE_BYTES):
            return FileResult(IGNORED)
    except FileNotFoundError:
        return FileResult(MISSING)
    except OSError as exc:
        store.record_attempt(db, pid, FAILED, _short_error(exc))
        return FileResult(FAILED, error=_short_error(exc))
    rec = store.file_record(db, pid)
    md = extract.is_markdown(path)
    try:
        data = memory.read_bytes(path)
        version = version_of(data)
        identity = identity or identity_for_run(False)
        sig = chunker_signature(md)
        signature = embed.index_signature(identity, sig)
        verifiable = embed.is_verifiable(identity)
        # Snapshots from schema-v1 code have no record: they are kept until a
        # replacement commits, but never trusted as current, so they rebuild.
        if reuse and not force and _snapshot_current(rec, version, signature, identity):
            if rec["mtime"] != st.st_mtime or rec["size"] != st.st_size:
                store.touch_file(db, pid, st.st_mtime, st.st_size)   # same bytes, new stat
            return FileResult(UNCHANGED, chunks=rec["chunks"])
        text = extract.extract_text(path, data)
        structure = markdown.parse(text) if md else None
        chunks = chunk_markdown(pid, text, structure=structure) if md else chunk_text(pid, text)
        catalog = None
        if structure is not None and not Path(pid).is_absolute():
            props, _ = vault.split_frontmatter(text)
            props = {str(key): value for key, value in props.items()}
            catalog = (path.stem, json.dumps(props, default=str, ensure_ascii=False),
                       json.dumps({c.heading: c.chunk_index for c in reversed(chunks) if c.heading},
                                  ensure_ascii=False),
                       json.dumps(vault._wiki_targets(structure)))
        memory.admit("index", len(chunks)*(1536 + 8*config.EMBED_DIM)
                     + 16*sum(len(c.text)+len(c.heading) for c in chunks))
        inputs = [embed.document_input(c.heading, c.text) for c in chunks]
        # Unknown model digest: no key is stored and nothing is reused, now or later.
        keys = [embed.document_key(identity, sig, i) if verifiable and identity != "lexical" else None for i in inputs]
        cached = store.lookup_embeddings(db, keys) if (reuse and verifiable and keys) else {}
        todo, first = [], {}                 # first: key -> the position that embeds it
        for i, k in enumerate(keys):
            if identity == "lexical" or (k is not None and k in cached):
                continue
            if reuse and k is not None and first.setdefault(k, i) != i:
                continue                     # same exact key earlier in this file
            todo.append(i)
        vectors: list = [cached.get(k) if k else None for k in keys]
        # Keep only one bounded batch of expanded floats. Prepare all packed
        # blobs before opening the transaction, including in no-reuse mode.
        offset = 0
        while offset < len(todo):
            width = memory.batch_size() if config.EMBED_BATCH else 1
            positions = todo[offset:offset+width]
            if offset % 64 == 0 or config.EMBED_BATCH:
                memory.admit("vectors", len(positions)*config.EMBED_DIM*128)
            fresh = embed.embed_documents([inputs[i] for i in positions])
            if len(fresh) != len(positions):
                raise embed.EmbedError("wrong document vector count", code="bad_batch_count")
            for i, vec in zip(positions, fresh):
                vectors[i] = store._serialize(vec)
            offset += len(positions)
        for i, k in enumerate(keys):
            if vectors[i] is None and k in first:
                vectors[i] = vectors[first[k]]
    except (KeyboardInterrupt, SystemExit, memory.ResourceLimit, MemoryError):
        raise                                # nothing written; last snapshot intact
    except Exception as e:                   # one bad file never kills the run
        store.record_attempt(db, pid, FAILED, _short_error(e))
        return FileResult(FAILED, chunks=(rec or {}).get("chunks") or 0, error=_short_error(e))

    def precommit() -> None:
        try:
            st2 = path.stat()
            same = (_belongs_to_reconciled(pid) and st2.st_mtime == st.st_mtime and st2.st_size == st.st_size
                    and version_of(memory.read_bytes(path)) == version)
        except FileNotFoundError:
            same = False
        if not same:
            raise _ChangedDuringRun()

    rows = [(c.path, c.heading, c.text, st.st_mtime, c.chunk_index, c.start_line or None, c.end_line or None) for c in chunks]
    try:
        store.replace_file(db, pid, rows, vectors, keys, version=version, mtime=st.st_mtime,
                           size=st.st_size, model=identity, signature=signature,
                           status=INDEXED if chunks else EMPTY, precommit=precommit, catalog=catalog)
    except _ChangedDuringRun:
        store.record_attempt(db, pid, CHANGED, "source changed while indexing")
        return FileResult(CHANGED, chunks=(rec or {}).get("chunks") or 0,
                          embedded=len(todo), reused=len(chunks) - len(todo) if identity != "lexical" else 0)
    except (KeyboardInterrupt, SystemExit, memory.ResourceLimit, MemoryError):
        raise
    except Exception as e:
        store.record_attempt(db, pid, FAILED, _short_error(e))
        return FileResult(FAILED, chunks=(rec or {}).get("chunks") or 0, error=_short_error(e))
    return FileResult(INDEXED if chunks else EMPTY, chunks=len(chunks),
                      embedded=len(todo), reused=len(chunks) - len(todo) if identity != "lexical" else 0)


def index_file(db, path: Path, *, force: bool = False) -> int:
    """Backward-compatible wrapper: number of chunks written (0 if nothing
    changed or the attempt failed — see index_file_report for why)."""
    r = index_file_report(db, path, force=force)
    return r.chunks if r.status == INDEXED else 0


@memory.bounded
def build(full: bool = False, reuse: bool = True, quiet: bool = False) -> dict:
    """Reconcile the store with disk; returns a run report (counts only).

    Every file is hashed and compared with its snapshot's version and indexing
    signature; the model identity (incl. digest) is re-queried once per build.
    `full` re-chunks every file regardless (exact vectors are still reused
    unless `reuse=False`). Unlike upstream, a full build never wipes first: each
    file's old snapshot stays until its replacement commits."""
    if config.INDEX_READ_ONLY:
        raise RuntimeError("only the index owner can rebuild a shared index")
    db = store.connect()
    try:
        return _build(db, full, reuse, quiet)
    finally:
        db.close()


def _build(db, full: bool, reuse: bool, quiet: bool, *, background=False) -> dict:
    identity = watcher_identity(db) if background else None
    files, complete = _discover()
    on_disk = {path_id(p) for p in files}
    known = store.all_paths(db, include_snapshots=True)
    pruned = 0
    for stale in known - on_disk:               # vanished from disk (reconciled roots only)
        if complete and prune_missing(db, stale):
            pruned += 1
    db.commit()

    report = {"files_seen": len(files), INDEXED: 0, UNCHANGED: 0, EMPTY: 0, FAILED: 0,
              CHANGED: 0, IGNORED: 0, MISSING: 0, "pruned": pruned,
              "chunks_embedded": 0, "chunks_reused": 0, "started_at": time.time()}
    identity = identity or (identity_for_run() if complete else "unavailable")
    report["model_identity_verified"] = complete and embed.is_verifiable(identity)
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
    report["complete"] = complete and not (report[FAILED] or report[CHANGED] or report[MISSING])
    if (not background and report["complete"] and identity != "lexical"
            and report["model_identity_verified"]):
        # Rewriting the same value would make closing the database sync the disk.
        signature = file_signature(Path("note.md"), identity)
        if db.execute("SELECT value FROM meta WHERE key='watch_signature'").fetchone() != (signature,):
            db.execute("INSERT OR REPLACE INTO meta VALUES('watch_signature',?)", (signature,))
            db.commit()
    report["finished_at"] = time.time()
    report["index"] = store.stats(db)
    if not quiet:
        if not complete:
            _log("Incomplete source scan. No files pruned.", err=True)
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


@memory.bounded
def index_status(path: str = "", limit: int = 50) -> dict:
    """Source/index coverage as of now. Hashes each source file and compares
    it with the version and indexing signature of its last committed snapshot
    (mtime/size alone are never trusted). Never re-embeds and never loops; a
    note being edited continuously can be dirty again by the time you read it."""
    complete = True
    if path:
        if not _belongs_to_reconciled(path):
            return {"as_of": time.time(), "path": path, "state": "unknown", "chunks": 0}
        p = config.VAULT_PATH / path
        root = next((r for r in config.EXTRA_ROOTS if r in p.parents), config.VAULT_PATH)
        if not root.is_dir():
            return {"as_of": time.time(), "path": path, "state": "unavailable", "complete": False}
        if Path(path).is_absolute() and p.is_file() and p.stat().st_size > config.MAX_INDEX_FILE_BYTES:
            return {"as_of": time.time(), "path": path, "state": "unknown", "chunks": 0}
        files = [p] if p.is_file() else []
    else:
        files, complete = _discover()
        if not complete:
            return {"as_of": time.time(), "complete": False, "coverage": None, "states": {},
                    "error": "incomplete_scan"}
    disk = {}
    for p in files:
        try:
            disk[path_id(p)] = (p, version_of(memory.read_bytes(vault.resolve_readable(path_id(p)))))
        except (OSError, vault.VaultError):
            disk[path_id(p)] = (p, None)
    db = store.connect()
    try:
        if path:
            rec = store.file_record(db, path)
            recs = {path: rec} if rec else {}
            n = db.execute("SELECT count(*) FROM chunks WHERE path=?", (path,)).fetchone()[0]
            counts = {path: n} if n else {}
        else:
            recs = store.all_file_records(db)
            counts = store.chunk_counts(db)
    finally:
        db.close()
    identity = identity_for_run()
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
            item["has_snapshot"] = bool(rec["version"] or item["chunks"])
            item["snapshot_current"] = bool(rec["version"] and rec["version"] == src[1]
                                            and item.get("index_signature_current"))
        elif not rec["version"]:
            item["state"] = "legacy"
        elif not src[1] or rec["version"] != src[1] or item["chunks"] != rec["chunks"]:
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
        "chunks_indexed": sum(counts.get(p, 0) for p in universe),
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
    from contextlib import closing
    config.require("semantic")
    with closing(store.connect()) as db:
        hits = store.search(db, embed.embed_query(query), k)
    for h in hits:
        loc = f"{h.path}" + (f"  ›  {h.heading}" if h.heading else "")
        snippet = " ".join(h.text.split())[:200]
        print(f"\n[{h.score:.3f}] {loc} {h.version} lines {h.start_line}-{h.end_line}\n    {snippet}")


def main(argv=None) -> int:
    try:
        with memory.operation():
            return _main(argv)
    except memory.ResourceLimit as exc:
        print(json.dumps(exc.to_dict()), file=sys.stderr)
        return 1


def _main(argv=None) -> int:
    from . import __version__
    p = argparse.ArgumentParser(prog="cortex.index")
    p.add_argument("--version", action="version", version=f"RuralNative/Noema {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="index new/changed notes")
    b.add_argument("--full", action="store_true", help="re-chunk and re-check every file")
    b.add_argument("--no-reuse", action="store_true",
                   help="re-embed every chunk instead of reusing exact cached vectors")

    s = sub.add_parser("search", help="semantic search")
    s.add_argument("query")
    s.add_argument("-k", type=int, default=8)

    sub.add_parser("profile", help="show capabilities and component identity without opening an index")
    sub.add_parser("verify-shared", help="verify an existing shared index without initializing or writing it")
    sub.add_parser("stats", help="show index stats")

    st = sub.add_parser("status", help="source/index freshness report (JSON)")
    st.add_argument("--path", default="")
    st.add_argument("--limit", type=int, default=50)

    lk = sub.add_parser("links", help="dry-run link/anchor check (JSON); exit 1 on errors")
    lk.add_argument("--path", default="")
    lk.add_argument("--folder", default="")
    lk.add_argument("--limit", type=int, default=200)

    args = p.parse_args(argv)
    if args.cmd == "profile":
        print(json.dumps({"project": "RuralNative/Noema", "version": __version__,
                          "memory_bytes": config.MEMORY_BYTES, "cache_bytes": config.CACHE_BYTES,
                          "contained": memory.CONTAINED, "schema": store.SCHEMA_VERSION, "catalog": store.CATALOG,
                          "capabilities": sorted(config.CAPABILITIES), "exec_flag": config.ALLOW_EXEC}))
    elif args.cmd == "verify-shared":
        if not config.INDEX_READ_ONLY:
            p.error("verify-shared requires CORTEX_INDEX_READ_ONLY=1")
        from contextlib import closing
        with closing(store.connect()) as db:
            if "semantic" in config.CAPABILITIES:
                identity = identity_for_run()
                expected = db.execute("SELECT value FROM meta WHERE key='watch_signature'").fetchone()
                if not embed.is_verifiable(identity) or expected != (file_signature(Path("note.md"), identity),):
                    raise RuntimeError("shared semantic index does not match the local provider, model and chunk signature")
            print("Shared index is readable with matching layout, vault, mode, roots and semantic identity where enabled.")
    elif args.cmd == "build":
        r = build(full=args.full, reuse=not args.no_reuse)
        return 0 if r["complete"] else 1
    elif args.cmd == "search":
        search(args.query, args.k)
    elif args.cmd == "stats":
        from contextlib import closing
        with closing(store.connect()) as db:
            print(store.stats(db))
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
