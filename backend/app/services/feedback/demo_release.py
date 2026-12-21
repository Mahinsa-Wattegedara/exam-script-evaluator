"""Independent synthetic Q1 approval and result construction. No routes or runtime bindings."""

from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from fastapi import HTTPException

from app.schemas.feedback import GenerationSource, InputProvenance, compute_feedback_input_fingerprint
from app.services.feedback.api_dependencies import (
    ApprovedFeedbackTranscript,
    PreparedFeedback,
    TrustedOriginalFeedbackReader,
    read_exact_original_feedback,
)
from app.services.feedback.original_candidates import _snapshot
from app.services.feedback.validation import (
    TrustedMarkSummary,
    validate_edited_feedback,
    validate_feedback_draft,
)


class DemoReleaseRejected(ValueError):
    """A controlled demo result could not be approved or saved."""


@dataclass(frozen=True)
class DemoReleaseScope:
    assessment_id: str
    student_id: str
    question_id: str
    answer_id: str


@dataclass(frozen=True)
class DemoFeedbackRevision:
    """The exact displayed original or previously checked edited revision."""

    input_fingerprint: str
    original_content_fingerprint: str
    feedback_text: str
    criterion_ids: tuple[str, ...]
    evidence_span_ids: tuple[str, ...]
    edited_content_fingerprint: str | None = None


@dataclass(frozen=True)
class DemoReleaseAuthority:
    """Current facts supplied independently by the controlled test/demo adapter."""

    scope: DemoReleaseScope
    effective_session: str
    prepared: PreparedFeedback
    transcript: ApprovedFeedbackTranscript


def _number(mark: Decimal) -> float:
    projected = float(mark)
    if not mark.is_finite() or Decimal(str(projected)) != mark:
        raise DemoReleaseRejected("Marks cannot be represented by the legacy result view.")
    return projected


@dataclass(frozen=True)
class DemoQuestionResult:
    scope: DemoReleaseScope
    prompt: str
    rubric_id: str
    rubric_version: int
    transcript_version: int
    approved_transcript: str
    revision: DemoFeedbackRevision
    generation_source: GenerationSource
    marks: TrustedMarkSummary
    criterion_descriptions: tuple[str, ...]
    released_at: datetime

    def student_result(self) -> dict:
        """Project a detached record compatible with StudentQuestionResult."""

        criteria = tuple(zip(self.marks.criteria, self.criterion_descriptions, strict=True))
        return {
            "questionId": self.scope.question_id,
            "questionNumber": "Q1",
            "questionPrompt": self.prompt,
            "maxMarks": _number(self.marks.total_maximum),
            "awardedMarks": _number(self.marks.total_awarded),
            "resultVersion": 1,
            "releasedAt": self.released_at.isoformat(),
            "transcriptVersion": self.transcript_version,
            "approvedTranscript": self.approved_transcript,
            "feedbackText": self.revision.feedback_text,
            "criteria": [
                {
                    "criterionId": row.criterion_id,
                    "description": description,
                    "awarded": _number(row.awarded_marks),
                    "maxMark": _number(row.max_marks),
                    "status": row.status.value,
                }
                for row, description in criteria
            ],
            "feedbackRelease": {
                "kind": "synthetic-q1-feedback",
                "assessmentId": self.scope.assessment_id,
                "studentId": self.scope.student_id,
                "answerId": self.scope.answer_id,
                "rubricId": self.rubric_id,
                "rubricVersion": self.rubric_version,
                "generationSource": self.generation_source.value,
                "inputFingerprint": self.revision.input_fingerprint,
                "originalContentFingerprint": self.revision.original_content_fingerprint,
                "editedContentFingerprint": self.revision.edited_content_fingerprint,
                "awardedMarksExact": str(self.marks.total_awarded),
                "maxMarksExact": str(self.marks.total_maximum),
            },
        }


@dataclass(frozen=True)
class _CheckedRevision:
    binding: tuple[str, ...]
    original: str
    marks: TrustedMarkSummary
    source: GenerationSource


class SyntheticQ1Release:
    """Manage one isolated review selection and explicit prototype approval.

    The injected resolver owns current scope, student, teacher/session and prepared input.
    The synchronous save callback must insert at most once for the assessment/student/Q1
    key, including existing legacy rows, and leave all state intact on false or failure.
    There is no default adapter, runtime factory, persistent store, or publication API.
    """

    def __init__(
        self,
        resolve: Callable[[DemoReleaseScope], Awaitable[DemoReleaseAuthority | None]],
        originals: TrustedOriginalFeedbackReader,
        save_if_absent: Callable[[DemoQuestionResult], bool],
        clock: Callable[[], datetime],
    ) -> None:
        self._resolve = resolve
        self._originals = originals
        self._save_if_absent = save_if_absent
        self._clock = clock
        self._current: tuple[DemoReleaseScope, DemoFeedbackRevision] | None = None
        self._revision_number = 0
        self._approved: _CheckedRevision | None = None

    def select(self, scope: DemoReleaseScope, revision: DemoFeedbackRevision | None) -> None:
        """Invalidate approval on any identity or content transition, including clearing."""
        if revision is not None and (
            type(revision.criterion_ids) is not tuple or type(revision.evidence_span_ids) is not tuple
            or any(type(value) is not str for value in (*revision.criterion_ids, *revision.evidence_span_ids))
        ):
            self.select(scope, None)
            raise DemoReleaseRejected("Exact immutable feedback references are required.")
        current = None if revision is None else (scope, revision)
        if current != self._current:
            self._current = current
            self._revision_number += 1
            self._approved = None

    async def approve(self) -> None:
        """Record explicit demo approval only for the exact currently passing revision."""
        number = self._revision_number
        self._approved = None
        checked, _ = await self._check()
        self._require_current(number)
        self._approved = checked

    async def release(self) -> DemoQuestionResult:
        """Save a current approved synthetic result through the caller's duplicate gate."""
        approved = self._approved
        if approved is None or self._current is None:
            raise DemoReleaseRejected("Explicit current feedback approval is required.")
        scope, revision = self._current
        number = self._revision_number
        try:
            checked, authority = await self._check()
            self._require_current(number)
            if self._approved is not approved or checked != approved:
                raise DemoReleaseRejected("The approved feedback or its source is stale.")
        except DemoReleaseRejected:
            if self._approved is approved:
                self._approved = None
            raise
        prepared = authority.prepared
        timestamp = self._clock()
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise DemoReleaseRejected("A verified demo release time is required.")
        result = DemoQuestionResult(
            scope, prepared.request.question_text, prepared.expected_source.rubric_id,
            prepared.expected_source.rubric_version, authority.transcript.transcript_version,
            authority.transcript.text, revision, checked.source, checked.marks,
            tuple(row.description for row in prepared.request.criteria), timestamp.astimezone(timezone.utc),
        )
        # Validate numeric compatibility before offering any result to the save boundary.
        result.student_result()
        if self._save_if_absent(result) is not True:
            raise DemoReleaseRejected("An existing Q1 result prevents a duplicate demo release.")
        return result

    def _require_current(self, number: int) -> None:
        if number != self._revision_number:
            raise DemoReleaseRejected("Feedback changed during the verification.")

    async def _current_authority(
        self, scope: DemoReleaseScope, revision: DemoFeedbackRevision,
    ) -> tuple[DemoReleaseAuthority, tuple[str, ...]]:
        if (scope.assessment_id, scope.question_id) != ("demo-assessment", "q1") or not all(
            type(value) is str and value and value == value.strip()
            for value in (scope.student_id, scope.answer_id)
        ):
            raise DemoReleaseRejected("Only the controlled Q1 demo scope is supported.")
        try:
            supplied = await self._resolve(scope)
        except (HTTPException, TimeoutError):
            raise DemoReleaseRejected("Current demo source authority is unavailable.") from None
        if not isinstance(supplied, DemoReleaseAuthority) or supplied.scope != scope:
            raise DemoReleaseRejected("The current demo student or answer binding is unavailable.")
        authority = deepcopy(supplied)
        prepared, transcript = authority.prepared, authority.transcript
        if not isinstance(prepared, PreparedFeedback) or not isinstance(transcript, ApprovedFeedbackTranscript):
            raise DemoReleaseRejected("Current prepared input and approved transcript are required.")
        request, source, actor = prepared.request, prepared.expected_source, prepared.access_context
        teacher = actor.principal_id
        session = authority.effective_session
        expected = (scope.assessment_id, scope.question_id, scope.answer_id, source.script_code)
        if (
            actor.authenticated is not True or actor.role != "TEACHER" or not teacher
            or actor.assessment_id != scope.assessment_id or actor.assessment_owner_id != teacher
            or type(session) is not str or not session or session != session.strip()
            or request.provenance is not InputProvenance.SYNTHETIC
            or (source.assessment_id, source.question_id, source.answer_id, source.script_code) != expected
            or (transcript.assessment_id, transcript.question_id, transcript.answer_id, transcript.script_code) != expected
            or transcript.transcript_version != source.transcript_version
            or transcript.transcript_version != request.transcript_version
            or transcript.status is not request.answer_evidence_status
            or transcript.text != request.approved_transcript
            or tuple(transcript.evidence_spans) != tuple(request.evidence_spans)
        ):
            raise DemoReleaseRejected("The demo authority or approved evidence no longer matches.")
        try:
            current = compute_feedback_input_fingerprint(request)
        except ValueError:
            raise DemoReleaseRejected("The current demo marking snapshot is invalid.") from None
        if current != prepared.input_fingerprint or current != revision.input_fingerprint:
            raise DemoReleaseRejected("The approved feedback belongs to a different input.")
        binding = (
            teacher, session, source.model_dump_json(), current, transcript.model_dump_json(),
            prepared.expected_approved_rubric.model_dump_json(),
        )
        return authority, binding

    async def _read(self, prepared: PreparedFeedback, revision: DemoFeedbackRevision):
        try:
            original = await read_exact_original_feedback(
                prepared, self._originals, revision.original_content_fingerprint,
                requested_input_fingerprint=revision.input_fingerprint,
            )
            return _snapshot(original.draft)
        except (HTTPException, ValueError):
            raise DemoReleaseRejected("The checked original is unavailable or stale.") from None

    async def _check(self) -> tuple[_CheckedRevision, DemoReleaseAuthority]:
        if self._current is None:
            raise DemoReleaseRejected("Select an exact checked feedback revision.")
        scope, revision = self._current
        authority, binding = await self._current_authority(scope, revision)
        prepared = authority.prepared
        draft = await self._read(prepared, revision)
        original = draft.model_dump_json()
        constraints = dict(
            access_context=prepared.access_context, expected_source=prepared.expected_source,
            expected_approved_rubric=prepared.expected_approved_rubric,
            controlled_synthetic_fixture=prepared.controlled_synthetic_fixture,
        )
        if revision.edited_content_fingerprint is None:
            if (
                revision.feedback_text != draft.feedback_text
                or revision.criterion_ids != tuple(draft.criterion_ids)
                or revision.evidence_span_ids != tuple(draft.evidence_span_ids)
            ):
                raise DemoReleaseRejected("The displayed feedback differs from the original.")
            validation = validate_feedback_draft(
                prepared.request, draft, expected_generation_source=draft.generated_by, **constraints,
            )
        else:
            edited = validate_edited_feedback(
                prepared.request, draft, edited_text=revision.feedback_text,
                criterion_ids=list(revision.criterion_ids), evidence_span_ids=list(revision.evidence_span_ids),
                expected_input_fingerprint=revision.input_fingerprint,
                expected_original_content_fingerprint=revision.original_content_fingerprint,
                expected_generation_source=draft.generated_by, **constraints,
            )
            if edited.candidate is None or edited.candidate.edited_content_fingerprint != revision.edited_content_fingerprint:
                raise DemoReleaseRejected("The displayed edit is not the exact checked revision.")
            validation = edited.validation
        marks = validation.trusted_mark_summary
        if not validation.passed or marks is None:
            raise DemoReleaseRejected("Only validated feedback is eligible for demo approval.")
        final, final_binding = await self._current_authority(scope, revision)
        if final_binding != binding:
            raise DemoReleaseRejected("The verified demo source changed during the check.")
        if (await self._read(final.prepared, revision)).model_dump_json() != original:
            raise DemoReleaseRejected("The original changed during the demo check.")
        return _CheckedRevision(binding, original, marks, draft.generated_by), final
