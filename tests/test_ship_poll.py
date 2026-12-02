"""scripts/ship_release.sh's wait for CI: how often it polls GitHub (a local stand-in)."""

import json
import os
import re
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REVISION = "a" * 40
REQUIRED = ("test (ubuntu-latest)", "dashboard", "postgres-1", "postgres-2")


def script():
    return (ROOT / "scripts/ship_release.sh").read_text(encoding="utf-8")


def poller():
    """The Python the script runs on every poll."""
    return re.search(r"<<'PY' \|\| echo [^\n]*\n(.*?)\nPY\n", script(), re.S)[1]


class GitHub(BaseHTTPRequestHandler):
    """Serves one commit's check runs, saying how many requests are left this hour."""

    def do_GET(self):
        server = self.server
        server.requests.append(self.path)
        if server.status:
            self.send_response(server.status)
            self.end_headers()
            return
        if self.path.startswith("/actions/runs"):
            body = json.dumps({"workflow_runs": []}).encode()
        else:
            body = json.dumps({"check_runs": server.runs}).encode()
        self.send_response(200)
        self.send_header("X-RateLimit-Remaining", str(server.left))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def runs(conclusions):
    return [
        {"id": i, "name": name, "status": "completed" if c else "in_progress", "conclusion": c}
        for i, (name, c) in enumerate(zip(REQUIRED, conclusions))
    ]


class ShipPollTests(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), GitHub)
        self.server.requests, self.server.status, self.server.runs, self.server.left = (
            [],
            None,
            [],
            50,
        )
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def poll(self, **environment):
        url = f"http://127.0.0.1:{self.server.server_address[1]}"
        done = subprocess.run(
            [sys.executable, "-I", "-c", poller(), url, REVISION, "1800"],
            env={**os.environ, **environment},
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def test_passed_failed_and_still_running_are_told_apart(self):
        self.server.runs = runs(["success"] * 4)
        self.assertTrue(self.poll().startswith("passed"))
        self.server.runs = runs(["success", "failure", "success", "success"])
        self.assertTrue(self.poll().startswith("failed"))
        self.server.runs = runs(["success", "success", None])
        self.assertTrue(self.poll().startswith("waiting"))

    def test_it_polls_every_fifteen_seconds_and_slows_as_the_allowance_runs_down(self):
        self.server.runs = runs(["success", None])
        for left, pause in ((59, 15), (40, 15), (39, 30), (15, 30), (14, 120), (0, 120)):
            with self.subTest(left=left):
                self.server.left = left
                self.assertTrue(self.poll().endswith(f"pause={pause}"), left)
        self.assertTrue(self.poll(SHIP_POLL_SECONDS="45").endswith("pause=120"))
        self.server.left = 59
        self.assertTrue(self.poll(SHIP_POLL_SECONDS="45").endswith("pause=45"))

    def test_the_queue_is_looked_at_only_while_no_job_has_appeared(self):
        self.poll()
        self.assertTrue(any(p.startswith("/actions/runs") for p in self.server.requests))
        self.server.requests.clear()
        self.server.runs = runs(["success", None])
        self.poll()
        self.assertFalse(any(p.startswith("/actions/runs") for p in self.server.requests))

    def test_an_exhausted_allowance_or_an_unknown_revision_is_told_apart(self):
        for status, expected in (
            (403, "waiting rate-limited pause=120"),
            (422, "failed unknown-revision"),
        ):
            with self.subTest(status):
                self.server.status = status
                self.assertEqual(self.poll(), expected)

    def test_the_script_sleeps_for_the_pause_the_poll_names(self):
        self.assertIn('[[ "$verdict" == *pause=* ]] && pause="${verdict##*pause=}"', script())
        self.assertIn('sleep "$pause"', script())


if __name__ == "__main__":
    unittest.main()
