import { cookies } from "next/headers";
import { NextResponse } from "next/server";

const SESSION_COOKIE_NAME = "ese_session_jwt";
const BACKEND_URL = (process.env.BACKEND_URL || process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

async function authHeaders(): Promise<Record<string, string> | null> {
  const cookieStore = await cookies();
  const token = cookieStore.get(SESSION_COOKIE_NAME)?.value;
  if (!token) return null;
  return { Authorization: `Bearer ${token}` };
}

export async function GET() {
  try {
    const auth = await authHeaders();
    if (!auth) {
      return NextResponse.json({ ok: false, error: "Administrator authentication required." }, { status: 401 });
    }
    const res = await fetch(`${BACKEND_URL}/api/v1/admin/teachers`, {
      method: "GET",
      headers: auth,
      cache: "no-store",
      signal: AbortSignal.timeout(15000),
    });
    const data = await res.json().catch(() => null);
    if (!res.ok) {
      return NextResponse.json(
        { ok: false, error: data?.detail || data?.error || `Failed to load teachers (${res.status})` },
        { status: res.status },
      );
    }
    return NextResponse.json(data ?? { ok: true, teachers: [] });
  } catch {
    return NextResponse.json({ ok: false, error: "Could not reach backend teacher service." }, { status: 502 });
  }
}

export async function POST(req: Request) {
  try {
    const auth = await authHeaders();
    if (!auth) {
      return NextResponse.json({ ok: false, error: "Administrator authentication required." }, { status: 401 });
    }
    const body = (await req.json()) as {
      username?: string;
      email?: string;
      password?: string;
      displayName?: string;
    };
    const res = await fetch(`${BACKEND_URL}/api/v1/admin/teachers`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...auth },
      body: JSON.stringify({
        username: body.username?.trim() ?? "",
        email: body.email?.trim() || undefined,
        password: body.password ?? "",
        role: "TEACHER",
        displayName: body.displayName?.trim() || undefined,
      }),
      signal: AbortSignal.timeout(15000),
    });
    const data = await res.json().catch(() => null);
    if (!res.ok || !data?.ok) {
      return NextResponse.json(
        { ok: false, error: data?.detail || data?.error || `Could not create teacher (${res.status})` },
        { status: res.status },
      );
    }
    return NextResponse.json(data);
  } catch {
    return NextResponse.json({ ok: false, error: "Could not reach backend teacher service." }, { status: 502 });
  }
}

export async function DELETE(req: Request) {
  try {
    const auth = await authHeaders();
    if (!auth) {
      return NextResponse.json({ ok: false, error: "Administrator authentication required." }, { status: 401 });
    }
    const url = new URL(req.url);
    const username = (url.searchParams.get("username") || "").trim();
    if (!username) {
      return NextResponse.json({ ok: false, error: "Teacher username is required." }, { status: 400 });
    }
    const res = await fetch(
      `${BACKEND_URL}/api/v1/admin/teachers/${encodeURIComponent(username)}`,
      {
        method: "DELETE",
        headers: auth,
        signal: AbortSignal.timeout(15000),
      },
    );
    const data = await res.json().catch(() => null);
    if (!res.ok || !data?.ok) {
      return NextResponse.json(
        { ok: false, error: data?.detail || data?.error || `Could not remove teacher (${res.status})` },
        { status: res.status },
      );
    }
    return NextResponse.json(data);
  } catch {
    return NextResponse.json({ ok: false, error: "Could not reach backend teacher service." }, { status: 502 });
  }
}
