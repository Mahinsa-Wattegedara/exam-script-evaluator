const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ts = require("typescript");

function loadFeedback(fetchImpl = async () => assert.fail("Unexpected fetch")) {
  const load = (file, localRequire) => {
    const source = path.join(__dirname, "../src/lib", file);
    const code = ts.transpileModule(fs.readFileSync(source, "utf8"), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true },
    }).outputText;
    const exports = {};
    vm.compileFunction(code, ["exports", "require", "fetch"], { filename: source })(exports, localRequire, fetchImpl);
    return exports;
  };
  const ocr = load("mock-ocr.ts", (name) => {
    assert.equal(name, "./sample-layout.json");
    return JSON.parse(fs.readFileSync(path.join(__dirname, "../src/lib/sample-layout.json"), "utf8"));
  });
  const logic = load("logic.ts", (name) => {
    assert.equal(name, "./mock-ocr");
    return ocr;
  });
  return load("feedback.ts", (name) => {
    if (name === "./logic") return logic;
    assert.fail("Unexpected import " + name);
  });
}

const inputDigest = "a".repeat(64);
const originalDigest = "b".repeat(64);
const editedDigest = "c".repeat(64);
const timestamp = "2026-01-01T00:00:00.123456Z";
const flags = { requires_teacher_review: true, real_publication_allowed: false };
const text = "  Connect objects and classes to encapsulation so each example has a clear purpose. "
  + "Write a Python example containing a parent class and a subclass, and explain how inheritance enables code reuse. "
  + "Use the rubric to compare your café examples with the relevant criterion.\n\t";

function fixture(blank = false) {
  const question = { id: "q1", prompt: "Explain the main concepts of object-oriented programming." };
  const assessmentId = "demo-assessment";
  const script = { id: "internal-script", pseudonymousCode: "SCR-DEMO-001", images: [] };
  const answer = { answer_id: "demo-answer-001", script_code: script.pseudonymousCode, transcript_version: 2 };
  const spans = blank ? [] : [
    { id: "span-c1", text: "Classes define objects.", regionId: "r1", line: 1 },
    { id: "span-c2", text: "Encapsulation groups data and methods within a class.", regionId: "r1", line: 1 },
  ];
  const state = {
    assessment: { id: assessmentId, questions: [question] },
    identityMap: [{ realStudentId: "synthetic-student", pseudonymousCode: script.pseudonymousCode }],
    scripts: [script], regions: [],
    answers: [{
      id: answer.answer_id, scriptId: script.id, questionId: question.id, regionIds: blank ? [] : ["r1"],
      blankConfirmed: blank, blankDetected: blank, activeVersion: 2, routingStatus: "READY_FOR_AI",
      versions: [{ version: 2, approvalStatus: "APPROVED", extractionStatus: "EXTRACTED", spans, flags: [] }],
    }],
  };
  const exactCriteria = {
    C1: { max_marks: "2", allowed_partial_marks: ["0.5", "1"] },
    C2: { max_marks: "3", allowed_partial_marks: ["0.5", "1", "1.25", "2"], selected_partial_mark: "0.5" },
    C3: { max_marks: "5", allowed_partial_marks: ["1", "2", "2.5", "3", "4"] },
  };
  const criteria = Object.entries(exactCriteria).map(([id, row], i) => ({
    id, description: ["Objects and classes", "Encapsulation", "Inheritance"][i],
    maxMarks: Number(row.max_marks), allowedPartialCredits: row.allowed_partial_marks.map(Number),
  }));
  return {
    state, studentId: "synthetic-student", question, answer,
    rubricBinding: { assessment_id: assessmentId, question_id: question.id, rubric_id: "demo-rubric", rubric_version: 1 },
    approvedRubric: {
      rubricId: "demo-rubric", assessmentId, questionId: question.id, version: 1,
      approvedAt: timestamp, approvedBy: "synthetic-teacher", question: { ...question, criteria },
    },
    criterionStatuses: blank ? { C1: "MISSING", C2: "MISSING", C3: "MISSING" } : { C1: "COVERED", C2: "PARTIAL", C3: "MISSING" },
    partialMarks: blank ? {} : { C2: 0.5 }, exactCriteria,
    markingEvidence: blank ? {} : { C1: ["span-c1"], C2: ["span-c2"] },
  };
}

const build = (api = loadFeedback(), input = fixture()) => {
  const result = api.buildFeedbackGenerationRequest(input);
  assert.equal(result.ok, true, result.error);
  return result;
};
function marks(request) {
  return {
    criteria: request.criteria.map(({ criterion_id, status, awarded_marks }, i) => ({
      criterion_id, status, awarded_marks, max_marks: ["2.0", "3.0", "5.0"][i],
    })),
    total_awarded: request.criteria.every((row) => row.status === "MISSING") ? "0" : "2.50",
    total_maximum: "10",
  };
}
function generated(request, mode = "template", status = "validated_candidate") {
  const source = mode === "llm" && status === "validated_candidate" ? "llm_api" : "template";
  const fallback = status === "validated_fallback";
  const warning = "The LLM candidate was unavailable or unsuitable. A validated template was used. Teacher review is required.";
  const common = { ...flags, status, requested_mode: mode, fallback_attempted: fallback, message: "Safe outcome.", warnings: [] };
  if (status === "needs_teacher_review") {
    return { ...common, returned_source: null, draft: null, trusted_mark_summary: null,
      input_fingerprint: null, original_content_fingerprint: null, failure_reason: "provider_rejected_request" };
  }
  return { ...common, returned_source: source, trusted_mark_summary: marks(request),
    input_fingerprint: inputDigest, original_content_fingerprint: originalDigest,
    failure_reason: fallback ? "provider_unavailable" : null,
    warnings: fallback ? [warning] : [],
    draft: { feedback_text: text, criterion_ids: ["C1", "C2", "C3"], evidence_span_ids: ["span-c1", "span-c2"],
      generated_by: source, status: "draft_ready", warnings: [], input_fingerprint: inputDigest, generated_at: timestamp },
  };
}
function context(api) {
  const { request, maximums } = build(api);
  const original = { request, maximums, input_fingerprint: inputDigest, original_content_fingerprint: originalDigest,
    generated_by: "template", generated_at: timestamp };
  const edit = api.buildFeedbackEditRequest(original, { edited_text: text, criterion_ids: ["C3", "C1", "C2"],
    evidence_span_ids: ["span-c2", "span-c1"] });
  assert.ok(edit);
  return { request, maximums, original, edit };
}
function edited(edit) {
  return { ...flags, status: "checks_passed", issues: [], word_count: 43, trusted_mark_summary: marks(edit),
    candidate: { feedback_text: edit.edited_text, criterion_ids: edit.criterion_ids, evidence_span_ids: edit.evidence_span_ids,
      input_fingerprint: inputDigest, original_content_fingerprint: originalDigest, edited_content_fingerprint: editedDigest,
      original_generation_source: "template", original_generated_at: timestamp },
  };
}

test("A: mixed public allowlist and exact associations preserve the Phase 1 input", () => {
  const api = loadFeedback();
  const input = fixture();
  const original = structuredClone(input);
  const { request, maximums } = build(api, input);
  assert.deepEqual(request.criteria, [
    { criterion_id: "C1", status: "COVERED", awarded_marks: "2", evidence_span_ids: ["span-c1"] },
    { criterion_id: "C2", status: "PARTIAL", awarded_marks: "0.5", evidence_span_ids: ["span-c2"] },
    { criterion_id: "C3", status: "MISSING", awarded_marks: "0", evidence_span_ids: [] },
  ]);
  assert.deepEqual(Object.keys(request).sort(), ["assessment_id", "question_id", "answer_id", "script_code", "rubric_id",
    "rubric_version", "transcript_version", "criteria"].sort());
  assert.deepEqual(maximums, { C1: "2", C2: "3", C3: "5" });
  assert.deepEqual(input, original);
  assert.equal(api.buildFeedbackCriteria(input.approvedRubric.question.criteria, input.criterionStatuses, input.partialMarks).criteria[1].awarded_marks, 0.5);
});

test("A/R: missing, duplicate, stale and unavailable source or rubric facts fail closed", async () => {
  const api = loadFeedback();
  const changes = [
    (x) => { delete x.criterionStatuses.C2; },
    (x) => { x.criterionStatuses.foreign = "MISSING"; },
    (x) => { x.criterionStatuses.C3 = "invalid"; },
    (x) => { x.approvedRubric.question.criteria[1].id = "C1"; },
    (x) => { x.approvedRubric.version = 2; },
    (x) => { x.answer.answer_id = "another-answer"; },
    (x) => { x.answer.transcript_version = 1; },
    (x) => { x.answer.script_code = "other-script"; },
    (x) => { x.state.answers[0].routingStatus = "NOT_EXTRACTED"; },
    (x) => { x.state.answers.push({ ...x.state.answers[0], questionId: "other-question" }); },
    (x) => { x.markingEvidence.C1 = ["foreign-span"]; },
    (x) => { x.state.assessment.questions = []; },
    (x) => { delete x.exactCriteria.C2; },
  ];
  for (const apply of changes) {
    const input = fixture();
    apply(input);
    assert.equal(api.buildFeedbackGenerationRequest(input).ok, false);
  }
  const x = fixture();
  const captured = [];
  const result = await api.loadBoundFeedbackCriteria(x.state.assessment, x.question, x.rubricBinding,
    x.criterionStatuses, x.partialMarks, async (scope) => { captured.push(scope); return x.approvedRubric; });
  assert.equal(result.ok, true);
  assert.deepEqual(captured, [{ assessmentId: "demo-assessment", questionId: "q1", version: 1 }]);
});

test("A/B: strict field, version, list and fixed-point request syntax", () => {
  const api = loadFeedback();
  const { request } = build(api);
  for (const initial of [
    { answer_id: undefined }, { answer_id: " q1" }, { question_id: "q1\n" }, { script_code: "x".repeat(101) },
    { rubric_version: 0 }, { transcript_version: "2" }, { transcript_version: Number.MAX_SAFE_INTEGER + 1 },
    { approval: true }, { expected_source: {} }, { input_fingerprint: "A".repeat(64) },
    { criteria: [] }, { criteria: [request.criteria[0], request.criteria[0]] },
    { criteria: Array.from({ length: 257 }, (_, i) => ({ ...request.criteria[0], criterion_id: "x" + i })) },
  ]) assert.equal(api.parseFeedbackGenerationRequest({ ...request, ...initial }), null);
  for (const value of [0.5, 0.50000000000000001, Infinity, NaN, "Infinity", "NaN", "+0.5", "-0.5", ".5", "5e-1",
    "00.5", "0.5 ", "0.5\n", "0.".padEnd(33, "5")]) {
    assert.equal(api.parseFeedbackGenerationRequest({ ...request, criteria: [
      { ...request.criteria[0], awarded_marks: value }, ...request.criteria.slice(1),
    ] }), null);
  }
  for (const references of [["span-c1", "span-c1"], [" x"], Array(257).fill("x"), ["x".repeat(257)]]) {
    assert.equal(api.parseFeedbackGenerationRequest({ ...request, criteria: [
      { ...request.criteria[0], evidence_span_ids: references }, ...request.criteria.slice(1),
    ] }), null);
  }
  assert.equal(api.parseFeedbackGenerationRequest({ ...request, criteria: [
    { ...request.criteria[0], description: "upstream authority" }, ...request.criteria.slice(1),
  ] }), null);
});

test("B/I: approved exact decimals preserve forms and reject rounded or unauthorized choices", () => {
  const api = loadFeedback();
  for (const value of ["0.5", "0.500", "1.25", "2"]) {
    const x = fixture();
    x.partialMarks.C2 = Number(value);
    x.exactCriteria.C2.selected_partial_mark = value;
    assert.equal(build(api, x).request.criteria[1].awarded_marks, value);
  }
  for (const value of ["0.50000000000000001", "1.24", "2.5"]) {
    const x = fixture();
    x.exactCriteria.C2.selected_partial_mark = value;
    assert.equal(api.buildFeedbackGenerationRequest(x).ok, false);
  }
  const projected = fixture();
  projected.exactCriteria.C2.allowed_partial_marks[0] = "0.50000000000000001";
  assert.equal(api.buildFeedbackGenerationRequest(projected).ok, false);
});

test("B–E: generated template, LLM, fallback and non-usable review outcomes", () => {
  const api = loadFeedback();
  const { request, maximums } = build(api);
  for (const [mode, status, source] of [["template", "validated_candidate", "template"],
    ["llm", "validated_candidate", "llm_api"], ["llm", "validated_fallback", "template"]]) {
    const checked = api.parseFeedbackGenerationResponse(generated(request, mode, status), request, maximums);
    assert.equal(checked.status, status);
    assert.equal(checked.returned_source, source);
    assert.equal(checked.draft.generated_by, source);
    assert.equal(checked.fallback_attempted, status === "validated_fallback");
    assert.equal(checked.warnings.length, status === "validated_fallback" ? 1 : 0);
  }
  const review = api.parseFeedbackGenerationResponse(generated(request, "llm", "needs_teacher_review"), request);
  assert.equal(review.status, "needs_teacher_review");
  assert.equal(review.draft, null);
  assert.equal(review.trusted_mark_summary, null);
});

test("E/M: inconsistent generation statuses, fields, provenance or bindings rejected", () => {
  const api = loadFeedback();
  const { request } = build(api);
  const result = generated(request);
  for (const change of [
    { draft: null }, { trusted_mark_summary: null }, { original_content_fingerprint: null }, { input_fingerprint: null },
    { input_fingerprint: originalDigest }, { returned_source: "provider" }, { fallback_attempted: true },
    { requested_mode: "llm" }, { requires_teacher_review: false }, { requires_teacher_review: undefined },
    { real_publication_allowed: true }, { status: "unknown" }, { status: "blocked_input" }, { status: "needs_teacher_review" },
    { draft: { ...result.draft, generated_at: "2026-02-31T00:00:00Z" } },
    { draft: { ...result.draft, status: "needs_teacher_review" } },
    { draft: { ...result.draft, criterion_ids: ["C1", "C2", "unknown"] } },
  ]) assert.equal(api.parseFeedbackGenerationResponse({ ...result, ...change }, request), null);
  assert.equal(api.parseFeedbackGenerationResponse(result, { ...request, input_fingerprint: originalDigest }), null);
});

test("F: exact edit text and identity are separate from marking associations", () => {
  const api = loadFeedback();
  const { edit, original, request } = context(api);
  assert.equal(edit.edited_text, text);
  assert.deepEqual(edit.criteria, request.criteria);
  assert.deepEqual(edit.evidence_span_ids, ["span-c2", "span-c1"]);
  assert.equal(edit.input_fingerprint, original.input_fingerprint);
  assert.equal(edit.original_content_fingerprint, original.original_content_fingerprint);
  for (const change of [{ input_fingerprint: undefined }, { original_content_fingerprint: null }, { original_draft: {} },
    { criterion_ids: ["C1", "C1"] }, { evidence_span_ids: ["a", "a"] }, { edited_text: "\ud800" }, { edited_text: "\udc00" },
    { edited_text: "é".repeat(16385) }]) assert.equal(api.parseFeedbackEditRequest({ ...edit, ...change }), null);
  const exact = "é".repeat(16382) + "😀";
  assert.equal(new TextEncoder().encode(exact).length, 32768);
  assert.equal(api.parseFeedbackEditRequest({ ...edit, edited_text: exact }).edited_text, exact);
});

test("G/M: edit response rejects changed text, order, fingerprints, provenance and timestamp", () => {
  const api = loadFeedback();
  const { edit, original } = context(api);
  const response = edited(edit);
  const checked = api.parseFeedbackEditResponse(response, edit, original);
  assert.equal(checked.candidate.edited_content_fingerprint, editedDigest);
  assert.equal(checked.candidate.feedback_text, text);
  for (const change of [{ feedback_text: text.trim() }, { criterion_ids: ["C1", "C2", "C3"] },
    { evidence_span_ids: ["span-c1", "span-c2"] }, { input_fingerprint: editedDigest },
    { original_content_fingerprint: editedDigest }, { edited_content_fingerprint: undefined },
    { original_generation_source: "llm_api" }, { original_generated_at: "2026-01-01T00:00:00.123455Z" },
  ]) assert.equal(api.parseFeedbackEditResponse({ ...response, candidate: { ...response.candidate, ...change } }, edit, original), null);
  const zoneEquivalent = { ...response, candidate: { ...response.candidate, original_generated_at: "2026-01-01T05:30:00.123456+05:30" } };
  assert.ok(api.parseFeedbackEditResponse(zoneEquivalent, edit, original));
});

test("H/Q: failed edits are typed, retain no candidate or marks, and use safe issue text", () => {
  const api = loadFeedback();
  const { edit, original } = context(api);
  const response = { ...flags, status: "failed_checks", candidate: null, trusted_mark_summary: null, word_count: 7,
    issues: [{ code: "word_count_out_of_range", message: "PRIVATE-SYNTHETIC-UPSTREAM" }] };
  const result = api.parseFeedbackEditResponse(response, edit, original);
  assert.equal(result.status, "failed_checks");
  assert.equal(result.candidate, null);
  assert.doesNotMatch(JSON.stringify(result), /PRIVATE/);
  assert.equal(api.parseFeedbackEditResponse({ ...response, issues: [] }, edit, original), null);
  assert.equal(api.parseFeedbackEditResponse({ ...response, candidate: edited(edit).candidate }, edit, original), null);
  assert.equal(api.parseFeedbackEditResponse({ ...response, trusted_mark_summary: marks(edit) }, edit, original), null);
});

test("G/N: exact mark-summary check rejects numeric, changed, duplicate and inconsistent values", () => {
  const api = loadFeedback();
  const { request, maximums } = build(api);
  const response = generated(request);
  const change = (i, row) => response.trusted_mark_summary.criteria.map((item, j) => i === j ? { ...item, ...row } : item);
  for (const summary of [
    { total_awarded: 2.5 }, { total_awarded: "2.50000000000000001" }, { total_maximum: "11" },
    { criteria: change(1, { awarded_marks: 0.5 }) }, { criteria: change(1, { awarded_marks: "0.50000000000000001" }) },
    { criteria: change(1, { status: "COVERED" }) }, { criteria: change(1, { criterion_id: "C1" }) },
    { criteria: change(1, { criterion_id: "unknown" }) }, { criteria: change(1, { max_marks: "0.4" }) },
    { criteria: change(2, { max_marks: "6" }), total_maximum: "11" },
    { criteria: change(0, { awarded_marks: "0.5", status: "PARTIAL" }).map((row, i) => i === 1 ? { ...row, awarded_marks: "2" } : row) },
  ]) assert.equal(api.parseFeedbackGenerationResponse({ ...response,
    trusted_mark_summary: { ...response.trusted_mark_summary, ...summary },
  }, request, maximums), null);
  const equivalent = { ...response, trusted_mark_summary: { ...response.trusted_mark_summary,
    criteria: change(1, { awarded_marks: "5.000E-1" }), total_awarded: "2.500", total_maximum: "1E+1" } };
  assert.ok(api.parseFeedbackGenerationResponse(equivalent, request, maximums));
});

test("G: confirmed blank is independently mapped and retains exact zero", () => {
  const api = loadFeedback();
  const input = fixture(true);
  const result = build(api, input);
  assert.ok(result.request.criteria.every((row) => row.awarded_marks === "0" && row.evidence_span_ids.length === 0));
  const response = generated(result.request);
  response.draft.evidence_span_ids = [];
  assert.equal(api.parseFeedbackGenerationResponse(response, result.request, result.maximums).trusted_mark_summary.total_awarded, "0");
  input.state.answers[0].routingStatus = "NOT_EXTRACTED";
  assert.equal(api.buildFeedbackGenerationRequest(input).ok, false);
});

test("H: browser transport detaches its request, uses only the proxy paths, and preserves edit identity", async () => {
  const calls = [];
  const controller = new AbortController();
  const api = loadFeedback(async (url, init) => {
    calls.push({ url, init });
    const snapshot = JSON.parse(init.body);
    return Response.json(url.endsWith("/generate") ? generated(snapshot) : edited(snapshot));
  });
  const { request, maximums } = build(api);
  const pending = api.requestFeedback(request, controller.signal, maximums);
  request.criteria[0].awarded_marks = "99";
  const outcome = await pending;
  assert.equal(outcome.ok, true);
  assert.equal(outcome.original.request.criteria[0].awarded_marks, "2");
  const revision = { edited_text: text, criterion_ids: ["C1", "C2", "C3"], evidence_span_ids: [] };
  const edit = api.buildFeedbackEditRequest(outcome.original, revision);
  assert.equal((await api.validateEditedFeedback(edit, outcome.original, controller.signal)).ok, true);
  assert.equal((await api.validateEditedFeedback({ ...edit, answer_id: "outside" }, outcome.original)).kind, "invalid_request");
  assert.equal((await api.validateEditedFeedback(edit, null)).kind, "invalid_request");
  assert.deepEqual(calls.map((item) => item.url), ["/api/feedback/generate", "/api/feedback/validate"]);
  for (const { init } of calls) {
    assert.equal(init.signal, controller.signal);
    assert.equal(init.cache, "no-store");
    assert.equal(init.redirect, "error");
    assert.equal(init.credentials, "same-origin");
    assert.equal(init.headers.Authorization, undefined);
  }
});

test("H/P/Q: browser HTTP and network failures remain safe and are never retried", async () => {
  const statuses = [401, 403, 404, 409, 422, 503, 500, 504];
  let calls = 0;
  const api = loadFeedback(async () => {
    const index = calls++;
    if (index === statuses.length) throw new Error("PRIVATE-EXCEPTION");
    return Response.json({ detail: "PRIVATE-UPSTREAM" }, { status: statuses[index] });
  });
  const { request, edit, original } = context(api);
  for (const status of statuses) {
    const result = await api.requestFeedback(request);
    assert.deepEqual({ ok: result.ok, kind: result.kind, status: result.status }, { ok: false, kind: "http_error", status });
    assert.doesNotMatch(result.message, /PRIVATE/);
  }
  const failedEdit = await api.validateEditedFeedback(edit, original);
  assert.equal(failedEdit.kind, "unavailable");
  assert.equal(calls, statuses.length + 1);
  assert.doesNotMatch(failedEdit.message, /PRIVATE/);
});

test("H/L: malformed, mislabeled and oversized browser responses are non-usable", async () => {
  const responses = [
    new Response("{", { headers: { "content-type": "application/json" } }),
    new Response(JSON.stringify({ status: "fake" })),
    new Response(" ".repeat(512 * 1024 + 1), { headers: { "content-type": "application/json" } }),
    Response.json({ status: "validated_candidate" }),
  ];
  const api = loadFeedback(async () => responses.shift());
  const { request } = build(api);
  for (let i = 0; i < 4; i++) assert.equal((await api.requestFeedback(request)).kind, "invalid_response");
  assert.equal(responses.length, 0);
});

test("H/O: browser cancellation while consuming response bytes is distinguishable", async () => {
  const controller = new AbortController();
  let cancelled = false;
  let calls = 0;
  const api = loadFeedback(async () => {
    calls++;
    return new Response(new ReadableStream({
      start(stream) { stream.enqueue(new TextEncoder().encode("{")); queueMicrotask(() => controller.abort()); },
      cancel() { cancelled = true; },
    }), { headers: { "content-type": "application/json" } });
  });
  const { request } = build(api);
  assert.deepEqual(await api.requestFeedback(request, controller.signal), { ok: false, kind: "cancelled" });
  assert.equal(cancelled, true);
  assert.deepEqual(await api.requestFeedback(request, controller.signal), { ok: false, kind: "cancelled" });
  assert.equal(calls, 1);
});


const oneWordEach = (count) => Array(count).fill("inheritance-example").join(" ");

test("Corrections: generated template, LLM and fallback enforce 40 to 100 actual words", () => {
  const api = loadFeedback();
  const { request, maximums } = build(api);
  const candidates = [
    ["template", "validated_candidate"],
    ["llm", "validated_candidate"],
    ["llm", "validated_fallback"],
  ];
  for (const [mode, status] of candidates) {
    const initial = generated(request, mode, status);
    for (const count of [0, 1, 39, 40, 100, 101]) {
      const feedback_text = count === 1 ? "Hi" : oneWordEach(count);
      const result = api.parseFeedbackGenerationResponse({
        ...initial, draft: { ...initial.draft, feedback_text },
      }, request, maximums);
      if (count === 40 || count === 100) {
        assert.equal(result?.draft.feedback_text, feedback_text, mode + " " + status);
        assert.equal(result?.status, status);
      } else {
        assert.equal(result, null, mode + " " + status + " with " + count + " words");
      }
    }
  }
});

test("Corrections: Python whitespace and Unicode token boundaries preserve the submitted text", () => {
  const api = loadFeedback();
  const { request, maximums, original, edit } = context(api);
  // These follow Python str.isspace(), including separators JS does not split on.
  const separators = [
    " ", "\t", "\n", "\r", "\v", "\f", "\r\n", " \t   ",
    "\u001c", "\u001d", "\u001e", "\u001f", "\u0085", "\u00a0", "\u1680",
    "\u2000", "\u2001", "\u2002", "\u2003", "\u2004", "\u2005", "\u2006",
    "\u2007", "\u2008", "\u2009", "\u200a", "\u2028", "\u2029", "\u202f", "\u205f", "\u3000",
  ];
  // Exactly 40 tokens. FEFF is not a Python whitespace separator.
  const tokens = Array.from({ length: 40 }, (_, i) => ["café", "漢字", "self-review", "a\uFEFFb"][i % 4]);
  const exactText = "\u001c\t " + tokens.map((token, i) => token + separators[i % separators.length]).join("") + "\r\n\u3000";
  const generatedWire = generated(request);
  const checkedGeneration = api.parseFeedbackGenerationResponse({
    ...generatedWire, draft: { ...generatedWire.draft, feedback_text: exactText },
  }, request, maximums);
  assert.equal(checkedGeneration?.draft.feedback_text, exactText);
  const revision = api.parseFeedbackEditRequest({ ...edit, edited_text: exactText });
  assert.equal(revision?.edited_text, exactText);
  const wire = { ...edited(revision), word_count: 40 };
  assert.equal(api.parseFeedbackEditResponse(wire, revision, original)?.candidate.feedback_text, exactText);
  assert.equal(api.parseFeedbackEditResponse({ ...wire, word_count: 41 }, revision, original), null);
});

test("Corrections: edited success requires actual bounded word count and an exact report", async () => {
  const calls = [];
  const failedChecks = { ...flags, status: "failed_checks", candidate: null, trusted_mark_summary: null, word_count: 0,
    issues: [{ code: "empty_feedback", message: "Provide edited feedback." }] };
  const api = loadFeedback(async (url, init) => {
    calls.push({ url, json: JSON.parse(init.body) });
    return Response.json(failedChecks);
  });
  const { original, edit } = context(api);
  for (const count of [0, 1, 39, 40, 100, 101]) {
    const revision = api.parseFeedbackEditRequest({ ...edit, edited_text: oneWordEach(count) });
    assert.ok(revision, "unsuitable wording can still be sent for backend checks");
    const wire = { ...edited(revision), word_count: count >= 40 && count <= 100 ? count : 40 };
    const checked = api.parseFeedbackEditResponse(wire, revision, original);
    if (count === 40 || count === 100) {
      assert.equal(checked?.candidate.feedback_text, revision.edited_text);
      assert.equal(checked?.word_count, count);
    } else {
      assert.equal(checked, null, "false success for " + count + " words");
    }
  }
  const revision = { ...edit, edited_text: "" };
  assert.equal(api.parseFeedbackEditResponse({ ...edited(revision), word_count: 40 }, revision, original), null);
  const exact = edited(edit);
  for (const count of [40, 42, 44, 100]) {
    assert.equal(api.parseFeedbackEditResponse({ ...exact, word_count: count }, edit, original), null);
  }
  const result = await api.validateEditedFeedback(revision, original);
  assert.equal(result.response?.status, "failed_checks");
  assert.equal(result.response.candidate, null);
  assert.equal(result.response.trusted_mark_summary, null);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/api/feedback/validate");
  assert.equal(calls[0].json.edited_text, "");
});

test("Corrections: edited success requires every criterion once and keeps the requested order", () => {
  const api = loadFeedback();
  const { original, edit } = context(api);
  assert.deepEqual(edit.criterion_ids, ["C3", "C1", "C2"]);
  assert.deepEqual(api.parseFeedbackEditResponse(edited(edit), edit, original)?.candidate.criterion_ids, edit.criterion_ids);

  for (const ids of [[], ["C3", "C1"], ["C3", "C1", "unknown"]]) {
    const revision = api.parseFeedbackEditRequest({ ...edit, criterion_ids: ids });
    assert.ok(revision, "backend may report an unsuitable revision");
    assert.equal(api.parseFeedbackEditResponse(edited(revision), revision, original), null);
  }
  const duplicate = { ...edit, criterion_ids: ["C3", "C1", "C1"] };
  assert.equal(api.parseFeedbackEditRequest(duplicate), null);
  assert.equal(api.parseFeedbackEditResponse(edited(duplicate), duplicate, original), null);
  const wire = edited(edit);
  wire.candidate.criterion_ids = ["C1", "C2", "C3"];
  assert.equal(api.parseFeedbackEditResponse(wire, edit, original), null);
});
