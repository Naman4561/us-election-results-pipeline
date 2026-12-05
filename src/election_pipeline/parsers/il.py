"""Illinois: each election authority's own results, collected as county bundle units.

The State Board of Elections posts results only after its canvass, in December; each of
Illinois's 108 election authorities posts its own before then: the county clerks or
election commission of the 102 counties, and six city election commissions (Bloomington,
Chicago, Danville, East St. Louis, Galesburg, Rockford), each inside one county. Each
authority is a unit of the county bundle (``tables/il-units.json``): how its results
enter the bundle (``acquisition``: polled by the collector, saved by the operator, or a
reviewed report), the format that reads them, its report kind and its files. The formats:

- ``clarity``: the authority's Clarity results site (``summary.json`` and
  ``electionsettings.json`` of the version its ``current_ver.txt`` names). Each contest's
  candidates must add up to its total; its precincts reporting are kept, so a count still
  under way (McLean's, in November 2026) is shown as partial.
- ``chicago``: the Chicago Board of Elections' results, one file per race: what its
  results page's form returns for the race citywide (each file's ``role`` is the race it
  was requested for; the collector posts the page's own form, with the token the page
  shows). The candidates must add up to the citywide total, and the 50 wards' totals to
  each candidate's citywide count. The responses do not name their contest, so each race's
  candidates must be its reviewed ballot.
- ``platinum``: a county's platinumelectionresults.com race pages (Federal, State and
  Congressional District) for the November 3 election. Each candidate's vote methods
  (Election Day, Vote By Mail, Early Voting, Provisional, Other) must add up to its
  total, which is its count; each contest's precincts reporting are kept.
- ``livevoterturnout``: a county's livevoterturnout.com results page (Effingham). Each
  countywide contest's data array lists four vote methods and a total, which they must
  add up to; the contest's precinct tables must add up to its totals.
- ``pollresults``: a county's pollresults.net results page, whose election data is
  embedded in it. Each race's candidates must add up to its votes counted, and its
  precincts reporting are kept. Ballot candidates are printed with their party; a name
  without one is a write-in.
- ``gbs``: a county's GBS results (``results.json`` of its 2026 general election on
  results.gbsvote.com). Each candidate's vote methods must add up to its votes, and
  write-ins are flagged as such; its precincts reporting are kept as printed.
- ``enhanced_voting``: a county's Enhanced Voting ``data`` document (Williamson). Each
  race's candidates must add up to its vote total, its reporting units are kept, and
  results the site does not mark official cannot be declared the county's canvass.
- ``review``: results no reader takes. Their counts are transcribed into a review for
  the files' SHA-256s and signed by the operator who checked them; where the results
  print a contest total, the counts must add up to it.

An authority's canvass is final: a polled unit whose report is ``canvassed`` is read once
(``poll: once``) and never fetched again. An older state of the source is an import zip
(``results.zip``: ``manifest.json`` and each collected authority's files unchanged, which
``scripts/il_bundle.py`` packed); it stays readable, and ``legacy_imports`` turns it into
the bundle's first version.

The reviewed table ``tables/il-contests.json`` names every race's ballot candidates, their
parties and the spellings authorities print, and each authority's own title for each
selected contest. Each authority must report only the races of its county, and a county
is published once every authority in it is collected: its counts are its authorities'
sums, and between them they must report every race the roster places the county in. In
each race every ballot candidate is found once, and every other line must be a write-in
line; write-ins are kept as one "Write-in" line (a name not in the table is refused, so a
new spelling is reviewed, not counted as a write-in). Statewide votes are the published
counties' sums (``State.collected_counties``); the newest results time is the import's.
"""

import dataclasses
import hashlib
import io
import json
import re
import sys
import zipfile
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path

from election_pipeline import contests, counties, county_bundle, elections, parse_report, reviews
from election_pipeline.parsers import clarity, enhanced_voting, eras
from election_pipeline.parsers.local import ballot, sites
from election_pipeline.parsers.readers import row
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.rosters import ROSTERS
from election_pipeline.parsers.scope import verify_scope
from election_pipeline.storage import file_hash

WRITE_IN = ("write-in", "Write-in")
MAX_BYTES = 30_000_000
REPORTS = ("canvassed", "unofficial")
# The import zip's layout, for scripts/pack_import.py (election_pipeline.packing).
PACK = {"manifest": "manifest.json", "section": "authorities", "review": "{key}.review.json"}
FORMATS = (
    "clarity",
    "chicago",
    "platinum",
    "livevoterturnout",
    "pollresults",
    "gbs",
    "enhanced_voting",
    "sbe",
    "review",
)
# The six city election commissions and the county each lies in; every other authority
# is its county's own and is named by it.
CITIES = {
    "Bloomington": "McLean",
    "Chicago": "Cook",
    "Danville": "Vermilion",
    "East St. Louis": "St. Clair",
    "Galesburg": "Knox",
    "Rockford": "Winnebago",
}
CLARITY_PARENTS = {"il", "wrc"}
# The race every collected county reports (the Senate's), whose precincts the unit status shows.
BASE_RACE = "IL-US-SEN-2"


def review(document, sha256s, label):
    """{race: (lines, precincts or None)} from a signed review of an authority's counts."""
    return reviews.read(document, sha256s, label)


# The county bundle's interface (collectors.county_files and county_bundle ask the state's
# parser for these).
BUNDLE = "county-status.json"
LEGACY = "results.zip"  # the member of an import zip, the layout above
MAX_MEMBERS = 400  # a bundle holds a unit's files, up to four hundred in all
OPTIONS = set()
COUNTY_CERTIFIED = "CertifiedRecap"  # Illinois takes none; the bundle module asks every parser
CERTIFIED_BYTES = MAX_BYTES  # the largest member a bundle may hold
FINAL_ISSUES = {county_bundle.POLLED_ONCE}
STATUS_OPTIONAL = True  # a publication from an old import zip has no unit status
MANUAL_COMPLETE = True  # a county saved by hand is complete coverage, not a stale feed
COUNTY_BASIS = "collected_county_reports"
ACQUISITIONS = ("poll", "saved", "review")
stamp = county_bundle.stamp
# The units contract in effect: the State Board's canvass, or (reading a bundle collected on
# election night) the authorities' own sites. ``using`` switches it for a block of code.
STATE_TABLE = "il-units.json"
COUNTY_TABLE = "il-units-county.json"
_table = ContextVar("il_units_table", default=STATE_TABLE)


@contextmanager
def using(table):
    """Read as the units contract ``table`` names (``COUNTY_TABLE`` for an older bundle)."""
    token = _table.set(table)
    try:
        yield
    finally:
        _table.reset(token)


def ordinal(number):
    """``12`` as the State Board prints a district: 12TH."""
    suffix = (
        "TH" if 10 <= number % 100 <= 20 else {1: "ST", 2: "ND", 3: "RD"}.get(number % 10, "TH")
    )
    return f"{number}{suffix}"


def sbe_titles():
    """{the State Board's title of a contest: race} for the races this pipeline publishes."""
    races = adapter_races()
    titles = {"GOVERNOR AND LIEUTENANT GOVERNOR": "IL-ST-GOV"}
    for race in races:
        if "-US-SEN-" in race:
            titles["UNITED STATES SENATOR"] = race
        elif "-US-HOU-" in race:
            titles[f"{ordinal(int(race.rsplit('-', 1)[1]))} CONGRESS"] = race
    if not set(titles.values()) <= set(races):
        raise ValueError("Illinois's State Board titles name a race the state does not have")
    return titles


def key_of(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def reviewed_table():
    return ballot.table("il-contests.json")


def adapter_races():
    from election_pipeline.states import state_adapter

    return state_adapter("IL").races


def adapter_senate_class():
    from election_pipeline.states import state_adapter

    return state_adapter("IL").senate_class


def reviewed_races():
    """{race: ballot.Race} for each reviewed race; a race not yet reviewed takes no authority."""
    reviewed = reviewed_table()
    if set(reviewed["races"]) != set(adapter_races()):
        raise ValueError("Illinois's reviewed table does not cover its races")
    rules = ballot.Rules(reviewed["names"])
    return {
        race: ballot.Race(race, e, rules)
        for race, e in reviewed["races"].items()
        if e["candidates"]
    }


def county_of():
    """{authority: its county} for the 102 counties and the six city commissions."""
    counties_ = set(ROSTERS["IL"][BASE_RACE]["counties"])
    if not set(CITIES.values()) <= counties_:
        raise ValueError("Illinois city commissions lie outside the roster's counties")
    return {**{c: c for c in counties_}, **CITIES}


def county_races(county):
    """The races a county's authorities must report between them: the reviewed roster's."""
    return {race for race in adapter_races() if county in ROSTERS["IL"][race]["counties"]}


def units():
    """The county contract in effect (``tables/il-units.json``, or ``il-units-county.json`` under
    ``using``): each unit's acquisition (polled, saved by the operator, or a reviewed report), the
    format that reads it, its report kind and its files. The units must be exactly the roster's
    counties and the six city commissions, except that a county read from the State Board
    (format ``sbe``) is its whole county, city commission included, so that commission has no
    unit."""
    value = ballot.table(_table.get())
    if (value["state"], value["election_date"]) != ("IL", "2026-11-03"):
        raise ValueError("Illinois's units are for another election")
    authorities = county_of()
    whole = {u["county"] for u in value["counties"] if u["format"] == "sbe"}
    expected = [a for a in authorities if not (a in CITIES and CITIES[a] in whole)]
    found = [unit["name"] for unit in value["counties"]]
    if sorted(found) != sorted(expected) or len(set(found)) != len(found):
        raise ValueError("Illinois's units are not the authorities of its roster")
    members, keys = [], set()
    for unit in value["counties"]:
        key = unit["key"]
        if key != key_of(unit["name"]) or key in keys:
            raise ValueError(f"{key}: a unit's key is its name's, once")
        keys.add(key)
        if unit["county"] != authorities[unit["name"]]:
            raise ValueError(f"{key}: a unit names the county its authority is in")
        how = unit["acquisition"]
        if how not in ACQUISITIONS or unit["report"] not in REPORTS:
            raise ValueError(f"{key}: unknown acquisition or report kind")
        if (unit["format"] == "review") != (how == "review") or unit["format"] not in FORMATS:
            raise ValueError(f"{key}: a unit is a review exactly when its format is")
        files = unit.get("files") or [unit]
        if ("files" in unit) == ("member" in unit):
            raise ValueError(f"{key}: a unit is one member, or several files")
        if "files" in unit and len(files) == 1 and "form" not in unit:
            raise ValueError(f"{key}: a unit of several files has two or more")
        polled_addresses = [bool(f.get("url") or f.get("path")) for f in files]
        if any(polled_addresses) != (how == "poll") or (
            how == "poll" and not all(polled_addresses)
        ):
            raise ValueError(f"{key}: exactly a polled unit's files have addresses")
        for f in files:
            if f.get("url") and not f["url"].startswith("https://"):
                raise ValueError(f"{key}: an address is https")
            members.append(f["member"])
            if f.get("max_bytes", 1) not in range(1, MAX_BYTES + 1):
                raise ValueError(f"{key}: a size limit is up to {MAX_BYTES} bytes")
        pointers = [f for f in files if f.get("pointer")]
        if any(f.get("path") for f in files) != (len(pointers) == 1) or len(pointers) > 1:
            raise ValueError(f"{key}: versioned files need exactly one pointer")
        if "poll" in unit and (unit["poll"] != "once" or how != "poll"):
            raise ValueError(f"{key}: only a polled unit is read once")
        if ("form" in unit) != (unit["format"] == "chicago") and not (
            unit["format"] == "sbe" and "form" in unit
        ):
            raise ValueError(f"{key}: only Chicago's and the State Board's results are a form")
        if "form" in unit and "files" not in unit:
            raise ValueError(f"{key}: a posted form has its files")
    if len(set(members)) != len(members):
        raise ValueError("Illinois's units name a member twice")
    return value


def source_notes():
    """A note a county's source adds on the dashboard: Illinois's counties have none."""
    return {}


def policy_bytes():
    return elections.table(_table.get()).replace(b"\r\n", b"\n")


def __getattr__(name):
    """``POLICY_SHA256``: the fingerprint of the county contract, which a bundle records."""
    if name == "POLICY_SHA256":
        return hashlib.sha256(policy_bytes()).hexdigest()
    raise AttributeError(name)


def validate_source(source):
    """The county contract, if ``source`` is the Illinois county bundle it describes."""
    contract = units()
    members = {BUNDLE}
    for unit in contract["counties"]:
        members.update(f["member"] for f in unit.get("files") or [unit])
    if (
        source.state != "IL"
        or source.election_date != contract["election_date"]
        or source.dataset != "election_results"
        or source.format != "bundle"
        or source.primary_filename != BUNDLE
        or set(source.expected_members) != members
    ):
        raise ValueError("Source differs from the reviewed Illinois county contract")
    return contract


def legacy_source(source):
    """The definition Illinois had before its authorities were bundled (an import zip from
    scripts/il_bundle.py): the same state, read by this parser's legacy path."""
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


def read_authority(kind, data, authority, report, date, label, settings, site=None):
    """({race: (lines, precincts or None)}, report time or None) of an authority's files, read
    in the format ``kind``. ``data`` is {role: bytes}, in the unit's order."""
    titles = reviewed_table()["titles"].get(authority) or {}
    if kind == "clarity":
        if not {"settings", "summary"} <= set(data):
            raise ValueError(f"{label}: a Clarity site is its settings and summary")
        return clarity.site_summary(
            data["settings"],
            data["summary"],
            label=site,
            entity=site,
            parents=CLARITY_PARENTS,
            zones=("CST", "CDT"),
            titles=titles,
            settings=settings,
        )
    if kind == "platinum":
        return sites.platinum_results(list(data.values()), titles, report, label, date=date), None
    if kind in ("livevoterturnout", "pollresults", "enhanced_voting", "gbs"):
        if len(data) != 1:
            raise ValueError(f"{label}: a {kind} authority is one results file")
        raw = next(iter(data.values()))
        if kind == "enhanced_voting":
            return enhanced_voting.site_summary(
                raw, titles, date=date, canvassed=report == "canvassed", label=label
            )
        if kind == "gbs":
            return sites.gbs_results(raw, titles, report, label, date=date)
        reader = (
            sites.livevoterturnout_results
            if kind == "livevoterturnout"
            else sites.pollresults_results
        )
        return reader(raw, titles, label, date=date)
    if kind == "sbe":
        if len(data) != 1:
            raise ValueError(f"{label}: a State Board county is one page")
        return sites.sbe_results(next(iter(data.values())), sbe_titles(), label, date=date)
    if kind == "chicago":
        # Each file's role is the race it was requested for, under the name the bundle stored
        # it by (IL-SEN, IL-01: ids before they named their level); the race is what it is now.
        senate = adapter_senate_class()
        races = {
            contests.from_legacy(role, senate if role.endswith("-SEN") else None): body
            for role, body in data.items()
        }
        if authority != "Chicago" or not set(races) <= set(adapter_races()):
            raise ValueError(f"{label}: Chicago's results are one file per race")
        return {
            race: (sites.chicago_results(body, race), None) for race, body in races.items()
        }, None
    raise ValueError(f"{label}: unknown format {kind!r}")


def read_unit(raw, unit):
    """({race: (lines, precincts)}, report time or None) of a machine-read unit's files, which
    must be races of the unit's county and (for a county of one authority) all of them."""
    from election_pipeline.settings import CollectorSettings

    data = raw if isinstance(raw, dict) else {"page": raw}
    label = unit["name"]
    found, reported = read_authority(
        unit["format"],
        data,
        unit["name"],
        unit["report"],
        "2026-11-03",
        label,
        CollectorSettings(),
        site=unit.get("site"),
    )
    wanted = county_races(unit["county"])
    if not found or not set(found) <= wanted:
        raise ValueError(f"{label}: reports {sorted(found)}, outside {unit['county']}'s races")
    if (unit["county"] not in CITIES.values() or unit["format"] == "sbe") and set(found) != wanted:
        raise ValueError(f"{label}: reports {sorted(found)}, but its races are {sorted(wanted)}")
    if set(found) - set(reviewed_races()):
        raise ValueError(f"{label}: {sorted(set(found) - set(reviewed_races()))} not yet reviewed")
    return found, reported


def read_county(raw, county, contract=None):
    """A polled unit's accepted files ({role: bytes}, or the bytes of a unit of one file) as
    {"by_race": {race: (lines, precincts)}, "report_generated_at": ISO time or None}."""
    if county["acquisition"] != "poll":
        raise ValueError(f"{county['name']}: only a polled report is read without a receipt")
    found, reported = read_unit(raw, county)
    return {
        "by_race": found,
        "report_generated_at": reported.isoformat() if reported else None,
    }


# What the generic intake (county_import) asks for. An authority whose report the collector
# cannot fetch has its original file saved by the operator, with a receipt of where it came
# from; a report no reader takes also carries the signed review of its counts (reviews.py).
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
            "state": "IL",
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


def read_reviewed(raw, county, contract, review):
    """A saved report read once its receipt (and for a reviewed report, its signed review) is
    checked: the receipt names this authority, state and election and the report's SHA-256,
    where it was saved from (or nowhere), when and by whom, and the time the report itself
    gives (or none); a reviewed report's counts are the signed review's, which must be for
    these very files and add up to what the report prints."""
    expected = {"receipt", *(["review"] if county["acquisition"] == "review" else [])}
    if not isinstance(review, dict) or set(review) != expected:
        raise ValueError(f"A saved report's record has exactly: {', '.join(sorted(expected))}")
    receipt = review["receipt"]
    if not isinstance(receipt, dict) or set(receipt) != RECEIPT:
        raise ValueError("A receipt has exactly: " + ", ".join(sorted(RECEIPT)))
    shas = file_shas(raw, county)
    digest = county_bundle.unit_sha256(shas) if len(shas) > 1 else next(iter(shas.values()))
    if (
        receipt["state"] != "IL"
        or receipt["county"] != county["key"]
        or receipt["election_date"] != contract["election_date"]
        or receipt["raw_sha256"] != digest
    ):
        raise ValueError("The receipt is for another authority, election or file")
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
    label = county["name"]
    if county["acquisition"] == "review":
        document = review["review"]
        if reviews.place(document) != county["name"]:
            raise ValueError(f"{label}: review is for another authority")
        found = reviews.read(document, list(shas.values()), label)
        wanted = county_races(county["county"])
        if not found or not set(found) <= wanted:
            raise ValueError(
                f"{label}: reports {sorted(found)}, outside {county['county']}'s races"
            )
        if set(found) - set(reviewed_races()):
            raise ValueError(
                f"{label}: {sorted(set(found) - set(reviewed_races()))} not yet reviewed"
            )
    else:
        found, when = read_unit(raw, county)
        # The time the report itself gives, where the receipt records none.
        if reported is None and when is not None:
            reported = when.isoformat()
            if when > saved:
                raise ValueError(f"{label}: results time follows the time it was saved")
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
        raise ValueError("An imported authority must keep its saved-report label")
    return parsed


def previous_counties(archive_path, source):
    return county_bundle.previous_counties(sys.modules[__name__], archive_path, source)


def read_bundle(archive_path, source):
    return county_bundle.read_bundle(sys.modules[__name__], archive_path, source)


def pointer_bytes(url):
    """The ``current_ver.txt`` a Clarity file's address was found under: the version the address
    names, which the import zip kept only inside each file's address."""
    match = re.search(r"/([0-9]{1,9})/json/en/[a-z]+\.json$", url)
    if not match:
        raise ValueError("A Clarity file's address names no version")
    return match[1].encode("ascii")


def legacy_imports(archive_path, source, contract):
    """{unit key: (record, report bytes)} for each authority of an import zip kept as it was
    imported, in the form the intake takes: a receipt made from the manifest (the address, when
    it was saved, the report's time) and, for a reviewed report, its signed review as it was
    signed. A Clarity site's ``current_ver.txt`` was not kept in the zip, so it is made from the
    version its files' addresses name."""
    units_by_name = {u["name"]: u for u in contract["counties"]}
    with zipfile.ZipFile(archive_path) as archive:
        inner = zipfile.ZipFile(io.BytesIO(archive.read(LEGACY)))
    found = {}
    manifest = json.loads(inner.read("manifest.json"))["authorities"]
    for name, entry in sorted(manifest.items()):
        unit = units_by_name[name]
        parts = entry["files"]
        raws = [inner.read(part["file"]) for part in parts]
        if [hashlib.sha256(r).hexdigest() for r in raws] != [p["sha256"] for p in parts]:
            raise ValueError(f"{name}: report differs from its listed SHA-256")
        if unit.get("files"):
            by_file = {
                (part.get("role") or f"part{n}"): body
                for n, (part, body) in enumerate(zip(parts, raws, strict=True), 1)
            }
            raw = {}
            for f in unit["files"]:
                if f.get("pointer"):
                    raw[f["role"]] = pointer_bytes(parts[0]["url"])
                else:
                    raw[f["role"]] = by_file[f["role"]]
            digest = county_bundle.unit_sha256(
                {role: hashlib.sha256(body).hexdigest() for role, body in raw.items()}
            )
        else:
            raw = raws[0]
            digest = hashlib.sha256(raw).hexdigest()
        address = unit.get("url") or entry.get("url")
        record = {
            "receipt": {
                "state": "IL",
                "county": unit["key"],
                "election_date": "2026-11-03",
                "raw_sha256": digest,
                "source_url": address if address and address.startswith("http") else None,
                "observed_at": entry["saved_at"],
                "report_time": entry.get("report_time"),
                "saved_by": "the operator (the import's manifest)",
                "how": "assembled into the import zip by scripts/il_bundle.py",
            }
        }
        if unit["acquisition"] == "review":
            record["review"] = json.loads(inner.read(f"{name}.review.json"))
        found[unit["key"]] = (record, raw)
    return found


def file_addresses(unit, raw):
    """{role: address} of a polled unit's files as they were fetched: each file's own address,
    or for one found under the version its pointer names, that version's directory and its path.
    A unit saved by hand has none."""
    files = unit.get("files") or []
    pointer = next((f for f in files if f.get("pointer")), None)
    found = {}
    for f in files:
        if f.get("path"):
            version = raw[pointer["role"]].decode("ascii").strip()
            found[f["role"]] = pointer["url"].rsplit("/", 1)[0] + f"/{version}/" + f["path"]
        elif f.get("url"):
            found[f["role"]] = f["url"]
    return found


def status_label(record):
    issue = record.get("issue")
    return (
        "manual_snapshot"
        if issue == "ManualSnapshot"
        else "polled_once"
        if issue == county_bundle.POLLED_ONCE
        else "source_check_failed"
        if issue
        else None
    )


def unit_status(source, contract, manifest, accepted, by_county):
    """One row per county for county_feeds.csv: how its collection stands and what it reported.
    A county is collected once every authority in it is (a split county, with its city
    commission, is complete only with both); it stands as its least settled authority does."""
    table = counties.table("IL")
    rows = []
    for county in sorted(by_county):
        authorities = by_county[county]
        records = [manifest["counties"][u["key"]] for u in authorities]
        done = all(u["key"] in accepted for u in authorities)
        if not done:
            states = [r["status"] for r in records]
            status = "unavailable" if any(s != "not_collected" for s in states) else "not_collected"
        else:
            status = "current" if all(r["status"] == "current" for r in records) else "stale"
        labels = [status_label(r) for r in records]
        label = (
            "source_check_failed"
            if "source_check_failed" in labels
            else "manual_snapshot"
            if "manual_snapshot" in labels
            else "polled_once"
            if "polled_once" in labels
            else None
        )
        main = authorities[0]
        record = manifest["counties"][main["key"]]
        times = [
            accepted[u["key"]][2]["report_generated_at"]
            for u in authorities
            if u["key"] in accepted and accepted[u["key"]][2]["report_generated_at"]
        ]
        when = max(times, key=stamp) if times and done else None
        precincts = [
            accepted[u["key"]][2]["by_race"].get(BASE_RACE, (None, None))[1]
            for u in authorities
            if u["key"] in accepted
        ]
        counted = done and all(precincts)
        attempts = [r["last_attempt_at"] for r in records if r.get("last_attempt_at")]
        successes = [r["last_success_at"] for r in records if r.get("last_success_at")]
        # A county is as recently checked as its least recently checked authority; a current
        # county's last check is its last success, as every current unit's is.
        success = min(successes, key=stamp) if done and successes else None
        attempt = success if status == "current" else max(attempts, key=stamp) if attempts else None
        # A county not collected yet because an authority in it has nothing is waiting, not failing.
        if status == "unavailable" and label is None:
            label = (
                "awaiting_authority"
                if any(r["status"] == "not_collected" for r in records)
                else "source_check_failed"
            )
        rows.append(
            {
                "source_line": len(rows) + 2,
                "election_date": source.election_date,
                "state": "IL",
                "county": county,
                "county_fips": table.resolve(county),
                "collection_status": status,
                "source_url": record.get("url") or main.get("url"),
                "raw_sha256": record.get("raw_sha256") if done else None,
                "last_attempt_at": attempt,
                "last_success_at": success,
                "report_generated_at": when,
                "report_date": when[:10] if when else None,
                "precincts_reporting": sum(p[0] for p in precincts) if counted else None,
                "precincts_total": sum(p[1] for p in precincts) if counted else None,
                "absentee_scope": "unspecified",
                "affidavit_scope": "unspecified",
                "write_in_votes": None,
                "write_in_label": None,
                "issue": label if status != "not_collected" else None,
            }
        )
    return rows


def legacy_reports(archive_path, source, races):
    """(results, times, kinds, reports) from an import zip kept as it was imported
    (``scripts/il_bundle.py``): {authority: {race: (lines, precincts)}}, the results times,
    {authority: report kind} and each authority's manifest facts."""
    from election_pipeline.settings import CollectorSettings

    settings = CollectorSettings()
    authorities = county_of()
    adapter_races_ = adapter_races()
    with zipfile.ZipFile(archive_path) as archive:
        raw = archive.read(LEGACY)
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        entries = bundle.infolist()
        if len(entries) > 400 or any(e.file_size > MAX_BYTES or e.flag_bits & 1 for e in entries):
            raise ValueError("Illinois import has too many, too large or encrypted files")
        manifest = json.loads(bundle.read("manifest.json"))["authorities"]
        expected = {"manifest.json"}
        results, times, kinds = {}, [], {}
        for authority, entry in sorted(manifest.items()):
            label = authority
            if authority not in authorities:
                raise ValueError(f"Illinois has no election authority {authority!r}")
            if entry["report"] not in REPORTS or entry["format"] not in FORMATS:
                raise ValueError(f"{label}: unknown report kind or format")
            parts = entry["files"]
            data = {}
            for part in parts:
                body = bundle.read(part["file"])
                if hashlib.sha256(body).hexdigest() != part["sha256"]:
                    raise ValueError(f"{label}: file differs from its listed SHA-256")
                data[part.get("role", part["file"])] = body
                expected.add(part["file"])
            saved = datetime.fromisoformat(entry["saved_at"])
            if saved.tzinfo is None:
                raise ValueError(f"{label}: saving time is missing a timezone")
            if entry["format"] == "review":
                name = f"{authority}.review.json"
                expected.add(name)
                document = json.loads(bundle.read(name))
                if reviews.place(document) != authority:
                    raise ValueError(f"{label}: review names another authority")
                found = review(document, [part["sha256"] for part in parts], label)
                reported = entry["report_time"] and datetime.fromisoformat(entry["report_time"])
            else:
                found, reported = read_authority(
                    entry["format"],
                    data,
                    authority,
                    entry["report"],
                    source.election_date,
                    label,
                    settings,
                    site=entry.get("site"),
                )
                if entry["format"] in ("platinum", "chicago"):
                    reported = entry["report_time"] and datetime.fromisoformat(entry["report_time"])
            if reported and (reported.tzinfo is None or reported > saved):
                raise ValueError(f"{label}: results time is missing a timezone or follows saving")
            county = authorities[authority]
            wanted = {race for race in adapter_races_ if county in ROSTERS["IL"][race]["counties"]}
            if not set(found) <= wanted or not found:
                raise ValueError(f"{label}: reports {sorted(found)}, outside {county}'s races")
            if set(found) - set(races):
                raise ValueError(f"{label}: {sorted(set(found) - set(races))} not yet reviewed")
            results[authority], kinds[authority] = found, entry["report"]
            times += [reported] if reported else []
        if {e.filename for e in entries} != expected:
            raise ValueError("Illinois import's files do not match its manifest")
    reports = {
        a: {k: manifest[a].get(k) for k in ("report", "format", "url", "report_time")}
        for a in sorted(results)
    }
    return results, times, kinds, reports


def bundle_reports(archive_path, source):
    """The same from a county bundle: each accepted authority as it was collected or saved. An
    authority not yet accepted is simply not there (a county is published once all of its
    authorities are)."""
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
        elif unit["format"] == "sbe":
            # The board's page prints no time: the canvass is as of when we read it.
            times.append(stamp(record["last_success_at"]))
        receipt = (record.get("review") or {}).get("receipt") or {}
        reports[name] = {
            "report": unit["report"],
            "format": unit["format"],
            "url": receipt.get("source_url")
            or next((f["url"] for f in (unit.get("files") or [unit]) if f.get("url")), None),
            "report_time": when,
        }
    return results, times, kinds, reports, contract, manifest, accepted


def parse(archive_path, source, settings, output, stats, reference=None):
    if source.election_date != "2026-11-03" or source.state != "IL":
        raise ValueError("Unsupported Illinois source/election")
    races = reviewed_races()
    authorities = county_of()
    roster = ROSTERS["IL"]
    counties_ = set(roster[BASE_RACE]["counties"])
    # The archive says what it is: a county bundle, or the import zip an earlier release stored
    # (the nightly reproduction parses those with the current code, whatever the source says).
    polled = is_bundle(archive_path)
    if polled:
        results, times, kinds, reports, contract, manifest, accepted = bundle_reports(
            archive_path, source
        )
        # The authorities are the contract's units: a county read from the State Board is whole.
        authorities = {unit["name"]: unit["county"] for unit in contract["counties"]}
        expected_units = len(authorities)
    else:
        results, times, kinds, reports = legacy_reports(archive_path, source, races)
        expected_units = len(authorities)
    if not results or not times:
        raise ValueError("Illinois import has no authority, or no results time")
    # A county is published once every authority in it is collected.
    members = {}
    for authority, county in authorities.items():
        members.setdefault(county, []).append(authority)
    complete = sorted(c for c in counties_ if all(a in results for a in members[c]))
    waiting = sorted(
        c for c in counties_ if c not in complete and any(a in results for a in members[c])
    )
    rows, statewide, places, partial = [], {}, {}, set()
    for county in complete:
        wanted = county_races(county)
        reported = set().union(*(results[a] for a in members[county]))
        if reported != wanted:
            raise ValueError(
                f"{county}: reports {sorted(reported)}, but its races are {sorted(wanted)}"
            )
        for race in sorted(wanted):
            votes, write_in, precincts = {}, 0, (0, 0)
            for authority in members[county]:
                if race not in results[authority]:
                    continue
                lines, counted = results[authority][race]
                found, extra = races[race].split(lines, authority)
                for candidate, n in found.items():
                    votes[candidate] = votes.get(candidate, 0) + n
                write_in += extra
                precincts = (
                    None
                    if precincts is None or counted is None
                    else (precincts[0] + counted[0], precincts[1] + counted[1])
                )
            reporting, total = precincts if precincts else (None, None)
            if precincts and reporting < total:
                partial.add(county)
            totals = statewide.setdefault(race, {})
            for candidate, n in sorted(votes.items()):
                party = races[race].party[candidate]
                rows.append(
                    row(race, race, candidate, candidate, party, n, county, reporting, total)
                )
                totals[candidate] = totals.get(candidate, 0) + n
            rows.append(
                row(race, race, WRITE_IN[0], WRITE_IN[1], "", write_in, county, reporting, total)
            )
            totals[WRITE_IN[1]] = totals.get(WRITE_IN[1], 0) + write_in
            places.setdefault(race, []).append(county)
    if not complete:
        raise ValueError("Illinois import completes no county")
    for race, totals in sorted(statewide.items()):
        for candidate, votes in totals.items():
            if candidate == WRITE_IN[1]:
                rows.append(row(race, race, WRITE_IN[0], WRITE_IN[1], "", votes))
                continue
            rows.append(row(race, race, candidate, candidate, races[race].party[candidate], votes))
        verify_scope("IL", race, sorted(races[race].ballot), sorted(places[race]), collected=True)
    finish(
        rows, source, settings, output, stats, reference=reference,
        races=sorted(statewide),
    )  # fmt: skip
    canvassed = sum(kinds[a] == "canvassed" for a in results)
    newest = max(times)
    # A county's city commissions are authorities of their own only when the county's own sites
    # are read; the State Board's county is whole.
    authorities_text = (
        f"{len(results)} of {expected_units} election authorities, " if expected_units > 102 else ""
    )
    stats.update(
        source_generated_at=newest.isoformat(),
        source_update_text=(
            f"{len(complete)} of 102 counties ({authorities_text}"
            f"{canvassed} canvassed); partial counts: {', '.join(sorted(partial)) or 'none'}; "
            f"newest results {newest.isoformat()}"
        ),
        # County reports, some canvassed: no statewide marker; certification is attested.
        **parse_report.fields(parse_report.NOT_STATED),
        contest_total_reconciliation="passed",
        counties_waiting=waiting,
        authority_reports=reports,
    )
    if polled:
        by_county = {
            c: [u for u in contract["counties"] if u["county"] == c] for c in sorted(counties_)
        }
        status = unit_status(source, contract, manifest, accepted, by_county)
        county_bundle.write_status(output, status)
        stats.update(
            county_feed_rows=len(status),
            expected_counties=len(status),
            counties_with_counts=len(complete),
            coverage_complete=all(r["collection_status"] == "current" for r in status),
        )


def county_source(source):
    """The definition Illinois had while its authorities' own sites were read (the units of
    ``il-units-county.json``): the same bundle with that contract's members."""
    with using(COUNTY_TABLE):
        contract = units()
    members, polled = {BUNDLE}, {}
    for unit in contract["counties"]:
        members.update(f["member"] for f in unit.get("files") or [unit])
        if unit.get("url"):
            polled[unit["member"]] = unit["url"]
    return dataclasses.replace(
        source,
        expected_members=tuple(sorted(members)),
        supplemental_members=tuple(sorted(members - {BUNDLE} - set(polled))),
        files=tuple(sorted(polled.items())),
    )


def is_county_bundle(archive_path):
    """A bundle collected under the county contract: each authority's own site, one unit apiece
    (the State Board's county pages came after)."""
    with zipfile.ZipFile(archive_path) as archive:
        if BUNDLE not in archive.namelist():
            return False
        recorded = json.loads(archive.read(BUNDLE)).get("policy_sha256")
    with using(COUNTY_TABLE):
        known = {hashlib.sha256(policy_bytes()).hexdigest(), *units()["compatible_policy_sha256"]}
    return recorded in known


def parse_county_bundle(archive_path, source, settings, output, stats, reference=None):
    """An election-night bundle, read under the county contract it was collected under (and the
    source's definition of that time: the era's parse is handed the current one)."""
    with using(COUNTY_TABLE):
        return parse(archive_path, county_source(source), settings, output, stats, reference)


# Older snapshots stay readable (docs/architecture/format-eras.md): a bundle of the authorities'
# own sites is read by the county contract and the readers it names, which stay in this module
# for the next cycle's election night.
ERAS = (eras.Era("county-bundle", is_county_bundle, county_source, parse_county_bundle),)
