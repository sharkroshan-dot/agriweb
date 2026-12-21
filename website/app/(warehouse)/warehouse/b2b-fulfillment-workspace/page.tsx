"use client";

import { useEffect, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { PackageCheck, Truck, Warehouse, RefreshCw, CheckCircle2, MapPin, ClipboardCheck, Search, CalendarDays, Users, Package, Route, CheckCircle, ArrowRight, Filter, ChevronRight, Store, Phone, MessageCircle } from "lucide-react";
import toast from "react-hot-toast";
import { api } from "../../../lib/api/client";
import { Card, CardContent } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import { Badge } from "../../../components/ui/badge";
import { WarehousePageHeader } from "../../../components/warehouse/warehouse-page-header";
import { PageToolbar } from "../../../components/common/page-primitives";

const label = (value: string) => String(value || "unknown").replace(/_/g, " ");
export default function B2BFulfillmentPage() {
  const qc = useQueryClient();
  const [forms, setForms] = useState<Record<string, any>>({});
  const [destinationOrderId, setDestinationOrderId] = useState<string>("");
  const [view, setView] = useState<"active" | "completed">("active");
  const [routingMode, setRoutingMode] = useState<Record<string, "automatic" | "manual">>({});
  const [selectedOrderId, setSelectedOrderId] = useState<string>("");
  const [searchText, setSearchText] = useState("");
  const [farmFilter, setFarmFilter] = useState("all");
  const [productFilter, setProductFilter] = useState("all");
  const [deliveryFilter, setDeliveryFilter] = useState("all");
  const [stageFilter, setStageFilter] = useState("all");
  const [dateFilter, setDateFilter] = useState("all");
  const query = useQuery({ queryKey: ["b2b", "warehouse-fulfillment"], queryFn: () => api.get("/b2b/warehouse/fulfillment"), refetchInterval: 10000 });
  const orderConsolidationQuery = useQuery({
    queryKey: ["warehouse-order-consolidations"],
    queryFn: () => api.get("/warehouse/me/order-consolidations"),
    refetchInterval: 15000,
    retry: 1,
  });
  const cashCollectionsQuery = useQuery({ queryKey: ["b2b", "warehouse-cash-collections"], queryFn: () => api.get("/b2b/warehouse/cash-collections"), refetchInterval: 15000 });
  const cashCollections = cashCollectionsQuery.data?.data?.collections || cashCollectionsQuery.data?.collections || [];
  const orderDetailsQuery = useQuery({
    queryKey: ["b2b", "warehouse-order-details", selectedOrderId],
    queryFn: () => api.get(`/b2b/warehouse/orders/${encodeURIComponent(selectedOrderId)}/details`),
    enabled: Boolean(selectedOrderId),
    refetchInterval: 15000,
    retry: 1,
  });
  const orderAudit = orderDetailsQuery.data?.data?.order || orderDetailsQuery.data?.order || null;
  const [issueCategory, setIssueCategory] = useState("payment_discrepancy");
  const [issueDescription, setIssueDescription] = useState("");
  const [issueResolutionNotes, setIssueResolutionNotes] = useState<Record<string, string>>({});
  const issueMutation = useMutation({
    mutationFn: ({ orderId, payload }: { orderId: string; payload: any }) => api.post(`/b2b/warehouse/orders/${encodeURIComponent(orderId)}/issues`, payload),
    onSuccess: async () => { toast.success("Issue recorded in B2B order history"); setIssueDescription(""); await orderDetailsQuery.refetch(); },
    onError: (e: any) => toast.error(e?.response?.data?.detail || e?.message || "Could not record issue"),
  });
  const resolveIssueMutation = useMutation({
    mutationFn: ({ orderId, issueId, resolutionNotes }: { orderId: string; issueId: string; resolutionNotes: string }) => api.patch(`/b2b/warehouse/orders/${encodeURIComponent(orderId)}/issues/${encodeURIComponent(issueId)}/resolve`, { resolutionNotes }),
    onSuccess: async () => { toast.success("Issue marked as resolved"); await orderDetailsQuery.refetch(); },
    onError: (e: any) => toast.error(e?.response?.data?.detail || e?.message || "Could not resolve issue"),
  });

  const auditDate = (value: any) => value ? new Date(value).toLocaleString("en-IN") : "Not recorded";
  const auditMoney = (value: any) => `₹${Number(value || 0).toFixed(2)}`;
  const buyerDetails = orderAudit?.businessInfo || orderAudit?.buyerInfo || orderAudit?.buyerDetails || {};
  const buyerPhone = orderAudit?.contactPhone || orderAudit?.businessPhone || orderAudit?.buyerPhone || buyerDetails?.phone || buyerDetails?.contactPhone || buyerDetails?.mobile || orderAudit?.phone || "";
  const buyerEmail = orderAudit?.contactEmail || orderAudit?.businessEmail || orderAudit?.buyerEmail || buyerDetails?.email || orderAudit?.email || "";

  const cashSettlementMutation = useMutation({
    mutationFn: (orderId: string) => api.post(`/b2b/warehouse/cash-collections/${encodeURIComponent(orderId)}/confirm-settlement`, {}),
    onSuccess: async (response: any) => {
      toast.success(response?.data?.message || "Cash settlement confirmed");
      await cashCollectionsQuery.refetch();
    },
    onError: (e: any) => toast.error(e?.message || "Could not confirm cash settlement"),
  });

  const teamsQuery = useQuery({ queryKey: ["b2b", "approved-pickup-teams"], queryFn: () => api.get("/warehouse/me/pickup-team/members"), refetchInterval: 30000 });
  const orders = (query.data?.data?.orders || query.data?.orders || []).map((o: any) => ({ ...o, id: String(o.id || o._id || "") }));
  const orderConsolidationGroups = orderConsolidationQuery.data?.data?.groups || orderConsolidationQuery.data?.groups || [];
  const pendingB2BConsolidationIds = new Set<string>(
    orderConsolidationGroups
      .filter((group: any) => group.orderType === "b2b_one_off" || group.orderType === "b2b_recurring" || group.buyerType === "business")
      .flatMap((group: any) => (group.orderIds || []).map((id: any) => String(id))),
  );
  const completedQuery = useQuery({
    queryKey: ["b2b", "warehouse-fulfillment-completed"],
    queryFn: () => api.get("/b2b/warehouse/fulfillment/completed"),
    enabled: view === "completed",
    refetchInterval: view === "completed" ? 30000 : false,
  });
  const completedOrders = (completedQuery.data?.data?.orders || completedQuery.data?.orders || []).map((o: any) => ({ ...o, id: String(o.id || o._id || "") }));
  const cooperativeOrderIds = orders.filter((o: any) => Boolean(o.cooperativeId)).map((o: any) => o.id).sort();
  const cooperativeContributionsQuery = useQuery({
    queryKey: ["b2b", "cooperative-contributions", cooperativeOrderIds.join(",")],
    queryFn: async () => {
      const entries = await Promise.all(cooperativeOrderIds.map(async (id: string) => {
        const response = await api.get(`/b2b/warehouse/fulfillment/${encodeURIComponent(id)}/cooperative-contributions`);
        return [id, response?.data?.data?.contributions || response?.data?.contributions || []] as const;
      }));
      return Object.fromEntries(entries);
    },
    enabled: cooperativeOrderIds.length > 0 && view === "active",
    refetchInterval: 15000,
    retry: 1,
  });
  const cooperativeContributionRows = cooperativeContributionsQuery.data || {};
  const cooperativeContributionMutation = useMutation({
    mutationFn: ({ orderId, contributionId, payload }: { orderId: string; contributionId: string; payload: any }) =>
      api.patch(`/b2b/warehouse/fulfillment/${encodeURIComponent(orderId)}/cooperative-contributions/${encodeURIComponent(contributionId)}`, payload),
    onSuccess: async () => {
      toast.success("Farmer-wise received quantity and quality saved");
      await Promise.all([
        qc.invalidateQueries({ queryKey: ["b2b", "cooperative-contributions"] }),
        qc.invalidateQueries({ queryKey: ["b2b", "warehouse-fulfillment"] }),
      ]);
    },
    onError: (e: any) => toast.error(e?.message || "Could not save farmer-wise receipt"),
  });
  const displayedOrders = view === "completed" ? completedOrders : orders;
  const destinationQuery = useQuery({ queryKey: ["b2b", "destination-warehouses", destinationOrderId], queryFn: () => api.get(`/b2b/warehouse/fulfillment/destination-warehouses?orderId=${encodeURIComponent(destinationOrderId)}`), enabled: Boolean(destinationOrderId), retry: false });
  const destinationWarehouses = destinationQuery.data?.data?.warehouses || [];
  const routableOrders = orders.filter((o: any) => o.status === "warehouse_received" && o.warehouseQualityCheck === "passed");
  const recommendationQuery = useQuery({
    queryKey: ["b2b", "route-recommendations", routableOrders.map((o: any) => o.id).sort().join(",")],
    queryFn: async () => {
      const entries = await Promise.all(routableOrders.map(async (o: any) => {
        const response = await api.post(`/b2b/warehouse/fulfillment/${encodeURIComponent(o.id)}/route-recommendation`, { orderId: o.id });
        return [o.id, response?.data?.data ?? response?.data ?? {}] as const;
      }));
      return Object.fromEntries(entries);
    },
    enabled: routableOrders.length > 0,
    refetchInterval: 30000,
  });
  const routeRecommendations = recommendationQuery.data || {};
  useEffect(() => {
    if (!recommendationQuery.data) return;
    setForms((previous) => {
      const next = { ...previous };
      for (const [orderId, recommendation] of Object.entries(recommendationQuery.data as Record<string, any>)) {
        if (!recommendation?.available) continue;
        const existing = next[orderId] || {};
        if (!existing.fulfillmentRoute) {
          next[orderId] = {
            ...existing,
            fulfillmentRoute: recommendation.fulfillmentRoute,
            destinationWarehouseId: recommendation.destinationWarehouseId || "",
          };
        }
      }
      return next;
    });
  }, [recommendationQuery.data]);
  const members = teamsQuery.data?.data?.members || teamsQuery.data?.members || [];
  const teams = members.filter((t: any) => Number(t.capacityKg || t.vehicleCapacityKg || t.capacity || t.vehicleCapacity || t.maxCapacityKg || 0) > 0);
  const whatsappMutation = useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: any }) =>
      api.post(`/b2b/warehouse/fulfillment/${encodeURIComponent(id)}/send-buyer-whatsapp`, payload),
    onSuccess: (response: any) => {
      toast.success(response?.data?.message || "WhatsApp message sent to the buyer");
      qc.invalidateQueries({ queryKey: ["b2b", "warehouse-fulfillment"] });
    },
    onError: (e: any) => toast.error(e?.message || "WhatsApp message could not be sent"),
  });
  const mutation = useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: any }) => api.put(`/b2b/warehouse/fulfillment/${encodeURIComponent(id)}`, { ...payload }),
    onSuccess: async () => {
      toast.success("B2B order workflow updated");
      await Promise.all([
        qc.invalidateQueries({ queryKey: ["b2b", "warehouse-fulfillment"] }),
        qc.invalidateQueries({ queryKey: ["warehouse-order-consolidations"] }),
        qc.invalidateQueries({ queryKey: ["b2b", "farmer", "orders"] }),
        qc.invalidateQueries({ queryKey: ["warehouseCollectionsPage"] }),
        qc.invalidateQueries({ queryKey: ["warehousePickupAreaPlanning"] }),
      ]);
    },
    onError: (e: any) => toast.error(e?.message || "Could not update B2B fulfillment"),
  });
  const form = (id: string) => forms[id] || {};
  const setForm = (id: string, patch: any) => setForms((old) => ({ ...old, [id]: { ...old[id], ...patch } }));
  const act = (id: string, payload: any) => mutation.mutate({ id, payload });
  const farmNameOf = (o: any) => o.farmerInfo?.farmName || o.farmName || o.farmerName || "Farmer";
  const productNameOf = (o: any) => o.productName || o.items?.[0]?.productName || "B2B produce";
  const areaNameOf = (o: any) => o.farmerInfo?.farmLocation || o.farmLocation || o.farmerInfo?.city || o.farmCity || o.farmerInfo?.district || o.farmDistrict || "Area not recorded";
  const businessNameOf = (o: any) => o.businessInfo?.businessName || o.businessName || "Business buyer";
  const fulfillmentRouteLabel = (value: any) => {
    const route = String(value || "").toLowerCase();
    const names: Record<string, string> = {
      nearby_single_farmer: "Direct delivery from source warehouse",
      nearby_multi_farmer: "Farmer consolidation",
      long_distance: "Inter-warehouse transfer",
      to_warehouse: "Warehouse transfer",
      routing_required: "Route classification pending",
    };
    return names[route] || (route ? label(route) : "Route not classified");
  };
  const normalizedStatus = (value: any) => String(value ?? "").trim().toLowerCase().replace(/[ -]+/g, "_");
  const isPendingB2BConsolidation = (order: any) => {
    const id = String(order.id || order._id || "");
    if (id && pendingB2BConsolidationIds.has(id)) return true;
    const route = normalizedStatus(order.fulfillmentRoute || order.deliveryType);
    const requiresConsolidation = route === "nearby_multi_farmer" || Number(order.b2bFarmerCount || 1) > 1;
    const completed = Boolean(order.consolidationCompletedAt)
      || ["consolidated", "completed"].includes(normalizedStatus(order.consolidationStatus));
    return requiresConsolidation && !completed;
  };
  const shipmentStageLabel = (order: any) => {
    const stage = stageOf(order);
    return shipmentStatusOptions.find((option) => option.key === stage)?.label || label(canonicalB2BStatus(order));
  };
  // A confirmed destination receipt moves operational ownership to the
  // destination warehouse, even if a legacy status field still says "transfer".
  const canonicalB2BStatus = (order: any) => {
    const primary = normalizedStatus(order.status);
    const related = [order.transferStatus, order.warehouseFulfillmentStage].map(normalizedStatus);
    const all = [primary, ...related];
    if (["delivered", "completed", "delivered_to_business", "business_delivered"].some((value) => all.includes(value))) return "delivered";
    const finalDeliveryAssigned = Boolean(
      order.finalDeliveryPartner || order.finalDeliveryAssignedAt || order.finalDeliveryStartedAt
    );
    if (all.includes("in_transit") && finalDeliveryAssigned) return "in_transit";
    if (
      ["destination_warehouse_received", "destination_received", "received_at_destination"].some((value) => all.includes(value))
      || Boolean(order.destinationReceivedAt || order.destinationWarehouseReceivedAt)
    ) return "destination_warehouse_received";
    if (all.includes("in_transit")) return "in_transit";
    if (["transfer_in_transit", "warehouse_transfer_in_transit", "inter_warehouse_transfer_in_transit"].some((value) => all.includes(value))) return "transfer_in_transit";
    return primary || related.find(Boolean) || "";
  };
  const currentProcessLabel = (order: any) => {
    const status = canonicalB2BStatus(order);
    const route = normalizedStatus(order.fulfillmentRoute || order.deliveryType);
    if (status === "transfer_in_transit") return "Inter-warehouse Transfer";
    if (status === "destination_warehouse_received") {
      // Destination QC must not reuse an earlier farmer/source-warehouse result.
      if (normalizedStatus(order.destinationQualityCheck) !== "passed") {
        return "Destination Quality Check";
      }
      if (isPendingB2BConsolidation(order)) return "Destination Consolidation";
      return "Ready for Business Delivery";
    }
    if (status === "in_transit") return "Final Delivery to Business";
    if (status === "delivered") return "Delivered to Business";
    if (status === "warehouse_received" && normalizedStatus(order.warehouseQualityCheck || order.qualityCheck) !== "passed") {
      return "Warehouse Quality Check";
    }
    if (status === "warehouse_received" && isPendingB2BConsolidation(order)) {
      return "Destination Consolidation";
    }
    if (status === "warehouse_received" && route === "long_distance") {
      return "Prepare Inter-warehouse Transfer";
    }
    if (status === "warehouse_received" && ["nearby_single_farmer", "nearby_multi_farmer"].includes(route)) {
      return "Ready for Business Delivery";
    }
    return fulfillmentRouteLabel(order.fulfillmentRoute || order.deliveryType || "routing_required");
  };
  const isRoutingRequired = (o: any) =>
    canonicalB2BStatus(o) === "warehouse_received"
    && normalizedStatus(o.warehouseQualityCheck || o.qualityCheck) === "passed"
    && !String(o.fulfillmentRoute || "").trim();
  const stageOf = (o: any) => {
    const status = canonicalB2BStatus(o);
    if (status === "delivered") return "delivered";
    if (status === "in_transit") return "delivery_transit";
    if (status === "transfer_in_transit") return "transfer_transit";
    if (status === "destination_warehouse_received") {
      if (normalizedStatus(o.destinationQualityCheck) !== "passed") return "destination_quality";
      return isPendingB2BConsolidation(o) ? "consolidation" : "ready_delivery";
    }
    if (status === "warehouse_received") {
      if (normalizedStatus(o.warehouseQualityCheck || o.qualityCheck) !== "passed") return "warehouse_received";
      if (isPendingB2BConsolidation(o)) return "consolidation";
      if (["nearby_single_farmer", "nearby_multi_farmer"].includes(normalizedStatus(o.fulfillmentRoute))) return "ready_delivery";
      return isRoutingRequired(o) ? "routing_required" : "routing";
    }
    if (["picked_up", "warehouse_arrived", "arrived_warehouse", "departed_farm", "collected"].includes(status) || ["warehouse_arrived", "arrived_warehouse", "departed_farm", "collected"].includes(normalizedStatus(o.warehouseFulfillmentStage || o.warehouseCollectionStatus))) return "collected";
    if (status === "ready_for_pickup" && o.pickupTeam) return "pickup_assigned";
    return "ready_pickup";
  };
  const stageCounts = {
    ready_pickup: orders.filter((o: any) => stageOf(o) === "ready_pickup").length,
    pickup_assigned: orders.filter((o: any) => stageOf(o) === "pickup_assigned").length,
    collected: orders.filter((o: any) => stageOf(o) === "collected").length,
    warehouse_received: orders.filter((o: any) => stageOf(o) === "warehouse_received").length,
    routing: orders.filter((o: any) => ["routing", "routing_required"].includes(stageOf(o))).length,
    transfer_transit: orders.filter((o: any) => stageOf(o) === "transfer_transit").length,
    destination_quality: orders.filter((o: any) => stageOf(o) === "destination_quality").length,
    consolidation: orders.filter((o: any) => stageOf(o) === "consolidation").length,
    ready_delivery: orders.filter((o: any) => stageOf(o) === "ready_delivery").length,
    delivery_transit: orders.filter((o: any) => stageOf(o) === "delivery_transit").length,
    delivered: orders.filter((o: any) => stageOf(o) === "delivered").length,
  };
  const getB2BActivityDate = (order: any): Date | null => {
    const stage = stageOf(order);
    const rawDate =
      (stage === "delivered" ? order.deliveredAt || order.completedAt : null) ||
      (stage === "delivery_transit" ? order.finalDeliveryStartedAt || order.finalDeliveryAssignedAt || order.updatedAt : null) ||
      (stage === "transfer_transit" ? order.transferDispatchedAt || order.transferStartedAt || order.updatedAt : null) ||
      (stage === "destination_quality" ? order.destinationReceivedAt || order.destinationWarehouseReceivedAt || order.transferReceivedAt || order.receivedAt : null) ||
      (stage === "consolidation" ? order.consolidationCompletedAt || order.destinationReceivedAt || order.destinationWarehouseReceivedAt || order.receivedAt : null) ||
      (stage === "ready_delivery" ? order.consolidationCompletedAt || order.destinationReceivedAt || order.destinationWarehouseReceivedAt || order.warehouseReceivedAt || order.receivedAt : null) ||
      (stage === "warehouse_received" ? order.warehouseReceivedAt || order.receivedAt : null) ||
      (stage === "collected" ? order.pickedUpAt || order.collectedAt || order.warehouseArrivedAt : null) ||
      (stage === "pickup_assigned" ? order.pickupAssignedAt || order.pickupDate : null) ||
      order.pickupDate ||
      order.expectedDate ||
      order.deliveryDeadline ||
      order.requiredDate ||
      order.scheduledDeliveryDate ||
      order.createdAt ||
      order.updatedAt;
    if (!rawDate) return null;

    // Date-only values are interpreted in the browser's local calendar, just
    // like the Incoming Stock date filter.
    if (typeof rawDate === "string" && /^\d{4}-\d{2}-\d{2}$/.test(rawDate)) {
      const [year, month, day] = rawDate.split("-").map(Number);
      const localDate = new Date(year, month - 1, day);
      return Number.isNaN(localDate.getTime()) ? null : localDate;
    }
    const parsed = new Date(rawDate);
    return Number.isNaN(parsed.getTime()) ? null : parsed;
  };
  const matchesB2BDateFilter = (order: any, period: string): boolean => {
    if (period === "all") return true;
    const date = getB2BActivityDate(order);
    if (!date) return false;

    const now = new Date();
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const end = new Date(start);
    if (period === "today") {
      end.setDate(start.getDate() + 1);
    } else if (period === "yesterday") {
      start.setDate(start.getDate() - 1);
      end.setTime(start.getTime());
      end.setDate(start.getDate() + 1);
    } else if (period === "week") {
      const dayFromMonday = (start.getDay() + 6) % 7;
      start.setDate(start.getDate() - dayFromMonday);
      end.setTime(start.getTime());
      end.setDate(start.getDate() + 7);
    } else if (period === "month") {
      start.setDate(1);
      end.setFullYear(start.getFullYear(), start.getMonth() + 1, 1);
    }
    return date >= start && date < end;
  };
  const shipmentStatusOptions = [
    { key: "ready_pickup", label: "Ready for Pickup" },
    { key: "pickup_assigned", label: "Partner Assigned" },
    { key: "collected", label: "Collected at Source" },
    { key: "warehouse_received", label: "Warehouse Received" },
    { key: "routing", label: "Route Classification" },
    { key: "transfer_transit", label: "In Transit (Warehouse Transfer)" },
    { key: "destination_quality", label: "Destination Quality Check" },
    { key: "consolidation", label: "Destination Consolidation" },
    { key: "ready_delivery", label: "Ready for Business Delivery" },
    { key: "delivery_transit", label: "In Transit (Delivery)" },
    { key: "delivered", label: "Delivered" },
  ].map((option) => ({
    ...option,
    count: displayedOrders.filter((order: any) => {
      const stage = stageOf(order);
      return option.key === "routing"
        ? ["routing", "routing_required"].includes(stage)
        : stage === option.key;
    }).length,
  }));
  const filteredOrders = displayedOrders.filter((o: any) => {
    const q = searchText.trim().toLowerCase();
    const matchesSearch = !q || [o.orderNumber, o.id, o.rfqNumber, farmNameOf(o), productNameOf(o), businessNameOf(o)].some((v: any) => String(v || "").toLowerCase().includes(q));
    const matchesFarm = farmFilter === "all" || farmNameOf(o) === farmFilter;
    const matchesProduct = productFilter === "all" || productNameOf(o) === productFilter;
    const route = String(o.fulfillmentRoute || o.deliveryType || "to_warehouse").toLowerCase();
    const matchesDelivery = deliveryFilter === "all"
      || (deliveryFilter === "direct" && route === "nearby_single_farmer")
      || (deliveryFilter === "consolidation" && ["nearby_multi_farmer", "long_distance", "to_warehouse", "routing_required"].includes(route));
    // The Routing dashboard intentionally combines two operational states:
    // orders that still need route classification and orders with a route saved
    // but not yet dispatched. Keep both visible when the Routing filter is used.
    const orderStage = stageOf(o);
    const matchesStage = stageFilter === "all"
      || (stageFilter === "routing" && (["routing", "routing_required"].includes(orderStage) || isRoutingRequired(o)))
      || orderStage === stageFilter;
    const matchesDate = matchesB2BDateFilter(o, dateFilter);
    return matchesSearch && matchesFarm && matchesProduct && matchesDelivery && matchesStage && matchesDate;
  });
  const selectedOrder = filteredOrders.find((o: any) => o.id === selectedOrderId) || filteredOrders[0] || null;
  const uniqueValues = (field: (o: any) => string) => Array.from(new Set(displayedOrders.map(field).filter((v: string) => v && v !== "Area not recorded"))).sort();

  return <div className="warehouse-b2b-page space-y-6">
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-200 bg-emerald-50/70 px-4 py-2 text-sm"><span className="font-medium text-emerald-900">New B2B workspace · Separate from your existing page</span><a href="/warehouse/b2b-fulfillment" className="font-semibold text-emerald-800 underline underline-offset-4">Open original B2B page</a></div>
    <WarehousePageHeader
      title="B2B Pickup & Fulfillment Workspace"
      description="A separate operational workspace for district-based B2B pickup, warehouse receipt, quality, routing, transfers and business delivery. Existing workflow rules are preserved."
      eyebrow="B2B operations · New workspace"
      meta={<Badge variant="outline" className="border-emerald-200 bg-emerald-50 text-emerald-800">District routing enforced</Badge>}
      actions={<div className="flex flex-wrap gap-2"><a href="/warehouse/b2b-fulfillment" className="inline-flex h-9 items-center rounded-md border border-slate-200 bg-white px-3 text-sm font-medium text-slate-700 hover:bg-slate-50">Original page</a><Button variant="outline" onClick={() => { query.refetch(); teamsQuery.refetch(); orderConsolidationQuery.refetch(); }}><RefreshCw className="mr-2 h-4 w-4"/>Refresh</Button></div>}
    />
    <Card>
      <CardContent className="space-y-3 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div><h2 className="flex items-center gap-2 font-semibold text-slate-900"><CheckCircle2 className="h-4 w-4 text-emerald-700"/>COD cash awaiting warehouse settlement</h2><p className="text-xs text-slate-500">Cash already collected by delivery partners. Confirm only after physically receiving the cash.</p></div>
          <Badge variant="outline">₹{Number(cashCollectionsQuery.data?.data?.totalAwaitingSettlement || 0).toFixed(2)} awaiting</Badge>
        </div>
        {cashCollectionsQuery.isLoading ? <p className="text-sm text-slate-500">Loading cash collections…</p> : cashCollections.length === 0 ? <p className="text-sm text-slate-500">No partner cash is currently awaiting settlement.</p> : <div className="space-y-2">
          {cashCollections.map((item: any) => <div key={item.orderId} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 p-3">
            <div className="min-w-0"><p className="font-semibold text-sm">{item.orderNumber} · {item.businessName}</p><p className="text-xs text-slate-500">Delivery partner: {item.deliveryPartner || "Assigned partner"} · Collected ₹{Number(item.cashCollectedAmount || 0).toFixed(2)} · Settled ₹{Number(item.cashSettledAmount || 0).toFixed(2)}</p><p className="text-sm font-semibold text-amber-800">Awaiting: ₹{Number(item.awaitingSettlement || 0).toFixed(2)}</p></div>
            <Button size="sm" disabled={cashSettlementMutation.isPending} onClick={() => { if (window.confirm("Confirm that you physically received ₹" + Number(item.awaitingSettlement || 0).toFixed(2) + " cash from the delivery partner?")) cashSettlementMutation.mutate(item.orderId); }}>Confirm Cash Received</Button>
          </div>)}
        </div>}
      </CardContent>
    </Card>
    <PageToolbar variant="bare" aria-label="B2B fulfillment views">
      <div className="flex flex-wrap gap-2">
        <Button variant={view === "active" ? "default" : "outline"} onClick={() => setView("active")}>Active fulfillment ({orders.length})</Button>
        <Button variant={view === "completed" ? "default" : "outline"} onClick={() => setView("completed")}>Completed orders ({completedOrders.length})</Button>
      </div>
    </PageToolbar>
    {view === "completed" && <p className="text-sm text-slate-600">Read-only archive of completed B2B orders. Archived orders have no pickup, receipt, routing, transfer, or dispatch actions.</p>}
    <div className="grid gap-2 sm:grid-cols-3 xl:grid-cols-6">
      {[{n:"01",t:"Farm Pickup",d:"Assign & collect",icon:Truck},{n:"02",t:"Warehouse Receipt",d:"Receive stock",icon:Warehouse},{n:"03",t:"Quality Check",d:"Pass or fail",icon:ClipboardCheck},{n:"04",t:"Consolidation",d:"Combine portions",icon:Package},{n:"05",t:"Transfer (Inter-WH)",d:"District transfer",icon:Route},{n:"06",t:"Final Delivery",d:"Deliver to buyer",icon:Store}].map((s:any,i:number)=><div key={s.n} className="flex min-w-0 items-center gap-2 rounded-xl border border-emerald-100 bg-gradient-to-r from-emerald-50 to-white px-3 py-3"><span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full border border-emerald-200 bg-white text-emerald-700"><s.icon className="h-4 w-4"/></span><div className="min-w-0"><p className="truncate text-xs font-semibold text-slate-900">{s.t}</p><p className="truncate text-[11px] text-slate-500">{s.d}</p></div>{i<5&&<ChevronRight className="ml-auto hidden h-4 w-4 shrink-0 text-emerald-600 2xl:block"/>}</div>)}
    </div>
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5 2xl:grid-cols-9">
      {[
        {label:"Ready for Farm Pickup",key:"readyForFarmPickup",fallback:stageCounts.ready_pickup,color:"emerald"},
        {label:"Pickup Assigned",key:"pickupAssigned",fallback:stageCounts.pickup_assigned,color:"sky"},
        {label:"Collected from Farm",key:"collectedFromFarm",fallback:stageCounts.collected,color:"violet"},
        {label:"Warehouse Received",key:"warehouseReceived",fallback:stageCounts.warehouse_received,color:"blue"},
        {label:"Routing Required",key:"routingRequired",fallback:stageCounts.routing,color:"orange"},
        {label:"In Transit (WH Transfer)",key:"warehouseTransferInTransit",fallback:stageCounts.transfer_transit,color:"violet"},
        {label:"Ready for Direct Delivery",key:"readyForDirectDelivery",fallback:stageCounts.ready_delivery,color:"emerald"},
        {label:"In Transit (Delivery)",key:"directDeliveryInTransit",fallback:stageCounts.delivery_transit,color:"sky"},
        {label:"Delivered to Business",key:"deliveredToBusiness",fallback:stageCounts.delivered,color:"green"},
      ].map((s:any)=><button key={s.key} type="button" onClick={()=>{setView("active");setSearchText("");setFarmFilter("all");setProductFilter("all");setDeliveryFilter("all");setSelectedOrderId("");setStageFilter(({readyForFarmPickup:"ready_pickup",pickupAssigned:"pickup_assigned",collectedFromFarm:"collected",warehouseReceived:"warehouse_received",routingRequired:"routing",warehouseTransferInTransit:"transfer_transit",readyForDirectDelivery:"ready_delivery",directDeliveryInTransit:"delivery_transit",deliveredToBusiness:"delivered"} as any)[s.key]);}} className="min-h-[104px] rounded-xl border border-slate-200 bg-white p-3 text-left shadow-sm transition hover:-translate-y-0.5 hover:shadow-md"><p className="min-h-8 text-[11px] font-semibold leading-tight text-slate-600">{s.label}</p><p className="mt-1 text-2xl font-bold tabular-nums text-slate-900">{Number(query.data?.data?.summary?.[s.key] ?? s.fallback)}</p><p className="mt-1 text-[10px] text-slate-500">View orders <ArrowRight className="ml-1 inline h-3 w-3"/></p></button>)}
    </div>
    <div className="border-b border-slate-200 pb-3">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5 2xl:grid-cols-9">
      {[
        {key:"ready_pickup",label:"Ready for Pickup",count:stageCounts.ready_pickup+stageCounts.pickup_assigned},
        {key:"pickup_assigned",label:"Assigned",count:stageCounts.pickup_assigned},
        {key:"collected",label:"Collected",count:stageCounts.collected},
        {key:"warehouse_received",label:"Received",count:stageCounts.warehouse_received},
        {key:"routing",label:"Routing",count:stageCounts.routing},
        {key:"transfer_transit",label:"In Transit",count:stageCounts.transfer_transit},
        {key:"destination_quality",label:"Destination Quality",count:stageCounts.destination_quality},
        {key:"consolidation",label:"Consolidation",count:stageCounts.consolidation},
        {key:"ready_delivery",label:"Ready for Delivery",count:stageCounts.ready_delivery},
        {key:"delivery_transit",label:"Delivery In Transit",count:stageCounts.delivery_transit},
        {key:"delivered",label:"Delivered",count:stageCounts.delivered},
       ].map((tab:any)=><button type="button" key={tab.key} onClick={()=>setStageFilter(stageFilter===tab.key?"all":tab.key)} className={`flex min-h-11 w-full items-center justify-center gap-1 rounded-lg border px-2 py-2 text-center text-sm font-semibold leading-tight transition ${stageFilter===tab.key?"border-emerald-700 bg-emerald-700 text-white shadow-sm":"border-slate-200 bg-white text-slate-700 hover:border-emerald-300 hover:bg-emerald-50"}`}><span>{tab.label}</span><span className={stageFilter===tab.key?"text-emerald-100":"text-slate-400"}>({tab.count})</span></button>)}
      </div><div className="flex justify-end pt-2"><button type="button" onClick={()=>setStageFilter("all")} className="rounded-lg px-3 py-1.5 text-xs font-medium text-slate-500 hover:bg-slate-100">All stages</button></div>
    </div>
    {(view === "active" ? query.isLoading : completedQuery.isLoading) ? <Card><CardContent className="p-8 text-center text-sm text-slate-500">Loading B2B orders…</CardContent></Card> : (view === "active" ? query.isError : completedQuery.isError) ? <Card><CardContent className="p-6 text-sm text-red-700">Could not load {view === "completed" ? "completed" : "active"} B2B orders. Check API response and warehouse permissions, then refresh.</CardContent></Card> : !displayedOrders.length ? <Card><CardContent className="p-10 text-center text-slate-500">{view === "completed" ? "No completed B2B orders are archived for this warehouse yet." : "No B2B orders are currently in the pickup or fulfillment workflow."}</CardContent></Card> : null}
    {!((view === "active" ? query.isLoading : completedQuery.isLoading) || (view === "active" ? query.isError : completedQuery.isError)) && displayedOrders.length > 0 && <div className="grid min-w-0 items-start gap-3 2xl:grid-cols-[180px_minmax(0,1fr)_600px] xl:grid-cols-[160px_minmax(0,1fr)_540px]">
      <aside className="h-fit min-w-0 rounded-xl border border-slate-200 bg-white p-3 shadow-sm">
        <div className="mb-3 flex items-center gap-2"><Filter className="h-4 w-4 text-emerald-700"/><h2 className="font-semibold text-slate-900">Filter Orders</h2></div>
        <label className="mb-1 block text-xs font-semibold text-slate-700">RFQ / Order No.</label>
        <div className="relative mb-3"><Search className="absolute left-3 top-2.5 h-4 w-4 text-slate-400"/><Input value={searchText} onChange={e=>setSearchText(e.target.value)} placeholder="Search order, RFQ..." className="pl-9"/></div>
        <label className="mb-1 block text-xs font-semibold text-slate-700">Farm</label><select value={farmFilter} onChange={e=>setFarmFilter(e.target.value)} className="mb-3 h-10 w-full rounded-lg border border-slate-200 bg-white px-2 text-sm"><option value="all">All Farms</option>{uniqueValues(farmNameOf).map(v=><option key={v} value={v}>{v}</option>)}</select>
        <label className="mb-1 block text-xs font-semibold text-slate-700">Product</label><select value={productFilter} onChange={e=>setProductFilter(e.target.value)} className="mb-3 h-10 w-full rounded-lg border border-slate-200 bg-white px-2 text-sm"><option value="all">All Products</option>{uniqueValues(productNameOf).map(v=><option key={v} value={v}>{v}</option>)}</select>
        <label className="mb-1 block text-xs font-semibold text-slate-700">Initial Route Type</label><select value={deliveryFilter} onChange={e=>setDeliveryFilter(e.target.value)} className="mb-4 h-10 w-full rounded-lg border border-slate-200 bg-white px-2 text-sm"><option value="all">All Types</option><option value="direct">Direct Delivery</option><option value="consolidation">Multi-source / Warehouse Transfer</option></select>

        <div className="mb-4 space-y-2">
          <label className="block text-xs font-semibold uppercase tracking-wide text-slate-500">Shipment Status</label>
          {shipmentStatusOptions.map((option) => (
            <button
              key={option.key}
              type="button"
              onClick={() => setStageFilter(stageFilter === option.key ? "all" : option.key)}
              className="flex w-full items-center gap-3 rounded-md px-1.5 py-1.5 text-left text-sm transition hover:bg-slate-50"
            >
              <span className={"flex h-4 w-4 shrink-0 items-center justify-center rounded border " + (stageFilter === option.key ? "border-emerald-600 bg-emerald-600 text-white" : "border-slate-400 bg-white")}>
                {stageFilter === option.key ? "✓" : ""}
              </span>
              <span className="min-w-0 flex-1">{option.label}</span>
              <span className="rounded-full bg-slate-100 px-2 py-0.5 text-xs text-slate-600">{option.count}</span>
            </button>
          ))}
          <button type="button" onClick={() => setStageFilter("all")} className="text-xs font-medium text-slate-500 underline underline-offset-2 hover:text-emerald-700">All shipment statuses</button>
        </div>

        <div className="mb-4 space-y-2">
          <label className="block text-xs font-semibold uppercase tracking-wide text-slate-500">Date Range</label>
          <select value={dateFilter} onChange={e=>setDateFilter(e.target.value)} className="h-10 w-full rounded-lg border border-slate-200 bg-white px-2 text-sm">
            <option value="all">All time</option>
            <option value="today">Today</option>
            <option value="yesterday">Yesterday</option>
            <option value="week">This week</option>
            <option value="month">This month</option>
          </select>
        </div>

        <div className="grid grid-cols-2 gap-2">
          <Button variant="outline" className="w-full" onClick={()=>{setSearchText("");setFarmFilter("all");setProductFilter("all");setDeliveryFilter("all");setStageFilter("all");setDateFilter("all");}}>Reset</Button>
          <Button className="w-full" onClick={()=>{setSelectedOrderId(filteredOrders[0]?.id || "");}}>Apply</Button>
        </div>
      </aside>
      <section className="min-w-0 overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 px-3 py-3"><div><h2 className="text-base font-bold text-slate-900">{stageFilter==="all"?"B2B Orders":label(stageFilter)+" Orders"}</h2><p className="text-xs text-slate-500">Select an order to view details and available workflow actions</p></div><p className="text-xs font-semibold text-slate-600">{filteredOrders.length} orders · {new Set(filteredOrders.map((o:any)=>farmNameOf(o))).size} farms</p></div>
        <div className="overflow-x-auto"><table className="w-full min-w-[720px] text-left text-sm"><thead className="bg-slate-50 text-xs uppercase tracking-wide text-slate-500"><tr><th className="px-3 py-3">Order / RFQ</th><th className="px-3 py-3">Farm</th><th className="px-3 py-3">Products & Qty</th><th className="px-3 py-3">Current Process</th><th className="px-3 py-3">Expected Pickup</th><th className="px-3 py-3">Status</th></tr></thead><tbody className="divide-y divide-slate-100">{filteredOrders.map((o:any)=>{const orderName=o.orderNumber||`B2B-${o.id.slice(-6)}`;const isSelected=selectedOrder?.id===o.id;return <tr key={o.id} onClick={()=>setSelectedOrderId(o.id)} className={`cursor-pointer transition hover:bg-emerald-50/60 ${isSelected?"bg-emerald-50/80":""}`}><td className="px-3 py-3"><p className="font-bold text-slate-900">{orderName}</p><p className="mt-0.5 text-xs text-slate-500">{o.rfqNumber||o.rfqId||"RFQ reference unavailable"}</p></td><td className="px-3 py-3"><p className="font-semibold text-slate-800">{farmNameOf(o)}</p><p className="text-xs text-slate-500">{areaNameOf(o)}</p></td><td className="px-3 py-3"><p className="font-semibold text-slate-800">{productNameOf(o)}</p><p className="text-xs text-slate-500">{o.quantityKg??"—"} kg</p></td><td className="px-3 py-3"><Badge variant="outline" className={["destination_quality","consolidation","ready_delivery","delivery_transit","delivered"].includes(stageOf(o))?"border-emerald-200 bg-emerald-50 text-emerald-800":""}>{currentProcessLabel(o)}</Badge></td><td className="px-3 py-3"><p className="font-medium text-slate-700">{o.pickupDate?new Date(o.pickupDate).toLocaleDateString("en-IN"):(o.deliveryDeadline||o.requiredDate?new Date(o.deliveryDeadline||o.requiredDate).toLocaleDateString("en-IN"):"Not scheduled")}</p><p className="text-xs text-slate-500">{o.pickupWindowStart||o.deliveryTimeSlot||"Time not set"}</p></td><td className="px-3 py-3"><Badge>{shipmentStageLabel(o)}</Badge></td></tr>})}</tbody></table></div>
        <div className="border-t border-slate-100 px-4 py-3 text-xs text-slate-500">Showing {filteredOrders.length} of {displayedOrders.length} orders</div>
      </section>
      <aside className="sticky top-3 min-w-0 rounded-xl border border-slate-200 bg-white shadow-sm">
        {selectedOrder ? <div className="flex items-center justify-between gap-2 border-b border-slate-100 bg-emerald-50/60 p-3"><div className="min-w-0"><p className="text-[10px] font-semibold uppercase tracking-wide text-emerald-700">Selected B2B order</p><h2 className="mt-0.5 break-all text-lg font-bold text-slate-900">{selectedOrder.orderNumber||`B2B-${selectedOrder.id.slice(-6)}`}</h2><p className="truncate text-xs text-slate-500">RFQ: {selectedOrder.rfqNumber||selectedOrder.rfqId||"Not available"}</p></div><Badge>{shipmentStageLabel(selectedOrder)}</Badge></div> : <p className="py-8 text-center text-sm text-slate-500">Select an order to view its details.</p>}
        {selectedOrder && <section className="border-b border-slate-200 bg-white p-3">
          <div className="mb-2 flex items-center justify-between gap-2">
            <h3 className="text-sm font-bold text-slate-900">Business buyer & order audit</h3>
            <Button size="sm" variant="outline" onClick={() => void orderDetailsQuery.refetch()}><RefreshCw className="mr-1 h-3.5 w-3.5"/>Refresh</Button>
          </div>
          {orderDetailsQuery.isLoading ? <p className="text-xs text-slate-500">Loading complete order history…</p> : orderDetailsQuery.isError ? <p className="rounded-md bg-amber-50 p-2 text-xs text-amber-800">Could not load order audit details. Refresh or check warehouse access.</p> : orderAudit ? <div className="max-h-[560px] space-y-3 overflow-y-auto pr-1 text-xs">
            <div className="rounded-lg border border-slate-200 p-3">
              <p className="mb-2 font-semibold text-slate-800">Business buyer contact</p>
              <p className="font-semibold text-slate-900">{orderAudit.businessName || orderAudit.buyerName || buyerDetails.businessName || buyerDetails.name || "Business buyer"}</p>
              <p>Contact: {orderAudit.contactName || orderAudit.contactPerson || buyerDetails.contactName || buyerDetails.contactPerson || buyerDetails.name || "Not recorded"}</p>
              <p>Phone: {buyerPhone || "Not recorded"}</p>
              <p>Email: {buyerEmail || "Not recorded"}</p>
              <p className="mt-1">Address: {typeof (orderAudit.deliveryAddress || orderAudit.businessAddress || orderAudit.shippingAddress) === "string" ? (orderAudit.deliveryAddress || orderAudit.businessAddress || orderAudit.shippingAddress) : [orderAudit.deliveryAddress?.addressLine1, orderAudit.deliveryAddress?.street, orderAudit.deliveryAddress?.locality, orderAudit.deliveryAddress?.city, orderAudit.deliveryAddress?.district, orderAudit.deliveryAddress?.state, orderAudit.deliveryAddress?.pincode].filter(Boolean).join(", ") || orderAudit.deliveryLocation?.formattedAddress || "Not recorded"}</p>
              <div className="mt-2 flex flex-wrap gap-2">{buyerPhone && <a className="inline-flex items-center gap-1 rounded-md border px-2 py-1 font-semibold text-emerald-700" href={`tel:${buyerPhone}`}><Phone className="h-3 w-3"/>Call buyer</a>}{buyerPhone && <a className="inline-flex items-center gap-1 rounded-md border px-2 py-1 font-semibold text-emerald-700" target="_blank" rel="noreferrer" href={`https://wa.me/${String(buyerPhone).replace(/\\D/g, "")}`}><MessageCircle className="h-3 w-3"/>WhatsApp</a>}{buyerEmail && <a className="rounded-md border px-2 py-1 font-semibold text-emerald-700" href={`mailto:${buyerEmail}`}>Email buyer</a>}</div>
            </div>
            <div className="rounded-lg border border-slate-200 p-3">
              <p className="mb-2 font-semibold text-slate-800">Payment & cash settlement</p>
              <div className="grid grid-cols-2 gap-2">
                <p>Method: <strong>{label(orderAudit.paymentMode || orderAudit.paymentMethod || "unknown")}</strong></p>
                <p>Status: <strong>{label(orderAudit.paymentStatus || "pending")}</strong></p>
                <p>Order total: <strong>{auditMoney(orderAudit.totalAmount)}</strong></p>
                <p>Paid: <strong className="text-emerald-700">{auditMoney(orderAudit.paidAmount)}</strong></p>
                <p>Online paid: <strong>{auditMoney(orderAudit.onlinePaidAmount)}</strong></p>
                <p>Cash collected: <strong>{auditMoney(orderAudit.cashCollectedAmount)}</strong></p>
                <p>Cash settled: <strong>{auditMoney(orderAudit.cashSettledAmount)}</strong></p>
                <p>Cash awaiting: <strong className="text-amber-700">{auditMoney(orderAudit.cashAwaitingSettlement)}</strong></p>
                <p>Buyer balance due: <strong>{auditMoney(orderAudit.amountDue)}</strong></p>
                <p>Gateway transaction: <strong>{orderAudit.gatewayPaymentId || orderAudit.paymentTransactionId || "Not recorded"}</strong></p>
              </div>
              <p className="mt-2 font-semibold">Online / payment transactions</p>
              {(orderAudit.paymentHistory || orderAudit.transactions || []).length ? (orderAudit.paymentHistory || orderAudit.transactions || []).map((entry:any,index:number)=><p key={index} className="border-t py-1">{auditDate(entry.paidAt || entry.createdAt || entry.timestamp)} · {label(entry.method || entry.type || entry.status || "payment")} · {auditMoney(entry.amount)} · Ref: {entry.paymentId || entry.transactionId || entry.reference || "—"}</p>) : <p className="text-slate-500">No transaction history recorded on this order.</p>}
              <p className="mt-2 font-semibold">Cash collection history</p>
              {(orderAudit.cashCollectionHistory || []).length ? orderAudit.cashCollectionHistory.map((entry:any,index:number)=><p key={index} className="border-t py-1">{auditDate(entry.collectedAt || entry.createdAt || entry.timestamp)} · {auditMoney(entry.amount)} · Partner: {entry.collectedByName || entry.collectedBy || "Not recorded"} · Receipt: {entry.receiptReference || "—"}</p>) : <p className="text-slate-500">No cash collections recorded.</p>}
              <p className="mt-2 font-semibold">Warehouse cash remittance history</p>
              {(orderAudit.cashSettlementHistory || []).length ? orderAudit.cashSettlementHistory.map((entry:any,index:number)=><p key={index} className="border-t py-1">{auditDate(entry.confirmedAt)} · {auditMoney(entry.amount)} · Confirmed by: {entry.confirmedByName || entry.confirmedBy || "Warehouse"} · {label(entry.status || "settled")}</p>) : <p className="text-slate-500">No warehouse remittance recorded.</p>}
            </div>
            <div className="rounded-lg border border-slate-200 p-3">
              <p className="mb-2 font-semibold text-slate-800">Delivery partner & recipient handover</p>
              <p>Partner: {orderAudit.finalDeliveryPartnerName || orderAudit.finalDeliveryPartner || "Not assigned"}</p>
              <p>Delivery started: {auditDate(orderAudit.finalDeliveryStartedAt)}</p>
              <p>Recipient name: <strong>{orderAudit.deliveryRecipientName || "Not recorded"}</strong></p>
              <p>Goods condition: {label(orderAudit.deliveryGoodsCondition || "not recorded")}</p>
              <p>Handover confirmed: {orderAudit.deliveryHandoverConfirmed ? "Yes" : "No"}</p>
              <p>Delivered at: {auditDate(orderAudit.deliveredAt)}</p>
              <p>Delivery proof: {orderAudit.deliveryProof || orderAudit.deliveryNotes || "Not recorded"}</p>
            </div>
            <div className="rounded-lg border border-slate-200 p-3">
              <p className="mb-2 font-semibold text-slate-800">Issues & complaints</p>
              {[(orderAudit.issues || []), (orderAudit.complaints || []), (orderAudit.disputes || []), (orderAudit.issueHistory || [])].flat().length ? [(orderAudit.issues || []), (orderAudit.complaints || []), (orderAudit.disputes || []), (orderAudit.issueHistory || [])].flat().map((issue:any,index:number)=><div key={issue.id || issue._id || index} className="border-t py-2">
                <div className="flex items-center justify-between gap-2"><p className="font-semibold">{label(issue.type || issue.category || issue.status || "Issue")}</p><Badge variant={issue.status === "resolved" ? "success" : "warning"}>{label(issue.status || "open")}</Badge></div>
                <p>{issue.description || issue.notes || issue.reason || "No description recorded"}</p>
                <p className="text-slate-500">{auditDate(issue.createdAt || issue.reportedAt)} · Reported by: {issue.reportedBy || "Not recorded"}</p>
                {issue.resolutionNotes && <p className="mt-1 rounded bg-emerald-50 p-2 text-emerald-800">Resolution: {issue.resolutionNotes} · {auditDate(issue.resolvedAt)}</p>}
                {issue.status !== "resolved" && issue.id && <div className="mt-2 space-y-2"><Input value={issueResolutionNotes[issue.id] || ""} onChange={e => setIssueResolutionNotes(old => ({...old,[issue.id]:e.target.value}))} placeholder="Warehouse investigation / resolution notes"/><Button size="sm" disabled={resolveIssueMutation.isPending || !String(issueResolutionNotes[issue.id] || "").trim()} onClick={() => resolveIssueMutation.mutate({orderId:selectedOrderId,issueId:String(issue.id),resolutionNotes:String(issueResolutionNotes[issue.id] || "").trim()})}>Mark resolved</Button></div>}
              </div>) : <p className="text-slate-500">No issue or complaint recorded against this order.</p>}
              <div className="mt-3 space-y-2 border-t pt-3">
                <p className="font-semibold text-slate-800">Record a new issue</p>
                <select className="h-9 w-full rounded-md border border-slate-300 bg-white px-2 text-xs" value={issueCategory} onChange={e => setIssueCategory(e.target.value)}>
                  <option value="payment_discrepancy">Payment discrepancy</option><option value="quantity_mismatch">Quantity mismatch</option><option value="quality_damage">Damaged / quality issue</option><option value="incorrect_product">Incorrect product</option><option value="delivery_delay">Delivery delay</option><option value="handover_dispute">Recipient / handover dispute</option><option value="cash_settlement">Cash settlement discrepancy</option><option value="other">Other</option>
                </select>
                <textarea className="min-h-20 w-full rounded-md border border-slate-300 p-2 text-xs" maxLength={2000} value={issueDescription} onChange={e => setIssueDescription(e.target.value)} placeholder="Describe the issue and what needs investigation…"/>
                <Button size="sm" disabled={issueMutation.isPending || !issueDescription.trim()} onClick={() => issueMutation.mutate({orderId:selectedOrderId,payload:{category:issueCategory,description:issueDescription.trim()}})}>Record issue</Button>
              </div>
            </div>
            <div className="rounded-lg border border-slate-200 p-3">
              <p className="mb-2 font-semibold text-slate-800">Order & fulfillment activity</p>
              <p>Created: {auditDate(orderAudit.createdAt)}</p>
              <p>Current status: {label(orderAudit.status)}</p>
              <p>Source warehouse: {orderAudit.sourceWarehouseName || "Not recorded"}</p>
              <p>Destination warehouse: {orderAudit.destinationWarehouseName || "Not recorded"}</p>
              <p>Transfer dispatched: {auditDate(orderAudit.transferDispatchedAt)}</p>
              <p>Destination received: {auditDate(orderAudit.destinationReceivedAt)}</p>
              <p>Completed: {auditDate(orderAudit.completedAt)}</p>
            </div>
          </div> : <p className="text-xs text-slate-500">Select an order to inspect its buyer, payment, handover and issue records.</p>}
        </section>}
        <div className="border-t border-slate-100 bg-slate-50/60 p-3"><div className="space-y-2">{[selectedOrder].filter(Boolean).map((o: any) => {
      const f = form(o.id);
      const teamId = String(f.pickupTeam || o.pickupTeam || "");
      const team = teams.find((t: any) => String(t.deliveryPartnerId || t.userId || t.id || t._id) === teamId);
      const vehicle = team ? [team.vehicleNumber, team.vehicleRegistrationNumber, team.registrationNumber, team.vehicleType].filter(Boolean).join(" · ") : (o.pickupVehicle || "");
      const orderName = o.orderNumber || `B2B-${o.id.slice(-6)}`;
      const recommendedRoute = routeRecommendations[o.id]?.fulfillmentRoute || o.fulfillmentRoute || "";
      const sourceWarehouse = routeRecommendations[o.id]?.sourceWarehouseName || o.sourceWarehouseName || "Source warehouse not recorded";
      const destinationWarehouse = recommendedRoute === "long_distance"
        ? (routeRecommendations[o.id]?.destinationWarehouseName || o.destinationWarehouseName || "Destination warehouse not identified")
        : recommendedRoute
          ? "Business (direct delivery)"
          : "Route not classified";
      const routeName = fulfillmentRouteLabel(recommendedRoute || o.fulfillmentRoute || "routing_required");
      const currentProcess = currentProcessLabel(o);
      return <Card key={o.id || orderName} className="overflow-hidden rounded-xl border-slate-200 shadow-none"><CardContent className="space-y-2 p-3">
        <div className="grid grid-cols-2 gap-2 text-sm">
          <div className="rounded-lg bg-white p-2"><p className="text-xs font-medium text-slate-500">Product & quantity</p><p className="mt-0.5 font-semibold text-slate-900">{productNameOf(o)} · {o.quantityKg ?? "—"} kg</p><p className="text-xs text-slate-500">Packed {o.packedQuantityKg ?? "—"} kg · Received {o.receivedQuantityKg ?? o.destinationReceivedQuantityKg ?? "—"} kg</p></div>
          <div className="rounded-lg bg-white p-2"><p className="text-xs font-medium text-slate-500">Business delivery</p><p className="mt-0.5 font-semibold text-slate-900">{o.deliveryDeadline || o.requiredDate || o.scheduledDeliveryDate ? new Date(o.deliveryDeadline || o.requiredDate || o.scheduledDeliveryDate).toLocaleDateString("en-IN") : "Date not set"}</p><p className="text-xs text-slate-500">{o.deliveryTimeSlot || "Time slot not set"}</p></div>
          <div className="rounded-lg bg-white p-2"><p className="text-xs font-medium text-slate-500">Farm & pickup</p><p className="mt-0.5 font-semibold text-slate-900">{farmNameOf(o)}</p><p className="text-xs text-slate-600">{o.farmerInfo?.farmLocation || o.farmLocation || o.farmerInfo?.city || o.farmCity || areaNameOf(o) || "Farm location unavailable"}</p><p className="text-xs text-slate-500">Pickup: {o.pickupDate ? new Date(o.pickupDate).toLocaleDateString("en-IN") : "Not scheduled"} · {o.pickupWindowStart || "18:00"}–{o.pickupWindowEnd || "23:59"}</p></div>
          <div className="rounded-lg bg-white p-2"><p className="text-xs font-medium text-slate-500">Business buyer</p><p className="mt-0.5 font-semibold text-slate-900">{businessNameOf(o)}</p><p className="text-xs text-slate-500">Order value: ₹{Number(o.totalAmount || 0).toFixed(2)}</p></div>
          <div className="col-span-2 rounded-lg bg-white p-2"><p className="text-xs font-medium text-slate-500">Delivery address</p><p className="mt-0.5 font-medium text-slate-900"><MapPin className="mr-1 inline h-3.5 w-3.5"/>{o.deliveryAddress || o.deliveryCity || o.deliveryLocation?.formattedAddress || "Address not available"}</p></div>
          <div className="col-span-2 rounded-lg bg-white p-2"><p className="text-xs font-medium text-slate-500">Transfer history · source to destination</p><p className="mt-0.5 font-semibold text-slate-900">{sourceWarehouse} → {destinationWarehouse}</p><p className="text-xs text-slate-600">Initial route (history only): {routeName}</p><p className="mt-1 text-xs font-semibold text-emerald-800">Current process: {currentProcess}</p><p className="text-xs text-slate-500">B2B order reference: {orderName}</p></div>
        </div>
        {o.pickupTeam && <p className="rounded-lg border border-emerald-200 bg-emerald-50 p-2 text-xs text-emerald-800">Pickup partner: {o.pickupTeamName || team?.name || "Assigned"} · Vehicle: {vehicle || "Registered vehicle"} · Status: {label(o.warehouseCollectionStatus || "team_assigned")}</p>}
        {o.status === "transfer_in_transit" && <div className="rounded-lg border border-blue-200 bg-blue-50 p-2 text-xs text-blue-950"><p className="font-semibold">{o.warehouseTransferSide === "source_outgoing" ? "Transfer sent from source warehouse" : o.warehouseTransferSide === "destination_incoming" ? "Transfer arriving at destination warehouse" : "Warehouse transfer in progress"}</p><p>From: {sourceWarehouse} · To: {destinationWarehouse}</p><p>Dispatched: {o.transferDispatchedAt ? new Date(o.transferDispatchedAt).toLocaleString("en-IN") : "Time not recorded"} · B2B order: {orderName}</p></div>}

        {view === "completed" ? <section className="space-y-2 rounded-xl border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-900">
          <h3 className="font-semibold"><CheckCircle2 className="mr-2 inline h-4 w-4"/>Completed workflow — read only</h3>
          <p>This order is archived and cannot be processed again from this page.</p>
          {o.destinationReceivedAt && <p>Destination warehouse receipt: {new Date(o.destinationReceivedAt).toLocaleString("en-IN")} · Quality: {label(o.destinationQualityCheck || "unknown")} · Received: {o.destinationReceivedQuantityKg ?? "—"} kg</p>}
          {o.deliveredAt && <p>Business delivery recorded: {new Date(o.deliveredAt).toLocaleString("en-IN")}</p>}
          {o.completedAt && <p>Completion recorded: {new Date(o.completedAt).toLocaleString("en-IN")}</p>}
        </section> : <>
        {o.status === "ready_for_pickup" && (o.pickupTeam ? <section className="space-y-3 rounded-xl border border-emerald-200 bg-emerald-50/60 p-4">
  <div className="flex flex-wrap items-center justify-between gap-2"><h3 className="font-semibold text-emerald-950"><CheckCircle2 className="mr-2 inline h-4 w-4"/>Farm pickup already assigned</h3><Badge className="border-emerald-200 bg-white text-emerald-800">Assignment synchronized</Badge></div>
  <div className="grid gap-2 sm:grid-cols-2"><div className="rounded-lg border border-emerald-100 bg-white p-3"><p className="text-xs text-slate-500">Pickup partner</p><p className="mt-1 font-semibold text-slate-900">{o.pickupTeamName || team?.name || o.pickupTeam}</p></div><div className="rounded-lg border border-emerald-100 bg-white p-3"><p className="text-xs text-slate-500">Vehicle</p><p className="mt-1 font-semibold text-slate-900">{o.pickupVehicle || vehicle || "Registered vehicle"}</p></div></div>
  <div className="rounded-lg border border-emerald-100 bg-white p-3"><p className="font-medium text-emerald-900">Next process: Awaiting farm collection</p><p className="mt-1 text-sm text-slate-600">This pickup was assigned from {o.pickupAssignmentSource === "pickup_routes" ? "Pickup Routes" : "B2B Pickup & Fulfillment"}. The assignment is shared between both pages. Do not assign another partner.</p></div>
</section> : <section className="space-y-2 rounded-lg border bg-white p-3">
  <h3 className="font-medium"><Truck className="mr-2 inline h-4 w-4"/>Farm pickup assignment</h3>
  <p className="text-sm text-slate-600">Select a registered approved pickup team. Vehicle details come from the team record; the same assignment will appear in Pickup Routes.</p>
  {teams.length ? <div className="grid gap-3 sm:grid-cols-2"><div><label className="mb-1 block text-sm font-medium">Approved pickup team</label><select className="h-10 w-full rounded-md border bg-white px-3 text-sm" value={String(f.pickupTeam || "")} onChange={e => setForm(o.id, { pickupTeam: e.target.value })}><option value="">Select registered team</option>{teams.map((t: any) => <option key={String(t.deliveryPartnerId || t.userId || t.id || t._id)} value={String(t.deliveryPartnerId || t.userId || t.id || t._id)}>{t.name || t.fullName || "Pickup team"}{t.vehicleType ? " · " + t.vehicleType : ""}{t.vehicleNumber ? " · " + t.vehicleNumber : ""}</option>)}</select></div><div><label className="mb-1 block text-sm font-medium">Registered vehicle</label><div className="flex min-h-10 items-center rounded-md border bg-white px-3 text-sm">{vehicle || "Select a team to view its vehicle"}</div></div></div> : <p className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">{teamsQuery.isError ? "Could not load the approved pickup-team roster." : "No approved pickup team with registered vehicle capacity is available. Configure one in Pickup Partners."}</p>}
  <Button disabled={mutation.isPending || !f.pickupTeam || !team || !vehicle} onClick={() => act(o.id, { action: "assign_pickup", pickupTeam: String(team.deliveryPartnerId || team.userId || team.user_id || team.id || team._id), vehicle, pickupTeamName: team.name || team.fullName || "Pickup team" })}>Confirm Pickup Assignment</Button>
</section>)}


        {o.cooperativeId && ["picked_up", "warehouse_received"].includes(String(o.status || "").toLowerCase()) && <section className="space-y-3 rounded-xl border border-violet-200 bg-violet-50/40 p-4">
          <div><h3 className="font-semibold text-violet-950">Cooperative farmer-wise receipt & quality</h3><p className="mt-1 text-sm text-violet-900">Record the actual quantity and inspection result for each farmer contribution. The combined B2B order total is not split automatically.</p></div>
          {cooperativeContributionsQuery.isLoading ? <p className="text-sm text-slate-600">Loading farmer contributions…</p> : cooperativeContributionsQuery.isError ? <p className="text-sm text-red-700">Could not load cooperative contributions. Refresh before receiving this order.</p> : (cooperativeContributionRows[o.id] || []).length === 0 ? <p className="text-sm text-slate-600">No farmer contribution allocations were found for this cooperative order. Verify its accepted B2B supply allocation before receipt.</p> : <div className="space-y-3">{(cooperativeContributionRows[o.id] || []).map((line: any) => {
            const key = o.id + ":" + line.id;
            const current = form(key);
            return <div key={line.id} className="rounded-lg border border-violet-100 bg-white p-3">
              <div className="flex flex-wrap items-start justify-between gap-2"><div><p className="font-semibold text-slate-900">{line.farmerName}</p><p className="text-xs text-slate-500">{line.productName} · Assigned {line.assignedQuantityKg} kg · Accepted {line.acceptedQuantityKg} kg</p></div><Badge>{label(line.qualityStatus)}</Badge></div>
              <div className="mt-3 grid gap-2 sm:grid-cols-[1fr_1fr_auto]">
                <div><label className="mb-1 block text-xs font-medium">Actual received (kg)</label><Input type="number" min="0" step="0.01" max={line.assignedQuantityKg} value={current.actualQuantityKg ?? String(line.actualQuantityKg ?? line.assignedQuantityKg)} onChange={e => setForm(key, { actualQuantityKg: e.target.value })}/></div>
                <div><label className="mb-1 block text-xs font-medium">Quality result</label><select className="h-10 w-full rounded-md border bg-white px-3 text-sm" value={current.qualityCheck || (line.qualityStatus === "passed" || line.qualityStatus === "failed" ? line.qualityStatus : "passed")} onChange={e => setForm(key, { qualityCheck: e.target.value })}><option value="passed">Passed</option><option value="failed">Failed</option></select></div>
                <div className="flex items-end"><Button size="sm" disabled={cooperativeContributionMutation.isPending || !(Number(current.actualQuantityKg ?? line.actualQuantityKg ?? line.assignedQuantityKg) >= 0) || Number(current.actualQuantityKg ?? line.actualQuantityKg ?? line.assignedQuantityKg) > Number(line.assignedQuantityKg)} onClick={() => cooperativeContributionMutation.mutate({ orderId: o.id, contributionId: line.id, payload: { actualQuantityKg: Number(current.actualQuantityKg ?? line.actualQuantityKg ?? line.assignedQuantityKg), qualityCheck: current.qualityCheck || (line.qualityStatus === "passed" || line.qualityStatus === "failed" ? line.qualityStatus : "passed"), notes: current.notes || "" } })}>Save farmer receipt</Button></div>
              </div>
              <Input className="mt-2" value={current.notes || line.notes || ""} onChange={e => setForm(key, { notes: e.target.value })} placeholder="Farmer-specific quality or shortage notes"/>
            </div>;
          })}</div>}
        </section>}
        {(!o.warehouseReceivedAt && !o.destinationReceivedAt && !o.receivedAtWarehouseId && !["warehouse_received", "transfer_in_transit", "destination_warehouse_received", "in_transit", "delivered", "completed"].includes(String(o.status || "").toLowerCase()) && (o.status === "picked_up" || ["warehouse_arrived", "arrived_warehouse", "departed_farm", "collected"].includes(String(o.warehouseFulfillmentStage || o.warehouseCollectionStatus || "").toLowerCase()))) && <section className="space-y-3 rounded-xl border bg-slate-50 p-4"><h3 className="font-medium"><PackageCheck className="mr-2 inline h-4 w-4"/>Warehouse receipt</h3><p className="text-sm text-slate-600">The pickup partner has collected this B2B order. Confirm the actual quantity received at this warehouse and the quality result here. This action updates the original B2B order; no separate Incoming Stock page is required for this workflow.</p><div className="grid gap-3 sm:grid-cols-2"><div><label className="mb-1 block text-sm font-medium">Actual received quantity (kg)</label><Input type="number" min="0.01" step="0.01" value={f.receivedQuantityKg ?? String(o.packedQuantityKg || o.quantityKg || "")} onChange={e => setForm(o.id, { receivedQuantityKg: e.target.value })}/></div><div><label className="mb-1 block text-sm font-medium">Quality inspection</label><select className="h-10 w-full rounded-md border bg-white px-3 text-sm" value={f.qualityCheck || "passed"} onChange={e => setForm(o.id, { qualityCheck: e.target.value })}><option value="passed">Passed</option><option value="failed">Failed</option></select></div></div><Input value={f.notes || ""} onChange={e => setForm(o.id, { notes: e.target.value })} placeholder="Receipt and inspection notes (optional)"/><Button disabled={mutation.isPending || !(Number(f.receivedQuantityKg ?? o.packedQuantityKg ?? o.quantityKg) > 0)} onClick={() => act(o.id, { action: "receive_stock", receivedQuantityKg: Number(f.receivedQuantityKg ?? o.packedQuantityKg ?? o.quantityKg), qualityCheck: f.qualityCheck || "passed", notes: f.notes })}><ClipboardCheck className="mr-2 h-4 w-4"/>Confirm Warehouse Receipt</Button></section>}

        {o.status === "warehouse_received" && !String(o.fulfillmentRoute || "").trim() && (
          <section className="space-y-3 rounded-xl border bg-slate-50 p-4">
            <h3 className="font-medium"><Warehouse className="mr-2 inline h-4 w-4" />Fulfillment routing</h3>
            {o.warehouseQualityCheck !== "passed" ? (
              <p className="text-sm text-red-700">Routing and dispatch are blocked until source warehouse quality is passed.</p>
            ) : (
              <>
                <div className="flex flex-wrap gap-2">
                  <Button variant={(routingMode[o.id] || "automatic") === "automatic" ? "default" : "outline"} onClick={() => setRoutingMode(prev => ({ ...prev, [o.id]: "automatic" }))}>Automatic routing</Button>
                  <Button variant={routingMode[o.id] === "manual" ? "default" : "outline"} onClick={() => setRoutingMode(prev => ({ ...prev, [o.id]: "manual" }))}>Choose route manually</Button>
                </div>
                {(routingMode[o.id] || "automatic") === "automatic" ? (
                  <div className="space-y-3">
                    <p className="text-sm text-slate-600">Automatic routing compares the source warehouse district with the business delivery district. The 15 km threshold is not used for B2B orders.</p>
                    {recommendationQuery.isLoading ? (
                      <p className="rounded-lg border bg-white p-3 text-sm">Calculating route…</p>
                    ) : recommendationQuery.isError ? (
                      <div className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
                        <p>{(recommendationQuery.error as any)?.message || "Automatic route lookup failed."}</p>
                        <Button variant="outline" onClick={() => recommendationQuery.refetch()}>Retry</Button>
                      </div>
                    ) : !routeRecommendations[o.id]?.available ? (
                      <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
                        <p>{routeRecommendations[o.id]?.reason || "Delivery address or warehouse details are missing."}</p>
                        <Button variant="outline" disabled={recommendationQuery.isFetching} onClick={() => recommendationQuery.refetch()}>Retry Automatic Route</Button>
                      </div>
                    ) : (
                      <section className="space-y-3 rounded-lg border border-emerald-200 bg-white p-3 text-sm text-slate-800">
                        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-2">
                          <div>
                            <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">Automatic route recommendation</p>
                            <p className="mt-0.5 text-base font-bold text-emerald-800">{label(routeRecommendations[o.id].fulfillmentRoute)}</p>
                          </div>
                          <Badge className="border-emerald-200 bg-emerald-50 text-emerald-800">District matched</Badge>
                        </div>
                        <div className="grid gap-2 sm:grid-cols-2">
                          <div className="rounded-md border bg-slate-50 p-2">
                            <p className="text-xs text-slate-500">Source warehouse</p>
                            <p className="font-semibold">{routeRecommendations[o.id].sourceWarehouseName || o.sourceWarehouseName || "Not recorded"}</p>
                            <p className="text-xs text-slate-600">District: {routeRecommendations[o.id].sourceDistrict || "Not configured"}</p>
                          </div>
                          <div className="rounded-md border bg-slate-50 p-2">
                            <p className="text-xs text-slate-500">{routeRecommendations[o.id].fulfillmentRoute === "long_distance" ? "Destination warehouse" : "Business delivery"}</p>
                            <p className="font-semibold">{routeRecommendations[o.id].fulfillmentRoute === "long_distance" ? (routeRecommendations[o.id].destinationWarehouseName || "No matching warehouse") : "Deliver directly to business"}</p>
                            <p className="text-xs text-slate-600">Business district: {routeRecommendations[o.id].businessDistrict || "Not recorded"}</p>
                          </div>
                        </div>
                        {routeRecommendations[o.id].destinationAvailableCapacityKg != null && <p className="rounded-md border p-2">Destination available capacity: <strong>{routeRecommendations[o.id].destinationAvailableCapacityKg} kg</strong></p>}
                        <p className="rounded-md bg-emerald-50 p-2 leading-relaxed text-emerald-950">{routeRecommendations[o.id].reason}</p>
                        <div className="rounded-md border bg-slate-50 p-3">
                          <h4 className="font-semibold">Order movement & next steps</h4>
                          {routeRecommendations[o.id].fulfillmentRoute === "long_distance" ? (
                            <p className="mt-1 text-sm">Source warehouse → Transfer partner → Destination warehouse → Final delivery partner → Business.</p>
                          ) : (
                            <p className="mt-1 text-sm">Source warehouse → Delivery partner → Business.</p>
                          )}
                        </div>
                        {routeRecommendations[o.id].schedulePlan && (
                          <div className="rounded-md border p-3">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <h4 className="font-semibold">Delivery timing & feasibility</h4>
                              <Badge>{routeRecommendations[o.id].schedulePlan.status === "feasible" ? "ON TIME" : String(routeRecommendations[o.id].schedulePlan.status || "REVIEW").replaceAll("_", " ").toUpperCase()}</Badge>
                            </div>
                            <div className="mt-2 grid gap-2 sm:grid-cols-2">
                              {routeRecommendations[o.id].schedulePlan.estimatedTransitHours != null && <p>Estimated transfer: <strong>{routeRecommendations[o.id].schedulePlan.estimatedTransitHours} hours</strong></p>}
                              {routeRecommendations[o.id].schedulePlan.estimatedArrivalAt && <p>Estimated destination arrival: <strong>{new Date(routeRecommendations[o.id].schedulePlan.estimatedArrivalAt).toLocaleString("en-IN")}</strong></p>}
                              {routeRecommendations[o.id].schedulePlan.deliveryDeadline && <p>Business deadline: <strong>{new Date(routeRecommendations[o.id].schedulePlan.deliveryDeadline).toLocaleString("en-IN")}</strong></p>}
                              {routeRecommendations[o.id].schedulePlan.transferDistanceKm != null && <p>Warehouse transfer distance: <strong>{routeRecommendations[o.id].schedulePlan.transferDistanceKm} km</strong></p>}
                              {routeRecommendations[o.id].schedulePlan.recommendedDispatchDate && <p>Target dispatch date: <strong>{routeRecommendations[o.id].schedulePlan.recommendedDispatchDate}</strong></p>}
                            </div>
                            <p className="mt-2 text-sm">{routeRecommendations[o.id].schedulePlan.reason}</p>
                            {routeRecommendations[o.id].fulfillmentRoute === "long_distance" && <p className="mt-2 rounded-md bg-blue-50 p-2 text-xs">This estimate is for arrival at the destination warehouse. The destination warehouse must still receive, inspect and arrange final delivery.</p>}
                          </div>
                        )}
                        <p className="text-xs text-slate-500">B2B routing uses district matching, not the 15 km local-delivery threshold.</p>
                      </section>
                    )}
                    <Button disabled={mutation.isPending || !routeRecommendations[o.id]?.available} onClick={() => act(o.id, { action: "set_fulfillment_route", fulfillmentRoute: routeRecommendations[o.id]?.fulfillmentRoute, destinationWarehouseId: routeRecommendations[o.id]?.destinationWarehouseId, estimatedTransferHours: f.estimatedTransferHours ? Number(f.estimatedTransferHours) : (routeRecommendations[o.id]?.schedulePlan?.estimatedTransitHours != null ? Number(routeRecommendations[o.id].schedulePlan.estimatedTransitHours) : undefined), transferDispatchCutoff: f.transferDispatchCutoff ? new Date(f.transferDispatchCutoff).toISOString() : undefined, notes: "Automatic district-based route confirmed for B2B business order." })}>Confirm District Route</Button>
                  </div>
                ) : (
                  <div className="space-y-3 rounded-lg border bg-white p-3">
                    <p className="text-sm text-slate-600">Choose the route manually if needed. Server-side validation uses district matching, warehouse status and available capacity; distance does not determine B2B routing.</p>
                    <div><label className="mb-1 block text-sm font-medium">Fulfillment route</label><select className="h-10 w-full rounded-md border bg-white px-3 text-sm" value={String(f.fulfillmentRoute || "")} onChange={e => { setForm(o.id, { fulfillmentRoute: e.target.value, destinationWarehouseId: "" }); if (e.target.value === "long_distance") setDestinationOrderId(o.id); else if (destinationOrderId === o.id) setDestinationOrderId(""); }}><option value="">Choose route</option><option value="nearby_single_farmer">Direct delivery — same district</option><option value="nearby_multi_farmer">Consolidation — multiple farmers</option><option value="long_distance">Warehouse transfer — different district</option></select></div>
                    {f.fulfillmentRoute === "long_distance" && <div className="space-y-2">{destinationOrderId !== o.id ? <Button variant="outline" onClick={() => setDestinationOrderId(o.id)}>Find warehouses in {routeRecommendations[o.id]?.businessDistrict || "delivery district"}</Button> : destinationQuery.isLoading || destinationQuery.isFetching ? <p className="rounded-md border bg-white p-2 text-sm text-slate-600">Finding active warehouses in {routeRecommendations[o.id]?.businessDistrict || "the business delivery district"} with enough available capacity…</p> : destinationQuery.isError ? <div className="rounded-md border border-red-200 bg-red-50 p-2 text-sm text-red-700"><p>{(destinationQuery.error as any)?.message || "Could not load destination warehouses."}</p><Button variant="outline" onClick={() => destinationQuery.refetch()}>Retry</Button></div> : destinationWarehouses.length > 0 ? <><label className="block text-sm font-medium">Destination warehouse in {destinationQuery.data?.data?.deliveryDistrict || routeRecommendations[o.id]?.businessDistrict || "business delivery district"}</label><select className="h-10 w-full rounded-md border bg-white px-3 text-sm" value={String(f.destinationWarehouseId || "")} onChange={e => setForm(o.id, { destinationWarehouseId: e.target.value })}><option value="">Select destination warehouse</option>{destinationWarehouses.map((w: any) => <option key={String(w.id)} value={String(w.id)}>{w.name} · {w.district || w.districtName || w.city || "District not recorded"} · {w.availableCapacityKg} kg available{w.distanceToBusinessKm != null ? ` · ${w.distanceToBusinessKm} km from business` : ""}</option>)}</select></> : <div className="rounded-md border border-amber-200 bg-amber-50 p-2 text-sm text-amber-900"><p>{destinationQuery.data?.data?.message || `No eligible active warehouse was found in ${destinationQuery.data?.data?.deliveryDistrict || routeRecommendations[o.id]?.businessDistrict || "the delivery district"} with enough capacity.`}</p><Button variant="outline" onClick={() => destinationQuery.refetch()}>Refresh warehouse list</Button></div>}</div>}
                    <Button disabled={mutation.isPending || !f.fulfillmentRoute || (f.fulfillmentRoute === "long_distance" && (!f.destinationWarehouseId || !destinationWarehouses.some((w: any) => String(w.id) === String(f.destinationWarehouseId))))} onClick={() => act(o.id, { action: "set_fulfillment_route", fulfillmentRoute: f.fulfillmentRoute, destinationWarehouseId: f.fulfillmentRoute === "long_distance" ? f.destinationWarehouseId : undefined, notes: "Manually selected fulfillment route." })}>Save Manual Route</Button>
                  </div>
                )}
                {o.fulfillmentRoute === "long_distance" && o.destinationWarehouseId && <section className="space-y-3 rounded-xl border border-blue-200 bg-blue-50 p-4"><h3 className="font-medium"><Truck className="mr-2 inline h-4 w-4"/>Inter-warehouse transfer dispatch</h3><p className="text-sm text-slate-700">Select a registered pickup/transfer team and its registered vehicle. Dispatch stays blocked until both are selected.</p><div><label className="mb-1 block text-sm font-medium">Registered transfer team</label><select className="h-10 w-full rounded-md border bg-white px-3 text-sm" value={String(f.transferTeam || "")} onChange={e => { const selected = teams.find((t: any) => String(t.deliveryPartnerId || t.userId || t.id || t._id) === e.target.value); setForm(o.id, { transferTeam: e.target.value, transferTeamName: selected?.name || selected?.fullName || "", transferVehicle: selected ? [selected.vehicleNumber, selected.vehicleRegistrationNumber, selected.registrationNumber, selected.vehicleType].filter(Boolean).join(" · ") : "" }); }}><option value="">Select registered transfer team</option>{teams.map((t: any) => <option key={String(t.deliveryPartnerId || t.userId || t.id || t._id)} value={String(t.deliveryPartnerId || t.userId || t.id || t._id)}>{t.name || t.fullName || "Transfer team"}{t.vehicleType ? ` · ${t.vehicleType}` : ""}{t.vehicleNumber ? ` · ${t.vehicleNumber}` : ""}</option>)}</select></div><div><label className="mb-1 block text-sm font-medium">Registered vehicle</label><div className="flex min-h-10 items-center rounded-md border bg-white px-3 text-sm">{f.transferVehicle || "Select a team to load its registered vehicle"}</div></div>{routeRecommendations[o.id]?.schedulePlan?.status === "urgent" && <p className="rounded-md border border-amber-300 bg-amber-50 p-2 text-sm text-amber-900">Urgent recovery: estimated arrival at the destination warehouse is after the business delivery deadline. Dispatch may proceed, but the destination warehouse must prioritize receipt, processing and final delivery. {routeRecommendations[o.id].schedulePlan.reason}</p>}{routeRecommendations[o.id]?.schedulePlan && routeRecommendations[o.id].schedulePlan.status === "needs_review" && <p className="rounded-md border border-amber-300 bg-amber-50 p-2 text-sm text-amber-900">Dispatch needs a valid delivery deadline and transfer-time estimate: {routeRecommendations[o.id].schedulePlan.reason}</p>}
                <Button disabled={mutation.isPending || !f.transferTeam || !f.transferVehicle || !["feasible", "urgent"].includes(routeRecommendations[o.id]?.schedulePlan?.status) || !teams.some((t: any) => String(t.deliveryPartnerId || t.userId || t.id || t._id) === String(f.transferTeam))} onClick={() => act(o.id, { action: "dispatch_to_destination", transferTeam: f.transferTeam, transferTeamName: f.transferTeamName, transferVehicle: f.transferVehicle, notes: f.notes || "Inter-warehouse transfer dispatched with assigned registered team." })}>Dispatch to Destination Warehouse</Button></section>}
                {o.fulfillmentRoute === "nearby_single_farmer" && <div className="space-y-3 rounded-lg border bg-white p-3"><p className="text-sm font-medium">Ready for direct delivery from source warehouse</p><label className="block text-sm font-medium">Registered delivery team</label><select className="h-10 w-full rounded-md border bg-white px-3 text-sm" value={String(f.deliveryPartner || o.finalDeliveryPartner || "")} onChange={e => setForm(o.id, { deliveryPartner: e.target.value })}><option value="">Select registered team</option>{teams.map((t: any) => <option key={String(t.deliveryPartnerId || t.id || t._id)} value={String(t.deliveryPartnerId || t.id || t._id)}>{t.name || t.fullName || "Delivery team"}{t.vehicleType ? ` · ${t.vehicleType}` : ""}{t.vehicleNumber ? ` · ${t.vehicleNumber}` : ""}</option>)}</select><Button disabled={mutation.isPending || !f.deliveryPartner || !teams.some((t: any) => [t.deliveryPartnerId, t.userId, t.user_id, t.id, t._id].filter((v: any) => v !== undefined && v !== null && v !== "").some((v: any) => String(v) === String(f.deliveryPartner)))} onClick={() => act(o.id, { action: "dispatch_to_buyer", deliveryPartner: f.deliveryPartner, notes: f.notes })}>Assign Delivery Team &amp; Dispatch</Button></div>}
                {o.fulfillmentRoute === "nearby_multi_farmer" && !o.consolidationCompletedAt && !["consolidated", "completed"].includes(normalizedStatus(o.consolidationStatus)) && <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">Consolidation is required. Receive and approve every farmer portion, then complete the group only from the dedicated Order Consolidation page. Final delivery remains blocked until that page records consolidation.<div className="mt-2"><a href="/warehouse/order-consolidation" className="inline-flex h-9 items-center justify-center rounded-md border border-emerald-300 bg-white px-3 text-sm font-semibold text-emerald-800 hover:bg-emerald-50">Open Order Consolidation <ArrowRight className="ml-2 h-4 w-4"/></a></div></div>}
              </>
            )}
          </section>
        )}

        {canonicalB2BStatus(o) === "transfer_in_transit" && o.transferPartnerStatus === "arrived_at_destination" && o.warehouseTransferSide === "destination_incoming" && <section className="space-y-3 rounded-xl border bg-slate-50 p-4"><h3 className="font-medium"><Warehouse className="mr-2 inline h-4 w-4"/>Destination warehouse receipt</h3>{String(o.sourceWarehouseId || "") === String(o.destinationWarehouseId || "") || !o.sourceWarehouseId || !o.destinationWarehouseId ? <div className="rounded-lg border border-red-300 bg-red-50 p-3 text-sm text-red-800"><p className="font-semibold">Invalid warehouse transfer — receipt blocked</p><p className="mt-1">Source and destination must be different, registered warehouses. This order currently shows source: {o.sourceWarehouseName || o.sourceWarehouseId || "missing"}; destination: {o.destinationWarehouseName || o.destinationWarehouseId || "missing"}. Do not confirm receipt until the actual dispatched destination is verified and the transfer record is corrected.</p></div> : <><div className="rounded-lg border border-blue-200 bg-blue-50 p-3 text-sm text-blue-900"><p className="font-medium">Receiving at: {o.destinationWarehouseName || o.destinationWarehouseId}</p><p>Dispatched from: {o.sourceWarehouseName || o.sourceWarehouseId}</p></div><div className="grid gap-3 sm:grid-cols-2"><div><label className="mb-1 block text-sm font-medium">Actual received quantity (kg)</label><Input type="number" min="0.01" step="0.01" value={f.receivedQuantityKg ?? String(o.receivedQuantityKg || o.quantityKg || "")} onChange={e => setForm(o.id, { receivedQuantityKg: e.target.value })}/></div><div><label className="mb-1 block text-sm font-medium">Quality inspection</label><select className="h-10 w-full rounded-md border bg-white px-3 text-sm" value={f.qualityCheck || "passed"} onChange={e => setForm(o.id, { qualityCheck: e.target.value })}><option value="passed">Passed</option><option value="failed">Failed</option></select></div></div><Input value={f.notes || ""} onChange={e => setForm(o.id, { notes: e.target.value })} placeholder="Destination receipt notes (optional)"/><Button disabled={mutation.isPending || !(Number(f.receivedQuantityKg ?? o.receivedQuantityKg ?? o.quantityKg) > 0)} onClick={() => act(o.id, { action: "receive_at_destination", receivedQuantityKg: Number(f.receivedQuantityKg ?? o.receivedQuantityKg ?? o.quantityKg), qualityCheck: f.qualityCheck || "passed", notes: f.notes })}>Confirm Destination Receipt</Button></>}</section>}

        {stageOf(o) === "consolidation" && <section className="space-y-3 rounded-xl border border-amber-200 bg-amber-50/70 p-4">
          <h3 className="font-semibold text-amber-950"><Package className="mr-2 inline h-4 w-4"/>Destination Consolidation · Next Process</h3>
          <p className="text-sm text-amber-900">This B2B order belongs to a multi-source consolidation group. Complete consolidation only from Warehouse → Order Consolidation after all portions have arrived and passed the destination quality checks. Do not verify or consolidate the portions again here.</p>
          <a href="/warehouse/order-consolidation" className="inline-flex h-10 items-center justify-center rounded-md bg-emerald-700 px-4 text-sm font-semibold text-white hover:bg-emerald-800">Open Order Consolidation <ArrowRight className="ml-2 h-4 w-4"/></a>
        </section>}
        {stageOf(o) === "ready_delivery" && <section className="space-y-3 rounded-xl border border-emerald-200 bg-emerald-50/60 p-4">
          <h3 className="font-semibold text-emerald-950"><CheckCircle2 className="mr-2 inline h-4 w-4"/>Ready for Business Delivery</h3>
          <p className="text-sm text-slate-700">Destination receipt and required consolidation are complete. Final delivery-team assignment, route planning and dispatch are handled in the separate Fulfillment &amp; Dispatch workspace.</p>
          <a href="/warehouse/fulfillment-dispatch" className="inline-flex h-10 items-center justify-center rounded-md bg-emerald-700 px-4 text-sm font-semibold text-white hover:bg-emerald-800">Open Fulfillment &amp; Dispatch <ArrowRight className="ml-2 h-4 w-4"/></a>
        </section>}

        {canonicalB2BStatus(o) === "in_transit" && <section className="space-y-2 rounded-lg border border-blue-200 bg-blue-50 p-4"><h3 className="font-medium text-blue-950"><Truck className="mr-2 inline h-4 w-4"/>Final delivery assigned</h3><p className="text-sm text-blue-900">Assigned delivery partner: {o.finalDeliveryPartnerName || o.finalDeliveryPartner || "Not recorded"}</p><p className="text-sm text-blue-900">This order is now with the delivery partner. The partner must start the delivery and confirm the business handover from Delivery Login → Pickup Routes → B2B Business Deliveries. Warehouse users can monitor the status here but cannot mark the order delivered.</p><Badge variant="outline" className="w-fit border-blue-300 bg-white text-blue-800">Awaiting delivery partner confirmation</Badge></section>}

        {(["at_risk", "needs_review", "urgent"].includes(routeRecommendations[o.id]?.schedulePlan?.status) || Boolean((routeRecommendations[o.id]?.schedulePlan?.deliveryDeadline || o.deliveryDeadline) && new Date(routeRecommendations[o.id]?.schedulePlan?.deliveryDeadline || o.deliveryDeadline).getTime() < Date.now())) && !["delivered", "completed", "cancelled"].includes(o.status) && <section className="space-y-3 rounded-xl border border-amber-300 bg-amber-50 p-4"><h3 className="font-semibold text-amber-950">Delivery deadline recovery</h3><p className="text-sm text-amber-900">The scheduled delivery deadline has passed or needs review. Contact the buyer to confirm a revised date and time before saving the new schedule.</p><div className="rounded-lg border border-amber-200 bg-white p-3"><div className="flex flex-wrap items-center justify-between gap-2"><div><p className="text-xs font-medium uppercase tracking-wide text-slate-500">Business buyer</p><p className="font-semibold text-slate-900">{businessNameOf(o)}</p><p className="text-sm text-slate-700">{o.businessInfo?.phone || o.businessPhone || o.businessContactPhone || "Buyer phone number not available"}</p></div>{(o.businessInfo?.phone || o.businessPhone || o.businessContactPhone) && <div className="flex flex-wrap gap-2"><a href={`tel:${String(o.businessInfo?.phone || o.businessPhone || o.businessContactPhone).replace(/[^+\\d]/g, "")}`} className="inline-flex h-9 items-center gap-2 rounded-md border border-emerald-300 bg-emerald-50 px-3 text-sm font-semibold text-emerald-800 hover:bg-emerald-100"><Phone className="h-4 w-4"/>Call buyer</a><Button type="button" disabled={whatsappMutation.isPending || !f.newDeliveryDeadline || !f.newDeliveryTimeSlot} onClick={() => whatsappMutation.mutate({ id: o.id, payload: { newDeliveryDeadline: f.newDeliveryDeadline, newDeliveryTimeSlot: f.newDeliveryTimeSlot, rescheduleReason: f.rescheduleReason || "" } })} className="inline-flex h-9 items-center gap-2 border border-green-300 bg-green-50 px-3 text-sm font-semibold text-green-800 hover:bg-green-100"><MessageCircle className="h-4 w-4"/>{whatsappMutation.isPending ? "Sending..." : "Send WhatsApp"}</Button></div>}</div><p className="text-xs text-slate-500">Click Send WhatsApp to send the schedule-confirmation message automatically through AgriConnect. A successful API response is recorded in order history; the buyer must still reply to confirm.</p></div><div className="grid gap-3 sm:grid-cols-2"><div><label className="mb-1 block text-sm font-medium">New delivery date</label><Input type="date" min={new Date().toISOString().slice(0, 10)} value={f.newDeliveryDeadline || ""} onChange={e => setForm(o.id, { newDeliveryDeadline: e.target.value })}/></div><div><label className="mb-1 block text-sm font-medium">New morning time slot</label><select className="h-10 w-full rounded-md border bg-white px-3 text-sm" value={f.newDeliveryTimeSlot || ""} onChange={e => setForm(o.id, { newDeliveryTimeSlot: e.target.value })}><option value="">Select agreed slot</option><option value="06:00-08:00">6:00–8:00 AM</option><option value="07:00-09:00">7:00–9:00 AM</option><option value="08:00-10:00">8:00–10:00 AM</option><option value="09:00-11:00">9:00–11:00 AM</option></select></div></div><div><label className="mb-1 block text-sm font-medium">Reason agreed with business</label><Input value={f.rescheduleReason || ""} onChange={e => setForm(o.id, { rescheduleReason: e.target.value })} placeholder="Explain the cutoff, transfer, or capacity issue"/></div><Button disabled={mutation.isPending || !f.newDeliveryDeadline || !f.newDeliveryTimeSlot || !String(f.rescheduleReason || "").trim()} onClick={() => act(o.id, { action: "reschedule_delivery", newDeliveryDeadline: f.newDeliveryDeadline, newDeliveryTimeSlot: f.newDeliveryTimeSlot, rescheduleReason: f.rescheduleReason })}>Save agreed schedule &amp; notify business</Button></section>}
         {["delivered", "completed"].includes(o.status) && <p className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-800">Business delivery recorded. Final status: {label(o.status)}.</p>}
        </>}
      </CardContent></Card>;
    })}</div></div>
      </aside>
    </div>}

  </div>;
}
