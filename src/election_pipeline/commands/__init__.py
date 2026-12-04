"""Every command the package runs, behind one front door: ``election GROUP COMMAND [arguments]``.

Each command is a module here with a ``main()`` that reads its own arguments, so it runs the same
way from the front door, from ``python -m election_pipeline.commands.NAME`` and from its old path
``scripts/NAME.py`` (a thin alias, which the systemd units and the release's containers still call).

- ``collect``: the local pipeline (``election_pipeline.cli``: collect, parse, load, county intake).
- ``production``: operate the deployed host: the worker cycle, releases, sources, dashboards,
  publication, monitoring, setup.
- ``recover``: back up and restore (``local`` for the Docker pipeline, ``production`` for the host
  and S3) and prune what backups and working files leave behind.
- ``tools``: build and check the repository's own tables, imports, reviews and maps.
"""

import importlib
import sys

GROUPS = {
    "production": {
        "deploy": "deploy",
        "monitor": "monitor_production",
        "manual-source": "manual_source",
        "run-source": "run_source",
        "run-manual-source": "run_manual_source",
        "run-republish": "run_republish",
        "run-adopt": "run_adopt",
        "rehearse": "rehearse",
        "run-reproduction": "run_reproduction",
        "run-dbt": "run_dbt",
        "publish": "publish",
        "check-accuracy": "check_accuracy",
        "bootstrap": "bootstrap_production",
        "create-env": "create_production_env",
        "setup-dashboard-user": "setup_dashboard_user",
    },
    "recover": {
        "local": "recovery",
        "production": "production_recovery",
        "prune-backups": "prune_backups",
        "prune-restore-work": "prune_restore_work",
        "prune-data": "prune_data",
    },
    "tools": {
        "build-county-tables": "build_county_tables",
        "build-il-units": "build_il_units",
        "build-wi-units": "build_wi_units",
        "il-bundle": "il_bundle",
        "nj-bundle": "nj_bundle",
        "nj-saved-receipts": "nj_saved_receipts",
        "pack-import": "pack_import",
        "review": "review",
        "review-rosters": "review_rosters",
        "compare-maps": "compare_maps",
        "fetch-boundaries": "fetch_boundaries",
        "check-pipeline": "check_pipeline",
        "check-public-values": "check_public_values",
    },
}


def listing():
    lines = ["usage: election GROUP COMMAND [arguments]", "", "  collect   the local pipeline"]
    for group, commands in GROUPS.items():
        lines.append(f"  {group:<9} {', '.join(commands)}")
    return "\n".join(lines)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in {"-h", "--help", "list"}:
        print(listing())
        return 0
    group, rest = argv[0], argv[1:]
    if group == "collect":
        # Loaded by name: the production jobs import this package for run_source and run_dbt,
        # and the local pipeline's tools are no part of what their release check runs.
        cli = importlib.import_module("election_pipeline.cli")
        sys.argv = ["election collect", *rest]
        return cli.main()
    commands = GROUPS.get(group)
    if commands is None or not rest or rest[0] not in commands:
        print(listing(), file=sys.stderr)
        return 2
    module = importlib.import_module(f"election_pipeline.commands.{commands[rest[0]]}")
    sys.argv = [f"election {group} {rest[0]}", *rest[1:]]
    return module.main()
