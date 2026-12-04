"""Minnesota archives from before the governor's race are checked as that era's bundle."""

import tempfile
import unittest
import zipfile
from pathlib import Path

from election_pipeline.checks import InvalidArchive, validate_archive
from election_pipeline.parsers import mn
from election_pipeline.paths import repo_root
from election_pipeline.settings import load_config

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
        era = mn.stored_source(path, self.source)
        self.assertEqual(set(era.expected_members), set(SENATE_HOUSE))
        self.assertFalse({"governor.txt", "governor-precinct.txt"} & {n for n, _ in era.files})
        validate_archive(path, era, self.settings)

    def test_the_current_definition_still_refuses_that_archive(self):
        path = self.archive(SENATE_HOUSE)
        with self.assertRaises(InvalidArchive):
            validate_archive(path, self.source, self.settings)

    def test_one_governor_file_alone_is_refused(self):
        path = self.archive([*SENATE_HOUSE, "governor.txt"])
        self.assertIs(mn.stored_source(path, self.source), self.source)
        with self.assertRaises(InvalidArchive):
            validate_archive(path, self.source, self.settings)

    def test_an_archive_missing_a_senate_file_is_refused_in_either_era(self):
        path = self.archive([n for n in SENATE_HOUSE if n != "house.txt"])
        with self.assertRaises(InvalidArchive):
            validate_archive(path, mn.stored_source(path, self.source), self.settings)


if __name__ == "__main__":
    unittest.main()
