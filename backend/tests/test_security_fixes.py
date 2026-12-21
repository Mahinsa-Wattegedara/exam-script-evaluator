import json
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from app.main import app
from app.schemas.auth import RegisterRequestSchema, SessionUserSchema
from app.services.auth.crypto_service import encrypt_aes256, hash_password, sign_session_jwt
from app.services.storage.script_storage import BUCKET
from app.services.auth.supabase_auth import (
    GENERIC_RESET_MESSAGE,
    authenticate_with_supabase,
    register_user_in_supabase,
    request_password_reset,
)
from test_answer_ready_contract import sample_contract
from test_rubric_draft import draft
from test_script_storage import _sample_jpeg_b64


class SessionValidationAndOwnershipTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(
            os.environ,
            {
                "AUTH_JWT_SECRET": "test-only-security-signing-secret-at-least-32-bytes",
                "DATA_AES256_KEY": "test-only-aes256-identity-key-32",
                "SUPABASE_URL": "https://supabase.example",
                "SUPABASE_SERVICE_ROLE_KEY": "test-service-key",
            },
        )
        self.env.start()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self):
        await self.client.aclose()
        self.env.stop()

    def _mock_auth_client(self, users_by_username: dict[str, dict], assessments_by_id: dict[str, dict] | None = None):
        assessments_by_id = assessments_by_id or {}
        created_users: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/rest/v1/app_users":
                if request.method == "GET":
                    eq_user = request.url.params.get("username")
                    if eq_user and eq_user.startswith("eq."):
                        uname = eq_user[3:]
                        row = users_by_username.get(uname)
                        return httpx.Response(200, json=[dict(row)] if row else [])
                    or_param = request.url.params.get("or") or ""
                    # Simulate PostgREST ilike matching (honoring backslash-escaped wildcards)
                    matches = []
                    for row in users_by_username.values():
                        u_low = str(row.get("username", "")).lower()
                        e_low = str(row.get("email", "")).lower()
                        if f"username.ilike.{row['username']}" in or_param or u_low in or_param.lower() or e_low in or_param.lower():
                            # Return candidates; register_user_in_supabase verifies exact .lower()
                            matches.append(dict(row))
                    return httpx.Response(200, json=matches)
                if request.method == "POST":
                    body = json.loads(request.content)
                    body["user_id"] = f"uid-{len(created_users) + 1}"
                    created_users.append(body)
                    users_by_username[body["username"]] = body
                    return httpx.Response(201, json=[body])
            if path == "/rest/v1/assessments" and request.method == "GET":
                eq_asm = request.url.params.get("assessment_id")
                if eq_asm and eq_asm.startswith("eq."):
                    row = assessments_by_id.get(eq_asm[3:])
                    return httpx.Response(200, json=[dict(row)] if row else [])
                return httpx.Response(200, json=[])
            if path in ("/rest/v1/teachers", "/rest/v1/students", "/rest/v1/project_admins") and request.method == "POST":
                return httpx.Response(201, json=[])
            return httpx.Response(404, json={"message": f"Unexpected {request.method} {path}"})

        real_async_client = httpx.AsyncClient
        transport = httpx.MockTransport(handler)
        return (
            patch(
                "app.services.auth.supabase_auth.httpx.AsyncClient",
                side_effect=lambda *args, **kwargs: real_async_client(transport=transport),
            ),
            created_users,
        )

    async def test_session_endpoint_validates_active_role_and_refreshes_db_identity(self):
        users = {
            "dr.silva": {
                "user_id": "a1111111-1111-1111-1111-111111111111",
                "username": "dr.silva",
                "display_name": "Dr. S. Silva (DB)",
                "role": "TEACHER",
                "is_active": True,
                "encrypted_student_id": None,
                "encrypted_pseudonym": None,
            },
            "245001K": {
                "user_id": "b2222222-2222-2222-2222-222222222222",
                "username": "245001K",
                "display_name": "Kasun Jayawardena",
                "role": "STUDENT",
                "is_active": True,
                "encrypted_student_id": encrypt_aes256("245001K"),
                "encrypted_pseudonym": encrypt_aes256("SCR-7F3A"),
            },
            "admin": {
                "user_id": "d4444444-4444-4444-4444-444444444444",
                "username": "admin",
                "display_name": "Project Admin",
                "role": "ADMIN",
                "is_active": True,
                "encrypted_student_id": None,
                "encrypted_pseudonym": None,
            },
        }
        patcher, _ = self._mock_auth_client(users)
        with patcher:
            # 1. Demo accounts succeed & refresh DB-derived displayName / studentId / pseudonymousCode
            stale_student_tok = sign_session_jwt(
                SessionUserSchema(
                    username="245001K",
                    displayName="Stale Name",
                    role="STUDENT",
                    studentId="SPOOFED",
                    pseudonymousCode="SCR-FAKE",
                )
            )
            res = await self.client.post("/api/v1/auth/session", json={"token": stale_student_tok})
            self.assertEqual(res.status_code, 200)
            body = res.json()
            self.assertTrue(body["authenticated"])
            self.assertEqual(body["user"]["displayName"], "Kasun Jayawardena")
            self.assertEqual(body["user"]["studentId"], "245001K")
            self.assertEqual(body["user"]["pseudonymousCode"], "SCR-7F3A")

            teacher_tok = sign_session_jwt(SessionUserSchema(username="dr.silva", displayName="Dr. Silva", role="TEACHER"))
            res_t = await self.client.post("/api/v1/auth/session", json={"token": teacher_tok})
            self.assertTrue(res_t.json()["authenticated"])
            self.assertEqual(res_t.json()["user"]["displayName"], "Dr. S. Silva (DB)")

            admin_tok = sign_session_jwt(SessionUserSchema(username="admin", displayName="Admin", role="ADMIN"))
            res_a = await self.client.post("/api/v1/auth/session", json={"token": admin_tok})
            self.assertTrue(res_a.json()["authenticated"])

            # 2. Deactivated user rejected on both /api/v1/auth/session and API routes
            users["dr.silva"]["is_active"] = False
            res_deact = await self.client.post("/api/v1/auth/session", json={"token": teacher_tok})
            self.assertFalse(res_deact.json()["authenticated"])
            self.assertIsNone(res_deact.json()["user"])
            res_api = await self.client.post(
                "/api/v1/module1/contract/validate",
                headers={"Authorization": f"Bearer {teacher_tok}"},
                json=sample_contract(),
            )
            self.assertEqual(res_api.status_code, 401)

            # 3. Role mismatch in DB rejected (JWT says ADMIN, DB says TEACHER)
            users["admin"]["role"] = "TEACHER"
            res_role = await self.client.post("/api/v1/auth/session", json={"token": admin_tok})
            self.assertFalse(res_role.json()["authenticated"])
            res_admin_api = await self.client.post(
                "/api/v1/admin/agent-demo/simulations",
                headers={"Authorization": f"Bearer {admin_tok}"},
                json={"scenario_id": "agreement_clean", "ablation_mode": "no_exchange"},
            )
            self.assertEqual(res_admin_api.status_code, 401)

            # 4. Unknown user rejected
            ghost_tok = sign_session_jwt(SessionUserSchema(username="ghost.user", displayName="Ghost", role="TEACHER"))
            self.assertFalse((await self.client.post("/api/v1/auth/session", json={"token": ghost_tok})).json()["authenticated"])

        # 5. Missing DB config fails closed (authenticated=False on /session, 503 on protected routes)
        with patch.dict(os.environ, {"SUPABASE_URL": "", "SUPABASE_SERVICE_ROLE_KEY": "", "NEXT_PUBLIC_SUPABASE_URL": "", "SUPABASE_SECRET_KEY": ""}):
            res_unconf_sess = await self.client.post("/api/v1/auth/session", json={"token": teacher_tok})
            self.assertFalse(res_unconf_sess.json()["authenticated"])
            res_unconf_api = await self.client.post(
                "/api/v1/module1/contract/validate",
                headers={"Authorization": f"Bearer {teacher_tok}"},
                json=sample_contract(),
            )
            self.assertEqual(res_unconf_api.status_code, 503)

    async def test_newly_protected_endpoints_enforce_roles_and_assessment_ownership(self):
        users = {
            "dr.silva": {"user_id": "uid-silva", "username": "dr.silva", "display_name": "Dr. Silva", "role": "TEACHER", "is_active": True},
            "teacher.two": {"user_id": "uid-t2", "username": "teacher.two", "display_name": "Teacher Two", "role": "TEACHER", "is_active": True},
            "245001K": {"user_id": "uid-stu", "username": "245001K", "display_name": "Kasun", "role": "STUDENT", "is_active": True},
            "admin": {"user_id": "uid-adm", "username": "admin", "display_name": "Admin", "role": "ADMIN", "is_active": True},
        }
        assessments = {
            "asm-owned-by-silva": {"assessment_id": "asm-owned-by-silva", "teacher_id": "uid-silva"},
        }
        silva_tok = sign_session_jwt(SessionUserSchema(username="dr.silva", displayName="Dr. Silva", role="TEACHER"))
        t2_tok = sign_session_jwt(SessionUserSchema(username="teacher.two", displayName="Teacher Two", role="TEACHER"))
        student_tok = sign_session_jwt(SessionUserSchema(username="245001K", displayName="Kasun", role="STUDENT"))
        admin_tok = sign_session_jwt(SessionUserSchema(username="admin", displayName="Admin", role="ADMIN"))

        patcher, _ = self._mock_auth_client(users, assessments)
        store = Mock()
        store.create_run = AsyncMock()
        store.insert_message = AsyncMock()
        store.complete_run = AsyncMock()
        store.fail_run = AsyncMock()
        with (
            patcher,
            patch("app.main.review_configured", return_value=False),
            patch("app.main.AgentDemoStore", return_value=store),
        ):
            # 1. draft-from-script: unauthenticated -> 401, student -> 403 even when review_configured() is False
            draft_body = {"text": "Q1. Define encapsulation [2 marks]", "assessmentId": "asm-owned-by-silva"}
            self.assertEqual((await self.client.post("/api/v1/module2/rubric/draft-from-script", json=draft_body)).status_code, 401)
            self.assertEqual(
                (await self.client.post("/api/v1/module2/rubric/draft-from-script", json=draft_body, headers={"Authorization": f"Bearer {student_tok}"})).status_code,
                403,
            )
            # Another teacher cannot draft against dr.silva's existing assessment
            res_other = await self.client.post(
                "/api/v1/module2/rubric/draft-from-script",
                json=draft_body,
                headers={"Authorization": f"Bearer {t2_tok}"},
            )
            self.assertEqual(res_other.status_code, 403)

            # Owner teacher succeeds; and any teacher succeeds when assessmentId doesn't exist yet (e.g., asm-mid-2026)
            with patch("app.main.create_rubric_draft", new_callable=AsyncMock) as mock_draft, patch(
                "app.main.save_marking_scheme_source", new_callable=AsyncMock, side_effect=lambda payload, _username: payload
            ) as mock_save:
                from app.schemas.module2 import RubricDraftResponse
                mock_draft.return_value = RubricDraftResponse(
                    questions=draft()["questions"],
                    transcript="Q1. Define encapsulation [2 marks]",
                    rubricModel="test-model",
                )
                ok_owner = await self.client.post(
                    "/api/v1/module2/rubric/draft-from-script",
                    json=draft_body,
                    headers={"Authorization": f"Bearer {silva_tok}"},
                )
                self.assertEqual(ok_owner.status_code, 200)
                ok_new_asm = await self.client.post(
                    "/api/v1/module2/rubric/draft-from-script",
                    json={"text": "Q1. Define encapsulation [2 marks]", "assessmentId": "asm-mid-2026"},
                    headers={"Authorization": f"Bearer {t2_tok}"},
                )
                self.assertEqual(ok_new_asm.status_code, 200)
                self.assertEqual(mock_save.await_count, 2)

            # 2. contract/validate requires TEACHER
            contract_json = sample_contract()
            self.assertEqual((await self.client.post("/api/v1/module1/contract/validate", json=contract_json)).status_code, 401)
            self.assertEqual(
                (await self.client.post("/api/v1/module1/contract/validate", json=contract_json, headers={"Authorization": f"Bearer {student_tok}"})).status_code,
                403,
            )
            self.assertEqual(
                (await self.client.post("/api/v1/module1/contract/validate", json=contract_json, headers={"Authorization": f"Bearer {admin_tok}"})).status_code,
                403,
            )
            self.assertEqual(
                (await self.client.post("/api/v1/module1/contract/validate", json=contract_json, headers={"Authorization": f"Bearer {silva_tok}"})).status_code,
                200,
            )

            # 3. ocr/structured requires TEACHER
            ocr_json = {
                "regions": [{
                    "questionId": "q1",
                    "questionNumber": "Q1",
                    "pageNumber": 1,
                    "mimeType": "image/jpeg",
                    "base64Data": _sample_jpeg_b64(),
                }]
            }
            self.assertEqual((await self.client.post("/api/v1/module1/ocr/structured", json=ocr_json)).status_code, 401)
            self.assertEqual(
                (await self.client.post("/api/v1/module1/ocr/structured", json=ocr_json, headers={"Authorization": f"Bearer {student_tok}"})).status_code,
                403,
            )

            # 4. agent-demo/simulations requires ADMIN
            sim_json = {"scenario_id": "agreement_clean", "ablation_mode": "no_exchange"}
            self.assertEqual((await self.client.post("/api/v1/admin/agent-demo/simulations", json=sim_json)).status_code, 401)
            self.assertEqual(
                (await self.client.post("/api/v1/admin/agent-demo/simulations", json=sim_json, headers={"Authorization": f"Bearer {silva_tok}"})).status_code,
                403,
            )
            self.assertEqual(
                (await self.client.post("/api/v1/admin/agent-demo/simulations", json=sim_json, headers={"Authorization": f"Bearer {student_tok}"})).status_code,
                403,
            )
            self.assertEqual(
                (await self.client.post("/api/v1/admin/agent-demo/simulations", json=sim_json, headers={"Authorization": f"Bearer {admin_tok}"})).status_code,
                200,
            )

    async def test_student_registration_blocks_identity_spoofing_and_case_collisions(self):
        users = {
            "245001K": {"user_id": "uid-demo-stu", "username": "245001K", "email": "245001k@uom.lk", "role": "STUDENT", "is_active": True},
            "existing.stu": {"user_id": "uid-ex", "username": "existing.stu", "email": "existing.stu@uom.lk", "role": "STUDENT", "is_active": True},
        }
        patcher, created_users = self._mock_auth_client(users)
        with patcher:
            # 1. Protected demo username rejected case-insensitively
            for demo_name in ("DR.SILVA", "245001k", "Admin"):
                res_demo = await self.client.post(
                    "/api/v1/auth/register",
                    json={"username": demo_name, "password": "Password!123", "role": "STUDENT"},
                )
                self.assertEqual(res_demo.status_code, 400)

            # 2. Client-supplied pseudonymousCode rejected
            res_pseudo = await self.client.post(
                "/api/v1/auth/register",
                json={
                    "username": "245099X",
                    "password": "Password!123",
                    "role": "STUDENT",
                    "pseudonymousCode": "SCR-7F3A",
                },
            )
            self.assertEqual(res_pseudo.status_code, 400)

            # 3. Mismatched studentId rejected (cannot claim 245001K)
            res_spoof = await self.client.post(
                "/api/v1/auth/register",
                json={
                    "username": "245099X",
                    "password": "Password!123",
                    "role": "STUDENT",
                    "studentId": "245001K",
                },
            )
            self.assertEqual(res_spoof.status_code, 400)

            # 4. Case-insensitive existing username collision rejected
            res_case = await self.client.post(
                "/api/v1/auth/register",
                json={"username": "Existing.Stu", "password": "Password!123", "role": "STUDENT"},
            )
            self.assertEqual(res_case.status_code, 400)

            # 5. Wildcard characters in username do not trigger false collision
            res_wild = await self.client.post(
                "/api/v1/auth/register",
                json={"username": "existing_stu", "password": "Password!123", "role": "STUDENT"},
            )
            self.assertEqual(res_wild.status_code, 200, res_wild.text)
            body_wild = res_wild.json()
            self.assertTrue(body_wild["ok"])
            self.assertEqual(body_wild["user"]["studentId"], "existing_stu")
            self.assertIsNone(body_wild["user"]["pseudonymousCode"])

            # 6. Normal student registration derives studentId from username and keeps pseudonym None
            res_ok = await self.client.post(
                "/api/v1/auth/register",
                json={"username": "245099X", "password": "Password!123", "role": "STUDENT", "displayName": "Student 99"},
            )
            self.assertEqual(res_ok.status_code, 200, res_ok.text)
            self.assertEqual(res_ok.json()["user"]["studentId"], "245099X")
            self.assertIsNone(res_ok.json()["user"]["pseudonymousCode"])
            self.assertTrue(any(u["username"] == "245099X" and u["encrypted_pseudonym"] is None for u in created_users))

            # 7. Second seeded student demo username 245017P is also protected case-insensitively
            for demo_245017 in ("245017p", "245017P"):
                res_245017 = await self.client.post(
                    "/api/v1/auth/register",
                    json={"username": demo_245017, "password": "Password!123", "role": "STUDENT"},
                )
                self.assertEqual(res_245017.status_code, 400)

    async def test_upload_masked_enforces_existing_assessment_ownership_end_to_end(self):
        users = {
            "dr.silva": {"user_id": "uid-silva", "username": "dr.silva", "display_name": "Dr. Silva", "role": "TEACHER", "is_active": True},
            "teacher.two": {"user_id": "uid-t2", "username": "teacher.two", "display_name": "Teacher Two", "role": "TEACHER", "is_active": True},
        }
        assessments = {
            "asm-owned-by-silva": {"assessment_id": "asm-owned-by-silva", "teacher_id": "uid-silva"},
        }
        script_files: dict[str, dict] = {}
        stored_objects: dict[str, bytes] = {}

        def combined_handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/rest/v1/app_users" and request.method == "GET":
                eq_user = request.url.params.get("username")
                uname = eq_user[3:] if eq_user and eq_user.startswith("eq.") else ""
                row = users.get(uname)
                return httpx.Response(200, json=[dict(row)] if row else [])
            if path == "/rest/v1/assessments" and request.method == "GET":
                eq_asm = request.url.params.get("assessment_id")
                asm_id = eq_asm[3:] if eq_asm and eq_asm.startswith("eq.") else ""
                row = assessments.get(asm_id)
                return httpx.Response(200, json=[dict(row)] if row else [])
            if path == "/rest/v1/module1_script_files":
                if request.method == "GET":
                    eq_img = request.url.params.get("image_id")
                    if eq_img and eq_img.startswith("eq."):
                        row = script_files.get(eq_img[3:])
                        return httpx.Response(200, json=[dict(row)] if row else [])
                    eq_sc = request.url.params.get("script_code")
                    if eq_sc and eq_sc.startswith("eq."):
                        sc = eq_sc[3:]
                        return httpx.Response(200, json=[dict(r) for r in script_files.values() if r.get("script_code") == sc])
                    return httpx.Response(200, json=[])
                if request.method == "POST":
                    row = json.loads(request.content)
                    script_files[row["image_id"]] = row
                    return httpx.Response(201, json=[row])
            if path.startswith(f"/storage/v1/object/{BUCKET}/") and request.method == "POST":
                obj_path = path.split(f"/storage/v1/object/{BUCKET}/", 1)[1]
                stored_objects[obj_path] = request.content
                return httpx.Response(200, json={"Key": f"{BUCKET}/{obj_path}"})
            return httpx.Response(404, json={"message": f"Unexpected {request.method} {path}"})

        real_async_client = httpx.AsyncClient
        transport = httpx.MockTransport(combined_handler)
        silva_tok = sign_session_jwt(SessionUserSchema(username="dr.silva", displayName="Dr. Silva", role="TEACHER"))
        t2_tok = sign_session_jwt(SessionUserSchema(username="teacher.two", displayName="Teacher Two", role="TEACHER"))
        payload = {
            "assessmentId": "asm-owned-by-silva",
            "pageNumber": 1,
            "maskStatus": "MASKED",
            "mimeType": "image/jpeg",
            "base64Data": _sample_jpeg_b64(),
        }

        with patch(
            "app.services.auth.supabase_auth.httpx.AsyncClient",
            side_effect=lambda *args, **kwargs: real_async_client(transport=transport),
        ), patch(
            "app.routes.script_storage.httpx.AsyncClient",
            side_effect=lambda *args, **kwargs: real_async_client(transport=transport),
        ):
            # teacher.two cannot upload a new script/image into dr.silva's existing assessment
            res_forbidden = await self.client.put(
                "/api/v1/module1/scripts/SCR-T2NEW/images/img-t2new/masked",
                json=payload,
                headers={"Authorization": f"Bearer {t2_tok}"},
            )
            self.assertEqual(res_forbidden.status_code, 403)
            self.assertNotIn("img-t2new", script_files)
            self.assertEqual(stored_objects, {})

            # dr.silva succeeds on their own assessment
            res_owner = await self.client.put(
                "/api/v1/module1/scripts/SCR-SNEW/images/img-snew/masked",
                json=payload,
                headers={"Authorization": f"Bearer {silva_tok}"},
            )
            self.assertEqual(res_owner.status_code, 200)
            self.assertIn("img-snew", script_files)

            # teacher.two succeeds on unpersisted demo assessmentId (e.g., asm-mid-2026)
            res_demo = await self.client.put(
                "/api/v1/module1/scripts/SCR-DEMO/images/img-demo/masked",
                json={**payload, "assessmentId": "asm-mid-2026"},
                headers={"Authorization": f"Bearer {t2_tok}"},
            )
            self.assertEqual(res_demo.status_code, 200)
            self.assertIn("img-demo", script_files)

    async def test_defense_in_depth_admin_register_protected_demo_and_ilike_wildcards(self):
        # 1. Direct Python call to register_user_in_supabase rejects role == "ADMIN"
        ok_adm, u_adm, tok_adm, err_adm = await register_user_in_supabase(
            RegisterRequestSchema(username="rogue.admin", password="Password!123", role="ADMIN")
        )
        self.assertFalse(ok_adm)
        self.assertIsNone(u_adm)
        self.assertIsNone(tok_adm)
        self.assertIn("administrator", (err_adm or "").lower())

        # 2. Protected demo 245017P is rejected on forgot-password too
        for ident in ("245017p", "245017P", "245017p@uom.lk"):
            res_fp = await self.client.post("/api/v1/auth/forgot-password", json={"identifier": ident})
            self.assertEqual(res_fp.status_code, 400)
            self.assertIn("demonstration", res_fp.json()["error"].lower())

        # 3. Escaped ilike wildcards + exact Python match in login & forgot-password
        captured_urls: list[str] = []
        victim_row = {
            "user_id": "uid-victim",
            "username": "victim.user",
            "email": "victim@uom.lk",
            "display_name": "Victim",
            "role": "TEACHER",
            "is_active": True,
            "password_hash": hash_password("VictimPass!123"),
        }

        def permissive_handler(request: httpx.Request) -> httpx.Response:
            captured_urls.append(str(request.url))
            return httpx.Response(200, json=[dict(victim_row)])

        real_async_client = httpx.AsyncClient
        transport = httpx.MockTransport(permissive_handler)
        with patch(
            "app.services.auth.supabase_auth.httpx.AsyncClient",
            side_effect=lambda *args, **kwargs: real_async_client(transport=transport),
        ), patch(
            "app.services.auth.supabase_auth.send_password_reset_email",
            new_callable=AsyncMock,
        ) as mock_send_email:
            for wild, expected_enc in (("%", "%5C%25"), ("_", "%5C_"), ("a\\b", "a%5C%5Cb")):
                captured_urls.clear()
                ok_reset, msg_reset, err_reset = await request_password_reset(wild)
                self.assertTrue(ok_reset)
                self.assertEqual(msg_reset, GENERIC_RESET_MESSAGE)
                self.assertIsNone(err_reset)
                self.assertEqual(len(captured_urls), 1)
                self.assertIn(expected_enc, captured_urls[0])
                mock_send_email.assert_not_called()

                captured_urls.clear()
                ok_login, u_login, tok_login, err_login = await authenticate_with_supabase(
                    wild, "VictimPass!123", "TEACHER"
                )
                self.assertFalse(ok_login)
                self.assertIsNone(u_login)
                self.assertIsNone(tok_login)
                self.assertEqual(err_login, "Invalid username or password.")
                self.assertEqual(len(captured_urls), 1)
                self.assertIn(expected_enc, captured_urls[0])

    async def test_teacher_self_registration_and_forgot_password_blocked_admin_manages_teachers(self):
        # 1. Public self-registration for TEACHER returns 403
        reg_teacher = await self.client.post(
            "/api/v1/auth/register",
            json={"username": "self.teacher", "email": "self@uom.lk", "password": "Password!123", "role": "TEACHER"},
        )
        self.assertEqual(reg_teacher.status_code, 403)
        self.assertIn("teacher", reg_teacher.json()["error"].lower())

        users: dict[str, dict] = {
            "admin.01": {
                "user_id": "uid-admin-01",
                "username": "admin.01",
                "email": "admin01@uom.lk",
                "display_name": "Admin 01",
                "role": "ADMIN",
                "is_active": True,
                "password_hash": hash_password("AdminPass!1"),
            },
            "teacher.01": {
                "user_id": "uid-teacher-01",
                "username": "teacher.01",
                "email": "teacher01@uom.lk",
                "display_name": "Teacher 01",
                "role": "TEACHER",
                "is_active": True,
                "password_hash": hash_password("TeachPass!1"),
            },
            "dr.silva": {
                "user_id": "uid-demo-silva",
                "username": "dr.silva",
                "email": "dr.silva@uom.lk",
                "display_name": "Dr. S. Silva",
                "role": "TEACHER",
                "is_active": True,
                "password_hash": hash_password("Teacher@123"),
            },
        }
        teacher_subtypes: dict[str, dict] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/rest/v1/app_users":
                if request.method == "GET":
                    uname_q = request.url.params.get("username")
                    or_q = request.url.params.get("or")
                    role_q = request.url.params.get("role")
                    if uname_q and uname_q.startswith("eq."):
                        u = users.get(uname_q[3:])
                        return httpx.Response(200, json=[dict(u)] if u else [])
                    if role_q == "eq.TEACHER" and not or_q and not request.url.params.get("username.ilike"):
                        return httpx.Response(
                            200, json=[dict(v) for v in users.values() if v["role"] == "TEACHER"]
                        )
                    if or_q:
                        low = or_q.lower()
                        return httpx.Response(
                            200,
                            json=[
                                dict(v)
                                for v in users.values()
                                if v["username"].lower() in low or v["email"].lower() in low
                            ],
                        )
                    ilike_q = request.url.params.get("username.ilike")
                    if ilike_q:
                        clean = ilike_q.replace("\\", "").lower()
                        return httpx.Response(
                            200,
                            json=[dict(v) for v in users.values() if v["username"].lower() == clean and v["role"] == "TEACHER"],
                        )
                if request.method == "POST":
                    body = json.loads(request.content)
                    row = {"user_id": f"uid-{body['username']}", **body}
                    users[body["username"]] = row
                    return httpx.Response(201, json=[row])
                if request.method == "DELETE":
                    uid_q = (request.url.params.get("user_id") or "")[3:]
                    for k, v in list(users.items()):
                        if v["user_id"] == uid_q:
                            users.pop(k, None)
                    return httpx.Response(204)
            if path == "/rest/v1/teachers" and request.method == "POST":
                body = json.loads(request.content)
                teacher_subtypes[body["teacher_id"]] = body
                return httpx.Response(201, json=[body])
            return httpx.Response(404)

        real_async_client = httpx.AsyncClient
        transport = httpx.MockTransport(handler)
        admin_tok = sign_session_jwt(SessionUserSchema(username="admin.01", displayName="Admin 01", role="ADMIN"))
        teacher_tok = sign_session_jwt(SessionUserSchema(username="teacher.01", displayName="Teacher 01", role="TEACHER"))

        with patch(
            "app.services.auth.supabase_auth.httpx.AsyncClient",
            side_effect=lambda *args, **kwargs: real_async_client(transport=transport),
        ):
            # 2. Forgot password is rejected for non-demo TEACHER accounts
            fp_teacher = await self.client.post(
                "/api/v1/auth/forgot-password",
                json={"identifier": "teacher01@uom.lk"},
            )
            self.assertEqual(fp_teacher.status_code, 400)
            self.assertIn("system administrator", fp_teacher.json()["error"].lower())

            # 3. Non-admin cannot access /api/v1/admin/teachers
            forbidden_create = await self.client.post(
                "/api/v1/admin/teachers",
                json={"username": "dr.new", "email": "new@uom.lk", "password": "Password!123"},
                headers={"Authorization": f"Bearer {teacher_tok}"},
            )
            self.assertEqual(forbidden_create.status_code, 403)

            # 4. Admin can provision a TEACHER (propagating public.teachers subtype)
            created = await self.client.post(
                "/api/v1/admin/teachers",
                json={"username": "dr.perera", "email": "perera@uom.lk", "displayName": "Dr. K. Perera", "password": "Password!123"},
                headers={"Authorization": f"Bearer {admin_tok}"},
            )
            self.assertEqual(created.status_code, 200, created.text)
            self.assertEqual(created.json()["user"]["role"], "TEACHER")
            self.assertIn("uid-dr.perera", teacher_subtypes)

            # 5. Admin can list teachers and remove dr.perera, while dr.silva remains protected
            listed = await self.client.get(
                "/api/v1/admin/teachers",
                headers={"Authorization": f"Bearer {admin_tok}"},
            )
            self.assertEqual(listed.status_code, 200)
            usernames = {t["username"] for t in listed.json()["teachers"]}
            self.assertIn("dr.perera", usernames)

            prot_del = await self.client.delete(
                "/api/v1/admin/teachers/dr.silva",
                headers={"Authorization": f"Bearer {admin_tok}"},
            )
            self.assertEqual(prot_del.status_code, 400)

            ok_del = await self.client.delete(
                "/api/v1/admin/teachers/dr.perera",
                headers={"Authorization": f"Bearer {admin_tok}"},
            )
            self.assertEqual(ok_del.status_code, 200)
            self.assertNotIn("dr.perera", users)

    async def test_login_role_mismatch_returns_generic_invalid_credentials_error(self):
        admin_row = {
            "user_id": "uid-admin",
            "username": "admin",
            "email": "admin@uom.lk",
            "display_name": "System Administrator",
            "role": "ADMIN",
            "is_active": True,
            "password_hash": hash_password("Admin@123"),
        }

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/rest/v1/app_users" and request.method == "GET":
                return httpx.Response(200, json=[dict(admin_row)])
            return httpx.Response(404)

        real_async_client = httpx.AsyncClient
        transport = httpx.MockTransport(handler)
        with patch(
            "app.services.auth.supabase_auth.httpx.AsyncClient",
            side_effect=lambda *args, **kwargs: real_async_client(transport=transport),
        ):
            ok, user, token, err = await authenticate_with_supabase("admin", "Admin@123", "TEACHER")
            self.assertFalse(ok)
            self.assertIsNone(user)
            self.assertIsNone(token)
            self.assertEqual(err, "Invalid username or password.")
            self.assertNotIn("ADMIN", err)
            self.assertNotIn("TEACHER", err)
            self.assertNotIn("admin", err.lower())


if __name__ == "__main__":
    unittest.main()
