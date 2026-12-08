# Rehearsing a data move on a restored copy

`rename-source` and `adopt-history` change a lot at once, so they are tried first on a copy of
production: the newest backup in a scratch database beside the live one, with the write-once files
(`raw`, `metadata`, `parsed`, `publications`) hard-linked and the rest copied. Code:
`commands/rehearse.py` and `scripts/rehearse_release.sh`; guards tested in `tests/test_rehearse.py`.

Production is only read. The scratch config, database (`election_rehearsal_REV12`) and image live
under `/srv/election-pipeline/rehearsal/REV12/`; `check_scratch` refuses anything that is
production's. Shared files are safe because the pipeline replaces a file by renaming a temporary one
over it; `cleanup` removes only the links.

## Steps (root, on the host; the revision must be pushed)

1. `rehearse_release.sh prepare REVISION BACKUP_ID`: clone, build the image, restore the backup,
   migrate it, link and copy the data. Needs free disk and no backup running.
2. `rehearse.py run --revision REVISION [--apply] [--states ...] [--limit N]`: dry run or adopt.
3. `rehearse.py refresh --revision REVISION --code NEWREV`: try newer code on the same copy.
4. `rehearse.py cleanup --revision REVISION`, then `rehearse_release.sh remove REVISION`.

**A read-only sweep** needs no restore: `rehearse_release.sh stage REVISION`, then
`rehearse.py sweep --revision REVISION` parses every old snapshot of the four states with the current
parser (earlier-snapshot mode), writes nothing, and reports how many parse, fail and why. It finds
unreadable snapshots before an adoption.

Jobs share the host's Postgres, Docker and CPUs with the live worker, so timings are what a window
with the worker running would see. Use low priority and watch the load.
