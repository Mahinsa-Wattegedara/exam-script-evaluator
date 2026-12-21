"""FIPA ACL contracts and live events for the Admin agent demo."""
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

ScenarioId = Literal[
    "agreement_clean",
    "equal_total_dispute",
    "threshold_exceeded",
    "post_revision_deadlock",
]
AblationMode = Literal["no_exchange", "score_exchange", "evidence_exchange"]


class StrictSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentDemoRequest(StrictSchema):
    scenario_id: ScenarioId
    ablation_mode: AblationMode


class EvidenceSpan(StrictSchema):
    span_id: str
    text: str


class CriterionMark(StrictSchema):
    criterion_id: str
    description: str
    max_mark: float
    initial_mark: float
    revised_mark: float
    evidence_spans: list[EvidenceSpan]


class AgentResult(StrictSchema):
    agent_id: Literal["A", "B"]
    label: str
    criteria: list[CriterionMark]
    initial_total: float
    revised_total: float
    revision_action: Literal["REVISED", "RETAINED"]


class FipaAclMessage(StrictSchema):
    message_id: str
    workflow_stage: Literal["PEER_EXCHANGE", "REVISION"]
    performative: Literal["inform", "propose"]
    sender: str
    receiver: str
    sender_role: Literal["EVALUATOR_A", "EVALUATOR_B"]
    receiver_role: Literal["EVALUATOR_A", "EVALUATOR_B"]
    content: dict[str, Any]
    language: str
    ontology: str
    protocol: str
    conversation_id: str
    reply_with: str
    in_reply_to: str | None = None
    reply_by: datetime | None = None
    timestamp_utc: datetime
    idempotency_key: str


class TokenTotals(StrictSchema):
    input_tokens: int
    output_tokens: int
    total_tokens: int


class SimulationSummary(StrictSchema):
    final_routing: Literal["ACCEPTED_PROVISIONAL", "REFER_TO_TEACHER"]
    reason_codes: list[str]
    total_message_count: int
    token_totals: TokenTotals
    cost_usd: float


class AgentDemoStartedEvent(StrictSchema):
    event: Literal["started"] = "started"
    run_id: str
    scenario_id: ScenarioId
    ablation_mode: AblationMode


class AgentDemoMessageEvent(StrictSchema):
    event: Literal["message"] = "message"
    run_id: str
    sequence: int
    message: FipaAclMessage


class AgentDemoCompletedEvent(StrictSchema):
    event: Literal["completed"] = "completed"
    run_id: str
    scenario_id: ScenarioId
    ablation_mode: AblationMode
    agents: list[AgentResult]
    summary: SimulationSummary


class AgentDemoErrorEvent(StrictSchema):
    event: Literal["error"] = "error"
    run_id: str
    error: str
