"""Renaming a source with its history (docs/architecture/renaming-a-source.md)."""

import contextlib
import json
import os
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from loading import requires_database
from psycopg import sql

from election_pipeline.database import connect, connection_settings
from election_pipeline.deployment import catalog, rename
from election_pipeline.migrations import migrate
from election_pipeline.states import STATES

DATE = "2026-11-03"
SHA = "a" * 64
IMAGE = "sha256:" + "a" * 64
# The id the election definition names for North Carolina, and an older id that held its history.
CURRENT = STATES["NC"].source_id
RETIRED = "nc_2026_general_old"
ATTEMPT = uuid.UUID("11111111-2222-3333-4444-555555555555")


def idle_lock(*args, **kwargs):
    """Stands in for the catalog's file lock, which needs Linux's flock (one test uses it)."""
    return contextlib.nullcontext()


class Fixture(unittest.TestCase):
    """A migrated disposable database, a data directory and a control directory."""

    def setUp(self):
        admin = {**connection_settings(), "dbname": "postgres"}
        name = "rename_" + uuid.uuid4().hex[:12] + "_test"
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
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data, self.control = self.root / "data", self.root / "control"
        self.backups = self.root / "backups"
        for folder in (self.control, self.backups):
            folder.mkdir()

    def seed(self, conn, source_id, *, published=False):
        """A source with a snapshot, a fetch attempt and a parse; with ``published``, a live
        publication and one of its dbt schemas, which a publication leaves behind."""
        conn.execute(
            "INSERT INTO ops.sources (source_id, state, election_date, dataset, source_url, format)"
            " VALUES (%s, 'NC', %s, 'election_results', 'https://example.com', 'bundle')",
            (source_id, DATE),
        )
        snapshot = conn.execute(
            "INSERT INTO ops.snapshots (source_id, raw_sha256, raw_path) VALUES (%s, %s, %s)"
            " RETURNING snapshot_id",
            (source_id, SHA, f"raw/NC/{DATE}/{source_id}/{SHA}.zip"),
        ).fetchone()["snapshot_id"]
        conn.execute(
            "INSERT INTO ops.fetch_attempts (fetch_id, run_id, source_id, snapshot_id, started_at,"
            " outcome, metadata) VALUES (%s, %s, %s, %s, now(), 'downloaded', %s)",
            (uuid.uuid4(), uuid.uuid4(), source_id, snapshot, json.dumps({"source_id": source_id})),
        )
        release = conn.execute(
            "INSERT INTO ops.processing_releases (snapshot_id, parser_fingerprint,"
            " load_contract_version, report_path, parser_report, expected_rows, loaded_rows,"
            " loaded_at) VALUES (%s, %s, 1, %s, %s, 2, 2, now()) RETURNING release_id",
            (
                snapshot,
                SHA,
                f"/app/data/parsed/{source_id}/h/report.json",
                json.dumps({"source_id": source_id, "raw_archive": f"raw/NC/{DATE}/{source_id}"}),
            ),
        ).fetchone()["release_id"]
        if not published:
            return
        conn.execute(
            "INSERT INTO ops.publication_attempts (attempt_id, release_id, action, outcome,"
            " finished_at) VALUES (%s, %s, 'publish', 'published', now())",
            (ATTEMPT, release),
        )
        conn.execute(
            "INSERT INTO serving.publications (publication_id, source_id, release_id, snapshot_id,"
            " state, election_date, dataset, source_url, raw_sha256, transform_sha256, status)"
            " VALUES (%s, %s, %s, %s, 'NC', %s, 'election_results', 'https://example.com', %s, %s,"
            " 'unofficial')",
            (ATTEMPT, source_id, release, snapshot, DATE, SHA, SHA),
        )
        conn.execute(
            "INSERT INTO serving.current_publications (source_id, publication_id) VALUES (%s, %s)",
            (source_id, ATTEMPT),
        )
        schema = sql.Identifier(f"p_nc_{ATTEMPT.hex}_marts")
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        conn.execute(sql.SQL("CREATE TABLE {}.releases (source_id text, n integer)").format(schema))
        conn.execute(sql.SQL("INSERT INTO {}.releases VALUES (%s, 7)").format(schema), (source_id,))

    def lay_out_disk(self, source_id):
        raw = self.data / "raw" / "NC" / DATE / source_id
        raw.mkdir(parents=True)
        (raw / f"{SHA}.zip").write_bytes(b"x" * 100)
        (self.data / "parsed" / source_id / "h").mkdir(parents=True)
        (self.data / "parsed" / source_id / "h" / "report.json").write_text("{}")
        (self.data / "state").mkdir(exist_ok=True)
        (self.data / "state" / f"{source_id}.json").write_text(
            json.dumps({"source_id": source_id, "sha256": SHA})
        )
        (self.data / "locks").mkdir(exist_ok=True)
        (self.data / "locks" / f"{source_id}.lock").write_text("")

    def write_catalog(self, source_id):
        value = {
            "version": 2,
            "generation": 3,
            "release": {"revision": "b" * 40, "image_id": IMAGE, "release_path": str(self.root)},
            "previous_release": None,
            "dashboard": {"name": "d", "url": "http://d", "states": []},
            "sources": {
                source_id: {
                    "acquisition": "http",
                    "enabled": False,
                    "public": False,
                    "status": "unofficial",
                }
            },
        }
        (self.control / "catalog.json").write_text(json.dumps(value), encoding="utf-8")

    def catalog_sources(self):
        return list(json.loads((self.control / "catalog.json").read_text())["sources"])

    def count(self, query, *params):
        with connect(self.db) as conn:
            return conn.execute(query, params).fetchone()["n"]


@requires_database
class RenamePlanTests(Fixture):
    OLD, NEW = "nc_2026_general_all", "nc_2026_general"

    def setUp(self):
        super().setUp()
        with connect(self.db) as conn:
            self.seed(conn, self.OLD)
        self.lay_out_disk(self.OLD)
        (self.control / "catalog.json").write_text(json.dumps({"sources": {self.OLD: {}}}))
        (self.control / "unrelated.json").write_text("{}")

    def plan(self, new=None, old=None):
        with connect(self.db) as conn:
            return rename.plan(
                conn,
                self.control / "catalog-none.json",
                self.data,
                self.control,
                old or self.OLD,
                new or self.NEW,
                self.backups,
            )

    def test_every_use_of_the_id_in_the_database_is_found_without_being_told_where(self):
        self.assertEqual(
            self.plan()["database"],
            {
                "ops.fetch_attempts.metadata": 1,
                "ops.fetch_attempts.source_id": 1,
                "ops.processing_releases.parser_report": 1,
                "ops.processing_releases.report_path": 1,
                "ops.snapshots.raw_path": 1,
                "ops.snapshots.source_id": 1,
                "ops.sources.source_id": 1,
            },
        )

    def test_the_directories_and_files_on_disk_are_measured(self):
        disk = {Path(d["path"]).relative_to(self.data).parts[0]: d for d in self.plan()["disk"]}
        # The id names directories under raw, parsed and metadata, and files under state, locks.
        self.assertEqual((disk["raw"]["files"], disk["raw"]["bytes"]), (1, 100))
        self.assertEqual((disk["parsed"]["exists"], disk["parsed"]["files"]), (True, 1))
        self.assertFalse(disk["metadata"]["exists"])
        self.assertTrue(disk["state"]["exists"])
        self.assertEqual(self.plan()["control_files"], ["catalog.json"])

    def test_a_free_well_formed_new_id_has_no_conflicts_and_nothing_is_changed(self):
        before = sorted(self.data.rglob("*"))
        plan = self.plan()
        self.assertEqual(plan["conflicts"], [])
        self.assertTrue(plan["schema_ready"])
        self.assertEqual((plan["state"], plan["election_date"]), ("NC", DATE))
        self.assertEqual(before, sorted(self.data.rglob("*")))
        self.assertEqual(self.count("SELECT count(*) AS n FROM ops.source_renames"), 0)

    def test_the_id_is_found_as_a_word_not_inside_a_longer_id(self):
        # nc_2026_general is the start of nc_2026_general_all: its rows are not the short id's.
        with connect(self.db) as conn:
            self.assertEqual(rename.occurrences(conn, "nc_2026_general"), {})
            self.assertGreater(len(rename.occurrences(conn, self.OLD)), 0)

    def test_what_stands_in_the_way_is_named(self):
        def conflicts(new):
            return " | ".join(self.plan(new)["conflicts"])

        self.assertIn("lowercase", conflicts("NC-new"))
        self.assertIn("starts with nc_", conflicts("sc_2026_general"))
        self.assertIn("the old one", conflicts(self.OLD))
        (self.data / "parsed" / self.NEW).mkdir()
        self.assertIn("already exists", conflicts(self.NEW))
        (self.data / "parsed" / self.NEW).rmdir()
        with connect(self.db) as conn:
            self.seed(conn, self.NEW)
        self.assertIn("already has history", conflicts(self.NEW))
        with self.assertRaisesRegex(ValueError, "not a source with history"):
            self.plan(self.NEW, "nc_2030_general")


@requires_database
class RenameApplyTests(Fixture):
    def setUp(self):
        super().setUp()
        with connect(self.db) as conn:
            self.seed(conn, RETIRED, published=True)
            # A neighbour whose id merely starts with the old one.
            self.seed(conn, RETIRED + "_2")
        self.lay_out_disk(RETIRED)
        self.lay_out_disk(RETIRED + "_2")
        self.write_catalog(RETIRED)
        self.assertNotIn(RETIRED, catalog.configured())

    def apply(self, new=CURRENT, old=RETIRED, **kwargs):
        kwargs.setdefault("worker_lock", idle_lock)
        with patch.object(catalog, "locked", idle_lock):
            return rename.apply(
                self.db,
                self.control / "catalog.json",
                self.data,
                self.control,
                old,
                new,
                backups_dir=self.backups,
                **kwargs,
            )

    def test_a_rename_moves_the_database_the_disk_and_the_catalog_together(self):
        result = self.apply()
        self.assertEqual((result["outcome"], result["catalog"]), ("renamed", True))
        with connect(self.db) as conn:
            # Nothing is left under the old id (the neighbour's id is another word).
            self.assertEqual(rename.occurrences(conn, RETIRED), {})
        self.assertEqual(
            self.count("SELECT count(*) AS n FROM ops.sources WHERE source_id = %s", RETIRED), 0
        )
        # Everything is under the new id, and still joins as it did.
        self.assertEqual(
            self.count(
                "SELECT count(*) AS n FROM ops.snapshots n"
                " JOIN ops.fetch_attempts f USING (source_id, snapshot_id)"
                " JOIN serving.current_publications c ON c.source_id = n.source_id"
                " WHERE n.source_id = %s AND n.raw_path = %s",
                CURRENT,
                f"raw/NC/{DATE}/{CURRENT}/{SHA}.zip",
            ),
            1,
        )
        self.assertEqual(
            self.count(
                "SELECT count(*) AS n FROM ops.processing_releases WHERE report_path = %s"
                " AND parser_report->>'source_id' = %s",
                f"/app/data/parsed/{CURRENT}/h/report.json",
                CURRENT,
            ),
            1,
        )
        # A dbt schema a publication left behind says the new id too.
        self.assertEqual(
            self.count(
                f"SELECT count(*) AS n FROM p_nc_{ATTEMPT.hex}_marts.releases WHERE source_id = %s",
                CURRENT,
            ),
            1,
        )
        self.assertEqual(
            self.count(
                "SELECT count(*) AS n FROM ops.source_renames"
                " WHERE old_source_id = %s AND new_source_id = %s",
                RETIRED,
                CURRENT,
            ),
            1,
        )
        # The neighbour is untouched: its id starts with the old one but is another id.
        self.assertEqual(
            self.count(
                "SELECT count(*) AS n FROM ops.snapshots WHERE source_id = %s", RETIRED + "_2"
            ),
            1,
        )
        self.assertTrue((self.data / "raw" / "NC" / DATE / (RETIRED + "_2")).is_dir())
        # The disk follows, with the collector's state and the catalog.
        self.assertFalse((self.data / "raw" / "NC" / DATE / RETIRED).exists())
        self.assertEqual(
            (self.data / "raw" / "NC" / DATE / CURRENT / f"{SHA}.zip").read_bytes(), b"x" * 100
        )
        state = json.loads((self.data / "state" / f"{CURRENT}.json").read_text())
        self.assertEqual(state["source_id"], CURRENT)
        self.assertEqual(self.catalog_sources(), [CURRENT])
        self.assertEqual(json.loads((self.control / "catalog.json").read_text())["generation"], 4)
        self.assertEqual(list(self.control.glob("rename-*.json")), [])

    def test_running_a_rename_that_is_done_does_nothing_more(self):
        self.apply()
        again = self.apply()
        self.assertEqual(
            (again["outcome"], again["moved"], again["catalog"]), ("already_renamed", [], False)
        )
        self.assertEqual(self.count("SELECT count(*) AS n FROM ops.source_renames"), 1)
        # Another source's name is not "already renamed": only the very rename that was recorded.
        with self.assertRaisesRegex(ValueError, "not a source with history"):
            self.apply(new="nc_2026_general_zzz")

    def test_a_failure_in_the_database_puts_the_disk_back(self):
        with patch.object(rename, "rename_in_database", side_effect=ValueError("boom")):
            with self.assertRaisesRegex(ValueError, "boom"):
                self.apply()
        self.assertTrue((self.data / "raw" / "NC" / DATE / RETIRED / f"{SHA}.zip").is_file())
        self.assertFalse((self.data / "raw" / "NC" / DATE / CURRENT).exists())
        self.assertTrue((self.data / "state" / f"{RETIRED}.json").is_file())
        self.assertEqual(list(self.control.glob("rename-*.json")), [])
        self.assertEqual(
            self.count("SELECT count(*) AS n FROM ops.sources WHERE source_id = %s", RETIRED), 1
        )
        self.assertEqual(self.catalog_sources(), [RETIRED])

    def test_a_rename_that_was_interrupted_is_finished_by_running_it_again(self):
        # The process dies after the disk moved and before the database changed.
        with patch.object(rename, "rename_in_database", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.apply()
        self.assertTrue((self.data / "raw" / "NC" / DATE / CURRENT).is_dir())
        self.assertEqual(len(list(self.control.glob("rename-*.json"))), 1)
        result = self.apply()
        self.assertEqual(result["outcome"], "resumed")
        self.assertEqual(
            self.count("SELECT count(*) AS n FROM ops.snapshots WHERE source_id = %s", CURRENT), 1
        )
        self.assertEqual(list(self.control.glob("rename-*.json")), [])
        self.assertEqual(self.catalog_sources(), [CURRENT])

    def test_a_rename_that_stopped_after_the_database_changed_finishes_the_catalog(self):
        # The process dies after the database committed and before the catalog was re-keyed.
        with patch.object(rename, "rekey_catalog", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.apply()
        self.assertEqual(
            self.count("SELECT count(*) AS n FROM ops.sources WHERE source_id = %s", CURRENT), 1
        )
        self.assertEqual(self.catalog_sources(), [RETIRED])
        result = self.apply()
        self.assertEqual((result["outcome"], result["catalog"]), ("resumed", True))
        self.assertEqual(self.catalog_sources(), [CURRENT])
        self.assertEqual(self.count("SELECT count(*) AS n FROM ops.source_renames"), 1)

    def test_a_catalog_that_cannot_take_the_new_id_is_refused_before_anything_moves(self):
        # The new id is not one the running release names: the failure R-059 describes.
        with self.assertRaisesRegex(ValueError, "unconfigured"):
            self.apply(new="nc_2026_general_zzz")
        self.assertTrue((self.data / "raw" / "NC" / DATE / RETIRED).is_dir())
        self.assertFalse((self.data / "raw" / "NC" / DATE / "nc_2026_general_zzz").exists())
        self.assertEqual(self.count("SELECT count(*) AS n FROM ops.source_renames"), 0)
        self.assertEqual(list(self.control.glob("rename-*.json")), [])

    def test_nothing_changes_while_a_backup_or_the_worker_runs(self):
        def backup_running():
            raise ValueError("A backup is running; retry after it finishes")

        with self.assertRaisesRegex(ValueError, "backup is running"):
            self.apply(require_idle=backup_running)

        @contextlib.contextmanager
        def worker_running(*args, **kwargs):
            raise BlockingIOError("the worker holds its lock")
            yield

        with self.assertRaises(BlockingIOError):
            self.apply(worker_lock=worker_running)
        self.assertTrue((self.data / "raw" / "NC" / DATE / RETIRED).is_dir())
        self.assertEqual(self.count("SELECT count(*) AS n FROM ops.source_renames"), 0)
        self.assertEqual(list(self.control.glob("rename-*.json")), [])

    @unittest.skipIf(os.name == "nt", "Linux host lock")
    def test_the_workers_own_lock_keeps_a_rename_out_while_a_cycle_runs(self):
        with catalog.locked(self.control / "worker.json", exclusive=True, nonblocking=True):
            with self.assertRaises(BlockingIOError):
                rename.apply(
                    self.db,
                    self.control / "catalog.json",
                    self.data,
                    self.control,
                    RETIRED,
                    CURRENT,
                    backups_dir=self.backups,
                )
        self.assertTrue((self.data / "raw" / "NC" / DATE / RETIRED).is_dir())

    def test_a_name_a_rename_freed_is_used_again_only_after_a_backup(self):
        self.apply()
        with connect(self.db) as conn:
            freed = conn.execute(
                "SELECT renamed_at FROM ops.source_renames WHERE old_source_id = %s", (RETIRED,)
            ).fetchone()["renamed_at"]
            self.seed(conn, "nc_2026_general_2")

        def conflicts():
            with connect(self.db) as conn:
                return rename.plan(
                    conn,
                    self.control / "catalog-none.json",
                    self.data,
                    self.control,
                    "nc_2026_general_2",
                    RETIRED,
                    self.backups,
                )["conflicts"]

        def waits():
            return any("a backup must be made after it" in c for c in conflicts())

        def backed_up(outcome, when):
            record = {"outcome": outcome, "finished_at": when.isoformat()}
            (self.backups / "latest-backup.json").write_text(json.dumps(record))

        # No backup has been made since: the name is not free yet.
        self.assertTrue(waits())
        backed_up("uploaded", freed - timedelta(hours=1))
        self.assertTrue(waits())
        backed_up("failed", datetime.now(timezone.utc))
        self.assertTrue(waits())
        backed_up("uploaded", freed + timedelta(minutes=1))
        self.assertEqual(conflicts(), [])


if __name__ == "__main__":
    unittest.main()
