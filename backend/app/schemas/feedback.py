"""Provider-independent data contracts for Module 4 feedback generation."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.schemas.approved_rubric import ApprovedRubricResponse


PositiveMark = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
NonNegativeMark = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
FiniteMark = Annotated[Decimal, Field(allow_inf_nan=False)]


class CriterionStatus(str, Enum):
    """Teacher-selected coverage status for one rubric criterion."""

    COVERED = "COVERED"
    PARTIAL = "PARTIAL"
    MISSING = "MISSING"


class AnswerEvidenceStatus(str, Enum):
    """Availability state of the answer evidence supplied to feedback generation."""

    APPROVED_TRANSCRIPT = "approved_transcript"
    CONFIRMED_BLANK = "confirmed_blank"
    TRANSCRIPT_MISSING = "transcript_missing"
    OCR_FAILED = "ocr_failed"
    NOT_ATTEMPTED = "not_attempted"
    NEEDS_REVIEW = "needs_review"


class InputProvenance(str, Enum):
    """Describes fixture data or server-verified data; it is not proof by itself."""

    SYNTHETIC = "synthetic"
    SERVER_VERIFIED = "server_verified"


class GenerationSource(str, Enum):
    """Feedback implementation that produced or attempted to produce the draft."""

    TEMPLATE = "template"
    LLM_API = "llm_api"


class FeedbackDraftStatus(str, Enum):
    """A generated draft is not a published or teacher-approved result."""

    DRAFT_READY = "draft_ready"
    NEEDS_TEACHER_REVIEW = "needs_teacher_review"


class FeedbackErrorCode(str, Enum):
    """Stable error categories for future Module 4 service responses."""

    INVALID_INPUT = "invalid_input"
    MISSING_APPROVED_EVIDENCE = "missing_approved_evidence"
    STALE_INPUT = "stale_input"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    INVALID_GENERATED_FEEDBACK = "invalid_generated_feedback"


class FeedbackCriterion(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    criterion_id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    max_marks: PositiveMark
    awarded_marks: NonNegativeMark
    status: CriterionStatus
    allowed_partial_marks: list[FiniteMark] = Field(default_factory=list)
    evidence_span_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_marking_decision(self):
        if self.awarded_marks > self.max_marks:
            raise ValueError("Awarded marks cannot exceed maximum marks.")

        if any(mark < 0 or mark > self.max_marks for mark in self.allowed_partial_marks):
            raise ValueError("Allowed credit values must be between zero and maximum marks.")

        if self.status is CriterionStatus.COVERED and self.awarded_marks != self.max_marks:
            raise ValueError("A COVERED criterion must receive full marks.")

        if self.status is CriterionStatus.MISSING and self.awarded_marks != 0:
            raise ValueError("A MISSING criterion must receive zero marks.")

        if self.status is CriterionStatus.PARTIAL:
            if not 0 < self.awarded_marks < self.max_marks:
                raise ValueError("A PARTIAL criterion must receive marks between zero and maximum marks.")

            eligible_partial_marks = {
                mark
                for mark in self.allowed_partial_marks
                if 0 < mark < self.max_marks
            }
            if self.awarded_marks not in eligible_partial_marks:
                raise ValueError("PARTIAL marks must match an allowed intermediate credit value.")

        return self


class FeedbackEvidenceSpan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    span_id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    region_id: str | None = Field(default=None, min_length=1)
    page_number: int | None = Field(default=None, ge=1)


class ExpectedFeedbackSource(BaseModel):
    """Source identity and versions supplied independently by trusted resolution code."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    assessment_id: str = Field(min_length=1)
    question_id: str = Field(min_length=1)
    answer_id: str = Field(min_length=1)
    script_code: str = Field(min_length=1)
    rubric_id: str = Field(min_length=1)
    rubric_version: int = Field(ge=1, strict=True)
    transcript_version: int | None = Field(ge=1, strict=True)


class FeedbackRequest(BaseModel):
    """Normalized input for a generator; provenance must be assigned by trusted code."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    assessment_id: str = Field(min_length=1)
    question_id: str = Field(min_length=1)
    answer_id: str = Field(min_length=1)
    script_code: str = Field(min_length=1)

    rubric_id: str = Field(min_length=1)
    rubric_version: int = Field(ge=1, strict=True)

    answer_evidence_status: AnswerEvidenceStatus
    transcript_version: int | None = Field(ge=1, strict=True)
    approved_transcript: str
    evidence_spans: list[FeedbackEvidenceSpan] = Field(default_factory=list)

    question_text: str = Field(min_length=1)
    criteria: list[FeedbackCriterion] = Field(min_length=1)

    provenance: InputProvenance
    input_fingerprint: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def validate_request_consistency(self):
        criterion_ids = [criterion.criterion_id for criterion in self.criteria]
        if len(criterion_ids) != len(set(criterion_ids)):
            raise ValueError("Criterion IDs must be unique within a feedback request.")

        span_ids = [span.span_id for span in self.evidence_spans]
        if len(span_ids) != len(set(span_ids)):
            raise ValueError("Evidence-span IDs must be unique within a feedback request.")

        known_span_ids = set(span_ids)
        for criterion in self.criteria:
            references = criterion.evidence_span_ids
            if any(not span_id.strip() for span_id in references):
                raise ValueError("Criterion evidence-span references cannot be blank.")
            if len(references) != len(set(references)):
                raise ValueError("Evidence-span references must be unique within each criterion.")
            if any(span_id not in known_span_ids for span_id in references):
                raise ValueError("A criterion references an evidence span not supplied in the request.")

        status = self.answer_evidence_status
        if status is AnswerEvidenceStatus.APPROVED_TRANSCRIPT:
            if self.transcript_version is None:
                raise ValueError("An approved transcript version is required.")
            if not self.approved_transcript:
                raise ValueError("An approved transcript must contain non-whitespace answer text.")
        elif status is AnswerEvidenceStatus.CONFIRMED_BLANK:
            if self.transcript_version is None:
                raise ValueError("A confirmed blank requires an approved transcript version.")
            if self.approved_transcript:
                raise ValueError("A confirmed blank cannot contain substantive answer text.")
            if self.evidence_spans:
                raise ValueError("A confirmed blank cannot contain fabricated evidence spans.")
            if any(
                criterion.status is not CriterionStatus.MISSING
                or criterion.awarded_marks != 0
                for criterion in self.criteria
            ):
                raise ValueError("A confirmed blank cannot have positive criterion coverage or marks.")
        else:
            if self.transcript_version is not None:
                raise ValueError("Unavailable or unapproved evidence cannot have an approved transcript version.")
            if self.approved_transcript:
                raise ValueError("Unavailable or unapproved evidence cannot contain approved transcript text.")
            if self.evidence_spans:
                raise ValueError("Unavailable or unapproved evidence cannot contain approved evidence spans.")

        return self

    @property
    def is_grounded_feedback_eligible(self) -> bool:
        """Report structural evidence-state eligibility, not source verification or authorization."""

        return self.answer_evidence_status in {
            AnswerEvidenceStatus.APPROVED_TRANSCRIPT,
            AnswerEvidenceStatus.CONFIRMED_BLANK,
        }

    @property
    def total_awarded_marks(self) -> Decimal:
        return sum(
            (criterion.awarded_marks for criterion in self.criteria),
            Decimal("0"),
        )

    @property
    def total_max_marks(self) -> Decimal:
        return sum(
            (criterion.max_marks for criterion in self.criteria),
            Decimal("0"),
        )


def validate_feedback_request_source_binding(
    request: FeedbackRequest,
    expected: ExpectedFeedbackSource | None,
) -> None:
    """Compare a request with independently resolved source identities and versions."""

    if expected is None:
        raise ValueError("Expected source data is unavailable; source binding cannot be verified.")
    if expected.transcript_version is None:
        raise ValueError("Expected approved transcript version is unavailable; source binding cannot be verified.")

    mismatched_fields = [
        field_name
        for field_name in (
            "assessment_id",
            "question_id",
            "answer_id",
            "script_code",
            "rubric_id",
            "rubric_version",
            "transcript_version",
        )
        if getattr(request, field_name) != getattr(expected, field_name)
    ]
    if mismatched_fields:
        raise ValueError(
            "Feedback request does not match expected source fields: "
            + ", ".join(mismatched_fields)
            + "."
        )


def _rubric_snapshot_mark(value: object, field_name: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} contains a boolean instead of a numeric mark.")
    try:
        mark = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} contains an invalid numeric mark.") from exc
    if not mark.is_finite():
        raise ValueError(f"{field_name} contains a non-finite numeric mark.")
    return mark


def _validate_rubric_snapshot_identifier(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"The approved rubric snapshot has an invalid {field_name}.")
    return value


def validate_feedback_request_rubric_snapshot(
    request: FeedbackRequest,
    expected_approved_rubric: ApprovedRubricResponse | None,
) -> None:
    """Compare request content with an independently retrieved approved snapshot.

    Credit values are compared as sorted numeric lists: ordering is non-semantic,
    while duplicate values and their counts are preserved. Numeric conversion uses
    Decimal(str(...)) and performs no rounding or tolerance-based comparison.
    Descriptions and question text are compared exactly after the existing request
    model's whitespace stripping; no case-folding or other text normalization is applied.
    """
    if not isinstance(request, FeedbackRequest):
        raise ValueError("A validated feedback request is required for rubric comparison.")
    if expected_approved_rubric is None or not isinstance(
        expected_approved_rubric,
        ApprovedRubricResponse,
    ):
        raise ValueError("An independently retrieved approved rubric snapshot is required.")

    try:
        validated_request = FeedbackRequest.model_validate(request.model_dump(mode="python"))
        approved_rubric = ApprovedRubricResponse.model_validate(
            expected_approved_rubric.model_dump(mode="python")
        )
    except ValidationError as exc:
        raise ValueError("The feedback request or approved rubric snapshot is invalid.") from exc

    source_assessment_id = _validate_rubric_snapshot_identifier(
        approved_rubric.assessmentId,
        "assessment ID",
    )
    source_question_id = _validate_rubric_snapshot_identifier(
        approved_rubric.questionId,
        "question ID",
    )
    source_rubric_id = _validate_rubric_snapshot_identifier(
        approved_rubric.rubricId,
        "rubric ID",
    )
    if (
        not isinstance(approved_rubric.version, int)
        or isinstance(approved_rubric.version, bool)
        or approved_rubric.version < 1
    ):
        raise ValueError("The approved rubric snapshot has an invalid version.")
    if not approved_rubric.approvedBy.strip():
        raise ValueError("The approved rubric snapshot has no approval owner.")
    if not approved_rubric.question.prompt.strip():
        raise ValueError("The approved rubric snapshot has no question text.")

    identity_mismatches = [
        name
        for name, request_value, snapshot_value in (
            ("assessment_id", validated_request.assessment_id, source_assessment_id),
            ("question_id", validated_request.question_id, source_question_id),
            ("rubric_id", validated_request.rubric_id, source_rubric_id),
            ("rubric_version", validated_request.rubric_version, approved_rubric.version),
        )
        if request_value != snapshot_value
    ]
    if identity_mismatches:
        raise ValueError(
            "Feedback request does not match the approved rubric snapshot fields: "
            + ", ".join(identity_mismatches)
            + "."
        )
    if validated_request.question_text != approved_rubric.question.prompt:
        raise ValueError("Feedback question text does not match the approved rubric question snapshot.")

    approved_criteria = approved_rubric.question.criteria
    if not approved_criteria:
        raise ValueError("The approved rubric snapshot has no criterion definitions.")

    approved_by_id = {}
    for criterion in approved_criteria:
        criterion_id = _validate_rubric_snapshot_identifier(criterion.id, "criterion ID")
        if criterion_id in approved_by_id:
            raise ValueError("The approved rubric snapshot contains duplicate criterion IDs.")

        maximum = _rubric_snapshot_mark(
            criterion.maxMarks,
            f"Approved criterion {criterion_id} maximum marks",
        )
        if maximum <= 0:
            raise ValueError(f"Approved criterion {criterion_id} has a non-positive maximum.")
        if not criterion.description.strip():
            raise ValueError(f"Approved criterion {criterion_id} has no description.")

        credits = [
            _rubric_snapshot_mark(value, f"Approved criterion {criterion_id} credit values")
            for value in criterion.allowedPartialCredits
        ]
        if any(value < 0 or value > maximum for value in credits):
            raise ValueError(f"Approved criterion {criterion_id} has credit outside its maximum.")

        approved_by_id[criterion_id] = (criterion, maximum, sorted(credits))

    request_by_id = {criterion.criterion_id: criterion for criterion in validated_request.criteria}
    if len(request_by_id) != len(validated_request.criteria):
        raise ValueError("Feedback request contains duplicate criterion IDs.")
    if request_by_id.keys() != approved_by_id.keys():
        unknown = request_by_id.keys() - approved_by_id.keys()
        missing = approved_by_id.keys() - request_by_id.keys()
        details = []
        if unknown:
            details.append("unknown criteria: " + ", ".join(sorted(unknown)))
        if missing:
            details.append("missing criteria: " + ", ".join(sorted(missing)))
        raise ValueError("Feedback criteria do not match the approved rubric snapshot (" + "; ".join(details) + ").")

    for criterion_id, submitted in request_by_id.items():
        approved, approved_maximum, approved_credits = approved_by_id[criterion_id]
        if submitted.description != approved.description:
            raise ValueError(f"Criterion {criterion_id} description does not match the approved rubric.")

        submitted_maximum = _rubric_snapshot_mark(
            submitted.max_marks,
            f"Submitted criterion {criterion_id} maximum marks",
        )
        if submitted_maximum != approved_maximum:
            raise ValueError(f"Criterion {criterion_id} maximum does not match the approved rubric.")

        submitted_credits = [
            _rubric_snapshot_mark(value, f"Submitted criterion {criterion_id} credit values")
            for value in submitted.allowed_partial_marks
        ]
        if sorted(submitted_credits) != approved_credits:
            raise ValueError(f"Criterion {criterion_id} credit values do not match the approved rubric.")

        awarded = _rubric_snapshot_mark(
            submitted.awarded_marks,
            f"Submitted criterion {criterion_id} awarded marks",
        )
        if submitted.status is CriterionStatus.COVERED:
            if awarded != approved_maximum:
                raise ValueError(f"COVERED criterion {criterion_id} must receive the approved maximum.")
        elif submitted.status is CriterionStatus.MISSING:
            if awarded != 0:
                raise ValueError(f"MISSING criterion {criterion_id} must receive zero marks.")
        elif not (
            0 < awarded < approved_maximum
            and awarded in {value for value in approved_credits if 0 < value < approved_maximum}
        ):
            raise ValueError(f"PARTIAL criterion {criterion_id} does not use approved intermediate credit.")


class FeedbackDraft(BaseModel):
    """Candidate feedback and its server-assigned provenance, not a released result."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    feedback_text: str | None = Field(default=None, min_length=1)
    criterion_ids: list[str] = Field(default_factory=list)
    evidence_span_ids: list[str] = Field(default_factory=list)
    generated_by: GenerationSource
    status: FeedbackDraftStatus
    warnings: list[str] = Field(default_factory=list)
    input_fingerprint: str | None = Field(default=None, min_length=1)
    generated_at: datetime


class FeedbackError(BaseModel):
    """Safe, typed error information; excludes provider payloads and private data."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    code: FeedbackErrorCode
    message: str = Field(min_length=1)
