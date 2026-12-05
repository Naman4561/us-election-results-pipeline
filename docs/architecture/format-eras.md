# Format eras: reading a state's older files after its feed changes

A state's files can change while an election is being counted (a column added, a member renamed, a
race added or moved). Snapshots collected before the change stay in the archive, and the pipeline
must keep reading them: to reproduce a publication, to republish, to adopt a retired source's
history. This is how, and the rule for who may use it. The code is `parsers/eras.py`; each parser
that keeps an era names it in its module's `ERAS`; the tests are `tests/test_eras.py`.

## The rule

1. **Live collection reads the current format only.** If a state goes back to an old format or
   serves a broken file, the snapshot fails its checks and the last good publication stays, as it
   does for any bad file. Nothing in `ERAS` is consulted.
2. **Re-reading a stored snapshot may use an era.** A replay, a reproduction or an adoption reads a
   snapshot that was accepted when it was collected, with the reader of the format it was in.
   `parse_source(..., rereading=True)` says so (the workflow sets it for a replay, reproduction for
   a reproduction).
3. **An era that lacks contests is for adopting history only.** A format that never carried a race
   (Minnesota before the governor's race was read) is read only in the adoption job
   (`scope.earlier_snapshot()`), and its publication says which contests it lacks
   (`absent_contests`). It is never a live publication.
4. **An era is a reader and its definition, nothing looser.** It is checked as strictly as the
   current format is: the archive is validated against the definition it was collected under, every
   row passes the same reconciliation, and a file that is in no era fails.

A parse of an era's snapshot is recorded in the parse report as `format_era`, and kept apart in the
parse cache from a parse of the current format (the cache key names the era).

## An era

```python
ERAS = (
    eras.Era(
        "before-governor",           # the feed's own words for what it was
        detect,                       # (archive_path) -> bool, from the archive's contents only
        legacy_source,                # (source) -> the definition it was collected under
        parse=None,                   # its own reader, if the format needs one (default: the state's)
        absent=frozenset({"MN-ST-GOV"}),  # contests its archives never carried
    ),
)
```

`detect` looks at the archive only (its member names, or the rows of one member), never at the
date. Each era has one stored archive in `tests/fixtures/eras/STATE/NAME.zip`, a real file the state
served, and `tests/test_eras.py` checks for every era that: only it detects that archive; the
current definition does not read it; live collection refuses it; and an adoption reads it with the
contests it lacks named. A new era with no archive fails that test. The archive also needs a record
of where it came from and its SHA-256 in `tests/fixtures/eras/provenance.json`
(`tests/test_fixtures.py` fails for any fixture file without one).

## When a state changes its format during an election

1. The new file fails the current checks. The source keeps its last good publication and the
   failure shows on the monitor, as for any bad file. Save the new archive (the stored snapshot is
   already in `data/raw`).
2. Make the new format the current one: change the parser and the source's definition (members,
   columns, URL) for the new file, and add a fixture of it.
3. Keep the old format readable: add an `Era` to the parser module's `ERAS` for it, with a
   `detect` that is true for the old archives only, the old definition as `source`, and the old
   reader as `parse` if the new reader cannot read it. Copy one real old archive to
   `tests/fixtures/eras/STATE/NAME.zip` and record it in `provenance.json`. The tests above then
   cover it.
4. Ship. The next reproduction and republish read each stored snapshot with its own era's reader.

## What is not covered

* **Texas** results pages saved as `results.html` (the first hours of collection, before the
  results feed was used) have no reader. **Mississippi's** earliest collection is a bundle of an
  earlier version (its manifest says version 1, under a county contract that is no longer in the
  repository, with only some of the counties' files), which the current bundle reader refuses. They
  are left in their old source's history, reported as failed by `deploy adopt-history`.
* **Nebraska's** old files are an era (`before-house`): the feed held the statewide races before it
  held the House districts. **Minnesota's** are one too (`before-governor`).
* **New Jersey's** import zip is handled by its parser's older `stored_source` hook, not `ERAS`;
  it works the same way for stored snapshots and could be moved onto `ERAS` the next time that
  parser is touched.
* **North Carolina's** write-in candidate certified after a snapshot was taken is not an era: it is
  tolerated by the reviewed-roster check while adopting history (`scope.earlier_snapshot()`), and
  only a registered write-in.
