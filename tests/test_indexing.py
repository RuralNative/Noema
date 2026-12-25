"""Groups 5-7: transaction-safe indexing, exact embedding reuse, freshness."""
from __future__ import annotations

import contextlib
import io
import os
import re
import sqlite3
import struct
import unittest

import sqlite_vec

import support  # noqa: F401
from support import DIM, VaultTestCase, fake_vector, opendb

from cortex import config, embed, index, store
from cortex.markdown import version_of


def snapshot(path):
    with opendb() as db:
        rows = db.execute("SELECT heading, text, chunk_index FROM chunks WHERE path=? "
                          "ORDER BY chunk_index", (path,)).fetchall()
        vecs = db.execute("SELECT COUNT(*) FROM vec_chunks v JOIN chunks c ON c.id=v.rowid "
                          "WHERE c.path=?", (path,)).fetchone()[0]
    return rows, vecs


def record(path):
    with opendb() as db:
        return store.file_record(db, path)


def index_one(p, **kw):
    with opendb() as db:
        return index.index_file_report(db, p, **kw)


def quiet_build(**kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        report = index.build(**kw)
    return report, buf.getvalue()


def same_stat_rewrite(p, new_text):
    """Change a file's bytes while keeping its size and mtime (a coarse-clock
    filesystem, a sync tool restoring mtimes, `touch -r`, …)."""
    st = p.stat()
    assert len(new_text.encode()) == st.st_size
    p.write_text(new_text)
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))


A = "# Topic A\n\nalpha apples orchard\n\n# Topic B\n\nbeta bananas grove\n"


class TransactionSafetyTests(VaultTestCase):
    def setUp(self):
        super().setUp()
        self.p = self.note("a.md", A)
        r, _ = quiet_build()
        self.assertEqual(r["indexed"], 1)
        self.good = snapshot("a.md")
        self.assertEqual(self.good[1], 2)

    def test_embedding_failure_keeps_last_good_snapshot(self):
        self.p.write_text(A + "\n# Topic C\n\nFAIL_EMBED here\n")
        r, out = quiet_build()
        self.assertEqual(r["failed"], 1)
        self.assertEqual(snapshot("a.md"), self.good)
        rec = record("a.md")
        self.assertEqual(rec["status"], "failed")
        self.assertTrue(rec["error"].startswith("EmbedError"))
        self.assertNotIn("a.md", out)                      # privacy-safe default log
        st = index.index_status("a.md")
        self.assertEqual((st["state"], st["has_snapshot"], st["snapshot_current"]),
                         ("failed", True, False))

    def test_full_build_failure_does_not_wipe(self):
        self.note("b.md", "# B\n\nFAIL_EMBED\n")
        r, _ = quiet_build(full=True)
        self.assertEqual(snapshot("a.md"), self.good)
        self.assertEqual((r["failed"], r["indexed"]), (1, 1))

    def test_interrupt_during_embedding_keeps_snapshot(self):
        self.p.write_text(A.replace("apples", "pears"))

        def boom(texts):
            raise KeyboardInterrupt

        orig = embed.embed_documents
        embed.embed_documents = boom
        try:
            with self.assertRaises(KeyboardInterrupt):
                index_one(self.p)
        finally:
            embed.embed_documents = orig
        self.assertEqual(snapshot("a.md"), self.good)

    def test_source_changed_during_run_is_reported_not_committed(self):
        self.p.write_text(A.replace("apples", "pears"))
        target = self.p

        def edit_mid_run(text):
            if "pears" in text:
                target.write_text(A.replace("apples", "plums") + "\nmore\n")

        self.ollama.hook = edit_mid_run
        r, _ = quiet_build()
        self.ollama.hook = None
        self.assertEqual(r["changed_during_run"], 1)
        self.assertEqual(snapshot("a.md"), self.good)
        self.assertEqual(index.index_status("a.md")["state"], "changed_during_run")
        r2, _ = quiet_build()                              # next run converges
        self.assertEqual(r2["indexed"], 1)
        self.assertIn("plums", " ".join(t for _, t, _ in snapshot("a.md")[0]))

    def test_failed_replacement_rolls_back(self):
        self.p.write_text(A.replace("apples", "pears"))
        orig = store.upsert_chunks

        def half_then_fail(db, rows, vectors, keys=None):
            orig(db, rows[:1], vectors[:1], keys[:1] if keys else None)
            raise sqlite3.OperationalError("disk I/O error (injected)")

        store.upsert_chunks = half_then_fail
        try:
            res = index_one(self.p)
        finally:
            store.upsert_chunks = orig
        self.assertEqual(res.status, "failed")
        self.assertEqual(snapshot("a.md"), self.good)

    def test_replace_uses_begin_immediate_and_refuses_open_transaction(self):
        stmts = []
        with opendb() as db:
            db.set_trace_callback(stmts.append)
            self.p.write_text(A.replace("apples", "pears"))
            self.assertEqual(index.index_file_report(db, self.p).status, "indexed")
            db.set_trace_callback(None)
            self.assertIn("BEGIN IMMEDIATE", stmts)
            # An unrelated pending write must be neither committed nor folded in.
            db.execute("INSERT INTO meta(key, value) VALUES ('probe', '1')")
            self.assertTrue(db.in_transaction)
            with self.assertRaises(store.TransactionError):
                store.replace_file(db, "a.md", [], [], [], version="v", mtime=0, size=0,
                                   model="m", signature="s")
            db.rollback()
            self.assertIsNone(db.execute("SELECT value FROM meta WHERE key='probe'").fetchone())

    def test_deleted_note_pruned(self):
        os.remove(self.p)
        r, _ = quiet_build()
        self.assertEqual(r["pruned"], 1)
        self.assertEqual(snapshot("a.md"), ([], 0))
        self.assertIsNone(record("a.md"))

    def test_nonfinite_or_nonnumeric_vectors_refused_before_replacement(self):
        bad_values = [float("nan"), float("inf"), float("-inf"), "0.5", True, None, [0.1]]
        for batch in (False, True):
            config.EMBED_BATCH = batch
            for i, bad in enumerate(bad_values):
                with self.subTest(batch=batch, value=repr(bad)):
                    self.ollama.poison = (bad,)
                    self.p.write_text(A.replace("apples", f"pears{batch}{i}"))
                    r, _ = quiet_build()
                    self.assertEqual(r["failed"], 1)
                    self.assertEqual(snapshot("a.md"), self.good)
                    self.assertEqual(record("a.md")["error"], "EmbedError(code=bad_value)")
        self.ollama.poison = None
        config.EMBED_BATCH = False

    def test_stored_nonfinite_vector_is_never_reused(self):
        with opendb() as db:
            key = db.execute("SELECT embed_key FROM chunks WHERE chunk_index=0").fetchone()[0]
            rid = db.execute("SELECT id FROM chunks WHERE chunk_index=0").fetchone()[0]
            self.assertIn(key, store.lookup_embeddings(db, [key]))
            nan = struct.pack(f"{DIM}f", *([float("nan")] * DIM))
            db.execute("UPDATE vec_chunks SET embedding = ? WHERE rowid = ?", (nan, rid))
            db.commit()
            self.assertEqual(store.lookup_embeddings(db, [key]), {})

    def test_error_text_is_privacy_safe(self):
        e = embed.EmbedError("leaked note text at /private/path/x.md", code="http_500")
        self.assertEqual(index._short_error(e), "EmbedError(code=http_500)")
        self.assertEqual(index._short_error(ValueError("secret body")), "ValueError")
        self.p.write_text(A + "\nFAIL_EMBED secret body\n")
        quiet_build()
        err = record("a.md")["error"]
        self.assertNotIn("secret", err)
        self.assertNotIn("127.0.0.1", err)


class IncrementalCorrectnessTests(VaultTestCase):
    def build(self, **kw):
        self.ollama.inputs.clear()
        r, _ = quiet_build(**kw)
        return r

    def test_same_mtime_and_size_but_changed_bytes_is_reindexed(self):
        p = self.note("a.md", A)
        self.build()
        same_stat_rewrite(p, A.replace("apples", "grapes"))
        r = self.build()
        self.assertEqual(r["indexed"], 1)
        self.assertIn("grapes", " ".join(t for _, t, _ in snapshot("a.md")[0]))
        self.assertEqual(record("a.md")["version"], version_of(p.read_bytes()))

    def test_model_digest_change_detected_without_force(self):
        self.note("a.md", A)
        self.build()
        self.ollama.digest = "sha256:model-b"              # identity refreshed per build
        r = self.build()
        self.assertEqual((r["indexed"], r["chunks_embedded"], r["chunks_reused"]), (1, 2, 0))
        self.assertEqual(self.build()["unchanged"], 1)

    def test_chunker_settings_change_detected_without_force(self):
        self.note("a.md", A)
        self.build()
        config.CHUNK_OVERLAP += 1
        r = self.build()
        self.assertEqual(r["indexed"], 1)

    def test_unknown_digest_disables_reuse_across_runs(self):
        self.note("a.md", A)
        self.ollama.digest = None
        r1 = self.build()
        r2 = self.build()
        self.assertEqual((r1["chunks_embedded"], r2["chunks_embedded"], r2["chunks_reused"]),
                         (2, 2, 0))
        with opendb() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM chunks WHERE embed_key IS NOT NULL")
                             .fetchone()[0], 0)

    def test_identity_includes_provider_host(self):
        a = embed.model_identity(refresh=True)
        config.OLLAMA_HOST = config.OLLAMA_HOST.replace("127.0.0.1", "localhost")
        b = embed.model_identity(refresh=True)
        self.assertNotEqual(a, b)
        self.assertIn("provider=ollama", a)


class ReuseTests(VaultTestCase):
    def build(self, **kw):
        self.ollama.inputs.clear()
        r, _ = quiet_build(**kw)
        return r

    def test_only_changed_chunks_are_embedded(self):
        p = self.note("a.md", A)
        self.build()
        p.write_text(A.replace("beta bananas", "beta blueberries"))
        r = self.build()
        self.assertEqual((r["chunks_embedded"], r["chunks_reused"]), (1, 1))
        self.assertEqual(len(self.ollama.inputs), 1)
        self.assertIn("blueberries", self.ollama.inputs[0])
        self.assertTrue(self.ollama.inputs[0].startswith("search_document: "))

    def test_reused_vectors_are_identical_to_fresh(self):
        self.note("a.md", A)
        self.build()
        self.note("copy.md", A)                            # identical chunks elsewhere
        r = self.build()
        self.assertEqual((r["chunks_embedded"], r["chunks_reused"]), (0, 2))
        with opendb() as db:
            rows = db.execute("SELECT c.path, c.chunk_index, v.embedding FROM chunks c JOIN "
                              "vec_chunks v ON v.rowid=c.id ORDER BY c.chunk_index, c.path").fetchall()
        by = {}
        for path, i, blob in rows:
            by.setdefault(i, []).append(bytes(blob))
        for blobs in by.values():
            self.assertEqual(blobs[0], blobs[1])
        exp = struct.pack(f"{DIM}f", *fake_vector("search_document: Topic A\nalpha apples orchard"))
        self.assertEqual(by[0][0], exp)

    def test_heading_change_invalidates(self):
        p = self.note("a.md", A)
        self.build()
        p.write_text(A.replace("# Topic B", "# Topic Renamed"))
        r = self.build()
        self.assertEqual((r["chunks_embedded"], r["chunks_reused"]), (1, 1))

    def test_model_identity_dimension_and_settings_invalidate(self):
        self.note("a.md", A)
        self.build()
        self.ollama.digest = "sha256:model-b"              # re-pulled weights
        r = self.build(full=True)
        self.assertEqual((r["chunks_embedded"], r["chunks_reused"]), (2, 0))
        config.CHUNK_OVERLAP = config.CHUNK_OVERLAP + 1    # chunker settings
        r = self.build(full=True)
        self.assertEqual(r["chunks_reused"], 0)
        r = self.build(full=True)                          # stable again
        self.assertEqual((r["chunks_embedded"], r["chunks_reused"]), (0, 2))
        r = self.build(full=True, reuse=False)
        self.assertEqual(r["chunks_embedded"], 2)

    def test_dimension_mismatch_never_reused(self):
        self.note("a.md", A)
        self.build()
        with opendb() as db:
            keys = [k for (k,) in db.execute("SELECT embed_key FROM chunks")]
            config.EMBED_DIM = DIM * 2
            self.assertEqual(store.lookup_embeddings(db, keys), {})

    def test_batch_mode_validates_and_is_keyed_separately(self):
        p = self.note("a.md", A)
        self.build()
        config.EMBED_BATCH = True
        config.EMBED_BATCH_SIZE = 1
        r = self.build()                                   # endpoint is in the signature
        self.assertEqual((r["indexed"], r["chunks_embedded"], r["chunks_reused"]), (1, 2, 0))
        self.assertEqual(self.ollama.batch_calls, 2)                          # bounded batches
        good = snapshot("a.md")
        self.ollama.short_batch = True
        p.write_text(A + "\nextra\n")
        r = self.build()
        self.assertEqual(r["failed"], 1)
        self.assertEqual(snapshot("a.md"), good)
        self.assertEqual(index.index_status("a.md")["state"], "failed")


def stored_rows():
    """Everything retrieval can observe, without row ids."""
    with opendb() as db:
        db.execute("INSERT INTO chunks_fts(chunks_fts, rank) VALUES('integrity-check', 1)")
        db.rollback()
        rows = db.execute(
            "SELECT c.path,c.chunk_index,c.heading,c.text,c.mtime,c.embed_key,c.start_line,c.end_line,"
            "v.embedding FROM chunks c LEFT JOIN vec_chunks v ON v.rowid=c.id ORDER BY 1,2").fetchall()
        vectors = db.execute("SELECT COUNT(*) FROM vec_chunks").fetchone()[0]
        files = db.execute("SELECT path,version,mtime,size,chunks,model,signature,status,error "
                           "FROM files ORDER BY path").fetchall()
        catalog = db.execute("SELECT path,title,properties,headings,links FROM catalog ORDER BY path").fetchall()
    return rows, vectors, files, catalog


def row_ids(path):
    with opendb() as db:
        return [r[0] for r in db.execute("SELECT id FROM chunks WHERE path=? ORDER BY chunk_index", (path,))]


class RewriteOnlyChangesTests(VaultTestCase):
    """Repeated work is skipped, and the stored result is what a full rewrite gives."""

    def build(self, **kw):
        self.ollama.inputs.clear()
        r, _ = quiet_build(**kw)
        self.assertTrue(r["complete"], r)
        return r

    def assert_same_as_new_index(self):
        incremental, usual = stored_rows(), config.DB_PATH
        config.DB_PATH = self.tmp / "state" / f"new-{len(list((self.tmp / 'state').glob('new-*')))}.db"
        try:
            self.build()
            self.assertEqual(incremental, stored_rows())
        finally:
            config.DB_PATH = usual

    def test_repeated_sections_are_embedded_once(self):
        self.note("log.md", "## Day\nwatered plants\n## Other\nweeding\n## Day\nwatered plants\n")
        r = self.build()
        self.assertEqual((len(self.ollama.inputs), r["chunks_embedded"], r["chunks_reused"]), (2, 2, 1))
        rows = stored_rows()[0]
        self.assertEqual([row[6] for row in rows], [2, 4, 6])       # each keeps its own lines
        self.assertEqual(rows[0][8], rows[2][8])
        self.assertEqual(rows[0][8], struct.pack(f"{DIM}f", *fake_vector("Day\nwatered plants")))
        self.assertEqual(self.build(reuse=False)["chunks_embedded"], 3)

    def test_unidentified_model_never_shares_vectors(self):
        self.ollama.digest = None
        self.note("log.md", "## Day\nsame\n## Day\nsame\n")
        quiet_build()
        self.assertEqual(len(self.ollama.inputs), 2)

    def test_edit_rewrites_only_changed_rows(self):
        text = "".join(f"## Part {i}\nentry {i}\n" for i in range(30))
        p = self.note("log.md", text)
        self.build()
        before = row_ids("log.md")
        p.write_text(text.replace("entry 7\n", "entry seven\n"))
        self.assertEqual(self.build()["chunks_embedded"], 1)
        after = row_ids("log.md")
        self.assertEqual([i for i in range(30) if before[i] != after[i]], [7])
        p.write_text("# Top\nnew first line\n" + p.read_text())     # every line number moves
        self.build()
        self.assert_same_as_new_index()

    def test_edit_looks_up_only_its_own_vectors(self):
        """Scanning every vector for each stored row would make large notes slow."""
        self.note("log.md", A)
        self.build()
        with opendb() as db:
            def plan(sql):
                return " | ".join(r[3] for r in db.execute("EXPLAIN QUERY PLAN " + sql))

            def vector_access(sql):
                return re.search(r"VIRTUAL TABLE INDEX (\S+)", plan(sql))[1]

            seen = []
            db.set_trace_callback(seen.append)
            store._unchanged_rows(db, "log.md", [], [], [])
            db.set_trace_callback(None)
            lookup = next(sql for sql in seen if "LEFT JOIN vec_chunks" in sql)
            one = vector_access("SELECT embedding FROM vec_chunks WHERE rowid=1")
            self.assertNotEqual(one, vector_access("SELECT embedding FROM vec_chunks"))
            self.assertEqual(vector_access(lookup), one)
            self.assertIn("idx_chunks_path", plan(lookup))

    def test_full_build_keeps_identical_rows(self):
        self.note("log.md", A)
        self.build()
        before = row_ids("log.md")
        r = self.build(full=True)
        self.assertEqual((r["indexed"], r["chunks_embedded"], r["chunks_reused"]), (1, 0, 2))
        self.assertEqual(row_ids("log.md"), before)

    def test_full_build_keeps_identical_snapshot_without_writing(self):
        self.note("log.md", A)
        self.build()
        before = config.DB_PATH.read_bytes()
        self.assertEqual(self.build(full=True)["chunks_reused"], 2)
        self.assertTrue(config.DB_PATH.read_bytes() == before)
        with opendb() as db:
            store.record_attempt(db, "log.md", "failed", "prior failure")
        self.build(full=True)
        self.assertEqual(record("log.md")["status"], "indexed")
        self.assertIsNone(record("log.md")["error"])

    def test_damaged_stored_vector_is_replaced_not_kept(self):
        self.note("log.md", A)
        self.build()
        good = stored_rows()
        with opendb() as db:
            rid = db.execute("SELECT id FROM chunks WHERE chunk_index=1").fetchone()[0]
            db.execute("UPDATE vec_chunks SET embedding=? WHERE rowid=?",
                       (struct.pack(f"{DIM}f", *([float("nan")] * DIM)), rid))
            db.commit()
        self.assertEqual(self.build(full=True)["chunks_embedded"], 1)
        self.assertEqual(stored_rows(), good)

    def test_random_edits_match_a_new_index(self):
        import random
        rng = random.Random(819)
        parts = [f"## Part {i % 6}\nbody {i % 4}\n" for i in range(14)]
        p = self.note("log.md", "".join(parts))
        self.note("other.md", "".join(parts[:3]))
        self.build()
        for step in range(12):
            action, at = rng.choice(["add", "drop", "repeat", "swap", "edit"]), rng.randrange(len(parts))
            if action == "add":
                parts.insert(at, f"## Part {rng.randrange(6)}\nfresh {step}\n\n")
            elif action == "drop" and len(parts) > 4:
                parts.pop(at)
            elif action == "repeat":
                parts.insert(rng.randrange(len(parts)), parts[at])
            elif action == "swap":
                other = rng.randrange(len(parts))
                parts[at], parts[other] = parts[other], parts[at]
            else:
                parts[at] = parts[at].rstrip("\n") + f" edited {step}\n"
            p.write_text("".join(parts))
            self.build()
            with self.subTest(step=step, action=action):
                self.assert_same_as_new_index()

    def test_lexical_edit_matches_a_new_index(self):
        saved = config.CAPABILITIES
        config.CAPABILITIES = frozenset({"graph"})
        try:
            p = self.note("log.md", A)
            self.build()
            before = row_ids("log.md")
            p.write_text(A.replace("bananas", "cherries"))
            self.build()
            self.assertEqual(row_ids("log.md")[0], before[0])
            self.assert_same_as_new_index()
            self.assertEqual((stored_rows()[1], self.ollama.inputs), (0, []))
        finally:
            config.CAPABILITIES = saved

    def test_unchanged_build_leaves_the_database_file_alone(self):
        self.note("log.md", A)
        self.build()
        before = config.DB_PATH.stat().st_mtime_ns, config.DB_PATH.read_bytes()
        self.assertEqual(self.build()["unchanged"], 1)
        self.assertEqual((config.DB_PATH.stat().st_mtime_ns, config.DB_PATH.read_bytes()), before)


def make_v1_db(note_path, rel):
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(config.DB_PATH))
    try:
        db.enable_load_extension(True)
        sqlite_vec.load(db)
        db.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL, "
                   "heading TEXT, text TEXT NOT NULL, mtime REAL NOT NULL, chunk_index INTEGER NOT NULL)")
        db.execute(f"CREATE VIRTUAL TABLE vec_chunks USING vec0(embedding float[{DIM}])")
        cur = db.execute("INSERT INTO chunks (path, heading, text, mtime, chunk_index) "
                         "VALUES (?,?,?,?,0)", (rel, "Old", "legacy text", note_path.stat().st_mtime))
        db.execute("INSERT INTO vec_chunks(rowid, embedding) VALUES (?,?)",
                   (cur.lastrowid, struct.pack(f"{DIM}f", *([0.5] * DIM))))
        db.commit()
    finally:
        db.close()


class MigrationAndStatusTests(VaultTestCase):
    def test_v1_snapshot_is_preserved_but_not_trusted(self):
        p = self.note("old.md", "# Old\n\nlegacy text FAIL_EMBED\n")
        make_v1_db(p, "old.md")
        self.assertEqual(index.index_status()["states"], {"legacy": 1})
        with opendb() as db:                  # pre-FTS rows are keyword-searchable now
            self.assertEqual(db.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts "
                                        "MATCH 'legacy'").fetchall(), [(1,)])
        r, _ = quiet_build()                               # can't verify -> rebuild attempt
        self.assertEqual(r["failed"], 1)
        self.assertEqual(snapshot("old.md"), ([("Old", "legacy text", 0)], 1))  # kept
        p.write_text("# Old\n\nlegacy text\n")
        r, _ = quiet_build()
        self.assertEqual(r["indexed"], 1)
        with opendb() as db:
            self.assertEqual(db.execute("SELECT value FROM meta WHERE key='schema_version'")
                             .fetchone()[0], "2")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM chunks_fts_docsize").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts "
                                        "MATCH 'legacy'").fetchone()[0], 1)
        self.assertEqual(index.index_status()["states"], {"fresh": 1})

    def test_status_states_versions_and_private_logs(self):
        self.note("fresh.md", "# F\n\nfresh words\n")
        dirty = self.note("dirty.md", "# D\n\ndirty words\n")
        sneaky = self.note("sneaky.md", "# S\n\nsneaky words\n")
        gone = self.note("gone.md", "# G\n\ngone words\n")
        report, out = quiet_build()
        for secret in ("fresh", "dirty", "gone", "sneaky", "words"):
            self.assertNotIn(secret, out)
        dirty.write_text("# D\n\nedited words, longer\n")
        same_stat_rewrite(sneaky, "# S\n\nSNEAKY words\n")
        self.note("new.md", "# N\n\nnew\n")
        os.remove(gone)
        s = index.index_status()
        self.assertEqual(s["states"], {"fresh": 1, "dirty": 2, "not_indexed": 1, "orphaned": 1})
        self.assertEqual(s["files_on_disk"], 4)
        self.assertFalse(s["complete"])
        self.assertAlmostEqual(s["coverage"], 1 / 4, places=3)
        self.assertEqual(s["items_total"], 4)
        self.assertEqual(len(index.index_status(limit=1)["items"]), 1)
        one = index.index_status("sneaky.md")
        self.assertEqual(one["state"], "dirty")
        self.assertEqual(one["source_version"], version_of(sneaky.read_bytes()))
        self.assertNotEqual(one["source_version"], one["index_version"])
        self.assertEqual(index.index_status("fresh.md")["index_signature_current"], True)
        self.assertEqual(index.index_status("nope.md")["state"], "unknown")
        config.LOG_PATHS = True
        _, out = quiet_build()
        self.assertIn("dirty.md", out)


if __name__ == "__main__":
    unittest.main()
