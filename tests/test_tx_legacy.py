"""Texas's results page of before the Civix feed (``legacy-html`` era of parsers/tx.py).

Both pages are real snapshots of the old source: the one of election night's first hour carries
votes (the era's archive), the other still shows the page as of October 14, every count blank.
"""

import csv
import tempfile
import unittest
import zipfile
from pathlib import Path

from election_pipeline.parsers import eras, scope, tx
from election_pipeline.settings import load_config

ROOT = Path(__file__).resolve().parents[1]
VOTES = ROOT / "tests/fixtures/eras/TX/legacy-html.zip"
BLANK = ROOT / "tests/fixtures/texas_early/before-election-night.zip"
SETTINGS, SOURCES = load_config(ROOT / "config")
SOURCE = SOURCES["tx_2026_general_all"]


class LegacyHtmlTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)

    def parse(self, archive):
        output = self.dir / f"out-{len(list(self.dir.glob('out-*')))}"
        output.mkdir()
        stats = {}
        with scope.earlier_snapshot():
            tx.parse_legacy_html(archive, SOURCE, SETTINGS, output, stats)
        return output, stats

    def changed(self, old, new):
        """The votes page with its first ``old`` replaced by ``new``."""
        with zipfile.ZipFile(VOTES) as archive:
            page = archive.read(tx.LEGACY_HTML)
        self.assertIn(old, page)
        path = self.dir / f"changed-{len(list(self.dir.glob('changed-*')))}.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(tx.LEGACY_HTML, page.replace(old, new, 1))
        return path

    def totals(self, output):
        with (output / "contest_results.csv").open(encoding="utf-8", newline="") as handle:
            return {
                (r["contest_id"], r["choice"]): int(r["total_votes"])
                for r in csv.DictReader(handle)
            }

    def test_the_page_with_votes_is_read_with_the_number_it_prints(self):
        output, stats = self.parse(VOTES)
        totals = self.totals(output)
        self.assertEqual(totals[("TX-US-SEN-2", "KEN PAXTON")], 1023616)
        self.assertEqual(totals[("TX-US-SEN-2", "JAMES TALARICO")], 1220788)
        self.assertEqual(totals[("TX-US-SEN-2", "TED BROWN")], 38478)
        self.assertEqual(stats["source_update_text"], "Updated 11/03/2026 08:10 PM")
        self.assertEqual(stats["official_status"], "unofficial")
        self.assertEqual(stats["contest_total_reconciliation"], "not_available")

    def test_it_carries_every_contest_the_state_has_and_so_lacks_none(self):
        output, _ = self.parse(VOTES)
        contests = {contest for contest, _ in self.totals(output)}
        from election_pipeline.states import state_adapter

        self.assertEqual(contests, set(state_adapter("TX").races))
        self.assertEqual(eras.declared(tx)[0].absent, frozenset())

    def test_a_nickname_the_page_quotes_its_own_way_takes_the_rosters_spelling(self):
        output, _ = self.parse(VOTES)
        choices = {choice for contest, choice in self.totals(output) if contest == "TX-US-SEN-2"}
        self.assertIn('BRADFORD "BRAD" HALL', choices)
        self.assertNotIn("BRADFORD 'BRAD' HALL", choices)

    def test_the_page_before_election_night_has_no_votes_and_says_when_it_was_made(self):
        output, stats = self.parse(BLANK)
        self.assertEqual(set(self.totals(output).values()), {0})
        self.assertEqual(stats["source_update_text"], "Updated 10/14/2026 07:34 AM")

    def test_a_blank_count_where_a_location_has_reported_is_refused(self):
        path = self.changed(b'<td class="ballot">1,023,616</td>', b'<td class="ballot" />')
        with self.assertRaisesRegex(ValueError, "Blank Texas counts"):
            self.parse(path)

    def test_a_candidate_who_is_not_on_the_roster_is_refused(self):
        path = self.changed(b"KEN PAXTON", b"KEN PAXTONN")
        with self.assertRaisesRegex(ValueError, "candidate roster differs"):
            self.parse(path)

    def test_a_page_of_another_election_is_refused(self):
        path = self.changed(b"2026 NOVEMBER GENERAL ELECTION", b"2026 MARCH PRIMARY ELECTION")
        with self.assertRaisesRegex(ValueError, "incomplete or belongs to another election"):
            self.parse(path)

    def test_only_the_results_page_alone_is_this_era(self):
        self.assertTrue(tx.is_legacy_html(VOTES))
        self.assertTrue(tx.is_legacy_html(BLANK))
        current = self.dir / "current.zip"
        with zipfile.ZipFile(current, "w") as archive:
            archive.writestr("results.json", b"{}")
        self.assertFalse(tx.is_legacy_html(current))


if __name__ == "__main__":
    unittest.main()
