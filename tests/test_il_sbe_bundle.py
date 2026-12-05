"""Illinois collected from the State Board's county pages: units, form, bundle and parse.

The pages are the real ones (tests/fixtures/illinois_sbe). The site is a stand-in that shows the
county page and answers its form with the page of the county asked for.
"""

import gzip
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qsl

from test_county_units import Site

from election_pipeline import county_bundle
from election_pipeline.collect import FetchResponse
from election_pipeline.collectors import county_files
from election_pipeline.parsers import eras, il
from election_pipeline.settings import CollectorSettings, load_config

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/illinois_sbe"
JURISDICTIONS = "ctl00$ContentPlaceHolder1$ddlJurisdictions"
HAVE = ("alexander", "cook", "knox")


def page(name):
    return gzip.decompress((FIXTURES / f"{name}.html.gz").read_bytes())


class BoardSite(Site):
    """The board's page, and the answer to its form for the counties it has pages for."""

    def __init__(self, answers, **pages):
        super().__init__(**pages)
        self.answers, self.posted = answers, []

    def fetch(self, source, settings, path, conditions, url=None, form=None, cookies=None):
        if form is None:
            return super().fetch(source, settings, path, conditions, url=url)
        fields = dict(parse_qsl(form.decode("ascii"), keep_blank_values=True))
        self.asked.append(url)
        self.posted.append(fields)
        body = self.answers.get(fields[JURISDICTIONS])
        if body is None:
            return FetchResponse(404, {}, url, 0, "", ())
        path.write_bytes(body)
        return FetchResponse(200, {}, url, len(body), sha256(body).hexdigest(), ())


class BoardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.settings, sources = load_config(ROOT / "config")
        self.source = sources["il_2026_general"]
        self.units = {u["key"]: u for u in il.units()["counties"]}
        self.page = self.units["adams"]["url"]

    def site(self, **changes):
        answers = {self.units[k]["form"]["value"]: page(k.upper()) for k in HAVE}
        answers.update(changes)
        return BoardSite(answers, **{self.page: page("ADAMS")})

    def collect(self, site, destination, previous=None):
        with (
            patch.object(county_files, "state_adapter", lambda code: SimpleNamespace(parser=il)),
            patch.object(county_files, "fetch_file", site.fetch),
        ):
            return county_files.fetch_bundle(
                self.source, self.settings, destination, previous=previous, imports={}
            )

    def statuses(self, bundle):
        _, manifest, _ = il.read_bundle(bundle, self.source)
        return {key: r["status"] for key, r in manifest["counties"].items()}

    def test_the_units_are_the_102_counties_read_once_and_a_city_has_none(self):
        units = il.units()["counties"]
        self.assertEqual(len(units), 102)
        self.assertEqual({u["format"] for u in units}, {"sbe"})
        self.assertEqual({(u["report"], u["poll"]) for u in units}, {("canvassed", "once")})
        self.assertFalse({"Chicago", "Galesburg", "Rockford"} & {u["name"] for u in units})
        plain = [u["key"] for u in units if "form" not in u]
        self.assertEqual(plain, ["adams"])  # the county the page first shows is a plain request
        values = [u["form"]["value"] for u in units if "form" in u]
        self.assertEqual(len(set(values)), 101)

    def test_each_county_is_the_form_posted_back_with_the_pages_own_tokens(self):
        site, bundle = self.site(), self.dir / "bundle.zip"
        self.collect(site, bundle)
        self.assertEqual(len(site.posted), 101)  # Adams is not posted
        asked = [v["form"]["value"] for v in self.units.values() if "form" in v]
        self.assertEqual(sorted(p[JURISDICTIONS] for p in site.posted), sorted(asked))
        for fields in site.posted:
            for token in ("__VIEWSTATE", "__EVENTVALIDATION"):
                self.assertGreater(len(fields[token]), 100)
            self.assertTrue(fields["__VIEWSTATEGENERATOR"])
            self.assertEqual(fields["__EVENTTARGET"], JURISDICTIONS)
            self.assertEqual(fields["ctl00$ContentPlaceHolder1$ddlElections"], "71")
        # The page is shown once for all the forms (and once more for Adams, read as it is).
        self.assertEqual(site.asked.count(self.page) - len(site.posted), 2)
        status = self.statuses(bundle)
        self.assertEqual(
            {k for k, s in status.items() if s in ("current", "stale")},
            {"adams", *HAVE},
        )

    def test_a_county_is_read_once_and_a_missing_one_is_asked_for_again(self):
        first, second = self.dir / "first.zip", self.dir / "second.zip"
        self.collect(self.site(), first)
        later = self.site()
        self.collect(later, second, previous=first)
        asked = {p[JURISDICTIONS] for p in later.posted}
        for key in HAVE:
            self.assertNotIn(self.units[key]["form"]["value"], asked)
        self.assertIn(self.units["ford"]["form"]["value"], asked)
        _, manifest, accepted = il.read_bundle(second, self.source)
        self.assertEqual(len(accepted), 4)
        self.assertEqual(manifest["counties"]["knox"]["issue"], county_bundle.POLLED_ONCE)

    def test_another_countys_page_is_not_taken_for_the_one_asked_for(self):
        wrong = {self.units["knox"]["form"]["value"]: page("ALEXANDER")}
        bundle = self.dir / "bundle.zip"
        self.collect(self.site(**wrong), bundle)
        _, manifest, accepted = il.read_bundle(bundle, self.source)
        self.assertNotIn("knox", accepted)
        self.assertEqual(manifest["counties"]["knox"]["status"], "unavailable")
        self.assertIn("page shows ALEXANDER", manifest["counties"]["knox"]["issue"])

    def test_a_page_with_no_results_keeps_the_county_waiting(self):
        empty = {self.units["knox"]["form"]["value"]: page("ADAMS-posted")}
        bundle = self.dir / "bundle.zip"
        self.collect(self.site(**empty), bundle)
        _, manifest, accepted = il.read_bundle(bundle, self.source)
        self.assertNotIn("knox", accepted)
        self.assertIn("shows", manifest["counties"]["knox"]["issue"])

    def test_the_bundle_parses_to_the_counties_it_holds_with_the_boards_numbers(self):
        bundle = self.dir / "bundle.zip"
        self.collect(self.site(), bundle)
        output, stats = self.dir / "out", {}
        output.mkdir()
        il.parse(bundle, self.source, self.settings, output, stats)
        self.assertEqual(stats["counties_with_counts"], 4)
        self.assertEqual(stats["expected_counties"], 102)
        self.assertIn("4 of 102 counties", stats["source_update_text"])
        self.assertNotIn("108", stats["source_update_text"])
        self.assertEqual(stats["authority_reports"]["Alexander"]["format"], "sbe")
        # The statewide count is the four counties' sums, each as the board prints it.
        tracy = 0
        for name, county in (
            ("ADAMS", "Adams"),
            ("ALEXANDER", "Alexander"),
            ("COOK", "Cook"),
            ("KNOX", "Knox"),
        ):
            found, _ = il.read_authority(
                "sbe",
                {"page": page(name)},
                county,
                "canvassed",
                "2026-11-03",
                county,
                CollectorSettings(),
            )
            tracy += dict(found["IL-US-SEN-2"][0])["Don Tracy"]
        rows = (output / "contest_results.csv").read_text(encoding="utf-8").splitlines()
        self.assertIn(f"2026-11-03,IL,IL-US-SEN-2,Don Tracy,REP,{tracy}", rows)

    def test_a_bundle_collected_from_the_authorities_own_sites_is_an_era_of_this_source(self):
        bundle = self.dir / "bundle.zip"
        self.collect(self.site(), bundle)
        self.assertFalse(il.is_county_bundle(bundle))
        self.assertIsNone(eras.resolve(il, bundle))  # a live archive is read as it is
        with eras.rereading():
            self.assertIsNone(eras.resolve(il, bundle))  # the board's bundle is the current format


if __name__ == "__main__":
    unittest.main()
