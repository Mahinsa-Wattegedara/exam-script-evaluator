"""Commit evaluator pairs and expose the controlled Module 3 handoff."""

import asyncio
from datetime import datetime
from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import BaseModel

from app.schemas.approved_rubric import ApprovedRubricResponse
from app.schemas.evaluation import (
    DisputePacket, EvaluationRun, EvaluatorOutcome, ModerationPolicy, ModerationResult,
    ModerationState, ModerationStatus, QueueFailure, QueueStatus, StartEvaluation,
)
from app.services.evaluation_validation import validate_inputs, validate_packets
from app.services.evaluators import Evaluator
from app.services.ocr_providers.base import resolve_env_var


class StoredRun(BaseModel):
    request_snapshot: StartEvaluation
    rubric_snapshot: ApprovedRubricResponse
    created_at: datetime
    queue_status: QueueStatus
    queue_failure: QueueFailure | None
    initial: tuple[EvaluatorOutcome, EvaluatorOutcome] | None
    revision_packets: tuple[DisputePacket, DisputePacket] | None
    revision: tuple[EvaluatorOutcome, EvaluatorOutcome] | None
    moderation_state: ModerationState = "PENDING"
    moderation_policy: ModerationPolicy | None = None
    moderation_result: ModerationResult | None = None

    def summary(self) -> EvaluationRun:
        request = self.request_snapshot
        policy = self.moderation_policy or request.moderation_policy or ModerationPolicy()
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
            status=self.queue_status,
            failure_reason=self.queue_failure,
            initial=self.initial,
            revision_started=self.revision_packets is not None,
            revision=self.revision,
            moderation=ModerationStatus(
                state=self.moderation_state,
                policy=policy,
                result=self.moderation_result,
                packets_committed=self.revision_packets is not None,
                revisions_committed=self.revision is not None,
            ),
        )


class EvaluationRunStore:
    def __init__(self, client: httpx.AsyncClient, username: str | None = None):
        self.client = client
        self.username = username
        url = resolve_env_var("SUPABASE_URL") or resolve_env_var("NEXT_PUBLIC_SUPABASE_URL")
        key = resolve_env_var("SUPABASE_SECRET_KEY") or resolve_env_var("SUPABASE_SERVICE_ROLE_KEY")
        if not url or not key:
            raise HTTPException(503, "Configure the backend Supabase URL and service key.")
        self.url = url.rstrip("/") + "/rest/v1"
        self.headers = {"apikey": key, "Authorization": f"Bearer {key}"}

    def _filters(self, run_id: UUID) -> dict[str, str]:
        if self.username is None:
            raise ValueError("A teacher is required to access an individual evaluation run.")
        return {"run_id": f"eq.{run_id}", "teacher_username": f"eq.{self.username}"}

    async def _request(
        self, method: str, *, resource: str = "module2_evaluation_runs", prefer: str | None = None, **kwargs,
    ) -> list[dict]:
        headers = {**self.headers, "Prefer": prefer} if prefer else self.headers
        try:
            response = await self.client.request(method, f"{self.url}/{resource}", headers=headers, **kwargs)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            try:
                code = exc.response.json().get("code")
            except (ValueError, AttributeError):
                code = None
            if exc.response.status_code == 404 or code in ("PGRST204", "42703"):
                raise HTTPException(503, "Apply Module 2 evaluation migrations 007, 008 and 009 to Supabase.") from exc
            raise HTTPException(503, "The evaluation database could not complete the operation.") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(503, "The evaluation database is unavailable.") from exc

    async def get(self, run_id: UUID) -> StoredRun | None:
        rows = await self._request("GET", params=self._filters(run_id))
        if rows and "queue_status" not in rows[0]:
            raise HTTPException(503, "Apply migration 008_module2_evaluation_queue.sql to Supabase.")
        return StoredRun.model_validate(rows[0]) if rows else None

    async def reserve(self, request: StartEvaluation, rubric: ApprovedRubricResponse) -> StoredRun | None:
        if self.username is None:
            raise ValueError("A teacher is required to enqueue an evaluation run.")
        policy = request.moderation_policy or ModerationPolicy()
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
                "queue_status": "QUEUED",
                "moderation_policy": policy.model_dump(mode="json"),
            },
        )
        return StoredRun.model_validate(rows[0]) if rows else None

    async def claim_next(self, claim_id: UUID) -> StoredRun | None:
        rows = await self._request(
            "POST", resource="rpc/claim_module2_evaluation", json={"p_claim_id": str(claim_id)},
        )
        return StoredRun.model_validate(rows[0]) if rows else None

    async def finish_job(
        self, run_id: UUID, claim_id: UUID,
        *, outcomes: tuple[EvaluatorOutcome, EvaluatorOutcome] | None = None, failure: QueueFailure | None = None,
        keep_claim: bool = False,
    ) -> bool:
        changes = {
            "queue_status": "FAILED" if failure else ("RUNNING" if keep_claim else "COMPLETED"),
            "queue_failure": failure,
        }
        if not keep_claim:
            changes.update({"claim_id": None, "claim_expires_at": None})
        if outcomes is not None:
            changes["initial"] = [item.model_dump(mode="json") for item in outcomes]
        rows = await self._request(
            "PATCH",
            params={
                "run_id": f"eq.{run_id}", "queue_status": "eq.RUNNING",
                "claim_id": f"eq.{claim_id}", "claim_expires_at": "gt.now", "initial": "is.null",
            },
            prefer="return=representation",
            json=changes,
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

    async def claim_revision(self, run_id: UUID, packets: tuple[DisputePacket, DisputePacket]) -> StoredRun:
        return await self._set_once(run_id, "revision_packets", packets)

    async def commit_revision(self, run_id: UUID, outcomes: tuple[EvaluatorOutcome, EvaluatorOutcome]) -> StoredRun:
        return await self._set_once(run_id, "revision", outcomes)

    async def commit_packets_for_claim(
        self, run_id: UUID, claim_id: UUID, packets: tuple[DisputePacket, DisputePacket],
    ) -> bool:
        message = {
            "stage": "PACKETS_COMMITTED", "sender": "MODERATOR", "recipient": "EVALUATORS",
            "purpose": "EVIDENCE_EXCHANGE",
            "idempotency_key": f"{run_id}:PACKETS_COMMITTED:MODERATOR:EVALUATORS:EVIDENCE_EXCHANGE",
            "payload": [item.model_dump(mode="json") for item in packets],
        }
        rows = await self._request(
            "POST", resource="rpc/advance_module2_moderation",
            json={
                "p_run_id": str(run_id), "p_claim_id": str(claim_id),
                "p_state": "PACKETS_COMMITTED",
                "p_packets": [item.model_dump(mode="json") for item in packets],
                "p_revision": None, "p_message": message,
            },
        )
        return bool(rows)

    async def commit_revision_for_claim(
        self, run_id: UUID, claim_id: UUID, outcomes: tuple[EvaluatorOutcome, EvaluatorOutcome],
    ) -> bool:
        message = {
            "stage": "REVISIONS_COMMITTED", "sender": "SYSTEM", "recipient": "MODERATOR",
            "purpose": "REVISION_PAIR",
            "idempotency_key": f"{run_id}:REVISIONS_COMMITTED:SYSTEM:MODERATOR:REVISION_PAIR",
            "payload": [item.model_dump(mode="json") for item in outcomes],
        }
        rows = await self._request(
            "POST", resource="rpc/advance_module2_moderation",
            json={
                "p_run_id": str(run_id), "p_claim_id": str(claim_id),
                "p_state": "REVISIONS_COMMITTED",
                "p_packets": None,
                "p_revision": [item.model_dump(mode="json") for item in outcomes],
                "p_message": message,
            },
        )
        return bool(rows)

    async def finish_moderation(
        self, run_id: UUID, claim_id: UUID, state: ModerationState, result: ModerationResult,
    ) -> bool:
        message = {
            "run_id": str(run_id),
            "stage": state,
            "sender": "MODERATOR",
            "recipient": "SYSTEM",
            "purpose": "ROUTE",
            "idempotency_key": f"{run_id}:{state}:MODERATOR:SYSTEM:ROUTE",
            "payload": result.model_dump(mode="json"),
        }
        rows = await self._request(
            "POST", resource="rpc/complete_module2_moderation",
            json={
                "p_run_id": str(run_id), "p_claim_id": str(claim_id),
                "p_state": state, "p_result": result.model_dump(mode="json"),
                "p_message": message,
            },
        )
        return bool(rows)


async def enqueue_evaluation(
    store: EvaluationRunStore, request: StartEvaluation, rubric: ApprovedRubricResponse,
) -> EvaluationRun:
    try:
        validate_inputs(request, rubric)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    run = await store.reserve(request, rubric)
    if run is None:
        run = await store.get(request.run_id)
        if run is None or run.request_snapshot != request or run.rubric_snapshot.rubricId != rubric.rubricId:
            raise HTTPException(409, "This run ID is already in use.")
    return run.summary()


async def revise_evaluation(
    store: EvaluationRunStore, evaluator: Evaluator, run_id: UUID, packet_a: DisputePacket, packet_b: DisputePacket,
) -> EvaluationRun:
    """Server-only entry point for Module 3 after its eligibility and budget checks."""
    run = await store.get(run_id)
    if run is None:
        raise HTTPException(404, "Evaluation run not found.")
    try:
        validate_packets(run.summary(), packet_a, packet_b)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if run.revision_packets is not None:
        if run.revision_packets == (packet_a, packet_b):
            return run.summary()
        raise HTTPException(409, "This run already has a revision round.")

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
