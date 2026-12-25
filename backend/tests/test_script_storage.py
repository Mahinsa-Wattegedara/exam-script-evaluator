import base64
import io
import json
import os
import unittest
from unittest.mock import patch

import httpx
from PIL import Image

from app.main import app
from app.routes.script_storage import storage_repository
from app.schemas.auth import SessionUserSchema
from app.schemas.script_storage import PURGE_CONFIRMATION
from app.services.auth.crypto_service import sign_session_jwt
from app.services.storage.script_storage import BUCKET, ScriptStorageRepository


def _sample_jpeg_b64() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), color=(240, 240, 240)).save(buf, format="JPEG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class ScriptStorageApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, {"AUTH_JWT_SECRET": "test-only-storage-signing-secret-at-least-32-bytes"})
        self.env.start()
        self.config = patch(
            "app.services.storage.script_storage._resolve_env_var",
            side_effect=lambda key: "https://storage.example" if key == "SUPABASE_URL" else "test-service-key",
        )
        self.config.start()
        async def _active_user(user):
            return True, user, 200, None
        self.active_auth = patch("app.services.auth.supabase_auth.verify_active_session_user", side_effect=_active_user)
        self.active_auth.start()
        self.objects: dict[str, bytes] = {}
        self.index_rows: dict[str, dict] = {}
        self.scripts: dict[str, dict] = {}
        self.questions: dict[str, dict] = {}
        self.rubrics: dict[str, dict] = {}
        self.answers: dict[str, dict] = {}
        self.purges: list[dict] = []
        self.assessments: dict[str, dict] = {}
        self.users: dict[str, dict] = {
            "user-one": {"user_id": "uid-user-one", "username": "user-one", "is_active": True},
            "teacher.01": {"user_id": "uid-teacher-01", "username": "teacher.01", "is_active": True},
            "teacher.02": {"user_id": "uid-teacher-02", "username": "teacher.02", "is_active": True},
            "dr.silva": {"user_id": "uid-silva", "username": "dr.silva", "is_active": True},
        }
        self.assessment_error_status: int | None = None
        self.transport = httpx.MockTransport(self.handle_supabase)

        async def test_repo():
            async with httpx.AsyncClient(transport=self.transport) as client:
                yield ScriptStorageRepository(client)

        app.dependency_overrides[storage_repository] = test_repo
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.jpeg_b64 = _sample_jpeg_b64()

    async def asyncTearDown(self):
        await self.client.aclose()
        app.dependency_overrides.clear()
        self.active_auth.stop()
        self.config.stop()
        self.env.stop()

    def token(self, role: str, username: str = "user-one") -> dict[str, str]:
        user = SessionUserSchema(username=username, displayName=username, role=role)
        return {"Authorization": "Bearer " + sign_session_jwt(user)}

    def handle_supabase(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith(f"/storage/v1/object/{BUCKET}/") and request.method == "POST":
            obj_path = path.split(f"/storage/v1/object/{BUCKET}/", 1)[1]
            self.objects[obj_path] = request.content
            return httpx.Response(200, json={"Key": f"{BUCKET}/{obj_path}"})
        if path == f"/storage/v1/object/list/{BUCKET}" and request.method == "POST":
            body = json.loads(request.content)
            prefix = body.get("prefix", "")
            entries = []
            seen_folders = set()
            for obj_path in sorted(self.objects):
                if prefix and not obj_path.startswith(prefix + "/"):
                    continue
                rem = obj_path[len(prefix) + 1:] if prefix else obj_path
                if "/" in rem:
                    folder = rem.split("/", 1)[0]
                    if folder not in seen_folders:
                        seen_folders.add(folder)
                        entries.append({"name": folder, "id": None})
                else:
                    entries.append({"name": rem, "id": f"id-{rem}"})
            return httpx.Response(200, json=entries)
        if path == f"/storage/v1/object/{BUCKET}" and request.method == "DELETE":
            body = json.loads(request.content)
            for p in body.get("prefixes", []):
                self.objects.pop(p, None)
            return httpx.Response(200, json=[])
        if path.startswith(f"/storage/v1/object/sign/{BUCKET}/") and request.method == "POST":
            obj_path = path.split(f"/storage/v1/object/sign/{BUCKET}/", 1)[1]
            return httpx.Response(200, json={"signedURL": f"/object/sign/{BUCKET}/{obj_path}?token=abc"})
        if path == "/rest/v1/module1_script_files":
            if request.method == "GET":
                eq_id = request.url.params.get("image_id")
                if eq_id and eq_id.startswith("eq."):
                    key = eq_id[3:]
                    row = self.index_rows.get(key)
                    return httpx.Response(200, json=[row] if row else [])
                eq_script = request.url.params.get("script_code")
                if eq_script and eq_script.startswith("eq."):
                    sc = eq_script[3:]
                    return httpx.Response(200, json=[r for r in self.index_rows.values() if r.get("script_code") == sc])
                return httpx.Response(200, json=list(self.index_rows.values()))
            if request.method == "POST":
                row = json.loads(request.content)
                self.index_rows[row["image_id"]] = row
                return httpx.Response(201, json=[row])
            if request.method == "DELETE":
                eq_id = request.url.params.get("image_id")
                if eq_id and eq_id.startswith("eq."):
                    key = eq_id[3:]
                    row = self.index_rows.get(key)
                    eq_script = request.url.params.get("script_code")
                    eq_owner = request.url.params.get("uploaded_by_username")
                    if row:
                        if eq_script and eq_script.startswith("eq.") and row.get("script_code") != eq_script[3:]:
                            return httpx.Response(204)
                        if eq_owner and eq_owner.startswith("eq.") and row.get("uploaded_by_username") != eq_owner[3:]:
                            return httpx.Response(204)
                        self.index_rows.pop(key, None)
                else:
                    self.index_rows.clear()
                return httpx.Response(204)
        if path == "/rest/v1/module1_storage_purges":
            if request.method == "GET":
                return httpx.Response(200, json=list(reversed(self.purges))[:1])
            if request.method == "POST":
                self.purges.append(json.loads(request.content))
                return httpx.Response(201)
        if path == "/rest/v1/assessments" and request.method == "GET":
            if self.assessment_error_status is not None:
                return httpx.Response(self.assessment_error_status, json={"message": "Database error"})
            eq_asm = request.url.params.get("assessment_id")
            if eq_asm and eq_asm.startswith("eq."):
                row = self.assessments.get(eq_asm[3:])
                return httpx.Response(200, json=[dict(row)] if row else [])
            return httpx.Response(200, json=list(self.assessments.values()))
        if path == "/rest/v1/scripts":
            if request.method == "GET":
                eq_id = request.url.params.get("script_id")
                if eq_id and eq_id.startswith("eq."):
                    row = self.scripts.get(eq_id[3:])
                    return httpx.Response(200, json=[dict(row)] if row else [])
                eq_asm = request.url.params.get("assessment_id")
                eq_code = request.url.params.get("pseudonym_code")
                rows = list(self.scripts.values())
                if eq_asm and eq_asm.startswith("eq."):
                    rows = [r for r in rows if r.get("assessment_id") == eq_asm[3:]]
                if eq_code and eq_code.startswith("eq."):
                    rows = [r for r in rows if r.get("pseudonym_code") == eq_code[3:]]
                return httpx.Response(200, json=[dict(r) for r in rows])
            if request.method == "POST":
                row = json.loads(request.content)
                prefer = request.headers.get("Prefer", "")
                if "ignore-duplicates" in prefer and row["script_id"] in self.scripts:
                    return httpx.Response(200, json=[])
                self.scripts[row["script_id"]] = dict(row)
                return httpx.Response(201, json=[dict(row)])
            if request.method == "PATCH":
                eq_id = request.url.params.get("script_id")
                changes = json.loads(request.content)
                if eq_id and eq_id.startswith("eq.") and eq_id[3:] in self.scripts:
                    self.scripts[eq_id[3:]].update(changes)
                    return httpx.Response(200, json=[dict(self.scripts[eq_id[3:]])])
                return httpx.Response(200, json=[])
        if path == "/rest/v1/questions" and request.method == "GET":
            rows = list(self.questions.values())
            for col in ("assessment_id", "external_question_id", "question_id"):
                val = request.url.params.get(col)
                if val and val.startswith("eq."):
                    rows = [r for r in rows if r.get(col) == val[3:]]
            if request.url.params.get("archived_at") == "is.null":
                rows = [r for r in rows if r.get("archived_at") is None]
            return httpx.Response(200, json=[dict(r) for r in rows])
        if path == "/rest/v1/rubrics" and request.method == "GET":
            rows = list(self.rubrics.values())
            for col in ("question_id", "approval_status"):
                val = request.url.params.get(col)
                if val and val.startswith("eq."):
                    rows = [r for r in rows if r.get(col) == val[3:]]
            rows.sort(key=lambda r: r.get("version", 0), reverse=True)
            if request.url.params.get("limit") == "1":
                rows = rows[:1]
            return httpx.Response(200, json=[dict(r) for r in rows])
        if path == "/rest/v1/answers":
            if request.method == "GET":
                rows = list(self.answers.values())
                for col in ("answer_id", "script_id", "question_id", "approval_status"):
                    val = request.url.params.get(col)
                    if val and val.startswith("eq."):
                        rows = [r for r in rows if r.get(col) == val[3:]]
                return httpx.Response(200, json=[dict(r) for r in rows])
            if request.method == "POST":
                row = json.loads(request.content)
                self.answers[row["answer_id"]] = dict(row)
                return httpx.Response(201, json=[dict(row)])
            if request.method == "PATCH":
                eq_id = request.url.params.get("answer_id")
                changes = json.loads(request.content)
                if eq_id and eq_id.startswith("eq.") and eq_id[3:] in self.answers:
                    self.answers[eq_id[3:]].update(changes)
                    return httpx.Response(200, json=[dict(self.answers[eq_id[3:]])])
                return httpx.Response(200, json=[])
        if path == "/rest/v1/app_users" and request.method == "GET":
            eq_user = request.url.params.get("username")
            eq_role = request.url.params.get("role")
            if eq_user and eq_user.startswith("eq."):
                row = self.users.get(eq_user[3:])
                if row and row.get("is_active", True) and (
                    not (eq_role and eq_role.startswith("eq.")) or row.get("role", "TEACHER") == eq_role[3:]
                ):
                    return httpx.Response(200, json=[dict(row)])
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=list(self.users.values()))
        return httpx.Response(404, json={"message": f"Unexpected {request.method} {path}"})

    async def test_teacher_upload_signed_url_and_delete(self):
        payload = {
            "assessmentId": "asm-oop-1",
            "pageNumber": 1,
            "maskStatus": "MASKED",
            "mimeType": "image/jpeg",
            "base64Data": self.jpeg_b64,
        }
        res = await self.client.put(
            "/api/v1/module1/scripts/SCR-1234/images/img-1/masked",
            json=payload,
            headers=self.token("TEACHER", "teacher.01"),
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["objectPath"], "asm-oop-1/SCR-1234/img-1.jpg")
        self.assertIn("asm-oop-1/SCR-1234/img-1.jpg", self.objects)

        signed = await self.client.get(
            "/api/v1/module1/scripts/SCR-1234/images/img-1/masked-url",
            headers=self.token("TEACHER", "teacher.01"),
        )
        self.assertEqual(signed.status_code, 200)
        self.assertIn("token=abc", signed.json()["url"])

        deleted = await self.client.delete(
            "/api/v1/module1/scripts/SCR-1234/images/img-1/masked",
            headers=self.token("TEACHER", "teacher.01"),
        )
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(deleted.json()["deleted"])
        self.assertEqual(self.objects, {})
        self.assertEqual(self.index_rows, {})

    async def test_role_boundaries_and_invalid_image_rejected(self):
        payload = {
            "assessmentId": "asm-oop-1",
            "pageNumber": 1,
            "maskStatus": "MASKED",
            "mimeType": "image/jpeg",
            "base64Data": self.jpeg_b64,
        }
        # Student & Admin cannot upload masked scripts
        for role in ("STUDENT", "ADMIN"):
            res = await self.client.put(
                "/api/v1/module1/scripts/SCR-1234/images/img-1/masked",
                json=payload,
                headers=self.token(role),
            )
            self.assertEqual(res.status_code, 403)

        # Unauthenticated rejected
        res = await self.client.get("/api/v1/admin/storage/summary")
        self.assertEqual(res.status_code, 401)
        res_purge = await self.client.get("/api/v1/module1/storage/purge-status")
        self.assertEqual(res_purge.status_code, 401)

        # Teacher cannot view admin summary or purge
        res = await self.client.get("/api/v1/admin/storage/summary", headers=self.token("TEACHER"))
        self.assertEqual(res.status_code, 403)

        # Corrupt / non-JPEG bytes rejected with 422
        bad = {**payload, "base64Data": base64.b64encode(b"not-a-real-jpeg-image").decode("ascii")}
        res = await self.client.put(
            "/api/v1/module1/scripts/SCR-1234/images/img-2/masked",
            json=bad,
            headers=self.token("TEACHER"),
        )
        self.assertEqual(res.status_code, 422)

    async def test_admin_summary_and_purge_all(self):
        for idx in (1, 2):
            res = await self.client.put(
                f"/api/v1/module1/scripts/SCR-999{idx}/images/img-{idx}/masked",
                json={
                    "assessmentId": "asm-oop-1",
                    "pageNumber": 1,
                    "maskStatus": "MASKED",
                    "mimeType": "image/jpeg",
                    "base64Data": self.jpeg_b64,
                },
                headers=self.token("TEACHER", "teacher.01"),
            )
            self.assertEqual(res.status_code, 200)

        before_status = await self.client.get(
            "/api/v1/module1/storage/purge-status",
            headers=self.token("TEACHER", "teacher.01"),
        )
        self.assertEqual(before_status.status_code, 200)
        self.assertIsNone(before_status.json()["lastPurgeAt"])

        summary = await self.client.get("/api/v1/admin/storage/summary", headers=self.token("ADMIN", "admin.01"))
        self.assertEqual(summary.status_code, 200)
        sdata = summary.json()
        self.assertEqual(sdata["fileCount"], 2)
        self.assertEqual(sdata["scriptCount"], 2)
        self.assertGreater(sdata["totalBytes"], 0)

        # Wrong confirmation rejected
        wrong = await self.client.post(
            "/api/v1/admin/storage/purge",
            json={"confirm": "wrong", "reason": "test"},
            headers=self.token("ADMIN", "admin.01"),
        )
        self.assertEqual(wrong.status_code, 422)

        # Exact confirmation wipes bucket + index + writes purge audit
        purged = await self.client.post(
            "/api/v1/admin/storage/purge",
            json={"confirm": PURGE_CONFIRMATION, "reason": "Exams completed & marks released"},
            headers=self.token("ADMIN", "admin.01"),
        )
        self.assertEqual(purged.status_code, 200)
        pdata = purged.json()
        self.assertTrue(pdata["ok"])
        self.assertEqual(pdata["filesDeleted"], 2)
        self.assertEqual(self.objects, {})
        self.assertEqual(self.index_rows, {})
        self.assertEqual(len(self.purges), 1)
        self.assertEqual(self.purges[0]["purged_by_username"], "admin.01")

        # Summary reflects clean slate + lastPurgeBy
        after = await self.client.get("/api/v1/admin/storage/summary", headers=self.token("ADMIN", "admin.01"))
        self.assertEqual(after.status_code, 200)
        adata = after.json()
        self.assertEqual(adata["fileCount"], 0)
        self.assertEqual(adata["lastPurgeBy"], "admin.01")

        # Cross-browser purge-status reflects latest purge timestamp
        after_status = await self.client.get(
            "/api/v1/module1/storage/purge-status",
            headers=self.token("TEACHER", "teacher.01"),
        )
        self.assertEqual(after_status.status_code, 200)
        self.assertEqual(after_status.json()["lastPurgeAt"], pdata["purgedAt"])

    async def test_cross_script_and_cross_teacher_access_blocked(self):
        payload = {
            "assessmentId": "asm-oop-1",
            "pageNumber": 1,
            "maskStatus": "MASKED",
            "mimeType": "image/jpeg",
            "base64Data": self.jpeg_b64,
        }
        up = await self.client.put(
            "/api/v1/module1/scripts/SCR-1234/images/img-1/masked",
            json=payload,
            headers=self.token("TEACHER", "teacher.01"),
        )
        self.assertEqual(up.status_code, 200)

        # Same teacher using a different script_code is rejected without side effects
        wrong_url = await self.client.get(
            "/api/v1/module1/scripts/SCR-9999/images/img-1/masked-url",
            headers=self.token("TEACHER", "teacher.01"),
        )
        self.assertEqual(wrong_url.status_code, 404)

        wrong_del = await self.client.delete(
            "/api/v1/module1/scripts/SCR-9999/images/img-1/masked",
            headers=self.token("TEACHER", "teacher.01"),
        )
        self.assertEqual(wrong_del.status_code, 404)

        wrong_put = await self.client.put(
            "/api/v1/module1/scripts/SCR-9999/images/img-1/masked",
            json=payload,
            headers=self.token("TEACHER", "teacher.01"),
        )
        self.assertEqual(wrong_put.status_code, 409)

        # Another teacher cannot view, delete, or overwrite the uploaded image
        other_url = await self.client.get(
            "/api/v1/module1/scripts/SCR-1234/images/img-1/masked-url",
            headers=self.token("TEACHER", "teacher.02"),
        )
        self.assertEqual(other_url.status_code, 403)

        other_del = await self.client.delete(
            "/api/v1/module1/scripts/SCR-1234/images/img-1/masked",
            headers=self.token("TEACHER", "teacher.02"),
        )
        self.assertEqual(other_del.status_code, 403)

        other_put = await self.client.put(
            "/api/v1/module1/scripts/SCR-1234/images/img-1/masked",
            json=payload,
            headers=self.token("TEACHER", "teacher.02"),
        )
        self.assertEqual(other_put.status_code, 403)

        # Another teacher cannot upload a NEW image_id under teacher.01's script_code
        other_new_img = await self.client.put(
            "/api/v1/module1/scripts/SCR-1234/images/img-2/masked",
            json=payload,
            headers=self.token("TEACHER", "teacher.02"),
        )
        self.assertEqual(other_new_img.status_code, 403)

        # Same teacher cannot move an existing image_id to a different assessmentId
        wrong_asm_put = await self.client.put(
            "/api/v1/module1/scripts/SCR-1234/images/img-1/masked",
            json={**payload, "assessmentId": "asm-other-2"},
            headers=self.token("TEACHER", "teacher.01"),
        )
        self.assertEqual(wrong_asm_put.status_code, 409)

        # Original object and index record must remain intact
        self.assertIn("asm-oop-1/SCR-1234/img-1.jpg", self.objects)
        self.assertIn("img-1", self.index_rows)
        self.assertNotIn("img-2", self.index_rows)

    async def test_existing_assessment_ownership_enforced_on_masked_upload(self):
        self.assessments["asm-owned-by-silva"] = {
            "assessment_id": "asm-owned-by-silva",
            "teacher_id": "uid-silva",
        }
        payload = {
            "assessmentId": "asm-owned-by-silva",
            "pageNumber": 1,
            "maskStatus": "MASKED",
            "mimeType": "image/jpeg",
            "base64Data": self.jpeg_b64,
        }

        # Another teacher cannot upload a brand-new script/image into dr.silva's existing assessment
        other_res = await self.client.put(
            "/api/v1/module1/scripts/SCR-T2NEW/images/img-t2new/masked",
            json=payload,
            headers=self.token("TEACHER", "teacher.02"),
        )
        self.assertEqual(other_res.status_code, 403)
        self.assertNotIn("img-t2new", self.index_rows)
        self.assertEqual(self.objects, {})

        # Owning teacher succeeds
        owner_res = await self.client.put(
            "/api/v1/module1/scripts/SCR-SILVA/images/img-silva/masked",
            json=payload,
            headers=self.token("TEACHER", "dr.silva"),
        )
        self.assertEqual(owner_res.status_code, 200)
        self.assertIn("img-silva", self.index_rows)

        # Teachers can still upload under non-existent assessments rows (e.g., asm-mid-2026 before rubric approval)
        demo_res = await self.client.put(
            "/api/v1/module1/scripts/SCR-T2DEMO/images/img-t2demo/masked",
            json={**payload, "assessmentId": "asm-mid-2026"},
            headers=self.token("TEACHER", "teacher.02"),
        )
        self.assertEqual(demo_res.status_code, 200)
        self.assertIn("img-t2demo", self.index_rows)

        # Unexpected PostgREST error on /assessments fails closed with 503
        for status_code in (404, 500):
            self.assessment_error_status = status_code
            fail_res = await self.client.put(
                "/api/v1/module1/scripts/SCR-FAIL/images/img-fail/masked",
                json=payload,
                headers=self.token("TEACHER", "dr.silva"),
            )
            self.assertEqual(fail_res.status_code, 503)
            self.assertNotIn("img-fail", self.index_rows)

    async def test_masked_upload_registers_public_scripts_row_when_assessment_exists(self):
        self.assessments["asm-owned-by-silva"] = {
            "assessment_id": "asm-owned-by-silva",
            "teacher_id": "uid-silva",
        }
        payload = {
            "assessmentId": "asm-owned-by-silva",
            "scriptId": "scr-abc123",
            "pageNumber": 1,
            "maskStatus": "MASKED",
            "mimeType": "image/jpeg",
            "base64Data": self.jpeg_b64,
        }

        # First page upload inserts into public.scripts and returns scriptId
        res1 = await self.client.put(
            "/api/v1/module1/scripts/SCR-7F3A/images/img-p1/masked",
            json=payload,
            headers=self.token("TEACHER", "dr.silva"),
        )
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(res1.json()["scriptId"], "scr-abc123")
        self.assertEqual(
            self.scripts["scr-abc123"],
            {
                "script_id": "scr-abc123",
                "assessment_id": "asm-owned-by-silva",
                "uploaded_by": "uid-silva",
                "pseudonym_code": "SCR-7F3A",
                "upload_status": "PROCESSING",
            },
        )

        # Second page upload reuses the row and preserves existing student_id
        self.scripts["scr-abc123"]["student_id"] = "student-uuid-1"
        res2 = await self.client.put(
            "/api/v1/module1/scripts/SCR-7F3A/images/img-p2/masked",
            json={**payload, "pageNumber": 2},
            headers=self.token("TEACHER", "dr.silva"),
        )
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.json()["scriptId"], "scr-abc123")
        self.assertEqual(self.scripts["scr-abc123"]["student_id"], "student-uuid-1")

        # Conflicting scriptId for the same (assessment_id, pseudonym_code) returns 409 without uploading object
        res_dup_code = await self.client.put(
            "/api/v1/module1/scripts/SCR-7F3A/images/img-p3/masked",
            json={**payload, "scriptId": "scr-different", "pageNumber": 3},
            headers=self.token("TEACHER", "dr.silva"),
        )
        self.assertEqual(res_dup_code.status_code, 409)
        self.assertNotIn("img-p3", self.index_rows)

        # Reusing scriptId under a different script_code returns 409
        res_diff_code = await self.client.put(
            "/api/v1/module1/scripts/SCR-OTHER/images/img-p4/masked",
            json={**payload, "pageNumber": 1},
            headers=self.token("TEACHER", "dr.silva"),
        )
        self.assertEqual(res_diff_code.status_code, 409)
        self.assertNotIn("img-p4", self.index_rows)

        # Another teacher cannot attach an image to dr.silva's assessment / script
        res_other_teacher = await self.client.put(
            "/api/v1/module1/scripts/SCR-7F3A/images/img-p5/masked",
            json={**payload, "pageNumber": 3},
            headers=self.token("TEACHER", "teacher.02"),
        )
        self.assertEqual(res_other_teacher.status_code, 403)
        self.assertNotIn("img-p5", self.index_rows)

        # Pre-approval upload (no public.assessments row yet) succeeds with scriptId=None and skips public.scripts
        res_pre = await self.client.put(
            "/api/v1/module1/scripts/SCR-PRE/images/img-pre/masked",
            json={**payload, "assessmentId": "asm-unapproved-99", "scriptId": "scr-pre-1"},
            headers=self.token("TEACHER", "dr.silva"),
        )
        self.assertEqual(res_pre.status_code, 200)
        self.assertIsNone(res_pre.json()["scriptId"])
        self.assertNotIn("scr-pre-1", self.scripts)
        self.assertIn("img-pre", self.index_rows)

        # Reusing existing scriptId under a different assessment returns 409
        self.assessments["asm-other-silva"] = {
            "assessment_id": "asm-other-silva",
            "teacher_id": "uid-silva",
        }
        res_diff_asm = await self.client.put(
            "/api/v1/module1/scripts/SCR-7F3A/images/img-p6/masked",
            json={**payload, "assessmentId": "asm-other-silva"},
            headers=self.token("TEACHER", "dr.silva"),
        )
        self.assertEqual(res_diff_asm.status_code, 409)
        self.assertNotIn("img-p6", self.index_rows)

    async def test_save_approved_answer_persists_to_supabase_and_satisfies_module4_reader(self):
        from app.services.feedback.supabase_sources import SupabaseFeedbackSources

        self.users["dr.silva"]["role"] = "TEACHER"
        self.assessments["asm-mid-2026"] = {
            "assessment_id": "asm-mid-2026",
            "teacher_id": "uid-silva",
        }
        self.questions["m2q-q1"] = {
            "question_id": "m2q-q1",
            "assessment_id": "asm-mid-2026",
            "external_question_id": "q1",
            "archived_at": None,
        }
        self.questions["m2q-q2"] = {
            "question_id": "m2q-q2",
            "assessment_id": "asm-mid-2026",
            "external_question_id": "q2",
            "archived_at": None,
        }
        self.rubrics["rub-q1-v1"] = {
            "rubric_id": "rub-q1-v1",
            "question_id": "m2q-q1",
            "version": 1,
            "approval_status": "APPROVED",
            "approved_snapshot": {"criteria": [{"id": "C1"}]},
        }
        self.scripts["scr-my2q0snc594f"] = {
            "script_id": "scr-my2q0snc594f",
            "assessment_id": "asm-mid-2026",
            "uploaded_by": "uid-silva",
            "pseudonym_code": "SCR-D0C9",
            "upload_status": "PROCESSING",
        }

        payload = {
            "assessmentId": "asm-mid-2026",
            "scriptId": "scr-my2q0snc594f",
            "scriptCode": "SCR-D0C9",
            "questionId": "q1",
            "transcriptVersion": 1,
            "approvedText": "Encapsulation bundles data and methods inside a class.",
            "blankConfirmed": False,
            "ocrConfidence": "HIGH",
            "evidence": [
                {
                    "span_id": "L1-S1",
                    "text": "Encapsulation bundles data and methods inside a class.",
                    "page_number": 1,
                    "region_id": "reg-q1-p1",
                    "bbox": {"x": 5, "y": 10, "width": 80, "height": 20},
                }
            ],
        }

        # 1. Saving Q1 inserts public.answers and advances script status PROCESSING -> EXTRACTED
        res = await self.client.put(
            "/api/v1/module1/answers/ans-d0c9-q1/approved",
            json=payload,
            headers=self.token("TEACHER", "dr.silva"),
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["answerId"], "ans-d0c9-q1")
        self.assertEqual(body["storedQuestionId"], "m2q-q1")
        self.assertEqual(body["scriptUploadStatus"], "EXTRACTED")
        self.assertEqual(self.scripts["scr-my2q0snc594f"]["upload_status"], "EXTRACTED")
        stored = self.answers["ans-d0c9-q1"]
        self.assertEqual(stored["approval_status"], "APPROVED")
        self.assertEqual(stored["approved_by"], "uid-silva")
        self.assertEqual(stored["review_flags"], [])
        self.assertEqual(stored["transcript_version"], 1)
        self.assertEqual(stored["evidence_spans"][0]["span_id"], "L1-S1")

        # 2. Directly prove Module 4's SupabaseFeedbackSources accepts the saved row!
        async with httpx.AsyncClient(transport=self.transport) as reader_client:
            sources = SupabaseFeedbackSources(
                "https://storage.example",
                "test-service-key",
                http_client=reader_client,
            )
            scope = await sources.resolve_answer_scope(
                assessment_id="asm-mid-2026",
                question_id="q1",
                answer_id="ans-d0c9-q1",
                teacher_username="dr.silva",
            )
            self.assertIsNotNone(scope)
            assert scope is not None
            self.assertEqual(scope.script_code, "SCR-D0C9")
            self.assertEqual(scope.rubric_id, "rub-q1-v1")
            self.assertEqual(scope.transcript_version, 1)

            transcript = await sources.read_approved_transcript(
                scope,
                teacher=SessionUserSchema(username="dr.silva", displayName="Dr. Silva", role="TEACHER"),
            )
            self.assertIsNotNone(transcript)
            assert transcript is not None
            self.assertEqual(transcript.text, payload["approvedText"])
            self.assertEqual(transcript.evidence_spans[0].span_id, "L1-S1")
            self.assertEqual(transcript.evidence_spans[0].region_id, "reg-q1-p1")
            self.assertEqual(transcript.evidence_spans[0].page_number, 1)

        # 3. M1-06 re-approval (v2) updates the existing row in place
        res_v2 = await self.client.put(
            "/api/v1/module1/answers/ans-d0c9-q1-alt/approved",
            json={**payload, "transcriptVersion": 2, "approvedText": "Updated approved transcript v2."},
            headers=self.token("TEACHER", "dr.silva"),
        )
        self.assertEqual(res_v2.status_code, 200, res_v2.text)
        self.assertEqual(res_v2.json()["answerId"], "ans-d0c9-q1")
        self.assertEqual(self.answers["ans-d0c9-q1"]["transcript_version"], 2)

        # 4. Approving Q2 (last active question) advances script status EXTRACTED -> PROCESSED
        res_q2 = await self.client.put(
            "/api/v1/module1/answers/ans-d0c9-q2/approved",
            json={**payload, "questionId": "q2"},
            headers=self.token("TEACHER", "dr.silva"),
        )
        self.assertEqual(res_q2.status_code, 200, res_q2.text)
        self.assertEqual(res_q2.json()["scriptUploadStatus"], "PROCESSED")
        self.assertEqual(self.scripts["scr-my2q0snc594f"]["upload_status"], "PROCESSED")

        # 5. Guardrails: cross-teacher 403, missing rubric/question 409, empty non-blank text 422
        self.assertEqual(
            (await self.client.put(
                "/api/v1/module1/answers/ans-d0c9-q1/approved",
                json=payload,
                headers=self.token("TEACHER", "teacher.02"),
            )).status_code,
            403,
        )
        self.assertEqual(
            (await self.client.put(
                "/api/v1/module1/answers/ans-d0c9-q9/approved",
                json={**payload, "questionId": "q9"},
                headers=self.token("TEACHER", "dr.silva"),
            )).status_code,
            409,
        )
        self.assertEqual(
            (await self.client.put(
                "/api/v1/module1/answers/ans-d0c9-empty/approved",
                json={**payload, "approvedText": "   ", "blankConfirmed": False},
                headers=self.token("TEACHER", "dr.silva"),
            )).status_code,
            422,
        )
