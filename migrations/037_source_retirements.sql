-- What retiring a replaced source's id needs (docs/architecture/adopting-history.md).
--
-- Retiring takes a source's row out of serving.current_publications: the source is no longer one
-- the system lists as live, and the nightly reproduction stops reporting it as not configured. Its
-- snapshots, publications and adopted history are all kept. ops.source_retirements records what
-- the live row was (its publication and when it was activated), so a retirement can be undone
-- exactly (`deploy retire-source --restore`).
BEGIN;

CREATE TABLE ops.source_retirements (
    retirement_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    old_source_id text NOT NULL,
    into_source_id text NOT NULL,
    publication_id uuid NOT NULL,
    activated_at timestamptz NOT NULL,
    retired_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    restored_at timestamptz,
    CHECK (old_source_id <> into_source_id),
    -- Deferrable like every key that names a source, so a later rename can re-key it.
    FOREIGN KEY (old_source_id, publication_id)
        REFERENCES serving.publications (source_id, publication_id) DEFERRABLE INITIALLY IMMEDIATE
);
-- A source has at most one open retirement.
CREATE UNIQUE INDEX source_retirements_open_idx
    ON ops.source_retirements (old_source_id) WHERE restored_at IS NULL;

COMMIT;
