select f.*, r.source_id, r.election_date
from {{ source('landing', 'unit_status') }} f
join {{ ref('stg_releases') }} r using (release_id)
