"""Trusted dependencies for the synthetic-only feedback generation endpoint."""

import os
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Protocol

import httpx
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, ValidationError

from app.schemas.approved_rubric import ApprovedRubricResponse
from app.schemas.auth import SessionUserSchema
from app.schemas.feedback import (
    AnswerEvidenceStatus,
    ExpectedFeedbackSource,
    FeedbackEligibilityAccessContext,
    FeedbackEligibilityStatus,
    FeedbackEvidenceSpan,
    FeedbackRequest,
    InputProvenance,
    _validated_feedback_request_snapshot,
    evaluate_feedback_input_eligibility,
    feedback_input_matches_fingerprint,
    validate_feedback_request_source_binding,
)
from app.schemas.feedback_api import FeedbackGenerationRequest, ResourceId, Version
from app.services.feedback.llm_client import FeedbackLLMConfigurationError, GeminiFeedbackClient
from app.services.feedback.service import FeedbackService
from app.services.feedback.settings import load_feedback_settings


_bearer = HTTPBearer(auto_error=False)


async def require_feedback_teacher(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> SessionUserSchema:
    # Import lazily because the existing auth module bootstraps its environment.
    from app.routes.approved_rubrics import require_teacher

    return await require_teacher(credentials)


class ApprovedFeedbackTranscript(BaseModel):
    """Server-attested evidence for the independently resolved answer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    assessment_id: ResourceId
    question_id: ResourceId
    answer_id: ResourceId
    script_code: ResourceId
    transcript_version: Version
    status: AnswerEvidenceStatus
    text: str
    evidence_spans: tuple[FeedbackEvidenceSpan, ...] = ()


class TrustedFeedbackSources(Protocol):
    """Integration seam for ownership-scoped data absent from the current backend.

    Resolve answers from server records, obtain current approved evidence, and
    identify synthetic fixtures from an independent, server-controlled registry.
    """

    async def resolve_answer_scope(
        self, *, assessment_id: str, question_id: str, answer_id: str, teacher_username: str,
    ) -> ExpectedFeedbackSource | None: ...

    async def read_approved_transcript(self, source: ExpectedFeedbackSource) -> ApprovedFeedbackTranscript | None: ...

    async def read_synthetic_fixture(self, source: ExpectedFeedbackSource) -> FeedbackRequest | None: ...


def get_feedback_sources() -> TrustedFeedbackSources | None:
    """No trusted server-side answer/transcript and fixture adapter is wired yet."""
    return None


class ApprovedRubricReader(Protocol):
    async def read(
        self, assessment_id: str, question_id: str, username: str, *, version: int,
    ) -> list[ApprovedRubricResponse]: ...


RubricRepositoryFactory = Callable[[], AbstractAsyncContextManager[ApprovedRubricReader]]
FeedbackServiceFactory = Callable[[], AbstractAsyncContextManager[FeedbackService]]


@asynccontextmanager
async def _open_rubric_repository():
    from app.routes.approved_rubrics import repository

    async with asynccontextmanager(repository)() as repo:
        yield repo


def get_feedback_rubric_repository() -> RubricRepositoryFactory:
    return _open_rubric_repository


@asynccontextmanager
async def _open_feedback_service():
    try:
        settings = load_feedback_settings(os.environ)
    except FeedbackLLMConfigurationError:
        raise HTTPException(503, "Feedback generation is unavailable.") from None

    if settings.mode == "template":
        yield FeedbackService()
        return

    assert settings.api_key is not None  # Validated by the feedback settings loader.
    async with httpx.AsyncClient(trust_env=False) as client:
        adapter = GeminiFeedbackClient(
            http_client=client,
            model=settings.model,
            api_key=settings.api_key.get_secret_value(),
            base_url=settings.base_url,
            timeout_seconds=settings.timeout_seconds,
        )
        yield FeedbackService(mode=settings.mode, llm_client=adapter)


def get_feedback_service() -> FeedbackServiceFactory:
    return _open_feedback_service


@dataclass(frozen=True)
class PreparedFeedback:
    request: FeedbackRequest
    access_context: FeedbackEligibilityAccessContext
    expected_source: ExpectedFeedbackSource
    expected_approved_rubric: ApprovedRubricResponse
    controlled_synthetic_fixture: FeedbackRequest


async def _read_owned_rubric(
    data: FeedbackGenerationRequest, teacher: SessionUserSchema, repositories: RubricRepositoryFactory,
) -> ApprovedRubricResponse:
    try:
        async with repositories() as repo:
            # This existing read performs strict active-teacher, assessment ownership,
            # and question checks before retrieving the exact APPROVED version.
            rows = await repo.read(data.assessment_id, data.question_id, teacher.username, version=data.rubric_version)
    except HTTPException as error:
        if error.status_code == 404:
            raise HTTPException(404, "Assessment, question or approved rubric not found.") from None
        if error.status_code == 403:
            raise HTTPException(403, "An active teacher account is required.") from None
        if error.status_code == 409:
            raise HTTPException(409, "The approved rubric snapshot is unavailable or stale.") from None
        raise HTTPException(503, "Approved rubric retrieval is unavailable.") from None
    except (ValueError, KeyError, TypeError, httpx.HTTPError):
        raise HTTPException(503, "Approved rubric retrieval is unavailable.") from None

    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], ApprovedRubricResponse):
        raise HTTPException(503, "A single approved rubric snapshot is required.")
    rubric = rows[0]
    if (rubric.assessmentId, rubric.questionId) != (data.assessment_id, data.question_id):
        raise HTTPException(404, "Assessment, question or approved rubric not found.")
    if (rubric.rubricId, rubric.version) != (data.rubric_id, data.rubric_version):
        raise HTTPException(409, "The requested rubric version is stale.")
    return rubric


def _build_request(
    data: FeedbackGenerationRequest,
    rubric: ApprovedRubricResponse,
    source: ExpectedFeedbackSource,
    transcript: ApprovedFeedbackTranscript,
    fixture: FeedbackRequest,
) -> FeedbackRequest:
    selected = {item.criterion_id: item for item in data.criteria}
    approved = {criterion.id: criterion for criterion in rubric.question.criteria}
    if selected.keys() != approved.keys():
        raise HTTPException(422, "Select a marking decision for every approved rubric criterion.")

    criteria = [
        {
            "criterion_id": criterion_id,
            "description": criterion.description,
            "max_marks": Decimal(str(criterion.maxMarks)),
            "allowed_partial_marks": [Decimal(str(mark)) for mark in criterion.allowedPartialCredits],
            "awarded_marks": selected[criterion_id].awarded_marks,
            "status": selected[criterion_id].status,
            "evidence_span_ids": selected[criterion_id].evidence_span_ids,
        }
        for criterion_id, criterion in approved.items()
    ]
    try:
        return FeedbackRequest(
            **source.model_dump(),
            answer_evidence_status=transcript.status,
            approved_transcript=transcript.text,
            evidence_spans=list(transcript.evidence_spans),
            question_text=rubric.question.prompt,
            criteria=criteria,
            provenance=fixture.provenance,
        )
    except ValidationError:
        raise HTTPException(422, "The marking decisions or evidence references are invalid.") from None


async def prepare_feedback(
    data: FeedbackGenerationRequest,
    teacher: SessionUserSchema,
    sources: TrustedFeedbackSources | None,
    repositories: RubricRepositoryFactory,
) -> PreparedFeedback:
    if teacher.role != "TEACHER" or not teacher.username or teacher.username != teacher.username.strip():
        raise HTTPException(403, "A verified teacher is required.")
    if sources is None:
        raise HTTPException(503, "Trusted feedback sources are unavailable.")

    rubric = await _read_owned_rubric(data, teacher, repositories)
    source = await sources.resolve_answer_scope(
        assessment_id=data.assessment_id, question_id=data.question_id, answer_id=data.answer_id,
        teacher_username=teacher.username,
    )
    if source is None:
        raise HTTPException(404, "Answer not found in the authorized scope.")
    if not isinstance(source, ExpectedFeedbackSource):
        raise HTTPException(503, "Trusted answer scope is unavailable.")
    try:
        source = ExpectedFeedbackSource.model_validate(source.model_dump())
    except ValidationError:
        raise HTTPException(503, "Trusted answer scope is unavailable.") from None
    identity = (data.assessment_id, data.question_id, data.answer_id, data.script_code)
    if (source.assessment_id, source.question_id, source.answer_id, source.script_code) != identity:
        raise HTTPException(404, "Answer not found in the authorized scope.")
    if source.transcript_version is None:
        raise HTTPException(409, "Approved answer evidence is unavailable.")
    if (source.rubric_id, source.rubric_version, source.transcript_version) != (
        data.rubric_id, data.rubric_version, data.transcript_version,
    ):
        raise HTTPException(409, "The requested feedback source versions are stale.")

    fixture = await sources.read_synthetic_fixture(source)
    if fixture is None:
        raise HTTPException(503, "A controlled synthetic fixture is unavailable.")
    try:
        fixture = _validated_feedback_request_snapshot(fixture)
    except ValueError:
        raise HTTPException(503, "A controlled synthetic fixture is unavailable.") from None
    if fixture.provenance is not InputProvenance.SYNTHETIC:
        raise HTTPException(403, "Feedback generation is restricted to controlled synthetic input.")
    try:
        validate_feedback_request_source_binding(fixture, source)
    except ValueError:
        raise HTTPException(403, "Feedback generation is restricted to controlled synthetic input.") from None

    transcript = await sources.read_approved_transcript(source)
    if transcript is None:
        raise HTTPException(409, "Approved answer evidence is unavailable.")
    if not isinstance(transcript, ApprovedFeedbackTranscript):
        raise HTTPException(503, "Trusted transcript retrieval is unavailable.")
    if (transcript.assessment_id, transcript.question_id, transcript.answer_id, transcript.script_code) != identity:
        raise HTTPException(404, "Answer not found in the authorized scope.")
    if transcript.transcript_version != source.transcript_version:
        raise HTTPException(409, "The requested transcript version is stale.")
    if transcript.status not in (AnswerEvidenceStatus.APPROVED_TRANSCRIPT, AnswerEvidenceStatus.CONFIRMED_BLANK):
        raise HTTPException(409, "Approved answer evidence is unavailable.")

    request = _build_request(data, rubric, source, transcript, fixture)
    # The authenticated teacher and exact owned-rubric read establish these facts.
    access = FeedbackEligibilityAccessContext(
        authenticated=True, role=teacher.role, principal_id=teacher.username,
        assessment_id=source.assessment_id, assessment_exists=True, assessment_owner_id=teacher.username,
    )
    eligibility = evaluate_feedback_input_eligibility(
        request, access_context=access, expected_source=source, expected_approved_rubric=rubric,
        controlled_synthetic_fixture=fixture,
    )
    if not eligibility.eligible or not eligibility.synthetic_only or eligibility.real_publication_allowed:
        if eligibility.status is FeedbackEligibilityStatus.BLOCKED_SYNTHETIC_FIXTURE:
            raise HTTPException(403, "Feedback generation is restricted to controlled synthetic input.")
        raise HTTPException(409, "The feedback snapshot could not be verified.")
    if data.input_fingerprint is not None and not feedback_input_matches_fingerprint(request, data.input_fingerprint):
        raise HTTPException(409, "The feedback input fingerprint is stale.")
    return PreparedFeedback(request, access, source, rubric, fixture)
