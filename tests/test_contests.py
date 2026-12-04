"""The contest id convention (docs/architecture/contest-ids.md) and its registry."""

import json
import unittest
from collections import Counter
from pathlib import Path

from election_pipeline import contests
from election_pipeline.states import STATES

YEAR = 2026
LEGACY = Path(__file__).parent / "fixtures/registry/legacy_races_2026.json"


def seat_class(state):
    return contests.senate_class(state.code, YEAR, 3 if state.senate_special else None)


class ContestIdTests(unittest.TestCase):
    def test_ids_are_built_and_read_from_the_registry(self):
        for text, parts in {
            "FL-US-SEN-3-S": ("FL", "US", "SEN", "3", ("S",)),
            "AK-US-HOU-00": ("AK", "US", "HOU", "00", ()),
            "LA-US-HOU-05-R": ("LA", "US", "HOU", "05", ("R",)),
            "FL-ST-GOV": ("FL", "ST", "GOV", None, ()),
            "GA-US-SEN-3-S-R": ("GA", "US", "SEN", "3", ("S", "R")),
        }.items():
            contest = contests.parse(text)
            self.assertEqual(tuple(contest.__dict__.values()), parts)
            self.assertEqual(contests.contest_id(*parts), text)
            self.assertEqual(contest.id, text)
        self.assertTrue(contests.parse("FL-US-SEN-3-S").special)
        self.assertTrue(contests.parse("LA-US-HOU-05-R").runoff)

    def test_anything_the_registry_does_not_allow_is_refused(self):
        for text in (
            "FL-SEN",  # the form before this convention
            "FL-US-SEN",  # a Senate seat needs its class
            "FL-US-SEN-4",
            "FL-US-HOU-5",  # districts are two digits
            "FL-US-HOU-AL",
            "FL-ST-GOV-1",  # a governor has no number
            "FL-ST-HOU-05",  # not a registered office yet
            "FL-US-GOV",
            "FL-US-SEN-3-R-S",  # extras are in a fixed order
            "FL-US-SEN-3-S-S",
            "FL-US-SEN-3-X",
            "fl-us-sen-3",
            "FL-US",
            "",
        ):
            with self.assertRaises(ValueError, msg=text):
                contests.parse(text)

    def test_every_extra_is_one_letter_that_a_number_cannot_be(self):
        # A slot is told from the next by its pattern alone, so no extra can read as a number.
        for extra in contests.EXTRAS:
            self.assertEqual(len(extra), 1)
            for office in contests.OFFICES.values():
                if office.number:
                    self.assertNotRegex(extra, office.number)


class SenateClassTests(unittest.TestCase):
    def test_the_regular_class_follows_the_election_year(self):
        self.assertEqual(
            [contests.regular_class(y) for y in range(2024, 2036, 2)], [1, 2, 3, 1, 2, 3]
        )
        with self.assertRaises(ValueError):
            contests.regular_class(2025)

    def test_every_state_has_two_seats_in_two_classes_and_the_senate_has_100(self):
        table = contests.classes()
        self.assertEqual(set(table), set(STATES))
        self.assertEqual(len(table), 50)
        for state, held in table.items():
            self.assertEqual(len(set(held)), 2, state)
            self.assertLessEqual(set(held), {1, 2, 3}, state)
        self.assertEqual(Counter(c for held in table.values() for c in held), {1: 33, 2: 33, 3: 34})

    def test_the_2026_definition_agrees_with_the_classes(self):
        # 33 regular Class 2 races, and two special elections for Class 3 seats.
        seats = {c: seat_class(s) for c, s in STATES.items() if s.senate}
        self.assertEqual(Counter(seats.values()), {2: 33, 3: 2})
        self.assertEqual({c for c, k in seats.items() if k == 3}, {"FL", "OH"})
        # Exactly the states with a Class 2 seat hold a regular race; FL and OH hold only specials.
        table = contests.classes()
        regular = {c for c, s in STATES.items() if s.senate and not s.senate_special}
        self.assertEqual(regular, {c for c, held in table.items() if 2 in held})
        self.assertEqual({c for c, s in STATES.items() if s.senate_special}, {"FL", "OH"})

    def test_a_special_must_name_a_seat_the_state_has_that_is_not_up_regularly(self):
        with self.assertRaisesRegex(ValueError, "no Class 2 seat"):
            contests.senate_class("FL", 2026)
        with self.assertRaisesRegex(ValueError, "no Class 2 seat"):
            contests.senate_class("FL", 2026, 2)
        with self.assertRaisesRegex(ValueError, "regular election"):
            contests.senate_class("GA", 2026, 2)
        self.assertEqual(contests.senate_class("FL", 2026, 3), 3)
        self.assertEqual(contests.senate_class("AK", 2026), 2)


class LegacyTranslationTests(unittest.TestCase):
    def test_every_id_the_2026_registry_had_before_has_one_new_id(self):
        # LEGACY holds what the registry produced just before this convention (the races, runoffs,
        # uncontested seats, special seats and variants of each state).
        old = json.loads(LEGACY.read_text(encoding="utf-8"))
        self.assertEqual(set(old), set(STATES))
        seen = []
        for code, entry in old.items():
            state = STATES[code]

            def new(race):
                return contests.from_legacy(
                    race, state.senate_class if race.endswith("-SEN") else None
                )

            self.assertEqual({new(r) for r in entry["races"]}, set(state.races), code)
            self.assertEqual({new(r) for r in entry["runoffs"]}, set(state.runoff_dates), code)
            self.assertEqual(
                {new(r) for r in entry["uncontested"]}, set(state.uncontested_races), code
            )
            self.assertEqual({new(r) for r in entry["special_seats"]}, set(state.special_seats))
            self.assertEqual(
                {new(k): [new(v[0]), v[1]] for k, v in entry["variants"].items()},
                {k: list(v) for k, v in state.variants.items()},
                code,
            )
            for race in entry["races"]:
                self.assertEqual(
                    contests.legacy(new(race)), race, "files saved under the old name are found"
                )
            seen += [new(r) for r in entry["races"]]
        self.assertGreater(len(seen), 450)
        self.assertEqual(len(set(seen)), len(seen), "no two old ids share a new one")
        for text in seen:
            self.assertEqual(contests.parse(text).id, text)
        self.assertEqual(len([t for t in seen if "-US-SEN-" in t]), 35)
        self.assertEqual(
            len([t for t in seen if "-ST-GOV" in t]), sum(s.governor for s in STATES.values())
        )
        self.assertLessEqual({"FL-US-SEN-3", "OH-US-SEN-3"}, set(seen))

    def test_each_form_of_the_old_id_translates(self):
        self.assertEqual(contests.from_legacy("AK-AL"), "AK-US-HOU-00")
        self.assertEqual(contests.from_legacy("AL-01"), "AL-US-HOU-01")
        self.assertEqual(contests.from_legacy("LA-05-R"), "LA-US-HOU-05-R")
        self.assertEqual(contests.from_legacy("MN-GOV"), "MN-ST-GOV")
        self.assertEqual(contests.from_legacy("GA-SEN-S", 3), "GA-US-SEN-3-S")
        with self.assertRaisesRegex(ValueError, "which class"):
            contests.from_legacy("FL-SEN")
        with self.assertRaisesRegex(ValueError, "not a Senate race"):
            contests.from_legacy("FL-GOV", 3)
        with self.assertRaisesRegex(ValueError, "No extra"):
            contests.from_legacy("FL-01-X")
        with self.assertRaises(ValueError):
            contests.from_legacy("FL-US-SEN-3")


if __name__ == "__main__":
    unittest.main()
