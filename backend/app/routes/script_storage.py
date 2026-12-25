"""Module 1 masked-page storage (TEACHER) and storage purge (ADMIN) endpoints."""
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.schemas.auth import SessionUserSchema
from app.schemas.script_storage import (
    PURGE_CONFIRMATION,
    ApprovedAnswerUpsertRequest,
    MaskedImageUploadRequest,
    PurgeRequest,
    PurgeResponse,
    SignedUrlResponse,
    StorageSummaryResponse,
    StoredApprovedAnswerResponse,
    StoredImageResponse,
)
from app.services.storage.script_storage import ScriptStorageRepository
from app.services.auth.supabase_auth import validate_session_token

router = APIRouter(tags=["Script storage"])
bearer = HTTPBearer(auto_error=False)
SafeId = Annotated[str, Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")]


async def _session(credentials: HTTPAuthorizationCredentials | None) -> SessionUserSchema:
    ok, user, status_code, detail = await validate_session_token(credentials.credentials if credentials else None)
    if not ok or not user:
        headers = {"WWW-Authenticate": "Bearer"} if status_code == 401 else None
        raise HTTPException(
            status_code,
            detail or "A valid session bearer token is required.",
            headers=headers,
        )
    return user


async def require_session(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> SessionUserSchema:
    return await _session(credentials)


async def require_teacher(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> SessionUserSchema:
    user = await _session(credentials)
    if user.role != "TEACHER":
        raise HTTPException(403, "Only teachers can store or view script pages.")
    return user


async def require_admin(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> SessionUserSchema:
    user = await _session(credentials)
    if user.role != "ADMIN":
        raise HTTPException(403, "Only administrators can manage exam storage.")
    return user


async def storage_repository():
    async with httpx.AsyncClient(timeout=60.0) as client:
        yield ScriptStorageRepository(client)


Teacher = Annotated[SessionUserSchema, Depends(require_teacher)]
Admin = Annotated[SessionUserSchema, Depends(require_admin)]
Repo = Annotated[ScriptStorageRepository, Depends(storage_repository)]


@router.put("/api/v1/module1/scripts/{script_code}/images/{image_id}/masked", response_model=StoredImageResponse)
async def upload_masked_page(script_code: SafeId, image_id: SafeId, payload: MaskedImageUploadRequest, user: Teacher, repo: Repo):
    return await repo.upload_masked(script_code, image_id, user.username, payload)


@router.delete("/api/v1/module1/scripts/{script_code}/images/{image_id}/masked")
async def delete_masked_page(script_code: SafeId, image_id: SafeId, user: Teacher, repo: Repo) -> dict[str, bool]:
    return {"ok": True, "deleted": await repo.delete_image(script_code, image_id, user.username)}


@router.get("/api/v1/module1/scripts/{script_code}/images/{image_id}/masked-url", response_model=SignedUrlResponse)
async def masked_page_url(script_code: SafeId, image_id: SafeId, user: Teacher, repo: Repo):
    return await repo.signed_url(script_code, image_id, user.username)


@router.put("/api/v1/module1/answers/{answer_id}/approved", response_model=StoredApprovedAnswerResponse)
async def save_approved_answer(answer_id: SafeId, payload: ApprovedAnswerUpsertRequest, user: Teacher, repo: Repo):
    return await repo.save_approved_answer(answer_id, user.username, payload)


@router.get("/api/v1/module1/storage/purge-status", dependencies=[Depends(require_session)])
async def storage_purge_status(repo: Repo) -> dict[str, str | bool | None]:
    return {"ok": True, "lastPurgeAt": await repo.last_purge_at()}


@router.get("/api/v1/admin/storage/summary", response_model=StorageSummaryResponse)
async def storage_summary(user: Admin, repo: Repo):
    return await repo.summary()


@router.post("/api/v1/admin/storage/purge", response_model=PurgeResponse)
async def purge_storage(payload: PurgeRequest, user: Admin, repo: Repo):
    if payload.confirm.strip() != PURGE_CONFIRMATION:
        raise HTTPException(422, f'Type "{PURGE_CONFIRMATION}" exactly to confirm.')
    return await repo.purge_all(user.username, payload.reason.strip())
