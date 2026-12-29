"use client";

import { useEffect } from "react";
import { useSession } from "next-auth/react";
import { ShieldCheck } from "lucide-react";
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
    <main className="mx-auto w-full max-w-[1800px] space-y-3 px-2 pb-3 pt-[84px] sm:px-4 lg:px-5 max-md:pt-[78px]">
      <header className="flex items-center gap-3 rounded-2xl border bg-white p-3 shadow-sm">
        <span className="rounded-xl bg-emerald-100 p-2.5 text-emerald-700">
          <ShieldCheck className="h-6 w-6" />
        </span>
        <div>
          <h1 className="text-xl font-bold text-slate-900">AgriConnect Official</h1>
          <p className="text-sm text-slate-500">
            Order, delivery, support and official updates in their relevant conversations.
          </p>
        </div>
      </header>

      <RoleMessagesPage role={roleMap[role] || "customer"} />
    </main>
  );
}
