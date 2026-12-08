# Deployment

Production runs one **release** at a time: an immutable checkout of one commit under
`/opt/election-releases/<revision>`, with its own control venv and the Docker image built from it.
The systemd units run from the symlink `/opt/election-releases/current`; every job and dashboard
runs in the release image. The catalog (`/var/lib/election-pipeline-deployment/catalog.json`)
records the current and previous release, the public dashboard, and each source's flags:

| Flag | Meaning |
| --- | --- |
| `enabled` | The worker collects it (HTTP) or imports are accepted (manual) |
| `public` | The public dashboard shows it |
| `status` | `test` or `unofficial`, carried into every publication; `deploy mark-unofficial --source NAME` moves a source from `test` to `unofficial`. Certification makes it `official` |
| `acquisition` | `http`, polled by the worker, or `manual`, imported by an operator |
| `paused`, `final` | Collection stopped (the last publication stays public); results final until certified |

Commands run as root from the release's venv, with `R` the release directory:

```bash
deploy() { sudo "$R/.venv/bin/python" "$R/scripts/deploy.py" "$@"; }
deploy status
```

| To | Read |
| --- | --- |
| Ship a revision, roll back, reproduce publications | [Releasing](releasing.md) |
| Add a state, pause or resume a source, change how it is acquired | [Sources](sources.md) |
| Publish a state's certified results | [Certified results](certification.md) |
| Back up and restore | [Backups](backups.md) |
| Rename a source, or keep a replaced source's history | [Renaming](architecture/renaming-a-source.md), [adopting history](architecture/adopting-history.md), [rehearsing them](architecture/rehearsal.md) |
| Stop the server | [Winding down](wind-down.md) |
| Timers, monitoring, worker maintenance | [Operations](architecture/operations.md) |

## Settings

`/etc/election-pipeline/deployment.env` (from `deploy/deployment.env.example`) holds paths and
resource budgets, never passwords:

| Setting | Default | Meaning |
| --- | --- | --- |
| `JOB_CPUS`, `JOB_MEMORY` | `0.5`, `768m` | Limits of every job and dashboard container |
| `DASHBOARD_CPUS` | `JOB_CPUS` | A dashboard container's CPU budget, if it differs |
| `DASHBOARD_READY_SECONDS` | `180` | How long a new dashboard may take to read every state |
| `JOB_PARALLEL` | `1` | Jobs at once (1–4), each with those limits |
| `JOB_IPV6_NETWORK` | unset | A Docker network with IPv6 that a job also joins when its source sets `prefer_ipv6`; the jobs' own network stays IPv4-only |
| `JOB_TIMEOUT` | `240` | Seconds before one job is stopped |
| `CYCLE_SECONDS` | `600` | One worker cycle's budget. The timer fires every 15 minutes and skips ticks while a cycle runs. A job starts only if its whole `JOB_TIMEOUT` fits before the deadline (otherwise it waits for the next cycle, which is not a failure), so keep this above `JOB_TIMEOUT` |

Raise `JOB_PARALLEL` only after measuring headroom: PostgreSQL and the dashboard share the host.

## The worker cycle

The cycle runs the sources it collects. A source that is not due, and whose last run published the
snapshot it holds under the current image and status, is skipped without starting a container
(`not_due`, `skipped: idle`); it still runs at least every 30 minutes so its run report stays fresh
for the monitor. `worker-idle.json` in the control state directory records each source's last good
run. A release republishes only the states whose own definition, dbt models or publication code
changed.

A paused or manual source is never collected, so after a release that changes what a parser writes
it would stay on old code, and the nightly reproduction would report it. After its collection pass
the cycle therefore republishes each of those sources' live snapshot with the new code
(`election_pipeline.republish`), keeping its status and attestation, with no request and no change
to the pause. A source already on current code is recorded and left alone; one the cycle's budget has
no time for is taken in the next cycle, so a shared-code release drains over a few cycles.
Backups pause collection for a few seconds only; see [backups](backups.md).
