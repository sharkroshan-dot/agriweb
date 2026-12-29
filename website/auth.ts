import NextAuth from "next-auth";
import Credentials from "next-auth/providers/credentials";
type AppRole = "customer" | "farmer" | "warehouse" | "delivery" | "admin" | "business";

function normalizeRole(role?: string): AppRole {
  const value = String(role || "customer").trim().toLowerCase().replace(/[\s-]+/g, "_");
  // The website exposes six account roles. Legacy staff categories are
  // presented under Admin; the backend retains their narrower permissions.
  if (["farmer", "producer", "cooperative"].includes(value)) return "farmer";
  if (["warehouse", "warehouse_manager", "warehouse_admin", "warehouse_staff", "main_warehouse", "local_hub", "localhub", "hub", "hub_manager", "local_hub_manager"].includes(value)) return "warehouse";
  if (["delivery", "delivery_partner", "delivery_agent", "delivery_manager", "driver", "partner", "pickup_team", "pickup"].includes(value)) return "delivery";
  if (["business", "buyer", "wholesaler", "business_buyer"].includes(value)) return "business";
  if (["admin", "super_admin", "finance", "finance_admin", "support", "operations", "security"].includes(value)) return "admin";
  return "customer";
}

async function authenticateWithBackend(identifier: string, password: string, isDelivery: boolean = false) {
  const rawApiBaseUrl = process.env.NEXT_PUBLIC_API_URL || process.env.API_URL || "http://localhost:8000";
  const apiBaseUrl = rawApiBaseUrl.endsWith("/api/v1") ? rawApiBaseUrl : `${rawApiBaseUrl.replace(/\/$/, "")}/api/v1`;

  let response: Response;
  try {
    // Delivery partners use phone number as primary identifier with OTP
    const loginMethod = isDelivery ? "phone" : "username";
    response = await fetch(`${apiBaseUrl}/auth/login`, {
      method: "POST",
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
      },
      body: new URLSearchParams({ username: identifier, password, login_method: loginMethod }),
    });
  } catch {
    throw new Error("Network error");
  }

  if (!response.ok) {
    const reason = response.status === 403 ? "Account not verified" : "Invalid credentials";
    throw new Error(reason);
  }

  const payload = await response.json();
  const user = payload.user || {};
  let facilityType = user.facilityType || null;
  try {
    const meResponse = await fetch(`${apiBaseUrl}/users/me`, { headers: { Authorization: `Bearer ${payload.access_token}` } });
    if (meResponse.ok) {
      const mePayload = await meResponse.json();
      facilityType = mePayload.facilityType || mePayload.facility_type || mePayload.user?.facilityType || facilityType;
    }
  } catch { /* keep the login payload fallback */ }

  return {
    id: user.id || user.userId || identifier,
    email: user.email || identifier,
    name: [user.firstName, user.lastName].filter(Boolean).join(" ") || identifier,
    image: user.avatar_url || user.avatarUrl,
    phone: user.phone || "",
    // role is the six-role UI identity; permissionRole preserves the real
    // backend role so legacy finance/support accounts do not gain Admin access.
    role: normalizeRole(user.role),
    permissionRole: String(user.role || "customer").trim().toLowerCase(),
    facilityType,
    accessToken: payload.access_token,
    refreshToken: payload.refresh_token,
    expiresIn: payload.expires_in,
  };
}

async function refreshBackendAccessToken(refreshToken: string) {
  const rawApiBaseUrl = process.env.NEXT_PUBLIC_API_URL || process.env.API_URL || "http://localhost:8000";
  const apiBaseUrl = rawApiBaseUrl.endsWith("/api/v1") ? rawApiBaseUrl : `${rawApiBaseUrl.replace(/\/$/, "")}/api/v1`;

  try {
    const response = await fetch(`${apiBaseUrl}/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refreshToken }),
    });
    if (!response.ok) return null;
    return await response.json();
  } catch {
    return null;
  }
}

// Next.js evaluates this module during `next build`. Keep the module
// build-safe when deployment secrets are injected only at runtime.
const authSecret =
  process.env.NEXTAUTH_SECRET ||
  process.env.AUTH_SECRET ||
  (process.env.NODE_ENV === "production" ? "" : "agriconnect-local-build-secret-only");

// The placeholder keeps next build independent of runtime-only secrets.
// Production hosting must provide NEXTAUTH_SECRET; the auth and middleware
// endpoints are expected to run only with that deployment secret configured.

export const authOptions = {
  secret: authSecret,
  session: {
    strategy: "jwt",
    // Keep the browser session for 30 days with rolling backend refresh.
    // Users are signed out immediately when they explicitly choose Logout.
    maxAge: 30 * 24 * 60 * 60,
    updateAge: 60 * 60,
  },
  useSecureCookies: process.env.NODE_ENV === "production",
  cookies: process.env.NODE_ENV === "production" ? {
    sessionToken: {
      name: "__Secure-next-auth.session-token",
      options: { httpOnly: true, sameSite: "lax", path: "/", secure: true },
    },
  } : undefined,
  pages: {
    signIn: "/login",
  },
  providers: [
    Credentials({
      name: "Credentials",
      credentials: {
        phone: { label: "Phone Number", type: "tel" },
        email: { label: "Email", type: "email" },
        password: { label: "Password", type: "password" },
        role: { label: "Role", type: "text" },
      },
      async authorize(credentials) {
        const email = credentials?.email?.toString() || "";
        const password = credentials?.password?.toString() || "";
        const requestedRole = normalizeRole(credentials?.role?.toString());
        const phone = credentials?.phone?.toString() || "";

        // For delivery partners, prioritize phone number login with OTP
        if (requestedRole === "delivery" && phone) {
          if (!email) {
            // Use phone as the identifier
            const backendUser = await authenticateWithBackend(phone, password, true);
            if (backendUser) {
              return requestedRole && backendUser.role !== requestedRole ? null : backendUser;
            }
            return null;
          }
        }

        if (!email || !password) {
          return null;
        }

        const backendUser = await authenticateWithBackend(email, password);
        if (backendUser) {
          return requestedRole && backendUser.role !== requestedRole ? null : backendUser;
        }

        return null;
      },
    }),
    Credentials({
      id: "otp",
      name: "OTP",
      credentials: {
        id: {},
        email: {},
        name: {},
        image: {},
        role: {},
        accessToken: {},
        refreshToken: {},
      },
async authorize(credentials) {
        const accessToken = credentials?.accessToken?.toString() || "";
        if (!accessToken) {
          return null;
        }

        // Validate the token against the backend and derive the real role,
        // so a client cannot mint a session claiming any role it likes.
        const rawApiBaseUrl = process.env.NEXT_PUBLIC_API_URL || process.env.API_URL || "http://localhost:8000";
        const apiBaseUrl = rawApiBaseUrl.endsWith("/api/v1") ? rawApiBaseUrl : `${rawApiBaseUrl.replace(/\/$/, "")}/api/v1`;
        try {
          const me = await fetch(`${apiBaseUrl}/users/me`, {
            headers: { Authorization: `Bearer ${accessToken}` },
          });
          if (!me.ok) {
            return null;
          }
          const backendUser = await me.json();
          const userId = backendUser?.id || backendUser?.userId || credentials?.id?.toString() || "";
          if (!userId) {
            return null;
          }
          return {
            id: userId,
            email: backendUser?.email || credentials?.email?.toString() || "",
            name: [backendUser?.first_name || backendUser?.firstName, backendUser?.last_name || backendUser?.lastName].filter(Boolean).join(" ") || "",
            image: backendUser?.avatar_url || backendUser?.avatarUrl || null,
            phone: backendUser?.phone || "",
            role: normalizeRole(backendUser?.role),
            permissionRole: String(backendUser?.role || "customer").trim().toLowerCase(),
            facilityType: backendUser?.facilityType || backendUser?.facility_type || backendUser?.user?.facilityType || null,
            accessToken,
            refreshToken: credentials?.refreshToken?.toString() || "",
            expiresIn: 3600,
          };
        } catch {
          return null;
        }
      },
    }),
  ],
  callbacks: {
    async jwt({ token, user, trigger, session }) {
      if (user) {
        token.id = user.id;
        token.name = user.name;
        token.email = user.email;
        token.role = user.role;
        (token as any).permissionRole = (user as any).permissionRole || user.role;
        (token as any).facilityType = (user as any).facilityType || null;
        token.picture = user.image;
        (token as any).phone = (user as any).phone || "";
        token.accessToken = (user as any).accessToken;
        token.refreshToken = (user as any).refreshToken;
        token.accessTokenExpires = Date.now() + ((user as any).expiresIn || 3600) * 1000;
      } else if (token.accessToken && token.refreshToken &&
        Number(token.accessTokenExpires || 0) <= Date.now() + 30_000) {
        const refreshed = await refreshBackendAccessToken(token.refreshToken as string);
        if (refreshed?.access_token) {
          token.accessToken = refreshed.access_token;
          if (refreshed.refresh_token) token.refreshToken = refreshed.refresh_token;
          token.accessTokenExpires = Date.now() + (refreshed.expires_in || 3600) * 1000;
        } else {
          token.error = "RefreshAccessTokenError";
        }
      }
      if (trigger === "update" && session) {
        if (typeof (session as any).image === "string") token.picture = (session as any).image;
        if (typeof (session as any).phone === "string") (token as any).phone = (session as any).phone;
        if (typeof (session as any).name === "string") token.name = (session as any).name;
      }
      return token;
    },
    async session({ session, token }) {
      if (session.user) {
        session.user.id = token.id as string;
        session.user.name = (token.name as string) || session.user.name;
        session.user.email = (token.email as string) || session.user.email;
        session.user.role = token.role as AppRole;
        (session.user as any).permissionRole = (token as any).permissionRole || token.role;
        (session.user as any).facilityType = (token as any).facilityType as string | null;
        session.user.image = token.picture as string;
        (session.user as any).phone = (token as any).phone || "";
      }
      // The access token is used by the existing API client. Never expose
      // the long-lived refresh token to browser JavaScript; logout uses a
      // same-origin server route that reads it from the encrypted JWT cookie.
      (session as any).accessToken = token.accessToken;
      return session;
    },
  },
};
 
const nextAuthHandler = NextAuth(authOptions as any);
 
export const handlers = {
  GET: nextAuthHandler,
  POST: nextAuthHandler,
};
 
export default nextAuthHandler;
