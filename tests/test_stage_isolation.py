"""A stage that fails stops its own source's run there and nothing before it.

Collection is the first stage of a run and commits the raw file before parsing starts, so a
parser that breaks on election night leaves collection running: every later run still fetches,
validates and archives the new file, and the results already published stay served.
"""

import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from test_collection import Handler, synthetic_zip

from election_pipeline import database, publication, workflow
from election_pipeline.settings import CollectorSettings, Source
from election_pipeline.storage import ArchiveStore, file_hash


class StageIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = Source(
            "test_source",
            "NC",
            "2026-11-03",
            f"http://127.0.0.1:{self.server.server_port}/results.zip",
            expected_members=("results.txt",),
        )
        self.settings = CollectorSettings(backoff_seconds=0, max_retry_wait_seconds=0)
        self.first, self.second = synthetic_zip(b"first\n1\n"), synthetic_zip(b"second\n2\n")
        Handler.requests = []
        Handler.responses = [{"body": self.first}, {"body": self.second}]
        # Nothing past the parse stage may run while the parser is broken.
        self.load = self.enterContext(patch.object(database, "load_parsed"))
        self.publish = self.enterContext(patch.object(publication, "publish"))

    def run_source(self):
        return workflow.run_source(
            self.source,
            self.settings,
            self.root,
            root=Path(__file__).resolve().parents[1],
            status="test",
        )

    def test_a_broken_parser_leaves_collection_archiving_every_new_file(self):
        store = ArchiveStore(self.root, self.source)
        with patch.object(workflow, "parse_source", side_effect=ValueError("parser broke")):
            one = self.run_source()
            self.assertEqual(one["outcome"], "failed")
            self.assertIn("parser broke", one["error"])
            self.assertEqual(store.read_state()["sha256"], file_hash_of(self.first))
            two = self.run_source()
        self.assertEqual(two["outcome"], "failed")
        # The second run collected the newer file although the parse of the first had failed.
        self.assertEqual(
            [(s["stage"], s["outcome"]) for s in two["stages"]],
            [("collect", "downloaded"), ("parse", "failed")],
        )
        self.assertEqual(len(Handler.requests), 2)
        self.assertEqual(store.read_state()["sha256"], file_hash_of(self.second))
        for body in (self.first, self.second):
            self.assertTrue(store.archive_path(file_hash_of(body)).is_file())
        # Nothing was loaded or published from either run, so the live results are unchanged.
        self.load.assert_not_called()
        self.publish.assert_not_called()


def file_hash_of(body):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "x"
        path.write_bytes(body)
        return file_hash(path)


if __name__ == "__main__":
    unittest.main()
