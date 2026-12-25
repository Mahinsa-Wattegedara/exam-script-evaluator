-- Module 4: link a registered student to a script that already exists.
-- Only the backend may pass verified UUIDs and the encrypted university ID.
BEGIN;

-- The baseline grants authenticated users SELECT on all public tables.
-- Keep the identity link private even if a permissive RLS policy exists.
DROP POLICY IF EXISTS teacher_identity_map ON public.student_identity_map;
REVOKE ALL ON TABLE public.student_identity_map FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT ON TABLE public.student_identity_map TO service_role;

-- 1. One request maps one script. Successful calls return one result row.
CREATE OR REPLACE FUNCTION public.create_or_reuse_identity_mapping(
    p_assessment_id TEXT,
    p_script_id TEXT,
    p_teacher_id UUID,
    p_student_id UUID,
    p_encrypted_real_student_id TEXT
)
RETURNS TABLE (status TEXT, script_id TEXT, pseudonym_code TEXT, reason TEXT)
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $mapping$
DECLARE
    v_code TEXT;
    v_script_student UUID;
BEGIN
    -- 2. Read and lock the authorized records for this transaction.
    -- Missing and out-of-scope resources deliberately share a single response.
    SELECT s.pseudonym_code, s.student_id INTO v_code, v_script_student
    FROM public.scripts AS s
    JOIN public.assessments AS a ON a.assessment_id = s.assessment_id
    JOIN public.app_users AS teacher ON teacher.user_id = a.teacher_id
    WHERE a.assessment_id = p_assessment_id AND a.teacher_id = p_teacher_id
      AND teacher.role = 'TEACHER' AND teacher.is_active
      AND s.script_id = p_script_id AND s.uploaded_by = p_teacher_id
    FOR SHARE OF a, teacher, s;

    IF NOT FOUND THEN
        RAISE SQLSTATE 'PT404' USING MESSAGE = 'Script unavailable in the authorized assessment.';
    END IF;

    PERFORM 1
    FROM public.students AS st
    JOIN public.app_users AS account ON account.user_id = st.student_id
    WHERE st.student_id = p_student_id AND account.role = 'STUDENT' AND account.is_active
    FOR SHARE OF st, account;

    IF NOT FOUND THEN
        RETURN QUERY SELECT 'UNREGISTERED'::TEXT, NULL::TEXT, NULL::TEXT, 'STUDENT_NOT_REGISTERED'::TEXT;
        RETURN;
    END IF;

    -- Match ResourceId and the existing AES-GCM envelope for a seven-byte ID.
    -- FastAPI is responsible for encryption. This checks only the wire format.
    IF p_script_id !~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$'
       OR v_code !~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$'
       OR p_encrypted_real_student_id IS NULL
       OR p_encrypted_real_student_id !~ '^[0-9a-f]{24}:[0-9a-f]{32}:[0-9a-f]{14}$' THEN
        RETURN QUERY SELECT 'TECHNICAL_FAILURE'::TEXT, NULL::TEXT, NULL::TEXT, 'MAPPING_UNAVAILABLE'::TEXT;
        RETURN;
    END IF;

    -- The map stores a code, not a script_id. Never guess between two scripts.
    IF (v_script_student IS NOT NULL AND v_script_student <> p_student_id)
       OR EXISTS (
           SELECT 1 FROM public.scripts AS other
           WHERE other.assessment_id = p_assessment_id
             AND other.pseudonym_code = v_code AND other.script_id <> p_script_id
       ) THEN
        RETURN QUERY SELECT 'CONFLICT'::TEXT, NULL::TEXT, NULL::TEXT, 'MAPPING_CONFLICT'::TEXT;
        RETURN;
    END IF;

    -- 3. Let both unique constraints arbitrate competing inserts.
    -- A retry can have different ciphertext, so never compare or replace it.
    INSERT INTO public.student_identity_map (
        assessment_id, student_id, pseudonym_code, encrypted_real_student_id
    ) VALUES (
        p_assessment_id, p_student_id, v_code, p_encrypted_real_student_id
    )
    ON CONFLICT DO NOTHING;

    IF FOUND THEN
        RETURN QUERY SELECT 'CREATED'::TEXT, p_script_id, v_code, NULL::TEXT;
    ELSIF EXISTS (
        SELECT 1 FROM public.student_identity_map AS m
        WHERE m.assessment_id = p_assessment_id
          AND m.student_id = p_student_id AND m.pseudonym_code = v_code
    ) THEN
        RETURN QUERY SELECT 'REUSED'::TEXT, p_script_id, v_code, NULL::TEXT;
    ELSE
        RETURN QUERY SELECT 'CONFLICT'::TEXT, NULL::TEXT, NULL::TEXT, 'MAPPING_CONFLICT'::TEXT;
    END IF;
END;
$mapping$;

-- 4. Caller-supplied UUIDs are trusted only from the authenticated backend.
REVOKE EXECUTE ON FUNCTION public.create_or_reuse_identity_mapping(TEXT, TEXT, UUID, UUID, TEXT)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.create_or_reuse_identity_mapping(TEXT, TEXT, UUID, UUID, TEXT)
    TO service_role;

NOTIFY pgrst, 'reload schema';
COMMIT;
