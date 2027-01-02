import NextAuth from "next-auth";
import Credentials from "next-auth/providers/credentials";
type AppRole = "customer" | "farmer" | "warehouse" | "delivery" | "admin" | "business";

function normalizeRole(role?: string): AppRole {
  // Normalize legacy role labels into the six canonical website roles.
  const normalized = String(role || "").trim().toLowerCase().replace(/[\s-]+/g, "_");
  switch (normalized) {
    case "farmer":
      return "farmer";
    case "warehouse":
    case "warehouse_manager":
      return "warehouse";
    case "delivery":
    case "delivery_partner":
    case "delivery_person":
    case "deliveryperson":
      return "delivery";
    case "admin":
    case "super_admin":
      return "admin";
    case "business":
      return "business";
    case "customer":
      return "customer";
    default:
      throw new Error("Unsupported account role");
  }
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
    role: normalizeRole(user.role),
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
  "agriconnect-build-secret-change-in-production";

export const authOptions = {
  secret: authSecret,
  session: {
    strategy: "jwt",
  },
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

        // Delivery Partner accounts are provisioned by a Warehouse or Local Hub.
        // Treat the registered phone number as the primary password-login
        // identifier, while still allowing an email address when one is entered.
        const deliveryIdentifier = phone || email;
        if (requestedRole === "delivery" && deliveryIdentifier && password) {
          const backendUser = await authenticateWithBackend(deliveryIdentifier, password, true);
          return backendUser?.role === "delivery" ? backendUser : null;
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
          const profile = await me.json();
          // /users/me returns a UserProfileResponse with the account under
          // "user" and role-specific details under "role_profile". Reading
          // only profile.role silently treated every OTP account as Customer.
          // Resolve identity and role from the canonical nested user first.
          const backendUser = profile?.user && typeof profile.user === "object"
            ? profile.user
            : profile;
          const userId = backendUser?.id || backendUser?.userId || profile?.id || credentials?.id?.toString() || "";
          if (!userId) {
            return null;
          }
          let actualRole: AppRole;
          let requestedRole: AppRole;
          try {
            actualRole = normalizeRole(backendUser?.role || profile?.role);
            requestedRole = normalizeRole(credentials?.role?.toString());
          } catch {
            return null;
          }
          // Selected role must match the backend account role before a
          // session is issued. It is not merely a dashboard redirect hint.
          if (actualRole !== requestedRole) {
            return null;
          }
          const firstName = backendUser?.first_name || backendUser?.firstName || "";
          const lastName = backendUser?.last_name || backendUser?.lastName || "";
          return {
            id: userId,
            email: backendUser?.email || profile?.email || credentials?.email?.toString() || "",
            name: [firstName, lastName].filter(Boolean).join(" ") || credentials?.name?.toString() || "",
            image: backendUser?.avatar_url || backendUser?.avatarUrl || null,
            phone: backendUser?.phone || backendUser?.phoneNumber || "",
            role: actualRole,
            facilityType: backendUser?.facilityType || backendUser?.facility_type || profile?.facilityType || profile?.facility_type || null,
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
        (session.user as any).facilityType = (token as any).facilityType as string | null;
        session.user.image = token.picture as string;
        (session.user as any).phone = (token as any).phone || "";
      }
      (session as any).accessToken = token.accessToken;
      (session as any).refreshToken = token.refreshToken;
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
