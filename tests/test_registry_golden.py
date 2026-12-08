"""scripts/regenerate_registry_golden.py keeps the golden registry and its ledger in step."""

import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def tool():
    spec = importlib.util.spec_from_file_location(
        "regenerate_registry_golden", ROOT / "scripts/regenerate_registry_golden.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RegistryGoldenTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tool = tool()
        # The tool works on copies, so the real record is never touched by a test.
        folder = Path(temporary.name)
        self.golden = folder / "registry_2026.json"
        self.ledger = folder / "provenance.json"
        shutil.copyfile(self.tool.GOLDEN, self.golden)
        shutil.copyfile(self.tool.LEDGER, self.ledger)
        self.real = (self.tool.GOLDEN, self.tool.LEDGER)
        self.tool.GOLDEN, self.tool.LEDGER = self.golden, self.ledger

    def test_the_committed_record_and_ledger_are_what_the_definition_describes(self):
        self.tool.GOLDEN, self.tool.LEDGER = self.real
        self.assertEqual(self.tool.stale(), [], f"run: {self.tool.COMMAND}")

    def test_a_changed_definition_is_found_and_accepted_in_one_step(self):
        record = json.loads(self.golden.read_text(encoding="utf-8"))
        record["acquisition"]["az_2026_general"]["mode"] = "manual"
        self.golden.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
        before = self.ledger.read_text(encoding="utf-8")
        self.assertEqual(len(self.tool.stale()), 2)
        changes = self.tool.regenerate(note="on 2026-12-03 a test changed Arizona")
        self.assertEqual(changes, [("acquisition/az_2026_general/mode", "manual", "http")])
        self.assertEqual(self.tool.stale(), [])
        # Only the record's own entry and the history note change: a nested entry (the parse
        # outputs' hash) is not the record's, and a second run adds nothing.
        after = self.ledger.read_text(encoding="utf-8")
        nested = json.loads(before)["parse_outputs"]
        self.assertEqual(json.loads(after)["parse_outputs"], nested)
        self.assertEqual(after.count("a test changed Arizona"), 1)
        self.assertEqual(self.tool.regenerate(note="on 2026-12-03 a test changed Arizona"), [])
        self.assertEqual(self.ledger.read_text(encoding="utf-8"), after)

    def test_a_windows_checkout_keeps_its_line_endings(self):
        # Make each file CRLF whatever it is now: on a Windows runner the checkout already is, and
        # turning its "\r\n" into "\r\r\n" would test a file no checkout writes.
        for path in (self.golden, self.ledger):
            path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        self.assertEqual(self.tool.stale(), [])
        self.tool.regenerate()
        for path in (self.golden, self.ledger):
            raw = path.read_bytes()
            self.assertIn(b"\r\n", raw)
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        self.assertEqual(self.tool.stale(), [])


if __name__ == "__main__":
    unittest.main()
