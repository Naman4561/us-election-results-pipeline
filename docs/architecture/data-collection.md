# Data collection

Each registered source in the election definition (`config/elections/<id>/states/<CODE>.toml`) names one official URL (or a bundle of
URLs) for one state. A collection run downloads it through one bounded client, stores
the bytes by hash, and records what happened.

## Source platforms

Most states publish through one of a few vendor platforms, so collectors are shared.
Each state appears once below, by how its results arrive (`collection_backend` in the state's
definition file; a source that is saved by hand is declared `mode = "manual"` under `[acquisition]`,
see [manual results](../manual-results.md)). `tests/test_docs.py` fails when a registered
state is missing or listed twice.

```mermaid
flowchart TB
    subgraph Shared["Shared platform collectors"]
        CL["clarity.py<br/>Clarity / Scytl"]
        EV["enhanced_voting.py<br/>Enhanced Voting"]
        EN["enr_export.py<br/>ASP.NET ENR export"]
        GF["gated_files.py<br/>files gated on a primary"]
        CF["county_files.py<br/>independent county files"]
    end
    subgraph Own["A state's own collector"]
        SO["alabama.py · connecticut.py ·<br/>indiana.py · montana.py · vermont.py"]
    end
    BU["Bundle / single file<br/>(settings + common.py)"]
    MAN["Manual import<br/>operator-saved official files"]

    CO & IA & SC & WV --> CL
    GA & ID & RI & UT & VA & WA --> EV
    NM & OR & SD --> EN
    CA & MD --> GF
    IL & MS & NJ & WI --> CF
    AL & CT & IN & MT & VT --> SO
    AK & AR & AZ & DE & FL & HI & LA & MA & MN & NC & ND & NE & TX --> BU
    KS & KY & ME & MI & MO & NH & NV & NY & OH & OK & PA & TN & WY --> MAN

    CL & EV & EN & GF & CF & SO & BU --> CLIENT["Bounded HTTP client<br/>timeouts · size and row limits ·<br/>redirect checks · user agent"]
    MAN --> CHECK["Same archive and parse path<br/>reviewed receipt · freshness limit"]
```

Parsers share platform readers too: `parsers/clarity.py`, `enhanced_voting.py`,
`enr_platform.py` and `tally.py` (Arkansas and North Dakota). Illinois and New Jersey
read county Clarity sites inside their county bundles.

Some states need one-off handling: Texas reads the Civix API (`parsers/tx.py`),
Alaska pins its issuer certificates (`resources/alaska-issuers.pem`), and Florida's file
host alone also trusts one reviewed root the image lacks (`resources/florida-root.pem`);
each exception, with the exact hosts, the certificate's SHA-256 and the reason, is declared
in the election definition (`[[tls]]` in `config/elections/<id>/election.toml`).

## One collection run

```mermaid
sequenceDiagram
    autonumber
    participant W as Worker
    participant ST as Collector state
    participant OS as Official site
    participant AR as Archive store

    W->>ST: Read last check, ETag, failure count
    alt Not due (min interval or backoff)
        W-->>W: outcome not_due, no request
    else Due
        W->>OS: GET with If-None-Match / If-Modified-Since
        alt 304 Not Modified
            OS-->>W: unchanged
        else 200 OK
            OS-->>W: file or bundle members
            W->>W: Check size, members, structure
            W->>AR: Write raw/{STATE}/{date}/{source}/{sha256}.zip
            W->>AR: Write metadata/{source}/{date}/{run}.json
        else Error or refusal (401/403/451)
            W->>ST: Count failure, back off (triple the wait, up to an hour; refusals up to 6 h)
        end
        W->>ST: Record last check and result
    end
```

## County bundles

A state whose results come from many independent county reports (Illinois, Mississippi, New
Jersey and Wisconsin) is collected as one **county bundle**: a zip of a manifest and one member per county, rebuilt on every poll by
`collectors/county_files.py` and read back by `county_bundle.py`. The state's parser module
supplies what only it knows: its county contract (`validate_source`: each unit's key, member,
URL and format), `read_county`, `stamp`, `POLICY_SHA256` and the options an operator may set.

- A **unit** is a county or election authority. It is one file (a member and a URL) or several
  (`files`, each with a role, member and URL: a Clarity site's settings and summary, a county's
  three results pages). The collector fetches every file within the cycle's time and byte
  budgets and accepts the unit only if the reader accepts all of them; any failure keeps the
  unit's last accepted files whole (stale), and what was refused goes to quarantine. A county
  never refreshes another's results.
- **Version 3** of the manifest keeps each accepted file once beside the archive
  (`members/<sha256>.bin`) and records, per unit, its status (`current`, `stale`,
  `unavailable`, `not_collected`), its attempt and success times, its issue and, for a unit of
  several files, each file's URL, hash and headers under `files`. Version 2 holds the files
  inline; both stay readable. An earlier manifest version (Mississippi's first collection used
  version 1) is refused by the current reader, so those archives do not replay under it.
- The county contract is data (`tables/ms-counties.json`, `il-units.json`, `nj-units.json` and
  `wi-units.json` under the election's folder); its own hash is the policy fingerprint a bundle
  records, and bundles written under an earlier contract stay readable only if its hash is listed
  as `compatible_policy_sha256`.
- Each unit's health (status, last attempt and success, report time, issue, precincts) is loaded with
  every release into `landing.unit_status` and shown by each publication in `serving.unit_status`
  (rows keyed by state and unit, refreshed in place on the live publication when only the health
  changed). `ms.county_feeds` and `ms.county_feed_status` are Mississippi's rows from before
  migration 033, which copied them; nothing writes them now.
- A county whose site refuses the collector can take a report by hand (`county_import.py`, for any
  state whose parser has `read_reviewed`): Mississippi's with a signed review of its counts, New
  Jersey's and Wisconsin's with a **receipt** of where the file came from (the address, when and by
  whom, and the report's own time), and for a Wisconsin scan no reader takes, also the signed
  review. A county that posts several files is saved with a file for each (`--part ROLE=PATH`).
- A unit may be read **once** (`"poll": "once"` in its contract): its first accepted report is kept
  as final (status `stale`, issue `PolledOnce`) and the collector never fetches it again. Wisconsin
  reads each county's canvass this way; a county's unofficial page is polled for as long as the
  county may replace it. A failed first poll leaves the unit as it was, to be tried again.
- A state collected by hand into one **import zip** (Wisconsin) moves to a bundle without losing a
  county: `deploy convert-import` builds the bundle's first version offline from the zip the source
  holds (the parser's `legacy_imports`), and the same parse of the zip and of the bundle must give
  the same output files. The zip stays replayable: a stored archive is checked and read as the
  definition it was collected under (`stored_source`), whatever the source says now.

## What is stored

```mermaid
flowchart LR
    subgraph data["/srv/election-pipeline/data"]
        raw[("raw/<br/>official files by SHA-256<br/>kept forever")]
        meta[("metadata/<br/>every fetch attempt")]
        state[("state/<br/>ETags, backoff")]
        parsed[("parsed/<br/>contract CSVs")]
        runs[("runs/<br/>per-run reports")]
        pubs[("publications/<br/>dbt artifacts")]
        locks[("locks/<br/>per-source flock")]
    end
    raw --> parsed
    parsed -. re-creatable .-> raw
```

`scripts/prune_data.py` removes re-creatable files after 7 days (old run reports,
superseded parser outputs, dbt artifacts). `raw/`, `metadata/` and `state/` are never
pruned; backups verify every snapshot's raw file against its hash.

## Safety rules

- Every source holds a collection lock and a pipeline lock, so two jobs never write the
  same source.
- A file that fails a structural check is quarantined, not parsed.
- Manual snapshots (`scripts/manual_source.py`) go through the same archive and parse
  path, with a reviewed receipt and its own freshness limit.
