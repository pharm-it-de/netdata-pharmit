"""Check the three SD4 health rules on the local Netdata agent without sending notifications."""

import json
import math
from http.client import HTTPConnection, HTTPException

# Pin the chart as well as the rule so that a similarly named job cannot satisfy this check.
RULES = {
    "sd4_postgres_deadlocks_5m": "postgres_sd4_production.db_postgres_deadlocks_rate",
    "sd4_postgres_awaited_locks_1m": "postgres_sd4_production.db_postgres_locks_awaited_count",
    "sd4_postgres_temp_writes_5m": "postgres_sd4_production.db_postgres_temp_files_io_rate",
}
MAX_AGE = 90


def read_alarms():
    client = HTTPConnection("127.0.0.1", 19999, timeout=15)
    try:
        client.request("GET", "/api/v1/alarms?all")
        response = client.getresponse()
        if response.status != 200:
            raise SystemExit(f"Netdata returned HTTP {response.status}. Check local API access.")
        return json.load(response)
    except (OSError, HTTPException, ValueError):
        raise SystemExit("Cannot read the local Netdata alarms API on port 19999.") from None
    finally:
        client.close()


def report(data):
    if not data.get("status"):
        raise SystemExit("Netdata Health is disabled or unavailable.")
    ok = True
    for name, chart in RULES.items():
        rule = data["alarms"].get(f"{chart}.{name}")
        if not rule:
            print(name, "MISSING")
            ok = False
            continue

        status = rule["status"]
        value = rule.get("value")
        updated = rule.get("last_updated")
        problems = []
        if not rule.get("active") or rule.get("disabled"):
            problems.append("inactive")
        if rule.get("silenced"):
            problems.append("silenced")
        if not updated or not 0 <= data["now"] - updated <= MAX_AGE:
            problems.append("no recent evaluation")
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            problems.append("no value")
        print(name, status, value, rule.get("units", ""), *problems)
        if problems or status != "CLEAR":
            ok = False
    return ok


if __name__ == "__main__":
    if not report(read_alarms()):
        raise SystemExit(1)
