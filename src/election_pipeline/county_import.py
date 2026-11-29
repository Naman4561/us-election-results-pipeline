"""Review-bound county imports; never make HTTP requests or publish to PostgreSQL.

Any state whose results are collected county by county can take a county's report by hand, with
a signed review, when its site refuses the collector. The state's parser module supplies what
only it knows: ``validate_source`` (the county contract), ``read_reviewed`` and
``review_template`` (its review format), ``stamp``, ``previous_counties`` and ``read_bundle``,
``CERTIFIED_BYTES``, ``COUNTY_CERTIFIED`` (a county's final certified report, which only
another can replace), ``OBSERVED_AFTER`` (the earliest observation time) and, for the options
an operator may set, ``check_option``.
"""

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from election_pipeline.checks import validate_payload
from election_pipeline.collectors import county_files
from election_pipeline.pipeline import collector_code_hash
from election_pipeline.states import state_adapter
from election_pipeline.storage import ArchiveStore, utc_now


def parser_of(source):
    parser = state_adapter(source.state).parser
    if not hasattr(parser, "read_reviewed"):
        raise ValueError(f"{source.state} has no county intake")
    return parser


def selected(source, county_key):
    """A reviewed-file county, or an automatic one whose feed has never been accepted (for
    example, a county site that refuses the server). Its reviewed copy must be the report
    at its configured URL, and polling continues: an accepted automatic response replaces
    the manual snapshot.

    Any county may instead take its certified recapitulation (a review with ``certified: true``),
    from wherever it is posted. That is its final count: it replaces an automatic feed's results,
    the county is no longer polled, and only another certified recap can replace it."""
    contract = parser_of(source).validate_source(source)
    county = next((c for c in contract["counties"] if c["key"] == county_key), None)
    if not county:
        raise ValueError(f"Select a configured {state_adapter(source.state).name} county")
    return contract, county


def write_template(source, county_key, file, output):
    contract, county = selected(source, county_key)
    parser = parser_of(source)
    if Path(file).stat().st_size > parser.CERTIFIED_BYTES:
        raise ValueError("Report exceeds file limit")
    review = parser.review_template(source, contract, county, file)
    with Path(output).open("x", encoding="utf-8", newline="\n") as f:
        json.dump(review, f, indent=2)
        f.write("\n")
    return dict(outcome="template_created", county=county_key, path=str(Path(output).resolve()))


def import_county(source, settings, data_dir, county_key, file, review_file):
    contract, county = selected(source, county_key)
    parser = parser_of(source)
    if Path(review_file).stat().st_size > 100_000:
        raise ValueError("Report/review exceeds limit")
    review = json.loads(Path(review_file).read_text(encoding="utf-8-sig"))
    certified = isinstance(review, dict) and review.get("certified") is True
    limit = parser.CERTIFIED_BYTES if certified else county.get("max_bytes", 8_000_000)
    if Path(file).stat().st_size > limit:
        raise ValueError("Report/review exceeds limit")
    raw = Path(file).read_bytes()
    parsed = parser.read_reviewed(raw, county, contract, review)
    observed = parser.stamp(review["observed_at"])
    if observed > datetime.now(timezone.utc) + timedelta(minutes=5) or observed < parser.stamp(
        parser.OBSERVED_AFTER
    ):
        raise ValueError("Unsupported observation time")
    store = ArchiveStore(Path(data_dir), source)
    with store.lock():
        state = store.read_state()
        previous = store.cached_archive(state)
        if previous is None:
            raise ValueError("Collect the source once before importing county files")
        accepted = parser.previous_counties(previous, source)
        if not accepted:
            raise ValueError("No validated prior county bundle")
        prior = accepted.get(county_key)
        if prior and prior[1].get("issue") == parser.COUNTY_CERTIFIED and not certified:
            raise ValueError("Only another certified recap can replace a certified county")
        if county.get("url") and not certified:
            if review["source_url"] != county["url"]:
                raise ValueError("An automatic county's review must name its configured URL")
            if prior and not prior[1].get("review"):
                raise ValueError("The automatic county feed already has accepted results")
        if prior and certified and prior[1].get("issue") != parser.COUNTY_CERTIFIED:
            # The certified recap supersedes the earlier snapshot, whatever its times.
            prior = None
        if prior:
            if prior[1]["raw_sha256"] == review["raw_sha256"]:
                semantic = (
                    "counts",
                    "write_in_votes",
                    "write_in_label",
                    "reported_candidate_vote_total",
                    "precincts_reporting",
                    "precincts_total",
                    "report_generated_at",
                    "report_date",
                    "absentee_scope",
                    "affidavit_scope",
                    "source_url",
                    "official_page_url",
                    "report_time_note",
                    "certified",
                    "certified_on",
                    "house",
                )
                if any(prior[1]["review"].get(k) != review.get(k) for k in semantic):
                    raise ValueError(
                        "The same file has a different review; resolve the discrepancy"
                    )
                # A later check that found the same file confirms the snapshot is still
                # current: it refreshes the observation time, never the report time.
                if observed <= parser.stamp(prior[1]["last_success_at"]):
                    return dict(
                        outcome="already_imported",
                        source_id=source.source_id,
                        county=county_key,
                        sha256=state["sha256"],
                    )
            if observed < parser.stamp(prior[1]["last_success_at"]) or (
                parsed["report_generated_at"]
                and prior[2]["report_generated_at"]
                and parser.stamp(parsed["report_generated_at"])
                < parser.stamp(prior[2]["report_generated_at"])
            ):
                raise ValueError("Report/observation time regressed")
        record = dict(
            status="stale",
            url=review["source_url"],
            raw_sha256=hashlib.sha256(raw).hexdigest(),
            last_attempt_at=review["observed_at"],
            last_success_at=review["observed_at"],
            issue=parser.COUNTY_CERTIFIED if certified else "ManualSnapshot",
            headers={},
            review=review,
        )
        temporary = store.temporary_download()
        try:
            fetched = county_files.fetch_bundle(
                source,
                settings,
                temporary,
                previous=previous,
                store=store,
                imports={county_key: (county, record, parsed, raw)},
                offline=True,
            )
            archive = commit_offline(
                store,
                state,
                source,
                settings,
                temporary,
                fetched,
                requested_url=review["source_url"],
                source_generated_at=parsed["report_generated_at"],
                county=county_key,
                original_sha256=review["raw_sha256"],
                observed_at=review["observed_at"],
            )
            confirmed = prior and prior[1]["raw_sha256"] == review["raw_sha256"]
            return dict(
                outcome="manual_confirmed" if confirmed else "manual_imported",
                source_id=source.source_id,
                county=county_key,
                sha256=fetched.sha256,
                archive_path=store.relative(archive),
                publication="pending normal validation/publication",
            )
        finally:
            temporary.unlink(missing_ok=True)


def commit_offline(store, state, source, settings, temporary, fetched, **details):
    """Validate and keep an offline rebuild of the county bundle, with its receipt."""
    validate_payload(temporary, source, settings)
    parser_of(source).read_bundle(temporary, source)
    archive, created = store.commit_download(temporary, fetched.sha256)
    now = utc_now()
    receipt = dict(
        schema_version=1,
        fetch_id=uuid.uuid4().hex,
        run_id=uuid.uuid4().hex,
        source_id=source.source_id,
        state=source.state,
        election_date=source.election_date,
        dataset=source.dataset,
        source_signature=source.signature(settings),
        collector_code_sha256=collector_code_hash(),
        verification_level="county_reviewed_original",
        started_at=now,
        finished_at=now,
        attempt=0,
        outcome="manual_imported",
        http_status=None,
        sha256=fetched.sha256,
        archive_path=store.relative(archive),
        archive_created=created,
        acquisition_method="county_manual",
        **details,
    )
    store.write_attempt(receipt)
    # No HTTP occurred: last_checked_at must not be refreshed.
    store.write_state(
        {
            **state,
            "source_signature": source.signature(settings),
            "url": source.url,
            "sha256": fetched.sha256,
            "last_changed_at": now,
            "availability": "available",
        }
    )
    return archive


def set_house(source, settings, data_dir, enabled, allow_missing=()):
    """Turn Mississippi's House races on (or off): the ``house`` option (see ``set_option``)."""
    return set_option(source, settings, data_dir, "house", enabled, allow_missing)


def set_option(source, settings, data_dir, option, enabled, allow_missing=()):
    """Turn one of the state's bundle options on (or off) in its county bundle.

    Turning one on requires the state's own check (``parser.check_option``), which says what
    must be collected first and which counties ``allow_missing`` may name. The next run
    publishes what the option adds; the setting is carried forward on every poll after that.
    """
    parser = parser_of(source)
    allow_missing = set(allow_missing)
    store = ArchiveStore(Path(data_dir), source)
    with store.lock():
        state = store.read_state()
        previous = store.cached_archive(state)
        if previous is None:
            raise ValueError(f"Collect the source once before changing its {option} setting")
        contract, manifest, accepted = parser.read_bundle(previous, source)
        if manifest.get("options", {}).get(option, False) is enabled:
            return dict(outcome="unchanged", source_id=source.source_id, **{option: enabled})
        if enabled:
            parser.check_option(option, contract, accepted, allow_missing)
        temporary = store.temporary_download()
        try:
            fetched = county_files.fetch_bundle(
                source,
                settings,
                temporary,
                previous=previous,
                store=store,
                offline=True,
                options={**manifest.get("options", {}), option: enabled},
            )
            archive = commit_offline(
                store,
                state,
                source,
                settings,
                temporary,
                fetched,
                requested_url=None,
                source_generated_at=None,
                county=None,
                original_sha256=None,
                observed_at=utc_now(),
            )
        finally:
            temporary.unlink(missing_ok=True)
    return dict(
        outcome=f"{option}_enabled" if enabled else f"{option}_disabled",
        source_id=source.source_id,
        allowed_missing=sorted(allow_missing),
        sha256=fetched.sha256,
        archive_path=store.relative(archive),
        publication="pending normal validation/publication",
    )
