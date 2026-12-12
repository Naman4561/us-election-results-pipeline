"""A seat held more than once (a special election, a runoff) is shown as tabs (step 3.6)."""

import dataclasses
import json
import tempfile
import unittest
from unittest.mock import patch

from test_vocabularies import copied_config

from election_pipeline import elections
from election_pipeline.states import STATES

try:
    from election_pipeline.dashboard.server import STATIC, make_payload
except ImportError:
    make_payload = None


def with_races(code, *specials):
    return dataclasses.replace(STATES[code], specials=specials)


class VariantTests(unittest.TestCase):
    def test_a_special_beside_the_regular_seat_is_two_tabs(self):
        georgia = with_races("GA", ("SEN-3", "U.S. Senate (special)", "Special"))
        self.assertEqual(
            georgia.variants,
            {
                "GA-US-SEN-2": ("GA-US-SEN-2", "Regular"),
                "GA-US-SEN-3": ("GA-US-SEN-2", "Special"),
            },
        )

    def test_a_runoff_makes_the_first_round_the_general_tab(self):
        louisiana = with_races("LA", ("05-R", "U.S. House · LA-US-HOU-05 runoff", "Runoff"))
        self.assertEqual(
            louisiana.variants,
            {
                "LA-US-HOU-05": ("LA-US-HOU-05", "General"),
                "LA-US-HOU-05-R": ("LA-US-HOU-05", "Runoff"),
            },
        )
        self.assertIn("LA-US-HOU-05-R", louisiana.races)

    def test_a_special_that_is_a_states_only_senate_race_keeps_its_id_and_is_marked(self):
        for code in ("FL", "OH"):
            state = STATES[code]
            self.assertTrue(state.senate_special)
            self.assertEqual(state.races[f"{code}-US-SEN-3"], "U.S. Senate (special)")
            self.assertEqual(state.special_seats, {f"{code}-US-SEN-3": "Special"})
            # It has no regular race beside it, so it is no variant of a seat.
            self.assertNotIn(f"{code}-US-SEN-3", state.variants)
        self.assertEqual(STATES["GA"].races["GA-US-SEN-2"], "U.S. Senate")
        self.assertEqual(STATES["GA"].special_seats, {})
        # A special beside a regular race is a variant, and a state cannot have both ways.
        with self.assertRaisesRegex(ValueError, "only Senate race"):
            dataclasses.replace(STATES["FL"], specials=(("SEN-3", "Special", "Special"),))
        with self.assertRaisesRegex(ValueError, "only Senate race"):
            dataclasses.replace(STATES["FL"], senate=False)

    def test_the_definition_gives_a_race_its_tab_or_defaults_it(self):
        with tempfile.TemporaryDirectory() as directory:
            config = copied_config(directory)
            path = config / "elections/2026-general/states/GA.toml"
            path.write_text(
                path.read_text(encoding="utf-8").replace(
                    "\n[acquisition]",
                    '\n[races.special]\n"SEN-3" = "Special Senate"\n'
                    '"GOV-R" = { name = "Governor runoff", tab = "Runoff" }\n\n[acquisition]',
                    1,
                ),
                encoding="utf-8",
            )
            georgia = elections.load(config=config).states["GA"]
        self.assertEqual(
            georgia.specials,
            (("GOV-R", "Governor runoff", "Runoff"), ("SEN-3", "Special Senate", "Special")),
        )

    def test_a_special_race_with_an_unknown_setting_is_refused(self):
        with self.assertRaisesRegex(ValueError, "name and an optional tab"):
            elections.special_races({"SEN-3": {"name": "Senate", "colour": "red"}}, "GA.toml")


@unittest.skipUnless(make_payload, "Install postgres, dashboard extras and httpx")
class VariantPayloadTests(unittest.TestCase):
    def rows(self, state, races):
        geography = json.loads((STATIC / f"{state.slug}-map.json").read_text(encoding="utf-8"))
        county = geography["counties"][0]
        out = []
        for race in races:
            for name, party, votes in (("A", "DEM", 7), ("B", "REP", 5)):
                row = {
                    "county": county["name"],
                    "county_fips": county["fips"],
                    "contest_id": race,
                    "choice": f"{race} {name}",
                    "choice_party": party,
                    "total_votes": votes,
                }
                out.append(row)
        return geography, out

    def test_each_race_of_a_seat_says_its_seat_and_its_tab(self):
        delaware = with_races("DE", ("SEN-3", "U.S. Senate (special)", "Special"))
        geography, rows = self.rows(delaware, delaware.races)
        with patch.dict(STATES, {"DE": delaware}):
            payload = make_payload(geography, {}, rows, rows, state="DE")
        races = payload["races"]
        self.assertEqual(races["DE-US-SEN-2"]["variant"], {"seat": "DE-US-SEN-2", "tab": "Regular"})
        self.assertEqual(races["DE-US-SEN-3"]["variant"], {"seat": "DE-US-SEN-2", "tab": "Special"})
        self.assertNotIn("variant", races[next(r for r in races if r not in delaware.variants)])

    def test_a_runoff_says_the_day_it_is_held_and_its_seat_does_not(self):
        louisiana = STATES["LA"]
        geography, rows = self.rows(louisiana, louisiana.races)
        races = make_payload(geography, {}, rows, rows, state="LA")["races"]
        # Those seats open on the runoff from that day, and show "Runoff pending" until it.
        for seat in ("LA-US-HOU-05", "LA-US-HOU-06"):
            self.assertEqual(races[f"{seat}-R"]["variant"]["tab"], "Runoff")
            self.assertEqual(races[f"{seat}-R"]["variant"]["date"], "2026-12-12")
            self.assertEqual(races[seat]["variant"], {"seat": seat, "tab": "General"})
        self.assertNotIn("variant", races["LA-US-HOU-01"])

    def test_a_special_that_is_the_only_senate_race_says_so_in_the_payload(self):
        florida = STATES["FL"]
        geography, rows = self.rows(florida, florida.races)
        races = make_payload(geography, {}, rows, rows, state="FL")["races"]
        senate = races["FL-US-SEN-3"]
        self.assertEqual(senate["name"], "U.S. Senate (special)")
        self.assertEqual(senate["kind"], "special")
        self.assertEqual(senate["variant"], {"seat": "FL-US-SEN-3", "tab": "Special", "only": True})
        # Every other race of the state, and a regular Senate race, says nothing of the kind.
        for race in (r for r in races if r != "FL-US-SEN-3"):
            self.assertNotIn("kind", races[race])
            self.assertNotIn("variant", races[race])


if __name__ == "__main__":
    unittest.main()
