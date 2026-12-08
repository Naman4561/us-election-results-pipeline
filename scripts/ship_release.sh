#!/usr/bin/env bash
# Ship one approved revision: wait for its CI, then stage and release it between worker
# runs. Fetch this script from GitHub at the revision itself, as for stage_release.sh,
# and run it detached so a closed session cannot stop it halfway:
#
#   curl -fsSL -o /tmp/ship.sh https://raw.githubusercontent.com/Naman4561/us-election-results-pipeline/REVISION/scripts/ship_release.sh
#   sudo systemd-run --unit=election-ship-SHORT --collect bash /tmp/ship.sh refs/heads/BRANCH REVISION
#
# Name after the revision any source whose collected files this release changes (a new
# bundle member, a new address): its current snapshot lacks them, so its release check
# has nothing to replay, and its first collection is validated before it publishes
# (``deploy.py release --moved-source``):
#
#   ... bash /tmp/ship.sh refs/heads/BRANCH REVISION ak_2026_general
#
# Name OLD=NEW for a source this release renames (its id in the election definition changes):
# between staging and the release, with the staged release's own code (which names NEW), its
# history is renamed (``deploy.py rename-source --apply``, docs/architecture/renaming-a-source.md).
# Hold the worker timer first; a rename that already happened (a ship that failed after it, shipped
# again) is not done twice.
#
#   ... bash /tmp/ship.sh refs/heads/BRANCH REVISION nc_2026_general_all=nc_2026_general
#
# Follow it with `journalctl -u election-ship-SHORT -f`. Its last line is the outcome
# ("== result: released" or "== result: not shipped"), which stays in the journal after
# the unit is collected. "released" is printed only after the last step passed: a stop or hangup
# (a systemd restart, an upgrade) is "not shipped", whatever status it leaves. Check
# `readlink -f /opt/election-releases/current` as well. This is the only ship procedure; do not
# ship with copies of it.
#
# It gives up without changing anything if CI fails, stays queued (a GitHub outage), has not
# finished 30 minutes after it started (a required job hung, or renamed so that it never
# reports; ``SHIP_HUNG_SECONDS``) or does not finish within six hours, or if the branch has moved
# past the approved revision.
# The worker keeps running throughout: release checks reuse unchanged sources, so a ship
# takes about a minute, and a worker run in progress finishes on the image it started on.
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    printf 'Run this script with sudo.\n' >&2
    exit 1
fi
ref="${1:-}"
revision="${2:-}"
moved=()
renames=()
for source in "${@:3}"; do
    if [[ "$source" =~ ^[a-z]{2}_[a-z0-9_]+=[a-z]{2}_[a-z0-9_]+$ ]]; then
        renames+=("$source")
    elif [[ "$source" =~ ^[a-z]{2}_[a-z0-9_]+$ ]]; then
        moved+=(--moved-source "$source")
    else
        printf 'Not a source ID or OLD=NEW: %s\n' "$source" >&2
        exit 1
    fi
done
if [[ ! "$ref" =~ ^refs/heads/[A-Za-z0-9_./-]+$ || ! "$revision" =~ ^[0-9a-f]{40}$ ]]; then
    printf 'Usage: ship_release.sh refs/heads/BRANCH FULL_40_CHARACTER_REVISION [MOVED_SOURCE|OLD=NEW...]\n' >&2
    exit 1
fi
repository='https://github.com/Naman4561/us-election-results-pipeline'
api='https://api.github.com/repos/Naman4561/us-election-results-pipeline'
ci_seconds="${SHIP_CI_SECONDS:-21600}"
queued_seconds="${SHIP_QUEUED_SECONDS:-1800}"
hung_seconds="${SHIP_HUNG_SECONDS:-1800}"
now() { TZ=America/New_York date '+%H:%M:%S %Z'; }
# "released" is said only after the last step has passed (``shipped``), never for a bare exit
# status of 0: a process stopped midway (a systemd restart, an upgrade) is not a release.
shipped=0
outcome() {
    local status=$?
    if ((status == 0 && shipped == 1)); then
        printf '== result: released %s (exit 0) %s\n' "$revision" "$(now)"
    elif ((status == 0)); then
        printf '== result: not shipped %s (stopped before the release finished) %s\n' "$revision" "$(now)"
    else
        printf '== result: not shipped %s (exit %s) %s\n' "$revision" "$status" "$(now)"
    fi
}
trap outcome EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
trap 'exit 129' HUP

# GitHub's unauthenticated API allows 60 requests an hour (a 304 is counted too). A job cannot
# finish sooner than it has in the last five runs of the same CI suite, so no poll is made
# before then; after that, every 15 seconds (SHIP_POLL_SECONDS), every 30 below 40 requests
# left and every two minutes below 15, so a ship never spends all of the allowance. The
# suite is what .github/workflows/ci.yml defines at this revision: change it (split a job)
# and the new suite builds its own history. Each passed run adds its jobs' durations to
# SHIP_HISTORY; with no history there is no floor and the poll is simply every 15 seconds.
history="${SHIP_HISTORY:-/var/lib/election-ship/ci-history.jsonl}"
workflow="https://raw.githubusercontent.com/Naman4561/us-election-results-pipeline/$revision/.github/workflows/ci.yml"
if body="$(curl -fsSL "$workflow")"; then
    suite="$(sha256sum <<<"$body" | cut -c1-16)"
else
    suite=unknown
fi
started="$(date +%s)"
while true; do
    verdict="$(SHIP_SUITE="$suite" SHIP_HISTORY="$history" SHIP_HUNG_SECONDS="$hung_seconds" python3 - "$api" "$revision" "$queued_seconds" <<'PY' || echo "waiting api-error"
import json, os, sys, urllib.error, urllib.request
from datetime import datetime, timezone

api, revision, queued = sys.argv[1], sys.argv[2], int(sys.argv[3])
# Production runs Linux: the Windows suite still runs in CI but does not hold a release.
required = {"test (ubuntu-latest)", "dashboard", "postgres-1", "postgres-2", "postgres-3"}


left = [60]  # requests left this hour, as GitHub last reported it


def get(path):
    request = urllib.request.Request(
        api + path, headers={"Accept": "application/vnd.github+json", "User-Agent": "election-ship"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        left[0] = int(response.headers.get("X-RateLimit-Remaining", left[0]))
        return json.load(response)


suite = os.environ.get("SHIP_SUITE", "unknown")
history = os.environ.get("SHIP_HISTORY", "")
MARGIN = 0.9  # a run a tenth faster than any of the last five is still not polled too late


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def records():
    """The earlier runs of this CI suite, oldest first."""
    if suite == "unknown" or not history:
        return []
    try:
        with open(history) as handle:
            lines = handle.read().splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        try:
            record = json.loads(line)
            if record["suite"] == suite and isinstance(record["jobs"], dict):
                found.append(record)
        except (ValueError, KeyError, TypeError):
            continue
    return found


def floors():
    """Seconds each job has never finished faster than: its shortest time in the last five runs
    of this suite (fewer while the suite is new, the last one alone at first), less a margin.
    Nothing can pass before its jobs have run this long, so a poll sooner only spends the
    allowance. A job without a floor (Windows, a new one) adds no wait; a stale floor only means
    one poll too late, never a ship that goes ahead of CI."""
    recent = records()[-5:]
    names = {name for record in recent for name in record["jobs"]}
    return {
        name: MARGIN * min(r["jobs"][name] for r in recent if name in r["jobs"]) for name in names
    }


def pause(jobs):
    poll = int(os.environ.get("SHIP_POLL_SECONDS", "15"))
    paced = 120 if left[0] < 15 else max(30, poll) if left[0] < 40 else poll
    now = datetime.now(timezone.utc)
    floor = floors()
    early = 0
    for job in jobs:
        if job["status"] != "completed" and job["name"] in floor:
            started = job.get("started_at")
            ran = (now - when(started)).total_seconds() if started else 0
            early = max(early, floor[job["name"]] - ran)
    return max(paced, min(int(early), 120))


def remember(durations):
    """Add this run to the history, once per revision; the history is a convenience, so a
    failure to write it never stops a ship."""
    if suite == "unknown" or not history or any(r["revision"] == revision for r in records()):
        return
    record = {"suite": suite, "revision": revision, "jobs": durations}
    try:
        os.makedirs(os.path.dirname(history), exist_ok=True)
        with open(history, "a") as handle:
            handle.write(json.dumps(record) + "\n")
    except OSError:
        pass


try:
    runs = get(f"/commits/{revision}/check-runs?per_page=100")["check_runs"]
except urllib.error.HTTPError as error:
    if error.code in (403, 429):
        sys.exit(print("waiting rate-limited pause=120"))  # the allowance is spent: ease off
    if error.code != 422:
        raise
    sys.exit(print("failed unknown-revision"))  # GitHub has no such commit
latest = {}
for run in sorted(runs, key=lambda r: r["id"]):
    latest[run["name"]] = run  # a re-run supersedes the earlier attempt
states = {n: (latest[n]["status"], latest[n]["conclusion"]) if n in latest else None for n in required}
summary = " ".join(f"{n.split()[-1]}={s[1] if s else 'none'}" for n, s in sorted(states.items()))
if any(s and s[0] == "completed" and s[1] != "success" for s in states.values()):
    print("failed", summary)
elif all(s == ("completed", "success") for s in states.values()):
    finished = max(when(latest[name]["completed_at"]) for name in required)
    # Only the jobs that were done by the time the release could go ahead: a job that ran on
    # after it (the Windows suite) is not waited for, so its time is no floor.
    durations = {
        name: round((when(run["completed_at"]) - when(run["started_at"])).total_seconds())
        for name, run in latest.items()
        if run["status"] == "completed"
        and run["conclusion"] == "success"
        and run.get("started_at")
        and run.get("completed_at")
        and when(run["completed_at"]) <= finished
    }
    remember(durations)
    seen = round((datetime.now(timezone.utc) - finished).total_seconds())
    took = " ".join(f"{name.replace(' ', '')}={d}s" for name, d in sorted(durations.items()))
    print("passed", summary, f"| finished {finished:%H:%M:%S}Z, seen {seen}s later |", took)
else:
    # A run that never starts (a GitHub outage left one queued for hours) is not waited out;
    # it is only looked for while no job has appeared at all.
    now = datetime.now(timezone.utc)
    stuck = not latest and [
        r for r in get(f"/actions/runs?head_sha={revision}")["workflow_runs"]
        if r["status"] == "queued"
        and (now - datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))).total_seconds() > queued
    ]
    # CI that has been running well past anything it has taken (a required job renamed or hung,
    # so it never reports) is not waited out either: the longest job takes about five minutes.
    starts = [when(r["started_at"]) for r in latest.values() if r.get("started_at")]
    hung = (
        not stuck
        and starts
        and (now - min(starts)).total_seconds() > int(os.environ.get("SHIP_HUNG_SECONDS", "1800"))
    )
    print(
        "stuck" if stuck else "hung" if hung else "waiting",
        summary,
        f"pause={pause(latest.values())}",
    )
PY
)"
    case "$verdict" in
        passed*) printf '== CI passed %s: %s\n' "$(now)" "${verdict#passed }"; break ;;
        failed*) printf '== CI failed %s: %s; not shipping\n' "$(now)" "${verdict#failed }"; exit 1 ;;
        stuck*)
            printf '== CI is stuck in the queue %s; not shipping. Cancel it and run CI again.\n' "$(now)"
            exit 1 ;;
        hung*)
            printf '== CI has not finished %s minutes after it started %s: %s; not shipping. A required job is hung or does not report; look at the run.\n' \
                "$((hung_seconds / 60))" "$(now)" "${verdict#hung }"
            exit 1 ;;
    esac
    if (( $(date +%s) - started >= ci_seconds )); then
        printf '== CI did not finish within %s seconds %s; not shipping\n' "$ci_seconds" "$(now)"
        exit 1
    fi
    pause=30
    [[ "$verdict" == *pause=* ]] && pause="${verdict##*pause=}"
    sleep "$pause"
done

# stage_release.sh stages the branch's head: it must still be the approved revision.
head="$(git ls-remote --exit-code "$repository.git" "$ref" | awk '{print $1}')"
if [[ "$head" != "$revision" ]]; then
    printf '== %s moved to %s; not shipping %s\n' "$ref" "$head" "$revision"
    exit 1
fi

printf '== staging %s\n' "$(now)"
stage="/tmp/stage_release_$revision.sh"
log="/tmp/stage_$revision.log"
curl -fsSL -o "$stage" "https://raw.githubusercontent.com/Naman4561/us-election-results-pipeline/$revision/scripts/stage_release.sh"
if ! bash "$stage" "$ref" >"$log" 2>&1; then
    tail -40 "$log"
    exit 1
fi
grep -E 'CI passed|modules and|^Ran |^OK|Release staged' "$log" | tail -8

release="/opt/election-releases/$revision"
while [[ "$(systemctl show -p ActiveState --value election-backup.service)" == activating ]]; do
    sleep 30
done
for pair in "${renames[@]}"; do
    old="${pair%%=*}"
    new="${pair#*=}"
    printf '== renaming %s to %s %s\n' "$old" "$new" "$(now)"
    "$release/.venv/bin/python" "$release/scripts/deploy.py" rename-source --from "$old" --to "$new" \
        --apply | python3 -c '
import json, sys
result = json.load(sys.stdin)
print(json.dumps({k: result.get(k) for k in ("outcome", "error", "source", "to", "catalog")}))
sys.exit(result.get("outcome") not in ("renamed", "resumed", "already_renamed"))'
done
printf '== releasing %s\n' "$(now)"
"$release/.venv/bin/python" "$release/scripts/deploy.py" release --release "$release" \
    --image "election-pipeline:$revision" "${moved[@]}" | python3 -c '
import json, sys
result = json.load(sys.stdin)
keys = ("outcome", "error", "migrations_applied", "sources_validated", "sources_reused")
print(json.dumps({k: result.get(k) for k in keys}))
sys.exit(result.get("outcome") != "released")'
if [[ "$(readlink -f /opt/election-releases/current)" != "$release" ]]; then
    printf '== current is not %s after the release\n' "$release"
    exit 1
fi
shipped=1
printf '== released %s %s\n' "$revision" "$(now)"
