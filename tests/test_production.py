"""Reaching production: what is kept out of what the host prints."""

import unittest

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
    production,
)


class ProductionTests(DeploymentCase):
    def test_only_a_password_is_taken_out_of_what_the_worker_prints(self):
        prod = {"POSTGRES_PASSWORD": "hunter2", "EMPTY_PASSWORD": "", "POSTGRES_DB": "elections"}
        self.assertEqual(
            production.redacted("hunter2 failed on elections, empty", prod),
            "[redacted] failed on elections, empty",
        )


if __name__ == "__main__":
    unittest.main()
