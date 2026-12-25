"""New Jersey's certified file: the Division of Elections' official lists for the U.S. Senate and
the U.S. House, zipped together. The fixtures are the state's PDFs, unchanged
(``tests/fixtures/new_jersey_official/provenance.json``)."""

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
from election_pipeline.parsers import nj
from election_pipeline.parsers.local import ballot, pdf
from election_pipeline.parsing import parse_source
from election_pipeline.settings import load_config

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/new_jersey_official"


def lists(senate=None, house=None, extra=None):
    """The certified zip of the two lists (``senate``/``house`` replace a PDF's bytes)."""
    files = {
        "us-senate.pdf": senate or (FIXTURE / "us-senate.pdf").read_bytes(),
        "us-house.pdf": house or (FIXTURE / "us-house.pdf").read_bytes(),
        **(extra or {}),
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return out.getvalue()


def list_lines(name):
    raw = (FIXTURE / name).read_bytes()
    pages = pdf.pages(raw, name, max_pages=nj.LIST_PAGES, max_chars=nj.MAX_BYTES)
    return [" ".join(x.split()) for p in pages for x in p.splitlines() if x.strip()]


def reviewed():
    table = ballot.table("nj-contests.json")
    rules = ballot.Rules(table["names"])
    races = {race: ballot.Race(race, e, rules) for race, e in table["races"].items()}
    places = {}
    for county in table["counties"].values():
        for race in county["contests"].values():
            places.setdefault(race, []).append(county["name"])
    return races, places


class NewJerseyCertifiedTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings, sources = load_config(ROOT / "config")
        self.source = sources["nj_2026_general"]

    def certified(self, raw):
        path = self.root / "inbox" / nj.OFFICIAL_LISTS
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
        receipt = import_file(
            self.source,
            self.settings,
            self.root,
            path,
            datetime.now(timezone.utc).isoformat(),
            hashlib.sha256(raw).hexdigest(),
            certified=nj.OFFICIAL_LISTS,
        )
        return parse_source(self.source, self.settings, self.root, sha256=receipt["sha256"])

    def read(self, report, name):
        with (Path(report["output_dir"]) / name).open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_the_fixtures_are_the_state_files(self):
        ledger = json.loads((FIXTURE / "provenance.json").read_text())
        for name, entry in ledger["files"].items():
            raw = (FIXTURE / name).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), entry["sha256"])

    def test_official_lists_are_read_to_the_certified_totals_by_county(self):
        report = self.certified(lists())
        self.assertEqual(report["outcome"], "parsed", report)
        self.assertEqual(report["certified_format"], "nj_official_list_pdf")
        statewide = {
            (r["contest_id"], r["choice"]): int(r["total_votes"])
            for r in self.read(report, "contest_results.csv")
        }
        self.assertEqual(len({contest for contest, _ in statewide}), 13)
        # The official list's totals, where the county sites' last counts were lower.
        self.assertEqual(statewide["NJ-US-SEN-2", "Cory Booker"], 1873538)
        self.assertEqual(statewide["NJ-US-SEN-2", "Justin Murphy"], 1038633)
        self.assertEqual(statewide["NJ-US-SEN-2", "Joanne Kuniansky"], 28485)
        self.assertEqual(statewide["NJ-US-HOU-04", "Christopher H. Smith"], 158283)
        self.assertEqual(statewide["NJ-US-HOU-12", "Andres Jinete"], 1788)
        # The lists count no write-ins.
        self.assertNotIn(("NJ-US-SEN-2", "Write-in"), statewide)
        county = {
            (r["contest_id"], r["county"], r["choice"]): int(r["total_votes"])
            for r in self.read(report, "county_results.csv")
        }
        self.assertEqual(county["NJ-US-SEN-2", "Monmouth", "Cory Booker"], 125339)
        self.assertEqual(county["NJ-US-SEN-2", "Cape May", "Justin Murphy"], 21707)
        self.assertEqual(county["NJ-US-HOU-03", "Burlington", "Ryan Michael Kelly"], 2455)
        self.assertEqual(len({k[1] for k in county if k[0] == "NJ-US-SEN-2"}), 21)
        # Publication copies a status row for each county, as from the polled bundle.
        feeds = self.read(report, "county_feeds.csv")
        self.assertEqual(len(feeds), 21)
        self.assertEqual({r["collection_status"] for r in feeds}, {"current"})
        self.assertEqual(report["county_feed_rows"], 21)
        self.assertTrue(all(r["county_fips"].startswith("34") for r in feeds))

    def test_the_zip_holds_the_two_lists_alone(self):
        with self.assertRaisesRegex(ValueError, "expected us-senate.pdf and us-house.pdf"):
            self.certified(lists(extra={"notes.txt": b"x"}))
        with self.assertRaisesRegex(ValueError, "not the 2026 general election official list"):
            self.certified(lists(senate=(FIXTURE / "us-house.pdf").read_bytes()))

    def test_a_list_must_add_up_and_name_the_ballot(self):
        races, places = reviewed()
        lines = list_lines("us-house.pdf")
        found = nj.list_contests(lines, races, places, "us-house.pdf")
        self.assertEqual(found["NJ-US-HOU-01"]["Damon Galdo"][0], 77181)
        cases = {
            "counties do not add up": ("CAMDEN REPUBLICAN 43,758", "CAMDEN REPUBLICAN 43,759"),
            "district total": ("262,612Total", "262,613Total"),
            "listed twice or stray": ("CAMDEN REPUBLICAN 43,758", "MORRIS REPUBLICAN 43,758"),
        }
        for message, (old, new) in cases.items():
            with self.subTest(message):
                changed = [new if x.startswith(old) and old in x else x for x in lines]
                self.assertNotEqual(changed, lines)
                with self.assertRaisesRegex(ValueError, message):
                    nj.list_contests(changed, races, places, "us-house.pdf")
        senate = list_lines("us-senate.pdf")
        renamed = [x.replace("JUSTIN MURPHY", "JUSTINE MURPHY") for x in senate]
        self.assertNotEqual(renamed, senate)
        with self.assertRaisesRegex(ValueError, "candidates are not the ballot's"):
            nj.list_contests(renamed, races, places, "us-senate.pdf")


if __name__ == "__main__":
    unittest.main()
