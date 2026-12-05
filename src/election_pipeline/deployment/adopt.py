"""Adopting a retired source's history (docs/architecture/adopting-history.md).

A source that a newer one replaced (``mn_2026_general`` by ``mn_2026_general_all``) keeps the
snapshots and publications it made under its old id. ``plan`` reads what adopting them under the
current id would do and changes nothing. ``apply`` brings each snapshot over (its raw file, and the
record of when it was first seen), has the release image parse it again with the current code and
publish it as a historical publication, which is in ``serving.publications`` and never the source's
live one, and records the adoption in ``ops.history_adoptions``, with the contests of the current
definition that the old file did not carry.

It can be run again: a snapshot already adopted is skipped, and one that failed is tried again.
"""

from __future__ import annotations

import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from election_pipeline.database import connect
from election_pipeline.deployment import catalog
from election_pipeline.states import state_adapter
from election_pipeline.storage import file_hash

# The attempts that say when a snapshot's bytes were first seen.
OBSERVED = ("downloaded", "manual_imported")
# Publications of these statuses are history; a `test` publication is not election data.
KEPT = ("unofficial", "official")

CANDIDATES = """
WITH seen AS (
    SELECT a.snapshot_id, min(a.finished_at) AS at
    FROM ops.fetch_attempts a
    WHERE a.source_id = %(old)s AND a.outcome = ANY(%(observed)s)
    GROUP BY 1)
SELECT n.snapshot_id, n.raw_sha256, n.raw_path, coalesce(n.raw_bytes, 0) AS raw_bytes,
       coalesce(seen.at, n.registered_at) AS observed_at,
       p.publication_id, p.status,
       EXISTS (SELECT 1 FROM serving.publications t
               WHERE t.source_id = n.source_id AND t.snapshot_id = n.snapshot_id
                 AND t.status = 'test') AS has_test
FROM ops.snapshots n
LEFT JOIN seen USING (snapshot_id)
LEFT JOIN LATERAL (
    SELECT q.publication_id, q.status FROM serving.publications q
    WHERE q.source_id = n.source_id AND q.snapshot_id = n.snapshot_id AND q.status = ANY(%(kept)s)
    ORDER BY q.published_at DESC LIMIT 1) p ON true
WHERE n.source_id = %(old)s
ORDER BY observed_at, n.snapshot_id
"""


def schema_ready(conn):
    """Whether migration 036 is applied: the adoption record exists."""
    found = conn.execute("SELECT to_regclass('ops.history_adoptions') AS found").fetchone()
    return found["found"] is not None


def candidates(conn, old):
    """The old source's snapshots, oldest first, each with the status of its latest kept
    (not ``test``) publication, or None when it has none."""
    return conn.execute(CANDIDATES, {"old": old, "observed": list(OBSERVED), "kept": list(KEPT)})


SIGNATURES = """
SELECT publication_id,
       md5(string_agg(contest_id || '|' || choice || '|' || coalesce(total_votes::text, 'null'),
                      ';' ORDER BY contest_id, choice)) AS signature
FROM serving.contest_results WHERE publication_id = ANY(%s) GROUP BY 1
"""


def unchanged(conn, old):
    """Snapshot ids of ``old`` whose published vote totals equal those of the snapshot before them,
    in the order they were collected: a snapshot that changed nothing. The first one is never in it,
    nor is one with no results to compare."""
    rows = [row for row in candidates(conn, old) if row["status"] is not None]
    found = {
        row["publication_id"]: row["signature"]
        for row in conn.execute(SIGNATURES, ([row["publication_id"] for row in rows],))
    }
    skip, previous = set(), None
    for row in rows:
        signature = found.get(row["publication_id"])
        if signature is not None and signature == previous:
            skip.add(row["snapshot_id"])
        previous = signature
    return skip


def adopted(conn, old, new):
    """{old snapshot id: publication id} of what is adopted already."""
    if not schema_ready(conn):
        return {}
    return {
        row["old_snapshot_id"]: row["publication_id"]
        for row in conn.execute(
            "SELECT old_snapshot_id, publication_id FROM ops.history_adoptions "
            "WHERE old_source_id = %s AND new_source_id = %s",
            (old, new),
        )
    }


def sources(conn, old, new):
    found = {
        row["source_id"]: row
        for row in conn.execute(
            "SELECT source_id, state, election_date::text AS election_date, dataset, format "
            "FROM ops.sources WHERE source_id = ANY(%s)",
            ([old, new],),
        )
    }
    if old not in found:
        raise ValueError(f"{old} is not a source with history in the database")
    return found


def conflicts_of(found, old, new):
    """Why ``old`` cannot be adopted into ``new``; empty when it can."""
    conflicts = []
    if old == new:
        conflicts.append("the old and the new id are the same")
    if new not in found:
        conflicts.append(f"{new} has no history in the database yet (it has not collected once)")
        return conflicts
    for field in ("state", "election_date", "dataset", "format"):
        if found[old][field] != found[new][field]:
            conflicts.append(
                f"{old} and {new} differ in {field}: {found[old][field]} and {found[new][field]}"
            )
    if found[old]["dataset"] != "election_results":
        conflicts.append("only a results source has history to adopt")
    return conflicts


def plan(conn, data_dir, old, new, changed_only=False):
    """What adopting ``old`` into ``new`` would do, and what stands in its way. Nothing is changed.

    A snapshot is adopted when the old source published it as something other than a ``test``:
    ``to_adopt``. The rest are counted by why they are left (``test_only``, ``unpublished``).
    With ``changed_only`` a snapshot that changed no vote total (``unchanged``) is left too.
    """
    found = sources(conn, old, new)
    conflicts = conflicts_of(found, old, new)
    ready = schema_ready(conn)
    if not ready:
        conflicts.append("migration 036 is not applied (ship a release that has it)")
    done = adopted(conn, old, new)
    present = {
        row["raw_sha256"]
        for row in conn.execute("SELECT raw_sha256 FROM ops.snapshots WHERE source_id = %s", (new,))
    }
    counts = {
        "snapshots": 0, "to_adopt": 0, "adopted": 0, "test_only": 0, "unpublished": 0,
        "unchanged_left": 0, "already_under_new_id": 0, "missing_files": 0, "bytes": 0,
    }  # fmt: skip
    statuses, observed = {}, []
    skip = unchanged(conn, old) if changed_only else set()
    for row in candidates(conn, old):
        counts["snapshots"] += 1
        if row["snapshot_id"] in done:
            counts["adopted"] += 1
            continue
        if row["status"] is None:
            counts["test_only" if row["has_test"] else "unpublished"] += 1
            continue
        if row["snapshot_id"] in skip:
            counts["unchanged_left"] += 1
            continue
        counts["to_adopt"] += 1
        counts["bytes"] += row["raw_bytes"]
        statuses[row["status"]] = statuses.get(row["status"], 0) + 1
        observed.append(row["observed_at"])
        if row["raw_sha256"] in present:
            counts["already_under_new_id"] += 1
        if not (Path(data_dir) / row["raw_path"]).is_file():
            counts["missing_files"] += 1
    if counts["missing_files"]:
        conflicts.append(f"{counts['missing_files']} raw files are not in the data directory")
    return {
        "from": old,
        "into": new,
        "state": found[old]["state"],
        "schema_ready": ready,
        **counts,
        "statuses": statuses,
        "first_observed": min(observed).isoformat() if observed else None,
        "last_observed": max(observed).isoformat() if observed else None,
        "conflicts": conflicts,
    }


# The adoption ---------------------------------------------------------------------------------


def like(path, model):
    """Give ``path`` the mode and, where this process may, the owner of ``model``: the deployment
    runs with a private umask and as root, and the release image's jobs run as another user."""
    found = Path(model).stat()
    os.chmod(path, found.st_mode & 0o7777)
    try:
        os.chown(path, found.st_uid, found.st_gid)
    except (AttributeError, OSError):
        pass  # not root (or not a system with owners): the mode is all there is to copy


def make_dir(path, model):
    """Create ``path`` and its missing parents, each like ``model``."""
    missing = []
    while not path.exists():
        missing.append(path)
        path = path.parent
    for folder in reversed(missing):
        folder.mkdir()
        like(folder, model)


def copied(source, target):
    """Put ``source``'s bytes at ``target`` (a hard link if the disk allows), like ``source``."""
    if target.exists():
        return
    make_dir(target.parent, source.parent)
    temporary = target.with_name(target.name + ".adopting")
    temporary.unlink(missing_ok=True)
    try:
        os.link(source, temporary)
    except OSError:
        shutil.copyfile(source, temporary)
        like(temporary, source)
    os.replace(temporary, target)


def bring_files(data_dir, state, election_date, old, new, row):
    """The snapshot's raw file, and the county reports it names by SHA-256 beside it, under the new
    id's directory; returns the path the raw file now has, relative to the data directory."""
    from election_pipeline.reproduction import referenced_members
    from election_pipeline.storage import member_path

    data_dir = Path(data_dir)
    source = data_dir / row["raw_path"]
    target = data_dir / "raw" / state / election_date / new / source.name
    if source.is_file():
        copied(source, target)
    if not target.is_file() or file_hash(target) != row["raw_sha256"]:
        raise ValueError(f"The raw file of snapshot {row['snapshot_id']} is missing or not intact")
    for digest in referenced_members(target):
        kept = member_path(source.parent, digest)
        if kept.is_file() and not kept.is_symlink():
            copied(kept, member_path(target.parent, digest))
    return target.relative_to(data_dir).as_posix()


def bring_records(conn, old, new, row, path):
    """The snapshot under the new id (the one already there if its bytes were collected under it
    too) with the records of when it was first seen. Returns its snapshot id."""
    with conn.transaction():
        snapshot = conn.execute(
            "INSERT INTO ops.snapshots (source_id, raw_sha256, raw_path, raw_bytes) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (source_id, raw_sha256) DO UPDATE "
            "SET raw_bytes = COALESCE(snapshots.raw_bytes, EXCLUDED.raw_bytes) "
            "RETURNING snapshot_id",
            (new, row["raw_sha256"], path, row["raw_bytes"] or None),
        ).fetchone()["snapshot_id"]
        conn.execute(
            "INSERT INTO ops.fetch_attempts (fetch_id, run_id, source_id, snapshot_id, started_at, "
            "finished_at, http_status, outcome, source_modified_at, metadata) "
            "SELECT gen_random_uuid(), a.run_id, %(new)s, %(snapshot)s, a.started_at, "
            "a.finished_at, a.http_status, a.outcome, a.source_modified_at, "
            "a.metadata || jsonb_build_object('adopted_from', a.fetch_id::text) "
            "FROM ops.fetch_attempts a WHERE a.source_id = %(old)s "
            "AND a.snapshot_id = %(old_snapshot)s AND a.outcome = ANY(%(observed)s) "
            "AND NOT EXISTS (SELECT 1 FROM ops.fetch_attempts b WHERE b.source_id = %(new)s "
            "AND b.metadata->>'adopted_from' = a.fetch_id::text)",
            {
                "new": new, "old": old, "snapshot": snapshot,
                "old_snapshot": row["snapshot_id"], "observed": list(OBSERVED),
            },
        )  # fmt: skip
    return snapshot


def absent_contests(conn, state, publication_id):
    """The contests of the state's current definition that the publication holds no results for."""
    held = {
        row["contest_id"]
        for row in conn.execute(
            "SELECT DISTINCT contest_id FROM serving.contest_results WHERE publication_id = %s",
            (publication_id,),
        )
    }
    return sorted(set(state_adapter(state).races) - held)


def record(conn, old, new, row, snapshot, report, state):
    """Write the adoption of one snapshot; returns {"publication_id", "absent_contests"}."""
    publication = conn.execute(
        "SELECT p.publication_id, p.snapshot_id, p.source_id, p.status, "
        "r.parser_report #>> '{identity,code_sha256}' AS code "
        "FROM serving.publications p JOIN ops.processing_releases r USING (release_id) "
        "WHERE p.publication_id = %s",
        (report.get("publication_id"),),
    ).fetchone()
    if not publication or (publication["source_id"], publication["snapshot_id"]) != (new, snapshot):
        raise ValueError("The job published something other than the snapshot it was given")
    absent = absent_contests(conn, state, publication["publication_id"])
    conn.execute(
        "INSERT INTO ops.history_adoptions (old_source_id, old_snapshot_id, old_publication_id, "
        "new_source_id, snapshot_id, publication_id, status, parser_code_sha256, absent_contests) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        (
            old, row["snapshot_id"], row["publication_id"], new, snapshot,
            publication["publication_id"], publication["status"], publication["code"], absent,
        ),
    )  # fmt: skip
    return {"publication_id": publication["publication_id"], "absent_contests": absent}


def apply(
    settings, data_dir, control_dir, old, new, run_job, *, limit=None, require_idle=None,
    worker_lock=None, changed_only=False,
):  # fmt: skip
    """Adopt ``old``'s history into ``new``, oldest snapshot first.

    ``run_job(source_id, sha256, status, after)`` has the release image parse the snapshot and
    publish it as history, and returns its run report. The worker must not be running
    (``worker_lock`` is its lock, taken here; ``require_idle`` is called first and raises while a
    backup runs). A snapshot that fails is reported and left for the next run; ``limit`` stops
    after that many snapshots have been tried. ``changed_only`` leaves the snapshots that changed no
    vote total (``unchanged``); they stay in the old source's history.
    """
    started = datetime.now(timezone.utc)
    with connect(settings) as conn:
        found = plan(conn, data_dir, old, new, changed_only)
        skip = unchanged(conn, old) if changed_only else set()
        if found["conflicts"]:
            raise ValueError("; ".join(found["conflicts"]))
        state, election_date = found["state"], sources(conn, old, new)[old]["election_date"]
        if require_idle is not None:
            require_idle()
        lock = worker_lock if worker_lock is not None else catalog.locked
        done = adopted(conn, old, new)
        results = {"adopted": 0, "failed": []}
        absent = {}
        tried, previous = 0, None
        with lock(Path(control_dir) / "worker.json", exclusive=True, nonblocking=True):
            for row in list(candidates(conn, old)):
                if row["snapshot_id"] in done:
                    previous = str(done[row["snapshot_id"]])
                    continue
                if row["status"] is None or row["snapshot_id"] in skip:
                    continue
                if limit is not None and tried >= limit:
                    break
                tried += 1
                try:
                    path = bring_files(data_dir, state, election_date, old, new, row)
                    snapshot = bring_records(conn, old, new, row, path)
                    report = run_job(new, row["raw_sha256"], row["status"], previous)
                    if report.get("outcome") not in ("succeeded", "already_current"):
                        raise ValueError(report.get("error") or f"job {report.get('outcome')}")
                    made = record(conn, old, new, row, snapshot, report, state)
                except Exception as error:
                    results["failed"].append(
                        {
                            "snapshot_id": row["snapshot_id"],
                            "raw_sha256": row["raw_sha256"][:12],
                            "error": str(error)[-300:],
                        }
                    )
                    continue
                previous = str(made["publication_id"])
                results["adopted"] += 1
                for contest in made["absent_contests"]:
                    absent[contest] = absent.get(contest, 0) + 1
    remaining = found["to_adopt"] - results["adopted"]
    return {
        "outcome": "adopted" if not results["failed"] and not remaining else "partial",
        "from": old,
        "into": new,
        "adopted": results["adopted"],
        "left": remaining,
        "failed": results["failed"],
        "absent_contests": dict(sorted(absent.items())),
        "started_at": started.isoformat(),
    }
