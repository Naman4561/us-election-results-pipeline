"""Write ``tests/fixtures/eras/IL/county-bundle.zip``: an election-night bundle of Illinois.

Production keeps each county report beside its bundle (version 3), so a stored bundle does not
stand alone. This one is built the way the worker builds one, by the county-bundle collector under
the county contract (``il-units-county.json``), from the real Clarity and Chicago files of
``tests/fixtures/illinois`` (the six Clarity authorities and Chicago's eleven race files), with
every report inline (version 2). Its collection time is the day it is built, so a rebuild is not
byte-identical; the stored archive is what the era tests use.

    PYTHONPATH=src python tests/make_il_era_fixture.py
"""

import hashlib
from pathlib import Path

from test_il_county_bundle import BundleTests

OUTPUT = Path(__file__).parent / "fixtures" / "eras" / "IL" / "county-bundle.zip"


def main():
    case = BundleTests("test_the_unit_status_has_a_row_for_each_of_the_102_counties")
    case.setUp()
    try:
        path = case.dir / "bundle.zip"
        case.collect(case.site(), path)
        data = path.read_bytes()
    finally:
        case.doCleanups()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_bytes(data)
    print(OUTPUT, len(data), "bytes, sha256", hashlib.sha256(data).hexdigest())


if __name__ == "__main__":
    main()
