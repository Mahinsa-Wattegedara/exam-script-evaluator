-- Requires 007 and 008. Adds durable moderator state and append-only protocol history.
BEGIN;

ALTER TABLE public.module2_evaluation_runs
    ADD COLUMN IF NOT EXISTS moderation_state TEXT NOT NULL DEFAULT 'PENDING',
    ADD COLUMN IF NOT EXISTS moderation_policy JSONB,
    ADD COLUMN IF NOT EXISTS moderation_result JSONB;

ALTER TABLE public.module2_evaluation_runs
    DROP CONSTRAINT IF EXISTS evaluation_moderation_state,
    ADD CONSTRAINT evaluation_moderation_state CHECK (
        moderation_state IN ('PENDING', 'DETECTED', 'PACKETS_COMMITTED',
                             'REVISIONS_COMMITTED', 'ROUTED')
    );

CREATE TABLE IF NOT EXISTS public.module2_moderation_messages (
    message_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id UUID NOT NULL REFERENCES public.module2_evaluation_runs(run_id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    sender TEXT NOT NULL,
    recipient TEXT NOT NULL,
    purpose TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id, idempotency_key)
);

CREATE OR REPLACE FUNCTION public.protect_module2_moderation_messages()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    RAISE EXCEPTION 'Moderation protocol messages are append-only';
END;
$$;

DROP TRIGGER IF EXISTS protect_module2_moderation_messages ON public.module2_moderation_messages;
CREATE TRIGGER protect_module2_moderation_messages
    BEFORE UPDATE OR DELETE ON public.module2_moderation_messages
    FOR EACH ROW EXECUTE FUNCTION public.protect_module2_moderation_messages();

ALTER TABLE public.module2_moderation_messages ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.module2_moderation_messages FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT, INSERT ON public.module2_moderation_messages TO service_role;

CREATE OR REPLACE FUNCTION public.complete_module2_moderation(
    p_run_id UUID,
    p_claim_id UUID,
    p_state TEXT,
    p_result JSONB,
    p_message JSONB
)
RETURNS SETOF public.module2_evaluation_runs
LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE
    updated_run public.module2_evaluation_runs;
BEGIN
    UPDATE public.module2_evaluation_runs
    SET queue_status = 'COMPLETED',
        queue_failure = NULL,
        claim_id = NULL,
        claim_expires_at = NULL,
        moderation_state = p_state,
        moderation_result = p_result
    WHERE run_id = p_run_id
      AND queue_status = 'RUNNING'
      AND claim_id = p_claim_id
      AND claim_expires_at > pg_catalog.clock_timestamp()
    RETURNING * INTO updated_run;

    IF updated_run.run_id IS NULL THEN
        RETURN;
    END IF;

    INSERT INTO public.module2_moderation_messages (
        run_id, stage, sender, recipient, purpose, idempotency_key, payload
    )
    VALUES (
        p_run_id,
        p_message->>'stage',
        p_message->>'sender',
        p_message->>'recipient',
        p_message->>'purpose',
        p_message->>'idempotency_key',
        p_message->'payload'
    )
    ON CONFLICT (run_id, idempotency_key) DO NOTHING;

    RETURN NEXT updated_run;
END;
$$;

REVOKE ALL ON FUNCTION public.complete_module2_moderation(UUID, UUID, TEXT, JSONB, JSONB)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.complete_module2_moderation(UUID, UUID, TEXT, JSONB, JSONB)
    TO service_role;

CREATE OR REPLACE FUNCTION public.advance_module2_moderation(
    p_run_id UUID,
    p_claim_id UUID,
    p_state TEXT,
    p_packets JSONB,
    p_revision JSONB,
    p_message JSONB
)
RETURNS SETOF public.module2_evaluation_runs
LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE
    updated_run public.module2_evaluation_runs;
BEGIN
    UPDATE public.module2_evaluation_runs
    SET revision_packets = COALESCE(p_packets, revision_packets),
        revision = COALESCE(p_revision, revision),
        moderation_state = p_state
    WHERE run_id = p_run_id
      AND queue_status = 'RUNNING'
      AND claim_id = p_claim_id
      AND claim_expires_at > pg_catalog.clock_timestamp()
      AND (p_packets IS NULL OR revision_packets IS NULL)
      AND (p_revision IS NULL OR revision IS NULL)
    RETURNING * INTO updated_run;

    IF updated_run.run_id IS NULL THEN
        RETURN;
    END IF;

    INSERT INTO public.module2_moderation_messages (
        run_id, stage, sender, recipient, purpose, idempotency_key, payload
    )
    VALUES (
        p_run_id,
        p_message->>'stage',
        p_message->>'sender',
        p_message->>'recipient',
        p_message->>'purpose',
        p_message->>'idempotency_key',
        p_message->'payload'
    )
    ON CONFLICT (run_id, idempotency_key) DO NOTHING;

    RETURN NEXT updated_run;
END;
$$;

REVOKE ALL ON FUNCTION public.advance_module2_moderation(
    UUID, UUID, TEXT, JSONB, JSONB, JSONB
) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.advance_module2_moderation(
    UUID, UUID, TEXT, JSONB, JSONB, JSONB
) TO service_role;

CREATE OR REPLACE FUNCTION public.claim_module2_evaluation(p_claim_id UUID)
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
    SET queue_status = 'RUNNING', queue_failure = NULL,
        claim_id = p_claim_id,
        claim_expires_at = pg_catalog.clock_timestamp() + INTERVAL '3 minutes'
    WHERE run_id = (
        SELECT queue.run_id FROM public.module2_evaluation_runs AS queue
        WHERE queue.queue_status IN ('QUEUED', 'COMPLETED')
          AND queue.moderation_state <> 'ROUTED'
        ORDER BY queue.created_at, queue.run_id
        LIMIT 1
    )
    RETURNING *;
END;
$$;

REVOKE ALL ON FUNCTION public.claim_module2_evaluation(UUID) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.claim_module2_evaluation(UUID) TO service_role;
GRANT UPDATE (moderation_state, moderation_policy, moderation_result)
    ON public.module2_evaluation_runs TO service_role;

COMMIT;
