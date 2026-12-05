"""Replay archived files into checked CSV snapshots; parsing never makes HTTP requests."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import tempfile
import uuid
import zipfile
from contextlib import nullcontext
from pathlib import Path

from election_pipeline.checks import validate_payload
from election_pipeline.identity import parse_code_hash
from election_pipeline.parsers.readers import integer, records
from election_pipeline.settings import CollectorSettings, Source
from election_pipeline.storage import ArchiveStore, atomic_json, file_hash, utc_now


def reference_check(path, source, totals, limit):
    """Compare complete contest/choice totals; origin and timing need human verification."""
    expected = {}

    for key, values in totals.items():
        pair = (key[2], key[3])  # contest_results.csv key: ..., contest_id, choice
        expected[pair] = expected.get(pair, 0) + values[-1]

    actual = {}
    columns = ("election_date", "contest_id", "choice", "total_votes")

    with path.open(encoding="utf-8-sig", newline="") as handle:
        for line, row in records(handle, columns, ",", limit):
            if row["election_date"] != source.election_date:
                raise ValueError(f"Reference line {line}: wrong election date")

            key = (row["contest_id"], row["choice"])

            if key in actual:
                raise ValueError(f"Reference line {line}: duplicate contest/choice")

            actual[key] = integer(row["total_votes"], f"Reference line {line}")

    differences = [
        {
            "contest_id": key[0],
            "choice": key[1],
            "parsed": expected.get(key),
            "reference": actual.get(key),
        }
        for key in sorted(expected.keys() | actual.keys())
        if expected.get(key) != actual.get(key)
    ]

    return {
        "status": "mismatch" if differences else "matched",
        "differences": differences,
        "scope": "complete totals for all configured contests, including write-ins",
        "origin_and_publication_timing": "not verified automatically",
    }


HANDLED = (OSError, ValueError, KeyError, TypeError, csv.Error, zipfile.BadZipFile)


def era_of(archive, source):
    """The format era a stored archive is read as (parsers/eras.py), or None: the current format,
    a certified file, or a live parse, which never reads an era."""
    from election_pipeline.parsers import certified, eras
    from election_pipeline.states import state_adapter

    if certified.member(archive):
        return None
    return eras.resolve(state_adapter(source.state).parser, archive)


def _parse(archive, source, settings, output, stats, reference):
    from election_pipeline.parsers import certified, eras
    from election_pipeline.states import parser_for, state_adapter

    # A certified snapshot holds the state's certified file, not the feed's members.
    name = certified.member(archive)
    era = None
    if name:
        parser = certified.parser_for(source, name)
        stats.update(certified_file=name)
    else:
        # A stored archive is checked as the source was defined when it was collected, where a
        # parser says the definition has changed since (New Jersey: an import zip, then a bundle)
        # or keeps an era for it (parsers/eras.py: live collection reads the current format only).
        module = state_adapter(source.state).parser
        era = era_of(archive, source)
        stored = getattr(module, "stored_source", None)
        if era:
            checked = era.source(source)
            stats.update(format_era=era.name)
        else:
            checked = stored(archive, source) if stored else source
        validate_payload(archive, checked, settings)
        parser = era.parse if era and era.parse else parser_for(source)
    try:
        if name:
            return parser(archive, name, source, settings, output, stats, reference)
        with eras.reading_as(era):
            return parser(archive, source, settings, output, stats, reference)
    except HANDLED:
        raise
    except Exception as error:
        # An unexpected document shape (a missing line, element or attribute) is a failed
        # validation of that snapshot, reported like any other, not a crashed run.
        raise ValueError(f"Unexpected {type(error).__name__} while parsing: {error}") from error


def parse_source(
    source: Source,
    settings: CollectorSettings,
    data_dir: Path,
    *,
    sha256: str | None = None,
    reference: Path | None = None,
    rereading: bool = False,
) -> dict:
    """``rereading``: the snapshot is a stored one, accepted when it was collected (a replay or a
    reproduction): it may be read by an older format era's reader (parsers/eras.py)."""
    from election_pipeline.parsers import eras

    with eras.rereading() if rereading else nullcontext():
        return _parse_source(source, settings, data_dir, sha256=sha256, reference=reference)


def _parse_source(
    source: Source,
    settings: CollectorSettings,
    data_dir: Path,
    *,
    sha256: str | None = None,
    reference: Path | None = None,
) -> dict:
    store = ArchiveStore(data_dir, source)
    report = {"source_id": source.source_id, "started_at": utc_now()}

    try:
        if sha256 is None:
            state = store.read_state()

            if state.get("url") != source.url or not state.get("sha256"):
                raise ValueError("No collected snapshot for this source URL; collect it first")

            sha256 = state["sha256"]

        archive = store.archive_path(sha256)

        if file_hash(archive) != sha256:
            raise ValueError("Raw archive SHA-256 mismatch")

        identity = {
            "raw_sha256": sha256,
            "source_signature": source.signature(settings),
            "code_sha256": parse_code_hash(source.state),
            "reference_sha256": file_hash(reference) if reference is not None else None,
        }
        # An old era's reading of a snapshot is never taken for the current format's: the era is
        # in the name of the parsed folder, not in the identity (the loader accepts these four).
        era = era_of(archive, source)
        keyed = {**identity, **({"format_era": era.name} if era else {})}
        run = hashlib.sha256(json.dumps(keyed, sort_keys=True).encode()).hexdigest()
        parent = store.root / "parsed" / source.source_id
        parent.mkdir(parents=True, exist_ok=True)
        target = parent / f"{sha256[:16]}-{run[:16]}"

        if target.exists():
            previous = json.loads((target / "report.json").read_text(encoding="utf-8"))

            if previous["identity"] != identity:
                raise ValueError("Parsed output identity collision")

            for name, digest in previous["output_sha256"].items():
                if file_hash(target / name) != digest:
                    raise ValueError(f"Existing parsed output is corrupt: {name}")

            return {
                **previous,
                "outcome": "already_parsed",
                "output_dir": str(target),
            }

        report.update(
            identity=identity,
            election_date=source.election_date,
            dataset=source.dataset,
            source_url=source.url,
            raw_archive=store.relative(archive),
            parser_contract_version=2,
        )

        with tempfile.TemporaryDirectory(prefix=".parse-", dir=parent) as temporary:
            output = Path(temporary) / "snapshot"
            output.mkdir()
            stats = {}

            _parse(archive, source, settings, output, stats, reference)
            report.update(stats)

            report.update(
                outcome="parsed",
                finished_at=utc_now(),
                output_sha256={path.name: file_hash(path) for path in sorted(output.glob("*.csv"))},
            )

            if file_hash(archive) != sha256 or (
                reference is not None and file_hash(reference) != identity["reference_sha256"]
            ):
                raise ValueError("An input changed during parsing")

            atomic_json(output / "report.json", report)
            os.rename(output, target)

        return {**report, "output_dir": str(target)}

    except HANDLED as error:
        report.update(
            outcome="validation_failed",
            error=str(error),
            finished_at=utc_now(),
        )

        path = store.root / "reports" / "parsing" / source.source_id / f"{uuid.uuid4().hex}.json"

        atomic_json(path, report)
        return {**report, "report_path": str(path)}
