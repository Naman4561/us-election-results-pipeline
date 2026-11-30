"""Back up production to S3 and rehearse restoration from a fresh download.

An alias, so the path production calls keeps working: the command is
``election_pipeline.commands.production_recovery`` (``election recover production``).
"""

import sys
from pathlib import Path

# Runs from a checkout with nothing installed (the pre-commit hook, a release before its venv).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from election_pipeline.commands.production_recovery import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
