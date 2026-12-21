-- Requires 007. Initial judgments are produced by one durable queue worker.
BEGIN;

ALTER TABLE public.module2_evaluation_runs
    ADD COLUMN queue_status TEXT,
    ADD COLUMN queue_failure TEXT,
    ADD COLUMN claim_id UUID,
    ADD COLUMN claim_expires_at TIMESTAMPTZ;

-- Preserve completed runs. Old abandoned HTTP requests require an explicit regrade.
UPDATE public.module2_evaluation_runs
SET queue_status = CASE
        WHEN initial IS NULL OR initial->0->>'failure_reason' IS NOT NULL
            OR initial->1->>'failure_reason' IS NOT NULL THEN 'FAILED'
        ELSE 'COMPLETED'
    END,
    queue_failure = CASE
        WHEN initial IS NULL THEN 'WORKER_INTERRUPTED'
        WHEN initial->0->>'failure_reason' IS NOT NULL OR initial->1->>'failure_reason' IS NOT NULL
            THEN 'EVALUATOR_FAILED'
    END;

ALTER TABLE public.module2_evaluation_runs
    ALTER COLUMN queue_status SET NOT NULL,
    ALTER COLUMN queue_status SET DEFAULT 'QUEUED',
    ADD CONSTRAINT evaluation_queue_status CHECK (queue_status IN ('QUEUED', 'RUNNING', 'COMPLETED', 'FAILED')),
    ADD CONSTRAINT evaluation_queue_failure CHECK (
        (queue_status = 'FAILED') = (queue_failure IS NOT NULL)
        AND (queue_failure IS NULL OR queue_failure IN (
            'EVALUATOR_FAILED', 'WORKER_INTERRUPTED', 'WORKER_ERROR', 'WORKER_TIMEOUT'
        ))
    ),
    ADD CONSTRAINT evaluation_queue_claim CHECK (
        (queue_status = 'RUNNING' AND claim_id IS NOT NULL AND claim_expires_at IS NOT NULL)
        OR (queue_status <> 'RUNNING' AND claim_id IS NULL AND claim_expires_at IS NULL)
    ),
    ADD CONSTRAINT evaluation_queue_judgments CHECK (
        (queue_status IN ('QUEUED', 'RUNNING') AND initial IS NULL)
        OR (queue_status = 'COMPLETED' AND initial IS NOT NULL)
        OR queue_status = 'FAILED'
    );

CREATE INDEX module2_evaluation_queue_pending
    ON public.module2_evaluation_runs (created_at, run_id) WHERE queue_status = 'QUEUED';
CREATE UNIQUE INDEX module2_evaluation_queue_one_running
    ON public.module2_evaluation_runs (queue_status) WHERE queue_status = 'RUNNING';

CREATE FUNCTION public.claim_module2_evaluation(p_claim_id UUID)
RETURNS SETOF public.module2_evaluation_runs
LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
BEGIN
    PERFORM pg_catalog.pg_advisory_xact_lock(1407782, 8);

    UPDATE public.module2_evaluation_runs
    SET queue_status = 'FAILED', queue_failure = 'WORKER_INTERRUPTED',
        claim_id = NULL, claim_expires_at = NULL
    WHERE queue_status = 'RUNNING' AND claim_expires_at <= pg_catalog.clock_timestamp();

    IF EXISTS (SELECT 1 FROM public.module2_evaluation_runs WHERE queue_status = 'RUNNING') THEN
        RETURN;
    END IF;

    RETURN QUERY
    UPDATE public.module2_evaluation_runs
    SET queue_status = 'RUNNING', claim_id = p_claim_id,
        claim_expires_at = pg_catalog.clock_timestamp() + INTERVAL '3 minutes'
    WHERE run_id = (
        SELECT queue.run_id FROM public.module2_evaluation_runs AS queue
        WHERE queue.queue_status = 'QUEUED'
        ORDER BY queue.created_at, queue.run_id
        LIMIT 1
    )
    RETURNING *;
END;
$$;

REVOKE ALL ON FUNCTION public.claim_module2_evaluation(UUID) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.claim_module2_evaluation(UUID) TO service_role;
GRANT UPDATE (queue_status, queue_failure, claim_id, claim_expires_at)
    ON public.module2_evaluation_runs TO service_role;

COMMIT;
