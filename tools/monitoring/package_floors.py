from __future__ import annotations

import importlib.metadata
import re
from pathlib import Path
from typing import Any, Iterable


def _normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def installed_versions(distributions: Iterable[Any] | None = None) -> dict[str, list[str]]:
    found: dict[str, tuple[str, list[str]]] = {}
    for dist in importlib.metadata.distributions() if distributions is None else distributions:
        name = dist.metadata["Name"]
        if not name or not dist.version:
            continue
        folder = str(Path(str(dist.locate_file(""))))
        first, versions = found.setdefault(_normal(name), (folder, []))
        if folder == first and dist.version not in versions:
            versions.append(dist.version)
    return {name: versions for name, (_folder, versions) in found.items()}


def shortfalls(requirements: Path, installed: dict[str, list[str]] | None = None) -> list[dict[str, str]]:
    from packaging.requirements import InvalidRequirement, Requirement

    here = installed_versions() if installed is None else installed
    out: list[dict[str, str]] = []
    for line in requirements.read_text(encoding="utf-8").splitlines():
        text = re.split(r"(?:^|\s)#", line, maxsplit=1)[0].strip()
        if not text or text.startswith("-"):
            continue
        try:
            wanted = Requirement(text)
        except InvalidRequirement:
            continue
        if wanted.marker is not None and not wanted.marker.evaluate():
            continue
        versions = here.get(_normal(wanted.name), [])
        if not any(wanted.specifier.contains(v, prereleases=True) for v in versions):
            out.append({"name": wanted.name, "wanted": str(wanted.specifier) or "any version", "installed": ", ".join(versions) or "missing"})
    return sorted(out, key=lambda row: row["name"].lower())


def metrics(repo_root: Path) -> dict[str, Any]:
    try:
        return {"available": True, "short": shortfalls(Path(repo_root) / "requirements.txt")}
    except (OSError, ImportError, ValueError) as exc:
        return {"available": False, "error": type(exc).__name__}
