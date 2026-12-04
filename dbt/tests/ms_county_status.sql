{{ config(tags=['unit_status']) }}
-- Mississippi: every county has a status, and it has the Senate race's three candidates
-- exactly when its report was accepted.
with results as (
    select release_id, county, count(*) as candidates
    from {{ ref('county_results') }} where contest_id = 'MS-US-SEN-2' group by release_id, county
)
select f.release_id, f.county
from (select * from {{ ref('unit_status') }} where state = 'MS') f
full outer join results r using (release_id, county)
where f.collection_status is null
   or (f.collection_status in ('current','stale') and coalesce(r.candidates,0) <> 3)
   or (f.collection_status in ('not_collected','unavailable') and coalesce(r.candidates,0) <> 0)
   or f.county_fips !~ '^28[0-9]{3}$'
