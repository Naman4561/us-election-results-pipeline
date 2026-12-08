"""What every county-bundle state's contract (WI, NJ, IL) must hold, checked once for each.

Each state's own bundle tests keep what is theirs: their fixtures, formats and refusals.
"""

import hashlib
import json
import unittest
from dataclasses import replace
from pathlib import Path

from election_pipeline.parsers import il, nj, wi
from election_pipeline.settings import load_config

ROOT = Path(__file__).resolve().parents[1]
STATES = {
    "wi": ("wi_2026_general", wi, 72, None),
    "nj": ("nj_2026_general", nj, 21, None),
    # Illinois's contract in effect (the State Board's 102 counties), and the one kept for election
    # night (the authorities' own sites: 102 counties and six city commissions).
    "il": ("il_2026_general", il, 102, None),
    "il-county": ("il_2026_general", il, 108, il.COUNTY_TABLE),
}


class ContractTests(unittest.TestCase):
    def setUp(self):
        _, self.sources = load_config(ROOT / "config")

    def each(self):
        for code, (source_id, parser, count, table) in STATES.items():
            with self.subTest(state=code):
                source = self.sources[source_id]
                if table is None:
                    yield source, parser, count
                else:
                    with parser.using(table):
                        yield parser.county_source(source), parser, count

    def test_the_source_is_the_contracts_and_its_addresses_are_the_units(self):
        for source, parser, _ in self.each():
            self.assertEqual(parser.validate_source(source)["election_date"], "2026-11-03")
            for change in (
                {"primary_filename": "results.zip"},
                {"expected_members": source.expected_members[:-1]},
            ):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    parser.validate_source(replace(source, **change))
            # The definition's addresses are the unit table's single-file polled addresses.
            polled = {u["member"]: u["url"] for u in parser.units()["counties"] if u.get("url")}
            self.assertEqual(dict(source.files), polled)

    def test_the_fingerprint_is_the_tables_own_and_the_table_is_the_roster(self):
        for _, parser, count in self.each():
            self.assertEqual(
                parser.POLICY_SHA256, hashlib.sha256(parser.policy_bytes()).hexdigest()
            )
            self.assertRegex(parser.POLICY_SHA256, r"^[0-9a-f]{64}$")
            with self.assertRaises(AttributeError):
                parser.NOT_A_THING
            self.assertEqual(len(json.loads(parser.policy_bytes())["counties"]), count)
            self.assertEqual(len(parser.units()["counties"]), count)

    def test_only_a_polled_canvass_is_read_once_and_every_polled_unit_has_an_address(self):
        for _, parser, _ in self.each():
            for unit in parser.units()["counties"]:
                files = unit.get("files") or [unit]
                if unit.get("poll"):
                    self.assertEqual((unit["report"], unit["acquisition"]), ("canvassed", "poll"))
                if unit.get("acquisition") == "poll":
                    self.assertTrue(all(f.get("url") or f.get("path") for f in files), unit["key"])


if __name__ == "__main__":
    unittest.main()
