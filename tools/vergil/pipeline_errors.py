
from __future__ import annotations

import logging

from fastapi import HTTPException, status

from onboarding import pipeline as intake_pipeline

log = logging.getLogger("vergil.api")


def pipeline_error(exc: Exception, what: str) -> HTTPException:
    if isinstance(exc, intake_pipeline.PipelineError):
        return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))
    log.error("pipeline %s failed: %s", what, type(exc).__name__)
    return HTTPException(status.HTTP_502_BAD_GATEWAY, "The pipeline is unavailable just now")
