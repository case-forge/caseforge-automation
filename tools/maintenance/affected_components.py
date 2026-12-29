#!/usr/bin/env python3
"Map changed files to deploy components, using deploy/components.json."
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST = REPO_ROOT / "deploy" / "components.json"
UNMAPPED = "UNMAPPED"


def load_manifest(path: Path = MANIFEST) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))["components"]


def owner_of(file: str, components: dict) -> str | None:
    "The component whose path prefix contains `file`, or None. The longest matching prefix wins."
    best, best_len = None, -1
    for name, spec in components.items():
        for prefix in spec["paths"]:
            if (file == prefix.rstrip("/") or file.startswith(prefix)) and len(prefix) > best_len:
                best, best_len = name, len(prefix)
    return best


def affected(changed: list[str], components: dict) -> tuple[list[str], list[str]]:
    "(sorted component names touched, files that sit in no component)."
    names: set[str] = set()
    unmapped: list[str] = []
    for file in (c.strip() for c in changed):
        if not file:
            continue
        owner = owner_of(file, components)
        if owner is None:
            unmapped.append(file)
        else:
            names.add(owner)
    return sorted(names), unmapped


def pytest_may_be_skipped(changed: list[str], components: dict) -> bool:
    "True only when there are changes, every one sits in a component, and every such component is pytest_coupled=false."
    names, unmapped = affected(changed, components)
    if unmapped or not names:
        return False
    return all(components[n].get("pytest_coupled", True) is False for n in names)


def deployable(names: list[str], components: dict, kind: str | None = None, auto_only: bool = True) -> list[str]:
    out = []
    for n in names:
        d = components[n].get("deploy", {})
        if d.get("kind", "none") == "none":
            continue
        if kind and d.get("kind") != kind:
            continue
        if auto_only and not d.get("auto", False):
            continue
        out.append(n)
    return out


INERT_PREFIXES = ("docs/", "tests/", ".github/")


def restart_plan(changed: list[str], components: dict) -> list[str] | None:
    "The systemd units a deploy of `changed` must restart on the production host, or None for all of them."
    units: set[str] = set()
    for file in (c.strip() for c in changed):
        if not file:
            continue
        owner = owner_of(file, components)
        if owner is None:
            if file.startswith(INERT_PREFIXES):
                continue
            return None
        deploy = components[owner].get("deploy", {})
        if deploy.get("kind") == "production":
            units.update(deploy.get("units", []))
    return sorted(units)


def _changed_from_git(base: str, head: str) -> list[str]:
    out = subprocess.run(["git", "diff", "--name-only", base, head], cwd=REPO_ROOT, check=True,
                         capture_output=True, text=True, timeout=60).stdout
    return out.splitlines()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--manifest", type=Path, default=MANIFEST)
    p.add_argument("--changed", help="file with changed paths, one per line ('-' for stdin)")
    p.add_argument("--changed-from-git", nargs=2, metavar=("BASE", "HEAD"))
    p.add_argument("--json", action="store_true", help="print {components, unmapped, pytest_may_be_skipped}")
    p.add_argument("--deployable", metavar="KIND", nargs="?", const="",
                   help="only auto-deployable components (optionally of one kind)")
    p.add_argument("--restart-plan", action="store_true", help="with --changed: print ALL, or the units to restart, one per line")
    p.add_argument("--units", metavar="COMPONENT")
    p.add_argument("--kind", metavar="COMPONENT")
    p.add_argument("--deploy-key", nargs=2, metavar=("COMPONENT", "KEY"), help="one value of the component's deploy block")
    a = p.parse_args(argv)
    comps = load_manifest(a.manifest)

    if a.deploy_key:
        name, key = a.deploy_key
        if name not in comps:
            print(f"unknown component: {name}", file=sys.stderr)
            return 2
        value = comps[name].get("deploy", {}).get(key, "")
        print(str(value).lower() if isinstance(value, bool) else value)
        return 0

    if a.units or a.kind:
        name = a.units or a.kind
        if name not in comps:
            print(f"unknown component: {name}", file=sys.stderr)
            return 2
        d = comps[name].get("deploy", {})
        print("\n".join(d.get("units", [])) if a.units else d.get("kind", "none"))
        return 0

    if a.changed_from_git:
        changed = _changed_from_git(*a.changed_from_git)
    elif a.changed:
        changed = (sys.stdin if a.changed == "-" else open(a.changed, encoding="utf-8")).read().splitlines()
    else:
        p.error("give --changed, --changed-from-git, --units or --kind")
    if a.restart_plan:
        plan = restart_plan(changed, comps)
        print("ALL" if plan is None else "\n".join(plan))
        return 0
    names, unmapped = affected(changed, comps)
    skip = pytest_may_be_skipped(changed, comps)
    if a.deployable is not None:
        names = deployable(names, comps, kind=a.deployable or None)
    if a.json:
        print(json.dumps({"components": names, "unmapped": unmapped, "pytest_may_be_skipped": skip}))
    else:
        print(" ".join(names + ([UNMAPPED] if unmapped and a.deployable is None else [])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
