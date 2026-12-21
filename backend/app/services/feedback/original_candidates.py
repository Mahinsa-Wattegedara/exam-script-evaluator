"""Isolated original issuance and retrieval contracts for trusted internal callers."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import json
import re
from typing import Protocol

from pydantic import TypeAdapter, ValidationError

from app.schemas.feedback import (
    ExpectedFeedbackSource,
    FeedbackDraft,
    FeedbackDraftStatus,
    FeedbackEligibilityAccessContext,
    FeedbackEligibilityStatus,
    GenerationSource,
    compute_feedback_input_fingerprint,
)
from app.schemas.feedback_api import ResourceId
from app.services.feedback.api_dependencies import PreparedFeedback, TrustedOriginalFeedback
from app.services.feedback.api_errors import FeedbackAPIError as Error
from app.services.feedback.service import FeedbackServiceResult, FeedbackServiceStatus
from app.services.feedback.validation import (
    _inspect_draft,
    compute_original_feedback_content_fingerprint,
    validate_feedback_draft,
)


_DIGEST = re.compile(r"[a-f0-9]{64}")
_RESOURCE_ID = TypeAdapter(ResourceId)
_FORMAT = 1
_SourceKey = tuple[str, str, str, str, str, int, int]


class OriginalIssuanceError(ValueError):
    """An original could not be safely issued or confirmed."""


class OriginalWriteFailed(OriginalIssuanceError):
    """The backing authority confirms that creation failed."""


class OriginalWriteUncertain(OriginalIssuanceError):
    """The backing authority cannot confirm whether creation committed."""


class _ClockError(ValueError):
    """The authoritative clock cannot provide a valid observed instant."""


@dataclass(frozen=True)
class CheckedGeneration:
    """Facts supplied only by an internal caller after checked generation and refresh."""

    prepared: PreparedFeedback
    result: FeedbackServiceResult
    original_content_fingerprint: str


@dataclass(frozen=True)
class OriginalIdentity:
    teacher_username: str
    source: _SourceKey
    input_fingerprint: str
    original_content_fingerprint: str


@dataclass(frozen=True)
class OriginalRecord:
    identity: OriginalIdentity
    draft_json: str
    committed_at: datetime
    expires_at: datetime
    format_version: int = _FORMAT


class CreateStatus(Enum):
    CREATED = "created"
    EXISTING = "existing"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class CreateResult:
    status: CreateStatus
    record: OriginalRecord | None = None


class OriginalBackingState(Protocol):
    """Trusted exact-key storage with atomic conditional creation.

    Stamp committed_at using the supplied clock at first successful creation
    and derive expires_at from it. Never overwrite, recreate a known unavailable
    identity, or restamp an existing record. Positive acknowledgments carry
    the committed record. Raise OriginalWriteFailed when failure is known,
    or OriginalWriteUncertain when commitment cannot be determined.
    """

    async def create_if_absent(
        self, identity: OriginalIdentity, draft_json: str, *,
        lifetime: timedelta, clock: Callable[[], datetime],
    ) -> CreateResult: ...

    async def read_exact(self, identity: OriginalIdentity) -> OriginalRecord | None: ...


class OriginalAccessPolicy(Protocol):
    """Check current teacher, source, synthetic eligibility and original availability."""

    async def __call__(self, identity: OriginalIdentity) -> bool: ...


def _teacher_valid(value: object) -> bool:
    return type(value) is str and bool(value) and value == value.strip()


def _utc(value: datetime) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("An aware datetime is required.")
    return value.astimezone(timezone.utc)


def _identity(
    teacher_username: str, source: ExpectedFeedbackSource,
    input_fingerprint: str, original_content_fingerprint: str,
) -> OriginalIdentity:
    if not _teacher_valid(teacher_username) or not isinstance(source, ExpectedFeedbackSource):
        raise ValueError("A verified teacher and exact source are required.")
    for digest in (input_fingerprint, original_content_fingerprint):
        if type(digest) is not str or not _DIGEST.fullmatch(digest):
            raise ValueError("An exact lowercase SHA-256 fingerprint is required.")
    data = source.model_dump(warnings=False)
    checked = ExpectedFeedbackSource.model_validate(data)
    if checked.transcript_version is None or checked.model_dump() != data:
        raise ValueError("A current exact source is required.")
    key = (
        _RESOURCE_ID.validate_python(checked.assessment_id),
        _RESOURCE_ID.validate_python(checked.question_id),
        _RESOURCE_ID.validate_python(checked.answer_id),
        _RESOURCE_ID.validate_python(checked.script_code),
        _RESOURCE_ID.validate_python(checked.rubric_id),
        checked.rubric_version, checked.transcript_version,
    )
    return OriginalIdentity(teacher_username, key, input_fingerprint, original_content_fingerprint)


def _snapshot(draft: FeedbackDraft) -> FeedbackDraft:
    inspected, _ = _inspect_draft(draft)
    if inspected is None or inspected.status is not FeedbackDraftStatus.DRAFT_READY:
        raise ValueError("The original draft is invalid.")
    # The installed inspector preserves exact checked text. Warnings are typed
    # by that inspector, but normal model validation can strip their whitespace.
    return inspected.model_copy(update={
        "warnings": list(draft.warnings), "generated_at": _utc(inspected.generated_at),
    })


def _decode(identity: OriginalIdentity, payload: str) -> FeedbackDraft:
    if type(payload) is not str:
        raise ValueError("The original snapshot is invalid.")
    raw = json.loads(payload)
    if not isinstance(raw, dict) or raw.keys() != FeedbackDraft.model_fields.keys():
        raise ValueError("The stored original draft is incomplete.")
    draft = FeedbackDraft.model_validate(raw)
    restored = _snapshot(draft.model_copy(update={
        "feedback_text": raw["feedback_text"], "warnings": raw["warnings"],
    }))
    if (
        restored.model_dump_json() != payload
        or restored.input_fingerprint != identity.input_fingerprint
        or compute_original_feedback_content_fingerprint(restored) != identity.original_content_fingerprint
    ):
        raise ValueError("The original snapshot does not match its identity.")
    return restored


class OriginalCandidates:
    """A verified request principal bound to independently supplied dependencies."""

    def __init__(
        self, *, teacher_username: str, state: OriginalBackingState,
        access_policy: OriginalAccessPolicy, clock: Callable[[], datetime], lifetime: timedelta,
    ) -> None:
        if (
            not _teacher_valid(teacher_username) or not callable(access_policy) or not callable(clock)
            or not callable(getattr(state, "create_if_absent", None))
            or not callable(getattr(state, "read_exact", None))
        ):
            raise ValueError("Independent original-candidate authority is required.")
        if type(lifetime) is not timedelta or lifetime <= timedelta(0):
            raise ValueError("An explicit positive original lifetime is required.")
        self._teacher = teacher_username
        self._state = state
        self._access = access_policy
        self._clock = clock
        self._lifetime = lifetime

    def _now(self) -> datetime:
        try:
            return _utc(self._clock())
        except (ValueError, OverflowError, TypeError):
            raise _ClockError("The original-candidate clock is unavailable.") from None

    def _checked_snapshot(self, checked: CheckedGeneration) -> tuple[OriginalIdentity, str]:
        if not isinstance(checked, CheckedGeneration):
            raise ValueError("Trusted checked-generation facts are required.")
        prepared, result = checked.prepared, checked.result
        if not isinstance(prepared, PreparedFeedback) or not isinstance(result, FeedbackServiceResult):
            raise ValueError("Trusted checked-generation facts are required.")
        if (
            not isinstance(prepared.access_context, FeedbackEligibilityAccessContext)
            or prepared.access_context.principal_id != self._teacher
            or not isinstance(result.status, FeedbackServiceStatus)
            or result.status not in (
                FeedbackServiceStatus.VALIDATED_CANDIDATE, FeedbackServiceStatus.VALIDATED_FALLBACK,
            )
            or result.eligibility_status is not FeedbackEligibilityStatus.ELIGIBLE_SYNTHETIC
        ):
            raise ValueError("A checked synthetic candidate is required.")

        identity = _identity(
            self._teacher, prepared.expected_source, prepared.input_fingerprint,
            checked.original_content_fingerprint,
        )
        draft = _snapshot(result.draft)
        if (
            draft.generated_by is not result.returned_source
            or (result.status is FeedbackServiceStatus.VALIDATED_FALLBACK and draft.generated_by is not GenerationSource.TEMPLATE)
            or draft.input_fingerprint != identity.input_fingerprint
            or result.input_fingerprint != identity.input_fingerprint
            or compute_feedback_input_fingerprint(prepared.request) != identity.input_fingerprint
            or compute_original_feedback_content_fingerprint(draft) != identity.original_content_fingerprint
        ):
            raise ValueError("The checked candidate does not match its prepared input and identity.")
        validation = validate_feedback_draft(
            prepared.request, draft, expected_generation_source=draft.generated_by,
            access_context=prepared.access_context, expected_source=prepared.expected_source,
            expected_approved_rubric=prepared.expected_approved_rubric,
            controlled_synthetic_fixture=prepared.controlled_synthetic_fixture,
        )
        if not validation.passed or validation.input_fingerprint != identity.input_fingerprint:
            raise ValueError("The checked candidate no longer passes validation.")
        return identity, draft.model_dump_json()

    def _validated_record(self, identity: OriginalIdentity, record: OriginalRecord) -> tuple[FeedbackDraft, datetime, datetime]:
        if (
            not isinstance(record, OriginalRecord) or record.identity != identity
            or type(record.identity) is not OriginalIdentity or type(record.identity.source) is not tuple
            or any(type(actual) is not type(expected) for actual, expected in zip(record.identity.source, identity.source, strict=True))
            or type(record.format_version) is not int or record.format_version != _FORMAT
        ):
            raise ValueError("The stored original identity or format is invalid.")
        draft = _decode(identity, record.draft_json)
        committed, expires = _utc(record.committed_at), _utc(record.expires_at)
        if draft.generated_at > committed or expires - committed != self._lifetime:
            raise ValueError("The original commitment timestamps are invalid.")
        return draft, committed, expires

    async def issue(self, checked: CheckedGeneration) -> OriginalRecord:
        """Confirm an exact authorized commitment, with at most one readback."""
        try:
            identity, payload = self._checked_snapshot(checked)
            self._now() + self._lifetime
        except (ValueError, OverflowError):
            raise OriginalIssuanceError("The checked original or its lifetime is invalid.") from None
        if await self._access(identity) is not True:
            raise OriginalIssuanceError("The checked original is unavailable.")

        acknowledgment = None
        try:
            acknowledgment = await self._state.create_if_absent(
                identity, payload, lifetime=self._lifetime, clock=self._now,
            )
        except OriginalWriteUncertain:
            # Reconcile once using the authoritative full key without retrying the write.
            pass
        else:
            if (
                not isinstance(acknowledgment, CreateResult)
                or acknowledgment.status not in (CreateStatus.CREATED, CreateStatus.EXISTING)
                or not isinstance(acknowledgment.record, OriginalRecord)
            ):
                raise OriginalIssuanceError("The original commitment was rejected.")

        record = await self._state.read_exact(identity)
        if (
            not isinstance(record, OriginalRecord) or record.draft_json != payload
            or (acknowledgment is not None and record != acknowledgment.record)
        ):
            raise OriginalIssuanceError("The exact original commitment could not be confirmed.")
        try:
            _, committed, expires = self._validated_record(identity, record)
        except (ValueError, OverflowError):
            raise OriginalIssuanceError("The original commitment could not be verified.") from None
        if await self._access(identity) is not True or not committed <= self._now() < expires:
            raise OriginalIssuanceError("The confirmed original is unavailable.")
        return record

    async def read_original(
        self, *, teacher_username: str, source: ExpectedFeedbackSource,
        input_fingerprint: str, original_content_fingerprint: str,
    ) -> TrustedOriginalFeedback | None:
        """Implement the installed reader contract for this verified request."""
        if teacher_username != self._teacher:
            return None
        try:
            identity = _identity(teacher_username, source, input_fingerprint, original_content_fingerprint)
        except ValueError:
            return None
        if await self._access(identity) is not True:
            return None
        record = await self._state.read_exact(identity)
        if record is None:
            return None
        try:
            draft, committed, expires = self._validated_record(identity, record)
        except (ValueError, OverflowError):
            raise Error.ORIGINAL_BINDING_STALE.exception() from None
        if await self._access(identity) is not True:
            return None
        try:
            observed = self._now()
        except _ClockError:
            raise Error.ORIGINAL_READER_UNAVAILABLE.exception() from None
        if not committed <= observed < expires:
            return None
        a, q, answer, script, rubric, rubric_version, transcript_version = identity.source
        snapshot_source = ExpectedFeedbackSource(
            assessment_id=a, question_id=q, answer_id=answer, script_code=script,
            rubric_id=rubric, rubric_version=rubric_version, transcript_version=transcript_version,
        )
        return TrustedOriginalFeedback(
            teacher_username, snapshot_source, draft, identity.input_fingerprint,
            identity.original_content_fingerprint, draft.generated_by, True,
        )
