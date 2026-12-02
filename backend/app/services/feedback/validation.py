"""Offline common checks for Module 4 synthetic feedback candidates.

The trusted caller supplies previously established source and ownership facts.
Passing these checks always requires teacher review. Reference membership and
lexical screening cannot verify educational or semantic correctness.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
import hmac
import re

from pydantic import ValidationError

from app.schemas.approved_rubric import ApprovedRubricResponse
from app.schemas.feedback import (
    AnswerEvidenceStatus,
    CriterionStatus,
    ExpectedFeedbackSource,
    FeedbackDraft,
    FeedbackDraftStatus,
    FeedbackEligibilityAccessContext,
    FeedbackEligibilityStatus,
    FeedbackRequest,
    GenerationSource,
    _validated_feedback_request_snapshot,
    compute_feedback_input_fingerprint,
    evaluate_feedback_input_eligibility,
)
from app.services.feedback.llm_client import (
    MAX_GENERATED_TEXT_BYTES,
    FeedbackLLMResponseTooLargeError,
    _generated_text_size,
)
from app.services.feedback.template import _format_mark, _sum_formatted_marks


class FeedbackValidationStatus(str, Enum):
    BLOCKED_INPUT = "blocked_input"
    FAILED_CHECKS = "failed_checks"
    CHECKS_PASSED = "checks_passed"


class FeedbackValidationIssueCode(str, Enum):
    INVALID_INPUT = "invalid_input"
    INELIGIBLE_INPUT = "ineligible_input"
    INVALID_EXPECTED_SOURCE = "invalid_expected_source"
    INVALID_DRAFT = "invalid_draft"
    DRAFT_NOT_READY = "draft_not_ready"
    GENERATION_SOURCE_MISMATCH = "generation_source_mismatch"
    INVALID_TIMESTAMP = "invalid_timestamp"
    INVALID_FINGERPRINT = "invalid_fingerprint"
    STALE_DRAFT = "stale_draft"
    SOURCE_BINDING_MISMATCH = "source_binding_mismatch"
    EMPTY_FEEDBACK = "empty_feedback"
    INVALID_FEEDBACK_TEXT = "invalid_feedback_text"
    OVERSIZED_FEEDBACK = "oversized_feedback"
    WORD_COUNT_OUT_OF_RANGE = "word_count_out_of_range"
    ACTIONABLE_IMPROVEMENT_NOT_DETECTED = "actionable_improvement_not_detected"
    INVALID_CRITERION_REFERENCE = "invalid_criterion_reference"
    DUPLICATE_CRITERION_REFERENCE = "duplicate_criterion_reference"
    UNKNOWN_CRITERION_REFERENCE = "unknown_criterion_reference"
    INCOMPLETE_CRITERION_COVERAGE = "incomplete_criterion_coverage"
    INVALID_EVIDENCE_REFERENCE = "invalid_evidence_reference"
    DUPLICATE_EVIDENCE_REFERENCE = "duplicate_evidence_reference"
    UNKNOWN_EVIDENCE_REFERENCE = "unknown_evidence_reference"
    UNSAFE_MARK_REPRESENTATION = "unsafe_mark_representation"
    TEMPLATE_TOTAL_MISMATCH = "template_total_mismatch"
    TEMPLATE_BREAKDOWN_MISMATCH = "template_breakdown_mismatch"
    TEMPLATE_ACTIVITY_MISMATCH = "template_activity_mismatch"
    UNVERIFIED_MARK_CLAIM = "unverified_mark_claim"


@dataclass(frozen=True)
class FeedbackValidationIssue:
    code: FeedbackValidationIssueCode
    message: str


@dataclass(frozen=True)
class TrustedCriterionMark:
    criterion_id: str
    status: CriterionStatus
    awarded_marks: Decimal
    max_marks: Decimal


@dataclass(frozen=True)
class TrustedMarkSummary:
    criteria: tuple[TrustedCriterionMark, ...]
    total_awarded: Decimal
    total_maximum: Decimal


@dataclass(frozen=True)
class FeedbackValidationResult:
    status: FeedbackValidationStatus
    issues: tuple[FeedbackValidationIssue, ...] = ()
    word_count: int | None = None
    # Report the candidate's input binding only when it matched the authorized snapshot.
    input_fingerprint: str | None = None
    eligibility_status: FeedbackEligibilityStatus | None = None
    trusted_mark_summary: TrustedMarkSummary | None = None

    @property
    def passed(self) -> bool:
        return self.status is FeedbackValidationStatus.CHECKS_PASSED

    @property
    def requires_teacher_review(self) -> bool:
        return True

    @property
    def real_publication_allowed(self) -> bool:
        return False


def count_feedback_words(text: str) -> int:
    """Count whitespace-separated tokens, including hyphenations and numbers."""
    return len(text.split())


Code = FeedbackValidationIssueCode
Status = FeedbackValidationStatus

_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_SENTENCES = re.compile(r"[.!?]+(?:\s+|$)|[;\r\n]+")
_ACTION = re.compile(
    r"^(?:(?:starting|practice|reinforcement) activity:\s*|"
    r"(?:for practice|to improve|as an exercise|next),\s*|you (?:can|should)\s*)?"
    r"(?:please\s+)?(?:write|explain|compare|develop|practise|practice|apply|"
    r"draw|label|identify|revise|define|describe|solve|calculate|illustrate|"
    r"demonstrate|construct|outline|list|complete)\s+(.+)$",
    re.IGNORECASE,
)
_NEGATED_TARGET = re.compile(r"^(?:no|nothing|not|never)\b", re.IGNORECASE)
_TERM = re.compile(r"[^\W\d_]+")
_GENERIC_TERMS = frozenset("""
    about activity all also and any answer are can compare concept concepts
    demonstrate describe develop each example examples explain explanation explanations
    for from how identify improve in into its learn list make more next of on only
    one other our part practice practise question requirement requirements response
    revise rubric show short some study such than that the their them then these
    they this those through to together try use using what when where which who
    why will with without work write writing you your
""".split())


# Separate explicit grading contexts from bare academic numbers and fractions.
_GRADING_CLAIM = re.compile(
    r"\b(?:your|overall|final|teacher-selected)\s+(?:total|score|grade|marks?)"
    r"\s*(?:[:=]|\b(?:is|are|was|were|of)\b)\s*(?:[+-]?\d|[a-f][+-]?\b|(?:full|zero|no)\b)"
    r"|\byou\s+(?:received|earned|scored|got|were awarded)\s+"
    r"(?:[+-]?\d+(?:\.\d+)?\s*(?:marks?\b|points?\b|out of\b|/|%)|(?:full|zero|no)\s+marks?\b)"
    r"|\b(?:award|assign|give|recommend)\s+(?:(?:you|the student)\s+)?"
    r"(?:full\s+(?:marks?|credit)\b|[+-]?\d+(?:\.\d+)?\s*(?:marks?|points?)\b|(?:a\s+)?grade\s+of\b)"
    r"|\b(?:increase|decrease|raise|lower|change|revise|adjust)\s+(?:your|the)\s+(?:mark|score|grade)\s+to\b"
    r"|\b(?:score|grade|marks)\s*[:=]\s*(?:[+-]?\d|[a-f][+-]?\b)",
    re.IGNORECASE,
)


def _terms(text: str) -> set[str]:
    return {word for word in _TERM.findall(text.casefold()) if len(word) >= 3 and word not in _GENERIC_TERMS}


def _has_action(text: str, request: FeedbackRequest) -> bool:
    """Screen imperative clauses for a concrete target overlapping relevant rubric terms."""
    targets = [c for c in request.criteria if c.status is not CriterionStatus.COVERED]
    relevant = set().union(*(_terms(c.description) for c in targets or request.criteria))
    if not relevant:
        relevant = _terms(request.question_text)
    for clause in _SENTENCES.split(text):
        match = _ACTION.fullmatch(clause.strip())
        if match:
            target = match[1]
            if not _NEGATED_TARGET.match(target) and _terms(target) & relevant:
                return True
    return False


def _issue(code: FeedbackValidationIssueCode, message: str) -> FeedbackValidationIssue:
    return FeedbackValidationIssue(code, message)


def _valid_ids(value: object) -> bool:
    return type(value) is list and all(
        type(item) is str and bool(item) and item == item.strip() for item in value
    )


def _aware_timestamp(value: object) -> bool:
    try:
        return isinstance(value, datetime) and value.utcoffset() is not None
    except (TypeError, ValueError, OverflowError):
        return False


def _inspect_draft(draft: FeedbackDraft) -> tuple[FeedbackDraft | None, FeedbackValidationIssue | None]:
    if not isinstance(draft, FeedbackDraft):
        return None, _issue(Code.INVALID_DRAFT, "A feedback draft object is required.")
    raw = dict(vars(draft))
    text = raw.get("feedback_text")
    fingerprint = raw.get("input_fingerprint")
    warnings = raw.get("warnings")
    status = raw.get("status")
    if (
        (text is not None and type(text) is not str)
        or type(raw.get("generated_by")) is not GenerationSource
        or type(status) is not FeedbackDraftStatus
        or type(warnings) is not list
        or any(type(warning) is not str for warning in warnings)
        or bool(getattr(draft, "__pydantic_extra__", None))
    ):
        return None, _issue(Code.INVALID_DRAFT, "Feedback draft fields have invalid types.")
    if type(fingerprint) is not str or _FINGERPRINT.fullmatch(fingerprint) is None:
        return None, _issue(Code.INVALID_FINGERPRINT, "A canonical lowercase SHA-256 input fingerprint is required.")
    if not _aware_timestamp(raw.get("generated_at")):
        return None, _issue(Code.INVALID_TIMESTAMP, "The draft timestamp must be timezone-aware.")
    if not _valid_ids(raw.get("criterion_ids")):
        return None, _issue(Code.INVALID_CRITERION_REFERENCE, "Criterion IDs must be exact nonblank strings in a list.")
    if not _valid_ids(raw.get("evidence_span_ids")):
        return None, _issue(Code.INVALID_EVIDENCE_REFERENCE, "Evidence IDs must be exact nonblank strings in a list.")
    if status is FeedbackDraftStatus.DRAFT_READY and text is None:
        return None, _issue(Code.EMPTY_FEEDBACK, "Candidate feedback text is required.")
    if text is not None:
        try:
            _generated_text_size(text, MAX_GENERATED_TEXT_BYTES)
        except FeedbackLLMResponseTooLargeError:
            return None, _issue(Code.OVERSIZED_FEEDBACK, "Feedback exceeds the shared UTF-8 byte limit.")
        except UnicodeError:
            return None, _issue(Code.INVALID_FEEDBACK_TEXT, "Feedback must be valid UTF-8 text.")
        if not text.strip():
            return None, _issue(Code.EMPTY_FEEDBACK, "Candidate feedback text is required.")
    # Validate a raw mapping to avoid Pydantic serializer warnings with mutated data.
    # Subsequent text screening uses the original text rather than the normalized copy.
    try:
        return FeedbackDraft.model_validate(raw), None
    except (ValidationError, TypeError, ValueError):
        return None, _issue(Code.INVALID_DRAFT, "The draft does not match the feedback schema.")


def _criterion_issues(request: FeedbackRequest, ids: list[str]) -> list[FeedbackValidationIssue]:
    allowed = {criterion.criterion_id for criterion in request.criteria}
    supplied = set(ids)
    issues = []
    if len(supplied) != len(ids):
        issues.append(_issue(Code.DUPLICATE_CRITERION_REFERENCE, "Criterion references must be unique."))
    if supplied - allowed:
        issues.append(_issue(Code.UNKNOWN_CRITERION_REFERENCE, "A criterion reference is outside the authorized input."))
    if allowed - supplied:
        issues.append(_issue(Code.INCOMPLETE_CRITERION_COVERAGE, "Every selected criterion must be referenced."))
    return issues


def _evidence_issues(request: FeedbackRequest, ids: list[str]) -> list[FeedbackValidationIssue]:
    allowed = {span.span_id for span in request.evidence_spans}
    supplied = set(ids)
    issues = []
    if len(supplied) != len(ids):
        issues.append(_issue(Code.DUPLICATE_EVIDENCE_REFERENCE, "Evidence references must be unique."))
    if supplied - allowed:
        issues.append(_issue(Code.UNKNOWN_EVIDENCE_REFERENCE, "An evidence reference is outside the authorized transcript."))
    return issues


def _bounded_total(values: Iterable[Decimal]) -> Decimal | None:
    """Reuse the deterministic template's pure, bounded formatting and summation helpers."""
    formatted = []
    for value in values:
        mark = _format_mark(value)
        if mark is None:
            return None
        formatted.append(mark)
    total = _sum_formatted_marks(formatted)
    return total if total is not None and _format_mark(total) is not None else None


def _trusted_mark_summary(request: FeedbackRequest) -> TrustedMarkSummary | None:
    rows = tuple(
        TrustedCriterionMark(c.criterion_id, c.status, c.awarded_marks, c.max_marks)
        for c in request.criteria
    )
    awarded = _bounded_total(row.awarded_marks for row in rows)
    maximum = _bounded_total(row.max_marks for row in rows)
    if awarded is None or maximum is None:
        return None
    return TrustedMarkSummary(rows, awarded, maximum)


_TEMPLATE_GROUPS = (
    (CriterionStatus.COVERED, "Full credit"),
    (CriterionStatus.PARTIAL, "Partial credit"),
    (CriterionStatus.MISSING, "No credit"),
)
_TEMPLATE_PADDING = (
    "Use the rubric descriptions as a practice checklist; "
    "the selected marks remain unchanged."
)


def _template_consistency(
    request: FeedbackRequest, summary: TrustedMarkSummary, text: str
) -> FeedbackValidationIssue | None:
    """Compare the frozen template format positionally. This does not regenerate a draft."""
    total = f"{_format_mark(summary.total_awarded)}/{_format_mark(summary.total_maximum)}"
    blank = request.answer_evidence_status is AnswerEvidenceStatus.CONFIRMED_BLANK
    if blank:
        opening = f"This answer is recorded as a teacher-confirmed blank. The selected total is {total}."
    else:
        opening = (
            f"Your teacher-selected total is {total}. This draft explains those "
            "decisions; it does not reassess the answer and is for teacher review."
        )
    if not text.startswith(opening + " "):
        return _issue(Code.TEMPLATE_TOTAL_MISMATCH, "The template opening does not state the trusted total as required.")

    descriptions = {c.criterion_id: " ".join(c.description.split()) for c in request.criteria}
    groups = []
    for status, label in _TEMPLATE_GROUPS:
        entries = [
            f"{descriptions[row.criterion_id]} ({_format_mark(row.awarded_marks)}/{_format_mark(row.max_marks)})"
            for row in summary.criteria if row.status is status
        ]
        if entries:
            groups.append(label + ": " + "; ".join(entries) + ".")
    breakdown = " ".join((opening, *groups))
    if not text.startswith(breakdown + " "):
        return _issue(Code.TEMPLATE_BREAKDOWN_MISMATCH, "The template mark entries or status groups do not match the trusted criteria.")

    target = next((c for c in summary.criteria if c.status is CriterionStatus.MISSING), None)
    if target is None:
        target = next((c for c in summary.criteria if c.status is CriterionStatus.PARTIAL), summary.criteria[0])
    description = descriptions[target.criterion_id]
    if blank:
        activity = (
            f"Starting activity: write a short response addressing {description}, "
            "then use the rubric to build out the remaining requirements."
        )
    elif target.status is CriterionStatus.MISSING:
        activity = (
            f"Practice activity: write a short response addressing {description}, "
            "then compare it with the approved rubric."
        )
    elif target.status is CriterionStatus.PARTIAL:
        activity = (
            f"Practice activity: develop {description} in a concise response, "
            "then compare it with the approved rubric requirements."
        )
    else:
        activity = (
            f"Reinforcement activity: apply {description} to a new example and "
            "compare it with the rubric."
        )
    expected_text = breakdown + " " + activity
    if count_feedback_words(expected_text) < 40:
        expected_text += " " + _TEMPLATE_PADDING
    if text != expected_text:
        return _issue(Code.TEMPLATE_ACTIVITY_MISMATCH, "The template activity or trailing text differs from the expected format.")
    return None


def _check_candidate(
    request: FeedbackRequest, draft: FeedbackDraft, expected_source: GenerationSource
) -> FeedbackValidationResult:
    candidate, problem = _inspect_draft(draft)
    if candidate is None:
        return FeedbackValidationResult(
            Status.FAILED_CHECKS, (problem,),
            word_count=0 if problem.code is Code.EMPTY_FEEDBACK else None,
        )
    summary = _trusted_mark_summary(request)
    issues = []
    if summary is None:
        issues.append(_issue(Code.UNSAFE_MARK_REPRESENTATION, "Authorized marks cannot be represented and summed exactly within the supported bounds."))
    if candidate.status is not FeedbackDraftStatus.DRAFT_READY:
        issues.append(_issue(Code.DRAFT_NOT_READY, "The generator requires teacher review."))
        return FeedbackValidationResult(Status.FAILED_CHECKS, tuple(issues), trusted_mark_summary=summary)
    issues.extend(_criterion_issues(request, candidate.criterion_ids))
    issues.extend(_evidence_issues(request, candidate.evidence_span_ids))
    try:
        canonical = compute_feedback_input_fingerprint(request)
    except ValueError:
        return FeedbackValidationResult(
            Status.BLOCKED_INPUT, (_issue(Code.INVALID_INPUT, "The trusted input could not be fingerprinted."),)
        )
    fingerprint_matches = hmac.compare_digest(candidate.input_fingerprint, canonical)
    if not fingerprint_matches:
        issues.append(_issue(Code.STALE_DRAFT, "The draft belongs to a different input snapshot."))
    if candidate.generated_by is not expected_source:
        issues.append(_issue(Code.GENERATION_SOURCE_MISMATCH, "The draft source differs from the trusted expected source."))
    text = draft.feedback_text
    assert text is not None
    words = count_feedback_words(text)
    if not 40 <= words <= 100:
        issues.append(_issue(Code.WORD_COUNT_OUT_OF_RANGE, "Feedback must contain 40 to 100 words inclusive."))
    if expected_source is GenerationSource.TEMPLATE:
        if summary is not None:
            template_issue = _template_consistency(request, summary, text)
            if template_issue is not None:
                issues.append(template_issue)
    else:
        if not _has_action(text, request):
            issues.append(_issue(Code.ACTIONABLE_IMPROVEMENT_NOT_DETECTED, "A concrete rubric-related activity was not detected."))
        if _GRADING_CLAIM.search(text):
            issues.append(_issue(Code.UNVERIFIED_MARK_CLAIM, "Generated feedback contains an unverified grading claim."))
    return FeedbackValidationResult(
        Status.FAILED_CHECKS if issues else Status.CHECKS_PASSED, tuple(issues), word_count=words,
        input_fingerprint=canonical if fingerprint_matches else None,
        trusted_mark_summary=summary,
    )


def validate_feedback_draft(
    request: FeedbackRequest,
    draft: FeedbackDraft,
    *,
    access_context: FeedbackEligibilityAccessContext | None = None,
    expected_source: ExpectedFeedbackSource | None = None,
    expected_approved_rubric: ApprovedRubricResponse | None = None,
    controlled_synthetic_fixture: FeedbackRequest | None = None,
    expected_generation_source: GenerationSource | None = None,
) -> FeedbackValidationResult:
    """Check one candidate without generating, changing marks, or granting approval."""
    if isinstance(request, FeedbackRequest) and controlled_synthetic_fixture is request:
        return FeedbackValidationResult(
            Status.BLOCKED_INPUT,
            (_issue(Code.INELIGIBLE_INPUT, "The synthetic fixture must be independently controlled."),),
            eligibility_status=FeedbackEligibilityStatus.BLOCKED_SYNTHETIC_FIXTURE,
        )
    try:
        snapshot = _validated_feedback_request_snapshot(request)
    except ValueError:
        return FeedbackValidationResult(
            Status.BLOCKED_INPUT, (_issue(Code.INVALID_INPUT, "The feedback input is invalid."),),
            eligibility_status=FeedbackEligibilityStatus.BLOCKED_INVALID_INPUT,
        )
    eligibility = evaluate_feedback_input_eligibility(
        snapshot,
        access_context=access_context,
        expected_source=expected_source,
        expected_approved_rubric=expected_approved_rubric,
        controlled_synthetic_fixture=controlled_synthetic_fixture,
    )
    if not eligibility.eligible or not eligibility.synthetic_only or eligibility.real_publication_allowed:
        code = (Code.SOURCE_BINDING_MISMATCH
                if eligibility.status is FeedbackEligibilityStatus.BLOCKED_STALE_SOURCE else Code.INELIGIBLE_INPUT)
        return FeedbackValidationResult(
            Status.BLOCKED_INPUT, (_issue(code, "The input did not pass trusted synthetic eligibility."),),
            eligibility_status=eligibility.status,
        )
    if type(expected_generation_source) is not GenerationSource:
        return FeedbackValidationResult(
            Status.BLOCKED_INPUT, (_issue(Code.INVALID_EXPECTED_SOURCE, "A trusted expected generation source is required."),)
        )
    return _check_candidate(snapshot, draft, expected_generation_source)
