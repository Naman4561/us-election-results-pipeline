"""Parse one archived snapshot with the current code and publish it as history, in the image.

``deploy adopt-history`` runs this once for each snapshot it adopts (see
``election_pipeline.deployment.adopt``). The publication is frozen like any other but is never the
source's live one. Prints the run report as one JSON line; exits 0 unless the run failed.
"""

import argparse
import json

from election_pipeline.parsers.scope import earlier_snapshot
from election_pipeline.paths import repo_root
from election_pipeline.settings import load_config
from election_pipeline.workflow import run_source

OK = {"succeeded", "already_current"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--status", required=True, choices=("unofficial", "official"))
    parser.add_argument("--after", help="The publication adopted just before this one")
    args = parser.parse_args()
    root = repo_root()
    settings, sources = load_config(root / "config")
    source = sources[args.source]
    if source.dataset != "election_results":
        raise ValueError("Only a results source has history to adopt")
    with earlier_snapshot():
        result = run_source(
            source,
            settings,
            root / "data",
            root=root,
            status=args.status,
            replay_sha256=args.sha256,
            publish_replay=True,
            historical=True,
            after=args.after,
        )
    print(json.dumps(result, default=str), flush=True)
    return 0 if result["outcome"] in OK else 1


if __name__ == "__main__":
    raise SystemExit(main())
