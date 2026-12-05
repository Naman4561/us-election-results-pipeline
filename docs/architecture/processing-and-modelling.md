# Processing and modelling

After collection, one pipeline run per source takes a raw snapshot to a public
publication in three more stages: **parse**, **load**, then **validate and publish**.
Each stage is skipped when its input has not changed (`already_parsed`, `skipped`,
`already_current`).

## Stages of one run

```mermaid
flowchart LR
    RAW[("raw snapshot<br/>sha256")] --> PARSE
    subgraph PARSE["Parse · parsing.py + parsers/{state}.py"]
        P1["Read official format<br/>CSV, XML, XLSX, JSON, HTML, PDF"]
        P2["Check scope against roster<br/>races, candidates, counties"]
        P3["parsers/results.py<br/>shared layout, derived totals,<br/>reconciliation, vote methods"]
        P1 --> P2 --> P3
    end
    PARSE --> CSV[("parsed/<br/>results.csv<br/>county_results.csv<br/>contest_results.csv")]
    CSV --> LOAD["Load · database.py<br/>transactional COPY into<br/>landing.results (+ methods)"]
    LOAD --> DBT
    subgraph DBT["dbt build · tag:results, the state's contract"]
        STG["staging<br/>stg_releases · stg_results<br/>stg_county_rows"]
        MART["marts<br/>contest_results · county_results<br/>*_method_results"]
        TEST["data tests<br/>completeness · counts ·<br/>reconciliation · vote methods"]
        STG --> MART --> TEST
    end
    DBT --> PUB["Promote · publication.py<br/>copy into serving tables<br/>under a publication_id"]
    PUB --> CUR["serving.current_publications<br/>switch in one transaction"]
```

A parser emits the rows its source publishes, statewide, county or precinct. The
shared `finish` derives what the source does not print: county totals from precincts
(North Carolina) and statewide totals from counties (Mississippi, Florida). A parser
that finds an unexpected race, candidate or county, a county total that does not match
the state, or vote methods that do not add up, stops the run with `validation_failed`;
nothing is loaded.

A snapshot a state's file format has since left behind is read by that state's older reader, where
the parser keeps one ([format eras](format-eras.md)): only when a stored snapshot is read again (a
replay, a reproduction, an adoption), never for a live collection. The parse report says which era
read it (`format_era`).

## Database layout

Every state shares one set of tables (migration `024_shared_results.sql`); each row
carries its state. Mississippi's county collection health and North Carolina's
absentee demographics keep tables of their own.

```mermaid
flowchart TB
    subgraph ops["ops · lineage"]
        src["sources"]
        snap["snapshots"]
        fetch["fetch_attempts"]
        rel["processing_releases"]
        load["load_attempts"]
        pa["publication_attempts"]
        ren["source_renames"]
        adopt["history_adoptions"]
    end
    subgraph landing["landing · parsed rows"]
        res["results<br/>state · county · precinct rows"]
        meth["result_methods<br/>votes per method"]
        units["reporting_units<br/>turnout per unit"]
    end
    subgraph analytics["dbt candidate schemas"]
        stg["staging models"]
        mart["mart models"]
    end
    subgraph serving["serving · public read"]
        pubs["publications"]
        cur["current_publications"]
        con["contest_results · county_results<br/>+ *_method_results"]
    end
    src --> snap --> rel --> load
    src --> fetch
    rel --> res --> stg --> mart
    res --> meth
    rel --> pa --> pubs --> cur
    mart --> con
    pubs --> con
```

```mermaid
erDiagram
    SOURCES ||--o{ SNAPSHOTS : "archives"
    SOURCES ||--o{ FETCH_ATTEMPTS : "logs"
    SNAPSHOTS ||--o{ PROCESSING_RELEASES : "parsed into"
    PROCESSING_RELEASES ||--o{ LOAD_ATTEMPTS : "loaded by"
    PROCESSING_RELEASES ||--o{ RESULTS : "rows"
    RESULTS ||--o{ RESULT_METHODS : "split by method"
    PROCESSING_RELEASES ||--o{ PUBLICATION_ATTEMPTS : "validated by"
    PUBLICATION_ATTEMPTS ||--o| PUBLICATIONS : "promotes"
    PUBLICATIONS ||--o{ CONTEST_RESULTS : "freezes"
    PUBLICATIONS ||--o{ COUNTY_RESULTS : "freezes"
    PUBLICATIONS ||--o| CURRENT_PUBLICATIONS : "is live"
```

The dashboard role can read only `serving` (and Mississippi's published county
status); it cannot see `ops`, `landing` or dbt schemas. The per-state schemas of
migrations 003–023 are frozen history: the rows from before the Nov 9 consolidation
(migration 024) were copied into the shared tables once, by a one-time script that has
since been removed (it is in the git history), and nothing writes to them any more. They
stay as that copy's original, are backed up with everything else, and are never read.
Two are still in use: `nc` holds North Carolina's absentee-demographics tables (a dbt
source) and `ms` Mississippi's county status for publications made before the unit status
table (033).

## dbt

One project serves every state. `publication.build_candidate` builds one release and
passes its state's contract from the registry: `state`, `races`, `methods` and
`county_reconciliation` (`exact`, `masked` for New Mexico's privacy-masked counties,
or `none` for states without county results).

```mermaid
flowchart LR
    subgraph models["models/results (tag results)"]
        s["stg_releases · stg_results<br/>stg_result_methods · stg_county_rows"]
        m["contest_results · county_results<br/>contest/county_method_results"]
        s --> m
    end
    subgraph tests["tests (tag results)"]
        t1["release_completeness<br/>every race, every row, right state"]
        t2["candidate_counts<br/>all known or all unknown"]
        t3["county_reconciliation<br/>exact · masked · none"]
        t4["vote_methods<br/>the state's methods, summing to total"]
        t5["unit tests<br/>derivation rules"]
    end
    m --> tests
    ms["models/unit_status (tag unit_status)<br/>unit status + tests"]
    rc["models/ranked_choice (tag ranked_choice)<br/>rcv_rounds + test: same ballots<br/>every round, one majority winner"]
    demo["models/demographics<br/>NC absentee demographics"]
```

A county-bundle state (Illinois, Mississippi, New Jersey, Wisconsin: `county_feed_status`) builds
`tag:results tag:unit_status`, a state whose parser publishes ranked-choice
rounds (Alaska, `State.ranked_choice`) adds `tag:ranked_choice`, and the demographics
dataset builds `tag:demographics`. Tests run with cautious indirect selection, so a test runs only
when every model it reads was built.

## Publication rules

```mermaid
stateDiagram-v2
    [*] --> Candidate: dbt build in an isolated schema
    Candidate --> Rejected: any node failed, warned or skipped
    Candidate --> Unchanged: outputs identical to live
    Candidate --> Rejected: release older than live, needs explicit restore
    Candidate --> Published: promote under new publication_id
    Published --> Live: current_publications switched
    Live --> [*]
    Unchanged --> [*]: already_current
    Rejected --> [*]: live publication stays
```

A per-state advisory lock stops two publications for one state from overlapping;
different states publish in parallel.

A **historical publication** (made by `deploy adopt-history`, [adopting a retired source's
history](adopting-history.md)) goes through the same checks and writes the same tables, but skips the
older-release refusal below and is never switched in as `current_publications`, so no dashboard
shows it. `ops.history_adoptions` links it to the old source's snapshot and publication and lists the
contests its snapshot lacked (`absent_contests`).

A release is older than the live one by the report time its source printed, where that time
carries its zone (an ISO time, or a stated zone such as CST: most of the 2026 sources). Where a
source prints no time, only a clock without its zone, or only a version, it is older when its
snapshot was first collected before the live one's: that also catches an old file a state
serves again, whose bytes were seen before, and the replay of an old snapshot, which gets a
new release number but keeps its collection time. An older release is refused unless it is an
explicit restore. An equal time, or no way to tell, falls back to load order (a higher release
number is accepted, so a correction under the same stamp goes through), and a release whose
parsed results are identical to the live one's is never an older one (Washington serves
byte-different copies of one version). Manual imports also refuse an older report time at
import. Florida still orders its releases by the official file's own timestamps and Iowa treats
byte-different Clarity bundles of one results version as the same release; both follow the
election definition's source for the state, not a source ID written in code.
