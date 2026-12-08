"""Utah, Indiana, Missouri, Arkansas and North Dakota: recorded official responses and
adversarial edits.

The fixtures are official bytes captured by the production collector; see
``tests/fixtures/expansion/provenance.json``. Mutations happen in temporary copies.
"""

import csv
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from election_pipeline.collectors import indiana as indiana_collector
from election_pipeline.collectors import vermont as vermont_collector
from election_pipeline.dashboard.server import STATIC
from election_pipeline.parsers import vt
from election_pipeline.parsing import parse_source
from election_pipeline.settings import load_config
from election_pipeline.states import state_adapter
from election_pipeline.storage import ArchiveStore

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/expansion"
LEDGER = json.loads((FIXTURES / "provenance.json").read_text())
SOURCES = {
    "UT": "ut_2026_general",
    "IN": "in_2026_general",
    "AR": "ar_2026_general",
    "ND": "nd_2026_general",
    "LA": "la_2026_general",
    "RI": "ri_2026_general",
    "DE": "de_2026_general",
    "VT": "vt_2026_general",
}
HOSTS = {
    "UT": "electionresults.utah.gov",
    "IN": "enr.indianavoters.in.gov",
    "AR": "enr-results-api.totalresults.com",
    "ND": "api.resultsnd.sos.nd.gov",
    "LA": "voterportal.sos.la.gov",
    "RI": "electionresults.ri.gov",
    "DE": "elections.delaware.gov",
    "VT": "static.electionresults.vermont.gov",
}


def members(code):
    with zipfile.ZipFile(FIXTURES / f"{code.lower()}.zip") as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def edit_json(data, name, change):
    value = json.loads(data[name])
    change(value)
    data[name] = json.dumps(value).encode()


class ExpansionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings, self.sources = load_config(ROOT / "config")

    def parse(self, code, mutate=None):
        self.source = self.sources[SOURCES[code]]
        data = members(code)
        if mutate:
            mutate(data)
        raw = self.root / "input.zip"
        with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, value in data.items():
                archive.writestr(name, value)
        sha = hashlib.sha256(raw.read_bytes()).hexdigest()
        target = ArchiveStore(self.root, self.source).archive_path(sha)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw.read_bytes())
        return parse_source(self.source, self.settings, self.root, sha256=sha)

    def read(self, report, name):
        with (Path(report["output_dir"]) / name).open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        for row in rows:
            for field in state_adapter(self.source.state).methods:
                if field in row:
                    row[field] = int(row[field]) if row[field] else None
        return rows

    def failed(self, code, mutate, message=None):
        report = self.parse(code, mutate)
        self.assertEqual(report["outcome"], "validation_failed", report)
        if message:
            self.assertIn(message, json.dumps(report))
        return report

    def test_fixture_hosts_and_configuration_match(self):
        self.assertEqual(set(LEDGER), set(SOURCES))
        # Each file's SHA-256 is checked in tests/test_fixtures.py.
        for code, entry in LEDGER.items():
            for component in entry["components"]:
                self.assertEqual(component["url"].split("/")[2], HOSTS[code], code)

    # Utah ------------------------------------------------------------------------------

    def test_ut_counties_reconcile_and_the_published_totals_are_kept(self):
        report = self.parse("UT")
        self.assertEqual(report["contest_total_reconciliation"], "passed")
        self.assertIs(report["official_results"], False)
        totals = {
            (r["contest_id"], r["choice"]): r["total_votes"]
            for r in self.read(report, "contest_results.csv")
        }
        data = json.loads(members("UT")["data.json"])
        for item in data["ballotItems"]:
            name = item["name"][0]["text"]
            if name.startswith("U.S. House District "):
                race = f"UT-US-HOU-0{name[-1]}"
                for option in item["summaryResults"]["ballotOptions"]:
                    choice = " ".join(option["name"][0]["text"].split())
                    self.assertEqual(totals[(race, choice)], option["voteCount"], choice)

    def test_ut_parties_come_from_the_party_names_utah_publishes(self):
        rows = self.read(self.parse("UT"), "contest_results.csv")
        parties = {r["choice"]: r["choice_party"] for r in rows}
        self.assertEqual(parties["BEN MCADAMS"], "DEM")
        self.assertEqual(parties["RILEY OWEN"], "REP")
        self.assertEqual(parties["JESSE WEST"], "LIB")
        self.assertNotIn("", set(parties.values()))

        def renamed(data):
            def change(value):
                for item in value["ballotItems"]:
                    for option in (item.get("summaryResults") or {}).get("ballotOptions") or []:
                        if (option.get("party") or {}).get("name"):
                            option["party"]["name"][0]["text"] = "Whig"

            edit_json(data, "data.json", change)

        self.failed("UT", renamed, "not in the reviewed list")

    def test_ut_wrong_election_altered_county_and_new_candidate_are_refused(self):
        def election(data):
            edit_json(data, "data.json", lambda v: v["election"].update(isProduction=False))

        def county(data):
            def change(value):
                option = value["breakdownResults"][0]["ballotOptions"][0]
                option["voteCount"] += 1

            edit_json(data, "item-ut-02.json", change)

        def stranger(data):
            def change(value):
                option = dict(value["breakdownResults"][0]["ballotOptions"][0])
                option["id"] = "00000000-0000-0000-0000-000000000000"
                value["breakdownResults"][0]["ballotOptions"].append(option)

            edit_json(data, "item-ut-01.json", change)

        self.failed("UT", election, "Wrong Utah election")
        self.failed("UT", county)
        self.failed("UT", stranger)

    # Indiana ---------------------------------------------------------------------------

    def test_in_counties_reconcile_and_certification_is_read_from_settings(self):
        report = self.parse("IN")
        self.assertEqual(report["contest_total_reconciliation"], "passed")
        self.assertIs(report["official_results"], False)
        counties = {r["county"] for r in self.read(report, "county_results.csv")}
        self.assertIn("Marion", counties)  # District 7: one county, written as an object

        def certified(data):
            edit_json(data, "settings.json", lambda v: v["Root"].update(Certified="T"))

        self.assertIs(self.parse("IN", certified)["official_results"], True)
        self.failed(
            "IN",
            lambda d: edit_json(d, "settings.json", lambda v: v["Root"].update(Certified="Y")),
            "certified flag",
        )

    def test_in_wrong_election_altered_county_and_missing_county_are_refused(self):
        def election(data):
            edit_json(
                data, "settings.json", lambda v: v["Root"].update(CurrentElection="05/05/2026")
            )

        def region(value, number):
            regions = value["Root"]["OfficeCategory"]["Regions"]["Region"]
            return next(r for r in regions if r["MAP_JURISDICTION_NAME"] == number)

        def county(data):
            def change(value):
                local = region(value, "2")["Races"]["Race"][0]
                local["Candidates"]["Candidate"][0]["TOTAL_VOTES"] += 1

            edit_json(data, "house.json", change)

        def missing(data):
            edit_json(data, "house.json", lambda v: region(v, "3")["Races"]["Race"].pop())

        self.failed("IN", election, "another election")
        self.failed("IN", county)
        self.failed("IN", missing)

    def test_in_candidates_are_kept_by_name_when_indiana_renumbers_its_ids(self):
        def candidates(value):
            for region in value["Root"]["OfficeCategory"]["Regions"]["Region"]:
                races = region["Races"]["Race"]
                for race in races if isinstance(races, list) else [races]:
                    yield from race["Candidates"]["Candidate"]

        def renumbered(data):  # as Indiana's publication of Nov 10, 2026, 07:45 was
            def change(value):
                for candidate in candidates(value):
                    candidate["CANDIDATEID"] = str(int(candidate["CANDIDATEID"]) + 10)

            edit_json(data, "house.json", change)

        before = self.read(self.parse("IN"), "results.csv")
        after = self.read(self.parse("IN", renumbered), "results.csv")
        self.assertEqual(before, after)
        self.assertIn("Frank J. Mrvan", {r["source_candidate_id"] for r in after})

        def split(data):  # one candidate, two IDs within one publication
            def change(value):
                next(candidates(value))["CANDIDATEID"] = "99999"

            edit_json(data, "house.json", change)

        self.failed("IN", split, "candidate differs from the summary")

    def test_in_collector_reads_only_the_named_publication_file(self):
        settings = members("IN")["settings.json"]
        code, letter = indiana_collector.publication(settings)
        self.assertRegex(code, r"^2026")
        self.assertEqual(
            indiana_collector.house_url(self.sources["in_2026_general"].url, letter),
            f"https://enr.indianavoters.in.gov/site/data/OffCatC_1005_{letter}.json",
        )
        for bad in (b"{}", b'{"Root": {"VersionCode": "x", "VersionType": "A"}}'):
            with self.assertRaises(ValueError):
                indiana_collector.publication(bad)
        with self.assertRaises(ValueError):
            indiana_collector.house_url("https://example.com/site/data/settings.json", "A")

    # Arkansas and North Dakota (Tally) -------------------------------------------------

    def test_tally_states_reconcile_and_read_the_official_flag(self):
        for code, members_ in (("AR", ("results-federal.json",)), ("ND", ("results-sw.json",))):
            with self.subTest(code=code):
                report = self.parse(code)
                self.assertEqual(report["contest_total_reconciliation"], "passed")
                self.assertIs(report["official_results"], False)

                def official(data):
                    for name in data:
                        edit_json(data, name, lambda v: v.update(isOfficial=True))

                self.assertIs(self.parse(code, official)["official_results"], True)
                # One document marked official alone is another publication's.
                self.failed(
                    code,
                    lambda d: edit_json(d, members_[0], lambda v: v.update(isOfficial=True)),
                    "different publications",
                )

    def test_ar_names_drop_only_their_own_party_prefix(self):
        rows = self.read(self.parse("AR"), "contest_results.csv")
        names = {(r["contest_id"], r["choice"], r["choice_party"]) for r in rows}
        self.assertIn(("AR-US-SEN-2", "Tom Cotton", "REP"), names)
        self.assertIn(("AR-ST-GOV", "Sarah Huckabee Sanders", "REP"), names)
        self.assertIn(("AR-US-HOU-04", 'James "Rus" Russell, III', "DEM"), names)

    def test_tally_mixed_versions_other_election_and_altered_counties_are_refused(self):
        def version(data):
            edit_json(data, "info.json", lambda v: v.update(versionID="v1"))

        def election(data):
            for name in data:
                edit_json(data, name, lambda v: v.update(electionID="349"))

        def county(data):
            def change(value):
                contest = value["response"]["contests"]["22055"]
                local = next(iter(contest["locations"].values()))
                local["choices"][0]["totalVotes"] += 1
                local["totalVotes"] += 1

            edit_json(data, "results-sw.json", change)

        def write_in(data):
            def change(value):
                value["response"]["contests"]["22055"]["writeInChoices"] = [{"choiceID": "1"}]

            edit_json(data, "results-sw.json", change)

        self.failed("ND", version, "different publications")
        self.failed("ND", election, "another election")
        self.failed("ND", county)
        self.failed("ND", write_in, "unexpected")

    # Louisiana -------------------------------------------------------------------------

    @staticmethod
    def la_flags(**flags):
        """Edit the election list: ``a`` is November 3 (344), ``b`` the December 12 runoff (345)."""

        def mutate(data):
            def change(value):
                for date in value["Dates"]["Date"]:
                    for key, election in (("a", "344"), ("b", "345")):
                        if key in flags and date["PKElectionID"] == election:
                            date["ResultsOfficial"] = flags[key]

            edit_json(data, "dates.json", change)

        return mutate

    def test_la_parishes_reconcile_are_named_and_official_is_read_from_the_dates(self):
        report = self.parse("LA")
        self.assertEqual(report["contest_total_reconciliation"], "passed")
        # The captured list has November 3 official and the runoff, not yet held, not.
        self.assertIs(report["official_results"], True)
        parishes = {r["county"] for r in self.read(report, "county_results.csv")}
        self.assertEqual(len(parishes), 64)
        self.assertIn("St. John The Baptist", parishes)
        # The November election's flag alone decides the publication's status.
        self.assertIs(self.parse("LA", self.la_flags(a="0"))["official_results"], False)
        self.assertIs(self.parse("LA", self.la_flags(a="1", b="1"))["official_results"], True)

    def test_la_runoff_races_are_read_beside_the_november_ones_and_are_pending_until_certified(
        self,
    ):
        report = self.parse("LA")
        self.assertEqual(report["contest_count"], 9)
        self.assertEqual(report["pending_contests"], ["LA-US-HOU-05-R", "LA-US-HOU-06-R"])
        self.assertEqual(report["pending_note"], "December 12 runoff")
        totals = {
            (r["contest_id"], r["choice"]): r["total_votes"]
            for r in self.read(report, "contest_results.csv")
        }
        # Two candidates each, the counts all zero before the election, apart from November's.
        runoff = {k: v for k, v in totals.items() if k[0].endswith("-R")}
        self.assertEqual(
            sorted(runoff),
            [
                ("LA-US-HOU-05-R", '"Gabe" Firment'),
                ("LA-US-HOU-05-R", 'Patricia "Pat" Moore'),
                ("LA-US-HOU-06-R", "Blake Miguez"),
                ("LA-US-HOU-06-R", "Chauna Banks"),
            ],
        )
        self.assertEqual(set(runoff.values()), {0})
        self.assertTrue(any(v for k, v in totals.items() if not k[0].endswith("-R")))
        counties = [
            r
            for r in self.read(report, "county_results.csv")
            if r["contest_id"] == "LA-US-HOU-05-R"
        ]
        self.assertEqual(len({r["county"] for r in counties}), 24)
        # Once the state certifies the runoff nothing is pending, and the November races, which
        # never changed, are untouched.
        certified = self.parse("LA", self.la_flags(b="1"))
        self.assertNotIn("pending_contests", certified)
        self.assertEqual(
            self.read(certified, "contest_results.csv"), self.read(report, "contest_results.csv")
        )

    def test_la_mismatched_parish_unknown_parish_and_lost_election_are_refused(self):
        def parish(data):
            def change(value):
                choice = value["Parishes"]["Parish"][0]["Choice"][0]
                choice["VoteTotal"] = str(int(choice["VoteTotal"]) + 1)

            edit_json(data, "parish-la-sen.json", change)

        def unknown(data):
            edit_json(
                data,
                "parish-la-01.json",
                lambda v: v["Parishes"]["Parish"][0].update(ParishValue="65"),
            )

        def lost(election):
            def mutate(data):
                def change(value):
                    value["Dates"]["Date"] = [
                        d for d in value["Dates"]["Date"] if d["PKElectionID"] != election
                    ]

                edit_json(data, "dates.json", change)

            return mutate

        def runoff_parish(data):
            def change(value):
                choice = value["Parishes"]["Parish"][0]["Choice"][0]
                choice["VoteTotal"] = str(int(choice["VoteTotal"]) + 1)

            edit_json(data, "parish-la-05-r.json", change)

        def runoff_candidate(data):
            def change(value):
                value["Races"]["Race"][0]["Choice"][0]["ID"] = "129999"
                value["Races"]["Race"][1]["Choice"][0]["ID"] = "129998"

            edit_json(data, "votes-r.json", change)

        def runoff_race_gone(data):
            def change(value):
                value["Races"]["Race"] = [
                    r
                    for r in value["Races"]["Race"]
                    if "6th Congressional" not in r["SpecificTitle"]
                ]

            edit_json(data, "races-r.json", change)

        self.failed("LA", parish)
        self.failed("LA", unknown, "unknown or duplicate")
        self.failed("LA", lost("344"), "lacks the election of 11/03/2026")
        # The runoff is read with the same strictness: its election, its parishes, its candidates.
        self.failed("LA", lost("345"), "lacks the election of 12/12/2026")
        self.failed("LA", runoff_parish)
        self.failed("LA", runoff_candidate, "LA-US-HOU-05-R")
        self.failed("LA", runoff_race_gone, "lack a selected contest")

    # Rhode Island ----------------------------------------------------------------------

    def test_ri_keeps_statewide_rows_and_checks_every_town_and_federal_ballot(self):
        report = self.parse("RI")
        self.assertEqual(report["locality_reconciliation"], "passed")
        self.assertIs(report["official_results"], False)
        rows = self.read(report, "results.csv")
        self.assertEqual({r["unit_type"] for r in rows}, {"state"})
        senate = {r["choice"]: r for r in rows if r["contest_id"] == "RI-US-SEN-2"}
        reed = senate["John F. Reed (DEM)"]
        self.assertEqual(reed["choice_party"], "DEM")
        self.assertEqual(
            reed["election_day"] + reed["early_voting"] + reed["absentee_by_mail"],
            reed["total_votes"],
        )

        def town(data):
            def change(value):
                option = value["breakdownResults"][0]["ballotOptions"][0]
                option["voteCount"] += 1
                option["groupResults"][0]["voteCount"] += 1
                value["breakdownResults"][0]["voteTotal"] += 1

            edit_json(data, "item-ri-sen.json", change)

        def federal_ballots_dropped(data):
            def change(value):
                value["breakdownResults"] = [
                    b
                    for b in value["breakdownResults"]
                    if b["locality"]["name"][0]["text"] != "Federal"
                ]
                value["breakdownResultCount"] = len(value["breakdownResults"])

            # Federal-only ballots count in federal races; the governor's row is zero.
            edit_json(data, "item-ri-sen.json", change)

        self.failed("RI", town, "do not add up to the statewide counts")
        self.failed("RI", federal_ballots_dropped, "do not add up to the statewide counts")

    # Delaware --------------------------------------------------------------------------

    def senate_row(self, data, name="CHRIS COONS"):
        rows = json.loads(data["counties.json"])
        return rows, next(
            r for r in rows if r["Contest Title"] == "U.S. Senator" and r["Candidate Name"] == name
        )

    def test_de_counties_add_up_through_wilmington_and_official_is_its_results_type(self):
        report = self.parse("DE")
        self.assertEqual(report["contest_total_reconciliation"], "passed")
        self.assertIs(report["official_results"], False)
        counties = {
            (r["county"], r["choice"]): r["total_votes"]
            for r in self.read(report, "county_results.csv")
            if r["contest_id"] == "DE-US-SEN-2"
        }
        self.assertEqual(counties[("New Castle", "CHRIS COONS")], 144750)

        def official(data):
            for name in ("statewide.json", "counties.json"):
                rows = json.loads(data[name])
                for r in rows:
                    r["Results Type"] = "OFFICIAL RESULTS"
                data[name] = json.dumps(rows).encode()

        self.assertIs(self.parse("DE", official)["official_results"], True)

    def test_de_wilmington_county_and_method_mismatches_are_refused(self):
        def wilmington(data):
            rows, coons = self.senate_row(data)
            coons["Wilmington"] += 1
            data["counties.json"] = json.dumps(rows).encode()

        def kent(data):
            rows, coons = self.senate_row(data)
            coons["Kent"] += 1
            coons["State"] += 1
            data["counties.json"] = json.dumps(rows).encode()

        def methods(data):
            rows = json.loads(data["statewide.json"])
            coons = next(r for r in rows if r["Candidate Name"] == "CHRIS COONS")
            coons["Machine Votes"] = "140,653"
            data["statewide.json"] = json.dumps(rows).encode()

        def party(data):
            rows = json.loads(data["statewide.json"])
            next(r for r in rows if r["Candidate Name"] == "CHRIS COONS")["Party Name"] = "Whig"
            data["statewide.json"] = json.dumps(rows).encode()

        self.failed("DE", wilmington, "do not add up")
        self.failed("DE", kent, "do not add up")
        self.failed("DE", methods, "vote methods do not add up")
        self.failed("DE", party, "not in the reviewed list")

    # Vermont ---------------------------------------------------------------------------

    def office(self, value, title):
        return next(o for part in value["d"] for o in part["o"] if o["on"] == title)

    def test_vt_towns_add_up_to_the_statewide_entry_and_match_the_town_map(self):
        report = self.parse("VT")
        self.assertIs(report["official_results"], False)
        rows = self.read(report, "results.csv")
        towns = {r["county"] for r in rows if r["county"]}
        geography = json.loads((STATIC / "vt-map.json").read_text())
        self.assertLessEqual(
            {t.upper().replace(".", "").replace(" ", "") for t in towns},
            {c["id"] for c in geography["counties"]},
        )
        self.assertIn("Barre City", towns)
        self.assertIn("St. Albans Town", towns)
        self.assertIn("Essex Junction", towns)
        # Burlington is split among six House districts; its entries are added together.
        burlington = sum(
            r["total_votes"]
            for r in rows
            if r["county"] == "Burlington" and r["contest_id"] == "VT-US-HOU-00"
        )
        federal = self.office(
            json.loads(members("VT")["federal.json"]), "REPRESENTATIVE TO CONGRESS"
        )
        expected = sum(
            c["vc"] for e in federal["cs"] if e["tn"] == "BURLINGTON" for c in e["rc"] + e["wc"]
        )
        self.assertEqual(burlington, expected)
        self.assertIn("Write-in", {r["choice"] for r in rows})

    def test_vt_mismatched_town_unknown_party_and_other_election_are_refused(self):
        def town(data):
            def change(value):
                entry = next(
                    e for e in self.office(value, "GOVERNOR")["cs"] if e["tn"] == "ADDISON"
                )
                entry["rc"][0]["vc"] += 1

            edit_json(data, "statewide.json", change)

        def party(data):
            def change(value):
                entry = self.office(value, "REPRESENTATIVE TO CONGRESS")["cs"][0]
                entry["rc"][0]["pn"] = "WHIG"

            edit_json(data, "federal.json", change)

        def election(data):
            edit_json(
                data, "index.json", lambda v: v["electionDetails"].update(isGeneralElection=False)
            )

        self.failed("VT", town, "towns do not add up")
        self.failed("VT", party, "unexpected or duplicate Vermont candidate")
        self.failed("VT", election, "another election")

    def test_vt_town_names_follow_the_map_and_the_collector_follows_the_index(self):
        self.assertEqual(vt.town("SAINT ALBANS CITY"), "St. Albans City")
        self.assertEqual(vt.town("ESSEX TOWN"), "Essex")
        self.assertEqual(vt.town("BARRE TOWN"), "Barre Town")
        source = self.sources["vt_2026_general"]
        urls = vermont_collector.publication(members("VT")["index.json"], source.url)
        self.assertEqual(set(urls), {"federal.json", "statewide.json"})
        self.assertTrue(
            all(
                u.startswith("https://static.electionresults.vermont.gov/elections/68d61e96")
                for u in urls.values()
            )
        )
        with self.assertRaises(ValueError):
            vermont_collector.publication(members("VT")["index.json"], "https://example.com/x.json")


if __name__ == "__main__":
    unittest.main()
