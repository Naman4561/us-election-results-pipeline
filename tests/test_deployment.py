"""One release for every source: catalog rules, the worker, release switches and routing."""

import copy
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from election_pipeline import publication, recovery
from election_pipeline.dashboard.server import create_app
from election_pipeline.deployment import (
    activation,
    catalog,
    catalog_edits,
    containers,
    county_imports,
    dashboard,
    lifecycle,
    production,
    release_checks,
    releases,
    worker,
)
from election_pipeline.elections import Acquisition
from election_pipeline.settings import load_config
from election_pipeline.workflow import NO_SNAPSHOT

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


class DeploymentTests(unittest.TestCase):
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

    # Catalog --------------------------------------------------------------------------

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

    def test_a_dashboard_may_have_its_own_cpu_budget(self):
        def cpus(arguments):
            return arguments[arguments.index("--cpus") + 1]

        name = "election-dashboard-" + "0" * 32
        self.assertEqual(cpus(containers.base_args(name, IMAGE, self.config)), "0.5")
        self.assertEqual(cpus(containers.base_args(name, IMAGE, self.config, cpus="1.0")), "1.0")
        with self.assertRaisesRegex(ValueError, "CPU budget"):
            containers.base_args(name, IMAGE, self.config, cpus="all")

    # Worker ---------------------------------------------------------------------------

    def test_job_timeout_removes_only_its_owned_container_and_keeps_secrets_out_of_argv(self):
        with patch.object(containers.subprocess, "run") as run:
            run.side_effect = [
                subprocess.TimeoutExpired("docker", 2),
                subprocess.CompletedProcess([], 0, "", ""),
            ]
            with self.assertRaisesRegex(containers.JobTimeout, "timeout"):
                containers.run_job(
                    IMAGE, self.prod, self.config, ["scripts/run_source.py"], timeout=2
                )
        first = run.call_args_list[0]
        args = first.args[0]
        self.assertNotIn("writer-secret", str(args))
        self.assertEqual(first.kwargs["env"]["POSTGRES_PASSWORD"], "writer-secret")
        self.assertIn(IMAGE, args)
        for flag in ("--memory", "--cpus", "--read-only"):
            self.assertIn(flag, args)
        self.assertEqual(run.call_args_list[1].args[0][-1], args[args.index("--name") + 1])
        self.assertNotIn("administrator-secret", str(first))

    def test_only_a_source_preferring_ipv6_joins_the_ipv6_network_when_one_is_set(self):
        def networks(config, **options):
            with patch.object(containers, "command", return_value="") as command:
                containers.run_job(IMAGE, self.prod, config, ["scripts/run_source.py"], **options)
            args = command.call_args.args[0]
            return [args[i + 1] for i, a in enumerate(args) if a == "--network"]

        ipv6 = {**self.config, "JOB_IPV6_NETWORK": "election-jobs-ipv6"}
        default = self.config.get("DOCKER_NETWORK", "election-production_default")
        self.assertEqual(networks(ipv6), [default])
        self.assertEqual(networks(ipv6, ipv6=True), [default, "election-jobs-ipv6"])
        self.assertEqual(networks(self.config, ipv6=True), [default])  # none configured
        with self.assertRaisesRegex(ValueError, "Docker network name"):
            networks({**ipv6, "JOB_IPV6_NETWORK": "bad name; rm"}, ipv6=True)

    def test_missing_resource_budget_fails_before_starting_a_container(self):
        with patch.object(containers, "command") as command:
            with self.assertRaises(ValueError):
                containers.run_job(IMAGE, self.prod, {}, [])
        command.assert_not_called()

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_one_failed_source_does_not_stop_the_others_and_secrets_are_redacted(self):
        with patch.object(
            worker,
            "run_one",
            side_effect=lambda image, name, *a, **k: (
                (_ for _ in ()).throw(RuntimeError("writer-secret failed"))
                if name == NC
                else {"source_id": name, "outcome": "succeeded"}
            ),
        ) as run:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(worker.run_enabled(self.path, self.prod, self.config), 1)
        self.assertEqual(sorted(c.args[1] for c in run.call_args_list), [KY, NC])
        self.assertEqual({c.args[0] for c in run.call_args_list}, {IMAGE})
        latest = (self.root / "worker-latest.json").read_text()
        self.assertNotIn("writer-secret", latest)
        self.assertEqual(json.loads(latest)["outcome"], "failed")

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_only_a_timed_out_job_has_its_open_attempt_closed(self):
        def run(image, name, *a, **k):
            if name == NC:
                raise containers.JobTimeout("Job exceeded its timeout")
            raise RuntimeError("another failure")

        with (
            patch.object(worker, "run_one", side_effect=run),
            patch.object(worker, "close_interrupted", return_value=1) as close,
        ):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(worker.run_enabled(self.path, self.prod, self.config), 1)
        self.assertEqual([c.args[1] for c in close.call_args_list], [NC])
        self.assertIsInstance(close.call_args.args[2], datetime)
        results = json.loads((self.root / "worker-latest.json").read_text())["results"]
        self.assertEqual(
            {r["source_id"]: r["outcome"] for r in results}, {NC: "failed", KY: "failed"}
        )

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_source_held_by_a_backup_is_skipped_not_failed(self):
        with patch.object(
            worker, "run_one", side_effect=lambda image, name, *a, **k: {"outcome": "locked"}
        ):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(worker.run_enabled(self.path, self.prod, self.config), 0)
        latest = json.loads((self.root / "worker-latest.json").read_text())
        self.assertEqual(latest["outcome"], "succeeded")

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

    def test_only_a_password_is_taken_out_of_what_the_worker_prints(self):
        prod = {"POSTGRES_PASSWORD": "hunter2", "EMPTY_PASSWORD": "", "POSTGRES_DB": "elections"}
        self.assertEqual(
            production.redacted("hunter2 failed on elections, empty", prod),
            "[redacted] failed on elections, empty",
        )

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
    def test_a_paused_source_stays_public_and_is_skipped_not_failed(self):
        self.assertEqual(catalog_edits.pause(self.path, NC, True)["outcome"], "paused")
        self.assertTrue(catalog.read(self.path)["sources"][NC]["public"])
        with patch.object(worker, "run_one", return_value={"outcome": "succeeded"}) as run:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(worker.run_enabled(self.path, self.prod, self.config), 0)
        self.assertEqual([c.args[1] for c in run.call_args_list], [KY])
        latest = json.loads((self.root / "worker-latest.json").read_text())
        self.assertIn({"source_id": NC, "outcome": "paused"}, latest["results"])
        # Final only while paused; resuming clears it.
        self.assertEqual(catalog_edits.mark_final(self.path, NC)["outcome"], "marked_final")
        self.assertTrue(catalog.read(self.path)["sources"][NC]["final"])
        with self.assertRaisesRegex(ValueError, "pause it first"):
            catalog_edits.mark_final(self.path, KY)
        catalog_edits.pause(self.path, NC, False)
        self.assertNotIn("paused", catalog.read(self.path)["sources"][NC])
        self.assertNotIn("final", catalog.read(self.path)["sources"][NC])

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_certify_pauses_first_publishes_official_and_restores_the_pause_on_refusal(self):
        seen = []

        def run(image, name, status, prod, config, *, mode=None, extra=()):
            # The worker must not run the source while its official snapshot publishes.
            seen.append(
                (name, status, mode, catalog.read(self.path)["sources"][name].get("paused"))
            )
            self.assertEqual(extra, ())
            return outcome

        outcome = {"source_id": NC, "outcome": "failed", "error": "not marked official"}
        with (
            patch.object(worker, "run_one", side_effect=run),
            self.assertRaisesRegex(ValueError, "not marked official"),
        ):
            lifecycle.certify(self.path, NC, self.prod, self.config)
        entry = catalog.read(self.path)["sources"][NC]
        self.assertEqual((entry["status"], entry.get("paused")), ("test", None))

        outcome = {"source_id": NC, "outcome": "succeeded", "raw_sha256": "a" * 64}
        with patch.object(worker, "run_one", side_effect=run):
            self.assertEqual(
                lifecycle.certify(self.path, NC, self.prod, self.config)["outcome"], "certified"
            )
        entry = catalog.read(self.path)["sources"][NC]
        self.assertEqual((entry["status"], entry["paused"]), ("official", True))
        self.assertEqual(seen, [(NC, "official", None, True)] * 2)
        with patch.object(worker, "run_one") as run:
            self.assertEqual(
                lifecycle.certify(self.path, NC, self.prod, self.config)["outcome"],
                "already_official",
            )
            run.assert_not_called()
        with self.assertRaisesRegex(ValueError, "public HTTP source"):
            lifecycle.certify(self.path, GA, self.prod, self.config)

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_an_approved_snapshot_is_replayed_and_published_with_its_attestation(self):
        attested = {
            "evidence_url": "https://www.ncsbe.gov/news/certified",
            "certified_on": "2026-11-24",
            "attested_by": "Operator",
            "attested_at": "2026-11-24T20:00:00+00:00",
        }
        calls = []

        def run(image, name, status, prod, config, *, mode=None, extra=()):
            calls.append((status, extra))
            return {"source_id": NC, "outcome": "succeeded", "raw_sha256": "a" * 64}

        for approve, given, error in (
            ("a" * 64, None, "needs an attestation"),
            (None, attested, "needs an attestation"),
            ("A" * 64, attested, "full raw SHA-256"),
            ("a" * 64, {**attested, "evidence_url": "http://x"}, "https URL"),
        ):
            with (
                self.subTest(error=error),
                patch.object(worker, "run_one", side_effect=run),
                self.assertRaisesRegex(ValueError, error),
            ):
                lifecycle.certify(
                    self.path, NC, self.prod, self.config, approve=approve, attested=given
                )
        # Refused before pausing anything.
        self.assertEqual((calls, catalog.read(self.path)["sources"][NC].get("paused")), ([], None))

        with patch.object(worker, "run_one", side_effect=run):
            result = lifecycle.certify(
                self.path, NC, self.prod, self.config, approve="a" * 64, attested=attested
            )
        self.assertEqual((result["outcome"], result["attested"]), ("certified", True))
        status, extra = calls[0]
        self.assertEqual(status, "official")
        self.assertEqual(extra[:3], ("--replay-sha256", "a" * 64, "--publish-replay"))
        self.assertEqual(json.loads(extra[4]), {**attested, "mode": "approved_snapshot"})
        entry = catalog.read(self.path)["sources"][NC]
        self.assertEqual((entry["status"], entry["paused"]), ("official", True))

    def certified_except_a_race(self):
        attested = {
            "evidence_url": "https://www.ncsbe.gov/news/certified",
            "certified_on": "2026-11-24",
            "attested_by": "Operator",
            "attested_at": "2026-11-24T20:00:00+00:00",
        }
        held = {**attested, "pending_contests": ["NC-US-HOU-01"], "pending_note": "recount"}
        calls = []

        def run(image, name, status, prod, config, *, mode=None, extra=()):
            calls.append((status, extra))
            return {"source_id": NC, "outcome": "succeeded", "raw_sha256": "a" * 64}

        def certify(given):
            with patch.object(worker, "run_one", side_effect=run):
                return lifecycle.certify(
                    self.path, NC, self.prod, self.config, approve="a" * 64, attested=given
                )

        return attested, held, calls, certify

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_a_state_certified_except_a_race_is_certified_whole_when_the_race_is(self):
        attested, held, calls, certify = self.certified_except_a_race()
        result = certify(held)
        self.assertEqual(
            (result["outcome"], result["pending_contests"]), ("certified", ["NC-US-HOU-01"])
        )
        sent = json.loads(calls[0][1][4])
        self.assertEqual(
            (sent["pending_contests"], sent["pending_note"]), (["NC-US-HOU-01"], "recount")
        )
        entry = catalog.read(self.path)["sources"][NC]
        self.assertEqual(
            (entry["status"], entry["paused"], entry["pending_contests"]),
            ("official", True, ["NC-US-HOU-01"]),
        )
        # The same races again: nothing to do. Any other list is a change and publishes.
        with patch.object(worker, "run_one") as unchanged:
            same = lifecycle.certify(
                self.path, NC, self.prod, self.config, approve="a" * 64, attested=held
            )
            unchanged.assert_not_called()
        self.assertEqual(same["outcome"], "already_official")
        # Certified again without them, the state is official whole and the record is final.
        whole = certify(attested)
        self.assertEqual(whole["outcome"], "certified")
        self.assertNotIn("pending_contests", whole)
        self.assertNotIn("pending_contests", json.loads(calls[1][1][4]))
        entry = catalog.read(self.path)["sources"][NC]
        self.assertEqual((entry["status"], "pending_contests" in entry), ("official", False))
        with patch.object(worker, "run_one") as final:
            self.assertEqual(
                lifecycle.certify(
                    self.path, NC, self.prod, self.config, approve="a" * 64, attested=attested
                )["outcome"],
                "already_official",
            )
            final.assert_not_called()

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_resuming_a_state_certified_except_a_race_collects_it_as_unofficial_again(self):
        _, held, _, certify = self.certified_except_a_race()
        certify(held)
        catalog_edits.pause(self.path, NC, False)
        entry = catalog.read(self.path)["sources"][NC]
        # The worker publishes with the catalog's status: official would need the source's own mark.
        self.assertEqual(entry["status"], "unofficial")
        self.assertNotIn("pending_contests", entry)
        self.assertNotIn("paused", entry)

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_a_certified_file_from_the_inbox_is_imported_and_published_as_official(self):
        inbox = self.root / "data" / "inbox"
        inbox.mkdir(parents=True)
        (inbox / "nc-canvass.csv").write_text("certified", encoding="utf-8")
        attested = {
            "evidence_url": "https://www.ncsbe.gov/results-data/canvass.pdf",
            "certified_on": "2026-11-24",
            "attested_by": "Operator",
            "attested_at": "2026-11-24T20:00:00+00:00",
        }
        certified = {
            "file": inbox / "nc-canvass.csv",
            "sha256": "c" * 64,
            "downloaded_at": "2026-11-24T19:00:00+00:00",
            "name": "certified-results.csv",
        }
        jobs = []

        def job(image, prod, config, args, timeout):
            jobs.append(args)
            # The worker must not collect while the certified file publishes.
            self.assertTrue(catalog.read(self.path)["sources"][NC]["paused"])
            return json.dumps({"source_id": NC, "outcome": "succeeded", "raw_sha256": "d" * 64})

        with self.assertRaisesRegex(ValueError, "not both"):
            lifecycle.certify(
                self.path,
                NC,
                self.prod,
                self.config,
                approve="a" * 64,
                certified=certified,
                attested=attested,
            )
        outside = {**certified, "file": self.root / "elsewhere.csv"}
        outside["file"].write_text("x", encoding="utf-8")
        with self.assertRaises(ValueError):
            lifecycle.certify(
                self.path, NC, self.prod, self.config, certified=outside, attested=attested
            )
        self.assertNotIn("paused", catalog.read(self.path)["sources"][NC])

        with patch.object(containers, "run_job", side_effect=job):
            result = lifecycle.certify(
                self.path, NC, self.prod, self.config, certified=certified, attested=attested
            )
        self.assertEqual((result["outcome"], result["raw_sha256"]), ("certified", "d" * 64))
        args = jobs[0]
        self.assertEqual(args[0], "scripts/run_manual_source.py")
        self.assertEqual(args[args.index("--file") + 1], "/app/data/inbox/nc-canvass.csv")
        self.assertEqual(args[args.index("--certified") + 1], "certified-results.csv")
        self.assertEqual(args[args.index("--status") + 1], "official")
        self.assertIn("--publish", args)
        self.assertEqual(
            json.loads(args[args.index("--attestation") + 1]),
            {**attested, "mode": "certified_file"},
        )
        entry = catalog.read(self.path)["sources"][NC]
        self.assertEqual((entry["status"], entry["paused"]), ("official", True))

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

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_register_adds_a_new_state_disabled_private_and_once(self):
        name = "ut_2026_general"
        self.assertNotIn(name, catalog.read(self.path)["sources"])
        self.assertEqual(lifecycle.register(self.path, name)["outcome"], "registered")
        self.assertEqual(
            catalog.read(self.path)["sources"][name],
            {"acquisition": "http", "enabled": False, "public": False, "status": "unofficial"},
        )
        with self.assertRaisesRegex(ValueError, "already in the catalog"):
            lifecycle.register(self.path, name)
        with self.assertRaisesRegex(ValueError, "configured in this release"):
            lifecycle.register(self.path, "zz_2026_general")
        with self.assertRaisesRegex(ValueError, "configured in this release"):
            lifecycle.register(self.path, "nc_absentee_early_demographics_2026")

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

    def idle_source(self, name, checked_minutes_ago=1):
        """A collected source holding snapshot "a…" and a recent run report."""
        settings, sources = load_config(catalog.CONFIG)
        data = Path(self.prod["DATA_DIR"])
        (data / "state").mkdir(parents=True, exist_ok=True)
        (data / "runs" / name).mkdir(parents=True, exist_ok=True)
        checked = datetime.now(timezone.utc) - timedelta(minutes=checked_minutes_ago)
        (data / "state" / f"{name}.json").write_text(
            json.dumps(
                {
                    "sha256": "a" * 64,
                    "url": sources[name].url,
                    "source_signature": sources[name].signature(settings),
                    "last_checked_at": checked.isoformat(),
                }
            ),
            encoding="utf-8",
        )
        (data / "runs" / name / "latest.json").write_text("{}", encoding="utf-8")
        return settings, sources

    def test_a_source_is_idle_only_while_a_run_would_change_nothing(self):
        settings, sources = self.idle_source(NC)
        entry = self.value["sources"][NC]
        ledger = {NC: {"image": IMAGE, "status": "test", "raw_sha256": "a" * 64}}
        now = datetime.now(timezone.utc)

        def idle(**changes):
            arguments = {"entry": entry, "image": IMAGE, "ledger": ledger, "now": now, **changes}
            return worker.idle(
                NC,
                arguments["entry"],
                arguments["image"],
                self.prod,
                arguments["ledger"],
                settings,
                sources,
                arguments["now"],
            )

        self.assertTrue(idle())
        self.assertFalse(idle(image=NEW_IMAGE))  # a new release
        self.assertFalse(idle(entry={**entry, "status": "unofficial"}))
        self.assertFalse(idle(ledger={}))  # its last run did not publish
        self.assertFalse(idle(now=now + timedelta(minutes=14)))  # due for collection
        report = Path(self.prod["DATA_DIR"]) / "runs" / NC / "latest.json"
        old = time.time() - worker.IDLE_RUN_SECONDS - 60
        os.utime(report, (old, old))
        self.assertFalse(idle())  # its run report is due a refresh
        self.idle_source(NC)
        state = Path(self.prod["DATA_DIR"]) / "state" / f"{NC}.json"
        state.write_text(state.read_text().replace("a" * 64, "b" * 64), encoding="utf-8")
        self.assertFalse(idle())  # a new snapshot
        self.idle_source(NC)
        value = json.loads(state.read_text())
        state.write_text(json.dumps({**value, "consecutive_failures": 1}), encoding="utf-8")
        self.assertFalse(idle())

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_the_worker_skips_idle_sources_and_records_what_it_ran(self):
        for name in (NC, KY):
            self.idle_source(name)
        ran = []

        def run(image, name, status, prod, config):
            ran.append(name)
            outcome = "failed" if name == KY else "already_current"
            return {"source_id": name, "outcome": outcome, "raw_sha256": "a" * 64}

        def cycle():
            ran.clear()
            with patch.object(worker, "run_one", side_effect=run):
                with redirect_stdout(io.StringIO()):
                    worker.run_enabled(self.path, self.prod, self.config)
            return sorted(ran)

        self.assertEqual(cycle(), [KY, NC])
        ledger = json.loads((self.root / worker.IDLE_LEDGER).read_text())["sources"]
        self.assertEqual(set(ledger), {NC})  # a failed run is never skipped
        self.assertEqual(cycle(), [KY])
        latest = json.loads((self.root / "worker-latest.json").read_text())["results"]
        self.assertIn({"source_id": NC, "outcome": "not_due", "skipped": "idle"}, latest)
        # Being skipped does not clear the record: the next cycle skips it again.
        self.assertEqual(cycle(), [KY])
        self.assertEqual(
            json.loads((self.root / worker.IDLE_LEDGER).read_text())["schema_version"], 1
        )

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_a_paused_or_manual_source_is_published_again_by_the_cycle_when_older_code_made_it(
        self,
    ):
        self.value["sources"][NC].update(paused=True)
        self.value["sources"][KY].update(acquisition="manual")
        self.save()
        live = {NC: ("p1", "a" * 64), KY: ("p2", "b" * 64)}
        ran = []
        forced = {}

        def republish(image, name, prod, config):
            ran.append(name)
            if name in forced:
                return {"source_id": name, "outcome": forced[name]}
            if name == NC:
                return {"source_id": name, "outcome": "succeeded", "republished": True}
            return {"source_id": name, "outcome": "already_current"}

        def cycle():
            ran.clear()
            with (
                patch.object(production, "live_results", return_value=live),
                patch.object(worker, "run_one") as collected,
                patch.object(worker, "run_republish", side_effect=republish),
            ):
                with redirect_stdout(io.StringIO()):
                    code = worker.run_enabled(self.path, self.prod, self.config)
            return code, sorted(ran), [c.args[1] for c in collected.call_args_list]

        # Neither is collected; each is looked at, and both are recorded afterwards.
        self.assertEqual(cycle(), (0, [KY, NC], []))
        ledger = json.loads((self.root / worker.IDLE_LEDGER).read_text())["sources"]
        self.assertEqual(set(ledger), {NC, KY})
        self.assertEqual(ledger[NC]["raw_sha256"], "a" * 64)
        # The next cycle does not look again, until the snapshot (or the release) changes.
        self.assertEqual(cycle(), (0, [], []))
        live[KY] = ("p3", "c" * 64)
        self.assertEqual(cycle(), (0, [KY], []))
        # A republish held off by a backup leaves the record as it was; one that fails clears it.
        ledger_file = self.root / worker.IDLE_LEDGER
        live[KY] = ("p4", "d" * 64)
        forced[KY] = "locked"
        cycle()
        self.assertEqual(json.loads(ledger_file.read_text())["sources"][KY]["raw_sha256"], "c" * 64)
        live[KY] = ("p5", "e" * 64)
        forced[KY] = "failed"
        cycle()
        self.assertNotIn(KY, json.loads(ledger_file.read_text())["sources"])

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_a_republish_that_fails_fails_the_cycle_and_is_tried_again(self):
        self.value["sources"][KY].update(acquisition="manual")
        self.save()
        live = {KY: ("p2", "b" * 64)}
        for error in (RuntimeError("writer-secret broke"), containers.JobTimeout("too long")):
            with (
                patch.object(production, "live_results", return_value=live),
                patch.object(
                    worker,
                    "run_one",
                    side_effect=lambda i, n, *a, **k: {"source_id": n, "outcome": "succeeded"},
                ),
                patch.object(worker, "run_republish", side_effect=error),
                patch.object(worker, "close_interrupted", return_value=0) as close,
            ):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(worker.run_enabled(self.path, self.prod, self.config), 1)
            latest = (self.root / "worker-latest.json").read_text()
            self.assertNotIn("writer-secret", latest)
            by_source = {r["source_id"]: r for r in json.loads(latest)["results"]}
            self.assertEqual(by_source[KY]["outcome"], "failed")
            self.assertEqual(close.call_count, int(isinstance(error, containers.JobTimeout)))
        ledger = self.root / worker.IDLE_LEDGER
        self.assertNotIn(KY, json.loads(ledger.read_text())["sources"])

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_a_republish_the_cycle_has_no_time_for_waits_for_the_next_one(self):
        self.value["sources"][KY].update(acquisition="manual")
        self.save()
        with (
            patch.object(production, "live_results", return_value={KY: ("p2", "b" * 64)}),
            patch.object(
                worker,
                "run_one",
                side_effect=lambda i, n, *a, **k: {"source_id": n, "outcome": "succeeded"},
            ),
            patch.object(worker, "run_republish") as republish,
        ):
            with redirect_stdout(io.StringIO()):
                worker.run_enabled(self.path, self.prod, {**self.config, "CYCLE_SECONDS": "0"})
        republish.assert_not_called()
        results = json.loads((self.root / "worker-latest.json").read_text())["results"]
        self.assertIn(
            {"source_id": KY, "outcome": "awaiting_publication", "skipped": "budget"}, results
        )

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_a_job_that_would_outlast_the_cycle_is_not_started_to_be_killed(self):
        self.value["sources"][KY].update(acquisition="manual")
        self.save()
        config = {**self.config, "CYCLE_SECONDS": "100", "JOB_TIMEOUT": "240"}
        with (
            patch.object(production, "live_results", return_value={KY: ("p2", "b" * 64)}),
            patch.object(worker, "run_one") as collected,
            patch.object(worker, "run_republish") as republish,
        ):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(worker.run_enabled(self.path, self.prod, config), 0)
        collected.assert_not_called()
        republish.assert_not_called()
        results = json.loads((self.root / "worker-latest.json").read_text())["results"]
        outcomes = {r["outcome"] for r in results} - {"paused"}
        self.assertEqual(outcomes, {"deferred", "awaiting_publication"})

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_manual_and_disabled_sources_are_never_polled(self):
        self.value["sources"][KY].update(acquisition="manual")
        self.save()
        with patch.object(worker, "run_one", return_value={"outcome": "succeeded"}) as run:
            with redirect_stdout(io.StringIO()):
                worker.run_enabled(self.path, self.prod, self.config)
        self.assertEqual([c.args[1] for c in run.call_args_list], [NC])

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_parallel_jobs_run_at_the_same_time_and_need_a_bounded_count(self):
        # Neither job can finish until both have started, so a sequential run would stall.
        started = threading.Barrier(2, timeout=10)

        def run(image, name, status, prod, config):
            started.wait()
            return {"source_id": name, "outcome": "succeeded"}

        with patch.object(worker, "run_one", side_effect=run):
            with redirect_stdout(io.StringIO()):
                config = {**self.config, "JOB_PARALLEL": "2"}
                self.assertEqual(worker.run_enabled(self.path, self.prod, config), 0)
        for value in ("0", "5", "two"):
            with patch.object(worker, "run_one") as run, self.assertRaises(ValueError):
                worker.run_enabled(self.path, self.prod, {**self.config, "JOB_PARALLEL": value})
            run.assert_not_called()

    # Releases -------------------------------------------------------------------------

    def staged(self):
        return {"revision": NEW_REVISION, "image_id": NEW_IMAGE, "release_path": str(self.root)}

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

    # Dashboard activation and routing -------------------------------------------------

    def report(self, now, **changes):
        return {
            "outcome": "passed",
            "temporary_database_removed": True,
            "writer_permissions_verified": True,
            "reader_permissions_verified": True,
            "finished_at": (now - timedelta(minutes=1)).isoformat(),
            "database_inventory": {"serving.contest_results": {"rows": 3}},
            "current_publications": {GA: "publication-ga"},
            **changes,
        }

    def test_recovery_gate_requires_a_recent_restore_of_the_new_publication(self):
        now = datetime.now(timezone.utc)
        self.value["sources"][GA].update(
            publication_id="publication-ga", published_at=(now - timedelta(minutes=3)).isoformat()
        )
        activation.recovery_gate(self.value, [GA], self.report(now), now)
        for changes in (
            {"current_publications": {}},
            {"database_inventory": {}},
            {"finished_at": (now - timedelta(hours=2)).isoformat()},
            {"finished_at": (now - timedelta(minutes=5)).isoformat()},
            {"reader_permissions_verified": False},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                activation.recovery_gate(self.value, [GA], self.report(now, **changes), now)
        # A daily check after the publication admits it within a day, not after.
        self.value["sources"][GA]["published_at"] = (now - timedelta(hours=30)).isoformat()
        activation.recovery_gate(
            self.value,
            [GA],
            self.report(now, finished_at=(now - timedelta(hours=20)).isoformat()),
            now,
        )
        with self.assertRaisesRegex(ValueError, "last 24 hours"):
            activation.recovery_gate(
                self.value,
                [GA],
                self.report(now, finished_at=(now - timedelta(hours=25)).isoformat()),
                now,
            )

    def caddyfile(self):
        path = self.root / "Caddyfile"
        path.write_text((ROOT / "deploy/Caddyfile").read_text(encoding="utf-8"), encoding="utf-8")
        return path, path.read_text(encoding="utf-8")

    def test_caddy_reload_failure_restores_file_and_never_stops_a_container(self):
        path, original = self.caddyfile()
        inode = path.stat().st_ino
        with patch.object(
            dashboard, "reload", side_effect=[RuntimeError("reload failed"), None]
        ) as reload:
            with self.assertRaisesRegex(RuntimeError, "reload failed"):
                dashboard.handoff(
                    path,
                    "caddy-id",
                    "election-dashboard-" + "f" * 32 + ":8000",
                    self.root / "handoff.json",
                )
        self.assertEqual(path.read_text(), original)
        self.assertEqual(path.stat().st_ino, inode)
        self.assertEqual(reload.call_args.args[1], original)
        self.assertEqual(
            json.loads((self.root / "handoff.json").read_text())["outcome"], "rolled_back"
        )

    def test_caddy_persistence_failure_restores_live_route_and_targets_are_owned(self):
        path, original = self.caddyfile()
        with (
            patch.object(dashboard, "reload") as reload,
            patch.object(dashboard, "persist", side_effect=[OSError("disk failed"), None]),
        ):
            with self.assertRaises(OSError):
                dashboard.handoff(
                    path,
                    "caddy-id",
                    "election-dashboard-" + "f" * 32 + ":8000",
                    self.root / "handoff.json",
                )
        self.assertEqual(reload.call_args.args[1], original)
        with self.assertRaisesRegex(ValueError, "upstream"):
            dashboard.handoff(path, "caddy-id", "dashboard:8000", self.root / "handoff.json")

    def test_active_and_previous_dashboard_cannot_be_discarded(self):
        name = "election-dashboard-" + "f" * 32
        self.value["previous_dashboard"] = {"name": name}
        with patch.object(dashboard.subprocess, "run") as run:
            for protected in (name, self.value["dashboard"]["name"]):
                with self.assertRaises(ValueError):
                    dashboard.stop_unused(protected, self.value)
        run.assert_not_called()

    def test_prune_removes_every_candidate_but_the_active_and_previous(self):
        previous, stale, other = ("election-dashboard-" + c * 32 for c in "fea")
        self.value["previous_dashboard"] = {"name": previous}
        listed = " ".join([self.value["dashboard"]["name"], previous, stale, other, "caddy"])
        with (
            patch.object(dashboard.containers, "command", return_value=listed),
            patch.object(dashboard.subprocess, "run") as run,
        ):
            self.assertEqual(dashboard.prune(self.value), [other, stale])
        self.assertEqual([c.args[0][-1] for c in run.call_args_list], [other, stale])

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_failed_origin_check_rolls_back_route_and_catalog_together(self):
        path, original = self.caddyfile()
        after = copy.deepcopy(self.value)
        after["sources"][GA].update(enabled=True, public=True)
        before = self.path.read_bytes()
        with (
            patch.object(dashboard, "reload") as reload,
            patch.object(dashboard, "check", side_effect=ValueError("unhealthy new origin")),
        ):
            with self.assertRaisesRegex(ValueError, "unhealthy"):
                activation.switch_dashboard(
                    self.path, self.value, after, "election-dashboard-" + "f" * 32, self.config
                )
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(path.read_text(), original)
        self.assertEqual(reload.call_args.args[1], original)

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_pending_handoff_recovery_restores_catalog_and_route(self):
        path, original = self.caddyfile()
        journal = self.root / "handoff.json"
        after = copy.deepcopy(self.value)
        after["sources"][GA].update(enabled=True, public=True)
        with patch.object(dashboard, "reload"):
            dashboard.handoff(
                path,
                "caddy-id",
                "election-dashboard-" + "f" * 32 + ":8000",
                journal,
                before=self.value,
                catalog_file=self.path,
            )
            catalog.write(self.path, after)
            self.assertEqual(json.loads(journal.read_text())["outcome"], "pending")
            dashboard.recover(journal)
        self.assertEqual(catalog.public_states(catalog.read(self.path)), {"NC", "KY"})
        self.assertEqual(path.read_text(), original)

    def candidate(self, names=()):
        identity = "f" * 32
        return {
            "id": identity,
            "name": "election-dashboard-" + identity,
            "catalog_generation": self.value["generation"],
            "sources": list(names),
            "url": "http://new",
        }

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_same_coverage_switch_needs_no_restore_gate_and_keeps_a_rollback(self):
        self.caddyfile()
        with (
            patch.object(dashboard, "reload"),
            patch.object(dashboard, "check", return_value={"states": {}}),
            patch.object(activation, "recovery_gate") as gate,
            patch.object(dashboard, "prune", return_value=["stale"]) as prune,
        ):
            result = activation.activate(self.path, self.candidate(), {}, self.config)
            gate.assert_not_called()
            self.assertEqual(result["outcome"], "activated")
            self.assertEqual(result["discarded"], ["stale"])
            value = catalog.read(self.path)
            kept = prune.call_args.args[0]
            self.assertEqual(kept["dashboard"]["name"], self.candidate()["name"])
            self.assertEqual(kept["previous_dashboard"]["name"], self.value["dashboard"]["name"])
            self.assertEqual(value["dashboard"]["name"], self.candidate()["name"])
            self.assertEqual(value["previous_dashboard"]["name"], self.value["dashboard"]["name"])
            self.assertFalse(value["sources"][GA]["enabled"])
            activation.rollback_dashboard(self.path, self.config)
        self.assertEqual(catalog.read(self.path)["dashboard"], self.value["dashboard"])

    @unittest.skipIf(os.name == "nt", "Linux host catalog lock")
    def test_new_state_becomes_public_only_with_its_checked_publication(self):
        self.caddyfile()
        now = datetime.now(timezone.utc)
        self.value["sources"][GA].update(
            enabled=True,
            publication_id="publication-ga",
            published_at=(now - timedelta(minutes=3)).isoformat(),
        )
        self.save()
        served = {"states": {"GA": {"publication": {"publication_id": "publication-ga"}}}}
        with (
            patch.object(dashboard, "reload"),
            patch.object(dashboard, "check", return_value=served),
            patch.object(dashboard, "prune", side_effect=RuntimeError("docker is down")),
        ):
            with self.assertRaisesRegex(ValueError, "restore"):
                activation.activate(self.path, self.candidate([GA]), {}, self.config)
            result = activation.activate(
                self.path, self.candidate([GA]), self.report(now), self.config
            )
        self.assertIn("docker is down", result["discard_error"])
        self.assertEqual(catalog.public_states(catalog.read(self.path)), {"NC", "KY", "GA"})

    # Backups --------------------------------------------------------------------------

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


class DashboardCoverageCheckTests(unittest.TestCase):
    def check(self, races):
        payload = {
            "mode": "published",
            "states": {
                "MS": {
                    "availability": "available",
                    "publication": {"publication_id": "p", "status": "unofficial"},
                    "races": dict.fromkeys(races, {}),
                }
            },
        }
        response = MagicMock()
        response.__enter__.return_value = io.BytesIO(json.dumps(payload).encode())
        with patch.object(dashboard.urllib.request, "urlopen", return_value=response):
            return dashboard.check("http://127.0.0.1:8001", {"MS": ["MS-US-SEN-2", *HOUSE]})

    def test_a_state_with_an_optional_house_may_serve_its_senate_alone(self):
        self.check(["MS-US-SEN-2"])
        self.check(["MS-US-SEN-2", *HOUSE])
        for races in (["MS-US-SEN-2", "MS-US-HOU-01"], ["MS-US-HOU-01"]):
            with self.subTest(races=races), self.assertRaisesRegex(ValueError, "missing"):
                self.check(races)


HOUSE = ["MS-US-HOU-01", "MS-US-HOU-02", "MS-US-HOU-03", "MS-US-HOU-04"]


if __name__ == "__main__":
    unittest.main()
