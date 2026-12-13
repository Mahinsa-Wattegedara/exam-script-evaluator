"""
Exam Script Evaluator — FastAPI 0.162 Backend Monolith (Module 1 Service).
Aligned with SRS Section 4.3 & 4.4 (ExternalInterfaces.docx):
- Python 3.12+
- FastAPI 0.162.0
- Pydantic v2 (extra="forbid")
- LangGraph 1.2.24 / SDK 0.4.14
"""
import os
from pathlib import Path
from uuid import UUID
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from app.schemas.auth import (
    AuthResponseSchema,
    ForgotPasswordRequestSchema,
    ForgotPasswordResponseSchema,
    LoginRequestSchema,
    RegisterRequestSchema,
    ResetPasswordRequestSchema,
    ResetPasswordResponseSchema,
    SessionVerifyRequestSchema,
    SessionVerifyResponseSchema,
)
from app.schemas.agent_demo import AgentDemoRequest, AgentDemoResponse
from app.schemas.module1 import (
    AnswerReadySchema,
    StructuredOcrRequest,
    StructuredOcrResponse,
)
from app.schemas.module2 import RubricDraftRequest, RubricDraftResponse, RubricSourcePreview
from app.services.rubric_agent import create_rubric_draft, preview_rubric_scan
from app.services.marking_scheme_source import save_marking_scheme_source
from app.services.rubric_review import RubricReviewCheck, RubricReviewStatus, review_configured, review_progress, start_review
from app.services.rubric_validation import RubricImportError
from app.services.agent_demo import simulate_agent_evaluation
from app.services.supabase_auth import (
    authenticate_with_supabase,
    complete_password_reset,
    delete_teacher_in_supabase,
    list_teachers_in_supabase,
    provision_teacher_in_supabase,
    register_user_in_supabase,
    request_password_reset,
    validate_session_token,
    verify_assessment_ownership_if_exists,
)
from app.routes.approved_rubrics import Repository, Teacher, require_teacher, router as approved_rubrics_router
from app.routes.evaluations import router as evaluations_router
from app.routes.script_storage import require_admin, router as script_storage_router

# Load environment variables from backend/.env or frontend/.env without overriding process env vars
backend_env = Path(__file__).resolve().parent.parent / ".env"
frontend_env = Path(__file__).resolve().parent.parent.parent / "frontend" / ".env"
if backend_env.exists():
    load_dotenv(backend_env, override=False)
elif frontend_env.exists():
    load_dotenv(frontend_env, override=False)

app = FastAPI(
    title="Exam Script Evaluator API",
    version="1.0.0",
    description="Module 1 (Script Intake and Answer Evidence) FastAPI 0.162 Service",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["*"],
)
app.include_router(approved_rubrics_router)
app.include_router(evaluations_router)
app.include_router(script_storage_router)


@app.post("/api/v1/module2/rubric/draft-from-script", response_model=RubricDraftResponse | RubricSourcePreview)
async def draft_rubric_from_script(payload: RubricDraftRequest, owner: Teacher) -> RubricDraftResponse | RubricSourcePreview | JSONResponse:
    if not payload.pages and not payload.text.strip():
        raise HTTPException(status_code=422, detail="Upload PDF pages or provide document text.")
    use_review = review_configured()
    if use_review and not payload.assessmentId:
        raise HTTPException(422, "An assessment ID is required for rubric review.")
    if payload.assessmentId:
        await verify_assessment_ownership_if_exists(payload.assessmentId, owner.username)
        payload = await save_marking_scheme_source(payload, owner.username)
    else:
        raise HTTPException(422, "An assessment ID is required to save the marking scheme.")
    try:
        if payload.previewOnly:
            return RubricSourcePreview(transcript=await preview_rubric_scan(payload))
        draft = await create_rubric_draft(payload)
        if use_review and payload.assessmentId:
            draft.reviewId = await start_review(owner.username, payload.assessmentId, [q.number.lower() for q in draft.questions])
        return draft
    except HTTPException:
        raise
    except RubricImportError as exc:
        content = {"detail": str(exc)}
        if payload.pages and exc.transcript is not None:
            content["transcript"] = exc.transcript
        return JSONResponse(status_code=422, content=content)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Rubric draft generation failed: {type(exc).__name__}") from exc


@app.post("/api/v1/module2/rubric/reviews/{review_id}/check", response_model=RubricReviewStatus)
async def check_rubric_review(
    review_id: UUID, teacher: Teacher, repo: Repository, payload: RubricReviewCheck | None = None
) -> RubricReviewStatus:
    return await review_progress(str(review_id), teacher.username, repo, payload.removeQuestionId if payload else None)


@app.get("/health")
async def health_check() -> dict[str, str]:
    return {
        "status": "ok",
        "service": "exam-script-evaluator-backend",
        "fastapi_version": "0.162.0",
        "module": "Module 1 - Script Intake and Answer Evidence",
    }


@app.post("/api/v1/module1/contract/validate", dependencies=[Depends(require_teacher)])
async def validate_answer_ready_contract(payload: AnswerReadySchema) -> dict[str, object]:
    if payload.approval_status != "APPROVED":
        raise HTTPException(
            status_code=422,
            detail="Module 2 boundary rejected AnswerReady: approval_status must be 'APPROVED'.",
        )
    if payload.routing_status != "READY_FOR_AI":
        raise HTTPException(
            status_code=422,
            detail="Module 2 boundary rejected AnswerReady: routing_status must be 'READY_FOR_AI'.",
        )
    if (
        not payload.delimited_text
        or not payload.delimited_text.startswith("<student_answer_transcript>")
        or not payload.delimited_text.endswith("</student_answer_transcript>")
    ):
        raise HTTPException(
            status_code=422,
            detail="NFR-04 guardrail violation: delimited_text must be wrapped in <student_answer_transcript> XML delimiters.",
        )
    inner = payload.delimited_text.removeprefix("<student_answer_transcript>").removesuffix("</student_answer_transcript>")
    if "<student_answer_transcript>" in inner or "</student_answer_transcript>" in inner:
        raise HTTPException(
            status_code=422,
            detail="OWASP ASI01 guardrail violation: unescaped delimiter tag found inside student_answer_transcript.",
        )
    return {
        "ok": True,
        "contract": payload.contract,
        "schema_version": payload.schema_version,
        "pseudonymous_script_code": payload.pseudonymous_script_code,
        "question_id": payload.question_id,
        "transcript_version": payload.transcript_version,
        "span_count": len(payload.evidence),
        "validated": payload.model_dump(),
    }


@app.post(
    "/api/v1/admin/agent-demo/simulations",
    response_model=AgentDemoResponse,
    dependencies=[Depends(require_admin)],
)
async def run_agent_demo(payload: AgentDemoRequest) -> AgentDemoResponse:
    return simulate_agent_evaluation(payload)


@app.post(
    "/api/v1/module1/ocr/structured",
    response_model=StructuredOcrResponse,
    dependencies=[Depends(require_teacher)],
)
async def extract_structured_endpoint(payload: StructuredOcrRequest) -> StructuredOcrResponse:
    from app.services.ocr_providers import resolve_default_ocr_model_name
    from app.services.structured_extractor import (
        extract_structured_from_pages,
        extract_structured_from_regions,
    )

    try:
        if payload.pages:
            model_used, results = await extract_structured_from_pages(payload.pages)
        elif payload.regions:
            model_used, results = await extract_structured_from_regions(payload.regions)
        else:
            return StructuredOcrResponse(
                ok=False,
                model=resolve_default_ocr_model_name(),
                results=[],
                error="Either pages or regions must be provided.",
            )
        return StructuredOcrResponse(
            ok=True,
            model=model_used,
            results=results,
        )
    except Exception as exc:
        return StructuredOcrResponse(
            ok=False,
            model=resolve_default_ocr_model_name(),
            results=[],
            error=str(exc),
        )


@app.post("/api/v1/auth/login", response_model=AuthResponseSchema)
async def login_endpoint(payload: LoginRequestSchema) -> JSONResponse:
    ok, user, token, error = await authenticate_with_supabase(
        payload.username, payload.password, payload.role
    )
    if not ok or not user or not token:
        body = AuthResponseSchema(ok=False, error=error or "Invalid username or password.")
        return JSONResponse(status_code=401, content=body.model_dump())
    body = AuthResponseSchema(ok=True, user=user, token=token)
    return JSONResponse(status_code=200, content=body.model_dump())


@app.post("/api/v1/auth/register", response_model=AuthResponseSchema)
async def register_endpoint(payload: RegisterRequestSchema) -> JSONResponse:
    if payload.role in ("ADMIN", "TEACHER"):
        label = "Administrator" if payload.role == "ADMIN" else "Teacher"
        body = AuthResponseSchema(
            ok=False,
            error=f"{label} accounts cannot be self-registered. Contact a system administrator.",
        )
        return JSONResponse(status_code=403, content=body.model_dump())
    ok, user, token, error = await register_user_in_supabase(payload)
    if not ok or not user or not token:
        body = AuthResponseSchema(ok=False, error=error or "Could not create user.")
        return JSONResponse(status_code=400, content=body.model_dump())
    body = AuthResponseSchema(ok=True, user=user, token=token)
    return JSONResponse(status_code=200, content=body.model_dump())


@app.get("/api/v1/admin/teachers", dependencies=[Depends(require_admin)])
async def admin_list_teachers_endpoint() -> JSONResponse:
    ok, teachers, error = await list_teachers_in_supabase()
    if not ok:
        return JSONResponse(status_code=503, content={"ok": False, "error": error or "Could not load teachers."})
    return JSONResponse(status_code=200, content={"ok": True, "teachers": teachers})


@app.post("/api/v1/admin/teachers", dependencies=[Depends(require_admin)])
async def admin_create_teacher_endpoint(payload: RegisterRequestSchema) -> JSONResponse:
    ok, user, error = await provision_teacher_in_supabase(payload)
    if not ok or not user:
        return JSONResponse(status_code=400, content={"ok": False, "error": error or "Could not create teacher."})
    return JSONResponse(status_code=200, content={"ok": True, "user": user.model_dump()})


@app.delete("/api/v1/admin/teachers/{username}", dependencies=[Depends(require_admin)])
async def admin_delete_teacher_endpoint(username: str) -> JSONResponse:
    ok, error = await delete_teacher_in_supabase(username)
    if not ok:
        status_code = 404 if error == "Teacher account not found." else 400
        return JSONResponse(status_code=status_code, content={"ok": False, "error": error or "Could not remove teacher."})
    return JSONResponse(status_code=200, content={"ok": True, "deleted": username.strip()})


@app.post("/api/v1/auth/session", response_model=SessionVerifyResponseSchema)
async def verify_session_endpoint(payload: SessionVerifyRequestSchema) -> SessionVerifyResponseSchema:
    ok, user, _, _ = await validate_session_token(payload.token)
    if not ok or not user:
        return SessionVerifyResponseSchema(authenticated=False, user=None)
    return SessionVerifyResponseSchema(authenticated=True, user=user)


@app.post("/api/v1/auth/forgot-password", response_model=ForgotPasswordResponseSchema)
async def forgot_password_endpoint(payload: ForgotPasswordRequestSchema) -> JSONResponse:
    ok, message, error = await request_password_reset(payload.identifier, payload.origin)
    if not ok:
        body = ForgotPasswordResponseSchema(ok=False, error=error or "Could not process password reset request.")
        return JSONResponse(status_code=400, content=body.model_dump())
    body = ForgotPasswordResponseSchema(ok=True, message=message)
    return JSONResponse(status_code=200, content=body.model_dump())


@app.post("/api/v1/auth/reset-password", response_model=ResetPasswordResponseSchema)
async def reset_password_endpoint(payload: ResetPasswordRequestSchema) -> JSONResponse:
    ok, message, error = await complete_password_reset(payload.token, payload.newPassword)
    if not ok:
        body = ResetPasswordResponseSchema(ok=False, error=error or "Could not reset password.")
        return JSONResponse(status_code=400, content=body.model_dump())
    body = ResetPasswordResponseSchema(ok=True, message=message)
    return JSONResponse(status_code=200, content=body.model_dump())

