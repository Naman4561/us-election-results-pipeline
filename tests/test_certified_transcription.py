"""The certified-results.csv transcription: Alabama's certified canvass, read as a state's file."""

import csv
import hashlib
import tempfile
import unittest
from pathlib import Path

from election_pipeline.manual import import_file
from election_pipeline.parsing import parse_source
from election_pipeline.settings import load_config

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/alabama_certified/certified-results.csv"
DOWNLOADED = "2026-12-21T15:00:00+00:00"
NAME = "certified-results.csv"


class CertifiedTranscriptionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings, sources = load_config(ROOT / "config")
        self.source = sources["al_2026_general"]

    def imported(self, raw):
        path = self.root / "inbox" / NAME
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
        receipt = import_file(
            self.source,
            self.settings,
            self.root,
            path,
            DOWNLOADED,
            hashlib.sha256(raw).hexdigest(),
            certified=NAME,
        )
        return parse_source(self.source, self.settings, self.root, sha256=receipt["sha256"])

    def read(self, report, name):
        with (Path(report["output_dir"]) / name).open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_alabamas_certified_canvass_is_read_to_its_total_rows(self):
        report = self.imported(FIXTURE.read_bytes())
        self.assertEqual(report["outcome"], "parsed", report)
        self.assertEqual(report["certified_format"], "operator_transcription")
        self.assertEqual(report["contest_total_reconciliation"], "passed")
        votes = {
            (r["contest_id"], r["choice"]): int(r["total_votes"])
            for r in self.read(report, "contest_results.csv")
        }
        self.assertEqual(votes["AL-ST-GOV", "Tommy Tuberville"], 872910)
        self.assertEqual(votes["AL-ST-GOV", "Doug Jones"], 806868)
        self.assertEqual(votes["AL-ST-GOV", "Write-in"], 5924)
        self.assertEqual(votes["AL-US-SEN-2", "Barry Moore"], 918207)
        self.assertEqual(votes["AL-US-HOU-01", "Jerry Carl"], 137578)
        self.assertEqual(votes["AL-US-HOU-07", "Terri Sewell"], 173034)

    def test_counties_take_the_rosters_spelling(self):
        report = self.imported(FIXTURE.read_bytes())
        counties = {
            r["county"]
            for r in self.read(report, "county_results.csv")
            if r["contest_id"] == "AL-ST-GOV"
        }
        self.assertEqual(len(counties), 67)
        self.assertIn("St. Clair", counties)
        self.assertIn("DeKalb", counties)

    def test_a_county_that_does_not_add_up_is_refused(self):
        lines = FIXTURE.read_text(encoding="utf-8").splitlines()
        wrong = [
            line.replace(
                "AL-ST-GOV,Jefferson,AL-ST-GOV,Tommy Tuberville,Tommy Tuberville,REP,77231",
                "AL-ST-GOV,Jefferson,AL-ST-GOV,Tommy Tuberville,Tommy Tuberville,REP,77232",
            )
            for line in lines
        ]
        self.assertNotEqual(lines, wrong)
        with self.assertRaises(ValueError):
            self.imported(("\n".join(wrong) + "\n").encode())


if __name__ == "__main__":
    unittest.main()
