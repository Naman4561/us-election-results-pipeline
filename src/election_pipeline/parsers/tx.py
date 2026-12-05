"""Texas SOS Civix statewide totals from one versioned JSON response."""

import base64
import dataclasses
import json
import re
import zipfile
from datetime import datetime
from decimal import Decimal
from html.parser import HTMLParser
from urllib.parse import urlsplit

from election_pipeline import parse_report
from election_pipeline.parsers import eras
from election_pipeline.parsers.readers import count as whole
from election_pipeline.parsers.readers import formatted_count
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.rosters import ROSTERS
from election_pipeline.parsers.scope import verify_rows


def unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"Duplicate Texas JSON key: {key}")
        value[key] = item
    return value


def read_json(raw):
    def invalid_constant(value):
        raise ValueError(f"Invalid Texas JSON constant: {value}")

    value = json.loads(raw, object_pairs_hook=unique_object, parse_constant=invalid_constant)
    if not isinstance(value, dict):
        raise ValueError("Texas JSON must contain an object")
    return value


def section(envelope, name):
    value = envelope.get(name)
    if not isinstance(value, str):
        raise ValueError(f"Missing encoded Texas section: {name}")
    try:
        return read_json(base64.b64decode(value, validate=True))
    except (ValueError, UnicodeError) as error:
        raise ValueError(f"Invalid encoded Texas section: {name}") from error


def official_canvass(envelope):
    """Whether the state offers this election's official canvass report. Texas switches it
    on once the statewide canvass is done, as in its certified 2026 primaries and runoffs;
    election night has it off."""
    report = section(envelope, "ReportList").get("OfficialCanvassReport")
    if not isinstance(report, dict) or type(report.get("view")) is not bool:
        raise ValueError("Unexpected Texas official canvass report setting")
    return report["view"]


def count(value, label):
    return whole(value, f"{label} (Texas)")


def contest_id(name):
    if not isinstance(name, str):
        raise ValueError("Invalid Texas race name")
    normalized = re.sub(r"[^A-Z0-9]", "", name.upper())
    if normalized in ("USSENATOR", "UNITEDSTATESSENATOR"):
        return "TX-US-SEN-2"
    if normalized == "GOVERNOR":
        return "TX-ST-GOV"
    match = re.fullmatch(r"(?:US|UNITEDSTATES)REPRESENTATIVEDISTRICT([0-9]+)", normalized)
    return f"TX-US-HOU-{int(match[1]):02}" if match else None


def parse(archive_path, source, settings, output, stats, reference=None):
    from election_pipeline.states import state_adapter

    expected_id = re.fullmatch(
        r"/api-ivis-system/api/s3/enr/election/([0-9]+)", urlsplit(source.url).path
    )
    if source.state != "TX" or not expected_id or source.primary_filename != "results.json":
        raise ValueError("Unsupported Texas Civix source")
    with zipfile.ZipFile(archive_path) as archive:
        envelope = read_json(archive.read(source.primary_filename))
    version = envelope.get("Version")
    if not isinstance(version, str) or not re.fullmatch(
        "enr/" + expected_id[1] + r"/[0-9]+/", version
    ):
        raise ValueError("Texas version belongs to another election or is malformed")
    home = section(envelope, "Home")
    raw_date = home.get("ElecDate")
    if not isinstance(raw_date, str) or not re.fullmatch(r"[0-9]{8}", raw_date):
        raise ValueError("Invalid Texas election date")
    election_date = datetime.strptime(raw_date, "%m%d%Y").date().isoformat()
    if election_date != source.election_date:
        raise ValueError("Texas Home section belongs to another election date")
    updated = home.get("LastUpdatedTime")
    if not isinstance(updated, str):
        raise ValueError("Missing Texas source update text")
    datetime.strptime(updated, "%b %d, %Y %H:%M:%S")

    wanted, selected, rows = state_adapter("TX").races, set(), []
    for name, office in (("Federal", "FEDERAL OFFICES"), ("StateWide", "STATEWIDE OFFICES")):
        block = section(envelope, name)
        races = block.get("Races")
        if block.get("OffType") != office or not isinstance(races, list):
            raise ValueError(f"Invalid Texas {name} race list")
        for race in races:
            if not isinstance(race, dict):
                raise ValueError("Invalid Texas race object")
            identity = contest_id(race.get("N"))
            if identity not in wanted:
                continue
            if identity in selected or (identity == "TX-ST-GOV") != (name == "StateWide"):
                raise ValueError("Duplicate Texas race or race in the wrong section")
            selected.add(identity)
            race_id = count(race.get("id"), "race ID")
            if not race_id:
                raise ValueError("Missing Texas race ID")
            candidates = race.get("Candidates")
            if not isinstance(candidates, list) or not candidates:
                raise ValueError("Incomplete Texas candidate list")
            total = 0
            for candidate in candidates:
                if not isinstance(candidate, dict):
                    raise ValueError("Invalid Texas candidate object")
                candidate_id = count(candidate.get("ID"), "candidate ID")
                if not candidate_id:
                    raise ValueError("Missing Texas candidate ID")
                choice, party = candidate.get("N"), candidate.get("P")
                if (
                    not isinstance(choice, str)
                    or not choice.strip()
                    or not isinstance(party, str)
                    or not re.fullmatch(r"[A-Z]{1,8}", party)
                ):
                    raise ValueError("Missing Texas candidate name or party")
                votes = count(candidate.get("V"), "candidate votes")
                total += votes
                rows.append(
                    dict(
                        unit_type="state",
                        county="",
                        contest_id=identity,
                        source_contest_id=str(race_id),
                        source_candidate_id=str(candidate_id),
                        choice=choice.strip(),
                        choice_party=party,
                        total_votes=votes,
                        precincts_reporting=None,
                        precincts_total=None,
                    )
                )
            if count(race.get("T"), "contest total") != total:
                raise ValueError(
                    f"Texas candidate votes do not equal the reported total: {identity}"
                )
    verify_rows("TX", rows)
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        source_version=version,
        source_update_text=updated,
        source_update_timezone="not specified by source; no timezone inferred",
        **parse_report.fields(official_canvass(envelope)),
        contest_total_reconciliation="passed",
    )


# The Secretary of State's results page before the Civix feed: one ``results.html`` of a table for
# every contest of the state, which this source collected until election night (docs/architecture/
# format-eras.md). Two such snapshots were taken, and the era keeps them readable.
LEGACY_HTML = "results.html"
PAGE_TITLE = "Election Results - Tuesday, November 3, 2026"


class ResultsHTML(HTMLParser):
    """The page's contests: each ``div.election`` title and ``div.polling`` percentage opens the
    ``table.election`` after it."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.title, self.polling = [], "", ""
        self.capture, self.in_table, self.cell, self.row, self.cells = None, False, None, [], []
        self.all_text = []

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "div" and attrs.get("class") in {"election", "polling"}:
            self.capture = attrs["class"]
            if self.capture == "election":
                self.title, self.polling = "", ""
            else:
                self.polling = ""
        if tag == "table" and attrs.get("class") == "election":
            if self.in_table:
                raise ValueError("Nested result table")
            self.in_table, self.cells = True, []
        if self.in_table and tag == "tr":
            self.row = []
        if self.in_table and tag in {"td", "th"}:
            self.cell = ""

    def handle_startendtag(self, tag, attributes):
        self.handle_starttag(tag, attributes)
        self.handle_endtag(tag)

    def handle_data(self, data):
        self.all_text.append(data)
        if self.capture == "election":
            self.title += data
        elif self.capture == "polling":
            self.polling += data
        if self.cell is not None:
            self.cell += data

    def handle_endtag(self, tag):
        if tag == "div":
            self.capture = None
        if self.in_table and tag in {"td", "th"}:
            if self.cell is None:
                raise ValueError("Malformed result table cell")
            self.row.append(" ".join(self.cell.split()))
            self.cell = None
        if self.in_table and tag == "tr":
            self.cells.append(self.row)
        if self.in_table and tag == "table":
            self.tables.append((" ".join(self.title.split()), self.polling.strip(), self.cells))
            self.in_table = False


def legacy_source(source):
    """The definition Texas had while it read the Secretary of State's results page."""
    return dataclasses.replace(
        source,
        primary_filename=LEGACY_HTML,
        expected_members=(LEGACY_HTML,),
        supplemental_members=(),
        files=(),
        collector_overrides=(),
    )


def is_legacy_html(archive_path):
    """An archive of the results page alone."""
    with zipfile.ZipFile(archive_path) as archive:
        return archive.namelist() == [LEGACY_HTML]


def letters(name):
    return re.sub(r"[^A-Z0-9]", "", name.upper())


def parse_legacy_html(archive_path, source, settings, output, stats, reference=None):
    """The page's Senate, governor and House tables, read as the Civix feed's are: every
    candidate must be on the reviewed roster (the page spells a nickname's quotes its own way),
    and a blank count is allowed only where no polling location has reported."""
    from election_pipeline.states import state_adapter

    if source.state != "TX" or source.election_date != "2026-11-03":
        raise ValueError("Unsupported Texas source/election")
    page = ResultsHTML()
    with zipfile.ZipFile(archive_path) as archive:
        page.feed(archive.read(LEGACY_HTML).decode("utf-8-sig"))
    page.close()
    text = " ".join(" ".join(page.all_text).split())
    updated = re.search(r"2026 NOVEMBER GENERAL ELECTION \(Updated ([0-9/]+ [0-9:]+ [AP]M)\)", text)
    if PAGE_TITLE not in text or not updated or page.in_table:
        raise ValueError("Texas page is incomplete or belongs to another election")
    datetime.strptime(updated[1], "%m/%d/%Y %I:%M %p")
    wanted, selected, rows = state_adapter("TX").races, set(), []
    for title, polling, table in page.tables:
        race = contest_id(title)
        if race not in wanted:
            continue
        if race in selected or not table or table[0] != ["Party", "Candidate", "Ballots Cast"]:
            raise ValueError("Duplicate or malformed selected Texas table")
        selected.add(race)
        reporting = re.fullmatch(r"Polling Locations Reporting: ([0-9]+(?:\.[0-9]+)?)%", polling)
        if not reporting or not 0 <= Decimal(reporting[1]) <= 100:
            raise ValueError("Invalid Texas polling-location percentage")
        names = {letters(name): name for name in ROSTERS["TX"][race]["candidates"]}
        for values in table[1:]:
            if len(values) != 3:
                raise ValueError("Unexpected Texas result row shape")
            party, choice, value = values
            if not value and Decimal(reporting[1]) != 0:
                raise ValueError("Blank Texas counts with reporting locations require review")
            rows.append(
                dict(
                    unit_type="state",
                    county="",
                    contest_id=race,
                    source_contest_id=title,
                    source_candidate_id=choice,
                    choice=names.get(letters(choice), choice),
                    choice_party=party,
                    total_votes=formatted_count(value, "votes (Texas)") if value else 0,
                    precincts_reporting=None,
                    precincts_total=None,
                )
            )
    if selected != set(wanted):
        raise ValueError("Texas page lacks races of the state")
    verify_rows("TX", rows)
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        source_update_text=f"Updated {updated[1]}",
        source_update_timezone="not specified by source; no timezone inferred",
        **parse_report.fields(False),
        contest_total_reconciliation="not_available",
    )


# Older snapshots stay readable (docs/architecture/format-eras.md): the results page of before the
# Civix feed carries every contest the state has, and no totals to check.
ERAS = (eras.Era("legacy-html", is_legacy_html, legacy_source, parse_legacy_html),)
