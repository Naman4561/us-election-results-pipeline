"""Assemble Illinois's ``results.zip`` for a manual import, and write and sign its reviews.

An alias, so the path production calls keeps working: the command is
``election_pipeline.commands.il_bundle`` (``election tools il-bundle``).
"""

import sys
from pathlib import Path

# Runs from a checkout with nothing installed (the pre-commit hook, a release before its venv).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from election_pipeline.commands.il_bundle import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
