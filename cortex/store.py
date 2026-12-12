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

Schema v2 is purely additive over v1 (the upstream layout): a `files` table
(per-file snapshot + last-attempt state), a `meta` table, and an `embed_key`
column on `chunks` for exact embedding reuse. Nothing is dropped or rewritten,
so a v1 database migrates in place on first `connect()` and older Cortex code
can still read and write it (it simply ignores the new table/column).
"""
from __future__ import annotations

import math
import re
import sqlite3
import struct
import time
from dataclasses import dataclass

import sqlite_vec

from . import config

SCHEMA_VERSION = 2


@dataclass
class Hit:
    path: str
    heading: str
    text: str
    score: float  # similarity in (0, 1] via 1/(1+L2); hybrid uses an RRF score
    mtime: float | None = None  # source mtime the chunk was embedded from


def _serialize(vec) -> bytes:
    if isinstance(vec, (bytes, bytearray, memoryview)):
        return bytes(vec)
    return struct.pack(f"{len(vec)}f", *vec)


def connect() -> sqlite3.Connection:
    config.ensure_dirs()
    # Several processes hit this DB at once (watcher, MCP server, CLI). WAL lets
    # readers and the one writer coexist, and the busy timeout makes a writer
    # wait for a lock instead of failing with "database is locked".
    db = sqlite3.connect(str(config.DB_PATH), timeout=30.0)
    db.execute("PRAGMA busy_timeout=30000")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")  # WAL-safe; fewer fsyncs under concurrent writers
    db.enable_load_extension(True)
    sqlite_vec.load(db)
    db.enable_load_extension(False)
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
    db.commit()
    # Backfill FTS for chunks indexed before it existed (no re-embed needed).
    # Count INDEXED rows via the fts5 docsize shadow table: `count(*)` on an
    # external-content fts5 table reads the content table (`chunks`), so the
    # upstream check never fired, and a later delete of an unindexed row (the
    # 'delete' trigger) reports "database disk image is malformed".
    if (db.execute("SELECT count(*) FROM chunks_fts_docsize").fetchone()[0]
            != db.execute("SELECT count(*) FROM chunks").fetchone()[0]):
        db.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
        db.commit()
    _migrate(db)
    return db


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
    db.commit()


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
            for r in db.execute(f"SELECT {', '.join(_FILE_COLS)} FROM files")}


def chunk_counts(db: sqlite3.Connection) -> dict[str, int]:
    return {p: n for p, n in db.execute("SELECT path, COUNT(*) FROM chunks GROUP BY path")}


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
                vals = struct.unpack(f"{config.EMBED_DIM}f", bytes(blob))
                if all(math.isfinite(v) for v in vals):   # never reuse a NaN/Inf vector
                    out[key] = bytes(blob)
    return out


def replace_file(db: sqlite3.Connection, path: str, rows: list[tuple], vectors: list,
                 embed_keys: list[str | None], *, version: str, mtime: float, size: int,
                 model: str | None, signature: str, status: str = "indexed",
                 precommit=None) -> None:
    """Swap a file's chunks for a fully-prepared new set in ONE short
    `BEGIN IMMEDIATE` transaction (the write lock is taken up front, so the swap
    can't fail half-way on lock upgrade). Refuses to run inside a caller's open
    transaction rather than committing or absorbing it. `precommit()` runs just
    before COMMIT (the indexer re-checks the source there); if it or anything
    else raises, everything is rolled back and the previous snapshot stays."""
    if db.in_transaction:
        raise TransactionError("replace_file needs a connection with no open transaction")
    db.execute("BEGIN IMMEDIATE")
    try:
        delete_path(db, path)
        upsert_chunks(db, rows, vectors, embed_keys)
        now = time.time()
        db.execute(
            "INSERT OR REPLACE INTO files(path, version, mtime, size, chunks, model, signature, "
            "indexed_at, status, error, attempt_at) VALUES (?,?,?,?,?,?,?,?,?,NULL,?)",
            (path, version, mtime, size, len(rows), model, signature, now, status, now),
        )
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


def delete_path(db: sqlite3.Connection, path: str) -> None:
    ids = [r[0] for r in db.execute("SELECT id FROM chunks WHERE path = ?", (path,))]
    if ids:
        qmarks = ",".join("?" * len(ids))
        db.execute(f"DELETE FROM vec_chunks WHERE rowid IN ({qmarks})", ids)
        db.execute("DELETE FROM chunks WHERE path = ?", (path,))


def upsert_chunks(db: sqlite3.Connection, rows: list[tuple], vectors: list,
                  embed_keys: list[str | None] | None = None) -> None:
    """rows: (path, heading, text, mtime, chunk_index). Caller deletes path first.
    vectors may be float lists or already-serialised blobs (reused embeddings)."""
    if len(rows) != len(vectors) or (embed_keys is not None and len(embed_keys) != len(rows)):
        raise ValueError("rows / vectors / embed_keys length mismatch")
    keys = embed_keys if embed_keys is not None else [None] * len(rows)
    for (path, heading, text, mtime, idx), vec, key in zip(rows, vectors, keys):
        cur = db.execute(
            "INSERT INTO chunks (path, heading, text, mtime, chunk_index, embed_key) "
            "VALUES (?,?,?,?,?,?)",
            (path, heading, text, mtime, idx, key),
        )
        db.execute(
            "INSERT INTO vec_chunks (rowid, embedding) VALUES (?, ?)",
            (cur.lastrowid, _serialize(vec)),
        )


def search(db: sqlite3.Connection, query_vec: list[float], k: int = 8) -> list[Hit]:
    rows = db.execute(
        """
        SELECT c.path, c.heading, c.text, v.distance, c.mtime
        FROM vec_chunks v
        JOIN chunks c ON c.id = v.rowid
        WHERE v.embedding MATCH ? AND k = ?
        ORDER BY v.distance
        """,
        (_serialize(query_vec), k),
    ).fetchall()
    # vec0 default distance is L2; convert to a friendly similarity score.
    hits = []
    for path, heading, text, dist, mtime in rows:
        hits.append(Hit(path=path, heading=heading or "", text=text,
                        score=1.0 / (1.0 + max(0.0, dist)), mtime=mtime))
    return hits


def _fts_query(text: str) -> str:
    """Free text -> a safe FTS5 MATCH expression (OR of quoted terms)."""
    return " OR ".join(f'"{t}"' for t in re.findall(r"\w+", text))


def search_hybrid(db: sqlite3.Connection, query_text: str, query_vec: list[float],
                  k: int = 8) -> list[Hit]:
    """Reciprocal-rank fusion of vector (semantic) + FTS5 (keyword) results, so
    exact terms/names rank alongside meaning. Hit.score is the RRF weight here,
    not a similarity."""
    pool = max(k * 4, 20)
    vrows = db.execute(
        "SELECT rowid FROM vec_chunks WHERE embedding MATCH ? AND k = ? ORDER BY distance",
        (_serialize(query_vec), pool),
    ).fetchall()
    frows = []
    fq = _fts_query(query_text)
    if fq:
        try:
            frows = db.execute(
                "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY rank LIMIT ?",
                (fq, pool),
            ).fetchall()
        except sqlite3.OperationalError:
            frows = []
    C = 60.0
    scores: dict[int, float] = {}
    for rank, (rid,) in enumerate(vrows):
        scores[rid] = scores.get(rid, 0.0) + 1.0 / (C + rank)
    for rank, (rid,) in enumerate(frows):
        scores[rid] = scores.get(rid, 0.0) + 1.0 / (C + rank)
    if not scores:
        return []
    top = sorted(scores, key=scores.get, reverse=True)[:k]
    qmarks = ",".join("?" * len(top))
    byid = {
        row[0]: row
        for row in db.execute(
            f"SELECT id, path, heading, text, mtime FROM chunks WHERE id IN ({qmarks})", top
        )
    }
    out = []
    for rid in top:
        row = byid.get(rid)
        if row:
            _, path, heading, text, mtime = row
            out.append(Hit(path=path, heading=heading or "", text=text,
                           score=round(scores[rid], 4), mtime=mtime))
    return out


def all_paths(db: sqlite3.Connection) -> set[str]:
    return {r[0] for r in db.execute("SELECT DISTINCT path FROM chunks")}


def stats(db: sqlite3.Connection) -> dict:
    n_chunks = db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    n_notes = db.execute("SELECT COUNT(DISTINCT path) FROM chunks").fetchone()[0]
    # External (multi-root) files are keyed by absolute path (leading "/").
    n_external = db.execute(
        "SELECT COUNT(DISTINCT path) FROM chunks WHERE path LIKE '/%'"
    ).fetchone()[0]
    return {"notes": n_notes, "external": n_external, "chunks": n_chunks, "db": str(config.DB_PATH),
            "schema_version": SCHEMA_VERSION}
