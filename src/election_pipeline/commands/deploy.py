"""Operate the production deployment: the worker cycle, releases, sources and dashboard."""

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from dotenv import dotenv_values

from election_pipeline.database import connect
from election_pipeline.deployment import (
    activation,
    adopt,
    catalog,
    catalog_edits,
    containers,
    county_imports,
    dashboard,
    golive,
    lifecycle,
    production,
    reclassify,
    releases,
    rename,
    reproduction,
    retire,
    worker,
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
    relabeller = sub.add_parser(
        "reclassify-publications",
        help="Relabel a source's earlier test publications as unofficial "
        "(a dry run unless --apply)",
    )
    relabeller.add_argument("--source", required=True)
    relabeller.add_argument(
        "--apply", action="store_true", help="Relabel them; without this, nothing changes"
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


class Context:
    """What every subcommand handler needs: its arguments and the deployment's settings."""

    def __init__(self, args, config, prod):
        self.args = args
        self.config = config
        self.prod = prod
        self.path = Path(config["CATALOG_FILE"])
        self.state = Path(config["CONTROL_STATE_DIR"])

    def writer(self):
        return production.db_settings(self.prod, writer=True)


def attestation(args):
    """The attested-by record a certification carries, stamped now."""
    return {
        "evidence_url": args.evidence_url,
        "certified_on": args.certified_on,
        "attested_by": args.attested_by,
        "attested_at": datetime.now(timezone.utc).isoformat(),
    }


def do_status(ctx):
    value = catalog.read(ctx.path)
    return {
        "generation": value["generation"],
        "release": value["release"]["revision"],
        "dashboard": value["dashboard"]["name"],
        "sources": {
            n: {k: e[k] for k in ("acquisition", "enabled", "public", "status")}
            for n, e in value["sources"].items()
        },
    }


def do_release(ctx):
    a = ctx.args
    return releases.release(
        ctx.path, a.release, a.image, ctx.prod, ctx.config, a.moved_source, a.check_all
    )


def do_rollback_release(ctx):
    return releases.rollback_release(ctx.path, ctx.config)


def do_reproduce(ctx):
    a = ctx.args
    return reproduction.reproduce(ctx.path, ctx.prod, ctx.config, a.source, a.check_all)


def do_prepare(ctx):
    return lifecycle.prepare(ctx.path, ctx.args.source, ctx.prod, ctx.config)


def do_promote(ctx):
    return lifecycle.promote(ctx.path, ctx.args.source, ctx.prod, ctx.config)


def do_register(ctx):
    return lifecycle.register(ctx.path, ctx.args.source)


def do_disable(ctx):
    return lifecycle.disable(ctx.path, ctx.args.source)


def do_pause(ctx):
    return catalog_edits.pause(ctx.path, ctx.args.source, True)


def do_resume(ctx):
    return catalog_edits.pause(ctx.path, ctx.args.source, False)


def do_final(ctx):
    return catalog_edits.mark_final(ctx.path, ctx.args.source)


def do_convert_import(ctx):
    return county_imports.convert_import(ctx.path, ctx.args.source, ctx.prod, ctx.config)


def do_set_acquisition(ctx):
    return catalog_edits.set_acquisition(ctx.path, ctx.args.source)


def do_rename_source(ctx):
    a = ctx.args
    backups = ctx.config.get("BACKUP_DIR", rename.BACKUPS)
    settings = ctx.writer()
    if a.apply:
        return rename.apply(
            settings,
            ctx.path,
            ctx.prod["DATA_DIR"],
            ctx.state,
            a.old,
            a.new,
            backups_dir=backups,
            require_idle=production.require_no_backup,
        )
    with connect(settings) as conn:
        return rename.plan(conn, ctx.path, ctx.prod["DATA_DIR"], ctx.state, a.old, a.new, backups)


def adoption_job(ctx):
    """The function that runs one snapshot's adoption in a job container of the live release."""
    image = catalog.read(ctx.path)["release"]["image_id"]

    def job(source_id, sha256, status, after):
        arguments = ["scripts/run_adopt.py", "--source", source_id]
        arguments += ["--sha256", sha256, "--status", status]
        arguments += ["--after", after] if after else []
        try:
            output = containers.run_job(
                image,
                ctx.prod,
                ctx.config,
                arguments,
                timeout=int(ctx.config.get("JOB_TIMEOUT", "240")),
            )
        except Exception as error:
            raise RuntimeError(production.redacted(str(error), ctx.prod)) from None
        return [json.loads(x) for x in output.splitlines() if x.startswith("{")][-1]

    return job


def do_adopt_history(ctx):
    a = ctx.args
    data = ctx.prod["DATA_DIR"]
    settings = ctx.writer()
    if a.apply:
        return adopt.apply(
            settings,
            data,
            ctx.state,
            a.old,
            a.new,
            adoption_job(ctx),
            limit=a.limit,
            require_idle=production.require_no_backup,
            changed_only=a.changed_only,
        )
    with connect(settings) as conn:
        return adopt.plan(conn, data, a.old, a.new, a.changed_only)


def do_retire_source(ctx):
    a = ctx.args
    settings = ctx.writer()
    if a.restore:
        return retire.restore(settings, a.old)
    if not a.new:
        raise ValueError("Name the source that replaced it with --into")
    configured = set(catalog.configured())
    known = set(catalog.read(ctx.path)["sources"])
    data = ctx.prod["DATA_DIR"]
    if a.apply:
        return retire.apply(
            settings,
            a.old,
            a.new,
            configured,
            known,
            data,
            changed_only=a.changed_only,
            leave_unadopted=a.leave_unadopted,
        )
    with connect(settings) as conn:
        return retire.plan(conn, a.old, a.new, configured, known, data, a.changed_only)


def do_reclassify_publications(ctx):
    if ctx.args.apply:
        return reclassify.apply(ctx.writer(), ctx.args.source)
    with connect(ctx.writer()) as conn:
        return reclassify.plan(conn, ctx.args.source)


def do_edit_catalog(ctx):
    operations = json.loads(ctx.args.plan.read_text(encoding="utf-8"))
    return catalog_edits.edit_catalog(ctx.path, operations, apply=ctx.args.apply)


def do_mark_unofficial(ctx):
    return catalog_edits.mark_unofficial(ctx.path, ctx.args.source)


def do_certify(ctx):
    a = ctx.args
    attested = certified = None
    if a.certified_file:
        certified = {
            "file": a.certified_file,
            "sha256": a.sha256,
            "downloaded_at": a.downloaded_at,
            "name": a.certified_name,
        }
    if a.approve_snapshot or a.certified_file:
        attested = attestation(a)
        if a.pending_contest:
            attested["pending_contests"] = sorted(set(a.pending_contest))
        if a.pending_note:
            attested["pending_note"] = a.pending_note
    elif a.pending_contest or a.pending_note:
        raise ValueError("Pending races go with an attested certification, not a feed's")
    return lifecycle.certify(
        ctx.path,
        a.source,
        ctx.prod,
        ctx.config,
        approve=a.approve_snapshot,
        certified=certified,
        attested=attested,
    )


def do_import_county(ctx):
    a = ctx.args
    if bool(a.part) == bool(a.file):
        raise ValueError("Give the county's --file, or one --part for each of its files")
    files = dict(part.split("=", 1) for part in a.part) if a.part else a.file
    return county_imports.import_county(
        ctx.path, a.county, files, a.review_json, ctx.prod, ctx.config, a.source
    )


def do_county_final(ctx):
    return catalog_edits.county_final(ctx.path, ctx.args.county)


def do_ms_house(ctx):
    a = ctx.args
    return county_imports.ms_house(ctx.path, a.enable, a.allow_missing, ctx.prod, ctx.config)


def do_go_live(ctx):
    a = ctx.args
    acquire = None
    if a.manual_file:
        acquire = {
            "file": a.manual_file,
            "sha256": a.sha256,
            "downloaded_at": a.downloaded_at,
            "generated_at": a.generated_at,
            "certified": a.certified_name,
            "attested": attestation(a) if a.certified_name else None,
        }
    return golive.go_live(
        ctx.path,
        a.source,
        ctx.prod,
        ctx.config,
        acquire=acquire,
        final=a.final,
        stop_before_activation=a.stop_before_activation,
    )


def do_start_dashboard(ctx):
    return activation.start_dashboard(ctx.path, ctx.args.source, ctx.prod, ctx.config)


def do_activate(ctx):
    a = ctx.args
    candidate = json.loads(
        (ctx.state / f"candidate-{a.candidate}.json").read_text(encoding="utf-8")
    )
    report = json.loads(a.restore_report.read_text(encoding="utf-8")) if a.restore_report else {}
    return activation.activate(ctx.path, candidate, report, ctx.config)


def do_rollback_dashboard(ctx):
    return activation.rollback_dashboard(ctx.path, ctx.config)


def do_recover_handoff(ctx):
    with catalog.locked(ctx.path, exclusive=True):
        dashboard.recover(ctx.state / "handoff.json")
    return {"outcome": "recovered"}


def do_discard_dashboard(ctx):
    dashboard.stop_unused(ctx.args.name, catalog.read(ctx.path))
    return {"outcome": "discarded"}


def do_run(ctx):
    """One worker cycle; its exit code is the command's, and it prints its own report."""
    # systemd prevents overlapping cycles; this lock also covers manual invocations.
    with catalog.locked(ctx.state / "worker.json", exclusive=True, nonblocking=True):
        return worker.run_enabled(ctx.path, ctx.prod, ctx.config)


# Every subcommand's handler, keyed by its name. A handler returns the result to print as JSON.
HANDLERS = {
    "status": do_status,
    "release": do_release,
    "rollback-release": do_rollback_release,
    "reproduce": do_reproduce,
    "prepare": do_prepare,
    "promote": do_promote,
    "register": do_register,
    "disable": do_disable,
    "pause": do_pause,
    "resume": do_resume,
    "final": do_final,
    "convert-import": do_convert_import,
    "set-acquisition": do_set_acquisition,
    "rename-source": do_rename_source,
    "adopt-history": do_adopt_history,
    "retire-source": do_retire_source,
    "reclassify-publications": do_reclassify_publications,
    "edit-catalog": do_edit_catalog,
    "mark-unofficial": do_mark_unofficial,
    "certify": do_certify,
    "import-county": do_import_county,
    "county-final": do_county_final,
    "ms-house": do_ms_house,
    "go-live": do_go_live,
    "start-dashboard": do_start_dashboard,
    "activate": do_activate,
    "rollback-dashboard": do_rollback_dashboard,
    "recover-handoff": do_recover_handoff,
    "discard-dashboard": do_discard_dashboard,
}


def main():
    args = build_parser().parse_args()
    config = dict(dotenv_values(args.config, interpolate=False))
    prod = dict(dotenv_values(config["PRODUCTION_ENV"], interpolate=False))
    ctx = Context(args, config, prod)
    ctx.state.mkdir(parents=True, exist_ok=True, mode=0o755)
    os.umask(0o077)
    try:
        if args.action == "run":
            return do_run(ctx)
        result = HANDLERS[args.action](ctx)
        print(json.dumps(result, indent=2), flush=True)
        return 0
    except Exception as error:
        print(
            json.dumps({"outcome": "failed", "error": production.redacted(str(error), prod)}),
            flush=True,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
