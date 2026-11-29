"""A county bundle's contract is the table's own fingerprint (step 4.2)."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from election_pipeline import county_import
from election_pipeline.parsers import ms

# The contract the November 2026 bundles were written under. Changing ms-counties.json changes
# this, and every archived bundle then fails to read unless the old value is listed under the
# table's compatible_policy_sha256: change both on purpose, never one.
WRITTEN_UNDER = "11c75b3c04d9f0028378355e0f69816492d6a5134b7e27f1f7e6fb7033a49452"


class PolicyTests(unittest.TestCase):
    def test_the_contract_is_the_fingerprint_archived_bundles_were_written_under(self):
        self.assertEqual(ms.POLICY_SHA256, WRITTEN_UNDER)

    def test_the_parser_names_the_options_and_certified_issue_the_bundle_module_asks_for(self):
        for name in ("OPTIONS", "COUNTY_CERTIFIED", "CERTIFIED_BYTES", "read_snapshot"):
            self.assertTrue(hasattr(ms, name), name)
        with self.assertRaises(AttributeError):
            ms.NOT_A_THING


class IntakeTests(unittest.TestCase):
    def test_the_intake_takes_any_states_parser_and_refuses_one_with_none(self):
        # Illinois has no county intake: its parser has no review reader.
        with self.assertRaisesRegex(ValueError, "IL has no county intake"):
            county_import.selected(SimpleNamespace(state="IL"), "COOK")
        parser = SimpleNamespace(
            read_reviewed=lambda *a: {},
            validate_source=lambda source: {"counties": [{"key": "ONE"}, {"key": "TWO"}]},
        )
        source = SimpleNamespace(state="XX")
        with patch.object(
            county_import,
            "state_adapter",
            lambda code: SimpleNamespace(parser=parser, name="Xenon"),
        ):
            contract, county = county_import.selected(source, "TWO")
            self.assertEqual(county, {"key": "TWO"})
            with self.assertRaisesRegex(ValueError, "Select a configured Xenon county"):
                county_import.selected(source, "THREE")

    def test_mississippis_hooks_are_what_the_intake_asks_for(self):
        for name in (
            "read_reviewed",
            "review_template",
            "check_option",
            "OBSERVED_AFTER",
            "previous_counties",
            "read_bundle",
        ):
            self.assertTrue(hasattr(ms, name), name)
        with self.assertRaisesRegex(ValueError, "no option"):
            ms.check_option("senate", {"counties": []}, {}, set())


if __name__ == "__main__":
    unittest.main()
