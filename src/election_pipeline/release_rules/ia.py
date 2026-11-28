"""Iowa: Clarity can return distinct bundles of the same results version."""

from election_pipeline.release_rules import Rules


class Iowa(Rules):
    # Iowa requires matching Clarity markers and a full loaded-row comparison.
    strict_copies = True

    def equivalent(self, conn, current, metadata):
        if metadata["snapshot_id"] == current["snapshot_id"]:
            return False
        return conn.execute(
            """
            WITH markers AS (
                SELECT snapshot_id, metadata #>> '{components,0,sha256}' AS marker_sha
                FROM ops.fetch_attempts
                WHERE source_id = %(source_id)s
                  AND snapshot_id IN (%(incoming_snapshot)s, %(published_snapshot)s)
                  AND http_status = 200 AND outcome IN ('downloaded', 'unchanged')
                  AND metadata #>> '{components,0,name}' = 'current_ver.txt'
                  AND metadata #>> '{components,0,url}' = %(source_url)s
                  AND metadata #>> '{components,0,sha256}' ~ '^[a-f0-9]{64}$'
            ), incoming AS (
                SELECT to_jsonb(r) - 'release_id' - 'source_line' AS result
                FROM landing.results r WHERE release_id = %(incoming_release)s
            ), published AS (
                SELECT to_jsonb(r) - 'release_id' - 'source_line' AS result
                FROM landing.results r WHERE release_id = %(published_release)s
            )
            SELECT
                (SELECT count(DISTINCT snapshot_id) = 2 AND count(DISTINCT marker_sha) = 1
                 FROM markers)
                AND EXISTS (
                    SELECT 1 FROM ops.processing_releases
                    WHERE release_id = %(published_release)s
                      AND parser_report->>'source_update_text' = %(update_text)s
                )
                AND EXISTS (SELECT 1 FROM incoming)
                AND NOT EXISTS (
                    (SELECT result FROM incoming EXCEPT ALL SELECT result FROM published)
                    UNION ALL
                    (SELECT result FROM published EXCEPT ALL SELECT result FROM incoming)
                ) AS equivalent
            """,
            {
                "source_id": metadata["source_id"],
                "source_url": metadata["source_url"],
                "incoming_snapshot": metadata["snapshot_id"],
                "published_snapshot": current["snapshot_id"],
                "incoming_release": metadata["release_id"],
                "published_release": current["release_id"],
                "update_text": metadata["parser_report"].get("source_update_text"),
            },
        ).fetchone()["equivalent"]


RULES = Iowa()
