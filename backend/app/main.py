"""
Exam Script Evaluator — FastAPI 0.162 Backend Monolith (Module 1 Service).
Aligned with SRS Section 4.3 & 4.4 (ExternalInterfaces.docx):
- Python 3.12+
- FastAPI 0.162.0
- Pydantic v2 (extra="forbid")
- LangGraph 1.2.0
"""
import asyncio
import json
import logging
import os
from pathlib import Path
from uuid import uuid4
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from app.schemas.auth import (
    AuthResponseSchema,
    LoginRequestSchema,
    RegisterRequestSchema,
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
    StructuredOcrRequest,
    StructuredOcrResponse,
)
from app.services.crypto_service import verify_session_jwt
from app.services.agent_demo import (
    AgentDemoConfigurationError,
    build_simulation_result,
    run_acl_exchange,
)
from app.services.agent_demo_store import AgentDemoStore, SupabaseStorageError
from app.services.supabase_auth import authenticate_with_supabase, register_user_in_supabase

# Load environment variables from backend/.env or frontend/.env
backend_env = Path(__file__).resolve().parent.parent / ".env"
frontend_env = Path(__file__).resolve().parent.parent.parent / "frontend" / ".env"
if backend_env.exists():
    load_dotenv(backend_env, override=True)
elif frontend_env.exists():
    load_dotenv(frontend_env, override=True)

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


@app.get("/health")
async def health_check() -> dict[str, str]:
    return {
        "status": "ok",
        "service": "exam-script-evaluator-backend",
        "fastapi_version": "0.162.0",
        "module": "Module 1 - Script Intake and Answer Evidence",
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
    user = verify_session_jwt(authorization.removeprefix("Bearer ").strip())
    if not user:
        raise HTTPException(status_code=401, detail="The Admin session is invalid or expired.")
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


@app.post("/api/v1/module1/ocr/structured", response_model=StructuredOcrResponse)
async def extract_structured_endpoint(payload: StructuredOcrRequest) -> StructuredOcrResponse:
    from app.services.structured_extractor import (
        _resolve_gemini_model,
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
                model=_resolve_gemini_model(),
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
            model=_resolve_gemini_model(),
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
    ok, user, token, error = await register_user_in_supabase(payload)
    if not ok or not user or not token:
        body = AuthResponseSchema(ok=False, error=error or "Could not create user.")
        return JSONResponse(status_code=400, content=body.model_dump())
    body = AuthResponseSchema(ok=True, user=user, token=token)
    return JSONResponse(status_code=200, content=body.model_dump())


@app.post("/api/v1/auth/session", response_model=SessionVerifyResponseSchema)
async def verify_session_endpoint(payload: SessionVerifyRequestSchema) -> SessionVerifyResponseSchema:
    user = verify_session_jwt(payload.token)
    if not user:
        return SessionVerifyResponseSchema(authenticated=False, user=None)
    return SessionVerifyResponseSchema(authenticated=True, user=user)

