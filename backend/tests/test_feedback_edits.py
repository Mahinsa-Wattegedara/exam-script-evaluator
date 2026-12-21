"""Offline teacher-edit validation and Phase 4 integration with synthetic facts."""

from contextlib import ExitStack, contextmanager
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from hashlib import sha256
import inspect
import json
import socket
import unittest
from unittest.mock import patch

import httpx
import test_feedback_generators as fixtures
import test_feedback_llm as llm_fixtures
import test_feedback_validation as vf

from app.schemas.feedback import (
    AnswerEvidenceStatus, CriterionStatus, FeedbackDraft, FeedbackDraftStatus,
    FeedbackEligibilityStatus, FeedbackRequest, GenerationSource, InputProvenance,
    compute_feedback_input_fingerprint, evaluate_feedback_input_eligibility,
)
from app.services.feedback import factory, llm, llm_client, service, template, validation

Code = validation.FeedbackValidationIssueCode
Status = validation.FeedbackValidationStatus
Eligibility = FeedbackEligibilityStatus
ACTION = "Write a Python example containing a parent class and a subclass, and explain how inheritance enables code reuse."
PROSE = (
    "Connect objects and classes to encapsulation so each example has a clear purpose. "
    + ACTION + " Use the rubric to compare your examples with the relevant criterion."
)
CREDENTIAL_MARKER = "synthetic-key-do-not-echo"


@contextmanager
def forbid_generation():
    entrypoints = (
        (service.FeedbackService, "generate"),
        (service, "create_feedback_generator"),
        (factory, "create_feedback_generator"),
        (template.TemplateFeedbackGenerator, "generate"),
        (llm.LLMFeedbackGenerator, "generate"),
        (llm_fixtures.FakeClient, "generate"),
        (llm_client.GeminiFeedbackClient, "__init__"),
        (llm_client.GeminiFeedbackClient, "generate"),
        (httpx.AsyncClient, "__init__"),
        (httpx.Client, "__init__"),
    )
    with ExitStack() as stack:
        for obj, name in entrypoints:
            stack.enter_context(patch.object(obj, name, side_effect=AssertionError("Generation during edit validation")))
        stack.enter_context(patch.object(socket.socket, "connect", side_effect=AssertionError("Unexpected network")))
        stack.enter_context(patch.object(socket, "getaddrinfo", side_effect=AssertionError("Unexpected DNS")))
        yield


def capture(request, original, trusted):
    return {
        "expected_input_fingerprint": compute_feedback_input_fingerprint(request),
        "expected_original_content_fingerprint": validation.compute_original_feedback_content_fingerprint(original),
        "expected_generation_source": original.generated_by,
        **trusted,
    }


_DEFAULT = object()


def edit(request, original, binding, *, text=PROSE, criteria=_DEFAULT, evidence=_DEFAULT):
    return validation.validate_edited_feedback(
        request, original, edited_text=text,
        criterion_ids=["C1", "C2", "C3"] if criteria is _DEFAULT else criteria,
        evidence_span_ids=[] if evidence is _DEFAULT else evidence,
        **binding,
    )


class EditAssertions:
    def assert_rejected(self, result, code, *, status=Status.FAILED_CHECKS):
        self.assertIsInstance(result, validation.EditedFeedbackValidationResult)
        self.assertIs(result.validation.status, status)
        self.assertIn(code, tuple(issue.code for issue in result.validation.issues))
        self.assertIsNone(result.candidate)
        self.assertFalse(result.passed)
        self.assertTrue(result.requires_teacher_review)
        self.assertFalse(result.real_publication_allowed)
        if status is Status.BLOCKED_INPUT:
            self.assertIsNone(result.validation.trusted_mark_summary)

    def assert_accepted(self, result):
        self.assertIs(result.validation.status, Status.CHECKS_PASSED)
        self.assertEqual(result.validation.issues, ())
        self.assertTrue(result.passed)
        self.assertTrue(result.requires_teacher_review)
        self.assertFalse(result.real_publication_allowed)
        self.assertIsInstance(result.candidate, validation.EditedFeedbackCandidate)
        self.assertNotIsInstance(result.candidate, FeedbackDraft)


class FeedbackEditTests(EditAssertions, unittest.TestCase):
    def setUp(self):
        self.enterContext(forbid_generation())
        self.request, self.trusted = vf.sample()
        self.original = vf.make_draft(self.request)
        self.binding = capture(self.request, self.original, self.trusted)

    def test_public_contract_and_actual_common_helpers(self):
        generated = validation.validate_feedback_draft
        edited = validation.validate_edited_feedback
        self.assertFalse(inspect.iscoroutinefunction(generated))
        self.assertFalse(inspect.iscoroutinefunction(edited))
        self.assertEqual(tuple(inspect.signature(generated).parameters), (
            "request", "draft", "access_context", "expected_source", "expected_approved_rubric",
            "controlled_synthetic_fixture", "expected_generation_source",
        ))
        self.assertIs(inspect.signature(generated).return_annotation, validation.FeedbackValidationResult)
        self.assertIs(service.validate_feedback_draft, generated)
        self.assertIs(validation.evaluate_feedback_input_eligibility, evaluate_feedback_input_eligibility)
        self.assertIs(validation.compute_feedback_input_fingerprint, compute_feedback_input_fingerprint)
        with patch.object(validation, "_authorized_snapshot", wraps=validation._authorized_snapshot) as preflight, \
             patch.object(validation, "_check_inspected_candidate", wraps=validation._check_inspected_candidate) as original_checks, \
             patch.object(validation, "_feedback_text_issue", wraps=validation._feedback_text_issue) as text_checks, \
             patch.object(validation, "count_feedback_words", wraps=validation.count_feedback_words) as word_count, \
             patch.object(validation, "_criterion_issues", wraps=validation._criterion_issues) as criteria, \
             patch.object(validation, "_evidence_issues", wraps=validation._evidence_issues) as evidence, \
             patch.object(validation, "_trusted_mark_summary", wraps=validation._trusted_mark_summary) as marks, \
             patch.object(validation, "_has_action", wraps=validation._has_action) as action:
            result = edit(self.request, self.original, self.binding, evidence=["span-c1"])
        self.assert_accepted(result)
        preflight.assert_called_once()
        original_checks.assert_called_once()
        marks.assert_called_once()
        snapshot = original_checks.call_args.args[0]
        self.assertIsNot(snapshot, self.request)
        self.assertIsNot(snapshot.criteria[0], self.request.criteria[0])
        self.assertIsNot(snapshot.evidence_spans[0], self.request.evidence_spans[0])
        for shared in (text_checks, word_count, criteria, evidence, action):
            self.assertEqual(shared.call_count, 2)
        self.assertEqual(list(Status), [Status.BLOCKED_INPUT, Status.FAILED_CHECKS, Status.CHECKS_PASSED])

    def test_trusted_eligibility_rejects_unverified_edits_before_original_checks(self):
        original_check = validation._inspect_draft
        wrong = {
            "assessment_id": "other-assessment", "question_id": "other-question", "answer_id": "other-answer",
            "script_code": "other-script", "rubric_id": "other-rubric",
            "rubric_version": 99, "transcript_version": 99,
        }
        candidates = [
            (key, self.request, {"expected_source": self.trusted["expected_source"].model_copy(update={key: value})},
             Eligibility.BLOCKED_STALE_SOURCE)
            for key, value in wrong.items()
        ]
        invalid_marks = self.request.model_copy(deep=True)
        invalid_marks.criteria[1].awarded_marks = Decimal("10")
        candidates.extend((
            ("missing authentication", self.request, {"access_context": None}, Eligibility.BLOCKED_AUTHENTICATION),
            ("invalid context", self.request, {"access_context": object()}, Eligibility.BLOCKED_AUTHENTICATION),
            ("wrong role", self.request, {"access_context": fixtures.make_teacher_owner_context(role="STUDENT")}, Eligibility.BLOCKED_AUTHORIZATION),
            ("wrong owner", self.request, {"access_context": fixtures.make_teacher_owner_context(assessment_owner_id="other-owner")}, Eligibility.BLOCKED_ASSESSMENT_OWNERSHIP),
            ("missing source", self.request, {"expected_source": None}, Eligibility.BLOCKED_MISSING_SOURCE),
            ("missing rubric", self.request, {"expected_approved_rubric": None}, Eligibility.BLOCKED_MISSING_RUBRIC),
            ("rubric mismatch", self.request, {"expected_approved_rubric": fixtures.make_approved_rubric(question_text="Other question.")}, Eligibility.BLOCKED_STALE_SOURCE),
            ("missing fixture", self.request, {"controlled_synthetic_fixture": None}, Eligibility.BLOCKED_SYNTHETIC_FIXTURE),
            ("different fixture", self.request, {"controlled_synthetic_fixture": fixtures.make_synthetic_request("partial")}, Eligibility.BLOCKED_SYNTHETIC_FIXTURE),
            ("verified provenance", self.request.model_copy(update={"provenance": InputProvenance.SERVER_VERIFIED}), {}, Eligibility.BLOCKED_UNVERIFIED_PROVENANCE),
            ("invalid marks", invalid_marks, {}, Eligibility.BLOCKED_INVALID_INPUT),
        ))
        with patch.object(validation, "_inspect_draft", wraps=original_check) as check:
            for label, request, overrides, eligibility in candidates:
                with self.subTest(label=label):
                    result = edit(request, self.original, self.binding | overrides)
                    self.assertIs(result.validation.status, Status.BLOCKED_INPUT)
                    self.assertIs(result.validation.eligibility_status, eligibility)
                    self.assertIsNone(result.candidate)
                    self.assertIsNone(result.validation.trusted_mark_summary)
            with patch.object(validation, "_validated_feedback_request_snapshot", side_effect=AssertionError("Alias check was bypassed")):
                result = edit(self.request, self.original, self.binding | {"controlled_synthetic_fixture": self.request})
                self.assert_rejected(result, Code.INELIGIBLE_INPUT, status=Status.BLOCKED_INPUT)
                self.assertIs(result.validation.eligibility_status, Eligibility.BLOCKED_SYNTHETIC_FIXTURE)
            check.assert_not_called()

    def test_failed_original_checks_and_source_type_cannot_be_bypassed(self):
        not_ready = self.original.model_copy(update={"status": FeedbackDraftStatus.NEEDS_TEACHER_REVIEW, "feedback_text": None})
        cases = (
            (None, Code.INVALID_DRAFT),
            (self.original.model_dump(), Code.INVALID_DRAFT),
            (not_ready, Code.DRAFT_NOT_READY),
            (self.original.model_copy(update={"generated_by": GenerationSource.TEMPLATE}), Code.GENERATION_SOURCE_MISMATCH),
            (self.original.model_copy(update={"generated_by": "llm_api"}), Code.INVALID_DRAFT),
            (self.original.model_copy(update={"generated_at": datetime(2026, 1, 1)}), Code.INVALID_TIMESTAMP),
            (self.original.model_copy(update={"input_fingerprint": None}), Code.INVALID_FINGERPRINT),
            (self.original.model_copy(update={"feedback_text": "Just a few words."}), Code.WORD_COUNT_OUT_OF_RANGE),
            (self.original.model_copy(update={"criterion_ids": ["C1", "C2"]}), Code.INCOMPLETE_CRITERION_COVERAGE),
        )
        for original, code in cases:
            with self.subTest(code=code):
                result = edit(self.request, original, self.binding)
                self.assert_rejected(result, code)
                self.assertEqual(result.validation.issues[0].code, Code.ORIGINAL_CANDIDATE_VALIDATION_FAILED)
        self.assert_rejected(
            edit(self.request, self.original, self.binding | {"expected_generation_source": "llm_api"}),
            Code.INVALID_EXPECTED_SOURCE, status=Status.BLOCKED_INPUT,
        )
        with self.assertRaises(TypeError):
            edit(self.request, None, self.binding | {"previously_validated": True})

    def test_edit_fingerprints_must_be_independently_supplied_and_canonical(self):
        for bad in (None, 123, "", "b" * 63, "G" * 64, "A" * 64, " " + "a" * 64):
            with self.subTest(bad=bad):
                self.assert_rejected(
                    edit(self.request, self.original, self.binding | {"expected_input_fingerprint": bad}),
                    Code.INVALID_FINGERPRINT,
                )
                self.assert_rejected(
                    edit(self.request, self.original, self.binding | {"expected_original_content_fingerprint": bad}),
                    Code.INVALID_ORIGINAL_CONTENT_FINGERPRINT,
                )
        stale = "0" * 64
        request = self.request.model_copy(update={"input_fingerprint": stale})
        self.assert_accepted(edit(request, self.original, self.binding))
        self.assert_rejected(
            edit(request, self.original, self.binding | {"expected_input_fingerprint": stale}), Code.STALE_DRAFT,
        )
        self.assert_rejected(
            edit(request, self.original, self.binding | {"expected_original_content_fingerprint": stale}),
            Code.ORIGINAL_CONTENT_MISMATCH,
        )

    def test_separately_authorized_changes_and_equal_totals_stale_old_drafts(self):
        different_marks = fixtures._criteria_specs("mixed")
        different_marks[1]["awarded_marks"] = Decimal("1")
        same_total = fixtures._criteria_specs("mixed")
        same_total[0].update(status=CriterionStatus.PARTIAL, awarded_marks=Decimal("0.5"))
        same_total[1]["awarded_marks"] = Decimal("2")
        cases = [
            ("marks changed", *vf.sample(criteria_specs=different_marks), Decimal("3")),
            ("equal total", *vf.sample(criteria_specs=same_total), Decimal("2.5")),
            ("rubric version", *vf.sample(rubric_version=99), Decimal("2.5")),
            ("transcript version", *vf.sample(transcript_version=99), Decimal("2.5")),
            ("transcript content", *vf.sample(approved_transcript="Updated independently approved synthetic transcript."), Decimal("2.5")),
            ("evidence content", *vf.sample(evidence_spans=[
                {"span_id": "span-c1", "text": "Edited synthetic evidence."},
                {"span_id": "span-c2", "text": "Encapsulation example."},
            ]), Decimal("2.5")),
        ]
        answer = self.request.model_copy(update={"answer_id": "other-answer"})
        independent = fixtures.make_synthetic_request().model_copy(update={"answer_id": "other-answer"})
        facts = fixtures.make_eligibility_kwargs(
            expected_source=fixtures.make_expected_source(answer_id="other-answer"),
            controlled_synthetic_fixture=independent,
        )
        cases.append(("other answer", answer, facts, Decimal("2.5")))
        previous = self.original.input_fingerprint
        for label, request, trusted, total in cases:
            with self.subTest(label=label):
                self.assertTrue(evaluate_feedback_input_eligibility(request, **trusted).eligible)
                current = compute_feedback_input_fingerprint(request)
                self.assertNotEqual(current, previous)
                recent_draft = vf.make_draft(request)
                fresh = edit(request, recent_draft, capture(request, recent_draft, trusted))
                self.assert_accepted(fresh)
                self.assertEqual(fresh.validation.trusted_mark_summary.total_awarded, total)
                stale_result = edit(request, self.original, self.binding | trusted | {"expected_input_fingerprint": current})
                self.assert_rejected(stale_result, Code.STALE_DRAFT)
                self.assertIsNone(stale_result.validation.input_fingerprint)
                self.assertEqual(self.original.input_fingerprint, previous)

    def test_canonical_content_golden_payload_exact_fields(self):
        # Construct both JSON payloads independently of the production helpers.
        canonical = compute_feedback_input_fingerprint(self.request)
        common = {
            "format": "scriptx-module4-original-feedback-content-v1",
            "feedback_text": vf.MIXED_TEXT,
            "criterion_ids": ["C1", "C2", "C3"],
            "evidence_span_ids": [],
            "generation_source": "llm_api",
            "generated_at_utc": "2026-01-01T00:00:00.000000+00:00",
            "input_fingerprint": canonical,
        }
        original_hash = sha256(json.dumps(common, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        self.assertEqual(self.binding["expected_original_content_fingerprint"], original_hash)
        self.assertEqual(validation.compute_original_feedback_content_fingerprint(self.original), original_hash)
        changed_zone = self.original.model_copy(update={
            "generated_at": self.original.generated_at.astimezone(timezone(timedelta(hours=5, minutes=30))),
            "warnings": ["Local warning is outside content identity."],
        })
        self.assertEqual(validation.compute_original_feedback_content_fingerprint(changed_zone), original_hash)

        exact = " \t" + PROSE.replace("Connect", "Connect café") + "\n  "
        result = edit(self.request, self.original, self.binding, text=exact, criteria=["C3", "C2", "C1"], evidence=["span-c1"])
        self.assert_accepted(result)
        candidate = result.candidate
        edited = common | {
            "format": "scriptx-module4-edited-feedback-content-v1",
            "feedback_text": exact,
            "criterion_ids": ["C3", "C2", "C1"],
            "evidence_span_ids": ["span-c1"],
            "original_content_fingerprint": original_hash,
        }
        expected = sha256(json.dumps(edited, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        self.assertEqual(candidate.edited_content_fingerprint, expected)
        self.assertEqual(validation.compute_edited_feedback_content_fingerprint(candidate), expected)
        self.assertEqual(candidate.feedback_text, exact)
        self.assertEqual(candidate.original_generated_at, self.original.generated_at)
        self.assertNotEqual(expected, original_hash)
        self.assertNotEqual(expected, canonical)

    def test_original_substitution_and_same_input_content_differences(self):
        digest = self.binding["expected_original_content_fingerprint"]
        variants = (
            self.original.model_copy(update={"feedback_text": vf.MIXED_TEXT + " Use the rubric again."}),
            self.original.model_copy(update={"feedback_text": " " + vf.MIXED_TEXT + " "}),
            self.original.model_copy(update={"criterion_ids": ["C3", "C2", "C1"]}),
            self.original.model_copy(update={"evidence_span_ids": ["span-c1"]}),
            self.original.model_copy(update={"generated_at": self.original.generated_at + timedelta(seconds=1)}),
            self.original.model_copy(update={"generated_by": GenerationSource.TEMPLATE}),
        )
        for candidate in variants:
            self.assertEqual(candidate.input_fingerprint, self.original.input_fingerprint)
            self.assertNotEqual(validation.compute_original_feedback_content_fingerprint(candidate), digest)
        for candidate in variants[:-1]:
            with self.subTest(candidate_fields=candidate.model_fields_set):
                self.assert_rejected(edit(self.request, candidate, self.binding), Code.ORIGINAL_CONTENT_MISMATCH)
        renewed = edit(self.request, variants[0], capture(self.request, variants[0], self.trusted))
        reference = edit(self.request, self.original, self.binding)
        self.assert_accepted(renewed)
        self.assert_accepted(reference)
        self.assertNotEqual(renewed.candidate.edited_content_fingerprint, reference.candidate.edited_content_fingerprint)
        with self.assertRaises(ValueError):
            validation.compute_original_feedback_content_fingerprint(self.original.model_copy(update={"generated_at": None}))

    def test_noop_and_repeated_revisions_get_fresh_exact_content_identities(self):
        with patch.object(validation, "_check_edited_content", wraps=validation._check_edited_content) as checks:
            original_text = edit(self.request, self.original, self.binding, text=self.original.feedback_text)
            base = edit(self.request, self.original, self.binding)
            repeat = edit(self.request, self.original, self.binding)
            wording = edit(self.request, self.original, self.binding, text=PROSE + " Use clear names in each example.")
            reordered = edit(self.request, self.original, self.binding, criteria=["C2", "C3", "C1"])
            cited = edit(self.request, self.original, self.binding, evidence=["span-c2", "span-c1"])
            recited = edit(self.request, self.original, self.binding, evidence=["span-c1", "span-c2"])
            rejected = edit(self.request, self.original, self.binding, text="Study harder.")
        self.assertEqual(checks.call_count, 8)
        accepted = (original_text, base, repeat, wording, reordered, cited, recited)
        for item in accepted:
            self.assert_accepted(item)
            self.assertEqual(item.candidate.input_fingerprint, self.original.input_fingerprint)
        self.assertEqual(base.candidate, repeat.candidate)
        self.assertEqual(len({item.candidate.edited_content_fingerprint for item in accepted}), 6)
        self.assertNotEqual(original_text.candidate.edited_content_fingerprint,
                            original_text.candidate.original_content_fingerprint)
        other_binding = replace(base.candidate, input_fingerprint="1" * 64)
        self.assertNotEqual(validation.compute_edited_feedback_content_fingerprint(other_binding), base.candidate.edited_content_fingerprint)
        self.assert_rejected(rejected, Code.WORD_COUNT_OUT_OF_RANGE)

    def test_raw_text_types_utf8_and_exact_shared_resource_ceiling(self):
        class StringSubclass(str):
            pass
        limit = llm_client.MAX_GENERATED_TEXT_BYTES
        exact = PROSE + " "
        exact += "é" * ((limit - len(exact.encode("utf-8"))) // 2)
        if len(exact.encode("utf-8")) != limit:
            exact += "a"
        self.assertEqual(len(exact.encode("utf-8")), 32 * 1024)
        valid = edit(self.request, self.original, self.binding, text=exact)
        self.assert_accepted(valid)
        self.assertEqual(valid.candidate.feedback_text, exact)
        for text, code in (
            (None, Code.EMPTY_FEEDBACK),
            ("", Code.EMPTY_FEEDBACK),
            (" \t\n ", Code.EMPTY_FEEDBACK),
            (42, Code.INVALID_FEEDBACK_TEXT),
            (StringSubclass(PROSE), Code.INVALID_FEEDBACK_TEXT),
            (PROSE + "\ud800", Code.INVALID_FEEDBACK_TEXT),
            (exact + "a", Code.OVERSIZED_FEEDBACK),
        ):
            with self.subTest(code=code, kind=type(text).__name__):
                result = edit(self.request, self.original, self.binding, text=text)
                self.assert_rejected(result, code)
                if code is Code.EMPTY_FEEDBACK:
                    self.assertEqual(result.validation.word_count, 0)

    def test_word_boundaries_use_exact_whitespace_token_count(self):
        first = "Write an inheritance example with one parent-class and 2 subclasses.\n\t"
        self.assertEqual(len(first.split()), 10)
        for count in (39, 40, 41, 99, 100, 101):
            with self.subTest(words=count):
                text = first + " \t ".join(["detail,"] * (count - len(first.split())))
                result = edit(self.request, self.original, self.binding, text=text)
                self.assertEqual(result.validation.word_count, count)
                if 40 <= count <= 100:
                    self.assert_accepted(result)
                    self.assertEqual(result.candidate.feedback_text, text)
                else:
                    self.assert_rejected(result, Code.WORD_COUNT_OUT_OF_RANGE)

    def test_actionable_positive_and_inadequate_advice(self):
        filler = " Context details support this lesson." * 8
        for advice in (ACTION, "Explain how inheritance helps an example reuse behavior.",
                       "Compare inheritance and encapsulation using a short example."):
            with self.subTest(advice=advice):
                self.assert_accepted(edit(self.request, self.original, self.binding, text=advice + filler))
        for advice in ("Well done on the work.", "Study harder.", "Try again.", "Write.",
                       "Write about football rules.", "Write nothing about inheritance."):
            with self.subTest(advice=advice):
                self.assert_rejected(
                    edit(self.request, self.original, self.binding, text=advice + filler),
                    Code.ACTIONABLE_IMPROVEMENT_NOT_DETECTED,
                )

    def test_exact_ordered_criterion_coverage_and_evidence_membership(self):
        cases = (
            ("criteria", ["C1", "C2"], Code.INCOMPLETE_CRITERION_COVERAGE),
            ("criteria", ["C1", "C2", "other-rubric-C3"], Code.UNKNOWN_CRITERION_REFERENCE),
            ("criteria", ["C1", "C2", "C3", "C3"], Code.DUPLICATE_CRITERION_REFERENCE),
            ("criteria", ["C1", "C2", ""], Code.INVALID_CRITERION_REFERENCE),
            ("criteria", ["C1", "C2", " C3"], Code.INVALID_CRITERION_REFERENCE),
            ("criteria", ("C1", "C2", "C3"), Code.INVALID_CRITERION_REFERENCE),
            ("criteria", None, Code.INVALID_CRITERION_REFERENCE),
            ("evidence", ["historical-answer-span"], Code.UNKNOWN_EVIDENCE_REFERENCE),
            ("evidence", ["span-c1", "span-c1"], Code.DUPLICATE_EVIDENCE_REFERENCE),
            ("evidence", [""], Code.INVALID_EVIDENCE_REFERENCE),
            ("evidence", [12], Code.INVALID_EVIDENCE_REFERENCE),
            ("evidence", ["span-c1 "], Code.INVALID_EVIDENCE_REFERENCE),
            ("evidence", "span-c1", Code.INVALID_EVIDENCE_REFERENCE),
        )
        for field, value, code in cases:
            with self.subTest(field=field, code=code):
                self.assert_rejected(edit(self.request, self.original, self.binding, **{field: value}), code)
        for evidence in ([], ["span-c1"], ["span-c2"]):
            result = edit(self.request, self.original, self.binding, criteria=["C2", "C1", "C3"], evidence=evidence)
            self.assert_accepted(result)
            self.assertEqual(result.candidate.criterion_ids, ("C2", "C1", "C3"))
            self.assertEqual(result.candidate.evidence_span_ids, tuple(evidence))

    def test_absent_span_metadata_and_confirmed_blank_differ_from_unavailable_evidence(self):
        request, trusted = vf.sample(evidence_spans=[], add_default_references=False)
        original = vf.make_draft(request)
        self.assert_accepted(edit(request, original, capture(request, original, trusted)))
        blank, blank_trust = vf.sample("missing", **vf.BLANK)
        original = vf.make_draft(blank)
        binding = capture(blank, original, blank_trust)
        self.assert_accepted(edit(blank, original, binding))
        self.assert_rejected(edit(blank, original, binding, evidence=["span-c1"]), Code.UNKNOWN_EVIDENCE_REFERENCE)
        for state in (
            AnswerEvidenceStatus.TRANSCRIPT_MISSING, AnswerEvidenceStatus.OCR_FAILED,
            AnswerEvidenceStatus.NOT_ATTEMPTED, AnswerEvidenceStatus.NEEDS_REVIEW,
        ):
            with self.subTest(state=state):
                request, trusted = vf.sample("missing", answer_evidence_status=state,
                                             approved_transcript="", transcript_version=None, evidence_spans=[])
                result = edit(request, original, binding | trusted)
                self.assert_rejected(result, Code.INELIGIBLE_INPUT, status=Status.BLOCKED_INPUT)
                self.assertIs(result.validation.eligibility_status, Eligibility.BLOCKED_MISSING_EVIDENCE)

    def test_llm_edits_screen_explicit_marks_statuses_and_allow_academic_numbers(self):
        claims = (
            "Your total is 10/10.", "Your selected total is 8/10.", "You received 3 marks for encapsulation.",
            "I award you full marks.", "Your grade is 90%.", "Increase your mark to 5.",
            "Inheritance: COVERED.", "C3: Full credit.", "Full credit: Inheritance (5/5).",
            "Encapsulation (3/3).", "The selected total is unavailable.",
        )
        for claim in claims:
            with self.subTest(claim=claim):
                result = edit(self.request, self.original, self.binding, text=f"{PROSE} {claim}")
                self.assert_rejected(result, Code.UNVERIFIED_EDITED_GRADING_CLAIM)
                self.assertEqual(result.validation.trusted_mark_summary.total_awarded, Decimal("2.5"))
        text = PROSE + " Write two examples. Compare version 1 and version 2. Explain why 2 + 2 equals 4. Demonstrate the fraction 1/2 using a relevant example."
        result = edit(self.request, self.original, self.binding, text=text)
        self.assert_accepted(result)
        self.assertIs(result.candidate.original_generation_source, GenerationSource.LLM_API)

    def test_lexical_semantic_limit_never_grants_approval(self):
        text = PROSE + " Inheritance was explained correctly."
        result = edit(self.request, self.original, self.binding, text=text)
        self.assert_accepted(result)
        self.assertIs(self.request.criteria[2].status, CriterionStatus.MISSING)
        self.assertEqual(result.validation.trusted_mark_summary.criteria[2].awarded_marks, Decimal("0"))
        self.assertEqual(result.candidate.feedback_text, text)

    def test_exact_marks_and_statuses_in_all_five_scenarios_under_low_precision(self):
        cases = (
            ("covered", {}, ("2", "3", "5"), "10"),
            ("mixed", {}, ("2", "0.5", "0"), "2.5"),
            ("partial", {}, ("0.5", "1.25", "2.5"), "4.25"),
            ("missing", {}, ("0", "0", "0"), "0"),
            ("missing", vf.BLANK, ("0", "0", "0"), "0"),
        )
        for selection, options, award, total in cases:
            with self.subTest(selection=selection, blank=bool(options)):
                request, trusted = vf.sample(selection, **options)
                if selection == "mixed":
                    request.criteria[1].awarded_marks = Decimal("0.5000")
                original = vf.make_draft(request, PROSE)
                binding = capture(request, original, trusted)
                request_before = request.model_dump(mode="python")
                rubric_before = trusted["expected_approved_rubric"].model_dump(mode="python")
                with localcontext() as context:
                    context.prec = 1
                    result = edit(request, original, binding)
                    self.assertEqual(context.prec, 1)
                self.assert_accepted(result)
                summary = result.validation.trusted_mark_summary
                self.assertIsInstance(summary.total_awarded, Decimal)
                self.assertIsInstance(summary.total_maximum, Decimal)
                self.assertEqual((summary.total_awarded, summary.total_maximum), (Decimal(total), Decimal("10")))
                self.assertEqual(tuple(row.awarded_marks for row in summary.criteria), tuple(map(Decimal, award)))
                self.assertEqual(tuple(row.max_marks for row in summary.criteria), tuple(map(Decimal, ("2", "3", "5"))))
                self.assertEqual(tuple(row.status for row in summary.criteria), tuple(row.status for row in request.criteria))
                self.assertTrue(all(isinstance(row.awarded_marks, Decimal) and isinstance(row.max_marks, Decimal)
                                    for row in summary.criteria))
                if selection == "mixed":
                    self.assertEqual(summary.criteria[1].awarded_marks.as_tuple(), Decimal("0.5000").as_tuple())
                self.assertEqual(request.model_dump(mode="python"), request_before)
                self.assertEqual(trusted["expected_approved_rubric"].model_dump(mode="python"), rubric_before)

    def test_eligible_extreme_exact_marks_fail_without_rounding_or_generation(self):
        specs = fixtures._criteria_specs("mixed")
        tiny = Decimal("1e-40")
        specs[1].update(awarded_marks=tiny, allowed_partial_marks=[tiny, Decimal("1")])
        request, trusted = vf.sample(criteria_specs=specs)
        self.assertTrue(evaluate_feedback_input_eligibility(request, **trusted).eligible)
        original = vf.make_draft(request)
        result = edit(request, original, capture(request, original, trusted))
        self.assert_rejected(result, Code.UNSAFE_MARK_REPRESENTATION)
        self.assertIsNone(result.validation.trusted_mark_summary)
        self.assertEqual(request.criteria[1].awarded_marks, tiny)

    def test_neither_valid_nor_invalid_edits_generate_or_leak_failure_markers(self):
        transcript = "synthetic-transcript-do-not-echo"
        request, trusted = vf.sample(approved_transcript=transcript)
        original = vf.make_draft(request)
        binding = capture(request, original, trusted)
        bad_text = CREDENTIAL_MARKER + " " + transcript
        before = request.model_dump(mode="python")
        original_before = original.model_dump(mode="python")
        self.assert_accepted(edit(request, original, binding))
        bad_cases = (
            (edit(request, original, binding, text=bad_text), Code.WORD_COUNT_OUT_OF_RANGE),
            (edit(request, original, binding, evidence=["fabricated-evidence"]), Code.UNKNOWN_EVIDENCE_REFERENCE),
            (edit(request, original, binding, text=PROSE + " Your total is 10/10."), Code.UNVERIFIED_EDITED_GRADING_CLAIM),
            (edit(request, original, binding | {"expected_input_fingerprint": "f" * 64}), Code.STALE_DRAFT),
            (edit(request, original.model_copy(update={"feedback_text": bad_text}), binding), Code.ORIGINAL_CANDIDATE_VALIDATION_FAILED),
        )
        for result, issue in bad_cases:
            self.assert_rejected(result, issue)
            for marker in (bad_text, CREDENTIAL_MARKER, transcript, "fabricated-evidence",
                           request.script_code, original.feedback_text):
                self.assertNotIn(marker, repr(result))
        self.assertEqual(request.model_dump(mode="python"), before)
        self.assertEqual(original.model_dump(mode="python"), original_before)
        error = RuntimeError("synthetic programming defect")
        with patch.object(validation, "_has_action", side_effect=error), self.assertRaises(RuntimeError) as raised:
            edit(request, original, binding)
        self.assertIs(raised.exception, error)

    def test_success_detaches_references_and_preserves_original_and_trusted_facts(self):
        request_before = self.request.model_dump(mode="python")
        original_before = self.original.model_dump(mode="python")
        fact_before = {
            name: value.model_dump(mode="python") for name, value in self.trusted.items() if name != "access_context"
        }
        criteria = ["C3", "C1", "C2"]
        evidence = ["span-c2"]
        result = edit(self.request, self.original, self.binding, criteria=criteria, evidence=evidence)
        self.assert_accepted(result)
        criteria.clear()
        evidence.append("span-c1")
        self.assertEqual(result.candidate.criterion_ids, ("C3", "C1", "C2"))
        self.assertEqual(result.candidate.evidence_span_ids, ("span-c2",))
        with self.assertRaises(FrozenInstanceError):
            result.candidate.feedback_text = "Mutated."
        with self.assertRaises(FrozenInstanceError):
            result.candidate = None
        self.assertEqual(self.request.model_dump(mode="python"), request_before)
        self.assertEqual(self.original.model_dump(mode="python"), original_before)
        self.assertEqual(
            {name: self.trusted[name].model_dump(mode="python") for name in fact_before}, fact_before
        )


class FeedbackEditIntegrationTests(EditAssertions, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("Unexpected network")))
        self.enterContext(patch.object(socket, "getaddrinfo", side_effect=AssertionError("Unexpected DNS")))
        self.enterContext(patch.object(httpx.AsyncClient, "__init__", side_effect=AssertionError("Unexpected HTTPX client")))

    async def test_actual_template_retains_exact_block_and_allows_new_activity_or_mark_free_prose(self):
        request, trusted = vf.sample()
        initial = await service.FeedbackService().generate(request, **trusted)
        self.assertIs(initial.status, service.FeedbackServiceStatus.VALIDATED_CANDIDATE)
        original = initial.draft
        self.assertIs(original.generated_by, GenerationSource.TEMPLATE)
        binding = capture(request, original, trusted)
        block, separator, _ = original.feedback_text.partition(" Practice activity:")
        self.assertTrue(separator)
        new_text = block + " " + ACTION
        generated = validation.validate_feedback_draft(
            request, original.model_copy(update={"feedback_text": new_text}),
            expected_generation_source=GenerationSource.TEMPLATE, **trusted,
        )
        self.assertFalse(generated.passed)
        self.assertIn(Code.TEMPLATE_ACTIVITY_MISMATCH, {issue.code for issue in generated.issues})
        with forbid_generation():
            no_op = edit(request, original, binding, text=original.feedback_text)
            retained = edit(request, original, binding, text=new_text)
            mark_free = edit(request, original, binding)
            inappropriate = edit(request, original, binding, text=block + " Study harder.")
            overlong = edit(request, original, binding, text=new_text + " detail" * 100)
        for result in (no_op, retained, mark_free):
            self.assert_accepted(result)
            self.assertIs(result.candidate.original_generation_source, GenerationSource.TEMPLATE)
            self.assertEqual(result.validation.trusted_mark_summary, initial.trusted_mark_summary)
            self.assertEqual(result.candidate.original_generated_at, original.generated_at)
            self.assertEqual(result.candidate.input_fingerprint, initial.input_fingerprint)
        self.assertEqual(retained.candidate.feedback_text, new_text)
        self.assertEqual(mark_free.candidate.feedback_text, PROSE)
        self.assert_rejected(inappropriate, Code.ACTIONABLE_IMPROVEMENT_NOT_DETECTED)
        self.assert_rejected(overlong, Code.WORD_COUNT_OUT_OF_RANGE)
        self.assert_rejected(edit(request, original.model_copy(update={"feedback_text": new_text}), binding),
                             Code.TEMPLATE_ACTIVITY_MISMATCH)

    async def test_edited_template_contradictions_require_correction(self):
        request, trusted = vf.sample()
        initial = await service.FeedbackService().generate(request, **trusted)
        original = initial.draft
        binding = capture(request, original, trusted)
        block = original.feedback_text.split(" Practice activity:")[0]
        changes = (
            block.replace("2.5/10", "10/10"),
            block.replace("(0.5/3)", "(3/3)"),
            block.replace("(0/5)", "(5/5)"),
            block.replace("(0.5/3)", "(0.5/5)"),
            block.replace("No credit: Inheritance", "Full credit: Inheritance"),
            block.replace("Full credit: Objects and classes", "No credit: Objects and classes"),
            block.replace(" No credit: Inheritance (0/5).", ""),
            block.replace("2.5/10", "invalid"),
            " " + block,
        )
        with forbid_generation():
            for changed in changes:
                with self.subTest(text=changed):
                    self.assertNotEqual(changed, block)
                    result = edit(request, original, binding, text=changed + " " + ACTION)
                    self.assert_rejected(result, Code.UNVERIFIED_EDITED_GRADING_CLAIM)
                    self.assertEqual(result.validation.trusted_mark_summary.total_awarded, Decimal("2.5"))
            for claim in (" Your total is 10/10.", " C3: COVERED."):
                result = edit(request, original, binding, text=block + " " + ACTION + claim)
                self.assert_rejected(result, Code.UNVERIFIED_EDITED_GRADING_CLAIM)

    async def test_exact_template_block_accepts_rubric_numbers_blank_and_covered_actions(self):
        specs = fixtures._criteria_specs("mixed")
        specs[1]["description"] = "Encapsulation for 2 fields, e.g. x = 3 (version 1)"
        cases = (
            ("covered", {}, " Reinforcement activity:", "Apply the inheritance model to a new example using a parent class.", "10"),
            ("mixed", {"criteria_specs": specs}, " Practice activity:", ACTION, "2.5"),
            ("missing", vf.BLANK, " Starting activity:", "Write a short inheritance example as a starting point for the rubric.", "0"),
        )
        for scenario, options, separator, action, total in cases:
            with self.subTest(scenario=scenario):
                request, trusted = vf.sample(scenario, **options)
                initial = await service.FeedbackService().generate(request, **trusted)
                self.assertIs(initial.status, service.FeedbackServiceStatus.VALIDATED_CANDIDATE)
                original = initial.draft
                block, found, _ = original.feedback_text.partition(separator)
                self.assertTrue(found)
                binding = capture(request, original, trusted)
                with forbid_generation():
                    if options is vf.BLANK:
                        shorter = edit(request, original, binding, text=block + " " + action)
                        self.assert_rejected(shorter, Code.WORD_COUNT_OUT_OF_RANGE)
                        action += " Explain how a parent class shares behavior with a subclass."
                    text = block + " " + action
                    result = edit(request, original, binding, text=text)
                self.assert_accepted(result)
                self.assertEqual(result.candidate.feedback_text, text)
                self.assertEqual(result.validation.trusted_mark_summary.total_awarded, Decimal(total))
                if options is vf.BLANK:
                    self.assertIn("teacher-confirmed blank", block)
                    self.assertIn("0/10", block)

    async def test_actual_llm_and_validated_fallback_keep_distinct_original_provenance(self):
        request, trusted = vf.sample()
        for fake, status, source in (
            (llm_fixtures.FakeClient(), service.FeedbackServiceStatus.VALIDATED_CANDIDATE, GenerationSource.LLM_API),
            (llm_fixtures.FakeClient(llm_client.FeedbackLLMRequestError(503)),
             service.FeedbackServiceStatus.VALIDATED_FALLBACK, GenerationSource.TEMPLATE),
        ):
            with self.subTest(source=source):
                initial = await service.FeedbackService(mode="llm", llm_client=fake).generate(request, **trusted)
                self.assertIs(initial.status, status)
                self.assertEqual(initial.requested_mode, "llm")
                self.assertIs(initial.returned_source, source)
                self.assertEqual(len(fake.calls), 1)
                with forbid_generation():
                    edited = edit(request, initial.draft, capture(request, initial.draft, trusted))
                self.assert_accepted(edited)
                self.assertIs(edited.candidate.original_generation_source, source)
                self.assertEqual(edited.candidate.original_generated_at, initial.draft.generated_at)
                self.assertEqual(edited.candidate.input_fingerprint, initial.input_fingerprint)
                self.assertEqual(edited.validation.trusted_mark_summary.total_awarded, Decimal("2.5"))
                self.assertEqual(len(fake.calls), 1)

    async def test_explicit_total_and_criterion_marks_are_rejected_in_all_edit_paths(self):
        request, trusted = vf.sample()
        fake = llm_fixtures.FakeClient()
        llm_initial = await service.FeedbackService(mode="llm", llm_client=fake).generate(request, **trusted)
        template_initial = await service.FeedbackService().generate(request, **trusted)
        for initial, source in ((llm_initial, GenerationSource.LLM_API), (template_initial, GenerationSource.TEMPLATE)):
            self.assertIs(initial.status, service.FeedbackServiceStatus.VALIDATED_CANDIDATE)
            self.assertIs(initial.returned_source, source)
        # The exact template prefix may stay. The teacher's activity and
        # anything appended to it are still screened.
        block, separator, _ = template_initial.draft.feedback_text.partition(" Practice activity:")
        self.assertTrue(separator)
        cases = (
            ("LLM original", llm_initial.draft, PROSE),
            ("mark-free template rewrite", template_initial.draft, PROSE),
            ("retained template block", template_initial.draft, f"{block} {ACTION}"),
        )
        claims = (
            "The total is 10/10.",
            "C3: 5 marks.",
            "Inheritance: 5 marks.",
            "Total is 10/10.",
            "TOTAL = 10 / 10.",
            "The TOTAL\tIS 10 out of 10.",
            "Total equals 10 points.",
            "c3\t=\t5 Marks.",
            "INHERITANCE  :  5.0 points.",
            "Inheritance = 5 marks.",
        )
        academic = (
            " Write two examples. Compare version 1 and version 2. Explain why 2 + 2 equals 4."
            " Demonstrate the fraction 1/2 using a relevant example. Use Version: 2 as a label."
        )
        self.assertEqual(len(fake.calls), 1)
        with forbid_generation():
            for path, original, prose in cases:
                binding = capture(request, original, trusted)
                before = original.model_dump(mode="python")
                fingerprint = original.input_fingerprint
                with self.subTest(path=path, control="academic numbers and punctuation"):
                    control = edit(request, original, binding, text=prose + academic)
                    self.assert_accepted(control)
                    self.assertEqual(control.candidate.feedback_text, prose + academic)
                for claim in claims:
                    with self.subTest(path=path, claim=claim):
                        text = f"{prose} {claim}"
                        result = edit(request, original, binding, text=text)
                        self.assert_rejected(result, Code.UNVERIFIED_EDITED_GRADING_CLAIM)
                        self.assertEqual(
                            tuple(issue.code for issue in result.validation.issues),
                            (Code.UNVERIFIED_EDITED_GRADING_CLAIM,),
                        )
                        self.assertEqual(result.validation.word_count, len(text.split()))
                        self.assertTrue(40 <= result.validation.word_count <= 100)
                        marks = result.validation.trusted_mark_summary
                        self.assertEqual(marks.total_awarded, Decimal("2.5"))
                        inheritance = next(row for row in marks.criteria if row.criterion_id == "C3")
                        self.assertIs(inheritance.status, CriterionStatus.MISSING)
                        self.assertEqual(inheritance.awarded_marks, Decimal("0"))
                        self.assertEqual(result.validation.input_fingerprint, fingerprint)
                        self.assertEqual(original.input_fingerprint, fingerprint)
                        self.assertEqual(original.model_dump(mode="python"), before)
                        self.assertEqual(len(fake.calls), 1)
