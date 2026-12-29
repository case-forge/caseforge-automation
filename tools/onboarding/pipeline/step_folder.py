from __future__ import annotations

from typing import Any

from onboarding.pipeline import FOLDER_STEP, NOT_NEEDED, Context, get_mode, log_event, result
from onboarding.pipeline.step_unpack import UNPACK_LOG_PREFIX

STEP = FOLDER_STEP
RUN_LABEL = "Generate folders"
SUBSTAGES: tuple[tuple[str, str, str], ...] = (
    ("folders", "Folders", "onboarding.pipeline.step_folders"),
    ("fetch", "Fetch", "onboarding.pipeline.step_fetch"),
    ("unpack", "Unpack", "onboarding.pipeline.step_unpack"),
)
SATISFIED = ("done", NOT_NEEDED)


def _module(name: str):
    import importlib

    return importlib.import_module(dict((k, m) for k, _l, m in SUBSTAGES)[name])


def forget_listings(ctx: Context) -> None:
    for key in [k for k in ctx._cache if k == "subfolders" or str(k).startswith("children:")]:
        ctx._cache.pop(key, None)


def sub_views(ctx: Context) -> list[tuple[str, str, dict[str, Any]]]:
    out = []
    for key, label, _mod in SUBSTAGES:
        view = _module(key).status(ctx)
        out.append((key, label, view))
        if view.get("status") not in SATISFIED:
            break
    return out


def status(ctx: Context) -> dict[str, Any]:
    if not ctx.folder_path:
        return result("blocked", "This matter has no folder path recorded.", can_run=False)
    views = sub_views(ctx)
    key, label, view = views[-1]
    if view.get("status") in SATISFIED:
        notes = [f"{lab}: {v.get('summary')}" for _k, lab, v in views if v.get("status") == NOT_NEEDED]
        return result("done", "The folder is complete: the standard subfolders, the referral's papers and the unpacked, sorted files are in place.", notes, can_run=False)
    later = [lab for k, lab, _m in SUBSTAGES[[s[0] for s in SUBSTAGES].index(key) + 1 :]]
    detail = list(view.get("detail") or [])
    if later:
        detail.append("Then: " + ", then ".join(l.lower() for l in later) + ".")
    state = view.get("status")
    summary = f"{label}: {view.get('summary')}"
    if state == "blocked":
        return result("blocked", summary, detail, can_run=False, **({"actor": view["actor"]} if "actor" in view else {}))
    out = result("attention" if state == "attention" else "todo", summary, detail, can_run=True, run_label=RUN_LABEL)
    if view.get("actor") is not None:
        out["actor"] = view["actor"]
    return out


def run(ctx: Context, *, variant: str = "", by: str = "") -> dict[str, Any]:
    from onboarding.pipeline import folder_guard

    lines: list[str] = []
    for key, label, _mod in SUBSTAGES:
        module = _module(key)
        forget_listings(ctx)
        view = module.status(ctx)
        if view.get("status") in SATISFIED:
            continue
        if view.get("status") == "blocked":
            return {"ok": False, "summary": _joined(lines, f"{label}: {view.get('summary')}", stopped=True)}
        out = module.run(ctx, variant=variant, by=by)
        forget_listings(ctx)
        text = str(out.get("summary") or ("Done." if out.get("ok", True) else "Did not finish."))
        if not out.get("ok", True):
            return {"ok": False, "summary": _joined(lines, f"{label}: {text}", stopped=True)}
        if key == "folders":
            folder_guard.hold_created()
        if key == "unpack":
            log_event(ctx.matter_id, STEP, folder_guard.INFO, UNPACK_LOG_PREFIX + text, by or "Case flow", get_mode())
        lines.append(f"{label}: {text}")
    if not lines:
        return {"ok": True, "summary": "Nothing to do: the folder is already complete."}
    return {"ok": True, "summary": _joined(lines, "", stopped=False)}


def _joined(done: list[str], stop: str, *, stopped: bool) -> str:
    head = " ".join(done)
    if not stopped:
        return head[:300]
    kept = f" Done first and kept: {head}" if head else ""
    return (stop + kept)[:300]
