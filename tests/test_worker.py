"""The worker cycle: which sources it runs, skips and retries, and what it records."""

import io
import json
import os
import threading
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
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
    catalog,
    catalog_edits,
    containers,
    production,
    worker,
)
from election_pipeline.settings import load_config


class WorkerTests(DeploymentCase):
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


if __name__ == "__main__":
    unittest.main()
