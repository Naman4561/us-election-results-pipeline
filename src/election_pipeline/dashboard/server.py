"""Serve a local map dashboard and one consistently pinned results snapshot."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock, Thread

import psycopg
import uvicorn
from dotenv import dotenv_values
from fastapi import FastAPI, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from psycopg import sql
from psycopg.rows import dict_row

from election_pipeline import contests, elections
from election_pipeline.parsers.rosters import ROSTERS
from election_pipeline.states import STATES, state_adapter

STATIC = Path(__file__).with_name("static")
# A county feed not checked successfully within this long is shown as overdue.
COUNTY_STALE_SECONDS = 3600


def county_key(name):
    return re.sub(r"[^A-Z0-9]", "", name.upper())


def place_key(row, ids):
    """The map key of the place a published row names. A row with a FIPS is joined through it;
    one from a publication made before FIPS was stored is joined by its name, as before."""
    fips = row.get("county_fips") or ""
    return ids.get(fips) if fips else county_key(row["county"])


def party_group(party, choice):
    value = (party or "").strip().upper()
    for group, spellings in elections.parties()["groups"].items():
        if value in spellings:
            return group
    if value or "WRITE" in choice.upper():
        return "OTHER"
    return "UNKNOWN"


def summarize(rows, method):
    grouped = defaultdict(int)
    for row in rows:
        key = (row["choice"], row.get("choice_party"))
        value = row[method]
        grouped[key] = None if value is None or grouped[key] is None else grouped[key] + int(value)
    known = all(value is not None for value in grouped.values())
    total = sum(grouped.values()) if known else None
    candidates = sorted(
        (
            {
                "name": name,
                "party": party,
                "votes": votes,
                "group": party_group(party, name),
                "share": votes / total if total else None,
            }
            for (name, party), votes in grouped.items()
        ),
        key=lambda c: (-(c["votes"] or 0), c["name"]),
    )
    tie = bool(total) and len(candidates) > 1 and candidates[0]["votes"] == candidates[1]["votes"]
    status = "unreported" if not total else "tie" if tie else "leading"
    margin = (
        None
        if not total or len(candidates) < 2
        else candidates[0]["votes"] - candidates[1]["votes"]
    )
    return {
        "total": total,
        "status": status,
        "candidates": candidates,
        "leader": candidates[0]["group"] if total and not tie else None,
        "margin": margin,
        "margin_share": margin / total if margin is not None else None,
    }


def within_official(county_rows, contest_rows, method):
    """True when no candidate's county sum exceeds its official total (privacy masking)."""
    official = {(r["choice"], r.get("choice_party")): r[method] for r in contest_rows}
    counted = defaultdict(int)
    for row in county_rows:
        key = (row["choice"], row.get("choice_party"))
        if official.get(key) is None:
            return False
        counted[key] += row[method]
    return all(votes <= official[key] for key, votes in counted.items())


def round_list(rows, parties):
    """Each round of one place's tabulation: its candidates (votes, share of the
    continuing ballots, outcome) and its non-transferable ballots."""
    numbers = sorted({r["round"] for r in rows})
    if numbers != list(range(1, len(numbers) + 1)):
        raise ValueError("Published ranked-choice rounds are not numbered 1 to n")
    rounds = []
    for number in numbers:
        found = [r for r in rows if r["round"] == number]
        for r in found:
            if type(r["votes"]) is not int or r["votes"] < 0:
                raise ValueError("Invalid published ranked-choice count")
        candidates = [r for r in found if r["kind"] == "candidate"]
        continuing = sum(r["votes"] for r in candidates)
        other = {r["kind"]: r["votes"] for r in found if r["kind"] != "candidate"}
        ranked = sorted(
            (
                {
                    "name": r["choice"],
                    "party": parties.get(r["choice"]),
                    "group": party_group(parties.get(r["choice"]), r["choice"]),
                    "votes": r["votes"],
                    "share": r["votes"] / continuing if continuing else None,
                    "outcome": r["outcome"],
                }
                for r in candidates
            ),
            key=lambda c: (-c["votes"], c["name"]),
        )
        tie = len(ranked) > 1 and ranked[0]["votes"] == ranked[1]["votes"]
        rounds.append(
            {
                "round": number,
                "continuing": continuing,
                "exhausted": other.get("exhausted", 0),
                "blanks": other.get("blanks", 0),
                "overvotes": other.get("overvotes", 0),
                "candidates": ranked,
                # As summarize() reports first choices, so the map can color by round.
                "status": "unreported" if not continuing else "tie" if tie else "leading",
                "leader": ranked[0]["group"] if continuing and not tie else None,
            }
        )
    return rounds


def ranked_rounds(rows, contest_rows, geography):
    """A race's ranked-choice tabulation for the dashboard: its statewide rounds (the
    race's result), the candidate elected in the last one, and, where the state's report
    breaks the rounds out by place, each county's (or local unit's) rounds by map key."""
    parties = {r["choice"]: r.get("choice_party") for r in contest_rows}
    names = {f["id"] for f in geography["counties"]}
    statewide = [r for r in rows if not r.get("county")]
    if not statewide:
        raise ValueError("Published ranked-choice rounds lack their statewide rounds")
    rounds = round_list(statewide, parties)
    elected = [c for c in rounds[-1]["candidates"] if c["outcome"] == "elected"]
    if len(elected) != 1 or {c["name"] for c in rounds[0]["candidates"]} != set(parties):
        raise ValueError("Published ranked-choice rounds do not elect one of the race's candidates")
    places = defaultdict(list)
    for row in rows:
        if row.get("county"):
            key = county_key(row["county"])
            if key not in names:
                raise ValueError("Published ranked-choice rounds do not match the geography")
            places[key].append(row)
    counties = {key: round_list(found, parties) for key, found in places.items()}
    if any(len(found) != len(rounds) for found in counties.values()):
        raise ValueError("A place's ranked-choice rounds differ from the statewide rounds")
    result = {"rounds": rounds, "elected": elected[0]["name"], "final_round": len(rounds)}
    if counties:
        result["counties"] = counties
    return result


def certified_file(metadata):
    """Whether a publication is a state's certified file: complete, never a county feed."""
    attestation = (metadata or {}).get("attestation") or {}
    return attestation.get("mode") == "certified_file"


def make_payload(
    geography,
    metadata,
    county_rows,
    contest_rows,
    demo=False,
    state="NC",
    races=None,
    county_feeds=None,
    rcv_rows=(),
):
    adapter = state_adapter(state)
    races_config, methods = races if races is not None else adapter.races, adapter.methods
    if not races_config or not races_config.keys() <= adapter.races.keys():
        raise ValueError("Dashboard coverage is outside the supported state contests")
    names = {f["id"]: f["name"] for f in geography["counties"]}
    ids = {f["fips"]: f["id"] for f in geography["counties"]}
    by_race, by_county, totals = (
        defaultdict(list),
        defaultdict(lambda: defaultdict(list)),
        defaultdict(list),
    )
    for row in county_rows:
        key = place_key(row, ids)
        if key not in names or row["contest_id"] not in races_config:
            raise ValueError("Published results do not match the supported geography")
        for field in methods:
            if type(row[field]) is not int or row[field] < 0:
                raise ValueError("Invalid published vote count")
        if len(methods) > 1 and sum(row[field] for field in methods[1:]) != row["total_votes"]:
            raise ValueError("Published vote methods do not reconcile")
        by_race[row["contest_id"]].append(row)
        by_county[row["contest_id"]][key].append(row)
    for row in contest_rows:
        if row["contest_id"] not in races_config:
            raise ValueError("Published contest is outside coverage")
        for method in methods:
            if row[method] is not None and (type(row[method]) is not int or row[method] < 0):
                raise ValueError("Invalid published contest vote count")
        totals[row["contest_id"]].append(row)
    if adapter.optional_house and not set(totals) - adapter.base_races.keys():
        # The House is not turned on for this publication: serve the other races alone.
        races_config = {k: v for k, v in races_config.items() if k in adapter.base_races}
    collected = adapter.collected_counties and metadata is not None
    if collected:
        # A House district none of whose counties is in yet is served empty.
        if not (adapter.accepts(totals) and set(by_race) == set(totals)):
            raise ValueError("A published snapshot must contain its state's collected races")
    elif metadata is not None and (
        set(totals) != set(races_config)
        or (adapter.county_results and set(by_race) != set(races_config))
    ):
        raise ValueError("A published snapshot must contain every race of its state")
    races = {}
    for identity, name in races_config.items():
        stats = {m: summarize(totals[identity], m) for m in methods}
        masked = False
        for method in methods:
            if not adapter.county_results or summarize(by_race[identity], method) == stats[method]:
                continue
            if not (
                (adapter.county_privacy_masking or adapter.statewide_only_votes)
                and within_official(by_race[identity], totals[identity], method)
            ):
                raise ValueError("Published county and contest results disagree")
            # Statewide-only votes are a known remainder, not a hidden county count.
            masked = adapter.county_privacy_masking
        races[identity] = {
            "name": name,
            "stats": stats,
            "counties": {
                key: {"name": names[key], "stats": {m: summarize(rows, m) for m in methods}}
                for key, rows in by_county[identity].items()
            },
        }
        if masked:
            races[identity]["county_privacy_masked"] = True
        # A race whose count goes to a runoff not yet held, its date from the definition.
        if identity in adapter.runoff_dates:
            races[identity]["runoff"] = adapter.runoff_dates[identity]
        if identity in adapter.variants:
            # A seat held more than once is shown as tabs: this race's seat and its tab.
            seat, tab = adapter.variants[identity]
            races[identity]["variant"] = {"seat": seat, "tab": tab}
            # A runoff says the day it is held (its seat's, from the definition), which is when
            # the page starts to show it first.
            if tab == "Runoff" and seat in adapter.runoff_dates:
                races[identity]["variant"]["date"] = adapter.runoff_dates[seat]
        if identity in adapter.special_seats:
            # A special election with no regular race beside it: its ID stays ordinary, so the
            # payload says what it is, and the national panel shows it on that tab.
            races[identity]["kind"] = "special"
            races[identity]["variant"] = {
                "seat": identity,
                "tab": adapter.special_seats[identity],
                "only": True,
            }
        # A publication made before its state's tabulation was imported has no rounds.
        tabulated = [r for r in rcv_rows if r["contest_id"] == identity]
        if tabulated:
            if identity not in adapter.ranked_choice:
                raise ValueError("Published ranked-choice rounds for an untabulated race")
            races[identity]["ranked_choice"] = ranked_rounds(tabulated, totals[identity], geography)
    payload = {
        "state": state,
        "methods": methods,
        "method_note": adapter.method_note,
        "local_unit": adapter.local_unit,
        "statewide_only_votes": adapter.statewide_only_votes,
        "county_detail": adapter.county_results,
        "vote_basis": "reported_votes" if certified_file(metadata) else adapter.vote_basis,
        "source_page": adapter.source_page,
        "mode": "demo" if demo else "published",
        "publication": metadata,
        "map_version": geography["version"],
        "races": races,
        # House seats nobody opposed: no votes were cast, so no race above, but listed.
        **({"uncontested": adapter.uncontested_races} if adapter.uncontested else {}),
    }
    # A collected-counties state with a status of its own for each county (Wisconsin's bundle)
    # takes its coverage from that status below, not from its publication alone.
    # A parser may say its unit status is optional: a publication made before the state was
    # collected by county (its stored import zip) has none, and is shown from its results alone.
    optional = getattr(adapter.parser, "STATUS_OPTIONAL", False)
    if (
        collected
        and not certified_file(metadata)
        and (not adapter.county_feed_status or (county_feeds is None and optional))
    ):
        return with_collected_counties(payload, geography)
    if adapter.county_feed_status and metadata is not None and not certified_file(metadata):
        if county_feeds is None and not demo and not optional:
            raise ValueError("County collection provenance is required for this state")
        if county_feeds is not None:
            return with_county_feeds(payload, geography, county_feeds)
    return payload


def with_collected_counties(payload, geography):
    """A collected-counties state's coverage, from its publication alone: the counties
    with the Governor's votes are in, every other county is not collected, and a House
    district lists the reviewed roster's counties it still lacks."""
    names = {f["id"]: f["name"] for f in geography["counties"]}
    base = next(iter(state_adapter(payload["state"]).base_races))
    accepted = set(payload["races"][base]["counties"])
    roster = ROSTERS[payload["state"]]
    for identity, contest in payload["races"].items():
        if not set(contest["counties"]) <= accepted:
            raise ValueError("A county reports a House district but not the Governor")
        if identity != base:
            contest["missing_counties"] = sorted(
                names[key]
                for key in map(county_key, roster[identity]["counties"])
                if key not in contest["counties"]
            )
    return {
        **payload,
        "county_feeds": {
            key: {
                "name": name,
                "collection_status": "current" if key in accepted else "not_collected",
                "acquisition": "manual",
            }
            for key, name in names.items()
        },
        "county_collection": {
            "expected": len(names),
            "configured": len(accepted),
            "with_results": len(accepted),
            "manual": len(accepted),
            "certified": 0,
            "current": len(accepted),
            "stale": 0,
            "unavailable": 0,
            "not_collected": len(names) - len(accepted),
            "complete": accepted == set(names),
            "basis": "collected_county_reports",
        },
    }


def with_county_feeds(payload, geography, rows, now=None):
    """Attach frozen provenance, deriving operational age without changing vote counts."""
    now = now or datetime.now(timezone.utc)
    names = {f["id"]: f for f in geography["counties"]}
    parser = state_adapter(payload["state"]).parser
    notes = (
        parser.source_notes()
        if hasattr(parser, "source_notes")
        else {c["key"]: c.get("source_note") for c in parser.policy()["counties"]}
    )
    records = {}
    accepted = set()
    for original in rows:
        row = dict(original)
        key = county_key(row["county"])
        if key not in names or key in records or row["county_fips"] != names[key]["fips"]:
            raise ValueError("County feed provenance does not match the map")
        status = row["collection_status"]
        if status not in {"current", "stale", "unavailable", "not_collected"}:
            raise ValueError("Invalid published county collection status")
        row["name"] = names[key]["name"]
        row["source_note"] = notes.get(key)
        row["acquisition"] = (
            "certified"
            if row.get("issue") == "certified"
            else "final"
            if row.get("issue") == "polled_once"
            else "manual"
            if row.get("issue") == "manual_snapshot"
            else "automatic"
            if status != "not_collected"
            else "not_configured"
        )
        if status in {"current", "stale"}:
            accepted.add(key)
            succeeded = row["last_success_at"]
            if isinstance(succeeded, str):
                succeeded = datetime.fromisoformat(succeeded.replace("Z", "+00:00"))
            if succeeded is None or succeeded.utcoffset() is None:
                raise ValueError("Accepted county lacks its source check timestamp")
            if payload.get("mode") != "demo" and now - succeeded > timedelta(
                seconds=COUNTY_STALE_SECONDS
            ):
                row["collection_status"] = "stale"
                row["issue"] = row.get("issue") or "source_check_overdue"
        records[key] = row
    if set(records) != set(names):
        raise ValueError("Published county collection register is incomplete")
    adapter = state_adapter(payload["state"])
    for identity, contest in payload["races"].items():
        counties = set(contest["counties"])
        # The race every collected county reports: the state's base races, or for a state whose
        # districts come from the same county reports, its first (the Senate race).
        if identity in (
            adapter.base_races
            if hasattr(adapter.parser, "house_policy")
            else list(adapter.base_races)[:1]
        ):
            if counties != accepted:
                raise ValueError("County result/provenance coverage disagrees")
            continue
        if not hasattr(adapter.parser, "house_policy"):
            # A state whose districts come from the same county reports as its Senate race: a
            # district's counties are a subset of the accepted ones, and it is partial while a
            # county of its reviewed roster has no count.
            if not counties <= accepted:
                raise ValueError("A county reports a district but not the state's base race")
            contest["missing_counties"] = sorted(
                names[key]["name"]
                for key in map(county_key, ROSTERS[payload["state"]][identity]["counties"])
                if key not in counties
            )
            continue
        # A House district comes from certified county recaps only: a subset of the
        # accepted counties. It is partial while a county mapped to it has no count.
        certified = {k for k, r in records.items() if r.get("issue") == "certified"}
        if not counties <= certified:
            raise ValueError("House district counts must come from certified county recaps")
        primary = adapter.parser.house_policy()["primary_district"]
        contest["missing_counties"] = sorted(
            names[key]["name"]
            for key, district in primary.items()
            if district == identity and key not in counties
        )
    counts = {
        s: sum(r["collection_status"] == s for r in records.values())
        for s in ("current", "stale", "unavailable", "not_collected")
    }
    certified = sum(r["acquisition"] == "certified" for r in records.values())
    # A report read once (a county's canvass) is final too: nothing refreshes it.
    final = sum(r["acquisition"] == "final" for r in records.values())
    # A county whose original the operator saved by hand is stale by design (nothing polls it);
    # a parser may say that is complete coverage (New Jersey), as a certified recap is.
    manual = sum(
        r["acquisition"] == "manual" and r["collection_status"] == "stale" for r in records.values()
    )
    return {
        **payload,
        "county_feeds": records,
        "county_collection": {
            "expected": len(names),
            "configured": len(names) - counts["not_collected"],
            "with_results": len(accepted),
            "manual": sum(r["acquisition"] == "manual" for r in records.values()),
            "certified": certified,
            **counts,
            # A certified recap is final, so it counts as complete coverage, not stale.
            "complete": len(accepted) == len(names)
            and counts["stale"]
            == certified + final + (manual if getattr(parser, "MANUAL_COMPLETE", False) else 0),
            "basis": getattr(parser, "COUNTY_BASIS", "named_candidates_from_collected_counties"),
        },
    }


def demo_methods(total, methods):
    """Split a synthetic total across a state's vote methods; the last takes the rest."""
    split = {m: total // d for m, d in zip(methods[:-1], (3, 2, 7, 50))}
    split.update({m: 0 for m in methods[:-1] if m not in split})
    if methods:
        split[methods[-1]] = total - sum(split.values())
    return split


def demo_payload(geography, state="NC"):
    """Synthetic fixtures, explicitly labelled; never a database fallback."""
    races_config, methods = state_adapter(state).base_races, state_adapter(state).methods
    rows = []
    for feature in geography["counties"] or (
        [geography["outline"]] if not state_adapter(state).county_results else []
    ):
        seed = int(hashlib.sha256(feature["id"].encode()).hexdigest()[:8], 16)
        for race in races_config:
            house = [r for r in races_config if not contests.parse(r).statewide]
            if race in house and seed % len(house) != house.index(race):
                continue
            base = 0 if seed % 9 == 0 else 1200 + seed % 28000
            shares = (0.34, 0.62, 0.04) if seed % 3 else (0.61, 0.35, 0.04)
            if feature["id"] == "HYDE":
                shares = (0.25, 0.26, 0.49)
            if feature["id"] == "DARE":
                shares = (0.48, 0.48, 0.04)
            for (choice, party), share in zip(
                (
                    ("Example Democrat", "DEM"),
                    ("Example Republican", "REP"),
                    ("Example Independent", "UNA"),
                ),
                shares,
            ):
                total = int(base * share)
                rows.append(
                    {
                        "county": feature["name"],
                        "contest_id": race,
                        "choice": choice,
                        "choice_party": party,
                        **demo_methods(total, methods[1:]),
                        "total_votes": total,
                    }
                )
    feeds = None
    if state_adapter(state).county_feed_status:
        parser = state_adapter(state).parser
        configured = (
            {c["key"] for c in parser.policy()["counties"] if c.get("url")}
            if hasattr(parser, "policy")
            else {county_key(c["name"]) for c in parser.units()["counties"]}
        )
        rows = [r for r in rows if county_key(r["county"]) in configured]
        now = "2026-11-03T18:00:00+00:00"  # Fixed synthetic checks keep demo ETags stable.
        feeds = [
            {
                "county": f["id"],
                "county_fips": f["fips"],
                "collection_status": "current" if f["id"] in configured else "not_collected",
                "last_success_at": now if f["id"] in configured else None,
                "last_attempt_at": now if f["id"] in configured else None,
                "report_generated_at": None,
                "report_date": None,
                "source_url": state_adapter(state).source_page,
                "raw_sha256": "0" * 64 if f["id"] in configured else None,
                "absentee_scope": "unspecified",
                "affidavit_scope": "unspecified",
                "write_in_votes": None,
                "write_in_label": None,
                "issue": None,
            }
            for f in geography["counties"]
        ]
    grouped = {}
    for row in rows:
        key = (row["contest_id"], row["choice"], row["choice_party"])
        target = grouped.setdefault(
            key,
            {
                "contest_id": key[0],
                "choice": key[1],
                "choice_party": key[2],
                **dict.fromkeys(methods, 0),
            },
        )
        for field in methods:
            target[field] += row[field]
    metadata = {
        "publication_id": "demo-v1",
        "status": "test",
        "published_at": None,
        "source_modified_at": None,
        "first_observed_at": None,
        "activated_at": None,
        "source_url": state_adapter(state).source_page,
        "release_id": None,
    }
    return make_payload(
        geography,
        metadata,
        rows if state_adapter(state).county_results else [],
        list(grouped.values()),
        demo=True,
        state=state,
        races=races_config,
        county_feeds=feeds,
        rcv_rows=[
            row
            for race in state_adapter(state).ranked_choice
            if race in races_config
            for row in demo_rounds(race, grouped.values())
        ],
    )


def demo_rounds(race, contests):
    """A synthetic two-round tabulation of a race's demo totals: the last candidate is
    eliminated and its ballots split between the other two."""
    standing = sorted(
        ((r["choice"], r["total_votes"]) for r in contests if r["contest_id"] == race),
        key=lambda c: (-c[1], c[0]),
    )
    if len(standing) != 3 or standing[0][1] + standing[1][1] == 0:
        return []
    (first, a), (second, b), (last, c) = standing
    rows = [
        {
            "contest_id": race,
            "round": 1,
            "kind": "candidate",
            "choice": name,
            "votes": votes,
            "outcome": "eliminated" if name == last else "continuing",
        }
        for name, votes in standing
    ]
    rows += [
        {
            "contest_id": race,
            "round": 2,
            "kind": "candidate",
            "choice": first,
            "votes": a + c - c // 2,
            "outcome": "elected",
        },
        {
            "contest_id": race,
            "round": 2,
            "kind": "candidate",
            "choice": second,
            "votes": b + c // 2,
            "outcome": "defeated",
        },
    ]
    if 2 * (a + c - c // 2) <= a + b + c:
        return []
    return rows + [
        {"contest_id": race, "round": n, "kind": kind, "choice": "", "votes": 0, "outcome": None}
        for n in (1, 2)
        for kind in ("blanks", "exhausted", "overvotes")
    ]


def dashboard_settings(env_file):
    values = {
        **dotenv_values(env_file, interpolate=False),
        **{k: v for k, v in os.environ.items() if k.startswith("DASHBOARD_")},
    }
    required = ("DB", "USER", "PASSWORD")
    if not all(values.get("DASHBOARD_POSTGRES_" + key) for key in required):
        raise ValueError("Configure the dedicated reader in .env.dashboard")
    return {
        "dbname": values["DASHBOARD_POSTGRES_DB"],
        "user": values["DASHBOARD_POSTGRES_USER"],
        "password": values["DASHBOARD_POSTGRES_PASSWORD"],
        "host": values.get("DASHBOARD_POSTGRES_HOST", "127.0.0.1"),
        "port": int(values.get("DASHBOARD_POSTGRES_PORT", 5432)),
        "connect_timeout": 3,
    }


def published_rows(conn, publication_id, table, place, methods):
    """A publication's candidate rows, each with its vote-method counts as columns."""
    rows = conn.execute(
        sql.SQL("SELECT * FROM {} WHERE publication_id=%s").format(
            sql.Identifier("serving", table)
        ),
        (publication_id,),
    ).fetchall()
    if not methods:
        return rows
    keys = (*place, "contest_id", "choice")
    counts = {}
    for record in conn.execute(
        sql.SQL("SELECT * FROM {} WHERE publication_id=%s").format(
            sql.Identifier("serving", table.replace("_results", "_method_results"))
        ),
        (publication_id,),
    ):
        counts.setdefault(tuple(record[k] for k in keys), {})[record["method"]] = record["votes"]
    for row in rows:
        found = counts.get(tuple(row[k] for k in keys), {})
        if set(found) != set(methods):
            raise ValueError("Published vote methods are incomplete")
        row.update(found)
    return rows


class PublishedResults:
    # Publications change at most every few minutes; a poll within this many seconds
    # reuses the last payload instead of opening another database connection.
    TTL_SECONDS = 10
    # An older payload is still served while a newer one is read in the background, so
    # a database busy with collection slows the refresh, not the visitor. Past this age
    # a request reads it directly, and fails if the database does.
    STALE_SECONDS = 300

    def __init__(self, settings, geography, source_id, state="NC"):
        self.state = state_adapter(state)
        self.settings, self.geography, self.source_id = settings, geography, source_id
        self.races = self.state.races
        self.cache, self.lock = {}, Lock()
        self.feed_cache = []
        self.recent = None  # (monotonic time, payload)
        self.reading, self.refreshing = Lock(), False

    def __call__(self):
        with self.lock:
            if self.recent:
                age = time.monotonic() - self.recent[0]
                if age < self.TTL_SECONDS:
                    return self.recent[1]
                if age < self.STALE_SECONDS:
                    if not self.refreshing:
                        self.refreshing = True
                        Thread(target=self.refresh, daemon=True).start()
                    return self.recent[1]
        return self.load()

    def load(self):
        with self.reading:
            payload = self.read()
        with self.lock:
            self.recent = (time.monotonic(), payload)
        return payload

    def refresh(self):
        try:
            self.load()
        except Exception:
            logging.getLogger(__name__).warning("Refreshing %s results failed", self.state.code)
        finally:
            with self.lock:
                self.refreshing = False

    def read(self):
        with (
            psycopg.connect(
                **self.settings,
                autocommit=True,
                row_factory=dict_row,
                options=(
                    "-c default_transaction_read_only=on "
                    "-c statement_timeout=5000 -c lock_timeout=2000"
                ),
            ) as conn,
            conn.transaction(),
        ):
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            role = conn.execute(
                "SELECT rolsuper, rolcreaterole, rolcreatedb FROM pg_roles "
                "WHERE rolname=current_user"
            ).fetchone()
            if any(role.values()):
                raise ValueError("Dashboard requires a dedicated non-administrator reader")
            metadata = conn.execute(
                """
                SELECT p.*, c.activated_at
                FROM serving.current_publications c
                JOIN serving.publications p USING (publication_id)
                WHERE c.source_id=%s
            """,
                (self.source_id,),
            ).fetchone()
            if not metadata:
                return make_payload(
                    self.geography, None, [], [], state=self.state.code, races=self.races
                )
            identity = str(metadata["publication_id"])
            metadata = as_current(metadata)
            # County feed health is refreshed in place between publications
            # (publication.refresh_county_feeds), so it is read every time.
            feeds = (
                conn.execute(
                    "SELECT * FROM serving.unit_status WHERE publication_id=%s",
                    (identity,),
                ).fetchall()
                if self.state.county_feed_status
                else None
            )
            if not feeds and getattr(self.state.parser, "STATUS_OPTIONAL", False):
                feeds = None
            if identity not in self.cache:
                methods = self.state.methods[1:]
                counties = (
                    published_rows(conn, identity, "county_results", ("county",), methods)
                    if self.state.county_results
                    else []
                )
                contests = published_rows(conn, identity, "contest_results", (), methods)
                counties, contests = as_current_ids(counties), as_current_ids(contests)
                rounds = (
                    conn.execute(
                        "SELECT county, contest_id, round, kind, choice, votes, outcome "
                        "FROM serving.rcv_rounds WHERE publication_id=%s "
                        "ORDER BY contest_id, round, kind, choice",
                        (identity,),
                    ).fetchall()
                    if self.state.ranked_choice
                    else ()
                )
                rounds = as_current_ids(rounds)
                payload = make_payload(
                    self.geography,
                    metadata,
                    counties,
                    contests,
                    state=self.state.code,
                    races=self.races,
                    county_feeds=feeds,
                    rcv_rows=rounds,
                )
                self.cache = {identity: payload}
            self.feed_cache = feeds
            payload = {**self.cache[identity], "publication": metadata}
            if self.state.county_feed_status and not certified_file(metadata) and feeds is not None:
                payload = with_county_feeds(payload, self.geography, feeds)
            return payload


def as_current_ids(rows):
    """Rows as published, with contest ids as the convention writes them. A source is republished
    under it one at a time after a release, so for a while some publications still carry the ids
    they were made with (``FL-SEN``): read here, each is the race it named."""
    return [{**row, "contest_id": contests.current(row["contest_id"])} for row in rows]


def as_current(metadata):
    """A publication's metadata with the races its certification holds back named as the
    convention writes them (see ``as_current_ids``)."""
    held = (metadata.get("attestation") or {}).get("pending_contests")
    if not held:
        return metadata
    attestation = {
        **metadata["attestation"],
        "pending_contests": sorted(map(contests.current, held)),
    }
    return {**metadata, "attestation": attestation}


def summary(state):
    """Keep county feed status for monitoring; load county vote rows on demand."""
    races = {
        race: {
            k: {n: x for n, x in v.items() if n != "counties"} if k == "ranked_choice" else v
            for k, v in contest.items()
            if k != "counties"
        }
        for race, contest in (state.get("races") or {}).items()
    }
    return {**state, "races": races}


def national_payload(providers, demo=False, detail=False):
    calendar = json.loads(elections.table("election-facts.json").decode("utf-8"))
    states = {}
    for code, provider in providers.items():
        adapter = state_adapter(code)
        try:
            payload = provider() if detail else summary(provider())
            states[code] = {**payload, "availability": "available", "name": adapter.name}
        except Exception:
            logging.getLogger(__name__).warning("Published %s snapshot unavailable", code)
            states[code] = {
                "state": code,
                "name": adapter.name,
                "availability": "unavailable",
                "county_detail": adapter.county_results,
                "vote_basis": adapter.vote_basis,
                "source_page": adapter.source_page,
                "methods": adapter.methods,
                "method_note": adapter.method_note,
                "local_unit": adapter.local_unit,
                "publication": None,
                "races": {},
            }
    return {
        "mode": "demo" if demo else "published",
        "calendar": calendar,
        "states": states,
        "coverage": {
            code: list(
                states[code].get("races") or getattr(providers[code], "races", STATES[code].races)
            )
            for code in providers
        },
    }


def create_app(
    demo=False,
    env_file=Path(".env.dashboard"),
    state_providers=None,
    catalog_file=None,
):
    catalog_file = catalog_file or os.environ.get("DASHBOARD_CATALOG")
    state_providers_given = state_providers
    if state_providers is None:
        settings = None if demo else dashboard_settings(env_file)
        state_providers = {}
        for code, state in STATES.items():
            geography = json.loads(
                (STATIC / (state.slug + "-map.json")).read_text(encoding="utf-8")
            )
            state_providers[code] = (
                (lambda g=geography, c=code: demo_payload(g, c))
                if demo
                else PublishedResults(settings, geography, state.source_id, code)
            )

    if not demo and state_providers_given is None:
        # Load every state once at startup, so the first visitor (or the readiness check
        # of a new dashboard) does not wait for all of them to be read in turn.
        def warm():
            for code, provider in state_providers.items():
                try:
                    provider()
                except Exception:
                    logging.getLogger(__name__).warning("Published %s snapshot unavailable", code)

        Thread(target=warm, daemon=True).start()

    def approved_providers():
        """The catalog's public states; a manually imported one is labelled as such."""
        if not catalog_file:
            return state_providers
        from election_pipeline.deployment import catalog as registry

        deployment = registry.read(catalog_file)
        configured = registry.configured()
        codes = registry.public_states(deployment)
        if not codes <= state_providers.keys():
            raise ValueError("This dashboard image cannot serve all approved states")
        approved = {code: state_providers[code] for code in sorted(codes)}
        for name, entry in deployment["sources"].items():
            code = configured[name].state
            if entry["public"] and entry["acquisition"] == "manual" and code in approved:

                def manual_provider(provider=approved[code]):
                    return {**provider(), "acquisition": {"method": "manual"}}

                approved[code] = manual_provider
        return approved

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(GZipMiddleware, minimum_size=1000)

    @app.middleware("http")
    async def headers(request, call_next):
        response = await call_next(request)
        if request.url.path.endswith((".json", ".js", ".css", ".html")) or request.url.path == "/":
            # Revalidate static files by ETag, so a deployed map or script change is seen
            # without hand-edited cache-busting query strings.
            response.headers.setdefault("Cache-Control", "no-cache")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'"
        )
        return response

    def api_response(request, function):
        try:
            content = json.dumps(jsonable_encoder(function()), separators=(",", ":")).encode()
        except Exception:
            logging.getLogger(__name__).warning(
                "Published snapshot unavailable; see local database configuration"
            )
            return Response(
                '{"error":"Published results unavailable. Check the database connection."}',
                status_code=503,
                media_type="application/json",
                headers={"Cache-Control": "no-store"},
            )
        etag = 'W/"' + hashlib.sha256(content).hexdigest() + '"'
        headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        return Response(content, media_type="application/json", headers=headers)

    @app.get("/api/national")
    def national(request: Request):
        # County detail is served per state by /api/states/{code}.
        return api_response(request, lambda: national_payload(approved_providers(), demo))

    @app.get("/api/states/{code}")
    def state_snapshot(code: str, request: Request):
        try:
            approved = approved_providers()
        except Exception:
            return Response(
                '{"error":"Coverage configuration unavailable"}',
                status_code=503,
                media_type="application/json",
                headers={"Cache-Control": "no-store"},
            )
        if code not in approved:
            return Response(
                '{"error":"State outside coverage"}', status_code=404, media_type="application/json"
            )
        return api_response(request, approved[code])

    app.mount("/", StaticFiles(directory=STATIC, html=True), name="dashboard")
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Use explicitly simulated vote counts")
    parser.add_argument("--env-file", type=Path, default=Path(".env.dashboard"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    uvicorn.run(create_app(demo=args.demo, env_file=args.env_file), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
