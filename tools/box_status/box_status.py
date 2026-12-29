#!/usr/bin/env python3

from __future__ import annotations

import json
import os
import re
import socket
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from atomic_json import atomic_write_json

def _load_env_file() -> None:
    path = Path(os.environ.get("BOX_STATUS_ENV_FILE") or Path.home() / ".config" / "box-status" / "env")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("BOX_STATUS_") and value.strip():
            os.environ.setdefault(key, value.strip())


_load_env_file()

REPO = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()).resolve()
CACHE_DIR = Path(os.environ.get("BOX_STATUS_CACHE_DIR") or Path.home() / ".cache" / "box-status")
CI_CACHE_PATH = CACHE_DIR / f"{REPO.name}-ci.json"

PROD_SSH_HOST = os.environ.get("BOX_STATUS_PROD_HOST", "")
PROD_REPO_PATH = os.environ.get("BOX_STATUS_PROD_REPO", "")
PROD_OWN_HOSTNAME = os.environ.get("BOX_STATUS_PROD_HOSTNAME", "")
PROD_LABEL = os.environ.get("BOX_STATUS_PROD_LABEL", "Production")
LOCAL_LABEL = PROD_LABEL if PROD_OWN_HOSTNAME and socket.gethostname() == PROD_OWN_HOSTNAME else os.environ.get("BOX_STATUS_LOCAL_LABEL", "Caseforge")
PROD_DISK_PATH = os.environ.get("BOX_STATUS_PROD_DISK_PATH", "/root")
PROD_DEPLOY_LOCK = os.environ.get("BOX_STATUS_PROD_DEPLOY_LOCK", "")

def _origin_slug() -> str:
    try:
        url = subprocess.run(["git", "-C", str(REPO), "remote", "get-url", "origin"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    parts = url.removesuffix(".git").replace(":", "/").rsplit("/", 2)
    return "/".join(parts[-2:]) if len(parts) >= 2 else ""


ACTIONS_REPOS = [r.strip() for r in os.environ.get("BOX_STATUS_CI_REPOS", "").split(",") if r.strip()] or [s for s in [_origin_slug()] if s]
ACTIONS_CACHE_PATH = CACHE_DIR / "actions.json"
ACTIONS_CACHE_TTL_SECONDS = 45


def _run(args: list[str], timeout: float = 5.0) -> str:
    try:
        completed = subprocess.run(
            args, cwd=str(REPO), capture_output=True, text=True, timeout=timeout
        )
        return completed.stdout.strip() if completed.returncode == 0 else ""
    except Exception:
        return ""


def _current_branch() -> str:
    return _run(["git", "branch", "--show-current"]) or "main"


def _git_lines() -> list[str]:
    lines: list[str] = []

    branch = _current_branch()
    unpushed = _unpushed_count(_run(["git", "cherry", f"origin/{branch}", "HEAD"]))
    if unpushed:
        lines.append(f"Git: {unpushed} local commit(s) not on origin/{branch}")
    return lines


def _unpushed_count(cherry_output: str) -> int:
    return sum(1 for line in cherry_output.splitlines() if line.startswith("+"))


CI_CACHE_TTL_SECONDS = 600
REFRESH_GUARD_SECONDS = 60


def _read_cache(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_cache(path: Path, data: dict) -> None:
    try:
        atomic_write_json(path, data, indent=None)
    except Exception:
        pass


def _spawn_refresh(kind: str, path: Path, cache: dict, now: float) -> None:
    if now - float(cache.get("refreshing_at") or 0) < REFRESH_GUARD_SECONDS:
        return
    _write_cache(path, {**cache, "refreshing_at": now})
    try:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--refresh", kind],
            cwd=str(REPO), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except Exception:
        pass


def _ci_verdict(rows: list[dict]) -> dict | None:
    for row in rows:
        if row.get("status") == "completed" and row.get("conclusion") not in ("cancelled", "skipped", "", None):
            return row
    return None


def _ci_lines() -> list[str]:
    branch = _current_branch()
    now = time.time()
    cache = _read_cache(CI_CACHE_PATH)
    fresh = now - float(cache.get("checked_at") or 0) < CI_CACHE_TTL_SECONDS
    if cache.get("branch") != branch or not fresh:
        _spawn_refresh("ci", CI_CACHE_PATH, cache, now)
    rows = cache.get("rows") if cache.get("branch") == branch else None
    if rows is None:
        return []

    verdict = _ci_verdict(rows)
    if not verdict or verdict.get("conclusion") == "success":
        return []
    newest_running = bool(rows) and rows[0].get("status") != "completed"
    suffix = "; a newer run is in progress" if newest_running else ""
    return [f"CI: {branch} last verdict {verdict.get('conclusion')} on {str(verdict.get('headSha'))[:8]}{suffix}"]


def _ci_refresh() -> None:
    branch = _current_branch()
    raw = _run(
        ["gh", "run", "list", "--branch", branch, "--limit", "10",
         "--json", "conclusion,status,headSha"],
        timeout=6.0,
    )
    try:
        rows = json.loads(raw) if raw else None
    except Exception:
        rows = None
    if rows is None:
        cache = _read_cache(CI_CACHE_PATH)
        cache.pop("refreshing_at", None)
        _write_cache(CI_CACHE_PATH, cache)
        return
    _write_cache(CI_CACHE_PATH, {"branch": branch, "checked_at": time.time(), "rows": rows})


def _parse_ts(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _median_duration(rows: list[dict], workflow: str) -> float | None:
    spans = []
    for row in rows:
        if row.get("name") != workflow or row.get("status") != "completed" or row.get("conclusion") != "success":
            continue
        start, end = _parse_ts(row.get("startedAt")), _parse_ts(row.get("updatedAt"))
        if start and end and end > start:
            spans.append(end - start)
    return statistics.median(spans[:10]) if len(spans) >= 3 else None


def _fmt_minutes(seconds: float) -> str:
    return f"{max(1, round(seconds / 60))}m"


def _retired_runners() -> frozenset[str]:
    try:
        path = Path(__file__).resolve().parents[2] / "runtime-data" / "retired-ci-runners.json"
        return frozenset(str(n) for n in json.loads(path.read_text(encoding="utf-8")).get("runners", []))
    except (OSError, ValueError, AttributeError):
        return frozenset()


def _actions_report(repo: str, rows: list[dict], runners: list[dict], now: float) -> str | None:
    running = [r for r in rows if r.get("status") == "in_progress"]
    queued = [r for r in rows if r.get("status") in ("queued", "waiting", "pending")]
    if not running and not queued:
        return None
    parts = []
    for run in running:
        started = _parse_ts(run.get("startedAt")) or now
        elapsed = max(0.0, now - started)
        median = _median_duration(rows, run.get("name", ""))
        label = f"{run.get('name')} ({run.get('headBranch')})"
        if median is None:
            parts.append(f"{label} {_fmt_minutes(elapsed)} in")
        elif elapsed <= median:
            parts.append(f"{label} {_fmt_minutes(elapsed)} in, ~{_fmt_minutes(median - elapsed)} left")
        else:
            parts.append(f"{label} {_fmt_minutes(elapsed)} in, over its usual {_fmt_minutes(median)}")
    if queued:
        oldest = min((_parse_ts(r.get("createdAt")) or now) for r in queued)
        parts.append(f"{len(queued)} queued (oldest waiting {_fmt_minutes(now - oldest)})")
    busy = [r.get("name", "?") for r in runners if r.get("busy")]
    retired = _retired_runners()
    offline = [r.get("name", "?") for r in runners if r.get("status") != "online" and r.get("name") not in retired]
    suffix = ""
    if busy:
        suffix += f" on {', '.join(busy)}"
    if offline:
        suffix += f" [runner offline: {', '.join(offline)}]"
    return f"CI {repo.split('/')[-1]}: " + "; ".join(parts) + suffix


def _actions_lines() -> list[str]:
    if not ACTIONS_REPOS:
        return []
    now = time.time()
    cache = _read_cache(ACTIONS_CACHE_PATH)
    if not cache.get("checked_at") or now - float(cache["checked_at"]) >= ACTIONS_CACHE_TTL_SECONDS:
        _spawn_refresh("actions", ACTIONS_CACHE_PATH, cache, now)
    repos = cache.get("repos") if isinstance(cache.get("repos"), dict) else {}
    lines = []
    for repo in ACTIONS_REPOS:
        entry = repos.get(repo) or {}
        line = _actions_report(repo, entry.get("runs") or [], entry.get("runners") or [], now)
        if line:
            lines.append(line)
    return lines


def _actions_refresh() -> None:
    repos: dict = {}
    for repo in ACTIONS_REPOS:
        raw = _run(
            ["gh", "run", "list", "-R", repo, "--limit", "40", "--json",
             "name,status,conclusion,startedAt,updatedAt,createdAt,headBranch,event"],
            timeout=10.0,
        )
        try:
            runs = json.loads(raw) if raw else None
        except Exception:
            runs = None
        if runs is None:
            continue
        runners_raw = _run(
            ["gh", "api", f"repos/{repo}/actions/runners", "--jq",
             "[.runners[]|{name,status,busy}]"],
            timeout=10.0,
        )
        try:
            runners = json.loads(runners_raw) if runners_raw else []
        except Exception:
            runners = []
        repos[repo] = {"runs": runs, "runners": runners}
    _write_cache(ACTIONS_CACHE_PATH, {"checked_at": time.time(), "repos": repos})


PROD_CACHE_PATH = CACHE_DIR / f"{REPO.name}-prod.json"
PROD_CACHE_TTL_SECONDS = 900


def _prod_deploy_lines() -> list[str]:
    import socket

    if not (PROD_SSH_HOST and PROD_REPO_PATH):
        return []
    if socket.gethostname() == PROD_OWN_HOSTNAME:
        return []

    now = time.time()
    cache = _read_cache(PROD_CACHE_PATH)
    if not cache.get("checked_at") or now - float(cache["checked_at"]) >= PROD_CACHE_TTL_SECONDS:
        _spawn_refresh("prod", PROD_CACHE_PATH, cache, now)
    behind = cache.get("behind")
    lines = [f"{PROD_LABEL}: {behind} commit(s) behind origin/main"] if behind else []
    held = held_deploy_line(now)
    if held:
        lines.append(held)
    disk = cache.get("disk")
    if isinstance(disk, dict) and _disk_is_notable(disk.get("used_pct"), disk.get("free_gb")):
        lines.append(f"{PROD_LABEL} disk: {disk['used_pct']:.0f}% used, {disk['free_gb']:.1f} GB free")
    return lines


DISK_USED_PCT_ALERT = 70
DISK_FREE_GB_ALERT = 5.0


def _disk_is_notable(used_pct, free_gb) -> bool:
    if not isinstance(used_pct, (int, float)) or not isinstance(free_gb, (int, float)):
        return False
    return used_pct >= DISK_USED_PCT_ALERT or free_gb <= DISK_FREE_GB_ALERT


def _is_hex(text: str) -> bool:
    try:
        int(text, 16)
    except ValueError:
        return False
    return True


def _parse_prod_probe(raw: str) -> tuple[str | None, dict | None]:
    head: str | None = None
    disk: dict | None = None
    for line in raw.splitlines():
        line = line.strip()
        if len(line) == 40 and _is_hex(line):
            head = line
            continue
        parts = line.split()
        if len(parts) >= 6 and parts[4].endswith("%") and parts[1].isdigit() and parts[3].isdigit():
            try:
                disk = {
                    "used_pct": float(parts[4].rstrip("%")),
                    "free_gb": int(parts[3]) * 1024 / 1_000_000_000,
                }
            except ValueError:
                pass
    return head, disk


DEPLOY_CACHE_PATH = CACHE_DIR / f"{REPO.name}-deploy.json"
DEPLOY_CACHE_TTL_SECONDS = 60
STALE_AFTER_SECONDS = 180


def _deploy_watched() -> bool:
    return bool(PROD_SSH_HOST and PROD_REPO_PATH and PROD_DEPLOY_LOCK)


def _deploy_refresh() -> None:
    if not _deploy_watched():
        return
    probe = (
        f"L={PROD_REPO_PATH}/{PROD_DEPLOY_LOCK}; if [ -f $L ] && ! flock -n $L -c true; then echo DEPLOY_RUNNING; else echo DEPLOY_IDLE; fi; "
        f"S={PROD_REPO_PATH}/telemetry/deploy-status.json; [ -f $S ] && echo DEPLOY_STATUS $(cat $S)"
    )
    raw = _run(["ssh", "-o", "ConnectTimeout=4", "-o", "BatchMode=yes", PROD_SSH_HOST, probe], timeout=6.0)
    state = "running" if "DEPLOY_RUNNING" in raw.split() else "idle" if "DEPLOY_IDLE" in raw.split() else "unknown"
    _write_cache(DEPLOY_CACHE_PATH, {"checked_at": time.time(), "state": state, "status": _parse_deploy_status(raw)})


def _parse_deploy_status(raw: str) -> dict:
    for line in raw.splitlines():
        if line.startswith("DEPLOY_STATUS "):
            try:
                found = json.loads(line[len("DEPLOY_STATUS "):])
            except ValueError:
                return {}
            return {k: str(found.get(k) or "")[:120] for k in ("stage", "detail", "commit", "started", "at")} if isinstance(found, dict) else {}
    return {}


def deploy_stage() -> str:
    status = _read_cache(DEPLOY_CACHE_PATH).get("status") or {}
    stage, detail, commit = (str(status.get(k) or "") for k in ("stage", "detail", "commit"))
    if not stage:
        return ""
    return " ".join(part for part in (stage, detail if stage in ("building", "restarting", "verifying", "held") else "")if part) + (f", commit {commit[:9]}" if commit else "")


def held_deploy_line(now: float) -> str:
    if not _deploy_watched():
        return ""
    _deploy_state(now)
    status = _read_cache(DEPLOY_CACHE_PATH).get("status") or {}
    if str(status.get("stage") or "") != "held":
        return ""
    detail = str(status.get("detail") or "").strip()
    return f"{PROD_LABEL} deploy is HELD ({detail or 'a held path changed'}). Nothing deploys until a person runs, on production: bash tools/run-production-deploy.sh"


def _deploy_state(now: float) -> tuple[str, float | None]:
    if not _deploy_watched():
        return "not watched", None
    cache = _read_cache(DEPLOY_CACHE_PATH)
    checked = float(cache.get("checked_at") or 0)
    if not checked or now - checked >= DEPLOY_CACHE_TTL_SECONDS:
        _spawn_refresh("deploy", DEPLOY_CACHE_PATH, cache, now)
    return (str(cache.get("state") or "unknown") if checked else "unknown"), (now - checked if checked else None)


def _prod_refresh() -> None:
    raw = _run(
        ["ssh", "-o", "ConnectTimeout=4", "-o", "BatchMode=yes", PROD_SSH_HOST,
         f"git -C {PROD_REPO_PATH} rev-parse HEAD; df -Pk {PROD_DISK_PATH} | tail -n 1"],
        timeout=6.0,
    )
    prod_head, disk = _parse_prod_probe(raw)
    behind: int | None = None
    if prod_head:
        count = _run(["git", "rev-list", "--count", f"{prod_head}..origin/main"], timeout=5.0)
        if not count.isdigit():
            _run(["git", "fetch", "origin", "main", "--quiet"], timeout=8.0)
            count = _run(["git", "rev-list", "--count", f"{prod_head}..origin/main"], timeout=5.0)
        if count.isdigit():
            behind = int(count)
    _write_cache(PROD_CACHE_PATH, {"checked_at": time.time(), "behind": behind, "disk": disk})


CHECKOUT_CACHE_PATH = CACHE_DIR / f"{REPO.name}-checkout.json"
PROJECT_HOOKS_DIR = REPO / ".claude" / "hooks"


def _load_checkout_guard():
    if not (PROJECT_HOOKS_DIR / "_checkout_guard.py").exists():
        return None
    if str(PROJECT_HOOKS_DIR) not in sys.path:
        sys.path.insert(0, str(PROJECT_HOOKS_DIR))
    import _checkout_guard as guard

    return guard


def _checkout_lines() -> list[str]:
    try:
        guard = _load_checkout_guard()
        if guard is None:
            return []
        marker = getattr(guard, "FETCH_MARKER", None)
        ttl = float(getattr(guard, "FETCH_TTL_SECONDS", 120))
        now = time.time()
        if marker is None or not marker.exists() or now - marker.stat().st_mtime >= ttl:
            _spawn_refresh("checkout", CHECKOUT_CACHE_PATH, _read_cache(CHECKOUT_CACHE_PATH), now)
        behind, ahead = _drift_counts()
    except Exception:
        return []
    parts = ([f"{behind} commit(s) behind"] if behind else []) + ([f"{ahead} commit(s) ahead"] if ahead else [])
    return [f"{LOCAL_LABEL}: {', '.join(parts)} origin/main"] if parts else []


def _drift_counts() -> tuple[int, int]:
    behind = _run(["git", "rev-list", "--count", "HEAD..origin/main"])
    return (int(behind) if behind.isdigit() else 0), _unpushed_count(_run(["git", "cherry", "origin/main", "HEAD"]))


def _checkout_refresh() -> None:
    try:
        guard = _load_checkout_guard()
        if guard is not None:
            guard.fetch_main()
    except Exception:
        pass
    _write_cache(CHECKOUT_CACHE_PATH, {"checked_at": time.time()})


def _main_is_red(runs: list[dict]) -> bool:
    seen: set[str] = set()
    for run in runs:
        name = str(run.get("name") or "")
        if run.get("headBranch") != "main" or run.get("status") != "completed" or name in seen:
            continue
        if run.get("conclusion") in ("cancelled", "skipped", "", None):
            continue
        seen.add(name)
        if run.get("conclusion") != "success":
            return True
    return False


def _gate_count(proc: Path = Path("/proc")) -> int:
    count = 0
    try:
        entries = list(proc.iterdir())
    except OSError:
        return 0
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            argv = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if len(argv) >= 2 and Path(argv[0].decode(errors="ignore")).name in ("bash", "sh") and argv[1].decode(errors="ignore").endswith("pre_push_gate.sh"):
            count += 1
    return count


def _gate_lines() -> list[str]:
    n = _gate_count()
    return [f"pre-push gate: {n} running or waiting (one runs at a time, about 4 minutes each)"] if n else []


def lock_verdict(who: str = "", now: float | None = None) -> dict:
    import merge_deploy_lock

    now = time.time() if now is None else now
    ages: list[float] = []
    stale: list[str] = []

    def note(label: str, age: float | None) -> None:
        if age is None:
            stale.append(f"{label} has not been checked yet")
        else:
            ages.append(age)
            if age > STALE_AFTER_SECONDS:
                stale.append(f"{label} was last checked {merge_deploy_lock.minutes(age)} ago")

    actions = _read_cache(ACTIONS_CACHE_PATH)
    if ACTIONS_REPOS:
        note("CI", now - float(actions["checked_at"]) if actions.get("checked_at") else None)
    runs = [run for entry in (actions.get("repos") or {}).values() for run in (entry.get("runs") or [])]
    state, deploy_age = _deploy_state(now)
    if state != "not watched":
        note("production's deploy job", deploy_age)
    return merge_deploy_lock.verdict(
        who=who,
        prod_deploy_running=state == "running",
        main_red=_main_is_red(runs),
        ci_lines=[*_gate_lines(), *_actions_lines()],
        stale=stale,
        age_seconds=max(ages) if ages else None,
        now=now,
    )


def refresh_now(timeout: float = 9.0) -> None:
    import threading

    workers = [threading.Thread(target=fn, daemon=True) for fn in (_deploy_refresh, _actions_refresh)]
    for worker in workers:
        worker.start()
    deadline = time.time() + timeout
    for worker in workers:
        worker.join(max(0.0, deadline - time.time()))


def _lock_lines() -> list[str]:
    try:
        import merge_deploy_lock

        line = merge_deploy_lock.canary_line(lock_verdict())
        return [line] if line else []
    except Exception:
        return []


def _hook_session() -> str:
    import select

    try:
        if sys.stdin is None or sys.stdin.isatty() or not select.select([sys.stdin], [], [], 0.5)[0]:
            return ""
        return str(json.loads(sys.stdin.read() or "{}").get("session_id") or "")
    except Exception:
        return ""


REPEAT_AFTER_S = 1800


def _already_said(session: str, lines: list[str]) -> bool:
    path = CACHE_DIR / f"{REPO.name}-said-{session}.json"
    if not lines:
        path.unlink(missing_ok=True)
        return True
    if not session:
        return False
    shape = [re.sub(r"\d+", "#", line) for line in lines]
    try:
        said = json.loads(path.read_text(encoding="utf-8"))
        if said.get("shape") == shape and time.time() - float(said.get("at", 0)) < REPEAT_AFTER_S:
            return True
    except (OSError, ValueError):
        pass
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, {"shape": shape, "at": time.time()})
    except OSError:
        pass
    return False


def _pytest_workers() -> int:
    ppids: dict[int, int] = {}
    pytest_pids: set[int] = set()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text(encoding="utf-8")
            ppids[int(entry.name)] = int(stat.rsplit(")", 1)[1].split()[1])
            argv = (entry / "cmdline").read_bytes().split(b"\0")
            if argv[0].endswith(b"pytest") or b"pytest" in argv[1:4]:
                pytest_pids.add(int(entry.name))
        except (OSError, ValueError, IndexError):
            continue
    return sum(1 for pid, ppid in ppids.items() if ppid in pytest_pids and pid not in pytest_pids)


def _cpu_busy_pct(interval: float = 0.3) -> float:

    def sample() -> tuple[int, int]:
        fields = [int(v) for v in Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()[1:]]
        return sum(fields), fields[3] + fields[4]

    total1, idle1 = sample()
    time.sleep(interval)
    total2, idle2 = sample()
    return 100.0 * (1 - (idle2 - idle1) / (total2 - total1)) if total2 > total1 else 0.0


def _load_line(load1: float, n_cpu: int) -> str:
    if 100.0 * load1 / n_cpu < 85:
        return ""
    workers = _pytest_workers()
    if 100.0 * max(load1 - workers, 0.0) / n_cpu < 85:
        return ""
    try:
        busy = f", CPU {_cpu_busy_pct():.0f}% busy"
    except (OSError, ValueError, IndexError):
        busy = ""
    ci = f"; {workers} of them CI test workers" if workers else ""
    return f"{LOCAL_LABEL} queue: {load1:.0f} tasks running or waiting on {n_cpu} cores{busy}{ci} (a queue length, not CPU %)"


def _resource_lines() -> list[str]:
    lines: list[str] = []
    try:
        from monitoring import disk_space

        disk = disk_space.usage(REPO)
        free_bytes = disk.available
        used_pct = disk.used_pct
        if used_pct >= 85 or free_bytes <= 20_000_000_000:
            lines.append(f"{LOCAL_LABEL} disk: {used_pct:.0f}% used, {free_bytes / 1_000_000_000:.0f} GB free")
    except OSError:
        pass
    try:
        meminfo = Path("/proc/meminfo").read_text(encoding="utf-8")
        total_kb = avail_kb = 0
        for line in meminfo.splitlines():
            if line.startswith("MemTotal:"):
                total_kb = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                avail_kb = int(line.split()[1])
        if total_kb and avail_kb:
            avail_pct = 100.0 * avail_kb / total_kb
            if avail_pct <= 15:
                lines.append(
                    f"{LOCAL_LABEL} memory: {avail_kb / 1_000_000:.1f} GB / {total_kb / 1_000_000:.1f} GB available"
                )
    except OSError:
        pass
    try:
        line = _load_line(os.getloadavg()[0], os.cpu_count() or 1)
        if line:
            lines.append(line)
    except OSError:
        pass
    try:
        raw = _run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            timeout=3.0,
        )
        if raw:
            util_s, mem_used_s, mem_total_s = (p.strip() for p in raw.splitlines()[0].split(","))
            util, mem_used, mem_total = int(util_s), int(mem_used_s), int(mem_total_s)
            mem_pct = 100.0 * mem_used / mem_total if mem_total else 0.0
            if util >= 90 or mem_pct >= 90:
                lines.append(
                    f"{LOCAL_LABEL} GPU: {util}% util, {mem_used / 1000:.1f}/{mem_total / 1000:.1f} GB VRAM"
                )
    except (OSError, ValueError, IndexError):
        pass
    return lines


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--refresh":
        {"ci": _ci_refresh, "prod": _prod_refresh, "actions": _actions_refresh, "checkout": _checkout_refresh, "deploy": _deploy_refresh}.get(sys.argv[2], lambda: None)()
        return 0
    session = _hook_session()
    try:
        import merge_deploy_lock

        merge_deploy_lock.release_session(session)
    except Exception:
        pass
    lines: list[str] = [*_lock_lines(), *_git_lines(), *_checkout_lines(), *_ci_lines(), *_actions_lines(), *_prod_deploy_lines(), *_resource_lines()]
    if _already_said(session, lines):
        return 0
    message = f"[Box status: {_origin_slug().rsplit('/', 1)[-1] or REPO.name} ({_current_branch()})]\n" + "\n".join(f"- {line}" for line in lines)
    print(json.dumps({"systemMessage": message}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
