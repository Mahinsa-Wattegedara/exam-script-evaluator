"""Module 4 draft generation router. Registration belongs to the shared app."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from app.schemas.auth import SessionUserSchema
from app.schemas.feedback import FeedbackDraftStatus
from app.schemas.feedback_api import (
    FeedbackEditValidationRequest,
    FeedbackEditValidationResponse,
    FeedbackEditedCandidateResponse,
    FeedbackGenerationRequest,
    FeedbackGenerationResponse,
    FeedbackValidationIssueResponse,
)
from app.services.feedback.api_dependencies import (
    FeedbackServiceFactory,
    RubricRepositoryFactory,
    TrustedFeedbackSources,
    TrustedOriginalFeedback,
    TrustedOriginalFeedbackReader,
    PreparedFeedback,
    get_feedback_original_reader,
    get_feedback_rubric_repository,
    get_feedback_service,
    get_feedback_sources,
    prepare_feedback,
    read_original_feedback,
    require_feedback_teacher,
)
from app.services.feedback.api_errors import FeedbackAPIError as Error, FeedbackRoute
from app.services.feedback.service import FeedbackServiceStatus
from app.services.feedback.validation import (
    EditedFeedbackCandidate,
    EditedFeedbackValidationResult,
    FeedbackValidationIssueCode as Code,
    FeedbackValidationStatus as Status,
    _trusted_mark_summary,
    compute_edited_feedback_content_fingerprint,
    compute_original_feedback_content_fingerprint,
    count_feedback_words,
    validate_edited_feedback,
)


router = APIRouter(prefix="/api/v1/module4/feedback", tags=["Feedback"], route_class=FeedbackRoute)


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
        raise Error.SNAPSHOT_UNVERIFIED.exception()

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
            raise Error.CANDIDATE_BINDING.exception()

        # Re-read all trusted facts independently. This guards the response at
        # check time and does not make multiple reads an atomic transaction.
        await prepare_feedback(data, teacher, sources, repositories, refresh_of=prepared)
        try:
            original_content_fingerprint = compute_original_feedback_content_fingerprint(candidate)
        except ValueError:
            raise Error.CANDIDATE_IDENTITY.exception() from None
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


_EDIT_ISSUE_MESSAGES = {
    Code.EMPTY_FEEDBACK: "Provide edited feedback.",
    Code.INVALID_FEEDBACK_TEXT: "Edited feedback must be valid UTF-8.",
    Code.OVERSIZED_FEEDBACK: "Edited feedback exceeds the byte limit.",
    Code.WORD_COUNT_OUT_OF_RANGE: "Edited feedback must contain 40 to 100 words.",
    Code.ACTIONABLE_IMPROVEMENT_NOT_DETECTED: "Include a specific improvement the student can act on.",
    Code.INVALID_CRITERION_REFERENCE: "Use exact approved criterion identifiers.",
    Code.DUPLICATE_CRITERION_REFERENCE: "Criterion references must be unique.",
    Code.UNKNOWN_CRITERION_REFERENCE: "Use only approved criterion references.",
    Code.INCOMPLETE_CRITERION_COVERAGE: "Include every approved criterion.",
    Code.INVALID_EVIDENCE_REFERENCE: "Use exact approved evidence identifiers.",
    Code.DUPLICATE_EVIDENCE_REFERENCE: "Evidence references must be unique.",
    Code.UNKNOWN_EVIDENCE_REFERENCE: "Use only authorized evidence references.",
    Code.UNVERIFIED_EDITED_GRADING_CLAIM: "Correct or remove unverified mark or criterion status declarations.",
}

_ORIGINAL_BINDING_ISSUES = {
    Code.ORIGINAL_CANDIDATE_VALIDATION_FAILED, Code.ORIGINAL_CONTENT_MISMATCH,
    Code.INVALID_ORIGINAL_CONTENT_FINGERPRINT, Code.STALE_DRAFT, Code.INVALID_FINGERPRINT, Code.INVALID_TIMESTAMP,
}


def _project_edit(
    data: FeedbackEditValidationRequest, current: PreparedFeedback,
    original: TrustedOriginalFeedback, result: EditedFeedbackValidationResult,
) -> FeedbackEditValidationResponse:
    if (
        not isinstance(result, EditedFeedbackValidationResult)
        or result.requires_teacher_review is not True
        or result.real_publication_allowed is not False
    ):
        raise RuntimeError("Invalid edited feedback result contract.")
    validation = result.validation
    if validation.status is Status.BLOCKED_INPUT or any(
        issue.code in _ORIGINAL_BINDING_ISSUES for issue in validation.issues
    ):
        raise Error.ORIGINAL_BINDING_STALE.exception()

    edited = result.candidate
    if validation.status is Status.FAILED_CHECKS:
        if edited is not None or not validation.issues or any(
            issue.code not in _EDIT_ISSUE_MESSAGES for issue in validation.issues
        ):
            raise RuntimeError("Invalid edited feedback correction outcome.")
        return FeedbackEditValidationResponse(
            status="failed_checks", word_count=validation.word_count,
            issues=tuple(FeedbackValidationIssueResponse(code=issue.code, message=_EDIT_ISSUE_MESSAGES[issue.code])
                         for issue in validation.issues),
        )

    marks = validation.trusted_mark_summary
    if (
        validation.status is not Status.CHECKS_PASSED
        or not isinstance(edited, EditedFeedbackCandidate)
        or validation.issues
        or validation.word_count != count_feedback_words(data.edited_text)
        or validation.input_fingerprint != current.input_fingerprint
        or edited.input_fingerprint != current.input_fingerprint
        or edited.original_content_fingerprint != original.original_content_fingerprint
        or edited.feedback_text != data.edited_text
        or edited.criterion_ids != tuple(data.criterion_ids)
        or edited.evidence_span_ids != tuple(data.evidence_span_ids)
        or edited.original_generation_source is not original.generation_source
        or edited.original_generated_at != original.draft.generated_at
        or edited.edited_content_fingerprint != compute_edited_feedback_content_fingerprint(edited)
        or marks is None
        or marks != _trusted_mark_summary(current.request)
    ):
        raise RuntimeError("Invalid successful edited feedback result.")

    return FeedbackEditValidationResponse(
        status="checks_passed", trusted_mark_summary=marks, word_count=validation.word_count,
        candidate=FeedbackEditedCandidateResponse(
            feedback_text=edited.feedback_text, criterion_ids=edited.criterion_ids,
            evidence_span_ids=edited.evidence_span_ids, original_generation_source=edited.original_generation_source,
            original_generated_at=edited.original_generated_at, input_fingerprint=edited.input_fingerprint,
            original_content_fingerprint=edited.original_content_fingerprint,
            edited_content_fingerprint=edited.edited_content_fingerprint,
        ),
    )


@router.post("/validate", response_model=FeedbackEditValidationResponse)
async def validate_feedback_edit(
    data: FeedbackEditValidationRequest,
    teacher: Annotated[SessionUserSchema, Depends(require_feedback_teacher)],
    sources: Annotated[TrustedFeedbackSources | None, Depends(get_feedback_sources)],
    repositories: Annotated[RubricRepositoryFactory, Depends(get_feedback_rubric_repository)],
    originals: Annotated[TrustedOriginalFeedbackReader | None, Depends(get_feedback_original_reader)],
) -> FeedbackEditValidationResponse:
    if sources is None:
        raise Error.SOURCES_UNAVAILABLE.exception()
    if originals is None:
        raise Error.ORIGINAL_READER_UNAVAILABLE.exception()

    prepared = await prepare_feedback(data, teacher, sources, repositories)
    original = await read_original_feedback(data, prepared, originals)
    # Reads reflect the state observed at their respective boundaries.
    try:
        current = await prepare_feedback(data, teacher, sources, repositories, refresh_of=prepared)
    except HTTPException as error:
        if error.status_code != 409:
            raise
        raise Error.ORIGINAL_BINDING_STALE.exception() from None
    result = validate_edited_feedback(
        current.request, original.draft, edited_text=data.edited_text, criterion_ids=data.criterion_ids,
        evidence_span_ids=data.evidence_span_ids, expected_input_fingerprint=original.input_fingerprint,
        expected_original_content_fingerprint=original.original_content_fingerprint,
        expected_generation_source=original.generation_source, access_context=current.access_context,
        expected_source=current.expected_source, expected_approved_rubric=current.expected_approved_rubric,
        controlled_synthetic_fixture=current.controlled_synthetic_fixture,
    )
    return _project_edit(data, current, original, result)
