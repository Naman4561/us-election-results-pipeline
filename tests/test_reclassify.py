"""Relabelling a source's earlier test publications as unofficial."""

import unittest

from test_adopt import NEW, OLD, Fixture

from election_pipeline.deployment import reclassify


class ReclassifyTests(Fixture):
    def statuses(self, source):
        rows = self.conn.execute(
            "SELECT status, count(*) AS n FROM serving.publications WHERE source_id = %s"
            " GROUP BY status",
            (source,),
        ).fetchall()
        return {row["status"]: row["n"] for row in rows}

    def lay_out_tests(self):
        """Old id: two test publications to relabel, one with an unofficial twin, one official.
        The new id has a test publication of its own, which these must never touch."""
        self.snapshot(self.conn, OLD, 1, publications=("test",))
        self.snapshot(self.conn, OLD, 2, publications=("test",))
        _, twin = self.snapshot(self.conn, OLD, 3, publications=("test", "unofficial"))
        self.twin = twin[0]
        self.snapshot(self.conn, OLD, 4, publications=("official",))
        self.snapshot(self.conn, NEW, 5, publications=("test",))

    def test_a_dry_run_counts_what_would_move_and_changes_nothing(self):
        self.lay_out_tests()
        found = reclassify.plan(self.conn, OLD)
        self.assertEqual((found["test_publications"], found["to_relabel"]), (3, 2))
        self.assertEqual(found["left_as_test"], [str(self.twin)])
        self.assertEqual(self.statuses(OLD), {"test": 3, "unofficial": 1, "official": 1})

    def test_apply_relabels_only_this_sources_test_publications_that_have_no_twin(self):
        self.lay_out_tests()
        done = reclassify.apply(self.db, OLD)
        self.assertEqual(done["outcome"], "relabelled")
        self.assertEqual(done["relabelled"], 2)
        self.assertEqual(done["left_as_test"], [str(self.twin)])
        self.assertEqual(self.statuses(OLD), {"test": 1, "unofficial": 3, "official": 1})
        self.assertEqual(self.statuses(NEW), {"test": 1})
        self.assertEqual(reclassify.apply(self.db, OLD)["outcome"], "unchanged")

    def test_a_live_test_publication_and_an_unknown_source_are_refused(self):
        self.lay_out_tests()
        live = self.conn.execute(
            "SELECT publication_id FROM serving.publications WHERE source_id = %s", (NEW,)
        ).fetchone()["publication_id"]
        self.conn.execute(
            "INSERT INTO serving.current_publications (source_id, publication_id) VALUES (%s, %s)",
            (NEW, live),
        )
        with self.assertRaisesRegex(ValueError, "mark-unofficial"):
            reclassify.plan(self.conn, NEW)
        with self.assertRaisesRegex(ValueError, "not a known source"):
            reclassify.plan(self.conn, "no_such_source")


if __name__ == "__main__":
    unittest.main()
