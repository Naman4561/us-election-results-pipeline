"""Minnesota archives from before the governor's race are checked as that era's bundle."""

import tempfile
import unittest
import zipfile
from pathlib import Path

from election_pipeline.checks import InvalidArchive, validate_archive
from election_pipeline.parsers import mn, scope
from election_pipeline.parsers.rosters import ROSTERS
from election_pipeline.paths import repo_root
from election_pipeline.publication import build_variables
from election_pipeline.settings import load_config
from election_pipeline.states import state_adapter

SENATE_HOUSE = ["senate-county.txt", "senate.txt", "house-county.txt", "house.txt", "counties.txt"]


class EraTests(unittest.TestCase):
    def setUp(self):
        settings, sources = load_config(repo_root() / "config")
        self.settings, self.source = settings, sources["mn_2026_general_all"]
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: [p.unlink() for p in self.folder.iterdir()] and None)

    def archive(self, members):
        path = self.folder / ("a%d.zip" % len(list(self.folder.iterdir())))
        with zipfile.ZipFile(path, "w") as zipped:
            for name in members:
                zipped.writestr(name, "x")
        return path

    def test_a_current_archive_is_checked_as_the_current_definition(self):
        path = self.archive([*SENATE_HOUSE, "governor.txt", "governor-precinct.txt"])
        self.assertIs(mn.stored_source(path, self.source), self.source)
        validate_archive(path, mn.stored_source(path, self.source), self.settings)

    def test_an_archive_without_the_governor_is_checked_as_the_era_before_it(self):
        path = self.archive(SENATE_HOUSE)
        with scope.earlier_snapshot():
            era = mn.stored_source(path, self.source)
        self.assertEqual(set(era.expected_members), set(SENATE_HOUSE))
        self.assertFalse({"governor.txt", "governor-precinct.txt"} & {n for n, _ in era.files})
        validate_archive(path, era, self.settings)

    def test_a_live_archive_without_the_governor_is_not_relaxed(self):
        path = self.archive(SENATE_HOUSE)
        self.assertIs(mn.stored_source(path, self.source), self.source)

    def test_the_current_definition_still_refuses_that_archive(self):
        path = self.archive(SENATE_HOUSE)
        with self.assertRaises(InvalidArchive):
            validate_archive(path, self.source, self.settings)

    def test_one_governor_file_alone_is_refused(self):
        path = self.archive([*SENATE_HOUSE, "governor.txt"])
        with scope.earlier_snapshot():
            self.assertIs(mn.stored_source(path, self.source), self.source)
        with self.assertRaises(InvalidArchive):
            validate_archive(path, self.source, self.settings)

    def test_an_archive_missing_a_senate_file_is_refused_in_either_era(self):
        path = self.archive([n for n in SENATE_HOUSE if n != "house.txt"])
        with scope.earlier_snapshot(), self.assertRaises(InvalidArchive):
            validate_archive(path, mn.stored_source(path, self.source), self.settings)


class ContractTests(unittest.TestCase):
    def metadata(self, **report):
        return {
            "dataset": "election_results",
            "state": "MN",
            "release_id": 1,
            "election_date": "2026-11-03",
            "parser_report": report,
        }

    def test_an_era_without_the_governor_builds_the_races_it_has(self):
        every = sorted(state_adapter("MN").races)
        have = [race for race in every if race != "MN-ST-GOV"]
        built = build_variables(self.metadata(contests=have, absent_contests=["MN-ST-GOV"]))
        self.assertEqual(built["races"], have)

    def test_the_same_contests_without_saying_they_are_absent_are_refused(self):
        have = sorted(r for r in state_adapter("MN").races if r != "MN-ST-GOV")
        with self.assertRaises(ValueError):
            build_variables(self.metadata(contests=have))

    def test_absent_contests_do_not_stand_in_for_a_contest_that_is_missing(self):
        have = sorted(r for r in state_adapter("MN").races if r not in ("MN-ST-GOV", "MN-US-SEN-2"))
        with self.assertRaises(ValueError):
            build_variables(self.metadata(contests=have, absent_contests=["MN-ST-GOV"]))


class RosterTests(unittest.TestCase):
    """An earlier snapshot may lack a write-in candidate certified later, and nothing else."""

    def roster(self):
        return list(ROSTERS["NC"]["NC-US-HOU-02"]["candidates"])

    def test_the_reviewed_roster_has_a_registered_write_in(self):
        self.assertTrue(any(name.endswith("(Write-In)") for name in self.roster()))

    def test_a_live_snapshot_must_hold_every_reviewed_candidate(self):
        have = [n for n in self.roster() if not n.endswith("(Write-In)")]
        with self.assertRaises(ValueError):
            scope.verify_scope("NC", "NC-US-HOU-02", have)

    def test_an_earlier_snapshot_may_lack_the_registered_write_in(self):
        have = [n for n in self.roster() if not n.endswith("(Write-In)")]
        with scope.earlier_snapshot():
            scope.verify_scope("NC", "NC-US-HOU-02", have)

    def test_an_earlier_snapshot_may_not_lack_another_candidate(self):
        have = [n for n in self.roster() if not n.endswith("(Write-In)")][1:]
        with scope.earlier_snapshot(), self.assertRaises(ValueError):
            scope.verify_scope("NC", "NC-US-HOU-02", have)

    def test_an_earlier_snapshot_may_not_hold_an_unreviewed_candidate(self):
        with scope.earlier_snapshot(), self.assertRaises(ValueError):
            scope.verify_scope("NC", "NC-US-HOU-02", [*self.roster(), "Someone Else"])

    def test_the_mode_ends_with_the_block(self):
        with scope.earlier_snapshot():
            self.assertTrue(scope.earlier())
        self.assertFalse(scope.earlier())


if __name__ == "__main__":
    unittest.main()
