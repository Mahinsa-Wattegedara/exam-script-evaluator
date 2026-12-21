"""Offline API tests using the installed auth, rubric, service and validator."""

import asyncio
from contextlib import ExitStack, asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, localcontext
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from fastapi import HTTPException

import test_feedback_api as generation_tests
import test_feedback_generators as fixtures
import test_feedback_llm as llm_fixtures
import test_feedback_validation as validation_fixtures
from app.routes import feedback
from app.schemas.feedback import CriterionStatus, GenerationSource, InputProvenance
from app.services.feedback import api_dependencies as api, factory, llm, service, template
from app.services.feedback.llm_client import FeedbackLLMRequestError, GeminiFeedbackClient
from app.services.feedback.validation import (
    EditedFeedbackCandidate,
    compute_edited_feedback_content_fingerprint,
    compute_original_feedback_content_fingerprint,
)
from app.schemas.feedback_api import FeedbackEditedCandidateResponse


EDIT = "/api/v1/module4/feedback/validate"
GENERATE = generation_tests.ENDPOINT
AUTH = generation_tests.AUTH
PROSE = (
    "Connect objects and classes to encapsulation so each example has a clear purpose. "
    "Write a Python example containing a parent class and a subclass, and explain how inheritance enables code reuse. "
    "Use the rubric to compare your examples with the relevant criterion."
)
PRIVATE = "SYNTHETIC-PRIVATE-MARKER"


class OriginalReader:
    def __init__(self, record):
        self.record = record
        self.calls = []
        self.error = None
        self.wait = None
        self.started = asyncio.Event()
        self.cancelled = False

    async def read_original(self, **lookup):
        self.calls.append(lookup)
        self.started.set()
        if self.wait is not None:
            try:
                await self.wait.wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        if self.error is not None:
            raise self.error
        return self.record


class FeedbackEditAPITests(unittest.IsolatedAsyncioTestCase):
    # Share setup and controlled transport helpers only, without inheriting
    # or rediscovering the 30 generation API test methods.
    _authenticate = generation_tests.FeedbackAPITests._authenticate
    install_fixture = generation_tests.FeedbackAPITests.install_fixture
    open_repository = generation_tests.FeedbackAPITests.open_repository
    open_service = generation_tests.FeedbackAPITests.open_service

    def setUp(self):
        generation_tests.FeedbackAPITests.setUp(self)
        self.teacher_active = True

    def rubric_transport(self, request):
        if not self.teacher_active and request.url.path.endswith("/app_users"):
            self.repo_requests.append(request)
            self.assertEqual(request.url.params["is_active"], "eq.true")
            return httpx.Response(200, json=[])
        return generation_tests.FeedbackAPITests.rubric_transport(self, request)

    async def establish_original(self, *, provider=None):
        request = self.sources.fixture.model_copy(deep=True)
        result = await service.FeedbackService(
            mode="template" if provider is None else "llm", llm_client=provider,
        ).generate(
            request, access_context=fixtures.make_teacher_owner_context(),
            expected_source=self.sources.scope, expected_approved_rubric=self.rubric,
            controlled_synthetic_fixture=self.sources.fixture,
        )
        self.assertIn(result.status, (service.FeedbackServiceStatus.VALIDATED_CANDIDATE,
                                      service.FeedbackServiceStatus.VALIDATED_FALLBACK))
        self.assertIsNotNone(result.draft)
        self.assertEqual(result.input_fingerprint, self.payload["input_fingerprint"])
        self.assertIs(result.returned_source, result.draft.generated_by)
        self.original = api.TrustedOriginalFeedback(
            self.teacher.username, self.sources.scope.model_copy(deep=True), result.draft,
            result.input_fingerprint, compute_original_feedback_content_fingerprint(result.draft),
            result.returned_source, True,
        )
        self.reader = OriginalReader(self.original)
        self.app.dependency_overrides[api.get_feedback_original_reader] = lambda: self.reader
        self.edit_body = self.payload | {
            "original_content_fingerprint": self.original.original_content_fingerprint,
            "edited_text": PROSE, "criterion_ids": ["C1", "C2", "C3"], "evidence_span_ids": [],
        }
        return result

    async def asyncSetUp(self):
        await self.establish_original()

    @asynccontextmanager
    async def edit_guards(self):
        failure = AssertionError("An edit attempted generation, configuration or provider use")
        old = self.app.dependency_overrides[api.get_feedback_service]

        def forbidden_dependency():
            raise failure

        self.app.dependency_overrides[api.get_feedback_service] = forbidden_dependency
        try:
            with ExitStack() as stack:
                for obj, name in (
                    (api, "load_feedback_settings"), (service.FeedbackService, "__init__"),
                    (service.FeedbackService, "generate"), (service, "create_feedback_generator"),
                    (factory, "create_feedback_generator"), (template.TemplateFeedbackGenerator, "generate"),
                    (llm.LLMFeedbackGenerator, "generate"), (GeminiFeedbackClient, "__init__"),
                    (GeminiFeedbackClient, "generate"), (llm_fixtures.FakeClient, "generate"),
                ):
                    stack.enter_context(patch.object(obj, name, side_effect=failure))
                yield
        finally:
            self.app.dependency_overrides[api.get_feedback_service] = old

    async def post(self, body=None, *, path=EDIT, headers=AUTH, raw=None, raise_errors=True):
        async def request():
            transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=raise_errors)
            async with httpx.AsyncClient(transport=transport, base_url="http://offline.test", trust_env=False) as client:
                if raw is not None:
                    return await client.post(path, content=raw, headers=headers | {"Content-Type": "application/json"})
                default = self.edit_body if path == EDIT else self.payload
                return await client.post(path, json=default if body is None else body, headers=headers)

        if path == EDIT:
            async with self.edit_guards():
                return await request()
        return await request()

    def assert_error(self, response, status):
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(set(response.json()), {"detail"})
        self.assertNotIn(PRIVATE, response.text)
        self.assertEqual(self.service_opens, 0)

    def assert_rejected(self, response, code):
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "failed_checks")
        self.assertIsNone(body["candidate"])
        self.assertIsNone(body["trusted_mark_summary"])
        self.assertIn(code, {item["code"] for item in body["issues"]})
        self.assertTrue(body["requires_teacher_review"])
        self.assertFalse(body["real_publication_allowed"])
        self.assertNotIn(PRIVATE, response.text)
        self.assertEqual(self.service_opens, 0)
        return body

    def assert_edit(self, response, *, expected=None, total="2.5"):
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "checks_passed")
        self.assertEqual(body["issues"], [])
        self.assertTrue(body["requires_teacher_review"])
        self.assertFalse(body["real_publication_allowed"])
        self.assertEqual(Decimal(body["trusted_mark_summary"]["total_awarded"]), Decimal(total))
        self.assertEqual(Decimal(body["trusted_mark_summary"]["total_maximum"]), Decimal("10"))
        expected = self.edit_body if expected is None else expected
        candidate = FeedbackEditedCandidateResponse.model_validate(body["candidate"])
        self.assertEqual(candidate.feedback_text, expected["edited_text"])
        self.assertEqual(candidate.criterion_ids, tuple(expected["criterion_ids"]))
        self.assertEqual(candidate.evidence_span_ids, tuple(expected["evidence_span_ids"]))
        self.assertEqual(candidate.original_generation_source, self.original.generation_source)
        self.assertEqual(candidate.original_generated_at, self.original.draft.generated_at)
        self.assertEqual(candidate.input_fingerprint, self.original.input_fingerprint)
        self.assertEqual(candidate.original_content_fingerprint, self.original.original_content_fingerprint)
        canonical = EditedFeedbackCandidate(**candidate.model_dump())
        self.assertEqual(candidate.edited_content_fingerprint, compute_edited_feedback_content_fingerprint(canonical))
        self.assertEqual(body["word_count"], len(expected["edited_text"].split()))
        self.assertEqual(self.service_opens, 0)
        return body

    async def test_A_template_original_exact_contract_and_low_decimal_precision(self):
        operation = self.app.openapi()["paths"]
        self.assertEqual(set(operation), {GENERATE, EDIT})
        validate = operation[EDIT]["post"]
        self.assertTrue(validate["security"])
        self.assertTrue(validate["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith(
            "/FeedbackEditValidationRequest"
        ))
        data = self.edit_body | {
            "edited_text": "  " + PROSE.replace("Connect", "Connect café", 1) + "\n\t",
            "criterion_ids": ["C3", "C1", "C2"],
            "evidence_span_ids": ["span-c2", "span-c1"],
        }
        original_bytes = self.original.draft.model_dump(mode="python")
        fixture_bytes = self.sources.fixture.model_dump(mode="python")
        with localcontext() as context:
            context.prec = 1
            response = await self.post(data)
        marks = self.assert_edit(response, expected=data)["trusted_mark_summary"]["criteria"]
        self.assertEqual(
            [(row["status"], Decimal(row["awarded_marks"]), Decimal(row["max_marks"])) for row in marks],
            [("COVERED", Decimal("2"), Decimal("2")), ("PARTIAL", Decimal("0.5"), Decimal("3")),
             ("MISSING", Decimal("0"), Decimal("5"))],
        )
        self.assertEqual(self.original.draft.model_dump(mode="python"), original_bytes)
        self.assertEqual(self.sources.fixture.model_dump(mode="python"), fixture_bytes)
        self.assertEqual(self.repo_opens, 2)
        lookup = dict(
            teacher_username=self.teacher.username, source=self.sources.scope,
            input_fingerprint=self.original.input_fingerprint,
            original_content_fingerprint=self.original.original_content_fingerprint,
        )
        self.assertEqual(self.reader.calls, [lookup, lookup])

    async def test_B_C_actual_llm_and_actual_validated_fallback_keep_provenance(self):
        for provider, status, expected in (
            (llm_fixtures.FakeClient(), service.FeedbackServiceStatus.VALIDATED_CANDIDATE, GenerationSource.LLM_API),
            (llm_fixtures.FakeClient(generation_tests.FeedbackLLMRequestError(503)),
             service.FeedbackServiceStatus.VALIDATED_FALLBACK, GenerationSource.TEMPLATE),
        ):
            with self.subTest(origin=expected.value):
                initial = await self.establish_original(provider=provider)
                self.assertEqual(initial.status, status)
                result = self.assert_edit(await self.post())
                self.assertEqual(result["candidate"]["original_generation_source"], expected.value)
                self.assertEqual(len(provider.calls), 1)

    async def test_D_word_limits_empty_and_actionable_content(self):
        opening = "Write an inheritance example that compares one parent class and one subclass."
        for words in (7, 39, 40, 100, 101):
            with self.subTest(words=words):
                text = ("Practice explaining inheritance with a short example." if words == 7
                        else opening + " detail" * (words - len(opening.split())))
                data = self.edit_body | {"edited_text": text}
                response = await self.post(data)
                if 40 <= words <= 100:
                    self.assert_edit(response, expected=data)
                else:
                    self.assert_rejected(response, "word_count_out_of_range")
        for text, code in (("", "empty_feedback"), ("   \n", "empty_feedback"),
                           ("Good overall effort." + " generic" * 45, "actionable_improvement_not_detected")):
            with self.subTest(code=code):
                self.assert_rejected(await self.post(self.edit_body | {"edited_text": text}), code)

    async def test_E_explicit_marks_and_status_rejected_academic_numbers_supported(self):
        for claim in ("The total is 10/10.", "C3: 5 marks.", "Inheritance: 5 marks.", "C3: COVERED."):
            with self.subTest(claim=claim):
                self.assert_rejected(await self.post(self.edit_body | {"edited_text": PROSE + " " + claim}),
                                     "unverified_edited_grading_claim")
        data = self.edit_body | {"edited_text": PROSE + " Compare version 1 and 2. Explain why 2 + 2 equals 4."}
        self.assert_edit(await self.post(data), expected=data)
        self.assertEqual(self.sources.fixture.criteria[2].status, CriterionStatus.MISSING)
        self.assertEqual(self.sources.fixture.total_awarded_marks, Decimal("2.5"))

    async def test_F_fabricated_evidence_and_uncovered_or_unknown_criteria(self):
        for fields, code in (
            ({"evidence_span_ids": ["fabricated-span"]}, "unknown_evidence_reference"),
            ({"criterion_ids": ["C1", "C2"]}, "incomplete_criterion_coverage"),
            ({"criterion_ids": ["C1", "C2", "fabricated"]}, "unknown_criterion_reference"),
        ):
            with self.subTest(code=code):
                self.assert_rejected(await self.post(self.edit_body | fields), code)

    async def test_G_both_endpoints_require_valid_teacher_session_and_challenge(self):
        for path in (EDIT, GENERATE):
            for headers in ({}, {"Authorization": "Bearer wrong-offline-session"}):
                with self.subTest(route=path, presented=bool(headers)):
                    denied = await self.post(path=path, headers=headers)
                    self.assert_error(denied, 401)
                    self.assertEqual(denied.headers["www-authenticate"], "Bearer")
        for role in ("ADMIN", "STUDENT"):
            self.teacher = self.teacher.model_copy(update={"role": role})
            for path in (EDIT, GENERATE):
                with self.subTest(route=path, role=role):
                    self.assert_error(await self.post(path=path), 403)
        self.assertEqual(self.reader.calls, [])
        self.assertEqual(self.repo_opens, 0)

    async def test_H_strict_active_teacher_and_owned_assessment_and_question(self):
        for name, status in (("teacher_active", 403), ("owner", 404), ("question_exists", 404)):
            for path in (EDIT, GENERATE):
                with self.subTest(gate=name, route=path):
                    setattr(self, name, False)
                    self.assert_error(await self.post(path=path), status)
                    setattr(self, name, True)
        self.assertEqual(self.reader.calls, [])
        self.assertEqual(self.sources.calls, [])

    async def test_I_original_scope_and_current_answer_script_are_independent(self):
        for field in ("assessment_id", "question_id", "answer_id", "script_code"):
            with self.subTest(record_scope=field):
                self.reader.record = replace(self.original, source=self.original.source.model_copy(update={field: "other"}))
                error = await self.post()
                self.assert_error(error, 404)
                self.assertNotIn(self.original.draft.feedback_text, error.text)
        self.reader.record = replace(self.original, teacher_username="other-teacher")
        self.assert_error(await self.post(), 404)
        self.reader.calls.clear()
        scope = self.sources.scope
        for field in ("answer_id", "script_code"):
            with self.subTest(current_scope=field):
                self.sources.scope = scope.model_copy(update={field: "other-current-scope"})
                self.assert_error(await self.post(), 404)
        self.assertEqual(self.reader.calls, [])

    async def test_J_public_body_rejects_original_and_forged_authority_fields(self):
        for field in (
            "original_draft", "original_feedback_text", "expected_generation_source", "original_generated_at",
            "controlled_synthetic_fixture", "access_context", "assessment_owner_id", "teacher_username", "role",
            "approved_transcript", "rubric_contents", "provenance", "provider", "model",
            "base_url", "api_key", "mode", "max_retries", "total_awarded", "previously_validated",
            "approved", "approval_status", "real_publication_allowed", PRIVATE,
        ):
            with self.subTest(field=field):
                error = await self.post(self.edit_body | {field: PRIVATE})
                self.assert_error(error, 422)
                self.assertEqual(error.json(), {"detail": "Invalid edited feedback validation request."})
        nested = dict(self.edit_body["criteria"][0], approved=PRIVATE)
        self.assert_error(await self.post(self.edit_body | {"criteria": [nested, *self.edit_body["criteria"][1:]]}), 422)
        self.assertEqual(self.reader.calls, [])
        self.assertEqual(self.repo_opens, 0)

    async def test_public_shape_bounds_and_exact_raw_decimal_contract(self):
        base = self.edit_body
        for key in ("input_fingerprint", "original_content_fingerprint"):
            with self.subTest(required=key):
                self.assert_error(await self.post({k: v for k, v in base.items() if k != key}), 422)
        changes = (
            {"input_fingerprint": "A" * 64}, {"original_content_fingerprint": "not-a-digest"},
            {"assessment_id": " whitespace"}, {"rubric_version": "1"}, {"transcript_version": True},
            {"edited_text": 42}, {"edited_text": "é" * 16385},
            {"criterion_ids": ["C1", "C1"]}, {"evidence_span_ids": ["span-c1", "span-c1"]},
            {"criterion_ids": [" C1"]}, {"evidence_span_ids": ["x" * 257]},
            {"criterion_ids": [f"C{n}" for n in range(257)]},
            {"evidence_span_ids": [f"S{n}" for n in range(257)]},
        )
        for change in changes:
            with self.subTest(field=next(iter(change))):
                self.assert_error(await self.post(base | change), 422)
        # Send the escaped surrogate as wire JSON. Some clients reject the
        # Python string while encoding a request, before the API can see it.
        with self.subTest(field="edited_text", encoding="unpaired surrogate"):
            malformed = json.dumps(base | {"edited_text": "\ud800"}, ensure_ascii=True)
            self.assert_error(await self.post(raw=malformed), 422)
        raw = json.dumps(base)
        for token in ("0.50000000000000001", "0.5", "2"):
            with self.subTest(raw_numeric=token):
                self.assert_error(await self.post(raw=raw.replace('"awarded_marks": "0.5"', f'"awarded_marks": {token}')), 422)
        self.assertEqual(self.reader.calls, [])
        self.assertEqual(self.repo_opens, 0)

    async def test_K_L_unwired_and_missing_or_revoked_original(self):
        del self.app.dependency_overrides[api.get_feedback_original_reader]
        self.assert_error(await self.post(), 503)
        self.assertEqual(self.repo_opens, 0)
        self.assertEqual(self.reader.calls, [])
        self.app.dependency_overrides[api.get_feedback_original_reader] = lambda: self.reader
        errors = []
        for record in (None, replace(self.original, available=False)):
            with self.subTest(available=record is not None):
                self.reader.record = record
                response = await self.post()
                self.assert_error(response, 404)
                errors.append(response.json())
        self.assertEqual(errors[0], errors[1])

    async def test_M_independent_digests_and_original_integrity(self):
        original = self.original.draft
        mutations = (
            {"feedback_text": original.feedback_text + " "},
            {"criterion_ids": list(reversed(original.criterion_ids))},
            {"evidence_span_ids": ["span-c1"]},
            {"generated_at": original.generated_at + timedelta(seconds=1)},
            {"generated_by": GenerationSource.LLM_API},
            {"input_fingerprint": "1" * 64},
        )
        for updates in mutations:
            with self.subTest(field=next(iter(updates))):
                self.reader.record = replace(self.original, draft=original.model_copy(update=updates))
                self.assert_error(await self.post(), 409)
        for updates in ({"input_fingerprint": "1" * 64}, {"original_content_fingerprint": "2" * 64},
                        {"generation_source": GenerationSource.LLM_API}):
            with self.subTest(captured=next(iter(updates))):
                self.reader.record = replace(self.original, **updates)
                self.assert_error(await self.post(), 409)
        self.reader.record = self.original
        for key in ("input_fingerprint", "original_content_fingerprint"):
            with self.subTest(submitted=key):
                self.assert_error(await self.post(self.edit_body | {key: "0" * 64}), 409)

    async def test_original_is_detached_and_revalidated_even_when_hash_is_valid(self):
        draft = self.original.draft
        bad = draft.model_copy(update={"feedback_text": draft.feedback_text + " " + PROSE})
        digest = compute_original_feedback_content_fingerprint(bad)
        self.reader.record = replace(self.original, draft=bad, original_content_fingerprint=digest)
        self.assert_error(await self.post(self.edit_body | {"original_content_fingerprint": digest}), 409)
        self.reader.record = self.original
        original_lookup = self.sources.resolve_answer_scope

        async def source_lookup(**lookup):
            if len(self.reader.calls) == 2:
                draft.feedback_text = PRIVATE
            return await original_lookup(**lookup)

        expected = draft.model_copy(deep=True)
        with (
            patch.object(self.sources, "resolve_answer_scope", side_effect=source_lookup),
            patch.object(feedback, "validate_edited_feedback", wraps=feedback.validate_edited_feedback) as validate,
        ):
            response = await self.post()

        validate.assert_called_once()
        supplied_original = validate.call_args.args[1]
        self.assertIsNot(supplied_original, draft)
        self.assertEqual(supplied_original, expected)
        self.assertIsNot(supplied_original.criterion_ids, draft.criterion_ids)
        self.assertEqual(draft.feedback_text, PRIVATE)
        lookup = dict(
            teacher_username=self.teacher.username, source=self.sources.scope,
            input_fingerprint=self.original.input_fingerprint,
            original_content_fingerprint=self.original.original_content_fingerprint,
        )
        self.assertEqual(self.reader.calls[1:], [lookup, lookup])
        self.assert_error(response, 409)
        self.assertEqual(response.json()["detail"], "The original feedback binding is stale or could not be verified.")

    async def test_N_changed_selected_marks_including_equal_totals_cannot_rebind(self):
        for equal_total in (False, True):
            with self.subTest(equal_total=equal_total):
                specs = fixtures._criteria_specs("mixed")
                specs[1]["awarded_marks"] = Decimal("1")
                if equal_total:
                    specs[0].update(status=CriterionStatus.PARTIAL, awarded_marks=Decimal("0.5"))
                    specs[1]["awarded_marks"] = Decimal("2")
                self.install_fixture(criteria_specs=specs)
                self.assertEqual(self.sources.fixture.total_awarded_marks, Decimal("2.5") if equal_total else Decimal("3"))
                data = self.payload | {key: self.edit_body[key] for key in (
                    "input_fingerprint", "original_content_fingerprint", "edited_text", "criterion_ids", "evidence_span_ids",
                )}
                self.assert_error(await self.post(data), 409)
        self.assertEqual(self.reader.calls, [])

    def change_source(self, fact):
        scope, transcript = self.sources.scope, self.sources.transcript
        if fact == "owner":
            self.owner = False
        elif fact == "answer":
            self.sources.scope = scope.model_copy(update={"answer_id": "different-answer"})
        elif fact == "rubric version":
            self.rubric = self.rubric.model_copy(update={"version": self.rubric.version + 1})
        elif fact == "rubric contents":
            self.rubric = self.rubric.model_copy(update={
                "question": self.rubric.question.model_copy(update={"prompt": "Changed current marking prompt."}),
            })
        elif fact == "transcript version":
            self.sources.scope = scope.model_copy(update={"transcript_version": scope.transcript_version + 1})
        elif fact == "transcript text":
            self.sources.transcript = transcript.model_copy(update={"text": "Different approved synthetic text."})
        elif fact == "evidence":
            first, *others = transcript.evidence_spans
            self.sources.transcript = transcript.model_copy(update={
                "evidence_spans": (first.model_copy(update={"text": "Changed synthetic evidence."}), *others),
            })
        elif fact == "fixture":
            self.sources.fixture = fixtures.make_controlled_synthetic_fixture("partial")
        elif fact == "missing":
            self.sources.scope_error = HTTPException(503, PRIVATE)
        else:
            raise AssertionError("Unknown synthetic source change")

    async def test_O_current_rubric_transcript_and_evidence_binding(self):
        for fact, status in (("rubric version", 409), ("rubric contents", 403),
                             ("transcript version", 409), ("transcript text", 403), ("evidence", 403)):
            with self.subTest(fact=fact):
                self.install_fixture()
                self.change_source(fact)
                self.assert_error(await self.post(), status)
        self.assertEqual(self.reader.calls, [])

    async def test_P_changes_during_original_retrieval_are_rechecked(self):
        for fact, status in (
            ("owner", 404), ("answer", 404), ("rubric version", 409), ("rubric contents", 409),
            ("transcript version", 409), ("transcript text", 409), ("evidence", 409), ("fixture", 409), ("missing", 503),
        ):
            with self.subTest(fact=fact):
                self.owner = True
                self.install_fixture()
                self.reader = OriginalReader(self.original)
                self.reader.wait = asyncio.Event()
                calls = self.repo_opens
                task = asyncio.create_task(self.post())
                try:
                    await asyncio.wait_for(self.reader.started.wait(), timeout=5)
                    self.assertEqual(self.repo_opens - calls, 1)
                    self.change_source(fact)
                    self.reader.wait.set()
                    self.assert_error(await asyncio.wait_for(task, timeout=5), status)
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                self.assertEqual(self.repo_opens - calls, 2)
                self.assertEqual(len(self.reader.calls), 1)

    async def test_Q_revisions_and_noop_each_revalidate_with_deterministic_digests(self):
        texts = (PROSE, PROSE + " Use precise naming.", PROSE, self.original.draft.feedback_text)
        fingerprints = []
        with patch.object(feedback, "validate_edited_feedback", wraps=feedback.validate_edited_feedback) as check:
            for text in texts:
                data = self.edit_body | {"edited_text": text}
                result = self.assert_edit(await self.post(data), expected=data)
                fingerprints.append(result["candidate"]["edited_content_fingerprint"])
        self.assertEqual(check.call_count, 4)
        self.assertEqual(fingerprints[0], fingerprints[2])
        self.assertNotEqual(fingerprints[0], fingerprints[1])
        lookup = dict(
            teacher_username=self.teacher.username, source=self.sources.scope,
            input_fingerprint=self.original.input_fingerprint,
            original_content_fingerprint=self.original.original_content_fingerprint,
        )
        self.assertEqual(self.reader.calls, [lookup, lookup] * 4)

    async def test_R_confirmed_blank_keeps_zero_marks_and_empty_evidence(self):
        self.install_fixture("missing", **validation_fixtures.BLANK)
        await self.establish_original()
        result = self.assert_edit(await self.post(), total="0")
        self.assertEqual([Decimal(row["awarded_marks"]) for row in result["trusted_mark_summary"]["criteria"]],
                         [Decimal("0")] * 3)
        self.assertEqual(result["candidate"]["evidence_span_ids"], [])

    async def test_S_semantic_limit_still_requires_teacher_review(self):
        data = self.edit_body | {"edited_text": PROSE + " Inheritance was explained correctly."}
        result = self.assert_edit(await self.post(data), expected=data)
        self.assertEqual(result["trusted_mark_summary"]["criteria"][2]["status"], "MISSING")

    async def test_T_error_categories_consistent_for_both_routes(self):
        expected = {"malformed": 422, "stale": 409, "unavailable": 503}
        for path in (GENERATE, EDIT):
            for condition in expected:
                with self.subTest(condition=condition, route=path):
                    if condition == "malformed":
                        response = await self.post(path=path, raw='{"broken":"'+PRIVATE)
                    elif condition == "stale":
                        data = self.payload if path == GENERATE else self.edit_body
                        response = await self.post(data | {"input_fingerprint": "0" * 64}, path=path)
                    else:
                        self.sources.scope_error = HTTPException(503, PRIVATE)
                        response = await self.post(path=path)
                        self.sources.scope_error = None
                    self.assert_error(response, expected[condition])
                    if condition == "malformed":
                        name = "feedback generation" if path == GENERATE else "edited feedback validation"
                        self.assertEqual(response.json(), {"detail": f"Invalid {name} request."})
        self.assertEqual(self.reader.calls, [])

    async def test_U_private_errors_sanitized_unexpected_defects_still_raise(self):
        with self.assertNoLogs("app.services.feedback", level="INFO"):
            for error, status in (
                (HTTPException(401, PRIVATE, headers={"WWW-Authenticate": PRIVATE}), 404),
                (HTTPException(409, PRIVATE), 409),
                (HTTPException(503, PRIVATE), 503),
                (httpx.ReadTimeout(PRIVATE), 503),
            ):
                with self.subTest(status=status):
                    self.reader.error = error
                    response = await self.post()
                    self.assert_error(response, status)
                    self.assertNotIn("www-authenticate", response.headers)
        self.reader.error = RuntimeError(PRIVATE)
        with self.assertRaisesRegex(RuntimeError, PRIVATE):
            await self.post()
        failure = await self.post(raise_errors=False)
        self.assertEqual(failure.status_code, 500)
        self.assertNotIn(PRIVATE, failure.text)

    async def test_real_session_verification_at_the_mock_supabase_transport(self):
        from app.routes import approved_rubrics
        from app.services.auth import crypto_service, supabase_auth

        calls = []
        db_role = "TEACHER"

        def lookup(request):
            calls.append(request)
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.host, "session.test")
            self.assertEqual(request.url.path, "/rest/v1/app_users")
            self.assertEqual(request.url.params["username"], f"eq.{self.teacher.username}")
            return httpx.Response(200, json=[{
                "username": self.teacher.username, "display_name": "Offline actor",
                "is_active": True, "role": db_role,
            }])

        def open_lookup_client(**options):
            return httpx.AsyncClient(
                **options, transport=httpx.MockTransport(lookup), trust_env=False,
            )

        def bearer(user):
            return {"Authorization": "Bearer " + crypto_service.sign_session_jwt(user)}

        offline_secret = "test-only-feedback-api-signing-value"
        with (
            patch.object(approved_rubrics, "validate_session_token", supabase_auth.validate_session_token),
            patch.object(supabase_auth, "_get_jwt_secret", return_value=offline_secret),
            patch.object(crypto_service, "_get_jwt_secret", return_value=offline_secret),
            patch.object(supabase_auth, "_get_supabase_config", return_value=("https://session.test", "offline")),
            patch.object(supabase_auth, "httpx", SimpleNamespace(AsyncClient=open_lookup_client)),
        ):
            self.assert_error(await self.post(headers={}), 401)
            self.assert_error(await self.post(headers=AUTH), 401)
            self.assertEqual(calls, [])
            self.assert_edit(await self.post(headers=bearer(self.teacher)))
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(self.reader.calls), 2)
            for role in ("STUDENT", "ADMIN"):
                db_role = role
                for path in (EDIT, GENERATE):
                    with self.subTest(role=role, path=path):
                        actor = self.teacher.model_copy(update={"role": role})
                        self.assert_error(await self.post(path=path, headers=bearer(actor)), 403)
            self.assertEqual(len(calls), 5)
            self.assertEqual(len(self.reader.calls), 2)

    async def test_auth_errors_use_fixed_detail_and_only_real_challenge_header(self):
        for status in (401, 403, 503):
            self.authenticate.side_effect = None
            self.authenticate.return_value = (False, None, status, PRIVATE)
            for path in (EDIT, GENERATE):
                with self.subTest(status=status, route=path):
                    response = await self.post(path=path)
                    self.assert_error(response, status)
                    self.assertEqual(response.headers.get("www-authenticate"), "Bearer" if status == 401 else None)
        self.assertEqual(self.reader.calls, [])
        self.assertEqual(self.repo_opens, 0)

    async def test_V_cancellation_propagates_and_closes_rubric_resources(self):
        blocked = asyncio.Event()
        clients = []

        async def transport(_request):
            blocked.set()
            await asyncio.Event().wait()

        @asynccontextmanager
        async def open_pending():
            async with httpx.AsyncClient(transport=httpx.MockTransport(transport), trust_env=False) as client:
                clients.append(client)
                yield self.repo_class(client)

        self.app.dependency_overrides[api.get_feedback_rubric_repository] = lambda: open_pending
        for phase in ("rubric", "original"):
            with self.subTest(phase=phase):
                if phase == "original":
                    self.app.dependency_overrides[api.get_feedback_rubric_repository] = lambda: self.open_repository
                    self.reader.wait = asyncio.Event()
                task = asyncio.create_task(self.post())
                try:
                    reached = blocked if phase == "rubric" else self.reader.started
                    await asyncio.wait_for(reached.wait(), timeout=5)
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(len(clients), 1)
        self.assertTrue(clients[0].is_closed)
        self.assertTrue(self.reader.cancelled)
        self.assertEqual(self.service_opens, 0)

    async def test_W_missing_or_real_data_fixture_fails_before_edit_retrieval(self):
        fixture = self.sources.fixture
        for controlled, status in (
            (None, 503),
            (fixture.model_copy(update={"provenance": InputProvenance.SERVER_VERIFIED}), 403),
            (fixture.model_copy(update={"answer_id": "other-answer"}), 403),
        ):
            with self.subTest(status=status):
                self.sources.fixture = controlled
                self.assert_error(await self.post(), status)
        self.assertEqual(self.reader.calls, [])
        self.assertNotIn("transcript", [name for name, _ in self.sources.calls])
