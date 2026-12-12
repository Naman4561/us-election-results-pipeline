# Operations

What runs on a schedule in production, how a release reaches it, and how it is monitored.

## Schedules

```mermaid
gantt
    title One hour of scheduled work (UTC, illustrative: lengths vary)
    dateFormat HH:mm
    axisFormat %H:%M
    section Worker · every 5 min, ≤ 600 s
    cycle :00:00, 5m
    cycle :15:00, 5m
    cycle :30:00, 5m
    cycle :45:00, 5m
    section Monitor · every minute
    checks :00:00, 60m
    section Backup · four times a day
    full backup (several minutes) :00:08, 10m
```

| Timer | Runs | Does |
| --- | --- | --- |
| `election-worker.timer` | every 5 minutes, at :30 s | `deploy.py run`: every enabled HTTP source in the release image, least recently run first, within `CYCLE_SECONDS` (600); `JOB_PARALLEL` jobs at once. A source is due once its `min_interval_seconds` has passed (600: about every 10 minutes; 240 on a night that needs every tick), or hourly or at listed hours once its count stops (`min_interval_seconds` in the state's definition file) |
| `election-monitor.timer` | every minute | Freshness, failures, release, timers, backup age, disk, dashboard; SNS alerts and CloudWatch heartbeat |
| `election-backup.timer` | every 6 hours | Full backup to S3, local prune, S3 retention tags |
| `election-reproduce.timer` | nightly, 07:40 UTC | `deploy.py reproduce`: every live publication re-created from its raw snapshot under the current release (a fresh parse, a dbt rebuild) and compared row for row; a difference alerts through the monitor and changes nothing. A source that reproduced is reused while its publication and check key are unchanged |

All three run from `/opt/election-releases/current`, the symlink `deploy.py release`
moves; see [releasing](../releasing.md).

## Releasing and adding a state

```mermaid
flowchart LR
    subgraph dev["On the laptop"]
        A["State definition · config/elections/&lt;id&gt;/states/XX.toml"] --> B["Source · the same file"]
        B --> C["Parser + roster<br/>parsers/xx.py · rosters/XX.json"]
        C --> E["Map + fixtures + tests<br/>fetch_boundaries.py"]
        E --> F["Push branch · CI"]
    end
    subgraph host["On the Lightsail host"]
        G["stage_release.sh<br/>checkout, image, tests in it"]
        H["deploy.py release<br/>migrate, check every source, switch"]
        I["prepare → promote<br/>new state's first publication"]
        J["backup + check-restore"]
        K["start-dashboard --source<br/>private candidate"]
        L["activate<br/>Caddy switches"]
        G --> H --> I --> J --> K --> L
    end
    F --> G
```

```mermaid
stateDiagram-v2
    [*] --> Configured: in the release's election definition, disabled
    Configured --> Validated: prepare (collect, parse, load, dbt, no publish)
    Validated --> Promoted: promote (first publication, private)
    Promoted --> Public: activate with a restore report
    Public --> Promoted: rollback-dashboard (new coverage withdrawn)
```

## Monitoring

```mermaid
flowchart LR
    subgraph checks["monitor_production.py (every minute)"]
        c1["pipeline/{source}<br/>latest run ≤ 1 h, succeeded"]
        c2["poll/{source}<br/>official site checked recently"]
        c3["county/MS/{county} · manual/{source}"]
        c4["backup<br/>uploaded ≤ 7 h · s3-retention"]
        c5["deployment/* · timer/* · disk/* · dashboard"]
    end
    checks --> DEC{"New or changed issue?"}
    DEC -- yes --> SNS["SNS alert"]
    DEC -- "all clear after issues" --> REC["SNS recovery"]
    checks --> HB["CloudWatch heartbeat<br/>only after alerts are delivered"]
    checks --> FILE["latest-check.json"]
    checks --> REM["Overdue manual snapshots<br/>REMINDER message, every 6 h<br/>not an alert, not unhealthy"]
```

Overdue manual snapshots (`manual/*`, manual MS counties) are operator tasks, so they go
out as separate `REMINDER` messages and never mark the deployment unhealthy; a source
configured as final (Kansas) is never overdue. Repeated alerts are deduplicated with a
periodic reminder; a `--dry-run` prints the assessment without sending or saving. The monitor also
flags a stopped timer, so a worker timer left stopped after maintenance is noticed.

## Maintenance that needs the worker idle

A few commands take the worker's lock for their whole run (`deploy adopt-history --apply`,
`deploy rename-source --apply`) and refuse to start while a backup runs. While one runs, a worker
cycle that starts finds the lock held and does not run. Run them with the worker timer stopped, or
start them in the gap between cycles (a cycle is short and the timer fires every 5 minutes), and
start the timer again afterwards. A release (`deploy release`) does not need the worker stopped.

## Development loop

```mermaid
flowchart LR
    code["Edit code"] --> unit["the tests of what changed<br/>(the full suite runs in CI)"]
    unit --> lint["ruff check · ruff format --check"]
    lint --> push["Push branch"]
    push --> ci["GitHub Actions (required to release: Linux tests, dashboard, PostgreSQL ×3)<br/>lint · unit tests ×4 shards · Windows tests (do not hold a release) ·<br/>dashboard JS · PostgreSQL integration, 3 shards (check_pipeline.py)"]
    ci --> stage["Stage on host<br/>a smoke test runs inside the image"]
```
