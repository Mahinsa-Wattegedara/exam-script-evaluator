"""Orchestrate one synthetic feedback operation with at most one local fallback.

Captured authorization facts and the request belong to this generation-time
snapshot. The service does not retrieve current sources or confer approval.
"""

from dataclasses import dataclass, replace
from enum import Enum
import logging
import re
from time import monotonic
from typing import TypedDict, TypeVar

from pydantic import BaseModel

from app.schemas.approved_rubric import ApprovedRubricResponse
from app.schemas.feedback import (
    ExpectedFeedbackSource, FeedbackDraft, FeedbackDraftStatus,
    FeedbackEligibilityAccessContext, FeedbackEligibilityStatus,
    FeedbackInputEligibilityResult, FeedbackRequest, GenerationSource,
    _validated_feedback_request_snapshot, compute_feedback_input_fingerprint,
    evaluate_feedback_input_eligibility,
)
from app.services.feedback.factory import create_feedback_generator
from app.services.feedback.llm_client import (
    FeedbackLLMClient, FeedbackLLMClientError, FeedbackLLMConfigurationError,
    FeedbackLLMFailureCategory, FeedbackLLMRequestError, FeedbackLLMResponseError,
    FeedbackLLMResponseTooLargeError,
)
from app.services.feedback.validation import (
    FeedbackValidationIssue, FeedbackValidationIssueCode, FeedbackValidationResult,
    FeedbackValidationStatus, TrustedMarkSummary, _trusted_mark_summary,
    validate_feedback_draft,
)


class FeedbackServiceStatus(str, Enum):
    BLOCKED_INPUT = "blocked_input"
    VALIDATED_CANDIDATE = "validated_candidate"
    VALIDATED_FALLBACK = "validated_fallback"
    NEEDS_TEACHER_REVIEW = "needs_teacher_review"


class FeedbackServiceFailureReason(str, Enum):
    INVALID_INPUT = "invalid_input"
    INELIGIBLE_INPUT = "ineligible_input"
    SNAPSHOT_INTEGRITY_FAILURE = "snapshot_integrity_failure"
    UNSUPPORTED_MARK_REPRESENTATION = "unsupported_mark_representation"
    INVALID_CONFIGURATION = "invalid_configuration"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_REJECTED_REQUEST = "provider_rejected_request"
    INVALID_PROVIDER_RESPONSE = "invalid_provider_response"
    UNRECOGNIZED_PROVIDER_FAILURE = "unrecognized_provider_failure"
    CANDIDATE_VALIDATION_FAILED = "candidate_validation_failed"
    CANDIDATE_INTEGRITY_FAILURE = "candidate_integrity_failure"
    TEMPLATE_REQUIRES_REVIEW = "template_requires_review"
    FALLBACK_VALIDATION_FAILED = "fallback_validation_failed"


@dataclass(frozen=True)
class FeedbackServiceFailure:
    reason: FeedbackServiceFailureReason
    provider_category: FeedbackLLMFailureCategory | None = None
    http_status: int | None = None
    validation_issue_codes: tuple[FeedbackValidationIssueCode, ...] = ()


@dataclass(frozen=True)
class FeedbackServiceResult:
    """A detached draft is mutable and carries no approval authority."""

    status: FeedbackServiceStatus
    requested_mode: str
    returned_source: GenerationSource | None = None
    draft: FeedbackDraft | None = None
    trusted_mark_summary: TrustedMarkSummary | None = None
    input_fingerprint: str | None = None
    eligibility_status: FeedbackEligibilityStatus | None = None
    primary_failure: FeedbackServiceFailure | None = None
    fallback_failure: FeedbackServiceFailure | None = None
    llm_invocations: int = 0
    template_invocations: int = 0
    message: str = ""
    warnings: tuple[str, ...] = ()
    duration_ms: float = 0.0

    @property
    def fallback_attempted(self) -> bool:
        return self.requested_mode == "llm" and self.template_invocations == 1

    @property
    def requires_teacher_review(self) -> bool:
        return True

    @property
    def real_publication_allowed(self) -> bool:
        return False


class _TrustedInputs(TypedDict):
    access_context: FeedbackEligibilityAccessContext | None
    expected_source: ExpectedFeedbackSource | None
    expected_approved_rubric: ApprovedRubricResponse | None
    controlled_synthetic_fixture: FeedbackRequest | None


@dataclass(frozen=True)
class _Operation:
    request: FeedbackRequest
    trusted: _TrustedInputs
    fingerprint: str
    marks: TrustedMarkSummary
    request_values: dict[str, object]


@dataclass(frozen=True)
class _Attempt:
    status: FeedbackServiceStatus
    failure: FeedbackServiceFailure | None = None
    draft: FeedbackDraft | None = None
    marks: TrustedMarkSummary | None = None
    eligibility_status: FeedbackEligibilityStatus | None = None
    can_fallback: bool = False


Status = FeedbackServiceStatus
Reason = FeedbackServiceFailureReason
Code = FeedbackValidationIssueCode
Category = FeedbackLLMFailureCategory
Eligibility = FeedbackEligibilityStatus
_LOGGER = logging.getLogger(__name__)
_REVIEW_MESSAGE = "Suitable feedback could not be generated. Teacher review is required."
_FALLBACK_WARNING = "The LLM candidate was unavailable or unsuitable. A validated template was used. Teacher review is required."
_SYNTHETIC_WARNING = "Synthetic feedback candidate. Teacher review and approval are required before release."
_Model = TypeVar("_Model", bound=BaseModel)
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_FALLBACK_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})
_FALLBACK_TRANSPORT_CATEGORIES = frozenset({
    Category.CONNECTION_TIMEOUT, Category.CONNECTION_ERROR, Category.POOL_TIMEOUT,
    Category.READ_TIMEOUT, Category.WRITE_TIMEOUT, Category.TRANSPORT_ERROR, Category.DEADLINE_EXCEEDED,
})
_FALLBACK_CONTENT_CODES = frozenset({
    Code.EMPTY_FEEDBACK, Code.INVALID_FEEDBACK_TEXT, Code.OVERSIZED_FEEDBACK,
    Code.WORD_COUNT_OUT_OF_RANGE, Code.ACTIONABLE_IMPROVEMENT_NOT_DETECTED,
    Code.INVALID_CRITERION_REFERENCE, Code.DUPLICATE_CRITERION_REFERENCE,
    Code.UNKNOWN_CRITERION_REFERENCE, Code.INCOMPLETE_CRITERION_COVERAGE,
    Code.INVALID_EVIDENCE_REFERENCE, Code.DUPLICATE_EVIDENCE_REFERENCE,
    Code.UNKNOWN_EVIDENCE_REFERENCE, Code.UNVERIFIED_MARK_CLAIM, Code.DRAFT_NOT_READY,
})
_INTEGRITY_CODES = frozenset({
    Code.INVALID_INPUT, Code.INELIGIBLE_INPUT, Code.INVALID_EXPECTED_SOURCE,
    Code.SOURCE_BINDING_MISMATCH, Code.INVALID_FINGERPRINT, Code.STALE_DRAFT,
    Code.GENERATION_SOURCE_MISMATCH, Code.INVALID_TIMESTAMP, Code.INVALID_DRAFT,
})


def _copy_trusted_model(value: object, model: type[_Model]) -> _Model | None:
    if not isinstance(value, model):
        return None
    return model.model_validate(value.model_dump(mode="python", warnings=False))


def _eligible(outcome: FeedbackInputEligibilityResult) -> bool:
    return (
        outcome.status is Eligibility.ELIGIBLE_SYNTHETIC and outcome.eligible is True
        and outcome.synthetic_only is True and outcome.real_publication_allowed is False
    )


def _provider_failure(error: FeedbackLLMClientError) -> _Attempt:
    """Classify by exact known type and consistent, sanitized metadata."""
    category = getattr(error, "category", None)
    status = getattr(error, "status_code", None)
    reason = Reason.UNRECOGNIZED_PROVIDER_FAILURE
    fallback = False
    known = False
    if type(category) is Category:
        if type(error) is FeedbackLLMConfigurationError and category is Category.CONFIGURATION_ERROR and status is None:
            reason, known = Reason.INVALID_CONFIGURATION, True
        elif type(error) is FeedbackLLMRequestError:
            if category is Category.HTTP_ERROR and type(status) is int and 100 <= status <= 599:
                fallback = status in _FALLBACK_HTTP_STATUSES
                reason = Reason.PROVIDER_UNAVAILABLE if fallback else Reason.PROVIDER_REJECTED_REQUEST
                known = True
            elif category in _FALLBACK_TRANSPORT_CATEGORIES and status is None:
                reason, known, fallback = Reason.PROVIDER_UNAVAILABLE, True, True
        elif status is None and (
            (type(error) is FeedbackLLMResponseError and category is Category.INVALID_RESPONSE)
            or (type(error) is FeedbackLLMResponseTooLargeError and category is Category.RESPONSE_TOO_LARGE)
        ):
            reason, known, fallback = Reason.INVALID_PROVIDER_RESPONSE, True, True
    failure = FeedbackServiceFailure(reason, category if known else None, status if known else None)
    return _Attempt(Status.NEEDS_TEACHER_REVIEW, failure, can_fallback=fallback)


def _binding_issues(draft: object, fingerprint: str, source: GenerationSource) -> tuple[FeedbackValidationIssueCode, ...]:
    """Guard bindings the common validator may not reach after an early rejection."""
    if not isinstance(draft, FeedbackDraft):
        return (Code.INVALID_DRAFT,)
    metadata = vars(draft)
    issues = []
    supplied = metadata.get("input_fingerprint")
    if type(supplied) is not str or not _FINGERPRINT.fullmatch(supplied):
        issues.append(Code.INVALID_FINGERPRINT)
    elif supplied != fingerprint:
        issues.append(Code.STALE_DRAFT)
    if metadata.get("generated_by") is not source:
        issues.append(Code.GENERATION_SOURCE_MISMATCH)
    if type(metadata.get("status")) is not FeedbackDraftStatus:
        issues.append(Code.INVALID_DRAFT)
    return tuple(issues)


def _integrity_failure(codes: tuple[FeedbackValidationIssueCode, ...] = ()) -> _Attempt:
    return _Attempt(
        Status.NEEDS_TEACHER_REVIEW,
        FeedbackServiceFailure(Reason.CANDIDATE_INTEGRITY_FAILURE, validation_issue_codes=codes),
    )


def _validate_candidate(operation: _Operation, draft: FeedbackDraft, source: GenerationSource) -> _Attempt:
    result = validate_feedback_draft(
        operation.request, draft, **operation.trusted, expected_generation_source=source,
    )
    if type(result) is not FeedbackValidationResult or type(result.status) is not FeedbackValidationStatus:
        return _integrity_failure()
    if type(result.issues) is not tuple or any(
        type(issue) is not FeedbackValidationIssue or type(issue.code) is not Code for issue in result.issues
    ):
        return _integrity_failure()
    codes = tuple(issue.code for issue in result.issues)
    if result.status is FeedbackValidationStatus.BLOCKED_INPUT:
        eligibility = result.eligibility_status
        return _Attempt(
            Status.BLOCKED_INPUT,
            FeedbackServiceFailure(Reason.INELIGIBLE_INPUT, validation_issue_codes=codes),
            eligibility_status=eligibility if type(eligibility) is Eligibility else None,
        )

    binding = _binding_issues(draft, operation.fingerprint, source)
    codes = tuple(dict.fromkeys((*codes, *binding)))
    if result.status is FeedbackValidationStatus.CHECKS_PASSED:
        if (
            codes or result.input_fingerprint != operation.fingerprint
            or type(result.trusted_mark_summary) is not TrustedMarkSummary
            or result.trusted_mark_summary != operation.marks
            or draft.status is not FeedbackDraftStatus.DRAFT_READY
            or type(draft.feedback_text) is not str or not draft.feedback_text.strip()
            or result.requires_teacher_review is not True or result.real_publication_allowed is not False
        ):
            return _integrity_failure(codes)
        # Replace candidate-controlled warning metadata on the detached copy.
        # The validated text, references, source, timestamp and fingerprint stay intact.
        detached = draft.model_copy(deep=True, update={"warnings": [_SYNTHETIC_WARNING]})
        return _Attempt(Status.VALIDATED_CANDIDATE, draft=detached, marks=result.trusted_mark_summary)

    if not codes or binding or any(code in _INTEGRITY_CODES for code in codes):
        return _integrity_failure(codes)
    if result.input_fingerprint not in (None, operation.fingerprint):
        return _integrity_failure(codes)
    summary = result.trusted_mark_summary
    if summary is not None and (type(summary) is not TrustedMarkSummary or summary != operation.marks):
        return _integrity_failure(codes)
    reason = Reason.CANDIDATE_VALIDATION_FAILED if source is GenerationSource.LLM_API else Reason.TEMPLATE_REQUIRES_REVIEW
    if Code.UNSAFE_MARK_REPRESENTATION in codes:
        reason = Reason.UNSUPPORTED_MARK_REPRESENTATION
    return _Attempt(
        Status.NEEDS_TEACHER_REVIEW, FeedbackServiceFailure(reason, validation_issue_codes=codes),
        can_fallback=(source is GenerationSource.LLM_API and all(code in _FALLBACK_CONTENT_CODES for code in codes)),
    )


def _same_snapshot(operation: _Operation, generation_copy: FeedbackRequest) -> bool:
    try:
        return (
            generation_copy.model_dump(mode="python", warnings=False)
            == operation.request_values
            and compute_feedback_input_fingerprint(generation_copy) == operation.fingerprint
        )
    except (TypeError, ValueError):
        return False


def _finish_result(result: FeedbackServiceResult, started: float) -> FeedbackServiceResult:
    warnings = ()
    if result.status is Status.VALIDATED_CANDIDATE:
        message = "A feedback candidate passed automated checks. Teacher review is required."
    elif result.status is Status.VALIDATED_FALLBACK:
        message, warnings = _FALLBACK_WARNING, (_FALLBACK_WARNING,)
    elif result.status is Status.BLOCKED_INPUT:
        message = "Feedback input did not pass eligibility checks. Teacher review is required."
        if result.eligibility_status is Eligibility.BLOCKED_MISSING_EVIDENCE:
            message = "Approved answer evidence is unavailable. Teacher review is required."
    else:
        message = _REVIEW_MESSAGE

    result = replace(result, message=message, warnings=warnings, duration_ms=(monotonic() - started) * 1000)
    failure = result.primary_failure
    category = failure.provider_category.value if failure and failure.provider_category else None
    _LOGGER.info(
        "feedback_generation mode=%s outcome=%s provider_category=%s http_status=%s fallback=%s duration_ms=%.3f",
        result.requested_mode, result.status.value, category,
        failure.http_status if failure else None, result.fallback_attempted, result.duration_ms,
    )
    return result


class FeedbackService:
    """Select and validate feedback from a trusted template or injected LLM mode."""

    def __init__(self, *, mode: str = "template", llm_client: FeedbackLLMClient | None = None) -> None:
        if type(mode) is not str or mode not in ("template", "llm"):
            raise FeedbackLLMConfigurationError("Feedback service mode must be template or llm.")
        if mode == "llm" and not isinstance(llm_client, FeedbackLLMClient):
            raise FeedbackLLMConfigurationError("LLM mode requires an injected feedback client.")
        self._mode = mode
        self._llm_client = llm_client

    def _blocked(self, reason: FeedbackServiceFailureReason, eligibility: FeedbackEligibilityStatus | None = None) -> FeedbackServiceResult:
        return FeedbackServiceResult(
            Status.BLOCKED_INPUT, self._mode, primary_failure=FeedbackServiceFailure(reason),
            eligibility_status=eligibility,
        )

    async def _attempt(self, operation: _Operation, mode: str) -> _Attempt:
        source = GenerationSource.LLM_API if mode == "llm" else GenerationSource.TEMPLATE
        generator = create_feedback_generator("llm", llm_client=self._llm_client) if mode == "llm" else create_feedback_generator("template")
        generation_copy = operation.request.model_copy(deep=True)
        provider_problem = None
        try:
            draft = await generator.generate(generation_copy)
        except FeedbackLLMClientError as error:
            if mode != "llm":
                raise
            provider_problem = _provider_failure(error)
        if not _same_snapshot(operation, generation_copy):
            return _Attempt(Status.BLOCKED_INPUT, FeedbackServiceFailure(Reason.SNAPSHOT_INTEGRITY_FAILURE))
        if provider_problem is not None:
            return provider_problem
        return _validate_candidate(operation, draft, source)

    def _result(
        self, operation: _Operation, attempt: _Attempt, *,
        primary: FeedbackServiceFailure | None = None, fallback_attempted: bool = False,
    ) -> FeedbackServiceResult:
        status = attempt.status
        if fallback_attempted and status is Status.VALIDATED_CANDIDATE:
            status = Status.VALIDATED_FALLBACK
        failed_fallback = attempt.failure if fallback_attempted else None
        if failed_fallback is not None and failed_fallback.reason is Reason.TEMPLATE_REQUIRES_REVIEW:
            failed_fallback = replace(failed_fallback, reason=Reason.FALLBACK_VALIDATION_FAILED)
        draft = attempt.draft
        summary = attempt.marks if draft is not None else operation.marks if status is not Status.BLOCKED_INPUT else None
        return FeedbackServiceResult(
            status, self._mode,
            returned_source=draft.generated_by if draft is not None else None,
            draft=draft, trusted_mark_summary=summary,
            input_fingerprint=operation.fingerprint if draft is not None else None,
            eligibility_status=attempt.eligibility_status if status is Status.BLOCKED_INPUT else Eligibility.ELIGIBLE_SYNTHETIC,
            primary_failure=primary if fallback_attempted else attempt.failure,
            fallback_failure=failed_fallback,
            llm_invocations=int(self._mode == "llm"),
            template_invocations=int(self._mode == "template" or fallback_attempted),
        )

    async def generate(
        self, request: FeedbackRequest, *,
        access_context: FeedbackEligibilityAccessContext | None = None,
        expected_source: ExpectedFeedbackSource | None = None,
        expected_approved_rubric: ApprovedRubricResponse | None = None,
        controlled_synthetic_fixture: FeedbackRequest | None = None,
    ) -> FeedbackServiceResult:
        """Generate within a captured synthetic snapshot and return a review-only outcome."""
        started = monotonic()
        result = await self._generate(
            request, access_context=access_context, expected_source=expected_source,
            expected_approved_rubric=expected_approved_rubric,
            controlled_synthetic_fixture=controlled_synthetic_fixture,
        )
        return _finish_result(result, started)

    async def _generate(
        self, request: FeedbackRequest, *,
        access_context: FeedbackEligibilityAccessContext | None = None,
        expected_source: ExpectedFeedbackSource | None = None,
        expected_approved_rubric: ApprovedRubricResponse | None = None,
        controlled_synthetic_fixture: FeedbackRequest | None = None,
    ) -> FeedbackServiceResult:
        if isinstance(request, FeedbackRequest) and controlled_synthetic_fixture is request:
            return self._blocked(Reason.INELIGIBLE_INPUT, Eligibility.BLOCKED_SYNTHETIC_FIXTURE)
        try:
            snapshot = _validated_feedback_request_snapshot(request)
        except ValueError:
            return self._blocked(Reason.INVALID_INPUT, Eligibility.BLOCKED_INVALID_INPUT)
        try:
            source = _copy_trusted_model(expected_source, ExpectedFeedbackSource)
            rubric = _copy_trusted_model(expected_approved_rubric, ApprovedRubricResponse)
        except (TypeError, ValueError):
            return self._blocked(Reason.INELIGIBLE_INPUT, Eligibility.BLOCKED_STALE_SOURCE)
        try:
            fixture = _copy_trusted_model(controlled_synthetic_fixture, FeedbackRequest)
        except (TypeError, ValueError):
            return self._blocked(Reason.INELIGIBLE_INPUT, Eligibility.BLOCKED_SYNTHETIC_FIXTURE)
        trusted: _TrustedInputs = {
            "access_context": access_context, "expected_source": source,
            "expected_approved_rubric": rubric, "controlled_synthetic_fixture": fixture,
        }
        eligibility = evaluate_feedback_input_eligibility(snapshot, **trusted)
        if not _eligible(eligibility):
            return self._blocked(Reason.INELIGIBLE_INPUT, eligibility.status)
        try:
            fingerprint = compute_feedback_input_fingerprint(snapshot)
        except ValueError:
            return self._blocked(Reason.INVALID_INPUT, Eligibility.BLOCKED_INVALID_INPUT)
        marks = _trusted_mark_summary(snapshot)
        if marks is None:
            return FeedbackServiceResult(
                Status.NEEDS_TEACHER_REVIEW, self._mode, eligibility_status=eligibility.status,
                primary_failure=FeedbackServiceFailure(Reason.UNSUPPORTED_MARK_REPRESENTATION),
            )

        operation = _Operation(snapshot, trusted, fingerprint, marks, snapshot.model_dump(mode="python", warnings=False))
        initial = await self._attempt(operation, self._mode)
        if self._mode != "llm" or not initial.can_fallback:
            return self._result(operation, initial)

        if not _same_snapshot(operation, snapshot):
            return FeedbackServiceResult(
                Status.BLOCKED_INPUT, self._mode, llm_invocations=1, primary_failure=initial.failure,
                fallback_failure=FeedbackServiceFailure(Reason.SNAPSHOT_INTEGRITY_FAILURE),
            )
        rechecked = evaluate_feedback_input_eligibility(snapshot, **trusted)
        if not _eligible(rechecked):
            return FeedbackServiceResult(
                Status.BLOCKED_INPUT, self._mode, eligibility_status=rechecked.status, llm_invocations=1,
                primary_failure=initial.failure, fallback_failure=FeedbackServiceFailure(Reason.INELIGIBLE_INPUT),
            )

        fallback = await self._attempt(operation, "template")
        return self._result(operation, fallback, primary=initial.failure, fallback_attempted=True)
