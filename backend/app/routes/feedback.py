"""Module 4 draft generation router. Registration belongs to the shared app."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from app.schemas.auth import SessionUserSchema
from app.schemas.feedback import FeedbackDraftStatus
from app.schemas.feedback_api import FeedbackGenerationRequest, FeedbackGenerationResponse
from app.services.feedback.api_dependencies import (
    FeedbackServiceFactory,
    RubricRepositoryFactory,
    TrustedFeedbackSources,
    get_feedback_rubric_repository,
    get_feedback_service,
    get_feedback_sources,
    prepare_feedback,
    require_feedback_teacher,
)
from app.services.feedback.service import FeedbackServiceStatus
from app.services.feedback.validation import compute_original_feedback_content_fingerprint


class FeedbackGenerationRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def validated(request: Request):
            try:
                return await handle(request)
            except RequestValidationError:
                # Avoid reflecting rejected input such as a transcript or token.
                raise HTTPException(422, "Invalid feedback generation request.") from None

        return validated


router = APIRouter(prefix="/api/v1/module4/feedback", tags=["Feedback"], route_class=FeedbackGenerationRoute)


@router.post("/generate", response_model=FeedbackGenerationResponse)
async def generate_feedback(
    data: FeedbackGenerationRequest,
    teacher: Annotated[SessionUserSchema, Depends(require_feedback_teacher)],
    sources: Annotated[TrustedFeedbackSources | None, Depends(get_feedback_sources)],
    repositories: Annotated[RubricRepositoryFactory, Depends(get_feedback_rubric_repository)],
    services: Annotated[FeedbackServiceFactory, Depends(get_feedback_service)],
) -> FeedbackGenerationResponse:
    prepared = await prepare_feedback(data, teacher, sources, repositories)
    async with services() as service:
        result = await service.generate(
            prepared.request, access_context=prepared.access_context, expected_source=prepared.expected_source,
            expected_approved_rubric=prepared.expected_approved_rubric,
            controlled_synthetic_fixture=prepared.controlled_synthetic_fixture,
        )

    if result.status is FeedbackServiceStatus.BLOCKED_INPUT:
        raise HTTPException(409, "The feedback snapshot could not be verified.")

    draft = None
    original_content_fingerprint = None
    if result.status in (FeedbackServiceStatus.VALIDATED_CANDIDATE, FeedbackServiceStatus.VALIDATED_FALLBACK):
        candidate = result.draft
        if (
            candidate is None
            or candidate.status is not FeedbackDraftStatus.DRAFT_READY
            or candidate.generated_by is not result.returned_source
            or candidate.input_fingerprint != prepared.input_fingerprint
            or result.input_fingerprint != prepared.input_fingerprint
        ):
            raise HTTPException(409, "The generated feedback binding could not be verified.")

        # Re-read all trusted facts independently. This guards the response at
        # check time and does not make multiple reads an atomic transaction.
        await prepare_feedback(data, teacher, sources, repositories, refresh_of=prepared)
        try:
            original_content_fingerprint = compute_original_feedback_content_fingerprint(candidate)
        except ValueError:
            raise HTTPException(503, "The generated feedback identity could not be verified.") from None
        draft = candidate

    return FeedbackGenerationResponse(
        status=result.status,
        requested_mode=result.requested_mode,
        returned_source=result.returned_source if draft is not None else None,
        draft=draft,
        trusted_mark_summary=result.trusted_mark_summary if draft is not None else None,
        input_fingerprint=result.input_fingerprint if draft is not None else None,
        original_content_fingerprint=original_content_fingerprint,
        failure_reason=result.primary_failure.reason if result.primary_failure else None,
        fallback_attempted=result.fallback_attempted,
        message=result.message,
        warnings=result.warnings,
    )
