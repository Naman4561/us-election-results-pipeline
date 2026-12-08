"""Operator edits of the catalog: marking, pausing, moving a source's acquisition, edit plans."""

import json
import os
import unittest
from unittest.mock import patch

from deployment_case import (  # noqa: F401
    GA,
    IMAGE,
    KY,
    MS,
    NC,
    NEW_IMAGE,
    NEW_REVISION,
    REVISION,
    ROOT,
    SC,
    DeploymentCase,
    fixture,
)

from election_pipeline.deployment import (
    catalog,
    catalog_edits,
)
from election_pipeline.elections import Acquisition


class CatalogEditTests(DeploymentCase):
    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_only_a_test_source_is_marked_unofficial(self):
        self.assertEqual(
            catalog_edits.mark_unofficial(self.path, NC)["outcome"], "marked_unofficial"
        )
        self.assertEqual(catalog.read(self.path)["sources"][NC]["status"], "unofficial")
        with self.assertRaisesRegex(ValueError, "not test"):
            catalog_edits.mark_unofficial(self.path, NC)  # already unofficial
        self.value["sources"][KY]["status"] = "official"
        self.save()
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "not test"):
            catalog_edits.mark_unofficial(self.path, KY)
        self.assertEqual(self.path.read_bytes(), before)

    def test_final_counties_are_a_sorted_list_of_mississippi_county_keys(self):
        ms_source = "ms_2026_general_all"
        self.value["sources"][ms_source] = {
            "enabled": True,
            "public": True,
            "status": "unofficial",
            "acquisition": "http",
            "manual_final_counties": ["HANCOCK", "PEARLRIVER"],
        }
        catalog.validate(self.value)
        for wrong in (["PEARLRIVER", "HANCOCK"], ["HANCOCK", "HANCOCK"], "PEARLRIVER", [1]):
            self.value["sources"][ms_source]["manual_final_counties"] = wrong
            with self.assertRaisesRegex(ValueError, "Final counties"):
                catalog.validate(self.value)
        self.value["sources"][ms_source].pop("manual_final_counties")
        self.value["sources"][NC]["manual_final_counties"] = ["WAKE"]
        with self.assertRaisesRegex(ValueError, "Final counties"):
            catalog.validate(self.value)

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_a_county_is_marked_final_once_and_only_a_configured_one(self):
        ms_source = "ms_2026_general_all"
        self.value["sources"][ms_source] = {
            "enabled": True,
            "public": True,
            "status": "unofficial",
            "acquisition": "http",
        }
        self.save()
        result = catalog_edits.county_final(self.path, "PEARLRIVER")
        self.assertEqual(result["outcome"], "county_final")
        catalog_edits.county_final(self.path, "HANCOCK")
        catalog_edits.county_final(self.path, "PEARLRIVER")
        after = catalog.read(self.path)
        self.assertEqual(
            after["sources"][ms_source]["manual_final_counties"], ["HANCOCK", "PEARLRIVER"]
        )
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "configured Mississippi county"):
            catalog_edits.county_final(self.path, "ATLANTIS")
        self.assertEqual(self.path.read_bytes(), before)

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_set_acquisition_moves_a_catalog_entry_to_what_the_definition_declares(self):
        nj = "nj_2026_general"
        self.value["sources"][nj] = {
            "acquisition": "manual",
            "enabled": True,
            "public": True,
            "status": "unofficial",
            "manual_max_age_seconds": 21600,
            "manual_final": False,
        }
        self.save()
        # The definition says http: the entry follows, paused, without a manual source's keys.
        result = catalog_edits.set_acquisition(self.path, nj)
        self.assertEqual((result["acquisition"], result["paused"]), ("http", True))
        self.assertEqual(
            catalog.read(self.path)["sources"][nj],
            {
                "acquisition": "http",
                "enabled": True,
                "public": True,
                "status": "unofficial",
                "paused": True,
            },
        )
        with self.assertRaisesRegex(ValueError, "already http"):
            catalog_edits.set_acquisition(self.path, nj)
        with self.assertRaisesRegex(ValueError, "already http"):
            catalog_edits.set_acquisition(self.path, NC)
        with self.assertRaisesRegex(ValueError, "not in the election definition"):
            catalog_edits.set_acquisition(self.path, "zz_2026_general")
        # Back to manual, as a release that declares it so would: only while paused.
        manual = Acquisition(mode="manual", final=False, max_age_seconds=21600)
        with patch.object(catalog, "acquisition", return_value={nj: manual}):
            catalog_edits.pause(self.path, nj, False)
            with self.assertRaisesRegex(ValueError, "Pause the source"):
                catalog_edits.set_acquisition(self.path, nj)
            catalog_edits.pause(self.path, nj, True)
            catalog_edits.set_acquisition(self.path, nj)
        self.assertEqual(
            catalog.read(self.path)["sources"][nj],
            {
                "acquisition": "manual",
                "enabled": True,
                "public": True,
                "status": "unofficial",
                "manual_max_age_seconds": 21600,
                "manual_final": False,
            },
        )

    def test_edit_catalog_shows_before_and_after_and_writes_nothing_without_apply(self):
        plan = [
            {"op": "set", "source": NC, "values": {"paused": True}},
            {"op": "rename", "source": GA, "to": "ak_2026_general"},
            {"op": "remove", "source": SC},
        ]
        before = json.dumps(catalog.read(self.path), sort_keys=True)
        result = catalog_edits.edit_catalog(self.path, plan)
        self.assertEqual(result["outcome"], "dry_run")
        self.assertEqual(sorted(result["changes"]), ["ak_2026_general", GA, NC, SC])
        self.assertNotIn("paused", result["changes"][NC]["before"])
        self.assertTrue(result["changes"][NC]["after"]["paused"])
        self.assertIsNone(result["changes"][SC]["after"])
        self.assertIsNone(result["changes"]["ak_2026_general"]["before"])
        self.assertEqual(json.dumps(catalog.read(self.path), sort_keys=True), before)
        # Nothing to change is said so, and a plan with no steps is a mistake.
        same = [{"op": "set", "source": NC, "values": {"acquisition": "http"}}]
        self.assertEqual(catalog_edits.edit_catalog(self.path, same)["outcome"], "unchanged")
        with self.assertRaisesRegex(ValueError, "no operations"):
            catalog_edits.edit_catalog(self.path, [])

    def test_edit_catalog_refuses_what_other_commands_own_or_would_orphan_history(self):
        def refused(plan, message):
            with self.assertRaisesRegex(ValueError, message):
                catalog_edits.edit_catalog(self.path, plan)

        # Visibility, status and receipts have commands that check what they change.
        for key in ("public", "enabled", "status", "publication_id"):
            refused([{"op": "set", "source": GA, "values": {key: True}}], "own commands")
        refused([{"op": "unset", "source": NC, "keys": ["status"]}], "own commands")
        refused([{"op": "set", "source": NC, "values": {}}], "name keys")
        refused(
            [{"op": "set", "source": NC, "color": "red", "values": {"paused": True}}], "unexpected"
        )
        refused([{"op": "frobnicate", "source": NC}], "needs an op")
        refused([{"op": "set", "source": "zz_2026_general", "values": {"paused": True}}], "not in")
        # A source that is live, or has been prepared, published or imported, keeps its name.
        refused([{"op": "remove", "source": NC}], "no history")
        refused([{"op": "rename", "source": KY, "to": "ak_2026_general"}], "no history")
        self.value["sources"][GA]["publication_id"] = "p1"
        self.save()
        refused([{"op": "remove", "source": GA}], "no history")
        # The result must be a catalog the dashboard and worker accept.
        refused([{"op": "set", "source": GA, "values": {"paused": True}}], "paused")
        refused([{"op": "rename", "source": SC, "to": "not_configured"}], "unconfigured")
        refused([{"op": "rename", "source": SC, "to": GA}], "not in the catalog")
        refused([{"op": "add", "source": GA}], "already in")
        refused([{"op": "add", "source": "not_configured"}], "not a configured source")

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_edit_catalog_applies_a_checked_plan_under_the_lock_and_reports_drift(self):
        plan = [
            {"op": "set", "source": NC, "values": {"paused": True}},
            {"op": "rename", "source": SC, "to": "ak_2026_general"},
        ]
        generation = catalog.read(self.path)["generation"]
        result = catalog_edits.edit_catalog(self.path, plan, apply=True)
        self.assertEqual(result["outcome"], "edited")
        value = catalog.read(self.path)
        self.assertEqual(value["generation"], generation + 1)
        self.assertTrue(value["sources"][NC]["paused"])
        self.assertIn("ak_2026_general", value["sources"])
        self.assertNotIn(SC, value["sources"])
        # A plan that does nothing writes nothing.
        again = [{"op": "set", "source": NC, "values": {"paused": True}}]
        self.assertEqual(
            catalog_edits.edit_catalog(self.path, again, apply=True)["outcome"], "unchanged"
        )
        self.assertEqual(catalog.read(self.path)["generation"], generation + 1)
        # An entry that no longer matches what the election definition says is reported.
        manual = {"op": "set", "source": KY, "values": {"acquisition": "manual"}}
        with patch.object(
            catalog,
            "acquisition",
            return_value={KY: Acquisition(mode="http", final=None, max_age_seconds=None)},
        ):
            result = catalog_edits.edit_catalog(self.path, [manual], apply=True)
        self.assertEqual(result["drift"], [KY])


if __name__ == "__main__":
    unittest.main()
