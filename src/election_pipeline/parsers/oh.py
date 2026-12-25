"""Ohio's published IEEE/NIST 1622 XML, preserving one row per ticket selection."""

import re
import zipfile

from election_pipeline import contests
from election_pipeline.parsers.readers import integer, party, row, text, xml
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.scope import verify_scope
from election_pipeline.states import state_adapter


def indexed(elements):
    result = {}
    for element in elements:
        identity = text(element.get("ObjectId"), "XML object ID")
        if identity in result:
            raise ValueError("Duplicate Ohio XML object ID")
        result[identity] = element
    return result


def english(element):
    if element is None:
        raise ValueError("Missing Ohio name element")
    values = element.findall("LanguageString")
    matches = [n.text for n in values if n.get("Language") == "en"]
    if len(matches) != 1:
        raise ValueError("Missing/duplicate Ohio English name")
    return text(matches[0])


def race_name(name):
    if name in {"U.S. Senator", "Governor and Lieutenant Governor"}:
        return {"U.S. Senator": "OH-US-SEN-3", "Governor and Lieutenant Governor": "OH-ST-GOV"}[
            name
        ]
    match = re.fullmatch(r"Representative to Congress - District (\d{2})", name)
    return f"OH-US-HOU-{int(match[1]):02}" if match else None


def parse(archive_path, source, settings, output, stats, reference=None):
    if source.format != "bundle" or source.election_date != "2026-11-03":
        raise ValueError("Unsupported Ohio source/election")
    with zipfile.ZipFile(archive_path) as archive:
        root = xml(archive.read(source.primary_filename))
    elections = root.findall("Election")
    if (
        root.tag != "ElectionReport"
        or root.get("IssuerAbbreviation") != "OH"
        or root.get("Format") != "SummaryContest"
        or len(elections) != 1
        or elections[0].get("Date") != source.election_date
        or elections[0].get("Type") != "General"
    ):
        raise ValueError("Wrong Ohio election/report")
    units = indexed(root.findall("GpUnitCollection/GpUnit"))
    candidates = indexed(elections[0].findall("CandidateCollection/Candidate"))
    parties = indexed(root.findall("PartyCollection/Party"))
    county_units = {
        k: u
        for k, u in units.items()
        if u.get("Type") == "County" and u.get("IsElectoralDistrict") == "false"
    }
    if len(county_units) != 88:
        raise ValueError("Ohio must identify all 88 counties")
    rows, seen = [], set()
    for contest in elections[0].findall("ContestCollection/Contest"):
        race = race_name(contest.get("Name", ""))
        if race not in state_adapter("OH").races:
            continue
        if (
            race in seen
            or contest.get("VotesAllowed") != "1"
            or contest.get("NumberElected") != "1"
        ):
            raise ValueError("Duplicate/multi-selection Ohio contest")
        seen.add(race)
        scope = text(contest.findtext("JurisdictionalScopeId"))
        if units[scope].get("Type") != (
            "Congressional" if contests.parse(race).district is not None else "State"
        ):
            raise ValueError("Ohio contest has wrong jurisdictional scope")
        coverage = None
        for selection in contest.findall("BallotSelection"):
            refs = selection.findall("CandidateId")
            if not refs:
                raise ValueError("Missing Ohio selection candidate")
            people = [candidates[text(c.text)] for c in refs]
            top = [c for c in people if c.get("IsTopTicket") != "false"]
            if len(top) != 1:
                raise ValueError("Ohio ticket requires exactly one leading candidate")
            chosen = top[0]
            affiliations = [text(c.findtext("PartyId")) for c in people]
            if len(set(affiliations)) != 1:
                raise ValueError("Ohio ticket parties disagree")
            affiliation = party(parties[affiliations[0]].get("Abbreviation", ""))
            name = english(chosen.find("BallotName"))
            cells, counties = {}, set()
            for vote in selection.findall("VoteCountsCollection/VoteCounts"):
                if vote.get("Type") != "Total":
                    raise ValueError("Unexpected Ohio vote type; refusing possible double counting")
                unit = text(vote.findtext("GpUnitId"))
                if unit in cells:
                    raise ValueError("Duplicate Ohio geographic vote cell")
                cells[unit] = integer(text(vote.get("Count")), "Ohio votes")
                if unit != scope:
                    if unit not in county_units:
                        raise ValueError("Unexpected Ohio vote geography")
                    counties.add(text(units[unit].get("Name"), "Ohio county name").upper())
                rows.append(
                    row(
                        race,
                        contest.get("ObjectId"),
                        selection.get("ObjectId"),
                        name,
                        affiliation,
                        cells[unit],
                        county=""
                        if unit == scope
                        else text(units[unit].get("Name"), "Ohio county name").upper(),
                    )
                )
            if (
                scope not in cells
                or not counties
                or (race in {"OH-US-SEN-3", "OH-ST-GOV"} and len(counties) != 88)
            ):
                raise ValueError("Missing Ohio official total or county coverage")
            if coverage is not None and coverage != counties:
                raise ValueError("Ohio candidate county coverage differs")
            coverage = counties
        verify_scope(
            "OH", race, [s.get("ObjectId") for s in contest.findall("BallotSelection")], coverage
        )
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        source_update_text=text(root.get("GeneratedDate")),
        source_status=text(root.get("Status")),
        contest_total_reconciliation="not_available",
    )


# The certified results: the Secretary of State's official canvass workbook ("November 3,
# 2026 General Official Canvass", statewide-races-summary.xlsx, amended Dec 6). Each sheet
# has a row per county and a column per candidate; row 1 names each office above its first
# column, row 2 the candidates ("Name (D)", a write-in "Name (WI)*", a candidate without a
# party "Name"), row 3 the Total and row 4 the Percentage. A district's columns print 0 for
# a county outside it. The Master sheet repeats every race and must agree.
CANVASS = "certified-canvass.xlsx"
CANVASS_TITLE = "November 3, 2026 General Official Canvass"
CANVASS_SHEETS = ("Statewide Offices", "U.S. Congress")
CANVASS_COLUMNS = [
    "County Name",
    "Region Name",
    "Media Market",
    "Registered Voters",
    "Ballots Counted",
    "Official Voter Turnout",
]
HEADING = re.compile(r"(.+?)(?: \(([A-Z]|WI)\)(\*?))?")
# The workbook's party letters, as the XML's party abbreviations; a candidate the workbook
# prints without one is one of the XML's other designations.
CANVASS_PARTIES = {"D": {"DEM"}, "R": {"REP"}, "L": {"LIB"}, "WI": {"Write-in"}}
OTHER_PARTIES = {"Indep", "Nonprtycan", "Other-part"}
# The XML's contest and selection IDs, which the reviewed roster pins, by the workbook's
# heading: (selection ID, the XML's ballot name, its party abbreviation).
CANVASS_CONTESTS = {
    "OH-ST-GOV": "_55A742EA542A09A3E0633390EE0AE290",
    "OH-US-HOU-01": "_55A742EA574909A3E0633390EE0AE290",
    "OH-US-HOU-02": "_55A742EA574F09A3E0633390EE0AE290",
    "OH-US-HOU-03": "_55A742EA570C09A3E0633390EE0AE290",
    "OH-US-HOU-04": "_55A742EA578509A3E0633390EE0AE290",
    "OH-US-HOU-05": "_55A742EA573509A3E0633390EE0AE290",
    "OH-US-HOU-06": "_55A742EA576209A3E0633390EE0AE290",
    "OH-US-HOU-07": "_55A742EA571A09A3E0633390EE0AE290",
    "OH-US-HOU-08": "_55A742EA574109A3E0633390EE0AE290",
    "OH-US-HOU-09": "_55A742EA577809A3E0633390EE0AE290",
    "OH-US-HOU-10": "_55A742EA571009A3E0633390EE0AE290",
    "OH-US-HOU-11": "_55A742EA571609A3E0633390EE0AE290",
    "OH-US-HOU-12": "_55A742EA572109A3E0633390EE0AE290",
    "OH-US-HOU-13": "_55A742EA572F09A3E0633390EE0AE290",
    "OH-US-HOU-14": "_55A742EA576F09A3E0633390EE0AE290",
    "OH-US-HOU-15": "_55A742EA570209A3E0633390EE0AE290",
    "OH-US-SEN-3": "_55A742EA56A709A3E0633390EE0AE290",
}
CANVASS_SELECTIONS = {
    "OH-ST-GOV": {
        "Amy Acton and David Pepper": ("_BS55A742EA5F7909A3E0633390EE0AE290", "Amy Acton", "DEM"),
        "Timothy Grady and Andrea Neutzling": (
            "_BS59F4F0CBC2572408E0633390EE0A0E4A",
            "Timothy Grady",
            "Write-in",
        ),
        "Heather Hill and Patrick Manley": (
            "_BS576292D859D073A6E0633390EE0A943A",
            "Heather Hill",
            "Write-in",
        ),
        "Don Kissick and James L. Mills": (
            "_BS59434A42701E7F04E0633390EE0A7DE4",
            "Don Kissick",
            "LIB",
        ),
        "Vivek Ramaswamy and Robert A. McColley": (
            "_BS55A742EA542B09A3E0633390EE0AE290",
            "Vivek Ramaswamy",
            "REP",
        ),
        "Renea Turner and Jalen Turner": (
            "_BS59F4F0CBC2B12408E0633390EE0A0E4A",
            "Renea Turner",
            "Write-in",
        ),
    },
    "OH-US-SEN-3": {
        "Sherrod Brown": ("_BS55A742EA61EF09A3E0633390EE0AE290", "Sherrod Brown", "DEM"),
        "Stephen Faris": ("_BS59F4DEB13FEC0F04E0633390EE0A01BC", "Stephen Faris", "Write-in"),
        "Anthony Holliman": (
            "_BS59F4DEB140460F04E0633390EE0A01BC",
            "Anthony Holliman",
            "Write-in",
        ),
        "Jon Husted": ("_BS55A742EA56A809A3E0633390EE0AE290", "Jon Husted", "REP"),
        "Greg Levy": ("_BS5993067779935D6FE0633390EE0ADD86", "Greg Levy", "Other-part"),
        "William B. Redpath": ("_BS55A742EA672809A3E0633390EE0AE290", "William Redpath", "LIB"),
        "Timothy Telymonde": (
            "_BS576274EE440573A4E0633390EE0A591D",
            "Timothy Telymonde",
            "Write-in",
        ),
    },
    "OH-US-HOU-01": {
        "Eric Conroy": ("_BS55A742EA574A09A3E0633390EE0AE290", "Eric Conroy", "REP"),
        "Greg Landsman": ("_BS55A742EA628A09A3E0633390EE0AE290", "Greg Landsman", "DEM"),
        "Nathan Weise": ("_BS5A1D2856A2CCD7BEE0633390EE0A2FBB", "Nathan Weise", "LIB"),
    },
    "OH-US-HOU-02": {
        "Jen Mazzuckelli": ("_BS55A742EA629409A3E0633390EE0AE290", "Jen Mazzuckelli", "DEM"),
        "David J. Taylor": ("_BS55A742EA575009A3E0633390EE0AE290", "David Taylor", "REP"),
    },
    "OH-US-HOU-03": {
        "Joyce Beatty": ("_BS55A742EA62A909A3E0633390EE0AE290", "Joyce Beatty", "DEM"),
        "Cleophus Dulaney": ("_BS55A742EA570D09A3E0633390EE0AE290", "Cleophus Dulaney", "REP"),
    },
    "OH-US-HOU-04": {
        "Jim Jordan": ("_BS55A742EA578609A3E0633390EE0AE290", "Jim Jordan", "REP"),
        "Joshua D. Kolasinski": (
            "_BS55A742EA627509A3E0633390EE0AE290",
            "Joshua Kolasinski",
            "DEM",
        ),
        "Tracey L. Tackett": ("_BS5A08529E54511322E0633390EE0AE6D6", "Tracey Tackett", "Indep"),
    },
    "OH-US-HOU-05": {
        "Bob Latta": ("_BS55A742EA573609A3E0633390EE0AE290", "Bob Latta", "REP"),
        "Brian A. Shaver": ("_BS55A742EA624909A3E0633390EE0AE290", "Brian Shaver", "DEM"),
        "Michael J. Veloff": ("_BS5A08529ED6D91322E0633390EE0AE6D6", "Michael Veloff", "LIB"),
    },
    "OH-US-HOU-06": {
        "Elizabeth Kirtley": ("_BS55A742EA625C09A3E0633390EE0AE290", "Elizabeth Kirtley", "DEM"),
        "Michael A. Rulli": ("_BS55A742EA576309A3E0633390EE0AE290", "Michael Rulli", "REP"),
    },
    "OH-US-HOU-07": {
        "Thahbia Asad": ("_BS5A1B6CF22B69CCE5E0633390EE0A89D7", "Thahbia Asad", "Write-in"),
        "Andrey Joseph Martinichin": (
            "_BS5A1B6CF22B6FCCE5E0633390EE0A89D7",
            "Andrey Martinichin",
            "Write-in",
        ),
        "Max Miller": ("_BS55A742EA571B09A3E0633390EE0AE290", "Max Miller", "REP"),
        "Brian Poindexter": ("_BS55A742EA626809A3E0633390EE0AE290", "Brian Poindexter", "DEM"),
    },
    "OH-US-HOU-08": {
        "Warren Davidson": ("_BS55A742EA574209A3E0633390EE0AE290", "Warren Davidson", "REP"),
        "Vanessa Enoch": ("_BS55A742EA626E09A3E0633390EE0AE290", "Vanessa Enoch", "DEM"),
    },
    "OH-US-HOU-09": {
        "Marcy Kaptur": ("_BS55A742EA62AC09A3E0633390EE0AE290", "Marcy Kaptur", "DEM"),
        "Kathy McKinstry": ("_BS5A1B6CF22B85CCE5E0633390EE0A89D7", "Kathy McKinstry", "Write-in"),
        "Derek Merrin": ("_BS55A742EA577909A3E0633390EE0AE290", "Derek Merrin", "REP"),
    },
    "OH-US-HOU-10": {
        "Kristina Knickerbocker": (
            "_BS55A742EA628509A3E0633390EE0AE290",
            "Kristina Knickerbocker",
            "DEM",
        ),
        "Thomas F. McMasters": ("_BS55A742EA678209A3E0633390EE0AE290", "Thomas McMasters", "LIB"),
        "Mike Turner": ("_BS55A742EA571109A3E0633390EE0AE290", "Mike Turner", "REP"),
    },
    "OH-US-HOU-11": {
        "Shontel M. Brown": ("_BS55A742EA62A609A3E0633390EE0AE290", "Shontel Brown", "DEM"),
        "Mike Kirchner": ("_BS55A742EA571709A3E0633390EE0AE290", "Mike Kirchner", "REP"),
    },
    "OH-US-HOU-12": {
        "Troy Balderson": ("_BS55A742EA572209A3E0633390EE0AE290", "Troy Balderson", "REP"),
        "Jerrad Christian": ("_BS55A742EA62B809A3E0633390EE0AE290", "Jerrad Christian", "DEM"),
    },
    "OH-US-HOU-13": {
        "Carey Coleman": ("_BS55A742EA573009A3E0633390EE0AE290", "Carey Coleman", "REP"),
        "Sandeep Dixit": ("_BS5A58EBEB13D5CFF2E0633390EE0ABEAC", "Sandeep Dixit", "Nonprtycan"),
        "Emilia Sykes": ("_BS55A742EA628F09A3E0633390EE0AE290", "Emilia Sykes", "DEM"),
    },
    "OH-US-HOU-14": {
        "David P. Joyce": ("_BS55A742EA577009A3E0633390EE0AE290", "David Joyce", "REP"),
        "Maria Jukic": ("_BS55A742EA625409A3E0633390EE0AE290", "Maria Jukic", "DEM"),
    },
    "OH-US-HOU-15": {
        "Brennan Barrington": (
            "_BS55A742EA678C09A3E0633390EE0AE290",
            "Brennan Barrington",
            "LIB",
        ),
        "Mike Carey": ("_BS55A742EA570309A3E0633390EE0AE290", "Mike Carey", "REP"),
        "Gary Josephson": ("_BS5A1D285617D7D7BEE0633390EE0A2FBB", "Gary Josephson", "Write-in"),
        "Don Leonard": ("_BS55A742EA62C509A3E0633390EE0AE290", "Don Leonard", "DEM"),
        "Samuel Ronan": ("_BS5A1D285617CED7BEE0633390EE0A2FBB", "Samuel Ronan", "Write-in"),
    },
}


def canvass_heading(value, race):
    """A candidate heading as (the workbook's name, its party letters or None)."""
    match = HEADING.fullmatch(" ".join(str(value or "").split()))
    if not match or (match[2] == "WI") != (match[3] == "*"):
        raise ValueError(f"{race}: unexpected Ohio canvass heading {value!r}")
    return match[1], match[2]


def canvass_sheet(rows, sheet, table):
    """{race: {heading: (party letters, Total, {COUNTY: votes})}} of one sheet, checked:
    every county once, its counts whole, and the counties adding up to the Total row."""
    if len(rows) < 5 or not rows[0] or not rows[1]:
        raise ValueError(f"Ohio canvass sheet {sheet!r} is too short")
    if str(rows[0][0] or "").split("\n")[0].strip() != CANVASS_TITLE:
        raise ValueError(f"Ohio canvass sheet {sheet!r} is not the 2026 general official canvass")
    header = list(rows[1])
    if header[: len(CANVASS_COLUMNS)] != CANVASS_COLUMNS:
        raise ValueError(f"Ohio canvass sheet {sheet!r} has an unexpected layout")
    width = len(header)
    titles = list(rows[0]) + [None] * (width - len(rows[0]))
    if any(titles[1 : len(CANVASS_COLUMNS)]) or titles[len(CANVASS_COLUMNS)] is None:
        raise ValueError(f"Ohio canvass sheet {sheet!r} has an unexpected office row")
    body = [list(r) + [None] * (width - len(r)) for r in rows[2:]]
    if [r[0] for r in body[:2]] != ["Total", "Percentage"]:
        raise ValueError(f"Ohio canvass sheet {sheet!r} lacks its Total and Percentage rows")
    places = {}
    for values in body[2:]:
        county = " ".join(str(values[0] or "").split())
        table.resolve(county)
        if county.upper() in places:
            raise ValueError(f"Ohio canvass sheet {sheet!r} lists {county} twice")
        places[county.upper()] = values
    if len(places) != len(table.places):
        raise ValueError(f"Ohio canvass sheet {sheet!r} lacks counties")
    found, race = {}, None
    for column in range(len(CANVASS_COLUMNS), width):
        if titles[column] is not None:
            office = " ".join(str(titles[column]).split("\n")[0].split())
            race = race_name(office)
            if race is not None and race in found:
                raise ValueError(f"Ohio canvass sheet {sheet!r} repeats {race}")
            if race is not None:
                found[race] = {}
        if race is None:
            continue
        name, letters = canvass_heading(header[column], race)
        if name in found[race]:
            raise ValueError(f"{race}: Ohio canvass lists {name} twice")
        votes = {}
        for county, values in places.items():
            value = values[column]
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{race}: Ohio canvass {county} {name} is not a count")
            votes[county] = value
        total = body[0][column]
        if isinstance(total, bool) or not isinstance(total, int) or total != sum(votes.values()):
            raise ValueError(f"{race}: Ohio canvass counties do not add up to {name}'s Total")
        found[race][name] = (letters, total, votes)
    return found


def parse_canvass(archive_path, name, source, settings, output, stats, reference=None):
    """The Secretary of State's official canvass workbook, every county of every race."""
    from election_pipeline import counties
    from election_pipeline.parsers import certified
    from election_pipeline.parsers.rosters import ROSTERS
    from election_pipeline.parsers.workbook import Workbook

    if source.election_date != "2026-11-03" or source.state != "OH":
        raise ValueError("Unsupported Ohio source/election")
    wanted = state_adapter("OH").races
    if set(CANVASS_SELECTIONS) != set(wanted) or set(CANVASS_CONTESTS) != set(wanted):
        raise ValueError("Ohio's canvass table does not cover its races")
    table = counties.table("OH")
    book = Workbook(certified.read(archive_path, name, settings), settings)
    try:
        missing = {"Master", *CANVASS_SHEETS} - set(book.sheets)
        if missing:
            raise ValueError(f"Ohio's canvass workbook lacks {sorted(missing)}")
        read = {
            sheet: canvass_sheet(book.rows(sheet, max_rows=200, shares=True), sheet, table)
            for sheet in ("Master", *CANVASS_SHEETS)
        }
    finally:
        book.close()
    races = {}
    for sheet in CANVASS_SHEETS:
        for race, columns in read[sheet].items():
            if race in races:
                raise ValueError(f"{race}: in more than one Ohio canvass sheet")
            races[race] = columns
    if set(races) != set(wanted):
        raise ValueError("Ohio's canvass sheets do not cover its races")
    rows = []
    for race in sorted(wanted):
        columns = races[race]
        if read["Master"].get(race) != columns:
            raise ValueError(f"{race}: Ohio canvass Master sheet disagrees")
        pinned = CANVASS_SELECTIONS[race]
        if set(columns) != set(pinned):
            raise ValueError(f"{race}: Ohio canvass candidates differ from the reviewed ones")
        contest = CANVASS_CONTESTS[race]
        eligible = set(ROSTERS["OH"][race]["counties"])
        voted = set()
        for heading, (letters, total, votes) in columns.items():
            selection, ballot_name, abbreviation = pinned[heading]
            if abbreviation not in CANVASS_PARTIES.get(letters, OTHER_PARTIES):
                raise ValueError(f"{race}: Ohio canvass party differs for {heading}")
            if any(v for county, v in votes.items() if county not in eligible):
                raise ValueError(f"{race}: Ohio canvass counts votes outside the district")
            voted |= {county for county, v in votes.items() if v}
            choice = party(abbreviation)
            rows.append(row(race, contest, selection, ballot_name, choice, total))
            for county in sorted(eligible):
                rows.append(
                    row(race, contest, selection, ballot_name, choice, votes[county], county)
                )
        verify_scope("OH", race, [pinned[h][0] for h in columns], voted)
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        certified_file=name,
        certified_format="oh_official_canvass_xlsx",
        contest_total_reconciliation="passed",
    )


CERTIFIED = {CANVASS: parse_canvass}
