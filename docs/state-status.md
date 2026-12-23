# State status

Where each state's 2026 general election results stand. This is a **snapshot, written by hand from the
deployment catalog (`deploy status`) and the database**, as of **about 5:30 PM EST on December 21,
2026**, the close-out report for the project; the catalog and the dashboard are the authority and move
on their own. [States](states.md) describes each source.

| Column | Meaning |
| --- | --- |
| **Collection** | **Polled**: the worker collects it on its cycle. **Paused**: collection is stopped (`deploy pause`); the last publication stays public, which is how a certified state is left. **By hand**: an operator saves the state's page or export and imports it ([manual results](manual-results.md)). |
| **Status** | **Official**: the state certified its results and we publish them as official. **Unofficial**: not certified, or certified and not yet published as official. |
| **Newest data** | When the newest snapshot behind the live results was first collected, in Eastern time. A state's file can change without its votes changing, so this is not the time of the last vote change. |

34 of the 50 states are published as official; the other 16 are unofficial. On December 5 it was 27
and 23.

| State | Collection | Status | Newest data (EST) | Notes |
| --- | --- | --- | --- | --- |
| Alabama | Paused | Official | Dec 21, 5:24 PM | The State Canvassing Board's certified results (certified Nov 23, a scanned PDF), imported from a transcription checked to the PDF's Total rows, with county detail. They differ slightly from the unofficial election-night feed (for example, Governor: Tuberville 872,910, Jones 806,868). |
| Alaska | Paused | Official | Nov 24, 8:07 PM | Results by State House district (overseas ballots are statewide only). |
| Arizona | Paused | Official | Dec 2, 10:49 PM | Collected over HTTP since Dec 3, now paused. |
| Arkansas | Paused | Official | Nov 19, 11:47 AM |  |
| California | Polled | Unofficial | Dec 3, 8:48 PM |  |
| Colorado | Polled | Unofficial | Dec 2, 1:18 PM |  |
| Connecticut | Paused | Official | Dec 2, 8:47 AM | Results by town; fusion party lines added up per candidate. |
| Delaware | Paused | Official | Nov 10, 2:30 PM |  |
| Florida | Paused | Official | Nov 17, 11:15 AM | District 10 was uncontested and is not in the results file. |
| Georgia | Paused | Official | Nov 21, 9:47 PM |  |
| Hawaii | Paused | Official | Nov 11, 1:38 AM |  |
| Idaho | Paused | Official | Nov 16, 3:47 PM |  |
| Illinois | Paused | Official | Dec 5, 3:01 PM | The State Board of Elections' official canvass, read from its county results pages: all 102 counties. Attested as certified on Dec 4. |
| Indiana | Polled | Unofficial | Dec 3, 4:16 PM |  |
| Iowa | Polled | Unofficial | Nov 30, 5:30 PM | Polled on a slow cycle; its feed is not marked official. |
| Kansas | By hand | Official | Nov 17, 10:52 AM |  |
| Kentucky | By hand | Unofficial | Nov 20, 10:54 AM | Saved by hand: its live feed and data files refuse automated clients. Waiting for certified results. |
| Louisiana | Polled | Official | Dec 18, 6:02 AM | Official for November; polled again for the December 12 runoff (House districts 5 and 6), collected through Dec 18. |
| Maine | By hand | Official | Nov 23, 3:48 PM |  |
| Maryland | Paused | Official | Dec 3, 10:46 AM |  |
| Massachusetts | Paused | Official | Nov 22, 10:52 PM |  |
| Michigan | By hand | Official | Nov 25, 12:28 PM |  |
| Minnesota | Paused | Official | Dec 9, 9:18 AM | Attested as certified on Dec 9. |
| Mississippi | Paused | Official | Nov 18, 11:32 PM | Official, final: all 82 counties imported from their certified Official Recapitulations (attested as certified on Nov 30). Senate and the four House districts. |
| Missouri | By hand | Unofficial | Nov 19, 12:00 AM | Saved by hand: the Secretary of State's All Results page (PDF). Statewide and congressional district totals only; no Senate race in 2026. Waiting for certified results. |
| Montana | Polled | Unofficial | Dec 4, 1:46 PM |  |
| Nebraska | Paused | Official | Dec 2, 8:00 AM |  |
| Nevada | By hand | Unofficial | Nov 19, 5:11 PM | Saved by hand: its results app's data files. Waiting for certified results. |
| New Hampshire | By hand | Unofficial | Nov 19, 4:02 PM | Saved by hand: its results spreadsheets (its site refuses automated clients). Waiting for certified results. |
| New Jersey | Polled | Unofficial | Dec 18, 9:16 AM | A county bundle: all 21 counties are polled. |
| New Mexico | Paused | Official | Nov 24, 9:23 PM |  |
| New York | By hand | Unofficial | Nov 19, 12:15 AM | Saved by hand: the election-night page (PDF); fusion party lines added up per candidate. Waiting for certified results. |
| North Carolina | Paused | Official | Nov 30, 9:16 AM |  |
| North Dakota | Paused | Official | Nov 18, 3:03 PM |  |
| Ohio | By hand | Unofficial | Nov 11, 10:26 PM | Saved by hand: Ohio's download answers a request from the operator's own computer, but the server is refused by Cloudflare (checked Dec 2, 2026). |
| Oklahoma | By hand | Official | Nov 13, 6:24 PM |  |
| Oregon | Paused | Official | Dec 12, 5:48 PM | The certified abstract of votes, attested as certified on Dec 10. |
| Pennsylvania | By hand | Unofficial | Nov 19, 12:33 PM | Saved by hand: the Department of State's county results export (its site refuses automated clients). Waiting for certified results. |
| Rhode Island | Paused | Official | Nov 24, 7:18 PM | Statewide and district totals only (reported by town). |
| South Carolina | Paused | Official | Nov 10, 5:26 PM |  |
| South Dakota | Polled | Unofficial | Dec 4, 2:41 PM | Polled on a slow cycle. |
| Tennessee | By hand | Unofficial | Nov 19, 12:15 AM | Saved by hand: the Followed Races page (PDF). Waiting for certified results. |
| Texas | Paused | Official | Dec 8, 5:00 PM |  |
| Utah | Paused | Official | Dec 7, 12:18 PM | Its feed marks the results official. |
| Vermont | Paused | Official | Nov 12, 11:25 AM |  |
| Virginia | Paused | Official | Dec 7, 1:32 PM | Its feed marks the results official. |
| Washington | Paused | Official | Nov 25, 3:17 AM |  |
| West Virginia | Polled | Unofficial | Nov 18, 12:16 PM |  |
| Wisconsin | Paused | Official | Dec 12, 7:08 PM | A county bundle: results are the counties' own reports; attested as certified on Nov 30. |
| Wyoming | By hand | Official | Nov 10, 4:37 PM |  |

## Limitations

- **Sixteen states are unofficial.** Eight of them are saved by hand and waiting for a certified
  file (Kentucky, Missouri, Nevada, New Hampshire, New York, Ohio, Pennsylvania, Tennessee). Of the
  polled ones, Colorado and Iowa publish feeds that never mark themselves official; California,
  Indiana, Montana, New Jersey, South Dakota and West Virginia have not been certified in the
  pipeline.
- **Alabama's certified results come from a transcription.** The state publishes its certificate only
  as a scanned PDF, so the numbers were read from the page images by hand and checked: every
  candidate's county rows add up exactly to the PDF's Total row, and the pipeline's reader checks them
  again on import.
- **County results are the counties' own** in Illinois, Mississippi, New Jersey and Wisconsin, which
  leave results to their county election authorities; a county that has not published is missing,
  never estimated.
- **Some states publish totals only**: statewide and district totals (Rhode Island, Missouri), results
  by town (Connecticut) or by State House district (Alaska). Vote methods are published by only a few
  states ([states](states.md)).
- **Newest data is a collection time**, not a time of the last vote change.

## Unresolved

- Louisiana's runoff results are as collected through Dec 18; the dashboard shows the live publication.
- Every unofficial state above stays unofficial until its certified results are imported
  ([certified results](certification.md)).
