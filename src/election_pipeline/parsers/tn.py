"""Tennessee Secretary of State: the "Followed Races" dashboard, saved as a PDF by hand.

The operator prints the election night dashboard's Followed Race Results (Governor, U.S.
Senate, U.S. House 1-9) to PDF and imports it as a manual source
(docs/manual-results.md). It gives statewide totals only: each candidate as
"Name (P) - Votes" with its percentage of the race, and each race's "Final Unofficial
Results N of N Counties Completed". It prints no total votes, so every candidate's
printed percentage (two decimals) is checked against its votes over the race's sum,
which also proves each candidate sits under the right race in the printed text.

The page prints no report time; the operator declares the one the site showed.
"""

import io
import re
import zipfile

from election_pipeline.parsers.local import pdf
from election_pipeline.parsers.readers import grouped_count, row
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.scope import verify_scope
from election_pipeline.platforms import party_names

MAX_PAGES = 50
SENATE = "United States Senate"
HOUSE = re.compile(r"United States House of Representatives District (\d)")
CANDIDATE = re.compile(r"(.+) \(([A-Z])\) - ([\d,]+)")
PERCENT = re.compile(r"(?:✔\s*)?(\d{1,3}\.\d\d)%(.*)")
COMPLETED = re.compile(r"Final Unof(?:fi|ﬁ)cial Results (\d+) of (\d+) Counties Completed")
PARTIES = party_names("TN")


def number(value):
    return grouped_count(value, "count (Tennessee)")


def lines_of(raw, settings):
    return pdf.lines(
        raw, "Tennessee results", max_pages=MAX_PAGES, max_chars=settings.max_uncompressed_bytes
    )


def parse(archive_path, source, settings, output, stats, reference=None):
    if source.election_date != "2026-11-03" or source.state != "TN":
        raise ValueError("Unsupported Tennessee source/election")
    with zipfile.ZipFile(archive_path) as archive:
        raw = archive.read(source.primary_filename)
    races, completed = dashboard(raw, settings)
    rows = [
        row(race, race, name, name, party, votes)
        for race, found in races.items()
        for name, party, votes in found
    ]
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        counties_completed=f"{completed[0]} of {completed[1]}",
        percentage_reconciliation="passed",
    )


def dashboard(raw, settings):
    """The dashboard's races, {race: [(name, party, votes)]}, each checked against its printed
    percentages and the reviewed roster, and its counties completed, (n, of)."""
    from election_pipeline.states import state_adapter

    if not raw.startswith(b"%PDF-"):
        raise ValueError("Tennessee results are not a PDF")
    lines = lines_of(raw, settings)
    if lines[:1] != ["November 3, 2026 Election"] or "Followed Race Results" not in lines[:12]:
        raise ValueError("Tennessee results are not the November 3, 2026 followed races")
    completed = [COMPLETED.fullmatch(x) for x in lines]
    completed = [m for m in completed if m]
    if not completed or any(m[1] != m[2] for m in completed):
        raise ValueError("Tennessee results are not final for every county")
    wanted = state_adapter("TN").races
    # Candidates before the first U.S. heading are the Governor's, the page's first race.
    race, races = "TN-ST-GOV", {"TN-ST-GOV": []}
    pending = None
    queue = list(lines)
    while queue:
        line = queue.pop(0)
        heading = "TN-US-SEN-2" if line == SENATE else None
        if found := HOUSE.fullmatch(line):
            heading = f"TN-US-HOU-{int(found[1]):02}"
        if heading:
            if pending:
                raise ValueError(f"{race}: Tennessee candidate without its percentage")
            if heading != race:
                if heading in races:
                    raise ValueError(f"Tennessee results repeat {heading}")
                race = heading
                races[race] = []
            continue
        if found := CANDIDATE.fullmatch(line):
            if pending or found[2] not in PARTIES:
                raise ValueError(f"{race}: unexpected Tennessee candidate line {line!r}")
            pending = (found[1].strip(), PARTIES[found[2]], number(found[3]))
            continue
        if pending and (found := PERCENT.fullmatch(line)):
            races[race].append((*pending, found[1]))
            pending = None
            if found[2].strip():  # Text run on after the percentage is the next line.
                queue.insert(0, found[2].strip())
    if pending or set(races) != set(wanted) or not all(races.values()):
        raise ValueError("Tennessee results lack a selected race or a candidate")
    checked = {}
    for race, found in races.items():
        total = sum(votes for _, _, votes, _ in found)
        names = [name for name, _, _, _ in found]
        if len(set(names)) != len(names):
            raise ValueError(f"{race}: duplicate Tennessee candidate")
        # The site's percentages are of a race total it does not print, which can include
        # votes for unlisted (write-in) candidates, and its rounding is not always to the
        # nearest hundredth (4,098 of 2,102,474, 0.1949%, prints 0.20%). One total must fit
        # every candidate's percentage within 0.01 and be at least the listed candidates' sum.
        low, high = total, float("inf")
        for name, _, votes, printed in found:
            share = float(printed)
            low = max(low, 100 * votes / (share + 0.01))
            if share > 0.01:
                high = min(high, 100 * votes / (share - 0.01))
        if low > high + 1e-6:
            raise ValueError(f"{race}: Tennessee votes disagree with the printed percentages")
        checked[race] = [(name, party, votes) for name, party, votes, _ in found]
        verify_scope("TN", race, names)
    return checked, (completed[0][1], completed[0][2])


# The certified results: the Secretary of State's results by precinct, posted with the
# certification of the U.S. Senate and House. Tennessee's General Assembly certifies the
# Governor's race in January (the Speaker opens and publishes it), so the precinct file has
# no Governor: the certified snapshot zips it with the dashboard the unofficial publication
# was read from, whose Governor is published as pending certification.
PRECINCTS = "certified-precinct-results.zip"
PRECINCT_FILE = "precinct-results.xlsx"  # the state's "20261103ResultsbyPrecinct.xlsx"
DASHBOARD = "results.pdf"  # the unofficial publication's own file, for the pending race
PENDING = {"TN-ST-GOV": "The General Assembly certifies the Governor's race in January"}
# The export's 50 columns: ten candidate groups of a heading, name, party and tally.
PRECINCT_HEADER = [
    "COUNTY", "PRCTSEQ", "PRECINCT", "BALSEQID", "JURISID", "SECJURISID", "CANDGROUP",
    "OFFICENAME", "ELECTDATE", "ELECTTYPE",
    *(f for n in range(1, 11) for f in (f"COL{n}HDG", f"RNAME{n}", f"PARTY{n}", f"PVTALLY{n}")),
]  # fmt: skip
PRECINCT_PARTIES = {"Republican": "REP", "Democratic": "DEM", "Independent": "IND"}
WRITE_IN = ("write-in", "Write-in")
MAX_PRECINCT_ROWS = 50_000
TN_COUNTIES = 95


def precinct_races(raw, settings, wanted):
    """{race: {name: (party, votes)}} and write-ins for the federal races, summed over every
    precinct; the counties each race was voted in."""
    from election_pipeline.parsers.workbook import Workbook

    book = Workbook(raw, settings)
    try:
        if list(book.sheets) != ["qryGet_Excel_file_for_Website"]:
            raise ValueError("Tennessee's precinct results are not the state's export")
        values = book.rows("qryGet_Excel_file_for_Website", max_rows=MAX_PRECINCT_ROWS)
    finally:
        book.close()
    header = PRECINCT_HEADER
    if values[0] != header:
        raise ValueError("Tennessee's precinct results do not have the export's columns")
    totals, written, places, seen = {}, {}, {}, set()
    for line, cells in enumerate(values[1:], 2):
        cells = list(cells) + [None] * (len(header) - len(cells))
        record = dict(zip(header, cells, strict=True))
        if record["ELECTDATE"] != "2026-11-03" or record["ELECTTYPE"] != "State General":
            raise ValueError(f"Tennessee precinct row {line} is not the November 3 general")
        office = record["OFFICENAME"]
        race = "TN-US-SEN-2" if office == SENATE else None
        if found := HOUSE.fullmatch(str(office)):
            race = f"TN-US-HOU-{int(found[1]):02}"
        if office == "Governor":
            raise ValueError("Tennessee's precinct results now include the Governor")
        if race is None:
            continue
        if race not in wanted:
            raise ValueError(f"Unexpected Tennessee race {office!r}")
        key = (record["COUNTY"], record["PRCTSEQ"], record["PRECINCT"], race, record["CANDGROUP"])
        if key in seen:
            raise ValueError(f"{race}: a Tennessee precinct is listed twice (row {line})")
        seen.add(key)
        places.setdefault(race, set()).add(record["COUNTY"])
        for n in range(1, 11):
            name, party, tally = (record[f"{f}{n}"] for f in ("RNAME", "PARTY", "PVTALLY"))
            if name is None:
                if party is not None or tally is not None:
                    raise ValueError(f"{race}: Tennessee precinct row {line} has a nameless tally")
                continue
            if isinstance(tally, bool) or not isinstance(tally, int):
                raise ValueError(f"{race}: Tennessee precinct row {line} has no tally for {name}")
            if str(name).startswith("Write-In - "):
                if party is not None:
                    raise ValueError(f"{race}: a Tennessee write-in with a party (row {line})")
                written[race] = written.get(race, 0) + tally
                continue
            if party not in PRECINCT_PARTIES:
                raise ValueError(f"{race}: unexpected Tennessee party {party!r} (row {line})")
            code = PRECINCT_PARTIES[party]
            race_totals = totals.setdefault(race, {})
            first, votes = race_totals.get(name, (code, 0))
            if first != code:
                raise ValueError(f"{race}: Tennessee candidate {name} under two parties")
            race_totals[name] = (code, votes + tally)
    return totals, written, places


def parse_precincts(archive_path, name, source, settings, output, stats, reference=None):
    """The certified Senate and House from the precinct results; the Governor, pending its
    certification, from the dashboard the unofficial publication was read from."""
    from election_pipeline.parsers import certified
    from election_pipeline.states import state_adapter

    if source.election_date != "2026-11-03" or source.state != "TN":
        raise ValueError("Unsupported Tennessee source/election")
    wanted = state_adapter("TN").races
    raw = certified.read(archive_path, name, settings)
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        entries = bundle.infolist()
        if sorted(e.filename for e in entries) != sorted([PRECINCT_FILE, DASHBOARD]) or any(
            e.flag_bits & 1 or e.file_size > settings.max_uncompressed_bytes for e in entries
        ):
            raise ValueError(f"Tennessee's certified zip holds {PRECINCT_FILE} and {DASHBOARD}")
        precincts, page = bundle.read(PRECINCT_FILE), bundle.read(DASHBOARD)
    certified_races = sorted(set(wanted) - set(PENDING))
    totals, written, places = precinct_races(precincts, settings, wanted)
    if sorted(totals) != certified_races:
        raise ValueError("Tennessee's precinct results lack a certified race")
    if len(places["TN-US-SEN-2"]) != TN_COUNTIES:
        raise ValueError("Tennessee's precinct results lack a county")
    unofficial, _ = dashboard(page, settings)
    rows = []
    for race in certified_races:
        for candidate, (party, votes) in sorted(totals[race].items()):
            rows.append(row(race, race, candidate, candidate, party, votes))
        if race in written:
            rows.append(row(race, race, WRITE_IN[0], WRITE_IN[1], "", written[race]))
        verify_scope("TN", race, list(totals[race]))
    for race in PENDING:
        for candidate, party, votes in unofficial[race]:
            rows.append(row(race, race, candidate, candidate, party, votes))
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        certified_file=name,
        certified_format="tn_precinct_results_xlsx",
        # The races the state has not certified: their attestation must name them pending.
        pending_contests=sorted(PENDING),
        pending_note="; ".join(PENDING.values()),
    )


CERTIFIED = {PRECINCTS: parse_precincts}
