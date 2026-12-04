"""Parse one archived snapshot with the current code and publish it as history, in the image.

An alias, so the path the deployment calls keeps working: the command is
``election_pipeline.commands.run_adopt`` (``election production run-adopt``).
"""

import sys
from pathlib import Path

# Runs from a checkout with nothing installed (the pre-commit hook, a release before its venv).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from election_pipeline.commands.run_adopt import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
