"""The shared count readers, and each parser's own reader as a call into them (R-021).

A parser keeps a one-line reader only to say which state's source a bad value came from; the
rule (what its source prints and nothing else) is one of the readers in parsers/readers.py.
"""

import unittest

from election_pipeline.parsers import (
    ak_rcv,
    al,
    clarity,
    ct,
    enr_platform,
    hi,
    ia,
    ky,
    me,
    mi,
    mo,
    ms,
    nh,
    nv,
    ny,
    ok,
    pa,
    readers,
    tn,
    tx,
)


class Refuses:
    """``reader(*args)`` is refused with a ValueError that names the value."""

    def __init__(self, test):
        self.test = test

    def __call__(self, reader, *args, saying=None):
        with self.test.assertRaises(ValueError) as caught:
            reader(*args)
        if saying:
            self.test.assertIn(saying, str(caught.exception))


class SharedReaderTests(unittest.TestCase):
    def test_a_plain_count_has_no_comma_and_no_leading_zero(self):
        for good, number in (("0", 0), ("7", 7), ("1234", 1234)):
            self.assertEqual(readers.plain_count(good), number)
        refuses = Refuses(self)
        # Nineteen nines is past a bigint, so it is refused with the rest.
        for bad in ("", "007", "1,234", "-1", "1.0", " 1", "12a", None, 5, "9" * 19):
            with self.subTest(bad=bad):
                refuses(readers.plain_count, bad, "votes")

    def test_a_grouped_count_is_in_comma_groups_from_a_thousand(self):
        for good, number in (("0", 0), ("999", 999), ("1,000", 1000), ("12,345,678", 12345678)):
            self.assertEqual(readers.grouped_count(good), number)
        refuses = Refuses(self)
        for bad in ("", "1000", "1,00", "12,34", "007", "0,001", "1,2,3", ",100", None, 5):
            with self.subTest(bad=bad):
                refuses(readers.grouped_count, bad)

    def test_a_formatted_count_takes_commas_or_none(self):
        for good, number in (("0", 0), ("1234", 1234), ("1,234", 1234)):
            self.assertEqual(readers.formatted_count(good), number)
        refuses = Refuses(self)
        for bad in ("", "007", "1,23", "1,2,3", "-1", None):
            with self.subTest(bad=bad):
                refuses(readers.formatted_count, bad)
        refuses(readers.formatted_count, "x", "a county vote", saying="a county vote")

    def test_a_json_count_is_a_nonnegative_whole_number_and_the_label_names_it(self):
        self.assertEqual(readers.count(5), 5)
        refuses = Refuses(self)
        for bad in ("5", 5.0, True, -1, None, 2**63):
            with self.subTest(bad=bad):
                refuses(readers.count, bad)
        refuses(readers.count, "5", "votes (Texas)", saying="votes (Texas)")

    def test_an_identifier_is_digits_in_a_string(self):
        self.assertEqual(readers.integer("007", "id"), 7)
        refuses = Refuses(self)
        for bad in ("", "1,2", "-1", 5, None):
            with self.subTest(bad=bad):
                refuses(readers.integer, bad, "id")


class ParserReaderTests(unittest.TestCase):
    """Each parser's reader accepts what its source prints and refuses what it never does."""

    def test_the_plain_digit_sources_refuse_commas_and_leading_zeros(self):
        refuses = Refuses(self)
        for reader in (
            lambda v: mi.number(v, "votes"),
            lambda v: ok.number(v, "votes"),
            lambda v: nh.number(v, "votes"),
            lambda v: hi.integer(v, "votes"),
            lambda v: ia.integer(v),
            lambda v: clarity.number(v, "votes", "Iowa"),
        ):
            with self.subTest(reader=reader):
                self.assertEqual(reader("1234"), 1234)
                self.assertEqual(reader("0"), 0)
                for bad in ("007", "1,234", "-1", "x"):
                    refuses(reader, bad)
        # A blank is zero only where the source leaves a blank for zero (New Hampshire's), and
        # the state is named so a bad value can be traced to its source.
        self.assertEqual(nh.number("", "votes"), 0)
        self.assertEqual(nh.number(None, "votes"), 0)
        refuses(mi.number, "", "votes", saying="Michigan")
        refuses(ok.number, "1,234", "votes", saying="Oklahoma")
        refuses(clarity.number, "1,234", "votes", "Iowa", saying="Iowa")

    def test_the_comma_grouped_sources_need_their_groups(self):
        refuses = Refuses(self)
        for reader, state in (
            (mo.number, "Missouri"),
            (tn.number, "Tennessee"),
            (ny.number, "New York"),
            (lambda v: pa.number(v, "votes"), "Pennsylvania"),
        ):
            with self.subTest(state=state):
                self.assertEqual(reader("12,345"), 12345)
                self.assertEqual(reader("999"), 999)
                for bad in ("12345", "1,23", "007", "", "-1"):
                    refuses(reader, bad, saying=state if bad == "12345" else None)

    def test_the_sources_that_print_commas_or_not_take_either_and_refuse_loose_ones(self):
        refuses = Refuses(self)
        for reader in (
            lambda v: al.number(v, "votes"),
            lambda v: ct.votes(v, "votes"),
            ms.integer,
            ak_rcv.count,
        ):
            with self.subTest(reader=reader):
                self.assertEqual(reader("1,234"), 1234)
                self.assertEqual(reader("1234"), 1234)
                for bad in ("1,2,3", "1,23", "-1", "x"):
                    refuses(reader, bad)
        # Alabama's and Connecticut's cells may arrive as numbers; the comma-stripping reader
        # they replaced also took "1,2,3" as 123.
        self.assertEqual(al.number(1234, "votes"), 1234)
        self.assertEqual(ct.votes(0, "votes"), 0)

    def test_the_json_number_sources_refuse_text_and_fractions(self):
        refuses = Refuses(self)
        self.assertEqual(nv.votes(5, "votes"), 5)
        self.assertEqual(tx.count(5, "votes"), 5)
        self.assertEqual(me.number(5, "votes"), 5)
        self.assertEqual(me.number(None, "votes"), 0)
        self.assertEqual(me.number("", "votes"), 0)
        for reader, state in (
            (lambda v: nv.votes(v, "votes"), "Nevada"),
            (lambda v: tx.count(v, "votes"), "Texas"),
            (lambda v: me.number(v, "votes"), "Maine"),
        ):
            for bad in ("5", 5.5, True, -1):
                with self.subTest(state=state, bad=bad):
                    refuses(reader, bad, saying=state)

    def test_kentucky_reads_counts_and_identifiers_as_digit_strings(self):
        self.assertEqual(ky.integer("007"), 7)
        Refuses(self)(ky.integer, 5, saying="Kentucky")
        Refuses(self)(ky.integer, "1,2")

    def test_a_county_workbook_count_is_a_number_or_a_star_where_the_state_masks(self):
        self.assertEqual(enr_platform.number(12), 12)
        self.assertEqual(enr_platform.number(" 12 "), 12)
        self.assertIsNone(enr_platform.number("*", unreported=True))
        refuses = Refuses(self)
        for bad in ("*", "1,2", 1.5, None, -1):
            with self.subTest(bad=bad):
                refuses(enr_platform.number, bad)


if __name__ == "__main__":
    unittest.main()
