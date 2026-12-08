# Architecture

Official election results move from 50 state election offices to a public dashboard
in four steps: **collect** the official files, **parse** them into one shared layout,
**model and validate** them in PostgreSQL with dbt, then **publish** a frozen
snapshot that the dashboard reads. Everything runs on one AWS Lightsail host; backups
go to S3 and alerts to SNS.

| Page | What it shows |
| --- | --- |
| [Data collection](data-collection.md) | Source platforms, the bounded collector, archives and backoff |
| [Processing and modelling](processing-and-modelling.md) | Parse, load, dbt, validation and publication |
| [AWS infrastructure](aws-infrastructure.md) | Lightsail host, containers, CDN, S3, SNS, CloudWatch, IAM |
| [Operations](operations.md) | Timers, releases, backups and retention, monitoring |
| [The election definition](election-definition.md) | What is per-election, where it lives, how a new election is added |
| [Contest ids](contest-ids.md) | How a race is named, and what the earlier names became |
| [Format eras](format-eras.md) | How a state's older files stay readable after its feed changes |
| [Renaming a source](renaming-a-source.md) | Renaming a live source with its history |
| [Adopting a retired source's history](adopting-history.md) | Keeping the history of a source that was replaced |
| [Rehearsing a data move](rehearsal.md) | Trying a rename or an adoption on a restored copy first |
| [Winding the server down](../wind-down.md) | What to keep, and in what order, when the server is stopped |

## End to end

```mermaid
flowchart LR
    subgraph Sources["State election offices"]
        S1["Clarity · CO IA SC WV"]
        S2["Enhanced Voting · GA ID RI UT VA WA"]
        S3["ENR export · NM OR SD"]
        S4["Direct files and APIs · AK AL AR AZ CA CT DE FL HI IN LA MA MD MN MT NC ND NE TX VT"]
        S5["County bundles · IL MS NJ WI"]
        S6["Saved by hand · KS KY ME MI MO NH NV NY OH OK PA TN WY"]
    end

    subgraph Host["AWS Lightsail host"]
        C["Collect<br/>bounded HTTP client"]
        R[("Raw archives<br/>+ fetch metadata")]
        P["Parse<br/>state parser → shared layout"]
        L["Load<br/>COPY into landing.results"]
        D["dbt build<br/>one set of models + checks"]
        V["Validate and publish<br/>frozen publication"]
        PG[("PostgreSQL 17")]
        API["Dashboard API<br/>FastAPI, read-only role"]
    end

    CDN["Lightsail CDN<br/>+ Caddy"]
    U(["Public readers"])
    S3B[("S3 backups")]

    Sources --> C --> R --> P --> L --> PG
    PG --> D --> V --> PG
    PG --> API --> CDN --> U
    R -. every 6 h .-> S3B
    PG -. dump every 6 h .-> S3B
```

## Key design rules

- **Evidence first.** Every official file is archived by SHA-256 before parsing, and
  raw archives are never pruned. Any parsed output can be re-created from them.
- **One definition, one layout.** The election definition (`config/elections/<id>/states/<CODE>.toml`)
  holds a state's races, vote methods, source and how it is acquired; `states.py` keeps only
  what is true of a state in every election. Every parser writes the layout of
  `parsers/results.py`; every state shares the same tables and dbt models, which the
  state's definition parameterizes. Adding a state needs no migration or SQL.
- **Nothing partial is public.** A release is published only after the full dbt build
  and every data test pass, and it is frozen under a `publication_id`. The dashboard
  reads only the current publication.
- **States fail independently.** Each source has its own lock, job and publication;
  one failing state does not block another. One release (image) runs them all, and a
  new release becomes current only after every enabled source validates under it.
