"""Run an initial pair or a claimed revision pair with role-specific inputs."""

from typing import NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.schemas.approved_rubric import ApprovedRubricResponse
from app.schemas.evaluation import DisputePacket, EvaluatorOutcome, Judgment, StartEvaluation
from app.services.evaluators import Evaluator


class ApprovedInputs(TypedDict):
    request: StartEvaluation
    rubric: ApprovedRubricResponse


class RevisionInput(TypedDict):
    own_initial: Judgment
    packet: DisputePacket


class EvaluatorAInput(ApprovedInputs):
    revision_a: NotRequired[RevisionInput]


class EvaluatorBInput(ApprovedInputs):
    revision_b: NotRequired[RevisionInput]


class GradingInput(EvaluatorAInput, EvaluatorBInput):
    pass


class GradingResult(TypedDict):
    outcomes: tuple[EvaluatorOutcome, EvaluatorOutcome]


class GradingState(GradingInput, GradingResult, total=False):
    outcome_a: EvaluatorOutcome
    outcome_b: EvaluatorOutcome


async def mark_a(state: EvaluatorAInput, runtime: Runtime[Evaluator]):
    outcome = await runtime.context.mark("A", state["request"], state["rubric"], **state.get("revision_a", {}))
    return {"outcome_a": outcome}


async def mark_b(state: EvaluatorBInput, runtime: Runtime[Evaluator]):
    outcome = await runtime.context.mark("B", state["request"], state["rubric"], **state.get("revision_b", {}))
    return {"outcome_b": outcome}


def collect(state: GradingState) -> GradingResult:
    return {"outcomes": (state["outcome_a"], state["outcome_b"])}


builder = StateGraph(
    GradingState, input_schema=GradingInput, output_schema=GradingResult, context_schema=Evaluator,
)
# LangGraph projects the state onto each role's schema before executing its node.
builder.add_node("evaluator_a", mark_a, input_schema=EvaluatorAInput)
builder.add_node("evaluator_b", mark_b, input_schema=EvaluatorBInput)
builder.add_node("collect", collect)
builder.add_edge(START, "evaluator_a")
builder.add_edge(START, "evaluator_b")
builder.add_edge(["evaluator_a", "evaluator_b"], "collect")
builder.add_edge("collect", END)
grading_graph = builder.compile()
