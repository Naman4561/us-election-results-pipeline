"""Running a job in a container: its budget, its timeout, and what it leaves behind."""

import subprocess
import unittest
from unittest.mock import patch

from deployment_case import (  # noqa: F401
    GA,
    IMAGE,
    KY,
    MS,
    NC,
    NEW_IMAGE,
    NEW_REVISION,
    REVISION,
    ROOT,
    SC,
    DeploymentCase,
    fixture,
)

from election_pipeline.deployment import (
    containers,
)


class ContainerTests(DeploymentCase):
    def test_a_dashboard_may_have_its_own_cpu_budget(self):
        def cpus(arguments):
            return arguments[arguments.index("--cpus") + 1]

        name = "election-dashboard-" + "0" * 32
        self.assertEqual(cpus(containers.base_args(name, IMAGE, self.config)), "0.5")
        self.assertEqual(cpus(containers.base_args(name, IMAGE, self.config, cpus="1.0")), "1.0")
        with self.assertRaisesRegex(ValueError, "CPU budget"):
            containers.base_args(name, IMAGE, self.config, cpus="all")

    def test_job_timeout_removes_only_its_owned_container_and_keeps_secrets_out_of_argv(self):
        with patch.object(containers.subprocess, "run") as run:
            run.side_effect = [
                subprocess.TimeoutExpired("docker", 2),
                subprocess.CompletedProcess([], 0, "", ""),
            ]
            with self.assertRaisesRegex(containers.JobTimeout, "timeout"):
                containers.run_job(
                    IMAGE, self.prod, self.config, ["scripts/run_source.py"], timeout=2
                )
        first = run.call_args_list[0]
        args = first.args[0]
        self.assertNotIn("writer-secret", str(args))
        self.assertEqual(first.kwargs["env"]["POSTGRES_PASSWORD"], "writer-secret")
        self.assertIn(IMAGE, args)
        for flag in ("--memory", "--cpus", "--read-only"):
            self.assertIn(flag, args)
        self.assertEqual(run.call_args_list[1].args[0][-1], args[args.index("--name") + 1])
        self.assertNotIn("administrator-secret", str(first))

    def test_only_a_source_preferring_ipv6_joins_the_ipv6_network_when_one_is_set(self):
        def networks(config, **options):
            with patch.object(containers, "command", return_value="") as command:
                containers.run_job(IMAGE, self.prod, config, ["scripts/run_source.py"], **options)
            args = command.call_args.args[0]
            return [args[i + 1] for i, a in enumerate(args) if a == "--network"]

        ipv6 = {**self.config, "JOB_IPV6_NETWORK": "election-jobs-ipv6"}
        default = self.config.get("DOCKER_NETWORK", "election-production_default")
        self.assertEqual(networks(ipv6), [default])
        self.assertEqual(networks(ipv6, ipv6=True), [default, "election-jobs-ipv6"])
        self.assertEqual(networks(self.config, ipv6=True), [default])  # none configured
        with self.assertRaisesRegex(ValueError, "Docker network name"):
            networks({**ipv6, "JOB_IPV6_NETWORK": "bad name; rm"}, ipv6=True)

    def test_missing_resource_budget_fails_before_starting_a_container(self):
        with patch.object(containers, "command") as command:
            with self.assertRaises(ValueError):
                containers.run_job(IMAGE, self.prod, {}, [])
        command.assert_not_called()


if __name__ == "__main__":
    unittest.main()
