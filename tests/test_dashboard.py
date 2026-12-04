"""Known-answer result semantics and HTTP publication consistency checks."""

import copy
import json
import time
import unittest
from threading import Event
from unittest.mock import MagicMock, patch

try:
    from demo_national import demo_national
    from fastapi.testclient import TestClient

    from election_pipeline.dashboard.server import (
        STATIC,
        PublishedResults,
        as_current,
        as_current_ids,
        create_app,
        demo_payload,
        make_payload,
        national_payload,
        party_group,
        summarize,
    )
except ImportError:
    TestClient = None

from election_pipeline.states import state_adapter

RACES = state_adapter("NC").races
METHODS = state_adapter("NC").methods[1:]


@unittest.skipUnless(TestClient, "Install postgres, dashboard extras and httpx")
class PublishedBeforeTheConventionTests(unittest.TestCase):
    """A source is republished under the contest id convention one at a time after a release, so
    for a while some publications still carry the ids they were made with."""

    def test_rows_and_certifications_made_before_are_read_as_the_races_they_named(self):
        rows = [
            {"contest_id": "NC-SEN", "choice": "A"},
            {"contest_id": "NC-US-SEN-2", "choice": "B"},
            {"contest_id": "NC-GOV", "choice": "C"},
            {"contest_id": "NC-04", "choice": "D"},
        ]
        self.assertEqual(
            [r["contest_id"] for r in as_current_ids(rows)],
            ["NC-US-SEN-2", "NC-US-SEN-2", "NC-ST-GOV", "NC-US-HOU-04"],
        )
        self.assertEqual(rows[0]["contest_id"], "NC-SEN", "the rows it was given are not changed")
        held = {"attestation": {"mode": "certified_file", "pending_contests": ["NC-01", "NC-SEN"]}}
        self.assertEqual(
            as_current(held)["attestation"]["pending_contests"], ["NC-US-HOU-01", "NC-US-SEN-2"]
        )
        self.assertEqual(held["attestation"]["pending_contests"], ["NC-01", "NC-SEN"])
        for plain in ({}, {"attestation": None}, {"attestation": {"mode": "source_feed"}}):
            self.assertEqual(as_current(plain), plain)


@unittest.skipUnless(TestClient, "Install postgres, dashboard extras and httpx")
class DashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.geo = json.loads((STATIC / "nc-map.json").read_text())

    def row(self, name="A", party="DEM", votes=10):
        return {
            "county": "Wake",
            "contest_id": "NC-US-SEN-2",
            "choice": name,
            "choice_party": party,
            "total_votes": votes,
            "election_day": votes,
            "early_voting": 0,
            "absentee_by_mail": 0,
            "provisional": 0,
        }

    def test_zero_tie_other_unknown_and_method_specific_lead(self):
        self.assertEqual(summarize([self.row(votes=0)], "total_votes")["status"], "unreported")
        rows = [self.row(), self.row("B", "REP")]
        self.assertEqual(summarize(rows, "total_votes")["status"], "tie")
        self.assertIsNone(summarize(rows, "total_votes")["leader"])
        self.assertEqual(party_group("UNA", "Independent"), "OTHER")
        self.assertEqual(party_group(None, "Write-In"), "OTHER")
        self.assertEqual(party_group(None, "Unknown candidate"), "UNKNOWN")
        rows[1].update(total_votes=20, election_day=0, early_voting=20)
        self.assertEqual(summarize(rows, "total_votes")["leader"], "REP")
        self.assertEqual(summarize(rows, "election_day")["leader"], "DEM")

    def test_vote_arithmetic_geography_and_reconciliation_are_enforced(self):
        row = self.row()
        complete = [{**row, "contest_id": identity} for identity in RACES]
        payload = make_payload(self.geo, {"publication_id": "one"}, complete, complete)
        self.assertEqual(
            payload["races"]["NC-US-SEN-2"]["counties"]["WAKE"]["stats"]["total_votes"]["total"], 10
        )
        for bad in ({**row, "county": "Unknown county"}, {**row, "election_day": 9}):
            with self.assertRaises(ValueError):
                make_payload(self.geo, {}, [bad], [row])
        with self.assertRaises(ValueError):
            make_payload(
                self.geo, {}, complete, [{**complete[0], "total_votes": 11}, *complete[1:]]
            )
        with self.assertRaisesRegex(ValueError, "every race"):
            make_payload(self.geo, {}, complete[:-1], complete[:-1])

    def test_a_published_row_joins_the_map_through_its_fips_not_its_spelling(self):
        complete = [{**self.row(), "contest_id": identity} for identity in RACES]
        with_fips = [
            {**r, "county_fips": "37183", "county": "Wake County (respelled)"} for r in complete
        ]
        payload = make_payload(self.geo, {}, with_fips, complete)
        self.assertEqual(
            payload["races"]["NC-US-SEN-2"]["counties"]["WAKE"]["stats"]["total_votes"]["total"], 10
        )
        # A FIPS the map lacks is refused, whatever the name says.
        lost = [{**r, "county_fips": "99999"} for r in complete]
        with self.assertRaisesRegex(ValueError, "supported geography"):
            make_payload(self.geo, {}, lost, complete)
        # A row without one (a publication from before FIPS) still joins by its name.
        old = [{**r, "county_fips": ""} for r in complete]
        self.assertEqual(
            make_payload(self.geo, {}, old, complete)["races"]["NC-US-SEN-2"]["counties"].keys(),
            payload["races"]["NC-US-SEN-2"]["counties"].keys(),
        )

    def test_http_etag_changes_with_publication_and_restore(self):
        first = demo_payload(self.geo)
        second = copy.deepcopy(first)
        second["publication"]["publication_id"] = "second"
        current = [first]
        with TestClient(create_app(state_providers={"NC": lambda: current[0]})) as client:
            one = client.get("/api/states/NC")
            self.assertEqual(one.status_code, 200)
            tag = one.headers["etag"]
            self.assertEqual(
                client.get("/api/states/NC", headers={"If-None-Match": tag}).status_code, 304
            )
            current[0] = second
            two = client.get("/api/states/NC", headers={"If-None-Match": tag})
            self.assertEqual(two.status_code, 200)
            self.assertEqual(two.json()["publication"]["publication_id"], "second")
            current[0] = first
            restored = client.get("/api/states/NC", headers={"If-None-Match": two.headers["etag"]})
            self.assertEqual(restored.json()["publication"]["publication_id"], "demo-v1")
            self.assertEqual(client.get("/").status_code, 200)
            self.assertEqual(client.get("/app.js").status_code, 200)

    def test_failure_is_explicit_and_never_substitutes_demo_data(self):
        def fail():
            raise ValueError("private-password-must-not-leak")

        with TestClient(create_app(state_providers={"NC": fail})) as client:
            response = client.get("/api/states/NC")
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("private-password", response.text)
            self.assertNotIn("demo", response.text)

    def test_reader_pins_the_publication_for_both_queries_and_cache(self):
        conn = MagicMock()
        conn.__enter__.return_value = conn
        conn.transaction.return_value.__enter__.return_value = None
        metadata = {"publication_id": "old", "release_id": 1, "status": "test"}
        row = self.row()
        # Role check, current publication, then rows and method rows for counties and contests.
        responses = [MagicMock() for _ in range(7)]
        responses[1].fetchone.return_value = {
            "rolsuper": False,
            "rolcreatedb": False,
            "rolcreaterole": False,
        }
        responses[2].fetchone.return_value = metadata
        totals = {k: v for k, v in row.items() if k not in METHODS}
        for index, place in ((3, {"county": row["county"]}), (5, {})):
            responses[index].fetchall.return_value = [
                {**totals, **place, "contest_id": identity} for identity in RACES
            ]
            responses[index + 1].__iter__.return_value = iter(
                [
                    {
                        **place,
                        "contest_id": identity,
                        "choice": row["choice"],
                        "method": m,
                        "votes": row[m],
                    }
                    for identity in RACES
                    for m in METHODS
                ]
            )
        conn.execute.side_effect = responses
        with patch("election_pipeline.dashboard.server.psycopg.connect", return_value=conn):
            result = PublishedResults({}, self.geo, "nc_2026_general_all")()
        self.assertEqual(result["publication"]["publication_id"], "old")
        for call in conn.execute.call_args_list[-4:]:
            self.assertEqual(call.args[1], ("old",))

    def test_reader_reuses_a_recent_payload_without_reconnecting(self):
        reader = PublishedResults({}, self.geo, "nc_2026_general_all")
        with patch.object(reader, "read", return_value={"races": {}}) as read:
            first, second = reader(), reader()
            self.assertIs(first, second)
            self.assertEqual(read.call_count, 1)
            reader.recent = (reader.recent[0] - reader.STALE_SECONDS - 1, reader.recent[1])
            reader()
            self.assertEqual(read.call_count, 2)

    def test_reader_serves_a_stale_payload_while_refreshing_in_the_background(self):
        reader = PublishedResults({}, self.geo, "nc_2026_general_all")
        started, release = Event(), Event()

        def slow():
            started.set()
            release.wait(5)
            return {"races": {}, "new": True}

        with patch.object(reader, "read", return_value={"races": {}}):
            old = reader()
        reader.recent = (reader.recent[0] - reader.TTL_SECONDS - 1, old)
        with patch.object(reader, "read", side_effect=slow) as read:
            self.assertIs(reader(), old)
            self.assertTrue(started.wait(5))
            self.assertIs(reader(), old)  # one refresh at a time
            release.set()
            for _ in range(100):
                if not reader.refreshing:
                    break
                time.sleep(0.01)
            self.assertEqual(read.call_count, 1)
            self.assertTrue(reader()["new"])

    def test_national_summary_omits_county_detail_served_per_state(self):
        full = demo_payload(self.geo)
        self.assertTrue(any(c.get("counties") for c in full["races"].values()))
        national = national_payload({"NC": lambda: full})["states"]["NC"]
        for race, contest in national["races"].items():
            self.assertNotIn("counties", contest)
            self.assertEqual(contest["stats"], full["races"][race]["stats"])
        self.assertNotIn("county_feeds", national)
        with TestClient(create_app(demo=True)) as client:
            whole = demo_national()
            state = client.get("/api/states/NC").json()
            self.assertTrue(any(c.get("counties") for c in state["races"].values()))
            national_ms = whole.json()["states"]["MS"]
            detail_ms = client.get("/api/states/MS").json()
            self.assertTrue(national_ms["county_feeds"])
            self.assertEqual(national_ms["county_feeds"], detail_ms["county_feeds"])
            self.assertNotIn("counties", national_ms["races"]["MS-US-SEN-2"])
            self.assertLess(len(whole.content), 1_000_000)
            # A runoff date rides on its race, in the summary and the detail alike.
            national_la = whole.json()["states"]["LA"]["races"]
            detail_la = client.get("/api/states/LA").json()["races"]
            for races in (national_la, detail_la):
                self.assertEqual(
                    {r: c["runoff"] for r, c in races.items() if "runoff" in c},
                    {"LA-US-HOU-05": "2026-12-12", "LA-US-HOU-06": "2026-12-12"},
                )
            self.assertEqual(client.get("/nc-map.json").headers["cache-control"], "no-cache")
            self.assertIn("no-cache", whole.headers["cache-control"])

    def test_boundary_coverage_and_demo_categories(self):
        self.assertEqual(len(self.geo["counties"]), 100)
        self.assertEqual(
            {f["id"] for f in self.geo["districts"]}, {f"NC-US-HOU-{i:02}" for i in range(1, 15)}
        )
        counties = demo_payload(self.geo)["races"]["NC-US-SEN-2"]["counties"]
        self.assertEqual(counties["HYDE"]["stats"]["total_votes"]["leader"], "OTHER")
        self.assertEqual(counties["DARE"]["stats"]["total_votes"]["status"], "tie")
