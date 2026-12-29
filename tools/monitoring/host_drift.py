#!/usr/bin/env python3
"host_drift.py -- what a box is actually running versus what Ansible says it should."
from __future__ import annotations

import argparse
import json
import re
import shlex
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ANSIBLE = REPO_ROOT / "deploy" / "ansible"
INVENTORY = ANSIBLE / "inventory.ini"
PRODUCTION_VARS = ANSIBLE / "group_vars" / "production.yml"

MONITORING_CONTAINERS = {
    "healthchecks": {"caseforge-healthchecks"},
}

FLEET_WIDE_UNITS = {
    "caseforge-docker-prune.service", "caseforge-docker-prune.timer",
    "caseforge-restic-backup.service", "caseforge-restic-backup.timer",
}
_ACTIVE_STATES = {"running", "waiting", "activating", "active", "start"}

UNIT_PREFIXES = ("ops", "ikoro", "misc", "amadioha", "ngene", "esign", "ikenga", "ndichie", "idemili")
_UNIT_GLOBS = " ".join(f"'{prefix}-*'" for prefix in UNIT_PREFIXES)
_UNIT_NAME_RE = re.compile(r"^(" + "|".join(UNIT_PREFIXES) + r")-")

OBSERVE_COMMAND = (
    "echo '@@crontab'; (sudo -n crontab -l 2>/dev/null || crontab -l 2>/dev/null); "
    f"echo '@@unit-files'; systemctl list-unit-files --no-legend --no-pager {_UNIT_GLOBS} 2>/dev/null; "
    f"echo '@@units'; systemctl list-units --all --no-legend --plain --no-pager {_UNIT_GLOBS} 2>/dev/null; "
    "echo '@@containers'; docker ps -a --format '{{.Names}}' 2>/dev/null; echo '@@end'"
)


@dataclass
class Expected:
    host: str
    is_production: bool
    cron_names: set[str] = field(default_factory=set)
    retired_cron: set[str] = field(default_factory=set)
    timers: set[str] = field(default_factory=set)
    services: set[str] = field(default_factory=set)
    retired_units: set[str] = field(default_factory=set)
    monitoring_containers: set[str] = field(default_factory=set)


@dataclass
class Observed:
    cron_markers: set[str] = field(default_factory=set)
    unmanaged_cron_lines: int = 0
    units: dict[str, dict[str, bool]] = field(default_factory=dict)
    containers: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class Drift:
    host: str
    kind: str
    name: str

    def render(self) -> str:
        return f"{self.host:<22} {self.kind:<22} {self.name}"




def _inventory_hosts() -> dict[str, dict]:
    "{host: {\"vars\": {...}, \"groups\": {...}}} from inventory.ini, without Ansible."
    hosts: dict[str, dict] = {}
    group = ""
    for raw in INVENTORY.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#")):
            continue
        header = re.match(r"^\[([^\]]+)\]$", line)
        if header:
            group = header.group(1)
            continue
        if ":" in group:
            continue
        parts = shlex.split(line, comments=True)
        if not parts:
            continue
        entry = hosts.setdefault(parts[0], {"vars": {}, "groups": set()})
        entry["groups"].add(group)
        for token in parts[1:]:
            if "=" in token:
                key, value = token.split("=", 1)
                entry["vars"][key] = value
    return hosts


def load_expected(host: str, hosts: dict[str, dict] | None = None) -> Expected:
    hosts = hosts if hosts is not None else _inventory_hosts()
    entry = hosts.get(host, {"vars": {}, "groups": set()})
    is_production = "production" in entry["groups"]
    expected = Expected(host=host, is_production=is_production)
    if is_production:
        production = yaml.safe_load(PRODUCTION_VARS.read_text(encoding="utf-8")) or {}
        expected.cron_names = {j["name"] for j in production.get("cron_jobs") or []}
        expected.retired_cron = set(production.get("cron_jobs_retired") or [])
        expected.timers = set(production.get("systemd_services_timers") or [])
        expected.services = set(production.get("systemd_services_persistent") or [])
        expected.retired_units = set(production.get("systemd_services_retired") or [])
    components = entry["vars"].get("monitoring_components")
    if components:
        for name in json.loads(components):
            expected.monitoring_containers |= MONITORING_CONTAINERS.get(name, set())
    return expected




def parse_observed(text: str) -> Observed:
    sections: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        marker = re.match(r"^@@([a-z-]+)$", line.strip())
        if marker:
            current = marker.group(1)
            sections[current] = []
        elif current:
            sections[current].append(line)

    observed = Observed()
    after_marker = False
    for line in sections.get("crontab", []):
        stripped = line.strip()
        marker = re.match(r"^#Ansible: (.+)$", stripped)
        if marker:
            observed.cron_markers.add(marker.group(1).strip())
            after_marker = True
        elif stripped and not stripped.startswith("#"):
            if after_marker:
                after_marker = False
            elif re.search(r"tools/(run-|start-caseforge|install-)|caseforge-automation", stripped):
                observed.unmanaged_cron_lines += 1
    for line in sections.get("unit-files", []):
        parts = line.split()
        if len(parts) >= 2 and _UNIT_NAME_RE.match(parts[0]):
            observed.units.setdefault(parts[0], {"enabled": False, "active": False})["enabled"] = parts[1] == "enabled"
    for line in sections.get("units", []):
        parts = line.replace("●", " ").split()
        if len(parts) >= 4 and _UNIT_NAME_RE.match(parts[0]):
            entry = observed.units.setdefault(parts[0], {"enabled": False, "active": False})
            entry["active"] = parts[3] in _ACTIVE_STATES
    observed.containers = {l.strip() for l in sections.get("containers", []) if l.strip().startswith("caseforge-")}
    return observed




def _live(unit_state: dict[str, bool]) -> bool:
    return bool(unit_state.get("enabled") or unit_state.get("active"))


def compare(expected: Expected, observed: Observed) -> list[Drift]:
    host = expected.host
    drift: list[Drift] = []
    if not expected.is_production:
        drift += [Drift(host, "unexpected-cron", n) for n in sorted(observed.cron_markers)]
        if observed.unmanaged_cron_lines:
            drift.append(Drift(host, "unexpected-cron-lines", f"{observed.unmanaged_cron_lines} CaseForge job line(s) with no Ansible marker"))
        drift += [Drift(host, "unexpected-unit", n) for n, s in sorted(observed.units.items()) if _live(s) and n not in FLEET_WIDE_UNITS]
        drift += [Drift(host, "unexpected-container", n) for n in sorted(observed.containers - expected.monitoring_containers)]
    else:
        drift += [Drift(host, "missing-cron", n) for n in sorted(expected.cron_names - observed.cron_markers)]
        drift += [Drift(host, "retired-cron-present", n) for n in sorted(expected.retired_cron & observed.cron_markers)]
        drift += [Drift(host, "missing-timer", n) for n in sorted(expected.timers) if not _live(observed.units.get(n, {}))]
        drift += [Drift(host, "missing-service", n) for n in sorted(expected.services) if not _live(observed.units.get(n, {}))]
        drift += [Drift(host, "retired-unit-live", n) for n in sorted(expected.retired_units) if _live(observed.units.get(n, {}))]
    drift += [Drift(host, "missing-container", n) for n in sorted(expected.monitoring_containers - observed.containers)]
    return drift




def collect(host: str, hosts: dict[str, dict]) -> str:
    "Run the read-only observation on `host`: locally if it is this box, else over SSH."
    vars_ = hosts.get(host, {}).get("vars", {})
    if host == socket.gethostname():
        cmd = ["bash", "-c", OBSERVE_COMMAND]
    else:
        target = vars_.get("ansible_host")
        if not target:
            raise RuntimeError(f"{host}: no ansible_host in the inventory")
        user = vars_.get("ansible_user", "root")
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=12"]
        key = vars_.get("ansible_ssh_private_key_file")
        if key and Path(key).expanduser().exists():
            cmd += ["-o", "IdentitiesOnly=yes", "-i", str(Path(key).expanduser())]
        cmd += [f"{user}@{target}", OBSERVE_COMMAND]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    if "@@end" not in result.stdout:
        raise RuntimeError(f"{host}: no observation returned ({result.stderr.strip()[:160] or 'no output'})")
    return result.stdout


def _linux_hosts(hosts: dict[str, dict]) -> list[str]:
    return sorted(n for n, e in hosts.items() if e["groups"] & {"production", "cloud_vms", "linux_ssh_targets"} and e["vars"].get("ansible_host"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--host", help="one inventory host")
    group.add_argument("--all", action="store_true", help="every Linux host in the inventory")
    parser.add_argument("--observed", help="read the observation from this file instead of the host (needs --host)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    hosts = _inventory_hosts()
    names = _linux_hosts(hosts) if args.all else [args.host]
    report: dict[str, dict] = {}
    unreadable = False
    for name in names:
        try:
            text = Path(args.observed).read_text(encoding="utf-8") if args.observed else collect(name, hosts)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            report[name] = {"error": str(exc)}
            unreadable = True
            continue
        found = compare(load_expected(name, hosts), parse_observed(text))
        report[name] = {"drift": [d.__dict__ for d in found]}

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for name, entry in report.items():
            if "error" in entry:
                print(f"{name:<22} UNREADABLE              {entry['error']}")
            elif not entry["drift"]:
                print(f"{name:<22} clean")
            else:
                for item in entry["drift"]:
                    print(Drift(**item).render())
    if unreadable:
        return 2
    return 1 if any(e.get("drift") for e in report.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
