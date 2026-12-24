"""Check evaluator inputs, marks, evidence, and the moderator's disclosure boundary."""

from decimal import Decimal
import re
import unicodedata

from app.schemas.approved_rubric import ApprovedRubricResponse
from app.schemas.evaluation import DisputePacket, EvaluationRun, Judgment, MarkIncrement, StartEvaluation


def rubric_question_id(answer_id: str) -> str:
    """OCR splits Q1 into q1a, q1b, ... while rubric approvals belong to q1."""
    part = re.fullmatch(r"(q[1-9][0-9]*)[a-z]", answer_id, re.IGNORECASE)
    return part[1].lower() if part else answer_id


def rubric_for_answer(answer_id: str, rubric: ApprovedRubricResponse) -> ApprovedRubricResponse:
    """Keep the approved snapshot intact and grade only the requested part."""
    if answer_id == rubric.questionId:
        return rubric
    if rubric_question_id(answer_id) != rubric.questionId:
        raise ValueError("The rubric belongs to a different question.")
    parts = [part for part in rubric.question.subquestions if part.id.lower() == answer_id.lower()]
    if len(parts) != 1:
        raise ValueError(f"Expected exactly one matching part for {answer_id} in the approved rubric.")
    part = parts[0]
    criteria = [item for item in rubric.question.criteria if item.subquestionId == part.id]
    if not criteria or sum(Decimal(str(item.maxMarks)) for item in criteria) != Decimal(str(part.maxMarks)):
        raise ValueError("The marking points do not match the subquestion maximum.")
    question = rubric.question.model_copy(update={
        "number": part.label, "prompt": part.prompt, "maxMarks": part.maxMarks,
        "modelAnswerText": part.originalAnswer, "subquestions": [part], "criteria": criteria,
    })
    return rubric.model_copy(update={"question": question})


def validate_inputs(request: StartEvaluation, rubric: ApprovedRubricResponse) -> None:
    answer = request.answer
    if answer.approval_status != "APPROVED" or answer.routing_status != "READY_FOR_AI":
        raise ValueError("An approved AnswerReady transcript routed to AI is required.")
    if (answer.assessment_id, rubric_question_id(answer.question_id), request.rubric_version) != (
        rubric.assessmentId, rubric.questionId, rubric.version,
    ):
        raise ValueError("The approved rubric does not match this answer and requested version.")

    spans = answer.evidence
    transcript = " ".join(answer.approved_text.split())
    if not transcript or not spans or not answer.pseudonymous_script_code.strip() or not answer.script_id.strip():
        raise ValueError("The approved answer needs a script reference, text and evidence spans.")
    if len({span.span_id for span in spans}) != len(spans):
        raise ValueError("The approved answer has duplicate evidence span IDs.")
    for span in spans:
        words = " ".join(span.text.split())
        if not span.span_id.strip() or not words or words not in transcript:
            raise ValueError("Each evidence span must refer to text in the approved transcript.")

    rubric = rubric_for_answer(answer.question_id, rubric)
    criteria = rubric.question.criteria
    if any(not item.id.strip() for item in criteria) or len({item.id for item in criteria}) != len(criteria):
        raise ValueError("The approved rubric needs unique criterion IDs.")
    if sum(Decimal(str(item.maxMarks)) for item in criteria) != Decimal(str(rubric.question.maxMarks)):
        raise ValueError("Criterion maxima must add up to the question maximum.")
    increment = Decimal(request.mark_increment)
    for item in criteria:
        allowed = {Decimal(str(mark)) for mark in item.allowedPartialCredits}
        maximum = Decimal(str(item.maxMarks))
        if not {Decimal(0), maximum} <= allowed or any(mark < 0 or mark > maximum or mark % increment for mark in allowed):
            raise ValueError("The approved rubric's marks must follow the configured increment and criterion bounds.")


def validate_judgment(
    judgment: Judgment, rubric: ApprovedRubricResponse, span_ids: set[str], increment: MarkIncrement,
) -> Judgment:
    by_id = {item.criterion_id: item for item in judgment.criteria}
    expected_ids = {item.id for item in rubric.question.criteria}
    if len(by_id) != len(judgment.criteria) or by_id.keys() != expected_ids:
        raise ValueError("Return each approved criterion exactly once.")
    ordered = []
    for criterion in rubric.question.criteria:
        item = by_id[criterion.id]
        allowed = {Decimal(str(mark)) for mark in criterion.allowedPartialCredits}
        if item.mark not in allowed or item.mark > Decimal(str(criterion.maxMarks)) or item.mark % Decimal(increment):
            raise ValueError("A criterion mark is outside the approved scores.")
        cited = set(item.evidence_span_ids)
        if len(cited) != len(item.evidence_span_ids) or not cited <= span_ids:
            raise ValueError("A criterion cites duplicate or unknown evidence spans.")
        if item.mark > 0 and not cited:
            raise ValueError("Awarded credit must cite transcript evidence.")
        if item.coverage == "UNCERTAIN" and not item.uncertainty_flags:
            raise ValueError("Uncertain coverage must include an uncertainty flag.")
        ordered.append(item)
    total = sum((item.mark for item in ordered), Decimal(0))
    if judgment.total != total:
        raise ValueError("The reported total does not match the criterion marks.")
    return Judgment(criteria=ordered, total=total)


_SCORE_LANGUAGE = re.compile(
    r"\d|[%¼½¾]|\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|"
    r"sixty|seventy|eighty|ninety|hundred|thousand|half|quarter|"
    r"marks?|scores?|points?|grades?|totals?|percent|credit|confidence|models?|"
    r"openai|anthropic|gemini|claude|qwen|deepseek|gpt)\b",
    re.IGNORECASE,
)


def validate_packets(run: EvaluationRun, a: DisputePacket, b: DisputePacket) -> None:
    """Validate typed packets from the server-side moderator before either model call."""
    validate_packet_contents(run, a, b)
    initial_b = {item.criterion_id: item for item in run.initial[1].judgment.criteria}
    contested = {
        item.criterion_id for item in run.initial[0].judgment.criteria
        if (item.mark, item.coverage) != (
            initial_b[item.criterion_id].mark, initial_b[item.criterion_id].coverage
        )
    }
    if any(item.criterion_id not in contested for item in a.criteria):
        raise ValueError("Both packets must address disputed criteria.")


def validate_packet_contents(run: EvaluationRun, a: DisputePacket, b: DisputePacket) -> None:
    """Check evidence and masking even for hypothetical development disputes."""
    if run.initial is None or run.initial[0].judgment is None or run.initial[1].judgment is None:
        raise ValueError("Both initial judgments must be committed and valid before revision.")
    initial_a = {item.criterion_id: item for item in run.initial[0].judgment.criteria}
    initial_b = {item.criterion_id: item for item in run.initial[1].judgment.criteria}
    packet_ids = [{item.criterion_id for item in packet.criteria} for packet in (a, b)]
    if packet_ids[0] != packet_ids[1] or not packet_ids[0] <= initial_a.keys() & initial_b.keys():
        raise ValueError("Both packets must address the same known criteria.")

    expected = (run.run_id, run.assessment_id, run.question_id, run.transcript_version, run.rubric_id, run.rubric_version)
    for packet, role, peer, attempts in (
        (a, "A", initial_b, run.initial[1].attempts),
        (b, "B", initial_a, run.initial[0].attempts),
    ):
        actual = (packet.run_id, packet.assessment_id, packet.question_id, packet.transcript_version,
                  packet.rubric_id, packet.rubric_version)
        if actual != expected or packet.recipient != role:
            raise ValueError("A dispute packet does not match its run or receiving evaluator.")
        if len({item.criterion_id for item in packet.criteria}) != len(packet.criteria):
            raise ValueError("A dispute packet has duplicate criteria.")
        for item in packet.criteria:
            if not set(item.peer_evidence_span_ids) <= set(peer[item.criterion_id].evidence_span_ids):
                raise ValueError("A dispute packet cites evidence the peer did not use for that criterion.")
            for prose in (item.peer_justification, item.verification_question):
                normalized = unicodedata.normalize("NFKC", prose)
                discloses_model = any(
                    re.search(r"(?<!\w)" + re.escape(attempt.model_id) + r"(?!\w)", normalized, re.IGNORECASE)
                    for attempt in attempts
                )
                if (
                    any(unicodedata.category(char) == "Cf" for char in normalized)
                    or _SCORE_LANGUAGE.search(normalized)
                    or discloses_model
                ):
                    raise ValueError("Dispute packet prose must contain qualitative evidence only.")
