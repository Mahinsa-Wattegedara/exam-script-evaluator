-- Requires the approved rubric schema from 002. Initial and revised pairs are
-- committed together so downstream consumers cannot compare partial rounds.
BEGIN;

CREATE TABLE IF NOT EXISTS public.module2_evaluation_runs (
    run_id UUID PRIMARY KEY,
    assessment_id TEXT NOT NULL REFERENCES public.assessments(assessment_id) ON DELETE CASCADE,
    rubric_id TEXT NOT NULL REFERENCES public.rubrics(rubric_id),
    teacher_username TEXT NOT NULL,
    request_snapshot JSONB NOT NULL,
    rubric_snapshot JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    initial JSONB,
    revision_packets JSONB,
    revision JSONB,
    CHECK (initial IS NULL OR (jsonb_typeof(initial) = 'array' AND jsonb_array_length(initial) = 2)),
    CHECK (revision_packets IS NULL OR initial IS NOT NULL),
    CHECK (revision IS NULL OR (revision_packets IS NOT NULL
        AND jsonb_typeof(revision) = 'array' AND jsonb_array_length(revision) = 2))
);

CREATE INDEX IF NOT EXISTS module2_evaluation_runs_assessment
    ON public.module2_evaluation_runs (assessment_id);

CREATE OR REPLACE FUNCTION public.protect_module2_evaluation_history()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF (OLD.initial IS NOT NULL AND NEW.initial IS DISTINCT FROM OLD.initial)
       OR (OLD.revision_packets IS NOT NULL AND NEW.revision_packets IS DISTINCT FROM OLD.revision_packets)
       OR (OLD.revision IS NOT NULL AND NEW.revision IS DISTINCT FROM OLD.revision) THEN
        RAISE EXCEPTION 'Committed evaluation history cannot be changed';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS protect_module2_evaluation_history ON public.module2_evaluation_runs;
CREATE TRIGGER protect_module2_evaluation_history
    BEFORE UPDATE ON public.module2_evaluation_runs
    FOR EACH ROW EXECUTE FUNCTION public.protect_module2_evaluation_history();

ALTER TABLE public.module2_evaluation_runs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.module2_evaluation_runs FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT, INSERT ON public.module2_evaluation_runs TO service_role;
GRANT UPDATE (initial, revision_packets, revision) ON public.module2_evaluation_runs TO service_role;

COMMIT;
