"""Read-only lookup of independently enrolled synthetic feedback snapshots."""

from collections.abc import Iterable
from dataclasses import dataclass
import re
from types import MappingProxyType
from typing import Protocol

from pydantic import TypeAdapter, ValidationError

from app.schemas.auth import SessionUserSchema
from app.schemas.feedback import (
    ExpectedFeedbackSource,
    FeedbackRequest,
    InputProvenance,
    _validated_feedback_request_snapshot,
    compute_feedback_input_fingerprint,
)
from app.schemas.feedback_api import ResourceId


_REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_RESOURCE_ID = TypeAdapter(ResourceId)
_SourceKey = tuple[str, str, str, str, str, int, int | None]


@dataclass(frozen=True)
class SyntheticEnrollment:
    """Enrollment attested by the trusted caller, never by a generation request."""

    scenario_id: str
    revision: int
    provenance_ref: str
    approval_ref: str
    access_scope_ref: str
    snapshot: FeedbackRequest
    enrollment_digest: str


@dataclass(frozen=True)
class SyntheticAvailability:
    """Current facts from the independent, read-only access policy."""

    catalogue_enabled: bool
    teacher_allowed: bool
    scenario_available: bool
    active_revision: int | None


class SyntheticAccessPolicy(Protocol):
    async def __call__(
        self,
        *,
        teacher_username: str,
        source: ExpectedFeedbackSource,
        scenario_id: str,
        access_scope_ref: str,
    ) -> SyntheticAvailability: ...


@dataclass(frozen=True)
class _StoredEnrollment:
    scenario_id: str
    revision: int
    access_scope_ref: str
    snapshot_json: str
    enrollment_digest: str


def _source_key(source: ExpectedFeedbackSource | FeedbackRequest) -> _SourceKey:
    return (
        source.assessment_id,
        source.question_id,
        source.answer_id,
        source.script_code,
        source.rubric_id,
        source.rubric_version,
        source.transcript_version,
    )


def _check_snapshot(snapshot: FeedbackRequest, digest: str) -> None:
    if (
        snapshot.provenance is not InputProvenance.SYNTHETIC
        or snapshot.transcript_version is None
        or not snapshot.is_grounded_feedback_eligible
    ):
        raise ValueError("An eligible synthetic feedback snapshot is required.")
    for resource_id in _source_key(snapshot)[:5]:
        _RESOURCE_ID.validate_python(resource_id)
    if snapshot.input_fingerprint is not None and snapshot.input_fingerprint != digest:
        raise ValueError("The fixture fingerprint conflicts with the enrollment digest.")
    if compute_feedback_input_fingerprint(snapshot) != digest:
        raise ValueError("The feedback snapshot does not match the enrollment digest.")


class ImmutableSyntheticCatalogue:
    """An immutable set of snapshots with independently checked current access.

    The constructor's caller attests the provenance and enrollment references.
    Lookup callers must supply the principal verified for the current request
    and a source established independently of its submitted marking decisions.
    """

    def __init__(
        self,
        enrollments: Iterable[SyntheticEnrollment],
        *,
        access_policy: SyntheticAccessPolicy,
    ) -> None:
        if not callable(access_policy):
            raise ValueError("An independent synthetic access policy is required.")

        records: dict[_SourceKey, _StoredEnrollment] = {}
        scenario_ids: set[str] = set()
        for enrollment in enrollments:
            if not isinstance(enrollment, SyntheticEnrollment):
                raise ValueError("A trusted synthetic enrollment is required.")
            references = (
                enrollment.scenario_id,
                enrollment.provenance_ref,
                enrollment.approval_ref,
                enrollment.access_scope_ref,
            )
            if any(not isinstance(ref, str) or not _REFERENCE.fullmatch(ref) for ref in references):
                raise ValueError("Synthetic enrollment references must be valid identifiers.")
            if type(enrollment.revision) is not int or enrollment.revision < 1:
                raise ValueError("A positive synthetic scenario revision is required.")
            digest = enrollment.enrollment_digest
            if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
                raise ValueError("A lowercase SHA-256 enrollment digest is required.")

            snapshot = _validated_feedback_request_snapshot(enrollment.snapshot)
            supplied_digest = enrollment.snapshot.input_fingerprint
            if supplied_digest is not None and supplied_digest != digest:
                raise ValueError("The fixture fingerprint conflicts with the enrollment digest.")
            _check_snapshot(snapshot, digest)
            key = _source_key(snapshot)
            if key in records or enrollment.scenario_id in scenario_ids:
                raise ValueError("Synthetic enrollments must have unique sources and scenario identifiers.")
            # Pydantic encodes Decimals as strings, retaining exact mark values.
            records[key] = _StoredEnrollment(
                enrollment.scenario_id,
                enrollment.revision,
                enrollment.access_scope_ref,
                snapshot.model_dump_json(),
                digest,
            )
            scenario_ids.add(enrollment.scenario_id)

        self._records = MappingProxyType(records)
        self._access_policy = access_policy

    async def read(
        self,
        source: ExpectedFeedbackSource,
        *,
        teacher: SessionUserSchema | None,
    ) -> FeedbackRequest | None:
        """Return a detached, validated current fixture, or None when unavailable.

        Awaited policy faults and cancellation propagate. The installed route
        maps the expected dependency errors through its trusted-read boundary.
        """
        if not isinstance(teacher, SessionUserSchema) or teacher.role != "TEACHER":
            return None
        username = teacher.username
        if not isinstance(username, str) or not username or username != username.strip():
            return None
        if not isinstance(source, ExpectedFeedbackSource):
            return None
        try:
            current_source = ExpectedFeedbackSource.model_validate(source.model_dump(warnings=False))
        except ValidationError:
            return None
        key = _source_key(current_source)
        if current_source.transcript_version is None or key != _source_key(source):
            return None

        enrollment = self._records.get(key)
        if enrollment is None:
            return None
        access = await self._access_policy(
            teacher_username=username,
            source=current_source,
            scenario_id=enrollment.scenario_id,
            access_scope_ref=enrollment.access_scope_ref,
        )
        if (
            not isinstance(access, SyntheticAvailability)
            or access.catalogue_enabled is not True
            or access.teacher_allowed is not True
            or access.scenario_available is not True
            or type(access.active_revision) is not int
            or access.active_revision != enrollment.revision
        ):
            return None

        try:
            snapshot = FeedbackRequest.model_validate_json(enrollment.snapshot_json)
            _check_snapshot(snapshot, enrollment.enrollment_digest)
        except ValueError:
            return None
        return snapshot if _source_key(snapshot) == key else None
