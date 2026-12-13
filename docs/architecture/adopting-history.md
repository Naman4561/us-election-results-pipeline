# Adopting a retired source's history

When a source is replaced by another (`mn_2026_general` by `mn_2026_general_all`), the old id keeps
its snapshots and the new one starts with none. `deploy adopt-history` re-reads the old id's
snapshots with the current parser and publishes them under the new id, so the old id can be retired
without losing the history. (A rename is the other way: [renaming a source](renaming-a-source.md).)
Code: `deployment/adopt.py`, `commands/run_adopt.py`; tests: `tests/test_adopt.py`.

## What it makes

- A **historical publication** per adopted snapshot: frozen like any other, but never in
  `serving.current_publications`, so no dashboard shows it. Its `published_at` is the adoption time;
  when the snapshot was first seen is in the fetch records copied with it.
- A row in `ops.history_adoptions`: the old and new snapshot and publication, the status, the parser
  code, and `absent_contests`: the contests of the state's current definition the snapshot has no
  results for (the old Minnesota files had no governor race, the old Nebraska files no House races).
  That means "not tracked then", not "no votes".

## What is adopted

- Each snapshot the old id published as `unofficial` or `official`, oldest first.
  `--changed-only` keeps only those whose vote totals differ from the one before (the first is
  always kept): most polled snapshots repeat their predecessor's votes.
- Left out: snapshots only ever published as `test` (election-day zero-vote pages) or never
  published, and snapshots the current code cannot read (they are reported as failed).
- A snapshot already collected under the new id (same bytes) is reused, not copied.

## Running it

`deploy adopt-history --from OLD --into NEW` is a dry run: counts, what is left and why, missing
files, and `conflicts` (empty when it can run). `--apply` adopts. It takes the worker's lock, so run
it with the worker timer stopped or between cycles, and not during a backup. Per snapshot it links
the raw file under the new id (checked against its SHA-256), copies the first-seen records, has the
release image parse, load and publish it in the earlier-snapshot mode ([format eras](format-eras.md)),
and records the adoption. A failed snapshot is reported and left; run it again to continue, or use
`--limit N` to work in windows. A publication is a full dbt build, so large sources take a while.

## What has been adopted (a record, not a live status)

Dec 4 to 5, 2026: Minnesota (68), North Carolina (63), Texas (80: 78 at first, then the two early
`results.html` pages once the `legacy-html` era could read them) and Nebraska (58: the first 50
snapshots, then the 8 later ones that changed votes, with `--changed-only`; 53 of its 745 published
snapshots were distinct results). The old ids of Minnesota, North Carolina, Nebraska and Texas were
retired on Dec 5.
Mississippi was not: its old snapshots are a version-1 bundle under a contract no longer in the
repository, with a few counties and one unchanging result.

## Retiring the old id

`deploy retire-source --from OLD --into NEW` is a dry run: it shows the old id's live publication,
how much is adopted, how many snapshots could still be adopted, and `conflicts`. It refuses an id
that is still in the election definition or the catalog, a successor that is not a live source, an id
with nothing adopted, and one with no live publication. `--apply` removes the old id's row from
`serving.current_publications` in one transaction and records it in `ops.source_retirements`;
`--restore` puts it back as it was. It also refuses while snapshots that could be adopted remain,
unless `--leave-unadopted` says they are meant to stay (snapshots no reader takes); add
`--changed-only` if the adoption used it. Nothing else is removed: snapshots, publications, fetch
records, adopted history and files on disk stay, and the nightly reproduction stops listing the id
as not configured. Removing its data from the disk is a separate step, not yet automated.

## Test publications of an unofficial source

A source brought up as `test` keeps the publications it made then as `test` after `deploy
mark-unofficial` moves it (that command only changes what it publishes from then on).
`deploy reclassify-publications --source ID` is a dry run: it counts the source's `test`
publications and lists any that cannot move. `--apply` relabels them `unofficial` in one
transaction. Nothing else about a publication changes. A publication that already has an
`unofficial` twin (same source, release and transform) is left as `test`, because the table holds
one row per source, release, transform and status; its id is in `left_as_test`. It refuses a
source whose live publication is still a test one: move the source with `mark-unofficial` first.
The result of `--apply` lists the ids it changed, which are the only `test` rows to put back if it
ever has to be undone.
