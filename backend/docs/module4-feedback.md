# Module 4 feedback

## 1. Overview

Module 4 drafts constructive explanations of teacher-selected criterion decisions. Grading establishes the decisions, allowable partial marks and exact total before generation. The teacher reviews the wording and is responsible for approving it. The two current strategies return a draft through the same contract. The direct strategy makes a bounded provider request through an injected client. A future agent would add controlled workflow state and tool access.

## 2. Architecture

```mermaid
flowchart LR
    UI["FeedbackPreview and client"] --> P["Next feedback proxies"]
    P --> R["FastAPI generation and edit routes"]
    A["Teacher, approved rubric, transcript and registry"] --> R
    R --> S["FeedbackService"]
    S --> F["Simple Factory"]
    F --> T["TemplateFeedbackGenerator"]
    F --> L["LLMFeedbackGenerator"]
    L --> G["GeminiFeedbackClient"]
    S --> V["Common input, output and mark validation"]
    V --> O["OriginalCandidates exact commitment and reread"]
    O --> E["Edited feedback validation"]
    O -.-> D["Isolated SyntheticQ1Release"]
    E -.-> D
    D -.-> ST["Compatible synthetic student result"]
```

- `app/routes/feedback.py` mounts the draft generation and edit-validation routes. `app/services/feedback/api_dependencies.py` reuses the teacher-auth boundary and owned-rubric repository contract. When explicitly enabled, `app/services/feedback/supabase_sources.py` resolves current owned assessment, answer, transcript and rubric facts from Supabase and checks a separately enrolled synthetic snapshot. No existing answer is implicitly treated as synthetic.
- `app/services/feedback/service.py` orchestrates trusted input preparation checks, strategy execution, output validation, and policy-controlled template fallback. The Strategy interface `FeedbackGenerator` is in `base.py`. The Simple Factory `create_feedback_generator` in `factory.py` selects `TemplateFeedbackGenerator` or `LLMFeedbackGenerator`. Consumers keep the same draft contract when switching strategies.
- `llm.py` builds the provider-independent task with `prompts.py`. `llm_client.py` adapts it to a Gemini Developer API structured request, reads a bounded response, and extracts the text for the actual JSON parser. The provider sees the allowlisted question, approved transcript, criterion decisions and evidence. The provider has no write method for marks, approvals or results.
- `app/schemas/feedback.py`, `app/schemas/feedback_api.py` and `validation.py` define the internal and public contracts, exact mark summaries, canonical fingerprints, and text, evidence, criterion and source checks. `ImmutableSyntheticCatalogue` in `synthetic_registry.py` matches separately enrolled immutable input against current authority.
- `OriginalCandidates` in `original_candidates.py` verifies checked issuance, commits by exact identity, reconciles an uncertain commitment by exact read, and checks current access and expiry. Routes reread the original before returning a checked result. Editing requires the original plus a current input and carries a separate edited-content fingerprint.
- Frontend `src/components/FeedbackPreview.tsx` and `src/lib/feedback-dashboard-binding.ts` use the guarded current selection and invalidate stale requests or edits. Next handlers under `src/app/api/feedback` proxy the checked API contract. `SyntheticQ1Release` in `demo_release.py` is an isolated controller for explicit synthetic approval and duplicate-guarded result construction. The production page has no binding to this controller.

Paths beginning `app/` refer to the backend and paths beginning `src/` refer to the frontend.

## 3. Configuration

The feedback-service factory reads these server-side settings when trusted route preconditions allow it to open.

| Setting | Implemented rule |
| --- | --- |
| `FEEDBACK_MODE` | `template` by default, or `llm` for the direct strategy. |
| `FEEDBACK_SYNTHETIC_REGISTRY_ENABLED` | Must be `true` to use the Supabase trusted-source adapter; unset or any other value leaves the endpoint fail-closed. |
| `FEEDBACK_LLM_PROVIDER` | Defaults to `gemini`, the only allowed provider value. |
| `FEEDBACK_LLM_BASE_URL` | Defaults to the installed Gemini Developer API base `https://generativelanguage.googleapis.com/v1beta`. Configuration validates this exact host and path. |
| `FEEDBACK_LLM_MODEL` | Optional, defaults to `gemini-3-flash-preview`. The loader validates Gemini model ID syntax. Live model availability has a separate verification gate. |
| `FEEDBACK_LLM_TIMEOUT_SECONDS` | Optional, defaults to 30 seconds. The parsed value must be finite, greater than zero and at most 120. |
| `FEEDBACK_LLM_API_KEY` | Required for `llm`, optional for `template`. Supply it through managed server secrets. |

A caller of `load_feedback_settings` can explicitly enable shared `GEMINI_MODEL` and `GEMINI_API_KEY` fallback lookup. The installed API factory does not opt in. A supplied Module 4 override wins even when invalid. Invalid settings cause a safe 503 when that factory is reached. The API constructs an HTTPX client with `trust_env=False` and leaves the adapter's retry option at zero. An injected client may opt into one additional attempt through the `max_retries` constructor option. There is no retry environment variable.

A deliberate template-only configuration uses `FEEDBACK_MODE=template`. For a separately authorized direct environment, configure `FEEDBACK_MODE=llm` and `FEEDBACK_LLM_API_KEY=<server-secret>`. Keep actual keys in the secret manager and out of source, frontend bundles, browser requests, fixtures and logs.

The Supabase adapter also requires `SUPABASE_URL` and a backend-only `SUPABASE_SECRET_KEY` or `SUPABASE_SERVICE_ROLE_KEY`, plus migration `005_module4_synthetic_feedback_registry.sql`. The migration creates backend-only synthetic enrollment and current-access tables; it does not enroll existing assessment records. A scenario must be separately reviewed and enrolled as synthetic before it can be used. The adapter checks active teacher identity, assessment ownership, approved transcript version, current approved rubric version, current scenario revision and the exact enrolled input digest on reads. It does not infer a confirmed blank from an empty transcript; this database contract has no explicit blank-confirmation field.

## 4. API documentation

The backend endpoints use teacher authentication via an Authorization bearer header. The frontend uses its existing authenticated proxy at `POST /api/feedback/generate` or `POST /api/feedback/validate`. The backend endpoint paths are `POST /api/v1/module4/feedback/generate` and `POST /api/v1/module4/feedback/validate`. Requests identify a current authorized scope and submit criterion selections. The trusted server inputs supply approved rubric, transcript, evidence and synthetic eligibility.

The following examples are actual synthetic requests and captured backend responses. The examples passed the installed request and response schemas. Decimal marks in public JSON are strings. A successful validation result remains a checked candidate requiring teacher review.

### Generation request

```json
{
  "assessment_id": "demo-assessment",
  "question_id": "q1",
  "answer_id": "demo-answer-001",
  "script_code": "SCR-DEMO-001",
  "rubric_id": "demo-rubric",
  "rubric_version": 1,
  "transcript_version": 2,
  "criteria": [
    {
      "criterion_id": "C1",
      "status": "COVERED",
      "awarded_marks": "2",
      "evidence_span_ids": [
        "span-c1"
      ]
    },
    {
      "criterion_id": "C2",
      "status": "PARTIAL",
      "awarded_marks": "0.5",
      "evidence_span_ids": [
        "span-c2"
      ]
    },
    {
      "criterion_id": "C3",
      "status": "MISSING",
      "awarded_marks": "0",
      "evidence_span_ids": []
    }
  ],
  "input_fingerprint": "7c36e9d4abcafdc534509e62a58c17c835f55f70c504169a01be92a8153c93a7"
}
```

### HTTP 200 draft response

```json
{
  "status": "validated_candidate",
  "requested_mode": "template",
  "returned_source": "template",
  "draft": {
    "feedback_text": "Your teacher-selected total is 2.5/10. This draft explains those decisions; it does not reassess the answer and is for teacher review. Full credit: Objects and classes (2/2). Partial credit: Encapsulation (0.5/3). No credit: Inheritance (0/5). Practice activity: write a short response addressing Inheritance, then compare it with the approved rubric.",
    "criterion_ids": [
      "C1",
      "C2",
      "C3"
    ],
    "evidence_span_ids": [],
    "generated_by": "template",
    "status": "draft_ready",
    "warnings": [
      "  controlled warning ☃  ",
      "preserve warning order"
    ],
    "input_fingerprint": "7c36e9d4abcafdc534509e62a58c17c835f55f70c504169a01be92a8153c93a7",
    "generated_at": "2026-01-02T03:04:05.123456+05:30"
  },
  "trusted_mark_summary": {
    "criteria": [
      {
        "criterion_id": "C1",
        "status": "COVERED",
        "awarded_marks": "2",
        "max_marks": "2.0"
      },
      {
        "criterion_id": "C2",
        "status": "PARTIAL",
        "awarded_marks": "0.5",
        "max_marks": "3.0"
      },
      {
        "criterion_id": "C3",
        "status": "MISSING",
        "awarded_marks": "0",
        "max_marks": "5.0"
      }
    ],
    "total_awarded": "2.5",
    "total_maximum": "10"
  },
  "input_fingerprint": "7c36e9d4abcafdc534509e62a58c17c835f55f70c504169a01be92a8153c93a7",
  "original_content_fingerprint": "1aab34fde380ffdc4ce5c59794edcf6c35861c9e8e283065462d00b5a050374e",
  "failure_reason": null,
  "fallback_attempted": false,
  "message": "A feedback candidate passed automated checks. Teacher review is required.",
  "warnings": [],
  "requires_teacher_review": true,
  "real_publication_allowed": false
}
```

### Edited-feedback validation request

```json
{
  "assessment_id": "demo-assessment",
  "question_id": "q1",
  "answer_id": "demo-answer-001",
  "script_code": "SCR-DEMO-001",
  "rubric_id": "demo-rubric",
  "rubric_version": 1,
  "transcript_version": 2,
  "criteria": [
    {
      "criterion_id": "C1",
      "status": "COVERED",
      "awarded_marks": "2",
      "evidence_span_ids": [
        "span-c1"
      ]
    },
    {
      "criterion_id": "C2",
      "status": "PARTIAL",
      "awarded_marks": "0.5",
      "evidence_span_ids": [
        "span-c2"
      ]
    },
    {
      "criterion_id": "C3",
      "status": "MISSING",
      "awarded_marks": "0",
      "evidence_span_ids": []
    }
  ],
  "input_fingerprint": "7c36e9d4abcafdc534509e62a58c17c835f55f70c504169a01be92a8153c93a7",
  "original_content_fingerprint": "1dd87a93fca27c6afcde6ab4ad1ba89f9d1b4fa3c641974c35e14b9d60c41be8",
  "edited_text": "Connect objects and classes to encapsulation so each example has a clear purpose. Write a Python example containing a parent class and a subclass, and explain how inheritance enables code reuse. Use the rubric to compare your examples with the relevant criterion. Compare the example with the approved marking criteria.",
  "criterion_ids": [
    "C1",
    "C2",
    "C3"
  ],
  "evidence_span_ids": []
}
```

### HTTP 200 checked edit response

```json
{
  "status": "checks_passed",
  "candidate": {
    "feedback_text": "Connect objects and classes to encapsulation so each example has a clear purpose. Write a Python example containing a parent class and a subclass, and explain how inheritance enables code reuse. Use the rubric to compare your examples with the relevant criterion. Compare the example with the approved marking criteria.",
    "criterion_ids": [
      "C1",
      "C2",
      "C3"
    ],
    "evidence_span_ids": [],
    "original_generation_source": "llm_api",
    "original_generated_at": "2026-01-01T21:34:05.123456Z",
    "input_fingerprint": "7c36e9d4abcafdc534509e62a58c17c835f55f70c504169a01be92a8153c93a7",
    "original_content_fingerprint": "1dd87a93fca27c6afcde6ab4ad1ba89f9d1b4fa3c641974c35e14b9d60c41be8",
    "edited_content_fingerprint": "1236336c11a149d0c4d333553bb7e28fca4d84f693a672135105dc89045ae589"
  },
  "trusted_mark_summary": {
    "criteria": [
      {
        "criterion_id": "C1",
        "status": "COVERED",
        "awarded_marks": "2",
        "max_marks": "2.0"
      },
      {
        "criterion_id": "C2",
        "status": "PARTIAL",
        "awarded_marks": "0.5",
        "max_marks": "3.0"
      },
      {
        "criterion_id": "C3",
        "status": "MISSING",
        "awarded_marks": "0",
        "max_marks": "5.0"
      }
    ],
    "total_awarded": "2.5",
    "total_maximum": "10"
  },
  "word_count": 50,
  "issues": [],
  "requires_teacher_review": true,
  "real_publication_allowed": false
}
```

### HTTP 503 configuration error

```json
{
  "detail": "Feedback generation is unavailable."
}
```

An unacceptable edit can return HTTP 200 with `status: "failed_checks"`, safe `issues`, and a null candidate. A provider failure may return HTTP 200 with `status: "needs_teacher_review"` and a null draft. Malformed requests yield sanitized 422 responses. Absent authentication is 401, forbidden roles or synthetic eligibility are 403, unavailable scope is 404, stale versions or fingerprints are 409, and unavailable trusted runtime prerequisites can yield 503. The actual page does not supply the trusted bindings needed to complete this flow.

## 5. Security and correctness

Authorization and selection arrive through independent boundaries. The service validates a trusted teacher and owned scope, exact approved source versions, rubric choices, evidence references and synthetic enrolment. A blank answer needs explicit confirmation. A missing transcript or unapproved evidence cannot stand in for one. Exact decimal values remain in trusted criterion and total summaries. A model cannot set awarded marks, content identity, approval or publication flags.

Prompt instructions treat answer and evidence as untrusted data. The strategy accepts exactly the expected JSON fields, enforces reference constraints and applies common feedback rules including detected grading claims. This reduces the effect of prompt injection but does not establish semantic accuracy for arbitrary model prose. A teacher still checks whether the feedback is grounded and useful.

The input fingerprint binds the prepared source and criterion snapshot. The original fingerprint binds checked original content, and the edited fingerprint binds the exact checked revision. These digests support comparison. Authorization still comes from independent scope and state. Issuance validates identity and payload, reconciles an uncertain acknowledgement by exact reread, and suppresses delivery when subsequent observed authority or original payload differs. Expiry or observed withdrawal denies reads. Production storage, access policy, restart behavior and a guarantee about unobserved withdrawal have not been verified.

The offline controller checks current source, the original, and explicit approval again before passing a compatible result to a synchronous synthetic duplicate guard. Preview review is local UI state. The application does not contain an institutional approval or authorized publication binding. The new protected student comparison and stored transcript display are in the accepted external P7-C01 candidate. Production student authorization must independently enforce result ownership.

## 6. Error handling and reliability

- The client uses one cooperative deadline across request, response, retry and cleanup. It bounds raw and generated response size, disallows redirects, and treats malformed JSON and structure as failures. HTTPX errors are sanitized.
- With the optional retry enabled, eligible pre-response connection/pool failures or HTTP 429, 500, 502, 503 and 504 may retry once if the delay and remaining budget permit. Response-body read failures are not replayed. Other HTTP statuses, malformed successful responses and invalid configuration are not retryable. Cancellation propagates, including during response handling and retry. Deadline bounds the cooperative workflow and is not a measured service SLA.
- `FeedbackService` may try a single template candidate for allowlisted transient provider failures and unsuitable provider content such as malformed JSON, invalid evidence references, or detected new grades. The template requires renewed eligibility and the same common validation. Mark, source or fingerprint integrity failure, invalid configuration, and nonsupported provider statuses can block this transition. An invalid fallback results in teacher review with no usable draft. Every usable fallback remains a reviewable draft.
- Missing binding, unverified commitment, expiry, or a changed source fail closed. No generation response or successful edit authorizes a result write.

## 7. Testing instructions

Phase 8 used Python 3.12.7, HTTPX 0.27.0 and 0.28.1, Node 24.14.1, TypeScript 5.9.3, and cached Chromium 134.0.6998.35. The commands below reuse the Phase 8 evidence launchers. `$review` is the external evidence directory on the verification machine and `$python` points to the accepted interpreter. Keep the repository as the PowerShell working directory when calling the launcher.

```powershell
& $python -B (Join-Path $review 'evidence/run-phase8.py') backend-base-0.27.0
& $python -B (Join-Path $review 'evidence/run-phase8.py') backend-release-0.27.0
& $python -B (Join-Path $review 'evidence/run-phase8.py') backend-base-0.28.1
& $python -B (Join-Path $review 'evidence/run-phase8.py') backend-release-0.28.1
& $python -B (Join-Path $review 'evidence/run-phase8.py') installed-frontend
& $python -B (Join-Path $review 'evidence/run-phase8.py') installed-typescript
& $python -B (Join-Path $review 'evidence/run-phase8.py') ir5-0.27.0
& $python -B (Join-Path $review 'evidence/run-phase8.py') ir5-0.28.1
```

The runner preserves installed imports and starts the actual offline guard. Node unit tests use the guard with `--test --test-reporter=tap tests/*.test.cjs`; TypeScript uses `--noEmit --incremental false --listFiles`. The controlled bridge uses local standard input/output and in-process ASGI. The demonstration uses `httpx.MockTransport` for direct Gemini-adapter tests and no live model call. Chromium uses synthetic records and local HTML. The evidence package contains exact launch commands and receipts for replay.

The trusted Supabase source adapter has focused offline tests, runnable from `backend` with `python -m unittest discover -s tests -p "test_feedback_supabase_sources.py"`. These tests use an HTTPX mock transport and do not contact Supabase.

Phase 8 executed all 430 distinct installed permanent tests, comprising 346 backend test identities under each HTTPX version and 84 frontend identities. The external combined P7-C01 frontend had 88 tests and full candidate TypeScript passed. Its 434 combined count includes the same 346 backend identities and is not an installed count. IR5 ran 22 controlled cases per HTTPX version. The 54 mounted installed-source checks and the 14-case P7-C01 run share four installed student checks. The P7-C01 run adds ten distinct candidate mounts.

## 8. Known limitations

The Supabase adapter is opt-in and requires its migration and controlled synthetic enrollments; it does not enroll the existing sample or real assessment rows. Effective production session lifecycle, runtime registry enrollment, shared original-candidate state and lifecycle, and actual assessment-page binding remain deferred. The three accepted P7-C01 shared source and test candidates are external. The store proposal guards tagged mark corrections and does not connect actual release.

Institutional approval and transactional publication remain unavailable. Durability, distributed consistency, restart, retention and capacity guarantees have not been established. Live Gemini execution, deployment, provider model availability and semantic feedback quality need separate controlled verification. No actual student data or live provider was used for this increment.

## 9. Future agent integration

`FeedbackService → FeedbackGenerator → AgentFeedbackGenerator` is the planned extension seam. An agent can reuse the provider boundary, prompts, input and output schemas, exact identities, common validation and template policy. Its own implementation may need independently authorized tools, state management, bounded steps and retries, observability and appropriate validation between steps. A future asynchronous workflow may require a deliberate client and service contract change. This increment contains no agent implementation.
