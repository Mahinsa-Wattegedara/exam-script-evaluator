"""Module 4 draft generation router. Registration belongs to the shared app."""

from copy import deepcopy
from dataclasses import replace
import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import TypeAdapter
from pydantic_core import PydanticSerializationError

from app.schemas.auth import SessionUserSchema
from app.schemas.feedback import FeedbackDraft, FeedbackDraftStatus
from app.schemas.feedback_api import (
    FeedbackEditValidationRequest,
    FeedbackEditValidationResponse,
    FeedbackEditedCandidateResponse,
    FeedbackGenerationRequest,
    FeedbackGenerationResponse,
    FeedbackMarkSummary,
    FeedbackValidationIssueResponse,
)
from app.services.feedback.api_dependencies import (
    FeedbackServiceFactory,
    RubricRepositoryFactory,
    TrustedFeedbackSources,
    TrustedOriginalFeedback,
    TrustedOriginalFeedbackIssuer,
    TrustedOriginalFeedbackReader,
    PreparedFeedback,
    get_feedback_original_issuer,
    get_feedback_original_reader,
    get_feedback_rubric_repository,
    get_feedback_service,
    get_feedback_sources,
    prepare_feedback,
    read_exact_original_feedback,
    read_original_feedback,
    require_feedback_teacher,
)
from app.services.feedback.api_errors import FeedbackAPIError as Error, FeedbackRoute, read_trusted
from app.services.feedback.original_candidates import (
    CheckedGeneration,
    OriginalIssuanceError,
    OriginalRecord,
    _ClockError,
    _identity,
    _snapshot,
)
from app.services.feedback.service import FeedbackServiceResult, FeedbackServiceStatus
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
_GENERATION_RESPONSE = TypeAdapter(FeedbackGenerationResponse)


@router.post("/generate", response_model=FeedbackGenerationResponse)
async def generate_feedback(
    data: FeedbackGenerationRequest,
    teacher: Annotated[SessionUserSchema, Depends(require_feedback_teacher)],
    sources: Annotated[TrustedFeedbackSources | None, Depends(get_feedback_sources)],
    repositories: Annotated[RubricRepositoryFactory, Depends(get_feedback_rubric_repository)],
    services: Annotated[FeedbackServiceFactory, Depends(get_feedback_service)],
    issuer: Annotated[TrustedOriginalFeedbackIssuer | None, Depends(get_feedback_original_issuer)],
    originals: Annotated[TrustedOriginalFeedbackReader | None, Depends(get_feedback_original_reader)],
) -> FeedbackGenerationResponse:
    prepared = await prepare_feedback(data, teacher, sources, repositories)
    if issuer is None:
        raise Error.PROVIDER_UNAVAILABLE.exception()
    if originals is None:
        raise Error.ORIGINAL_READER_UNAVAILABLE.exception()
    async with services() as service:
        result = await service.generate(
            prepared.request, access_context=prepared.access_context, expected_source=prepared.expected_source,
            expected_approved_rubric=prepared.expected_approved_rubric,
            controlled_synthetic_fixture=prepared.controlled_synthetic_fixture,
        )

    if result.status is FeedbackServiceStatus.BLOCKED_INPUT:
        raise Error.SNAPSHOT_UNVERIFIED.exception()

    if result.status not in (FeedbackServiceStatus.VALIDATED_CANDIDATE, FeedbackServiceStatus.VALIDATED_FALLBACK):
        return _project_generation(result)

    candidate = result.draft
    if (
        not isinstance(candidate, FeedbackDraft)
        or candidate.status is not FeedbackDraftStatus.DRAFT_READY
        or candidate.generated_by is not result.returned_source
        or candidate.input_fingerprint != prepared.input_fingerprint
        or result.input_fingerprint != prepared.input_fingerprint
    ):
        raise Error.CANDIDATE_BINDING.exception()

    current = await prepare_feedback(data, teacher, sources, repositories, refresh_of=prepared)
    try:
        expected = _snapshot(candidate)
        fingerprint = compute_original_feedback_content_fingerprint(expected)
        identity = _identity(teacher.username, current.expected_source, current.input_fingerprint, fingerprint)
        expected_payload = expected.model_dump_json()
        response = _preflight_generation(result, candidate.model_copy(deep=True), fingerprint, current)
    except (ValueError, PydanticSerializationError):
        # ValueError here is limited to local snapshot, fingerprint and projection work.
        raise Error.CANDIDATE_IDENTITY.exception() from None

    checked = CheckedGeneration(
        deepcopy(current), replace(result, draft=expected.model_copy(deep=True)), fingerprint,
    )
    try:
        commitment = await read_trusted(
            issuer.issue(checked), inaccessible=Error.ORIGINAL_INACCESSIBLE,
            stale=Error.ORIGINAL_BINDING_STALE, unavailable=Error.PROVIDER_UNAVAILABLE,
        )
    except (OriginalIssuanceError, _ClockError):
        # The issuer reconciles uncertain writes. Its final clock check may fail directly.
        raise Error.PROVIDER_UNAVAILABLE.exception() from None
    if (
        not isinstance(commitment, OriginalRecord)
        or commitment.identity != identity
        or commitment.draft_json != expected_payload
    ):
        raise Error.CANDIDATE_BINDING.exception()

    final_input = await prepare_feedback(data, teacher, sources, repositories, refresh_of=current)
    final_original = await read_exact_original_feedback(
        final_input, originals, fingerprint, requested_input_fingerprint=final_input.input_fingerprint,
    )
    _require_exact_draft(final_original, expected_payload)
    return response


def _project_generation(
    result: FeedbackServiceResult, draft: FeedbackDraft | None = None, fingerprint: str | None = None,
) -> FeedbackGenerationResponse:
    return FeedbackGenerationResponse(
        status=result.status,
        requested_mode=result.requested_mode,
        returned_source=result.returned_source if draft is not None else None,
        draft=draft,
        trusted_mark_summary=result.trusted_mark_summary if draft is not None else None,
        input_fingerprint=result.input_fingerprint if draft is not None else None,
        original_content_fingerprint=fingerprint,
        failure_reason=result.primary_failure.reason if result.primary_failure else None,
        fallback_attempted=result.fallback_attempted,
        message=result.message,
        warnings=result.warnings,
    )


def _preflight_generation(
    result: FeedbackServiceResult, draft: FeedbackDraft, fingerprint: str, current: PreparedFeedback,
) -> FeedbackGenerationResponse:
    response = _project_generation(result, draft, fingerprint)
    marks = _trusted_mark_summary(current.request)
    if (
        response.status is not result.status
        or response.returned_source is not draft.generated_by
        or response.draft != draft
        or response.input_fingerprint != current.input_fingerprint
        or response.original_content_fingerprint != fingerprint
        or marks is None
        or response.trusted_mark_summary != FeedbackMarkSummary.model_validate(marks)
        or response.requires_teacher_review is not True
        or response.real_publication_allowed is not False
    ):
        raise ValueError("The checked response does not match the trusted generation result.")
    # The default typed FastAPI response validates the existing model and
    # serializes directly through a Pydantic adapter with aliases enabled.
    projected = _GENERATION_RESPONSE.validate_python(response, from_attributes=True)
    payload = json.loads(_GENERATION_RESPONSE.dump_json(projected, by_alias=True))
    if payload["draft"] != draft.model_dump(mode="json", by_alias=True):
        raise ValueError("The serialized checked draft does not match its projection.")
    return response


def _exact_draft_payload(original: TrustedOriginalFeedback) -> str:
    try:
        return _snapshot(original.draft).model_dump_json()
    except (ValueError, PydanticSerializationError):
        raise Error.ORIGINAL_BINDING_STALE.exception() from None


def _require_exact_draft(original: TrustedOriginalFeedback, expected_payload: str) -> None:
    if _exact_draft_payload(original) != expected_payload:
        raise Error.ORIGINAL_BINDING_STALE.exception()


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
    expected_payload = _exact_draft_payload(original)
    # Reads reflect the state observed at their respective boundaries.
    try:
        current = await prepare_feedback(data, teacher, sources, repositories, refresh_of=prepared)
    except HTTPException as error:
        if error.status_code != 409:
            raise
        raise Error.ORIGINAL_BINDING_STALE.exception() from None
    result = validate_edited_feedback(
        current.request, original.draft.model_copy(deep=True), edited_text=data.edited_text, criterion_ids=data.criterion_ids,
        evidence_span_ids=data.evidence_span_ids, expected_input_fingerprint=original.input_fingerprint,
        expected_original_content_fingerprint=original.original_content_fingerprint,
        expected_generation_source=original.generation_source, access_context=current.access_context,
        expected_source=current.expected_source, expected_approved_rubric=current.expected_approved_rubric,
        controlled_synthetic_fixture=current.controlled_synthetic_fixture,
    )
    response = _project_edit(data, current, original, result)
    if response.status == "checks_passed":
        final_original = await read_original_feedback(data, current, originals)
        _require_exact_draft(final_original, expected_payload)
    return response
