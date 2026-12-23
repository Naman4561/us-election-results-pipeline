# Documentation

Where to find what. Start with the [architecture overview](architecture/README.md) for how the system
fits together, the [glossary](glossary.md) for its terms and the [command reference](commands.md) for
what each command does; the runbooks are for operating it.

## Understand the system

| Page | Covers |
| --- | --- |
| [Where to change what](where-to-change.md) | The file each common edit starts in |
| [Glossary](glossary.md) | The terms the documentation and the code use |
| [Architecture overview](architecture/README.md) | The four stages from official file to dashboard, and the design rules |
| [Data collection](architecture/data-collection.md) | Source platforms, the bounded collector, county bundles, what is stored |
| [Processing and modelling](architecture/processing-and-modelling.md) | Parse, load, dbt, validation and publication |
| [The election definition](architecture/election-definition.md) | Per-election facts held as data, and how a new election is added |
| [Contest ids](architecture/contest-ids.md) | How a race is named |
| [Format eras](architecture/format-eras.md) | Keeping a state's older file formats readable |
| [AWS infrastructure](architecture/aws-infrastructure.md) | The host, containers, CDN, S3, SNS and CloudWatch |
| [Operations](architecture/operations.md) | Timers, monitoring and worker maintenance |

## Operate production

| Page | Covers |
| --- | --- |
| [Command reference](commands.md) | Every command and `deploy` subcommand, grouped by task |
| [Deployment](deployment.md) | How production is laid out, source flags, settings, the worker cycle |
| [Releasing](releasing.md) | Shipping a revision, release checks, rollback, reproducing publications |
| [Sources](sources.md) | Adding a state, pausing and resuming, changing how a source is acquired |
| [Certified results](certification.md) | Publishing a state's certified results |
| [Manual results](manual-results.md) | Importing official files saved by hand |
| [Backups](backups.md) | Backups to S3, retention and restore checks |
| [Winding down](wind-down.md) | Stopping the server and keeping what cannot be recreated |
| [Retrospective](retrospective.md) | The 2026 project in hindsight: scope, Election Day, what worked and what to change |

## Data moves

| Page | Covers |
| --- | --- |
| [Renaming a source](architecture/renaming-a-source.md) | Renaming a live source together with its history |
| [Adopting a retired source's history](architecture/adopting-history.md) | Keeping the history of a source that was replaced |
| [Rehearsing a data move](architecture/rehearsal.md) | Trying a rename or an adoption on a restored copy first |

## States

| Page | Covers |
| --- | --- |
| [States](states.md) | Each state's source, races, county detail, vote methods and known limits |
| [State status](state-status.md) | Where each state's results stand (a dated snapshot) |
| [Adding a state](adding-a-state.md) | Definition file, parser, roster, map and tests for a new state |
| [Mississippi collection](mississippi-collection.md) | County-by-county collection and reviewed imports |
| [Mississippi county sources](mississippi-county-sources.md) | The research inventory behind it |
