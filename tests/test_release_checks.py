"""The check a release makes: what each source's check depends on, and what is checked."""

import json
import os
import shutil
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

from election_pipeline import publication
from election_pipeline.deployment import (
    catalog,
    release_checks,
    worker,
)
from election_pipeline.settings import load_config
from election_pipeline.workflow import NO_SNAPSHOT


class ReleaseCheckTests(DeploymentCase):
    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_release_checks_an_official_source_as_unofficial(self):
        self.value["sources"][NC]["status"] = "official"
        self.save()
        statuses = {}

        def run(image, name, status, prod, config, *, mode=None, extra=()):
            statuses[name] = (status, mode)
            return {"source_id": name, "outcome": "validated"}

        with patch.object(worker, "run_one", side_effect=run):
            failed = release_checks.check_sources(
                "image", catalog.read(self.path), self.prod, self.config
            )
        self.assertEqual(failed, {})
        self.assertEqual(statuses, {NC: ("unofficial", "check-only"), KY: ("test", "check-only")})

    def imported(self, name, digest="e" * 64, enabled=True):
        """``name`` as a manual source; with a digest, one whose import is published."""
        entry = self.value["sources"][name]
        entry.update(acquisition="manual", enabled=enabled, public=enabled)
        if digest:
            entry["manual_snapshot"] = {"sha256": digest, "publication_id": "f" * 32}
        self.save()

    def test_release_checks_each_published_manual_source_by_replaying_its_import(self):
        self.imported(KY)
        self.imported(GA, digest=None)  # configured for imports, nothing published yet
        self.imported(SC, enabled=False)
        calls = {}

        def run(image, name, status, prod, config, *, mode=None, extra=()):
            calls[name] = (mode, list(extra))
            return {"source_id": name, "outcome": "failed" if name == KY else "validated"}

        value = catalog.read(self.path)
        self.assertEqual(worker.collected(value), [NC])
        self.assertEqual(worker.checked(value), [KY, NC])
        with patch.object(worker, "run_one", side_effect=run):
            failed = release_checks.check_sources("image", value, self.prod, self.config)
        self.assertEqual(
            calls,
            {NC: ("check-only", []), KY: ("check-only", ["--replay-sha256", "e" * 64])},
        )
        # A manual source that no longer parses under the new image stops the release.
        self.assertEqual(failed, {KY: "failed"})
        self.assertEqual(release_checks.snapshots(self.prod, [KY], value), {KY: "e" * 64})

    def release_tree(self):
        """A release checkout of what a source check runs, with NC and KY snapshots."""
        tree = self.root / "release"
        ignore = shutil.ignore_patterns("__pycache__", "target", "logs")
        for entry in (*release_checks.CHECK_INPUTS, "config"):
            source, target = ROOT / entry, tree / entry
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, target, ignore=ignore)
            elif source.exists():
                shutil.copy2(source, target)
            else:
                # Run from inside the image, which has no Dockerfile of its own.
                target.write_text(f"stand-in for {entry}\n", encoding="utf-8")
        settings, sources = load_config(tree / "config")
        state = Path(self.prod["DATA_DIR"]) / "state"
        state.mkdir(parents=True)
        for name in (NC, KY):
            (state / f"{name}.json").write_text(
                json.dumps({"sha256": "a" * 64, "url": sources[name].url}), encoding="utf-8"
            )
        return tree

    def test_a_manual_source_is_keyed_by_its_published_import_alone(self):
        tree = self.release_tree()
        # An imported source has no collector state: its catalog entry names its snapshot.
        (Path(self.prod["DATA_DIR"]) / "state" / f"{KY}.json").unlink()
        self.imported(KY)
        before = release_checks.check_keys(tree, self.value, self.prod, [NC, KY])
        self.assertEqual(set(before), {NC, KY})
        parser = tree / "src/election_pipeline/parsers/ky.py"
        parser.write_text(parser.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
        after = release_checks.check_keys(tree, self.value, self.prod, [NC, KY])
        self.assertEqual((before[NC] == after[NC], before[KY] == after[KY]), (True, False))

    def test_a_source_never_collected_has_no_key_and_does_not_unkey_the_others(self):
        tree = self.release_tree()
        # An HTTP source moved from a hand import has no collector state until it is converted.
        (Path(self.prod["DATA_DIR"]) / "state" / f"{KY}.json").unlink()
        keys = release_checks.check_keys(tree, self.value, self.prod, [NC, KY])
        self.assertEqual(set(keys), {NC})

    def test_a_check_key_changes_only_with_what_that_source_check_runs(self):
        tree = self.release_tree()
        names = [NC, KY]

        def keys():
            return release_checks.check_keys(tree, self.value, self.prod, names)

        def changed(relative, edit=lambda text: text + "\n# changed\n"):
            path = tree / relative
            before = keys()
            path.write_text(edit(path.read_text(encoding="utf-8")), encoding="utf-8")
            after = keys()
            return {name for name in before if before[name] != after[name]}

        package = "src/election_pipeline/"
        election = "config/elections/2026-general/"
        tables, rosters = election + "tables/", election + "rosters/"
        self.assertEqual(changed(package + "parsers/ky.py"), {KY})
        self.assertEqual(changed(package + "parsers/nc.py"), {NC})
        # Another state's parser and data, the dashboard and the host-side tools: neither.
        self.assertEqual(changed(package + "parsers/ms.py"), set())
        self.assertEqual(changed(tables + "ms-counties.json", str.rstrip), set())
        # A roster is read by its own state's parse alone, a new one too.
        self.assertEqual(changed(rosters + "OK.json", str.rstrip), set())
        before = keys()
        roster = tree / rosters / "KY.json"
        roster.write_text('{"state": "KY", "races": {}}', encoding="utf-8")
        after = keys()
        self.assertEqual({n for n in before if before[n] != after[n]}, {KY})
        roster.unlink()
        self.assertEqual(changed(package + "dashboard/server.py"), set())
        self.assertEqual(changed(package + "dashboard/static/app.css"), set())
        self.assertEqual(changed(package + "dashboard/static/ms-map.json", str.rstrip), set())
        for host in (
            "activation",
            "catalog_edits",
            "county_imports",
            "lifecycle",
            "production",
            "release_checks",
            "releases",
            "reproduction",
            "worker",
        ):
            self.assertEqual(changed(package + f"deployment/{host}.py"), set(), host)
        # A collector neither state uses, and the local pipeline's tools the jobs never run.
        for unused in (
            "collectors/clarity.py",
            "collectors/county_files.py",
            "county_import.py",
            "cli.py",
        ):
            self.assertEqual(changed(package + unused), set(), unused)
        # Shared parsing, the database models and the image: both.
        self.assertEqual(changed(package + "parsers/results.py"), {NC, KY})
        # The packaged certificates are read by every source's collector.
        self.assertEqual(changed(package + "resources/florida-root.pem"), {NC, KY})
        # The election definition counts as far as it concerns each state: a state's own file
        # (or its durable facts) changes its key alone, another state's none. The registry's
        # code is shared: any change to it, a comment too, is a change for all.
        definition = "config/elections/2026-general/states/"
        self.assertEqual(changed(definition + "KY.toml"), {KY})
        self.assertEqual(changed(definition + "NC.toml"), {NC})
        self.assertEqual(changed(definition + "OK.toml"), set())
        self.assertEqual(changed(package + "states.py"), {NC, KY})
        self.assertEqual(
            changed(package + "states.py", lambda text: text + "\n\ndef helper():\n    return 1\n"),
            {NC, KY},
        )
        self.assertEqual(
            changed("config/states.toml", lambda text: text.replace('"Kentucky"', '"Kentucky!"')),
            {KY},
        )
        # The election's own file (collector limits, TLS exceptions) applies to every source.
        self.assertEqual(changed("config/elections/2026-general/election.toml"), {NC, KY})
        # So does what makes a publication: another state's definition republishes no other.
        registry = tree / definition / "KY.toml"

        def hashes():
            # Callers pass a resolved root, as the module's own path is (8.3 names differ).
            root = tree.resolve()
            return tuple(
                publication.project_hash(root, {"state": code, "dataset": "election_results"})
                for code in ("NC", "KY", "MS")
            )

        with patch.object(
            publication, "__file__", str(tree.resolve() / package / "publication.py")
        ):
            before = hashes()
            registry.write_text(registry.read_text(encoding="utf-8") + "\n# changed\n", "utf-8")
            after = hashes()
            self.assertEqual(before[0], after[0])
            self.assertNotEqual(before[1], after[1])
            self.assertEqual(before[2], after[2])
            # Mississippi's own models and tests republish Mississippi alone.
            for relative in (
                "tests/ms_county_status.sql",
                "models/unit_status/marts/unit_status.sql",
            ):
                path = tree / "dbt" / relative
                before = hashes()
                path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
                after = hashes()
                self.assertEqual([b == a for b, a in zip(before, after)], [True, True, False])
        self.assertEqual(changed("dbt/dbt_project.yml"), {NC, KY})
        self.assertEqual(changed("constraints.txt"), {NC, KY})
        # dbt files tagged for a build no checked source runs count for every source (dbt
        # parses the whole project); once a source runs that build, for it alone.
        ms_test = "dbt/tests/ms_county_status.sql"
        self.assertEqual(changed(ms_test), {NC, KY})
        settings, sources = load_config(tree / "config")
        (Path(self.prod["DATA_DIR"]) / "state" / f"{MS}.json").write_text(
            json.dumps({"sha256": "a" * 64, "url": sources[MS].url}), encoding="utf-8"
        )
        self.value["sources"][MS] = {**self.value["sources"][NC]}
        names.append(MS)
        self.assertEqual(changed(ms_test), {MS})
        self.assertEqual(changed("dbt/models/unit_status/staging/stg_unit_status.sql"), {MS})
        self.assertEqual(changed("dbt/tests/county_reconciliation.sql"), {NC, KY, MS})
        self.assertEqual(changed("dbt/models/results/marts/contest_results.sql"), {NC, KY, MS})
        self.assertEqual(changed("dbt/tests/demographics_release_completeness.sql"), {NC, KY, MS})
        names.remove(MS)
        # A new status changes only that source's key; a new snapshot changes none (the
        # release weighs snapshots itself).
        before = keys()
        state = Path(self.prod["DATA_DIR"]) / "state" / f"{NC}.json"
        state.write_text(state.read_text().replace("a" * 64, "b" * 64), encoding="utf-8")
        self.value["sources"][KY]["status"] = "unofficial"
        after = keys()
        self.assertTrue(before[NC] == after[NC] and before[KY] != after[KY])
        # A source without a snapshot of its configured address gets no key.
        state.write_text(json.dumps({"sha256": "b" * 64, "url": "https://old"}), "utf-8")
        self.assertEqual(set(keys()), {KY})

    def test_dbt_files_carry_the_tags_their_builds_select(self):
        import yaml

        project = yaml.safe_load((ROOT / "dbt/dbt_project.yml").read_text(encoding="utf-8"))
        folders = project["models"]["election_analytics"]
        # publication.dbt_tags names a model by its folder: each folder's tag is its name.
        for folder in (ROOT / "dbt/models").iterdir():
            if folder.is_dir():
                self.assertEqual(folders[folder.name]["+tags"], [folder.name])
        tags = {
            p.relative_to(ROOT).as_posix(): publication.dbt_tags(ROOT, p)
            for p in publication.dbt_files(ROOT)
        }
        self.assertEqual(tags["dbt/tests/ms_county_status.sql"], {"unit_status"})
        self.assertEqual(tags["dbt/tests/demographics_release_completeness.sql"], {"demographics"})
        self.assertEqual(tags["dbt/tests/county_reconciliation.sql"], {"results"})
        self.assertIsNone(tags["dbt/models/sources.yml"])
        self.assertIsNone(tags["dbt/macros/releases.sql"])
        self.assertEqual(tags["dbt/models/results/schema.yml"], {"results"})
        self.assertEqual(
            publication.build_tags({"dataset": "election_results", "state": "MS"}),
            ["results", "unit_status"],
        )

    def test_the_worker_proves_a_snapshot_only_under_the_live_image_and_status(self):
        state = Path(self.prod["DATA_DIR"]) / "state"
        state.mkdir(parents=True)
        (state / f"{NC}.json").write_text(json.dumps({"sha256": "a" * 64}), encoding="utf-8")
        (state / f"{KY}.json").write_text(json.dumps({"sha256": None}), encoding="utf-8")
        current = release_checks.snapshots(self.prod, [NC, KY, "missing"], self.value)
        self.assertEqual(current, {NC: "a" * 64})
        ledger = Path(self.config["CONTROL_STATE_DIR"]) / worker.IDLE_LEDGER
        self.assertEqual(release_checks.published(self.value, self.config, current), set())

        def marker(**changes):
            entry = {
                "image": IMAGE,
                "status": self.value["sources"][NC]["status"],
                "raw_sha256": "a" * 64,
                **changes,
            }
            ledger.write_text(json.dumps({"sources": {NC: entry}}), encoding="utf-8")
            return release_checks.published(self.value, self.config, current)

        self.assertEqual(marker(), {NC})
        # Another snapshot, image or status proves nothing about this one.
        self.assertEqual(marker(raw_sha256="b" * 64), set())
        self.assertEqual(marker(image=NEW_IMAGE), set())
        self.assertEqual(marker(status="official"), set())

    def test_a_locked_source_is_waited_for_rather_than_failing_the_release(self):
        outcomes = {NC: ["locked", "locked", "validated"], KY: ["validated"]}

        def run(image, name, *a, **k):
            return {"source_id": name, "outcome": outcomes[name].pop(0)}

        with (
            patch.object(worker, "run_one", side_effect=run) as calls,
            patch.object(release_checks, "LOCK_RETRY_SECONDS", 0),
        ):
            failed = release_checks.check_sources(NEW_IMAGE, self.value, self.prod, self.config)
        self.assertEqual(failed, {})
        self.assertEqual(sum(c.args[1] == NC for c in calls.call_args_list), 3)
        # Past the wait, a source still locked fails the release as before.
        with (
            patch.object(worker, "run_one", return_value={"source_id": NC, "outcome": "locked"}),
            patch.object(release_checks, "LOCK_RETRY_SECONDS", 0),
        ):
            config = {**self.config, "CHECK_LOCK_WAIT_SECONDS": "0"}
            failed = release_checks.check_sources(NEW_IMAGE, self.value, self.prod, config)
        self.assertEqual(failed[NC], "locked")

    def test_only_a_named_moved_source_may_lack_a_snapshot_to_check(self):
        def check(error):
            def run(image, name, *a, **k):
                if name != KY:
                    return {"source_id": name, "outcome": "validated"}
                # As in production: the failed job exits nonzero, and the runner raises
                # with the job's report after its log lines.
                report = json.dumps({"source_id": name, "outcome": "failed", "error": error})
                raise RuntimeError('Command failed (docker, exit 1): {"log": "dbt"}\n' + report)

            return run

        with patch.object(worker, "run_one", side_effect=check(NO_SNAPSHOT)):
            self.assertIn(
                NO_SNAPSHOT,
                release_checks.check_sources(NEW_IMAGE, self.value, self.prod, self.config)[KY],
            )
            self.assertEqual(
                release_checks.check_sources(NEW_IMAGE, self.value, self.prod, self.config, [KY]),
                {},
            )
            with self.assertRaisesRegex(ValueError, "Not an enabled HTTP source"):
                release_checks.check_sources(NEW_IMAGE, self.value, self.prod, self.config, [GA])
        # Any other failure of a moved source still stops the release.
        with patch.object(worker, "run_one", side_effect=check("Parsing failed")):
            self.assertIn(
                "Parsing failed",
                release_checks.check_sources(NEW_IMAGE, self.value, self.prod, self.config, [KY])[
                    KY
                ],
            )
        self.assertFalse(release_checks.no_snapshot('Command failed: {"error": "No archived'))
        self.assertFalse(release_checks.no_snapshot(None))


if __name__ == "__main__":
    unittest.main()
