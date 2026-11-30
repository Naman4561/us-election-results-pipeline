"""Illinois read as a county bundle gives the very outputs the old import zip did (step 4.5).

The fixture is the six Clarity authorities of the November 2026 import (Lake, McLean,
Bloomington, Sangamon, Winnebago, Rockford: tests/fixtures/illinois) and Chicago's eleven
race files. The authorities are polled from the addresses the unit table names (Winnebago's
canvass is read once), Chicago's results come from the form its page shows, and the other
units have nothing yet. The bundle must parse to the output files the old zip's parse gives.
"""

import csv
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qsl

from test_county_units import Site

from election_pipeline import county_bundle
from election_pipeline.collect import FetchResponse
from election_pipeline.collectors import county_files
from election_pipeline.parsers import il
from election_pipeline.settings import load_config

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/illinois"
CLARITY = ("lake", "mclean", "bloomington", "sangamon", "winnebago", "rockford")
VERSIONS = {
    "lake": "387162",
    "mclean": "387246",
    "bloomington": "387136",
    "sangamon": "387118",
    "winnebago": "387152",
    "rockford": "387148",
}
PAGE = b'<form><input type="hidden" name="form_build_id" value="form-abc_123" /></form>'


def results_only(files):
    """A parse's output files without the unit status a county bundle adds (county_feeds.csv)."""
    return {name: digest for name, digest in files.items() if name != "county_feeds.csv"}


def outputs(directory):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(directory.iterdir())}


class FormSite(Site):
    """A site whose Chicago page shows a form, and answers the form posted back to it."""

    def __init__(self, races, **pages):
        super().__init__(**pages)
        self.races, self.posted = races, []

    def fetch(self, source, settings, path, conditions, url=None, form=None, cookies=None):
        if form is None:
            return super().fetch(source, settings, path, conditions, url=url)
        fields = dict(parse_qsl(form.decode("ascii"), keep_blank_values=True))
        self.asked.append(url)
        self.posted.append(fields)
        body = self.races[fields["contest"]]
        path.write_bytes(body)
        return FetchResponse(200, {}, url, len(body), sha256(body).hexdigest(), ())


class BundleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.settings, sources = load_config(ROOT / "config")
        with zipfile.ZipFile(FIXTURE / "results.zip") as archive:
            self.members = {n: archive.read(n) for n in archive.namelist()}
        self.manifest = json.loads(self.members["manifest.json"])["authorities"]
        with zipfile.ZipFile(FIXTURE / "chicago.zip") as archive:
            self.chicago = {n.removesuffix(".json"): archive.read(n) for n in archive.namelist()}
        self.units = {u["key"]: u for u in il.units()["counties"]}
        self.source = sources["il_2026_general"]
        self.legacy_source = il.legacy_source(self.source)

    def site(self):
        """Every address the unit table names: the fixture's file where there is one, else 404."""
        pages = {}
        for unit in self.units.values():
            for f in unit.get("files") or [unit]:
                if f.get("url"):
                    pages[f["url"]] = 404
        pages[self.units["chicago"]["form"]["page"]] = PAGE
        for key in CLARITY:
            unit, entry = self.units[key], self.manifest[self.units[key]["name"]]
            pointer = next(f for f in unit["files"] if f.get("pointer"))
            pages[pointer["url"]] = VERSIONS[key].encode()
            base = pointer["url"].rsplit("/", 1)[0] + f"/{VERSIONS[key]}/"
            documents = {"settings": "electionsettings", "summary": "summary"}
            for part in entry["files"]:
                pages[base + f"json/en/{documents[part['role']]}.json"] = self.members[part["file"]]
        contests = {str(f["contest"]): f["role"] for f in self.units["chicago"]["files"]}
        return FormSite({c: self.chicago[role] for c, role in contests.items()}, **pages)

    def collect(self, site, destination, previous=None, imports=None):
        with (
            patch.object(county_files, "state_adapter", lambda code: SimpleNamespace(parser=il)),
            patch.object(county_files, "fetch_file", site.fetch),
        ):
            return county_files.fetch_bundle(
                self.source,
                self.settings,
                destination,
                previous=previous,
                imports={} if imports is None else imports,
            )

    def parse(self, source, archive):
        output = self.dir / f"out-{len(list(self.dir.glob('out-*')))}-{archive.stem}"
        output.mkdir()
        stats = {}
        il.parse(archive, source, self.settings, output, stats)
        return outputs(output), stats

    def legacy_archive(self):
        path = self.dir / "legacy.zip"
        with zipfile.ZipFile(path, "w") as outer:
            outer.writestr("results.zip", (FIXTURE / "results.zip").read_bytes())
        return path

    def test_a_county_bundle_parses_to_the_old_zips_outputs(self):
        bundle = self.dir / "bundle.zip"
        self.collect(self.site(), bundle)
        _, manifest, accepted = il.read_bundle(bundle, self.source)
        self.assertEqual(sorted(accepted), sorted((*CLARITY, "chicago")))
        statuses = {k: r["status"] for k, r in manifest["counties"].items()}
        # Winnebago's canvass is read once, so final; the others answered and are current.
        self.assertEqual(
            (statuses["winnebago"], manifest["counties"]["winnebago"]["issue"]),
            ("stale", county_bundle.POLLED_ONCE),
        )
        self.assertEqual(statuses["lake"], "current")
        # A polled authority that answered 404 is unavailable; one nobody saved is not collected.
        self.assertEqual(
            (statuses["bond"], statuses["alexander"]), ("unavailable", "not_collected")
        )
        new, new_stats = self.parse(self.source, bundle)
        old, old_stats = self.parse(self.legacy_source, self.legacy_archive())
        self.assertIn("county_feeds.csv", new)
        self.assertNotIn("county_feeds.csv", old)
        self.assertEqual(results_only(new), old)
        self.assertEqual(new_stats["county_feed_rows"], 102)
        # Cook waits for its suburban authority, though Chicago is in; McLean and Winnebago are in
        # with their city commissions.
        self.assertEqual(new_stats["counties_waiting"], old_stats["counties_waiting"] + ["Cook"])
        self.assertEqual(new_stats["source_generated_at"], old_stats["source_generated_at"])

    def test_chicago_is_the_pages_form_posted_back_with_the_pages_own_token(self):
        bundle, site = self.dir / "bundle.zip", self.site()
        self.collect(site, bundle)
        page = self.units["chicago"]["form"]["page"]
        # The page is fetched before any post (other units are polled in between).
        posts = site.asked.index(self.units["chicago"]["files"][0]["url"])
        self.assertLess(site.asked.index(page), posts)
        self.assertEqual(len(site.posted), 11)
        contests = {str(f["contest"]) for f in self.units["chicago"]["files"]}
        self.assertEqual({p["contest"] for p in site.posted}, contests)
        for fields in site.posted:
            self.assertEqual(fields["form_build_id"], "form-abc_123")
            self.assertEqual(fields["form_id"], "election_results_form")
            self.assertEqual(fields["election_id"], "42")
        _, _, accepted = il.read_bundle(bundle, self.source)
        self.assertEqual(accepted["chicago"][1]["status"], "current")
        self.assertEqual(set(accepted["chicago"][3]), set(self.chicago))

    def test_a_page_with_no_token_keeps_chicago_unavailable_and_posts_nothing(self):
        site = self.site()
        site.pages[self.units["chicago"]["form"]["page"]] = b"<html>no form</html>"
        bundle = self.dir / "bundle.zip"
        self.collect(site, bundle)
        self.assertEqual(site.posted, [])
        _, manifest, accepted = il.read_bundle(bundle, self.source)
        self.assertNotIn("chicago", accepted)
        self.assertEqual(manifest["counties"]["chicago"]["status"], "unavailable")
        self.assertIn("no form_build_id", manifest["counties"]["chicago"]["issue"])

    def test_a_canvass_read_once_is_not_fetched_again_and_an_unofficial_site_is(self):
        first, second = self.dir / "first.zip", self.dir / "second.zip"
        self.collect(self.site(), first)
        later = self.site()
        self.collect(later, second, previous=first)
        asked = set(later.asked)
        winnebago = next(f for f in self.units["winnebago"]["files"] if f.get("pointer"))
        self.assertNotIn(winnebago["url"], asked)
        lake = next(f for f in self.units["lake"]["files"] if f.get("pointer"))
        self.assertIn(lake["url"], asked)
        # Chicago's form is fetched and posted again.
        self.assertEqual(len(later.posted), 11)
        _, manifest, accepted = il.read_bundle(second, self.source)
        self.assertEqual(len(accepted), 7)
        self.assertEqual(manifest["counties"]["winnebago"]["issue"], county_bundle.POLLED_ONCE)

    def test_the_unit_status_has_a_row_for_each_of_the_102_counties(self):
        bundle = self.dir / "bundle.zip"
        self.collect(self.site(), bundle)
        self.parse(self.source, bundle)
        with (next(self.dir.glob("out-*-bundle")) / "county_feeds.csv").open(
            encoding="utf-8", newline=""
        ) as handle:
            rows = {r["county"]: r for r in csv.DictReader(handle)}
        self.assertEqual(len(rows), 102)
        self.assertEqual(rows["Sangamon"]["collection_status"], "current")
        self.assertEqual(rows["Sangamon"]["county_fips"], "17167")
        self.assertEqual(rows["Winnebago"]["issue"], "polled_once")
        # McLean stands with its city commission; Cook has only Chicago, so it is not collected.
        self.assertEqual(rows["McLean"]["collection_status"], "current")
        self.assertEqual(rows["Cook"]["collection_status"], "unavailable")
        self.assertEqual(rows["Alexander"]["collection_status"], "not_collected")
        self.assertEqual(rows["McLean"]["precincts_total"], rows["McLean"]["precincts_total"])

    def test_every_status_row_obeys_the_rules_of_the_unit_status_table(self):
        """The rules migrations/033_unit_status.sql and dbt/tests/unit_status.sql hold each row to,
        for a county of two authorities (McLean) as for one, and for a county still waiting."""
        bundle = self.dir / "bundle.zip"
        self.collect(self.site(), bundle)
        self.parse(self.source, bundle)
        with (next(self.dir.glob("out-*-bundle")) / "county_feeds.csv").open(
            encoding="utf-8", newline=""
        ) as handle:
            rows = list(csv.DictReader(handle))
        seen = set()
        for row in rows:
            status, issue = row["collection_status"], row["issue"]
            seen.add(status)
            self.assertEqual(bool(row["precincts_reporting"]), bool(row["precincts_total"]))
            if status in ("current", "stale"):
                self.assertTrue(row["raw_sha256"] and row["last_success_at"], row["county"])
                self.assertLessEqual(row["last_success_at"], row["last_attempt_at"])
            else:
                self.assertFalse(row["raw_sha256"] or row["last_success_at"], row["county"])
            if status == "current":
                self.assertEqual(row["last_success_at"], row["last_attempt_at"], row["county"])
                self.assertEqual(issue, "", row["county"])
            if status in ("stale", "unavailable"):
                self.assertTrue(issue, row["county"])
        self.assertEqual(seen, {"current", "stale", "unavailable", "not_collected"})
        by_county = {r["county"]: r for r in rows}
        self.assertEqual(by_county["Cook"]["issue"], "awaiting_authority")
        self.assertEqual(by_county["McLean"]["collection_status"], "current")

    def test_the_definition_still_reproduces_an_import_zip_an_earlier_release_stored(self):
        old, _ = self.parse(self.legacy_source, self.legacy_archive())
        same, _ = self.parse(self.source, self.legacy_archive())
        self.assertEqual(same, old)
        self.assertNotIn("county_feeds.csv", same)

    def test_the_source_must_be_the_contracts(self):
        self.assertEqual(il.validate_source(self.source)["election_date"], "2026-11-03")
        for change in (
            {"primary_filename": "results.zip"},
            {"expected_members": self.source.expected_members[:-1]},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                il.validate_source(replace(self.source, **change))
        # The definition's addresses are the unit table's single-file polled addresses.
        polled = {u["member"]: u["url"] for u in self.units.values() if u.get("url")}
        self.assertEqual(dict(self.source.files), polled)

    def test_the_unit_table_is_the_authorities_and_each_unit_is_one_kind(self):
        contract = il.units()
        self.assertEqual(len(contract["counties"]), 108)
        kinds = {}
        for unit in contract["counties"]:
            kind = (unit["acquisition"], unit["format"])
            kinds[kind] = kinds.get(kind, 0) + 1
        self.assertEqual(
            kinds,
            {
                ("poll", "clarity"): 9,
                ("poll", "pollresults"): 25,
                ("poll", "gbs"): 8,
                ("poll", "platinum"): 8,
                ("poll", "livevoterturnout"): 2,
                ("poll", "enhanced_voting"): 1,
                ("poll", "chicago"): 1,
                ("review", "review"): 54,
            },
        )
        # Only a canvass is read once; a city commission is in its county.
        for unit in contract["counties"]:
            if unit.get("poll"):
                self.assertEqual((unit["report"], unit["acquisition"]), ("canvassed", "poll"))
        self.assertEqual(self.units["east_st_louis"]["county"], "St. Clair")
        self.assertEqual(self.units["lake"]["county"], "Lake")
        # Every Clarity unit finds its files under its pointer's version.
        for unit in contract["counties"]:
            if unit["format"] == "clarity":
                self.assertEqual(len([f for f in unit["files"] if f.get("pointer")]), 1)

    def test_every_clarity_pointer_is_one_the_collector_will_follow(self):
        from election_pipeline.collectors.clarity import version_base

        for unit in self.units.values():
            if unit["format"] == "clarity":
                pointer = next(f for f in unit["files"] if f.get("pointer"))
                base = version_base(pointer["url"], b"123456")
                self.assertTrue(base.endswith("/123456/"), unit["name"])

    def test_the_contract_fingerprint_is_the_tables_own(self):
        self.assertEqual(il.POLICY_SHA256, hashlib.sha256(il.policy_bytes()).hexdigest())
        with self.assertRaises(AttributeError):
            il.NOT_A_THING
        self.assertTrue(io.BytesIO(b"").closed is False)


if __name__ == "__main__":
    unittest.main()
