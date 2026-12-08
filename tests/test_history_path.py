"""The whole history path on a real database: an old source's era snapshot is adopted by the real
publish job and the old id is retired, as `adopt-history` and `retire-source` do in production.

The only stand-in is that the job runs in this process, not in the release image's container.
"""

import hashlib
import shutil
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_adopt import DATE, NEW, OLD, Fixture, idle_lock

from election_pipeline import database, workflow
from election_pipeline.deployment import adopt, retire
from election_pipeline.parsers import scope
from election_pipeline.paths import repo_root
from election_pipeline.settings import load_config

ARCHIVE = Path(__file__).parent / "fixtures" / "eras" / "MN" / "before-governor.zip"


class HistoryPathTests(Fixture):
    def setUp(self):
        super().setUp()
        self.settings, sources = load_config(repo_root() / "config")
        self.new_source = sources[NEW]
        self.old_source = replace(self.new_source, source_id=OLD)
        self.sha = hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()

    def run_job(self, source, sha, status, *, historical, after=None):
        with (
            patch.object(database, "connection_settings", return_value=self.db),
            scope.earlier_snapshot(),
        ):
            return workflow.run_source(
                source,
                self.settings,
                self.data,
                root=repo_root(),
                status=status,
                replay_sha256=sha,
                publish_replay=True,
                historical=historical,
                after=after,
            )

    def old_source_collected_it_and_published_it_live(self):
        target = self.data / "raw" / "MN" / DATE / OLD / f"{self.sha}.zip"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ARCHIVE, target)
        result = self.run_job(self.old_source, self.sha, "unofficial", historical=False)
        self.assertEqual(result["outcome"], "succeeded", result)

    def live(self, source):
        row = self.conn.execute(
            "SELECT publication_id FROM serving.current_publications WHERE source_id = %s",
            (source,),
        ).fetchone()
        return row["publication_id"] if row else None

    def test_an_era_snapshot_is_adopted_by_the_real_job_and_the_old_id_retired(self):
        self.old_source_collected_it_and_published_it_live()
        old_live = self.live(OLD)
        self.assertIsNotNone(old_live)

        def job(source_id, sha256, status, after):
            self.assertEqual(source_id, NEW)
            return self.run_job(self.new_source, sha256, status, historical=True, after=after)

        adopted = adopt.apply(
            self.db, self.data, self.control, OLD, NEW, job, worker_lock=idle_lock
        )
        self.assertEqual(adopted["outcome"], "adopted", adopted)
        self.assertEqual(adopted["adopted"], 1)
        self.assertEqual(adopted["absent_contests"], {"MN-ST-GOV": 1})
        record = self.conn.execute(
            "SELECT * FROM ops.history_adoptions WHERE old_source_id = %s", (OLD,)
        ).fetchone()
        self.assertEqual(record["absent_contests"], ["MN-ST-GOV"])
        self.assertIsNone(self.live(NEW))  # history is never live
        self.assertEqual(self.live(OLD), old_live)  # and adopting changed nothing of the old id

        # Retiring needs only that the successor is a configured, catalogued source.
        found = retire.plan(self.conn, OLD, NEW, {NEW}, {NEW}, self.data)
        self.assertEqual(found["conflicts"], [])
        self.assertEqual(found["adopted"], 1)
        self.assertEqual(found["adoptable_left"], 0)

        retired = retire.apply(self.db, OLD, NEW, {NEW}, {NEW}, self.data)
        self.assertEqual(retired["outcome"], "retired")
        self.assertIsNone(self.live(OLD))
        kept = self.conn.execute(
            "SELECT count(*) AS n FROM serving.publications WHERE source_id = %s", (OLD,)
        ).fetchone()["n"]
        self.assertEqual(kept, 1)  # the old id's publication is still there

        retire.restore(self.db, OLD)
        self.assertEqual(self.live(OLD), old_live)


if __name__ == "__main__":
    unittest.main()
