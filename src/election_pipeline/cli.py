"""Collect once; an external scheduler (the worker timer, every 15 minutes) repeats it."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from election_pipeline import __version__
from election_pipeline.parsing import parse_source
from election_pipeline.pipeline import collect_source
from election_pipeline.settings import load_config


def build_parser():
    """The command's parser; the command reference is generated from it."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser(
        "list-sources", help="Display configured sources without fetching"
    )
    listing.add_argument("--config", type=Path, default=Path("config"))
    collecting = commands.add_parser("collect", help="Collect one source or all configured sources")
    collecting.add_argument("--config", type=Path, default=Path("config"))
    collecting.add_argument("--data-dir", type=Path, default=Path("data"))
    selection = collecting.add_mutually_exclusive_group(required=True)
    selection.add_argument("--source", help="Source identifier in the TOML configuration")
    selection.add_argument(
        "--all", action="store_true", help="Collect configured sources sequentially"
    )
    collecting.add_argument(
        "--force-download",
        action="store_true",
        help="Skip conditional headers; still honor persisted Retry-After deferrals",
    )
    parsing = commands.add_parser(
        "parse",
        help="Parse and reconcile an archived source; no HTTP",
    )
    parsing.add_argument(
        "--config",
        type=Path,
        default=Path("config"),
    )
    parsing.add_argument(
        "--data-dir",
        type=Path,
        default=Path("data"),
    )
    parsing.add_argument("--source", required=True)
    parsing.add_argument(
        "--sha256",
        help="Replay this archived SHA-256 instead of the latest",
    )
    parsing.add_argument(
        "--reference",
        type=Path,
        help="Independent contest-total CSV to compare",
    )
    loading = commands.add_parser(
        "load",
        help="Load one verified parser output into PostgreSQL",
    )
    loading.add_argument("--config", type=Path, default=Path("config"))
    loading.add_argument("--data-dir", type=Path, default=Path("data"))
    loading.add_argument("--env-file", type=Path, default=Path(".env"))
    loading.add_argument("--source", required=True)
    loading.add_argument("--parsed-dir", type=Path, required=True)

    running = commands.add_parser(
        "run",
        help="Collect, parse, load, validate and publish one source",
    )
    running.add_argument(
        "--config",
        type=Path,
        default=Path("config"),
    )
    running.add_argument("--data-dir", type=Path, default=Path("data"))
    running.add_argument("--env-file", type=Path, default=Path(".env"))
    running.add_argument("--project-root", type=Path, default=Path.cwd())
    running.add_argument("--source", required=True)
    running.add_argument(
        "--status",
        choices=("test", "unofficial"),
        required=True,
    )
    running.add_argument("--reference", type=Path)
    running.add_argument(
        "--prepare-only",
        action="store_true",
        help="Collect, parse, load and validate a candidate without changing public results",
    )
    running.add_argument(
        "--replay-sha256",
        help="Process archived bytes without HTTP or publication",
    )
    running.add_argument(
        "--publish-replay",
        action="store_true",
        help="Also publish this replay",
    )

    for name, description in (
        ("import-county", "Import a county's saved report into a county bundle"),
        ("county-template", "Write a review template for a county's saved report"),
    ):
        command = commands.add_parser(name, help=description)
        command.add_argument("--config", type=Path, default=Path("config"))
        command.add_argument("--source", required=True)
        command.add_argument("--county", required=True)
        command.add_argument("--file", type=Path)
        command.add_argument(
            "--part",
            action="append",
            default=[],
            metavar="ROLE=PATH",
            help="A file of a county that posts several (instead of --file)",
        )
        if name == "import-county":
            command.add_argument("--data-dir", type=Path, default=Path("data"))
            command.add_argument("--review-json", type=Path, required=True)
        else:
            command.add_argument("--output", type=Path, required=True)

    convert = commands.add_parser(
        "convert-import", help="Build a county bundle from the import zip a source holds"
    )
    convert.add_argument("--config", type=Path, default=Path("config"))
    convert.add_argument("--source", required=True)
    convert.add_argument("--data-dir", type=Path, default=Path("data"))
    convert.add_argument("--raw-sha256", help="The zip's hash, for a source with no state")

    house = commands.add_parser("ms-house", help="Turn Mississippi's House districts on or off")
    house.add_argument("--config", type=Path, default=Path("config"))
    house.add_argument("--source", required=True)
    house.add_argument("--data-dir", type=Path, default=Path("data"))
    switch = house.add_mutually_exclusive_group(required=True)
    switch.add_argument("--enable", action="store_true")
    switch.add_argument("--disable", action="store_true")
    house.add_argument("--allow-missing", action="append", default=[], metavar="COUNTY")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings, sources = load_config(args.config)
        if args.command == "list-sources":
            for source in sources.values():
                print(
                    json.dumps(
                        {
                            "source_id": source.source_id,
                            "state": source.state,
                            "election_date": source.election_date,
                            "url": source.url,
                        }
                    )
                )
            return 0
        if args.source and args.source not in sources:
            raise ValueError(f"Unknown source: {args.source}; use list-sources")
        if args.command in ("import-county", "county-template"):
            from election_pipeline.county_import import import_county, write_template

            if bool(args.part) == bool(args.file):
                raise ValueError(
                    "Give the county's file (--file), or one --part for each of its files"
                )
            files = dict(part.split("=", 1) for part in args.part) if args.part else args.file
            if args.command == "county-template":
                result = write_template(sources[args.source], args.county, files, args.output)
            else:
                result = import_county(
                    sources[args.source],
                    settings,
                    args.data_dir,
                    args.county,
                    files,
                    args.review_json,
                )
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.command == "convert-import":
            from election_pipeline.county_import import convert_import

            result = convert_import(sources[args.source], settings, args.data_dir, args.raw_sha256)
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.command == "ms-house":
            from election_pipeline.county_import import set_house

            result = set_house(
                sources[args.source], settings, args.data_dir, args.enable, args.allow_missing
            )
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.command == "run":
            from election_pipeline.workflow import run_source

            result = run_source(
                sources[args.source],
                settings,
                args.data_dir,
                root=args.project_root,
                env_file=args.env_file,
                status=args.status,
                replay_sha256=args.replay_sha256,
                publish_replay=args.publish_replay,
                reference=args.reference,
                prepare_only=args.prepare_only,
            )

            print(json.dumps(result, sort_keys=True))

            successful_outcomes = {
                "succeeded",
                "already_current",
                "replayed_not_published",
                "not_due",
                "awaiting_publication",
                "validated",
            }
            return int(result["outcome"] not in successful_outcomes)

        if args.command == "load":
            try:
                from election_pipeline.database import (
                    connection_settings,
                    load_parsed,
                )
            except ImportError as error:
                raise ValueError(
                    'Install PostgreSQL dependencies: pip install -e ".[postgres]"'
                ) from error

            result = load_parsed(
                sources[args.source],
                settings,
                args.data_dir,
                args.parsed_dir,
                connection_settings(args.env_file),
            )

            print(json.dumps(result, sort_keys=True))
            return int(result["outcome"] == "failed")
        if args.command == "parse":
            result = parse_source(
                sources[args.source],
                settings,
                args.data_dir,
                sha256=args.sha256,
                reference=args.reference,
            )

            print(json.dumps(result, sort_keys=True))

            return int(
                result["outcome"] == "validation_failed"
                or result.get("reference_comparison", {}).get("status") == "mismatch"
            )
        selected = [sources[args.source]] if args.source else list(sources.values())
        exit_code = 0
        for source in selected:
            try:
                result = collect_source(
                    source,
                    settings,
                    args.data_dir,
                    force_download=args.force_download,
                )
            except (OSError, ValueError) as error:
                result = {
                    "source_id": source.source_id,
                    "outcome": "local_error",
                    "error": str(error),
                }
            print(json.dumps(result, sort_keys=True))
            if result["outcome"] not in {
                "downloaded",
                "unchanged",
                "not_due",
                "awaiting_publication",
            }:
                exit_code = 1
        return exit_code
    except (OSError, ValueError, TypeError) as error:
        print(json.dumps({"outcome": "configuration_error", "error": str(error)}), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print(json.dumps({"outcome": "interrupted"}), file=sys.stderr)
        return 130
