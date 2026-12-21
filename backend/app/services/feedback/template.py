"""Deterministic Module 4 template strategy for synthetic feedback drafts."""

from datetime import datetime, timezone
from decimal import Decimal

from app.schemas.feedback import (
    AnswerEvidenceStatus,
    CriterionStatus,
    FeedbackDraft,
    FeedbackDraftStatus,
    FeedbackRequest,
    GenerationSource,
    InputProvenance,
    _validated_feedback_request_snapshot,
    compute_feedback_input_fingerprint,
)
from app.services.feedback.base import FeedbackGenerator


_MAX_MARK_TEXT_LENGTH = 32
_MAX_SUM_COEFFICIENT = 10 ** (_MAX_MARK_TEXT_LENGTH * 2)
_SYNTHETIC_WARNING = (
    "Synthetic/demo-only implementation; trusted caller eligibility is required, "
    "and this draft is not approved or releasable."
)
_MARK_REVIEW_WARNING = (
    "Teacher review is required because a mark cannot be safely displayed "
    "without changing its value."
)
_LENGTH_REVIEW_WARNING = (
    "Teacher review is required because complete feedback does not fit "
    "the supported 40-100-word range."
)


def _format_mark(value: Decimal) -> str | None:
    """Render a finite Decimal exactly without unbounded exponent expansion."""
    if not isinstance(value, Decimal) or not value.is_finite():
        return None
    if value.is_zero():
        return "0"

    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):
        return None

    first_digit = 0
    while first_digit < len(digits) and digits[first_digit] == 0:
        first_digit += 1
    last_digit = len(digits)
    while last_digit > first_digit and digits[last_digit - 1] == 0:
        last_digit -= 1
        exponent += 1

    if first_digit == last_digit:
        return "0"

    coefficient_length = last_digit - first_digit
    sign_prefix = "-" if sign else ""
    if exponent >= 0:
        rendered_length = len(sign_prefix) + coefficient_length + exponent
        if rendered_length > _MAX_MARK_TEXT_LENGTH:
            return None
        coefficient = "".join(str(digit) for digit in digits[first_digit:last_digit])
        rendered = coefficient + ("0" * exponent)
    else:
        decimal_position = coefficient_length + exponent
        if decimal_position > 0:
            rendered_length = len(sign_prefix) + coefficient_length + 1
            if rendered_length > _MAX_MARK_TEXT_LENGTH:
                return None
            coefficient = "".join(
                str(digit) for digit in digits[first_digit:last_digit]
            )
            rendered = (
                coefficient[:decimal_position]
                + "."
                + coefficient[decimal_position:]
            )
        else:
            zero_count = -decimal_position
            rendered_length = (
                len(sign_prefix) + 2 + zero_count + coefficient_length
            )
            if rendered_length > _MAX_MARK_TEXT_LENGTH:
                return None
            coefficient = "".join(
                str(digit) for digit in digits[first_digit:last_digit]
            )
            rendered = "0." + ("0" * zero_count) + coefficient

    if len(sign_prefix) + len(rendered) > _MAX_MARK_TEXT_LENGTH:
        return None
    return sign_prefix + rendered


def _sum_formatted_marks(values: list[str]) -> Decimal | None:
    """Sum bounded normalized mark strings exactly, without Decimal context rounding."""
    terms: list[tuple[int, int]] = []
    for rendered in values:
        value = Decimal(rendered)
        if not value.is_finite():
            return None
        if value.is_zero():
            continue

        sign, digits, exponent = value.as_tuple()
        if sign or not isinstance(exponent, int):
            return None
        terms.append((int("".join(str(digit) for digit in digits)), exponent))

    if not terms:
        return Decimal("0")

    common_exponent = min(exponent for _, exponent in terms)
    coefficient = 0
    for term, exponent in terms:
        coefficient += term * (10 ** (exponent - common_exponent))
        if coefficient >= _MAX_SUM_COEFFICIENT:
            return None

    coefficient_digits = tuple(int(digit) for digit in str(coefficient))
    return Decimal((0, coefficient_digits, common_exponent))


def _needs_review(fingerprint: str, warning: str) -> FeedbackDraft:
    return FeedbackDraft(
        feedback_text=None,
        criterion_ids=[],
        evidence_span_ids=[],
        generated_by=GenerationSource.TEMPLATE,
        status=FeedbackDraftStatus.NEEDS_TEACHER_REVIEW,
        warnings=[_SYNTHETIC_WARNING, warning],
        input_fingerprint=fingerprint,
        generated_at=datetime.now(timezone.utc),
    )


class TemplateFeedbackGenerator(FeedbackGenerator):
    """Explain teacher-selected synthetic marks without re-evaluating answers.

    Callers must first run the trusted eligibility policy and independent
    source checks. This strategy's synthetic-provenance restriction is only
    defensive; it does not authenticate or authorize the request.
    """

    async def generate(self, request: FeedbackRequest) -> FeedbackDraft:
        try:
            snapshot = _validated_feedback_request_snapshot(request)
        except ValueError:
            raise ValueError("Feedback request is invalid.") from None

        if snapshot.provenance is not InputProvenance.SYNTHETIC:
            raise ValueError(
                "Only synthetic feedback input is supported by this isolated strategy."
            )
        if not snapshot.is_grounded_feedback_eligible:
            raise ValueError(
                "Approved answer evidence is required for grounded template feedback."
            )

        try:
            fingerprint = compute_feedback_input_fingerprint(snapshot)
        except ValueError:
            raise ValueError(
                "Feedback input cannot be safely fingerprinted."
            ) from None

        formatted_marks: dict[str, tuple[str, str]] = {}
        for criterion in snapshot.criteria:
            awarded = _format_mark(criterion.awarded_marks)
            maximum = _format_mark(criterion.max_marks)
            if awarded is None or maximum is None:
                return _needs_review(fingerprint, _MARK_REVIEW_WARNING)
            formatted_marks[criterion.criterion_id] = (awarded, maximum)

        total_awarded = _sum_formatted_marks(
            [awarded for awarded, _ in formatted_marks.values()]
        )
        total_maximum = _sum_formatted_marks(
            [maximum for _, maximum in formatted_marks.values()]
        )
        if total_awarded is None or total_maximum is None:
            return _needs_review(fingerprint, _MARK_REVIEW_WARNING)

        formatted_total_awarded = _format_mark(total_awarded)
        formatted_total_maximum = _format_mark(total_maximum)
        if formatted_total_awarded is None or formatted_total_maximum is None:
            return _needs_review(fingerprint, _MARK_REVIEW_WARNING)

        grouped_criteria = [
            criterion
            for status in (
                CriterionStatus.COVERED,
                CriterionStatus.PARTIAL,
                CriterionStatus.MISSING,
            )
            for criterion in snapshot.criteria
            if criterion.status is status
        ]

        groups: list[str] = []
        for status, label in (
            (CriterionStatus.COVERED, "Full credit"),
            (CriterionStatus.PARTIAL, "Partial credit"),
            (CriterionStatus.MISSING, "No credit"),
        ):
            status_criteria = [
                criterion
                for criterion in grouped_criteria
                if criterion.status is status
            ]
            if not status_criteria:
                continue
            items = [
                f"{' '.join(criterion.description.split())} "
                f"({formatted_marks[criterion.criterion_id][0]}/"
                f"{formatted_marks[criterion.criterion_id][1]})"
                for criterion in status_criteria
            ]
            groups.append(f"{label}: " + "; ".join(items) + ".")

        target = next(
            (
                criterion
                for criterion in snapshot.criteria
                if criterion.status is CriterionStatus.MISSING
            ),
            None,
        )
        if target is None:
            target = next(
                (
                    criterion
                    for criterion in snapshot.criteria
                    if criterion.status is CriterionStatus.PARTIAL
                ),
                None,
            )
        if target is None:
            target = snapshot.criteria[0]
        target_description = " ".join(target.description.split())

        if snapshot.answer_evidence_status is AnswerEvidenceStatus.CONFIRMED_BLANK:
            opening = (
                "This answer is recorded as a teacher-confirmed blank. "
                f"The selected total is {formatted_total_awarded}/"
                f"{formatted_total_maximum}."
            )
            improvement = (
                f"Starting activity: write a short response addressing "
                f"{target_description}, then use the rubric to build out "
                "the remaining requirements."
            )
        else:
            opening = (
                f"Your teacher-selected total is {formatted_total_awarded}/"
                f"{formatted_total_maximum}. This draft explains those "
                "decisions; it does not reassess the answer and is for "
                "teacher review."
            )
            if target.status is CriterionStatus.MISSING:
                improvement = (
                    f"Practice activity: write a short response addressing "
                    f"{target_description}, then compare it with the "
                    "approved rubric."
                )
            elif target.status is CriterionStatus.PARTIAL:
                improvement = (
                    f"Practice activity: develop {target_description} in a "
                    "concise response, then compare it with the approved "
                    "rubric requirements."
                )
            else:
                improvement = (
                    f"Reinforcement activity: apply {target_description} "
                    "to a new example and compare it with the rubric."
                )

        text_parts = [opening, *groups, improvement]
        feedback_text = " ".join(text_parts)
        if len(feedback_text.split()) < 40:
            feedback_text = " ".join(
                [
                    feedback_text,
                    "Use the rubric descriptions as a practice checklist; "
                    "the selected marks remain unchanged.",
                ]
            )

        word_count = len(feedback_text.split())
        if not 40 <= word_count <= 100:
            return _needs_review(fingerprint, _LENGTH_REVIEW_WARNING)

        return FeedbackDraft(
            feedback_text=feedback_text,
            criterion_ids=[
                criterion.criterion_id for criterion in grouped_criteria
            ],
            evidence_span_ids=[],
            generated_by=GenerationSource.TEMPLATE,
            status=FeedbackDraftStatus.DRAFT_READY,
            warnings=[_SYNTHETIC_WARNING],
            input_fingerprint=fingerprint,
            generated_at=datetime.now(timezone.utc),
        )
