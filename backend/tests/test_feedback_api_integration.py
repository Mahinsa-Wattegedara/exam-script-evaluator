"""Offline integration tests for both existing Module 4 feedback routes."""

import asyncio
import ast
import importlib.util
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal, localcontext
import json
import unittest
from unittest.mock import patch

import httpx
from fastapi.routing import APIRoute

import test_feedback_api as generation
import test_feedback_edit_api as editing
import test_feedback_generators as fixtures
import test_feedback_llm as provider_fixtures
import test_feedback_validation as validation_fixtures
from app.routes import feedback
from app.schemas.feedback import (
    CriterionStatus, FeedbackDraft, InputProvenance, compute_feedback_input_fingerprint,
)
from app.schemas.feedback_api import FeedbackEditedCandidateResponse
from app.services.feedback import api_dependencies as api
from app.services.feedback.api_errors import FeedbackRoute
from app.services.feedback.llm_client import FeedbackLLMRequestError
from app.services.feedback.service import FeedbackService, FeedbackServiceStatus
from app.services.feedback.settings import load_feedback_settings
from app.services.feedback.validation import (
    EditedFeedbackCandidate, compute_edited_feedback_content_fingerprint,
    compute_original_feedback_content_fingerprint,
)


class FeedbackAPIIntegrationTests(unittest.IsolatedAsyncioTestCase):
    """Use installed fixture helpers without discovering earlier test classes."""

    _authenticate = generation.FeedbackAPITests._authenticate
    install_fixture = generation.FeedbackAPITests.install_fixture
    rubric_transport = generation.FeedbackAPITests.rubric_transport
    open_repository = generation.FeedbackAPITests.open_repository
    edit_guards = editing.FeedbackEditAPITests.edit_guards
    change_source = editing.FeedbackEditAPITests.change_source

    def setUp(self):
        generation.FeedbackAPITests.setUp(self)
        self.addCleanup(self.app.dependency_overrides.clear)
        self.reader = editing.OriginalReader(None)
        self.staged = []
        self.original_authority.retain_edit_reader(self.app, lambda: self.reader)
        self.app.dependency_overrides[api.get_feedback_service] = lambda: self.capture_service

    @asynccontextmanager
    async def selected_service(self):
        if self.fake_provider is None:
            with patch.object(api, "load_feedback_settings", side_effect=lambda _: load_feedback_settings({})):
                async with api._open_feedback_service() as service:
                    yield service
        else:
            yield FeedbackService(mode="llm", llm_client=self.fake_provider)

    @asynccontextmanager
    async def capture_service(self):
        self.service_opens += 1
        async with self.selected_service() as service:
            generate = service.generate

            async def capture(request, **trusted):
                result = await generate(request, **trusted)
                self.staged.append((request.model_copy(deep=True), trusted, result))
                return result

            with patch.object(service, "generate", side_effect=capture) as invocation:
                self.service_invocations.append(invocation)
                yield service

    async def send(self, path, data, *, headers=generation.AUTH, raw=None, raise_errors=True):
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=raise_errors)
        async with httpx.AsyncClient(transport=transport, base_url="http://offline.test", trust_env=False) as client:
            if raw is not None:
                return await client.post(path, content=raw, headers=headers | {"Content-Type": "application/json"})
            return await client.post(path, json=data, headers=headers)

    def edit_body(self, prior=None):
        return self.payload | {
            "original_content_fingerprint": prior["original_content_fingerprint"] if prior else "0" * 64,
            "edited_text": editing.PROSE,
            "criterion_ids": ["C3", "C1", "C2"],
            "evidence_span_ids": ["span-c2", "span-c1"],
        }

    async def edit(self, data=None, **kwargs):
        calls = self.service_opens
        count = sum(item.await_count for item in self.service_invocations)
        try:
            async with self.edit_guards():
                return await self.send(editing.EDIT, self.edit_body() if data is None else data, **kwargs)
        finally:
            self.assertEqual(self.service_opens, calls)
            self.assertEqual(sum(item.await_count for item in self.service_invocations), count)

    def safety(self, data):
        self.assertIs(data["requires_teacher_review"], True)
        self.assertIs(data["real_publication_allowed"], False)
        self.assertNotIn("approved", data)
        self.assertNotIn("approval_status", data)

    def blocked(self, response, status, detail=None):
        self.assertEqual(response.status_code, status, response.text)
        body = response.json()
        self.assertEqual(set(body), {"detail"})
        self.assertNotIn(editing.PRIVATE, response.text)
        if detail is not None:
            self.assertEqual(body["detail"], detail)

    def check_mark_summary(self, data, *, blank=False):
        summary = data["trusted_mark_summary"]
        self.assertIsInstance(summary["total_awarded"], str)
        self.assertIsInstance(summary["total_maximum"], str)
        self.assertEqual(Decimal(summary["total_awarded"]), Decimal("0" if blank else "2.5"))
        self.assertEqual(Decimal(summary["total_maximum"]), Decimal("10"))
        marks = []
        for row in summary["criteria"]:
            self.assertIsInstance(row["awarded_marks"], str)
            self.assertIsInstance(row["max_marks"], str)
            marks.append((row["criterion_id"], row["status"], Decimal(row["awarded_marks"]), Decimal(row["max_marks"])))
        self.assertEqual(
            marks,
            [("C1", "MISSING" if blank else "COVERED", Decimal("0" if blank else "2"), Decimal("2")),
             ("C2", "MISSING" if blank else "PARTIAL", Decimal("0" if blank else "0.5"), Decimal("3")),
             ("C3", "MISSING", Decimal("0"), Decimal("5"))],
        )

    async def generate_and_read_issued_original(self, *, expected_status="validated_candidate", blank=False):
        """Use the actual generation reader result as the edit fault-double baseline."""
        self.assertIsNone(self.reader.record)
        self.assertEqual(self.staged, [])
        starting_reads = len(self.original_authority.reads)
        starting_writes = self.original_authority.state.writes
        try:
            response = await self.send(generation.ENDPOINT, self.payload)
            if response.status_code != 200:
                return response
            self.assertEqual(len(self.staged), 1)
            request, trusted, result = self.staged[0]
            body = response.json()
            self.assertEqual(body["status"], result.status.value)
            self.safety(body)
            if result.status not in (
                FeedbackServiceStatus.VALIDATED_CANDIDATE, FeedbackServiceStatus.VALIDATED_FALLBACK,
            ):
                self.assertIsNone(body["draft"])
                self.assertIsNone(body["original_content_fingerprint"])
                self.assertEqual(self.original_authority.reads[starting_reads:], [])
                self.assertEqual(self.original_authority.state.writes, starting_writes)
                return response
            self.assertEqual(body["status"], expected_status)
            self.assertEqual(result.input_fingerprint, compute_feedback_input_fingerprint(request))
            self.assertEqual(result.input_fingerprint, body["input_fingerprint"])
            self.assertEqual(result.input_fingerprint, result.draft.input_fingerprint)
            self.assertEqual(FeedbackDraft.model_validate(body["draft"]), result.draft)
            self.assertIs(result.draft.generated_by, result.returned_source)
            self.assertEqual(body["returned_source"], result.returned_source.value)
            original_digest = compute_original_feedback_content_fingerprint(result.draft)
            self.assertEqual(original_digest, body["original_content_fingerprint"])
            self.assertEqual(tuple(row.awarded_marks for row in request.criteria),
                             (Decimal("0"),) * 3 if blank else (Decimal("2"), Decimal("0.5"), Decimal("0")))
            self.check_mark_summary(body, blank=blank)
            self.assertEqual(self.original_authority.state.writes, starting_writes + 1)
            generation_reads = self.original_authority.reads[starting_reads:]
            self.assertEqual(len(generation_reads), 1)
            lookup, issued = generation_reads[0]
            self.assertEqual(lookup, dict(
                teacher_username=trusted["access_context"].principal_id,
                source=trusted["expected_source"],
                input_fingerprint=result.input_fingerprint,
                original_content_fingerprint=original_digest,
            ))
            self.assertEqual(
                issued,
                api.TrustedOriginalFeedback(
                    lookup["teacher_username"], lookup["source"], result.draft,
                    result.input_fingerprint, original_digest, result.returned_source, True,
                ),
            )
            self.reader.record = issued
            return response
        finally:
            self.staged.clear()

    def accepted_edit(self, response, submitted, original, *, blank=False):
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.safety(body)
        self.assertEqual(body["status"], "checks_passed")
        self.assertEqual(body["issues"], [])
        self.assertEqual(body["word_count"], len(submitted["edited_text"].split()))
        candidate = FeedbackEditedCandidateResponse.model_validate(body["candidate"])
        self.assertEqual(candidate.feedback_text, submitted["edited_text"])
        self.assertEqual(candidate.criterion_ids, tuple(submitted["criterion_ids"]))
        self.assertEqual(candidate.evidence_span_ids, tuple(submitted["evidence_span_ids"]))
        self.assertEqual(candidate.input_fingerprint, original.input_fingerprint)
        self.assertEqual(candidate.original_content_fingerprint, original.original_content_fingerprint)
        self.assertEqual(candidate.original_generation_source, original.generation_source)
        self.assertEqual(candidate.original_generated_at, original.draft.generated_at)
        digest = compute_edited_feedback_content_fingerprint(EditedFeedbackCandidate(**candidate.model_dump()))
        self.assertEqual(candidate.edited_content_fingerprint, digest)
        self.check_mark_summary(body, blank=blank)
        return digest

    async def test_A_registered_routes_dispatch_and_publish_typed_contracts(self):
        paths = self.app.openapi()["paths"]
        self.assertEqual(set(paths), {generation.ENDPOINT, editing.EDIT})
        operations = set()
        pairs = (
            (generation.ENDPOINT, feedback.generate_feedback, "FeedbackGenerationRequest", "FeedbackGenerationResponse"),
            (editing.EDIT, feedback.validate_feedback_edit, "FeedbackEditValidationRequest", "FeedbackEditValidationResponse"),
        )
        self.assertEqual(sum(getattr(route, "original_router", None) is feedback.router for route in self.app.routes), 1)
        routes = [route for route in feedback.router.routes if isinstance(route, APIRoute)]
        self.assertEqual(Counter(route.path for route in routes), Counter(paths.keys()))
        for path, handler, request_model, response_model in pairs:
            with self.subTest(path=path):
                route = next(route for route in routes if route.path == path)
                self.assertIsInstance(route, FeedbackRoute)
                self.assertIs(route.endpoint, handler)
                self.assertEqual(route.methods, {"POST"})
                self.assertIn(api.require_feedback_teacher, {item.call for item in route.dependant.dependencies})
                self.assertEqual(set(paths[path]), {"post"})
                operation = paths[path]["post"]
                self.assertTrue(operation["security"])
                self.assertNotIn(operation["operationId"], operations)
                operations.add(operation["operationId"])
                self.assertTrue(operation["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith("/" + request_model))
                self.assertTrue(operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith("/" + response_model))
                data = self.payload if path == generation.ENDPOINT else self.edit_body()
                self.blocked(await self.send(path, data, headers={}), 401)
        edit_route = next(route for route in routes if route.path == editing.EDIT)
        self.assertNotIn(api.get_feedback_service, {item.call for item in edit_route.dependant.dependencies})

    def test_B_shared_entry_point_registers_the_existing_router_once(self):
        spec = importlib.util.find_spec("app.main")
        tree = ast.parse(spec.loader.get_source("app.main"))
        aliases = [
            item.asname or item.name for statement in tree.body
            if isinstance(statement, ast.ImportFrom) and statement.module == "app.routes.feedback"
            for item in statement.names if item.name == "router"
        ]
        self.assertEqual(len(aliases), 1)
        includes = [
            call for call in ast.walk(tree)
            if isinstance(call, ast.Call) and ast.unparse(call.func) == "app.include_router"
            and call.args and ast.unparse(call.args[0]) == aliases[0]
        ]
        self.assertEqual(len(includes), 1)
        self.assertEqual(len(includes[0].args), 1)
        self.assertEqual(includes[0].keywords, [])

    async def test_C_unconfigured_defaults_fail_closed_for_both_endpoints(self):
        self.assertIsNone(api.get_feedback_sources())
        self.assertIsNone(api.get_feedback_original_reader())
        del self.app.dependency_overrides[api.get_feedback_sources]
        del self.app.dependency_overrides[api.get_feedback_original_reader]
        for path, body in ((generation.ENDPOINT, self.payload), (editing.EDIT, self.edit_body())):
            with self.subTest(path=path):
                self.blocked(await self.send(path, body, headers={}), 401)
                self.blocked(await self.send(path, body), 503, "Trusted feedback sources are unavailable.")
        self.app.dependency_overrides[api.get_feedback_sources] = lambda: self.sources
        self.blocked(await self.edit(), 503, "Trusted original feedback retrieval is unavailable.")
        self.assertEqual(self.repo_opens, 0)
        self.assertEqual(self.service_opens, 0)
        self.assertEqual(self.reader.calls, [])

    async def test_D_E_F_complete_pipeline_in_all_three_outcomes(self):
        cases = (
            ("template", None, "validated_candidate", "template"),
            ("llm", provider_fixtures.FakeClient(), "validated_candidate", "llm_api"),
            ("llm", provider_fixtures.FakeClient(FeedbackLLMRequestError(503)), "validated_fallback", "template"),
        )
        for mode, provider, outcome, provenance in cases:
            with self.subTest(mode=mode, status=outcome):
                self.fake_provider = provider
                self.reader = editing.OriginalReader(None)
                starts = self.service_opens
                with localcontext() as context:
                    context.prec = 1
                    generated = await self.generate_and_read_issued_original(expected_status=outcome)
                    self.assertEqual(generated.status_code, 200, generated.text)
                    prior = generated.json()
                    self.assertEqual(prior["requested_mode"], mode)
                    self.assertEqual(prior["returned_source"], provenance)
                    self.assertIs(prior["fallback_attempted"], outcome == "validated_fallback")
                    data = self.edit_body(prior) | {"edited_text": "  " + editing.PROSE.replace("Connect", "Connect caf\u00e9", 1) + "\n\t"}
                    original = self.reader.record
                    decisions = self.sources.fixture.model_dump(mode="python")
                    self.accepted_edit(await self.edit(data), data, original)
                self.assertEqual(self.sources.fixture.model_dump(mode="python"), decisions)
                self.assertEqual(self.service_opens, starts + 1)
                lookup = dict(
                    teacher_username=self.teacher.username, source=self.sources.scope,
                    input_fingerprint=original.input_fingerprint,
                    original_content_fingerprint=original.original_content_fingerprint,
                )
                self.assertEqual(self.reader.calls, [lookup, lookup])
                if provider is not None:
                    self.assertEqual(len(provider.calls), 1)

    async def test_G_review_only_generation_cannot_authorize_editing(self):
        for status in (401, 403):
            with self.subTest(provider_status=status):
                self.fake_provider = provider_fixtures.FakeClient(FeedbackLLMRequestError(status))
                response = await self.generate_and_read_issued_original()
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                self.assertEqual(body["status"], "needs_teacher_review")
                for field in ("draft", "trusted_mark_summary", "input_fingerprint", "original_content_fingerprint"):
                    self.assertIsNone(body[field])
                self.assertIsNone(self.reader.record)
                self.assertNotIn("www-authenticate", response.headers)
                self.safety(body)
                self.blocked(await self.edit(), 404)
                self.assertEqual(len(self.fake_provider.calls), 1)

    async def test_G_failed_generation_projection_leaves_no_usable_original(self):
        with patch.object(feedback, "compute_original_feedback_content_fingerprint",
                          side_effect=ValueError(editing.PRIVATE)):
            result = await self.generate_and_read_issued_original()
        self.blocked(result, 503, "The generated feedback identity could not be verified.")
        self.assertEqual(self.service_invocations[-1].await_count, 1)
        self.assertEqual(self.staged, [])
        self.assertIsNone(self.reader.record)
        self.blocked(await self.edit(), 404)

    async def test_H_unsuitable_edits_cannot_change_registered_marks(self):
        generated = await self.generate_and_read_issued_original()
        data = self.edit_body(generated.json())
        for change, issue in (
            ({"edited_text": "Practice explaining inheritance with a short example."}, "word_count_out_of_range"),
            ({"evidence_span_ids": ["invented-span"]}, "unknown_evidence_reference"),
            ({"edited_text": editing.PROSE + " The total is 10/10."}, "unverified_edited_grading_claim"),
            ({"edited_text": "Good overall effort." + " generic" * 45}, "actionable_improvement_not_detected"),
        ):
            with self.subTest(issue=issue):
                response = await self.edit(data | change)
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                self.safety(body)
                self.assertEqual(body["status"], "failed_checks")
                self.assertIsNone(body["candidate"])
                self.assertIsNone(body["trusted_mark_summary"])
                self.assertIn(issue, {item["code"] for item in body["issues"]})
                self.assertEqual(self.sources.fixture.total_awarded_marks, Decimal("2.5"))
                self.assertEqual(self.sources.fixture.criteria[2].status, CriterionStatus.MISSING)

    async def test_J_K_W_source_failures_before_generation_and_original_retrieval(self):
        current_fixture = self.sources.fixture
        cases = (
            ("assessment", 404, lambda: setattr(self, "owner", False)),
            ("question", 404, lambda: setattr(self, "question_exists", False)),
            ("answer", 404, lambda: self.change_source("answer")),
            ("rubric", 409, lambda: self.change_source("rubric version")),
            ("transcript", 409, lambda: setattr(self.sources, "transcript", None)),
            ("fixture", 503, lambda: setattr(self.sources, "fixture", None)),
            ("real data", 403, lambda: setattr(self.sources, "fixture",
                                               current_fixture.model_copy(update={"provenance": InputProvenance.SERVER_VERIFIED}))),
        )
        for name, status, change in cases:
            with self.subTest(case=name):
                self.owner = self.question_exists = True
                self.install_fixture()
                change()
                self.blocked(await self.send(generation.ENDPOINT, self.payload), status)
                self.blocked(await self.edit(), status)
        self.assertEqual(self.service_opens, 0)
        self.assertEqual(self.reader.calls, [])

    async def test_L_N_original_scope_and_inter_request_freshness(self):
        for fact in ("rubric version", "transcript text", "evidence", "fixture"):
            with self.subTest(fact=fact):
                self.install_fixture()
                self.reader = editing.OriginalReader(None)
                generated = await self.generate_and_read_issued_original()
                data = self.edit_body(generated.json())
                self.change_source(fact)
                result = await self.edit(data)
                self.assertIn(result.status_code, (403, 409), result.text)
                self.blocked(result, result.status_code)
                self.assertEqual(self.reader.calls, [])

        self.install_fixture()
        self.reader = editing.OriginalReader(None)
        generated = await self.generate_and_read_issued_original()
        data = self.edit_body(generated.json())
        original = self.reader.record
        for record, status in (
            (None, 404),
            (replace(original, available=False), 404),
            (replace(original, teacher_username="other-teacher"), 404),
            (replace(original, draft=original.draft.model_copy(update={"feedback_text": original.draft.feedback_text + " "})), 409),
        ):
            with self.subTest(status=status):
                self.reader.record = record
                self.blocked(await self.edit(data), status)

    async def test_M_equal_total_new_decisions_still_invalidate_identity(self):
        prior = await self.generate_and_read_issued_original()
        old_digest = prior.json()["input_fingerprint"]
        config = fixtures._criteria_specs("mixed")
        config[0].update(status=CriterionStatus.PARTIAL, awarded_marks=Decimal("0.5"))
        config[1]["awarded_marks"] = Decimal("2")
        self.install_fixture(criteria_specs=config)
        self.assertEqual(self.sources.fixture.total_awarded_marks, Decimal("2.5"))
        self.assertNotEqual(self.payload["input_fingerprint"], old_digest)
        self.blocked(await self.edit(self.edit_body(prior.json()) | {"input_fingerprint": old_digest}), 409)
        self.assertEqual(self.reader.calls, [])

    async def test_O_generation_reread_rejects_stale_capture(self):
        for fact, expected in (("owner", 404), ("rubric version", 409), ("transcript text", 409),
                               ("evidence", 409), ("fixture", 409)):
            with self.subTest(fact=fact):
                self.owner = True
                self.install_fixture()
                self.fake_provider = generation.PausingProvider(provider_fixtures.FINAL)
                previous = self.service_opens
                task = asyncio.create_task(self.generate_and_read_issued_original())
                try:
                    await asyncio.wait_for(self.fake_provider.started.wait(), timeout=5)
                    self.change_source(fact)
                    self.fake_provider.resume.set()
                    self.blocked(await asyncio.wait_for(task, timeout=5), expected)
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                self.assertIsNone(self.reader.record)
                self.assertEqual(self.staged, [])
                self.assertEqual(self.service_opens, previous + 1)
                self.assertEqual(self.service_invocations[-1].await_count, 1)
                self.assertEqual(self.fake_provider.invocations, 1)

    async def test_P_edit_reread_rejects_change_while_original_lookup_waits(self):
        generated = await self.generate_and_read_issued_original()
        data = self.edit_body(generated.json())
        self.reader.wait = asyncio.Event()
        task = asyncio.create_task(self.edit(data))
        try:
            await asyncio.wait_for(self.reader.started.wait(), timeout=5)
            self.change_source("transcript text")
            self.reader.wait.set()
            self.blocked(await asyncio.wait_for(task, timeout=5), 409)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(len(self.reader.calls), 1)

    async def test_Q_public_decimal_boundary_applies_to_both_routes(self):
        generated = await self.generate_and_read_issued_original()
        published = generated.json()
        with patch.object(feedback, "validate_edited_feedback", wraps=feedback.validate_edited_feedback) as verify:
            for path, data in ((generation.ENDPOINT, self.payload), (editing.EDIT, self.edit_body(published))):
                for token in ("0.50000000000000001", '"0.50000000000000001"'):
                    with self.subTest(path=path, token=token):
                        raw = json.dumps(data).replace('"awarded_marks": "0.5"', f'"awarded_marks": {token}')
                        response = await (self.edit(data, raw=raw) if path == editing.EDIT
                                          else self.send(path, data, raw=raw))
                        self.blocked(response, 422)
            verify.assert_not_called()
        self.assertEqual(self.service_opens, 1)
        self.assertEqual(self.reader.calls, [])

    async def test_R_repeats_revalidate_exact_revisions_deterministically(self):
        prior = await self.generate_and_read_issued_original()
        a = self.edit_body(prior.json())
        b = a | {"edited_text": a["edited_text"] + " Compare both examples to the current rubric."}
        identities = []
        with patch.object(feedback, "validate_edited_feedback", wraps=feedback.validate_edited_feedback) as validate:
            for revision in (a, b, b):
                identities.append(self.accepted_edit(await self.edit(revision), revision, self.reader.record))
            self.assertEqual(validate.call_count, 3)
        self.assertNotEqual(identities[0], identities[1])
        self.assertEqual(identities[1], identities[2])
        lookup = dict(
            teacher_username=self.teacher.username, source=self.sources.scope,
            input_fingerprint=self.reader.record.input_fingerprint,
            original_content_fingerprint=self.reader.record.original_content_fingerprint,
        )
        self.assertEqual(self.reader.calls, [lookup, lookup] * 3)

    async def test_S_confirmed_blank_keeps_zero_marks_and_no_evidence(self):
        self.install_fixture("missing", **validation_fixtures.BLANK)
        prior = await self.generate_and_read_issued_original(blank=True)
        self.assertEqual(prior.json()["draft"]["evidence_span_ids"], [])
        data = self.edit_body(prior.json()) | {"evidence_span_ids": []}
        self.accepted_edit(await self.edit(data), data, self.reader.record, blank=True)

    async def test_T_private_errors_and_unexpected_defects_keep_safe_boundaries(self):
        for path, data in ((generation.ENDPOINT, self.payload), (editing.EDIT, self.edit_body())):
            with self.subTest(path=path):
                response = await self.send(path, data, raw='{"' + editing.PRIVATE + '":')
                self.blocked(response, 422)
        generated = await self.generate_and_read_issued_original()
        data = self.edit_body(generated.json())
        self.reader.error = RuntimeError(editing.PRIVATE)
        with self.assertRaisesRegex(RuntimeError, editing.PRIVATE):
            await self.edit(data)
        response = await self.edit(data, raise_errors=False)
        self.assertEqual(response.status_code, 500)
        self.assertNotIn(editing.PRIVATE, response.text)

    async def test_U_cancelled_generation_cannot_register_original(self):
        self.fake_provider = generation.PausingProvider(provider_fixtures.FINAL)
        task = asyncio.create_task(self.generate_and_read_issued_original())
        try:
            await asyncio.wait_for(self.fake_provider.started.wait(), timeout=5)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.fake_provider.invocations, 1)
        self.assertEqual(self.service_invocations[-1].await_count, 1)
        self.assertIsNone(self.reader.record)
        self.assertEqual(self.staged, [])
        self.blocked(await self.edit(), 404)

    async def test_V_semantic_screening_still_requires_teacher_review(self):
        generated = await self.generate_and_read_issued_original()
        data = self.edit_body(generated.json())
        data["edited_text"] += " Inheritance was explained correctly."
        self.accepted_edit(await self.edit(data), data, self.reader.record)
        self.assertEqual(self.sources.fixture.criteria[2].status, CriterionStatus.MISSING)
