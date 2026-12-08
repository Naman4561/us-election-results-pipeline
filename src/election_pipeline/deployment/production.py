"""Reaching production from the host: its database settings, keeping secrets out of what is
printed, the guard against running beside a backup, and what is published right now.
"""

from __future__ import annotations

from election_pipeline.database import connect
from election_pipeline.deployment import containers


def db_settings(prod, *, writer=False):
    return {
        "host": prod.get("POSTGRES_HOST", "127.0.0.1"),
        "port": int(prod.get("POSTGRES_PORT", "5432")),
        "dbname": prod["POSTGRES_DB"],
        "user": prod["PIPELINE_DB_USER" if writer else "POSTGRES_USER"],
        "password": prod["PIPELINE_DB_PASSWORD" if writer else "POSTGRES_PASSWORD"],
        "connect_timeout": 5,
    }


def redacted(text, prod):
    for key, secret in prod.items():
        if "PASSWORD" in key and secret:
            text = text.replace(secret, "[redacted]")
    return text


def require_no_backup():
    active = containers.command(
        ["systemctl", "show", "--value", "-p", "ActiveState", "election-backup.service"]
    )
    if active in ("active", "activating", "deactivating", "reloading"):
        raise ValueError("A backup is running; retry after it finishes")


def live_results(prod):
    """{source: (publication_id, raw_sha256)} for every live results publication."""
    with connect(db_settings(prod)) as conn:
        return {
            r["source_id"]: (str(r["publication_id"]), r["raw_sha256"])
            for r in conn.execute(
                "SELECT c.source_id, c.publication_id, p.raw_sha256 "
                "FROM serving.current_publications c "
                "JOIN serving.publications p USING (publication_id) "
                "WHERE p.dataset = 'election_results'"
            )
        }
