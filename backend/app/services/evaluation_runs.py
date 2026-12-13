"""Commit evaluator pairs and expose the controlled Module 3 handoff."""

import asyncio
from datetime import datetime
from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import BaseModel

from app.schemas.approved_rubric import ApprovedRubricResponse
from app.schemas.evaluation import DisputePacket, EvaluationRun, EvaluatorOutcome, StartEvaluation
from app.services.evaluation_validation import validate_inputs, validate_packets
from app.services.evaluators import Evaluator
from app.services.ocr_providers.base import resolve_env_var


class StoredRun(BaseModel):
    request_snapshot: StartEvaluation
    rubric_snapshot: ApprovedRubricResponse
    created_at: datetime
    initial: tuple[EvaluatorOutcome, EvaluatorOutcome] | None
    revision_packets: tuple[DisputePacket, DisputePacket] | None
    revision: tuple[EvaluatorOutcome, EvaluatorOutcome] | None

    def summary(self) -> EvaluationRun:
        request = self.request_snapshot
        return EvaluationRun(
            run_id=request.run_id,
            assessment_id=request.answer.assessment_id,
            question_id=request.answer.question_id,
            pseudonymous_script_code=request.answer.pseudonymous_script_code,
            transcript_version=request.answer.transcript_version,
            rubric_id=self.rubric_snapshot.rubricId,
            rubric_version=request.rubric_version,
            mark_increment=request.mark_increment,
            created_at=self.created_at,
            initial=self.initial,
            revision_started=self.revision_packets is not None,
            revision=self.revision,
        )


class EvaluationRunStore:
    def __init__(self, client: httpx.AsyncClient, username: str):
        self.client = client
        self.username = username
        url = resolve_env_var("SUPABASE_URL") or resolve_env_var("NEXT_PUBLIC_SUPABASE_URL")
        key = resolve_env_var("SUPABASE_SECRET_KEY") or resolve_env_var("SUPABASE_SERVICE_ROLE_KEY")
        if not url or not key:
            raise HTTPException(503, "Configure the backend Supabase URL and service key.")
        self.url = url.rstrip("/") + "/rest/v1/module2_evaluation_runs"
        self.headers = {"apikey": key, "Authorization": f"Bearer {key}"}

    def _filters(self, run_id: UUID) -> dict[str, str]:
        return {"run_id": f"eq.{run_id}", "teacher_username": f"eq.{self.username}"}

    async def _request(self, method: str, *, prefer: str | None = None, **kwargs) -> list[dict]:
        headers = {**self.headers, "Prefer": prefer} if prefer else self.headers
        try:
            response = await self.client.request(method, self.url, headers=headers, **kwargs)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise HTTPException(503, "Apply migration 007_module2_evaluation_runs.sql to Supabase.") from exc
            raise HTTPException(503, "The evaluation database could not complete the operation.") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(503, "The evaluation database is unavailable.") from exc

    async def get(self, run_id: UUID) -> StoredRun | None:
        rows = await self._request("GET", params=self._filters(run_id))
        return StoredRun.model_validate(rows[0]) if rows else None

    async def reserve(self, request: StartEvaluation, rubric: ApprovedRubricResponse) -> bool:
        rows = await self._request(
            "POST",
            params={"on_conflict": "run_id"},
            prefer="resolution=ignore-duplicates,return=representation",
            json={
                "run_id": str(request.run_id),
                "assessment_id": request.answer.assessment_id,
                "rubric_id": rubric.rubricId,
                "teacher_username": self.username,
                "request_snapshot": request.model_dump(mode="json"),
                "rubric_snapshot": rubric.model_dump(mode="json"),
            },
        )
        return bool(rows)

    async def _set_once(self, run_id: UUID, field: str, items: tuple[BaseModel, BaseModel]) -> StoredRun:
        rows = await self._request(
            "PATCH",
            params={**self._filters(run_id), field: "is.null"},
            prefer="return=representation",
            json={field: [item.model_dump(mode="json") for item in items]},
        )
        if not rows:
            raise HTTPException(409, "This evaluation step was already started or committed.")
        return StoredRun.model_validate(rows[0])

    async def commit_initial(self, run_id: UUID, outcomes: tuple[EvaluatorOutcome, EvaluatorOutcome]) -> StoredRun:
        return await self._set_once(run_id, "initial", outcomes)

    async def claim_revision(self, run_id: UUID, packets: tuple[DisputePacket, DisputePacket]) -> StoredRun:
        return await self._set_once(run_id, "revision_packets", packets)

    async def commit_revision(self, run_id: UUID, outcomes: tuple[EvaluatorOutcome, EvaluatorOutcome]) -> StoredRun:
        return await self._set_once(run_id, "revision", outcomes)


async def start_evaluation(
    store: EvaluationRunStore, evaluator: Evaluator, request: StartEvaluation, rubric: ApprovedRubricResponse,
) -> EvaluationRun:
    try:
        validate_inputs(request, rubric)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    if not await store.reserve(request, rubric):
        existing = await store.get(request.run_id)
        if existing is None or existing.request_snapshot != request or existing.rubric_snapshot.rubricId != rubric.rubricId:
            raise HTTPException(409, "This run ID is already in use.")
        return existing.summary()

    a, b = await asyncio.gather(evaluator.mark("A", request, rubric), evaluator.mark("B", request, rubric))
    return (await store.commit_initial(request.run_id, (a, b))).summary()


async def revise_evaluation(
    store: EvaluationRunStore, evaluator: Evaluator, run_id: UUID, packet_a: DisputePacket, packet_b: DisputePacket,
) -> EvaluationRun:
    """Server-only entry point for Module 3 after its eligibility and budget checks."""
    run = await store.get(run_id)
    if run is None:
        raise HTTPException(404, "Evaluation run not found.")
    if run.revision_packets is not None:
        if run.revision_packets == (packet_a, packet_b):
            return run.summary()
        raise HTTPException(409, "This run already has a revision round.")
    try:
        validate_packets(run.summary(), packet_a, packet_b)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    if run.initial is None or run.initial[0].judgment is None or run.initial[1].judgment is None:
        raise HTTPException(409, "Both valid initial judgments are required.")
    try:
        await store.claim_revision(run_id, (packet_a, packet_b))
    except HTTPException as exc:
        if exc.status_code == 409:
            current = await store.get(run_id)
            if current is not None and current.revision_packets == (packet_a, packet_b):
                return current.summary()
        raise
    request, rubric = run.request_snapshot, run.rubric_snapshot
    a, b = await asyncio.gather(
        evaluator.mark("A", request, rubric, own_initial=run.initial[0].judgment, packet=packet_a),
        evaluator.mark("B", request, rubric, own_initial=run.initial[1].judgment, packet=packet_b),
    )
    return (await store.commit_revision(run_id, (a, b))).summary()
