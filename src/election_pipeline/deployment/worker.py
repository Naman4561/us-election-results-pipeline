"""The worker cycle: each enabled source's collect-parse-publish job runs in a container of the
current release, in parallel and within the cycle's time. A source that is not due, or whose
last run already published its snapshot under this image, is skipped without starting one.
"""

from __future__ import annotations

import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from election_pipeline.database import connect, publication_lock
from election_pipeline.deployment import catalog, containers, production
from election_pipeline.publication import (
    cleanup_candidate,
)
from election_pipeline.storage import atomic_json, utc_now

# A locked source is held by another run or a backup; it is not a failure. A deferred one
# had no time left in the cycle for its whole timeout and is first in line for the next.
GOOD = {
    "succeeded",
    "already_current",
    "not_due",
    "awaiting_publication",
    "deferred",
    "locked",
    "paused",
}
# A source that is not due and whose last run already published its snapshot under the
# current image is skipped, not started in a container to say so; it still runs at
# least this often, which keeps its run report fresh for monitoring.
IDLE_RUN_SECONDS = 1800
IDLE_LEDGER = "worker-idle.json"
INTERRUPTED = "The worker stopped this job at its timeout before the publication finished"
LOCK_TRIES = 5


def run_one(image, name, status, prod, config, *, mode=None, extra=()):
    """Run one source in the release image; ``mode`` is prepare-only or check-only."""
    args = ["scripts/run_source.py", "--source", name, "--status", status]
    if mode:
        args.append("--" + mode)
    args += extra
    source = catalog.configured().get(name)
    output = containers.run_job(
        image,
        prod,
        config,
        args,
        timeout=int(config.get("JOB_TIMEOUT", "240")),
        ipv6=bool(source and source.prefer_ipv6),
    )
    # run_dbt directs logs to stderr; tolerate separate JSON/log lines from dependencies.
    result = [json.loads(line) for line in output.splitlines() if line.startswith("{")][-1]
    if result.get("source_id") != name:
        raise ValueError("Worker returned the wrong source identity")
    return result


def run_republish(image, name, prod, config):
    """Publish ``name``'s live snapshot again if older code made it (``scripts/run_republish.py``).

    Only for a source the worker does not collect, a paused or a manual one; it changes
    neither its pause nor its snapshot."""
    output = containers.run_job(
        image,
        prod,
        config,
        ["scripts/run_republish.py", "--source", name],
        timeout=int(config.get("JOB_TIMEOUT", "240")),
    )
    result = [json.loads(line) for line in output.splitlines() if line.startswith("{")][-1]
    if result.get("source_id") != name:
        raise ValueError("Worker returned the wrong source identity")
    return result


def held(value):
    """The enabled sources the worker does not collect: paused ones and manual ones."""
    return sorted(
        name
        for name, entry in value["sources"].items()
        if entry["enabled"] and (entry.get("paused") or entry["acquisition"] == "manual")
    )


def close_interrupted(prod, name, since):
    """Mark the publish attempts a timed-out job left running as failed and drop their
    candidate schemas. Only attempts this job started (at or after ``since``) are touched,
    and only under the state's publication lock, so a live publisher is never disturbed."""
    try:
        with connect(production.db_settings(prod, writer=True)) as conn:
            rows = conn.execute(
                "SELECT a.attempt_id, a.candidate_schema, s.state FROM ops.publication_attempts a "
                "JOIN ops.processing_releases r USING (release_id) "
                "JOIN ops.snapshots f USING (snapshot_id) "
                "JOIN ops.sources s ON s.source_id = f.source_id "
                "WHERE f.source_id=%s AND a.action='publish' AND a.outcome='running' "
                "AND a.started_at >= %s",
                (name, since),
            ).fetchall()
            if not rows:
                return 0
            # The removed job's session can take a moment to end and release its lock.
            for attempt in range(LOCK_TRIES):
                try:
                    publication_lock(conn, rows[0]["state"])
                    break
                except ValueError:
                    if attempt == LOCK_TRIES - 1:
                        raise
                    time.sleep(2)
            closed = 0
            for row in rows:
                with conn.transaction():
                    updated = conn.execute(
                        "UPDATE ops.publication_attempts SET outcome='failed', "
                        "finished_at=clock_timestamp(), error_message=%s "
                        "WHERE attempt_id=%s AND outcome='running'",
                        (INTERRUPTED, row["attempt_id"]),
                    ).rowcount
                    if updated and row["candidate_schema"]:
                        cleanup_candidate(conn, row["candidate_schema"])
                    closed += updated
            return closed
    except Exception as error:
        # The job has already failed; a cleanup problem only leaves the old record behind.
        message = production.redacted(
            f"Could not close {name}'s interrupted attempt: {error}", prod
        )
        print(message, file=sys.stderr, flush=True)
        return 0


def parallel_jobs(config):
    value = config.get("JOB_PARALLEL", "1")
    if not re.fullmatch(r"[1-4]", value):
        raise ValueError("Set JOB_PARALLEL to 1-4 jobs after checking host headroom")
    return int(value)


def collected(value):
    return sorted(
        name
        for name, entry in value["sources"].items()
        if entry["enabled"] and entry["acquisition"] == "http"
    )


def manual(value):
    """{manual source: the snapshot it publishes}. Nothing polls one, so its release check
    replays the operator's last published import."""
    return {
        name: entry["manual_snapshot"]["sha256"]
        for name, entry in sorted(value["sources"].items())
        if entry["enabled"]
        and entry["acquisition"] == "manual"
        and entry.get("manual_snapshot", {}).get("sha256")
    }


def checked(value):
    """Every source a release validates: the collected ones and the published manual ones."""
    return sorted([*collected(value), *manual(value)])


def idle(name, entry, image, prod, ledger, settings, sources, now):
    """Whether running ``name`` now would only find its publication current again: it is
    not due for collection, and its last run, recent, published the snapshot it holds
    under this image and status."""
    from election_pipeline.pipeline import next_collection

    data, source = Path(prod["DATA_DIR"]), sources[name]
    try:
        state = json.loads((data / "state" / f"{name}.json").read_text(encoding="utf-8"))
        ran = (data / "runs" / name / "latest.json").stat().st_mtime
    except (OSError, ValueError):
        return False
    waiting = [state.get(k) for k in ("retry_not_before", "failure_backoff_until")]
    if (
        ledger.get(name)
        != {"image": image, "status": entry["status"], "raw_sha256": state.get("sha256")}
        or now.timestamp() - ran >= IDLE_RUN_SECONDS
        or not (source.min_interval_seconds or source.collect_hours_utc)
        or state.get("source_signature") != source.signature(settings)
        or state.get("url") != source.url
        or state.get("consecutive_failures")
        or any(waiting)
        or not state.get("last_checked_at")
    ):
        return False
    return now < next_collection(source, datetime.fromisoformat(state["last_checked_at"]), now)


def has_time(config, deadline):
    """Whether a job can run for its whole timeout before the cycle's deadline.

    A job started with less time left than its timeout would be killed at the deadline (the
    timeout was once cut to the time left), and a kill fails the cycle and closes the run
    as interrupted. It waits for the next cycle instead, so CYCLE_SECONDS must exceed
    JOB_TIMEOUT for any job to start."""
    return deadline - time.monotonic() >= int(config.get("JOB_TIMEOUT", "240"))


def republish_held(value, prod, config, ledger, deadline):
    """Publish again each source the worker does not collect whose live publication was made
    by code older than this release's, within the cycle's budget.

    A paused source (which is how a certified one is left) and a manual one are never run
    by the cycle, so a release that changes what the parser writes would leave them on the
    old code, and the nightly reproduction would rightly report them. Each is published
    again from the snapshot it already publishes, with its status and attestation; one that
    is current is recorded in the idle ledger and not looked at again until the release,
    its status or its snapshot changes."""
    image = value["release"]["image_id"]
    live = production.live_results(prod)

    def refresh(name):
        entry = value["sources"][name]
        marker = {"image": image, "status": entry["status"], "raw_sha256": live[name][1]}
        if ledger.get(name) == marker:
            return {"source_id": name, "outcome": "not_due", "skipped": "idle"}
        if not has_time(config, deadline):
            return {"source_id": name, "outcome": "awaiting_publication", "skipped": "budget"}
        started = datetime.now(timezone.utc)
        try:
            result = run_republish(image, name, prod, config)
        except containers.JobTimeout as error:
            close_interrupted(prod, name, started)
            result = {"source_id": name, "outcome": "failed", "error": str(error)}
        except Exception as error:
            result = {"source_id": name, "outcome": "failed", "error": str(error)}
        if result["outcome"] in ("already_current", "succeeded"):
            ledger[name] = marker
        elif result["outcome"] != "locked":
            ledger.pop(name, None)
        encoded = production.redacted(json.dumps(result), prod)
        print(encoded, flush=True)
        return json.loads(encoded)

    names = [n for n in held(value) if n in live and n in catalog.configured()]
    with ThreadPoolExecutor(max_workers=parallel_jobs(config)) as pool:
        return list(pool.map(refresh, names))


def run_enabled(path, prod, config):
    """One bounded cycle over every enabled HTTP source, least recently run first."""
    from election_pipeline.settings import load_config

    value = catalog.read(path)
    containers.limits(config)
    deadline = time.monotonic() + int(config.get("CYCLE_SECONDS", "270"))
    settings, sources = load_config(catalog.CONFIG)
    ledger_path = Path(config["CONTROL_STATE_DIR"]) / IDLE_LEDGER
    try:
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))["sources"]
    except (OSError, ValueError, KeyError):
        ledger = {}

    def last_run(name):
        latest = Path(prod["DATA_DIR"]) / "runs" / name / "latest.json"
        return latest.stat().st_mtime if latest.exists() else 0

    def job(name):
        if not has_time(config, deadline):
            return {"source_id": name, "outcome": "deferred", "error": "Cycle budget reached"}
        try:
            current = catalog.read(path)
            entry = current["sources"][name]
            if not entry["enabled"]:
                return None
            if entry.get("paused"):
                return {"source_id": name, "outcome": "paused"}
            image = current["release"]["image_id"]
            now = datetime.now(timezone.utc)
            try:
                skip = idle(name, entry, image, prod, ledger, settings, sources, now)
            except Exception:
                skip = False  # unsure: run it
            if skip:
                return {"source_id": name, "outcome": "not_due", "skipped": "idle"}
            try:
                result = run_one(image, name, entry["status"], prod, config)
            except containers.JobTimeout:
                close_interrupted(prod, name, now)
                raise
            if result.get("outcome") in ("already_current", "succeeded") and result.get(
                "raw_sha256"
            ):
                result["_idle"] = {
                    "image": image,
                    "status": entry["status"],
                    "raw_sha256": result["raw_sha256"],
                }
        except Exception as error:
            result = {"source_id": name, "outcome": "failed", "error": str(error)}
        marker = result.pop("_idle", None)
        encoded = production.redacted(json.dumps(result), prod)
        print(encoded, flush=True)
        return {**json.loads(encoded), "_idle": (name, marker)}

    # Each job has its own container limits, so N parallel jobs use N times the budget.
    with ThreadPoolExecutor(max_workers=parallel_jobs(config)) as pool:
        results = [
            r for r in pool.map(job, sorted(collected(value), key=last_run)) if r is not None
        ]
    for r in results:
        name, marker = r.pop("_idle", (r.get("source_id"), None))
        if marker:
            ledger[name] = marker
        elif r["outcome"] not in ("deferred", "paused") and r.get("skipped") != "idle":
            # Only a run that did not publish its snapshot clears the record.
            ledger.pop(name, None)
    results += republish_held(value, prod, config, ledger, deadline)
    atomic_json(ledger_path, {"schema_version": 1, "sources": ledger})
    ok = all(r["outcome"] in GOOD for r in results)
    atomic_json(
        Path(config["CONTROL_STATE_DIR"]) / "worker-latest.json",
        {"finished_at": utc_now(), "results": results, "outcome": "succeeded" if ok else "failed"},
    )
    return 0 if ok else 1
