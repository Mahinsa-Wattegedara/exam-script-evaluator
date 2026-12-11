-- Run after 002. Keep teacher supplied source separate from approved rubric versions.
CREATE TABLE IF NOT EXISTS public.module2_marking_scheme_sources (
    assessment_id TEXT NOT NULL,
    teacher_username TEXT NOT NULL,
    source_payload JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (assessment_id, teacher_username)
);

ALTER TABLE public.module2_marking_scheme_sources ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.module2_marking_scheme_sources FROM anon, authenticated;
GRANT ALL ON public.module2_marking_scheme_sources TO service_role;
