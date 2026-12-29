from __future__ import annotations

import datetime as dt
import hashlib
import io
import logging
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from onboarding.pipeline import Context
from onboarding.pipeline import court_common as cc

LOG = logging.getLogger(__name__)
OTHER_D1_LIMIT = 8
OTHER_D1_TTL_SECONDS = 3600.0
_OTHER_CACHE: dict[str, tuple[float, list[int]]] = {}


def filing_key(ctx: Context) -> str:
    from onboarding.pipeline import step_court_email

    try:
        earlier = step_court_email.portal_filed(ctx)
    except Exception:
        earlier = None
    day = str((earlier or {}).get("created_utc") or "")[:10]
    return f"portal-{day or dt.datetime.now(dt.timezone.utc).date().isoformat()}"


def expected_forms(ctx: Context) -> tuple[str, ...]:
    try:
        return ("C100", "C1A") if "CAO" in cc.order_codes(ctx) else ("",)
    except Exception:
        return ("",)


def _folders(ctx: Context) -> list[str]:
    root = cc.listing(ctx, ctx.folder_path)
    if root is None:
        raise RuntimeError("the client's folder could not be found")
    from onboarding.pipeline import billed

    out = [ctx.folder_path]
    for item in root:
        name = str(item.get("name") or "")
        if "folder" in item and name and not billed.path_is_billed(name):
            out.append(f"{ctx.folder_path}/{name}")
    return out


def gather(ctx: Context, into: Path) -> list[Path]:
    from billing import portal_filing

    seen: set[str] = set()
    out: list[Path] = []
    for folder in _folders(ctx):
        for name in cc.files_in(ctx, folder):
            if not portal_filing.classify(name)[0] or name.lower() in seen:
                continue
            seen.add(name.lower())
            target = into / f"f{len(out)}" / (cc.safe_name(name) or name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(cc.download(f"{folder}/{name}"))
            out.append(target)
    return out


def _page_count(data: bytes) -> int:
    from pypdf import PdfReader

    return len(PdfReader(io.BytesIO(data)).pages)


def other_d1_pages(ctx: Context) -> list[int]:
    hit = _OTHER_CACHE.get("d1")
    if hit and time.monotonic() - hit[0] < OTHER_D1_TTL_SECONDS:
        return hit[1]
    import ops_db
    from billing import portal_filing

    own = str(ctx.folder_path or "").rstrip("/").lower()
    counts: list[int] = []
    with ops_db.connect() as conn:
        rows = conn.execute(
            "SELECT path, name FROM onedrive_items WHERE item_type = 'file' AND deleted_at_utc IS NULL "
            "AND name_normalised LIKE '%d1%draft%' AND lower(name) LIKE '%.pdf' ORDER BY modified_utc DESC LIMIT ?",
            (OTHER_D1_LIMIT * 6,),
        ).fetchall()
    for path, name in rows:
        if len(counts) >= OTHER_D1_LIMIT:
            break
        if (own and str(path).lower().startswith(own + "/")) or portal_filing.classify(str(name))[0] != "d1_draft":
            continue
        try:
            pages = _page_count(cc.download(str(path)))
        except Exception:
            continue
        if pages > 0:
            counts.append(pages)
    _OTHER_CACHE["d1"] = (time.monotonic(), counts)
    return counts


def _notice(matter_id: str, text: str) -> bool:
    try:
        import robot_notices

        robot_notices.add(
            "portal_billing_failed", "Portal filing: billing did not complete", text, matter_id=str(matter_id),
            dedupe_key=f"portal_billing_failed:{matter_id}:{hashlib.sha256(text.encode()).hexdigest()[:12]}",
        )
        return True
    except Exception:
        LOG.warning("portal billing notice not raised for matter %s", matter_id)
        return False


def bill_press(
    ctx: Context, *, bill: Callable[..., dict[str, Any]] | None = None, notify: Callable[[str, str], bool] | None = None,
    key: str = "",
) -> str:
    notify = notify or _notice
    tmp: Path | None = None
    try:
        from billing import portal_filing
        from onboarding.pipeline import billed

        refused, why = billed.is_billed(ctx.matter_id, ctx.folder_path)
        if refused:
            return f"Nothing was billed: this matter is billed ({why})."
        tmp = Path(tempfile.mkdtemp(prefix="portal-billing-"))
        tmp.chmod(0o700)
        files = gather(ctx, tmp)
        result = (bill or portal_filing.bill)(
            matter_id=ctx.matter_id, filing_key=key or filing_key(ctx), files=files, client_name=ctx.client_name,
            expected_forms=expected_forms(ctx), other_d1_pages=lambda: other_d1_pages(ctx),
            folder_paths=(ctx.folder_path,), apply=True,
        )
        if result.get("status") == "refused":
            return f"Nothing was billed: {result.get('reason') or 'refused'}."
        parts = [f"Billed {len(result.get('billed') or [])} letter line(s) for the filing"]
        if result.get("already"):
            parts.append(f"{len(result['already'])} already billed")
        if result.get("missing_drafts"):
            parts.append("the d1 draft was not saved, so an estimate was billed and a notice asks a person to save it")
        return "; ".join(parts) + "."
    except Exception as exc:
        LOG.warning("portal billing failed for matter %s (%s)", ctx.matter_id, type(exc).__name__)
        text = (
            f"The portal filing was marked done but its billing did not complete ({type(exc).__name__}). "
            "A person should bill the application draft, draft order, witness statement and notice of acting as letters out."
        )
        raised = notify(ctx.matter_id, text)
        return "Billing did not complete" + (" (a notice has been raised)." if raised is not False else "; the notice could not be raised, so tell a person.")
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)
