#!/usr/bin/env bash
# Rehearse a pushed revision's data moves on a restored copy of production: stage its checkout and
# image beside the releases (never in /opt/election-releases, never current), then restore the
# newest backup into a scratch database and data directory. Production's database, data, catalog,
# release and timers are not touched. See docs/architecture/rehearsal.md.
#
#   sudo bash rehearse_release.sh prepare REVISION BACKUP_ID
#   sudo /opt/election-rehearsal/REVISION/.venv/bin/python /opt/election-rehearsal/REVISION/scripts/rehearse.py run --revision REVISION [--apply] [--states ms ...]
#   sudo /opt/election-rehearsal/REVISION/.venv/bin/python /opt/election-rehearsal/REVISION/scripts/rehearse.py cleanup --revision REVISION
#   sudo bash rehearse_release.sh remove REVISION      (after cleanup: the checkout and image)
#
# `stage REVISION` only clones the revision and makes its environment (no image, no restore),
# for the read-only `rehearse.py sweep`, which parses every old snapshot and changes nothing.
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    printf 'Run this script with sudo bash.\n' >&2
    exit 1
fi
action="${1:-}"
revision="${2:-}"
backup="${3:-}"
repository='https://github.com/Naman4561/us-election-results-pipeline.git'
if [[ ! "$revision" =~ ^[0-9a-f]{40}$ ]]; then
    printf 'Usage: rehearse_release.sh prepare|remove FULL_40_CHARACTER_REVISION [BACKUP_ID]\n' >&2
    exit 1
fi
release="/opt/election-rehearsal/$revision"
image="election-rehearsal:$revision"

if [[ "$action" == remove ]]; then
    docker rmi "$image" || true
    rm -rf --one-file-system "$release"
    printf 'removed %s and %s\n' "$release" "$image"
    exit 0
fi
if [[ "$action" != stage && ( "$action" != prepare || ! "$backup" =~ ^backup_[0-9a-f]{32}$ ) ]]; then
    printf 'Usage: rehearse_release.sh prepare REVISION backup_<32 hex> | stage REVISION\n' >&2
    exit 1
fi
if [[ "$action" == prepare && "$(systemctl show -p ActiveState --value election-backup.service)" == activating ]]; then
    printf 'A backup is running; retry after it finishes.\n' >&2
    exit 1
fi

mkdir -p /opt/election-rehearsal /srv/election-pipeline/rehearsal
chmod 700 /srv/election-pipeline/rehearsal
if [[ ! -d "$release/.git" ]]; then
    git clone --no-checkout "$repository" "$release"
    git -C "$release" checkout --detach "$revision"
fi
if [[ "$(git -C "$release" rev-parse HEAD)" != "$revision" || -n "$(git -C "$release" status --porcelain --untracked-files=all)" ]]; then
    printf 'The rehearsal checkout has a different commit or local changes. Stop here.\n' >&2
    exit 1
fi

# The host environment is the one stage_release.sh builds for this lock (shared, never rebuilt here).
mapfile -t host < <(python3 - "$release" <<'PY'
import hashlib, sys, tomllib
from pathlib import Path
root = Path(sys.argv[1])
project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
extras = project["optional-dependencies"]
wanted = [*project["dependencies"], *extras["postgres"], *extras["deployment"]]
digest = hashlib.sha256((root / "constraints.txt").read_bytes() + "\n".join(wanted).encode())
print(digest.hexdigest()[:16])
PY
)
shared="/opt/election-venvs/${host[0]}"
if [[ ! "${host[0]:-}" =~ ^[0-9a-f]{16}$ || ! -x "$shared/bin/python" ]]; then
    printf 'No shared environment for this lock (%s): stage a release first.\n' "${host[0]:-?}" >&2
    exit 1
fi
purelib='import sysconfig; print(sysconfig.get_paths()["purelib"])'
if [[ ! -x "$release/.venv/bin/python" ]]; then
    python3 -m venv --without-pip "$release/.venv"
    packages="$("$release/.venv/bin/python" -c "$purelib")"
    printf 'import site; site.addsitedir("%s")\n' "$("$shared/bin/python" -c "$purelib")" \
        > "$packages/election-dependencies.pth"
    printf '%s\n' "$release/src" > "$packages/election-pipeline.pth"
fi
"$release/.venv/bin/python" -c 'import dotenv, psycopg, pglast, election_pipeline'
if [[ "$action" == stage ]]; then
    printf 'staged %s\n' "$release"
    exit 0
fi

nice -n 19 docker build --build-arg "VCS_REF=$revision" --tag "$image" "$release"
image_id="$(docker image inspect --format '{{.Id}}' "$image")"
printf 'image %s\n' "$image_id"

nice -n 10 "$release/.venv/bin/python" "$release/scripts/rehearse.py" prepare \
    --revision "$revision" --backup-id "$backup" --image-id "$image_id"
