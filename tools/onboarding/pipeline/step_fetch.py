from __future__ import annotations

import base64
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any

from onboarding.pipeline import ACTOR_YOU, FOLDER_STEP, NOT_NEEDED, Context, active_events, result
from onboarding.pipeline import court_common as cc
from onboarding.pipeline import step_unpack as su
from onboarding.pipeline import wetransfer as wt
from onboarding.pipeline import wetransfer_gate

import firm_profile

STEP = FOLDER_STEP
FAILURE_PREFIX = "Fetch: "
RUN_LABEL = "Fetch from referral email"

REFERRERS: dict[str, dict[str, Any]] = {
    p.match_key: {"label": p.display_name, "attachments": p.fetch_attachments, "links": tuple(p.fetch_links)}
    for p in firm_profile.load_profile().referral_partners
}
FILE_HOSTS = (
    "wetransfer.com", "we.tl", "dropbox.com", "drive.google.com", "docs.google.com", "1drv.ms", "onedrive.live.com",
    "sharepoint.com", "box.com", "mega.nz", "smash.gg", "fromsmash.com", "sendgb.com", "filemail.com", "transfernow.net",
)
NO_FOLDER = "There is no client folder yet. Make the folder first; this step only fills in what is missing from it."


class FetchStop(RuntimeError):
    pass


def referrer(ctx: Context) -> dict[str, Any] | None:
    from onboarding.pipeline import referralpartner_referral as du

    return REFERRERS.get(firm_profile.load_profile().referrer_name().lower()) if du.from_referral_partner(ctx) else None


def _folder_missing(ctx: Context) -> bool:
    if not str(ctx.folder_path or "").strip():
        return True
    try:
        su._children(ctx, ctx.folder_path)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return True
        raise
    return False


def _prelim_files(ctx: Context) -> list[str]:
    try:
        items = su._children(ctx, f"{ctx.folder_path}/{su.prelim_name(ctx)}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return []
        raise
    return [str(i.get("name") or "") for i in items if "file" in i]


def has_intro(ctx: Context) -> bool:
    return su.find_intro(ctx) is not None


def has_documents(ctx: Context) -> bool:
    if su.find_zips(ctx):
        return True
    if any(su.logged_unpack(e) for e in active_events(ctx.matter_id)):
        return True
    return any(not su.is_intro({"file": {}, "name": n}) for n in _prelim_files(ctx))


def _missing(ctx: Context) -> list[str]:
    return [what for what, have in (("the intro PDF", has_intro(ctx)), ("the client's documents", has_documents(ctx))) if not have]


def _last_failure(ctx: Context) -> str:
    for e in active_events(ctx.matter_id):
        if e["step"] == STEP:
            summary = str(e["summary"])
            return summary.removeprefix(FAILURE_PREFIX) if e["status"] == "failed" and summary.startswith(FAILURE_PREFIX) else ""
    return ""


def status(ctx: Context) -> dict[str, Any]:
    if referrer(ctx) is None:
        return result(NOT_NEEDED, "Only a referrer referral is fetched for now; save what the referrer sent by hand.", can_run=False, actor="")
    if _folder_missing(ctx):
        return result("blocked", NO_FOLDER, can_run=False, actor=ACTOR_YOU)
    missing = _missing(ctx)
    if not missing:
        return result("done", "The intro PDF and the client's documents are in the folder.", can_run=False)
    failed = _last_failure(ctx)
    detail = [f"Missing: {' and '.join(missing)}.", "Only what is missing is saved; nothing in the folder is replaced."]
    if failed:
        return result("attention", failed, detail, can_run=True, run_label="Try again", actor=ACTOR_YOU)
    return result("todo", f"Not in the folder yet: {' and '.join(missing)}.", detail, can_run=True, run_label=RUN_LABEL, actor=ACTOR_YOU)




def _destination(ctx: Context, name: str) -> str:
    try:
        su._children(ctx, f"{ctx.folder_path}/{su.prelim_name(ctx)}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return ctx.folder_path
        raise
    return f"{ctx.folder_path}/{su.prelim_name(ctx)}"


def _checked(path: Path) -> Path:
    is_zip = path.suffix.lower() == ".zip" or (not path.suffix and zipfile.is_zipfile(path))
    if not is_zip:
        return path
    try:
        with zipfile.ZipFile(path) as archive:
            if archive.testzip() is not None:
                raise ValueError
    except (zipfile.BadZipFile, ValueError, OSError):
        raise FetchStop(f"{path.name} will not open as a zip") from None
    return path if path.suffix else path.rename(path.with_suffix(".zip"))


def _saved_phrase(name: str, outcome: str) -> str:
    return f"{name} {'saved' if outcome == 'created' else 'already there, left as it is'}"


def _host(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _body(client, message_id: str) -> str:
    quoted = urllib.parse.quote(message_id, safe="")
    row = client.graph("GET", client.mailbox_path(f"/messages/{quoted}"), params={"$select": "body"})
    return str(((row or {}).get("body") or {}).get("content") or "")


def _save(local: Path, folder: str, name: str, token: str) -> str:
    destination = f"{folder}/{name}"
    try:
        return cc.upload_new_file(local, destination, token)
    except urllib.error.HTTPError as exc:
        raise FetchStop(f"SharePoint would not take {name} (it answered {exc.code})") from None


def _intro(ctx: Context, message_id: str, tmp: Path, token: str) -> str:
    import mail_attachments as intake

    local = tmp / intake.safe_filename(f"intro.{ctx.surname}.pdf")
    try:
        intake.print_source_email_pdf(message_id, local)
    except (subprocess.CalledProcessError, OSError):
        raise FetchStop("the referral email could not be printed to the intro PDF") from None
    if not local.is_file() or local.stat().st_size == 0:
        raise FetchStop("printing the referral email made no intro PDF")
    folder = _destination(ctx, local.name)
    saved = _save(local, folder, local.name, token)
    _record_intro(ctx, f"{folder}/{local.name}", token)
    return saved


def _record_intro(ctx: Context, path: str, token: str) -> None:
    import graph_files
    from onboarding.pipeline import markers

    item: dict[str, Any] | None = None
    link = ""
    try:
        item = graph_files.metadata(path, access_token=token)
        link = graph_files.short_link_for_item(item, access_token=token)
    except Exception as exc:
        print(f"Intro filed, its link not read: {type(exc).__name__}", file=sys.stderr)
    try:
        markers.record_filed(ctx.matter_id, "intro", item, link)
    except Exception as exc:
        print(f"Intro not put on record: {type(exc).__name__}", file=sys.stderr)


def _documents(ctx: Context, client, message_id: str, profile: dict[str, Any], tmp: Path, token: str) -> tuple[list[str], list[str]]:
    saved: list[str] = []
    by_hand: list[str] = []
    budget = su.MAX_TOTAL_BYTES
    if profile.get("attachments"):
        import mail_attachments as intake

        for att in intake.fetch_real_attachments(client, message_id):
            name = cc.safe_name(att["name"])
            if su.is_intro({"file": {}, "name": name}):
                continue
            data = base64.b64decode(att["content_bytes"])
            budget -= len(data)
            if budget < 0:
                raise FetchStop(f"the attachments are over the unpack limit of {su.MAX_TOTAL_BYTES // (1024 * 1024)} MB limit")
            local = tmp / name
            local.write_bytes(data)
            local = _checked(local)
            saved.append(_saved_phrase(local.name, _save(local, _destination(ctx, local.name), local.name, token)))
    transfers: set[str] = set()
    for url in wt.urls_in(_body(client, message_id)):
        host = _host(url)
        is_wt = host in ("wetransfer.com", "we.tl")
        if is_wt and "wetransfer" in profile.get("links", ()) and (wt.enabled() or wetransfer_gate.granted(ctx.matter_id)):
            parsed = wt.parse(url)
            if not (parsed or wt.is_short(url)):
                continue
            if parsed is not None:
                if parsed.transfer_id in transfers:
                    continue
                transfers.add(parsed.transfer_id)
            local = _checked(wt.fetch(url, tmp, max_bytes=max(1, budget)))
            budget -= local.stat().st_size
            name = cc.safe_name(local.name)
            saved.append(_saved_phrase(f"{name} (from a download link)", _save(local, _destination(ctx, name), name, token)))
        elif is_wt and (wt.parse(url) or wt.is_short(url)):
            by_hand.append(wt.OFF_PHRASE)
        elif any(host == h or host.endswith("." + h) for h in FILE_HOSTS if h not in ("wetransfer.com", "we.tl")):
            by_hand.append(f"a link from {host}")
    return saved, list(dict.fromkeys(by_hand))


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    from onboarding.pipeline import referralpartner_referral as du

    def stopped(summary: str) -> dict[str, Any]:
        return {"ok": False, "summary": summary[:300]}

    profile = referrer(ctx)
    if profile is None:
        return stopped("Nothing was fetched: only a referrer referral is fetched for now.")
    if _folder_missing(ctx):
        return stopped(f"Nothing was fetched. {NO_FOLDER}")
    need_intro, need_docs = not has_intro(ctx), not has_documents(ctx)
    if not (need_intro or need_docs):
        return {"ok": True, "summary": "Nothing to fetch: the intro PDF and the client's documents are already in the folder."}
    client = cc.mail_client()
    message, why = du.referral_message(ctx, client)
    if message is None:
        return stopped(f"Nothing was fetched: {why}. Save the intro and the client's documents by hand.")
    token = ctx.token()
    done: list[str] = []
    documents: list[str] = []
    by_hand: list[str] = []
    try:
        with tempfile.TemporaryDirectory(prefix="caseflow-fetch-") as raw:
            tmp = Path(raw)
            try:
                if need_intro:
                    done.append(_saved_phrase("the intro PDF", _intro(ctx, str(message["id"]), tmp, token)))
                if need_docs:
                    documents, by_hand = _documents(ctx, client, str(message["id"]), profile, tmp, token)
                    done += documents
            except (FetchStop, wt.WeTransferError) as exc:
                so_far = f" Saved first: {'; '.join(done)}." if done else ""
                return stopped(f"Stopped: {exc}. Save what is missing by hand.{so_far}")
    finally:
        for key in [k for k in ctx._cache if k.startswith("children:")]:
            ctx._cache.pop(key, None)
    if need_docs and not documents:
        hand = f" The email has {', '.join(by_hand)}: download it by hand." if by_hand else " The email carries no attachment and no link this step can fetch."
        return stopped(f"No documents were fetched.{hand}{(' Saved: ' + '; '.join(done) + '.') if done else ''}")
    tail = f" Also in the email: {', '.join(by_hand)}; download it by hand." if by_hand else ""
    return {"ok": True, "summary": f"Fetched from the referral email: {'; '.join(done)}. Nothing was replaced.{tail}"}
