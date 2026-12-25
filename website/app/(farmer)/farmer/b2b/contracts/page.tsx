"use client";

import { useMemo, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  FileSignature,
  Loader2,
  CheckCircle2,
  Clock,
  XCircle,
  CalendarRange,
  IndianRupee,
  Users,
  Check,
  PackageCheck,
  AlertTriangle,
  RefreshCw,
  ClipboardCheck,
  Search,
} from "lucide-react";
import { api } from "../../../../lib/api/client";
import { formatPrice } from "../../../../lib/utils";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../../components/ui/card";
import { Button } from "../../../../components/ui/button";
import { Input } from "../../../../components/ui/input";
import { Badge } from "../../../../components/ui/badge";
import toast from "react-hot-toast";

interface Contract {
  id: string;
  contractNumber: string;
  businessName: string;
  cropName: string;
  quantityPerMonthKg?: number;
  quantityPerDeliveryKg?: number;
  pricePerKg: number;
  durationMonths: number;
  frequency?: string;
  recurrenceInterval?: number;
  startDate: string;
  endDate?: string;
  nextDeliveryAt?: string;
  pendingRescheduledDeliveryDate?: string;
  pendingFarmerDeliveryDate?: string;
  deliveryHistory?: Array<{
    scheduledDate: string;
    requestedQuantityKg?: number;
    approvedQuantityKg?: number;
    availableQuantityKg?: number;
    packedQuantityKg?: number;
    status?: string;
    resolution?: string;
    replacementQuantityKg?: number;
    originalOrderCancelledId?: string;
    isRescheduledOccurrence?: boolean;
    fulfillmentOrderId?: string;
    fulfillmentOrderNumber?: string;
    fulfillmentStatus?: string;
  }>;
  status: "active" | "pending" | "paused" | "completed" | "cancelled";
  latestDeliveryStatus?: string;
  farmerPrepareBy?: string;
  pickupDate?: string;
  pickupDeadline?: string;
  plannedPickupAt?: string;
  pickupWindowStart?: string;
  pickupWindowEnd?: string;
}

export default function FarmerB2bContractsPage() {
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState<string | null>(null);
  const [availableQty, setAvailableQty] = useState<Record<string, string>>({});
  const [packedQty, setPackedQty] = useState<Record<string, string>>({});
  const [stockNotes, setStockNotes] = useState<Record<string, string>>({});
  const [orderPackedQty, setOrderPackedQty] = useState<Record<string, string>>({});
  // This map stores whether each contract is expanded (not collapsed).
  // Active contracts default open; historical contracts default closed.
  const [expandedContracts, setExpandedContracts] = useState<Record<string, boolean>>({});
  const [contractTab, setContractTab] = useState<"all" | "active" | "attention" | "completed">("all");
  const [contractSearch, setContractSearch] = useState("");

  const { data: contractsData, isLoading, isError: contractsError } = useQuery({
    queryKey: ["farmerContracts"],
    queryFn: () => api.get("/b2b/contracts/me"),
    retry: 1,
  });

  const apiContracts = useMemo(() => {
    const list = contractsData?.data?.contracts || contractsData?.data || [];
    return Array.isArray(list) ? list : [];
  }, [contractsData]);

  const ordersQuery = useQuery({
    queryKey: ["farmerB2bPreparationOrders"],
    queryFn: () => api.get("/b2b/orders"),
    refetchInterval: 30000,
    retry: 1,
  });

  const orderPreparationMutation = useMutation({
    mutationFn: ({ id, status, packedQuantityKg, qualityCheck, qualityNotes }: {
      id: string;
      status: string;
      packedQuantityKg?: number;
      qualityCheck?: string;
      qualityNotes?: string;
    }) => api.put(`/b2b/orders/${encodeURIComponent(id)}/status`, {
      status,
      packedQuantityKg,
      qualityCheck,
      qualityNotes,
    }),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["farmerB2bPreparationOrders"] }),
        queryClient.invalidateQueries({ queryKey: ["b2b", "orders"] }),
        queryClient.invalidateQueries({ queryKey: ["farmerContracts"] }),
      ]);
      toast.success("B2B order preparation updated.");
    },
    onError: (err: any) => toast.error(err?.message || "Could not update B2B order preparation"),
  });

  const oneTimeOrders = useMemo(() => {
    const root = ordersQuery.data?.data ?? ordersQuery.data;
    const payload = root?.data?.orders ?? root?.orders ?? [];
    return (Array.isArray(payload) ? payload : [])
      .map((order: any) => ({ ...order, id: String(order.id || order._id || "") }))
      // Regular recurring occurrences are managed in the contract section below.
      // Include separately assigned replacement supplies because they are their
      // own B2B orders even though they reference a recurring contract.
      .filter((order: any) =>
        order.id
        && (!order.contractId || order.isReplacementSupply === true)
        && ["confirmed", "preparing", "quality_check"].includes(String(order.status || "").toLowerCase())
      )
      .sort((a: any, b: any) =>
        new Date(a.deliveryDeadline || a.requiredDate || a.scheduledDeliveryDate || a.createdAt || 0).getTime()
        - new Date(b.deliveryDeadline || b.requiredDate || b.scheduledDeliveryDate || b.createdAt || 0).getTime()
      );
  }, [ordersQuery.data]);

  const confirmMutation = useMutation({
    mutationFn: ({ id, status }: { id: string; status: string }) => api.put(`/b2b/contracts/${id}/status`, { status }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["farmerContracts"] });
      setConfirming(null);
      toast.success("Contract updated!");
    },
    onError: (err: any) => toast.error(err?.message || "Failed to update contract"),
  });

  const stockMutation = useMutation({
    mutationFn: ({ id, quantity, packed, ready, notes, scheduledDate }: { id: string; quantity: number; packed: number; ready: boolean; notes?: string; scheduledDate: string }) =>
      api.post(`/b2b/contracts/${id}/delivery-confirmation`, { availableQuantityKg: quantity, packedQuantityKg: packed, readyForPickup: ready, notes, scheduledDate }),
    onSuccess: async (res: any) => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["farmerContracts"] }),
        queryClient.invalidateQueries({ queryKey: ["farmerB2bPreparationOrders"] }),
      ]);
      const status = res?.data?.data?.status || res?.data?.status;
      toast.success(status === "shortage" ? "Shortage reported. The business must choose a solution." : "Stock confirmed for the next delivery.");
    },
    onError: (err: any) => toast.error(err?.message || "Could not confirm delivery stock"),
  });

  const contracts: Contract[] = apiContracts.map((c: any) => ({ ...c, id: c._id || c.id }));
  const visibleContracts = contracts.filter((contract) => {
    const matchesTab =
      contractTab === "all"
      || (contractTab === "active" && contract.status === "active")
      || (contractTab === "completed" && contract.status === "completed")
      || (contractTab === "attention" && (
        ["pending", "paused"].includes(contract.status)
        || contract.latestDeliveryStatus === "shortage"
      ));
    const term = contractSearch.trim().toLowerCase();
    const matchesSearch = !term || [
      contract.contractNumber, contract.cropName, contract.businessName, contract.status,
    ].some((value) => String(value || "").toLowerCase().includes(term));
    return matchesTab && matchesSearch;
  });
  const attentionCount = contracts.filter((contract) =>
    ["pending", "paused"].includes(contract.status) || contract.latestDeliveryStatus === "shortage"
  ).length;
  const completedCount = contracts.filter((contract) => contract.status === "completed").length;

  const targetScheduleDate = (c: Contract) => {
    const regularDate = c.nextDeliveryAt ? String(c.nextDeliveryAt).slice(0, 10) : "";
    const rescheduledDate = c.pendingFarmerDeliveryDate || c.pendingRescheduledDeliveryDate || "";
    // A rescheduled occurrence must not hide an earlier regular occurrence
    // in a recurring daily/weekly contract. Confirm the earliest actionable
    // date first, then the next occurrence becomes the target after refresh.
    if (regularDate && rescheduledDate) return regularDate <= rescheduledDate ? regularDate : rescheduledDate;
    return rescheduledDate || regularDate;
  };
  const confirmationForTargetDate = (c: Contract) =>
    c.deliveryHistory?.find((delivery) => delivery.scheduledDate === targetScheduleDate(c));
  const latestFullReplacement = (c: Contract) =>
    c.deliveryHistory?.find((delivery) => String(delivery.resolution || "").toLowerCase() === "replacement_supplier_full");
  const requiredQuantity = (c: Contract) => {
    const confirmation = confirmationForTargetDate(c);
    const resolution = String(confirmation?.resolution || "").toLowerCase();
    const status = String(confirmation?.status || "").toLowerCase();
    const approvedQuantity = Number(confirmation?.approvedQuantityKg || 0);
    // The business API persists resolution="partial" with status
    // "partial_approved". Keep the approved amount as the pickup target for
    // both legacy and current status shapes.
    const isBusinessApprovedPartial =
      approvedQuantity > 0
      && (
        ["partial", "replacement_supplier"].includes(resolution)
        || ["partial_approved", "replacement_assigned"].includes(status)
      );
    if (isBusinessApprovedPartial) return approvedQuantity;
    return Number(confirmation?.requestedQuantityKg ?? c.quantityPerDeliveryKg ?? c.quantityPerMonthKg ?? 0);
  };
  const plannedPickupDeadline = (c: Contract) => {
    const explicit = c.pickupDeadline || c.plannedPickupAt || c.pickupDate;
    if (explicit) return new Date(explicit);
    const scheduleDate = targetScheduleDate(c);
    if (!scheduleDate) return null;
    const deadline = new Date(scheduleDate + "T00:00:00");
    if (Number.isNaN(deadline.getTime())) return null;
    deadline.setDate(deadline.getDate() - 1);
    deadline.setHours(18, 0, 0, 0);
    return deadline;
  };
  const validateStock = (c: Contract, ready: boolean) => {
    const scheduledDate = targetScheduleDate(c);
    if (!scheduledDate) {
      toast.error("No scheduled delivery date is available for this contract.");
      return;
    }
    const targetQuantity = requiredQuantity(c);
    const availableRaw = availableQty[c.id] ?? "";
    const packedRaw = packedQty[c.id] ?? "";
    if (availableRaw.trim() === "" || packedRaw.trim() === "") {
      toast.error(`Enter available and packed quantity for ${c.cropName}.`);
      return;
    }
    const available = Number(availableRaw);
    const packed = Number(packedRaw);
    if (!Number.isFinite(available) || !Number.isFinite(packed) || available < 0 || packed < 0) {
      toast.error("Quantities must be valid non-negative numbers.");
      return;
    }
    if (packed > available) {
      toast.error("Packed quantity cannot exceed available quantity.");
      return;
    }
    if (ready && packed < targetQuantity) {
      toast.error(`Cannot mark ready: pack the approved required ${targetQuantity} kg or report the shortage.`);
      return;
    }
    if (ready && available < targetQuantity) {
      toast.error(`Available stock must cover the approved ${targetQuantity} kg before marking ready.`);
      return;
    }
    if (ready && packed <= 0) {
      toast.error("Packed quantity must be greater than zero to mark ready.");
      return;
    }
    if (!ready && available >= targetQuantity && packed >= targetQuantity) {
      toast.error("The approved quantity is available and packed. Use Ready for pickup instead.");
      return;
    }
    if (!ready && !stockNotes[c.id]?.trim()) {
      toast.error("Add a note explaining the shortage so the business can decide how to proceed.");
      return;
    }
    stockMutation.mutate({ id: c.id, quantity: available, packed, ready, notes: stockNotes[c.id], scheduledDate });
  };
  const activeContracts = contracts.filter((c) => c.status === "active");
  const activeCount = activeContracts.length;
  const monthlyKg = activeContracts.reduce((s, c) => s + Number(c.quantityPerMonthKg ?? c.quantityPerDeliveryKg ?? 0), 0);
  const monthlyValue = activeContracts.reduce((s, c) => s + Number(c.quantityPerMonthKg ?? c.quantityPerDeliveryKg ?? 0) * Number(c.pricePerKg ?? 0), 0);
  const todayKey = new Date().toLocaleDateString("en-CA");
  const ordersDueToday = activeContracts.filter((c) => c.nextDeliveryAt && String(c.nextDeliveryAt).slice(0, 10) === todayKey).length;
  const inDeliveryCount = activeContracts.filter((c) =>
    (c.deliveryHistory || []).some((item) => ["in_transit", "dispatched", "out_for_delivery", "delivery_in_transit"].includes(String(item.fulfillmentStatus || item.status || "").toLowerCase()))
  ).length;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="mb-1 text-sm font-medium text-emerald-700">Farmer Workspace / B2B</p>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">B2B Supply Contracts</h1>
          <p className="mt-1 max-w-3xl text-sm text-slate-600">Accept agreements, prepare scheduled deliveries, and respond to business-approved shortage resolutions.</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" onClick={async () => {
            await Promise.all([queryClient.invalidateQueries({ queryKey: ["farmerContracts"] }), queryClient.invalidateQueries({ queryKey: ["farmerB2bPreparationOrders"] })]);
            toast.success("Supply workspace refreshed.");
          }}><RefreshCw className="mr-2 h-4 w-4" />Refresh</Button>
          <a href="#preparation" className="inline-flex items-center rounded-md border border-emerald-300 px-3 py-2 text-sm font-semibold text-emerald-800 hover:bg-emerald-50">Order preparation</a>
        </div>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        <Card className="border-emerald-100 bg-emerald-50/70"><CardContent className="p-4"><p className="text-sm font-medium text-slate-600">Active Contracts</p><p className="mt-1 text-2xl font-bold text-emerald-700">{activeCount}</p></CardContent></Card>
        <Card className="border-blue-100 bg-blue-50/70"><CardContent className="p-4"><p className="text-sm font-medium text-slate-600">Orders Due Today</p><p className="mt-1 text-2xl font-bold text-blue-700">{ordersDueToday}</p></CardContent></Card>
        <Card className="border-emerald-100 bg-emerald-50/70"><CardContent className="p-4"><p className="text-sm font-medium text-slate-600">In Delivery</p><p className="mt-1 text-2xl font-bold text-emerald-700">{inDeliveryCount}</p></CardContent></Card>
        <Card className="border-amber-200 bg-amber-50/70"><CardContent className="p-4"><p className="text-sm font-medium text-slate-600">Needs Attention</p><p className="mt-1 text-2xl font-bold text-amber-700">{attentionCount}</p></CardContent></Card>
        <Card className="border-emerald-100 bg-emerald-50/70"><CardContent className="p-4"><p className="text-sm font-medium text-slate-600">Committed (Month)</p><p className="mt-1 text-2xl font-bold text-emerald-700">{monthlyKg} kg</p><p className="mt-1 text-xs text-slate-500">Estimated income: {formatPrice(monthlyValue)}</p></CardContent></Card>
      </div>

      <section id="preparation" className="scroll-mt-24 space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-2">
          <div>
            <h2 className="text-lg font-semibold">Order preparation &amp; quality check</h2>
            <p className="text-sm text-slate-500">Prepare one-time B2B orders and separately assigned replacement orders. Recurring contract deliveries are managed in the contract section below.</p>
          </div>
          <Badge variant="outline">{ordersQuery.isLoading ? "Loading orders…" : `${oneTimeOrders.length} need action`}</Badge>
        </div>

        {ordersQuery.isLoading ? (
          <Card><CardContent className="p-4 text-sm text-slate-500"><Loader2 className="mr-2 inline h-4 w-4 animate-spin" />Loading B2B orders needing preparation…</CardContent></Card>
        ) : ordersQuery.isError ? (
          <Card><CardContent className="p-4 text-sm text-red-700">Could not load B2B orders. Use Refresh all or check the B2B orders API.</CardContent></Card>
        ) : oneTimeOrders.length === 0 ? (
          <Card><CardContent className="p-5 text-sm text-slate-500">No one-time or replacement B2B orders currently need preparation.</CardContent></Card>
        ) : (
          <div className="space-y-3">
            {oneTimeOrders.map((order: any) => {
              const packed = orderPackedQty[order.id] ?? String(order.packedQuantityKg ?? "");
              const required = Number(order.quantityKg || 0);
              const isReplacement = order.isReplacementSupply === true;
              return (
                <Card key={order.id}>
                  <CardContent className="space-y-3 p-4">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div>
                        <div className="flex flex-wrap items-center gap-2">
                          <h3 className="font-semibold">{order.orderNumber || `B2B-${order.id.slice(-6)}`} · {order.productName || "Produce"}</h3>
                          {isReplacement && <Badge variant="outline">Replacement supply</Badge>}
                        </div>
                        <p className="text-sm text-slate-600">Required: {required} kg · Business: {order.businessInfo?.businessName || order.businessName || "Business buyer"}</p>
                        <p className="text-sm text-slate-600">Delivery: {order.deliveryDeadline || order.requiredDate || order.scheduledDeliveryDate ? new Date(order.deliveryDeadline || order.requiredDate || order.scheduledDeliveryDate).toLocaleString("en-IN") : "Not scheduled"} · Prepare by: {order.farmerPrepareBy ? new Date(order.farmerPrepareBy).toLocaleString("en-IN") : "Not scheduled"}</p>
                      </div>
                      <Badge variant="outline">{String(order.status).replace(/_/g, " ")}</Badge>
                    </div>

                    {order.status === "confirmed" ? (
                      <Button disabled={orderPreparationMutation.isPending} onClick={() => orderPreparationMutation.mutate({ id: order.id, status: "preparing" })}>
                        <ClipboardCheck className="mr-2 h-4 w-4" />Start preparation
                      </Button>
                    ) : order.status === "preparing" ? (
                      <div className="space-y-2">
                        <div className="flex flex-wrap items-end gap-3">
                          <div className="min-w-[220px] flex-1 space-y-1">
                            <label className="text-sm font-medium">Actual packed quantity (kg)</label>
                            <Input type="number" min="0" max={required} step="0.1" value={packed} onChange={(e) => setOrderPackedQty((old) => ({ ...old, [order.id]: e.target.value }))} placeholder={`Required: ${required} kg`} />
                          </div>
                          <Button
                            disabled={orderPreparationMutation.isPending || !packed.trim() || !Number.isFinite(Number(packed)) || Number(packed) <= 0 || Number(packed) !== required}
                            onClick={() => {
                              if (Number(packed) < required) {
                                toast.error("This order has a shortage. Report it to the business before sending it for quality check.");
                                return;
                              }
                              if (Number(packed) > required) {
                                toast.error(`Packed quantity cannot exceed the order quantity (${required} kg).`);
                                return;
                              }
                              orderPreparationMutation.mutate({ id: order.id, status: "quality_check", packedQuantityKg: Number(packed) });
                            }}
                          >
                            Save packed quantity &amp; submit for quality check
                          </Button>
                        </div>
                        <p className="text-xs text-slate-500">A short quantity cannot be marked as a full supply. Contact the business to resolve the shortage before dispatch.</p>
                      </div>
                    ) : (
                      <div className="space-y-3 rounded-lg border bg-slate-50 p-3">
                        <p className="text-sm text-slate-700">Packed: {Number(order.packedQuantityKg || 0)} kg · Required: {required} kg. Complete the farmer quality check before the warehouse pickup queue can process it.</p>
                        <div className="flex flex-wrap gap-2">
                          <Button disabled={orderPreparationMutation.isPending || Number(order.packedQuantityKg || 0) < required} onClick={() => orderPreparationMutation.mutate({ id: order.id, status: "quality_check", qualityCheck: "passed", qualityNotes: "Farmer quality check passed" })}>
                            <CheckCircle2 className="mr-2 h-4 w-4" />Pass quality check
                          </Button>
                          <Button variant="outline" disabled={orderPreparationMutation.isPending} onClick={() => orderPreparationMutation.mutate({ id: order.id, status: "quality_check", qualityCheck: "failed", qualityNotes: "Farmer quality check failed; reinspection required" })}>
                            <AlertTriangle className="mr-2 h-4 w-4" />Mark quality failed
                          </Button>
                          {order.qualityCheck === "passed" && (
                            <Button disabled={orderPreparationMutation.isPending} onClick={() => orderPreparationMutation.mutate({ id: order.id, status: "ready_for_pickup" })}>
                              <PackageCheck className="mr-2 h-4 w-4" />Confirm ready for farm pickup
                            </Button>
                          )}
                        </div>
                        {order.qualityCheck === "failed" && <p className="text-sm text-amber-800">Quality failed. Resolve the issue and pass inspection before confirming pickup readiness.</p>}
                      </div>
                    )}
                  </CardContent>
                </Card>
              );
            })}
          </div>
        )}
      </section>

      <section id="contracts-list" className="scroll-mt-24 space-y-3">
        <div>
          <h2 className="text-lg font-semibold">Recurring supply contracts</h2>
          <p className="text-sm text-slate-500">Each contract expands into a readable summary, delivery schedule, stock actions and generated orders.</p>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-3 shadow-sm sm:p-4">
          <div className="flex flex-col gap-3 xl:flex-row xl:items-center xl:justify-between">
            <div className="grid grid-cols-2 gap-2 sm:flex sm:flex-wrap" role="tablist" aria-label="Filter recurring supply contracts">
              {([
                { key: "all", label: "All Contracts", count: contracts.length },
                { key: "active", label: "Active", count: activeCount },
                { key: "attention", label: "Needs Attention", count: attentionCount },
                { key: "completed", label: "Completed", count: completedCount },
              ] as const).map(({ key, label, count }) => {
                const selected = contractTab === key;
                return (
                  <button
                    key={key}
                    type="button"
                    role="tab"
                    aria-selected={selected}
                    onClick={() => setContractTab(key)}
                    className={`inline-flex min-h-10 items-center justify-center gap-2 rounded-lg border px-3 py-2 text-sm font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500 focus-visible:ring-offset-2 ${selected ? "border-emerald-600 bg-emerald-50 text-emerald-800 shadow-sm" : "border-slate-200 bg-white text-slate-600 hover:border-emerald-300 hover:bg-emerald-50/50 hover:text-slate-900"}`}
                  >
                    <span>{label}</span>
                    <span className={`inline-flex min-w-6 items-center justify-center rounded-full px-1.5 py-0.5 text-xs tabular-nums ${selected ? "bg-emerald-700 text-white" : "bg-slate-100 text-slate-700"}`}>{count}</span>
                  </button>
                );
              })}
            </div>
            <div className="w-full xl:max-w-sm">
              <div className="relative">
                <Search
                  aria-hidden="true"
                  className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400"
                />
                <input
                  value={contractSearch}
                  onChange={(event) => setContractSearch(event.target.value)}
                  placeholder="Search contract ID or product..."
                  aria-label="Search recurring supply contracts"
                  className="w-full rounded-lg border border-slate-300 bg-white py-2.5 pl-9 pr-3 text-sm outline-none transition focus:border-emerald-500 focus:ring-2 focus:ring-emerald-100"
                />
              </div>
            </div>
          </div>
          <p className="mt-3 text-xs text-slate-500">
            Showing {visibleContracts.length} of {contracts.length} contracts
            {contractTab !== "all" ? ` · ${contractTab === "attention" ? "Needs Attention" : contractTab.charAt(0).toUpperCase() + contractTab.slice(1)} filter` : ""}
            {contractSearch.trim() ? " · Search applied" : ""}
          </p>
        </div>
      {contractsError ? (
        <Card><CardContent className="p-5 text-sm text-red-700">Could not load supply contracts. Use Refresh all or try again.</CardContent></Card>
      ) : isLoading ? (
        <div className="flex justify-center py-16">
          <Loader2 className="h-8 w-8 animate-spin text-primary" />
        </div>
      ) : contracts.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center py-16 text-center">
            <FileSignature className="h-10 w-10 text-gray-300" />
            <p className="mt-3 text-sm text-slate-500">No contracts yet. Businesses will send you supply agreements to confirm.</p>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-3">
          {visibleContracts.length === 0 ? (
            <Card><CardContent className="p-6 text-center text-sm text-slate-600">No contracts match this tab or search. Change the status tab or clear your search.</CardContent></Card>
          ) : visibleContracts.map((c) => {
            const targetQuantity = requiredQuantity(c);
            const availableRaw = availableQty[c.id] ?? "";
            const packedRaw = packedQty[c.id] ?? "";
            const available = Number(availableRaw);
            const packed = Number(packedRaw);
            const hasEnteredQuantities = availableRaw.trim() !== "" && packedRaw.trim() !== "";
            const validQuantities =
              hasEnteredQuantities
              && Number.isFinite(available)
              && Number.isFinite(packed)
              && available >= 0
              && packed >= 0
              && packed <= available
              && targetQuantity > 0;
            const isShortOnRequiredQuantity =
              validQuantities && (available < targetQuantity || packed < targetQuantity);
            const isReadyForPickup =
              validQuantities
              && available >= targetQuantity
              && packed >= targetQuantity
              && packed > 0;
            const confirmation = confirmationForTargetDate(c);
            const hasApprovedPartial =
              Number(confirmation?.approvedQuantityKg || 0) > 0
              && (
                ["partial", "replacement_supplier"].includes(String(confirmation?.resolution || "").toLowerCase())
                || ["partial_approved", "replacement_assigned"].includes(String(confirmation?.status || "").toLowerCase())
              );
            const isFullyReassigned = String(confirmation?.resolution || "").toLowerCase() === "replacement_supplier_full";
            const isExpanded = expandedContracts[c.id] ?? c.status === "active";
            const contractQuantity = Number(c.quantityPerDeliveryKg ?? c.quantityPerMonthKg ?? 0);
            return (
              <Card key={c.id} className="overflow-hidden border-emerald-200 shadow-sm">
                <CardContent className="space-y-4 p-4 sm:p-5">
                  <div className="flex flex-wrap items-center justify-between gap-4">
                    <div className="flex min-w-0 items-center gap-3">
                      <div className="flex h-14 w-14 shrink-0 items-center justify-center rounded-xl border border-emerald-100 bg-emerald-50 text-emerald-700">
                        <FileSignature className="h-7 w-7" />
                      </div>
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <p className="font-mono text-base font-bold">{c.contractNumber}</p>
                          <Badge variant="outline">{c.cropName}</Badge>
                          {c.status === "active" && <Badge variant="success"><CheckCircle2 className="mr-1 h-3 w-3" />Active</Badge>}
                          {c.status === "pending" && <Badge variant="warning"><Clock className="mr-1 h-3 w-3" />Needs your confirmation</Badge>}
                          {c.status === "paused" && <Badge variant="warning">Paused</Badge>}
                          {c.status === "completed" && <Badge variant="secondary">Completed</Badge>}
                          {c.status === "cancelled" && <Badge variant="destructive">Cancelled</Badge>}
                        </div>
                        <p className="mt-1 text-sm text-slate-600">{c.businessName}</p>
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-sm">
                      <span className="flex items-center gap-1.5 font-semibold text-slate-700"><IndianRupee className="h-4 w-4 text-emerald-600" />{c.pricePerKg}/kg</span>
                      <span className="flex items-center gap-1.5 text-slate-700"><Users className="h-4 w-4 text-blue-600" />{Number(c.quantityPerDeliveryKg ?? c.quantityPerMonthKg ?? 0)} kg / delivery</span>
                      <span className="flex items-center gap-1.5 text-slate-700"><CalendarRange className="h-4 w-4 text-amber-600" />{c.frequency || "monthly"}{Number(c.recurrenceInterval || 1) > 1 ? ` · every ${c.recurrenceInterval}` : ""}</span>
                      {c.nextDeliveryAt && <span className="text-slate-600">Next delivery: <strong>{new Date(c.nextDeliveryAt).toLocaleDateString("en-IN")}</strong></span>}
                    </div>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      aria-expanded={isExpanded}
                      aria-controls={`contract-details-${c.id}`}
                      onClick={() => setExpandedContracts((old) => ({ ...old, [c.id]: !isExpanded }))}
                    >
                      {isExpanded ? "Hide details" : "View full contract"}
                    </Button>
                  </div>

                  {isExpanded && (
                    <div id={`contract-details-${c.id}`} className="space-y-4 border-t border-slate-200 pt-4">
                      {c.status === "active" && latestFullReplacement(c) && (
                        <div className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">
                          <strong>Do not deliver the reassigned occurrence ({latestFullReplacement(c)?.scheduledDate}).</strong>
                          {" "}The business assigned the full quantity to another farmer. Do not pack, hand over, or deliver that date. Your future scheduled contract deliveries remain active and should be prepared normally.
                          {latestFullReplacement(c)?.replacementQuantityKg != null && <span> Replacement quantity: {latestFullReplacement(c)?.replacementQuantityKg} kg.</span>}
                        </div>
                      )}

                      <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
                        <section className="rounded-xl border border-emerald-200 bg-emerald-50/60 p-4">
                          <h3 className="mb-3 flex items-center gap-2 text-base font-bold text-slate-900"><FileSignature className="h-5 w-5 text-emerald-700" />Contract summary</h3>
                          <dl className="space-y-3 text-sm">
                            <div className="flex justify-between gap-3"><dt className="text-slate-600">Rate</dt><dd className="font-semibold">{formatPrice(c.pricePerKg)} / kg</dd></div>
                            <div className="flex justify-between gap-3"><dt className="text-slate-600">Quantity per delivery</dt><dd className="font-semibold">{contractQuantity} kg</dd></div>
                            <div className="flex justify-between gap-3"><dt className="text-slate-600">Monthly quantity</dt><dd className="font-semibold">{c.quantityPerMonthKg != null ? `${c.quantityPerMonthKg} kg` : "Not specified"}</dd></div>
                            <div className="flex justify-between gap-3"><dt className="text-slate-600">Scheduled occurrences recorded</dt><dd className="font-semibold">{c.deliveryHistory?.length ?? 0}</dd></div>
                            <div className="flex justify-between gap-3"><dt className="text-slate-600">Contract duration</dt><dd className="font-semibold">{c.durationMonths} month(s)</dd></div>
                            <div className="border-t border-emerald-200 pt-3"><div className="flex justify-between gap-3"><dt className="text-slate-600">Contract period</dt><dd className="text-right font-medium">{new Date(c.startDate).toLocaleDateString("en-IN")} – {c.endDate ? new Date(c.endDate).toLocaleDateString("en-IN") : "Ongoing"}</dd></div></div>
                          </dl>
                        </section>

                        <section className="rounded-xl border border-blue-200 bg-blue-50/50 p-4">
                          <h3 className="mb-3 flex items-center gap-2 text-base font-bold text-slate-900"><CalendarRange className="h-5 w-5 text-blue-700" />Delivery schedule & pickup</h3>
                          <div className="space-y-3 text-sm">
                            <div className="flex justify-between gap-3"><span className="text-slate-600">Product</span><strong>{c.cropName}</strong></div>
                            <div className="flex justify-between gap-3"><span className="text-slate-600">Required this delivery</span><strong>{targetQuantity} kg</strong></div>
                            <div className="flex justify-between gap-3"><span className="text-slate-600">Delivery date</span><strong>{targetScheduleDate(c) ? new Date(targetScheduleDate(c) + "T00:00:00").toLocaleDateString("en-IN") : "Date pending"}</strong></div>
                            <div className="rounded-lg border border-blue-200 bg-white p-3">
                              <p><strong>Prepare and pack by:</strong> {c.farmerPrepareBy ? new Date(c.farmerPrepareBy).toLocaleString("en-IN") : "See delivery schedule"}</p>
                              <p className="mt-2"><strong>Planned pickup deadline:</strong> {plannedPickupDeadline(c) ? plannedPickupDeadline(c)!.toLocaleString("en-IN") : "Pending delivery schedule"}</p>
                              {!c.pickupDeadline && !c.plannedPickupAt && !c.pickupDate && c.nextDeliveryAt && <p className="mt-2 text-amber-700">Planning estimate: previous day at 6:00 PM. The assigned pickup task deadline takes priority if it differs.</p>}
                              <p className="mt-2"><strong>Pickup window:</strong> {c.pickupWindowStart && c.pickupWindowEnd ? `${new Date(c.pickupWindowStart).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })}–${new Date(c.pickupWindowEnd).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })}` : "Use the deadline on the assigned pickup task"}</p>
                            </div>
                            {hasApprovedPartial && <p className="rounded-md bg-amber-50 p-2 text-amber-900">Business-approved partial quantity: {Number(confirmation?.approvedQuantityKg || 0)} kg. Original scheduled quantity: {Number(confirmation?.requestedQuantityKg ?? c.quantityPerDeliveryKg ?? 0)} kg.</p>}
                            {c.pendingRescheduledDeliveryDate && <p className="rounded-md bg-amber-50 p-2 text-amber-900">Rescheduled occurrence — confirm stock for the updated date.</p>}
                          </div>
                        </section>

                        <section className="rounded-xl border border-emerald-200 bg-white p-4">
                          <h3 className="mb-3 flex items-center gap-2 text-base font-bold text-slate-900"><PackageCheck className="h-5 w-5 text-emerald-700" />Stock & actions</h3>
                          {c.status === "active" ? (
                            <div className="space-y-3">
                              <p className="text-sm text-slate-600">Enter the actual available and packed quantities. Only mark ready when the required quantity is available and packed.</p>
                              {isFullyReassigned && <div className="rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-800"><strong>Do not pack or deliver this occurrence.</strong> The business assigned the full delivery on {confirmation?.scheduledDate} to another farmer. This affects only this scheduled delivery; future deliveries remain unchanged.{confirmation?.replacementQuantityKg != null && <p className="mt-1">Replacement quantity: {confirmation.replacementQuantityKg} kg.</p>}</div>}
                              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                                <label className="space-y-1 text-sm font-medium text-slate-700">Available kg
                                  <input type="number" min="0" step="0.1" inputMode="decimal" className="w-full rounded-md border bg-white px-3 py-2.5 text-sm" placeholder="Enter available kg" value={availableQty[c.id] ?? ""} onChange={(e) => setAvailableQty((prev) => ({ ...prev, [c.id]: e.target.value }))} />
                                </label>
                                <label className="space-y-1 text-sm font-medium text-slate-700">Packed kg
                                  <input type="number" min="0" step="0.1" inputMode="decimal" className="w-full rounded-md border bg-white px-3 py-2.5 text-sm" placeholder="Enter packed kg" value={packedQty[c.id] ?? ""} onChange={(e) => setPackedQty((prev) => ({ ...prev, [c.id]: e.target.value }))} />
                                </label>
                              </div>
                              <label className="block space-y-1 text-sm font-medium text-slate-700">Shortage reason (required when short)
                                <input className="w-full rounded-md border bg-white px-3 py-2.5 text-sm" placeholder="Explain the shortage if required" value={stockNotes[c.id] ?? ""} onChange={(e) => setStockNotes((prev) => ({ ...prev, [c.id]: e.target.value }))} />
                              </label>
                              <div className="flex flex-col gap-2">
                                <Button variant="outline" className="w-full" disabled={isFullyReassigned || stockMutation.isPending || !isShortOnRequiredQuantity} onClick={() => validateStock(c, false)}>
                                  {stockMutation.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <AlertTriangle className="mr-2 h-4 w-4" />}Report shortage / stock
                                </Button>
                                <Button className="w-full" disabled={isFullyReassigned || stockMutation.isPending || !isReadyForPickup} onClick={() => validateStock(c, true)}>
                                  {stockMutation.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <PackageCheck className="mr-2 h-4 w-4" />}Ready for pickup
                                </Button>
                              </div>
                              {c.latestDeliveryStatus === "shortage" && <p className="flex items-center gap-2 text-sm text-amber-700"><AlertTriangle className="h-4 w-4" />Shortage reported. Wait for the business to approve a solution.</p>}
                            </div>
                          ) : c.status === "pending" ? (
                            <div className="flex flex-wrap gap-2">
                              <Button size="sm" disabled={confirmMutation.isPending} onClick={() => confirmMutation.mutate({ id: c.id, status: "active" })}>{confirmMutation.isPending ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Check className="mr-1 h-4 w-4" />}Accept contract</Button>
                              <Button size="sm" variant="outline" className="text-red-600" onClick={() => confirmMutation.mutate({ id: c.id, status: "cancelled" })}><XCircle className="mr-1 h-4 w-4" />Decline</Button>
                            </div>
                          ) : (
                            <p className="text-sm text-slate-600">This contract is {c.status}. Historical contract details and generated orders remain available.</p>
                          )}
                        </section>
                      </div>

                      {Array.isArray(c.deliveryHistory) && c.deliveryHistory.length > 0 && (
                        <section className="overflow-hidden rounded-xl border border-emerald-200 bg-white">
                          <div className="flex flex-wrap items-center justify-between gap-2 border-b bg-emerald-50/70 px-4 py-3">
                            <div>
                              <h3 className="font-bold text-slate-900">Generated supply orders</h3>
                              <p className="text-sm text-slate-600">Official B2B order references used across farmer, warehouse and business views.</p>
                            </div>
                            <Badge variant="outline">{c.deliveryHistory.filter((item: any) => item.fulfillmentOrderNumber).length} generated</Badge>
                          </div>
                          <div className="divide-y">
                            {[...c.deliveryHistory].sort((a: any, b: any) => String(a.scheduledDate || "").localeCompare(String(b.scheduledDate || ""))).map((item: any, index: number) => (
                              <div key={String(item.scheduledDate || index)} className="grid grid-cols-1 items-center gap-2 px-4 py-3 md:grid-cols-[minmax(180px,1fr)_minmax(130px,1fr)_minmax(120px,auto)]">
                                <div><p className="font-mono text-sm font-bold text-slate-900">{item.fulfillmentOrderNumber || "Order not generated"}</p><p className="text-xs text-slate-500">Delivery: {item.scheduledDate ? new Date(String(item.scheduledDate).slice(0, 10) + "T00:00:00").toLocaleDateString("en-IN") : "Date pending"}</p></div>
                                <div className="flex flex-wrap items-center gap-2 text-sm text-slate-600"><span>Required: {Number(item.approvedQuantityKg ?? item.requestedQuantityKg ?? 0)} kg</span>{item.packedQuantityKg != null && <span>· Packed: {item.packedQuantityKg} kg</span>}{item.fulfillmentStatus && <Badge variant="outline">{String(item.fulfillmentStatus).replace(/_/g, " ")}</Badge>}</div>
                                {item.fulfillmentOrderId ? <a href={`/farmer/bulk-orders?tab=b2b&orderId=${encodeURIComponent(String(item.fulfillmentOrderId))}`} className="inline-flex justify-center rounded-md border border-emerald-300 bg-white px-3 py-2 text-sm font-semibold text-emerald-700 hover:bg-emerald-50">View order</a> : <span className="text-xs text-slate-400">Order not generated yet</span>}
                              </div>
                            ))}
                          </div>
                        </section>
                      )}
                    </div>
                  )}
                </CardContent>
              </Card>
            );
          })}
        </div>
      )}
      </section>
    </div>
  );
}
