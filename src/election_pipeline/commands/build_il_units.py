"""Write Illinois's authority units (``tables/il-units-county.json``) from a stored import zip.

This is the contract of the authorities' own sites, kept for the next election night; the State
Board's canvass has its own (``build-il-sbe-units``, ``tables/il-units.json``).

Illinois's election authorities were collected by hand into import zips (``results.zip`` with a
``manifest.json``; ``scripts/il_bundle.py``, ``parsers/il.py``). The county bundle needs each
authority as a unit: how its results come in, the format that reads them, the report kind and
the members that hold its files. Everything but a poll rule is in the import's manifest, so the
table is built from it, the same way each time:

    PYTHONPATH=src python scripts/build_il_units.py IMPORT_ZIP [--output PATH]

IMPORT_ZIP is a stored import (the file in ``raw/IL/.../il_2026_general/``, which holds
``results.zip``) or an import zip itself.

A unit's ``acquisition`` is how it enters the bundle:

- ``poll``: a machine-read report at an address the collector fetches (a Clarity site, a
  platinumelectionresults.com, pollresults.net, GBS, livevoterturnout or Enhanced Voting
  page, Chicago's results form). An authority's canvass is final, so a canvassed unit is read
  once (``poll: once``) and not fetched again; an unofficial one is polled for as long as the
  authority may replace it.
- ``review``: a report no reader takes, saved by the operator with a signed review of its counts
  (a report in parts is a unit of several files). An authority the import does not hold yet is
  a reviewed unit too: its member name is a label (``.pdf``), whatever file is saved for it.

A member's name is the unit's key and the file's role; the file's original name is not kept.
"""

import argparse
import io
import json
import re
import zipfile
from pathlib import Path

from election_pipeline.parsers.il import CITIES
from election_pipeline.parsers.rosters import ROSTERS
from election_pipeline.paths import repo_root

ROOT = repo_root()
OUTPUT = ROOT / "config/elections/2026-general/tables/il-units-county.json"
CHICAGO_PAGE = "https://chicagoelections.gov/elections/results/42"
CHICAGO_FORM = {
    "page": CHICAGO_PAGE,
    "token": "form_build_id",
    "field": "contest",
    "fields": {
        "election_id": "42",
        "ward": "",
        "precinct": "",
        "form_id": "election_results_form",
        "submit": "Submit",
        "homepage": "",
        "_triggering_element_name": "submit",
        "_triggering_element_value": "Submit",
        "_drupal_ajax": "1",
    },
}
SUFFIX = {
    "pollresults": "html",
    "livevoterturnout": "html",
    "gbs": "json",
    "enhanced_voting": "json",
}


def key_of(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def manifest_of(path):
    with zipfile.ZipFile(path) as archive:
        inner = (
            zipfile.ZipFile(io.BytesIO(archive.read("results.zip")))
            if "results.zip" in archive.namelist()
            else archive
        )
        return json.loads(inner.read("manifest.json"))["authorities"]


def clarity_files(key, entry):
    """A Clarity site's files: its version pointer, and the two documents found under the version
    the pointer names. The site's address names the version it was saved under."""
    url = entry["files"][0]["url"]
    match = re.fullmatch(
        r"(https://[^/]+/(?:IL|WRC)/[A-Za-z_]{1,40}/[0-9]{1,9})/[0-9]{1,9}/json/en/\w+\.json", url
    )
    if not match:
        raise ValueError(f"{key}: unexpected Clarity address {url}")
    return [
        {
            "role": "pointer",
            "member": f"{key}.version",
            "url": f"{match[1]}/current_ver.txt",
            "pointer": True,
        },
        {
            "role": "settings",
            "member": f"{key}.settings.json",
            "path": "json/en/electionsettings.json",
        },
        {"role": "summary", "member": f"{key}.summary.json", "path": "json/en/summary.json"},
    ]


def unit_of(name, county, entry):
    key = key_of(name)
    unit = {"key": key, "name": name, "county": county}
    if entry is None:
        # Not collected yet: the unit waits for a report saved by the operator.
        return {**unit, "acquisition": "review", "format": "review", "report": "unofficial",
                "member": f"{key}.pdf"}  # fmt: skip
    kind = entry["format"]
    unit.update(
        acquisition="review" if kind == "review" else "poll",
        format=kind,
        report=entry["report"],
    )
    files = entry["files"]
    if kind == "review":
        if len(files) == 1:
            unit["member"] = f"{key}{Path(files[0]['file']).suffix.lower()}"
        else:
            unit["files"] = [
                {"role": f"part{n}", "member": f"{key}.part{n}{Path(f['file']).suffix.lower()}"}
                for n, f in enumerate(files, 1)
            ]
        return unit
    if kind == "clarity":
        unit["site"] = entry["site"]
        unit["files"] = clarity_files(key, entry)
    elif kind == "platinum":
        unit["files"] = [
            {"role": f["role"], "member": f"{key}.{f['role']}.html", "url": f["url"]} for f in files
        ]
    elif kind == "chicago":
        unit["form"] = CHICAGO_FORM
        unit["files"] = [
            {
                "role": f["role"],
                "member": f"{key}.{f['role'].lower()}.json",
                "url": f"{CHICAGO_PAGE}?ajax_form=1",
                "contest": f["contest"],
            }
            for f in files
        ]
    else:
        unit["member"] = f"{key}.{SUFFIX[kind]}"
        unit["url"] = files[0]["url"]
    if entry["report"] == "canvassed":
        unit["poll"] = "once"
    return unit


def build(path):
    manifest = manifest_of(path)
    roster = ROSTERS["IL"]["IL-US-SEN-2"]["counties"]
    authorities = {**{c: c for c in roster}, **CITIES}
    units = [
        unit_of(name, county, manifest.get(name)) for name, county in sorted(authorities.items())
    ]
    extra = sorted(set(manifest) - set(authorities))
    if extra:
        raise ValueError(f"the import holds authorities Illinois does not have: {extra}")
    return {
        "provenance": (
            "Built by scripts/build_il_units.py from the import zip of Illinois's election "
            "authorities stored in production (manifest: each authority's format, report kind "
            "and files); an authority the import does not hold is a reviewed unit that waits "
            "for a saved report."
        ),
        "state": "IL",
        "election_date": "2026-11-03",
        "compatible_policy_sha256": [],
        "counties": units,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("import_zip", type=Path)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    table = build(args.import_zip)
    args.output.write_text(json.dumps(table, indent=1) + "\n", encoding="utf-8", newline="\n")
    kinds = {}
    for unit in table["counties"]:
        kind = (unit["acquisition"], unit["format"])
        kinds[kind] = kinds.get(kind, 0) + 1
    print(f"{len(table['counties'])} authorities: {kinds}")


if __name__ == "__main__":
    main()
