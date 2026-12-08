"""Louisiana Secretary of State results (voterportal.sos.la.gov): totals by parish.

A bundle holds the documents the official "Live Election Results" page loads for the
November 3, 2026 election: ``dates.json`` (the election list, with each election's
``ResultsOfficial`` flag), ``races.json`` (contest and candidate names and IDs),
``votes.json`` (statewide candidate totals) and one ``parish-<race>.json`` per contest
(its parish breakdown). Parish counts must add up to the statewide totals exactly. The
documents carry no shared publication stamp, so a collection that straddles an update
fails that reconciliation and is retried, rather than paired.

The House races that no candidate won outright go to a runoff on December 12, which the
portal keeps as an election of its own with the same documents (``races-r.json``,
``votes-r.json``, ``parish-la-05-r.json``, ``parish-la-06-r.json``), read as the contests
``LA-US-HOU-05-R`` and ``LA-US-HOU-06-R`` beside the November ones. The November election's
flag decides
whether the publication is official; the runoff's decides whether its races are still
pending certification, which the report says (``pending_contests``) and the publication
records, so the state reads as official except them until the runoff is certified.

Parishes are given by Louisiana's own parish numbers. ``PARISHES`` is the table the
official results page uses to name them (its ``parishList``). Louisiana elects a
senator and six U.S. House members in 2026; no governor. Counts are totals only.
"""

import re
import zipfile

from election_pipeline import contests, parse_report
from election_pipeline.parsers.readers import count, row, text, unique_json
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.scope import verify_scope

# The portal's elections: its ID, its date as dates.json writes it, the suffix its contests take
# beside the November ones, and the documents that hold its races and statewide totals.
GENERAL = ("344", "11/03/2026", "", "races.json", "votes.json")
RUNOFF = ("345", "12/12/2026", "-R", "races-r.json", "votes-r.json")
PENDING_NOTE = "December 12 runoff"
ORDINALS = {"1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5, "6th": 6}
PARISHES = {
    "01": "Acadia",
    "02": "Allen",
    "03": "Ascension",
    "04": "Assumption",
    "05": "Avoyelles",
    "06": "Beauregard",
    "07": "Bienville",
    "08": "Bossier",
    "09": "Caddo",
    "10": "Calcasieu",
    "11": "Caldwell",
    "12": "Cameron",
    "13": "Catahoula",
    "14": "Claiborne",
    "15": "Concordia",
    "16": "De Soto",
    "17": "East Baton Rouge",
    "18": "East Carroll",
    "19": "East Feliciana",
    "20": "Evangeline",
    "21": "Franklin",
    "22": "Grant",
    "23": "Iberia",
    "24": "Iberville",
    "25": "Jackson",
    "26": "Jefferson",
    "27": "Jefferson Davis",
    "28": "Lafayette",
    "29": "Lafourche",
    "30": "Lasalle",
    "31": "Lincoln",
    "32": "Livingston",
    "33": "Madison",
    "34": "Morehouse",
    "35": "Natchitoches",
    "36": "Orleans",
    "37": "Ouachita",
    "38": "Plaquemines",
    "39": "Pointe Coupee",
    "40": "Rapides",
    "41": "Red River",
    "42": "Richland",
    "43": "Sabine",
    "44": "St. Bernard",
    "45": "St. Charles",
    "46": "St. Helena",
    "47": "St. James",
    "48": "St. John The Baptist",
    "49": "St. Landry",
    "50": "St. Martin",
    "51": "St. Mary",
    "52": "St. Tammany",
    "53": "Tangipahoa",
    "54": "Tensas",
    "55": "Terrebonne",
    "56": "Union",
    "57": "Vermilion",
    "58": "Vernon",
    "59": "Washington",
    "60": "Webster",
    "61": "West Baton Rouge",
    "62": "West Carroll",
    "63": "West Feliciana",
    "64": "Winn",
}


def member(race):
    return f"parish-{contests.legacy(race).lower()}.json"


def race(title, suffix=""):
    if title == "U. S. Senator":
        return "LA-US-SEN-2" if not suffix else None
    match = re.fullmatch(
        r"U\. S\. Representative -- ([1-6](?:st|nd|rd|th)) Congressional District", title
    )
    return f"LA-US-HOU-0{ORDINALS[match[1]]}{suffix}" if match and match[1] in ORDINALS else None


def listed(value, label):
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
        return value
    raise ValueError(f"Unexpected Louisiana {label}")


def document(archive, name, key):
    value = unique_json(archive.read(name).decode("utf-8-sig"))
    if not isinstance(value, dict) or set(value) != {key}:
        raise ValueError(f"Unexpected Louisiana {name}")
    return value[key]


def official(dates, election_id, day):
    found = [
        d for d in listed(dates["Date"], "election dates") if d.get("PKElectionID") == election_id
    ]
    if len(found) != 1 or found[0].get("ElectionDate") != day:
        raise ValueError(f"Louisiana election list lacks the election of {day}")
    flag = found[0].get("ResultsOfficial")
    if flag not in ("0", "1"):
        raise ValueError("Unexpected Louisiana official flag")
    return flag == "1"


def candidate(desc):
    match = re.fullmatch(r"(.+) \(([A-Z]+)\)", " ".join(text(desc, "candidate").split()))
    if not match:
        raise ValueError(f"Unexpected Louisiana candidate {desc!r}")
    return match[1], match[2]


def parse(archive_path, source, settings, output, stats, reference=None):
    from election_pipeline.states import state_adapter

    if source.format != "bundle" or source.election_date != "2026-11-03" or source.state != "LA":
        raise ValueError("Unsupported Louisiana source/election")
    wanted = state_adapter("LA").races
    rows, finals, update = [], {}, None
    with zipfile.ZipFile(archive_path) as archive:
        dates = document(archive, "dates.json", "Dates")
        for election_id, day, suffix, races_name, votes_name in (GENERAL, RUNOFF):
            selected = {c for c in wanted if c.endswith("-R") == bool(suffix)}
            if not selected:
                continue
            finals[suffix] = official(dates, election_id, day)
            races = document(archive, races_name, "Races")
            rows += election_rows(
                selected,
                suffix,
                races,
                document(archive, votes_name, "Races"),
                {r: document(archive, member(r), "Parishes") for r in selected},
            )
            if update is None:
                update = text(races.get("WriteTime"), "update time")
    finish(rows, source, settings, output, stats, reference=reference)
    # The November election's flag makes the publication official; the runoff's says whether its
    # races are certified yet, and until they are the publication records them as pending.
    stats.update(
        source_update_text=update,
        **parse_report.fields(finals[""]),
        contest_total_reconciliation="passed",
    )
    runoff = sorted(c for c in wanted if c.endswith("-R"))
    if runoff and not finals.get("-R", True):
        stats.update(pending_contests=runoff, pending_note=PENDING_NOTE)


def election_rows(wanted, suffix, races, votes, breakdowns):
    """The rows of one election's contests (``wanted``, each ending in ``suffix``)."""
    contests = {}
    for record in listed(races["Race"], "races"):
        contest = race(" ".join(text(record.get("SpecificTitle"), "contest").split()), suffix)
        if contest not in wanted:
            continue
        if contest in contests or record.get("NumberToBeElected") != "1":
            raise ValueError(f"{contest}: unexpected or duplicate Louisiana contest")
        names = {}
        for choice in listed(record["Choice"], "candidates"):
            identity = text(choice.get("ID"), "candidate ID")
            if identity in names:
                raise ValueError(f"{contest}: duplicate Louisiana candidate")
            names[identity] = candidate(choice.get("Desc"))
        contests[contest] = (text(record.get("ID"), "contest ID"), names)
    if set(contests) != set(wanted):
        raise ValueError("Louisiana results lack a selected contest")
    totals = {}
    for record in listed(votes["Race"], "vote totals"):
        totals.setdefault(record.get("ID"), []).append(record)
    rows = []
    for contest, (identity, names) in sorted(contests.items()):
        found = totals.get(identity, [])
        if len(found) != 1:
            raise ValueError(f"{contest}: missing or duplicate Louisiana totals")
        done, total = (
            count(int(found[0]["PrecinctsReporting"])),
            count(int(found[0]["PrecinctsExpected"])),
        )
        if done > total:
            raise ValueError(f"{contest}: more precincts reporting than exist")
        statewide = {}
        for choice in listed(found[0]["Choice"], "statewide candidates"):
            key = text(choice.get("ID"), "candidate ID")
            if key not in names or key in statewide:
                raise ValueError(f"{contest}: unexpected or duplicate candidate")
            statewide[key] = count(int(choice["VoteTotal"]))
        if set(statewide) != set(names):
            raise ValueError(f"{contest}: statewide totals lack a candidate")
        for key, votes_ in statewide.items():
            name, party = names[key]
            rows.append(
                row(contest, identity, key, name, party, votes_, reporting=done, total=total)
            )
        places = []
        for parish in listed(breakdowns[contest]["Parish"], "parishes"):
            place = PARISHES.get(parish.get("ParishValue"))
            if place is None or place in places:
                raise ValueError(f"{contest}: unknown or duplicate Louisiana parish")
            places.append(place)
            seen = {}
            for choice in listed(parish["Choice"], "parish candidates"):
                key = text(choice.get("ID"), "candidate ID")
                if key not in statewide or key in seen:
                    raise ValueError(f"{contest} {place}: unexpected or duplicate candidate")
                seen[key] = count(int(choice["VoteTotal"]))
            if set(seen) != set(statewide):
                raise ValueError(f"{contest} {place}: parish lacks a candidate")
            for key, votes_ in seen.items():
                name, party = names[key]
                rows.append(row(contest, identity, key, name, party, votes_, county=place))
        verify_scope("LA", contest, list(statewide), places)
    return rows
