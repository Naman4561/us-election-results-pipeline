"""County bundles built by hand, offline in the release image."""

import os
import unittest
from pathlib import Path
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
    catalog_edits,
    containers,
    county_imports,
    production,
)


class CountyImportTests(DeploymentCase):
    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_convert_import_runs_offline_in_the_release_image_for_a_paused_http_source(self):
        wi = "wi_2026_general"
        self.value["sources"][wi] = {
            "acquisition": "manual",
            "enabled": True,
            "public": True,
            "status": "unofficial",
            "manual_max_age_seconds": 21600,
            "manual_final": False,
        }
        self.save()
        # A manual source is not converted; nor is an HTTP one that is collecting.
        with self.assertRaisesRegex(ValueError, "paused HTTP source"):
            county_imports.convert_import(self.path, wi, self.prod, self.config)
        catalog_edits.set_acquisition(self.path, wi)
        catalog_edits.pause(self.path, wi, False)
        with self.assertRaisesRegex(ValueError, "paused HTTP source"):
            county_imports.convert_import(self.path, wi, self.prod, self.config)
        catalog_edits.pause(self.path, wi, True)
        with patch.object(
            containers, "offline_command", return_value='{"outcome": "converted", "counties": 72}'
        ) as run:
            result = county_imports.convert_import(self.path, wi, self.prod, self.config)
        self.assertEqual(result["counties"], 72)
        self.assertEqual(run.call_args.args[3], ["convert-import", "--source", wi])
        # The live publication's snapshot names the zip of a source with no collector state.
        with (
            patch.object(production, "live_results", return_value={wi: ("p1", "f" * 64)}),
            patch.object(
                containers, "offline_command", return_value='{"outcome": "converted"}'
            ) as run,
        ):
            county_imports.convert_import(self.path, wi, self.prod, self.config)
        self.assertEqual(
            run.call_args.args[3], ["convert-import", "--source", wi, "--raw-sha256", "f" * 64]
        )

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_import_county_names_its_source_and_passes_each_part_of_a_county_that_posts_several(
        self,
    ):
        wi = "wi_2026_general"
        self.value["sources"][wi] = {
            "acquisition": "http",
            "enabled": True,
            "public": True,
            "status": "unofficial",
            "paused": True,
        }
        self.save()
        data = Path(self.prod["DATA_DIR"])
        data.mkdir(parents=True, exist_ok=True)
        files = {name: data / name for name in ("a.pdf", "b.pdf", "review.json")}
        for path in files.values():
            path.write_bytes(b"x")
        with patch.object(containers, "offline_command", return_value='{"outcome": "x"}') as run:
            county_imports.import_county(
                self.path,
                "vilas",
                {"part1": files["a.pdf"], "part2": files["b.pdf"]},
                files["review.json"],
                self.prod,
                self.config,
                wi,
            )
        arguments = run.call_args.args[3]
        self.assertEqual(arguments[:5], ["import-county", "--source", wi, "--county", "vilas"])
        self.assertEqual(arguments.count("--part"), 2)
        self.assertIn("part1=/app/data/a.pdf", arguments)
        self.assertNotIn("--file", arguments)


if __name__ == "__main__":
    unittest.main()
