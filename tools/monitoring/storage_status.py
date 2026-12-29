#!/usr/bin/env python3
"Where the firm's storage goes, for the CRM Storage tab. Sizes only: never file contents, never a client file name."
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from atomic_json import atomic_write_json
from deployment_config import azure_storage_accounts

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = REPO_ROOT / "telemetry" / "storage-status.json"
BACKUP_TARGET_BYTES = 40 * 10**9
AZURE_ACCOUNTS = azure_storage_accounts()
GITHUB_REPO = "case-forge/caseforge-automation"
DU_TIMEOUT_SECONDS = 40
FOLDER_ROWS = 8
Runner = Callable[[list[str]], str]


def run_cmd(argv: list[str]) -> str:
    return subprocess.run(argv, capture_output=True, text=True, timeout=DU_TIMEOUT_SECONDS, check=True).stdout


def row(key: str, group: str, name: str, size: int | None, *, total: int | None = None, note: str = "") -> dict[str, Any]:
    "One holder of storage. ``size`` None is \"not measured\", with the reason in ``note``."
    return {
        "key": key, "group": group, "name": name,
        "bytes": size if isinstance(size, int) and size >= 0 else None,
        "total_bytes": total if isinstance(total, int) and total > 0 else None,
        "state": "ok" if isinstance(size, int) and size >= 0 else "unknown",
        "note": note,
    }


def unknown(key: str, group: str, name: str, exc: BaseException | str) -> dict[str, Any]:
    reason = exc if isinstance(exc, str) else f"Could not check ({type(exc).__name__})"
    return row(key, group, name, None, note=reason)




def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def drive_rows(drive: dict, key: str, label: str) -> list[dict[str, Any]]:
    "Live space and recycle-bin space of one Microsoft drive, from its ``quota``."
    quota = drive.get("quota") if isinstance(drive, dict) else None
    if not isinstance(quota, dict):
        return [unknown(f"{key}_live", "cloud", f"{label}, live files", "No quota reported")]
    live, deleted, total = _int(quota.get("used")), _int(quota.get("deleted")), _int(quota.get("total"))
    return [
        row(f"{key}_live", "cloud", f"{label}, live files", live, total=total),
        row(f"{key}_recycle", "cloud", f"{label}, recycle bin", deleted),
    ]


def folder_rows(children: Iterable[dict], key: str, group: str, limit: int = FOLDER_ROWS) -> list[dict[str, Any]]:
    "The biggest top-level folders, by size. Folder names at the top of a drive only: loose files (a person's own documents) are not listed."
    items = [c for c in children if isinstance(c, dict) and c.get("name") and "folder" in c and _int(c.get("size")) is not None]
    items.sort(key=lambda c: -int(c["size"]))
    return [row(f"{key}:{c['name']}", group, str(c["name"])[:80], int(c["size"])) for c in items[:limit] if int(c["size"]) > 0]


def backup_row(items: Iterable[dict]) -> dict[str, Any]:
    "The backup folder: its files added up, against the 40 GB target."
    sizes = [c.get("size") for c in items if isinstance(c, dict) and "folder" not in c]
    if any(_int(s) is None for s in sizes):
        return unknown("backup_folder", "backup", "Backup folder", "A file's size was not reported")
    return row("backup_folder", "backup", "Backup folder", sum(sizes), total=BACKUP_TARGET_BYTES, note=f"{len(sizes)} files")


def parse_df(text: str) -> tuple[int, int]:
    "``df -B1 --output=used,size /`` as (used, total)."
    parts = text.strip().splitlines()[-1].split()
    return int(parts[0]), int(parts[1])


def parse_du(text: str) -> dict[str, int]:
    "``du -sB1 a b`` lines as {path: bytes}."
    out: dict[str, int] = {}
    for line in text.splitlines():
        size, _, path = line.partition("\t")
        if size.strip().isdigit() and path:
            out[path.strip()] = int(size)
    return out


_UNITS = {"B": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


def parse_journal(text: str) -> int:
    "``journalctl --disk-usage``: \"... take up 301.8M in the file system.\"."
    match = re.search(r"take up ([\d.]+)([BKMGT])", text)
    if not match:
        raise ValueError("no size in journal output")
    return int(float(match.group(1)) * _UNITS[match.group(2)])


def parse_azure_capacity(text: str) -> int:
    "The last non-empty ``UsedCapacity`` average printed by ``az monitor metrics list -o tsv``."
    values = [ln.strip() for ln in text.splitlines() if ln.strip() and ln.strip() != "None"]
    if not values:
        raise ValueError("no capacity reported")
    return int(float(values[-1]))


def assemble(rows: list[dict[str, Any]], now: dt.datetime) -> dict[str, Any]:
    return {
        "generated_at": now.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
        "available": any(r["state"] == "ok" for r in rows),
        "note": "" if any(r["state"] == "ok" for r in rows) else "Nothing could be measured",
        "target_backup_bytes": BACKUP_TARGET_BYTES,
        "rows": rows,
    }




def microsoft_rows() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        sys.path.insert(0, str(REPO_ROOT / "tools"))
        import graph_files
        from maintenance import backup_prune

        token = graph_files.token()
        base = graph_files.GRAPH
        select = "?$top=200&$select=name,size,folder"
        for key, label, drive_id, group in (
            ("personal", "Personal OneDrive", graph_files.personal_drive_id(token), "personal_folders"),
            ("sharepoint", "SharePoint client files", graph_files.shared_drive_id(token), "sharepoint_folders"),
        ):
            try:
                out += drive_rows(graph_files.graph_json(f"{base}/drives/{drive_id}", token), key, label)
                out += folder_rows(graph_files.graph_json(f"{base}/drives/{drive_id}/root/children{select}", token)["value"], key, group)
                if key == "sharepoint":
                    inner = graph_files.graph_json(f"{base}/drives/{drive_id}/root:/Company_Data:/children{select}", token)["value"]
                    out += folder_rows(inner, "company_data", "company_data_folders")
            except Exception as exc:
                out.append(unknown(f"{key}_live", "cloud", f"{label}, live files", exc))
        try:
            out.append(backup_row(graph_files.list_children(backup_prune.backup_folder(), token)["value"]))
        except Exception as exc:
            out.append(unknown("backup_folder", "backup", "Backup folder", exc))
    except Exception as exc:
        out.append(unknown("microsoft", "cloud", "Microsoft 365", exc))
    return out


def box_rows(runner: Runner = run_cmd, repo_root: Path = REPO_ROOT) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        used, total = parse_df(runner(["df", "-B1", "--output=used,size", "/"]))
        out.append(row("server_root", "server", "Production box, whole disk", used, total=total))
    except Exception as exc:
        out.append(unknown("server_root", "server", "Production box, whole disk", exc))
    builds = sorted(glob.glob(str(repo_root / "products" / "*" / ".next*")))
    current = [p for p in builds if not p.endswith(".bak")]
    old = [p for p in builds if p.endswith(".bak")]
    places = [
        ("server_encrypted", "Encrypted data volume (client database, search index, operations database, archive)", ["/var/lib/caseforge-encrypted-data.img"]),
        ("server_builds", "Website builds in use", current),
        ("server_builds_old", "Old website builds kept as spares", old),
        ("server_products", "Application code and dependencies", [str(repo_root / "products")]),
        ("server_containers", "Containers and images", ["/var/lib/containerd", "/var/lib/docker"]),
        ("server_swap", "Swap file", ["/swapfile"]),
        ("server_mail_capture", "Raw mail capture", [str(repo_root / "artifacts" / "mail-intake")]),
        ("server_logs", "System logs", ["/var/log"]),
        ("server_apt", "Package download cache", ["/var/cache/apt"]),
    ]
    for key, name, paths in places:
        if not paths:
            out.append(row(key, "server", name, 0))
            continue
        try:
            sizes = parse_du(runner(["du", "-xsB1", *paths]))
            missing = [p for p in paths if p not in sizes]
            if missing and not sizes:
                raise FileNotFoundError("nothing found")
            out.append(row(key, "server", name, sum(sizes.values())))
        except subprocess.CalledProcessError as exc:
            sizes = parse_du(exc.stdout or "")
            out.append(row(key, "server", name, sum(sizes.values())) if sizes else unknown(key, "server", name, exc))
        except Exception as exc:
            out.append(unknown(key, "server", name, exc))
    try:
        out.append(row("server_journal", "server", "System journal", parse_journal(runner(["journalctl", "--disk-usage"]))))
    except Exception as exc:
        out.append(unknown("server_journal", "server", "System journal", exc))
    return out


def azure_rows(runner: Runner = run_cmd, have_az: Callable[[], bool] = lambda: shutil.which("az") is not None) -> list[dict[str, Any]]:
    if not have_az():
        return [unknown(f"azure:{n}", "azure", n, "Not measured: the Azure command line is not on this box") for n, _ in AZURE_ACCOUNTS]
    out: list[dict[str, Any]] = []
    broken: str | None = None
    for name, group in AZURE_ACCOUNTS:
        if broken:
            out.append(unknown(f"azure:{name}", "azure", name, broken))
            continue
        try:
            text = runner([
                "az", "monitor", "metrics", "list", "--resource", name, "--resource-group", group,
                "--resource-namespace", "Microsoft.Storage", "--resource-type", "storageAccounts",
                "--metric", "UsedCapacity", "--interval", "PT1H", "--aggregation", "Average",
                "--query", "value[0].timeseries[0].data[].average", "-o", "tsv",
            ])
            out.append(row(f"azure:{name}", "azure", name, parse_azure_capacity(text)))
        except Exception as exc:
            broken = "Not measured: this box is not allowed to read Azure storage figures" if isinstance(exc, subprocess.CalledProcessError) else f"Could not check ({type(exc).__name__})"
            out.append(unknown(f"azure:{name}", "azure", name, broken))
    return out


def github_row(token: str | None = None, opener: Callable[..., Any] = urllib.request.urlopen) -> dict[str, Any]:
    token = token if token is not None else (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "")
    if not token:
        return unknown("github_repo", "github", "GitHub repository", "Not measured: this box holds no GitHub token")
    try:
        req = urllib.request.Request(f"https://api.github.com/repos/{GITHUB_REPO}", headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
        with opener(req, timeout=20) as resp:
            size_kb = json.loads(resp.read())["size"]
        return row("github_repo", "github", "GitHub repository", int(size_kb) * 1024)
    except Exception as exc:
        return unknown("github_repo", "github", "GitHub repository", exc)


def collect(now: dt.datetime | None = None) -> dict[str, Any]:
    now = now or dt.datetime.now(dt.timezone.utc)
    return assemble([*microsoft_rows(), *box_rows(), *azure_rows(), github_row()], now)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stdout", action="store_true", help="print the snapshot; write no file")
    args = parser.parse_args(argv)
    snapshot = collect()
    if args.stdout:
        print(json.dumps(snapshot, indent=1))
    else:
        atomic_write_json(SNAPSHOT, snapshot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
