from __future__ import annotations

import base64
import binascii
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

ROUTE = "/client-viewer/screenshots"
FOLDER = Path(__file__).resolve().parents[2] / "telemetry" / "screenshots"
KEEP_DAYS = 30
MAX_PNG_BYTES = 7 * 1024 * 1024
MAX_BODY_BYTES = MAX_PNG_BYTES * 4 // 3 + 256 * 1024
_STAMP = "%Y%m%dT%H%M%SZ"
_NAME = re.compile(r"^(\d{8}T\d{6}Z)-[0-9a-f]{6}\.(png|json)$")
_PNG_START = b"\x89PNG\r\n\x1a\n"


class ScreenshotRequest(BaseModel):
    image: str = Field(..., min_length=1, max_length=MAX_PNG_BYTES * 4 // 3 + 64)
    note: str = Field("", max_length=1000)
    page: str = Field("", max_length=1000)
    tab_title: str = Field("", max_length=300)
    theme: str = Field("", max_length=20)
    browser: str = Field("", max_length=400)
    width: int = Field(0, ge=0, le=20000)
    height: int = Field(0, ge=0, le=20000)
    errors: list[str] = Field(default_factory=list, max_length=20)


class ScreenshotSaved(BaseModel):
    saved: str


def prune(folder: Path, now: datetime) -> int:
    if not folder.is_dir():
        return 0
    oldest = (now - timedelta(days=KEEP_DAYS)).strftime(_STAMP)
    removed = 0
    for path in folder.iterdir():
        found = _NAME.match(path.name)
        if found and found.group(1) < oldest:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def save(shot: ScreenshotRequest, who: str, folder: Path, now: datetime) -> str:
    try:
        png = base64.b64decode(shot.image, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("The picture could not be read") from exc
    if not png.startswith(_PNG_START):
        raise ValueError("The picture is not a PNG")
    if len(png) > MAX_PNG_BYTES:
        raise ValueError("The picture is too big")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    prune(folder, now)
    stem = f"{now.strftime(_STAMP)}-{secrets.token_hex(3)}"
    picture = folder / f"{stem}.png"
    picture.write_bytes(png)
    details = {**shot.model_dump(exclude={"image"}), "errors": [e[:500] for e in shot.errors], "by": who, "taken": now.isoformat(timespec="seconds")}
    from atomic_json import atomic_write_json

    atomic_write_json(folder / f"{stem}.json", details)
    return picture.name


def router(require_token: Callable[..., Any], require_dev: Callable[..., str]) -> APIRouter:
    routes = APIRouter()
    try:
        prune(FOLDER, datetime.now(timezone.utc))
    except OSError as exc:
        log.error("old screenshots not removed: %s", type(exc).__name__)

    @routes.post(ROUTE, response_model=ScreenshotSaved, dependencies=[Depends(require_token)], summary="Save a developer's screenshot of the CRM (developers only)")
    def post_screenshot(shot: ScreenshotRequest, who: str = Depends(require_dev)) -> ScreenshotSaved:
        try:
            return ScreenshotSaved(saved=save(shot, who, FOLDER, datetime.now(timezone.utc)))
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
        except OSError as exc:
            log.error("screenshot not saved: %s", type(exc).__name__)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The screenshot could not be saved") from exc

    return routes
