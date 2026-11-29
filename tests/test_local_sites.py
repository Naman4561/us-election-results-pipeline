"""One reader of a county or city site's Clarity summary (step 4.1, R-023)."""

import json
import unittest
from datetime import timedelta
from types import SimpleNamespace

from election_pipeline.parsers import clarity
from election_pipeline.parsers.local import sites

SETTINGS = SimpleNamespace(max_uncompressed_bytes=1_000_000)
TITLES = {"U.S. Senate": "XX-SEN"}


def site(updated="11/20/2026 4:30:00 PM CST", parent="il", entity="Lake"):
    return json.dumps(
        {"entityname": entity, "parententityname": parent, "websiteupdatedat": updated}
    ).encode()


def summary(votes=(7, 5), total=None, reporting=3, precincts=4, title="U.S. Senate"):
    contest = {
        "C": title,
        "CH": ["Ann Able", "Bo Baker"],
        "V": list(votes),
        "T": [sum(votes) if total is None else total],
        "VF": 1,
        "PR": reporting,
        "TP": precincts,
    }
    return json.dumps([contest]).encode()


def read(settings=None, body=None, **options):
    options = {
        "label": "Lake",
        "parents": {"il", "wrc"},
        "zones": ("CST", "CDT"),
        "titles": TITLES,
        "settings": SETTINGS,
        **options,
    }
    return clarity.site_summary(settings or site(), body or summary(), **options)


class SiteSummaryTests(unittest.TestCase):
    def test_a_sites_contests_and_update_time_are_read(self):
        found, when = read()
        self.assertEqual(found, {"XX-SEN": ([("Ann Able", 7), ("Bo Baker", 5)], (3, 4))})
        self.assertEqual(when.utcoffset(), timedelta(hours=-6))
        self.assertEqual(when.isoformat(), "2026-11-20T16:30:00-06:00")
        # Daylight time is its own offset, and another title is skipped.
        _, daylight = read(site("11/01/2026 9:00:00 AM CDT"))
        self.assertEqual(daylight.utcoffset(), timedelta(hours=-5))
        self.assertEqual(read(body=summary(title="Other"))[0], {})

    def test_the_site_the_zone_and_the_counts_are_checked(self):
        for label, kwargs in (
            ("another parent", {"settings": site(parent="in")}),
            ("another entity", {"settings": site(entity="Cook"), "entity": "Lake"}),
            ("another zone", {"settings": site("11/20/2026 4:30:00 PM EST")}),
            ("no zone", {"settings": site("11/20/2026 4:30:00 PM")}),
            ("candidates differ from total", {"body": summary(total=99)}),
            ("more reporting than precincts", {"body": summary(reporting=9)}),
            ("no precincts", {"body": summary(reporting=0, precincts=0)}),
        ):
            with self.subTest(label), self.assertRaises(ValueError):
                read(**kwargs)
        # The entity is checked only where the caller names it.
        self.assertTrue(read(site(entity="Lake"), entity="Lake")[0])

    def test_a_race_printed_twice_is_refused(self):
        twice = json.dumps([json.loads(summary())[0]] * 2).encode()
        with self.assertRaisesRegex(ValueError, "malformed or repeated"):
            read(body=twice)


class WindowTests(unittest.TestCase):
    def test_a_pages_update_time_is_held_between_the_election_and_the_next_march(self):
        first, last = sites.window("2026-11-03")
        self.assertEqual(
            (first.isoformat(), last.isoformat()), ("2026-11-03T00:00:00", "2027-03-01T00:00:00")
        )
        self.assertEqual(sites.window("2028-11-07")[1].year, 2029)


if __name__ == "__main__":
    unittest.main()
