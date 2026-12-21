"""Exercise the proposed router with installed authorities and independent synthetic facts."""

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json
import unittest
from unittest.mock import patch

import httpx
from fastapi import Depends

from app.routes import feedback as route
from app.schemas.auth import SessionUserSchema
from app.schemas.feedback import GenerationSource
from app.services.feedback import api_dependencies as api
from app.services.feedback.api_errors import FeedbackAPIError as Error
from app.services.feedback.llm_client import FeedbackLLMRequestError
from app.services.feedback.original_candidates import OriginalCandidates, OriginalWriteFailed, OriginalWriteUncertain
from app.services.feedback.service import FeedbackServiceStatus
from app.services.feedback.validation import compute_original_feedback_content_fingerprint
from test_feedback_api import ENDPOINT
from test_feedback_edit_api import PROSE
from test_feedback_llm import FINAL, FakeClient
from test_feedback_original_candidates import Clock, Gate, GENERATED, LIFETIME, MemoryBacking, Policy
from test_feedback_synthetic_registry import MIXED_MARKS, OfflineRegistryHarness, RegistryBackedSources, alternate_body


EDIT = ENDPOINT.replace('/generate', '/validate')
WARNINGS = ['  controlled warning \u2603  ', 'preserve warning order']


class ObservedSources(RegistryBackedSources):
    async def resolve_answer_scope(self, **scope):
        harness = self.authority
        harness.scope_reads += 1
        if hook := harness.scope_hooks.get(harness.scope_reads):
            await hook()
        return await super().resolve_answer_scope(**scope)


class ObservedOriginals(OriginalCandidates):
    """Actual installed issuer and reader with explicit test-only fault points."""

    def __init__(self, harness, actor):
        super().__init__(teacher_username=actor.username, state=harness.state,
                         access_policy=harness.access, clock=harness.clock, lifetime=LIFETIME)
        self.harness = harness

    async def issue(self, checked):
        harness = self.harness
        harness.issues += 1
        commitment = await super().issue(checked)
        if harness.after_issue:
            commitment = harness.after_issue(checked, commitment)
        return commitment

    async def read_original(self, **binding):
        harness = self.harness
        harness.original_reads.append(binding)
        ordinal = len(harness.original_reads)
        if hook := harness.read_hooks.get(ordinal):
            await hook()
        original = await super().read_original(**binding)
        if transform := harness.reader_transforms.get(ordinal):
            original = transform(original)
        return original


class RouteHarness(OfflineRegistryHarness):
    def __init__(self, kind='template'):
        super().__init__()
        self.state = MemoryBacking()
        self.clock = Clock()
        self.original_reads = []
        self.issues = 0
        self.scope_reads = 0
        self.scope_hooks = {}
        self.read_hooks = {}
        self.reader_transforms = {}
        self.after_issue = None
        self.after_generate = None
        self.service_results = []
        if kind == 'llm':
            self.provider = FakeClient(FINAL)
        if kind == 'fallback':
            self.provider = FakeClient(FeedbackLLMRequestError(503))
        verified = self.app.dependency_overrides[api.require_feedback_teacher]

        async def originals(actor: SessionUserSchema = Depends(verified)):
            return ObservedOriginals(self, actor)

        self.app.dependency_overrides.update({
            api.get_feedback_original_issuer: originals, api.get_feedback_original_reader: originals,
        })

    async def access(self, identity):
        # The fixture separately controls original availability and registry eligibility.
        return await self.original_policy(identity)

    def make_sources(self, actor):
        sources = ObservedSources(self, actor)
        self.adapters.append(sources)
        return sources

    @asynccontextmanager
    async def open_service(self):
        async with super().open_service() as service:
            generate = service.generate

            async def checked(*args, **kwargs):
                result = await generate(*args, **kwargs)
                if result.draft:
                    draft = result.draft.model_copy(update={'generated_at': GENERATED, 'warnings': list(WARNINGS)}, deep=True)
                    result = replace(result, draft=draft)
                if self.after_generate:
                    result = await self.after_generate(result)
                self.service_results.append(result)
                return result

            with patch.object(service, 'generate', checked):
                yield service

    @classmethod
    async def prepared(cls, kind='template'):
        harness = cls(kind)
        prepared = await harness.prepare()
        harness.original_policy = Policy(prepared)
        harness.scope_reads = 0
        harness.policy.calls.clear()
        return harness

    def edit_body(self, generation):
        draft = generation['draft']
        return {
            **deepcopy(self.body), 'edited_text': PROSE, 'criterion_ids': draft['criterion_ids'],
            'evidence_span_ids': draft['evidence_span_ids'], 'input_fingerprint': generation['input_fingerprint'],
            'original_content_fingerprint': generation['original_content_fingerprint'],
        }

    async def edit(self, body, **kwargs):
        return await self.post(body=body, endpoint=EDIT, **kwargs)


def changed_warning(original):
    draft = original.draft.model_copy(update={'warnings': list(reversed(original.draft.warnings))}, deep=True)
    assert compute_original_feedback_content_fingerprint(draft) == original.original_content_fingerprint
    return replace(original, draft=draft)


class OriginalRouteIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def denied(self, response, error):
        self.assertEqual(response.status_code, error.value[0], response.text)
        self.assertEqual(response.json(), {'detail': error.value[1]})

    def marks(self, response):
        marks = response['trusted_mark_summary']
        self.assertEqual(tuple(Decimal(c['awarded_marks']) for c in marks['criteria']), MIXED_MARKS)
        self.assertEqual([Decimal(c['max_marks']) for c in marks['criteria']], [2, 3, 5])
        self.assertEqual(Decimal(marks['total_awarded']), Decimal('2.5'))
        self.assertEqual(Decimal(marks['total_maximum']), Decimal('10'))
        self.assertIs(response['requires_teacher_review'], True)
        self.assertIs(response['real_publication_allowed'], False)

    async def generated(self, harness, **kwargs):
        result = await harness.post(**kwargs)
        self.assertEqual(result.status_code, 200, result.text)
        body = result.json()
        self.assertIn(body['status'], ('validated_candidate', 'validated_fallback'))
        self.marks(body)
        return body

    async def seeded_edit(self, kind='template'):
        harness = await RouteHarness.prepared(kind)
        generated = await self.generated(harness)
        return harness, harness.edit_body(generated)

    async def cancel_at(self, gate, coroutine):
        task = asyncio.create_task(coroutine)
        try:
            await gate.reached()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_actual_template_llm_and_fallback_round_trip(self):
        for kind, requested, source, fallback in (
            ('template', 'template', 'template', False), ('llm', 'llm', 'llm_api', False),
            ('fallback', 'llm', 'template', True),
        ):
            with self.subTest(kind=kind):
                h = await RouteHarness.prepared(kind)
                generated = await self.generated(h)
                self.assertEqual(generated['requested_mode'], requested)
                self.assertEqual(generated['returned_source'], source)
                self.assertEqual(generated['draft']['warnings'], WARNINGS)
                self.assertIn('.123456', generated['draft']['generated_at'])
                self.assertIs(generated['fallback_attempted'], fallback)
                self.assertEqual(generated['failure_reason'], 'provider_unavailable' if fallback else None)
                self.assertEqual((h.scope_reads, h.issues, h.state.creates, h.state.writes, h.state.reads), (3, 1, 1, 1, 2))
                key, committed = next(iter(h.state.records.items()))
                self.assertEqual(key.teacher_username, h.primary.username)
                self.assertEqual(key.source, ('demo-assessment', 'q1', 'demo-answer-001', 'SCR-DEMO-001', 'demo-rubric', 1, 2))
                self.assertEqual(key.input_fingerprint, generated['input_fingerprint'])
                self.assertEqual(key.original_content_fingerprint, generated['original_content_fingerprint'])
                self.assertEqual(json.loads(committed.draft_json)['generated_by'], source)
                self.assertEqual(json.loads(committed.draft_json)['warnings'], WARNINGS)
                self.assertEqual(compute_original_feedback_content_fingerprint(h.service_results[0].draft), key.original_content_fingerprint)
                response = await h.edit(h.edit_body(generated))
                self.assertEqual(response.status_code, 200, response.text)
                edit = response.json()
                self.assertEqual(edit['status'], 'checks_passed')
                self.assertEqual(edit['candidate']['original_generation_source'], source)
                self.marks(edit)
                self.assertEqual((h.scope_reads, h.issues, h.state.reads, h.service_opens), (5, 1, 4, 1))
                self.assertEqual(len(h.original_reads), 3)
                for binding in h.original_reads:
                    self.assertEqual(binding, {
                        'teacher_username': h.primary.username, 'source': h.source,
                        'input_fingerprint': key.input_fingerprint, 'original_content_fingerprint': key.original_content_fingerprint,
                    })
                self.assertEqual(h.state.records, {key: committed})

    async def test_defaults_and_missing_authority_precede_generation(self):
        self.assertIsNone(api.get_feedback_sources())
        self.assertIsNone(api.get_feedback_original_issuer())
        self.assertIsNone(api.get_feedback_original_reader())
        for getter, error in ((api.get_feedback_sources, Error.SOURCES_UNAVAILABLE),
                              (api.get_feedback_original_issuer, Error.PROVIDER_UNAVAILABLE),
                              (api.get_feedback_original_reader, Error.ORIGINAL_READER_UNAVAILABLE)):
            with self.subTest(getter=getter.__name__):
                h = await RouteHarness.prepared('llm')
                del h.app.dependency_overrides[getter]
                self.denied(await h.post(), error)
                self.denied(await h.post(principal='untrusted'), Error.AUTHENTICATION_REQUIRED)
                self.assertEqual((h.service_opens, h.issues, h.state.creates), (0, 0, 0))

    async def test_initial_scope_rubric_transcript_and_mark_denials(self):
        cases = (
            ('answer', Error.ANSWER_INACCESSIBLE), ('rubric', Error.RUBRIC_VERSION_STALE),
            ('transcript', Error.TRANSCRIPT_STALE), ('evidence', Error.EVIDENCE_UNAVAILABLE),
            ('marks', Error.INVALID_SELECTION), ('same-total', Error.SYNTHETIC_ONLY),
            ('ineligible', Error.FIXTURE_UNAVAILABLE),
        )
        for fault, error in cases:
            with self.subTest(fault=fault):
                h = await RouteHarness.prepared('llm')
                body = deepcopy(h.body)
                if fault == 'answer':
                    h.source = None
                if fault == 'rubric':
                    h.rubric = h.rubric.model_copy(update={'version': 2})
                if fault == 'transcript':
                    h.transcript = h.transcript.model_copy(update={'transcript_version': 3})
                if fault == 'evidence':
                    h.transcript = None
                if fault == 'marks':
                    body['criteria'][0]['awarded_marks'] = '3'
                if fault == 'same-total':
                    body = alternate_body(body)
                if fault == 'ineligible':
                    h.policy.enabled = False
                self.denied(await h.post(body=body), error)
                self.assertEqual((h.service_opens, h.issues, h.state.creates), (0, 0, 0))

    async def test_blocked_review_only_and_unbound_service_outcomes_never_issue(self):
        for fault in ('blocked', 'review', 'missing', 'status', 'source', 'draft-fingerprint', 'service-fingerprint'):
            with self.subTest(fault=fault):
                h = await RouteHarness.prepared()
                async def transform(result):
                    if fault == 'blocked':
                        return replace(result, status=FeedbackServiceStatus.BLOCKED_INPUT)
                    if fault == 'review':
                        return replace(result, status=FeedbackServiceStatus.NEEDS_TEACHER_REVIEW)
                    if fault == 'missing':
                        return replace(result, draft=None)
                    if fault == 'status':
                        return replace(result, draft=result.draft.model_copy(update={'status': 'DRAFT_READY'}))
                    if fault == 'source':
                        return replace(result, returned_source=GenerationSource.LLM_API)
                    if fault == 'draft-fingerprint':
                        return replace(result, draft=result.draft.model_copy(update={'input_fingerprint': '0'*64}))
                    return replace(result, input_fingerprint='0'*64)
                h.after_generate = transform
                response = await h.post()
                if fault == 'review':
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json()['status'], 'needs_teacher_review')
                    self.assertIsNone(response.json()['draft'])
                else:
                    self.denied(response, Error.SNAPSHOT_UNVERIFIED if fault == 'blocked' else Error.CANDIDATE_BINDING)
                self.assertEqual((h.service_opens, h.issues, h.state.creates), (1, 0, 0))

    async def test_response_projection_and_utf8_render_fail_before_issuance(self):
        for field in ('message', 'trusted_mark_summary'):
            with self.subTest(field=field):
                h = await RouteHarness.prepared()
                async def invalid(result):
                    bad = 'controlled invalid UTF-8 \ud800' if field == 'message' else None
                    return replace(result, **{field: bad})
                h.after_generate = invalid
                self.denied(await h.post(), Error.CANDIDATE_IDENTITY)
                self.assertEqual((h.scope_reads, h.issues, h.state.writes), (2, 0, 0))

    async def test_generation_pre_issuance_refresh_blocks_stale_source(self):
        h = await RouteHarness.prepared('llm')
        async def change(result):
            h.transcript = h.transcript.model_copy(update={'transcript_version': 3})
            return result
        h.after_generate = change
        self.denied(await h.post(), Error.TRANSCRIPT_STALE)
        self.assertEqual((h.service_opens, h.scope_reads, h.issues, h.state.writes), (1, 2, 0, 0))

    async def test_generation_post_commit_refresh_blocks_changed_source_or_marks(self):
        for fault, expected in [('transcript', Error.TRANSCRIPT_STALE), ('marks', Error.FIXTURE_CHANGED)]:
            with self.subTest(fault=fault):
                h = await RouteHarness.prepared()
                def change(checked, commitment):
                    if fault == 'transcript':
                        h.transcript = h.transcript.model_copy(update={'transcript_version': 3})
                    else:
                        h.replace_decisions()
                    return commitment
                h.after_issue = change
                self.denied(await h.post(), expected)
                self.assertEqual((h.scope_reads, h.issues, h.state.writes, h.state.reads, h.service_opens), (3, 1, 1, 1, 1))
                self.assertEqual(h.original_reads, [])

    async def test_generation_commitment_must_match_identity_and_complete_payload(self):
        for fault in ('identity', 'warnings', 'false-ack'):
            with self.subTest(fault=fault):
                h = await RouteHarness.prepared()
                def wrong(checked, commitment):
                    if fault == 'identity':
                        return replace(commitment, identity=replace(commitment.identity, teacher_username='synthetic-other'))
                    if fault == 'false-ack':
                        return True
                    payload = json.loads(commitment.draft_json)
                    payload['warnings'] = []
                    return replace(commitment, draft_json=json.dumps(payload))
                h.after_issue = wrong
                self.denied(await h.post(), Error.CANDIDATE_BINDING)
                self.assertEqual((h.issues, h.state.writes, h.state.reads, len(h.original_reads)), (1, 1, 1, 0))

    async def test_confirmed_write_failure_is_safe_and_never_retried(self):
        h = await RouteHarness.prepared()
        h.state.create_fault = OriginalWriteFailed('controlled private input')
        self.denied(await h.post(), Error.PROVIDER_UNAVAILABLE)
        self.assertEqual((h.issues, h.state.creates, h.state.writes, h.state.reads, h.service_opens), (1, 1, 0, 0, 1))

    async def test_lost_ack_with_exact_commit_reconciles_once_then_reads_final(self):
        h = await RouteHarness.prepared()
        h.state.ack_fault = OriginalWriteUncertain('controlled lost acknowledgment')
        await self.generated(h)
        self.assertEqual((h.scope_reads, h.state.creates, h.state.writes, h.state.reads, h.service_opens), (3, 1, 1, 2, 1))

    async def test_lost_ack_without_exact_authoritative_read_never_delivers(self):
        for fault in ('absent', 'conflict', 'outage', 'withdrawn', 'expired'):
            with self.subTest(fault=fault):
                h = await RouteHarness.prepared()
                if fault == 'absent':
                    h.state.create_fault = OriginalWriteUncertain('no record')
                else:
                    h.state.ack_fault = OriginalWriteUncertain('lost acknowledgment')
                if fault == 'conflict':
                    def conflicting(identity):
                        original = h.state.records[identity]
                        return replace(original, draft_json=original.draft_json.replace('preserve warning order', 'different warning'))
                    h.state.read_override = conflicting
                if fault == 'outage':
                    h.state.read_fault = TimeoutError('controlled read fault')
                if fault in ('withdrawn', 'expired'):
                    def change(identity):
                        record = h.state.records[identity]
                        if fault == 'withdrawn':
                            h.original_policy.withdrawn.add(identity)
                        else:
                            h.clock.value = record.expires_at
                        return record
                    h.state.read_override = change
                self.denied(await h.post(), Error.PROVIDER_UNAVAILABLE)
                self.assertEqual((h.issues, h.state.creates, h.state.reads, h.service_opens), (1, 1, 1, 1))
                self.assertEqual(h.state.writes, 0 if fault == 'absent' else 1)
                self.assertEqual(h.original_reads, [])

    async def test_final_issuer_clock_fault_has_narrow_safe_503_mapping(self):
        h = await RouteHarness.prepared()
        def clock_invalid(identity):
            h.clock.value = GENERATED.replace(tzinfo=None)
            return h.state.records[identity]
        h.state.read_override = clock_invalid
        self.denied(await h.post(), Error.PROVIDER_UNAVAILABLE)
        self.assertEqual((h.state.creates, h.state.writes, h.state.reads, h.service_opens), (1, 1, 1, 1))

    async def test_unexpected_issuer_defect_is_not_classified_as_a_safe_outage(self):
        h = await RouteHarness.prepared()
        h.state.create_fault = RuntimeError('controlled internal defect')
        with self.assertRaisesRegex(RuntimeError, 'internal defect'):
            await h.post()
        response = await h.post(raise_app_exceptions=False)
        self.assertEqual(response.status_code, 500)
        self.assertNotIn('controlled internal defect', response.text)
        self.assertNotIn('validated_candidate', response.text)
        self.assertEqual((h.service_opens, h.issues, h.state.writes), (2, 2, 0))

    async def test_generation_final_read_rejects_warning_only_change_and_caller_aliasing(self):
        h = await RouteHarness.prepared()
        def mutate(checked, commitment):
            checked.result.draft.warnings.reverse()
            h.service_results[0].draft.warnings.reverse()
            return commitment
        h.after_issue = mutate
        h.reader_transforms[1] = changed_warning
        self.denied(await h.post(), Error.ORIGINAL_BINDING_STALE)
        committed, = h.state.records.values()
        self.assertEqual(json.loads(committed.draft_json)['warnings'], WARNINGS)
        self.assertEqual((h.state.writes, h.service_opens), (1, 1))

    async def test_generation_accepts_same_instant_and_keeps_detached_wire_draft(self):
        h = await RouteHarness.prepared()
        def mutate(checked, commitment):
            checked.result.draft.warnings.clear()
            h.service_results[0].draft.warnings.clear()
            return commitment
        h.after_issue = mutate
        def equivalent_timezone(original):
            return replace(original, draft=original.draft.model_copy(update={
                'generated_at': original.draft.generated_at.astimezone(GENERATED.tzinfo),
            }))
        h.reader_transforms[1] = equivalent_timezone
        generated = await self.generated(h)
        self.assertEqual(generated['draft']['warnings'], WARNINGS)
        self.assertEqual((h.scope_reads, h.state.writes, h.state.reads), (3, 1, 2))

    async def test_generation_rejects_observed_withdrawal_or_expiry_during_final_retrieval(self):
        for action in ('withdrawal', 'expiry', 'outage'):
            with self.subTest(action=action):
                h = await RouteHarness.prepared()
                gate = Gate()
                h.state.before_read = (2, gate)
                request = asyncio.create_task(h.post())
                try:
                    await gate.reached()
                    key, record = next(iter(h.state.records.items()))
                    if action == 'withdrawal':
                        h.original_policy.withdrawn.add(key)
                    if action == 'expiry':
                        h.clock.value = record.expires_at
                    if action == 'outage':
                        h.state.read_fault = httpx.ReadError('controlled final backing outage')
                    gate.resume.set()
                    expected = Error.ORIGINAL_READER_UNAVAILABLE if action == 'outage' else Error.ORIGINAL_INACCESSIBLE
                    self.denied(await request, expected)
                finally:
                    gate.resume.set()
                    if not request.done():
                        request.cancel()
                        await asyncio.gather(request, return_exceptions=True)
                self.assertEqual((h.issues, h.state.creates, h.state.writes, h.state.reads), (1, 1, 1, 2))

    async def test_generation_observed_withdrawal_during_create_suppresses_delivery(self):
        h = await RouteHarness.prepared()
        gate = Gate()
        h.state.after_create = gate
        request = asyncio.create_task(h.post())
        try:
            await gate.reached()
            h.original_policy.withdrawn.update(h.state.records)
            gate.resume.set()
            self.denied(await request, Error.PROVIDER_UNAVAILABLE)
        finally:
            gate.resume.set()
            if not request.done():
                request.cancel()
                await asyncio.gather(request, return_exceptions=True)
        self.assertEqual((h.issues, h.state.writes, h.state.reads, h.service_opens), (1, 1, 1, 1))
        self.assertEqual(h.original_reads, [])

    async def test_edited_missing_reader_original_and_public_forgery(self):
        h, body = await self.seeded_edit('llm')
        reader_override = h.app.dependency_overrides.pop(api.get_feedback_original_reader)
        self.denied(await h.edit(body), Error.ORIGINAL_READER_UNAVAILABLE)
        h.app.dependency_overrides[api.get_feedback_original_reader] = reader_override
        self.denied(await h.edit(body | {'original_draft': {'text': 'forged'}}), Error.MALFORMED_EDIT)
        self.denied(await h.edit(body | {'original_content_fingerprint': 'f'*64}), Error.ORIGINAL_INACCESSIBLE)
        self.assertEqual((h.service_opens, h.issues, h.state.writes, len(h.original_reads)), (1, 1, 1, 2))

    async def test_edited_wrong_teacher_source_fingerprints_or_corrupt_original(self):
        for fault in ('teacher', 'answer', 'version', 'input-hash', 'content-hash', 'text', 'references'):
            with self.subTest(fault=fault):
                h, body = await self.seeded_edit()
                def invalid(original):
                    if fault == 'teacher':
                        return replace(original, teacher_username='foreign')
                    if fault == 'answer':
                        return replace(original, source=original.source.model_copy(update={'answer_id': 'other'}))
                    if fault == 'version':
                        return replace(original, source=original.source.model_copy(update={'transcript_version': 3}))
                    if fault == 'input-hash':
                        return replace(original, input_fingerprint='f'*64)
                    if fault == 'content-hash':
                        return replace(original, original_content_fingerprint='f'*64)
                    field, value = ('feedback_text', PROSE) if fault == 'text' else ('criterion_ids', [])
                    return replace(original, draft=original.draft.model_copy(update={field: value}))
                h.reader_transforms[2] = invalid
                expected = Error.ORIGINAL_INACCESSIBLE if fault in ('teacher', 'answer') else Error.ORIGINAL_BINDING_STALE
                self.denied(await h.edit(body), expected)
                self.assertEqual((h.service_opens, h.issues, h.state.writes, len(h.original_reads)), (1, 1, 1, 2))

    async def test_edited_expiry_and_withdrawal_before_read_or_after_validation(self):
        for moment in ('before', 'after'):
            for change in ('withdrawal', 'expiry', 'access'):
                with self.subTest(moment=moment, change=change):
                    h, body = await self.seeded_edit()
                    key, record = next(iter(h.state.records.items()))
                    def invalidate():
                        if change == 'withdrawal':
                            h.original_policy.withdrawn.add(key)
                        if change == 'expiry':
                            h.clock.value = record.expires_at
                        if change == 'access':
                            h.original_policy.teachers.clear()
                    if moment == 'before':
                        invalidate()
                        response = await h.edit(body)
                    else:
                        actual = route.validate_edited_feedback
                        def validate(*args, **kwargs):
                            result = actual(*args, **kwargs)
                            invalidate()
                            return result
                        with patch.object(route, 'validate_edited_feedback', side_effect=validate):
                            response = await h.edit(body)
                    self.denied(response, Error.ORIGINAL_INACCESSIBLE)
                    self.assertEqual((h.service_opens, h.issues, h.state.writes), (1, 1, 1))
                    self.assertEqual(len(h.original_reads), 2 if moment == 'before' else 3)
                    self.assertEqual(h.state.records[key], record)

    async def test_edited_final_read_rejects_changes_to_warnings_text_and_references(self):
        for field in ('warnings', 'feedback_text', 'evidence_span_ids'):
            with self.subTest(field=field):
                h, body = await self.seeded_edit()
                def changed(original):
                    if field == 'warnings':
                        return changed_warning(original)
                    value = PROSE if field == 'feedback_text' else ['different-evidence']
                    return replace(original, draft=original.draft.model_copy(update={field: value}))
                h.reader_transforms[3] = changed
                self.denied(await h.edit(body), Error.ORIGINAL_BINDING_STALE)
                self.assertEqual((h.service_opens, h.issues, h.state.writes, len(h.original_reads)), (1, 1, 1, 3))

    async def test_edited_detaches_original_from_reader_and_validator(self):
        h, body = await self.seeded_edit()
        shared = []
        def first(original):
            shared.append(original)
            return original
        h.reader_transforms[2] = first
        actual = route.validate_edited_feedback
        def validate(request, draft, **kwargs):
            result = actual(request, draft, **kwargs)
            draft.warnings.reverse()
            shared[0].draft.warnings.reverse()
            return result
        h.reader_transforms[3] = changed_warning
        with patch.object(route, 'validate_edited_feedback', side_effect=validate):
            self.denied(await h.edit(body), Error.ORIGINAL_BINDING_STALE)
        self.assertEqual(json.loads(next(iter(h.state.records.values())).draft_json)['warnings'], WARNINGS)

    async def test_edited_scope_changes_while_reading_or_refreshing(self):
        for phase in ('original retrieval', 'current input refresh'):
            with self.subTest(phase=phase):
                h, body = await self.seeded_edit()
                async def change():
                    h.transcript = h.transcript.model_copy(update={'transcript_version': 3})
                if phase == 'original retrieval':
                    h.read_hooks[2] = change
                else:
                    h.scope_hooks[5] = change
                self.denied(await h.edit(body), Error.ORIGINAL_BINDING_STALE)
                self.assertEqual((h.service_opens, h.issues, h.state.writes, len(h.original_reads)), (1, 1, 1, 2))

    async def test_edited_reader_outage_and_corrective_result_are_distinct(self):
        h, body = await self.seeded_edit()
        async def failure():
            raise TimeoutError('controlled final read')
        h.read_hooks[3] = failure
        corrective = await h.edit(body | {'edited_text': ''})
        self.assertEqual(corrective.status_code, 200, corrective.text)
        self.assertEqual(corrective.json()['status'], 'failed_checks')
        self.assertIsNone(corrective.json()['candidate'])
        self.assertEqual(len(h.original_reads), 2)
        h.read_hooks = {4: failure}
        self.denied(await h.edit(body), Error.ORIGINAL_READER_UNAVAILABLE)
        self.assertEqual((h.service_opens, h.issues, h.state.writes, len(h.original_reads)), (1, 1, 1, 4))

    async def test_cancellation_before_generation_and_during_generation_or_preissue_refresh(self):
        for phase in ('initial', 'generation', 'preissue refresh'):
            with self.subTest(phase=phase):
                h = await RouteHarness.prepared()
                gate = Gate()
                if phase == 'generation':
                    async def suspend(result):
                        await gate.wait()
                        return result
                    h.after_generate = suspend
                else:
                    h.scope_hooks[1 if phase == 'initial' else 2] = gate.wait
                await self.cancel_at(gate, h.post())
                self.assertEqual((h.issues, h.state.creates, h.state.writes), (0, 0, 0))
                self.assertEqual(h.service_opens, 0 if phase == 'initial' else 1)

    async def test_cancellation_during_create_ack_reconciliation_and_final_observations(self):
        for phase in ('create', 'ack', 'reconcile', 'final refresh', 'final original'):
            with self.subTest(phase=phase):
                h = await RouteHarness.prepared()
                gate = Gate()
                if phase == 'create':
                    h.state.before_create = gate
                if phase == 'ack':
                    h.state.after_create = gate
                if phase == 'reconcile':
                    h.state.ack_fault = OriginalWriteUncertain('controlled lost acknowledgment')
                    h.state.before_read = (1, gate)
                if phase == 'final refresh':
                    h.scope_hooks[3] = gate.wait
                if phase == 'final original':
                    h.state.before_read = (2, gate)
                await self.cancel_at(gate, h.post())
                self.assertEqual((h.service_opens, h.issues, h.state.creates), (1, 1, 1))
                self.assertEqual(h.state.writes, 0 if phase == 'create' else 1)
                self.assertEqual(len(h.state.records), h.state.writes)

    async def test_edited_final_read_propagates_cancellation_or_observed_withdrawal(self):
        for action in ('cancel', 'withdraw'):
            with self.subTest(action=action):
                h, body = await self.seeded_edit()
                gate = Gate()
                h.state.before_read = (4, gate)
                if action == 'cancel':
                    await self.cancel_at(gate, h.edit(body))
                else:
                    request = asyncio.create_task(h.edit(body))
                    try:
                        await gate.reached()
                        h.original_policy.withdrawn.update(h.state.records)
                        gate.resume.set()
                        self.denied(await request, Error.ORIGINAL_INACCESSIBLE)
                    finally:
                        gate.resume.set()
                        if not request.done():
                            request.cancel()
                            await asyncio.gather(request, return_exceptions=True)
                self.assertEqual((h.service_opens, h.issues, h.state.writes, h.state.reads), (1, 1, 1, 4))

    async def test_concurrent_same_identity_confirms_without_overwrite_or_expiry_extension(self):
        for conflict in (False, True):
            with self.subTest(conflict=conflict):
                h = await RouteHarness.prepared()
                gate = Gate()
                h.state.after_create = gate
                first = asyncio.create_task(h.post())
                try:
                    await gate.reached()
                    identity, record = next(iter(h.state.records.items()))
                    h.clock.value += timedelta(seconds=5)
                    if conflict:
                        async def conflict_result(result):
                            return replace(result, draft=result.draft.model_copy(update={'warnings': ['different warning']}))
                        h.after_generate = conflict_result
                    # Only the creator waits for acknowledgment; the competing
                    # request reaches the real conditional comparison independently.
                    second = await asyncio.wait_for(h.post(), timeout=5)
                    if conflict:
                        self.denied(second, Error.PROVIDER_UNAVAILABLE)
                    else:
                        self.assertEqual(second.status_code, 200, second.text)
                    gate.resume.set()
                    response = await first
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(h.state.records, {identity: record})
                    self.assertEqual((h.state.creates, h.state.writes, h.service_opens), (2, 1, 2))
                    self.assertEqual(record.expires_at - record.committed_at, LIFETIME)
                finally:
                    gate.resume.set()
                    if not first.done():
                        first.cancel()
                        await asyncio.gather(first, return_exceptions=True)

    async def test_multiple_originals_and_repeated_simultaneous_edits_use_exact_keys(self):
        h = await RouteHarness.prepared()
        first = await self.generated(h)
        async def later(result):
            timestamp = GENERATED + timedelta(microseconds=1)
            return replace(result, draft=result.draft.model_copy(update={'generated_at': timestamp}))
        h.after_generate = later
        second = await self.generated(h)
        self.assertEqual(first['input_fingerprint'], second['input_fingerprint'])
        self.assertNotEqual(first['original_content_fingerprint'], second['original_content_fingerprint'])
        saved = dict(h.state.records)
        first_edit, second_edit = h.edit_body(first), h.edit_body(second)
        wrong = first_edit | {'input_fingerprint': 'f'*64}
        self.denied(await h.edit(wrong), Error.INPUT_FINGERPRINT_STALE)
        gate = Gate()
        h.state.before_read = (5, gate)
        pending = asyncio.create_task(h.edit(first_edit))
        try:
            await gate.reached()
            parallel = await asyncio.wait_for(h.edit(second_edit), timeout=5)
            self.assertEqual(parallel.json()['status'], 'checks_passed', parallel.text)
            gate.resume.set()
            earlier = await pending
            self.assertEqual(earlier.json()['status'], 'checks_passed', earlier.text)
        finally:
            gate.resume.set()
            if not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
        repeated = await h.edit(first_edit)
        self.assertEqual(repeated.json(), earlier.json())
        self.assertEqual(earlier.json()['candidate']['original_content_fingerprint'], first['original_content_fingerprint'])
        self.assertEqual(parallel.json()['candidate']['original_content_fingerprint'], second['original_content_fingerprint'])
        self.assertEqual(h.state.records, saved)
        self.assertEqual((h.issues, h.state.writes, h.service_opens), (2, 2, 2))

    async def test_overlapping_teacher_scopes_do_not_share_original_identity(self):
        from app.services.feedback.synthetic_registry import ImmutableSyntheticCatalogue
        from test_feedback_synthetic_registry import ControlledAccess

        h = await RouteHarness.prepared()
        h.resource_users.add(h.other.username)
        h.original_policy.teachers.add(h.other.username)
        other = ControlledAccess(h.source, h.record)
        other.allowed_teacher = h.other.username
        async def teacher_policy(**binding):
            policy = other if binding['teacher_username'] == h.other.username else h.policy
            return await policy(**binding)
        h.registry = ImmutableSyntheticCatalogue((h.record,), access_policy=teacher_policy)
        first = await self.generated(h)
        body = h.edit_body(first)
        self.denied(await h.edit(body, principal='other'), Error.ORIGINAL_INACCESSIBLE)
        gate = Gate()
        h.state.before_read = (4, gate)
        pending = asyncio.create_task(h.edit(body))
        try:
            await gate.reached()
            own = await asyncio.wait_for(self.generated(h, principal='other'), timeout=5)
            self.assertEqual(own['original_content_fingerprint'], first['original_content_fingerprint'])
            other_edit = await h.edit(body, principal='other')
            self.assertEqual(other_edit.json()['status'], 'checks_passed', other_edit.text)
            gate.resume.set()
            first_edit = await pending
            self.assertEqual(first_edit.json()['status'], 'checks_passed', first_edit.text)
        finally:
            gate.resume.set()
            if not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
        self.assertEqual({identity.teacher_username for identity in h.state.records}, {h.primary.username, h.other.username})
        self.assertEqual((h.issues, h.state.writes, h.service_opens), (2, 2, 2))
