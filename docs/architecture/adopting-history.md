# Adopting a retired source's history

When a source is replaced by another (`mn_2026_general` by `mn_2026_general_all`), the old id keeps
its snapshots and publications, and the new one starts with none of them. `deploy adopt-history`
re-reads the old id's snapshots with the **current** parser and publishes the result under the
current id, so the replaced id can be retired without losing the history. It is the second of the
two ways to keep history ([renaming a source](renaming-a-source.md) is the first: the same source
under a better id). The code is `deployment/adopt.py`, the job it runs in the release image is
`commands/run_adopt.py`, and the tests are `tests/test_adopt.py`. **It has not been run on
production**: it is rehearsed first on a restored copy (see "Before the first adoption").

## What it makes

* For each old snapshot that the old id published as something other than `test`, a
  **historical publication** under the new id: frozen exactly as any publication is (the same
  checks, the same tables), but **never in `serving.current_publications`**. The dashboard reads a
  source only through that table, so adopted history cannot appear on it. It is in
  `serving.publications` and `serving.contest_results` and the other serving tables, for looking
  back.
* A record of each adoption in `ops.history_adoptions`: the old snapshot and publication, the new
  ones, the status it was published with, the parser code that read it, and `absent_contests`.
* The old snapshot's raw file and the record of when it was first seen, under the new id.

## What `absent_contests` says

The contests of the state's **current** definition that the adopted publication holds no results
for. A file that never carried a contest has it here: the old Minnesota files held the U.S. Senate
and House races and no governor's race, so every adopted Minnesota publication lists `MN-ST-GOV`.
That is "not tracked at this time", which is different from a contest that was tracked and has no
votes. The run prints how often each contest was absent, so a contest missing from a state that
should have had it shows at once.

## What is adopted, and what is left

* **Adopted:** each snapshot with a publication whose status is `unofficial` or `official`, oldest
  first, with the status of its latest such publication.
* **Left:** a snapshot only ever published as `test`, and one never published. The `test`
  publications of the five Minnesota, Mississippi, North Carolina, Nebraska and Texas sources were
  all made on election day before the first results and hold no votes (checked in the raw files
  on Dec 4): zero votes in every row. They stay in the old id's history and in the backups.
* **A snapshot also collected under the new id** (the same bytes: 18 of North Carolina's, 1 of
  Texas's) is not copied: the new id's snapshot is used, the earlier first-seen time is kept (the
  old id saw it first), and a publication that already exists for it with the same code and status
  is linked, not built again.

## How it runs

`deploy adopt-history --from OLD --into NEW` is a dry run: it prints how many snapshots it would
adopt and why the rest are left, how many raw files are already under the new id, how many are
missing from disk, and its `conflicts` (empty when it can run). `--apply` does it, with the
worker held and no backup running (as `rename-source` does). For each snapshot, oldest first:

1. The raw file (and the county reports a bundle names beside it) is linked under the new id's
   directory (a hard link where the disk allows it, else copied), with the owner and mode of the old
   one, and checked against its SHA-256. A file that does not match its name is refused.
2. The snapshot is registered under the new id and the old id's first-seen records for it are
   copied (the originals stay).
3. The release image's job `scripts/run_adopt.py` parses the snapshot, loads it, and publishes it
   as history. It is given the publication adopted just before it, so each publication's "votes
   last changed" time is relative to the one before, as it is for live ones.
4. The adoption is recorded, after checking that the job published the snapshot it was given.

`--changed-only` adopts only the snapshots whose vote totals differ from the snapshot before them (the
first is always adopted): a source collected every few minutes holds many snapshots with the same
votes, which stay in the old source's history. Nebraska's 745 published snapshots were 53 distinct
results. The comparison is of vote totals only, not precincts reporting.

A snapshot that fails is reported and left; the others go on. **Run it again** to adopt what is
left: a snapshot already adopted is skipped. `--limit N` stops after N snapshots, which splits a
large adoption (Nebraska has 745) into windows.

## Retiring the old id

Adopting does not remove anything from the old id. Retiring it (taking its row out of
`serving.current_publications` and the catalog, and later its data from the disk) is a separate
step, taken only when the adopted history has been checked: that the number of adopted snapshots is
what the dry run said, that `absent_contests` is what was expected, and that the dashboard is
unchanged.

## Before the first adoption

* Ship migration 036 (and 035) in an ordinary release first: `adopt-history` refuses to run until
  `ops.history_adoptions` exists.
* **Rehearse on a restored copy of production**, after a backup and its restore check, and time
  it. A publication is a full dbt build, so Nebraska's 745 are the long case.
* While it runs, the worker timer is held; each job overwrites the source's last run report
  (`runs/<source>/latest.json`) as a replay does, and the next worker cycle writes it again.

## What it does not do

It does not change what the dashboard shows, the live publication of any source, or the old id's
rows. It does not adopt the `test` publications. It does not make a parser read a format it
cannot: a snapshot the current parser refuses is reported as failed, not adopted, and needs a
reader for its era ([format eras](format-eras.md)). Minnesota, Nebraska and North Carolina's
older files are read that way; Texas's `results.html` pages and Mississippi's first collection are not.
