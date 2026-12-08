"""New Jersey's county units: what each county's results come from (step 4.4)."""

import unittest

from election_pipeline.collectors.clarity import version_base
from election_pipeline.parsers import nj
from election_pipeline.parsers.local import ballot


class UnitTests(unittest.TestCase):
    def setUp(self):
        self.value = nj.units()
        self.units = {unit["key"]: unit for unit in self.value["counties"]}

    def test_every_county_has_one_unit_in_the_contest_tables_format(self):
        contests = ballot.table("nj-contests.json")["counties"]
        self.assertEqual(set(self.units), set(contests))
        self.assertEqual(len(self.units), 21)
        for key, county in contests.items():
            self.assertEqual(self.units[key]["format"], county["format"], key)
            self.assertEqual(self.units[key]["name"], county["name"], key)

    def test_the_clarity_counties_are_versioned_under_their_pointer(self):
        clarity = [u for u in self.units.values() if u["format"] == "clarity"]
        self.assertEqual(len(clarity), 15)
        for unit in clarity:
            roles = {f["role"]: f for f in unit["files"]}
            self.assertEqual(set(roles), {"pointer", "settings", "summary"}, unit["key"])
            self.assertTrue(roles["pointer"]["pointer"])
            # The collector's own check of a Clarity pointer accepts it, and says where it points.
            self.assertTrue(
                version_base(roles["pointer"]["url"], b"123456").endswith("/123456/"), unit["key"]
            )
            # Bundle members are flat lowercase names (a source's member rule).
            self.assertEqual(roles["pointer"]["member"], f"{unit['key']}.version")
            self.assertEqual(roles["settings"]["member"], f"{unit['key']}.settings.json")
            self.assertEqual(roles["summary"]["member"], f"{unit['key']}.summary.json")

    def test_the_other_counties_are_fixed_addresses_or_saved_by_hand(self):
        fixed = {k for k, u in self.units.items() if "url" in u}
        by_hand = {k for k, u in self.units.items() if "files" not in u and "url" not in u}
        self.assertEqual(fixed, {"camden", "sussex", "salem"})
        self.assertEqual(by_hand, {"bergen", "hunterdon", "warren"})
        # Salem's page is 12.75 MB: it has a size limit of its own, over the default 8 MB.
        self.assertEqual(self.units["salem"]["max_bytes"], 20_000_000)
        self.assertNotIn("max_bytes", self.units["camden"])
        # The members New Jersey's parser reads them under.
        self.assertEqual(self.units["camden"]["member"], "camden.pdf")
        self.assertEqual(self.units["salem"]["member"], "salem.html")
        self.assertEqual(self.units["bergen"]["member"], "bergen.pdf")

    def test_a_damaged_table_is_refused(self):
        import copy
        from unittest.mock import patch

        for damage in (
            lambda v: v["counties"].pop(),
            lambda v: v["counties"][0].update(format="ess"),
            lambda v: v["counties"][1].update(member="atlantic.pdf")
            or v["counties"][2].update(member="atlantic.pdf"),
            lambda v: v["counties"][0]["files"].pop(0),
            lambda v: v.update(election_date="2028-11-07"),
        ):
            value = copy.deepcopy(self.value)
            damage(value)
            real = ballot.table
            with (
                self.subTest(damage=damage),
                patch.object(
                    ballot, "table", lambda name: value if name == "nj-units.json" else real(name)
                ),
                self.assertRaises(ValueError),
            ):
                nj.units()


if __name__ == "__main__":
    unittest.main()
