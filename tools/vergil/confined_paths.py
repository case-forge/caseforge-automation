from __future__ import annotations

import os
import re
import tempfile
import time
from pathlib import Path

RENDER_DIR_ENV = "VERGIL_RENDER_DIR"
CARRIED_FILES_ENV = "VERGIL_CARRIED_FILES"
_TURN_PREFIX = "turn-"
_MIN_NAME = 4
RENDER_ROOT_ENV = "VERGIL_RENDER_ROOT"
EXTRA_ROOTS_ENV = "VERGIL_LOCAL_ROOTS"

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent

OUTSIDE_ROOTS_ERROR = "That file is outside the folder this tool may use."


def render_root() -> Path:
    override = os.environ.get(RENDER_ROOT_ENV, "").strip()
    root = Path(override) if override else Path(tempfile.gettempdir()) / f"vergil-renders-{os.getuid()}"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def session_render_dir(session_id: str) -> Path:
    safe = "".join(c for c in str(session_id) if c.isalnum() or c in "-_") or "session"
    path = render_root() / safe
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def turn_render_dir(session_id: str) -> Path:
    path = session_render_dir(session_id) / f"{_TURN_PREFIX}{time.time_ns()}"
    path.mkdir(mode=0o700)
    return path


def carried_files(session_id: str, turn_dir: Path, person_text: str) -> list[Path]:
    session_dir = Path(os.path.realpath(session_render_dir(session_id)))
    turns = sorted(
        (p for p in session_dir.iterdir() if p.is_dir() and p.name.startswith(_TURN_PREFIX) and p.name != turn_dir.name),
        key=lambda p: int(p.name[len(_TURN_PREFIX):] or 0),
    )
    previous = turns[-1] if turns else None
    said = str(person_text or "").lower()
    out: list[Path] = []
    for path in sorted(session_dir.rglob("*")):
        if path.is_symlink() or not path.is_file() or path.is_relative_to(turn_dir):
            continue
        real = Path(os.path.realpath(path))
        if not real.is_relative_to(session_dir):
            continue
        named = any(_names(said, n.lower()) for n in (path.name, path.stem) if len(n) >= _MIN_NAME)
        if (previous is not None and real.is_relative_to(previous)) or named:
            out.append(real)
    return out


def _names(said: str, name: str) -> bool:
    return re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", said) is not None


def _carried() -> list[Path]:
    return [Path(os.path.realpath(p)) for p in os.environ.get(CARRIED_FILES_ENV, "").split(os.pathsep) if p.strip()]


def writable_roots() -> list[Path]:
    session_dir = os.environ.get(RENDER_DIR_ENV, "").strip()
    if session_dir:
        roots = [Path(session_dir)]
    else:
        roots = [render_root(), _REPO_ROOT / "tmp", _REPO_ROOT / "artifacts"]
        roots += [Path(p) for p in os.environ.get(EXTRA_ROOTS_ENV, "").split(os.pathsep) if p.strip()]
    return [Path(os.path.realpath(r)) for r in roots]


def allowed_roots() -> list[Path]:
    roots = writable_roots()
    if os.environ.get(RENDER_DIR_ENV, "").strip():
        roots += _carried()
    return roots


def resolve_within_roots(raw: str | os.PathLike) -> Path | None:
    try:
        real = Path(os.path.realpath(raw))
    except (OSError, ValueError):
        return None
    return real if any(real.is_relative_to(root) for root in allowed_roots()) else None


def resolve_writable(raw: str | os.PathLike) -> Path | None:
    try:
        real = Path(os.path.realpath(raw))
    except (OSError, ValueError):
        return None
    return real if any(real.is_relative_to(root) for root in writable_roots()) else None


def default_output_dir() -> Path:
    session_dir = os.environ.get(RENDER_DIR_ENV, "").strip()
    path = Path(session_dir) if session_dir else render_root()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path
