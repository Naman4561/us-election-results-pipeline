# Adding and managing sources in production

How a state's source goes live, and how it is paused, resumed or changed afterwards. Commands run as root from the release's venv (see [deployment](deployment.md)).

## Adding a state in production

The state's definition (`config/elections/<id>/states/<CODE>.toml`) ships in the release and its
source starts disabled and private. One command makes it public, checking it first:

```bash
deploy go-live --source xx_2026_general        # an HTTP source: register through activate
deploy go-live --source xx_2026_general --manual-file INBOX_FILE --sha256 HASH \
    --downloaded-at UTC_TIME [--generated-at TIME] [--final]   # a manual source's first file
deploy go-live --source xx_2026_general --stop-before-activation   # stop at a checked candidate
```

It runs the steps below in order and stops at the first that fails; the gates are code. A backup
holding the publication is started and the restore check it triggers is waited for; the private
dashboard must serve every race the catalog expects; `activate` then requires a passed restore check
from the last 24 hours that verified this publication, the candidate serving it, and the public site
passing its check (or the switch is undone). Each step looks at the catalog and skips what is done, so
after a failure you fix the cause and run the same command again. `golive-<source>.json` in the control
state directory records each step. `--stop-before-activation` leaves the checked candidate for you to
compare with the state's own site; a second run activates it.

```bash
deploy register --source xx_2026_general       # a state new since cutover: add it, disabled
deploy prepare --source xx_2026_general        # collect, parse, load, dbt; no publish
deploy promote --source xx_2026_general        # first publication, still private
sudo systemctl start election-backup.service   # the uploaded backup the check restores
sudo "$R/.venv/bin/python" "$R/scripts/production_recovery.py" check-restore --backup-id <backup_id>
deploy start-dashboard --source xx_2026_general  # private candidate on a local port
deploy activate --candidate <id> --restore-report <recovery_checks/....json>
```

Each successful backup starts `election-check-restore.service`, which runs a check only when a promoted,
not-yet-public state is in that backup and no passed check has verified it. Caddy is switched with a
journal and the switch is undone if the public check fails (`deploy recover-handoff` finishes an
interrupted one). To withdraw a state, `deploy rollback-dashboard` restores the previous dashboard
and flags; `deploy disable --source` stops collecting a private source; `deploy discard-dashboard
--name` removes an unused candidate. Only the active and previous dashboards stay running.

## Pause, resume, final

`deploy pause --source` stops collecting a source while its last publication stays public (a site
that is down, or a certified state); `deploy resume --source` starts it again. The monitor shows a
paused source as a reminder. `deploy final --source` marks a paused source's results final until the
state certifies them. For a manual source, `manual final --source` does this.

## Changing how a source is acquired

- `deploy set-acquisition --source` moves a catalog entry to the mode the election definition
  declares. To `http` the entry must be enabled and is left **paused**, so nothing is collected
  until `deploy resume`; to `manual` it must be paused or disabled. It edits nothing else.
- `deploy edit-catalog --plan FILE [--apply]` is the general editor: a JSON list of `set`, `unset`,
  `add`, `remove` and `rename` operations on sources. Without `--apply` it prints each entry before
  and after (and `drift` where acquisition differs from the definition); with it, the plan is checked
  again under the catalog's lock and written only if the whole catalog still validates. It changes
  only `acquisition`, `paused`, `final` and the manual freshness keys. `remove` and `rename` are
  refused for a source that has ever published, since its id keys the stored data: use
  [`deploy rename-source`](architecture/renaming-a-source.md) to rename it with its history, or
  [`deploy adopt-history`](architecture/adopting-history.md) to keep the history of a source that was
  replaced.
- `deploy convert-import --source` moves a source whose counties were imported by hand as one zip
  (Wisconsin, Illinois) to its county bundle once it is paused and HTTP: the first bundle is built
  offline from the zip with every county, and nothing is published until the next run parses it.
  `deploy import-county --source XX --county KEY --file F --review-json R` (or `--part ROLE=PATH` per
  file) saves a county's report into any county-bundle state.

The cutover recipe for a county-bundle state (New Jersey, Wisconsin, Illinois): release,
`set-acquisition` (left paused), `convert-import` where the source was a zip, then `resume`. If the
first collection fails validation because some counties were saved by hand and are not in the bundle
yet, import them with `import-county` and the next cycle publishes. A county publishes only when every
authority in it is in. Counties that have no results yet are listed in [state status](state-status.md); they wait for
`import-county` with a receipt and a signed review.
