"""The shared ballot-candidate reader and the reviewed tables' name rules (step 4.1, R-005)."""

import unittest

from election_pipeline.parsers.local import ballot

ENTRY = {
    "candidates": [
        {"name": "Ann Able", "party": "DEM", "spellings": ["ABLE, ANN"]},
        {"name": "Bo Baker", "party": "REP"},
    ]
}


def race(spec, entry=ENTRY):
    return ballot.Race("XX-GOV", entry, ballot.Rules(spec))


class RulesTests(unittest.TestCase):
    def test_every_states_table_names_its_rules(self):
        for state in ("il", "nj", "wi"):
            with self.subTest(state=state):
                reviewed = ballot.table(f"{state}-contests.json")
                rules = ballot.Rules(reviewed["names"])
                self.assertIn(rules.unknown, ("refuse", "write_in"))
        # Illinois refuses a name it does not know; New Jersey and Wisconsin count it.
        names = {
            s: ballot.table(f"{s}-contests.json")["names"]["unknown"] for s in ("il", "nj", "wi")
        }
        self.assertEqual(names, {"il": "refuse", "nj": "write_in", "wi": "write_in"})

    def test_a_key_is_letters_only_after_the_dropped_parts(self):
        plain = ballot.Rules({"unknown": "refuse"})
        self.assertEqual(plain.key(" Ann  O'Able-Smith "), "ANNOABLESMITH")
        marks = ballot.Rules({"drop": [r"^(?:REP|DEM)\s+", r"\s+\([A-Z]\)$"], "unknown": "refuse"})
        self.assertEqual(marks.key("REP  Bo Baker"), "BOBAKER")
        self.assertEqual(marks.key("Bo Baker (R)"), "BOBAKER")
        # The patterns are case-sensitive, applied before the name is upper-cased.
        self.assertEqual(marks.key("rep Bo Baker"), "REPBOBAKER")
        new_jersey = ballot.Rules(ballot.table("nj-contests.json")["names"])
        self.assertEqual(
            new_jersey.key("Thomas H. KEAN, JR."), new_jersey.key("THOMAS H. KEAN JR.")
        )
        wisconsin = ballot.Rules(ballot.table("wi-contests.json")["names"])
        self.assertEqual(wisconsin.key("Tom Tiffany (REP)"), wisconsin.key("Tom Tiffany"))
        self.assertEqual(wisconsin.key("Tom DEM Tiffany"), wisconsin.key("Tom Tiffany"))

    def test_rules_must_be_known_and_complete(self):
        for bad in ({}, {"unknown": "ignore"}, {"unknown": "refuse", "other": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ballot.Rules(bad)


class RaceTests(unittest.TestCase):
    def test_a_contest_splits_into_ballot_candidates_and_write_ins(self):
        r = race({"write_in": "(?i)write[- ]?in", "unknown": "refuse"})
        found, written = r.split([("ABLE, ANN", 7), ("Bo Baker", 5), ("Write-in", 2)], "county")
        self.assertEqual(found, {"Ann Able": 7, "Bo Baker": 5})
        self.assertEqual(written, 2)
        self.assertEqual(r.party, {"Ann Able": "DEM", "Bo Baker": "REP"})

    def test_an_unknown_name_is_refused_or_counted_as_the_table_says(self):
        lines = [("Ann Able", 7), ("Bo Baker", 5), ("Cy Stranger", 3)]
        with self.assertRaisesRegex(ValueError, "unknown candidate 'Cy Stranger'"):
            race({"unknown": "refuse"}).split(lines, "county")
        found, written = race({"unknown": "write_in"}).split(lines, "county")
        self.assertEqual((found, written), ({"Ann Able": 7, "Bo Baker": 5}, 3))

    def test_declared_write_ins_are_counted_without_saying_so(self):
        entry = {**ENTRY, "write_ins": ["Dee Declared"]}
        r = race({"unknown": "refuse"}, entry)
        found, written = r.split([("Ann Able", 1), ("Bo Baker", 2), ("DEE DECLARED", 4)], "county")
        self.assertEqual(written, 4)
        with self.assertRaisesRegex(ValueError, "names a ballot candidate"):
            race({"unknown": "refuse"}, {**ENTRY, "write_ins": ["Ann Able"]})

    def test_every_ballot_candidate_is_found_exactly_once(self):
        r = race({"unknown": "refuse"})
        with self.assertRaisesRegex(ValueError, "Ann Able printed twice"):
            r.split([("Ann Able", 1), ("ABLE, ANN", 2), ("Bo Baker", 3)], "county")
        with self.assertRaisesRegex(ValueError, "ballot candidate missing"):
            r.split([("Ann Able", 1)], "county")

    def test_a_spelling_cannot_name_two_candidates(self):
        entry = {
            "candidates": [
                {"name": "Ann Able", "party": "DEM", "spellings": ["A. Baker"]},
                {"name": "Bo Baker", "party": "REP", "spellings": ["A Baker"]},
            ]
        }
        with self.assertRaisesRegex(ValueError, "names two candidates"):
            race({"unknown": "refuse"}, entry)


if __name__ == "__main__":
    unittest.main()
