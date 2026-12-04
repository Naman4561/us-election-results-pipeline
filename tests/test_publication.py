"""Artifact checks offline; publication checks in an opt-in *_test database."""

import csv
import io
import json
import tempfile
import unittest
import uuid
import zipfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import test_parsing as fixtures
from loading import migrated, requires_database

from election_pipeline import publication, release_rules
from election_pipeline.database import connect, load_parsed
from election_pipeline.parsers.nc import CONTESTS
from election_pipeline.publication import checked_results, publish, restore
from election_pipeline.release_rules import fl as _fl  # noqa: F401
from election_pipeline.states import STATES, state_adapter

FLORIDA_SOURCE = state_adapter("FL").source_id
IOWA_SOURCE = state_adapter("IA").source_id


class PublicationArtifactTests(unittest.TestCase):
    def test_only_a_complete_successful_invocation_is_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            manifest = {
                "metadata": {"invocation_id": "one"},
                "nodes": {
                    "model.a": {
                        "resource_type": "model",
                        "config": {"materialized": "table"},
                        "tags": ["results"],
                    },
                    "test.a": {
                        "resource_type": "test",
                        "name": "release_completeness",
                        "depends_on": {"nodes": ["model.a"]},
                    },
                    # The unit status models are not built for a state collected as one file.
                    "model.unit_status": {"resource_type": "model", "tags": ["unit_status"]},
                },
                "unit_tests": {"unit_test.a": {"depends_on": {"nodes": ["model.a"]}}},
            }
            (path / "manifest.json").write_text(json.dumps(manifest))

            good = [
                {"unique_id": "model.a", "status": "success"},
                {"unique_id": "test.a", "status": "pass"},
                {"unique_id": "unit_test.a", "status": "pass"},
            ]

            cases = [
                ("one", good, True),
                ("old", good, False),
                ("one", good[:-1], False),
                *[
                    (
                        "one",
                        [good[0], {**good[1], "status": status}, good[2]],
                        False,
                    )
                    for status in ("fail", "warn", "skipped", "error")
                ],
            ]

            for invocation, rows, accepted in cases:
                with self.subTest(invocation=invocation, rows=rows):
                    (path / "run_results.json").write_text(
                        json.dumps(
                            {
                                "metadata": {"invocation_id": invocation},
                                "results": rows,
                            }
                        )
                    )
                    if accepted:
                        checked_results(path, ["results"])
                    else:
                        with self.assertRaises(ValueError):
                            checked_results(path, ["results"])

    def test_runner_fast_path_requires_the_same_release_transform_and_status(self):
        conn = MagicMock()
        conn.__enter__.return_value = conn

        identifier = uuid.uuid4()
        conn.execute.return_value.fetchone.return_value = {
            "ok": True,
            "publication_id": identifier,
            "release_id": 12,
            "transform_sha256": "code-hash",
            "status": "test",
        }

        with (
            patch.object(publication, "connect", return_value=conn),
            patch.object(
                publication,
                "release_metadata",
                return_value={"source_id": "nc", "state": "NC", "release_id": 12},
            ),
            patch.object(
                publication,
                "project_hash",
                return_value="code-hash",
            ),
            patch.object(publication, "build_candidate") as build,
        ):
            result = publish(
                Path(__file__).resolve().parents[1],
                {},
                12,
                "test",
                skip_current=True,
            )

        self.assertEqual(result["outcome"], "already_current")
        self.assertEqual(result["publication_id"], str(identifier))
        self.assertEqual(
            conn.execute.call_args.args[1],
            ("nc",),
        )
        build.assert_not_called()

    def test_an_official_publication_needs_the_states_own_official_flag(self):
        conn = MagicMock()
        conn.__enter__.return_value = conn
        for report in ({"official_results": False}, {}, {"official_results": "yes"}):
            with (
                self.subTest(report=report),
                patch.object(publication, "connect", return_value=conn),
                patch.object(
                    publication,
                    "release_metadata",
                    return_value={"source_id": "ga", "state": "GA", "parser_report": report},
                ),
                patch.object(publication, "build_candidate") as build,
                self.assertRaisesRegex(ValueError, "does not mark this snapshot as official"),
            ):
                publication.prepare(Path(__file__).resolve().parents[1], {}, 12, "official")
            build.assert_not_called()
        with self.assertRaisesRegex(ValueError, "Status must be"):
            publication.prepare(Path(__file__).resolve().parents[1], {}, 12, "certified")

    def test_an_attested_snapshot_is_official_only_if_it_is_the_one_published(self):
        attested = {
            "mode": "approved_snapshot",
            "evidence_url": "https://www.ncsbe.gov/news/certified",
            "certified_on": "2026-11-24",
            "attested_by": "Operator",
            "attested_at": "2026-11-24T20:00:00+00:00",
        }
        conn = MagicMock()
        conn.__enter__.return_value = conn
        metadata = {
            "source_id": "nc",
            "state": "NC",
            "release_id": 12,
            "raw_sha256": "a" * 64,
            "parser_report": {},
        }
        root = Path(__file__).resolve().parents[1]
        for live, refused in (({"raw_sha256": "b" * 64}, True), (None, True), ({}, False)):
            with (
                self.subTest(live=live),
                patch.object(publication, "connect", return_value=conn),
                patch.object(publication, "publication_lock"),
                patch.object(publication, "release_metadata", return_value=metadata),
                patch.object(
                    publication,
                    "current_publication",
                    return_value=live if live != {} else {"raw_sha256": "a" * 64},
                ),
                patch.object(publication, "project_hash", return_value="code-hash"),
                patch.object(
                    publication, "build_candidate", side_effect=RuntimeError("built")
                ) as build,
            ):
                expected = "currently published snapshot" if refused else "built"
                with self.assertRaisesRegex(Exception, expected):
                    publication.prepare(root, {"password": ""}, 12, "official", attested=attested)
                self.assertEqual(build.called, not refused)
        with self.assertRaisesRegex(ValueError, "Only an official"):
            publication.prepare(root, {}, 12, "unofficial", attested=attested)

    def test_an_attestation_names_its_mode_evidence_date_and_operator(self):
        good = {
            "mode": "certified_file",
            "evidence_url": "https://sos.ms.gov/recap.csv",
            "certified_on": "2026-11-13",
            "attested_by": "Operator",
            "attested_at": "2026-11-13T18:00:00+00:00",
        }
        self.assertEqual(publication.attestation(good), good)
        for change in (
            {"mode": "trusted"},
            {"evidence_url": "http://sos.ms.gov/recap.csv"},
            {"attested_by": " "},
            {"certified_on": "2026-11-14"},
            {"attested_at": "2026-11-13T18:00:00"},
            {"extra": 1},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                publication.attestation({**good, **change})

    def test_an_attestation_can_hold_back_the_races_the_state_has_not_certified(self):
        good = {
            "mode": "approved_snapshot",
            "evidence_url": "https://www.sos.state.mn.us/canvass",
            "certified_on": "2026-11-19",
            "attested_by": "Operator",
            "attested_at": "2026-12-03T18:00:00+00:00",
        }
        held = {**good, "pending_contests": ["MN-US-HOU-01"], "pending_note": "recount until Dec 8"}
        self.assertEqual(publication.attestation(held), held)
        self.assertEqual(
            publication.attestation({**good, "pending_contests": ["MN-US-HOU-01", "MN-US-SEN-2"]}),
            {**good, "pending_contests": ["MN-US-HOU-01", "MN-US-SEN-2"]},
        )
        for change in (
            {"pending_contests": []},
            {"pending_contests": "MN-US-HOU-01"},
            {"pending_contests": ["MN-US-SEN-2", "MN-US-HOU-01"]},  # not sorted
            {"pending_contests": ["MN-US-HOU-01", "MN-US-HOU-01"]},  # not distinct
            {"pending_contests": ["mn-01"]},
            {"pending_contests": [1]},
            {"pending_note": "a note with no race"},
            {**held, "pending_note": " "},
            {**held, "pending_note": "x" * 201},
            {**held, "pending_notes": "misspelled"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                publication.attestation({**good, **change})

    def test_a_feed_that_holds_races_back_is_recorded_without_anyone_attesting_it(self):
        held = {"mode": "source_feed", "pending_contests": ["LA-US-HOU-05-R", "LA-US-HOU-06-R"]}
        noted = {**held, "pending_note": "December 12 runoff"}
        self.assertEqual(publication.attestation(held), held)
        self.assertEqual(publication.attestation(noted), noted)
        for bad in (
            {"mode": "source_feed"},
            {"mode": "source_feed", "pending_contests": []},
            {**held, "pending_contests": ["LA-US-HOU-06-R", "LA-US-HOU-05-R"]},
            {**held, "attested_by": "Operator"},  # no one attests a feed's own record
            {**held, "pending_note": " "},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                publication.attestation(bad)
        # A contest ID may carry a runoff or special suffix, which an operator's record allows too.
        publication.check_pending_fields(
            {"pending_contests": ["GA-US-SEN-2-S", "LA-US-HOU-05-R", "MN-US-HOU-01"]}
        )
        with self.assertRaises(ValueError):
            publication.check_pending_fields({"pending_contests": ["LA-05-r"]})

    def test_a_release_records_the_races_its_own_parse_says_its_feed_holds_back(self):
        def report(**stats):
            return {"parser_report": stats}

        self.assertIsNone(publication.feed_pending(report()))
        self.assertIsNone(publication.feed_pending({"parser_report": None}))
        self.assertIsNone(publication.feed_pending(report(pending_contests=[])))
        self.assertEqual(
            publication.feed_pending(
                report(
                    pending_contests=["LA-US-HOU-06-R", "LA-US-HOU-05-R"],
                    pending_note="December 12 runoff",
                )
            ),
            {
                "mode": "source_feed",
                "pending_contests": ["LA-US-HOU-05-R", "LA-US-HOU-06-R"],
                "pending_note": "December 12 runoff",
            },
        )

    def test_a_changed_or_cleared_feed_record_is_never_taken_for_the_live_publication(self):
        held = {"mode": "source_feed", "pending_contests": ["LA-US-HOU-05-R"]}
        operator = {"mode": "approved_snapshot", "certified_on": "2026-11-24"}
        # Nothing held back now: the live publication's own record must not be a feed's (a runoff
        # since certified), but an operator's attestation is left alone, as before.
        self.assertTrue(publication.same_record({"attestation": None}, None))
        self.assertTrue(publication.same_record({}, None))
        self.assertTrue(publication.same_record({"attestation": operator}, None))
        self.assertFalse(publication.same_record({"attestation": held}, None))
        # Races held back: the live publication must hold exactly those.
        self.assertTrue(publication.same_record({"attestation": held}, held))
        self.assertFalse(publication.same_record({"attestation": None}, held))
        self.assertFalse(
            publication.same_record(
                {"attestation": held},
                {**held, "pending_contests": ["LA-US-HOU-05-R", "LA-US-HOU-06-R"]},
            )
        )

    def test_the_races_held_back_must_be_the_states_own(self):
        publication.check_pending("MN", None)
        publication.check_pending("MN", {"mode": "approved_snapshot"})
        publication.check_pending("MN", {"pending_contests": ["MN-US-HOU-01", "MN-US-SEN-2"]})
        for state, contests in (
            ("MN", ["WI-US-HOU-01"]),
            ("MN", ["MN-US-HOU-99"]),
            ("WI", ["MN-US-HOU-01"]),
        ):
            with (
                self.subTest(state=state, contests=contests),
                self.assertRaisesRegex(ValueError, "not .* races"),
            ):
                publication.check_pending(state, {"pending_contests": contests})

    def test_equivalent_iowa_archive_can_reuse_the_current_publication(self):
        conn = MagicMock()
        conn.__enter__.return_value = conn
        publication_id = uuid.uuid4()
        metadata = {"source_id": IOWA_SOURCE, "state": "IA", "release_id": 7479}
        current = {
            "publication_id": publication_id,
            "release_id": 7640,
            "transform_sha256": "code-hash",
            "status": "test",
        }
        with (
            patch.object(publication, "connect", return_value=conn),
            patch.object(publication, "publication_lock"),
            patch.object(publication, "release_metadata", return_value=metadata),
            patch.object(publication, "current_publication", return_value=current),
            patch.object(publication, "project_hash", return_value="code-hash"),
            patch.object(release_rules.ia.RULES, "equivalent", return_value=True) as equivalent,
            patch.object(publication, "same_results") as same,
            patch.object(publication, "build_candidate") as build,
        ):
            root = Path(__file__).resolve().parents[1]
            result = publish(root, {}, 7479, "test", skip_current=True)
            self.assertEqual(
                result,
                {
                    "outcome": "already_current",
                    "publication_id": str(publication_id),
                    "release_id": 7640,
                },
            )
            with self.assertRaisesRegex(ValueError, "earlier release"):
                publish(root, {}, 7479, "unofficial", skip_current=True)
            equivalent.assert_called_once_with(conn, current, metadata)
            equivalent.return_value = False
            with self.assertRaisesRegex(ValueError, "earlier release"):
                publish(root, {}, 7479, "test", skip_current=True)
        build.assert_not_called()
        same.assert_not_called()

    def test_earlier_release_with_the_live_outputs_and_update_time_is_not_a_rollback(self):
        live = {
            "output_sha256": {"results.csv": "a" * 64},
            "output_rows": 180,
            "contests": ["WA-US-HOU-01"],
            "minimum_candidates": 2,
            "source_update_text": "2026-11-08T01:04:18.1236473Z",
        }
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = {"parser_report": live}
        current = {"snapshot_id": 2203555, "release_id": 10047}
        incoming = {
            "source_id": "wa_2026_general",
            "snapshot_id": 2133791,
            "release_id": 9807,
            "parser_report": dict(live),
        }
        publication.require_forward_release(conn, current, incoming)
        self.assertEqual(conn.execute.call_args.args[1], (10047,))
        for key, value in (
            ("source_update_text", "2026-11-08T00:04:18Z"),
            ("output_sha256", {"results.csv": "b" * 64}),
            ("output_rows", 179),
            ("source_update_text", None),
        ):
            with (
                self.subTest(key=key),
                self.assertRaisesRegex(ValueError, "earlier release"),
            ):
                publication.require_forward_release(
                    conn, current, {**incoming, "parser_report": {**live, key: value}}
                )
        # Iowa and Florida keep their own, stricter equivalence rules.
        with self.assertRaisesRegex(ValueError, "earlier release"):
            publication.require_forward_release(
                conn, current, {**incoming, "source_id": IOWA_SOURCE}
            )

    def ledger(self, reports, collected=None):
        """A connection answering the two lookups an ordering check makes: a release's parse
        report, and when a snapshot's bytes were first collected."""
        conn = MagicMock()

        def execute(statement, parameters=()):
            cursor = MagicMock()
            if "fetch_attempts" in statement:
                cursor.fetchone.return_value = {"at": (collected or {}).get(parameters[0])}
            else:
                cursor.fetchone.return_value = {"parser_report": reports.get(parameters[0], {})}
            return cursor

        conn.execute.side_effect = execute
        return conn

    def release(self, report, release_id, snapshot_id, source_id="wa_2026_general"):
        return {
            "source_id": source_id,
            "release_id": release_id,
            "snapshot_id": snapshot_id,
            "parser_report": report,
        }

    def test_a_report_time_decides_which_release_is_newer_not_the_load_order(self):
        live = {"source_update_text": "2026-11-05T21:00:00Z", "output_rows": 10}
        older = {"source_update_text": "2026-11-05T20:00:00Z", "output_rows": 9}
        newer = {"source_update_text": "2026-11-05T22:00:00Z", "output_rows": 11}
        current = {"release_id": 10, "snapshot_id": 1}
        conn = self.ledger({10: live})
        # Loaded later, so a higher release number, but the report it holds is older.
        with self.assertRaisesRegex(ValueError, "earlier release.*older"):
            publication.require_forward_release(conn, current, self.release(older, 11, 2))
        # Loaded earlier, a lower release number, but the report is newer.
        publication.require_forward_release(conn, current, self.release(newer, 9, 2))
        # The same report time falls back to load order: a correction loaded later is accepted.
        same = {**live, "output_rows": 12}
        publication.require_forward_release(conn, current, self.release(same, 11, 2))
        with self.assertRaisesRegex(ValueError, "earlier release"):
            publication.require_forward_release(conn, current, self.release(same, 9, 2))

    def test_without_a_report_time_the_snapshots_first_collection_decides(self):
        current = {"release_id": 10, "snapshot_id": 1}
        collected = {1: datetime(2026, 11, 5, 20, tzinfo=timezone.utc)}
        conn = self.ledger({10: {}}, collected)
        # A replay of an older snapshot gets a new, higher release number but was collected first.
        collected[2] = datetime(2026, 11, 5, 19, tzinfo=timezone.utc)
        with self.assertRaisesRegex(ValueError, "earlier release.*older"):
            publication.require_forward_release(conn, current, self.release({}, 11, 2))
        # A snapshot collected after the live one is newer, whatever its release number.
        collected[2] = datetime(2026, 11, 5, 21, tzinfo=timezone.utc)
        publication.require_forward_release(conn, current, self.release({}, 9, 2))
        # When it cannot be told, the load order decides, as before.
        collected[2] = None
        publication.require_forward_release(conn, current, self.release({}, 11, 2))
        with self.assertRaisesRegex(ValueError, "earlier release"):
            publication.require_forward_release(conn, current, self.release({}, 9, 2))

    def test_a_clock_time_with_no_zone_is_not_read_as_a_report_time(self):
        text = {"source_update_text": "11/5/2026 2:04 PM", "output_rows": 5}
        current = {"release_id": 10, "snapshot_id": 1}
        collected = {
            1: datetime(2026, 11, 5, 20, tzinfo=timezone.utc),
            2: datetime(2026, 11, 5, 19, tzinfo=timezone.utc),
        }
        conn = self.ledger({10: text}, collected)
        later_text = {**text, "source_update_text": "11/5/2026 3:04 PM"}
        with self.assertRaisesRegex(ValueError, "earlier release.*older"):
            publication.require_forward_release(conn, current, self.release(later_text, 11, 2))

    def test_an_older_copy_of_the_live_results_is_no_rollback(self):
        live = {
            "output_sha256": {"results.csv": "a" * 64},
            "output_rows": 5,
            "contests": ["WA-US-HOU-01"],
            "source_update_text": "11/5/2026 2:04 PM",
        }
        collected = {
            1: datetime(2026, 11, 5, 20, tzinfo=timezone.utc),
            2: datetime(2026, 11, 5, 19, tzinfo=timezone.utc),
        }
        conn = self.ledger({10: live}, collected)
        current = {"release_id": 10, "snapshot_id": 1}
        # Byte-different copy, seen first but holding the same results: accepted, as before.
        publication.require_forward_release(conn, current, self.release(dict(live), 12, 2))
        different = {**live, "output_rows": 4}
        with self.assertRaisesRegex(ValueError, "earlier release"):
            publication.require_forward_release(conn, current, self.release(different, 12, 2))

    def test_floridas_and_iowas_rules_follow_the_election_definitions_sources(self):
        self.assertIs(
            release_rules.for_source(state_adapter("FL").source_id), release_rules.fl.RULES
        )
        self.assertIs(
            release_rules.for_source(state_adapter("IA").source_id), release_rules.ia.RULES
        )
        # Every other state's source is ordered by the generic rule alone.
        others = {
            code: release_rules.for_source(s.source_id)
            for code, s in STATES.items()
            if code not in ("FL", "IA")
        }
        self.assertEqual({r for r in others.values()}, {release_rules.DEFAULT})
        self.assertIs(release_rules.for_source("no_such_source"), release_rules.DEFAULT)
        self.assertTrue(
            release_rules.fl.RULES.strict_copies and release_rules.ia.RULES.strict_copies
        )
        self.assertFalse(release_rules.DEFAULT.strict_copies)
        # The module holds no state's facts.
        source = Path(publication.__file__).read_text(encoding="utf-8")
        for fact in ("Florida", "Iowa", "FLORIDA", "IOWA"):
            self.assertNotIn(fact, source)

    def test_florida_orders_distinct_snapshots_by_separated_file_time_ranges(self):
        earlier = datetime(2026, 11, 4, 15, 0, 3, tzinfo=timezone.utc)
        later_start = datetime(2026, 11, 4, 21, 48, 3, tzinfo=timezone.utc)
        later_end = datetime(2026, 11, 5, 15, 48, 3, tzinfo=timezone.utc)
        observed = datetime(2026, 11, 6, tzinfo=timezone.utc)
        conn = MagicMock()
        cursor = conn.execute.return_value
        earlier_headers = [
            {"modified": stamp, "first_seen": observed}
            for stamp in ("Wed, 04 Nov 2026 14:33:03 GMT", "Wed, 04 Nov 2026 15:00:03 GMT")
        ]
        cursor.fetchall.return_value = earlier_headers
        current = {"snapshot_id": 959576, "release_id": 5419, "source_modified_at": None}
        incoming = {
            "source_id": FLORIDA_SOURCE,
            "snapshot_id": 931656,
            "release_id": 5317,
            "source_modified_range": (later_start, later_end),
            "source_url": "https://example.org/results.txt",
        }
        publication.require_forward_release(conn, current, incoming)
        self.assertEqual(
            conn.execute.call_args.args[1],
            (FLORIDA_SOURCE, 959576, incoming["source_url"]),
        )

        cursor.fetchall.return_value = [
            {"modified": stamp, "first_seen": observed}
            for stamp in ("Wed, 04 Nov 2026 21:48:03 GMT", "Thu, 05 Nov 2026 15:48:03 GMT")
        ]
        with self.assertRaisesRegex(ValueError, "earlier Florida source file"):
            publication.require_forward_release(
                conn,
                {"snapshot_id": 931656, "release_id": 5317, "source_modified_at": later_end},
                {
                    **incoming,
                    "snapshot_id": 959576,
                    "release_id": 5500,
                    "source_modified_range": (earlier, earlier),
                },
            )

        cursor.fetchall.return_value = earlier_headers
        for ambiguous in (None, (earlier, later_end)):
            with (
                self.subTest(ambiguous=ambiguous),
                self.assertRaisesRegex(ValueError, "earlier release"),
            ):
                publication.require_forward_release(
                    conn,
                    current,
                    {**incoming, "source_modified_range": ambiguous, "release_id": 5500},
                )

    def test_florida_rejects_older_file_before_building_candidate(self):
        earlier = datetime(2026, 11, 4, 15, tzinfo=timezone.utc)
        later = datetime(2026, 11, 5, 15, 48, tzinfo=timezone.utc)
        conn = MagicMock()
        conn.__enter__.return_value = conn
        current = {
            "snapshot_id": 1,
            "release_id": 12,
            "source_modified_at": later,
            "transform_sha256": "code-hash",
            "status": "test",
        }
        incoming = {
            "source_id": FLORIDA_SOURCE,
            "state": "FL",
            "snapshot_id": 2,
            "release_id": 13,
            "source_modified_range": (earlier, earlier),
            "source_url": "https://example.org/results.txt",
        }
        with (
            patch.object(publication, "connect", return_value=conn),
            patch.object(publication, "release_metadata", return_value=incoming),
            patch.object(publication, "current_publication", return_value=current),
            patch.object(release_rules.fl, "file_modified_range", return_value=(later, later)),
            patch.object(publication, "project_hash", return_value="code-hash"),
            patch.object(publication, "same_results") as same,
            patch.object(publication, "build_candidate") as build,
        ):
            with self.assertRaisesRegex(ValueError, "earlier Florida source file"):
                publish(Path(__file__).resolve().parents[1], {}, 13, "test", skip_current=True)
        build.assert_not_called()
        same.assert_not_called()

    def test_florida_file_time_range_requires_valid_past_headers(self):
        conn = MagicMock()
        cursor = conn.execute.return_value
        observed = datetime(2026, 11, 6, tzinfo=timezone.utc)
        valid = {"modified": "Thu, 05 Nov 2026 15:48:03 GMT", "first_seen": observed}
        for rows in (
            [],
            [{**valid, "modified": "invalid"}],
            [{**valid, "modified": "Fri, 06 Nov 2026 01:00:00 GMT"}],
        ):
            with self.subTest(rows=rows):
                cursor.fetchall.return_value = rows
                self.assertIsNone(
                    release_rules.fl.file_modified_range(conn, FLORIDA_SOURCE, 42, "source")
                )


@requires_database
class PublicationDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[1]
        cls.db = migrated()

    def setUp(self):
        self.f = fixtures.ParsingTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.f.source = replace(
            self.f.source,
            source_id="publication_" + uuid.uuid4().hex,
        )

        with connect(self.db) as conn:
            conn.execute("TRUNCATE ops.sources CASCADE")

    def load(self, rows):
        self.f.archive(rows)
        directory = Path(self.f.parse()["output_dir"])
        result = load_parsed(
            self.f.source,
            self.f.settings,
            self.f.root,
            directory,
            self.db,
        )
        self.assertEqual(result["outcome"], "succeeded")
        return result["release_id"]

    def query(self, statement, parameters=()):
        with connect(self.db) as conn:
            return conn.execute(statement, parameters).fetchall()

    def current(self):
        return str(
            self.query("SELECT publication_id FROM serving.current_publications")[0][
                "publication_id"
            ]
        )

    def test_identical_results_from_a_new_snapshot_are_not_republished(self):
        first_release = self.load(self.f.rows)
        first = publish(self.root, self.db, first_release, "test", skip_current=True)

        # Same rows, different raw bytes (as when a file embeds its download time).
        output = io.StringIO(newline="")
        writer = csv.writer(output, delimiter="\t")
        writer.writerow(fixtures.RESULT_HEADER)
        writer.writerows(self.f.rows)
        path = self.f.root / "input.zip"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("results.txt", output.getvalue())
        self.f.install(path)
        directory = Path(self.f.parse()["output_dir"])
        second_release = load_parsed(
            self.f.source, self.f.settings, self.f.root, directory, self.db
        )["release_id"]
        self.assertNotEqual(first_release, second_release)

        repeat = publish(self.root, self.db, second_release, "test", skip_current=True)
        self.assertEqual(repeat["outcome"], "already_current")
        self.assertEqual(repeat["publication_id"], first["publication_id"])
        self.assertEqual(repeat["identical_to_release"], first_release)
        self.assertEqual(self.query("SELECT count(*) AS n FROM serving.publications")[0]["n"], 1)

        # A real change publishes normally.
        rows = [row.copy() for row in self.f.rows]
        rows[0][9], rows[0][13] = "1", "9"
        changed = publish(self.root, self.db, self.load(rows), "test", skip_current=True)
        self.assertNotEqual(changed["publication_id"], first["publication_id"])

    def test_a_timed_out_jobs_attempt_is_closed_and_older_ones_are_left_alone(self):
        from election_pipeline.deployment import control

        release = self.load(self.f.rows)
        since = datetime.now(timezone.utc)

        def attempt(started):
            attempt_id = uuid.uuid4()
            schema = "p_nc_" + attempt_id.hex
            with connect(self.db) as conn:
                conn.execute(
                    "INSERT INTO ops.publication_attempts (attempt_id, release_id, action, "
                    "started_at, artifacts_path, candidate_schema, transform_sha256, "
                    "requested_status) VALUES (%s,%s,'publish',%s,'unused',%s,%s,'test')",
                    (attempt_id, release, started, schema, "0" * 64),
                )
                conn.execute(f'CREATE SCHEMA "{schema}_marts"')
            return attempt_id, schema

        old, old_schema = attempt(datetime(2026, 11, 6, tzinfo=timezone.utc))
        new, new_schema = attempt(datetime.now(timezone.utc))
        prod = {
            "POSTGRES_HOST": self.db["host"],
            "POSTGRES_PORT": str(self.db["port"]),
            "POSTGRES_DB": self.db["dbname"],
            "PIPELINE_DB_USER": self.db["user"],
            "PIPELINE_DB_PASSWORD": self.db["password"],
        }
        self.assertEqual(control.close_interrupted(prod, self.f.source.source_id, since), 1)
        rows = {
            r["attempt_id"]: r
            for r in self.query(
                "SELECT attempt_id, outcome, finished_at, error_message "
                "FROM ops.publication_attempts"
            )
        }
        self.assertEqual(rows[new]["outcome"], "failed")
        self.assertIsNotNone(rows[new]["finished_at"])
        self.assertEqual(rows[new]["error_message"], control.INTERRUPTED)
        self.assertEqual(rows[old]["outcome"], "running")  # a past record stays as it was
        schemas = {r["nspname"] for r in self.query("SELECT nspname FROM pg_namespace")}
        self.assertNotIn(new_schema + "_marts", schemas)
        self.assertIn(old_schema + "_marts", schemas)
        # Nothing left to close; another source's attempts are never touched.
        self.assertEqual(control.close_interrupted(prod, self.f.source.source_id, since), 0)
        self.assertEqual(control.close_interrupted(prod, "another_source", since), 0)

    def test_a_historical_publication_is_frozen_but_never_live(self):
        older = self.load(self.f.rows)
        rows = [row.copy() for row in self.f.rows]
        rows[0][9], rows[0][13] = "1", "9"
        newer = self.load(rows)
        live = publish(self.root, self.db, newer, "unofficial")
        # An older release is refused as a live one ...
        with self.assertRaisesRegex(ValueError, "earlier release"):
            publish(self.root, self.db, older, "unofficial", skip_current=True)
        # ... but can be frozen as history: it is not the live publication, and it is built once.
        history = publish(self.root, self.db, older, "unofficial", historical=True)
        self.assertEqual(history["outcome"], "published")
        self.assertNotEqual(history["publication_id"], live["publication_id"])
        self.assertEqual(self.current(), live["publication_id"])
        self.assertEqual(
            self.query(
                "SELECT count(*) AS n FROM serving.contest_results WHERE publication_id=%s",
                (history["publication_id"],),
            )[0]["n"],
            len(CONTESTS),
        )
        again = publish(self.root, self.db, older, "unofficial", historical=True)
        self.assertEqual(again, {**again, "outcome": "already_current"})
        self.assertEqual(again["publication_id"], history["publication_id"])
        self.assertEqual(
            self.query("SELECT count(*) AS n FROM serving.publications")[0]["n"],
            2,
        )
        attempt = self.query(
            "SELECT previous_publication_id FROM ops.publication_attempts WHERE publication_id=%s",
            (history["publication_id"],),
        )[0]
        self.assertIsNone(attempt["previous_publication_id"])

    def test_publication_failure_idempotency_corrections_and_restore(self):
        first_release = self.load(self.f.rows)
        first = publish(self.root, self.db, first_release, "test")
        first_id = first["publication_id"]
        self.assertEqual(self.current(), first_id)

        repeat = publish(self.root, self.db, first_release, "test")
        self.assertEqual(repeat["outcome"], "skipped")
        self.assertEqual(repeat["publication_id"], first_id)
        self.assertEqual(
            self.query("SELECT count(*) AS n FROM serving.publications")[0]["n"],
            1,
        )

        rows = [row.copy() for row in self.f.rows]
        rows[0][9], rows[0][13] = "1", "9"  # Downward correction.
        second_release = self.load(rows)

        with connect(self.db) as conn:
            # Take one precinct row (and its vote methods) out of the loaded release.
            for table in ("result_methods", "results"):
                conn.execute(
                    f"DELETE FROM landing.{table} WHERE release_id=%s AND source_line=2",
                    (second_release,),
                )

        with self.assertRaisesRegex(ValueError, "dbt build failed"):
            publish(self.root, self.db, second_release, "test")

        self.assertEqual(self.current(), first_id)
        self.assertEqual(
            self.query("SELECT count(*) AS n FROM serving.publications")[0]["n"],
            1,
        )

        # Repair the deliberately damaged fixture in the disposable database.
        with connect(self.db) as conn:
            conn.execute(
                "INSERT INTO landing.results SELECT %s, source_line, state, unit_type, county,"
                " precinct, contest_id, source_contest_id, source_candidate_id, choice,"
                " choice_party, 9, precincts_reporting, precincts_total, attributes, county_fips"
                " FROM landing.results WHERE release_id=%s AND source_line=2",
                (second_release, first_release),
            )
            conn.execute(
                "INSERT INTO landing.result_methods SELECT %s, source_line, method,"
                " CASE method WHEN 'election_day' THEN 1 ELSE votes END"
                " FROM landing.result_methods WHERE release_id=%s AND source_line=2",
                (second_release, first_release),
            )

        second = publish(self.root, self.db, second_release, "test")
        self.assertNotEqual(self.current(), first_id)

        totals = self.query("""
            SELECT publication_id, sum(total_votes) AS n
            FROM serving.contest_results
            GROUP BY publication_id
        """)
        self.assertEqual(
            {str(r["publication_id"]): r["n"] for r in totals},
            # Two precincts of 10 votes in each NC race; the correction removes one vote.
            {first_id: 20 * len(CONTESTS), second["publication_id"]: 20 * len(CONTESTS) - 1},
        )

        original = publication.promote

        def fail_after_copy(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("Simulated failure after copying outputs")

        with patch.object(publication, "promote", side_effect=fail_after_copy):
            with self.assertRaisesRegex(RuntimeError, "after copying"):
                publish(self.root, self.db, second_release, "unofficial")

        self.assertEqual(self.current(), second["publication_id"])
        self.assertEqual(
            self.query("SELECT count(*) AS n FROM serving.publications")[0]["n"],
            2,
        )
        self.assertEqual(
            self.query(
                """
                SELECT count(*) AS n
                FROM serving.contest_results
                """
            )[0]["n"],
            # One candidate per race in each of the two publications.
            2 * len(CONTESTS),
        )

        restore(self.db, uuid.UUID(first_id))
        self.assertEqual(self.current(), first_id)

        with connect(self.db) as conn:
            conn.execute("SELECT pg_advisory_lock(20261103, 1)")
            with self.assertRaisesRegex(ValueError, "already running"):
                publish(self.root, self.db, second_release, "test")

        with connect(self.db) as conn, conn.transaction():
            conn.execute("SET LOCAL ROLE election_dashboard")
            self.assertEqual(
                conn.execute("SELECT count(*) AS n FROM serving.publications").fetchone()["n"],
                2,
            )
            self.assertFalse(
                conn.execute("""
                    SELECT has_table_privilege(
                        current_user,
                        'serving.current_publications',
                        'UPDATE'
                    ) AS ok
                """).fetchone()["ok"]
            )
            self.assertFalse(
                conn.execute("""
                    SELECT has_schema_privilege(
                        current_user, 'landing', 'USAGE'
                    ) AS ok
                """).fetchone()["ok"]
            )


class ContestContractTests(unittest.TestCase):
    def metadata(self, state, contests):
        return {
            "release_id": 1,
            "election_date": "2026-11-03",
            "state": state,
            "dataset": "election_results",
            "parser_report": {"contests": contests},
        }

    def test_an_optional_house_release_has_every_race_or_every_other_race(self):
        full = ["MS-US-HOU-01", "MS-US-HOU-02", "MS-US-HOU-03", "MS-US-HOU-04", "MS-US-SEN-2"]
        for contests in (["MS-US-SEN-2"], full):
            variables = publication.build_variables(self.metadata("MS", contests))
            self.assertEqual(variables["races"], contests)
        for contests in (["MS-US-HOU-01", "MS-US-SEN-2"], full[::-1], [], None):
            with self.subTest(contests=contests), self.assertRaisesRegex(ValueError, "contract"):
                publication.build_variables(self.metadata("MS", contests))
        # A state without an optional House still needs every race.
        senate_only = [c for c in sorted(CONTESTS.values()) if "-US-SEN-" in c]
        with self.assertRaisesRegex(ValueError, "contract"):
            publication.build_variables(self.metadata("NC", senate_only))
