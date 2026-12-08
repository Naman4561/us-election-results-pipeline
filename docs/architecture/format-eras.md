# Format eras: reading a state's older files

A state's files can change mid-election. Snapshots collected before the change must stay readable
(to reproduce, republish or adopt). A parser module keeps the reader of an older format as an `Era`
in its `ERAS` (`parsers/eras.py`); the tests are `tests/test_eras.py`.

## The rule

1. **Live collection reads the current format only.** An old format served again, or a broken file,
   fails its checks and the last good publication stays.
2. **Re-reading a stored snapshot may use an era** (a replay, a reproduction, an adoption), since it
   was accepted when collected.
3. **An era that lacks contests is for adopting history only** (`scope.earlier_snapshot()`), and its
   publication lists them as `absent_contests`.
4. **An era is as strict as the current format:** the archive is checked against the definition it
   was collected under, and every row passes the same reconciliation.

The parse report names the era (`format_era`), and so does the parsed folder's name, so an era's
parse is never taken for the current format's.

## An era

```python
ERAS = (eras.Era("before-governor",         # the feed's own words
                 detect,                    # (archive_path) -> bool, from the contents only
                 legacy_source,             # (source) -> the definition it was collected under
                 parse=None,                # its own reader, if needed
                 absent=frozenset({"MN-ST-GOV"})),)
```

Each era has a real archive in `tests/fixtures/eras/STATE/NAME.zip`, recorded in
`tests/fixtures/eras/provenance.json`. The tests check that only that era detects it, that the
current definition and live collection refuse it, that the loader accepts its parse report, and that
an adoption reads it with the missing contests named.

## When a state changes format

1. The new file fails the current checks; the last good publication stays up. The snapshot is
   already in `data/raw`.
2. Make the new format current: change the parser and the source definition, add a fixture.
3. Keep the old format readable: add an `Era` whose `detect` is true only for old archives, with the
   old definition and, if the new reader cannot read it, the old reader; add its fixture.
4. Ship. Replays and reproductions then read each stored snapshot with its own era.

## Illinois: a whole contract

Illinois's source changed what it reads, not one file. On election night each county's own site was
read (`tables/il-units-county.json`: 108 authorities, a dozen formats); after the canvass the State
Board's county pages are (`tables/il-units.json`: 102 counties, one format). The source id did not
change, so its publications and history stay one line. The module keeps both: the State Board's is the
current contract, and the `county-bundle` era reads an election-night bundle under the county one
(`il.using(il.COUNTY_TABLE)`), so older snapshots and the next election night still read. A bundle is
that era when its recorded policy fingerprint is the county table's.

## Not covered

- Mississippi's first collection (a version-1 bundle under a contract no longer in the repository)
  has no reader; adoption reports it as failed.
- Texas's `results.html` pages (the Secretary of State's page, before the Civix feed) are the
  `legacy-html` era: a table for every contest, no printed totals, and a blank count where no polling
  location had reported. The era reads all 40 contests the state has, so it lacks none. Its archive is
  the 8:10 PM election-night page, and its numbers equal what the old source published for it.
- New Jersey's import zip uses the older `stored_source` hook, which works the same way.
- A write-in certified after a snapshot was taken is not an era: the roster check tolerates it,
  only while adopting, and only a registered write-in.
