"""Regression: re-indexing a note stored by pre-FTS (schema v1) Cortex.

Upstream's FTS backfill tested `count(*)` on the external-content fts5 table,
which reads the content table, so it never backfilled; deleting such a row then
failed with "database disk image is malformed". (Rename to
test_store_migration.py when convenient.)
"""
import unittest

import support  # noqa: F401
from support import VaultTestCase, opendb
from test_indexing import make_v1_db

from cortex import store


class LegacyReplaceTests(VaultTestCase):
    def test_replace_row_from_pre_fts_database(self):
        p = self.note("old.md", "# Old\n\nlegacy text\n")
        make_v1_db(p, "old.md")
        with opendb() as db:
            store.replace_file(db, "old.md", [("old.md", "Old", "fresh words", 1.0, 0)],
                               [[0.1] * 16], [None], version="v", mtime=1.0, size=1,
                               model="m", signature="s")
            self.assertEqual(db.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts "
                                        "MATCH 'legacy'").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts "
                                        "MATCH 'fresh'").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
