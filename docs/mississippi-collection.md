# Mississippi county collection

Mississippi has no statewide results feed, so the pipeline collects the 2026 U.S. Senate race, and
House districts 1–4 once they are turned on ([House districts](#house-districts)), county by county
across all 82 counties (a county bundle; see [data collection](architecture/data-collection.md#county-bundles)).
Thirteen counties publish a report the collector can poll; the other 69 are reviewed by hand. Every
county has since certified: all 82 were imported from their certified Official Recapitulations, and
the source is paused, official and final. A county with no report has no vote rows, and the dashboard
shows partial coverage until every county is in.

## County sources

| Route | Counties | Update rule |
| --- | --- | --- |
| Text Electionware PDF | DeSoto, Hancock, Hinds, Monroe, Pike | Parse and reconcile each accepted response |
| Hart HTML | Rankin, Sunflower | Parse and reconcile each accepted response |
| Official county article | Neshoba | Strict county, election and candidate checks |
| Reviewed, exact-hash PDF | Lauderdale, Madison, Warren, Lafayette, Lamar | Poll the original URL; changed bytes need a new reviewed transcription |
| Reviewed file intake | The other 69 | Obtain an official countywide report, review it, import it |

The canonical contract is `config/elections/2026-general/tables/ms-counties.json`; the research
inventory is [Mississippi county sources](mississippi-county-sources.md). An automatic county whose
site refuses the server (Hancock's front end returns 403 to the AWS host) can take a reviewed copy
through `import-county` while its feed has no accepted response; polling continues and the first
accepted response replaces it. Qualifications on a report (Lafayette excludes affidavits, Monroe
absentee and affidavit ballots, Lamar's printed clock is unreliable) are shown on the dashboard;
all precincts reporting does not mean every ballot is counted.

## Collection

`collectors/county_files.py` polls with bounded concurrency, timeouts and byte budgets inside the
cycle deadline. URLs are pinned, with one attempt per county per cycle and conditional requests where
supported. Challenges and malformed reports are rejected even on HTTP 200 and quarantined. A failed
county keeps its last validated bytes and check time, and another county can still advance. Downward
corrections are accepted; report generation times may not regress.

Each poll is a new bundle: a manifest and one slot per county (82 counties, 83 members). From manifest
version 3 each distinct report is stored once at `members/<raw_sha256>.bin` and its slot is empty; the
parser checks it against the manifest hash. Version 1 and 2 bundles embed the reports and still parse.
An image older than version 3 refuses those bundles, so after a rollback the first poll fetches every
county again.

## Reviewed county intake

Find a current official countywide Senate report (an older election, a precinct-only PDF, a media
total or an unofficial transcription is not acceptable) and keep the original bytes; the importer
does not bypass challenges or fetch URLs. Make a review template after collecting the source once,
fill every field after inspecting the report (the three candidates, exact counts, countywide scope,
official URLs, reviewer, timezone-aware observation time; unknown write-ins, denominators and report
times stay null; known totals must reconcile), then import:

```powershell
.\.venv\Scripts\python -m election_pipeline county-template --source ms_2026_general_all --county JACKSON --file C:\reports\jackson.pdf --output C:\reports\jackson-review.json
.\.venv\Scripts\python -m election_pipeline import-county --source ms_2026_general_all --county JACKSON --file C:\reports\jackson.pdf --review-json C:\reports\jackson-review.json --data-dir data
```

In production, copy the original and review into `data/county-intake/` (readable by UID 10001) and run
`deploy import-county --county JACKSON --file ... --review-json ...` from the release; the paths must
resolve inside `DATA_DIR`. The import runs in the release image with no network and no database
credentials, holds the source's lock (retry after a collection finishes; no timer needs stopping), and
preserves other counties' status. Repeating the same original and review is a no-op; changed counts for
the same file are rejected; a re-check that finds the same file is imported with a later `observed_at`
(`manual_confirmed`); a corrected original may reduce counts. The next cycle parses, loads, checks and
publishes it. Importing alone never updates the public database.

A manual county stays labelled **manual snapshot** until another reviewed import. After six hours the
monitor sends a reminder, not an alert, unless the county is final (`deploy county-final --county
NAME`: its reviewed report is its last before certification; a later import is still possible).

## Certified county recaps

Each county election commission files a signed **Official Recapitulation** (precinct columns and a
TOTAL column) with the Secretary of State, which posts the scans under
`https://www.sos.ms.gov/elections/electionresults/2026General/<County> County.pdf` (a few as
`<County>.pdf`). A county takes its recap through `import-county` with `"certified": true` and
`"certified_on"` (the commission's signature date) in its review. Any county may, including an
automatic one, and the review names the Secretary of State's URL. It is the county's final count: the
record is labelled `CertifiedRecap` (the dashboard shows **CERTIFIED**), the county is no longer
polled, and only another certified recap can replace it. Recaps are scans of every precinct (up to 40
MB and 120 pages); their text layer is OCR and is checked against the county and election only when it
reads cleanly, and the review is bound to the file's SHA-256 either way. Read the three candidates from
the TOTAL column, never from precincts, and leave write-ins null when none is printed.

### House districts

A certified review may also carry `"house"`: each congressional district's TOTAL from the recap. The
candidates and the district covering most of each county are in `tables/ms-house.json`. The districts
are published only once turned on, after the recaps are in:

```bash
deploy ms-house --enable --allow-missing WALTHALL
```

It refuses while any county other than those named lacks a certified House count, or a district has no
county at all, and records the setting in the bundle. The next run publishes MS-01 to MS-04 as sums of
certified counties; a district with a county still missing is labelled partial and names it.
`--disable` returns to the Senate alone.

## Certification

The Secretary of State's statewide recap sheet replaces the county collection. `parsers/ms.py`
(`parse_recap`, imported as `certified-recap.csv`) requires all 82 counties and the three candidates
with their parties, sums each candidate's counties to the printed statewide total, and refuses anything
else, including Senate write-in rows. It is read for the Senate only, so certifying from it publishes
the Senate alone. A recap in another layout is refused, not misread. Mississippi's own certification
(Nov 30, 2026) approved the county snapshot instead (`--approve-snapshot`, see
[certified results](certification.md)), which carries the Senate race and House districts 1–4, so all
five races are published as official.

```bash
deploy certify --source ms_2026_general_all --certified-file INBOX_FILE \
    --certified-name certified-recap.csv --sha256 HASH --downloaded-at UTC_TIME \
    --certified-on 2026-11-13 --attested-by "NAME" --evidence-url https://www.sos.ms.gov/...
```

Collection pauses first and the source stays paused as official, so later county changes are not
collected; every county then reads as current from the recap.

## Database and presentation

Vote rows go into the shared results tables. County collection status is the unit status every county
bundle has (`landing.unit_status`, published as `serving.unit_status`; the `ms` schema holds it for
publications made before migration 033), checked by dbt's `tag:unit_status` models and tests, and frozen
under the same publication ID. Percentages cover the three named candidates in accepted counties, not
all statewide ballots; write-ins stay separate. Mississippi is neutral nationally and excluded from
party-lead totals while coverage is partial or manual.

## Tests

The PostgreSQL acceptance test (`tests/test_mississippi.py`) checks the real 13-source bundle, reader
permissions, preservation after failed validation, and a synthetic 82-county bundle that never goes to
production.
