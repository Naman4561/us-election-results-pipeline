"""A county unit of several files is collected, kept and read together (step 4.2).

A synthetic state: one unit of one file and one of two (a "settings" and a "summary", as a
Clarity site is). Nothing here is Mississippi's, which has only units of one file.
"""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from election_pipeline import county_bundle
from election_pipeline.collect import FetchResponse
from election_pipeline.collectors import county_files
from election_pipeline.settings import CollectorSettings
from election_pipeline.storage import ArchiveStore

ONE = {"key": "ONE", "member": "one.txt", "url": "https://example.org/one", "format": "text"}
TWO = {
    "key": "TWO",
    "format": "pair",
    "files": [
        {"role": "settings", "member": "two.settings", "url": "https://example.org/two/settings"},
        {"role": "summary", "member": "two.summary", "url": "https://example.org/two/summary"},
    ],
}
MEMBERS = ["one.txt", "two.settings", "two.summary"]


class Parser:
    """The state's side of the collector's interface."""

    POLICY_SHA256 = "a" * 64
    OPTIONS = set()
    COUNTY_CERTIFIED = "CertifiedRecap"
    CERTIFIED_BYTES = 1_000_000
    FINAL_ISSUES = set()
    stamp = staticmethod(county_bundle.stamp)

    def validate_source(self, source):
        return {"counties": [ONE, TWO], "compatible_policy_sha256": []}

    def read_county(self, raw, county, contract=None):
        parts = raw.values() if isinstance(raw, dict) else [raw]
        if any(b"bad" in part for part in parts):
            raise ValueError("The county's report is not acceptable")
        return {"report_generated_at": None, "bytes": sum(len(p) for p in parts)}

    def read_snapshot(self, raw, county, contract, record):
        return self.read_county(raw, county, contract)

    def previous_counties(self, path, source):
        return county_bundle.previous_counties(self, path, source)

    def read_bundle(self, path, source):
        return county_bundle.read_bundle(self, path, source)


SOURCE = SimpleNamespace(
    state="XX",
    election_date="2026-11-03",
    source_id="xx_2026_general",
    primary_filename="status.json",
    url="https://example.org/",
    expected_members=["status.json", *MEMBERS],
    effective_settings=lambda settings: settings,
)


class Site:
    """What each URL serves, and what it has been asked for."""

    def __init__(self, **pages):
        self.pages = {f"https://example.org/{k}": v for k, v in pages.items()}
        self.asked = []

    def fetch(self, source, settings, path, conditions, url=None):
        self.asked.append(url)
        body = self.pages[url]
        if isinstance(body, int):
            return FetchResponse(body, {}, url, 0, "", ())
        path.write_bytes(body)
        import hashlib

        return FetchResponse(
            200, {"etag": f"e-{len(body)}"}, url, len(body), hashlib.sha256(body).hexdigest(), ()
        )


def collect(site, destination, previous=None, store=None):
    parser = Parser()
    with (
        patch.object(county_files, "state_adapter", lambda state: SimpleNamespace(parser=parser)),
        patch.object(county_files, "fetch_file", site.fetch),
    ):
        county_files.fetch_bundle(
            SOURCE, CollectorSettings(), destination, previous=previous, store=store
        )
    return parser


def manifest(path):
    with zipfile.ZipFile(path) as archive:
        return json.loads(archive.read("status.json"))


class UnitTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.site = Site(one=b"ONE v1", **{"two/settings": b"SET v1", "two/summary": b"SUM v1"})

    def read(self, path, parser=None):
        return (parser or Parser()).read_bundle(path, SOURCE)

    def test_every_file_of_a_unit_is_fetched_kept_and_read_together(self):
        first = self.dir / "first.zip"
        parser = collect(self.site, first)
        contract, record, accepted = self.read(first, parser)
        self.assertEqual(sorted(accepted), ["ONE", "TWO"])
        self.assertEqual(accepted["ONE"][3], b"ONE v1")
        self.assertEqual(accepted["TWO"][3], {"settings": b"SET v1", "summary": b"SUM v1"})
        self.assertEqual(accepted["TWO"][2]["bytes"], 12)
        unit = record["counties"]["TWO"]
        self.assertEqual(unit["status"], "current")
        self.assertEqual(set(unit["files"]), {"settings", "summary"})
        self.assertEqual(
            unit["raw_sha256"],
            county_bundle.unit_sha256({r: f["raw_sha256"] for r, f in unit["files"].items()}),
        )
        # A unit of one file keeps its record as before: no files entry.
        self.assertNotIn("files", record["counties"]["ONE"])

    def test_a_unit_whose_files_are_not_accepted_together_keeps_its_last_files_whole(self):
        first, second = self.dir / "first.zip", self.dir / "second.zip"
        parser = collect(self.site, first)
        # The summary changes to something the reader refuses; the settings change fine.
        self.site.pages["https://example.org/two/settings"] = b"SET v2"
        self.site.pages["https://example.org/two/summary"] = b"bad SUM v2"
        self.site.pages["https://example.org/one"] = b"ONE v2"
        collect(self.site, second, previous=first)
        _, record, accepted = self.read(second, parser)
        # The unit of one file moved on; the pair kept both of its old files, never a mixture.
        self.assertEqual(accepted["ONE"][3], b"ONE v2")
        self.assertEqual(accepted["TWO"][3], {"settings": b"SET v1", "summary": b"SUM v1"})
        unit = record["counties"]["TWO"]
        self.assertEqual(unit["status"], "stale")
        self.assertIn("not acceptable", unit["issue"])
        self.assertEqual(
            unit["last_success_at"], manifest(first)["counties"]["TWO"]["last_success_at"]
        )

    def test_a_file_that_cannot_be_fetched_makes_the_unit_stale_or_unavailable(self):
        first, second = self.dir / "first.zip", self.dir / "second.zip"
        parser = collect(self.site, first)
        self.site.pages["https://example.org/two/summary"] = 503
        collect(self.site, second, previous=first)
        _, record, accepted = self.read(second, parser)
        self.assertEqual(record["counties"]["TWO"]["status"], "stale")
        self.assertIn("HTTP 503", record["counties"]["TWO"]["issue"])
        self.assertEqual(accepted["TWO"][3]["summary"], b"SUM v1")
        # With nothing accepted before, the unit is unavailable and has no files.
        fresh = Site(one=b"ONE v1", **{"two/settings": 404, "two/summary": b"SUM v1"})
        third = self.dir / "third.zip"
        collect(fresh, third)
        _, record, accepted = self.read(third)
        self.assertEqual(record["counties"]["TWO"]["status"], "unavailable")
        self.assertEqual(sorted(accepted), ["ONE"])

    def test_a_changed_member_or_a_mismatched_file_list_is_refused(self):
        first = self.dir / "first.zip"
        collect(self.site, first)

        def rewrite(change):
            path = self.dir / "changed.zip"
            with zipfile.ZipFile(first) as source, zipfile.ZipFile(path, "w") as target:
                members = {n: source.read(n) for n in source.namelist()}
                change(members)
                for name, body in members.items():
                    target.writestr(name, body)
            return path

        with self.assertRaisesRegex(ValueError, "fingerprint mismatch"):
            self.read(rewrite(lambda m: m.update({"two.summary": b"SUM tampered"})))

        def drop_a_role(members):
            document = json.loads(members["status.json"])
            del document["counties"]["TWO"]["files"]["summary"]
            members["status.json"] = json.dumps(document).encode()

        with self.assertRaisesRegex(ValueError, "identity mismatch|differ from its contract"):
            self.read(rewrite(drop_a_role))

    def test_files_kept_beside_the_archive_are_read_back_by_their_own_hashes(self):
        store = ArchiveStore(
            self.dir,
            SimpleNamespace(
                state="XX",
                source_id=SOURCE.source_id,
                dataset="election_results",
                election_date="2026-11-03",
                url=SOURCE.url,
            ),
        )
        path = store.raw_dir / "bundle.zip"
        path.parent.mkdir(parents=True, exist_ok=True)
        parser = collect(self.site, path, store=store)
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(archive.read("two.summary"), b"")
            self.assertEqual(json.loads(archive.read("status.json"))["version"], 3)
        _, _, accepted = self.read(path, parser)
        self.assertEqual(accepted["TWO"][3]["summary"], b"SUM v1")


if __name__ == "__main__":
    unittest.main()
