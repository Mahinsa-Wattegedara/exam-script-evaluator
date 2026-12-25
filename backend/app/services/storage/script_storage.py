"""
Module 1 masked script storage on Supabase Storage (private bucket) via the
backend-only service key. Only header-masked / no-header pages are accepted
(NFR-02): unmasked originals never leave the teacher's browser.
"""
import base64
import binascii
import io
from datetime import datetime, timezone
from urllib.parse import quote

import httpx
from fastapi import HTTPException
from PIL import Image

from app.schemas.script_storage import (
    ApprovedAnswerUpsertRequest,
    MaskedImageUploadRequest,
    PurgeResponse,
    SignedUrlResponse,
    StorageSummaryResponse,
    StoredApprovedAnswerResponse,
    StoredImageResponse,
)
from app.services.ocr.structured_extractor import _resolve_env_var

BUCKET = "exam-scripts-masked"
MAX_BYTES = 10 * 1024 * 1024
MIGRATION_HINT = "Apply migration 003_module1_masked_script_storage.sql to Supabase first."
_EXT = {"image/jpeg": "jpg", "image/png": "png"}
_PIL_FORMAT = {"image/jpeg": "JPEG", "image/png": "PNG"}


def decode_and_verify_image(mime_type: str, base64_data: str) -> bytes:
    """Decodes base64 and confirms the bytes really are a JPEG/PNG matching mime_type."""
    data = base64_data.split(",", 1)[1] if base64_data.startswith("data:") else base64_data
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(422, "Image payload is not valid base64.") from exc
    if not raw or len(raw) > MAX_BYTES:
        raise HTTPException(422, "Image must be between 1 byte and 10 MB.")
    try:
        with Image.open(io.BytesIO(raw)) as img:
            fmt = img.format
            img.verify()
    except Exception as exc:
        raise HTTPException(422, "Payload is not a decodable JPEG or PNG image.") from exc
    if fmt != _PIL_FORMAT[mime_type]:
        raise HTTPException(422, f"Image content ({fmt}) does not match declared type {mime_type}.")
    return raw


class ScriptStorageRepository:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        url = _resolve_env_var("SUPABASE_URL") or _resolve_env_var("NEXT_PUBLIC_SUPABASE_URL")
        key = _resolve_env_var("SUPABASE_SECRET_KEY") or _resolve_env_var("SUPABASE_SERVICE_ROLE_KEY")
        if not url or not key:
            raise HTTPException(503, "Configure SUPABASE_URL and a backend-only Supabase service key.")
        base = url.rstrip("/")
        self.rest = base + "/rest/v1"
        self.storage = base + "/storage/v1"
        self.headers = {"apikey": key, "Authorization": f"Bearer {key}"}

    # ------------------------------------------------------------------ helpers
    async def _call(self, method: str, url: str, *, what: str, **kwargs) -> httpx.Response:
        headers = {**self.headers, **kwargs.pop("headers", {})}
        try:
            response = await self.client.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise HTTPException(503, f"Supabase is unavailable ({what}). Retry shortly.") from exc
        if response.status_code >= 400:
            try:
                body = response.json()
            except ValueError:
                body = {}
            code = str(body.get("code") or body.get("error") or "")
            message = str(body.get("message") or "")
            if code in ("PGRST202", "PGRST204", "PGRST205", "42P01", "42703") or "Bucket not found" in message:
                raise HTTPException(503, MIGRATION_HINT)
            if response.status_code == 404 or "not_found" in code.lower() or "Object not found" in message:
                raise HTTPException(404, "Stored script image not found.")
            raise HTTPException(503, f"Supabase storage operation failed ({what}).")
        return response

    @staticmethod
    def object_path(assessment_id: str, script_code: str, image_id: str, mime_type: str) -> str:
        return f"{assessment_id}/{script_code}/{image_id}.{_EXT[mime_type]}"

    async def _index_row(self, image_id: str) -> dict | None:
        rows = (await self._call(
            "GET", self.rest + "/module1_script_files", what="index lookup",
            params={
                "image_id": f"eq.{image_id}",
                "select": "object_path,size_bytes,assessment_id,script_code,uploaded_by_username,uploaded_at",
            },
        )).json()
        return rows[0] if rows else None

    async def _verify_assessment_ownership(self, assessment_id: str, username: str) -> str | None:
        """
        If assessment_id already exists in public.assessments, verifies that its
        teacher_id matches the active authenticated teacher and returns teacher_user_id.
        Returns None when no assessments row exists yet (e.g., pre-approval demo IDs).
        Fails closed (503) on unexpected PostgREST or network errors.
        """
        try:
            asm_res = await self.client.request(
                "GET",
                self.rest + "/assessments",
                headers=self.headers,
                params={
                    "assessment_id": f"eq.{assessment_id}",
                    "select": "assessment_id,teacher_id",
                },
            )
        except httpx.HTTPError as exc:
            raise HTTPException(503, "Supabase is unavailable (assessment ownership lookup). Retry shortly.") from exc

        if asm_res.status_code >= 400:
            try:
                body = asm_res.json()
            except ValueError:
                body = {}
            code = str(body.get("code") or body.get("error") or "")
            if code in ("PGRST202", "PGRST204", "PGRST205", "42P01", "42703"):
                raise HTTPException(503, MIGRATION_HINT)
            raise HTTPException(503, "Could not verify assessment ownership.")

        try:
            asm_rows = asm_res.json()
        except ValueError as exc:
            raise HTTPException(503, "Could not verify assessment ownership.") from exc

        if not isinstance(asm_rows, list) or not asm_rows:
            return None

        matching_asm = [
            row for row in asm_rows
            if isinstance(row, dict) and (row.get("assessment_id") is None or row.get("assessment_id") == assessment_id)
        ]
        if not matching_asm:
            return None

        owner_teacher_id = matching_asm[0].get("teacher_id")

        try:
            user_res = await self.client.request(
                "GET",
                self.rest + "/app_users",
                headers=self.headers,
                params={
                    "username": f"eq.{username}",
                    "is_active": "eq.true",
                    "select": "user_id,username",
                },
            )
        except httpx.HTTPError as exc:
            raise HTTPException(503, "Supabase is unavailable (teacher ownership lookup). Retry shortly.") from exc

        if user_res.status_code >= 400:
            raise HTTPException(503, "Could not verify teacher identity.")

        try:
            user_rows = user_res.json()
        except ValueError as exc:
            raise HTTPException(503, "Could not verify teacher identity.") from exc

        if not isinstance(user_rows, list) or not user_rows:
            raise HTTPException(403, "An active teacher account is required.")

        matching_users = [
            row for row in user_rows
            if isinstance(row, dict) and (row.get("username") is None or row.get("username") == username)
        ]
        if not matching_users:
            raise HTTPException(403, "An active teacher account is required.")

        teacher_user_id = matching_users[0].get("user_id")
        if not owner_teacher_id or teacher_user_id != owner_teacher_id:
            raise HTTPException(403, "You do not own this assessment.")
        return str(teacher_user_id)

    async def _ensure_script_row(
        self,
        script_id: str,
        assessment_id: str,
        script_code: str,
        teacher_user_id: str,
    ) -> str:
        """
        Ensures a consistent row exists in public.scripts when the parent
        public.assessments row already exists, without overwriting any existing
        columns (such as student_id).
        """
        def _validate_existing(row: dict) -> None:
            if row.get("uploaded_by") != teacher_user_id:
                raise HTTPException(403, "Only the uploading teacher can add images to this script.")
            if row.get("assessment_id") != assessment_id or row.get("pseudonym_code") != script_code:
                raise HTTPException(409, "Script ID already belongs to a different assessment or script code.")

        by_id_rows = (await self._call(
            "GET",
            self.rest + "/scripts",
            what="script lookup",
            params={
                "script_id": f"eq.{script_id}",
                "select": "script_id,assessment_id,uploaded_by,pseudonym_code",
            },
        )).json()
        if isinstance(by_id_rows, list) and by_id_rows:
            _validate_existing(by_id_rows[0])
            return script_id

        by_code_rows = (await self._call(
            "GET",
            self.rest + "/scripts",
            what="script code lookup",
            params={
                "assessment_id": f"eq.{assessment_id}",
                "pseudonym_code": f"eq.{script_code}",
                "select": "script_id,uploaded_by",
            },
        )).json()
        for existing in (by_code_rows if isinstance(by_code_rows, list) else []):
            if existing.get("uploaded_by") != teacher_user_id:
                raise HTTPException(403, "Only the uploading teacher can add images to this script.")
            if existing.get("script_id") != script_id:
                raise HTTPException(409, "This pseudonym code is already linked to a different script ID in this assessment.")

        inserted = (await self._call(
            "POST",
            self.rest + "/scripts",
            what="script registration",
            params={"on_conflict": "script_id"},
            headers={"Prefer": "resolution=ignore-duplicates,return=representation"},
            json={
                "script_id": script_id,
                "assessment_id": assessment_id,
                "uploaded_by": teacher_user_id,
                "pseudonym_code": script_code,
                "upload_status": "PROCESSING",
            },
        )).json()
        if isinstance(inserted, list) and inserted:
            return script_id

        # Concurrent insert race: re-fetch and verify ownership/consistency.
        retry_rows = (await self._call(
            "GET",
            self.rest + "/scripts",
            what="script lookup retry",
            params={
                "script_id": f"eq.{script_id}",
                "select": "script_id,assessment_id,uploaded_by,pseudonym_code",
            },
        )).json()
        if isinstance(retry_rows, list) and retry_rows:
            _validate_existing(retry_rows[0])
            return script_id
        raise HTTPException(503, "Could not register script record in Supabase.")

    # --------------------------------------------------------------- teacher ops
    async def upload_masked(self, script_code: str, image_id: str, username: str, payload: MaskedImageUploadRequest) -> StoredImageResponse:
        raw = decode_and_verify_image(payload.mimeType, payload.base64Data)
        path = self.object_path(payload.assessmentId, script_code, image_id, payload.mimeType)

        previous = await self._index_row(image_id)
        if previous:
            if previous.get("uploaded_by_username") != username:
                raise HTTPException(403, "Only the uploading teacher can replace this script image.")
            if previous.get("script_code") != script_code:
                raise HTTPException(409, "Image ID already belongs to a different script.")
            if previous.get("assessment_id") != payload.assessmentId:
                raise HTTPException(409, "Image ID already belongs to a different assessment.")

        script_rows = (await self._call(
            "GET",
            self.rest + "/module1_script_files",
            what="script ownership lookup",
            params={
                "script_code": f"eq.{script_code}",
                "select": "image_id,assessment_id,script_code,uploaded_by_username",
            },
        )).json()
        if any(
            row.get("script_code") == script_code and row.get("uploaded_by_username") != username
            for row in (script_rows if isinstance(script_rows, list) else [])
        ):
            raise HTTPException(403, "Only the uploading teacher can add images to this script.")

        owner_teacher_id = await self._verify_assessment_ownership(payload.assessmentId, username)
        persisted_script_id: str | None = None
        if payload.scriptId and owner_teacher_id:
            persisted_script_id = await self._ensure_script_row(
                payload.scriptId, payload.assessmentId, script_code, owner_teacher_id,
            )

        await self._call(
            "POST", f"{self.storage}/object/{BUCKET}/{quote(path)}", what="upload",
            content=raw, headers={"Content-Type": payload.mimeType, "x-upsert": "true", "cache-control": "no-store"},
        )
        if previous and previous["object_path"] != path:
            await self._delete_objects([previous["object_path"]])

        rows = (await self._call(
            "POST", self.rest + "/module1_script_files", what="index upsert",
            params={"on_conflict": "image_id"},
            headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json={
                "image_id": image_id,
                "assessment_id": payload.assessmentId,
                "script_code": script_code,
                "page_number": payload.pageNumber,
                "mask_status": payload.maskStatus,
                "object_path": path,
                "mime_type": payload.mimeType,
                "size_bytes": len(raw),
                "uploaded_by_username": username,
                "uploaded_at": datetime.now(timezone.utc).isoformat(),
            },
        )).json()
        row = rows[0] if isinstance(rows, list) and rows else {}
        return StoredImageResponse(
            imageId=image_id, scriptCode=script_code, scriptId=persisted_script_id, objectPath=path,
            sizeBytes=len(raw), uploadedAt=row.get("uploaded_at"),
        )

    async def save_approved_answer(
        self,
        answer_id: str,
        username: str,
        payload: ApprovedAnswerUpsertRequest,
    ) -> StoredApprovedAnswerResponse:
        """
        Persists a teacher-approved Module 1 transcript to public.answers and updates
        public.scripts.upload_status to EXTRACTED (partial) or PROCESSED (all active
        questions approved). Keeps the stored row compatible with Module 4's
        SupabaseFeedbackSources reader.
        """
        if not payload.blankConfirmed and not payload.approvedText.strip():
            raise HTTPException(422, "Approved transcript text cannot be empty unless confirmed blank.")

        cleaned_spans: list[dict[str, object]] = []
        seen_span_ids: set[str] = set()
        for idx, span in enumerate(payload.evidence, start=1):
            text = span.text.strip()
            if not text:
                continue
            raw_id = span.span_id.strip() or f"L{idx}-S1"
            span_id = raw_id
            if span_id in seen_span_ids:
                span_id = f"{raw_id}-{idx}"
            seen_span_ids.add(span_id)
            item: dict[str, object] = {
                "span_id": span_id,
                "text": text,
                "page_number": span.page_number,
            }
            if span.region_id and span.region_id.strip():
                item["region_id"] = span.region_id.strip()
            if span.bbox is not None:
                item["bbox"] = span.bbox
            cleaned_spans.append(item)

        if not payload.blankConfirmed and not cleaned_spans:
            cleaned_spans.append({
                "span_id": "L1-S1",
                "text": payload.approvedText.strip(),
                "page_number": 1,
            })

        owner_teacher_id = await self._verify_assessment_ownership(payload.assessmentId, username)
        if owner_teacher_id is None:
            raise HTTPException(409, "Approve the marking scheme for this assessment in Supabase before saving transcripts.")

        await self._ensure_script_row(payload.scriptId, payload.assessmentId, payload.scriptCode, owner_teacher_id)

        q_rows = (await self._call(
            "GET",
            self.rest + "/questions",
            what="question lookup",
            params={
                "assessment_id": f"eq.{payload.assessmentId}",
                "external_question_id": f"eq.{payload.questionId}",
                "archived_at": "is.null",
                "select": "question_id,external_question_id",
            },
        )).json()
        if not (isinstance(q_rows, list) and q_rows):
            q_rows = (await self._call(
                "GET",
                self.rest + "/questions",
                what="question fallback lookup",
                params={
                    "assessment_id": f"eq.{payload.assessmentId}",
                    "question_id": f"eq.{payload.questionId}",
                    "archived_at": "is.null",
                    "select": "question_id,external_question_id",
                },
            )).json()
        if not (isinstance(q_rows, list) and q_rows and q_rows[0].get("question_id")):
            raise HTTPException(
                409,
                f"Approve the rubric for question '{payload.questionId}' in Supabase before saving its transcript.",
            )
        stored_question_id = str(q_rows[0]["question_id"])

        by_id_rows = (await self._call(
            "GET",
            self.rest + "/answers",
            what="answer lookup",
            params={
                "answer_id": f"eq.{answer_id}",
                "select": "answer_id,script_id,question_id",
            },
        )).json()
        by_id = by_id_rows[0] if isinstance(by_id_rows, list) and by_id_rows else None
        if by_id and (
            by_id.get("script_id") != payload.scriptId or by_id.get("question_id") != stored_question_id
        ):
            raise HTTPException(409, "Answer ID already belongs to a different script or question.")

        by_pair_rows = (await self._call(
            "GET",
            self.rest + "/answers",
            what="answer pair lookup",
            params={
                "script_id": f"eq.{payload.scriptId}",
                "question_id": f"eq.{stored_question_id}",
                "select": "answer_id,script_id,question_id",
            },
        )).json()
        by_pair = by_pair_rows[0] if isinstance(by_pair_rows, list) and by_pair_rows else None

        answer_fields = {
            "transcript_text": payload.approvedText,
            "transcript_version": payload.transcriptVersion,
            "ocr_confidence": payload.ocrConfidence,
            "approval_status": "APPROVED",
            "approved_by": owner_teacher_id,
            "evidence_spans": cleaned_spans,
            "review_flags": [],
        }

        if by_id:
            await self._call(
                "PATCH",
                self.rest + "/answers",
                what="answer update",
                params={"answer_id": f"eq.{answer_id}"},
                headers={"Prefer": "return=representation"},
                json=answer_fields,
            )
            effective_answer_id = answer_id
        elif by_pair:
            existing_aid = str(by_pair["answer_id"])
            await self._call(
                "PATCH",
                self.rest + "/answers",
                what="answer pair update",
                params={"answer_id": f"eq.{existing_aid}"},
                headers={"Prefer": "return=representation"},
                json=answer_fields,
            )
            effective_answer_id = existing_aid
        else:
            await self._call(
                "POST",
                self.rest + "/answers",
                what="answer insert",
                headers={"Prefer": "return=representation"},
                json={
                    "answer_id": answer_id,
                    "script_id": payload.scriptId,
                    "question_id": stored_question_id,
                    **answer_fields,
                },
            )
            effective_answer_id = answer_id

        active_q_rows = (await self._call(
            "GET",
            self.rest + "/questions",
            what="active questions lookup",
            params={
                "assessment_id": f"eq.{payload.assessmentId}",
                "archived_at": "is.null",
                "select": "question_id",
            },
        )).json()
        approved_a_rows = (await self._call(
            "GET",
            self.rest + "/answers",
            what="approved answers lookup",
            params={
                "script_id": f"eq.{payload.scriptId}",
                "approval_status": "eq.APPROVED",
                "select": "question_id",
            },
        )).json()
        active_qids = {
            str(r["question_id"])
            for r in (active_q_rows if isinstance(active_q_rows, list) else [])
            if isinstance(r, dict) and r.get("question_id")
        }
        approved_qids = {
            str(r["question_id"])
            for r in (approved_a_rows if isinstance(approved_a_rows, list) else [])
            if isinstance(r, dict) and r.get("question_id")
        }
        script_status = "PROCESSED" if active_qids and active_qids.issubset(approved_qids) else "EXTRACTED"

        await self._call(
            "PATCH",
            self.rest + "/scripts",
            what="script status update",
            params={"script_id": f"eq.{payload.scriptId}"},
            headers={"Prefer": "return=minimal"},
            json={"upload_status": script_status},
        )

        return StoredApprovedAnswerResponse(
            answerId=effective_answer_id,
            scriptId=payload.scriptId,
            scriptCode=payload.scriptCode,
            assessmentId=payload.assessmentId,
            questionId=payload.questionId,
            storedQuestionId=stored_question_id,
            transcriptVersion=payload.transcriptVersion,
            approvalStatus="APPROVED",
            scriptUploadStatus=script_status,
        )

    async def delete_image(self, script_code: str, image_id: str, username: str) -> bool:
        row = await self._index_row(image_id)
        if not row:
            return False
        if row.get("uploaded_by_username") != username:
            raise HTTPException(403, "Only the uploading teacher can delete this script image.")
        if row.get("script_code") != script_code:
            raise HTTPException(404, "Stored script image not found for this script.")
        await self._delete_objects([row["object_path"]])
        await self._call(
            "DELETE",
            self.rest + "/module1_script_files",
            what="index delete",
            params={
                "image_id": f"eq.{image_id}",
                "script_code": f"eq.{script_code}",
                "uploaded_by_username": f"eq.{username}",
            },
        )
        return True

    async def signed_url(self, script_code: str, image_id: str, username: str, expires_in: int = 300) -> SignedUrlResponse:
        row = await self._index_row(image_id)
        if not row:
            raise HTTPException(404, "Stored script image not found.")
        if row.get("uploaded_by_username") != username:
            raise HTTPException(403, "Only the uploading teacher can view this script image.")
        if row.get("script_code") != script_code:
            raise HTTPException(404, "Stored script image not found for this script.")
        data = (await self._call(
            "POST", f"{self.storage}/object/sign/{BUCKET}/{quote(row['object_path'])}", what="sign",
            json={"expiresIn": expires_in},
        )).json()
        signed = data.get("signedURL") or data.get("signedUrl") or ""
        if not signed:
            raise HTTPException(503, "Supabase did not return a signed URL.")
        return SignedUrlResponse(url=self.storage + signed if signed.startswith("/") else signed, expiresIn=expires_in)

    # ----------------------------------------------------------------- admin ops
    async def summary(self) -> StorageSummaryResponse:
        rows = (await self._call(
            "GET", self.rest + "/module1_script_files", what="summary",
            params={"select": "assessment_id,script_code,size_bytes"},
        )).json()
        purges = (await self._call(
            "GET", self.rest + "/module1_storage_purges", what="purge history",
            params={"select": "purged_at,purged_by_username", "order": "purged_at.desc", "limit": "1"},
        )).json()
        return StorageSummaryResponse(
            bucket=BUCKET,
            fileCount=len(rows),
            scriptCount=len({(r["assessment_id"], r["script_code"]) for r in rows}),
            totalBytes=sum(int(r.get("size_bytes") or 0) for r in rows),
            lastPurgeAt=purges[0]["purged_at"] if purges else None,
            lastPurgeBy=purges[0]["purged_by_username"] if purges else None,
        )

    async def last_purge_at(self) -> str | None:
        purges = (await self._call(
            "GET", self.rest + "/module1_storage_purges", what="purge status",
            params={"select": "purged_at", "order": "purged_at.desc", "limit": "1"},
        )).json()
        return purges[0]["purged_at"] if purges else None

    async def _list_all_objects(self, prefix: str = "") -> list[str]:
        """Recursively lists every object path in the bucket (folders have id == null)."""
        paths: list[str] = []
        offset = 0
        while True:
            entries = (await self._call(
                "POST", f"{self.storage}/object/list/{BUCKET}", what="list",
                json={"prefix": prefix, "limit": 1000, "offset": offset, "sortBy": {"column": "name", "order": "asc"}},
            )).json()
            for entry in entries:
                full = f"{prefix}/{entry['name']}" if prefix else entry["name"]
                if entry.get("id") is None:
                    paths.extend(await self._list_all_objects(full))
                else:
                    paths.append(full)
            if len(entries) < 1000:
                return paths
            offset += 1000

    async def _delete_objects(self, paths: list[str]) -> None:
        for i in range(0, len(paths), 1000):
            await self._call("DELETE", f"{self.storage}/object/{BUCKET}", what="delete",
                             json={"prefixes": paths[i:i + 1000]})

    async def purge_all(self, username: str, reason: str) -> PurgeResponse:
        before = await self.summary()
        paths = await self._list_all_objects()
        await self._delete_objects(paths)
        await self._call("DELETE", self.rest + "/module1_script_files", what="index purge",
                         params={"image_id": "not.is.null"})
        purged_at = datetime.now(timezone.utc).isoformat()
        await self._call(
            "POST", self.rest + "/module1_storage_purges", what="purge audit",
            headers={"Prefer": "return=minimal"},
            json={"purged_by_username": username, "files_deleted": len(paths),
                  "bytes_deleted": before.totalBytes, "reason": reason, "purged_at": purged_at},
        )
        return PurgeResponse(ok=True, filesDeleted=len(paths), bytesDeleted=before.totalBytes, purgedAt=purged_at)
