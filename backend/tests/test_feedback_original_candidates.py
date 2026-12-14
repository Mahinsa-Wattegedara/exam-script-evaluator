"""Offline tests of proposed original issuance, with a test-only backing authority."""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app.schemas.feedback import FeedbackDraftStatus, GenerationSource
from app.schemas.feedback_api import FeedbackEditValidationRequest
from app.services.feedback import api_dependencies as api
from app.services.feedback.api_errors import FeedbackAPIError as Error
from app.services.feedback.llm_client import FeedbackLLMRequestError
from app.services.feedback.original_candidates import (
    CheckedGeneration, CreateResult, CreateStatus, OriginalCandidates,
    OriginalIssuanceError, OriginalRecord, OriginalWriteFailed, OriginalWriteUncertain,
)
from app.services.feedback.service import FeedbackService, FeedbackServiceStatus
from app.services.feedback.validation import (
    compute_edited_feedback_content_fingerprint, compute_original_feedback_content_fingerprint,
    validate_edited_feedback,
)
from test_feedback_edit_api import PROSE
from test_feedback_llm import FakeClient, FINAL
from test_feedback_synthetic_registry import OfflineRegistryHarness


LIFETIME = timedelta(minutes=3)  # A deterministic test input, not a runtime policy.
GENERATED = datetime(2026, 1, 2, 3, 4, 5, 123456, tzinfo=timezone(timedelta(hours=5, minutes=30)))
FIRST_COMMIT = GENERATED.astimezone(timezone.utc) + timedelta(seconds=10)


class Clock:
    def __init__(self):
        self.value = FIRST_COMMIT

    def __call__(self):
        return self.value


class Gate:
    def __init__(self):
        self.entered = asyncio.Event()
        self.resume = asyncio.Event()

    async def wait(self):
        self.entered.set()
        await self.resume.wait()

    async def reached(self):
        await asyncio.wait_for(self.entered.wait(), timeout=5)


class MemoryBacking:
    """Test-only exact-key store. The conditional creation has no await inside the mutation."""

    def __init__(self):
        self.records = {}
        self.creates = 0
        self.writes = 0
        self.reads = 0
        self.before_create = None
        self.after_create = None
        self.before_read = None
        self.create_fault = None
        self.ack_fault = None
        self.read_fault = None
        self.ack_override = None
        self.read_override = None

    async def create_if_absent(self, identity, draft_json, *, lifetime, clock):
        self.creates += 1
        if self.before_create:
            await self.before_create.wait()
        if self.create_fault:
            raise self.create_fault
        existing = self.records.get(identity)
        if existing is None:
            committed = clock()
            existing = OriginalRecord(identity, draft_json, committed, committed + lifetime)
            self.records[identity] = existing
            self.writes += 1
            status = CreateStatus.CREATED
        else:
            status = CreateStatus.EXISTING if existing.draft_json == draft_json else CreateStatus.CONFLICT
        if self.after_create and status is CreateStatus.CREATED:
            await self.after_create.wait()
        if self.ack_fault:
            raise self.ack_fault
        if self.ack_override:
            return self.ack_override(existing)
        return CreateResult(status, existing)

    async def read_exact(self, identity):
        self.reads += 1
        if self.before_read and self.before_read[0] == self.reads:
            await self.before_read[1].wait()
        if self.read_fault:
            raise self.read_fault
        if self.read_override:
            return self.read_override(identity)
        return self.records.get(identity)


class Policy:
    """Independent test-only teacher/source/eligibility and withdrawal switches."""

    def __init__(self, prepared):
        self.teachers = {prepared.access_context.principal_id}
        s = prepared.expected_source
        self.scope = (s.assessment_id, s.question_id, s.answer_id, s.script_code,
                      s.rubric_id, s.rubric_version, s.transcript_version)
        self.input_fingerprint = prepared.input_fingerprint
        self.eligible = True
        self.available = True
        self.withdrawn = set()
        self.calls = []
        self.pause = None
        self.failure = None

    async def __call__(self, identity):
        self.calls.append(identity)
        if self.pause and self.pause[0] == len(self.calls):
            await self.pause[1].wait()
        if self.failure:
            raise self.failure
        return (
            identity.teacher_username in self.teachers
            and identity.source == self.scope
            and identity.input_fingerprint == self.input_fingerprint
            and self.eligible is True
            and self.available is True
            and identity not in self.withdrawn
        )


def checked_with_draft(checked, **updates):
    draft = checked.result.draft.model_copy(update=updates, deep=True)
    return replace(
        checked, result=replace(checked.result, draft=draft),
        original_content_fingerprint=compute_original_feedback_content_fingerprint(draft),
    )


class OriginalCandidateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.harness = OfflineRegistryHarness()
        self.prepared = await self.harness.prepare()
        self.actor = self.harness.primary.username
        self.state = MemoryBacking()
        self.clock = Clock()
        self.policy = Policy(self.prepared)
        self.reader = self.bound()
        self.template = await self.generate()

    def bound(self, **overrides):
        return OriginalCandidates(**({
            "teacher_username": self.actor, "state": self.state,
            "access_policy": self.policy, "clock": self.clock, "lifetime": LIFETIME,
        } | overrides))

    async def generate(self, provider=None):
        prepared = self.prepared
        service = FeedbackService() if provider is None else FeedbackService(mode="llm", llm_client=provider)
        result = await service.generate(
            prepared.request, access_context=prepared.access_context, expected_source=prepared.expected_source,
            expected_approved_rubric=prepared.expected_approved_rubric,
            controlled_synthetic_fixture=prepared.controlled_synthetic_fixture,
        )
        self.assertIsNotNone(result.draft)
        # The real service checked this content. Pin its timestamp in the
        # controlled caller, then use the actual fingerprint and issuer recheck.
        draft = result.draft.model_copy(update={"generated_at": GENERATED}, deep=True)
        return CheckedGeneration(
            prepared, replace(result, draft=draft), compute_original_feedback_content_fingerprint(draft),
        )

    def lookup(self, checked=None):
        checked = self.template if checked is None else checked
        return dict(
            teacher_username=self.actor, source=self.prepared.expected_source,
            input_fingerprint=checked.prepared.input_fingerprint,
            original_content_fingerprint=checked.original_content_fingerprint,
        )

    def edit_data(self, checked=None):
        checked = self.template if checked is None else checked
        return FeedbackEditValidationRequest.model_validate(self.harness.body | {
            "original_content_fingerprint": checked.original_content_fingerprint,
            "edited_text": PROSE, "criterion_ids": ["C1", "C2", "C3"], "evidence_span_ids": [],
        })

    async def read(self, checked=None, **overrides):
        return await self.reader.read_original(**(self.lookup(checked) | overrides))

    async def wrapped(self, checked=None, *, reader=None):
        return await api.read_original_feedback(self.edit_data(checked), self.prepared, reader or self.reader)

    async def async_result(self, task):
        return await asyncio.wait_for(task, timeout=5)

    async def cancel_task(self, task):
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_checked_template_llm_and_fallback_issue_and_retrieve_through_actual_wrapper(self):
        for provider, status, source in (
            (None, FeedbackServiceStatus.VALIDATED_CANDIDATE, GenerationSource.TEMPLATE),
            (FakeClient(), FeedbackServiceStatus.VALIDATED_CANDIDATE, GenerationSource.LLM_API),
            (FakeClient(FeedbackLLMRequestError(503)), FeedbackServiceStatus.VALIDATED_FALLBACK, GenerationSource.TEMPLATE),
        ):
            with self.subTest(status=status, source=source):
                checked = self.template if provider is None else await self.generate(provider)
                self.assertIs(checked.result.status, status)
                self.assertIs(checked.result.returned_source, source)
                issued = await self.reader.issue(checked)
                with patch.object(FeedbackService, "generate", side_effect=AssertionError("Original retrieval regenerated feedback")):
                    original = await self.wrapped(checked)
                self.assertEqual(original.teacher_username, self.actor)
                self.assertEqual(original.source, self.prepared.expected_source)
                self.assertEqual(original.input_fingerprint, self.prepared.input_fingerprint)
                self.assertEqual(original.original_content_fingerprint, checked.original_content_fingerprint)
                self.assertEqual(issued.identity.original_content_fingerprint, checked.original_content_fingerprint)
                self.assertIs(original.generation_source, source)
                self.assertEqual(compute_original_feedback_content_fingerprint(original.draft), checked.original_content_fingerprint)
                self.assertEqual(original.draft.generated_at, GENERATED)
                if provider is not None:
                    self.assertEqual(len(provider.calls), 1)

    async def test_issuance_rejects_untrusted_ready_or_invalid_checked_facts(self):
        checked = self.template
        result = checked.result
        wrong_context = replace(self.prepared.access_context, principal_id="different-teacher")
        bad_source = self.prepared.expected_source.model_copy(update={"transcript_version": None})
        valid_shape_bad_text = checked_with_draft(checked, feedback_text="This is too short.")
        cases = {
            "raw draft": result.draft,
            "public mapping": {"draft": result.draft},
            "wrong subject": replace(checked, prepared=replace(self.prepared, access_context=wrong_context)),
            "missing transcript": replace(checked, prepared=replace(self.prepared, expected_source=bad_source)),
            "blocked": replace(checked, result=replace(result, status=FeedbackServiceStatus.BLOCKED_INPUT)),
            "review only": replace(checked, result=replace(result, status=FeedbackServiceStatus.NEEDS_TEACHER_REVIEW)),
            "missing candidate": replace(checked, result=replace(result, draft=None)),
            "wrong status": replace(checked, result=replace(result, draft=result.draft.model_copy(update={"status": "draft_ready"}))),
            "wrong returned source": replace(checked, result=replace(result, returned_source=GenerationSource.LLM_API)),
            "wrong candidate input": replace(checked, result=replace(result, draft=result.draft.model_copy(update={"input_fingerprint": "0" * 64}))),
            "wrong service input": replace(checked, result=replace(result, input_fingerprint="0" * 64)),
            "wrong original digest": replace(checked, original_content_fingerprint="0" * 64),
            "failed validation despite valid shape and hash": valid_shape_bad_text,
            "corrupted criteria": replace(checked, result=replace(result, draft=result.draft.model_copy(update={"criterion_ids": [None]}))),
        }
        for name, item in cases.items():
            with self.subTest(name=name), self.assertRaises(OriginalIssuanceError):
                await self.reader.issue(item)
        self.assertEqual(self.state.creates, 0)

    async def test_verbatim_full_draft_and_caller_and_returned_mutation_isolation(self):
        # Use a valid LLM draft whose Unicode and boundary whitespace were independently selected.
        output = json.loads(FINAL)
        output["feedback_text"] = output["feedback_text"].replace("explanation", "explanation café", 1)
        output["criterion_ids"] = ["C3", "C1", "C2"]
        output["evidence_span_ids"] = ["span-c2", "span-c1"]
        checked = await self.generate(FakeClient(json.dumps(output, ensure_ascii=False)))
        checked = checked_with_draft(
            checked, feedback_text="  " + checked.result.draft.feedback_text + "\n",
            warnings=["  first café  ", "repeat", "repeat"],
        )
        original_payload = checked.result.draft.model_dump()
        gate = Gate()
        self.policy.pause = (1, gate)
        pending = asyncio.create_task(self.reader.issue(checked))
        await gate.reached()
        checked.result.draft.warnings.clear()
        checked.result.draft.criterion_ids.reverse()
        checked.result.draft.evidence_span_ids.clear()
        gate.resume.set()
        await self.async_result(pending)
        first = await self.read(checked)
        self.assertEqual(first.draft.model_dump(), original_payload)
        self.assertEqual(first.draft.generated_at.microsecond, 123456)
        first.draft.warnings.append("local edit")
        first.draft.evidence_span_ids.clear()
        first.draft.criterion_ids.clear()
        first.source.question_id = "mutated-local"
        second = await self.read(checked)
        self.assertEqual(second.draft.model_dump(), original_payload)
        self.assertEqual(second.source, self.prepared.expected_source)
        self.assertIsNot(first.draft.warnings, second.draft.warnings)

    async def test_same_digest_different_warnings_is_a_conflict(self):
        first = checked_with_draft(self.template, warnings=["warning-a", "warning-a"])
        second = checked_with_draft(first, warnings=["warning-b"])
        self.assertEqual(first.original_content_fingerprint, second.original_content_fingerprint)
        committed = await self.reader.issue(first)
        with self.assertRaises(OriginalIssuanceError):
            await self.reader.issue(second)
        self.assertEqual(self.state.writes, 1)
        self.assertEqual(self.state.records[committed.identity], committed)
        self.assertEqual((await self.read(first)).draft.warnings, ["warning-a", "warning-a"])

    async def test_multiple_originals_same_input_independently_addressable_and_expire_independently(self):
        earlier = await self.reader.issue(self.template)
        self.clock.value += timedelta(seconds=30)
        later_checked = checked_with_draft(self.template, generated_at=GENERATED + timedelta(microseconds=1))
        later = await self.reader.issue(later_checked)
        self.assertEqual(earlier.identity.input_fingerprint, later.identity.input_fingerprint)
        self.assertNotEqual(earlier.identity.original_content_fingerprint, later.identity.original_content_fingerprint)
        self.assertEqual((await self.read()).draft.generated_at, GENERATED)
        self.assertEqual((await self.read(later_checked)).draft.generated_at, GENERATED + timedelta(microseconds=1))
        self.assertIsNone(await self.read(original_content_fingerprint="0" * 64))
        self.clock.value = earlier.expires_at
        self.assertIsNone(await self.read())
        self.assertEqual((await self.read(later_checked)).original_content_fingerprint, later_checked.original_content_fingerprint)

    async def test_each_key_field_is_required_and_unverified_username_is_not_authority(self):
        await self.reader.issue(self.template)
        for field, value in self.prepared.expected_source.model_dump().items():
            changed = value + 1 if type(value) is int else "foreign"
            with self.subTest(field=field):
                self.assertIsNone(await self.read(source=self.prepared.expected_source.model_copy(update={field: changed})))
        self.assertIsNone(await self.read(input_fingerprint="0" * 64))
        self.assertIsNone(await self.read(original_content_fingerprint="0" * 64))
        self.assertIsNone(await self.read(teacher_username="other"))
        with self.assertRaises(ValueError):
            self.bound(teacher_username=None)
        self.assertIsNone(await self.bound(teacher_username="other").read_original(**self.lookup()))

    async def test_overlapping_teacher_reads_cannot_inherit_request_binding_or_access(self):
        await self.reader.issue(self.template)
        gate = Gate()
        self.state.before_read = (self.state.reads + 1, gate)
        self.policy.teachers.add("other")
        good = asyncio.create_task(self.read())
        await gate.reached()
        try:
            foreign = self.bound(teacher_username="other")
            self.assertIsNone(await foreign.read_original(**(self.lookup() | {"teacher_username": "other"})))
            self.assertIsNone(await foreign.read_original(**self.lookup()))
        finally:
            gate.resume.set()
        self.assertEqual((await self.async_result(good)).teacher_username, self.actor)
        self.assertEqual(self.state.writes, 1)

    async def test_fixed_expiry_duplicate_confirmation_and_no_resurrection(self):
        original = await self.reader.issue(self.template)
        self.assertEqual(original.committed_at, FIRST_COMMIT)
        self.assertEqual(original.expires_at, FIRST_COMMIT + LIFETIME)
        self.assertIsNotNone(await self.read())
        self.clock.value = original.expires_at - timedelta(microseconds=1)
        self.assertIsNotNone(await self.read())
        self.assertEqual(await self.reader.issue(self.template), original)
        self.assertEqual(self.state.writes, 1)
        self.clock.value = original.expires_at
        self.assertIsNone(await self.read())
        with self.assertRaises(OriginalIssuanceError):
            await self.reader.issue(self.template)
        self.clock.value += timedelta(microseconds=1)
        self.assertIsNone(await self.read())
        self.assertEqual(self.state.records[original.identity], original)

    async def test_clock_and_lifetime_are_explicit_valid_and_fixed_at_commit(self):
        for lifetime in (None, timedelta(0), timedelta(seconds=-1)):
            with self.subTest(lifetime=lifetime), self.assertRaises(ValueError):
                self.bound(lifetime=lifetime)
        with self.assertRaises(OriginalIssuanceError):
            await self.bound(lifetime=timedelta.max).issue(self.template)
        with self.assertRaises(OriginalIssuanceError):
            await self.bound(clock=lambda: None).issue(self.template)
        gate = Gate()
        self.state.before_create = gate
        pending = asyncio.create_task(self.reader.issue(self.template))
        await gate.reached()
        self.clock.value += timedelta(seconds=20)
        gate.resume.set()
        committed = await self.async_result(pending)
        self.assertEqual(committed.committed_at, FIRST_COMMIT + timedelta(seconds=20))
        self.assertEqual(committed.expires_at, committed.committed_at + LIFETIME)
        self.clock.value = committed.committed_at - timedelta(microseconds=1)
        self.assertIsNone(await self.read())
        self.clock.value = datetime(2026, 1, 2)  # Not timezone-aware.
        with self.assertRaises(HTTPException) as raised:
            await self.wrapped()
        self.assertEqual(raised.exception.status_code, 503)

    async def test_identical_and_conflicting_simultaneous_issuance_keeps_one_exact_record(self):
        for do_conflict in (False, True):
            with self.subTest(conflicting=do_conflict):
                state = MemoryBacking()
                reader = self.bound(state=state)
                gate = Gate()
                state.after_create = gate
                first = asyncio.create_task(reader.issue(self.template))
                await gate.reached()
                try:
                    if do_conflict:
                        altered = checked_with_draft(self.template, warnings=["conflicting warning"])
                        with self.assertRaises(OriginalIssuanceError):
                            await reader.issue(altered)
                    else:
                        state.after_create = None
                        second = await reader.issue(self.template)
                        self.assertEqual(second, next(iter(state.records.values())))
                finally:
                    gate.resume.set()
                self.assertEqual(await self.async_result(first), next(iter(state.records.values())))
                self.assertEqual(state.creates, 2)
                self.assertEqual(state.writes, 1)


    async def test_confirmed_failure_never_reconciles_or_retries(self):
        for fault in (OriginalWriteFailed("controlled refusal"), RuntimeError("unexpected test fault")):
            with self.subTest(fault=type(fault)):
                state = MemoryBacking()
                state.create_fault = fault
                with self.assertRaises(type(fault)):
                    await self.bound(state=state).issue(self.template)
                self.assertEqual((state.creates, state.writes, state.reads), (1, 0, 0))

    async def test_uncertain_acknowledgment_reconciles_exact_commit_without_rewriting(self):
        self.state.ack_fault = OriginalWriteUncertain("controlled lost acknowledgment")
        confirmed = await self.reader.issue(self.template)
        self.assertEqual(confirmed.committed_at, FIRST_COMMIT)
        self.assertEqual(confirmed.expires_at, FIRST_COMMIT + LIFETIME)
        self.assertEqual((self.state.creates, self.state.writes, self.state.reads), (1, 1, 1))
        self.assertEqual(confirmed, self.state.records[confirmed.identity])

    async def test_uncertain_acknowledgment_fails_closed_on_absence_conflict_or_lookup_fault(self):
        for scenario in ("absent", "conflict", "read fault"):
            with self.subTest(scenario=scenario):
                state = MemoryBacking()
                if scenario == "absent":
                    state.create_fault = OriginalWriteUncertain("no proof")
                else:
                    state.ack_fault = OriginalWriteUncertain("no acknowledgment")
                    if scenario == "conflict":
                        def different_record(identity):
                            present = state.records[identity]
                            payload = json.loads(present.draft_json)
                            payload["warnings"].append("differing issued content")
                            return replace(present, draft_json=json.dumps(payload, separators=(",", ":")))
                        state.read_override = different_record
                    else:
                        state.read_fault = TimeoutError("controlled read timeout")
                expected = TimeoutError if scenario == "read fault" else OriginalIssuanceError
                with self.assertRaises(expected):
                    await self.bound(state=state).issue(self.template)
                self.assertEqual((state.creates, state.reads), (1, 1))
                self.assertLessEqual(state.writes, 1)

    async def test_acknowledged_commit_metadata_must_match_authoritative_readback(self):
        self.state.ack_override = lambda record: CreateResult(CreateStatus.CREATED, replace(
            record,
            committed_at=record.committed_at - timedelta(seconds=1),
            expires_at=record.expires_at - timedelta(seconds=1),
        ))
        with self.assertRaises(OriginalIssuanceError):
            await self.reader.issue(self.template)
        self.assertEqual((self.state.creates, self.state.writes, self.state.reads), (1, 1, 1))

    async def test_independent_withdrawal_before_issuance_and_retrieval_and_between_attempts(self):
        for field, value in (("available", False), ("available", None), ("eligible", False),
                             ("teachers", set()), ("scope", ("other",)),
                             ("input_fingerprint", "0" * 64)):
            with self.subTest(field=field), patch.object(self.policy, field, value):
                with self.assertRaises(OriginalIssuanceError):
                    await self.reader.issue(self.template)
                self.assertIsNone(await self.read())
        async def invalid_policy(identity):
            return {"available": True}

        invalid = self.bound(access_policy=invalid_policy)
        with self.assertRaises(OriginalIssuanceError):
            await invalid.issue(self.template)
        self.assertIsNone(await invalid.read_original(**self.lookup()))
        self.assertEqual(self.state.creates, 0)
        committed = await self.reader.issue(self.template)
        self.assertIsNotNone(await self.read())
        self.policy.withdrawn.add(committed.identity)
        self.assertIsNone(await self.read())
        with self.assertRaises(OriginalIssuanceError):
            await self.reader.issue(self.template)
        self.assertEqual(self.state.records[committed.identity], committed)
        self.assertEqual(self.state.writes, 1)
        with self.assertRaises(HTTPException) as raised:
            await self.wrapped()
        self.assertEqual(raised.exception.status_code, 404)

    async def test_observed_withdrawal_during_creation_and_after_commit_prevents_confirmation(self):
        for phase in ("before_create", "after_create"):
            with self.subTest(phase=phase):
                state = MemoryBacking()
                gate = Gate()
                setattr(state, phase, gate)
                self.policy.available = True
                task = asyncio.create_task(self.bound(state=state).issue(self.template))
                await gate.reached()
                self.assertEqual(state.writes, int(phase == "after_create"))
                self.policy.available = False
                gate.resume.set()
                with self.assertRaises(OriginalIssuanceError):
                    await self.async_result(task)
                self.assertEqual(state.writes, 1)
                self.assertEqual(state.reads, 1)

    async def test_uncertain_commit_reconciliation_rechecks_withdrawal_and_exact_expiry(self):
        for change in ("withdraw", "expire"):
            with self.subTest(change=change):
                state = MemoryBacking()
                state.ack_fault = OriginalWriteUncertain("controlled no acknowledgment")
                gate = Gate()
                state.before_read = (1, gate)
                self.policy.available = True
                self.clock.value = FIRST_COMMIT
                task = asyncio.create_task(self.bound(state=state).issue(self.template))
                await gate.reached()
                self.assertEqual(state.writes, 1)
                if change == "withdraw":
                    self.policy.available = False
                else:
                    self.clock.value = next(iter(state.records.values())).expires_at
                gate.resume.set()
                with self.assertRaises(OriginalIssuanceError):
                    await self.async_result(task)
                self.assertEqual((state.creates, state.reads, state.writes), (1, 1, 1))

    async def test_retrieval_observes_withdrawal_while_reading_and_policy_is_checked_last(self):
        original = await self.reader.issue(self.template)
        for boundary in ("backing read", "final access"):
            with self.subTest(boundary=boundary):
                gate = Gate()
                if boundary == "backing read":
                    self.state.before_read = (self.state.reads + 1, gate)
                else:
                    self.policy.pause = (len(self.policy.calls) + 2, gate)
                task = asyncio.create_task(self.read())
                await gate.reached()
                self.policy.withdrawn.add(original.identity)
                gate.resume.set()
                self.assertIsNone(await self.async_result(task))
                self.policy.withdrawn.clear()

    async def test_unobserved_withdrawal_and_reinstatement_remain_outside_guarantee(self):
        original = await self.reader.issue(self.template)
        gate = Gate()
        self.state.before_read = (self.state.reads + 1, gate)
        task = asyncio.create_task(self.read())
        await gate.reached()
        self.policy.withdrawn.add(original.identity)
        self.policy.withdrawn.remove(original.identity)
        gate.resume.set()
        observed = await self.async_result(task)
        self.assertEqual(observed.original_content_fingerprint, original.identity.original_content_fingerprint)

    async def test_corrupt_format_key_full_fields_content_and_commit_metadata_fail_wrapper(self):
        record = await self.reader.issue(self.template)
        raw = json.loads(record.draft_json)
        raw.pop("warnings")
        for changed in (
            replace(record, format_version=2),
            replace(record, identity=replace(record.identity, teacher_username="other")),
            replace(record, identity=replace(record.identity, source=record.identity.source[:5] + (True, record.identity.source[6]))),
            replace(record, draft_json="{"),
            replace(record, draft_json=json.dumps(raw)),
            replace(record, draft_json=json.dumps(json.loads(record.draft_json) | {"feedback_text": "Altered stored feedback"})),
            replace(record, draft_json=record.draft_json.replace('"draft_ready"', '"needs_teacher_review"')),
            replace(record, committed_at=record.committed_at.replace(tzinfo=None)),
            replace(record, expires_at=record.expires_at + timedelta(seconds=1)),
        ):
            with self.subTest(record=changed), patch.object(self.state, "read_override", lambda _: changed):
                with self.assertRaises(HTTPException) as raised:
                    await self.wrapped()
                self.assertEqual(raised.exception.status_code, 409)

    async def test_read_failure_never_uses_old_snapshot_and_wrapper_retains_error_mapping(self):
        await self.reader.issue(self.template)
        self.assertIsNotNone(await self.read())
        with patch.object(self.state, "read_fault", TimeoutError("controlled private marker")):
            with self.assertRaises(HTTPException) as raised:
                await self.wrapped()
            self.assertEqual((raised.exception.status_code, raised.exception.detail), Error.ORIGINAL_READER_UNAVAILABLE.value)
        with patch.object(self.state, "read_fault", RuntimeError("unexpected controlled read defect")):
            with self.assertRaises(RuntimeError):
                await self.wrapped()
        with patch.object(self.policy, "failure", ValueError("unexpected controlled policy defect")):
            with self.assertRaises(ValueError):
                await self.wrapped()
        self.assertEqual(self.state.creates, 1)

    async def test_cancellation_before_and_during_creation_and_reconciliation_preserves_commit_truth(self):
        for phase, expected_writes in (("initial access", 0), ("before commit", 0),
                                       ("after commit", 1), ("reconciliation", 1)):
            with self.subTest(phase=phase):
                state = MemoryBacking()
                policy = Policy(self.prepared)
                gate = Gate()
                if phase == "initial access":
                    policy.pause = (1, gate)
                elif phase == "before commit":
                    state.before_create = gate
                elif phase == "after commit":
                    state.after_create = gate
                else:
                    state.ack_fault = OriginalWriteUncertain("lost acknowledgment")
                    state.before_read = (1, gate)
                task = asyncio.create_task(self.bound(state=state, access_policy=policy).issue(self.template))
                await gate.reached()
                await self.cancel_task(task)
                self.assertEqual(state.writes, expected_writes)
                self.assertEqual(len(state.records), expected_writes)
                self.assertLessEqual(state.creates, 1)

    async def test_cancellation_during_read_and_final_policy_propagates_without_mutation(self):
        committed = await self.reader.issue(self.template)
        for phase in ("read", "final access"):
            with self.subTest(phase=phase):
                gate = Gate()
                if phase == "read":
                    self.state.before_read = (self.state.reads + 1, gate)
                else:
                    self.policy.pause = (len(self.policy.calls) + 2, gate)
                task = asyncio.create_task(self.wrapped())
                await gate.reached()
                await self.cancel_task(task)
                self.assertEqual(self.state.records[committed.identity], committed)
                self.assertEqual(self.state.writes, 1)

    async def test_direct_edits_reuse_exact_issued_template_llm_and_fallback_without_new_original(self):
        for provider, source in (
            (None, GenerationSource.TEMPLATE), (FakeClient(), GenerationSource.LLM_API),
            (FakeClient(FeedbackLLMRequestError(503)), GenerationSource.TEMPLATE),
        ):
            with self.subTest(source=source, attempted_provider=provider is not None):
                checked = self.template if provider is None else await self.generate(provider)
                issued = await self.reader.issue(checked)
                writes = self.state.writes
                before = len(provider.calls) if provider is not None else 0
                with patch.object(FeedbackService, "generate", side_effect=AssertionError("Edit regenerated original")):
                    original = await self.wrapped(checked)
                    for text, passed in ((PROSE, True), ("A short invalid edit.", False), (PROSE, True)):
                        edited = validate_edited_feedback(
                            self.prepared.request, original.draft, edited_text=text,
                            criterion_ids=["C1", "C2", "C3"], evidence_span_ids=[],
                            expected_input_fingerprint=original.input_fingerprint,
                            expected_original_content_fingerprint=original.original_content_fingerprint,
                            expected_generation_source=original.generation_source,
                            access_context=self.prepared.access_context, expected_source=self.prepared.expected_source,
                            expected_approved_rubric=self.prepared.expected_approved_rubric,
                            controlled_synthetic_fixture=self.prepared.controlled_synthetic_fixture,
                        )
                        self.assertEqual(edited.validation.passed, passed)
                        self.assertFalse(edited.real_publication_allowed)
                        if passed:
                            marks = edited.validation.trusted_mark_summary
                            self.assertEqual(tuple(row.awarded_marks for row in marks.criteria), (Decimal("2"), Decimal("0.5"), Decimal("0")))
                            self.assertEqual(marks.total_awarded, Decimal("2.5"))
                            self.assertEqual(marks.total_maximum, Decimal("10"))
                            self.assertEqual(edited.candidate.original_generation_source, source)
                            self.assertEqual(edited.candidate.original_content_fingerprint, checked.original_content_fingerprint)
                            self.assertEqual(edited.candidate.edited_content_fingerprint, compute_edited_feedback_content_fingerprint(edited.candidate))
                        else:
                            self.assertIsNone(edited.candidate)
                self.assertEqual(self.state.records[issued.identity], issued)
                self.assertEqual(self.state.writes, writes)
                if provider is not None:
                    self.assertEqual(len(provider.calls), before)
