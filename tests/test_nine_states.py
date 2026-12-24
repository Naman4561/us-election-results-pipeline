"""Virginia, Idaho, Washington, Colorado, Iowa, Oregon, California, Maryland and Hawaii.

Each fixture is a bundle captured by the production collector from the state's official
results site; ``tests/fixtures/nine_states/provenance.json`` records every component URL
and hash. Adversarial cases edit temporary copies.
"""

import csv
import dataclasses
import gzip
import hashlib
import importlib
import io
import json
import os
import re
import tempfile
import time
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from election_pipeline import bundles
from election_pipeline.collect import FetchFailure, FetchResponse
from election_pipeline.collectors import clarity as clarity_collector
from election_pipeline.collectors import enhanced_voting, enr_export
from election_pipeline.manual import import_file
from election_pipeline.parsers import ca as CALIFORNIA
from election_pipeline.parsers import clarity, ia, md
from election_pipeline.parsers import oregon as OREGON
from election_pipeline.parsing import parse_source
from election_pipeline.settings import load_config
from election_pipeline.states import STATES, state_adapter
from election_pipeline.storage import ArchiveStore

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/nine_states"
LEDGER = json.loads((FIXTURES / "provenance.json").read_text())
CA_SOV = ROOT / "tests/fixtures/california_sov/csv-voter-nominated.xlsx"
CODES = ("VA", "ID", "WA", "CO", "IA", "OR", "CA", "MD", "HI")
HOSTS = {
    "VA": "enr.elections.virginia.gov",
    "ID": "results.voteidaho.gov",
    "WA": "results.votewa.gov",
    "CO": "results.enr.clarityelections.com",
    "IA": "results.enr.clarityelections.com",
    "OR": "results.oregonvotes.gov",
    "CA": "api.sos.ca.gov",
    "MD": "elections.maryland.gov",
    "HI": "elections.hawaii.gov",
}


def members(code):
    with zipfile.ZipFile(FIXTURES / f"{code.lower()}.zip") as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def edit_json(data, name, change):
    value = json.loads(data[name])
    change(value)
    data[name] = json.dumps(value).encode()


class NineStateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings, self.sources = load_config(ROOT / "config")

    def parse(self, code, mutate=None):
        self.source = self.sources[code.lower() + "_2026_general"]
        data = members(code)
        if mutate:
            mutate(data)
        raw = self.root / "input.zip"
        with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, value in data.items():
                archive.writestr(name, value)
        sha = hashlib.sha256(raw.read_bytes()).hexdigest()
        self.store = ArchiveStore(self.root, self.source)
        target = self.store.archive_path(sha)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw.read_bytes())
        return parse_source(self.source, self.settings, self.root, sha256=sha)

    def read(self, report, name):
        with (Path(report["output_dir"]) / name).open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        methods = state_adapter(self.source.state).methods
        for row in rows:
            for field in methods:
                row[field] = int(row[field]) if row[field] else None
        return rows

    def failed(self, code, mutate, message=None):
        report = self.parse(code, mutate)
        self.assertEqual(report["outcome"], "validation_failed", report)
        if message:
            self.assertIn(message, json.dumps(report))
        return report

    # Shared contract -------------------------------------------------------------------

    def test_fixture_hosts_and_configuration_match(self):
        self.assertEqual(set(LEDGER), set(CODES))
        for code in CODES:
            # Each file's SHA-256 is checked in tests/test_fixtures.py.
            entry = LEDGER[code]
            data = members(code)
            source = self.sources[code.lower() + "_2026_general"]
            self.assertEqual(set(data), set(source.expected_members), code)
            for component in entry["components"]:
                self.assertEqual(component["url"].split("/")[2], HOSTS[code], code)
        # No race is invented for offices these states do not elect in 2026.
        for code, race in (
            ("WA", "WA-US-SEN-1"),
            ("WA", "WA-ST-GOV"),
            ("VA", "VA-ST-GOV"),
            ("CA", "CA-US-SEN-1"),
        ):
            self.assertNotIn(race, state_adapter(code).races)
        for code in ("MD", "HI"):
            self.assertFalse(state_adapter(code).senate)
            self.assertIsNone(state_adapter(code).senate_id)

    def test_vote_method_contract_matches_each_state(self):
        report = self.parse("VA")
        rows = self.read(report, "results.csv")
        for row in rows:
            self.assertEqual(
                sum(row[m] for m in state_adapter("VA").methods[1:]), row["total_votes"]
            )
        senate = [
            r for r in self.read(report, "contest_results.csv") if r["contest_id"] == "VA-US-SEN-2"
        ]
        self.assertGreater(sum(r["early_voting"] for r in senate), 0)
        self.assertEqual(report["vote_methods"], list(state_adapter("VA").methods[1:]))

    # Enhanced Voting (Virginia, Idaho, Washington) -----------------------------------------

    def test_ev_altered_county_count_or_method_split_rejected(self):
        self.ev_county_checks()

    def test_ev_statewide_only_state_ignores_locality_sums(self):
        # A state that keeps no county results (Virginia did, Nov 12): its fixture, so set.
        statewide = dataclasses.replace(STATES["VA"], county_results=False)
        with patch.dict(STATES, {"VA": statewide}):
            self.ev_statewide_only_checks()

    def ev_statewide_only_checks(self):
        def county(data):
            def change(item):
                option = item["breakdownResults"][0]["ballotOptions"][0]
                option["voteCount"] += 1
                item["breakdownResults"][0]["voteTotal"] += 1
                option["groupResults"][0]["voteCount"] += 1

            edit_json(data, "item-va-sen.json", change)

        report = self.parse("VA", county)
        self.assertEqual(report["outcome"], "parsed", report)
        self.assertEqual(report["locality_reconciliation"], "not_checked")
        self.assertEqual(report["county_reconciliation"], "not_available")
        rows = self.read(report, "results.csv")
        self.assertTrue(rows)
        self.assertFalse([r for r in rows if r["unit_type"] != "state"])

        def total(data):
            edit_json(
                data,
                "item-va-sen.json",
                lambda item: item["breakdownResults"][0].update(
                    voteTotal=item["breakdownResults"][0]["voteTotal"] + 1
                ),
            )

        # Each locality is still checked on its own.
        self.failed("VA", total, "candidate counts disagree with county total")

    def ev_county_checks(self):
        def county(data):
            def change(item):
                option = item["breakdownResults"][0]["ballotOptions"][0]
                option["voteCount"] += 1
                item["breakdownResults"][0]["voteTotal"] += 1
                option["groupResults"][0]["voteCount"] += 1

            edit_json(data, "item-va-sen.json", change)

        self.failed("VA", county, "County and official contest candidate totals disagree")

        def split(data):
            def change(item):
                groups = item["breakdownResults"][0]["ballotOptions"][0]["groupResults"]
                source = next(g for g in groups if g["voteCount"] > 0)
                target = next(g for g in groups if g is not source)
                source["voteCount"] -= 1
                target["voteCount"] += 1

            edit_json(data, "item-va-sen.json", change)

        # Moving one vote between methods keeps every total equal, but county methods then
        # no longer add up to the statewide methods.
        self.failed("VA", split, "County and official contest candidate totals disagree")

        def unknown_method(data):
            def change(item):
                group = item["breakdownResults"][0]["ballotOptions"][0]["groupResults"][0]
                for name in group["groupName"]:
                    name["text"] = "Curbside"

            edit_json(data, "item-va-sen.json", change)

        self.failed("VA", unknown_method, "vote methods differ")

    def test_ev_wrong_election_contest_or_unexpected_methods_rejected(self):
        self.failed(
            "VA",
            lambda d: edit_json(
                d, "data.json", lambda v: v["election"].update(electionDate="2025-11-04")
            ),
        )
        self.failed(
            "ID",
            lambda d: edit_json(d, "data.json", lambda v: v["election"].update(isProduction=False)),
        )

        def other_contest(data):
            data["item-wa-01.json"] = data["item-wa-02.json"]

        self.failed("WA", other_contest, "another contest")

        def methods_on_totals_state(data):
            def change(item):
                option = item["breakdownResults"][0]["ballotOptions"][0]
                option["groupResults"] = [
                    {"groupName": [{"languageId": "en", "text": "Election Day"}], "voteCount": 1}
                ]

            edit_json(data, "item-id-sen.json", change)

        self.failed("ID", methods_on_totals_state, "unexpected vote-method detail")

        def dropped_county(data):
            def change(item):
                item["breakdownResults"].pop()
                item["breakdownResultCount"] -= 1

            edit_json(data, "item-id-gov.json", change)

        self.failed("ID", dropped_county)

    def ev_server(self, code, calls, changes=None):
        source = self.sources[code.lower() + "_2026_general"]
        data = members(code)
        items = {}
        for member in source.supplemental_members:
            items[json.loads(data[member])["id"]] = member
        served = {"data": 0}

        def fetch(src, settings, path, headers, *, url=None, form=None, cookies=None):
            self.assertIsNone(form)
            calls.append(url)
            if url == source.url:
                served["data"] += 1
                body = data["data.json"]
                if changes and served["data"] > 1:
                    body = body.replace(b'"asOf"', b'"asOf" ', 1)
            else:
                identity = url.rsplit("/", 1)[1]
                self.assertEqual(url, enhanced_voting.item_url(source.url, identity))
                body = data[items[identity]]
            path.write_bytes(body)
            return FetchResponse(
                200,
                {"content-type": "application/json; charset=utf-8"},
                url,
                len(body),
                hashlib.sha256(body).hexdigest(),
            )

        return source, fetch, data

    def test_ev_collector_fetches_only_selected_items_and_rejects_mid_update(self):
        for code in ("VA", "ID", "WA"):
            with self.subTest(code=code):
                calls = []
                source, fetch, data = self.ev_server(code, calls)
                destination = self.root / f"{code}.zip"
                with patch("election_pipeline.collectors.common.fetch_file", side_effect=fetch):
                    bundles.fetch_bundle(source, self.settings, destination)
                    with zipfile.ZipFile(destination) as archive:
                        self.assertEqual({n: archive.read(n) for n in archive.namelist()}, data)
                    self.assertEqual(len(calls), len(source.supplemental_members) + 2)
                    calls.clear()
                    bundles.fetch_bundle(
                        source, self.settings, self.root / "again.zip", previous=destination
                    )
                    self.assertEqual(calls, [source.url])  # unchanged: previous bundle reused
        calls = []
        source, fetch, _ = self.ev_server("ID", calls, changes=True)
        with patch("election_pipeline.collectors.common.fetch_file", side_effect=fetch):
            with self.assertRaisesRegex(FetchFailure, "changed during collection"):
                bundles.fetch_bundle(source, self.settings, self.root / "x.zip")
        for bad in ("../data", "01000000-70f4-ca87-27ba-08df23e9954c?x=1", "abc"):
            with self.assertRaises(ValueError):
                enhanced_voting.item_url(source.url, bad)
        with self.assertRaises(ValueError):
            enhanced_voting.item_url(
                "https://evil.example/x/data", "0" * 8 + "-0000-0000-0000-" + "0" * 12
            )

    # Clarity (Colorado, Iowa) --------------------------------------------------------------

    def test_co_county_edit_and_summary_mismatch_rejected(self):
        def county(data):
            raw = clarity.detail_member(data["detail.zip"], self.settings, "xml")
            raw = re.sub(
                rb'(<County name="Adams" votes=")(\d+)',
                lambda m: m[1] + str(int(m[2]) + 1).encode(),
                raw,
                count=1,
            )
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("detail.xml", raw)
            data["detail.zip"] = buffer.getvalue()

        self.failed("CO", county)
        self.failed(
            "CO",
            lambda d: d.update(
                {"summary.json": d["summary.json"].replace(b"[ 920511,", b"[ 920512,")}
            ),
        )
        report = self.parse("CO")
        names = {r["choice"] for r in self.read(report, "results.csv")}
        self.assertIn('Mark "Marky Jr" Elworth', names)  # detail spelling, quote styles folded

    def test_clarity_json_may_arrive_gzipped_and_settings_must_match_the_state(self):
        raw = members("IA")["settings.json"]
        self.assertEqual(
            clarity.settings_check(
                gzip.compress(clarity.document(raw, self.settings)),
                self.sources["ia_2026_general"],
                self.settings,
            ),
            clarity.settings_check(raw, self.sources["ia_2026_general"], self.settings),
        )
        with self.assertRaises(ValueError):
            clarity.settings_check(raw, self.sources["co_2026_general"], self.settings)
        # Clarity began writing "no parent" as the text "null"; a county's page is refused.
        record = json.loads(clarity.document(raw, self.settings))
        for parent, valid in (("null", True), ("IA", False), ("", False)):
            with self.subTest(parent=parent):
                changed = json.dumps({**record, "parententityname": parent}).encode()
                if valid:
                    clarity.settings_check(changed, self.sources["ia_2026_general"], self.settings)
                else:
                    with self.assertRaises(ValueError):
                        clarity.settings_check(
                            changed, self.sources["ia_2026_general"], self.settings
                        )

    def test_official_flags_are_read_from_each_feed_and_never_guessed(self):
        def flag(value):
            def mutate(data):
                record = json.loads(clarity.document(data["settings.json"], self.settings))
                record["settings"]["electiondetails"]["chkisfinalupload"] = value
                data["settings.json"] = json.dumps(record).encode()

            return mutate

        for code in ("CO", "IA"):
            with self.subTest(code=code):
                self.assertIs(self.parse(code)["official_results"], False)
                self.assertIs(self.parse(code, flag(True))["official_results"], True)
                self.failed(code, flag("yes"), "final-upload flag")
        for code in ("WA", "ID"):
            with self.subTest(code=code):
                self.assertIs(self.parse(code)["official_results"], False)

    def test_ia_blank_cells_only_where_total_is_zero(self):
        self.assertEqual(ia.group("", "", "0"), (0, 0, 0))
        self.assertEqual(ia.group("3", "0", "3"), (3, 0, 3))
        for bad in (("", "", "5"), ("", "2", "2"), ("1", "1", "")):
            with self.assertRaises(ValueError):
                ia.group(*bad)
        with self.assertRaises(ValueError):
            ia.columns("Adair" + " " * 26 + "5167", 3)  # value not aligned to its column

        def totals_row(data):
            raw = clarity.detail_member(data["detail.zip"], self.settings, "txt")
            raw = raw.replace(
                b"Totals:                       2178374",
                b"Totals:                       2178375",
                1,
            )
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("detail.txt", raw)
            data["detail.zip"] = buffer.getvalue()

        report = self.parse("IA", totals_row)
        self.assertEqual(report["outcome"], "parsed", report)  # registered voters are not stored

        def candidate_total(data):
            raw = clarity.detail_member(data["detail.zip"], self.settings, "txt")
            line = re.search(rb"\nAdair {20,}5167 {20,}1275 {20,}645 {20,}1920", raw)[0]
            raw = raw.replace(line, line.replace(b"1920", b"1921"), 1)
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("detail.txt", raw)
            data["detail.zip"] = buffer.getvalue()

        self.failed("IA", candidate_total)
        report = self.parse("IA")
        self.assertEqual(report["vote_methods"], ["election_day", "absentee_combined"])
        county = [
            r for r in self.read(report, "county_results.csv") if r["contest_id"] == "IA-US-SEN-2"
        ]
        self.assertEqual(
            sum(r["election_day"] + r["absentee_combined"] for r in county),
            sum(r["total_votes"] for r in county),
        )

    def test_clarity_collector_reads_only_the_current_version(self):
        source = self.sources["co_2026_general"]
        data = members("CO")
        version = data["current_ver.txt"].decode().strip()
        calls = []

        def fetch(src, settings, path, headers, *, url=None, form=None, cookies=None):
            calls.append(url)
            if url == source.url:
                body, kind = data["current_ver.txt"], "text/plain; charset=utf-8"
            else:
                self.assertIn(f"/127407/{version}/", url)
                name = {
                    v: k
                    for k, v in importlib.import_module(
                        "election_pipeline.parsers.co"
                    ).VERSION_FILES.items()
                }[url.split(f"/{version}/", 1)[1]]
                body = data[name]
                kind = "application/zip" if name.endswith(".zip") else "application/json"
            path.write_bytes(body)
            return FetchResponse(
                200, {"content-type": kind}, url, len(body), hashlib.sha256(body).hexdigest()
            )

        destination = self.root / "co.zip"
        with patch("election_pipeline.collectors.common.fetch_file", side_effect=fetch):
            bundles.fetch_bundle(source, self.settings, destination)
            with zipfile.ZipFile(destination) as archive:
                self.assertEqual({n: archive.read(n) for n in archive.namelist()}, data)
            calls.clear()
            bundles.fetch_bundle(source, self.settings, self.root / "b.zip", previous=destination)
            self.assertEqual(calls, [source.url])
            old = time.time() - enr_export.REFRESH_SECONDS - 5
            os.utime(destination, (old, old))
            calls.clear()
            bundles.fetch_bundle(source, self.settings, self.root / "c.zip", previous=destination)
            self.assertEqual(len(calls), 4)
        for bad in (b"12a", b"", b"1/2"):
            with self.assertRaises(ValueError):
                clarity_collector.version_base(source.url, bad)
        with self.assertRaises(ValueError):
            clarity_collector.version_base("https://evil.example/CO/1/current_ver.txt", b"5")

    def test_gated_collector_skips_other_files_while_the_primary_is_unchanged(self):
        source = self.sources["ca_2026_general"]
        data = members("CA")
        urls = {url: name for name, url in (*source.files, (source.primary_filename, source.url))}
        calls = []

        def fetch(src, settings, path, headers, *, url=None, form=None, cookies=None):
            calls.append(url)
            body = data[urls[url]]
            path.write_bytes(body)
            return FetchResponse(
                200,
                {"content-type": "application/json"},
                url,
                len(body),
                hashlib.sha256(body).hexdigest(),
            )

        destination = self.root / "ca.zip"
        with patch("election_pipeline.collectors.common.fetch_file", side_effect=fetch):
            bundles.fetch_bundle(source, self.settings, destination)
            self.assertEqual(len(calls), 53)
            with zipfile.ZipFile(destination) as archive:
                self.assertEqual({n: archive.read(n) for n in archive.namelist()}, data)
            calls.clear()
            bundles.fetch_bundle(source, self.settings, self.root / "b.zip", previous=destination)
            self.assertEqual(calls, [source.url])
            data["governor.json"] = data["governor.json"].replace(b"p.m.", b"a.m.", 1)
            calls.clear()
            bundles.fetch_bundle(source, self.settings, self.root / "c.zip", previous=destination)
            self.assertEqual(len(calls), 53)

    # Oregon --------------------------------------------------------------------------------

    def test_or_county_file_must_match_the_statewide_export(self):
        def stranger(data):
            data["county-baker.csv"] = data["county-baker.csv"].replace(
                b'"Jeff Merkley"', b'"Jeff Merkely"', 1
            )

        self.failed("OR", stranger, "candidate differs from statewide file")

        def county_votes(data):
            data["county-lane.csv"] = re.sub(
                rb'("Jeff Merkley",[^\n]*?,1,)(\d+)',
                lambda m: m[1] + str(int(m[2]) + 1).encode(),
                data["county-lane.csv"],
                count=1,
            )

        self.failed("OR", county_votes, "County and official contest candidate totals disagree")
        self.failed(
            "OR",
            lambda d: d.update(
                {"export.html": d["export.html"].replace(b"November 3, 2026", b"May 19, 2026")}
            ),
        )
        report = self.parse("OR")
        parties = {r["choice"]: r["choice_party"] for r in self.read(report, "contest_results.csv")}
        self.assertEqual(parties["Christine Drazan"], "REP")  # "Republican, Libertarian"
        self.assertEqual(parties["Chris Henry"], "PROGRESSIVE")

    def test_or_certified_abstract_is_read_to_the_certified_totals(self):
        """The Secretary of State's abstract of votes (a PDF), imported as the certified file."""
        recorded = (
            ROOT / "tests/fixtures/oregon/2026-November-General-Election-Official-Results.pdf"
        )
        raw = recorded.read_bytes()
        source = self.source = self.sources["or_2026_general"]
        path = self.root / "inbox" / OREGON.ABSTRACT
        path.parent.mkdir()
        path.write_bytes(raw)
        receipt = import_file(
            source,
            self.settings,
            self.root,
            path,
            datetime.now(timezone.utc).isoformat(),
            hashlib.sha256(raw).hexdigest(),
            certified=OREGON.ABSTRACT,
        )
        report = parse_source(source, self.settings, self.root, sha256=receipt["sha256"])
        self.assertEqual(report["outcome"], "parsed", report)
        self.assertEqual(report["certified_format"], "or_abstract_pdf")
        votes = {}
        for found in self.read(report, "contest_results.csv"):
            votes[found["contest_id"], found["choice"]] = int(found["total_votes"])
        # Where the abstract differs from the last election-night count by a vote, and the rest.
        self.assertEqual(votes["OR-US-SEN-2", "David Brock Smith"], 762718)
        self.assertEqual(votes["OR-ST-GOV", "Christine Drazan"], 869594)
        self.assertEqual(votes["OR-US-HOU-04", "Monique DeSpain"], 147069)
        self.assertEqual(votes["OR-US-SEN-2", "Jeff Merkley"], 1151954)
        self.assertEqual(votes["OR-ST-GOV", "Tina Kotek"], 1062797)
        counties = self.read(report, "county_results.csv")
        self.assertEqual(len({r["county"] for r in counties if r["contest_id"] == "OR-ST-GOV"}), 36)

    def test_or_exports_choose_the_pages_own_csv_option(self):
        page = members("OR")["export.html"].decode("utf-8", errors="replace")
        (self.root / "export.html").write_text(page, encoding="utf-8")
        plan = OREGON.exports(
            {"export.html": self.root / "export.html"}, self.sources["or_2026_general"]
        )
        self.assertEqual(len(plan), 38)
        self.assertTrue(all(entry[3] == OREGON.CSV_OPTION for entry in plan))
        url = "https://results.oregonvotes.gov/ResultsExport.aspx"
        _, form = enr_export.postback(page, url, plan[0][2], OREGON.CSV_OPTION)
        self.assertIn(b"ctl00%24MainContent%24rblTypes=1", form)
        for choice in ({"ctl00$MainContent$rblTypes": "9"}, {"ctl00$MainContent$other": "1"}):
            with self.assertRaises(ValueError):
                enr_export.postback(page, url, plan[0][2], choice)

    # California, Maryland, Hawaii --------------------------------------------------------

    def test_ca_documents_must_be_the_named_contest_with_exact_counts(self):
        self.failed(
            "CA",
            lambda d: d.update({"us-rep-07.json": d["us-rep-08.json"]}),
            "belongs to another contest",
        )

        def sloppy(data):
            value = json.loads(data["governor.json"])
            value["candidates"][0]["Votes"] = "5,68,1264"
            data["governor.json"] = json.dumps(value).encode()

        self.failed("CA", sloppy, "Invalid formatted vote count")

    def certified_ca(self, raw):
        source = self.source = self.sources["ca_2026_general"]
        path = self.root / "inbox" / CALIFORNIA.SOV
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
        receipt = import_file(
            source,
            self.settings,
            self.root,
            path,
            datetime.now(timezone.utc).isoformat(),
            hashlib.sha256(raw).hexdigest(),
            certified=CALIFORNIA.SOV,
        )
        return parse_source(source, self.settings, self.root, sha256=receipt["sha256"])

    def test_ca_certified_sov_export_is_read_to_the_certified_totals(self):
        """The Statement of Vote's candidates export (an XLSX), imported as the certified file."""
        report = self.certified_ca(CA_SOV.read_bytes())
        self.assertEqual(report["outcome"], "parsed", report)
        self.assertEqual(report["certified_format"], "ca_sov_export_xlsx")
        votes, parties = {}, {}
        for found in self.read(report, "contest_results.csv"):
            votes[found["contest_id"], found["choice"]] = int(found["total_votes"])
            parties[found["choice"]] = found["choice_party"]
        self.assertEqual(len({contest for contest, _ in votes}), 53)
        # The Statement of Vote's totals, where they differ from the last API count by two votes,
        # and where Los Angeles's counts are stored in exponent form (2.280413e6).
        self.assertEqual(votes["CA-ST-GOV", "Xavier Becerra"], 8746867)
        self.assertEqual(votes["CA-ST-GOV", "Steve Hilton"], 4574419)
        self.assertEqual(votes["CA-US-HOU-04", "Eric Jones"], 136450)
        self.assertEqual(votes["CA-US-HOU-34", "Angela Gonzales-Torres"], 108818)
        self.assertEqual(votes["CA-US-HOU-16", "Peter Sundin Soulé"], 62052)
        self.assertEqual(parties["Kevin Kiley"], "NPP")
        self.assertEqual(self.read(report, "county_results.csv"), [])

    def test_ca_certified_sov_export_names_only_reviewed_candidates(self):
        raw = CA_SOV.read_bytes()
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(raw)) as source, zipfile.ZipFile(out, "w") as copy:
            for info in source.infolist():
                data = source.read(info)
                if info.filename == "xl/sharedStrings.xml":
                    data = data.replace(b"Steve Hilton", b"Steve Hiltin")
                copy.writestr(info, data)
        with self.assertRaisesRegex(ValueError, "candidate roster differs"):
            self.certified_ca(out.getvalue())

    def test_md_totals_and_jurisdiction_names(self):
        self.assertEqual(md.county("Saint Mary's"), "St. Mary's County")
        self.assertEqual(md.county("Baltimore City"), "Baltimore City")
        self.assertEqual(md.county("Allegany"), "Allegany County")

        def county(data):
            data["house-01.html"] = data["house-01.html"].replace(b">9,598<", b">9,599<", 1)

        self.failed("MD", county, "county rows do not add up to the Totals row")
        self.failed(
            "MD",
            lambda d: d.update({"house-02.html": d["house-03.html"]}),
            "belongs to another district",
        )
        with self.assertRaisesRegex(ValueError, "unexpected Maryland Totals cell 'NR'"):
            md.total_cell("NR", "MD-US-HOU-01")

        def straddled(data):  # one page from a later refresh than the others
            data["house-01.html"] = re.sub(
                rb"Last refreshed: [^<]+",
                b"Last refreshed: 11/05/2026 11:56:33 PM",
                data["house-01.html"],
            )

        report = self.parse("MD", straddled)
        self.assertEqual(report["outcome"], "parsed", report)
        self.assertEqual(report["source_update_times"]["MD-US-HOU-01"], "11/05/2026 11:56:33 PM")
        self.assertIn("; ", report["source_update_text"])

    def test_or_and_md_record_official_only_from_their_own_label(self):
        def oregon(data):
            data["export.html"] = data["export.html"].replace(
                b"<h3>Unofficial</h3>", b"<h3>Official</h3>"
            )

        def maryland(data):
            for name in [n for n in data if n.endswith(".html")]:
                data[name] = data[name].replace(b"Unofficial 2026", b"Official 2026")

        for code, certify in (("OR", oregon), ("MD", maryland)):
            with self.subTest(code=code):
                self.assertIs(self.parse(code)["official_results"], False)
                self.assertIs(self.parse(code, certify)["official_results"], True)
        # The write-in disclaimer's "Unofficial" is not Oregon's status label.
        self.failed(
            "OR",
            lambda d: d.update(
                {"export.html": d["export.html"].replace(b"<h3>Unofficial</h3>", b"<h3></h3>")}
            ),
            "either unofficial or official",
        )
        self.failed(
            "MD",
            lambda d: d.update(
                {"house-01.html": d["house-01.html"].replace(b"Unofficial 2026", b"Official 2026")}
            ),
            "disagree on whether results are official",
        )

    def test_unexpected_parser_errors_are_reported_as_validation_failures(self):
        def truncated(data):
            raw = clarity.detail_member(data["detail.zip"], self.settings, "txt")
            cut = raw.index(b"United States Senator")
            raw = raw[: raw.index(b"\n", cut) + 1]  # the heading is the last line
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("detail.txt", raw)
            data["detail.zip"] = buffer.getvalue()

        self.failed("IA", truncated, "heading has no table")
        with patch("election_pipeline.parsers.hi.candidate", side_effect=IndexError("list index")):
            self.failed("HI", None, "Unexpected IndexError while parsing")

    def test_hi_methods_and_tickets(self):
        report = self.parse("HI")
        rows = self.read(report, "contest_results.csv")
        governor = {r["choice"] for r in rows if r["contest_id"] == "HI-ST-GOV"}
        self.assertIn("GREEN, Josh / KAWAKAMI, Derek S.K.", governor)
        for row in rows:
            self.assertEqual(row["mail"] + row["in_person"], row["total_votes"])

        def split(data):
            data["summary.txt"] = data["summary.txt"].replace(
                b"\t123016\t3006\t", b"\t123017\t3006\t", 1
            )

        self.failed("HI", split, "Vote methods do not add up")


if __name__ == "__main__":
    unittest.main()
