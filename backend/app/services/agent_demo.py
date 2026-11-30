"""Deterministic fixtures for the temporary multi-agent evaluation demo."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from app.schemas.agent_demo import (
    AblationMode,
    AgentDemoRequest,
    AgentDemoResponse,
    AgentResult,
    CriterionMark,
    EvidenceSpan,
    FipaAclMessage,
    SimulationSummary,
    TokenTotals,
)


@dataclass(frozen=True)
class CriterionFixture:
    criterion_id: str
    description: str
    max_mark: float
    initial_a: float
    revised_a: float
    initial_b: float
    revised_b: float
    evidence_a: tuple[tuple[str, str], ...]
    evidence_b: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class ScenarioFixture:
    criteria: tuple[CriterionFixture, ...]
    final_routing: Literal["ACCEPTED_PROVISIONAL", "REFER_TO_TEACHER"]
    reason_codes: tuple[str, ...]


SCENARIOS: dict[str, ScenarioFixture] = {
    "agreement_clean": ScenarioFixture(
        criteria=(
            CriterionFixture("C1", "Identifies the governing principle", 4, 4, 4, 4, 4,
                             (("Q1-L2", "The response states the governing principle."),),
                             (("Q1-L2", "The same principle is clearly identified."),)),
            CriterionFixture("C2", "Applies the principle to the facts", 3, 3, 3, 3, 3,
                             (("Q1-L4", "The principle is applied to the given facts."),),
                             (("Q1-L4", "The facts are linked to the rule."),)),
            CriterionFixture("C3", "Reaches a supported conclusion", 3, 2, 2, 2, 2,
                             (("Q1-L6", "A concise conclusion follows."),),
                             (("Q1-L6", "The answer reaches a supported result."),)),
        ),
        final_routing="ACCEPTED_PROVISIONAL",
        reason_codes=("AGENT_AGREEMENT", "WITHIN_ACCEPTANCE_THRESHOLD"),
    ),
    "equal_total_dispute": ScenarioFixture(
        criteria=(
            CriterionFixture("C1", "Identifies the governing principle", 4, 4, 4, 2, 2,
                             (("Q2-L1", "A correctly names the governing principle."),),
                             (("Q2-L1", "B names a related but incomplete principle."),)),
            CriterionFixture("C2", "Applies the principle to the facts", 3, 3, 3, 2, 2,
                             (("Q2-L3", "A connects the rule to the facts."),),
                             (("Q2-L3", "B makes a partial factual link."),)),
            CriterionFixture("C3", "Reaches a supported conclusion", 3, 1, 1, 4, 4,
                             (("Q2-L5", "A gives a brief conclusion."),),
                             (("Q2-L5", "B develops a supported conclusion."),)),
        ),
        final_routing="REFER_TO_TEACHER",
        reason_codes=("EQUAL_TOTAL_CRITERION_DISPUTE",),
    ),
    "threshold_exceeded": ScenarioFixture(
        criteria=(
            CriterionFixture("C1", "Identifies the governing principle", 4, 1, 1, 2, 2,
                             (("Q3-L1", "A mentions a relevant term."),),
                             (("Q3-L1", "B identifies part of the rule."),)),
            CriterionFixture("C2", "Applies the principle to the facts", 3, 1, 1, 1, 1,
                             (("Q3-L3", "A makes a limited factual connection."),),
                             (("Q3-L3", "B gives a brief application."),)),
            CriterionFixture("C3", "Reaches a supported conclusion", 3, 1, 1, 1, 1,
                             (("Q3-L5", "A states an unsupported conclusion."),),
                             (("Q3-L5", "B states a conclusion without support."),)),
        ),
        final_routing="REFER_TO_TEACHER",
        reason_codes=("ACCEPTANCE_THRESHOLD_EXCEEDED",),
    ),
    "post_revision_deadlock": ScenarioFixture(
        criteria=(
            CriterionFixture("C1", "Identifies the governing principle", 4, 3, 4, 3, 3,
                             (("Q4-L1", "A adds a clarifying rule reference."),),
                             (("Q4-L1", "B identifies the main rule."),)),
            CriterionFixture("C2", "Applies the principle to the facts", 3, 3, 3, 2, 2,
                             (("Q4-L3", "A links the rule to the key fact."),),
                             (("Q4-L3", "B provides a partial application."),)),
            CriterionFixture("C3", "Reaches a supported conclusion", 3, 1, 1, 3, 3,
                             (("Q4-L5", "A gives a short conclusion."),),
                             (("Q4-L5", "B supports its conclusion with a reason."),)),
        ),
        final_routing="REFER_TO_TEACHER",
        reason_codes=("POST_REVISION_DEADLOCK", "CRITERION_DISAGREEMENT"),
    ),
}

BASE_TIMESTAMP = datetime(2026, 1, 15, 10, 0, tzinfo=timezone.utc)


def _build_agent(agent_id: Literal["A", "B"], fixture: ScenarioFixture) -> AgentResult:
    is_a = agent_id == "A"
    criteria = [
        CriterionMark(
            criterion_id=criterion.criterion_id,
            description=criterion.description,
            max_mark=criterion.max_mark,
            initial_mark=criterion.initial_a if is_a else criterion.initial_b,
            revised_mark=criterion.revised_a if is_a else criterion.revised_b,
            evidence_spans=[
                EvidenceSpan(span_id=span_id, text=text)
                for span_id, text in (criterion.evidence_a if is_a else criterion.evidence_b)
            ],
        )
        for criterion in fixture.criteria
    ]
    initial_total = sum(mark.initial_mark for mark in criteria)
    revised_total = sum(mark.revised_mark for mark in criteria)
    has_revision = any(mark.initial_mark != mark.revised_mark for mark in criteria)
    return AgentResult(
        agent_id=agent_id,
        label=f"Evaluator {agent_id}",
        criteria=criteria,
        initial_total=initial_total,
        revised_total=revised_total,
        revision_action="REVISED" if has_revision else "RETAINED",
    )


def _message_payload(
    agent: AgentResult,
    ablation_mode: AblationMode,
    revision_round: bool,
) -> dict[str, object]:
    if ablation_mode == "score_exchange":
        score_key = "revised_mark" if revision_round else "initial_mark"
        scores = [
            {"criterion_id": criterion.criterion_id, "mark": getattr(criterion, score_key)}
            for criterion in agent.criteria
        ]
        return {
            "criterion_scores": scores,
            "peer_score": agent.revised_total if revision_round else agent.initial_total,
            "peer_scores_masked": False,
        }

    return {
        "peer_score": None,
        "peer_scores_masked": True,
        "evidence_spans": [
            {"span_id": span.span_id, "text": span.text}
            for criterion in agent.criteria
            for span in criterion.evidence_spans
        ],
    }


def simulate_agent_evaluation(request: AgentDemoRequest) -> AgentDemoResponse:
    fixture = SCENARIOS[request.scenario_id]
    agents = [_build_agent("A", fixture), _build_agent("B", fixture)]
    messages: list[FipaAclMessage] = []

    if request.ablation_mode != "no_exchange":
        for revision_round in (False, True):
            for agent in agents:
                receiver_role = "EVALUATOR_B" if agent.agent_id == "A" else "EVALUATOR_A"
                stage = "REVISION" if revision_round else "PEER_EXCHANGE"
                performative = "PROPOSE" if revision_round else "INFORM"
                message_index = len(messages) + 1
                timestamp = BASE_TIMESTAMP + timedelta(seconds=message_index * 30)
                messages.append(
                    FipaAclMessage(
                        id=f"msg-{request.scenario_id}-{request.ablation_mode}-{message_index:02d}",
                        workflow_stage=stage,
                        performative=performative,
                        sender_role=f"EVALUATOR_{agent.agent_id}",
                        receiver_role=receiver_role,
                        timestamp_utc=timestamp.isoformat().replace("+00:00", "Z"),
                        idempotency_key=(
                            f"demo:{request.scenario_id}:{request.ablation_mode}:{message_index:02d}"
                        ),
                        payload=_message_payload(agent, request.ablation_mode, revision_round),
                    )
                )

    input_tokens = 820 + len(messages) * 92
    output_tokens = 210 + len(messages) * 48
    cost_usd = round((input_tokens * 0.000002) + (output_tokens * 0.000008), 4)
    summary = SimulationSummary(
        final_routing=fixture.final_routing,
        reason_codes=list(fixture.reason_codes),
        total_message_count=len(messages),
        token_totals=TokenTotals(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens,
        ),
        cost_usd=cost_usd,
    )
    return AgentDemoResponse(
        scenario_id=request.scenario_id,
        ablation_mode=request.ablation_mode,
        agents=agents,
        messages=messages,
        summary=summary,
    )
