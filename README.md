# US Election Results Pipeline

[![Collection checks](https://github.com/Naman4561/us-election-results-pipeline/actions/workflows/ci.yml/badge.svg)](https://github.com/Naman4561/us-election-results-pipeline/actions/workflows/ci.yml)

Collection, validation and publication of official 2026 U.S. general-election results, with a public
dashboard. It covers every Senate, Governor and House race of all 50 states, and takes results only
from each state's own election office.

## Principles

- **Official sources only.** Every number comes from a file or page a state's election office
  publishes. Aggregators and media are never a source.
- **Evidence first.** Each file is archived by its SHA-256 before it is parsed, and raw archives are
  never pruned. Any published result can be re-created from them; a nightly check does so for every
  live publication and alerts on a difference.
- **Nothing partial is public.** A release is published only after the full build and every data test
  pass, and is frozen under a publication ID. The dashboard reads only the current publication.
- **Unknown is not zero.** A count a state does not publish is shown as missing, never estimated.
- **States fail independently.** Each source has its own lock, job and publication, so one failing
  state does not hold up another.

## How it works

```
official file  →  collect  →  parse  →  load  →  model and validate (dbt)  →  publish  →  dashboard
 (state site)     bounded     one shared  PostgreSQL   one set of models        frozen        read-only
                  client      layout                    and data tests          publication   API
```

A worker polls each source on a 15-minute cycle inside a release image; sources a state does not make
available to automated clients are imported by an operator from saved official files. Everything runs
on one host with PostgreSQL, Docker and systemd timers, with backups to S3 and alerts through SNS. The
[architecture overview](docs/architecture/README.md) has the details.

## Repository layout

| Path | Contents |
| --- | --- |
| `src/election_pipeline/` | The package: collectors, parsers, loading, publication, the dashboard and the deployment tooling |
| `config/` | The election definition: each state's races, source and acquisition, rosters and county tables |
| `migrations/`, `dbt/` | The database schema and the dbt project that models and validates results |
| `scripts/`, `deploy/` | Command entry points, release scripts, systemd units and environment templates |
| `tests/` | Unit, database and dashboard tests, with captured official files as fixtures |
| `docs/` | Documentation ([index](docs/README.md)) |
| `map-sources/` | The archived Census responses the state maps are built from |
| `analysis/` | Analysis notebooks (marimo) |

## Getting started

Requirements: Python 3.11 or later, Docker (for a local PostgreSQL 17), and Node.js for the dashboard
checks. Copy `.env.example` to `.env` and set the database values, then:

```bash
docker compose up -d postgres
python -m venv .venv                      # then activate it
python -m pip install -c constraints.txt -e '.[postgres,transform,dashboard,deployment]' -r requirements-dev.txt
python -m ruff check . && python -m ruff format --check .
python scripts/check_pipeline.py          # unit and database tests, dbt included
npm ci && npm test                        # the dashboard's checks
```

CI runs the same checks on every push: lint, the unit tests in four parts, the PostgreSQL tests in
three, and the dashboard. A revision is released to production only once the Linux jobs pass.

## Command line

Every command is behind one front door, `election GROUP COMMAND [arguments]`; `election list` shows
them all with a line each. `collect` is the local pipeline, `production` operates the deployed host
(`deploy`, `monitor`, `run-source`, `publish`, and others), `recover` backs up and restores, and
`tools` builds and checks the repository's own tables, imports, reviews and maps. Each command is
also available as `scripts/NAME.py`, which the systemd units and the release's containers call. The
[command reference](docs/commands.md) groups them by task, and the [glossary](docs/glossary.md)
defines the terms.

## Documentation

| Start here | For |
| --- | --- |
| [docs/README.md](docs/README.md) | The index of every page |
| [docs/glossary.md](docs/glossary.md) | The terms the documentation and the code use |
| [docs/commands.md](docs/commands.md) | Every command, grouped by task |
| [docs/architecture/](docs/architecture/README.md) | How data moves from official files to the dashboard |
| [docs/states.md](docs/states.md) | Each state's source, races, county detail, vote methods and known limits |
| [docs/state-status.md](docs/state-status.md) | Where each state's results stand |
| [docs/where-to-change.md](docs/where-to-change.md) | Which file a common edit starts in |
| [docs/adding-a-state.md](docs/adding-a-state.md) | Adding a state: definition file, parser, roster, map |
| [docs/deployment.md](docs/deployment.md) | How production is laid out, with [releasing](docs/releasing.md), [sources](docs/sources.md) and [certified results](docs/certification.md) |
| [docs/manual-results.md](docs/manual-results.md) | Importing official files saved by hand |
| [docs/backups.md](docs/backups.md) | Backups to S3, retention and restore checks |
| [docs/wind-down.md](docs/wind-down.md) | Stopping the server: what to keep and in what order |
