#!/usr/bin/env python3
"unit_sync.py -- keep installed systemd unit files equal to the repo's deploy/systemd/."
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST = Path("deploy/ansible/group_vars/production.yml")
REPO_UNIT_DIR = Path("deploy/systemd")
DEFAULT_INSTALL_DIR = Path("/etc/systemd/system")

SYMLINK = object()

_UNIT_NAME = re.compile(r"^[A-Za-z0-9_.@-]+\.(service|timer)$")


@dataclass
class UnitSyncPlan:
    "What a comparison found. ``attention`` is non-empty when a human is needed. A unit not installed yet is"

    in_sync: list[str] = field(default_factory=list)
    to_install: list[str] = field(default_factory=list)
    not_installed: list[str] = field(default_factory=list)
    missing_in_repo: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)

    @property
    def attention(self) -> list[str]:
        return [*self.missing_in_repo, *self.refused]


def plan_unit_sync(
    managed: list[str],
    repo: Mapping[str, bytes | None],
    installed: Mapping[str, object | None],
) -> UnitSyncPlan:
    "Pure comparison. ``repo``/``installed`` map a unit name to its bytes, or None when"
    plan = UnitSyncPlan()
    for name in managed:
        if not _UNIT_NAME.match(name):
            plan.refused.append(name)
            continue
        wanted = repo.get(name)
        if wanted is None:
            plan.missing_in_repo.append(name)
            continue
        have = installed.get(name)
        if have is SYMLINK:
            plan.refused.append(name)
        elif have is None:
            plan.not_installed.append(name)
        elif have == wanted:
            plan.in_sync.append(name)
        else:
            plan.to_install.append(name)
    return plan


def load_managed_units(root: Path) -> list[str]:
    "The unit names Ansible installs. Raises on a missing, malformed or empty list."
    import yaml

    data = yaml.safe_load((root / MANIFEST).read_text(encoding="utf-8"))
    units = data.get("systemd_services_units") if isinstance(data, dict) else None
    if not isinstance(units, list) or not units or not all(isinstance(u, str) for u in units):
        raise ValueError("systemd_services_units is missing, empty or not a list of names")
    return units


def _read_repo(root: Path, names: list[str]) -> dict[str, bytes | None]:
    out: dict[str, bytes | None] = {}
    for name in names:
        path = root / REPO_UNIT_DIR / name
        out[name] = path.read_bytes() if _UNIT_NAME.match(name) and path.is_file() else None
    return out


def _read_installed(install_dir: Path, names: list[str]) -> dict[str, object | None]:
    out: dict[str, object | None] = {}
    for name in names:
        path = install_dir / name
        if not _UNIT_NAME.match(name):
            out[name] = None
        elif path.is_symlink():
            out[name] = SYMLINK
        elif path.is_file():
            out[name] = path.read_bytes()
        else:
            out[name] = None
    return out


def _install(install_dir: Path, name: str, content: bytes) -> None:
    "Atomic replace, so a crash never leaves a half-written unit."
    fd, tmp = tempfile.mkstemp(dir=install_dir, prefix=f".{name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.chmod(tmp, 0o644)
        os.replace(tmp, install_dir / name)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


RELOAD_TIMEOUT_SECONDS = 60


def run(root: Path, install_dir: Path, *, apply: bool, reload_cmd: list[str] | None = None) -> int:
    try:
        managed = load_managed_units(root)
    except (OSError, ValueError, ImportError, AttributeError) as exc:
        print(f"unit-sync: cannot read the manifest ({exc.__class__.__name__}) -- changing nothing")
        return 2
    repo = _read_repo(root, managed)
    plan = plan_unit_sync(managed, repo, _read_installed(install_dir, managed))

    for name in plan.not_installed:
        print(f"unit-sync: WARNING {name} is not installed yet -- first install is Ansible's job, not created here")
    for name in plan.missing_in_repo:
        print(f"unit-sync: ATTENTION {name} is in the manifest but not in deploy/systemd/")
    for name in plan.refused:
        print(f"unit-sync: ATTENTION {name} refused (symlink or invalid name) -- left alone")

    if plan.to_install and not apply:
        for name in plan.to_install:
            print(f"unit-sync: DRIFT {name} differs from the repo")
        print(f"unit-sync: {len(plan.to_install)} unit(s) differ; {len(plan.in_sync)} equal")
        return 1

    if plan.to_install:
        for name in plan.to_install:
            _install(install_dir, name, repo[name])
            print(f"unit-sync: installed {name}")
        cmd = reload_cmd if reload_cmd is not None else ["systemctl", "daemon-reload"]
        try:
            reloaded = subprocess.run(cmd, check=False, timeout=RELOAD_TIMEOUT_SECONDS).returncode == 0
        except subprocess.TimeoutExpired:
            print(f"unit-sync: ATTENTION daemon-reload did not finish within {RELOAD_TIMEOUT_SECONDS}s")
            return 1
        if not reloaded:
            print("unit-sync: ATTENTION daemon-reload failed")
            return 1
        print(f"unit-sync: {len(plan.to_install)} installed, daemon-reload done (no unit restarted or enabled)")
    else:
        print(f"unit-sync: {len(plan.in_sync)} unit(s) equal, nothing to install")
    return 1 if plan.attention else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--install-dir", type=Path, default=Path(os.environ.get("CASEFORGE_UNIT_INSTALL_DIR", DEFAULT_INSTALL_DIR)))
    args = parser.parse_args(argv)
    return run(args.root, args.install_dir, apply=args.apply)


if __name__ == "__main__":
    sys.exit(main())
