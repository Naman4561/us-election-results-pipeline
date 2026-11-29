-- Collection health of each unit (county or election authority) of a state whose results come from
-- many independent reports, for any state: landing.unit_status (what a release loaded) and
-- serving.unit_status (what a publication shows; a live publication's rows are refreshed in place
-- when only the health changed). It replaces the Mississippi-only ms.county_feeds and
-- ms.county_feed_status (R-007), which only Mississippi could use.
--
-- The tables carry what the Mississippi tables did, so nothing changes in what the dashboard
-- shows; "county" names the unit (Mississippi's are counties). Every Mississippi row is copied
-- into them below, so one table holds every publication's unit status; ms.county_feeds and
-- ms.county_feed_status are left as they were and nothing writes them any more. Mississippi is
-- final (its publication does not change), so a release that predates this migration still finds
-- all of its rows where it looks.
BEGIN;

CREATE TABLE landing.unit_status (
    release_id bigint NOT NULL REFERENCES ops.processing_releases,
    source_line integer NOT NULL CHECK (source_line > 1),
    state text NOT NULL CHECK (state ~ '^[A-Z]{2}$'),
    county text NOT NULL CHECK (county <> ''),
    county_fips text NOT NULL CHECK (county_fips ~ '^([0-9]{5}|[0-9]{10})?$'),
    collection_status text NOT NULL
        CHECK (collection_status IN ('current', 'stale', 'unavailable', 'not_collected')),
    source_url text,
    raw_sha256 text,
    last_attempt_at timestamptz,
    last_success_at timestamptz,
    report_generated_at timestamptz,
    report_date text,
    precincts_reporting bigint CHECK (precincts_reporting >= 0),
    precincts_total bigint CHECK (precincts_total >= 0),
    absentee_scope text NOT NULL,
    affidavit_scope text NOT NULL,
    write_in_votes bigint CHECK (write_in_votes >= 0),
    write_in_label text,
    issue text,
    PRIMARY KEY (release_id, source_line),
    UNIQUE (release_id, county),
    CHECK ((precincts_reporting IS NULL) = (precincts_total IS NULL)),
    CHECK (precincts_reporting <= precincts_total),
    CHECK (last_success_at <= last_attempt_at),
    CHECK ((collection_status IN ('current', 'stale')
            AND raw_sha256 IS NOT NULL AND last_success_at IS NOT NULL)
        OR (collection_status IN ('unavailable', 'not_collected')
            AND raw_sha256 IS NULL AND last_success_at IS NULL)),
    CHECK (collection_status <> 'current' OR last_success_at = last_attempt_at)
);
CREATE UNIQUE INDEX unit_status_fips ON landing.unit_status (release_id, county_fips)
    WHERE county_fips <> '';

CREATE TABLE serving.unit_status (
    publication_id uuid NOT NULL,
    state text NOT NULL,
    county text NOT NULL CHECK (county <> ''),
    county_fips text NOT NULL CHECK (county_fips ~ '^([0-9]{5}|[0-9]{10})?$'),
    collection_status text NOT NULL
        CHECK (collection_status IN ('current', 'stale', 'unavailable', 'not_collected')),
    source_url text,
    raw_sha256 text,
    last_attempt_at timestamptz,
    last_success_at timestamptz,
    report_generated_at timestamptz,
    report_date text,
    precincts_reporting bigint CHECK (precincts_reporting >= 0),
    precincts_total bigint CHECK (precincts_total >= 0),
    absentee_scope text NOT NULL,
    affidavit_scope text NOT NULL,
    write_in_votes bigint CHECK (write_in_votes >= 0),
    write_in_label text,
    issue text,
    PRIMARY KEY (publication_id, county),
    FOREIGN KEY (publication_id, state) REFERENCES serving.publications (publication_id, state),
    CHECK ((precincts_reporting IS NULL) = (precincts_total IS NULL)),
    CHECK (precincts_reporting <= precincts_total),
    CHECK (last_success_at <= last_attempt_at),
    CHECK ((collection_status IN ('current', 'stale')
            AND raw_sha256 IS NOT NULL AND last_success_at IS NOT NULL)
        OR (collection_status IN ('unavailable', 'not_collected')
            AND raw_sha256 IS NULL AND last_success_at IS NULL)),
    CHECK (collection_status <> 'current' OR last_success_at = last_attempt_at)
);
CREATE UNIQUE INDEX serving_unit_status_fips ON serving.unit_status (publication_id, county_fips)
    WHERE county_fips <> '';

-- Mississippi's rows to date.
INSERT INTO landing.unit_status
    (release_id, source_line, state, county, county_fips, collection_status, source_url,
     raw_sha256, last_attempt_at, last_success_at, report_generated_at, report_date,
     precincts_reporting, precincts_total, absentee_scope, affidavit_scope, write_in_votes,
     write_in_label, issue)
SELECT release_id, source_line, 'MS', county, county_fips, collection_status, source_url,
       raw_sha256, last_attempt_at, last_success_at, report_generated_at, report_date,
       precincts_reporting, precincts_total, absentee_scope, affidavit_scope, write_in_votes,
       write_in_label, issue
FROM ms.county_feeds;

INSERT INTO serving.unit_status
    (publication_id, state, county, county_fips, collection_status, source_url, raw_sha256,
     last_attempt_at, last_success_at, report_generated_at, report_date, precincts_reporting,
     precincts_total, absentee_scope, affidavit_scope, write_in_votes, write_in_label, issue)
SELECT f.publication_id, p.state, f.county, f.county_fips, f.collection_status, f.source_url,
       f.raw_sha256, f.last_attempt_at, f.last_success_at, f.report_generated_at, f.report_date,
       f.precincts_reporting, f.precincts_total, f.absentee_scope, f.affidavit_scope,
       f.write_in_votes, f.write_in_label, f.issue
FROM ms.county_feed_status f
JOIN serving.publications p USING (publication_id);

GRANT SELECT ON serving.unit_status TO election_dashboard;
COMMIT;
