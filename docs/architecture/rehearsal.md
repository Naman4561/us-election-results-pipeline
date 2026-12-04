# Rehearsing a data move on a restored copy of production

`deploy rename-source` and `deploy adopt-history` change a lot at once, so they are run first on a
**copy** of production: its newest backup's database in a scratch database beside the live one, its
raw files hard-linked (they never change once written) and the rest of its data directory copied.
The code is `commands/rehearse.py` with `scripts/rehearse_release.sh` and its tests are
`tests/test_rehearse.py`.

Nothing of production's is written: the live database, data directory, catalog, release, timers and
backups are only read. The scratch configuration (`production.env`, `deployment.env`, the catalog,
the control state) lives in `/srv/election-pipeline/rehearsal/REV12/` and names the scratch database
(`election_rehearsal_REV12`) and the scratch image (`election-rehearsal:REVISION`); `check_scratch`
refuses to go on if any of them is production's.

## Steps (as root, on the host; the revision must be pushed)

1. `bash rehearse_release.sh prepare REVISION BACKUP_ID`: clones the revision to
   `/opt/election-rehearsal/REVISION` (never `/opt/election-releases`), builds its image, restores the
   backup, applies the revision's migrations to the scratch database, links and copies the data.
   Needs 12 GB free and no backup running.
2. `scripts/rehearse.py run --revision REVISION` is a dry run of `adopt-history` for each state;
   `--apply` adopts, timed, one state at a time (smallest first), `--states` picks some.
   Reports are in `.../REV12/reports/`.
3. `scripts/rehearse.py cleanup --revision REVISION`, then `rehearse_release.sh remove REVISION`.

The jobs run in the host's Postgres and Docker beside the live worker, so timings are what a window
would see with the worker running; they use `nice`, and the jobs' own CPU and memory limits.
