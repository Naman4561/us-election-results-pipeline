"""Making a release current: when it moves, what it reuses, how old ones are pruned."""

import json
import os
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

from election_pipeline.deployment import (
    catalog,
    containers,
    production,
    release_checks,
    releases,
    worker,
)


class ReleaseTests(DeploymentCase):
    @unittest.skipIf(os.name == "nt", "Linux host catalog lock and symlinks")
    def test_release_moves_only_after_every_enabled_source_validates_under_the_new_image(self):
        validated = []

        def check(image, name, status, prod, config, *, mode=None):
            validated.append((image, name, mode))
            return {"source_id": name, "outcome": "validated"}

        with (
            patch.object(releases, "describe", return_value=self.staged()),
            patch.object(releases, "connect", MagicMock()),
            patch.object(releases, "migrate", return_value=["024_shared_results.sql"]),
            patch.object(worker, "run_one", side_effect=check),
            patch.object(production, "require_no_backup"),
            patch.object(releases, "prune_releases", side_effect=RuntimeError("docker down")),
        ):
            result = releases.release(self.path, self.root, NEW_IMAGE, self.prod, self.config)
        self.assertEqual(result["outcome"], "released")
        self.assertEqual(result["prune_error"], "docker down")  # reported, release stands
        self.assertEqual(
            sorted(validated), [(NEW_IMAGE, KY, "check-only"), (NEW_IMAGE, NC, "check-only")]
        )
        value = catalog.read(self.path)
        self.assertEqual(value["release"]["revision"], NEW_REVISION)
        self.assertEqual(value["previous_release"]["revision"], REVISION)
        self.assertEqual(Path(self.config["CURRENT_RELEASE"]).resolve(), self.root.resolve())

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_a_source_failing_validation_keeps_the_current_release(self):
        before = self.path.read_bytes()
        with (
            patch.object(releases, "describe", return_value=self.staged()),
            patch.object(releases, "connect", MagicMock()),
            patch.object(releases, "migrate", return_value=[]),
            patch.object(
                worker,
                "run_one",
                side_effect=lambda image, name, *a, **k: {
                    "source_id": name,
                    "outcome": "failed" if name == KY else "validated",
                    "error": "writer-secret parse failed",
                },
            ),
        ):
            with self.assertRaisesRegex(ValueError, "ky_2026_general") as caught:
                releases.release(self.path, self.root, NEW_IMAGE, self.prod, self.config)
        self.assertNotIn("writer-secret", str(caught.exception))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(Path(self.config["CURRENT_RELEASE"]).exists())

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock and symlinks")
    def test_a_release_reuses_passed_checks_with_unchanged_keys(self):
        checked, keys = [], {NC: "n" * 64, KY: "k" * 64}
        current, proven = {NC: "a" * 64, KY: "a" * 64}, set()

        def check(image, name, *a, **k):
            checked.append(name)
            return {"source_id": name, "outcome": "failed" if name in failing else "validated"}

        def release(**options):
            checked.clear()
            catalog.write(self.path, self.value)
            with (
                patch.object(releases, "describe", return_value=self.staged()),
                patch.object(releases, "connect", MagicMock()),
                patch.object(releases, "migrate", return_value=[]),
                patch.object(release_checks, "check_keys", return_value=dict(keys)),
                patch.object(
                    release_checks,
                    "snapshots",
                    side_effect=lambda prod, names, value: {n: current[n] for n in names},
                ),
                patch.object(release_checks, "published", side_effect=lambda *a: set(proven)),
                patch.object(worker, "run_one", side_effect=check),
                patch.object(production, "require_no_backup"),
                patch.object(releases, "prune_releases", return_value={}),
            ):
                return releases.release(
                    self.path, self.root, NEW_IMAGE, self.prod, self.config, **options
                )

        failing = {KY}
        with self.assertRaisesRegex(ValueError, "ky_2026_general"):
            release()
        self.assertEqual(sorted(checked), [KY, NC])
        # NC's pass stands although that release failed; KY is checked again.
        failing = set()
        self.assertEqual(release()["sources_reused"], [NC])
        self.assertEqual(checked, [KY])
        # With nothing changed, one source is still checked.
        self.assertEqual(len(release()["sources_reused"]), 1)
        self.assertEqual(len(checked), 1)
        # A new snapshot is checked unless the worker published it under a live release
        # with the same key.
        current[NC] = "b" * 64
        self.assertEqual(release()["sources_validated"], [NC])
        current[NC], proven = "c" * 64, {NC}
        keys[KY] = "x" * 64
        result = release()
        self.assertEqual((result["sources_validated"], result["sources_reused"]), ([KY], [NC]))
        # Not when the code that would check it changed.
        current[NC], keys[NC] = "d" * 64, "y" * 64
        result = release()
        self.assertEqual((result["sources_validated"], result["sources_reused"]), ([NC], [KY]))
        self.assertEqual(sorted(release(check_all=True)["sources_validated"]), [KY, NC])
        # A version 1 pass, whose key covered its snapshot, is checked once more.
        ledger = Path(self.config["CONTROL_STATE_DIR"]) / release_checks.CHECK_LEDGER
        ledger.write_text(json.dumps({"schema_version": 1, "passed": dict(keys)}), encoding="utf-8")
        self.assertEqual(sorted(release()["sources_validated"]), [KY, NC])
        # A source without a key (no snapshot, or none computed) is always checked.
        keys.clear()
        self.assertEqual(sorted(release()["sources_validated"]), [KY, NC])

    @unittest.skipIf(os.name == "nt", "Linux release symlink")
    def test_pruning_keeps_the_releases_dashboards_and_environments_still_needed(self):
        release_dir, environments = self.root / "releases", self.root / "venvs"
        revisions = {letter: letter * 40 for letter in "abcdefg"}
        for age, letter in enumerate("gfedcba"):  # a is the oldest, g the newest
            folder = release_dir / revisions[letter]
            (folder / ".venv/lib/python3.12/site-packages").mkdir(parents=True)
            os.utime(folder, (2000 - age, 2000 - age))
        (release_dir / "current").symlink_to(release_dir / revisions["g"])
        for key in ("1" * 16, "2" * 16, "3" * 16):
            (environments / key).mkdir(parents=True)
        os.utime(environments / ("1" * 16), (0, 0))
        os.utime(environments / ("2" * 16), (0, 0))
        packages = release_dir / revisions["g"] / ".venv/lib/python3.12/site-packages"
        (packages / "election-dependencies.pth").write_text(
            f'import site; site.addsitedir("{environments}/{"2" * 16}/lib/python3.12/x")\n'
        )
        value = {
            "release": {"revision": revisions["g"]},
            "previous_release": {"revision": revisions["f"]},
        }
        commands = []

        def command(args, **kwargs):
            commands.append(args)
            if args[:2] == ["docker", "ps"]:
                return "container-1"
            if args[:2] == ["docker", "inspect"]:
                return "sha256:image-a"  # the previous dashboard runs the oldest release
            if args[:2] == ["docker", "images"]:
                return "\n".join(f"{r} sha256:image-{k}" for k, r in revisions.items())
            return ""

        config = {
            "CURRENT_RELEASE": str(release_dir / "current"),
            "HOST_ENVIRONMENTS": str(environments),
        }
        with patch.object(containers, "command", side_effect=command):
            removed = releases.prune_releases(config, value)
        # Current g, previous f, a (in use) and the two newest others e and d are kept.
        self.assertEqual(sorted(removed["releases"]), [revisions["b"], revisions["c"]])
        self.assertEqual(
            sorted(p.name for p in release_dir.iterdir()),
            sorted(["current", *(revisions[k] for k in "adefg")]),
        )
        self.assertEqual(sorted(removed["images"]), [revisions["b"], revisions["c"]])
        # Environment 2 is named by a kept release; 3 changed within the hour.
        self.assertEqual(removed["environments"], ["1" * 16])
        self.assertIn(
            ["docker", "builder", "prune", "-f", "--max-used-space", str(4 * 1024**3)], commands
        )
        # A current release that would not be kept stops pruning before anything goes.
        (release_dir / "current").unlink()
        (release_dir / "current").symlink_to(release_dir / revisions["d"])
        with (
            patch.object(containers, "command", side_effect=command),
            self.assertRaisesRegex(ValueError, "current release"),
        ):
            releases.prune_releases(config, {"release": {"revision": revisions["g"]}})
        self.assertTrue((release_dir / revisions["d"]).is_dir())
        # Folders that hold or sit inside the data or backups are never pruned.
        for guarded in (release_dir, release_dir / revisions["a"], self.root):
            with (
                patch.object(containers, "command", side_effect=command) as calls,
                self.assertRaisesRegex(ValueError, "Refusing to prune"),
            ):
                releases.prune_releases(config, value, keep_out=[guarded.resolve()])
            calls.assert_not_called()
        self.assertEqual(
            releases.protected({"DATA_DIR": "/srv/d"}, {"BACKUP_DIR": "/srv/b"}),
            [Path("/srv/d").resolve(), Path("/srv/b").resolve()],
        )

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock and symlinks")
    def test_rollback_swaps_back_to_the_previous_release(self):
        self.value["previous_release"] = self.staged()
        self.save()
        with patch.object(production, "require_no_backup"):
            self.assertEqual(
                releases.rollback_release(self.path, self.config)["revision"], NEW_REVISION
            )
            value = catalog.read(self.path)
            self.assertEqual(value["previous_release"]["revision"], REVISION)
            value["previous_release"] = None
            catalog.write(self.path, value)
            with self.assertRaisesRegex(ValueError, "No previous release"):
                releases.rollback_release(self.path, self.config)


if __name__ == "__main__":
    unittest.main()
