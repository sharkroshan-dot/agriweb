"use client";

import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Building2,
  CalendarDays,
  CheckCircle2,
  Clock3,
  Filter,
  Layers3,
  MapPin,
  Package,
  RefreshCw,
  Search,
  ShoppingBasket,
  Warehouse,
} from "lucide-react";
import toast from "react-hot-toast";
import { api } from "../../../lib/api/client";
import { Button } from "../../../components/ui/button";

type ConsolidationTab = "weekly_basket" | "b2b_one_off" | "b2b_recurring";

const tabs = [
  {
    value: "weekly_basket" as ConsolidationTab,
    label: "Weekly Basket",
    description: "Customer multi-product and weekly basket orders",
    icon: ShoppingBasket,
  },
  {
    value: "b2b_one_off" as ConsolidationTab,
    label: "B2B One-off",
    description: "Multiple one-off business orders for the same delivery",
    icon: Building2,
  },
  {
    value: "b2b_recurring" as ConsolidationTab,
    label: "B2B Recurring",
    description: "Business orders grouped for the same scheduled cycle",
    icon: CalendarDays,
  },
];

function displayDate(value: any) {
  if (!value) return "Delivery date not recorded";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? String(value)
    : date.toLocaleDateString("en-IN", {
        weekday: "short",
        day: "2-digit",
        month: "short",
        year: "numeric",
      });
}

function addressLabel(value: any) {
  if (!value) return "Delivery address not recorded";
  if (typeof value === "string") return value;
  return [
    value.addressLine1 || value.address_line1 || value.line1 || value.street,
    value.addressLine2 || value.address_line2 || value.line2,
    value.locality || value.town || value.city,
    value.district || value.districtName,
    value.state,
    value.postalCode || value.pincode || value.zipCode,
  ].filter(Boolean).join(", ") || "Delivery address not recorded";
}

function groupTypeLabel(group: any) {
  if (group.orderType === "b2b_one_off") return "B2B One-off";
  if (group.orderType === "b2b_recurring") return "B2B Recurring";
  return group.orderType === "customer_multi_product" ? "Multi-product order" : "Weekly Basket";
}

function itemIsReady(group: any, item: any) {
  if (item.isReceivedApproved === true || item.status === "received_approved") return true;
  if (item.isReceivedApproved === false || item.status === "waiting") return false;
  const source = (group.sourceWarehouses || []).find(
    (row: any) => String(row.id || "") === String(item.sourceWarehouseId || ""),
  );
  return source?.received === true;
}

export default function WarehouseOrderConsolidationPage() {
  const queryClient = useQueryClient();
  const [activeTab, setActiveTab] = useState<ConsolidationTab>("weekly_basket");
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<"all" | "ready" | "waiting">("all");

  const { data, isLoading, isError, refetch, isFetching } = useQuery({
    queryKey: ["warehouse-order-consolidations"],
    queryFn: () => api.get("/warehouse/me/order-consolidations"),
    refetchInterval: 15000,
  });

  const groups: any[] = data?.data?.groups || data?.groups || [];
  const warehouse = data?.data?.warehouse || data?.warehouse || {};

  const tabGroups = useMemo(
    () => groups.filter((group) => group.orderType === activeTab || (
      activeTab === "weekly_basket" && group.orderType === "customer_multi_product"
    )),
    [groups, activeTab],
  );

  const filteredGroups = useMemo(() => {
    const query = search.trim().toLowerCase();
    return tabGroups.filter((group) => {
      if (statusFilter === "ready" && !group.isReady) return false;
      if (statusFilter === "waiting" && group.isReady) return false;
      if (!query) return true;
      const searchable = [
        group.buyerName,
        ...(group.orderNumbers || []),
        ...(group.items || []).map((item: any) => item.productName),
        ...(group.items || []).map((item: any) => item.sourceWarehouseName),
        ...(group.sourceWarehouses || []).map((source: any) => source.name),
        addressLabel(group.deliveryAddress),
      ].filter(Boolean).join(" ").toLowerCase();
      return searchable.includes(query);
    });
  }, [tabGroups, search, statusFilter]);

  const mutation = useMutation({
    mutationFn: (group: any) => api.post("/warehouse/me/order-consolidations/complete", {
      groupKey: group.groupKey,
      orderType: group.orderType,
    }),
    onSuccess: async (response: any) => {
      toast.success(response?.data?.message || response?.message || "Order consolidated successfully");
      await queryClient.invalidateQueries({ queryKey: ["warehouse-order-consolidations"] });
      await queryClient.invalidateQueries({ queryKey: ["unifiedFarmerFulfillmentTransfers"] });
      await queryClient.invalidateQueries({ queryKey: ["unifiedWarehouseOutgoing"] });
      await queryClient.invalidateQueries({ queryKey: ["b2b", "warehouse-fulfillment"] });
    },
    onError: (error: any) => {
      const detail = error?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : detail?.message || error?.message || "Could not consolidate this order");
    },
  });

  const readyCount = groups.filter((group) => group.isReady).length;
  const waitingCount = groups.length - readyCount;
  const tabCounts = {
    weekly_basket: groups.filter((group) => group.orderType === "weekly_basket" || group.orderType === "customer_multi_product").length,
    b2b_one_off: groups.filter((group) => group.orderType === "b2b_one_off").length,
    b2b_recurring: groups.filter((group) => group.orderType === "b2b_recurring").length,
  };

  return (
    <div className="space-y-4 pb-6">
      <header className="flex flex-col gap-3 border-b border-slate-200 pb-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex min-w-0 items-center gap-3">
          <span className="flex h-12 w-12 shrink-0 items-center justify-center rounded-2xl bg-emerald-50 text-emerald-700">
            <Layers3 className="h-7 w-7" />
          </span>
          <div className="min-w-0">
            <h1 className="text-xl font-bold tracking-tight text-slate-950 sm:text-2xl">Order Consolidation</h1>
            <p className="mt-0.5 text-sm text-slate-600">
              Combine multiple products of the same customer order into one consolidated order.
            </p>
            {warehouse.name && (
              <p className="mt-1 flex items-center gap-1 text-xs text-slate-500">
                <Warehouse className="h-3.5 w-3.5" /> Current warehouse: {warehouse.name}
              </p>
            )}
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-3 self-start sm:self-center">
          <div className="flex min-w-[190px] items-center gap-3 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5">
            <span className="flex h-10 w-10 items-center justify-center rounded-full bg-emerald-100 text-emerald-700">
              <ShoppingBasket className="h-5 w-5" />
            </span>
            <div>
              <p className="text-base font-bold leading-5 text-slate-900">{readyCount} Orders</p>
              <p className="text-xs text-slate-600">Ready to Consolidate</p>
            </div>
          </div>
          <Button
            type="button"
            variant="outline"
            size="icon"
            aria-label="Refresh consolidation orders"
            title="Refresh"
            onClick={() => refetch()}
            disabled={isFetching}
            className="h-12 w-12 rounded-xl border-slate-200 bg-white"
          >
            <RefreshCw className={"h-5 w-5 " + (isFetching ? "animate-spin" : "")} />
          </Button>
        </div>
      </header>

      <div className="grid grid-cols-3 overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
        {tabs.map((tab) => {
          const Icon = tab.icon;
          const isActive = activeTab === tab.value;
          const count = tabCounts[tab.value];
          return (
            <button
              key={tab.value}
              type="button"
              onClick={() => setActiveTab(tab.value)}
              className={
                "flex min-h-[58px] items-center justify-center gap-2 border-r border-slate-200 px-2 py-3 text-center text-xs font-semibold transition-colors last:border-r-0 sm:text-sm " +
                (isActive
                  ? "bg-emerald-700 text-white shadow-inner"
                  : "bg-white text-slate-800 hover:bg-emerald-50")
              }
            >
              <Icon className="h-4 w-4 shrink-0 sm:h-5 sm:w-5" />
              <span>{tab.label} <span className={isActive ? "opacity-80" : "text-slate-500"}>({count})</span></span>
            </button>
          );
        })}
      </div>

      <div className="flex flex-col gap-2 sm:flex-row">
        <label className="relative min-w-0 flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
          <input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Search by Customer, Order ID or Product..."
            className="h-11 w-full rounded-xl border border-slate-200 bg-white pl-10 pr-3 text-sm text-slate-900 outline-none transition placeholder:text-slate-400 focus:border-emerald-500 focus:ring-4 focus:ring-emerald-500/10"
          />
        </label>
        <label className="relative flex w-full items-center gap-2 sm:w-[205px]">
          <Filter className="pointer-events-none absolute left-3 h-4 w-4 text-slate-500" />
          <select
            value={statusFilter}
            onChange={(event) => setStatusFilter(event.target.value as "all" | "ready" | "waiting")}
            className="h-11 w-full appearance-none rounded-xl border border-slate-200 bg-white pl-10 pr-3 text-sm font-medium text-slate-800 outline-none focus:border-emerald-500 focus:ring-4 focus:ring-emerald-500/10"
            aria-label="Filter by consolidation status"
          >
            <option value="all">All Status</option>
            <option value="ready">Ready to consolidate</option>
            <option value="waiting">Waiting for products / quality</option>
          </select>
        </label>
      </div>

      <p className="text-xs text-slate-500">
        {tabs.find((tab) => tab.value === activeTab)?.description}. Only groups with products from at least two source warehouses are shown.
        {waitingCount > 0 ? " Consolidation is enabled after every product arrives and passes quality approval." : ""}
      </p>

      {isLoading ? (
        <div className="rounded-xl border border-slate-200 bg-white p-10 text-center text-sm text-slate-500">
          Loading consolidation orders…
        </div>
      ) : isError ? (
        <div className="rounded-xl border border-red-200 bg-white p-8 text-center">
          <p className="font-semibold text-slate-800">Could not load order consolidation.</p>
          <Button variant="outline" className="mt-3" onClick={() => refetch()}>Try again</Button>
        </div>
      ) : filteredGroups.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center">
          <Package className="mx-auto h-10 w-10 text-slate-300" />
          <p className="mt-3 font-semibold text-slate-700">
            {search || statusFilter !== "all" ? "No matching consolidation orders" : "No consolidation orders"}
          </p>
          <p className="mt-1 text-sm text-slate-500">
            {search || statusFilter !== "all"
              ? "Try a different search or status filter."
              : "Orders appear here when multiple products are allocated to different warehouses and routed to this delivery warehouse."}
          </p>
        </div>
      ) : (
        <div className="space-y-3">
          {filteredGroups.map((group) => {
            const readyItems = (group.items || []).filter((item: any) => itemIsReady(group, item)).length;
            const totalItems = (group.items || []).length;
            const Icon = group.buyerType === "business" ? Building2 : ShoppingBasket;
            return (
              <article
                key={group.groupKey}
                className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm transition-shadow hover:shadow-md"
              >
                <div className="grid gap-4 p-3 sm:p-4 lg:grid-cols-[245px_minmax(0,1fr)_220px] lg:items-center lg:gap-4">
                  <div className="flex min-w-0 gap-3">
                    <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-emerald-50 text-emerald-700">
                      <Icon className="h-5 w-5" />
                    </span>
                    <div className="min-w-0 space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <h2 className="text-base font-bold text-slate-950">{group.buyerName || "Customer / Business"}</h2>
                      </div>
                      <span className={
                        "inline-flex rounded-full px-2.5 py-1 text-[11px] font-semibold " +
                        (group.orderType === "b2b_one_off"
                          ? "bg-blue-100 text-blue-800"
                          : group.orderType === "b2b_recurring"
                            ? "bg-orange-100 text-orange-800"
                            : "bg-violet-100 text-violet-800")
                      }>
                        {groupTypeLabel(group)}
                      </span>
                      <p className="text-xs leading-5 text-slate-600">
                        <span className="font-semibold text-slate-800">Order:</span>{" "}
                        {(group.orderNumbers || []).join(", ") || "Order number unavailable"}
                      </p>
                      <p className="flex items-start gap-1.5 text-xs leading-5 text-slate-600">
                        <MapPin className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-500" />
                        <span className="min-w-0 break-words">{addressLabel(group.deliveryAddress)}</span>
                      </p>
                      <p className="flex items-center gap-1.5 text-xs text-slate-600">
                        <CalendarDays className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                        {group.orderType === "b2b_recurring" ? "Cycle: " : "Delivery: "}
                        {displayDate(group.deliveryDate)}
                      </p>
                    </div>
                  </div>

                  <div className="min-w-0 overflow-hidden rounded-xl border border-slate-200">
                    <div className="overflow-x-auto">
                      <table className="w-full min-w-[550px] border-collapse text-left text-xs">
                        <thead className="bg-slate-100 text-slate-700">
                          <tr>
                            <th className="px-3 py-2.5 font-bold">Product</th>
                            <th className="px-3 py-2.5 font-bold">Qty</th>
                            <th className="px-3 py-2.5 font-bold">Source Warehouse</th>
                            <th className="px-3 py-2.5 font-bold">Status</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {(group.items || []).map((item: any, index: number) => {
                            const ready = itemIsReady(group, item);
                            return (
                              <tr key={String(item.productId || item.orderNumber || item.productName) + "-" + index} className="bg-white">
                                <td className="px-3 py-2.5">
                                  <div className="flex items-center gap-2">
                                    <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-emerald-50 text-emerald-700">
                                      <Package className="h-3.5 w-3.5" />
                                    </span>
                                    <span className="font-semibold text-slate-900">{item.productName || "Product"}</span>
                                  </div>
                                </td>
                                <td className="whitespace-nowrap px-3 py-2.5 font-medium text-slate-800">
                                  {Number(item.quantity || 0).toLocaleString("en-IN")} {item.unit || "kg"}
                                </td>
                                <td className="px-3 py-2.5 text-slate-700">{item.sourceWarehouseName || "Source warehouse"}</td>
                                <td className="px-3 py-2.5">
                                  {ready ? (
                                    <span className="inline-flex whitespace-nowrap items-center gap-1 rounded-full bg-emerald-100 px-2 py-1 font-semibold text-emerald-800">
                                      <CheckCircle2 className="h-3.5 w-3.5" /> Received & Approved
                                    </span>
                                  ) : (
                                    <span className="inline-flex whitespace-nowrap items-center gap-1 rounded-full bg-amber-100 px-2 py-1 font-semibold text-amber-800">
                                      <Clock3 className="h-3.5 w-3.5" /> Waiting for arrival / approval
                                    </span>
                                  )}
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  </div>

                  <div className="flex flex-col gap-3 lg:pl-1">
                    <div className={
                      "flex items-center gap-3 rounded-xl px-3 py-3 " +
                      (group.isReady ? "bg-emerald-50 text-emerald-900" : "bg-amber-50 text-amber-900")
                    }>
                      <span className={
                        "flex h-10 w-10 shrink-0 items-center justify-center rounded-full " +
                        (group.isReady ? "bg-emerald-100 text-emerald-700" : "bg-amber-100 text-amber-700")
                      }>
                        <Layers3 className="h-5 w-5" />
                      </span>
                      <div className="min-w-0">
                        <p className="text-sm font-bold leading-5">
                          {group.isReady ? "All products received" : "Waiting for products"}
                        </p>
                        <p className="text-xs">
                          {readyItems} / {totalItems} products ready
                        </p>
                      </div>
                    </div>
                    <Button
                      type="button"
                      className="h-11 w-full rounded-xl bg-emerald-700 font-semibold text-white hover:bg-emerald-800"
                      disabled={!group.isReady || mutation.isPending}
                      onClick={() => mutation.mutate(group)}
                    >
                      <Layers3 className="mr-2 h-4 w-4" />
                      {mutation.isPending ? "Consolidating…" : "Consolidate Order"}
                    </Button>
                    {!group.isReady ? (
                      <p className="text-center text-[11px] text-slate-500">
                        {group.receivedSourceCount || 0} of {group.sourceWarehouseCount || 0} source warehouses received
                      </p>
                    ) : null}
                  </div>
                </div>
                <div className="border-t border-slate-100 px-4 py-2 text-[11px] text-slate-500">
                  Original order IDs, product quantities and tracking remain separate after consolidation.
                </div>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
