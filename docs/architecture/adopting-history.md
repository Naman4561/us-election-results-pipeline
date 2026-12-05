# Adopting a retired source's history

When a source is replaced by another (`mn_2026_general` by `mn_2026_general_all`), the old id keeps
its snapshots and publications, and the new one starts with none of them. `deploy adopt-history`
re-reads the old id's snapshots with the **current** parser and publishes the result under the
current id, so the replaced id can be retired without losing the history. It is the second of the
two ways to keep history ([renaming a source](renaming-a-source.md) is the first: the same source
under a better id). The code is `deployment/adopt.py`, the job it runs in the release image is
`commands/run_adopt.py`, and the tests are `tests/test_adopt.py`. Its design was rehearsed on a
restored copy of production ([rehearsal](rehearsal.md)) and it has since been used on production
(see "What has been adopted").

## What it makes

* For each old snapshot that the old id published as something other than `test`, a
  **historical publication** under the new id: frozen exactly as any publication is (the same
  checks, the same tables), but **never in `serving.current_publications`**. The dashboard reads a
  source only through that table, so adopted history cannot appear on it. It is in
  `serving.publications` and `serving.contest_results` and the other serving tables, for looking
  back. Its `published_at` is when it was adopted; the time its snapshot was first seen is in the
  fetch records copied with it, and the old publication it came from is in `ops.history_adoptions`.
* A record of each adoption in `ops.history_adoptions`: the old snapshot and publication, the new
  ones, the status it was published with, the parser code that read it, and `absent_contests`.
* The old snapshot's raw file and the record of when it was first seen, under the new id.

## What `absent_contests` says

The contests of the state's **current** definition that the adopted publication holds no results
for. A file that never carried a contest has it here: the old Minnesota files held the U.S. Senate
and House races and no governor's race, so every adopted Minnesota publication lists `MN-ST-GOV`; the
old Nebraska files held the statewide races and no House districts. That is "not tracked at this
time", which is different from a contest that was tracked and has no votes. The run prints how often
each contest was absent, so a contest missing from a state that should have had it shows at once.

## What is adopted, and what is left

* **Adopted:** each snapshot with a publication whose status is `unofficial` or `official`, oldest
  first, with the status of its latest such publication. With `--changed-only`, only those whose
  vote totals differ from the snapshot before them (see below).
* **Left:** a snapshot only ever published as `test`, and one never published. The `test`
  publications of the Minnesota, Mississippi, North Carolina, Nebraska and Texas sources were all
  made on election day before the first results and hold no votes (checked in the raw files): zero
  votes in every row. They stay in the old id's history and in the backups.
* **A snapshot also collected under the new id** (the same bytes) is not copied: the new id's
  snapshot is used, the earlier first-seen time is kept (the old id saw it first), and a publication
  that already exists for it with the same code and status is linked, not built again.
* **A snapshot the current code cannot read** is reported as failed and left (see "What it does not
  do").

## How it runs

`deploy adopt-history --from OLD --into NEW` is a dry run: it prints how many snapshots it would
adopt and why the rest are left, how many raw files are already under the new id, how many are
missing from disk, and its `conflicts` (empty when it can run). `--apply` does it. It takes the
worker's lock for the run and refuses to start while a backup is running or a worker cycle holds the
lock, so run it with the worker timer stopped, or in the gap between cycles (a worker cycle that
starts while it runs finds the lock held and does not run). For each snapshot, oldest first:

1. The raw file (and the county reports a bundle names beside it) is linked under the new id's
   directory (a hard link where the disk allows it, else copied), with the owner and mode of the old
   one, and checked against its SHA-256. A file that does not match its name is refused.
2. The snapshot is registered under the new id and the old id's first-seen records for it are
   copied (the originals stay).
3. The release image's job `scripts/run_adopt.py` parses the snapshot, loads it, and publishes it
   as history. It is given the publication adopted just before it, so each publication's "votes
   last changed" time is relative to the one before, as it is for live ones. The job reads the
   snapshot in the earlier-snapshot mode (`scope.earlier_snapshot`), which lets a reader take an old
   format for what it has ([format eras](format-eras.md)); live collection never sets it.
4. The adoption is recorded, after checking that the job published the snapshot it was given.

A snapshot that fails is reported and left; the others go on. **Run it again** to adopt what is
left: a snapshot already adopted is skipped, and a later run continues the chain from the last
adopted publication. `--limit N` stops after N snapshots, which splits a large adoption into
windows.

`--changed-only` adopts only the snapshots whose vote totals differ from the snapshot before them (the
first is always adopted, and so is one with no results to compare). A source collected every few
minutes holds many snapshots with the same votes, and they add nothing to the history; they stay in
the old source's history. The comparison is of vote totals only, not precincts reporting. Use it
where most snapshots repeat their predecessor's votes, as Nebraska's did.

## What has been adopted

A record of use (not a status that is kept up to date; the database has the current one in
`ops.history_adoptions`):

* Dec 4, 2026: all of Minnesota (68), North Carolina (63) and Texas (78 of the 80 published
  snapshots; the other two are the `results.html` pages below).
* Dec 4 to 5, 2026: Nebraska's first 50 snapshots, as one batch with `--limit`. Its other snapshots
  repeat the votes of the one before them, so the rest is adopted with `--changed-only` (53 of its
  745 published snapshots are distinct results).
* Mississippi is not adopted: its old snapshots are bundles of an earlier version (version 1, under a
  county contract that is no longer in the repository, holding a small part of the counties) and
  carry one unchanging result.

## Retiring the old id

Adopting does not remove anything from the old id. Retiring it (taking its row out of
`serving.current_publications` and the catalog, and later its data from the disk) is a separate
step, taken only when the adopted history has been checked: that the number of adopted snapshots is
what the dry run said, that `absent_contests` is what was expected, and that the dashboard is
unchanged. There is no command for it yet.

## Before adopting

* The release must have migrations 035 and 036, and `--changed-only` if you want it:
  `adopt-history` refuses to run until `ops.history_adoptions` exists.
* A publication is a full dbt build, so a source with many snapshots is a long run: use `--limit`
  and `--changed-only` rather than one long run.
* While it runs, each job overwrites the source's last run report (`runs/<source>/latest.json`) as
  a replay does, and the next worker cycle writes it again.
* A backup after the adoption holds it; a restore check on that backup shows the adopted rows in the
  restored database (`ops.history_adoptions`).

## What it does not do

It does not change what the dashboard shows, the live publication of any source, or the old id's
rows. It does not adopt the `test` publications. It does not undo itself: there is no command that
removes an adoption. It does not make a parser read a format it cannot: a snapshot the current
parser refuses is reported as failed, not adopted, and needs a reader for its era ([format
eras](format-eras.md)). Minnesota's and Nebraska's older files are read that way, and North Carolina's
through the earlier-snapshot tolerance of a write-in certified after the snapshot was taken. Texas's
`results.html` pages and Mississippi's early archives have no reader.
