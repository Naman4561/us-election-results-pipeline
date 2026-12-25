"""Kentucky State Board of Elections: its results pages, saved by hand.

The live results feed (parsers/ky.py) and its data files refuse automated clients since
election week, so the operator saves, from the browser, the Statewide results page with
one race's "County Results" view open, once for each race (as a single-file web page,
MHTML), and imports the seven pages unchanged as one zip (``results.zip``; members
``KY-SEN.mhtml`` and ``KY-01.mhtml`` to ``KY-06.mhtml``: names saved pages have always had,
whatever the races' contest ids are).

Each page holds every contest's statewide totals and its race's votes by county. Every
page must be the same update of the same election; each race's counties must add up,
candidate by candidate, to its statewide totals; and its counties must be the reviewed
ones. Party IDs are the feed's own party list (captured Nov 3, 2026). The page's "Last
Update" time is the report time. The pages give totals only.
"""

import email
import io
import re
import zipfile
from datetime import datetime, timedelta, timezone
from html import unescape

from election_pipeline import contests, parse_report
from election_pipeline.parsers.readers import formatted_count, row
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.scope import verify_scope
from election_pipeline.platforms import kentucky, party_names


def member_name(race):
    """The name of a race's saved page in the import zip: ``KY-SEN.mhtml``, ``KY-01.mhtml``.
    These are the names the pages were saved and stored under, so they are not the race's
    contest id."""
    return f"{contests.legacy(race)}.mhtml"


# The feed's PoliticalParties list (PartyId -> Abbreviation), from its Nov 3 capture.
PARTIES = party_names("KY")
WRITE_IN = ("write-in", "Write-in")
EASTERN = timezone(timedelta(hours=-5))
MAX_BYTES = 40_000_000
HEAD = "<!--Table Heading Container-->"
ROW = re.compile(
    r'<div class="divTableRow resultTableRow(?: collapsible)?"(?: style="[^"]*")? '
    r'partyid="(\d*)">\s*<div class="divTableCell candidateCell">\s*([^<]*?)\s*</div>'
    r'(?:(?!resultTableRow).)*?<div class="divTableCell dataCell">\s*([\d,]+) - \d+% of '
    r"reported votes\s*</div>",
    re.S,
)


def display(name):
    """A ballot name ("Morgan McGARVEY") as the name is written ("Morgan McGarvey")."""
    name = " ".join(unescape(name).split())
    return re.sub(r"([A-Z])([A-Z]+)", lambda m: m[1] + m[2].lower(), name)


def lines(html, where):
    """A results table's (party ID, ballot name, votes) rows, every row accounted for."""
    found = [
        (party, unescape(name), formatted_count(votes)) for party, name, votes in ROW.findall(html)
    ]
    if not found or len(found) != html.count("resultTableRow"):
        raise ValueError(f"Kentucky {where}: unreadable results rows")
    return found


def page(raw, member, site):
    """The saved Statewide page's HTML."""
    message = email.message_from_bytes(raw)
    pages = [
        part
        for part in message.walk()
        if part.get_content_type() == "text/html" and part["Content-Location"] == site.page
    ]
    if len(pages) != 1:
        raise ValueError(f"Kentucky {member} is not a saved Statewide results page")
    return pages[0].get_payload(decode=True).decode(pages[0].get_content_charset() or "utf-8")


def read(html, member, site):
    """(race, update time, reporting text, statewide rows, {county: rows}) of one page."""
    if (
        "ALL RESULTS ARE UNOFFICIAL" not in html
        or site.page_date not in html
        or f">{site.page_election}" not in html
    ):
        raise ValueError(f"Kentucky {member} belongs to another election or status")
    updates = set(re.findall(r"Last Update: ([0-9/]+ [0-9:]+ [AP]M)", html))
    reporting = set(re.findall(r"Counties Reporting: (\d+ / \d+)", html))
    if len(updates) != 1 or len(reporting) != 1:
        raise ValueError(f"Kentucky {member} lacks one update time")
    start = html.find('id="myModal"')
    if start < 0 or html.find(HEAD) < start:
        raise ValueError(f"Kentucky {member} has no county results open")
    modal, rest = html[start : html.find(HEAD)], html[html.find(HEAD) :]
    titles = re.findall(r"<h3[^>]*>(.*?)</h3>", modal, re.S)
    if len(titles) != 1:
        raise ValueError(f"Kentucky {member} has no single race's county results")
    title = " ".join(unescape(titles[0]).split())
    race = site.race(title)
    if race is None or member_name(race) != member:
        raise ValueError(f"Kentucky {member} holds {title!r}")
    counties = {}
    for chunk in modal.split('<div class="divTableHeadCell">')[1:]:
        county = " ".join(unescape(chunk[: chunk.find("<")]).split())
        if not county or county in counties:
            raise ValueError(f"{race}: missing or repeated Kentucky county {county!r}")
        counties[county] = lines(chunk, f"{race} {county}")
    statewide = []
    for block in rest.split(HEAD)[1:]:
        heading = re.search(r'divTableHeadCell" style="width:60%">(.*?)<span', block, re.S)
        if heading and site.race(" ".join(unescape(heading[1]).split())) == race:
            statewide.append(lines(block, f"{race} statewide"))
    if len(statewide) != 1:
        raise ValueError(f"{race}: Kentucky statewide totals missing or repeated")
    return race, updates.pop(), reporting.pop(), statewide[0], counties


def parse(archive_path, source, settings, output, stats, reference=None):
    from election_pipeline.states import state_adapter

    site = kentucky(source)
    if site.source_kind != "saved_pages":
        raise ValueError("Unsupported Kentucky source/election")
    with zipfile.ZipFile(archive_path) as archive:
        raw = archive.read(source.primary_filename)
    wanted = state_adapter(source.state).races
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        entries = bundle.infolist()
        if {e.filename for e in entries} != {member_name(race) for race in wanted} or any(
            e.file_size > MAX_BYTES or e.flag_bits & 1 for e in entries
        ):
            raise ValueError("Kentucky import needs one saved page per race, and only those")
        pages = [
            read(page(bundle.read(e.filename), e.filename, site), e.filename, site) for e in entries
        ]
    if len({(update, reporting) for _, update, reporting, _, _ in pages}) != 1:
        raise ValueError("Kentucky pages are from different updates; save them again together")
    rows = []
    for race, _, _, statewide, counties in sorted(pages):
        choices = {}
        for party, name, _ in statewide:
            if name == "Write-In" and party == "":
                choices[name] = (*WRITE_IN, "")
            elif party in PARTIES and name not in choices:
                choices[name] = (name, display(name), PARTIES[party])
            else:
                raise ValueError(f"{race}: unexpected Kentucky candidate {name!r}")
        sums = dict.fromkeys(choices, 0)
        for county, found in sorted(counties.items()):
            # Each table lists its leader first, so the order differs by county.
            listed = [(p, n) for p, n, _ in found]
            if len(listed) != len(set(listed)) or set(listed) != {(p, n) for p, n, _ in statewide}:
                raise ValueError(f"{race}: {county} lists other candidates")
            for _, name, votes in found:
                key, shown, party = choices[name]
                sums[name] += votes
                rows.append(row(race, race, key, shown, party, votes, county))
        if sums != {name: votes for _, name, votes in statewide}:
            raise ValueError(f"{race}: Kentucky counties do not add up to the statewide totals")
        for _, name, votes in statewide:
            key, shown, party = choices[name]
            rows.append(row(race, race, key, shown, party, votes))
        names = [shown for key, shown, _ in choices.values() if key != WRITE_IN[0]]
        verify_scope(source.state, race, names, sorted(counties))
    _, update, reporting, _, _ = pages[0]
    generated = datetime.strptime(update, "%m/%d/%Y %I:%M:%S %p").replace(tzinfo=EASTERN)
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        source_update_text=f"Last Update: {update}; counties reporting {reporting}",
        source_generated_at=generated.isoformat(),
        # Saved results pages carry no official marker; certification is attested.
        **parse_report.fields(parse_report.NOT_STATED),
        contest_total_reconciliation="passed",
    )


# The certified results: the Secretary of State's "Certification of Vote Totals", "Official
# 2026 General Election Results", an office's cover page and then its races. A race is its
# heading ("United States Senator", "1st Congressional District"), a row of parties, each
# candidate's name over two lines (given names, then the surname in capitals, as the
# ballot prints it), a row per county and "Total Votes"; then the parties and names again.
# Write-in candidates (the "Write-In" columns) are kept as one "Write-in" line.
VOTE_TOTALS = "certified-vote-totals.pdf"
TOTALS_PAGES = 400
CERTIFIED_PARTIES = {
    "Republican Party": "REP",
    "Democratic Party": "DEM",
    "Libertarian Party": "LIB",
    "Kentucky Party": "KEN",
    "Independent": "IND",
    "Write-In": None,
}
PARTY_RUN = re.compile("|".join(re.escape(p) for p in CERTIFIED_PARTIES))
DISTRICT = re.compile(r"(\d)(?:st|nd|rd|th) Congressional District")
PAGE_HEAD = "Commonwealth of Kentucky"


def certified_race(line):
    if line == "United States Senator":
        return "KY-US-SEN-2"
    if found := DISTRICT.fullmatch(line):
        return f"KY-US-HOU-{int(found[1]):02}"
    return None


def vote_tables(lines):
    """{race: (parties, ballot names, {county: votes}, totals)} for the federal races."""
    tables, race, index = {}, None, 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if line == "For the office of":
            race = None  # an office's cover: its title follows, and its races after it
            continue
        if (heading := certified_race(line)) is not None:
            race = heading
            continue
        parties = PARTY_RUN.findall(line)
        if race is None or not parties or PARTY_RUN.sub("", line).strip():
            continue
        if race in tables:
            raise ValueError(f"{race}: Kentucky's certified results list it twice")
        names = lines[index : index + 2 * len(parties)]
        index += 2 * len(parties)
        ballot = [f"{names[i]} {names[i + 1]}" for i in range(0, len(names), 2)]
        count = rf"(?:[\d,]+ ){{{len(parties) - 1}}}[\d,]+"
        counties, totals = {}, None
        while index < len(lines) and totals is None:
            line = lines[index]
            index += 1
            if line.startswith(PAGE_HEAD):
                continue
            # A page the table runs on from ends by repeating its parties and names.
            if PARTY_RUN.findall(line) == parties and lines[index : index + len(names)] == names:
                index += len(names)
                continue
            if (found := re.fullmatch(rf"Total Votes ({count})", line)) is not None:
                totals = [formatted_count(v) for v in found[1].split()]
            elif (found := re.fullmatch(rf"([A-Z][A-Za-z.' ]*?) ({count})", line)) is not None:
                if found[1] in counties:
                    raise ValueError(f"{race}: Kentucky's {found[1]} is listed twice")
                counties[found[1]] = [formatted_count(v) for v in found[2].split()]
            else:
                raise ValueError(f"{race}: unexpected Kentucky certified line {line!r}")
        if totals is None:
            raise ValueError(f"{race}: Kentucky's table lacks Total Votes")
        if [sum(v[i] for v in counties.values()) for i in range(len(parties))] != totals:
            raise ValueError(f"{race}: Kentucky's counties do not add up to Total Votes")
        tables[race] = (parties, ballot, counties, totals)
        race = None
    return tables


def totals_lines(raw, settings):
    """The certification's text lines, after checking it is the 2026 general's."""
    from election_pipeline.parsers.local import pdf

    pages = pdf.pages(raw, "Kentucky vote totals", max_pages=TOTALS_PAGES,
                      max_chars=settings.max_uncompressed_bytes)  # fmt: skip
    lines = [" ".join(x.split()) for page in pages for x in page.splitlines()]
    lines = [x for x in lines if x]
    opening = " ".join(lines[:6])
    if not all(p.splitlines()[0].strip().startswith(PAGE_HEAD) for p in pages if p.strip()) or (
        "Official 2026 General Election Results" not in opening or "November 3, 2026" not in opening
    ):
        raise ValueError("Kentucky's file is not the official 2026 general election results")
    return lines


def parse_vote_totals(archive_path, name, source, settings, output, stats, reference=None):
    """The certified Senate and House, every county of every race."""
    from election_pipeline.parsers import certified
    from election_pipeline.states import state_adapter

    if source.election_date != "2026-11-03" or source.state != "KY":
        raise ValueError("Unsupported Kentucky source/election")
    raw = certified.read(archive_path, name, settings)
    wanted = state_adapter("KY").races
    tables = vote_tables(totals_lines(raw, settings))
    if set(tables) != set(wanted):
        raise ValueError("Kentucky's certified results lack a federal race")
    rows = []
    for race, (parties, ballot, counties, totals) in sorted(tables.items()):
        columns = []
        for party, printed in zip(parties, ballot, strict=True):
            code = CERTIFIED_PARTIES[party]
            if code is not None and code not in PARTIES.values():
                raise ValueError(f"{race}: unexpected Kentucky party {party!r}")
            columns.append(None if code is None else (printed, display(printed), code))
        if len({c[0] for c in columns if c}) != len([c for c in columns if c]):
            raise ValueError(f"{race}: a Kentucky candidate is listed twice")

        def emit(values, county=None):
            for column, votes in zip(columns, values, strict=True):
                if column is not None:
                    key, shown, code = column
                    rows.append(row(race, race, key, shown, code, votes, county))
            if None in columns:
                written = sum(v for c, v in zip(columns, values, strict=True) if c is None)
                rows.append(row(race, race, WRITE_IN[0], WRITE_IN[1], "", written, county))

        emit(totals)
        for county, values in sorted(counties.items()):
            emit(values, county)
        verify_scope("KY", race, [c[1] for c in columns if c], sorted(counties))
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        certified_file=name,
        certified_format="ky_certification_of_vote_totals_pdf",
        contest_total_reconciliation="passed",
    )
