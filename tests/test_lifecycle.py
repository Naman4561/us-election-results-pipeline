"""A source's life in the catalog: registered, certified, resumed."""

import json
import os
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

from election_pipeline.deployment import (
    catalog,
    catalog_edits,
    containers,
    lifecycle,
    worker,
)


class LifecycleTests(DeploymentCase):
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


if __name__ == "__main__":
    unittest.main()
