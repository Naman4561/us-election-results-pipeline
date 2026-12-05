# The election definition

Status: **released and in use** (steps 3.1 and 3.2 of the plan, R-008). The definition and its
loader (`election_pipeline.elections`) are tested against a golden record of the registry as it was.
The registry (`STATES`), `load_config` and every source read it; `config/sources.toml` is gone. TLS
exceptions and each source's acquisition are declared in it. The rosters, the county tables
(`counties/`) and the reviewed per-state tables sit beside it (`rosters/`, `tables/`), where each
state's parse code hash and release key include them. The vote-method vocabulary
(`config/methods.toml`), the contest ID convention ([contest IDs](contest-ids.md)) and the
release-order rules (`release_rules/`) have since been done too. One thing is only partly done:
about 30 parsers still refuse any election date but `2026-11-03` (steps 3.3 and 3.4: parsers take the
election as a parameter), so a new election still needs those edited. This page says what is
per-election, where it lives, what the definition holds, and how each step proves it changed
nothing.

## Why

The 2026 election is baked into the code. Per-election facts (which races are up, each
state's source, vote methods, how a source is acquired) sit in `State` beside durable facts
(a state's name, its parser). 42 parsers refuse any election date but `2026-11-03`; 194
literals of "2026" are in the 50 state parsers alone. How a source is acquired is not in
the repository at all: 17 of the 50 are manual, and that is recorded only in production's
catalog. For another cycle, someone would edit code across the package, and the repository
could not say how any source was acquired. Moving the per-election facts into data fixes
both.

## What was per-election when this began (the inventory)

This is the inventory as it stood when the definition was introduced (November 2026), kept to show
what moved. The counts are of that time; for today's, read the definition and the catalog.

| Where | What | Count |
|---|---|---|
| `states.py` `State` | 17 fields per state (below) | 50 states |
| `config/sources.toml` | url, election date, format, expected members, intervals, limits | 51 sources (50 results, 1 NC demographics) |
| production catalog only | `acquisition` http / manual, `manual_final`, max age | 33 http, 17 manual (AZ IL KS KY ME MI MO NH NJ NV NY OH OK PA TN WI WY) |
| `config/elections/2026-general/rosters/` (were `resources/rosters_2026/`) | reviewed candidates and counties | 48 states; AK and MS keep their own scope files |
| `resources/*_2026_*.json` | IL, NJ, WI contests; NH towns; MS counties and House; AK scope | 6 files |
| `tables/election-facts.json` (was `resources/elections_2026.json`) | which states elect a Senator or Governor, certification sources | 1 file, read by the dashboard |
| 42 parsers | `source.election_date != "2026-11-03"` refusals | 42 (about 30 still, see Status) |
| shared readers | Clarity's 2026-11-03..12-31 window, "2026 General", "11/3/2026"; ENR's `/2026` regex; Enhanced Voting and Tally date checks | 5 modules |
| collectors | SC's upload-path regex and Indiana's version code | 2 |
| `publication.py` | `FLORIDA_SOURCE`, `IOWA_SOURCE`: release-ordering rules keyed on 2026 source IDs (now `release_rules/fl.py`, `ia.py`, found by the state's source) | 2 |
| `dashboard/server.py` | `RUNOFFS` (LA-US-HOU-05, LA-US-HOU-06 on 2026-12-12; now read from the definition) | 1 |
| `recovery.py` | an advisory lock key that is the election date, 20261103 | 1 |
| `tls.py` | per-host exceptions: Alaska's issuer chain, Hinds County's CBC suites, Florida's root | 3 |
| `deployment/control.py` | which resource files each state owns, for release check keys | 1 |

How the 50 state parsers read: 27 have their own reader; the rest sit on a platform (Enhanced
Voting 7, Clarity 6, ENR 5, Tally 3, and workbook readers).

### The `State` fields, sorted

| Durable (kept in code) | Per-election (move to the definition) |
|---|---|
| `code`, `name`, `parser_module`, `local_unit` | `source_id` (merged with the source entry), `house`, `senate`, `governor`, `methods`, `county_results`, `source_page`, `vote_basis`, `collection_backend`, `county_feed_status`, `county_privacy_masking`, `method_note`, `statewide_only_votes`, `optional_house`, `collected_counties` |

`local_unit` stays durable because a state's kind of place does not change between cycles
(towns, counties, House districts); `county_privacy_masking` is per-election because a state
may stop masking.

## Layout

```
config/elections/2026-general/
  election.toml          # id, date, every collector limit, the TLS exceptions ([[tls]])
  states/CT.toml         # one file per state: races, methods, reporting policy, source,
                         # how the source is acquired
  datasets/<name>.toml   # a source that is not a state's results (NC's absentee file)
  rosters/CT.json       # the reviewed candidates and counties of every race
  tables/il-contests.json  # reviewed per-state tables: IL, NJ, WI contests, NH towns,
                         # MS counties and House, AK scope, the dashboard's election facts
```

It is under `config/` because the image already copies that folder. `sources.toml` is gone;
the rosters and tables that were under `resources/` are here, so a new election is a new
folder and nothing in `src/` names a year. County FIPS tables (step 3.5) will join them.

`states.py` keeps only what is true of a state in every election, as `elections.DURABLE`: its
name, its parser module and the kind of place it reports by. A state's file may not set
those. `elections.load()` joins the two into the `State` and `Source` objects the code
already uses.

### A state file

```toml
code = "CT"
methods = ["total_votes"]
collection_backend = "connecticut"   # only where a state differs from State's defaults

[races]                              # senate defaults true, governor false
senate = false
governor = true
house = [1, 2, 3, 4, 5]

[races.special]                    # optional: a special election or runoff beside a regular race
"SEN-3" = "U.S. Senate (special)"    # a special election for a Class 3 seat: CT-US-SEN-3, its tab "Special"
"05-R" = { name = "U.S. House runoff", tab = "Runoff" }   # CT-US-HOU-05-R

[races.runoff]                     # optional: a race whose count goes to a runoff not yet held
"05" = "2026-12-12"                # the dashboard marks CT-US-HOU-05 "Runoff pending"

[races.uncontested."10"]           # optional: a House seat nobody opposed (no ballot, no votes)
winner = "A. Name"
party = "DEM"
basis = "What the statute and the state say"
source = "https://..."             # the state's own record of it

[acquisition]
mode = "http"                        # http | manual (R-014)
# a manual source also has: final = true, max_age_seconds = 21600

[source]                             # the Source fields, named as in settings.Source
id = "ct_2026_general"
page = "https://ctemspublic.tgstg.net/#/home"   # landing page, never fetched
url = "https://ctemspublic.tgstg.net/ng-app/data/election/108/Version.json"
format = "bundle"
primary_filename = "version.json"     # always explicit (R-012)
expected_members = ["version.json", "lookup.json"]
min_interval_seconds = 600
```

A source's election date is the election's.

Two lists the schema used to hold are data too. The vote methods a state's results may be split
into are named once, with what each means, in `config/methods.toml`: the definition refuses a state
that lists another, and the database checks only the shape of a name, so a state with groups of its
own needs one reviewed line there and no migration (R-032). A special election or a runoff is listed under `[races.special]` by its seat and extras, without the
state and level, and a name, with the tab it is labelled by on the dashboard (default "Special"; "Runoff"
for a runoff). Its contest ID follows the convention in `contest-ids.md` (`SEN-3` is `GA-US-SEN-3` beside
the regular `GA-US-SEN-2`, a second Senate seat shown with the first as tabs; `05-R` is `LA-US-HOU-05-R`
beside `LA-US-HOU-05`), a release must always have it, and the schema accepts that form (R-033). The registry says which
races belong to one seat (`State.variants`), the API gives each such race a `variant` (its seat and
tab), and the dashboard shows the seat as tabs, the way it shows the rounds of a ranked-choice race:
the regular race first ("Regular", or "General" beside a runoff), then each special or runoff. The
chosen tab is in the page address. The Senate and Governor maps and the national view still show the
regular race; a House district is listed once, whatever its tabs.

The same tabs are on a state's own panel, as its one bar (a seat has no tabs of its own beside it): its
map moves with them, and the open seat moves to its race of the chosen election (a seat with no election
of that kind is drawn as holding none). A state with a single election of the office, such as Florida's
or Ohio's special Senate seat, has no bar. Until a tab is chosen, or comes in the address, the page opens on
the Runoff tab from the day the runoff is held (the date in `[races.runoff]`, which the payload carries on
the runoff race), in Eastern time, and on the regular election before it; "Runoff pending" is shown only
until that day. Choosing a tab, or another office, ends or restarts that default.

A state whose only Senate race this cycle is a special election (Florida's and Ohio's, for seats their
Senators left) says `senate_special = true` and the class of the seat (`senate_class = 3`) in its state
file. It has no regular race beside it, so its contest ID is the seat's own, `FL-US-SEN-3`: the class says
which seat it is, so it cannot be mistaken for another year's Florida Senate race, and the field says it is a
special. (Before the convention it was `FL-SEN`.) The race is labelled "U.S.
Senate (special)", the payload marks it (`kind: "special"`, `variant: {seat, tab: "Special", only: true}`),
and the national panel shows it in its default view, as its state's one Senate election, and under the
Special tab, which holds the specials alone; opening the state shows one race and no seat tabs. A special that goes to a runoff takes the extras `-S-R`
(`SEN-3-S-R`, under `[races.special]`, with the tab "Special runoff").

The national panel has the same tabs for the whole office: the regular election, then each kind of
special election or runoff some state holds (`electionTabs`). Choosing one redraws the map for it: a
state or district that holds an election of that kind is coloured by it, every other seat is drawn
as holding none (`not_in_tab`), the counts are of the chosen election, and opening a state shows
that race with the state's own tabs agreeing. The choice is the fifth part of the address
(`#senate/US///Special`).

A state whose source needs release-ordering rules beyond the generic one (report time, else when
the bytes were first collected) names them in `src/election_pipeline/release_rules/<slug>.py`
(`RULES`, a `Rules` subclass with `describe`, `forward`, `equivalent` and `strict_copies`); Florida
(file Last-Modified ranges) and Iowa (equivalent Clarity bundles) are the two. `publication.py`
asks the hooks and holds no state's facts (R-002).

A runoff not yet held is listed under `[races.runoff]` with its date (Louisiana's two December 12
runoffs were held in the dashboard server's code, R-041; the server now reads them from the
definition), and a seat nobody opposed under `[races.uncontested]` (R-018): the state leaves it off
the ballot and out of its results, so it is no part of `State.races` and has no votes, but the
payload lists it (`uncontested`), the map draws it in its winner's party colour with a dashed
outline, the House list names it "unopposed", and the national count reads, for 2026, 435 races,
one uncontested. Its winner, party, basis and source are all required, and the basis must say what
the sources say and no more.

`election.toml` also declares each host that needs more than the platform's default TLS
(R-017): its exact hosts, what is added (`issuer_bundle`, `trusted_root` or `legacy_cbc`), the
packaged certificate and the SHA-256 its bytes must have, and why. The loader refuses a host
named twice, a certificate without its hash, or a non-forward-secret cipher suite;
`election_pipeline.tls` applies them with the same checks as before, and `tests/test_tls.py`
pins the reviewed set, so changing a trust decision means changing a test. The election file
and a state's own file are part of that state's release check key and publication hash
(`elections.fingerprint`): edit one and only the affected sources are re-checked.

Acquisition is read, not only recorded: `manual configure` takes a manual source's freshness
limit and final flag from its declaration and refuses a source the definition acquires over
HTTP; `deploy go-live` follows it; and the monitor reports `acquisition/<source>` if the
production catalog ever disagrees with it. The production catalog keeps what is runtime state
(enabled, public, status, publication ids); the definition holds what the repository must know
to reproduce it, including how each source arrives. County units stay a
`collection_backend` of an http source, as Mississippi's are today.

## How each step proves it changed nothing

1. **A golden snapshot, taken before the definition existed.** `tests/fixtures/registry/
   registry_2026.json` holds every `State` and `Source` field of today's code, the collector's
   limits and how each source is acquired (17 manual at the time, with their final flags and
   limits, from production's catalog on Nov 25). `tests/test_elections.py` requires the definition to
   reproduce it exactly, part by part so a difference names its state or source (until step 3.2 it
   also had to equal the objects `states.py` and `sources.toml` produced). A deliberate later
   change (Arizona moved to http on Dec 3) is accepted with
   `scripts/regenerate_registry_golden.py`, which rewrites the snapshot and the SHA-256 the
   fixture ledger keeps for it together.
2. **3.1 changes no consumer.** It adds the definition, the loader and the tests only.
   Production code still reads `states.py` and `sources.toml`, so nothing can change.
3. **3.2 switches the consumers** (`STATES` and sources derive from the definition). Its
   proof is the whole suite, the golden test, and the nightly reproduction: all 50 live
   publications must re-create with identical parse output hashes, though the code hash
   differs.
   A parse is identified by `identity.parse_code_hash(state)` (R-015): the state's parser module,
   every package module that and the parse step import (found from their import statements), the
   package's resource files, and `elections.fingerprint(state)`. Another state's parser, roster
   or county table is no part of it, so changing one reparses only that state; shared code still
   reparses every state that imports it. `collector_code_hash` (the whole package) remains the
   identity of a release and of a collection or load run.
4. **Parsers change last and one platform at a time** (3.3, 3.4): each parser's output files
   must hash the same before and after, shown on its fixture and by reproduction.

## Decisions (settled)

1. **TOML for definitions, JSON for rosters and tables**, the repository's existing split.
2. **Durable and per-election as sorted above**: `local_unit` is durable, and
   `county_privacy_masking` is per-election.
3. **Acquisition is declared in the definition** (`http` or `manual`); the catalog keeps the
   runtime flags. `deploy register` and `manual configure` read it (step 3.2).
4. **One election at a time.** The loader takes one election id. A runoff, special or primary
   beside the general is a later extension, designed with the contest IDs of step 3.6.
5. **Parsers receive the election as a parameter** (step 3.3), not from a module global, so a
   parser test can run against any election's definition.

## Later steps

The county tables (3.5, `counties/`), the vote-method vocabulary (3.6, `config/methods.toml`) and
the release-order rules (3.7, `release_rules/`) were done with their own steps and reviews. Parsers
taking the election as a parameter (3.3 and 3.4) is the part still open.
