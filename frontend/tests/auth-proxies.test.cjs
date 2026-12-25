const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const ts = require("typescript");
const path = require("node:path");

function loadRoute(relPath, { token, fetchImpl }) {
  const exports = {};
  const code = ts.transpileModule(
    fs.readFileSync(path.join(__dirname, "../src", relPath), "utf8"),
    { compilerOptions: { module: ts.ModuleKind.CommonJS } },
  ).outputText;
  const setCookies = [];
  const NextResponse = {
    json(body, init) {
      return Response.json(body, init);
    },
  };
  vm.runInNewContext(code, {
    exports,
    AbortSignal,
    URL,
    Response,
    process: { env: { BACKEND_URL: "http://127.0.0.1:8000" } },
    require(name) {
      if (name === "next/headers") {
        return {
          cookies: async () => ({
            get: () => (token ? { value: token } : undefined),
            set: (...args) => setCookies.push(args),
          }),
        };
      }
      if (name === "next/server") return { NextResponse };
      throw new Error(`Unexpected import: ${name}`);
    },
    fetch: fetchImpl,
  });
  return { exports, setCookies };
}

test("register proxy strips client-supplied studentId and pseudonymousCode", async () => {
  const calls = [];
  const { exports } = loadRoute("app/api/auth/register/route.ts", {
    token: undefined,
    fetchImpl: async (url, options) => {
      calls.push({ url, options, body: JSON.parse(options.body) });
      return Response.json({
        ok: true,
        token: "jwt-tok",
        user: { username: "245099X", displayName: "New Student", role: "STUDENT", studentId: "245099X" },
      });
    },
  });
  const res = await exports.POST(
    new Request("http://localhost/api/auth/register", {
      method: "POST",
      body: JSON.stringify({
        username: "245099X",
        password: "Password!123",
        role: "STUDENT",
        studentId: "245001K",
        pseudonymousCode: "SCR-7F3A",
      }),
    }),
  );
  assert.equal(res.status, 200);
  assert.equal(calls.length, 1);
  assert.equal("studentId" in calls[0].body, false);
  assert.equal("pseudonymousCode" in calls[0].body, false);

  // Public registration blocks TEACHER role with 403 before calling backend
  const blockedCalls = [];
  const { exports: regExports } = loadRoute("app/api/auth/register/route.ts", {
    token: undefined,
    fetchImpl: async (url, options) => {
      blockedCalls.push({ url, options });
      return Response.json({ ok: true });
    },
  });
  const teacherRes = await regExports.POST(
    new Request("http://localhost/api/auth/register", {
      method: "POST",
      body: JSON.stringify({ username: "rogue.teacher", password: "Password!123", role: "TEACHER" }),
    }),
  );
  assert.equal(teacherRes.status, 403);
  assert.equal(blockedCalls.length, 0);
});

test("protected proxy routes require ese_session_jwt cookie and forward Bearer token", async () => {
  const routes = [
    {
      file: "app/api/rubric/draft-from-script/route.ts",
      method: "POST",
      req: () => new Request("http://localhost/api/rubric/draft-from-script", { method: "POST", body: JSON.stringify({ text: "Q1" }) }),
    },
    {
      file: "app/api/ocr/structured/route.ts",
      method: "POST",
      req: () => new Request("http://localhost/api/ocr/structured", { method: "POST", body: JSON.stringify({ regions: [] }) }),
    },
    {
      file: "app/api/contract/validate/route.ts",
      method: "POST",
      req: () => new Request("http://localhost/api/contract/validate", { method: "POST", body: JSON.stringify({}) }),
    },
    {
      file: "app/api/evaluations/route.ts",
      method: "POST",
      req: () => new Request("http://localhost/api/evaluations", { method: "POST", body: JSON.stringify({ rubric_version: 1 }) }),
    },
    {
      file: "app/api/evaluations/route.ts",
      method: "GET",
      req: () => new Request("http://localhost/api/evaluations?run_id=12345678-1234-4234-8234-123456789abc"),
    },
    {
      file: "app/api/admin/agent-demo/simulations/route.ts",
      method: "POST",
      req: () =>
        new Request("http://localhost/api/admin/agent-demo/simulations", {
          method: "POST",
          body: JSON.stringify({ scenario_id: "agreement_clean", ablation_mode: "no_exchange" }),
        }),
    },
    {
      file: "app/api/storage/purge-status/route.ts",
      method: "GET",
      req: () => new Request("http://localhost/api/storage/purge-status", { method: "GET" }),
    },
    {
      file: "app/api/storage/answers/route.ts",
      method: "PUT",
      req: () =>
        new Request("http://localhost/api/storage/answers", {
          method: "PUT",
          body: JSON.stringify({
            answerId: "ans-d0c9-q1",
            assessmentId: "asm-mid-2026",
            scriptId: "scr-my2q0snc594f",
            scriptCode: "SCR-D0C9",
            questionId: "q1",
            transcriptVersion: 1,
            approvedText: "Encapsulation bundles data and methods.",
            ocrConfidence: "HIGH",
            evidence: [{ span_id: "L1-S1", text: "Encapsulation bundles data and methods.", page_number: 1 }],
          }),
        }),
    },
    {
      file: "app/api/admin/teachers/route.ts",
      method: "GET",
      req: () => new Request("http://localhost/api/admin/teachers", { method: "GET" }),
    },
    {
      file: "app/api/admin/teachers/route.ts",
      method: "POST",
      req: () =>
        new Request("http://localhost/api/admin/teachers", {
          method: "POST",
          body: JSON.stringify({ username: "dr.perera", email: "perera@uom.lk", password: "Password!123" }),
        }),
    },
    {
      file: "app/api/admin/teachers/route.ts",
      method: "DELETE",
      req: () => new Request("http://localhost/api/admin/teachers?username=dr.perera", { method: "DELETE" }),
    },
  ];

  for (const r of routes) {
    const unauthCalls = [];
    const unauth = loadRoute(r.file, {
      token: undefined,
      fetchImpl: async (url, options) => {
        unauthCalls.push({ url, options });
        return Response.json({ ok: true });
      },
    });
    const unauthRes = await unauth.exports[r.method](r.req());
    assert.equal(unauthRes.status, 401, `${r.file} should return 401 without cookie`);
    assert.equal(unauthCalls.length, 0, `${r.file} should not call backend without cookie`);

    const authCalls = [];
    const authed = loadRoute(r.file, {
      token: "proxy-jwt-123",
      fetchImpl: async (url, options) => {
        authCalls.push({ url, options });
        return Response.json({ ok: true, lastPurgeAt: null });
      },
    });
    const authRes = await authed.exports[r.method](r.req());
    assert.equal(authRes.status, 200, `${r.file} should return 200 with cookie`);
    assert.equal(authCalls.length, 1);
    assert.equal(authCalls[0].options.headers.Authorization, "Bearer proxy-jwt-123");
  }
});
