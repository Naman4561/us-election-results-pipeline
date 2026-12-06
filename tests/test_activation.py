"""Moving the public dashboard: the restore gate, the route, the handoff and its recovery."""

import copy
import io
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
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
    activation,
    catalog,
    dashboard,
)


class ActivationTests(DeploymentCase):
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


HOUSE = ["MS-US-HOU-01", "MS-US-HOU-02", "MS-US-HOU-03", "MS-US-HOU-04"]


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


if __name__ == "__main__":
    unittest.main()
