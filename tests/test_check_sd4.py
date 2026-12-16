import os
import subprocess
import unittest
from unittest.mock import patch

from tools import check_sd4


class PreflightTests(unittest.TestCase):
    def test_recreation_would_drop_an_unknown_network(self):
        with patch.object(check_sd4, "docker", return_value='{"netdata_bridge": {}, "manual": {}}'):
            with self.assertRaisesRegex(SystemExit, "manual attachments"):
                check_sd4.check_live_networks()

    def test_only_the_tagged_legacy_network_may_be_removed(self):
        networks = '{"netdata_bridge": {}, "sd4-monitoring": {}}'
        tagged = '[{"Internal": true, "Labels": {"sd4.monitor": "sd4-netdata-pg-v1"}}]'
        with patch.object(check_sd4, "docker", side_effect=[networks, tagged]):
            check_sd4.check_live_networks()
        with patch.object(check_sd4, "docker", side_effect=[networks, '[{"Internal": true}]']):
            with self.assertRaisesRegex(SystemExit, "existing sd4-monitoring"):
                check_sd4.check_live_networks()

    def test_shell_override_cannot_substitute_for_local_opt_in(self):
        with patch.dict(os.environ, {"COMPOSE_FILE": "docker-compose.sd4.yml"}), patch.object(
            check_sd4, "docker"
        ) as docker:
            with self.assertRaisesRegex(SystemExit, "Unset shell overrides"):
                check_sd4.check()
            docker.assert_not_called()

    def test_compose_failure_does_not_disclose_claim_token(self):
        failure = subprocess.CalledProcessError(1, ["docker"], output="secret", stderr="secret")
        with patch.object(subprocess, "run", side_effect=failure):
            with self.assertRaisesRegex(SystemExit, "Docker compose failed") as error:
                check_sd4.model()
        self.assertNotIn("secret", str(error.exception))


if __name__ == "__main__":
    unittest.main()
