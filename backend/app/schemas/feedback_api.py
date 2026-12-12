"""Public input and draft-only output for Module 4 feedback generation."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.feedback import CriterionStatus, FeedbackDraft, GenerationSource
from app.services.feedback.llm_client import MAX_GENERATED_TEXT_BYTES
from app.services.feedback.service import FeedbackServiceFailureReason, FeedbackServiceStatus
from app.services.feedback.validation import FeedbackValidationIssueCode


ResourceId = Annotated[str, Field(strict=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")]
Version = Annotated[int, Field(strict=True, ge=1)]
Fingerprint = Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{64}$")]
SelectionId = Annotated[str, Field(strict=True, min_length=1, max_length=256)]
AwardedMarkText = Annotated[
    str,
    Field(
        strict=True,
        max_length=32,
        pattern=r"^(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$",
        description="Nonnegative fixed-point decimal string, up to 32 characters. No signs or exponents.",
        examples=["0", "0.5", "2"],
    ),
]


class FeedbackMarkSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    criterion_id: SelectionId
    status: CriterionStatus
    awarded_marks: AwardedMarkText
    evidence_span_ids: list[SelectionId] = Field(default_factory=list, max_length=256)

    @model_validator(mode="after")
    def exact_references(self):
        if any(item.strip() != item or not item for item in (self.criterion_id, *self.evidence_span_ids)):
            raise ValueError("Criterion and evidence identifiers must be exact nonblank strings.")
        if len(self.evidence_span_ids) != len(set(self.evidence_span_ids)):
            raise ValueError("Evidence references must be unique.")
        return self


class FeedbackGenerationRequest(BaseModel):
    """Client input identifies a snapshot and supplies teacher-selected decisions."""

    model_config = ConfigDict(extra="forbid")

    assessment_id: ResourceId
    question_id: ResourceId
    answer_id: ResourceId
    script_code: ResourceId
    rubric_id: ResourceId
    rubric_version: Version
    transcript_version: Version
    criteria: list[FeedbackMarkSelection] = Field(min_length=1, max_length=256)
    input_fingerprint: Fingerprint | None = None

    @model_validator(mode="after")
    def unique_criteria(self):
        if len(self.criteria) != len({item.criterion_id for item in self.criteria}):
            raise ValueError("Criterion selections must be unique.")
        return self


class FeedbackCriterionMarks(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    criterion_id: str
    status: CriterionStatus
    awarded_marks: Decimal
    max_marks: Decimal


class FeedbackMarkSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    criteria: tuple[FeedbackCriterionMarks, ...]
    total_awarded: Decimal
    total_maximum: Decimal


class FeedbackGenerationResponse(BaseModel):
    status: FeedbackServiceStatus
    requested_mode: Literal["template", "llm"]
    returned_source: GenerationSource | None = None
    draft: FeedbackDraft | None = None
    trusted_mark_summary: FeedbackMarkSummary | None = None
    input_fingerprint: Fingerprint | None = None
    original_content_fingerprint: Fingerprint | None = None
    failure_reason: FeedbackServiceFailureReason | None = None
    fallback_attempted: bool
    message: str
    warnings: tuple[str, ...] = ()
    requires_teacher_review: Literal[True] = True
    real_publication_allowed: Literal[False] = False


class FeedbackEditValidationRequest(FeedbackGenerationRequest):
    """Repeat the exact marking snapshot and supply only the revised feedback."""

    input_fingerprint: Fingerprint
    original_content_fingerprint: Fingerprint
    edited_text: str = Field(strict=True, max_length=MAX_GENERATED_TEXT_BYTES)
    criterion_ids: list[SelectionId] = Field(max_length=256)
    evidence_span_ids: list[SelectionId] = Field(max_length=256)

    @model_validator(mode="after")
    def validate_edit_fields(self):
        try:
            byte_count = len(self.edited_text.encode("utf-8"))
        except UnicodeError:
            raise ValueError("Edited feedback must be valid UTF-8.") from None
        if byte_count > MAX_GENERATED_TEXT_BYTES:
            raise ValueError("Edited feedback exceeds the byte limit.")
        for references in (self.criterion_ids, self.evidence_span_ids):
            if any(reference != reference.strip() for reference in references):
                raise ValueError("Edited references must use exact identifiers.")
            if len(set(references)) != len(references):
                raise ValueError("Edited references must be unique.")
        return self


class FeedbackEditedCandidateResponse(BaseModel):
    feedback_text: str
    criterion_ids: tuple[str, ...]
    evidence_span_ids: tuple[str, ...]
    original_generation_source: GenerationSource
    original_generated_at: datetime
    input_fingerprint: Fingerprint
    original_content_fingerprint: Fingerprint
    edited_content_fingerprint: Fingerprint


class FeedbackValidationIssueResponse(BaseModel):
    code: FeedbackValidationIssueCode
    message: str


class FeedbackEditValidationResponse(BaseModel):
    status: Literal["checks_passed", "failed_checks"]
    candidate: FeedbackEditedCandidateResponse | None = None
    trusted_mark_summary: FeedbackMarkSummary | None = None
    word_count: int | None = None
    issues: tuple[FeedbackValidationIssueResponse, ...] = ()
    requires_teacher_review: Literal[True] = True
    real_publication_allowed: Literal[False] = False
