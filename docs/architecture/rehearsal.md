# Rehearsing a data move on a restored copy of production

`deploy rename-source` and `deploy adopt-history` change a lot at once, so they are run first on a
**copy** of production: the newest backup's database in a scratch database beside the live one, the
files that are written once hard-linked (not copied) and the rest of the data directory copied. The code
is `commands/rehearse.py` with `scripts/rehearse_release.sh`, and its guards are tested in
`tests/test_rehearse.py`. Adopting history was rehearsed this way before it was run on production,
and the rehearsal found the format changes in the old Minnesota, Nebraska, North Carolina and Texas
files that [format eras](format-eras.md) now read.

Nothing of production's is written: the live database, data directory, catalog, release, timers and
backups are only read. The scratch configuration (`production.env`, `deployment.env`, the catalog,
the control state) lives in `/srv/election-pipeline/rehearsal/REV12/` and names the scratch database
(`election_rehearsal_REV12`) and the scratch image (`election-rehearsal:REVISION`); `check_scratch`
refuses to go on if any of them is production's.

What is linked and what is copied: `raw`, `metadata`, `parsed` and `publications` hold files written
once (the backup treats them so, `recovery.py`), so they are hard links to production's files, except
each `latest.json`, which is rewritten and is copied. Everything else (collector state, run reports,
recovery checks) is copied. A link shares production's file, so only pipeline writes that replace a
file (a temporary file renamed over it, as the pipeline's writers do) are safe; the directory
`rehearse.py cleanup` removes holds links only, so it never deletes production's data.

## Steps (as root, on the host; the revision must be pushed)

1. `bash rehearse_release.sh prepare REVISION BACKUP_ID`: clones the revision to
   `/opt/election-rehearsal/REVISION` (never `/opt/election-releases`), builds its image, restores the
   backup into the scratch database, applies the revision's migrations to it, and links and copies the
   data. It needs room for the restored database and the copied files, and refuses to run while a
   backup is running or when the free disk is below its threshold (see `FREE_BYTES` in the code).
2. `scripts/rehearse.py run --revision REVISION` is a dry run of `adopt-history` for each state;
   `--apply` adopts, one state at a time, `--states` picks some and `--limit N` stops each after N
   snapshots. Reports are in `.../REV12/reports/`.
3. `scripts/rehearse.py refresh --revision REVISION --code NEWREVISION` moves a prepared rehearsal to
   newer code (the checkout, the image and the catalog's release) without restoring again: a failed
   adoption leaves the scratch database consistent, so a fix can be tried on the same copy.
4. `scripts/rehearse.py cleanup --revision REVISION`, then `rehearse_release.sh remove REVISION`.

## A read-only sweep, with no restore

`rehearse_release.sh stage REVISION` clones the revision and makes its environment, with no image and
no restore. `scripts/rehearse.py sweep --revision REVISION` then parses every old snapshot of the
four states (`--states`, `--limit`) with the current parser in the earlier-snapshot mode, from the
archives where they lie, writing only to folders it removes, and reports how many parse, how many
fail and why, and which contests are absent. It touches no database. It is how to find out before an
adoption which snapshots the current code cannot read.

## What the timings depend on

The jobs run in the host's Postgres and Docker beside the live worker, so a rehearsal's speed is
what an adoption would see with the worker running; hold the worker timer to see the speed without it.
Run it at low priority (the scripts use `nice`) and watch the host's load: a restore and a worker
cycle together can use both CPUs.
