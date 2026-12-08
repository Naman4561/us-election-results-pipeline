"""Where the repository (or a staged release) is, for commands that read its config, migrations,
maps and other files beside the package.

The commands used to find it from their own place in ``scripts/``; they live in the package now,
so this finds the directory that holds ``pyproject.toml`` and ``scripts`` above this file, or the
one ``ELECTION_ROOT`` names.
"""

import os
from functools import lru_cache
from pathlib import Path


@lru_cache
def repo_root() -> Path:
    named = os.environ.get("ELECTION_ROOT")
    if named:
        return Path(named).resolve()
    for parent in Path(__file__).resolve().parents:
        if (parent / "pyproject.toml").is_file() and (parent / "scripts").is_dir():
            return parent
    raise RuntimeError("The repository root was not found; set ELECTION_ROOT")
