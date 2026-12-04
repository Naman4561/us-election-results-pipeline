"""Nebraska statewide media CSV; explicitly normalize its empty trailing field."""

import csv
import io
import re
import zipfile

from election_pipeline import parse_report
from election_pipeline.parsers import eras
from election_pipeline.parsers.readers import integer
from election_pipeline.parsers.results import finish
from election_pipeline.parsers.scope import verify_rows
from election_pipeline.parsers.status import results_status

HEADER = (
    "RaceID,RaceName,PartyCode,AreaType,AreaNum,OfficeSeqNo,BallotOrder,CandidateID,"
    "CandidateName,CurrentDateTime,VoteFor,CandidateVotes,CandidatePercentage,PrecinctsReporting"
).split(",")
RACES = {
    "For United States Senator - 6 Year Term": "NE-US-SEN-2",
    "For Governor and Lt. Governor": "NE-ST-GOV",
}
LABEL = "{} Results General Election November 3, 2026"
HOUSE_TITLE = "For Representative in Congress - 2 Year Term"


def before_house(archive_path):
    """A results file with no congressional race in it (the feed held the statewide races only)."""
    with zipfile.ZipFile(archive_path) as archive:
        if "results.csv" not in archive.namelist():
            return False
        return HOUSE_TITLE not in archive.read("results.csv").decode("utf-8-sig", "replace")


# The feed as it was before the House districts were in it; used to adopt history only (it lacks
# contests), see parsers/eras.py.
ERAS = (
    eras.Era(
        "before-house",
        before_house,
        lambda source: source,
        absent=frozenset({"NE-US-HOU-01", "NE-US-HOU-02", "NE-US-HOU-03"}),
    ),
)


def parse(archive_path, source, settings, output, stats, reference=None):
    from election_pipeline.states import state_adapter

    if source.format != "bundle" or source.election_date != "2026-11-03":
        raise ValueError("Unsupported Nebraska source/election")
    rows, races = [], {}
    wanted = state_adapter("NE").races
    with zipfile.ZipFile(archive_path) as archive:
        index = archive.read("election.html").decode("utf-8-sig")
        if "General Election November 3, 2026" not in re.sub(r"<[^>]*>", "", index):
            raise ValueError("Nebraska index belongs to another election")
        official = results_status(re.sub(r"<[^>]*>", " ", index), LABEL, "Nebraska")
        reader = csv.reader(
            io.StringIO(archive.read(source.primary_filename).decode("utf-8-sig")), strict=True
        )
        if next(reader, []) != HEADER:
            raise ValueError("Unexpected Nebraska CSV header")
        for line, values in enumerate(reader, 2):
            if len(values) == len(HEADER) + 1 and values[-1] == "":
                values.pop()
            if len(values) != len(HEADER) or line > settings.max_csv_rows + 1:
                raise ValueError("Unexpected Nebraska field count/row limit")
            raw = dict(zip(HEADER, (v.strip() for v in values)))
            title = " ".join(raw["RaceName"].split())
            race = RACES.get(title)
            if title == HOUSE_TITLE:
                match = re.fullmatch(r"District (0[1-3])", raw["AreaNum"])
                if raw["AreaType"] != "CG" or not match:
                    raise ValueError("Unexpected Nebraska congressional geography")
                race = "NE-US-HOU-" + match[1]
            if race not in wanted:
                continue
            if (
                race in ("NE-US-SEN-2", "NE-ST-GOV") and (raw["AreaType"] != "SW" or raw["AreaNum"])
            ) or raw["VoteFor"] != "1":
                raise ValueError("Nebraska result is not a single-choice statewide total")
            if race in races and races[race] != raw["RaceID"]:
                raise ValueError("Duplicate Nebraska contest identity")
            races[race] = raw["RaceID"]
            integer(raw["RaceID"], "race ID")
            integer(raw["CandidateID"], "candidate ID")
            match = re.fullmatch(r'="([0-9]+)/([0-9]+)"', raw["PrecinctsReporting"])
            if not match:
                raise ValueError("Unexpected Nebraska precinct expression")
            reporting, precincts = map(int, match.groups())
            if reporting > precincts:
                raise ValueError("Nebraska reporting precincts exceed total")
            rows.append(
                dict(
                    unit_type="state",
                    county="",
                    contest_id=race,
                    source_contest_id=raw["RaceID"],
                    source_candidate_id=raw["CandidateID"],
                    choice=" ".join(raw["CandidateName"].split()),
                    choice_party=raw["PartyCode"],
                    total_votes=integer(raw["CandidateVotes"], "NE votes"),
                    precincts_reporting=reporting,
                    precincts_total=precincts,
                )
            )
    verify_rows("NE", rows)
    finish(rows, source, settings, output, stats, reference=reference)
    stats.update(**parse_report.fields(official))
