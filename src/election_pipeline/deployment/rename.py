"""Renaming a source with its history (docs/architecture/renaming-a-source.md).

A source id is the key its snapshots, fetch attempts and publications are stored under, and it is
also written into file paths and JSON in the database and into directory and file names on disk.
``plan`` reads everything the id is attached to, and whether the new id is free, and changes
nothing. ``apply`` renames the source: its directories and files, every use of the id in the
database (one transaction), and its catalog entry; and it can be run again to finish a rename that
was interrupted.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from psycopg import sql

from election_pipeline.database import connect, publication_lock
from election_pipeline.deployment import catalog
from election_pipeline.storage import atomic_json

# Text columns are scanned in these schemas. ``landing`` holds a release's rows by release id and
# the dbt schemas by publication id, so neither names a source.
SCHEMAS = ("ops", "serving")
TEXT_TYPES = ("text", "character varying", "jsonb", "json")
SOURCE_ID = re.compile(r"[a-z]{2}_[a-z0-9_]{3,80}")
# Where the id is written as a whole word: ``nc_2026_general`` is not in ``nc_2026_general_all``.
WORD = r"(?<![a-z0-9_]){}(?![a-z0-9_])"
STATEMENT_TIMEOUT = "30min"
BACKUPS = "/srv/election-pipeline/backups"


def word(source_id):
    if not SOURCE_ID.fullmatch(source_id):
        raise ValueError(f"Not a source id: {source_id!r}")
    return WORD.format(source_id)


def publication_schemas(conn, source_id):
    """The dbt schemas of the source's publication attempts that still exist: a publication builds
    ``p_<state>_<attempt id>_staging`` and ``_marts``, most are dropped once it is published, and
    those left carry the id in their ``source_id`` columns."""
    return [
        row["schema_name"]
        for row in conn.execute(
            "SELECT sc.schema_name FROM information_schema.schemata sc JOIN ("
            "  SELECT lower(s.state) AS state, replace(a.attempt_id::text, '-', '') AS hex"
            "  FROM ops.publication_attempts a"
            "  JOIN ops.processing_releases r USING (release_id)"
            "  JOIN ops.snapshots n USING (snapshot_id)"
            "  JOIN ops.sources s ON s.source_id = n.source_id"
            "  WHERE n.source_id = %s"
            ") x ON sc.schema_name IN ("
            "  'p_' || x.state || '_' || x.hex || '_staging',"
            "  'p_' || x.state || '_' || x.hex || '_marts') ORDER BY 1",
            (source_id,),
        ).fetchall()
    ]


def columns_using(conn, source_id, schemas=None):
    """Each text or JSON column of the schemas above (and of the source's own publication schemas,
    unless ``schemas`` says which) holding the id as a word, with its type and the number of rows
    that do, in the order of the tables, so a use nobody remembered is found."""
    pattern = word(source_id)
    if schemas is None:
        schemas = [*SCHEMAS, *publication_schemas(conn, source_id)]
    columns = conn.execute(
        "SELECT table_schema, table_name, column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = ANY(%s) AND data_type = ANY(%s) "
        # The rename record is what a rename leaves behind, naming both ids on purpose.
        "AND NOT (table_schema = 'ops' AND table_name = 'source_renames') "
        "ORDER BY 1, 2, ordinal_position",
        (list(schemas), list(TEXT_TYPES)),
    ).fetchall()
    found = []
    for column in columns:
        count = conn.execute(
            sql.SQL("SELECT count(*) AS n FROM {}.{} WHERE {}::text ~ %s").format(
                sql.Identifier(column["table_schema"]),
                sql.Identifier(column["table_name"]),
                sql.Identifier(column["column_name"]),
            ),
            (pattern,),
        ).fetchone()["n"]
        if count:
            found.append({**column, "rows": count})
    return found


def occurrences(conn, source_id):
    """{"schema.table.column": rows holding the id}, from ``columns_using``."""
    return {
        f"{c['table_schema']}.{c['table_name']}.{c['column_name']}": c["rows"]
        for c in columns_using(conn, source_id)
    }


def measured(path):
    """{"path", "exists", "files", "bytes"} of a file or a directory tree."""
    path = Path(path)
    if not path.exists():
        return {"path": str(path), "exists": False, "files": 0, "bytes": 0}
    if path.is_file():
        return {"path": str(path), "exists": True, "files": 1, "bytes": path.stat().st_size}
    files = size = 0
    for folder, _, names in os.walk(path):
        for name in names:
            files += 1
            size += (Path(folder) / name).lstat().st_size
    return {"path": str(path), "exists": True, "files": files, "bytes": size}


def locations(data_dir, state, election_date, source_id):
    """Where the data directory keeps what belongs to a source (``storage.ArchiveStore`` and the
    parsed and metadata folders name them by its id)."""
    root = Path(data_dir)
    return [
        root / "raw" / state / election_date / source_id,
        root / "parsed" / source_id,
        root / "metadata" / source_id,
        root / "state" / f"{source_id}.json",
        root / "locks" / f"{source_id}.lock",
        root / "locks" / f"{source_id}.pipeline.lock",
    ]


def control_files(control_dir, source_id):
    """The deployment control state's files that mention the id (the catalog, the release checks,
    the worker's idle ledger, saved candidates)."""
    found = []
    pattern = re.compile(word(source_id))
    for path in sorted(Path(control_dir).glob("*.json")):
        try:
            if pattern.search(path.read_text(encoding="utf-8")):
                found.append(path.name)
        except (OSError, UnicodeDecodeError):
            continue
    return found


def backed_up_since(backups_dir, when):
    """Whether the last uploaded backup finished after ``when`` (the destination's
    ``latest-backup.json``, which ``production_recovery`` writes)."""
    try:
        last = json.loads((Path(backups_dir) / "latest-backup.json").read_text(encoding="utf-8"))
        finished = datetime.fromisoformat(last["finished_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return last.get("outcome") == "uploaded" and finished > when


def schema_ready(conn):
    """Whether migration 035 is applied: the rename record exists, and every foreign key that
    ties a source's rows to its id is deferrable (which a one-transaction rename needs)."""
    found = conn.execute("SELECT to_regclass('ops.source_renames') AS found").fetchone()["found"]
    if found is None:
        return False
    return not conn.execute(
        "SELECT 1 FROM pg_constraint k WHERE k.contype = 'f' AND NOT k.condeferrable "
        "AND k.conrelid::regclass::text ~ '^(ops|serving)[.]' AND EXISTS ("
        "SELECT 1 FROM pg_attribute a WHERE a.attrelid = k.conrelid AND a.attnum = ANY (k.conkey) "
        "AND a.attname = 'source_id')"
    ).fetchone()


def plan(conn, catalog_path, data_dir, control_dir, old, new, backups_dir=BACKUPS):
    """Everything a rename of ``old`` to ``new`` would touch, and what stands in its way.

    ``conflicts`` is empty exactly when the new id is a well-formed id for the source's state,
    nothing uses it, and, if an earlier rename freed it, a backup has been made since. Nothing is
    changed.
    """
    source = conn.execute(
        "SELECT state, election_date::text AS election_date, dataset FROM ops.sources "
        "WHERE source_id = %s",
        (old,),
    ).fetchone()
    if source is None:
        raise ValueError(f"{old} is not a source with history in the database")
    conflicts = []
    if not SOURCE_ID.fullmatch(new):
        conflicts.append("a source id is lowercase letters, digits and underscores")
    prefix = source["state"].lower() + "_"
    if source["dataset"] == "election_results" and not new.startswith(prefix):
        conflicts.append(f"{source['state']}'s results source id starts with {prefix}")
    if old == new:
        conflicts.append("the new id is the old one")
    elif conn.execute("SELECT 1 FROM ops.sources WHERE source_id = %s", (new,)).fetchone():
        conflicts.append(f"{new} already has history in the database")
    ready = schema_ready(conn)
    if ready:
        freed = conn.execute(
            "SELECT max(renamed_at) AS at FROM ops.source_renames WHERE old_source_id = %s", (new,)
        ).fetchone()["at"]
        if freed is not None and not backed_up_since(backups_dir, freed):
            conflicts.append(
                f"an earlier rename freed {new} on {freed:%Y-%m-%d %H:%M} UTC: a backup must be "
                "made after it before the name is used again"
            )
    # The catalog is read as it is, unvalidated: under the release that names the new id it holds
    # an id that release no longer knows, which is the case this exists for.
    exists = Path(catalog_path).exists()
    entries = (
        json.loads(Path(catalog_path).read_text(encoding="utf-8"))["sources"] if exists else {}
    )
    if new in entries:
        conflicts.append(f"{new} is already in the catalog")
    where = (source["state"], source["election_date"])
    disk = [measured(path) for path in locations(data_dir, *where, old)]
    if not interrupted(control_dir, old, new):
        for target in locations(data_dir, *where, new):
            if target.exists():
                conflicts.append(f"{target} already exists")
    return {
        "source": old,
        "to": new,
        "state": source["state"],
        "election_date": source["election_date"],
        "in_catalog": old in entries,
        "database": occurrences(conn, old),
        "disk": disk,
        "control_files": control_files(control_dir, old),
        "schema_ready": ready,
        "conflicts": conflicts,
    }


# The rename ----------------------------------------------------------------------------------


def journal_path(control_dir, old, new):
    return Path(control_dir) / f"rename-{old}-to-{new}.json"


def interrupted(control_dir, old, new):
    """Whether an earlier rename of these two ids began and did not finish."""
    return journal_path(control_dir, old, new).exists()


def move(pairs):
    """Rename each (from, to) that has not moved yet; return the ones this call moved. A pair whose
    source is gone and whose target is there has moved already; one with both is refused."""
    done = []
    for source, target in pairs:
        source, target = Path(source), Path(target)
        if source.exists() and target.exists():
            raise ValueError(f"Both {source} and {target} exist: one rename was started twice")
        if source.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            os.rename(source, target)
            done.append((source, target))
    return done


def undo(done):
    for source, target in reversed(done):
        os.rename(target, source)


def retargeted(path, old, new):
    """A JSON file's text with the id as a word replaced, written back atomically if it changed."""
    path = Path(path)
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    changed = re.sub(word(old), new, text)
    if changed == text:
        return False
    atomic_json(path, json.loads(changed))
    return True


def rekeyed(value, old, new):
    """The catalog with the source's entry under its new id (unchanged when it has no entry)."""
    if old not in value["sources"]:
        return value
    if new in value["sources"]:
        raise ValueError(f"{new} is already in the catalog")
    result = json.loads(json.dumps(value))
    result["sources"] = {(new if k == old else k): v for k, v in value["sources"].items()}
    return result


def rekey_catalog(catalog_path, old, new):
    """Move the catalog's entry to the new id, under its lock and validated as the code now running
    reads it (so the new id must be one that release's election definition names)."""
    with catalog.locked(catalog_path, exclusive=True):
        value = json.loads(Path(catalog_path).read_text(encoding="utf-8"))
        if old not in value["sources"]:
            return False
        value = rekeyed(value, old, new)
        value["generation"] += 1
        catalog.write(catalog_path, value)
        return True


def rename_in_database(conn, state, old, new):
    """Re-key the source in one transaction: every use of the id as a word, in every text and JSON
    column of the schemas above, becomes the new id, and the rename is recorded. The foreign keys
    are checked at commit, when parent and children agree again. Returns {column: rows}."""
    with conn.transaction():
        conn.execute(
            sql.SQL("SET LOCAL statement_timeout = {}").format(sql.Literal(STATEMENT_TIMEOUT))
        )
        publication_lock(conn, state)
        conn.execute("SET CONSTRAINTS ALL DEFERRED")
        schemas = [*SCHEMAS, *publication_schemas(conn, old)]
        used = columns_using(conn, old, schemas)
        if not used:
            raise ValueError(f"{old} is not in the database")
        for column in used:
            target = sql.SQL("{}.{}").format(
                sql.Identifier(column["table_schema"]), sql.Identifier(column["table_name"])
            )
            name = sql.Identifier(column["column_name"])
            if column["data_type"] in ("jsonb", "json"):
                cast = sql.SQL(column["data_type"])
                value = sql.SQL("regexp_replace({}::text, %s, %s, 'g')::{}").format(name, cast)
            else:
                value = sql.SQL("regexp_replace({}, %s, %s, 'g')").format(name)
            conn.execute(
                sql.SQL("UPDATE {} SET {} = {} WHERE {}::text ~ %s").format(
                    target, name, value, name
                ),
                (word(old), new, word(old)),
            )
        conn.execute(
            "INSERT INTO ops.source_renames (old_source_id, new_source_id) VALUES (%s, %s)",
            (old, new),
        )
        if columns_using(conn, old, schemas):
            raise ValueError(f"{old} is still in the database after the rename")
        moved = {
            f"{c['table_schema']}.{c['table_name']}.{c['column_name']}": c["rows"]
            for c in columns_using(conn, new, schemas)
        }
        expected = {
            f"{c['table_schema']}.{c['table_name']}.{c['column_name']}": c["rows"] for c in used
        }
        if moved != expected:
            raise ValueError("The rename did not move every row it found")
        return moved


def apply(
    settings,
    catalog_path,
    data_dir,
    control_dir,
    old,
    new,
    *,
    backups_dir=BACKUPS,
    require_idle=None,
    worker_lock=None,
):
    """Rename source ``old`` to ``new`` with its history.

    The worker must not be running (``worker_lock`` is its lock, taken here; ``require_idle`` is
    called first and raises while a backup runs). The disk is moved first and the database changed
    next, in one transaction, then the catalog; a failure before the database commit puts the disk
    back. A rename that was interrupted after the disk moved is finished by running this again
    (its journal says what it began). The code running must be the release whose election
    definition names ``new``, since the catalog is validated as that release reads it.
    """
    journal = journal_path(control_dir, old, new)
    with connect(settings) as conn:
        resuming = journal.exists()
        if not schema_ready(conn):
            raise ValueError("Apply migration 035 (ship a release that has it) before renaming")
        in_database = conn.execute(
            "SELECT count(*) AS n FROM ops.sources WHERE source_id = %s", (old,)
        ).fetchone()["n"]
        if in_database:
            found = plan(conn, catalog_path, data_dir, control_dir, old, new, backups_dir)
            if found["conflicts"]:
                raise ValueError("; ".join(found["conflicts"]))
            where = (found["state"], found["election_date"])
        elif resuming:
            # The database is renamed already; what is left is the disk and the catalog.
            found = json.loads(journal.read_text(encoding="utf-8"))
            where = tuple(Path(found["moves"][0][0]).parts[-3:-1])
        elif conn.execute(
            "SELECT 1 FROM ops.source_renames r JOIN ops.sources s ON s.source_id = r.new_source_id"
            " WHERE r.old_source_id = %s AND r.new_source_id = %s",
            (old, new),
        ).fetchone():
            # Done already (a release that followed it failed and is being shipped again): all
            # that can be left is the catalog, which a rename re-keys last.
            exists = Path(catalog_path).exists()
            in_catalog = rekey_catalog(catalog_path, old, new) if exists else False
            return {
                "outcome": "already_renamed",
                "source": old,
                "to": new,
                "database": {},
                "moved": [],
                "catalog": in_catalog,
            }
        else:
            raise ValueError(f"{old} is not a source with history in the database")
        if require_idle is not None:
            require_idle()
        lock = worker_lock if worker_lock is not None else catalog.locked
        with lock(Path(control_dir) / "worker.json", exclusive=True, nonblocking=True):
            pairs = list(zip(locations(data_dir, *where, old), locations(data_dir, *where, new)))
            if Path(catalog_path).exists():
                # The catalog must take the new id before anything moves.
                value = json.loads(Path(catalog_path).read_text(encoding="utf-8"))
                catalog.validate(rekeyed(value, old, new))
            atomic_json(
                journal,
                {
                    "from": old,
                    "to": new,
                    "started_at": datetime.now(timezone.utc).isoformat(),
                    "moves": [[str(a), str(b)] for a, b in pairs],
                },
            )
            moved = move(pairs)
            rows = {}
            if in_database:
                try:
                    rows = rename_in_database(conn, found["state"], old, new)
                except Exception:
                    undo(moved)
                    if not resuming:
                        journal.unlink(missing_ok=True)
                    raise
            retargeted(Path(data_dir) / "state" / f"{new}.json", old, new)
            exists = Path(catalog_path).exists()
            in_catalog = rekey_catalog(catalog_path, old, new) if exists else False
            journal.unlink(missing_ok=True)
    return {
        "outcome": "resumed" if resuming else "renamed",
        "source": old,
        "to": new,
        "database": rows,
        "moved": [[str(a), str(b)] for a, b in moved],
        "catalog": in_catalog,
    }
