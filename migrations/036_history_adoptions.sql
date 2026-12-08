-- What adopting a retired source's history needs (docs/architecture/adopting-history.md).
--
-- A source an `_all` source replaced keeps its snapshots and publications under its old id. Adopting
-- it re-reads each of those snapshots with the current parser and publishes the result under the
-- current id as a historical publication: it is in serving.publications and never in
-- serving.current_publications, so the dashboard cannot show it (publication.promote, historical).
--
-- ops.history_adoptions says, for each adopted snapshot, where it came from, what was published
-- from it, and which contests of the current definition it does not hold (absent_contests): a
-- contest the old files never carried (Minnesota's governor) is "not tracked at this time", which
-- is not the same as a contest that was tracked and came out empty.
BEGIN;

CREATE TABLE ops.history_adoptions (
    adoption_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    old_source_id text NOT NULL,
    old_snapshot_id bigint NOT NULL,
    old_publication_id uuid,
    new_source_id text NOT NULL,
    snapshot_id bigint NOT NULL,
    publication_id uuid NOT NULL,
    status text NOT NULL CHECK (status IN ('test', 'unofficial', 'official')),
    parser_code_sha256 text,
    absent_contests text[] NOT NULL DEFAULT '{}',
    adopted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (old_source_id <> new_source_id),
    UNIQUE (old_source_id, old_snapshot_id, new_source_id),
    -- Deferrable like every key that names a source, so a later rename can re-key it.
    FOREIGN KEY (new_source_id, snapshot_id)
        REFERENCES ops.snapshots (source_id, snapshot_id) DEFERRABLE INITIALLY IMMEDIATE,
    FOREIGN KEY (new_source_id, publication_id)
        REFERENCES serving.publications (source_id, publication_id) DEFERRABLE INITIALLY IMMEDIATE
);
CREATE INDEX history_adoptions_new_idx ON ops.history_adoptions (new_source_id, adopted_at);

COMMIT;
