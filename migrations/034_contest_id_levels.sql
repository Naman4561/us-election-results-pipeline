-- Contest ids carry their level and office, and a Senate seat its class
-- (docs/architecture/contest-ids.md): FL-US-SEN-3, AK-US-HOU-00, FL-ST-GOV, LA-US-HOU-05-R.
--
-- The two tables that check the shape of an id accept both forms. Rows loaded before this
-- migration keep the ids they were loaded under (XX-SEN, XX-GOV, XX-AL, XX-NN, with -S or -R),
-- since a release's rows are never rewritten; a release built after it loads the new form, and
-- republishing a source from its raw snapshots replaces what it serves.
BEGIN;

ALTER TABLE landing.results DROP CONSTRAINT results_contest_id_check;
ALTER TABLE landing.results
    ADD CONSTRAINT results_contest_id_check
    CHECK (
        contest_id ~ '^[A-Z]{2}-(SEN|GOV|AL|[0-9]{2})(-[A-Z0-9]{1,4})?$'
        OR contest_id ~ '^[A-Z]{2}-(US-SEN-[123]|ST-GOV|US-HOU-[0-9]{2})(-S)?(-R)?$'
    );

ALTER TABLE landing.rcv_rounds DROP CONSTRAINT rcv_rounds_contest_id_check;
ALTER TABLE landing.rcv_rounds
    ADD CONSTRAINT rcv_rounds_contest_id_check
    CHECK (
        contest_id ~ '^[A-Z]{2}-(SEN|GOV|AL|[0-9]{2})(-[A-Z0-9]{1,4})?$'
        OR contest_id ~ '^[A-Z]{2}-(US-SEN-[123]|ST-GOV|US-HOU-[0-9]{2})(-S)?(-R)?$'
    );

COMMIT;
