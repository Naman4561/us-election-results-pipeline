"""Missouri Secretary of State: the "All Results" page, saved as a PDF by hand.

The results site refuses automated clients, so the operator prints its All Results page
to PDF in a browser and imports it as a manual source (docs/manual-results.md). The page
lists every contest's statewide totals, with no county breakdown: Missouri's 2026 races
here are the eight U.S. House districts. Each district lists its candidates
("Name Party Votes Percent"), its precincts reporting and "Total Votes: N", which the
candidates must add up to. Write-ins (the "WRITE-INS" line and any named write-in
candidate) are kept as one "Write-in" line per district.

The page prints its report time ("as of 11/18/2026 10:53:42 PM"), in Central time.
"""

import re
import zipfile
from datetime import datetime, timedelta, timezone

from election_pipeline import parse_report
from election_pipeline.parsers.local import pdf
from election_pipeline.parsers.readers import grouped_count, row
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.scope import verify_scope
from election_pipeline.platforms import party_names

ELECTION = "State of Missouri - General Election, November 03, 2026"
# Central Standard Time: the report is from November, after daylight time ended.
CENTRAL = timezone(timedelta(hours=-6))
MAX_PAGES = 200
RACE = re.compile(
    r"U\.S\. Representative - District (\d)\s+([\d,]+) of ([\d,]+) Precincts Reported"
)
PARTIES = party_names("MO")
CANDIDATE = re.compile(r"(.+?) (Republican|Democratic|Libertarian|Green|Constitution|Write-in)"
                       r" ([\d,]+) (\d+\.\d+)%")  # fmt: skip
TOTAL = re.compile(r"Total Votes: ([\d,]+)")
WRITE_IN = ("write-in", "Write-in")


def number(value):
    return grouped_count(value, "count (Missouri)")


def page_text(raw, settings):
    return pdf.lines(
        raw, "Missouri results", max_pages=MAX_PAGES, max_chars=settings.max_uncompressed_bytes
    )


def parse(archive_path, source, settings, output, stats, reference=None):
    from election_pipeline.states import state_adapter

    if source.election_date != "2026-11-03" or source.state != "MO":
        raise ValueError("Unsupported Missouri source/election")
    with zipfile.ZipFile(archive_path) as archive:
        raw = archive.read(source.primary_filename)
    if not raw.startswith(b"%PDF-"):
        raise ValueError("Missouri results are not a PDF")
    lines = page_text(raw, settings)
    if ELECTION not in " ".join(lines[:12]):
        raise ValueError("Missouri results belong to another election")
    statuses = [x for x in lines[:12] if x in ("Unofficial Results", "Official Results")]
    status = statuses[0] if len(set(statuses)) == 1 else None
    if status is None:
        raise ValueError("Missouri results do not state whether they are official")
    stamp = next((m for m in (re.fullmatch(r"as of (.+)", x) for x in lines[:12]) if m), None)
    if stamp is None:
        raise ValueError("Missouri results lack their report time")
    generated = datetime.strptime(stamp[1], "%m/%d/%Y %I:%M:%S %p").replace(tzinfo=CENTRAL)
    wanted = state_adapter("MO").races
    rows, seen, candidates = [], set(), {}
    index = 0
    while index < len(lines):
        match = RACE.fullmatch(lines[index])
        index += 1
        if not match:
            continue
        race = f"MO-US-HOU-{int(match[1]):02}"
        if race not in wanted or race in seen:
            raise ValueError(f"Missouri results: unexpected or repeated {race}")
        seen.add(race)
        reporting, total_units = number(match[2]), number(match[3])
        if reporting > total_units:
            raise ValueError(f"{race}: more precincts reporting than exist")
        names, write_ins, write_in_lines, total = {}, 0, 0, None
        while index < len(lines):
            line = lines[index]
            index += 1
            if found := TOTAL.fullmatch(line):
                total = number(found[1])
                break
            found = CANDIDATE.fullmatch(line)
            if not found:
                raise ValueError(f"{race}: unexpected Missouri result line {line!r}")
            name, affiliation, votes = found[1].strip(), found[2], number(found[3])
            if affiliation == "Write-in":
                write_ins += votes
                write_in_lines += 1
                continue
            if name in names:
                raise ValueError(f"{race}: duplicate Missouri candidate {name!r}")
            names[name] = (PARTIES[affiliation], votes)
        if total is None or sum(v for _, v in names.values()) + write_ins != total:
            raise ValueError(f"{race}: Missouri candidates do not add up to Total Votes")
        for name, (party, votes) in names.items():
            rows.append(row(race, race, name, name, party, votes, reporting=reporting,
                            total=total_units))  # fmt: skip
        if write_in_lines:
            rows.append(row(race, race, WRITE_IN[0], WRITE_IN[1], "", write_ins,
                            reporting=reporting, total=total_units))  # fmt: skip
        candidates[race] = list(names)
    if seen != set(wanted):
        raise ValueError("Missouri results lack a U.S. House district")
    for race in sorted(wanted):
        verify_scope("MO", race, candidates[race])
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        source_update_text=stamp[0],
        source_generated_at=generated.isoformat(),
        **parse_report.fields(status == "Official Results"),
        contest_total_reconciliation="passed",
    )


# The certified results: the Secretary of State's "OFFICIAL RESULTS" by county, every
# page headed so. Each contest is a table: a row of parties, a row of candidates ending
# "Total", a row per county ("Kansas City" and "St. Louis City" are their own) with its
# votes and their total, and a "Total" row. A table can run onto the next page, which
# repeats its two heading rows; its title ("U.S. Representative" / "District 3") prints
# below it, so a House table is known by its candidates: exactly one district's reviewed
# ballot, plus named write-in candidates in "Write-In" columns, kept as one "Write-in".
COUNTY_RESULTS = "certified-county-results.pdf"
OFFICIAL_HEADING = (
    "Missouri Office of Secretary of State",
    "OFFICIAL RESULTS",
    "General Election - November 3, 2026",
)
PARTY_WORDS = (*PARTIES, "Write-In")
# The official results print some names shorter than the ballot the roster reviewed.
OFFICIAL_NAMES = {"Jason Smith": "Jason T. Smith"}


def split_names(text, parties, ballot):
    """The candidates of a heading row, in column order, or None if they are not exactly
    ``ballot`` (in any order) plus write-in candidates in the Write-In columns."""
    spellings = {OFFICIAL_NAMES.get(n, n): n for n in ballot} | {
        printed: ballot_name
        for printed, ballot_name in OFFICIAL_NAMES.items()
        if ballot_name in ballot
    }
    names, rest = [], text
    for index, party in enumerate(parties):
        if party == "Write-In":
            # A write-in candidate's name runs to the next ballot name, or to the end.
            later = [m.start() for s in spellings for m in re.finditer(re.escape(s), rest)]
            cut = min([p for p in later if p > 0], default=len(rest))
            if index + 1 < len(parties) and parties[index + 1] != "Write-In" and cut == len(rest):
                return None
            name, rest = rest[:cut].strip(), rest[cut:].lstrip()
            if not name:
                return None
            names.append(None)
            continue
        match = next(
            (s for s in sorted(spellings, key=len, reverse=True)
             if rest == s or rest.startswith(s + " ")),
            None,
        )  # fmt: skip
        if match is None:
            return None
        names.append(spellings[match])
        rest = rest[len(match) :].lstrip()
    if rest or sorted(n for n in names if n) != sorted(ballot):
        return None
    return names


def official_tables(lines):
    """Each contest table as (parties, heading text, [(county, votes)], printed totals)."""
    tables, index = [], 0
    while index < len(lines):
        words = lines[index].split()
        heading = lines[index + 1] if index + 1 < len(lines) else ""
        if not words or not all(w in PARTY_WORDS for w in words) or not heading.endswith(" Total"):
            index += 1
            continue
        parties, names = words, heading[: -len(" Total")]
        count = rf"(?:\d+ ){{{len(parties)}}}\d+"
        rows, totals, index = [], None, index + 2
        while index < len(lines) and totals is None:
            line = lines[index]
            index += 1
            if (found := re.fullmatch(rf"Total ({count})", line)) is not None:
                totals = [int(v) for v in found[1].split()]
            elif (found := re.fullmatch(rf"(\D+?) ({count})", line)) is not None:
                rows.append((found[1], [int(v) for v in found[2].split()]))
            elif line.split() == parties and lines[index : index + 1] == [heading]:
                index += 1  # the table runs on: the next page repeats its headings
        tables.append((parties, names, rows, totals))
    return tables


def official_lines(raw, settings):
    """The official results' text lines, each page's heading checked and dropped."""
    pages = pdf.pages(raw, "Missouri official results", max_pages=MAX_PAGES,
                      max_chars=settings.max_uncompressed_bytes)  # fmt: skip
    lines = []
    for page in pages:
        page_lines = [" ".join(x.split()) for x in page.splitlines()]
        page_lines = [x for x in page_lines if x]
        if tuple(page_lines[:3]) != OFFICIAL_HEADING:
            raise ValueError("A page is not Missouri's official results of November 3, 2026")
        lines.extend(page_lines[3:])
    return lines


def district_results(lines, wanted):
    """{race: (names, parties, totals)} for each House district, every count checked; a
    write-in column's name is None."""
    from election_pipeline.parsers.rosters import ROSTERS

    found = {}
    for parties, heading, counties, totals in official_tables(lines):
        matches = [
            race
            for race in wanted
            if split_names(heading, parties, ROSTERS["MO"][race]["candidates"]) is not None
        ]
        if not matches:
            continue
        race = matches[0]
        if len(matches) > 1 or race in found:
            raise ValueError(f"{race}: Missouri's official results list it twice")
        names = split_names(heading, parties, ROSTERS["MO"][race]["candidates"])
        places = [county for county, _ in counties]
        if totals is None or not counties or len(set(places)) != len(places):
            raise ValueError(f"{race}: Missouri's table is incomplete or repeats a county")
        for county, votes in counties:
            if sum(votes[:-1]) != votes[-1]:
                raise ValueError(f"{race}: Missouri's {county} does not add up to its total")
        if [sum(v[i] for _, v in counties) for i in range(len(totals))] != totals:
            raise ValueError(f"{race}: Missouri's counties do not add up to the Total row")
        found[race] = (names, parties, totals)
    if set(found) != set(wanted):
        raise ValueError("Missouri's official results lack a U.S. House district")
    return found


def parse_county_results(archive_path, name, source, settings, output, stats, reference=None):
    """The certified district totals, each district's counties adding up to them."""
    from election_pipeline.parsers import certified
    from election_pipeline.states import state_adapter

    if source.election_date != "2026-11-03" or source.state != "MO":
        raise ValueError("Unsupported Missouri source/election")
    raw = certified.read(archive_path, name, settings)
    found = district_results(official_lines(raw, settings), state_adapter("MO").races)
    rows = []
    for race, (names, parties, totals) in sorted(found.items()):
        write_ins = sum(v for n, v in zip(names, totals, strict=False) if n is None)
        for candidate, party, votes in zip(names, parties, totals, strict=False):
            if candidate is not None:
                rows.append(row(race, race, candidate, candidate, PARTIES[party], votes))
        if None in names:
            rows.append(row(race, race, WRITE_IN[0], WRITE_IN[1], "", write_ins))
        verify_scope("MO", race, [n for n in names if n])
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        certified_file=name,
        certified_format="mo_official_results_pdf",
        contest_total_reconciliation="passed",
    )


CERTIFIED = {COUNTY_RESULTS: parse_county_results}
