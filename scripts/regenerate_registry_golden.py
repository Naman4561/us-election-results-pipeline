"""Accept a deliberate change to the election definition in its golden record.

``tests/fixtures/registry/registry_2026.json`` is the 2026 definition as it was meant to be
(every state's and source's settings, how each source is acquired): ``tests/test_elections.py``
fails when ``config/elections/2026-general`` stops reproducing it, so a change is never silent.
When the change is intended (a source moves from manual to http, a setting is added), this
rewrites the record from the definition and the SHA-256 and size that the fixture ledger
(``tests/fixtures/registry/provenance.json``) keeps for it, in one step, and prints what
changed so it can be read before it is committed::

    python scripts/regenerate_registry_golden.py --note "on 2026-12-03 Arizona became http"
    python scripts/regenerate_registry_golden.py --check     # change nothing; exit 1 if stale

``--note`` adds a sentence to the ledger's ``made`` history. It is for a change worth telling.
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from election_pipeline.elections import describe, load  # noqa: E402

GOLDEN = ROOT / "tests/fixtures/registry/registry_2026.json"
LEDGER = GOLDEN.with_name("provenance.json")
COMMAND = "python scripts/regenerate_registry_golden.py"
# The record's own entry is the ledger's top level (one space of indent); nested entries
# (parse outputs and the like) have their own and are not touched.
HASH = re.compile(r'(?m)^ "sha256": "[0-9a-f]{64}",\n "bytes": \d+,$')
MADE = re.compile(r'(?m)^ "made": "(.*)",$')


def render():
    """The definition as the record holds it, with LF line endings."""
    return json.dumps(describe(load()), indent=1) + "\n"


def lf(raw):
    return raw.replace(b"\r\n", b"\n")


def differences(old, new, path=""):
    """(path, old, new) for each leaf that differs between two parsed records."""
    if isinstance(old, dict) and isinstance(new, dict):
        for key in sorted(old.keys() | new.keys(), key=str):
            where = f"{path}/{key}" if path else str(key)
            if key not in old:
                yield where, "(absent)", new[key]
            elif key not in new:
                yield where, old[key], "(absent)"
            else:
                yield from differences(old[key], new[key], where)
    elif old != new:
        yield path, old, new


def stale():
    """What is out of step: the record against the definition, and the ledger against the record."""
    problems = []
    current = lf(GOLDEN.read_bytes())
    if current != render().encode():
        problems.append("the golden record is not what the definition describes")
    # The ledger records the file as it is (test_fixtures checks that), not as it should be.
    recorded = lf(LEDGER.read_bytes()).decode()
    entry = f' "sha256": "{hashlib.sha256(current).hexdigest()}",\n "bytes": {len(current)},'
    if entry not in recorded:
        problems.append("the ledger does not record the golden record's SHA-256 and size")
    return problems


def regenerate(note=None):
    """Rewrite the record and its ledger entry; return the (path, old, new) changes."""
    wanted = render().encode()
    old = json.loads(GOLDEN.read_text(encoding="utf-8"))
    changes = list(differences(old, json.loads(wanted)))
    # A file keeps the line endings it has (a Windows checkout); the ledger is of the LF form.
    crlf = b"\r\n" in GOLDEN.read_bytes()
    GOLDEN.write_bytes(wanted.replace(b"\n", b"\r\n") if crlf else wanted)
    raw = LEDGER.read_bytes()
    crlf = b"\r\n" in raw
    text = lf(raw).decode()
    entry = f' "sha256": "{hashlib.sha256(wanted).hexdigest()}",\n "bytes": {len(wanted)},'
    if len(HASH.findall(text)) != 1:
        raise SystemExit("the ledger has no single top-level SHA-256 entry for the record")
    text = HASH.sub(lambda _: entry, text)
    if note:
        found = MADE.search(text)
        if not found:
            raise SystemExit("the ledger has no top-level 'made' line to add the note to")
        sentence = json.dumps(note)[1:-1]
        if sentence not in found[1]:
            text = text[: found.end(1)] + "; " + sentence + text[found.end(1) :]
    LEDGER.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode())
    return changes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="change nothing; exit 1 if stale")
    parser.add_argument("--note", help="a sentence to add to the ledger's history")
    args = parser.parse_args(argv)
    if args.check:
        problems = stale()
        for problem in problems:
            print(problem)
        print("up to date" if not problems else f"run: {COMMAND}")
        return 1 if problems else 0
    changes = regenerate(args.note)
    for path, old, new in changes[:40]:
        print(f"{path}: {json.dumps(old)} -> {json.dumps(new)}")
    if len(changes) > 40:
        print(f"... and {len(changes) - 40} more")
    print(f"{len(changes)} change(s) to {GOLDEN.name}; read them, then commit it with its ledger.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
