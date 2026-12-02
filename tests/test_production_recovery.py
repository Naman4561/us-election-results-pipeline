"""Production backup integrity and restore routing tests."""

import importlib.util
import io
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from election_pipeline import recovery
from election_pipeline.storage import atomic_json, file_hash

ROOT = Path(__file__).resolve().parents[1]
job = importlib.import_module("election_pipeline.commands.production_recovery")


class ProductionRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

        self.bundle = self.root / ("backup_" + "a" * 32)
        self.bundle.mkdir()
        dump = self.bundle / "database.dump"
        dump.write_bytes(b"synthetic database archive\x00\xff")

        atomic_json(
            self.bundle / "manifest.json",
            {
                "schema_version": 1,
                "database_inventory": {"ops.sources": {"rows": 1, "sha256": "fixture"}},
                "files": {
                    "database.dump": {
                        "bytes": dump.stat().st_size,
                        "sha256": file_hash(dump),
                    }
                },
            },
        )

        self.project = self.root / "project"
        self.project.mkdir()
        for name in ("Dockerfile", "compose.production.yml", "README.md"):
            (self.project / name).write_text("fixture\n")

        with (
            patch.object(job, "ROOT", self.project),
            patch.object(
                job.subprocess,
                "check_output",
                return_value="abcdef1234567\n",
            ),
        ):
            self.archive, self.receipt = job.pack_bundle(self.bundle, "deployed-commit")

    def test_round_trip_preserves_data_and_deployed_identity(self):
        destination = self.root / "download"
        job.unpack_bundle(self.archive, destination, self.receipt)
        manifest = recovery.verify_bundle(destination)
        self.assertEqual(
            manifest["deployment"]["release_revision"],
            "deployed-commit",
        )
        self.assertEqual(
            (destination / "database.dump").read_bytes(),
            b"synthetic database archive\x00\xff",
        )
        self.assertIn("Dockerfile", manifest["files"])

    def test_corrupt_download_is_rejected_before_extraction(self):
        self.archive.write_bytes(b"corrupt")
        destination = self.root / "download"
        with self.assertRaisesRegex(ValueError, "completion record"):
            job.unpack_bundle(self.archive, destination, self.receipt)
        self.assertFalse(destination.exists())

    def test_a_receipt_naming_another_backup_is_refused(self):
        receipt = {**self.receipt, "backup_id": "../escape"}
        with self.assertRaisesRegex(ValueError, "completion record"):
            job.unpack_bundle(self.archive, self.root / "download", receipt)

    def test_a_directory_or_a_link_in_the_archive_is_refused(self):
        link = zipfile.ZipInfo("link")
        link.external_attr = 0o120777 << 16
        folder = zipfile.ZipInfo("folder/")
        for name, info, data in (("link", link, b"target"), ("folder", folder, b"")):
            with self.subTest(name):
                archive = self.root / f"{name}.zip"
                with zipfile.ZipFile(archive, "w") as zipped:
                    zipped.writestr(info, data)
                receipt = {
                    **self.receipt,
                    "bytes": archive.stat().st_size,
                    "sha256": file_hash(archive),
                    "expanded_bytes": len(data),
                }
                with self.assertRaisesRegex(ValueError, "regular files"):
                    job.unpack_bundle(archive, self.root / f"download-{name}", receipt)

    def check_restore_report(self, backup_env, error):
        """The report main prints when the first download fails with `error`."""
        prod_file = self.root / "production.env"
        prod_file.write_text(
            "POSTGRES_DB=elections\nPOSTGRES_USER=admin\nPOSTGRES_PASSWORD=hunter2\n"
            "PIPELINE_DB_USER=w\nDASHBOARD_DB_USER=r\n" + f"DATA_DIR={self.root / 'live'}\n"
        )
        config_file = self.root / "backup.env"
        config_file.write_text(backup_env)
        arguments = [
            "production_recovery.py",
            "check-restore",
            "--backup-id",
            self.bundle.name,
            "--env-file",
            str(prod_file),
            "--backup-env-file",
            str(config_file),
            "--destination",
            str(self.root / "work"),
        ]
        with (
            patch.object(sys, "argv", arguments),
            patch.object(job, "aws_copy", side_effect=RuntimeError(error)),
            patch.object(job.os, "umask"),
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(job.main(), 1)
        return output.getvalue()

    def test_a_missing_bucket_or_a_bad_prefix_stops_the_job_before_any_download(self):
        bucket = "BACKUP_BUCKET=private-bucket\n"
        cases = {
            "no bucket": ("BACKUP_PREFIX=election-pipeline\n", False),
            "leading dash": (bucket + "BACKUP_PREFIX=-bad\n", False),
            "parent folder": (bucket + "BACKUP_PREFIX=../x\n", False),
            "a prefix starting with a digit": (bucket + "BACKUP_PREFIX=9valid/ok_1\n", True),
        }
        for name, (backup_env, accepted) in cases.items():
            with self.subTest(name):
                report = json.loads(self.check_restore_report(backup_env, "download stopped"))
                self.assertEqual(report["outcome"], "failed")
                self.assertEqual(report["error"] == "download stopped", accepted, report["error"])

    def test_the_report_hides_the_bucket_and_passwords_and_nothing_else(self):
        text = self.check_restore_report(
            "BACKUP_BUCKET=private-bucket\n", "no route to private-bucket for hunter2 on elections"
        )
        self.assertNotIn("private-bucket", text)
        self.assertNotIn("hunter2", text)
        self.assertIn("elections", text)  # a database name is not a password

    def test_traversal_is_rejected_with_matching_outer_checksum(self):
        with zipfile.ZipFile(self.archive, "w") as zipped:
            zipped.writestr("../escaped.txt", b"bad")

        receipt = {
            **self.receipt,
            "bytes": self.archive.stat().st_size,
            "sha256": file_hash(self.archive),
            "expanded_bytes": 3,
        }
        with self.assertRaises(ValueError):
            job.unpack_bundle(self.archive, self.root / "download", receipt)
        self.assertFalse((self.root / "escaped.txt").exists())

    def test_failed_upload_cannot_publish_completion_record(self):
        config = {
            "BACKUP_BUCKET": "private-bucket",
            "BACKUP_PREFIX": "election-pipeline",
        }
        with patch.object(
            job,
            "aws_copy",
            side_effect=RuntimeError("upload failed"),
        ) as copy:
            with self.assertRaises(RuntimeError):
                job.upload_bundle(
                    config,
                    self.bundle,
                    self.archive,
                    self.receipt,
                )

        self.assertEqual(copy.call_count, 1)
        self.assertTrue(copy.call_args.args[-1].endswith("bundle.zip"))

    def test_restore_downloads_fresh_copy_without_printing_bucket(self):
        prod_file = self.root / "production.env"
        prod_file.write_text(
            "POSTGRES_DB=elections\n"
            "POSTGRES_USER=admin\n"
            "POSTGRES_PASSWORD=secret\n"
            "PIPELINE_DB_USER=pipeline_writer\n"
            "DASHBOARD_DB_USER=dashboard_reader\n"
            f"DATA_DIR={self.root / 'live'}\n"
        )
        config_file = self.root / "backup.env"
        config_file.write_text("BACKUP_BUCKET=private-bucket\n")
        receipt_path = self.root / "receipt.json"
        atomic_json(receipt_path, self.receipt)

        def copy(config, source, destination):
            self.assertTrue(source.startswith("s3://private-bucket/election-pipeline/rolling/"))
            original = receipt_path if source.endswith("complete.json") else self.archive
            Path(destination).write_bytes(original.read_bytes())

        arguments = [
            "production_recovery.py",
            "check-restore",
            "--backup-id",
            self.bundle.name,
            "--env-file",
            str(prod_file),
            "--backup-env-file",
            str(config_file),
            "--destination",
            str(self.root / "work"),
        ]
        for passed in (True, False):
            with self.subTest(passed=passed):
                report = self.root / "live/recovery_checks/restore.json"

                def restore_check(root, db, restored_bundle, service, **kwargs):
                    self.assertNotEqual(restored_bundle, self.bundle)
                    self.assertEqual(
                        (restored_bundle / "database.dump").read_bytes(),
                        b"synthetic database archive\x00\xff",
                    )
                    self.assertEqual(kwargs["writer_role"], "pipeline_writer")
                    self.assertEqual(kwargs["report_dir"], report.parent)
                    result = {
                        "outcome": "passed" if passed else "failed",
                        "temporary_database_removed": True,
                        "report_path": str(report),
                    }
                    atomic_json(report, result)
                    return result

                with (
                    patch.object(sys, "argv", arguments),
                    patch.object(job, "aws_copy", side_effect=copy) as download,
                    patch.object(job, "check_restore", side_effect=restore_check) as restore,
                    patch.object(job.os, "umask"),
                    redirect_stdout(io.StringIO()) as output,
                ):
                    self.assertEqual(job.main(), 0 if passed else 1)

                self.assertEqual(download.call_count, 2)
                self.assertEqual(restore.call_args.args[2].parent.exists(), not passed)
                self.assertTrue(report.exists())
                self.assertTrue(self.bundle.exists())
                self.assertNotIn("private-bucket", output.getvalue())
                self.assertEqual(
                    json.loads(output.getvalue()).get("restore_work_removed"),
                    True if passed else None,
                )

    def test_a_restore_check_without_an_id_checks_the_newest_uploaded_backup(self):
        work = self.root / "work"
        work.mkdir(exist_ok=True)
        arguments = ["production_recovery.py", "check-restore", "--destination", str(work)]
        with patch.object(sys, "argv", arguments), patch.object(job.os, "umask"):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                job.main()  # no uploaded backup to check
            atomic_json(work / "latest-backup.json", {"outcome": "failed", "backup_id": "x"})
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                job.main()
            atomic_json(
                work / "latest-backup.json", {"outcome": "uploaded", "backup_id": self.bundle.name}
            )
            with patch.object(job, "dotenv_values", side_effect=RuntimeError("past the id")):
                with self.assertRaisesRegex(RuntimeError, "past the id"):
                    job.main()

    def test_a_restore_check_is_due_only_once_a_backup_holds_a_promoted_state(self):
        from test_deployment import GA, fixture

        from election_pipeline.deployment import catalog

        work, path = self.root / "work", self.root / "catalog.json"
        work.mkdir(exist_ok=True)
        value = fixture(self.root)
        value["sources"][GA].update(
            publication_id="publication-ga", published_at="2026-11-11T12:00:00+00:00"
        )
        catalog.write(path, value)

        def due():
            return job.awaiting_restore(path, work)

        self.assertEqual(due(), [])  # no uploaded backup yet
        backup = {"outcome": "uploaded", "backup_id": self.bundle.name}
        atomic_json(
            work / "latest-backup.json", {**backup, "finished_at": "2026-11-11T11:00:00+00:00"}
        )
        self.assertEqual(due(), [])  # that backup predates the publication
        atomic_json(
            work / "latest-backup.json", {**backup, "finished_at": "2026-11-11T13:00:00+00:00"}
        )
        self.assertEqual(due(), [GA])
        atomic_json(
            work / "latest-check-restore.json",
            {"outcome": "passed", "current_publications": {GA: "publication-ga"}},
        )
        self.assertEqual(due(), [])  # already verified
        arguments = [
            "production_recovery.py",
            "check-restore",
            "--if-awaiting",
            "--catalog-file",
            str(path),
            "--destination",
            str(work),
        ]
        with (
            patch.object(sys, "argv", arguments),
            patch.object(job.os, "umask"),
            patch.object(job, "dotenv_values") as configuration,
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(job.main(), 0)
        self.assertIn("not_needed", output.getvalue())
        configuration.assert_not_called()  # nothing restored, nothing read

    def test_a_backup_is_skipped_only_while_nothing_it_keeps_has_changed(self):
        data, catalog_file = self.root / "data", self.root / "catalog.json"
        for relative in ("raw/MS/a.zip", "publications/p.json", "runs/MS/latest.json"):
            (data / relative).parent.mkdir(parents=True, exist_ok=True)
            (data / relative).write_text("x", encoding="utf-8")
        catalog_file.write_text('{"generation": 1}', encoding="utf-8")
        rows = {"snapshots": [{"n": 5, "last": 9}]}
        conn = MagicMock()
        conn.execute.side_effect = lambda query: MagicMock(
            fetchall=lambda: rows["snapshots"] if "ops.snapshots" in query else []
        )

        def current():
            listed = {d: recovery.listing(data / d) for d in recovery.DATA_DIRECTORIES}
            return job.fingerprint(conn, listed, catalog_file)

        first = current()
        # Poll logs change on every poll; they are not what a backup is for.
        (data / "runs/MS/latest.json").write_text("newer run", encoding="utf-8")
        (data / "state").mkdir()
        (data / "state/ms.json").write_text("checked again", encoding="utf-8")
        self.assertEqual(current(), first)
        # A new raw snapshot, publication change, database snapshot or deployment does.
        for change in (
            lambda: (data / "raw/MS/b.zip").write_text("y", encoding="utf-8"),
            lambda: (data / "publications/p.json").write_text("changed", encoding="utf-8"),
            lambda: rows.update(snapshots=[{"n": 6, "last": 10}]),
            lambda: catalog_file.write_text('{"generation": 2}', encoding="utf-8"),
        ):
            before = current()
            change()
            self.assertNotEqual(current(), before)

        work = self.root / "work"
        work.mkdir()
        now = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
        fingerprint = current()

        def last(**changes):
            record = {
                "outcome": "uploaded",
                "backup_id": self.bundle.name,
                "fingerprint": fingerprint,
                "finished_at": (now - timedelta(hours=6)).isoformat(),
                **changes,
            }
            atomic_json(work / "latest-backup.json", record)
            return job.unchanged_since(work, fingerprint, now)

        self.assertEqual(last()["backup_id"], self.bundle.name)
        self.assertIsNone(last(fingerprint="0" * 64))  # something new
        self.assertIsNone(last(outcome="failed"))
        self.assertIsNone(last(finished_at=(now - timedelta(hours=24)).isoformat()))  # daily
        self.assertIsNone(last(fingerprint=None))  # a backup from before fingerprints
        (work / "latest-backup.json").unlink()
        self.assertIsNone(job.unchanged_since(work, fingerprint, now))

    def test_restore_uses_production_compose_and_writer_ownership(self):
        conn = MagicMock()
        conn.__enter__.return_value = conn

        def execute(query, parameters=None):
            result = MagicMock()
            if isinstance(query, str) and "pg_get_userbyid" in query:
                result.fetchone.return_value = {"owner": "pipeline_writer"}
            else:
                result.fetchone.return_value = {"ok": False}
            result.fetchall.return_value = []
            return result

        conn.execute.side_effect = execute
        db = {
            "dbname": "live_elections",
            "user": "admin",
            "password": "secret",
        }
        compose = (
            "--env-file",
            "/private/production.env",
            "--file",
            "/app/compose.production.yml",
        )
        manifest = json.loads((self.bundle / "manifest.json").read_text())

        with (
            patch.object(recovery, "connect", return_value=conn),
            patch.object(
                recovery,
                "inventory",
                return_value=manifest["database_inventory"],
            ),
            patch.object(recovery, "docker_command") as transport,
        ):
            result = recovery.check_restore(
                self.root,
                db,
                self.bundle,
                "db",
                compose_args=compose,
                writer_role="pipeline_writer",
                reader_role="dashboard_reader",
            )

        self.assertEqual(result["outcome"], "passed", result)
        self.assertNotEqual(
            transport.call_args.args[2]["dbname"],
            "live_elections",
        )
        self.assertIn(
            "--role=pipeline_writer",
            transport.call_args.args[4],
        )
        self.assertEqual(
            transport.call_args.kwargs["compose_args"],
            compose,
        )
        self.assertTrue(result["temporary_database_removed"])
        self.assertTrue(result["writer_permissions_verified"])

    def test_local_marker_requires_both_remote_uploads(self):
        config = {
            "BACKUP_BUCKET": "private-bucket",
            "BACKUP_PREFIX": "election-pipeline",
        }
        marker = self.bundle / "uploaded.json"

        failures = (
            [RuntimeError("archive failed")],
            [None, RuntimeError("receipt failed")],
        )
        for responses in failures:
            with patch.object(job, "aws_copy", side_effect=responses):
                with self.assertRaises(RuntimeError):
                    job.upload_bundle(
                        config,
                        self.bundle,
                        self.archive,
                        self.receipt,
                    )
            self.assertFalse(marker.exists())

        with patch.object(job, "aws_copy", return_value=None):
            job.upload_bundle(
                config,
                self.bundle,
                self.archive,
                self.receipt,
            )

        self.assertEqual(
            json.loads(marker.read_text()),
            self.receipt,
        )

    def test_uploaded_bundle_keeps_only_its_restorable_archive(self):
        with self.assertRaises(FileNotFoundError):
            job.trim_uploaded_bundle(self.bundle)
        self.assertTrue((self.bundle / "database.dump").exists())

        (self.bundle / "data/raw").mkdir(parents=True)
        (self.bundle / "data/raw/feed.zip").write_bytes(b"x" * 10)
        config = {"BACKUP_BUCKET": "private-bucket", "BACKUP_PREFIX": "election-pipeline"}
        with patch.object(job, "aws_copy", return_value=None):
            job.upload_bundle(config, self.bundle, self.archive, self.receipt)

        self.assertGreaterEqual(job.trim_uploaded_bundle(self.bundle), 10)
        self.assertEqual(
            {entry.name for entry in self.bundle.iterdir()},
            {"bundle.zip", "manifest.json", "upload.json", "uploaded.json"},
        )
        destination = self.root / "download"
        job.unpack_bundle(self.bundle / "bundle.zip", destination, self.receipt)
        self.assertEqual(
            (destination / "database.dump").read_bytes(),
            b"synthetic database archive\x00\xff",
        )


class PackTests(unittest.TestCase):
    """Write-once files are uploaded once, in packs, and restored from them."""

    CONFIG = {"BACKUP_BUCKET": "private-bucket", "BACKUP_PREFIX": "election-pipeline"}

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data, self.packs = self.root / "data", self.root / "packs"
        manifest = None
        # One backup with a raw archive, then three that each add one run report.
        for number, files in enumerate(
            (["raw/XX/a.zip", "runs/one.json"], ["runs/two.json"], ["runs/three.json"]), 1
        ):
            for name in files:
                (self.data / name).parent.mkdir(parents=True, exist_ok=True)
                (self.data / name).write_text(name)
            listed = {d: recovery.listing(self.data / d) for d in ("raw", "runs")}
            data, packs = recovery.pack_files(
                self.data, listed, self.packs, f"backup_{number}", manifest
            )
            manifest = {"schema_version": 2, "data": data, "packs": packs}
        for number, name in enumerate(sorted(manifest["packs"])):
            manifest["packs"][name]["created_at"] = f"2026-11-1{number}T00:00:00Z"
        self.manifest = manifest

    def download(self, config, source, destination):
        self.assertTrue(source.startswith("s3://private-bucket/election-pipeline/objects/packs/"))
        shutil.copy(self.packs / source.rsplit("/", 1)[1], destination)

    def fetch(self, remote=None, **options):
        work = self.root / ("work-" + str(len(list(self.root.glob("work-*")))))
        work.mkdir()
        sizes = {n: (self.packs / n).stat().st_size for n in self.manifest["packs"]}
        with (
            patch.object(job, "remote_packs", return_value=sizes if remote is None else remote),
            patch.object(job, "aws_copy", side_effect=self.download) as copy,
        ):
            return job.fetch_packs(self.CONFIG, self.manifest, work, **options), work, copy

    def test_each_backup_packs_only_its_new_files(self):
        self.assertEqual(
            sorted(self.manifest["packs"]),
            ["backup_1-files.zip", "backup_1-raw.zip", "backup_2-files.zip", "backup_3-files.zip"],
        )
        self.assertEqual(self.manifest["data"]["runs/one.json"]["pack"], "backup_1-files.zip")

    def test_check_extracts_every_raw_archive_and_samples_the_newest_other_pack(self):
        result, work, copy = self.fetch()
        verified = result["packs_verified"]
        self.assertEqual(verified["backup_1-raw.zip"], 1)
        self.assertIn("backup_3-files.zip", verified)
        self.assertEqual(len(verified), 3)
        self.assertEqual((work / "bundle/data/raw/XX/a.zip").read_text(), "raw/XX/a.zip")
        self.assertEqual(copy.call_count, 3)
        self.assertEqual(list((work / "packs").iterdir()), [])

    def test_a_pack_missing_from_s3_fails_before_any_download(self):
        sizes = {n: (self.packs / n).stat().st_size for n in self.manifest["packs"]}
        for remote in ({**sizes, "backup_2-files.zip": 1}, {k: sizes[k] for k in list(sizes)[1:]}):
            with self.assertRaisesRegex(ValueError, "missing from S3"):
                _, _, copy = self.fetch(remote)

    def test_packs_upload_before_the_bundle_that_names_them(self):
        bundle = self.root / ("backup_" + "b" * 32)
        (bundle / "packs").mkdir(parents=True)
        (bundle / "packs/one.zip").write_bytes(b"pack")
        with patch.object(job, "aws_copy") as copy:
            job.upload_packs(self.CONFIG, bundle, ["one.zip"])
        self.assertEqual(
            copy.call_args.args[1:],
            (bundle / "packs/one.zip", job.packs_location(self.CONFIG) + "one.zip"),
        )

    def test_the_next_backup_builds_on_the_newest_uploaded_one(self):
        destination = self.root / "backups"
        for letter, created in (("a", "2026-11-10T06"), ("c", "2026-11-10T12")):
            bundle = destination / ("backup_" + letter * 32)
            bundle.mkdir(parents=True)
            atomic_json(bundle / "manifest.json", {"schema_version": 2, "id": letter})
            atomic_json(bundle / "uploaded.json", {"created_at": created})
        unfinished = destination / ("backup_" + "d" * 32)
        unfinished.mkdir()
        atomic_json(unfinished / "manifest.json", {"schema_version": 2, "id": "d"})
        self.assertEqual(job.previous_manifest(destination)["id"], "c")
        self.assertIsNone(job.previous_manifest(self.root / "data/raw"))


class RemoteRetentionTests(unittest.TestCase):
    """Backups outside the newest five are tagged for the 3-day lifecycle rule."""

    CONFIG = {
        "AWS_PROFILE": "election-backup",
        "AWS_DEFAULT_REGION": "us-east-2",
        "BACKUP_BUCKET": "private-bucket",
        "BACKUP_PREFIX": "election-pipeline",
    }
    NOW = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name) / "s3-retention.json"

    def listing(self, completed, abandoned=()):
        """Backups uploaded hours_ago; abandoned ones lack a completion record."""
        contents = []
        for number, hours_ago in [*completed, *abandoned]:
            backup_id = f"backup_{number:032x}"
            stamp = (self.NOW - timedelta(hours=hours_ago)).isoformat().replace("+00:00", "Z")
            names = ["bundle.zip"] + (["complete.json"] if (number, hours_ago) in completed else [])
            for name in names:
                key = f"election-pipeline/rolling/{backup_id}/{name}"
                contents.append({"Key": key, "LastModified": stamp})
        contents.append(
            {
                "Key": "election-pipeline/rolling/not-a-backup/x",
                "LastModified": "2026-11-01T00:00:00Z",
            }
        )
        return {"Contents": contents}

    def run_retention(self, listing, current):
        tagged = []

        def s3api(config, operation, *arguments):
            if operation == "list-objects-v2":
                return listing
            tagged.append(arguments[arguments.index("--key") + 1])
            self.assertIn("TagSet=[{Key=retention,Value=expire}]", arguments)
            return {}

        with patch.object(job, "aws_s3api", side_effect=s3api):
            result = job.mark_expired_backups(
                self.CONFIG, self.state, f"backup_{current:032x}", now=self.NOW
            )
        return result, tagged

    def test_newest_five_are_kept_and_older_backups_are_tagged(self):
        # Eight complete backups six hours apart; number 8 was just uploaded.
        completed = [(n, (8 - n) * 6) for n in range(1, 9)]
        result, tagged = self.run_retention(self.listing(completed), 8)
        self.assertEqual(result["kept"], [f"backup_{n:032x}" for n in (8, 7, 6, 5, 4)])
        self.assertEqual(result["newly_marked"], [f"backup_{n:032x}" for n in (1, 2, 3)])
        self.assertEqual(len(tagged), 6)  # bundle.zip and complete.json of each
        self.assertFalse(any(f"backup_{n:032x}" in key for n in (4, 5, 6, 7, 8) for key in tagged))

    def test_abandoned_uploads_are_tagged_only_after_a_day(self):
        listing = self.listing([(1, 0)], abandoned=[(2, 30), (3, 2)])
        result, tagged = self.run_retention(listing, 1)
        self.assertEqual(result["newly_marked"], [f"backup_{2:032x}"])
        self.assertEqual(tagged, [f"election-pipeline/rolling/backup_{2:032x}/bundle.zip"])

    def test_missing_current_upload_stops_before_tagging(self):
        completed = [(n, (8 - n) * 6) for n in range(1, 9)]
        with self.assertRaises(ValueError):
            self.run_retention(self.listing(completed), 99)
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
