from datetime import datetime
from decimal import Decimal
import unittest
from uuid import uuid4

from app.schemas.approved_rubric import ApprovedRubricResponse
from app.schemas.evaluation import (
    CriterionJudgment, EvaluationRun, EvaluatorOutcome, Judgment, ModerationPolicy,
    ModerationStatus, ModelAttempt,
)
from app.schemas.module2 import DraftQuestion
from app.services.evaluation_moderator import build_packets, detect_disputes, route_moderation
from test_rubric_draft import draft


def outcome(role: str, judgment: Judgment) -> EvaluatorOutcome:
    return EvaluatorOutcome(
        role=role,
        prompt_version="test",
        generation_settings={},
        attempts=[ModelAttempt(model_id="test-model", input_tokens=1, output_tokens=1)],
        judgment=judgment,
    )


def criterion(criterion_id: str, mark: Decimal, *, uncertain=False) -> CriterionJudgment:
    return CriterionJudgment(
        criterion_id=criterion_id,
        mark=mark,
        coverage="UNCERTAIN" if uncertain else ("COVERED" if mark > 0 else "MISSING"),
        evidence_span_ids=["L1-S1"] if mark > 0 else [],
        justification="Evidence supports this criterion.",
        uncertainty_flags=["Needs a human check"] if uncertain else [],
    )


def judgment(*criteria: CriterionJudgment) -> Judgment:
    return Judgment(criteria=list(criteria), total=sum((item.mark for item in criteria), Decimal(0)))


def rubric_for(*criteria):
    base = DraftQuestion.model_validate(draft()["questions"][0])
    max_marks = sum(Decimal(str(item.maxMarks)) for item in criteria)
    question = base.model_copy(update={
        "maxMarks": float(max_marks),
        "criteria": list(criteria),
    })
    return ApprovedRubricResponse(
        rubricId="rubric-1", assessmentId="assessment-1", questionId="q1", version=1,
        approvedAt="2026-10-01T00:00:00Z", approvedBy="teacher-one", question=question,
    )


def run_for(rubric: ApprovedRubricResponse, left: Judgment, right: Judgment) -> EvaluationRun:
    return EvaluationRun(
        run_id=uuid4(), assessment_id="assessment-1", question_id="q1",
        pseudonymous_script_code="script-1", transcript_version=1,
        rubric_id=rubric.rubricId, rubric_version=1, mark_increment="1",
        created_at=datetime(2026, 10, 1), status="COMPLETED", failure_reason=None,
        initial=(outcome("A", left), outcome("B", right)),
        revision_started=False, revision=None,
        moderation=ModerationStatus(state="PENDING", policy=ModerationPolicy()),
    )


class ModeratorTests(unittest.TestCase):
    def test_exactly_twenty_percent_is_eligible_for_repair(self):
        base = DraftQuestion.model_validate(draft()["questions"][0]).criteria[0]
        item = base.model_copy(update={"maxMarks": 10, "allowedPartialCredits": [0, 8, 10]})
        rubric = rubric_for(item)
        run = run_for(rubric, judgment(criterion(item.id, Decimal(10))),
                       judgment(criterion(item.id, Decimal(8))))
        disputed, reasons = detect_disputes(run, rubric, {"L1-S1"})
        self.assertEqual(disputed, [item.id])
        self.assertNotIn("TOTAL_DISAGREEMENT", reasons)

    def test_strictly_above_twenty_percent_is_direct_referral(self):
        base = DraftQuestion.model_validate(draft()["questions"][0]).criteria[0]
        item = base.model_copy(update={"maxMarks": 10, "allowedPartialCredits": [0, 7, 10]})
        rubric = rubric_for(item)
        run = run_for(rubric, judgment(criterion(item.id, Decimal(10))),
                       judgment(criterion(item.id, Decimal(7))))
        _, reasons = detect_disputes(run, rubric, {"L1-S1"})
        self.assertIn("TOTAL_DISAGREEMENT", reasons)

    def test_equal_total_with_different_vectors_is_disputed(self):
        base = DraftQuestion.model_validate(draft()["questions"][0]).criteria[0]
        first = base.model_copy(update={"id": "c1", "maxMarks": 10, "allowedPartialCredits": [0, 10]})
        second = base.model_copy(update={"id": "c2", "maxMarks": 10, "allowedPartialCredits": [0, 10]})
        rubric = rubric_for(first, second)
        run = run_for(
            rubric,
            judgment(criterion("c1", Decimal(10)), criterion("c2", Decimal(0))),
            judgment(criterion("c1", Decimal(0)), criterion("c2", Decimal(10))),
        )
        disputed, reasons = detect_disputes(run, rubric, {"L1-S1"})
        self.assertEqual(disputed, ["c1", "c2"])
        self.assertNotIn("TOTAL_DISAGREEMENT", reasons)

    def test_uncertainty_routes_to_review(self):
        base = DraftQuestion.model_validate(draft()["questions"][0]).criteria[0]
        item = base.model_copy(update={"maxMarks": 10, "allowedPartialCredits": [0, 10]})
        rubric = rubric_for(item)
        run = run_for(
            rubric,
            judgment(criterion(item.id, Decimal(10), uncertain=True)),
            judgment(criterion(item.id, Decimal(10), uncertain=True)),
        )
        disputed, reasons = detect_disputes(run, rubric, {"L1-S1"})
        result = route_moderation(run, ModerationPolicy(), disputed, reasons)
        self.assertEqual(result.status, "REFERRED")
        self.assertIn("UNCERTAINTY", result.reason_codes)

    def test_matching_revision_is_provisionally_accepted(self):
        base = DraftQuestion.model_validate(draft()["questions"][0]).criteria[0]
        item = base.model_copy(update={"maxMarks": 10, "allowedPartialCredits": [0, 8, 9, 10]})
        rubric = rubric_for(item)
        run = run_for(rubric, judgment(criterion(item.id, Decimal(10))),
                       judgment(criterion(item.id, Decimal(8))))
        disputed, reasons = detect_disputes(run, rubric, {"L1-S1"})
        shared = judgment(criterion(item.id, Decimal(9)))
        run = run.model_copy(update={
            "revision": (outcome("A", shared), outcome("B", shared)),
            "revision_started": True,
        })
        result = route_moderation(run, ModerationPolicy(), disputed, reasons)
        self.assertEqual(result.status, "PROVISIONALLY_ACCEPTED")

    def test_teacher_can_disable_automatic_acceptance(self):
        base = DraftQuestion.model_validate(draft()["questions"][0]).criteria[0]
        item = base.model_copy(update={"maxMarks": 10, "allowedPartialCredits": [0, 10]})
        rubric = rubric_for(item)
        run = run_for(rubric, judgment(criterion(item.id, Decimal(10))),
                       judgment(criterion(item.id, Decimal(10))))
        result = route_moderation(run, ModerationPolicy(automatic_acceptance=False), [], [])
        self.assertEqual(result.status, "REFERRED")
        self.assertIn("AUTOMATIC_ACCEPTANCE_DISABLED", result.reason_codes)

    def test_audit_sampling_holds_provisional_acceptance(self):
        base = DraftQuestion.model_validate(draft()["questions"][0]).criteria[0]
        item = base.model_copy(update={"maxMarks": 10, "allowedPartialCredits": [0, 10]})
        rubric = rubric_for(item)
        run = run_for(rubric, judgment(criterion(item.id, Decimal(10))),
                       judgment(criterion(item.id, Decimal(10))))
        policy = ModerationPolicy(audit_sampling_rate=Decimal("1"))
        result = route_moderation(run, policy, [], [])
        self.assertEqual(result.status, "RELEASE_HELD")
        self.assertTrue(result.audit_sampled)

    def test_packets_are_recipient_specific(self):
        base = DraftQuestion.model_validate(draft()["questions"][0]).criteria[0]
        item = base.model_copy(update={"maxMarks": 10, "allowedPartialCredits": [0, 10]})
        rubric = rubric_for(item)
        run = run_for(rubric, judgment(criterion(item.id, Decimal(10))),
                       judgment(criterion(item.id, Decimal(0))))
        packet_a, packet_b = build_packets(run)
        self.assertEqual(packet_a.recipient, "A")
        self.assertEqual(packet_b.recipient, "B")
        self.assertEqual(packet_a.criteria[0].peer_evidence_span_ids, [])
        self.assertEqual(packet_b.criteria[0].peer_evidence_span_ids, ["L1-S1"])


if __name__ == "__main__":
    unittest.main()
