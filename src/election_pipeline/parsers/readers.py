"""One set of strict readers for every parser: CSV by column name, integers, counts, text,
JSON without duplicate keys, XML without entities, one result row and the party codes.

Every state, platform and county-site reader takes its values through these, so a stricter
rule is made once (R-021)."""

import csv
import json
import re
import xml.etree.ElementTree as ET
from functools import lru_cache

from election_pipeline import elections


def records(handle, required, delimiter, limit):
    """Read by column name; reject malformed shape."""
    reader = csv.reader(handle, delimiter=delimiter, strict=True)
    header = [name.strip() for name in next(reader, [])]

    if not header or any(not name for name in header) or len(set(header)) != len(header):
        raise ValueError("Missing, blank, or duplicate column names")

    if not set(required) <= set(header):
        raise ValueError(f"Missing columns: {sorted(set(required) - set(header))}")

    count = 0

    for values in reader:
        if not values:
            continue

        count += 1

        if count > limit or len(values) != len(header):
            raise ValueError(f"Line {reader.line_num}: row limit or field-count violation")

        yield reader.line_num, dict(zip(header, (value.strip() for value in values)))

    if not count:
        raise ValueError("File contains no data records")


def integer(value, label):
    if not re.fullmatch(r"[0-9]+", value):
        raise ValueError(f"{label}: expected a nonnegative integer, got {value!r}")

    return int(value)


def text(value, label="text"):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing {label}")
    return " ".join(value.split())


def count(value):
    if type(value) is not int or not 0 <= value <= 9223372036854775807:
        raise ValueError("Expected a nonnegative bigint vote count")
    return value


def formatted_count(value, label=None):
    """A vote count as a page or report prints it (``1,234`` or ``1234``); ``label`` names what
    it is in the error."""
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:0|[1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)", value
    ):
        raise ValueError(f"Invalid {label or 'formatted vote count'}: {value!r}")
    return count(int(value.replace(",", "")))


def unique_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    return json.loads(raw, object_pairs_hook=pairs)


def xml(raw):
    if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("XML entities and doctypes are unsupported")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as error:
        raise ValueError("Malformed XML document") from error
    for element in root.iter():
        element.tag = element.tag.rsplit("}", 1)[-1]
    return root


def row(
    contest, source_contest, candidate, name, party, votes, county="", reporting=None, total=None
):
    return dict(
        unit_type="county" if county else "state",
        county=county,
        contest_id=contest,
        source_contest_id=text(source_contest, "contest ID"),
        source_candidate_id=text(candidate, "candidate ID"),
        choice=text(name, "candidate name"),
        choice_party=party or "",
        total_votes=count(votes),
        precincts_reporting=reporting,
        precincts_total=total,
    )


@lru_cache
def letters():
    """One-letter party codes, from the reviewed party table."""
    return elections.parties()["letters"]


def party(value):
    return letters().get(value.upper(), value.upper())
