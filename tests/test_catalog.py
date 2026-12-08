"""The catalog: which sources a deployment may hold, and what the dashboard is shown of them."""

import copy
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
from fastapi.testclient import TestClient

from election_pipeline.dashboard.server import create_app
from election_pipeline.deployment import (
    catalog,
)


class CatalogTests(DeploymentCase):
    def test_catalog_accepts_only_configured_sources_and_consistent_flags(self):
        self.assertEqual(catalog.read(self.path), self.value)
        self.assertEqual(catalog.public_states(self.value), {"NC", "KY"})
        for change in (
            lambda v: v["sources"].update(xx_2026_general=dict(v["sources"][GA])),
            lambda v: v["sources"][GA].update(public=True),
            lambda v: v["sources"][GA].update(acquisition="ftp"),
            # Only a collected source can be paused, and only with a boolean.
            lambda v: v["sources"][GA].update(paused=True),
            lambda v: v["sources"][NC].update(paused="yes"),
            # Only a paused source can be final, and only with a boolean.
            lambda v: v["sources"][NC].update(final=True),
            lambda v: v["sources"][NC].update(paused=True, final="yes"),
            lambda v: v["sources"][NC].update(status="certified"),
            # Ancillary datasets are collected by hand, never by the worker.
            lambda v: v["sources"].update(nc_absentee_early_demographics_2026={**v["sources"][NC]}),
            lambda v: v["release"].update(image_id="election-pipeline:latest"),
            lambda v: v.update(version=1),
        ):
            value = copy.deepcopy(self.value)
            change(value)
            with self.subTest(change=change), self.assertRaises(ValueError):
                catalog.validate(value)

    def test_dashboard_filters_private_states_and_fails_closed_on_invalid_catalog(self):
        providers = {"NC": lambda: {"publication": None}, "KY": lambda: {"publication": None}}
        client = TestClient(create_app(state_providers=providers, catalog_file=self.path))
        result = client.get("/api/national")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(set(result.json()["coverage"]), {"NC", "KY"})
        self.assertEqual(client.get("/api/states/GA").status_code, 404)
        self.path.write_text("invalid json", encoding="utf-8")
        self.assertEqual(client.get("/api/national").status_code, 503)
        self.assertEqual(client.get("/api/states/NC").status_code, 503)

    def test_the_source_configuration_is_parsed_once_per_version(self):
        providers = {"NC": lambda: {"publication": None}, "KY": lambda: {"publication": None}}
        client = TestClient(create_app(state_providers=providers, catalog_file=self.path))
        catalog.parsed.cache_clear()
        with patch.object(catalog, "load_config", wraps=catalog.load_config) as load:
            for _ in range(3):
                self.assertEqual(client.get("/api/national").status_code, 200)
            self.assertEqual(load.call_count, 1)
            catalog.configured().clear()  # callers get their own copy
            self.assertIn(NC, catalog.configured())


if __name__ == "__main__":
    unittest.main()
