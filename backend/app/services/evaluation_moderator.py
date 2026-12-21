"""Deterministic moderation decisions and evidence packet construction."""

from decimal import Decimal

from app.schemas.approved_rubric import ApprovedRubricResponse
from app.schemas.evaluation import (
    DisputePacket, EvaluationRun, ModerationEvidence, ModerationPolicy, ModerationResult,
)
from app.services.evaluation_validation import validate_judgment, validate_packets


def policy_for(run: EvaluationRun) -> ModerationPolicy:
    return run.moderation.policy if run.moderation else ModerationPolicy()


def detect_disputes(
    run: EvaluationRun, rubric: ApprovedRubricResponse, span_ids: set[str],
) -> tuple[list[str], list[str]]:
    """Return disputed criterion IDs and explicit reason codes."""
    if run.initial is None or run.initial[0].judgment is None or run.initial[1].judgment is None:
        return [], ["MISSING_PEER"]
    a = run.initial[0].judgment
    b = run.initial[1].judgment
    try:
        validate_judgment(a, rubric, span_ids, run.mark_increment)
        validate_judgment(b, rubric, span_ids, run.mark_increment)
    except ValueError:
        return [], ["INVALID_CITATION"]

    by_a = {item.criterion_id: item for item in a.criteria}
    by_b = {item.criterion_id: item for item in b.criteria}
    disputed = []
    reasons = set()
    for criterion_id in by_a:
        left, right = by_a[criterion_id], by_b[criterion_id]
        if left.mark != right.mark:
            disputed.append(criterion_id)
            reasons.add("CRITERION_DISAGREEMENT")
        if left.coverage != right.coverage:
            disputed.append(criterion_id)
            reasons.add("UNCERTAINTY" if "UNCERTAIN" in (left.coverage, right.coverage) else "CRITERION_DISAGREEMENT")
        if set(left.evidence_span_ids) != set(right.evidence_span_ids):
            disputed.append(criterion_id)
            reasons.add("INVALID_CITATION")
        if left.uncertainty_flags or right.uncertainty_flags:
            reasons.add("UNCERTAINTY")

    disputed = list(dict.fromkeys(disputed))
    if not disputed:
        return [], sorted(reasons)
    threshold = Decimal(str(rubric.question.maxMarks)) * policy_for(run).dispute_threshold_percent / Decimal(100)
    if abs(a.total - b.total) > threshold:
        reasons.add("TOTAL_DISAGREEMENT")
    return disputed, sorted(reasons)


def build_packets(run: EvaluationRun) -> tuple[DisputePacket, DisputePacket]:
    """Build two recipient-specific, score-masked evidence packets."""
    if run.initial is None or run.initial[0].judgment is None or run.initial[1].judgment is None:
        raise ValueError("Both initial judgments are required.")
    left = {item.criterion_id: item for item in run.initial[0].judgment.criteria}
    right = {item.criterion_id: item for item in run.initial[1].judgment.criteria}
    disputed = [
        criterion_id for criterion_id, item in left.items()
        if (item.mark, item.coverage) != (
            right[criterion_id].mark, right[criterion_id].coverage
        )
    ]
    if not disputed:
        raise ValueError("No contested criteria are available.")

    common = {
        "run_id": run.run_id, "assessment_id": run.assessment_id, "question_id": run.question_id,
        "transcript_version": run.transcript_version, "rubric_id": run.rubric_id,
        "rubric_version": run.rubric_version,
    }
    packets = []
    for recipient, peer in (("A", run.initial[1].judgment), ("B", run.initial[0].judgment)):
        peer_by_id = {item.criterion_id: item for item in peer.criteria}
        criteria = []
        for criterion_id in disputed:
            item = peer_by_id[criterion_id]
            criteria.append({
                "criterion_id": criterion_id,
                "peer_evidence_span_ids": item.evidence_span_ids,
                "peer_justification": "The peer cited the supplied evidence for this criterion.",
                "verification_question": "Does the approved transcript support the cited evidence?",
            })
        packets.append(DisputePacket(**common, recipient=recipient, criteria=criteria))
    validate_packets(run, packets[0], packets[1])
    return packets[0], packets[1]


def route_moderation(
    run: EvaluationRun, policy: ModerationPolicy, disputed: list[str], reasons: list[str],
) -> ModerationResult:
    """Apply deterministic routing without choosing or averaging a score."""
    span_ids = set()
    if run.initial:
        for judgment in (run.initial[0].judgment, run.initial[1].judgment):
            if judgment:
                for item in judgment.criteria:
                    if item.criterion_id in disputed:
                        span_ids.update(item.evidence_span_ids)
    evidence = ModerationEvidence(criterion_ids=disputed, evidence_span_ids=sorted(span_ids))
    if "UNCERTAINTY" in reasons or "INVALID_CITATION" in reasons:
        return ModerationResult(status="REFERRED", reason_codes=reasons, evidence=evidence,
                                review_target="REVIEW_QUEUE")
    if (
        "MISSING_PEER" in reasons or "PROCESSING_FAILURE" in reasons
        or "RETRY_EXHAUSTED" in reasons or "PACKET_VALIDATION_FAILED" in reasons
    ):
        return ModerationResult(status="REFERRED", reason_codes=reasons, evidence=evidence,
                                review_target="REVIEW_QUEUE")
    if disputed:
        if "TOTAL_DISAGREEMENT" in reasons:
            return ModerationResult(status="REFERRED", reason_codes=reasons, evidence=evidence,
                                    review_target="REVIEW_QUEUE")
        if run.revision is None or any(item.judgment is None for item in run.revision):
            return ModerationResult(status="REFERRED", reason_codes=["MISSING_PEER"], evidence=evidence,
                                    review_target="REVIEW_QUEUE")
        left, right = run.revision[0].judgment, run.revision[1].judgment
        if left is None or right is None:
            return ModerationResult(status="REFERRED", reason_codes=["MISSING_PEER"], evidence=evidence,
                                    review_target="REVIEW_QUEUE")
        left_by_id = {item.criterion_id: item for item in left.criteria}
        right_by_id = {item.criterion_id: item for item in right.criteria}
        if any(left_by_id[cid].mark != right_by_id[cid].mark for cid in left_by_id):
            return ModerationResult(status="REFERRED", reason_codes=["PERSISTENT_DISAGREEMENT"],
                                    evidence=evidence, review_target="REVIEW_QUEUE")
        if any(
            left_by_id[cid].coverage != right_by_id[cid].coverage
            or set(left_by_id[cid].evidence_span_ids) != set(right_by_id[cid].evidence_span_ids)
            for cid in left_by_id
        ):
            return ModerationResult(status="REFERRED", reason_codes=["PERSISTENT_DISAGREEMENT"],
                                    evidence=evidence, review_target="REVIEW_QUEUE")
        shared_total = sum((item.mark for item in left.criteria), Decimal(0))
        if left.total != shared_total or right.total != shared_total or left.total != right.total:
            return ModerationResult(status="REFERRED", reason_codes=["PERSISTENT_DISAGREEMENT"],
                                    evidence=evidence, review_target="REVIEW_QUEUE")
        if any(
            item.coverage == "UNCERTAIN" or item.uncertainty_flags
            for judgment in (left, right) for item in judgment.criteria
        ):
            return ModerationResult(status="REFERRED", reason_codes=["UNCERTAINTY"],
                                    evidence=evidence, review_target="REVIEW_QUEUE")

    if not policy.automatic_acceptance:
        return ModerationResult(status="REFERRED", reason_codes=["AUTOMATIC_ACCEPTANCE_DISABLED"],
                                evidence=evidence, review_target="REVIEW_QUEUE")
    sample_value = Decimal(int(run.run_id.hex, 16) % 10000)
    if policy.audit_sampling_rate * Decimal(10000) > sample_value:
        return ModerationResult(status="RELEASE_HELD", reason_codes=["AUDIT_SAMPLE"],
                                evidence=evidence, review_target="REVIEW_QUEUE", audit_sampled=True)
    if policy.release_control == "HOLD":
        return ModerationResult(status="RELEASE_HELD", reason_codes=["RELEASE_CONTROL"],
                                evidence=evidence, review_target="REVIEW_QUEUE")
    return ModerationResult(status="PROVISIONALLY_ACCEPTED", reason_codes=["AGREEMENT"],
                            evidence=evidence)
