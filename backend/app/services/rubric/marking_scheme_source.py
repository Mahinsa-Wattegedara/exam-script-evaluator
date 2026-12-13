"""Persist the teacher's uploaded source before the rubric agent reads it."""

import httpx
from fastapi import HTTPException

from app.schemas.module2 import RubricDraftRequest
from app.services.ocr.structured_extractor import _resolve_env_var


async def save_marking_scheme_source(payload: RubricDraftRequest, username: str) -> RubricDraftRequest:
    url = _resolve_env_var("SUPABASE_URL") or _resolve_env_var("NEXT_PUBLIC_SUPABASE_URL")
    key = _resolve_env_var("SUPABASE_SECRET_KEY") or _resolve_env_var("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not key:
        raise HTTPException(503, "Configure Supabase before importing a marking scheme.")
    headers = {
        "apikey": key, "Authorization": f"Bearer {key}",
        "Content-Type": "application/json", "Prefer": "resolution=merge-duplicates,return=representation",
    }
    source = payload.model_dump(mode="json", exclude={"assessmentId", "previewOnly"})
    async with httpx.AsyncClient(timeout=60.0) as client:
        try:
            response = await client.post(
                url.rstrip("/") + "/rest/v1/module2_marking_scheme_sources?on_conflict=assessment_id,teacher_username",
                headers=headers,
                json={"assessment_id": payload.assessmentId, "teacher_username": username, "source_payload": source},
            )
        except httpx.HTTPError as exc:
            raise HTTPException(503, "Marking scheme source could not be saved.") from exc
    if response.status_code >= 400:
        detail = "Apply migration 006_module2_marking_scheme_sources.sql to Supabase first." if response.status_code == 404 else "Marking scheme source could not be saved."
        raise HTTPException(503, detail)
    rows = response.json()
    if not rows:
        raise HTTPException(503, "Marking scheme source save was not confirmed.")
    return RubricDraftRequest.model_validate({**rows[0]["source_payload"], "assessmentId": payload.assessmentId, "previewOnly": payload.previewOnly})
