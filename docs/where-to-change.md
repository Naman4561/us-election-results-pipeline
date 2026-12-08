# Where to change what

The common edits, and the file each one starts in. The names under `src/election_pipeline/` are
short; the package docstring of each directory says what it holds.

## A state's results

| To change | Start in | Check with |
| --- | --- | --- |
| How a state's file is read (a new column, a new label) | `parsers/<state>.py` | the state's tests under `tests/`, then regenerate the goldens |
| A state's races, source address or acquisition | `config/elections/2026-general/states/<ST>.toml` | `scripts/regenerate_registry_golden.py` |
| A state's candidates or counties | `config/elections/2026-general/rosters/<ST>.json`, `counties/<ST>.json` | `election tools review-rosters` |
| How a platform's file is fetched (Clarity, Enhanced Voting, ...) | `collectors/<platform>.py` | `tests/test_collection.py` |
| County-by-county collection (IL, WI, NJ, MS) | `collectors/county_files.py` (the `Cycle` class) | `tests/test_county_collection_branches.py` |
| An older format a state used earlier | `parsers/eras.py` and the state's parser ([format eras](architecture/format-eras.md)) | the state's tests under `tests/` |
| A new state | [adding a state](adding-a-state.md) | `scripts/check_pipeline.py` |

A change to a parser or an election definition changes the parse goldens. Regenerate them with
`scripts/regenerate_goldens.py` (`--check` shows what would change, `--source ID` limits it to one
state) and read the diff before committing it.

## How results are stored and shown

| To change | Start in |
| --- | --- |
| A table or column | a new file in `migrations/` (never edit an applied one) |
| How results are modelled or tested | `dbt/models/`, `dbt/tests/` |
| How a release is validated and published, or ordered against the live one | `publication.py`; a state's own ordering rules are in `release_rules/<slug>.py` |
| The public dashboard | `dashboard/server.py` (the API) and `dashboard/static/` (the page) |
| A party, a vote method, a Senate class | `config/parties.toml`, `methods.toml`, `senate_classes.toml` |

## Running production

All of these are in `deployment/`; its package docstring maps the modules.

| To change | Start in |
| --- | --- |
| What the 15-minute worker runs, skips or retries | `deployment/worker.py` |
| How a release is staged, checked and made current | `deployment/releases.py`, `deployment/release_checks.py` |
| What a source's release check depends on | `deployment/release_checks.py` (`check_keys`) |
| Pausing, marking final, moving a source's acquisition | `deployment/catalog_edits.py` |
| Registering, promoting or certifying a source | `deployment/lifecycle.py` ([certification](certification.md)) |
| Moving the public dashboard | `deployment/activation.py` |
| The nightly reproduction | `deployment/reproduction.py` |
| Backups and restore checks | `recovery.py`, `commands/production_recovery.py` ([backups](backups.md)) |
| A timer or a service | `deploy/systemd/` |
| A command's name or arguments | `commands/<name>.py`, then regenerate [commands.md](commands.md) with `election tools command-reference` |

## Tests

Tests sit beside what they cover and are named for it: `tests/test_<module>.py`, and for the
deployment modules `tests/test_<deployment module>.py`, which share the catalog fixture in
`tests/deployment_case.py`. Patch a name in the module that looks it up, not the module that defines
it. Many tests need Linux or PostgreSQL and are skipped on Windows; CI runs them all.
