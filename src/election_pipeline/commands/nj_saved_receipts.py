"""Prepare New Jersey's hand-saved county originals for ``deploy import-county``.

New Jersey's counties were first imported as one zip (``scripts/nj_bundle.py``), which holds
the originals an operator saved by hand from sites that refuse the collector (Bergen,
Hunterdon, Warren) and a ``sources.json`` that says where each came from and when. Once the
source is a county bundle, those three counties enter it through the generic county intake,
each with a receipt of where its file came from. This tool takes them from that stored zip,
checks each file against its recorded SHA-256, and writes the file and its receipt:

    python scripts/nj_saved_receipts.py --zip RAW_ARCHIVE --out-dir DATA_DIR/county-intake/nj \\
        --saved-by "Naman"

Then, for each county it prints, on the server (the files must be under the data directory):

    sudo "$R/.venv/bin/python" "$R/scripts/deploy.py" import-county --source nj_2026_general \\
        --county bergen --file DATA_DIR/county-intake/nj/bergen.pdf \\
        --review-json DATA_DIR/county-intake/nj/bergen.receipt.json

``--saved-by`` names who saved the originals: the receipt says so. Nothing is imported here.
"""

import argparse
import hashlib
import io
import json
import zipfile
from pathlib import Path

SAVED = ("bergen", "hunterdon", "warren")
ELECTION_DATE = "2026-11-03"
LEGACY = "results.zip"


def prepare(archive, out_dir, saved_by):
    """Write each saved county's file and receipt under ``out_dir``; return the county keys."""
    with zipfile.ZipFile(archive) as outer:
        inner = zipfile.ZipFile(io.BytesIO(outer.read(LEGACY)))
    listing = json.loads(inner.read("sources.json"))
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for county in SAVED:
        member = f"{county}.pdf"
        body, note = inner.read(member), listing[member]
        if hashlib.sha256(body).hexdigest() != note["sha256"]:
            raise ValueError(f"{member} does not match its recorded SHA-256")
        (out_dir / member).write_bytes(body)
        receipt = {
            "state": "NJ",
            "county": county,
            "election_date": ELECTION_DATE,
            "raw_sha256": note["sha256"],
            "source_url": None,
            "observed_at": note["taken_at"],
            "saved_by": saved_by,
            "how": note["source"],
        }
        (out_dir / f"{county}.receipt.json").write_text(
            json.dumps(receipt, indent=2) + "\n", encoding="utf-8"
        )
    return list(SAVED)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", type=Path, required=True, help="the stored NJ import archive")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--saved-by", required=True)
    args = parser.parse_args()
    for county in prepare(args.zip, args.out_dir, args.saved_by):
        print(
            f"deploy.py import-county --source nj_2026_general --county {county} "
            f"--file {args.out_dir / (county + '.pdf')} "
            f"--review-json {args.out_dir / (county + '.receipt.json')}"
        )


if __name__ == "__main__":
    main()
