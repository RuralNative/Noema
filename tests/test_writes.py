"""Group 4: participating (version-checked) writes."""
from __future__ import annotations

import json
import os
import stat
import threading
import unittest
import urllib.error
import urllib.request

import support  # noqa: F401
from support import VaultTestCase

from cortex import http_api, vault
from cortex.markdown import version_of

BODY = "---\nstatus: draft\n---\n# Plan\n\nstep one\n\n## Log\n\nentry\n"


class ParticipatingWriteTests(VaultTestCase):
    def setUp(self):
        super().setUp()
        self.p = self.note("plan.md", BODY)
        self.v0 = version_of(BODY.encode())

    def assert_untouched(self):
        self.assertEqual(self.p.read_text(), BODY)
        self.assertFalse((self.vault / ".trash").exists(), "stale write left a backup")

    def test_stale_writes_refused_for_every_tool(self):
        stale = version_of(b"something else")
        calls = [
            lambda: vault.write_note("plan.md", "new", True, stale),
            lambda: vault.append_note("plan.md", "more", stale),
            lambda: vault.patch_section("plan.md", "Log", "x", "append", stale),
            lambda: vault.set_frontmatter("plan.md", "status", "done", stale),
        ]
        for call in calls:
            with self.assertRaises(vault.VersionConflict) as cm:
                call()
            d = cm.exception.to_dict()
            self.assertEqual(d["current_version"], self.v0)
            self.assertFalse(d["written"])
            self.assert_untouched()

    def test_matching_version_writes_and_returns_new_version(self):
        r = vault.append_note("plan.md", "tail\n", self.v0)
        self.assertEqual(r["version"], version_of(self.p.read_bytes()))
        r2 = vault.patch_section("plan.md", "Log", "entry two", "append", r["version"])
        r3 = vault.set_frontmatter("plan.md", "status", "done", r2["version"])
        r4 = vault.write_note("plan.md", "# Replaced\n", True, r3["version"])
        self.assertEqual(self.p.read_text(), "# Replaced\n")
        self.assertEqual(r4["version"], version_of(b"# Replaced\n"))
        self.assertIn("backup", r4)

    def test_create_only(self):
        with self.assertRaises(vault.VersionConflict):
            vault.write_note("plan.md", "x", True, vault.ABSENT)
        self.assert_untouched()
        r = vault.write_note("fresh.md", "hello\n", True, vault.ABSENT)
        self.assertEqual(r["action"], "created")
        with self.assertRaises(vault.VersionConflict):
            vault.append_note("other.md", "x", self.v0)       # expected a version, absent
        self.assertFalse((self.vault / "other.md").exists())

    def test_legacy_unconditional_writes_unchanged(self):
        vault.append_note("plan.md", "free append")
        self.assertTrue(self.p.read_text().endswith("free append"))
        vault.write_note("plan.md", "over")
        self.assertEqual(self.p.read_text(), "over")

    def test_bad_expected_version(self):
        with self.assertRaises(vault.VaultError):
            vault.write_note("plan.md", "x", True, "v1")
        self.assert_untouched()

    def test_race_between_check_and_rename_is_refused(self):
        real = vault._atomic_write

        def sneaky(full, content, guard=None):
            full.write_text("external editor won\n")   # lands mid-write
            return real(full, content, guard)

        vault._atomic_write = sneaky
        try:
            with self.assertRaises(vault.VersionConflict):
                vault.append_note("plan.md", "mine", self.v0)
        finally:
            vault._atomic_write = real
        self.assertEqual(self.p.read_text(), "external editor won\n")
        self.assertEqual([p.name for p in self.vault.iterdir() if p.name.endswith(".tmp")], [])

    def test_concurrent_writers_with_same_version_exactly_one_wins(self):
        results, errors = [], []

        def worker(i):
            try:
                results.append(vault.append_note("plan.md", f"writer {i}\n", self.v0))
            except vault.VersionConflict as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 7)
        self.assertEqual(self.p.read_text().count("writer "), 1)

    def test_permissions_preserved_and_boundaries_kept(self):
        os.chmod(self.p, 0o600)
        vault.append_note("plan.md", "x", self.v0)
        self.assertEqual(stat.S_IMODE(self.p.stat().st_mode), 0o600)
        for bad in ("../escape.md", ".obsidian/x.md", ".trash/x.md"):
            with self.assertRaises(vault.VaultError):
                vault.write_note(bad, "x", True, vault.ABSENT)
        self.assertFalse((self.tmp / "escape.md").exists())
        locks = list((self.tmp / "locks").iterdir())
        self.assertTrue(locks)
        self.assertTrue(all("plan" not in p.name for p in locks))   # no note names leak


class LockParticipationTests(VaultTestCase):
    def _blocked_while_locked(self, lock_path, op):
        """Run `op` in a thread while `lock_path` is locked; it must wait."""
        done = threading.Event()
        errors = []

        def run():
            try:
                op()
            except Exception as e:      # noqa: BLE001
                errors.append(e)
            done.set()

        with vault._write_lock(lock_path):
            t = threading.Thread(target=run)
            t.start()
            self.assertFalse(done.wait(0.3), "writer did not wait for the note lock")
        t.join(5)
        self.assertTrue(done.is_set())
        return errors

    def test_move_locks_source_and_destination(self):
        self.note("a.md", "x\n")
        errs = self._blocked_while_locked(self.vault / "a.md",
                                          lambda: vault.move_note("a.md", "b.md", False))
        self.assertEqual(errs, [])
        self.assertTrue((self.vault / "b.md").exists())
        self.note("c.md", "y\n")
        errs = self._blocked_while_locked(self.vault / "d.md",
                                          lambda: vault.move_note("c.md", "d.md", False))
        self.assertEqual(errs, [])

    def test_attachment_and_delete_writes_lock(self):
        errs = self._blocked_while_locked(self.vault / "attachments" / "p.png",
                                          lambda: vault.write_bytes("attachments/p.png", b"\x89"))
        self.assertEqual(errs, [])
        self.note("gone.md", "z\n")
        self.assertEqual(self._blocked_while_locked(self.vault / "gone.md",
                                                    lambda: vault.delete_note("gone.md")), [])

    def test_path_revalidated_after_waiting_for_lock(self):
        p = self.note("n.md", "one\n")
        outside = self.tmp / "outside"
        outside.mkdir()

        def swap_then_append():
            vault.append_note("sub/n.md", "two\n")

        (self.vault / "sub").mkdir()
        target = self.vault / "sub" / "n.md"
        target.write_text("one\n")
        with vault._write_lock(target.resolve()):
            t = threading.Thread(target=lambda: self.errs.append(self._try(swap_then_append)))
            self.errs = []
            t.start()
            # While the writer waits, the folder becomes a symlink out of the vault.
            os.rename(self.vault / "sub", self.tmp / "sub-old")
            os.symlink(outside, self.vault / "sub")
        t.join(5)
        self.assertIsInstance(self.errs[0], vault.VaultError)
        self.assertFalse((outside / "n.md").exists())
        self.assertEqual(p.read_text(), "one\n")

    @staticmethod
    def _try(fn):
        try:
            fn()
        except Exception as e:          # noqa: BLE001
            return e
        return None


class HttpConflictTests(VaultTestCase):
    def test_http_write_409(self):
        p = self.note("n.md", "one\n")
        srv = http_api.start_in_thread(0)
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            def post(route, payload):
                req = urllib.request.Request(base + route, json.dumps(payload).encode(),
                                             {"Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(req) as r:
                        return r.status, json.loads(r.read())
                except urllib.error.HTTPError as e:
                    with e:
                        return e.code, json.loads(e.read())

            code, body = post("/append", {"path": "n.md", "content": "two",
                                          "expected_version": version_of(b"stale")})
            self.assertEqual((code, body["error"]), (409, "version_conflict"))
            self.assertEqual(p.read_text(), "one\n")
            code, body = post("/write", {"path": "n.md", "content": "three\n",
                                         "expected_version": version_of(b"one\n")})
            self.assertEqual(code, 200)
            self.assertEqual(body["version"], version_of(b"three\n"))
            with urllib.request.urlopen(base + "/note?path=n.md&start=1&max_chars=6") as r:
                rng = json.loads(r.read())
            self.assertEqual((rng["content"], rng["total_lines"]), ("three\n", 1))
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(base + "/note?path=n.md&start=1&max_chars=3")
            with cm.exception as e:
                body = json.loads(e.read())
            self.assertEqual((e.code, body["error"], body["required_max_chars"]),
                             (400, "bound_too_small", 6))
            self.assertNotIn("content", body)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
