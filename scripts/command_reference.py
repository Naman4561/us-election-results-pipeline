"""Write or check docs/commands.md, the command reference, from the command line itself.

An alias, so the script path keeps working: the command is
``election_pipeline.commands.command_reference`` (``election tools command-reference``).
"""

import sys
from pathlib import Path

# Runs from a checkout with nothing installed (the pre-commit hook, a release before its venv).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from election_pipeline.commands.command_reference import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
