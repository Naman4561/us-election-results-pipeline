"""The catalog, the sources and the host a deployment test builds on."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from election_pipeline.deployment import (
    catalog,
    production,
)

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "sha256:" + "a" * 64
REVISION = "b" * 40
NEW_IMAGE = "sha256:" + "c" * 64
NEW_REVISION = "d" * 40
NC, KY, GA, SC = "nc_2026_general_all", "ky_2026_general", "ga_2026_general", "sc_2026_general"
MS = "ms_2026_general_all"


def fixture(root):
    """NC and KY are public; GA and SC are configured but not yet enabled."""

    def source(public):
        return {"enabled": public, "public": public, "status": "test", "acquisition": "http"}

    return {
        "version": 2,
        "generation": 0,
        "release": {"revision": REVISION, "image_id": IMAGE, "release_path": str(root)},
        "previous_release": None,
        "dashboard": {
            "name": "election-dashboard-" + "0" * 32,
            "url": "http://old",
            "states": ["KY", "NC"],
        },
        "sources": {NC: source(True), KY: source(True), GA: source(False), SC: source(False)},
    }


class DeploymentCase(unittest.TestCase):
    """A catalog of four sources (two public), the production settings and a config."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "catalog.json"
        self.value = fixture(self.root)
        catalog.write(self.path, self.value)
        self.prod = {
            "DATA_DIR": str(self.root / "data"),
            "POSTGRES_DB": "elections",
            "POSTGRES_USER": "admin",
            "POSTGRES_PASSWORD": "administrator-secret",
            "PIPELINE_DB_USER": "writer",
            "PIPELINE_DB_PASSWORD": "writer-secret",
            "DASHBOARD_DB_USER": "reader",
            "DASHBOARD_DB_PASSWORD": "reader-secret",
        }
        self.config = {
            "JOB_CPUS": "0.5",
            "JOB_MEMORY": "768m",
            "CONTROL_STATE_DIR": str(self.root),
            "CADDYFILE": str(self.root / "Caddyfile"),
            "CADDY_CONTAINER": "caddy-id",
            "CATALOG_FILE": str(self.path),
            "CURRENT_RELEASE": str(self.root / "current"),
        }
        # No database: the worker's look at the live publications of the sources it does not
        # collect finds none unless a test says otherwise.
        live = patch.object(production, "live_results", return_value={})
        live.start()
        self.addCleanup(live.stop)

    def save(self):
        catalog.write(self.path, self.value)

    def staged(self):
        return {"revision": NEW_REVISION, "image_id": NEW_IMAGE, "release_path": str(self.root)}
