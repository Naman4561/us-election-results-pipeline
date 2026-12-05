# Deployment

Production runs one **release** at a time: an immutable checkout of one commit under
`/opt/election-releases/<revision>`, with its own control venv and the Docker image built
from it. The systemd units run from the symlink `/opt/election-releases/current`; every
job and dashboard runs in the release image. The catalog
(`/var/lib/election-pipeline-deployment/catalog.json`) records the current and previous
release, the public dashboard, and each source's flags:

| Flag | Meaning |
| --- | --- |
| `enabled` | The worker collects it (HTTP) or imports are accepted (manual) |
| `public` | The public dashboard shows it |
| `status` | `test` or `unofficial`, carried into every publication; `deploy mark-unofficial --source NAME` moves a source from `test` to `unofficial`, and the worker's next run republishes it so labelled |
| `acquisition` | `http`, polled by the worker, or `manual`, imported by an operator |

Commands below run as root from the release's venv. With `R` the release directory:

```bash
deploy() { sudo "$R/.venv/bin/python" "$R/scripts/deploy.py" "$@"; }
deploy status
```

## Releasing

`scripts/ship_release.sh refs/heads/BRANCH REVISION` does both steps below for one
approved revision, run detached (its header shows how). It waits for that revision's CI,
polling GitHub (every `SHIP_POLL_SECONDS`) once its jobs have run as long as the
fastest of the last five runs of the same CI suite, and not before; the history is
`SHIP_HISTORY`, `/var/lib/election-ship/ci-history.jsonl`, a cache a new suite rebuilds.
It polls less often as the hourly allowance of 60 unauthenticated
requests runs down, and gives up without changing anything if a job fails,
CI stays queued for too long without starting (`SHIP_QUEUED_SECONDS`) or does not finish
in time (`SHIP_CI_SECONDS`), or the branch has moved past the revision. It then
stages, waits out a running backup and releases. The worker keeps running: release checks
reuse unchanged sources, so a release that touches one state is quick, and a run in progress
finishes on the image it started on. A release that changes shared code (parsing, publication,
migrations, dependencies) re-checks every source, and takes much longer; the worker still runs, and
shares the host's CPUs with those checks.

1. **Stage** the pushed branch. Nothing running changes. Staging starts only once the
   GitHub Actions jobs production depends on (`ci.yml`: the suite on Linux, the dashboard
   and the PostgreSQL tests, in two shards) have passed for that commit, so this host does
   not run the suite again (the Windows suite runs too, for local development, but does
   not hold a release);
   inside the new image, with no network or production mounts, it imports every module,
   loads the source configuration and runs two quick end-to-end test files
   (`STAGE_FULL_TESTS=1` runs the whole suite as well). The image installs the locked
   dependencies (`constraints.txt`) in a layer of its own, before any code, so a release
   that changes only code reuses it and adds a few megabytes. The host control scripts'
   dependencies live in one environment per lock under `/opt/election-venvs`, which the
   release's venv points to, so a code-only release installs nothing on the host.

   ```bash
   sudo bash scripts/stage_release.sh refs/heads/main
   ```

2. **Release** it. Migrations are applied (they are additive), then every enabled HTTP
   source runs once under the new image in check-only mode: its latest archived
   snapshot is parsed, loaded and put through the full dbt build, with the candidate
   discarded and nothing published. No request goes to the state and collector state is
   untouched, so a state's site being down does not block a release. A source the
   worker is collecting at that moment is locked; its check waits for it, retrying every
   15 seconds for up to `CHECK_LOCK_WAIT_SECONDS` (default 600). Only when every source
   validates does `current` move to the release; the worker uses it from its next cycle.
   A source that fails leaves the old release current.

   A check that passed is not repeated while nothing it depends on changes. Each
   source's check key (`control.check_keys`) covers the release files its check can
   run: the image's build inputs, the dbt files its build selects, migrations, the job
   scripts, the package modules reachable from them and from the source's own parser and
   collector, `states.py` as far as it concerns the source's state, and the reviewed
   data other than other states' (a state's `<slug>_*.json` and its roster
   `rosters/<STATE>.json` and its tables in the election definition are its own). A dbt model counts for the builds its
   folder's tag selects and a dbt test for its own tags (`publication.dbt_tags`), so
   Mississippi's county-feed models and tests count for Mississippi alone; a tag no
   checked source builds counts for every source, since dbt parses the whole project.
   The tests under `tests/` are not part of any key. It also covers the source's
   configuration and its status. Passes are recorded by key, with the snapshot checked, in
   `release-checks.json` in the control state directory, kept even when a release fails,
   so a retry checks only what failed. A pass is reused for a newer snapshot only when
   the worker has already published that snapshot under the live release, whose key for
   the source is the same (`worker-idle.json`: same image, status and snapshot), so new
   results alone do not make a source's check run again. A change to one state's parser,
   roster, data, registry entry or state-tagged dbt files re-checks that state; adding a
   state changes no other state's key; a change to shared parsing code, the `State` class,
   shared dbt, migrations or dependencies re-checks every source; dashboard and
   host-side changes re-check none.
   `deploy.py release --check-all` checks every source regardless.

   Once `current` has moved, old artifacts are pruned: release checkouts and images
   other than the current and previous releases, the two newest others and any image a
   container was created from (the active and previous dashboards), host environments no
   kept release uses, and the Docker build cache beyond 4 GB. The result reports what
   was removed; a pruning error is reported without undoing the release.

   ```bash
   deploy release --release "$R" --image "election-pipeline:<revision>"
   ```

   A release that moves a source to a new address has no snapshot of that address to
   check. Name it with `--moved-source <source_id>`: having no snapshot then passes for
   that source alone, and its first collection is validated before it publishes.

3. **Move the dashboard** to the release when its code changed:
   `deploy start-dashboard`, then `deploy activate --candidate <id>` (below).

`deploy rollback-release` returns the worker to the previous release. Migrations stay
applied; a release never depends on a migration being absent.

## Reproducing publications

Every published result must be re-creatable from the official file it came from. The
nightly `election-reproduce.timer` checks it for every live publication, and the same
command runs on demand:

```bash
deploy reproduce                         # every live publication; records latest.json
deploy reproduce --source xx_2026_general  # one source; recorded by time only
deploy reproduce --check-all             # also those that reproduced under unchanged code
```

Each source runs as a job in the current release image: its raw snapshot is parsed
again from scratch, with the county reports it keeps by SHA-256 in the member store
(the output files must have the hashes the publication's release recorded), and the
release is built again with the current dbt project into a private
schema whose tables are compared with the publication's, row for row, then dropped.
Nothing is published or loaded. Reports are in
`/var/lib/election-pipeline-deployment/reproduction/` (`latest.json` and the last 30
runs). A source that differs or fails is an alert (`reproduction/<source>`), and a
missing or day-old report is one too; the live publication is never changed. A
difference names the files, tables and sample rows involved and the code hashes, so it
tells a code change that altered results apart from a snapshot that no longer parses.
A source the release no longer configures (such as `nc_2026_general`, which
`nc_2026_general_all` replaced) keeps its last publication in `serving` but is not
re-created; the report lists it under `not_configured`.

Before a candidate can publish at all, its dbt contest and county totals must equal
the parser's own `contest_results.csv` and `county_results.csv`
(`publication.cross_check`): the summing rules are written in both, and this keeps
them from drifting apart.

The timer is installed once, like the others:

```bash
sudo install -m 0644 "$R/deploy/systemd/election-reproduce."{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now election-reproduce.timer
```

## Adding a state in production

The state's definition (`config/elections/<id>/states/<CODE>.toml`) is in the release and its source starts disabled and private.
Its first publication is checked before it becomes public. One command does all of it:

```bash
deploy go-live --source xx_2026_general        # an HTTP source: register through activate
deploy go-live --source xx_2026_general --manual-file INBOX_FILE --sha256 HASH \
    --downloaded-at UTC_TIME [--generated-at TIME] [--final]   # a manual source's first file
deploy go-live --source xx_2026_general --stop-before-activation   # stop at a checked candidate
```

It runs the steps below in order and stops at the first that fails: nothing is
skipped, and the gates are code. A backup that holds the publication is started, and the
restore check it triggers is waited for (or run, if none starts within 90 seconds); the
private dashboard must serve every race the catalog expects; `activate` then applies its
own gates (a restore check that verified *this* publication from the last 24 hours, the
candidate serving that publication, the public site passing its check or the switch
undone). It activates straight through; `--stop-before-activation` leaves the checked
candidate for you to look at and a second run (a fresh candidate is checked) activates it.
Each step looks at the catalog and skips what is done, so after a failure you fix the
cause and run the same command again; a restore check that already verified the
publication is not repeated. `golive-<source>.json` in the control state directory records
each step's outcome and time. The steps it runs, which remain available one by one:

```bash
deploy register --source xx_2026_general       # a state new since cutover: add it, disabled
deploy prepare --source xx_2026_general        # collect, parse, load, dbt; no publish
deploy promote --source xx_2026_general        # first publication, still private
sudo systemctl start election-backup.service    # the uploaded backup the check restores
sudo "$R/.venv/bin/python" "$R/scripts/production_recovery.py" check-restore \
    --backup-id <backup_id from /srv/election-pipeline/backups/latest-backup.json>
deploy start-dashboard --source xx_2026_general  # private candidate on a local port
deploy activate --candidate <id> --restore-report <recovery_checks/....json>
```

Check the candidate dashboard's totals against the state's own site before
activating. Activation requires a passed restore check from the last 24 hours that
verified the new publication, finished after it was published.
Each successful backup starts `election-check-restore.service`
(`check-restore --if-awaiting`, on the newest uploaded backup), which runs a check only
when a promoted state that is not yet public is in that backup and no passed check has
verified it; otherwise it exits at once. A state promoted between backups is thus verified
right after the next six-hourly backup, with no backup of its own, and states promoted
together share one check. `check-restore --backup-id ID` still runs one on demand. Caddy is switched with a journal, and the switch is
undone if the public check fails; `deploy recover-handoff` finishes an interrupted one.
The state is then enabled and public.

To withdraw it, `deploy rollback-dashboard` restores the previous dashboard and source
flags. `deploy disable --source` stops collecting a private source; a public one must
first leave through a dashboard switch. `deploy discard-dashboard --name` removes an
unused candidate.

Only the active and previous dashboards are kept running. `start-dashboard` removes
older candidates before starting its own, so at most three run while one is checked,
and `activate` removes every dashboard but the new active one and the one it replaced.

`deploy set-acquisition --source` moves a source's catalog entry to the mode the election
definition declares, for a release that changes how a source is acquired (New Jersey: a hand-imported
zip, then its counties polled). To `http` the entry must be enabled and is left **paused**, so the
release collects nothing until `deploy resume`; the last publication stays served. To `manual` it
must be paused or disabled. It edits nothing else.

`deploy edit-catalog --plan FILE [--apply]` is the general editor, for a release whose sources
do not fit a single-purpose command. The plan is a JSON list of operations on the catalog's
sources: `{"op": "set", "source": S, "values": {...}}`, `{"op": "unset", "source": S, "keys":
[...]}`, `{"op": "add", "source": S}` (registered as `register` does), `{"op": "remove",
"source": S}` and `{"op": "rename", "source": S, "to": T}`. Without `--apply` nothing is
written: it prints each changed entry before and after, and `drift` for any whose acquisition
then differs from the election definition. With `--apply` the same plan is checked again under
the catalog's lock and written only if the whole catalog still validates. It changes only
`acquisition`, `paused`, `final` and the manual freshness keys; visibility, enabling and status
keep their commands (dashboard activation, `register`, `disable`, `certify`), and receipts are
never edited. `remove` and `rename` are refused for any entry that is live or has been prepared,
published or imported, because its name keys the stored snapshots and publications: moving a
live source to a new id is a data migration, not a catalog edit: that is `deploy rename-source --from
OLD --to NEW` (a dry run; `--apply` renames it) with its history, shipped as `ship_release.sh REF REV
OLD=NEW`, described with its runbook in [renaming a source](architecture/renaming-a-source.md).
The history of a source that a newer one *replaced* (`mn_2026_general` by `mn_2026_general_all`) is
kept with `deploy adopt-history --from OLD --into NEW` (a dry run; `--apply` adopts it, with the
worker's lock held, so with the timer stopped or in the gap between cycles; `--changed-only` skips
the snapshots that repeat the votes before them): each snapshot is read again with the current parser
and published under the current id as history that no dashboard shows. See [adopting a retired source's
history](architecture/adopting-history.md).

A source whose counties were imported by hand as one zip (Wisconsin, Illinois) is moved to its county
bundle with `deploy convert-import --source` once it is paused and HTTP: the first bundle is
built offline from the zip, with every county, and nothing is published until the next run
parses it. `deploy import-county --source XX --county KEY --file F --review-json R` (or
`--part ROLE=PATH` for each file of a county that posts several) takes a county's saved report
into any county-bundle state; Mississippi's is the default source.

New Jersey's cutover (the order that worked): release, `set-acquisition --source
nj_2026_general` (left paused), `resume`. The first polled collection fails validation with
"No accepted results for: bergen, hunterdon, warren" until those three hand-saved counties are
imported. Take them from the zip the source last held with `scripts/nj_saved_receipts.py --zip
RAW_ARCHIVE --out-dir DATA_DIR/county-intake/nj --saved-by NAME` (it checks each file against
the zip's recorded SHA-256 and writes each file's receipt), run the `import-county` commands it
prints, and the next cycle publishes. Wisconsin's `convert-import` also works for a source with
no collector state, as a hand import leaves: the live publication's snapshot names the zip.

Illinois's cutover is Wisconsin's: release, `set-acquisition --source il_2026_general` (left
paused), `convert-import --source il_2026_general` (the 98 authorities of the last import zip, each
a saved report with its receipt; a Clarity site's `current_ver.txt`, which the zip did not keep, is
made from the version its files' addresses name), `resume`. The first collection polls the 54
authorities that have an address (replacing their snapshots) and leaves the 54 reviewed ones as
saved; a poll that fails keeps its snapshot. The 10 authorities the import lacks (Alexander,
Edwards, Ford, Galesburg, Henderson, Massac, Piatt, Pope, Saline, Wabash) are reviewed units
that wait for `import-county` with a receipt and a signed review. A county publishes only when
every authority in it is in (Knox waits for Galesburg), so a new report never takes a county
out. Chicago's results are the page's own form posted back, once per race, with the page's token
(the collector fetches the page first, as a browser does).

`deploy pause --source` stops collecting a source while its last publication stays
public, such as a site that is down for days; `deploy resume --source` starts it again.
The worker records a paused source as `paused`, and the monitor shows a reminder in
place of its collection checks. `deploy final --source` marks a paused source's results
final until the state certifies them (Mississippi, once every county had certified): its
pause is then no reminder. Certifying it later is unchanged, and resuming clears the mark.

## Certified results

Where a state's own feed marks its results official, the parser records it and the
monitor shows a reminder:

| States | What marks them official |
| --- | --- |
| Georgia, Washington, Idaho, Virginia | Enhanced Voting's `isOfficialResults` |
| Colorado, Iowa, West Virginia, South Carolina | Clarity's final-upload flag |
| South Dakota, New Mexico, Nebraska, Oregon, Maryland, Alaska | The results page's own "Unofficial" label reading "Official" |
| Texas | The feed offering its official canvass report (`OfficialCanvassReport`), as it does for canvassed statewide elections |

A page whose label reads neither "Unofficial" nor "Official" (for example "Certified"),
or pages that disagree, are refused: the monitor reports the failed parse, the last
publication stays up, and the new wording is added after it is checked. South Dakota's
and New Mexico's county workbooks must carry the same label as the page.

Check the totals against the state's certified results, then:

```bash
deploy certify --source ga_2026_general
```

It pauses the source, publishes its current snapshot with status `official` (refused
unless the snapshot is marked official), and leaves it paused for good with status
`official`; the dashboard labels it "Official results". A refused certification
restores the pause as it was.

### Operator-attested certification

Where the feed has no official marker (North Carolina, Minnesota, Hawaii, Florida), the
operator attests to the state's certification. Both modes record the attestation with
the publication (`serving.publications.attestation`): who attests, the state's
certification date and its own certification notice or file.

**Approve the published snapshot** when the state certifies the same numbers its
feed already shows. Compare the public dashboard with the certified results, then
approve the snapshot it shows by its raw SHA-256 (the `raw_sha256` of the source's
latest run report). Any other snapshot is refused, so a collection between the check
and the approval cannot slip through.

```bash
deploy certify --source nc_2026_general_all --approve-snapshot RAW_SHA256 \
    --certified-on 2026-11-24 --attested-by "NAME" \
    --evidence-url https://www.ncsbe.gov/...
```

**Import the certified file** when the state publishes its certified results apart
from its feed. Place the file under the data inbox, as for [manual
results](manual-results.md), and name its format. A state's own certified format is
read by that state's parser (`CERTIFIED` in its module); `certified-results.csv`, the
default, is the operator's transcription of a certificate published only as a document
(see `parsers/certified.py`), checked against the state's races, roster and counties,
with county rows adding up to the statewide totals.

```bash
deploy certify --source ky_2026_general --certified-file INBOX_FILE \
    --certified-name certified-results.csv --sha256 HASH --downloaded-at UTC_TIME \
    --certified-on 2026-11-23 --attested-by "NAME" --evidence-url https://elect.ky.gov/...
```

Where the state certifies by labeling its own results file official, in the format we
already read (Oklahoma's county results export, Ohio's XML), import that file as
`certified-official-<primary_filename>` (`certified-official-results.zip`,
`certified-official-results.xml`): it passes the feed's payload checks and is read by the
state's own parser. A manual source does this through `manual import`, which certifies
too (see [manual results](manual-results.md#certification)); `deploy certify` takes
polled sources only.

The file joins the source's raw archive as a snapshot holding only it. Releases check
an official source's newest collected snapshot as unofficial; a check publishes
nothing.

**A race the state has not certified** (a recount holding back one district, as in
Minnesota's first) does not have to keep the whole state unofficial. Either attested mode
takes `--pending-contest CONTEST` (once for each race) and `--pending-note TEXT`; the
contests must be the state's own, and the attestation records them
(`pending_contests`, `pending_note`). The dashboard then reads "Official results as
certified by the state on DATE, except MN-US-HOU-01 (NOTE), which is not certified yet and may
change", with the state's badge saying which race is pending. A feed-marked certification
takes no pending races (a state's own feed holds races back by itself, below). The source is
paused as always and the catalog remembers the list.
Once the state certifies them: `deploy resume --source ...` (which returns the source to
unofficial collection, so the recounted results land), wait for a collection, then
`deploy certify` again without the pending races to make the whole state official.

```bash
deploy certify --source mn_2026_general_all --approve-snapshot RAW_SHA256 \
    --certified-on 2026-11-19 --attested-by "NAME" --evidence-url https://www.sos.mn.gov/... \
    --pending-contest MN-US-HOU-01 --pending-note "recount ends Dec 8"
```

**A feed that holds races back itself** needs no operator: Louisiana's portal keeps the December
12 runoff as an election of its own, certified on its own, so the parse of a bundle that holds
both reports `pending_contests` (the runoff's races) while the runoff's flag is unset, and the
publication carries them as a `source_feed` record (`pending_contests`, `pending_note`, nothing
attested). It is worked out from the feed on every collection, so the runoff drops out of the
list on the first collection after the state certifies it, with no command. A collection that
would leave the live record unchanged still publishes nothing; one that changes or clears it
publishes again. Louisiana's catalog entry was official and paused after the November
certification; it is resumed for the runoff bundle: `deploy resume --source la_2026_general` (its
entry stays official: the feed marks the November election official, so the worker publishes
official), then a release naming it moved (`--moved-source la_2026_general`, which accepts only an
enabled source), and the next collection publishes the runoff races, pending, beside the
certified November ones. It is polled now.

Manual sources and Mississippi's reviewed counties have their own procedures:
[manual results](manual-results.md) and [Mississippi collection](mississippi-collection.md).

## Settings

`/etc/election-pipeline/deployment.env` (from `deploy/deployment.env.example`) holds
paths and resource budgets, never passwords:

| Setting | Default | Meaning |
| --- | --- | --- |
| `JOB_CPUS`, `JOB_MEMORY` | `0.5`, `768m` | Limits of every job and dashboard container |
| `DASHBOARD_CPUS` | `JOB_CPUS` | A dashboard container's CPU budget, if it differs |
| `DASHBOARD_READY_SECONDS` | `180` | How long a new dashboard may take to read every state |
| `JOB_PARALLEL` | `1` | Jobs at once (1–4), each with those limits |
| `JOB_IPV6_NETWORK` | unset | A Docker network with IPv6 (`docker network create --ipv6 NAME`) that a job also joins when its source sets `prefer_ipv6`; the jobs' own network stays IPv4-only |
| `JOB_TIMEOUT` | `240` | Seconds before one job is stopped |
| `CYCLE_SECONDS` | `600` | One worker cycle's budget. The timer fires every 15 minutes (the host's CPU is burstable) and skips ticks while a cycle runs; a normal cycle is short, and the one after a release that changes publications is longer. A job starts only if its whole `JOB_TIMEOUT` fits before the deadline (otherwise it is deferred to the next cycle, which is not a failure), so keep this above `JOB_TIMEOUT` |

A source that is not due for collection, and whose last run published the snapshot it
holds under the current image and status, is skipped without starting a container (its
result reads `not_due` with `skipped: idle`). It still runs at least every 30 minutes,
so its run report stays fresh for the monitor. `worker-idle.json` in the control state
directory records what each source's last good run published. A release republishes
only the states whose own registry entry, dbt models or publication code changed
(`publication.project_hash`), not every state when one is added.

The cycle only runs a source it collects. A paused source (how a certified one is left) and
a manual one would stay on the code that last published them, and the nightly reproduction
re-creates each live publication with the current code, so it would report them. After its
collection pass the cycle therefore also looks at each of those sources
(`scripts/run_republish.py`, `election_pipeline.republish`): if the parser code or dbt
project that made its live publication is not the current one, it publishes the same live
snapshot again, with the publication's own status and attestation, no request and no change
to the pause or the snapshot. A source that is current is recorded in `worker-idle.json` and
not looked at again until the release, status or snapshot changes; one the cycle's budget has
no time for (`awaiting_publication`, `skipped: budget`) is taken in the next cycle, so a
shared-code release drains over a few cycles.

Raise `JOB_PARALLEL` only after measuring headroom: PostgreSQL and the dashboard share
the host. Backups pause collection for a few seconds only; see [backups](backups.md).

