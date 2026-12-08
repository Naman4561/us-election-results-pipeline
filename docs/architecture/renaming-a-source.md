# Renaming a source, with its history

A source id (`nc_2026_general_all`) is the key its snapshots, fetch attempts and publications are
stored under. A catalog edit cannot rename a source that has published (`deploy edit-catalog`
refuses), so a wrong or outdated id is fixed with `deploy rename-source --from OLD --to NEW`: a dry
run that shows what would change and whether the new id is free; `--apply` renames. Code:
`deployment/rename.py`; tests: `tests/test_rename.py`. **It has not been run on production**: rehearse
it first on a restored copy ([rehearsal](rehearsal.md)); Mississippi's `ms_2026_general_all`, with by
far the most snapshots, is the heavy case. Migration 035 is applied in production.

## The process

1. **Check the new id is free:** the dry run's `conflicts` is empty only when nothing uses the new
   id (database, disk or catalog) and, if it is an id an earlier rename freed, a backup has finished
   since, which records that the old name is empty. If it is taken, rename its holder first, in its own
   window, and wait for that backup.
2. **Change the definition and ship it naming the rename:** set `[source] id = "NEW"` in the state's
   file, let CI pass, stop the worker timer, then `bash <fresh copy of ship_release.sh> refs/heads/BRANCH
   REVISION OLD=NEW`. After staging and before releasing, the script runs `rename-source --apply` with
   the staged release's own code, the only code whose definition names NEW. If the rename fails the
   ship stops and the old release stays current; if the release fails after it, ship the same revision
   again (a rename that already happened is not repeated).
3. **Activate the new dashboard** if its code changed, and start the worker timer; until then the
   renamed state shows "awaiting", so do both in one window.
4. **Check:** the dry run now says the source is not under OLD, the live publication is the same
   one, and the next reproduction is clean. Take a backup and a restore check before closing.

A restore of a backup made before a rename brings back the old id; run the rename again (the
renames made are in `ops.source_renames`).

## What `--apply` does

With the worker's lock held and no backup running, in order, stopping at the first refusal:

1. Checks the dry run is clean, migration 035 is applied, and the catalog takes the new id as the
   running release reads it (a catalog naming an id its release no longer knows is refused here).
2. Writes a journal in the control directory, then moves the disk: `raw/<STATE>/<date>/<id>`,
   `parsed/<id>`, `metadata/<id>`, `state/<id>.json` and the lock files (renames within one
   filesystem, every byte kept).
3. Changes the database in one transaction: every use of the id as a whole word in every text and JSON
   column of `ops`, `serving` and the source's own dbt schemas. It is rolled back, and the disk put
   back, unless nothing is left under the old id and every column moved the same number of rows.
4. Re-keys the catalog entry and removes the journal.

If it is stopped partway, run it again: the journal says what was begun and nothing is done twice.

## What it leaves as it was

The files that record what ran (per-attempt metadata, parse reports, release checks, the worker's idle
ledger) still say the old id, and so do old backups and the repository's history. The renamed source
is parsed again from its kept raw archive, which the worker does. It renames one source to one new id
and nothing else; keeping a replaced source's history is [adopting it](adopting-history.md).
