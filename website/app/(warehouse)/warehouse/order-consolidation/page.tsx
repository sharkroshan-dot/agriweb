"use client";

import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Clock3, PackageCheck, RefreshCw, Warehouse } from "lucide-react";
import toast from "react-hot-toast";
import { api } from "../../../lib/api/client";
import { Card, CardContent, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Badge } from "../../../components/ui/badge";

type ConsolidationTab = "weekly_basket" | "b2b_one_off" | "b2b_recurring";

const tabs: { value: ConsolidationTab; label: string; description: string }[] = [
  { value: "weekly_basket", label: "Customer / Weekly Basket", description: "Normal customer multi-product and weekly basket orders" },
  { value: "b2b_one_off", label: "B2B One-off", description: "Multiple one-off business orders for the same delivery" },
  { value: "b2b_recurring", label: "B2B Recurring", description: "Business orders grouped for the same scheduled cycle" },
];

function displayDate(value: any) {
  if (!value) return "Delivery date not recorded";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleDateString("en-IN");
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

export default function WarehouseOrderConsolidationPage() {
  const queryClient = useQueryClient();
  const [activeTab, setActiveTab] = useState<ConsolidationTab>("weekly_basket");
  const { data, isLoading, isError, refetch, isFetching } = useQuery({
    queryKey: ["warehouse-order-consolidations"],
    queryFn: () => api.get("/warehouse/me/order-consolidations"),
    refetchInterval: 15000,
  });

  const groups: any[] = data?.data?.groups || data?.groups || [];
  const warehouse = data?.data?.warehouse || data?.warehouse || {};
  const filteredGroups = useMemo(
    () => groups.filter((group) => group.orderType === activeTab || (
      activeTab === "weekly_basket" && group.orderType === "customer_multi_product"
    )),
    [groups, activeTab],
  );

  const mutation = useMutation({
    mutationFn: (group: any) => api.post("/warehouse/me/order-consolidations/complete", {
      groupKey: group.groupKey,
      orderType: group.orderType,
    }),
    onSuccess: async (response: any) => {
      toast.success(response?.data?.message || "Order consolidated successfully");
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
  const waitingCount = groups.filter((group) => !group.isReady).length;

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <div className="flex items-center gap-2">
            <Warehouse className="h-6 w-6 text-emerald-600" />
            <h1 className="text-2xl font-bold tracking-tight">Order Consolidation</h1>
          </div>
          <p className="mt-1 text-sm text-muted-foreground">
            Combine multi-warehouse products for the same customer or business delivery before fulfillment.
          </p>
          {warehouse.name && <p className="mt-1 text-xs text-muted-foreground">Current warehouse: {warehouse.name}</p>}
        </div>
        <Button variant="outline" onClick={() => refetch()} disabled={isFetching}>
          <RefreshCw className={"mr-2 h-4 w-4 " + (isFetching ? "animate-spin" : "")} />
          Refresh
        </Button>
      </div>

      <div className="grid gap-3 sm:grid-cols-3">
        <Card><CardContent className="p-4"><p className="text-2xl font-bold">{groups.length}</p><p className="text-xs text-muted-foreground">Multi-warehouse groups</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-2xl font-bold text-emerald-700">{readyCount}</p><p className="text-xs text-muted-foreground">Ready to consolidate</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-2xl font-bold">{waitingCount}</p><p className="text-xs text-muted-foreground">Waiting for products / quality</p></CardContent></Card>
      </div>

      <div className="flex flex-wrap gap-2 border-b pb-3">
        {tabs.map((tab) => {
          const count = groups.filter((group) => group.orderType === tab.value || (
            tab.value === "weekly_basket" && group.orderType === "customer_multi_product"
          )).length;
          return (
            <button
              key={tab.value}
              type="button"
              onClick={() => setActiveTab(tab.value)}
              className={"rounded-lg border px-3 py-2 text-sm font-medium transition-colors " + (
                activeTab === tab.value
                  ? "border-emerald-600 bg-emerald-600 text-white"
                  : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
              )}
            >
              {tab.label} <span className="ml-1 text-xs opacity-80">({count})</span>
            </button>
          );
        })}
      </div>

      <p className="text-sm text-muted-foreground">
        {tabs.find((tab) => tab.value === activeTab)?.description}. Only products from at least two source warehouses are listed.
      </p>

      {isLoading ? (
        <Card><CardContent className="p-8 text-center text-sm text-muted-foreground">Loading consolidation orders…</CardContent></Card>
      ) : isError ? (
        <Card><CardContent className="p-8 text-center">
          <p className="font-medium">Could not load order consolidation.</p>
          <Button variant="outline" className="mt-3" onClick={() => refetch()}>Try again</Button>
        </CardContent></Card>
      ) : filteredGroups.length === 0 ? (
        <Card><CardContent className="p-10 text-center">
          <PackageCheck className="mx-auto h-10 w-10 text-muted-foreground" />
          <p className="mt-3 font-semibold">No consolidation orders</p>
          <p className="mt-1 text-sm text-muted-foreground">Orders appear here when multiple products are allocated to different warehouses and routed to this delivery warehouse.</p>
        </CardContent></Card>
      ) : (
        <div className="space-y-4">
          {filteredGroups.map((group) => (
            <Card key={group.groupKey} className="overflow-hidden">
              <CardHeader className="pb-3">
                <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                  <div>
                    <CardTitle className="text-lg">{group.buyerName || "Customer / Business"}</CardTitle>
                    <p className="mt-1 text-xs text-muted-foreground">
                      {(group.orderNumbers || []).join(", ")} · {displayDate(group.deliveryDate)}
                    </p>
                    <p className="mt-1 text-xs text-muted-foreground">{addressLabel(group.deliveryAddress)}</p>
                  </div>
                  {group.isReady ? (
                    <Badge className="w-fit" variant="success"><CheckCircle2 className="mr-1 h-3 w-3" />Ready to consolidate</Badge>
                  ) : (
                    <Badge className="w-fit" variant="warning"><Clock3 className="mr-1 h-3 w-3" />Waiting for arrival / approval</Badge>
                  )}
                </div>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="grid gap-3 sm:grid-cols-3">
                  <div className="rounded-lg bg-muted/40 p-3">
                    <p className="text-lg font-semibold">{(group.orderIds || []).length}</p>
                    <p className="text-xs text-muted-foreground">Original orders</p>
                  </div>
                  <div className="rounded-lg bg-muted/40 p-3">
                    <p className="text-lg font-semibold">{(group.items || []).length}</p>
                    <p className="text-xs text-muted-foreground">Product lines</p>
                  </div>
                  <div className="rounded-lg bg-muted/40 p-3">
                    <p className="text-lg font-semibold">{group.receivedSourceCount || 0}/{group.sourceWarehouseCount || 0}</p>
                    <p className="text-xs text-muted-foreground">Source warehouses received</p>
                  </div>
                </div>

                <div className="space-y-2">
                  <p className="text-sm font-semibold">Products in this order group</p>
                  {(group.items || []).map((item: any, index: number) => (
                    <div key={String(item.productId || item.orderNumber || item.productName) + "-" + index} className="flex flex-col gap-1 rounded-lg border p-3 sm:flex-row sm:items-center sm:justify-between">
                      <div>
                        <p className="text-sm font-medium">{item.productName || "Product"}</p>
                        {item.orderNumber && <p className="text-xs text-muted-foreground">Order {item.orderNumber}</p>}
                      </div>
                      <div className="text-sm sm:text-right">
                        <p>{Number(item.quantity || 0).toLocaleString("en-IN")} {item.unit || "kg"}</p>
                        <p className="text-xs text-muted-foreground">{item.sourceWarehouseName || "Source warehouse"}</p>
                      </div>
                    </div>
                  ))}
                </div>

                <div className="flex flex-col gap-2 border-t pt-3 sm:flex-row sm:items-center sm:justify-between">
                  <p className="text-xs text-muted-foreground">
                    Consolidation combines these products for one buyer. Original order IDs, product quantities and tracking remain separate.
                  </p>
                  <Button
                    className="shrink-0"
                    disabled={!group.isReady || mutation.isPending}
                    onClick={() => mutation.mutate(group)}
                  >
                    {mutation.isPending ? "Consolidating…" : group.buyerType === "business" ? "Consolidate B2B Orders" : "Consolidate Order"}
                  </Button>
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}
