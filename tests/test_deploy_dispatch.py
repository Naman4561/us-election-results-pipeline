"""`deploy SUBCOMMAND` reaches the right operation with the right arguments, and reports its result.

The operations themselves are tested where they live (test_worker, test_releases, test_lifecycle,
test_catalog_edits, test_activation, test_rename, test_adopt, test_retire, test_golive); this pins
what `deploy` hands each of them.
"""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from dotenv import dotenv_values

from election_pipeline.commands import deploy

OK = {"outcome": "ok"}
# The module each operation lives in.
OWNERS = {
    "activate": deploy.activation,
    "rollback_release": deploy.releases,
    "register": deploy.lifecycle,
    "prepare": deploy.lifecycle,
    "promote": deploy.lifecycle,
    "disable": deploy.lifecycle,
    "start_dashboard": deploy.activation,
    "rollback_dashboard": deploy.activation,
    "pause": deploy.catalog_edits,
    "mark_final": deploy.catalog_edits,
    "mark_unofficial": deploy.catalog_edits,
    "set_acquisition": deploy.catalog_edits,
    "edit_catalog": deploy.catalog_edits,
    "county_final": deploy.catalog_edits,
    "ms_house": deploy.county_imports,
    "import_county": deploy.county_imports,
    "convert_import": deploy.county_imports,
}


class DispatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / "production.env").write_text(
            f"DATA_DIR={root / 'data'}\nPOSTGRES_PASSWORD=hunter2hunter2\n", encoding="utf-8"
        )
        self.config_file = root / "deployment.env"
        self.config_file.write_text(
            f"PRODUCTION_ENV={root / 'production.env'}\nCATALOG_FILE={root / 'catalog.json'}\n"
            f"CONTROL_STATE_DIR={root / 'state'}\nJOB_TIMEOUT=240\n",
            encoding="utf-8",
        )
        self.config = dict(dotenv_values(self.config_file, interpolate=False))
        self.prod = dict(dotenv_values(self.config["PRODUCTION_ENV"], interpolate=False))
        self.path = Path(self.config["CATALOG_FILE"])
        self.state = Path(self.config["CONTROL_STATE_DIR"])
        self.root = root

    def run_main(self, *argv):
        out = io.StringIO()
        with (
            patch.object(sys, "argv", ["deploy", "--config", str(self.config_file), *argv]),
            contextlib.redirect_stdout(out),
        ):
            code = deploy.main()
        text = out.getvalue()
        return code, json.loads(text) if text.lstrip().startswith("{") else text

    def calls(self, argv, target, name, *expected, **keywords):
        with patch.object(target, name, autospec=True, return_value=dict(OK)) as operation:
            code, result = self.run_main(*argv)
        self.assertEqual((code, result), (0, OK), (argv, result))
        operation.assert_called_once_with(*expected, **keywords)

    def test_the_simple_subcommands_hand_over_their_arguments(self):
        c, p, path = self.config, self.prod, self.path
        for argv, name, expected in (
            (["rollback-release"], "rollback_release", (path, c)),
            (["prepare", "--source", "s"], "prepare", (path, "s", p, c)),
            (["promote", "--source", "s"], "promote", (path, "s", p, c)),
            (["register", "--source", "s"], "register", (path, "s")),
            (["disable", "--source", "s"], "disable", (path, "s")),
            (["pause", "--source", "s"], "pause", (path, "s", True)),
            (["resume", "--source", "s"], "pause", (path, "s", False)),
            (["final", "--source", "s"], "mark_final", (path, "s")),
            (["mark-unofficial", "--source", "s"], "mark_unofficial", (path, "s")),
            (["set-acquisition", "--source", "s"], "set_acquisition", (path, "s")),
            (["convert-import", "--source", "s"], "convert_import", (path, "s", p, c)),
            (["county-final", "--county", "PIKE"], "county_final", (path, "PIKE")),
            (["start-dashboard", "--source", "s"], "start_dashboard", (path, ["s"], p, c)),
            (["rollback-dashboard"], "rollback_dashboard", (path, c)),
        ):
            with self.subTest(argv=argv):
                if argv[0] == "start-dashboard":
                    expected = (path, "s", p, c)
                    argv = ["start-dashboard", "--source", "s"]
                    with patch.object(
                        OWNERS[name], name, autospec=True, return_value=dict(OK)
                    ) as operation:
                        self.assertEqual(self.run_main(*argv), (0, OK))
                    self.assertEqual(operation.call_args.args[0], path)
                    self.assertEqual(operation.call_args.args[-2:], (p, c))
                    continue
                self.calls(argv, OWNERS[name], name, *expected)

    def test_release_and_reproduce_pass_their_options(self):
        self.calls(
            ["release", "--release", "/r", "--image", "img", "--moved-source", "a", "--check-all"],
            deploy.releases,
            "release",
            self.path,
            Path("/r"),
            "img",
            self.prod,
            self.config,
            ["a"],
            True,
        )
        self.calls(
            ["reproduce", "--source", "x", "--check-all"],
            deploy.reproduction,
            "reproduce",
            self.path,
            self.prod,
            self.config,
            ["x"],
            True,
        )

    def test_ms_house_and_import_county(self):
        self.calls(
            ["ms-house", "--enable", "--allow-missing", "WALTHALL"],
            deploy.county_imports,
            "ms_house",
            self.path,
            True,
            ["WALTHALL"],
            self.prod,
            self.config,
        )
        self.calls(
            ["import-county", "--county", "PIKE", "--file", "/f", "--review-json", "/r.json"],
            deploy.county_imports,
            "import_county",
            self.path,
            "PIKE",
            Path("/f"),
            Path("/r.json"),
            self.prod,
            self.config,
            None,
        )
        self.calls(
            [
                "import-county",
                "--county",
                "PIKE",
                "--part",
                "a=/1",
                "--part",
                "b=/2",
                "--review-json",
                "/r.json",
                "--source",
                "ms",
            ],
            deploy.county_imports,
            "import_county",
            self.path,
            "PIKE",
            {"a": "/1", "b": "/2"},
            Path("/r.json"),
            self.prod,
            self.config,
            "ms",
        )
        for argv in (
            ["import-county", "--county", "P", "--review-json", "/r"],
            [
                "import-county",
                "--county",
                "P",
                "--file",
                "/f",
                "--part",
                "a=/1",
                "--review-json",
                "/r",
            ],
        ):
            with self.subTest(argv=argv):
                code, result = self.run_main(*argv)
                self.assertEqual(code, 1)
                self.assertIn("--file", result["error"])

    def test_edit_catalog_reads_its_plan_file(self):
        plan = self.root / "plan.json"
        plan.write_text('[{"op": "unset", "source": "s", "keys": ["paused"]}]', encoding="utf-8")
        self.calls(
            ["edit-catalog", "--plan", str(plan)],
            deploy.catalog_edits,
            "edit_catalog",
            self.path,
            [{"op": "unset", "source": "s", "keys": ["paused"]}],
            apply=False,
        )
        self.calls(
            ["edit-catalog", "--plan", str(plan), "--apply"],
            deploy.catalog_edits,
            "edit_catalog",
            self.path,
            [{"op": "unset", "source": "s", "keys": ["paused"]}],
            apply=True,
        )

    def test_status_summarises_the_catalog(self):
        value = {
            "generation": 7,
            "release": {"revision": "abc"},
            "dashboard": {"name": "d"},
            "sources": {
                "s": {
                    "acquisition": "http",
                    "enabled": True,
                    "public": True,
                    "status": "official",
                    "extra": 1,
                }
            },
        }
        with patch.object(deploy.catalog, "read", return_value=value):
            code, result = self.run_main("status")
        self.assertEqual(code, 0)
        self.assertEqual(
            result,
            {
                "generation": 7,
                "release": "abc",
                "dashboard": "d",
                "sources": {
                    "s": {
                        "acquisition": "http",
                        "enabled": True,
                        "public": True,
                        "status": "official",
                    }
                },
            },
        )

    def test_run_takes_the_worker_lock_and_returns_the_cycle_code(self):
        with (
            patch.object(deploy.catalog, "locked", autospec=True) as locked,
            patch.object(deploy.worker, "run_enabled", autospec=True, return_value=3) as cycle,
        ):
            code, _ = self.run_main("run")
        self.assertEqual(code, 3)
        locked.assert_called_once_with(self.state / "worker.json", exclusive=True, nonblocking=True)
        cycle.assert_called_once_with(self.path, self.prod, self.config)

    def test_activate_reads_the_candidate_and_the_restore_report(self):
        self.state.mkdir(parents=True)
        (self.state / "candidate-c1.json").write_text('{"name": "c1"}', encoding="utf-8")
        report = self.root / "report.json"
        report.write_text('{"outcome": "passed"}', encoding="utf-8")
        self.calls(
            ["activate", "--candidate", "c1", "--restore-report", str(report)],
            deploy.activation,
            "activate",
            self.path,
            {"name": "c1"},
            {"outcome": "passed"},
            self.config,
        )
        self.calls(
            ["activate", "--candidate", "c1"],
            deploy.activation,
            "activate",
            self.path,
            {"name": "c1"},
            {},
            self.config,
        )

    def test_recover_handoff_and_discard_dashboard(self):
        with (
            patch.object(deploy.catalog, "locked", autospec=True) as locked,
            patch.object(deploy.dashboard, "recover", autospec=True) as recover,
        ):
            self.assertEqual(self.run_main("recover-handoff"), (0, {"outcome": "recovered"}))
        locked.assert_called_once_with(self.path, exclusive=True)
        recover.assert_called_once_with(self.state / "handoff.json")
        value = {"sources": {}}
        with (
            patch.object(deploy.catalog, "read", return_value=value),
            patch.object(deploy.dashboard, "stop_unused", autospec=True) as stop,
        ):
            self.assertEqual(
                self.run_main("discard-dashboard", "--name", "old"), (0, {"outcome": "discarded"})
            )
        stop.assert_called_once_with("old", value)

    def test_certify_modes(self):
        with patch.object(
            deploy.lifecycle, "certify", autospec=True, return_value=dict(OK)
        ) as certify:
            self.assertEqual(self.run_main("certify", "--source", "s"), (0, OK))
            args, keywords = certify.call_args
            self.assertEqual(args, (self.path, "s", self.prod, self.config))
            self.assertEqual(
                (keywords["approve"], keywords["certified"], keywords["attested"]),
                (None, None, None),
            )
            self.run_main(
                "certify",
                "--source",
                "s",
                "--approve-snapshot",
                "ab",
                "--certified-on",
                "2026-11-24",
                "--attested-by",
                "N",
                "--evidence-url",
                "u",
                "--pending-contest",
                "B",
                "--pending-contest",
                "A",
                "--pending-note",
                "recount",
            )
            keywords = certify.call_args.kwargs
            self.assertEqual(keywords["approve"], "ab")
            self.assertEqual(keywords["certified"], None)
            attested = keywords["attested"]
            self.assertEqual(
                {k: attested[k] for k in ("evidence_url", "certified_on", "attested_by")},
                {"evidence_url": "u", "certified_on": "2026-11-24", "attested_by": "N"},
            )
            self.assertEqual(attested["pending_contests"], ["A", "B"])
            self.assertEqual(attested["pending_note"], "recount")
            self.run_main(
                "certify",
                "--source",
                "s",
                "--certified-file",
                "/c",
                "--sha256",
                "h",
                "--downloaded-at",
                "t",
                "--certified-name",
                "n",
            )
            self.assertEqual(
                certify.call_args.kwargs["certified"],
                {"file": Path("/c"), "sha256": "h", "downloaded_at": "t", "name": "n"},
            )
        code, result = self.run_main("certify", "--source", "s", "--pending-contest", "A")
        self.assertEqual(code, 1)
        self.assertIn("Pending races", result["error"])

    def test_go_live_hands_over_a_manual_first_file(self):
        with patch.object(deploy.golive, "go_live", autospec=True, return_value=dict(OK)) as go:
            self.assertEqual(self.run_main("go-live", "--source", "s"), (0, OK))
            self.assertEqual(go.call_args.kwargs["acquire"], None)
            self.assertEqual(go.call_args.kwargs["stop_before_activation"], False)
            self.run_main(
                "go-live",
                "--source",
                "s",
                "--manual-file",
                "/f",
                "--sha256",
                "h",
                "--downloaded-at",
                "t",
                "--final",
                "--stop-before-activation",
            )
            keywords = go.call_args.kwargs
            self.assertEqual(keywords["acquire"]["file"], Path("/f"))
            self.assertEqual(keywords["acquire"]["attested"], None)
            self.assertEqual((keywords["final"], keywords["stop_before_activation"]), (True, True))

    def test_the_history_commands_choose_between_a_dry_run_and_apply(self):
        connection = MagicMock()
        with (
            patch.object(deploy, "connect", return_value=connection),
            patch.object(deploy.production, "db_settings", return_value={"db": 1}),
            patch.object(deploy.catalog, "configured", return_value={"new": 1}),
            patch.object(
                deploy.catalog,
                "read",
                return_value={"sources": {"new": {}}, "release": {"image_id": "i"}},
            ),
            patch.object(
                deploy.rename, "plan", autospec=True, return_value=dict(OK)
            ) as rename_plan,
            patch.object(
                deploy.rename, "apply", autospec=True, return_value=dict(OK)
            ) as rename_apply,
            patch.object(deploy.adopt, "plan", autospec=True, return_value=dict(OK)) as adopt_plan,
            patch.object(
                deploy.adopt, "apply", autospec=True, return_value=dict(OK)
            ) as adopt_apply,
            patch.object(
                deploy.retire, "plan", autospec=True, return_value=dict(OK)
            ) as retire_plan,
            patch.object(
                deploy.retire, "apply", autospec=True, return_value=dict(OK)
            ) as retire_apply,
            patch.object(
                deploy.retire, "restore", autospec=True, return_value=dict(OK)
            ) as retire_restore,
            patch.object(
                deploy.reclassify, "plan", autospec=True, return_value=dict(OK)
            ) as reclassify_plan,
            patch.object(
                deploy.reclassify, "apply", autospec=True, return_value=dict(OK)
            ) as reclassify_apply,
        ):
            data = self.prod["DATA_DIR"]
            self.assertEqual(self.run_main("rename-source", "--from", "o", "--to", "n"), (0, OK))
            self.assertEqual(rename_plan.call_args.args[2:6], (data, self.state, "o", "n"))
            rename_apply.assert_not_called()
            self.run_main("rename-source", "--from", "o", "--to", "n", "--apply")
            self.assertEqual(rename_apply.call_args.args[:2], ({"db": 1}, self.path))
            self.assertEqual(rename_apply.call_args.args[2:6], (data, self.state, "o", "n"))

            self.run_main("adopt-history", "--from", "o", "--into", "n", "--changed-only")
            self.assertEqual(adopt_plan.call_args.args[1:], (data, "o", "n", True))
            adopt_apply.assert_not_called()
            self.run_main("adopt-history", "--from", "o", "--into", "n", "--apply", "--limit", "5")
            self.assertEqual(
                adopt_apply.call_args.args[:5], ({"db": 1}, data, self.state, "o", "n")
            )
            self.assertEqual(adopt_apply.call_args.kwargs["limit"], 5)
            self.assertEqual(adopt_apply.call_args.kwargs["changed_only"], False)

            self.run_main("retire-source", "--from", "o", "--into", "n")
            self.assertEqual(retire_plan.call_args.args[1:6], ("o", "n", {"new"}, {"new"}, data))
            retire_apply.assert_not_called()
            self.run_main(
                "retire-source", "--from", "o", "--into", "n", "--apply", "--leave-unadopted"
            )
            self.assertEqual(
                retire_apply.call_args.args[:5], ({"db": 1}, "o", "n", {"new"}, {"new"})
            )
            self.assertEqual(retire_apply.call_args.kwargs["leave_unadopted"], True)
            self.run_main("retire-source", "--from", "o", "--restore")
            retire_restore.assert_called_once_with({"db": 1}, "o")
            code, result = self.run_main("retire-source", "--from", "o")
            self.assertEqual(code, 1)
            self.assertIn("--into", result["error"])

            self.run_main("reclassify-publications", "--source", "o")
            self.assertEqual(reclassify_plan.call_args.args[1:], ("o",))
            reclassify_apply.assert_not_called()
            self.run_main("reclassify-publications", "--source", "o", "--apply")
            reclassify_apply.assert_called_once_with({"db": 1}, "o")

    def test_a_failure_is_reported_as_json_with_secrets_redacted_and_exit_1(self):
        with patch.object(
            deploy.catalog_edits, "pause", side_effect=RuntimeError("bad hunter2hunter2 password")
        ):
            code, result = self.run_main("pause", "--source", "s")
        self.assertEqual(code, 1)
        self.assertEqual(result["outcome"], "failed")
        self.assertNotIn("hunter2hunter2", result["error"])
        self.assertIn("[redacted]", result["error"])


class CoverageTests(unittest.TestCase):
    def test_every_subcommand_has_a_handler_and_every_handler_a_subcommand(self):
        from election_pipeline.commands.command_reference import subcommands

        names = set(subcommands(deploy.build_parser()))
        self.assertEqual(names - {"run"}, set(deploy.HANDLERS))


if __name__ == "__main__":
    unittest.main()
