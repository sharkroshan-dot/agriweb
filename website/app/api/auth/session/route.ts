import { GET, POST } from "../[...nextauth]/route";

// Use NextAuth's own session endpoint for both reads and client-side updates.
// The dedicated /api/auth/session route previously exported GET only, causing
// NextAuth's update() call (POST) to fail with 405 Method Not Allowed.
export { GET, POST };
export const dynamic = "force-dynamic";
export const runtime = "nodejs";
