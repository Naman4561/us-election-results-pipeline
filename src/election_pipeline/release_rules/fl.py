"""Florida: results.txt carries no report time, so releases are ordered by the file's own
Last-Modified headers, which the same bytes may have been served with over a range of times."""

from email.utils import parsedate_to_datetime

from election_pipeline.release_rules import Rules


def file_modified_range(conn, source_id, snapshot_id, source_url):
    """Collect the bounds of valid timestamps observed for identical file bytes."""
    headers = conn.execute(
        """
        SELECT metadata #>> '{components,0,headers,last-modified}' AS modified,
               min(finished_at) AS first_seen
        FROM ops.fetch_attempts
        WHERE source_id = %s AND snapshot_id = %s AND http_status = 200
          AND outcome IN ('downloaded', 'unchanged') AND finished_at IS NOT NULL
          AND metadata #>> '{components,0,name}' = 'results.txt'
          AND metadata #>> '{components,0,url}' = %s
          AND metadata #>> '{components,0,headers,last-modified}' IS NOT NULL
        GROUP BY 1
        """,
        (source_id, snapshot_id, source_url),
    ).fetchall()
    if not headers:
        return None
    timestamps = []
    for header in headers:
        try:
            modified = parsedate_to_datetime(header["modified"])
        except (ValueError, TypeError, OverflowError):
            return None
        if modified.tzinfo is None or modified > header["first_seen"]:
            return None
        timestamps.append(modified)
    return min(timestamps), max(timestamps)


class Florida(Rules):
    # Florida needs to advance the published file timestamp, so a byte-different copy is
    # never taken for the live data.
    strict_copies = True

    def describe(self, conn, row):
        modified_range = file_modified_range(
            conn, row["source_id"], row["snapshot_id"], row["source_url"]
        )
        row["source_modified_range"] = modified_range
        row["source_modified_at"] = modified_range[1] if modified_range else None

    def forward(self, conn, current, metadata):
        if current["snapshot_id"] == metadata["snapshot_id"]:
            return False
        incoming_range = metadata["source_modified_range"]
        if incoming_range:
            current_range = file_modified_range(
                conn, metadata["source_id"], current["snapshot_id"], metadata["source_url"]
            )
            if current_range:
                if incoming_range[1] < current_range[0]:
                    raise ValueError("An earlier Florida source file requires an explicit restore")
                if incoming_range[0] > current_range[1]:
                    return True
        if metadata["snapshot_id"] < current["snapshot_id"]:
            raise ValueError("An earlier release requires an explicit restore")
        return False


RULES = Florida()
