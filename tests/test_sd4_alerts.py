import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tools import check_sd4_alerts as alerts


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.data = {"status": True, "now": 200, "alarms": {}}
        for name, chart in alerts.RULES.items():
            self.data["alarms"][f"{chart}.{name}"] = {
                "active": True,
                "status": "CLEAR",
                "last_updated": 185,
                "value": 0,
            }

    def test_only_the_expected_job_and_database_are_targeted(self):
        config = Path(__file__).resolve().parents[1] / "health.d/sd4-postgres.conf"
        settings = {}
        for line in config.read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            key, value = map(str.strip, line.split(":", 1))
            self.assertNotIn(key, {"template", "exec"})
            if key == "alarm":
                self.assertNotIn(value, settings)
                block = settings[value] = {}
            else:
                block[key] = value

        self.assertEqual({name: rule["on"] for name, rule in settings.items()}, alerts.RULES)
        expected = {
            "sd4_postgres_deadlocks_5m": (
                "sum -5m unaligned of db_postgres_deadlocks",
                None,
                "deadlocks",
                0.5,
                4.5,
            ),
            "sd4_postgres_awaited_locks_1m": ("average -1m unaligned sum", None, "locks", 3, 10),
            "sd4_postgres_temp_writes_5m": (
                "average -5m unaligned of db_postgres_temp_bytes",
                "$this / 1048576",
                "MiB/s",
                25,
                100,
            ),
        }
        for name, (lookup, calc, units, warning, critical) in expected.items():
            rule = settings[name]
            self.assertTrue(rule["on"].startswith("postgres_sd4_production.db_postgres_"))
            self.assertEqual(rule["every"], "15s")
            self.assertEqual(rule["to"], "dba")
            self.assertEqual(rule["lookup"], lookup)
            self.assertEqual(rule.get("calc"), calc)
            self.assertEqual(rule["units"], units)
            self.assertEqual(rule["warn"], f"$this >= {warning}")
            self.assertEqual(rule["crit"], f"$this >= {critical}")

    def test_all_recent_clear_rules_pass(self):
        with redirect_stdout(io.StringIO()):
            self.assertTrue(alerts.report(self.data))

    def test_missing_and_unavailable_rules_cannot_pass(self):
        key = next(iter(self.data["alarms"]))
        for change in (
            {"active": False},
            {"disabled": True},
            {"silenced": True},
            {"status": "UNINITIALIZED", "last_updated": 0},
            {"status": "UNDEFINED"},
            {"status": "WARNING"},
            {"status": "CRITICAL"},
            {"value": None},
            {"last_updated": 109},
            {"last_updated": 201},
        ):
            with self.subTest(change=change), patch.dict(self.data["alarms"][key], change):
                with redirect_stdout(io.StringIO()):
                    self.assertFalse(alerts.report(self.data))
        del self.data["alarms"][key]
        with redirect_stdout(io.StringIO()):
            self.assertFalse(alerts.report(self.data))

    def test_disabled_health_fails(self):
        self.data["status"] = False
        with self.assertRaisesRegex(SystemExit, "disabled"):
            alerts.report(self.data)
