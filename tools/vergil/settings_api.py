
from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response

from vergil.schemas import (
    AppSettingsResponse,
    EmailClassifierRequest,
    EmailClassifierResponse,
    LogoResponse,
    MinutesPerPageRequest,
    MinutesPerPageResponse,
    ModelRoleChangeResponse,
    ModelRoleSwapRequest,
    ModelRolesResponse,
    ScannedFolderRequest,
    ScannedFolderResponse,
    SendGatePreviewResponse,
    SendGateSafelistRequest,
    SendGateSafelistResponse,
    SpecialSendersRequest,
    SpecialSendersResponse,
)

log = logging.getLogger("vergil.api")


def router(
    require_token: Callable[..., Any],
    require_verified_admin: Callable[..., Any],
    require_verified_dev: Callable[..., Any],
    verified_admin_email: Callable[..., Any],
) -> APIRouter:
    r = APIRouter()

    @r.get(
        "/client-viewer/settings/minutes-per-page",
        response_model=MinutesPerPageResponse,
        dependencies=[Depends(require_token)],
        summary="The firm's minutes a page for perusal and preparation",
    )
    def get_minutes_per_page() -> MinutesPerPageResponse:
        from billing import letter_notes

        return MinutesPerPageResponse(minutes_per_page=letter_notes.minutes_per_page())

    @r.put(
        "/client-viewer/settings/minutes-per-page",
        response_model=MinutesPerPageResponse,
        dependencies=[Depends(require_token)],
        summary="Set the minutes a page (administrators only; audited; only notes made afterwards use it)",
    )
    async def put_minutes_per_page(request: Request, actor: str = Depends(require_verified_admin)) -> MinutesPerPageResponse:
        from billing import letter_notes
        from vergil import settings_admin

        _body_size_ok(request)
        payload = await _legacy_payload(request, MinutesPerPageRequest, settings_admin.MAX_SETTINGS_BODY)
        _apply_settings(actor, {"minutes_per_page": payload.minutes_per_page})
        return MinutesPerPageResponse(minutes_per_page=letter_notes.minutes_per_page())

    def _body_size_ok(request: Request) -> None:
        from vergil import settings_admin

        declared = (request.headers.get("content-length") or "").strip()
        if declared.isdigit() and int(declared) > settings_admin.MAX_SETTINGS_BODY + 600 * 1024:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Request too large")

    async def _capped_body(request: Request, limit: int) -> bytes:
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > limit:
                raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Request too large")
        return bytes(body)

    async def _legacy_payload(request: Request, model, limit: int):
        raw = await _capped_body(request, limit)
        try:
            return model.model_validate_json(raw)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Send a valid value") from exc

    def _apply_settings(actor: str, values: dict) -> None:
        import app_settings

        try:
            app_settings.apply_changes(actor, values)
        except app_settings.UnknownSetting as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such setting") from exc
        except app_settings.SettingLocked as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        except app_settings.SettingError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        except HTTPException:
            raise
        except Exception as exc:
            log.error("settings not saved: %s", type(exc).__name__)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Settings not saved") from exc

    def _settings_view(request: Request) -> AppSettingsResponse:
        from vergil import settings_admin

        try:
            return AppSettingsResponse(**settings_admin.build_view(can_edit=bool(verified_admin_email(request))))
        except Exception as exc:
            log.error("settings view failed: %s", type(exc).__name__)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Settings unavailable") from exc

    @r.get(
        "/client-viewer/settings",
        response_model=AppSettingsResponse,
        dependencies=[Depends(require_token)],
        summary="Every runtime setting with its schema, value, source and lock (no secrets exist here)",
    )
    def get_app_settings(request: Request) -> AppSettingsResponse:
        return _settings_view(request)

    @r.patch(
        "/client-viewer/settings",
        response_model=AppSettingsResponse,
        dependencies=[Depends(require_token)],
        summary="Change several settings all or nothing (administrators only; audited; a blank value restores the default)",
    )
    async def patch_app_settings(request: Request, actor: str = Depends(require_verified_admin)) -> AppSettingsResponse:
        from vergil import settings_admin

        _body_size_ok(request)
        raw = await _capped_body(request, settings_admin.MAX_SETTINGS_BODY)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Malformed request") from exc
        values = payload.get("values") if isinstance(payload, dict) else None
        if not isinstance(values, dict) or not values or len(values) > 100:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Send the settings to change as {\"values\": {...}}")
        _apply_settings(actor, values)
        return _settings_view(request)

    @r.put(
        "/client-viewer/settings/key/{key}",
        response_model=AppSettingsResponse,
        dependencies=[Depends(require_token)],
        summary="Change one setting (administrators only; audited; a blank value restores the default)",
    )
    async def put_app_setting(key: str, request: Request, actor: str = Depends(require_verified_admin)) -> AppSettingsResponse:
        from vergil import settings_admin

        _body_size_ok(request)
        raw = await _capped_body(request, settings_admin.MAX_SETTINGS_BODY)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Malformed request") from exc
        if not isinstance(payload, dict) or "value" not in payload:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Send {\"value\": ...}")
        _apply_settings(actor, {key: payload["value"]})
        return _settings_view(request)

    @r.put(
        "/client-viewer/settings/operations/{key}",
        response_model=AppSettingsResponse,
        dependencies=[Depends(require_token)],
        summary="Hold or release one automatic operation (administrators only)",
    )
    async def put_operation_switch(key: str, request: Request, actor: str = Depends(require_verified_admin)) -> AppSettingsResponse:
        from vergil import settings_admin

        _body_size_ok(request)
        raw = await _capped_body(request, settings_admin.MAX_SETTINGS_BODY)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Malformed request") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("held"), bool):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Send {\"held\": true or false}")
        try:
            settings_admin.set_operation(actor, key, payload["held"])
        except KeyError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such switch") from exc
        except Exception as exc:
            log.error("operation switch not saved: %s", type(exc).__name__)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Switch not saved") from exc
        return _settings_view(request)

    @r.get(
        "/client-viewer/settings/special-senders",
        response_model=SpecialSendersResponse,
        dependencies=[Depends(require_token)],
        summary="The special senders (name, domains, new-clients switch, logo hash) the CRM marks and sorts first",
    )
    def get_special_senders() -> SpecialSendersResponse:
        from vergil import special_senders

        try:
            return SpecialSendersResponse(**special_senders.view())
        except Exception as exc:
            log.error("special senders read failed: %s", type(exc).__name__)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Special senders unavailable") from exc

    @r.put(
        "/client-viewer/settings/special-senders",
        response_model=SpecialSendersResponse,
        dependencies=[Depends(require_token)],
        summary="Replace the special senders (administrators only; audited; a sender keeps its logo while its id is kept)",
    )
    async def put_special_senders(request: Request, actor: str = Depends(require_verified_admin)) -> SpecialSendersResponse:
        from vergil import settings_admin, special_senders

        _body_size_ok(request)
        payload = await _legacy_payload(request, SpecialSendersRequest, settings_admin.MAX_SETTINGS_BODY)
        try:
            return SpecialSendersResponse(**special_senders.save([s.model_dump() for s in payload.senders], actor))
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        except Exception as exc:
            log.error("special senders not saved: %s", type(exc).__name__)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The special senders were not saved") from exc

    @r.get(
        "/client-viewer/settings/special-senders/{sender_id}/logo",
        dependencies=[Depends(require_token)],
        summary="One special sender's logo file (404 when it has none)",
    )
    def get_special_sender_logo(sender_id: str) -> Response:
        from vergil import special_senders

        found = special_senders.logo(sender_id)
        if not found:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No logo")
        return Response(content=found[0], media_type=found[1], headers={"X-Content-Type-Options": "nosniff"})

    @r.post(
        "/client-viewer/settings/special-senders/{sender_id}/logo",
        response_model=LogoResponse,
        dependencies=[Depends(require_token)],
        summary="Upload one special sender's logo (administrators only; the type is read from the bytes; an SVG is checked and cleaned)",
    )
    async def post_special_sender_logo(sender_id: str, request: Request, actor: str = Depends(require_verified_admin)) -> LogoResponse:
        from vergil import branding_logo, special_senders

        _body_size_ok(request)
        data = await _capped_body(request, branding_logo.MAX_BYTES)
        try:
            return LogoResponse(logo=special_senders.set_logo(sender_id, data, actor))
        except (branding_logo.LogoError, ValueError) as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        except Exception as exc:
            log.error("special sender logo not saved: %s", type(exc).__name__)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Logo not saved") from exc

    @r.delete(
        "/client-viewer/settings/special-senders/{sender_id}/logo",
        response_model=LogoResponse,
        dependencies=[Depends(require_token)],
        summary="Remove one special sender's logo (administrators only; audited)",
    )
    def delete_special_sender_logo(sender_id: str, actor: str = Depends(require_verified_admin)) -> LogoResponse:
        from vergil import special_senders

        try:
            special_senders.clear_logo(sender_id, actor)
        except ValueError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        return LogoResponse(logo="")

    @r.get(
        "/client-viewer/settings/models",
        response_model=ModelRolesResponse,
        dependencies=[Depends(require_token)],
        summary="Every model role: the model now, where it came from, and 14 days of aggregate use (no prompts, no client data)",
    )
    def get_model_roles(_dev: str = Depends(require_verified_dev)) -> ModelRolesResponse:
        from vergil import model_roles_admin

        try:
            return ModelRolesResponse(**model_roles_admin.build_view(can_edit=True))
        except Exception as exc:
            log.error("model roles view failed: %s", type(exc).__name__)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Models unavailable") from exc

    @r.put(
        "/client-viewer/settings/models/{role}",
        response_model=ModelRoleChangeResponse,
        dependencies=[Depends(require_token)],
        summary="Swap the model for one role to a model already in use (developers only; audited; next call uses it)",
    )
    async def put_model_role(role: str, request: Request, by: str = Depends(require_verified_dev)) -> ModelRoleChangeResponse:
        from vergil import model_roles_admin

        raw = await _capped_body(request, 4096)
        try:
            payload = ModelRoleSwapRequest.model_validate_json(raw)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Send a role's model") from exc
        try:
            return ModelRoleChangeResponse(**model_roles_admin.set_role_model(role, payload.model, by, payload.expected_old))
        except model_roles_admin.ModelSwapError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @r.delete(
        "/client-viewer/settings/models/{role}",
        response_model=ModelRoleChangeResponse,
        dependencies=[Depends(require_token)],
        summary="Put one role back to the model roles file's default (developers only; audited)",
    )
    def delete_model_role(role: str, by: str = Depends(require_verified_dev)) -> ModelRoleChangeResponse:
        from vergil import model_roles_admin

        try:
            return ModelRoleChangeResponse(**model_roles_admin.reset_role_model(role, by))
        except model_roles_admin.ModelSwapError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    async def _folder_map_entries(request: Request) -> Any:
        raw = await _capped_body(request, 16 * 1024)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Malformed request") from exc
        return payload.get("entries") if isinstance(payload, dict) else None

    @r.get(
        "/client-viewer/settings/folder-map",
        dependencies=[Depends(require_token)],
        summary="The folders a new client gets, today's standard map, and a preview (no client data)",
    )
    def get_folder_map(request: Request) -> dict:
        import folder_map

        return folder_map.view(can_edit=bool(verified_admin_email(request)))

    @r.post(
        "/client-viewer/settings/folder-map/preview",
        dependencies=[Depends(require_token)],
        summary="Check an edited folder map and show what a new client would get; saves nothing",
    )
    async def post_folder_map_preview(request: Request) -> dict:
        import folder_map

        entries = await _folder_map_entries(request)
        try:
            return folder_map.preview(entries)
        except folder_map.FolderMapError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc

    @r.put(
        "/client-viewer/settings/folder-map",
        dependencies=[Depends(require_token)],
        summary="Save the folder map for clients opened from now on (administrators only; audited; existing folders untouched)",
    )
    async def put_folder_map(request: Request, actor: str = Depends(require_verified_admin)) -> dict:
        import folder_map

        entries = await _folder_map_entries(request)
        try:
            folder_map.save(actor, entries)
        except folder_map.FolderMapError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        except Exception as exc:
            log.error("folder map not saved: %s", type(exc).__name__)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The folder map was not saved") from exc
        return folder_map.view(can_edit=True)

    @r.delete(
        "/client-viewer/settings/folder-map",
        dependencies=[Depends(require_token)],
        summary="Go back to the standard folder map for clients opened from now on (administrators only; audited)",
    )
    def delete_folder_map(actor: str = Depends(require_verified_admin)) -> dict:
        import folder_map

        folder_map.save(actor, folder_map.defaults())
        return folder_map.view(can_edit=True)

    @r.get(
        "/client-viewer/settings/scanned-docs-folder",
        response_model=ScannedFolderResponse,
        dependencies=[Depends(require_token)],
        summary="The OneDrive folder scanned documents wait in (the Scans view, the board and the monitor read it)",
    )
    def get_scanned_docs_folder() -> ScannedFolderResponse:
        from scanned_docs import scan_setting
        from scanned_docs.intake_facts import DEFAULT_SCANNED_DOCS_PATH

        return ScannedFolderResponse(path=scan_setting.scanned_docs_path(), default=DEFAULT_SCANNED_DOCS_PATH)

    @r.put(
        "/client-viewer/settings/scanned-docs-folder",
        response_model=ScannedFolderResponse,
        dependencies=[Depends(require_token)],
        summary="Set the scanned documents folder (administrators only; audited; an empty path goes back to the default)",
    )
    async def put_scanned_docs_folder(request: Request, actor: str = Depends(require_verified_admin)) -> ScannedFolderResponse:
        from scanned_docs import scan_setting
        from scanned_docs.intake_facts import DEFAULT_SCANNED_DOCS_PATH
        from vergil import settings_admin

        _body_size_ok(request)
        payload = await _legacy_payload(request, ScannedFolderRequest, settings_admin.MAX_SETTINGS_BODY)
        _apply_settings(actor, {"scanned_docs_folder": payload.path})
        return ScannedFolderResponse(path=scan_setting.scanned_docs_path(), default=DEFAULT_SCANNED_DOCS_PATH)

    def _email_classifier_view() -> EmailClassifierResponse:
        import email_sorter_common
        from mail_intake import routing_overrides

        stored = routing_overrides.load()
        lists = {}
        for name in routing_overrides.editable_lists():
            live = getattr(email_sorter_common, name.upper(), None)
            base = tuple(getattr(live, "_base", ()) or ())
            added = list((stored["add"].get(name) or []))
            removed = list((stored["remove"].get(name) or []))
            effective = list(routing_overrides.apply(name, base, stored))
            lists[name] = {"default": list(base), "added": added, "removed": removed, "effective": effective}
        audit = [{k: str(v) for k, v in row.items()} for row in stored["_audit"][-10:]]
        return EmailClassifierResponse(lists=lists, audit=audit)

    @r.get(
        "/client-viewer/settings/email-classifier",
        response_model=EmailClassifierResponse,
        dependencies=[Depends(require_token)],
        summary="The email classifier's sender and keyword lists: shipped entries, firm-wide additions and removals, and recent changes",
    )
    def get_email_classifier() -> EmailClassifierResponse:
        return _email_classifier_view()

    @r.put(
        "/client-viewer/settings/email-classifier",
        response_model=EmailClassifierResponse,
        dependencies=[Depends(require_token)],
        summary="Replace the email classifier's added and removed entries (administrators only; audited; reaches the classifier within a minute)",
    )
    async def put_email_classifier(request: Request, actor: str = Depends(require_verified_admin)) -> EmailClassifierResponse:
        import email_sorter_common
        from mail_intake import routing_overrides
        from vergil import settings_admin

        _body_size_ok(request)
        payload = await _legacy_payload(request, EmailClassifierRequest, settings_admin.MAX_SETTINGS_BODY)
        try:
            routing_overrides.save({"add": payload.add, "remove": payload.remove}, actor)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        except Exception as exc:
            log.error("email classifier settings not saved: %s", type(exc).__name__)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The classifier settings were not saved") from exc
        email_sorter_common.reload()
        return _email_classifier_view()

    @r.get(
        "/client-viewer/settings/send-gate-safelist",
        response_model=SendGateSafelistResponse,
        dependencies=[Depends(require_token)],
        summary="Every email the software makes by itself, with whether it may be sent by the send gate and whether the gate's shipped policy agrees",
    )
    def get_send_gate_safelist() -> SendGateSafelistResponse:
        from onboarding.pipeline import send_gate_safelist

        return SendGateSafelistResponse(**send_gate_safelist.view())

    @r.get(
        "/client-viewer/settings/send-gate-safelist/preview",
        response_model=SendGatePreviewResponse,
        dependencies=[Depends(require_token), Depends(require_verified_dev)],
        summary="One email of a kind on the send gate safelist: today's wording for a made-up client, or the latest real one (developers only: that is a client's email)",
    )
    def get_send_gate_preview(key: str = Query(..., max_length=60), version: str = Query("", max_length=10)) -> SendGatePreviewResponse:
        from onboarding.pipeline import send_gate_safelist

        try:
            return SendGatePreviewResponse(**send_gate_safelist.preview(key, version))
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        except Exception as exc:
            log.error("send gate preview failed: %s", type(exc).__name__)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The email could not be read") from exc

    @r.put(
        "/client-viewer/settings/send-gate-safelist",
        response_model=SendGateSafelistResponse,
        dependencies=[Depends(require_token)],
        summary="Replace the ticked kinds of the send gate safelist (administrators only; audited; unticking acts at once, ticking waits for the gate's next deploy)",
    )
    async def put_send_gate_safelist(request: Request, actor: str = Depends(require_verified_admin)) -> SendGateSafelistResponse:
        from onboarding.pipeline import send_gate_safelist
        from vergil import settings_admin

        _body_size_ok(request)
        payload = await _legacy_payload(request, SendGateSafelistRequest, settings_admin.MAX_SETTINGS_BODY)
        try:
            send_gate_safelist.save(payload.ticked, actor)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        except Exception as exc:
            log.error("send gate safelist not saved: %s", type(exc).__name__)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The safelist was not saved") from exc
        return SendGateSafelistResponse(**send_gate_safelist.view())

    return r
