
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from vergil.pipeline_errors import pipeline_error as _pipeline_error
from vergil.schemas import (
    LexcelAutoRequest,
    LexcelMakeRequest,
    LexcelMakeResponse,
    LexcelResponse,
)


def router(
    require_token: Any,
) -> APIRouter:
    r = APIRouter()

    @r.get(
        "/client-viewer/lexcel",
        response_model=LexcelResponse,
        dependencies=[Depends(require_token)],
        summary="Lexcel: which of the opening, mid-case and closing letters were made, from the activity log only",
    )
    def get_lexcel(matter_id: str = Query(..., min_length=1), advice: bool = Query(True)) -> LexcelResponse:
        from onboarding.pipeline import accreditation

        try:
            return LexcelResponse(**accreditation.state(matter_id, advice=advice))
        except Exception as exc:
            raise _pipeline_error(exc, "lexcel read") from exc

    @r.post(
        "/client-viewer/lexcel/make",
        response_model=LexcelMakeResponse,
        dependencies=[Depends(require_token)],
        summary="Lexcel: make one of the three letters on a person's request, through its own Case flow step (never sent)",
    )
    def make_lexcel_letter(payload: LexcelMakeRequest) -> LexcelMakeResponse:
        from onboarding.pipeline import accreditation

        try:
            return LexcelMakeResponse(
                **accreditation.make(
                    payload.matter_id, payload.kind, payload.by,
                    variant=payload.variant or "", letter_date=payload.letter_date or "",
                )
            )
        except Exception as exc:
            raise _pipeline_error(exc, "lexcel make") from exc

    @r.post(
        "/client-viewer/lexcel/auto",
        dependencies=[Depends(require_token)],
        summary="Lexcel: cancel, or switch back on, the opening letter Case flow would make by itself",
    )
    def lexcel_auto(payload: LexcelAutoRequest) -> dict[str, Any]:
        from onboarding.pipeline import forget_cached, step_ccl

        out = step_ccl.auto_cancel(payload.matter_id, payload.by, resume=payload.resume)
        forget_cached(payload.matter_id)
        return out

    return r
