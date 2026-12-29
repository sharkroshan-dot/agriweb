import { NextRequest, NextResponse } from "next/server";
import { getToken } from "next-auth/jwt";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

export async function POST(request: NextRequest) {
  const secret = process.env.NEXTAUTH_SECRET || process.env.AUTH_SECRET;
  if (!secret) {
    return NextResponse.json({ success: false, message: "Authentication is not configured." }, { status: 503 });
  }

  const token = await getToken({ req: request, secret });
  if (!token?.accessToken) {
    return NextResponse.json({ success: true, message: "No active server session." });
  }

  const rawApiBaseUrl = process.env.API_URL || process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
  const apiBaseUrl = rawApiBaseUrl.endsWith("/api/v1")
    ? rawApiBaseUrl
    : `${rawApiBaseUrl.replace(/\/$/, "")}/api/v1`;

  try {
    await fetch(`${apiBaseUrl}/auth/logout`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${String(token.accessToken)}`,
      },
      body: JSON.stringify({ refresh_token: token.refreshToken || null }),
      cache: "no-store",
    });
  } catch {
    // The browser session is still cleared by NextAuth after this response.
    // The backend refresh token will expire naturally if the API is offline.
  }

  return NextResponse.json({ success: true });
}
