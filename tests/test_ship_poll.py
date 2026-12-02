"""scripts/ship_release.sh's wait for CI: how often it polls GitHub (a local stand-in)."""

import ast
import json
import os
import re
import subprocess
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from test_check_pipeline import ci_jobs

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


def runs(conclusions, running_for=3600):
    """The required jobs, those without a conclusion running for `running_for` seconds."""
    started = datetime.now(timezone.utc) - timedelta(seconds=running_for)
    return [
        {
            "id": i,
            "name": name,
            "status": "completed" if c else "in_progress",
            "conclusion": c,
            "started_at": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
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

    def test_no_poll_is_made_before_the_running_jobs_could_have_finished(self):
        # postgres-1 has never passed in under 170 seconds; the cap is two minutes.
        for ran, pause in ((5, 120), (100, 70), (150, 20), (160, 15), (400, 15)):
            with self.subTest(running_for=ran):
                self.server.runs = runs(["success", "success", None], running_for=ran)
                # The poll starts a moment after the job's start time was made: allow a few seconds.
                found = int(self.poll().rsplit("pause=", 1)[1])
                self.assertTrue(max(15, pause - 8) <= found <= pause, (ran, found))
        # A queued job has not started: the whole floor still lies ahead.
        queued = runs(["success", "success", None])
        queued[2]["started_at"] = None
        self.server.runs = queued
        self.assertTrue(self.poll().endswith("pause=120"))
        # The allowance still slows it further, and a job it knows nothing of adds no wait.
        self.server.left = 10
        self.server.runs = runs(["success", "success", None])
        self.server.runs.append({"id": 9, "name": "new-job", "status": "in_progress"})
        self.assertTrue(self.poll().startswith("waiting"))
        self.assertTrue(self.poll().endswith("pause=120"))
        self.server.left = 50
        self.assertTrue(self.poll().endswith("pause=15"))

    def test_every_job_it_has_a_floor_for_exists(self):
        found = re.search(r"^FLOOR = (\{.*?\})$", poller(), re.S | re.M)
        floor = ast.literal_eval(found[1])
        self.assertLessEqual(set(floor), ci_jobs())
        self.assertTrue(all(0 < seconds <= 300 for seconds in floor.values()))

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
