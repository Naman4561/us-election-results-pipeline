"""The receipts scripts/nj_saved_receipts.py writes are the ones the county intake accepts."""

import importlib.util
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from election_pipeline.parsers import nj
from election_pipeline.settings import load_config

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/new_jersey/results.zip"


def tool():
    spec = importlib.util.spec_from_file_location(
        "nj_saved_receipts", ROOT / "scripts/nj_saved_receipts.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SavedReceiptsTests(unittest.TestCase):
    def test_a_stored_import_zip_gives_each_saved_county_a_receipt_the_intake_accepts(self):
        _, sources = load_config(ROOT / "config")
        source = sources["nj_2026_general"]
        contract = nj.validate_source(source)
        units = {c["key"]: c for c in contract["counties"]}
        with tempfile.TemporaryDirectory() as directory:
            outer = Path(directory) / "stored.zip"
            with zipfile.ZipFile(outer, "w") as archive:
                archive.writestr("results.zip", FIXTURE.read_bytes())
            out = Path(directory) / "intake"
            self.assertEqual(tool().prepare(outer, out, "Naman"), ["bergen", "hunterdon", "warren"])
            for county in ("bergen", "hunterdon", "warren"):
                review = json.loads((out / f"{county}.receipt.json").read_text(encoding="utf-8"))
                self.assertEqual((review["saved_by"], review["county"]), ("Naman", county))
                parsed = nj.read_reviewed(
                    (out / f"{county}.pdf").read_bytes(), units[county], contract, review
                )
                self.assertTrue(parsed["by_race"])

    def test_a_file_that_does_not_match_its_recorded_hash_is_refused(self):
        with zipfile.ZipFile(FIXTURE) as fixture:
            members = {n: fixture.read(n) for n in fixture.namelist()}
        listing = json.loads(members["sources.json"])
        listing["bergen.pdf"]["sha256"] = "0" * 64
        members["sources.json"] = json.dumps(listing).encode()
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, "w") as archive:
            for name, body in members.items():
                archive.writestr(name, body)
        with tempfile.TemporaryDirectory() as directory:
            outer = Path(directory) / "stored.zip"
            with zipfile.ZipFile(outer, "w") as archive:
                archive.writestr("results.zip", inner.getvalue())
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                tool().prepare(outer, Path(directory) / "intake", "Naman")


if __name__ == "__main__":
    unittest.main()
