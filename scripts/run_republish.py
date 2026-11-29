"""Publish one source's live snapshot again if older code made it, inside the release image.

The worker runs this for each source it does not collect (see ``election_pipeline.republish``).
Prints the run report as one JSON line; exits 0 unless the run failed.
"""

import argparse
import json
from pathlib import Path

from election_pipeline.database import connection_settings
from election_pipeline.republish import republish
from election_pipeline.settings import load_config
from election_pipeline.storage import utc_now

OK = {"succeeded", "already_current", "locked"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    settings, sources = load_config(root / "config")
    try:
        report = republish(
            root, sources[args.source], settings, root / "data", connection_settings()
        )
    except Exception as error:
        report = {
            "source_id": args.source,
            "outcome": "failed",
            "error": str(error),
            "finished_at": utc_now(),
        }
    print(json.dumps(report, sort_keys=True, default=str), flush=True)
    return 0 if report["outcome"] in OK else 1


if __name__ == "__main__":
    raise SystemExit(main())
