# US Election Results Pipeline

[![Collection checks](https://github.com/Naman4561/us-election-results-pipeline/actions/workflows/ci.yml/badge.svg)](https://github.com/Naman4561/us-election-results-pipeline/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

An end-to-end data engineering pipeline that collects, validates and publishes 2026 U.S. general
election results across all 50 states, covering over 500 congressional and gubernatorial races, with a
public dashboard. Results come from official state and county election sources.

**Live dashboard: <https://us-elections.amazonlightsail.com/>**

As of December 21, 2026, results for 34 states are official; the other 16 are shown as unofficial
until their certified results are imported ([state status](docs/state-status.md)).

## Try the dashboard

The dashboard can run on explicitly simulated vote counts, with no PostgreSQL and no network access:

```bash
python -m pip install -c constraints.txt -e ".[postgres,dashboard]"
python -m election_pipeline.dashboard.server --demo
```

Then open <http://127.0.0.1:8000>. The simulated mode is labeled as such in the page and in its
`/api/national` payload (`"mode": "demo"`); none of its numbers are real results.

## Principles

- **Official sources only.** Every number comes from a file or page published by a state's election
  office, or, where a state leaves results to its counties (Illinois, Mississippi, New Jersey and
  Wisconsin), by the county election authorities. Aggregators and media are never a source.
- **Evidence first.** Each file is archived by its SHA-256 before it is parsed, and raw archives are
  never pruned. Any published result can be re-created from them; a nightly check does so for every
  live publication and alerts on a difference.
- **No half-built releases.** A release is published only after the full build and every data test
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

## 2026 election project results

The pipeline grew from a single North Carolina implementation to nationwide coverage of the 2026
U.S. general election. Figures are from the election definition, the production database and the
deployment catalog as of December 21, 2026.

### Election coverage

| Metric | Value |
| --- | ---: |
| States covered | 50 |
| U.S. House seats | 435 |
| U.S. Senate races | 35 |
| Gubernatorial races | 36 |
| **Total seats covered** | **506** |
| Additional runoff contests | 2 |
| States configured for automated collection | 37 |
| States configured for manual imports | 13 |
| States publishing voting-method breakdowns | 8 |
| Standard collection interval | 15 minutes |
| Third-party election data aggregators | 0 |

The 435 House seats are 434 contested districts with results and Florida's uncontested 10th
district, which is declared in the election definition. The runoffs are Louisiana's District 5 and
District 6. Results come from state and county election authorities; collection frequency,
geographic detail and voting methods vary by source ([states](docs/states.md)).

### Operations

| Metric | Result |
| --- | --- |
| Collection attempts | 76,322 since Nov 3, 2026 |
| Raw files archived | 18,774 snapshots, each stored by its SHA-256 |
| Collection success rate | 98.6% of the 70,694 attempts that reached a source (69,710 downloaded or confirmed unchanged; 822 HTTP errors, 154 network errors, 8 storage or validation errors). Attempts not yet due, deferred, in progress or imported by hand are not counted |
| Publications | 5,142 frozen publications (279 official, 4,863 unofficial), not counting test publications |
| Publication success rate | 99.9%: 5,195 successful publish runs and 7 failures; 2,470 runs were skipped because nothing had changed |
| Rows served now | 1,673 statewide contest rows and 32,717 county rows across the live publications |
| Certification coverage | 34 of 50 states published as official ([state status](docs/state-status.md)) |

These come from `ops.fetch_attempts`, `ops.snapshots`, `serving.publications`,
`ops.publication_attempts`, `serving.contest_results`, `serving.county_results` and the deployment
catalog. Uptime and cloud cost are not recorded in the repository or its database, so they are not
reported here.

### Testing

| Metric | Value |
| --- | ---: |
| Python test cases | 1,011 |
| Dashboard JavaScript tests | 9 |
| CI jobs passed on the December 21 revision | 11 of 11 |

The Python count is the test cases unittest discovery collects, including the PostgreSQL tests;
some test classes run more than once, so it is higher than the number of test functions. CI runs lint, the unit tests in four parts, the PostgreSQL tests in three, the
dashboard checks and a cross-platform run, and a separate dependency audit. The tests cover source
parsing, data reconciliation, database transformations, publication integrity, historical
reproducibility, failure recovery and dashboard behavior.

### Infrastructure

| Component | Implementation |
| --- | --- |
| Hosting | AWS Lightsail instance behind a Lightsail CDN distribution |
| Compute | 2 vCPUs, 4 GB RAM |
| Database | PostgreSQL 17 |
| Data transformation | dbt |
| Containerization | Docker |
| Scheduling | systemd timers |
| Backup storage | Amazon S3, every 6 hours |
| Monitoring and alerting | Amazon CloudWatch and Amazon SNS |
| Historical reproduction checks | Nightly |
| Runtime AI dependencies | None |

### Data integrity

- Original source files are archived and identified by their SHA-256 hashes.
- Results are validated before publication.
- The previous validated publication stays available when an update fails.
- Each state is processed independently, so one failing source does not hold up another.
- Published results can be reproduced from the archived source files.
- A missing vote count is kept as unknown, never as zero.
- Official and unofficial results are distinguished throughout the pipeline.

For more, see the [architecture overview](docs/architecture/README.md), [state coverage](docs/states.md)
and [state publication status](docs/state-status.md).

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

## Getting started

Requirements: Python 3.11 or later, Docker (for a local PostgreSQL 17), and Node.js for the dashboard
checks. Copy `.env.example` to `.env` and set the database values, then:

```bash
docker compose up -d postgres
python -m venv .venv                      # then activate it
python -m pip install -c constraints.txt -e ".[postgres,transform,dashboard,deployment]" -r requirements-dev.txt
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
| [LICENSE](LICENSE) | The MIT license covering the code and documentation |
| [SECURITY.md](SECURITY.md) | How to report a security problem privately |
| [docs/retrospective.md](docs/retrospective.md) | A retrospective on the 2026 project: scope, Election Day, what worked and what I would change |

## Development

This project was developed with AI assistance, which generated much of the code and many of the
tests under my direction and review. The running pipeline uses no AI: collection, parsing,
validation and publication are deterministic code and explicit rules. The
[retrospective](docs/retrospective.md) describes how AI was used and the safeguards around it.
