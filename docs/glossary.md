# Glossary

The terms the documentation and the code use, in the order a result meets them. Where one word means
two things, both are listed.

## Where results come from

| Term | Meaning |
| --- | --- |
| **Source** | One official URL, or one bundle of URLs, for one state's results, with an id such as `ne_2026_general_all`. A source is declared in the election definition and has an entry in the catalog. |
| **Election definition** | The per-election data in `config/elections/<id>/`: each state's races, vote methods, source and how it is acquired, with rosters and county tables. [More](architecture/election-definition.md) |
| **Acquisition** | How a source's files arrive: `http` (the worker polls it) or `manual` (an operator saves the official file and imports it). [More](manual-results.md) |
| **County bundle** | A zip of a manifest and one member per county or election authority, rebuilt on every poll, for states whose results come from many independent county reports. A **unit** is one county or authority in it. [More](architecture/data-collection.md#county-bundles) |
| **Roster** | The reviewed list of candidates and counties of every race in a state. A parse that finds anyone else is refused. |
| **Contest id** | The name of one race, such as `AK-US-SEN-2` or `FL-ST-GOV`. [More](architecture/contest-ids.md) |

## What the pipeline stores

| Term | Meaning |
| --- | --- |
| **Snapshot** | One stored raw file of a source, named by its SHA-256 and never changed or pruned. |
| **Fetch attempt** | The record of one try to collect a source: its outcome and times. A snapshot's first-seen time comes from these. |
| **Parse** | Reading a snapshot into the shared layout (`results.csv`, `county_results.csv`, `contest_results.csv`). It stops with `validation_failed` on an unexpected race, candidate or county. |
| **Processing release** | A loaded parse of one snapshot (`ops.processing_releases`). Not the same as a code release below. |
| **Publication** | A validated, frozen result set copied into the `serving` tables under a publication id. Each source's live one is in `serving.current_publications`; the dashboard reads only that. [More](architecture/processing-and-modelling.md) |
| **Status** | `test`, `unofficial` or `official`, carried into every publication. Official is set by certification. [More](certification.md) |
| **Historical publication** | A publication made from an old snapshot to keep history; it is never live. [More](architecture/adopting-history.md) |
| **Absent contests** | The contests of the current definition that a historical publication's snapshot never carried: "not tracked then", not "no votes". |
| **Format era** | An older file format of a state's feed that a parser still reads, only when re-reading stored snapshots. [More](architecture/format-eras.md) |

## How it runs

| Term | Meaning |
| --- | --- |
| **Code release** | An immutable checkout of one commit plus the Docker image built from it. Production runs one at a time; `current` names it. [More](releasing.md) |
| **Catalog** | Production's record of the current and previous code release, the dashboards and each source's flags (`enabled`, `public`, `status`, `paused`, `final`). [More](deployment.md) |
| **Worker, cycle** | The job that runs every 15 minutes and collects each enabled source that is due, each in its own container from the release image. |
| **Paused, final** | A paused source is not collected and its last publication stays public (how a certified state is left). Final marks its results complete until the state certifies them. |
| **Candidate** | A new publication or dashboard that has been built and is being checked before it goes live. |
| **Reproduction** | The nightly check that re-creates every live publication from its raw snapshot with the current code and compares it with what is published. [More](releasing.md#reproducing-publications) |
| **Republish** | Publishing a source's live snapshot again with newer code, so an old publication does not stay on old code. |

## Backups

| Term | Meaning |
| --- | --- |
| **Bundle** | The part of a backup that holds the database dump, the catalog, the files rewritten in place and a manifest. |
| **Pack** | A zip of files written once (raw snapshots, metadata, parsed output, publications), uploaded once and kept. A bundle names the packs it needs. [More](backups.md) |
| **Restore check** | Restoring a backup into a temporary database and comparing every table's row count and hash, and verifying every raw archive, to prove the backup can be used. |
