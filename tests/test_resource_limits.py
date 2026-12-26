"""Synthetic regressions for admission, evidence ordering and incremental edits."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from support import config, embed, fake_vector, opendb, store
from cortex import index, markdown, vault


class Limits(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.vault = self.root / "vault"
        self.vault.mkdir()
        stack.enter_context(patch.multiple(config, VAULT_PATH=self.vault, DB_PATH=self.root/"index.db"))
        stack.enter_context(patch.object(embed, "_model_digest", return_value="fixture"))
        stack.enter_context(patch.object(embed, "_embed_one", side_effect=fake_vector))
        self.addCleanup(embed.reset_identity_cache)

    def test_replacement_does_not_fetch_nonmatching_blob(self):
        path = self.vault/"small.md"
        path.write_text("old\n")
        index.build(quiet=True)
        path.write_text("new\n")
        with opendb() as db:
            sql = []
            db.set_trace_callback(sql.append)
            self.assertEqual(index.index_file_report(db, path).embedded, 1)
            self.assertFalse(any("LEFT JOIN vec_chunks" in q for q in sql))
            self.assertEqual(db.execute("SELECT text FROM chunks").fetchall(), [("new",)])

    def test_invalid_settings_stop_startup(self):
        for key, value in (("MEMORY", "255999999"), ("MEMORY", "2000000001"),
                           ("CACHE", "-1"), ("CACHE", "250000001"), ("MEMORY", "2GB")):
            run = subprocess.run([sys.executable, "-B", "-c", "import cortex.config"],
                                 env={**os.environ, "CORTEX_"+key+"_BYTES": value},
                                 capture_output=True, text=True)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("CORTEX_"+key+"_BYTES", run.stderr)

    def test_cache_bytes_bypass_clear_and_duplicate_fills(self):
        from cortex import memory
        memory.clear_caches()
        self.addCleanup(memory.clear_caches)
        text = "# Book\n" + "## Section\n猫\n"*20
        with patch.object(config, "CACHE_BYTES", 160000):
            with ThreadPoolExecutor(8) as pool:
                results = list(pool.map(markdown.parse_shared, [text]*32))
            self.assertEqual(len({id(r) for r in results}), 1)
            for n in range(50):
                markdown.parse_shared(text+str(n))
                self.assertLessEqual(memory.cache_info()["bytes"], 160000)
            self.assertIsNot(results[0], markdown.parse_shared(text))
            memory.clear_caches()
            huge = "## tiny\n"*1000
            self.assertEqual(len(markdown.parse_shared(huge).headings), 1000)
            self.assertEqual(memory.cache_info()["bytes"], 0)

    def test_oversize_read_and_failed_build_recover(self):
        from cortex import memory
        path = self.vault/"secret-path.md"
        path.write_text("first\n")
        self.assertTrue(index.build(quiet=True)["complete"])
        with patch.object(memory, "source_limit", return_value=32):
            path.write_text("classified"*50)
            with self.assertRaises(memory.ResourceLimit) as exc:
                vault.read_range(path.name)
            self.assertNotIn("secret", json.dumps(exc.exception.to_dict()))
            with self.assertRaises(memory.ResourceLimit):
                index.build(quiet=True)
            with opendb() as db:
                self.assertEqual(db.execute("SELECT text FROM chunks").fetchall(), [("first",)])
                self.assertFalse(db.in_transaction)
        self.assertTrue(index.build(quiet=True)["complete"])

    def test_complete_cited_passages_under_pressure(self):
        # Two strong leads, followed by nearly tied evidence. The exception
        # names the topic in the body, the longer digression does not.
        for n, body in enumerate(["A"*310, "B"*310, "C"*380, "Café refunds except on Sundays."]):
            (self.vault/f"{n}.md").write_text(f"# 条件\n{body}\r\n")
        def vector(text):
            return [next((.1*i for i in range(4) if chr(65+i)*10 in text), .201)
                    if "search_document:" in text else 0.0] + [0.0]*15
        with patch.object(embed, "_embed_one", side_effect=vector):
            index.build(quiet=True)
            with opendb() as db:
                for question in ("Are Café refunds automatic?", "What are the refund rules?"):
                    hits = store.search(db, embed.embed_query(question), 5)
                    rows = []
                    for hit in hits:
                        row = {key: getattr(hit, key) for key in
                               ("path", "heading", "text", "version", "start_line", "end_line")}
                        if len(json.dumps(rows+[row], ensure_ascii=False, separators=(",", ":"))) <= 1600:
                            rows.append(row)
                    self.assertIn("3.md", [r["path"] for r in rows])
                    self.assertEqual(rows[2]["text"], "Café refunds except on Sundays.\r\n")
                    self.assertEqual(rows[2]["start_line"], 2)

    def test_unicode_exact_budget_and_stale_continuation(self):
        path = self.vault/"Té.md"
        path.write_text("# Notes\n🌸 晚安\n")
        index.build(quiet=True)
        with opendb() as db:
            result = store.semantic_context(db, "晚安", budget=2)
            self.assertTrue(result["partial"])
            handle, = result["omitted"]
            minimum = handle["required_chars"]
            self.assertEqual(store.semantic_context(db, "晚安", budget=minimum-1)["evidence"], [])
            exact = store.semantic_context(db, "晚安", budget=minimum)
            self.assertFalse(exact["partial"])
            self.assertEqual(len(json.dumps(exact["evidence"], ensure_ascii=False,
                                            separators=(",", ":"))), minimum)
            self.assertEqual(exact["chars"], minimum)
            path.write_text("different")
            with self.assertRaises(vault.VersionConflict):
                vault.read_range(handle["path"], handle["start_line"], handle["end_line"],
                                 expected_version=handle["version"])
            self.assertEqual(store.semantic_context(db, "晚安")["evidence"], [])

    def test_protocol_errors_are_structured(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from cortex import http_api, memory, server
        (self.vault/"private.md").write_text("private data")
        sent = []
        handler = object.__new__(http_api._Handler)
        handler._send = lambda status, body: sent.append((status, body))
        err = StringIO()
        with patch.object(memory, "source_limit", return_value=5):
            handler._request(lambda: vault.read_range("private.md"))
            mcp = json.loads(server.get_note_range("private.md"))
            with redirect_stderr(err):
                self.assertEqual(index.main(["build"]), 1)
        self.assertEqual(sent, [(413, mcp)])
        self.assertEqual(json.loads(err.getvalue().splitlines()[-1]), mcp)
        self.assertEqual(mcp["limit_bytes"], 5)
        self.assertNotIn("private", json.dumps(mcp))
        with patch.object(memory, "usage", return_value=memory._WORK):
            handler._request(lambda: self.fail("work admitted"))
        self.assertEqual(sent[-1][0], 503)
        self.assertTrue(sent[-1][1]["retryable"])

    def test_finite_wait_and_cancelled_slots(self):
        from cortex import memory
        def compete():
            with self.assertRaises(memory.ResourceLimit) as exc:
                with memory.operation():
                    self.fail("over-admitted")
            return exc.exception.scope
        with patch.object(memory, "WORKERS", 1):
            with ThreadPoolExecutor(10) as pool, memory.operation():
                attempts = [pool.submit(compete) for _ in range(10)]
                self.assertEqual([a.result(timeout=3) for a in attempts], ["concurrency"]*10)
            with self.assertRaises(KeyboardInterrupt), memory.operation():
                memory.admit("partial", 1000)
                raise KeyboardInterrupt
            self.assertFalse(memory._reserved)
            self.assertFalse(memory._queue)
            self.assertEqual(memory._active, 0)
            with memory.operation():
                self.assertEqual(memory._active, 1)

    def test_watcher_flood_switches_to_reconciliation(self):
        from cortex import watch
        handler = watch._Handler()
        for n in range(1400):
            handler._touch(f"{n}.md")
        self.assertTrue(handler.reconcile)
        self.assertEqual(len(handler._pending), 1024)

    def test_bounded_vector_batches_keep_all_rows_and_allow_zero_cache(self):
        from cortex import memory
        sizes = []
        def batch(texts):
            sizes.append(len(texts))
            return [fake_vector(text) for text in texts]
        memory.clear_caches()
        with patch.multiple(config, CACHE_BYTES=0, EMBED_BATCH=True, EMBED_BATCH_SIZE=4096), \
                patch.object(embed, "_embed_batch", side_effect=batch):
            self.assertIsNot(markdown.parse_shared("test"), markdown.parse_shared("test"))
            (self.vault/"book.md").write_text("".join(f"# {n}\nbody {n}\n" for n in range(160)))
            self.assertEqual(index.build(quiet=True)["chunks_embedded"], 160)
            self.assertEqual(sum(sizes), 160)
            self.assertLessEqual(max(sizes), 64)
            self.assertEqual(memory.cache_info()["bytes"], 0)
            with patch.object(memory, "usage", return_value=memory._WORK-1):
                self.assertEqual(memory.batch_size(), 1)

    def test_write_limits_precede_replace_and_alias_expansion(self):
        from cortex import memory
        path = self.vault/"write.md"
        path.write_text("ok")
        with patch.object(memory, "source_limit", return_value=6):
            with self.assertRaises(memory.ResourceLimit):
                vault.append_note(path.name, "💡")
            with self.assertRaises(memory.ResourceLimit):
                vault.write_note(path.name, "💡💡")
        self.assertEqual(path.read_text(), "ok")
        self.assertEqual(list(self.vault.iterdir()), [path])
        self.assertEqual(vault.split_frontmatter("---\na: &b [2]\nc: *b\n---\n")[0]["c"], [2])
        with self.assertRaises(memory.ResourceLimit):
            vault.split_frontmatter("---\na: &a [*a]\n---\n")

    def test_portable_fallback_and_required_containment(self):
        from cortex import memory
        with patch.object(memory, "_MAX", None), patch.object(sys, "platform", "win32"):
            self.assertGreater(memory.usage(), 0)
            with memory.operation():
                memory.admit("tiny", 10)
        result = subprocess.run([sys.executable, "-B", "-c",
                                 "import cortex.config, sys; sys.platform='win32'; import cortex.memory"],
                                env={**os.environ, "CORTEX_REQUIRE_CONTAINMENT": "1"},
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("CORTEX_REQUIRE_CONTAINMENT", result.stderr)

    def test_complementary_sections_keep_both_sides_and_raw_scores(self):
        path = self.vault/"policy.md"
        path.write_text("# Policy\nReturns are accepted.\n## Exception\nNo returns on special orders.\n")
        index.build(quiet=True)
        with opendb() as db:
            result = store.semantic_context(db, "returns")
            self.assertEqual({r["start_line"] for r in result["evidence"]}, {2, 4})
            self.assertFalse(result["partial"])
            self.assertEqual(len({r["version"] for r in result["evidence"]}), 1)
            with patch.object(config, "IGNORE_GLOBS", ["policy.md"]):
                self.assertEqual(store.semantic_context(db, "returns")["evidence"], [])
        # A compact tangent cannot displace a materially better match.
        hits = [store.Hit("a", "", "lead", 1), store.Hit("b", "", "second", .9),
                store.Hit("c", "", "long"*200, .8), store.Hit("d", "", "returns", .6)]
        self.assertEqual([h.score for h in store._semantic_order(hits, "returns")], [1, .9, .8, .6])
