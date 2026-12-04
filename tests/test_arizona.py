"""Arizona's Enhanced Voting results export and its election status, collected as one bundle.

The export fixture is the export of November 18, 2026 (created 15:42:07 UTC) with every
ballot option's precinct detail removed, which the parser does not read; the status fixture
is the service's election document, reduced to what the parser reads, with its dates moved
to that export's (``tests/fixtures/arizona/provenance.json``).
"""

import csv
import gzip
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from election_pipeline.parsing import parse_source
from election_pipeline.settings import load_config
from election_pipeline.storage import ArchiveStore

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/arizona"
FIXTURE = FIXTURES / "export_without_precincts.json.gz"
STATUS = FIXTURES / "election_status.json.gz"
METHODS = ("early_ballot", "early_ars_16_579", "late_early", "election_day", "provisional")
EXPECTED = {
    "AZ-ST-GOV": {
        "Katie Hobbs / John Giles": 1434824,
        "Andy Biggs / Sine Kerr": 1094393,
        "Risa Lombardo / Lisa Castillo": 24644,
        "Teri Ann Hourihan / Angela Harrolle Mohan": 23520,
        "Alice Novoa": 18,
        "Gertritrude Gonzalez": 11,
        "Write-in": 1737,
    },
    "AZ-US-HOU-06": {
        "JoAnna Mendoza": 190058,
        "Juan Ciscomani": 160972,
        "Jereme Lance Peters": 4514,
        "Gary Swing": 3264,
        "Michael Dorland": 90,
        "Write-in": 326,
    },
}


class ArizonaTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings, sources = load_config(ROOT / "config")
        self.source = sources["az_2026_general"]
        self.raw = gzip.decompress(FIXTURE.read_bytes())
        self.status = gzip.decompress(STATUS.read_bytes())

    def collected(self, raw=None, status="fixture"):
        """Parse the bundle a collection archives: the export and, unless ``status`` is None,
        the election's status (the fixture's, or the bytes given)."""
        members = {"results.json": self.raw if raw is None else raw}
        if status is not None:
            members["election.json"] = self.status if status == "fixture" else status
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, value in members.items():
                archive.writestr(name, value)
        digest = hashlib.sha256(out.getvalue()).hexdigest()
        target = ArchiveStore(self.root, self.source).archive_path(digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(out.getvalue())
        return parse_source(self.source, self.settings, self.root, sha256=digest)

    def status_with(self, **election):
        document = json.loads(self.status)
        document["election"].update(election)
        return json.dumps(document).encode()

    def refused(self, report, reason):
        self.assertEqual(report["outcome"], "validation_failed", report)
        self.assertIn(reason, report["error"])

    def read(self, report, filename):
        with (Path(report["output_dir"]) / filename).open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_the_export_parses_to_reconciled_county_results(self):
        report = self.collected()
        self.assertEqual(report["outcome"], "parsed", report)
        self.assertEqual(report["source_generated_at"], "2026-11-18T15:42:07.717016+00:00")
        self.assertEqual(report["county_reconciliation"], "passed")
        statewide = {}
        for found in self.read(report, "contest_results.csv"):
            statewide.setdefault(found["contest_id"], {})[found["choice"]] = int(
                found["total_votes"]
            )
        self.assertEqual(
            set(statewide), {"AZ-ST-GOV", *(f"AZ-US-HOU-{n:02}" for n in range(1, 10))}
        )
        for race, expected in EXPECTED.items():
            self.assertEqual(statewide[race], expected)
        counties = {r["county"] for r in self.read(report, "county_results.csv")}
        self.assertEqual(len(counties), 15)
        self.assertIn("Santa Cruz", counties)

    def test_each_count_is_stored_by_arizonas_five_vote_groups(self):
        report = self.collected()
        rows = self.read(report, "results.csv")
        hobbs = next(
            r for r in rows if r["choice"] == "Katie Hobbs / John Giles" and not r["county"]
        )
        self.assertEqual(
            {m: int(hobbs[m]) for m in METHODS},
            {
                "early_ballot": 1209806,
                "early_ars_16_579": 23436,
                "late_early": 17901,
                "election_day": 180201,
                "provisional": 3480,
            },
        )
        for found in rows:
            self.assertEqual(sum(int(found[m]) for m in METHODS), int(found["total_votes"]))

    def test_vote_groups_that_do_not_add_up_are_refused(self):
        for change in ("count", "county", "name"):
            data = json.loads(self.raw)
            items = data["localResults"][0] if change == "county" else data["results"]
            governor = next(
                b for b in items["ballotItems"] if b["name"] == "Governor and Lieutenant Governor"
            )
            group = governor["ballotOptions"][0]["groupResults"][0]
            if change == "name":
                group["groupName"] = "Early Mail"
            else:
                # Moved between groups: the candidate's count still adds up, the county's
                # group no longer matches statewide (or the statewide group its counties).
                group["voteCount"] += 1
                governor["ballotOptions"][0]["groupResults"][1]["voteCount"] -= 1
            with self.subTest(change):
                report = self.collected(json.dumps(data).encode())
                self.assertEqual(report["outcome"], "validation_failed", report)

    def test_a_county_that_does_not_add_up_is_refused(self):
        data = json.loads(self.raw)
        county = data["localResults"][0]
        governor = next(
            b for b in county["ballotItems"] if b["name"] == "Governor and Lieutenant Governor"
        )
        governor["ballotOptions"][0]["voteCount"] += 1
        report = self.collected(json.dumps(data).encode())
        self.refused(report, "add up")

    def test_another_election_is_refused(self):
        data = json.loads(self.raw)
        data["electionDate"] = "2024-11-05"
        self.refused(self.collected(json.dumps(data).encode()), "another election")

    def test_the_status_says_whether_the_results_are_official(self):
        # The export has no flag; the election's status, from the same service, does.
        unofficial = self.collected()
        self.assertEqual(unofficial["official_status"], "unofficial", unofficial)
        official = self.collected(status=self.status_with(isOfficialResults=True))
        self.assertEqual(official["outcome"], "parsed", official)
        self.assertEqual(official["official_status"], "official")
        # The votes are the same either way; only the status differs.
        self.assertEqual(
            self.read(official, "contest_results.csv"),
            self.read(unofficial, "contest_results.csv"),
        )

    def test_a_snapshot_without_the_status_is_refused_like_any_bundle_missing_a_member(self):
        # An archive made before the status file was collected cannot be replayed: the release
        # that adds the file ships with the source named as moved (docs/deployment.md).
        self.refused(self.collected(status=None), "missing an expected file member")

    def test_a_status_that_is_not_this_elections_or_not_this_publishs_is_refused(self):
        cases = (
            (self.status_with(isOfficialResults="true"), "whether results are official"),
            (self.status_with(isOfficialResults=None), "whether results are official"),
            (self.status_with(electionDate="2024-11-05"), "another election"),
            # Published a day after the export: the state published between the two requests.
            (self.status_with(publishDate="2026-11-19T15:41:46.9157592Z"), "different publishes"),
            (self.status_with(publishDate="2026-11-18T15:41:46"), "different publishes"),
            (b"[]", "unreadable"),
        )
        for status, reason in cases:
            with self.subTest(reason):
                self.refused(self.collected(status=status), reason)
        document = json.loads(self.status)
        document["jurisdiction"]["shortName"] = "Nevada"
        self.refused(self.collected(status=json.dumps(document).encode()), "another election")

    def test_the_status_is_part_of_the_bundle_the_source_collects(self):
        self.assertEqual(self.source.expected_members, ("results.json", "election.json"))
        self.assertEqual([name for name, _ in self.source.files], ["election.json"])
        # Collected first, then the export, as every bundle is.
        self.assertIn("/results/public/api/elections/Arizona/", self.source.files[0][1])
        self.assertIn("/cdn/results/Arizona/", self.source.url)


if __name__ == "__main__":
    unittest.main()
