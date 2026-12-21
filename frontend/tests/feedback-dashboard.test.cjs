const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function loadDashboard(boundary = {}) {
  const sourceRoot = path.resolve(__dirname, "../src");
  const cache = new Map();
  const store = fs.readFileSync(path.join(sourceRoot, "lib/store.tsx"), "utf8");
  const optionsStart = store.indexOf("export function getPartialOptions(");
  const optionsEnd = store.indexOf("function makeActions(", optionsStart);
  assert.ok(optionsStart >= 0 && optionsEnd > optionsStart);
  const options = {};
  vm.compileFunction(ts.transpileModule(store.slice(optionsStart, optionsEnd), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText, ["exports"])(options);
  const stubs = {
    "next/link": ({ children, ...props }) => React.createElement("a", props, children),
    "@/lib/store": { ...options, ...boundary },
  };
  function load(file) {
    if (cache.has(file)) return cache.get(file);
    if (file.endsWith(".json")) return JSON.parse(fs.readFileSync(file, "utf8"));
    const { outputText } = ts.transpileModule(fs.readFileSync(file, "utf8"), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
    });
    const exports = {};
    cache.set(file, exports);
    vm.compileFunction(outputText, ["exports", "require"], { filename: file })(exports, (name) => {
      if (Object.hasOwn(stubs, name)) return stubs[name];
      if (name.startsWith("react")) return require(name);
      const target = name.startsWith("@/") ? path.join(sourceRoot, name.slice(2)) : path.resolve(path.dirname(file), name);
      assert.ok(target.startsWith(sourceRoot + path.sep), name);
      const resolved = [target, target + ".tsx", target + ".ts"].find((item) => fs.existsSync(item));
      assert.ok(resolved, name);
      return load(resolved);
    });
    return exports;
  }
  return {
    ...load(path.join(sourceRoot, "lib/feedback-dashboard-binding.ts")),
    ...load(path.join(sourceRoot, "lib/feedback-draft-state.ts")),
    ...load(path.join(sourceRoot, "components/teacher/TeacherDashboard.tsx")),
  };
}

// Browser evidence loads this exact synthetic fixture function from the permanent suite.
function fixture() {
  const criteria = [
    { id: "C1", description: "Objects and classes", maxMarks: 2, allowedPartialCredits: [1], acceptedAlternatives: [] },
    { id: "C2", description: "Encapsulation", maxMarks: 3, allowedPartialCredits: [0.5, 1.5], acceptedAlternatives: [] },
    { id: "C3", description: "Inheritance", maxMarks: 5, allowedPartialCredits: [], acceptedAlternatives: [] },
  ];
  const question = { id: "q1", number: "Q1", prompt: "Explain object-oriented programming.", maxMarks: 10 };
  const rubric = {
    questionId: question.id, rubricId: "demo-rubric", version: 1, approved: true, approvedBy: "synthetic-teacher",
    approvedAt: "2026-01-01T00:00:00Z", modelAnswerText: "Compare objects, encapsulation and inheritance.",
    subquestions: [{ id: "q1-part", label: "Q1", prompt: question.prompt, originalAnswer: "Synthetic model answer.", maxMarks: 10 }],
    criteria,
  };
  const keys = ["a", "b"];
  const state = {
    assessment: { id: "demo-assessment", questions: [question], title: "Synthetic assessment", course: "Synthetic course", retentionDays: 7 },
    rubrics: [rubric],
    identityMap: keys.map((id) => ({ realStudentId: "synthetic-" + id, pseudonymousCode: "SCR-" + id })),
    scripts: keys.map((id) => ({
      id: "script-" + id, pseudonymousCode: "SCR-" + id, images: [], pagesConfirmed: true, mappingConfirmed: true,
      uploadedAt: "2026-01-01T00:00:00Z", batchStatus: "COMPLETE",
    })),
    regions: keys.map((id) => ({
      id: "region-" + id, imageId: "image-" + id, scriptId: "script-" + id, questionId: "q1", sequenceOrder: 0,
      bbox: { x: 0, y: 0, width: 25, height: 25 },
    })),
    answers: keys.map((id) => ({
      id: "answer-" + id, scriptId: "script-" + id, questionId: "q1", regionIds: ["region-" + id],
      activeVersion: 2, blankConfirmed: false, blankDetected: false, routingStatus: "READY_FOR_AI",
      versions: [{
        version: 2, approvalStatus: "APPROVED", extractionStatus: "EXTRACTED", flags: [],
        rawText: "Unapproved OCR input is not displayed.", ocrEngine: "offline", createdAt: "2026-01-01T00:00:00Z",
        spans: [{ id: "span-" + id, line: 1, text: "Classes group data and methods.", regionId: "region-" + id, confidence: "HIGH" }],
      }],
    })),
    runs: [], reviewRequests: [],
    studentResults: {
      "synthetic-history": [{ questionId: "q1", questionNumber: "Q1", awardedMarks: 7, maxMarks: 10, resultVersion: 1, feedbackText: "Previously released synthetic feedback." }],
    },
  };
  const user = { username: "synthetic-teacher", role: "TEACHER", displayName: "Synthetic teacher" };
  const sources = {
    session: { username: user.username, epoch: "synthetic-lifecycle-1" },
    answers: keys.map((id) => ({
      studentId: "synthetic-" + id, assessmentId: "demo-assessment", questionId: "q1", scriptId: "script-" + id,
      answerId: "answer-" + id, transcriptVersion: 2,
    })),
    exactRubric: { assessmentId: "demo-assessment", questionId: "q1", rubricId: "demo-rubric", version: 1, criteria: {
      C1: { maximum: "2", options: [{ decimal: "1", projected: 1 }] },
      C2: { maximum: "3", options: [{ decimal: "0.5", projected: 0.5 }, { decimal: "1.5", projected: 1.5 }] },
      C3: { maximum: "5", options: [] },
    } },
  };
  return { state, user, sources, decisions: { criterionStatuses: { C1: "COVERED", C2: "PARTIAL", C3: "MISSING" }, partialMarks: { C2: 0.5 } } };
}
// End browser fixture.

const api = loadDashboard();
function bind(f, student = "synthetic-a") {
  const context = api.resolveFeedbackDashboardContext(f.state, student, f.user, f.sources);
  return api.buildFeedbackDashboardSelection(context, f.decisions);
}

test("Group A binds the exact Q1 and selected script and keeps local source fields off the request", () => {
  const f = fixture();
  f.state.assessment.questions.unshift({ id: "q2", number: "Q2", prompt: "Another question.", maxMarks: 2 });
  const pristine = structuredClone(f);
  const a = bind(f);
  const b = bind(f, "synthetic-b");
  assert.equal(a.status, "ready");
  assert.equal(b.status, "ready");
  assert.equal(a.request.question_id, "q1");
  assert.equal(a.request.answer_id, "answer-a");
  assert.equal(b.request.answer_id, "answer-b");
  assert.equal(b.request.script_code, "SCR-b");
  assert.equal(b.request.transcript_version, 2);
  assert.deepEqual(a.maximums, { C1: "2", C2: "3", C3: "5" });
  assert.deepEqual(a.request.criteria.map(({ criterion_id, status, awarded_marks }) => [criterion_id, status, awarded_marks]),
    [["C1", "COVERED", "2"], ["C2", "PARTIAL", "0.5"], ["C3", "MISSING", "0"]]);
  assert.deepEqual(a.request.criteria.map(({ evidence_span_ids }) => evidence_span_ids), [[], [], []]);
  assert.equal(Object.hasOwn(a.request, "input_fingerprint"), false);
  assert.doesNotMatch(JSON.stringify(a.request), /synthetic-a|lifecycle|Classes group/);
  assert.notEqual(a.sourceIdentity, b.sourceIdentity);
  assert.deepEqual(f, pristine);
});

test("missing or ambiguous selected facts and foreign answer associations are unavailable", () => {
  assert.deepEqual(bind(fixture(), ""), { status: "unavailable", reason: "selection" });
  for (const change of [
    (f) => { f.state.scripts.shift(); },
    (f) => { f.state.identityMap.push({ realStudentId: "synthetic-a", pseudonymousCode: "SCR-b" }); },
    (f) => { f.state.answers.shift(); },
    (f) => { f.state.answers.push({ ...f.state.answers[0], id: "ambiguous-answer" }); },
    (f) => { f.state.answers[0].scriptId = "script-b"; },
    (f) => { f.state.answers[0].questionId = "q2"; },
    (f) => { f.sources.answers[0].assessmentId = "other-assessment"; },
    (f) => { f.sources.answers[0].answerId = "answer-b"; },
    (f) => { f.sources.answers[0].scriptId = "script-b"; },
    (f) => { f.sources.answers = []; },
  ]) {
    const f = fixture();
    change(f);
    assert.deepEqual(bind(f), { status: "unavailable", reason: "source" });
  }
});

test("pending, missing and failed transcripts or unresolved evidence remain unavailable", () => {
  for (const change of [
    (a) => { a.versions[0].approvalStatus = "PENDING"; },
    (a) => { a.versions = []; },
    (a) => { a.versions[0].extractionStatus = "FAILED"; },
    (a) => { a.versions[0].flags.push({ type: "LOW_CONFIDENCE", resolved: false }); },
    (a) => { a.versions[0].spans[0].regionId = "region-b"; },
    (a) => { a.versions[0].spans = []; },
  ]) {
    const f = fixture();
    change(f.state.answers[0]);
    assert.deepEqual(bind(f), { status: "unavailable", reason: "source" });
  }
  const f = fixture();
  f.sources.answers[0].markingEvidence = { C1: ["span-b"] };
  assert.equal(bind(f).status, "unavailable");
  f.sources.answers[0].markingEvidence = { C1: ["span-a"] };
  assert.deepEqual(bind(f).request.criteria[0].evidence_span_ids, ["span-a"]);
});

test("only confirmed blank permits empty approved evidence and only with zero awards", () => {
  const f = fixture();
  f.state.answers[0].versions[0].spans = [];
  assert.equal(bind(f).reason, "source");
  f.state.answers[0].blankConfirmed = true;
  assert.equal(bind(f).status, "unavailable");
  f.decisions = { criterionStatuses: { C1: "MISSING", C2: "MISSING", C3: "MISSING" }, partialMarks: {} };
  assert.deepEqual(bind(f).request.criteria.map((x) => x.awarded_marks), ["0", "0", "0"]);
  f.sources.answers[0].markingEvidence = { C1: ["invented-span"] };
  assert.equal(bind(f).status, "unavailable");
});

test("stale, draft, foreign and ambiguous rubrics cannot substitute for the approved binding", () => {
  for (const change of [
    (f) => { f.state.rubrics[0].approved = false; },
    (f) => { delete f.state.rubrics[0].rubricId; },
    (f) => { f.sources.exactRubric.version = 2; },
    (f) => { f.sources.exactRubric.assessmentId = "other-assessment"; },
    (f) => { f.sources.exactRubric.questionId = "q2"; },
    (f) => { f.sources.exactRubric.rubricId = "wrong-rubric"; },
    (f) => { f.state.rubrics.push(structuredClone(f.state.rubrics[0])); },
    (f) => { f.state.assessment.questions.push({ ...f.state.assessment.questions[0], id: "ambiguous-q1" }); },
  ]) {
    const f = fixture();
    change(f);
    assert.equal(bind(f).status, "unavailable");
  }
});

test("exact credit requires an independent complete rubric source, unambiguous option and membership", () => {
  const invalid = [
    (f) => { delete f.sources.exactRubric; },
    (f) => { delete f.sources.exactRubric.criteria.C1; },
    (f) => { delete f.decisions.criterionStatuses.C3; },
    (f) => { f.sources.exactRubric.criteria.C2.options.pop(); },
    (f) => { f.decisions.partialMarks.C2 = 0.75; },
    (f) => { f.decisions.partialMarks.C2 = 0.75; f.sources.exactRubric.criteria.C2.options[0] = { decimal: "0.75", projected: 0.75 }; },
    (f) => { f.sources.exactRubric.criteria.C2.options.push({ decimal: "0.50", projected: 0.5 }); },
    (f) => { f.sources.exactRubric.criteria.C2.options[0].decimal = "0.50000000000000001"; },
    (f) => { f.sources.exactRubric.criteria.C1.maximum = "2.00000000000000001"; },
  ];
  for (const change of invalid) {
    const f = fixture();
    change(f);
    assert.deepEqual(bind(f), { status: "unavailable", reason: "marks" });
  }
  const f = fixture();
  f.sources.exactRubric.criteria.C1.maximum = "2.00";
  f.sources.exactRubric.criteria.C2.options[0].decimal = "0.50";
  const result = bind(f);
  assert.deepEqual(result.request.criteria.map((row) => row.awarded_marks), ["2.00", "0.50", "0"]);
});

test("equivalent bindings remain stable; content, evidence, same-total decisions and session change identity", () => {
  const f = fixture();
  const initial = bind(f);
  const baseline = api.prepareFeedbackSelection(initial);
  const same = structuredClone(f);
  same.sources.exactRubric.criteria = { C3: same.sources.exactRubric.criteria.C3, C2: same.sources.exactRubric.criteria.C2, C1: same.sources.exactRubric.criteria.C1 };
  assert.equal(api.prepareFeedbackSelection(bind(same)).key, baseline.key);
  for (const change of [
    (x) => { x.state.rubrics[0].criteria[0].description += " (checked)"; },
    (x) => { x.state.answers[0].versions[0].spans[0].text += " Example."; },
    (x) => { x.state.answers[0].versions[0].spans[0].line += 1; },
    (x) => { x.sources.answers[0].markingEvidence = { C1: ["span-a"] }; },
    (x) => { x.sources.exactRubric.criteria.C1.maximum = "2.0"; },
    (x) => { x.sources.session.epoch = "synthetic-lifecycle-2"; },
    (x) => { x.user.username = "another-teacher"; x.sources.session.username = x.user.username; },
  ]) {
    const x = structuredClone(f);
    change(x);
    const after = api.prepareFeedbackSelection(bind(x));
    assert.equal(after.status, "ready");
    assert.notEqual(after.key, baseline.key);
  }
  const changed = structuredClone(f);
  changed.decisions = { criterionStatuses: { C1: "PARTIAL", C2: "PARTIAL", C3: "MISSING" }, partialMarks: { C1: 1, C2: 1.5 } };
  const balanced = api.prepareFeedbackSelection(bind(changed));
  assert.equal(balanced.status, "ready");
  assert.notEqual(balanced.key, baseline.key);
  assert.deepEqual(balanced.request.criteria.map((r) => r.awarded_marks), ["1", "1.5", "0"]);
});

test("unavailable teacher, unreliable epoch and changed account fail closed", () => {
  for (const change of [
    (f) => { f.user = null; },
    (f) => { f.user.role = "STUDENT"; },
    (f) => { f.sources.session.epoch = ""; },
    (f) => { delete f.sources.session; },
    (f) => { f.user.username = "new-teacher"; },
  ]) {
    const f = fixture();
    change(f);
    assert.deepEqual(bind(f), { status: "unavailable", reason: "session" });
  }
});

test("actual overview renders the installed preview between marking and review with release inert", () => {
  const fixtureState = fixture();
  const releaseResult = () => assert.fail("The release path must never execute");
  const { TeacherAssessmentOverview } = loadDashboard({
    useStore: () => ({ ...fixtureState, actions: { releaseResult } }),
  });
  const html = renderToStaticMarkup(React.createElement(TeacherAssessmentOverview));
  const start = html.indexOf('aria-labelledby=');
  const preview = html.slice(start, html.indexOf("</section>", start));
  assert.match(preview, />Feedback<\/h2>/);
  assert.match(preview, /<button[^>]*disabled=""[^>]*>Generate Feedback<\/button>/);
  assert.ok(start > html.indexOf("Marking scheme") && start < html.indexOf("Pending review requests"));
  assert.match(html, /<button[^>]*disabled=""[^>]*aria-describedby="feedback-release-restriction"[^>]*>Release<\/button>/);
  assert.match(html, /Releasing new results is unavailable until Phase 7/);
  assert.doesNotMatch(html, /Unapproved OCR input/);
});
