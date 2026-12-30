"use client";

import { useEffect, useRef, useState } from "react";
import { useSession } from "next-auth/react";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell, CheckCheck, Clock, ExternalLink } from "lucide-react";
import { api } from "../../lib/api/client";
import toast from "react-hot-toast";
import { resolveBackendUrl } from "../../lib/utils";
import { chatConversationUrl, getChatConversationId, getNotificationOrderReference, notificationOrderConversationUrl } from "../../lib/chat-notifications";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "../ui/dialog";
import { Separator } from "../ui/separator";

export const NOTIFICATIONS_QUERY_KEY = ["notifications"];

const typeLabels: Record<string, string> = {
  order: "Order",
  delivery: "Delivery",
  payment: "Payment",
  promotion: "Offer",
  system: "System",
  customer: "Update",
  chat: "Message",
  warehouse: "Warehouse",
  farmer: "Farmer",
  admin: "Admin",
  security: "Security",
};

function timeAgo(iso?: string) {
  if (!iso) return "";
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "";
  const seconds = Math.max(0, Math.floor((Date.now() - then) / 1000));
  if (seconds < 60) return "just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  return `${days}d ago`;
}

function notificationTitle(notification: any) {
  return notification.title || typeLabels[notification.type] || "Notification";
}

function decodeVapidPublicKey(value: string): Uint8Array {
  const padding = "=".repeat((4 - (value.length % 4)) % 4);
  const base64 = (value + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw = window.atob(base64);
  const output = new Uint8Array(raw.length);
  for (let index = 0; index < raw.length; index += 1) output[index] = raw.charCodeAt(index);
  return output;
}

function humanLabel(key: string) {
  const labels: Record<string, string> = {
    orderNumber: "Order Number", createdAt: "Order Date", orderStatus: "Order Status",
    paymentStatus: "Payment Status", paymentMethod: "Payment Method", deliveryType: "Delivery Method",
    totalAmount: "Order Total", discount: "Discount", points: "Points Earned",
    balance: "Available Points", type: "Notification Type", quantity: "Quantity",
    productName: "Product", unit: "Unit", price: "Unit Price", totalPrice: "Item Total",
  };
  return labels[key] || key.replace(/([A-Z])/g, " $1").replace(/[_-]/g, " ").replace(/^./, (letter) => letter.toUpperCase());
}

function humanValue(value: any, key = ""): string {
  if (value === null || value === undefined || value === "") return "Not available";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (key === "createdAt" || /Date$/.test(key)) {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit" });
  }
  if (["orderStatus", "paymentStatus", "paymentMethod", "deliveryType", "type"].includes(key)) {
    const labels: Record<string, string> = {
      picked_up: "Picked Up", ready_for_pickup: "Ready for Pickup", in_transit: "In Transit",
      out_for_delivery: "Out for Delivery", delivered: "Delivered", paid: "Paid",
      pending: "Pending", failed: "Failed", razorpay: "Razorpay", cash: "Cash",
      pickup: "Customer Pickup", delivery: "Home Delivery", loyalty: "Loyalty Rewards",
    };
    return labels[String(value).toLowerCase()] || String(value).replace(/[_-]/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
  }
  if (typeof value === "number" && /amount|price|discount|total/i.test(key)) {
    return `₹${value.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
  }
  return String(value);
}

export function NotificationBell() {
  const [open, setOpen] = useState(false);
  const [selectedNotification, setSelectedNotification] = useState<any | null>(null);
  const [pushBusy, setPushBusy] = useState(false);
  const [pushEnabled, setPushEnabled] = useState(false);
  const [pushMessage, setPushMessage] = useState("");
  const containerRef = useRef<HTMLDivElement>(null);
  const queryClient = useQueryClient();
  const { data: session, status: sessionStatus } = useSession();
  const sessionUser = session?.user as any;
  const isWarehouseUser = sessionStatus === "authenticated" && sessionUser?.role === "warehouse";

  useQuery({
    queryKey: ["warehousePickupNotificationSync", sessionUser?.id || sessionUser?.email || "warehouse"],
    queryFn: () => api.get("/warehouse/me/collections", { params: { status: "all" } }),
    enabled: isWarehouseUser,
    refetchInterval: 60000,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: true,
    retry: false,
  });

  useEffect(() => {
    if (!open) return;
    const handler = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [open]);

  const { data: countData } = useQuery({
    queryKey: [...NOTIFICATIONS_QUERY_KEY, "count"],
    queryFn: () => api.get("/notifications/unread/count"),
    enabled: sessionStatus === "authenticated",
    refetchInterval: 10000,
    refetchIntervalInBackground: true,
    refetchOnWindowFocus: true,
    retry: false,
  });

  const { data: listData, refetch: refetchList } = useQuery({
    queryKey: [...NOTIFICATIONS_QUERY_KEY, "list"],
    queryFn: () => api.get("/notifications/", { params: { limit: 10 } }),
    enabled: sessionStatus === "authenticated",
    refetchInterval: 10000,
    refetchIntervalInBackground: true,
    refetchOnWindowFocus: true,
  });

  const unreadCount = (countData as any)?.data?.count ?? 0;
  const notifications: any[] = (listData as any)?.data?.notifications ?? [];
  const previousUnreadCount = useRef<number | null>(null);

  useEffect(() => {
    if (sessionStatus !== "authenticated" || !("serviceWorker" in navigator)) return;
    let cancelled = false;
    navigator.serviceWorker.getRegistration("/")
      .then((registration) => registration?.pushManager.getSubscription())
      .then((subscription) => {
        if (!cancelled && subscription) setPushEnabled(true);
      })
      .catch(() => undefined);
    return () => { cancelled = true; };
  }, [sessionStatus]);
  const previousNotificationIds = useRef<Set<string>>(new Set());

  useEffect(() => {
    // Wait for the initial list as well as the count; otherwise the first
    // background list response could be mistaken for newly arrived messages.
    if (!countData || !listData) return;
    const currentIds = new Set(notifications.map((item) => String(item.id)));
    if (previousUnreadCount.current === null) {
      previousUnreadCount.current = unreadCount;
      previousNotificationIds.current = currentIds;
      return;
    }
    // Compare notification IDs rather than relying only on the count request:
    // the list and count may finish their polling requests in either order.
    const newest = notifications.find((item) =>
      item?.id && !item.isRead && !previousNotificationIds.current.has(String(item.id))
    );
    if (newest) {
      toast.custom((toastItem) => (
        <button
          type="button"
          onClick={() => {
            toast.dismiss(toastItem.id);
            void openDetail(newest);
          }}
          className="w-[min(360px,calc(100vw-32px))] rounded-2xl border border-emerald-100 bg-white p-4 text-left shadow-2xl"
        >
          <span className="flex items-center gap-2 text-xs font-bold uppercase tracking-wide text-emerald-700">
            <span className="h-2 w-2 animate-pulse rounded-full bg-emerald-500" />
            New AgriConnect notification
          </span>
          <span className="mt-2 block text-sm font-bold text-slate-900">{notificationTitle(newest)}</span>
          <span className="mt-1 block line-clamp-2 text-xs leading-5 text-slate-600">{newest.message}</span>
          <span className="mt-2 block text-xs font-semibold text-emerald-700">Tap to open conversation</span>
        </button>
      ), { duration: 7000, position: "top-right" });
    }
    previousUnreadCount.current = unreadCount;
    previousNotificationIds.current = currentIds;
  }, [countData, unreadCount, notifications]);

  const invalidate = async () => {
    await queryClient.invalidateQueries({ queryKey: NOTIFICATIONS_QUERY_KEY });
  };

  const markRead = async (id: string) => {
    try {
      await api.put(`/notifications/${id}/read`);
      await invalidate();
    } catch {
      // Keep the notification visible if the request fails.
    }
  };

  const markAllRead = async () => {
    try {
      await api.put("/notifications/read-all");
      await invalidate();
    } catch {
      // Keep the current state if the request fails.
    }
  };

  const openDetail = async (notification: any) => {
    const conversationId = getChatConversationId(notification);
    const orderReference = getNotificationOrderReference(notification);
    if (conversationId || orderReference) {
      // All transaction and chat notifications lead to the single source of
      // truth: the matching contextual conversation in AgriConnect Messages.
      setOpen(false);
      if (!notification.isRead) await markRead(notification.id);
      window.location.assign(
        conversationId
          ? chatConversationUrl(conversationId)
          : notificationOrderConversationUrl(orderReference!),
      );
      return;
    }

    try {
      const response = await api.get(`/notifications/detail/${notification.id}`);
      const detail = (response as any)?.data?.notification;
      const item = detail || notification;
      setSelectedNotification({
        ...item,
        actionUrl: item.actionUrl || item.data?.actionUrl || item.data?.url,
        actionLabel: item.actionLabel || (
          item.data?.type === "farmer_fulfillment_pickup_ready"
            ? "Open Farm Collection Queue"
            : undefined
        ),
      });
    } catch {
      setSelectedNotification({
        ...notification,
        actionUrl: notification.actionUrl || notification.data?.actionUrl || notification.data?.url,
        actionLabel: notification.actionLabel || (
          notification.data?.type === "farmer_fulfillment_pickup_ready"
            ? "Open Farm Collection Queue"
            : undefined
        ),
      });
    }

    setOpen(false);

    if (!notification.isRead) {
      await markRead(notification.id);
    }
  };

  const enableBrowserPush = async () => {
    if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
      setPushMessage("This browser does not support web push notifications.");
      return;
    }
    setPushBusy(true);
    setPushMessage("");
    try {
      const permission = Notification.permission === "granted"
        ? "granted"
        : await Notification.requestPermission();
      if (permission !== "granted") {
        setPushMessage("Allow notifications in your browser settings to receive AgriConnect updates.");
        return;
      }
      const keyResponse = await api.get("/notifications/web-push/public-key");
      const publicKey = keyResponse?.data?.publicKey;
      if (!publicKey) throw new Error("Browser push is not configured on the server.");
      const registration = await navigator.serviceWorker.register("/sw.js", { scope: "/" });
      const existing = await registration.pushManager.getSubscription();
      const subscription = existing || await registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: decodeVapidPublicKey(publicKey) as BufferSource,
      });
      await api.post("/notifications/web-push/subscriptions", subscription.toJSON());
      setPushEnabled(true);
      setPushMessage("Mobile and desktop notifications are enabled on this device.");
    } catch (error: any) {
      setPushMessage(error?.message || "Could not enable browser notifications.");
    } finally {
      setPushBusy(false);
    }
  };

  const closeDetail = () => setSelectedNotification(null);

  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next) void refetchList();
  };

  return (
    <>
      <div className="relative" ref={containerRef}>
        <button
          type="button"
          onClick={toggle}
          className="relative flex h-9 w-9 items-center justify-center rounded-full transition hover:bg-slate-100 focus:outline-none focus:ring-2 focus:ring-emerald-500/30"
          title={unreadCount > 0 ? `${unreadCount} unread notifications` : "Notifications"}
          aria-label={unreadCount > 0 ? `${unreadCount} unread notifications` : "Notifications"}
        >
          <Bell className="h-5 w-5 text-slate-600" strokeWidth={2} />
          {unreadCount > 0 && (
            <span className="absolute -right-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-amber-500 px-1 text-[10px] font-bold text-white">
              {unreadCount > 99 ? "99+" : unreadCount}
            </span>
          )}
        </button>

        {open && (
          <div className="absolute right-0 z-[70] mt-2 w-[min(360px,calc(100vw-24px))] overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl">
            <div className="flex items-center justify-between border-b border-slate-100 px-4 py-3">
              <div>
                <p className="text-sm font-bold text-slate-900">Notifications</p>
                <p className="text-xs text-slate-500">
                  {unreadCount ? `${unreadCount} unread` : "All caught up"}
                </p>
              </div>
              {unreadCount > 0 && (
                <button
                  type="button"
                  onClick={() => void markAllRead()}
                  className="flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-xs font-semibold text-emerald-700 hover:bg-emerald-50"
                >
                  <CheckCheck className="h-3.5 w-3.5" />
                  Mark all read
                </button>
              )}
            </div>

            <div className="border-b border-slate-100 px-4 py-2.5">
              <button
                type="button"
                disabled={pushBusy || pushEnabled}
                onClick={() => void enableBrowserPush()}
                className="flex w-full items-center justify-between gap-3 rounded-lg bg-emerald-50 px-3 py-2 text-left text-xs font-semibold text-emerald-800 hover:bg-emerald-100 disabled:opacity-60"
              >
                <span>{pushEnabled ? "Browser notifications enabled" : "Enable mobile & desktop notifications"}</span>
                <span>{pushBusy ? "Enabling…" : pushEnabled ? "Enabled" : "Enable"}</span>
              </button>
              {pushMessage && <p role="status" className="mt-1.5 text-[11px] text-slate-500">{pushMessage}</p>}
            </div>
            <div className="max-h-[420px] overflow-y-auto">
              {notifications.length === 0 ? (
                <div className="px-4 py-10 text-center">
                  <Bell className="mx-auto h-9 w-9 text-slate-300" />
                  <p className="mt-2 text-sm font-medium text-slate-900">No notifications yet</p>
                  <p className="mt-1 text-xs text-slate-500">New account and activity updates will appear here.</p>
                </div>
              ) : (
                notifications.map((notification) => (
                  <button
                    key={notification.id}
                    type="button"
                    onClick={() => void openDetail(notification)}
                    className={`block w-full border-b border-slate-100 px-4 py-3 text-left transition last:border-0 hover:bg-slate-50 ${
                      notification.isRead ? "bg-white" : "bg-amber-50/50"
                    }`}
                  >
                    <div className="flex items-start gap-3">
                      <span className={`mt-1 h-2 w-2 shrink-0 rounded-full ${
                        notification.isRead ? "bg-slate-200" : "bg-emerald-500"
                      }`} />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-start justify-between gap-2">
                          <p className="text-sm font-semibold text-slate-900">{notificationTitle(notification)}</p>
                          <span className="shrink-0 text-[11px] text-slate-400">{timeAgo(notification.createdAt)}</span>
                        </div>
                        <p className="mt-1 line-clamp-2 text-xs leading-5 text-slate-600">{notification.message}</p>
                        {notification.data?.podUrl && (
                          <img
                            src={resolveBackendUrl(notification.data.podUrl)}
                            alt="Proof of delivery"
                            className="mt-2 h-16 w-20 rounded-lg border object-cover"
                          />
                        )}
                        <p className="mt-1.5 text-[11px] font-medium text-emerald-700">
                          {getChatConversationId(notification) || getNotificationOrderReference(notification) ? "Click to open order conversation" : "Click to view details"}
                        </p>
                      </div>
                    </div>
                  </button>
                ))
              )}
            </div>

            <div className="border-t border-slate-100 bg-slate-50 p-2">
              <Link
                href="/messages"
                onClick={() => setOpen(false)}
                className="flex w-full items-center justify-center rounded-xl px-3 py-2 text-xs font-semibold text-emerald-700 hover:bg-emerald-50"
              >
                Open AgriConnect Messages
              </Link>
            </div>
          </div>
        )}
      </div>

      <Dialog open={Boolean(selectedNotification)} onOpenChange={(value) => !value && closeDetail()} wide contentClassName="!max-w-3xl min-h-[min(680px,calc(100vh-2rem))]">
        <DialogContent className="overflow-visible">
          <DialogHeader className="pr-8">
            <DialogTitle>{selectedNotification ? notificationTitle(selectedNotification) : "Notification"}</DialogTitle>
          </DialogHeader>

          {selectedNotification && (
            <div className="space-y-5">
              <div className="flex items-start gap-3 rounded-2xl bg-emerald-50 p-4">
                <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-emerald-600 text-white">
                  <Bell className="h-5 w-5" />
                </div>
                <div className="min-w-0">
                  <p className="text-xs font-semibold uppercase tracking-wide text-emerald-700">
                    {typeLabels[selectedNotification.type] || "Notification"}
                  </p>
                  <h3 className="mt-1 text-lg font-bold leading-6 text-slate-900">
                    {notificationTitle(selectedNotification)}
                  </h3>
                  <p className="mt-1 text-xs text-slate-500">
                    {selectedNotification.createdAt ? new Date(selectedNotification.createdAt).toLocaleString() : "Recently"}
                  </p>
                </div>
              </div>

              <div className="rounded-2xl border border-slate-200 bg-white p-5">
                <h4 className="mb-2 text-sm font-semibold text-slate-900">Message</h4>
                <p className="whitespace-pre-wrap text-sm leading-6 text-slate-700">
                  {selectedNotification.message || "No additional message."}
                </p>
              </div>

              {selectedNotification.data && Object.keys(selectedNotification.data).length > 0 && (() => {
                const data = selectedNotification.data || {};
                const order = data.relatedOrder && typeof data.relatedOrder === "object" ? data.relatedOrder : null;
                const points = data.points ?? data.pointsEarned ?? data.earnedPoints;
                const balance = data.balance ?? data.totalPoints ?? data.availablePoints;
                const items = Array.isArray(order?.items) ? order.items : [];
                const technicalKeys = new Set(["id", "_id", "relatedOrder", "actionUrl", "url", "podUrl", "invitationId", "kind"]);
                const extraEntries = Object.entries(data).filter(([key, value]) =>
                  !technicalKeys.has(key) && !["points", "pointsEarned", "earnedPoints", "balance", "totalPoints", "availablePoints"].includes(key) &&
                  value !== null && value !== undefined && value !== "" && typeof value !== "object"
                );
                const orderFields = order ? [
                  ["orderNumber", order.orderNumber],
                  ["createdAt", order.createdAt],
                  ["orderStatus", order.orderStatus],
                  ["paymentStatus", order.paymentStatus],
                  ["paymentMethod", order.paymentMethod],
                  ["deliveryType", order.deliveryType],
                  ["totalAmount", order.totalAmount],
                  ["discount", order.discount],
                ].filter(([, value]) => value !== null && value !== undefined && value !== "") as [string, any][] : [];
                return <div className="space-y-4">
                  {(points !== undefined || balance !== undefined) && <section className="overflow-hidden rounded-2xl border border-slate-200">
                    <h4 className="flex items-center gap-2 bg-slate-50 px-4 py-3 text-sm font-bold text-slate-900">Reward Summary</h4>
                    <div className="grid grid-cols-2 divide-x divide-slate-200 p-4">
                      {points !== undefined && <div className="text-center"><p className="text-xs text-slate-500">Points Earned</p><p className="mt-1 text-2xl font-bold text-emerald-700">{humanValue(points)}</p></div>}
                      {balance !== undefined && <div className="text-center"><p className="text-xs text-slate-500">Available Points</p><p className="mt-1 text-2xl font-bold text-slate-900">{humanValue(balance)}</p></div>}
                    </div>
                  </section>}
                  {order && <section className="overflow-hidden rounded-2xl border border-slate-200">
                    <h4 className="bg-slate-50 px-4 py-3 text-sm font-bold text-slate-900">Related Order Details</h4>
                    <div className="divide-y divide-slate-100 px-4">
                      {orderFields.map(([key, value]) => <div key={key} className="grid grid-cols-[minmax(110px,0.8fr)_minmax(0,1.2fr)] gap-3 py-3">
                        <span className="text-xs font-medium text-slate-500">{humanLabel(key)}</span>
                        <span className="break-words text-right text-sm font-semibold text-slate-800">{humanValue(value, key)}</span>
                      </div>)}
                    </div>
                    {items.length > 0 && <div className="border-t border-slate-100 p-4">
                      <p className="mb-3 text-xs font-bold uppercase tracking-wide text-slate-500">Items in this order ({items.length})</p>
                      <div className="space-y-2">{items.map((item: any, index: number) => <div key={item.productId || item.id || index} className="flex items-center justify-between gap-3 rounded-xl bg-slate-50 px-3 py-3">
                        <div className="min-w-0"><p className="text-sm font-semibold text-slate-900">{item.productName || "Product"}</p><p className="mt-0.5 text-xs text-slate-500">Quantity: {item.quantity ?? 1} {item.unit || ""}</p></div>
                        <span className="shrink-0 text-sm font-semibold text-slate-800">{humanValue(item.totalPrice ?? item.price ?? 0, "totalPrice")}</span>
                      </div>)}</div>
                    </div>}
                  </section>}
                  {extraEntries.length > 0 && <section className="overflow-hidden rounded-2xl border border-slate-200">
                    <h4 className="bg-slate-50 px-4 py-3 text-sm font-bold text-slate-900">Additional Information</h4>
                    <div className="divide-y divide-slate-100 px-4">
                      {extraEntries.map(([key, value]) => <div key={key} className="grid grid-cols-[minmax(110px,0.8fr)_minmax(0,1.2fr)] gap-3 py-3">
                        <span className="text-xs font-medium text-slate-500">{humanLabel(key)}</span>
                        <span className="break-words text-right text-sm font-semibold text-slate-800">{humanValue(value, key)}</span>
                      </div>)}
                    </div>
                  </section>}
                </div>;
              })()}

              {selectedNotification.data?.podUrl && (
                <div>
                  <h4 className="mb-2 text-sm font-semibold text-slate-900">Proof of Delivery</h4>
                  <img
                    src={resolveBackendUrl(selectedNotification.data.podUrl)}
                    alt="Proof of delivery"
                    className="max-h-72 w-full rounded-2xl border border-slate-200 object-contain bg-slate-50"
                  />
                </div>
              )}

              {selectedNotification.actionUrl && (
                <Link
                  href={selectedNotification.actionUrl}
                  onClick={closeDetail}
                  className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-emerald-600 px-4 py-3 text-sm font-semibold text-white shadow-sm transition hover:bg-emerald-700"
                >
                  {selectedNotification.actionLabel || "Open related page"}
                  <ExternalLink className="h-4 w-4" />
                </Link>
              )}
            </div>
          )}

        </DialogContent>
      </Dialog>
    </>
  );
}
