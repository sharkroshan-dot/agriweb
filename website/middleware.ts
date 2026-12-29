import { withAuth } from "next-auth/middleware";
import { NextResponse } from "next/server";

const ROLE_PROTECTED_PREFIXES: Record<string, string> = {
  "/admin": "admin",
  "/farmer": "farmer",
  "/customer": "customer",
  "/delivery": "delivery",
  "/warehouse": "warehouse",
  "/business": "business",
};

// Route-group pages under (customer) intentionally have short public-looking
// URLs such as /orders and /harvests.  They are still customer-only pages.
// Keep genuinely public marketplace/discovery routes outside this list.
const CUSTOMER_ONLY_PREFIXES = [
  "/cart", "/checkout", "/orders", "/profile", "/reviews", "/wallet",
  "/refunds", "/subscriptions", "/agripoints", "/alerts", "/pickups",
  "/my-deliveries", "/delivery-slots", "/bulk-orders",
  "/wishlist", "/harvests", "/payments",
];

const WAREHOUSE_ONLY_PREFIXES = [
  // Warehouse role-group pages that intentionally use short URLs.
  // These paths are not covered by ROLE_PROTECTED_PREFIXES because their
  // filesystem parent is the (warehouse) route group, not /warehouse.
  "/collections", "/pickup-routes", "/pickup-team",
  "/stock", "/incoming", "/outgoing", "/cold-storage", "/transfers",
];

function normalizePermissionRole(role: unknown): string {
  const value = String(role || "").trim().toLowerCase().replace(/[\s-]+/g, "_");
  // Normalize historical labels for the five public account types. Keep
  // privileged legacy staff roles (finance/support/operations) distinct so
  // they do not inherit the full Admin route permissions.
  if (["producer", "cooperative"].includes(value)) return "farmer";
  if (["warehouse_manager", "warehouse_admin", "warehouse_staff", "main_warehouse", "local_hub", "localhub", "hub", "hub_manager", "local_hub_manager"].includes(value)) return "warehouse";
  if (["delivery_partner", "delivery_agent", "delivery_manager", "driver", "partner", "pickup_team", "pickup"].includes(value)) return "delivery";
  if (["buyer", "wholesaler", "business_buyer"].includes(value)) return "business";
  return value;
}

function matches(pathname: string, prefix: string) {
  return pathname === prefix || pathname.startsWith(prefix + "/");
}

export default withAuth(
  function middleware(req) {
    const token = req.nextauth.token;
    const { pathname } = req.nextUrl;

    const requiredRole =
      Object.entries(ROLE_PROTECTED_PREFIXES).find(([prefix]) => matches(pathname, prefix))?.[1]
      || (CUSTOMER_ONLY_PREFIXES.some((prefix) => matches(pathname, prefix)) ? "customer" : undefined)
      || (WAREHOUSE_ONLY_PREFIXES.some((prefix) => matches(pathname, prefix)) ? "warehouse" : undefined);

    // The session role is the six-role UI identity. Always enforce access
    // with the original backend permission role so legacy finance/support
    // accounts mapped to the Admin interface cannot open Admin-only routes.
    const permissionRole = normalizePermissionRole(
      (token as any)?.permissionRole || token?.role,
    );

    if (requiredRole && permissionRole !== requiredRole) {
      const destination = req.nextUrl.clone();
      const uiRole = typeof token?.role === "string" ? token.role : "";
      // Legacy staff accounts are shown the Admin communication interface,
      // but are not full Admins; keep them in Messages rather than redirecting
      // them into an Admin dashboard they are not authorized to open.
      destination.pathname =
        uiRole === "admin" && permissionRole !== "admin"
          ? "/messages"
          : uiRole ? `/${uiRole}/dashboard` : "/login";
      destination.search = "";
      return NextResponse.redirect(destination);
    }

    return NextResponse.next();
  },
  {
    pages: { signIn: "/login" },
    callbacks: {
      authorized({ token, req }) {
        const { pathname } = req.nextUrl;
        const publicPaths = [
          "/", "/login", "/register", "/verify", "/search", "/product", "/categories",
          "/roadmap", "/api", "/_next", "/images", "/marketplace", "/nearby", "/trace", "/cooperative-invite",
        ];
        if (publicPaths.some((p) => matches(pathname, p))) return true;
        return !!token;
      },
    },
  },
);

export const config = {
  matcher: ["/((?!api|_next/static|_next/image|favicon.ico).*)"],
};
