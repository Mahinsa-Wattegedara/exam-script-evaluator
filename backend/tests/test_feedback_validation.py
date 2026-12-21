"""Offline unit and generator integration tests for common feedback validation."""

from copy import deepcopy
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import inspect
import json
import socket
import unittest
from unittest.mock import AsyncMock, patch
import warnings

import httpx

import test_feedback_generators as fixtures
from app.schemas.feedback import (
    AnswerEvidenceStatus, FeedbackDraft, FeedbackDraftStatus, FeedbackEligibilityStatus,
    GenerationSource, InputProvenance, compute_feedback_input_fingerprint,
    evaluate_feedback_input_eligibility,
)
from app.services.feedback import validation
from app.services.feedback.factory import create_feedback_generator
from app.services.feedback.llm import LLMFeedbackGenerator
from app.services.feedback.llm_client import MAX_GENERATED_TEXT_BYTES, FeedbackLLMClient
from app.services.feedback.template import TemplateFeedbackGenerator
from app.services.feedback.validation import (
    FeedbackValidationIssueCode, FeedbackValidationStatus, count_feedback_words,
    validate_feedback_draft,
)


Code = FeedbackValidationIssueCode
Status = FeedbackValidationStatus
Eligibility = FeedbackEligibilityStatus
TIMESTAMP = datetime(2026, 1, 1, tzinfo=timezone.utc)
MIXED_TEXT = (
    "Your explanation of objects and classes addresses the first criterion. "
    "Develop your encapsulation explanation with an example of controlled access to data. "
    "Inheritance has not been addressed. For practice, write a short example using "
    "a parent class and a subclass and compare it with the rubric."
)
BLANK = {
    "answer_evidence_status": AnswerEvidenceStatus.CONFIRMED_BLANK,
    "approved_transcript": "",
    "evidence_spans": [],
}
FILLER = " Context" * 40


def make_draft(request, text=MIXED_TEXT, **updates):
    draft = FeedbackDraft(
        feedback_text=text, criterion_ids=[row.criterion_id for row in request.criteria],
        evidence_span_ids=[], generated_by=GenerationSource.LLM_API,
        status=FeedbackDraftStatus.DRAFT_READY, generated_at=TIMESTAMP,
        input_fingerprint=compute_feedback_input_fingerprint(request),
    )
    return draft.model_copy(update=updates)


def sample(variant="mixed", **options):
    return fixtures.make_synthetic_request(variant, **options), fixtures.make_eligibility_kwargs(variant, **options)


class OfflineMixin:
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("Unexpected provider network")))
        self.enterContext(patch.object(socket, "getaddrinfo", side_effect=AssertionError("Unexpected DNS")))
        self.enterContext(patch.object(httpx.AsyncClient, "__init__", side_effect=AssertionError("HTTP client created during validation")))

    def validate(self, request, draft, trusted=None, *, origin=GenerationSource.LLM_API):
        result = validate_feedback_draft(
            request, draft, expected_generation_source=origin,
            **(fixtures.make_eligibility_kwargs() if trusted is None else trusted),
        )
        self.assertTrue(result.requires_teacher_review)
        self.assertFalse(result.real_publication_allowed)
        return result

    def assert_issue(self, result, code, status=Status.FAILED_CHECKS):
        self.assertIs(result.status, status)
        self.assertIn(code, {issue.code for issue in result.issues})
        self.assertFalse(result.passed)

    def assert_eligible(self, request, trusted):
        self.assertIsNot(request, trusted["controlled_synthetic_fixture"])
        result = evaluate_feedback_input_eligibility(request, **trusted)
        self.assertTrue(result.eligible, result.message)
        self.assertTrue(result.synthetic_only)
        self.assertFalse(result.real_publication_allowed)


class CommonValidationTests(OfflineMixin, unittest.TestCase):
    def test_synchronous_immutable_review_only_contract(self):
        request, trusted = sample()
        draft = make_draft(request)
        self.assertFalse(inspect.iscoroutinefunction(validate_feedback_draft))
        with patch.object(TemplateFeedbackGenerator, "generate", new_callable=AsyncMock) as template, \
             patch.object(LLMFeedbackGenerator, "generate", new_callable=AsyncMock) as llm:
            result = self.validate(request, draft, trusted)
            template.assert_not_called()
            llm.assert_not_called()
        self.assertIs(result.status, Status.CHECKS_PASSED)
        self.assertTrue(result.passed)
        self.assertEqual(result.issues, ())
        self.assertEqual(result.word_count, 46)
        self.assertIsInstance(result.trusted_mark_summary.criteria, tuple)
        with self.assertRaises(FrozenInstanceError):
            result.status = Status.FAILED_CHECKS
        with self.assertRaises(FrozenInstanceError):
            result.trusted_mark_summary.criteria[0].awarded_marks = Decimal("1")
        failed = self.validate(request, make_draft(request, "Too short."), trusted)
        with self.assertRaises(FrozenInstanceError):
            failed.issues[0].message = "unsafe"

    def test_actual_eligibility_receives_detached_request_and_independent_fixture(self):
        request, trusted = sample()
        with patch.object(validation, "evaluate_feedback_input_eligibility", wraps=evaluate_feedback_input_eligibility) as policy:
            result = self.validate(request, make_draft(request), trusted)
        self.assertTrue(result.passed)
        policy.assert_called_once()
        snapshot = policy.call_args.args[0]
        self.assertIsNot(snapshot, request)
        self.assertIsNot(snapshot.criteria[0], request.criteria[0])
        self.assertEqual(snapshot.model_dump(mode="python"), request.model_dump(mode="python"))
        self.assertIs(policy.call_args.kwargs["controlled_synthetic_fixture"], trusted["controlled_synthetic_fixture"])

    def test_missing_invalid_and_self_supplied_trust_fails_closed(self):
        request, trusted = sample()
        draft = make_draft(request)
        bad = (
            ({"access_context": None}, Eligibility.BLOCKED_AUTHENTICATION),
            ({"access_context": fixtures.make_teacher_owner_context(authenticated=False)}, Eligibility.BLOCKED_AUTHENTICATION),
            ({"access_context": fixtures.make_teacher_owner_context(role="STUDENT")}, Eligibility.BLOCKED_AUTHORIZATION),
            ({"access_context": fixtures.make_teacher_owner_context(assessment_owner_id="other")}, Eligibility.BLOCKED_ASSESSMENT_OWNERSHIP),
            ({"expected_source": None}, Eligibility.BLOCKED_MISSING_SOURCE),
            ({"expected_approved_rubric": None}, Eligibility.BLOCKED_MISSING_RUBRIC),
            ({"controlled_synthetic_fixture": None}, Eligibility.BLOCKED_SYNTHETIC_FIXTURE),
            ({"controlled_synthetic_fixture": request}, Eligibility.BLOCKED_SYNTHETIC_FIXTURE),
            ({"controlled_synthetic_fixture": fixtures.make_synthetic_request(approved_transcript="Different controlled content.")},
             Eligibility.BLOCKED_SYNTHETIC_FIXTURE),
        )
        for overrides, expected in bad:
            with self.subTest(status=expected):
                result = self.validate(request, draft, trusted | overrides)
                self.assert_issue(result, Code.INELIGIBLE_INPUT, Status.BLOCKED_INPUT)
                self.assertIs(result.eligibility_status, expected)
                self.assertIsNone(result.trusted_mark_summary)
        self.assertIs(self.validate(request, draft, {}).status, Status.BLOCKED_INPUT)
        request.input_fingerprint = compute_feedback_input_fingerprint(request)
        self.assertIs(self.validate(request, draft, trusted | {"controlled_synthetic_fixture": None}).status, Status.BLOCKED_INPUT)
        self.assert_issue(self.validate(request, draft, trusted, origin=None), Code.INVALID_EXPECTED_SOURCE, Status.BLOCKED_INPUT)

    def test_provenance_and_invalid_nested_marks_are_blocked(self):
        request, trusted = sample()
        draft = make_draft(request)
        real_label_only = fixtures.make_synthetic_request(provenance=InputProvenance.SERVER_VERIFIED)
        result = self.validate(real_label_only, draft, trusted)
        self.assertIs(result.eligibility_status, Eligibility.BLOCKED_UNVERIFIED_PROVENANCE)
        request.criteria[1].awarded_marks = Decimal("9")
        self.assert_issue(self.validate(request, draft, trusted), Code.INVALID_INPUT, Status.BLOCKED_INPUT)

    def test_raw_mutation_cannot_be_repaired_by_schema_coercion(self):
        request, trusted = sample()
        self.assert_issue(self.validate(request, {"feedback_text": MIXED_TEXT}, trusted), Code.INVALID_DRAFT)
        invalid = (
            ("feedback_text", 128, Code.INVALID_DRAFT),
            ("warnings", [{"secret": "raw-issue-marker"}], Code.INVALID_DRAFT),
            ("criterion_ids", ("C1", "C2", "C3"), Code.INVALID_CRITERION_REFERENCE),
            ("criterion_ids", ["C1", 2, "C3"], Code.INVALID_CRITERION_REFERENCE),
            ("evidence_span_ids", ("span-c1",), Code.INVALID_EVIDENCE_REFERENCE),
            ("generated_by", "llm_api", Code.INVALID_DRAFT),
            ("status", "draft_ready", Code.INVALID_DRAFT),
            ("generated_at", "2026-01-01", Code.INVALID_TIMESTAMP),
            ("generated_at", datetime(2026, 1, 1), Code.INVALID_TIMESTAMP),
        )
        for field, value, expected in invalid:
            with self.subTest(field=field, type=type(value)), warnings.catch_warnings(record=True) as captured:
                draft = make_draft(request, **{field: value}) if field != "feedback_text" else make_draft(request).model_copy(update={field: value})
                original = deepcopy(vars(draft))
                result = self.validate(request, draft, trusted)
                self.assert_issue(result, expected)
                self.assertNotIn("raw-issue-marker", repr(result))
                self.assertEqual(vars(draft), original)
                self.assertFalse(captured)

    def test_readiness_source_and_timestamp_checks(self):
        request, trusted = sample()
        draft = make_draft(request)
        review = draft.model_copy(update={"feedback_text": None, "status": FeedbackDraftStatus.NEEDS_TEACHER_REVIEW})
        self.assert_issue(self.validate(request, review, trusted), Code.DRAFT_NOT_READY)
        self.assert_issue(self.validate(request, draft, trusted, origin=GenerationSource.TEMPLATE), Code.GENERATION_SOURCE_MISMATCH)
        forged = draft.model_copy(update={"generated_by": GenerationSource.TEMPLATE})
        self.assert_issue(self.validate(request, forged, trusted), Code.GENERATION_SOURCE_MISMATCH)
        self.assertFalse(self.validate(request, forged, trusted, origin=GenerationSource.TEMPLATE).passed)
        old_aware = draft.model_copy(update={"generated_at": datetime(2001, 1, 1, tzinfo=timezone(timedelta(hours=5)))})
        self.assertTrue(self.validate(request, old_aware, trusted).passed)

    def test_nonempty_utf8_and_shared_byte_limit(self):
        request, trusted = sample()
        draft = make_draft(request)
        cases = [
            (None, Code.EMPTY_FEEDBACK), ("", Code.EMPTY_FEEDBACK), (" \t\n", Code.EMPTY_FEEDBACK),
            ("\ud800", Code.INVALID_FEEDBACK_TEXT),
            ("x" * (MAX_GENERATED_TEXT_BYTES + 1), Code.OVERSIZED_FEEDBACK),
            ("\u00e9" * (MAX_GENERATED_TEXT_BYTES // 2 + 1), Code.OVERSIZED_FEEDBACK),
        ]
        for text, issue in cases:
            with self.subTest(issue=issue):
                value = draft.model_copy(update={"feedback_text": text})
                result = self.validate(request, value, trusted)
                self.assert_issue(result, issue)
                self.assertEqual(value.feedback_text, text)
                if issue is Code.EMPTY_FEEDBACK:
                    self.assertEqual(result.word_count, 0)
        exact = MIXED_TEXT + " " + "x" * (MAX_GENERATED_TEXT_BYTES - len(MIXED_TEXT.encode("utf-8")) - 1)
        self.assertTrue(self.validate(request, make_draft(request, exact), trusted).passed)

    def test_word_count_boundaries_and_whitespace(self):
        request, trusted = sample()
        self.assertEqual(count_feedback_words("a\tb\n  real-world 2, math!"), 5)
        self.assertEqual(count_feedback_words(" \r\t"), 0)
        for size in (39, 40, 41, 99, 100, 101):
            with self.subTest(size=size):
                text = "Write a short example explaining inheritance." + "\tContext\n" * (size - 6)
                draft = make_draft(request, text)
                original = draft.feedback_text
                result = self.validate(request, draft, trusted)
                self.assertEqual(result.word_count, size)
                self.assertEqual(result.passed, 40 <= size <= 100)
                self.assertEqual(draft.feedback_text, original)
                if not result.passed:
                    self.assert_issue(result, Code.WORD_COUNT_OUT_OF_RANGE)

    def test_action_screen_accepts_concrete_rubric_related_phrasing(self):
        request, trusted = sample()
        for action in ("Write a short example showing inheritance.",
                       "Explain how controlled access protects encapsulation.",
                       "For practice, write an example about inheritance.",
                       "Develop your encapsulation explanation with a worked example."):
            with self.subTest(action=action):
                self.assertTrue(self.validate(request, make_draft(request, action + FILLER), trusted).passed)

    def test_action_screen_rejects_vague_negated_and_unrelated_phrasing(self):
        request, trusted = sample()
        for action in ("Good work.", "Study harder.", "Practice.", "No need to practise inheritance.",
                       "Do not write an inheritance example.", "Write no examples about inheritance.",
                       "Write a note about tomatoes. Inheritance is missing.",
                       "Write a note about objects.",):
            with self.subTest(action=action):
                result = self.validate(request, make_draft(request, action + FILLER), trusted)
                self.assert_issue(result, Code.ACTIONABLE_IMPROVEMENT_NOT_DETECTED)
        punctuation = self.validate(request, make_draft(request, ". " * 40), trusted)
        self.assertEqual(punctuation.word_count, 40)
        self.assert_issue(punctuation, Code.ACTIONABLE_IMPROVEMENT_NOT_DETECTED)

    def test_criterion_reference_coverage_is_exact_and_order_independent(self):
        request, trusted = sample()
        cases = (
            (["C1", "C2", "C3"], None), (["C3", "C1", "C2"], None),
            (["C1", "C2"], Code.INCOMPLETE_CRITERION_COVERAGE),
            (["C1", "C2", "c3"], Code.UNKNOWN_CRITERION_REFERENCE),
            (["C1", "C1", "C2", "C3"], Code.DUPLICATE_CRITERION_REFERENCE),
            (["C1", "C2", " C3"], Code.INVALID_CRITERION_REFERENCE),
            (["C1", "C2", " "], Code.INVALID_CRITERION_REFERENCE),
            ([], Code.INCOMPLETE_CRITERION_COVERAGE),
        )
        for ids, expected in cases:
            with self.subTest(ids=ids):
                draft = make_draft(request, criterion_ids=ids)
                result = self.validate(request, draft, trusted)
                if expected is None:
                    self.assertTrue(result.passed)
                else:
                    self.assert_issue(result, expected)
                self.assertEqual(draft.criterion_ids, ids)
        specs = fixtures._criteria_specs("mixed")[1:2]
        one, one_trust = sample(criteria_specs=specs)
        text = "Explain encapsulation with a practical example." + FILLER
        self.assertTrue(self.validate(one, make_draft(one, text), one_trust).passed)


class SourceBindingTests(OfflineMixin, unittest.TestCase):
    def test_exact_authorized_evidence_membership_and_optional_citations(self):
        request, trusted = sample()
        for ids, expected in (
            (["span-c1"], None), ([], None),
            (["span-c1", "span-c1"], Code.DUPLICATE_EVIDENCE_REFERENCE),
            (["from-other-answer"], Code.UNKNOWN_EVIDENCE_REFERENCE),
            ([" "], Code.INVALID_EVIDENCE_REFERENCE),
        ):
            with self.subTest(ids=ids):
                draft = make_draft(request, evidence_span_ids=ids)
                result = self.validate(request, draft, trusted)
                if expected is None:
                    self.assertTrue(result.passed)
                else:
                    self.assert_issue(result, expected)
                self.assertEqual(draft.evidence_span_ids, ids)
        no_spans, no_spans_trust = sample(evidence_spans=[], add_default_references=False)
        self.assertTrue(self.validate(no_spans, make_draft(no_spans), no_spans_trust).passed)

    def test_blank_and_unavailable_evidence_stay_distinct(self):
        blank, trusted = sample("missing", **BLANK)
        text = "Write a short example about inheritance as a starting activity." + FILLER
        self.assertTrue(self.validate(blank, make_draft(blank, text), trusted).passed)
        self.assert_issue(self.validate(blank, make_draft(blank, text, evidence_span_ids=["span-c1"]), trusted), Code.UNKNOWN_EVIDENCE_REFERENCE)
        for state in (AnswerEvidenceStatus.TRANSCRIPT_MISSING, AnswerEvidenceStatus.OCR_FAILED,
                      AnswerEvidenceStatus.NOT_ATTEMPTED, AnswerEvidenceStatus.NEEDS_REVIEW):
            with self.subTest(state=state):
                inaccessible, unavailable_context = sample("missing", answer_evidence_status=state,
                                                           approved_transcript="", transcript_version=None, evidence_spans=[])
                result = self.validate(inaccessible, make_draft(blank, text), unavailable_context)
                self.assertIs(result.status, Status.BLOCKED_INPUT)
                self.assertIs(result.eligibility_status, Eligibility.BLOCKED_MISSING_EVIDENCE)

    def test_exact_authorized_source_and_rubric_versions(self):
        request, trusted = sample()
        draft = make_draft(request)
        self.assertTrue(self.validate(request, draft, trusted).passed)
        changes = (
            ("assessment_id", "other-assessment"), ("question_id", "other-question"),
            ("answer_id", "another-answer"), ("script_code", "other-script"),
            ("rubric_id", "other-rubric"), ("rubric_version", 2), ("transcript_version", 3),
        )
        for field, value in changes:
            with self.subTest(field=field):
                expected = trusted["expected_source"].model_copy(update={field: value})
                result = self.validate(request, draft, trusted | {"expected_source": expected})
                self.assert_issue(result, Code.SOURCE_BINDING_MISMATCH, Status.BLOCKED_INPUT)
        rubric = fixtures.make_approved_rubric(question_text="A different authorized rubric question.")
        self.assert_issue(self.validate(request, draft, trusted | {"expected_approved_rubric": rubric}),
                          Code.SOURCE_BINDING_MISMATCH, Status.BLOCKED_INPUT)

    def test_fixture_binds_transcript_and_evidence_content_and_metadata(self):
        original, trusted = sample()
        draft = make_draft(original, evidence_span_ids=["span-c1"])
        for kind in ("transcript", "text", "id", "page", "references"):
            with self.subTest(kind=kind):
                candidate = fixtures.make_synthetic_request()
                if kind == "transcript":
                    candidate.approved_transcript = "Different transcript."
                elif kind == "text":
                    candidate.evidence_spans[0].text = "Text copied from another synthetic answer."
                elif kind == "id":
                    candidate.evidence_spans[0].span_id = "foreign-span"
                    candidate.criteria[0].evidence_span_ids = ["foreign-span"]
                elif kind == "page":
                    candidate.evidence_spans[0].page_number = 2
                else:
                    candidate.criteria[0].evidence_span_ids = ["span-c2"]
                candidate.input_fingerprint = compute_feedback_input_fingerprint(candidate)
                result = self.validate(candidate, draft, trusted)
                self.assertIs(result.status, Status.BLOCKED_INPUT)
                self.assertIs(result.eligibility_status, Eligibility.BLOCKED_SYNTHETIC_FIXTURE)

    def test_canonical_fingerprint_is_required_without_rebinding(self):
        request, trusted = sample()
        draft = make_draft(request)
        canonical = draft.input_fingerprint
        request.input_fingerprint = "0" * 64
        result = self.validate(request, draft, trusted)
        self.assertTrue(result.passed)
        self.assertEqual(result.input_fingerprint, canonical)
        for value in (None, "", "0" * 63, "A" * 64, " " + canonical, canonical + " ", b"0" * 64):
            with self.subTest(value=value):
                candidate = draft.model_copy(update={"input_fingerprint": value})
                self.assert_issue(self.validate(request, candidate, trusted), Code.INVALID_FINGERPRINT)
                self.assertEqual(candidate.input_fingerprint, value)
        stale = draft.model_copy(update={"input_fingerprint": "1" * 64})
        result = self.validate(request, stale, trusted)
        self.assert_issue(result, Code.STALE_DRAFT)
        self.assertIsNone(result.input_fingerprint)
        self.assertEqual(stale.input_fingerprint, "1" * 64)

    def test_prior_draft_is_stale_on_separately_authorized_updated_inputs(self):
        original, original_trust = sample()
        self.assert_eligible(original, original_trust)
        old = make_draft(original)
        old_snapshot = old.model_dump(mode="python")
        specs = fixtures._criteria_specs("mixed")
        specs[1]["awarded_marks"] = Decimal("1")
        changes = (
            ({"criteria_specs": specs}, Decimal("3")),
            ({"transcript_version": 3, "approved_transcript": "The independently approved revised answer."}, Decimal("2.5")),
            ({"rubric_version": 2}, Decimal("2.5")),
        )
        for options, total in changes:
            with self.subTest(options=tuple(options)):
                request, trusted = sample(**options)
                self.assert_eligible(request, trusted)
                expected = self.validate(request, make_draft(request), trusted)
                self.assertTrue(expected.passed)
                self.assertNotEqual(expected.input_fingerprint, old.input_fingerprint)
                stale = self.validate(request, old, trusted)
                self.assert_issue(stale, Code.STALE_DRAFT)
                self.assertIsNone(stale.input_fingerprint)
                self.assertEqual((stale.trusted_mark_summary.total_awarded, stale.trusted_mark_summary.total_maximum), (total, Decimal("10")))
        self.assertEqual(old.model_dump(mode="python"), old_snapshot)


class MarkValidationTests(OfflineMixin, unittest.TestCase):
    def test_decimal_equivalence_low_context_precision_and_bounded_exponents(self):
        self.assertIsNone(validation._bounded_total([Decimal("1E-1000000")]))
        self.assertIsNone(validation._bounded_total([Decimal("1E+1000000")]))
        self.assertIsNone(validation._bounded_total([Decimal("9" * 32), Decimal("1")]))
        self.assertEqual(validation._bounded_total([Decimal("0E-1000000")]), Decimal("0"))
        request, trusted = sample()
        request.criteria[1].awarded_marks = Decimal("0.5000")
        before = request.model_dump(mode="python")
        with localcontext() as ctx:
            ctx.prec = 1
            result = self.validate(request, make_draft(request), trusted)
            self.assertEqual(ctx.prec, 1)
        self.assertTrue(result.passed)
        self.assertIsInstance(result.trusted_mark_summary.total_awarded, Decimal)
        self.assertEqual((result.trusted_mark_summary.total_awarded, result.trusted_mark_summary.total_maximum), (Decimal("2.5"), Decimal("10")))
        self.assertEqual(result.trusted_mark_summary.criteria[1].awarded_marks.as_tuple(), Decimal("0.5000").as_tuple())
        self.assertEqual(request.model_dump(mode="python"), before)

    def test_llm_grade_claims_are_screened_without_changing_authoritative_marks(self):
        request, trusted = sample()
        before = request.model_dump(mode="python")
        for claim in ("Your total is 10/10.", "You received 3 marks for encapsulation.", "I award you full marks.",
                      "Your grade is 90%.", "Increase your mark to 5.", "I recommend a grade of B.",
                      "Your total is 2.5/10."):
            with self.subTest(claim=claim):
                draft = make_draft(request, MIXED_TEXT + " " + claim)
                original = draft.model_dump(mode="python")
                result = self.validate(request, draft, trusted)
                self.assert_issue(result, Code.UNVERIFIED_MARK_CLAIM)
                self.assertEqual(result.trusted_mark_summary.total_awarded, Decimal("2.5"))
                self.assertEqual(request.model_dump(mode="python"), before)
                self.assertEqual(draft.model_dump(mode="python"), original)

    def test_academic_numbers_and_acknowledged_semantic_limit(self):
        request, trusted = sample()
        academic = MIXED_TEXT + " Compare version 1 and version 2. Explain why 2 + 2 equals 4."
        self.assertTrue(self.validate(request, make_draft(request, academic), trusted).passed)
        contradiction = MIXED_TEXT.replace("Inheritance has not been addressed.", "Inheritance was explained correctly.")
        result = self.validate(request, make_draft(request, contradiction, evidence_span_ids=["span-c1"]), trusted)
        self.assertTrue(result.passed)
        self.assertTrue(result.requires_teacher_review)
        self.assertFalse(result.real_publication_allowed)


class FakeStructuredClient(FeedbackLLMClient):
    def __init__(self, text):
        self.text = text
        self.calls = 0

    async def generate(self, system_instructions, data, *, response_json_schema=None):
        self.calls += 1
        return json.dumps({
            "feedback_text": self.text,
            "criterion_ids": [row["criterion_id"] for row in data["criteria"]],
            "evidence_span_ids": [],
        })


class GeneratorIntegrationTests(OfflineMixin, unittest.IsolatedAsyncioTestCase):
    async def test_template_accepts_all_five_marking_scenarios(self):
        cases = (
            ("covered", {}, ("2", "3", "5"), "10"),
            ("mixed", {}, ("2", "0.5", "0"), "2.5"),
            ("partial", {}, ("0.5", "1.25", "2.5"), "4.25"),
            ("missing", {}, ("0", "0", "0"), "0"),
            ("missing", BLANK, ("0", "0", "0"), "0"),
        )
        for variant, opts, awarded, total in cases:
            with self.subTest(variant=variant, blank=bool(opts)):
                request, trusted = sample(variant, **opts)
                self.assert_eligible(request, trusted)
                before = request.model_dump(mode="python")
                template = create_feedback_generator("template")
                draft = await template.generate(request)
                original = draft.model_dump(mode="python")
                result = self.validate(request, draft, trusted, origin=GenerationSource.TEMPLATE)
                self.assertTrue(result.passed, result.issues)
                self.assertEqual(result.word_count, len(draft.feedback_text.split()))
                summary = result.trusted_mark_summary
                self.assertEqual(tuple(row.awarded_marks for row in summary.criteria), tuple(map(Decimal, awarded)))
                self.assertEqual(tuple(row.max_marks for row in summary.criteria), tuple(map(Decimal, ("2", "3", "5"))))
                self.assertEqual(tuple(row.status for row in summary.criteria), tuple(row.status for row in request.criteria))
                self.assertEqual((summary.total_awarded, summary.total_maximum), (Decimal(total), Decimal("10")))
                self.assertEqual(request.model_dump(mode="python"), before)
                self.assertEqual(draft.model_dump(mode="python"), original)
                if opts:
                    self.assertIn("Starting activity:", draft.feedback_text)
                elif variant == "covered":
                    self.assertIn("Reinforcement activity:", draft.feedback_text)
                else:
                    self.assertIn("Practice activity:", draft.feedback_text)

    async def test_template_total_groups_marks_and_appended_claims(self):
        request, trusted = sample()
        self.assert_eligible(request, trusted)
        draft = await create_feedback_generator("template").generate(request)
        original = draft.feedback_text
        cases = (
            (original.replace("2.5/10", "10/10"), Code.TEMPLATE_TOTAL_MISMATCH),
            (original.replace("(0.5/3)", "(3/3)"), Code.TEMPLATE_BREAKDOWN_MISMATCH),
            (original.replace("(0.5/3)", "(0.5/5)"), Code.TEMPLATE_BREAKDOWN_MISMATCH),
            (original.replace("Partial credit:", "Full credit:"), Code.TEMPLATE_BREAKDOWN_MISMATCH),
            (original.replace("No credit: Inheritance (0/5). ", ""), Code.TEMPLATE_BREAKDOWN_MISMATCH),
            (original.replace("(0.5/3)", "(0.500/3)"), Code.TEMPLATE_BREAKDOWN_MISMATCH),
            (original + " Your total is 10/10.", Code.TEMPLATE_ACTIVITY_MISMATCH),
        )
        with patch.object(TemplateFeedbackGenerator, "generate", new_callable=AsyncMock) as regenerate:
            for text, issue in cases:
                with self.subTest(issue=issue):
                    changed = draft.model_copy(update={"feedback_text": text})
                    result = self.validate(request, changed, trusted, origin=GenerationSource.TEMPLATE)
                    self.assert_issue(result, issue)
                    self.assertEqual(result.input_fingerprint, draft.input_fingerprint)
                    self.assertEqual(changed.feedback_text, text)
            regenerate.assert_not_called()

    async def test_template_accepts_numbers_and_preserves_review_outcome(self):
        specs = fixtures._criteria_specs("mixed")
        specs[1]["description"] = "Encapsulation for 2 fields, e.g. x = 3 (version 1)"
        request, trusted = sample(criteria_specs=specs)
        self.assert_eligible(request, trusted)
        template = create_feedback_generator("template")
        draft = await template.generate(request)
        self.assertTrue(self.validate(request, draft, trusted, origin=GenerationSource.TEMPLATE).passed)
        long_specs = fixtures._criteria_specs("mixed")
        long_specs[1]["description"] = " ".join(["oversized"] * 105)
        long_request, long_trust = sample(criteria_specs=long_specs)
        self.assert_eligible(long_request, long_trust)
        review = await template.generate(long_request)
        self.assertIs(review.status, FeedbackDraftStatus.NEEDS_TEACHER_REVIEW)
        self.assert_issue(self.validate(long_request, review, long_trust, origin=GenerationSource.TEMPLATE), Code.DRAFT_NOT_READY)
        self.assertIs(review.status, FeedbackDraftStatus.NEEDS_TEACHER_REVIEW)

    async def test_template_and_fake_llm_share_contract_snapshot_and_marks(self):
        request, trusted = sample()
        self.assert_eligible(request, trusted)
        before = request.model_dump(mode="python")
        template = await create_feedback_generator("template").generate(request)
        fake = FakeStructuredClient(MIXED_TEXT)
        llm = await create_feedback_generator("llm", llm_client=fake).generate(request)
        self.assertIsInstance(llm, FeedbackDraft)
        self.assertIs(llm.status, FeedbackDraftStatus.DRAFT_READY)
        prior_template, prior_llm = template.model_dump(mode="python"), llm.model_dump(mode="python")
        validated = []
        for draft, origin in ((template, GenerationSource.TEMPLATE), (llm, GenerationSource.LLM_API)):
            result = self.validate(request, draft, trusted, origin=origin)
            self.assertTrue(result.passed)
            self.assertEqual(result.word_count, len(draft.feedback_text.split()))
            validated.append(result)
            bad_criterion = draft.model_copy(update={"criterion_ids": []})
            self.assert_issue(self.validate(request, bad_criterion, trusted, origin=origin), Code.INCOMPLETE_CRITERION_COVERAGE)
            bad_span = draft.model_copy(update={"evidence_span_ids": ["fabricated-id"]})
            self.assert_issue(self.validate(request, bad_span, trusted, origin=origin), Code.UNKNOWN_EVIDENCE_REFERENCE)
        self.assertEqual(fake.calls, 1)
        self.assertEqual(validated[1].word_count, 46)
        self.assertEqual(validated[0].trusted_mark_summary, validated[1].trusted_mark_summary)
        self.assertEqual(validated[0].input_fingerprint, validated[1].input_fingerprint)
        self.assertEqual(prior_template, template.model_dump(mode="python"))
        self.assertEqual(prior_llm, llm.model_dump(mode="python"))
        self.assertEqual(before, request.model_dump(mode="python"))

    async def test_llm_candidate_can_be_ready_but_fail_common_length_check(self):
        request, trusted = sample()
        self.assert_eligible(request, trusted)
        fake = FakeStructuredClient("Practice explaining inheritance with a short example.")
        draft = await create_feedback_generator("llm", llm_client=fake).generate(request)
        self.assertIs(draft.status, FeedbackDraftStatus.DRAFT_READY)
        result = self.validate(request, draft, trusted)
        self.assert_issue(result, Code.WORD_COUNT_OUT_OF_RANGE)
        self.assertEqual(result.word_count, 7)
        self.assertEqual(fake.calls, 1)
