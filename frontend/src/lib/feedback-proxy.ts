import "server-only";

import { cookies } from "next/headers";
import {
  cancelFeedbackBody, FeedbackBodyError, feedbackRequestByteLimit, feedbackResponseByteLimit,
  parseFeedbackEditRequest, parseFeedbackEditResponse, parseFeedbackGenerationRequest,
  parseFeedbackGenerationResponse, readFeedbackJson, safeFeedbackHttpError,
} from "./feedback";

const routes = {
  generate: { endpoint: "/api/v1/module4/feedback/generate", deadlineMs: 180_000 },
  validate: { endpoint: "/api/v1/module4/feedback/validate", deadlineMs: 60_000 },
} as const;

function proxyError(status: number): Response {
  const error = safeFeedbackHttpError(status);
  const headers = new Headers({ "Cache-Control": "no-store" });
  if (error.status === 401) headers.set("WWW-Authenticate", "Bearer");
  return Response.json({ detail: error.detail }, { status: error.status, headers });
}

function backendEndpoint(endpoint: string): URL | null {
  try {
    const base = new URL(process.env.BACKEND_URL || "http://127.0.0.1:8000");
    if ((base.protocol !== "https:" && base.protocol !== "http:") || base.username || base.password
        || base.search || base.hash) return null;
    const path = base.pathname.replace(/\/+$/, "").replace(/(?:\/api\/v1)+$/, "");
    base.pathname = path + endpoint;
    return base;
  } catch {
    return null;
  }
}

function sameBrowserOrigin(request: Request): boolean {
  const origin = request.headers.get("origin");
  const fetchSite = request.headers.get("sec-fetch-site");
  return origin === new URL(request.url).origin && (fetchSite === null || fetchSite === "same-origin");
}

function parseFeedbackRequestBody(source: string): unknown {
  // Node supplies the original token for primitive values after resolving
  // duplicate keys. Validate the surviving top-level versions before reserializing.
  const invalidVersionHolders = new WeakSet<object>();
  const body: unknown = JSON.parse(source, function (this: object, key: string, value: unknown,
    context?: { source?: string }): unknown {
    if ((key === "rubric_version" || key === "transcript_version") && typeof value === "number"
        && (context?.source === undefined || !/^[1-9][0-9]*$/.test(context.source) || !Number.isSafeInteger(value))) {
      invalidVersionHolders.add(this);
    }
    return value;
  });
  if (typeof body === "object" && body !== null && invalidVersionHolders.has(body)) {
    throw new FeedbackBodyError("malformed");
  }
  return body;
}

export async function proxyFeedback(request: Request, operation: keyof typeof routes): Promise<Response> {
  let token: string | undefined;
  try {
    token = (await cookies()).get("ese_session_jwt")?.value;
  } catch {
    return proxyError(503);
  }
  if (!token || token !== token.trim() || !/^[A-Za-z0-9._~-]+$/.test(token)) return proxyError(401);
  if (!sameBrowserOrigin(request)) return proxyError(403);
  const route = routes[operation];
  const url = backendEndpoint(route.endpoint);
  if (!url) return proxyError(503);

  const deadline = AbortSignal.timeout(route.deadlineMs);
  const signal = AbortSignal.any([request.signal, deadline]);
  const interrupted = () => proxyError(request.signal.aborted ? 408 : 504);
  let body: unknown;
  try {
    body = await readFeedbackJson(request, feedbackRequestByteLimit, signal, parseFeedbackRequestBody);
  } catch (error) {
    if (signal.aborted) return interrupted();
    if (error instanceof FeedbackBodyError && error.kind === "type") return proxyError(415);
    if (error instanceof FeedbackBodyError && error.kind === "size") return proxyError(413);
    return proxyError(422);
  }
  const generation = operation === "generate" ? parseFeedbackGenerationRequest(body) : null;
  const edit = operation === "validate" ? parseFeedbackEditRequest(body) : null;
  if (!generation && !edit) return proxyError(422);

  try {
    const payload = JSON.stringify(generation ?? edit);
    if (new TextEncoder().encode(payload).byteLength > feedbackRequestByteLimit) return proxyError(413);
    signal.throwIfAborted();
    const upstream = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
      cache: "no-store", redirect: "error", signal, body: payload,
    });
    if (upstream.status !== 200 || upstream.redirected) {
      cancelFeedbackBody(upstream.body);
      if (signal.aborted) return interrupted();
      return proxyError(upstream.redirected ? 502 : upstream.status);
    }
    const data = await readFeedbackJson(upstream, feedbackResponseByteLimit, signal);
    const checked = generation ? parseFeedbackGenerationResponse(data, generation)
      : edit && parseFeedbackEditResponse(data, edit);
    if (signal.aborted) return interrupted();
    return checked ? Response.json(checked, { headers: { "Cache-Control": "no-store" } }) : proxyError(502);
  } catch {
    return signal.aborted ? interrupted() : proxyError(502);
  }
}
