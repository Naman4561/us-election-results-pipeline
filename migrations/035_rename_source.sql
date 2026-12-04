-- What renaming a source with its history needs (docs/architecture/renaming-a-source.md).
--
-- ops.source_renames records each rename (the id it left, the id it took, when). A restore of a
-- backup made before a rename brings back the old id, and an id that a rename freed may be used
-- again only once a backup has been made since (deployment/rename.py checks both).
--
-- The foreign keys that tie a source's snapshots, fetch attempts and publications to its id
-- are made deferrable (checked at commit, not at each statement), so one transaction can re-key
-- the parent and all of its children, which no sequence of single statements can do. Nothing
-- else about them changes: outside such a transaction they are checked immediately, as before.
BEGIN;

CREATE TABLE ops.source_renames (
    old_source_id text NOT NULL,
    new_source_id text NOT NULL,
    renamed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (old_source_id, renamed_at),
    CHECK (old_source_id <> new_source_id)
);
CREATE INDEX source_renames_new_idx ON ops.source_renames (new_source_id);

DO $$
DECLARE
    found record;
BEGIN
    FOR found IN
        SELECT k.conrelid::regclass AS relation, k.conname
        FROM pg_constraint k
        WHERE k.contype = 'f'
          AND NOT k.condeferrable
          AND k.conrelid::regclass::text ~ '^(ops|serving)\.'
          AND EXISTS (
              SELECT 1 FROM pg_attribute a
              WHERE a.attrelid = k.conrelid AND a.attnum = ANY (k.conkey)
                AND a.attname = 'source_id')
    LOOP
        EXECUTE format(
            'ALTER TABLE %s ALTER CONSTRAINT %I DEFERRABLE INITIALLY IMMEDIATE',
            found.relation, found.conname);
    END LOOP;
END $$;

COMMIT;
