"""The dry run of renaming a source with its history (docs/architecture/renaming-a-source.md)."""

import json
import tempfile
import unittest
import uuid
from pathlib import Path

from loading import requires_database
from psycopg import sql

from election_pipeline.database import connect, connection_settings
from election_pipeline.deployment import rename
from election_pipeline.migrations import migrate

OLD, NEW = "nc_2026_general_all", "nc_2026_general"
SHA = "a" * 64
DATE = "2026-11-03"


@requires_database
class RenamePlanTests(unittest.TestCase):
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
            self.seed(conn)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data, self.control = self.root / "data", self.root / "control"
        self.control.mkdir()
        (self.data / "raw" / "NC" / DATE / OLD).mkdir(parents=True)
        (self.data / "raw" / "NC" / DATE / OLD / (SHA + ".zip")).write_bytes(b"x" * 100)
        (self.data / "parsed" / OLD / "h").mkdir(parents=True)
        (self.data / "parsed" / OLD / "h" / "report.json").write_text("{}")
        (self.data / "state").mkdir()
        (self.data / "state" / f"{OLD}.json").write_text("{}")
        (self.control / "catalog.json").write_text(json.dumps({"sources": {OLD: {}}}))
        (self.control / "unrelated.json").write_text("{}")

    def seed(self, conn):
        conn.execute(
            "INSERT INTO ops.sources (source_id, state, election_date, dataset, source_url, format)"
            " VALUES (%s, 'NC', %s, 'election_results', 'https://example.com', 'bundle')",
            (OLD, DATE),
        )
        snapshot = conn.execute(
            "INSERT INTO ops.snapshots (source_id, raw_sha256, raw_path) VALUES (%s, %s, %s)"
            " RETURNING snapshot_id",
            (OLD, SHA, f"raw/NC/{DATE}/{OLD}/{SHA}.zip"),
        ).fetchone()["snapshot_id"]
        conn.execute(
            "INSERT INTO ops.fetch_attempts (fetch_id, run_id, source_id, snapshot_id, started_at,"
            " outcome, metadata) VALUES (%s, %s, %s, %s, now(), 'downloaded', %s)",
            (uuid.uuid4(), uuid.uuid4(), OLD, snapshot, json.dumps({"source_id": OLD})),
        )
        conn.execute(
            "INSERT INTO ops.processing_releases (snapshot_id, parser_fingerprint,"
            " load_contract_version, report_path, parser_report, expected_rows, loaded_rows,"
            " loaded_at) VALUES (%s, %s, 1, %s, '{}', 2, 2, now())",
            (snapshot, SHA, f"/app/data/parsed/{OLD}/h/report.json"),
        )

    def plan(self, new=NEW, old=OLD):
        with connect(self.db) as conn:
            return rename.plan(
                conn, self.control / "catalog-none.json", self.data, self.control, old, new
            )

    def test_every_use_of_the_id_in_the_database_is_found_without_being_told_where(self):
        found = self.plan()["database"]
        self.assertEqual(
            found,
            {
                "ops.fetch_attempts.metadata": 1,
                "ops.fetch_attempts.source_id": 1,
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
        locks = [d for d in self.plan()["disk"] if d["path"].endswith(".lock")]
        self.assertEqual([d["exists"] for d in locks], [False, False])
        self.assertEqual(self.plan()["control_files"], ["catalog.json"])

    def test_a_free_well_formed_new_id_has_no_conflicts_and_nothing_is_changed(self):
        before = (sorted(self.data.rglob("*")), (self.control / "catalog.json").read_text())
        plan = self.plan()
        self.assertEqual(plan["conflicts"], [])
        self.assertEqual((plan["state"], plan["election_date"]), ("NC", DATE))
        self.assertEqual(
            before, (sorted(self.data.rglob("*")), (self.control / "catalog.json").read_text())
        )
        with connect(self.db) as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT count(*) AS n FROM ops.sources WHERE source_id=%s", (OLD,)
                ).fetchone()["n"],
                1,
            )

    def test_what_stands_in_the_way_is_named(self):
        def conflicts(new):
            return " | ".join(self.plan(new)["conflicts"])

        self.assertIn("lowercase", conflicts("NC-new"))
        self.assertIn("starts with nc_", conflicts("sc_2026_general"))
        self.assertIn("the old one", conflicts(OLD))
        (self.data / "parsed" / NEW).mkdir()
        self.assertIn("already exists", conflicts(NEW))
        (self.data / "parsed" / NEW).rmdir()
        with connect(self.db) as conn:
            conn.execute(
                "INSERT INTO ops.sources (source_id, state, election_date, dataset, source_url,"
                " format) VALUES (%s, 'NC', %s, 'election_results', 'https://example.com',"
                " 'bundle')",
                (NEW, DATE),
            )
        self.assertIn("already has history", conflicts(NEW))
        with self.assertRaisesRegex(ValueError, "not a source with history"):
            self.plan(NEW, "nc_2030_general")


if __name__ == "__main__":
    unittest.main()
