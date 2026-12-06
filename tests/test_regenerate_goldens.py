"""scripts/regenerate_goldens.py keeps the parse goldens and their ledger in step."""

import hashlib
import importlib.util
import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "hi_2026_general"  # a small fixture: 8 rows


def tool():
    spec = importlib.util.spec_from_file_location(
        "regenerate_goldens", ROOT / "scripts/regenerate_goldens.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RegenerateGoldensTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tool = tool()
        # The tool works on copies, so the real records are never touched by a test.
        self.folder = Path(temporary.name)
        for name in (*self.tool.RECORDS.values(), "provenance.json"):
            shutil.copy(ROOT / "tests/fixtures/registry" / name, self.folder / name)
        for target, value in (
            ("FOLDER", self.folder),
            ("LEDGER", self.folder / "provenance.json"),
        ):
            patch = mock.patch.object(self.tool, target, value)
            patch.start()
            self.addCleanup(patch.stop)

    def run_tool(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = self.tool.main(["--source", SOURCE, *args])
        return code, out.getvalue()

    def stale(self):
        """Break the source's entry in the record of today's output."""
        path = self.folder / self.tool.RECORDS["parse_outputs_contest_ids"]
        data = json.loads(path.read_text(encoding="utf-8"))
        name = sorted(data[SOURCE])[0]
        data[SOURCE][name] = "0" * 64
        path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="")
        return name

    def test_the_records_in_the_repository_are_what_the_fixtures_parse_to(self):
        code, out = self.run_tool("--check")
        self.assertEqual((code, out.strip()), (0, "up to date"))

    def test_a_changed_entry_is_reported_then_rewritten_with_its_ledger_entry(self):
        name = self.stale()
        code, out = self.run_tool("--check")
        self.assertEqual(code, 1)
        self.assertIn(f"parse_outputs_contest_ids: {SOURCE}/{name}", out)

        code, out = self.run_tool("--note", "on 2026-12-05 a test broke it")
        self.assertEqual(code, 0)
        self.assertEqual(self.run_tool("--check")[0], 0)

        key = "parse_outputs_contest_ids"
        record = (self.folder / self.tool.RECORDS[key]).read_bytes().replace(b"\r\n", b"\n")
        entry = json.loads((self.folder / "provenance.json").read_text(encoding="utf-8"))[key]
        self.assertEqual(entry["sha256"], hashlib.sha256(record).hexdigest())
        self.assertEqual(entry["bytes"], len(record))
        self.assertTrue(entry["made"].endswith("; on 2026-12-05 a test broke it"))

    def test_only_the_named_source_changes(self):
        name = self.stale()
        path = self.folder / self.tool.RECORDS["parse_outputs_contest_ids"]
        data = json.loads(path.read_text(encoding="utf-8"))
        data["ak_2026_general"]["results.csv"] = "1" * 64
        path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="")
        self.run_tool()
        again = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(again["ak_2026_general"]["results.csv"], "1" * 64)
        self.assertNotEqual(again[SOURCE][name], "0" * 64)

    def test_an_unknown_source_is_refused(self):
        with self.assertRaises(SystemExit):
            self.tool.main(["--source", "xx_2026_general"])


if __name__ == "__main__":
    unittest.main()
