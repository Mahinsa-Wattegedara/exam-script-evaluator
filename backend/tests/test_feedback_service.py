"""Offline feedback service regressions using independent synthetic authorization facts."""

import asyncio
from dataclasses import FrozenInstanceError, replace
from datetime import datetime
from decimal import Decimal, localcontext
import inspect
import json
import logging
import socket
import unittest
from unittest.mock import call, patch

import httpx

with patch.object(httpx.AsyncClient, "__init__", side_effect=AssertionError("HTTP client on import")), \
     patch.object(httpx.AsyncClient, "send", side_effect=AssertionError("HTTP request on import")):
    from app.services.feedback import service

import test_feedback_generators as fixtures
import test_feedback_llm as llm_fixtures
from test_feedback_validation import BLANK, MIXED_TEXT, make_draft, sample

from app.schemas.feedback import (
    AnswerEvidenceStatus, CriterionStatus, FeedbackDraftStatus, FeedbackEligibilityStatus, GenerationSource, InputProvenance,
    compute_feedback_input_fingerprint, evaluate_feedback_input_eligibility,
)
from app.services.feedback import llm_client as provider
from app.services.feedback.base import FeedbackGenerator
from app.services.feedback.factory import create_feedback_generator
from app.services.feedback.validation import (
    FeedbackValidationIssue, FeedbackValidationIssueCode, FeedbackValidationResult, FeedbackValidationStatus,
    validate_feedback_draft,
)

Status = service.FeedbackServiceStatus
Reason = service.FeedbackServiceFailureReason
Code = FeedbackValidationIssueCode
Category = provider.FeedbackLLMFailureCategory
Eligibility = FeedbackEligibilityStatus


def fake_client(text=MIXED_TEXT, **overrides):
    payload = {"feedback_text": text, "criterion_ids": ["C1", "C2", "C3"], "evidence_span_ids": []}
    return llm_fixtures.FakeClient(json.dumps(payload | overrides))


class ControlledStrategy:
    """Exercise defensive paths that the real generators normally prevent."""

    def __init__(self, draft=None, *, work=None):
        self.draft = draft
        self.work = work
        self.requests = []

    async def generate(self, request):
        self.requests.append(request)
        if self.work is not None:
            return await self.work(request)
        return self.draft


class FeedbackServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("Unexpected network")))
        self.enterContext(patch.object(socket, "getaddrinfo", side_effect=AssertionError("Unexpected DNS")))

    def assert_outcome(self, result, status, *, llm=0, template=0):
        self.assertIs(result.status, status)
        self.assertEqual((result.llm_invocations, result.template_invocations), (llm, template))
        self.assertIs(result.fallback_attempted, result.requested_mode == "llm" and template == 1)
        self.assertTrue(result.requires_teacher_review)
        self.assertFalse(result.real_publication_allowed)
        self.assertTrue(result.message)
        if status in (Status.BLOCKED_INPUT, Status.NEEDS_TEACHER_REVIEW):
            self.assertIsNone(result.draft)
            self.assertIsNone(result.returned_source)
            self.assertIsNone(result.input_fingerprint)
            self.assertIsNotNone(result.primary_failure)
        if status is Status.BLOCKED_INPUT:
            self.assertIsNone(result.trusted_mark_summary)

    def assert_bound(self, result, request, source):
        fingerprint = compute_feedback_input_fingerprint(request)
        self.assertIs(result.returned_source, source)
        self.assertIs(result.draft.generated_by, source)
        self.assertIs(result.draft.status, FeedbackDraftStatus.DRAFT_READY)
        self.assertEqual(result.input_fingerprint, fingerprint)
        self.assertEqual(result.draft.input_fingerprint, fingerprint)

    async def generated(self, client, request, trusted):
        return await service.FeedbackService(mode="llm", llm_client=client).generate(request, **trusted)

    async def test_actual_factory_and_common_validator_in_both_modes(self):
        self.assertTrue(inspect.iscoroutinefunction(service.FeedbackService.generate))
        self.assertTrue(inspect.iscoroutinefunction(FeedbackGenerator.generate))
        self.assertIs(service.create_feedback_generator, create_feedback_generator)
        self.assertIs(service.validate_feedback_draft, validate_feedback_draft)
        self.assertIs(service.evaluate_feedback_input_eligibility, evaluate_feedback_input_eligibility)
        request, trusted = sample()
        policy = evaluate_feedback_input_eligibility(request, **trusted)
        self.assertIsNot(request, trusted["controlled_synthetic_fixture"])
        self.assertTrue(policy.eligible and policy.synthetic_only)
        self.assertFalse(policy.real_publication_allowed)

        fake = fake_client()
        with patch.object(httpx.AsyncClient, "__init__", side_effect=AssertionError("HTTP client constructed")), \
             patch.object(provider.GeminiFeedbackClient, "__init__", side_effect=AssertionError("Provider constructed")), \
             patch.object(service, "create_feedback_generator", wraps=create_feedback_generator) as factory, \
             patch.object(service, "validate_feedback_draft", wraps=validate_feedback_draft) as validator:
            template = await service.FeedbackService().generate(request, **trusted)
            llm = await self.generated(fake, request, trusted)
        self.assertEqual(factory.call_args_list, [call("template"), call("llm", llm_client=fake)])
        self.assertEqual([inv.kwargs["expected_generation_source"] for inv in validator.call_args_list],
                         [GenerationSource.TEMPLATE, GenerationSource.LLM_API])
        self.assert_outcome(template, Status.VALIDATED_CANDIDATE, template=1)
        self.assert_outcome(llm, Status.VALIDATED_CANDIDATE, llm=1)
        self.assert_bound(template, request, GenerationSource.TEMPLATE)
        self.assert_bound(llm, request, GenerationSource.LLM_API)
        self.assertEqual(template.requested_mode, "template")
        self.assertEqual(llm.requested_mode, "llm")
        self.assertEqual(llm.draft.feedback_text, MIXED_TEXT)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(llm.trusted_mark_summary, template.trusted_mark_summary)
        self.assertEqual(llm.trusted_mark_summary.total_awarded, Decimal("2.5"))
        with self.assertRaises(FrozenInstanceError):
            llm.status = Status.BLOCKED_INPUT

    async def test_detached_draft_preserves_validated_fields_and_sanitizes_warnings(self):
        request, trusted = sample()
        draft = make_draft(request, warnings=["provider-controlled-warning"])
        with patch.object(service, "create_feedback_generator", return_value=ControlledStrategy(draft)):
            result = await self.generated(fake_client(), request, trusted)
        self.assert_outcome(result, Status.VALIDATED_CANDIDATE, llm=1)
        self.assertIsNot(result.draft, draft)
        self.assertEqual(result.draft.model_dump(exclude={"warnings"}), draft.model_dump(exclude={"warnings"}))
        self.assertEqual(result.draft.warnings, ["Synthetic feedback candidate. Teacher review and approval are required before release."])
        self.assertEqual(draft.warnings, ["provider-controlled-warning"])
        result.draft.criterion_ids.clear()
        self.assertEqual(draft.criterion_ids, ["C1", "C2", "C3"])

    async def test_configuration_and_template_independence(self):
        with patch.object(httpx.AsyncClient, "__init__", side_effect=AssertionError("HTTP client constructed")), \
             patch.object(provider.GeminiFeedbackClient, "__init__", side_effect=AssertionError("Provider constructed")), \
             patch.object(service, "create_feedback_generator", wraps=create_feedback_generator) as factory:
            for configuration in ({"mode": "fake-mode-marker"}, {"mode": "llm"}, {"mode": "llm", "llm_client": object()}):
                with self.subTest(configuration=configuration), self.assertRaises(provider.FeedbackLLMConfigurationError) as raised:
                    service.FeedbackService(**configuration)
                self.assertNotIn("fake-mode-marker", str(raised.exception))
            factory.assert_not_called()
            request, trusted = sample()
            unused = llm_fixtures.FakeClient(AssertionError("Template invoked a provider"))
            result = await service.FeedbackService(llm_client=unused).generate(request, **trusted)
            factory.assert_called_once_with("template")
        self.assert_outcome(result, Status.VALIDATED_CANDIDATE, template=1)
        self.assertEqual(unused.calls, [])

    async def test_eligibility_precedes_factory_for_every_untrusted_variant(self):
        request, trusted = sample()
        access = "access_context"
        reference = "controlled_synthetic_fixture"
        stale = Eligibility.BLOCKED_STALE_SOURCE
        cases = [
            ("no auth", request, {access: None}, Eligibility.BLOCKED_AUTHENTICATION),
            ("invalid context", request, {access: object()}, Eligibility.BLOCKED_AUTHENTICATION),
            ("unauthenticated", request, {access: fixtures.make_teacher_owner_context(authenticated=False)}, Eligibility.BLOCKED_AUTHENTICATION),
            ("wrong role", request, {access: fixtures.make_teacher_owner_context(role="STUDENT")}, Eligibility.BLOCKED_AUTHORIZATION),
            ("other owner", request, {access: fixtures.make_teacher_owner_context(assessment_owner_id="other-owner")}, Eligibility.BLOCKED_ASSESSMENT_OWNERSHIP),
            ("no source", request, {"expected_source": None}, Eligibility.BLOCKED_MISSING_SOURCE),
            ("no rubric", request, {"expected_approved_rubric": None}, Eligibility.BLOCKED_MISSING_RUBRIC),
            ("different approved rubric", request, {"expected_approved_rubric": fixtures.make_approved_rubric(question_text="Other question.")}, stale),
            ("no fixture", request, {reference: None}, Eligibility.BLOCKED_SYNTHETIC_FIXTURE),
            ("different fixture", request, {reference: fixtures.make_synthetic_request("missing")}, Eligibility.BLOCKED_SYNTHETIC_FIXTURE),
        ]
        for name, value in (
            ("assessment_id", "other-assessment"), ("question_id", "other-question"),
            ("answer_id", "other-answer"), ("script_code", "other-script"),
            ("rubric_id", "other-rubric"), ("rubric_version", 99), ("transcript_version", 99),
        ):
            wrong = trusted["expected_source"].model_copy(update={name: value})
            cases.append((name, request, {"expected_source": wrong}, stale))
        invalid = request.model_copy(deep=True)
        invalid.criteria[1].awarded_marks = Decimal("10")
        changed = request.model_copy(deep=True)
        changed.evidence_spans[0].text = "Changed synthetic evidence."
        changed.input_fingerprint = compute_feedback_input_fingerprint(changed)
        changed_transcript = request.model_copy(update={"approved_transcript": "Different synthetic transcript."})
        cases.extend((
            ("invalid nested marks", invalid, {}, Eligibility.BLOCKED_INVALID_INPUT),
            ("changed evidence with matching fingerprint", changed, {}, Eligibility.BLOCKED_SYNTHETIC_FIXTURE),
            ("changed transcript", changed_transcript, {}, Eligibility.BLOCKED_SYNTHETIC_FIXTURE),
            ("server_verified", request.model_copy(update={"provenance": InputProvenance.SERVER_VERIFIED}), {}, Eligibility.BLOCKED_UNVERIFIED_PROVENANCE),
            ("synthetic label alone", request, dict.fromkeys(trusted), Eligibility.BLOCKED_AUTHENTICATION),
        ))
        fake = fake_client()
        with patch.object(service, "create_feedback_generator") as factory:
            for name, candidate, overrides, expected in cases:
                with self.subTest(name=name):
                    result = await self.generated(fake, candidate, trusted | overrides)
                    self.assert_outcome(result, Status.BLOCKED_INPUT)
                    self.assertIs(result.eligibility_status, expected)
            with patch.object(service, "_validated_feedback_request_snapshot", side_effect=AssertionError("Fixture checked too late")):
                result = await self.generated(fake, request, trusted | {reference: request})
            self.assert_outcome(result, Status.BLOCKED_INPUT)
            self.assertIs(result.eligibility_status, Eligibility.BLOCKED_SYNTHETIC_FIXTURE)
            factory.assert_not_called()
        self.assertEqual(fake.calls, [])

    async def test_unavailable_evidence_and_confirmed_blank_stay_distinct(self):
        fake = fake_client()
        for state in (
            AnswerEvidenceStatus.TRANSCRIPT_MISSING, AnswerEvidenceStatus.OCR_FAILED,
            AnswerEvidenceStatus.NOT_ATTEMPTED, AnswerEvidenceStatus.NEEDS_REVIEW,
        ):
            with self.subTest(state=state), patch.object(service, "create_feedback_generator") as factory:
                request, trusted = sample("missing", answer_evidence_status=state, approved_transcript="",
                                          transcript_version=None, evidence_spans=[])
                result = await self.generated(fake, request, trusted)
                self.assert_outcome(result, Status.BLOCKED_INPUT)
                self.assertIs(result.eligibility_status, Eligibility.BLOCKED_MISSING_EVIDENCE)
                self.assertIn("Approved answer evidence is unavailable.", result.message)
                factory.assert_not_called()
        request, trusted = sample("missing", **BLANK)
        result = await service.FeedbackService().generate(request, **trusted)
        self.assert_outcome(result, Status.VALIDATED_CANDIDATE, template=1)
        self.assertIn("Starting activity:", result.draft.feedback_text)
        self.assertEqual(result.trusted_mark_summary.total_awarded, Decimal("0"))
        self.assertEqual(fake.calls, [])

    async def test_snapshot_survives_caller_mutation_and_fallback_uses_same_contents(self):
        request, trusted = sample()
        canonical = compute_feedback_input_fingerprint(request)
        request.input_fingerprint = "0" * 64
        original = request.model_dump(mode="python")
        trusted_before = {name: value.model_dump() for name, value in trusted.items() if name != "access_context"}
        reached, resume = asyncio.Event(), asyncio.Event()
        inspected = []

        async def paused(copy):
            self.assertIsNot(copy, request)
            self.assertIsNot(copy.criteria[1], request.criteria[1])
            self.assertIsNot(copy.evidence_spans[0], request.evidence_spans[0])
            self.assertEqual(copy.model_dump(mode="python"), original)
            reached.set()
            await resume.wait()
            raise provider.FeedbackLLMRequestError(503)

        def policy(snapshot, **context):
            self.assertIsNot(snapshot, request)
            self.assertEqual(snapshot.model_dump(mode="python"), original)
            for name, value in trusted_before.items():
                self.assertIsNot(context[name], trusted[name])
                self.assertEqual(context[name].model_dump(), value)
            inspected.append("eligibility")
            return evaluate_feedback_input_eligibility(snapshot, **context)

        async def fallback(copy):
            self.assertEqual(copy.model_dump(mode="python"), original)
            self.assertIsNot(copy, initial.requests[0])
            inspected.append("fallback")
            return await create_feedback_generator("template").generate(copy)

        initial, local = ControlledStrategy(work=paused), ControlledStrategy(work=fallback)
        with patch.object(service, "evaluate_feedback_input_eligibility", side_effect=policy), \
             patch.object(service, "create_feedback_generator", side_effect=[initial, local]):
            task = asyncio.create_task(self.generated(fake_client(), request, trusted))
            try:
                await asyncio.wait_for(reached.wait(), timeout=3)
                self.assertEqual(request.model_dump(mode="python"), original)
                self.assertEqual({name: trusted[name].model_dump() for name in trusted_before}, trusted_before)
                request.criteria[1].awarded_marks = Decimal("1")
                request.evidence_spans[0].text = "Edited while awaiting provider."
                trusted["expected_source"].script_code = "changed-source"
                trusted["expected_approved_rubric"].question.prompt = "Changed rubric question."
                trusted["controlled_synthetic_fixture"].criteria[1].awarded_marks = Decimal("1")
                resume.set()
                result = await asyncio.wait_for(task, timeout=3)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(inspected, ["eligibility", "eligibility", "fallback"])
        self.assert_outcome(result, Status.VALIDATED_FALLBACK, llm=1, template=1)
        self.assertEqual(result.draft.input_fingerprint, canonical)
        self.assertEqual(result.input_fingerprint, canonical)
        self.assertEqual(result.trusted_mark_summary.total_awarded, Decimal("2.5"))
        self.assertEqual(request.criteria[1].awarded_marks, Decimal("1"))
        self.assertEqual(trusted["expected_source"].script_code, "changed-source")

    async def test_initial_llm_success_stays_bound_when_caller_changes_marks(self):
        request, trusted = sample()
        canonical = compute_feedback_input_fingerprint(request)
        reached, resume = asyncio.Event(), asyncio.Event()

        async def answer():
            reached.set()
            await resume.wait()
            return llm_fixtures.FINAL

        fake = llm_fixtures.FakeClient(answer)
        task = asyncio.create_task(self.generated(fake, request, trusted))
        try:
            await asyncio.wait_for(reached.wait(), timeout=3)
            request.criteria[1].awarded_marks = Decimal("1")
            resume.set()
            result = await asyncio.wait_for(task, timeout=3)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assert_outcome(result, Status.VALIDATED_CANDIDATE, llm=1)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(result.draft.input_fingerprint, canonical)
        self.assertEqual(result.input_fingerprint, canonical)
        self.assertNotEqual(result.input_fingerprint, compute_feedback_input_fingerprint(request))
        self.assertEqual(result.trusted_mark_summary.total_awarded, Decimal("2.5"))

    async def test_detected_generator_mutation_blocks_without_fallback(self):
        request, trusted = sample()
        original = request.model_dump(mode="python")
        for mode in ("llm", "template"):
            for mutation in ("valid-mark", "invalid-mark", "evidence", "fingerprint"):
                with self.subTest(mode=mode, mutation=mutation):
                    async def mutate(copy):
                        if mutation == "valid-mark":
                            copy.criteria[1].awarded_marks = Decimal("1")
                            if mode == "llm":
                                raise provider.FeedbackLLMRequestError(503)
                        if mutation == "invalid-mark":
                            copy.criteria[1].awarded_marks = Decimal("10")
                        elif mutation == "evidence":
                            copy.evidence_spans[0].text = "Edited by generator."
                        else:
                            copy.input_fingerprint = "1" * 64
                        return make_draft(request)
                    with patch.object(service, "create_feedback_generator", return_value=ControlledStrategy(work=mutate)) as factory:
                        result = await service.FeedbackService(mode=mode, llm_client=fake_client()).generate(request, **trusted)
                        factory.assert_called_once()
                    self.assert_outcome(result, Status.BLOCKED_INPUT, llm=int(mode == "llm"), template=int(mode == "template"))
                    self.assertIs(result.primary_failure.reason, Reason.SNAPSHOT_INTEGRITY_FAILURE)
                    self.assertEqual(request.model_dump(mode="python"), original)

    async def test_actual_validator_rejects_bound_llm_content_then_validates_one_template(self):
        request, trusted = sample()
        cases = (
            ("seven words", fake_client("Practice explaining inheritance with a short example."), Code.WORD_COUNT_OUT_OF_RANGE),
            ("101 words", fake_client(" ".join(["word"] * 101)), Code.WORD_COUNT_OUT_OF_RANGE),
            ("incomplete criterion coverage", fake_client(criterion_ids=["C1", "C2"]), Code.INCOMPLETE_CRITERION_COVERAGE),
            ("foreign criterion", None, Code.UNKNOWN_CRITERION_REFERENCE),
            ("duplicate criterion", None, Code.DUPLICATE_CRITERION_REFERENCE),
            ("foreign evidence", None, Code.UNKNOWN_EVIDENCE_REFERENCE),
            ("duplicate evidence", None, Code.DUPLICATE_EVIDENCE_REFERENCE),
            ("vague advice", fake_client("Your answer mentions several topics and contains a number of points. " * 4), Code.ACTIONABLE_IMPROVEMENT_NOT_DETECTED),
            ("grade claim", fake_client(MIXED_TEXT + " Your score is 8/10."), Code.UNVERIFIED_MARK_CLAIM),
            ("review-only status", None, Code.DRAFT_NOT_READY),
            ("blank text", None, Code.EMPTY_FEEDBACK),
            ("invalid UTF-8", None, Code.INVALID_FEEDBACK_TEXT),
            ("oversized text", None, Code.OVERSIZED_FEEDBACK),
            ("malformed criterion ref", None, Code.INVALID_CRITERION_REFERENCE),
            ("malformed evidence ref", None, Code.INVALID_EVIDENCE_REFERENCE),
        )
        replacements = {
            "foreign criterion": {"criterion_ids": ["C1", "C2", "other"]},
            "duplicate criterion": {"criterion_ids": ["C1", "C2", "C3", "C3"]},
            "foreign evidence": {"evidence_span_ids": ["other"]},
            "duplicate evidence": {"evidence_span_ids": ["span-c1", "span-c1"]},
            "review-only status": {"status": FeedbackDraftStatus.NEEDS_TEACHER_REVIEW, "feedback_text": None},
            "blank text": {"feedback_text": " "},
            "invalid UTF-8": {"feedback_text": "\ud800"},
            "oversized text": {"feedback_text": "x" * (provider.MAX_GENERATED_TEXT_BYTES + 1)},
            "malformed criterion ref": {"criterion_ids": [""]},
            "malformed evidence ref": {"evidence_span_ids": [""]},
        }
        for name, client, code in cases:
            with self.subTest(case=name):
                controlled = None if client else ControlledStrategy(make_draft(request, **replacements[name]))
                def select(mode, **kwargs):
                    if mode == "llm" and controlled is not None:
                        return controlled
                    return create_feedback_generator(mode, **kwargs)
                with patch.object(service, "create_feedback_generator", side_effect=select) as factory, \
                     patch.object(service, "validate_feedback_draft", wraps=validate_feedback_draft) as validator:
                    result = await self.generated(client or fake_client(), request, trusted)
                self.assertEqual([args.args[0] for args in factory.call_args_list], ["llm", "template"])
                self.assertEqual([args.kwargs["expected_generation_source"] for args in validator.call_args_list],
                                 [GenerationSource.LLM_API, GenerationSource.TEMPLATE])
                self.assert_outcome(result, Status.VALIDATED_FALLBACK, llm=1, template=1)
                self.assertIn(code, result.primary_failure.validation_issue_codes)
                self.assert_bound(result, request, GenerationSource.TEMPLATE)
                self.assertEqual(result.trusted_mark_summary.total_awarded, Decimal("2.5"))
                if controlled is not None:
                    self.assertEqual(len(controlled.requests), 1)
                else:
                    self.assertEqual(len(client.calls), 1)

    async def test_bad_candidate_binding_or_timestamp_blocks_fallback(self):
        request, trusted = sample()
        specs = fixtures._criteria_specs("mixed")
        specs[1]["awarded_marks"] = Decimal("1")
        updated, new_trust = sample(criteria_specs=specs)
        old = make_draft(request)
        review = {"status": FeedbackDraftStatus.NEEDS_TEACHER_REVIEW, "feedback_text": None}
        cases = (
            (updated, new_trust, old, Code.STALE_DRAFT),
            (request, trusted, make_draft(request, input_fingerprint=None), Code.INVALID_FINGERPRINT),
            (request, trusted, make_draft(request, input_fingerprint="malformed"), Code.INVALID_FINGERPRINT),
            (request, trusted, make_draft(request, input_fingerprint="F" * 64), Code.INVALID_FINGERPRINT),
            (request, trusted, make_draft(request, generated_by=GenerationSource.TEMPLATE), Code.GENERATION_SOURCE_MISMATCH),
            (request, trusted, make_draft(request, generated_at=datetime(2026, 1, 1)), Code.INVALID_TIMESTAMP),
            (request, trusted, make_draft(request, input_fingerprint="f" * 64, criterion_ids=[""]), Code.STALE_DRAFT),
            (request, trusted, make_draft(request, generated_by=GenerationSource.TEMPLATE, **review), Code.GENERATION_SOURCE_MISMATCH),
            (request, trusted, make_draft(request, input_fingerprint="f" * 64, **review), Code.STALE_DRAFT),
            (request, trusted, {"feedback_text": MIXED_TEXT}, Code.INVALID_DRAFT),
        )
        for index, (candidate_request, context, draft, code) in enumerate(cases):
            with self.subTest(index=index), \
                 patch.object(service, "create_feedback_generator", return_value=ControlledStrategy(draft)) as factory:
                result = await self.generated(fake_client(), candidate_request, context)
                self.assert_outcome(result, Status.NEEDS_TEACHER_REVIEW, llm=1)
                self.assertIs(result.primary_failure.reason, Reason.CANDIDATE_INTEGRITY_FAILURE)
                self.assertIn(code, result.primary_failure.validation_issue_codes)
                factory.assert_called_once()
        self.assertEqual(old.input_fingerprint, compute_feedback_input_fingerprint(request))
        self.assertNotEqual(old.input_fingerprint, compute_feedback_input_fingerprint(updated))

    async def test_inconsistent_common_validator_outcomes_fail_closed(self):
        request, trusted = sample()
        draft = make_draft(request)
        passed = validate_feedback_draft(request, draft, **trusted, expected_generation_source=GenerationSource.LLM_API)
        failed = FeedbackValidationStatus.FAILED_CHECKS
        content = FeedbackValidationIssue(Code.WORD_COUNT_OUT_OF_RANGE, "raw-issue-marker")
        stale = FeedbackValidationIssue(Code.STALE_DRAFT, "raw-issue-marker")
        unsafe_marks = FeedbackValidationIssue(Code.UNSAFE_MARK_REPRESENTATION, "raw-issue-marker")
        incorrect_summary = replace(passed.trusted_mark_summary, total_awarded=Decimal("10"))
        cases = (
            (None, Status.NEEDS_TEACHER_REVIEW),
            (FeedbackValidationResult("unexpected"), Status.NEEDS_TEACHER_REVIEW),
            (FeedbackValidationResult(failed), Status.NEEDS_TEACHER_REVIEW),
            (FeedbackValidationResult(failed, (content, stale)), Status.NEEDS_TEACHER_REVIEW),
            (FeedbackValidationResult(failed, (content,), input_fingerprint="f" * 64), Status.NEEDS_TEACHER_REVIEW),
            (FeedbackValidationResult(failed, (content,), trusted_mark_summary=incorrect_summary), Status.NEEDS_TEACHER_REVIEW),
            (FeedbackValidationResult(failed, (content, unsafe_marks)), Status.NEEDS_TEACHER_REVIEW),
            (replace(passed, input_fingerprint="f" * 64), Status.NEEDS_TEACHER_REVIEW),
            (replace(passed, trusted_mark_summary=None), Status.NEEDS_TEACHER_REVIEW),
            (FeedbackValidationResult(FeedbackValidationStatus.BLOCKED_INPUT, (content,)), Status.BLOCKED_INPUT),
        )
        for index, (outcome, expected) in enumerate(cases):
            with self.subTest(index=index), \
                 patch.object(service, "validate_feedback_draft", return_value=outcome), \
                 patch.object(service, "create_feedback_generator", wraps=create_feedback_generator) as factory:
                result = await self.generated(fake_client(), request, trusted)
                self.assert_outcome(result, expected, llm=1)
                self.assertNotIn("raw-issue-marker", repr(result))
                factory.assert_called_once()

    async def test_provider_allowlist_uses_typed_categories_and_strict_parser(self):
        request, trusted = sample()
        credential = "credential-marker-allowed-provider-test"
        transports = (
            Category.CONNECTION_TIMEOUT, Category.CONNECTION_ERROR, Category.POOL_TIMEOUT,
            Category.READ_TIMEOUT, Category.WRITE_TIMEOUT, Category.TRANSPORT_ERROR, Category.DEADLINE_EXCEEDED,
        )
        cases = [
            (llm_fixtures.FakeClient(provider.FeedbackLLMRequestError(category=category)), category, None, Reason.PROVIDER_UNAVAILABLE)
            for category in transports
        ]
        cases.extend(
            (llm_fixtures.FakeClient(provider.FeedbackLLMRequestError(status)), Category.HTTP_ERROR, status, Reason.PROVIDER_UNAVAILABLE)
            for status in (429, 500, 502, 503, 504)
        )
        cases.extend((
            (llm_fixtures.FakeClient(provider.FeedbackLLMResponseError(credential)), Category.INVALID_RESPONSE, None, Reason.INVALID_PROVIDER_RESPONSE),
            (llm_fixtures.FakeClient(provider.FeedbackLLMResponseTooLargeError()), Category.RESPONSE_TOO_LARGE, None, Reason.INVALID_PROVIDER_RESPONSE),
            (llm_fixtures.FakeClient("{malformed:" + credential), Category.INVALID_RESPONSE, None, Reason.INVALID_PROVIDER_RESPONSE),
            (fake_client(unexpected_field=credential), Category.INVALID_RESPONSE, None, Reason.INVALID_PROVIDER_RESPONSE),
            (fake_client(criterion_ids=["outside-fixture"]), Category.INVALID_RESPONSE, None, Reason.INVALID_PROVIDER_RESPONSE),
            (llm_fixtures.FakeClient("x" * (provider.MAX_GENERATED_TEXT_BYTES + 1)), Category.RESPONSE_TOO_LARGE, None, Reason.INVALID_PROVIDER_RESPONSE),
        ))
        for fake, category, http_status, reason in cases:
            with self.subTest(category=category, http_status=http_status):
                result = await self.generated(fake, request, trusted)
                self.assert_outcome(result, Status.VALIDATED_FALLBACK, llm=1, template=1)
                self.assertIs(result.primary_failure.provider_category, category)
                self.assertIs(result.primary_failure.reason, reason)
                self.assertEqual(result.primary_failure.http_status, http_status)
                self.assertEqual(len(fake.calls), 1)
                self.assertNotIn(credential, repr(result))
                with self.assertRaises(FrozenInstanceError):
                    result.primary_failure.reason = Reason.INVALID_INPUT

    async def test_nonallowlisted_configuration_and_invalid_provider_metadata(self):
        request, trusted = sample()

        class UnknownProviderFailure(provider.FeedbackLLMRequestError):
            pass

        malformed = provider.FeedbackLLMRequestError(503)
        malformed.category = "contains-secret-503"
        invalid_status = provider.FeedbackLLMRequestError(503)
        invalid_status.status_code = 600
        without_status = provider.FeedbackLLMRequestError(category=Category.HTTP_ERROR)
        cases = [
            (provider.FeedbackLLMRequestError(status), Reason.PROVIDER_REJECTED_REQUEST, Category.HTTP_ERROR, status)
            for status in (301, 307, 400, 401, 403, 404, 408, 409, 422, 501, 505)
        ]
        cases.append((provider.FeedbackLLMConfigurationError("fake-credential-503"), Reason.INVALID_CONFIGURATION, Category.CONFIGURATION_ERROR, None))
        cases.extend(
            (error, Reason.UNRECOGNIZED_PROVIDER_FAILURE, None, None)
            for error in (UnknownProviderFailure(503), malformed, invalid_status, without_status,
                          provider.FeedbackLLMClientError("HTTP 503 in an unrecognized exception"))
        )
        for error, reason, category, http_status in cases:
            with self.subTest(error_type=type(error).__name__, reason=reason, http_status=http_status), \
                 patch.object(service, "create_feedback_generator", wraps=create_feedback_generator) as factory:
                fake = llm_fixtures.FakeClient(error)
                result = await self.generated(fake, request, trusted)
                self.assert_outcome(result, Status.NEEDS_TEACHER_REVIEW, llm=1)
                self.assertIs(result.primary_failure.reason, reason)
                self.assertIs(result.primary_failure.provider_category, category)
                self.assertEqual(result.primary_failure.http_status, http_status)
                self.assertEqual(len(fake.calls), 1)
                factory.assert_called_once_with("llm", llm_client=fake)

    async def test_unexpected_programming_errors_propagate_from_every_strategy_path(self):
        request, trusted = sample()
        for error_type in (ValueError, RuntimeError, TypeError):
            for origin in ("llm", "template", "fallback"):
                with self.subTest(origin=origin, error_type=error_type):
                    failure = error_type("unexpected-programming-error")

                    async def broken(copy):
                        raise failure

                    client = llm_fixtures.FakeClient(failure if origin == "llm" else provider.FeedbackLLMRequestError(503))
                    def select(mode, **kwargs):
                        return ControlledStrategy(work=broken) if mode == "template" else create_feedback_generator(mode, **kwargs)
                    with patch.object(service, "create_feedback_generator", side_effect=select) as factory, \
                         self.assertRaises(error_type) as raised:
                        await service.FeedbackService(mode="template" if origin == "template" else "llm", llm_client=client).generate(request, **trusted)
                    self.assertIs(raised.exception, failure)
                    expected = {"llm": ["llm"], "template": ["template"], "fallback": ["llm", "template"]}
                    self.assertEqual([entry.args[0] for entry in factory.call_args_list], expected[origin])

    async def test_fallback_preflight_rechecks_and_can_block_generation(self):
        request, trusted = sample()
        initial_policy = evaluate_feedback_input_eligibility(request, **trusted)
        later_policy = replace(initial_policy, status=Eligibility.BLOCKED_STALE_SOURCE, eligible=False)
        fake = llm_fixtures.FakeClient(provider.FeedbackLLMRequestError(503))
        events = []
        def policy(snapshot, **context):
            events.append("policy")
            self.assertEqual(compute_feedback_input_fingerprint(snapshot), compute_feedback_input_fingerprint(request))
            return initial_policy if events == ["policy"] else later_policy
        def factory(mode, **kwargs):
            events.append(mode)
            return create_feedback_generator(mode, **kwargs)
        with patch.object(service, "evaluate_feedback_input_eligibility", side_effect=policy), \
             patch.object(service, "create_feedback_generator", side_effect=factory):
            result = await self.generated(fake, request, trusted)
        self.assertEqual(events, ["policy", "llm", "policy"])
        self.assert_outcome(result, Status.BLOCKED_INPUT, llm=1)
        self.assertIs(result.eligibility_status, Eligibility.BLOCKED_STALE_SOURCE)
        self.assertIs(result.primary_failure.reason, Reason.PROVIDER_UNAVAILABLE)
        self.assertIs(result.fallback_failure.reason, Reason.INELIGIBLE_INPUT)
        self.assertEqual(len(fake.calls), 1)

    async def test_initial_and_fallback_template_validation_are_terminal(self):
        specs = fixtures._criteria_specs("mixed")
        specs[1]["description"] = " ".join(["Encapsulation"] * 105)
        long_request, long_trust = sample(criteria_specs=specs)
        normal_request, normal_trust = sample()
        valid = await create_feedback_generator("template").generate(normal_request)
        tampered = valid.model_copy(update={"feedback_text": valid.feedback_text.replace("2.5/10", "10/10")})
        for mode in ("template", "llm"):
            for controlled in (None, ControlledStrategy(tampered)):
                with self.subTest(mode=mode, controlled=controlled is not None):
                    request, trusted = (normal_request, normal_trust) if controlled else (long_request, long_trust)
                    fake = llm_fixtures.FakeClient(provider.FeedbackLLMRequestError(503))
                    def select(chosen_mode, **kwargs):
                        if chosen_mode == "template" and controlled:
                            return controlled
                        return create_feedback_generator(chosen_mode, **kwargs)
                    with patch.object(service, "create_feedback_generator", side_effect=select) as factory, \
                         patch.object(service, "validate_feedback_draft", wraps=validate_feedback_draft) as validator:
                        result = await service.FeedbackService(mode=mode, llm_client=fake).generate(request, **trusted)
                    self.assert_outcome(result, Status.NEEDS_TEACHER_REVIEW, llm=int(mode == "llm"), template=1)
                    self.assertEqual([entry.args[0] for entry in factory.call_args_list], ["llm", "template"] if mode == "llm" else ["template"])
                    validator.assert_called_once()
                    self.assertEqual(len(fake.calls), int(mode == "llm"))
                    failure = result.fallback_failure if mode == "llm" else result.primary_failure
                    self.assertIs(failure.reason, Reason.FALLBACK_VALIDATION_FAILED if mode == "llm" else Reason.TEMPLATE_REQUIRES_REVIEW)
                    self.assertEqual(failure.validation_issue_codes, (Code.TEMPLATE_TOTAL_MISMATCH if controlled else Code.DRAFT_NOT_READY,))
                    self.assertEqual(result.warnings, ())
                    self.assertEqual(result.trusted_mark_summary.total_awarded, Decimal("2.5"))
                    self.assertNotIn(tampered.feedback_text, repr(result))

    async def test_unsupported_exact_marks_are_stopped_before_generation(self):
        specs = fixtures._criteria_specs("mixed")
        tiny = Decimal("1e-40")
        specs[1]["awarded_marks"] = tiny
        specs[1]["allowed_partial_marks"] = [tiny, Decimal("1")]
        request, trusted = sample(criteria_specs=specs)
        self.assertTrue(evaluate_feedback_input_eligibility(request, **trusted).eligible)
        with patch.object(service, "create_feedback_generator") as factory:
            result = await self.generated(fake_client(), request, trusted)
        factory.assert_not_called()
        self.assert_outcome(result, Status.NEEDS_TEACHER_REVIEW)
        self.assertIs(result.primary_failure.reason, Reason.UNSUPPORTED_MARK_REPRESENTATION)
        self.assertIsNone(result.trusted_mark_summary)
        self.assertEqual(request.criteria[1].awarded_marks, tiny)

    async def test_semantic_limit_stays_unapproved_and_unpublishable(self):
        request, trusted = sample()
        contradiction = MIXED_TEXT.replace("Inheritance has not been addressed.", "Inheritance was explained correctly.")
        result = await self.generated(fake_client(contradiction), request, trusted)
        self.assertIs(request.criteria[2].status, CriterionStatus.MISSING)
        self.assert_outcome(result, Status.VALIDATED_CANDIDATE, llm=1)
        self.assertEqual(result.draft.feedback_text, contradiction)
        self.assertEqual(result.trusted_mark_summary.criteria[2].awarded_marks, Decimal("0"))
        self.assertIn("Teacher review is required.", result.message)

    async def test_exact_marks_all_scenarios_low_precision_and_fingerprint(self):
        cases = (
            ("covered", {}, ("2", "3", "5"), "10"),
            ("mixed", {}, ("2", "0.5", "0"), "2.5"),
            ("partial", {}, ("0.5", "1.25", "2.5"), "4.25"),
            ("missing", {}, ("0", "0", "0"), "0"),
            ("missing", BLANK, ("0", "0", "0"), "0"),
        )
        for variant, options, marks, total in cases:
            with self.subTest(variant=variant, blank=bool(options)):
                request, trusted = sample(variant, **options)
                if variant == "mixed":
                    request.criteria[1].awarded_marks = Decimal("0.5000")
                initial_request = request.model_dump(mode="python")
                initial_rubric = trusted["expected_approved_rubric"].model_dump(mode="python")
                with localcontext() as context:
                    context.prec = 1
                    result = await service.FeedbackService().generate(request, **trusted)
                    self.assertEqual(context.prec, 1)
                self.assert_outcome(result, Status.VALIDATED_CANDIDATE, template=1)
                self.assert_bound(result, request, GenerationSource.TEMPLATE)
                summary = result.trusted_mark_summary
                self.assertTrue(all(isinstance(row.awarded_marks, Decimal) for row in summary.criteria))
                self.assertTrue(all(isinstance(row.max_marks, Decimal) for row in summary.criteria))
                self.assertIsInstance(summary.total_awarded, Decimal)
                self.assertIsInstance(summary.total_maximum, Decimal)
                self.assertEqual(tuple(row.awarded_marks for row in summary.criteria), tuple(map(Decimal, marks)))
                self.assertEqual(tuple(row.max_marks for row in summary.criteria), tuple(map(Decimal, ("2", "3", "5"))))
                self.assertEqual(tuple(row.status for row in summary.criteria), tuple(row.status for row in request.criteria))
                self.assertEqual((summary.total_awarded, summary.total_maximum), (Decimal(total), Decimal("10")))
                self.assertEqual(request.model_dump(mode="python"), initial_request)
                self.assertEqual(trusted["expected_approved_rubric"].model_dump(mode="python"), initial_rubric)
                if variant == "mixed":
                    self.assertEqual(summary.criteria[1].awarded_marks.as_tuple(), Decimal("0.5000").as_tuple())

    async def test_failure_results_and_logs_exclude_private_payloads(self):
        transcript = "SYNTHETIC_PRIVATE_TRANSCRIPT_MARKER classes describe objects."
        request, trusted = sample(approved_transcript=transcript)
        rejected = "REJECTED_CANDIDATE_MARKER text."
        secret = "FAKE_PROVIDER_CREDENTIAL_MARKER"
        raw_body = "RAW_PRIVATE_PROVIDER_BODY_MARKER"
        error = provider.FeedbackLLMRequestError(503)
        error.args = (secret,)
        error.raw_response = httpx.Response(503, text=raw_body)
        malformed = provider.FeedbackLLMRequestError(503)
        malformed.status_code = secret
        caller = llm_fixtures.FakeClient(error)
        too_short = fake_client(rejected)
        root = logging.getLogger()
        baseline = (root.level, tuple(root.handlers))
        with self.assertLogs(service.__name__, level="INFO") as capture:
            recovered = await self.generated(caller, request, trusted)
            unsuitable = await self.generated(too_short, request, trusted)
            unsafe_status = await self.generated(llm_fixtures.FakeClient(malformed), request, trusted)
            invalid_body = await self.generated(llm_fixtures.FakeClient(raw_body), request, trusted)
        self.assertEqual((root.level, tuple(root.handlers)), baseline)
        self.assert_outcome(recovered, Status.VALIDATED_FALLBACK, llm=1, template=1)
        self.assert_outcome(unsuitable, Status.VALIDATED_FALLBACK, llm=1, template=1)
        self.assert_outcome(unsafe_status, Status.NEEDS_TEACHER_REVIEW, llm=1)
        self.assert_outcome(invalid_body, Status.VALIDATED_FALLBACK, llm=1, template=1)
        self.assertIsNone(unsafe_status.primary_failure.http_status)
        self.assertIs(recovered.primary_failure.provider_category, Category.HTTP_ERROR)
        self.assertIs(invalid_body.primary_failure.provider_category, Category.INVALID_RESPONSE)
        self.assertEqual(recovered.warnings, ("The LLM candidate was unavailable or unsuitable. A validated template was used. Teacher review is required.",))
        self.assertEqual(unsuitable.warnings, recovered.warnings)
        self.assertEqual(len(capture.records), 4)
        for record, result, status in zip(capture.records, (recovered, unsuitable, unsafe_status, invalid_body), (503, None, None, None)):
            self.assertEqual(len(record.args), 6)
            self.assertEqual(record.args[:2], ("llm", result.status.value))
            self.assertEqual(record.args[3:5], (status, result.fallback_attempted))
            self.assertIsInstance(result.duration_ms, float)
            self.assertGreaterEqual(result.duration_ms, 0)
            self.assertEqual(record.args[5], result.duration_ms)
            self.assertIsNone(record.exc_info)
        logs = "\n".join(capture.output)
        representation = repr((recovered, unsuitable, unsafe_status, invalid_body))
        for marker in (secret, rejected, raw_body, transcript):
            self.assertNotIn(marker, representation)
        for marker in (secret, rejected, raw_body, transcript, request.script_code, request.assessment_id,
                       request.answer_id, trusted["access_context"].principal_id,
                       compute_feedback_input_fingerprint(request), caller.calls[0][0], "2.5/10"):
            self.assertNotIn(marker, logs)

    async def cancel_when_reached(self, awaitable, event):
        task = asyncio.create_task(awaitable)
        try:
            await asyncio.wait_for(event.wait(), timeout=3)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(task.cancelled())
        self.assertNotIn(task, asyncio.all_tasks())

    async def test_cancellation_propagates_from_initial_llm_and_template_fallback(self):
        request, trusted = sample()
        for where in ("llm", "fallback"):
            with self.subTest(where=where):
                reached, released = asyncio.Event(), asyncio.Event()

                async def wait():
                    reached.set()
                    try:
                        await asyncio.Event().wait()
                    finally:
                        released.set()

                async def wait_in_template(copy):
                    await wait()

                local = ControlledStrategy(work=wait_in_template)
                fake = llm_fixtures.FakeClient(wait if where == "llm" else provider.FeedbackLLMRequestError(503))
                def select(mode, **kwargs):
                    return local if mode == "template" else create_feedback_generator(mode, **kwargs)
                with patch.object(service, "create_feedback_generator", side_effect=select) as factory:
                    await self.cancel_when_reached(self.generated(fake, request, trusted), reached)
                self.assertTrue(released.is_set())
                self.assertEqual(len(fake.calls), 1)
                self.assertEqual(len(local.requests), int(where == "fallback"))
                self.assertEqual([item.args[0] for item in factory.call_args_list],
                                 ["llm", "template"] if where == "fallback" else ["llm"])

    def make_adapter(self, http, retries):
        configuration = {
            "http_client": http, "model": "gemini-3-flash-preview", "api_key": llm_fixtures.KEY,
            "base_url": provider.GEMINI_BASE_URL, "timeout_seconds": 3,
        }
        if retries is not None:
            configuration["max_retries"] = retries
        return provider.GeminiFeedbackClient(**configuration)

    async def test_mocktransport_counts_retries_and_keeps_http_client_caller_owned(self):
        request, trusted = sample()
        candidates = (
            ("valid 200", (200,), None, Status.VALIDATED_CANDIDATE, 0),
            ("default 503", (503,), None, Status.VALIDATED_FALLBACK, 1),
            ("retry succeeds", (503, 200), 1, Status.VALIDATED_CANDIDATE, 0),
            ("retry exhausted", (503, 503), 1, Status.VALIDATED_FALLBACK, 1),
            ("HTTP 401", (401,), 1, Status.NEEDS_TEACHER_REVIEW, 0),
            ("HTTP 403", (403,), 1, Status.NEEDS_TEACHER_REVIEW, 0),
            ("invalid output", (200,), None, Status.VALIDATED_FALLBACK, 1),
        )
        for label, statuses, retries, expected, template_calls in candidates:
            with self.subTest(case=label):
                requests, streams = [], []

                async def transport(outgoing):
                    index = len(requests)
                    self.assertLess(index, len(statuses), "Extra HTTP attempt")
                    requests.append(outgoing.content)
                    status = statuses[index]
                    payload = llm_fixtures.envelope("{malformed") if label == "invalid output" else llm_fixtures.envelope()
                    stream = llm_fixtures.ProbeStream([payload])
                    streams.append(stream)
                    return httpx.Response(status, headers={"Retry-After": "0"}, stream=stream)

                async with httpx.AsyncClient(transport=httpx.MockTransport(transport), trust_env=False) as http:
                    client = self.make_adapter(http, retries)
                    with patch.object(httpx.AsyncClient, "__init__", side_effect=AssertionError("Unexpected owned client")), \
                         patch.object(service, "create_feedback_generator", wraps=create_feedback_generator) as factory:
                        result = await self.generated(client, request, trusted)
                    self.assertFalse(http.is_closed)
                self.assertTrue(http.is_closed)
                self.assert_outcome(result, expected, llm=1, template=template_calls)
                self.assertEqual([item.args[0] for item in factory.call_args_list], ["llm", "template"] if template_calls else ["llm"])
                self.assertEqual(len(requests), len(statuses))
                self.assertTrue(all(stream.closed for stream in streams))
                if len(statuses) == 2:
                    self.assertEqual(requests[0], requests[1])
                if result.draft:
                    self.assert_bound(result, request, GenerationSource.TEMPLATE if template_calls else GenerationSource.LLM_API)
                if template_calls:
                    self.assertEqual(result.trusted_mark_summary.total_awarded, Decimal("2.5"))

    async def test_cancellation_during_adapter_retry_closes_response_without_fallback(self):
        request, trusted = sample()
        reached = asyncio.Event()
        stream = llm_fixtures.ProbeStream([b"fake-retry-response"])
        requests = []

        async def transport(outgoing):
            requests.append(outgoing)
            self.assertEqual(len(requests), 1)
            return httpx.Response(503, stream=stream)

        async def wait_to_retry(delay):
            self.assertTrue(stream.closed)
            reached.set()
            await asyncio.Event().wait()

        async with httpx.AsyncClient(transport=httpx.MockTransport(transport), trust_env=False) as http:
            client = self.make_adapter(http, 1)
            with patch.object(provider.asyncio, "sleep", side_effect=wait_to_retry), \
                 patch.object(service, "create_feedback_generator", wraps=create_feedback_generator) as factory:
                await self.cancel_when_reached(self.generated(client, request, trusted), reached)
            factory.assert_called_once_with("llm", llm_client=client)
            self.assertFalse(http.is_closed)
        self.assertTrue(http.is_closed)
        self.assertTrue(stream.closed)
        self.assertEqual(len(requests), 1)
