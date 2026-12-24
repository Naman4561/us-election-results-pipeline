"""Relabel a source's old ``test`` publications as ``unofficial``.

A source brought up as ``test`` publishes under that status until ``deploy mark-unofficial`` moves
it; the publications it made before stay ``test`` and read as test data in the history. Once the
source is the state's unofficial results, those earlier publications are the same results under
the right name. Only ``test`` becomes ``unofficial``; nothing else about a publication changes, and
the source's live publication is never touched.

A publication whose twin already exists (same source, release and transform, already
``unofficial``) is left as it is: the table holds one row per source, release, transform and
status. See docs/architecture/adopting-history.md.
"""

from election_pipeline.database import connect

TESTS = """
SELECT p.publication_id, p.published_at,
       EXISTS (SELECT 1 FROM serving.publications u
               WHERE u.source_id = p.source_id AND u.release_id = p.release_id
                 AND u.transform_sha256 = p.transform_sha256 AND u.status = 'unofficial') AS twin,
       EXISTS (SELECT 1 FROM serving.current_publications c
               WHERE c.publication_id = p.publication_id) AS live
FROM serving.publications p
WHERE p.source_id = %s AND p.status = 'test'
ORDER BY p.published_at
"""


def plan(conn, source):
    """What relabelling ``source``'s test publications would do. Nothing is changed."""
    if not conn.execute("SELECT 1 FROM ops.sources WHERE source_id = %s", (source,)).fetchone():
        raise ValueError(f"{source} is not a known source")
    rows = conn.execute(TESTS, (source,)).fetchall()
    if any(row["live"] for row in rows):
        raise ValueError(
            f"{source}'s live publication is a test publication: "
            "move the source with `deploy mark-unofficial` first"
        )
    movable = [row for row in rows if not row["twin"]]
    left = [row for row in rows if row["twin"]]
    return {
        "source_id": source,
        "test_publications": len(rows),
        "to_relabel": len(movable),
        "left_as_test": [str(row["publication_id"]) for row in left],
        "first_published_at": rows[0]["published_at"].isoformat() if rows else None,
        "last_published_at": rows[-1]["published_at"].isoformat() if rows else None,
    }


def apply(settings, source):
    """Relabel them in one transaction; the result lists what changed and what stayed."""
    with connect(settings) as conn:
        found = plan(conn, source)
        with conn.transaction():
            changed = conn.execute(
                "UPDATE serving.publications p SET status = 'unofficial'"
                " WHERE p.source_id = %s AND p.status = 'test'"
                " AND NOT EXISTS (SELECT 1 FROM serving.publications u"
                "   WHERE u.source_id = p.source_id AND u.release_id = p.release_id"
                "   AND u.transform_sha256 = p.transform_sha256 AND u.status = 'unofficial')"
                " AND NOT EXISTS (SELECT 1 FROM serving.current_publications c"
                "   WHERE c.publication_id = p.publication_id)"
                " RETURNING p.publication_id",
                (source,),
            ).fetchall()
    return {
        "outcome": "relabelled" if changed else "unchanged",
        "source_id": source,
        "relabelled": len(changed),
        "publication_ids": sorted(str(row["publication_id"]) for row in changed),
        "left_as_test": found["left_as_test"],
    }
