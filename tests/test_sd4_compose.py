import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import check_sd4

REPO = Path(__file__).resolve().parents[1]
COLLECTOR = Path("collectors/sd4/postgres.conf")
ALERTS = Path("health.d/sd4-postgres.conf")
TARGETS = {
    "/etc/netdata/go.d/postgres.conf": COLLECTOR,
    "/etc/netdata/health.d/sd4-postgres.conf": ALERTS,
}
BASE_ENV = """NETDATA_HOSTNAME=netdata-test
NETDATA_CLAIM_TOKEN=test-token
NETDATA_CLAIM_URL=https://example.invalid
NETDATA_CLAIM_ROOMS=test-room
"""


class SD4ComposeTest(unittest.TestCase):
    def setUp(self):
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("COMPOSE_", "NETDATA_"))
        }
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.checkout = Path(directory.name).resolve() / "netdata-pharmit"
        for relative_path in ("docker-compose.yml", "docker-compose.sd4.yml", COLLECTOR, ALERTS):
            destination = self.checkout / relative_path
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / relative_path, destination)
        self.dotenv = self.checkout / ".env"
        self.dotenv.write_text(BASE_ENV, encoding="utf-8")
        env["DOCKER_HOST"] = f"unix://{self.checkout}/unused.sock"
        for override in (
            patch.dict(os.environ, env, clear=True),
            patch.object(check_sd4, "ROOT", self.checkout),
        ):
            override.start()
            self.addCleanup(override.stop)

    def opt_in(self):
        self.dotenv.write_text(
            BASE_ENV + "COMPOSE_FILE=docker-compose.yml:docker-compose.sd4.yml\n", encoding="utf-8"
        )

    def test_sd4_overlay_only_adds_read_only_collector_and_alerts_mounts(self):
        default = check_sd4.model()
        self.assertTrue(default == check_sd4.model("-f", "docker-compose.yml"))
        self.assertTrue(
            all(m["target"] not in TARGETS for m in default["services"]["netdata"]["volumes"])
        )
        self.opt_in()
        opted_in = check_sd4.model()
        volumes = opted_in["services"]["netdata"]["volumes"]
        sd4_mounts = [mount for mount in volumes if mount["target"] in TARGETS]
        self.assertCountEqual(
            sd4_mounts,
            [
                {
                    "type": "bind",
                    "source": str(self.checkout / source),
                    "target": target,
                    "read_only": True,
                    "bind": {"create_host_path": False},
                }
                for target, source in TARGETS.items()
            ],
        )
        for mount in sd4_mounts:
            volumes.remove(mount)
        self.assertTrue(
            opted_in == default, "SD4 opt-in changes more than the collector and alerts mounts"
        )
        self.dotenv.write_text(BASE_ENV, encoding="utf-8")
        self.assertTrue(
            check_sd4.model() == default, "Removing opt-in did not restore the default model"
        )

    def test_preflight_uses_local_opt_in_and_only_inspects_live_resources(self):
        compose = check_sd4.docker
        current = {"volume": "netdata-pharmit_netdataconfig true", "image": "current"}

        def respond(*args):
            if args[0] == "compose":
                self.assertEqual(args[-3:], ("config", "--format", "json"))
                return compose(*args)
            if args == ("image", "inspect", "-f", "{{.Id}}", "netdata/netdata:stable"):
                return "current"
            if args == ("inspect", "-f", "{{json .NetworkSettings.Networks}}", "netdata"):
                return '{"netdata_bridge": {}}'
            self.assertEqual(args[:2], ("inspect", "-f"))
            self.assertEqual(args[-1], "netdata")
            return current["image" if args[2] == "{{.Image}}" else "volume"]

        with patch.object(check_sd4, "docker", side_effect=respond):
            with self.assertRaisesRegex(SystemExit, "COMPOSE_FILE"):
                check_sd4.check()
            self.opt_in()
            check_sd4.check()
            check_sd4.check()
            current["image"] = "previous"
            with self.assertRaisesRegex(SystemExit, "image would change"):
                check_sd4.check()
            current["volume"] = "other true"
            with self.assertRaisesRegex(SystemExit, "live Netdata configuration volume"):
                check_sd4.check()

    def test_preflight_rejects_extra_changes_and_legacy_links(self):
        self.opt_in()
        with (self.checkout / "docker-compose.sd4.yml").open("a") as overlay:
            overlay.write("    hostname: unexpected\n")
        with self.assertRaisesRegex(SystemExit, "only add the collector and alerts mounts"):
            check_sd4.check()
        (self.checkout / "docker-compose.override.yml").symlink_to("missing.yml")
        with self.assertRaisesRegex(SystemExit, "existing Compose overrides"):
            check_sd4.check()

    def test_preflight_rejects_missing_or_inexact_alerts_mount(self):
        self.opt_in()
        overlay = self.checkout / "docker-compose.sd4.yml"
        original = overlay.read_text(encoding="utf-8")
        collector_only, alerts_mount = original.rsplit("      - type: bind\n", 1)
        self.assertIn("source: ./health.d/sd4-postgres.conf", alerts_mount)
        variants = {
            "missing": collector_only,
            "wrong source": original.replace(
                "source: ./health.d/sd4-postgres.conf", "source: ./collectors/sd4/postgres.conf"
            ),
            "writable": collector_only
            + "      - type: bind\n"
            + alerts_mount.replace("read_only: true", "read_only: false"),
            "create host path": collector_only
            + "      - type: bind\n"
            + alerts_mount.replace("create_host_path: false", "create_host_path: true"),
        }
        for variant, modified in variants.items():
            with self.subTest(variant=variant):
                overlay.write_text(modified, encoding="utf-8")
                with self.assertRaisesRegex(SystemExit, "read-only SD4 alerts mount"):
                    check_sd4.check()

    def test_preflight_rejects_base_mount_that_masks_health_config(self):
        self.opt_in()
        base = self.checkout / "docker-compose.yml"
        contents = base.read_text(encoding="utf-8")
        base.write_text(
            contents.replace(
                "      - netdataconfig:/etc/netdata\n",
                "      - netdataconfig:/etc/netdata\n"
                "      - ./health.d:/etc/netdata/health.d:ro\n",
            ),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(SystemExit, "configuration volume would change or be masked"):
            check_sd4.check()

    def test_sd4_collector_job(self):
        contents = (REPO / COLLECTOR).read_text(encoding="utf-8")
        self.assertTrue(contents.startswith("# sd4-netdata-pg-v1\n"))
        job = "\n".join(
            line.rstrip()
            for line in contents.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        )
        expected_job = """jobs:
  - name: sd4_production
    update_every: 15
    timeout: 3
    autodetection_retry: 30
    dsn: 'host=sd4-monitor-db port=5432 dbname=sd4_monitoring user=sd4_netdata passfile=/etc/netdata/sd4-monitoring.pgpass sslmode=disable application_name=sd4_netdata'
    collect_databases_matching: ""
    functions:
      top_queries:
        disabled: true"""
        self.assertTrue(job == expected_job, "SD4 Postgres collector job has changed")


if __name__ == "__main__":
    unittest.main()
