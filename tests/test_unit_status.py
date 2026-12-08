"""The unit status table any state can use, and its copy of Mississippi's (migration 033, R-007)."""

import unittest
import uuid

from loading import requires_database
from psycopg import errors, sql

from election_pipeline.database import connect, connection_settings
from election_pipeline.migrations import migrate

SHA = "a" * 64
OTHER = "b" * 64
TIME = "2026-11-05 12:00:00+00"


@requires_database
class UnitStatusTests(unittest.TestCase):
    def setUp(self):
        admin = {**connection_settings(), "dbname": "postgres"}
        name = "unit_status_" + uuid.uuid4().hex[:12] + "_test"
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
            migrate(conn, through="032_vocabularies_as_data.sql")
            self.release, self.publication = self.mississippi(conn)

    def mississippi(self, conn):
        """A Mississippi release and publication as they stood before migration 033."""
        conn.execute(
            "INSERT INTO ops.sources (source_id, state, election_date, dataset, source_url, format)"
            " VALUES ('ms_2026_general_all', 'MS', '2026-11-03', 'election_results',"
            " 'https://example.com', 'bundle')"
        )
        snapshot = conn.execute(
            "INSERT INTO ops.snapshots (source_id, raw_sha256, raw_path)"
            " VALUES ('ms_2026_general_all', %s, 'raw') RETURNING snapshot_id",
            (SHA,),
        ).fetchone()["snapshot_id"]
        release = conn.execute(
            "INSERT INTO ops.processing_releases (snapshot_id, parser_fingerprint,"
            " load_contract_version, report_path, parser_report, expected_rows, loaded_rows,"
            " loaded_at) VALUES (%s, %s, 1, 'r', '{}', 2, 2, now()) RETURNING release_id",
            (snapshot, SHA),
        ).fetchone()["release_id"]
        attempt = uuid.uuid4()
        conn.execute(
            "INSERT INTO ops.publication_attempts (attempt_id, release_id, action, outcome,"
            " finished_at) VALUES (%s, %s, 'publish', 'published', now())",
            (attempt, release),
        )
        conn.execute(
            "INSERT INTO serving.publications (publication_id, source_id, release_id,"
            " snapshot_id, state, election_date, dataset, source_url, raw_sha256,"
            " transform_sha256, status) VALUES (%s, 'ms_2026_general_all', %s, %s, 'MS',"
            " '2026-11-03', 'election_results', 'https://example.com', %s, %s, 'unofficial')",
            (attempt, release, snapshot, SHA, SHA),
        )
        columns = [
            "county",
            "county_fips",
            "collection_status",
            "source_url",
            "raw_sha256",
            "last_attempt_at",
            "last_success_at",
            "report_generated_at",
            "report_date",
            "precincts_reporting",
            "precincts_total",
            "absentee_scope",
            "affidavit_scope",
            "write_in_votes",
            "write_in_label",
            "issue",
        ]
        rows = [
            (
                "ADAMS",
                "28001",
                "current",
                "https://example.org/adams",
                OTHER,
                TIME,
                TIME,
                TIME,
                "2026-11-05",
                10,
                12,
                "included",
                "unspecified",
                4,
                "Write-in",
                None,
            ),
            ("JACKSON", "28059", "not_collected")
            + (None,) * 8
            + ("unspecified", "unspecified", None, None, None),
        ]
        names = sql.SQL(", ").join(map(sql.Identifier, columns))
        marks = sql.SQL(", ").join(sql.Placeholder() for _ in columns)
        for line, row in enumerate(rows, 2):
            conn.execute(
                sql.SQL(
                    "INSERT INTO ms.county_feeds (release_id, source_line, {}) VALUES (%s, %s, {})"
                ).format(names, marks),
                (release, line, *row),
            )
            conn.execute(
                sql.SQL(
                    "INSERT INTO ms.county_feed_status (publication_id, {}) VALUES (%s, {})"
                ).format(names, marks),
                (attempt, *row),
            )
        return release, attempt

    def test_mississippis_rows_are_copied_and_the_old_tables_left_as_they_were(self):
        with connect(self.db) as conn:
            migrate(conn)
            landing = conn.execute(
                "SELECT state, county, county_fips, collection_status, write_in_votes"
                " FROM landing.unit_status WHERE release_id=%s ORDER BY county",
                (self.release,),
            ).fetchall()
            serving = conn.execute(
                "SELECT state, county, county_fips, collection_status, write_in_votes"
                " FROM serving.unit_status WHERE publication_id=%s ORDER BY county",
                (self.publication,),
            ).fetchall()
            self.assertEqual(landing, serving)
            self.assertEqual(
                [(r["state"], r["county"], r["collection_status"]) for r in serving],
                [("MS", "ADAMS", "current"), ("MS", "JACKSON", "not_collected")],
            )
            self.assertEqual(serving[0]["write_in_votes"], 4)
            # Nothing of Mississippi's own was moved or removed.
            for table in ("county_feeds", "county_feed_status"):
                self.assertEqual(
                    conn.execute(
                        sql.SQL("SELECT count(*) AS n FROM ms.{}").format(sql.Identifier(table))
                    ).fetchone()["n"],
                    2,
                )
            # The dashboard role reads the serving table and not the landing one.
            conn.execute("SET ROLE election_dashboard")
            self.assertEqual(
                conn.execute("SELECT count(*) AS n FROM serving.unit_status").fetchone()["n"], 2
            )
            with self.assertRaises(errors.InsufficientPrivilege), conn.transaction():
                conn.execute("SELECT count(*) FROM landing.unit_status")
            conn.execute("RESET ROLE")

    def test_the_tables_hold_any_states_units_and_keep_mississippis_rules(self):
        with connect(self.db) as conn:
            migrate(conn)

            def insert(**values):
                row = {
                    "release_id": self.release,
                    "source_line": 10,
                    "state": "IL",
                    "county": "Cook",
                    "county_fips": "",
                    "collection_status": "unavailable",
                    "absentee_scope": "unspecified",
                    "affidavit_scope": "unspecified",
                    **values,
                }
                with conn.transaction():
                    conn.execute(
                        sql.SQL("INSERT INTO landing.unit_status ({}) VALUES ({})").format(
                            sql.SQL(", ").join(map(sql.Identifier, row)),
                            sql.SQL(", ").join(sql.Placeholder() for _ in row),
                        ),
                        list(row.values()),
                    )

            # A unit of another state, with no FIPS (a city election commission), is allowed,
            # and two such units do not collide on their empty code.
            insert()
            insert(source_line=11, county="Chicago")
            for bad in (
                {"source_line": 12, "county": "Lake", "state": "illinois"},
                {"source_line": 12, "county": "Lake", "collection_status": "maybe"},
                {"source_line": 12, "county": "Lake", "county_fips": "17097x"},
                {"source_line": 12, "county": "Cook"},  # the same unit twice in a release
                {
                    "source_line": 12,
                    "county": "Lake",
                    "collection_status": "current",
                    "raw_sha256": OTHER,
                    "last_attempt_at": TIME,
                    "last_success_at": "2026-11-05 11:00:00+00",
                },  # current means the success is the attempt
                {
                    "source_line": 12,
                    "county": "Lake",
                    "collection_status": "unavailable",
                    "raw_sha256": OTHER,
                },  # an unavailable unit has no accepted report
            ):
                with (
                    self.subTest(bad=bad),
                    self.assertRaises((errors.CheckViolation, errors.UniqueViolation)),
                ):
                    insert(**bad)
            # A code names one unit of a release.
            insert(source_line=13, county="Lake", county_fips="17097")
            with self.assertRaises(errors.UniqueViolation):
                insert(source_line=14, county="Lake again", county_fips="17097")


if __name__ == "__main__":
    unittest.main()
