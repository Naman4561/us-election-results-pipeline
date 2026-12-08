"""The change of Illinois's source, end to end on a real database.

The State Board's bundle publishes live as the source's current format; a bundle of the
authorities' own sites (election night's) is replayed as history by the same source, read as the
era it is. Only the collection is a stand-in (the pages are the real ones; see test_il_sbe_bundle).
"""

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_il_county_bundle as county_tests
import test_il_sbe_bundle as board_tests
from loading import migrated, requires_database

from election_pipeline import database, parsing, workflow
from election_pipeline.parsers import scope
from election_pipeline.paths import repo_root

DATE = "2026-11-03"


@requires_database
class SourceChangeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data = Path(directory.name) / "data"
        self.db = migrated()
        with database.connect(self.db) as conn:
            conn.execute("TRUNCATE ops.sources CASCADE")
        # A bundle of the State Board's county pages (as collected after the canvass) ...
        board = board_tests.BoardTests(
            "test_the_units_are_the_102_counties_read_once_and_a_city_has_none"
        )
        board.setUp()
        self.addCleanup(board.doCleanups)
        self.source = board.source
        self.settings = board.settings
        site, path = board.site(), board.dir / "board.zip"
        board.collect(site, path)
        self.board = path.read_bytes()
        # ... and one of the authorities' own sites (as collected on election night).
        county = county_tests.BundleTests(
            "test_the_unit_status_has_a_row_for_each_of_the_102_counties"
        )
        county.setUp()
        path = county.dir / "county.zip"
        county.collect(county.site(), path)
        self.county = path.read_bytes()
        county.doCleanups()  # leaves the county contract it read under

    def store(self, bundle):
        sha = hashlib.sha256(bundle).hexdigest()
        target = self.data / "raw" / "IL" / DATE / self.source.source_id / f"{sha}.zip"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(bundle)
        return sha

    def replay(self, sha, *, historical, status="unofficial"):
        with patch.object(database, "connection_settings", return_value=self.db):
            return workflow.run_source(
                self.source,
                self.settings,
                self.data,
                root=repo_root(),
                status=status,
                replay_sha256=sha,
                publish_replay=True,
                historical=historical,
            )

    def live(self):
        with database.connect(self.db) as conn:
            row = conn.execute(
                "SELECT publication_id FROM serving.current_publications WHERE source_id = %s",
                (self.source.source_id,),
            ).fetchone()
        return str(row["publication_id"]) if row else None

    def test_the_boards_bundle_publishes_live_with_its_numbers(self):
        result = self.replay(self.store(self.board), historical=False)
        self.assertEqual(result["outcome"], "succeeded", result)
        self.assertIsNotNone(self.live())
        with database.connect(self.db) as conn:
            counties = conn.execute(
                "SELECT county FROM serving.county_results WHERE publication_id = %s"
                " AND contest_id = 'IL-US-SEN-2' AND choice = 'Don Tracy'",
                (self.live(),),
            ).fetchall()
            alexander = conn.execute(
                "SELECT total_votes FROM serving.county_results WHERE publication_id = %s"
                " AND contest_id = 'IL-US-SEN-2' AND choice = 'Don Tracy' AND county = 'Alexander'",
                (self.live(),),
            ).fetchone()
        self.assertEqual({r["county"] for r in counties}, {"Adams", "Alexander", "Cook", "Knox"})
        self.assertEqual(alexander["total_votes"], 884)

    def test_an_election_night_bundle_is_replayed_as_history_and_never_goes_live(self):
        sha = self.store(self.county)
        with scope.earlier_snapshot():
            result = self.replay(sha, historical=True)
        self.assertEqual(result["outcome"], "succeeded", result)
        self.assertIsNone(self.live())

    def test_a_live_parse_reads_the_current_format_only(self):
        # Only a stored snapshot being read again may use an older era (a replay, a reproduction,
        # an adoption); a live parse of the same bundle is refused, not read by the old reader.
        sha = self.store(self.county)
        with patch.object(database, "connection_settings", return_value=self.db):
            live = parsing.parse_source(self.source, self.settings, self.data, sha256=sha)
            again = parsing.parse_source(
                self.source, self.settings, self.data, sha256=sha, rereading=True
            )
        self.assertEqual(live["outcome"], "validation_failed")
        self.assertEqual(again["outcome"], "parsed")
        self.assertEqual(again["format_era"], "county-bundle")


if __name__ == "__main__":
    unittest.main()
