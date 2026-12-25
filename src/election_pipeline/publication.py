"""Validate isolated candidate tables and atomically publish frozen outputs."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import uuid
from collections import Counter
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

from psycopg import sql
from psycopg.types.json import Jsonb

from election_pipeline import contests, elections, parse_report, release_rules
from election_pipeline.database import connect, publication_lock
from election_pipeline.states import state_adapter

SAME_OUTPUT_KEYS = ("output_sha256", "output_rows", "contests")
# Mississippi's county feed health (when each county was last checked) changes with every
# collection while the votes do not; it is refreshed in place, not republished.
FEED_FILE = "county_feeds.csv"
FEED_COLUMNS = (
    "county county_fips collection_status source_url raw_sha256 last_attempt_at "
    "last_success_at report_generated_at report_date precincts_reporting precincts_total "
    "absentee_scope affidavit_scope write_in_votes write_in_label issue"
).split()
# "official": the state's own source marks the snapshot as its certified results, or an
# operator attests that the state certified them (see ``attestation``).
STATUSES = ("test", "unofficial", "official")
ATTESTATION_MODES = ("approved_snapshot", "certified_file")
# The record a feed-marked publication carries for the races its own feed holds back.
FEED_MODE = "source_feed"
DBT_CACHES = ("partial_parse.msgpack", "graph.gpickle")


TEST_TAGS = re.compile(r"config\(\s*tags\s*=\s*\[([^\]]*)\]")


def dbt_files(root):
    """The dbt project's files: its project file, models, macros and tests."""
    paths = [p for p in (root / "dbt").glob("*.yml") if not p.name.startswith(".")]
    for directory in ("models", "macros", "tests"):
        paths += [
            p
            for p in (root / "dbt" / directory).rglob("*")
            if p.suffix in (".sql", ".yml", ".yaml")
        ]
    return paths


def dbt_tags(root, path):
    """The build tags (``build_tags``) a dbt file belongs to, or None where every build
    reads it: the project file, macros, top-level sources and untagged tests. A model
    folder's tag is its name (dbt_project.yml tags each folder so); a test names its own
    (``config(tags=[...])``)."""
    parts = path.relative_to(root / "dbt").parts
    if parts[0] == "models" and len(parts) > 2:
        return {parts[1]}
    if parts[0] == "tests":
        found = TEST_TAGS.search(path.read_text(encoding="utf-8"))
        if found:
            return set(re.findall(r"['\"](\w+)['\"]", found[1]))
    return None


def project_hash(root, metadata):
    """What turns a loaded release into a publication of its state: the dbt files its
    build selects (``dbt_tags``), these modules, their packages, and the state's own part
    of the election definition (``elections.fingerprint``), so that adding or changing
    another state's models or definition does not republish every one."""
    state, tags = metadata["state"], set(build_tags(metadata))
    paths = [
        root / "pyproject.toml",
        root / "scripts/run_dbt.py",
        root / "scripts/publish.py",
        Path(__file__).resolve(),
        root / "src/election_pipeline/database.py",
    ]
    paths += [p for p in dbt_files(root) if (found := dbt_tags(root, p)) is None or found & tags]

    digest = hashlib.sha256()

    for package in ("dbt-core", "dbt-postgres", "dbt-adapters", "dbt-common", "psycopg"):
        digest.update(f"{package}={version(package)}".encode() + b"\0")

    for path in sorted(set(paths)):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    digest.update(b"definition\0" + elections.fingerprint(state, config=root / "config").encode())
    digest.update(b"\0")

    return digest.hexdigest()


def release_metadata(conn, release_id):
    row = conn.execute(
        """
        SELECT r.release_id, r.snapshot_id, r.loaded_at, r.expected_rows,
               r.loaded_rows, r.parser_report, r.report_path, s.source_id, s.state,
               s.election_date,
               s.dataset, s.source_url, f.raw_sha256,
               (SELECT min(a.finished_at) FROM ops.fetch_attempts a
                WHERE a.snapshot_id = r.snapshot_id
                  AND a.outcome IN ('downloaded', 'manual_imported')) AS first_observed_at,
               (SELECT max(a.source_modified_at) FROM ops.fetch_attempts a
                WHERE a.snapshot_id = r.snapshot_id) AS source_modified_at
        FROM ops.processing_releases r
        JOIN ops.snapshots f USING (snapshot_id)
        JOIN ops.sources s USING (source_id)
        WHERE r.release_id = %s
        """,
        (release_id,),
    ).fetchone()

    if not row or row["loaded_at"] is None or row["loaded_rows"] != row["expected_rows"]:
        raise ValueError("Choose a completed ingestion release")

    if row["dataset"] not in state_adapter(row["state"]).datasets:
        raise ValueError("Unsupported dataset for this state")
    release_rules.for_source(row["source_id"]).describe(conn, row)

    return row


def checked_results(path, tags):
    """The dbt run results, if every selected model, test and unit test passed."""
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    results = json.loads((path / "run_results.json").read_text(encoding="utf-8"))

    invocation = results["metadata"]["invocation_id"]
    if not invocation or invocation != manifest["metadata"]["invocation_id"]:
        raise ValueError("dbt artifacts do not belong to one invocation")

    def selected(node):
        return bool(set(tags) & set(node.get("tags", [])))

    models = {
        k for k, n in manifest["nodes"].items() if n["resource_type"] == "model" and selected(n)
    }

    def covered(node):
        # dbt runs with --indirect-selection cautious: a test runs only when every model it
        # reads was built in this run.
        parents = {p for p in node.get("depends_on", {}).get("nodes", []) if p.startswith("model.")}
        return bool(parents) and parents <= models

    nodes = {
        k: n
        for k, n in manifest["nodes"].items()
        if k in models or (n["resource_type"] == "test" and covered(n))
    }
    units = {k: n for k, n in manifest.get("unit_tests", {}).items() if covered(n)}
    if any(
        n["resource_type"] == "model" and n["config"]["materialized"] != "table"
        for n in nodes.values()
    ):
        raise ValueError("Publication candidates must be materialized as tables")
    if not models or not any(
        n["resource_type"] == "test" and n.get("name", "").endswith("release_completeness")
        for n in nodes.values()
    ):
        raise ValueError("Required publication checks are missing from the project")
    expected = set(nodes) | set(units)
    actual = {r["unique_id"]: r for r in results["results"]}

    if set(actual) != expected or len(actual) != len(results["results"]):
        raise ValueError("The complete dbt build did not run")

    if any(r["status"] not in ("success", "pass") for r in actual.values()):
        raise ValueError("A dbt node failed, warned, or was skipped")

    return results


def build_tags(metadata):
    if metadata["dataset"] != "election_results":
        return ["demographics"]
    state = state_adapter(metadata["state"])
    return (
        ["results"]
        + (["unit_status"] if state.county_feed_status else [])
        + (["ranked_choice"] if state.ranked_choice else [])
    )


def build_variables(metadata):
    """The dbt vars for one release: its state's races, methods and county checks."""
    variables = {
        "publication_materialization": "table",
        "publication_release_id": metadata["release_id"],
        "election_date": str(metadata["election_date"]),
        "state": metadata["state"],
    }
    if metadata["dataset"] == "election_results":
        state = state_adapter(metadata["state"])
        report = metadata.get("parser_report", {})
        contests, absent = report.get("contests"), report.get("absent_contests", [])
        # A reader of an old era names the contests its archive never carried (``finish``'s
        # ``absent``): they complete the state's set, but the build is of the ones it has.
        if (
            not isinstance(contests, list)
            or not isinstance(absent, list)
            or contests != sorted(contests)
            or not state.accepts({*contests, *absent})
        ):
            raise ValueError("Ingestion release has an invalid contest contract")
        variables.update(
            races=contests,
            methods=list(state.methods[1:]),
            county_reconciliation=state.county_mode,
        )
    return variables


def build_candidate(root, db, metadata, schema, artifacts):
    variables, tags = build_variables(metadata), build_tags(metadata)

    environment = {
        **os.environ,
        **{
            "POSTGRES_" + key: str(db[value])
            for key, value in (
                ("HOST", "host"),
                ("PORT", "port"),
                ("DB", "dbname"),
                ("USER", "user"),
                ("PASSWORD", "password"),
            )
        },
    }

    completed = subprocess.run(
        [
            sys.executable,
            str(root / "scripts/run_dbt.py"),
            "build",
            "--schema",
            schema,
            "--select",
            *("tag:" + tag for tag in tags),
            "--indirect-selection",
            "cautious",
            "--vars",
            json.dumps(variables),
            "--target-path",
            str(artifacts),
            "--log-path",
            str(artifacts / "logs"),
            "--no-partial-parse",
            "--warn-error",
        ],
        cwd=root,
        env=environment,
        stdout=sys.stderr,
        check=False,
        timeout=900,
    )

    if completed.returncode:
        raise ValueError(f"dbt build failed; inspect {artifacts}")

    results = checked_results(artifacts, tags)
    # dbt's parse caches (about 1 MB per attempt) are never reread: builds use --no-partial-parse.
    for cache in DBT_CACHES:
        (artifacts / cache).unlink(missing_ok=True)
    return results


def activate(conn, publication_id, source_id):
    conn.execute(
        """
        INSERT INTO serving.current_publications(source_id, publication_id)
        VALUES (%s, %s)
        ON CONFLICT (source_id) DO UPDATE
            SET publication_id = EXCLUDED.publication_id,
                activated_at = clock_timestamp()
        WHERE current_publications.publication_id <> EXCLUDED.publication_id
        """,
        (source_id, publication_id),
    )


def current_publication(conn, source_id):
    return conn.execute(
        """
        SELECT p.publication_id, p.release_id, p.snapshot_id, p.source_modified_at,
               p.transform_sha256, p.status, p.raw_sha256, p.attestation
        FROM serving.current_publications c
        JOIN serving.publications p USING (publication_id)
        WHERE c.source_id = %s
        """,
        (source_id,),
    ).fetchone()


def reported_at(report):
    """The time a parse report's source printed with its zone (a datetime), or None."""
    try:
        found = parse_report.read(report or {}).reported_at
        return datetime.fromisoformat(found) if found else None
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def first_collected(conn, snapshot_id):
    """When a snapshot's bytes were first seen (downloaded or imported), or None."""
    row = conn.execute(
        "SELECT min(finished_at) AS at FROM ops.fetch_attempts "
        "WHERE snapshot_id = %s AND outcome IN ('downloaded', 'manual_imported')",
        (snapshot_id,),
    ).fetchone()
    found = row.get("at") if row else None
    return found if isinstance(found, datetime) else None


def compare_to_live(conn, current, metadata):
    """-1 when the incoming release's data is older than the live release's, 1 when newer,
    0 when equal or not known to differ.

    By the report time both sources printed with a zone; where either has none (a source that
    prints no time, only a clock without its zone, or a version), by when each snapshot was first
    collected, which also catches an old file a site serves again, whose bytes were seen before.
    """
    incoming, live = (
        reported_at(metadata.get("parser_report")),
        reported_at(parser_report(conn, current["release_id"])),
    )
    if incoming and live and incoming.tzinfo and live.tzinfo:
        return (incoming > live) - (incoming < live)
    incoming_snapshot, live_snapshot = metadata.get("snapshot_id"), current.get("snapshot_id")
    if incoming_snapshot is None or live_snapshot is None or incoming_snapshot == live_snapshot:
        return 0
    seen = metadata.get("first_observed_at")
    seen = seen if isinstance(seen, datetime) else first_collected(conn, incoming_snapshot)
    before = first_collected(conn, live_snapshot)
    if seen and before:
        return (seen > before) - (seen < before)
    return 0


def require_forward_release(conn, current, metadata):
    if current is None:
        return
    rules = release_rules.for_source(metadata["source_id"])
    if rules.forward(conn, current, metadata):
        return

    def same_data():
        # A state whose rules are strict has its own test for byte-different copies.
        return not rules.strict_copies and same_parsed_release(conn, metadata, current)

    order = compare_to_live(conn, current, metadata)
    if order < 0 and not same_data():
        raise ValueError("An earlier release requires an explicit restore: its data is older")
    if order > 0:
        return
    if current["release_id"] > metadata["release_id"]:
        if same_data():
            return
        raise ValueError("An earlier release requires an explicit restore")


def parser_report(conn, release_id):
    return (
        conn.execute(
            "SELECT parser_report FROM ops.processing_releases WHERE release_id=%s",
            (release_id,),
        ).fetchone()["parser_report"]
        or {}
    )


def same_parsed_release(conn, metadata, current):
    """Whether an earlier-numbered release is the live one's data, not older data.

    Some sites serve byte-different copies of one results version (Washington, Nov 8:
    two archives, one update time, identical parsed outputs). Seeing them alternate is
    no rollback; once a code change makes a rebuild due, either copy may be rebuilt.
    """
    report = metadata.get("parser_report") or {}
    if not report.get("output_sha256") or not report.get("source_update_text"):
        return False
    previous = parser_report(conn, current["release_id"])
    return all(
        previous.get(key) == report.get(key) for key in (*SAME_OUTPUT_KEYS, "source_update_text")
    )


def votes_changed(conn, publication_id, previous_id):
    """Record when a new publication's vote totals were first seen.

    If every contest total equals the previous publication's, the totals have not
    changed and its time is kept; otherwise it is this publication's first observation.
    """
    conn.execute(
        """
        UPDATE serving.publications p
        SET votes_changed_at = CASE
            WHEN %(previous)s::uuid IS NOT NULL AND NOT EXISTS (
                (SELECT contest_id, choice, total_votes FROM serving.contest_results
                 WHERE publication_id = %(new)s
                 EXCEPT
                 SELECT contest_id, choice, total_votes FROM serving.contest_results
                 WHERE publication_id = %(previous)s)
                UNION ALL
                (SELECT contest_id, choice, total_votes FROM serving.contest_results
                 WHERE publication_id = %(previous)s
                 EXCEPT
                 SELECT contest_id, choice, total_votes FROM serving.contest_results
                 WHERE publication_id = %(new)s)
            )
            THEN (SELECT coalesce(votes_changed_at, first_observed_at)
                  FROM serving.publications WHERE publication_id = %(previous)s)
            ELSE p.first_observed_at
        END
        WHERE p.publication_id = %(new)s
        """,
        {"new": publication_id, "previous": previous_id},
    )


def promote(
    conn, metadata, attempt_id, schema, code_hash, status, attested=None, *, historical=False,
    after=None,
):  # fmt: skip
    """Freeze the candidate as a publication and make it the source's live one.

    ``historical`` freezes it without making it live (adopting a retired source's history,
    ``deployment/adopt.py``): it need not be newer than the live one, the live one is left
    alone, and ``after`` (the publication adopted just before it, or None) is what its vote
    totals are compared with, for the time they first changed.
    """
    current = current_publication(conn, metadata["source_id"])
    if not historical:
        require_forward_release(conn, current, metadata)

    releases = (
        "stg_releases" if metadata["dataset"] == "election_results" else "stg_demographic_releases"
    )
    relation = sql.Identifier(schema + "_staging", releases)
    candidate = conn.execute(
        sql.SQL("SELECT release_id, source_id FROM {}").format(relation)
    ).fetchall()

    if candidate != [
        {
            "release_id": metadata["release_id"],
            "source_id": metadata["source_id"],
        }
    ]:
        raise ValueError("Candidate must contain exactly the requested release")

    existing = conn.execute(
        """
        SELECT publication_id FROM serving.publications
        WHERE source_id = %s AND release_id = %s
          AND transform_sha256 = %s AND status = %s
          AND attestation IS NOT DISTINCT FROM %s
        """,
        (
            metadata["source_id"],
            metadata["release_id"],
            code_hash,
            status,
            Jsonb(attested) if attested else None,
        ),
    ).fetchone()

    publication_id = existing["publication_id"] if existing else attempt_id

    if not existing:
        fields = (
            "source_id release_id snapshot_id state election_date dataset "
            "source_url raw_sha256 first_observed_at source_modified_at"
        ).split()

        conn.execute(
            sql.SQL("""
                INSERT INTO serving.publications
                    (publication_id, transform_sha256, status, attestation, {})
                VALUES (%s, %s, %s, %s, {})
            """).format(
                sql.SQL(", ").join(map(sql.Identifier, fields)),
                sql.SQL(", ").join(sql.Placeholder() for _ in fields),
            ),
            [
                publication_id,
                code_hash,
                status,
                Jsonb(attested) if attested else None,
                *[metadata[f] for f in fields],
            ],
        )

        for layer, model, target, columns in targets(metadata):
            identifiers = sql.SQL(", ").join(map(sql.Identifier, columns.split()))
            count = conn.execute(
                sql.SQL("""
                    INSERT INTO {} (publication_id, {})
                    SELECT %s, {} FROM {} WHERE release_id = %s
                """).format(
                    sql.Identifier(*target),
                    identifiers,
                    identifiers,
                    sql.Identifier(schema + "_" + layer, model),
                ),
                (publication_id, metadata["release_id"]),
            ).rowcount

            if count == 0:
                raise ValueError(f"No rows copied from {model}")

        if metadata["dataset"] == "election_results":
            votes_changed(
                conn, publication_id, after if historical else current and current["publication_id"]
            )

    if not historical:
        activate(conn, publication_id, metadata["source_id"])
    outcome = (
        "skipped"
        if not historical and current and current["publication_id"] == publication_id
        else "published"
    )

    conn.execute(
        """
        UPDATE ops.publication_attempts
        SET outcome = %s, publication_id = %s, previous_publication_id = %s,
            finished_at = clock_timestamp()
        WHERE attempt_id = %s
        """,
        (
            outcome,
            publication_id,
            current["publication_id"] if current and not historical else None,
            attempt_id,
        ),
    )

    return {"outcome": outcome, "publication_id": str(publication_id)}


def targets(metadata):
    """(candidate layer, model, serving relation, columns) frozen by a publication."""
    if metadata["dataset"] != "election_results":
        groups = "request_type party_registration sex race ethnicity ballot_count"
        return [
            (
                "staging",
                "stg_nc_absentee_demographics",
                ("nc", "county_absentee_demographics"),
                "county " + groups,
            ),
            (
                "marts",
                "nc_state_absentee_demographics",
                ("nc", "state_absentee_demographics"),
                groups,
            ),
        ]
    adapter = state_adapter(metadata["state"])
    copied = [
        (
            "marts",
            "contest_results",
            ("serving", "contest_results"),
            "state contest_id choice choice_party total_votes contest_votes vote_share",
        )
    ]
    if adapter.methods[1:]:
        copied.append(
            (
                "marts",
                "contest_method_results",
                ("serving", "contest_method_results"),
                "contest_id choice method votes",
            )
        )
    if adapter.county_results:
        copied.append(
            (
                "marts",
                "county_results",
                ("serving", "county_results"),
                "state county county_fips contest_id choice choice_party total_votes",
            )
        )
        if adapter.methods[1:]:
            copied.append(
                (
                    "marts",
                    "county_method_results",
                    ("serving", "county_method_results"),
                    "county county_fips contest_id choice method votes",
                )
            )
    if adapter.ranked_choice:
        copied.append(
            (
                "marts",
                "rcv_rounds",
                ("serving", "rcv_rounds"),
                "state county contest_id round kind choice votes outcome",
            )
        )
    if adapter.county_feed_status:
        copied.append(
            (
                "marts",
                "unit_status",
                ("serving", "unit_status"),
                "state county county_fips collection_status source_url raw_sha256 last_attempt_at "
                "last_success_at report_generated_at report_date "
                "precincts_reporting precincts_total "
                "absentee_scope affidavit_scope write_in_votes write_in_label issue",
            )
        )
    return copied


# The parser's own totals (parsers.results.finish) beside the dbt marts that derive them.
CROSS_CHECKS = (
    ("contest_results.csv", "contest_results", ("contest_id", "choice", "choice_party")),
    (
        "county_results.csv",
        "county_results",
        ("county", "county_fips", "contest_id", "choice", "choice_party"),
    ),
)


def parser_totals(metadata, name, columns):
    """The parser's own totals in one of its output files, verified against the hash the
    release recorded: {(key..., total_votes)} as text, a missing count as ""."""
    report = metadata.get("parser_report") or {}
    path = Path(metadata.get("report_path") or "").parent / name
    expected = (report.get("output_sha256") or {}).get(name)
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise ValueError(f"The parser's {name} for this release is unavailable") from error
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"The parser's {name} is not the one this release recorded")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8")))
    return Counter(tuple(row[c] for c in (*columns, "total_votes")) for row in reader)


def cross_check(conn, schema, metadata):
    """Refuse a candidate whose dbt contest and county totals differ from the parser's.

    The rules that derive county totals from precincts and statewide totals from
    counties are written twice, in finish() and in the dbt marts; this keeps the two
    from drifting apart unnoticed. Party and counts compare as text (a missing value is
    "", as the parser writes it)."""
    if metadata["dataset"] != "election_results":
        return {}
    checked = {}
    for name, model, columns in CROSS_CHECKS:
        statement = sql.SQL("SELECT {}, total_votes FROM {} WHERE release_id = %s").format(
            sql.SQL(", ").join(map(sql.Identifier, columns)),
            sql.Identifier(schema + "_marts", model),
        )
        built = Counter(
            tuple("" if row[c] is None else str(row[c]) for c in (*columns, "total_votes"))
            for row in conn.execute(statement, (metadata["release_id"],))
        )
        parsed = parser_totals(metadata, name, columns)
        if built != parsed:
            raise ValueError(
                f"dbt {model} differ from the parser's {name}: "
                f"{sum((parsed - built).values())} parser rows missing, "
                f"{sum((built - parsed).values())} dbt rows extra"
            )
        checked[model] = sum(built.values())
    return checked


def cleanup_candidate(conn, schema):
    for layer in ("marts", "staging"):
        conn.execute(
            sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema + "_" + layer))
        )


def candidate_fingerprints(conn, schema, *, lock=False):
    relations = conn.execute(
        "SELECT table_schema, table_name FROM information_schema.tables "
        "WHERE table_schema = ANY(%s) AND table_type='BASE TABLE' "
        "ORDER BY table_schema, table_name",
        ([schema + "_staging", schema + "_marts"],),
    ).fetchall()
    if not relations:
        raise ValueError("Candidate tables are missing")
    result = {}
    for row in relations:
        relation = sql.Identifier(row["table_schema"], row["table_name"])
        if lock:
            conn.execute(sql.SQL("LOCK TABLE {} IN SHARE MODE").format(relation))
        digest = hashlib.sha256()
        count = 0
        with conn.cursor(name="candidate_" + uuid.uuid4().hex) as cursor:
            cursor.execute(
                sql.SQL(
                    "SELECT to_jsonb(t)::text AS value FROM {} t "
                    'ORDER BY to_jsonb(t)::text COLLATE "C"'
                ).format(relation)
            )
            for record in cursor:
                digest.update(record["value"].encode() + b"\n")
                count += 1
        result[row["table_schema"] + "." + row["table_name"]] = {
            "rows": count,
            "sha256": digest.hexdigest(),
        }
    return result


def same_results(conn, metadata, current):
    """The live publication, if this release parsed to byte-identical outputs.

    Some official files embed their download time, so every collection is a new raw
    snapshot even when no vote changed. Publishing it again would rebuild identical
    tables, so the scheduled runner keeps the live publication instead. The new raw
    snapshot and its release stay recorded; only the redundant publication is skipped.

    A state with county feed health (``State.county_feed_status``) writes when each
    county was last checked beside its results, so that file differs every collection.
    Identical votes with new feed health refresh the live publication's health rows from
    this release, in place, instead of rebuilding its tables.
    """
    report = metadata.get("parser_report") or {}
    if not report.get("output_sha256"):
        return None
    previous = parser_report(conn, current["release_id"])
    if any(previous.get(key) != report.get(key) for key in SAME_OUTPUT_KEYS[1:]):
        return None
    mine, theirs = dict(report["output_sha256"]), dict(previous.get("output_sha256") or {})
    feeds_changed = False
    if state_adapter(metadata["state"]).county_feed_status:
        feeds_changed = mine.pop(FEED_FILE, None) != theirs.pop(FEED_FILE, None)
    if mine != theirs:
        return None
    if feeds_changed:
        refresh_county_feeds(conn, metadata["release_id"], current["publication_id"])
    return {
        "outcome": "already_current",
        "publication_id": str(current["publication_id"]),
        "release_id": metadata["release_id"],
        "identical_to_release": current["release_id"],
        **({"county_feeds_refreshed": True} if feeds_changed else {}),
    }


def refresh_county_feeds(conn, release_id, publication_id):
    """Replace a publication's unit status with the rows ``release_id`` loaded: the same units,
    as many as it had."""
    columns = sql.SQL(", ").join(map(sql.Identifier, FEED_COLUMNS))
    with conn.transaction():
        removed = conn.execute(
            "DELETE FROM serving.unit_status WHERE publication_id=%s", (publication_id,)
        ).rowcount
        inserted = conn.execute(
            sql.SQL(
                "INSERT INTO serving.unit_status (publication_id, state, {columns}) "
                "SELECT %s, state, {columns} FROM landing.unit_status WHERE release_id=%s"
            ).format(columns=columns),
            (publication_id, release_id),
        ).rowcount
        if not inserted or inserted != removed:
            raise ValueError(f"Unit status has {inserted} rows, not the {removed} it replaces")


def attestation(value):
    """An operator's attestation that the state certified a snapshot's results.

    ``mode`` is ``approved_snapshot`` (a snapshot of the state's unofficial source is its
    certified result) or ``certified_file`` (the state's separately published certified
    file). ``evidence_url`` is the state's own certification notice or file;
    ``attested_by`` is the operator's name, as they gave it.

    A state certifies race by race, and a recount holds back one: ``pending_contests`` (sorted
    contest IDs, such as ``["MN-US-HOU-01"]``) names the races the state has not certified, which
    the
    dashboard shows as official except those, and ``pending_note`` says why in a few words.
    """
    from datetime import date, datetime

    if isinstance(value, dict) and value.get("mode") == FEED_MODE:
        return feed_record(value)
    keys = {"mode", "evidence_url", "certified_on", "attested_by", "attested_at"}
    optional = {"pending_contests", "pending_note"}
    if not isinstance(value, dict) or not keys <= set(value) or set(value) - keys - optional:
        raise ValueError(
            "An attestation needs exactly: "
            + ", ".join(sorted(keys))
            + " (and may add "
            + ", ".join(sorted(optional))
            + ")"
        )
    value = check_pending_fields(value)
    if value["mode"] not in ATTESTATION_MODES:
        raise ValueError("Attestation mode must be approved_snapshot or certified_file")
    url = value["evidence_url"]
    if not isinstance(url, str) or not url.startswith("https://") or len(url) > 2000:
        raise ValueError("Attestation evidence must be an https URL")
    by = value["attested_by"]
    if not isinstance(by, str) or not by.strip() or len(by) > 200:
        raise ValueError("Attestation must name who attests")
    certified = date.fromisoformat(value["certified_on"])
    attested = datetime.fromisoformat(value["attested_at"])
    if attested.tzinfo is None or certified > attested.date():
        raise ValueError("Attestation time needs a timezone and must follow certification")
    return value


def modern(contest):
    """A contest ID as the convention writes it (docs/architecture/contest-ids.md). A record kept
    from before it names a race ``MN-01``, ``FL-SEN`` or ``LA-05-R``: it is read as the race it
    named, so a certification made then still holds back the same race."""
    if not isinstance(contest, str):
        raise ValueError(f"Not a contest ID: {contest!r}")
    return contests.current(contest)


def check_pending_fields(value):
    """``pending_contests`` (a sorted list of distinct contest IDs, as GA-US-SEN-2-S or
    LA-US-HOU-05-R) and ``pending_note`` (a few words, and only with the races) of a record.
    Returns the record with its races named as the convention writes them."""
    pending = value.get("pending_contests")
    if pending is not None:
        if (
            not isinstance(pending, list)
            or not pending
            or not all(isinstance(c, str) for c in pending)
            or pending != sorted(set(pending))
        ):
            raise ValueError("pending_contests must be a sorted list of distinct contest IDs")
        try:
            named = sorted({modern(c) for c in pending})
        except (ValueError, KeyError) as error:
            raise ValueError(
                "pending_contests must be a sorted list of distinct contest IDs"
            ) from error
        if len(named) != len(pending):
            raise ValueError("pending_contests must be a sorted list of distinct contest IDs")
        value = {**value, "pending_contests": named}
    note = value.get("pending_note")
    if note is not None and (
        pending is None or not isinstance(note, str) or not note.strip() or len(note) > 200
    ):
        raise ValueError("pending_note needs pending_contests and at most 200 characters")
    return value


def feed_record(value):
    """The record a publication carries when the state's own feed marks its results official
    but holds back some races (a runoff not yet certified), as ``mode`` ``source_feed`` with the
    races: no one attests it, and it is worked out from the feed again on every collection."""
    allowed = {"mode", "pending_contests", "pending_note"}
    if not isinstance(value, dict) or set(value) - allowed or not value.get("pending_contests"):
        raise ValueError("A source-feed record names the races its feed holds back, and no more")
    return check_pending_fields(value)


def feed_pending(metadata):
    """The races a release's own parse says its feed has not certified, as the record to
    publish, or None when it holds none back."""
    report = metadata.get("parser_report") or {}
    pending = report.get("pending_contests")
    if not pending:
        return None
    record = {"mode": FEED_MODE, "pending_contests": sorted(pending)}
    if report.get("pending_note"):
        record["pending_note"] = report["pending_note"]
    return feed_record(record)


def check_pending(state, attested):
    """The contests an attestation holds back must be the state's own races."""
    pending = (attested or {}).get("pending_contests")
    if not pending:
        return
    wrong = sorted(set(pending) - set(state_adapter(state).races))
    if wrong:
        raise ValueError(f"Contests pending certification are not {state}'s races: {wrong}")


def check_declared_pending(report, operator):
    """A certified file can carry races the state has not certified (Tennessee's Governor,
    kept from its unofficial results): its parse names them (``pending_contests``), and an
    operator's attestation must hold them back, so they are never shown as official."""
    declared = (report or {}).get("pending_contests") or []
    if operator and not set(declared) <= set(operator.get("pending_contests") or ()):
        raise ValueError(
            "The certified file holds races the state has not certified; name them pending: "
            + ", ".join(sorted(declared))
        )


def same_record(current, record):
    """Whether the live publication already carries the record a new one would. A collection
    carries no operator attestation of its own and leaves the live one's alone; it does not
    leave a source-feed record that has changed or gone (a runoff since certified)."""
    held = current.get("attestation")
    if record is None:
        return not held or held.get("mode") != FEED_MODE
    return held == record


def prepare(root, db, release_id, status, *, skip_current=False, attested=None, historical=False):
    """Transform and validate one release; retain an immutable checked checkpoint.

    An official status needs the state's own source to mark the snapshot official, or
    an operator's ``attested`` certification (see ``attestation``). A ``historical``
    release (see ``promote``) is compared with nothing live, and one already published
    with this code and status is not built again.
    """
    if status not in STATUSES:
        raise ValueError("Status must be test, unofficial or official")
    if attested is not None:
        attested = attestation(attested)
        if status != "official":
            raise ValueError("Only an official publication carries an attestation")
    root = root.resolve()
    attempt_id = uuid.uuid4()
    with connect(db) as conn:
        metadata = release_metadata(conn, release_id)
        # A source-feed record (the races a feed holds back) is no operator's attestation:
        # the feed must still mark the snapshot official.
        operator = attested if attested and attested["mode"] != FEED_MODE else None
        if (
            status == "official"
            and operator is None
            and parse_report.read(metadata["parser_report"] or {}).official != parse_report.OFFICIAL
        ):
            raise ValueError("The state's source does not mark this snapshot as official")
        # What the publication carries: the operator's attestation, else the races this
        # release's own feed holds back, worked out again from it every time.
        record = attested or (feed_pending(metadata) if status == "official" else None)
        check_pending(metadata["state"], record)
        check_declared_pending(metadata.get("parser_report"), operator)
        publication_lock(conn, metadata["state"])
        if attested and attested["mode"] == "approved_snapshot":
            # The operator checked the public dashboard against the certified results, so
            # only the snapshot it shows may be approved.
            live = current_publication(conn, metadata["source_id"])
            if not live or live["raw_sha256"] != metadata["raw_sha256"]:
                raise ValueError("Only the currently published snapshot can be approved")
        code_hash = project_hash(root, metadata)
        if historical:
            existing = conn.execute(
                "SELECT publication_id FROM serving.publications WHERE source_id = %s "
                "AND release_id = %s AND transform_sha256 = %s AND status = %s "
                "AND attestation IS NULL",
                (metadata["source_id"], release_id, code_hash, status),
            ).fetchone()
            if existing:
                return {
                    "outcome": "already_current",
                    "publication_id": str(existing["publication_id"]),
                    "release_id": release_id,
                }
        elif skip_current:
            current = current_publication(conn, metadata["source_id"])
            if (
                current
                and current["transform_sha256"] == code_hash
                and current["status"] == status
                and attested is None
                and same_record(current, record)
            ):
                rules = release_rules.for_source(metadata["source_id"])
                if current["release_id"] == release_id or rules.equivalent(conn, current, metadata):
                    return {
                        "outcome": "already_current",
                        "publication_id": str(current["publication_id"]),
                        "release_id": current["release_id"],
                    }
                if not rules.strict_copies:
                    same = same_results(conn, metadata, current)
                    if same:
                        return same
            require_forward_release(conn, current, metadata)
        schema = "p_" + metadata["state"].lower() + "_" + attempt_id.hex
        artifacts = root / "data/publications" / str(attempt_id)
        conn.execute(
            "INSERT INTO ops.publication_attempts "
            "(attempt_id, release_id, action, artifacts_path, candidate_schema, "
            "transform_sha256, requested_status, attestation) "
            "VALUES (%s,%s,'publish',%s,%s,%s,%s,%s)",
            (
                attempt_id,
                release_id,
                str(artifacts),
                schema,
                code_hash,
                status,
                Jsonb(record) if record else None,
            ),
        )
        try:
            results = build_candidate(root, db, metadata, schema, artifacts)
            if code_hash != project_hash(root, metadata):
                raise ValueError("Project files changed during the candidate build; retry")
            # dbt's totals must equal the parser's own before the candidate can publish.
            cross_check(conn, schema, metadata)
            with conn.transaction():
                fingerprints = candidate_fingerprints(conn, schema, lock=True)
                conn.execute(
                    "UPDATE ops.publication_attempts SET run_results=%s, "
                    "candidate_fingerprints=%s, validated_at=clock_timestamp() WHERE attempt_id=%s",
                    (Jsonb(results), Jsonb(fingerprints), attempt_id),
                )
            return {
                "outcome": "validated",
                "candidate_id": str(attempt_id),
                "release_id": release_id,
            }
        except Exception as exc:
            conn.execute(
                "UPDATE ops.publication_attempts SET outcome='failed', "
                "finished_at=clock_timestamp(), error_message=%s WHERE attempt_id=%s",
                (str(exc).replace(db.get("password", ""), "[redacted]")[:4000], attempt_id),
            )
            cleanup_candidate(conn, schema)
            raise


def publish_prepared(root, db, candidate_id, *, historical=False, after=None):
    """Promote only the pinned release and table contents which passed validation."""
    with connect(db) as conn:
        attempt = conn.execute(
            "SELECT * FROM ops.publication_attempts WHERE attempt_id=%s", (candidate_id,)
        ).fetchone()
        if not attempt:
            raise ValueError("Unknown candidate ID")
        metadata = release_metadata(conn, attempt["release_id"])
        publication_lock(conn, metadata["state"])
        if attempt["outcome"] in ("published", "skipped"):
            return {
                "outcome": "already_current",
                "publication_id": str(attempt["publication_id"]),
                "release_id": attempt["release_id"],
            }
        if attempt["outcome"] != "running" or not attempt["validated_at"]:
            raise ValueError("Candidate has not passed validation")
        if attempt["transform_sha256"] != project_hash(root.resolve(), metadata):
            raise ValueError("Project changed after validation; transform again")
        with conn.transaction():
            actual = candidate_fingerprints(conn, attempt["candidate_schema"], lock=True)
            if actual != attempt["candidate_fingerprints"]:
                raise ValueError("Candidate changed after validation; transform again")
            result = promote(
                conn,
                metadata,
                candidate_id,
                attempt["candidate_schema"],
                attempt["transform_sha256"],
                attempt["requested_status"],
                attempt["attestation"],
                historical=historical,
                after=after,
            )
        # Promotion is committed before cleanup; a cleanup failure must not undo publication.
        try:
            cleanup_candidate(conn, attempt["candidate_schema"])
        except Exception:
            print("Published; candidate schema cleanup needs attention", file=sys.stderr)
        return {**result, "attempt_id": str(candidate_id), "release_id": metadata["release_id"]}


def discard(db, candidate_id):
    """Drop a validated, unpublished candidate; its attempt is recorded as skipped."""
    with connect(db) as conn, conn.transaction():
        attempt = conn.execute(
            "SELECT * FROM ops.publication_attempts WHERE attempt_id=%s FOR UPDATE",
            (candidate_id,),
        ).fetchone()
        if not attempt or attempt["outcome"] != "running" or not attempt["validated_at"]:
            raise ValueError("Only a validated, unpublished candidate can be discarded")
        cleanup_candidate(conn, attempt["candidate_schema"])
        conn.execute(
            "UPDATE ops.publication_attempts SET outcome='skipped', finished_at=clock_timestamp()"
            " WHERE attempt_id=%s",
            (candidate_id,),
        )
    return {"outcome": "discarded", "candidate_id": str(candidate_id)}


def publish(
    root, db, release_id, status, *, skip_current=False, attested=None, historical=False,
    after=None,
):  # fmt: skip
    result = prepare(
        root, db, release_id, status, skip_current=skip_current, attested=attested,
        historical=historical,
    )  # fmt: skip
    if result["outcome"] == "already_current":
        return result
    return publish_prepared(root, db, result["candidate_id"], historical=historical, after=after)


def restore(db, publication_id):
    """Intentionally reactivate an already validated, frozen publication."""
    with connect(db) as conn:
        publication = conn.execute(
            """
            SELECT * FROM serving.publications
            WHERE publication_id = %s
            """,
            (publication_id,),
        ).fetchone()

        if not publication:
            raise ValueError("Unknown publication ID")

        publication_lock(conn, publication["state"])
        attempt_id = uuid.uuid4()

        with conn.transaction():
            current = conn.execute(
                """
                SELECT publication_id FROM serving.current_publications
                WHERE source_id = %s
                """,
                (publication["source_id"],),
            ).fetchone()

            activate(conn, publication_id, publication["source_id"])
            conn.execute(
                """
                INSERT INTO ops.publication_attempts
                    (attempt_id, release_id, action, outcome, publication_id,
                     previous_publication_id, finished_at)
                VALUES (
                    %s, %s, 'restore', 'published', %s, %s, clock_timestamp()
                )
                """,
                (
                    attempt_id,
                    publication["release_id"],
                    publication_id,
                    current["publication_id"] if current else None,
                ),
            )

        return {
            "outcome": "restored",
            "publication_id": str(publication_id),
        }
