"""Write Illinois's authority units (``tables/il-units.json``) from a stored import zip.

An alias, so the path production calls keeps working: the command is
``election_pipeline.commands.build_il_units`` (``election tools build-il-units``).
"""

import sys
from pathlib import Path

# Runs from a checkout with nothing installed (the pre-commit hook, a release before its venv).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from election_pipeline.commands.build_il_units import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
