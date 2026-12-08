"""Prepare New Jersey's hand-saved county originals for ``deploy import-county``.

An alias, so the path production calls keeps working: the command is
``election_pipeline.commands.nj_saved_receipts`` (``election tools nj-saved-receipts``).
"""

import sys
from pathlib import Path

# Runs from a checkout with nothing installed (the pre-commit hook, a release before its venv).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from election_pipeline.commands.nj_saved_receipts import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
