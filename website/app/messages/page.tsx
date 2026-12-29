"use client";

import { useState } from "react";
import { useSession } from "next-auth/react";
import { Bell, ShieldCheck, AlertTriangle, MessageSquare } from "lucide-react";
import RoleMessagesPage from "../components/chat/role-messages-page";
import { NotificationsCenter } from "../components/notifications/notifications-center";
import { OfficialIssuesPanel } from "./official-issues-panel";

const roleMap: Record<string, string> = {
  customer: "customer",
  farmer: "farmer",
  cooperative: "cooperative",
  warehouse: "warehouse",
  warehouse_manager: "warehouse",
  main_warehouse: "warehouse",
  local_hub: "local_hub",
  hub: "local_hub",
  hub_manager: "local_hub",
  delivery: "delivery",
  delivery_partner: "delivery",
  delivery_agent: "delivery",
  business: "business",
  buyer: "business",
  wholesaler: "business",
  admin: "admin",
  super_admin: "admin",
  operations: "admin",
  support: "admin",
};

type MessageView = "conversations" | "notifications" | "issues";

export default function MessagesPage() {
  const { data: session, status } = useSession();
  const role = String((session?.user as any)?.role || "customer").toLowerCase();
  const [view, setView] = useState<MessageView>("conversations");

  if (status === "loading") {
    return <div className="flex min-h-[50vh] items-center justify-center text-sm text-slate-500">Loading AgriConnect Messages…</div>;
  }

  const tabs: { id: MessageView; label: string; icon: typeof MessageSquare }[] = [
    { id: "conversations", label: "Conversations", icon: MessageSquare },
    { id: "notifications", label: "Notifications", icon: Bell },
    { id: "issues", label: "Issues & Rescheduling", icon: AlertTriangle },
  ];

  return (
    <main className="mx-auto w-full max-w-[1800px] space-y-3 px-2 py-3 sm:px-4 lg:px-5">
      <header className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-200 bg-white p-3 shadow-sm">
        <div className="flex items-center gap-3">
          <span className="rounded-xl bg-emerald-100 p-2.5 text-emerald-700"><ShieldCheck className="h-6 w-6" /></span>
          <div>
            <h1 className="text-xl font-bold text-slate-900">AgriConnect Messages</h1>
            <p className="text-sm text-slate-500">Conversations, notifications, order updates and support in one place.</p>
          </div>
        </div>
        <span className="inline-flex items-center gap-2 rounded-full bg-emerald-50 px-3 py-2 text-xs font-semibold text-emerald-800">
          <ShieldCheck className="h-4 w-4" /> Role-secured communication
        </span>
      </header>

      <nav aria-label="Message centre sections" className="flex flex-wrap gap-2 rounded-xl border border-slate-200 bg-white p-2 shadow-sm">
        {tabs.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            onClick={() => setView(id)}
            aria-current={view === id ? "page" : undefined}
            className={`inline-flex items-center gap-2 rounded-lg px-4 py-2.5 text-sm font-semibold transition ${view === id ? "bg-emerald-700 text-white shadow-sm" : "text-slate-600 hover:bg-emerald-50 hover:text-emerald-800"}`}
          >
            <Icon className="h-4 w-4" /> {label}
          </button>
        ))}
      </nav>

      <section className="min-w-0">
        {view === "conversations" && <RoleMessagesPage role={roleMap[role] || role} />}
        {view === "notifications" && <NotificationsCenter />}
        {view === "issues" && <OfficialIssuesPanel />}
      </section>
    </main>
  );
}
