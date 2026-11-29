"""Contracts for the temporary, deterministic multi-agent evaluation demo."""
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
    id: str
    workflow_stage: Literal["PEER_EXCHANGE", "REVISION"]
    performative: Literal["INFORM", "PROPOSE"]
    sender_role: Literal["EVALUATOR_A", "EVALUATOR_B"]
    receiver_role: Literal["EVALUATOR_A", "EVALUATOR_B"]
    timestamp_utc: str
    idempotency_key: str
    payload: dict[str, Any]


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


class AgentDemoResponse(StrictSchema):
    scenario_id: ScenarioId
    ablation_mode: AblationMode
    agents: list[AgentResult]
    messages: list[FipaAclMessage]
    summary: SimulationSummary
