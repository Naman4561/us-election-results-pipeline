"""A source's life in the catalog: registered, prepared (a candidate that validates), promoted
(published), disabled, and certified as official.
"""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

from election_pipeline.database import connect
from election_pipeline.deployment import catalog, catalog_edits, containers, production, worker
from election_pipeline.publication import (
    attestation,
    modern,
)
from election_pipeline.storage import utc_now


def register(path, name):
    """Add a state's results source, new in this release's configuration, to the catalog.

    It starts as every new source does: disabled, private, unofficial and collected over
    HTTP, so nothing is fetched or shown until it is prepared, promoted and activated.
    """
    from election_pipeline.states import STATES

    source = catalog.configured().get(name)
    if source is None or source.dataset != "election_results":
        raise ValueError("Register a results source configured in this release")
    if STATES.get(source.state) is None or STATES[source.state].source_id != name:
        raise ValueError(f"{name} is not its state's results source")

    def change(value):
        if name in value["sources"]:
            raise ValueError(f"{name} is already in the catalog")
        value["sources"][name] = {
            "acquisition": "http",
            "enabled": False,
            "public": False,
            "status": "unofficial",
        }

    catalog.update(path, change)
    return {"outcome": "registered", "source_id": name, "enabled": False, "public": False}


def prepare(path, name, prod, config):
    """Validate a not-yet-enabled source's first publication candidate."""
    value = catalog.read(path)
    entry = value["sources"][name]
    if entry["enabled"] or entry["acquisition"] != "http":
        raise ValueError("Prepare a disabled HTTP source; enabled sources publish on their own")
    result = worker.run_one(
        value["release"]["image_id"], name, entry["status"], prod, config, mode="prepare-only"
    )
    if result["outcome"] != "validated":
        raise ValueError("The source did not produce a validated candidate")

    def change(current):
        if current["sources"][name]["enabled"]:
            raise ValueError("Source deployment changed during preparation")
        current["sources"][name]["candidate_id"] = str(uuid.UUID(result["candidate_id"]))

    catalog.update(path, change)
    return result


def promote(path, name, prod, config):
    """Publish a source's prepared candidate (still private until dashboard activation)."""
    value = catalog.read(path)
    entry = value["sources"][name]
    if entry["acquisition"] == "manual" and entry.get("manual_candidate", {}).get(
        "candidate_id"
    ) != entry.get("candidate_id"):
        raise ValueError("Manual acquisition receipt does not match the prepared candidate")
    candidate = entry.get("candidate_id")
    if not candidate:
        raise ValueError("Prepare the source first")
    with connect(production.db_settings(prod, writer=True)) as conn:
        row = conn.execute(
            "SELECT s.source_id FROM ops.publication_attempts a "
            "JOIN ops.processing_releases r USING (release_id) "
            "JOIN ops.snapshots s USING (snapshot_id) WHERE a.attempt_id=%s",
            (candidate,),
        ).fetchone()
        if not row or row["source_id"] != name:
            raise ValueError("Candidate belongs to another source")
    result = json.loads(
        containers.run_job(
            value["release"]["image_id"],
            prod,
            config,
            ["scripts/publish.py", "promote", "--candidate-id", candidate],
        )
    )
    if result.get("outcome") not in ("published", "skipped", "already_current"):
        raise ValueError("Publication promotion failed")

    def change(current):
        source = current["sources"][name]
        if source.get("candidate_id") != candidate:
            raise ValueError("Candidate changed while being promoted")
        source.update(published_at=utc_now(), publication_id=result["publication_id"])
        if source["acquisition"] == "manual":
            source["manual_snapshot"] = {
                **source.pop("manual_candidate"),
                "publication_id": result["publication_id"],
            }
        source.pop("candidate_id")

    catalog.update(path, change)
    return result


def disable(path, name):
    """Stop collecting a private source. Public sources leave through a dashboard switch."""

    def change(value):
        entry = value["sources"][name]
        if entry["public"]:
            raise ValueError("Activate a dashboard without this state before disabling it")
        entry["enabled"] = False

    catalog.update(path, change)
    return {"outcome": "disabled", "source_id": name}


def certify(path, name, prod, config, *, approve=None, certified=None, attested=None):
    """Publish a public source's official results.

    Run after checking the totals against the state's certified results. With neither
    option, the state's own feed must mark its newest snapshot official. The two
    operator-attested modes are for states whose feed has no official marker:

    - ``approve``: the raw SHA-256 of the snapshot published now, which the operator
      found equal to the certified results; it is republished as official.
    - ``certified``: the state's separately published certified file, as a dict of
      ``file`` (under the data inbox), ``sha256``, ``downloaded_at`` and ``name``
      (``certified-<format>``, see ``parsers.certified``); it is imported into the
      source's archive, parsed and published as official.

    Both need ``attested``: evidence_url, certified_on, attested_by and attested_at; it may
    also name ``pending_contests`` (and a ``pending_note``), the races the state has not
    certified yet, such as one in a recount. The source is then official except those races,
    and the catalog remembers them: once the state certifies them, resume the source (which
    returns it to unofficial collection), let it collect, and certify again, without them,
    to make the whole state official.

    Collection is paused first, so the worker cannot publish an unofficial snapshot over
    the official one; the source then stays paused with status "official". A refused
    certification restores the pause as it was.
    """
    if approve is not None and certified is not None:
        raise ValueError("Approve a snapshot or import a certified file, not both")
    if (approve is None and certified is None) != (attested is None):
        raise ValueError("Approving a snapshot needs an attestation, and only then")
    value = catalog.read(path)
    entry = value["sources"][name]
    if not entry["public"] or entry["acquisition"] != "http":
        raise ValueError("Certify a public HTTP source")
    if entry["status"] == "official":
        # Certifying again is allowed only to change which races are still pending.
        # The races it holds back, read as the convention names them (a certification made
        # before it names them as it did).
        held = sorted(modern(c) for c in entry.get("pending_contests", ()))
        if not held or (attested or {}).get("pending_contests") == held:
            return {"outcome": "already_official", "source_id": name}
    image = value["release"]["image_id"]
    if approve is not None:
        if not re.fullmatch(r"[0-9a-f]{64}", approve):
            raise ValueError("Approve a snapshot by its full raw SHA-256")
        attested = attestation({**attested, "mode": "approved_snapshot"})
        extra = (
            "--replay-sha256",
            approve,
            "--publish-replay",
            "--attestation",
            json.dumps(attested, sort_keys=True),
        )

        def publish():
            return worker.run_one(image, name, "official", prod, config, extra=extra)

    elif certified is not None:
        attested = attestation({**attested, "mode": "certified_file"})
        inbox = (Path(prod["DATA_DIR"]) / "inbox").resolve()
        relative = Path(certified["file"]).resolve(strict=True).relative_to(inbox)
        job = [
            "scripts/run_manual_source.py",
            "--source",
            name,
            "--file",
            str(Path("/app/data/inbox") / relative),
            "--sha256",
            certified["sha256"],
            "--downloaded-at",
            certified["downloaded_at"],
            "--certified",
            certified["name"],
            "--status",
            "official",
            "--publish",
            "--attestation",
            json.dumps(attested, sort_keys=True),
        ]

        def publish():
            output = containers.run_job(
                image, prod, config, job, timeout=int(config.get("JOB_TIMEOUT", "240"))
            )
            result = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
            if result[-1].get("source_id") != name:
                raise ValueError("Worker returned the wrong source identity")
            return result[-1]

    else:

        def publish():
            return worker.run_one(image, name, "official", prod, config)

    was_paused = entry.get("paused", False)
    catalog_edits.pause(path, name, True)
    try:
        result = publish()
    except Exception:
        catalog_edits.pause(path, name, was_paused)
        raise
    if result["outcome"] not in ("succeeded", "already_current"):
        catalog_edits.pause(path, name, was_paused)
        raise ValueError(f"Official publication failed: {result.get('error', result['outcome'])}")

    pending = (attested or {}).get("pending_contests")

    def change(current):
        current["sources"][name]["status"] = "official"
        if pending:
            current["sources"][name]["pending_contests"] = pending
        else:
            current["sources"][name].pop("pending_contests", None)

    catalog.update(path, change)
    return {
        "outcome": "certified",
        "source_id": name,
        "raw_sha256": result.get("raw_sha256"),
        "attested": attested is not None,
        **({"pending_contests": pending} if pending else {}),
    }
