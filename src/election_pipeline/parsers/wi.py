"""Wisconsin: each county's own results report, assembled into one zip as counties come in.

The Wisconsin Elections Commission posts results only once it certifies, about December
1; each of the 72 county clerks posts its own before then, in its own layout. The
import, ``results.zip``, holds ``manifest.json`` and each collected county's report
unchanged. The manifest names, for each county, its report file and that file's SHA-256,
where it was posted, when it was saved and the report's own time (as printed, or its
PDF's creation time; a results page may give none), whether it is the county's canvass
(``canvassed``) or election-night results (``unofficial``), and how it is read:

- ``summary_report``: an "Election Summary Report" (Door, Ozaukee, Walworth); each
  contest's lines add up to its "Total Votes", and an "Unresolved Write-In" count is a
  write-in unless the contest lists its write-ins itself (then it restates them).
- ``summary_list``: a summary listing each contest's lines after its precinct count,
  every precinct reported (Chippewa).
- ``ess_summary``: an ES&S Summary Results Report (Douglas, La Crosse, Lincoln); each
  contest's lines add up to its "Total Votes Cast" where printed, every precinct reported.
- ``canvass_statement``: the canvass's summary statement, each contest's "total number
  of votes cast" and what each line "received", which must add up to it (Green).
- ``table_page``: a results page's table of candidate, total, office and each reporting
  unit (Oneida); the units add up to each total.
- ``review``: a report no reader takes (a scan, or a one-off layout). Its counts are
  transcribed into ``<County>.review.json`` for the report's SHA-256 and signed by the
  operator who checked them against it; where the report prints a contest total, the
  counts must add up to it.

The reviewed table ``resources/wi_2026_contests.json`` names every race's ballot
candidates, their parties and the spellings counties print. Each county must report
the Governor and every House district the reviewed roster places it in, and nothing
else; in each, every ballot candidate is found once, and every other line is a write-in,
kept as one "Write-in" line. Statewide votes are the collected counties' sums
(``State.collected_counties``). The newest county report time is the import's report
time.

Once the Commission certifies, its canvass is the result. Its "Ward by Ward Report"
(``certified-ward-by-ward.xlsx``, ``CERTIFIED`` below) has one sheet per contest: each county's
municipalities and ward groups with the votes of each candidate, a "County Totals:" row, and a
final "Office Totals:" row. The reader takes the Governor's and each House district's sheet and
checks every row against its total, each county's rows against its County Totals, and the
counties against the Office Totals, then reads each county's candidates as above.
"""

import dataclasses
import hashlib
import io
import json
import re
import sys
import zipfile
from datetime import datetime, timezone
from functools import lru_cache
from html import unescape
from pathlib import Path

from election_pipeline import counties, county_bundle, elections, parse_report, reviews
from election_pipeline.parsers.local import ballot, pdf
from election_pipeline.parsers.readers import formatted_count, row
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.rosters import ROSTERS
from election_pipeline.parsers.scope import verify_scope
from election_pipeline.parsers.workbook import Workbook
from election_pipeline.storage import file_hash

WRITE_IN = ("write-in", "Write-in")
MAX_BYTES = 30_000_000
# The import zip's layout, for scripts/pack_import.py (election_pipeline.packing).
PACK = {"manifest": "manifest.json", "section": "counties", "review": "{key}.review.json"}
MAX_PAGES = 100
COUNT = r"[0-9]{1,3}(?:,[0-9]{3})*|[0-9]+"
GOVERNOR = re.compile(r"(?i)^governor\b")
CONGRESS = re.compile(
    r"(?i)^rep(?:resentative|\.)? in congress\W*(?:dist(?:rict|\.)?\s*#?|d)\s*([1-8])\b"
)
REPORTS = ("canvassed", "unofficial")
FORMATS = (
    "summary_report",
    "summary_list",
    "ess_summary",
    "canvass_statement",
    "table_page",
    "review",
)


@lru_cache
def rules():
    return ballot.Rules(ballot.table("wi-contests.json")["names"])


def race_of(title):
    """The race a contest title names (Governor, or a House district), or None."""
    title = " ".join(title.split())
    if GOVERNOR.match(title):
        return "WI-ST-GOV"
    match = CONGRESS.match(title)
    return f"WI-US-HOU-0{match[1]}" if match else None


def pdf_lines(raw, label):
    """The PDF's lines (layout text, spaces collapsed, blank lines dropped)."""
    return pdf.lines(raw, label, max_pages=MAX_PAGES, max_chars=MAX_BYTES, layout=True)


def once(found, race, lines, label):
    if race in found:
        raise ValueError(f"{label} {race}: contest printed twice")
    found[race] = lines


def summary_report(raw, label):
    """{race: lines} from an Election Summary Report. A contest's lines run from its
    "Candidate" heading to its "Total Votes", which they must add up to; a name too long
    for its column continues on the next line. An "Unresolved Write-In" count after the
    total is a write-in, unless the contest lists its write-ins itself."""
    lines = pdf_lines(raw, label)
    if not any(line == "Election Summary Report" for line in lines[:12]) and not any(
        "Summary for: All Contests" in line or "UNOFFICIAL" in line for line in lines[:12]
    ):
        raise ValueError(f"{label}: not an Election Summary Report")
    found = {}
    index = 0
    while index < len(lines):
        title = re.sub(r"\s*\(Vote for \d+\)$", "", lines[index])
        race = race_of(title) if lines[index].endswith(")") else None
        index += 1
        if race is None:
            continue
        while index < len(lines) and not lines[index].startswith("Candidate "):
            index += 1
        block, total = [], None
        for index in range(index + 1, len(lines)):
            line = lines[index]
            if line.startswith("Total Votes "):
                total = formatted_count(line.removeprefix("Total Votes "), "total")
                break
            match = re.fullmatch(rf"(.+?)\s+({COUNT})(?:\s+[0-9.]+%)?", line)
            if match:
                block.append([match[1], formatted_count(match[2], "votes")])
            elif block and not re.search(r"[0-9]", line):
                block[-1][0] += " " + line
            else:
                raise ValueError(f"{label} {race}: unreadable line {line!r}")
        rest = lines[index + 1 : index + 3]
        unresolved = [
            formatted_count(m[1], "write-ins")
            for m in (re.fullmatch(rf"Unresolved Write-In ({COUNT})", x) for x in rest)
            if m
        ]
        named = sum(v for n, v in block if not rules().is_write_in(n))
        written = sum(v for n, v in block if rules().is_write_in(n))
        if any(rules().is_write_in(n) for n, _ in block):
            # A contest that lists its write-ins (in its Total Votes or not: Washington,
            # Walworth) restates them after as "Unresolved Write-In", counted once.
            if total not in (named + written, named) or unresolved not in ([], [written]):
                raise ValueError(f"{label} {race}: lines do not add up to Total Votes")
        else:
            if total != named:
                raise ValueError(f"{label} {race}: lines do not add up to Total Votes")
            block += [["Unresolved Write-In", unresolved[0]]] if unresolved else []
        once(found, race, [tuple(x) for x in block], label)
    return found


def summary_list(raw, label):
    """{race: lines} from a summary listing each contest's title, then (for a contest not
    on every ballot) "Precincts: N Reported: N", then its lines, every precinct reported
    (the countywide count heads the summary). A contest ends at the next title: a line
    with no count, or one followed by a precinct count. Precinct pages follow the
    summary; the first listing of each contest is the summary's."""
    lines = pdf_lines(raw, label)
    overall = [
        re.fullmatch(r"Number of Precincts: (\d+) Number of Precincts Reporting: (\d+)", x)
        for x in lines[:12]
    ]
    overall = [m for m in overall if m]
    if len(overall) != 1 or overall[0][1] != overall[0][2]:
        raise ValueError(f"{label}: not a summary of every precinct")
    found = {}
    for index, line in enumerate(lines[:-1]):
        race = race_of(line)
        if race is None or race in found:
            continue
        start = index + 1
        precincts = re.fullmatch(r"Precincts: (\d+) Reported: (\d+)", lines[start])
        if precincts:
            if precincts[1] != precincts[2]:
                raise ValueError(f"{label} {race}: not every precinct reported")
            start += 1
        block = []
        for at in range(start, len(lines)):
            match = re.fullmatch(rf"(.+?)\s+({COUNT})", lines[at])
            following = lines[at + 1] if at + 1 < len(lines) else ""
            if not match or following.startswith("Precincts:"):
                break
            block.append((match[1], formatted_count(match[2], "votes")))
        found[race] = block
    return found


def ess_summary(raw, label):
    """{race: lines} from an ES&S Summary Results Report (Douglas, La Crosse, Lincoln):
    each contest's title, "Vote For 1" and TOTAL heading, then its lines (TOTAL is the
    first count; other columns follow) to "Write-In Totals". Where the report prints
    "Total Votes Cast", the lines must add up to it; where it prints "Precincts
    Reporting", every precinct must have reported."""
    lines = pdf_lines(raw, label)
    if not any("Summary Results Report" in line for line in lines[:6]):
        raise ValueError(f"{label}: not a Summary Results Report")
    found = {}
    for index, line in enumerate(lines[:-2]):
        race = race_of(line)
        if race is None or lines[index + 1] != "Vote For 1":
            continue
        if not lines[index + 2].startswith("TOTAL"):
            raise ValueError(f"{label} {race}: unexpected contest heading")
        block, total, written = [], None, False
        for line in lines[index + 3 :]:
            if line == "Day":
                continue
            if line.startswith("Total Votes Cast"):
                total = formatted_count(re.search(COUNT, line[16:])[0], "total")
                continue
            reporting = re.fullmatch(r"Precincts Reporting (\d+) of (\d+)", line)
            if reporting and reporting[1] != reporting[2]:
                raise ValueError(f"{label} {race}: not every precinct reported")
            if written or re.match(r"(Overvotes|Undervotes|Contest Totals|Precincts)", line):
                if reporting or not re.match(r"(Overvotes|Undervotes|Contest Totals)", line):
                    break
                continue
            match = re.fullmatch(rf"(.+?) ({COUNT})(?: [0-9.]+%)?(?: .*)?", line)
            if not match or match[1] == "Not Assigned":
                raise ValueError(f"{label} {race}: unreadable line {line!r}")
            block.append((match[1], formatted_count(match[2], "votes")))
            written = match[1] == "Write-In Totals"
        if not written or (total is not None and sum(v for _, v in block) != total):
            raise ValueError(f"{label} {race}: lines do not add up to Total Votes Cast")
        once(found, race, block, label)
    return found


def canvass_statement(raw, label):
    """{race: lines} from the canvass summary statement ("The total number of votes cast
    for the <contest> was N ... of which <name> received N"); each contest's lines must
    add up to its N."""
    text = "\n".join(pdf_lines(raw, label))
    found = {}
    # A statement's title and total may share a line or not (Calumet prints "was N" on
    # its own line, and its first line "of which <name> received N").
    for statement in re.split(r"(?=The total number of votes cast)", text)[1:]:
        heading = rf"The total number of votes cast (?:for the )?(.+?)\s+was\s+({COUNT})\b"
        match = re.match(heading, statement, re.S)
        race = match and race_of(" ".join(match[1].split()))
        if not race:
            continue
        block = []
        for line in statement[match.end() :].splitlines():
            received = re.fullmatch(rf"(?:of which )?(.+?) received ({COUNT})", line.strip())
            if received:
                block.append((received[1], formatted_count(received[2], "votes")))
        if not block or sum(v for _, v in block) != formatted_count(match[2], "total"):
            raise ValueError(f"{label} {race}: lines do not add up to the votes cast")
        once(found, race, block, label)
    return found


def table_page(raw, label):
    """{race: lines} from a results page's table rows: candidate, total, office, and each
    reporting unit's votes, which must add up to the total."""
    html = raw.decode("utf-8")
    found = {}
    for body in re.findall(r"(?s)<tr[^>]*>(.*?)</tr>", html):
        cells = [
            " ".join(unescape(re.sub(r"<[^>]+>", " ", cell)).split())
            for cell in re.findall(r"(?s)<td[^>]*>(.*?)</td>", body)
        ]
        if len(cells) < 4:
            continue
        race = race_of(re.sub(r"^\d+\)\s*", "", cells[2]))
        if race is None:
            continue
        total = formatted_count(cells[1], "total")
        if sum(formatted_count(c, "unit votes") for c in cells[3:]) != total:
            raise ValueError(f"{label} {race}: reporting units do not add up to {cells[0]}")
        found.setdefault(race, []).append((cells[0], total))
    return found


def review(document, sha256s, label):
    """{race: lines} from a signed review of a report's counts; a report posted in parts
    names every part's SHA-256, in order."""
    return {race: lines for race, (lines, _) in reviews.read(document, sha256s, label).items()}


READERS = {
    "summary_report": summary_report,
    "summary_list": summary_list,
    "ess_summary": ess_summary,
    "canvass_statement": canvass_statement,
    "table_page": table_page,
}


def county_races(name, races):
    """The races a county must report: those the reviewed roster places it in, and nothing else."""
    wanted = {race for race in adapter_races() if name in ROSTERS["WI"][race]["counties"]}
    if wanted - set(races):
        raise ValueError(f"{name} County: {sorted(wanted - set(races))} not yet reviewed")
    return wanted


def adapter_races():
    from election_pipeline.states import state_adapter

    return state_adapter("WI").races


def reviewed_races():
    """{race: ballot.Race} for each reviewed race; a race not yet reviewed takes no county."""
    reviewed = ballot.table("wi-contests.json")
    if set(reviewed["races"]) != set(adapter_races()):
        raise ValueError("Wisconsin's reviewed table does not cover its races")
    return {
        race: ballot.Race(race, e, rules())
        for race, e in reviewed["races"].items()
        if e["candidates"]
    }


# The county bundle's interface (collectors.county_files and county_bundle ask the state's
# parser for these).
BUNDLE = "county-status.json"
LEGACY = "results.zip"  # the member of an import zip, the layout above
OPTIONS = set()
COUNTY_CERTIFIED = "CertifiedRecap"  # Wisconsin takes none; the bundle module asks every parser
CERTIFIED_BYTES = MAX_BYTES  # the largest member a bundle may hold
FINAL_ISSUES = {county_bundle.POLLED_ONCE}
STATUS_OPTIONAL = True  # a publication from an old import zip has no unit status
MANUAL_COMPLETE = True  # a county saved by hand is complete coverage, not a stale feed
COUNTY_BASIS = "collected_county_reports"
ACQUISITIONS = ("poll", "saved", "review")
stamp = county_bundle.stamp


def key_of(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def units():
    """The county contract (``tables/wi-units.json``): each county's unit, how it enters the
    bundle (``acquisition``: polled, saved by the operator, or a reviewed report), the format that
    reads it, its report kind and its members. The counties must be exactly the roster's."""
    value = ballot.table("wi-units.json")
    if (value["state"], value["election_date"]) != ("WI", "2026-11-03"):
        raise ValueError("Wisconsin's units are for another election")
    names = list(ROSTERS["WI"]["WI-ST-GOV"]["counties"])
    found = [unit["name"] for unit in value["counties"]]
    if sorted(found) != sorted(names) or len(set(found)) != len(found):
        raise ValueError("Wisconsin's units are not the counties of its roster")
    members, keys = [], set()
    for unit in value["counties"]:
        key = unit["key"]
        if key != key_of(unit["name"]) or key in keys:
            raise ValueError(f"{key}: a unit's key is its name's, once")
        keys.add(key)
        how = unit["acquisition"]
        if how not in ACQUISITIONS or unit["report"] not in REPORTS:
            raise ValueError(f"{key}: unknown acquisition or report kind")
        if (unit["format"] == "review") != (how == "review") or unit["format"] not in FORMATS:
            raise ValueError(f"{key}: a unit is a review exactly when its format is")
        if ("files" in unit) == ("member" in unit) or ("files" in unit and how != "review"):
            raise ValueError(f"{key}: a unit is one member, or a review in several files")
        if ("url" in unit) != (how == "poll") or (
            "url" in unit and not unit["url"].startswith("https://")
        ):
            raise ValueError(f"{key}: only a polled unit has an address, and it is https")
        if "poll" in unit and (unit["poll"] != "once" or how != "poll"):
            raise ValueError(f"{key}: only a polled unit is read once")
        files = unit.get("files") or [unit]
        if len(files) == 1 and "files" in unit:
            raise ValueError(f"{key}: a report in parts has two or more files")
        for f in files:
            members.append(f["member"])
            if f.get("max_bytes", 1) not in range(1, MAX_BYTES + 1):
                raise ValueError(f"{key}: a size limit is up to {MAX_BYTES} bytes")
    if len(set(members)) != len(members):
        raise ValueError("Wisconsin's units name a member twice")
    return value


def source_notes():
    """A note a county's source adds on the dashboard: Wisconsin's counties have none."""
    return {}


def policy_bytes():
    return elections.table("wi-units.json").replace(b"\r\n", b"\n")


def __getattr__(name):
    """``POLICY_SHA256``: the fingerprint of the county contract, which a bundle records."""
    if name == "POLICY_SHA256":
        return hashlib.sha256(policy_bytes()).hexdigest()
    raise AttributeError(name)


def validate_source(source):
    """The county contract, if ``source`` is the Wisconsin county bundle it describes."""
    contract = units()
    members = {BUNDLE}
    for unit in contract["counties"]:
        members.update(f["member"] for f in unit.get("files") or [unit])
    if (
        source.state != "WI"
        or source.election_date != contract["election_date"]
        or source.dataset != "election_results"
        or source.format != "bundle"
        or source.primary_filename != BUNDLE
        or set(source.expected_members) != members
    ):
        raise ValueError("Source differs from the reviewed Wisconsin county contract")
    return contract


def legacy_source(source):
    """The definition Wisconsin had before its counties were bundled (an import zip from
    scripts/pack_import.py): the same state, read by this parser's legacy path."""
    return dataclasses.replace(
        source,
        primary_filename=LEGACY,
        expected_members=(LEGACY,),
        supplemental_members=(),
        files=(),
        collector_overrides=(),
    )


def is_bundle(archive_path):
    """Whether a stored archive is a county bundle (it has the county status), not an import zip."""
    with zipfile.ZipFile(archive_path) as archive:
        return BUNDLE in archive.namelist()


def stored_source(archive_path, source):
    """The definition a stored archive is checked against: the bundle's, or an import zip's."""
    return source if is_bundle(archive_path) else legacy_source(source)


def auxiliary(report):
    """The unit status file a county bundle's parse writes; an old import zip's has none."""
    return county_bundle.STATUS_AUXILIARY if "county_feed_rows" in report else {}


def read_reader(raw, unit):
    """{race: lines} from a county's report, in the format its unit names, which must be the
    county's races and nothing else."""
    label = f"{unit['name']} County"
    found = READERS[unit["format"]](raw, label)
    if set(found) != county_races(unit["name"], reviewed_races()):
        raise ValueError(
            f"{label}: reports {sorted(found)}, "
            f"but its races are {sorted(county_races(unit['name'], reviewed_races()))}"
        )
    return found


def read_county(raw, county, contract=None):
    """A polled county's report (its bytes) as {"by_race": {race: lines},
    "report_generated_at": ISO time or None}: the time its PDF says it was created, which a
    page or a PDF without a zone does not give."""
    if county["acquisition"] != "poll":
        raise ValueError(f"{county['name']} County: only a polled report is read without a receipt")
    when = pdf.created(raw)
    return {
        "by_race": read_reader(raw, county),
        "report_generated_at": when.isoformat() if when else None,
    }


# What the generic intake (county_import) asks for. A county whose report the collector cannot
# fetch has its original file saved by the operator, with a receipt of where it came from; a
# report no reader takes also carries the signed review of its counts (reviews.py).
OBSERVED_AFTER = "2026-11-03T00:00:00-05:00"
RECEIPT = {
    "state",
    "county",
    "election_date",
    "raw_sha256",
    "source_url",
    "observed_at",
    "report_time",
    "saved_by",
    "how",
}


def file_shas(raw, county):
    """{role: SHA-256} of a saved report's files (role None for one file), in the unit's order."""
    if isinstance(raw, dict):
        return {f["role"]: hashlib.sha256(raw[f["role"]]).hexdigest() for f in county["files"]}
    return {None: hashlib.sha256(raw).hexdigest()}


def receipt(review):
    """The receipt of a saved report's record (the generic intake asks for it)."""
    return review["receipt"]


def same_review(earlier, later):
    """Two imports of one file agree when the signed review (if any) and the address are the same;
    the receipt's observation time and signer may differ (a later check confirms the file)."""
    return earlier.get("review") == later.get("review") and (
        earlier["receipt"].get("source_url") == later["receipt"].get("source_url")
    )


def review_template(source, contract, county, file):
    """What an operator completes for a saved report: its receipt, and for a reviewed report the
    review of its counts (to transcribe and sign, scripts/review.py). ``file`` is the report's
    path, or {role: path} for a report in parts."""
    paths = file if isinstance(file, dict) else {None: file}
    shas = {role: file_hash(Path(path)) for role, path in paths.items()}
    digest = county_bundle.unit_sha256(shas) if len(shas) > 1 else next(iter(shas.values()))
    template = {
        "receipt": {
            "state": source.state,
            "county": county["key"],
            "election_date": source.election_date,
            "raw_sha256": digest,
            "source_url": county.get("url"),
            "observed_at": None,
            "report_time": None,
            "saved_by": None,
            "how": None,
        }
    }
    if county["acquisition"] == "review":
        template["review"] = {
            "schema": reviews.SCHEMA,
            "state": "WI",
            "place": county["name"],
            "report": county["report"],
            "file_sha256": list(shas.values()),
            "transcribed_by": None,
            "races": {},
            "totals": {},
            "precincts": {},
            "signed_by": "",
            "signed_on": "",
        }
    return template


def legacy_imports(archive_path, source, contract):
    """{unit key: (record, report bytes)} for each county of an import zip kept as it was
    imported, in the form the intake takes: a receipt made from the manifest (the address, when
    it was saved, the report's time) and, for a scan, its signed review as it was signed. A polled
    county's address is its unit's, which returned this very file when it was checked."""
    units_by_name = {u["name"]: u for u in contract["counties"]}
    with zipfile.ZipFile(archive_path) as archive:
        inner = zipfile.ZipFile(io.BytesIO(archive.read(LEGACY)))
    found = {}
    manifest = json.loads(inner.read("manifest.json"))["counties"]
    for name, entry in sorted(manifest.items()):
        unit = units_by_name[name]
        parts = entry.get("parts") or [{"file": entry["file"], "sha256": entry["sha256"]}]
        raws = [inner.read(part["file"]) for part in parts]
        if [hashlib.sha256(r).hexdigest() for r in raws] != [p["sha256"] for p in parts]:
            raise ValueError(f"{name} County: report differs from its listed SHA-256")
        if unit.get("files"):
            raw = {f["role"]: body for f, body in zip(unit["files"], raws, strict=True)}
            digest = county_bundle.unit_sha256(
                {role: hashlib.sha256(body).hexdigest() for role, body in raw.items()}
            )
        else:
            raw = raws[0]
            digest = hashlib.sha256(raw).hexdigest()
        address = unit.get("url") or (
            entry["url"] if entry["url"].startswith(("https://", "http://")) else None
        )
        record = {
            "receipt": {
                "state": "WI",
                "county": unit["key"],
                "election_date": "2026-11-03",
                "raw_sha256": digest,
                "source_url": address,
                "observed_at": entry["saved_at"],
                "report_time": entry["report_time"],
                "saved_by": "the operator (the import's manifest)",
                "how": "assembled into the import zip by scripts/pack_import.py",
            }
        }
        if unit["acquisition"] == "review":
            record["review"] = json.loads(inner.read(f"{name}.review.json"))
        found[unit["key"]] = (record, raw)
    return found


def read_reviewed(raw, county, contract, review):
    """A saved report read once its receipt (and for a reviewed report, its signed review) is
    checked: the receipt names this county, state and election and the report's SHA-256, where
    it was saved from (or nowhere), when and by whom, and the time the report itself gives (or
    none); a reviewed report's counts are the signed review's, which must be for these very files
    and add up to what the report prints."""
    expected = {"receipt", *(["review"] if county["acquisition"] == "review" else [])}
    if not isinstance(review, dict) or set(review) != expected:
        raise ValueError(f"A saved report's record has exactly: {', '.join(sorted(expected))}")
    receipt = review["receipt"]
    if not isinstance(receipt, dict) or set(receipt) != RECEIPT:
        raise ValueError("A receipt has exactly: " + ", ".join(sorted(RECEIPT)))
    shas = file_shas(raw, county)
    digest = county_bundle.unit_sha256(shas) if len(shas) > 1 else next(iter(shas.values()))
    if (
        receipt["state"] != "WI"
        or receipt["county"] != county["key"]
        or receipt["election_date"] != contract["election_date"]
        or receipt["raw_sha256"] != digest
    ):
        raise ValueError("The receipt is for another county, election or file")
    url = receipt["source_url"]
    if url is not None and not (isinstance(url, str) and url.startswith(("https://", "http://"))):
        raise ValueError("A receipt's address is a web page, or none")
    for field in ("saved_by", "how"):
        if not isinstance(receipt[field], str) or not receipt[field].strip():
            raise ValueError(f"The receipt does not say {field.replace('_', ' ')}")
    saved = stamp(receipt["observed_at"])
    reported = receipt["report_time"]
    if reported is not None and stamp(reported) > saved:
        raise ValueError("A report's time follows the time it was saved")
    label = f"{county['name']} County"
    if county["acquisition"] == "review":
        document = review["review"]
        if reviews.place(document) != county["name"]:
            raise ValueError(f"{label}: review is for another county")
        found = {
            race: lines
            for race, (lines, _) in reviews.read(document, list(shas.values()), label).items()
        }
        if set(found) != county_races(county["name"], reviewed_races()):
            raise ValueError(f"{label}: review does not cover the county's races")
    else:
        found = read_reader(raw, county)
    return {"by_race": found, "report_generated_at": reported}


def read_snapshot(raw, county, contract, record):
    review = record.get("review")
    if review is None:
        return read_county(raw, county, contract)
    parsed = read_reviewed(raw, county, contract, review)
    receipt = review["receipt"]
    if (
        record.get("url") != receipt["source_url"]
        or record.get("status") != "stale"
        or record.get("issue") != "ManualSnapshot"
        or stamp(record.get("last_success_at")) != stamp(receipt["observed_at"])
    ):
        raise ValueError("An imported county must keep its saved-report label")
    return parsed


def previous_counties(archive_path, source):
    return county_bundle.previous_counties(sys.modules[__name__], archive_path, source)


def read_bundle(archive_path, source):
    return county_bundle.read_bundle(sys.modules[__name__], archive_path, source)


def unit_status(source, contract, manifest, accepted):
    """One row per county for county_feeds.csv: how its collection stands and what it reported."""
    table = counties.table("WI")
    rows = []
    for unit in contract["counties"]:
        record = manifest["counties"][unit["key"]]
        parsed = accepted[unit["key"]][2] if unit["key"] in accepted else {}
        issue = record.get("issue")
        when = parsed.get("report_generated_at")
        rows.append(
            {
                "source_line": len(rows) + 2,
                "election_date": source.election_date,
                "state": "WI",
                "county": unit["name"],
                "county_fips": table.resolve(unit["name"]),
                "collection_status": record["status"],
                "source_url": record.get("url") or unit.get("url"),
                "raw_sha256": record.get("raw_sha256"),
                "last_attempt_at": record.get("last_attempt_at"),
                "last_success_at": record.get("last_success_at"),
                "report_generated_at": when,
                "report_date": when[:10] if when else None,
                "precincts_reporting": None,
                "precincts_total": None,
                "absentee_scope": "unspecified",
                "affidavit_scope": "unspecified",
                "write_in_votes": None,
                "write_in_label": None,
                "issue": (
                    "manual_snapshot"
                    if issue == "ManualSnapshot"
                    else "polled_once"
                    if issue == county_bundle.POLLED_ONCE
                    else "source_check_failed"
                    if issue
                    else None
                ),
            }
        )
    return rows


def legacy_reports(archive_path, source, races):
    """({county: {race: lines}}, report times, {county: kind}, {county: facts}) from an import
    zip kept as it was imported (``scripts/pack_import.py``)."""
    roster = ROSTERS["WI"]
    adapter_races_ = adapter_races()
    with zipfile.ZipFile(archive_path) as archive:
        raw = archive.read(LEGACY)
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        entries = bundle.infolist()
        if len(entries) > 150 or any(e.file_size > MAX_BYTES or e.flag_bits & 1 for e in entries):
            raise ValueError("Wisconsin import has too many, too large or encrypted files")
        manifest = json.loads(bundle.read("manifest.json"))["counties"]
        expected = {"manifest.json"}
        results, times, kinds = {}, [], {}
        for county, entry in sorted(manifest.items()):
            label = f"{county} County"
            if county not in roster["WI-ST-GOV"]["counties"]:
                raise ValueError(f"Wisconsin has no county {county!r}")
            if entry["report"] not in REPORTS or entry["format"] not in FORMATS:
                raise ValueError(f"{label}: unknown report kind or format")
            # A county that posts its races in separate reports (Vilas) lists them as parts,
            # which only a review can read.
            parts = entry.get("parts")
            if parts is None:
                parts = [{"file": entry["file"], "sha256": entry["sha256"]}]
            elif "file" in entry or len(parts) < 2 or entry["format"] != "review":
                raise ValueError(f"{label}: a report in parts is two or more files and a review")
            for part in parts:
                data = bundle.read(part["file"])
                if hashlib.sha256(data).hexdigest() != part["sha256"]:
                    raise ValueError(f"{label}: report differs from its listed SHA-256")
                expected.add(part["file"])
            # The time the report prints, or its PDF's creation time; a page may give none.
            reported = entry["report_time"] and datetime.fromisoformat(entry["report_time"])
            saved = datetime.fromisoformat(entry["saved_at"])
            if saved.tzinfo is None or reported and (reported.tzinfo is None or reported > saved):
                raise ValueError(f"{label}: report time is missing a timezone or follows saving")
            if entry["format"] == "review":
                name = f"{county}.review.json"
                expected.add(name)
                document = json.loads(bundle.read(name))
                if reviews.place(document) != county:
                    raise ValueError(f"{label}: review names another county")
                found = review(document, [part["sha256"] for part in parts], label)
            elif entry["format"] == "table_page":
                found = table_page(data, label)
            else:
                found = READERS[entry["format"]](data, label)
            wanted = {race for race in adapter_races_ if county in roster[race]["counties"]}
            if wanted - set(races):
                raise ValueError(f"{label}: {sorted(wanted - set(races))} not yet reviewed")
            if set(found) != wanted:
                raise ValueError(
                    f"{label}: reports {sorted(found)}, but its races are {sorted(wanted)}"
                )
            results[county], kinds[county] = found, entry["report"]
            times += [reported] if reported else []
        if {e.filename for e in entries} != expected:
            raise ValueError("Wisconsin import's files do not match its manifest")
    reports = {
        county: {k: manifest[county][k] for k in ("report", "format", "url", "report_time")}
        for county in sorted(results)
    }
    return results, times, kinds, reports


def bundle_reports(archive_path, source):
    """The same from a county bundle: each accepted county as it was collected or saved. A
    county not yet accepted is simply not there (Wisconsin's statewide totals are the collected
    counties' sums)."""
    contract, manifest, accepted = read_bundle(archive_path, source)
    results, times, kinds, reports = {}, [], {}, {}
    for unit in contract["counties"]:
        if unit["key"] not in accepted:
            continue
        _, record, parsed, _ = accepted[unit["key"]]
        name = unit["name"]
        results[name], kinds[name] = parsed["by_race"], unit["report"]
        when = parsed["report_generated_at"]
        if when:
            times.append(datetime.fromisoformat(when))
        receipt = (record.get("review") or {}).get("receipt") or {}
        reports[name] = {
            "report": unit["report"],
            "format": unit["format"],
            "url": record.get("url") or unit.get("url") or receipt.get("source_url"),
            "report_time": when,
        }
    return results, times, kinds, reports, contract, manifest, accepted


def parse(archive_path, source, settings, output, stats, reference=None):
    if source.election_date != "2026-11-03" or source.state != "WI":
        raise ValueError("Unsupported Wisconsin source/election")
    races = reviewed_races()
    # The archive says what it is: a county bundle, or the import zip an earlier release stored
    # (the nightly reproduction parses those with the current code, whatever the source says).
    polled = is_bundle(archive_path)
    if polled:
        results, times, kinds, reports, contract, manifest, accepted = bundle_reports(
            archive_path, source
        )
    else:
        results, times, kinds, reports = legacy_reports(archive_path, source, races)
    if not results or not times:
        raise ValueError("Wisconsin import has no county, or no county report time")
    rows, statewide, places = [], {}, {}
    for county, by_race in sorted(results.items()):
        for race, lines in sorted(by_race.items()):
            found, write_in = races[race].split(lines, f"{county} County")
            totals = statewide.setdefault(race, {})
            for candidate, votes in sorted(found.items()):
                party = races[race].party[candidate]
                rows.append(row(race, race, candidate, candidate, party, votes, county))
                totals[candidate] = totals.get(candidate, 0) + votes
            rows.append(row(race, race, WRITE_IN[0], WRITE_IN[1], "", write_in, county))
            totals[WRITE_IN[1]] = totals.get(WRITE_IN[1], 0) + write_in
            places.setdefault(race, []).append(county)
    for race, totals in sorted(statewide.items()):
        for candidate, votes in totals.items():
            if candidate == WRITE_IN[1]:
                rows.append(row(race, race, WRITE_IN[0], WRITE_IN[1], "", votes))
                continue
            rows.append(row(race, race, candidate, candidate, races[race].party[candidate], votes))
        verify_scope("WI", race, sorted(races[race].ballot), sorted(places[race]), collected=True)
    finish(
        rows, source, settings, output, stats, reference=reference,
        races=sorted(statewide),
    )  # fmt: skip
    canvassed = sum(kind == "canvassed" for kind in kinds.values())
    stats.update(
        source_generated_at=max(times).isoformat(),
        source_update_text=(
            f"{len(results)} of 72 counties ({canvassed} canvassed, "
            f"{len(results) - canvassed} unofficial); newest county report {max(times).isoformat()}"
        ),
        # County reports, some canvassed: no statewide marker; certification is attested.
        **parse_report.fields(parse_report.NOT_STATED),
        contest_total_reconciliation="passed",
        county_reports=reports,
    )
    if polled:
        status = unit_status(source, contract, manifest, accepted)
        county_bundle.write_status(output, status)
        stats.update(
            county_feed_rows=len(status),
            expected_counties=len(status),
            counties_with_counts=len(accepted),
            coverage_complete=all(r["collection_status"] == "current" for r in status),
        )


WARD_REPORT = "certified-ward-by-ward.xlsx"
MAX_WARD_ROWS = 20_000  # the Governor's sheet is about 3,700 rows; no tracked sheet is near this


def squashed(name):
    return re.sub(r"[^a-z]", "", str(name).lower())


def ward_sheet(rows, label):
    """(candidate headers, {county: its County Totals}, Office Totals) of one contest's sheet.

    The sheet prints "Total Votes Cast" and each candidate's party above the candidates' names,
    then each county's name beside its first municipality row. Every row's total is the sum of
    its candidates, each county's rows add up to its County Totals, and the counties add up to
    the Office Totals."""
    head = next((i for i, r in enumerate(rows) if "Total Votes Cast" in r), None)
    if head is None:
        raise ValueError(f"{label}: no Total Votes Cast column")
    first = rows[head].index("Total Votes Cast")
    # A candidate is a column with a name; a column with none (the sheet leaves one blank) holds
    # nothing, which is checked on every row.
    columns = [i for i, n in enumerate(rows[head + 1]) if i > first and n not in (None, "")]
    if not columns:
        raise ValueError(f"{label}: no candidate headers")
    headers = [" ".join(str(rows[head + 1][i]).split()) for i in columns]
    used = {0, 1, first, *columns}
    sums, county, totals, office = {}, None, {}, None
    for line in rows[head + 2 :]:
        place = line[1] if len(line) > 1 else None
        if place in (None, "") and line and line[0] == "Office Totals:":
            place = line[0]  # the final row labels itself in the county column
        if place in (None, "") or not isinstance(place, str):
            continue
        line = [*line, *[None] * (max(columns) + 1 - len(line))]
        values = [line[first], *(line[i] for i in columns)]
        if any(v not in (None, "") for i, v in enumerate(line) if i not in used) or not all(
            isinstance(v, int) and v >= 0 for v in values
        ):
            raise ValueError(f"{label}: {place!r} has a count that is not a whole number")
        if values[0] != sum(values[1:]):
            raise ValueError(f"{label}: {place!r} candidates do not add up to its total")
        if place == "Office Totals:":
            office = values
            break
        if line[0] not in (None, ""):
            county = str(line[0]).strip()
            if county in sums:
                raise ValueError(f"{label}: county {county} appears twice")
            sums[county] = [0] * len(values)
        if county is None:
            raise ValueError(f"{label}: {place!r} is before the first county")
        if place == "County Totals:":
            if county in totals:
                raise ValueError(f"{label}: {county} has two County Totals rows")
            totals[county] = values
        else:
            sums[county] = [a + b for a, b in zip(sums[county], values)]
    if office is None or set(totals) != set(sums):
        raise ValueError(f"{label}: a county lacks its County Totals or there is no Office Totals")
    if any(totals[c] != sums[c] for c in totals):
        raise ValueError(f"{label}: a county's rows do not add up to its County Totals")
    if [sum(v[i] for v in totals.values()) for i in range(len(office))] != office:
        raise ValueError(f"{label}: counties do not add up to the Office Totals")
    return headers, totals, office


def parse_ward_report(archive_path, name, source, settings, output, stats, reference=None):
    """The Elections Commission's certified Ward by Ward Report, for the Governor and the House."""
    from election_pipeline.parsers import certified

    if source.election_date != "2026-11-03" or source.state != "WI":
        raise ValueError("Unsupported Wisconsin source/election")
    races = reviewed_races()
    data = certified.read(archive_path, name, settings)
    book = Workbook(data, settings)
    try:
        found = {}
        for sheet in book.sheets:
            lines = book.rows(sheet, max_rows=MAX_WARD_ROWS)
            if not any("Total Votes Cast" in line for line in lines):
                continue  # the document map
            heading = [[c for c in line if c not in (None, "")] for line in lines[:12]]
            title = next((c[0] for c in heading if c and str(c[0]).isupper()), "")
            race = race_of(str(title))
            if race is None:
                continue  # an office this election does not track
            if race in found:
                raise ValueError(f"{race}: more than one sheet in the Wisconsin report")
            found[race] = ward_sheet(lines, race)
    finally:
        book.close()
    if set(found) != set(races):
        raise ValueError("The Wisconsin report lacks a Governor or House sheet")
    rows = []
    for race, (headers, totals, office) in sorted(found.items()):
        expected = {squashed(c): c for c in ROSTERS["WI"][race]["counties"]}
        places = {}
        for county, values in totals.items():
            if squashed(county) not in expected:
                raise ValueError(f"{race}: the report names a county {county!r} not on the roster")
            places[expected[squashed(county)]] = values
        statewide, write_in = races[race].split(list(zip(headers, office[1:])), "statewide")
        tallies = {}
        for county, values in places.items():
            lines = list(zip(headers, values[1:]))
            tallies[county] = races[race].split(lines, f"{county} County")
        for candidate, votes in sorted(statewide.items()):
            if votes != sum(found_[0][candidate] for found_ in tallies.values()):
                raise ValueError(f"{race} {candidate}: counties do not add up to the statewide")
            party = races[race].party[candidate]
            rows.append(row(race, race, candidate, candidate, party, votes))
            for county, (named, _) in sorted(tallies.items()):
                rows.append(row(race, race, candidate, candidate, party, named[candidate], county))
        rows.append(row(race, race, WRITE_IN[0], WRITE_IN[1], "", write_in))
        for county, (_, written) in sorted(tallies.items()):
            rows.append(row(race, race, WRITE_IN[0], WRITE_IN[1], "", written, county))
        if write_in != sum(w for _, w in tallies.values()):
            raise ValueError(f"{race}: counties do not add up to the statewide write-ins")
        verify_scope("WI", race, sorted(races[race].ballot), sorted(places))
    finish(rows, source, settings, output, stats, reference=reference)
    # Every county is in the canvass: each is current as of the file's download, so the release
    # holds a status row for each, as a polled county bundle's does.
    with zipfile.ZipFile(archive_path) as archive:
        stamp = datetime(*archive.getinfo(name).date_time, tzinfo=timezone.utc).isoformat()
    table = counties.table("WI")
    health = [
        {
            **dict.fromkeys(county_bundle.STATUS_FIELDS),
            "source_line": line,
            "election_date": source.election_date,
            "state": "WI",
            "county": county,
            "county_fips": table.resolve(county),
            "collection_status": "current",
            "raw_sha256": hashlib.sha256(data).hexdigest(),
            "last_attempt_at": stamp,
            "last_success_at": stamp,
            "absentee_scope": "unspecified",
            "affidavit_scope": "unspecified",
        }
        for line, county in enumerate(ROSTERS["WI"]["WI-ST-GOV"]["counties"], 2)
    ]
    county_bundle.write_status(output, health)
    stats.update(
        certified_file=name,
        certified_format="wi_ward_by_ward_xlsx",
        contest_total_reconciliation="passed",
        county_feed_rows=len(health),
        expected_counties=len(health),
        counties_with_counts=len(health),
        coverage_complete=True,
    )


CERTIFIED = {WARD_REPORT: parse_ward_report}
