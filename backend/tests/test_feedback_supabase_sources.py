"""Offline tests for the Supabase-backed synthetic feedback source adapter."""

import os
import unittest
from unittest.mock import patch

import httpx
from fastapi import HTTPException

from app.schemas.auth import SessionUserSchema
from app.services.feedback.api_dependencies import get_feedback_sources
from app.services.feedback.supabase_sources import SupabaseFeedbackSources
from test_feedback_generators import TEACHER_ID, make_controlled_synthetic_fixture, make_expected_source
from test_feedback_synthetic_registry import mixed_enrollment


TEACHER_DB_ID = "teacher-db-id"


class SupabaseFeedbackSourcesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.source = make_expected_source()
        self.fixture = make_controlled_synthetic_fixture()
        self.enrollment = mixed_enrollment()
        self.tables = {
            "app_users": [{
                "user_id": TEACHER_DB_ID,
                "username": TEACHER_ID,
                "role": "TEACHER",
                "is_active": True,
            }],
            "assessments": [{
                "assessment_id": self.source.assessment_id,
                "teacher_id": TEACHER_DB_ID,
            }],
            "questions": [{
                "question_id": "stored-q1",
                "assessment_id": self.source.assessment_id,
                "external_question_id": self.source.question_id,
            }],
            "rubrics": [{
                "question_id": "stored-q1",
                "rubric_id": self.source.rubric_id,
                "version": self.source.rubric_version,
                "approval_status": "APPROVED",
                "approved_snapshot": {"question": {"prompt": self.fixture.question_text}},
            }],
            "answers": [{
                "answer_id": self.source.answer_id,
                "script_id": "stored-script",
                "question_id": "stored-q1",
                "transcript_text": self.fixture.approved_transcript,
                "transcript_version": self.source.transcript_version,
                "approval_status": "APPROVED",
                "approved_by": TEACHER_DB_ID,
                "evidence_spans": [span.model_dump(mode="json") for span in self.fixture.evidence_spans],
                "review_flags": [],
            }],
            "scripts": [{
                "script_id": "stored-script",
                "assessment_id": self.source.assessment_id,
                "pseudonym_code": self.source.script_code,
                "upload_status": "EXTRACTED",
            }],
            "module4_synthetic_feedback_catalogue": [{
                "scenario_id": self.enrollment.scenario_id,
                "active_revision": self.enrollment.revision,
                "enabled": True,
                "access_scope_ref": self.enrollment.access_scope_ref,
                "allowed_teacher_username": TEACHER_ID,
            }],
            "module4_synthetic_feedback_enrollments": [{
                "scenario_id": self.enrollment.scenario_id,
                "revision": self.enrollment.revision,
                "assessment_id": self.source.assessment_id,
                "question_id": self.source.question_id,
                "answer_id": self.source.answer_id,
                "script_code": self.source.script_code,
                "rubric_id": self.source.rubric_id,
                "rubric_version": self.source.rubric_version,
                "transcript_version": self.source.transcript_version,
                "provenance_ref": self.enrollment.provenance_ref,
                "approval_ref": self.enrollment.approval_ref,
                "access_scope_ref": self.enrollment.access_scope_ref,
                "snapshot": self.enrollment.snapshot.model_dump(mode="json"),
                "enrollment_digest": self.enrollment.enrollment_digest,
            }],
        }
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self._respond))
        self.sources = SupabaseFeedbackSources(
            "https://supabase.example",
            "test-service-key",
            http_client=self.client,
        )
        self.teacher = SessionUserSchema(username=TEACHER_ID, displayName="Synthetic teacher", role="TEACHER")

    async def asyncTearDown(self):
        await self.client.aclose()

    def _respond(self, request: httpx.Request) -> httpx.Response:
        table = request.url.path.rsplit("/", 1)[-1]
        rows = list(self.tables.get(table, []))
        ignored = {"select", "order", "limit"}
        for key, value in request.url.params.multi_items():
            if key in ignored or not value.startswith("eq."):
                continue
            expected = value[3:]
            rows = [
                row for row in rows
                if str(row.get(key)).lower() == expected.lower()
            ]
        return httpx.Response(200, json=rows, request=request)

    async def test_resolves_current_owned_answer_and_approved_transcript(self):
        source = await self.sources.resolve_answer_scope(
            assessment_id=self.source.assessment_id,
            question_id=self.source.question_id,
            answer_id=self.source.answer_id,
            teacher_username=TEACHER_ID,
        )
        self.assertEqual(source, self.source)

        transcript = await self.sources.read_approved_transcript(source, teacher=self.teacher)
        self.assertEqual(transcript.text, self.fixture.approved_transcript)
        self.assertEqual(transcript.transcript_version, self.source.transcript_version)
        self.assertEqual(
            [span.span_id for span in transcript.evidence_spans],
            [span.span_id for span in self.fixture.evidence_spans],
        )

    async def test_legacy_evidence_ids_are_stable_and_blank_transcripts_are_not_approved(self):
        source = await self.sources.resolve_answer_scope(
            assessment_id=self.source.assessment_id,
            question_id=self.source.question_id,
            answer_id=self.source.answer_id,
            teacher_username=TEACHER_ID,
        )
        self.tables["answers"][0]["evidence_spans"][0].pop("span_id")
        transcript = await self.sources.read_approved_transcript(source, teacher=self.teacher)
        self.assertEqual(transcript.evidence_spans[0].span_id, f"{self.source.answer_id}:span:1")

        self.tables["answers"][0]["transcript_text"] = "  "
        self.assertIsNone(await self.sources.read_approved_transcript(source, teacher=self.teacher))

    async def test_scope_fails_closed_for_wrong_owner_unapproved_answer_or_pending_review(self):
        lookup = {
            "assessment_id": self.source.assessment_id,
            "question_id": self.source.question_id,
            "answer_id": self.source.answer_id,
            "teacher_username": TEACHER_ID,
        }
        self.tables["assessments"][0]["teacher_id"] = "another-teacher-id"
        self.assertIsNone(await self.sources.resolve_answer_scope(**lookup))

        self.tables["assessments"][0]["teacher_id"] = TEACHER_DB_ID
        self.tables["answers"][0]["approval_status"] = "PENDING"
        self.assertIsNone(await self.sources.resolve_answer_scope(**lookup))

        self.tables["answers"][0]["approval_status"] = "APPROVED"
        self.tables["answers"][0]["review_flags"] = [{"resolved": False}]
        self.assertIsNone(await self.sources.resolve_answer_scope(**lookup))

    async def test_only_active_owned_enrollment_can_supply_synthetic_fixture(self):
        fixture = await self.sources.read_synthetic_fixture(self.source, teacher=self.teacher)
        self.assertEqual(fixture, self.enrollment.snapshot)

        self.tables["module4_synthetic_feedback_catalogue"][0]["enabled"] = False
        self.assertIsNone(await self.sources.read_synthetic_fixture(self.source, teacher=self.teacher))

        self.tables["module4_synthetic_feedback_catalogue"][0]["enabled"] = True
        self.tables["module4_synthetic_feedback_catalogue"][0]["active_revision"] += 1
        self.assertIsNone(await self.sources.read_synthetic_fixture(self.source, teacher=self.teacher))

    async def test_synthetic_enrollment_digest_corruption_is_unavailable(self):
        self.tables["module4_synthetic_feedback_enrollments"][0]["enrollment_digest"] = "0" * 64
        with self.assertRaises(HTTPException) as raised:
            await self.sources.read_synthetic_fixture(self.source, teacher=self.teacher)
        self.assertEqual(raised.exception.status_code, 503)

    def test_provider_is_opt_in_and_requires_backend_supabase_credentials(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(get_feedback_sources())

        with patch.dict(os.environ, {"FEEDBACK_SYNTHETIC_REGISTRY_ENABLED": "true"}, clear=True):
            with self.assertRaises(HTTPException) as raised:
                get_feedback_sources()
        self.assertEqual(raised.exception.status_code, 503)

        configured = {
            "FEEDBACK_SYNTHETIC_REGISTRY_ENABLED": "true",
            "SUPABASE_URL": "https://supabase.example",
            "SUPABASE_SECRET_KEY": "test-service-key",
        }
        with patch.dict(os.environ, configured, clear=True):
            self.assertIsInstance(get_feedback_sources(), SupabaseFeedbackSources)

    async def test_supabase_errors_are_not_treated_as_missing_records(self):
        await self.client.aclose()
        self.client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(500, json={"message": "private backend detail"}, request=request)
            )
        )
        self.sources = SupabaseFeedbackSources(
            "https://supabase.example",
            "test-service-key",
            http_client=self.client,
        )
        with self.assertRaises(HTTPException) as raised:
            await self.sources.resolve_answer_scope(
                assessment_id=self.source.assessment_id,
                question_id=self.source.question_id,
                answer_id=self.source.answer_id,
                teacher_username=TEACHER_ID,
            )
        self.assertEqual(raised.exception.status_code, 503)
        self.assertNotIn("private backend detail", str(raised.exception.detail))


if __name__ == "__main__":
    unittest.main()
