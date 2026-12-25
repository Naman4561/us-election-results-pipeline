# Manually acquired official result files

Manual acquisition replaces HTTP collection for one source; it keeps the same parser, raw archive,
database tables, dbt checks, publication gate, restore gate and dashboard. Thirteen states are
imported this way: Kansas, Kentucky, Maine, Michigan, Missouri, New Hampshire, Nevada, New York, Ohio,
Oklahoma, Pennsylvania, Tennessee and Wyoming. Each is a source whose site refuses automated clients,
closed its feed, or posts results only as documents. Illinois, New Jersey and Wisconsin were imported
this way as zips assembled county by county and are now [county bundles](architecture/data-collection.md#county-bundles),
where a county's report that its site refuses is still saved by hand (`deploy import-county`); their
earlier zips stay archived and replayable. Which sources are manual is declared in the election
definition (`[acquisition] mode = "manual"`, with the freshness limit and final flag) and recorded in
the production catalog.

The importer takes one file per import, the source's `primary_filename`: a state's own export
(Ohio's `results.xml`, Michigan's `results.txt`, a PDF) or, where the results come in several files,
one zip assembled from them ([multi-file imports](#multi-file-imports)). The file must state its
report time, or the operator declares the time the site showed (`--generated-at`, ISO with zone;
the receipt records `source_generated_basis=operator_declared`).

## Provenance and validation

The operator downloads the file through a normal browser, records its UTC download time and SHA-256,
and places it under the data directory's `inbox/` (readable by container UID 10001). The importer reads
the bytes once, checks the SHA-256, and writes a deterministic zip holding the exact file under
`primary_filename`. The full parser runs in a temporary directory before the archive is committed;
HTML challenges, wrong elections, missing roster or geography coverage, inconsistent counts, future
report times and reports older than the last published one are rejected (vote corrections may decrease
totals).

A successful receipt records `outcome=manual_imported` and `acquisition_method=manual`, with a NULL
HTTP status, the configured URL, the submitted file's name, hash and size, the archive hash, the parser
fingerprint, the declared download time, the import time and the file's own generation time. It is
linked to the snapshot in `ops.fetch_attempts`; publication uses the download time for first
observation and the generation time (a document timestamp, not an HTTP header) as the source
modification time. An import does not write the HTTP collector's state.

## Configuration and first publication

The worker polls only `acquisition = "http"` sources, so a manual one is never fetched. From the
current release (`R`; see [deployment](deployment.md)):

```bash
manual() { sudo "$R/.venv/bin/python" "$R/scripts/manual_source.py" "$@"; }
deploy register --source oh_2026_general             # a state not yet in the catalog
manual configure --source oh_2026_general   # the definition's freshness limit and final flag
manual import --source oh_2026_general --file INBOX_FILE --sha256 HASH --downloaded-at UTC_TIME
manual promote --source oh_2026_general
```

`import` prepares a private candidate in the release image; making it public is as for any new state:
a backup, `check-restore`, `deploy start-dashboard --source ...`, `deploy activate` with the restore
report. `deploy go-live --manual-file INBOX_FILE --sha256 HASH --downloaded-at UTC_TIME` does all of it
([sources](sources.md#adding-a-state-in-production)); add `--stop-before-activation` to compare the
totals with the official report first.

## Multi-file imports

Where a state's results come in several files they are imported, unchanged, as one `results.zip` whose
parser reads every member: either **assembled as results come in, with a manifest** (how Illinois, New
Jersey and Wisconsin were imported; Nevada's zip holds the results app's own manifest and the files it
names, each checked against the SHA-256 it gives), or **a fixed set of the state's files** (Maine's
tabulation spreadsheets and ranked-choice summary, New Hampshire's four spreadsheets, Kentucky's seven
saved pages, each under the member name its parser expects). Oklahoma's zip is the state's own export.

Each import is the previous one with files added or replaced, rebuilt by `scripts/pack_import.py` from
the previous import and an additions file. A parser declares its zip's layout (`PACK`); the tool fills
in every file's SHA-256, refuses a file nothing names or a named file that is missing, and writes a
deterministic zip (same inputs, same SHA-256).

```bash
python scripts/pack_import.py pack --source wi_2026_general --base wi_results_12.zip \
    --add round13/additions.json --out wi_results_13.zip
python scripts/pack_import.py check --source wi_2026_general wi_results_13.zip
```

An additions file is `{"remove": [...], "members": {member: path}, "entries": {place: entry}}`
(`election_pipeline/packing.py`). A report no reader takes (a scan, a one-off layout) is transcribed
into a review bound to the report's SHA-256 and signed by the operator who checked it
(`scripts/review.py write`, `sign`, `check`; format in `election_pipeline/reviews.py`). Every release
replays each published manual source's last import under its new image, so a change that breaks one
of these parsers stops the release, not the next import.

## A state added from its certified results

A state with no election-night source (Wyoming) is added from its certified canvass alone: configure it
for manual imports as above and make its first import the certified file, named for the reader that
checks it (`certified-<format>`, `parsers/certified.py`), with the operator's attestation:

```bash
deploy register --source wy_2026_general
manual configure --source wy_2026_general
manual import --source wy_2026_general --file INBOX_FILE --sha256 HASH --downloaded-at UTC_TIME \
    --certified-name certified-results.zip --evidence-url https://sos.wyo.gov/...
manual promote --source wy_2026_general
```

The candidate is official and carries the attestation; no further import is due. It is made public
like any new state.

## Certification

When a state certifies a manual source's results by labeling its own file official (Oklahoma's board
marked its county export "OFFICIAL RESULTS"), check the totals, then import that file as
`certified-official-<primary_filename>` with the attestation and `--publish`:

```bash
manual import --source ok_2026_general --file INBOX_FILE --sha256 HASH --downloaded-at UTC_TIME \
    --certified-name certified-official-results.zip --publish \
    --certified-on 2026-11-10 --attested-by "NAME" --evidence-url https://oklahoma.gov/elections/...
```

It is read by the state's parser after the feed's payload checks, published as official with the
attestation, and the source is marked final. A certificate published only as a document is
transcribed instead (`certified-results.csv`; see [certified results](certification.md#operator-attested-certification)).

A state that certifies race by race (Tennessee's General Assembly certifies its Governor in January)
is imported with the races still pending named, `--pending-contest TN-ST-GOV --pending-note "..."`:
they are shown as unofficial and the catalog remembers them. A certified file that carries such a race
from the unofficial results names it in its parse (`pending_contests`), and publication refuses an
attestation that does not hold it back. Once the state certifies it, import the certified file without
it.

## Later updates

Once public, another official file goes through the same `import --publish`: the normal parser, load,
dbt validation and atomic publication; failed input leaves the current publication untouched, and
identical input reuses the archive and publication. An import and a promotion for a source share an
operation lock. A newer report time is required to move beyond the previous one (equal times are
allowed for identical or corrected files); counts need not increase.

The dashboard labels a manual state `UNOFFICIAL · MANUAL SNAPSHOT` with the source report time.
Monitoring compares the last published file's declared download time with a per-source limit (default
six hours); a rejected import does not refresh the clock. When the issuer says it will not update its
unofficial results again (Kansas), configure the source with `--final`, or mark a public one with
`manual final --source NAME` (Ohio, until it certifies): the monitor then never reports it overdue.

## Validation

`scripts/check_pipeline.py --pattern test_manual.py` runs the manual tests, including the database
test (receipt linkage, NULL HTTP status, timestamps, dbt validation, publication and replay), which
needs the disposable `*_test` database; `npm test` runs the dashboard's.
