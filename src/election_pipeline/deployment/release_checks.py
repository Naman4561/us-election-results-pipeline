"""The check a release makes before it becomes current: every source must validate a publication
candidate under the new image. A source whose check depends on nothing that changed, and
whose last check passed, is not checked again (``check_keys`` says what a check depends on).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from election_pipeline.deployment import worker
from election_pipeline.publication import (
    build_tags,
    dbt_tags,
)
from election_pipeline.workflow import NO_SNAPSHOT

# A release check of a locked source is retried this often until CHECK_LOCK_WAIT_SECONDS.
LOCK_RETRY_SECONDS = 15
# What a source's release check can run: the image's build inputs, dbt models,
# migrations, the job scripts and the package (see check_keys for which modules).
CHECK_INPUTS = (
    "Dockerfile", "constraints.txt", "pyproject.toml", "dbt/dbt_project.yml",
    "dbt/macros", "dbt/models", "dbt/tests", "migrations", "src/election_pipeline",
    "scripts/run_source.py", "scripts/run_dbt.py", "scripts/publish.py",
)  # fmt: skip
IMPORT = re.compile(
    r"^\s*(?:from\s+(election_pipeline[\w.]*)\s+import\s+(\([^)]*\)|[^\n]+)"
    r"|import\s+(election_pipeline[\w.]*))",
    re.M,
)
CHECK_LEDGER = "release-checks.json"


def check_modules(root, code):
    """The package modules a check of state ``code`` can run: everything the two job
    scripts import, its own parser and collector (imported by name), and what they import.
    A module only another state's parser or a host-side tool reaches is left out."""
    from election_pipeline.states import STATES

    state = STATES[code]
    package = root / "src"

    def path(name):
        for found in (
            package / (name.replace(".", "/") + ".py"),
            package / name.replace(".", "/") / "__init__.py",
        ):
            if found.is_file():
                return found
        return None

    pending = [root / "scripts/run_source.py", root / "scripts/run_dbt.py"]
    pending.append(path(f"election_pipeline.parsers.{state.parser_module or state.slug}"))
    if state.collection_backend:
        pending.append(path(f"election_pipeline.collectors.{state.collection_backend}"))
    seen = set()
    while pending:
        current = pending.pop()
        if current is None or current in seen:
            continue
        seen.add(current)
        for match in IMPORT.finditer(current.read_text(encoding="utf-8")):
            module, names, plain = match.groups()
            module = module or plain
            parts = module.split(".")
            # A module's packages run their __init__ first.
            pending += [path(".".join(parts[:n])) for n in range(1, len(parts) + 1)]
            for name in re.findall(r"\w+", names or ""):
                pending.append(path(f"{module}.{name}"))
    return {item for item in seen if package in item.parents}


def check_keys(release_path, value, prod, names):
    """{source: the code its release check depends on}; a source with an unchanged key and
    a recorded pass need not be checked again (see ``release`` for its snapshot). The key
    covers the release files its check runs (build inputs, dbt, migrations, job scripts,
    the modules ``check_modules`` finds, reviewed data other than other states', the dbt
    files its build selects), the state's own part of the election definition, and the
    source's configuration and status. A source without
    a snapshot gets no key."""
    from election_pipeline import elections
    from election_pipeline.settings import load_config

    root = Path(release_path)
    settings, sources = load_config(root / "config")
    resources = root / "src/election_pipeline/resources"
    # The dashboard's own files (styles, maps, its script) are served, never read by a check.
    static = root / "src/election_pipeline/dashboard/static"
    # A state's roster and reviewed tables are its own, in the election definition
    # (``elections.fingerprint``); what is left under resources/ (the packaged certificates)
    # is shared by every source.
    keyed, imported = {}, worker.manual(value)
    for name in names:
        source = sources[name]
        if name in imported:
            keyed[name] = set(build_tags({"dataset": source.dataset, "state": source.state}))
            continue
        try:
            state = json.loads(
                (Path(prod["DATA_DIR"]) / "state" / f"{name}.json").read_text(encoding="utf-8")
            )
        except FileNotFoundError:
            continue  # never collected: no snapshot, no key, so only this source is checked
        if state.get("sha256") and state.get("url") == source.url:
            keyed[name] = set(build_tags({"dataset": source.dataset, "state": source.state}))
    # A dbt file tagged for builds no checked source runs still counts for every source:
    # dbt parses the whole project, so only a check that reads it would find it broken.
    checked_tags = set().union(*keyed.values())
    dbt = root / "dbt"
    files, tagged = {}, {}
    for entry in CHECK_INPUTS:
        found = root / entry
        if not found.exists():
            raise ValueError(f"Release lacks {entry}")
        for item in sorted(found.rglob("*")) if found.is_dir() else [found]:
            if item.is_file() and "__pycache__" not in item.parts:
                digest = hashlib.sha256(item.read_bytes()).hexdigest()
                files[item] = f"{item.relative_to(root).as_posix()}:{digest}"
                if dbt in item.parents and item.suffix in (".sql", ".yml", ".yaml"):
                    found = dbt_tags(root, item)
                    if found is not None and found & checked_tags:
                        tagged[item] = found
    keys, modules = {}, {}
    for name, tags in keyed.items():
        source = sources[name]
        if source.state not in modules:
            modules[source.state] = check_modules(root, source.state)
        used = [
            text
            for item, text in files.items()
            if static not in item.parents
            and (item not in tagged or tagged[item] & tags)
            and (
                item.suffix != ".py" or item in modules[source.state]
                if resources not in item.parents
                else True
            )
        ]
        # The election definition counts only as far as it concerns this state: its file, its
        # durable facts, its roster and its reviewed tables.
        used.append(elections.fingerprint(source.state, config=root / "config"))
        digest = hashlib.sha256()
        for part in (source.signature(settings), value["sources"][name]["status"], *used):
            digest.update(str(part).encode() + b"\0")
        keys[name] = digest.hexdigest()
    return keys


def snapshots(prod, names, value):
    """{source: the snapshot its release check would read}."""
    imported = worker.manual(value)
    found = {}
    for name in names:
        if name in imported:
            found[name] = imported[name]
            continue
        try:
            state = json.loads(
                (Path(prod["DATA_DIR"]) / "state" / f"{name}.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            continue
        if state.get("sha256"):
            found[name] = state["sha256"]
    return found


def published(value, config, current):
    """Sources whose current snapshot the worker last published under the live release's
    image and status. For one whose check key the live release shares, checking that
    snapshot again would only repeat that run."""
    try:
        ledger = json.loads(
            (Path(config["CONTROL_STATE_DIR"]) / worker.IDLE_LEDGER).read_text(encoding="utf-8")
        )["sources"]
    except (OSError, ValueError, KeyError):
        return set()
    image = value["release"]["image_id"]
    return {
        name
        for name, snapshot in current.items()
        if ledger.get(name)
        == {"image": image, "status": value["sources"][name]["status"], "raw_sha256": snapshot}
    }


def check_sources(image, value, prod, config, moved=(), names=None):
    """Run every source ``checked`` names (or ``names``) once, check-only, in ``image``;
    return those that failed.

    Each run parses the source's latest archived snapshot (for a manual source, its
    published import), loads it and builds dbt, then discards its candidate. Nothing is
    requested from the state, so a site that is down does not block a release, and the
    live collector state is left alone.

    A source in ``moved`` now reads a new address, so it has no snapshot to check yet;
    for it alone, having none is not a failure. Its first collection is validated before
    it publishes, like any other.
    """
    unknown = set(moved) - set(worker.collected(value))
    if unknown:
        raise ValueError(f"Not an enabled HTTP source: {sorted(unknown)}")
    imported = worker.manual(value)

    def check(name):
        # A check publishes nothing. An official source's snapshot may be certified by an
        # operator's attestation rather than its own feed, so it is checked as unofficial.
        status = value["sources"][name]["status"]
        # A source the worker is collecting right now is locked; wait for it to finish
        # rather than fail the release.
        deadline = time.monotonic() + int(config.get("CHECK_LOCK_WAIT_SECONDS", "600"))
        replay = {"extra": ["--replay-sha256", imported[name]]} if name in imported else {}
        while True:
            try:
                result = worker.run_one(
                    image,
                    name,
                    "unofficial" if status == "official" else status,
                    prod,
                    config,
                    mode="check-only",
                    **replay,
                )
            except Exception as error:
                result = {"source_id": name, "outcome": "failed", "error": str(error)}
            if result["outcome"] != "locked" or time.monotonic() >= deadline:
                return name, result
            time.sleep(LOCK_RETRY_SECONDS)

    with ThreadPoolExecutor(max_workers=worker.parallel_jobs(config)) as pool:
        checks = dict(pool.map(check, worker.checked(value) if names is None else names))
    return {
        n: r.get("error") or r["outcome"]
        for n, r in checks.items()
        if r["outcome"] != "validated" and not (n in moved and no_snapshot(r.get("error")))
    }


def no_snapshot(error):
    """Whether a failed check said only that the source has no snapshot to check.

    A job that fails exits nonzero, so its JSON report, the last JSON line it prints,
    reaches us inside the runner's "Command failed" message rather than as the result.
    """
    for line in reversed((error or "").splitlines()):
        start = line.find('{"')
        if start >= 0:
            try:
                return json.loads(line[start:]).get("error") == NO_SNAPSHOT
            except ValueError:
                return False
    return error == NO_SNAPSHOT
