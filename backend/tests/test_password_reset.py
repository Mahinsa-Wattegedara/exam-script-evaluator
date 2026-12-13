import asyncio
import json
import os
import unittest
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

import httpx
import jwt

from app.main import app
from app.schemas.auth import RegisterRequestSchema, SessionUserSchema
from app.services.auth.email_service import resolve_reset_base_url
from app.services.auth.crypto_service import (
    _get_jwt_secret,
    hash_password,
    sign_password_reset_token,
    sign_session_jwt,
    verify_password,
    verify_password_reset_token,
    verify_session_jwt,
)
from app.services.auth.supabase_auth import authenticate_with_supabase, register_user_in_supabase


class PasswordResetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(
            os.environ,
            {
                "AUTH_JWT_SECRET": "test-only-auth-signing-secret-at-least-32-bytes",
                "SUPABASE_URL": "https://supabase.example",
                "SUPABASE_SERVICE_ROLE_KEY": "test-service-key",
                "RESEND_API_KEY": "re_test_dummy_key",
                "FRONTEND_URL": "https://scriptx-demo.vercel.app",
            },
        )
        self.env.start()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self):
        await self.client.aclose()
        self.env.stop()

    def test_reset_and_session_tokens_are_domain_separated(self):
        user = SessionUserSchema(username="alice.teacher", displayName="Alice", role="TEACHER")
        session_tok = sign_session_jwt(user)
        reset_tok = sign_password_reset_token("uid-1", "alice.teacher", hash_password("OriginalPass!1"))

        self.assertIsNotNone(verify_session_jwt(session_tok))
        self.assertIsNone(verify_password_reset_token(session_tok))
        self.assertIsNotNone(verify_password_reset_token(reset_tok))
        self.assertIsNone(verify_session_jwt(reset_tok))

    async def test_demo_accounts_are_protected(self):
        for ident in ("dr.silva", "245001K", "admin", "dr.silva@uom.lk"):
            res = await self.client.post(
                "/api/v1/auth/forgot-password",
                json={"identifier": ident},
            )
            self.assertEqual(res.status_code, 400)
            self.assertIn("demonstration", res.json()["error"].lower())

        # Direct token reset for a demo account is also blocked
        demo_tok = sign_password_reset_token("uid-demo", "dr.silva", hash_password("Teacher@123"))
        res2 = await self.client.post(
            "/api/v1/auth/reset-password",
            json={"token": demo_tok, "newPassword": "NewPassword!99"},
        )
        self.assertEqual(res2.status_code, 400)
        self.assertIn("demonstration", res2.json()["error"].lower())

    async def test_unknown_user_returns_generic_200_without_email(self):
        sent_calls = []

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def get(self, url, **kwargs):
                return httpx.Response(200, json=[])

            async def post(self, url, **kwargs):
                sent_calls.append(url)
                return httpx.Response(200, json={"id": "msg-1"})

        with patch("app.services.auth.supabase_auth.httpx.AsyncClient", FakeAsyncClient), patch(
            "app.services.auth.email_service.httpx.AsyncClient", FakeAsyncClient
        ):
            res = await self.client.post(
                "/api/v1/auth/forgot-password",
                json={"identifier": "nobody@example.com"},
            )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["ok"])
        self.assertEqual(sent_calls, [])

    async def test_full_forgot_and_single_use_reset_flow(self):
        user_row = {
            "user_id": "11111111-1111-1111-1111-111111111111",
            "username": "lecturer.perera",
            "email": "perera@example.com",
            "display_name": "K. Perera",
            "is_active": True,
            "password_hash": hash_password("OldPassword123"),
        }
        email_payloads = []

        class FakeHttpClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def get(self, url, **kwargs):
                return httpx.Response(200, json=[dict(user_row)])

            async def patch(self, url, **kwargs):
                qs = parse_qs(urlparse(url).query)
                uid_filter = (qs.get("user_id") or [""])[0]
                active_filter = (qs.get("is_active") or [""])[0]
                hash_filter = (qs.get("password_hash") or [""])[0]
                if (
                    uid_filter != f"eq.{user_row['user_id']}"
                    or active_filter != "eq.true"
                    or hash_filter != f"eq.{user_row['password_hash']}"
                ):
                    return httpx.Response(200, json=[])
                body = kwargs.get("json") or {}
                user_row["password_hash"] = body["password_hash"]
                return httpx.Response(200, json=[dict(user_row)])

            async def post(self, url, **kwargs):
                email_payloads.append(kwargs.get("json"))
                return httpx.Response(200, json={"id": "resend-email-1"})

        with patch("app.services.auth.supabase_auth.httpx.AsyncClient", FakeHttpClient), patch(
            "app.services.auth.email_service.httpx.AsyncClient", FakeHttpClient
        ), patch("app.services.auth.email_service._resolve_env_var", side_effect=lambda k, d="": {
            "RESEND_API_KEY": "re_test_dummy_key",
            "FRONTEND_URL": "https://scriptx-demo.vercel.app",
        }.get(k, d)):
            req = await self.client.post(
                "/api/v1/auth/forgot-password",
                json={"identifier": "perera@example.com"},
            )
            self.assertEqual(req.status_code, 200)
            self.assertEqual(len(email_payloads), 1)
            self.assertEqual(email_payloads[0]["to"], ["perera@example.com"])

            # Extract reset token from email body link
            text = email_payloads[0]["text"]
            url_line = [ln for ln in text.splitlines() if "reset-password?token=" in ln][0]
            token = parse_qs(urlparse(url_line.strip()).query)["token"][0]

            # Complete reset
            done = await self.client.post(
                "/api/v1/auth/reset-password",
                json={"token": token, "newPassword": "BrandNewPassword99!"},
            )
            self.assertEqual(done.status_code, 200)
            self.assertTrue(verify_password("BrandNewPassword99!", user_row["password_hash"]))

            # Token reuse must fail (fingerprint changed!)
            reuse = await self.client.post(
                "/api/v1/auth/reset-password",
                json={"token": token, "newPassword": "AnotherPassword88!"},
            )
            self.assertEqual(reuse.status_code, 400)
            self.assertIn("already been used", reuse.json()["error"].lower())

    def test_reset_base_url_ignores_dashboard_and_strips_paths(self):
        # 1. Vercel dashboard URL in FRONTEND_URL is ignored; falls back to allowlisted client_origin
        with patch(
            "app.services.auth.email_service._resolve_env_var",
            side_effect=lambda name: (
                "https://vercel.com/alfredjoejrs-projects/exam-script-evaluator/7WdDrthd9icYd3NFJY8CWxMWA844"
                if name == "FRONTEND_URL"
                else ""
            ),
        ):
            self.assertEqual(
                resolve_reset_base_url("https://exam-script-evaluator.vercel.app"),
                "https://exam-script-evaluator.vercel.app",
            )

        # 2. Path/query on FRONTEND_URL is stripped to origin-only
        with patch(
            "app.services.auth.email_service._resolve_env_var",
            side_effect=lambda name: "https://exam-script-evaluator.vercel.app/login" if name == "FRONTEND_URL" else "",
        ):
            self.assertEqual(
                resolve_reset_base_url(),
                "https://exam-script-evaluator.vercel.app",
            )

        # 3. Untrusted client_origin is rejected when no env override exists
        with patch("app.services.auth.email_service._resolve_env_var", return_value=""):
            self.assertEqual(
                resolve_reset_base_url("https://evil.example.com"),
                "http://localhost:3000",
            )

            # 4. Localhost dev origin is accepted cleanly
            self.assertEqual(
                resolve_reset_base_url("http://localhost:3000"),
                "http://localhost:3000",
            )

    async def test_concurrent_password_reset_allows_at_most_one_success(self):
        initial_hash = hash_password("InitialPass!123")
        user_row = {
            "user_id": "22222222-2222-2222-2222-222222222222",
            "username": "lecturer.race",
            "email": "race@example.com",
            "display_name": "Race User",
            "is_active": True,
            "password_hash": initial_hash,
        }
        reset_token = sign_password_reset_token(user_row["user_id"], user_row["username"], initial_hash)
        get_barrier_count = 0
        both_gets_done = asyncio.Event()

        class ConcurrentFakeHttpClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def get(self, url, **kwargs):
                nonlocal get_barrier_count
                snapshot = dict(user_row)
                get_barrier_count += 1
                if get_barrier_count >= 2:
                    both_gets_done.set()
                await both_gets_done.wait()
                return httpx.Response(200, json=[snapshot])

            async def patch(self, url, **kwargs):
                qs = parse_qs(urlparse(url).query)
                uid_filter = (qs.get("user_id") or [""])[0]
                active_filter = (qs.get("is_active") or [""])[0]
                hash_filter = (qs.get("password_hash") or [""])[0]
                if (
                    uid_filter != f"eq.{user_row['user_id']}"
                    or active_filter != "eq.true"
                    or hash_filter != f"eq.{user_row['password_hash']}"
                ):
                    return httpx.Response(200, json=[])
                body = kwargs.get("json") or {}
                user_row["password_hash"] = body["password_hash"]
                return httpx.Response(200, json=[dict(user_row)])

        with patch("app.services.auth.supabase_auth.httpx.AsyncClient", ConcurrentFakeHttpClient):
            res1, res2 = await asyncio.gather(
                self.client.post(
                    "/api/v1/auth/reset-password",
                    json={"token": reset_token, "newPassword": "WinnerPassword!1"},
                ),
                self.client.post(
                    "/api/v1/auth/reset-password",
                    json={"token": reset_token, "newPassword": "LoserPassword!2"},
                ),
            )

        statuses = sorted([res1.status_code, res2.status_code])
        self.assertEqual(statuses, [200, 400])
        loser = res1 if res1.status_code == 400 else res2
        winner_pw = "WinnerPassword!1" if res1.status_code == 200 else "LoserPassword!2"
        loser_pw = "LoserPassword!2" if res1.status_code == 200 else "WinnerPassword!1"
        self.assertIn("already been used", loser.json()["error"].lower())
        self.assertTrue(verify_password(winner_pw, user_row["password_hash"]))
        self.assertFalse(verify_password(loser_pw, user_row["password_hash"]))

    async def test_missing_or_empty_jwt_secret_fails_closed(self):
        user = SessionUserSchema(username="alice.teacher", displayName="Alice", role="TEACHER")
        valid_tok = sign_session_jwt(user)
        whitespace_tok = jwt.encode(
            {"sub": "alice.teacher", "username": "alice.teacher", "displayName": "Alice", "role": "TEACHER"},
            "   ",
            algorithm="HS256",
        )
        # Even with a valid secret configured, empty/whitespace/wrong-secret tokens are rejected
        self.assertIsNone(verify_session_jwt(whitespace_tok))
        self.assertIsNone(verify_session_jwt(""))
        self.assertIsNone(verify_session_jwt("   "))

        # Test empty, whitespace, and completely unset AUTH_JWT_SECRET
        for bad_env in ({"AUTH_JWT_SECRET": ""}, {"AUTH_JWT_SECRET": "   "}, {}):
            clean_env = {k: v for k, v in os.environ.items() if k != "AUTH_JWT_SECRET"}
            clean_env.update(bad_env)
            with patch.dict(os.environ, clean_env, clear=True):
                with self.assertRaises(RuntimeError):
                    _get_jwt_secret()
                with self.assertRaises(RuntimeError):
                    sign_session_jwt(user)
                self.assertIsNone(verify_session_jwt(valid_tok))
                self.assertIsNone(verify_session_jwt(whitespace_tok))
                self.assertIsNone(verify_password_reset_token("any.token.here"))

                # When secret is missing, register fails closed cleanly before DB write
                ok_reg, u_reg, t_reg, err_reg = await register_user_in_supabase(
                    RegisterRequestSchema(username="new.teacher", password="Password!123", role="TEACHER")
                )
                self.assertFalse(ok_reg)
                self.assertIsNone(u_reg)
                self.assertIsNone(t_reg)
                self.assertIn("AUTH_JWT_SECRET", err_reg or "")

                # Login with active DB user also fails closed cleanly when secret is missing
                class ActiveLoginClient:
                    def __init__(self, *args, **kwargs):
                        pass

                    async def __aenter__(self):
                        return self

                    async def __aexit__(self, *args):
                        pass

                    async def get(self, url, **kwargs):
                        return httpx.Response(
                            200,
                            json=[
                                {
                                    "username": "alice.teacher",
                                    "display_name": "Alice",
                                    "role": "TEACHER",
                                    "password_hash": hash_password("Pass!123"),
                                    "is_active": True,
                                }
                            ],
                        )

                with patch("app.services.auth.supabase_auth.httpx.AsyncClient", ActiveLoginClient):
                    ok_l, u_l, t_l, err_l = await authenticate_with_supabase("alice.teacher", "Pass!123", "TEACHER")
                self.assertFalse(ok_l)
                self.assertIsNone(u_l)
                self.assertIsNone(t_l)
                self.assertIn("AUTH_JWT_SECRET", err_l or "")
