"""Write Wisconsin's county units (``tables/wi-units.json``) from a stored import zip.

Wisconsin's counties were collected by hand into import zips (``results.zip`` with a
``manifest.json``; ``parsers/wi.py``). The county bundle needs each county as a unit: how
its results come in, the format that reads them, the report kind and the member that holds
its file. Everything but the unit's address and its poll rule is in the import's manifest,
so the table is built from it, the same way each time:

    python scripts/build_wi_units.py IMPORT_ZIP [--output PATH]

IMPORT_ZIP is a stored import (the file in ``raw/WI/.../wi_2026_general/``, which holds
``results.zip``) or an import zip itself.

A unit's ``acquisition`` is how it enters the bundle:

- ``poll``: a machine-read report at an address (``url``) the collector fetches. A county's
  canvass is final, so a canvassed unit is read once (``poll: once``) and not fetched again;
  an unofficial one is polled for as long as the county may replace it.
- ``saved``: a machine-read report whose county does not post an address the collector may
  use, saved by the operator.
- ``review``: a report no reader takes, with a signed review of its counts (saved by the
  operator; a report in parts is a unit of several files).

``ADDRESSES`` are the addresses the polled units are fetched from, checked on 2026-11-29: each
returned the file the import holds (Oneida's page differs only in markup), and Ozaukee's moved
from co.ozaukee.wi.us to www.ozaukeecounty.gov.
"""

import argparse
import io
import json
import re
import zipfile
from pathlib import Path

from election_pipeline.paths import repo_root

ROOT = repo_root()
OUTPUT = ROOT / "config/elections/2026-general/tables/wi-units.json"
# The address a polled unit is fetched from where the import recorded another.
ADDRESSES = {
    "Ozaukee": (
        "https://www.ozaukeecounty.gov/DocumentCenter/View/27768/November-3-2026---Summary"
    ),
}
LIMIT = 8_000_000  # county_bundle.REPORT_BYTES


def key_of(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def manifest_of(path):
    with zipfile.ZipFile(path) as archive:
        inner = (
            zipfile.ZipFile(io.BytesIO(archive.read("results.zip")))
            if "results.zip" in archive.namelist()
            else archive
        )
        return json.loads(inner.read("manifest.json"))["counties"], {
            n: i.file_size for n, i in ((i.filename, i) for i in inner.infolist())
        }


def build(path):
    manifest, sizes = manifest_of(path)
    units = []
    for name, entry in sorted(manifest.items()):
        key = key_of(name)
        reader = entry["format"] != "review"
        url = ADDRESSES.get(name) or entry["url"]
        polled = reader and url.startswith(("https://", "http://"))
        unit = {
            "key": key,
            "name": name,
            "acquisition": "poll" if polled else "saved" if reader else "review",
            "format": entry["format"],
            "report": entry["report"],
        }
        parts = entry.get("parts")
        files = parts or [{"file": entry["file"]}]
        members = []
        for number, part in enumerate(files, 1):
            suffix = Path(part["file"]).suffix.lower()
            member = f"{key}{suffix}" if not parts else f"{key}.part{number}{suffix}"
            members.append((member, sizes[part["file"]]))
        if parts:
            unit["files"] = [
                {
                    "role": f"part{n}",
                    "member": member,
                    **({"max_bytes": 16_000_000} if size > LIMIT else {}),
                }
                for n, (member, size) in enumerate(members, 1)
            ]
        else:
            unit["member"] = members[0][0]
            if members[0][1] > LIMIT:
                unit["max_bytes"] = 16_000_000
        if polled:
            unit["url"] = url
            if entry["report"] == "canvassed":
                unit["poll"] = "once"
        units.append(unit)
    return {
        "provenance": (
            "Built by scripts/build_wi_units.py from the import zip of the 72 county reports "
            "stored in production on 2026-11-29 (manifest: each county's format, report kind and "
            "file); polled addresses checked the same day."
        ),
        "state": "WI",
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
        kinds[unit["acquisition"]] = kinds.get(unit["acquisition"], 0) + 1
    print(f"{len(table['counties'])} counties: {kinds}")


if __name__ == "__main__":
    main()
