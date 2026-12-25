"""Manually acquired official files: imported by an operator instead of HTTP polling."""

import json
import uuid
from pathlib import Path

from election_pipeline.deployment import catalog, containers, lifecycle
from election_pipeline.publication import attestation
from election_pipeline.storage import utc_now


def configure(path, name, max_age_seconds=None, final=None):
    """Switch a disabled, private results source to manual imports.

    The election definition says which sources are manual, with each one's freshness limit
    and final flag; a source it acquires over HTTP is refused, and ``max_age_seconds`` and
    ``final`` override its values only when given.
    """
    source = catalog.configured()[name]
    if source.dataset != "election_results" or source.format != "bundle" or source.files:
        raise ValueError("Manual mode requires a single-file election-results bundle")
    declared = catalog.acquisition().get(name)
    if declared is None or declared.mode != "manual":
        raise ValueError(
            f"The election definition does not declare {name} manual (it says "
            f"{declared.mode if declared else 'nothing'}): declare it there first"
        )
    if max_age_seconds is None:
        max_age_seconds = declared.max_age_seconds or 21600
    if final is None:
        final = declared.final
    if not 900 <= max_age_seconds <= 604800:
        raise ValueError("Manual freshness limit must be between 15 minutes and seven days")

    def change(value):
        entry = value["sources"][name]
        if entry["enabled"] or entry["public"]:
            raise ValueError("Only a disabled, private source can be configured")
        entry.update(
            acquisition="manual",
            manual_max_age_seconds=max_age_seconds,
            # The issuer has stopped updating its unofficial results; no import is due.
            manual_final=final is True,
        )

    catalog.update(path, change)
    return {"outcome": "configured", "source_id": name, "acquisition": "manual", "public": False}


def mark_final(path, name):
    """Record that a manual source's issuer will post nothing more before certification:
    no import is due, so its snapshot is never reported overdue. Public or not; a later
    import is still possible."""

    def change(value):
        entry = value["sources"][name]
        if entry["acquisition"] != "manual":
            raise ValueError("Only a manual source can be marked final")
        entry["manual_final"] = True

    catalog.update(path, change)
    return {"outcome": "marked_final", "source_id": name}


RECEIPT = (
    "downloaded_at",
    "imported_at",
    "source_generated_at",
    "original_sha256",
    "sha256",
    "metadata_path",
)


def operate(
    path,
    name,
    prod,
    config,
    *,
    file=None,
    sha256=None,
    downloaded_at=None,
    publish=False,
    promote=False,
    certified=None,
    attested=None,
    generated_at=None,
):
    """Import an operator's file for a manual source, or promote its prepared candidate.

    ``generated_at``: the report time the state's site showed, for a file that prints
    none (see ``manual.import_file``).

    ``certified`` names the state's certified file (``certified-<format>``, see
    ``parsers.certified``), imported with ``attested`` (evidence_url, certified_on,
    attested_by, attested_at) as official results. A state with no election-night
    source is added this way: its first publication is official, and no further import
    is due. The attestation may name ``pending_contests``, races the state has not
    certified yet (Tennessee's Governor, which its General Assembly certifies in January):
    they are shown as unofficial, and the catalog remembers them until a certified file
    without them is imported.
    """
    if (certified is None) != (attested is None):
        raise ValueError("A certified file needs an attestation, and only it does")
    if certified is not None:
        attested = attestation({**attested, "mode": "certified_file"})
    # Keep long imports off the shared catalog lock. Only this source is serialized.
    lock = Path(config["CONTROL_STATE_DIR"]) / (name + "-manual-operation")
    with catalog.locked(lock, exclusive=True, nonblocking=True):
        value = catalog.read(path)
        entry = value["sources"][name]
        if entry["acquisition"] != "manual":
            raise ValueError("Configure this source for manual imports first")
        if promote:
            return lifecycle.promote(path, name, prod, config)
        if publish and not (entry["public"] and entry["enabled"]):
            raise ValueError(
                "Initial imports require preparation, promotion, restore and activation"
            )
        inbox = (Path(prod["DATA_DIR"]) / "inbox").resolve()
        relative = Path(file).resolve(strict=True).relative_to(inbox)
        args = [
            "scripts/run_manual_source.py",
            "--source",
            name,
            "--file",
            str(Path("/app/data/inbox") / relative),
            "--sha256",
            sha256,
            "--downloaded-at",
            downloaded_at,
            "--status",
            "official" if certified is not None else entry["status"],
        ]
        if certified is not None:
            args.extend(
                ["--certified", certified, "--attestation", json.dumps(attested, sort_keys=True)]
            )
        if generated_at is not None:
            args.extend(["--generated-at", generated_at])
        previous = entry.get("manual_snapshot", {}).get("source_generated_at")
        if previous:
            args.extend(["--minimum-generated-at", previous])
        if publish:
            args.append("--publish")
        image = value["release"]["image_id"]
        output = containers.run_job(
            image, prod, config, args, timeout=int(config.get("JOB_TIMEOUT", "240"))
        )
        result = [json.loads(line) for line in output.splitlines() if line.startswith("{")][-1]
        if result.get("source_id") != name or result["outcome"] not in (
            "validated",
            "succeeded",
            "already_current",
        ):
            raise ValueError("Manual worker did not produce a validated result")

        def change(current):
            source = current["sources"][name]
            if current["release"]["image_id"] != image or source["acquisition"] != "manual":
                raise ValueError("Deployment changed during import")
            info = {key: result["manual_acquisition"][key] for key in RECEIPT}
            if certified is not None:
                source.update(status="official", manual_final=True)
                if attested.get("pending_contests"):
                    source["pending_contests"] = attested["pending_contests"]
                else:
                    source.pop("pending_contests", None)
            if result["outcome"] == "validated":
                source["candidate_id"] = str(uuid.UUID(result["candidate_id"]))
                source["manual_candidate"] = {**info, "candidate_id": source["candidate_id"]}
            else:
                source["publication_id"] = str(uuid.UUID(result["publication_id"]))
                source["manual_snapshot"] = {**info, "publication_id": source["publication_id"]}
                source["published_at"] = utc_now()
                source.pop("candidate_id", None)
                source.pop("manual_candidate", None)

        catalog.update(path, change)
        return result
