"""Coordinate the two independent initial judgments for one claimed job."""

from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.schemas.approved_rubric import ApprovedRubricResponse
from app.schemas.evaluation import EvaluatorOutcome, StartEvaluation
from app.services.evaluators import Evaluator


class GradingInput(TypedDict):
    request: StartEvaluation
    rubric: ApprovedRubricResponse


class GradingResult(TypedDict):
    outcomes: tuple[EvaluatorOutcome, EvaluatorOutcome]


class GradingState(GradingInput, GradingResult, total=False):
    outcome_a: EvaluatorOutcome
    outcome_b: EvaluatorOutcome


async def mark_a(state: GradingInput, runtime: Runtime[Evaluator]):
    return {"outcome_a": await runtime.context.mark("A", state["request"], state["rubric"])}


async def mark_b(state: GradingInput, runtime: Runtime[Evaluator]):
    return {"outcome_b": await runtime.context.mark("B", state["request"], state["rubric"])}


def collect(state: GradingState) -> GradingResult:
    return {"outcomes": (state["outcome_a"], state["outcome_b"])}


builder = StateGraph(
    GradingState, input_schema=GradingInput, output_schema=GradingResult, context_schema=Evaluator,
)
# Each branch receives only the approved inputs. The join waits for both roles.
builder.add_node("evaluator_a", mark_a, input_schema=GradingInput)
builder.add_node("evaluator_b", mark_b, input_schema=GradingInput)
builder.add_node("collect", collect)
builder.add_edge(START, "evaluator_a")
builder.add_edge(START, "evaluator_b")
builder.add_edge(["evaluator_a", "evaluator_b"], "collect")
builder.add_edge("collect", END)
grading_graph = builder.compile()
