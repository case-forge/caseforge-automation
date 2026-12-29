from __future__ import annotations

import base64
import binascii
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Collection

from pydantic import BaseModel, Field

FOLDER = Path(__file__).resolve().parents[2] / "telemetry" / "screenshots"
KEEP_DAYS = 30
MAX_PNG_BYTES = 7 * 1024 * 1024
MAX_BODY_BYTES = MAX_PNG_BYTES * 4 // 3 + 256 * 1024
_STAMP = "%Y%m%dT%H%M%SZ"
_NAME = re.compile(r"^(\d{8}T\d{6}Z)-([0-9a-f]{6})\.(png|json)$")
_PNG_START = b"\x89PNG\r\n\x1a\n"


class ScreenshotRequest(BaseModel):
    image: str = Field("", max_length=MAX_PNG_BYTES * 4 // 3 + 64)
    note: str = Field("", max_length=1000)
    page: str = Field("", max_length=1000)
    tab_title: str = Field("", max_length=300)
    theme: str = Field("", max_length=20)
    browser: str = Field("", max_length=400)
    width: int = Field(0, ge=0, le=20000)
    height: int = Field(0, ge=0, le=20000)
    errors: list[str] = Field(default_factory=list, max_length=20)


def name_for(report_id: str, when: datetime) -> str:
    return f"{when.astimezone(timezone.utc).strftime(_STAMP)}-{report_id[:6]}.png"


def prune(folder: Path, now: datetime, *, keep: Collection[str]) -> int:
    kept = {Path(name).stem for name in keep}
    if not folder.is_dir():
        return 0
    oldest = (now - timedelta(days=KEEP_DAYS)).strftime(_STAMP)
    removed = 0
    for path in folder.iterdir():
        found = _NAME.match(path.name)
        if found and found.group(1) < oldest and path.stem not in kept:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def save(shot: ScreenshotRequest, who: str, folder: Path, now: datetime, report_id: str) -> str:
    try:
        png = base64.b64decode(shot.image, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("The picture could not be read") from exc
    if png and not png.startswith(_PNG_START):
        raise ValueError("The picture is not a PNG")
    if len(png) > MAX_PNG_BYTES:
        raise ValueError("The picture is too big")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    picture = folder / name_for(report_id, now)
    if png:
        picture.write_bytes(png)
    details = {**shot.model_dump(exclude={"image"}), "errors": [e[:500] for e in shot.errors], "by": who, "report_id": report_id, "taken": now.isoformat(timespec="seconds")}
    from atomic_json import atomic_write_json

    atomic_write_json(picture.with_suffix(".json"), details)
    return picture.name

