from __future__ import annotations

import base64
from pathlib import Path
from typing import Any
import firm_pack

REPO_ROOT = Path(__file__).resolve().parents[3]
TEMPLATE_DIR = firm_pack.path("templates", "Client Care Letter Template")
FILE_NAMES = ("Terms of Business - CaseForge.pdf", "Privacy Notice - CaseForge.pdf")


def paths() -> list[Path]:
    out = [TEMPLATE_DIR / name for name in FILE_NAMES]
    missing = [p.name for p in out if not p.is_file()]
    if missing:
        raise FileNotFoundError("Standing paper missing from the client care letter templates: " + ", ".join(missing))
    return out


def attachments() -> list[dict[str, str]]:
    return [
        {"@odata.type": "#microsoft.graph.fileAttachment", "name": p.name, "contentBytes": base64.b64encode(p.read_bytes()).decode("ascii")}
        for p in paths()
    ]


def lexcel_folder_name(ctx: Any, access_token: str) -> str | None:
    import graph_files

    listing = graph_files.list_children(ctx.folder_path, access_token=access_token)
    for item in listing.get("value", []):
        name = str(item.get("name") or "")
        if "folder" in item and graph_files.folder_kind(name, ctx.surname).kind == "lexcel_docs":
            return name
    return None


def put_in_lexcel(ctx: Any) -> dict[str, Any]:
    import graph_files
    from onboarding.pipeline.folder_guard import before_write

    out: dict[str, Any] = {"created": [], "present": [], "errors": []}
    before_write(ctx.folder_path)
    sources = paths()
    token = ctx.token()
    folder = lexcel_folder_name(ctx, token)
    if not folder:
        out["errors"].append("no Lexcel folder")
        return out
    base = f"{ctx.folder_path.rstrip('/')}/{folder}"
    have = {str(i.get("name") or "").lower() for i in graph_files.list_children(base, access_token=token).get("value", []) if "file" in i}
    for src in sources:
        if src.name.lower() in have:
            out["present"].append(src.name)
            continue
        try:
            graph_files.upload(src, f"{base}/{src.name}", token, conflict_behavior="fail")
            out["created"].append(src.name)
        except graph_files.GraphFileSafetyError as exc:
            out["errors"].append(f"{src.name}: {exc}")
        except Exception as exc:
            if getattr(exc, "code", None) == 409:
                out["present"].append(src.name)
            else:
                out["errors"].append(f"{src.name}: {type(exc).__name__}")
    return out
