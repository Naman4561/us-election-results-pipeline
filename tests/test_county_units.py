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
from election_pipeline.collect import FetchFailure, FetchResponse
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
CLARITY = "https://results.enr.clarityelections.com/XX/Three/100/"
VERSIONED = {
    "key": "THREE",
    "format": "clarity",
    "files": [
        {
            "role": "pointer",
            "member": "three.version",
            "url": CLARITY + "current_ver.txt",
            "pointer": True,
        },
        {"role": "settings", "member": "three.settings", "path": "json/en/electionsettings.json"},
        {"role": "summary", "member": "three.summary", "path": "json/en/summary.json"},
    ],
}
VERSIONED_MEMBERS = ["three.version", "three.settings", "three.summary"]


class Parser:
    """The state's side of the collector's interface."""

    def __init__(self, counties=(ONE, TWO)):
        self.counties = list(counties)

    POLICY_SHA256 = "a" * 64
    OPTIONS = set()
    COUNTY_CERTIFIED = "CertifiedRecap"
    CERTIFIED_BYTES = 1_000_000
    FINAL_ISSUES = set()
    stamp = staticmethod(county_bundle.stamp)

    def validate_source(self, source):
        return {"counties": self.counties, "compatible_policy_sha256": []}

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
        self.pages = {
            k if k.startswith("http") else f"https://example.org/{k}": v for k, v in pages.items()
        }
        self.asked = []

    def fetch(self, source, settings, path, conditions, url=None):
        self.asked.append(url)
        body = self.pages[url]
        if isinstance(body, int):
            return FetchResponse(body, {}, url, 0, "", ())
        if len(body) > settings.max_download_bytes:
            raise FetchFailure("The file is larger than its size limit", retryable=False)
        path.write_bytes(body)
        import hashlib

        return FetchResponse(
            200, {"etag": f"e-{len(body)}"}, url, len(body), hashlib.sha256(body).hexdigest(), ()
        )


def collect(site, destination, previous=None, store=None, parser=None, source=None):
    parser = parser or Parser()
    source = source or SOURCE
    with (
        patch.object(county_files, "state_adapter", lambda state: SimpleNamespace(parser=parser)),
        patch.object(county_files, "fetch_file", site.fetch),
    ):
        county_files.fetch_bundle(
            source, CollectorSettings(), destination, previous=previous, store=store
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

    def read(self, path, parser=None, source=None):
        return (parser or Parser()).read_bundle(path, source or SOURCE)

    def versioned(self, **pages):
        """The synthetic state with a third unit, whose files live under a pointed-to version."""
        parser = Parser((ONE, TWO, VERSIONED))
        source = SimpleNamespace(
            **{**vars(SOURCE), "expected_members": ["status.json", *MEMBERS, *VERSIONED_MEMBERS]}
        )
        base = {
            "one": b"ONE v1",
            "two/settings": b"SET v1",
            "two/summary": b"SUM v1",
            CLARITY + "current_ver.txt": b"7",
            CLARITY + "7/json/en/electionsettings.json": b"CSET 7",
            CLARITY + "7/json/en/summary.json": b"CSUM 7",
        }
        return parser, source, Site(**{**base, **pages})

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

    def test_a_versioned_unit_fetches_every_file_from_the_version_its_pointer_names(self):
        parser, source, site = self.versioned()
        first = self.dir / "first.zip"
        collect(site, first, parser=parser, source=source)
        _, record, accepted = self.read(first, parser, source)
        unit = record["counties"]["THREE"]
        self.assertEqual(unit["status"], "current")
        self.assertEqual(unit["files"]["summary"]["url"], CLARITY + "7/json/en/summary.json")
        self.assertEqual(unit["files"]["pointer"]["url"], CLARITY + "current_ver.txt")
        self.assertEqual(
            accepted["THREE"][3],
            {"pointer": b"7", "settings": b"CSET 7", "summary": b"CSUM 7"},
        )
        # The pointer is read before the files that depend on it.
        asked = [u for u in site.asked if u.startswith(CLARITY)]
        self.assertEqual(asked[0], CLARITY + "current_ver.txt")

    def test_a_new_version_moves_the_whole_unit_and_a_bad_pointer_keeps_the_old_one(self):
        parser, source, site = self.versioned()
        first, second, third = (self.dir / f"{n}.zip" for n in ("first", "second", "third"))
        collect(site, first, parser=parser, source=source)
        site.pages[CLARITY + "current_ver.txt"] = b"8"
        site.pages[CLARITY + "8/json/en/electionsettings.json"] = b"CSET 8"
        site.pages[CLARITY + "8/json/en/summary.json"] = b"CSUM 8"
        collect(site, second, previous=first, parser=parser, source=source)
        _, record, accepted = self.read(second, parser, source)
        self.assertEqual(record["counties"]["THREE"]["status"], "current")
        self.assertEqual(accepted["THREE"][3]["summary"], b"CSUM 8")
        self.assertEqual(
            record["counties"]["THREE"]["files"]["settings"]["url"],
            CLARITY + "8/json/en/electionsettings.json",
        )
        # A pointer that is not a version number is refused, and the unit keeps version 8.
        site.pages[CLARITY + "current_ver.txt"] = b"latest"
        collect(site, third, previous=second, parser=parser, source=source)
        _, record, accepted = self.read(third, parser, source)
        self.assertEqual(record["counties"]["THREE"]["status"], "stale")
        self.assertIn("version", record["counties"]["THREE"]["issue"])
        self.assertEqual(accepted["THREE"][3]["summary"], b"CSUM 8")

    def test_a_versioned_units_recorded_addresses_must_be_under_its_pointer(self):
        parser, source, site = self.versioned()
        first = self.dir / "first.zip"
        collect(site, first, parser=parser, source=source)
        changed = self.dir / "changed.zip"
        with zipfile.ZipFile(first) as old, zipfile.ZipFile(changed, "w") as new:
            members = {n: old.read(n) for n in old.namelist()}
            document = json.loads(members["status.json"])
            files = document["counties"]["THREE"]["files"]
            files["summary"]["url"] = "https://elsewhere.example/7/json/en/summary.json"
            members["status.json"] = json.dumps(document).encode()
            for name, body in members.items():
                new.writestr(name, body)
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            self.read(changed, parser, source)

    def test_a_unit_may_carry_its_own_size_limit(self):
        big = b"x" * 9_000_000
        pages = {"one": big, "two/settings": b"SET", "two/summary": b"SUM"}
        # Over the default limit of 8 MB: the unit of one file is not collected.
        first = self.dir / "first.zip"
        collect(Site(**pages), first)
        _, record, _ = self.read(first)
        self.assertEqual(record["counties"]["ONE"]["status"], "unavailable")
        self.assertIn("size limit", record["counties"]["ONE"]["issue"])

        # With a limit of its own it is accepted, and read back under that limit.
        class Roomy(Parser):
            CERTIFIED_BYTES = 30_000_000  # the bundle's member limit

        parser = Roomy(({**ONE, "max_bytes": 20_000_000}, TWO))
        second = self.dir / "second.zip"
        collect(Site(**pages), second, parser=parser)
        _, record, accepted = self.read(second, parser)
        self.assertEqual(record["counties"]["ONE"]["status"], "current")
        self.assertEqual(len(accepted["ONE"][3]), 9_000_000)

    def test_a_unit_read_once_is_kept_and_never_fetched_again(self):
        once = {**ONE, "poll": "once"}
        parser = Parser((once, TWO))
        pages = {"one": b"ONE", "two/settings": b"SET", "two/summary": b"SUM"}
        first = self.dir / "first.zip"
        collect(Site(**pages), first, parser=parser)
        _, record, accepted = self.read(first, parser)
        # Accepted, and marked final: stale by status, like a certified recap, and said why.
        self.assertEqual(
            (record["counties"]["ONE"]["status"], record["counties"]["ONE"]["issue"]),
            ("stale", county_bundle.POLLED_ONCE),
        )
        self.assertEqual(record["counties"]["TWO"]["status"], "current")
        self.assertIn("ONE", accepted)
        # The next cycle fetches the other unit only, and keeps the unit's report unchanged.
        later = Site(**{**pages, "one": b"CHANGED"})
        second = self.dir / "second.zip"
        collect(later, second, previous=first, parser=parser)
        self.assertNotIn("https://example.org/one", later.asked)
        _, again, accepted = self.read(second, parser)
        self.assertEqual(again["counties"]["ONE"], record["counties"]["ONE"])
        self.assertEqual(accepted["ONE"][3], b"ONE")

    def test_a_unit_read_once_that_fails_is_tried_again(self):
        once = {**ONE, "poll": "once"}
        parser = Parser((once, TWO))
        site = Site(**{"one": b"bad", "two/settings": b"SET", "two/summary": b"SUM"})
        first = self.dir / "first.zip"
        collect(site, first, parser=parser)
        _, record, _ = self.read(first, parser)
        self.assertEqual(record["counties"]["ONE"]["status"], "unavailable")
        better = Site(**{"one": b"ONE", "two/settings": b"SET", "two/summary": b"SUM"})
        second = self.dir / "second.zip"
        collect(better, second, previous=first, parser=parser)
        self.assertIn("https://example.org/one", better.asked)
        _, record, _ = self.read(second, parser)
        self.assertEqual(record["counties"]["ONE"]["issue"], county_bundle.POLLED_ONCE)


if __name__ == "__main__":
    unittest.main()
