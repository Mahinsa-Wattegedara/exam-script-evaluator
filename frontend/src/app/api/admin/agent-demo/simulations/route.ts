import { cookies } from "next/headers";
import { NextResponse } from "next/server";

const SESSION_COOKIE_NAME = "ese_session_jwt";
const SCENARIO_IDS = [
  "agreement_clean",
  "equal_total_dispute",
  "threshold_exceeded",
  "post_revision_deadlock",
] as const;
const ABLATION_MODES = ["no_exchange", "score_exchange", "evidence_exchange"] as const;

type ScenarioId = (typeof SCENARIO_IDS)[number];
type AblationMode = (typeof ABLATION_MODES)[number];

function isOneOf<T extends string>(value: unknown, values: readonly T[]): value is T {
  return typeof value === "string" && values.some((candidate) => candidate === value);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export async function POST(request: Request) {
  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return NextResponse.json({ error: "Request body must be valid JSON." }, { status: 400 });
  }

  if (
    !isRecord(body) ||
    !isOneOf(body.scenario_id, SCENARIO_IDS) ||
    !isOneOf(body.ablation_mode, ABLATION_MODES)
  ) {
    return NextResponse.json(
      { error: "Choose a supported scenario_id and ablation_mode." },
      { status: 400 },
    );
  }

  const payload: { scenario_id: ScenarioId; ablation_mode: AblationMode } = {
    scenario_id: body.scenario_id,
    ablation_mode: body.ablation_mode,
  };
  const token = (await cookies()).get(SESSION_COOKIE_NAME)?.value;
  if (!token) {
    return NextResponse.json({ error: "Sign in as an Admin to run this demo." }, { status: 401 });
  }

  const backendUrl = (process.env.BACKEND_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

  try {
    const backendResponse = await fetch(
      `${backendUrl}/api/v1/admin/agent-demo/simulations`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(90000),
      },
    );

    if (!backendResponse.ok) {
      let responseBody: unknown;
      try {
        responseBody = await backendResponse.json();
      } catch {
        return NextResponse.json(
          { error: "The simulation backend returned an invalid response." },
          { status: 502 },
        );
      }
      const message =
        isRecord(responseBody) && typeof responseBody.detail === "string"
          ? responseBody.detail
          : "The simulation backend rejected the request.";
      return NextResponse.json({ error: message }, { status: backendResponse.status });
    }

    if (!backendResponse.body) {
      return NextResponse.json(
        { error: "The simulation backend returned no event stream." },
        { status: 502 },
      );
    }

    return new Response(backendResponse.body, {
      status: backendResponse.status,
      headers: {
        "Content-Type": "text/event-stream; charset=utf-8",
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
      },
    });
  } catch (error) {
    const detail = error instanceof Error ? error.message : "Unknown connection error.";
    return NextResponse.json(
      { error: `Could not reach the FastAPI simulation backend: ${detail}` },
      { status: 502 },
    );
  }
}
