"""A county bundle's contract is the table's own fingerprint (step 4.2)."""

import unittest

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


if __name__ == "__main__":
    unittest.main()
