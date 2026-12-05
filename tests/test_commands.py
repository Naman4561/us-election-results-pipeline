"""One front door (``election GROUP COMMAND``) for every command; old script paths are aliases."""

import contextlib
import importlib
import io
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from election_pipeline import commands
from election_pipeline.paths import repo_root

ROOT = Path(__file__).resolve().parents[1]
MODULES = ROOT / "src/election_pipeline/commands"


def front_door(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = commands.main(list(argv))
        except SystemExit as stop:
            code = stop.code
    return code, out.getvalue(), err.getvalue()


class CommandTests(unittest.TestCase):
    def test_the_front_door_lists_every_command_module_once(self):
        modules = {p.stem for p in MODULES.glob("*.py") if p.stem != "__init__"}
        named = [m for group in commands.GROUPS.values() for m in group.values()]
        self.assertEqual(sorted(named), sorted(modules))

    def test_every_command_has_a_main_and_an_alias_at_its_old_path(self):
        for module in (m for g in commands.GROUPS.values() for m in g.values()):
            with self.subTest(module=module):
                self.assertTrue(
                    callable(importlib.import_module(f"election_pipeline.commands.{module}").main)
                )
                alias = (ROOT / "scripts" / f"{module}.py").read_text(encoding="utf-8")
                self.assertIn(f"from election_pipeline.commands.{module} import main", alias)
                self.assertIn("raise SystemExit(main())", alias)

    def test_each_group_command_runs_through_the_front_door(self):
        for group, name in (
            ("production", "deploy"),
            ("recover", "local"),
            ("recover", "production"),
            ("tools", "pack-import"),
            ("tools", "review"),
        ):
            with self.subTest(command=f"{group} {name}"):
                code, out, _ = front_door(group, name, "--help")
                self.assertEqual(code, 0)
                self.assertIn("usage: election", out)

    def test_an_unknown_group_or_command_lists_what_there_is(self):
        for argv in (["nowhere", "x"], ["tools"], ["tools", "nope"]):
            code, _, err = front_door(*argv)
            self.assertEqual(code, 2)
            self.assertIn("usage: election GROUP COMMAND", err)
        code, out, _ = front_door("list")
        self.assertEqual(code, 0)
        self.assertIn("production", out)

    def test_an_old_script_path_still_runs_the_command(self):
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        for script in ("publish.py", "run_source.py", "prune_data.py"):
            with self.subTest(script=script):
                done = subprocess.run(
                    [sys.executable, str(ROOT / "scripts" / script), "--help"],
                    capture_output=True,
                    text=True,
                    env=env,
                    cwd=ROOT,
                    timeout=120,
                )
                self.assertEqual(done.returncode, 0, done.stderr[-400:])
                self.assertIn("usage:", done.stdout)

    def test_every_command_describes_itself_in_one_sentence(self):
        for group, members in commands.GROUPS.items():
            for name, module in members.items():
                with self.subTest(command=f"{group} {name}"):
                    sentence = commands.summary(module)
                    self.assertGreater(len(sentence), 15)
                    self.assertNotIn("``", sentence)
                    self.assertIn(sentence, front_door("list")[1])

    def test_every_subcommand_of_the_multi_command_tools_has_a_description(self):
        from election_pipeline import cli
        from election_pipeline.commands import command_reference, deploy, manual_source

        for label, parser in (
            ("deploy", deploy.build_parser()),
            ("manual", manual_source.build_parser()),
            ("election collect", cli.build_parser()),
        ):
            for name, (description, _) in command_reference.subcommands(parser).items():
                with self.subTest(command=f"{label} {name}"):
                    self.assertGreater(len(description), 10)

    def test_the_command_reference_is_current_and_places_every_deploy_subcommand(self):
        from election_pipeline.commands import command_reference

        page = (ROOT / command_reference.PAGE).read_bytes().decode("utf-8").replace("\r\n", "\n")
        self.assertEqual(
            page,
            command_reference.render(),
            "docs/commands.md is out of date: run election tools command-reference",
        )

    def test_a_deploy_subcommand_in_no_task_stops_the_reference(self):
        from election_pipeline.commands import command_reference

        trimmed = tuple(
            (heading, pages, tuple(n for n in names if n != "certify"))
            for heading, pages, names in command_reference.DEPLOY_TASKS
        )
        with patch.object(command_reference, "DEPLOY_TASKS", trimmed):
            with self.assertRaisesRegex(ValueError, "in no task"):
                command_reference.render()

    def test_the_repository_root_is_found_from_the_package_or_named(self):
        self.assertEqual(repo_root(), ROOT)
        self.assertTrue((repo_root() / "pyproject.toml").is_file())
        repo_root.cache_clear()
        try:
            with patch.dict(os.environ, {"ELECTION_ROOT": str(ROOT / "config")}):
                self.assertEqual(repo_root(), (ROOT / "config").resolve())
        finally:
            repo_root.cache_clear()


if __name__ == "__main__":
    unittest.main()
