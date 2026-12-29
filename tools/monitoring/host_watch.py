#!/usr/bin/env python3
"host_watch.py -- per-box early warning by Telegram, from the CaseForge bot."
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from atomic_json import atomic_write_json
except ImportError:
    import tempfile

    def atomic_write_json(path, data, *, indent=None, **_):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=indent)
        os.replace(tmp, path)

CONFIG_DIR = Path(os.environ.get("CASEFORGE_ALERT_DIR", Path.home() / ".config" / "caseforge-alert"))
ENV_FILE = CONFIG_DIR / "env"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "caseforge-alert"
REPEAT_MINUTES = 30
PEER_MISSES = 3

LIMITS = {
    "swap_used_pct_crit": ("crit", "swap nearly full", 90.0),
    "mem_avail_pct_crit": ("crit", "available memory critical", 5.0),
    "mem_full_avg10": ("crit", "memory stall (all tasks, 10s)", 10.0),
    "tmp_used_pct_crit": ("crit", "/tmp (RAM-backed) nearly full", 80.0),
    "tmp_used_pct_warn": ("warn", "/tmp (RAM-backed) filling", 60.0),
}
WARN_REPEAT_MINUTES = 360
SMART_TYPES = (None, "sntasmedia", "sat", "sntjmicron", "sntrealtek")


def load_env(path: Path = ENV_FILE) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.lstrip().startswith("#"):
                out[key.strip()] = value.strip().strip("'\"")
    except OSError:
        pass
    return out


sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import telegram_log
except ImportError:
    telegram_log = None


def _send(token: str, chat: str, text: str, kind: str) -> bool:
    if telegram_log is None:
        return False
    result = telegram_log.send(bot="caseforge_dev", source="host_watch.notify", kind=kind, token=token, chat_id=chat,
                               text=text, max_chars=3500, form_encoded=True)
    return bool(result.get("sent"))


THROTTLE_SECONDS = 120
_throttled = False


def _held_by_throttle(now: float) -> bool:
    try:
        return now - float((STATE_DIR / "last_sent").read_text()) < THROTTLE_SECONDS
    except (OSError, ValueError):
        return False


def notify(text: str, dry_run: bool = False, throttle: bool = True, kind: str = "alert") -> bool:
    "Send ``text``; False when unconfigured, Telegram is unreachable or the message is held by the"
    global _throttled
    _throttled = False
    if dry_run:
        print(f"[dry-run] {text}")
        return True
    if throttle and _held_by_throttle(time.time()):
        _throttled = True
        print("telegram message held: one every two minutes", file=sys.stderr)
        return False
    env = load_env()
    token = env.get("CASEFORGE_BOT_TOKEN", "")
    chat = env.get("CASEFORGE_ALERT_CHAT_ID", "")
    if not token or not chat:
        return False
    sent = _send(token, chat, text, kind)
    if sent:
        try:
            atomic_write_json(STATE_DIR / "last_sent", time.time(), indent=None)
        except OSError:
            pass
    return sent



def read_meminfo(text: str) -> dict[str, float]:
    got = {k: float(v) for k, v in re.findall(r"^(\w+):\s+(\d+)", text, re.M)}
    out: dict[str, float] = {}
    if got.get("MemTotal"):
        out["mem_avail_pct"] = 100.0 * got.get("MemAvailable", 0) / got["MemTotal"]
    if got.get("SwapTotal"):
        out["swap_used_pct"] = 100.0 * (got["SwapTotal"] - got.get("SwapFree", 0)) / got["SwapTotal"]
    return out


def read_psi(directory: Path = Path("/proc/pressure")) -> dict[str, float]:
    out: dict[str, float] = {}
    try:
        for line in (directory / "memory").read_text().splitlines():
            parts = line.split()
            if parts and parts[0] == "full":
                out["mem_full_avg10"] = float(dict(p.split("=") for p in parts[1:])["avg10"])
    except (OSError, ValueError, KeyError):
        pass
    return out


def run(cmd: list[str], timeout: int = 20) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def ci_load() -> str:
    "Short description of CI work running now, or ''."
    ps = run(["ps", "-eo", "comm,args"])
    workers = ps.count("Runner.Worker")
    pytest = len(re.findall(r"^\S*python\S*\s+.*pytest", ps, re.M))
    if not workers and not pytest:
        return ""
    return f"CI running: {workers} runner job(s), {pytest} pytest process(es)"


def top_memory() -> str:
    lines = run(["ps", "-eo", "rss,comm", "--sort=-rss"]).splitlines()[1:]
    totals: dict[str, float] = {}
    for line in lines:
        rss, _, comm = line.strip().partition(" ")
        totals[comm.strip()] = totals.get(comm.strip(), 0) + int(rss) / 1024
    top = sorted(totals.items(), key=lambda kv: -kv[1])[:3]
    return ", ".join(f"{name} {mb:.0f}MB" for name, mb in top)


OOM_PATTERN = r"low memory!|Out of memory|Killed process|oom-kill"
VICTIM_PATTERN = OOM_PATTERN + r"|sending SIG\w+ to process"
_VICTIM = re.compile(r'Killed process \d+ \(([^)]+)\)|sending SIG\w+ to process \d+ uid \d+ "([^"]+)"')


def oom_events_since(epoch: float) -> int:
    out = run(["journalctl", "--since", f"@{int(epoch)}", "--no-pager", "-q", "-g", OOM_PATTERN])
    return len([line for line in out.splitlines() if line.strip()])


def oom_victims(text: str) -> list[str]:
    "The distinct process names the kernel or earlyoom killed, in journal order."
    names = [a or b for a, b in _VICTIM.findall(text)]
    return list(dict.fromkeys(names))


def oom_victims_since(epoch: float) -> list[str]:
    return oom_victims(run(["journalctl", "--since", f"@{int(epoch)}", "--no-pager", "-q", "-g", VICTIM_PATTERN]))


def _smart(dev: str, dtype: str | None) -> dict:
    cmd = ["smartctl", "-j", "-A", "-H"] + (["-d", dtype] if dtype else []) + [dev]
    if os.geteuid() != 0:
        cmd = ["sudo", "-n"] + cmd
    try:
        return json.loads(run(cmd, timeout=15) or "{}")
    except ValueError:
        return {}


def read_drives(types: dict[str, str | None]) -> dict[str, dict[str, float]]:
    "``{\"sda\": {}}`` for every whole disk smartctl can read, plus ``\"bad\": 1.0`` when it reports a"
    out: dict[str, dict[str, float]] = {}
    for line in run(["lsblk", "-dn", "-o", "NAME,TYPE"]).splitlines():
        name, _, kind = line.partition(" ")
        if kind.strip() != "disk" or name.startswith(("zram", "loop", "ram")):
            continue
        tried = [types[name]] if name in types else list(SMART_TYPES)
        for dtype in tried:
            data = _smart(f"/dev/{name}", dtype)
            if (data.get("temperature") or {}).get("current") is None:
                continue
            types[name] = dtype
            info: dict[str, float] = {}
            nvme = data.get("nvme_smart_health_information_log") or {}
            failed = (data.get("smart_status") or {}).get("passed") is False
            spare, floor = nvme.get("available_spare"), nvme.get("available_spare_threshold")
            if failed or nvme.get("critical_warning") or (
                    spare is not None and floor is not None and spare < floor):
                info["bad"] = 1.0
            out[name] = info
            break
        else:
            types.pop(name, None)
    return out


def collect() -> dict[str, float]:
    m: dict[str, float] = {}
    try:
        m.update(read_meminfo(Path("/proc/meminfo").read_text()))
    except OSError:
        pass
    m.update(read_psi())
    from monitoring import disk_space

    root = disk_space.usage("/")
    m["disk_used_pct"] = root.used_pct
    m["disk_free_gb"] = root.available / 1e9
    try:
        if os.stat("/tmp").st_dev != os.stat("/").st_dev:
            m["tmp_used_pct"] = disk_space.used_pct("/tmp")
    except OSError:
        pass
    return m



def evaluate(metrics: dict[str, float]) -> dict[str, tuple[str, str]]:
    "``{alert_key: (severity, message)}`` for every limit breached; a metric over its red limit"
    found: dict[str, tuple[str, str]] = {}
    for key, (severity, label, limit) in LIMITS.items():
        metric = key.removesuffix("_crit").removesuffix("_warn")
        value = metrics.get(metric)
        if value is not None and (value <= limit if key.startswith("mem_avail") else value >= limit):
            if severity == "warn" and f"{metric}_crit" in found:
                continue
            found[key] = (severity, f"{label}: {value:.0f}% (limit {limit:g})")
    for key in metrics:
        if key.startswith("drive_bad:"):
            dev = key.split(":", 1)[1]
            found[f"drive_bad:{dev}"] = ("crit", f"drive {dev} reports a SMART failure, critical warning or exhausted spare area")
    return found


DISK_FIRST_PCT = 70
DISK_BAND_WIDTH = 5
DISK_HYSTERESIS = 3.0


def disk_band(pct: float) -> int:
    "0 below 70%, else the lower edge of the 5-point band (70, 75 ... 95; 100 at 100%)."
    if pct < DISK_FIRST_PCT:
        return 0
    return min(100, int(pct // DISK_BAND_WIDTH) * DISK_BAND_WIDTH)


def disk_band_step(state: dict, used_pct: float, free_gb: float) -> list[str]:
    "Root-disk alerts: one message when the used% enters a different band, none otherwise."
    last = int(state.get("disk_band", 0))
    up, down = disk_band(used_pct), disk_band(used_pct + DISK_HYSTERESIS)
    if up > last:
        new, arrow = up, "^ UP"
    elif down < last:
        new, arrow = down, "v DOWN"
    else:
        return []
    state["disk_band"] = new
    where = f"{new}%" if new else f"below {DISK_FIRST_PCT}%"
    return [f"{arrow} {where}  root disk: {used_pct:.1f}% used, {free_gb:.0f} GB free"]


def step(state: dict, current: dict[str, tuple[str, str]], now: float) -> tuple[list[str], list[str]]:
    "Advance ``state['alerts']``; return (messages to send, recovered keys)."
    alerts = state.setdefault("alerts", {})
    send: list[str] = []
    for key, (severity, message) in current.items():
        entry = alerts.setdefault(key, {"seen": 0, "sent": 0.0})
        entry["seen"] += 1
        every = (REPEAT_MINUTES if severity == "crit" else WARN_REPEAT_MINUTES) * 60
        if now - entry["sent"] >= every:
            entry["sent"] = now
            send.append(f"{'🔴' if severity == 'crit' else '🟠'} {message}")
    recovered = [key for key in alerts if key not in current]
    for key in recovered:
        del alerts[key]
    return send, recovered



def load_state(name: str) -> dict:
    try:
        return json.loads((STATE_DIR / f"{name}.json").read_text())
    except (OSError, ValueError):
        return {}


def save_state(name: str, state: dict) -> None:
    atomic_write_json(STATE_DIR / f"{name}.json", state, indent=None)


def cmd_local(dry_run: bool) -> int:
    host = socket.gethostname()
    now = time.time()
    state = load_state("local")
    metrics = collect()
    types = state.setdefault("smart_types", {})
    for name, info in read_drives(types).items():
        if info.get("bad"):
            metrics[f"drive_bad:{name}"] = 1.0
    current = evaluate(metrics)
    messages, _ = step(state, current, now)
    band_before = state.get("disk_band", 0)
    if "disk_used_pct" in metrics:
        messages += disk_band_step(state, metrics["disk_used_pct"], metrics.get("disk_free_gb", 0.0))

    window_start = state.get("last_run", now - 60)
    ooms = oom_events_since(window_start)
    if ooms:
        killed = oom_victims_since(window_start)
        messages.append(
            f"🔴 OOM killer active: {ooms} kill/low-memory event(s) in the last minute"
            + (f" (killed: {', '.join(killed)})" if killed else "")
        )
    state["last_run"] = now

    if messages:
        context = " | ".join(x for x in (ci_load(), f"top memory: {top_memory()}") if x)
        text = f"{host}\n" + "\n".join(messages) + (f"\n{context}" if context else "")
        if notify(text, dry_run):
            save_state("local", state)
            return 0
        if not _throttled:
            print("telegram send failed or unconfigured", file=sys.stderr)
        state["last_run"] = window_start
        state["disk_band"] = band_before
        for entry in state.get("alerts", {}).values():
            entry["sent"] = 0.0
        save_state("local", state)
        return 0 if _throttled else 1
    save_state("local", state)
    return 0


def ssh_banner_ok(addr: str, port: int, timeout: float = 8.0) -> bool:
    try:
        with socket.create_connection((addr, port), timeout=timeout) as conn:
            conn.settimeout(timeout)
            return conn.recv(64).startswith(b"SSH-")
    except OSError:
        return False


def http_ok(url: str, timeout: float = 10.0) -> bool:
    "True when the URL answers with a status below 500 (redirects followed). Any connection error,"
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "caseforge-watch"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status < 500
    except urllib.error.HTTPError as e:
        return e.code < 500
    except (urllib.error.URLError, OSError, ValueError):
        return False


def cmd_peer(hosts: list[str], dry_run: bool, urls=()) -> int:
    state = load_state("peer")
    misses = state.setdefault("misses", {})
    messages: list[str] = []
    for spec in hosts:
        name, _, target = spec.partition("=")
        addr, _, port = target.partition(":")
        if ssh_banner_ok(addr, int(port or 22)):
            misses[name] = 0
        else:
            misses[name] = misses.get(name, 0) + 1
            if misses[name] == PEER_MISSES:
                messages.append(f"🔴 {name} has not answered an SSH banner for {PEER_MISSES} checks "
                                f"(down, frozen or unreachable)")
            elif misses[name] > PEER_MISSES and misses[name] % REPEAT_MINUTES == 0:
                messages.append(f"🔴 {name} still silent ({misses[name]} checks)")
    for spec in urls:
        name, _, url = spec.partition("=")
        key = "url:" + name
        if http_ok(url):
            misses[key] = 0
        else:
            misses[key] = misses.get(key, 0) + 1
            if misses[key] == PEER_MISSES:
                messages.append(f"🔴 {name} did not answer over HTTPS for {PEER_MISSES} checks "
                                f"(the site or its tunnel is down)")
            elif misses[key] > PEER_MISSES and misses[key] % REPEAT_MINUTES == 0:
                messages.append(f"🔴 {name} still not answering ({misses[key]} checks)")
    if messages and not notify(f"{socket.gethostname()} watching:\n" + "\n".join(messages), dry_run):
        if not _throttled:
            print("telegram send failed or unconfigured", file=sys.stderr)
        for name in misses:
            misses[name] = min(misses[name], PEER_MISSES - 1) if misses[name] >= PEER_MISSES else misses[name]
        save_state("peer", state)
        return 0 if _throttled else 1
    save_state("peer", state)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=("local", "peer", "test"))
    parser.add_argument("--host", action="append", default=[], help="peer mode: name=addr[:port]")
    parser.add_argument("--url", action="append", default=[], help="peer mode: name=https://...")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.mode == "local":
        return cmd_local(args.dry_run)
    if args.mode == "peer":
        if not args.host and not args.url:
            parser.error("peer mode needs at least one --host or --url")
        return cmd_peer(args.host, args.dry_run, args.url)
    return 0 if notify(f"✅ {socket.gethostname()}: CaseForge alerts are connected", args.dry_run, throttle=False, kind="test") else 1


if __name__ == "__main__":
    sys.exit(main())
