"""scripts/check_pipeline.py: which tests the database jobs run."""

import re
import unittest
from pathlib import Path

import yaml
from loading import requires_database

from election_pipeline.commands import check_pipeline

ROOT = Path(__file__).resolve().parents[1]


def names(tests):
    return sorted(f"{type(t).__name__}.{t._testMethodName}" for t in tests)


class CheckPipelineTests(unittest.TestCase):
    def setUp(self):
        # Defined here, not at module level, so the real database run does not find them.
        class Plain(unittest.TestCase):
            def test_a(self):
                pass

        @requires_database
        class First(unittest.TestCase):
            def test_a(self):
                pass

            def test_b(self):
                pass

        @requires_database
        class Second(unittest.TestCase):
            def test_a(self):
                pass

        @requires_database
        class Third(unittest.TestCase):
            def test_a(self):
                pass

        loader = unittest.defaultTestLoader
        suite = unittest.TestSuite(
            loader.loadTestsFromTestCase(c) for c in (Plain, First, Second, Third)
        )
        self.tests = list(check_pipeline.flatten(suite))

    def test_database_only_shards_split_whole_classes_and_cover_each_once(self):
        everything = names(check_pipeline.selected(self.tests, True, (1, 1)))
        self.assertEqual(
            everything, ["First.test_a", "First.test_b", "Second.test_a", "Third.test_a"]
        )
        parts = [names(check_pipeline.selected(self.tests, True, (i, 2))) for i in (1, 2)]
        self.assertEqual(sorted(parts[0] + parts[1]), everything)
        classes = [{n.split(".")[0] for n in part} for part in parts]
        self.assertTrue(all(classes))
        self.assertFalse(classes[0] & classes[1])

    def test_without_database_only_every_test_runs_and_a_broken_module_always_runs(self):
        self.assertEqual(len(check_pipeline.selected(self.tests, False, (1, 1))), 5)
        broken = unittest.loader._FailedTest("test_gone", ImportError("gone"))
        self.assertIn(broken, check_pipeline.selected([broken, *self.tests], True, (2, 2)))

    def test_without_a_database_the_database_classes_are_left_to_their_own_jobs(self):
        chosen = check_pipeline.selected(self.tests, False, (1, 1), without_database=True)
        self.assertEqual(names(chosen), ["Plain.test_a"])
        parts = [
            names(check_pipeline.selected(self.tests, False, (i, 3), without_database=True))
            for i in (1, 2, 3)
        ]
        self.assertEqual(sorted(sum(parts, [])), ["Plain.test_a"])

    def test_the_parts_cover_each_class_once_and_the_heavy_classes_do_not_share_one(self):
        heavy = list(check_pipeline.WEIGHTS)
        classes = {name: [None] * 10 for name in heavy + [f"test_{n}.Small" for n in range(12)]}
        parts = [check_pipeline.balanced(classes, (i, 4)) for i in (1, 2, 3, 4)]
        self.assertEqual(sorted(sum(parts, [])), sorted(classes))
        self.assertEqual(sum(1 for part in parts if set(heavy) & set(part)), len(heavy))

    def test_the_database_parts_are_balanced_by_time_and_a_new_class_counts_ten_seconds(self):
        heavy = check_pipeline.DATABASE_WEIGHTS
        weigh = check_pipeline.database_weight
        classes = {name: [None] for name in heavy}
        classes |= {f"test_every_source.P{n}": [None] for n in range(50)}
        parts = [check_pipeline.balanced(classes, (i, 3), weigh) for i in (1, 2, 3)]
        self.assertEqual(sorted(sum(parts, [])), sorted(classes))
        loads = [sum(weigh(n, classes[n]) for n in part) for part in parts]
        # The three heaviest classes lead a part each; no part is a class longer than another.
        self.assertEqual(sum(1 for part in parts if heavy.keys() & set(part[:1])), 3)
        self.assertLessEqual(max(loads) - min(loads), 10)
        self.assertEqual(check_pipeline.database_weight("test_new.Anything", [None, None]), 10)

    def test_shard_argument(self):
        self.assertEqual(check_pipeline.shard("2/3"), (2, 3))
        for text in ("0/2", "3/2", "a/b", "2"):
            with self.assertRaises(Exception):
                check_pipeline.shard(text)


def ci_jobs():
    """The check-run names ci.yml produces, as GitHub names them."""
    names = set()
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    for key, job in workflow["jobs"].items():
        matrix = job.get("strategy", {}).get("matrix", {})
        (axis, values), *rest = matrix.items() if matrix else [(None, [None])]
        assert not rest, "one matrix axis per job"
        for value in values:
            name = job.get("name", key)
            if axis and "${{" in name:
                name = name.replace("${{ matrix.%s }}" % axis, str(value))
            elif axis:
                name = f"{name} ({value})"
            names.add(name)
    return names


def gate(script):
    text = (ROOT / script).read_text(encoding="utf-8")
    found = re.search(r"^required = \{(.*?)\}", text, re.S | re.M)
    return set(re.findall(r'"([^"]+)"', found[1]))


class ShipGateTests(unittest.TestCase):
    def test_stage_and_ship_wait_for_the_same_existing_ci_jobs(self):
        jobs = ci_jobs()
        self.assertEqual(
            jobs,
            {
                "test (ubuntu-latest)",
                "test (windows-latest)",
                "lint",
                *(f"unit-{n}" for n in range(1, 5)),
                "dashboard",
                "postgres-1",
                "postgres-2",
                "postgres-3",
            },
        )
        ship, stage = gate("scripts/ship_release.sh"), gate("scripts/stage_release.sh")
        self.assertEqual(ship, stage)
        self.assertLessEqual(ship, jobs)
        # Production runs Linux; every job but the Windows suite holds a release. The Linux
        # suite's parts hold it through the one job that waits for them all.
        parts = {"lint", *(f"unit-{n}" for n in range(1, 5))}
        self.assertEqual(ship, jobs - {"test (windows-latest)"} - parts)
        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
        gate_job = workflow["jobs"]["ubuntu"]
        self.assertEqual(gate_job["name"], "test (ubuntu-latest)")
        self.assertEqual(set(gate_job["needs"]), {"lint", "unit"})
        # It reports on every outcome: a part that failed or never ran must not read as skipped.
        self.assertIn("always()", gate_job["if"])
        unit = workflow["jobs"]["unit"]
        self.assertEqual(unit["strategy"]["matrix"]["shard"], [1, 2, 3, 4])
        runs = [step["run"] for step in unit["steps"] if "--shard" in step.get("run", "")]
        self.assertEqual(len(runs), 1)
        self.assertIn("--without-database", runs[0])
        self.assertIn("matrix.shard }}/4", runs[0])
        # The database tests are split the same way: every shard has a job the release waits for.
        database = workflow["jobs"]["postgres"]
        self.assertEqual(database["strategy"]["matrix"]["shard"], [1, 2, 3])
        runs = [s["run"] for s in database["steps"] if "--database-only" in s.get("run", "")]
        self.assertEqual(len(runs), 1)
        self.assertIn("matrix.shard }}/3", runs[0])
