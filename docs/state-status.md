# State status

Where each state's 2026 general election results stand. This is a **snapshot, written by hand from the
deployment catalog (`deploy status`) and the database**, as of **about 12:50 AM EST on December 5,
2026**; the catalog and the dashboard are the authority and move on their own. [States](states.md)
describes each source.

| Column | Meaning |
| --- | --- |
| **Collection** | **Polled**: the worker collects it on its cycle. **Paused**: collection is stopped (`deploy pause`); the last publication stays public, which is how a certified state is left. **By hand**: an operator saves the state's page or export and imports it ([manual results](manual-results.md)). |
| **Status** | **Official**: the state certified its results and we publish them as official. **Unofficial**: not certified, or certified and not yet published as official. |
| **Newest data** | When the newest snapshot behind the live results was first collected, in Eastern time. A state's file can change without its votes changing, so this is not the time of the last vote change. |

26 of the 50 states are published as official; the other 24 are unofficial.

| State | Collection | Status | Newest data (EST) | Notes |
| --- | --- | --- | --- | --- |
| Alabama | Polled | Unofficial | Dec 4, 1:46 PM |  |
| Alaska | Paused | Official | Nov 24, 8:07 PM | Results by State House district (overseas ballots are statewide only). |
| Arizona | Paused | Official | Dec 2, 10:49 PM | Collected over HTTP since Dec 3, now paused. |
| Arkansas | Paused | Official | Nov 19, 11:47 AM |  |
| California | Polled | Unofficial | Dec 3, 8:48 PM |  |
| Colorado | Polled | Unofficial | Dec 2, 1:18 PM |  |
| Connecticut | Paused | Official | Dec 2, 8:47 AM | Results by town; fusion party lines added up per candidate. |
| Delaware | Paused | Official | Nov 10, 2:30 PM |  |
| Florida | Paused | Official | Nov 17, 11:15 AM |  |
| Georgia | Paused | Official | Nov 21, 9:47 PM |  |
| Hawaii | Paused | Official | Nov 11, 1:38 AM |  |
| Idaho | Paused | Official | Nov 16, 3:47 PM |  |
| Illinois | Polled | Unofficial | Dec 4, 2:47 PM | A county bundle: some counties are polled, the rest are saved reports. 92 of 102 counties had results on Dec 4; Alexander, Edwards, Ford, Henderson, Knox, Massac, Piatt, Pope, Saline and Wabash were still missing. |
| Indiana | Polled | Unofficial | Dec 3, 4:16 PM |  |
| Iowa | Polled | Unofficial | Nov 30, 5:30 PM |  |
| Kansas | By hand | Official | Nov 17, 10:52 AM |  |
| Kentucky | By hand | Unofficial | Nov 20, 10:54 AM | Saved by hand: its live feed and data files refuse automated clients. Waiting for certified results. |
| Louisiana | Polled | Official | Dec 4, 6:01 AM | Official for November; polled again for the December 12 runoff (House districts 5 and 6). |
| Maine | By hand | Official | Nov 23, 3:48 PM |  |
| Maryland | Paused | Official | Dec 3, 10:46 AM |  |
| Massachusetts | Paused | Official | Nov 22, 10:52 PM |  |
| Michigan | By hand | Official | Nov 25, 12:28 PM |  |
| Minnesota | Polled | Unofficial | Nov 19, 3:49 PM | Unofficial; no certification published yet. |
| Mississippi | Paused | Official | Nov 18, 11:32 PM | Official, final: all 82 counties imported from their certified Official Recapitulations. |
| Missouri | By hand | Unofficial | Nov 19, 12:00 AM | Saved by hand: the Secretary of State's All Results page (PDF). Statewide and congressional district totals only; no Senate race in 2026. Waiting for certified results. |
| Montana | Polled | Unofficial | Dec 4, 1:46 PM |  |
| Nebraska | Paused | Official | Dec 2, 8:00 AM |  |
| Nevada | By hand | Unofficial | Nov 19, 5:11 PM | Saved by hand: its results app's data files. Waiting for certified results. |
| New Hampshire | By hand | Unofficial | Nov 19, 4:02 PM | Saved by hand: its results spreadsheets (its site refuses automated clients). Waiting for certified results. |
| New Jersey | Polled | Unofficial | Dec 4, 2:46 PM | A county bundle: all 21 counties are polled. |
| New Mexico | Paused | Official | Nov 24, 9:23 PM |  |
| New York | By hand | Unofficial | Nov 19, 12:15 AM | Saved by hand: the election-night page (PDF); fusion party lines added up per candidate. Waiting for certified results. |
| North Carolina | Paused | Official | Nov 30, 9:16 AM |  |
| North Dakota | Paused | Official | Nov 18, 3:03 PM |  |
| Ohio | By hand | Unofficial | Nov 11, 10:26 PM | Saved by hand: Ohio's download answers a request from the operator's own computer, but the server is refused by Cloudflare (checked Dec 2, 2026). |
| Oklahoma | By hand | Official | Nov 13, 6:24 PM |  |
| Oregon | Polled | Unofficial | Dec 4, 2:46 PM |  |
| Pennsylvania | By hand | Unofficial | Nov 19, 12:33 PM | Saved by hand: the Department of State's county results export (its site refuses automated clients). Waiting for certified results. |
| Rhode Island | Paused | Official | Nov 24, 7:18 PM | Statewide and district totals only (reported by town). |
| South Carolina | Paused | Official | Nov 10, 5:26 PM |  |
| South Dakota | Polled | Unofficial | Dec 4, 2:41 PM |  |
| Tennessee | By hand | Unofficial | Nov 19, 12:15 AM | Saved by hand: the Followed Races page (PDF). Waiting for certified results. |
| Texas | Polled | Unofficial | Nov 4, 5:50 PM |  |
| Utah | Polled | Unofficial | Nov 30, 5:04 PM |  |
| Vermont | Paused | Official | Nov 12, 11:25 AM |  |
| Virginia | Polled | Unofficial | Nov 25, 10:15 AM |  |
| Washington | Paused | Official | Nov 25, 3:17 AM |  |
| West Virginia | Polled | Unofficial | Nov 18, 12:16 PM |  |
| Wisconsin | Polled | Unofficial | Dec 4, 2:48 PM | A county bundle: 12 of its 72 counties are polled, the others are saved reports. |
| Wyoming | By hand | Official | Nov 10, 4:37 PM |  |
