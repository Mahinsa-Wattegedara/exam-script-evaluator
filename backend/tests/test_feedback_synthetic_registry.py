"""Offline registry, preparation and isolated route tests for fixed synthetic scenarios."""

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException

from app.routes.feedback import router
from app.schemas.auth import SessionUserSchema
from app.schemas.feedback import (
    AnswerEvidenceStatus,
    CriterionStatus,
    FeedbackRequest,
    InputProvenance,
    compute_feedback_input_fingerprint,
    evaluate_feedback_input_eligibility,
)
from app.schemas.feedback_api import FeedbackGenerationRequest
from app.services.feedback import api_dependencies as api
from app.services.feedback.api_errors import FeedbackAPIError as Error
from app.services.feedback.llm_client import FeedbackLLMRequestError
from app.services.feedback.service import FeedbackService
from app.services.feedback.synthetic_registry import (
    ImmutableSyntheticCatalogue,
    SyntheticAvailability,
    SyntheticEnrollment,
)
from test_feedback_api import ENDPOINT, ControlledRouteOriginals, PausingProvider, request_body
import test_feedback_generators as fixtures
import test_feedback_llm as llm_fixtures


MIXED_DIGEST = "7c36e9d4abcafdc534509e62a58c17c835f55f70c504169a01be92a8153c93a7"
ALTERNATE_DIGEST = "9e7adb08086489994804ed5019d99acbfb71bc484c03127d28ea49d0e70f47d3"
MIXED_MARKS = (Decimal("2"), Decimal("0.5"), Decimal("0"))


def teacher(username=fixtures.TEACHER_ID, role="TEACHER"):
    return SessionUserSchema(username=username, displayName="Controlled synthetic teacher", role=role)


def mixed_enrollment():
    return SyntheticEnrollment(
        scenario_id="mixed-offline",
        revision=1,
        provenance_ref="controlled-test-provenance",
        approval_ref="controlled-test-review",
        access_scope_ref="controlled-test-scope",
        snapshot=fixtures.make_controlled_synthetic_fixture("mixed"),
        enrollment_digest=MIXED_DIGEST,
    )


def alternate_snapshot():
    # Separately defined as a controlled fixture. No public payload enters this builder.
    data = fixtures.make_request_data("mixed")
    data["criteria"][0].update(status=CriterionStatus.PARTIAL, awarded_marks=Decimal("0.5"))
    data["criteria"][1]["awarded_marks"] = Decimal("2")
    return FeedbackRequest.model_validate(data)


def selection(snapshot):
    # Client projection takes place only after enrollment has been independently created.
    return deepcopy(request_body(snapshot))


def alternate_body(body):
    changed = deepcopy(body)
    changed["criteria"][0].update(status="PARTIAL", awarded_marks="0.5")
    changed["criteria"][1]["awarded_marks"] = "2"
    changed.pop("input_fingerprint")
    return changed


def transcript_for(snapshot):
    return api.ApprovedFeedbackTranscript(
        assessment_id=snapshot.assessment_id,
        question_id=snapshot.question_id,
        answer_id=snapshot.answer_id,
        script_code=snapshot.script_code,
        transcript_version=snapshot.transcript_version,
        status=snapshot.answer_evidence_status,
        text=snapshot.approved_transcript,
        evidence_spans=tuple(span.model_copy(deep=True) for span in snapshot.evidence_spans),
    )


class ControlledAccess:
    """Test-only authority. Public generation requests cannot change its facts."""

    def __init__(self, source, enrollment):
        self.source = source
        self.scenario_id = enrollment.scenario_id
        self.scope_ref = enrollment.access_scope_ref
        self.allowed_teacher = fixtures.TEACHER_ID
        self.enabled = True
        self.available = True
        self.revision = enrollment.revision
        self.calls = []

    async def __call__(self, *, teacher_username, source, scenario_id, access_scope_ref):
        self.calls.append((teacher_username, source.model_copy(), scenario_id, access_scope_ref))
        permits = (
            teacher_username == self.allowed_teacher
            and source == self.source
            and scenario_id == self.scenario_id
            and access_scope_ref == self.scope_ref
        )
        return SyntheticAvailability(self.enabled, permits, self.available, self.revision)


class SyntheticCatalogueTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.record = mixed_enrollment()
        self.source = fixtures.make_expected_source()
        self.policy = ControlledAccess(self.source, self.record)

    def catalogue(self, *records):
        return ImmutableSyntheticCatalogue(records or (self.record,), access_policy=self.policy)

    async def test_accepted_enrollment_and_optional_digest_retain_exact_snapshot(self):
        self.assertEqual(fixtures.GOLDEN_V1_SHA256, "b079afbb3d37df4c91efeb51fa799be98e52593eab0c8cac33aa8a31da3fcd91")
        self.assertEqual(compute_feedback_input_fingerprint(self.record.snapshot), MIXED_DIGEST)
        for supplied in (None, MIXED_DIGEST):
            with self.subTest(supplied=supplied):
                snapshot = self.record.snapshot.model_copy(update={"input_fingerprint": supplied})
                catalogue = self.catalogue(replace(self.record, snapshot=snapshot))
                result = await catalogue.read(self.source, teacher=teacher())
                self.assertEqual(compute_feedback_input_fingerprint(result), MIXED_DIGEST)
                self.assertEqual(result.input_fingerprint, supplied)
                self.assertEqual(tuple(row.awarded_marks for row in result.criteria), MIXED_MARKS)
                self.assertEqual([span.span_id for span in result.evidence_spans], ["span-c1", "span-c2"])

        # Detached storage preserves Decimal values beyond a binary float projection.
        # This record is a distinct offline scenario, never an approved-rubric read.
        precise = Decimal("0.50000000000000001")
        data = fixtures.make_request_data("mixed")
        data["answer_id"] = "demo-exact-storage"
        data["criteria"][1]["awarded_marks"] = precise
        data["criteria"][1]["allowed_partial_marks"][0] = precise
        snapshot = FeedbackRequest.model_validate(data)
        exact_source = fixtures.make_expected_source(answer_id=snapshot.answer_id)
        digest = compute_feedback_input_fingerprint(snapshot)
        self.assertNotEqual(digest, MIXED_DIGEST)
        exact_record = replace(self.record, scenario_id="exact-storage", snapshot=snapshot, enrollment_digest=digest)
        policy = ControlledAccess(exact_source, exact_record)
        catalogue = ImmutableSyntheticCatalogue((exact_record,), access_policy=policy)
        result = await catalogue.read(exact_source, teacher=teacher())
        self.assertEqual(result.criteria[1].awarded_marks, precise)
        self.assertEqual(result.criteria[1].allowed_partial_marks[0], precise)
        self.assertEqual(compute_feedback_input_fingerprint(result), digest)

    def test_construct_rejects_missing_or_malformed_trusted_metadata(self):
        for field in ("scenario_id", "approval_ref", "provenance_ref", "access_scope_ref"):
            for value in ("", " padded", "two words", None):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    self.catalogue(replace(self.record, **{field: value}))
        for revision in (0, -1, True, "1"):
            with self.subTest(revision=revision), self.assertRaises(ValueError):
                self.catalogue(replace(self.record, revision=revision))
        with self.assertRaises(ValueError):
            ImmutableSyntheticCatalogue((self.record,), access_policy=None)
        with self.assertRaises(ValueError):
            self.catalogue(selection(self.record.snapshot))

    def test_construct_rejects_invalid_or_conflicting_enrollment_digests(self):
        for digest in (None, "", "z" * 64, "A" * 64, "a" * 63, "0" * 64):
            with self.subTest(digest=digest), self.assertRaises(ValueError):
                self.catalogue(replace(self.record, enrollment_digest=digest))
        snapshot = self.record.snapshot.model_copy(update={"input_fingerprint": "0" * 64})
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.catalogue(replace(self.record, snapshot=snapshot))

    def test_construct_rejects_ineligible_evidence_provenance_and_nested_values(self):
        fixtures_to_reject = [
            fixtures.make_synthetic_request(provenance=InputProvenance.SERVER_VERIFIED),
            *(
                fixtures.make_synthetic_request(
                    answer_evidence_status=status, approved_transcript="", transcript_version=None,
                )
                for status in (
                    AnswerEvidenceStatus.TRANSCRIPT_MISSING, AnswerEvidenceStatus.OCR_FAILED,
                    AnswerEvidenceStatus.NOT_ATTEMPTED, AnswerEvidenceStatus.NEEDS_REVIEW,
                )
            ),
            self.record.snapshot.model_copy(update={"transcript_version": None}),
        ]
        fixtures_to_reject.append(self.record.snapshot.model_copy(update={"answer_id": "malformed id"}))
        for snapshot in fixtures_to_reject:
            with self.subTest(status=snapshot.answer_evidence_status), self.assertRaises(ValueError):
                self.catalogue(replace(self.record, snapshot=snapshot))
        for mutation in (
            lambda snapshot: setattr(snapshot.criteria[0], "awarded_marks", Decimal("3")),
            lambda snapshot: snapshot.criteria[1].allowed_partial_marks.clear(),
            lambda snapshot: snapshot.criteria[0].evidence_span_ids.append("unknown"),
            lambda snapshot: snapshot.evidence_spans.append(snapshot.evidence_spans[0]),
            lambda snapshot: snapshot.criteria.append(snapshot.criteria[0]),
        ):
            altered = self.record.snapshot.model_copy(deep=True)
            mutation(altered)
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                self.catalogue(replace(self.record, snapshot=altered))

    def test_construct_rejects_duplicate_sources_and_scenario_identity(self):
        alternate = replace(
            self.record, scenario_id="also-mixed", revision=2,
            snapshot=alternate_snapshot(), enrollment_digest=ALTERNATE_DIGEST,
        )
        with self.assertRaisesRegex(ValueError, "unique"):
            self.catalogue(self.record, alternate)
        with self.assertRaisesRegex(ValueError, "unique"):
            self.catalogue(self.record, self.record)
        other = FeedbackRequest.model_validate(
            self.record.snapshot.model_dump() | {"answer_id": "separate-synthetic-answer"}
        )
        with self.assertRaisesRegex(ValueError, "unique"):
            self.catalogue(self.record, replace(
                self.record, snapshot=other, enrollment_digest=compute_feedback_input_fingerprint(other),
            ))

    async def test_all_seven_key_fields_must_match_independently(self):
        catalogue = self.catalogue()
        self.assertIsNotNone(await catalogue.read(self.source, teacher=teacher()))
        for field in self.source.model_dump():
            value = getattr(self.source, field)
            wrong = self.source.model_copy(update={field: value + 1 if isinstance(value, int) else "demo-other"})
            with self.subTest(field=field):
                self.assertIsNone(await catalogue.read(wrong, teacher=teacher()))
        for value in (None, self.source.model_copy(update={"transcript_version": None}),
                      self.source.model_copy(update={"answer_id": " " + self.source.answer_id})):
            self.assertIsNone(await catalogue.read(value, teacher=teacher()))
        self.assertEqual(len(self.policy.calls), 1)

    async def test_current_authorization_and_availability_are_required_on_every_read(self):
        catalogue = self.catalogue()
        for identity in (None, teacher(role="STUDENT"), teacher(" synthetic-teacher")):
            self.assertIsNone(await catalogue.read(self.source, teacher=identity))
        self.assertEqual(self.policy.calls, [])
        self.assertIsNone(await catalogue.read(self.source, teacher=teacher("other-synthetic-teacher")))
        self.assertIsNotNone(await catalogue.read(self.source, teacher=teacher()))
        for field, denial in (("enabled", False), ("available", False), ("revision", None),
                              ("revision", 2), ("allowed_teacher", "different")):
            with self.subTest(field=field), patch.object(self.policy, field, denial):
                self.assertIsNone(await catalogue.read(self.source, teacher=teacher()))
        self.assertEqual(len(self.policy.calls), 7)

    async def test_invalid_policy_result_fails_closed_and_faults_and_cancellation_propagate(self):
        for invalid in (None, True, SyntheticAvailability(True, True, True, True),
                        SyntheticAvailability(True, 1, True, 1)):
            policy = AsyncMock(return_value=invalid)
            registry = ImmutableSyntheticCatalogue((self.record,), access_policy=policy)
            with self.subTest(invalid=invalid):
                self.assertIsNone(await registry.read(self.source, teacher=teacher()))
        for fault in (TimeoutError, RuntimeError, asyncio.CancelledError):
            policy = AsyncMock(side_effect=fault)
            registry = ImmutableSyntheticCatalogue((self.record,), access_policy=policy)
            with self.subTest(fault=fault), self.assertRaises(fault):
                await registry.read(self.source, teacher=teacher())

    async def test_input_and_returned_nested_mutations_do_not_change_enrollment(self):
        catalogue = self.catalogue()
        original = self.record.snapshot
        original.criteria[0].awarded_marks = Decimal("0")
        original.criteria[1].allowed_partial_marks.clear()
        original.criteria[0].evidence_span_ids.clear()
        original.evidence_spans[0].text = "Changed external input."
        result = await catalogue.read(self.source, teacher=teacher())
        self.assertEqual(compute_feedback_input_fingerprint(result), MIXED_DIGEST)
        result.criteria[0].description = "Changed returned criterion."
        result.criteria[1].allowed_partial_marks.append(Decimal("0.75"))
        result.criteria[0].evidence_span_ids.clear()
        result.evidence_spans[0].text = "Changed returned evidence."
        next_read = await catalogue.read(self.source, teacher=teacher())
        self.assertEqual(compute_feedback_input_fingerprint(next_read), MIXED_DIGEST)
        self.assertIsNot(result.criteria[0], next_read.criteria[0])
        self.assertIsNot(result.criteria[1].allowed_partial_marks, next_read.criteria[1].allowed_partial_marks)
        self.assertIsNot(result.criteria[0].evidence_span_ids, next_read.criteria[0].evidence_span_ids)
        self.assertIsNot(result.evidence_spans[0], next_read.evidence_spans[0])

    async def test_lookup_revalidates_stored_content_and_index_binding(self):
        catalogue = self.catalogue()
        stored = next(iter(catalogue._records.values()))
        changed = self.record.snapshot.model_copy(update={"answer_id": "substituted"})
        for blob, digest in (
            ("{", MIXED_DIGEST),
            (alternate_snapshot().model_dump_json(), MIXED_DIGEST),
            (changed.model_dump_json(), compute_feedback_input_fingerprint(changed)),
        ):
            with self.subTest(blob=blob[:10]):
                # Bypass the frozen internal representation to simulate storage corruption.
                object.__setattr__(stored, "snapshot_json", blob)
                object.__setattr__(stored, "enrollment_digest", digest)
                self.assertIsNone(await catalogue.read(self.source, teacher=teacher()))


class RegistryBackedSources:
    """One controlled adapter per verified request. No public body is stored."""

    def __init__(self, authority, verified_teacher):
        self.authority = authority
        self.teacher = verified_teacher

    async def resolve_answer_scope(self, *, assessment_id, question_id, answer_id, teacher_username):
        scope = self.authority.source
        if (
            teacher_username != self.teacher.username
            or teacher_username not in self.authority.resource_users
            or scope is None
            or (assessment_id, question_id, answer_id) != (scope.assessment_id, scope.question_id, scope.answer_id)
        ):
            return None
        return scope.model_copy()

    async def read_approved_transcript(self, source, *, teacher):
        if (
            teacher.username != self.teacher.username
            or self.teacher.username not in self.authority.resource_users
            or source != self.authority.source
        ):
            return None
        transcript = self.authority.transcript
        return transcript.model_copy(deep=True) if transcript is not None else None

    async def read_synthetic_fixture(self, source, *, teacher):
        return await self.authority.registry.read(source, teacher=teacher)


class OfflineRegistryHarness:
    def __init__(self, *, blank=False):
        self.record = mixed_enrollment()
        self.source = fixtures.make_expected_source()
        if blank:
            data = fixtures.make_request_data(
                "missing", answer_evidence_status=AnswerEvidenceStatus.CONFIRMED_BLANK, approved_transcript="",
            )
            snapshot = FeedbackRequest.model_validate(data | {"answer_id": "demo-separate-blank"})
            self.source = fixtures.make_expected_source(answer_id=snapshot.answer_id)
            self.record = replace(
                self.record, scenario_id="blank-offline", snapshot=snapshot,
                enrollment_digest=compute_feedback_input_fingerprint(snapshot),
            )
        self.rubric = fixtures.make_approved_rubric()
        self.transcript = transcript_for(self.record.snapshot)
        self.policy = ControlledAccess(self.source, self.record)
        self.registry = ImmutableSyntheticCatalogue((self.record,), access_policy=self.policy)
        # The public projection is created after both independent sources and enrollment.
        self.body = selection(self.record.snapshot)
        self.primary = teacher()
        self.other = teacher("synthetic-other")
        self.resource_users = {self.primary.username}
        self.provider = None
        self.service_opens = 0
        self.service_calls = []
        self.adapters = []

        async def verified(authorization: str | None = Header(default=None)):
            accounts = {"Bearer controlled-primary": self.primary, "Bearer controlled-other": self.other}
            actor = accounts.get(authorization)
            if actor is None:
                raise Error.AUTHENTICATION_REQUIRED.exception()
            return actor

        async def sources(actor: SessionUserSchema = Depends(verified)):
            return self.make_sources(actor)

        self.app = FastAPI()
        self.app.include_router(router)
        self.app.dependency_overrides.update({
            api.require_feedback_teacher: verified,
            api.get_feedback_sources: sources,
            api.get_feedback_rubric_repository: lambda: self.open_rubric,
            api.get_feedback_service: lambda: self.open_service,
        })

        def original_fixture(username):
            if (
                username not in self.resource_users or username != self.policy.allowed_teacher
                or self.policy.enabled is not True or self.policy.available is not True
                or self.policy.revision != self.record.revision
            ):
                return None
            return self.source, self.record.snapshot

        # This harness exercises generation; its explicit unavailable edit reader stays unavailable.
        ControlledRouteOriginals(self.app, original_fixture, verified=verified, edit_reader=lambda: None)

    def make_sources(self, actor):
        adapter = RegistryBackedSources(self, actor)
        self.adapters.append(adapter)
        return adapter

    async def read(self, assessment_id, question_id, username, *, latest):
        if not latest:
            raise AssertionError("Expected the owned latest approved rubric lookup.")
        if username not in self.resource_users or (assessment_id, question_id) != (
            self.rubric.assessmentId, self.rubric.questionId,
        ):
            raise HTTPException(404, "controlled upstream scope rejection")
        return [self.rubric.model_copy(deep=True)]

    @asynccontextmanager
    async def open_rubric(self):
        # Implements the installed contract with independently supplied test facts.
        yield self

    @asynccontextmanager
    async def open_service(self):
        self.service_opens += 1
        service = (
            FeedbackService()
            if self.provider is None
            else FeedbackService(mode="llm", llm_client=self.provider)
        )
        with patch.object(service, "generate", wraps=service.generate) as generate:
            self.service_calls.append(generate)
            yield service

    async def prepare(self, *, body=None, adapter=None, refresh_of=None):
        return await api.prepare_feedback(
            FeedbackGenerationRequest.model_validate(self.body if body is None else body),
            self.primary, adapter or self.make_sources(self.primary), self.open_rubric,
            refresh_of=refresh_of,
        )

    async def post(self, *, body=None, endpoint=ENDPOINT, principal="primary", raise_app_exceptions=True):
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=raise_app_exceptions)
        async with httpx.AsyncClient(transport=transport, base_url="http://offline.test", trust_env=False) as client:
            return await client.post(
                endpoint, json=self.body if body is None else body,
                headers={"Authorization": "Bearer controlled-" + principal},
            )

    def replace_decisions(self):
        # This is an independent authority action used only in race tests.
        enrolled = replace(
            self.record, revision=2, snapshot=alternate_snapshot(), enrollment_digest=ALTERNATE_DIGEST,
        )
        self.policy.revision = enrolled.revision
        self.registry = ImmutableSyntheticCatalogue((enrolled,), access_policy=self.policy)


class RegistryIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def assert_denied(self, response, error):
        self.assertEqual(response.status_code, error.value[0], response.text)
        self.assertEqual(response.json(), {"detail": error.value[1]})

    async def expect_prepare_error(self, harness, error, **kwargs):
        with self.assertRaises(HTTPException) as raised:
            await harness.prepare(**kwargs)
        self.assertEqual(
            (raised.exception.status_code, raised.exception.detail), error.value,
        )

    async def test_actual_prepare_returns_only_the_independent_mixed_snapshot(self):
        h = OfflineRegistryHarness()
        adapter = h.make_sources(h.primary)
        prepared = await h.prepare(adapter=adapter)
        self.assertIsInstance(prepared, api.PreparedFeedback)
        self.assertEqual(prepared.expected_source, h.source)
        self.assertEqual(prepared.controlled_synthetic_fixture, h.record.snapshot)
        self.assertIsNot(prepared.controlled_synthetic_fixture, h.record.snapshot)
        self.assertEqual(prepared.input_fingerprint, MIXED_DIGEST)
        self.assertEqual(tuple(row.awarded_marks for row in prepared.request.criteria), MIXED_MARKS)
        self.assertEqual(prepared.request.total_awarded_marks, Decimal("2.5"))
        self.assertEqual(prepared.request.total_max_marks, Decimal("10"))
        eligible = evaluate_feedback_input_eligibility(
            prepared.request, access_context=prepared.access_context, expected_source=prepared.expected_source,
            expected_approved_rubric=prepared.expected_approved_rubric,
            controlled_synthetic_fixture=prepared.controlled_synthetic_fixture,
        )
        self.assertTrue(eligible.eligible and eligible.synthetic_only)
        self.assertFalse(eligible.real_publication_allowed)
        refreshed = await h.prepare(adapter=adapter, refresh_of=prepared)
        self.assertEqual(refreshed.input_fingerprint, MIXED_DIGEST)
        self.assertEqual([call[0] for call in h.policy.calls], [h.primary.username] * 2)
        self.assertEqual(h.service_opens, 0)

    async def test_valid_but_different_same_total_marks_cannot_change_enrollment(self):
        alternate = alternate_snapshot()
        self.assertEqual(alternate.total_awarded_marks, Decimal("2.5"))
        self.assertEqual(compute_feedback_input_fingerprint(alternate), ALTERNATE_DIGEST)
        self.assertNotEqual(ALTERNATE_DIGEST, MIXED_DIGEST)
        h = OfflineRegistryHarness()
        body = alternate_body(h.body)
        same_total_projection = selection(alternate)
        self.assertEqual(body["criteria"], same_total_projection["criteria"])
        await self.expect_prepare_error(h, Error.SYNTHETIC_ONLY, body=body)
        self.assert_denied(await h.post(body=body), Error.SYNTHETIC_ONLY)
        current = await h.registry.read(h.source, teacher=h.primary)
        self.assertEqual(compute_feedback_input_fingerprint(current), MIXED_DIGEST)
        self.assertEqual(tuple(row.awarded_marks for row in current.criteria), MIXED_MARKS)
        self.assertEqual(h.service_opens, 0)

    async def test_distinct_explicit_blank_is_eligible_only_with_zero_awards(self):
        h = OfflineRegistryHarness(blank=True)
        prepared = await h.prepare()
        self.assertNotEqual(prepared.expected_source.answer_id, fixtures.ANSWER_ID)
        self.assertIs(prepared.request.answer_evidence_status, AnswerEvidenceStatus.CONFIRMED_BLANK)
        self.assertEqual(prepared.request.approved_transcript, "")
        self.assertEqual(prepared.request.evidence_spans, [])
        self.assertTrue(all(
            row.status is CriterionStatus.MISSING and row.awarded_marks == 0 and not row.evidence_span_ids
            for row in prepared.request.criteria
        ))
        response = await h.post()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "validated_candidate")
        invalid = deepcopy(h.body)
        invalid["criteria"][0].update(status="COVERED", awarded_marks="2")
        self.assert_denied(await h.post(body=invalid), Error.INVALID_SELECTION)
        self.assertEqual(h.service_opens, 1)

    async def test_preparation_refuses_independent_scope_and_transcript_failures(self):
        for label, error in (
            ("absent scope", Error.ANSWER_INACCESSIBLE),
            ("absent transcript", Error.EVIDENCE_UNAVAILABLE),
            ("unapproved transcript", Error.EVIDENCE_UNAVAILABLE),
            ("stale version", Error.TRANSCRIPT_STALE),
            ("wrong script", Error.ANSWER_INACCESSIBLE),
        ):
            with self.subTest(label=label):
                h = OfflineRegistryHarness()
                if label == "absent scope":
                    h.source = None
                elif label == "absent transcript":
                    h.transcript = None
                elif label == "unapproved transcript":
                    h.transcript = h.transcript.model_copy(update={"status": AnswerEvidenceStatus.NEEDS_REVIEW})
                elif label == "stale version":
                    h.transcript = h.transcript.model_copy(update={"transcript_version": 1})
                else:
                    h.transcript = h.transcript.model_copy(update={"script_code": "unrelated"})
                await self.expect_prepare_error(h, error)
                self.assertEqual(h.service_opens, 0)

    async def test_actual_prepare_refresh_rechecks_policy_and_all_other_sources(self):
        for name, error, policy_reads in (
            ("withdrawn", Error.FIXTURE_UNAVAILABLE, 2),
            ("teacher access", Error.FIXTURE_UNAVAILABLE, 2),
            ("absent fixture", Error.FIXTURE_UNAVAILABLE, 1),
            ("decisions", Error.FIXTURE_CHANGED, 2),
            ("scope", Error.ANSWER_INACCESSIBLE, 1),
            ("rubric", Error.RUBRIC_CHANGED, 1),
            ("transcript", Error.SNAPSHOT_CHANGED, 2),
            ("evidence", Error.SNAPSHOT_CHANGED, 2),
            ("timeout", Error.SOURCES_UNAVAILABLE, 1),
        ):
            with self.subTest(name=name):
                h = OfflineRegistryHarness()
                adapter = h.make_sources(h.primary)
                prepared = await h.prepare(adapter=adapter)
                if name == "withdrawn":
                    h.policy.available = False
                elif name == "teacher access":
                    h.policy.allowed_teacher = h.other.username
                elif name == "absent fixture":
                    h.registry = ImmutableSyntheticCatalogue((), access_policy=h.policy)
                elif name == "decisions":
                    h.replace_decisions()
                elif name == "scope":
                    h.source = h.source.model_copy(update={"script_code": "previously-unrelated"})
                elif name == "rubric":
                    h.rubric.question.modelAnswerText = "Separately changed approved rubric text."
                elif name == "transcript":
                    h.transcript = h.transcript.model_copy(update={"text": "Changed independently."})
                elif name == "evidence":
                    h.transcript.evidence_spans[0].text = "Changed at the same version."
                else:
                    h.registry = ImmutableSyntheticCatalogue((h.record,), access_policy=AsyncMock(side_effect=TimeoutError))
                await self.expect_prepare_error(h, error, adapter=adapter, refresh_of=prepared)
                self.assertEqual(len(h.policy.calls), policy_reads)
                self.assertEqual(h.service_opens, 0)

    async def test_actual_route_checks_template_llm_and_fallback_with_registry_refresh(self):
        for provider, status, source in (
            (None, "validated_candidate", "template"),
            (llm_fixtures.FakeClient(), "validated_candidate", "llm_api"),
            (llm_fixtures.FakeClient(FeedbackLLMRequestError(503)), "validated_fallback", "template"),
        ):
            with self.subTest(status=status, source=source):
                h = OfflineRegistryHarness()
                h.provider = provider
                response = await h.post()
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()
                self.assertEqual(result["status"], status)
                self.assertEqual(result["returned_source"], source)
                self.assertFalse(result["real_publication_allowed"])
                self.assertTrue(result["requires_teacher_review"])
                self.assertEqual(result["input_fingerprint"], MIXED_DIGEST)
                self.assertEqual(h.service_opens, 1)
                self.assertEqual(len(h.adapters), 1)
                self.assertEqual(len(h.policy.calls), 3)
                h.service_calls[0].assert_awaited_once()
                if provider:
                    self.assertEqual(len(provider.calls), 1)

    async def test_initial_denials_never_open_service_or_invoke_provider(self):
        for condition, error in (
            ("absent enrollment", Error.FIXTURE_UNAVAILABLE),
            ("disabled", Error.FIXTURE_UNAVAILABLE),
            ("unavailable policy", Error.FIXTURE_UNAVAILABLE),
            ("timeout", Error.SOURCES_UNAVAILABLE),
            ("foreign teacher", Error.RUBRIC_INACCESSIBLE),
            ("invalid award", Error.INVALID_SELECTION),
            ("missing criterion", Error.INCOMPLETE_SELECTION),
            ("unknown criterion", Error.INCOMPLETE_SELECTION),
            ("partial equals maximum", Error.INVALID_SELECTION),
            ("wrong digest", Error.INPUT_FINGERPRINT_STALE),
        ):
            with self.subTest(condition=condition):
                h = OfflineRegistryHarness()
                h.provider = llm_fixtures.FakeClient()
                body = deepcopy(h.body)
                principal = "primary"
                if condition == "absent enrollment":
                    h.registry = ImmutableSyntheticCatalogue((), access_policy=h.policy)
                elif condition == "disabled":
                    h.policy.enabled = False
                elif condition == "unavailable policy":
                    h.registry = ImmutableSyntheticCatalogue((h.record,), access_policy=AsyncMock(return_value=None))
                elif condition == "timeout":
                    h.registry = ImmutableSyntheticCatalogue((h.record,), access_policy=AsyncMock(
                        side_effect=TimeoutError("private upstream marker"),
                    ))
                elif condition == "foreign teacher":
                    principal = "other"
                elif condition == "invalid award":
                    body["criteria"][1]["awarded_marks"] = "0.50000000000000001"
                elif condition == "missing criterion":
                    body["criteria"].pop()
                elif condition == "unknown criterion":
                    body["criteria"][2]["criterion_id"] = "unknown"
                elif condition == "partial equals maximum":
                    body["criteria"][1]["awarded_marks"] = "3"
                else:
                    body["input_fingerprint"] = "0" * 64
                self.assert_denied(await h.post(body=body, principal=principal), error)
                self.assertEqual(h.service_opens, 0)
                self.assertEqual(h.service_calls, [])
                self.assertEqual(h.provider.calls, [])

    async def test_policy_programming_error_is_not_mapped_to_a_candidate_or_fallback(self):
        h = OfflineRegistryHarness()
        h.provider = llm_fixtures.FakeClient()
        h.registry = ImmutableSyntheticCatalogue((h.record,), access_policy=AsyncMock(
            side_effect=RuntimeError("controlled private programming error"),
        ))
        response = await h.post(raise_app_exceptions=False)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.text, "Internal Server Error")
        self.assertEqual(h.service_opens, 0)
        self.assertEqual(h.provider.calls, [])

    async def test_overlapping_requests_use_their_own_verified_teacher_context(self):
        h = OfflineRegistryHarness()
        h.resource_users.add(h.other.username)
        entered = asyncio.Event()
        resume = asyncio.Event()

        async def overlap(**kwargs):
            if kwargs["teacher_username"] == h.primary.username:
                entered.set()
                await resume.wait()
            return await h.policy(**kwargs)

        h.registry = ImmutableSyntheticCatalogue((h.record,), access_policy=overlap)
        primary_request = asyncio.create_task(h.post())
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            denied = await asyncio.wait_for(h.post(principal="other"), timeout=5)
            self.assert_denied(denied, Error.FIXTURE_UNAVAILABLE)
            self.assertEqual(h.service_opens, 0)
            resume.set()
            allowed = await asyncio.wait_for(primary_request, timeout=5)
        finally:
            resume.set()
            if not primary_request.done():
                primary_request.cancel()
                await asyncio.gather(primary_request, return_exceptions=True)
        self.assertEqual(allowed.status_code, 200, allowed.text)
        self.assertEqual([a.teacher.username for a in h.adapters], [h.primary.username, h.other.username])
        self.assertEqual([call[0] for call in h.policy.calls], [h.other.username, h.primary.username, h.primary.username, h.primary.username])
        self.assertEqual(h.service_opens, 1)

    async def generate_with_change(self, h, change):
        h.provider = PausingProvider(llm_fixtures.FINAL)
        task = asyncio.create_task(h.post())
        try:
            await asyncio.wait_for(h.provider.started.wait(), timeout=5)
            self.assertEqual(h.service_opens, 1)
            self.assertEqual(len(h.policy.calls), 1)
            change()
            h.provider.resume.set()
            response = await asyncio.wait_for(task, timeout=5)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(h.provider.invocations, 1)
        self.assertEqual(len(h.provider.calls), 1)
        h.service_calls[0].assert_awaited_once()
        return response

    async def test_observed_withdrawal_during_generation_discards_checked_candidate(self):
        h = OfflineRegistryHarness()
        response = await self.generate_with_change(h, lambda: setattr(h.policy, "available", False))
        self.assert_denied(response, Error.FIXTURE_UNAVAILABLE)
        self.assertEqual(len(h.policy.calls), 2)

    async def test_observed_source_and_marking_changes_discard_checked_candidate(self):
        for name, error in (("decisions", Error.FIXTURE_CHANGED), ("evidence", Error.SNAPSHOT_CHANGED),
                            ("ownership", Error.RUBRIC_INACCESSIBLE)):
            with self.subTest(name=name):
                h = OfflineRegistryHarness()

                def change():
                    if name == "decisions":
                        h.replace_decisions()
                    elif name == "evidence":
                        h.transcript.evidence_spans[0].text = "Changed during provider work."
                    else:
                        h.resource_users.clear()

                response = await self.generate_with_change(h, change)
                self.assert_denied(response, error)
                self.assertEqual(len(h.policy.calls), 1 if name == "ownership" else 2)

    async def test_unobserved_withdrawal_and_reinstatement_is_outside_current_content_guarantee(self):
        h = OfflineRegistryHarness()

        def change():
            h.policy.available = False
            h.policy.available = True

        response = await self.generate_with_change(h, change)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["input_fingerprint"], MIXED_DIGEST)
        self.assertEqual(len(h.policy.calls), 3)

    async def test_installed_factories_remain_unwired_and_edit_requires_original_reader(self):
        self.assertIsNone(api.get_feedback_sources())
        self.assertIsNone(api.get_feedback_original_reader())
        h = OfflineRegistryHarness()
        body = h.body | {
            "original_content_fingerprint": "0" * 64, "edited_text": "Controlled offline edit.",
            "criterion_ids": ["C1", "C2", "C3"], "evidence_span_ids": [],
        }
        response = await h.post(body=body, endpoint=ENDPOINT.removesuffix("/generate") + "/validate")
        self.assert_denied(response, Error.ORIGINAL_READER_UNAVAILABLE)
        self.assertEqual(h.service_opens, 0)
        self.assertEqual(h.policy.calls, [])
