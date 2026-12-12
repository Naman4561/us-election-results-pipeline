# Adding a state

Every state shares the same tables, dbt models and data tests, parameterized by its
registry entry, so adding one usually needs no SQL. The exception is a vote method the
schema does not list yet: the allowed method names are a `CHECK` constraint, so a state
that reports its own needs a migration (Arizona's needed `028_arizona_methods.sql`).
What is written by hand is what depends on the official source: where it is, how to
read it, and who is on the ballot.

## Steps

1. **Register it:** the state's durable facts (name, local unit, and `parser_module` for a
   code that is a Python keyword, `in` or `or`) go in `config/states.toml`; everything
   about this election goes in its definition file `config/elections/<id>/states/<CODE>.toml`:
   `[races]` (House seats, `[0]` for at-large), vote `methods`, the flags that apply
   (`county_results`, `county_privacy_masking`, `collection_backend`, `method_note`) and
   `[acquisition]`. The registry checks each entry as it is built (the first method is
   `total_votes`, House seats sorted and unique, flags that cannot go together). A vote
   method not in `landing.result_methods`' check needs a migration that adds it.
2. **Describe the source** in the same file's `[source]`: URL, format, expected bundle
   members, and `min_interval_seconds = 600` (checked about every 10 minutes: the worker ticks every 5 minutes, and a source runs on the first tick after its interval). A
   manual source says `mode = "manual"` under `[acquisition]` (with `max_age_seconds`, and
   `final` once its issuer posts nothing more); its URL is the page an operator saves
   files from, and nothing polls it. A change to any definition file (a new state, a
   source's acquisition or settings) must also be accepted in the golden record
   `tests/fixtures/registry/registry_2026.json` and its SHA-256 in the fixture ledger:
   `python scripts/regenerate_registry_golden.py` (`--note TEXT` adds a line to the
   ledger's history) does both and prints what changed; `--check` changes nothing.
   A change to a parser or a fixture is accepted the same way in the parse goldens (the
   hash of each output file, the moved row sets, what the parse reports about itself):
   `python scripts/regenerate_goldens.py --source ID` rewrites that source's entries and
   their ledger hashes and prints each file that changed; `--check` changes nothing. A
   row or contest count that moved is printed, and edited by hand in `PARSED`
   (`tests/test_every_source.py`).
3. **Write the parser** `src/election_pipeline/parsers/<code>.py`. Its `parse` reads the
   official format, reusing a platform reader where the state uses one (`clarity`,
   `enhanced_voting`, `enr_platform`, `tally`, `workbook`, `readers`, `html`), checks
   the roster (step 4) and hands the rows to `parsers.results.finish`, which checks
   races and methods and derives the totals the source does not print. Pass
   `reconcile=True` when the source prints statewide and county rows that must agree
   exactly. Strict reads of counts, text, CSV, JSON and XML are `parsers.readers`; a state
   that posts a PDF reads it with `parsers.local.pdf` (set its own page limit); a state or
   county site on Clarity or Enhanced Voting uses `clarity.site_summary` or
   `enhanced_voting.site_summary`; and a state whose reports print candidates the way
   Illinois, New Jersey and Wisconsin's do gives its contest table a `names` entry
   (`drop`, `write_in`, `unknown`) and splits contests with `parsers.local.ballot.Race`.
   If the state later changes its file format, keep the old reader readable as an era
   ([format eras](architecture/format-eras.md)) rather than replacing it.
4. **Record the roster** in `config/elections/<id>/rosters/<CODE>.json`:
   the candidates and counties of every race. The parser checks it with
   `parsers.scope.verify_rows` (or `verify_scope` per race; the platform readers already
   do). `scripts/review_rosters.py` prints what a captured snapshot implies; a person
   reviews it before it is committed.
5. **Draw the map:** `python scripts/fetch_boundaries.py --states XX` writes
   `dashboard/static/xx-map.json` from the pinned Census vintage (`tigerWMS_ACS2026`), the
   kind of place taken from the state's `local_unit`. Every response it downloads is kept
   by SHA-256 under `map-sources/` (committed), and `--offline` rebuilds the same file from that
   archive alone. To see what a rebuild would change before it replaces a map, write it
   elsewhere (`--output DIR`) and run `python scripts/compare_maps.py DIR`.
6. **Add fixtures and tests:** captured official files with a `provenance.json`
   (`tests/test_fixtures.py` checks every file's SHA-256 against it), an entry in
   `tests/snapshots.py` that stores them as the collector or `deploy import` would, and
   the figures they parse to in `PARSED` (`tests/test_every_source.py`). The source's own
   test file keeps what is specific to its format: its rejections (a missing county, a
   changed candidate, methods that do not add up) and the figures it reports. Run the dashboard's checks too
   (`npm test`, `tests/dashboard.test.cjs`): they count the map's states and pin how
   some states are shown, and CI runs them on every release.
7. **Document it:** its row in [states.md](states.md) (source, races, county detail,
   methods, known limits), its place in the platform diagram of
   [data collection](architecture/data-collection.md) (`tests/test_docs.py` checks
   every state is there once), and its count's status in
   [state-status.md](state-status.md).
8. **Deploy** it private first, then make it public:
   [adding a state in production](sources.md#adding-a-state-in-production). A state
   whose files are saved by hand is configured for manual imports and imported as in
   [manual results](manual-results.md), which also covers how a multi-file import's zip
   is built.

## What checks it

`tests/test_registry.py` runs over every registered state, so a new one is covered
without copying tests. It fails when a state lacks a source, parser, map or a roster
matching its races (Alaska and Mississippi, which check a reviewed scope file of their
own, are named there instead), when its parser does not check the roster, when a
configured source belongs to no state, or when the races do not match the offices the
entry declares. `tests/test_every_source.py` runs every source's snapshot through the
same checks: it parses, verifies, converts and replays; it parses the same beside an
earlier snapshot with higher counts (a downward correction is just another snapshot);
it draws on its map and dashboard; and (with the test database) it loads, validates and
publishes, and the dashboard reads it back. It fails when a configured state has no
snapshot.

At run time the parser stops with `validation_failed` on an unexpected race, candidate
or county, or on methods that do not add up, and dbt's data tests stop publication on an
incomplete release, inconsistent candidate counts or county rows that do not reconcile
(`exact`, `masked` for privacy-masked states, or `none` without county results). Each
release checks every published source again under its new image, manual ones included.
