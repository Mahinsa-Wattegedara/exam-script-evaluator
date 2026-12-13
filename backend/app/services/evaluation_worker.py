"""Run the initial evaluation queue with python -m app.services.evaluation_worker."""

import asyncio
import logging
from uuid import uuid4

import httpx
from fastapi import HTTPException

from app.services.evaluation_providers import create_evaluation_provider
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

    if not await store.finish_job(request.run_id, claim_id, outcomes=outcomes, failure=failure):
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
