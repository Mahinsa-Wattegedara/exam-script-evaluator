"""SPADE-backed FIPA ACL exchange using deterministic evaluation fixtures."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Awaitable, Callable, Literal


from spade.agent import Agent
from spade.behaviour import OneShotBehaviour
from spade.container import Container
from spade.fipa_message import FIPAMessageBuilder, FIPAMessageParser
from spade.message import Message
from app.schemas.agent_demo import (
    AblationMode,
    AgentDemoRequest,
    AgentDemoCompletedEvent,
    AgentResult,
    CriterionMark,
    EvidenceSpan,
    FipaAclMessage,
    SimulationSummary,
    TokenTotals,
)
from app.services.agents.agent_demo_store import AgentDemoStore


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

ACL_ONTOLOGY = "exam-script-evaluation-v1"
ACL_PROTOCOL = "fipa-propose"
ACL_METADATA_FIELDS = (
    "content-type",
    "conversation-id",
    "creation-timestamp",
    "encoding",
    "idempotency-key",
    "in-reply-to",
    "language",
    "ontology",
    "performative",
    "protocol",
    "reply-by",
    "reply-with",
    "workflow-stage",
)
_SIMULATION_LOCK = asyncio.Lock()


class AgentDemoConfigurationError(RuntimeError):
    pass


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


def _install_builder_metadata(message: Message, metadata: dict[str, str]) -> None:
    for key, value in metadata.items():
        message.set_metadata(key, value)
    message.metadata = dict(metadata)


def _fipa_parser(message: Message) -> FIPAMessageParser:
    metadata = {
        key: value
        for key in ACL_METADATA_FIELDS
        if (value := message.get_metadata(key)) is not None
    }
    builder_metadata = getattr(message, "metadata", None)
    if isinstance(builder_metadata, dict):
        metadata.update(builder_metadata)
    message.metadata = metadata
    return FIPAMessageParser(message)


def build_simulation_result(
    request: AgentDemoRequest,
) -> tuple[list[AgentResult], SimulationSummary]:
    fixture = SCENARIOS[request.scenario_id]
    agents = [_build_agent("A", fixture), _build_agent("B", fixture)]
    message_count = 0 if request.ablation_mode == "no_exchange" else 4
    input_tokens = 820 + message_count * 92
    output_tokens = 210 + message_count * 48
    cost_usd = round((input_tokens * 0.000002) + (output_tokens * 0.000008), 4)
    summary = SimulationSummary(
        final_routing=fixture.final_routing,
        reason_codes=list(fixture.reason_codes),
        total_message_count=message_count,
        token_totals=TokenTotals(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens,
        ),
        cost_usd=cost_usd,
    )
    return agents, summary


class _Sequence:
    def __init__(self) -> None:
        self.value = 0
        self.lock = asyncio.Lock()

    async def next(self) -> int:
        async with self.lock:
            self.value += 1
            return self.value


async def _to_acl_envelope(
    message: Message,
    agent_id: Literal["A", "B"],
    stage: Literal["PEER_EXCHANGE", "REVISION"],
    sequence: int,
    run_id: str,
) -> FipaAclMessage:
    parser = _fipa_parser(message)
    if not parser.is_valid_fipa_message():
        raise ValueError("SPADE produced an invalid FIPA ACL message.")
    content = parser.parse_body()
    if not isinstance(content, dict):
        raise ValueError("FIPA ACL message content must be a JSON object.")

    message_stage = parser.get_custom_metadata("workflow-stage")
    if message_stage != stage:
        raise ValueError("FIPA ACL message workflow stage does not match the exchange.")
    expected_idempotency_key = f"{run_id}:{sequence:04d}"
    idempotency_key = parser.get_custom_metadata("idempotency-key")
    if not isinstance(idempotency_key, str) or idempotency_key != expected_idempotency_key:
        raise ValueError("FIPA ACL message has an invalid idempotency key.")

    metadata = message.metadata
    timestamp = metadata.get("creation-timestamp")
    timestamp_utc = (
        datetime.fromisoformat(timestamp).astimezone(timezone.utc)
        if isinstance(timestamp, str)
        else datetime.now(timezone.utc)
    )
    reply_by_raw = metadata.get("reply-by")
    reply_by = (
        datetime.fromisoformat(reply_by_raw).astimezone(timezone.utc)
        if isinstance(reply_by_raw, str)
        else None
    )
    message_id = str(message.id or parser.get_reply_with())
    return FipaAclMessage(
        message_id=message_id,
        workflow_stage=stage,
        performative=parser.get_performative(),
        sender=str(message.sender),
        receiver=str(message.to),
        sender_role=f"EVALUATOR_{agent_id}",
        receiver_role="EVALUATOR_B" if agent_id == "A" else "EVALUATOR_A",
        content=content,
        language=parser.get_language(),
        ontology=parser.get_ontology(),
        protocol=parser.get_protocol(),
        conversation_id=parser.get_conversation_id(),
        reply_with=parser.get_reply_with(),
        in_reply_to=parser.get_custom_metadata("in-reply-to"),
        reply_by=reply_by,
        timestamp_utc=timestamp_utc,
        idempotency_key=idempotency_key,
    )


class _EvaluationExchangeBehaviour(OneShotBehaviour):
    def __init__(
        self,
        *,
        agent_id: Literal["A", "B"],
        peer_jid: str,
        run_id: str,
        request: AgentDemoRequest,
        result: AgentResult,
        start_gate: asyncio.Event,
        sequence: _Sequence,
        publish_message: Callable[[FipaAclMessage, int], Awaitable[None]],
        completed: asyncio.Future[None],
    ) -> None:
        super().__init__()
        self.agent_id = agent_id
        self.peer_jid = peer_jid
        self.run_id = run_id
        self.request = request
        self.result = result
        self.start_gate = start_gate
        self.sequence = sequence
        self.publish_message = publish_message
        self.completed = completed

    async def _send_acl(
        self,
        *,
        stage: Literal["PEER_EXCHANGE", "REVISION"],
        performative: Literal["inform", "propose"],
        revision_round: bool,
        in_reply_to: str | None = None,
    ) -> FipaAclMessage:
        sequence = await self.sequence.next()
        content = _message_payload(
            self.result,
            self.request.ablation_mode,
            revision_round,
        )
        builder = (
            FIPAMessageBuilder(
                sender=str(self.agent.jid),
                receiver=self.peer_jid,
            )
            .set_performative(performative)
            .set_body(content, as_json=True)
            .set_language("json")
            .set_ontology(ACL_ONTOLOGY)
            .set_protocol(ACL_PROTOCOL)
            .set_conversation_id(self.run_id)
            .set_reply_by(minutes=1)
            .set_custom_metadata("workflow-stage", stage)
            .set_custom_metadata("idempotency-key", f"{self.run_id}:{sequence:04d}")
            .set_custom_metadata(
                "creation-timestamp",
                datetime.now(timezone.utc).isoformat(),
            )
        )
        if in_reply_to:
            builder.set_in_reply_to(in_reply_to)
        message = builder.build()
        _install_builder_metadata(message, builder.metadata)
        await self.send(message)
        envelope = await _to_acl_envelope(
            message,
            self.agent_id,
            stage,
            sequence,
            self.run_id,
        )
        await self.publish_message(envelope, sequence)
        return envelope

    async def run(self) -> None:
        try:
            await self.start_gate.wait()
            if self.request.ablation_mode == "no_exchange":
                return

            own_initial_message = await self._send_acl(
                stage="PEER_EXCHANGE",
                performative="inform",
                revision_round=False,
            )
            peer_message = await self.receive(timeout=20)
            if peer_message is None:
                raise TimeoutError("Evaluator did not receive its peer's initial ACL message.")

            peer_parser = _fipa_parser(peer_message)
            valid, validation_error = peer_parser.validate_fipa_message()
            if not valid:
                raise ValueError(f"Peer sent an invalid FIPA ACL message: {validation_error}")
            if (
                peer_parser.get_conversation_id() != self.run_id
                or peer_parser.get_performative() != "inform"
                or peer_parser.get_ontology() != ACL_ONTOLOGY
                or peer_parser.get_protocol() != ACL_PROTOCOL
                or peer_parser.get_custom_metadata("workflow-stage") != "PEER_EXCHANGE"
                or str(peer_message.sender).split("/", 1)[0] != self.peer_jid
            ):
                raise ValueError("Peer message did not match this evaluation conversation.")

            await self._send_acl(
                stage="REVISION",
                performative="propose",
                revision_round=True,
                in_reply_to=peer_parser.get_reply_with(),
            )
            peer_proposal = await self.receive(timeout=20)
            if peer_proposal is None:
                raise TimeoutError("Evaluator did not receive its peer's revision proposal.")

            proposal_parser = _fipa_parser(peer_proposal)
            valid, validation_error = proposal_parser.validate_fipa_message()
            if not valid:
                raise ValueError(f"Peer sent an invalid FIPA ACL proposal: {validation_error}")
            if (
                proposal_parser.get_conversation_id() != self.run_id
                or proposal_parser.get_performative() != "propose"
                or proposal_parser.get_ontology() != ACL_ONTOLOGY
                or proposal_parser.get_protocol() != ACL_PROTOCOL
                or proposal_parser.get_custom_metadata("workflow-stage") != "REVISION"
                or proposal_parser.get_custom_metadata("in-reply-to")
                != own_initial_message.reply_with
                or str(peer_proposal.sender).split("/", 1)[0] != self.peer_jid
            ):
                raise ValueError("Peer revision proposal did not match this evaluation conversation.")
        except Exception as error:
            if not self.completed.done():
                self.completed.set_exception(error)
        else:
            if not self.completed.done():
                self.completed.set_result(None)


class _EvaluationAgent(Agent):
    def __init__(
        self,
        jid: str,
        password: str,
        *,
        agent_id: Literal["A", "B"],
        peer_jid: str,
        run_id: str,
        request: AgentDemoRequest,
        result: AgentResult,
        start_gate: asyncio.Event,
        sequence: _Sequence,
        publish_message: Callable[[FipaAclMessage, int], Awaitable[None]],
        completed: asyncio.Future[None],
        port: int,
    ) -> None:
        super().__init__(jid, password, port=port)
        self.behaviour_args = {
            "agent_id": agent_id,
            "peer_jid": peer_jid,
            "run_id": run_id,
            "request": request,
            "result": result,
            "start_gate": start_gate,
            "sequence": sequence,
            "publish_message": publish_message,
            "completed": completed,
        }

    async def setup(self) -> None:
        self.add_behaviour(_EvaluationExchangeBehaviour(**self.behaviour_args))


async def run_acl_exchange(
    request: AgentDemoRequest,
    run_id: str,
    results: list[AgentResult],
    store: AgentDemoStore,
    publish_message: Callable[[FipaAclMessage, int], Awaitable[None]],
) -> None:
    if request.ablation_mode == "no_exchange":
        return

    async with _SIMULATION_LOCK:
        required_env = (
            "AGENT_A_JID",
            "AGENT_A_PASSWORD",
            "AGENT_B_JID",
            "AGENT_B_PASSWORD",
        )
        import os

        config = {name: os.getenv(name, "").strip() for name in required_env}
        missing = [name for name, value in config.items() if not value]
        if missing:
            raise AgentDemoConfigurationError(
                "SPADE agent credentials are not configured: " + ", ".join(missing)
            )
        raw_port = os.getenv("AGENT_XMPP_PORT", "5222").strip()
        try:
            port = int(raw_port)
        except ValueError as error:
            raise AgentDemoConfigurationError(
                "AGENT_XMPP_PORT must be a numeric TCP port; use 5222 for the local Prosody setup."
            ) from error
        if not 1 <= port <= 65535:
            raise AgentDemoConfigurationError(
                "AGENT_XMPP_PORT must be between 1 and 65535."
            )
        start_gate = asyncio.Event()
        sequence = _Sequence()
        loop = asyncio.get_running_loop()
        completed = [loop.create_future(), loop.create_future()]

        async def persist_message(message: FipaAclMessage, order: int) -> None:
            await store.insert_message(run_id, order, message)
            await publish_message(message, order)

        agents = [
            _EvaluationAgent(
                config["AGENT_A_JID"],
                config["AGENT_A_PASSWORD"],
                agent_id="A",
                peer_jid=config["AGENT_B_JID"],
                run_id=run_id,
                request=request,
                result=results[0],
                start_gate=start_gate,
                sequence=sequence,
                publish_message=persist_message,
                completed=completed[0],
                port=port,
            ),
            _EvaluationAgent(
                config["AGENT_B_JID"],
                config["AGENT_B_PASSWORD"],
                agent_id="B",
                peer_jid=config["AGENT_A_JID"],
                run_id=run_id,
                request=request,
                result=results[1],
                start_gate=start_gate,
                sequence=sequence,
                publish_message=persist_message,
                completed=completed[1],
                port=port,
            ),
        ]
        container = Container()
        for agent in agents:
            container.unregister(str(agent.jid))

        try:
            startup = await asyncio.gather(
                *(agent.start(auto_register=False) for agent in agents),
                return_exceptions=True,
            )
            startup_errors = [item for item in startup if isinstance(item, Exception)]
            if startup_errors:
                raise RuntimeError(f"Could not start SPADE evaluators: {startup_errors[0]}")

            start_gate.set()
            await asyncio.wait_for(asyncio.gather(*completed), timeout=30)
        finally:
            start_gate.set()
            await asyncio.gather(
                *(agent.stop() for agent in agents if agent.is_alive()),
                return_exceptions=True,
            )
