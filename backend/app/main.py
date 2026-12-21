"""
Exam Script Evaluator — FastAPI 0.162 Backend Monolith (Module 1 Service).
Aligned with SRS Section 4.3 & 4.4 (ExternalInterfaces.docx):
- Python 3.12+
- FastAPI 0.162.0
- Pydantic v2 (extra="forbid")
- LangGraph 1.2.24 / SDK 0.4.14
"""
import asyncio
import json
import logging
import os
from pathlib import Path
from uuid import UUID, uuid4
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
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
from app.schemas.agent_demo import (
    AgentDemoCompletedEvent,
    AgentDemoErrorEvent,
    AgentDemoMessageEvent,
    AgentDemoRequest,
    AgentDemoStartedEvent,
    FipaAclMessage,
)
from app.schemas.module1 import (
    AnswerReadySchema,
    StructuredOcrRequest,
    StructuredOcrResponse,
)
from app.schemas.module2 import RubricDraftRequest, RubricDraftResponse, RubricSourcePreview
from app.services.auth.crypto_service import verify_session_jwt
from app.services.agents.agent_demo import (
    AgentDemoConfigurationError,
    build_simulation_result,
    run_acl_exchange,
)
from app.services.agents.agent_demo_store import AgentDemoStore, SupabaseStorageError
from app.services.rubric.rubric_agent import create_rubric_draft, preview_rubric_scan
from app.services.rubric.marking_scheme_source import save_marking_scheme_source
from app.services.rubric.rubric_review import RubricReviewCheck, RubricReviewStatus, review_configured, review_progress, start_review
from app.services.rubric.rubric_validation import RubricImportError
from app.services.auth.supabase_auth import (
    authenticate_with_supabase,
    complete_password_reset,
    delete_teacher_in_supabase,
    list_teachers_in_supabase,
    provision_teacher_in_supabase,
    register_user_in_supabase,
    request_password_reset,
    validate_session_token,
    verify_active_session_user,
    verify_assessment_ownership_if_exists,
)
from app.routes.approved_rubrics import Repository, Teacher, require_teacher, router as approved_rubrics_router
from app.routes.evaluations import router as evaluations_router
from app.routes.script_storage import require_admin, router as script_storage_router
from app.routes.feedback import router as feedback_router

# Load environment variables from backend/.env or frontend/.env without overriding process env vars
backend_env = Path(__file__).resolve().parent.parent / ".env"
frontend_env = Path(__file__).resolve().parent.parent.parent / "frontend" / ".env"
if backend_env.exists():
    load_dotenv(backend_env, override=False)
elif frontend_env.exists():
    load_dotenv(frontend_env, override=False)

logger = logging.getLogger(__name__)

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
app.include_router(feedback_router)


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
)
async def run_agent_demo(
    payload: AgentDemoRequest,
    authorization: str | None = Header(default=None),
) -> StreamingResponse:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="A valid Admin session is required.")
    jwt_user = verify_session_jwt(authorization.removeprefix("Bearer ").strip())
    if not jwt_user:
        raise HTTPException(status_code=401, detail="The Admin session is invalid or expired.")
    active, user, status_code, error = await verify_active_session_user(jwt_user)
    if not active or not user:
        raise HTTPException(status_code=status_code, detail=error or "The Admin session is invalid or expired.")
    if user.role != "ADMIN":
        raise HTTPException(status_code=403, detail="Only administrators can run this demo.")

    run_id = str(uuid4())
    agents, summary = build_simulation_result(payload)
    try:
        store = AgentDemoStore()
        await store.create_run(
            run_id,
            payload.scenario_id,
            payload.ablation_mode,
            user.username,
        )
    except SupabaseStorageError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error

    async def event_stream():
        message_queue: asyncio.Queue[AgentDemoMessageEvent] = asyncio.Queue()

        async def publish_message(message: FipaAclMessage, sequence: int) -> None:
            await message_queue.put(
                AgentDemoMessageEvent(run_id=run_id, sequence=sequence, message=message)
            )

        exchange_task: asyncio.Task[None] | None = None
        run_persisted_complete = False
        try:
            event = AgentDemoStartedEvent(
                run_id=run_id,
                scenario_id=payload.scenario_id,
                ablation_mode=payload.ablation_mode,
            )
            yield f"event: started\ndata: {json.dumps(event.model_dump(mode='json'))}\n\n"

            exchange_task = asyncio.create_task(
                run_acl_exchange(
                    payload,
                    run_id,
                    agents,
                    store,
                    publish_message,
                )
            )
            while not exchange_task.done() or not message_queue.empty():
                if message_queue.empty():
                    queued_message = asyncio.create_task(message_queue.get())
                    done, _ = await asyncio.wait(
                        (queued_message, exchange_task),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if queued_message not in done:
                        queued_message.cancel()
                        await asyncio.gather(queued_message, return_exceptions=True)
                        break
                    message_event = queued_message.result()
                else:
                    message_event = message_queue.get_nowait()
                yield f"event: message\ndata: {json.dumps(message_event.model_dump(mode='json'))}\n\n"

            await exchange_task
            await store.complete_run(run_id, agents, summary)
            run_persisted_complete = True
            completed = AgentDemoCompletedEvent(
                run_id=run_id,
                scenario_id=payload.scenario_id,
                ablation_mode=payload.ablation_mode,
                agents=agents,
                summary=summary,
            )
            yield f"event: completed\ndata: {json.dumps(completed.model_dump(mode='json'))}\n\n"
        except asyncio.CancelledError:
            if not run_persisted_complete:
                if exchange_task and not exchange_task.done():
                    exchange_task.cancel()
                    await asyncio.gather(exchange_task, return_exceptions=True)
                try:
                    await store.fail_run(run_id, "The client disconnected before the run completed.")
                except SupabaseStorageError:
                    logger.exception(
                        "Could not mark disconnected agent demo run %s as failed",
                        run_id,
                    )
            raise
        except Exception as error:
            logger.exception("Agent demo run %s failed", run_id)
            detail = (
                str(error)
                if isinstance(error, (SupabaseStorageError, AgentDemoConfigurationError))
                else "The SPADE ACL exchange failed. Check XMPP configuration and backend logs."
            )
            try:
                await store.fail_run(run_id, detail)
            except SupabaseStorageError as store_error:
                detail = f"{detail} Run status could not be updated in Supabase: {store_error}"
            failed = AgentDemoErrorEvent(run_id=run_id, error=detail)
            yield f"event: error\ndata: {json.dumps(failed.model_dump(mode='json'))}\n\n"
        finally:
            if exchange_task and not exchange_task.done():
                exchange_task.cancel()
                await asyncio.gather(exchange_task, return_exceptions=True)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@app.post(
    "/api/v1/module1/ocr/structured",
    response_model=StructuredOcrResponse,
    dependencies=[Depends(require_teacher)],
)
async def extract_structured_endpoint(payload: StructuredOcrRequest) -> StructuredOcrResponse:
    from app.services.ocr.providers import resolve_default_ocr_model_name
    from app.services.ocr.structured_extractor import (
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
