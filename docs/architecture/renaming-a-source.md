# Renaming a source, with its history

A source id (`nc_2026_general_all`) is the key a source's snapshots, fetch attempts and publications
are stored under. Naming mistakes, and ids that stop describing their source, have to be correctable
without losing that history; a catalog edit cannot do it (`deploy edit-catalog` refuses to rename a
source that has ever published, because everything below would be left under the old name).

**Status: the dry run exists; the rename does not.** `deploy rename-source --from OLD --to NEW` lists
everything the id is attached to and whether the new id is free, and changes nothing
(`deployment/rename.py`, `tests/test_rename.py`). Applying a rename is the first operation here that
edits production rows in place, so its design is written down first.

## What an id is attached to

Found by scanning every text and JSON column of the `ops` and `serving` schemas for the id, so a use
nobody remembered is found too. On production, for `nc_2026_general_all` (December 4, 2026):

| Where | What | Rows |
|---|---|---|
| `ops.sources.source_id` | the key (primary key) | 1 |
| `ops.snapshots.source_id`, `.raw_path` | the raw archives (`raw/NC/2026-11-03/<id>/<sha>.zip`) | 110 |
| `ops.fetch_attempts.source_id`, `.metadata` | every collection attempt, and the id and archive path inside its JSON | 3,251 |
| `ops.processing_releases.report_path`, `.parser_report` | each parse's report (`/app/data/parsed/<id>/…`) and the id inside it | 182 |
| `ops.load_attempts.input_report_path` | the report a load read | 3,545 |
| `ops.publication_attempts.run_results` | a publication's run record | 17 |
| `serving.publications.source_id` | every publication | 126 |
| `serving.current_publications.source_id` | the live one | 1 |

On disk (the data directory): `raw/<STATE>/<date>/<id>/` (222 MB), `parsed/<id>/` (670 MB),
`metadata/<id>/` (14 MB), `state/<id>.json` (the collector's state), `locks/<id>.lock` and
`<id>.pipeline.lock`. In the deployment control state: the catalog entry, and the release checks, the
worker's idle ledger and any saved candidate that mention it.

Two things follow from the id's other uses. **The source's signature includes its id**
(`Source.signature`), so a stored parse report of the renamed source is "for a changed source" and is
parsed again, from the raw archive, which is kept. And **a backup made before a rename holds the old id**
(its database dump and the paths of its files); restoring one is followed by the same rename.

## The rename (to build)

One command, `deploy rename-source --from OLD --to NEW --apply`, dry run first, in this order, stopping
at the first refusal:

1. **Preconditions.** The dry run has no conflicts; the new id is in the staged release's election
   definition (and the old one is not); the worker timer is held; no cycle or backup is running.
2. **Disk, then database, in one locked step.** Move the directories and files (a rename within one
   filesystem, so it is instant and keeps every byte); in one database transaction add the new
   `ops.sources` row, point the children at it, replace the id in the stored paths and JSON, and
   delete the old row; record `(old, new, when)` in `ops.source_renames`. If the transaction fails the
   moves are undone; if the process dies between them, running the command again finishes it (it finds
   which side has moved).
3. **The catalog.** The entry is re-keyed in the same locked update, then validated.
4. **Checks.** Every row that named the old id is counted again under the new one, the live
   publication is still the live one, and a reproduction of the source from its raw snapshot matches.
   Failing any of them stops the rename and says what moved.

## Decisions this needs from you

* **The dashboard window.** The active dashboard looks a source up by its id, so for the minutes
  between the rename and the new dashboard's activation that state would show "awaiting". Either the
  rename happens inside a release window with collection held (as the contest id change did), or the
  dashboard reads through `ops.source_renames` so both ids work. I recommend the release window: it
  needs nothing more, and the rename is rare.
* **`_all` ids whose clean name is taken.** `nc_2026_general_all` cannot become `nc_2026_general` while
  that id has its own history (63 snapshots, from before the all-races source). The older id has to be
  renamed out of the way first (for example to `nc_2026_general_v1`, so it stays readable and does not
  look like the current source), or the new name has to differ.
* **Size.** Mississippi's `ms_2026_general_all` has 1,476 snapshots, 13 times North Carolina's 110, so
  probably tens of thousands of rows to rewrite; still one transaction, but it should be rehearsed on a
  restored copy of production, not a test database, before it touches production.

## What it does not do

It does not make old data readable by new parsers or the reverse: a source whose format changed keeps
its old reader (Piece C), and adopting a retired id's history under a current one is a separate step
(Piece B). It renames one source to one new id and nothing else.
