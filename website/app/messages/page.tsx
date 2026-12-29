"use client";

import { useCallback, useEffect, useState } from "react";
import { useSession } from "next-auth/react";
import { Bell, ShieldCheck, AlertTriangle, RefreshCw, MessageSquare, Megaphone, ClipboardList } from "lucide-react";
import RoleMessagesPage from "../components/chat/role-messages-page";
import { OfficialIssuesPanel } from "./official-issues-panel";
import { api } from "../lib/api/client";

type Notice = {
  id: string;
  title: string;
  message: string;
  createdAt?: string;
  isRead?: boolean;
  data?: Record<string, any>;
};

const roleMap: Record<string, string> = {
  // Canonical AgriConnect account roles.
  customer: "customer",
  farmer: "farmer",
  warehouse: "warehouse",
  delivery: "delivery",
  business: "business",
  admin: "admin",
  // Backward-compatible account aliases. Facility types and admin functions
  // never create additional login roles.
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
  const [view, setView] = useState<"conversations" | "issues">("conversations");
  const [notices, setNotices] = useState<Notice[]>([]);
  const [unread, setUnread] = useState(0);
  const [loadingNotices, setLoadingNotices] = useState(false);

  // The conversation columns scroll internally; restore the document to the
  // page top so the title and primary Messages controls are not hidden.
  useEffect(() => {
    window.scrollTo(0, 0);
  }, []);

  const loadNotices = useCallback(async () => {
    if (status !== "authenticated") return;
    setLoadingNotices(true);
    try {
      const response: any = await api.get("/notifications/", { params: { limit: 12 } });
      const payload = response?.data || response;
      const list = payload?.notifications || payload?.data?.notifications || [];
      setNotices(Array.isArray(list) ? list : []);
      setUnread(Number(payload?.unreadCount ?? payload?.data?.unreadCount ?? 0));
    } catch {
      // The conversation inbox remains usable if the notification service is unavailable.
    } finally {
      setLoadingNotices(false);
    }
  }, [status]);

  useEffect(() => {
    void loadNotices();
    const timer = window.setInterval(() => void loadNotices(), 15000);
    return () => window.clearInterval(timer);
  }, [loadNotices]);

  if (status === "loading") {
    return <div className="flex min-h-[50vh] items-center justify-center text-sm text-slate-500">Loading AgriConnect Official…</div>;
  }

  return (
    <main className="mx-auto w-full max-w-[1800px] space-y-3 px-2 pb-3 pt-[84px] sm:px-4 lg:px-5 max-md:pt-[78px]">
      <header className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border bg-white p-3 shadow-sm">
        <div className="flex items-center gap-3">
          <span className="rounded-xl bg-emerald-100 p-2.5 text-emerald-700"><ShieldCheck className="h-6 w-6" /></span>
          <div>
            <h1 className="text-xl font-bold text-slate-900">AgriConnect Official</h1>
            <p className="text-sm text-slate-500">Conversations, official updates and order-related issues in one place.</p>
          </div>
        </div>
        <button onClick={() => void loadNotices()} className="inline-flex items-center gap-2 rounded-lg border px-3 py-2 text-sm text-slate-700 hover:bg-slate-50" disabled={loadingNotices}>
          <RefreshCw className={`h-4 w-4 ${loadingNotices ? "animate-spin" : ""}`} /> Refresh updates
        </button>
      </header>

      <div className="flex flex-wrap gap-2">
        <button onClick={() => setView("conversations")} className={`inline-flex items-center gap-2 rounded-full px-4 py-2 text-sm font-semibold ${view === "conversations" ? "bg-emerald-700 text-white" : "border bg-white text-slate-600"}`}>
          <MessageSquare className="h-4 w-4" /> Conversations
        </button>
        <button onClick={() => setView("issues")} className={`inline-flex items-center gap-2 rounded-full px-4 py-2 text-sm font-semibold ${view === "issues" ? "bg-emerald-700 text-white" : "border bg-white text-slate-600"}`}>
          <AlertTriangle className="h-4 w-4" /> Issues & Rescheduling
        </button>
      </div>

      <div className={`grid min-w-0 gap-3 ${view === "conversations" ? "grid-cols-1" : "xl:grid-cols-[minmax(0,1fr)_320px]"}`}>
        <section className="min-w-0">
          {view === "conversations" ? (
            <RoleMessagesPage role={roleMap[role] || "customer"} />
          ) : (
            <OfficialIssuesPanel />
          )}
        </section>

        <aside className={`space-y-4 ${view === "conversations" ? "hidden" : ""}`}>
          <section className="overflow-hidden rounded-2xl border bg-white shadow-sm">
            <div className="flex items-center justify-between border-b bg-slate-50 px-4 py-3">
              <div className="flex items-center gap-2 font-semibold text-slate-800"><Bell className="h-4 w-4 text-emerald-700" /> Official notifications</div>
              {unread > 0 && <span className="rounded-full bg-red-600 px-2 py-0.5 text-xs font-bold text-white">{unread}</span>}
            </div>
            <div className="divide-y">
              {notices.length === 0 && <p className="p-5 text-sm text-slate-500">No notifications available yet.</p>}
              {notices.slice(0, 8).map((notice) => (
                <button key={notice.id} onClick={() => {
                  void api.put(`/notifications/${notice.id}/read`).catch(() => {});
                  const rawTarget = notice.data?.actionUrl || notice.data?.url;
                  const target = typeof rawTarget === "string"
                    ? rawTarget
                    : rawTarget?.url || rawTarget?.path || (notice.data?.orderId ? `/orders/${notice.data.orderId}` : "/messages");
                  window.location.assign(target);
                }} className="block w-full p-3 text-left hover:bg-emerald-50/50">
                  <div className="flex items-start gap-2">
                    <span className="mt-0.5 rounded-lg bg-emerald-50 p-1.5 text-emerald-700"><Bell className="h-4 w-4" /></span>
                    <span className="min-w-0 flex-1">
                      <span className="flex items-start justify-between gap-2">
                        <span className="text-sm font-semibold text-slate-800">{notice.title}</span>
                        {!notice.isRead && <span className="mt-1 h-2 w-2 shrink-0 rounded-full bg-emerald-600" />}
                      </span>
                      <span className="mt-1 block text-xs text-slate-600 line-clamp-2">{notice.message}</span>
                      <span className="mt-1 block text-[11px] text-slate-400">{notice.createdAt ? new Date(notice.createdAt).toLocaleString() : ""}</span>
                    </span>
                  </div>
                </button>
              ))}
            </div>
            <a href="/notifications" className="block border-t px-4 py-3 text-center text-sm font-semibold text-emerald-700 hover:bg-emerald-50">View all notifications</a>
          </section>

          <section className="rounded-2xl border bg-white p-4 shadow-sm">
            <h2 className="flex items-center gap-2 font-semibold text-slate-900"><ClipboardList className="h-5 w-5 text-emerald-700" /> Communication workflow</h2>
            <ol className="mt-3 space-y-3 text-sm text-slate-600">
              <li><b className="text-emerald-700">1.</b> Open the relevant order or support conversation.</li>
              <li><b className="text-emerald-700">2.</b> Read messages and official notifications in time order.</li>
              <li><b className="text-emerald-700">3.</b> Report an issue if an operational step is blocked.</li>
              <li><b className="text-emerald-700">4.</b> Review proposed actions and confirm only when authorized.</li>
            </ol>
          </section>

          <section className="rounded-2xl border bg-emerald-50 p-4">
            <h2 className="flex items-center gap-2 font-semibold text-emerald-900"><Megaphone className="h-5 w-5" /> Official channel</h2>
            <p className="mt-1 text-sm text-emerald-800">Order messages, operational notices and support actions belong inside AgriConnect. Access is controlled by your signed-in role and the underlying transaction.</p>
          </section>
        </aside>
      </div>
    </main>
  );
}
