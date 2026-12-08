"""Retire a replaced source's id: take it out of the live publications, keeping everything it holds.

A source an ``_all`` source replaced (``nc_2026_general`` by ``nc_2026_general_all``) still has a
row in ``serving.current_publications``, so the system keeps listing it and the nightly
reproduction reports it as not configured. Once its history is adopted (``adopt.py``) the row can
go. Nothing else is removed: its snapshots, publications, fetch records, files on disk and adopted
history stay, and ``ops.source_retirements`` records the live row so ``restore`` can put it back.
See docs/architecture/adopting-history.md.
"""

from datetime import datetime, timezone

from election_pipeline.database import connect
from election_pipeline.deployment import adopt

LIVE = """
SELECT c.publication_id, c.activated_at, p.status, p.published_at
FROM serving.current_publications c
JOIN serving.publications p USING (publication_id)
WHERE c.source_id = %s
"""


def schema_ready(conn):
    found = conn.execute("SELECT to_regclass('ops.source_retirements') AS found").fetchone()
    return found["found"] is not None


def plan(conn, old, new, configured, in_catalog, data_dir, changed_only=False):
    """What retiring ``old`` (replaced by ``new``) would do, and what stands in its way.

    ``configured`` and ``in_catalog`` are the source ids of the release's election definition and of
    the catalog: a source that is either is a live source, not a retired one. ``changed_only`` and
    ``data_dir`` are as for ``adopt.plan``, which says how many snapshots could still be adopted.
    Nothing is changed.
    """
    conflicts = []
    if not schema_ready(conn):
        conflicts.append("migration 037 is not applied (ship a release that has it)")
        return {"from": old, "into": new, "conflicts": conflicts}
    if old == new:
        conflicts.append("the old and the new id are the same")
    if old in configured:
        conflicts.append(f"{old} is in the election definition: it is a live source")
    if old in in_catalog:
        conflicts.append(f"{old} is in the catalog: it is a live source")
    if new not in configured or new not in in_catalog:
        conflicts.append(
            f"{new} is not a configured, catalogued source: it cannot be the successor"
        )
    live = conn.execute(LIVE, (old,)).fetchone()
    if live is None:
        conflicts.append(f"{old} has no live publication: it is retired already, or never was live")
    adopted = conn.execute(
        "SELECT count(*) AS n FROM ops.history_adoptions WHERE old_source_id = %s"
        " AND new_source_id = %s",
        (old, new),
    ).fetchone()["n"]
    if not adopted:
        conflicts.append(f"nothing of {old} is adopted into {new}: adopt its history first")
    left = adopt.plan(conn, data_dir, old, new, changed_only)["to_adopt"] if adopted else None
    return {
        "from": old,
        "into": new,
        "live_publication": str(live["publication_id"]) if live else None,
        "live_status": live["status"] if live else None,
        "adopted": adopted,
        "adoptable_left": left,
        "conflicts": conflicts,
    }


def apply(
    settings,
    old,
    new,
    configured,
    in_catalog,
    data_dir,
    *,
    changed_only=False,
    leave_unadopted=False,
):
    """Retire ``old`` in one transaction: record its live publication, then remove the live row.

    Refused while the plan has conflicts, and while snapshots that could still be adopted remain
    unless ``leave_unadopted`` says they are meant to stay in the old id (Texas's unreadable pages).
    """
    with connect(settings) as conn:
        found = plan(conn, old, new, configured, in_catalog, data_dir, changed_only)
        if found["conflicts"]:
            raise ValueError("; ".join(found["conflicts"]))
        if found["adoptable_left"] and not leave_unadopted:
            raise ValueError(
                f"{found['adoptable_left']} snapshots of {old} could still be adopted into {new}: "
                "adopt them, or pass --leave-unadopted to retire without them"
            )
        with conn.transaction():
            live = conn.execute(
                "SELECT publication_id, activated_at FROM serving.current_publications"
                " WHERE source_id = %s FOR UPDATE",
                (old,),
            ).fetchone()
            if live is None:
                raise ValueError(f"{old} has no live publication")
            conn.execute(
                "INSERT INTO ops.source_retirements (old_source_id, into_source_id, publication_id,"
                " activated_at) VALUES (%s, %s, %s, %s)",
                (old, new, live["publication_id"], live["activated_at"]),
            )
            conn.execute("DELETE FROM serving.current_publications WHERE source_id = %s", (old,))
    return {
        "outcome": "retired",
        "from": old,
        "into": new,
        "publication_id": str(live["publication_id"]),
        "retired_at": datetime.now(timezone.utc).isoformat(),
    }


def restore(settings, old):
    """Undo a retirement: put the live row back as it was. Refused if ``old`` is live again."""
    with connect(settings) as conn:
        if not schema_ready(conn):
            raise ValueError("migration 037 is not applied")
        with conn.transaction():
            record = conn.execute(
                "SELECT retirement_id, into_source_id, publication_id, activated_at"
                " FROM ops.source_retirements WHERE old_source_id = %s AND restored_at IS NULL"
                " FOR UPDATE",
                (old,),
            ).fetchone()
            if record is None:
                raise ValueError(f"{old} has no retirement to undo")
            if conn.execute(
                "SELECT 1 FROM serving.current_publications WHERE source_id = %s", (old,)
            ).fetchone():
                raise ValueError(f"{old} has a live publication already")
            conn.execute(
                "INSERT INTO serving.current_publications (source_id, publication_id, activated_at)"
                " VALUES (%s, %s, %s)",
                (old, record["publication_id"], record["activated_at"]),
            )
            conn.execute(
                "UPDATE ops.source_retirements SET restored_at = clock_timestamp()"
                " WHERE retirement_id = %s",
                (record["retirement_id"],),
            )
    return {"outcome": "restored", "from": old, "publication_id": str(record["publication_id"])}
