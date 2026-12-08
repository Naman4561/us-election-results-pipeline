"""Create a dedicated local reader and save its generated password to .env.dashboard.

An alias, so the path production calls keeps working: the command is
``election_pipeline.commands.setup_dashboard_user`` (``election production setup-dashboard-user``).
"""

import sys
from pathlib import Path

# Runs from a checkout with nothing installed (the pre-commit hook, a release before its venv).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from election_pipeline.commands.setup_dashboard_user import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
