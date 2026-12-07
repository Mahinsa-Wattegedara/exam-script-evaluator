"""Public input and draft-only output for Module 4 feedback generation."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.feedback import CriterionStatus, FeedbackDraft, GenerationSource, NonNegativeMark
from app.services.feedback.service import FeedbackServiceFailureReason, FeedbackServiceStatus


ResourceId = Annotated[str, Field(strict=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")]
Version = Annotated[int, Field(strict=True, ge=1)]
Fingerprint = Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{64}$")]


class FeedbackMarkSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    criterion_id: str = Field(strict=True, min_length=1)
    status: CriterionStatus
    awarded_marks: NonNegativeMark
    evidence_span_ids: list[Annotated[str, Field(strict=True, min_length=1)]] = Field(default_factory=list)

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
    criteria: list[FeedbackMarkSelection] = Field(min_length=1)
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
    returned_source: GenerationSource | None = None
    draft: FeedbackDraft | None = None
    trusted_mark_summary: FeedbackMarkSummary | None = None
    input_fingerprint: Fingerprint | None = None
    failure_reason: FeedbackServiceFailureReason | None = None
    fallback_attempted: bool
    message: str
    warnings: tuple[str, ...] = ()
    requires_teacher_review: Literal[True] = True
    real_publication_allowed: Literal[False] = False
