# us-election-results-pipeline

Collection, validation, publication and a public dashboard of official 2026 U.S.
general-election results: every Senate, Governor and House race of all 50 states, taken
only from each state's own election office.

| Read | For |
| --- | --- |
| [docs/architecture/](docs/architecture/README.md) | How data moves from official files to the dashboard |
| [docs/states.md](docs/states.md) | Each state's source, races, county detail, vote methods and known limits |
| [docs/state-status.md](docs/state-status.md) | Where each state's results stand: how they are collected, official or unofficial, the newest data |
| [docs/adding-a-state.md](docs/adding-a-state.md) | Adding a state: definition file, parser, roster, map |
| [docs/deployment.md](docs/deployment.md) | How production is laid out, with [releasing](docs/releasing.md), [sources](docs/sources.md) and [certified results](docs/certification.md) |
| [docs/manual-results.md](docs/manual-results.md) | Importing official files saved by hand, including multi-file zips |
| [docs/mississippi-collection.md](docs/mississippi-collection.md) | Mississippi's county-by-county collection and reviewed imports |
| [docs/backups.md](docs/backups.md) | Backups to S3, retention and restore checks |
| [docs/wind-down.md](docs/wind-down.md) | Stopping the server: what to keep and in what order |

## Local checks

```powershell
.\.venv\Scripts\python -m pip install -c constraints.txt -e '.[postgres,transform,dashboard,deployment]' -r requirements-dev.txt
.\.venv\Scripts\python -m ruff check .
.\.venv\Scripts\python -m unittest discover -s tests
# With a PostgreSQL 17 server in .env: the database, dbt and publication tests too.
.\.venv\Scripts\python scripts/check_pipeline.py
```

## One command

Every command is behind one front door, `election GROUP COMMAND [arguments]` (`election list`
shows them): `collect` is the local pipeline, `production` operates the deployed host (`deploy`,
`monitor`, `run-source`, `publish`, ...), `recover` backs up and restores (`local`, `production`)
and prunes, and `tools` builds and checks the repository's own tables, imports, reviews and maps.
The commands are modules of `election_pipeline.commands`; each `scripts/NAME.py` is a thin alias
of the same command, so the paths the systemd units and the release's containers call still work.
`election-collect` is kept as the local pipeline's own entry point.
