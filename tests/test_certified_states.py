"""Certified files of New York, Missouri, Kentucky and Tennessee, each read by its state's
reader. The fixtures are the states' files, unchanged (each folder's provenance.json)."""

import csv
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from election_pipeline.manual import import_file
from election_pipeline.parsers import ky_pages, mo, ny, oh, tn
from election_pipeline.parsers.workbook import Workbook
from election_pipeline.parsing import parse_source
from election_pipeline.publication import check_declared_pending
from election_pipeline.settings import load_config
from election_pipeline.states import state_adapter

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
NEW_YORK = FIXTURES / "new_york_certified/accessible-results.xlsx"
MISSOURI = FIXTURES / "missouri_official/official-results.pdf"
KENTUCKY = FIXTURES / "kentucky_certified/vote-totals.pdf"
TENNESSEE = FIXTURES / "tennessee_certified/precinct-results.xlsx"
OHIO = FIXTURES / "ohio_certified/official-canvass.xlsx"
# The dashboard Tennessee's unofficial publication was read from (its own fixture).
DASHBOARD = FIXTURES / "tennessee/followed_races.pdf"


def tennessee_zip(extra=None):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(tn.PRECINCT_FILE, TENNESSEE.read_bytes())
        archive.writestr(tn.DASHBOARD, DASHBOARD.read_bytes())
        for name, data in (extra or {}).items():
            archive.writestr(name, data)
    return out.getvalue()


class CertifiedStatesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings, self.sources = load_config(ROOT / "config")

    def certified(self, source_id, name, raw):
        path = self.root / "inbox" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
        source = self.sources[source_id]
        receipt = import_file(
            source,
            self.settings,
            self.root,
            path,
            datetime.now(timezone.utc).isoformat(),
            hashlib.sha256(raw).hexdigest(),
            certified=name,
        )
        return parse_source(source, self.settings, self.root, sha256=receipt["sha256"])

    def read(self, report, name):
        with (Path(report["output_dir"]) / name).open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def totals(self, report):
        return {
            (r["contest_id"], r["choice"]): int(r["total_votes"])
            for r in self.read(report, "contest_results.csv")
        }

    def test_the_fixtures_are_the_state_files(self):
        for folder in (NEW_YORK, MISSOURI, KENTUCKY, TENNESSEE, OHIO):
            ledger = json.loads((folder.parent / "provenance.json").read_text())
            entry = ledger["files"][folder.name]
            self.assertEqual(hashlib.sha256(folder.read_bytes()).hexdigest(), entry["sha256"])

    def test_new_york_workbook_adds_party_lines_by_county(self):
        report = self.certified("ny_2026_general", ny.ACCESSIBLE, NEW_YORK.read_bytes())
        self.assertEqual(report["outcome"], "parsed", report)
        totals = self.totals(report)
        self.assertEqual(len({race for race, _ in totals}), 27)
        # Hochul's DEM and WOR lines; Lalota's REP and CON lines; scattering is write-ins.
        self.assertEqual(totals["NY-ST-GOV", "Kathy C. Hochul / Adrienne E. Adams"], 3795641)
        self.assertEqual(totals["NY-US-HOU-01", "Nicholas J. Lalota"], 155973)
        self.assertEqual(totals["NY-ST-GOV", "Write-in"], 13257)
        counties = self.read(report, "county_results.csv")
        self.assertEqual(len({r["county"] for r in counties if r["contest_id"] == "NY-ST-GOV"}), 62)
        self.assertIn("St.Lawrence", {r["county"] for r in counties})
        suffolk = next(
            r for r in counties
            if (r["contest_id"], r["county"], r["choice"])
            == ("NY-US-HOU-03", "Suffolk", "Thomas R. Suozzi")
        )  # fmt: skip
        self.assertEqual(int(suffolk["total_votes"]), 11240)

    def test_a_new_york_sheet_must_add_up(self):
        from election_pipeline import counties

        book = Workbook(NEW_YORK.read_bytes(), self.settings, max_entries=1000)
        rows = book.rows("CD 3", max_rows=200, sums=True)
        book.close()
        table = counties.table("NY")
        ny.district_sheet(rows, "NY-US-HOU-03", table)
        changed = [list(r) for r in rows]
        changed[2][1] += 1  # Suozzi in Nassau, without changing the totals
        with self.assertRaisesRegex(ValueError, "does not add up by county"):
            ny.district_sheet(changed, "NY-US-HOU-03", table)
        with self.assertRaisesRegex(ValueError, "Workbook exceeds"):
            Workbook(NEW_YORK.read_bytes(), self.settings)

    def test_ohio_official_canvass_by_county(self):
        report = self.certified("oh_2026_general", oh.CANVASS, OHIO.read_bytes())
        self.assertEqual(report["outcome"], "parsed", report)
        totals = self.totals(report)
        self.assertEqual(len({race for race, _ in totals}), 17)
        # The XML's ballot names: the Governor's ticket by its leader, no middle initials.
        self.assertEqual(totals["OH-ST-GOV", "Amy Acton"], 2460474)
        self.assertEqual(totals["OH-US-SEN-3", "Sherrod Brown"], 2354302)
        self.assertEqual(totals["OH-US-SEN-3", "William Redpath"], 130892)
        self.assertEqual(totals["OH-US-HOU-09", "Marcy Kaptur"], 163253)
        counties = self.read(report, "county_results.csv")
        self.assertEqual(len({r["county"] for r in counties if r["contest_id"] == "OH-ST-GOV"}), 88)
        self.assertEqual(
            {r["county"] for r in counties if r["contest_id"] == "OH-US-HOU-03"}, {"FRANKLIN"}
        )

    def test_an_ohio_canvass_sheet_must_add_up(self):
        from election_pipeline import counties

        book = Workbook(OHIO.read_bytes(), self.settings)
        rows = book.rows("U.S. Congress", max_rows=200, shares=True)
        book.close()
        table = counties.table("OH")
        found = oh.canvass_sheet(rows, "U.S. Congress", table)
        self.assertEqual(found["OH-US-HOU-03"]["Joyce Beatty"][:2], ("D", 240996))
        changed = [list(r) for r in rows]
        changed[4][6] += 1  # Brown in Adams, without changing his Total
        with self.assertRaisesRegex(ValueError, "do not add up to Sherrod Brown's Total"):
            oh.canvass_sheet(changed, "U.S. Congress", table)
        changed = [list(r) for r in rows]
        changed[1][6] = "Sherrod Brown (WI)"  # a write-in heading without its asterisk
        with self.assertRaisesRegex(ValueError, "unexpected Ohio canvass heading"):
            oh.canvass_sheet(changed, "U.S. Congress", table)
        with self.assertRaisesRegex(ValueError, "Expected an integer"):
            Workbook(OHIO.read_bytes(), self.settings).rows("U.S. Congress", max_rows=200)

    def test_missouri_official_results_by_district(self):
        report = self.certified("mo_2026_general", mo.COUNTY_RESULTS, MISSOURI.read_bytes())
        self.assertEqual(report["outcome"], "parsed", report)
        totals = self.totals(report)
        self.assertEqual(len({race for race, _ in totals}), 8)
        self.assertEqual(totals["MO-US-HOU-01", "Wesley Bell"], 189957)
        # "Jason Smith" in the official results is the ballot's Jason T. Smith.
        self.assertEqual(totals["MO-US-HOU-08", "Jason T. Smith"], 151798)
        # Named write-in candidates are one Write-in line; a district with none has none.
        self.assertEqual(totals["MO-US-HOU-03", "Write-in"], 14)
        self.assertNotIn(("MO-US-HOU-01", "Write-in"), totals)

    def test_missouri_counties_must_add_up(self):
        lines = mo.official_lines(MISSOURI.read_bytes(), self.settings)
        wanted = state_adapter("MO").races
        self.assertEqual(len(mo.district_results(lines, wanted)), 8)
        changed = ["Boone 13082 25362 955 2 39402" if x == "Boone 13082 25362 955 2 39401" else x
                   for x in lines]  # fmt: skip
        self.assertNotEqual(changed, lines)
        with self.assertRaisesRegex(ValueError, "Boone does not add up"):
            mo.district_results(changed, wanted)
        self.assertIsNone(
            mo.split_names("Bob Onder Bethany E Mann Total", ["Republican", "Democratic"],
                           ["Bob Onder", "Bethany E Mann", "Jim Higgins"])
        )  # fmt: skip

    def test_kentucky_vote_totals_by_county(self):
        report = self.certified("ky_2026_general", ky_pages.VOTE_TOTALS, KENTUCKY.read_bytes())
        self.assertEqual(report["outcome"], "parsed", report)
        totals = self.totals(report)
        self.assertEqual(totals["KY-US-SEN-2", "Andy Barr"], 784870)
        self.assertEqual(totals["KY-US-HOU-03", "Morgan McGarvey"], 174781)
        self.assertEqual(totals["KY-US-HOU-04", "Write-in"], 257)
        counties = self.read(report, "county_results.csv")
        self.assertEqual(len({r["county"] for r in counties if r["contest_id"] == "KY-US-SEN-2"}),
                         120)  # fmt: skip

    def test_kentucky_counties_must_add_up(self):
        lines = ky_pages.totals_lines(KENTUCKY.read_bytes(), self.settings)
        self.assertEqual(len(ky_pages.vote_tables(lines)), 7)
        changed = ["Adair 4,724 1,107 113 1" if x == "Adair 4,724 1,107 113 0" else x
                   for x in lines]  # fmt: skip
        self.assertNotEqual(changed, lines)
        with self.assertRaisesRegex(ValueError, "do not add up to Total Votes"):
            ky_pages.vote_tables(changed)

    def test_tennessee_certifies_senate_and_house_and_holds_the_governor(self):
        report = self.certified("tn_2026_general", tn.PRECINCTS, tennessee_zip())
        self.assertEqual(report["outcome"], "parsed", report)
        totals = self.totals(report)
        self.assertEqual(totals["TN-US-SEN-2", "Bill Hagerty"], 1138901)
        self.assertEqual(totals["TN-US-HOU-04", "Victoria Broderick"], 95722)
        self.assertEqual(totals["TN-US-HOU-04", "Write-in"], 14)
        # The Governor is the unofficial dashboard's, and the parse names it pending.
        self.assertEqual(totals["TN-ST-GOV", "Marsha Blackburn"], 957136)
        self.assertEqual(report["pending_contests"], ["TN-ST-GOV"])
        with self.assertRaisesRegex(ValueError, "holds precinct-results.xlsx and results.pdf"):
            self.certified("tn_2026_general", tn.PRECINCTS, tennessee_zip({"x.txt": b"x"}))

    def test_an_attestation_must_hold_back_the_races_a_file_leaves_uncertified(self):
        report = {"pending_contests": ["TN-ST-GOV"]}
        with self.assertRaisesRegex(ValueError, "name them pending: TN-ST-GOV"):
            check_declared_pending(report, {"mode": "certified_file"})
        check_declared_pending(report, {"pending_contests": ["TN-ST-GOV"]})
        check_declared_pending({}, {"mode": "certified_file"})
        check_declared_pending(report, None)  # no operator: the feed's own record applies


if __name__ == "__main__":
    unittest.main()
