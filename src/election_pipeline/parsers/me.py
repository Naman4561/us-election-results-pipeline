"""Maine Secretary of State: the general election's official tabulations, by hand.

The Secretary of State's site refuses automated clients, so the operator downloads the
tabulation spreadsheets and the District 2 ranked-choice summary and imports them,
unchanged, as one zip (``results.zip``) of:

- ``US Senate - FINAL.xlsx``, ``Governor - FINAL.xlsx`` and
  ``Rep to Congress District 1 - FINAL.xlsx``: one sheet, a row per municipality under its
  county's code, a "<code> Total" row after each county's municipalities, a
  "STATE UOCAVA" row and a statewide (or district) total row;
- ``Rep to Congress District 2.xlsx``: the same by precinct on its "Final" sheet;
- ``Nov26 CG2 RCV Summary Report 20261112_0.csv``: RCTab's District 2 summary.

A sheet's first row names its candidates ("Collins, Susan M."), its third their parties;
"Others" and a declared write-in are one "Write-in" line. Every place's votes and blanks
must add up to its ballots cast (TBC), every county's places to its total row, and the
county totals with the UOCAVA row to the sheet's total. A county's places run up to its
total row (labelled "Total", "Totals" or "TOTALS"); a place without a county code
(the Senate sheet's Woodstock/Milton Twp) may only sit among them. Counties come from their total
rows; military and overseas (UOCAVA) ballots are reported in no county, so they count
statewide only. The House counts are the ballots as marked: District 2's ranked-choice
summary must name the same ballot total, and its rounds are published (``rcv_rounds.csv``,
statewide only, as the Secretary of State reports them) after they are checked against each
other and against the spreadsheet's candidates.
The spreadsheets print no report time: the operator declares it at import.
"""

import csv
import io
import re
import zipfile

from election_pipeline.parsers.readers import count, row
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.scope import verify_scope
from election_pipeline.parsers.workbook import Workbook
from election_pipeline.platforms import party_names

MEMBERS = {
    "US Senate - FINAL.xlsx": ("ME-US-SEN-2", "US Senate", "Statewide Total"),
    "Governor - FINAL.xlsx": ("ME-ST-GOV", "Governor", "Statewide Total"),
    "Rep to Congress District 1 - FINAL.xlsx": ("ME-US-HOU-01", "Sheet1", "DISTRICT 1 Total"),
    "Rep to Congress District 2.xlsx": ("ME-US-HOU-02", "Final", "Total"),
}
RCV_SUMMARY = "Nov26 CG2 RCV Summary Report 20261112_0.csv"
# The race decided by ranked-choice tabulation; its rounds are loaded into landing.rcv_rounds.
RCV = {"ME-US-HOU-02": RCV_SUMMARY}
RCV_FIELDS = (
    "source_line",
    "election_date",
    "state",
    "county",
    "contest_id",
    "round",
    "kind",
    "choice",
    "votes",
    "outcome",
)
AUXILIARY = {
    "rcv_rounds.csv": (
        ("landing", "rcv_rounds"),
        {"source_line": "int", "round": "int", "votes": "int", "outcome": "optional"},
        "rcv_round_rows",
    )
}
# RCTab's inactive ballots, as the published kinds: overvotes, and every ballot that ran out of
# rankings (skipped, exhausted or repeated) as exhausted; the ballots with no ranking are blanks.
INACTIVE = {
    "Inactive Ballots by Overvotes": "overvotes",
    "Inactive Ballots by Skipped Rankings": "exhausted",
    "Inactive Ballots by Exhausted Choices": "exhausted",
    "Inactive Ballots by Repeated Rankings": "exhausted",
}
# The import zip's layout, for scripts/pack_import.py (election_pipeline.packing).
PACK = {"members": (*MEMBERS, RCV_SUMMARY)}
COUNTIES = {
    "AND": "Androscoggin", "ARO": "Aroostook", "CUM": "Cumberland", "FRA": "Franklin",
    "HAN": "Hancock", "KEN": "Kennebec", "KNO": "Knox", "LIN": "Lincoln", "OXF": "Oxford",
    "PEN": "Penobscot", "PIS": "Piscataquis", "SAG": "Sagadahoc", "SOM": "Somerset",
    "WAL": "Waldo", "WAS": "Washington", "YOR": "York",
}  # fmt: skip
PARTIES = party_names("ME")
WRITE_IN = ("write-in", "Write-in")
MAX_BYTES = 5_000_000


def number(value, label):
    return 0 if value in (None, "") else count(value, f"{label} (Maine)")


def candidate(cell, party, race):
    """(name, party) from a "Last, First" heading; a write-in for "Others" or a declared
    write-in."""
    heading = " ".join(str(cell).split())
    if heading == "Others" or heading.endswith("(Declared Write-In)"):
        return WRITE_IN[1], ""
    match = re.fullmatch(r"([^,]+), ([^,]+)", heading)
    if not match or party not in PARTIES:
        raise ValueError(f"{race}: unexpected Maine candidate heading {cell!r} ({party!r})")
    return f"{match[2]} {match[1]}", PARTIES[party]


def sheet(book, race, name, total_label):
    """(columns, {county code: votes}, uocava votes, total votes) for one tabulation, each
    votes list holding the candidate columns."""
    if name not in book.sheets:
        raise ValueError(f"{race}: Maine workbook lacks its {name!r} sheet")
    rows = [
        [" ".join(v.split()) if isinstance(v, str) else v for v in r]
        for r in book.rows(name, max_rows=2000, sums=True)
        if any(v not in (None, "") for v in r)
    ]
    headings, parties = rows[0], rows[2] + [None] * (len(rows[0]) - len(rows[2]))
    labels = next(r for r in rows[:4] if "Municipality" in r)
    place = labels.index("Municipality")
    county = labels.index("COUNTY" if "COUNTY" in labels else "CTY")
    if headings[-2:] != ["BLANK", "TBC"]:
        raise ValueError(f"{race}: Maine sheet does not end with BLANK and TBC")
    first = next(i for i, h in enumerate(headings) if i > place and h not in (None, ""))
    columns = [candidate(h, parties[i], race) for i, h in enumerate(headings[first:-2], first)]
    width = len(headings)
    counties, pending, uocava, total, uncoded = {}, [], None, None, []
    # Places start after the party row and the "Municipality" row (the first or fourth).
    for values in rows[max(rows.index(labels), 2) + 1 :]:
        values = values + [None] * (width - len(values))
        label = values[place] if isinstance(values[place], str) else ""
        if total is not None:
            if label == "%":
                continue
            raise ValueError(f"{race}: unexpected Maine row after the total")
        if len(values) != width:
            raise ValueError(f"{race}: unexpected Maine row width")
        votes = [number(v, "votes") for v in values[first:]]
        if sum(votes[:-1]) != votes[-1]:
            raise ValueError(f"{race}: Maine row {label!r} does not add up to its ballots cast")
        # A county's places run up to its total row ("AND Total", "FRA TOTALS"); a place
        # missing its county code may only sit among them, and they must add up to it.
        subtotal = re.fullmatch(r"([A-Z]{3}) (?i:totals?)", label)
        if subtotal:
            code = subtotal[1]
            codes = {c for c, _, _ in pending} - {None}
            if code not in COUNTIES or code in counties or codes != {code}:
                raise ValueError(f"{race}: unexpected Maine county total {label!r}")
            if [sum(column) for column in zip(*(v for _, _, v in pending))] != votes:
                raise ValueError(f"{race}: {code} places do not add up to the county total")
            uncoded += [f"{p} ({COUNTIES[code]})" for c, p, _ in pending if c is None]
            counties[code], pending = votes, []
        elif label == "STATE UOCAVA" and uocava is None and not pending:
            uocava = votes
        elif label == total_label and not pending:
            total = votes
        elif label and values[county] in (*COUNTIES, None) and values[county] not in counties:
            pending.append((values[county], label, votes))
        else:
            raise ValueError(f"{race}: unexpected Maine row {values[: place + 2]!r}")
    if total is None or uocava is None or pending or not counties:
        raise ValueError(f"{race}: Maine sheet lacks a total, the UOCAVA row or a county total")
    summed = [sum(column) for column in zip(uocava, *counties.values())]
    if summed != total:
        raise ValueError(f"{race}: Maine county totals and UOCAVA do not add up to the total")
    return columns, counties, uocava, total, uncoded


def result_name(label):
    """The name the spreadsheets give a candidate, for RCTab's "Last, First" label."""
    if label == WRITE_IN[1]:
        return label
    match = re.fullmatch(r"([^,]+), ([^,]+)", " ".join(label.split()))
    if not match:
        raise ValueError(f"Maine ranked-choice summary: unexpected candidate {label!r}")
    return f"{match[2]} {match[1]}"


def ranked_choice(raw, ballots, names):
    """RCTab's District 2 summary, checked against the spreadsheet (its ballots and its
    candidates) and round by round: every round's candidates and inactive ballots add up to
    the ballots; the next round is the last plus its transfers; the candidate eliminated has
    the fewest votes and gives every ballot away; the last round elects a majority winner.
    Returns {"rounds": [{"votes", "kinds", "gone"}], "elected", "ballots"}."""
    lines = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    fields = {line[0]: line[1] for line in lines if len(line) > 1 and line[0]}
    if fields.get("Contest") != "Rep. to Congress" or fields.get("Jurisdiction") != "District 2":
        raise ValueError("Maine ranked-choice summary belongs to another contest")
    if (
        fields.get("Type of Election") != "Single-Winner"
        or fields.get("Number to be Elected") != "1"
    ):
        raise ValueError("Maine ranked-choice summary is not a single-winner contest")
    if fields.get("Date") != "11/3/2026" or int(fields["Total Number of Ballots"]) != ballots:
        raise ValueError("Maine ranked-choice summary does not match District 2's ballots")
    undervotes = int(fields["Number of Undervotes (No Rankings)"])
    start = next(i for i, line in enumerate(lines) if line and line[0] == "Rounds")
    header = lines[start]
    total = (len(header) - 1) // 3
    if total < 1 or len(header) != 1 + 3 * total:
        raise ValueError("Maine ranked-choice summary rounds are not in the expected layout")
    if any(header[1 + 3 * r] != f"Round {r + 1} Votes" for r in range(total)):
        raise ValueError("Maine ranked-choice summary rounds are not numbered in order")

    def cell(line, r, offset=0):
        index = 1 + 3 * r + offset
        return line[index].strip() if len(line) > index else ""

    def whole(line, r, offset=0):
        value = cell(line, r, offset)
        if not re.fullmatch(r"-?\d+", value):
            raise ValueError("Maine ranked-choice summary count is not a whole number")
        return int(value)

    eliminated, elected, candidates, body = {}, [], {}, {}
    state = "head"
    for line in lines[start + 1 :]:
        label = line[0] if line else ""
        if not label:
            continue
        if state == "head" and label == "Eliminated":
            for r in range(total):
                if cell(line, r):
                    eliminated[result_name(cell(line, r))] = r
        elif state == "head" and label == "Elected":
            elected = [result_name(cell(line, r)) for r in range(total) if cell(line, r)]
            state = "candidates"
        elif state == "candidates" and label != "Active Ballots":
            candidates[result_name(label)] = line
        else:
            state = "body"
            body[label] = line
    if set(candidates) != set(names):
        raise ValueError("Maine ranked-choice summary candidates differ from the spreadsheet's")
    wanted = ("Active Ballots", "Inactive Ballots Total", *INACTIVE)
    if any(label not in body for label in wanted):
        raise ValueError("Maine ranked-choice summary lacks its ballot lines")
    winner = result_name(fields["Winner(s)"])
    if elected != [winner] or not set(eliminated) <= set(candidates) or winner in eliminated:
        raise ValueError("Maine ranked-choice summary does not name its winner consistently")
    rounds, out = [], set()
    for r in range(total):
        votes = {name: whole(line, r) for name, line in candidates.items()}
        active = whole(body["Active Ballots"], r)
        inactive = {"overvotes": 0, "exhausted": 0}
        for label, kind in INACTIVE.items():
            inactive[kind] += whole(body[label], r)
        if (
            any(v < 0 for v in votes.values())
            or sum(votes.values()) != active
            or sum(inactive.values()) != whole(body["Inactive Ballots Total"], r)
            or active + sum(inactive.values()) + undervotes != ballots
        ):
            raise ValueError("Maine ranked-choice round does not add up to its ballots")
        for name, line in candidates.items():
            share = float(cell(line, r, 1).rstrip("%"))
            # RCTab prints the share cut to hundredths, not rounded (48.9955 is "48.99%").
            if not 0 <= 100 * votes[name] / active - share < 0.01 + 1e-9:
                raise ValueError("Maine ranked-choice percentage differs from its votes")
            if name in out and votes[name]:
                raise ValueError("Maine ranked-choice round counts an eliminated candidate")
        gone = [name for name, at in eliminated.items() if at == r]
        if r == total - 1:
            if gone or max(votes, key=votes.get) != winner or 2 * votes[winner] <= active:
                raise ValueError("Maine ranked-choice last round does not elect a majority winner")
        else:
            transfers = {name: whole(line, r, 2) for name, line in candidates.items()}
            standing = [v for n, v in votes.items() if n not in out]
            if len(gone) > 1 or (
                gone
                and (
                    votes[gone[0]] != min(standing)
                    or standing.count(votes[gone[0]]) != 1
                    or transfers[gone[0]] != -votes[gone[0]]
                )
            ):
                raise ValueError("Maine ranked-choice round does not eliminate its last candidate")
            if any(n not in gone and t < 0 for n, t in transfers.items()) or (
                not gone and any(transfers.values())
            ):
                raise ValueError(
                    "Maine ranked-choice transfer is not from the eliminated candidate"
                )
            moved = whole(body["Inactive Ballots Total"], r, 2)
            if (
                sum(transfers.values()) + moved != 0
                or whole(body["Inactive Ballots Total"], r + 1)
                != whole(body["Inactive Ballots Total"], r) + moved
            ):
                raise ValueError("Maine ranked-choice transfer does not move every ballot")
            nxt = {name: whole(line, r + 1) for name, line in candidates.items()}
            if any(nxt[n] != votes[n] + transfers[n] for n in votes):
                raise ValueError("Maine ranked-choice round is not the previous plus its transfer")
        rounds.append({"votes": votes, "kinds": {**inactive, "blanks": undervotes}, "gone": gone})
        out.update(gone)
    return {"rounds": rounds, "elected": winner, "ballots": ballots}


def rcv_rows(contest_id, report):
    """The tabulation in the shared layout of ``rcv_rounds.csv``: per round, each candidate
    still in it (``continuing``, ``eliminated`` after it, ``elected`` or ``defeated`` in the
    last), then its blanks, exhausted ballots and overvotes."""
    found, out = [], set()
    for number, current in enumerate(report["rounds"], 1):
        last = number == len(report["rounds"])
        for name, votes in sorted(current["votes"].items()):
            if name in out:
                continue
            outcome = (
                ("elected" if name == report["elected"] else "defeated")
                if last
                else ("eliminated" if name in current["gone"] else "continuing")
            )
            found.append(
                {
                    "contest_id": contest_id,
                    "round": number,
                    "kind": "candidate",
                    "choice": name,
                    "votes": votes,
                    "outcome": outcome,
                }
            )
        out.update(current["gone"])
        for kind in ("blanks", "exhausted", "overvotes"):
            found.append(
                {
                    "contest_id": contest_id,
                    "round": number,
                    "kind": kind,
                    "choice": "",
                    "votes": current["kinds"][kind],
                    "outcome": "",
                }
            )
    return found


def parse(archive_path, source, settings, output, stats, reference=None):
    from election_pipeline.states import state_adapter

    if source.election_date != "2026-11-03" or source.state != "ME":
        raise ValueError("Unsupported Maine source/election")
    with zipfile.ZipFile(archive_path) as archive:
        raw = archive.read(source.primary_filename)
    expected = {*MEMBERS, RCV_SUMMARY}
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        entries = bundle.infolist()
        if {e.filename for e in entries} != expected or len(entries) != len(expected):
            raise ValueError("Maine import is not the four tabulations and the RCV summary")
        if any(e.file_size > MAX_BYTES or e.flag_bits & 1 for e in entries):
            raise ValueError("Maine spreadsheet is too large or encrypted")
        books = {m: Workbook(bundle.read(m), settings) for m in MEMBERS}
        summary = bundle.read(RCV_SUMMARY)
    wanted = state_adapter("ME").races
    if {race for race, _, _ in MEMBERS.values()} != set(wanted):
        raise ValueError("Maine spreadsheets do not cover its races")
    rows, overseas, ballots, uncoded, listed = [], {}, {}, {}, {}
    for member, (race, name, total_label) in MEMBERS.items():
        columns, counties, uocava, total, places = sheet(books[member], race, name, total_label)
        if places:
            uncoded[race] = places
        if race in ("ME-US-SEN-2", "ME-ST-GOV") and set(counties) != set(COUNTIES):
            raise ValueError(f"{race}: Maine statewide tabulation lacks a county")
        ballots[race] = total[-1]
        listed[race] = [choice for choice, _ in columns]
        overseas[race] = sum(uocava[: len(columns)])
        for i, (choice, party) in enumerate(columns):
            key = WRITE_IN[0] if not party else choice
            rows.append(row(race, race, key, choice, party, total[i]))
            for code, votes in sorted(counties.items()):
                rows.append(row(race, race, key, choice, party, votes[i], COUNTIES[code]))
        names = [choice for choice, party in columns if party]
        verify_scope("ME", race, names, sorted(COUNTIES[c] for c in counties))
    report = ranked_choice(summary, ballots["ME-US-HOU-02"], listed["ME-US-HOU-02"])
    finish(rows, source, settings, output, stats, reference=reference)
    rounds = rcv_rows("ME-US-HOU-02", report)
    with (output / "rcv_rounds.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, RCV_FIELDS)
        writer.writeheader()
        for line, item in enumerate(rounds, 2):
            # Maine reports its rounds statewide only.
            writer.writerow(
                {
                    **item,
                    "source_line": line,
                    "election_date": source.election_date,
                    "state": source.state,
                    "county": "",
                }
            )
    final = report["rounds"][-1]["votes"]
    tabulation = {
        "rounds": len(report["rounds"]),
        "elected": report["elected"],
        "elected_votes": final[report["elected"]],
        "continuing_ballots": sum(final.values()),
        "ballots": report["ballots"],
    }
    stats.update(
        contest_total_reconciliation="passed",
        ballot_totals=ballots,
        statewide_only_votes=overseas,
        rcv_round_rows=len(rounds),
        ranked_choice={"ME-US-HOU-02": tabulation},
        places_without_county_code=uncoded,
    )
    stats["warnings"] += [
        "Military and overseas (UOCAVA) ballots are reported in no county; they count "
        "statewide only.",
        "House counts are the first-round ballots as marked; District 2's ranked-choice rounds "
        "are published too (rcv_rounds.csv).",
    ]
