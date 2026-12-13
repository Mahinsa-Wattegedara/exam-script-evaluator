const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ts = require("typescript");

const origin = "https://scriptx.offline.test";
const inputDigest = "a".repeat(64);
const originalDigest = "b".repeat(64);
const editedDigest = "c".repeat(64);
const timestamp = "2026-01-01T00:00:00.123456Z";
const flags = { requires_teacher_review: true, real_publication_allowed: false };
const privateMarker = "PRIVATE-SYNTHETIC-SENTINEL";
const selected = {
  assessment_id: "demo-assessment", question_id: "q1", answer_id: "demo-answer-001", script_code: "SCR-DEMO-001",
  rubric_id: "demo-rubric", rubric_version: 1, transcript_version: 2,
  criteria: [
    { criterion_id: "C1", status: "COVERED", awarded_marks: "2", evidence_span_ids: ["span-c1"] },
    { criterion_id: "C2", status: "PARTIAL", awarded_marks: "0.5", evidence_span_ids: ["span-c2"] },
    { criterion_id: "C3", status: "MISSING", awarded_marks: "0", evidence_span_ids: [] },
  ],
};
const revision = {
  ...selected, input_fingerprint: inputDigest, original_content_fingerprint: originalDigest,
  edited_text: "  Connect objects and classes to encapsulation so each example has a clear purpose. "
    + "Write a Python example containing a parent class and a subclass, and explain how inheritance enables code reuse. "
    + "Use the rubric to compare your café examples with the relevant criterion.\n\t",
  criterion_ids: ["C3", "C2", "C1"], evidence_span_ids: ["span-c2", "span-c1"],
};
const marks = {
  criteria: selected.criteria.map(({ criterion_id, status, awarded_marks }, i) => ({
    criterion_id, status, awarded_marks, max_marks: ["2.0", "3.0", "5.0"][i],
  })), total_awarded: "2.5", total_maximum: "10",
};

function upstreamSuccess(operation) {
  if (operation === "validate") {
    return Response.json({ ...flags, status: "checks_passed", word_count: 43, issues: [],
      trusted_mark_summary: marks,
      candidate: {
        feedback_text: revision.edited_text, criterion_ids: revision.criterion_ids,
        evidence_span_ids: revision.evidence_span_ids, original_generation_source: "template",
        original_generated_at: timestamp, input_fingerprint: inputDigest,
        original_content_fingerprint: originalDigest, edited_content_fingerprint: editedDigest,
      },
    }, { headers: { "Set-Cookie": "private=" + privateMarker, "X-Internal": privateMarker } });
  }
  return Response.json({ ...flags, status: "validated_candidate", requested_mode: "template",
    returned_source: "template", fallback_attempted: false, message: "Candidate.", warnings: [],
    trusted_mark_summary: marks, failure_reason: null, input_fingerprint: inputDigest,
    original_content_fingerprint: originalDigest,
    draft: { status: "draft_ready", generated_by: "template", generated_at: timestamp, warnings: [],
      feedback_text: revision.edited_text.trim(), criterion_ids: ["C1", "C2", "C3"],
      evidence_span_ids: ["span-c1"], input_fingerprint: inputDigest },
  }, { headers: { "Set-Cookie": "private=" + privateMarker, "X-Internal": privateMarker } });
}

// Transpile exact route exports; mock only cookies, server boundary marker,
// configured backend URL, deadline signal where requested, and upstream fetch.
function harness({
  token = "offline-session-token", base = "http://backend.offline.test/reverse/api/v1///",
  fetchImpl = async () => assert.fail("Unexpected upstream fetch"), signalAPI = AbortSignal,
} = {}) {
  const loaded = new Map();
  const cookieReads = [];
  let serverOnly = false;
  function load(relative) {
    if (loaded.has(relative)) return loaded.get(relative);
    const file = path.join(__dirname, "../src", relative + ".ts");
    const code = ts.transpileModule(fs.readFileSync(file, "utf8"), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true },
    }).outputText;
    const exports = {};
    function resolve(name) {
      if (name === "server-only") { serverOnly = true; return {}; }
      if (name === "next/headers") return { cookies: async () => ({ get(name) {
        cookieReads.push(name);
        return token === null ? undefined : { value: token };
      } }) };
      if (name.startsWith("@/lib/")) return load(name.slice(2));
      if (name === "./feedback" || name === "./logic" || name === "./mock-ocr") return load("lib/" + name.slice(2));
      if (name === "./sample-layout.json") return JSON.parse(fs.readFileSync(path.join(__dirname, "../src/lib/sample-layout.json"), "utf8"));
      assert.fail("Unexpected import " + name);
    }
    vm.compileFunction(code, ["exports", "require", "process", "fetch", "AbortSignal"], { filename: file })(
      exports, resolve, { env: { BACKEND_URL: base } }, fetchImpl, signalAPI,
    );
    loaded.set(relative, exports);
    return exports;
  }
  const route = (operation) => load("app/api/feedback/" + operation + "/route");
  return { route, cookieReads, serverBoundaryUsed: () => serverOnly };
}

function request(operation, options = {}) {
  const { headers, body, payload, signal } = options;
  return new Request(origin + "/api/feedback/" + operation, {
    method: "POST", duplex: "half", signal,
    headers: { Origin: origin, "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json", ...headers },
    body: body ?? JSON.stringify(payload ?? (operation === "validate" ? revision : selected)),
  });
}

async function assertSafe(response, status) {
  assert.equal(response.status, status);
  assert.equal(response.headers.get("cache-control"), "no-store");
  assert.equal(response.headers.get("set-cookie"), null);
  assert.equal(response.headers.get("location"), null);
  assert.equal(response.headers.get("x-internal"), null);
  assert.equal(response.headers.get("www-authenticate"), status === 401 ? "Bearer" : null);
  const json = await response.json();
  assert.deepEqual(Object.keys(json), ["detail"]);
  assert.doesNotMatch(json.detail, /PRIVATE|backend\.offline/i);
  return json;
}

test("J: actual POST handlers forward the server cookie to each fixed backend path with no-store", async () => {
  const calls = [];
  const h = harness({ fetchImpl: async (url, init) => {
    calls.push({ url, init });
    return upstreamSuccess(url.pathname.endsWith("/validate") ? "validate" : "generate");
  } });
  for (const operation of ["generate", "validate"]) {
    const route = h.route(operation);
    assert.deepEqual(Object.keys(route), ["POST"]);
    const response = await route.POST(request(operation, { headers: { Authorization: "Bearer untrusted-browser" } }));
    assert.equal(response.status, 200);
    assert.equal(response.headers.get("cache-control"), "no-store");
    assert.equal(response.headers.get("set-cookie"), null);
    assert.equal(response.headers.get("x-internal"), null);
    assert.doesNotMatch(JSON.stringify(await response.json()), /PRIVATE|offline-session-token/);
  }
  assert.equal(h.serverBoundaryUsed(), true);
  assert.deepEqual(h.cookieReads, ["ese_session_jwt", "ese_session_jwt"]);
  assert.deepEqual(calls.map(({ url }) => url.href), [
    "http://backend.offline.test/reverse/api/v1/module4/feedback/generate",
    "http://backend.offline.test/reverse/api/v1/module4/feedback/validate",
  ]);
  for (const { init } of calls) {
    assert.equal(init.method, "POST");
    assert.equal(init.headers.Authorization, "Bearer offline-session-token");
    assert.equal(init.cache, "no-store");
    assert.equal(init.redirect, "error");
    assert.equal(JSON.parse(init.body).criteria[1].awarded_marks, "0.5");
  }
  assert.equal(JSON.parse(calls[1].init.body).edited_text, revision.edited_text);
});

test("J: missing cookie, cross-origin and forged authority fields block forwarding", async () => {
  for (const op of ["generate", "validate"]) {
    await assertSafe(await harness({ token: null }).route(op).POST(request(op, {
      headers: { Authorization: "Bearer arbitrary-browser" },
    })), 401);
    const route = harness().route(op);
    const fresh = { ...selected, ...(op === "validate" ? revision : {}) };
    await assertSafe(await route.POST(request(op, { headers: { Origin: "https://elsewhere.offline.test" } })), 403);
    await assertSafe(await route.POST(request(op, { headers: { "Sec-Fetch-Site": "same-site" } })), 403);
    await assertSafe(await route.POST(request(op, { headers: { Origin: "null" } })), 403);
    const missingOrigin = new Request(origin + "/api/feedback/" + op, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(fresh),
    });
    await assertSafe(await route.POST(missingOrigin), 403);
    for (const forbidden of ["backend_url", "url", "provider", "model", "teacher_username", "role", "original_draft"]) {
      await assertSafe(await route.POST(request(op, { payload: { ...fresh, [forbidden]: "synthetic" } })), 422);
    }
    for (const base of ["file:///wrong", "https://user:password@backend.offline.test", "http://backend.offline.test/?target=elsewhere"]) {
      await assertSafe(await harness({ base }).route(op).POST(request(op)), 503);
    }
  }
});

test("J/P/Q: upstream authentication, optional adapters and redirects give fixed safe errors", async () => {
  for (const status of [401, 403, 404, 409, 422, 503, 500, 302]) {
    let calls = 0;
    const h = harness({ fetchImpl: async (_url, init) => {
      calls++;
      assert.equal(init.redirect, "error");
      return new Response("<html>" + privateMarker + "</html>", {
        status, headers: { Location: "https://other.offline.test/" + privateMarker,
          "Set-Cookie": privateMarker, "WWW-Authenticate": privateMarker },
      });
    } });
    for (const op of ["generate", "validate"]) await assertSafe(await h.route(op).POST(request(op)), status === 302 ? 502 : status);
    assert.equal(calls, 2);
  }
});

test("K/I: malformed JSON, invalid UTF-8, numeric marks and unsupported media types are blocked", async () => {
  const route = harness().route("generate");
  for (const body of ["{", "", new Uint8Array([0x7b, 0xc3, 0x28, 0x7d]),
    JSON.stringify(selected).replace('"0.5"', "0.5"),
    JSON.stringify(selected).replace('"0.5"', "0.50000000000000001"),
  ]) await assertSafe(await route.POST(request("generate", { body })), 422);
  await assertSafe(await route.POST(request("generate", { headers: { "Content-Type": "text/plain" } })), 415);
});

test("K: streamed requests are measured even with absent or false Content-Length", async () => {
  for (const headers of [{}, { "Content-Length": "1" }]) {
    let stopped = false;
    const body = new ReadableStream({
      start(controller) { controller.enqueue(new Uint8Array(512 * 1024)); controller.enqueue(new Uint8Array(512 * 1024 + 1)); },
      cancel() { stopped = true; },
    });
    const response = await harness().route("generate").POST(request("generate", { body, headers }));
    await assertSafe(response, 413);
    assert.equal(stopped, true);
  }
});

test("K: duplicate JSON members use one checked last-member interpretation", async () => {
  const original = JSON.stringify(selected);
  const seen = [];
  const route = harness({ fetchImpl: async (_url, init) => {
    seen.push(init.body);
    return upstreamSuccess("generate");
  } }).route("generate");
  await assertSafe(await route.POST(request("generate", {
    body: original.replace('"awarded_marks":"0.5"', '"awarded_marks":"0.5","awarded_marks":0.50000000000000001'),
  })), 422);
  const okay = await route.POST(request("generate", {
    body: original.replace('"awarded_marks":"0.5"', '"awarded_marks":0.5,"awarded_marks":"0.5"'),
  }));
  assert.equal(okay.status, 200);
  assert.deepEqual(seen, [original]);
});

test("L/Q: upstream bytes, content type, JSON and successful shape are checked", async () => {
  const rejected = [
    () => new Response("<html>" + privateMarker, { headers: { "content-type": "text/html" } }),
    () => new Response('{"status":', { headers: { "content-type": "application/json" } }),
    () => new Response('{"status":"unexpected"}'),
    () => new Response(null, { headers: { "content-type": "application/json" } }),
    () => Response.json({ status: "validated_candidate", bearer: privateMarker }),
    () => { throw new Error(privateMarker); },
  ];
  for (const fetchImpl of rejected) {
    await assertSafe(await harness({ fetchImpl }).route("generate").POST(request("generate")), 502);
  }
  let cancelled = false;
  const oversized = () => new Response(new ReadableStream({
    start(c) { c.enqueue(new Uint8Array(512 * 1024 + 1)); },
    cancel() { cancelled = true; },
  }), { headers: { "content-type": "application/json", "content-length": "1" } });
  await assertSafe(await harness({ fetchImpl: oversized }).route("validate").POST(request("validate")), 502);
  assert.equal(cancelled, true);
});

test("O: forwarding deadlines cover response body consumption and stay operation-specific", async () => {
  for (const [operation, duration] of [["generate", 180000], ["validate", 60000]]) {
    const timer = new AbortController();
    let passedSignal;
    let cancelled = false;
    let calls = 0;
    const h = harness({
      signalAPI: { timeout(ms) { assert.equal(ms, duration); return timer.signal; }, any: AbortSignal.any },
      fetchImpl: async (_url, init) => {
        passedSignal = init.signal;
        calls++;
        return new Response(new ReadableStream({
          start(c) { c.enqueue(new TextEncoder().encode("{")); setImmediate(() => timer.abort()); },
          cancel() { cancelled = true; },
        }), { headers: { "content-type": "application/json" } });
      },
    });
    await assertSafe(await h.route(operation).POST(request(operation)), 504);
    assert.equal(passedSignal.aborted, true);
    assert.equal(cancelled, true);
    assert.equal(calls, 1);
  }
});

test("O: incoming request cancellation aborts the upstream signal and does not retry", async () => {
  const controller = new AbortController();
  let calls = 0;
  const h = harness({ fetchImpl: async (_url, init) => {
    calls++;
    return new Promise((_resolve, reject) => {
      init.signal.addEventListener("abort", () => reject(init.signal.reason), { once: true });
      controller.abort();
    });
  } });
  await assertSafe(await h.route("validate").POST(request("validate", { signal: controller.signal })), 408);
  assert.equal(calls, 1);
});


function withVersionTokens(operation, field, members) {
  const payload = { ...(operation === "validate" ? revision : selected) };
  delete payload[field];
  const rest = JSON.stringify(payload).slice(1, -1);
  return "{" + [...members.slice(0, 1), rest, ...members.slice(1)].join(",") + "}";
}

test("Corrections: both handlers preserve strict raw rubric and transcript version tokens", async () => {
  for (const operation of ["generate", "validate"]) {
    for (const field of ["rubric_version", "transcript_version"]) {
      const forwarded = [];
      const route = harness({ fetchImpl: async (_url, init) => {
        forwarded.push(init.body);
        return upstreamSuccess(operation);
      } }).route(operation);
      for (const [raw, decoded] of [["1", 1], ["2", 2], ["9007199254740991", Number.MAX_SAFE_INTEGER]]) {
        const body = withVersionTokens(operation, field, [JSON.stringify(field) + ":" + raw]);
        assert.equal((await route.POST(request(operation, { body }))).status, 200, field + " " + raw);
        assert.equal(JSON.parse(forwarded.at(-1))[field], decoded);
      }
      assert.equal(forwarded.length, 3);

      for (const raw of ["1.5", "1.0", "1e0", "1E+0", "1.00000000000000001", "0", "-1", "-0",
        "9007199254740992", "9007199254740993", "true", "false", '"1"', "null"]) {
        const body = withVersionTokens(operation, field, [JSON.stringify(field) + ":" + raw]);
        const response = await route.POST(request(operation, { body }));
        assert.equal(response.status, 422, operation + " " + field + " raw token " + raw);
        await assertSafe(response, 422);
      }
      const without = { ...(operation === "validate" ? revision : selected) };
      delete without[field];
      await assertSafe(await route.POST(request(operation, { payload: without })), 422);
      assert.equal(forwarded.length, 3);
    }
  }
});

test("Corrections: the last decoded version member wins, including escaped keys", async () => {
  for (const operation of ["generate", "validate"]) {
    for (const field of ["rubric_version", "transcript_version"]) {
      const literal = JSON.stringify(field);
      const escaped = '"' + field[0] + "\\u" + field.charCodeAt(1).toString(16).padStart(4, "0") + field.slice(2) + '"';
      const forwarded = [];
      const route = harness({ fetchImpl: async (_url, init) => {
        forwarded.push(init.body);
        return upstreamSuccess(operation);
      } }).route(operation);

      for (const keys of [[literal, literal], [literal, escaped], [escaped, literal]]) {
        const invalidLast = withVersionTokens(operation, field, [keys[0] + ":2", keys[1] + ":1.00000000000000001"]);
        await assertSafe(await route.POST(request(operation, { body: invalidLast })), 422);
        const validLast = withVersionTokens(operation, field, [keys[0] + ":1e0", keys[1] + ":2"]);
        assert.equal((await route.POST(request(operation, { body: validLast }))).status, 200);
        assert.equal(JSON.parse(forwarded.at(-1))[field], 2);
        assert.equal(forwarded.at(-1).split(literal + ":").length, 2, "one version key is forwarded");
      }
      assert.equal(forwarded.length, 3);
    }
  }
});

test("Corrections: raw token validation leaves JSON-like edited text byte-for-byte intact", async () => {
  // Replacing one token with one compact JSON example preserves the 43-word count.
  const edited_text = revision.edited_text.replace("café", '{"rubric_version":1e0,"transcript_version":1.00000000000000001}');
  const payload = { ...revision, edited_text };
  const calls = [];
  const route = harness({ fetchImpl: async (_url, init) => {
    calls.push(JSON.parse(init.body));
    const sample = await upstreamSuccess("validate").json();
    return Response.json({ ...sample, candidate: { ...sample.candidate, feedback_text: edited_text } });
  } }).route("validate");
  const response = await route.POST(request("validate", { payload }));
  assert.equal(response.status, 200);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].edited_text, edited_text);
  assert.equal((await response.json()).candidate.feedback_text, edited_text);
});
