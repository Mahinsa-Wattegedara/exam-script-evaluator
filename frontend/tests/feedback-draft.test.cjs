const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ts = require("typescript");

function loadLifecycle(fetchImpl = async () => assert.fail("Unexpected fetch")) {
  const modules = new Map();
  function load(name) {
    if (modules.has(name)) return modules.get(name);
    const source = path.join(__dirname, "../src/lib", name);
    const content = fs.readFileSync(source, "utf8");
    if (name.endsWith(".json")) return JSON.parse(content);
    const { outputText } = ts.transpileModule(content, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true },
    });
    const exports = {};
    const imports = {
      "./feedback": "feedback.ts", "./logic": "logic.ts", "./mock-ocr": "mock-ocr.ts",
      "./sample-layout.json": "sample-layout.json",
    };
    vm.compileFunction(outputText, ["exports", "require", "fetch"], { filename: source })(exports, (id) => {
      assert.ok(Object.hasOwn(imports, id), "Unexpected import " + id);
      return load(imports[id]);
    }, fetchImpl);
    modules.set(name, exports);
    return exports;
  }
  return { ...load("feedback-draft-state.ts"), api: load("feedback.ts") };
}

const originalText = "  Connect objects and classes to encapsulation so each example has a clear purpose. "
  + "Write a Python example containing a parent class and a subclass, and explain how inheritance enables code reuse. "
  + "Use the rubric to compare your caf\u00e9 examples with the relevant criterion.\n\t";
const editedText = originalText.replace("caf\u00e9", "\u6f22\u5b57").replace("\n", "\r\n");
const inputHash = "a".repeat(64);
const originalHash = "b".repeat(64);
const editHash = "c".repeat(64);
const timestamp = "2026-01-01T00:00:00.123456Z";
const reviewFlags = { requires_teacher_review: true, real_publication_allowed: false };
const refs = { criterion_ids: ["C3", "C1", "C2"], evidence_span_ids: ["span-c2", "span-extra", "span-c1"] };
const raw = "private_error_marker_sample";

function selection() {
  return {
    status: "ready", sessionScope: "synthetic-session-1", sourceIdentity: "synthetic-source-1",
    maximums: { C1: "2", C2: "3", C3: "5" },
    request: {
      assessment_id: "demo-assessment", question_id: "q1", answer_id: "demo-answer-001",
      script_code: "SCR-DEMO-001", rubric_id: "demo-rubric", rubric_version: 1, transcript_version: 2,
      criteria: [
        { criterion_id: "C1", status: "COVERED", awarded_marks: "2", evidence_span_ids: ["span-c1", "span-extra"] },
        { criterion_id: "C2", status: "PARTIAL", awarded_marks: "0.5", evidence_span_ids: ["span-c2"] },
        { criterion_id: "C3", status: "MISSING", awarded_marks: "0", evidence_span_ids: [] },
      ],
    },
  };
}

function marks(r) {
  return {
    criteria: r.criteria.map(({ evidence_span_ids, ...row }, i) => ({ ...row, max_marks: ["2.0", "3.0", "5.0"][i] })),
    total_awarded: "2.5",
    total_maximum: "10",
  };
}

function generated(request, status = "validated_candidate", requestedMode = "template", text = originalText) {
  const fallback = status === "validated_fallback";
  const fallbackWarning = "The LLM candidate was unavailable or unsuitable. A validated template was used. Teacher review is required.";
  const base = { ...reviewFlags, status, requested_mode: requestedMode, fallback_attempted: fallback, message: "Safe generation outcome." };
  if (status === "needs_teacher_review") {
    return { ...base, returned_source: null, trusted_mark_summary: null, draft: null, warnings: [],
      input_fingerprint: null, original_content_fingerprint: null, failure_reason: "provider_rejected_request" };
  }
  const source = requestedMode === "llm" && !fallback ? "llm_api" : "template";
  return { ...base, returned_source: source, trusted_mark_summary: marks(request), failure_reason: fallback ? "provider_unavailable" : null,
    input_fingerprint: inputHash, original_content_fingerprint: originalHash, warnings: fallback ? [fallbackWarning] : [],
    draft: { ...structuredClone(refs), feedback_text: text, generated_by: source, status: "draft_ready",
      warnings: [], generated_at: timestamp, input_fingerprint: inputHash },
  };
}

function checksPassed(edit, original) {
  return { ...reviewFlags, status: "checks_passed", trusted_mark_summary: marks(edit), word_count: 43, issues: [],
    candidate: {
      feedback_text: edit.edited_text, criterion_ids: edit.criterion_ids, evidence_span_ids: edit.evidence_span_ids,
      input_fingerprint: inputHash, original_content_fingerprint: originalHash, edited_content_fingerprint: editHash,
      original_generation_source: original.generated_by, original_generated_at: timestamp,
    },
  };
}

const issue = { code: "word_count_out_of_range", message: "Use between 40 and 100 words." };
const failedChecks = { ...reviewFlags, status: "failed_checks", candidate: null, trusted_mark_summary: null, word_count: 7, issues: [issue] };

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

function driver(runtime = loadLifecycle(), transport) {
  const requests = [];
  function queue(kind, [request, binding, signal]) {
    const response = deferred();
    requests.push({ kind, request, binding, signal, ...response });
    return response.promise;
  }
  const api = transport ?? {
    requestFeedback: (request, signal, maximums) => queue("generate", [request, maximums, signal]),
    validateEditedFeedback: (...args) => queue("validate", args),
  };
  const controller = runtime.createFeedbackDraftController(api);
  const view = controller.getSnapshot;
  const choose = (value) => controller.select(runtime.prepareFeedbackSelection(value));
  const draft = () => view().draft;
  const actions = () => runtime.feedbackDraftActions(view());
  controller.connect();
  choose(selection());

  function answerGeneration(call, status, mode, text) {
    const response = generated(call.request, status, mode, text);
    const original = response.draft ? {
      request: structuredClone(call.request), maximums: structuredClone(call.binding),
      input_fingerprint: inputHash, original_content_fingerprint: originalHash,
      generated_by: response.returned_source, generated_at: timestamp,
    } : null;
    call.resolve({ ok: true, response, original });
    return { response, original };
  }

  async function generate(status, mode) {
    const done = controller.generate(view());
    const call = requests.at(-1);
    answerGeneration(call, status, mode);
    await done;
  }

  return { controller, view, draft, actions, choose, requests, answerGeneration, generate };
}

test("ready inputs use a detached exact request and missing prerequisites block generation", async () => {
  const lifecycle = loadLifecycle();
  const d = driver(lifecycle);
  assert.equal(d.actions().canGenerate, true);
  const input = selection();
  const pristine = structuredClone(input);
  d.choose(input);
  const pending = d.controller.generate(d.view());
  assert.deepEqual(input, pristine);
  assert.notEqual(d.requests[0].request, input.request);
  assert.notEqual(d.requests[0].request.criteria[0].evidence_span_ids, input.request.criteria[0].evidence_span_ids);
  input.request.criteria[0].evidence_span_ids.push("later-caller-mutation");
  input.maximums.C2 = "4";
  assert.deepEqual(d.requests[0].request, pristine.request);
  assert.deepEqual(d.requests[0].binding, pristine.maximums);
  d.answerGeneration(d.requests[0]);
  await pending;

  const invalid = [
    { status: "unavailable", reason: "source" },
    { ...selection(), sessionScope: "" },
    { ...selection(), sourceIdentity: "" },
    { ...selection(), maximums: { C1: "2", C2: "3" } },
    { ...selection(), maximums: { C1: "2", C2: 3, C3: "5" } },
    { ...selection(), request: { ...selection().request, input_fingerprint: "invalid" } },
    { ...selection(), request: { ...selection().request, transcript_version: 0 } },
    { ...selection(), request: { ...selection().request, unauthorized_field: "synthetic" } },
  ];
  for (const value of invalid) {
    d.choose(value);
    assert.equal(d.draft().phase, "unavailable");
    assert.equal(d.actions().canGenerate, false);
    await d.controller.generate(d.view());
  }
  assert.equal(d.requests.length, 1);
});

test("equivalent props preserve the draft and each exact selection fact invalidates it", async () => {
  const d = driver();
  const changes = [
    (x) => { x.request.assessment_id = "another-assessment"; },
    (x) => { x.request.question_id = "q2"; },
    (x) => { x.request.answer_id = "demo-answer-002"; },
    (x) => { x.request.script_code = "SCR-DEMO-002"; },
    (x) => { x.request.rubric_id = "another-rubric"; },
    (x) => { x.request.rubric_version += 1; },
    (x) => { x.request.transcript_version += 1; },
    (x) => { x.request.criteria[2].criterion_id = "C4"; x.maximums = { C1: "2", C2: "3", C4: "5" }; },
    (x) => { x.request.criteria[0].awarded_marks = "2.00"; },
    (x) => { x.request.criteria[0].evidence_span_ids.reverse(); },
    (x) => { x.request.criteria[1].evidence_span_ids = ["changed-span"]; },
    (x) => { x.maximums.C2 = "3.0"; },
    (x) => { x.request.input_fingerprint = inputHash; },
    (x) => { x.sourceIdentity += "-new"; },
    (x) => { x.sessionScope += "-new"; },
  ];
  for (const change of changes) {
    d.choose(selection());
    await d.generate();
    d.controller.confirm(d.view());
    const previous = d.view();
    const equivalent = selection();
    equivalent.maximums = { C3: "5", C2: "3", C1: "2" };
    d.choose(equivalent);
    assert.equal(d.view(), previous);
    assert.ok(d.draft().review);
    change(equivalent);
    d.choose(equivalent);
    assert.equal(d.draft().phase, "idle");
    d.controller.confirm(previous);
    assert.equal(d.actions().canReview, false);
  }
});

test("same-total changed decisions invalidate a reviewed original", async () => {
  const d = driver();
  await d.generate();
  d.controller.confirm(d.view());
  assert.ok(d.draft().review);
  const changed = selection();
  Object.assign(changed.request.criteria[0], { awarded_marks: "1", status: "PARTIAL" });
  Object.assign(changed.request.criteria[1], { awarded_marks: "1.5", status: "PARTIAL" });
  assert.equal(d.draft().original.response.trusted_mark_summary.total_awarded, "2.5");
  d.choose(changed);
  assert.deepEqual(d.draft(), { phase: "idle" });
  assert.equal(d.requests.length, 1);
});

test("deferred generation and validation each hold a synchronous, exclusive guard until matching completion", async () => {
  const d = driver();
  const ready = d.view();
  const pending = d.controller.generate(ready);
  await d.controller.generate(ready);
  await d.controller.generate(d.view());
  await d.controller.validate(d.view());
  assert.equal(d.requests.length, 1);
  assert.equal(d.actions().canGenerate, false);
  assert.equal(d.actions().canReview, false);
  d.answerGeneration(d.requests[0]);
  await pending;
  assert.equal(d.actions().canGenerate, true);
  const original = d.view();
  const checking = d.controller.validate(original);
  await d.controller.validate(original);
  await d.controller.validate(d.view());
  await d.controller.generate(d.view());
  assert.equal(d.requests.length, 2);
  assert.equal(d.actions().canReview, false);
  d.requests[1].resolve({ ok: false, kind: "http_error", status: 503, message: raw });
  await checking;
  assert.equal(d.draft().phase, "edit_error");
  assert.equal(d.actions().canValidate, true);
  assert.equal(d.requests.length, 2);
  const retry = d.controller.validate(d.view());
  const latest = d.requests[2];
  latest.resolve({ ok: true, response: checksPassed(latest.request, latest.binding) });
  await retry;
  assert.equal(d.draft().phase, "edited_validated");
  assert.equal(d.draft().review, null);
});

test("obsolete generation outcomes including a rejected promise cannot win an A to B to A race", async () => {
  for (const finish of [
    (d, r) => d.answerGeneration(r),
    (d, r) => d.answerGeneration(r, "validated_fallback", "llm"),
    (d, r) => d.answerGeneration(r, "needs_teacher_review", "llm"),
    (_, r) => r.resolve({ ok: false, kind: "http_error", status: 403, message: raw }),
    (_, r) => r.resolve({ ok: false, kind: "cancelled" }),
    (_, r) => r.reject(new Error(raw)),
  ]) {
    const d = driver();
    const a1 = d.controller.generate(d.view());
    const first = d.requests[0];
    const b = selection();
    b.request.answer_id = "demo-answer-002";
    b.request.script_code = "SCR-DEMO-002";
    d.choose(b);
    assert.equal(first.signal.aborted, true);
    assert.deepEqual(d.draft(), { phase: "idle" });
    d.choose(selection());
    const a2 = d.controller.generate(d.view());
    const second = d.requests[1];
    assert.notEqual(first.signal, second.signal);
    finish(d, first);
    await a1;
    assert.equal(d.draft().phase, "generating");
    await d.controller.generate(d.view());
    assert.equal(d.requests.length, 2);
    d.answerGeneration(second, "validated_candidate", "llm");
    await a2;
    assert.equal(d.draft().original.response.returned_source, "llm_api");
  }
});

test("a late successful A response cannot appear while B is selected", async () => {
  const d = driver();
  const pending = d.controller.generate(d.view());
  const b = selection();
  b.request.answer_id = "demo-answer-002";
  d.choose(b);
  d.answerGeneration(d.requests[0]);
  await pending;
  assert.equal(d.requests[0].signal.aborted, true);
  assert.equal(d.view().selection.request.answer_id, "demo-answer-002");
  assert.deepEqual(d.draft(), { phase: "idle" });
});

test("changed selections and A to B to A revisions reject late edited outcomes", async () => {
  for (const outcome of ["success", "failed_checks", "rejection"]) {
    const d = driver();
    await d.generate();
    d.controller.editText(d.view(), editedText);
    const capture = d.view();
    const a1 = d.controller.validate(capture);
    const first = d.requests[1];
    d.controller.editText(d.view(), "An interim revision.");
    assert.equal(first.signal.aborted, true);
    d.controller.editText(d.view(), editedText);
    assert.notEqual(capture.draft.revision.identity, d.draft().revision.identity);
    const a2 = d.controller.validate(d.view());
    const second = d.requests[2];
    if (outcome === "success") first.resolve({ ok: true, response: checksPassed(first.request, first.binding) });
    if (outcome === "failed_checks") first.resolve({ ok: true, response: failedChecks });
    if (outcome === "rejection") first.reject(new Error(raw));
    await a1;
    assert.equal(d.draft().phase, "validating_edit");
    await d.controller.validate(d.view());
    assert.equal(d.requests.length, 3);
    d.choose({ status: "unavailable", reason: "session" });
    assert.equal(second.signal.aborted, true);
    second.resolve({ ok: true, response: checksPassed(second.request, second.binding) });
    await a2;
    assert.deepEqual(d.draft(), { phase: "unavailable" });
  }
});

test("checked generation preserves exact marks, original identity and provenance; other outcomes cannot supply a draft", async () => {
  const d = driver();
  for (const [status, mode, source] of [
    ["validated_candidate", "template", "template"],
    ["validated_candidate", "llm", "llm_api"],
    ["validated_fallback", "llm", "template"],
  ]) {
    const done = d.controller.generate(d.view());
    const captured = d.answerGeneration(d.requests.at(-1), status, mode);
    await done;
    const { original, review } = d.draft();
    assert.notEqual(original.response, captured.response);
    assert.notEqual(original.context, captured.original);
    assert.ok(Object.isFrozen(original.response.draft.evidence_span_ids));
    assert.deepEqual(original.response, captured.response);
    assert.equal(original.response.returned_source, source);
    assert.equal(original.response.requested_mode, mode);
    assert.equal(original.response.trusted_mark_summary.total_awarded, "2.5");
    assert.equal(original.response.trusted_mark_summary.total_maximum, "10");
    assert.deepEqual(original.context.request.criteria, selection().request.criteria);
    assert.equal(original.context.input_fingerprint, inputHash);
    assert.equal(original.context.original_content_fingerprint, originalHash);
    assert.equal(original.response.requires_teacher_review, true);
    assert.equal(original.response.real_publication_allowed, false);
    assert.equal(review, null);
    if (status === "validated_fallback") assert.match(original.response.warnings[0], /validated template/);
    d.controller.confirm(d.view());
    assert.ok(d.draft().review);
  }
  const replacement = d.controller.generate(d.view());
  assert.deepEqual(d.draft(), { phase: "generating" });
  d.requests.at(-1).resolve({ ok: false, kind: "http_error", status: 503, message: raw });
  await replacement;
  assert.equal(d.draft().phase, "error");
  assert.equal(d.actions().canReview, false);
  assert.equal(d.requests.length, 4);
  await d.generate("needs_teacher_review", "llm");
  assert.deepEqual(d.draft(), { phase: "generation_needs_review", message: "Safe generation outcome." });
  assert.equal(d.actions().canReview, false);
  assert.equal(d.requests.length, 5);
});

test("editing retains ordered references, Unicode, whitespace and the detached original; validation sends the installed builder result", async () => {
  const lifecycle = loadLifecycle();
  const d = driver(lifecycle);
  await d.generate("validated_fallback", "llm");
  const original = d.draft().original;
  d.controller.confirm(d.view());
  const obsolete = d.view();
  d.controller.editText(obsolete, editedText);
  d.controller.editText(obsolete, "Old callback must not overwrite current text.");
  assert.equal(d.draft().phase, "editing");
  assert.equal(d.actions().canReview, false);
  assert.equal(d.draft().revision.edited_text, editedText);
  assert.deepEqual(d.draft().revision.criterion_ids, refs.criterion_ids);
  assert.deepEqual(d.draft().revision.evidence_span_ids, refs.evidence_span_ids);
  assert.equal(d.draft().original, original);
  assert.equal(original.response.draft.feedback_text, originalText);
  assert.deepEqual(original.context.request.criteria[0].evidence_span_ids, ["span-c1", "span-extra"]);
  const expected = lifecycle.api.buildFeedbackEditRequest(original.context, d.draft().revision);
  const pending = d.controller.validate(d.view());
  const call = d.requests[1];
  assert.deepEqual(call.request, expected);
  assert.equal(call.binding, original.context);
  assert.equal(Object.hasOwn(call.request, "edited_content_fingerprint"), false);
  call.resolve({ ok: true, response: checksPassed(call.request, call.binding) });
  await pending;
  const { checked, revision } = d.draft();
  assert.equal(checked.candidate.feedback_text, editedText);
  assert.deepEqual(checked.candidate.criterion_ids, refs.criterion_ids);
  assert.deepEqual(checked.candidate.evidence_span_ids, refs.evidence_span_ids);
  assert.equal(checked.candidate.original_generation_source, "template");
  assert.equal(checked.candidate.original_generated_at, timestamp);
  assert.equal(checked.word_count, 43);
  assert.equal(d.draft().original, original);
  assert.equal(d.draft().review, null);
  d.controller.confirm(d.view());
  assert.deepEqual(d.draft().review, {
    selectionIdentity: d.view().selection.key, epoch: d.view().epoch, revisionIdentity: revision.identity,
    inputFingerprint: inputHash, originalContentFingerprint: originalHash, editedContentFingerprint: editHash,
  });
  const checkedView = d.view();
  d.controller.editText(d.view(), originalText);
  d.controller.editText(d.view(), editedText);
  d.controller.confirm(checkedView);
  assert.equal(d.draft().phase, "editing");
  assert.equal(d.actions().canReview, false);
  assert.equal(Object.hasOwn(d.draft(), "checked"), false);
  d.controller.reset(d.view());
  assert.equal(d.draft().revision.edited_text, originalText);
  assert.deepEqual(d.draft().revision.evidence_span_ids, refs.evidence_span_ids);
  assert.equal(d.draft().review, null);
  d.controller.confirm(d.view());
  assert.equal(d.draft().review.editedContentFingerprint, null);
  d.controller.clear(d.view());
  assert.deepEqual(d.draft(), { phase: "idle" });
});

test("builder rejection makes no request and failed checks retain correction text only", async () => {
  const d = driver();
  await d.generate();
  d.controller.editText(d.view(), "\ud800");
  await d.controller.validate(d.view());
  assert.equal(d.draft().phase, "edit_error");
  assert.equal(d.requests.length, 1);
  d.controller.editText(d.view(), "A short revision.");
  const pending = d.controller.validate(d.view());
  d.requests[1].resolve({ ok: true, response: failedChecks });
  await pending;
  assert.equal(d.draft().phase, "edit_failed_checks");
  assert.equal(d.draft().revision.edited_text, "A short revision.");
  assert.deepEqual(d.draft().issues, [issue]);
  assert.equal(Object.hasOwn(d.draft(), "checked"), false);
  assert.equal(d.actions().canReview, false);
  assert.deepEqual(d.requests.map((r) => r.kind), ["generate", "validate"]);
});

test("explicit cancel aborts generation or validation without granting review", async () => {
  const d = driver();
  const generating = d.controller.generate(d.view());
  d.controller.cancel(d.view());
  assert.equal(d.requests[0].signal.aborted, true);
  d.answerGeneration(d.requests[0]);
  await generating;
  assert.equal(d.draft().phase, "error");
  await d.generate();
  const checking = d.controller.validate(d.view());
  d.controller.cancel(d.view());
  const call = d.requests[2];
  assert.equal(call.signal.aborted, true);
  call.resolve({ ok: true, response: checksPassed(call.request, call.binding) });
  await checking;
  assert.equal(d.draft().phase, "edit_error");
  assert.equal(d.actions().canReview, false);
  assert.deepEqual(d.requests.map((r) => r.kind), ["generate", "generate", "validate"]);
});

test("401, 403, 404 and 409 clear private state and require a new source or session binding", async () => {
  const d = driver();
  for (const status of [401, 403, 404, 409]) {
    const input = selection();
    input.sessionScope += "-" + status;
    d.choose(input);
    await d.generate();
    d.controller.confirm(d.view());
    const obsolete = d.view();
    const checking = d.controller.validate(obsolete);
    d.requests.at(-1).resolve({ ok: false, kind: "http_error", status, message: raw });
    await checking;
    assert.equal(d.draft().phase, "blocked");
    assert.deepEqual(Object.keys(d.draft()).sort(), ["message", "phase"]);
    assert.doesNotMatch(d.draft().message, /private_error_marker_sample/);
    d.choose(structuredClone(input));
    d.choose({ status: "unavailable", reason: "session" });
    d.choose(input);
    assert.equal(d.draft().phase, "blocked");
    const differentAnswer = structuredClone(input);
    differentAnswer.request.answer_id = "demo-answer-002";
    d.choose(differentAnswer);
    assert.equal(d.draft().phase, status === 401 ? "blocked" : "idle");
    d.choose(input);
    d.controller.reset(d.view());
    d.controller.clear(d.view());
    d.controller.confirm(obsolete);
    await d.controller.generate(d.view());
    await d.controller.validate(d.view());
    assert.equal(d.draft().phase, "blocked");
    assert.equal(d.actions().canReview, false);
  }
  assert.equal(d.requests.length, 8);
  d.choose(selection());
  assert.equal(d.draft().phase, "idle");
});

test("corrective failures keep an unvalidated revision and untrustworthy responses require fresh generation", async () => {
  const d = driver();
  const failures = [
    ["http_error", 422, "edit_error", /Check the selected marks/],
    ["http_error", 503, "edit_error", /currently unavailable/],
    ["http_error", 504, "edit_error", /exceeded its time limit/],
    ["http_error", 502, "error", /unusable response/],
    ["unavailable", undefined, "edit_error", /currently unavailable/],
    ["cancelled", undefined, "edit_error", /cancelled/],
    ["invalid_request", undefined, "edit_error", /Check the selected marks/],
    ["invalid_response", undefined, "error", /unusable response/],
    ["thrown", undefined, "error", /could not be completed/],
  ];
  for (const [kind, status, phase, message] of failures) {
    await d.generate();
    d.controller.editText(d.view(), editedText);
    const before = d.requests.length;
    const pending = d.controller.validate(d.view());
    const call = d.requests.at(-1);
    if (kind === "thrown") call.reject(new Error(raw));
    else call.resolve({ ok: false, kind, status, message: raw });
    await pending;
    assert.equal(d.draft().phase, phase);
    assert.match(d.draft().message, message);
    assert.doesNotMatch(JSON.stringify(d.draft()), /private_error_marker_sample/);
    if (phase === "edit_error") assert.equal(d.draft().revision.edited_text, editedText);
    else assert.equal(Object.hasOwn(d.draft(), "original"), false);
    assert.equal(d.actions().canReview, false);
    assert.equal(d.requests.length, before + 1);
  }
});

test("controller disconnect aborts, rejects late callbacks and supports independent instances and reconnection", async () => {
  const runtime = loadLifecycle();
  const one = driver(runtime);
  const two = driver(runtime);
  let notices = 0;
  const unsubscribe = one.controller.subscribe(() => { notices += 1; });
  await one.generate();
  const obsolete = one.view();
  const checking = one.controller.validate(one.view());
  const before = notices;
  one.controller.disconnect();
  one.controller.disconnect();
  assert.equal(one.requests[1].signal.aborted, true);
  assert.equal(one.draft().phase, "unavailable");
  one.controller.confirm(obsolete);
  assert.equal(two.draft().phase, "idle");
  assert.equal(two.requests.length, 0);
  one.requests[1].resolve({ ok: true, response: failedChecks });
  await checking;
  assert.equal(notices, before);
  one.controller.connect();
  one.controller.connect();
  one.choose(selection());
  one.controller.confirm(obsolete);
  await one.controller.generate(obsolete);
  assert.equal(one.requests.length, 2);
  assert.deepEqual(one.draft(), { phase: "idle" });
  unsubscribe();
});

test("installed Group A transport decodes a mixed-mark fallback and validates exactly the edited revision", async () => {
  const seen = [];
  const runtime = loadLifecycle(async (url, options) => {
    const request = JSON.parse(options.body);
    seen.push({ url, request, signal: options.signal });
    if (url === "/api/feedback/generate") return Response.json(generated(request, "validated_fallback", "llm"));
    assert.equal(url, "/api/feedback/validate");
    return Response.json(checksPassed(request, { generated_by: "template" }));
  });
  const d = driver(runtime, runtime.api);
  await d.controller.generate(d.view());
  assert.equal(d.draft().phase, "generated");
  assert.equal(d.draft().original.response.status, "validated_fallback");
  assert.equal(d.draft().original.response.trusted_mark_summary.total_awarded, "2.5");
  d.controller.editText(d.view(), editedText);
  await d.controller.validate(d.view());
  assert.equal(d.draft().phase, "edited_validated");
  assert.equal(d.draft().checked.candidate.edited_content_fingerprint, editHash);
  assert.equal(d.draft().review, null);
  assert.deepEqual(seen.map(({ url }) => url), ["/api/feedback/generate", "/api/feedback/validate"]);
  assert.deepEqual(seen[0].request.criteria, seen[1].request.criteria);
  assert.equal(seen[1].request.edited_text, editedText);
  assert.notEqual(seen[0].signal, seen[1].signal);
});

test("local word counting matches Python separators and preserves BOM and hyphens as text", () => {
  const { countPreviewWords } = loadLifecycle();
  const whitespace = "\t\n\v\f\r\u001c\u001d\u001e\u001f \u0085\u00a0\u1680\u2000\u2001\u2002\u2003"
    + "\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000";
  for (const separator of whitespace) assert.equal(countPreviewWords(separator + "\u6f22" + separator + "caf\u00e9" + separator), 2);
  assert.equal(countPreviewWords("  well-written  \ufeff\u6f22  \ufeff  "), 3);
  assert.equal(countPreviewWords(whitespace), 0);
  assert.equal(countPreviewWords(originalText), 43);
});

test("consistent exact coverage and award spellings remain ready without rewriting submitted marks", () => {
  const { prepareFeedbackSelection } = loadLifecycle();
  const consistent = [
    [0, "2", "2"],
    [0, "2.00", "2"],
    [0, "2", "2.00"],
    [0, "0.5", "0.50"],
    [1, "0.5", "3"],
    [1, "0.49999999999999999", "0.5"],
    [2, "0", "5"],
    [2, "0.00", "5.000"],
  ];
  for (const [index, award, maximum] of consistent) {
    const input = selection();
    const criterion = input.request.criteria[index];
    criterion.awarded_marks = award;
    input.maximums[criterion.criterion_id] = maximum;
    const prepared = prepareFeedbackSelection(input);
    assert.equal(prepared.status, "ready", criterion.status + " " + award + " / " + maximum);
    assert.equal(prepared.request.criteria[index].awarded_marks, award);
    assert.equal(prepared.maximums[criterion.criterion_id], maximum);
  }

  const input = selection();
  const first = prepareFeedbackSelection(input);
  input.request.criteria[0].awarded_marks = "2.00";
  const equivalentValue = prepareFeedbackSelection(input);
  assert.notEqual(first.key, equivalentValue.key);
});

test("inconsistent marks and invalid approved maximums use safe readiness and never start generation", async () => {
  const lifecycle = loadLifecycle();
  const d = driver(lifecycle);
  const unavailable = lifecycle.prepareFeedbackSelection({ status: "unavailable", reason: "marks" });
  const inconsistent = [
    ["covered below maximum", 0, "1", "2"],
    ["covered above maximum", 0, "3", "2"],
    ["partial equals maximum", 1, "2.00", "2"],
    ["partial exceeds maximum", 1, "3", "2"],
    ["partial equals zero", 1, "0", "3"],
    ["missing has a positive award", 2, "0.25", "5"],
    ["missing maximum", 0, "2", undefined],
    ["numeric maximum", 0, "2", 2],
    ["zero maximum", 0, "2", "0.0"],
    ["malformed maximum", 0, "2", "2e0"],
    ["malformed award", 0, "2e0", "2"],
    ["whitespace in maximum", 0, "2", "2\n"],
    ["covered exceeds maximum beyond floating-point precision", 0, "0.50000000000000001", "0.5"],
    ["partial exceeds maximum beyond floating-point precision", 1, "0.50000000000000001", "0.5"],
  ];

  for (const [description, index, award, maximum] of inconsistent) {
    const input = selection();
    const criterion = input.request.criteria[index];
    criterion.awarded_marks = award;
    if (maximum === undefined) delete input.maximums[criterion.criterion_id];
    else input.maximums[criterion.criterion_id] = maximum;
    const prepared = lifecycle.prepareFeedbackSelection(input);
    assert.deepEqual(prepared, unavailable, description);
    d.choose(input);
    assert.equal(d.actions().canGenerate, false, description);
    await d.controller.generate(d.view());
  }
  assert.equal(d.requests.length, 0);
});

test("invalid current marks clear a reviewed draft and invalidate previously captured actions", async () => {
  const d = driver();
  await d.generate();
  d.controller.confirm(d.view());
  assert.ok(d.draft().review);
  const captured = d.view();
  const input = selection();
  input.request.criteria[0].awarded_marks = "1";
  d.choose(input);
  assert.deepEqual(d.draft(), { phase: "unavailable" });
  assert.equal(d.actions().canGenerate, false);
  assert.equal(d.actions().canReview, false);
  assert.equal(d.actions().canValidate, false);
  await d.controller.generate(captured);
  await d.controller.validate(captured);
  await d.controller.generate(d.view());
  d.controller.confirm(captured);
  d.controller.editText(captured, "An obsolete action.");
  assert.deepEqual(d.draft(), { phase: "unavailable" });
  assert.equal(d.requests.length, 1);
});

test("invalid current marks abort pending generation and discard even a late successful candidate", async () => {
  const d = driver();
  const pending = d.controller.generate(d.view());
  const active = d.requests[0];
  const input = selection();
  input.request.criteria[1].awarded_marks = "3";
  d.choose(input);
  assert.equal(active.signal.aborted, true);
  assert.equal(d.actions().canGenerate, false);
  d.answerGeneration(active);
  await pending;
  assert.deepEqual(d.draft(), { phase: "unavailable" });
  assert.equal(d.actions().canReview, false);
  assert.equal(d.requests.length, 1);
});
