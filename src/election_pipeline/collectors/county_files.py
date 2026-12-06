"""Collect independent county files into one replayable state bundle.

State parsers provide the county contract and admission check. Original accepted
bytes stay in the bundle; rejected bytes go to quarantine. A county failure never
refreshes its last-success time or discards another county's accepted results.

``fetch_bundle`` is one collection cycle (``Cycle``): it seeds the bundle from what was
accepted before, fetches each county that is due (``fetch_county`` for a county of one file,
``fetch_unit`` for one of several read together), and writes the manifest and the zip. What a
county's record says, and when its last accepted file is kept instead, is in ``accepted``,
``kept`` and ``settled``.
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

# Each county's whole attempt, however it ends, ends in one of these.
FAILURES = (ValueError, OSError, FetchFailure, UnicodeError)
VALIDATORS = {"etag", "last-modified"}
# A cycle reads at most this much, however large the settings allow.
CYCLE_BYTES = 32 * 1024 * 1024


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


def validators(headers):
    """The conditional-request headers a file's last validators allow, preferring its etag."""
    if headers.get("etag"):
        return {"If-None-Match": headers["etag"]}
    if headers.get("last-modified"):
        return {"If-Modified-Since": headers["last-modified"]}
    return {}


def kept_validators(response, prior_headers):
    """The validators to record for a file: the answer's own, over the earlier ones when the
    answer was 304 (which carries none)."""
    return {
        **(prior_headers if response.status == 304 else {}),
        **{k: v for k, v in response.headers.items() if k in VALIDATORS},
    }


def check_report_time(parser, earlier, generated):
    """A report must not be older than the last one accepted, nor from the future."""
    if earlier and generated and parser.stamp(generated) < parser.stamp(earlier):
        raise ValueError("County report generation time regressed")
    if generated and parser.stamp(generated) > parser.stamp(utc_now()) + timedelta(minutes=5):
        raise ValueError("County report generation time is in the future")


def settled(record, issue, cached, prior, county):
    """The record a county ends the cycle with, given how its attempt went.

    A county read once is final; a failed poll of a reviewed manual snapshot keeps the snapshot as
    it was imported; one that could not be tried in time keeps its place in the queue."""
    if not issue and county.get("poll") == "once":
        record.update(status="stale", issue=POLLED_ONCE)
    if issue and cached and prior.get("review"):
        record = {**prior, "last_attempt_at": record["last_attempt_at"], "poll_issue": issue}
    if issue and issue.startswith("CollectionDeferred:"):
        record["retry_priority_at"] = (
            prior.get("retry_priority_at") or prior.get("last_attempt_at") or "1970"
        )
    return record


def read_previous(parser, previous, source):
    """({key: accepted county}, {key: its scheduling record}, the options) a previous bundle
    carries, revalidated under the current parser so no stale reading can be fallback data; all
    empty if it cannot be read."""
    if previous is None:
        return {}, {}, {}
    try:
        old = parser.previous_counties(previous, source)
        with zipfile.ZipFile(previous) as archive:
            earlier = json.loads(archive.read(source.primary_filename))
        return old, earlier["counties"], earlier.get("options", {})
    except (ValueError, OSError, KeyError, zipfile.BadZipFile):
        return {}, {}, {}


NOT_REFUSED = {"rejected_sha256": None, "quarantine_path": None}


def current_county(county, raw, response, prior):
    """The record of a county of one file whose report was accepted."""
    finished = utc_now()
    return {
        "status": "current",
        "url": county["url"],
        "raw_sha256": sha_of(raw),
        "last_attempt_at": finished,
        "last_success_at": finished,
        "issue": None,
        "headers": kept_validators(response, prior.get("headers", {})),
    }


def stale_county(county, raw, cached, prior, issue):
    """The record of one that was not: stale if an earlier report is kept, else unavailable."""
    return {
        "status": "stale" if cached else "unavailable",
        "url": county["url"],
        "raw_sha256": sha_of(raw) if cached else None,
        "last_attempt_at": utc_now(),
        "last_success_at": prior.get("last_success_at") if cached else None,
        "issue": issue,
        "headers": prior.get("headers", {}) if cached else {},
    }


def current_unit(files, urls, raws, fetched, prior_files):
    """The record of a unit whose files were accepted together."""
    finished = utc_now()
    return {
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
                "headers": kept_validators(
                    fetched[f["role"]][0], prior_files.get(f["role"], {}).get("headers", {})
                ),
            }
            for f in files
        },
    }


def stale_unit(files, raws, cached, prior, prior_files, issue):
    """The record of a unit that was not: its last accepted files, whole, or none."""
    return {
        "status": "stale" if cached else "unavailable",
        "url": None,
        "raw_sha256": unit_sha256({r: sha_of(b) for r, b in raws.items()}) if cached else None,
        "last_attempt_at": utc_now(),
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


def county_component(county, response, record, issue, conditions, refused):
    """What the bundle's response says of a county's file: how it was asked for and answered."""
    return {
        "name": county["member"],
        "county": county["key"],
        "url": county["url"],
        "final_url": response.final_url if response else county["url"],
        "http_status": response.status if response else None,
        "sha256": record["raw_sha256"],
        "bytes": response.bytes_received if response else 0,
        "collection_status": record["status"],
        "error": issue,
        "request_conditions": conditions,
        **refused,
    }


def unit_component(file, key, urls, fetched, record, issue, rejected):
    """The same, for one file of a unit."""
    role = file["role"]
    response, _, conditions = fetched.get(role, (None, None, {}))
    return {
        "name": file["member"],
        "county": key,
        "url": urls[role],
        "final_url": response.final_url if response else urls[role],
        "http_status": response.status if response else None,
        "sha256": record["files"].get(role, {}).get("raw_sha256"),
        "bytes": response.bytes_received if response else 0,
        "collection_status": record["status"],
        "error": issue,
        "request_conditions": conditions,
        **(rejected.get(role) or NOT_REFUSED),
    }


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
    cycle = Cycle(
        source,
        settings,
        previous=previous,
        store=store,
        force_download=force_download,
        imports=imports,
        offline=offline,
        options=options,
    )
    return cycle.collect(destination)


class Cycle:
    """One collection cycle of a state's county files."""

    def __init__(
        self, source, settings, *, previous, store, force_download, imports, offline, options
    ):
        self.source = source
        self.settings = source.effective_settings(settings)
        self.parser = state_adapter(source.state).parser
        self.contract = self.parser.validate_source(source)
        self.store = store
        self.force_download = force_download
        self.offline = offline
        # Version 3 keeps each accepted county report once under members/<sha256>.bin and
        # leaves its bundle member empty; without a store (offline tests) members stay inline.
        self.external = store is not None
        self.old, self.scheduling, carried = read_previous(self.parser, previous, source)
        self.options = carried if options is None else options
        self.old.update(imports or {})
        counties = self.contract["counties"]
        if not any(has_url(c) for c in counties):
            raise FetchFailure("No county feeds configured", retryable=False)
        # A county whose accepted record is final (a certified recap, or a report read once) is
        # never polled again.
        self.final = {
            key
            for key, cached in self.old.items()
            if cached[1].get("issue") in {POLLED_ONCE, *getattr(self.parser, "FINAL_ISSUES", set())}
        }
        self.due = sorted(
            (c for c in counties if has_url(c) and c["key"] not in self.final),
            key=self.queued_at,
        )
        self.budget_lock = Lock()
        self.budget = min(CYCLE_BYTES, self.settings.max_download_bytes)
        self.started = time.monotonic()
        self.form_lock, self.form_pages = Lock(), {}
        self.directory = None
        self.records = {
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
            for c in counties
        }
        self.components, self.paths = [], {}

    def queued_at(self, county):
        """Where a county waits in line: the counties that waited longest are fetched first."""
        earlier = self.scheduling.get(county["key"], {})
        return earlier.get("retry_priority_at") or earlier.get("last_attempt_at") or "1970"

    def collect(self, destination):
        with tempfile.TemporaryDirectory(prefix=".bundle-", dir=destination.parent) as directory:
            self.directory = Path(directory)
            self.seed()
            self.fetch_due()
            if not any(r["status"] in {"current", "stale"} for r in self.records.values()):
                raise FetchFailure(
                    "No validated county reports; inspect quarantined files and source "
                    "accessibility",
                    retryable=False,
                )
            self.write_manifest()
            self.pack(destination)
        return FetchResponse(
            200,
            {"content-type": "application/zip"},
            self.source.url,
            sum(c["bytes"] for c in self.components),
            file_hash(destination),
            tuple(sorted(self.components, key=lambda c: c["name"])),
        )

    # The bundle's members ----------------------------------------------------------------

    def keep(self, raw):
        """What a member holds: the bytes, or nothing when they live once in the store."""
        if self.external and raw:
            self.store.store_member(raw)
            return b""
        return raw

    def member(self, name, raw=b""):
        path = self.directory / name
        path.write_bytes(self.keep(raw))
        return path

    def seed(self):
        """Every county's members, from what was accepted before where the county is not to be
        fetched this cycle, else empty until it is."""
        for county in self.contract["counties"]:
            key = county["key"]
            cached = self.old.get(key)
            if cached and (self.offline or not has_url(county) or key in self.final):
                self.records[key] = dict(cached[1])
                for file in unit_files(county):
                    path = self.member(file["member"], cached_raw(cached, file))
                    self.paths[path.name] = path
            else:
                for file in unit_files(county):
                    path = self.member(file["member"])
                    self.paths[path.name] = path
                if self.offline and has_url(county):
                    self.records[key].update(
                        status="unavailable",
                        url=county.get("url"),
                        last_attempt_at=utc_now(),
                        issue="NotChecked: offline county import",
                    )

    def fetch_due(self):
        if self.offline:
            return
        with ThreadPoolExecutor(max_workers=max(1, min(3, len(self.due)))) as pool:
            futures = [pool.submit(self.fetch_county, county) for county in self.due]
            for future in as_completed(futures):
                key, record, accepted, components = future.result()
                self.records[key] = record
                self.paths.update({path.name: path for path in accepted})
                self.components.extend(components)

    def write_manifest(self):
        manifest = {
            "version": 3 if self.external else 2,
            "state": self.source.state,
            "election_date": self.source.election_date,
            "source_id": self.source.source_id,
            "policy_sha256": self.parser.POLICY_SHA256,
            "checked_at": utc_now(),
            "counties": self.records,
        }
        if self.options:
            manifest["options"] = self.options
        path = self.directory / self.source.primary_filename
        path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
        self.paths[self.source.primary_filename] = path

    def pack(self, destination):
        """The members in one deterministic zip: sorted, with fixed times."""
        with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, path in sorted(self.paths.items()):
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, path.read_bytes())

    # Requests ----------------------------------------------------------------------------

    def request(self, url, path, conditions, limit=REPORT_BYTES, form=None, cookies=None):
        """One file within this cycle's time and byte budgets (``limit``: its own size limit).
        ``form`` posts an official page's own form back to it (see ``show_form``)."""
        remaining = self.settings.max_download_seconds - (time.monotonic() - self.started)
        if remaining <= 0:
            raise CollectionDeferred("County collection cycle exhausted its time budget")
        with self.budget_lock:
            allowance = min(limit, self.budget)
            if allowance <= 0:
                raise CollectionDeferred("County cycle byte budget exhausted")
            self.budget -= allowance
        limits = replace(
            self.settings,
            timeout_seconds=min(12, self.settings.timeout_seconds, remaining),
            max_download_seconds=min(15, remaining),
            max_download_bytes=allowance,
        )
        try:
            posted = {
                name: value
                for name, value in (("form", form), ("cookies", cookies))
                if value is not None
            }
            return fetch_file(self.source, limits, path, conditions, url=url, **posted)
        finally:
            used = min(allowance, path.stat().st_size if path.exists() else 0)
            with self.budget_lock:
                self.budget += allowance - used

    def accept(self, result, path, cached, conditions):
        if result.status == 304:
            if not cached or not conditions:
                raise ValueError("County returned 304 without a validated conditional cache")
            return None
        if result.status != 200:
            raise ValueError(f"County HTTP {result.status}")
        raw = path.read_bytes()
        if sha_of(raw) != result.sha256:
            raise ValueError("County download fingerprint mismatch")
        return raw

    def quarantined(self, path):
        """What a refused download leaves behind: its hash and where it was kept, if anywhere."""
        if not (path.exists() and path.stat().st_size):
            return {"rejected_sha256": None, "quarantine_path": None}
        sha = file_hash(path)
        return {
            "rejected_sha256": sha,
            "quarantine_path": (
                self.store.relative(self.store.quarantine(path, sha))
                if self.store is not None
                else None
            ),
        }

    # A county of one file ----------------------------------------------------------------

    def fetch_county(self, county):
        if county.get("files"):
            return self.fetch_unit(county)
        key = county["key"]
        cached = self.old.get(key)
        prior = cached[1] if cached else self.scheduling.get(key, {})
        conditions = {}
        if cached and not self.force_download:
            conditions = validators(prior.get("headers", {}))
        path = self.directory / ("fetch-" + county["member"])
        result, issue = None, None
        try:
            result = self.request(
                county["url"], path, conditions, county.get("max_bytes", REPORT_BYTES)
            )
            fetched = self.accept(result, path, cached, conditions)
            if fetched is None:
                raw, parsed = cached[3], cached[2]
            else:
                raw = fetched
                parsed = self.parser.read_county(raw, county, self.contract)
                earlier = cached[2].get("report_generated_at") if cached else None
                check_report_time(self.parser, earlier, parsed.get("report_generated_at"))
            record = current_county(county, raw, result, prior)
            refused = NOT_REFUSED
        except FAILURES as error:
            issue = (type(error).__name__ + ": " + str(error))[:700]
            refused = self.quarantined(path)
            raw = cached[3] if cached else b""
            record = stale_county(county, raw, cached, prior, issue)
        record = settled(record, issue, cached, prior, county)
        record.update(refused)
        accepted = self.member(county["member"], raw)
        component = county_component(county, result, record, issue, conditions, refused)
        return key, record, [accepted], [component]

    # A unit of several files -------------------------------------------------------------

    def show_form(self, form, name, jar):
        """The tokens a form's page shows, fetched as a browser does before posting it."""
        page = self.directory / f"fetch-{name}.page"
        shown = self.request(form["page"], page, {}, cookies=jar)
        if shown.status != 200:
            raise ValueError(f"County HTTP {shown.status}")
        names = [form["token"]] if isinstance(form["token"], str) else form["token"]
        token = {}
        for field in names:
            token.update(form_token(page.read_bytes(), field))
        return token

    def form_state(self, county, form):
        """(token, cookies) to post a unit's form with. A form marked ``shared`` is shown once for
        the cycle, to every unit that posts it (the State Board's county form, whose tokens stay
        good for many posts); any other is shown to its own unit."""
        if form.get("shared"):
            with self.form_lock:
                if form["page"] not in self.form_pages:
                    jar = CookieJar()
                    self.form_pages[form["page"]] = (self.show_form(form, "form", jar), jar)
                return self.form_pages[form["page"]]
        jar = CookieJar()
        return self.show_form(form, county["key"], jar), jar

    def fetch_unit(self, county):
        """A unit of several files: every file is fetched, and the unit is accepted only if the
        state's reader accepts them together. Any failure keeps the unit's last accepted files
        whole (stale), never a mixture of old and new."""
        key = county["key"]
        files = unit_files(county)
        cached = self.old.get(key)
        prior = cached[1] if cached else self.scheduling.get(key, {})
        prior_files = prior.get("files", {})
        urls, fetched, issue = {f["role"]: f.get("url") for f in files}, {}, None
        try:
            raws = self.download_unit(county, files, cached, prior_files, urls, fetched)
            parsed = self.parser.read_county(raws, county, self.contract)
            earlier = cached[2].get("report_generated_at") if cached else None
            check_report_time(self.parser, earlier, parsed.get("report_generated_at"))
            record = current_unit(files, urls, raws, fetched, prior_files)
            rejected = {}
        except FAILURES as error:
            issue = (type(error).__name__ + ": " + str(error))[:700]
            rejected = {
                role: self.quarantined(path)
                for role, (_, path, _) in fetched.items()
                if path.exists() and path.stat().st_size
            }
            raws = cached[3] if cached else {}
            record = stale_unit(files, raws, cached, prior, prior_files, issue)
        record = settled(record, issue, cached, prior, county)
        accepted, components = [], []
        for file in files:
            role = file["role"]
            accepted.append(self.member(file["member"], raws.get(role, b"")))
            result, _, conditions = fetched.get(role, (None, None, {}))
            components.append(unit_component(file, key, urls, fetched, record, issue, rejected))
        return key, record, accepted, components

    def download_unit(self, county, files, cached, prior_files, urls, fetched):
        """Every file of a unit: {role: bytes}. ``urls`` and ``fetched`` are filled as it goes,
        so a failure part-way still says which files were asked for and what came back.

        A file with a ``path`` is found under the version its unit's ``pointer`` file names (a
        Clarity site's current_ver.txt), so the pointer is fetched first and every file of the
        unit then comes from one publication. A unit whose files are one official form's answers
        has the form's page fetched first, as a browser does, and each file is that form posted
        back with the page's own token and the file's field."""
        form, base, raws = county.get("form"), None, {}
        token, jar = self.form_state(county, form) if form else (None, None)
        for file in sorted(files, key=lambda f: not f.get("pointer")):
            role = file["role"]
            if file.get("path"):
                if base is None:
                    raise ValueError("A versioned file needs its unit's pointer first")
                urls[role] = base + file["path"]
            prior_file = prior_files.get(role, {})
            # Validators belong to the address they came from, not another version's.
            headers = prior_file.get("headers", {}) if prior_file.get("url") == urls[role] else {}
            conditions = {}
            if cached and not self.force_download and not form:
                conditions = validators(headers)
            path = self.directory / ("fetch-" + file["member"])
            fetched[role] = (None, path, conditions)
            answer = {}
            if form:
                # The answer asked for: the file's own, or the unit's.
                value = form["value"] if "value" in form else file[form["field"]]
                answer = {
                    "form": urlencode({**form["fields"], form["field"]: value, **token}).encode(
                        "ascii"
                    ),
                    "cookies": jar,
                }
            result = self.request(
                urls[role], path, conditions, file.get("max_bytes", REPORT_BYTES), **answer
            )
            fetched[role] = (result, path, conditions)
            raw = self.accept(result, path, cached, conditions)
            raws[role] = cached[3][role] if raw is None else raw
            if file.get("pointer"):
                base = version_base(urls[role], raws[role])
        return raws
