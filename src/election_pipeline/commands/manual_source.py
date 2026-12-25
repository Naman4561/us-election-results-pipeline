"""Operate manual official snapshots through the production deployment catalog."""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from dotenv import dotenv_values

from election_pipeline.deployment.manual import configure, mark_final, operate


def build_parser():
    """The command's parser; the command reference is generated from it."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, default=Path("/etc/election-pipeline/deployment.env")
    )
    sub = parser.add_subparsers(dest="action", required=True)
    setup = sub.add_parser("configure", help="Set a manual source's freshness limit and final flag")
    setup.add_argument("--source", required=True)
    setup.add_argument(
        "--max-age-hours", type=int, help="Override the election definition's freshness limit"
    )
    setup.add_argument(
        "--final",
        action="store_true",
        default=None,
        help="The source no longer updates (default: the election definition's)",
    )
    local = sub.add_parser(
        "import",
        help="Import an official file saved by hand and prepare a private candidate "
        "(with --publish, publish it)",
    )
    local.add_argument("--source", required=True)
    local.add_argument("--file", type=Path, required=True)
    local.add_argument("--sha256", required=True)
    local.add_argument("--downloaded-at", required=True)
    local.add_argument("--publish", action="store_true")
    local.add_argument(
        "--generated-at",
        help="The report time the state's site showed (ISO, with zone), for a file that "
        "prints none",
    )
    local.add_argument(
        "--certified-name",
        help="Import the state's certified file under this name (certified-<format>)",
    )
    local.add_argument("--evidence-url", help="The state's certification notice or file")
    local.add_argument("--certified-on", help="The state's certification date (YYYY-MM-DD)")
    local.add_argument("--attested-by", help="Who checked and attests, as they sign")
    local.add_argument(
        "--pending-contest",
        action="append",
        help="A race the state has not certified yet (repeatable); it is shown as unofficial",
    )
    local.add_argument("--pending-note", help="Why they are pending, in a few words")
    promote = sub.add_parser("promote", help="Publish a manual source's prepared candidate")
    promote.add_argument("--source", required=True)
    final = sub.add_parser(
        "final", help="Mark a manual source final: its issuer posts nothing more before certifying"
    )
    final.add_argument("--source", required=True)
    return parser


def main():
    args = build_parser().parse_args()
    config = dict(dotenv_values(args.config, interpolate=False))
    prod = dict(dotenv_values(config["PRODUCTION_ENV"], interpolate=False))
    try:
        path = Path(config["CATALOG_FILE"])
        if args.action == "configure":
            result = configure(
                path,
                args.source,
                max_age_seconds=args.max_age_hours * 3600 if args.max_age_hours else None,
                final=args.final,
            )
        elif args.action == "final":
            result = mark_final(path, args.source)
        elif (
            args.action == "import"
            and (args.pending_contest or args.pending_note)
            and not (args.certified_name and args.pending_contest)
        ):
            raise ValueError("Pending races are named with a certified file, and a note with them")
        else:
            kwargs = (
                {"promote": True}
                if args.action == "promote"
                else {
                    "file": args.file,
                    "sha256": args.sha256,
                    "downloaded_at": args.downloaded_at,
                    "publish": args.publish,
                    "generated_at": args.generated_at,
                    "certified": args.certified_name,
                    "attested": {
                        "evidence_url": args.evidence_url,
                        "certified_on": args.certified_on,
                        "attested_by": args.attested_by,
                        "attested_at": datetime.now(timezone.utc).isoformat(),
                        **(
                            {"pending_contests": sorted(set(args.pending_contest))}
                            if args.pending_contest
                            else {}
                        ),
                        **({"pending_note": args.pending_note} if args.pending_note else {}),
                    }
                    if args.certified_name
                    else None,
                }
            )
            result = operate(path, args.source, prod, config, **kwargs)
    except Exception as error:
        result = {"outcome": "failed", "error": str(error)}
    text = json.dumps(result, indent=2)
    for key, value in prod.items():
        if "PASSWORD" in key and value:
            text = text.replace(value, "[redacted]")
    print(text, flush=True)
    return 1 if result["outcome"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
