from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Mapping

MCP_SECRETS_DIR_ENV = "VERGIL_MCP_SECRETS_DIR"

_EXACT = frozenset(
    {
        "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TZ", "TERM", "PWD",
        "TMPDIR", "TEMP", "TMP", "PYTHONPATH", "PYTHONHOME", "PYTHONUTF8", "PYTHONIOENCODING",
        "VIRTUAL_ENV", "NODE_PATH", "LD_LIBRARY_PATH", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
        "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY",
        "http_proxy", "https_proxy", "no_proxy", "all_proxy",
        "OPENROUTER_API_KEY", "OPENROUTER_OCR_API_KEY", "ANTHROPIC_API_KEY",
    }
)
_PREFIXES = (
    "LC_", "XDG_", "GOOSE_", "VERGIL_", "CASEFORGE_", "DOCUMENSO_", "GRAPH_", "SHAREPOINT_", "BUNDLETOOL_",
)
_SECRET_SHAPED = re.compile(
    r"PASSWORD|PASSPHRASE|SECRET|TOKEN|CREDENTIAL|PRIVATE|AUTHKEY|CONNECTION_STRING|DSN|PG_URL|API_KEY|COOKIE|BEARER|_KEY$|^KEY_"
)
EXTRA_ENV = "VERGIL_CHILD_ENV_EXTRA"


def child_env(source: Mapping[str, str] | None = None) -> dict[str, str]:
    env = os.environ if source is None else source
    extra = {n.strip() for n in env.get(EXTRA_ENV, "").split(",") if n.strip()}
    kept: dict[str, str] = {}
    for name, value in env.items():
        if name in _EXACT or name in extra:
            kept[name] = value
        elif name.startswith(_PREFIXES) and not _SECRET_SHAPED.search(name.upper()):
            kept[name] = value
    return kept


MCP_SECRET_NEEDS: dict[str, tuple[str, ...]] = {
    "ops_mcp_server.py": (
        "CASEFORGE_CLIENTDB_PG_URL", "GRAPH_TENANT_ID", "GRAPH_MAILBOX_UPN", "GRAPH_MAIL_CLIENT_ID", "GRAPH_MAIL_CLIENT_SECRET",
        "GRAPH_FILES_CLIENT_ID", "GRAPH_FILES_CLIENT_SECRET", "CASEFORGE_QDRANT_URL", "CASEFORGE_QDRANT_READONLY_API_KEY",
        "CASEFORGE_QDRANT_API_KEY", "CASEFORGE_TELEMETRY_URL", "CASEFORGE_TELEMETRY_TOKEN", "OPENROUTER_API_KEY",
        "OPENROUTER_OCR_API_KEY",
    ),
    "documents_mcp_server.py": (
        "CASEFORGE_CLIENTDB_PG_URL", "GRAPH_TENANT_ID", "GRAPH_MAILBOX_UPN", "GRAPH_MAIL_CLIENT_ID", "GRAPH_MAIL_CLIENT_SECRET",
        "GRAPH_FILES_CLIENT_ID", "GRAPH_FILES_CLIENT_SECRET", "DOCUMENSO_API_TOKEN",
    ),
}


def write_mcp_secrets(directory: Path, source: Mapping[str, str] | None = None) -> list[str]:
    env = os.environ if source is None else source
    wanted = sorted({name for names in MCP_SECRET_NEEDS.values() for name in names})
    values = {name: env[name] for name in wanted if env.get(name)}
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for server, names in MCP_SECRET_NEEDS.items():
        own = {name: values[name] for name in names if name in values}
        fd = os.open(directory / f"{server}.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(own, handle)
    return [name for name in wanted if name not in values]


def read_mcp_secrets(directory: str | os.PathLike, server: str) -> dict[str, str]:
    path = Path(directory) / f"{Path(server).name}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    names = MCP_SECRET_NEEDS.get(Path(server).name, ())
    return {k: str(v) for k, v in data.items() if k in names and isinstance(v, str)}
