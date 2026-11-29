"""A county's report saved by hand goes into Wisconsin's bundle through the generic intake.

A saved report carries a receipt (where it came from, when, by whom); a scan nothing reads also
carries the signed review of its counts. Nothing is transcribed for a report a reader takes.
"""

import copy
import hashlib
import json
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from test_wi_bundle import BundleTests, results_only

from election_pipeline.county_import import convert_import, import_county, write_template
from election_pipeline.parsers import wi
from election_pipeline.storage import ArchiveStore


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.f = BundleTests("test_a_county_bundle_parses_to_the_old_zips_outputs")
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.root = self.f.dir / "data"
        self.store = ArchiveStore(self.root, self.f.source)
        # The bundle as the collector first makes it: the four polled counties, nothing saved.
        temporary = self.store.temporary_download()
        fetched = self.f.collect(self.f.site(), temporary, imports={})
        self.store.commit_download(temporary, fetched.sha256)
        self.store.write_state({"sha256": fetched.sha256, "url": self.f.source.url})
        self.count = 0

    def original(self, key, name):
        path = self.f.dir / f"saved-{key}-{name}"
        path.write_bytes(self.f.members[name])
        return path

    def document(self, key, path, unit=None, **changes):
        """The completed record for a saved report: the template, filled in as an operator would."""
        self.count += 1
        unit = unit or self.f.units[key]
        written = write_template(
            self.f.source, key, path, self.f.dir / f"template-{key}-{self.count}.json"
        )
        record = json.loads(Path(written["path"]).read_text(encoding="utf-8"))
        record["receipt"].update(
            observed_at="2026-11-20T19:42:23+00:00",
            report_time="2026-11-10T12:06:37-06:00",
            saved_by="Naman",
            how="saved from the county's results page",
        )
        if unit["acquisition"] == "review":
            record["review"] = {
                **json.loads(self.f.members["Iowa.review.json"]),
                "file_sha256": record["review"]["file_sha256"],
            }
        for field, value in changes.items():
            target = record["review"] if field.startswith("review.") else record["receipt"]
            target[field.removeprefix("review.")] = value
        target = self.f.dir / f"record-{key}-{self.count}.json"
        target.write_text(json.dumps(record), encoding="utf-8")
        return target

    def take(self, key, name, **changes):
        path = self.original(key, name)
        return import_county(
            self.f.source,
            self.f.settings,
            self.root,
            key,
            path,
            self.document(key, path, **changes),
        )

    def latest(self):
        return self.store.archive_path(self.store.read_state()["sha256"])

    def test_a_saved_report_and_a_reviewed_scan_join_the_bundle_and_parse_as_the_old_zip_did(self):
        la_crosse = self.take("la_crosse", "La_Crosse.pdf")
        iowa = self.take("iowa", "Iowa.pdf", **{"review.signed_by": "Naman"})
        self.assertEqual((la_crosse["outcome"], iowa["outcome"]), ("manual_imported",) * 2)
        _, manifest, accepted = wi.read_bundle(self.latest(), self.f.source)
        self.assertEqual(len(accepted), 6)
        for key in ("la_crosse", "iowa"):
            record = manifest["counties"][key]
            self.assertEqual((record["status"], record["issue"]), ("stale", "ManualSnapshot"))
            self.assertEqual(record["review"]["receipt"]["saved_by"], "Naman")
        self.assertIsNone(manifest["counties"]["la_crosse"]["url"])
        self.assertNotIn("review", manifest["counties"]["door"])
        new, _ = self.f.parse(self.f.source, self.latest())
        old, _ = self.f.parse(self.f.legacy_source, self.f.legacy_archive())
        self.assertEqual(results_only(new), old)

    def test_a_receipt_must_be_this_counties_this_files_and_say_who_saved_it(self):
        future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        for label, changes in (
            ("another county", {"county": "iowa"}),
            ("another file", {"raw_sha256": "0" * 64}),
            ("another election", {"election_date": "2028-11-07"}),
            ("nobody saved it", {"saved_by": " "}),
            ("no account of how", {"how": ""}),
            ("a plain file address", {"source_url": "ftp://example.org/x.pdf"}),
            ("saved in the future", {"observed_at": future}),
            ("saved before the election", {"observed_at": "2026-10-01T00:00:00+00:00"}),
            ("a report time after saving", {"report_time": "2026-11-21T00:00:00+00:00"}),
            ("an extra field", {"counts": {}}),
        ):
            with self.subTest(label), self.assertRaises(ValueError):
                self.take("la_crosse", "La_Crosse.pdf", **changes)
        # Nothing was taken: the bundle is as it was.
        _, _, accepted = wi.read_bundle(self.latest(), self.f.source)
        self.assertNotIn("la_crosse", accepted)

    def test_a_scan_needs_its_signed_review_for_these_files_and_a_reader_report_takes_none(self):
        for label, changes in (
            ("unsigned", {"review.signed_by": "", "review.reviewed_by": ""}),
            ("for another file", {"review.file_sha256": ["0" * 64]}),
            ("for another county", {"review.county": "Dane"}),
            (
                "counts that do not add up",
                {"review.totals": {"WI-GOV": 1}, "review.schema": "election-review/1"},
            ),
        ):
            with self.subTest(label), self.assertRaises(ValueError):
                self.take("iowa", "Iowa.pdf", **changes)
        # A report a reader takes is read, not transcribed: a review beside it is refused.
        path = self.original("la_crosse", "La_Crosse.pdf")
        record = json.loads(self.document("la_crosse", path).read_text(encoding="utf-8"))
        record["review"] = {"races": {}}
        target = self.f.dir / "with-review.json"
        target.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "has exactly"):
            import_county(self.f.source, self.f.settings, self.root, "la_crosse", path, target)

    def test_a_polled_county_with_accepted_results_is_not_replaced_by_a_saved_file(self):
        with self.assertRaisesRegex(ValueError, "already has accepted results"):
            self.take("door", "Door.pdf", source_url=self.f.units["door"]["url"])

    def test_the_same_report_taken_again_is_confirmed_not_duplicated(self):
        self.take("la_crosse", "La_Crosse.pdf")
        again = self.take("la_crosse", "La_Crosse.pdf", observed_at="2026-11-21T12:00:00+00:00")
        self.assertEqual(again["outcome"], "manual_confirmed", again)
        _, manifest, _ = wi.read_bundle(self.latest(), self.f.source)
        self.assertEqual(manifest["counties"]["la_crosse"]["last_success_at"][:10], "2026-11-21")

    def test_a_report_in_parts_is_saved_with_a_file_for_each_part(self):
        # A synthetic county of two parts: Iowa's scan and another file, with a review for both.
        units = copy.deepcopy(wi.units())
        iowa = next(u for u in units["counties"] if u["key"] == "iowa")
        member = iowa.pop("member")
        iowa["files"] = [
            {"role": "part1", "member": member},
            {"role": "part2", "member": "iowa.part2.pdf"},
        ]
        extra = b"%PDF-1.4 a second part"
        sources = self.f.source
        added = {m["member"] for m in iowa["files"]}
        source = replace(
            sources,
            expected_members=tuple(sorted(set(sources.expected_members) - {member} | added)),
            supplemental_members=tuple(
                sorted(set(sources.supplemental_members) - {member} | added)
            ),
        )
        with patch.object(wi, "units", lambda: units):
            contract = wi.validate_source(source)
            county = next(c for c in contract["counties"] if c["key"] == "iowa")
            parts = {"part1": self.original("iowa", "Iowa.pdf"), "part2": self.f.dir / "part2.pdf"}
            parts["part2"].write_bytes(extra)
            written = write_template(source, "iowa", parts, self.f.dir / "parts-template.json")
            record = json.loads(Path(written["path"]).read_text(encoding="utf-8"))
            self.assertEqual(len(record["review"]["file_sha256"]), 2)
            self.assertEqual(county["files"][1]["role"], "part2")
            # Giving one file for a unit of two, or two for a unit of one, is refused.
            with self.assertRaisesRegex(ValueError, "give a file for each of"):
                write_template(source, "iowa", parts["part1"], self.f.dir / "bad-template.json")
            with self.assertRaisesRegex(ValueError, "unit of one file"):
                write_template(source, "door", parts, self.f.dir / "bad-template-2.json")
            # Taken for real: a bundle of this definition, then the two parts and their review.
            self.f.source = source
            root = self.f.dir / "data-parts"
            store = ArchiveStore(root, source)
            temporary = store.temporary_download()
            fetched = self.f.collect(self.f.site(), temporary, imports={})
            store.commit_download(temporary, fetched.sha256)
            store.write_state({"sha256": fetched.sha256, "url": source.url})
            record["receipt"].update(
                observed_at="2026-11-20T19:42:23+00:00",
                report_time=None,
                saved_by="Naman",
                how="saved from the county's website",
            )
            record["review"] = {
                **json.loads(self.f.members["Iowa.review.json"]),
                "file_sha256": record["review"]["file_sha256"],
            }
            target = self.f.dir / "parts-record.json"
            target.write_text(json.dumps(record), encoding="utf-8")
            result = import_county(source, self.f.settings, root, "iowa", parts, target)
            self.assertEqual(result["outcome"], "manual_imported")
            archive = store.archive_path(store.read_state()["sha256"])
            _, manifest, accepted = wi.read_bundle(archive, source)
            iowa_record = manifest["counties"]["iowa"]
            self.assertEqual(set(iowa_record["files"]), {"part1", "part2"})
            self.assertEqual(accepted["iowa"][3]["part2"], extra)

    def test_the_import_zip_a_state_holds_is_converted_to_a_bundle_without_losing_a_county(self):
        root = self.f.dir / "data-convert"
        store = ArchiveStore(root, self.f.source)
        legacy = self.f.legacy_archive()
        digest = hashlib.sha256(legacy.read_bytes()).hexdigest()
        target = store.archive_path(digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(legacy.read_bytes())
        store.write_state({"sha256": digest, "url": self.f.source.url})
        result = convert_import(self.f.source, self.f.settings, root)
        self.assertEqual((result["outcome"], result["counties"]), ("converted", 6))
        archive = store.archive_path(store.read_state()["sha256"])
        _, manifest, accepted = wi.read_bundle(archive, self.f.source)
        self.assertEqual(len(accepted), 6)
        # Every county is a saved report with its receipt: the polled ones carry their address.
        for key, record in manifest["counties"].items():
            if key in accepted:
                self.assertEqual(record["issue"], "ManualSnapshot")
                self.assertEqual(record["review"]["receipt"]["county"], key)
        self.assertEqual(manifest["counties"]["door"]["url"], self.f.units["door"]["url"])
        self.assertIsNone(manifest["counties"]["la_crosse"]["url"])
        new, _ = self.f.parse(self.f.source, archive)
        old, _ = self.f.parse(self.f.legacy_source, legacy)
        self.assertEqual(results_only(new), old)
        # A bundle is not converted twice, and a source with no import zip cannot be.
        with self.assertRaisesRegex(ValueError, "already holds a county bundle"):
            convert_import(self.f.source, self.f.settings, root)
        with self.assertRaisesRegex(ValueError, "holds no archive"):
            convert_import(self.f.source, self.f.settings, self.f.dir / "nowhere")

    def test_a_zip_imported_before_the_source_had_state_is_named_by_its_hash(self):
        root = self.f.dir / "data-stateless"
        store = ArchiveStore(root, self.f.source)
        legacy = self.f.legacy_archive()
        digest = hashlib.sha256(legacy.read_bytes()).hexdigest()
        target = store.archive_path(digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(legacy.read_bytes())
        with self.assertRaisesRegex(ValueError, "holds no archive"):
            convert_import(self.f.source, self.f.settings, root)
        with self.assertRaisesRegex(ValueError, "holds no archive"):
            convert_import(self.f.source, self.f.settings, root, "0" * 64)
        result = convert_import(self.f.source, self.f.settings, root, digest)
        self.assertEqual((result["outcome"], result["counties"]), ("converted", 6))
        archive = store.archive_path(store.read_state()["sha256"])
        self.assertEqual(len(wi.read_bundle(archive, self.f.source)[2]), 6)


if __name__ == "__main__":
    unittest.main()
