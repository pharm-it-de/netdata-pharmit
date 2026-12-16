"""Read-only preflight for adding the SD4 collector and alerts to an existing Netdata deployment."""

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = "/etc/netdata"
SD4_FILES = (
    (
        "collector",
        "collectors/sd4/postgres.conf",
        CONFIG + "/go.d/postgres.conf",
        "# sd4-netdata-pg-v1",
    ),
    (
        "alerts",
        "health.d/sd4-postgres.conf",
        CONFIG + "/health.d/sd4-postgres.conf",
        "# sd4-netdata-alerts-v1",
    ),
)
VOLUME = "netdata-pharmit_netdataconfig"


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def docker(*args):
    # Compose configuration and diagnostics can contain Netdata Cloud credentials.
    try:
        return subprocess.run(
            ["docker", *args],
            cwd=ROOT,
            env={**os.environ, "PWD": str(ROOT)},
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        raise SystemExit(
            f"Docker {args[0]} failed. Check Docker access, Compose settings and the running agent."
        ) from None


def model(*options):
    return json.loads(docker("compose", *options, "--profile", "*", "config", "--format", "json"))


def check_live_networks():
    networks = set(
        json.loads(docker("inspect", "-f", "{{json .NetworkSettings.Networks}}", "netdata"))
    )
    require(
        {"netdata_bridge"} <= networks <= {"netdata_bridge", "sd4-monitoring"},
        "Unexpected live Netdata networks. Review manual attachments before recreation.",
    )
    if "sd4-monitoring" in networks:
        legacy = json.loads(docker("network", "inspect", "sd4-monitoring"))[0]
        require(
            legacy["Internal"]
            and (legacy.get("Labels") or {}).get("sd4.monitor") == "sd4-netdata-pg-v1",
            "Review the existing sd4-monitoring network before recreation.",
        )


def check():
    require(
        not {"COMPOSE_FILE", "COMPOSE_ENV_FILES", "COMPOSE_DISABLE_ENV_FILE"}.intersection(
            os.environ
        ),
        "Use the checkout's .env for the opt-in. Unset shell overrides first.",
    )
    require(
        not any(ROOT.glob("*compose.override.y*ml")),
        "Review existing Compose overrides before switching to the SD4 file list.",
    )
    for label, relative_path, _, marker in SD4_FILES:
        source = ROOT / relative_path
        require(
            source.is_file() and source.resolve() == source, f"Expected the local SD4 {label} file."
        )
        with source.open(encoding="utf-8") as config_file:
            require(config_file.readline().strip() == marker, f"Unexpected SD4 {label} marker.")

    active = model()
    base = model("-f", "docker-compose.yml")
    require(
        active["name"] == "netdata-pharmit" and set(active["services"]) == {"netdata"},
        "Unexpected Netdata project or services.",
    )
    agent = active["services"]["netdata"]
    require(
        agent.get("container_name") == "netdata"
        and set(agent.get("networks", {})) == {"netdata_bridge"}
        and active["networks"]["netdata_bridge"]["name"] == "netdata_bridge",
        "Review the Netdata container and networks.",
    )
    mounts = agent.get("volumes", []).copy()
    for label, relative_path, target, _ in SD4_FILES:
        mount = {
            "type": "bind",
            "source": str(ROOT / relative_path),
            "target": target,
            "read_only": True,
            "bind": {"create_host_path": False},
        }
        require(mount in mounts, f"Check COMPOSE_FILE in .env and the read-only SD4 {label} mount.")
        mounts.remove(mount)
    without_sd4_mounts = {**active, "services": {"netdata": {**agent, "volumes": mounts}}}
    require(
        without_sd4_mounts == base, "The SD4 opt-in must only add the collector and alerts mounts."
    )

    config = [m for m in mounts if m["target"] == CONFIG or m["target"].startswith(CONFIG + "/")]
    require(
        len(config) == 1
        and config[0]["type"] == "volume"
        and not config[0].get("read_only")
        and active["volumes"][config[0]["source"]]["name"] == VOLUME,
        "The Netdata configuration volume would change or be masked.",
    )
    check_live_networks()
    template = (
        '{{range .Mounts}}{{if eq .Destination "/etc/netdata"}}{{.Name}} {{.RW}}{{end}}{{end}}'
    )
    require(
        docker("inspect", "-f", template, "netdata") == f"{VOLUME} true",
        "Unexpected live Netdata configuration volume.",
    )
    image = docker("image", "inspect", "-f", "{{.Id}}", agent["image"])
    require(
        image == docker("inspect", "-f", "{{.Image}}", "netdata"),
        "The configured image would change for netdata.",
    )


if __name__ == "__main__":
    check()
    print("SD4 collector and alerts mounts, Netdata volume and image verified. No changes applied.")
