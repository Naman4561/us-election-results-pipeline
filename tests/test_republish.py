"""Publishing a live publication again when older code made it (election_pipeline.republish)."""

import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from election_pipeline import republish

SOURCE = SimpleNamespace(source_id="ak_2026_general", state="AK")
ATTESTED = {
    "mode": "approved_snapshot",
    "evidence_url": "https://example.test/certified",
    "certified_on": "2026-11-20",
    "attested_by": "Reviewer",
    "attested_at": "2026-11-21T10:00:00+00:00",
}


def publication(**changes):
    return {
        "publication_id": "11111111-1111-1111-1111-111111111111",
        "release_id": 7,
        "raw_sha256": "a" * 64,
        "status": "official",
        "transform_sha256": "t" * 64,
        "attestation": ATTESTED,
        **changes,
    }


@contextmanager
def connected(*_):
    yield object()


class RepublishTests(unittest.TestCase):
    def run_it(self, row, older):
        with (
            patch.object(republish, "connect", connected),
            patch.object(republish, "live", return_value=row),
            patch.object(republish, "made_by_older_code", return_value=older),
            patch.object(
                republish, "run_source", return_value={"outcome": "succeeded", "run_id": "r"}
            ) as run,
        ):
            return republish.republish("root", SOURCE, "settings", "data", {}), run

    def test_a_source_without_a_publication_has_nothing_to_publish_again(self):
        result, run = self.run_it(None, True)
        self.assertEqual(result["outcome"], "already_current")
        run.assert_not_called()

    def test_a_publication_made_by_the_current_code_is_left_alone(self):
        result, run = self.run_it(publication(), False)
        self.assertEqual(result["outcome"], "already_current")
        self.assertEqual(result["raw_sha256"], "a" * 64)
        run.assert_not_called()

    def test_older_code_republishes_the_live_snapshot_with_its_status_and_attestation(self):
        result, run = self.run_it(publication(), True)
        self.assertEqual(result["outcome"], "succeeded")
        self.assertTrue(result["republished"])
        arguments = run.call_args.kwargs
        # No request is made; the snapshot is the one that is live, as it was attested.
        self.assertEqual(arguments["replay_sha256"], "a" * 64)
        self.assertTrue(arguments["publish_replay"])
        self.assertEqual(arguments["status"], "official")
        self.assertEqual(arguments["attested"], ATTESTED)

    def test_a_publication_without_an_attestation_is_republished_without_one(self):
        _, run = self.run_it(publication(status="unofficial", attestation=None), True)
        self.assertEqual(run.call_args.kwargs["status"], "unofficial")
        self.assertIsNone(run.call_args.kwargs["attested"])

    def test_the_code_check_compares_the_parser_and_the_dbt_project(self):
        metadata = {"parser_report": {"identity": {"code_sha256": "p" * 64}}}
        row = publication()
        for parser, transform, older in (
            ("p" * 64, "t" * 64, False),
            ("q" * 64, "t" * 64, True),
            ("p" * 64, "u" * 64, True),
        ):
            with (
                patch.object(republish, "release_metadata", return_value=metadata),
                patch.object(republish, "parse_code_hash", return_value=parser),
                patch.object(republish, "project_hash", return_value=transform),
            ):
                self.assertIs(republish.made_by_older_code(None, ".", SOURCE, row), older)

    def test_a_release_with_no_recorded_parser_identity_counts_as_older(self):
        with (
            patch.object(republish, "release_metadata", return_value={"parser_report": None}),
            patch.object(republish, "parse_code_hash", return_value="p" * 64),
            patch.object(republish, "project_hash", return_value="t" * 64),
        ):
            self.assertTrue(republish.made_by_older_code(None, ".", SOURCE, publication()))


if __name__ == "__main__":
    unittest.main()
