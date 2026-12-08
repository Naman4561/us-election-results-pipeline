"""Making a staged release current, and tidying the old ones.

A release is staged (scripts/stage_release.sh: checkout, image, tests) and then made
current with ``release``: migrations apply, every enabled HTTP source and every published
manual source must validate a publication candidate under the new image, and only then do
the catalog and the ``current`` symlink (which the systemd units run from) move.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from election_pipeline.database import connect
from election_pipeline.deployment import catalog, containers, production, release_checks, worker
from election_pipeline.migrations import migrate
from election_pipeline.storage import atomic_json

# After a release: the most recent other releases kept beside the current and previous.
KEEP_RECENT_RELEASES = 2
# The Docker build cache kept for the next staging; older layers beyond it are pruned.
BUILD_CACHE_BYTES = 4 * 1024**3
REVISION = re.compile(r"[0-9a-f]{40}")


def describe(release_path, image):
    """The release record for a staged checkout and the image built from it."""
    identity, revision = containers.verify_release(release_path, image)
    code_hash = containers.command(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            identity,
            "python",
            "-c",
            "from election_pipeline.identity import collector_code_hash; "
            "print(collector_code_hash())",
        ]
    )
    if code_hash != containers.package_hash(release_path):
        raise ValueError("Image Python sources differ from the release checkout")
    return {
        "revision": revision,
        "image_id": identity,
        "release_path": str(Path(release_path).resolve()),
    }


def images_in_use():
    """The image IDs every container, running or stopped, was created from."""
    identities = containers.command(["docker", "ps", "-aq", "--no-trunc"]).split()
    if not identities:
        return set()
    return set(
        containers.command(["docker", "inspect", "--format", "{{.Image}}", *identities]).split()
    )


def protected(prod, config):
    """The data and backup folders, which pruning must never reach."""
    return [
        Path(p).resolve()
        for p in (prod.get("DATA_DIR"), config.get("BACKUP_DIR", "/srv/election-pipeline/backups"))
        if p
    ]


def prune_releases(config, value, now=None, keep_out=()):
    """Remove the release checkouts, images and host environments no release needs.

    Kept: the current and previous releases, the ``KEEP_RECENT_RELEASES`` newest others
    (a release staged but not yet made current among them), and every release whose image
    a container was created from, as the active and previous dashboards are. A host
    environment is kept while a kept release's venv names it, or for an hour after it
    changed (a staging may be building one). The build cache is trimmed to
    ``BUILD_CACHE_BYTES``. Returns what was removed.

    Only folders named like a release (40 hex digits) or a host environment (16) are
    removed, and nothing is if either parent folder overlaps ``keep_out`` (the data and
    backup folders): election data is never pruned here.
    """
    now = now or time.time()
    link = Path(config["CURRENT_RELEASE"])
    root = link.parent
    environments = Path(config.get("HOST_ENVIRONMENTS", "/opt/election-venvs"))
    for folder in (root.resolve(), environments.resolve()):
        for guarded in keep_out:
            if folder.is_relative_to(guarded) or guarded.is_relative_to(folder):
                raise ValueError(f"Refusing to prune {folder}: it overlaps {guarded}")
    used = images_in_use()
    tagged = dict(
        line.split()
        for line in containers.command(
            ["docker", "images", "--no-trunc", "--format", "{{.Tag}} {{.ID}}", "election-pipeline"]
        ).splitlines()
        if line.strip()
    )
    keep = {e["revision"] for e in (value["release"], value.get("previous_release")) if e}
    keep |= {revision for revision, identity in tagged.items() if identity in used}
    others = sorted(
        (
            p
            for p in root.iterdir()
            if REVISION.fullmatch(p.name) and p.is_dir() and not p.is_symlink()
            if p.name not in keep
        ),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    keep |= {p.name for p in others[:KEEP_RECENT_RELEASES]}
    if link.resolve().name not in keep:
        raise ValueError("The current release is not among those kept; nothing pruned")
    removed = {"releases": [], "images": [], "environments": []}
    for path in others[KEEP_RECENT_RELEASES:]:
        shutil.rmtree(path)
        removed["releases"].append(path.name)
    for revision, identity in sorted(tagged.items()):
        if REVISION.fullmatch(revision) and revision not in keep and identity not in used:
            try:
                containers.command(["docker", "rmi", "election-pipeline:" + revision])
            except RuntimeError:
                continue  # in use after all; the next release tries again
            removed["images"].append(revision)
    if environments.is_dir():
        named = set()
        for revision in keep:
            for entry in (root / revision / ".venv").glob("lib/python*/site-packages/*.pth"):
                named.update(
                    re.findall(
                        re.escape(str(environments)) + r"/([0-9a-f]{16})/",
                        entry.read_text(encoding="utf-8"),
                    )
                )
        for path in sorted(environments.iterdir()):
            if (
                re.fullmatch(r"[0-9a-f]{16}", path.name)
                and path.name not in named
                and now - path.stat().st_mtime > 3600
            ):
                shutil.rmtree(path)
                removed["environments"].append(path.name)
    containers.command(["docker", "image", "prune", "-f"], timeout=300)
    containers.command(
        ["docker", "builder", "prune", "-f", "--max-used-space", str(BUILD_CACHE_BYTES)],
        timeout=600,
    )
    return removed


def point_current(config, release_path):
    """Atomically repoint the ``current`` symlink the systemd units run from."""
    link = Path(config["CURRENT_RELEASE"])
    temporary = link.with_name(".current-" + uuid.uuid4().hex)
    os.symlink(release_path, temporary)
    os.replace(temporary, link)


def release(path, release_path, image, prod, config, moved=(), check_all=False):
    """Make a staged release current once it validates every source ``checked`` names.

    A source whose check key (``check_keys``) passed before, under this or an earlier
    release, is not checked again unless ``check_all``, provided its snapshot is the one
    that passed or one the worker has since published under a live release with the same
    key.
    """
    staged = describe(release_path, image)
    value = catalog.read(path)
    if staged["revision"] == value["release"]["revision"]:
        return {"outcome": "already_current", "revision": staged["revision"]}
    with connect(production.db_settings(prod, writer=True)) as conn:
        applied = migrate(conn, root=staged["release_path"])
    names = worker.checked(value)
    ledger = Path(config["CONTROL_STATE_DIR"]) / release_checks.CHECK_LEDGER
    try:
        keys = release_checks.check_keys(
            staged["release_path"], value, prod, set(names) - set(moved)
        )
        current = release_checks.snapshots(prod, keys, value)
        proven = release_checks.published(value, config, current)
        recorded = json.loads(ledger.read_text(encoding="utf-8")) if ledger.exists() else {}
        if recorded.get("schema_version") != 2:
            recorded = {}  # a version 1 key covered its snapshot: check once more
        passed, live = recorded.get("passed", {}), recorded.get("released", {})
    except Exception:
        # Without keys every source is checked, as before.
        keys, current, proven, passed, live = {}, {}, set(), {}, {}

    def reusable(name):
        recorded = passed.get(name, {})
        return recorded.get("key") == keys[name] and (
            recorded.get("snapshot") == current.get(name)
            or (live.get(name) == keys[name] and name in proven)
        )

    reused = [] if check_all else sorted(n for n in keys if reusable(n))
    if reused and len(reused) == len(names):
        # One source is always checked, a different one each release: it proves the new
        # image runs end to end, which no key can show (a state with no source in the
        # catalog yet, say, is in no source's key).
        reused.remove(
            min(reused, key=lambda n: hashlib.sha256((staged["revision"] + n).encode()).digest())
        )
    run = [n for n in names if n not in reused]
    failed = release_checks.check_sources(staged["image_id"], value, prod, config, moved, run)
    # A pass holds for its key whether or not this release goes ahead.
    passed = {
        **{n: k for n, k in passed.items() if n not in failed},
        **{
            n: {"key": keys[n], "snapshot": current.get(n)}
            for n in run
            if n in keys and n not in failed
        },
    }
    atomic_json(ledger, {"schema_version": 2, "passed": passed, "released": live})
    if failed:
        raise ValueError(
            production.redacted("The release did not validate: " + json.dumps(failed), prod)
        )

    def change(current):
        if current["release"] != value["release"]:
            raise ValueError("The release changed during validation; retry")
        production.require_no_backup()
        current["previous_release"] = current["release"]
        current["release"] = staged

    catalog.update(path, change)
    point_current(config, staged["release_path"])
    # The worker now runs this release: its keys say which later releases share its code.
    atomic_json(ledger, {"schema_version": 2, "passed": passed, "released": dict(keys)})
    result = {
        "outcome": "released",
        "revision": staged["revision"],
        "previous_revision": value["release"]["revision"],
        "migrations_applied": applied,
        "sources_validated": run,
        "sources_reused": reused,
        "note": "Workers use the release from their next cycle; move the dashboard next",
    }
    # The release is made; old artifacts that fail to go are reported, not a failure.
    try:
        result["pruned"] = prune_releases(
            config, catalog.read(path), keep_out=protected(prod, config)
        )
    except Exception as error:
        result["prune_error"] = str(error)
    return result


def rollback_release(path, config):
    """Return workers to the previous release. Migrations are additive and stay applied."""

    def change(value):
        if value.get("previous_release") is None:
            raise ValueError("No previous release is recorded")
        production.require_no_backup()
        value["release"], value["previous_release"] = value["previous_release"], value["release"]

    value = catalog.update(path, change)
    point_current(config, value["release"]["release_path"])
    return {"outcome": "rolled_back", "revision": value["release"]["revision"]}
