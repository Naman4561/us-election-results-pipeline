"""Maine's official tabulations and District 2 ranked-choice summary, imported by hand.

The fixture packs the files the operator saved on November 23, 2026, unchanged
(``tests/fixtures/maine/provenance.json``).
"""

import csv
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from loading import migrated, requires_database
from test_new_states import relabel

from election_pipeline import publication
from election_pipeline.dashboard.server import STATIC, make_payload
from election_pipeline.database import connect, load_parsed
from election_pipeline.manual import import_file
from election_pipeline.parsers import me
from election_pipeline.parsing import parse_source
from election_pipeline.settings import load_config

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/maine"
DOWNLOADED = "2026-11-23T20:48:35+00:00"
DECLARED = "2026-11-23T15:00:00-05:00"
EXPECTED = {
    "ME-US-SEN-2": {"Susan M. Collins": 338596, "Troy D. Jackson": 379629, "Write-in": 527},
    "ME-ST-GOV": {
        "Rick Bennett": 58241,
        "Robert B. Charles": 272710,
        "Hannah M. Pingree": 391364,
        "Write-in": 109,
    },
    "ME-US-HOU-01": {"Chellie Pingree": 252194, "Ronald C. Russell": 130155},
    "ME-US-HOU-02": {"Matthew G. Dunlap": 164889, "Paul R. LePage": 170419, "Write-in": 125},
}
# Military and overseas ballots' candidate votes, in no county.
UOCAVA = {"ME-US-SEN-2": 4823, "ME-ST-GOV": 4818, "ME-US-HOU-01": 2897, "ME-US-HOU-02": 1942}
SENATE = "US Senate - FINAL.xlsx"
DISTRICT_2 = "Rep to Congress District 2.xlsx"


def members():
    with zipfile.ZipFile(FIXTURE / "results.zip") as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def packed(data):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, value in data.items():
            archive.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), value)
    return out.getvalue()


class MaineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings, sources = load_config(ROOT / "config")
        self.source = sources["me_2026_general"]

    def imported(self, raw):
        path = self.root / "inbox" / "results.zip"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
        receipt = import_file(
            self.source,
            self.settings,
            self.root,
            path,
            DOWNLOADED,
            hashlib.sha256(raw).hexdigest(),
            declared_generated_at=DECLARED,
        )
        return parse_source(self.source, self.settings, self.root, sha256=receipt["sha256"])

    def read(self, report, name):
        with (Path(report["output_dir"]) / name).open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_the_fixture_packs_the_saved_files(self):
        ledger = json.loads((FIXTURE / "provenance.json").read_text())
        self.assertEqual(
            hashlib.sha256((FIXTURE / "results.zip").read_bytes()).hexdigest(), ledger["sha256"]
        )
        self.assertEqual(
            {n: hashlib.sha256(v).hexdigest() for n, v in members().items()}, ledger["members"]
        )

    def test_every_race_by_county_with_overseas_ballots_statewide_only(self):
        report = self.imported((FIXTURE / "results.zip").read_bytes())
        self.assertEqual(report["outcome"], "parsed", report)
        self.assertEqual(report["statewide_only_votes"], UOCAVA)
        self.assertEqual(report["ballot_totals"]["ME-US-SEN-2"], 731486)
        self.assertEqual(
            report["ranked_choice"]["ME-US-HOU-02"],
            {
                "rounds": 3,
                "elected": "Paul R. LePage",
                "elected_votes": 170890,
                "continuing_ballots": 336322,
                "ballots": 341526,
            },
        )
        # The three rounds as published: the write-in line is eliminated after round 2 and its
        # ballots move; blanks are the ballots with no ranking, exhausted ballots are every
        # inactive ballot but the overvotes.
        rounds = {}
        for found in self.read(report, "rcv_rounds.csv"):
            self.assertEqual((found["contest_id"], found["county"]), ("ME-US-HOU-02", ""))
            rounds.setdefault(int(found["round"]), []).append(
                (found["kind"], found["choice"], int(found["votes"]), found["outcome"])
            )
        self.assertEqual(
            rounds,
            {
                1: [
                    ("candidate", "Matthew G. Dunlap", 165178, "continuing"),
                    ("candidate", "Paul R. LePage", 170710, "continuing"),
                    ("candidate", "Write-in", 1243, "continuing"),
                    ("blanks", "", 3638, ""),
                    ("exhausted", "", 499, ""),
                    ("overvotes", "", 258, ""),
                ],
                2: [
                    ("candidate", "Matthew G. Dunlap", 165178, "continuing"),
                    ("candidate", "Paul R. LePage", 170710, "continuing"),
                    ("candidate", "Write-in", 1243, "eliminated"),
                    ("blanks", "", 3638, ""),
                    ("exhausted", "", 499, ""),
                    ("overvotes", "", 258, ""),
                ],
                3: [
                    ("candidate", "Matthew G. Dunlap", 165432, "defeated"),
                    ("candidate", "Paul R. LePage", 170890, "elected"),
                    ("blanks", "", 3638, ""),
                    ("exhausted", "", 1298, ""),
                    ("overvotes", "", 268, ""),
                ],
            },
        )
        for number, found in rounds.items():
            self.assertEqual(sum(v for _, _, v, _ in found), 341526, number)
        self.assertEqual(
            report["places_without_county_code"], {"ME-US-SEN-2": ["Woodstock/Milton Twp (Oxford)"]}
        )
        statewide = {}
        for found in self.read(report, "contest_results.csv"):
            statewide.setdefault(found["contest_id"], {})[found["choice"]] = int(
                found["total_votes"]
            )
        self.assertEqual(statewide, EXPECTED)
        counties = {}
        for found in self.read(report, "county_results.csv"):
            race = counties.setdefault(found["contest_id"], {})
            race[found["choice"]] = race.get(found["choice"], 0) + int(found["total_votes"])
        for race, votes in counties.items():
            self.assertEqual(sum(EXPECTED[race].values()) - sum(votes.values()), UOCAVA[race])
        geo = json.loads((STATIC / "me-map.json").read_text())
        self.assertEqual(
            {c.upper() for c in me.COUNTIES.values()}, {f["id"] for f in geo["counties"]}
        )
        self.assertEqual(len(geo["districts"]), 2)

    def test_the_dashboard_shows_the_rounds_of_district_2_alone(self):
        report = self.imported((FIXTURE / "results.zip").read_bytes())
        geo = json.loads((STATIC / "me-map.json").read_text())
        contests = [
            {**r, "total_votes": int(r["total_votes"])}
            for r in self.read(report, "contest_results.csv")
        ]
        counties = [
            {**r, "total_votes": int(r["total_votes"])}
            for r in self.read(report, "county_results.csv")
        ]
        rounds = [
            {
                **r,
                "round": int(r["round"]),
                "votes": int(r["votes"]),
                "outcome": r["outcome"] or None,
            }
            for r in self.read(report, "rcv_rounds.csv")
        ]

        def payload(rows):
            return make_payload(
                geo, {"status": "official"}, counties, contests, state="ME", rcv_rows=rows
            )["races"]

        house = payload(rounds)["ME-US-HOU-02"]["ranked_choice"]
        self.assertEqual((house["elected"], house["final_round"]), ("Paul R. LePage", 3))
        self.assertEqual(
            [(c["name"], c["votes"], c["outcome"]) for c in house["rounds"][0]["candidates"]],
            [
                ("Paul R. LePage", 170710, "continuing"),
                ("Matthew G. Dunlap", 165178, "continuing"),
                ("Write-in", 1243, "continuing"),
            ],
        )
        last = house["rounds"][-1]
        self.assertEqual(
            [(c["name"], c["votes"], c["outcome"]) for c in last["candidates"]],
            [("Paul R. LePage", 170890, "elected"), ("Matthew G. Dunlap", 165432, "defeated")],
        )
        self.assertEqual(
            (last["continuing"], last["exhausted"], last["blanks"]), (336322, 1298, 3638)
        )
        # Maine reports its rounds statewide only, and for District 2 alone.
        self.assertNotIn("counties", house)
        for race in ("ME-US-SEN-2", "ME-ST-GOV", "ME-US-HOU-01"):
            self.assertNotIn("ranked_choice", payload(rounds)[race])
        # A publication made before the tabulation was imported has none.
        self.assertNotIn("ranked_choice", payload([])["ME-US-HOU-02"])
        for rows in (
            [{**r, "contest_id": "ME-US-SEN-2"} for r in rounds],
            [r for r in rounds if r["round"] != 2],
            [r for r in rounds if r["outcome"] != "elected"],
        ):
            with self.assertRaises(ValueError):
                payload(rows)

    def test_a_changed_or_missing_file_is_refused(self):
        senate, district = members()[SENATE], members()[DISTRICT_2]

        def text(raw, old, new):
            # A text or number cell's content, whichever the sheet stores it as.
            return relabel(raw, f">{old}<".encode(), f">{new}<".encode())

        summary = members()[me.RCV_SUMMARY]
        changes = {
            # A town's count no longer adds up to its ballots cast.
            "count": {SENATE: text(senate, "4959", "4960")},
            "party": {SENATE: text(senate, "Republican", "Whig")},
            "county": {DISTRICT_2: text(district, "WAS Total", "XYZ Total")},
            "ranked choice": {me.RCV_SUMMARY: summary.replace(b"341526", b"341527")},
            # A round's votes no longer add up to its active ballots.
            "round": {me.RCV_SUMMARY: summary.replace(b"170710,50.63%,0,", b"170711,50.63%,0,", 1)},
            # A transfer no longer moves the eliminated candidate's ballots.
            "transfer": {me.RCV_SUMMARY: summary.replace(b",-1243,0,0.00%", b",-1242,0,0.00%")},
            # The winner named is not the last round's leader.
            "winner": {
                me.RCV_SUMMARY: summary.replace(
                    b'Winner(s),"LePage, Paul R."', b'Winner(s),"Dunlap, Matthew G."'
                )
            },
        }
        for name, change in changes.items():
            raw = next(iter(change.values()))
            self.assertNotEqual(raw, members()[next(iter(change))], name)
            with self.subTest(name), self.assertRaisesRegex(ValueError, "rejected"):
                self.imported(packed(members() | change))
        with self.assertRaisesRegex(ValueError, "rejected"):
            data = members()
            data.pop(DISTRICT_2)
            self.imported(packed(data))


@requires_database
class MaineDatabaseTests(unittest.TestCase):
    def test_district_2_rounds_are_loaded_checked_by_dbt_and_published(self):
        db = migrated()
        with connect(db) as conn:
            conn.execute("TRUNCATE ops.sources CASCADE")
        fixture = MaineTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        report = fixture.imported((FIXTURE / "results.zip").read_bytes())
        self.assertEqual(report["outcome"], "parsed", report)
        loaded = load_parsed(
            fixture.source, fixture.settings, fixture.root, Path(report["output_dir"]), db
        )
        self.assertEqual(loaded["outcome"], "succeeded", loaded)
        prepared = publication.prepare(ROOT, db, loaded["release_id"], "unofficial")
        published = publication.publish_prepared(ROOT, db, prepared["candidate_id"])
        self.assertEqual(published["outcome"], "published", published)
        with connect(db) as conn:
            elected = conn.execute(
                "SELECT round, choice, votes FROM serving.rcv_rounds "
                "WHERE publication_id=%s AND outcome='elected'",
                (published["publication_id"],),
            ).fetchall()
            self.assertEqual(
                [(r["round"], r["choice"], r["votes"]) for r in elected],
                [(3, "Paul R. LePage", 170890)],
            )
            # Three rounds: 3 candidates + 3 kinds, 3 + 3, then 2 candidates + 3 kinds.
            self.assertEqual(
                conn.execute(
                    "SELECT count(*) AS n FROM serving.rcv_rounds WHERE publication_id=%s",
                    (published["publication_id"],),
                ).fetchone()["n"],
                6 + 6 + 5,
            )
            conn.execute("SET ROLE election_dashboard")
            self.assertTrue(
                conn.execute(
                    "SELECT has_table_privilege(current_user, 'serving.rcv_rounds', 'SELECT') AS ok"
                ).fetchone()["ok"]
            )


if __name__ == "__main__":
    unittest.main()
