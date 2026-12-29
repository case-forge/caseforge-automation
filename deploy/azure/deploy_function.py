#!/usr/bin/env python3
"Deploy one Azure Function from its own folder."
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

REQUIRED = ("resource_group", "app", "files", "probe")


class ManifestError(ValueError):
    pass


def load_manifest(directory: Path) -> dict:
    path = Path(directory) / "deploy.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ManifestError(f"{path}: cannot read ({exc})") from exc
    missing = [k for k in REQUIRED if k not in manifest]
    if missing:
        raise ManifestError(f"{path}: missing {', '.join(missing)}")
    probe = manifest["probe"]
    if not isinstance(probe, dict) or not {"path", "method", "expect"} <= set(probe):
        raise ManifestError(f"{path}: probe needs path, method and expect")
    for name in manifest["files"]:
        if Path(name).is_absolute() or ".." in Path(name).parts:
            raise ManifestError(f"{path}: file {name!r} must stay inside the folder")
    return manifest


def build_zip(directory: Path, files: list[str], out: Path) -> Path:
    "A zip of exactly the listed files, each at its folder-relative path. A missing file is an error."
    directory = Path(directory)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in files:
            source = directory / name
            if not source.is_file():
                raise ManifestError(f"{source} does not exist")
            archive.write(source, arcname=name)
    return out


def unresolved(statuses: list[tuple[str, str]]) -> list[str]:
    "Setting names whose Key Vault reference is not Resolved ('APPSETTING_' mirrors are ignored)."
    return sorted(name for name, status in statuses if not name.startswith("APPSETTING_") and status != "Resolved")


def _az(*args: str) -> str:
    return subprocess.run(["az", *args], check=True, capture_output=True, text=True).stdout.strip()


def hostname(resource_group: str, app: str) -> str:
    return _az("resource", "show", "-g", resource_group, "-n", app, "--resource-type", "Microsoft.Web/sites",
               "--query", "properties.defaultHostName", "-o", "tsv")


def reference_statuses(resource_group: str, app: str) -> list[tuple[str, str]]:
    sub = _az("account", "show", "--query", "id", "-o", "tsv")
    url = (f"https://management.azure.com/subscriptions/{sub}/resourceGroups/{resource_group}/providers/"
           f"Microsoft.Web/sites/{app}/config/configreferences/appsettings?api-version=2022-03-01")
    rows = json.loads(_az("rest", "--method", "get", "--url", url, "--query",
                          "value[].{n:name,s:properties.status}", "-o", "json"))
    return [(row["n"], row["s"]) for row in rows]


def probe_status(host: str, probe: dict) -> int:
    request = urllib.request.Request(f"https://{host}{probe['path']}", data=b"{}" if probe["method"] != "GET" else None,
                                     method=probe["method"])
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    if len(args) != 1:
        print(__doc__)
        return 2
    directory = Path(args[0])
    try:
        manifest = load_manifest(directory)
    except ManifestError as exc:
        print(f"bad manifest: {exc}")
        return 2
    rg, app = manifest["resource_group"], manifest["app"]
    if "--check" not in argv:
        with tempfile.TemporaryDirectory() as tmp:
            try:
                archive = build_zip(directory, manifest["files"], Path(tmp) / "function.zip")
            except ManifestError as exc:
                print(f"bad manifest: {exc}")
                return 2
            subprocess.run(["az", "functionapp", "deployment", "source", "config-zip", "-g", rg, "-n", app,
                            "--src", str(archive), "--build-remote", "true", "--timeout", "400", "-o", "none"], check=True)
        print(f"deployed {len(manifest['files'])} files to {app}")
    failed = False
    bad = unresolved(reference_statuses(rg, app))
    print("key vault references: all resolved" if not bad else f"key vault references NOT resolved: {', '.join(bad)}")
    failed |= bool(bad)
    code = probe_status(hostname(rg, app), manifest["probe"])
    expected = int(manifest["probe"]["expect"])
    print(f"unsigned {manifest['probe']['method']} {manifest['probe']['path']} -> {code} (expected {expected})")
    failed |= code != expected
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
