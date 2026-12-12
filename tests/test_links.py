"""Group 8: dry-run link and anchor validation."""
from __future__ import annotations

import os
import unittest

import support  # noqa: F401
from support import VaultTestCase

from cortex import links, markdown, vault

SRC = """---
related: "[[Target]]"
---
# Source

Good: [[Target]] [[Target#Section One]] [[Target#Parent#Child]] [[Target#^blk1]]
Alias: [[Target|shown]] and [[folder/Deep]] and ![[pic.png]] and [[#Local Heading]]
Table: | [[Target\\|alias]] |
Bad: [[Nowhere]] [[Target#No Such]] [[Target#^nope]] [[Dup]] [[Target#Twice]]
Md: [ok](Target.md#section-one) [ok2](folder/Deep.md) [ok3](Target.md#Section%20One)
Md bad: [x](missing.md) [y](../../outside.md) [z](Target.md#nope) [w](<folder/Deep.md#Gone>)
Ext: [site](https://example.com/a.md) [mail](mailto:someone@example.com)
Code: `[[Nowhere Inline]]`

```
[[Nowhere In Fence]] [bad](nofile.md)
```

## Local Heading
"""

TARGET = """# Section One

text ^blk1

# Parent

## Child

## Twice

## Twice
"""


class LinkCheckTests(VaultTestCase):
    def setUp(self):
        super().setUp()
        self.note("Source.md", SRC)
        self.note("Target.md", TARGET)
        self.note("folder/Deep.md", "# Deep\n")
        self.note("pic.png", "not really a png")
        self.note("a/Dup.md", "x")
        self.note("b/Dup.md", "y")

    def kinds(self, r):
        return sorted((i["kind"], i["target"], i["anchor"]) for i in r["issues"])

    def test_findings(self):
        before = {p: p.read_bytes() for p in self.vault.rglob("*") if p.is_file()}
        r = links.check_links(path="Source.md")
        self.assertEqual(self.kinds(r), sorted([
            ("missing_target", "Nowhere", None),
            ("missing_anchor", "Target", "No Such"),
            ("missing_block", "Target", "^nope"),
            ("ambiguous_target", "Dup", None),
            ("duplicate_anchor", "Target", "Twice"),
            ("missing_target", "missing.md", None),
            ("escapes_vault", "../../outside.md", None),
            ("missing_anchor", "Target.md", "nope"),
            ("missing_anchor", "folder/Deep.md", "Gone"),
        ]))
        amb = next(i for i in r["issues"] if i["kind"] == "ambiguous_target")
        self.assertEqual(amb["candidates"], ["a/Dup.md", "b/Dup.md"])
        self.assertEqual(amb["severity"], "warning")
        self.assertEqual(r["external_links_skipped"], 2)
        self.assertEqual((r["errors"], r["warnings"]), (7, 2))
        self.assertTrue(r["dry_run"])
        after = {p: p.read_bytes() for p in self.vault.rglob("*") if p.is_file()}
        self.assertEqual(before, after)                     # nothing rewritten

    def test_line_numbers_and_limits(self):
        r = links.check_links(path="Source.md", limit=2)
        self.assertEqual((len(r["issues"]), r["issues_total"], r["truncated"]), (2, 9, True))
        first = links.check_links(path="Source.md")["issues"][0]
        self.assertEqual(first["line"], 9)

    def test_relative_markdown_links_from_subfolder(self):
        self.note("folder/Rel.md", "[up](../Target.md#parent) [side](Deep.md) [root](/Target.md)\n")
        self.assertEqual(links.check_links(path="folder/Rel.md")["issues_total"], 0)

    def test_whole_vault_and_boundaries(self):
        r = links.check_links()
        self.assertEqual(r["notes_checked"], 5)
        outside = self.tmp / "Outside.md"
        outside.write_text("# Secret\n")
        (self.vault / "Outside.md").symlink_to(outside)
        self.note("Uses.md", "[[Outside#Secret]]\n")
        r = links.check_links()                             # must not raise or read it
        kinds = {(i["source"], i["kind"]) for i in r["issues"]}
        self.assertIn(("Uses.md", "escapes_vault"), kinds)
        self.assertEqual((r["notes_considered"], r["notes_checked"]), (7, 6))
        self.assertFalse(r["complete"])
        with self.assertRaises(vault.VaultError):
            links.check_links(path="../x.md")
        with self.assertRaises(vault.VaultError):
            links.check_links(path="absent.md")


class LinkEdgeCaseTests(VaultTestCase):
    def setUp(self):
        super().setUp()
        self.note("Target.md", TARGET)

    def issues(self, rel):
        return sorted((i["kind"], i["link"]) for i in links.check_links(path=rel)["issues"])

    def test_empty_and_malformed_anchors_are_findings_not_crashes(self):
        self.note("S.md", "[[Target# ]] [[Target##]] [[Target#Parent##Child]] [[Target#^]] "
                          "[ok](Target.md#) [[Target#Parent]]\n")
        st = markdown.parse(TARGET)
        self.assertEqual(links._match_anchor(st, ["|^[]"], False), ("malformed_anchor", []))
        self.assertEqual(self.issues("S.md"), sorted([
            ("malformed_anchor", "[[Target# ]]"),
            ("malformed_anchor", "[[Target##]]"),
            ("malformed_anchor", "[[Target#Parent##Child]]"),
            ("malformed_anchor", "[[Target#^]]"),
        ]))

    def test_every_resolved_target_must_stay_inside_the_vault(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "Ext.md").write_text("# Secret\n")
        (outside / "ext.png").write_bytes(b"png")
        (outside / "x.md").write_text("# X\n")
        (self.vault / "Ext.md").symlink_to(outside / "Ext.md")        # note symlink
        (self.vault / "ext.png").symlink_to(outside / "ext.png")      # asset symlink
        (self.vault / "linked").symlink_to(outside, target_is_directory=True)  # folder
        self.note("S.md", "[[Ext]] ![[ext.png]] [m](Ext.md) [d](linked/x.md) [[linked/x]] "
                          "[r](/linked/x.md)\n")
        kinds = self.issues("S.md")
        self.assertEqual([k for k, _ in kinds], ["escapes_vault"] * 6, kinds)
        r = links.check_links()
        self.assertIn({"source": "Ext.md", "reason": "escapes_vault"}, r["skipped"])
        self.assertFalse(r["complete"])

    def test_unreadable_sources_and_targets_are_disclosed(self):
        bad = self.note("Bad.md", "[[Target]]\n")
        os.chmod(bad, 0)
        self.note("Latin.md", "x")
        (self.vault / "Latin.md").write_bytes(b"caf\xe9 [[Nowhere]]\n")   # not UTF-8
        self.note("S.md", "[[Bad#Heading]] [[Latin#H]]\n")
        try:
            r = links.check_links()
            kinds = self.issues("S.md")
        finally:
            os.chmod(bad, 0o644)
        self.assertEqual((r["notes_considered"], r["notes_checked"], r["notes_skipped"]), (4, 2, 2))
        self.assertEqual(sorted(s["reason"] for s in r["skipped"]),
                         ["PermissionError", "UnicodeDecodeError"])
        self.assertFalse(r["complete"])
        self.assertEqual([k for k, _ in kinds], ["unreadable_target", "unreadable_target"])
        self.assertTrue(links.check_links(path="Target.md")["complete"])

    def test_markdown_slug_takes_precedence_over_heading_text(self):
        self.note("T.md", "# X\n# X\n# X-1\n")
        st = markdown.parse((self.vault / "T.md").read_text())
        kind, hits = links._match_anchor(st, ["x-1"], md_link=True)     # GitHub slug
        self.assertEqual((kind, [h.line for h in hits]), (None, [2]))
        kind, hits = links._match_anchor(st, ["x-1-1"], md_link=True)
        self.assertEqual((kind, [h.line for h in hits]), (None, [3]))
        kind, hits = links._match_anchor(st, ["X-1"], md_link=False)    # wikilink: text
        self.assertEqual((kind, [h.line for h in hits]), (None, [3]))
        kind, hits = links._match_anchor(st, ["X"], md_link=False)
        self.assertEqual((kind, [h.line for h in hits]), ("duplicate_anchor", [1, 2]))
        self.note("S.md", "[a](T.md#x-1) [b](T.md#x-1-1) [c](T.md#X-1) [[T#X-1]]\n")
        self.assertEqual(self.issues("S.md"), [])


if __name__ == "__main__":
    unittest.main()
