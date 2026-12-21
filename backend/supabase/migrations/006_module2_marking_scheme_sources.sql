-- Run after 002. Keep teacher supplied source separate from approved rubric versions.
BEGIN;

CREATE TABLE IF NOT EXISTS public.module2_marking_scheme_sources (
    assessment_id TEXT NOT NULL,
    teacher_username TEXT NOT NULL,
    source_payload JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (assessment_id, teacher_username)
);

CREATE OR REPLACE FUNCTION public.touch_module2_marking_scheme_sources_updated_at()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = public
AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS module2_marking_scheme_sources_touch_updated_at
    ON public.module2_marking_scheme_sources;
CREATE TRIGGER module2_marking_scheme_sources_touch_updated_at
    BEFORE UPDATE ON public.module2_marking_scheme_sources
    FOR EACH ROW
    EXECUTE FUNCTION public.touch_module2_marking_scheme_sources_updated_at();

ALTER TABLE public.module2_marking_scheme_sources ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.module2_marking_scheme_sources FROM PUBLIC, anon, authenticated;
GRANT ALL ON public.module2_marking_scheme_sources TO service_role;

NOTIFY pgrst, 'reload schema';
COMMIT;
