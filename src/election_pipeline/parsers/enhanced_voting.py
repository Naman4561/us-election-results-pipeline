"""Shared reader for official Enhanced Voting results (Virginia, Idaho, Washington, Utah,
Rhode Island, Georgia).

A bundle holds the election's ``data`` document (statewide totals for every contest) and
one ``ballot-items/<id>`` document per selected contest (its county breakdown). For each
selected contest the parser checks:

- the election, jurisdiction and publication identifiers are the configured ones;
- candidate counts add up to the contest total;
- every county's candidate counts add up, per candidate, to the statewide count (unless
  its state keeps statewide results only: then only statewide rows are kept);
- where a state publishes vote methods, each candidate's methods add up to its count, in
  every county and statewide, and are stored; otherwise none may be present.

Each state module supplies a ``Site`` describing its race names, county names and method
groups. Nothing is estimated: a contest the site has not broken down by county fails the
parse and the previous publication stays live.
"""

import zipfile
from datetime import datetime

from election_pipeline import contests, parse_report
from election_pipeline.parsers.readers import count, party, row, text, unique_json
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.scope import verify_scope


def english(values, label="name"):
    if not isinstance(values, list):
        raise ValueError(f"Missing {label}")
    matches = [x.get("text") for x in values if isinstance(x, dict) and x.get("languageId") == "en"]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one English {label}")
    return text(matches[0], label)


def party_code(option, site, label):
    """The candidate's party code: the site's abbreviation, else its reviewed party name."""
    record = option.get("party") or {}
    abbreviation = record.get("abbreviation")
    if abbreviation or not site.parties or not record:
        return party(abbreviation or "")
    name = english(record.get("name"), "party name")
    if name not in site.parties:
        raise ValueError(f"{label}: party {name!r} is not in the reviewed list")
    return site.parties[name]


def member(race):
    return f"item-{contests.legacy(race).lower()}.json"


def election(data, site, source):
    record = data["election"]
    if (
        source.state != site.state
        or record["electionDate"] != source.election_date
        or record["isPrimary"] is not False
        or record["isProduction"] is not True
        or data["jurisdiction"]["shortName"] != site.jurisdiction
    ):
        raise ValueError(f"Wrong {site.name} election or jurisdiction")
    return record


def selected(data, site, wanted):
    """Selected top-level candidate contests, keyed by contest ID."""
    found = {}
    for ballot in data["ballotItems"]:
        if not isinstance(ballot, dict) or ballot.get("contestType") != "Candidate":
            continue
        race = site.race(english(ballot["name"]))
        if race not in wanted:
            continue
        if (
            race in found
            or ballot["parentId"] is not None
            or ballot["publishPublicElectionId"] != site.election_id
            or (site.vote_for and english(ballot["voteFor"], "vote-for text") not in site.vote_for)
        ):
            raise ValueError(f"{race}: unexpected or duplicate {site.name} contest")
        found[race] = ballot
    if set(found) != set(wanted):
        raise ValueError(f"{site.name} results lack a selected contest")
    return found


def ballot_items(raw, source):
    from election_pipeline.platforms import enhanced_voting
    from election_pipeline.states import state_adapter

    site = enhanced_voting(source)
    data = unique_json(raw)
    election(data, site, source)
    wanted = state_adapter(site.state).races
    return [(member(race), text(b["id"])) for race, b in selected(data, site, wanted).items()]


def site_summary(raw, titles, *, date, canvassed, label):
    """{race: (lines, precincts)} from a county's own Enhanced Voting ``data`` document for
    the general election held on ``date``, and its update time. Each race's candidates must
    add up to its vote total; results the site does not mark official cannot be the county's
    canvass (``canvassed``)."""
    data = unique_json(raw)
    election = data["election"]
    if (
        election["electionDate"] != date
        or election["isPrimary"] is not False
        or election["isProduction"] is not True
    ):
        raise ValueError(f"{label}: results belong to another election")
    if canvassed and election.get("isOfficialResults") is not True:
        raise ValueError(f"{label}: results not marked official are not the county's canvass")
    found = {}
    for item in data["ballotItems"]:
        names = [x["text"] for x in item["name"] if x.get("languageId") == "en"]
        race = titles.get(" ".join(names[0].split())) if len(names) == 1 else None
        if race is None:
            continue
        if race in found or item["parentId"] is not None:
            raise ValueError(f"{label} {race}: repeated or nested contest")
        lines = []
        for option in item["summaryResults"]["ballotOptions"]:
            name = [x["text"] for x in option["name"] if x.get("languageId") == "en"]
            if len(name) != 1:
                raise ValueError(f"{label} {race}: candidate without one English name")
            lines.append((text(name[0], "candidate"), count(option["voteCount"])))
        if sum(v for _, v in lines) != count(item["voteTotal"]):
            raise ValueError(f"{label} {race}: candidates do not add up to the vote total")
        status = item["reportingStatus"]
        reporting, total = count(status["reportingUnits"]), count(status["totalUnits"])
        if reporting > total or total == 0:
            raise ValueError(f"{label} {race}: unexpected units reporting")
        found[race] = (lines, (reporting, total))
    return found, datetime.fromisoformat(election["asOf"][:26].rstrip("Z") + "+00:00")


def methods(option, site, label):
    """Method counts for one candidate, or {} where the state publishes none."""
    groups = option.get("groupResults") or []
    if site.skip_methods:
        return {}
    if not site.methods:
        if groups:
            raise ValueError(f"{label}: unexpected vote-method detail")
        return {}
    names = [english(g["groupName"], "vote method") for g in groups]
    if sorted(names) != sorted(site.methods):
        raise ValueError(f"{label}: vote methods differ from the reviewed set")
    values = {site.methods[n]: count(g["voteCount"]) for n, g in zip(names, groups, strict=True)}
    if sum(values.values()) != count(option["voteCount"]):
        raise ValueError(f"{label}: vote methods do not add up to the candidate count")
    return values


def options(results, site, label):
    found = {}
    for option in results["ballotOptions"]:
        identity = text(option["id"], "candidate ID")
        if identity in found:
            raise ValueError(f"{label}: duplicate candidate")
        found[identity] = option
    return found


def reporting(status, label):
    if not isinstance(status, dict):
        raise ValueError(f"{label}: missing reporting status")
    done, total = count(status["reportingUnits"]), count(status["totalUnits"])
    if done > total:
        raise ValueError(f"{label}: more units reporting than exist")
    return done, total


def parse_site(archive_path, source, settings, output, stats, reference=None):
    from election_pipeline.platforms import enhanced_voting
    from election_pipeline.states import state_adapter

    site = enhanced_voting(source)
    if source.format != "bundle":
        raise ValueError(f"Unsupported {site.name} source/election")
    wanted = state_adapter(site.state).races
    # A state that keeps no county results publishes statewide rows only; its localities
    # are still read and checked one by one, but not summed against the statewide counts.
    counties_kept = site.county is not None and state_adapter(site.state).county_results
    with zipfile.ZipFile(archive_path) as archive:
        data = unique_json(archive.read(source.primary_filename))
        record = election(data, site, source)
        found = selected(data, site, wanted)
        items = {race: unique_json(archive.read(member(race))) for race in found}
    rows = []
    for race, ballot in found.items():
        statewide = options(ballot["summaryResults"], site, race)
        if sum(count(o["voteCount"]) for o in statewide.values()) != count(ballot["voteTotal"]):
            raise ValueError(f"{race}: candidate counts disagree with the contest total")
        candidates = {}
        for identity, option in statewide.items():
            name = english(option["name"])
            candidates[identity] = (name, party_code(option, site, race))
            rows.append(
                {
                    **row(
                        race,
                        ballot["id"],
                        identity,
                        name,
                        candidates[identity][1],
                        option["voteCount"],
                    ),
                    **methods(option, site, race),
                }
            )
        item = items[race]
        breakdown = item["breakdownResults"]
        if item["id"] != ballot["id"] or not isinstance(breakdown, list):
            raise ValueError(f"{race}: county detail belongs to another contest")
        if item["breakdownResultCount"] != len(breakdown) or not breakdown:
            raise ValueError(f"{race}: county detail is incomplete")
        counties, sums = set(), dict.fromkeys(statewide, 0)
        for locality in breakdown:
            place = english(locality["locality"]["name"], "county name")
            county = site.county(place) if site.county else place
            if county in counties:
                raise ValueError(f"{race}: duplicate county {county}")
            counties.add(county)
            done, total = reporting(locality["precinctReportingStatus"], f"{race} {county}")
            local = options(locality, site, f"{race} {county}")
            if not local.keys() <= statewide.keys():
                raise ValueError(f"{race} {county}: candidate missing from statewide results")
            if sum(count(o["voteCount"]) for o in local.values()) != count(locality["voteTotal"]):
                raise ValueError(f"{race} {county}: candidate counts disagree with county total")
            for identity, option in local.items():
                name, label = candidates[identity]
                if english(option["name"]) != name:
                    raise ValueError(f"{race} {county}: candidate name differs from statewide")
                sums[identity] += count(option["voteCount"])
                if not counties_kept:
                    methods(option, site, f"{race} {county}")
                    continue
                rows.append(
                    {
                        **row(
                            race,
                            ballot["id"],
                            identity,
                            name,
                            label,
                            option["voteCount"],
                            county=county,
                            reporting=done,
                            total=total,
                        ),
                        **methods(option, site, f"{race} {county}"),
                    }
                )
        if not counties_kept:
            if site.county is None and any(
                sums[i] != count(o["voteCount"]) for i, o in statewide.items()
            ):
                raise ValueError(f"{race}: localities do not add up to the statewide counts")
        # Counties not kept are still checked against the state's roster.
        verify_scope(site.state, race, list(statewide), sorted(counties) if site.county else None)
    finish(
        rows,
        source,
        settings,
        output,
        stats,
        reference=reference,
        reconcile=counties_kept,
    )
    if not counties_kept:
        stats.update(locality_reconciliation="passed" if site.county is None else "not_checked")
    stats.update(
        source_version=text(record["publishVersionId"]),
        source_update_text=text(record["asOf"]),
        **parse_report.fields(record.get("isOfficialResults") is True),
        contest_total_reconciliation="passed",
    )
