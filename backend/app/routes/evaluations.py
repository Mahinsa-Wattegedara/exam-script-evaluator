"""Teacher API for starting and reading Module 2 evaluation runs."""

import re
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException

from app.routes.approved_rubrics import Repository, Teacher
from app.schemas.evaluation import EvaluationRun, StartEvaluation
from app.services.evaluation_providers import create_evaluation_provider
from app.services.evaluation_runs import EvaluationRunStore, start_evaluation
from app.services.evaluators import Evaluator

router = APIRouter(prefix="/api/v1/module2/evaluations", tags=["Independent evaluation"])


@router.post("", response_model=EvaluationRun)
async def start(payload: StartEvaluation, teacher: Teacher, rubrics: Repository) -> EvaluationRun:
    answer = payload.answer
    if answer.approval_status != "APPROVED" or answer.routing_status != "READY_FOR_AI":
        raise HTTPException(422, "An approved AnswerReady transcript routed to AI is required.")
    if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", value) for value in (
        answer.assessment_id, answer.question_id,
    )):
        raise HTTPException(422, "The answer must specify valid assessment and question IDs.")

    versions = await rubrics.read(answer.assessment_id, answer.question_id, teacher.username, version=payload.rubric_version)
    if len(versions) != 1:
        raise HTTPException(409, "The requested rubric version is ambiguous.")
    store = EvaluationRunStore(rubrics.client, teacher.username)
    existing = await store.get(payload.run_id)
    if existing:
        if existing.request_snapshot != payload or existing.rubric_snapshot.rubricId != versions[0].rubricId:
            raise HTTPException(409, "This run ID is already in use.")
        return existing.summary()

    async with httpx.AsyncClient(timeout=45.0) as client:
        try:
            provider = create_evaluation_provider(client)
        except ValueError as exc:
            raise HTTPException(503, str(exc)) from exc
        return await start_evaluation(store, Evaluator(provider), payload, versions[0])


@router.get("/{run_id}", response_model=EvaluationRun)
async def get(run_id: UUID, teacher: Teacher, rubrics: Repository) -> EvaluationRun:
    run = await EvaluationRunStore(rubrics.client, teacher.username).get(run_id)
    if run is None:
        raise HTTPException(404, "Evaluation run not found.")
    await rubrics.require_owned_assessment(run.request_snapshot.answer.assessment_id, teacher.username)
    return run.summary()
