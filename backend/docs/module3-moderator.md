# Moderator implementation plan

## Problem

The project currently has independent initial evaluators, immutable run snapshots,
bounded revision calls, and score-masking validation. It does not yet have a
server-owned moderator that detects disputes, constructs authorized packets,
logs protocol messages, applies final routing rules, or resumes an interrupted
moderation workflow.

## Proposed approach

Build one backend moderation workflow on the existing durable queue. Keep the
current `evaluation_worker.py` as the single backend orchestration worker, and
add moderator-owned state transitions around the existing evaluator and run-store
services. Do not introduce a distributed microservice platform or a second worker.

The moderator will be deterministic where policy is involved. Model use is limited
to producing qualitative evidence summaries and focused verification questions;
model language cannot set a score, alter the rubric, or bypass routing rules.

## Decision rules

- Scores are nonnegative rubric scores and must follow the teacher-configured
  increment (`0.5` or `1`). Compare criterion marks exactly at that increment.
- Recompute every total in code from criterion marks. Never trust a model-reported
  total or allow matching totals to hide a criterion-vector disagreement.
- Processing failures are referrals, not zero marks:
  - unreadable or unmapped answer,
  - missing rubric,
  - invalid model output,
  - unsupported answer type,
  - missing peer result,
  - exhausted retry/budget.
- When every criterion has the same mark, all cited evidence references are valid,
  and no unresolved uncertainty flag remains, accept provisionally. This remains
  subject to audit sampling and release control.
- The configured dispute threshold defaults to 20% of the question maximum.
  - A total difference strictly greater than 20% refers directly.
  - Exactly 20% is eligible for the evidence exchange/revision repair.
- Any criterion mismatch within the threshold starts one evidence exchange and
  one revision per evaluator, including equal-total disputes.
- After revision, accept only when all criterion scores match and every check
  passes. Otherwise refer. Never average unresolved scores.
- A valid citation proves only that cited text exists; it does not prove the
  interpretation is correct. Human evaluation and sampled review remain required.
- The teacher may disable automatic acceptance for an assessment.
- Threshold, automatic-acceptance, audit-sampling, and release-control settings
  are immutable/versioned configuration. A run must store the exact configuration
  version used.

## Implementation stages

### 1. Define moderator contracts and state

- Extend `app/schemas/evaluation.py` with explicit moderator states, reason codes,
  routing outcomes, protocol-message envelopes, and durable moderation metadata.
- Keep all request/run identifiers, assessment/question IDs, transcript/rubric
  versions, sender/recipient roles, workflow stage, and idempotency keys typed.
- Add a strict `MODERATOR` role only for protocol validation; it must not become
  a third evaluator or a mark-publishing agent.
- Add a versioned moderation-policy contract containing:
  - configured mark increment,
  - dispute threshold (`20%` default),
  - automatic acceptance enabled/disabled,
  - audit sampling rate,
  - release-control settings,
  - policy/configuration version.
- Store the exact policy/configuration version and resolved values on each run.
  A run must not change policy midway through.
- Preserve existing public `EvaluationRun` compatibility by adding optional/new
  fields rather than replacing the current initial/revision shape.

### 2. Add deterministic dispute detection

- Add `app/services/evaluation_moderator.py`.
- Compare both committed initial judgments by criterion:
  - unequal numeric mark,
  - opposing coverage judgments,
  - invalid citation,
  - rubric/transcript uncertainty,
  - equal totals with different criterion vectors.
- Compare marks exactly using the run's configured increment. Validate that every
  mark is nonnegative and allowed by the approved rubric before comparison.
- Recompute totals from criterion marks. Compare the absolute total difference
  against the policy threshold:
  - `> threshold` -> direct referral,
  - `== threshold` -> eligible for repair,
  - `< threshold` -> eligible for repair if any criterion mismatch exists.
- If there is no criterion mismatch, all evidence references are valid, and there
  are no unresolved uncertainty flags, mark the run eligible for provisional
  acceptance. The teacher's automatic-acceptance setting and release controls
  remain authoritative.
- The detector must emit only disputed criterion IDs and explicit reason codes.
- It must never infer a new score or choose a winner.
- Treat missing/invalid peer results as a review referral, not as a disagreement.

### 3. Build and validate evidence packets

- For eligible disputes, construct two recipient-specific packets.
- Include only contested criteria, the peer's cited answer spans, concise qualitative
  justification, rubric reference, and a focused verification question.
- Resolve all source text server-side from the run snapshots. Never trust a model
  to cite arbitrary source IDs or reconstruct source text.
- Reuse `validate_packets()` as a deterministic safety boundary, and strengthen it
  for:
  - exact run/answer/rubric/version identity,
  - allowed workflow stage,
  - sender/recipient role,
  - duplicate or non-contested criteria,
  - authorized source spans,
  - score-bearing text, model identity, confidence, totals, and hidden metadata.
- Failed packet validation must route to review with a visible reason.
- Packet generation is not required for a direct referral or a no-dispute
  provisional-acceptance path.

### 4. Add durable protocol-message logging

- Add a migration for an append-only moderation message table and moderation
  state columns on `module2_evaluation_runs`.
- Store a complete typed envelope and a normalized payload for every moderator,
  evaluator, and system transition.
- Define a unique idempotency key across run, stage, sender, recipient, and
  message purpose.
- Make message insertion and state advancement transactional or use a database
  RPC that atomically records both.
- Keep direct browser/client access denied; backend service-role access only.
- Preserve immutable committed initial/revision history and prevent changing
  already-committed moderation messages.

### 5. Integrate moderation into the one worker

- Extend `process_next_evaluation()` or add a moderator call after initial
  judgments are committed.
- The worker should:
  1. claim a run,
  2. run A/B initial marking,
  3. commit initial outcomes,
  4. run deterministic dispute detection,
  5. route directly if no dispute,
  6. create/validate packets for eligible disputes,
  7. run one revision per evaluator concurrently,
  8. commit both revisions together,
  9. compare revisions and apply final routing.
- Apply the decision rules before invoking revision:
  - processing failure or unsupported answer -> refer, no zero substitution,
  - no criterion mismatch with valid evidence/no unresolved flags -> provisionally
    accept only if policy permits,
  - total difference strictly above threshold -> direct referral,
  - criterion mismatch at or below threshold -> evidence exchange/revision,
  - no mismatch but unresolved uncertainty -> refer.
- The existing database claim remains the recovery boundary. A worker restart
  must inspect durable state and resume only the next incomplete stage.
- Do not allow a worker to execute a stage twice. Use idempotency keys and
  conditional database updates.

### 6. Add bounded retry and recovery behavior

- A model step may retry once only for timeout, transient failure, or invalid
  structure.
- Reuse existing `Evaluator.mark()` attempt limits; moderator packet-generation
  model calls must use the same bounded pattern.
- Exhausted retries, missing peer results, invalid packet generation, queue
  claim loss, or budget exhaustion must commit a review referral and visible
  reason.
- On restart, recover from durable state:
  - initial complete -> detect disputes,
  - packets committed -> resume revisions,
  - revisions committed -> apply routing,
  - already routed -> return without reprocessing.
- Keep the existing claim expiration behavior and ensure a lost claim cannot
  overwrite another worker's result.

### 7. Implement explicit final routing

- Add a deterministic routing function in `evaluation_moderator.py`.
- The routing function consumes only validated judgments and explicit reason
  codes, and returns:
  - final outcome/status,
  - reason codes,
  - evidence references,
  - review/referral target.
- Define rules in code for:
  - agreement/provisional acceptance,
  - equal-total criterion dispute,
  - unresolved disagreement after revision,
  - invalid citation/uncertainty,
  - evaluator failure/missing peer,
  - exhausted retry/budget.
- Apply the exact threshold boundary and direct-referral rule before repair.
- For post-revision routing:
  - accept the shared criterion vector only when all criterion marks match,
    recomputed totals match, all evidence checks pass, and no unresolved flags
    remain,
  - otherwise refer; never average or choose a score.
- Apply audit sampling and release control after the routing decision. These
  controls may hold or sample a provisionally accepted result but cannot convert
  a referral into acceptance.
- The teacher's automatic-acceptance setting can disable provisional acceptance
  for an assessment. A disabled setting routes to review/release control rather
  than bypassing the policy.
- The moderator's language output is evidence only; it cannot publish a mark or
  alter the approved rubric.

### 8. Expose status and recovery APIs

- Extend the existing `GET /api/v1/module2/evaluations/{run_id}` response with
  moderation status, routing reason codes, evidence references, and packet/revision
  progress without exposing hidden peer numeric marks.
- Add a server-only moderation recovery entry point or have the existing worker
  automatically resume. A client must not be able to trigger a second revision.
- Keep teacher ownership checks and `404`/`409` behavior consistent with the
  current route.

### 9. Tests

- Extend `backend/tests/test_evaluators.py` for:
  - unequal marks,
  - equal totals with different criterion vectors,
  - opposing coverage,
  - invalid citations,
  - rubric/transcript uncertainty,
  - packet source/version mismatch,
  - score-bearing and model-identifying prose,
  - one-packet/one-revision cap,
  - concurrent revision commit and peer-revision isolation,
  - persistent disagreement referral,
  - exhausted retry and missing-peer referral,
  - worker restart/resume at each durable stage,
  - idempotent message/state writes,
  - stale claim ownership.
- Add decision-rule tests for:
  - 0.5 and 1-mark increment exactness,
  - nonnegative and rubric-allowed scores,
  - recomputed totals versus model-reported totals,
  - exactly 20% threshold repair eligibility,
  - strictly greater than 20% direct referral,
  - equal-total criterion disagreement,
  - valid citation with incorrect interpretation remaining referable,
  - no-zero substitution for processing failure,
  - provisional acceptance with audit/release controls,
  - automatic acceptance disabled by the teacher,
  - policy/configuration version pinning.
- Add migration/SQL tests for append-only history, atomic state transitions,
  service-role permissions, idempotency, and claim-loss protection.

## Key design decisions

- One backend worker owns orchestration; no distributed microservice baseline.
- The moderator is a server-side policy component, not a third evaluator.
- Deterministic validation and routing are authoritative; model text is advisory.
- Every stage is persisted before the next stage starts.
- Initial and revision pairs remain committed together.
- A failed or ambiguous moderation step routes to review rather than trying
  unlimited debate.

## Completion criteria

- M3-01 through M3-07 are represented by typed contracts, deterministic checks,
  durable state/message records, bounded execution, explicit routing, and
  restart recovery.
- The decision rules are encoded in deterministic code and tested at their exact
  boundaries, including exactly 20% versus strictly above 20%.
- Existing initial evaluation behavior remains compatible.
- Targeted unit tests and migration tests pass.
- A worker restart can resume a run without duplicating messages, packets,
  revisions, or routing decisions.
