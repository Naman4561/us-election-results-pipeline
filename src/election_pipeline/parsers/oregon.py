"""Oregon Secretary of State results: statewide and per-county CSV exports.

Oregon's "Statewide and County Exports" page (``export.html``) offers, in CSV format,
a Statewide Export (U.S. Senate and House), a Governor Export, and one export per county
with every contest on that county's ballot. The collector selects the page's own "CSV"
option and clicks each of those links, as a person would.

Checks: the page belongs to this election; statewide rows are single-seat contests with
one ID each; every county file lists only candidates the statewide file lists, under the
same contest ID; and county counts add up exactly to the statewide counts.

Oregon votes by mail and reports precincts as "0 of N" while ballots are counted, so
precinct counts are not stored. Candidates may be nominated by several parties
("Democrat, Working Families"); the first listed party is stored for map colors, as
DEM/REP/LIB/GRN where it is one of those. "Write-in" is published as one line per
contest and kept as a candidate.

The certified file is the Secretary of State's "General Election Abstract of Votes", a PDF
(``certified-abstract.pdf``, ``CERTIFIED`` below): one table for each contest, a row for each
county with the votes of each candidate and "Misc." (the write-ins), and a TOTALS row. It is
read for the contests this election tracks and checked as strictly as the export: every
candidate is one the reviewed roster lists, every county's row is there, and the counties add up
to the TOTALS row. Its rows carry the contest and candidate IDs the export used, so the
certified publication replaces the export's as the same contests and candidates.
"""

import csv
import io
import re
import zipfile

from election_pipeline import parse_report
from election_pipeline.htmltree import Tree
from election_pipeline.parsers.enr_platform import export_target, page_text
from election_pipeline.parsers.readers import row
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.scope import verify_scope
from election_pipeline.parsers.status import results_status

HEADER = (
    "ContestID,ContestName,NominatingParty,PartyCode,AreaType,AreaNum,OfficeSeqNo,BallotOrder,"
    "CandidateID,CandidateName,CurrentDateTime,VoteFor,CandidateVotes,CandidatePercentage,"
    "PrecinctsReporting"
).split(",")
CHANGE_MEMBERS = ("export.html",)
CSV_OPTION = {"ctl00$MainContent$rblTypes": "1"}
STATEWIDE = {"statewide.csv": "Statewide Export", "governor.csv": "Governor Export"}


def member(county):
    return "county-" + county.lower().replace(" ", "-") + ".csv"


def exports(paths, source):
    from election_pipeline.platforms import enr

    counties = enr(source).counties
    page = paths["export.html"].read_text(encoding="utf-8", errors="replace")
    plan = [
        (name, "export.html", export_target(page, link_text=label), CSV_OPTION)
        for name, label in STATEWIDE.items()
    ]
    plan += [
        (member(county), "export.html", export_target(page, link_text=county), CSV_OPTION)
        for county in counties
    ]
    return plan


def records(raw, label):
    text = raw.decode("utf-8-sig")
    if "\x00" in text:
        raise ValueError(f"{label} contains NUL bytes")
    reader = csv.reader(io.StringIO(text), strict=True)
    if next(reader, []) != HEADER:
        raise ValueError(f"Unexpected Oregon CSV header in {label}")
    for line, values in enumerate(reader, 2):
        if len(values) == len(HEADER) + 1 and values[-1] == "":
            values.pop()
        if len(values) != len(HEADER) or line > 100_000:
            raise ValueError(f"Unexpected Oregon field count in {label}")
        values = dict(zip(HEADER, (" ".join(v.split()) for v in values)))
        for field in ("ContestID", "CandidateID", "CandidateVotes"):
            if not re.fullmatch(r"0|[1-9][0-9]{0,11}", values[field]):
                raise ValueError(f"{label}: {field} must be a nonnegative integer")
        yield values


def party_of(nominating):
    """The first party a candidate is nominated by."""
    return nominating.split(",")[0].strip()


def selected(raw, label, site, wanted):
    """{race: (contest ID, {candidate ID: (name, nominating parties, votes)})}."""
    found = {}
    for values in records(raw, label):
        race = site.race(values["ContestName"])
        if race not in wanted:
            continue
        if values["VoteFor"] != "1":
            raise ValueError(f"{race}: not a single-seat Oregon contest")
        identity, candidates = found.setdefault(race, (values["ContestID"], {}))
        if identity != values["ContestID"]:
            raise ValueError(f"{race}: multiple Oregon contest IDs in {label}")
        entry = (values["CandidateName"], values["NominatingParty"], int(values["CandidateVotes"]))
        if not entry[0] or candidates.get(values["CandidateID"], entry) != entry:
            raise ValueError(f"{race}: conflicting Oregon candidate rows in {label}")
        candidates[values["CandidateID"]] = entry
    return found


def update_text(page, site, source):
    """The page's update time, and whether it labels the results official."""
    body = page_text(page)
    if (
        site.page_identity not in body
        or site.page_election not in body
        or "Statewide and County Exports" not in body
    ):
        raise ValueError("Oregon export page belongs to another election")
    year = source.election_date[:4]
    found = set(
        re.findall(
            rf"Results last updated: ([0-9]{{1,2}}/[0-9]{{1,2}}/{year} \| "
            r"[0-9]{1,2}:[0-9]{2} [AP]M PT)",
            body,
        )
    )
    if len(found) != 1:
        raise ValueError("Oregon export page lacks one update time")
    links = {" ".join(a.text.split()) for a in Tree(page).root.find("a")}
    if not set(site.counties) <= links:
        raise ValueError("Oregon export page lacks a county export")
    return found.pop(), results_status(body, site.status_label, site.name)


def parse(archive_path, source, settings, output, stats, reference=None):
    from election_pipeline.platforms import enr
    from election_pipeline.states import state_adapter

    site = enr(source)
    if source.format != "bundle":
        raise ValueError("Unsupported Oregon source/election")
    wanted = state_adapter(source.state).races
    with zipfile.ZipFile(archive_path) as archive:
        updated, final = update_text(
            archive.read("export.html").decode("utf-8", errors="replace"), site, source
        )
        official = {}
        for name in STATEWIDE:
            for race, value in selected(archive.read(name), name, site, wanted).items():
                if race in official:
                    raise ValueError(f"{race}: appears in more than one Oregon statewide file")
                official[race] = value
        counties = {
            c: selected(archive.read(member(c)), member(c), site, wanted) for c in site.counties
        }
    if set(official) != set(wanted):
        raise ValueError("Oregon statewide exports lack a selected contest")
    rows = []
    for race, (identity, candidates) in official.items():
        for candidate, (name, nominating, votes) in candidates.items():
            rows.append(
                row(race, identity, candidate, name, site.party(party_of(nominating)), votes)
            )
        places = []
        for county, found in counties.items():
            if race not in found:
                continue
            local_identity, local = found[race]
            if local_identity != identity:
                raise ValueError(f"{race} {county}: county file uses another contest ID")
            places.append(county)
            for candidate, (name, nominating, votes) in local.items():
                if candidates.get(candidate, (None, None))[:2] != (name, nominating):
                    raise ValueError(f"{race} {county}: candidate differs from statewide file")
                rows.append(
                    row(
                        race,
                        identity,
                        candidate,
                        name,
                        site.party(party_of(nominating)),
                        votes,
                        county=county,
                    )
                )
        verify_scope(source.state, race, list(candidates), places)
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        source_update_text=updated,
        **parse_report.fields(final),
        contest_total_reconciliation="passed",
    )


ABSTRACT = "certified-abstract.pdf"
ABSTRACT_TITLE = "November 3, 2026, General Election Abstract of Votes"
# Printed on every page above the tables; not part of any of them.
PAGE_HEAD = (ABSTRACT_TITLE, "** Elected", "Key |", "(R) Republican")
DISTRICT = re.compile(r"[1-9][0-9]?(?:st|nd|rd|th) District")
ABSTRACT_ROW = re.compile(r"([A-Za-z][A-Za-z .'-]*?) ([0-9][0-9,]*(?: [0-9][0-9,]*)*)")
CANDIDATE = re.compile(r"\s*(?:\*\*\s*)?([^*]+?)\s*\(([A-Z]{1,3})\)")
# The party each letter stands for, as the export named it (config/parties.toml, [enr.OR]).
ABSTRACT_PARTIES = {
    "D": "Democrat",
    "R": "Republican",
    "L": "Libertarian",
    "PG": "Pacific Green",
    "P": "Progressive",
}
WRITE_IN = ("9901", "Write-in")
# Each tracked contest's ID and its candidates' IDs in the export, so the same contest and the
# same candidate keep one identity from the election-night feed to the certified abstract.
ABSTRACT_CONTESTS = {
    "US Senator": (
        "300038695",
        {
            "Jeff Merkley": "300060093",
            "David Brock Smith": "300060094",
            "Chris Henry": "300060095",
            "Gary Lyndon Dye": "300060584",
        },
    ),
    "US Representative, 1st District": (
        "300038696",
        {
            "Suzanne Bonamici": "300024797",
            "Barbara J Kahl": "300060170",
        },
    ),
    "US Representative, 2nd District": (
        "300038697",
        {
            "Chris Beck": "300060172",
            "Cliff Bentz": "300060173",
        },
    ),
    "US Representative, 3rd District": (
        "300038698",
        {
            "Maxine E Dexter": "300060178",
            "Loran Ayles": "300060177",
        },
    ),
    "US Representative, 4th District": (
        "300038699",
        {
            "Val Hoyle": "300060180",
            "Justin Filip": "300060181",
            "Monique DeSpain": "300060179",
        },
    ),
    "US Representative, 5th District": (
        "300038700",
        {
            "Janelle S Bynum": "300046872",
            "Andrea Townsend": "300060183",
            "Patti Adair": "300060182",
        },
    ),
    "US Representative, 6th District": (
        "300038701",
        {
            "Andrea Salinas": "100084021",
            "David Russ": "300060184",
        },
    ),
    "Governor": (
        "300038702",
        {
            "Tina Kotek": "100084063",
            "Brett Smith": "300060194",
            "Christine Drazan": "300060193",
        },
    ),
}


def abstract_tables(lines):
    """[(title, [(candidate name, party letter)], {place: [votes], "TOTALS": [votes]})]: the
    abstract's tables as printed. A table is a heading (an office, then a district for some), the
    line "County", the candidates' headers ending in "Misc.", the rows and the TOTALS row."""
    # ``skipping``: False, or "header" / "rows" inside a contest this election does not track.
    tables, office, heading, header, current, skipping = [], None, [], None, None, False
    for line in lines:
        if line.startswith(PAGE_HEAD):
            continue
        if skipping == "header":  # a contest this election does not track: its headers, then rows
            skipping = "rows" if line.endswith("Misc.") else "header"
            continue
        if skipping == "rows":
            if ABSTRACT_ROW.fullmatch(line):
                continue
            skipping = False  # the next heading (a contest that is one county has no TOTALS row)
        if header is not None:  # in the candidates' headers, up to "Misc."
            header.append(line)
            if line.endswith("Misc."):
                text = " ".join(" ".join(header).split()).removesuffix("Misc.").strip()
                found = [(" ".join(m[1].split()), m[2]) for m in CANDIDATE.finditer(text)]
                if not found or CANDIDATE.sub("", text).strip():
                    raise ValueError(f"Oregon abstract: unreadable candidates {text!r}")
                current["candidates"] = found
                header = None
            continue
        if line == "County":
            if not heading:
                raise ValueError("Oregon abstract: a table has no heading")
            if not DISTRICT.fullmatch(heading[0]):
                office, heading = heading[0], heading[1:]
            title = ", ".join([office, *heading]) if office else None
            if title not in ABSTRACT_CONTESTS:
                skipping, heading = "header", []
                continue
            current = {"title": title, "candidates": None, "rows": {}}
            tables.append(current)
            header, heading = [], []
            continue
        match = ABSTRACT_ROW.fullmatch(line) if current is not None else None
        if match:
            place = match[1]
            if place in current["rows"]:
                raise ValueError(f"Oregon abstract: {current['title']} lists {place} twice")
            current["rows"][place] = [int(v.replace(",", "")) for v in match[2].split()]
            if place == "TOTALS":
                current = None
            continue
        if current is not None:
            raise ValueError(f"Oregon abstract: unexpected line {line!r} in {current['title']}")
        heading.append(line)
    if header is not None or current is not None or skipping == "header":
        raise ValueError("Oregon abstract ends inside a table")
    return tables


def parse_abstract(archive_path, name, source, settings, output, stats, reference=None):
    """The certified abstract of votes, for the contests this election tracks."""
    from election_pipeline.parsers import certified
    from election_pipeline.parsers.local import pdf
    from election_pipeline.platforms import enr
    from election_pipeline.states import state_adapter

    if source.election_date != "2026-11-03" or source.state != "OR":
        raise ValueError("Unsupported Oregon source/election")
    site = enr(source)
    raw = certified.read(archive_path, name, settings)
    pages = pdf.pages(
        raw, "Oregon abstract", max_pages=60, max_chars=2_000_000, max_bytes=5_000_000
    )
    if any(not page.lstrip().startswith(ABSTRACT_TITLE) for page in pages):
        raise ValueError("Oregon abstract: not the November 3, 2026 general election abstract")
    lines = [" ".join(t.split()) for p in pages for t in p.splitlines() if t.strip()]
    wanted = state_adapter(source.state).races
    found = {}
    for table in abstract_tables(lines):
        title = table["title"]
        race = site.race(title)
        if race not in wanted:
            continue
        if race in found:
            raise ValueError(f"{race}: appears in more than one Oregon abstract table")
        found[race] = table
    if set(found) != set(wanted):
        raise ValueError("Oregon abstract lacks a selected contest")
    rows = []
    for race, table in found.items():
        identity, ids = ABSTRACT_CONTESTS[table["title"]]
        names = [n for n, _ in table["candidates"]]
        if sorted(names) != sorted(ids):
            raise ValueError(f"{race}: Oregon abstract candidates differ from the reviewed ones")
        choices = [
            (ids[n], n, site.party(ABSTRACT_PARTIES[p]) if p in ABSTRACT_PARTIES else None)
            for n, p in table["candidates"]
        ]
        if any(party is None for _, _, party in choices):
            raise ValueError(f"{race}: Oregon abstract has a party it does not know")
        choices.append((*WRITE_IN, ""))
        totals = table["rows"].pop("TOTALS", None)
        places = table["rows"]
        if totals is None or not places:
            raise ValueError(f"{race}: Oregon abstract has no TOTALS row or no county")
        if any(len(v) != len(choices) for v in (totals, *places.values())):
            raise ValueError(f"{race}: Oregon abstract row has the wrong number of columns")
        if not set(places) <= set(site.counties):
            raise ValueError(f"{race}: Oregon abstract names an unknown county")
        for column, (candidate, choice, party) in enumerate(choices):
            if sum(v[column] for v in places.values()) != totals[column]:
                raise ValueError(f"{race} {choice}: counties do not add up to the TOTALS row")
            rows.append(row(race, identity, candidate, choice, party, totals[column]))
            for place, values in places.items():
                rows.append(
                    row(race, identity, candidate, choice, party, values[column], county=place)
                )
        verify_scope(source.state, race, [c[0] for c in choices], list(places))
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        certified_file=name,
        certified_format="or_abstract_pdf",
        contest_total_reconciliation="passed",
    )


CERTIFIED = {ABSTRACT: parse_abstract}
