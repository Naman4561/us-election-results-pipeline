"""scripts/ship_release.sh's wait for CI: when it polls and what it remembers (a stand-in)."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REVISION = "a" * 40
REQUIRED = ("test (ubuntu-latest)", "dashboard", "postgres-1", "postgres-2", "postgres-3")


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


def stamp(seconds_ago):
    when = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def runs(conclusions, running_for=120, took=300):
    """The required jobs: those with a conclusion finished 10 seconds ago after `took` seconds,
    the others have been running for `running_for` seconds."""
    return [
        {
            "id": i,
            "name": name,
            "status": "completed" if c else "in_progress",
            "conclusion": c,
            "started_at": stamp(10 + took if c else running_for),
            "completed_at": stamp(10) if c else None,
        }
        for i, (name, c) in enumerate(zip(REQUIRED, conclusions))
    ]


class ShipPollTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.history = Path(temporary.name) / "state" / "ci-history.jsonl"
        self.server = HTTPServer(("127.0.0.1", 0), GitHub)
        self.server.requests, self.server.status, self.server.runs = [], None, []
        self.server.left = 50
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def poll(self, **environment):
        url = f"http://127.0.0.1:{self.server.server_address[1]}"
        done = subprocess.run(
            [sys.executable, "-I", "-c", poller(), url, REVISION, "1800"],
            env={
                **os.environ,
                "SHIP_SUITE": "suite-a",
                "SHIP_HISTORY": str(self.history),
                **environment,
            },
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def pause(self, **environment):
        return int(self.poll(**environment).rsplit("pause=", 1)[1])

    def remember(self, *records):
        self.history.parent.mkdir(parents=True, exist_ok=True)
        lines = [{"suite": s, "revision": f"r{i}", "jobs": j} for i, (s, j) in enumerate(records)]
        self.history.write_text("".join(json.dumps(line) + "\n" for line in lines))

    def saved(self):
        return [json.loads(line) for line in self.history.read_text().splitlines()]

    def test_passed_failed_and_still_running_are_told_apart(self):
        self.server.runs = runs(["success"] * len(REQUIRED))
        self.assertTrue(self.poll().startswith("passed"))
        self.server.runs = runs(["success", "failure", "success", "success"])
        self.assertTrue(self.poll().startswith("failed"))
        self.server.runs = runs(["success", "success", None])
        self.assertTrue(self.poll().startswith("waiting"))

    def test_ci_that_runs_past_half_an_hour_is_hung_not_waited_out(self):
        # A required job still running, or one that never reports (renamed), thirty-one minutes
        # after CI started.
        self.server.runs = runs(["success", "success", None], running_for=1860)
        self.assertTrue(self.poll().startswith("hung"))
        self.server.runs = runs(["success", "success"], running_for=1860, took=1860)
        self.assertTrue(self.poll().startswith("hung"))
        # Not yet: twenty-eight minutes is still waiting, and the limit is a setting.
        self.server.runs = runs(["success", "success", None], running_for=1700)
        self.assertTrue(self.poll().startswith("waiting"))
        self.server.runs = runs(["success", "success", None], running_for=700)
        self.assertTrue(self.poll(SHIP_HUNG_SECONDS="600").startswith("hung"))

    def test_a_failure_or_a_pass_is_never_called_hung(self):
        self.server.runs = runs(["success", "failure"], running_for=1860, took=1860)
        self.assertTrue(self.poll().startswith("failed"))
        self.server.runs = runs(["success"] * len(REQUIRED), took=1860)
        self.assertTrue(self.poll().startswith("passed"))

    def test_it_polls_every_fifteen_seconds_and_slows_as_the_allowance_runs_down(self):
        self.server.runs = runs(["success", None])
        for left, pause in ((59, 15), (40, 15), (39, 30), (15, 30), (14, 120), (0, 120)):
            with self.subTest(left=left):
                self.server.left = left
                self.assertEqual(self.pause(), pause)
        self.assertEqual(self.pause(SHIP_POLL_SECONDS="45"), 120)
        self.server.left = 59
        self.assertEqual(self.pause(SHIP_POLL_SECONDS="45"), 45)

    def test_with_no_history_there_is_no_floor_and_a_running_job_is_polled_at_once(self):
        self.server.runs = runs(["success", "success", None], running_for=5)
        self.assertEqual(self.pause(), 15)

    def test_a_job_is_not_looked_at_before_the_fastest_of_the_last_five_runs_of_its_suite(self):
        # Oldest first: only the last five count, and another suite's faster runs do not.
        times = [400, 300, 260, 250, 240, 230, 220]
        self.remember(
            *[("suite-a", {"postgres-1": t}) for t in times], ("suite-b", {"postgres-1": 30})
        )
        # The fastest of the last five is 220 s, less a tenth: 198 s.
        for ran, expected in ((5, 120), (100, 98), (150, 48), (190, 15), (400, 15)):
            with self.subTest(running_for=ran):
                self.server.runs = runs(["success", "success", None], running_for=ran)
                # The poll starts a moment after the job's start time was made.
                self.assertTrue(max(15, expected - 8) <= self.pause() <= expected, ran)
        # A faster run than the last five moves the floor down once it is among them.
        self.remember(*[("suite-a", {"postgres-1": t}) for t in times[1:] + [100]])
        self.server.runs = runs(["success", "success", None], running_for=60)
        self.assertTrue(22 <= self.pause() <= 30)  # 90 s less the 60 already run

    def test_a_new_suite_starts_from_its_last_run_alone_and_an_unknown_one_has_no_floor(self):
        self.remember(("suite-a", {"postgres-1": 100}), ("suite-b", {"postgres-1": 100}))
        self.server.runs = runs(["success", "success", None], running_for=20)
        self.assertTrue(62 <= self.pause(SHIP_SUITE="suite-b") <= 70)  # 90 s less 20
        self.assertEqual(self.pause(SHIP_SUITE="suite-c"), 15)  # nothing yet for this suite
        self.assertEqual(self.pause(SHIP_SUITE="unknown"), 15)
        queued = runs(["success", "success", None])
        queued[2]["started_at"] = None  # not started: the whole floor still lies ahead
        self.server.runs = queued
        self.assertEqual(self.pause(SHIP_SUITE="suite-b"), 90)

    def test_a_job_with_no_floor_adds_no_wait_and_the_allowance_still_applies(self):
        self.remember(("suite-a", {"postgres-1": 400}))
        self.server.runs = runs(["success", "success", "success", None], running_for=1)
        self.server.runs.append({"id": 9, "name": "new-job", "status": "in_progress"})
        self.assertEqual(self.pause(), 15)  # postgres-2 has no floor, new-job none
        self.server.runs = runs(["success", "success", None], running_for=1)
        self.server.left = 10
        self.assertEqual(self.pause(), 120)

    def test_a_passed_run_is_remembered_once_with_its_jobs_times_and_when_it_was_seen(self):
        self.server.runs = runs(["success"] * len(REQUIRED), took=250)
        said = self.poll()
        self.assertTrue(said.startswith("passed"), said)
        self.assertRegex(said, r"finished \d\d:\d\d:\d\dZ, seen \d+s later")
        self.assertIn("postgres-1=250s", said)
        self.assertEqual(
            self.saved(),
            [{"suite": "suite-a", "revision": REVISION, "jobs": dict.fromkeys(REQUIRED, 250)}],
        )
        self.poll()
        self.assertEqual(len(self.saved()), 1)  # the same revision is not added twice
        self.poll(SHIP_SUITE="suite-b")  # a changed suite builds its own history
        self.assertEqual([r["suite"] for r in self.saved()], ["suite-a", "suite-b"])

    def test_a_job_that_ran_on_after_the_release_could_go_ahead_is_not_remembered(self):
        # The Windows suite finishes after every required job: waiting for it is not part of CI's
        # time, so it must not hold the next poll back. A job done before them is kept.
        self.server.runs = runs(["success"] * len(REQUIRED), took=250)
        self.server.runs.append(
            {
                "id": 8,
                "name": "test (windows-latest)",
                "status": "completed",
                "conclusion": "success",
                "started_at": stamp(500),
                "completed_at": stamp(2),
            }
        )
        self.server.runs.append(
            {
                "id": 9,
                "name": "lint",
                "status": "completed",
                "conclusion": "success",
                "started_at": stamp(300),
                "completed_at": stamp(280),
            }
        )
        self.poll()
        self.assertEqual(self.saved()[0]["jobs"]["lint"], 20)
        self.assertNotIn("test (windows-latest)", self.saved()[0]["jobs"])
        # So a Windows run still going adds no wait, however long it has been going.
        self.remember(("suite-a", {"postgres-1": 400}))
        self.server.runs = runs(["success"] * (len(REQUIRED) - 1) + [None])
        self.server.runs.append(
            {
                "id": 8,
                "name": "test (windows-latest)",
                "status": "in_progress",
                "conclusion": None,
                "started_at": stamp(1),
            }
        )
        self.assertEqual(self.pause(), 15)

    def test_a_history_that_cannot_be_read_or_written_never_stops_a_ship(self):
        self.server.runs = runs(["success"] * len(REQUIRED))
        self.history.parent.parent.mkdir(parents=True, exist_ok=True)
        self.history.parent.write_text("a file where the folder would go")
        self.assertTrue(self.poll().startswith("passed"))
        self.history.parent.unlink()
        self.remember(("suite-a", {}))
        self.history.write_text("not json\n[]\n" + json.dumps({"suite": "suite-a"}) + "\n")
        self.assertTrue(self.poll().startswith("passed"))
        self.assertTrue(self.poll(SHIP_HISTORY="").startswith("passed"))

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

    def test_the_script_names_the_suite_by_the_workflow_at_the_revision_and_sleeps_the_pause(self):
        text = script()
        self.assertIn("/$revision/.github/workflows/ci.yml", text)
        self.assertIn('suite="$(sha256sum <<<"$body" | cut -c1-16)"', text)
        self.assertIn("suite=unknown", text)  # a workflow that cannot be fetched names no suite
        self.assertIn('SHIP_SUITE="$suite" SHIP_HISTORY="$history"', text)
        self.assertIn('[[ "$verdict" == *pause=* ]] && pause="${verdict##*pause=}"', text)
        self.assertIn('sleep "$pause"', text)

    def test_a_source_a_release_renames_is_renamed_after_staging_and_before_the_release(self):
        text = script()
        # OLD=NEW names a rename; a plain source id is a moved source, as before.
        self.assertIn('[[ "$source" =~ ^[a-z]{2}_[a-z0-9_]+=[a-z]{2}_[a-z0-9_]+$ ]]', text)
        self.assertIn('renames+=("$source")', text)
        self.assertIn('moved+=(--moved-source "$source")', text)
        staged = text.index("printf '== staging")
        renaming = text.index("rename-source --from")
        releasing = text.index("printf '== releasing")
        self.assertLess(staged, renaming)
        self.assertLess(renaming, releasing)
        # It runs the staged release's own code (which names the new id), and applies.
        self.assertIn(
            '"$release/.venv/bin/python" "$release/scripts/deploy.py" rename-source', text
        )
        self.assertIn("--apply", text[renaming:releasing])
        # A rename that is not recorded as done stops the ship before the release.
        self.assertIn('"renamed", "resumed", "already_renamed"', text[renaming:releasing])


def real_bash():
    """A bash that runs scripts, or None. On Windows, ``bash`` can be the WSL launcher in System32,
    which on a CI runner has no distribution and prints its own complaint (in UTF-16) instead of
    running anything; Git's bash sits in ``bin`` beside its ``cmd`` and ``mingw64`` folders."""
    if sys.platform != "win32":
        return shutil.which("bash")
    git = shutil.which("git")
    for folder in Path(git).resolve().parents[:3] if git else ():
        candidate = folder / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return None


@unittest.skipUnless(real_bash(), "needs a real bash (on Windows, Git's)")
class ShipOutcomeTests(unittest.TestCase):
    """The result line says "released" only when the last step passed, not for any exit 0."""

    def run_snippet(self, body):
        text = script()
        header = re.search(r"(now\(\) \{.*?trap 'exit 129' HUP\n)", text, re.S)[1]
        shell = f"revision={REVISION}\n{header}\n{body}\n"
        # On stdin, with LF line endings on every platform: a path or a -c argument is mangled
        # by the Windows shells.
        done = subprocess.run(
            [real_bash(), "-s"],
            input=shell.encode(),
            capture_output=True,
            timeout=30,
            check=False,
        )
        return done.stdout.decode()

    def test_a_finished_ship_is_released(self):
        out = self.run_snippet("shipped=1; exit 0")
        self.assertIn("== result: released", out)

    def test_a_clean_exit_before_the_last_step_is_not_a_release(self):
        out = self.run_snippet("exit 0")
        self.assertIn("== result: not shipped", out)
        self.assertNotIn("released", out)

    def test_a_failure_is_not_a_release(self):
        out = self.run_snippet("exit 3")
        self.assertIn("(exit 3)", out)
        self.assertNotIn("released", out)

    @unittest.skipIf(sys.platform == "win32", "signals are POSIX")
    def test_a_stop_signal_is_not_a_release(self):
        for name, code in (("TERM", 143), ("HUP", 129), ("INT", 130)):
            with self.subTest(name):
                out = self.run_snippet(f"kill -{name} $$; sleep 5")
                self.assertIn(f"(exit {code})", out)
                self.assertNotIn("released", out)


if __name__ == "__main__":
    unittest.main()
