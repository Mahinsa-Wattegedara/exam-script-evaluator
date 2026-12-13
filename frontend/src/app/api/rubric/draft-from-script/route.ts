import { cookies } from "next/headers";
import { NextResponse } from "next/server";

const BACKEND_URL = (process.env.BACKEND_URL || process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

export async function POST(request: Request) {
  try {
    const token = (await cookies()).get("ese_session_jwt")?.value;
    if (!token) {
      return NextResponse.json({ detail: "Sign in as a teacher to generate a rubric draft." }, { status: 401 });
    }
    const response = await fetch(`${BACKEND_URL}/api/v1/module2/rubric/draft-from-script`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
      },
      body: await request.text(),
      signal: AbortSignal.timeout(600000),
    });
    const data = await response.json().catch(() => ({}));
    return NextResponse.json(data, { status: response.status });
  } catch {
    return NextResponse.json({ detail: "Could not reach the rubric draft service." }, { status: 502 });
  }
}
