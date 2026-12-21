"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function renderStudent({ state, studentId = "isolated-student-a", overrides = {}, tab = "marks" }) {
  const cache = new Map();
  function load(relative) {
    if (cache.has(relative)) return cache.get(relative);
    const file = path.join(__dirname, "../src", relative);
    const source = overrides[relative] ?? fs.readFileSync(file, "utf8");
    const compiled = ts.transpileModule(source, { compilerOptions: {
      module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.ReactJSX,
    } }).outputText;
    const exports = {};
    function resolve(name) {
      if (name === "react" || name === "react/jsx-runtime") return require(name);
      if (name === "next/navigation") return {
        useRouter: () => ({ push: () => assert.fail("Rendering should not navigate") }),
        useSearchParams: () => new URLSearchParams({ tab }),
      };
      if (name === "@/lib/store") return { useStore: () => ({
        state, user: { role: "STUDENT", username: studentId, studentId, displayName: "Controlled learner" },
        actions: { submitReviewRequest: () => assert.fail("Rendering should not submit a review") },
      }) };
      if (name === "@/components/scripts/PageImage") return { RegionCrop: () => React.createElement("div", null, "Controlled crop") };
      if (name === "@/components/shared/ui") return load("components/shared/ui.tsx");
      if (name === "@/lib/logic") return load("lib/logic.ts");
      if (name === "./mock-ocr") return load("lib/mock-ocr.ts");
      if (name === "./sample-layout.json") return JSON.parse(fs.readFileSync(path.join(__dirname, "../src/lib/sample-layout.json"), "utf8"));
      assert.fail("Unexpected student view import " + name);
    }
    vm.compileFunction(compiled, ["exports", "require"], { filename: file })(exports, resolve);
    cache.set(relative, exports);
    return exports;
  }
  return renderToStaticMarkup(React.createElement(load("components/student/StudentDashboard.tsx").StudentDashboard));
}

function result(feedbackText, extra = {}) {
  return {
    questionId: "q1", questionNumber: "Q1", questionPrompt: "Explain a controlled example.",
    maxMarks: 10, awardedMarks: 2.5, resultVersion: 1, releasedAt: "2026-01-01T00:00:00Z",
    transcriptVersion: 2, approvedTranscript: "Released controlled transcript.",
    feedbackText, criteria: [{ criterionId: "C1", description: "Classes", awarded: 2, maxMark: 2, status: "COVERED" }],
    ...extra,
  };
}

function stateWith(row) {
  return {
    assessment: { id: "demo-assessment", title: "Controlled demo", questions: [{ id: "q1", prompt: "Explain classes." }] },
    studentResults: { "isolated-student-a": [row], "other-demo-student": [result("PRIVATE-OTHER-RESULT", { awardedMarks: 9 })] },
    reviewRequests: [
      { id: "own-demo-review", studentId: "isolated-student-a", questionId: "q1",
        status: "RESOLVED", teacherResolutionNote: "Own synthetic review resolved." },
      { id: "other-demo-review", studentId: "other-demo-student", questionId: "q1",
        status: "RESOLVED", teacherResolutionNote: "PRIVATE-OTHER-REVIEW" },
    ],
    identityMap: [{ realStudentId: "isolated-student-a", pseudonymousCode: "controlled-code" }],
    scripts: [{ id: "controlled-script", pseudonymousCode: "controlled-code", images: [{ id: "controlled-image" }] }],
    regions: [{ id: "controlled-region", scriptId: "controlled-script", questionId: "q1", imageId: "controlled-image" }],
    answers: [{
      id: "demo-answer-001", scriptId: "controlled-script", questionId: "q1", activeVersion: 3,
      versions: [{ version: 3, spans: [{ id: "s", text: "Different active controlled transcript." }] }],
    }],
  };
}

function htmlText(s) {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

for (const [label, source] of [["template", "template"], ["fake-LLM", "llm_api"], ["fallback", "template"], ["teacher-edited", "template"]]) {
  test("P7-21 installed student marks render the exact " + label + " result text", () => {
    const text = "Use <class> & object examples. Keep this exact " + label + " wording.";
    const row = result(text, { feedbackRelease: { kind: "synthetic-q1-feedback", generationSource: source } });
    const state = stateWith(row);
    const before = JSON.stringify(state);
    const markup = renderStudent({ state });
    assert.ok(markup.includes(htmlText(text)));
    assert.match(markup.replace(/<[^>]+>/g, ""), /2\.5\s*\/\s*10/);
    assert.doesNotMatch(markup, /PRIVATE-OTHER/);
    assert.equal(JSON.stringify(state), before);
  });
}

test("P7-20 the installed view keeps legacy result history and its own review resolution", () => {
  const older = result("Older controlled mark.", { awardedMarks: 2 });
  const latest = result("Latest legacy explanation.", { resultVersion: 2, awardedMarks: 3 });
  const state = stateWith(latest);
  state.studentResults["isolated-student-a"].unshift(older);
  const html = renderStudent({ state });
  assert.match(html, /Latest legacy explanation\./);
  assert.match(html.replace(/<[^>]+>/g, ""), /Previous mark:\s*2\s*\/\s*10\s*\(version\s*1\)/);
  assert.match(html, /Different active controlled transcript\./);
  const review = renderStudent({ state, tab: "review" });
  assert.match(review, /Own synthetic review resolved\./);
  assert.doesNotMatch(review, /PRIVATE-OTHER/);
});
