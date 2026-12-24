# Command reference

Every command is behind one front door, `election GROUP COMMAND [arguments]`, and each is also a
script at `scripts/NAME.py` (the systemd units and the release's containers call those). Add
`--help` to any command or subcommand for its options. The runbooks write `deploy` for
`sudo "$R/.venv/bin/python" "$R/scripts/deploy.py"`, run as root from the release's venv
([deployment](deployment.md)); this page does the same, and writes `manual` for
`scripts/manual_source.py`.

This page is generated from the command line (`election tools command-reference`); to change a
description, change the command's help or docstring, not this page.

## deploy: operating production

### Inspect and run

See [Deployment](deployment.md), [reproducing publications](releasing.md#reproducing-publications).

| Command | What it does | Requires |
| --- | --- | --- |
| `deploy status` | Show the release, the dashboard and each source's flags |  |
| `deploy run` | One worker cycle over every enabled HTTP source |  |
| `deploy reproduce` | Re-create live publications from their raw snapshots and compare |  |

### Release

See [Releasing](releasing.md).

| Command | What it does | Requires |
| --- | --- | --- |
| `deploy release` | Make a staged release current | `--release` `--image` |
| `deploy rollback-release` | Return the worker to the previous release (migrations stay) |  |

### Add and manage sources

See [Sources](sources.md).

| Command | What it does | Requires |
| --- | --- | --- |
| `deploy register` | Add a source new since cutover to the catalog, disabled and private | `--source` |
| `deploy prepare` | Collect, parse, load and build a source's first release; publish nothing | `--source` |
| `deploy promote` | Publish a prepared source's first release, still private | `--source` |
| `deploy go-live` | Take a source from registration to public, gate by gate; run it again to resume | `--source` |
| `deploy disable` | Stop collecting a private source | `--source` |
| `deploy pause` | Stop collecting a source; its last publication stays public | `--source` |
| `deploy resume` | Start collecting a paused source again | `--source` |
| `deploy final` | Mark a paused source's results final until the state certifies them | `--source` |
| `deploy mark-unofficial` | Move a source from test to unofficial status | `--source` |
| `deploy set-acquisition` | Move a source to the acquisition mode its definition declares | `--source` |
| `deploy edit-catalog` | Check, and with --apply make, a planned edit of the catalog's sources | `--plan` |

### County bundles

See [Sources](sources.md#changing-how-a-source-is-acquired), [Mississippi collection](mississippi-collection.md).

| Command | What it does | Requires |
| --- | --- | --- |
| `deploy convert-import` | Move a source imported as one zip by hand to its county bundle | `--source` |
| `deploy import-county` | Import a county's saved report (Mississippi's, or --source's) | `--county` `--review-json` |
| `deploy county-final` | A Mississippi county's manual snapshot is its last before certification | `--county` |
| `deploy ms-house` | Turn Mississippi's House districts (certified county recaps) on/off |  |

### Dashboards

See [Sources](sources.md#adding-a-state-in-production).

| Command | What it does | Requires |
| --- | --- | --- |
| `deploy start-dashboard` | A private candidate from the release |  |
| `deploy activate` | Make a checked dashboard candidate the public one | `--candidate` |
| `deploy rollback-dashboard` | Restore the previous dashboard and source flags |  |
| `deploy recover-handoff` | Finish or undo an interrupted dashboard switch |  |
| `deploy discard-dashboard` | Remove an unused dashboard candidate | `--name` |

### Certify

See [Certified results](certification.md).

| Command | What it does | Requires |
| --- | --- | --- |
| `deploy certify` | Publish a source's certified results | `--source` |

### Move history

See [Renaming a source](architecture/renaming-a-source.md), [adopting history and retiring the old id](architecture/adopting-history.md).

| Command | What it does | Requires |
| --- | --- | --- |
| `deploy rename-source` | Rename a source with its history (a dry run unless --apply) | `--from` `--to` |
| `deploy adopt-history` | Adopt a retired source's snapshots as history of the one that replaced it (a dry run unless --apply) | `--from` `--into` |
| `deploy retire-source` | Take a replaced source's id out of the live publications, keeping its history (a dry run unless --apply) | `--from` |
| `deploy reclassify-publications` | Relabel a source's earlier test publications as unofficial (a dry run unless --apply) | `--source` |

## manual-source: sources saved by hand

See [manual results](manual-results.md).

| Command | What it does | Requires |
| --- | --- | --- |
| `manual configure` | Set a manual source's freshness limit and final flag | `--source` |
| `manual import` | Import an official file saved by hand and prepare a private candidate (with --publish, publish it) | `--source` `--file` `--sha256` `--downloaded-at` |
| `manual promote` | Publish a manual source's prepared candidate | `--source` |
| `manual final` | Mark a manual source final: its issuer posts nothing more before certifying | `--source` |

## election collect: the local pipeline

Runs the same collect, parse, load and publish steps against a local PostgreSQL.

| Command | What it does | Requires |
| --- | --- | --- |
| `election collect list-sources` | Display configured sources without fetching |  |
| `election collect collect` | Collect one source or all configured sources |  |
| `election collect parse` | Parse and reconcile an archived source; no HTTP | `--source` |
| `election collect load` | Load one verified parser output into PostgreSQL | `--source` `--parsed-dir` |
| `election collect run` | Collect, parse, load, validate and publish one source | `--source` `--status` |
| `election collect import-county` | Import a county's saved report into a county bundle | `--source` `--county` `--review-json` |
| `election collect county-template` | Write a review template for a county's saved report | `--source` `--county` `--output` |
| `election collect convert-import` | Build a county bundle from the import zip a source holds | `--source` |
| `election collect ms-house` | Turn Mississippi's House districts on or off | `--source` |

## Every command

### production: operate the deployed host

| Command | What it does |
| --- | --- |
| `deploy` | Operate the production deployment: the worker cycle, releases, sources and dashboard |
| `monitor` | Check production reports, publish SNS alerts and a CloudWatch heartbeat |
| `manual-source` | Operate manual official snapshots through the production deployment catalog |
| `run-source` | Run one state's results source once, inside the release image |
| `run-manual-source` | Import one manual source's file and prepare or publish it, inside the release image |
| `run-republish` | Publish one source's live snapshot again if older code made it, inside the release image |
| `run-adopt` | Parse one archived snapshot with the current code and publish it as history, in the image |
| `rehearse` | Rehearse a release's data moves (adopt-history, rename-source) on a restored copy of production |
| `run-reproduction` | Re-create one source's live publication from its raw snapshot, inside the release image |
| `run-dbt` | Run one dbt invocation with project paths and existing PostgreSQL settings |
| `publish` | Publish one completed release, or restore an existing publication |
| `check-accuracy` | Record official-reference agreement for one immutable publication |
| `bootstrap` | Initialize production roles and checksum-tracked migrations |
| `create-env` | Generate separate production credentials without printing them |
| `setup-dashboard-user` | Create a dedicated local reader and save its generated password to .env.dashboard |

### recover: back up and restore

| Command | What it does |
| --- | --- |
| `local` | Back up the Docker pipeline or rehearse an isolated restore |
| `production` | Back up production to S3 and rehearse restoration from a fresh download |
| `prune-backups` | Plan or apply local retention for successfully uploaded backup bundles |
| `prune-restore-work` | Preview or remove completed S3 restore work directories |
| `prune-data` | Plan or apply retention for re-creatable working files under the data directory |

### tools: build and check the repository's tables, imports, reviews and maps

| Command | What it does |
| --- | --- |
| `build-county-tables` | Write (or check) each state's county table from the pinned map and the reviewed roster |
| `build-il-units` | Write Illinois's authority units (tables/il-units-county.json) from a stored import zip |
| `build-il-sbe-units` | Write Illinois's units for the State Board of Elections' canvass (tables/il-units.json) |
| `build-wi-units` | Write Wisconsin's county units (tables/wi-units.json) from a stored import zip |
| `il-bundle` | Assemble Illinois's results.zip for a manual import, and write and sign its reviews |
| `nj-bundle` | Assemble New Jersey's county results into one zip for a manual import |
| `nj-saved-receipts` | Prepare New Jersey's hand-saved county originals for deploy import-county |
| `pack-import` | Build a multi-file manual import's zip from the previous import, and check one |
| `review` | Write, sign and check a review of an official report no reader takes |
| `review-rosters` | Show the candidate and county roster a captured official snapshot implies |
| `compare-maps` | Compare two folders of dashboard maps, state by state, before one replaces the other |
| `fetch-boundaries` | Build national/state SVG geometry from official Census data; never fetch vote counts |
| `check-pipeline` | Run the tests in a new disposable PostgreSQL database, or without one (--without-database) |
| `check-public-values` | Refuse public IP addresses, S3 buckets, AWS ARNs and access key IDs in the repository |
| `command-reference` | Write or check docs/commands.md, the command reference, from the command line itself |
