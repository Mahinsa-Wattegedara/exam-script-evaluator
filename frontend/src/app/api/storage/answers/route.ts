import { cookies } from "next/headers";
import { NextResponse } from "next/server";

const SESSION_COOKIE_NAME = "ese_session_jwt";
const BACKEND_URL = (process.env.BACKEND_URL || process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
const SAFE_ID = /^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$/;

async function authHeaders(): Promise<Record<string, string> | null> {
  const cookieStore = await cookies();
  const token = cookieStore.get(SESSION_COOKIE_NAME)?.value;
  if (!token) return null;
  return { Authorization: `Bearer ${token}` };
}

export async function PUT(request: Request) {
  try {
    const auth = await authHeaders();
    if (!auth) {
      return NextResponse.json(
        { ok: false, error: "Sign in as a teacher to save approved transcripts." },
        { status: 401 },
      );
    }
    const body = (await request.json()) as {
      answerId?: string;
      assessmentId?: string;
      scriptId?: string;
      scriptCode?: string;
      questionId?: string;
      transcriptVersion?: number;
      approvedText?: string;
      blankConfirmed?: boolean;
      ocrConfidence?: "HIGH" | "MEDIUM" | "LOW" | "UNKNOWN";
      evidence?: unknown[];
    };
    const answerId = typeof body.answerId === "string" ? body.answerId.trim() : "";
    if (!SAFE_ID.test(answerId)) {
      return NextResponse.json({ ok: false, error: "Invalid answerId." }, { status: 400 });
    }

    const res = await fetch(
      `${BACKEND_URL}/api/v1/module1/answers/${encodeURIComponent(answerId)}/approved`,
      {
        method: "PUT",
        headers: { "Content-Type": "application/json", ...auth },
        body: JSON.stringify({
          assessmentId: body.assessmentId,
          scriptId: body.scriptId,
          scriptCode: body.scriptCode,
          questionId: body.questionId,
          transcriptVersion: body.transcriptVersion,
          approvedText: body.approvedText,
          blankConfirmed: Boolean(body.blankConfirmed),
          ocrConfidence: body.ocrConfidence,
          evidence: Array.isArray(body.evidence) ? body.evidence : [],
        }),
        signal: AbortSignal.timeout(20000),
      },
    );
    const data = await res.json().catch(() => null);
    if (!res.ok) {
      return NextResponse.json(
        { ok: false, error: data?.detail || data?.error || `Transcript save failed (${res.status})` },
        { status: res.status },
      );
    }
    return NextResponse.json({ ok: true, ...data });
  } catch (err) {
    return NextResponse.json(
      { ok: false, error: err instanceof Error ? err.message : "Could not reach transcript storage service." },
      { status: 502 },
    );
  }
}
