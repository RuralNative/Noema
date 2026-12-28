# Modified 2026 by the RuralNative/cortex contributors (see NOTICE, CHANGELOG.md):
# additive schema v2, transactional replace_file, embedding reuse, FTS backfill fix.
# Original: Gustav-Proxi/cortex, Apache License 2.0.
"""sqlite-vec vector store.

One file, two tables:
  - chunks: metadata (path, heading, text, file mtime, chunk index)
  - vec_chunks: vec0 virtual table holding the float[768] vectors, keyed by the
    same rowid as chunks.id so a KNN hit joins straight back to its note.

Re-indexing a note replaces its rows in ONE short transaction (`replace_file`):
embeddings are prepared first, old rows are deleted and new rows inserted
together, and any failure rolls back to the last good snapshot.

Schema v2 with a separately versioned source catalog. Older writers are
unsupported. Use a separate database to change vault, index mode or width.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import struct
import time
from dataclasses import dataclass

import sqlite_vec

from pathlib import Path
from . import config, embed, memory, vault
from .markdown import version_of

SCHEMA_VERSION = 2


@dataclass
class Hit:
    path: str
    heading: str
    text: str
    score: float  # similarity in (0, 1] via 1/(1+L2); hybrid uses an RRF score
    mtime: float | None = None
    version: str | None = None
    start_line: int | None = None
    end_line: int | None = None


def _serialize(vec) -> bytes:
    if isinstance(vec, (bytes, bytearray, memoryview)):
        return bytes(vec)
    return struct.pack(f"{len(vec)}f", *vec)


CATALOG = "1"


def validate(db: sqlite3.Connection, *, lexical=False) -> None:
    meta = dict(db.execute("SELECT key,value FROM meta"))
    if meta.get("schema_version") != str(SCHEMA_VERSION) or meta.get("catalog") != CATALOG:
        raise RuntimeError("unsupported index layout; build a separate database")
    if meta.get("vault") != str(config.VAULT_PATH):
        raise RuntimeError("index belongs to a different vault; select another CORTEX_DB")
    if not lexical and meta.get("mode") != ("semantic" if "semantic" in config.CAPABILITIES else "lexical"):
        raise RuntimeError("index mode changed; select a separate CORTEX_DB")


def connect() -> sqlite3.Connection:
    memory.admit("database", 8*1024*1024 + 4096*config.EMBED_DIM)
    if config.INDEX_READ_ONLY:
        db = sqlite3.connect(config.DB_PATH.absolute().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            db.enable_load_extension(True)
            sqlite_vec.load(db)
            db.enable_load_extension(False)
            db.execute("PRAGMA query_only=ON")
            if not _ready(db):
                raise RuntimeError("read-only index is not initialized; ask its owner to build it")
            validate(db)
            from .vault import external_allowed
            for (path,) in db.execute("SELECT DISTINCT path FROM chunks WHERE path >= '/' AND path < '0'"):
                if not external_allowed(Path(path)):
                    raise RuntimeError("shared index contains material outside this profile's approved extra roots")
            return db
        except BaseException:
            db.close()
            raise
    config.ensure_dirs()
    db = sqlite3.connect(str(config.DB_PATH), timeout=30)
    try:
        db.enable_load_extension(True)
        sqlite_vec.load(db)
        db.enable_load_extension(False)
        # Two first openers may race the initial journal-mode transition.
        for attempt in range(4):
            try:
                db.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError as exc:
                if attempt == 3 or "locked" not in str(exc):
                    raise
                time.sleep(0.02 * (attempt + 1))
        db.execute("PRAGMA synchronous=NORMAL")
        # A default vec0 block holds 1024 x 768 float32s (3 MiB). SQLite's
        # usual 2 MiB cache can reread the entire block on every row lookup.
        db.execute("PRAGMA cache_size=-6144")
        db.execute("PRAGMA mmap_size=0")
        if not _ready(db):
            db.execute("BEGIN IMMEDIATE")
            if not _ready(db):
                _initialize(db)
            db.commit()
        validate(db)
        return db
    except BaseException:
        db.close()
        raise


def _ready(db):
    tables = dict(db.execute("SELECT name,sql FROM sqlite_master WHERE name IN ('meta','vec_chunks')"))
    if "vec_chunks" in tables:
        width = re.search(r"float\s*\[(\d+)\]", tables["vec_chunks"], re.I)
        if not width or int(width[1]) != config.EMBED_DIM:
            raise RuntimeError("incompatible vector width; select a separate CORTEX_DB")
    if "meta" not in tables:
        return False
    meta = dict(db.execute("SELECT key,value FROM meta"))
    if meta.get("schema_version") not in {"1", "2"}:
        raise RuntimeError("unsupported schema; use a compatible installation")
    if "catalog" in meta:
        validate(db)
        return True
    if "vault" in meta and meta["vault"] != str(config.VAULT_PATH):
        raise RuntimeError("foreign vault")
    return False


def _initialize(db):
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            path TEXT NOT NULL,
            heading TEXT,
            text TEXT NOT NULL,
            mtime REAL NOT NULL,
            chunk_index INTEGER NOT NULL
        )
        """
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_chunks_path ON chunks(path)")
    db.execute(
        f"CREATE VIRTUAL TABLE IF NOT EXISTS vec_chunks "
        f"USING vec0(embedding float[{config.EMBED_DIM}])"
    )
    # Full-text (BM25) index over chunk text, kept in lockstep with `chunks` via
    # triggers — powers hybrid (keyword + vector) search.
    db.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts "
        "USING fts5(text, content='chunks', content_rowid='id')"
    )
    db.execute(
        "CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN "
        "INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text); END"
    )
    db.execute(
        "CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN "
        "INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES('delete', old.id, old.text); END"
    )
    # Backfill FTS for chunks indexed before it existed (no re-embed needed).
    # Count INDEXED rows via the fts5 docsize shadow table: `count(*)` on an
    # external-content fts5 table reads the content table (`chunks`), so the
    # upstream check never fired, and a later delete of an unindexed row (the
    # 'delete' trigger) reports "database disk image is malformed".
    if (db.execute("SELECT count(*) FROM chunks_fts_docsize").fetchone()[0]
            != db.execute("SELECT count(*) FROM chunks").fetchone()[0]):
        db.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
    _migrate(db)
    # Legacy rows are retained for recovery only. Never infer ownership or
    # reuse vectors from records written without the binding.
    db.execute("UPDATE files SET version=NULL, signature=NULL, model=NULL")
    db.execute("UPDATE chunks SET embed_key=NULL")
    db.execute("ALTER TABLE chunks ADD COLUMN start_line INTEGER")
    db.execute("ALTER TABLE chunks ADD COLUMN end_line INTEGER")
    db.execute("CREATE VIRTUAL TABLE catalog USING fts5(path UNINDEXED,title,properties,headings,links UNINDEXED)")
    db.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", [
        ("vault", str(config.VAULT_PATH)), ("catalog", CATALOG),
        ("mode", "semantic" if "semantic" in config.CAPABILITIES else "lexical")])
    for event, ref in (("INSERT", "new"), ("DELETE", "old"), ("UPDATE", "old")):
        db.execute(f"CREATE TRIGGER invalidate_{event} AFTER {event} ON chunks BEGIN "
                   f"UPDATE files SET signature=NULL WHERE path={ref}.path AND signature IS NOT NULL; END")


def _migrate(db: sqlite3.Connection) -> None:
    """v1 -> v2, additive only (see module docstring)."""
    cols = {r[1] for r in db.execute("PRAGMA table_info(chunks)")}
    if "embed_key" not in cols:
        db.execute("ALTER TABLE chunks ADD COLUMN embed_key TEXT")
    db.execute("CREATE INDEX IF NOT EXISTS idx_chunks_embed_key ON chunks(embed_key)")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY,
            version TEXT,          -- sha256 of the bytes of the committed snapshot
            mtime REAL,            -- st_mtime of that snapshot
            size INTEGER,
            chunks INTEGER NOT NULL DEFAULT 0,
            model TEXT,            -- embedding identity the snapshot was built with
            signature TEXT,        -- full indexing signature (identity + chunker + prefix)
            indexed_at REAL,
            status TEXT NOT NULL,  -- last attempt: indexed|empty|failed|changed_during_run
            error TEXT,            -- last failure (exception class + short reason)
            attempt_at REAL
        )
        """
    )
    if "signature" not in {r[1] for r in db.execute("PRAGMA table_info(files)")}:
        db.execute("ALTER TABLE files ADD COLUMN signature TEXT")
    db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
               (str(SCHEMA_VERSION),))


def file_mtime(db: sqlite3.Connection, path: str) -> float | None:
    row = db.execute("SELECT mtime FROM chunks WHERE path = ? LIMIT 1", (path,)).fetchone()
    return row[0] if row else None


_FILE_COLS = ("path", "version", "mtime", "size", "chunks", "model", "signature",
              "indexed_at", "status", "error", "attempt_at")


class TransactionError(RuntimeError):
    """replace_file was called with a transaction already open."""


def file_record(db: sqlite3.Connection, path: str) -> dict | None:
    row = db.execute(f"SELECT {', '.join(_FILE_COLS)} FROM files WHERE path = ?",
                     (path,)).fetchone()
    return dict(zip(_FILE_COLS, row)) if row else None


def all_file_records(db: sqlite3.Connection) -> dict[str, dict]:
    return {r[0]: dict(zip(_FILE_COLS, r))
            for r in memory.counted(db.execute(f"SELECT {', '.join(_FILE_COLS)} FROM files"),
                                    "file_records", 8192)}


def chunk_counts(db: sqlite3.Connection) -> dict[str, int]:
    rows = db.execute("SELECT path, COUNT(*) FROM chunks GROUP BY path")
    return dict(memory.counted(rows, "chunk_counts", 2048))


def record_attempt(db: sqlite3.Connection, path: str, status: str, error: str | None = None) -> None:
    """Record a failed / changed-during-run attempt WITHOUT touching the
    committed snapshot columns (or the chunks) — the last good index stays."""
    now = time.time()
    db.execute(
        "INSERT INTO files(path, status, error, attempt_at, chunks) VALUES (?,?,?,?,0) "
        "ON CONFLICT(path) DO UPDATE SET status=excluded.status, error=excluded.error, "
        "attempt_at=excluded.attempt_at",
        (path, status, error, now),
    )
    db.commit()


def lookup_embeddings(db: sqlite3.Connection, keys: list[str]) -> dict[str, bytes]:
    """Stored vectors for exact embed_keys (any path). Blobs whose length doesn't
    match EMBED_DIM are ignored, so a dimension change can never be reused."""
    out: dict[str, bytes] = {}
    want = sorted({k for k in keys if k})
    expect = 4 * config.EMBED_DIM
    for i in range(0, len(want), 500):
        part = want[i:i + 500]
        q = ",".join("?" * len(part))
        for key, blob in db.execute(
            f"SELECT c.embed_key, v.embedding FROM chunks c JOIN vec_chunks v ON v.rowid = c.id "
            f"WHERE c.embed_key IN ({q})", part):
            if key not in out and blob is not None and len(blob) == expect:
                # Never reuse a NaN/Inf vector. One sum decides: float32 values
                # cannot overflow a double here, and NaN/Inf always survive it.
                if math.isfinite(sum(struct.unpack(f"{config.EMBED_DIM}f", bytes(blob)))):
                    out[key] = bytes(blob)
    return out


def _unchanged_rows(db: sqlite3.Connection, path: str, rows: list[tuple], vectors: list,
                    keys: list[str | None]) -> tuple[dict[int, int], list[tuple]]:
    """Stored rows of `path` that already hold a new row's exact key, heading,
    text and vector bytes. Returns ({new position: row id}, position updates).
    Comparing the vector itself keeps a damaged one from surviving."""
    # A changed single-section file cannot reuse its old row. Avoid asking
    # the vector extension to materialize a block just to discard that row.
    if len(rows) == 1 and not db.execute(
            "SELECT 1 FROM chunks WHERE path=? AND embed_key IS ? AND heading IS ? AND text=? LIMIT 1",
            (path, keys[0], rows[0][1], rows[0][2])).fetchone():
        return {}, []
    stored: dict[tuple, list] = {}
    used = 0
    for rid, key, heading, text, blob, *place in db.execute(
            "SELECT c.id,c.embed_key,c.heading,c.text,v.embedding,c.mtime,c.chunk_index,"
            "c.start_line,c.end_line FROM chunks c LEFT JOIN vec_chunks v ON v.rowid=c.id "
            "WHERE c.path=? ORDER BY c.chunk_index DESC", (path,)):
        used += 1024 + 4*(len(heading or "") + len(text)) + len(blob or b"")
        memory.check("previous_snapshot", used, config.MEMORY_BYTES // 8)
        stored.setdefault((key, heading, text, blob), []).append((rid, tuple(place)))
    kept, moved = {}, []
    if stored:
        for i, (row, vec, key) in enumerate(zip(rows, vectors, keys)):
            same = stored.get((key, row[1], row[2], None if vec is None else _serialize(vec)))
            if same:
                rid, place = same.pop()
                kept[i] = rid
                now = (*row[3:5], *(row[5:] or (None, None)))
                if now != place:
                    moved.append((*now, rid))
    return kept, moved


def replace_file(db: sqlite3.Connection, path: str, rows: list[tuple], vectors: list,
                 embed_keys: list[str | None], *, version: str, mtime: float, size: int,
                 model: str | None, signature: str, status: str = "indexed",
                 precommit=None, catalog=None) -> None:
    """Swap a file's chunks for a fully-prepared new set in ONE short
    `BEGIN IMMEDIATE` transaction (the write lock is taken up front, so the swap
    can't fail half-way on lock upgrade). Refuses to run inside a caller's open
    transaction rather than committing or absorbing it. `precommit()` runs just
    before COMMIT (the indexer re-checks the source there); if it or anything
    else raises, everything is rolled back and the previous snapshot stays.

    Compare all rows, keeping matching text and vectors in place. An identical
    rebuild still checks the source but need not write a new timestamp."""
    if db.in_transaction:
        raise TransactionError("replace_file needs a connection with no open transaction")
    if len(rows) != len(vectors) or len(embed_keys) != len(rows):
        raise ValueError("rows / vectors / embed_keys length mismatch")
    db.execute("BEGIN IMMEDIATE")
    try:
        old = db.execute("SELECT title,properties,headings,links FROM catalog WHERE rowid="
                         "(SELECT rowid FROM files WHERE path=?)", (path,)).fetchone()
        # A body-only edit leaves titles, headings, properties and links intact.
        same_catalog = old == catalog
        kept, moved = _unchanged_rows(db, path, rows, vectors, embed_keys)
        before = db.total_changes
        delete_path(db, path, keep_catalog=same_catalog, keep=set(kept.values()))
        db.executemany("UPDATE chunks SET mtime=?,chunk_index=?,start_line=?,end_line=? WHERE id=?", moved)
        new = [i for i in range(len(rows)) if i not in kept]
        if new:
            upsert_chunks(db, [rows[i] for i in new], [vectors[i] for i in new],
                          [embed_keys[i] for i in new])
        # Keep indexed_at for an identical snapshot. A prior failed attempt
        # still needs its status and error cleared, even if all rows match.
        snapshot = (version, mtime, size, len(rows), model, signature, status)
        if (not same_catalog or db.total_changes != before or db.execute(
                "SELECT version,mtime,size,chunks,model,signature,status FROM files "
                "WHERE path=? AND error IS NULL", (path,)).fetchone() != snapshot):
            now = time.time()
            db.execute(
                "INSERT OR REPLACE INTO files(rowid,path,version,mtime,size,chunks,model,signature,"
                "status,indexed_at,error,attempt_at) VALUES ((SELECT rowid FROM files WHERE path=?),"
                "?,?,?,?,?,?,?,?,?,NULL,?)",
                (path, path, *snapshot, now, now),
            )
        if catalog is not None and not same_catalog:
            db.execute("INSERT INTO catalog(rowid,path,title,properties,headings,links) "
                       "SELECT rowid,path,?,?,?,? FROM files WHERE path=?", (*catalog, path))
        if precommit is not None:
            precommit()
        db.commit()
    except BaseException:
        db.rollback()
        raise


def touch_file(db: sqlite3.Connection, path: str, mtime: float, size: int) -> None:
    """Same bytes, new stat (e.g. `touch`): refresh the recorded mtime/size."""
    db.execute("UPDATE files SET mtime = ?, size = ? WHERE path = ?", (mtime, size, path))
    db.commit()


def forget_file(db: sqlite3.Connection, path: str) -> None:
    """Drop a file's chunks AND its snapshot record (deleted/ignored source)."""
    delete_path(db, path)
    db.execute("DELETE FROM files WHERE path = ?", (path,))


def delete_path(db: sqlite3.Connection, path: str, *, keep_catalog=False, keep=frozenset()) -> None:
    """Remove a file's rows and vectors, except the row ids in `keep`."""
    rows = db.execute("SELECT id FROM chunks WHERE path = ?", (path,))
    ids = memory.collect((r for r in rows if r[0] not in keep), "deleted_rows", 128)
    if not keep_catalog:
        db.execute("DELETE FROM catalog WHERE rowid=(SELECT rowid FROM files WHERE path=?)", (path,))
    if ids:
        db.executemany("DELETE FROM vec_chunks WHERE rowid = ?", ids)
        if keep:
            db.executemany("DELETE FROM chunks WHERE id = ?", ids)
        else:
            db.execute("DELETE FROM chunks WHERE path = ?", (path,))


def upsert_chunks(db: sqlite3.Connection, rows: list[tuple], vectors: list,
                  embed_keys: list[str | None] | None = None) -> None:
    """rows: (path, heading, text, mtime, chunk_index). Caller deletes path first.
    vectors may be float lists or already-serialised blobs (reused embeddings)."""
    if len(rows) != len(vectors) or (embed_keys is not None and len(embed_keys) != len(rows)):
        raise ValueError("rows / vectors / embed_keys length mismatch")
    keys = embed_keys if embed_keys is not None else [None] * len(rows)
    for row, vec, key in zip(rows, vectors, keys):
        path, heading, text, mtime, idx = row[:5]
        first, last = row[5:] or (None, None)
        cur = db.execute(
            "INSERT INTO chunks (path, heading, text, mtime, chunk_index, embed_key, start_line, end_line) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (path, heading, text, mtime, idx, key, first, last),
        )
        if vec is None:
            continue
        db.execute(
            "INSERT INTO vec_chunks (rowid, embedding) VALUES (?, ?)",
            (cur.lastrowid, _serialize(vec)),
        )


def current_bytes(path: str, version: str | None) -> bytes | None:
    if not version:
        return None
    try:
        data = memory.read_bytes(vault.resolve_readable(path))
    except (vault.VaultError, OSError, RuntimeError):
        return None
    return data if version_of(data) == version else None


def _evidence(hit):
    return {name: value for name in ("path", "heading", "text", "version", "start_line", "end_line")
            if (value := getattr(hit, name)) is not None}


def _cost(row):
    return len(json.dumps(row, ensure_ascii=False, separators=(",", ":")))


def _semantic_order(hits, query):
    """Keep the lead and corroboration. Break close ties in the remaining
    results by direct body evidence, then cost including the entire citation.
    Return every hit with its original score and complete source range."""
    from .recall import _terms
    terms = _terms(query[:2048])

    def priority(hit):
        words = _terms(hit.text[:config.CHUNK_CHARS]) if terms else set()
        return (-len(terms & words), _cost(_evidence(hit)), -hit.score)

    start = 2
    while start < len(hits):
        end = start + 1
        while end < len(hits) and hits[end].score >= hits[start].score * .98:
            end += 1
        if end > start + 1:
            hits[start:end] = sorted(hits[start:end], key=priority)
        start = end
    return hits


@memory.bounded
def search(db, query_vec, k=8, *, allowed=None) -> list[Hit]:
    hits = _rank(db, query_vec, k, allowed=allowed)
    if isinstance(query_vec, embed._QueryVector) and len(hits) > 3:
        return _semantic_order(hits, query_vec.text)
    return hits


@memory.bounded
def semantic_context(db, query, *, k=5, budget=1800):
    """Budget compact JSON characters. Report every omitted citation outside
    the evidence array so callers can request a version-checked range."""
    config.require("semantic")
    if not 2 <= budget <= 32000 or not 1 <= k <= 100:
        raise ValueError("budget must be 2..32000 and k must be 1..100")
    rows, omitted = [], []
    used = 2
    for hit in search(db, embed.embed_query(query), k):
        row = _evidence(hit)
        cost = _cost(row)
        if used + cost + bool(rows) <= budget:
            used += cost + bool(rows)
            rows.append(row)
        else:
            omitted.append(dict(path=hit.path, version=hit.version, start_line=hit.start_line,
                                end_line=hit.end_line, required_chars=cost+2))
    return dict(evidence=rows, chars=used, budget=budget, partial=bool(omitted),
                coverage="top_k", omitted=omitted)


@memory.bounded
def search_hybrid(db, query_text, query_vec, k=8) -> list[Hit]:
    return _rank(db, query_vec, k, terms=re.findall(r"\w+", query_text)[:32])


def _rank(db, vector, k, *, allowed=None, terms=None):
    from .index import file_signature
    config.require("semantic")
    validate(db)
    identity = embed.model_identity(refresh=True)
    if not embed.is_verifiable(identity):
        raise RuntimeError("cannot verify model identity")
    if isinstance(vector, embed._QueryVector) and vector.identity is not None and vector.identity != identity:
        raise RuntimeError("query model changed before search")
    k = max(1, min(k, 100))
    pool = max(20, k*4)
    checked = {}
    used = 0
    while True:
        if allowed is None:
            vectors = db.execute("SELECT rowid,distance FROM vec_chunks WHERE embedding MATCH ? "
                                 "AND k=? ORDER BY distance", (_serialize(vector), pool)).fetchall()
        else:
            vectors = db.execute(
                "SELECT c.id,vec_distance_L2(v.embedding,?) AS d FROM chunks c "
                "JOIN vec_chunks v ON v.rowid=c.id WHERE c.path IN (SELECT value FROM json_each(?)) "
                "ORDER BY d LIMIT ?", (_serialize(vector), json.dumps(sorted(allowed)), pool)).fetchall()
        scores = {rid: 1/(1+max(0,d)) for rid,d in vectors}
        if terms:
            fq = " OR ".join(f'"{t}"' for t in terms)
            words = db.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? "
                               "ORDER BY rank LIMIT ?", (fq, pool)).fetchall()
            scores = {rid: 1/(61+i) for i,(rid,_) in enumerate(vectors)}
            for i,(rid,) in enumerate(words):
                scores[rid] = scores.get(rid, 0) + 1/(61+i)
        out, seen = [], set()
        result_bytes = 0
        for rid in sorted(scores, key=scores.get, reverse=True):
            row = db.execute("SELECT c.path,c.heading,c.text,f.mtime,f.version,c.start_line,c.end_line,"
                             "f.signature FROM chunks c JOIN files f ON f.path=c.path WHERE c.id=?",
                             (rid,)).fetchone()
            if not row:
                continue
            path, heading, text, mtime, version, first, last, sig = row
            if sig != file_signature(Path(path), identity):
                continue
            key = path, version
            if key not in checked:
                data = current_bytes(path, version)
                if data is not None and first:
                    decoded = data.decode("utf-8")
                    used += 12*len(data) + 160*memory.line_count(decoded)
                    memory.check("search_sources", used, config.MEMORY_BYTES // 8)
                    checked[key] = decoded.splitlines(keepends=True)
                else:
                    checked[key] = bool(data)
            if not checked[key]:
                continue
            if first:
                text = "".join(checked[key][first-1:last])
            if (path, text) in seen:
                continue
            result_bytes += 1024 + 24*(len(path) + len(heading or "") + len(text))
            memory.check("search_results", result_bytes, config.MEMORY_BYTES // 8)
            seen.add((path, text))
            out.append(Hit(path, heading or "", text, scores[rid], mtime, version, first, last))
            if len(out) == k:
                break
        if len(out) == k or len(vectors) < pool or pool >= 4096:
            return out
        pool = min(pool * 2, 4096)


def all_paths(db: sqlite3.Connection, *, include_snapshots=False) -> set[str]:
    sql = "SELECT DISTINCT path FROM chunks"
    if include_snapshots:
        sql += " UNION SELECT path FROM files"
    return {r[0] for r in memory.counted(db.execute(sql), "known_paths", 2048)}


def stats(db: sqlite3.Connection) -> dict:
    n_chunks = db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    n_notes = db.execute("SELECT COUNT(DISTINCT path) FROM chunks").fetchone()[0]
    # External (multi-root) files are keyed by absolute path (leading "/").
    n_external = db.execute(
        "SELECT COUNT(DISTINCT path) FROM chunks WHERE path LIKE '/%'"
    ).fetchone()[0]
    return {"notes": n_notes, "external": n_external, "chunks": n_chunks, "db": str(config.DB_PATH),
            "schema_version": SCHEMA_VERSION}
