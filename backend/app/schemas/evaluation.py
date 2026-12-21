"""Module 2 contracts for independent marking and controlled revision."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictStr, model_validator

from app.schemas.module1 import AnswerReadySchema

EvaluatorRole = Literal["A", "B"]
MarkIncrement = Literal["0.5", "1"]
ShortText = Annotated[StrictStr, Field(min_length=1, max_length=600)]
Mark = Annotated[Decimal, Field(ge=0, le=999.99, allow_inf_nan=False, decimal_places=2)]
FailureReason = Literal["INVALID_JUDGMENT", "MODEL_UNAVAILABLE", "MODEL_REQUEST_REJECTED"]
QueueStatus = Literal["QUEUED", "RUNNING", "COMPLETED", "FAILED"]
QueueFailure = Literal["EVALUATOR_FAILED", "WORKER_INTERRUPTED", "WORKER_ERROR", "WORKER_TIMEOUT"]
ModerationState = Literal["PENDING", "DETECTED", "PACKETS_COMMITTED", "REVISIONS_COMMITTED", "ROUTED"]
ModerationStatusValue = Literal["PROVISIONALLY_ACCEPTED", "REFERRED", "RELEASE_HELD"]
ModerationReason = Literal[
    "AGREEMENT", "CRITERION_DISAGREEMENT", "TOTAL_DISAGREEMENT", "UNCERTAINTY",
    "INVALID_CITATION", "PROCESSING_FAILURE", "MISSING_PEER", "RETRY_EXHAUSTED",
    "PACKET_VALIDATION_FAILED", "PERSISTENT_DISAGREEMENT", "AUTOMATIC_ACCEPTANCE_DISABLED",
    "AUDIT_SAMPLE", "RELEASE_CONTROL",
]


class EvaluationSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class StartEvaluation(EvaluationSchema):
    run_id: UUID
    answer: AnswerReadySchema
    rubric_version: int = Field(ge=1, strict=True)
    mark_increment: MarkIncrement = "0.5"
    moderation_policy: "ModerationPolicy | None" = None


class CriterionJudgment(EvaluationSchema):
    criterion_id: ShortText
    mark: Mark
    coverage: Literal["COVERED", "PARTIAL", "MISSING", "UNCERTAIN"]
    evidence_span_ids: list[ShortText]
    justification: ShortText
    uncertainty_flags: list[ShortText]


class Judgment(EvaluationSchema):
    criteria: list[CriterionJudgment] = Field(min_length=1)
    total: Mark


class RevisionDecision(EvaluationSchema):
    decision: Literal["REVISED", "RETAINED"]
    reason: ShortText
    judgment: Judgment | None = None

    @model_validator(mode="after")
    def validate_decision(self):
        if (self.decision == "REVISED") != (self.judgment is not None):
            raise ValueError("Only a revised decision must supply a replacement judgment.")
        return self


class ModelAttempt(EvaluationSchema):
    model_id: ShortText
    input_tokens: int | None = Field(ge=0)
    output_tokens: int | None = Field(ge=0)
    failure_reason: FailureReason | None = None


class EvaluatorOutcome(EvaluationSchema):
    role: EvaluatorRole
    prompt_version: str
    generation_settings: dict[str, str | int]
    attempts: list[ModelAttempt] = Field(min_length=1, max_length=2)
    judgment: Judgment | None = None
    failure_reason: FailureReason | None = None
    revision_decision: Literal["REVISED", "RETAINED"] | None = None
    revision_reason: ShortText | None = None


class DisputedCriterion(EvaluationSchema):
    criterion_id: ShortText
    peer_evidence_span_ids: list[ShortText]
    peer_justification: ShortText
    verification_question: ShortText


class DisputePacket(EvaluationSchema):
    """The score-masked information that one receiving evaluator may see."""

    run_id: UUID
    assessment_id: str
    question_id: str
    transcript_version: int
    rubric_id: str
    rubric_version: int
    sender: Literal["MODERATOR"] = "MODERATOR"
    workflow_stage: Literal["EVIDENCE_EXCHANGE"] = "EVIDENCE_EXCHANGE"
    recipient: EvaluatorRole
    criteria: list[DisputedCriterion] = Field(min_length=1)


class ModerationPolicy(EvaluationSchema):
    policy_version: ShortText = "moderation-v1"
    dispute_threshold_percent: Decimal = Field(default=Decimal("20"), ge=0, le=100)
    automatic_acceptance: bool = True
    audit_sampling_rate: Decimal = Field(default=Decimal("0"), ge=0, le=1)
    release_control: Literal["RELEASE", "HOLD"] = "RELEASE"


class ModerationEvidence(EvaluationSchema):
    criterion_ids: list[ShortText]
    evidence_span_ids: list[ShortText]


class ModerationResult(EvaluationSchema):
    status: ModerationStatusValue
    reason_codes: list[ModerationReason]
    evidence: ModerationEvidence
    review_target: Literal["TEACHER", "REVIEW_QUEUE"] | None = None
    audit_sampled: bool = False


class ModerationStatus(EvaluationSchema):
    state: ModerationState
    policy: ModerationPolicy
    result: ModerationResult | None = None
    packets_committed: bool = False
    revisions_committed: bool = False


class EvaluationRun(EvaluationSchema):
    run_id: UUID
    assessment_id: str
    question_id: str
    pseudonymous_script_code: str
    transcript_version: int
    rubric_id: str
    rubric_version: int
    mark_increment: MarkIncrement
    created_at: datetime
    status: QueueStatus
    failure_reason: QueueFailure | None
    initial: tuple[EvaluatorOutcome, EvaluatorOutcome] | None
    revision_started: bool
    revision: tuple[EvaluatorOutcome, EvaluatorOutcome] | None
    moderation: ModerationStatus | None = None
