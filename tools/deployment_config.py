from __future__ import annotations

import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = REPO_ROOT / "profile" / "deployment.schema.json"
DEFAULT_PATH = REPO_ROOT / "profile" / "deployment.yaml"
ENV_VAR = "CASEFORGE_DEPLOYMENT_CONFIG"

_TAILNET_V4 = re.compile(r"^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}$")


class DeploymentError(ValueError):
    pass


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(v) for v in value)
    return value


@dataclass(frozen=True)
class DeploymentConfig:
    fleet: Mapping[str, Any]
    tailnet: Mapping[str, Any]
    azure: Mapping[str, Any]
    cloudflare: Mapping[str, Any]
    telegram: Mapping[str, Any]
    units: Mapping[str, Any]
    source: str


def load_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def validate(data: Any) -> None:
    try:
        import jsonschema
    except ImportError as exc:
        raise DeploymentError("jsonschema is needed to validate a deployment file (pip install jsonschema)") from exc
    schema = load_schema()
    errors = sorted(jsonschema.validators.validator_for(schema)(schema).iter_errors(data),
                    key=lambda e: [str(p) for p in e.absolute_path])
    if errors:
        first = errors[0]
        where = "/".join(str(p) for p in first.absolute_path) or "(top level)"
        more = f" (and {len(errors) - 1} more)" if len(errors) > 1 else ""
        raise DeploymentError(f"invalid deployment file at {where}: {first.message}{more}")


_FILE_CACHE: dict[str, tuple[tuple[int, int], DeploymentConfig]] = {}


def read_deployment_file(path: Path) -> DeploymentConfig:
    try:
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        stamp = None
    if stamp is not None:
        hit = _FILE_CACHE.get(str(path))
        if hit and hit[0] == stamp:
            return hit[1]
    try:
        import yaml
    except ImportError as exc:
        raise DeploymentError("PyYAML is needed to read a deployment file (pip install pyyaml)") from exc
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise DeploymentError(f"cannot read deployment file {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise DeploymentError(f"deployment file {path} is not valid YAML: {exc}") from exc
    validate(data)
    config = DeploymentConfig(
        **{section: _freeze(data[section]) for section in ("fleet", "tailnet", "azure", "cloudflare", "telegram", "units")},
        source=str(path),
    )
    if stamp is not None:
        _FILE_CACHE[str(path)] = (stamp, config)
    return config


def load_deployment(path: str | os.PathLike[str] | None = None) -> DeploymentConfig:
    if path is not None:
        return read_deployment_file(Path(path))
    env_path = os.environ.get(ENV_VAR, "").strip()
    if env_path:
        candidate = Path(env_path).expanduser()
        if not candidate.is_file():
            raise DeploymentError(f"{ENV_VAR} names {candidate}, which is not a file")
        return read_deployment_file(candidate)
    if DEFAULT_PATH.is_file():
        return read_deployment_file(DEFAULT_PATH)
    raise DeploymentError(f"no deployment file: set {ENV_VAR} or create {DEFAULT_PATH} (see profile/deployment.example.yaml)")


def _config(config: DeploymentConfig | None) -> DeploymentConfig:
    return config if config is not None else load_deployment()


def _repo_path(rel: str) -> Path:
    return REPO_ROOT / rel




def production_box(config: DeploymentConfig | None = None) -> str:
    return _config(config).fleet["production"]


def production_group(config: DeploymentConfig | None = None) -> str:
    return _config(config).fleet["production_group"]


def owner_desktop(config: DeploymentConfig | None = None) -> str:
    return _config(config).fleet["owner_desktop"]


def ci_runner_boxes(config: DeploymentConfig | None = None) -> tuple[str, ...]:
    return tuple(_config(config).fleet["ci_runners"])


def watcher_boxes(config: DeploymentConfig | None = None) -> tuple[str, ...]:
    return tuple(_config(config).fleet["watchers"])


def jump_box(config: DeploymentConfig | None = None) -> str:
    return _config(config).fleet["jump_box"]


def inventory_path(config: DeploymentConfig | None = None) -> Path:
    return _repo_path(_config(config).fleet["inventory"])


def inventory_hosts(config: DeploymentConfig | None = None) -> dict[str, dict]:
    path = inventory_path(config)
    if not path.is_file():
        return {}
    hosts: dict[str, dict] = {}
    group = ""
    for raw in path.read_text(encoding="utf-8").splitlines():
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


def box_address(box: str, config: DeploymentConfig | None = None) -> str:
    return inventory_hosts(config).get(box, {}).get("vars", {}).get("ansible_host", "")


def tailnet_ip(box: str, config: DeploymentConfig | None = None) -> str:
    address = box_address(box, config)
    return address if _TAILNET_V4.match(address) else ""


def tailnet_hostname(box: str, config: DeploymentConfig | None = None) -> str:
    return f"{box}.{_config(config).tailnet['domain']}"




def azure_tenant_env(config: DeploymentConfig | None = None) -> str:
    return _config(config).azure["tenant_id_env"]


def azure_app_registry_path(config: DeploymentConfig | None = None) -> Path:
    return _repo_path(_config(config).azure["app_registry"])


def azure_storage_accounts(config: DeploymentConfig | None = None) -> tuple[tuple[str, str], ...]:
    return tuple((a["name"], a["resource_group"]) for a in _config(config).azure["storage_accounts"])


def function_apps(config: DeploymentConfig | None = None) -> dict[str, tuple[str, str]]:
    root = _repo_path(_config(config).azure["function_app_manifests"])
    apps: dict[str, tuple[str, str]] = {}
    for manifest in sorted(root.glob("*/deploy.json")) if root.is_dir() else ():
        data = json.loads(manifest.read_text(encoding="utf-8"))
        apps[manifest.parent.name] = (data["resource_group"], data["app"])
    return apps


def key_vault(role: str, config: DeploymentConfig | None = None) -> str:
    if role in ("box", "management"):
        try:
            import firm_profile
        except ImportError:
            from tools import firm_profile
        return firm_profile.load_base_profile().key_vault_name if role == "box" else firm_profile.management_vault_name()
    return _config(config).azure["key_vaults"][role]




def cloudflare_zones(config: DeploymentConfig | None = None) -> tuple[str, ...]:
    return tuple(_config(config).cloudflare["zones"])


def cloudflare_worker(role: str, config: DeploymentConfig | None = None) -> str:
    return _config(config).cloudflare["workers"][role]


def tunnel_service(config: DeploymentConfig | None = None) -> str:
    return _config(config).cloudflare["tunnel_service"]




def telegram_bots(config: DeploymentConfig | None = None) -> Mapping[str, Mapping[str, Any]]:
    return _config(config).telegram["bots"]


def telegram_bot_keys(config: DeploymentConfig | None = None) -> tuple[str, ...]:
    return tuple(telegram_bots(config))


def telegram_bot_username(key: str, config: DeploymentConfig | None = None) -> str:
    return telegram_bots(config)[key]["username"]


def telegram_chat_id_env(config: DeploymentConfig | None = None) -> str:
    return _config(config).telegram["chat_id_env"]




def unit_prefixes(config: DeploymentConfig | None = None) -> tuple[str, ...]:
    return tuple(_config(config).units["prefixes"])


def unit_manifest_path(config: DeploymentConfig | None = None) -> Path:
    return _repo_path(_config(config).units["manifest"])


def component_units(component: str | None = None, config: DeploymentConfig | None = None) -> tuple[str, ...]:
    registry = json.loads(_repo_path(_config(config).units["registry"]).read_text(encoding="utf-8"))["components"]
    picked = [registry[component]] if component is not None else list(registry.values())
    seen: dict[str, None] = {}
    for entry in picked:
        for unit in (entry.get("deploy") or {}).get("units") or ():
            seen.setdefault(unit, None)
    return tuple(seen)
