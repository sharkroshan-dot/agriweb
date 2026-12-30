"use client";

import { useEffect } from "react";
import { useSession } from "next-auth/react";
import RoleMessagesPage from "../components/chat/role-messages-page";

const roleMap: Record<string, string> = {
  customer: "customer",
  farmer: "farmer",
  warehouse: "warehouse",
  delivery: "delivery",
  business: "business",
  admin: "admin",
  cooperative: "farmer",
  producer: "farmer",
  warehouse_manager: "warehouse",
  warehouse_admin: "warehouse",
  warehouse_staff: "warehouse",
  main_warehouse: "warehouse",
  local_hub: "warehouse",
  localhub: "warehouse",
  hub: "warehouse",
  hub_manager: "warehouse",
  local_hub_manager: "warehouse",
  delivery_partner: "delivery",
  delivery_agent: "delivery",
  delivery_manager: "delivery",
  driver: "delivery",
  partner: "delivery",
  pickup_team: "delivery",
  buyer: "business",
  wholesaler: "business",
  business_buyer: "business",
  super_admin: "admin",
  finance: "admin",
  finance_admin: "admin",
  operations: "admin",
  support: "admin",
  security: "admin",
};

export default function MessagesPage() {
  const { data: session, status } = useSession();
  const role = String((session?.user as any)?.role || "customer").toLowerCase();
  const normalizedRole = roleMap[role] || "customer";
  // The fixed site header is 68px for customer accounts and 64px for other roles.
  const headerHeight = normalizedRole === "customer" ? 68 : 64;

  useEffect(() => {
    window.scrollTo(0, 0);
  }, []);

  if (status === "loading") {
    return (
      <div className="flex min-h-[50vh] items-center justify-center text-sm text-slate-500">
        Loading AgriConnect conversations…
      </div>
    );
  }

  return (
    <main
      className="fixed inset-x-0 bottom-0 z-0 flex w-full min-w-0 flex-col overflow-hidden bg-slate-50"
      style={{ top: headerHeight, height: `calc(100dvh - ${headerHeight}px)` }}
    >
      <RoleMessagesPage role={normalizedRole} />
    </main>
  );
}
