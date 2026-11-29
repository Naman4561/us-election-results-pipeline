"""Wisconsin read as a county bundle gives the very outputs the old import zip did (step 4.4).

The fixture is six counties of the November 2026 import (tests/fixtures/wisconsin): Door,
Chippewa, Oneida and Portage are polled from the addresses the unit table names, La Crosse's report
is saved by the operator, and Iowa's scan is saved with a signed review. The other 66 counties
have nothing yet. The bundle must parse to the output files the old zip's parse gives.
"""

import csv
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_county_units import Site

from election_pipeline import county_bundle
from election_pipeline.collectors import county_files
from election_pipeline.parsers import wi
from election_pipeline.settings import load_config

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/wisconsin/results.zip"
SAVED = {"la_crosse": "La_Crosse.pdf", "iowa": "Iowa.pdf"}
POLLED = {
    "door": "Door.pdf",
    "chippewa": "Chippewa.pdf",
    "oneida": "Oneida.html",
    "portage": "Portage.pdf",
}


def results_only(files):
    """A parse's output files without the unit status a county bundle adds (county_feeds.csv)."""
    return {name: digest for name, digest in files.items() if name != "county_feeds.csv"}


def outputs(directory):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(directory.iterdir())}


class BundleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.settings, sources = load_config(ROOT / "config")
        with zipfile.ZipFile(FIXTURE) as archive:
            self.members = {n: archive.read(n) for n in archive.namelist()}
        self.manifest = json.loads(self.members["manifest.json"])["counties"]
        self.units = {u["key"]: u for u in wi.units()["counties"]}
        self.source = sources["wi_2026_general"]
        self.legacy_source = wi.legacy_source(self.source)

    def site(self):
        """Every address the unit table names: the fixture's file where there is one, else 404."""
        pages = {u["url"]: 404 for u in self.units.values() if u.get("url")}
        for key, name in POLLED.items():
            pages[self.units[key]["url"]] = self.members[name]
        return Site(**pages)

    def receipt(self, key, observed="2026-11-20T19:42:23+00:00"):
        entry = self.manifest[next(n for n, e in self.manifest.items() if wi.key_of(n) == key)]
        raw = self.members[SAVED[key]]
        url = entry["url"] if entry["url"].startswith("https://") else None
        return {
            "state": "WI",
            "county": key,
            "election_date": "2026-11-03",
            "raw_sha256": hashlib.sha256(raw).hexdigest(),
            "source_url": url,
            "observed_at": entry["saved_at"] if observed is None else observed,
            "report_time": entry["report_time"],
            "saved_by": "Naman",
            "how": "saved from the county's website",
        }

    def saved(self):
        """The two counties the operator saved, as accepted imports: La Crosse's report with its
        receipt, and Iowa's scan with its receipt and its signed review."""
        contract, imports = wi.validate_source(self.source), {}
        for key, name in SAVED.items():
            unit, raw = self.units[key], self.members[name]
            review = {"receipt": self.receipt(key, observed=None)}
            if unit["acquisition"] == "review":
                review["review"] = json.loads(self.members["Iowa.review.json"])
            parsed = wi.read_reviewed(raw, unit, contract, review)
            record = {
                "status": "stale",
                "url": review["receipt"]["source_url"],
                "raw_sha256": hashlib.sha256(raw).hexdigest(),
                "last_attempt_at": review["receipt"]["observed_at"],
                "last_success_at": review["receipt"]["observed_at"],
                "issue": "ManualSnapshot",
                "headers": {},
                "review": review,
            }
            imports[key] = (unit, record, parsed, raw)
        return imports

    def collect(self, site, destination, previous=None, imports=None):
        with (
            patch.object(county_files, "state_adapter", lambda code: SimpleNamespace(parser=wi)),
            patch.object(county_files, "fetch_file", site.fetch),
        ):
            return county_files.fetch_bundle(
                self.source,
                self.settings,
                destination,
                previous=previous,
                imports=self.saved() if imports is None else imports,
            )

    def parse(self, source, archive):
        output = self.dir / f"out-{len(list(self.dir.glob('out-*')))}-{archive.stem}"
        output.mkdir()
        stats = {}
        wi.parse(archive, source, self.settings, output, stats)
        return outputs(output), stats

    def legacy_archive(self):
        path = self.dir / "legacy.zip"
        with zipfile.ZipFile(path, "w") as outer:
            outer.writestr("results.zip", FIXTURE.read_bytes())
        return path

    def test_a_county_bundle_parses_to_the_old_zips_outputs(self):
        bundle = self.dir / "bundle.zip"
        self.collect(self.site(), bundle)
        _, manifest, accepted = wi.read_bundle(bundle, self.source)
        self.assertEqual(
            sorted(accepted), ["chippewa", "door", "iowa", "la_crosse", "oneida", "portage"]
        )
        statuses = {k: r["status"] for k, r in manifest["counties"].items()}
        self.assertEqual(sum(s == "current" for s in statuses.values()), 2)  # Door and Oneida
        # Chippewa and Portage are canvassed: read once, so final; the other 66 are not there.
        for key in ("chippewa", "portage"):
            self.assertEqual(
                (statuses[key], manifest["counties"][key]["issue"]),
                ("stale", county_bundle.POLLED_ONCE),
            )
        # A polled county that answered 404 is unavailable; one nobody has saved is not collected.
        self.assertEqual((statuses["douglas"], statuses["adams"]), ("unavailable", "not_collected"))
        new, new_stats = self.parse(self.source, bundle)
        old, old_stats = self.parse(self.legacy_source, self.legacy_archive())
        self.assertIn("county_feeds.csv", new)
        self.assertNotIn("county_feeds.csv", old)
        self.assertEqual(results_only(new), old)
        self.assertEqual(new_stats["county_feed_rows"], 72)
        self.assertEqual(new_stats["counties_with_counts"], 6)
        self.assertEqual(new_stats["source_generated_at"], old_stats["source_generated_at"])

    def test_the_definition_still_reproduces_an_import_zip_an_earlier_release_stored(self):
        old, _ = self.parse(self.legacy_source, self.legacy_archive())
        same, _ = self.parse(self.source, self.legacy_archive())
        self.assertEqual(same, old)
        self.assertNotIn("county_feeds.csv", same)

    def test_a_canvass_read_once_is_not_fetched_again_and_an_unofficial_page_is(self):
        first, second = self.dir / "first.zip", self.dir / "second.zip"
        site = self.site()
        self.collect(site, first)
        later = self.site()
        self.collect(later, second, previous=first, imports={})
        asked = set(later.asked)
        for key in ("chippewa", "portage"):
            self.assertNotIn(self.units[key]["url"], asked)
        for key in ("door", "oneida"):
            self.assertIn(self.units[key]["url"], asked)
        # The 60 addresses not yet read are tried again, and the saved counties never asked.
        self.assertIn(self.units["douglas"]["url"], asked)
        _, manifest, accepted = wi.read_bundle(second, self.source)
        self.assertEqual(len(accepted), 6)
        self.assertEqual(manifest["counties"]["portage"]["issue"], county_bundle.POLLED_ONCE)

    def test_the_unit_status_has_a_row_for_each_of_the_72_counties(self):
        bundle = self.dir / "bundle.zip"
        self.collect(self.site(), bundle)
        self.parse(self.source, bundle)
        with (next(self.dir.glob("out-*-bundle")) / "county_feeds.csv").open(
            encoding="utf-8", newline=""
        ) as handle:
            rows = {r["county"]: r for r in csv.DictReader(handle)}
        self.assertEqual(len(rows), 72)
        self.assertEqual(rows["Portage"]["issue"], "polled_once")
        self.assertEqual(rows["Iowa"]["issue"], "manual_snapshot")
        self.assertEqual(rows["Door"]["collection_status"], "current")
        self.assertEqual(rows["Adams"]["collection_status"], "not_collected")
        self.assertEqual(rows["Adams"]["county_fips"], "55001")

    def test_the_source_must_be_the_contracts(self):
        self.assertEqual(wi.validate_source(self.source)["election_date"], "2026-11-03")
        for change in (
            {"primary_filename": "results.zip"},
            {"expected_members": self.source.expected_members[:-1]},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                wi.validate_source(replace(self.source, **change))
        # The definition's addresses are the unit table's polled addresses.
        polled = {u["member"]: u["url"] for u in self.units.values() if u.get("url")}
        self.assertEqual(dict(self.source.files), polled)

    def test_the_unit_table_is_the_roster_and_each_unit_is_one_kind(self):
        contract = wi.units()
        self.assertEqual(len(contract["counties"]), 72)
        kinds = {}
        for unit in contract["counties"]:
            kinds[unit["acquisition"]] = kinds.get(unit["acquisition"], 0) + 1
        self.assertEqual(kinds, {"poll": 12, "saved": 5, "review": 55})
        # Only a canvass is read once, and only a polled unit has an address.
        for unit in contract["counties"]:
            if unit.get("poll"):
                self.assertEqual((unit["report"], unit["acquisition"]), ("canvassed", "poll"))
            self.assertEqual("url" in unit, unit["acquisition"] == "poll")
        self.assertEqual([u["key"] for u in contract["counties"] if "files" in u], ["vilas"])

    def test_the_contract_fingerprint_is_the_tables_own(self):
        self.assertEqual(wi.POLICY_SHA256, hashlib.sha256(wi.policy_bytes()).hexdigest())
        with self.assertRaises(AttributeError):
            wi.NOT_A_THING
        self.assertTrue(io.BytesIO(b"").closed is False)


if __name__ == "__main__":
    unittest.main()
