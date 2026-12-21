"""Offline common checks for Module 4 synthetic feedback candidates.

The trusted caller supplies previously established source and ownership facts.
Passing these checks always requires teacher review. Reference membership and
lexical screening cannot verify educational or semantic correctness.
"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
import hashlib
import hmac
import json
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
    ORIGINAL_CANDIDATE_VALIDATION_FAILED = "original_candidate_validation_failed"
    INVALID_ORIGINAL_CONTENT_FINGERPRINT = "invalid_original_content_fingerprint"
    ORIGINAL_CONTENT_MISMATCH = "original_content_mismatch"
    UNVERIFIED_EDITED_GRADING_CLAIM = "unverified_edited_grading_claim"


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


@dataclass(frozen=True)
class EditedFeedbackCandidate:
    """Exact checked teacher wording, with the original generator's provenance."""

    feedback_text: str
    criterion_ids: tuple[str, ...]
    evidence_span_ids: tuple[str, ...]
    original_generation_source: GenerationSource
    original_generated_at: datetime
    input_fingerprint: str
    original_content_fingerprint: str
    edited_content_fingerprint: str


@dataclass(frozen=True)
class EditedFeedbackValidationResult:
    """A successful result carries an immutable revision for semantic review."""

    validation: FeedbackValidationResult
    candidate: EditedFeedbackCandidate | None = None

    def __post_init__(self) -> None:
        if self.validation.passed != (self.candidate is not None):
            raise ValueError("Only passing edit checks can carry an edited candidate.")

    @property
    def passed(self) -> bool:
        return self.validation.passed

    @property
    def requires_teacher_review(self) -> bool:
        return self.validation.requires_teacher_review

    @property
    def real_publication_allowed(self) -> bool:
        return self.validation.real_publication_allowed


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


def _feedback_text_issue(text: object) -> FeedbackValidationIssue | None:
    if text is None:
        return _issue(Code.EMPTY_FEEDBACK, "Candidate feedback text is required.")
    if type(text) is not str:
        return _issue(Code.INVALID_FEEDBACK_TEXT, "Feedback must be text.")
    try:
        _generated_text_size(text, MAX_GENERATED_TEXT_BYTES)
    except FeedbackLLMResponseTooLargeError:
        return _issue(Code.OVERSIZED_FEEDBACK, "Feedback exceeds the shared UTF-8 byte limit.")
    except UnicodeError:
        return _issue(Code.INVALID_FEEDBACK_TEXT, "Feedback must be valid UTF-8 text.")
    if not text.strip():
        return _issue(Code.EMPTY_FEEDBACK, "Candidate feedback text is required.")
    return None


def _word_count_issue(words: int) -> FeedbackValidationIssue | None:
    if not 40 <= words <= 100:
        return _issue(Code.WORD_COUNT_OUT_OF_RANGE, "Feedback must contain 40 to 100 words inclusive.")
    return None


def _action_issue(text: str, request: FeedbackRequest) -> FeedbackValidationIssue | None:
    if not _has_action(text, request):
        return _issue(Code.ACTIONABLE_IMPROVEMENT_NOT_DETECTED, "A concrete rubric-related activity was not detected.")
    return None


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
    if text is not None or status is FeedbackDraftStatus.DRAFT_READY:
        problem = _feedback_text_issue(text)
        if problem is not None:
            return None, problem
    # Validate a raw mapping to avoid Pydantic serializer warnings with mutated data.
    # Subsequent text screening uses the original text rather than the normalized copy.
    try:
        candidate = FeedbackDraft.model_validate(raw)
        # Keep the exact text used for checks and content identities.
        return candidate.model_copy(update={"feedback_text": text}), None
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


def _template_mark_block(
    request: FeedbackRequest, summary: TrustedMarkSummary
) -> tuple[str, str]:
    """Build the trusted opening and grouped breakdown for either validation path."""
    total = f"{_format_mark(summary.total_awarded)}/{_format_mark(summary.total_maximum)}"
    blank = request.answer_evidence_status is AnswerEvidenceStatus.CONFIRMED_BLANK
    if blank:
        opening = f"This answer is recorded as a teacher-confirmed blank. The selected total is {total}."
    else:
        opening = (
            f"Your teacher-selected total is {total}. This draft explains those "
            "decisions; it does not reassess the answer and is for teacher review."
        )
    descriptions = {c.criterion_id: " ".join(c.description.split()) for c in request.criteria}
    groups = []
    for status, label in _TEMPLATE_GROUPS:
        entries = [
            f"{descriptions[row.criterion_id]} ({_format_mark(row.awarded_marks)}/{_format_mark(row.max_marks)})"
            for row in summary.criteria if row.status is status
        ]
        if entries:
            groups.append(label + ": " + "; ".join(entries) + ".")
    return opening, " ".join((opening, *groups))


def _template_consistency(
    request: FeedbackRequest, summary: TrustedMarkSummary, text: str
) -> FeedbackValidationIssue | None:
    """Compare the frozen template format positionally. This does not regenerate a draft."""
    opening, breakdown = _template_mark_block(request, summary)
    if not text.startswith(opening + " "):
        return _issue(Code.TEMPLATE_TOTAL_MISMATCH, "The template opening does not state the trusted total as required.")
    if not text.startswith(breakdown + " "):
        return _issue(Code.TEMPLATE_BREAKDOWN_MISMATCH, "The template mark entries or status groups do not match the trusted criteria.")

    target = next((c for c in summary.criteria if c.status is CriterionStatus.MISSING), None)
    if target is None:
        target = next((c for c in summary.criteria if c.status is CriterionStatus.PARTIAL), summary.criteria[0])
    description = next(
        " ".join(c.description.split()) for c in request.criteria if c.criterion_id == target.criterion_id
    )
    if request.answer_evidence_status is AnswerEvidenceStatus.CONFIRMED_BLANK:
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
    return _check_inspected_candidate(request, candidate, expected_source)


def _check_inspected_candidate(
    request: FeedbackRequest, candidate: FeedbackDraft, expected_source: GenerationSource
) -> FeedbackValidationResult:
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
    text = candidate.feedback_text
    assert text is not None
    words = count_feedback_words(text)
    length_issue = _word_count_issue(words)
    if length_issue is not None:
        issues.append(length_issue)
    if expected_source is GenerationSource.TEMPLATE:
        if summary is not None:
            template_issue = _template_consistency(request, summary, text)
            if template_issue is not None:
                issues.append(template_issue)
    else:
        action_issue = _action_issue(text, request)
        if action_issue is not None:
            issues.append(action_issue)
        if _GRADING_CLAIM.search(text):
            issues.append(_issue(Code.UNVERIFIED_MARK_CLAIM, "Generated feedback contains an unverified grading claim."))
    return FeedbackValidationResult(
        Status.FAILED_CHECKS if issues else Status.CHECKS_PASSED, tuple(issues), word_count=words,
        input_fingerprint=canonical if fingerprint_matches else None,
        trusted_mark_summary=summary,
    )


def _authorized_snapshot(
    request: FeedbackRequest,
    *,
    access_context: FeedbackEligibilityAccessContext | None,
    expected_source: ExpectedFeedbackSource | None,
    expected_approved_rubric: ApprovedRubricResponse | None,
    controlled_synthetic_fixture: FeedbackRequest | None,
) -> tuple[FeedbackRequest | None, FeedbackValidationResult | None]:
    if isinstance(request, FeedbackRequest) and controlled_synthetic_fixture is request:
        return None, FeedbackValidationResult(
            Status.BLOCKED_INPUT,
            (_issue(Code.INELIGIBLE_INPUT, "The synthetic fixture must be independently controlled."),),
            eligibility_status=FeedbackEligibilityStatus.BLOCKED_SYNTHETIC_FIXTURE,
        )
    try:
        snapshot = _validated_feedback_request_snapshot(request)
    except ValueError:
        return None, FeedbackValidationResult(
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
        return None, FeedbackValidationResult(
            Status.BLOCKED_INPUT, (_issue(code, "The input did not pass trusted synthetic eligibility."),),
            eligibility_status=eligibility.status,
        )
    return snapshot, None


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
    snapshot, blocked = _authorized_snapshot(
        request,
        access_context=access_context,
        expected_source=expected_source,
        expected_approved_rubric=expected_approved_rubric,
        controlled_synthetic_fixture=controlled_synthetic_fixture,
    )
    if blocked is not None:
        return blocked
    assert snapshot is not None
    if type(expected_generation_source) is not GenerationSource:
        return FeedbackValidationResult(
            Status.BLOCKED_INPUT, (_issue(Code.INVALID_EXPECTED_SOURCE, "A trusted expected generation source is required."),)
        )
    return _check_candidate(snapshot, draft, expected_generation_source)


_ORIGINAL_CONTENT_FORMAT = "scriptx-module4-original-feedback-content-v1"
_EDITED_CONTENT_FORMAT = "scriptx-module4-edited-feedback-content-v1"

# Narrow additions for edited prose. A retained, verified template block is
# excluded from this screen. Ordinary academic numbers are not score claims.
_EDITED_MARK_NUMBER = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)"
_EDITED_MARK_DECLARATION = re.compile(
    r"\b(?:full|partial|no)\s+credit\s*[:=]"
    r"|\b(?:(?:your|the)\s+)?(?:teacher[- ]selected|selected|awarded)\s+"
    r"(?:total|score|grade|marks?)\s*(?:[:=]|\b(?:is|are|was|were|of)\b)"
    r"|\b(?:total|score|grade|marks?)\s*[:=]\s*(?:[+-]?\d|[a-f][+-]?\b)"
    r"|\b(?:teacher[- ]selected|selected)\s+total\s+[+-]?\d"
    rf"|\btotal\s+(?:is|equals)\s+{_EDITED_MARK_NUMBER}"
    rf"(?:\s*(?:/|out\s+of)\s*{_EDITED_MARK_NUMBER}\b|\s*%|\s+(?:marks?|points?)\b)",
    re.IGNORECASE,
)
_EDITED_CRITERION_DECLARATION = (
    r"\s*(?:"
    r"(?:[:=]\s*|(?:is|was|remains)\s+)"
    r"(?:covered|partially[-_ ]covered|partial|missing|(?:full|partial|no)[-_ ]credit)\b"
    r"|(?:\(\s*|[:=]\s*)[+-]?\d+(?:\.\d+)?\s*(?:/|out\s+of)\s*[+-]?\d"
    rf"|[:=]\s*{_EDITED_MARK_NUMBER}\s*(?:marks?|points?)\b"
    r")"
)


def _has_edited_grading_claim(text: str, request: FeedbackRequest) -> bool:
    if _GRADING_CLAIM.search(text) or _EDITED_MARK_DECLARATION.search(text):
        return True
    labels = {label for row in request.criteria for label in (row.criterion_id, row.description)}
    for label in labels:
        exact_label = r"\s+".join(re.escape(word) for word in label.split())
        if re.search(r"(?<!\w)" + exact_label + _EDITED_CRITERION_DECLARATION, text, re.IGNORECASE):
            return True
    return False


def _stable_timestamp(value: datetime) -> datetime:
    # Preserve wall time and offset in an immutable built-in datetime, even
    # when the original datetime carried a caller-owned timezone object.
    return datetime.fromisoformat(value.isoformat(timespec="microseconds"))


def _content_hash(
    format_version: str,
    *,
    text: str,
    criterion_ids: Iterable[str],
    evidence_span_ids: Iterable[str],
    source: GenerationSource,
    timestamp: datetime,
    input_fingerprint: str,
    original_fingerprint: str | None = None,
) -> str:
    """Hash compact sorted-key UTF-8 JSON without changing wording or array order."""
    payload = {
        "format": format_version,
        "feedback_text": text,
        "criterion_ids": list(criterion_ids),
        "evidence_span_ids": list(evidence_span_ids),
        "generation_source": source.value,
        "generated_at_utc": timestamp.astimezone(timezone.utc).isoformat(timespec="microseconds"),
        "input_fingerprint": input_fingerprint,
    }
    if original_fingerprint is not None:
        payload["original_content_fingerprint"] = original_fingerprint
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _original_content_hash(candidate: FeedbackDraft, timestamp: datetime) -> str:
    assert candidate.feedback_text is not None
    assert candidate.input_fingerprint is not None
    return _content_hash(
        _ORIGINAL_CONTENT_FORMAT,
        text=candidate.feedback_text,
        criterion_ids=candidate.criterion_ids,
        evidence_span_ids=candidate.evidence_span_ids,
        source=candidate.generated_by,
        timestamp=timestamp,
        input_fingerprint=candidate.input_fingerprint,
    )


def compute_original_feedback_content_fingerprint(draft: FeedbackDraft) -> str:
    """Identify a ready draft's exact text and binding. Warnings are excluded.

    Trusted code captures this identity when the edit begins from a separately
    verified draft. Computing it does not validate eligibility or authenticate it.
    """
    candidate, _ = _inspect_draft(draft)
    if candidate is None or candidate.status is not FeedbackDraftStatus.DRAFT_READY:
        raise ValueError("A structurally valid, ready original draft is required.")
    try:
        return _original_content_hash(candidate, _stable_timestamp(candidate.generated_at))
    except (ValueError, OverflowError):
        raise ValueError("The original timestamp could not be represented.") from None


def compute_edited_feedback_content_fingerprint(candidate: EditedFeedbackCandidate) -> str:
    """Recompute the exact revision identity. This operation grants no approval."""
    return _content_hash(
        _EDITED_CONTENT_FORMAT,
        text=candidate.feedback_text,
        criterion_ids=candidate.criterion_ids,
        evidence_span_ids=candidate.evidence_span_ids,
        source=candidate.original_generation_source,
        timestamp=candidate.original_generated_at,
        input_fingerprint=candidate.input_fingerprint,
        original_fingerprint=candidate.original_content_fingerprint,
    )


def _invalid_edit(code: FeedbackValidationIssueCode, message: str) -> EditedFeedbackValidationResult:
    return EditedFeedbackValidationResult(FeedbackValidationResult(Status.FAILED_CHECKS, (_issue(code, message),)))


def _check_edited_content(
    request: FeedbackRequest, text: str, criterion_ids: list[str], evidence_span_ids: list[str],
    source: GenerationSource, original_result: FeedbackValidationResult,
) -> FeedbackValidationResult:
    summary = original_result.trusted_mark_summary
    assert summary is not None
    issues = _criterion_issues(request, criterion_ids)
    issues.extend(_evidence_issues(request, evidence_span_ids))
    words = count_feedback_words(text)
    length_issue = _word_count_issue(words)
    if length_issue is not None:
        issues.append(length_issue)

    prose = text
    if source is GenerationSource.TEMPLATE:
        _, block = _template_mark_block(request, summary)
        if text.startswith(block) and text[len(block):len(block) + 1].isspace():
            prose = text[len(block):]
    action_issue = _action_issue(prose, request)
    if action_issue is not None:
        issues.append(action_issue)
    if _has_edited_grading_claim(prose, request):
        issues.append(_issue(Code.UNVERIFIED_EDITED_GRADING_CLAIM, "Correct or remove unverified mark or criterion status declarations."))
    return FeedbackValidationResult(
        Status.FAILED_CHECKS if issues else Status.CHECKS_PASSED, tuple(issues), word_count=words,
        input_fingerprint=original_result.input_fingerprint,
        trusted_mark_summary=summary,
    )


def validate_edited_feedback(
    request: FeedbackRequest,
    original_draft: FeedbackDraft,
    *,
    edited_text: str,
    criterion_ids: list[str],
    evidence_span_ids: list[str],
    expected_input_fingerprint: str,
    expected_original_content_fingerprint: str,
    expected_generation_source: GenerationSource,
    access_context: FeedbackEligibilityAccessContext | None = None,
    expected_source: ExpectedFeedbackSource | None = None,
    expected_approved_rubric: ApprovedRubricResponse | None = None,
    controlled_synthetic_fixture: FeedbackRequest | None = None,
) -> EditedFeedbackValidationResult:
    """Check an exact revision from a trusted original using current synthetic facts.

    Resolve sources and the original independently before calling. Content identities
    do not establish authentication, live source freshness, or revision locking.
    The operation is synchronous and gives no approval or publication authority.
    """
    snapshot, blocked = _authorized_snapshot(
        request,
        access_context=access_context,
        expected_source=expected_source,
        expected_approved_rubric=expected_approved_rubric,
        controlled_synthetic_fixture=controlled_synthetic_fixture,
    )
    if blocked is not None:
        return EditedFeedbackValidationResult(blocked)
    assert snapshot is not None
    if type(expected_generation_source) is not GenerationSource:
        return EditedFeedbackValidationResult(FeedbackValidationResult(
            Status.BLOCKED_INPUT, (_issue(Code.INVALID_EXPECTED_SOURCE, "A trusted expected generation source is required."),)
        ))
    if type(expected_input_fingerprint) is not str or not _FINGERPRINT.fullmatch(expected_input_fingerprint):
        return _invalid_edit(Code.INVALID_FINGERPRINT, "A canonical input fingerprint is required for the edit.")
    if type(expected_original_content_fingerprint) is not str or not _FINGERPRINT.fullmatch(expected_original_content_fingerprint):
        return _invalid_edit(Code.INVALID_ORIGINAL_CONTENT_FINGERPRINT, "A canonical original-content fingerprint is required.")

    original, problem = _inspect_draft(original_draft)
    original_issue = _issue(Code.ORIGINAL_CANDIDATE_VALIDATION_FAILED, "The original generated candidate must pass validation before editing.")
    if original is None:
        return EditedFeedbackValidationResult(FeedbackValidationResult(Status.FAILED_CHECKS, (original_issue, problem)))
    original_result = _check_inspected_candidate(snapshot, original, expected_generation_source)
    if original_result.status is Status.BLOCKED_INPUT:
        return EditedFeedbackValidationResult(original_result)
    if not original_result.passed:
        return EditedFeedbackValidationResult(FeedbackValidationResult(
            Status.FAILED_CHECKS, (original_issue, *original_result.issues)
        ))
    canonical = original_result.input_fingerprint
    assert canonical is not None
    if not hmac.compare_digest(canonical, expected_input_fingerprint):
        return _invalid_edit(Code.STALE_DRAFT, "The edit belongs to a different input snapshot.")

    try:
        timestamp = _stable_timestamp(original.generated_at)
        original_content = _original_content_hash(original, timestamp)
    except (ValueError, OverflowError):
        return _invalid_edit(Code.INVALID_TIMESTAMP, "The original timestamp could not be represented.")
    if not hmac.compare_digest(original_content, expected_original_content_fingerprint):
        return _invalid_edit(Code.ORIGINAL_CONTENT_MISMATCH, "The original content changed or belongs to another candidate.")

    text_issue = _feedback_text_issue(edited_text)
    if text_issue is not None:
        return EditedFeedbackValidationResult(FeedbackValidationResult(
            Status.FAILED_CHECKS, (text_issue,), word_count=0 if text_issue.code is Code.EMPTY_FEEDBACK else None,
            input_fingerprint=canonical, trusted_mark_summary=original_result.trusted_mark_summary,
        ))
    raw_issues = []
    if not _valid_ids(criterion_ids):
        raw_issues.append(_issue(Code.INVALID_CRITERION_REFERENCE, "Criterion IDs must be exact nonblank strings in a list."))
    if not _valid_ids(evidence_span_ids):
        raw_issues.append(_issue(Code.INVALID_EVIDENCE_REFERENCE, "Evidence IDs must be exact nonblank strings in a list."))
    if raw_issues:
        return EditedFeedbackValidationResult(FeedbackValidationResult(
            Status.FAILED_CHECKS, tuple(raw_issues),
            input_fingerprint=canonical, trusted_mark_summary=original_result.trusted_mark_summary,
        ))

    edited_criteria = list(criterion_ids)
    edited_evidence = list(evidence_span_ids)
    checked = _check_edited_content(
        snapshot, edited_text, edited_criteria, edited_evidence, original.generated_by, original_result,
    )
    if not checked.passed:
        return EditedFeedbackValidationResult(checked)
    candidate = EditedFeedbackCandidate(
        feedback_text=edited_text,
        criterion_ids=tuple(edited_criteria),
        evidence_span_ids=tuple(edited_evidence),
        original_generation_source=original.generated_by,
        original_generated_at=timestamp,
        input_fingerprint=canonical,
        original_content_fingerprint=original_content,
        edited_content_fingerprint="",
    )
    return EditedFeedbackValidationResult(
        checked, replace(candidate, edited_content_fingerprint=compute_edited_feedback_content_fingerprint(candidate)),
    )
