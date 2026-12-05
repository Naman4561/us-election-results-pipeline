"""Operate the production deployment: the worker cycle, releases, sources and dashboard."""

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from dotenv import dotenv_values

from election_pipeline.database import connect
from election_pipeline.deployment import (
    adopt,
    catalog,
    containers,
    control,
    dashboard,
    golive,
    rename,
    retire,
)


def build_parser():
    """The command's parser; the command reference is generated from it."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, default=Path("/etc/election-pipeline/deployment.env")
    )
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("run", help="One worker cycle over every enabled HTTP source")
    sub.add_parser("status", help="Show the release, the dashboard and each source's flags")
    staged = sub.add_parser("release", help="Make a staged release current")
    staged.add_argument("--release", type=Path, required=True)
    staged.add_argument("--image", required=True)
    staged.add_argument(
        "--moved-source",
        action="append",
        default=[],
        help="A source whose address this release changes; it has no snapshot to check yet",
    )
    staged.add_argument(
        "--check-all",
        action="store_true",
        help="Check every source, even one whose check passed before with the same inputs",
    )
    sub.add_parser(
        "rollback-release", help="Return the worker to the previous release (migrations stay)"
    )
    reproduce = sub.add_parser(
        "reproduce", help="Re-create live publications from their raw snapshots and compare"
    )
    reproduce.add_argument(
        "--source", action="append", help="Only this source (repeatable); not recorded as latest"
    )
    reproduce.add_argument(
        "--check-all", action="store_true", help="Run every source, even one that reproduced"
    )
    for name, description in (
        ("register", "Add a source new since cutover to the catalog, disabled and private"),
        ("prepare", "Collect, parse, load and build a source's first release; publish nothing"),
        ("promote", "Publish a prepared source's first release, still private"),
        ("disable", "Stop collecting a private source"),
        ("pause", "Stop collecting a source; its last publication stays public"),
        ("resume", "Start collecting a paused source again"),
        ("final", "Mark a paused source's results final until the state certifies them"),
        ("mark-unofficial", "Move a source from test to unofficial status"),
        ("set-acquisition", "Move a source to the acquisition mode its definition declares"),
        ("convert-import", "Move a source imported as one zip by hand to its county bundle"),
    ):
        sub.add_parser(name, help=description).add_argument("--source", required=True)
    editor = sub.add_parser(
        "edit-catalog",
        help="Check, and with --apply make, a planned edit of the catalog's sources",
    )
    editor.add_argument("--plan", type=Path, required=True, help="A JSON list of operations")
    editor.add_argument(
        "--apply", action="store_true", help="Write it; without this, show before and after"
    )
    renamer = sub.add_parser(
        "rename-source",
        help="Rename a source with its history (a dry run unless --apply)",
    )
    renamer.add_argument("--from", dest="old", required=True, help="The source's id now")
    renamer.add_argument("--to", dest="new", required=True, help="The id it takes")
    renamer.add_argument(
        "--apply",
        action="store_true",
        help="Rename it (the worker held, from the release that names the new id); "
        "without this, nothing changes",
    )
    adopter = sub.add_parser(
        "adopt-history",
        help="Adopt a retired source's snapshots as history of the one that replaced it "
        "(a dry run unless --apply)",
    )
    adopter.add_argument("--from", dest="old", required=True, help="The retired source's id")
    adopter.add_argument("--into", dest="new", required=True, help="The current source's id")
    adopter.add_argument(
        "--apply",
        action="store_true",
        help="Adopt it (the worker held); without this, nothing changes",
    )
    adopter.add_argument(
        "--changed-only",
        action="store_true",
        help="Adopt only the snapshots whose vote totals differ from the snapshot before",
    )
    adopter.add_argument(
        "--limit", type=int, help="Stop after trying this many snapshots (run again to continue)"
    )
    retirer = sub.add_parser(
        "retire-source",
        help="Take a replaced source's id out of the live publications, keeping its history "
        "(a dry run unless --apply)",
    )
    retirer.add_argument("--from", dest="old", required=True, help="The replaced source's id")
    retirer.add_argument("--into", dest="new", help="The source that replaced it")
    mode = retirer.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply", action="store_true", help="Retire it; without this, nothing changes"
    )
    mode.add_argument("--restore", action="store_true", help="Undo its retirement")
    retirer.add_argument(
        "--changed-only",
        action="store_true",
        help="Judge what is left to adopt as `adopt-history --changed-only` does",
    )
    retirer.add_argument(
        "--leave-unadopted",
        action="store_true",
        help="Retire even though snapshots that could be adopted are left in the old id",
    )
    certify = sub.add_parser("certify", help="Publish a source's certified results")
    certify.add_argument("--source", required=True)
    certify.add_argument(
        "--approve-snapshot",
        metavar="RAW_SHA256",
        help="Attest that this published snapshot is the state's certified result",
    )
    certify.add_argument(
        "--certified-file",
        type=Path,
        help="Import the state's certified file, placed under the data inbox",
    )
    certify.add_argument("--certified-name", default="certified-results.csv")
    certify.add_argument("--sha256", help="The certified file's SHA-256 where downloaded")
    certify.add_argument("--downloaded-at", help="When it was downloaded (UTC, ISO 8601)")
    certify.add_argument("--evidence-url", help="The state's certification notice or file")
    certify.add_argument("--certified-on", help="The state's certification date (YYYY-MM-DD)")
    certify.add_argument("--attested-by", help="Who checked and attests, as they sign")
    certify.add_argument(
        "--pending-contest",
        action="append",
        default=[],
        metavar="CONTEST",
        help="A race the state has not certified (a recount), e.g. MN-US-HOU-01; repeat for each",
    )
    certify.add_argument("--pending-note", help="Why they are pending, in a few words")
    county = sub.add_parser(
        "import-county", help="Import a county's saved report (Mississippi's, or --source's)"
    )
    county.add_argument("--source", help="The state's source; Mississippi's if not given")
    county.add_argument("--county", required=True)
    county.add_argument("--file", type=Path)
    county.add_argument(
        "--part",
        action="append",
        default=[],
        metavar="ROLE=PATH",
        help="A file of a county that posts several (instead of --file)",
    )
    county.add_argument("--review-json", type=Path, required=True)
    sub.add_parser(
        "county-final",
        help="A Mississippi county's manual snapshot is its last before certification",
    ).add_argument("--county", required=True)
    house = sub.add_parser(
        "ms-house", help="Turn Mississippi's House districts (certified county recaps) on/off"
    )
    switch = house.add_mutually_exclusive_group(required=True)
    switch.add_argument("--enable", action="store_true")
    switch.add_argument("--disable", action="store_true")
    house.add_argument(
        "--allow-missing",
        action="append",
        default=[],
        metavar="COUNTY",
        help="A county without a certified recap yet; its district is shown as partial",
    )
    live = sub.add_parser(
        "go-live",
        help="Take a source from registration to public, gate by gate; run it again to resume",
    )
    live.add_argument("--source", required=True)
    live.add_argument(
        "--stop-before-activation",
        action="store_true",
        help="Leave a checked private dashboard to look at; run again without it to activate",
    )
    live.add_argument(
        "--manual-file",
        type=Path,
        help="A manual source's first file, under the data inbox (switches it to manual imports)",
    )
    live.add_argument("--sha256", help="The file's SHA-256 where it was downloaded")
    live.add_argument("--downloaded-at", help="When it was downloaded (UTC, ISO 8601)")
    live.add_argument("--generated-at", help="The report time the state's site showed")
    live.add_argument("--final", action="store_true", help="Its issuer posts nothing more")
    live.add_argument("--certified-name", help="Import the state's certified file under this name")
    live.add_argument("--evidence-url", help="The state's certification notice or file")
    live.add_argument("--certified-on", help="The state's certification date (YYYY-MM-DD)")
    live.add_argument("--attested-by", help="Who checked and attests, as they sign")
    start = sub.add_parser("start-dashboard", help="A private candidate from the release")
    start.add_argument("--source", action="append", default=[], help="Also make public")
    activate = sub.add_parser("activate", help="Make a checked dashboard candidate the public one")
    activate.add_argument("--candidate", required=True)
    activate.add_argument("--restore-report", type=Path)
    sub.add_parser("rollback-dashboard", help="Restore the previous dashboard and source flags")
    sub.add_parser("recover-handoff", help="Finish or undo an interrupted dashboard switch")
    sub.add_parser("discard-dashboard", help="Remove an unused dashboard candidate").add_argument(
        "--name", required=True
    )
    return parser


def main():
    args = build_parser().parse_args()
    config = dict(dotenv_values(args.config, interpolate=False))
    prod = dict(dotenv_values(config["PRODUCTION_ENV"], interpolate=False))
    path = Path(config["CATALOG_FILE"])
    state = Path(config["CONTROL_STATE_DIR"])
    state.mkdir(parents=True, exist_ok=True, mode=0o755)
    os.umask(0o077)
    try:
        action = args.action
        if action == "run":
            # systemd prevents overlapping cycles; this lock also covers manual invocations.
            with catalog.locked(state / "worker.json", exclusive=True, nonblocking=True):
                return control.run_enabled(path, prod, config)
        if action == "status":
            value = catalog.read(path)
            result = {
                "generation": value["generation"],
                "release": value["release"]["revision"],
                "dashboard": value["dashboard"]["name"],
                "sources": {
                    n: {k: e[k] for k in ("acquisition", "enabled", "public", "status")}
                    for n, e in value["sources"].items()
                },
            }
        elif action == "release":
            result = control.release(
                path, args.release, args.image, prod, config, args.moved_source, args.check_all
            )
        elif action == "rollback-release":
            result = control.rollback_release(path, config)
        elif action == "reproduce":
            result = control.reproduce(path, prod, config, args.source, args.check_all)
        elif action in ("prepare", "promote"):
            result = getattr(control, action)(path, args.source, prod, config)
        elif action == "register":
            result = control.register(path, args.source)
        elif action == "disable":
            result = control.disable(path, args.source)
        elif action in ("pause", "resume"):
            result = control.pause(path, args.source, action == "pause")
        elif action == "final":
            result = control.mark_final(path, args.source)
        elif action == "convert-import":
            result = control.convert_import(path, args.source, prod, config)
        elif action == "set-acquisition":
            result = control.set_acquisition(path, args.source)
        elif action == "rename-source":
            backups = config.get("BACKUP_DIR", rename.BACKUPS)
            settings = control.db_settings(prod, writer=True)
            if args.apply:
                result = rename.apply(
                    settings,
                    path,
                    prod["DATA_DIR"],
                    state,
                    args.old,
                    args.new,
                    backups_dir=backups,
                    require_idle=control.require_no_backup,
                )
            else:
                with connect(settings) as conn:
                    result = rename.plan(
                        conn, path, prod["DATA_DIR"], state, args.old, args.new, backups
                    )
        elif action == "adopt-history":
            settings = control.db_settings(prod, writer=True)
            if args.apply:
                image = catalog.read(path)["release"]["image_id"]

                def job(source_id, sha256, status, after):
                    arguments = ["scripts/run_adopt.py", "--source", source_id]
                    arguments += ["--sha256", sha256, "--status", status]
                    arguments += ["--after", after] if after else []
                    try:
                        output = containers.run_job(
                            image,
                            prod,
                            config,
                            arguments,
                            timeout=int(config.get("JOB_TIMEOUT", "240")),
                        )
                    except Exception as error:
                        raise RuntimeError(control.redacted(str(error), prod)) from None
                    return [json.loads(x) for x in output.splitlines() if x.startswith("{")][-1]

                result = adopt.apply(
                    settings,
                    prod["DATA_DIR"],
                    state,
                    args.old,
                    args.new,
                    job,
                    limit=args.limit,
                    require_idle=control.require_no_backup,
                    changed_only=args.changed_only,
                )
            else:
                with connect(settings) as conn:
                    result = adopt.plan(
                        conn, prod["DATA_DIR"], args.old, args.new, args.changed_only
                    )
        elif action == "retire-source":
            settings = control.db_settings(prod, writer=True)
            if args.restore:
                result = retire.restore(settings, args.old)
            else:
                if not args.new:
                    raise ValueError("Name the source that replaced it with --into")
                configured, known = set(catalog.configured()), set(catalog.read(path)["sources"])
                if args.apply:
                    result = retire.apply(
                        settings,
                        args.old,
                        args.new,
                        configured,
                        known,
                        prod["DATA_DIR"],
                        changed_only=args.changed_only,
                        leave_unadopted=args.leave_unadopted,
                    )
                else:
                    with connect(settings) as conn:
                        result = retire.plan(
                            conn,
                            args.old,
                            args.new,
                            configured,
                            known,
                            prod["DATA_DIR"],
                            args.changed_only,
                        )
        elif action == "edit-catalog":
            operations = json.loads(args.plan.read_text(encoding="utf-8"))
            result = control.edit_catalog(path, operations, apply=args.apply)
        elif action == "mark-unofficial":
            result = control.mark_unofficial(path, args.source)
        elif action == "certify":
            attested = certified = None
            if args.certified_file:
                certified = {
                    "file": args.certified_file,
                    "sha256": args.sha256,
                    "downloaded_at": args.downloaded_at,
                    "name": args.certified_name,
                }
            if args.approve_snapshot or args.certified_file:
                attested = {
                    "evidence_url": args.evidence_url,
                    "certified_on": args.certified_on,
                    "attested_by": args.attested_by,
                    "attested_at": datetime.now(timezone.utc).isoformat(),
                }
                if args.pending_contest:
                    attested["pending_contests"] = sorted(set(args.pending_contest))
                if args.pending_note:
                    attested["pending_note"] = args.pending_note
            elif args.pending_contest or args.pending_note:
                raise ValueError("Pending races go with an attested certification, not a feed's")
            result = control.certify(
                path,
                args.source,
                prod,
                config,
                approve=args.approve_snapshot,
                certified=certified,
                attested=attested,
            )
        elif action == "import-county":
            if bool(args.part) == bool(args.file):
                raise ValueError("Give the county's --file, or one --part for each of its files")
            files = dict(part.split("=", 1) for part in args.part) if args.part else args.file
            result = control.import_county(
                path, args.county, files, args.review_json, prod, config, args.source
            )
        elif action == "county-final":
            result = control.county_final(path, args.county)
        elif action == "ms-house":
            result = control.ms_house(path, args.enable, args.allow_missing, prod, config)
        elif action == "go-live":
            acquire = None
            if args.manual_file:
                acquire = {
                    "file": args.manual_file,
                    "sha256": args.sha256,
                    "downloaded_at": args.downloaded_at,
                    "generated_at": args.generated_at,
                    "certified": args.certified_name,
                    "attested": {
                        "evidence_url": args.evidence_url,
                        "certified_on": args.certified_on,
                        "attested_by": args.attested_by,
                        "attested_at": datetime.now(timezone.utc).isoformat(),
                    }
                    if args.certified_name
                    else None,
                }
            result = golive.go_live(
                path,
                args.source,
                prod,
                config,
                acquire=acquire,
                final=args.final,
                stop_before_activation=args.stop_before_activation,
            )
        elif action == "start-dashboard":
            result = control.start_dashboard(path, args.source, prod, config)
        elif action == "activate":
            candidate = json.loads(
                (state / f"candidate-{args.candidate}.json").read_text(encoding="utf-8")
            )
            report = (
                json.loads(args.restore_report.read_text(encoding="utf-8"))
                if args.restore_report
                else {}
            )
            result = control.activate(path, candidate, report, config)
        elif action == "rollback-dashboard":
            result = control.rollback_dashboard(path, config)
        elif action == "recover-handoff":
            with catalog.locked(path, exclusive=True):
                dashboard.recover(state / "handoff.json")
            result = {"outcome": "recovered"}
        else:
            dashboard.stop_unused(args.name, catalog.read(path))
            result = {"outcome": "discarded"}
        print(json.dumps(result, indent=2), flush=True)
        return 0
    except Exception as error:
        print(
            json.dumps({"outcome": "failed", "error": control.redacted(str(error), prod)}),
            flush=True,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
