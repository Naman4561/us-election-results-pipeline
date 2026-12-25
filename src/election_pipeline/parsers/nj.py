"""New Jersey: its 21 county clerks' results, assembled into one zip by hand.

New Jersey publishes no statewide results before it certifies; each county clerk posts
its own. ``scripts/nj_bundle.py`` assembles them into ``results.zip``: each Clarity
county's ``summary.json`` and ``electionsettings.json``; Camden's, Hunterdon's,
Sussex's and Warren's ES&S "Summary Results Report" PDFs; Salem's results page; and
Bergen's results summary as printed from its site; with ``sources.json`` naming each
member's address and SHA-256.

The reviewed table ``resources/nj_2026_contests.json`` names, for every county, the
title of each selected contest there, and for every race its ballot candidates (one
party each; New Jersey's minor "parties" are ballot slogans and stand as IND) and the
spellings counties print them in. In each county every ballot candidate of each of its
races must be found once; every other line of a contest is a write-in, kept as one
"Write-in" line (Burlington lists each written-in name). Each county's own check: a
Clarity contest's candidates add up to its total, an ES&S contest's candidates and
write-ins to its "Total Votes Cast", Bergen's and Salem's printed percentages agree with
their votes, and Salem's precincts add up to its countywide table. Statewide totals are
the 21 counties' sums. The newest county update time is the report time.
"""

import dataclasses
import hashlib
import html
import io
import json
import re
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from election_pipeline import counties, county_bundle, elections, parse_report
from election_pipeline.parsers import clarity
from election_pipeline.parsers.local import ballot, pdf
from election_pipeline.parsers.readers import count, formatted_count, row
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.scope import verify_scope
from election_pipeline.storage import file_hash

WRITE_IN = ("write-in", "Write-in")
EASTERN = timezone(timedelta(hours=-5))
MAX_BYTES = 30_000_000
# The import zip's layout, for scripts/pack_import.py (election_pipeline.packing).
PACK = {"listing": "sources.json"}
MAX_PAGES = 400
# Leading or trailing party marks counties print beside a name.
MARKS = re.compile(
    r"^(?:REP|DEM|IND|NON|NP[A-D]|ETC|SWP|SIG|HSF|N-[A-F]|NM[0-9A-D]|NO[CD])\s+|\s+\([A-Z]\)$"
)


def units():
    """The county contract (``tables/nj-units.json``): each county's unit, its format and the
    files its results come from, which must be exactly the counties of the reviewed contest table
    in the same formats. A unit is one file (a ``member`` and, unless the operator saves it by
    hand, a ``url``) or several (``files``), where a file with a ``path`` is found under the
    version its unit's ``pointer`` file names."""
    value = ballot.table("nj-units.json")
    contests = ballot.table("nj-contests.json")["counties"]
    if (value["state"], value["election_date"]) != ("NJ", "2026-11-03"):
        raise ValueError("New Jersey's units are for another election")
    keys = [unit["key"] for unit in value["counties"]]
    if len(set(keys)) != len(keys) or set(keys) != set(contests):
        raise ValueError("New Jersey's units are not the counties of its contest table")
    members = []
    for unit in value["counties"]:
        if unit["format"] != contests[unit["key"]]["format"]:
            raise ValueError(f"{unit['key']}: the unit's format differs from the contest table's")
        if ("files" in unit) == ("member" in unit):
            raise ValueError(f"{unit['key']}: a unit is one member or a list of files")
        files = unit.get("files") or [unit]
        pointers = [f for f in files if f.get("pointer")]
        if any(f.get("path") for f in files) != (len(pointers) == 1) or len(pointers) > 1:
            raise ValueError(f"{unit['key']}: versioned files need exactly one pointer")
        for f in files:
            members.append(f["member"])
            if f.get("path") and f.get("url"):
                raise ValueError(f"{unit['key']}: a versioned file has a path, not an address")
            if f.get("url") and not f["url"].startswith("https://"):
                raise ValueError(f"{unit['key']}: addresses are https")
            if f.get("max_bytes", 1) not in range(1, MAX_BYTES + 1):
                raise ValueError(f"{unit['key']}: a size limit is up to {MAX_BYTES} bytes")
    if len(set(members)) != len(members):
        raise ValueError("New Jersey's units name a member twice")
    return value


ESS = ("camden", "hunterdon", "sussex", "warren")
COUNT = r"[0-9]{1,3}(?:,[0-9]{3})*"


def pdf_text(raw, label, titles=None):
    """The PDF's pages as layout text. With ``titles``, pages are read only until every title
    has been seen and one more page after it (a summary report's precinct pages after its
    summary, 270 of Camden's 278, are not needed)."""
    return pdf.pages(
        raw, label, max_pages=MAX_PAGES, max_chars=MAX_BYTES, layout=True, titles=titles
    )


def ess_county(raw, county, titles):
    """{race: lines} from an ES&S Summary Results Report: each contest's candidate and
    write-in lines (TOTAL column). A contest ends with its "Write-In Totals" (and that
    line's "Not Assigned" detail) and, where the report prints it, "Total Votes Cast",
    which the lines must add up to; a report without it (Hunterdon) prints each line's
    vote methods, which must add up to its TOTAL instead."""
    pages = pdf_text(raw, county, titles)
    if "OFFICIAL" not in pages[0][:600] and "OFFICIAL" not in pages[min(1, len(pages) - 1)][:600]:
        raise ValueError(f"{county}: not the county's official summary report")
    lines = [line.strip() for page in pages for line in page.splitlines()]
    found = {}
    for title, race in titles.items():
        starts = [i for i, line in enumerate(lines) if " ".join(line.split()) == title]
        if not starts:
            raise ValueError(f"{county} {race}: contest {title!r} not in its report")
        # A report repeats each contest per precinct after its summary; the first is it.
        block, methods, total, written = [], [], None, False
        for line in lines[starts[0] + 1 :]:
            if line.startswith("Total Votes Cast"):
                total = formatted_count(re.search(COUNT, line[16:])[0], "total")
                break
            match = re.fullmatch(rf"(.+?)\s+({COUNT})((?:\s+(?:{COUNT}|[0-9.]+%))*)", line)
            if not match or line.startswith(("Vote For", "TOTAL", "Day", "Voting")):
                if written and line:
                    break
                continue
            label = match[1]
            if label == "Not Assigned":
                continue
            if written:
                break
            values = re.findall(COUNT + r"(?!\.|%|[0-9])", match[3])
            block.append((label, formatted_count(match[2], "votes")))
            methods.append([formatted_count(v, "votes") for v in values])
            written = label == "Write-In Totals"
        if not written:
            raise ValueError(f"{county} {race}: contest has no write-in line where expected")
        if total is not None:
            if sum(v for _, v in block) != total:
                raise ValueError(f"{county} {race}: lines do not add up to Total Votes Cast")
        elif not all(m and sum(m) == v for m, (_, v) in zip(methods, block)):
            raise ValueError(f"{county} {race}: a line's vote methods do not add up to it")
        found[race] = [(re.sub(r"^Write-In Totals$", "Write-in", n), v) for n, v in block]
    return found


def percent_checked(lines, label):
    """(name, votes) lines whose printed percentages agree with their votes (to 0.01%)."""
    total = sum(v for _, v, _ in lines)
    for name, votes, percent in lines:
        if total and abs(votes * 100 / total - percent) > 0.006:
            raise ValueError(f"{label}: {name}'s percentage disagrees with the votes")
    return [(n, v) for n, v, _ in lines]


def bergen_county(raw, titles):
    pages = pdf_text(raw, "bergen")
    text = "\n".join(pages)
    if "OFFICIAL 2026 GENERAL ELECTION RESULTS" not in text and "2026 General Election" not in text:
        raise ValueError("bergen: not the county's 2026 general election results")
    updated = re.search(r"Website Updated: ([0-9/]+ [0-9:]+ [AP]M)", text)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    found = {}
    for title, race in titles.items():
        start = lines.index(title) if title in lines else None
        if start is None:
            raise ValueError(f"bergen {race}: contest {title!r} not in its results")
        block = []
        for line in lines[start + 2 :]:
            match = re.fullmatch(rf"(.+?) ({COUNT}) ([0-9.]+)%", line)
            if not match:
                if block and line:
                    break
                continue
            block.append((match[1], formatted_count(match[2], "votes"), float(match[3])))
        found[race] = percent_checked(block, f"bergen {race}")
    when = datetime.strptime(updated[1], "%m/%d/%Y %I:%M:%S %p").replace(tzinfo=EASTERN)
    return found, when


SALEM_LINE = re.compile(r"\['((?:[^'\\]|\\.)*)',\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+)\]")


def salem_county(raw, titles):
    """{race: lines} from Salem's results page: each countywide contest's data array
    ([name, mail, early, Election Day, provisional, total]), whose totals the contest's
    precinct tables must add up to. Its four methods do not add up to its totals (they
    leave out another kind of ballot), so only the totals are used."""
    page = raw.decode("utf-8", errors="replace")
    updated = re.search(r'id="lblLastPublishedDateTime" class="updated-at">([^<]+)<', page)
    found, precincts = {}, {}
    for match in re.finditer(r'<span class="race-title">([^<]+)</span>', page):
        title = html.unescape(" ".join(match[1].split()))
        place, _, contest = title.rpartition(" - ")
        if place and contest in titles:
            # A precinct's table: candidate name and total votes cells.
            body = page[match.end() : page.find("</tbody>", match.end())]
            cells = re.findall(
                r'<td dc="true"[^>]*><span[^>]*>([^<]+)</span>.*?<td dv="true"[^>]*>([^<]*)</td>',
                body,
                re.S,
            )
            sums = precincts.setdefault(titles[contest], {})
            for name, votes in cells:
                name = html.unescape(name.strip())
                sums[name] = sums.get(name, 0) + formatted_count(votes.strip(), "votes")
        elif not place and title in titles:
            race = titles[title]
            start = page.find("[[", match.end())
            data = page[start : page.find("]];", start) + 2]
            lines = []
            for name, *values in SALEM_LINE.findall(data):
                lines.append((html.unescape(name.replace("\\'", "'")), count(int(values[-1]))))
            if race in found or not lines:
                raise ValueError(f"salem {race}: countywide contest missing or repeated")
            found[race] = lines
    for race, lines in found.items():
        if precincts.get(race) != dict(lines):
            raise ValueError(f"salem {race}: precincts do not add up to the countywide table")
    when = datetime.strptime(updated[1].strip(), "%m/%d/%Y %I:%M:%S %p").replace(tzinfo=EASTERN)
    return found, when


def read_files(key, entry, get, settings):
    """One county's {race: lines} and its report time (None where its report prints none), read
    from its files by role: ``get("settings")`` and ``get("summary")`` for a Clarity county, else
    ``get("report")``. Both the old import zips and the county bundles read through this."""
    titles = {" ".join(t.split()): race for t, race in entry["contests"].items()}
    kind, when = entry["format"], None
    if kind == "clarity":
        found, when = clarity.site_summary(
            get("settings"),
            get("summary"),
            label=key,
            parents={"nj"},
            zones=("EST", "EDT"),
            titles=titles,
            settings=settings,
        )
        by_race = {race: lines for race, (lines, _) in found.items()}
    elif kind == "ess":
        by_race = ess_county(get("report"), key, titles)
    elif kind == "bergen":
        by_race, when = bergen_county(get("report"), titles)
    elif kind == "salem":
        by_race, when = salem_county(get("report"), titles)
    else:
        raise ValueError(f"{key}: unknown New Jersey results format {kind!r}")
    if set(by_race) != set(titles.values()):
        raise ValueError(f"{key}: a selected contest is missing")
    return by_race, when


# The county bundle's interface (collectors.county_files and county_bundle ask the state's
# parser for these).
BUNDLE = "county-status.json"
OPTIONS = set()
COUNTY_CERTIFIED = "CertifiedRecap"  # New Jersey takes none; the bundle module asks every parser
CERTIFIED_BYTES = MAX_BYTES  # the largest member a bundle may hold
FINAL_ISSUES = set()
stamp = county_bundle.stamp


def policy_bytes():
    return elections.table("nj-units.json").replace(b"\r\n", b"\n")


def __getattr__(name):
    """``POLICY_SHA256``: the fingerprint of the county contract, which a bundle records."""
    if name == "POLICY_SHA256":
        return hashlib.sha256(policy_bytes()).hexdigest()
    raise AttributeError(name)


def validate_source(source):
    """The county contract, if ``source`` is the New Jersey county bundle it describes."""
    contract = units()
    members = {BUNDLE}
    for unit in contract["counties"]:
        members.update(f["member"] for f in unit.get("files") or [unit])
    if (
        source.state != "NJ"
        or source.election_date != contract["election_date"]
        or source.dataset != "election_results"
        or source.format != "bundle"
        or source.primary_filename != BUNDLE
        or set(source.expected_members) != members
    ):
        raise ValueError("Source differs from the reviewed New Jersey county contract")
    return contract


STATUS_OPTIONAL = True  # a publication from an old import zip has no unit status
MANUAL_COMPLETE = True  # a county saved by hand is complete coverage, not a stale feed
COUNTY_BASIS = "collected_county_reports"  # how the dashboard words the coverage of its counties


def source_notes():
    """A note a county's source adds on the dashboard: New Jersey's counties have none."""
    return {}


def legacy_source(source):
    """The definition New Jersey had before its counties were polled (one import zip
    from scripts/nj_bundle.py): the same state, read by this parser's legacy path."""
    return dataclasses.replace(
        source,
        primary_filename="results.zip",
        expected_members=("results.zip",),
        supplemental_members=(),
        files=(),
        collector_overrides=(),
    )


LEGACY = "results.zip"  # the member of an import zip: the zip scripts/nj_bundle.py assembled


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


def unit_status(source, contract, manifest, accepted):
    """One row per county for county_feeds.csv: how its collection stands and what it reported."""
    table = counties.table("NJ")
    rows = []
    for unit in contract["counties"]:
        record, parsed = manifest["counties"][unit["key"]], accepted[unit["key"]][2]
        name = ballot.table("nj-contests.json")["counties"][unit["key"]]["name"]
        issue = record.get("issue")
        files = record.get("files") or {}
        when = parsed.get("report_generated_at")
        rows.append(
            {
                "source_line": len(rows) + 2,
                "election_date": source.election_date,
                "state": "NJ",
                "county": name,
                "county_fips": table.resolve(name),
                "collection_status": record["status"],
                "source_url": record.get("url") or (files.get("summary") or {}).get("url"),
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
                    else "source_check_failed"
                    if issue
                    else None
                ),
            }
        )
    return rows


def read_county(raw, county, contract=None):
    """A county unit's accepted files ({role: bytes}, or the report's bytes for a unit of one
    file) as {"by_race": {race: lines}, "report_generated_at": ISO time or None}."""
    from election_pipeline.settings import CollectorSettings

    entry = ballot.table("nj-contests.json")["counties"][county["key"]]
    files = raw if isinstance(raw, dict) else {"report": raw}
    by_race, when = read_files(county["key"], entry, files.__getitem__, CollectorSettings())
    return {"by_race": by_race, "report_generated_at": when.isoformat() if when else None}


def read_snapshot(raw, county, contract, record):
    review = record.get("review")
    if review is None:
        return read_county(raw, county, contract)
    parsed = read_reviewed(raw, county, contract, review)
    if (
        record.get("url") != review["source_url"]
        or record.get("status") != "stale"
        or record.get("issue") != "ManualSnapshot"
        or stamp(record.get("last_success_at")) != stamp(review["observed_at"])
    ):
        raise ValueError("An imported county must keep its saved-original label")
    return parsed


# What the generic intake (county_import) asks for. A county whose site refuses the collector has
# its original file saved by the operator; the "review" is only a receipt of where it came from,
# because the county's own reader reads the original (nothing is transcribed).
OBSERVED_AFTER = "2026-11-03T00:00:00-05:00"
RECEIPT = {
    "state",
    "county",
    "election_date",
    "raw_sha256",
    "source_url",
    "observed_at",
    "saved_by",
    "how",
}


def review_template(source, contract, county, file):
    """The receipt an operator completes for ``file``: where it came from, when and by whom."""
    return {
        "state": source.state,
        "county": county["key"],
        "election_date": source.election_date,
        "raw_sha256": file_hash(Path(file)),
        "source_url": county.get("url"),
        "observed_at": None,
        "saved_by": None,
        "how": None,
    }


def read_reviewed(raw, county, contract, review):
    """A county's original, saved by the operator, read by the county's own reader once its receipt
    is checked: it names this county, state and election, the file's SHA-256, the page it came from
    (or none), when it was saved, and who saved it and how."""
    if "files" in county:
        raise ValueError(f"{county['key']}: only a unit of one file can be saved by hand")
    if not isinstance(review, dict) or set(review) != RECEIPT:
        raise ValueError("A saved original's receipt has exactly: " + ", ".join(sorted(RECEIPT)))
    if (
        review["state"] != "NJ"
        or review["county"] != county["key"]
        or review["election_date"] != contract["election_date"]
        or review["raw_sha256"] != hashlib.sha256(raw).hexdigest()
    ):
        raise ValueError("The receipt is for another county, election or file")
    url = review["source_url"]
    if url is not None and not (isinstance(url, str) and url.startswith("https://")):
        raise ValueError("A receipt's address is an https page, or none")
    for field in ("saved_by", "how"):
        if not isinstance(review[field], str) or not review[field].strip():
            raise ValueError(f"The receipt does not say {field.replace('_', ' ')}")
    county_bundle.stamp(review["observed_at"])
    return read_county(raw, county, contract)


def previous_counties(archive_path, source):
    return county_bundle.previous_counties(sys.modules[__name__], archive_path, source)


def read_bundle(archive_path, source):
    return county_bundle.read_bundle(sys.modules[__name__], archive_path, source)


def parse(archive_path, source, settings, output, stats, reference=None):
    from election_pipeline.states import state_adapter

    if source.election_date != "2026-11-03" or source.state != "NJ":
        raise ValueError("Unsupported New Jersey source/election")
    reviewed = ballot.table("nj-contests.json")
    rules = ballot.Rules(reviewed["names"])
    races = {race: ballot.Race(race, e, rules) for race, e in reviewed["races"].items()}
    if set(races) != set(state_adapter("NJ").races):
        raise ValueError("New Jersey's reviewed table does not cover its races")
    counties = reviewed["counties"]
    results, times = {}, []
    # The archive says what it is: a county bundle, or the import zip an earlier release stored
    # (the nightly reproduction parses those with the current code, whatever the source says).
    polled = is_bundle(archive_path)
    if polled:
        # A county bundle: every county's accepted files, read as they were collected.
        contract, manifest, accepted = read_bundle(archive_path, source)
        if set(accepted) != set(counties):
            missing = ", ".join(sorted(set(counties) - set(accepted)))
            raise ValueError(f"No accepted results for: {missing}")
        for county, (_, _, parsed, _) in sorted(accepted.items()):
            results[county] = parsed["by_race"]
            if parsed["report_generated_at"]:
                times.append(datetime.fromisoformat(parsed["report_generated_at"]))
    else:
        # An import zip assembled by hand (scripts/nj_bundle.py), kept as it was imported.
        with zipfile.ZipFile(archive_path) as archive:
            raw = archive.read(LEGACY)
        # The old zip names a Clarity county's files clarity/<county>.settings.json and
        # .summary.json; every other unit's member is the unit table's.
        members = {
            unit["key"]: (
                {r: f"clarity/{unit['key']}.{r}.json" for r in ("settings", "summary")}
                if "files" in unit
                else {"report": unit["member"]}
            )
            for unit in units()["counties"]
        }
        with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
            entries = bundle.infolist()
            if len(entries) > 60 or any(
                e.file_size > MAX_BYTES or e.flag_bits & 1 for e in entries
            ):
                raise ValueError("New Jersey import has too many, too large or encrypted files")
            listing = json.loads(bundle.read("sources.json"))
            for name, entry in listing.items():
                if hashlib.sha256(bundle.read(name)).hexdigest() != entry["sha256"]:
                    raise ValueError(f"New Jersey {name} differs from its listed SHA-256")
            if set(listing) != {e.filename for e in entries} - {"sources.json"}:
                raise ValueError("New Jersey import's listing does not match its files")
            for county, entry in sorted(counties.items()):
                names = members[county]
                results[county], when = read_files(
                    county, entry, lambda role, names=names: bundle.read(names[role]), settings
                )
                if when:
                    times.append(when)
    rows, statewide, places = [], {}, {}
    for county, by_race in sorted(results.items()):
        name = counties[county]["name"]
        for race, lines in by_race.items():
            found, write_in = races[race].split(lines, f"{name} County")
            totals = statewide.setdefault(race, {})
            for candidate, votes in found.items():
                party = next(p for n, p in races[race].names.values() if n == candidate)
                rows.append(row(race, race, candidate, candidate, party, votes, name))
                totals[candidate] = totals.get(candidate, 0) + votes
            rows.append(row(race, race, WRITE_IN[0], WRITE_IN[1], "", write_in, name))
            totals[WRITE_IN[1]] = totals.get(WRITE_IN[1], 0) + write_in
            places.setdefault(race, []).append(name)
    for race, totals in statewide.items():
        for candidate, votes in totals.items():
            if candidate == WRITE_IN[1]:
                rows.append(row(race, race, WRITE_IN[0], WRITE_IN[1], "", votes))
                continue
            party = next(p for n, p in races[race].names.values() if n == candidate)
            rows.append(row(race, race, candidate, candidate, party, votes))
        verify_scope("NJ", race, sorted(races[race].ballot), sorted(places[race]))
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(
        source_generated_at=max(times).isoformat(),
        source_update_text=f"newest county update {max(times).isoformat()}",
        # County reports: no statewide marker; certification is attested.
        **parse_report.fields(parse_report.NOT_STATED),
        contest_total_reconciliation="passed",
    )
    if polled:
        status = unit_status(source, contract, manifest, accepted)
        county_bundle.write_status(output, status)
        stats.update(
            county_feed_rows=len(status),
            expected_counties=len(counties),
            counties_with_counts=len(accepted),
            coverage_complete=all(r["collection_status"] == "current" for r in status),
        )


# The certified file: the Division of Elections' "Official General Election Results" for the
# U.S. Senate and the U.S. House, two PDFs ("Official List"), zipped together as they were
# downloaded (python -m zipfile -c certified.zip us-senate.pdf us-house.pdf).
OFFICIAL_LISTS = "certified-official-lists.zip"
LISTS = {
    "us-senate.pdf": "Candidates for US Senate",
    "us-house.pdf": "Candidates for House of Representatives",
}
LIST_PAGES = 40
LIST_FOOTER = "For GENERAL ELECTION 11/03/2026 Election"
ORDINALS = (
    "First Second Third Fourth Fifth Sixth Seventh Eighth Ninth Tenth Eleventh Twelfth".split()
)


def list_contests(lines, races, places, label):
    """{race: {candidate: (total, {county: votes})}} from an official list's lines.

    A candidate's block starts with the name (in capitals, then any marks and the address), lists
    each county of the race with the candidate's slogan and votes (a long slogan wraps the votes
    onto a line of their own) and ends with "Total N", which the counties must add up to. A House
    district starts with "<Ordinal> Congressional District:", and ends with "N Total", which its
    candidates must add up to. A page break repeats the candidate's name with nothing under it.
    Every ballot candidate of the reviewed table is found once, with exactly the race's counties.
    """
    by_name = {place.upper(): place for counties in places.values() for place in counties}
    race = races["NJ-US-SEN-2"].race if label == "us-senate.pdf" else None
    found, block, pending = {}, None, None
    for line in lines:
        district = re.match(r"(\w+) Congressional District:", line)
        if district:
            if label != "us-house.pdf" or district[1] not in ORDINALS:
                raise ValueError(f"{label}: unexpected district heading {line!r}")
            heading = f"NJ-US-HOU-{ORDINALS.index(district[1]) + 1:02d}"
            if heading == race:
                continue  # the district's heading repeated at a page break
            if heading in found:
                raise ValueError(f"{label}: {heading} is listed twice")
            race, block = heading, None
            found[race] = {}
            continue
        if race is None:
            continue
        candidates = races[race].ballot
        named = [n for n in candidates if re.match(rf"{re.escape(n.upper())}(?: |$)", line)]
        if named:
            name = max(named, key=len)
            if block is not None and block[0] == name:
                continue  # a heading repeated at a page break
            # A name listed again after its total (a page break's repeat) must have nothing
            # under it: its block is a throwaway one that refuses any county or total.
            repeat = name in found.setdefault(race, {})
            block, pending = (name, {}, repeat), None
            if not repeat:
                found[race][name] = (None, block[1])
            continue
        total = re.fullmatch(rf"({COUNT})Total", line)
        if total:
            sums = sum(v for v, _ in found[race].values() if v is not None)
            if formatted_count(total[1], "district total") != sums:
                raise ValueError(f"{race}: the candidates do not add up to the district total")
            block = None
            continue
        if block is None:
            continue
        name, by_county, repeat = block
        total = re.fullmatch(rf"Total ({COUNT})", line)
        if total:
            votes = formatted_count(total[1], "total")
            if repeat:
                raise ValueError(f"{race}: {name} is listed twice")
            if sum(by_county.values()) != votes:
                raise ValueError(f"{race}: {name}'s counties do not add up to the total")
            found[race][name] = (votes, by_county)
            block = None
            continue
        place = next((p for p in by_name if line.startswith(p + " ")), None)
        votes = re.search(rf" ({COUNT})$", line)
        county = None
        if place and votes:
            county, value, pending = by_name[place], votes[1], None
        elif place:
            pending = place
        elif pending and re.fullmatch(COUNT, line):
            county, value, pending = by_name[pending], line, None
        if county is not None:
            if repeat or county in by_county or county not in places[race]:
                raise ValueError(f"{race}: {name}'s votes in {county} are listed twice or stray")
            by_county[county] = formatted_count(value, "votes")
    for race, results in found.items():
        if set(results) != races[race].ballot:
            raise ValueError(f"{race}: the official list's candidates are not the ballot's")
        for name, (votes, by_county) in results.items():
            if votes is None or set(by_county) != set(places[race]):
                raise ValueError(f"{race}: {name} lacks a total or a county of the race")
    return found


def parse_official_lists(archive_path, name, source, settings, output, stats, reference=None):
    """The certified official lists, with every county of every race."""
    from election_pipeline.parsers import certified
    from election_pipeline.states import state_adapter

    if source.election_date != "2026-11-03" or source.state != "NJ":
        raise ValueError("Unsupported New Jersey source/election")
    reviewed = ballot.table("nj-contests.json")
    rules = ballot.Rules(reviewed["names"])
    races = {race: ballot.Race(race, e, rules) for race, e in reviewed["races"].items()}
    if set(races) != set(state_adapter("NJ").races):
        raise ValueError("New Jersey's reviewed table does not cover its races")
    places = {}
    for county in reviewed["counties"].values():
        for race in county["contests"].values():
            places.setdefault(race, []).append(county["name"])
    raw = certified.read(archive_path, name, settings)
    found = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as lists:
        entries = lists.infolist()
        if sorted(e.filename for e in entries) != sorted(LISTS) or any(
            e.flag_bits & 1 or e.file_size > MAX_BYTES for e in entries
        ):
            raise ValueError("New Jersey's official lists: expected " + " and ".join(LISTS))
        for label, title in LISTS.items():
            pages = pdf.pages(lists.read(label), label, max_pages=LIST_PAGES, max_chars=MAX_BYTES)
            if not all(title in p and LIST_FOOTER in p and "Official List" in p for p in pages):
                raise ValueError(f"{label}: a page is not the 2026 general election official list")
            lines = [" ".join(line.split()) for p in pages for line in p.splitlines()]
            found |= list_contests([x for x in lines if x], races, places, label)
    if set(found) != set(races):
        raise ValueError("New Jersey's official lists lack a race")
    rows = []
    for race, results in sorted(found.items()):
        for candidate, (votes, by_county) in sorted(results.items()):
            party = races[race].party[candidate]
            rows.append(row(race, race, candidate, candidate, party, votes))
            for county, county_votes in sorted(by_county.items()):
                rows.append(row(race, race, candidate, candidate, party, county_votes, county))
        verify_scope("NJ", race, sorted(results), sorted(places[race]))
    finish(rows, source, settings, output, stats, reference=reference)
    # Every county is in the lists: each is current as of the file's download, so the release
    # holds a status row for each, as the polled county bundle's does.
    with zipfile.ZipFile(archive_path) as archive:
        stamp = datetime(*archive.getinfo(name).date_time, tzinfo=timezone.utc).isoformat()
    table = counties.table("NJ")
    names = sorted(county["name"] for county in reviewed["counties"].values())
    health = [
        {
            **dict.fromkeys(county_bundle.STATUS_FIELDS),
            "source_line": line,
            "election_date": source.election_date,
            "state": "NJ",
            "county": county,
            "county_fips": table.resolve(county),
            "collection_status": "current",
            "raw_sha256": hashlib.sha256(raw).hexdigest(),
            "last_attempt_at": stamp,
            "last_success_at": stamp,
            "absentee_scope": "unspecified",
            "affidavit_scope": "unspecified",
        }
        for line, county in enumerate(names, 2)
    ]
    county_bundle.write_status(output, health)
    stats.update(
        certified_file=name,
        certified_format="nj_official_list_pdf",
        contest_total_reconciliation="passed",
        county_feed_rows=len(health),
        expected_counties=len(health),
        counties_with_counts=len(health),
        coverage_complete=True,
    )


CERTIFIED = {OFFICIAL_LISTS: parse_official_lists}
