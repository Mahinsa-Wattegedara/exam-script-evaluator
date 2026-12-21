"""Read-only, ownership-checked Module 4 sources from Supabase."""

from contextlib import asynccontextmanager
from typing import AsyncIterator

import httpx
from fastapi import HTTPException
from pydantic import ValidationError

from app.schemas.auth import SessionUserSchema
from app.schemas.feedback import ExpectedFeedbackSource, FeedbackEvidenceSpan, FeedbackRequest
from app.services.feedback.api_dependencies import ApprovedFeedbackTranscript
from app.services.feedback.synthetic_registry import (
    ImmutableSyntheticCatalogue,
    SyntheticAvailability,
    SyntheticEnrollment,
)


_UNAVAILABLE = "Trusted feedback sources are unavailable."
_SOURCE_SELECT = (
    "answer_id,script_id,question_id,transcript_text,transcript_version,"
    "approval_status,approved_by,evidence_spans,review_flags"
)


class SupabaseFeedbackSources:
    """Resolve current assessment facts and controlled synthetic enrollments.

    The service-role key is used only in this backend adapter. Each public
    operation re-reads current ownership and source versions from Supabase.
    """

    def __init__(
        self,
        url: str,
        service_key: str,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._rest_url = url.rstrip("/") + "/rest/v1"
        self._headers = {
            "apikey": service_key,
            "Authorization": f"Bearer {service_key}",
        }
        self._http_client = http_client

    @asynccontextmanager
    async def _client(self) -> AsyncIterator[httpx.AsyncClient]:
        if self._http_client is not None:
            yield self._http_client
            return
        async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
            yield client

    async def _rows(
        self,
        client: httpx.AsyncClient,
        table: str,
        params: dict[str, str],
    ) -> list[dict[str, object]]:
        response = await client.get(
            f"{self._rest_url}/{table}",
            headers=self._headers,
            params=params,
        )
        if response.status_code >= 400:
            raise HTTPException(503, _UNAVAILABLE)
        try:
            rows = response.json()
        except ValueError as error:
            raise HTTPException(503, _UNAVAILABLE) from error
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise HTTPException(503, _UNAVAILABLE)
        return rows

    @staticmethod
    def _single(rows: list[dict[str, object]]) -> dict[str, object] | None:
        if len(rows) > 1:
            raise HTTPException(503, _UNAVAILABLE)
        return rows[0] if rows else None

    async def _resolve_current_scope(
        self,
        client: httpx.AsyncClient,
        *,
        assessment_id: str,
        question_id: str,
        answer_id: str,
        teacher_username: str,
    ) -> tuple[ExpectedFeedbackSource, dict[str, object]] | None:
        teachers = await self._rows(client, "app_users", {
            "username": f"eq.{teacher_username}",
            "role": "eq.TEACHER",
            "is_active": "eq.true",
            "select": "user_id,username",
        })
        teacher = self._single(teachers)
        if teacher is None or not isinstance(teacher.get("user_id"), str):
            return None
        teacher_id = teacher["user_id"]

        assessments = await self._rows(client, "assessments", {
            "assessment_id": f"eq.{assessment_id}",
            "teacher_id": f"eq.{teacher_id}",
            "select": "assessment_id,teacher_id",
        })
        if self._single(assessments) is None:
            return None

        questions = await self._rows(client, "questions", {
            "assessment_id": f"eq.{assessment_id}",
            "external_question_id": f"eq.{question_id}",
            "select": "question_id,assessment_id,external_question_id",
        })
        question = self._single(questions)
        if question is None or not isinstance(question.get("question_id"), str):
            return None
        stored_question_id = question["question_id"]

        rubrics = await self._rows(client, "rubrics", {
            "question_id": f"eq.{stored_question_id}",
            "approval_status": "eq.APPROVED",
            "order": "version.desc",
            "limit": "1",
            "select": "rubric_id,version,approved_snapshot",
        })
        rubric = self._single(rubrics)
        if (
            rubric is None
            or not isinstance(rubric.get("rubric_id"), str)
            or type(rubric.get("version")) is not int
            or rubric["version"] < 1
            or not isinstance(rubric.get("approved_snapshot"), dict)
        ):
            return None

        answers = await self._rows(client, "answers", {
            "answer_id": f"eq.{answer_id}",
            "question_id": f"eq.{stored_question_id}",
            "select": _SOURCE_SELECT,
        })
        answer = self._single(answers)
        if (
            answer is None
            or answer.get("approval_status") != "APPROVED"
            or answer.get("approved_by") != teacher_id
            or type(answer.get("transcript_version")) is not int
            or answer["transcript_version"] < 1
            or answer.get("review_flags") != []
            or not isinstance(answer.get("script_id"), str)
        ):
            return None

        scripts = await self._rows(client, "scripts", {
            "script_id": f"eq.{answer['script_id']}",
            "assessment_id": f"eq.{assessment_id}",
            "select": "script_id,assessment_id,pseudonym_code,upload_status",
        })
        script = self._single(scripts)
        if (
            script is None
            or script.get("upload_status") not in ("EXTRACTED", "PROCESSED")
            or not isinstance(script.get("pseudonym_code"), str)
            or not script["pseudonym_code"].strip()
        ):
            return None

        source = ExpectedFeedbackSource(
            assessment_id=assessment_id,
            question_id=question_id,
            answer_id=answer_id,
            script_code=script["pseudonym_code"],
            rubric_id=rubric["rubric_id"],
            rubric_version=rubric["version"],
            transcript_version=answer["transcript_version"],
        )
        return source, answer

    async def resolve_answer_scope(
        self,
        *,
        assessment_id: str,
        question_id: str,
        answer_id: str,
        teacher_username: str,
    ) -> ExpectedFeedbackSource | None:
        async with self._client() as client:
            resolved = await self._resolve_current_scope(
                client,
                assessment_id=assessment_id,
                question_id=question_id,
                answer_id=answer_id,
                teacher_username=teacher_username,
            )
        return resolved[0] if resolved is not None else None

    @staticmethod
    def _evidence_spans(answer: dict[str, object]) -> tuple[FeedbackEvidenceSpan, ...]:
        rows = answer.get("evidence_spans")
        if not isinstance(rows, list):
            raise HTTPException(503, _UNAVAILABLE)

        answer_id = answer.get("answer_id")
        if not isinstance(answer_id, str):
            raise HTTPException(503, _UNAVAILABLE)

        spans = []
        span_ids: set[str] = set()
        for index, row in enumerate(rows, start=1):
            if not isinstance(row, dict) or not isinstance(row.get("text"), str):
                raise HTTPException(503, _UNAVAILABLE)
            span_id = row.get("span_id", row.get("id"))
            if span_id is None:
                span_id = f"{answer_id}:span:{index}"
            if not isinstance(span_id, str):
                raise HTTPException(503, _UNAVAILABLE)
            if not span_id.strip() or span_id in span_ids:
                raise HTTPException(503, _UNAVAILABLE)
            span_ids.add(span_id)
            spans.append(FeedbackEvidenceSpan(
                span_id=span_id,
                text=row["text"],
                region_id=row.get("region_id", row.get("regionId")),
                page_number=row.get("page_number", row.get("pageNumber")),
            ))
        return tuple(spans)

    async def read_approved_transcript(
        self,
        source: ExpectedFeedbackSource,
        *,
        teacher: SessionUserSchema,
    ) -> ApprovedFeedbackTranscript | None:
        async with self._client() as client:
            resolved = await self._resolve_current_scope(
                client,
                assessment_id=source.assessment_id,
                question_id=source.question_id,
                answer_id=source.answer_id,
                teacher_username=teacher.username,
            )
        if resolved is None or resolved[0] != source:
            return None
        answer = resolved[1]
        text = answer.get("transcript_text")
        if not isinstance(text, str) or not text.strip():
            return None
        try:
            return ApprovedFeedbackTranscript(
                assessment_id=source.assessment_id,
                question_id=source.question_id,
                answer_id=source.answer_id,
                script_code=source.script_code,
                transcript_version=source.transcript_version,
                status="approved_transcript",
                text=text,
                evidence_spans=self._evidence_spans(answer),
            )
        except (TypeError, ValidationError) as error:
            raise HTTPException(503, _UNAVAILABLE) from error

    async def _synthetic_availability(
        self,
        *,
        teacher_username: str,
        source: ExpectedFeedbackSource,
        scenario_id: str,
        access_scope_ref: str,
    ) -> SyntheticAvailability:
        async with self._client() as client:
            states = await self._rows(client, "module4_synthetic_feedback_catalogue", {
                "scenario_id": f"eq.{scenario_id}",
                "select": "scenario_id,active_revision,enabled,access_scope_ref,allowed_teacher_username",
            })
            state = self._single(states)
            if state is None:
                return SyntheticAvailability(False, False, False, None)

            resolved = await self._resolve_current_scope(
                client,
                assessment_id=source.assessment_id,
                question_id=source.question_id,
                answer_id=source.answer_id,
                teacher_username=teacher_username,
            )
        current_revision = state.get("active_revision")
        return SyntheticAvailability(
            catalogue_enabled=state.get("enabled") is True,
            teacher_allowed=(
                state.get("allowed_teacher_username") == teacher_username
                and state.get("access_scope_ref") == access_scope_ref
                and resolved is not None
                and resolved[0] == source
            ),
            scenario_available=True,
            active_revision=current_revision if type(current_revision) is int else None,
        )

    async def read_synthetic_fixture(
        self,
        source: ExpectedFeedbackSource,
        *,
        teacher: SessionUserSchema,
    ) -> FeedbackRequest | None:
        async with self._client() as client:
            rows = await self._rows(client, "module4_synthetic_feedback_enrollments", {
                "assessment_id": f"eq.{source.assessment_id}",
                "question_id": f"eq.{source.question_id}",
                "answer_id": f"eq.{source.answer_id}",
                "script_code": f"eq.{source.script_code}",
                "rubric_id": f"eq.{source.rubric_id}",
                "rubric_version": f"eq.{source.rubric_version}",
                "transcript_version": f"eq.{source.transcript_version}",
                "limit": "10",
                "select": (
                    "scenario_id,revision,provenance_ref,approval_ref,access_scope_ref,"
                    "snapshot,enrollment_digest"
                ),
            })
        if len(rows) > 9:
            return None

        eligible: list[FeedbackRequest] = []
        for row in rows:
            snapshot_value = row.get("snapshot")
            if not isinstance(snapshot_value, dict):
                raise HTTPException(503, _UNAVAILABLE)
            try:
                enrollment = SyntheticEnrollment(
                    scenario_id=row.get("scenario_id"),
                    revision=row.get("revision"),
                    provenance_ref=row.get("provenance_ref"),
                    approval_ref=row.get("approval_ref"),
                    access_scope_ref=row.get("access_scope_ref"),
                    snapshot=FeedbackRequest.model_validate(snapshot_value),
                    enrollment_digest=row.get("enrollment_digest"),
                )
                catalogue = ImmutableSyntheticCatalogue(
                    (enrollment,),
                    access_policy=self._synthetic_availability,
                )
            except (TypeError, ValidationError, ValueError) as error:
                raise HTTPException(503, _UNAVAILABLE) from error

            fixture = await catalogue.read(source, teacher=teacher)
            if fixture is not None:
                eligible.append(fixture)
        return eligible[0] if len(eligible) == 1 else None
