"""Collect independent county files into one replayable state bundle.

State parsers provide the county contract and admission check. Original accepted
bytes stay in the bundle; rejected bytes go to quarantine. A county failure never
refreshes its last-success time or discards another county's accepted results.
"""

import hashlib
import json
import re
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from datetime import timedelta
from html import unescape
from http.cookiejar import CookieJar
from pathlib import Path
from threading import Lock
from urllib.parse import urlencode

from election_pipeline.collect import FetchFailure, FetchResponse, fetch_file
from election_pipeline.collectors.clarity import version_base
from election_pipeline.county_bundle import POLLED_ONCE, REPORT_BYTES, unit_files, unit_sha256
from election_pipeline.states import state_adapter
from election_pipeline.storage import file_hash, utc_now


def sha_of(raw):
    return hashlib.sha256(raw).hexdigest()


def cached_raw(cached, file):
    """The accepted bytes of one file of a unit read back from a bundle: its raw bytes for a unit
    of one file, else the file of that role from the unit's {role: bytes}."""
    return cached[3] if file["role"] is None else cached[3][file["role"]]


def has_url(county):
    return any(f.get("url") for f in unit_files(county))


def form_token(raw, name):
    """{name: value} of the hidden input a page's form carries under ``name``: the token that
    ties a posted form to the page that showed it (Drupal's ``form_build_id``)."""
    for tag in re.findall(r"<input\b[^>]*>", raw.decode("utf-8", errors="replace")):
        attributes = dict(re.findall(r'([\w-]+)="([^"]*)"', tag))
        if attributes.get("name") == name and attributes.get("value"):
            return {name: unescape(attributes["value"])}
    raise ValueError(f"The page's form has no {name}")


class CollectionDeferred(ValueError):
    """Retain queue priority when no HTTP attempt fits this cycle."""


def fetch_bundle(
    source,
    settings,
    destination,
    *,
    previous=None,
    store=None,
    force_download=False,
    imports=None,
    offline=False,
    options=None,
):
    """``options``: operator settings recorded in the bundle (Mississippi's ``house``);
    by default the previous bundle's are carried forward."""
    settings = source.effective_settings(settings)
    adapter = state_adapter(source.state)
    parser = adapter.parser
    contract = parser.validate_source(source)
    old = {}
    scheduling = {}
    carried = {}
    if previous is not None:
        # Revalidate cached bytes under the current parser before they can be fallback data.
        try:
            old = parser.previous_counties(previous, source)
            with zipfile.ZipFile(previous) as archive:
                earlier = json.loads(archive.read(source.primary_filename))
            scheduling = earlier["counties"]
            carried = earlier.get("options", {})
        except (ValueError, OSError, KeyError, zipfile.BadZipFile):
            old = {}
    options = carried if options is None else options
    old.update(imports or {})
    if not any(has_url(c) for c in contract["counties"]):
        raise FetchFailure("No county feeds configured", retryable=False)
    # A county whose accepted record is final (a certified recap, or a report read once) is never
    # polled again.
    final = {
        key
        for key, cached in old.items()
        if cached[1].get("issue") in {POLLED_ONCE, *getattr(parser, "FINAL_ISSUES", set())}
    }
    configured = [c for c in contract["counties"] if has_url(c) and c["key"] not in final]
    configured.sort(
        key=lambda c: scheduling.get(c["key"], {}).get("retry_priority_at")
        or scheduling.get(c["key"], {}).get("last_attempt_at")
        or "1970"
    )
    budget_lock, budget = Lock(), [min(32 * 1024 * 1024, settings.max_download_bytes)]
    started = time.monotonic()
    components, paths = [], {}
    records = {
        c["key"]: {
            "status": "not_collected",
            "url": None,
            "raw_sha256": None,
            "last_attempt_at": None,
            "last_success_at": None,
            "issue": None,
            "headers": {},
            **({"files": {}} if c.get("files") else {}),
        }
        for c in contract["counties"]
    }
    # Version 3 keeps each accepted county report once under members/<sha256>.bin and
    # leaves its bundle member empty; without a store (offline tests) members stay inline.
    external = store is not None

    def request(url, path, conditions, limit=REPORT_BYTES, form=None, cookies=None):
        """One file within this cycle's time and byte budgets (``limit``: its own size limit).
        ``form`` posts an official page's own form back to it (see ``form_session``)."""
        remaining = settings.max_download_seconds - (time.monotonic() - started)
        if remaining <= 0:
            raise CollectionDeferred("County collection cycle exhausted its time budget")
        with budget_lock:
            allowance = min(limit, budget[0])
            if allowance <= 0:
                raise CollectionDeferred("County cycle byte budget exhausted")
            budget[0] -= allowance
        limits = replace(
            settings,
            timeout_seconds=min(12, settings.timeout_seconds, remaining),
            max_download_seconds=min(15, remaining),
            max_download_bytes=allowance,
        )
        try:
            posted = {
                name: value
                for name, value in (("form", form), ("cookies", cookies))
                if value is not None
            }
            return fetch_file(source, limits, path, conditions, url=url, **posted)
        finally:
            used = min(allowance, path.stat().st_size if path.exists() else 0)
            with budget_lock:
                budget[0] += allowance - used

    def keep(raw):
        if external and raw:
            store.store_member(raw)
            return b""
        return raw

    with tempfile.TemporaryDirectory(prefix=".bundle-", dir=destination.parent) as directory:
        directory = Path(directory)

        for county in contract["counties"]:
            key = county["key"]
            cached = old.get(key)
            if cached and (offline or not has_url(county) or key in final):
                records[key] = dict(cached[1])
                for file in unit_files(county):
                    path = directory / file["member"]
                    path.write_bytes(keep(cached_raw(cached, file)))
                    paths[path.name] = path
            else:
                for file in unit_files(county):
                    path = directory / file["member"]
                    path.write_bytes(b"")
                    paths[path.name] = path
                if offline and has_url(county):
                    records[key].update(
                        status="unavailable",
                        url=county.get("url"),
                        last_attempt_at=utc_now(),
                        issue="NotChecked: offline county import",
                    )

        form_lock, form_pages = Lock(), {}

        def show_form(form, name, jar):
            """The tokens a form's page shows, fetched as a browser does before posting it."""
            page = directory / f"fetch-{name}.page"
            shown = request(form["page"], page, {}, cookies=jar)
            if shown.status != 200:
                raise ValueError(f"County HTTP {shown.status}")
            names = [form["token"]] if isinstance(form["token"], str) else form["token"]
            token = {}
            for field in names:
                token.update(form_token(page.read_bytes(), field))
            return token

        def unit_fetch(county):
            """A unit of several files: every file is fetched, and the unit is accepted only if
            the state's reader accepts them together. Any failure keeps the unit's last accepted
            files whole (stale), never a mixture of old and new."""
            key = county["key"]
            files = unit_files(county)
            cached = old.get(key)
            prior = cached[1] if cached else scheduling.get(key, {})
            prior_files = prior.get("files", {})
            raws, fetched, issue = {}, {}, None
            # A file with a ``path`` is found under the version its unit's ``pointer`` file names
            # (a Clarity site's current_ver.txt), so the pointer is fetched first; every file of
            # the unit then comes from one publication.
            urls, base = {f["role"]: f.get("url") for f in files}, None
            form, jar = county.get("form"), CookieJar()
            try:
                if form:
                    # A unit whose files are one official form's answers: the page is fetched
                    # first, as a browser does, and each file is that form posted back with
                    # the page's own token and the file's field. A form marked ``shared`` is
                    # shown once for the cycle, to every unit that posts it (the State Board's
                    # county form, whose tokens stay good for many posts).
                    if form.get("shared"):
                        with form_lock:
                            if form["page"] not in form_pages:
                                shared_jar = CookieJar()
                                shared = show_form(form, "form", shared_jar)
                                form_pages[form["page"]] = (shared, shared_jar)
                            token, jar = form_pages[form["page"]]
                    else:
                        token = show_form(form, county["key"], jar)
                for file in sorted(files, key=lambda f: not f.get("pointer")):
                    role = file["role"]
                    if file.get("path"):
                        if base is None:
                            raise ValueError("A versioned file needs its unit's pointer first")
                        urls[role] = base + file["path"]
                    prior_file = prior_files.get(role, {})
                    # Validators belong to the address they came from, not another version's.
                    headers = (
                        prior_file.get("headers", {}) if prior_file.get("url") == urls[role] else {}
                    )
                    conditions = {}
                    if cached and not force_download and not form:
                        if headers.get("etag"):
                            conditions["If-None-Match"] = headers["etag"]
                        elif headers.get("last-modified"):
                            conditions["If-Modified-Since"] = headers["last-modified"]
                    path = directory / ("fetch-" + file["member"])
                    fetched[role] = (None, path, conditions)
                    answer = (
                        {
                            "form": urlencode(
                                {
                                    **form["fields"],
                                    # The answer asked for: the file's own, or the unit's.
                                    form["field"]: form["value"]
                                    if "value" in form
                                    else file[form["field"]],
                                    **token,
                                }
                            ).encode("ascii"),
                            "cookies": jar,
                        }
                        if form
                        else {}
                    )
                    result = request(
                        urls[role], path, conditions, file.get("max_bytes", REPORT_BYTES), **answer
                    )
                    fetched[role] = (result, path, conditions)
                    if result.status == 304:
                        if not cached or not conditions:
                            raise ValueError(
                                "County returned 304 without a validated conditional cache"
                            )
                        raws[role] = cached[3][role]
                    elif result.status == 200:
                        raws[role] = path.read_bytes()
                        if hashlib.sha256(raws[role]).hexdigest() != result.sha256:
                            raise ValueError("County download fingerprint mismatch")
                    else:
                        raise ValueError(f"County HTTP {result.status}")
                    if file.get("pointer"):
                        base = version_base(urls[role], raws[role])
                parsed = parser.read_county(raws, county, contract)
                earlier = cached[2].get("report_generated_at") if cached else None
                generated = parsed.get("report_generated_at")
                if earlier and generated and parser.stamp(generated) < parser.stamp(earlier):
                    raise ValueError("County report generation time regressed")
                if generated and parser.stamp(generated) > parser.stamp(utc_now()) + timedelta(
                    minutes=5
                ):
                    raise ValueError("County report generation time is in the future")
                finished = utc_now()
                record = {
                    "status": "current",
                    "url": None,
                    "raw_sha256": unit_sha256({r: sha_of(b) for r, b in raws.items()}),
                    "last_attempt_at": finished,
                    "last_success_at": finished,
                    "issue": None,
                    "headers": {},
                    "files": {
                        f["role"]: {
                            "url": urls[f["role"]],
                            "raw_sha256": sha_of(raws[f["role"]]),
                            "headers": {
                                **(
                                    prior_files.get(f["role"], {}).get("headers", {})
                                    if fetched[f["role"]][0].status == 304
                                    else {}
                                ),
                                **{
                                    k: v
                                    for k, v in fetched[f["role"]][0].headers.items()
                                    if k in {"etag", "last-modified"}
                                },
                            },
                        }
                        for f in files
                    },
                }
                rejected = {}
            except (ValueError, OSError, FetchFailure, UnicodeError) as error:
                issue = (type(error).__name__ + ": " + str(error))[:700]
                rejected = {}
                for role, (_, path, _) in fetched.items():
                    if path.exists() and path.stat().st_size:
                        sha = file_hash(path)
                        rejected[role] = {
                            "rejected_sha256": sha,
                            "quarantine_path": (
                                store.relative(store.quarantine(path, sha)) if store else None
                            ),
                        }
                finished = utc_now()
                raws = cached[3] if cached else {}
                record = {
                    "status": "stale" if cached else "unavailable",
                    "url": None,
                    "raw_sha256": (
                        unit_sha256({r: sha_of(b) for r, b in raws.items()}) if cached else None
                    ),
                    "last_attempt_at": finished,
                    "last_success_at": prior.get("last_success_at") if cached else None,
                    "issue": issue,
                    "headers": {},
                    "files": (
                        {
                            f["role"]: {
                                "url": prior_files.get(f["role"], {}).get("url", f.get("url")),
                                "raw_sha256": sha_of(raws[f["role"]]),
                                "headers": prior_files.get(f["role"], {}).get("headers", {}),
                            }
                            for f in files
                        }
                        if cached
                        else {}
                    ),
                }
            if not issue and county.get("poll") == "once":
                record.update(status="stale", issue=POLLED_ONCE)
            if issue and cached and prior.get("review"):
                # A failed poll keeps the reviewed manual snapshot as it was imported.
                record = {**prior, "last_attempt_at": finished, "poll_issue": issue}
            if issue and issue.startswith("CollectionDeferred:"):
                record["retry_priority_at"] = (
                    prior.get("retry_priority_at") or prior.get("last_attempt_at") or "1970"
                )
            accepted, components = [], []
            for file in files:
                role = file["role"]
                path = directory / file["member"]
                path.write_bytes(keep(raws.get(role, b"")))
                accepted.append(path)
                result, _, conditions = fetched.get(role, (None, None, {}))
                components.append(
                    {
                        "name": file["member"],
                        "county": key,
                        "url": urls[role],
                        "final_url": result.final_url if result else urls[role],
                        "http_status": result.status if result else None,
                        "sha256": record["files"].get(role, {}).get("raw_sha256"),
                        "bytes": result.bytes_received if result else 0,
                        "collection_status": record["status"],
                        "error": issue,
                        "request_conditions": conditions,
                        **(
                            rejected.get(role) or {"rejected_sha256": None, "quarantine_path": None}
                        ),
                    }
                )
            return key, record, accepted, components

        def county_fetch(county):
            if county.get("files"):
                return unit_fetch(county)
            key = county["key"]
            cached = old.get(key)
            prior = cached[1] if cached else scheduling.get(key, {})
            conditions = {}
            if cached and not force_download:
                headers = prior.get("headers", {})
                if headers.get("etag"):
                    conditions["If-None-Match"] = headers["etag"]
                elif headers.get("last-modified"):
                    conditions["If-Modified-Since"] = headers["last-modified"]
            path = directory / ("fetch-" + county["member"])
            result, issue, rejected_sha, quarantine_path = None, None, None, None
            try:
                result = request(
                    county["url"], path, conditions, county.get("max_bytes", REPORT_BYTES)
                )
                if result.status == 304:
                    if not cached or not conditions:
                        raise ValueError(
                            "County returned 304 without a validated conditional cache"
                        )
                    raw, parsed = cached[3], cached[2]
                elif result.status == 200:
                    raw = path.read_bytes()
                    if hashlib.sha256(raw).hexdigest() != result.sha256:
                        raise ValueError("County download fingerprint mismatch")
                    parsed = parser.read_county(raw, county, contract)
                    if (
                        cached
                        and cached[2].get("report_generated_at")
                        and parsed.get("report_generated_at")
                        and parser.stamp(parsed["report_generated_at"])
                        < parser.stamp(cached[2]["report_generated_at"])
                    ):
                        raise ValueError("County report generation time regressed")
                    if parsed.get("report_generated_at") and (
                        parser.stamp(parsed["report_generated_at"])
                        > parser.stamp(utc_now()) + timedelta(minutes=5)
                    ):
                        raise ValueError("County report generation time is in the future")
                else:
                    raise ValueError(f"County HTTP {result.status}")
                finished = utc_now()
                record = {
                    "status": "current",
                    "url": county["url"],
                    "raw_sha256": hashlib.sha256(raw).hexdigest(),
                    "last_attempt_at": finished,
                    "last_success_at": finished,
                    "issue": None,
                    "headers": {
                        **(prior.get("headers", {}) if result.status == 304 else {}),
                        **{
                            k: v
                            for k, v in result.headers.items()
                            if k in {"etag", "last-modified"}
                        },
                    },
                }
            except (ValueError, OSError, FetchFailure, UnicodeError) as error:
                issue = (type(error).__name__ + ": " + str(error))[:700]
                if path.exists() and path.stat().st_size:
                    rejected_sha = file_hash(path)
                    if store is not None:
                        quarantine_path = store.relative(store.quarantine(path, rejected_sha))
                finished = utc_now()
                raw = cached[3] if cached else b""
                record = {
                    "status": "stale" if cached else "unavailable",
                    "url": county["url"],
                    "raw_sha256": hashlib.sha256(raw).hexdigest() if cached else None,
                    "last_attempt_at": finished,
                    "last_success_at": prior.get("last_success_at") if cached else None,
                    "issue": issue,
                    "headers": prior.get("headers", {}) if cached else {},
                }
            if not issue and county.get("poll") == "once":
                record.update(status="stale", issue=POLLED_ONCE)
            if issue and cached and prior.get("review"):
                # A failed poll keeps the reviewed manual snapshot as it was imported.
                record = {**prior, "last_attempt_at": finished, "poll_issue": issue}
            if issue and issue.startswith("CollectionDeferred:"):
                record["retry_priority_at"] = (
                    prior.get("retry_priority_at") or prior.get("last_attempt_at") or "1970"
                )
            record["rejected_sha256"] = rejected_sha
            record["quarantine_path"] = quarantine_path
            accepted_path = directory / county["member"]
            accepted_path.write_bytes(keep(raw))
            component = {
                "name": county["member"],
                "county": key,
                "url": county["url"],
                "final_url": result.final_url if result else county["url"],
                "http_status": result.status if result else None,
                "sha256": record["raw_sha256"],
                "bytes": result.bytes_received if result else 0,
                "collection_status": record["status"],
                "error": issue,
                "request_conditions": conditions,
                "rejected_sha256": rejected_sha,
                "quarantine_path": quarantine_path,
            }
            return key, record, [accepted_path], [component]

        with ThreadPoolExecutor(max_workers=max(1, min(3, len(configured)))) as pool:
            futures = (
                [] if offline else [pool.submit(county_fetch, county) for county in configured]
            )
            for future in as_completed(futures):
                key, record, accepted, unit_components = future.result()
                records[key] = record
                paths.update({path.name: path for path in accepted})
                components.extend(unit_components)
        if not any(r["status"] in {"current", "stale"} for r in records.values()):
            raise FetchFailure(
                "No validated county reports; inspect quarantined files and source accessibility",
                retryable=False,
            )
        manifest = {
            "version": 3 if external else 2,
            "state": source.state,
            "election_date": source.election_date,
            "source_id": source.source_id,
            "policy_sha256": parser.POLICY_SHA256,
            "checked_at": utc_now(),
            "counties": records,
        }
        if options:
            manifest["options"] = options
        manifest_path = directory / source.primary_filename
        manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
        paths[source.primary_filename] = manifest_path
        with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, path in sorted(paths.items()):
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, path.read_bytes())
    return FetchResponse(
        200,
        {"content-type": "application/zip"},
        source.url,
        sum(c["bytes"] for c in components),
        file_hash(destination),
        tuple(sorted(components, key=lambda c: c["name"])),
    )
