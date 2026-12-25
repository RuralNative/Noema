"""Groups 1-3: markdown structure, bounded reads, outlines, literal search context."""
from __future__ import annotations

import os
import re
import unittest
from unittest.mock import patch

import support  # noqa: F401  (isolates config before cortex imports)
from support import VaultTestCase

from cortex import markdown, vault

DOC = """---
title: Sample
tags: [demo]
---
Preamble line.

# Alpha

Alpha body.

## Notes

first notes

```bash
# not a heading
echo hi
```

## Notes

second notes

# Café Ünïcode ##

~~~
## also not a heading
~~~
tail
"""


class StructureTests(unittest.TestCase):
    def test_frontmatter_fences_and_duplicates(self):
        st = markdown.parse(DOC)
        self.assertEqual(st.frontmatter, (1, 4))
        titles = [(h.level, h.title, h.line) for h in st.headings]
        self.assertEqual(titles, [(1, "Alpha", 7), (2, "Notes", 11), (2, "Notes", 20),
                                  (1, "Café Ünïcode", 24)])
        a, n1, n2, c = st.headings
        self.assertEqual((n1.occurrence, n2.occurrence), (1, 2))
        self.assertEqual((n1.anchor, n2.anchor), ("notes", "notes-1"))
        self.assertEqual(n1.path, ["Alpha", "Notes"])
        self.assertEqual(a.end_line, 23)                 # includes both sub-sections
        self.assertEqual(a.body_end_line, 10)            # stops at the first child
        self.assertEqual(c.end_line, len(st.lines))
        self.assertIn(16, st.code_lines)                 # "# not a heading"
        self.assertEqual(c.anchor, "café-ünïcode")

    def test_unicode_matching_is_normalisation_insensitive(self):
        decomposed = "Café Ünïcode"                 # e + combining acute
        st = markdown.parse(DOC)
        self.assertEqual([h.line for h in st.find(decomposed.upper())], [24])
        self.assertEqual([h.line for h in st.find("Alpha > Notes")], [11, 20])

    def test_heading_at(self):
        st = markdown.parse(DOC)
        self.assertIsNone(st.heading_at(2))              # frontmatter
        self.assertIsNone(st.heading_at(5))              # preamble
        self.assertEqual(st.heading_at(13).ordinal, 2)
        self.assertEqual(st.heading_at(22).ordinal, 3)

    def test_anchor_slugs_stay_unique_on_collisions(self):
        st = markdown.parse("# X\n# X\n# X-1\n# X\n")
        anchors = [h.anchor for h in st.headings]
        self.assertEqual(len(set(anchors)), 4, anchors)
        self.assertEqual(anchors[:2], ["x", "x-1"])

    def test_unclosed_fence_runs_to_eof(self):
        st = markdown.parse("# A\n```\n# B\n")
        self.assertEqual([h.title for h in st.headings], ["A"])


class BoundedReadTests(VaultTestCase):
    def setUp(self):
        super().setUp()
        self.note("doc.md", DOC)

    def test_unbounded_compat(self):
        r = vault.read_range("doc.md")
        self.assertEqual(r["content"], DOC)
        self.assertEqual(r["total_lines"], len(DOC.splitlines()))
        self.assertTrue(r["eof"])
        self.assertFalse(r["truncated"])
        self.assertIsNone(r["next_start_line"])
        self.assertEqual(vault.read_any("doc.md"), DOC)   # get_note unchanged

    def test_line_range(self):
        r = vault.read_range("doc.md", 7, 9)
        self.assertEqual(r["content"], "# Alpha\n\nAlpha body.\n")
        self.assertEqual((r["start_line"], r["end_line"], r["returned_lines"]), (7, 9, 3))
        self.assertFalse(r["truncated"])
        self.assertFalse(r["eof"])

    def test_max_chars_pages_without_gaps(self):
        parts, start, version = [], 1, ""
        for _ in range(100):
            r = vault.read_range("doc.md", start, 0, 40, version)
            self.assertLessEqual(r["returned_chars"], 40)
            version = r["version"]
            parts.append(r["content"])
            if r["next_start_line"] is None:
                break
            self.assertEqual(r["truncated_by"], "max_chars")
            self.assertEqual(r["next_start_line"], r["end_line"] + 1)
            start = r["next_start_line"]
        self.assertEqual("".join(parts), DOC)

    def test_bound_smaller_than_first_line_is_refused_without_content(self):
        self.note("long.md", "short\n" + "x" * 100 + "\nshort\n")
        with self.assertRaises(vault.BoundTooSmall) as cm:
            vault.read_range("long.md", 2, 0, 10)
        d = cm.exception.to_dict()
        self.assertEqual((d["error"], d["line"], d["required_max_chars"]),
                         ("bound_too_small", 2, 101))
        self.assertNotIn("content", d)
        r = vault.read_range("long.md", 1, 0, 10)          # stops BEFORE the long line
        self.assertEqual((r["content"], r["next_start_line"]), ("short\n", 2))
        r = vault.read_range("long.md", 2, 2, d["required_max_chars"])   # retry succeeds
        self.assertEqual(r["content"], "x" * 100 + "\n")

    def test_version_mismatch_refuses_continuation(self):
        r = vault.read_range("doc.md", 1, 3)
        self.note("doc.md", DOC + "changed\n")
        with self.assertRaises(vault.VersionConflict):
            vault.read_range("doc.md", 4, 6, 0, r["version"])

    def test_bad_bounds(self):
        for args in ((0, 0), (5, 2), (500, 0)):
            with self.assertRaises(vault.VaultError):
                vault.read_range("doc.md", *args)

    def test_path_safety(self):
        outside = self.tmp / "secret.md"
        outside.write_text("nope")
        for bad in ("../secret.md", str(outside), ".obsidian/app.md"):
            with self.assertRaises(vault.VaultError):
                vault.read_range(bad)
        os.symlink(outside, self.vault / "link.md")
        with self.assertRaises(vault.VaultError):
            vault.read_range("link.md")


class OutlineTests(VaultTestCase):
    def test_outline_bounds(self):
        self.note("doc.md", DOC)
        o = vault.outline("doc.md")
        self.assertEqual(o["total_headings"], 4)
        self.assertEqual(o["frontmatter"], {"start_line": 1, "end_line": 4})
        h = o["headings"][1]
        self.assertEqual((h["ordinal"], h["breadcrumb"], h["start_line"], h["end_line"]),
                         (2, "Alpha > Notes", 11, 19))
        self.assertEqual(h["lines"], 9)
        self.assertGreater(h["chars"], 0)
        o2 = vault.outline("doc.md", max_headings=1, max_depth=1)
        self.assertEqual((o2["total_headings"], o2["returned_headings"], o2["truncated"]),
                         (2, 1, True))

    def test_get_section_duplicates_and_fences(self):
        self.note("doc.md", DOC)
        self.assertEqual(vault.get_section("doc.md", "notes"), "first notes\n\n```bash\n# not a heading\necho hi\n```")
        self.assertEqual(vault.get_section("doc.md", "Notes", 2), "second notes")
        with self.assertRaises(vault.VaultError):
            vault.get_section("doc.md", "not a heading")
        with self.assertRaises(vault.VaultError):
            vault.get_section("doc.md", "Notes", 3)


class SearchTextContextTests(VaultTestCase):
    def test_context_from_same_source(self):
        self.note("doc.md", DOC)
        self.note("sub/other.md", "# Other\nnotes here\n")
        hits = vault.search_text("notes")
        by = {(h.path, h.line): h for h in hits}
        h = by[("doc.md", 13)]
        self.assertEqual(h.text, "first notes")
        self.assertEqual((h.heading, h.heading_line, h.heading_ordinal), ("Alpha > Notes", 11, 2))
        self.assertEqual(h.version, markdown.version_of((self.vault / "doc.md").read_bytes()))
        self.assertEqual(h.to_dict()["source"], "file")
        code = vault.search_text("not a heading")[0]
        self.assertTrue(code.in_code)
        fm = vault.search_text("demo")[0]
        self.assertTrue(fm.in_frontmatter)
        self.assertEqual(fm.heading, "")

    def test_matches_line_by_line_reference(self):
        """Faster scanning must return what checking every line returns."""
        notes = {
            "a.md": "# One\nKelvin kelvin aaa\r\n\n## Two\x0cform feed kelvin\u2028split KELVIN\n",
            "b.md": "# \u212aelvin sign\nstra\u00dfe \u017fun \u0130stanbul\n```\nkelvin\n```\nkel\nvin",
            "c/d.md": "---\nalias: kelvin\n---\nplain\n", "c/empty.md": "", "c/bad.md": None,
        }
        for rel, text in notes.items():
            self.note(rel, text or "")
        (self.vault / "c/bad.md").write_bytes(b"\xff kelvin \xfe\n")

        def reference(query, regex, case_sensitive, k):
            pattern = re.compile(query if regex else re.escape(query), 0 if case_sensitive else re.IGNORECASE)
            found = []
            for rel in sorted(notes):
                data = (self.vault / rel).read_bytes()
                text = data.decode("utf-8", errors="replace")
                st = markdown.parse(text)
                for i, line in enumerate(text.splitlines(), 1):
                    m = pattern.search(line)
                    if m:
                        h, at = st.heading_at(i), max(0, m.start() - 70)
                        found.append((rel, i, line[at:at + 200].strip(), h.path if h else [],
                                      i in st.code_lines, st.in_frontmatter(i), markdown.version_of(data)))
            return found[:k]

        for query, regex in (("kelvin", 0), ("KELVIN", 0), ("aa", 0), ("\u212a", 0), ("s", 0), ("\u017f", 0),
                             ("i", 0), ("\u0130", 0), ("\ufffd", 0), ("kel\nvin", 0), ("n\u2028s", 0), ("", 0),
                             ("absent", 0), ("k.l", 0), ("^k", 1), ("n$", 1), ("k.l", 1)):
            for case_sensitive in (False, True):
                for k in (1, 3, 50):
                    with self.subTest(query=query, regex=regex, case_sensitive=case_sensitive, k=k):
                        hits = vault.search_text(query, bool(regex), case_sensitive, k=k)
                        self.assertEqual([(h.path, h.line, h.text, h.heading_path, h.in_code,
                                           h.in_frontmatter, h.version) for h in hits],
                                         reference(query, regex, case_sensitive, k))

    def test_listing_matches_disk_rules(self):
        for rel in ("b.md", "a/z.md", "a/B.MD", "a.md", "a/n.txt", ".obsidian/x.md", "Templates/t.md"):
            self.note(rel, "x\n")
        (self.vault / "folder.md").mkdir()
        os.symlink(self.vault / "b.md", self.vault / "link.md")
        os.symlink(self.vault / "a", self.vault / "linked")
        self.assertEqual(list(vault.iter_notes()), ["a.md", "a/B.MD", "a/z.md", "b.md"])
        self.assertEqual(list(vault.iter_notes("a")), ["a/B.MD", "a/z.md"])
        self.assertEqual(list(vault.iter_notes(include_links=True)),
                         ["a.md", "a/B.MD", "a/z.md", "b.md", "link.md"])

    def test_literal_scan_checks_the_root_once_and_reads_large_notes(self):
        from pathlib import Path
        from cortex import config, recall

        for i in range(8):
            self.note(f"team/{i}.md", "found\n")
        self.note("large.md", "x" * 80 + " found\n")
        with patch.object(config, "MAX_INDEX_FILE_BYTES", 32):
            with patch.object(Path, "resolve", autospec=True, side_effect=Path.resolve) as checks:
                hits = vault.search_text("found")
            self.assertEqual(len(hits), 9)
            if recall._DIRECTORY_READS:
                self.assertLess(checks.call_count, len(hits))
            with patch.object(recall, "_DIRECTORY_READS", False):
                self.assertEqual(vault.search_text("found"), hits)
        with patch.object(config, "IGNORE_GLOBS", ["team/**"]):
            self.assertEqual([h.path for h in vault.search_text("found")], ["large.md"])

    def test_literal_scan_rechecks_paths_after_listing(self):
        self.note("team/doc.md", "found\n")
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "doc.md").write_text("found outside\n")
        listed = list(vault.iter_notes())
        (self.vault / "team").rename(self.vault / "old")
        os.symlink(outside, self.vault / "team")
        with patch.object(vault, "iter_notes", return_value=listed):
            try:
                hits = vault.search_text("found")
            except vault.VaultError:
                return
            self.assertEqual(hits, [])

    def test_reused_structure_follows_the_bytes(self):
        text = DOC.replace("tail", "text no other test parses")
        p = self.note("doc.md", text)
        with patch.object(markdown, "parse", wraps=markdown.parse) as parse:
            first = vault.outline("doc.md")
            first["headings"][1]["path"].append("changed by caller")
            vault.search_text("first notes")[0].heading_path.append("changed by caller")
            self.assertEqual(vault.outline("doc.md")["headings"][1]["path"], ["Alpha", "Notes"])
            self.assertEqual(vault.search_text("first notes")[0].heading_path, ["Alpha", "Notes"])
            self.assertEqual(vault.get_section("doc.md", "Notes", 2), "second notes")
            self.assertEqual(parse.call_count, 1)
            stat = p.stat()
            p.write_text(text.replace("# Alpha", "# Gamma"))        # same size and mtime
            os.utime(p, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            self.assertEqual(vault.outline("doc.md")["headings"][0]["title"], "Gamma")
            self.assertEqual(vault.search_text("first notes")[0].heading_path, ["Gamma", "Notes"])

    def test_folder_and_k_semantics_preserved(self):
        self.note("doc.md", DOC)
        self.note("sub/other.md", "# Other\nnotes here\n")
        self.assertEqual({h.path for h in vault.search_text("notes", folder="sub")}, {"sub/other.md"})
        self.assertEqual(len(vault.search_text("notes", k=2)), 2)


if __name__ == "__main__":
    unittest.main()
