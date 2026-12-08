"""Original county captures, failed-source recovery, explicit coverage and safe publication."""

import copy
import csv
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from loading import copies, migrated, requires_database
from psycopg import errors

from election_pipeline import accuracy, publication
from election_pipeline.collect import FetchFailure, FetchResponse
from election_pipeline.collectors import county_files
from election_pipeline.dashboard.server import (
    STATIC,
    demo_payload,
    make_payload,
    with_county_feeds,
)
from election_pipeline.database import (
    connect,
    load_parsed,
)
from election_pipeline.manual import import_file
from election_pipeline.parsers import ms
from election_pipeline.parsing import parse_source
from election_pipeline.pipeline import collect_source
from election_pipeline.settings import load_config
from election_pipeline.storage import ArchiveStore, member_path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/mississippi/reports.zip"
EXPECTED = {
    "DESOTO": (28103, 24780, 1301),
    "HANCOCK": (4538, 11441, 753),
    "HINDS": (61793, 14702, 970),
    "LAUDERDALE": (10528, 10892, 454),
    "MADISON": (22712, 22364, 690),
    "MONROE": (5441, 7150, 174),
    "NESHOBA": (2825, 5099, 137),
    "PIKE": (7333, 5150, 197),
    "RANKIN": (18513, 31654, 1164),
    "WARREN": (8117, 6148, 378),
    "LAFAYETTE": (8383, 8265, 368),
    "LAMAR": (7481, 12914, 625),
    "SUNFLOWER": (5296, 1655, 79),
}


class MississippiTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings, sources = load_config(ROOT / "config")
        self.source = sources["ms_2026_general_all"]
        self.policy = ms.policy()
        self.counties = {c["key"]: c for c in self.policy["counties"]}
        with zipfile.ZipFile(FIXTURE) as archive:
            self.raw = {
                c["key"]: archive.read(c["member"]) if c["member"] in archive.namelist() else b""
                for c in self.policy["counties"]
                if c.get("url")
            }
        with zipfile.ZipFile(ROOT / "tests/fixtures/mississippi/expansion.zip") as archive:
            self.raw.update(
                {
                    c["key"]: archive.read(c["member"])
                    for c in self.policy["counties"]
                    if c["member"] in archive.namelist()
                }
            )
        self.store = ArchiveStore(self.root, self.source)

    def fetcher(self, failures=None, bodies=None, conditional=False):
        by_url = {c["url"]: c for c in self.policy["counties"] if c.get("url")}

        def fetch(source, limits, path, conditions, *, url):
            county = by_url[url]
            key = county["key"]
            self.assertLessEqual(limits.timeout_seconds, 12)
            self.assertLessEqual(limits.max_download_bytes, 8_000_000)
            if failures and key in failures:
                return FetchResponse(failures[key], {}, url)
            if conditional and conditions:
                return FetchResponse(304, {"etag": '"' + key + '"'}, url)
            raw = (bodies or {}).get(key, self.raw[key])
            path.write_bytes(raw)
            return FetchResponse(
                200, {"etag": '"' + key + '"'}, url, len(raw), hashlib.sha256(raw).hexdigest()
            )

        return fetch

    def collect(self, previous=None, **options):
        destination = self.store.temporary_download()
        with patch.object(county_files, "fetch_file", side_effect=self.fetcher(**options)):
            result = county_files.fetch_bundle(
                self.source,
                self.settings,
                destination,
                previous=previous,
                store=self.store,
            )
        path, _ = self.store.commit_download(destination, result.sha256)
        return path, result

    def parse(self, path):
        return parse_source(
            self.source,
            self.settings,
            self.root,
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        )

    def read(self, report, filename):
        with (Path(report["output_dir"]) / filename).open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def rewrite_bundle(self, path, change):
        with zipfile.ZipFile(path) as archive:
            members = {n: archive.read(n) for n in archive.namelist()}
        manifest = json.loads(members[self.source.primary_filename])
        if manifest["version"] == 3:
            # Inline the stored county reports so the mutated copy stands alone (version 2).
            for county in self.policy["counties"]:
                sha = manifest["counties"][county["key"]].get("raw_sha256")
                if sha and not members[county["member"]]:
                    members[county["member"]] = member_path(self.store.raw_dir, sha).read_bytes()
            manifest["version"] = 2
        change(members, manifest)
        members[self.source.primary_filename] = json.dumps(manifest).encode()
        target = self.root / "mutated.zip"
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, value in members.items():
                archive.writestr(name, value)
        return target

    def payload(self, report):
        rows = self.read(report, "county_results.csv")
        contests = self.read(report, "contest_results.csv")
        for row in rows + contests:
            row["total_votes"] = int(row["total_votes"])
        feeds = [
            {k: v or None for k, v in row.items()} for row in self.read(report, "county_feeds.csv")
        ]
        for row in feeds:
            for name in ("precincts_reporting", "precincts_total", "write_in_votes"):
                row[name] = int(row[name]) if row[name] is not None else None
        geo = json.loads((STATIC / "ms-map.json").read_text())
        return make_payload(
            geo,
            {"publication_id": "fixture", "status": "unofficial"},
            rows,
            contests,
            state="MS",
            county_feeds=feeds,
        ), feeds

    def test_rankin_report_without_its_affidavit_column_reads_the_same_totals(self):
        fixture = ROOT / "tests/fixtures/mississippi/rankin-2026-11-10.html"
        ledger = json.loads(fixture.with_suffix(".json").read_text())
        raw = fixture.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), ledger["sha256"])
        county = self.counties["RANKIN"]
        before = ms.read_county(self.raw["RANKIN"], county, self.policy)
        after = ms.read_county(raw, county, self.policy)
        self.assertEqual(after["counts"], before["counts"])
        self.assertEqual(after["affidavit_scope"], "column_not_present")
        self.assertNotIn("affidavit_scope", before)
        # Any other set of columns is still refused.
        renamed = raw.replace(b"Election Day Voting", b"Early Voting", 1)
        with self.assertRaisesRegex(ValueError, "unexpected vote-method columns"):
            ms.read_county(renamed, county, self.policy)
        broken = raw.replace(b"18,513", b"18,514", 1)
        with self.assertRaises(ValueError):
            ms.read_county(broken, county, self.policy)

    def test_a_scanned_county_posting_a_text_report_is_read_from_its_text(self):
        fixture = ROOT / "tests/fixtures/mississippi/madison-2026-11-11.pdf"
        ledger = json.loads(fixture.with_suffix(".json").read_text())
        raw = fixture.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), ledger["sha256"])
        county = self.counties["MADISON"]
        unreviewed = copy.deepcopy(self.policy)
        unreviewed["reviewed_scans"]["MADISON"].pop(ledger["sha256"], None)
        result = ms.read_county(raw, county, unreviewed)
        self.assertEqual(
            result["counts"], {"Scott Colom": 23258, "Cindy Hyde-Smith": 22787, "Ty Pinkins": 704}
        )
        self.assertEqual(
            (result["write_in_votes"], result["precincts_reporting"], result["precincts_total"]),
            (66, 46, 46),
        )
        self.assertEqual(result["report_generated_at"], "2026-11-11T09:50:00-06:00")
        # Its reviewed transcription agrees with its text.
        self.assertEqual(ms.read_county(raw, county, self.policy)["counts"], result["counts"])
        # A total that does not reconcile is refused, and a scan without text still
        # needs a reviewed transcription.
        text = ms.pdf_text(raw)
        with patch.object(ms, "pdf_text", return_value=text.replace("46,815", "46,816")):
            with self.assertRaisesRegex(ValueError, "does not reconcile"):
                ms.read_county(raw, county, unreviewed)
        with self.assertRaises(ms.ReviewRequired):
            ms.read_county(self.raw["MADISON"] + b"\n", county, unreviewed)

    def test_all_original_reports_have_exact_known_named_candidate_counts(self):
        with zipfile.ZipFile(FIXTURE) as archive:
            provenance = json.loads(archive.read("provenance.json"))
            for item in provenance["source_captures"]:
                self.assertEqual(
                    hashlib.sha256(archive.read(item["member"])).hexdigest(), item["sha256"]
                )
        for key, expected in EXPECTED.items():
            with self.subTest(county=key):
                result = ms.read_county(self.raw[key], self.counties[key], self.policy)
                self.assertEqual(tuple(result["counts"].values()), expected)
        self.assertIsNone(
            ms.read_county(self.raw["RANKIN"], self.counties["RANKIN"])["write_in_votes"]
        )
        self.assertEqual(
            ms.read_county(self.raw["WARREN"], self.counties["WARREN"])["write_in_label"],
            "Unadjudicated Write-In",
        )

    def test_windows_policy_line_endings_are_canonical_but_changed_counts_are_rejected(self):
        raw = (ROOT / "config/elections/2026-general/tables/ms-counties.json").read_bytes()
        windows = raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        with patch.object(ms.elections, "table", return_value=windows):
            self.assertEqual(ms.policy(), self.policy)
        # An edited table is a different contract: its fingerprint changes (so bundles written
        # under the old one read only if it is listed as compatible), and a damaged one is refused.
        fingerprint = ms.POLICY_SHA256
        with patch.object(ms.elections, "table", return_value=raw.replace(b"28103", b"28104")):
            self.assertNotEqual(ms.POLICY_SHA256, fingerprint)
        damaged = json.loads(raw)
        damaged["counties"].pop()
        with patch.object(ms.elections, "table", return_value=json.dumps(damaged).encode()):
            with self.assertRaisesRegex(ValueError, "Invalid Mississippi county"):
                ms.policy()

    def test_collection_parse_load_contract_and_replay_preserve_unknown_coverage(self):
        path, _ = self.collect()
        report = self.parse(path)
        self.assertEqual(report["outcome"], "parsed", report)
        self.assertEqual(
            (report["output_rows"], report["county_feed_rows"], report["counties_with_counts"]),
            (39, 82, 13),
        )
        self.assertFalse(report["coverage_complete"])
        # Mississippi publishes no statewide totals; they are summed from accepted counties.
        self.assertEqual(report["county_reconciliation"], "not_available")
        contests = {
            r["choice"]: int(r["total_votes"]) for r in self.read(report, "contest_results.csv")
        }
        self.assertEqual(
            contests, {"Scott Colom": 191063, "Cindy Hyde-Smith": 162214, "Ty Pinkins": 7290}
        )
        feeds = {r["county"]: r for r in self.read(report, "county_feeds.csv")}
        self.assertEqual(feeds["JACKSON"]["collection_status"], "not_collected")
        self.assertEqual(feeds["JACKSON"]["raw_sha256"], "")
        self.assertEqual(feeds["JACKSON"]["write_in_votes"], "")
        self.assertEqual(feeds["MONROE"]["absentee_scope"], "excluded")
        self.assertEqual(feeds["NESHOBA"]["precincts_total"], "")
        loaded = copies(self.source, self.settings, self.store, report["output_dir"], 99)
        values = loaded[("landing", "unit_status")]
        self.assertEqual(len(values), 82)
        self.assertEqual(values[0][:2], (99, 2))
        self.assertEqual(len(loaded[("landing", "results")]), 39)
        with patch.object(
            county_files, "fetch_file", side_effect=AssertionError("Replay made HTTP")
        ):
            self.assertEqual(self.parse(path)["outcome"], "already_parsed")

    def test_failed_county_does_not_stop_others_or_become_zero(self):
        path, _ = self.collect(failures={"HINDS": 403})
        report = self.parse(path)
        self.assertEqual(report["outcome"], "parsed", report)
        self.assertEqual(report["counties_with_counts"], 12)
        feeds = {r["county"]: r for r in self.read(report, "county_feeds.csv")}
        self.assertEqual(feeds["HINDS"]["collection_status"], "unavailable")
        self.assertNotIn("HINDS", {r["county"] for r in self.read(report, "county_results.csv")})

    def test_failure_retains_validated_bytes_and_original_success_timestamp(self):
        first, _ = self.collect()
        _, manifest, _ = ms.read_bundle(first, self.source)
        second, _ = self.collect(previous=first, failures={"HINDS": 403}, conditional=True)
        _, updated, _ = ms.read_bundle(second, self.source)
        old, new = manifest["counties"]["HINDS"], updated["counties"]["HINDS"]
        self.assertEqual(new["status"], "stale")
        self.assertEqual(new["raw_sha256"], old["raw_sha256"])
        self.assertEqual(new["last_success_at"], old["last_success_at"])
        self.assertEqual(updated["counties"]["PIKE"]["status"], "current")
        report = self.parse(second)
        self.assertEqual(report["counties_with_counts"], 13)
        self.assertIn("HINDS", report["county_feed_issues"])

    def test_changed_scan_is_quarantined_and_needs_review_while_other_counties_continue(self):
        first, _ = self.collect()
        modified = self.raw["MADISON"] + b"\n"
        second, _ = self.collect(previous=first, bodies={"MADISON": modified})
        _, manifest, _ = ms.read_bundle(second, self.source)
        record = manifest["counties"]["MADISON"]
        self.assertEqual(record["status"], "stale")
        self.assertTrue(record["issue"].startswith("ReviewRequired:"))
        self.assertEqual((self.root / record["quarantine_path"]).read_bytes(), modified)
        self.assertEqual(manifest["counties"]["RANKIN"]["status"], "current")
        feed = {r["county"]: r for r in self.read(self.parse(second), "county_feeds.csv")}
        self.assertEqual(feed["MADISON"]["issue"], "review_required")

    def test_http_200_challenge_cannot_replace_the_accepted_county(self):
        first, _ = self.collect()
        second, _ = self.collect(
            previous=first,
            bodies={"RANKIN": b"<title>Captcha</title>Enable JavaScript and cookies"},
        )
        _, manifest, _ = ms.read_bundle(second, self.source)
        self.assertEqual(manifest["counties"]["RANKIN"]["status"], "stale")

    def test_all_unavailable_without_a_prior_snapshot_is_an_explicit_failure(self):
        with self.assertRaisesRegex(FetchFailure, "No validated county reports"):
            self.collect(failures=dict.fromkeys(EXPECTED, 403))

    def test_wrong_election_county_duplicate_extra_choice_and_total_mismatch_are_rejected(self):
        text = ms.pdf_text(self.raw["DESOTO"])
        cases = [
            text.replace("November 3, 2026", "November 3, 2024"),
            text.replace("Desoto County", "Unrelated County"),
            text.replace(
                "D Scott Colom 28,103 51.80%", "D Scott Colom 28,103 51.80%\nD Scott Colom 0 0.00%"
            ),
            text.replace("Write-In Totals 68", "D Extra Candidate 0 0.00%\nWrite-In Totals 68"),
            text.replace("R Cindy Hyde-Smith", "D Cindy Hyde-Smith"),
            text.replace("Ty Pinkins 1,301", "Ty Pinkins -1"),
        ]
        for index, mutated in enumerate(cases):
            with (
                self.subTest(case=index),
                patch.object(ms, "pdf_text", return_value=mutated),
                self.assertRaises(ValueError),
            ):
                ms.read_county(self.raw["DESOTO"], self.counties["DESOTO"])
        text = ms.pdf_text(self.raw["PIKE"]).replace(
            "Total Votes Cast 12,684", "Total Votes Cast 12,685"
        )
        with (
            patch.object(ms, "pdf_text", return_value=text),
            self.assertRaisesRegex(ValueError, "reconcile"),
        ):
            ms.read_county(self.raw["PIKE"], self.counties["PIKE"])

    def test_manifest_missing_county_corrupt_hash_and_fake_unavailable_are_rejected(self):
        path, _ = self.collect()
        changes = [
            lambda m, d: d["counties"].pop("JACKSON"),
            lambda m, d: d["counties"]["HINDS"].update(raw_sha256="0" * 64),
            lambda m, d: d["counties"]["HINDS"].update(
                status="unavailable", raw_sha256=None, last_success_at=None
            ),
            lambda m, d: d.update(election_date="2024-11-05"),
        ]
        for change in changes:
            with self.assertRaises(ValueError):
                ms.read_bundle(self.rewrite_bundle(path, change), self.source)

    def test_outer_collection_dispatch_uses_county_backend_and_force_bypasses_conditions(self):
        seen = []

        def fetch(*args, **kwargs):
            seen.append(args[3])
            return self.fetcher()(*args, **kwargs)

        with patch.object(county_files, "fetch_file", side_effect=fetch):
            one = collect_source(self.source, self.settings, self.root, force_download=True)
            two = collect_source(self.source, self.settings, self.root, force_download=True)
        self.assertEqual(one["outcome"], "downloaded", one)
        self.assertEqual(two["outcome"], "downloaded", two)
        self.assertTrue(all(not conditions for conditions in seen))
        self.assertEqual(self.parse(self.store.archive_path(two["sha256"]))["outcome"], "parsed")

    def test_dashboard_coverage_age_and_unknowns_do_not_turn_into_statewide_totals(self):
        path, _ = self.collect()
        payload, feeds = self.payload(self.parse(path))
        self.assertEqual(payload["county_collection"]["with_results"], 13)
        self.assertFalse(payload["county_collection"]["complete"])
        self.assertEqual(payload["county_feeds"]["JACKSON"]["collection_status"], "not_collected")
        self.assertNotIn("JACKSON", payload["races"]["MS-US-SEN-2"]["counties"])
        now = max(
            ms.stamp(r["last_success_at"]) for r in feeds if r["last_success_at"]
        ) + timedelta(minutes=61)
        aged = with_county_feeds(
            payload, json.loads((STATIC / "ms-map.json").read_text()), feeds, now=now
        )
        self.assertEqual(aged["county_collection"]["stale"], 13)
        self.assertEqual(aged["races"], payload["races"])
        with self.assertRaises(ValueError):
            with_county_feeds(payload, json.loads((STATIC / "ms-map.json").read_text()), feeds[:-1])

    def test_publication_targets_and_map(self):
        targets = publication.targets({"state": "MS", "dataset": "election_results"})
        self.assertEqual(
            {t[2] for t in targets},
            {
                ("serving", "county_results"),
                ("serving", "contest_results"),
                ("serving", "unit_status"),
            },
        )
        geo = json.loads((STATIC / "ms-map.json").read_text())
        self.assertEqual((len(geo["counties"]), len(geo["districts"])), (82, 4))
        self.assertEqual(
            {c["fips"] for c in geo["counties"]}, {c["fips"] for c in self.policy["counties"]}
        )
        self.assertEqual(demo_payload(geo, "MS")["county_collection"]["not_collected"], 69)

    def test_partial_reference_cannot_claim_statewide_independent_agreement(self):
        conn = MagicMock()
        conn.__enter__.return_value = conn
        conn.execute.return_value.fetchone.side_effect = [
            {"state": "MS", "dataset": "election_results"},
            {"n": 10, "units": 82},
        ]
        reference = self.root / "reference.csv"
        reference.write_text("election_date,contest_id,choice,total_votes\n")
        with (
            patch.object(accuracy, "connect", return_value=conn),
            self.assertRaisesRegex(ValueError, "Partial county"),
        ):
            accuracy.compare_publication(
                {},
                "11111111-1111-1111-1111-111111111111",
                reference,
                evidence_dir=self.root / "accuracy",
                reference_url=self.source.url,
                observed_at="2026-11-05T12:00:00+00:00",
                same_reporting_cutoff=True,
            )

    def test_reader_pins_votes_and_county_provenance_then_reuses_the_same_publication(self):
        from election_pipeline.dashboard.server import PublishedResults

        path, _ = self.collect()
        report = self.parse(path)
        _, feeds = self.payload(report)
        counties, contests = (
            self.read(report, "county_results.csv"),
            self.read(report, "contest_results.csv"),
        )
        for row in counties + contests:
            row["total_votes"] = int(row["total_votes"])
        metadata = {"publication_id": "ms-frozen", "release_id": 1, "status": "unofficial"}
        conn = MagicMock()
        conn.__enter__.return_value = conn
        role = {"rolsuper": False, "rolcreatedb": False, "rolcreaterole": False}
        # Per read: transaction, role, metadata, feed health (read every time, it is
        # refreshed in place), then on a new publication only, counties and contests.
        responses = [MagicMock() for _ in range(10)]
        responses[1].fetchone.return_value = responses[7].fetchone.return_value = role
        responses[2].fetchone.return_value = responses[8].fetchone.return_value = metadata
        responses[3].fetchall.return_value = responses[9].fetchall.return_value = feeds
        responses[4].fetchall.return_value = counties
        responses[5].fetchall.return_value = contests
        conn.execute.side_effect = responses
        geo = json.loads((STATIC / "ms-map.json").read_text())
        provider = PublishedResults({}, geo, self.source.source_id, state="MS")
        provider.TTL_SECONDS = 0  # exercise the per-publication cache, not the short reuse
        with patch("election_pipeline.dashboard.server.psycopg.connect", return_value=conn):
            first, second = provider(), provider()
        self.assertEqual(first["races"], second["races"])
        self.assertEqual(first["county_collection"]["with_results"], 13)
        for call in conn.execute.call_args_list[3:6]:
            self.assertEqual(call.args[1], ("ms-frozen",))
        self.assertEqual(len(conn.execute.call_args_list), 10)


@requires_database
class MississippiDatabaseTests(unittest.TestCase):
    def test_load_publish_reader_provenance_and_failed_validation_keep_live_publication(self):
        db = migrated()
        with connect(db) as conn:
            conn.execute("TRUNCATE ops.sources CASCADE")
        fixture = MississippiTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        path, _ = fixture.collect()
        report = fixture.parse(path)
        loaded = load_parsed(
            fixture.source, fixture.settings, fixture.root, Path(report["output_dir"]), db
        )
        self.assertEqual(loaded["outcome"], "succeeded", loaded)
        prepared = publication.prepare(ROOT, db, loaded["release_id"], "unofficial")
        published = publication.publish_prepared(ROOT, db, prepared["candidate_id"])
        self.assertEqual(published["outcome"], "published", published)
        with connect(db) as conn:
            self.assertEqual(
                conn.execute("SELECT count(*) AS n FROM serving.unit_status").fetchone()["n"], 82
            )
            self.assertEqual(
                conn.execute(
                    "SELECT count(*) AS n FROM serving.county_results WHERE state='MS'"
                ).fetchone()["n"],
                39,
            )
            conn.execute("SET ROLE election_dashboard")
            conn.execute("SELECT * FROM serving.unit_status").fetchall()
            # The loaded tables are not the dashboard's to read.
            with self.assertRaises(errors.InsufficientPrivilege), conn.transaction():
                conn.execute("SELECT count(*) FROM landing.unit_status")
            self.assertFalse(
                conn.execute(
                    "SELECT has_table_privilege(current_user,'serving.unit_status','UPDATE') AS ok"
                ).fetchone()["ok"]
            )
            conn.execute("RESET ROLE")
            # A county losing a candidate's count no longer matches its accepted report.
            conn.execute(
                "DELETE FROM landing.results WHERE release_id=%s AND county='HINDS' "
                "AND choice='Scott Colom'",
                (loaded["release_id"],),
            )
        with self.assertRaisesRegex(ValueError, "dbt build failed"):
            publication.prepare(ROOT, db, loaded["release_id"], "unofficial")
        with connect(db) as conn:
            current = conn.execute(
                "SELECT publication_id FROM serving.current_publications WHERE source_id=%s",
                (fixture.source.source_id,),
            ).fetchone()
            self.assertEqual(str(current["publication_id"]), published["publication_id"])

        # Another collection with the same county reports: new feed health, same votes.
        # The live publication keeps its tables and gets the new health in place.
        path, again = fixture.collect(previous=path)
        self.assertNotEqual(again.sha256, report["identity"]["raw_sha256"])
        health = fixture.parse(path)
        self.assertEqual(health["outcome"], "parsed", health)
        same = {k: v for k, v in health["output_sha256"].items() if k != "county_feeds.csv"}
        self.assertEqual(
            same, {k: v for k, v in report["output_sha256"].items() if k != "county_feeds.csv"}
        )
        self.assertNotEqual(
            health["output_sha256"]["county_feeds.csv"], report["output_sha256"]["county_feeds.csv"]
        )
        loaded = load_parsed(
            fixture.source, fixture.settings, fixture.root, Path(health["output_dir"]), db
        )
        kept = publication.publish(ROOT, db, loaded["release_id"], "unofficial", skip_current=True)
        self.assertEqual(kept["outcome"], "already_current", kept)
        self.assertTrue(kept["county_feeds_refreshed"])
        self.assertEqual(kept["publication_id"], published["publication_id"])
        checked = {
            r["county"]: r["last_attempt_at"] for r in fixture.read(health, "county_feeds.csv")
        }
        with connect(db) as conn:
            self.assertEqual(
                conn.execute("SELECT count(*) AS n FROM serving.publications").fetchone()["n"], 1
            )
            rows = conn.execute(
                "SELECT county, last_attempt_at FROM serving.unit_status "
                "WHERE publication_id=%s AND last_attempt_at IS NOT NULL",
                (published["publication_id"],),
            ).fetchall()
            self.assertTrue(rows)
            for row in rows:
                self.assertEqual(
                    row["last_attempt_at"], datetime.fromisoformat(checked[row["county"]])
                )

        # Capacity check only: the 69 additions are explicitly synthetic test reviews.
        from test_county_scaling import all_imports

        target = fixture.store.temporary_download()
        fetched = county_files.fetch_bundle(
            fixture.source,
            fixture.settings,
            target,
            previous=path,
            imports=all_imports(fixture),
            offline=True,
        )
        complete, _ = fixture.store.commit_download(target, fetched.sha256)
        scaled = fixture.parse(complete)
        loaded = load_parsed(
            fixture.source, fixture.settings, fixture.root, Path(scaled["output_dir"]), db
        )
        self.assertEqual(loaded["outcome"], "succeeded", loaded)
        prepared = publication.prepare(ROOT, db, loaded["release_id"], "unofficial")
        published = publication.publish_prepared(ROOT, db, prepared["candidate_id"])
        self.assertEqual(published["outcome"], "published", published)
        with connect(db) as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT count(*) AS n FROM serving.county_results WHERE publication_id=%s",
                    (published["publication_id"],),
                ).fetchone()["n"],
                246,
            )
            self.assertEqual(
                conn.execute(
                    "SELECT count(*) AS n FROM serving.unit_status "
                    "WHERE publication_id=%s AND issue='manual_snapshot'",
                    (published["publication_id"],),
                ).fetchone()["n"],
                69,
            )


class RecapTests(unittest.TestCase):
    """The certified recap sheet, in its 2024 layout, as the complete statewide result."""

    PARTIES = {
        "Scott Colom": "Democrat",
        "Cindy Hyde-Smith": "Republican",
        "Ty Pinkins": "Independent",
    }

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings, sources = load_config(ROOT / "config")
        self.source = sources["ms_2026_general_all"]
        self.counties = [c["name"] for c in ms.policy()["counties"]]
        self.rows = [
            [county, ms.RECAP_OFFICE, name, party, str(100 + 7 * number + position)]
            for number, county in enumerate(self.counties)
            for position, (name, party) in enumerate(self.PARTIES.items())
        ]

    def recap(self, rows, header=ms.RECAP_HEADER):
        totals = {}
        for row in rows:
            if row[1] == ms.RECAP_OFFICE and row[4].isdigit():
                totals[row[2]] = totals.get(row[2], 0) + int(row[4])
        lines = [header, ["Adams", "United States-House", "Someone Else", "Libertarian", "5", "9"]]
        lines += [[*row, str(totals.get(row[2], 0))] if len(row) == 5 else row for row in rows]
        stream = io.StringIO(newline="")
        csv.writer(stream, quoting=csv.QUOTE_ALL).writerows(lines)
        path = self.root / "2026ElectionRecapSheets.csv"
        # As in 2024, a candidate's name can carry a trailing space.
        path.write_bytes(stream.getvalue().replace("Ty Pinkins", "Ty Pinkins ").encode())
        return path

    def imported(self, rows, **options):
        path = self.recap(rows, **options)
        receipt = import_file(
            self.source,
            self.settings,
            self.root,
            path,
            "2026-11-10T18:00:05+00:00",
            hashlib.sha256(path.read_bytes()).hexdigest(),
            certified=ms.RECAP,
        )
        return parse_source(self.source, self.settings, self.root, sha256=receipt["sha256"])

    def read(self, report, filename):
        with (Path(report["output_dir"]) / filename).open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_the_recap_is_every_county_and_its_statewide_total(self):
        report = self.imported(self.rows)
        self.assertEqual(report["outcome"], "parsed", report)
        self.assertEqual(report["certified_format"], "ms_recap")
        self.assertEqual(report["contest_total_reconciliation"], "passed")
        self.assertTrue(report["coverage_complete"])
        counties = self.read(report, "county_results.csv")
        self.assertEqual(len(counties), 82 * 3)
        contests = {
            r["choice"]: int(r["total_votes"]) for r in self.read(report, "contest_results.csv")
        }
        self.assertEqual(
            contests["Ty Pinkins"], sum(int(r[4]) for r in self.rows if r[2] == "Ty Pinkins")
        )
        feeds = self.read(report, "county_feeds.csv")
        self.assertEqual({f["collection_status"] for f in feeds}, {"current"})
        self.assertEqual({f["last_success_at"] for f in feeds}, {"2026-11-10T18:00:04+00:00"})
        self.assertEqual(len({f["county"] for f in feeds}), 82)
        self.assertEqual({f["absentee_scope"] for f in feeds}, {"included"})

    def test_a_recap_that_disagrees_or_leaves_anything_out_is_refused(self):
        def off_by_one(rows):
            rows[0] = [*rows[0][:4], str(int(rows[0][4]) + 1), "1"]

        def missing_county(rows):
            rows[:] = [r for r in rows if r[0] != "Pearl River"]

        def write_in(rows):
            rows.append(["Adams", ms.RECAP_OFFICE, "Write-in", "", "3"])

        def wrong_party(rows):
            rows[1][3] = "Democrat"

        def duplicate(rows):
            rows.append(list(rows[0]))

        def unknown_county(rows):
            rows[0][0] = "Atlantis"

        changes = (off_by_one, missing_county, write_in, wrong_party, duplicate, unknown_county)
        for change in changes:
            rows = [list(r) for r in self.rows]
            change(rows)
            with self.subTest(change.__name__), self.assertRaisesRegex(ValueError, "rejected"):
                self.imported(rows)
        with self.assertRaisesRegex(ValueError, "rejected"):
            self.imported(self.rows, header=["County", "Office", "Candidate", "Votes"])

    def test_each_refused_recap_is_refused_for_its_own_reason(self):
        def totals(rows, extra=0):
            sums = {}
            for row in rows:
                sums[row[2]] = sums.get(row[2], 0) + int(row[4])
            return [[*row, str(sums[row[2]] + extra * (row[2] == "Ty Pinkins"))] for row in rows]

        def two_state_totals(rows):
            rows[0] = [*rows[0][:4], str(int(rows[0][4]) + 1), "1"]

        def missing_county(rows):
            rows[:] = [r for r in rows if r[0] != "Pearl River"]

        def write_in(rows):
            rows.append(["Adams", ms.RECAP_OFFICE, "Write-in", "", "3"])

        def duplicate(rows):
            rows.append(list(rows[0]))

        def wrong_party(rows):
            rows[1][3] = "Democrat"

        cases = (
            (two_state_totals, "more than one state total"),
            (missing_county, "lacks a county or candidate"),
            (write_in, "unexpected county or candidate"),
            (duplicate, "duplicate county and candidate"),
            (wrong_party, "unexpected county or candidate"),
        )
        for change, reason in cases:
            rows = [list(r) for r in self.rows]
            change(rows)
            with self.subTest(reason), self.assertRaisesRegex(ValueError, reason):
                self.imported(rows)
        # Every row agrees on the state's total, but the counties do not add up to it.
        with self.assertRaisesRegex(ValueError, "counties do not add up"):
            self.imported(totals([list(r) for r in self.rows], extra=1))
        with self.assertRaisesRegex(ValueError, "Unexpected Mississippi recap header"):
            self.imported(self.rows, header=["County", "Office", "Candidate", "Votes"])

    def test_a_certified_recap_is_shown_as_a_complete_result(self):
        report = self.imported(self.rows)
        rows = self.read(report, "county_results.csv")
        contests = self.read(report, "contest_results.csv")
        for row in rows + contests:
            row["total_votes"] = int(row["total_votes"])
        geo = json.loads((STATIC / "ms-map.json").read_text())
        certified = {
            "publication_id": "certified",
            "status": "official",
            "attestation": {"mode": "certified_file"},
        }
        payload = make_payload(geo, certified, rows, contests, state="MS")
        self.assertEqual(payload["vote_basis"], "reported_votes")
        self.assertNotIn("county_collection", payload)
        self.assertEqual(len(payload["races"]["MS-US-SEN-2"]["counties"]), 82)
        # A county feed's publication still needs its collection register.
        with self.assertRaisesRegex(ValueError, "provenance"):
            make_payload(geo, {**certified, "attestation": None}, rows, contests, state="MS")


if __name__ == "__main__":
    unittest.main()
