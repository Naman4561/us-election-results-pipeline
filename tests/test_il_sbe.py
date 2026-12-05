"""Illinois's State Board of Elections county pages (parsers/local/sites.py ``sbe_results``).

The fixtures are the pages as the board served them on 2026-12-05 (tests/fixtures/illinois_sbe).
"""

import gzip
import unittest
from pathlib import Path

from election_pipeline.parsers import il
from election_pipeline.parsers.local import sites
from election_pipeline.settings import CollectorSettings

FIXTURES = Path(__file__).parent / "fixtures" / "illinois_sbe"
DATE = "2026-11-03"


def page(name):
    return gzip.decompress((FIXTURES / f"{name}.html.gz").read_bytes())


def read(name, authority):
    return il.read_authority(
        "sbe", {"page": page(name)}, authority, "canvassed", DATE, authority, CollectorSettings()
    )


class SbeReaderTests(unittest.TestCase):
    def test_a_small_county_reads_its_senate_and_governor_and_its_district(self):
        found, reported = read("ALEXANDER", "Alexander")
        self.assertIsNone(reported)
        self.assertEqual(set(found), {"IL-US-SEN-2", "IL-ST-GOV", "IL-US-HOU-12"})
        lines, precincts = found["IL-US-SEN-2"]
        self.assertEqual(
            lines, [("Don Tracy", 884), ("Juliana Stratton", 716), ("Whitfield Harrington Jr", 20)]
        )
        self.assertIsNone(precincts)
        self.assertEqual(sum(v for _, v in found["IL-ST-GOV"][0]), 1623)

    def test_every_line_is_a_reviewed_ballot_candidate_or_a_write_in(self):
        races = il.reviewed_races()
        for name, authority in (("ALEXANDER", "Alexander"), ("ADAMS", "Adams"), ("KNOX", "Knox")):
            found, _ = read(name, authority)
            for race, (lines, _) in found.items():
                with self.subTest(county=authority, race=race):
                    split, write_in = races[race].split(lines, authority)
                    self.assertEqual(set(split), races[race].ballot)
                    self.assertEqual(sum(split.values()) + write_in, sum(v for _, v in lines))

    def test_adams_as_the_page_first_shows_it_reads_like_ours(self):
        found, _ = read("ADAMS", "Adams")
        senate = dict(found["IL-US-SEN-2"][0])
        self.assertEqual(
            senate, {"Don Tracy": 17946, "Juliana Stratton": 6197, "Whitfield Harrington Jr": 276}
        )

    def test_the_form_posted_for_the_county_it_already_shows_has_no_results_and_says_so(self):
        with self.assertRaisesRegex(ValueError, "no results"):
            read("ADAMS-posted", "Adams")

    def test_a_page_for_another_county_is_refused(self):
        with self.assertRaisesRegex(ValueError, "page shows ALEXANDER"):
            read("ALEXANDER", "Adams")

    def test_a_county_with_many_districts_reads_every_one_of_its_races(self):
        found, _ = read("COOK", "Cook")
        self.assertEqual(set(found), il.county_races("Cook"))
        self.assertGreater(len([r for r in found if "-HOU-" in r]), 5)

    def test_a_named_write_in_is_a_write_in_line(self):
        found, _ = read("COOK", "Cook")
        lines = found["IL-ST-GOV"][0]
        self.assertTrue(any(name.endswith("(write-in)") for name, _ in lines))

    def test_candidates_must_add_up_to_the_printed_total(self):
        changed = page("ALEXANDER").replace(b">884</td>", b">885</td>", 1)
        with self.assertRaisesRegex(ValueError, "do not add up"):
            sites.sbe_results(changed, il.sbe_titles(), "Alexander", date=DATE)

    def test_a_page_for_another_election_is_refused(self):
        other = page("ALEXANDER").replace(b'selected="selected" value="71"', b'value="71"', 1)
        with self.assertRaises(ValueError):
            sites.sbe_results(other, il.sbe_titles(), "Alexander", date=DATE)

    def test_the_titles_are_the_races_this_state_publishes(self):
        titles = il.sbe_titles()
        self.assertEqual(titles["UNITED STATES SENATOR"], "IL-US-SEN-2")
        self.assertEqual(titles["12TH CONGRESS"], "IL-US-HOU-12")
        self.assertEqual(titles["1ST CONGRESS"], "IL-US-HOU-01")
        self.assertEqual(titles["13TH CONGRESS"], "IL-US-HOU-13")
        self.assertEqual(len(titles), 2 + 17)


if __name__ == "__main__":
    unittest.main()
