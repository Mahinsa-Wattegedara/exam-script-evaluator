import { cookies } from "next/headers";
import { NextResponse } from "next/server";

async function forward(request: Request, runId?: string) {
  const token = (await cookies()).get("ese_session_jwt")?.value;
  if (!token) {
    return NextResponse.json({ detail: "Sign in as a teacher to use evaluations." }, { status: 401 });
  }
  const backend = (process.env.BACKEND_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
  const simulation = request.method === "POST" && !!runId;
  const path = runId ? `/${runId}${simulation ? "/simulate" : ""}` : "";
  try {
    const body = request.method === "POST" ? await request.text() : undefined;
    const response = await fetch(`${backend}/api/v1/module2/evaluations${path}`, {
      method: request.method,
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body,
      cache: "no-store",
      signal: AbortSignal.timeout(simulation ? 125000 : 35000),
    });
    const data = await response.json().catch(() => ({ detail: "The evaluation service returned an unreadable response." }));
    return NextResponse.json(data, { status: response.status, headers: { "Cache-Control": "no-store" } });
  } catch {
    return NextResponse.json({ detail: "The evaluation service could not be reached. Refresh the saved run to check its status." }, { status: 502 });
  }
}

export async function POST(request: Request) {
  if (new URL(request.url).searchParams.has("simulate")) {
    if (process.env.NODE_ENV !== "development") {
      return NextResponse.json({ detail: "Unavailable." }, { status: 404 });
    }
    return forwardRun(request);
  }
  return forward(request);
}

export async function GET(request: Request) {
  return forwardRun(request);
}

function forwardRun(request: Request) {
  const runId = new URL(request.url).searchParams.get("run_id");
  if (!runId || !/^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(runId)) {
    return NextResponse.json({ detail: "Enter a valid evaluation run ID." }, { status: 400 });
  }
  return forward(request, runId);
}
