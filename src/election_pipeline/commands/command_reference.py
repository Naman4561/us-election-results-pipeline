"""Write or check docs/commands.md, the command reference, from the command line itself.

Every description on the page is the command's own: a subcommand's ``help`` or a module's docstring.
``deploy`` is grouped by task below; a subcommand that is in no task (or in two) stops the build, so
a new one cannot be added without saying where it belongs.
"""

import argparse
import sys
from pathlib import Path

from election_pipeline import cli, commands
from election_pipeline.commands import deploy, manual_source
from election_pipeline.paths import repo_root

PAGE = "docs/commands.md"

# deploy's subcommands by task, in the order a reader meets them, with the page that explains each.
DEPLOY_TASKS = (
    (
        "Inspect and run",
        "[Deployment](deployment.md), "
        "[reproducing publications](releasing.md#reproducing-publications)",
        ("status", "run", "reproduce"),
    ),
    ("Release", "[Releasing](releasing.md)", ("release", "rollback-release")),
    (
        "Add and manage sources",
        "[Sources](sources.md)",
        (
            "register",
            "prepare",
            "promote",
            "go-live",
            "disable",
            "pause",
            "resume",
            "final",
            "mark-unofficial",
            "set-acquisition",
            "edit-catalog",
        ),
    ),
    (
        "County bundles",
        "[Sources](sources.md#changing-how-a-source-is-acquired), "
        "[Mississippi collection](mississippi-collection.md)",
        ("convert-import", "import-county", "county-final", "ms-house"),
    ),
    (
        "Dashboards",
        "[Sources](sources.md#adding-a-state-in-production)",
        (
            "start-dashboard",
            "activate",
            "rollback-dashboard",
            "recover-handoff",
            "discard-dashboard",
        ),
    ),
    ("Certify", "[Certified results](certification.md)", ("certify",)),
    (
        "Move history",
        "[Renaming a source](architecture/renaming-a-source.md), "
        "[adopting history and retiring the old id](architecture/adopting-history.md)",
        ("rename-source", "adopt-history", "retire-source", "reclassify-publications"),
    ),
)

INTRO = """\
# Command reference

Every command is behind one front door, `election GROUP COMMAND [arguments]`, and each is also a
script at `scripts/NAME.py` (the systemd units and the release's containers call those). Add
`--help` to any command or subcommand for its options. The runbooks write `deploy` for
`sudo "$R/.venv/bin/python" "$R/scripts/deploy.py"`, run as root from the release's venv
([deployment](deployment.md)); this page does the same, and writes `manual` for
`scripts/manual_source.py`.

This page is generated from the command line (`election tools command-reference`); to change a
description, change the command's help or docstring, not this page.
"""


def subcommands(parser):
    """{name: (description, required options)} for a parser that has subcommands."""
    action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    helps = {c.dest: c.help for c in action._choices_actions}
    found = {}
    for name, sub in action.choices.items():
        required = [
            max(option.option_strings, key=len) if option.option_strings else option.dest
            for option in sub._actions
            if getattr(option, "required", False) and option.dest != "help"
        ]
        found[name] = (helps.get(name) or "", required)
    return found


def table(rows, prefix):
    lines = ["| Command | What it does | Requires |", "| --- | --- | --- |"]
    for name, (description, required) in rows:
        needs = " ".join(f"`{option}`" for option in required)
        lines.append(f"| `{prefix} {name}` | {description} | {needs} |")
    return lines


def render():
    found = subcommands(deploy.build_parser())
    placed = [name for _, _, names in DEPLOY_TASKS for name in names]
    if sorted(placed) != sorted(found):
        missing = sorted(set(found) - set(placed))
        extra = sorted(set(placed) - set(found))
        repeated = sorted({n for n in placed if placed.count(n) > 1})
        raise ValueError(
            f"deploy subcommands and tasks differ: in no task {missing}, "
            f"not a subcommand {extra}, in two tasks {repeated}"
        )
    lines = [INTRO.rstrip("\n"), "", "## deploy: operating production"]
    for heading, pages, names in DEPLOY_TASKS:
        lines += ["", f"### {heading}", "", f"See {pages}.", ""]
        lines += table(((name, found[name]) for name in names), "deploy")
    lines += [
        "",
        "## manual-source: sources saved by hand",
        "",
        "See [manual results](manual-results.md).",
        "",
    ]
    lines += table(subcommands(manual_source.build_parser()).items(), "manual")
    lines += [
        "",
        "## election collect: the local pipeline",
        "",
        "Runs the same collect, parse, load and publish steps against a local PostgreSQL.",
        "",
    ]
    lines += table(subcommands(cli.build_parser()).items(), "election collect")
    lines += ["", "## Every command", ""]
    for group, members in commands.GROUPS.items():
        lines += [f"### {group}: {commands.GROUP_NOTES[group]}", ""]
        lines += ["| Command | What it does |", "| --- | --- |"]
        lines += [f"| `{name}` | {commands.summary(module)} |" for name, module in members.items()]
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Change nothing; fail if out of date")
    args = parser.parse_args()
    target = Path(repo_root()) / PAGE
    text = render()
    current = target.read_bytes().decode("utf-8").replace("\r\n", "\n") if target.exists() else ""
    if args.check:
        if current != text:
            print(f"{PAGE} is out of date: run election tools command-reference", file=sys.stderr)
            return 1
        return 0
    target.write_bytes(text.encode("utf-8"))
    print(f"wrote {PAGE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
