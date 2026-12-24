"""California Secretary of State results API: statewide (and districtwide) totals.

``governor.json`` and ``us-rep-NN.json`` are the official API documents
(``api.sos.ca.gov/returns/...``) behind the Secretary of State's results site, one per
contest. California elects no U.S. senator in 2026. County detail is not collected: the
API serves it only as one more document per county and contest, which would multiply
each collection several times over.

The API gives candidates no IDs, so a candidate's ID is its published name; the reviewed
roster pins every name. Counts are printed with thousands separators and must parse
exactly. Each document's "precincts reporting" line is stored with its statewide rows.

The certified file is the Statement of Vote's candidates export, "CSV Files - Voter Nominated"
(``certified-sov-voter-nominated.xlsx``, ``CERTIFIED`` below), published with the Secretary of
State's certified Statement of Vote. Despite its label it is one XLSX sheet: a row for each
county, contest and candidate, with the state's contest and candidate IDs. It is read for the
tracked contests: every county of a contest lists the same candidates once each, each name is
one the reviewed roster pins (so the certified rows keep the API's identities: the contest ID
is the race, the candidate ID the published name), and a contest's total is the sum of its
counties, as the Statement of Vote's own totals are. County detail stays unpublished, as for
the API.
"""

import re
import zipfile
from collections import defaultdict

from election_pipeline import contests
from election_pipeline.parsers.readers import formatted_count, row, text, unique_json
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.scope import verify_scope
from election_pipeline.parsers.workbook import Workbook
from election_pipeline.platforms import party_names

PARTIES = party_names("CA")
REPORTING = re.compile(
    r"[0-9]{1,3}(?:\.[0-9])?% \(([0-9][0-9,]*) of ([0-9][0-9,]*)\) precincts reporting"
)
TIME = re.compile(r"[A-Z][a-z]+ [0-9]{1,2}, 2026, [0-9]{1,2}:[0-9]{2} [ap]\.m\.")


def member(race):
    return "governor.json" if race == "CA-ST-GOV" else f"us-rep-{contests.parse(race).number}.json"


def title(race):
    if race == "CA-ST-GOV":
        return "Governor - Statewide Results"
    district = contests.parse(race).district
    return f"U.S. House of Representatives District {district} - Districtwide Results"


def document(raw, race):
    data = unique_json(raw)
    if not isinstance(data, dict) or set(data) != {
        "raceTitle",
        "Reporting",
        "ReportingTime",
        "candidates",
    }:
        raise ValueError(f"{race}: unexpected California API document")
    if text(data["raceTitle"], "race title") != title(race):
        raise ValueError(f"{race}: California API document belongs to another contest")
    reporting = REPORTING.fullmatch(text(data["Reporting"], "reporting"))
    updated = text(data["ReportingTime"], "reporting time")
    if not reporting or not TIME.fullmatch(updated):
        raise ValueError(f"{race}: unexpected California reporting status")
    done, total = (formatted_count(v) for v in reporting.groups())
    if done > total or not isinstance(data["candidates"], list) or not data["candidates"]:
        raise ValueError(f"{race}: invalid California reporting status or candidates")
    return data["candidates"], done, total, updated


def parse(archive_path, source, settings, output, stats, reference=None):
    from election_pipeline.states import state_adapter

    if source.format != "bundle" or source.election_date != "2026-11-03" or source.state != "CA":
        raise ValueError("Unsupported California source/election")
    wanted = state_adapter("CA").races
    rows, times = [], set()
    with zipfile.ZipFile(archive_path) as archive:
        for race in wanted:
            candidates, done, total, updated = document(archive.read(member(race)), race)
            times.add(updated)
            names = []
            for candidate in candidates:
                if not isinstance(candidate, dict) or set(candidate) != {
                    "Name",
                    "Party",
                    "Votes",
                    "Percent",
                    "incumbent",
                }:
                    raise ValueError(f"{race}: unexpected California candidate record")
                name = text(candidate["Name"], "candidate")
                label = text(candidate["Party"], "party")
                names.append(name)
                rows.append(
                    row(
                        race,
                        race,
                        name,
                        name,
                        PARTIES.get(label, label.upper()),
                        formatted_count(candidate["Votes"]),
                        reporting=done,
                        total=total,
                    )
                )
            verify_scope("CA", race, names)
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        source_update_text="; ".join(sorted(times)),
        contest_total_reconciliation="not_available",
    )


SOV = "certified-sov-voter-nominated.xlsx"
SOV_SHEET = "SOV Candidates Export"
SOV_HEADER = [
    "Election Date",
    "Election Name",
    "County Id",
    "County Name",
    "Contest ID",
    "Contest Name",
    "Candidate ID",
    "Candidate Name",
    "Incumbent Flag",
    "Write-in Flag",
    "Party ID",
    "Party Name",
    "Vote Total",
]
SOV_COUNTIES = 58
# The Statement of Vote names parties in full; the API abbreviates them (config/parties.toml).
SOV_PARTIES = {
    "Democratic": "DEM",
    "Republican": "REP",
    "Libertarian": "LIB",
    "Green": "GRN",
    "No Party Preference": "NPP",
}


def sov_contest(race):
    """The Statement of Vote's contest ID and name for a tracked race."""
    if race == "CA-ST-GOV":
        return "020000000000", "Governor"
    district = int(contests.parse(race).number)
    return f"110000{district:02d}0000", f"United States Representative District {district}"


def parse_sov(archive_path, name, source, settings, output, stats, reference=None):
    """The certified Statement of Vote's candidates export, for the tracked contests."""
    from election_pipeline.parsers import certified
    from election_pipeline.states import state_adapter

    if source.election_date != "2026-11-03" or source.state != "CA":
        raise ValueError("Unsupported California source/election")
    book = Workbook(certified.read(archive_path, name, settings), settings)
    try:
        if list(book.sheets) != [SOV_SHEET]:
            raise ValueError("California SOV export: unexpected sheets")
        lines = [r for r in book.rows(SOV_SHEET, max_rows=5000, exponents=True) if r]
    finally:
        book.close()
    if not lines or lines[0] != SOV_HEADER:
        raise ValueError("California SOV export: unexpected header")
    wanted = {sov_contest(race): race for race in state_adapter("CA").races}
    counties = {}
    # {race: {county: {name: (party, votes)}}}
    found = defaultdict(lambda: defaultdict(dict))
    for line in lines[1:]:
        values = dict(zip(SOV_HEADER, line + [None] * (len(SOV_HEADER) - len(line))))
        if len(line) > len(SOV_HEADER) or values["Election Date"] != "11/03/2026":
            raise ValueError("California SOV export: a row of another election or shape")
        if values["Election Name"] != "General Election":
            raise ValueError("California SOV export: a row of another election")
        place, county = values["County Id"], values["County Name"]
        if not isinstance(place, int) or not 1 <= place <= SOV_COUNTIES or not county:
            raise ValueError("California SOV export: invalid county")
        if counties.setdefault(place, county) != county:
            raise ValueError(f"California SOV export: county {place} has two names")
        race = wanted.get((values["Contest ID"], values["Contest Name"]))
        if race is None:
            if any(values["Contest ID"] == k[0] or values["Contest Name"] == k[1] for k in wanted):
                raise ValueError("California SOV export: a tracked contest's ID and name disagree")
            continue  # a contest this election does not track
        candidate, votes = values["Candidate Name"], values["Vote Total"]
        if not isinstance(candidate, str) or not candidate.strip():
            raise ValueError(f"{race}: California SOV export row without a candidate")
        if values["Write-in Flag"] != "N" or values["Party Name"] not in SOV_PARTIES:
            raise ValueError(f"{race}: unexpected write-in or party for {candidate}")
        if not isinstance(votes, int) or votes < 0:
            raise ValueError(f"{race}: California SOV export votes must be a whole number")
        if candidate in found[race][county]:
            raise ValueError(f"{race} {county}: {candidate} is listed twice")
        found[race][county][candidate] = (SOV_PARTIES[values["Party Name"]], votes)
    if len(counties) != SOV_COUNTIES or len(set(counties.values())) != SOV_COUNTIES:
        raise ValueError("California SOV export lacks a county")
    if set(found) != set(wanted.values()):
        raise ValueError("California SOV export lacks a selected contest")
    if set(found["CA-ST-GOV"]) != set(counties.values()):
        raise ValueError("CA-ST-GOV: the SOV export lacks a county")
    rows = []
    for race, places in sorted(found.items()):
        ballots = {frozenset((n, p) for n, (p, _) in c.items()) for c in places.values()}
        if len(ballots) != 1:
            raise ValueError(f"{race}: counties list different candidates or parties")
        totals = defaultdict(int)
        for tallies in places.values():
            for candidate, (_, votes) in tallies.items():
                totals[candidate] += votes
        party = dict(next(iter(ballots)))
        for candidate in sorted(totals):
            rows.append(row(race, race, candidate, candidate, party[candidate], totals[candidate]))
        verify_scope("CA", race, sorted(totals))
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        certified_file=name,
        certified_format="ca_sov_export_xlsx",
        contest_total_reconciliation="not_available",
    )


CERTIFIED = {SOV: parse_sov}
