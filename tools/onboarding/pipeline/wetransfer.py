from __future__ import annotations

import html
import json
import os
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ENABLE_ENV = "CASEFORGE_STEP0_WETRANSFER"
OFF_PHRASE = "a WeTransfer link (fetching WeTransfer automatically is switched off)"
API = "https://wetransfer.com/api/v4/transfers/{transfer_id}/download"
TIMEOUT_SECONDS = 60
_CHUNK = 1024 * 1024
_USER_AGENT = "Mozilla/5.0 (compatible; CaseForge referral fetch)"

_DOWNLOAD_RE = re.compile(r"https?://(?:www\.)?wetransfer\.com/downloads/([A-Za-z0-9]+)(?:/([A-Za-z0-9]+))?/([A-Za-z0-9]+)")
_SHORT_RE = re.compile(r"https?://we\.tl/[A-Za-z0-9-]+")
_URL_RE = re.compile(r"https?://[^\s\"'<>()]+")


class WeTransferError(RuntimeError):
    pass


def enabled() -> bool:
    return os.environ.get(ENABLE_ENV, "").strip() == "1"


@dataclass(frozen=True)
class Transfer:
    transfer_id: str
    security_hash: str
    recipient_id: str = ""


def urls_in(text: str) -> list[str]:
    found: list[str] = []
    for raw in _URL_RE.findall(html.unescape(str(text or ""))):
        url = raw.rstrip(".,;")
        parts = urllib.parse.urlsplit(url)
        if parts.hostname and parts.hostname.endswith("safelinks.protection.outlook.com"):
            inner = urllib.parse.parse_qs(parts.query).get("url", [""])[0]
            url = inner or url
        if url not in found:
            found.append(url)
    return found


def parse(url: str) -> Transfer | None:
    match = _DOWNLOAD_RE.match(str(url or ""))
    if not match:
        return None
    transfer_id, recipient_id, security_hash = match.groups()
    return Transfer(transfer_id=transfer_id, security_hash=security_hash, recipient_id=recipient_id or "")


def is_short(url: str) -> bool:
    return bool(_SHORT_RE.match(str(url or "")))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def resolve_short(url: str, *, opener=None) -> Transfer:
    opener = opener or urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, method="GET", headers={"User-Agent": _USER_AGENT})
    try:
        response = opener.open(request, timeout=TIMEOUT_SECONDS)
        location = response.headers.get("Location", "")
    except urllib.error.HTTPError as exc:
        location = exc.headers.get("Location", "") if exc.code in (301, 302, 303, 307, 308) else ""
        if not location:
            raise WeTransferError(f"the WeTransfer short link answered {exc.code}, so it could not be followed") from None
    except (urllib.error.URLError, OSError) as exc:
        raise WeTransferError(f"WeTransfer could not be reached ({type(exc).__name__})") from None
    transfer = parse(urllib.parse.urljoin(url, location))
    if transfer is None:
        raise WeTransferError("the WeTransfer short link did not lead to a download page")
    return transfer


def direct_link(transfer: Transfer, *, opener=None) -> str:
    body = {"security_hash": transfer.security_hash, "intent": "entire_transfer"}
    if transfer.recipient_id:
        body["recipient_id"] = transfer.recipient_id
    request = urllib.request.Request(
        API.format(transfer_id=transfer.transfer_id),
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": _USER_AGENT},
    )
    try:
        with (opener or urllib.request.build_opener()).open(request, timeout=TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise WeTransferError("the transfer is password protected or not open to this link") from None
        if exc.code in (404, 410):
            raise WeTransferError("the transfer has expired or been deleted") from None
        raise WeTransferError(f"WeTransfer answered {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise WeTransferError(f"WeTransfer could not be reached ({type(exc).__name__})") from None
    except ValueError:
        raise WeTransferError("WeTransfer's answer was not in the shape expected") from None
    link = payload.get("direct_link") if isinstance(payload, dict) else None
    if not isinstance(link, str) or not link.startswith("https://"):
        if isinstance(payload, dict) and payload.get("password"):
            raise WeTransferError("the transfer is password protected")
        raise WeTransferError("WeTransfer's answer was not in the shape expected (no download link)")
    return link


def _filename(response, link: str) -> str:
    disposition = str(response.headers.get("Content-Disposition") or "")
    match = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", disposition, re.I)
    name = urllib.parse.unquote(match.group(1)) if match else urllib.parse.unquote(urllib.parse.urlsplit(link).path.rsplit("/", 1)[-1])
    return Path(name).name or "wetransfer-download"


def download(link: str, directory: Path, *, max_bytes: int, opener=None) -> Path:
    request = urllib.request.Request(link, headers={"User-Agent": _USER_AGENT})
    try:
        with (opener or urllib.request.build_opener()).open(request, timeout=TIMEOUT_SECONDS) as response:
            size = int(response.headers.get("Content-Length") or 0)
            if size > max_bytes:
                raise WeTransferError(f"the transfer is {size // (1024 * 1024)} MB, over the {max_bytes // (1024 * 1024)} MB limit")
            target = Path(tempfile.mkdtemp(dir=directory)) / _filename(response, link)
            written = 0
            with open(target, "wb") as out:
                while chunk := response.read(_CHUNK):
                    written += len(chunk)
                    if written > max_bytes:
                        raise WeTransferError(f"the transfer is over the {max_bytes // (1024 * 1024)} MB limit")
                    out.write(chunk)
    except urllib.error.HTTPError as exc:
        raise WeTransferError(f"the download link answered {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise WeTransferError(f"the download did not finish ({type(exc).__name__})") from None
    if written == 0:
        raise WeTransferError("the download was empty")
    return target


def fetch(url: str, directory: Path, *, max_bytes: int, opener=None) -> Path:
    transfer = parse(url) or (resolve_short(url, opener=opener) if is_short(url) else None)
    if transfer is None:
        raise WeTransferError("that is not a WeTransfer download address")
    return download(direct_link(transfer, opener=opener), directory, max_bytes=max_bytes, opener=opener)
