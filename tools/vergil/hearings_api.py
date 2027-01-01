
from __future__ import annotations

import logging
from typing import Any
from fastapi import (
    Depends,
    HTTPException,
    Query,
    Request,
    status,
)
from fastapi.responses import Response
from hearing_calendar import bank_holidays, hearing_store
from vergil import hearing_extract as hearing_extractor, hearing_markers
from vergil.http_headers import content_disposition
from vergil.schemas import (
    HearingCourtDecisionRequest,
    HearingCourtRequest,
    HearingCourtRequestResponse,
    HearingCreateRequest,
    HearingExtractRequest,
    HearingExtractResponse,
    HearingHistoryResponse,
    HearingLeadResolveRequest,
    HearingLeadResponse,
    HearingLeadsResponse,
    HearingLinkRequest,
    HearingLinkResponse,
    HearingRequestOptionsResponse,
    HearingResponse,
    HearingReviewResolveRequest,
    HearingStatusRequest,
    HearingSuggestionsResponse,
    HearingUnlinkRequest,
    HearingUpdateRequest,
    HearingVacateRequest,
    HearingVacateResponse,
    HearingsResponse,
)

from fastapi import APIRouter

log = logging.getLogger("vergil.api")


def router(
    require_token: Any,
) -> APIRouter:
    r = APIRouter()

    def _hearings_response(rows: list[dict], request: Request, *, source: str) -> HearingsResponse:
        return HearingsResponse(
            hearings=rows, needs_review_count=sum(1 for row in rows if row["review_state"] == "needs_review"),
        )

    def _hearing_failure(exc: Exception, what: str) -> HTTPException:
        if isinstance(exc, hearing_store.HearingError):
            return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))
        log.error("hearing %s failed: %s", what, type(exc).__name__)
        return HTTPException(status.HTTP_502_BAD_GATEWAY, "Hearing calendar unavailable")

    @r.get(
        "/client-viewer/hearings",
        response_model=HearingsResponse,
        dependencies=[Depends(require_token)],
        summary="Hearings falling in a date range, for the Calendar view",
    )
    def get_hearings(
        request: Request,
        date_from: str = Query(..., alias="from", min_length=10, max_length=10),
        date_to: str = Query(..., alias="to", min_length=10, max_length=10),
        matter_id: int | None = Query(default=None),
    ) -> HearingsResponse:
        try:
            rows = hearing_store.list_hearings(date_from, date_to, matter_id=matter_id)
            hearing_markers.annotate(rows)
            response = _hearings_response(rows, request, source="hearings_calendar")
            response.needs_review_count = hearing_store.count_needs_review()
            response.open_leads_count = hearing_store.count_open_leads()
            response.bank_holidays = bank_holidays.between(date_from, date_to)
            return response
        except HTTPException:
            raise
        except Exception as exc:
            raise _hearing_failure(exc, "list") from exc

    @r.get(
        "/client-viewer/hearings/review",
        response_model=HearingsResponse,
        dependencies=[Depends(require_token)],
        summary="Every hearing awaiting a human decision -- the one manual queue",
    )
    def get_hearings_review(request: Request) -> HearingsResponse:
        try:
            response = _hearings_response(hearing_store.review_queue(), request, source="hearings_review")
            response.open_leads_count = hearing_store.count_open_leads()
            return response
        except HTTPException:
            raise
        except Exception as exc:
            raise _hearing_failure(exc, "review list") from exc

    @r.post(
        "/client-viewer/hearings",
        response_model=HearingResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_token)],
        summary="Add a hearing by hand",
    )
    def post_hearing(payload: HearingCreateRequest) -> HearingResponse:
        fields = payload.model_dump(exclude={"edited_by"})
        try:
            return HearingResponse(hearing=hearing_store.create_hearing(fields, actor=payload.edited_by))
        except Exception as exc:
            raise _hearing_failure(exc, "create") from exc

    @r.post(
        "/client-viewer/hearing-extract",
        response_model=HearingExtractResponse,
        dependencies=[Depends(require_token)],
        summary="Hearing details an attendance note states (court, counsel, chambers, ...); grounded in its own words",
    )
    def post_hearing_extract(payload: HearingExtractRequest) -> HearingExtractResponse:
        import datetime as dt

        try:
            today = dt.date.fromisoformat(payload.today)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "today must be a real date") from exc
        return HearingExtractResponse(**hearing_extractor.extract(payload.text, today))

    @r.post(
        "/client-viewer/hearings/update",
        response_model=HearingResponse,
        dependencies=[Depends(require_token)],
        summary="Edit a hearing's fields; a person's edit is never overwritten by an email",
    )
    def post_hearing_update(payload: HearingUpdateRequest) -> HearingResponse:
        try:
            return HearingResponse(hearing=hearing_store.update_hearing(payload.hearing_id, payload.edits, actor=payload.edited_by))
        except Exception as exc:
            raise _hearing_failure(exc, "update") from exc

    @r.post(
        "/client-viewer/hearings/status",
        response_model=HearingResponse,
        dependencies=[Depends(require_token)],
        summary="Reinstate a hearing, or vacate it with no reason (never deleted; cancelled is an old word for vacated)",
    )
    def post_hearing_status(payload: HearingStatusRequest) -> HearingResponse:
        try:
            return HearingResponse(hearing=hearing_store.set_status(payload.hearing_id, payload.status, actor=payload.edited_by, note=payload.note))
        except Exception as exc:
            raise _hearing_failure(exc, "status") from exc

    @r.post(
        "/client-viewer/hearings/vacate",
        response_model=HearingVacateResponse,
        dependencies=[Depends(require_token)],
        summary="Vacate a hearing with a reason; a move also creates its replacement in the same step (never deleted)",
    )
    def post_hearing_vacate(payload: HearingVacateRequest) -> HearingVacateResponse:
        try:
            return HearingVacateResponse(**hearing_store.vacate_hearing(
                payload.hearing_id, payload.kind, actor=payload.edited_by, reason=payload.reason, replacement=payload.replacement,
            ))
        except Exception as exc:
            raise _hearing_failure(exc, "vacate") from exc

    @r.get(
        "/client-viewer/hearings/request-options",
        response_model=HearingRequestOptionsResponse,
        dependencies=[Depends(require_token)],
        summary="The application form (FP2 or C2) and the stock reasons for asking the court about a hearing",
    )
    def get_hearing_request_options(hearing_id: int = Query(..., ge=1)) -> HearingRequestOptionsResponse:
        from hearing_calendar import hearing_requests

        try:
            return HearingRequestOptionsResponse(**hearing_requests.options(hearing_id))
        except Exception as exc:
            raise _hearing_failure(exc, "request options") from exc

    @r.post(
        "/client-viewer/hearings/request",
        response_model=HearingCourtRequestResponse,
        dependencies=[Depends(require_token)],
        summary="Ask the court to vacate a hearing or hear it remotely: a draft FP2/C2 email (AI DRAFTED, never sent), then the hearing shows as requested",
    )
    def post_hearing_request(payload: HearingCourtRequest) -> HearingCourtRequestResponse:
        from hearing_calendar import hearing_requests

        try:
            return HearingCourtRequestResponse(**hearing_requests.request_court(
                payload.hearing_id, payload.kind, actor=payload.edited_by, reasons=payload.reasons, form=payload.form, draft=payload.draft,
            ))
        except Exception as exc:
            raise _hearing_failure(exc, "request") from exc

    @r.post(
        "/client-viewer/hearings/court-decision",
        response_model=HearingResponse,
        dependencies=[Depends(require_token)],
        summary="Record the court's answer to a request: agreed (vacated, or hybrid) or refused (back to normal)",
    )
    def post_hearing_court_decision(payload: HearingCourtDecisionRequest) -> HearingResponse:
        try:
            return HearingResponse(hearing=hearing_store.court_decision(payload.hearing_id, payload.agreed, actor=payload.edited_by))
        except Exception as exc:
            raise _hearing_failure(exc, "court decision") from exc

    @r.post(
        "/client-viewer/hearings/review-resolve",
        response_model=HearingResponse,
        dependencies=[Depends(require_token)],
        summary="Confirm (optionally with edits) or dismiss a hearing in the review queue",
    )
    def post_hearing_review_resolve(payload: HearingReviewResolveRequest) -> HearingResponse:
        try:
            return HearingResponse(hearing=hearing_store.resolve_review(payload.hearing_id, payload.action, actor=payload.edited_by, edits=payload.edits))
        except Exception as exc:
            raise _hearing_failure(exc, "review resolve") from exc

    @r.post(
        "/client-viewer/hearings/link",
        response_model=HearingLinkResponse,
        dependencies=[Depends(require_token)],
        summary="Link a hearing to a client; the case number is remembered so the next email links itself",
    )
    def post_hearing_link(payload: HearingLinkRequest) -> HearingLinkResponse:
        try:
            return HearingLinkResponse(**hearing_store.link_hearing_to_matter(payload.hearing_id, payload.matter_id, actor=payload.edited_by))
        except Exception as exc:
            raise _hearing_failure(exc, "link") from exc

    @r.post(
        "/client-viewer/hearings/unlink",
        response_model=HearingResponse,
        dependencies=[Depends(require_token)],
        summary="Take a hearing off its client; it is then never auto-linked again",
    )
    def post_hearing_unlink(payload: HearingUnlinkRequest) -> HearingResponse:
        try:
            return HearingResponse(hearing=hearing_store.unlink_hearing(payload.hearing_id, actor=payload.edited_by))
        except Exception as exc:
            raise _hearing_failure(exc, "unlink") from exc

    @r.get(
        "/client-viewer/hearings/suggest-matters",
        response_model=HearingSuggestionsResponse,
        dependencies=[Depends(require_token)],
        summary="Fuzzy client suggestions for an unlinked hearing; a person chooses, nothing is applied",
    )
    def get_hearing_suggestions(request: Request, hearing_id: int = Query(...)) -> HearingSuggestionsResponse:
        try:
            suggestions = hearing_store.suggest_matters(hearing_id)
            return HearingSuggestionsResponse(suggestions=suggestions)
        except HTTPException:
            raise
        except Exception as exc:
            raise _hearing_failure(exc, "suggest") from exc

    @r.get(
        "/client-viewer/hearings/leads",
        response_model=HearingLeadsResponse,
        dependencies=[Depends(require_token)],
        summary="Emails that look like hearing notices but could not be read into a hearing",
    )
    def get_hearing_leads() -> HearingLeadsResponse:
        try:
            return HearingLeadsResponse(leads=hearing_store.list_leads("open"))
        except Exception as exc:
            raise _hearing_failure(exc, "leads") from exc

    @r.post(
        "/client-viewer/hearings/leads/resolve",
        response_model=HearingLeadResponse,
        dependencies=[Depends(require_token)],
        summary="Mark a lead done (a person handled it) or dismissed (not a hearing)",
    )
    def post_hearing_lead_resolve(payload: HearingLeadResolveRequest) -> HearingLeadResponse:
        try:
            return HearingLeadResponse(lead=hearing_store.resolve_lead(payload.lead_id, payload.action, actor=payload.edited_by))
        except Exception as exc:
            raise _hearing_failure(exc, "lead resolve") from exc

    @r.get(
        "/client-viewer/hearings/history",
        response_model=HearingHistoryResponse,
        dependencies=[Depends(require_token)],
        summary="Who changed a hearing, when, and what it was before",
    )
    def get_hearing_history(hearing_id: int = Query(...)) -> HearingHistoryResponse:
        try:
            return HearingHistoryResponse(events=hearing_store.history(hearing_id))
        except Exception as exc:
            raise _hearing_failure(exc, "history") from exc

    @r.get(
        "/client-viewer/hearings/ics",
        dependencies=[Depends(require_token)],
        summary="An iCalendar export of the hearings in a date range (download)",
    )
    def get_hearings_ics(
        request: Request,
        date_from: str = Query(..., alias="from", min_length=10, max_length=10),
        date_to: str = Query(..., alias="to", min_length=10, max_length=10),
    ) -> Response:
        try:
            rows = hearing_store.list_hearings(date_from, date_to)
            _hearings_response(rows, request, source="hearings_ics")
            body = hearing_store.render_ics(rows)
        except HTTPException:
            raise
        except Exception as exc:
            raise _hearing_failure(exc, "ics") from exc
        return Response(
            content=body, media_type="text/calendar; charset=utf-8",
            headers={"Content-Disposition": content_disposition("attachment", f"hearings-{date_from}-to-{date_to}.ics")},
        )

    return r
