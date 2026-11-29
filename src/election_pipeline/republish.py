"""Publish a live publication again when the code that made it is not the code now running.

The nightly reproduction (``reproduction.py``) re-creates every live publication from its raw
snapshot with the current code and expects the same result. A release that changes what a
parser writes, or the dbt project, leaves a publication made by older code until the source
is published again. The worker does that on its own for a source it collects. A source it
does not collect (a paused one, which is how a certified source is left, or a manual one)
would stay on the old code, so the worker also calls this for each of them, on its ordinary
schedule, and this publishes the snapshot that is live again with the same status and the
same attestation: the data are the ones already published, made by the current code.
"""

from __future__ import annotations

from pathlib import Path

from election_pipeline.database import connect
from election_pipeline.pipeline import parse_code_hash
from election_pipeline.publication import project_hash, release_metadata
from election_pipeline.workflow import run_source


def live(conn, source_id):
    """The source's live publication row, or None."""
    return conn.execute(
        "SELECT p.publication_id, p.release_id, p.raw_sha256, p.status, p.transform_sha256, "
        "p.attestation FROM serving.current_publications c "
        "JOIN serving.publications p USING (publication_id) "
        "WHERE c.source_id = %s AND p.dataset = 'election_results'",
        (source_id,),
    ).fetchone()


def made_by_older_code(conn, root, source, publication):
    """Whether the live publication was parsed or transformed by code that is not current."""
    metadata = release_metadata(conn, publication["release_id"])
    recorded = ((metadata["parser_report"] or {}).get("identity") or {}).get("code_sha256")
    return recorded != parse_code_hash(source.state) or publication[
        "transform_sha256"
    ] != project_hash(Path(root).resolve(), metadata)


def republish(root, source, settings, data_dir, db):
    """Publish ``source``'s live snapshot again if older code made it; return a run report.

    ``already_current`` when the code is current (or there is no publication to refresh),
    ``succeeded`` (with ``republished``) when it was published again; any other outcome is
    ``run_source``'s own, a failure to be seen.
    """
    with connect(db) as conn:
        publication = live(conn, source.source_id)
        if publication is None:
            return {"source_id": source.source_id, "outcome": "already_current", "live": False}
        if not made_by_older_code(conn, root, source, publication):
            return {
                "source_id": source.source_id,
                "outcome": "already_current",
                "publication_id": str(publication["publication_id"]),
                "raw_sha256": publication["raw_sha256"],
            }
    result = run_source(
        source,
        settings,
        data_dir,
        root=root,
        status=publication["status"],
        replay_sha256=publication["raw_sha256"],
        publish_replay=True,
        attested=publication["attestation"],
    )
    return {**result, "republished": True, "raw_sha256": publication["raw_sha256"]}
