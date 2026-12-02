"""Module 4 structured feedback parsing and LLM strategy."""

from datetime import datetime, timezone
import json

from app.schemas.feedback import (
    FeedbackDraft,
    FeedbackDraftStatus,
    FeedbackRequest,
    GenerationSource,
    InputProvenance,
    _validated_feedback_request_snapshot,
    compute_feedback_input_fingerprint,
)
from app.services.feedback.base import FeedbackGenerator
from app.services.feedback.llm_client import (
    MAX_GENERATED_TEXT_BYTES,
    FeedbackLLMClient,
    FeedbackLLMResponseError,
    _generated_text_size,
    _reject_json_constant,
)
from app.services.feedback.prompts import (
    FEEDBACK_RESPONSE_FIELDS,
    FEEDBACK_SYSTEM_INSTRUCTIONS,
    build_feedback_response_schema,
    build_feedback_task_data,
)


_INVALID_FEEDBACK = "The provider returned invalid structured feedback."


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key.")
        result[key] = value
    return result


def _valid_text(value: object) -> str:
    if type(value) is not str or not value.strip():
        raise ValueError("Expected nonblank text.")
    value.encode("utf-8")
    return value


def _reference_ids(value: object) -> list[str]:
    if type(value) is not list:
        raise ValueError("Expected a reference array.")
    ids = [_valid_text(item) for item in value]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate reference ID.")
    return ids


def parse_structured_feedback(raw_text: str) -> tuple[str, list[str], list[str]]:
    """Read only the exact, UTF-8-compatible model response fields."""
    if type(raw_text) is not str:
        raise FeedbackLLMResponseError(_INVALID_FEEDBACK)
    try:
        _generated_text_size(raw_text, MAX_GENERATED_TEXT_BYTES)
        payload = json.loads(
            raw_text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
        if type(payload) is dict and payload.keys() == set(FEEDBACK_RESPONSE_FIELDS):
            return (
                _valid_text(payload["feedback_text"]),
                _reference_ids(payload["criterion_ids"]),
                _reference_ids(payload["evidence_span_ids"]),
            )
    except (ValueError, RecursionError):
        pass
    raise FeedbackLLMResponseError(_INVALID_FEEDBACK)


def _check_references(
    request: FeedbackRequest, criterion_ids: list[str], evidence_span_ids: list[str]
) -> None:
    if (
        not {criterion.criterion_id for criterion in request.criteria}.issuperset(criterion_ids)
        or not {span.span_id for span in request.evidence_spans}.issuperset(evidence_span_ids)
    ):
        raise FeedbackLLMResponseError(_INVALID_FEEDBACK)


class LLMFeedbackGenerator(FeedbackGenerator):
    """Draft synthetic feedback after trusted callers establish Task 1.7 eligibility."""

    def __init__(self, client: FeedbackLLMClient) -> None:
        if not isinstance(client, FeedbackLLMClient):
            raise ValueError("Expected a FeedbackLLMClient instance.")
        self._client = client

    async def generate(self, request: FeedbackRequest) -> FeedbackDraft:
        try:
            snapshot = _validated_feedback_request_snapshot(request)
        except ValueError:
            snapshot = None
        if snapshot is None:
            raise ValueError("Feedback request is invalid.")
        if snapshot.provenance is not InputProvenance.SYNTHETIC:
            raise ValueError("Only synthetic feedback input is supported.")
        if not snapshot.is_grounded_feedback_eligible:
            raise ValueError("Approved answer evidence is required for LLM feedback.")

        try:
            fingerprint = compute_feedback_input_fingerprint(snapshot)
        except ValueError:
            fingerprint = None
        if fingerprint is None:
            raise ValueError("Feedback input cannot be safely fingerprinted.")

        raw_text = await self._client.generate(
            FEEDBACK_SYSTEM_INSTRUCTIONS,
            build_feedback_task_data(snapshot),
            response_json_schema=build_feedback_response_schema(),
        )
        feedback_text, criterion_ids, evidence_span_ids = parse_structured_feedback(raw_text)
        _check_references(snapshot, criterion_ids, evidence_span_ids)

        return FeedbackDraft(
            feedback_text=feedback_text,
            criterion_ids=criterion_ids,
            evidence_span_ids=evidence_span_ids,
            generated_by=GenerationSource.LLM_API,
            status=FeedbackDraftStatus.DRAFT_READY,
            warnings=[
                "Synthetic/demo-only LLM candidate; common validation and teacher approval "
                "are required before release."
            ],
            input_fingerprint=fingerprint,
            generated_at=datetime.now(timezone.utc),
        )
