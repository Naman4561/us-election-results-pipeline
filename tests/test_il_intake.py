"""Illinois's import zip becomes the county bundle's first version, and a failed poll keeps it."""

import hashlib
import unittest

import test_il_county_bundle as bundle
from test_il_county_bundle import CLARITY

from election_pipeline import county_bundle
from election_pipeline.county_import import convert_import
from election_pipeline.parsers import il
from election_pipeline.storage import ArchiveStore


class ConvertTests(unittest.TestCase):
    def setUp(self):
        self.f = bundle.BundleTests("test_a_county_bundle_parses_to_the_old_zips_outputs")
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.root = self.f.dir / "data"
        self.store = ArchiveStore(self.root, self.f.source)
        self.legacy = self.f.legacy_archive()
        digest = hashlib.sha256(self.legacy.read_bytes()).hexdigest()
        target = self.store.archive_path(digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.legacy.read_bytes())
        self.store.write_state({"sha256": digest, "url": self.f.source.url})

    def converted(self):
        result = convert_import(self.f.source, self.f.settings, self.root)
        self.assertEqual((result["outcome"], result["counties"]), ("converted", 6))
        return self.store.archive_path(self.store.read_state()["sha256"])

    def test_the_import_zip_a_state_holds_is_converted_to_a_bundle_without_losing_an_authority(
        self,
    ):
        archive = self.converted()
        _, manifest, accepted = il.read_bundle(archive, self.f.source)
        self.assertEqual(sorted(accepted), sorted(CLARITY))
        # Each authority is a saved report with its receipt, carrying its site's own address.
        for key in CLARITY:
            record = manifest["counties"][key]
            self.assertEqual((record["status"], record["issue"]), ("stale", "ManualSnapshot"))
            self.assertEqual(record["review"]["receipt"]["county"], key)
            pointer = next(f for f in self.f.units[key]["files"] if f.get("pointer"))
            self.assertTrue(
                record["files"]["settings"]["url"].startswith(pointer["url"].rsplit("/", 1)[0])
            )
        # The pointer was not kept in the zip: it is made from the version the addresses name.
        self.assertEqual(accepted["lake"][3]["pointer"], b"387162")
        new, _ = self.f.parse(self.f.source, archive)
        old, _ = self.f.parse(self.f.legacy_source, self.legacy)
        self.assertEqual(bundle.results_only(new), old)
        # A bundle is not converted twice, and a source with no import zip cannot be.
        with self.assertRaisesRegex(ValueError, "already holds a county bundle"):
            convert_import(self.f.source, self.f.settings, self.root)
        with self.assertRaisesRegex(ValueError, "holds no archive"):
            convert_import(self.f.source, self.f.settings, self.f.dir / "nowhere")

    def test_a_poll_replaces_the_snapshot_and_a_failed_poll_keeps_it(self):
        first = self.converted()
        # The sites answer: the next collection replaces every polled snapshot with a current one
        # (Winnebago's canvass is then read once).
        second = self.f.dir / "second.zip"
        self.f.collect(self.f.site(), second, previous=first, imports={})
        _, manifest, accepted = il.read_bundle(second, self.f.source)
        self.assertEqual(len(accepted), 7)  # the six, and Chicago
        self.assertEqual(manifest["counties"]["lake"]["status"], "current")
        self.assertNotIn("review", manifest["counties"]["lake"])
        self.assertEqual(manifest["counties"]["winnebago"]["issue"], county_bundle.POLLED_ONCE)
        # The sites are down: the converted snapshots stay, labelled as saved reports.
        down = self.f.site()
        for url in list(down.pages):
            if url.startswith("https://results.enr.clarityelections.com"):
                down.pages[url] = 503
        third = self.f.dir / "third.zip"
        self.f.collect(down, third, previous=first, imports={})
        _, kept, accepted = il.read_bundle(third, self.f.source)
        for key in CLARITY:
            self.assertEqual(kept["counties"][key]["issue"], "ManualSnapshot")
            self.assertIn("poll_issue", kept["counties"][key])
        for key in CLARITY:
            for part in self.f.manifest[self.f.units[key]["name"]]["files"]:
                self.assertEqual(accepted[key][3][part["role"]], self.f.members[part["file"]])


if __name__ == "__main__":
    unittest.main()
