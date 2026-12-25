# States

All 50 states, every 2026 U.S. Senate, Governor and House race each one holds,
taken only from the state's own election office. The registry
(built from `config/elections/`, the election definition) and each state's file there are the source of truth;
this page explains them.

| State | Source | Races | County results | Vote methods stored |
| --- | --- | --- | --- | --- |
| Alabama | Secretary of State's statewide page and its Export Data workbook (collected) | Senate, Governor, House 1–7 (9) | All 67 counties | Total only |
| Alaska | Division of Elections precinct CSV, and the House race's RCV Detailed Report | Senate, Governor, House at-large (3) | By State House district (40) | Total only (first choice); House rounds statewide |
| Arkansas | Tally (Secretary of State) | Senate, Governor, House 1–4 (6) | All 75 counties | Total only |
| Arizona | The Secretary of State's Enhanced Voting export (JSON), collected | Governor, House 1–9 (10) | All 15 counties | Early ballots, Early A.R.S. 16-579, Late Early, Election Day, provisional (Arizona's own groups) |
| California | Secretary of State results API | Governor, House 1–52 (53) | No | Total only |
| Colorado | Clarity | Senate, Governor, House 1–8 (10) | All 64 counties | Total only |
| Connecticut | Secretary of the State's results app data files (collected) | Governor, House 1–5 (6) | No (reported by town; 169 towns) | Total only |
| Delaware | Department of Elections results JSON | Senate, House at-large (2) | All 3 counties | Total only (methods checked) |
| Florida | Division of Elections results file | Senate, Governor, 27 House (29) | All 67 counties | Total only |
| Georgia | Enhanced Voting (Secretary of State) | Senate, Governor, House 1–14 (16) | All 159 counties | Total only |
| Hawaii | Office of Elections `summary.txt` | Governor, House 1–2 (3) | No | Mail, in person |
| Iowa | Clarity | Senate, Governor, House 1–4 (6) | All 99 counties | Election Day, absentee |
| Idaho | Enhanced Voting | Senate, Governor, House 1–2 (4) | All 44 counties | Total only |
| Illinois | The State Board's official canvass, county by county (a form), as a county bundle | Senate, Governor, House 1–17 (19) | Collected counties | Total only |
| Indiana | Election Division results JSON | House 1–9 (9) | All counties of each district | Total only |
| Kansas | Saved by hand from the results page | Senate, Governor, House 1–4 (6) | Reported counties | Total only |
| Kentucky | State Board results pages, saved by hand | Senate, House 1–6 (7) | All 120 counties | Total only |
| Louisiana | Secretary of State live results | Senate, House 1–6 (7) | All 64 parishes | Total only |
| Maryland | State Board results pages | Governor, House 1–8 (9) | All 24 jurisdictions | Total only |
| Massachusetts | PD43+ (Secretary of the Commonwealth), one CSV per race | Senate, Governor, House 1–9 (11) | All 351 cities and towns (town map) | Total only |
| Michigan | Saved by hand from the Secretary of State's county results export | Senate, Governor, House 1–13 (15) | All 83 counties | Total only |
| Minnesota | Secretary of State media files | Senate, Governor, House 1–8 (10) | All 87 counties | Total only |
| Mississippi | County election offices | Senate, House 1–4 (5) | All 82 counties | Total only |
| Missouri | Saved by hand from the Secretary of State's All Results page (PDF) | House 1–8 (8) | No | Total only |
| Montana | Secretary of State's Statewide Export (collected) | Senate, House 1–2 (3) | All 56 counties | Total only |
| Nebraska | Secretary of State results CSV | Senate, Governor, House 1–3 (5) | No | Total only |
| Nevada | Saved by hand: the results app's manifest, overview and contest files, imported as one zip | Governor, House 1–4 (5) | All 17 counties | Total only |
| Maine | Saved by hand: the Secretary of State's official tabulations and District 2 ranked-choice summary, imported as one zip | Senate, Governor, House 1–2 (4) | All 16 counties; overseas ballots statewide only | Total only |
| New Hampshire | Saved by hand: the Secretary of State's four results spreadsheets, imported as one zip | Senate, Governor, House 1–2 (4) | All 10 counties (House from its towns) | Total only |
| New Jersey | Its 21 county clerks' results, collected as a county bundle | Senate, House 1–12 (13) | All 21 counties | Total only |
| New Mexico | ENR export | Senate, Governor, House 1–3 (5) | All 33 counties, small counts masked | Total only |
| New York | Saved by hand from the State Board's election night page (PDF) | Governor, House 1–26 (27) | All 62 counties | Total only |
| North Carolina | State Board precinct ZIP | Senate, House 1–14 (15) | All 100 counties | Election Day, early, mail, provisional |
| North Dakota | Tally (Secretary of State) | House at-large (1) | All 53 counties | Total only |
| Ohio | Saved by hand from the results XML | Senate, Governor, House 1–15 (17) | All 88 counties | Total only |
| Oklahoma | Saved by hand from the State Election Board's county results export | Senate, Governor, House 1–5 (7) | All 77 counties | Election Day, early, mail |
| Oregon | ENR export | Senate, Governor, House 1–6 (8) | All 36 counties | Total only |
| Pennsylvania | Saved by hand from the Department of State's county results export (CSV text) | Governor, House 1–17 (18) | All 67 counties | Election Day, mail, provisional |
| Rhode Island | Enhanced Voting | Senate, Governor, House 1–2 (4) | No (reported by town) | Election Day, early, mail |
| South Carolina | Clarity (Election Commission) | Senate, Governor, House 1–7 (9) | All 46 counties | Total only |
| South Dakota | ENR export | Senate, Governor, House at-large (3) | All 66 counties | Total only |
| Tennessee | Saved by hand from the Secretary of State's Followed Races dashboard (PDF) | Senate, Governor, House 1–9 (11) | No | Total only |
| Texas | Secretary of State Civix API | Senate, Governor, House 1–38 (40) | No | Total only |
| Utah | Enhanced Voting | House 1–4 (4) | All counties of each district | Total only |
| Vermont | Secretary of State results JSON | Governor, House at-large (2) | All 247 voting towns (town map) | Total only |
| Virginia | Enhanced Voting | Senate, House 1–11 (12) | All 133 localities | Early, Election Day, mail, provisional, post-election |
| Washington | Enhanced Voting | House 1–10 (10) | All 39 counties | Total only |
| West Virginia | Clarity | Senate, House 1–2 (3) | All 55 counties | Total only |
| Wisconsin | Each county's own results report: 12 polled, 5 saved, 55 scans with a signed review (county bundle) | Governor, House 1–8 (9) | Collected counties | Total only |
| Wyoming | Secretary of State certified results (State Canvassing Board) | Senate, Governor, House at-large (3) | All 23 counties | Total only |

A state without a Senate or Governor race in 2026 has none listed. Thirteen states'
files are imported by hand ([manual results](manual-results.md) lists them), as are a county's
reviewed reports in a county bundle (Illinois, Mississippi, Wisconsin), and Wyoming is added from
its certified results alone (no election-night source); every other source is collected by the
worker, at most as often as its `min_interval_seconds` in the state's definition file allows (every
cycle for most, less often for a few). [State status](state-status.md) records where each state's
results stand.

## What each source does not give

Where a state publishes something only partly, or in a form that cannot be checked, the pipeline
leaves it out rather than estimate it. A missing count is unknown, never zero.

**Collected by the worker**

- **Alabama:** the statewide page and its "Export Data" workbook (`collectors/alabama.py`). Every
  county adds up to the page's statewide votes, and those to its contest total; write-ins are one line.
- **Alaska:** first-choice totals statewide and by State House district (no counties); overseas ballots
  belong to no district. The House race's ranked-choice rounds (RCV Detailed Report, collected with
  the CSV) are published round by round (`serving.rcv_rounds`) with round tabs on the dashboard. Every
  round must hold the same ballots, each the last plus the eliminated candidate's transfers, and the
  winner a majority of the last round. The report counts first choices slightly differently from the
  CSV, so the two are checked to hold the same ballots, not the same votes. Precincts are not mapped.
- **Arizona:** the Enhanced Voting export (JSON, with precinct detail) beside the election's status
  (`election.json`, whose `isOfficialResults` says whether results are official; a status from another
  publish is refused). Counties add up to the statewide counts; the statewide party is used where county
  labels vary. Five vote groups are stored under Arizona's own names (`early_ballot`,
  `early_ars_16_579`, `late_early`, `election_day`, `provisional`); "Early Voting" is early ballots, most
  cast by mail, so it is not `early_voting`.
- **California:** statewide and district totals only (county results would take about 190 more
  requests, and the site is behind a JavaScript challenge); the other contest documents are fetched
  only when `governor.json` changes, or hourly. Once the Secretary of State certifies, the Statement
  of Vote's "CSV Files - Voter Nominated" export (an XLSX) is imported as
  `certified-sov-voter-nominated.xlsx` (`deploy certify --certified-file`): each contest's counties
  must list the same reviewed candidates, and its total is the sum of its counties.
- **Colorado, Oregon, Washington:** all-mail states with no method breakdown. A candidate nominated by
  several parties keeps the first party for map colours.
- **Connecticut:** the results app's static files (`Version.json`, then that version's files); a version
  change mid-collection fails the attempt. Fusion party lines are added up under the major party; towns
  add up to statewide. The app prints no update time, so the version is recorded.
- **Delaware:** New Castle County is Wilmington plus the rest of the county; both parts are checked.
- **Florida:** District 10 was uncontested, so it is not in the results file; the definition declares it
  (`[races.uncontested]`) and the dashboard shows it as unopposed. Statewide totals are the sum of the
  official county rows. The file has no report time, so releases are ordered by the file's own
  timestamps and an older file served again cannot replace newer results.
- **Georgia:** the election's data document and one ballot item per race, each with county detail that
  adds up. Methods are not stored (Georgia leaves them blank in some counties).
- **Hawaii:** county results are published only as PDFs and the precinct file does not name counties, so
  there is no county detail.
- **Iowa:** a county with no votes for a candidate prints Total 0 with the other columns blank; only
  then is a blank read as 0.
- **Louisiana:** parish counts must add up to the statewide totals, so a collection that straddles an
  update fails and is retried. House races without a majority go to the December 12 runoff, which the
  portal keeps as an election of its own; the bundle holds both, the 5th and 6th districts show General
  and Runoff tabs (`LA-US-HOU-05-R`, `-06-R`), and the runoff reads zero until it is held; from that day the page opens each of those seats on its runoff, and every other seat on its regular race. The
  November election's `ResultsOfficial` flag makes the publication official; the runoff's says whether
  its races are certified, and until then the publication is official except them, recorded on every
  collection (`source_feed`; see [certified results](certification.md#a-feed-that-holds-races-back-itself)).
- **Maryland:** methods are published, but provisional is "NR" until the canvass, so they are not stored.
- **Massachusetts:** PD43+ lists an election only once certified; each race's city/town CSV is fetched
  by its election ID. Every town's votes, write-ins ("All Others") and blanks add up to its votes cast.
  The CSVs carry no certification flag, so it is unofficial until an operator certifies it.
- **Mississippi:** collected county by county; the Senate race and House districts 1–4 are published
  (the House once turned on with `deploy ms-house --enable`). Each statewide or district figure is the
  sum of the counties ([Mississippi collection](mississippi-collection.md)).
- **Montana:** South Dakota's platform without its statewide CSV; the collector posts the export page's
  "Statewide Export" button. Every download embeds its own time, so worksheets are compared without it
  and the previous bundle is kept while they match (refreshed hourly). No write-ins or methods.
- **Nebraska:** the official CSV has no county detail for these races.
- **New Mexico:** small county counts are printed `*` for privacy and never reconstructed; a county
  sum may fall short of the official total, never exceed it. After certification the county exports
  kept their "Unofficial" title; either title is accepted once the pages are official, and the
  counties must still equal the official statewide CSVs.
- **North Carolina:** county totals are derived from precincts. A NUL party marker on write-in rows is
  stored as no party. Absentee demographics are a separate dataset in their own tables.
- **South Carolina:** six vote methods are checked against each county's count, but only totals are
  stored.
- **Texas:** statewide and district totals; no county detail in the feed. Candidate sums must equal each
  contest's reported total.
- **Rhode Island, Vermont:** Rhode Island reports by city and town plus a "Federal" locality that
  belongs to no county; towns add up to statewide, with no county map. Vermont reports by town, stored
  where other states store counties, and each office's "STATE WIDE" entry equals the sum of its towns.
- **Arkansas, North Dakota (Tally):** every document repeats the publication's version, so a bundle
  never pairs two publications. Indiana's settings, Louisiana's election list and Tally's documents
  each carry the state's own official flag, which the parser records.

**County bundles** (a zip of a manifest and one member per county; see
[data collection](architecture/data-collection.md#county-bundles))

- **Illinois:** the State Board's official canvass, read from its county results page
  (`ElectionVoteTotalsCounty.aspx`). The page is a form: each of the 102 counties is a unit of
  `tables/il-units.json` read from the form posted back for it (format `sbe`, read once, as the canvass
  is final); the county the page first shows (Adams) is the plain request, since a form posted for the
  county already shown answers with no results. The six city commissions have no unit: their votes are
  in their county's. A county is published once its page is read; the page has totals only, and named
  write-ins are summed into one "Write-in" line. Contest titles and candidate spellings are in
  `tables/il-contests.json`. Election night's contract (each authority's own site: Clarity, pollresults,
  GBS and others, or a saved report) is kept in `tables/il-units-county.json` and read as the
  `county-bundle` era ([format eras](architecture/format-eras.md#illinois-a-whole-contract)).
- **Wisconsin:** the Elections Commission posts results only once it certifies, so each county's own
  report is collected, polled where the county answers and saved by hand where not. Readers take the
  layouts that recur, each checked against the totals it prints; any other report is transcribed into a
  signed review. Each county must report the Governor and exactly its House districts. Statewide votes
  are the collected counties' sums: the dashboard shows "N of 72 counties collected" and no statewide
  lead until every county is in. Once the Commission certifies, its Ward by Ward Report workbook is imported as `certified-ward-by-ward.xlsx` (`deploy certify --certified-file`): its Governor and House sheets must add up row by row, county by county and to the Office Totals.
- **New Jersey:** no statewide results before certification, so each county clerk's results are
  collected (Clarity summaries, ES&S summary reports, county pages; a few saved by hand).
  `tables/nj-contests.json` maps each county's contest titles to races and lists every ballot
  candidate; every ballot candidate must be found in every county of its race, and any other line is a
  write-in. Statewide totals are the county sums. Once the state certifies, the Division of Elections'
  "Official General Election Results" for the U.S. Senate and the U.S. House (two PDFs, "Official
  List") are zipped together as `us-senate.pdf` and `us-house.pdf` (`python -m zipfile -c
  certified.zip us-senate.pdf us-house.pdf`) and imported as `certified-official-lists.zip`
  (`deploy certify --certified-file`): every ballot candidate must be listed once with exactly its
  race's counties, which must add up to its total, and a district's candidates to its total. The lists
  count no write-ins, so the certified publication has none.
- **Mississippi:** see above.

**Saved by hand** (the site refuses automated clients, or posts documents; see
[manual results](manual-results.md))

- **Kansas:** the results page; the source is final (updates stopped after Nov 6). Unreported counties
  are grey on the map, never zero.
- **Kentucky:** the live feed and data files refuse automated clients. The operator saves each race's
  Statewide page with its County Results view open (seven MHTML pages, `parsers/ky_pages.py`); each
  race's counties must add up to the statewide totals and every page must be the same update. Totals only.
  Certified: the Secretary of State's "Certification of Vote Totals" PDF, imported as
  `certified-vote-totals.pdf`; each race's counties add up to its Total Votes, candidates keep the
  pages' ballot names, and named write-in candidates are one "Write-in" line.
- **Maine:** the official tabulations (Senate, Governor and District 1 by municipality, District 2 by
  precinct) and RCTab's District 2 ranked-choice summary, as one zip. Places add up to their ballots
  cast and counties to the total row (formulas read from stored values, so this checks the file is
  unedited). Overseas (UOCAVA) ballots are in no county (`statewide_only_votes`). District 2's rounds
  are published (`serving.rcv_rounds`) and checked like Alaska's. No report time is printed: it is
  declared at import.
- **Michigan:** the county results export (tab-separated); no statewide rows (statewide totals are the
  county sums), write-ins one line per office; the site's "Updated" time is declared at import.
- **Missouri:** the All Results page as a PDF; statewide district totals only, each district's
  candidates adding up to its Total Votes. Certified: the "OFFICIAL RESULTS" PDF by county,
  imported as `certified-county-results.pdf`; a district's table is known by its reviewed ballot
  (its title prints below it), each county adds up to its total and the counties to the Total row.
  District totals only, as before; named write-in candidates are one "Write-in" line.
- **Nevada:** the app's `manifest.json`, the overview it names and the Governor and House contest files;
  each must have the manifest's SHA-256. Counties add up to the overview's totals; a county the state
  masks for privacy is left out of that contest. "None of These Candidates" is kept as a choice.
- **New Hampshire:** four results spreadsheets as one zip; each sheet's rows add up to its TOTALS row
  (Excel formulas, so this checks the file is unedited). House towns are summed into counties
  (`tables/nh-towns.json`). The report time is declared at import.
- **New York:** the election-night page as a PDF read in layout mode. A candidate's fusion lines add up
  to its printed total, each area's candidates, blanks, voids and write-ins to its Total Votes, and the
  counties to All Counties. Candidates are stored under their first party line. Certified: the
  State Board's "Accessible Results" workbook, imported as `certified-accessible-results.xlsx`
  (Governor by county, each district by the counties or parts it takes); party lines, counties and
  blank, void and scattering (write-in) rows add up to the workbook's totals by county, party line
  and candidate.
- **Ohio:** the official XML. Certified: the Secretary of State's official canvass workbook
  (`statewide-races-summary.xlsx`, amended December 6), imported as `certified-canvass.xlsx`; each
  candidate's 88 county rows add up to its Total row, the Master sheet must agree with the Statewide
  Offices and U.S. Congress sheets, and a district's columns may count no votes outside it. Candidates
  keep the XML's selection IDs and ballot names (`CANVASS_SELECTIONS` in `parsers/oh.py`).
- **Oklahoma:** the county results export; statewide totals are the county sums.
- **Pennsylvania:** the county results export (`UnOfficial_<time>.txt`); no statewide rows, no
  write-ins; Election Day, mail and provisional votes add up to each count. The report time is declared.
- **Tennessee:** the Followed Races dashboard as a PDF; statewide totals with percentages and no race
  totals, so one total must fit every printed percentage (within 0.01) and be at least the candidates'
  sum. The report time is declared. Certified: the results by precinct (U.S. Senate and House,
  summed over every precinct; the file prints no totals) zipped with the dashboard PDF the
  unofficial publication was read from, as `certified-precinct-results.zip` (members
  `precinct-results.xlsx` and `results.pdf`). The General Assembly certifies the Governor's race in
  January, so the Governor comes from the dashboard and the parse names it pending: the import's
  attestation must name `--pending-contest TN-ST-GOV` ([manual results](manual-results.md#certification)).
- **Wyoming:** the State Canvassing Board's certified results (no election-night source).

## Awaiting certified results

The map labels a state "Awaiting certified results" while it holds elections this year but has no
public source (`awaiting_certified` in `tables/election-facts.json`); a state leaves the label once a
source of its is public. Such a state is added from its certified canvass, as a manual source whose
first import is the certified file ([manual results](manual-results.md#a-state-added-from-its-certified-results)),
or from any results file it posts. In the 2026 election every state has a public source.
