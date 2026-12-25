"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Sparkles,
  Loader2,
  Plus,
  CalendarDays,
  Truck,
  MapPin,
  Package,
  Eye,
  XCircle,
  ClipboardList,
  Clock3,
  CheckCircle2,
  PackageCheck,
  Search,
  RotateCcw,
  Gift,
  Landmark,
  BriefcaseBusiness,
  CalendarRange,
} from "lucide-react";
import { api } from "../../lib/api/client";
import { Card, CardContent } from "../../components/ui/card";
import { Button } from "../../components/ui/button";
import { Badge } from "../../components/ui/badge";
import { Input } from "../../components/ui/input";
import toast from "react-hot-toast";

type DateRange = "all" | "today" | "7d" | "month";

const requestStatusVariant: Record<string, any> = {
  open: "success",
  offers_received: "warning",
  awarded: "secondary",
  cancelled: "destructive",
};

const orderStatusVariant: Record<string, any> = {
  confirmed: "secondary",
  preparing: "warning",
  picked_up: "warning",
  out_for_delivery: "success",
  delivered: "success",
  cancelled: "destructive",
};

const statusLabels: Record<string, string> = {
  offers_received: "Offers received",
  picked_up: "Picked up",
  out_for_delivery: "Out for delivery",
};

const eventTypeOptions = [
  { value: "all", label: "All Events" },
  { value: "wedding", label: "Wedding" },
  { value: "birthday", label: "Birthday" },
  { value: "function", label: "Function" },
  { value: "festival", label: "Festival" },
  { value: "business", label: "Business / B2B" },
  { value: "institution", label: "Institution" },
  { value: "other", label: "Other" },
];

const statusOptions = [
  { value: "all", label: "All Statuses" },
  { value: "open", label: "Open" },
  { value: "offers_received", label: "Offers received" },
  { value: "awarded", label: "Awarded" },
  { value: "confirmed", label: "Confirmed" },
  { value: "preparing", label: "Preparing" },
  { value: "picked_up", label: "Picked up" },
  { value: "out_for_delivery", label: "Out for delivery" },
  { value: "delivered", label: "Delivered" },
  { value: "cancelled", label: "Cancelled" },
];

function normalized(value: unknown) {
  return String(value ?? "").trim().toLowerCase();
}

function formatStatus(status: unknown) {
  const value = normalized(status);
  return statusLabels[value] || value.replace(/_/g, " ").replace(/^\w/, (letter) => letter.toUpperCase()) || "Unknown";
}

function formatDate(value: unknown) {
  if (!value) return "Date not available";
  const date = new Date(String(value));
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
}

function eventTypeFor(record: any) {
  const category = normalized(record?.buyerCategory);
  const requestType = normalized(record?.requestType);
  const purpose = normalized(record?.purpose);
  if (category === "institution") return "institution";
  if (category === "business" || requestType === "b2b") return "business";
  if (purpose.includes("wedding")) return "wedding";
  if (purpose.includes("birthday")) return "birthday";
  if (purpose.includes("function") || purpose.includes("catering")) return "function";
  if (purpose.includes("festival")) return "festival";
  if (purpose.includes("other")) return "other";
  return "other";
}

function matchesEventType(record: any, selected: string) {
  if (selected === "all") return true;
  const type = eventTypeFor(record);
  return type === selected;
}

function dateValue(record: any) {
  return record?.requestedDeliveryDate || record?.eventDate || record?.createdAt || record?.created_at;
}

function matchesDateRange(record: any, range: DateRange) {
  if (range === "all") return true;
  const raw = dateValue(record);
  if (!raw) return false;
  const date = new Date(String(raw));
  if (Number.isNaN(date.getTime())) return false;
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  if (range === "today") return date >= startOfToday && date < new Date(startOfToday.getTime() + 86400000);
  if (range === "7d") {
    const start = new Date(startOfToday);
    start.setDate(start.getDate() - 6);
    return date >= start && date < new Date(startOfToday.getTime() + 86400000);
  }
  return date.getFullYear() === now.getFullYear() && date.getMonth() === now.getMonth();
}

function recordSearchText(record: any, isOrder = false) {
  const values = [
    record?.requestNumber,
    record?.orderNumber,
    record?.purpose,
    record?.organizationName,
    record?.buyerName,
    record?.farmerInfo?.farmName,
    record?.deliveryCity,
    record?.deliveryAddress?.city,
    ...(record?.items || []).flatMap((item: any) => [item?.name, item?.quantityKg]),
  ];
  if (isOrder) values.push(record?.requestId);
  return values.filter(Boolean).join(" ").toLowerCase();
}

function ItemsSummary({ items }: { items: any[] }) {
  const summary = (items || [])
    .filter((item) => item?.name)
    .map((item) => {
      const quantity = Number(item.quantityKg ?? item.quantity ?? 0);
      const unit = item.unit || "kg";
      return `${item.name} – ${quantity ? Number(quantity.toFixed(2)).toString() : ""} ${unit}`.trim();
    });
  return <p className="text-sm leading-5 text-slate-700">{summary.join(", ") || "Product details not available"}</p>;
}

function StatusPill({ status, variantMap }: { status: string; variantMap: Record<string, any> }) {
  return (
    <Badge variant={variantMap[normalized(status)] || "secondary"} className="whitespace-nowrap px-3 py-1 text-xs font-semibold">
      {formatStatus(status)}
    </Badge>
  );
}

function RequestTypePill({ record }: { record: any }) {
  const type = eventTypeFor(record);
  const label =
    type === "business" ? "Business / B2B" :
    type === "institution" ? "Institutional Bulk" :
    type === "wedding" ? "Wedding" :
    type === "birthday" ? "Birthday" :
    type === "function" ? "Function" :
    type === "festival" ? "Festival" :
    record?.buyerCategory === "individual" ? "Individual Event / Bulk" : "Event Request";
  const icon =
    type === "business" ? BriefcaseBusiness :
    type === "institution" ? Landmark :
    type === "birthday" ? Gift :
    type === "function" ? CalendarRange : CalendarDays;
  const Icon = icon;
  return (
    <Badge variant="outline" className="inline-flex w-fit items-center gap-1 border-emerald-200 bg-emerald-50 text-emerald-800">
      <Icon className="h-3 w-3" /> {label}
    </Badge>
  );
}

function SummaryCard({ icon: Icon, value, label, tone = "emerald" }: { icon: any; value: number; label: string; tone?: "emerald" | "amber" | "blue" | "violet" }) {
  const tones = {
    emerald: "bg-emerald-50 text-emerald-700",
    amber: "bg-amber-50 text-amber-700",
    blue: "bg-blue-50 text-blue-700",
    violet: "bg-violet-50 text-violet-700",
  };
  return (
    <Card className="border-slate-200 shadow-sm">
      <CardContent className="flex items-center gap-3 p-3 sm:p-4">
        <span className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl ${tones[tone]}`}>
          <Icon className="h-5 w-5" />
        </span>
        <div className="min-w-0">
          <p className="text-2xl font-extrabold leading-7 text-slate-900 tabular-nums">{value}</p>
          <p className="text-xs font-medium text-slate-600">{label}</p>
        </div>
      </CardContent>
    </Card>
  );
}

export default function CustomerBulkOrdersPage() {
  const [tab, setTab] = useState<"requests" | "orders">("requests");
  const [eventType, setEventType] = useState("all");
  const [statusFilter, setStatusFilter] = useState("all");
  const [dateRange, setDateRange] = useState<DateRange>("all");
  const [search, setSearch] = useState("");
  const queryClient = useQueryClient();

  const cancelRequestMutation = useMutation({
    mutationFn: (requestId: string) => api.post(`/bulk-orders/requests/${requestId}/cancel`),
    onSuccess: () => {
      toast.success("Bulk/event request cancelled.");
      queryClient.invalidateQueries({ queryKey: ["bulk", "requests"] });
      queryClient.invalidateQueries({ queryKey: ["bulk", "orders"] });
    },
    onError: (err: any) => toast.error(err?.message || "Could not cancel this request"),
  });

  const cancelOrderMutation = useMutation({
    mutationFn: (orderId: string) => api.put(`/bulk-orders/orders/${orderId}/status`, { status: "cancelled" }),
    onSuccess: () => {
      toast.success("Bulk order cancelled.");
      queryClient.invalidateQueries({ queryKey: ["bulk", "orders"] });
      queryClient.invalidateQueries({ queryKey: ["bulk", "requests"] });
    },
    onError: (err: any) => toast.error(err?.message || "Could not cancel this order"),
  });

  const { data: requestsData, isLoading: requestsLoading } = useQuery({
    queryKey: ["bulk", "requests"],
    queryFn: () => api.get("/bulk-orders/requests", { params: { status: "all" } }),
  });

  const { data: ordersData, isLoading: ordersLoading } = useQuery({
    queryKey: ["bulk", "orders"],
    queryFn: () => api.get("/bulk-orders/orders"),
  });

  const allRequests = requestsData?.data?.requests || [];
  const requests = allRequests.filter((request: any) => request.purchaseMode !== "family_weekly");
  const orders = ordersData?.data?.orders || [];

  const requestById = useMemo(
    () => new Map(requests.map((request: any) => [String(request.id), request])),
    [requests],
  );

  const filteredRequests = useMemo(() => requests.filter((request: any) => {
    const matchesSearch = !search.trim() || recordSearchText(request).includes(search.trim().toLowerCase());
    return matchesSearch && matchesEventType(request, eventType) &&
      (statusFilter === "all" || normalized(request.status) === statusFilter) &&
      matchesDateRange(request, dateRange);
  }), [requests, search, eventType, statusFilter, dateRange]);

  const filteredOrders = useMemo(() => orders.filter((order: any) => {
    const parentRequest = requestById.get(String(order.requestId));
    const searchableOrder = {
      ...parentRequest,
      ...order,
      purpose: order.purpose || parentRequest?.purpose,
      buyerCategory: order.buyerCategory || parentRequest?.buyerCategory,
      requestType: order.requestType || parentRequest?.requestType,
      requestNumber: order.requestNumber || parentRequest?.requestNumber,
    };
    const matchesSearch = !search.trim() || recordSearchText(searchableOrder, true).includes(search.trim().toLowerCase());
    return matchesSearch && matchesEventType(searchableOrder, eventType) &&
      (statusFilter === "all" || normalized(order.status) === statusFilter) &&
      matchesDateRange(order, dateRange);
  }), [orders, requestById, search, eventType, statusFilter, dateRange]);

  const pendingRequests = requests.filter((request: any) => ["open", "offers_received"].includes(normalized(request.status))).length;
  const awardedRequests = requests.filter((request: any) => normalized(request.status) === "awarded").length;
  const inFulfillmentOrders = orders.filter((order: any) => ["confirmed", "preparing", "picked_up", "out_for_delivery"].includes(normalized(order.status))).length;
  const deliveredOrders = orders.filter((order: any) => normalized(order.status) === "delivered").length;
  const activeRows = tab === "requests" ? filteredRequests : filteredOrders;
  const activeLoading = tab === "requests" ? requestsLoading : ordersLoading;

  const resetFilters = () => {
    setEventType("all");
    setStatusFilter("all");
    setDateRange("all");
    setSearch("");
  };

  return (
    <div className="mx-auto w-full max-w-[1600px] space-y-5 pb-8">
      <div className="customer-bulk-orders-hero relative overflow-hidden rounded-2xl border border-emerald-100 bg-gradient-to-r from-emerald-50 via-white to-lime-50 p-4 sm:p-5">
        <div className="relative z-10 flex flex-wrap items-center justify-between gap-4">
          <div className="max-w-3xl">
            <div className="customer-bulk-orders-hero-eyebrow mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-emerald-700">
              <Sparkles className="h-4 w-4" /> One-time order workspace
            </div>
            <h1 className="customer-bulk-orders-hero-title text-2xl font-extrabold tracking-tight text-slate-950 sm:text-3xl">Bulk &amp; Event Orders</h1>
            <p className="customer-bulk-orders-hero-description mt-1 text-sm leading-5 text-slate-600">
              Create and manage one-time weddings, birthdays, functions, institutional, business and other special-purpose orders. Recurring weekly baskets are managed separately in Farm Basket Subscriptions.
            </p>
          </div>
          <Button asChild className="bg-emerald-700 hover:bg-emerald-800">
            <Link href="/bulk-orders/create"><Plus className="mr-2 h-4 w-4" />Create Event / Bulk Order</Link>
          </Button>
        </div>
        <div className="customer-bulk-orders-hero-glow pointer-events-none absolute -right-10 -top-16 h-48 w-48 rounded-full bg-emerald-100/60 blur-3xl" />
      </div>

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        <SummaryCard icon={ClipboardList} value={requests.length} label="Total Requests" />
        <SummaryCard icon={Clock3} value={pendingRequests} label="Pending Action" tone="amber" />
        <SummaryCard icon={CheckCircle2} value={awardedRequests} label="Awarded Requests" tone="emerald" />
        <SummaryCard icon={Truck} value={inFulfillmentOrders} label="In Fulfillment" tone="blue" />
        <SummaryCard icon={PackageCheck} value={deliveredOrders} label="Delivered" tone="violet" />
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="inline-flex rounded-xl border border-slate-200 bg-white p-1 shadow-sm" role="tablist" aria-label="Bulk order views">
          <button type="button" role="tab" aria-selected={tab === "requests"} onClick={() => setTab("requests")}
            className={`rounded-lg px-4 py-2 text-sm font-semibold transition ${tab === "requests" ? "bg-emerald-700 text-white shadow-sm" : "text-slate-600 hover:bg-slate-50"}`}>
            My Requests ({requests.length})
          </button>
          <button type="button" role="tab" aria-selected={tab === "orders"} onClick={() => setTab("orders")}
            className={`rounded-lg px-4 py-2 text-sm font-semibold transition ${tab === "orders" ? "bg-emerald-700 text-white shadow-sm" : "text-slate-600 hover:bg-slate-50"}`}>
            My Bulk Orders ({orders.length})
          </button>
        </div>
        <p className="text-xs text-slate-500">Showing {activeRows.length} of {tab === "requests" ? requests.length : orders.length}</p>
      </div>

      <Card className="border-slate-200 shadow-sm">
        <CardContent className="grid gap-3 p-3 sm:grid-cols-2 xl:grid-cols-[minmax(150px,0.9fr)_minmax(150px,0.9fr)_minmax(150px,0.9fr)_minmax(220px,1.4fr)_auto] sm:p-4">
          <div className="space-y-1">
            <label className="text-xs font-semibold text-slate-600">Event Type</label>
            <select value={eventType} onChange={(event) => setEventType(event.target.value)} className="h-10 w-full rounded-lg border border-slate-200 bg-white px-3 text-sm outline-none focus:border-emerald-500 focus:ring-2 focus:ring-emerald-100">
              {eventTypeOptions.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
            </select>
          </div>
          <div className="space-y-1">
            <label className="text-xs font-semibold text-slate-600">Order Status</label>
            <select value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)} className="h-10 w-full rounded-lg border border-slate-200 bg-white px-3 text-sm outline-none focus:border-emerald-500 focus:ring-2 focus:ring-emerald-100">
              {statusOptions.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
            </select>
          </div>
          <div className="space-y-1">
            <label className="text-xs font-semibold text-slate-600">Date Range</label>
            <select value={dateRange} onChange={(event) => setDateRange(event.target.value as DateRange)} className="h-10 w-full rounded-lg border border-slate-200 bg-white px-3 text-sm outline-none focus:border-emerald-500 focus:ring-2 focus:ring-emerald-100">
              <option value="all">All Time</option>
              <option value="today">Today</option>
              <option value="7d">Last 7 Days</option>
              <option value="month">This Month</option>
            </select>
          </div>
          <div className="space-y-1">
            <label className="text-xs font-semibold text-slate-600">Search</label>
            <div className="relative">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
              <Input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search by order ID, event or product..." className="h-10 pl-9" />
            </div>
          </div>
          <div className="flex items-end">
            <Button type="button" variant="outline" onClick={resetFilters} className="h-10 w-full border-emerald-200 text-emerald-800 hover:bg-emerald-50">
              <RotateCcw className="mr-2 h-4 w-4" />Reset
            </Button>
          </div>
        </CardContent>
      </Card>

      {activeLoading ? (
        <div className="flex justify-center py-16"><Loader2 className="h-8 w-8 animate-spin text-emerald-600" /></div>
      ) : activeRows.length === 0 ? (
        <Card className="border-dashed border-slate-300 shadow-none">
          <CardContent className="flex flex-col items-center gap-3 py-12 text-center">
            {tab === "requests" ? <CalendarDays className="h-10 w-10 text-slate-300" /> : <Package className="h-10 w-10 text-slate-300" />}
            <p className="font-semibold text-slate-800">{tab === "requests" ? "No event requests found" : "No bulk orders found"}</p>
            <p className="max-w-md text-sm text-slate-500">
              {search || eventType !== "all" || statusFilter !== "all" || dateRange !== "all"
                ? "Try changing your filters or reset them to see all records."
                : tab === "requests"
                  ? "Create an event or one-time bulk request and eligible farmers can respond."
                  : "Accepted farmer offers and confirmed bulk orders will appear here."}
            </p>
            {search || eventType !== "all" || statusFilter !== "all" || dateRange !== "all" ? (
              <Button variant="outline" onClick={resetFilters}><RotateCcw className="mr-2 h-4 w-4" />Clear filters</Button>
            ) : tab === "requests" ? (
              <Button asChild className="bg-emerald-700 hover:bg-emerald-800"><Link href="/bulk-orders/create"><Plus className="mr-2 h-4 w-4" />Create Event / Bulk Order</Link></Button>
            ) : null}
          </CardContent>
        </Card>
      ) : tab === "requests" ? (
        <div className="space-y-3">
          {filteredRequests.map((r: any) => {
            const canCancel = r.status !== "awarded" && r.status !== "cancelled";
            return (
              <Card key={r.id} className="border-slate-200 shadow-sm transition hover:border-emerald-200 hover:shadow-md">
                <CardContent className="grid gap-3 p-4 lg:grid-cols-[minmax(220px,1.15fr)_minmax(185px,0.9fr)_minmax(190px,1.15fr)_auto_auto] lg:items-center">
                  <div className="flex min-w-0 items-start gap-3">
                    <span className="mt-0.5 flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-emerald-50 text-emerald-700"><CalendarDays className="h-5 w-5" /></span>
                    <div className="min-w-0 space-y-1">
                      <RequestTypePill record={r} />
                      <Link href={`/bulk-orders/${r.id}`} className="block truncate text-sm font-bold text-slate-950 hover:text-emerald-700 hover:underline">{r.requestNumber || "Event request"}</Link>
                      <p className="truncate text-sm font-medium capitalize text-slate-700">{r.organizationName ? `${r.organizationName} · ` : ""}{r.purpose || "Special event"}{r.guestCount ? ` · ${r.guestCount} guests` : ""}</p>
                    </div>
                  </div>

                  <div className="space-y-1 text-xs text-slate-600">
                    <p className="flex items-center gap-2"><CalendarDays className="h-3.5 w-3.5 text-slate-400" />Deliver: {formatDate(r.requestedDeliveryDate || r.eventDate)}</p>
                    {r.requestedDeliveryTime && <p className="flex items-center gap-2"><Clock3 className="h-3.5 w-3.5 text-slate-400" />{r.requestedDeliveryTime}</p>}
                    <p className="flex items-center gap-2"><MapPin className="h-3.5 w-3.5 text-slate-400" />{r.deliveryCity || r.deliveryAddress?.city || "Location not provided"}</p>
                  </div>

                  <div className="min-w-0 space-y-1">
                    <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">Products requested</p>
                    <ItemsSummary items={r.items} />
                    <p className="text-xs text-slate-500">{r.offerCount ?? 0} farmer offer(s)</p>
                  </div>

                  <div className="flex justify-start lg:justify-center"><StatusPill status={r.status} variantMap={requestStatusVariant} /></div>

                  <div className="flex flex-wrap items-center gap-2 lg:justify-end">
                    <Button asChild size="sm" variant="outline" className="border-emerald-200 text-emerald-800 hover:bg-emerald-50">
                      <Link href={`/bulk-orders/${r.id}`}><Eye className="mr-1.5 h-3.5 w-3.5" />View</Link>
                    </Button>
                    <Link href={`/bulk-orders/${r.id}/sourcing`} className="text-xs font-semibold text-emerald-700 hover:underline">Sourcing</Link>
                    <Link href={`/bulk-orders/${r.id}/tracking`} className="text-xs font-semibold text-blue-700 hover:underline">Tracking</Link>
                    {canCancel && (
                      <Button type="button" size="sm" variant="ghost" className="px-2 text-rose-600 hover:bg-rose-50" disabled={cancelRequestMutation.isPending}
                        onClick={() => {
                          if (window.confirm("Cancel this bulk/event request? Pending farmer offers will be declined.")) cancelRequestMutation.mutate(r.id);
                        }}>
                        {cancelRequestMutation.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <XCircle className="h-4 w-4" />}
                        <span className="sr-only">Cancel request</span>
                      </Button>
                    )}
                  </div>
                </CardContent>
              </Card>
            );
          })}
        </div>
      ) : (
        <div className="space-y-3">
          {filteredOrders.map((o: any) => (
            <Card key={o.id} className="border-slate-200 shadow-sm transition hover:border-emerald-200 hover:shadow-md">
              <CardContent className="grid gap-3 p-4 lg:grid-cols-[minmax(220px,1.05fr)_minmax(185px,0.9fr)_minmax(190px,1.15fr)_auto_auto] lg:items-center">
                <div className="flex min-w-0 items-start gap-3">
                  <span className="mt-0.5 flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-blue-50 text-blue-700"><Truck className="h-5 w-5" /></span>
                  <div className="min-w-0 space-y-1">
                    <RequestTypePill record={{
                      ...requestById.get(String(o.requestId)),
                      ...o,
                      purpose: o.purpose || requestById.get(String(o.requestId))?.purpose,
                      buyerCategory: o.buyerCategory || requestById.get(String(o.requestId))?.buyerCategory,
                      requestType: o.requestType || requestById.get(String(o.requestId))?.requestType,
                    }} />
                    <p className="truncate text-sm font-bold text-slate-950">{o.orderNumber || "Bulk order"}</p>
                    <p className="text-sm font-medium text-slate-700">{o.purpose || requestById.get(String(o.requestId))?.purpose || "Bulk purchase"}</p>
                  </div>
                </div>
                <div className="space-y-1 text-xs text-slate-600">
                  <p className="flex items-center gap-2"><CalendarDays className="h-3.5 w-3.5 text-slate-400" />Deliver: {formatDate(o.requestedDeliveryDate)}</p>
                  <p className="flex items-center gap-2"><Clock3 className="h-3.5 w-3.5 text-slate-400" />{o.requestedDeliveryTime || "Time not specified"}</p>
                  <p className="flex items-center gap-2"><MapPin className="h-3.5 w-3.5 text-slate-400" />{o.deliveryAddress?.city || o.deliveryAddress?.district || "Delivery location"}</p>
                </div>
                <div className="min-w-0 space-y-1">
                  <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">Products</p>
                  <ItemsSummary items={o.items} />
                  <p className="text-xs text-slate-500">{o.farmerInfo?.farmName || "Farmer"} · ₹{Number(o.totalAmount || 0).toFixed(2)}</p>
                </div>
                <div className="flex justify-start lg:justify-center"><StatusPill status={o.status} variantMap={orderStatusVariant} /></div>
                <div className="flex flex-wrap items-center gap-2 lg:justify-end">
                  <Button asChild size="sm" variant="outline" className="border-emerald-200 text-emerald-800 hover:bg-emerald-50">
                    <Link href={`/bulk-orders/${o.requestId}`}><Eye className="mr-1.5 h-3.5 w-3.5" />View</Link>
                  </Button>
                  <Link href={`/bulk-orders/${o.requestId}/tracking`} className="text-xs font-semibold text-blue-700 hover:underline">Tracking</Link>
                  {o.status === "confirmed" && (
                    <Button type="button" size="sm" variant="ghost" className="px-2 text-rose-600 hover:bg-rose-50" disabled={cancelOrderMutation.isPending}
                      onClick={() => {
                        if (window.confirm("Cancel this bulk order? This is only allowed before preparation or dispatch starts.")) cancelOrderMutation.mutate(o.id);
                      }}>
                      {cancelOrderMutation.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <XCircle className="h-4 w-4" />}
                      <span className="sr-only">Cancel order</span>
                    </Button>
                  )}
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}
