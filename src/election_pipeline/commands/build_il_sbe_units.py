"""Write Illinois's units for the State Board of Elections' canvass (``tables/il-units.json``).

After the election each county's official canvass is on the State Board's county results page
(``ElectionVoteTotalsCounty.aspx``). That page is a form: choosing a county posts the form back,
with the page's own tokens, and the answer shows that county's results. Each of the 102 counties
is a unit read from its answer (format ``sbe``) and read once, the canvass being final. The city
commissions have no unit: their votes are in their county's. The county the page shows when it is
first fetched (Adams) is read from that plain request, because a posted form that asks for the
county already shown answers with no results.

The table is built from one saved copy of the page, so that it is the same each time:

    PYTHONPATH=src python scripts/build_il_sbe_units.py PAGE [--output PATH]

PAGE is the county results page as first fetched (a ``.html`` or ``.html.gz`` file; the copy in
``tests/fixtures/illinois_sbe/ADAMS.html.gz`` is one). Its jurisdiction list gives each county's
value in the form, and its election list the 2026 General Election's.
"""

import argparse
import gzip
import html
import json
import re
from pathlib import Path

from election_pipeline.parsers.il import BASE_RACE, key_of
from election_pipeline.parsers.rosters import ROSTERS
from election_pipeline.paths import repo_root

OUTPUT = repo_root() / "config/elections/2026-general/tables/il-units.json"
PAGE = "https://www.elections.il.gov/electionoperations/ElectionVoteTotalsCounty.aspx?ID=sejIrI%2bQmww%3d"
ELECTIONS = "ctl00$ContentPlaceHolder1$ddlElections"
JURISDICTIONS = "ctl00$ContentPlaceHolder1$ddlJurisdictions"
TOKENS = ["__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION"]
MAX_BYTES = 3_000_000  # the largest county page (Cook's) is about 1.6 MB


def read_page(path):
    raw = Path(path).read_bytes()
    return (gzip.decompress(raw) if str(path).endswith(".gz") else raw).decode("utf-8")


def options(markup, control):
    """[(value, text, selected)] of the options of the select whose id ends in ``control``."""
    block = re.search(r"<select[^>]*" + control + r".*?</select>", markup, re.S)[0]
    return [
        (value, html.unescape(text).strip(), selected)
        for tag, text in re.findall(r"(<option[^>]*>)([^<]*)<", block)
        for value, selected in [(re.search(r'value="([^"]*)"', tag)[1], "selected=" in tag)]
    ]


def letters(name):
    return re.sub(r"[^A-Z]", "", name.upper())


def build(markup):
    election = next(v for v, text, chosen in options(markup, "ddlElections") if chosen)
    if next(t for v, t, c in options(markup, "ddlElections") if c) != "2026 GENERAL ELECTION":
        raise ValueError("The page does not show the 2026 General Election")
    state = re.search(r'name="MenuTabContainer_ClientState"[^>]*value="([^"]*)"', markup)
    shown = [(v, t) for v, t, chosen in options(markup, "ddlJurisdictions") if chosen]
    if len(shown) != 1:
        raise ValueError("The page shows one county")
    by_name = {letters(t): v for v, t, _ in options(markup, "ddlJurisdictions")}
    counties = sorted(ROSTERS["IL"][BASE_RACE]["counties"])
    if missing := [c for c in counties if letters(c) not in by_name]:
        raise ValueError(f"The page does not list {missing}")
    units = []
    for name in counties:
        value, key = by_name[letters(name)], key_of(name)
        unit = {
            "key": key,
            "name": name,
            "county": name,
            "acquisition": "poll",
            "format": "sbe",
            "report": "canvassed",
            "poll": "once",
        }
        if value == shown[0][0]:
            units.append({**unit, "member": f"{key}.html", "url": PAGE, "max_bytes": MAX_BYTES})
            continue
        form = {
            "page": PAGE,
            "shared": True,
            "token": TOKENS,
            "field": JURISDICTIONS,
            "value": value,
            "fields": {
                "__EVENTTARGET": JURISDICTIONS,
                "__EVENTARGUMENT": "",
                ELECTIONS: election,
                "MenuTabContainer_ClientState": html.unescape(state[1]),
            },
        }
        files = [{"role": "page", "member": f"{key}.html", "url": PAGE, "max_bytes": MAX_BYTES}]
        units.append({**unit, "form": form, "files": files})
    return {
        "provenance": (
            "Built by scripts/build_il_sbe_units.py from the Illinois State Board of Elections' "
            "county results page (tests/fixtures/illinois_sbe/ADAMS.html.gz): each county's value "
            "in the page's form and the 2026 General Election's. A county's unit is its page after "
            "the form is posted for it; the county the page first shows is read from the plain "
            "request."
        ),
        "state": "IL",
        "election_date": "2026-11-03",
        "compatible_policy_sha256": [],
        "counties": units,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("page", type=Path)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    table = build(read_page(args.page))
    args.output.write_text(json.dumps(table, indent=1) + "\n", encoding="utf-8", newline="\n")
    plain = sum("form" not in u for u in table["counties"])
    print(
        f"{len(table['counties'])} counties: {len(table['counties']) - plain} posted, {plain} plain"
    )


if __name__ == "__main__":
    main()
