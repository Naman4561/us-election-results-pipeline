# State status

Where each state's 2026 general election results stand. This is a **snapshot, written by hand from the
deployment catalog (`deploy status`) and the public API**, as of **about 12:45 AM EST on December 25,
2026**; the catalog and the dashboard are the authority and move on their own. [States](states.md)
describes each source.

| Column | Meaning |
| --- | --- |
| **Collection** | **Polled**: the worker collects it on its cycle. **Paused**: collection is stopped (`deploy pause`); the last publication stays public, which is how a certified state is left. **By hand**: an operator saves the state's page or export and imports it ([manual results](manual-results.md)). |
| **Status** | **Official**: the state certified its results and we publish them as official. **Unofficial**: not certified, or certified and not yet published as official. |
| **Newest data** | When the newest snapshot behind the live results was first collected, in Eastern time. A state's file can change without its votes changing, so this is not the time of the last vote change. |

40 of the 50 states are published as official; the other 10 are unofficial. On December 21 it was 34
and 16, and on December 5, 27 and 23.

| State | Collection | Status | Newest data (EST) | Notes |
| --- | --- | --- | --- | --- |
| Alabama | Paused | Official | Dec 21, 5:24 PM | The State Canvassing Board's certified results (certified Nov 23, a scanned PDF), imported from a transcription checked to the PDF's Total rows, with county detail. They differ slightly from the unofficial election-night feed (for example, Governor: Tuberville 872,910, Jones 806,868). |
| Alaska | Paused | Official | Nov 24, 8:07 PM | Results by State House district (overseas ballots are statewide only). |
| Arizona | Paused | Official | Dec 2, 10:49 PM | Collected over HTTP since Dec 3, now paused. |
| Arkansas | Paused | Official | Nov 19, 11:47 AM |  |
| California | Paused | Official | Dec 24, 4:08 AM | The Secretary of State's certified Statement of Vote export (voter-nominated offices), attested as certified on Dec 11; statewide totals. |
| Colorado | Paused | Official | Dec 11, 4:18 AM | Attested as certified on Nov 27. |
| Connecticut | Paused | Official | Dec 2, 8:47 AM | Results by town; fusion party lines added up per candidate. |
| Delaware | Paused | Official | Nov 10, 2:30 PM |  |
| Florida | Paused | Official | Nov 17, 11:15 AM | District 10 was uncontested and is not in the results file. |
| Georgia | Paused | Official | Nov 21, 9:47 PM |  |
| Hawaii | Paused | Official | Nov 11, 1:38 AM |  |
| Idaho | Paused | Official | Nov 16, 3:47 PM |  |
| Illinois | Paused | Official | Dec 5, 3:01 PM | The State Board of Elections' official canvass, read from its county results pages: all 102 counties. Attested as certified on Dec 4. |
| Indiana | Polled | Unofficial | Dec 11, 8:17 PM |  |
| Iowa | Polled | Unofficial | Dec 9, 7:30 PM | Polled on a slow cycle; its feed is not marked official. |
| Kansas | By hand | Official | Nov 17, 10:52 AM |  |
| Kentucky | By hand | Unofficial | Nov 20, 10:54 AM | Saved by hand: its live feed and data files refuse automated clients. Its Certification of Vote Totals was saved on Dec 24; its reader is in the next release. |
| Louisiana | Polled | Official | Dec 23, 6:02 AM | Official for November; the December 12 runoff (House districts 5 and 6) is shown as pending certification. |
| Maine | By hand | Official | Nov 23, 3:48 PM |  |
| Maryland | Paused | Official | Dec 3, 10:46 AM |  |
| Massachusetts | Paused | Official | Nov 22, 10:52 PM |  |
| Michigan | By hand | Official | Nov 25, 12:28 PM |  |
| Minnesota | Paused | Official | Dec 9, 9:18 AM | Attested as certified on Dec 9. |
| Mississippi | Paused | Official | Nov 18, 11:32 PM | Official, final: all 82 counties imported from their certified Official Recapitulations (attested as certified on Nov 30). Senate and the four House districts. |
| Missouri | By hand | Unofficial | Nov 19, 12:00 AM | Saved by hand: the Secretary of State's All Results page (PDF). Congressional district totals only; no Senate race in 2026. Its OFFICIAL RESULTS by county were saved on Dec 24; their reader is in the next release. |
| Montana | Polled | Unofficial | Dec 23, 7:16 PM | The state's results still say unofficial (checked Dec 24). |
| Nebraska | Paused | Official | Dec 2, 8:00 AM |  |
| Nevada | By hand | Official | Dec 25, 12:02 AM | Its results app's data files, marked Official in the app's release of Dec 17; attested as certified on Dec 17. |
| New Hampshire | By hand | Unofficial | Dec 24, 11:32 PM | Saved by hand: its results spreadsheets (its site refuses automated clients), updated Dec 24 (a correction of 1,000 votes for Warmington). Waiting for evidence of certification. |
| New Jersey | Paused | Official | Dec 24, 12:43 PM | The Division of Elections' official lists for the Senate and House (certified Dec 2), with every county; the counties had been polled as a county bundle. |
| New Mexico | Paused | Official | Nov 24, 9:23 PM |  |
| New York | By hand | Unofficial | Nov 19, 12:15 AM | Saved by hand: the election-night page (PDF); fusion party lines added up per candidate. The State Board's certified results workbook (Dec 9) was saved on Dec 24; its reader is in the next release. |
| North Carolina | Paused | Official | Nov 30, 9:16 AM |  |
| North Dakota | Paused | Official | Nov 18, 3:03 PM |  |
| Ohio | By hand | Unofficial | Nov 11, 10:26 PM | Saved by hand: Ohio's download answers a request from the operator's own computer, but the server is refused by Cloudflare (checked Dec 2, 2026). |
| Oklahoma | By hand | Official | Nov 13, 6:24 PM |  |
| Oregon | Paused | Official | Dec 12, 5:48 PM | The certified abstract of votes, attested as certified on Dec 10. |
| Pennsylvania | By hand | Official | Dec 24, 11:44 PM | The Department of State's county results export, labeled Official; certified Dec 8. |
| Rhode Island | Paused | Official | Nov 24, 7:18 PM | Statewide and district totals only (reported by town). |
| South Carolina | Paused | Official | Nov 10, 5:26 PM |  |
| South Dakota | Paused | Official | Dec 23, 8:01 PM | Attested as certified on Nov 10. |
| Tennessee | By hand | Unofficial | Nov 19, 12:15 AM | Saved by hand: the Followed Races page (PDF). The certified results by precinct (Senate and House) were saved on Dec 24; their reader is in the next release. The General Assembly certifies the Governor's race in January, so it will stay pending. |
| Texas | Paused | Official | Dec 8, 5:00 PM |  |
| Utah | Paused | Official | Dec 7, 12:18 PM | Its feed marks the results official. |
| Vermont | Paused | Official | Nov 12, 11:25 AM |  |
| Virginia | Paused | Official | Dec 7, 1:32 PM | Its feed marks the results official. |
| Washington | Paused | Official | Nov 25, 3:17 AM |  |
| West Virginia | Polled | Unofficial | Dec 15, 5:02 PM | Reported certified on Dec 16; the snapshot has not been attested. |
| Wisconsin | Paused | Official | Dec 12, 7:08 PM | A county bundle: results are the counties' own reports; attested as certified on Nov 30. |
| Wyoming | By hand | Official | Nov 10, 4:37 PM |  |

## Limitations

- **Ten states are unofficial.** Six are saved by hand: Kentucky, Missouri, New York and Tennessee
  have their certified files saved, with readers in the next release; New Hampshire waits for
  evidence of certification and Ohio for its certified file. Of the polled ones, Iowa's feed never
  marks itself official; Indiana, Montana and West Virginia have not been certified in the pipeline.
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

- Louisiana's runoff races are shown as pending certification; the dashboard shows the live
  publication.
- Every unofficial state above stays unofficial until its certified results are imported
  ([certified results](certification.md)).
