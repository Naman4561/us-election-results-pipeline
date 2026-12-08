"""Rehearse a release's data moves (adopt-history, rename-source) on a restored copy of production.

Never on production: ``prepare`` restores the newest backup's database into a scratch database
beside the live one, hard-links the raw files and copies the rest of the data directory, and writes
a private pair of configuration files that name only the scratch copies. ``run`` then drives
``deploy adopt-history`` over them, timed. ``cleanup`` removes everything. Run it with
``scripts/rehearse_release.sh``, which stages the checkout and the image first
(docs/architecture/rehearsal.md).
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

from dotenv import dotenv_values
from psycopg import sql

from election_pipeline.commands import production_recovery as recovery_command
from election_pipeline.database import connect
from election_pipeline.deployment import catalog, production
from election_pipeline.migrations import migrate
from election_pipeline.paths import repo_root
from election_pipeline.recovery import docker_command
from election_pipeline.storage import atomic_json

HOME = Path("/srv/election-pipeline/rehearsal")
PRODUCTION = Path("/etc/election-pipeline/production.env")
DEPLOYMENT = Path("/etc/election-pipeline/deployment.env")
BACKUP_ENV = Path("/etc/election-pipeline/backup.env")
REVISION = re.compile(r"[0-9a-f]{40}")
# Smallest first, so a problem shows before the long Nebraska run.
HISTORY = ("mn", "tx", "ms", "nc", "ne")
FREE_BYTES = 12 * 1024**3
KEPT_BYTES = 4 * 1024**3  # what a copy (not a link) of the other data may take
LINKED = ("raw", "metadata", "parsed", "publications")  # written once (recovery.py)


def names(revision):
    """Every name a rehearsal uses, all derived from its revision."""
    if not REVISION.fullmatch(revision):
        raise ValueError("Give the full 40-character revision")
    short = revision[:12]
    return {
        "work": HOME / short,
        "database": f"election_rehearsal_{short}",
        "checkout": Path("/opt/election-rehearsal") / revision,
    }


def check_scratch(prod, scratch, live):
    """Refuse to go on if anything the rehearsal will write is production's."""
    if scratch["POSTGRES_DB"] == live["POSTGRES_DB"] or not scratch["POSTGRES_DB"].startswith(
        "election_rehearsal_"
    ):
        raise ValueError("The scratch database is not a rehearsal database")
    if Path(scratch["DATA_DIR"]).resolve().parent.parent != HOME.resolve():
        raise ValueError("The scratch data directory is not under the rehearsal directory")
    if Path(scratch["DATA_DIR"]).resolve() == Path(live["DATA_DIR"]).resolve():
        raise ValueError("The scratch data directory is production's")
    for key in ("CATALOG_FILE", "CONTROL_STATE_DIR", "BACKUP_DIR"):
        if HOME.resolve() not in Path(prod[key]).resolve().parents:
            raise ValueError(f"{key} is not under the rehearsal directory")


def size(path):
    return int(subprocess.check_output(["du", "-sb", str(path)], text=True).split()[0])


def prepare(args):
    revision = args.revision
    found = names(revision)
    work, database, checkout = found["work"], found["database"], found["checkout"]
    live, deployment = dict(dotenv_values(PRODUCTION)), dict(dotenv_values(DEPLOYMENT))
    free = shutil.disk_usage(HOME.parent).free
    if free < FREE_BYTES:
        raise ValueError(
            f"Only {free // 1024**3} GB free; a rehearsal needs {FREE_BYTES // 1024**3}"
        )
    if work.exists():
        raise ValueError(f"{work} exists: clean up the earlier rehearsal first")
    live_data = Path(live["DATA_DIR"])
    kept = sum(size(p) for p in live_data.iterdir() if p.name not in LINKED)
    if kept > KEPT_BYTES:
        raise ValueError(f"The data to copy is {kept // 1024**2} MB: too big to copy")
    work.mkdir(parents=True, mode=0o700)
    for sub in ("state", "backups", "reports"):
        (work / sub).mkdir(mode=0o700)

    # The newest backup: its database and the deployment catalog made at the same moment.
    backup = dict(dotenv_values(BACKUP_ENV))
    backup.setdefault("AWS_PROFILE", "election-backup")
    backup.setdefault("AWS_DEFAULT_REGION", "us-east-2")
    backup.setdefault("BACKUP_PREFIX", "election-pipeline")
    download = work / "download"
    download.mkdir(mode=0o700)
    recovery_command.download_bundle(backup, args.backup_id, download)
    bundle = download / "bundle"
    print(json.dumps({"step": "downloaded", "backup_id": args.backup_id}), flush=True)

    scratch = {**live, "POSTGRES_DB": database, "DATA_DIR": str(work / "data")}
    settings = {
        **deployment,
        "PRODUCTION_ENV": str(work / "production.env"),
        "CATALOG_FILE": str(work / "state" / "catalog.json"),
        "CONTROL_STATE_DIR": str(work / "state"),
        "BACKUP_DIR": str(work / "backups"),
    }
    check_scratch(settings, scratch, live)
    writer, reader = live["PIPELINE_DB_USER"], live["DASHBOARD_DB_USER"]
    admin = production.db_settings(live)
    with connect({**admin, "dbname": "postgres"}) as conn:
        conn.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(database))
        )
    target = {**admin, "dbname": database}
    with connect(target) as conn:
        conn.execute(
            sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(database))
        )
        conn.execute(
            sql.SQL("GRANT CONNECT, CREATE, TEMPORARY ON DATABASE {} TO {}").format(
                sql.Identifier(database), sql.Identifier(writer)
            )
        )
        conn.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(database), sql.Identifier(reader)
            )
        )
    root = repo_root()
    with (bundle / "database.dump").open("rb") as handle:
        docker_command(
            root,
            "db",
            target,
            "pg_restore",
            ["--exit-on-error", "--single-transaction", "--no-owner", "--no-privileges"]
            + ["--role=" + writer],
            stdin=handle,
            compose_args=(
                "--env-file",
                str(PRODUCTION),
                "--file",
                str(root / "compose.production.yml"),
            ),
        )
    print(json.dumps({"step": "database_restored", "database": database}), flush=True)
    with connect(production.db_settings(scratch, writer=True)) as conn:
        applied = migrate(conn, root=checkout)
    print(json.dumps({"step": "migrated", "applied": applied}), flush=True)

    # The directories whose files are written once (the backup treats them so: recovery.py) are
    # linked, not copied, except the ``latest.json`` files in them, which are rewritten. Everything
    # else is copied. A link shares production's file, so nothing that rewrites a file in place may
    # reach one: the copies below are the only files the rehearsal could rewrite.
    data = work / "data"
    data.mkdir(mode=0o755)
    for entry in live_data.iterdir():
        flag = "-al" if entry.name in LINKED else "-a"
        subprocess.run(["cp", flag, str(entry), str(data / entry.name)], check=True)
    for name in LINKED:
        for linked in sorted((data / name).rglob("latest.json")):
            linked.unlink()
            shutil.copy2(live_data / linked.relative_to(data), linked)
    print(json.dumps({"step": "data_copied", "kept_mb": kept // 1024**2}), flush=True)

    value = json.loads((bundle / "deployment-catalog.json").read_text(encoding="utf-8"))
    value["release"] = {
        "image_id": args.image_id,
        "release_path": str(checkout),
        "revision": revision,
    }
    catalog.write(work / "state" / "catalog.json", value)
    private = lambda env: "".join(f"{k}={v}\n" for k, v in env.items() if v is not None)  # noqa: E731
    for name, env in (("production.env", scratch), ("deployment.env", settings)):
        (work / name).write_text(private(env), encoding="utf-8")
        (work / name).chmod(0o600)
    shutil.rmtree(download)
    print(json.dumps({"outcome": "prepared", "work": str(work), "database": database}), flush=True)
    return 0


def deploy(revision, *arguments):
    found = names(revision)
    command = [
        str(found["checkout"] / ".venv/bin/python"),
        str(found["checkout"] / "scripts/deploy.py"),
        "--config",
        str(found["work"] / "deployment.env"),
        *arguments,
    ]
    ran = subprocess.run(
        ["nice", "-n", "10", *command], capture_output=True, text=True, check=False
    )
    text = ran.stdout.strip()
    try:
        return json.loads(text)
    except ValueError:
        return {
            "outcome": "unreadable",
            "exit": ran.returncode,
            "stdout": text[-1500:],
            "stderr": ran.stderr[-1500:],
        }


def run(args):
    found = names(args.revision)
    reports = found["work"] / "reports"
    scratch = dict(dotenv_values(found["work"] / "production.env"))
    live = dict(dotenv_values(PRODUCTION))
    settings = dict(dotenv_values(found["work"] / "deployment.env"))
    check_scratch(settings, scratch, live)
    summary = {}
    for state in args.states or HISTORY:
        old, new = f"{state}_2026_general", f"{state}_2026_general_all"
        dry = deploy(args.revision, "adopt-history", "--from", old, "--into", new)
        atomic_json(reports / f"adopt-{state}-dry.json", dry)
        entry = {
            "dry": {k: v for k, v in dry.items() if k not in ("first_observed", "last_observed")}
        }
        summary[state] = entry
        print(json.dumps({"state": state, "dry": entry["dry"]}, default=str), flush=True)
        if dry.get("conflicts") or not args.apply:
            continue
        started, rounds = time.monotonic(), []
        for _ in range(4):
            limit = ["--limit", str(args.limit)] if args.limit else []
            result = deploy(
                args.revision, "adopt-history", "--from", old, "--into", new, "--apply", *limit
            )
            rounds.append(
                {
                    "outcome": result.get("outcome"),
                    "adopted": result.get("adopted"),
                    "left": result.get("left"),
                    "failed": result.get("failed"),
                    "absent_contests": result.get("absent_contests"),
                }
            )
            print(json.dumps({"state": state, "round": rounds[-1]}, default=str), flush=True)
            if args.limit or result.get("outcome") == "adopted" or not result.get("adopted"):
                break
        entry.update(seconds=round(time.monotonic() - started), rounds=rounds)
        atomic_json(reports / "summary.json", summary)
    atomic_json(reports / "summary.json", summary)
    print(json.dumps({"outcome": "ran", "states": list(summary)}), flush=True)
    return 0


def sweep(args):
    """Parse every old snapshot of each state with the current parser, in the earlier-snapshot
    mode, and count what happens. Nothing is published, loaded or written to production: the
    archives are read where they lie and each parse's output goes to a folder that is removed."""
    from election_pipeline.parsers.scope import earlier_snapshot
    from election_pipeline.parsing import _parse
    from election_pipeline.settings import load_config

    live = dict(dotenv_values(PRODUCTION))
    data = Path(live["DATA_DIR"])
    settings, sources = load_config(repo_root() / "config")
    report = {}
    for state in args.states:
        old, source = f"{state}_2026_general", sources[f"{state}_2026_general_all"]
        files = sorted(data.glob(f"raw/{state.upper()}/*/{old}/*.zip"))
        files = files[: args.limit] if args.limit else files
        outcomes, absent, started = Counter(), Counter(), time.monotonic()
        by_age = []
        for index, path in enumerate(files):
            stats = {}
            with tempfile.TemporaryDirectory() as folder, earlier_snapshot():
                try:
                    _parse(path, source, settings, Path(folder), stats, None)
                    outcome = "parsed"
                except Exception as error:
                    outcome = "failed: " + str(error)[:110]
            outcomes[outcome] += 1
            absent.update(stats.get("absent_contests", []))
            by_age.append((index, outcome == "parsed"))
        halves = [
            sum(ok for _, ok in by_age[a:b])
            for a, b in ((0, len(by_age) // 2), (len(by_age) // 2, len(by_age)))
        ]
        report[state] = {
            "archives": len(files),
            "outcomes": dict(outcomes),
            "absent_contests": dict(absent),
            "parsed_in_older_half_and_newer_half": halves,
            "seconds": round(time.monotonic() - started),
        }
        print(json.dumps({state: report[state]}), flush=True)
    return 0


def refresh(args):
    """Move a prepared rehearsal to newer code: the checkout, the image and the catalog's release.
    The scratch database and data stay as they are (a failed adoption leaves them consistent)."""
    found = names(args.revision)
    if not REVISION.fullmatch(args.code):
        raise ValueError("Give the full 40-character code revision")
    checkout, work = found["checkout"], found["work"]
    if not (work / "state" / "catalog.json").is_file():
        raise ValueError("Prepare the rehearsal first")
    for command in (
        ["git", "-C", str(checkout), "fetch", "--quiet", "origin"],
        ["git", "-C", str(checkout), "checkout", "--quiet", "--detach", args.code],
    ):
        subprocess.run(command, check=True)
    tag = f"election-rehearsal:{args.revision}"
    subprocess.run(
        ["nice", "-n", "19", "docker", "build", "--quiet", "--build-arg", f"VCS_REF={args.code}"]
        + ["--tag", tag, str(checkout)],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    image_id = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", tag], text=True
    ).strip()
    path = work / "state" / "catalog.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    value["release"] = {**value["release"], "image_id": image_id, "revision": args.code}
    catalog.write(path, value)
    print(json.dumps({"outcome": "refreshed", "code": args.code, "image": image_id}), flush=True)
    return 0


def cleanup(args):
    found = names(args.revision)
    database = found["database"]
    if not re.fullmatch(r"election_rehearsal_[0-9a-f]{12}", database):
        raise ValueError("Not a rehearsal database")
    live = dict(dotenv_values(PRODUCTION))
    with connect({**production.db_settings(live), "dbname": "postgres"}) as conn:
        conn.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(database))
        )
    if found["work"].exists():
        if found["work"].resolve().parent != HOME.resolve():
            raise ValueError("Refusing to remove a directory outside the rehearsal directory")
        shutil.rmtree(found["work"])
    print(json.dumps({"outcome": "cleaned", "database": database}), flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("prepare", "run", "refresh", "sweep", "cleanup"):
        step = sub.add_parser(name)
        step.add_argument("--revision", required=True)
        if name == "prepare":
            step.add_argument("--backup-id", required=True)
            step.add_argument("--image-id", required=True)
        if name == "sweep":
            step.add_argument(
                "--states", nargs="+", choices=HISTORY, default=["mn", "tx", "nc", "ne"]
            )
            step.add_argument("--limit", type=int, help="the oldest N archives of each state")
        if name == "refresh":
            step.add_argument("--code", required=True, help="the revision to move to")
        if name == "run":
            step.add_argument("--apply", action="store_true", help="adopt (else dry runs only)")
            step.add_argument("--states", nargs="*", choices=HISTORY)
            step.add_argument("--limit", type=int, help="adopt at most this many snapshots")
    args = parser.parse_args()
    return {"prepare": prepare, "run": run, "refresh": refresh, "sweep": sweep, "cleanup": cleanup}[
        args.action
    ](args)


if __name__ == "__main__":
    sys.exit(main())
