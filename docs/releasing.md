# Releasing

How a revision is staged, checked and made current, and how published results are re-created and
verified. Commands run as root from the release's venv (see [deployment](deployment.md)).

## Ship a revision

`scripts/ship_release.sh refs/heads/BRANCH REVISION` stages and releases one approved revision; run
it detached (its header shows how). It waits for that revision's CI (the Linux tests, dashboard and
PostgreSQL jobs must pass; the Windows suite does not hold a release), then stages, waits out a
running backup and releases. It gives up without changing anything if a job fails, CI stays queued
or has not finished 30 minutes after it started (a job hung, or renamed so that it never reports),
CI takes longer than six hours, or the branch has moved past the revision. It polls from a floor:
no sooner than each job has ever finished (its shortest time in the last five runs, kept in
`/var/lib/election-ship/ci-history.jsonl`), then every 15 seconds. The worker keeps running throughout.
A release that touches one state is quick; one that changes shared code re-checks every source (see
"Release checks") and takes much longer, sharing the host's CPUs with the worker.

## Stage and release, one by one

1. **Stage** (`sudo bash scripts/stage_release.sh refs/heads/main`): checks out the pushed branch,
   builds the image and smoke-tests it with no network or production mounts (imports every module,
   loads the source configuration, runs two quick end-to-end test files; `STAGE_FULL_TESTS=1` runs the
   whole suite). Nothing running changes. Staging starts only after the CI jobs production depends on
   have passed. Locked dependencies sit in their own image layer, and the host's control dependencies
   in one shared environment per lock, so a code-only release installs almost nothing.
2. **Release**: `deploy release --release "$R" --image "election-pipeline:<revision>"`. Migrations
   are applied (they are additive), then every enabled HTTP source runs once under the new image in
   check-only mode: its latest archived snapshot is parsed, loaded and put through the full dbt
   build, with the candidate discarded and nothing published. No request goes to a state, so a
   state's site being down does not block a release. A source the worker is collecting is locked, and
   its check waits for it (up to `CHECK_LOCK_WAIT_SECONDS`). Only when every source validates does
   `current` move; a failing source leaves the old release current. Afterwards old checkouts, images
   and build cache are pruned, keeping the current and previous releases.
3. **Move the dashboard** when its code changed: `deploy start-dashboard`, then
   `deploy activate --candidate <id>` ([sources](sources.md#adding-a-state-in-production)).

`deploy rollback-release` returns the worker to the previous release. Migrations stay applied, so a
release never depends on a migration being absent. A release that moves a source to a new address, or
changes what it collects (a new bundle member, a new contract such as Illinois's change to the State
Board's pages), has no snapshot of it in the new form to check: name it with
`--moved-source <source_id>` (the ship script takes the source id after the revision). Without it the
release stops on "No archived snapshot to check" and changes nothing.

## Release checks

A check that passed is not repeated while nothing it depends on changes. Each source's check key
(`control.check_keys`) covers the release files its check can run (build inputs, the dbt files its
build selects, migrations, job scripts, the package modules reachable from them and from the source's
own parser and collector), the state's own part of the election definition, and the source's
configuration and status. A change to one state's parser, roster, data, definition or dbt files
re-checks that state; a change to shared parsing code, the `State` class, shared dbt, migrations or
dependencies re-checks every source; dashboard and host-side changes re-check none. Passes are
recorded in `release-checks.json` in the control state directory, so a retry checks only what
failed. `deploy release --check-all` checks every source regardless.

## Reproducing publications

Every published result must be re-creatable from the official file it came from. The nightly
`election-reproduce.timer` checks every live publication, and the same command runs on demand:

```bash
deploy reproduce                           # every live publication
deploy reproduce --source xx_2026_general  # one source
deploy reproduce --check-all               # also those that reproduced under unchanged code
```

Each source runs as a job in the current release image: its raw snapshot is parsed again from
scratch (with the county reports it keeps by SHA-256), and the release is built again with the
current dbt project into a private schema whose tables are compared with the publication's, row for
row, then dropped. Nothing is published or loaded. A source that differs or fails is an alert
(`reproduction/<source>`); a missing or day-old report is one too; the live publication is never
changed. A difference names the files, tables and sample rows involved and the code hashes, so it
tells a code change that altered results from a snapshot that no longer parses. A source the release
no longer configures (such as `nc_2026_general`, replaced by `nc_2026_general_all`) keeps its last
publication but is listed under `not_configured`. Before any candidate can publish, its dbt contest
and county totals must equal the parser's own `contest_results.csv` and `county_results.csv`.

The timer is installed once:

```bash
sudo install -m 0644 "$R/deploy/systemd/election-reproduce."{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now election-reproduce.timer
```
