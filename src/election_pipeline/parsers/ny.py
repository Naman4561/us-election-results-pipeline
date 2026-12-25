"""New York State Board of Elections: unofficial election night results, saved as a PDF.

The operator prints the State Board's results page, tracking Governor and the 26
congressional districts, to PDF and imports it as a manual source
(docs/manual-results.md). Each contest is printed for "All Counties" and then for each
county it covers ("Part of Kings" where a district takes part of a county), as a block:

    <Contest> > <Area> (Active Registered Voters: N)   Election Districts Reporting: a of b
    <Candidate>  <PARTY>  <%> <votes>  <% by candidate> <candidate votes>
                 <PARTY>  <%> <votes>          (the same candidate's other party lines)
    Blank / Void / Write-in  <%> <votes>  <%> <votes>
    Total Votes  N

The text is read in layout mode (plain extraction reorders some rows). New York
candidates can run on several party lines (fusion): each candidate's lines must add up
to the candidate's printed total; the candidates, blanks, voids and write-ins to the
area's Total Votes; and each contest's counties to its All Counties block. A candidate
is stored under its first (major) party line; blank and void ballots are not votes for
anyone and are not stored, and write-ins are one "Write-in" line.

The page prints its update time (Eastern).
"""

import re
import zipfile
from datetime import datetime, timedelta, timezone

from election_pipeline.parsers.local import pdf
from election_pipeline.parsers.readers import grouped_count, row
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.scope import verify_scope
from election_pipeline.platforms import party_names

MAX_PAGES = 400
# Eastern Standard Time: the page's update time is from November, after daylight time.
EASTERN = timezone(timedelta(hours=-5))
GOVERNOR = "Governor and Lieutenant Governor"
HEADER = re.compile(
    r"\s*(Governor and Lieutenant Governor|\d+(?:st|nd|rd|th) Congressional District) > "
    r"(.+?) \(Active"
)
# The counts can wrap below the label, after the registered-voter count.
REPORTING = re.compile(r"Election Districts Reporting:.*?(?<![\d,])([\d,]+)\s+of\s+([\d,]+)")
PARTIES = party_names("NY")
CLOSING = ("Blank", "Void", "Write-in", "Total Votes")
# In the printed layout a candidate's name starts at the left margin; party labels start
# further right, in their own column.
NAME_COLUMN = 15
COUNT = r"\d{1,3}(?:,\d{3})*"
UPDATED = re.compile(r"(\d\d/\d\d/2026)\s+(\d{1,2}:\d\d:\d\d [AP]M)\s+Auto Refresh")
WRITE_IN = ("write-in", "Write-in")


def number(value):
    return grouped_count(value, "count (New York)")


def race_name(contest):
    if contest == GOVERNOR:
        return "NY-ST-GOV"
    district = int(re.match(r"\d+", contest)[0])
    return f"NY-US-HOU-{district:02}"


def segments(line):
    """(column, text) for each run of text separated by two or more spaces."""
    return [(m.start(), m.group()) for m in re.finditer(r"\S+(?: \S+)*", line)]


def numeric(text):
    return re.fullmatch(r"[\d.,%\s]+", text) is not None


def block(lines, race, area):
    """[(name, party, votes)] and write-ins for one area, after checking every sum.

    A row with two vote counts (party votes and candidate votes, beside their percents)
    starts a candidate; a row with one adds another party line to it. Name fragments at
    the left margin, on that row or the rows after it, are the candidate's name. A party
    label can wrap above, beside and below its row ("Speak / The / Truth"): the row waits
    until its label completes one of the reviewed parties.
    """
    candidates, pending, closing, held = [], "", {}, None

    def apply(party, votes, name):
        if len(votes) == 2:
            candidates.append(
                {
                    "name": [],
                    "party": PARTIES[party],
                    "lines": number(votes[0]),
                    "total": number(votes[1]),
                }
            )
        elif len(votes) == 1 and candidates:
            candidates[-1]["lines"] += number(votes[0])
        else:
            raise ValueError(f"{race} {area}: unexpected New York result row")
        add_name(name)

    def add_name(name):
        if name:
            if not candidates:
                raise ValueError(f"{race} {area}: New York name before any result row")
            candidates[-1]["name"].extend(name)

    def prefix(label):
        return any(p.startswith(label + " ") for p in PARTIES)

    for line in lines:
        parts = segments(line)
        if not parts:
            continue
        stripped = line.strip()
        label = next((c for c in CLOSING if stripped.startswith(c)), None)
        if label:
            counts = re.findall(rf"(?<![\d.]){COUNT}(?![\d.])", stripped[len(label) :])
            if not counts or held:
                raise ValueError(f"{race} {area}: New York {label} row is out of place")
            closing[label] = number(counts[-1])
            continue
        if any("(by" in text or text in ("Party)", "Candidate)") for _, text in parts):
            continue
        name = [text for column, text in parts if column < NAME_COLUMN and not numeric(text)]
        rest = [text for column, text in parts if column >= NAME_COLUMN]
        words = " ".join(text for text in rest if not numeric(text))
        values = " ".join(text for text in rest if numeric(text))
        votes = re.findall(rf"(?<![\d.]){COUNT}(?![\d.])", values)
        if held:
            party, row_votes, row_name = held
            if votes or not words:
                raise ValueError(f"{race} {area}: unexpected New York party line {party!r}")
            party = f"{party} {words}"
            if party in PARTIES:
                held = None
                apply(party, row_votes, row_name)
                add_name(name)
            elif prefix(party):
                held = (party, row_votes, row_name + name)
            else:
                raise ValueError(f"{race} {area}: unexpected New York party line {party!r}")
            continue
        party = " ".join(x for x in (pending, words) if x)
        if votes:
            pending = ""
            if party in PARTIES:
                apply(party, votes, name)
            elif prefix(party):
                held = (party, votes, name)
            else:
                raise ValueError(f"{race} {area}: unexpected New York party line {party!r}")
            continue
        if words:
            pending = party
        add_name(name)
    if pending or held or set(closing) != set(CLOSING) or not candidates:
        raise ValueError(f"{race} {area}: New York block is incomplete")
    found = []
    for candidate in candidates:
        if candidate["lines"] != candidate["total"] or not candidate["name"]:
            raise ValueError(f"{race} {area}: party lines do not add up to the candidate total")
        # A name wrapped at a hyphen ("Ocasio-" / "Cortez") rejoins without a space.
        name = re.sub(r"- ", "-", " ".join(candidate["name"]))
        found.append((name, candidate["party"], candidate["total"]))
    total = sum(v for _, _, v in found)
    total += closing["Blank"] + closing["Void"] + closing["Write-in"]
    if total != closing["Total Votes"]:
        raise ValueError(f"{race} {area}: New York votes do not add up to Total Votes")
    return found, closing["Write-in"]


def parse(archive_path, source, settings, output, stats, reference=None):
    from election_pipeline.states import state_adapter

    if source.election_date != "2026-11-03" or source.state != "NY":
        raise ValueError("Unsupported New York source/election")
    with zipfile.ZipFile(archive_path) as archive:
        raw = archive.read(source.primary_filename)
    options = {"max_pages": MAX_PAGES, "max_chars": settings.max_uncompressed_bytes}
    plain = pdf.pages(raw, "New York results", first=2, **options)
    first = " ".join(plain[0].split())
    if "New York State Unofficial Election Night Results" not in first[:400]:
        raise ValueError("New York results are not the State Board's election night page")
    layout = "\n".join(pdf.pages(raw, "New York results", layout=True, **options))
    # The page's own header (its update time) reads cleanly in plain text.
    opening = " ".join(" ".join(plain).split())
    updated = UPDATED.search(opening)
    if not updated or "Election General Election" not in opening:
        raise ValueError("New York results lack their update time or general election")
    generated = datetime.strptime(" ".join(updated.groups()), "%m/%d/%Y %I:%M:%S %p")
    generated = generated.replace(tzinfo=EASTERN)
    wanted = state_adapter("NY").races
    lines = layout.splitlines()
    starts = [i for i, line in enumerate(lines) if HEADER.match(line)]
    statewide, counties, rows = {}, {}, []
    for index, start in enumerate(starts):
        header = HEADER.match(lines[start])
        race, area = race_name(header[1]), " ".join(header[2].split())
        end = starts[index + 1] if index + 1 < len(starts) else len(lines)
        # The header wraps over a few lines; the column headings ("Graph (by ...") end it.
        heading = next((i for i in range(start, end) if "(by" in lines[i]), None)
        # The registered-voter count can wrap between "Reporting: 55" and "of 55".
        text = " ".join(" ".join(lines[start : heading or start]).split())
        status = heading and REPORTING.search(re.sub(r"Voters: [\d,]+\)", "", text))
        if race not in wanted or not status:
            raise ValueError(f"New York results: unexpected contest {header[1]!r}")
        reporting, total_units = number(status[1]), number(status[2])
        if reporting > total_units:
            raise ValueError(f"{race} {area}: more districts reporting than exist")
        body = lines[heading:end]
        last = next(
            (i for i, line in enumerate(body) if line.strip().startswith("Total Votes")), None
        )
        if last is None:
            raise ValueError(f"{race} {area}: New York block lacks Total Votes")
        found, write_ins = block(body[: last + 1], race, area)
        if area == "All Counties":
            if race in statewide:
                raise ValueError(f"{race}: New York statewide block repeats")
            statewide[race] = (found, write_ins)
            continue
        county = re.sub(r"^Part of ", "", area)
        if (race, county) in counties:
            raise ValueError(f"{race}: New York county {county} repeats")
        counties[(race, county)] = (found, write_ins)
        for name, party, votes in found:
            rows.append(row(race, race, name, name, party, votes, county, reporting, total_units))
        rows.append(row(race, race, WRITE_IN[0], WRITE_IN[1], "", write_ins, county,
                        reporting, total_units))  # fmt: skip
    if set(statewide) != set(wanted):
        raise ValueError("New York results lack a selected contest")
    for race, (found, write_ins) in statewide.items():
        for name, party, votes in found:
            rows.append(row(race, race, name, name, party, votes))
        rows.append(row(race, race, WRITE_IN[0], WRITE_IN[1], "", write_ins))
        places = sorted(county for r, county in counties if r == race)
        verify_scope("NY", race, [name for name, _, _ in found], places)
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        source_update_text=" ".join(updated.groups()),
        source_generated_at=generated.isoformat(),
        party_line_reconciliation="passed",
        contest_total_reconciliation="passed",
    )


# The certified results: the State Board's "Accessible Results" workbook, certified on
# December 9, a sheet per contest. "Governor" has a row per county and a column per party
# line; each "CD <n>" sheet has a row per party line and a column per county (or part of
# one). Both end with Blank, Void and Scattering (write-ins) and their printed totals: by
# county, by party line and by candidate.
ACCESSIBLE = "certified-accessible-results.xlsx"
ELECTION_TITLE = " - General Election - November 3, 2026"
LINE = re.compile(r"(.+?)\s*\(([A-Z]{2,4})\)")
# The workbook writes parties by code: PARTIES' own, but for these.
SHEET_PARTIES = {"VA": "VAF", "TR": "TXR", "QU": "QUN", "OF": "OFP", "KO": "KOP"}
CLOSING_ROWS = ("Blank", "Void", "Scattering")


def party_line(text, race):
    """A column or row heading "Name (PTY)" as (name, party code)."""
    match = LINE.fullmatch(" ".join(str(text).split()))
    if not match:
        raise ValueError(f"{race}: unexpected New York certified heading {text!r}")
    party = SHEET_PARTIES.get(match[2], match[2])
    if party not in PARTIES.values():
        raise ValueError(f"{race}: unexpected New York party line {match[2]!r}")
    # A ticket ("Hochul/ Adams") is written as the election night page writes it.
    return re.sub(r"\s*/\s*", " / ", match[1]), party


def sheet_county(text, table, race):
    """A county heading ("Albany County ", "Part of Suffolk County \\nVote Results")."""
    name = " ".join(str(text).split())
    name = re.sub(r"\s*Vote Results$", "", re.sub(r"^Part of ", "", name))
    name = re.sub(r" County$", "", name)
    # The reviewed roster keeps the election night page's spelling.
    name = {"St. Lawrence": "St.Lawrence"}.get(name, name)
    if table.resolve(name) is None:
        raise ValueError(f"{race}: unexpected New York county {text!r}")
    return name


def votes_cell(value, race, where):
    """A count cell; a blank cell is no votes (the workbook leaves empty Void cells blank)."""
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{race}: New York {where} is not a count")
    return value


def fold(lines, values, race, where):
    """{name: (party, votes)}: each candidate's party lines added up, under its first line."""
    found = {}
    for (name, party), value in zip(lines, values, strict=True):
        first, total = found.get(name, (party, 0))
        found[name] = (first, total + votes_cell(value, race, where))
    return found


def governor_sheet(rows, race, table):
    """{county: ({name: (party, votes)}, scattering)} and the statewide totals, checked."""
    header = rows[1]
    if header[0] != "County" or list(header[-4:]) != [*CLOSING_ROWS, "Total Votes by County"]:
        raise ValueError(f"{race}: unexpected New York certified layout")
    lines = [party_line(h, race) for h in header[1:-4]]
    width = len(header)
    by_county, columns = {}, [0] * (width - 1)
    labels = [r[0] if r else None for r in rows]
    end = labels.index("Total Votes by Party")
    for values in rows[2:end]:
        values = list(values) + [None] * (width - len(values))
        county = sheet_county(values[0], table, race)
        counts = [votes_cell(v, race, county) for v in values[1:]]
        if county in by_county or sum(counts[:-1]) != counts[-1]:
            raise ValueError(f"{race}: New York {county} does not add up or repeats")
        by_county[county] = (fold(lines, counts[: len(lines)], race, county), counts[-2])
        columns = [a + b for a, b in zip(columns, counts, strict=True)]
    printed = list(rows[end][1:]) + [None] * (width - len(rows[end]))
    if [votes_cell(v, race, "Total Votes by Party") for v in printed] != columns:
        raise ValueError(f"{race}: New York counties do not add up to Total Votes by Party")
    statewide = fold(lines, columns[: len(lines)], race, "statewide")
    by_candidate = list(rows[end + 1][1:]) + [None] * (width - len(rows[end + 1]))
    first = {}
    for index, (name, _) in enumerate(lines):
        first.setdefault(name, index)
    for index, value in enumerate(by_candidate[: len(lines)]):
        name = lines[index][0]
        expected = statewide[name][1] if first[name] == index else None
        if value != expected:
            raise ValueError(f"{race}: New York party lines do not add up to {name}'s total")
    # Blank, Void and Scattering repeat their totals by party.
    if [votes_cell(v, race, "Total Votes by Candidate") for v in by_candidate[len(lines) : -1]] != (
        columns[len(lines) : -1]
    ):
        raise ValueError(f"{race}: New York's blank, void and scattering totals disagree")
    if len(rows) != end + 2:
        raise ValueError(f"{race}: unexpected rows after New York's totals")
    return by_county, statewide, columns[-2]


def district_sheet(rows, race, table):
    """The same for a district's sheet, whose rows are party lines and columns counties."""
    header = [h for h in rows[1]]
    if header[0] != "Candidate Name (Party)" or header[-2:] != [
        "Total Votes by Party",
        "Total Votes by Candidate",
    ]:
        raise ValueError(f"{race}: unexpected New York certified layout")
    places = [sheet_county(h, table, race) for h in header[1:-2]]
    if len(set(places)) != len(places):
        raise ValueError(f"{race}: a New York county is listed twice")
    width = len(header)
    body = [list(r) + [None] * (width - len(r)) for r in rows[2:] if r]
    labels = [r[0] for r in body]
    closing = [labels.index(label) for label in CLOSING_ROWS]
    if closing != list(range(closing[0], closing[0] + 3)) or labels[closing[0] + 3 :] != [
        "Total Votes by County"
    ]:
        raise ValueError(f"{race}: unexpected New York certified rows")
    lines = [party_line(label, race) for label in labels[: closing[0]]]
    columns = [0] * len(places)
    first, by_party = {}, []
    for index, values in enumerate(body[: closing[0] + 3]):
        counts = [votes_cell(v, race, labels[index]) for v in values[1 : len(places) + 1]]
        if votes_cell(values[-2], race, "Total Votes by Party") != sum(counts):
            raise ValueError(f"{race}: New York {labels[index]} does not add up by county")
        by_party.append(counts)
        columns = [a + b for a, b in zip(columns, counts, strict=True)]
    printed = body[closing[0] + 3]
    if [votes_cell(v, race, "Total Votes by County") for v in printed[1 : len(places) + 1]] != (
        columns
    ) or votes_cell(printed[-2], race, "Total Votes by County") != sum(columns):
        raise ValueError(f"{race}: New York rows do not add up to Total Votes by County")
    statewide = fold(lines, [sum(c) for c in by_party[: len(lines)]], race, "district")
    for index, (name, _) in enumerate(lines):
        first.setdefault(name, index)
    for index, values in enumerate(body[: closing[0] + 3]):
        name = lines[index][0] if index < len(lines) else None
        expected = statewide[name][1] if name and first[name] == index else None
        if values[-1] != expected:
            raise ValueError(f"{race}: New York party lines do not add up to {name}'s total")
    by_county = {}
    for position, county in enumerate(places):
        found = fold(lines, [c[position] for c in by_party[: len(lines)]], race, county)
        by_county[county] = (found, by_party[closing[2]][position])
    return by_county, statewide, sum(by_party[closing[2]])


def parse_accessible(archive_path, name, source, settings, output, stats, reference=None):
    """The State Board's certified results workbook, every county of every race."""
    from election_pipeline import counties
    from election_pipeline.parsers import certified
    from election_pipeline.parsers.workbook import Workbook
    from election_pipeline.states import state_adapter

    if source.election_date != "2026-11-03" or source.state != "NY":
        raise ValueError("Unsupported New York source/election")
    wanted = state_adapter("NY").races
    table = counties.table("NY")
    sheets = {"NY-ST-GOV": "Governor"} | {f"NY-US-HOU-{n:02}": f"CD {n}" for n in range(1, 27)}
    if set(sheets) != set(wanted):
        raise ValueError("New York's certified sheets do not cover its races")
    # 254 sheets (every office on the ballot), each with its relations and printer settings.
    book = Workbook(certified.read(archive_path, name, settings), settings, max_entries=1000)
    rows = []
    try:
        for race, sheet in sorted(sheets.items()):
            if sheet not in book.sheets:
                raise ValueError(f"New York's certified workbook lacks the {sheet!r} sheet")
            values = book.rows(sheet, max_rows=200, sums=True)
            title = values[0][0] if values and values[0] else ""
            office = (
                "Governor/ Lt. Governor"
                if sheet == "Governor"
                else (f"Representative in Congress - District {sheet[3:]}")
            )
            if " ".join(str(title).split()) != office + ELECTION_TITLE:
                raise ValueError(f"{race}: the sheet is not the 2026 general election's {office}")
            reader = governor_sheet if sheet == "Governor" else district_sheet
            by_county, statewide, scattering = reader(values, race, table)
            for candidate, (party, votes) in statewide.items():
                rows.append(row(race, race, candidate, candidate, party, votes))
            rows.append(row(race, race, WRITE_IN[0], WRITE_IN[1], "", scattering))
            for county, (found, written) in sorted(by_county.items()):
                for candidate, (party, votes) in found.items():
                    rows.append(row(race, race, candidate, candidate, party, votes, county))
                rows.append(row(race, race, WRITE_IN[0], WRITE_IN[1], "", written, county))
            verify_scope("NY", race, list(statewide), sorted(by_county))
    finally:
        book.close()
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        certified_file=name,
        certified_format="ny_accessible_results_xlsx",
        party_line_reconciliation="passed",
        contest_total_reconciliation="passed",
    )


CERTIFIED = {ACCESSIBLE: parse_accessible}
