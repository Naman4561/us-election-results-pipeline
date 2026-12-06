"""Putting a checked dashboard in front of the public site, and taking it back.

``start_dashboard`` runs a private candidate from the current release with some sources made
public. ``activate`` checks it against the catalog and a restore check, then moves the
reverse proxy to it in one journalled handoff (``switch_dashboard``); ``rollback_dashboard``
moves back to the previous one.
"""

import json
import re
import socket
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from election_pipeline.deployment import catalog, containers, dashboard
from election_pipeline.storage import atomic_json

# How old a restore check may be when it admits a new state. It must have verified that
# state's exact published snapshot, after it was published, so its age only bounds how
# long ago the backup path itself last worked. election-check-restore.service runs one
# after the first backup that holds a newly promoted state.
RESTORE_CHECK_SECONDS = 24 * 3600


def free_port():
    # Account for Docker bindings even on hosts with the userland proxy disabled.
    published = containers.command(["docker", "ps", "--format", "{{.Ports}}"])
    reserved = {int(port) for port in re.findall(r":([0-9]+)->", published)}
    for port in range(8001, 8100):
        if port in reserved:
            continue
        try:
            with socket.socket() as handle:
                handle.bind(("127.0.0.1", port))
        except OSError:
            continue
        return port
    raise ValueError("No free localhost dashboard port in 8001–8099")


def wait_for(url, expected, seconds=180):
    deadline = time.monotonic() + seconds
    while True:
        try:
            return dashboard.check(url, expected)
        except OSError:
            if time.monotonic() >= deadline:
                raise ValueError("Candidate dashboard did not become ready") from None
            time.sleep(1)


def start_dashboard(path, names, prod, config):
    """A private dashboard from the current release with ``names`` also made public."""
    value = catalog.read(path)
    for name in names:
        if value["sources"][name]["public"] or not value["sources"][name].get("publication_id"):
            raise ValueError(f"{name}: publish its first snapshot (prepare, promote) first")
    # A new candidate supersedes older ones: at most the active, previous and this one run.
    dashboard.prune(value)
    identity = uuid.uuid4().hex
    state = Path(config["CONTROL_STATE_DIR"])
    candidate = dashboard.start(
        value,
        names,
        prod,
        config,
        state / ("dashboard-" + identity),
        port=free_port(),
        release=value["release"],
    )
    candidate["id"] = identity
    # A new dashboard reads every state at startup; on a host busy with collection that
    # can take minutes.
    wait_for(
        candidate["url"],
        dashboard.expected_races(catalog.published(value, names)),
        int(config.get("DASHBOARD_READY_SECONDS", "180")),
    )
    atomic_json(state / ("candidate-" + identity + ".json"), candidate)
    return candidate


def recovery_gate(value, names, report, now):
    """A restore check after the new states' publications, which it verified."""
    if report.get("outcome") != "passed" or not all(
        report.get(key)
        for key in (
            "temporary_database_removed",
            "writer_permissions_verified",
            "reader_permissions_verified",
        )
    ):
        raise ValueError("A successful isolated restore and permission check is required")
    finished = datetime.fromisoformat(report["finished_at"])
    if not 0 <= (now - finished).total_seconds() <= RESTORE_CHECK_SECONDS:
        raise ValueError("Restore check must be from the last 24 hours")
    for name in names:
        entry = value["sources"][name]
        if finished < datetime.fromisoformat(entry["published_at"]):
            raise ValueError("Restore check must follow the new state's publication")
        if report.get("current_publications", {}).get(name) != entry["publication_id"]:
            raise ValueError("Restore check did not verify this state's published snapshot")
    if report.get("database_inventory", {}).get("serving.contest_results", {}).get("rows", 0) <= 0:
        raise ValueError("Restored published results are missing")


def switch_dashboard(path, before, after, target, config):
    journal = Path(config["CONTROL_STATE_DIR"]) / "handoff.json"
    if journal.exists() and json.loads(journal.read_text(encoding="utf-8"))["outcome"] == "pending":
        raise ValueError("Recover the pending dashboard handoff first")
    old = dashboard.handoff(
        config["CADDYFILE"],
        config["CADDY_CONTAINER"],
        target + ":8000",
        journal,
        before=before,
        catalog_file=path,
    )
    record = json.loads(journal.read_text(encoding="utf-8"))
    try:
        dashboard.check(
            config.get("ORIGIN_URL", "http://127.0.0.1"), dashboard.expected_races(after)
        )
        catalog.write(path, after)
        atomic_json(journal, {**record, "outcome": "applied"})
    except Exception:
        # The journal stays pending if any recovery step fails, for an explicit retry.
        dashboard.reload(config["CADDY_CONTAINER"], old)
        dashboard.persist(config["CADDYFILE"], old)
        catalog.write(path, before)
        atomic_json(journal, {**record, "outcome": "rolled_back"})
        raise
    return old


def activate(path, candidate, report, config):
    """Point the public site at a checked candidate dashboard; new states become public."""
    containers.limits(config)
    with catalog.locked(path, exclusive=True):
        value = catalog.read(path)
        if value["generation"] != candidate["catalog_generation"]:
            raise ValueError("Catalog changed; create and check a fresh dashboard candidate")
        if candidate["name"] != "election-dashboard-" + candidate["id"]:
            raise ValueError("Invalid candidate identity")
        names = candidate["sources"]
        if names:
            recovery_gate(value, names, report, datetime.now(timezone.utc))
        prospective = catalog.published(value, names)
        payload = dashboard.check(candidate["url"], dashboard.expected_races(prospective))
        for name in names:
            code = catalog.configured()[name].state
            if (
                str(payload["states"][code]["publication"]["publication_id"])
                != (prospective["sources"][name]["publication_id"])
            ):
                raise ValueError("The checked publication changed; validate and back up again")
        prospective["previous_dashboard"] = {
            **value["dashboard"],
            "caddyfile": Path(config["CADDYFILE"]).read_text(encoding="utf-8"),
            "source_flags": {
                name: {key: entry[key] for key in ("enabled", "public")}
                for name, entry in value["sources"].items()
            },
        }
        prospective["dashboard"] = candidate
        prospective["generation"] += 1
        switch_dashboard(path, value, prospective, candidate["name"], config)
    result = {"outcome": "activated", "sources": names, "dashboard": candidate["name"]}
    # The switch is done; a dashboard that fails to stop is reported, not undone.
    try:
        result["discarded"] = dashboard.prune(prospective)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        result["discard_error"] = str(error)
    return result


def rollback_dashboard(path, config):
    with catalog.locked(path, exclusive=True):
        before = catalog.read(path)
        value = json.loads(json.dumps(before))
        previous = value.get("previous_dashboard")
        if previous is None:
            raise ValueError("No previous dashboard is eligible for rollback")
        for name, flags in previous["source_flags"].items():
            if name in value["sources"]:
                value["sources"][name].update(flags)
        dashboard.check(previous["url"], dashboard.expected_races(value))
        value["dashboard"] = {
            k: v for k, v in previous.items() if k not in ("caddyfile", "source_flags")
        }
        value.pop("previous_dashboard")
        value["generation"] += 1
        switch_dashboard(path, before, value, previous["name"], config)
    return {"outcome": "rolled_back", "dashboard": previous["name"]}
