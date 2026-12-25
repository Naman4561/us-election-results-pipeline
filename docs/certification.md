# Certified results

How a state's certified results are published as official. Commands run as root from the release's venv (see [deployment](deployment.md)).

## Where the feed marks results official

The parser records it and the monitor shows a reminder:

| States | What marks them official |
| --- | --- |
| Georgia, Washington, Idaho, Virginia, Utah | Enhanced Voting's `isOfficialResults` |
| Colorado, Iowa, West Virginia, South Carolina | Clarity's final-upload flag (`chkisfinalupload`), which Colorado, Iowa and West Virginia never set, though their results pages read "Official"; they were certified by approving the snapshot ([below](#operator-attested-certification)) |
| South Dakota, New Mexico, Nebraska, Oregon, Maryland, Alaska | The results page's own "Unofficial" label reading "Official" |
| Texas | The feed offering its official canvass report (`OfficialCanvassReport`) |

A page whose label reads neither "Unofficial" nor "Official" (for example "Certified"), or pages that
disagree, are refused: the monitor reports the failed parse, the last publication stays up, and the
new wording is added once checked. South Dakota's and New Mexico's county workbooks must carry the
same label as the page. Check the totals against the state's certified results, then:

```bash
deploy certify --source ga_2026_general
```

It pauses the source, publishes its current snapshot as `official` (refused unless the snapshot is
marked official) and leaves it paused for good; the dashboard labels it "Official results". A
refused certification restores the pause as it was.

## Operator-attested certification

Where the feed has no official marker (North Carolina, Minnesota, Hawaii, Florida), the operator
attests to the state's certification. The attestation is recorded with the publication
(`serving.publications.attestation`): who attests, the state's certification date and its notice or
file.

**Approve the published snapshot** when the state certifies the numbers its feed already shows.
Compare the public dashboard with the certified results, then approve the snapshot it shows by its
raw SHA-256 (the `raw_sha256` of the source's latest run report); any other snapshot is refused.

```bash
deploy certify --source nc_2026_general_all --approve-snapshot RAW_SHA256 \
    --certified-on 2026-11-24 --attested-by "NAME" --evidence-url https://www.ncsbe.gov/...
```

**Import the certified file** when the state publishes its certified results apart from its feed.
Place it under the data inbox ([manual results](manual-results.md)) and name its format. A state's own
certified format is read by its parser (`CERTIFIED` in its module); `certified-results.csv`, the
default, is the operator's transcription of a certificate published only as a document
(`parsers/certified.py`), checked against the state's races, roster and counties.

```bash
deploy certify --source ky_2026_general --certified-file INBOX_FILE \
    --certified-name certified-results.csv --sha256 HASH --downloaded-at UTC_TIME \
    --certified-on 2026-11-23 --attested-by "NAME" --evidence-url https://elect.ky.gov/...
```

Where the state certifies by labeling its own results file official, in a format we already read
(Oklahoma's county export, Ohio's XML), import it as `certified-official-<primary_filename>`; it
passes the feed's payload checks and is read by the state's parser. A manual source does this through
`manual import`, which certifies too ([manual results](manual-results.md#certification));
`deploy certify` takes polled sources only. The file joins the raw archive as a snapshot holding only
it; releases check an official source's newest collected snapshot as unofficial.

## A race the state has not certified

A recount holding back one district does not have to keep the whole state unofficial. Either
attested mode takes `--pending-contest CONTEST` (once per race) and `--pending-note TEXT`; the
contests must be the state's own. The dashboard then reads "Official results as certified by the
state on DATE, except MN-US-HOU-01 (NOTE), which is not certified yet and may change". A feed-marked
certification takes no pending races. Once the state certifies them: `deploy resume --source ...`,
wait for a collection, then `deploy certify` again without the pending races.

```bash
deploy certify --source mn_2026_general_all --approve-snapshot RAW_SHA256 \
    --certified-on 2026-11-19 --attested-by "NAME" --evidence-url https://www.sos.mn.gov/... \
    --pending-contest MN-US-HOU-01 --pending-note "recount ends Dec 8"
```

## A feed that holds races back itself

Louisiana's portal keeps the December 12 runoff as an election of its own, so a bundle that holds
both reports `pending_contests` (the runoff's races) while the runoff's flag is unset, and the
publication carries them as a `source_feed` record (nothing attested). It is worked out on every
collection, so the runoff drops out of the list on the first collection after the state certifies it,
with no command. Louisiana's entry was official and paused after the November certification; it was
resumed for the runoff bundle (`deploy resume --source la_2026_general`, then a release naming it
`--moved-source`), and the next collection published the runoff races, pending, beside the certified
November ones.

Manual sources and Mississippi's reviewed counties have their own procedures:
[manual results](manual-results.md) and [Mississippi collection](mississippi-collection.md).
