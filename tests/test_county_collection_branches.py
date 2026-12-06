"""What a county-bundle collection records when something goes wrong (step 4.2's failure paths).

``test_county_units`` shows the collection working; this pins what it keeps and says when a
county's file is refused, does not change, cannot be fetched in time, or a unit cannot be
read: the same synthetic state, one county of one file and one unit of two.
"""

import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_county_units import ONE, SOURCE, TWO, Parser, Site, collect, manifest

from election_pipeline import county_bundle
from election_pipeline.collect import FetchFailure, FetchResponse
from election_pipeline.collectors import county_files
from election_pipeline.settings import CollectorSettings

OK = {"key": "OK", "member": "ok.txt", "url": "https://example.org/ok", "format": "text"}
EARLY, LATE, FUTURE = (
    "2026-11-05T11:00:00+00:00",
    "2026-11-05T12:00:00+00:00",
    "2099-01-01T00:00:00+00:00",
)


class Dated(Parser):
    """A reader that takes a file's report time from the text after its "@"."""

    def read_county(self, raw, county, contract=None):
        parsed = super().read_county(raw, county, contract)
        parts = raw.values() if isinstance(raw, dict) else [raw]
        text = b" ".join(parts).decode()
        parsed["report_generated_at"] = text.split("@")[1].split()[0] if "@" in text else None
        return parsed


class Answers(Site):
    """A site that can answer 304, serve a body whose hash is wrong, and says what it was sent."""

    def __init__(self, *, not_modified=(), wrong_hash=(), validators=None, **pages):
        super().__init__(**pages)
        self.not_modified = {self.address(u) for u in not_modified}
        self.wrong_hash = {self.address(u) for u in wrong_hash}
        self.validators = validators or {}
        self.sent = {}

    @staticmethod
    def address(name):
        return name if name.startswith("http") else f"https://example.org/{name}"

    def fetch(self, source, settings, path, conditions, url=None, **posted):
        self.asked.append(url)
        self.sent[url] = dict(conditions)
        body = self.pages[url]
        if isinstance(body, int):
            return FetchResponse(body, {}, url, 0, "", ())
        if url in self.not_modified:
            return FetchResponse(304, {}, url, 0, "", ())
        path.write_bytes(body)
        sha = "0" * 64 if url in self.wrong_hash else hashlib.sha256(body).hexdigest()
        headers = self.validators.get(url, {"etag": f"e-{len(body)}"})
        return FetchResponse(200, dict(headers), url, len(body), sha, ())


def pages(**extra):
    return {
        "one": b"ONE v1",
        "two/settings": b"SET v1",
        "two/summary": b"SUM v1",
        "ok": b"OK v1",
        **extra,
    }


class BranchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.parser = Parser((ONE, TWO, OK))

    def counties(self, site, name="first", previous=None, parser=None):
        path = self.dir / f"{name}.zip"
        collect(site, path, previous=previous, parser=parser or self.parser)
        return manifest(path)["counties"], path

    def test_a_previous_bundle_that_cannot_be_read_is_collected_over_as_if_there_were_none(self):
        broken = self.dir / "broken.zip"
        broken.write_bytes(b"not a zip")
        records, _ = self.counties(Answers(**pages()), previous=broken)
        self.assertEqual(
            {k: r["status"] for k, r in records.items()},
            dict(ONE="current", TWO="current", OK="current"),
        )

    def test_a_state_with_no_county_feeds_is_refused(self):
        silent = {"key": "S", "member": "s.txt", "format": "text"}
        with self.assertRaisesRegex(FetchFailure, "No county feeds configured") as raised:
            collect(Answers(), self.dir / "none.zip", parser=Parser((silent,)))
        self.assertFalse(raised.exception.retryable)

    def test_a_cycle_out_of_time_defers_every_county_and_keeps_its_place_in_line(self):
        records, first = self.counties(Answers(**pages()))
        ticks = iter([0, *([10**6] * 100)])
        with patch.object(county_files.time, "monotonic", lambda: next(ticks)):
            late, _ = self.counties(Answers(**pages()), "second", previous=first)
        for key in ("ONE", "TWO", "OK"):
            self.assertEqual(late[key]["status"], "stale", key)
            self.assertTrue(late[key]["issue"].startswith("CollectionDeferred:"), key)
            # The county that waited is first next time: its priority is its last attempt.
            self.assertEqual(late[key]["retry_priority_at"], records[key]["last_attempt_at"], key)
            self.assertEqual(late[key]["last_success_at"], records[key]["last_success_at"], key)

    def test_a_file_that_has_not_changed_is_kept_and_asked_for_with_its_validators(self):
        validators = {
            "https://example.org/one": {"last-modified": "Mon, 01 Jan 2026 00:00:00 GMT"},
            "https://example.org/ok": {"etag": "ok-1"},
            "https://example.org/two/settings": {"etag": "set-1"},
            "https://example.org/two/summary": {"last-modified": "Tue, 02 Jan 2026 00:00:00 GMT"},
        }
        site = Answers(validators=validators, **pages())
        first, path = self.counties(site)
        again = Answers(
            not_modified=["one", "ok", "two/settings", "two/summary"],
            validators=validators,
            **pages(),
        )
        records, second = self.counties(again, "second", previous=path)
        self.assertEqual(
            again.sent["https://example.org/one"],
            {"If-Modified-Since": "Mon, 01 Jan 2026 00:00:00 GMT"},
        )
        self.assertEqual(again.sent["https://example.org/ok"], {"If-None-Match": "ok-1"})
        self.assertEqual(again.sent["https://example.org/two/settings"], {"If-None-Match": "set-1"})
        for key in ("ONE", "TWO", "OK"):
            self.assertEqual(records[key]["status"], "current", key)
            self.assertEqual(records[key]["raw_sha256"], first[key]["raw_sha256"], key)
        # A file that answered 304 keeps the validators it was sent; the single files too.
        self.assertEqual(records["OK"]["headers"], {"etag": "ok-1"})
        self.assertEqual(
            records["ONE"]["headers"], {"last-modified": "Mon, 01 Jan 2026 00:00:00 GMT"}
        )
        self.assertEqual(records["TWO"]["files"]["settings"]["headers"], {"etag": "set-1"})
        self.assertEqual(
            again.sent["https://example.org/two/summary"],
            {"If-Modified-Since": "Tue, 02 Jan 2026 00:00:00 GMT"},
        )
        with zipfile.ZipFile(second) as archive:
            self.assertEqual(archive.read("ok.txt"), b"OK v1")

    def test_a_304_with_nothing_cached_to_answer_it_is_refused(self):
        site = Answers(not_modified=["one", "two/settings"], **pages())
        records, _ = self.counties(site)
        message = "County returned 304 without a validated conditional cache"
        self.assertEqual((records["ONE"]["status"], records["TWO"]["status"]), ("unavailable",) * 2)
        self.assertEqual(records["ONE"]["issue"], "ValueError: " + message)
        self.assertEqual(records["TWO"]["issue"], "ValueError: " + message)
        self.assertEqual(records["OK"]["status"], "current")

    def test_a_download_whose_hash_is_not_its_bytes_is_refused_and_quarantined_not_kept(self):
        site = Answers(wrong_hash=["one", "two/summary"], **pages())
        records, path = self.counties(site)
        for key in ("ONE", "TWO"):
            self.assertEqual(records[key]["status"], "unavailable", key)
            self.assertEqual(
                records[key]["issue"], "ValueError: County download fingerprint mismatch"
            )
        self.assertEqual(records["ONE"]["raw_sha256"], None)
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(archive.read("one.txt"), b"")

    def test_a_report_older_than_the_last_accepted_is_refused_and_the_last_one_kept(self):
        parser = Dated((ONE, TWO, OK))
        later = {"one": f"ONE @{LATE}".encode(), "two/settings": f"SET @{LATE}".encode()}
        _, first = self.counties(Answers(**pages(**later)), parser=parser)
        earlier = {"one": f"ONE @{EARLY}".encode(), "two/settings": f"SET @{EARLY}".encode()}
        records, second = self.counties(
            Answers(**pages(**earlier)), "second", previous=first, parser=parser
        )
        for key in ("ONE", "TWO"):
            self.assertEqual(records[key]["status"], "stale", key)
            self.assertEqual(
                records[key]["issue"], "ValueError: County report generation time regressed"
            )
        with zipfile.ZipFile(second) as archive:
            self.assertEqual(archive.read("one.txt"), f"ONE @{LATE}".encode())

    def test_a_report_from_the_future_is_refused(self):
        parser = Dated((ONE, TWO, OK))
        site = Answers(
            **pages(one=f"ONE @{FUTURE}".encode(), **{"two/settings": f"SET @{FUTURE}".encode()})
        )
        records, _ = self.counties(site, parser=parser)
        for key in ("ONE", "TWO"):
            self.assertEqual(records[key]["status"], "unavailable", key)
            self.assertEqual(
                records[key]["issue"], "ValueError: County report generation time is in the future"
            )

    def test_offline_a_county_with_no_import_is_unavailable_and_one_with_an_import_is_kept(self):
        imported = {
            "status": "current",
            "url": "https://example.org/one",
            "raw_sha256": hashlib.sha256(b"ONE imported").hexdigest(),
            "last_attempt_at": "2026-11-05T10:00:00+00:00",
            "last_success_at": "2026-11-05T10:00:00+00:00",
            "issue": None,
            "headers": {},
        }
        cached = {
            "ONE": (ONE, imported, {"report_generated_at": None, "bytes": 12}, b"ONE imported")
        }
        path = self.dir / "offline.zip"
        with (
            patch.object(
                county_files, "state_adapter", lambda state: SimpleNamespace(parser=self.parser)
            ),
            patch.object(county_files, "fetch_file", Answers().fetch),
        ):
            county_files.fetch_bundle(
                SOURCE, CollectorSettings(), path, imports=cached, offline=True
            )
        records = manifest(path)["counties"]
        self.assertEqual(records["ONE"], imported)
        for key, url in (("TWO", None), ("OK", "https://example.org/ok")):
            self.assertEqual(records[key]["status"], "unavailable", key)
            self.assertEqual(records[key]["issue"], "NotChecked: offline county import", key)
            self.assertEqual(records[key]["url"], url, key)

    def test_a_failed_poll_keeps_a_reviewed_snapshot_as_it_was_imported(self):
        reviewed = {
            "status": "current",
            "url": "https://example.org/one",
            "raw_sha256": hashlib.sha256(b"ONE imported").hexdigest(),
            "last_attempt_at": "2026-11-05T10:00:00+00:00",
            "last_success_at": "2026-11-05T10:00:00+00:00",
            "issue": None,
            "headers": {},
            "review": {"by": "an operator"},
        }
        cached = {
            "ONE": (ONE, reviewed, {"report_generated_at": None, "bytes": 12}, b"ONE imported")
        }
        site = Answers(**pages(one=503))
        path = self.dir / "reviewed.zip"
        with (
            patch.object(
                county_files, "state_adapter", lambda state: SimpleNamespace(parser=self.parser)
            ),
            patch.object(county_files, "fetch_file", site.fetch),
        ):
            county_files.fetch_bundle(SOURCE, CollectorSettings(), path, imports=cached)
        record = manifest(path)["counties"]["ONE"]
        self.assertEqual(record["review"], {"by": "an operator"})
        self.assertEqual(record["status"], "current")
        self.assertEqual(record["last_success_at"], reviewed["last_success_at"])
        self.assertIn("HTTP 503", record["poll_issue"])
        self.assertNotEqual(record["last_attempt_at"], reviewed["last_attempt_at"])
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(archive.read("one.txt"), b"ONE imported")

    def test_a_unit_whose_form_page_does_not_answer_is_unavailable(self):
        form = {
            "page": "https://example.org/form",
            "token": "form_build_id",
            "fields": {},
            "field": "county",
            "value": "FORMED",
        }
        formed = {
            "key": "FORMED",
            "format": "pair",
            "form": form,
            "files": [
                {"role": "settings", "member": "formed.settings", "url": "https://example.org/f/s"},
                {"role": "summary", "member": "formed.summary", "url": "https://example.org/f/m"},
            ],
        }
        parser = Parser((OK, formed))
        site = Answers(**pages(**{"form": 500, "f/s": b"S", "f/m": b"M"}))
        records, _ = self.counties(site, parser=parser)
        self.assertEqual(records["FORMED"]["status"], "unavailable")
        self.assertEqual(records["FORMED"]["issue"], "ValueError: County HTTP 500")
        self.assertEqual(records["OK"]["status"], "current")
        self.assertNotIn("https://example.org/f/s", site.asked)

    def test_a_versioned_file_with_no_pointer_to_say_its_version_is_refused(self):
        lone = {
            "key": "LONE",
            "format": "pair",
            "files": [
                {"role": "extra", "member": "lone.extra", "url": "https://example.org/lone/x"},
                {"role": "settings", "member": "lone.settings", "path": "json/en/settings.json"},
            ],
        }
        records, _ = self.counties(Answers(**pages(**{"lone/x": b"X"})), parser=Parser((OK, lone)))
        self.assertEqual(records["LONE"]["status"], "unavailable")
        self.assertEqual(
            records["LONE"]["issue"], "ValueError: A versioned file needs its unit's pointer first"
        )

    def bundle(self, site, name, parser, *, settings=None, previous=None, imports=None):
        """A collection with the settings given, which ``collect`` does not take."""
        path = self.dir / f"{name}.zip"
        with (
            patch.object(
                county_files, "state_adapter", lambda state: SimpleNamespace(parser=parser)
            ),
            patch.object(county_files, "fetch_file", site.fetch),
        ):
            county_files.fetch_bundle(
                SOURCE,
                settings or CollectorSettings(),
                path,
                previous=previous,
                imports=imports,
            )
        return manifest(path)["counties"], path

    def test_a_cycle_out_of_bytes_defers_the_files_it_cannot_afford(self):
        parser = Parser((TWO,))
        first, path = self.bundle(Answers(**pages()), "first", parser)
        # Room for the unit's first file and nothing after it.
        records, _ = self.bundle(
            Answers(**pages()),
            "second",
            parser,
            settings=CollectorSettings(max_download_bytes=6),
            previous=path,
        )
        self.assertEqual(records["TWO"]["status"], "stale")
        self.assertEqual(
            records["TWO"]["issue"], "CollectionDeferred: County cycle byte budget exhausted"
        )
        self.assertEqual(records["TWO"]["raw_sha256"], first["TWO"]["raw_sha256"])
        self.assertEqual(records["TWO"]["retry_priority_at"], first["TWO"]["last_attempt_at"])

    def test_a_failed_poll_keeps_a_reviewed_unit_whole(self):
        shas = {
            "settings": hashlib.sha256(b"SET kept").hexdigest(),
            "summary": hashlib.sha256(b"SUM kept").hexdigest(),
        }
        reviewed = {
            "status": "current",
            "url": None,
            "raw_sha256": county_bundle.unit_sha256(shas),
            "last_attempt_at": "2026-11-05T10:00:00+00:00",
            "last_success_at": "2026-11-05T10:00:00+00:00",
            "issue": None,
            "headers": {},
            "files": {
                role: {"url": f"https://example.org/two/{role}", "raw_sha256": sha, "headers": {}}
                for role, sha in shas.items()
            },
            "review": {"by": "an operator"},
        }
        kept = {"settings": b"SET kept", "summary": b"SUM kept"}
        cached = {"TWO": (TWO, reviewed, {"report_generated_at": None, "bytes": 16}, kept)}
        site = Answers(**pages(**{"two/summary": 503}))
        records, path = self.bundle(site, "reviewed", Parser((OK, TWO)), imports=cached)
        record = records["TWO"]
        self.assertEqual((record["status"], record["review"]), ("current", {"by": "an operator"}))
        self.assertEqual(record["files"], reviewed["files"])
        self.assertIn("HTTP 503", record["poll_issue"])
        self.assertEqual(record["last_success_at"], reviewed["last_success_at"])
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(
                (archive.read("two.settings"), archive.read("two.summary")),
                (b"SET kept", b"SUM kept"),
            )

    def test_a_cycle_that_accepts_nothing_is_a_failure(self):
        with self.assertRaisesRegex(FetchFailure, "No validated county reports"):
            collect(Answers(**pages(ok=503, one=503, **{"two/settings": 503})), self.dir / "x.zip")


if __name__ == "__main__":
    unittest.main()
