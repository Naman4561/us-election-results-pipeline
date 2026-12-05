"""Retiring a replaced source's id: out of the live publications, everything else kept."""

import unittest
from datetime import datetime, timezone

from test_adopt import NEW, OLD, Fixture, idle_lock

from election_pipeline.deployment import adopt, retire


class RetireTests(Fixture):
    def prepare(self, adopt_all=True):
        """The usual layout, adopted, with the old id live and the new id configured."""
        self.lay_out(self.conn)
        run = self.job(self.conn)
        if adopt_all:
            adopt.apply(self.db, self.data, self.control, OLD, NEW, run, worker_lock=idle_lock)
        live = self.conn.execute(
            "SELECT publication_id FROM serving.publications WHERE source_id = %s"
            " ORDER BY published_at DESC LIMIT 1",
            (OLD,),
        ).fetchone()["publication_id"]
        self.conn.execute(
            "INSERT INTO serving.current_publications (source_id, publication_id) VALUES (%s, %s)",
            (OLD, live),
        )
        self.old_live = live
        self.configured, self.catalog = {NEW}, {NEW}

    def plan(self, **changes):
        arguments = {"configured": self.configured, "in_catalog": self.catalog, **changes}
        return retire.plan(
            self.conn, OLD, NEW, arguments["configured"], arguments["in_catalog"], self.data
        )

    def apply(self, **keywords):
        return retire.apply(self.db, OLD, NEW, self.configured, self.catalog, self.data, **keywords)

    def live_row(self, source):
        row = self.conn.execute(
            "SELECT publication_id FROM serving.current_publications WHERE source_id = %s",
            (source,),
        ).fetchone()
        return row["publication_id"] if row else None

    def test_a_ready_source_has_no_conflicts_and_shows_its_live_publication(self):
        self.prepare()
        found = self.plan()
        self.assertEqual(found["conflicts"], [])
        self.assertEqual(found["live_publication"], str(self.old_live))
        self.assertGreater(found["adopted"], 0)
        self.assertEqual(found["adoptable_left"], 0)

    def test_a_live_source_is_refused(self):
        self.prepare()
        for name, kwargs in (
            ("configured", {"configured": {NEW, OLD}}),
            ("catalog", {"in_catalog": {NEW, OLD}}),
        ):
            with self.subTest(still_in=name):
                self.assertTrue(any("live source" in c for c in self.plan(**kwargs)["conflicts"]))

    def test_the_successor_must_be_a_configured_catalogued_source(self):
        self.prepare()
        self.assertTrue(
            any(
                "successor" in c for c in self.plan(configured=set(), in_catalog=set())["conflicts"]
            )
        )

    def test_a_source_with_nothing_adopted_is_refused(self):
        self.prepare(adopt_all=False)
        self.assertTrue(any("adopt its history first" in c for c in self.plan()["conflicts"]))
        with self.assertRaisesRegex(ValueError, "adopt its history first"):
            self.apply()

    def test_a_source_with_no_live_publication_is_refused(self):
        self.prepare()
        self.conn.execute("DELETE FROM serving.current_publications WHERE source_id = %s", (OLD,))
        self.assertTrue(any("no live publication" in c for c in self.plan()["conflicts"]))

    def test_snapshots_that_could_still_be_adopted_stop_it_unless_left_on_purpose(self):
        self.prepare(adopt_all=False)
        run = self.job(self.conn)
        adopt.apply(self.db, self.data, self.control, OLD, NEW, run, worker_lock=idle_lock, limit=1)
        found = self.plan()
        self.assertGreater(found["adoptable_left"], 0)
        with self.assertRaisesRegex(ValueError, "could still be adopted"):
            self.apply()
        self.assertEqual(self.apply(leave_unadopted=True)["outcome"], "retired")

    def test_apply_takes_only_the_live_row_and_records_it(self):
        self.prepare()
        before = {
            table: self.conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]
            for table in ("serving.publications", "ops.snapshots", "ops.history_adoptions")
        }
        new_live = self.live_row(NEW)
        result = self.apply()
        self.assertEqual(result["outcome"], "retired")
        self.assertIsNone(self.live_row(OLD))
        self.assertEqual(self.live_row(NEW), new_live)
        after = {
            table: self.conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]
            for table in before
        }
        self.assertEqual(before, after)
        record = self.conn.execute(
            "SELECT * FROM ops.source_retirements WHERE old_source_id = %s", (OLD,)
        ).fetchone()
        self.assertEqual(record["publication_id"], self.old_live)
        self.assertEqual(record["into_source_id"], NEW)
        self.assertIsNone(record["restored_at"])
        with self.assertRaisesRegex(ValueError, "no live publication"):
            self.apply()

    def test_restore_puts_the_live_row_back_exactly(self):
        self.prepare()
        activated = self.conn.execute(
            "SELECT activated_at FROM serving.current_publications WHERE source_id = %s", (OLD,)
        ).fetchone()["activated_at"]
        self.apply()
        self.assertEqual(retire.restore(self.db, OLD)["outcome"], "restored")
        self.assertEqual(self.live_row(OLD), self.old_live)
        again = self.conn.execute(
            "SELECT activated_at FROM serving.current_publications WHERE source_id = %s", (OLD,)
        ).fetchone()["activated_at"]
        self.assertEqual(again, activated)
        self.assertIsInstance(again, datetime)
        self.assertEqual(again.tzinfo is not None, True)
        self.assertLessEqual(again, datetime.now(timezone.utc))
        with self.assertRaisesRegex(ValueError, "no retirement to undo"):
            retire.restore(self.db, OLD)

    def test_restore_is_refused_when_the_source_is_live_again(self):
        self.prepare()
        self.apply()
        self.conn.execute(
            "INSERT INTO serving.current_publications (source_id, publication_id) VALUES (%s, %s)",
            (OLD, self.old_live),
        )
        with self.assertRaisesRegex(ValueError, "live publication already"):
            retire.restore(self.db, OLD)

    def test_without_the_migration_it_says_so(self):
        self.prepare()
        self.conn.execute("DROP TABLE ops.source_retirements")
        self.assertTrue(any("migration 037" in c for c in self.plan()["conflicts"]))


if __name__ == "__main__":
    unittest.main()
