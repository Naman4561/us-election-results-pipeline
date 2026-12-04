"""What renaming a source, with its history, would touch (docs/architecture/renaming-a-source.md).

A source id is the key its snapshots, fetch attempts and publications are stored under, and it is
also written into file paths in the database and into directory and file names on disk. This is
the dry run: it reads everything the id is attached to, and whether the new id is free, and
changes nothing. Nothing here renames a source.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from psycopg import sql

from election_pipeline.deployment import catalog

# Text columns are scanned in these schemas. ``landing`` holds a release's rows by release id and
# the dbt schemas by publication id, so neither names a source.
SCHEMAS = ("ops", "serving")
TEXT_TYPES = ("text", "character varying", "jsonb", "json")
SOURCE_ID = re.compile(r"[a-z]{2}_[a-z0-9_]{3,80}")


def occurrences(conn, source_id):
    """{"schema.table.column": rows whose value contains the id}, for every text or JSON column
    of the schemas above (so a use nobody remembered is found too), in the order of the tables."""
    columns = conn.execute(
        "SELECT table_schema, table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = ANY(%s) AND data_type = ANY(%s) ORDER BY 1, 2, ordinal_position",
        (list(SCHEMAS), list(TEXT_TYPES)),
    ).fetchall()
    found = {}
    for column in columns:
        count = conn.execute(
            sql.SQL("SELECT count(*) AS n FROM {}.{} WHERE position(%s in {}::text) > 0").format(
                sql.Identifier(column["table_schema"]),
                sql.Identifier(column["table_name"]),
                sql.Identifier(column["column_name"]),
            ),
            (source_id,),
        ).fetchone()["n"]
        if count:
            found[f"{column['table_schema']}.{column['table_name']}.{column['column_name']}"] = (
                count
            )
    return found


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
    for path in sorted(Path(control_dir).glob("*.json")):
        try:
            if source_id in path.read_text(encoding="utf-8"):
                found.append(path.name)
        except (OSError, UnicodeDecodeError):
            continue
    return found


def plan(conn, catalog_path, data_dir, control_dir, old, new):
    """Everything a rename of ``old`` to ``new`` would touch, and what stands in its way.

    ``conflicts`` is empty exactly when the new id is a well-formed id for the source's state and
    nothing uses it yet. Nothing is changed.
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
    if source["dataset"] == "election_results" and not new.startswith(
        source["state"].lower() + "_"
    ):
        conflicts.append(
            f"{source['state']}'s results source id starts with {source['state'].lower()}_"
        )
    if old == new:
        conflicts.append("the new id is the old one")
    elif conn.execute("SELECT 1 FROM ops.sources WHERE source_id = %s", (new,)).fetchone():
        conflicts.append(f"{new} already has history in the database")
    entries = catalog.read(catalog_path)["sources"] if Path(catalog_path).exists() else {}
    if new in entries:
        conflicts.append(f"{new} is already in the catalog")
    disk = [
        measured(path)
        for path in locations(data_dir, source["state"], source["election_date"], old)
    ]
    for path in locations(data_dir, source["state"], source["election_date"], new):
        if path.exists():
            conflicts.append(f"{path} already exists")
    return {
        "source": old,
        "to": new,
        "state": source["state"],
        "election_date": source["election_date"],
        "in_catalog": old in entries,
        "database": occurrences(conn, old),
        "disk": disk,
        "control_files": control_files(control_dir, old),
        "conflicts": conflicts,
    }
