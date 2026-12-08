"""Read and check a county bundle, the zip ``collectors.county_files`` writes for a state whose
results come from many independent county reports (R-006).

A bundle holds a manifest (``source.primary_filename``) and one member per county; its version 3
keeps each accepted report once beside the archive (``storage.member_path``) and leaves its
member empty. Nothing here knows a state: the state's parser module supplies the county
contract and what only it can check.

``parser`` is that module. It defines ``validate_source(source)`` (the county contract, which
lists ``counties`` and the ``compatible_policy_sha256`` of earlier reviewed policies),
``POLICY_SHA256``, ``OPTIONS`` (the bundle options an operator may set, each a boolean),
``COUNTY_CERTIFIED`` and ``CERTIFIED_BYTES`` (a county's final certified report and its size
limit) and ``read_snapshot(raw, county, contract, record)``, which reads a county's accepted
bytes back under its record.
"""

import csv
import hashlib
import json
import re
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from election_pipeline.storage import member_path

REPORT_BYTES = 8_000_000
# The issue of a polled unit that asks to be read once (``"poll": "once"`` in its contract: a
# canvass is final): its first accepted report is kept and the collector never fetches it
# again. It is stale by status, as a certified recap is, because nothing refreshes it.
POLLED_ONCE = "PolledOnce"

# The columns of county_feeds.csv, the unit status a county bundle's parse writes beside its results
# (loaded into landing.unit_status).
STATUS_FIELDS = (
    "source_line",
    "election_date",
    "state",
    "county",
    "county_fips",
    "collection_status",
    "source_url",
    "raw_sha256",
    "last_attempt_at",
    "last_success_at",
    "report_generated_at",
    "report_date",
    "precincts_reporting",
    "precincts_total",
    "absentee_scope",
    "affidavit_scope",
    "write_in_votes",
    "write_in_label",
    "issue",
)

STATUS_AUXILIARY = {
    "county_feeds.csv": (
        ("landing", "unit_status"),
        {
            **{name: "optional" for name in STATUS_FIELDS},
            "county": "text",
            "collection_status": "text",
            "source_line": "int",
            "precincts_reporting": "int",
            "precincts_total": "int",
            "write_in_votes": "int",
            "last_attempt_at": "time",
            "last_success_at": "time",
            "report_generated_at": "time",
        },
        "county_feed_rows",
    )
}


def write_status(output, rows):
    """county_feeds.csv: one row of unit status per county, in STATUS_FIELDS."""
    with (Path(output) / "county_feeds.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, STATUS_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def stamp(value):
    """A county timestamp, which must carry its timezone."""
    if not isinstance(value, str):
        raise ValueError("Missing county timestamp")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.utcoffset() is None:
        raise ValueError("County timestamps require a timezone")
    return result


def unit_sha256(shas):
    """The fingerprint of a unit of several files: one hash over each role's own."""
    return hashlib.sha256(json.dumps(shas, sort_keys=True).encode()).hexdigest()


def unit_files(county):
    """A unit's files, each {role, member, url}; a unit of one file is its own member."""
    if county.get("files"):
        return county["files"]
    return [{"role": None, "member": county["member"], "url": county.get("url")}]


def files_match(county, recorded):
    """Whether a multi-file unit's recorded addresses are the contract's. A file with a ``path``
    is found under the directory of the unit's ``pointer`` file and a version number."""
    files = county["files"]
    pointer = next((f for f in files if f.get("pointer")), None)
    for f in files:
        url = (recorded.get(f["role"]) or {}).get("url")
        if f.get("path"):
            if pointer is None or not url:
                return False
            base = pointer["url"].rsplit("/", 1)[0] + "/"
            tail = "/" + f["path"]
            version = (
                url[len(base) : -len(tail)] if url.startswith(base) and url.endswith(tail) else ""
            )
            if not re.fullmatch(r"[0-9]{1,9}", version):
                return False
        elif url != f.get("url"):
            return False
    return True


def checked_manifest(parser, archive, source, contract):
    entries = archive.infolist()
    if (
        len(entries) > getattr(parser, "MAX_MEMBERS", 100)
        or len({m.filename for m in entries}) != len(entries)
        or sum(m.file_size for m in entries) > 134217728
        or any(
            m.file_size
            > (1_000_000 if m.filename == source.primary_filename else parser.CERTIFIED_BYTES)
            for m in entries
        )
    ):
        raise ValueError("County bundle exceeds archive bounds")
    d = json.loads(archive.read(source.primary_filename))
    # Archives written under an earlier reviewed policy stay replayable.
    allowed = {parser.POLICY_SHA256, *contract["compatible_policy_sha256"]}
    options = d.get("options", {}) if isinstance(d, dict) else {}
    if (
        not isinstance(d, dict)
        or d.get("version") not in (2, 3)
        or not isinstance(d.get("counties"), dict)
        or (d.get("state"), d.get("election_date")) != (source.state, source.election_date)
        or d.get("source_id") != source.source_id
        or d.get("policy_sha256") not in allowed
        or not isinstance(options, dict)
        or not set(options) <= parser.OPTIONS
        or any(type(value) is not bool for value in options.values())
    ):
        raise ValueError("Wrong county bundle identity or unapproved policy")
    stamp(d.get("checked_at"))
    return d


def county_bytes(parser, archive, county, record, external):
    """A county report: inline (version 2) or kept once beside the archive (version 3). A unit
    of several files comes back as {role: bytes}, each kept as its own record says."""
    if county.get("files"):
        recorded = record.get("files")
        files = unit_files(county)
        if not isinstance(recorded, dict) or set(recorded) != {f["role"] for f in files}:
            raise ValueError("A county's files differ from its contract")
        return {
            f["role"]: stored(
                archive,
                f["member"],
                (recorded[f["role"]] or {}).get("raw_sha256"),
                external,
                f.get("max_bytes", REPORT_BYTES),
            )
            for f in files
        }
    limit = county.get("max_bytes", REPORT_BYTES)
    if record.get("issue") == parser.COUNTY_CERTIFIED:
        limit = parser.CERTIFIED_BYTES
    return stored(archive, county["member"], record.get("raw_sha256"), external, limit)


def stored(archive, member, sha256, external, limit):
    """One file: inline in the bundle (version 2), or kept once beside it (version 3)."""
    raw = archive.read(member)
    if not external:
        return raw
    if raw:
        raise ValueError("A version 3 bundle keeps county reports outside the archive")
    path = member_path(Path(archive.filename).parent, sha256)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("County report is missing from the member store")
    return path.read_bytes()


def accepted_county(parser, archive, county, contract, record, checked, external=False):
    if not isinstance(record, dict) or not isinstance(record.get("headers"), dict):
        raise ValueError("Invalid county record")
    raw = county_bytes(parser, archive, county, record, external)
    if county.get("files"):
        shas = {role: hashlib.sha256(body).hexdigest() for role, body in raw.items()}
        if any(shas[role] != record["files"][role].get("raw_sha256") for role in shas) or (
            unit_sha256(shas) != record.get("raw_sha256")
        ):
            raise ValueError("County member fingerprint mismatch")
    elif hashlib.sha256(raw).hexdigest() != record.get("raw_sha256"):
        raise ValueError("County member fingerprint mismatch")
    attempted, succeeded = (
        stamp(record.get("last_attempt_at")),
        stamp(record.get("last_success_at")),
    )
    if (
        succeeded > attempted
        or attempted > checked
        or (record["status"] == "current" and succeeded != attempted)
    ):
        raise ValueError("Inconsistent county check timestamps")
    parsed = parser.read_snapshot(raw, county, contract, record)
    if parsed["report_generated_at"] and stamp(parsed["report_generated_at"]) > checked + timedelta(
        minutes=5
    ):
        raise ValueError("Future county report")
    return county, record, parsed, raw


def previous_counties(parser, archive_path, source):
    """The counties a bundle accepted that still read under the current parser, for the next
    collection to fall back on: {key: (county, record, parsed, raw)}."""
    contract = parser.validate_source(source)
    accepted = {}
    with zipfile.ZipFile(archive_path) as archive:
        manifest = checked_manifest(parser, archive, source, contract)
        checked = stamp(manifest["checked_at"])
        for county in contract["counties"]:
            r = manifest["counties"].get(county["key"], {})
            if not isinstance(r, dict) or r.get("status") not in {"current", "stale"}:
                continue
            try:
                accepted[county["key"]] = accepted_county(
                    parser, archive, county, contract, r, checked, manifest["version"] == 3
                )
            except (ValueError, OSError, KeyError, TypeError, zipfile.BadZipFile):
                continue
    return accepted


def read_bundle(parser, archive_path, source):
    """(contract, manifest, accepted) of a complete bundle, or ValueError."""
    contract = parser.validate_source(source)
    accepted = {}
    with zipfile.ZipFile(archive_path) as archive:
        manifest = checked_manifest(parser, archive, source, contract)
        if set(archive.namelist()) != set(source.expected_members) or set(manifest["counties"]) != {
            c["key"] for c in contract["counties"]
        }:
            raise ValueError("Incomplete county manifest or unexpected bundle members")
        checked = stamp(manifest["checked_at"])
        for county in contract["counties"]:
            r = manifest["counties"][county["key"]]
            if not isinstance(r, dict) or not isinstance(r.get("headers"), dict):
                raise ValueError("Invalid county manifest record")
            status = r.get("status")
            if status not in {"current", "stale", "unavailable", "not_collected"}:
                raise ValueError("Invalid county status")
            if status == "not_collected":
                if (
                    any(f.get("url") for f in unit_files(county))
                    or r.get("url")
                    or r.get("last_attempt_at")
                    or r.get("issue")
                ):
                    raise ValueError("Uncollected county cannot have a source attempt")
            else:
                if stamp(r.get("last_attempt_at")) > checked:
                    raise ValueError("Attempt follows manifest")
                if county.get("files"):
                    recorded = r.get("files") or {}
                    if r.get("status") != "unavailable" and not files_match(county, recorded):
                        raise ValueError("County source identity mismatch")
                elif (
                    county.get("url")
                    and r.get("url") != county["url"]
                    and r.get("issue") != parser.COUNTY_CERTIFIED
                ):
                    raise ValueError("County source identity mismatch")
                if (status == "current") != (r.get("issue") is None):
                    raise ValueError("County status disagrees with its issue")
            if status in {"current", "stale"}:
                accepted[county["key"]] = accepted_county(
                    parser, archive, county, contract, r, checked, manifest["version"] == 3
                )
            elif (
                any(archive.read(f["member"]) for f in unit_files(county))
                or r.get("raw_sha256")
                or r.get("last_success_at")
            ):
                raise ValueError("Unknown county must not contain a count snapshot")
    if not accepted:
        raise ValueError("No accepted county reports")
    if len({r[1]["raw_sha256"] for r in accepted.values()}) != len(accepted):
        raise ValueError("The same report cannot supply multiple counties")
    return contract, manifest, accepted
