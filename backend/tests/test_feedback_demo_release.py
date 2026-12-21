"""Controlled Q1 release checks using the installed generation and edit routes."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime
from decimal import Decimal, localcontext
import unittest

from app.schemas.feedback import compute_feedback_input_fingerprint
from app.services.feedback.demo_release import (
    DemoFeedbackRevision,
    DemoReleaseAuthority,
    DemoReleaseRejected,
    DemoReleaseScope,
    SyntheticQ1Release,
)
from test_feedback_original_route_integration import ObservedOriginals, RouteHarness, changed_warning
from test_feedback_synthetic_registry import alternate_body


class DemoLedger:
    """Offline result boundary with a duplicate check against all existing versions."""

    def __init__(self):
        self.records = {}
        self.attempts = 0

    def save(self, result):
        self.attempts += 1
        scope = result.scope
        key = (scope.assessment_id, scope.student_id, scope.question_id)
        if key in self.records:
            return False
        self.records[key] = result
        return True


def generated_revision(body):
    draft = body["draft"]
    return DemoFeedbackRevision(
        body["input_fingerprint"], body["original_content_fingerprint"], draft["feedback_text"],
        tuple(draft["criterion_ids"]), tuple(draft["evidence_span_ids"]),
    )


class ReleaseHarness:
    @classmethod
    async def create(cls, mode="template"):
        self = cls()
        self.routes = await RouteHarness.prepared(mode)
        generated = await self.routes.post()
        assert generated.status_code == 200, generated.text
        self.generated = generated.json()
        prepared = await self.routes.prepare()
        self.scope = DemoReleaseScope(
            prepared.request.assessment_id, "isolated-student-a", prepared.request.question_id, prepared.request.answer_id,
        )
        self.authority = DemoReleaseAuthority(self.scope, "controlled-session-a", prepared, self.routes.transcript)
        self.ledger = DemoLedger()
        self.release = SyntheticQ1Release(
            self.resolve, ObservedOriginals(self.routes, self.routes.primary), self.ledger.save, self.routes.clock,
        )
        self.revision = generated_revision(self.generated)
        self.release.select(self.scope, self.revision)
        return self

    async def resolve(self, scope):
        return self.authority

    async def checked_edit(self):
        data = self.routes.edit_body(self.generated)
        data["edited_text"] += " Compare the example with the approved marking criteria."
        response = await self.routes.edit(data)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "checks_passed", body
        item = body["candidate"]
        return DemoFeedbackRevision(
            item["input_fingerprint"], item["original_content_fingerprint"], item["feedback_text"],
            tuple(item["criterion_ids"]), tuple(item["evidence_span_ids"]), item["edited_content_fingerprint"],
        )


class DemoReleaseTests(unittest.IsolatedAsyncioTestCase):
    async def release_mode(self, mode, source):
        demo = await ReleaseHarness.create(mode)
        opens = demo.routes.service_opens
        calls = len(demo.routes.provider.calls) if demo.routes.provider is not None else 0
        await demo.release.approve()
        self.assertEqual(demo.ledger.attempts, 0)
        result = await demo.release.release()
        payload = result.student_result()
        self.assertEqual(payload["feedbackText"], demo.generated["draft"]["feedback_text"])
        self.assertEqual(payload["feedbackRelease"]["generationSource"], source)
        self.assertEqual(payload["feedbackRelease"]["answerId"], demo.scope.answer_id)
        self.assertEqual(payload["feedbackRelease"]["assessmentId"], demo.scope.assessment_id)
        self.assertEqual(payload["feedbackRelease"]["studentId"], demo.scope.student_id)
        self.assertEqual(payload["transcriptVersion"], demo.authority.transcript.transcript_version)
        self.assertEqual(payload["approvedTranscript"], demo.authority.transcript.text)
        self.assertEqual(payload["awardedMarks"], 2.5)
        self.assertEqual([c["awarded"] for c in payload["criteria"]], [2, 0.5, 0])
        self.assertEqual(demo.routes.service_opens, opens)
        self.assertEqual(demo.routes.state.writes, 1)
        self.assertEqual(len(demo.routes.provider.calls) if demo.routes.provider is not None else 0, calls)
        return demo, result

    async def test_p7_01_template_uses_exact_approved_feedback(self):
        await self.release_mode("template", "template")

    async def test_p7_02_fake_llm_preserves_approved_feedback_and_marks(self):
        await self.release_mode("llm", "llm_api")

    async def test_p7_03_fallback_preserves_actual_template_provenance(self):
        demo, _ = await self.release_mode("fallback", "template")
        self.assertEqual(demo.generated["status"], "validated_fallback")
        self.assertEqual(demo.generated["requested_mode"], "llm")

    async def test_p7_04_checked_draft_does_not_grant_approval(self):
        demo = await ReleaseHarness.create()
        with self.assertRaisesRegex(DemoReleaseRejected, "Explicit current"):
            await demo.release.release()
        self.assertEqual(demo.ledger.attempts, 0)

    async def test_p7_05_unvalidated_prose_or_unknown_candidate_cannot_be_approved(self):
        for changes in ({"feedback_text": "An unchecked teacher note."},
                        {"original_content_fingerprint": "0" * 64}):
            with self.subTest(changes=changes):
                demo = await ReleaseHarness.create()
                demo.release.select(demo.scope, replace(demo.revision, **changes))
                with self.assertRaises(DemoReleaseRejected):
                    await demo.release.approve()
                self.assertEqual(demo.ledger.attempts, 0)

    async def test_p7_06_edit_and_revert_do_not_restore_old_approval(self):
        demo = await ReleaseHarness.create()
        await demo.release.approve()
        demo.release.select(demo.scope, replace(demo.revision, feedback_text="Changed"))
        demo.release.select(demo.scope, demo.revision)
        with self.assertRaisesRegex(DemoReleaseRejected, "Explicit current"):
            await demo.release.release()
        self.assertEqual(demo.ledger.attempts, 0)
        await demo.release.approve()
        with self.assertRaisesRegex(DemoReleaseRejected, "immutable feedback references"):
            demo.release.select(demo.scope, replace(demo.revision, criterion_ids=["C1"]))
        demo.release.select(demo.scope, demo.revision)
        with self.assertRaisesRegex(DemoReleaseRejected, "Explicit current"):
            await demo.release.release()
        self.assertEqual(demo.ledger.attempts, 0)

    async def test_p7_07_edited_route_candidate_still_needs_explicit_approval(self):
        demo = await ReleaseHarness.create()
        await demo.release.approve()
        edited = await demo.checked_edit()
        demo.release.select(demo.scope, edited)
        with self.assertRaisesRegex(DemoReleaseRejected, "Explicit current"):
            await demo.release.release()
        await demo.release.approve()
        result = (await demo.release.release()).student_result()
        self.assertEqual(result["feedbackText"], edited.feedback_text)
        self.assertEqual(result["feedbackRelease"]["editedContentFingerprint"], edited.edited_content_fingerprint)
        self.assertEqual(result["feedbackRelease"]["originalContentFingerprint"], demo.revision.original_content_fingerprint)
        self.assertEqual(demo.routes.service_opens, 1)
        self.assertEqual(demo.routes.state.writes, 1)

    async def deny_after_approval(self, demo):
        with self.assertRaises(DemoReleaseRejected):
            await demo.release.release()
        self.assertEqual(demo.ledger.attempts, 0)
        self.assertEqual(demo.ledger.records, {})

    async def test_p7_08_changed_selected_award_invalidates_approval(self):
        demo = await ReleaseHarness.create()
        await demo.release.approve()
        p = demo.authority.prepared
        changed = p.request.model_copy(deep=True)
        changed.criteria[1].awarded_marks = Decimal("2")
        demo.authority = replace(demo.authority, prepared=replace(
            p, request=changed, input_fingerprint=compute_feedback_input_fingerprint(changed),
        ))
        await self.deny_after_approval(demo)

    async def test_p7_09_independently_changed_same_total_is_not_the_same_snapshot(self):
        demo = await ReleaseHarness.create()
        await demo.release.approve()
        demo.routes.replace_decisions()
        current = await demo.routes.prepare(body=alternate_body(demo.routes.body))
        old = demo.authority.prepared
        self.assertEqual(current.request.total_awarded_marks, old.request.total_awarded_marks)
        self.assertNotEqual(current.input_fingerprint, old.input_fingerprint)
        self.assertNotEqual(current.request.criteria, old.request.criteria)
        demo.authority = replace(demo.authority, prepared=current)
        await self.deny_after_approval(demo)

    async def test_p7_10_changed_approved_rubric_version_invalidates_approval(self):
        demo = await ReleaseHarness.create()
        await demo.release.approve()
        prepared = demo.authority.prepared
        rubric = prepared.expected_approved_rubric.model_copy(update={"version": 2})
        demo.authority = replace(demo.authority, prepared=replace(prepared, expected_approved_rubric=rubric))
        await self.deny_after_approval(demo)

    async def test_p7_11_changed_approved_transcript_version_invalidates_approval(self):
        demo = await ReleaseHarness.create()
        await demo.release.approve()
        transcript = demo.authority.transcript.model_copy(update={"transcript_version": 3})
        demo.authority = replace(demo.authority, transcript=transcript)
        await self.deny_after_approval(demo)

    async def test_p7_12_changed_evidence_or_answer_invalidates_approval(self):
        for field, value in (("evidence_spans", ()), ("answer_id", "different-answer")):
            with self.subTest(field=field):
                demo = await ReleaseHarness.create()
                await demo.release.approve()
                current = demo.authority.transcript.model_copy(update={field: value})
                demo.authority = replace(demo.authority, transcript=current)
                await self.deny_after_approval(demo)

    async def test_p7_13_authority_cannot_substitute_student_or_assessment(self):
        for field in ("student_id", "assessment_id"):
            with self.subTest(field=field):
                demo = await ReleaseHarness.create()
                await demo.release.approve()
                demo.authority = replace(demo.authority, scope=replace(demo.scope, **{field: "other"}))
                await self.deny_after_approval(demo)

    async def test_p7_14_new_session_or_teacher_cannot_inherit_approval(self):
        for field in ("effective_session", "teacher"):
            with self.subTest(field=field):
                demo = await ReleaseHarness.create()
                await demo.release.approve()
                if field == "effective_session":
                    demo.authority = replace(demo.authority, effective_session="controlled-session-b")
                else:
                    p = demo.authority.prepared
                    actor = replace(p.access_context, principal_id="another-teacher", assessment_owner_id="another-teacher")
                    demo.authority = replace(demo.authority, prepared=replace(p, access_context=actor))
                await self.deny_after_approval(demo)

    async def test_p7_15_duplicate_guard_preserves_original_result(self):
        demo = await ReleaseHarness.create()
        await demo.release.approve()
        result = await demo.release.release()
        with self.assertRaisesRegex(DemoReleaseRejected, "duplicate"):
            await demo.release.release()
        self.assertEqual(list(demo.ledger.records.values()), [result])
        self.assertEqual(demo.ledger.attempts, 2)

    async def test_p7_16_invalid_partial_award_cannot_prepare_or_release(self):
        demo = await ReleaseHarness.create()
        await demo.release.approve()
        body = dict(demo.routes.body, criteria=[
            dict(row, awarded_marks="0.75") if row["criterion_id"] == "C2" else row
            for row in demo.routes.body["criteria"]
        ])

        async def resolve_invalid(scope):
            prepared = await demo.routes.prepare(body=body)
            return replace(demo.authority, prepared=prepared)

        release = SyntheticQ1Release(
            resolve_invalid, ObservedOriginals(demo.routes, demo.routes.primary), demo.ledger.save, demo.routes.clock,
        )
        release.select(demo.scope, demo.revision)
        with self.assertRaisesRegex(DemoReleaseRejected, "authority is unavailable"):
            await release.approve()
        with self.assertRaisesRegex(DemoReleaseRejected, "Explicit current"):
            await release.release()
        self.assertEqual(demo.ledger.attempts, 0)

    async def test_p7_17_fractional_marks_stay_exact_under_low_decimal_precision(self):
        demo = await ReleaseHarness.create()
        with localcontext() as context:
            context.prec = 1
            await demo.release.approve()
            result = await demo.release.release()
        self.assertEqual(result.marks.total_awarded, Decimal("2.5"))
        self.assertEqual(result.marks.criteria[1].awarded_marks, Decimal("0.5"))
        self.assertEqual(result.student_result()["feedbackRelease"]["awardedMarksExact"], "2.5")

    async def test_p7_18_missing_or_different_transcript_fails_closed(self):
        for variant in (None, "changed"):
            with self.subTest(variant=variant):
                demo = await ReleaseHarness.create()
                await demo.release.approve()
                transcript = None if variant is None else demo.authority.transcript.model_copy(update={"text": variant})
                demo.authority = replace(demo.authority, transcript=transcript)
                await self.deny_after_approval(demo)

    async def test_p7_19_released_demo_result_has_immutable_marks_and_detached_views(self):
        demo, result = await self.release_mode("template", "template")
        public = result.student_result()
        public["criteria"][1]["awarded"] = 3
        public["awardedMarks"] = 5
        with self.assertRaises(FrozenInstanceError):
            result.marks.criteria[1].awarded_marks = Decimal("3")
        self.assertEqual(result.student_result()["awardedMarks"], 2.5)
        self.assertEqual(result.student_result()["criteria"][1]["awarded"], 0.5)
        self.assertEqual(list(demo.ledger.records.values()), [result])

    async def test_p7_23_non_q1_or_non_demo_assessment_fails_closed(self):
        for field, value in (("question_id", "q2"), ("assessment_id", "other-assessment")):
            with self.subTest(field=field):
                demo = await ReleaseHarness.create()
                scope = replace(demo.scope, **{field: value})
                demo.release.select(scope, demo.revision)
                with self.assertRaisesRegex(DemoReleaseRejected, "Only the controlled Q1"):
                    await demo.release.approve()
                self.assertEqual(demo.ledger.attempts, 0)

    async def test_p7_25_release_reuses_original_and_does_not_call_provider_again(self):
        demo, _ = await self.release_mode("llm", "llm_api")
        self.assertEqual(demo.routes.service_opens, 1)
        self.assertEqual(len(demo.routes.provider.calls), 1)
        self.assertGreaterEqual(len(demo.routes.original_reads), 5)

    async def test_p7_26_failed_final_original_check_leaves_existing_records_intact(self):
        demo = await ReleaseHarness.create()
        await demo.release.approve()
        demo.ledger.records[("legacy-assessment", "legacy-student", "q1")] = {"awardedMarks": 7}
        before = dict(demo.ledger.records)
        demo.routes.reader_transforms[len(demo.routes.original_reads) + 2] = changed_warning
        with self.assertRaisesRegex(DemoReleaseRejected, "changed during"):
            await demo.release.release()
        self.assertEqual(demo.ledger.records, before)
        self.assertEqual(demo.ledger.attempts, 0)
        with self.assertRaisesRegex(DemoReleaseRejected, "Explicit current"):
            await demo.release.release()

    async def test_p7_27_expired_withdrawn_and_corrupted_candidates_fail_closed(self):
        for fault in ("expiry", "withdrawal", "malformed"):
            with self.subTest(fault=fault):
                demo = await ReleaseHarness.create()
                await demo.release.approve()
                key, row = next(iter(demo.routes.state.records.items()))
                if fault == "expiry":
                    demo.routes.clock.value = row.expires_at
                elif fault == "withdrawal":
                    demo.routes.original_policy.withdrawn.add(key)
                else:
                    demo.routes.state.records[key] = replace(row, draft_json="invalid JSON")
                await self.deny_after_approval(demo)
