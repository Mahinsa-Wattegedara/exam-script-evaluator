-- ==============================================================================
-- 005 · Module 3 multi-agent evaluation demo & FIPA-ACL message log
-- ------------------------------------------------------------------------------
-- * Stores deterministic/simulated Module 3 agent evaluation runs and their
--   peer-exchange / revision FIPA-ACL message envelopes.
-- * Locked down to backend service_role only (Admin-triggered via FastAPI).
-- Safe to re-run.
-- ==============================================================================
BEGIN;

CREATE TABLE IF NOT EXISTS public.agent_demo_runs (
    run_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    scenario_id TEXT NOT NULL CHECK (
        scenario_id IN (
            'agreement_clean',
            'equal_total_dispute',
            'threshold_exceeded',
            'post_revision_deadlock'
        )
    ),
    ablation_mode TEXT NOT NULL CHECK (
        ablation_mode IN ('no_exchange', 'score_exchange', 'evidence_exchange')
    ),
    requested_by TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'RUNNING' CHECK (
        status IN ('RUNNING', 'COMPLETED', 'FAILED')
    ),
    final_routing TEXT CHECK (
        final_routing IS NULL OR final_routing IN ('ACCEPTED_PROVISIONAL', 'REFER_TO_TEACHER')
    ),
    reason_codes JSONB,
    agent_results JSONB,
    token_totals JSONB,
    cost_usd NUMERIC(10, 4) CHECK (cost_usd IS NULL OR cost_usd >= 0),
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS public.agent_demo_messages (
    message_id TEXT PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES public.agent_demo_runs(run_id) ON DELETE CASCADE,
    sequence INTEGER NOT NULL CHECK (sequence > 0),
    workflow_stage TEXT NOT NULL CHECK (workflow_stage IN ('PEER_EXCHANGE', 'REVISION')),
    performative TEXT NOT NULL,
    sender TEXT NOT NULL,
    receiver TEXT NOT NULL,
    sender_role TEXT NOT NULL CHECK (sender_role IN ('EVALUATOR_A', 'EVALUATOR_B')),
    receiver_role TEXT NOT NULL CHECK (receiver_role IN ('EVALUATOR_A', 'EVALUATOR_B')),
    content JSONB NOT NULL,
    language TEXT NOT NULL,
    ontology TEXT NOT NULL,
    protocol TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    reply_with TEXT NOT NULL,
    in_reply_to TEXT,
    reply_by TIMESTAMPTZ,
    timestamp_utc TIMESTAMPTZ NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    acl_envelope JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (run_id, sequence)
);

CREATE INDEX IF NOT EXISTS agent_demo_runs_created_idx
    ON public.agent_demo_runs (created_at DESC);

CREATE INDEX IF NOT EXISTS agent_demo_messages_run_order
    ON public.agent_demo_messages (run_id, sequence);

CREATE INDEX IF NOT EXISTS agent_demo_messages_conversation
    ON public.agent_demo_messages (conversation_id);

ALTER TABLE public.agent_demo_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.agent_demo_messages ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.agent_demo_runs FROM PUBLIC, anon, authenticated;
REVOKE ALL ON public.agent_demo_messages FROM PUBLIC, anon, authenticated;
GRANT ALL ON public.agent_demo_runs TO service_role;
GRANT ALL ON public.agent_demo_messages TO service_role;

NOTIFY pgrst, 'reload schema';
COMMIT;
