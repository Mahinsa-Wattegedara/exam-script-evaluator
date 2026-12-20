"""Trusted dependencies for the synthetic-only feedback generation endpoint."""

import os
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Protocol

import httpx
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, ValidationError

from app.schemas.approved_rubric import ApprovedRubricResponse
from app.schemas.auth import SessionUserSchema
from app.schemas.feedback import (
    AnswerEvidenceStatus,
    ExpectedFeedbackSource,
    FeedbackDraft,
    FeedbackEligibilityAccessContext,
    FeedbackEligibilityStatus,
    FeedbackEvidenceSpan,
    FeedbackRequest,
    GenerationSource,
    InputProvenance,
    _validated_feedback_request_snapshot,
    compute_feedback_input_fingerprint,
    evaluate_feedback_input_eligibility,
    validate_feedback_request_source_binding,
)
from app.schemas.feedback_api import FeedbackEditValidationRequest, FeedbackGenerationRequest, ResourceId, Version
from app.services.feedback.api_errors import FeedbackAPIError as Error, authentication_error, read_trusted
from app.services.feedback.llm_client import FeedbackLLMConfigurationError, GeminiFeedbackClient
from app.services.feedback.service import FeedbackService
from app.services.feedback.settings import load_feedback_settings
from app.services.feedback.validation import compute_original_feedback_content_fingerprint


_bearer = HTTPBearer(auto_error=False)


async def require_feedback_teacher(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> SessionUserSchema:
    # Import lazily because the existing auth module bootstraps its environment.
    from app.routes.approved_rubrics import require_teacher

    try:
        return await require_teacher(credentials)
    except HTTPException as error:
        raise authentication_error(error.status_code) from None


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
    """Integration seam for independently verified assessment and registry data.

    Each call must resolve current facts independently of the request and any
    earlier read. Answer scope must use current server associations and versions.
    A transcript read must attest to the currently approved evidence, even when
    given a version in the lookup. A fixture read must check present authorization
    and current marking decisions in the independently controlled registry.
    """

    async def resolve_answer_scope(
        self, *, assessment_id: str, question_id: str, answer_id: str, teacher_username: str,
    ) -> ExpectedFeedbackSource | None: ...

    async def read_approved_transcript(
        self, source: ExpectedFeedbackSource, *, teacher: SessionUserSchema,
    ) -> ApprovedFeedbackTranscript | None: ...

    async def read_synthetic_fixture(
        self, source: ExpectedFeedbackSource, *, teacher: SessionUserSchema,
    ) -> FeedbackRequest | None: ...


def get_feedback_sources() -> TrustedFeedbackSources | None:
    """Open the explicitly enabled Supabase adapter for controlled synthetic records."""
    if os.environ.get("FEEDBACK_SYNTHETIC_REGISTRY_ENABLED", "").strip().lower() != "true":
        return None

    url = os.environ.get("SUPABASE_URL") or os.environ.get("NEXT_PUBLIC_SUPABASE_URL")
    key = os.environ.get("SUPABASE_SECRET_KEY") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not key:
        raise Error.SOURCES_UNAVAILABLE.exception()

    from app.services.feedback.supabase_sources import SupabaseFeedbackSources

    return SupabaseFeedbackSources(url, key)


class ApprovedRubricReader(Protocol):
    async def read(
        self, assessment_id: str, question_id: str, username: str, *, latest: bool,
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
        raise Error.PROVIDER_UNAVAILABLE.exception() from None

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
    input_fingerprint: str


async def _read_owned_rubric(
    data: FeedbackGenerationRequest, teacher: SessionUserSchema, repositories: RubricRepositoryFactory,
) -> ApprovedRubricResponse:
    try:
        async with repositories() as repo:
            # The same owned-question read finds the latest APPROVED version.
            # A historical exact-version result alone cannot establish freshness.
            rows = await repo.read(data.assessment_id, data.question_id, teacher.username, latest=True)
    except HTTPException as error:
        if error.status_code == 404:
            raise Error.RUBRIC_INACCESSIBLE.exception() from None
        if error.status_code == 403:
            raise Error.TEACHER_INACTIVE.exception() from None
        if error.status_code == 409:
            raise Error.RUBRIC_SNAPSHOT_STALE.exception() from None
        raise Error.RUBRIC_UNAVAILABLE.exception() from None
    except (ValueError, KeyError, httpx.HTTPError, TimeoutError):
        raise Error.RUBRIC_UNAVAILABLE.exception() from None

    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], ApprovedRubricResponse):
        raise Error.RUBRIC_AMBIGUOUS.exception()
    try:
        rubric = ApprovedRubricResponse.model_validate(rows[0].model_dump())
    except ValidationError:
        raise Error.RUBRIC_UNAVAILABLE.exception() from None
    if (rubric.assessmentId, rubric.questionId) != (data.assessment_id, data.question_id):
        raise Error.RUBRIC_INACCESSIBLE.exception()
    if (rubric.rubricId, rubric.version) != (data.rubric_id, data.rubric_version):
        raise Error.RUBRIC_VERSION_STALE.exception()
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
        raise Error.INCOMPLETE_SELECTION.exception()

    criteria = [
        {
            "criterion_id": criterion_id,
            "description": criterion.description,
            "max_marks": Decimal(str(criterion.maxMarks)),
            "allowed_partial_marks": [Decimal(str(mark)) for mark in criterion.allowedPartialCredits],
            "awarded_marks": Decimal(selected[criterion_id].awarded_marks),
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
        raise Error.INVALID_SELECTION.exception() from None


async def prepare_feedback(
    data: FeedbackGenerationRequest,
    teacher: SessionUserSchema,
    sources: TrustedFeedbackSources | None,
    repositories: RubricRepositoryFactory,
    *,
    refresh_of: PreparedFeedback | None = None,
) -> PreparedFeedback:
    if teacher.role != "TEACHER" or not teacher.username or teacher.username != teacher.username.strip():
        raise Error.TEACHER_REQUIRED.exception()
    if sources is None:
        raise Error.SOURCES_UNAVAILABLE.exception()

    rubric = await _read_owned_rubric(data, teacher, repositories)
    if refresh_of is not None and rubric != refresh_of.expected_approved_rubric:
        raise Error.RUBRIC_CHANGED.exception()
    source = await read_trusted(sources.resolve_answer_scope(
        assessment_id=data.assessment_id, question_id=data.question_id, answer_id=data.answer_id,
        teacher_username=teacher.username,
    ))
    if source is None:
        raise Error.ANSWER_INACCESSIBLE.exception()
    if not isinstance(source, ExpectedFeedbackSource):
        raise Error.ANSWER_SCOPE_UNAVAILABLE.exception()
    try:
        source = ExpectedFeedbackSource.model_validate(source.model_dump())
    except ValidationError:
        raise Error.ANSWER_SCOPE_UNAVAILABLE.exception() from None
    identity = (data.assessment_id, data.question_id, data.answer_id, data.script_code)
    if (source.assessment_id, source.question_id, source.answer_id, source.script_code) != identity:
        raise Error.ANSWER_INACCESSIBLE.exception()
    if source.transcript_version is None:
        raise Error.EVIDENCE_UNAVAILABLE.exception()
    if (source.rubric_id, source.rubric_version, source.transcript_version) != (
        data.rubric_id, data.rubric_version, data.transcript_version,
    ):
        raise Error.SOURCE_VERSIONS_STALE.exception()

    fixture = await read_trusted(sources.read_synthetic_fixture(source, teacher=teacher))
    if fixture is None:
        raise Error.FIXTURE_UNAVAILABLE.exception()
    try:
        fixture = _validated_feedback_request_snapshot(fixture)
    except ValueError:
        raise Error.FIXTURE_UNAVAILABLE.exception() from None
    if fixture.provenance is not InputProvenance.SYNTHETIC:
        raise Error.SYNTHETIC_ONLY.exception()
    try:
        validate_feedback_request_source_binding(fixture, source)
    except ValueError:
        raise Error.SYNTHETIC_ONLY.exception() from None

    transcript = await read_trusted(sources.read_approved_transcript(source, teacher=teacher))
    if transcript is None:
        raise Error.EVIDENCE_UNAVAILABLE.exception()
    if not isinstance(transcript, ApprovedFeedbackTranscript):
        raise Error.TRANSCRIPT_UNAVAILABLE.exception()
    if (transcript.assessment_id, transcript.question_id, transcript.answer_id, transcript.script_code) != identity:
        raise Error.ANSWER_INACCESSIBLE.exception()
    if transcript.transcript_version != source.transcript_version:
        raise Error.TRANSCRIPT_STALE.exception()
    if transcript.status not in (AnswerEvidenceStatus.APPROVED_TRANSCRIPT, AnswerEvidenceStatus.CONFIRMED_BLANK):
        raise Error.EVIDENCE_UNAVAILABLE.exception()

    try:
        request = _build_request(data, rubric, source, transcript, fixture)
    except HTTPException as error:
        if refresh_of is not None and error.status_code == 422:
            raise Error.SNAPSHOT_CHANGED.exception() from None
        raise
    try:
        fingerprint = compute_feedback_input_fingerprint(request)
    except ValueError:
        raise Error.SNAPSHOT_UNVERIFIED.exception() from None
    if refresh_of is not None and fingerprint != refresh_of.input_fingerprint:
        raise Error.SNAPSHOT_CHANGED.exception()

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
            if refresh_of is not None:
                raise Error.FIXTURE_CHANGED.exception()
            raise Error.SYNTHETIC_ONLY.exception()
        raise Error.SNAPSHOT_UNVERIFIED.exception()
    if data.input_fingerprint is not None and data.input_fingerprint != fingerprint:
        raise Error.INPUT_FINGERPRINT_STALE.exception()
    return PreparedFeedback(request, access, source, rubric, fixture, fingerprint)


@dataclass(frozen=True)
class TrustedOriginalFeedback:
    """Read-only record from an independently trusted validated-generation source."""

    teacher_username: str
    source: ExpectedFeedbackSource
    draft: FeedbackDraft
    input_fingerprint: str
    original_content_fingerprint: str
    generation_source: GenerationSource
    available: bool


if TYPE_CHECKING:
    from app.services.feedback.original_candidates import CheckedGeneration, OriginalRecord


class TrustedOriginalFeedbackIssuer(Protocol):
    """Confirm the exact original commitment for trusted checked generation."""

    async def issue(self, checked: "CheckedGeneration") -> "OriginalRecord": ...


def get_feedback_original_issuer() -> TrustedOriginalFeedbackIssuer | None:
    """No trusted production original issuer is wired."""
    return None


class TrustedOriginalFeedbackReader(Protocol):
    """Read an authorized, currently available original in this exact scope.

    Implementations must verify availability and revocation at retrieval time.
    Captured digests and generation source must come from trusted prior state.
    """

    async def read_original(
        self, *, teacher_username: str, source: ExpectedFeedbackSource,
        input_fingerprint: str, original_content_fingerprint: str,
    ) -> TrustedOriginalFeedback | None: ...


def get_feedback_original_reader() -> TrustedOriginalFeedbackReader | None:
    """No trusted production original-candidate source is wired."""
    return None


def _source_identity(source: ExpectedFeedbackSource) -> tuple[str, str, str, str]:
    return source.assessment_id, source.question_id, source.answer_id, source.script_code


async def read_original_feedback(
    data: FeedbackEditValidationRequest, prepared: PreparedFeedback, reader: TrustedOriginalFeedbackReader,
) -> TrustedOriginalFeedback:
    return await read_exact_original_feedback(
        prepared, reader, data.original_content_fingerprint, requested_input_fingerprint=data.input_fingerprint,
    )


async def read_exact_original_feedback(
    prepared: PreparedFeedback,
    reader: TrustedOriginalFeedbackReader,
    original_content_fingerprint: str,
    *,
    requested_input_fingerprint: str,
) -> TrustedOriginalFeedback:
    """Read and validate an exact original using current independently prepared scope."""
    teacher_username = prepared.access_context.principal_id
    assert teacher_username is not None
    scope = prepared.expected_source
    original = await read_trusted(
        reader.read_original(
            teacher_username=teacher_username, source=scope.model_copy(deep=True),
            input_fingerprint=prepared.input_fingerprint, original_content_fingerprint=original_content_fingerprint,
        ),
        inaccessible=Error.ORIGINAL_INACCESSIBLE, stale=Error.ORIGINAL_BINDING_STALE,
        unavailable=Error.ORIGINAL_READER_UNAVAILABLE,
    )
    if original is None:
        raise Error.ORIGINAL_INACCESSIBLE.exception()
    if not isinstance(original, TrustedOriginalFeedback) or not isinstance(original.source, ExpectedFeedbackSource):
        raise Error.ORIGINAL_READER_UNAVAILABLE.exception()
    if (
        original.available is not True
        or original.teacher_username != teacher_username
        or _source_identity(original.source) != _source_identity(scope)
    ):
        raise Error.ORIGINAL_INACCESSIBLE.exception()
    if (
        original.source != scope
        or requested_input_fingerprint != prepared.input_fingerprint
        or original.input_fingerprint != prepared.input_fingerprint
        or original.original_content_fingerprint != original_content_fingerprint
        or not isinstance(original.draft, FeedbackDraft)
    ):
        raise Error.ORIGINAL_BINDING_STALE.exception()
    draft = original.draft.model_copy(deep=True)
    if (
        draft.input_fingerprint != original.input_fingerprint
        or not isinstance(original.generation_source, GenerationSource)
        or draft.generated_by is not original.generation_source
    ):
        raise Error.ORIGINAL_BINDING_STALE.exception()
    try:
        content = compute_original_feedback_content_fingerprint(draft)
    except ValueError:
        raise Error.ORIGINAL_BINDING_STALE.exception() from None
    if content != original.original_content_fingerprint:
        raise Error.ORIGINAL_BINDING_STALE.exception()
    return TrustedOriginalFeedback(
        teacher_username, original.source.model_copy(deep=True), draft, original.input_fingerprint,
        original.original_content_fingerprint, original.generation_source, True,
    )
