"""Adopting a retired source's history (docs/architecture/adopting-history.md)."""

import contextlib
import hashlib
import json
import os
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path

from loading import requires_database
from psycopg import sql

from election_pipeline.database import connect, connection_settings
from election_pipeline.deployment import adopt
from election_pipeline.migrations import migrate
from election_pipeline.states import STATES, state_adapter

DATE = "2026-11-03"
NEW = STATES["MN"].source_id
OLD = "mn_2026_general_retired"
GOVERNOR = STATES["MN"].governor_id


def idle_lock(*args, **kwargs):
    return contextlib.nullcontext()


def content(n):
    return f"snapshot {n}".encode()


def sha_of(n):
    return hashlib.sha256(content(n)).hexdigest()


def fingerprint(n):
    return f"{n:064x}"


@requires_database
class Fixture(unittest.TestCase):
    """A migrated disposable database holding a retired source and the one that replaced it."""

    def setUp(self):
        admin = {**connection_settings(), "dbname": "postgres"}
        name = "adopt_" + uuid.uuid4().hex[:12] + "_test"
        with connect(admin) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))

        def drop():
            with connect(admin) as conn:
                conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))

        self.addCleanup(drop)
        self.db = {**connection_settings(), "dbname": name}
        with connect(self.db) as conn:
            if not conn.execute(
                "SELECT 1 FROM pg_roles WHERE rolname='election_dashboard'"
            ).fetchone():
                conn.execute("CREATE ROLE election_dashboard NOLOGIN")
            migrate(conn)
            for source in (OLD, NEW):
                conn.execute(
                    "INSERT INTO ops.sources (source_id, state, election_date, dataset, source_url,"
                    " format) VALUES (%s, 'MN', %s, 'election_results', 'https://example.com',"
                    " 'bundle')",
                    (source, DATE),
                )
        self.conn = connect(self.db)
        self.addCleanup(self.conn.close)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data, self.control = self.root / "data", self.root / "control"
        self.control.mkdir()

    def raw(self, source, n):
        return self.data / "raw" / "MN" / DATE / source / f"{sha_of(n)}.zip"

    def snapshot(self, conn, source, n, *, publications=(), observed="2026-11-03 20:00+00"):
        """A snapshot with its raw file, a fetch attempt, a release and its publications."""
        path = f"raw/MN/{DATE}/{source}/{sha_of(n)}.zip"
        self.raw(source, n).parent.mkdir(parents=True, exist_ok=True)
        self.raw(source, n).write_bytes(content(n))
        snapshot = conn.execute(
            "INSERT INTO ops.snapshots (source_id, raw_sha256, raw_path, raw_bytes)"
            " VALUES (%s, %s, %s, 1) RETURNING snapshot_id",
            (source, sha_of(n), path),
        ).fetchone()["snapshot_id"]
        conn.execute(
            "INSERT INTO ops.fetch_attempts (fetch_id, run_id, source_id, snapshot_id, started_at,"
            " finished_at, outcome, metadata) VALUES (%s, %s, %s, %s, %s, %s, 'downloaded', %s)",
            (
                uuid.uuid4(), uuid.uuid4(), source, snapshot, observed, observed,
                json.dumps({"source_id": source}),
            ),
        )  # fmt: skip
        release = self.release(conn, snapshot, n)
        made = [
            self.publish(conn, source, snapshot, release, n, s, results=True) for s in publications
        ]
        return snapshot, made

    def release(self, conn, snapshot, n):
        return conn.execute(
            "INSERT INTO ops.processing_releases (snapshot_id, parser_fingerprint,"
            " load_contract_version, report_path, parser_report, expected_rows, loaded_rows,"
            " loaded_at) VALUES (%s, %s, 1, 'r', %s, 2, 2, now()) RETURNING release_id",
            (snapshot, fingerprint(n), json.dumps({"identity": {"code_sha256": fingerprint(900)}})),
        ).fetchone()["release_id"]

    def publish(self, conn, source, snapshot, release, n, status, *, results=False):
        publication = uuid.uuid4()
        conn.execute(
            "INSERT INTO ops.publication_attempts (attempt_id, release_id, action, outcome,"
            " finished_at) VALUES (%s, %s, 'publish', 'published', now())",
            (publication, release),
        )
        conn.execute(
            "INSERT INTO serving.publications (publication_id, source_id, release_id, snapshot_id,"
            " state, election_date, dataset, source_url, raw_sha256, transform_sha256, status)"
            " VALUES (%s, %s, %s, %s, 'MN', %s, 'election_results', 'https://example.com', %s, %s,"
            " %s)",
            (publication, source, release, snapshot, DATE, sha_of(n), fingerprint(7), status),
        )
        if results:
            for contest in state_adapter("MN").races:
                if contest != GOVERNOR:  # the old files carried every contest but the governor's
                    conn.execute(
                        "INSERT INTO serving.contest_results (publication_id, state, contest_id,"
                        " choice, total_votes, contest_votes, vote_share)"
                        " VALUES (%s, 'MN', %s, 'A', 1, 1, 1)",
                        (publication, contest),
                    )
        return publication

    def lay_out(self, conn):
        """Old snapshots: 1 unofficial, 2 test only, 3 unpublished, 4 unofficial and also collected
        under the new id, 5 unofficial then official. The new id has 4 and its live publication."""
        self.snapshot(conn, OLD, 1, publications=("unofficial",), observed="2026-11-03 21:00+00")
        self.snapshot(conn, OLD, 2, publications=("test",), observed="2026-11-03 20:00+00")
        self.snapshot(conn, OLD, 3, observed="2026-11-03 22:00+00")
        self.snapshot(conn, OLD, 4, publications=("unofficial",), observed="2026-11-04 01:00+00")
        self.snapshot(
            conn, OLD, 5, publications=("unofficial", "official"), observed="2026-11-04 02:00+00"
        )
        shared, made = self.snapshot(
            conn, NEW, 4, publications=("unofficial",), observed="2026-11-04 03:00+00"
        )
        conn.execute(
            "INSERT INTO serving.current_publications (source_id, publication_id) VALUES (%s, %s)",
            (NEW, made[0]),
        )
        self.live = made[0]
        self.shared = shared

    def job(self, conn):
        """A stand-in for the release image's job: publishes a historical publication for the
        snapshot (or finds the one that exists), without ever making it live."""
        calls = []

        def run(source, sha, status, after):
            calls.append((sha, status, after))
            snapshot = conn.execute(
                "SELECT snapshot_id FROM ops.snapshots WHERE source_id = %s AND raw_sha256 = %s",
                (source, sha),
            ).fetchone()["snapshot_id"]
            existing = conn.execute(
                "SELECT publication_id FROM serving.publications WHERE source_id = %s"
                " AND snapshot_id = %s AND status = %s",
                (source, snapshot, status),
            ).fetchone()
            if existing:
                return {
                    "outcome": "already_current",
                    "publication_id": str(existing["publication_id"]),
                }
            n = next(i for i in range(1, 10) if sha_of(i) == sha)
            # The job parses and loads the snapshot, which makes its release under the new id.
            found = conn.execute(
                "SELECT release_id FROM ops.processing_releases WHERE snapshot_id = %s", (snapshot,)
            ).fetchone()
            release = found["release_id"] if found else self.release(conn, snapshot, n)
            made = self.publish(conn, source, snapshot, release, n, status, results=True)
            return {"outcome": "succeeded", "publication_id": str(made)}

        run.calls = calls
        return run


class ChangedOnlyTests(Fixture):
    """With changed_only, a snapshot whose vote totals equal the one before it is left."""

    def lay_out_votes(self):
        """The usual layout, but snapshot 5's votes differ from 1 and 4 (which match each other)."""
        self.lay_out(self.conn)
        self.conn.execute(
            "UPDATE serving.contest_results SET total_votes = 2, contest_votes = 2"
            " WHERE publication_id IN ("
            " SELECT p.publication_id FROM serving.publications p JOIN ops.snapshots s"
            " USING (snapshot_id) WHERE s.source_id = %s AND s.raw_sha256 = %s)",
            (OLD, sha_of(5)),
        )

    def test_the_plan_leaves_the_snapshot_that_changed_nothing(self):
        self.lay_out_votes()
        everything = adopt.plan(self.conn, self.data, OLD, NEW)
        found = adopt.plan(self.conn, self.data, OLD, NEW, changed_only=True)
        self.assertEqual(everything["to_adopt"], 3)  # 1, 4 and 5
        self.assertEqual(found["to_adopt"], 2)  # 1 (the first) and 5 (votes changed)
        self.assertEqual(found["unchanged_left"], 1)  # 4: the same votes as 1

    def test_apply_adopts_only_the_snapshots_that_changed_and_chains_them(self):
        self.lay_out_votes()
        run = self.job(self.conn)
        result = adopt.apply(
            self.db,
            self.data,
            self.control,
            OLD,
            NEW,
            run,
            worker_lock=idle_lock,
            changed_only=True,
        )
        self.assertEqual(result["outcome"], "adopted")
        self.assertEqual((result["adopted"], result["left"]), (2, 0))
        self.assertEqual([call[0] for call in run.calls], [sha_of(1), sha_of(5)])
        self.assertIsNone(run.calls[0][2])
        self.assertIsNotNone(run.calls[1][2])  # the second is compared with the first

    def test_without_the_option_every_published_snapshot_is_adopted(self):
        self.lay_out_votes()
        run = self.job(self.conn)
        result = adopt.apply(self.db, self.data, self.control, OLD, NEW, run, worker_lock=idle_lock)
        self.assertEqual(result["adopted"], 3)

    def test_the_first_snapshot_is_adopted_even_when_nothing_precedes_it(self):
        self.lay_out(self.conn)
        found = adopt.plan(self.conn, self.data, OLD, NEW, changed_only=True)
        self.assertEqual(found["to_adopt"] + found["unchanged_left"], 3)
        self.assertGreaterEqual(found["to_adopt"], 1)


class PlanTests(Fixture):
    def test_the_plan_counts_what_it_would_adopt_and_why_the_rest_is_left(self):
        self.lay_out(self.conn)
        found = adopt.plan(self.conn, self.data, OLD, NEW)
        self.assertEqual(found["conflicts"], [])
        self.assertEqual(found["snapshots"], 5)
        self.assertEqual(found["to_adopt"], 3)  # 1, 4 and 5
        self.assertEqual(found["test_only"], 1)  # 2
        self.assertEqual(found["unpublished"], 1)  # 3
        self.assertEqual(found["already_under_new_id"], 1)  # 4
        self.assertEqual(found["statuses"], {"unofficial": 2, "official": 1})
        self.assertEqual(found["adopted"], 0)

    def test_the_plan_changes_nothing(self):
        self.lay_out(self.conn)
        before = self.conn.execute("SELECT count(*) AS n FROM ops.snapshots").fetchone()["n"]
        adopt.plan(self.conn, self.data, OLD, NEW)
        after = self.conn.execute("SELECT count(*) AS n FROM ops.snapshots").fetchone()["n"]
        self.assertEqual(before, after)
        self.assertFalse((self.data / "raw" / "MN" / DATE / NEW / f"{sha_of(1)}.zip").exists())

    def test_a_source_that_cannot_be_adopted_into_the_other_is_refused(self):
        self.lay_out(self.conn)
        with self.assertRaisesRegex(ValueError, "not a source with history"):
            adopt.plan(self.conn, self.data, "mn_nothing", NEW)
        self.assertIn("same", adopt.plan(self.conn, self.data, OLD, OLD)["conflicts"][0])
        unseen = adopt.plan(self.conn, self.data, OLD, "mn_unseen")["conflicts"][0]
        self.assertIn("no history", unseen)
        self.conn.execute(
            "INSERT INTO ops.sources (source_id, state, election_date, dataset, source_url, format)"
            " VALUES ('ne_2026_general_all', 'NE', %s, 'election_results', 'u', 'bundle')",
            (DATE,),
        )
        other = adopt.plan(self.conn, self.data, OLD, "ne_2026_general_all")["conflicts"][0]
        self.assertIn("differ in state", other)

    def test_a_missing_raw_file_stands_in_the_way(self):
        self.lay_out(self.conn)
        self.raw(OLD, 1).unlink()
        found = adopt.plan(self.conn, self.data, OLD, NEW)
        self.assertEqual(found["missing_files"], 1)
        self.assertIn("not in the data directory", found["conflicts"][0])


class ApplyTests(Fixture):
    def apply(self, run, **keywords):
        return adopt.apply(
            self.db, self.data, self.control, OLD, NEW, run, worker_lock=idle_lock, **keywords
        )

    def test_it_adopts_each_published_snapshot_in_order_and_records_it(self):
        self.lay_out(self.conn)
        run = self.job(self.conn)
        result = self.apply(run)
        self.assertEqual(result["failed"], [], " | ".join(f["error"] for f in result["failed"]))
        self.assertEqual((result["outcome"], result["adopted"]), ("adopted", 3))
        # Oldest first, each given the publication adopted before it.
        self.assertEqual([call[0] for call in run.calls], [sha_of(1), sha_of(4), sha_of(5)])
        self.assertIsNone(run.calls[0][2])
        self.assertIsNotNone(run.calls[1][2])
        rows = self.conn.execute(
            "SELECT status, absent_contests FROM ops.history_adoptions ORDER BY adoption_id"
        ).fetchall()
        self.assertEqual([r["status"] for r in rows], ["unofficial", "unofficial", "official"])
        # The governor's race is the one contest the old files did not carry.
        self.assertEqual({tuple(r["absent_contests"]) for r in rows}, {(GOVERNOR,)})
        self.assertEqual(result["absent_contests"], {GOVERNOR: 3})
        # Nothing adopted is live: the new source's live publication is the one it had.
        live = self.conn.execute(
            "SELECT publication_id FROM serving.current_publications"
        ).fetchall()
        self.assertEqual([r["publication_id"] for r in live], [self.live])

    def test_the_raw_files_and_first_seen_times_come_over(self):
        self.lay_out(self.conn)
        self.apply(self.job(self.conn))
        for n in (1, 4, 5):
            self.assertTrue(self.raw(NEW, n).is_file())
            self.assertEqual(self.raw(NEW, n).read_bytes(), content(n))
            self.assertTrue(self.raw(OLD, n).is_file())  # the old copy stays until it is retired
        # The test-only and the unpublished snapshots stay where they were.
        self.assertFalse(self.raw(NEW, 2).exists() or self.raw(NEW, 3).exists())
        count = "SELECT count(*) AS n FROM ops.snapshots WHERE source_id = %s"
        self.assertEqual(self.conn.execute(count, (NEW,)).fetchone()["n"], 3)  # 1, 5, and 4 it had
        seen = self.conn.execute(
            "SELECT min(finished_at) AS at FROM ops.fetch_attempts a JOIN ops.snapshots s"
            " USING (snapshot_id) WHERE s.source_id = %s AND s.raw_sha256 = %s",
            (NEW, sha_of(4)),
        ).fetchone()["at"]
        # The earliest time the bytes were seen is the old source's, not the new one's.
        self.assertEqual(seen.isoformat(), "2026-11-04T01:00:00+00:00")
        attempts = "SELECT count(*) AS n FROM ops.fetch_attempts WHERE source_id = %s"
        self.assertEqual(self.conn.execute(attempts, (OLD,)).fetchone()["n"], 5)

    def test_running_again_adopts_nothing_twice(self):
        self.lay_out(self.conn)
        self.apply(self.job(self.conn))
        run = self.job(self.conn)
        again = self.apply(run)
        self.assertEqual((again["outcome"], again["adopted"]), ("adopted", 0))
        self.assertEqual(run.calls, [])
        count = "SELECT count(*) AS n FROM ops.history_adoptions"
        self.assertEqual(self.conn.execute(count).fetchone()["n"], 3)
        attempts = "SELECT count(*) AS n FROM ops.fetch_attempts WHERE source_id = %s"
        # The shared snapshot's own attempt, and one copied for each of the three adopted.
        self.assertEqual(self.conn.execute(attempts, (NEW,)).fetchone()["n"], 4)

    def test_a_failure_is_reported_and_tried_again_and_a_limit_stops_early(self):
        self.lay_out(self.conn)
        inner = self.job(self.conn)

        def flaky(source, sha, status, after):
            if sha == sha_of(4):
                raise RuntimeError("the parser refused this file")
            return inner(source, sha, status, after)

        result = self.apply(flaky)
        self.assertEqual((result["outcome"], result["adopted"], result["left"]), ("partial", 2, 1))
        self.assertEqual([f["raw_sha256"] for f in result["failed"]], [sha_of(4)[:12]])
        self.assertIn("refused", result["failed"][0]["error"])
        run = self.job(self.conn)
        result = self.apply(run)
        self.assertEqual((result["outcome"], result["adopted"]), ("adopted", 1))
        self.assertEqual([call[0] for call in run.calls], [sha_of(4)])
        # A limit: nothing more is tried than asked.
        self.conn.execute("DELETE FROM ops.history_adoptions")
        result = self.apply(self.job(self.conn), limit=1)
        self.assertEqual((result["outcome"], result["adopted"], result["left"]), ("partial", 1, 2))

    def test_a_job_that_published_something_else_is_not_recorded(self):
        self.lay_out(self.conn)

        def wrong(source, sha, status, after):
            return {"outcome": "succeeded", "publication_id": str(uuid.uuid4())}

        result = self.apply(wrong)
        self.assertEqual((result["adopted"], len(result["failed"])), (0, 3))
        count = "SELECT count(*) AS n FROM ops.history_adoptions"
        self.assertEqual(self.conn.execute(count).fetchone()["n"], 0)

    def test_a_raw_file_that_does_not_match_its_name_is_refused(self):
        self.lay_out(self.conn)
        self.raw(OLD, 1).write_bytes(b"damaged")
        run = self.job(self.conn)
        result = self.apply(run)
        self.assertEqual(result["adopted"], 2)
        self.assertIn("not intact", result["failed"][0]["error"])
        self.assertNotIn(sha_of(1), [call[0] for call in run.calls])

    def test_the_new_directory_takes_the_mode_of_the_old_one(self):
        if os.name == "nt":
            self.skipTest("modes are those of a Linux host")
        self.lay_out(self.conn)
        shutil.rmtree(self.raw(NEW, 1).parent)  # the directory adoption creates
        os.chmod(self.raw(OLD, 1).parent, 0o750)
        self.apply(self.job(self.conn))
        self.assertEqual(self.raw(NEW, 1).parent.stat().st_mode & 0o7777, 0o750)

    def test_it_refuses_while_the_migration_is_missing(self):
        self.lay_out(self.conn)
        self.conn.execute("DROP TABLE ops.history_adoptions")
        with self.assertRaisesRegex(ValueError, "migration 036"):
            self.apply(self.job(self.conn))


if __name__ == "__main__":
    unittest.main()
