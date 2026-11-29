"""New Jersey read as a county bundle gives the very outputs the old import zip did (step 4.4).

The fixture is the November 2026 import zip (tests/fixtures/new_jersey). Its files are served by
a fake site at the addresses the unit table names, collected by the county collector into a
bundle, and parsed; the output files must have the SHA-256s the old zip's parse gives.
"""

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

from election_pipeline.collectors import county_files
from election_pipeline.parsers import nj
from election_pipeline.settings import load_config

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/new_jersey/results.zip"
VERSION = b"123456"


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
        self.units = nj.units()["counties"]
        members = {nj.BUNDLE}
        urls = {}
        for unit in self.units:
            for f in unit.get("files") or [unit]:
                members.add(f["member"])
                if f.get("url"):
                    urls[f["member"]] = f["url"]
        self.source = replace(
            sources["nj_2026_general"],
            source_id="nj_2026_general_all",
            primary_filename=nj.BUNDLE,
            expected_members=tuple(sorted(members)),
            files=tuple(sorted(urls.items())),
            supplemental_members=tuple(sorted(members - set(urls) - {nj.BUNDLE})),
            # A bundle of 52 members: a source's own limit, as Mississippi's is.
            collector_overrides=(("max_zip_members", 100),),
        )
        self.legacy_source = sources["nj_2026_general"]

    def site(self):
        """Every address the unit table names, serving the fixture's file for it."""
        pages = {}
        for unit in self.units:
            if "files" in unit:
                pointer = next(f for f in unit["files"] if f.get("pointer"))
                base = pointer["url"].rsplit("/", 1)[0] + "/"
                pages[pointer["url"]] = VERSION
                for f in unit["files"]:
                    if f.get("path"):
                        # The fixture is the old zip: it names these clarity/<county>.<role>.json.
                        old_name = f"clarity/{unit['key']}.{f['role']}.json"
                        pages[base + VERSION.decode() + "/" + f["path"]] = self.members[old_name]
            elif unit.get("url"):
                pages[unit["url"]] = self.members[unit["member"]]
        return Site(**pages)

    def saved_by_hand(self):
        """The three counties whose files the operator saves, as accepted imports."""
        parser, contract = nj, nj.validate_source(self.source)
        imports = {}
        for unit in self.units:
            if "files" not in unit and not unit.get("url"):
                raw = self.members[unit["member"]]
                record = {
                    "status": "stale",
                    "url": None,
                    "raw_sha256": hashlib.sha256(raw).hexdigest(),
                    "last_attempt_at": "2026-11-20T12:00:00+00:00",
                    "last_success_at": "2026-11-20T12:00:00+00:00",
                    "issue": "ManualSnapshot",
                    "headers": {},
                }
                imports[unit["key"]] = (unit, record, parser.read_county(raw, unit, contract), raw)
        return imports

    def collect(self, site, destination, previous=None, imports=None):
        with (
            patch.object(county_files, "state_adapter", lambda code: SimpleNamespace(parser=nj)),
            patch.object(county_files, "fetch_file", site.fetch),
        ):
            return county_files.fetch_bundle(
                self.source,
                self.settings,
                destination,
                previous=previous,
                imports=imports if imports is not None else self.saved_by_hand(),
            )

    def parse(self, source, archive):
        output = self.dir / ("out-" + source.source_id + "-" + archive.stem)
        output.mkdir()
        stats = {}
        nj.parse(archive, source, self.settings, output, stats)
        return outputs(output), stats

    def legacy_archive(self):
        path = self.dir / "legacy.zip"
        with zipfile.ZipFile(path, "w") as outer:
            outer.writestr("results.zip", FIXTURE.read_bytes())
        return path

    def test_a_county_bundle_parses_to_the_old_zips_outputs(self):
        bundle = self.dir / "bundle.zip"
        self.collect(self.site(), bundle)
        _, manifest, accepted = nj.read_bundle(bundle, self.source)
        self.assertEqual(len(accepted), 21)
        statuses = {k: r["status"] for k, r in manifest["counties"].items()}
        self.assertEqual(sum(s == "current" for s in statuses.values()), 18)
        self.assertEqual(
            {k for k, s in statuses.items() if s == "stale"}, {"bergen", "hunterdon", "warren"}
        )
        new, new_stats = self.parse(self.source, bundle)
        old, old_stats = self.parse(self.legacy_source, self.legacy_archive())
        # The bundle also writes the unit status of its 21 counties; the old zip has none.
        self.assertIn("county_feeds.csv", new)
        self.assertNotIn("county_feeds.csv", old)
        self.assertEqual(results_only(new), old)
        self.assertEqual(new_stats["county_feed_rows"], 21)
        self.assertEqual(new_stats["source_generated_at"], old_stats["source_generated_at"])
        self.assertEqual(new_stats["source_update_text"], old_stats["source_update_text"])

    def test_every_county_unit_was_fetched_from_its_address_and_version(self):
        site = self.site()
        self.collect(site, self.dir / "bundle.zip")
        clarity = [u for u in self.units if "files" in u]
        pointers = {f["url"] for u in clarity for f in u["files"] if f.get("pointer")}
        self.assertEqual(pointers - set(site.asked), set())
        versioned = [u for u in site.asked if "/123456/json/en/" in u]
        self.assertEqual(len(versioned), 15 * 2)
        # The hand-saved counties are never requested.
        self.assertFalse([u for u in site.asked if "bergen" in u or "warren" in u])

    def test_a_county_that_does_not_answer_keeps_its_last_files_and_a_new_one_has_none(self):
        first, second = self.dir / "first.zip", self.dir / "second.zip"
        site = self.site()
        self.collect(site, first)
        camden = next(u["url"] for u in self.units if u["key"] == "camden")
        site.pages[camden] = 503
        self.collect(site, second, previous=first, imports={})
        _, manifest, accepted = nj.read_bundle(second, self.source)
        self.assertEqual(manifest["counties"]["camden"]["status"], "stale")
        self.assertEqual(len(accepted), 21)
        # Parsed from the kept files, the outputs are unchanged.
        again, _ = self.parse(self.source, second)
        first_out, _ = self.parse(self.source, first)
        self.assertEqual(results_only(again), results_only(first_out))
        # ... but its status says Camden's check failed and its files are the last good ones.
        self.assertNotEqual(again["county_feeds.csv"], first_out["county_feeds.csv"])
        # Without a prior accepted file, the county is unavailable and parsing refuses.
        third = self.dir / "third.zip"
        self.collect(site, third, imports={})
        with self.assertRaisesRegex(ValueError, "No accepted results for"):
            self.parse(self.source, third)

    def test_the_source_must_be_the_contracts(self):
        self.assertEqual(nj.validate_source(self.source)["election_date"], "2026-11-03")
        for change in (
            {"primary_filename": "results.zip"},
            {"expected_members": self.source.expected_members[:-1]},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                nj.validate_source(replace(self.source, **change))

    def test_the_contract_fingerprint_is_the_tables_own(self):
        self.assertEqual(nj.POLICY_SHA256, hashlib.sha256(nj.policy_bytes()).hexdigest())
        self.assertRegex(nj.POLICY_SHA256, r"^[0-9a-f]{64}$")
        with self.assertRaises(AttributeError):
            nj.NOT_A_THING
        document = json.loads(nj.policy_bytes())
        self.assertEqual(len(document["counties"]), 21)
        self.assertTrue(io.BytesIO(b"").closed is False)


if __name__ == "__main__":
    unittest.main()
