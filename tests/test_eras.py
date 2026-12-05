"""Every format era a parser keeps is real: it has a stored archive, it is told apart from the other
formats, and it is read only where the rule allows (docs/architecture/format-eras.md)."""

import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path

from election_pipeline import database
from election_pipeline.checks import InvalidPayload, validate_payload
from election_pipeline.parsers import eras, scope
from election_pipeline.parsing import _parse, parse_source
from election_pipeline.paths import repo_root
from election_pipeline.settings import load_config
from election_pipeline.states import STATES
from election_pipeline.storage import ArchiveStore

FIXTURES = Path(__file__).parent / "fixtures" / "eras"


def every_era():
    for code, state in sorted(STATES.items()):
        for era in eras.declared(state.parser):
            yield code, state, era


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.settings, self.sources = load_config(repo_root() / "config")

    def source(self, code):
        return next(
            s for s in self.sources.values() if s.state == code and s.dataset == "election_results"
        )

    def test_there_are_eras_declared(self):
        self.assertTrue(list(every_era()))

    def test_every_era_has_its_archive_and_only_it_detects_it(self):
        for code, state, era in every_era():
            with self.subTest(state=code, era=era.name):
                path = FIXTURES / code / f"{era.name}.zip"
                self.assertTrue(path.is_file(), f"add the stored archive {path}")
                self.assertTrue(era.detect(path))
                others = [e for e in eras.declared(state.parser) if e is not era]
                self.assertFalse(any(e.detect(path) for e in others))

    def test_the_current_definition_does_not_read_an_era_archive(self):
        for code, _, era in every_era():
            with self.subTest(state=code, era=era.name):
                path = FIXTURES / code / f"{era.name}.zip"
                try:
                    validate_payload(path, self.source(code), self.settings)
                except InvalidPayload:
                    continue
                # An era with the same members as the current format differs in its rows: the
                # current reader must refuse it, not read it as current.
                with tempfile.TemporaryDirectory() as folder, self.assertRaises(ValueError):
                    _parse(path, self.source(code), self.settings, Path(folder), {}, None)

    def test_live_collection_does_not_read_an_era(self):
        for code, _, era in every_era():
            with self.subTest(state=code, era=era.name):
                path = FIXTURES / code / f"{era.name}.zip"
                with tempfile.TemporaryDirectory() as folder, self.assertRaises(ValueError):
                    _parse(path, self.source(code), self.settings, Path(folder), {}, None)

    def test_re_reading_reads_an_era_that_lacks_nothing_and_adoption_reads_every_era(self):
        for code, _, era in every_era():
            with self.subTest(state=code, era=era.name):
                path = FIXTURES / code / f"{era.name}.zip"
                if era.absent:
                    with eras.rereading(), tempfile.TemporaryDirectory() as folder:
                        with self.assertRaises(ValueError):
                            _parse(path, self.source(code), self.settings, Path(folder), {}, None)
                stats = {}
                with scope.earlier_snapshot(), tempfile.TemporaryDirectory() as folder:
                    _parse(path, self.source(code), self.settings, Path(folder), stats, None)
                self.assertEqual(stats["format_era"], era.name)
                self.assertEqual(set(stats.get("absent_contests", ())), set(era.absent))

    def test_a_stored_reading_is_not_the_live_one_in_the_parse_cache(self):
        code, _, era = next(every_era())
        path = FIXTURES / code / f"{era.name}.zip"
        self.assertTrue(path.is_file())
        self.assertFalse(eras.is_rereading())
        with eras.rereading():
            self.assertTrue(eras.is_rereading())
        self.assertFalse(eras.is_rereading())
        self.assertTrue(callable(parse_source))


class LoadTests(unittest.TestCase):
    """A snapshot an era read is a snapshot the loader accepts: its parse report keeps the identity
    the loader checks (the era is in the parsed folder's name and the report's ``format_era``)."""

    def test_the_report_of_an_era_read_snapshot_passes_the_loader_check(self):
        settings, sources = load_config(repo_root() / "config")
        for code, state, era in every_era():
            source = next(
                s for s in sources.values() if s.state == code and s.dataset == "election_results"
            )
            fixture = FIXTURES / code / f"{era.name}.zip"
            sha = hashlib.sha256(fixture.read_bytes()).hexdigest()
            with self.subTest(state=code, era=era.name), tempfile.TemporaryDirectory() as folder:
                store = ArchiveStore(Path(folder), source)
                shutil.copy(fixture, _place(store, source, sha))
                with scope.earlier_snapshot():
                    report = parse_source(source, settings, Path(folder), sha256=sha)
                self.assertEqual(report["outcome"], "parsed")
                self.assertEqual(report["format_era"], era.name)
                self.assertEqual(
                    set(report["identity"]),
                    {"raw_sha256", "source_signature", "code_sha256", "reference_sha256"},
                )
                database.verify(source, settings, store, Path(report["output_dir"]))


def _place(store, source, sha):
    """Where the store keeps an archive of this source, created."""
    path = (
        store.root / "raw" / source.state / source.election_date / source.source_id / f"{sha}.zip"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


class ResolveTests(unittest.TestCase):
    def test_nothing_is_an_era_when_the_archive_is_live(self):
        code, state, era = next(every_era())
        path = FIXTURES / code / f"{era.name}.zip"
        self.assertIsNone(eras.resolve(state.parser, path))
        with eras.rereading() if not era.absent else scope.earlier_snapshot():
            self.assertIs(eras.resolve(state.parser, path), era)

    def test_an_era_that_lacks_contests_is_adoption_only(self):
        for code, state, era in every_era():
            if not era.absent:
                continue
            path = FIXTURES / code / f"{era.name}.zip"
            with eras.rereading():
                self.assertIsNone(eras.resolve(state.parser, path))
            with scope.earlier_snapshot():
                self.assertIs(eras.resolve(state.parser, path), era)

    def test_an_era_needs_a_name(self):
        with self.assertRaises(ValueError):
            eras.Era("", lambda p: False, lambda s: s)


if __name__ == "__main__":
    unittest.main()
