"""Offline ASGI tests for the Module 4 feedback-generation route."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
import json
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request

from app.routes.feedback import router
from app.schemas.auth import SessionUserSchema
from app.schemas.feedback import AnswerEvidenceStatus, FeedbackDraft, InputProvenance, compute_feedback_input_fingerprint
from app.services.feedback import api_dependencies as api
from app.services.feedback.llm_client import FeedbackLLMRequestError, GEMINI_BASE_URL
from app.services.feedback.original_candidates import OriginalCandidates, _identity
from app.services.feedback.service import FeedbackService
from app.services.feedback.template import TemplateFeedbackGenerator
from app.services.feedback.validation import compute_original_feedback_content_fingerprint
import test_feedback_generators as fixtures
import test_feedback_llm as llm_fixtures
import test_feedback_validation as validation_fixtures


ENDPOINT = "/api/v1/module4/feedback/generate"
AUTH = {"Authorization": "Bearer offline-session"}
SETTINGS = {"SUPABASE_URL": "https://rubric.test", "SUPABASE_SECRET_KEY": "offline-rubric-key"}


class ControlledRouteOriginals:
    """Exercise the installed original mechanism with independent test fixtures."""

    def __init__(self, app, fixture_for_teacher, *, verified=api.require_feedback_teacher, edit_reader=None):
        # Import lazily because the installed backing tests also use these API fixtures.
        from test_feedback_original_candidates import LIFETIME, MemoryBacking

        state = MemoryBacking()
        self.state = state
        self.reads = []

        async def current_access(identity):
            facts = fixture_for_teacher(identity.teacher_username)
            if facts is None:
                return False
            scope, fixture = facts
            if scope is None or fixture is None or fixture.provenance is not InputProvenance.SYNTHETIC:
                return False
            exact = _identity(
                identity.teacher_username, scope, compute_feedback_input_fingerprint(fixture),
                identity.original_content_fingerprint,
            )
            return exact == identity

        calls = self.reads

        class ObservedOriginals(OriginalCandidates):
            async def read_original(self, **binding):
                original = await super().read_original(**binding)
                calls.append((binding, original))
                return original

        async def originals(teacher: SessionUserSchema = Depends(verified)):
            # Actual generators use the system UTC clock for generated_at. The
            # accepted focused suite independently covers fixed-clock boundaries.
            return ObservedOriginals(
                teacher_username=teacher.username, state=state, access_policy=current_access,
                clock=lambda: datetime.now(timezone.utc), lifetime=LIFETIME,
            )

        app.dependency_overrides[api.get_feedback_original_issuer] = originals
        app.dependency_overrides[api.get_feedback_original_reader] = originals
        if edit_reader is not None:
            self.retain_edit_reader(app, edit_reader)

    def retain_edit_reader(self, app, edit_reader):
        """Keep a targeted edit fault double while generation uses the real reader."""
        originals = app.dependency_overrides[api.get_feedback_original_issuer]

        async def reader(request: Request, bound=Depends(originals)):
            return bound if request.url.path == ENDPOINT else edit_reader()

        app.dependency_overrides[api.get_feedback_original_reader] = reader


class OfflineSources:
    """The three independently supplied facts are unrelated to request JSON."""

    def __init__(self, fixture, scope):
        self.scope = scope
        self.fixture = fixture
        self.transcript = api.ApprovedFeedbackTranscript(
            assessment_id=fixture.assessment_id, question_id=fixture.question_id,
            answer_id=fixture.answer_id, script_code=fixture.script_code, transcript_version=fixture.transcript_version,
            status=fixture.answer_evidence_status, text=fixture.approved_transcript, evidence_spans=fixture.evidence_spans,
        )
        self.calls = []
        self.scope_error = None

    async def resolve_answer_scope(self, **lookup):
        self.calls.append(("scope", lookup))
        if self.scope_error is not None:
            raise self.scope_error
        return self.scope

    async def read_approved_transcript(self, source, *, teacher):
        self.calls.append(("transcript", source))
        return self.transcript

    async def read_synthetic_fixture(self, source, *, teacher):
        self.calls.append(("fixture", source))
        return self.fixture


class PausingProvider(llm_fixtures.FakeClient):
    def __init__(self, reply):
        super().__init__(reply)
        self.started = asyncio.Event()
        self.resume = asyncio.Event()
        self.invocations = 0

    async def generate(self, *args, **kwargs):
        self.invocations += 1
        self.started.set()
        await self.resume.wait()
        return await super().generate(*args, **kwargs)


def request_body(request):
    return {
        "assessment_id": request.assessment_id, "question_id": request.question_id, "answer_id": request.answer_id,
        "script_code": request.script_code, "rubric_id": request.rubric_id, "rubric_version": request.rubric_version,
        "transcript_version": request.transcript_version, "input_fingerprint": compute_feedback_input_fingerprint(request),
        "criteria": [{"criterion_id": row.criterion_id, "awarded_marks": str(row.awarded_marks),
                      "status": row.status.value, "evidence_span_ids": row.evidence_span_ids}
                     for row in request.criteria],
    }


class FeedbackAPITests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("Unexpected network")))
        self.enterContext(patch.object(socket, "getaddrinfo", side_effect=AssertionError("Unexpected DNS")))
        # Import the original auth/repository router without its process-env bootstrap.
        with patch("dotenv.load_dotenv", return_value=False):
            from app.routes import approved_rubrics
        from app.services.rubric import approved_rubrics as repo_module

        self.enterContext(patch.object(repo_module, "_resolve_env_var", side_effect=SETTINGS.get))
        self.repo_class = repo_module.ApprovedRubricRepository
        self.teacher = SessionUserSchema(username=fixtures.TEACHER_ID, displayName="Offline teacher", role="TEACHER")
        self.authenticate = self.enterContext(patch.object(
            approved_rubrics, "validate_session_token", side_effect=self._authenticate,
        ))
        self.app = FastAPI()
        self.app.include_router(router)
        self.repo_requests = []
        self.repo_opens = 0
        self.service_opens = 0
        self.service_invocations = []
        self.owner = True
        self.question_exists = True
        self.rubric_error = None
        self.fake_provider = None
        self.install_fixture()
        self.app.dependency_overrides[api.get_feedback_sources] = lambda: self.sources
        self.app.dependency_overrides[api.get_feedback_rubric_repository] = lambda: self.open_repository
        self.app.dependency_overrides[api.get_feedback_service] = lambda: self.open_service

        def original_fixture(username):
            if username != self.teacher.username or not self.owner or not self.question_exists:
                return None
            return self.sources.scope, self.sources.fixture

        self.original_authority = ControlledRouteOriginals(self.app, original_fixture)

    def install_fixture(self, variant="mixed", **options):
        candidate, facts = validation_fixtures.sample(variant, **options)
        self.payload = request_body(candidate)
        self.rubric = facts["expected_approved_rubric"]
        self.sources = OfflineSources(facts["controlled_synthetic_fixture"], facts["expected_source"])

    async def _authenticate(self, token):
        if token != "offline-session":
            return False, None, 401, "A valid session bearer token is required."
        return True, self.teacher, 200, None

    def rubric_transport(self, request):
        self.repo_requests.append(request)
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url.host, "rubric.test")
        params = request.url.params
        table = request.url.path.rsplit("/", 1)[-1]
        if table == "app_users":
            self.assertEqual(params["username"], f"eq.{fixtures.TEACHER_ID}")
            self.assertEqual(params["role"], "eq.TEACHER")
            self.assertEqual(params["is_active"], "eq.true")
            return httpx.Response(200, json=[{"user_id": "offline-teacher-row"}])
        if table == "assessments":
            self.assertEqual(params["teacher_id"], "eq.offline-teacher-row")
            self.assertEqual(params["assessment_id"], f"eq.{self.payload['assessment_id']}")
            return httpx.Response(200, json=[{"assessment_id": self.payload["assessment_id"]}] if self.owner else [])
        if table == "questions":
            self.assertEqual(params["assessment_id"], f"eq.{self.payload['assessment_id']}")
            self.assertEqual(params["external_question_id"], f"eq.{self.payload['question_id']}")
            return httpx.Response(200, json=[{"question_id": "offline-question-row"}] if self.question_exists else [])
        if table == "rubrics":
            self.assertEqual(params["question_id"], "eq.offline-question-row")
            self.assertEqual(params["approval_status"], "eq.APPROVED")
            self.assertEqual(params["order"], "version.desc")
            self.assertEqual(params["limit"], "1")
            self.assertNotIn("version", params)
            if self.rubric_error:
                return httpx.Response(self.rubric_error, json={"message": "private upstream error"})
            r = self.rubric
            return httpx.Response(200, json=[{
                "rubric_id": r.rubricId, "version": r.version, "approved_at": r.approvedAt.isoformat(),
                "approved_by_username": r.approvedBy, "approved_snapshot": r.question.model_dump(mode="json"),
            }])
        self.fail(f"Unexpected repository table {table}")

    @asynccontextmanager
    async def open_repository(self):
        self.repo_opens += 1
        async with httpx.AsyncClient(transport=httpx.MockTransport(self.rubric_transport), trust_env=False) as client:
            yield self.repo_class(client)

    @asynccontextmanager
    async def open_service(self):
        self.service_opens += 1
        service = FeedbackService() if self.fake_provider is None else FeedbackService(mode="llm", llm_client=self.fake_provider)
        with patch.object(service, "generate", wraps=service.generate) as invoke:
            self.service_invocations.append(invoke)
            yield service

    async def post(self, *, body=None, headers=AUTH, raise_app_exceptions=True):
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=raise_app_exceptions)
        async with httpx.AsyncClient(transport=transport, base_url="http://offline.test", trust_env=False) as client:
            return await client.post(ENDPOINT, json=self.payload if body is None else body, headers=headers)

    def assert_blocked(self, response, status, *, message=None):
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(self.service_opens, 0)
        self.assertNotIn("draft", response.json())
        self.assertNotIn("trusted_mark_summary", response.json())
        if message is not None:
            self.assertEqual(response.json(), {"detail": message})

    async def test_real_auth_dependency_denies_missing_and_invalid_sessions(self):
        for headers in ({}, {"Authorization": "Bearer invalid-offline-session"}):
            with self.subTest(headers=headers):
                response = await self.post(headers=headers)
                self.assert_blocked(response, 401)
                self.assertEqual(response.headers["www-authenticate"], "Bearer")
        self.assertEqual(self.repo_opens, 0)
        self.assertEqual(self.sources.calls, [])
        self.assertEqual([call.args[0] for call in self.authenticate.await_args_list], [None, "invalid-offline-session"])

    async def test_real_auth_dependency_denies_student_and_admin(self):
        for role in ("STUDENT", "ADMIN"):
            with self.subTest(role=role):
                self.teacher = self.teacher.model_copy(update={"role": role})
                self.assert_blocked(await self.post(), 403)
        self.assertEqual(self.repo_opens, 0)
        self.assertEqual(self.sources.calls, [])

    async def test_default_unwired_sources_fail_closed_before_repository_and_settings(self):
        del self.app.dependency_overrides[api.get_feedback_sources]
        del self.app.dependency_overrides[api.get_feedback_service]
        with patch.object(api, "load_feedback_settings", side_effect=AssertionError("Unexpected settings access")):
            self.assert_blocked(await self.post(), 503, message="Trusted feedback sources are unavailable.")
        self.assertEqual(self.repo_opens, 0)
        self.assertEqual(self.sources.calls, [])

    async def test_actual_rubric_repository_blocks_missing_or_other_owned_assessment(self):
        self.owner = False
        self.assert_blocked(await self.post(), 404)
        self.assertEqual([call.url.path for call in self.repo_requests], ["/rest/v1/app_users", "/rest/v1/assessments"])
        self.assertEqual(self.sources.calls, [])

    async def test_question_must_belong_to_the_owned_assessment(self):
        self.question_exists = False
        self.assert_blocked(await self.post(), 404)
        self.assertEqual(self.repo_requests[-1].url.path, "/rest/v1/questions")
        self.assertEqual(self.sources.calls, [])

    async def test_client_cannot_supply_trust_settings_or_evidence_text(self):
        rejected = (
            {"mode": "llm"}, {"provider": "custom"}, {"base_url": "https://forbidden.test"},
            {"role": "TEACHER"}, {"teacher_username": "other-teacher"},
            {"approved_transcript": "RAW-REJECTED-TRANSCRIPT"}, {"evidence_spans": []}, {"provenance": "synthetic"},
            {"controlled_synthetic_fixture": {}}, {"api_key": "RAW-REJECTED-KEY"},
            {"rubric_version": str(self.payload["rubric_version"])}, {"transcript_version": True},
            {"criteria": [dict(self.payload["criteria"][0], max_marks="10"), *self.payload["criteria"][1:]]},
            {"criteria": [*self.payload["criteria"], self.payload["criteria"][0]]},
        )
        for update in rejected:
            with self.subTest(fields=tuple(update)):
                response = await self.post(body=self.payload | update)
                self.assert_blocked(response, 422, message="Invalid feedback generation request.")
                self.assertNotIn("RAW-REJECTED", response.text)
        self.assertEqual(self.repo_opens, 0)

    async def test_independent_answer_scope_checks_exact_identifiers(self):
        original = self.sources.scope
        for field in ("assessment_id", "question_id", "answer_id", "script_code"):
            with self.subTest(field=field):
                self.sources.calls.clear()
                self.sources.scope = original.model_copy(update={field: "foreign"})
                self.assert_blocked(await self.post(), 404)
                self.assertEqual([phase for phase, _ in self.sources.calls], ["scope"])
        self.sources.scope = None
        self.assert_blocked(await self.post(), 404)

    async def test_stale_rubric_and_scope_versions_do_not_reach_generation(self):
        body = self.payload | {"rubric_version": self.payload["rubric_version"] + 1}
        # The latest approved version must still match the caller's exact version.
        self.payload = body
        self.assert_blocked(await self.post(), 409, message="The requested rubric version is stale.")
        self.assertEqual(self.sources.calls, [])
        self.install_fixture()
        self.sources.scope = self.sources.scope.model_copy(update={"transcript_version": self.payload["transcript_version"] + 1})
        self.assert_blocked(await self.post(), 409, message="The requested feedback source versions are stale.")
        self.assertEqual([phase for phase, _ in self.sources.calls], ["scope"])

    async def test_rubric_failures_keep_private_upstream_details_out(self):
        self.rubric_error = 500
        response = await self.post()
        self.assert_blocked(response, 503, message="Approved rubric retrieval is unavailable.")
        self.assertNotIn("private upstream error", response.text)
        self.assertEqual(self.sources.calls, [])

    async def test_missing_or_production_fixture_fails_before_transcript_retrieval(self):
        original = self.sources.fixture
        cases = (
            (None, 503),
            (original.model_copy(update={"provenance": InputProvenance.SERVER_VERIFIED}), 403),
            (original.model_copy(update={"answer_id": "foreign-synthetic-answer"}), 403),
        )
        for fixture, expected in cases:
            with self.subTest(status=expected):
                self.sources.calls.clear()
                self.sources.fixture = fixture
                self.assert_blocked(await self.post(), expected)
                self.assertEqual([phase for phase, _ in self.sources.calls], ["scope", "fixture"])

    async def test_missing_unapproved_foreign_or_stale_transcript_fails_closed(self):
        original = self.sources.transcript
        cases = (
            (None, 409),
            (original.model_copy(update={"status": AnswerEvidenceStatus.NEEDS_REVIEW}), 409),
            (original.model_copy(update={"answer_id": "foreign-answer"}), 404),
            (original.model_copy(update={"script_code": "FOREIGN-SCRIPT"}), 404),
            (original.model_copy(update={"transcript_version": original.transcript_version + 1}), 409),
            (original.model_copy(update={"text": "A different controlled synthetic transcript."}), 403),
        )
        for transcript, expected in cases:
            with self.subTest(transcript=transcript is not None, status=expected):
                self.sources.transcript = transcript
                self.assert_blocked(await self.post(), expected)

    async def test_exact_decisions_evidence_and_fingerprint_are_verified_before_settings(self):
        invalid = (
            ({"criteria": self.payload["criteria"][:-1]}, 422),
            ({"criteria": [dict(self.payload["criteria"][0], awarded_marks="99"), *self.payload["criteria"][1:]]}, 422),
            ({"criteria": [dict(self.payload["criteria"][0], evidence_span_ids=["foreign-span"]), *self.payload["criteria"][1:]]}, 422),
            ({"criteria": [self.payload["criteria"][0], dict(self.payload["criteria"][1], awarded_marks="1"), self.payload["criteria"][2]]}, 403),
            ({"input_fingerprint": "0" * 64}, 409),
        )
        for body, status in invalid:
            with self.subTest(status=status):
                self.assert_blocked(await self.post(body=self.payload | body), status)

    async def test_authorized_template_uses_server_sources_and_returns_draft_only(self):
        response = await self.post()
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["status"], "validated_candidate")
        self.assertEqual(result["requested_mode"], "template")
        self.assertEqual(result["returned_source"], "template")
        self.assertEqual(result["draft"]["generated_by"], "template")
        self.assertEqual(result["original_content_fingerprint"], compute_original_feedback_content_fingerprint(
            FeedbackDraft.model_validate(result["draft"]),
        ))
        self.assertEqual(self.repo_opens, 3)
        self.assertEqual(result["input_fingerprint"], self.payload["input_fingerprint"])
        self.assertEqual(result["draft"]["input_fingerprint"], self.payload["input_fingerprint"])
        self.assertEqual(Decimal(result["trusted_mark_summary"]["total_awarded"]), Decimal("2.5"))
        self.assertEqual(Decimal(result["trusted_mark_summary"]["total_maximum"]), Decimal("10"))
        self.assertTrue(result["requires_teacher_review"])
        self.assertFalse(result["real_publication_allowed"])
        self.assertNotIn("approved_transcript", response.text)
        self.assertNotIn("offline-rubric-key", response.text)
        self.assertEqual(self.service_opens, 1)
        self.assertEqual(self.sources.calls[0], ("scope", {
            "assessment_id": self.payload["assessment_id"], "question_id": self.payload["question_id"],
            "answer_id": self.payload["answer_id"], "teacher_username": fixtures.TEACHER_ID,
        }))

    async def test_server_confirmed_blank_is_an_eligible_distinct_source(self):
        self.install_fixture("missing", **validation_fixtures.BLANK)
        response = await self.post()
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["status"], "validated_candidate")
        self.assertEqual(result["draft"]["evidence_span_ids"], [])
        self.assertEqual(Decimal(result["trusted_mark_summary"]["total_awarded"]), Decimal("0"))

    async def test_existing_service_bounds_fallback_and_provider_failure_responses(self):
        for status, outcome, source, fallback in (
            (503, "validated_fallback", "template", True),
            (401, "needs_teacher_review", None, False),
        ):
            with self.subTest(provider_status=status):
                self.fake_provider = llm_fixtures.FakeClient(FeedbackLLMRequestError(status))
                response = await self.post()
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()
                self.assertEqual(result["status"], outcome)
                self.assertEqual(result["requested_mode"], "llm")
                self.assertEqual(result["returned_source"], source)
                self.assertEqual(result["fallback_attempted"], fallback)
                self.assertEqual(result["original_content_fingerprint"] is not None, fallback)
                self.assertEqual(result["draft"] is not None, fallback)
                self.assertEqual(len(self.fake_provider.calls), 1)
                self.assertTrue(result["requires_teacher_review"])
                self.assertFalse(result["real_publication_allowed"])
                self.assertNotIn("HTTP " + str(status), response.text)

    async def test_default_factory_uses_only_server_config_and_closes_provider_transport(self):
        del self.app.dependency_overrides[api.get_feedback_service]
        clients = []
        provider_calls = []
        real_http = httpx.AsyncClient

        def transport(request):
            provider_calls.append(request)
            self.assertTrue(str(request.url).startswith(GEMINI_BASE_URL))
            self.assertEqual(request.headers["x-goog-api-key"], "offline-provider-key")
            return httpx.Response(200, json={"candidates": [{
                "finishReason": "STOP", "content": {"parts": [{"text": llm_fixtures.FINAL}]},
            }]})

        def make_client(*, trust_env):
            self.assertFalse(trust_env)
            client = real_http(transport=httpx.MockTransport(transport), trust_env=trust_env)
            clients.append(client)
            return client

        env = {"FEEDBACK_MODE": "llm", "FEEDBACK_LLM_API_KEY": "offline-provider-key"}
        with patch.object(api, "os", SimpleNamespace(environ=env)), \
             patch.object(api, "httpx", SimpleNamespace(AsyncClient=make_client, HTTPError=httpx.HTTPError)):
            response = await self.post()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["returned_source"], "llm_api")
        self.assertNotIn("offline-provider-key", response.text)
        self.assertEqual(len(provider_calls), 1)
        self.assertEqual(len(clients), 1)
        self.assertTrue(clients[0].is_closed)
        self.assertIn("generationConfig", json.loads(provider_calls[0].content))

    async def test_invalid_backend_configuration_is_safe_and_does_not_call_provider(self):
        del self.app.dependency_overrides[api.get_feedback_service]
        with patch.object(api, "os", SimpleNamespace(environ={"FEEDBACK_MODE": "llm"})), \
             patch.object(api, "GeminiFeedbackClient", side_effect=AssertionError("Unexpected provider")):
            self.assert_blocked(await self.post(), 503, message="Feedback generation is unavailable.")

    async def test_service_rechecks_input_and_route_refuses_blocked_snapshot(self):
        service = FeedbackService()
        calls = AsyncMock(wraps=service.generate)

        @asynccontextmanager
        async def cancel_authority():
            # Simulate an input rejection at the existing service's own trust boundary.
            async def reject(request, **kwargs):
                return await calls(request, **(kwargs | {"controlled_synthetic_fixture": None}))

            yield SimpleNamespace(generate=reject)

        self.app.dependency_overrides[api.get_feedback_service] = lambda: cancel_authority
        self.assert_blocked(await self.post(), 409)
        calls.assert_awaited_once()

    def assert_no_usable_output(self, response, status):
        self.assertEqual(response.status_code, status, response.text)
        payload = response.json()
        for key in ("draft", "trusted_mark_summary", "input_fingerprint", "original_content_fingerprint"):
            self.assertNotIn(key, payload)

    async def post_during_source_change(self, change, reply=llm_fixtures.FINAL, *, expected_repo_reads=2):
        self.fake_provider = PausingProvider(reply)
        prior_calls = sum(call.await_count for call in self.service_invocations)
        prior_reads = self.repo_opens
        task = asyncio.create_task(self.post())
        try:
            await asyncio.wait_for(self.fake_provider.started.wait(), timeout=5)
            self.assertEqual(self.repo_opens - prior_reads, 1)
            change()
            self.fake_provider.resume.set()
            response = await asyncio.wait_for(task, timeout=5)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(sum(call.await_count for call in self.service_invocations) - prior_calls, 1)
        self.assertEqual(self.fake_provider.invocations, 1)
        self.assertEqual(len(self.fake_provider.calls), 1)
        self.assertEqual(self.repo_opens - prior_reads, expected_repo_reads)
        return response

    async def test_freshness_A_unchanged_sources_allow_initial_and_fallback_drafts(self):
        for reply, status, source, used_fallback in (
            (llm_fixtures.FINAL, "validated_candidate", "llm_api", False),
            (FeedbackLLMRequestError(503), "validated_fallback", "template", True),
        ):
            with self.subTest(source=source):
                self.sources.calls.clear()
                response = await self.post_during_source_change(lambda: None, reply, expected_repo_reads=3)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual([phase for phase, _ in self.sources.calls], ["scope", "fixture", "transcript"] * 3)
                result = response.json()
                self.assertEqual(result["status"], status)
                self.assertEqual(result["requested_mode"], "llm")
                self.assertEqual(result["returned_source"], source)
                self.assertEqual(result["fallback_attempted"], used_fallback)
                self.assertEqual(result["input_fingerprint"], self.payload["input_fingerprint"])
                self.assertEqual(result["original_content_fingerprint"], compute_original_feedback_content_fingerprint(
                    FeedbackDraft.model_validate(result["draft"]),
                ))
                self.assertTrue(result["requires_teacher_review"])
                self.assertFalse(result["real_publication_allowed"])

    async def test_freshness_B_transcript_version_text_and_evidence_changes_are_stale(self):
        transcript = self.sources.transcript
        span, *other_spans = transcript.evidence_spans
        for change in ("version", "text", "evidence text", "removed evidence"):
            with self.subTest(change=change):
                self.install_fixture()

                def update():
                    if change == "version":
                        self.sources.scope = self.sources.scope.model_copy(update={
                            "transcript_version": transcript.transcript_version + 1,
                        })
                    else:
                        revisions = {
                            "text": {"text": "A different current synthetic transcript."},
                            "evidence text": {"evidence_spans": (span.model_copy(update={"text": "Changed evidence."}), *other_spans)},
                            "removed evidence": {"evidence_spans": tuple(other_spans)},
                        }
                        self.sources.transcript = transcript.model_copy(update=revisions[change])

                self.assert_no_usable_output(await self.post_during_source_change(update), 409)

    async def test_freshness_C_current_rubric_change_discards_even_valid_fallback(self):
        for revision in ("new version", "same version changed contents"):
            with self.subTest(revision=revision):
                self.install_fixture()

                def update():
                    if revision == "new version":
                        self.rubric = self.rubric.model_copy(update={"version": self.rubric.version + 1})
                    else:
                        self.rubric = self.rubric.model_copy(update={
                            "question": self.rubric.question.model_copy(update={"prompt": "Changed approved rubric prompt."}),
                        })

                response = await self.post_during_source_change(update, FeedbackLLMRequestError(503))
                self.assert_no_usable_output(response, 409)
                self.assertNotIn("version", self.repo_requests[-1].url.params)

    async def test_freshness_D_assessment_access_revoked_while_generation_waits(self):
        self.assert_no_usable_output(await self.post_during_source_change(
            lambda: setattr(self, "owner", False),
        ), 404)
        self.assertEqual(self.repo_requests[-1].url.path, "/rest/v1/assessments")
        self.assertEqual([phase for phase, _ in self.sources.calls], ["scope", "fixture", "transcript"])

    async def test_freshness_E_changed_answer_or_script_association_is_inaccessible(self):
        for key in ("question_id", "answer_id", "script_code"):
            with self.subTest(changed=key):
                self.install_fixture()

                def update():
                    self.sources.scope = self.sources.scope.model_copy(update={key: "different-association"})

                self.assert_no_usable_output(await self.post_during_source_change(update), 404)

    async def test_freshness_F_changed_marking_fixture_rejects_existing_candidate(self):
        def update():
            fixture = self.sources.fixture
            a, b, c = fixture.criteria
            self.sources.fixture = fixture.model_copy(update={
                "criteria": [a, b.model_copy(update={"awarded_marks": Decimal("1")}), c],
            })

        self.assert_no_usable_output(await self.post_during_source_change(update), 409)

    async def test_freshness_G_missing_or_unavailable_current_sources_are_safe(self):
        for missing in ("scope dependency", "fixture", "transcript"):
            with self.subTest(missing=missing):
                self.install_fixture()

                def update():
                    if missing == "scope dependency":
                        self.sources.scope_error = HTTPException(503, "RAW-PRIVATE-TEMPORARY-FAILURE")
                    else:
                        setattr(self.sources, missing, None)

                status = 409 if missing == "transcript" else 503
                response = await self.post_during_source_change(update)
                self.assert_no_usable_output(response, status)
                self.assertNotIn("RAW-PRIVATE", response.text)

    async def test_freshness_H_cancellation_propagates_and_closes_owned_provider_client(self):
        del self.app.dependency_overrides[api.get_feedback_service]
        reached = asyncio.Event()
        provider_cancelled = asyncio.Event()
        hold = asyncio.Event()
        clients = []
        requests = []

        async def transport(request):
            requests.append(request)
            reached.set()
            try:
                await hold.wait()
            except asyncio.CancelledError:
                provider_cancelled.set()
                raise
            raise AssertionError("The paused provider should be cancelled")

        def make_client(*, trust_env):
            self.assertFalse(trust_env)
            client = httpx.AsyncClient(transport=httpx.MockTransport(transport), trust_env=trust_env)
            clients.append(client)
            return client

        server_settings = {"FEEDBACK_MODE": "llm", "FEEDBACK_LLM_API_KEY": "offline-provider-key"}
        generate = FeedbackService.generate
        with patch.object(api, "os", SimpleNamespace(environ=server_settings)), \
             patch.object(api, "httpx", SimpleNamespace(AsyncClient=make_client, HTTPError=httpx.HTTPError)), \
             patch.object(FeedbackService, "generate", autospec=True, side_effect=generate) as invocation, \
             patch.object(TemplateFeedbackGenerator, "generate", side_effect=AssertionError("Unexpected fallback")):
            task = asyncio.create_task(self.post())
            try:
                await asyncio.wait_for(reached.wait(), timeout=5)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            invocation.assert_awaited_once()
        self.assertTrue(provider_cancelled.is_set())
        self.assertEqual(len(requests), 1)
        self.assertEqual(len(clients), 1)
        self.assertTrue(clients[0].is_closed)
        self.assertEqual(self.repo_opens, 1)
        self.assertEqual([phase for phase, _ in self.sources.calls], ["scope", "fixture", "transcript"])

    async def post_raw_mark(self, token):
        body = json.dumps(self.payload, separators=(",", ":"))
        literal = '"awarded_marks":"0.5"'
        self.assertEqual(body.count(literal), 1)
        body = body.replace(literal, f'"awarded_marks":{token}', 1)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://offline.test",
                                     trust_env=False) as client:
            return await client.post(ENDPOINT, content=body, headers=AUTH | {"Content-Type": "application/json"})

    async def test_raw_http_numeric_and_unsupported_mark_representations_are_rejected(self):
        for token in (
            "0.50000000000000001", "0.5", "2", "true", "null", '"NaN"', '"Infinity"', '"1e100000"',
            '"-0.5"', '"+0.5"', '" 0.5"', '"0.5 "', '"0.5\\n"', '"0.5\\t"', '".5"', '"0."', '"00.5"',
            json.dumps("1" * 120),
        ):
            with self.subTest(json_token=token):
                response = await self.post_raw_mark(token)
                self.assert_blocked(response, 422, message="Invalid feedback generation request.")
        self.assertEqual(self.repo_opens, 0)
        self.assertEqual(self.service_invocations, [])

    async def test_raw_http_excess_decimal_precision_is_not_rounded_into_approved_credit(self):
        rejected = await self.post_raw_mark('"0.50000000000000001"')
        self.assert_blocked(rejected, 422, message="The marking decisions or evidence references are invalid.")
        self.assertEqual(self.service_invocations, [])
        accepted = await self.post_raw_mark('"0.5"')
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(len(self.service_invocations), 1)
        invoke = self.service_invocations[0]
        invoke.assert_awaited_once()
        values = [criterion.awarded_marks for criterion in invoke.await_args.args[0].criteria]
        self.assertEqual(values, [Decimal("2"), Decimal("0.5"), Decimal("0")])
        self.assertTrue(all(isinstance(value, Decimal) for value in values))
        result = accepted.json()
        self.assertEqual(result["input_fingerprint"], self.payload["input_fingerprint"])
        self.assertEqual([Decimal(row["awarded_marks"]) for row in result["trusted_mark_summary"]["criteria"]], values)

    async def test_openapi_decimal_string_and_public_field_limits(self):
        components = self.app.openapi()["components"]["schemas"]
        mark = components["FeedbackMarkSelection"]["properties"]["awarded_marks"]
        self.assertEqual(mark["type"], "string")
        self.assertEqual(mark["maxLength"], 32)
        self.assertIn("pattern", mark)
        sample = self.payload["criteria"][0]
        cases = (
            {"assessment_id": "a" * 101},
            {"criteria": [dict(sample, criterion_id="x" * 257)]},
            {"criteria": [dict(sample, evidence_span_ids=["x" * 257])]},
            {"criteria": [dict(sample, evidence_span_ids=[f"id-{i}" for i in range(257)])]},
            {"criteria": [dict(sample, criterion_id=f"criterion-{i}") for i in range(257)]},
        )
        for update in cases:
            with self.subTest(fields=tuple(update)):
                self.assert_blocked(await self.post(body=self.payload | update), 422)
        self.assertEqual(self.repo_opens, 0)

    async def test_unexpected_trusted_source_bug_is_visible_to_asgi_but_not_client(self):
        self.sources.scope_error = RuntimeError("RAW-PRIVATE-PROGRAMMING-ERROR")
        with self.assertRaisesRegex(RuntimeError, "RAW-PRIVATE-PROGRAMMING-ERROR"):
            await self.post()
        response = await self.post(raise_app_exceptions=False)
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("RAW-PRIVATE", response.text)
        self.assertEqual(self.service_opens, 0)
