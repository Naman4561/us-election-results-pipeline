"""Illinois: each election authority's own results, assembled into one zip as they come in.

The State Board of Elections posts results only after its canvass, in December; each of
Illinois's 108 election authorities posts its own before then: the county clerks or
election commission of the 102 counties, and six city election commissions (Bloomington,
Chicago, Danville, East St. Louis, Galesburg, Rockford), each inside one county. The
import, ``results.zip``, holds ``manifest.json`` and each collected authority's files
unchanged. The manifest names, for each authority, its files and their SHA-256s, where
they were posted, when they were saved and the results' own time, whether they are the
authority's canvass (``canvassed``) or election-night count (``unofficial``), and how
they are read:

- ``clarity``: the authority's Clarity results site (``summary.json`` and
  ``electionsettings.json`` of one published version). Each contest's candidates must
  add up to its total; its precincts reporting are kept, so a count still under way
  (McLean's, in November 2026) is shown as partial.
- ``chicago``: the Chicago Board of Elections' results, one file per race: what its
  results page's form returns for the race citywide (each file's ``role`` is the race it
  was requested for). The candidates must add up to the citywide total, and the 50
  wards' totals to each candidate's citywide count. The responses do not name their
  contest, so each race's candidates must be its reviewed ballot.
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
- ``review``: results no reader takes. Their counts are transcribed into
  ``<Authority>.review.json`` for the files' SHA-256s and signed by the operator who
  checked them; where the results print a contest total, the counts must add up to it.

The reviewed table ``resources/il_2026_contests.json`` names every race's ballot
candidates, their parties and the spellings authorities print, and each authority's own
title for each selected contest. Each authority must report only the races of its
county, and a county is published once every authority in it is collected: its counts
are its authorities' sums, and between them they must report every race the roster
places the county in. In each race every ballot candidate is found once, and every other
line must be a write-in line; write-ins are kept as one "Write-in" line (a name not in
the table is refused, so a new spelling is reviewed, not counted as a write-in).
Statewide votes are the published
counties' sums (``State.collected_counties``); the newest results time is the import's.
"""

import hashlib
import io
import json
import zipfile
from datetime import datetime

from election_pipeline import parse_report, reviews
from election_pipeline.parsers import clarity, enhanced_voting
from election_pipeline.parsers.local import ballot, sites
from election_pipeline.parsers.readers import (
    row,
)
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.rosters import ROSTERS
from election_pipeline.parsers.scope import verify_scope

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


def review(document, sha256s, label):
    """{race: (lines, precincts or None)} from a signed review of an authority's counts."""
    return reviews.read(document, sha256s, label)


def parse(archive_path, source, settings, output, stats, reference=None):
    from election_pipeline.states import state_adapter

    if source.election_date != "2026-11-03" or source.state != "IL":
        raise ValueError("Unsupported Illinois source/election")
    with zipfile.ZipFile(archive_path) as archive:
        raw = archive.read(source.primary_filename)
    reviewed = ballot.table("il-contests.json")
    rules = ballot.Rules(reviewed["names"])
    adapter = state_adapter("IL")
    if set(reviewed["races"]) != set(adapter.races):
        raise ValueError("Illinois's reviewed table does not cover its races")
    # A race whose ballot is not reviewed yet takes no authority.
    races = {
        race: ballot.Race(race, e, rules)
        for race, e in reviewed["races"].items()
        if e["candidates"]
    }
    roster = ROSTERS["IL"]
    counties = set(roster["IL-SEN"]["counties"])
    if not set(CITIES.values()) <= counties:
        raise ValueError("Illinois city commissions lie outside the roster's counties")
    county_of = {**{c: c for c in counties}, **CITIES}
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        entries = bundle.infolist()
        if len(entries) > 400 or any(e.file_size > MAX_BYTES or e.flag_bits & 1 for e in entries):
            raise ValueError("Illinois import has too many, too large or encrypted files")
        manifest = json.loads(bundle.read("manifest.json"))["authorities"]
        expected = {"manifest.json"}
        results, times, kinds = {}, [], {}
        for authority, entry in sorted(manifest.items()):
            label = authority
            if authority not in county_of:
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
            if entry["format"] == "clarity":
                if set(data) != {"settings", "summary"}:
                    raise ValueError(f"{label}: a Clarity site is its settings and summary")
                titles = reviewed["titles"].get(authority) or {}
                found, reported = clarity.site_summary(
                    data["settings"],
                    data["summary"],
                    label=entry["site"],
                    entity=entry["site"],
                    parents=CLARITY_PARENTS,
                    zones=("CST", "CDT"),
                    titles=titles,
                    settings=settings,
                )
            elif entry["format"] == "platinum":
                titles = reviewed["titles"].get(authority) or {}
                found = sites.platinum_results(
                    list(data.values()),
                    titles,
                    entry["report"],
                    label,
                    date=source.election_date,
                )
                reported = entry["report_time"] and datetime.fromisoformat(entry["report_time"])
            elif entry["format"] in ("livevoterturnout", "pollresults"):
                if len(data) != 1:
                    raise ValueError(f"{label}: a {entry['format']} county is one results page")
                titles = reviewed["titles"].get(authority) or {}
                reader = (
                    sites.livevoterturnout_results
                    if entry["format"] == "livevoterturnout"
                    else sites.pollresults_results
                )
                found, reported = reader(
                    next(iter(data.values())), titles, label, date=source.election_date
                )
            elif entry["format"] == "enhanced_voting":
                if len(data) != 1:
                    raise ValueError(f"{label}: an Enhanced Voting county is one data document")
                titles = reviewed["titles"].get(authority) or {}
                found, reported = enhanced_voting.site_summary(
                    next(iter(data.values())),
                    titles,
                    date=source.election_date,
                    canvassed=entry["report"] == "canvassed",
                    label=label,
                )
            elif entry["format"] == "gbs":
                if len(data) != 1:
                    raise ValueError(f"{label}: a GBS county is one results file")
                titles = reviewed["titles"].get(authority) or {}
                found, reported = sites.gbs_results(
                    next(iter(data.values())),
                    titles,
                    entry["report"],
                    label,
                    date=source.election_date,
                )
            elif entry["format"] == "chicago":
                if authority != "Chicago" or not set(data) <= set(adapter.races):
                    raise ValueError(f"{label}: Chicago's results are one file per race")
                found = {
                    race: (sites.chicago_results(body, race), None) for race, body in data.items()
                }
                reported = entry["report_time"] and datetime.fromisoformat(entry["report_time"])
            else:
                name = f"{authority}.review.json"
                expected.add(name)
                document = json.loads(bundle.read(name))
                if reviews.place(document) != authority:
                    raise ValueError(f"{label}: review names another authority")
                found = review(document, [part["sha256"] for part in parts], label)
                reported = entry["report_time"] and datetime.fromisoformat(entry["report_time"])
            if reported and (reported.tzinfo is None or reported > saved):
                raise ValueError(f"{label}: results time is missing a timezone or follows saving")
            county = county_of[authority]
            wanted = {race for race in adapter.races if county in roster[race]["counties"]}
            if not set(found) <= wanted or not found:
                raise ValueError(f"{label}: reports {sorted(found)}, outside {county}'s races")
            if set(found) - set(races):
                raise ValueError(f"{label}: {sorted(set(found) - set(races))} not yet reviewed")
            results[authority], kinds[authority] = found, entry["report"]
            times += [reported] if reported else []
        if {e.filename for e in entries} != expected:
            raise ValueError("Illinois import's files do not match its manifest")
    if not results or not times:
        raise ValueError("Illinois import has no authority, or no results time")
    # A county is published once every authority in it is collected.
    members = {}
    for authority, county in county_of.items():
        members.setdefault(county, []).append(authority)
    complete = sorted(c for c in counties if all(a in results for a in members[c]))
    waiting = sorted(
        c for c in counties if c not in complete and any(a in results for a in members[c])
    )
    rows, statewide, places, partial = [], {}, {}, set()
    for county in complete:
        wanted = {race for race in adapter.races if county in roster[race]["counties"]}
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
        rows, source, settings, output, stats, reference=reference, reconcile=True,
        races=sorted(statewide),
    )  # fmt: skip
    canvassed = sum(kinds[a] == "canvassed" for a in results)
    newest = max(times)
    stats.update(
        source_generated_at=newest.isoformat(),
        source_update_text=(
            f"{len(complete)} of 102 counties ({len(results)} of 108 election authorities, "
            f"{canvassed} canvassed); partial counts: {', '.join(sorted(partial)) or 'none'}; "
            f"newest results {newest.isoformat()}"
        ),
        # County reports, some canvassed: no statewide marker; certification is attested.
        **parse_report.fields(parse_report.NOT_STATED),
        contest_total_reconciliation="passed",
        counties_waiting=waiting,
        authority_reports={
            a: {k: manifest[a].get(k) for k in ("report", "format", "url", "report_time")}
            for a in sorted(results)
        },
    )
