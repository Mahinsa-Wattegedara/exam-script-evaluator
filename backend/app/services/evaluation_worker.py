"""Run the initial evaluation queue with python -m app.services.evaluation_worker."""

import asyncio
import logging
from uuid import uuid4

import httpx
from fastapi import HTTPException

from app.services.evaluation_providers import create_evaluation_provider
from app.services.evaluation_moderator import build_packets, detect_disputes, policy_for, route_moderation
from app.services.evaluation_runs import EvaluationRunStore
from app.services.evaluators import Evaluator

logger = logging.getLogger(__name__)
JOB_TIMEOUT_SECONDS = 110  # Leave time to persist the result before the three-minute claim expires.


async def process_next_evaluation(store: EvaluationRunStore, evaluator: Evaluator) -> bool:
    claim_id = uuid4()
    job = await store.claim_next(claim_id)
    if job is None:
        return False

    request, rubric = job.request_snapshot, job.rubric_snapshot
    outcomes = None
    failure = None
    try:
        async with asyncio.timeout(JOB_TIMEOUT_SECONDS), asyncio.TaskGroup() as group:
            a = group.create_task(evaluator.mark("A", request, rubric))
            b = group.create_task(evaluator.mark("B", request, rubric))
        outcomes = (a.result(), b.result())
        if any(outcome.judgment is None for outcome in outcomes):
            failure = "EVALUATOR_FAILED"
    except TimeoutError:
        failure = "WORKER_TIMEOUT"
    except Exception as exc:
        failure = "WORKER_ERROR"
        logger.error("Evaluation %s failed: %s", request.run_id, type(exc).__name__)

    if failure:
        if not await store.finish_job(request.run_id, claim_id, outcomes=outcomes, failure=failure):
            logger.warning("Evaluation %s no longer owns its worker claim.", request.run_id)
        return True

    if job.initial is None:
        if not await store.finish_job(
            request.run_id, claim_id, outcomes=outcomes, failure=None, keep_claim=True,
        ):
            logger.warning("Evaluation %s no longer owns its worker claim.", request.run_id)
            return True
        run = job.summary().model_copy(update={"initial": outcomes, "status": "RUNNING"})
    else:
        run = job.summary()

    try:
        span_ids = {span.span_id for span in request.answer.evidence}
        disputed, reasons = detect_disputes(run, rubric, span_ids)
        policy = policy_for(run)
        if job.revision is not None:
            run = run.model_copy(update={"revision": job.revision, "revision_started": True})
            result = route_moderation(run, policy, disputed, reasons)
        elif job.revision_packets is not None:
            packets = job.revision_packets
            async with asyncio.timeout(JOB_TIMEOUT_SECONDS), asyncio.TaskGroup() as group:
                a = group.create_task(evaluator.mark(
                    "A", request, rubric, own_initial=run.initial[0].judgment, packet=packets[0],
                ))
                b = group.create_task(evaluator.mark(
                    "B", request, rubric, own_initial=run.initial[1].judgment, packet=packets[1],
                ))
            revisions = (a.result(), b.result())
            if not await store.commit_revision_for_claim(request.run_id, claim_id, revisions):
                raise RuntimeError("Revision state could not be committed.")
            run = run.model_copy(update={"revision": revisions, "revision_started": True})
            result = route_moderation(run, policy, disputed, reasons)
        elif (
            not disputed or "UNCERTAINTY" in reasons
            or "INVALID_CITATION" in reasons or "TOTAL_DISAGREEMENT" in reasons
        ):
            result = route_moderation(run, policy, disputed, reasons)
        else:
            packets = build_packets(run)
            if not await store.commit_packets_for_claim(request.run_id, claim_id, packets):
                raise RuntimeError("Packet state could not be committed.")
            async with asyncio.timeout(JOB_TIMEOUT_SECONDS), asyncio.TaskGroup() as group:
                a = group.create_task(evaluator.mark(
                    "A", request, rubric, own_initial=run.initial[0].judgment, packet=packets[0],
                ))
                b = group.create_task(evaluator.mark(
                    "B", request, rubric, own_initial=run.initial[1].judgment, packet=packets[1],
                ))
            revisions = (a.result(), b.result())
            if not await store.commit_revision_for_claim(request.run_id, claim_id, revisions):
                raise RuntimeError("Revision state could not be committed.")
            run = run.model_copy(update={"revision": revisions, "revision_started": True})
            result = route_moderation(run, policy, disputed, reasons)
    except ValueError as exc:
        result = route_moderation(run, policy_for(run), [], ["PACKET_VALIDATION_FAILED"])
        logger.warning("Evaluation %s moderation validation failed: %s", request.run_id, exc)
    except TimeoutError:
        result = route_moderation(run, policy_for(run), [], ["RETRY_EXHAUSTED"])
    except Exception as exc:
        result = route_moderation(run, policy_for(run), [], ["PROCESSING_FAILURE"])
        logger.error("Evaluation %s moderation failed: %s", request.run_id, type(exc).__name__)

    if not await store.finish_moderation(request.run_id, claim_id, "ROUTED", result):
        logger.warning("Evaluation %s no longer owns its worker claim.", request.run_id)
    return True


async def run_worker() -> None:
    async with httpx.AsyncClient(timeout=20.0) as database, httpx.AsyncClient(timeout=45.0) as model:
        store = EvaluationRunStore(database)
        evaluator = Evaluator(create_evaluation_provider(model))
        logger.info("Evaluation worker is ready.")
        while True:
            try:
                if await process_next_evaluation(store, evaluator):
                    continue
            except HTTPException as exc:
                logger.warning("Evaluation queue unavailable: %s", exc.detail)
                await asyncio.sleep(10)
                continue
            await asyncio.sleep(2)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        pass
    except (ValueError, HTTPException) as exc:
        logger.error("Cannot start the evaluation worker: %s", exc.detail if isinstance(exc, HTTPException) else exc)
        raise SystemExit(1) from None
