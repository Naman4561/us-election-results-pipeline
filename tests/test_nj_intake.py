"""A county's original saved by hand goes into New Jersey's bundle through the generic intake."""

import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from loading import copies
from test_nj_bundle import BundleTests, results_only

from election_pipeline.county_import import import_county, write_template
from election_pipeline.parsers import nj
from election_pipeline.parsing import parse_source
from election_pipeline.storage import ArchiveStore

HAND_SAVED = ("bergen", "hunterdon", "warren")


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.f = BundleTests("test_a_county_bundle_parses_to_the_old_zips_outputs")
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.root = self.f.dir / "data"
        self.store = ArchiveStore(self.root, self.f.source)
        # The bundle as the collector first makes it: the three hand-saved counties are not in it.
        temporary = self.store.temporary_download()
        fetched = self.f.collect(self.f.site(), temporary, imports={})
        self.store.commit_download(temporary, fetched.sha256)
        self.store.write_state({"sha256": fetched.sha256, "url": self.f.source.url})
        self.units = {u["key"]: u for u in self.f.units}

    def original(self, key):
        path = self.f.dir / f"saved-{key}"
        member = self.units[key].get("member")
        path.write_bytes(
            self.f.members[member] if member else b"a Clarity county has no single file"
        )
        return path

    def receipt(self, key, path, **changes):
        self.count = getattr(self, "count", 0) + 1
        document = write_template(
            self.f.source, key, path, self.f.dir / f"template-{key}-{self.count}.json"
        )
        template = json.loads(Path(document["path"]).read_text(encoding="utf-8"))
        template.update(
            observed_at="2026-11-20T12:00:00+00:00",
            saved_by="Naman",
            how="saved in a browser from the county's results page",
        )
        template.update(changes)
        target = self.f.dir / f"receipt-{key}-{self.count}.json"
        target.write_text(json.dumps(template), encoding="utf-8")
        return target

    def take(self, key, **changes):
        path = self.original(key)
        return import_county(
            self.f.source, self.f.settings, self.root, key, path, self.receipt(key, path, **changes)
        )

    def latest(self):
        return self.store.archive_path(self.store.read_state()["sha256"])

    def test_the_saved_originals_complete_the_bundle_and_it_parses_to_the_old_zips_outputs(self):
        with self.assertRaisesRegex(ValueError, "No accepted results for"):
            self.f.parse(self.f.source, self.latest())
        for key in HAND_SAVED:
            result = self.take(key)
            self.assertEqual(result["outcome"], "manual_imported", result)
        _, manifest, accepted = nj.read_bundle(self.latest(), self.f.source)
        self.assertEqual(len(accepted), 21)
        for key in HAND_SAVED:
            record = manifest["counties"][key]
            self.assertEqual((record["status"], record["issue"]), ("stale", "ManualSnapshot"))
            self.assertIsNone(record["url"])
            self.assertEqual(record["review"]["saved_by"], "Naman")
        new, _ = self.f.parse(self.f.source, self.latest())
        old, _ = self.f.parse(self.f.legacy_source, self.f.legacy_archive())
        self.assertEqual(results_only(new), old)

    def test_a_receipt_must_be_this_counties_this_files_and_say_who_saved_it(self):
        future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        for label, changes in (
            ("another county", {"county": "warren"}),
            ("another file", {"raw_sha256": "0" * 64}),
            ("another election", {"election_date": "2028-11-07"}),
            ("nobody saved it", {"saved_by": " "}),
            ("no account of how", {"how": ""}),
            ("a plain-http address", {"source_url": "http://example.org/bergen.pdf"}),
            ("saved in the future", {"observed_at": future}),
            ("saved before the election", {"observed_at": "2026-10-01T00:00:00+00:00"}),
            ("an extra field", {"counts": {}}),
        ):
            with self.subTest(label), self.assertRaises(ValueError):
                self.take("bergen", **changes)
        # Nothing was taken: the bundle is as it was.
        with self.assertRaisesRegex(ValueError, "No accepted results for"):
            self.f.parse(self.f.source, self.latest())

    def test_only_a_unit_of_one_file_whose_feed_has_no_results_can_be_saved_by_hand(self):
        with self.assertRaisesRegex(ValueError, "only a unit of one file"):
            self.take("atlantic")
        # Camden's feed has accepted results: a saved file does not replace them.
        with self.assertRaisesRegex(ValueError, "already has accepted results"):
            self.take("camden")

    def test_the_same_original_taken_again_is_confirmed_not_duplicated(self):
        self.take("bergen")
        again = self.take("bergen", observed_at="2026-11-21T12:00:00+00:00")
        self.assertEqual(again["outcome"], "manual_confirmed", again)
        _, manifest, _ = nj.read_bundle(self.latest(), self.f.source)
        self.assertEqual(manifest["counties"]["bergen"]["last_success_at"][:10], "2026-11-21")

    def test_the_bundles_unit_status_loads_as_one_row_per_county(self):
        for key in HAND_SAVED:
            self.take(key)
        report = parse_source(
            self.f.source,
            self.f.settings,
            self.root,
            sha256=self.store.read_state()["sha256"],
        )
        self.assertEqual(report["outcome"], "parsed", report)
        self.assertEqual(report["county_feed_rows"], 21)
        loaded = copies(self.f.source, self.f.settings, self.store, report["output_dir"], 99)
        rows = loaded[("landing", "unit_status")]
        self.assertEqual(len(rows), 21)
        # (release, source_line, state, county, county_fips, collection_status, ...)
        self.assertEqual({row[2] for row in rows}, {"NJ"})
        self.assertEqual({row[4] for row in rows if row[3] == "Atlantic"}, {"34001"})
        by_status = {}
        for row in rows:
            by_status[row[5]] = by_status.get(row[5], 0) + 1
        self.assertEqual(by_status, {"current": 18, "stale": 3})
        # The old import zip of the same source has no such file and no such plan.
        self.assertNotIn(("landing", "unit_status"), copies_for_old(self))


def copies_for_old(case):
    from election_pipeline import database

    return {
        relation
        for _, relation, _, _ in database.load_plan(case.f.legacy_source, {"output_rows": 1})
    }


if __name__ == "__main__":
    unittest.main()
