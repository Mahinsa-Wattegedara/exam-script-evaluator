const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

// Real React server rendering covers markup only. Controller actions between renders
// advance the real state machine without pretending that client effects were mounted.
function loadPreview(fetchImpl) {
  const cache = new Map();
  function load(source) {
    if (cache.has(source)) return cache.get(source);
    const file = path.join(__dirname, "../src", source);
    const content = fs.readFileSync(file, "utf8");
    if (source.endsWith(".json")) return JSON.parse(content);
    const { outputText } = ts.transpileModule(content, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true,
      },
    });
    const imports = {
      "../lib/feedback-draft-state": "lib/feedback-draft-state.ts",
      "../lib/useFeedbackDraft": "lib/useFeedbackDraft.ts",
      "./feedback-draft-state": "lib/feedback-draft-state.ts",
      "./feedback": "lib/feedback.ts",
      "./logic": "lib/logic.ts",
      "./mock-ocr": "lib/mock-ocr.ts",
      "./sample-layout.json": "lib/sample-layout.json",
    };
    const exports = {};
    vm.compileFunction(outputText, ["exports", "require", "fetch"], { filename: file })(exports, (id) => {
      if (id === "react" || id === "react/jsx-runtime") return require(id);
      assert.ok(Object.hasOwn(imports, id), "Unexpected import " + id);
      return load(imports[id]);
    }, fetchImpl);
    cache.set(source, exports);
    return exports;
  }
  return {
    ...load("components/FeedbackPreview.tsx"),
    ...load("lib/feedback-draft-state.ts"),
    ...load("lib/feedback.ts"),
  };
}

function selection() {
  return {
    status: "ready", sessionScope: "synthetic-session", sourceIdentity: "synthetic-source",
    maximums: { C1: "2", C2: "3", C3: "5" },
    request: {
      assessment_id: "demo-assessment", question_id: "q1", answer_id: "demo-answer-001",
      script_code: "SCR-DEMO-001", rubric_id: "demo-rubric", rubric_version: 1, transcript_version: 2,
      criteria: [
        { criterion_id: "C1", status: "COVERED", awarded_marks: "2", evidence_span_ids: ["span-1"] },
        { criterion_id: "C2", status: "PARTIAL", awarded_marks: "0.5", evidence_span_ids: ["span-2"] },
        { criterion_id: "C3", status: "MISSING", awarded_marks: "0", evidence_span_ids: [] },
      ],
    },
  };
}

const input = "a".repeat(64);
const original = "b".repeat(64);
const flags = { requires_teacher_review: true, real_publication_allowed: false };
const timestamp = "2026-01-01T00:00:00.123456Z";
const narrative = "Connect objects and classes to encapsulation so each example has a clear purpose. "
  + "Write a Python example containing a parent class and a subclass, and explain how inheritance enables code reuse. "
  + "Use the rubric to compare your examples with the relevant criterion.";
const warning = "The LLM candidate was unavailable or unsuitable. A validated template was used. Teacher review is required.";

function summary(request) {
  return {
    criteria: request.criteria.map(({ evidence_span_ids, ...row }, index) => ({ ...row, max_marks: ["2", "3", "5"][index] })),
    total_awarded: "2.5", total_maximum: "10",
  };
}

function generation(request, requested, fallback) {
  const source = requested === "llm" && !fallback ? "llm_api" : "template";
  return {
    ...flags, status: fallback ? "validated_fallback" : "validated_candidate",
    requested_mode: requested, returned_source: source, trusted_mark_summary: summary(request),
    input_fingerprint: input, original_content_fingerprint: original,
    failure_reason: fallback ? "provider_unavailable" : null,
    fallback_attempted: fallback, message: "Safe outcome.", warnings: fallback ? [warning] : [],
    draft: {
      feedback_text: narrative, criterion_ids: ["C3", "C1", "C2"], evidence_span_ids: ["span-2", "span-1"],
      generated_by: source, status: "draft_ready", warnings: [], input_fingerprint: input, generated_at: timestamp,
    },
  };
}

function harness(requested = "template", fallback = false) {
  const requests = [];
  const runtime = loadPreview((url, options) => new Promise((resolve) => {
    const request = JSON.parse(options.body);
    requests.push({ url, request, resolve });
  }));
  const controller = runtime.createFeedbackDraftController(runtime);
  controller.connect();
  controller.select(runtime.prepareFeedbackSelection(selection()));
  const view = controller.getSnapshot;
  const model = () => ({ ...view(), ...runtime.feedbackDraftActions(view()) });
  const render = () => renderToStaticMarkup(React.createElement(runtime.FeedbackPreviewPanel, { model: model() }));
  async function generate() {
    const pending = controller.generate(view());
    const { request, resolve } = requests.at(-1);
    resolve(Response.json(generation(request, requested, fallback)));
    await pending;
  }
  function validationResponse(status, details) {
    const { url, request, resolve } = requests.at(-1);
    assert.equal(url, "/api/feedback/validate");
    if (status === "failed_checks") {
      resolve(Response.json({ ...flags, status, candidate: null, trusted_mark_summary: null, ...details }));
      return;
    }
    resolve(Response.json({
      ...flags, status, trusted_mark_summary: summary(request), word_count: runtime.countPreviewWords(request.edited_text), issues: [],
      candidate: {
        feedback_text: request.edited_text, criterion_ids: request.criterion_ids, evidence_span_ids: request.evidence_span_ids,
        input_fingerprint: input, original_content_fingerprint: original, edited_content_fingerprint: "c".repeat(64),
        original_generation_source: requested === "llm" && !fallback ? "llm_api" : "template", original_generated_at: timestamp,
      },
    }));
  }
  return { controller, generate, render, requests, validationResponse, view };
}

function button(html, text) {
  const start = html.lastIndexOf("<button", html.indexOf(">" + text + "</button>"));
  const end = html.indexOf(">", start);
  assert.ok(start >= 0 && end >= 0, "Missing button " + text);
  const tag = html.slice(start, end + 1);
  assert.match(tag, /\btype="button"/);
  return tag;
}

const reviewText = "I have reviewed this feedback against the approved rubric, selected marks and answer evidence.";

test("real React initial rendering uses safe readiness and never starts generation", () => {
  let requests = 0;
  const runtime = loadPreview(() => { requests += 1; assert.fail("Unexpected fetch during render"); });
  const render = (input) => renderToStaticMarkup(React.createElement(runtime.FeedbackPreview, { selection: input }));
  const notReady = render({ status: "unavailable", reason: "source" });
  assert.match(notReady, /approved rubric and answer source are required/);
  assert.match(button(notReady, "Generate Feedback"), /\bdisabled=""/);
  assert.doesNotMatch(notReady, /<textarea|Selected marks/);
  const ready = render(selection());
  assert.match(ready, /Ready to generate feedback/);
  assert.match(button(ready, "Generate Feedback"), /\bdisabled=""/);
  assert.match(ready, /<caption[^>]*>Selected marks<\/caption>/);
  assert.match(ready, /role="status"/);
  assert.match(ready, /Publication is unavailable here/);
  assert.equal(requests, 0);
});

test("real markup presents selected marks outside the textarea and distinguishes source and fallback", async () => {
  for (const [requested, fallback, source] of [
    ["template", false, "Template-generated feedback"],
    ["llm", false, "LLM-generated feedback"],
    ["llm", true, "Validated template fallback"],
  ]) {
    const run = harness(requested, fallback);
    assert.doesNotMatch(button(run.render(), "Generate Feedback"), /\bdisabled=""/);
    await run.generate();
    const html = run.render();
    const table = html.slice(html.indexOf("<table"), html.indexOf("</table>"));
    assert.match(table, /C1<\/th><td>COVERED<\/td><td>2<\/td><td>2<\/td>/);
    assert.match(table, /C2<\/th><td>PARTIAL<\/td><td>0\.5<\/td><td>3<\/td>/);
    assert.match(table, /C3<\/th><td>MISSING<\/td><td>0<\/td><td>5<\/td>/);
    assert.doesNotMatch(table, /Connect objects/);
    assert.match(html, /Checked generation total 2\.5\/10/);
    assert.ok(html.includes(source));
    if (fallback) assert.ok(html.includes(warning));
    else assert.ok(!html.includes(warning));
    assert.match(html, /C3, C1, C2/);
    assert.match(html, /span-2, span-1/);
    assert.match(html, /<textarea[^>]*>Connect objects/);
    assert.doesNotMatch(button(html, reviewText), /\bdisabled=""/);
  }
});

test("real markup announces pending states and marks incompatible actions disabled", async () => {
  const run = harness();
  const generationPending = run.controller.generate(run.view());
  let html = run.render();
  assert.match(html, /role="status"[^>]*>Generating feedback\u2026/);
  assert.match(button(html, "Generate Feedback"), /\bdisabled=""/);
  assert.doesNotMatch(button(html, "Cancel Request"), /\bdisabled=""/);
  run.controller.cancel(run.view());
  run.requests[0].resolve(new Response(null, { status: 503 }));
  await generationPending;

  await run.generate();
  const checking = run.controller.validate(run.view());
  html = run.render();
  assert.match(html, /role="status"[^>]*>Validating revision\u2026/);
  for (const name of ["Generate Feedback", "Validate Revision", "Reset to Original", reviewText]) {
    assert.match(button(html, name), /\bdisabled=""/);
  }
  assert.doesNotMatch(html.match(/<textarea[^>]*>/)[0], /\bdisabled=""/);
  run.validationResponse("checks_passed");
  await checking;
  assert.match(run.render(), /The edited revision passed checks/);
  assert.match(run.render(), /Checked revision total 2\.5\/10/);
  assert.doesNotMatch(button(run.render(), reviewText), /\bdisabled=""/);
  run.controller.confirm(run.view());
  assert.match(run.render(), /Teacher review confirmed for the current draft/);
});

test("real markup escapes feedback and issues, links accessible controls and distinguishes short and long guidance", async () => {
  const run = harness();
  await run.generate();
  const sample = '<script>alert("sample")</script> \u6f22\u5b57';
  run.controller.editText(run.view(), sample);
  const checking = run.controller.validate(run.view());
  run.validationResponse("failed_checks", { word_count: 2, issues: [
    { code: "word_count_out_of_range", message: 'Correct this sample <img src=x onerror="sample">.' },
  ] });
  await checking;
  const html = run.render();
  const id = html.match(/<textarea[^>]*\bid="([^"]+)"/)[1];
  assert.ok(html.includes('for="' + id + '"'));
  assert.ok(html.includes('aria-describedby="' + id.replace(/-text$/, "-words") + '"'));
  assert.match(html, /Teacher-edited feedback text/);
  assert.match(html, /2 words\. Required range 40\u2013100 words\. Add more detail/);
  assert.match(html, /role="alert" aria-label="Validation issues"/);
  assert.match(html, /&lt;script&gt;alert\(&quot;sample&quot;\)&lt;\/script&gt;/);
  assert.match(html, /Edited feedback must contain 40 to 100 words/);
  assert.doesNotMatch(html, /Correct this sample|onerror=/);
  assert.doesNotMatch(html, /<(?:script|img)\b/);
  assert.match(button(html, reviewText), /\bdisabled=""/);
  run.controller.editText(run.view(), "word ".repeat(101));
  assert.match(run.render(), /101 words\. Required range 40\u2013100 words\. Shorten the feedback/);
  run.controller.editText(run.view(), "word");
  assert.match(run.render(), /1 word\./);
});

test("blocked feedback renders only a safe notice and clears private text, marks and review actions", async () => {
  const run = harness();
  await run.generate();
  run.controller.confirm(run.view());
  const checking = run.controller.validate(run.view());
  run.requests.at(-1).resolve(Response.json({ detail: "synthetic_private_failure_marker" }, { status: 409 }));
  await checking;
  const html = run.render();
  assert.match(html, /role="alert"[^>]*>The feedback source or marking decisions have changed/);
  assert.match(button(html, "Generate Feedback"), /\bdisabled=""/);
  assert.doesNotMatch(html, /synthetic_private_failure_marker|Connect objects|<textarea|Selected marks|Teacher review confirmed/);
});

test("real React markup uses safe unavailable marks guidance for inconsistent awards", () => {
  let requests = 0;
  const runtime = loadPreview(() => { requests += 1; assert.fail("Unexpected fetch during render"); });
  const input = selection();
  input.request.criteria[0].awarded_marks = "0.50000000000000001";
  input.maximums.C1 = "0.5";
  const html = renderToStaticMarkup(React.createElement(runtime.FeedbackPreview, { selection: input }));
  assert.match(html, /role="status"[^>]*>Exact approved marks are required\./);
  assert.match(button(html, "Generate Feedback"), /\bdisabled=""/);
  assert.doesNotMatch(html, /Selected marks|0\.50000000000000001|<textarea|reviewed this feedback/);
  assert.equal(requests, 0);
});
