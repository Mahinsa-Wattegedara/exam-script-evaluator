-- Apply after 002_module2_approved_rubrics.sql.
-- The registry is backend-only and may contain only separately approved synthetic snapshots.
BEGIN;

CREATE TABLE IF NOT EXISTS public.module4_synthetic_feedback_catalogue (
    scenario_id TEXT PRIMARY KEY CHECK (scenario_id ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
    active_revision INTEGER NOT NULL CHECK (active_revision > 0),
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    access_scope_ref TEXT NOT NULL CHECK (access_scope_ref ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
    allowed_teacher_username TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.module4_synthetic_feedback_enrollments (
    scenario_id TEXT NOT NULL REFERENCES public.module4_synthetic_feedback_catalogue(scenario_id),
    revision INTEGER NOT NULL CHECK (revision > 0),
    assessment_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    answer_id TEXT NOT NULL,
    script_code TEXT NOT NULL,
    rubric_id TEXT NOT NULL,
    rubric_version INTEGER NOT NULL CHECK (rubric_version > 0),
    transcript_version INTEGER NOT NULL CHECK (transcript_version > 0),
    provenance_ref TEXT NOT NULL CHECK (provenance_ref ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
    approval_ref TEXT NOT NULL CHECK (approval_ref ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
    access_scope_ref TEXT NOT NULL CHECK (access_scope_ref ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
    snapshot JSONB NOT NULL CHECK (jsonb_typeof(snapshot) = 'object'),
    enrollment_digest TEXT NOT NULL CHECK (enrollment_digest ~ '^[a-f0-9]{64}$'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (scenario_id, revision)
);

CREATE INDEX IF NOT EXISTS module4_synthetic_feedback_source_lookup
    ON public.module4_synthetic_feedback_enrollments
       (assessment_id, question_id, answer_id, rubric_id, rubric_version, transcript_version);

CREATE OR REPLACE FUNCTION public.prevent_module4_synthetic_enrollment_mutation()
RETURNS trigger LANGUAGE plpgsql SET search_path = public AS $$
BEGIN
    RAISE SQLSTATE 'PT409' USING MESSAGE = 'Synthetic feedback enrollments are immutable';
END;
$$;

DROP TRIGGER IF EXISTS module4_synthetic_enrollment_immutable
    ON public.module4_synthetic_feedback_enrollments;
CREATE TRIGGER module4_synthetic_enrollment_immutable
    BEFORE UPDATE OR DELETE ON public.module4_synthetic_feedback_enrollments
    FOR EACH ROW EXECUTE FUNCTION public.prevent_module4_synthetic_enrollment_mutation();
REVOKE ALL ON FUNCTION public.prevent_module4_synthetic_enrollment_mutation()
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.prevent_module4_synthetic_enrollment_mutation()
    TO service_role;

ALTER TABLE public.module4_synthetic_feedback_catalogue ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.module4_synthetic_feedback_enrollments ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.module4_synthetic_feedback_catalogue,
              public.module4_synthetic_feedback_enrollments
    FROM PUBLIC, anon, authenticated;
GRANT ALL ON public.module4_synthetic_feedback_catalogue,
            public.module4_synthetic_feedback_enrollments
    TO service_role;

NOTIFY pgrst, 'reload schema';
COMMIT;
