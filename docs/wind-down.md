# Winding the server down

Nothing here is urgent; backups run on their own ([backups](backups.md)). When the server is to be
stopped, keep what cannot be recreated and check the copy first.

## What to keep

A backup is a **bundle** (database dump, catalog, rewritten files, manifest; in `rolling/`) and the
**packs** it names (raw snapshots, fetch metadata, parsed output, publications; in `objects/packs/`).
Keep both: the bundle cannot restore the data without the packs. Packs never expire; rolling bundles
beyond the newest few do.

## In order

1. **Stop collection:** stop `election-worker.timer`; let a running cycle finish.
2. **Take a final backup:** `systemctl start election-backup.service`. `latest-backup.json` should
   say `uploaded`. If a backup is skipped as unchanged, the last upload is the final one.
3. **Check it restores:** `production_recovery.py check-restore --backup-id ID` must say `passed`.
   It is slow and needs several GB of free disk while it runs.
4. **Make a full copy** off this server and account: `production_recovery.py fetch --backup-id ID
   --destination DIR` downloads the bundle and every pack and verifies the files. It needs room for
   the whole data directory (tens of GB), so run it where there is space, with the backup AWS profile.
5. **Keep the copy** somewhere durable, twice if possible. The environment files and AWS credentials
   are secrets and not part of a backup; do not add them. The bundle contains the database dump.
6. **Shut down:** disable the timers, then the dashboards and Compose project, then the host. Leave
   the S3 bucket until the copy is checked, and do not add a lifecycle rule that deletes packs.

## If the dump is lost

Results can be rebuilt by replaying the raw snapshots through the code (the adoption tooling does
this per snapshot), given the raw snapshots, the fetch metadata and the catalog: the current state of
every source quickly, the vote-changing history in hours, every snapshot in a day or more (estimates;
they depend on the host). There is no single command yet. It cannot recover older publications'
status history, the operator log (attestations, renames, adoptions), publication IDs, snapshots in
formats no reader understands (Texas's early pages, Mississippi's first collection), or numbers a
parser has changed since. Prefer the dump.
