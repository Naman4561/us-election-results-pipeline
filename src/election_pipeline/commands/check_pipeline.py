"""Run the suite in a newly created disposable PostgreSQL database, or (with
--without-database) the tests that need none."""

import argparse
import os
import sys
import unittest
import uuid

from psycopg import sql

from election_pipeline.database import connect, connection_settings
from election_pipeline.paths import repo_root


def shard(text):
    index, _, count = text.partition("/")
    if not (index.isdigit() and count.isdigit() and 1 <= int(index) <= int(count)):
        raise argparse.ArgumentTypeError("shard must be I/N with 1 <= I <= N")
    return int(index), int(count)


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


# Seconds, roughly, of the classes whose few tests dominate a run; any other class counts half a
# second a test. Only how evenly the parts finish depends on these, never which tests run.
WEIGHTS = {"test_every_source.EverySourceTests": 100, "test_multistate.MultiStateTests": 40}


# The database classes, in seconds, as the three postgres jobs timed them on GitHub's runners
# (the "Slowest test durations" each prints; a local run weighs the heavy classes quite
# differently). The classes generated for each source take about five seconds each, which is what
# any class not listed here counts, so a new source needs no entry.
DATABASE_WEIGHTS = {
    "test_publication.PublicationDatabaseTests": 45,
    "test_workflow.IntegratedWorkflowTests": 20,
    "test_mississippi.MississippiDatabaseTests": 15,
    "test_reproduction.ReproductionTests": 14,
    "test_certified.AttestedPublicationDatabaseTests": 14,
    "test_reproduction.CrossCheckTests": 7,
    "test_multistate.MultiStateDatabaseTests": 7,
    "test_full_races.FullRaceDatabaseTests": 6,
    "test_manual.ManualDatabaseTests": 5,
    "test_alaska.AlaskaDatabaseTests": 5,
    "test_database.DatabaseTests": 2,
    "test_recovery.InventoryDatabaseTests": 1,
    "test_unit_status.UnitStatusTests": 1,
}


def balanced(classes, part, weigh=None):
    """The classes of part I of N, heaviest first into the lightest part so far."""
    index, count = part
    weigh = weigh or weight
    loads = [0.0] * count
    mine = []
    for name in sorted(classes, key=lambda n: (-weigh(n, classes[n]), n)):
        lightest = loads.index(min(loads))
        loads[lightest] += weigh(name, classes[name])
        if lightest == index - 1:
            mine.append(name)
    return mine


def weight(name, tests):
    return WEIGHTS.get(name, 0.5 * len(tests))


def database_weight(name, tests):
    return DATABASE_WEIGHTS.get(name, 5)


def selected(tests, database_only, part, without_database=False):
    """The tests to run: a module that fails to import always runs, so its error shows.
    Shards take whole classes (each migrates once), balanced by how long each class takes:
    most database classes are one long test, so their number of tests says nothing. Without a
    database, the tests that need one are left to the database jobs."""
    broken = [t for t in tests if isinstance(t, unittest.loader._FailedTest)]
    classes = {}
    for test in tests:
        needs_database = getattr(test, "requires_database", False)
        if test in broken or (database_only and not needs_database):
            continue
        if without_database and needs_database:
            continue
        classes.setdefault(f"{type(test).__module__}.{type(test).__qualname__}", []).append(test)
    weigh = database_weight if database_only else weight
    return broken + [t for n in balanced(classes, part, weigh) for t in classes[n]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pattern", default="test*.py", help="Run only matching test modules")
    parser.add_argument(
        "--database-only",
        action="store_true",
        help="Run only the tests that need PostgreSQL (loading.requires_database)",
    )
    parser.add_argument(
        "--without-database",
        action="store_true",
        help="Run only the tests that need no PostgreSQL, and create no database",
    )
    parser.add_argument(
        "--shard", type=shard, default=(1, 1), help="Run part I of N of the tests, e.g. 1/2"
    )
    parser.add_argument("--durations", type=int, default=25, help="Report the N slowest tests")
    args = parser.parse_args()
    if args.database_only and args.without_database:
        parser.error("--database-only and --without-database exclude each other")
    root = repo_root()
    db = None if args.without_database else connection_settings(root / ".env")

    name = "election_acceptance_" + uuid.uuid4().hex[:16] + "_test"

    created = False
    code = 1

    try:
        if db:
            with connect({**db, "dbname": "postgres"}) as conn:
                conn.execute(
                    sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name))
                )
                created = True

            # Test modules read it when they are imported, so it is set before discovery.
            os.environ["ELECTION_TEST_DATABASE"] = name
        # As ``python -m unittest`` from the root: tests import ``scripts`` and ``loading``.
        os.chdir(root)
        sys.path.insert(0, str(root))
        tests = list(flatten(unittest.defaultTestLoader.discover("tests", pattern=args.pattern)))
        chosen = selected(tests, args.database_only, args.shard, args.without_database)
        if args.database_only and not chosen:
            raise ValueError("No database tests selected; is loading.requires_database applied?")
        print(
            f"Running {len(chosen)} of {len(tests)} tests (shard {args.shard[0]}/{args.shard[1]})"
        )
        result = unittest.TextTestRunner(verbosity=2, durations=args.durations).run(
            unittest.TestSuite(chosen)
        )
        code = 0 if result.wasSuccessful() else 1

    except Exception as error:
        print(
            str(error).replace(db["password"], "[redacted]") if db else str(error),
            file=sys.stderr,
        )

    finally:
        if created:
            try:
                with connect({**db, "dbname": "postgres"}) as conn:
                    # The tests ran in this process; FORCE ends any connection one left open.
                    conn.execute(
                        sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
                    )

            except Exception as error:
                code = 1
                print(
                    f"Temporary DB {name} needs cleanup: "
                    + str(error).replace(db["password"], "[redacted]"),
                    file=sys.stderr,
                )

    return code


if __name__ == "__main__":
    raise SystemExit(main())
