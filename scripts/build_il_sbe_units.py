"""Write Illinois's units for the State Board of Elections' canvass (``tables/il-units.json``).

An alias, so the path a release's docs name keeps working: the command is
``election_pipeline.commands.build_il_sbe_units`` (``election tools build-il-sbe-units``).
"""

import sys
from pathlib import Path

# Runs from a checkout with nothing installed (the pre-commit hook, a release before its venv).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from election_pipeline.commands.build_il_sbe_units import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
