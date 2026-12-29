#!/usr/bin/env python3
"Keep the `caseforge-qdrant` Docker container's image current."

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
import urllib.error
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = REPO_ROOT / "telemetry" / "qdrant-docker-update.json"

DEFAULT_CONTAINER = "caseforge-qdrant"
DEFAULT_IMAGE = "qdrant/qdrant:v1.20.2"
DEFAULT_HEALTH_TIMEOUT_S = 90.0
DEFAULT_HEALTH_INTERVAL_S = 3.0
DEFAULT_QDRANT_PORT = "6333"


def utc_now_z() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")




def _docker(args: list[str], timeout: float = 60.0, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", *args], check=check, text=True, capture_output=True, timeout=timeout
    )


def docker_inspect(target: str, timeout: float = 30.0) -> dict[str, Any] | None:
    "Runs `docker inspect <target>` (works for both a container and an"
    result = _docker(["inspect", target], timeout=timeout)
    if result.returncode != 0:
        return None
    try:
        parsed = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    if not parsed:
        return None
    return parsed[0]


def docker_pull(image_ref: str, timeout: float = 300.0) -> tuple[bool, str]:
    result = _docker(["pull", image_ref], timeout=timeout)
    if result.returncode == 0:
        return True, result.stdout.strip()[-2000:]
    return False, (result.stderr or result.stdout or "docker pull failed").strip()[:2000]


def docker_stop(name: str, timeout: float = 60.0) -> tuple[bool, str]:
    result = _docker(["stop", name], timeout=timeout)
    if result.returncode == 0:
        return True, "stopped"
    return False, (result.stderr or result.stdout or "docker stop failed").strip()[:500]


def docker_rm(name: str, timeout: float = 30.0) -> tuple[bool, str]:
    result = _docker(["rm", "-f", name], timeout=timeout)
    if result.returncode == 0:
        return True, "removed"
    return False, (result.stderr or result.stdout or "docker rm failed").strip()[:500]


def docker_run(run_args: list[str], timeout: float = 60.0) -> tuple[bool, str]:
    result = _docker(run_args, timeout=timeout)
    if result.returncode == 0:
        return True, result.stdout.strip()
    return False, (result.stderr or result.stdout or "docker run failed").strip()[:2000]


def docker_exec(name: str, cmd: str, timeout: float = 10.0) -> tuple[bool, str]:
    result = _docker(["exec", name, "bash", "-c", cmd], timeout=timeout)
    return (result.returncode == 0, result.stdout)




def image_changed(current_image_id: str | None, new_image_id: str | None) -> bool:
    "True when the container's currently-running image ID differs from"
    if not current_image_id or not new_image_id:
        return True
    return current_image_id != new_image_id


def extract_preserved_config(container_state: dict[str, Any]) -> dict[str, Any]:
    "Pulls the exact port bindings, mounts, network mode, restart policy,"
    host_config = container_state.get("HostConfig") or {}
    config_section = container_state.get("Config") or {}
    return {
        "port_bindings": host_config.get("PortBindings") or {},
        "mounts": container_state.get("Mounts") or [],
        "network_mode": host_config.get("NetworkMode") or "",
        "restart_policy": host_config.get("RestartPolicy") or {},
        "env": config_section.get("Env") or [],
    }


def build_run_args(container_name: str, image_ref: str, config: dict[str, Any]) -> list[str]:
    "Builds the full `docker run` argument list (everything after"
    args = ["run", "-d", "--name", container_name]

    restart = config.get("restart_policy") or {}
    restart_name = restart.get("Name") or ""
    if restart_name and restart_name != "no":
        if restart_name == "on-failure" and restart.get("MaximumRetryCount"):
            args += ["--restart", f"on-failure:{restart['MaximumRetryCount']}"]
        else:
            args += ["--restart", restart_name]

    network_mode = config.get("network_mode") or ""
    if network_mode:
        args += ["--network", network_mode]

    port_bindings = config.get("port_bindings") or {}
    for proto_port in sorted(port_bindings.keys()):
        container_port = proto_port.split("/")[0]
        for binding in port_bindings[proto_port] or []:
            host_ip = binding.get("HostIp") or ""
            host_port = binding.get("HostPort") or ""
            prefix = f"{host_ip}:" if host_ip else ""
            args += ["-p", f"{prefix}{host_port}:{container_port}"]

    for mount in config.get("mounts") or []:
        dest = mount.get("Destination")
        if mount.get("Type") == "volume":
            src = mount.get("Name")
        else:
            src = mount.get("Source")
        if not src or not dest:
            continue
        spec = f"{src}:{dest}"
        if mount.get("RW") is False:
            spec += ":ro"
        args += ["-v", spec]

    for env in config.get("env") or []:
        args += ["-e", env]

    args.append(image_ref)
    return args


def choose_health_check(port_bindings: dict[str, Any], container_name: str, port: str = DEFAULT_QDRANT_PORT) -> tuple[str, str]:
    "Decides how to reach the container's HTTP API from this script's own"
    binding = (port_bindings or {}).get(f"{port}/tcp")
    if binding:
        host_ip = binding[0].get("HostIp") or ""
        if not host_ip or host_ip == "0.0.0.0":
            host_ip = "127.0.0.1"
        host_port = binding[0].get("HostPort") or port
        return "http", f"http://{host_ip}:{host_port}/collections"
    return "exec", container_name


def exec_probe_command(port: str = DEFAULT_QDRANT_PORT, api_key: str = "") -> str:
    auth_header = f'\\r\\napi-key: {api_key}' if api_key else ""
    return (
        f"exec 3<>/dev/tcp/127.0.0.1/{port} && "
        f'printf "GET /collections HTTP/1.0\\r\\nHost: localhost{auth_header}\\r\\n\\r\\n" >&3 && '
        "cat <&3"
    )


def is_collections_response(body: str | None) -> bool:
    "True when `body` looks like a healthy qdrant GET /collections"
    if not body:
        return False
    lines = body.splitlines()
    if not lines or "200" not in lines[0]:
        return False
    return '"result"' in body


def is_qdrant_result_body(body: str | None) -> bool:
    "True when `body` looks like a healthy qdrant GET /collections"
    if not body:
        return False
    return '"result"' in body




def http_get(url: str, timeout: float = 5.0, api_key: str = "") -> str:
    header_args = ["-H", f"api-key: {api_key}"] if api_key else []
    result = subprocess.run(
        ["curl", "-sf", "--max-time", str(timeout), url, *header_args],
        capture_output=True, text=True, check=True,
        timeout=timeout + 15,
    )
    return result.stdout


def check_health(
    container_name: str,
    port_bindings: dict[str, Any],
    *,
    timeout_s: float = DEFAULT_HEALTH_TIMEOUT_S,
    interval_s: float = DEFAULT_HEALTH_INTERVAL_S,
    http_get_fn=http_get,
    exec_fn=docker_exec,
    sleep_fn=time.sleep,
    now_fn=time.time,
) -> dict[str, Any]:
    api_key = os.environ.get("CASEFORGE_QDRANT_API_KEY", "")
    mode, target = choose_health_check(port_bindings, container_name)
    deadline = now_fn() + timeout_s
    last_error = None
    attempts = 0
    while now_fn() < deadline:
        attempts += 1
        try:
            if mode == "http":
                body = http_get_fn(target, timeout=5.0, api_key=api_key)
                success = is_qdrant_result_body(body)
            else:
                ok, body = exec_fn(target, exec_probe_command(api_key=api_key), 10.0)
                if not ok:
                    raise RuntimeError(body.strip()[:300] if body else "docker exec failed")
                success = is_collections_response(body)
            if success:
                return {"healthy": True, "mode": mode, "target": target, "attempts": attempts}
        except (
            urllib.error.URLError,
            OSError,
            RuntimeError,
            TimeoutError,
            subprocess.CalledProcessError,
            subprocess.TimeoutExpired,
        ) as exc:
            last_error = str(exc)[:300]
        if now_fn() < deadline:
            sleep_fn(interval_s)
    return {"healthy": False, "mode": mode, "target": target, "attempts": attempts, "error": last_error}




def perform_update(
    container_name: str = DEFAULT_CONTAINER,
    image_ref: str = DEFAULT_IMAGE,
    *,
    health_timeout_s: float = DEFAULT_HEALTH_TIMEOUT_S,
    health_interval_s: float = DEFAULT_HEALTH_INTERVAL_S,
    docker_inspect_fn=docker_inspect,
    docker_pull_fn=docker_pull,
    docker_stop_fn=docker_stop,
    docker_rm_fn=docker_rm,
    docker_run_fn=docker_run,
    check_health_fn=check_health,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema": "caseforge.qdrant-docker-update.v1",
        "timestamp_utc": utc_now_z(),
        "container": container_name,
        "image_ref": image_ref,
        "ok": False,
        "changed": False,
    }

    old_state = docker_inspect_fn(container_name)
    if old_state is None:
        payload["error"] = f"container {container_name!r} not found -- nothing to update"
        return payload

    old_image_id = old_state.get("Image")
    payload["old_image_id"] = old_image_id

    pulled, pull_detail = docker_pull_fn(image_ref)
    if not pulled:
        payload["error"] = f"docker pull {image_ref} failed: {pull_detail}"
        return payload

    new_image_state = docker_inspect_fn(image_ref)
    new_image_id = (new_image_state or {}).get("Id")
    payload["new_image_id"] = new_image_id

    if not image_changed(old_image_id, new_image_id):
        payload["ok"] = True
        payload["changed"] = False
        payload["message"] = "image already current, no action taken"
        return payload

    payload["changed"] = True
    config = extract_preserved_config(old_state)
    payload["preserved_config"] = {
        "port_bindings": config["port_bindings"],
        "network_mode": config["network_mode"],
        "restart_policy": config["restart_policy"],
        "mount_count": len(config["mounts"]),
    }

    run_args = build_run_args(container_name, image_ref, config)

    stop_ok, stop_detail = docker_stop_fn(container_name)
    rm_ok, rm_detail = docker_rm_fn(container_name)
    if not rm_ok:
        payload["error"] = f"failed to remove old container before recreate: {rm_detail}"
        payload["stop_detail"] = stop_detail
        return payload

    run_ok, run_detail = docker_run_fn(run_args)
    if not run_ok:
        payload["error"] = f"docker run for new image failed: {run_detail}"
        payload["run_args"] = run_args
        rollback = _attempt_rollback(
            container_name, old_image_id, config, health_timeout_s, health_interval_s,
            docker_rm_fn, docker_run_fn, check_health_fn,
        )
        payload["rollback"] = rollback
        return payload

    health = check_health_fn(
        container_name, config["port_bindings"], timeout_s=health_timeout_s, interval_s=health_interval_s
    )
    payload["health"] = health

    if health["healthy"]:
        payload["ok"] = True
        payload["message"] = "recreated with new image, health check passed"
        return payload

    payload["error"] = "new container did not pass health check within timeout -- attempting rollback"
    rollback = _attempt_rollback(
        container_name, old_image_id, config, health_timeout_s, health_interval_s,
        docker_rm_fn, docker_run_fn, check_health_fn,
    )
    payload["rollback"] = rollback
    return payload


def _attempt_rollback(
    container_name: str,
    old_image_id: str | None,
    config: dict[str, Any],
    health_timeout_s: float,
    health_interval_s: float,
    docker_rm_fn,
    docker_run_fn,
    check_health_fn,
) -> dict[str, Any]:
    "Recreates `container_name` from `old_image_id` (still cached locally"
    if not old_image_id:
        return {"attempted": False, "reason": "no old image id recorded"}

    docker_rm_fn(container_name)
    rollback_args = build_run_args(container_name, old_image_id, config)
    run_ok, run_detail = docker_run_fn(rollback_args)
    if not run_ok:
        return {"attempted": True, "run_ok": False, "detail": run_detail}

    health = check_health_fn(
        container_name, config["port_bindings"], timeout_s=health_timeout_s, interval_s=health_interval_s
    )
    return {"attempted": True, "run_ok": True, "health": health}




def safe_relative(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def write_payload(payload: dict[str, Any], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def record_telemetry(payload: dict[str, Any], out_path: Path | None) -> None:
    try:
        sys.path.insert(0, str(REPO_ROOT / "tools"))
        from telemetry_sqlite import record_runtime_event

        record_runtime_event(
            {
                "timestamp": payload["timestamp_utc"],
                "event_name": "qdrant-docker-update",
                "runtime_label": os.getenv("CASEFORGE_RUNTIME_LABEL", ""),
                "model_label": os.getenv("CASEFORGE_MODEL_LABEL", ""),
                "command": "tools/qdrant_docker_update.py",
                "files_read": [],
                "files_written": [safe_relative(out_path)] if out_path else [],
                "metrics": {
                    "ok": payload.get("ok"),
                    "changed": payload.get("changed"),
                    "rolled_back": bool(payload.get("rollback", {}).get("attempted")),
                },
            }
        )
    except Exception:
        return


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--container", default=DEFAULT_CONTAINER)
    parser.add_argument("--image", default=DEFAULT_IMAGE)
    parser.add_argument("--health-timeout", type=float, default=DEFAULT_HEALTH_TIMEOUT_S)
    parser.add_argument("--health-interval", type=float, default=DEFAULT_HEALTH_INTERVAL_S)
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--no-write", action="store_true")
    parser.add_argument("--json", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    payload = perform_update(
        container_name=args.container,
        image_ref=args.image,
        health_timeout_s=args.health_timeout,
        health_interval_s=args.health_interval,
    )

    out_path = None if args.no_write else Path(args.out)
    if out_path:
        write_payload(payload, out_path)
        record_telemetry(payload, out_path)

    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        if payload.get("ok"):
            if payload.get("changed"):
                print(
                    f"[qdrant-docker-update] {args.container}: updated "
                    f"{payload.get('old_image_id')} -> {payload.get('new_image_id')}, health check passed"
                )
            else:
                print(f"[qdrant-docker-update] {args.container}: already current")
        else:
            print(f"[qdrant-docker-update][ERROR] {args.container}: {payload.get('error')}")
            if payload.get("rollback"):
                print(f"[qdrant-docker-update] rollback: {json.dumps(payload['rollback'])}")

    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
