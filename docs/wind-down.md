# Winding the server down

When the election work is over and the server is to be stopped, keep what the system cannot
recreate, and check the copy before the server is gone. Nothing here is urgent: the system keeps
backing itself up every six hours ([backups](backups.md)). This is the order to do it in.

## What to keep

A backup is a **bundle** and the **packs** it names ([backups](backups.md)). Keep all of it:

| Keep | Where | Why |
|---|---|---|
| The bundle of the final backup | `s3://BUCKET/PREFIX/rolling/BACKUP_ID/` | the database dump, the deployment catalog, the code of the current and previous releases, the manifest |
| Every pack | `s3://BUCKET/PREFIX/objects/packs/` | the raw snapshots, fetch metadata, parsed output, run reports and publication artifacts |

The bundle alone cannot restore the data: it names the packs. The packs are never expired. The rolling
bundles are: only the newest few are kept (`BACKUP_S3_KEEP_LATEST`, 5), and older ones are tagged and
deleted by the bucket's lifecycle rule after 3 days. Copy the final bundle out before that matters.

What a rebuild needs, if the database dump is ever lost, is the three things that are not in the
database: the **raw snapshots**, the **fetch metadata** and the **deployment catalog**. Replaying the
snapshots through the code rebuilds the results (see "If the dump is lost" below).

## In order

1. **Stop collection.** `sudo systemctl stop election-worker.timer`, then let a cycle that is running
   finish (`systemctl is-active election-worker.service`). Certified states and manual sources are
   left as they are: they are not collected.
2. **Take a final backup** after the last change: `sudo systemctl start election-backup.service` and
   wait for it. `latest-backup.json` in the backups directory says `"outcome": "uploaded"` and names
   `backup_id`. If nothing changed in a day the run may skip (`latest-backup-unchanged.json`): the
   last upload is then the final backup, and still valid.
3. **Check it restores.** `production_recovery.py check-restore --backup-id ID` (as root, from the
   current release) restores it into a temporary database, compares every table's row count and hash
   with the backup, verifies every raw archive and the database roles, and removes the temporary
   database. It must say `"outcome": "passed"`. It is slow (expect the better part
   of an hour on the production host) and needs roughly 10 GB of free disk while it runs.
4. **Make a full copy that does not depend on this server or account.**
   `production_recovery.py fetch --backup-id ID --destination DIR` downloads the bundle and every
   pack it names and rebuilds the data directory under `DIR`. It needs space for the whole data
   directory and the dump (roughly 20 GB of data in early December 2026), so run it where there is room, not on
   a nearly full host; it needs the backup AWS profile (`backup.env`). Check the copy: the manifest
   lists a hash for every file, and `fetch` verifies each raw archive as it unpacks it.
5. **Keep the copy** somewhere durable (two places if you can). Do not put the production environment
   file, the backup environment file or any AWS credential in it: they are secrets and are not part
   of a backup. Check what the bundle holds before you share it; it contains the database dump.
6. **Shut it down.** Stop and disable the timers (`election-worker`, `election-backup`,
   `election-monitor`, `election-reproduce`), then the dashboard containers, the Compose project
   (database and Caddy), and last the host. Leave the S3 bucket as it is until the copy in step 4 is
   checked, and do not enable a lifecycle rule that deletes the packs.

## If the dump is lost

The database can be rebuilt from the raw snapshots, the fetch metadata and the catalog, at roughly half
a minute per publication on a 2-CPU host (an estimate: it depends on the host and on what else is
running): the current state of every source in under an hour, the history that changed votes in
several hours, every published snapshot in a day or more. There is no
single command for it yet; the pieces are the per-snapshot replay `deploy adopt-history` uses and the
nightly reproduction. What it cannot recover: the status history of older publications and the
operator log (certifications' attestations, renames, adoptions), publication IDs (new ones are made),
the snapshots in a format no current reader understands (Texas's `results.html` pages and
Mississippi's early archives), and any number a parser has changed since it was published. Prefer the
dump: restore it with `check-restore`'s procedure and keep rebuilding for when it is gone.
