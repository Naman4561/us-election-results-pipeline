"""The rehearsal's guards: it names only scratch things, and refuses anything of production's."""

import unittest
from pathlib import Path
from unittest import mock

from election_pipeline.commands import rehearse

REVISION = "a" * 40


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.home = Path("/srv/election-pipeline/rehearsal")
        self.live = {"POSTGRES_DB": "election_pipeline", "DATA_DIR": "/srv/election-pipeline/data"}

    def scratch(self, **changes):
        work = self.home / REVISION[:12]
        scratch = {
            "POSTGRES_DB": f"election_rehearsal_{REVISION[:12]}",
            "DATA_DIR": str(work / "data"),
        }
        settings = {
            "CATALOG_FILE": str(work / "state/catalog.json"),
            "CONTROL_STATE_DIR": str(work / "state"),
            "BACKUP_DIR": str(work / "backups"),
        }
        for key, value in changes.items():
            (scratch if key in scratch else settings)[key] = value
        return settings, scratch

    def check(self, **changes):
        settings, scratch = self.scratch(**changes)
        with mock.patch.object(rehearse, "HOME", self.home):
            rehearse.check_scratch(settings, scratch, self.live)

    def test_names_come_from_the_revision(self):
        found = rehearse.names(REVISION)
        self.assertEqual(found["database"], "election_rehearsal_aaaaaaaaaaaa")
        self.assertEqual(found["work"], self.home / "aaaaaaaaaaaa")
        with self.assertRaises(ValueError):
            rehearse.names("main")

    def test_a_scratch_copy_passes(self):
        self.check()

    def test_production_s_database_is_refused(self):
        with self.assertRaises(ValueError):
            self.check(POSTGRES_DB="election_pipeline")

    def test_a_database_that_is_not_a_rehearsal_one_is_refused(self):
        with self.assertRaises(ValueError):
            self.check(POSTGRES_DB="election_other")

    def test_production_s_data_directory_is_refused(self):
        with self.assertRaises(ValueError):
            self.check(DATA_DIR="/srv/election-pipeline/data")

    def test_production_s_catalog_is_refused(self):
        with self.assertRaises(ValueError):
            self.check(CATALOG_FILE="/var/lib/election-pipeline-deployment/catalog.json")


if __name__ == "__main__":
    unittest.main()
