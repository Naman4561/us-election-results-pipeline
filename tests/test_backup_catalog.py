"""A backup holds the catalog and both releases."""

import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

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

from election_pipeline import recovery


class BackupCatalogTests(DeploymentCase):
    def test_backup_records_the_catalog_and_both_releases(self):
        config = ROOT / "config"
        self.value["previous_release"] = self.staged()
        conn = MagicMock()
        conn.__enter__.return_value = conn

        def execute(statement, *args):
            if "pg_try_advisory_lock" in statement:
                return MagicMock(fetchone=lambda: {"ok": True})
            if "pg_export_snapshot" in statement:
                return MagicMock(fetchone=lambda: {"id": "snapshot"})
            return MagicMock(
                fetchall=lambda: [
                    {"schema_name": name} for name in ("ops", "landing", "serving", "ms", "nc")
                ]
                if "information_schema.schemata" in statement
                else []
            )

        conn.execute.side_effect = execute

        def dump(root, service, db, program, arguments, **kwargs):
            if program == "pg_dump":
                self.assertIn("--schema=landing", arguments)
                kwargs["stdout"].write(b"PGDMP")
            return ""

        def git(command, **kwargs):
            if "rev-parse" in command:
                return (REVISION if command[2] == str(self.root) else NEW_REVISION) + "\n"
            return ""

        with (
            patch.object(recovery, "connect", return_value=conn),
            patch.object(recovery, "inventory", return_value={}),
            patch.object(recovery, "docker_command", side_effect=dump),
            patch.object(recovery.subprocess, "check_output", side_effect=git),
        ):
            with self.assertRaisesRegex(ValueError, "Release checkout changed"):
                recovery.backup(
                    self.root,
                    self.root / "data",
                    config,
                    {"dbname": "elections", "user": "admin", "password": "secret"},
                    self.root / "backups",
                    "db",
                    catalog=self.value,
                )
            self.value["previous_release"] = None
            result = recovery.backup(
                self.root,
                self.root / "data",
                config,
                {"dbname": "elections", "user": "admin", "password": "secret"},
                self.root / "backups",
                "db",
                catalog=self.value,
            )
        manifest = recovery.verify_bundle(Path(result["backup_dir"]))
        self.assertIn("deployment-catalog.json", manifest["files"])
        self.assertEqual(list(manifest["collector_releases"]), [REVISION])


if __name__ == "__main__":
    unittest.main()
