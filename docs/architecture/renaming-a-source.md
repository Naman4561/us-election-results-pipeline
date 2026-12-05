# Renaming a source, with its history

A source id (`nc_2026_general_all`) is the key a source's snapshots, fetch attempts and publications
are stored under. Naming mistakes, and ids that stop describing their source, have to be correctable
without losing that history; a catalog edit cannot do it (`deploy edit-catalog` refuses to rename a
source that has ever published, because everything below would be left under the old name).

`deploy rename-source --from OLD --to NEW` shows what a rename would touch and whether the new id is
free (it changes nothing). With `--apply` it renames the source. The code is `deployment/rename.py`
and its tests are `tests/test_rename.py`. **It has not been run on production**: rehearse it on a
restored copy of production first (see "Before the first real rename").

## The process, when a source has to be renamed

1. **Decide the new id and check it is free.** It starts with the state's code and an underscore
   (`nc_…`), and uses lowercase letters, digits and underscores. Run the dry run on production:
   `deploy rename-source --from OLD --to NEW`. Its `conflicts` list is empty only when nothing uses the
   new id (in the database, on disk, or in the catalog) and, if the new id is an old one that an
   earlier rename freed, a backup has finished since that rename (below).
2. **If the new id is taken, clear it first.** Rename whatever holds it to another id (for example
   `nc_2026_general` to `nc_2026_general_v1`), in its own rename and its own window. Then **wait for a
   backup to finish** (they run every six hours, or start one): the backup is what records that the
   old name is empty, so no restore of an older backup can be mistaken for the new holder of the name.
   The dry run refuses the name until that backup exists. Only then use it.
3. **Change the definition and ship it, naming the rename.** In the repository, change the id in the
   source's state file (`[source] id = "NEW"`; nothing else names it), and let CI pass. Ship with the
   rename named on the command line, with the worker timer held:

   ```
   sudo systemctl stop election-worker.timer
   bash /tmp/ship.sh refs/heads/BRANCH REVISION OLD=NEW
   ```

   `ship_release.sh` stages the release, then, before releasing it, runs `rename-source --from OLD
   --to NEW --apply` with the staged release's own code (the only code whose election definition
   names NEW), then releases. If the rename fails the ship stops and the old release stays current. If
   the release fails after the rename, ship the same revision again: the rename is recognised as done
   and is not repeated.
4. **Activate the new dashboard** as for any release that changes the dashboard's code, and start the
   worker timer. The active dashboard looks a source up by id, so until the new one is active the
   renamed state shows "awaiting": do both in one window.
5. **Check.** `deploy rename-source --from OLD --to NEW` now says the source is not in the database
   under OLD; the state's live publication is the same publication it was; the next reproduction is
   clean (it needs a parse of the renamed source from its kept raw archive, which the worker does).
   Take a backup and a restore check of it before the window is closed.

A restore of a backup made **before** a rename brings back the old id. Run the rename again after such
a restore (`ops.source_renames` is in every later backup and says which renames were made).

## What the rename does

In this order, stopping at the first refusal, with the worker's lock held (so no cycle is running) and
no backup running:

1. **Checks** the dry run is free of conflicts, that migration 035 is applied (the rename record exists
   and the foreign keys tying a source's rows to its id are deferrable), and that the catalog takes the
   new id, validated as the running release reads it: the failure R-059 describes (a catalog naming an
   id its release no longer knows) is refused here, before anything moves.
2. **Writes a journal** (`rename-OLD-to-NEW.json` in the control directory) saying what it is about to
   do, then **moves the disk**: `raw/<STATE>/<date>/<id>`, `parsed/<id>`, `metadata/<id>`,
   `state/<id>.json` and the two lock files (renames within one filesystem: instant, every byte kept).
3. **Changes the database in one transaction.** Every use of the id **as a whole word** in every text
   and JSON column of `ops`, `serving`, and the retained dbt schemas of the source's own publications
   (`p_<state>_<attempt>_staging` and `_marts`) is replaced: the keys, the stored paths, and the id
   inside JSON documents. A source whose id merely begins with the old one is not touched. The foreign
   keys are checked at commit. The rename is recorded in `ops.source_renames`. Inside the transaction,
   nothing is left under the old id and every column moved the same number of rows, or it is rolled
   back and the disk is put back.
4. **Re-keys the catalog entry** and removes the journal.

If the process is stopped partway, run it again: the journal says what was begun, moves already made
are not repeated, and a database that has committed is not changed twice.

## What it leaves as it was

* **Files that are records of what ran:** the per-attempt JSON under `metadata/`, parse reports under
  `parsed/` (their text still says the old id), the release checks and the worker's idle ledger. The
  database copy of each says the new id. A parse report names the old signature of the source, so the
  renamed source is parsed again from its raw archive (kept), which the worker does.
* **Old backups** (see above), and the repository's own history.

## Before the first real rename

* Migration 035 is applied in production (it shipped with release `98b179d`); `rename-source --apply`
  refuses to run until it is.
* **It has not been run on production, and has not been rehearsed on a copy.** Rehearse it first on a
  restored copy of production ([rehearsal](rehearsal.md)), after a backup and its restore check:
  Mississippi's `ms_2026_general_all` has by far the most snapshots of any source, so it is the heavy
  case. Time it and read what it changes.

## What it does not do

It does not make old data readable by new parsers or the reverse: a source whose format changed keeps
its old reader, and adopting a retired id's history under a current one is a separate step. It
renames one source to one new id and nothing else.
