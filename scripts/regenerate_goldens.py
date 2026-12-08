"""Accept a deliberate change to what a source's fixture parses to, in its golden records.

``tests/test_every_source.py`` parses every source's fixture and compares the result with five
records in ``tests/fixtures/registry/``: the SHA-256 of each output file (as it was before the
county FIPS column and the contest-id convention, as it was with the FIPS column, and as it is),
the rows of the eight files whose order moved, and what ``parse_report.read`` says about the
parse (official status, report time, reconciliations). When a parser or a fixture changes on
purpose, this rewrites the entries of the sources named, and the SHA-256 and size that
``tests/fixtures/registry/provenance.json`` keeps for each file, and prints what changed so it can
be read before it is committed::

    python scripts/regenerate_goldens.py --source il_2026_general --note "on 2026-12-05 ..."
    python scripts/regenerate_goldens.py --check      # change nothing; exit 1 if stale
    python scripts/regenerate_goldens.py              # every source (about a minute)

It keeps, as they are, the entries of the files whose order moved in the earlier two records
(they cannot be derived from today's output; the row sets cover them), and it reports, but does
not edit, a row or contest count that no longer matches ``PARSED`` in the test.
The registry record of the election definition has its own tool, ``regenerate_registry_golden.py``.
"""

import argparse
import dataclasses
import hashlib
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

import test_every_source as checks  # noqa: E402

from election_pipeline import parse_report  # noqa: E402

FOLDER = ROOT / "tests/fixtures/registry"
LEDGER = FOLDER / "provenance.json"
COMMAND = "python scripts/regenerate_goldens.py"
# The ledger's key for each record, the record's file, and how a source's entry is derived.
RECORDS = {
    "parse_outputs": "parse_outputs_2026.json",
    "parse_outputs_fips": "parse_outputs_2026_fips.json",
    "parse_outputs_contest_ids": "parse_outputs_2026_contest_ids.json",
    "parse_outputs_row_sets": "parse_outputs_2026_row_sets.json",
    "readings": "readings_2026.json",
}


def derive(source_id, report, current):
    """Each record's entry for one source, from its parse; ``current`` holds the records now."""
    moved = current["parse_outputs_row_sets"].get(source_id, {})

    def keep_moved(name, found):
        # The earlier two records are of the files before their rows moved; the row sets cover them.
        old = current["parse_outputs"].get(source_id, {}) if name == "parse_outputs" else None
        if name == "parse_outputs_fips":
            old = current[name].get(source_id, {})
        return {k: old[k] if old and k in moved and k in old else v for k, v in found.items()}

    entries = {
        "parse_outputs": keep_moved("parse_outputs", checks.legacy_hashes(report)),
        "parse_outputs_fips": keep_moved(
            "parse_outputs_fips", checks.hashes(report, fips=False, ids=True)
        ),
        "parse_outputs_contest_ids": {
            name: digest
            for name, digest in report["output_sha256"].items()
            if (source_id, name) not in checks.TIMED
        },
        "readings": dataclasses.asdict(parse_report.read(report)),
    }
    if moved:
        entries["parse_outputs_row_sets"] = {
            name: checks.row_set(report["output_dir"], name, ids=True) for name in moved
        }
    return {
        key: dict(sorted(value.items())) if key != "readings" else value
        for key, value in entries.items()
    }


def load(name):
    return json.loads((FOLDER / name).read_text(encoding="utf-8"))


def render(data):
    """A record as the files hold it, with LF line endings."""
    return json.dumps(data, indent=1) + "\n"


def lf(raw):
    return raw.replace(b"\r\n", b"\n")


def run(source_ids):
    """The new records, and the (record, source, file) of each entry that differs from today's."""
    current = {key: load(name) for key, name in RECORDS.items()}
    new = {key: dict(value) for key, value in current.items()}
    changes, counts = [], []
    for source_id in source_ids:
        with tempfile.TemporaryDirectory() as directory:
            _, report = checks.parsed(source_id, Path(directory))
            if report["outcome"] != "parsed":
                raise SystemExit(f"{source_id} did not parse: {report.get('error', report)}")
            found = derive(source_id, report, current)
            counts.append((source_id, (report["output_rows"], report["contest_count"])))
        for key, entry in found.items():
            before = current[key].get(source_id)
            if before != entry:
                new[key][source_id] = entry
                changes.extend(difference(key, source_id, before, entry))
    for key in new:
        new[key] = dict(sorted(new[key].items()))
    return new, changes, counts


def difference(key, source_id, before, after):
    before = before or {}
    for name in sorted(before.keys() | after.keys()):
        if before.get(name) != after.get(name):
            yield key, source_id, name


def stale_ledger(texts):
    """Ledger entries that do not record the SHA-256 and size of the record they name."""
    ledger = json.loads(LEDGER.read_text(encoding="utf-8"))
    for key, name in RECORDS.items():
        raw = texts[key].encode()
        entry = ledger[key]
        if (entry["sha256"], entry["bytes"]) != (hashlib.sha256(raw).hexdigest(), len(raw)):
            yield key


def write(new, changes, note):
    ledger = json.loads(LEDGER.read_text(encoding="utf-8"))
    for key, name in RECORDS.items():
        text = render(new[key])
        path = FOLDER / name
        if lf(path.read_bytes()) == text.encode():
            continue
        crlf = b"\r\n" in path.read_bytes()
        path.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode())
        entry = ledger[key]
        entry["sha256"] = hashlib.sha256(text.encode()).hexdigest()
        entry["bytes"] = len(text.encode())
        if note and note not in entry["made"]:
            entry["made"] += "; " + note
    raw = LEDGER.read_bytes()
    out = render(ledger)
    LEDGER.write_bytes((out.replace("\n", "\r\n") if b"\r\n" in raw else out).encode())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--source", action="append", help="a source id (repeat); default: all")
    parser.add_argument("--check", action="store_true", help="change nothing; exit 1 if stale")
    parser.add_argument("--note", help="a sentence to add to the history of each file changed")
    args = parser.parse_args(argv)
    ids = args.source or sorted(checks.SNAPSHOTS)
    unknown = [i for i in ids if i not in checks.SNAPSHOTS]
    if unknown:
        raise SystemExit("not a results source with a fixture: " + ", ".join(unknown))
    new, changes, counts = run(ids)
    texts = {key: render(new[key]) for key in RECORDS}
    for source_id, found in counts:
        if checks.PARSED.get(source_id) != found:
            print(f"PARSED[{source_id!r}] is {checks.PARSED.get(source_id)}; the parse is {found}")
    problems = [f"{key}: {source_id}/{name}" for key, source_id, name in changes]
    problems += [f"the ledger does not record {key}" for key in stale_ledger(texts)]
    if args.check:
        print("\n".join(problems) or "up to date")
        if problems:
            print(f"run: {COMMAND}")
        return 1 if problems else 0
    for line in problems[:60]:
        print(line)
    if len(problems) > 60:
        print(f"... and {len(problems) - 60} more")
    write(new, changes, args.note)
    print(
        f"{len(changes)} entr(ies) changed; read them, then commit the records with their ledger."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
