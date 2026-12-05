"""Readers of the results pages and files an election authority posts for itself (R-005).

Illinois collects results from 108 election authorities, each posting its own; these are the
formats those authorities use that no statewide platform reader takes: Chicago's results form,
a county's Platinum, livevoterturnout and pollresults pages, and GBS results files. Each reader
checks that the page belongs to the election held on ``date``, that every contest's candidates
add up, and that the update time falls between the election and the following March 1, and
returns {race: (lines, precincts)} and the update time. Which races a page lists, and under what
titles, is the reviewed table's (``titles``).
"""

import json
import re
from datetime import datetime, timedelta, timezone
from html import unescape

from election_pipeline.parsers.readers import count, formatted_count, text, unique_json

# Local time is Central; an election's results (November to March) are in Standard time.
CENTRAL = {"CST": timezone(timedelta(hours=-6)), "CDT": timezone(timedelta(hours=-5))}


def window(date):
    """The earliest and latest update time a page may print for the election held on ``date``."""
    first = datetime.strptime(date, "%Y-%m-%d")
    return first, datetime(first.year + 1, 3, 1)


def cells(markup):
    """Each table's rows of cell texts."""
    tables = []
    for table in re.findall(r"<table.*?</table>", markup, re.S):
        rows = []
        for tr in re.findall(r"<tr.*?</tr>", table, re.S):
            found = re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.S)
            rows.append([" ".join(unescape(re.sub(r"<[^>]+>", " ", c)).split()) for c in found])
        tables.append(rows)
    return tables


def chicago_results(raw, race):
    """A race's lines from the Chicago Board of Elections' results for it: the response
    its results page's form returns (Drupal AJAX commands whose dialog holds a citywide
    table, then one table per ward). The candidates must add up to the citywide total
    votes, and each candidate's ward totals to its citywide count."""
    commands = unique_json(raw)
    if not isinstance(commands, list):
        raise ValueError(f"Chicago {race}: unexpected results response")
    markup = "".join(
        c["data"] for c in commands if isinstance(c, dict) and isinstance(c.get("data"), str)
    )
    tables = cells(markup)
    if not tables or len(tables[0]) != 2 or tables[0][0][:1] != ["Total Votes"]:
        raise ValueError(f"Chicago {race}: results lack their citywide table")
    head, city = tables[0]
    names = head[1::2]
    if len(head) != 1 + 2 * len(names) or len(city) != len(head) or not names:
        raise ValueError(f"Chicago {race}: malformed citywide table")
    total = formatted_count(city[0])
    votes = [formatted_count(v) for v in city[1::2]]
    if sum(votes) != total:
        raise ValueError(f"Chicago {race}: candidates do not add up to the total votes")
    wards = tables[1:]
    sums = [0] * len(names)
    for ward in wards:
        if not ward or ward[0][2::2] != names or ward[-1][:1] != ["Total"]:
            raise ValueError(f"Chicago {race}: a ward table lists other candidates")
        for index, value in enumerate(ward[-1][2::2]):
            sums[index] += formatted_count(value)
    if not wards or sums != votes:
        raise ValueError(f"Chicago {race}: wards do not add up to the citywide counts")
    return list(zip(names, votes, strict=True))


PLATINUM_METHODS = ["Election Day", "Vote By Mail", "Early Voting", "Provisional", "Other", "Total"]


def platinum_results(pages, titles, report, label, *, date):
    """{race: (lines, precincts)} from a county's platinumelectionresults race pages (its
    Federal, State and Congressional District pages). Each candidate's vote methods must
    add up to its total, which is its count; a page marked unofficial cannot be the
    county's canvass."""
    first, last = window(date)
    found = {}
    for raw in pages:
        page = raw.decode("utf-8")
        heading = re.search(r'<h2 id="electionTitle">(.*?)</h2>', page, re.S)
        heading = " ".join(unescape(heading[1]).split()) if heading else ""
        match = re.fullmatch(
            rf"GENERAL ELECTION \({first:%m/%d/%Y}\) (Unofficial|Official) Results", heading
        )
        if not match:
            raise ValueError(f"{label}: race page belongs to another election ({heading!r})")
        if match[1] == "Unofficial" and report == "canvassed":
            raise ValueError(f"{label}: an unofficial page is not the county's canvass")
        for card in page.split('<div class="card h-100">')[1:]:
            title = re.search(r"<h3>(.*?)</h3>", card, re.S)
            title = " ".join(unescape(re.sub(r"<[^>]+>", " ", title[1])).split()) if title else ""
            race = titles.get(title)
            if race is None:
                continue
            done = re.search(r"([0-9]+) of ([0-9]+) precincts fully reporting", card)
            if race in found or not done:
                raise ValueError(f"{label} {race}: repeated contest or no precincts reporting")
            reporting, total = int(done[1]), int(done[2])
            if reporting > total or total == 0:
                raise ValueError(f"{label} {race}: unexpected precincts reporting")
            lines = []
            candidates = re.findall(
                r'can-line flex-grow-1">(.*?)</div>\s*'
                r'<div class="p-2[^"]*can-line">\s*([0-9,]+)\s*</div>'
                r"(.*?)</table>",
                card,
                re.S,
            )
            for name, votes, detail in candidates:
                heads = [
                    " ".join(h.split()) for h in re.findall(r"<th\b[^>]*>(.*?)</th>", detail, re.S)
                ]
                cells = [
                    formatted_count(c.strip()) for c in re.findall(r"<td>(.*?)</td>", detail, re.S)
                ]
                votes = formatted_count(votes)
                if heads != PLATINUM_METHODS or len(cells) != len(heads):
                    raise ValueError(f"{label} {race}: unexpected vote-method table")
                if sum(cells[:-1]) != cells[-1] or cells[-1] != votes:
                    raise ValueError(f"{label} {race}: vote methods do not add up to the count")
                # A ticket's names are printed on two lines (a <br/> between them).
                name = " ".join(unescape(re.sub(r"<[^>]+>", " ", name)).split())
                lines.append((text(name, "candidate"), votes))
            if not lines:
                raise ValueError(f"{label} {race}: no candidates read")
            found[race] = (lines, (reporting, total))
    return found


LVT_LINE = re.compile(r"\['((?:[^'\\]|\\.)*)',\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+)\]")


def livevoterturnout_results(raw, titles, label, *, date):
    """{race: (lines, None)} from a county's livevoterturnout.com results page, and its
    update time: each countywide contest's data array ([name, four vote methods, total]),
    whose methods must add up to each total, and whose totals the contest's precinct
    tables ("<precinct> - <contest>") must add up to."""
    first, last = window(date)
    page = raw.decode("utf-8", errors="replace")
    updated = re.search(r'id="lblLastPublishedDateTime" class="updated-at">([^<]+)<', page)
    if not updated:
        raise ValueError(f"{label}: results page has no update time")
    found, precincts = {}, {}
    for match in re.finditer(r'<span class="race-title">([^<]+)</span>', page):
        title = " ".join(unescape(match[1]).split())
        if title in titles:
            race = titles[title]
            start = page.find("[[", match.end())
            data = page[start : page.find("]];", start) + 2]
            lines = []
            for name, *values in LVT_LINE.findall(data):
                values = [count(int(v)) for v in values]
                if sum(values[:-1]) != values[-1]:
                    raise ValueError(f"{label} {race}: vote methods do not add up to a total")
                lines.append((unescape(name.replace("\\'", "'")), values[-1]))
            if race in found or not lines:
                raise ValueError(f"{label} {race}: countywide contest missing or repeated")
            found[race] = lines
            continue
        # A precinct's table: its candidates' names and total votes.
        contest = next((t for t in titles if title.endswith(" - " + t)), None)
        if contest is None:
            continue
        body = page[match.end() : page.find("</tbody>", match.end())]
        cells = re.findall(
            r'<td dc="true"[^>]*><span[^>]*>([^<]+)</span>.*?<td dv="true"[^>]*>([^<]*)</td>',
            body,
            re.S,
        )
        sums = precincts.setdefault(titles[contest], {})
        for name, votes in cells:
            name = unescape(name.strip())
            sums[name] = sums.get(name, 0) + formatted_count(votes.strip())
    for race, lines in found.items():
        if precincts.get(race) != dict(lines):
            raise ValueError(f"{label} {race}: precincts do not add up to the countywide table")
    # The page prints local (Central) time; this election's results are in Standard time.
    when = datetime.strptime(updated[1].strip(), "%m/%d/%Y %I:%M:%S %p")
    if not first <= when <= last:
        raise ValueError(f"{label}: update time is outside this election's window")
    return {race: (lines, None) for race, lines in found.items()}, when.replace(
        tzinfo=CENTRAL["CST"]
    )


def pollresults_results(raw, titles, label, *, date):
    """{race: (lines, precincts)} from a county's pollresults.net results page, and its
    update time: the page's embedded ``electionData`` for the November 3 general election.
    Each race's candidates must add up to its ``VotesCount``. A ballot candidate is printed
    with its party ("Don Tracy (REP)"), which is dropped; a name without one is a write-in."""
    first, last = window(date)
    page = raw.decode("utf-8")
    marker = "var electionData = "
    if page.count(marker) != 1:
        raise ValueError(f"{label}: results page has no election data")
    data, _ = json.JSONDecoder().raw_decode(page[page.index(marker) + len(marker) :])
    election = data["Election"]
    if election["ElectionDate"] != f"{date}T00:00:00" or "GENERAL" not in election["Description"]:
        raise ValueError(f"{label}: results page belongs to another election")
    found = {}
    for contest in data["Races"]:
        race = titles.get(" ".join(str(contest["RaceName"]).split()))
        if race is None:
            continue
        stats = contest["Stats"]
        if race in found or stats["VoteFor"] != 1:
            raise ValueError(f"{label} {race}: repeated or multi-seat contest")
        lines = []
        for candidate in contest["Candidates"]:
            name = text(candidate["CandidateName"], "candidate")
            party = re.fullmatch(r"(.+?)\s*\(([A-Z]{2,4})\)", name)
            name = party[1] if party else f"{name} (write-in)"
            lines.append((name, count(candidate["TotalVotesForCandidate"])))
        if sum(v for _, v in lines) != count(stats["VotesCount"]):
            raise ValueError(f"{label} {race}: candidates do not add up to the votes counted")
        reporting, total = (
            count(stats["PrecinctsReportingCount"]),
            count(stats["PrecinctsTotalCount"]),
        )
        if reporting > total or total == 0:
            raise ValueError(f"{label} {race}: unexpected precincts reporting")
        found[race] = (lines, (reporting, total))
    # Its update time is local (Central) time; this election's results are in Standard time.
    when = datetime.fromisoformat(election["UpdateTime"][:19])
    if not first <= when <= last:
        raise ValueError(f"{label}: update time is outside this election's window")
    return found, when.replace(tzinfo=CENTRAL["CST"])


GBS_METHODS = ("voteByMail", "earlyVoting", "electionDay")


def gbs_results(raw, titles, report, label, *, date):
    """{race: (lines, precincts)} from a county's GBS results (``results.json`` of its
    November 3 general election), and its update time. Each candidate's vote methods must
    add up to its votes; write-ins are named as such. Precincts reporting are kept as GBS
    prints them (Warren's election-night upload prints none of 28 reporting, so it is
    shown as partial). An election GBS marks unofficial cannot be the county's canvass."""
    first, last = window(date)
    data = unique_json(raw)
    election = data["election"]
    if election["date"] != date or election["type"] != "general":
        raise ValueError(f"{label}: results belong to another election")
    if election["status"] not in ("unofficial", "official"):
        raise ValueError(f"{label}: unexpected results status {election['status']!r}")
    if election["status"] == "unofficial" and report == "canvassed":
        raise ValueError(f"{label}: unofficial results are not the county's canvass")
    found = {}
    for contest in data["races"]:
        race = titles.get(" ".join(str(contest["title"]).split()))
        if race is None:
            continue
        if race in found or contest["voteFor"] != 1:
            raise ValueError(f"{label} {race}: repeated or multi-seat contest")
        lines = []
        for candidate in contest["candidates"]:
            votes = count(candidate["votes"])
            if sum(count(candidate[m]) for m in GBS_METHODS) != votes:
                raise ValueError(f"{label} {race}: vote methods do not add up to the votes")
            if candidate["isNoCandidate"]:
                if votes:
                    raise ValueError(f"{label} {race}: votes for no candidate")
                continue
            name = text(candidate["name"], "candidate")
            lines.append((f"{name} (write-in)" if candidate["isWriteIn"] else name, votes))
        reporting, total = count(contest["precinctsReporting"]), count(contest["totalPrecincts"])
        if reporting > total or total == 0:
            raise ValueError(f"{label} {race}: unexpected precincts reporting")
        found[race] = (lines, (reporting, total))
    return found, datetime.fromisoformat(election["lastUpdated"])


def sbe_selected(markup, control):
    """The text of the option the State Board's results form shows selected in ``control``."""
    block = re.search(r"<select[^>]*" + control + r".*?</select>", markup, re.S)
    chosen = block and re.search(r'<option[^>]*selected="selected"[^>]*>([^<]*)<', block[0])
    if chosen is None:
        raise ValueError(f"The page's {control} has no selection")
    return " ".join(unescape(chosen[1]).split())


def sbe_results(raw, titles, label, *, date):
    """{race: (lines, None)} and no update time, from the State Board of Elections' county page
    (ElectionVoteTotalsCounty.aspx) for the 2026 general election: the board's official canvass of
    one county, its election authorities' results added up. The page must show the election and
    the county asked for: it is a form, and a request that does not change the county it shows
    comes back with the race list and no results. ``titles`` is {the board's contest title:
    race}; a contest not in it is not ours. Each contest's candidates must add up to its printed
    total; a line with no party is a write-in the board names."""
    page = raw.decode("utf-8")
    if sbe_selected(page, "ddlElections") != f"{date[:4]} GENERAL ELECTION":
        raise ValueError(f"{label}: the page shows another election")
    shown = sbe_selected(page, "ddlJurisdictions")
    if re.sub(r"[^A-Z]", "", shown.upper()) != re.sub(r"[^A-Z]", "", label.upper()):
        raise ValueError(f"{label}: the page shows {shown}")
    marks = list(re.finditer(r"<asp:Label[^>]*>([^<]+)</asp:Label>", page))
    found = {}
    for position, mark in enumerate(marks):
        end = marks[position + 1].start() if position + 1 < len(marks) else len(page)
        table = re.search(r"<table.*?</table>", page[mark.end() : end], re.S)
        race = titles.get(" ".join(unescape(mark[1]).split()))
        if table is None or race is None:
            continue
        if race in found:
            raise ValueError(f"{label} {race}: contest printed twice")
        rows = cells(table[0])[0]
        if [c.lower() for c in rows[0][:3]] != ["candidate", "party", "total votes"]:
            raise ValueError(f"{label} {race}: unexpected table")
        *body, last = rows[1:]
        if not body or last[0] != "Vote Totals":
            raise ValueError(f"{label} {race}: no vote totals")
        lines = []
        for name, party, votes, *_ in body:
            lines.append((name if party else f"{name} (write-in)", formatted_count(votes)))
        if sum(v for _, v in lines) != formatted_count(last[2]):
            raise ValueError(f"{label} {race}: candidates do not add up to the printed total")
        found[race] = (lines, None)
    if not found:
        raise ValueError(f"{label}: the page shows no results")
    return found, None
