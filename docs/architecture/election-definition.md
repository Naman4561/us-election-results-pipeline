# The election definition

Everything that belongs to one election (which races are up, each state's source and vote methods,
how a source is acquired, the TLS exceptions) is data in `config/elections/<id>/`, not code. Code is
`election_pipeline/elections.py`; tests are `tests/test_elections.py`. `states.py` keeps only what is
true of a state in every election: its name, its parser module and the kind of place it reports by
(`config/states.toml`). `elections.load()` joins the two into the `State` and `Source` objects the
rest of the code uses. A new election is a new folder.

## Layout

```
config/elections/2026-general/
  election.toml          # id, date, collector limits, the TLS exceptions ([[tls]])
  states/CT.toml         # one file per state: races, methods, source, how it is acquired
  datasets/<name>.toml   # a source that is not a state's results (NC's absentee file)
  rosters/CT.json        # the reviewed candidates and counties of every race
  counties/CT.json       # the state's county table
  tables/il-units.json   # other reviewed tables: county contracts (IL's: State Board; il-units-county.json: its own sites), IL contests, NH towns, ...
config/methods.toml      # the vote methods a state may split results into
```

A state's rosters, tables and file are part of its parse code hash and release check key
(`elections.fingerprint`), so a change re-checks only that state.

## A state file

```toml
code = "CT"
methods = ["total_votes"]
collection_backend = "connecticut"   # only where a state differs from the defaults

[races]                              # senate defaults true, governor false
senate = false
governor = true
house = [1, 2, 3, 4, 5]

[races.special]                      # a special election or runoff beside a regular race
"SEN-3" = "U.S. Senate (special)"
"05-R" = { name = "U.S. House runoff", tab = "Runoff" }

[races.runoff]                       # a race whose count goes to a runoff not yet held
"05" = "2026-12-12"

[races.uncontested."10"]             # a seat nobody opposed: winner, party, basis, source
winner = "A. Name"
party = "DEM"
basis = "What the statute and the state say"
source = "https://..."

[acquisition]
mode = "http"                        # http | manual (a manual source also has final, max_age_seconds)

[source]                             # the Source fields, as in settings.Source
id = "ct_2026_general"
page = "https://..."                 # landing page, never fetched
url = "https://..."
format = "bundle"
primary_filename = "version.json"
expected_members = ["version.json", "lookup.json"]
min_interval_seconds = 600
```

- **Contest ids** follow [the convention](contest-ids.md): `SEN-3` is `GA-US-SEN-3` beside the
  regular `GA-US-SEN-2`; `05-R` is `LA-US-HOU-05-R`. The registry says which races belong to one seat
  (`State.variants`), and the dashboard shows such a seat as tabs (regular, special, runoff).
- **A state that only has a special Senate race** says `senate_special = true` and its class
  (`senate_class = 3`), so its id is the seat's own (`FL-US-SEN-3`).
- **A seat nobody opposed** is no part of `State.races` and has no votes; the payload lists it and the
  dashboard shows it as unopposed.
- **A source with release-ordering rules beyond the generic one** (report time, else when the bytes
  were first collected) names them in `release_rules/<slug>.py`; Florida and Iowa do.
- **TLS exceptions** are declared in `election.toml`: the exact hosts, what is added, the packaged
  certificate and its SHA-256, and why. `tests/test_tls.py` pins the reviewed set.
- **Acquisition is read, not only recorded.** `manual configure` takes a manual source's freshness
  limit and final flag from it, `deploy go-live` follows it, and the monitor reports
  `acquisition/<source>` if the production catalog disagrees. The catalog keeps runtime state
  (enabled, public, status, publication ids).

## How a change is proved

`tests/fixtures/registry/registry_2026.json` is a golden record of every `State` and `Source` field,
the collector's limits and how each source is acquired. `tests/test_elections.py` requires the
definition to reproduce it exactly. A deliberate change is accepted with
`scripts/regenerate_registry_golden.py`, which rewrites the record and its SHA-256 in the fixture
ledger together. A parse is identified by `identity.parse_code_hash(state)`: the state's parser, the
package modules it imports, the resource files and its part of the definition.

## Still open

About 30 parsers still refuse any election date but `2026-11-03`, so a new election needs those
edited; the plan is for parsers to take the election as a parameter.
