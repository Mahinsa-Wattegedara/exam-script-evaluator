"""Teacher API for starting and reading Module 2 evaluation runs."""

import re
import os
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import Field

from app.routes.approved_rubrics import Repository, ResourceId, Teacher
from app.schemas.approved_rubric import ApprovedRubricResponse
from app.schemas.evaluation import DisputePacket, DisputedCriterion, EvaluationRun, EvaluationSchema, StartEvaluation
from app.services.evaluation_providers import create_evaluation_provider
from app.services.evaluation_runs import EvaluationRunStore, enqueue_evaluation, run_revision_graph
from app.services.evaluation_validation import rubric_for_answer, rubric_question_id, validate_packet_contents
from app.services.evaluators import Evaluator

router = APIRouter(prefix="/api/v1/module2/evaluations", tags=["Independent evaluation"])


@router.get("/rubric/{assessment_id}/{question_id}", response_model=ApprovedRubricResponse)
async def evaluation_rubric(
    assessment_id: ResourceId, question_id: ResourceId, teacher: Teacher, rubrics: Repository,
    version: int | None = None,
) -> ApprovedRubricResponse:
    versions = await rubrics.read(
        assessment_id, rubric_question_id(question_id), teacher.username, version=version, latest=version is None,
    )
    if len(versions) != 1:
        raise HTTPException(409, "The requested rubric version is ambiguous.")
    try:
        return rubric_for_answer(question_id, versions[0])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("", response_model=EvaluationRun, status_code=202)
async def start(payload: StartEvaluation, teacher: Teacher, rubrics: Repository) -> EvaluationRun:
    answer = payload.answer
    if answer.approval_status != "APPROVED" or answer.routing_status != "READY_FOR_AI":
        raise HTTPException(422, "An approved AnswerReady transcript routed to AI is required.")
    if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", value) for value in (
        answer.assessment_id, answer.question_id,
    )):
        raise HTTPException(422, "The answer must specify valid assessment and question IDs.")

    versions = await rubrics.read(
        answer.assessment_id, rubric_question_id(answer.question_id), teacher.username, version=payload.rubric_version,
    )
    if len(versions) != 1:
        raise HTTPException(409, "The requested rubric version is ambiguous.")
    store = EvaluationRunStore(rubrics.client, teacher.username)
    return await enqueue_evaluation(store, payload, versions[0])


@router.get("/{run_id}", response_model=EvaluationRun)
async def get(run_id: UUID, teacher: Teacher, rubrics: Repository) -> EvaluationRun:
    run = await EvaluationRunStore(rubrics.client, teacher.username).get(run_id)
    if run is None:
        raise HTTPException(404, "Evaluation run not found.")
    await rubrics.require_owned_assessment(run.request_snapshot.answer.assessment_id, teacher.username)
    return run.summary()


class Simulation(EvaluationSchema):
    for_a: list[DisputedCriterion] = Field(min_length=1)
    for_b: list[DisputedCriterion] = Field(min_length=1)


@router.post("/{run_id}/simulate", response_model=EvaluationRun, include_in_schema=False)
async def simulate(run_id: UUID, payload: Simulation, teacher: Teacher, rubrics: Repository) -> EvaluationRun:
    """Preview a hypothetical dispute without claiming the moderator's revision."""
    if os.getenv("APP_ENV") != "development":
        raise HTTPException(404, "Start the local API with APP_ENV=development to simulate disputes.")
    run = await EvaluationRunStore(rubrics.client, teacher.username).get(run_id)
    if run is None:
        raise HTTPException(404, "Evaluation run not found.")
    summary = run.summary()
    await rubrics.require_owned_assessment(summary.assessment_id, teacher.username)
    if (summary.status != "COMPLETED" or summary.revision_started or not summary.initial
            or [item.role for item in summary.initial] != ["A", "B"]):
        raise HTTPException(409, "Choose a completed initial run without a revision.")
    refs = summary.model_dump(include={
        "run_id", "assessment_id", "question_id", "transcript_version", "rubric_id", "rubric_version",
    })
    a = DisputePacket(**refs, recipient="A", criteria=payload.for_a)
    b = DisputePacket(**refs, recipient="B", criteria=payload.for_b)
    try:
        validate_packet_contents(summary, a, b)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    async with httpx.AsyncClient(timeout=45) as client:
        try:
            evaluator = Evaluator(create_evaluation_provider(client))
        except ValueError as exc:
            raise HTTPException(503, "Check the local Gemini configuration.") from exc
        summary.revision = await run_revision_graph(run, evaluator, a, b)
    return summary
