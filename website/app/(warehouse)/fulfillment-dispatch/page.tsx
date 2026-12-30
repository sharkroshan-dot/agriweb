"use client";

import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, ArrowDownToLine, ArrowLeftRight, ArrowRight, CheckCircle2, ChevronDown, ChevronRight, ClipboardCheck, Clock3, Filter, Info, Leaf, MapPin, MousePointer2, Package, RefreshCw, Route, Search, Truck, Warehouse } from "lucide-react";
import { Card, CardContent } from "../../components/ui/card";
import { Button } from "../../components/ui/button";
import { Badge } from "../../components/ui/badge";
import { Input } from "../../components/ui/input";
import { api } from "../../lib/api/client";
import {
  buildTransferSelectionRows,
  transferWarehouseGroupKey,
} from "../../lib/utils/warehouse-transfer-selection";

type Source = "farmer" | "warehouse";
type Stage = "to_receive" | "to_route" | "partner_assigned" | "in_transfer" | "to_dispatch" | "delivered" | "review";
type RouteKey = "nearby" | "same_district" | "inter_district" | "multi_warehouse" | "needs_location" | "route_review";

const ROUTES: { key: RouteKey; label: string; description: string }[] = [
  { key: "nearby", label: "Nearby Direct Delivery", description: "Within the configured nearby threshold; no warehouse transfer." },
  { key: "same_district", label: "Same-District Local Hub", description: "Same-district route through the designated local hub or warehouse, as required." },
  { key: "inter_district", label: "Inter-District Transfer", description: "Transfer to the destination district warehouse before final delivery." },
  { key: "multi_warehouse", label: "Multi-Warehouse Consolidation", description: "Order portions from multiple source warehouses must be consolidated." },
  { key: "route_review", label: "Route Review Required", description: "Route or operational prerequisites need staff review." },
  { key: "needs_location", label: "Needs Location Data", description: "Customer or warehouse location data is missing or incomplete." },
];

const norm = (value: any) => String(value ?? "").trim().toLowerCase().replace(/[\s_-]+/g, "_");
const routeOf = (item: any): RouteKey => {
  const correction = item.routeCorrection || item.route_correction || {};
  const deliveryAddress = item.deliveryAddress || item.shippingAddress || item.customerAddress || item.address || {};
  const nestedAddress = deliveryAddress.address && typeof deliveryAddress.address === "object"
    ? deliveryAddress.address : {};
  const location = deliveryAddress.location && typeof deliveryAddress.location === "object"
    ? deliveryAddress.location : {};
  const warehouse = item.currentWarehouse || item.assignedWarehouse || item.warehouse || {};
  const warehouseAddress = warehouse.address && typeof warehouse.address === "object"
    ? warehouse.address : {};

  const routeCandidates = [
    item.routeCategory, item.route?.category, item.route?.routeCategory,
    item.farmerFulfillmentRouteType, item.warehouseRouteCategory,
    item.deliveryPartnerRoute, item.deliveryRoute,
  ].map(norm);
  if (routeCandidates.some((candidate) => ["multi_warehouse", "consolidation"].includes(candidate))) {
    return "multi_warehouse";
  }

  // Compare explicit administrative districts only. City, town and locality
  // are not valid substitutes for a delivery district.
  const sourceDistrict = norm(
    item.routeOriginDistrict ||
    item.currentWarehouseDistrict ||
    item.dispatchOriginDistrict ||
    warehouse.district ||
    warehouse.districtName ||
    warehouseAddress.district ||
    warehouseAddress.districtName ||
    item.sourceDistrict ||
    item.sourceWarehouseDistrict
  ).replace(/_district$/, "");
  const destinationDistrict = norm(
    item.routeDestinationDistrict ||
    item.deliveryDistrict ||
    item.destinationDistrict ||
    item.customerDistrict ||
    correction.destinationDistrict ||
    deliveryAddress.district ||
    deliveryAddress.districtName ||
    deliveryAddress.district_name ||
    nestedAddress.district ||
    nestedAddress.districtName ||
    location.district ||
    item.shippingAddress?.district ||
    item.shippingAddress?.districtName ||
    item.customerAddress?.district
  ).replace(/_district$/, "");

  // A known mismatch always enters Inter-District Transfer, even when address
  // details or GPS still need correction.
  if (!sourceDistrict || !destinationDistrict) return "needs_location";
  if (sourceDistrict !== destinationDistrict) return "inter_district";
  if (item.routeDataComplete === false) return "needs_location";

  // A measured distance is valid only when its origin is the current warehouse.
  const currentWarehouseId = String(
    item.currentWarehouseId || warehouse._id || warehouse.id ||
    item.assignedWarehouseId || item.warehouseId || ""
  );
  const distanceWarehouseId = String(item.routeDistanceWarehouseId || "");
  if (!currentWarehouseId || !distanceWarehouseId || distanceWarehouseId !== currentWarehouseId) {
    return "needs_location";
  }

  const rawDistance = item.routeDistanceKm;
  const distanceValue = rawDistance === null || rawDistance === undefined || rawDistance === ""
    ? Number.NaN : Number(rawDistance);
  const distance = Number.isFinite(distanceValue) && distanceValue >= 0 && distanceValue <= 1000
    ? distanceValue : null;
  if (distance === null) return "needs_location";

  const thresholdValue = Number(item.nearbyThresholdKm || item.nearbyDeliveryThresholdKm || 15);
  const threshold = Number.isFinite(thresholdValue) && thresholdValue > 0 ? thresholdValue : 15;
  return distance <= threshold ? "nearby" : "same_district";
};

function farmerStage(item: any): Stage {
  const status = norm(
    item.transferLegStatus ||
    item.transferLeg?.status ||
    item.destinationTransferStatus ||
    item.transferStatus ||
    item.status ||
    item.fulfillmentStatus ||
    item.currentStage ||
    item.stage
  );
  const hasTransferPartner = Boolean(
    item.assignedTransferPartnerId ||
    item.assignedTransferPartnerUserId ||
    item.assignedDeliveryPartnerId ||
    item.assignedPartnerUserId ||
    item.transferLeg?.assignedDeliveryPartnerId ||
    item.transferLeg?.assignedPartnerUserId ||
    item.transferAssignedAt ||
    item.assignedPartnerName ||
    item.transferPartnerName
  );
  const hasDestinationTransfer = Boolean(
    routeOf(item) === "inter_district" ||
    item.destinationWarehouseId ||
    item.destinationTransferStatus ||
    item.transferLeg?.legType === "warehouse_to_destination_warehouse"
  );

  // A transfer leg's lifecycle always wins over generic order/outgoing status.
  if ([
    "destination_warehouse_in_transit", "destination_warehouse_transfer_in_transit",
    "in_transit", "started", "source_portion_in_transit", "consolidation_in_transit",
  ].includes(status)) return "in_transfer";
  if ([
    "destination_warehouse_arrived_pending_receipt", "arrived_at_destination", "arrived",
  ].includes(status)) {
    const receiptIsComplete = Boolean(item.physicalReceiptConfirmed) &&
      (Boolean(item.qualityApproved) || item.qualityCheckRequired === false);
    return receiptIsComplete ? "to_route" : "to_receive";
  }
  if ([
    "destination_warehouse_received", "received_at_destination", "received",
  ].includes(status)) return "to_route";

  // The API's computed stage is the authoritative warehouse workflow state.
  // Do not let an older generic order.status (for example "confirmed" or
  // "processing") override a completed receipt / verified packed transfer.
  const canonicalStage = norm(item.stage || item.warehouseFulfillmentStage);
  if ([
    "ready_for_dispatch", "ready_to_dispatch", "ready_for_route_classification",
    "ready_for_fulfillment_dispatch", "received_transfer", "quality_approved",
    "stored", "consolidated", "consolidation_portions_received",
    "hub_handoff_pending", "local_hub_ready",
  ].includes(canonicalStage)) return "to_route";

  if ([
    "destination_warehouse_transfer_assigned", "destination_warehouse_partner_assigned",
    "destination_warehouse_transfer_pending", "assigned", "partner_assigned",
  ].includes(status) || (hasTransferPartner && hasDestinationTransfer)) return "partner_assigned";
  if (["delivered", "completed"].includes(status)) return "delivered";
  // Warehouse label verification is the final receipt-side gate for already
  // packed Farmer Fulfillment orders. They enter route classification directly.
  if (
    item.labelVerification?.verified === true ||
    item.labelsVerified === true ||
    item.farmerFulfillmentLabelVerification?.verified === true ||
    ["ready_for_route_classification", "ready_for_fulfillment_dispatch"].includes(status)
  ) return "to_route";
  if ([
    "received_transfer", "quality_approved", "stored", "ready_for_dispatch",
    "ready_to_dispatch", "consolidated", "consolidation_portions_received",
    "hub_handoff_pending", "local_hub_ready",
  ].includes(status) || (item.physicalReceiptConfirmed && item.routeDataComplete && item.currentWarehouseRole !== "assigned")) return "to_route";
  if (["dispatched", "local_hub_ready", "ready_for_dispatch", "ready_to_dispatch"].includes(status)) return "to_dispatch";
  if (item.routeCategory === "needs_location") return "review";
  return "to_receive";
}

function warehouseStage(item: any): Stage {
  const allTransferStatuses = [
    item.warehouseFulfillmentStage,
    item.destinationTransferStatus,
    item.transferStatus,
    item.transferLegStatus,
    item.transferLeg?.status,
    item.status,
    item.orderStatus,
    item.fulfillmentStatus,
    item.currentStage,
    item.stage,
  ].map(norm).filter(Boolean);
  // The current destination receipt wins over a stale status from the
  // completed source-to-destination leg.
  if (allTransferStatuses.some((value) => [
    "destination_warehouse_received", "received_at_destination", "destination_received",
    "received_at_destination_warehouse",
  ].includes(value))) return "to_route";
  if (allTransferStatuses.some((value) => [
    "destination_warehouse_arrived_pending_receipt", "arrived_at_destination", "arrived",
  ].includes(value))) {
    const receiptIsComplete = Boolean(item.physicalReceiptConfirmed) &&
      (Boolean(item.qualityApproved) || item.qualityCheckRequired === false);
    return receiptIsComplete ? "to_route" : "to_receive";
  }
  const transferStatus = allTransferStatuses[0] || "";
  // Partner assignment requires a persisted partner identity. A timestamp or
  // display name left by an old/failed request is not proof of assignment.
  const partnerIdentity = String(
    item.assignedTransferPartnerId ||
    item.assignedDeliveryPartnerId ||
    item.transferLeg?.assignedDeliveryPartnerId ||
    item.transferTeamId ||
    ""
  ).trim();
  const hasTransferPartner = /^[a-f0-9]{24}$/i.test(partnerIdentity);
  const hasTransferStarted = Boolean(
    item.transferStartedAt ||
    item.startedAt ||
    item.partnerStartedAt ||
    item.transferLeg?.transferStartedAt ||
    item.transferLeg?.startedAt ||
    item.transferLeg?.partnerStartedAt
  );
  const hasDestinationTransfer = Boolean(
    routeOf(item) === "inter_district" ||
    item.destinationWarehouseId ||
    item.destinationTransferStatus ||
    item.transferLeg?.legType === "warehouse_to_destination_warehouse"
  );

  // "Dispatched" is not the same as "partner started the trip". Only a
  // persisted start timestamp plus a real partner identity means in transit.
  if ([
    "destination_warehouse_in_transit", "destination_warehouse_transfer_in_transit",
    "in_transit", "started", "local_hub_transfer_in_transit", "hub_transfer_in_transit",
  ].includes(transferStatus)) {
    if (hasTransferPartner && hasTransferStarted) return "in_transfer";
    if (hasTransferPartner) return "partner_assigned";
    return "to_route";
  }
  if ([
    "destination_warehouse_arrived_pending_receipt", "arrived_at_destination", "arrived",
    "hub_arrived_pending_receipt",
  ].includes(transferStatus)) return "to_receive";
  // Destination receipt completes the inter-warehouse leg. The order must now enter route classification at this warehouse before final dispatch.
  if (["destination_warehouse_received", "received_at_destination"].includes(transferStatus)) return "to_route";
  if (["received", "hub_received", "received_at_local_hub"].includes(transferStatus)) return "to_dispatch";
  if (["dispatched_to_local_hub"].includes(transferStatus)) {
    return hasTransferPartner ? "partner_assigned" : "to_route";
  }
  if ([
    "destination_warehouse_transfer_assigned", "destination_warehouse_partner_assigned",
    "destination_warehouse_transfer_pending", "local_hub_partner_assigned", "partner_assigned", "assigned",
  ].includes(transferStatus) || (hasTransferPartner && hasDestinationTransfer)) return "partner_assigned";

  const status = norm(item.status);
  if (["delivered", "completed"].includes(status)) return "delivered";
  if (status === "dispatched") return "to_dispatch";
  if (item.routeDataComplete === false || !item.routeCategory || ["needs_location", "route_review"].includes(norm(item.routeCategory))) return "review";
  if (["pending", "packed", "ready_for_dispatch"].includes(status)) return "to_route";
  return "to_dispatch";
}

const stageMeta: Record<Stage, { label: string; short: string }> = {
  to_receive: { label: "To Receive", short: "Awaiting physical receipt" },
  to_route: { label: "To Route", short: "Ready for route classification" },
  partner_assigned: { label: "Partner Assigned", short: "Transfer partner assigned; awaiting departure" },
  in_transfer: { label: "Dispatched / In Transit", short: "Partner has started the transfer journey" },
  to_dispatch: { label: "To Dispatch", short: "Ready for dispatch action" },
  delivered: { label: "Delivered", short: "Delivery completed" },
  review: { label: "Needs Review", short: "Resolve route or location issue" },
};

function warehouseName(item: any) {
  const configuredName =
    item.destinationWarehouseName ||
    item.destinationWarehouse?.name ||
    item.assignedDestinationWarehouseName ||
    item.consolidationWarehouseName;
  if (configuredName && String(configuredName).trim()) return String(configuredName).trim();

  const district = item.destinationWarehouseDistrict || item.destinationDistrict || item.deliveryDistrict || item.customerDistrict;
  const resolutionFailed = [
    "not_found_or_ambiguous",
    "missing",
    "unverified",
  ].includes(norm(item.destinationWarehouseResolutionStatus));

  // A delivery district is not a warehouse name. Do not label the district
  // itself as a warehouse when the database has no unique physical warehouse.
  if (resolutionFailed || !item.destinationWarehouseId) {
    return district ? `No warehouse configured for ${district}` : "Destination warehouse not assigned";
  }
  return "Destination warehouse not verified";
}

function readableOrderNumber(item: any, source: Source) {
  const candidates = [
    item.orderNumber,
    item.order?.orderNumber,
    item.sourceOrder?.orderNumber,
    item.source_order?.order_number,
    item.orderDetails?.orderNumber,
    item.order_number,
    item.referenceNumber,
    item.order?.order_number,
    item.sourceOrder?.order_number,
  ];
  const value = candidates.find((candidate) =>
    typeof candidate === "string" &&
    candidate.trim() &&
    !/^[a-f0-9]{24}$/i.test(candidate.trim()) &&
    !/^[a-f0-9-]{24,}$/i.test(candidate.trim())
  );
  if (value) return String(value).trim();

  // Keep database IDs for API operations, but never expose them as customer-
  // facing order references. Create a short, stable operational reference.
  const rawId = String(item.orderId || item.id || item._id || item.order?._id || item.order?.id || "");
  const suffix = rawId.replace(/[^a-z0-9]/gi, "").slice(-6).toUpperCase();
  return suffix ? `${source === "farmer" ? "FARM" : "WH"}-${suffix}` : source === "farmer" ? "Farmer fulfillment order" : "Warehouse fulfillment order";
}

function dispatchProductSummary(item: any) {
  const lines = Array.isArray(item.items) ? item.items : [];
  const names = lines
    .map((line: any) => String(line.productName || line.name || "").trim())
    .filter((name: string) => name && !["product", "order items"].includes(name.toLowerCase()));
  if (names.length) return [...new Set(names)].join(", ");
  const singleName = String(item.productName || "").trim();
  return singleName && singleName.toLowerCase() !== "product"
    ? singleName
    : "Product details unavailable";
}

function dispatchQuantitySummary(item: any) {
  const lines = Array.isArray(item.items) ? item.items : [];
  if (lines.length) {
    const totals = new Map<string, number>();
    for (const line of lines) {
      const quantity = Number(line.quantity ?? line.packedQuantity ?? line.allocatedQuantityKg);
      if (!Number.isFinite(quantity)) continue;
      const unit = String(line.unit || "").trim();
      totals.set(unit, (totals.get(unit) || 0) + quantity);
    }
    if (totals.size) {
      return [...totals.entries()]
        .map(([unit, quantity]) => `${Number(quantity.toFixed(3))} ${unit}`.trim())
        .join(" + ");
    }
  }
  if (item.totalQuantity != null) return String(item.totalQuantity);
  if (item.quantity != null) return String(item.quantity);
  return "—";
}

function dispatchOrderAddress(item: any): string {
  const value =
    item?.deliveryAddress ||
    item?.shippingAddress ||
    item?.customerAddress ||
    item?.deliveryDetails?.address ||
    item?.shippingDetails?.address ||
    item?.customer?.deliveryAddress ||
    item?.customer?.address ||
    item?.order?.deliveryAddress ||
    item?.order?.shippingAddress ||
    item?.address;
  if (typeof value === "string") return value.trim() || "Delivery address not provided";
  if (!value || typeof value !== "object") return "Delivery address not provided";

  const nested = value.address && typeof value.address === "object" ? value.address : {};
  const location = value.location && typeof value.location === "object" ? value.location : {};
  const parts = [
    value.addressLine1, value.addressLine2, value.houseNumber, value.street,
    typeof value.address === "string" ? value.address : "",
    value.landmark, value.locality, value.village, value.taluk, value.town,
    value.city, value.district || value.districtName, value.state,
    value.postalCode || value.pincode,
    nested.addressLine1, nested.addressLine2, nested.street, nested.landmark,
    nested.locality, nested.city, nested.district, nested.state, nested.postalCode,
    location.locality, location.city, location.district,
  ].map((part) => String(part || "").trim()).filter(Boolean);
  return [...new Set(parts)].join(", ") || "Delivery address not provided";
}

function dispatchOrderContact(item: any): string {
  const customer = item?.customer || item?.buyer || item?.user || {};
  const value =
    item?.customerPhone || item?.buyerPhone || item?.phoneNumber ||
    item?.mobileNumber || item?.contactNumber || item?.deliveryPhone ||
    item?.phone || customer.phoneNumber || customer.mobileNumber ||
    customer.phone || customer.mobile || item?.order?.customerPhone ||
    item?.order?.phoneNumber;
  return value ? String(value) : "Not provided";
}

function dispatchOrderDistance(item: any): string {
  const raw = item?.routeDistanceKm ?? item?.deliveryDistanceKm ?? item?.distanceKm;
  const value = raw === null || raw === undefined || raw === "" ? Number.NaN : Number(raw);
  return Number.isFinite(value) && value >= 0 && value <= 1000 ? `${value.toFixed(1)} km` : "Not calculated";
}

function normalizeFarmer(item: any) {
  const stage = farmerStage(item);
  return {
    ...item,
    id: String(item.id || item.orderId || item.orderNumber),
    orderId: String(item.orderId || item.id || ""),
    orderNumber: readableOrderNumber(item, "farmer"),
    source: "farmer" as Source,
    stage,
    route: routeOf(item),
    destinationGroup: warehouseName(item),
    customerName: item.customerName || item.buyerName || item.customer?.name || item.businessName || "Customer details unavailable",
    assignedPartnerName: item.assignedPartnerName || item.transferPartnerName || item.deliveryPartnerName || "",
    assignedPartnerVehicle: [item.transferVehicleNumber, item.transferVehicleType].filter(Boolean).join(" · "),
    buyerType: item.buyerType || item.customerType || "Buyer type unavailable",
    district: item.destinationDistrict || item.deliveryDistrict || item.customerDistrict || item.customer?.district || "Location unavailable",
    itemSummary: dispatchProductSummary(item),
    quantitySummary: dispatchQuantitySummary(item),
    currentStatus: item.status || item.fulfillmentStatus || item.currentStage || "Awaiting receipt",
  };
}

function normalizeWarehouse(item: any) {
  const stage = warehouseStage(item);
  return {
    ...item,
    // Fulfillment & Dispatch is order-centric. Outgoing stock may contain
    // one row per product, but those rows must render as one customer order.
    id: String(item.orderId || item.id || item.orderNumber),
    orderId: String(item.orderId || ""),
    orderNumber: readableOrderNumber(item, "warehouse"),
    source: "warehouse" as Source,
    stage,
    route: routeOf(item),
    destinationGroup: warehouseName(item),
    customerName: item.customerName || item.buyerName || item.customer?.name || "Customer details unavailable",
    assignedPartnerName: item.assignedPartnerName || item.transferPartnerName || item.deliveryPartnerName || "",
    assignedPartnerVehicle: [item.transferVehicleNumber, item.transferVehicleType].filter(Boolean).join(" · "),
    buyerType: item.buyerType || item.customerType || "Buyer type unavailable",
    district: item.destinationDistrict || item.deliveryDistrict || item.customerDistrict || "Location unavailable",
    itemSummary: dispatchProductSummary(item),
    quantitySummary: dispatchQuantitySummary(item),
    currentStatus: item.status || "Ready for route review",
  };
}

export default function FulfillmentDispatchPage() {
  const [search, setSearch] = useState("");
  const [activeStage, setActiveStage] = useState<Stage | "all">("all");
  const [activeRoute, setActiveRoute] = useState<RouteKey | "all">("all");
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  // The inspected row is independent from bulk selection. Keep a snapshot so
  // the Operation Panel remains stable while polling or filters change rows.
  const [inspectedOrderId, setInspectedOrderId] = useState<string | null>(null);
  const [inspectedOrderSnapshot, setInspectedOrderSnapshot] = useState<any | null>(null);
  // Keep selected order records even when route/search filters or polling change the visible rows.
  const [selectedOrderSnapshots, setSelectedOrderSnapshots] = useState<Record<string, any>>({});
  const [workflowFrame, setWorkflowFrame] = useState<{ href: string; title: string } | null>(null);
  const [nearbyAssignmentOpen, setNearbyAssignmentOpen] = useState(false);
  const [nearbyAssignmentRows, setNearbyAssignmentRows] = useState<any[]>([]);
  const [nearbyPartnerByOrderId, setNearbyPartnerByOrderId] = useState<Record<string, string>>({});
  const [nearbyAssignmentBusy, setNearbyAssignmentBusy] = useState(false);
  const [nearbyAssignmentError, setNearbyAssignmentError] = useState("");
  const [transferDialogOpen, setTransferDialogOpen] = useState(false);
  // Freeze the exact eligible selection when the assignment dialog opens.
  // Query polling can refresh the source rows while the dialog is open; the
  // assignment UI must not silently shrink or change its order set.
  const [transferDialogRows, setTransferDialogRows] = useState<any[]>([]);
  const [transferPartnerByDistrict, setTransferPartnerByDistrict] = useState<Record<string, string>>({});
  const [transferAssignmentSubmitting, setTransferAssignmentSubmitting] = useState(false);
  const [transferAssignmentError, setTransferAssignmentError] = useState("");
  const [sameDistrictWorkflowOpen, setSameDistrictWorkflowOpen] = useState(false);
  const [sameDistrictAutoResolveKey, setSameDistrictAutoResolveKey] = useState("");
  const [sameDistrictResolving, setSameDistrictResolving] = useState(false);
  const [sameDistrictGroups, setSameDistrictGroups] = useState<any[]>([]);
  const [sameDistrictUnresolved, setSameDistrictUnresolved] = useState<any[]>([]);
  const [sameDistrictHubOverrides, setSameDistrictHubOverrides] = useState<Record<string, string>>({});
  const [sameDistrictManualHubId, setSameDistrictManualHubId] = useState("");
  const [sameDistrictPartnerByHubId, setSameDistrictPartnerByHubId] = useState<Record<string, string>>({});
  const [sameDistrictSubmittingHubId, setSameDistrictSubmittingHubId] = useState<string | null>(null);
  const [sameDistrictAssignedHubIds, setSameDistrictAssignedHubIds] = useState<string[]>([]);
  const [sameDistrictAssignmentResults, setSameDistrictAssignmentResults] = useState<Record<string, string>>({});
  const [sameDistrictDispatchingHubId, setSameDistrictDispatchingHubId] = useState<string | null>(null);
  const [sameDistrictDispatchAuthorizedHubIds, setSameDistrictDispatchAuthorizedHubIds] = useState<string[]>([]);
  const [sameDistrictDispatchResults, setSameDistrictDispatchResults] = useState<Record<string, string>>({});
  const [sameDistrictError, setSameDistrictError] = useState("");
  const [sameDistrictSuccess, setSameDistrictSuccess] = useState("");
  const [activeSource, setActiveSource] = useState<Source | "all">("all");
  const [correctionAddress, setCorrectionAddress] = useState("");
  const [correctionLocality, setCorrectionLocality] = useState("");
  const [correctionDistrict, setCorrectionDistrict] = useState("");
  const [correctionSaving, setCorrectionSaving] = useState(false);
  const [correctionError, setCorrectionError] = useState("");
  const [correctionSuccess, setCorrectionSuccess] = useState("");
  const transferPartnersQuery = useQuery({
    queryKey: ["availableTransferPartners"],
    queryFn: () => api.get("/warehouse/me/warehouse-fulfillment-transfers/available-partners"),
    enabled: transferDialogOpen,
    staleTime: 30000,
  });
  const transferPartners = transferPartnersQuery.data?.data?.data || transferPartnersQuery.data?.data || [];
  const nearbyPartnersQuery = useQuery({
    queryKey: ["warehouseFinalDeliveryPartners"],
    queryFn: () => api.get("/warehouse/me/delivery-partners"),
    enabled: nearbyAssignmentOpen,
    staleTime: 15000,
  });
  const nearbyPartnerPayload = nearbyPartnersQuery.data?.data?.data || nearbyPartnersQuery.data?.data || {};
  const nearbyPartners = (nearbyPartnerPayload.members || []).filter((partner: any) =>
    partner.status === "approved" && partner.isVerified && partner.isAvailable
  );

  const farmerQuery = useQuery({
    queryKey: ["unifiedFarmerFulfillmentTransfers"],
    queryFn: () => api.get("/warehouse/me/farmer-fulfillment-transfers"),
    refetchInterval: 20000,
  });
  const outgoingQuery = useQuery({
    queryKey: ["unifiedWarehouseOutgoing"],
    queryFn: () => api.get("/warehouse/me/outgoing", { params: { limit: 100 } }),
    refetchInterval: 20000,
  });
  const consolidationQuery = useQuery({
    queryKey: ["unifiedFarmerConsolidations"],
    queryFn: () => api.get("/warehouse/me/farmer-fulfillment-consolidations"),
    refetchInterval: 30000,
  });

  const farmerRows = farmerQuery.data?.data?.transfers || farmerQuery.data?.transfers || [];
  const warehouseRows = outgoingQuery.data?.data?.outgoing || outgoingQuery.data?.outgoing || [];
  const orders = useMemo(() => {
    const farmer = farmerRows.map(normalizeFarmer);
    const warehouse = warehouseRows.map(normalizeWarehouse);
    const seen = new Set<string>();
    return [...farmer, ...warehouse].filter((row: any) => {
      const key = row.source + ":" + (row.id || row.orderNumber);
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  }, [farmerRows, warehouseRows]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return orders.filter((row: any) => {
      if (activeSource !== "all" && row.source !== activeSource) return false;
      if (activeStage !== "all" && row.stage !== activeStage) return false;
      if (activeRoute !== "all" && row.route !== activeRoute) return false;
      if (!q) return true;
      return [row.orderNumber, row.orderId, row.customerName, row.district, row.destinationGroup, row.itemSummary, row.currentStatus].some((v) => String(v || "").toLowerCase().includes(q));
    });
  }, [orders, search, activeStage, activeRoute, activeSource]);

  const inspectedOrder = inspectedOrderId
    ? orders.find((row: any) => row.source + ":" + row.id === inspectedOrderId) ||
      (inspectedOrderSnapshot && inspectedOrderSnapshot.source + ":" + inspectedOrderSnapshot.id === inspectedOrderId
        ? inspectedOrderSnapshot
        : null)
    : null;
  // Treat the inspected row as the active single-order selection when no
  // checkbox selection exists. This keeps the operation panel, route workflow,
  // selected count and automatic Local Hub resolver on the same source of truth.
  const selectedRows = selectedIds.length
    ? selectedIds.map((key) => orders.find((row: any) => row.source + ":" + row.id === key) || selectedOrderSnapshots[key]).filter(Boolean)
    : inspectedOrder ? [inspectedOrder] : [];
  useEffect(() => {
    if (!inspectedOrderId) return;
    const refreshedOrder = orders.find((row: any) => row.source + ":" + row.id === inspectedOrderId);
    if (refreshedOrder) setInspectedOrderSnapshot(refreshedOrder);
  }, [orders, inspectedOrderId]);
  // Selecting an order for inspection must also activate its workflow in the
  // Operation Panel. This is especially important for Farmer Fulfillment rows:
  // the details panel used to show a preview while the route actions remained
  // disabled until the separate checkbox was clicked.
  useEffect(() => {
    if (!inspectedOrderId || !inspectedOrder) return;
    const key = inspectedOrder.source + ":" + inspectedOrder.id;
    setSelectedIds((current) => current.includes(key) ? current : [...current, key]);
    setSelectedOrderSnapshots((current) => current[key] ? current : { ...current, [key]: inspectedOrder });
  }, [inspectedOrderId, inspectedOrder]);
  useEffect(() => {
    if (!orders.length || !selectedIds.length) return;
    setSelectedOrderSnapshots((current) => {
      const next = { ...current };
      let changed = false;
      for (const row of orders) {
        const key = row.source + ":" + row.id;
        if (selectedIds.includes(key)) {
          next[key] = row;
          changed = true;
        }
      }
      return changed ? next : current;
    });
  }, [orders, selectedIds]);
  const correctionTarget = selectedRows.length === 1 && selectedRows[0].route === "route_review" ? selectedRows[0] : null;
  useEffect(() => {
    if (!correctionTarget) {
      setCorrectionError("");
      setCorrectionSuccess("");
      return;
    }
    const address = correctionTarget.deliveryAddress || correctionTarget.shippingAddress || correctionTarget.customerAddress || {};
    setCorrectionAddress(typeof address === "string" ? address : [
      address.addressLine1, address.addressLine2, address.street, address.address
    ].filter(Boolean).join(", "));
    setCorrectionLocality(String(address.locality || address.village || address.town || address.city || correctionTarget.deliveryLocality || ""));
    setCorrectionDistrict(String(address.district || address.districtName || correctionTarget.deliveryDistrict || correctionTarget.destinationDistrict || correctionTarget.customerDistrict || ""));
    setCorrectionError("");
    setCorrectionSuccess("");
  }, [correctionTarget?.id]);
  const saveRouteCorrection = async () => {
    if (!correctionTarget?.orderId) {
      setCorrectionError("The selected order is missing its database order ID. Refresh and try again.");
      return;
    }
    if (correctionAddress.trim().length < 5) {
      setCorrectionError("Customer Delivery Address must contain at least 5 characters. Enter the house number, street / area and a nearby landmark; a single character or house number alone is not a complete delivery address.");
      return;
    }
    if (correctionLocality.trim().length < 2) {
      setCorrectionError("Delivery Locality / City must contain at least 2 characters.");
      return;
    }
    if (correctionDistrict.trim().length < 2) {
      setCorrectionError("Delivery District must contain at least 2 characters.");
      return;
    }
    setCorrectionSaving(true);
    setCorrectionError("");
    setCorrectionSuccess("");
    try {
      await api.put(`/warehouse/me/orders/${encodeURIComponent(correctionTarget.orderId)}/route-correction`, {
        deliveryAddress: correctionAddress.trim(),
        deliveryLocality: correctionLocality.trim(),
        deliveryDistrict: correctionDistrict.trim(),
      });
      const [farmerRefresh, outgoingRefresh] = await Promise.all([
        farmerQuery.refetch(),
        outgoingQuery.refetch(),
      ]);
      const refreshedFarmerRows = farmerRefresh.data?.data?.transfers || farmerRefresh.data?.transfers || [];
      const refreshedWarehouseRows = outgoingRefresh.data?.data?.outgoing || outgoingRefresh.data?.outgoing || [];
      const refreshedOrder = [...refreshedFarmerRows, ...refreshedWarehouseRows].find((row: any) =>
        String(row.orderId || row.id || "") === String(correctionTarget.orderId)
      );
      if (!refreshedOrder || ["route_review", "needs_location"].includes(routeOf(refreshedOrder))) {
        setCorrectionError(
          "The address was saved, but the refreshed route is still unresolved. Check the saved customer district and this warehouse's registered district in Warehouse Settings. Dispatch remains blocked until the route is verified."
        );
        return;
      }
      setSelectedIds((current) => current.filter((id) =>
        id !== correctionTarget.source + ":" + correctionTarget.id
      ));
      setSelectedOrderSnapshots((current) => { const next = { ...current }; delete next[correctionTarget.source + ":" + correctionTarget.id]; return next; });
      setCorrectionSuccess("Delivery details saved and verified. The order has been moved to its route workflow.");
    } catch (error: any) {
      // The API's global validation handler wraps Pydantic errors as:
      // { error: { message: "Validation failed", details: [{ field, message, type }] } }.
      // Read that envelope first; response.data.detail is not populated for this shape.
      const responseData = error?.response?.data || {};
      const apiError = responseData.error && typeof responseData.error === "object" ? responseData.error : {};
      const validationDetails = Array.isArray(apiError.details)
        ? apiError.details
        : Array.isArray(responseData.details)
          ? responseData.details
          : Array.isArray(responseData.detail)
            ? responseData.detail
            : [];
      const humanizeValidation = (item: any) => {
        const rawField = String(item?.field || (Array.isArray(item?.loc) ? item.loc[item.loc.length - 1] : "") || "");
        const field = rawField.split(".").pop();
        const rawType = String(item?.type || "");
        const rawMessage = String(item?.message || item?.msg || "").toLowerCase();
        if (field === "deliveryAddress" && (rawType.includes("too_short") || rawMessage.includes("at least 5") || rawMessage.includes("too short"))) {
          return "Please enter the complete customer delivery address, including the house number and street or area. A single digit or short name is not enough.";
        }
        if (field === "deliveryLocality") {
          return "Please enter the customer's full locality or city name.";
        }
        if (field === "deliveryDistrict") {
          return "Please enter the full delivery district name.";
        }
        if (field === "deliveryAddress") {
          return "Please check the customer delivery address and enter a complete address.";
        }
        return "Some delivery details are missing or incorrect. Please check the address, locality and district.";
      };
      if (validationDetails.length) {
        setCorrectionError([...new Set(validationDetails.map(humanizeValidation))].join(" "));
      } else {
        const detail = responseData.detail;
        const rawMessage =
          (typeof apiError.message === "string" ? apiError.message : "") ||
          (typeof responseData.message === "string" ? responseData.message : "") ||
          (typeof detail === "string" ? detail : "") ||
          (typeof detail?.message === "string" ? detail.message : "") ||
          (typeof error?.message === "string" ? error.message : "");
        const normalized = rawMessage.toLowerCase();
        if (normalized.includes("string should have at least 5 characters") || normalized.includes("at least 5 characters") || normalized.includes("string_too_short")) {
          setCorrectionError("Please enter the complete customer delivery address, including the house number and street or area. A single digit or short name is not enough.");
        } else if (normalized.includes("validation failed")) {
          setCorrectionError("Some delivery details are missing or incorrect. Please check the customer address, locality and district.");
        } else {
          setCorrectionError("We could not save the delivery details. Please check the information and try again.");
        }
      }
    } finally {
      setCorrectionSaving(false);
    }
  };
  const stageCounts = useMemo(() => Object.fromEntries((Object.keys(stageMeta) as Stage[]).map((stage) => [stage, orders.filter((row: any) => row.stage === stage).length])) as Record<Stage, number>, [orders]);
  const farmerOrderCount = orders.filter((row: any) => row.source === "farmer").length;
  const warehouseOrderCount = orders.filter((row: any) => row.source === "warehouse").length;
  const farmerShare = orders.length ? Math.round((farmerOrderCount / orders.length) * 100) : 0;
  const warehouseShare = orders.length ? Math.round((warehouseOrderCount / orders.length) * 100) : 0;
  const routeCounts = useMemo(() => Object.fromEntries(ROUTES.map((route) => [route.key, orders.filter((row: any) => row.route === route.key).length])) as Record<RouteKey, number>, [orders]);
  const toggleOrder = (key: string, checked: boolean, row?: any) => {
    setSelectedIds((current) => checked ? [...new Set([...current, key])] : current.filter((id) => id !== key));
    setSelectedOrderSnapshots((current) => {
      if (!checked) { const next = { ...current }; delete next[key]; return next; }
      return row ? { ...current, [key]: row } : current;
    });
  };
  const toggleAllVisible = (checked: boolean) => {
    const visibleKeys = filtered.map((row: any) => row.source + ":" + row.id);
    setSelectedIds((current) => checked ? [...new Set([...current, ...visibleKeys])] : current.filter((id) => !visibleKeys.includes(id)));
    setSelectedOrderSnapshots((current) => {
      const next = { ...current };
      if (checked) filtered.forEach((row: any) => { next[row.source + ":" + row.id] = row; });
      else visibleKeys.forEach((key) => { delete next[key]; });
      return next;
    });
  };
  const routeOperations: Record<RouteKey, { title: string; intro: string; steps: string[]; farmerHref: string; warehouseHref: string; farmerAction: string; warehouseAction: string; actionHint: string; extraHref?: string; extraLabel?: string }> = {
    nearby: { title: "Nearby Direct Delivery", intro: "Direct customer delivery. No inter-warehouse transfer or local-hub handoff is required.", steps: ["Confirm the verified warehouse-to-customer distance is within the nearby limit", "Choose an eligible delivery partner and vehicle", "Assign the delivery job and start the trip", "Track the delivery and confirm customer handover"], farmerHref: "/warehouse/farmer-fulfillment", warehouseHref: "/outgoing", farmerAction: "Continue Farmer Direct Delivery", warehouseAction: "Assign Delivery Partner", actionHint: "Use the direct-delivery workflow. Do not create a warehouse transfer." },
    same_district: { title: "Same-District Delivery", intro: "Deliver within the same district using the configured local hub when the route requires it.", steps: ["Verify the destination district and assigned local hub", "Plan the source warehouse to local-hub route", "Assign a pickup / transfer team and confirm hub handover", "Assign the final-mile delivery partner and confirm delivery"], farmerHref: "/warehouse/farmer-fulfillment", warehouseHref: "/outgoing", farmerAction: "Continue Same-District Farmer Process", warehouseAction: "Plan Local-Hub Transfer", actionHint: "Complete the local-hub handoff before final-mile delivery whenever this route requires a hub." },
    inter_district: { title: "Inter-District Warehouse Transfer", intro: "Transfer the order to the destination-district warehouse before arranging final delivery.", steps: ["Verify the destination district and its assigned warehouse", "Assign a transfer team and dispatch from the source warehouse", "Track the transfer and confirm receipt at the destination warehouse", "Assign the final delivery partner after destination receipt"], farmerHref: "/warehouse/farmer-fulfillment", warehouseHref: "/outgoing", farmerAction: "Continue Farmer Warehouse Transfer", warehouseAction: "Assign Inter-District Transfer", actionHint: "Final delivery must remain unavailable until the destination warehouse confirms receipt." },
    multi_warehouse: { title: "Multi-Warehouse Consolidation", intro: "Collect all portions from their source warehouses and reconcile them at the consolidation warehouse.", steps: ["Review each source warehouse portion and quantity", "Assign / track transfers for every portion", "Confirm all portions are received and reconcile quantities", "Complete consolidation, then continue to hub or final delivery"], farmerHref: "/warehouse/farmer-fulfillment", warehouseHref: "/outgoing", farmerAction: "Continue Farmer Consolidation Process", warehouseAction: "Open Consolidation Workspace", actionHint: "Do not dispatch the complete customer order until every required portion is received and consolidated.", extraHref: "/warehouse/consolidation", extraLabel: "Open Consolidation Workspace" },
    needs_location: { title: "Needs Location Data", intro: "This route cannot be processed until the customer or warehouse location is corrected.", steps: ["Review the customer delivery address", "Verify source and destination warehouse locations", "Correct missing district / address / GPS information", "Refresh route classification before assigning transfer or delivery"], farmerHref: "/warehouse/farmer-fulfillment", warehouseHref: "/outgoing", farmerAction: "Review Farmer Order Location", warehouseAction: "Review Warehouse Order Location", actionHint: "Transfer and delivery actions are blocked until the required location data is complete." },
    route_review: { title: "Route Review Required", intro: "Operational route prerequisites need review before this order can be transferred or delivered.", steps: ["Review the route classification and verified distance", "Confirm the correct destination warehouse or local hub", "Resolve route configuration or assignment issues", "Refresh the order and continue with its newly approved route"], farmerHref: "/warehouse/farmer-fulfillment", warehouseHref: "/outgoing", farmerAction: "Review Farmer Fulfillment Route", warehouseAction: "Review Warehouse Delivery Route", actionHint: "Do not dispatch an order while route review is pending." },
  };
  const selectedRouteKeys = [...new Set(selectedRows.map((row: any) => row.route))] as RouteKey[];
  const selectedSources = [...new Set(selectedRows.map((row: any) => row.source))] as Source[];
  const selectedRouteKey = selectedRouteKeys.length === 1 ? selectedRouteKeys[0] : null;
  // The inspected row is a valid single-order workflow context while checkbox selection hydrates.
  const operationRows = selectedRows.length ? selectedRows : inspectedOrder ? [inspectedOrder] : [];
  const operationRouteKeys = [...new Set(operationRows.map((row: any) => row.route))] as RouteKey[];
  const operationSources = [...new Set(operationRows.map((row: any) => row.source))] as Source[];
  const operationStages = [...new Set(operationRows.map((row: any) => row.stage))] as Stage[];
  const operationRouteKey = operationRouteKeys.length === 1 ? operationRouteKeys[0] : null;
  const selectedSource = selectedSources.length === 1 ? selectedSources[0] : null;
  const selectedRouteConfig = selectedRouteKey ? routeOperations[selectedRouteKey] : null;
  const selectedDestinations = [...new Set(selectedRows.map((row: any) => row.destinationGroup).filter((value: string) => value && value !== "Destination not assigned"))];
  const quantityParts = selectedRows.map((row: any) => String(row.quantitySummary || "").trim().match(/^([\d,.]+)\s*(.*)$/));
  const quantityUnits = [...new Set(quantityParts.filter(Boolean).map((part: any) => String(part[2] || "").trim()).filter(Boolean))];
  const totalQuantity = quantityParts.length && quantityParts.every(Boolean) && quantityUnits.length <= 1
    ? `${quantityParts.reduce((sum: number, part: any) => sum + Number(String(part[1]).replace(/,/g, "")), 0).toLocaleString()} ${quantityUnits[0] || ""}`.trim()
    : "See individual orders";
  const selectedStages = [...new Set(selectedRows.map((row: any) => row.stage))] as Stage[];
  const selectedStatus = selectedStages.length === 1 ? stageMeta[selectedStages[0]].label : selectedStages.length ? "Mixed statuses" : "No selection";
  const nextOperation = !selectedRows.length ? "Select orders to see the next operation" : selectedStages.length !== 1 ? "Selected orders have different workflow stages" : selectedStages[0] === "to_receive" ? "Confirm physical receipt at the destination" : selectedStages[0] === "partner_assigned" ? "Partner is assigned; wait for departure and track the transfer" : selectedStages[0] === "in_transfer" ? (selectedRouteKey === "same_district" ? "Waiting for the Local Hub to confirm physical receipt" : "Track transfer and confirm destination receipt") : selectedStages[0] === "to_dispatch" ? (selectedRouteKey === "same_district" ? "Local Hub has received the order; publish final delivery from the hub" : "Assign delivery partner and dispatch") : selectedStages[0] === "delivered" ? "Delivery completed" : selectedStages[0] === "review" ? "Resolve route prerequisites" : selectedRouteKey === "nearby" ? "Assign delivery partner" : selectedRouteKey === "same_district" ? "Confirm destination Local Hub and dispatch" : selectedRouteKey === "inter_district" ? "Dispatch to destination warehouse" : selectedRouteKey === "multi_warehouse" ? "Complete warehouse consolidation" : "Review route details";
  const blockedSelection = selectedRows.some((row: any) => row.route === "needs_location" || row.route === "route_review");
  const completedSelection = selectedRows.some((row: any) => row.stage === "delivered");
  const pendingReceiptSelection = selectedRows.some((row: any) => row.stage === "to_receive");
  // Farmer and warehouse orders use the same Local Hub transfer endpoint
  // after receipt, so mixed source types are valid in a same-district batch.
  const sourceCompatible = selectedSources.length === 1 || selectedRouteKey === "same_district" || selectedRouteKey === "inter_district";
  const canProcessSelection = selectedRows.length > 0 && selectedRouteKeys.length === 1 && sourceCompatible && selectedStages.length === 1 && !blockedSelection && !completedSelection && !pendingReceiptSelection;
  const openSameDistrictTransfer = async (selection: any | any[], hubOverrides: Record<string, string> = {}) => {
    const rows = (Array.isArray(selection) ? selection : [selection]).filter(Boolean);
    const uniqueRows = Array.from(new Map(rows.map((row: any) => [String(row.source) + ":" + String(row.id), row])).values());
    const orderIds = uniqueRows.map((row: any) => String(row.orderId || "").trim());
    if (!uniqueRows.length || orderIds.some((id: string) => !/^[a-f0-9]{24}$/i.test(id))) {
      setSameDistrictError("One or more selected orders is missing its customer order reference. Refresh and select the orders again.");
      setSameDistrictWorkflowOpen(true);
      return;
    }
    const snapshots = Object.fromEntries(uniqueRows.map((row: any) => [String(row.source) + ":" + String(row.id), row]));
    setSelectedIds(Object.keys(snapshots));
    setSelectedOrderSnapshots(snapshots);
    setSameDistrictWorkflowOpen(true);
    setSameDistrictResolving(true);
    setSameDistrictGroups([]);
    setSameDistrictUnresolved([]);
    setSameDistrictHubOverrides(hubOverrides);
    setSameDistrictPartnerByHubId({});
    setSameDistrictAssignedHubIds([]);
    setSameDistrictAssignmentResults({});
    setSameDistrictDispatchingHubId(null);
    setSameDistrictDispatchAuthorizedHubIds([]);
    setSameDistrictDispatchResults({});
    setSameDistrictError("");
    setSameDistrictSuccess("");
    try {
      const response = await api.post("/warehouse/me/local-hubs/resolve-selection", { orderIds, hubOverrides });
      if (response?.data?.success === false) throw new Error(response?.data?.message || "Automatic Local Hub matching failed.");
      const payload = response?.data?.data || response?.data || {};
      setSameDistrictGroups(Array.isArray(payload.groups) ? payload.groups : []);
      setSameDistrictUnresolved(Array.isArray(payload.unresolvedOrders) ? payload.unresolvedOrders : []);
      if (!Array.isArray(payload.groups) || payload.groups.length === 0) {
        setSameDistrictError("No eligible Local Hub could be matched. Review the unresolved orders below.");
      } else {
        const count = Number(payload.matchedOrderCount || 0);
        const groupCount = payload.groups.length;
        setSameDistrictSuccess(count + " order(s) automatically matched to " + groupCount + " Local Hub group(s). Choose an approved pickup partner for each group.");
      }
    } catch (error: any) {
      const body = error?.response?.data || {};
      const detail = body.detail;
      setSameDistrictError(typeof detail === "string" ? detail : detail?.message || body.message || error?.message || "Could not automatically match selected orders to Local Hubs.");
    } finally {
      setSameDistrictResolving(false);
    }
  };
  // Open the Local Hub workflow directly in the right Operation Panel as soon
  // as a Same-District order is selected. The warehouse user should not need
  // to click a separate process button just to see the automatic/manual hub UI.
  const sameDistrictSelectionKey =
    operationRouteKey === "same_district" &&
    operationStages.length === 1 &&
    ["to_route", "to_dispatch"].includes(operationStages[0]) &&
    operationRows.length > 0
      ? operationRows.map((row: any) => String(row.source) + ":" + String(row.id)).sort().join("|")
      : "";
  useEffect(() => {
    if (!sameDistrictSelectionKey) {
      setSameDistrictAutoResolveKey("");
      if (sameDistrictWorkflowOpen) setSameDistrictWorkflowOpen(false);
      return;
    }
    if (sameDistrictSelectionKey === sameDistrictAutoResolveKey || sameDistrictResolving) return;
    setSameDistrictAutoResolveKey(sameDistrictSelectionKey);
    void openSameDistrictTransfer(operationRows);
  }, [sameDistrictSelectionKey, sameDistrictAutoResolveKey, sameDistrictResolving, operationRows]);

  const processSelectedOrders = () => {
    if (!canProcessSelection || !selectedRouteKey || !selectedRouteConfig) return;
    if (selectedRouteKey === "nearby") {
      const invalid = selectedRows.find((row: any) => !/^[a-f0-9]{24}$/i.test(String(row.orderId || "")));
      if (invalid) {
        setNearbyAssignmentError("One or more selected orders is missing its customer order database ID. Refresh and select the orders again.");
        setNearbyAssignmentRows([]);
      } else {
        setNearbyAssignmentError("");
        setNearbyPartnerByOrderId({});
        setNearbyAssignmentRows(selectedRows);
      }
      setNearbyAssignmentOpen(true);
      return;
    }
    if (selectedRouteKey === "same_district") {
      void openSameDistrictTransfer(selectedRows);
      return;
    }
    if (selectedRouteKey === "inter_district") {
      // Inter-district transfer supports both Farmer and Warehouse fulfillment
      // orders in one batch. The backend validates source-warehouse ownership
      // per order and assigns the matching destination warehouse by district.
      // Build the dialog payload directly from selected IDs and the latest
      // unfiltered source rows, not the currently visible table subset.
      const rowsToTransfer = buildTransferSelectionRows(selectedIds, orders, selectedOrderSnapshots);
      if (rowsToTransfer.length !== selectedIds.length) {
        setTransferAssignmentError("One or more selected orders could not be retained. Refresh the order list, reselect all orders, and try again.");
        return;
      }
      if (rowsToTransfer.some((row: any) => !row.orderId)) {
        setTransferAssignmentError("A selected order is missing its database order ID. Refresh the order list and try again.");
        return;
      }
      setTransferDialogRows(rowsToTransfer);
      setTransferPartnerByDistrict({});
      setTransferAssignmentError("");
      setTransferDialogOpen(true);
      return;
    }
    if (!selectedSource) return;
    const href = selectedSource === "farmer" ? selectedRouteConfig.farmerHref : selectedRouteConfig.warehouseHref;
    setWorkflowFrame({ href, title: (selectedSource === "farmer" ? "Farmer Fulfillment" : "Warehouse Outgoing / Dispatch") + " · " + selectedRouteConfig.title });
  };
  const transferRows = transferDialogRows;
  const transferGroups = transferRows.reduce((groups: Record<string, any[]>, row: any) => {
    const groupKey = transferWarehouseGroupKey(row);
    (groups[groupKey] ||= []).push(row);
    return groups;
  }, {});
  const confirmTransferPartnerAssignment = async () => {
    const warehouseGroups = Object.keys(transferGroups);
    if (!transferRows.length || warehouseGroups.some((groupKey) => !transferPartnerByDistrict[groupKey])) {
      setTransferAssignmentError("Select an approved transfer partner for every destination warehouse.");
      return;
    }
    setTransferAssignmentSubmitting(true);
    setTransferAssignmentError("");
    try {
      const orders = transferRows.map((row: any) => {
        const groupKey = transferWarehouseGroupKey(row);
        const partnerId = transferPartnerByDistrict[groupKey];
        const destinationWarehouseId = row.destinationWarehouseId || row.destinationWarehouse?._id || row.destinationWarehouse?.id || row.assignedDestinationWarehouseId || undefined;
        if (!row.orderId || !partnerId) {
          throw new Error("A selected order is missing its database order ID or partner selection. Refresh the page and try again.");
        }
        return { orderId: String(row.orderId), deliveryPartnerId: String(partnerId), ...(destinationWarehouseId ? { destinationWarehouseId: String(destinationWarehouseId) } : {}) };
      });
      const response = await api.post("/warehouse/me/warehouse-fulfillment-transfers/assign-partner", { orders });
      if (response?.data?.success === false) {
        throw new Error(response?.data?.message || "Transfer partner assignment failed.");
      }
      await Promise.all([farmerQuery.refetch(), outgoingQuery.refetch(), consolidationQuery.refetch()]);
      setTransferDialogOpen(false);
      setTransferDialogRows([]);
      setSelectedIds([]);
      setSelectedOrderSnapshots({});
      setTransferPartnerByDistrict({});
      setWorkflowFrame(null);
    } catch (error: any) {
      const detail = error?.response?.data?.detail;
      const message = typeof detail === "string" ? detail : detail?.message || error?.response?.data?.message || error?.message || "Unable to assign transfer partner. No success was recorded.";
      setTransferAssignmentError(message);
    } finally {
      setTransferAssignmentSubmitting(false);
    }
  };
  const refresh = async () => {
    await Promise.all([farmerQuery.refetch(), outgoingQuery.refetch(), consolidationQuery.refetch()]);
  };
  const confirmNearbyAssignments = async () => {
    if (!nearbyAssignmentRows.length) return;
    const missing = nearbyAssignmentRows.find((row: any) => !nearbyPartnerByOrderId[String(row.orderId)]);
    if (missing) {
      setNearbyAssignmentError("Choose an approved delivery partner for every selected order.");
      return;
    }
    setNearbyAssignmentBusy(true);
    setNearbyAssignmentError("");
    let assignedCount = 0;
    try {
      for (const row of nearbyAssignmentRows) {
        const orderId = String(row.orderId);
        const partnerId = String(nearbyPartnerByOrderId[orderId]);
        await api.put(
          "/warehouse/me/farmer-fulfillment/" + encodeURIComponent(orderId) +
          "/assign-nearby-delivery-partner?deliveryPartnerId=" + encodeURIComponent(partnerId),
          {}
        );
        assignedCount += 1;
      }
      await refresh();
      setNearbyAssignmentOpen(false);
      setNearbyAssignmentRows([]);
      setNearbyPartnerByOrderId({});
      setSelectedIds([]);
      setSelectedOrderSnapshots({});
      setInspectedOrder(null);
      setNearbyAssignmentError("");
      // Keep the completed operation visible in the dashboard status after refresh.
      setWorkflowFrame(null);
      if (assignedCount) window.setTimeout(() => toast.success(assignedCount + " Nearby order(s) assigned to warehouse-owned delivery partners."), 0);
    } catch (error: any) {
      const detail = error?.response?.data?.detail;
      const message = typeof detail === "string" ? detail : detail?.message || error?.response?.data?.message || error?.message || "Unable to assign the Nearby delivery partner.";
      setNearbyAssignmentError(assignedCount
        ? assignedCount + " order(s) were assigned; the next assignment failed: " + message + " Refresh before retrying."
        : message);
      await refresh();
    } finally {
      setNearbyAssignmentBusy(false);
    }
  };
  // Partner options are loaded after automatic Local Hub resolution.
  // The same approved source-warehouse team serves Farmer and Warehouse orders.
  const sameDistrictPartnersQuery = useQuery({
    queryKey: ["sameDistrictTransferPartners"],
    queryFn: () => api.get("/warehouse/me/warehouse-fulfillment-transfers/available-partners"),
    enabled: sameDistrictWorkflowOpen && operationRouteKey === "same_district",
    staleTime: 15000,
  });
  const sameDistrictPartners = (sameDistrictPartnersQuery.data?.data?.data || sameDistrictPartnersQuery.data?.data || [])
    .filter((partner: any) => partner.isAvailable !== false);
  const sameDistrictLocalHubsQuery = useQuery({
    queryKey: ["sameDistrictManualLocalHubs"],
    queryFn: () => api.get("/warehouse/me/local-hubs"),
    enabled: sameDistrictWorkflowOpen && operationRouteKey === "same_district",
    staleTime: 15000,
  });
  const sameDistrictLocalHubsPayload = sameDistrictLocalHubsQuery.data?.data?.data || sameDistrictLocalHubsQuery.data?.data || {};
  const sameDistrictLocalHubs = Array.isArray(sameDistrictLocalHubsPayload.hubs)
    ? sameDistrictLocalHubsPayload.hubs
    : Array.isArray(sameDistrictLocalHubsPayload) ? sameDistrictLocalHubsPayload : [];
  const sameDistrictTransfersQuery = useQuery({
    queryKey: ["warehouseLocalHubTransfers"],
    queryFn: () => api.get("/warehouse/me/local-hub-transfers"),
    enabled: sameDistrictWorkflowOpen && selectedRouteKey === "same_district",
    refetchInterval: sameDistrictWorkflowOpen && operationRouteKey === "same_district" ? 5000 : false,
    staleTime: 0,
  });
  const sameDistrictTransfers = sameDistrictTransfersQuery.data?.data?.data?.transfers ||
    sameDistrictTransfersQuery.data?.data?.transfers || [];

  const dispatchSameDistrictGroup = async (group: any) => {
    const hubId = String(group?.hubId || "");
    const orderIds = (group?.orders || []).map((row: any) => String(row.orderId || "")).filter(Boolean);
    if (!hubId || !orderIds.length || !sameDistrictAssignedHubIds.includes(hubId)) {
      setSameDistrictError("Assign an approved pickup partner to this Local Hub group before confirming dispatch.");
      return;
    }
    setSameDistrictDispatchingHubId(hubId);
    setSameDistrictError("");
    setSameDistrictSuccess("");
    let succeeded = 0;
    const failures: string[] = [];
    for (const orderId of orderIds) {
      try {
        const response = await api.post(
          "/warehouse/me/local-hubs/" + encodeURIComponent(hubId) + "/orders/" + encodeURIComponent(orderId) + "/dispatch",
          {}
        );
        if (response?.data?.success === false) throw new Error(response?.data?.message || "Dispatch authorization failed");
        succeeded += 1;
      } catch (error: any) {
        const body = error?.response?.data || {};
        const detail = body.detail;
        failures.push(String((group.orders || []).find((row: any) => String(row.orderId) === orderId)?.orderNumber || orderId) +
          ": " + (typeof detail === "string" ? detail : detail?.message || body.message || error?.message || "Dispatch authorization failed"));
      }
    }
    if (succeeded === orderIds.length) {
      setSameDistrictDispatchAuthorizedHubIds((current) => [...new Set([...current, hubId])]);
      setSameDistrictDispatchResults((current) => ({
        ...current,
        [hubId]: "Dispatch authorized for all " + succeeded + " order(s). Their status remains Partner Assigned until the pickup partner presses Start Transfer.",
      }));
    } else if (succeeded > 0) {
      setSameDistrictDispatchResults((current) => ({
        ...current,
        [hubId]: "Dispatch authorized for " + succeeded + " of " + orderIds.length + " order(s). Retry the remaining orders.",
      }));
      setSameDistrictError(failures.slice(0, 3).join(" "));
    } else {
      setSameDistrictError(failures.slice(0, 3).join(" ") || "No order dispatch was authorized.");
    }
    setSameDistrictDispatchingHubId(null);
    await sameDistrictTransfersQuery.refetch();
  };

  const assignSameDistrictPartner = async (group: any) => {
    const hubId = String(group?.hubId || "");
    const partnerId = String(sameDistrictPartnerByHubId[hubId] || "");
    const orderIds = (group?.orders || []).map((row: any) => String(row.orderId || "")).filter(Boolean);
    if (!hubId || !partnerId || !orderIds.length) {
      setSameDistrictError("Select an approved pickup partner for this Local Hub group.");
      return;
    }
    setSameDistrictSubmittingHubId(hubId);
    setSameDistrictError("");
    setSameDistrictSuccess("");
    try {
      const response = await api.post("/warehouse/me/local-hubs/" + encodeURIComponent(hubId) + "/assign-partner", {
        orderIds,
        deliveryPartnerId: partnerId,
      });
      if (response?.data?.success === false) throw new Error(response?.data?.message || "Partner assignment failed.");
      const payload = response?.data?.data || response?.data || {};
      const assignedCount = Array.isArray(payload.assignments) ? payload.assignments.length : orderIds.length;
      setSameDistrictAssignedHubIds((current) => [...new Set([...current, hubId])]);
      setSameDistrictAssignmentResults((current) => ({
        ...current,
        [hubId]: assignedCount + " of " + orderIds.length + " order(s) assigned. Review the group and confirm dispatch when ready.",
      }));
      await Promise.all([farmerQuery.refetch(), outgoingQuery.refetch(), consolidationQuery.refetch(), sameDistrictTransfersQuery.refetch()]);
    } catch (error: any) {
      const body = error?.response?.data || {};
      const detail = body.detail;
      setSameDistrictError(typeof detail === "string" ? detail : detail?.message || body.message || error?.message || "Could not assign the selected Local Hub group.");
    } finally {
      setSameDistrictSubmittingHubId(null);
    }
  };
  const isLoading = farmerQuery.isLoading || outgoingQuery.isLoading;
  const hasError = farmerQuery.isError && outgoingQuery.isError;

  return (
    <div className="mx-auto w-full max-w-[1800px] space-y-4 pb-8">
      <div className="space-y-4">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-start gap-3">
            <div className="rounded-xl bg-emerald-50 p-3 text-emerald-700"><Truck className="h-7 w-7"/></div>
            <div>
              <h1 className="text-2xl font-bold tracking-tight text-slate-950">Fulfillment &amp; Dispatch</h1>
              <p className="mt-1 text-sm text-slate-600">Manage farmer fulfillment, warehouse transfers and customer deliveries.</p>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" onClick={refresh} disabled={farmerQuery.isFetching || outgoingQuery.isFetching}><RefreshCw className={`mr-2 h-4 w-4 ${farmerQuery.isFetching || outgoingQuery.isFetching ? "animate-spin" : ""}`}/>Refresh</Button>
            <Button onClick={() => setWorkflowFrame({href:"/warehouse/consolidation",title:"Consolidation Workspace"})}>Consolidation workspace <ArrowRight className="ml-2 h-4 w-4"/></Button>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={() => setActiveSource("farmer")} variant={activeSource === "farmer" ? "default" : "outline"} className="min-w-[230px]"><Leaf className="mr-2 h-4 w-4"/>Farmer Fulfillment Workflow</Button>
          <Button onClick={() => setActiveSource("warehouse")} variant={activeSource === "warehouse" ? "default" : "outline"} className="min-w-[260px]"><Warehouse className="mr-2 h-4 w-4"/>Warehouse Outgoing / Dispatch Workflow</Button>
          <Button variant="outline" className="sm:ml-auto" onClick={() => setWorkflowFrame({href:"/warehouse/farmer-fulfillment",title:"Workflow Guide"})}><CheckCircle2 className="mr-2 h-4 w-4"/>Workflow Guide</Button>
        </div>
      </div>

      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-5 2xl:grid-cols-9">
        <Card className="border-slate-200 bg-white shadow-sm"><CardContent className="flex min-h-[104px] items-center gap-3 p-3"><div className="rounded-full bg-emerald-50 p-2.5 text-emerald-700"><Package className="h-5 w-5"/></div><div><p className="text-xs font-medium text-slate-600">All Orders</p><p className="mt-1 text-2xl font-bold leading-none text-slate-950">{orders.length}</p><p className="mt-1 text-[11px] text-slate-500">Both sources</p></div></CardContent></Card>
        <Card className="border-emerald-200 bg-emerald-50/70 shadow-sm"><CardContent className="flex min-h-[104px] items-center gap-3 p-3"><div className="rounded-full bg-emerald-100 p-2.5 text-emerald-700"><Leaf className="h-5 w-5"/></div><div><p className="text-xs font-medium text-emerald-900">Farmer Orders</p><p className="mt-1 text-2xl font-bold leading-none text-slate-950">{farmerOrderCount}</p><p className="mt-1 text-[11px] text-emerald-800">Farmer-packed · {farmerShare}%</p></div></CardContent></Card>
        <Card className="border-blue-200 bg-blue-50/70 shadow-sm"><CardContent className="flex min-h-[104px] items-center gap-3 p-3"><div className="rounded-full bg-blue-100 p-2.5 text-blue-700"><Warehouse className="h-5 w-5"/></div><div><p className="text-xs font-medium text-blue-900">Warehouse Orders</p><p className="mt-1 text-2xl font-bold leading-none text-slate-950">{warehouseOrderCount}</p><p className="mt-1 text-[11px] text-blue-800">Warehouse-packed · {warehouseShare}%</p></div></CardContent></Card>
        <Card className="border-emerald-200 bg-emerald-50/40 shadow-sm"><CardContent className="flex min-h-[104px] items-center gap-3 p-3"><div className="rounded-full bg-emerald-100 p-2.5 text-emerald-700"><Package className="h-5 w-5"/></div><div><p className="text-xs font-medium text-slate-600">Ready for Transfer / Delivery</p><p className="mt-1 text-2xl font-bold leading-none">{stageCounts.to_route}</p></div></CardContent></Card>
        <Card className="border-blue-200 bg-blue-50/50 shadow-sm"><CardContent className="flex min-h-[104px] items-center gap-3 p-3"><div className="rounded-full bg-blue-100 p-2.5 text-blue-700"><ArrowLeftRight className="h-5 w-5"/></div><div><p className="text-xs font-medium text-slate-600">Partner Assigned</p><p className="mt-1 text-2xl font-bold leading-none">{stageCounts.partner_assigned}</p><p className="mt-1 text-[11px] text-blue-800">Awaiting transfer departure</p></div></CardContent></Card>
        <Card className="border-sky-200 bg-sky-50/50 shadow-sm"><CardContent className="flex min-h-[104px] items-center gap-3 p-3"><div className="rounded-full bg-sky-100 p-2.5 text-sky-700"><Truck className="h-5 w-5"/></div><div><p className="text-xs font-medium text-slate-600">Dispatched / In Transit</p><p className="mt-1 text-2xl font-bold leading-none">{stageCounts.in_transfer}</p></div></CardContent></Card>
        <Card className="border-amber-200 bg-amber-50/60 shadow-sm"><CardContent className="flex min-h-[104px] items-center gap-3 p-3"><div className="rounded-full bg-amber-100 p-2.5 text-amber-700"><Truck className="h-5 w-5"/></div><div><p className="text-xs font-medium text-slate-600">Ready for Final Delivery</p><p className="mt-1 text-2xl font-bold leading-none">{stageCounts.to_dispatch}</p></div></CardContent></Card>
        <Card className="border-violet-200 bg-violet-50/60 shadow-sm"><CardContent className="flex min-h-[104px] items-center gap-3 p-3"><div className="rounded-full bg-violet-100 p-2.5 text-violet-700"><Truck className="h-5 w-5"/></div><div><p className="text-xs font-medium text-slate-600">Out for Delivery</p><p className="mt-1 text-2xl font-bold leading-none">{orders.filter((row:any)=>["out_for_delivery","dispatched_to_customer","delivery_in_progress"].includes(norm(row.status || row.fulfillmentStatus))).length}</p></div></CardContent></Card>
        <Card className="border-green-200 bg-green-50/60 shadow-sm"><CardContent className="flex min-h-[104px] items-center gap-3 p-3"><div className="rounded-full bg-green-100 p-2.5 text-green-700"><CheckCircle2 className="h-5 w-5"/></div><div><p className="text-xs font-medium text-slate-600">Delivered</p><p className="mt-1 text-2xl font-bold leading-none">{stageCounts.delivered}</p></div></CardContent></Card>
        <Card className="border-red-200 bg-red-50/60 shadow-sm"><CardContent className="flex min-h-[104px] items-center gap-3 p-3"><div className="rounded-full bg-red-100 p-2.5 text-red-700"><AlertTriangle className="h-5 w-5"/></div><div><p className="text-xs font-medium text-red-800">Needs Attention</p><p className="mt-1 text-2xl font-bold leading-none">{stageCounts.review}</p></div></CardContent></Card>
      </div>

      {hasError && <Card className="border-red-200 bg-red-50"><CardContent className="p-4 text-sm text-red-800">Could not load fulfillment orders. Refresh the page or check warehouse access.</CardContent></Card>}
      {isLoading ? <Card><CardContent className="p-10 text-center text-sm text-slate-500">Loading fulfillment orders…</CardContent></Card> : (
        <div className="grid w-full min-w-0 grid-cols-[minmax(220px,0.82fr)_minmax(0,1.85fr)_minmax(280px,0.98fr)] items-stretch gap-3 2xl:gap-4 max-[767px]:grid-cols-1">
          <Card className="min-w-0 w-full overflow-hidden min-h-[650px]">
            <CardContent className="h-full space-y-3 overflow-y-auto p-4">
              <div><div className="flex items-center justify-between gap-2"><h2 className="text-lg font-bold text-slate-900">Route Groups</h2><Badge variant="outline">{orders.length} orders</Badge></div><p className="mt-1 text-xs text-slate-500">Choose a route to see its orders and process.</p></div>
              <button type="button" onClick={() => {setActiveRoute("all");setActiveStage("all");setActiveSource("all");setSelectedIds([]);setSelectedOrderSnapshots({});}} className={`w-full rounded-xl border p-3 text-left transition-colors ${activeRoute === "all" ? "border-emerald-500 bg-emerald-50 ring-1 ring-emerald-100" : "border-slate-200 hover:border-emerald-200"}`}>
                <div className="flex items-center justify-between gap-2"><span className="font-semibold text-slate-800">All Route Groups</span><Badge variant="secondary">{orders.length}</Badge></div><p className="mt-1 text-xs text-slate-500">View every transfer and delivery order.</p>
              </button>
              {ROUTES.map((route) => <button key={route.key} type="button" onClick={() => {setActiveRoute(route.key);setActiveStage("all");setActiveSource("all");setSelectedIds([]);setSelectedOrderSnapshots({});}} className={`w-full rounded-xl border p-3 text-left transition-colors ${activeRoute === route.key ? "border-emerald-500 bg-emerald-50 ring-1 ring-emerald-100" : "border-slate-200 bg-white hover:border-emerald-200"}`}>
                <div className="flex items-center justify-between gap-2"><span className="text-sm font-semibold text-slate-800">{route.label}</span><Badge variant="secondary">{routeCounts[route.key]}</Badge></div><p className="mt-1 text-xs text-slate-500">{route.description}</p>
              </button>)}
            </CardContent>
          </Card>

          <Card className="min-w-0 overflow-hidden">
            <CardContent className="space-y-3 p-4">
              <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                <div><div className="flex items-center gap-2"><h2 className="text-lg font-bold text-slate-900">Orders ({filtered.length})</h2>{activeRoute !== "all" && <Badge variant="outline">{ROUTES.find((x) => x.key === activeRoute)?.label}</Badge>}</div><p className="mt-1 text-xs text-slate-500">Click an order row to inspect it; use its checkbox for bulk selection.</p></div>
                <div className="flex min-w-0 items-center gap-2"><div className="relative min-w-0 flex-1 sm:w-64"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400"/><Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search order, customer, product..." className="pl-9"/></div><Button variant="outline" size="sm" onClick={() => {setSearch("");setSelectedIds([]);setSelectedOrderSnapshots({});}}>Clear</Button></div>
              </div>
              {filtered.length === 0 ? <div className="rounded-xl border border-dashed p-10 text-center"><Package className="mx-auto h-9 w-9 text-slate-300"/><p className="mt-2 font-semibold text-slate-700">No orders in this route group</p><p className="mt-1 text-xs text-slate-500">Choose another route group or clear the search.</p></div> : (
                <div className="overflow-x-auto rounded-xl border border-slate-200">
                  <table className="w-full min-w-[760px] text-left text-sm">
                    <thead className="bg-slate-50 text-xs text-slate-600"><tr>
                      <th className="w-10 px-3 py-3"><button type="button" role="checkbox" aria-label="Select all visible orders" aria-checked={filtered.length > 0 && filtered.every((row: any) => selectedIds.includes(row.source + ":" + row.id))} onClick={() => toggleAllVisible(!(filtered.length > 0 && filtered.every((row: any) => selectedIds.includes(row.source + ":" + row.id))))} className="inline-flex h-6 w-6 cursor-pointer items-center justify-center rounded border border-slate-400 bg-white text-sm font-bold text-emerald-700 hover:border-emerald-600 focus:outline-none focus:ring-2 focus:ring-emerald-500">{filtered.length > 0 && filtered.every((row: any) => selectedIds.includes(row.source + ":" + row.id)) ? "✓" : ""}</button></th>
                      <th className="px-3 py-3">Order ID</th><th className="px-3 py-3">Order Type</th><th className="px-3 py-3">Customer / Buyer</th><th className="px-3 py-3">Products</th><th className="px-3 py-3">Quantity</th><th className="px-3 py-3">Route Type</th><th className="px-3 py-3">Assigned Partner</th><th className="px-3 py-3">Status</th><th className="px-3 py-3">Next Action</th>
                    </tr></thead>
                    <tbody className="divide-y divide-slate-100">
                      {filtered.map((row: any) => {
                        const key = row.source + ":" + row.id;
                        const checked = selectedIds.includes(key);
                        const inspected = inspectedOrderId === key;
                        return <tr
                          key={key}
                          tabIndex={0}
                          aria-selected={checked}
                          aria-label={`View details for order ${row.orderNumber}`}
                          data-inspected={inspected ? "true" : undefined}
                          onClick={() => {
                            setInspectedOrderId(key);
                            setInspectedOrderSnapshot(row);
                            // A row click is the primary single-order workflow action.
                            // Commit the selected ID and snapshot together so the
                            // operation panel never remains in preview-only state.
                            setSelectedIds((current) => current.includes(key) ? current : [...current, key]);
                            setSelectedOrderSnapshots((current) => ({ ...current, [key]: row }));
                          }}
                          onKeyDown={(event) => {
                            if (event.key === "Enter" || event.key === " ") {
                              event.preventDefault();
                              setInspectedOrderId(key);
                              setInspectedOrderSnapshot(row);
                              setSelectedIds((current) => current.includes(key) ? current : [...current, key]);
                              setSelectedOrderSnapshots((current) => ({ ...current, [key]: row }));
                            }
                          }}
                          className={`cursor-pointer outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-sky-500 ${checked ? "bg-emerald-50/70" : inspected ? "bg-sky-50/80" : "bg-white hover:bg-slate-50"}`}
                        >
                          <td className="px-3 py-3" onClick={(event) => event.stopPropagation()}><button type="button" role="checkbox" aria-label={`Select order ${row.orderNumber}`} aria-checked={checked} onClick={(event) => { event.stopPropagation(); toggleOrder(key, !checked, row); }} className={`inline-flex h-6 w-6 cursor-pointer items-center justify-center rounded border text-sm font-bold focus:outline-none focus:ring-2 focus:ring-emerald-500 ${checked ? "border-emerald-700 bg-emerald-600 text-white" : "border-slate-400 bg-white text-emerald-700 hover:border-emerald-600"}`}>{checked ? "✓" : ""}</button></td>
                          <td className="whitespace-nowrap px-3 py-3 font-semibold text-emerald-900">{row.orderNumber}</td>
                          <td className="px-3 py-3"><Badge className={row.source === "farmer" ? "border-emerald-200 bg-emerald-50 text-emerald-800" : "border-blue-200 bg-blue-50 text-blue-800"}>{row.source === "farmer" ? "Farmer" : "Warehouse"}</Badge></td>
                          <td className="px-3 py-3"><div className="min-w-[125px]"><p className="font-semibold text-slate-800">{row.customerName}</p><p className="mt-0.5 text-[11px] capitalize text-slate-500">{row.buyerType}</p></div></td><td className="px-3 py-3"><div className="min-w-[120px] max-w-[220px]"><p className="whitespace-normal font-medium leading-5 text-slate-800">{row.itemSummary}</p>{Array.isArray(row.items) && row.items.length > 1 && <p className="mt-0.5 text-[11px] text-slate-500">{row.items.length} products in this order</p>}</div></td><td className="whitespace-nowrap px-3 py-3">{row.quantitySummary}</td>
                          <td className="px-3 py-3 align-middle">
                            <span className={`inline-flex max-w-[132px] items-center rounded-lg border px-2.5 py-1 text-[11px] font-semibold leading-4 whitespace-normal ${row.route === "nearby" || row.route === "same_district" ? "border-emerald-200 bg-emerald-50 text-emerald-800" : row.route === "inter_district" || row.route === "multi_warehouse" ? "border-violet-200 bg-violet-50 text-violet-800" : "border-amber-200 bg-amber-50 text-amber-800"}`}>
                              {({ nearby: "Nearby Delivery", same_district: "Same-District", inter_district: "Inter-District Transfer", multi_warehouse: "Multi-Warehouse", needs_location: "Location Needed", route_review: "Route Review" } as Record<RouteKey, string>)[row.route]}
                            </span>
                          </td>
                          <td className="px-3 py-3 align-middle">
                            {row.assignedPartnerName ? <div className="min-w-[130px]"><p className="font-semibold text-slate-800">{row.assignedPartnerName}</p>{row.assignedPartnerVehicle && <p className="mt-0.5 text-[11px] text-slate-500">{row.assignedPartnerVehicle}</p>}</div> : <span className="text-xs text-slate-400">{row.stage === "partner_assigned" || row.stage === "in_transfer" ? "Partner details unavailable" : "Not assigned"}</span>}
                          </td>
                          <td className="px-3 py-3 align-middle">
                            <span className={`inline-flex items-center rounded-lg border px-2.5 py-1 text-[11px] font-semibold leading-4 whitespace-nowrap ${row.stage === "in_transfer" ? "border-blue-200 bg-blue-50 text-blue-800" : row.stage === "delivered" ? "border-emerald-200 bg-emerald-50 text-emerald-800" : row.stage === "review" ? "border-amber-200 bg-amber-50 text-amber-800" : row.stage === "to_dispatch" ? "border-indigo-200 bg-indigo-50 text-indigo-800" : "border-slate-200 bg-slate-50 text-slate-700"}`}>
                              {stageMeta[row.stage as Stage].label}
                            </span>
                          </td>
                          <td className="px-3 py-3 align-middle">
                            {(row.source === "warehouse" || row.source === "farmer") && row.route === "same_district" && row.stage === "to_route" ? (
                              <Button type="button" size="sm" variant="outline" className="whitespace-nowrap border-emerald-300 text-emerald-800 hover:bg-emerald-50" onClick={(event) => { event.stopPropagation(); void openSameDistrictTransfer(row); }}>
                                Auto-Match Local Hub
                              </Button>
                            ) : row.stage === "to_receive" ? (
                              <span className="text-xs text-amber-700">Confirm receipt in Incoming Stock first</span>
                            ) : row.stage === "partner_assigned" || row.stage === "in_transfer" ? (
                              <span className="text-xs text-slate-500">Transfer in progress</span>
                            ) : (
                              <span className="text-xs text-slate-400">—</span>
                            )}
                          </td>
                        </tr>;
                      })}
                    </tbody>
                  </table>
                </div>
              )}
              <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-3 text-xs text-slate-500"><span>{selectedRows.length} order(s) selected</span><span>Showing {filtered.length} order(s)</span></div>
            </CardContent>
          </Card>

          <Card className="min-w-0 w-full overflow-hidden self-start border-emerald-200 shadow-sm">
            <div className="flex items-center justify-between gap-3 bg-gradient-to-r from-emerald-800 to-emerald-700 px-4 py-5 text-white">
              <div className="flex min-w-0 items-center gap-3"><div className="rounded-xl bg-white/15 p-2.5"><Truck className="h-6 w-6"/></div><div className="min-w-0"><h2 className="text-xl font-bold leading-tight">Operations</h2><p className="mt-1 text-xs text-emerald-50">{selectedRows.length ? "Review and process selected orders" : inspectedOrder ? `Inspecting ${inspectedOrder.orderNumber}` : "Click an order row to inspect its details"}</p></div></div>
              {selectedRows.length ? <div className="flex items-center gap-2"><Badge className="border-white/20 bg-white text-emerald-900">{selectedRows.length} Selected</Badge><Button type="button" size="sm" variant="outline" onClick={() => {setSelectedIds([]);setSelectedOrderSnapshots({});}} className="shrink-0 border-white/50 bg-white text-emerald-900 hover:bg-emerald-50"><RefreshCw className="mr-1.5 h-3.5 w-3.5"/>Clear</Button></div> : <Badge className="shrink-0 border-white/20 bg-white px-3 py-1.5 text-sm font-semibold text-emerald-900">0 Selected</Badge>}
            </div>
            <CardContent className="space-y-4 p-4">
              {inspectedOrder && (
                <section className="overflow-hidden rounded-xl border border-sky-200 bg-white">
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-sky-100 bg-sky-50 px-3.5 py-3">
                    <div className="flex min-w-0 items-center gap-2">
                      <Package className="h-4 w-4 shrink-0 text-sky-700" />
                      <div className="min-w-0">
                        <h3 className="text-sm font-bold text-slate-900">Order Details</h3>
                        <p className="break-all text-xs text-slate-600">{inspectedOrder.orderNumber}</p>
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      <Badge className="border-emerald-200 bg-emerald-50 text-emerald-800">Selected for dispatch</Badge>
                      {selectedIds.includes(inspectedOrder.source + ":" + inspectedOrder.id) && (
                        <Badge className="border-emerald-200 bg-emerald-50 text-emerald-800">Selected</Badge>
                      )}
                    </div>
                  </div>
                  <div className="space-y-3 p-3.5">
                    <div className="grid gap-3 sm:grid-cols-2">
                      <div className="min-w-0">
                        <p className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">Customer / Buyer</p>
                        <p className="mt-1 break-words text-sm font-semibold text-slate-900">{inspectedOrder.customerName || "Customer details unavailable"}</p>
                        <p className="mt-0.5 text-xs text-slate-500">{inspectedOrder.buyerType || (inspectedOrder.source === "farmer" ? "Farmer order" : "Customer order")}</p>
                      </div>
                      <div className="min-w-0">
                        <p className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">Contact</p>
                        <p className="mt-1 break-words text-sm font-medium text-slate-800">{dispatchOrderContact(inspectedOrder)}</p>
                      </div>
                      <div className="min-w-0 sm:col-span-2">
                        <p className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">Delivery Address</p>
                        <p className="mt-1 break-words text-sm leading-5 text-slate-800">{dispatchOrderAddress(inspectedOrder)}</p>
                      </div>
                      <div className="min-w-0">
                        <p className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">Locality / City</p>
                        <p className="mt-1 break-words text-sm text-slate-800">{inspectedOrder.deliveryLocality || inspectedOrder.locality || inspectedOrder.deliveryAddress?.locality || inspectedOrder.deliveryAddress?.city || "Not provided"}</p>
                      </div>
                      <div className="min-w-0">
                        <p className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">Delivery District</p>
                        <p className="mt-1 break-words text-sm text-slate-800">{inspectedOrder.deliveryDistrict || inspectedOrder.destinationDistrict || inspectedOrder.customerDistrict || inspectedOrder.district || "Not provided"}</p>
                      </div>
                    </div>

                    <div className="overflow-hidden rounded-lg border border-slate-200">
                      <div className="flex items-center justify-between gap-2 bg-slate-50 px-3 py-2">
                        <h4 className="text-xs font-bold text-slate-800">Products in this order</h4>
                        <span className="text-[10px] text-slate-500">{inspectedOrder.items?.length || 1} item(s)</span>
                      </div>
                      <div className="divide-y divide-slate-100">
                        {(Array.isArray(inspectedOrder.items) && inspectedOrder.items.length ? inspectedOrder.items : [{
                          productName: inspectedOrder.productName || inspectedOrder.itemSummary,
                          quantity: inspectedOrder.quantity ?? inspectedOrder.totalQuantity,
                          unit: inspectedOrder.unit || "",
                        }]).map((item: any, index: number) => (
                          <div key={item.productId || item.product_id || item.id || index} className="flex items-start justify-between gap-3 px-3 py-2">
                            <div className="min-w-0">
                              <p className="break-words text-xs font-semibold text-slate-800">{item.productName || item.name || "Product"}</p>
                              {item.farmerName || item.sellerName ? <p className="mt-0.5 text-[10px] text-slate-500">{item.farmerName || item.sellerName}</p> : null}
                            </div>
                            <p className="shrink-0 text-xs font-medium text-slate-700">{item.quantity ?? item.packedQuantity ?? item.allocatedQuantityKg ?? "—"} {item.unit || ""}</p>
                          </div>
                        ))}
                      </div>
                    </div>

                    <div className="overflow-hidden rounded-lg border border-slate-200">
                      <div className="flex items-center gap-2 bg-slate-50 px-3 py-2"><Route className="h-3.5 w-3.5 text-slate-600"/><h4 className="text-xs font-bold text-slate-800">Route &amp; Dispatch</h4></div>
                      <dl className="grid gap-x-3 sm:grid-cols-2">
                        <div className="px-3 py-2"><dt className="text-[10px] text-slate-500">Route Type</dt><dd className="mt-0.5 text-xs font-semibold text-slate-800">{routeOperations[inspectedOrder.route as RouteKey]?.title || "Route review required"}</dd></div>
                        <div className="px-3 py-2"><dt className="text-[10px] text-slate-500">Distance</dt><dd className="mt-0.5 text-xs font-semibold text-slate-800">{dispatchOrderDistance(inspectedOrder)}</dd></div>
                        <div className="px-3 py-2"><dt className="text-[10px] text-slate-500">Destination Warehouse</dt><dd className="mt-0.5 break-words text-xs font-semibold text-slate-800">{inspectedOrder.destinationGroup || "Not assigned"}</dd></div>
                        <div className="px-3 py-2"><dt className="text-[10px] text-slate-500">Assigned Partner</dt><dd className="mt-0.5 break-words text-xs font-semibold text-slate-800">{inspectedOrder.assignedPartnerName || "Not assigned"}{inspectedOrder.assignedPartnerVehicle ? ` · ${inspectedOrder.assignedPartnerVehicle}` : ""}</dd></div>
                        <div className="px-3 py-2"><dt className="text-[10px] text-slate-500">Current Status</dt><dd className="mt-0.5 text-xs font-semibold text-slate-800">{stageMeta[inspectedOrder.stage as Stage]?.label || inspectedOrder.currentStatus || "Unknown"}</dd></div>
                        <div className="px-3 py-2"><dt className="text-[10px] text-slate-500">Next Step</dt><dd className="mt-0.5 break-words text-xs font-semibold text-slate-800">{routeOperations[inspectedOrder.route as RouteKey]?.steps?.[0] || "Review order details"}</dd></div>
                      </dl>
                    </div>
                    <p className="text-[10px] leading-4 text-slate-500">Viewing this order does not select it. Use the checkbox in the table to include it in bulk processing.</p>
                  </div>
                </section>
              )}
              {selectedRows.length > 0 && <div className="flex items-start gap-3 rounded-xl border border-emerald-100 bg-emerald-50/80 p-3.5"><div className="rounded-lg bg-white p-2 text-emerald-700"><Truck className="h-5 w-5"/></div><div><p className="text-sm font-bold text-slate-900">Next Operation</p><p className="mt-1 text-sm leading-5 text-slate-700">{nextOperation}</p>{selectedRouteConfig && <p className="mt-1 text-xs leading-5 text-slate-500">{selectedRouteConfig.intro}</p>}</div></div>}
              {!selectedRows.length && !inspectedOrder ? (
                <div className="flex min-h-[590px] flex-col justify-center gap-8 px-1 py-7">
                  <div className="mx-auto w-full max-w-sm text-center">
                    <div className="relative mx-auto mb-5 flex h-40 w-40 items-center justify-center rounded-full bg-emerald-50">
                      <div className="flex h-28 w-24 items-center justify-center rounded-2xl border-[3px] border-emerald-700 bg-white shadow-sm">
                        <ClipboardCheck className="h-16 w-16 text-emerald-700" strokeWidth={1.6}/>
                      </div>
                      <div className="absolute bottom-7 right-5 flex h-12 w-12 items-center justify-center rounded-full border-4 border-emerald-50 bg-emerald-600 text-white shadow-md"><MousePointer2 className="h-6 w-6" fill="currentColor"/></div>
                    </div>
                    <h3 className="text-2xl font-bold tracking-tight text-slate-900">No Orders Selected</h3>
                    <p className="mx-auto mt-3 max-w-xs text-sm leading-6 text-slate-600">Select one or more orders from the list to view available operations and process dispatch.</p>
                  </div>
                  <section className="mx-auto w-full max-w-lg overflow-hidden rounded-xl border border-emerald-200 bg-white">
                    <div className="flex items-center gap-2 border-b border-emerald-100 bg-emerald-50 px-4 py-3.5"><Info className="h-5 w-5 text-emerald-700"/><h3 className="text-sm font-bold text-emerald-900">Available Operations (after selection)</h3></div>
                    <div className="space-y-3.5 px-4 py-4">
                      {["Assign delivery partner","Plan and confirm route","Dispatch selected orders","Transfer to destination warehouse (if required)"].map((item) => <div key={item} className="flex items-center gap-3 text-sm text-slate-700"><span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-emerald-100 text-emerald-700"><CheckCircle2 className="h-4 w-4"/></span><span>{item}</span></div>)}
                    </div>
                  </section>
                </div>
              ) : selectedRows.length > 0 ? (
                <>
                  <section className="space-y-2.5"><div className="flex items-center justify-between"><h3 className="text-sm font-bold text-slate-900">Selected Orders</h3><Badge variant="secondary">{selectedRows.length}</Badge></div>
                    <div className="max-h-[260px] divide-y divide-slate-100 overflow-y-auto rounded-xl border border-slate-200">
                      {selectedRows.map((row: any) => <div key={row.source + ":" + row.id} className="flex items-start gap-3 p-3"><div className="mt-0.5 rounded-lg bg-slate-100 p-2 text-slate-600"><Package className="h-4 w-4"/></div><div className="min-w-0 flex-1"><p className="break-all text-sm font-semibold text-slate-900">{row.orderNumber}</p><p className="mt-0.5 text-xs text-slate-600">{row.source === "farmer" ? "Farmer" : "Warehouse"} · {row.itemSummary} · {row.quantitySummary}</p><p className="mt-1 text-[11px] text-slate-500">{row.customerName}</p></div><Badge className="shrink-0 border-emerald-200 bg-emerald-50 text-[10px] text-emerald-800">{stageMeta[row.stage as Stage].label}</Badge></div>)}
                    </div>
                  </section>
                  <section className="overflow-hidden rounded-xl border border-sky-200 bg-white">
                    <div className="flex items-center gap-2 border-b border-sky-100 bg-sky-50 px-3.5 py-3">
                      <MapPin className="h-4 w-4 text-sky-700"/>
                      <h3 className="text-sm font-bold text-slate-900">Customer Delivery Address</h3>
                    </div>
                    <div className="grid gap-3 p-3.5 sm:grid-cols-2">
                      <div className="min-w-0">
                        <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">Customer / Buyer</p>
                        <p className="mt-1 break-words text-sm font-semibold text-slate-900">{selectedRows.length === 1 ? selectedRows[0].customerName : "Multiple customers"}</p>
                        {selectedRows.length === 1 && <p className="mt-0.5 text-xs text-slate-500">{selectedRows[0].buyerType || "Buyer type unavailable"}</p>}
                      </div>
                      <div className="min-w-0 sm:col-span-2">
                        <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">Delivery Address</p>
                        <p className="mt-1 break-words text-sm leading-6 text-slate-800">{selectedRows.length === 1 ? (typeof (selectedRows[0].deliveryAddress || selectedRows[0].shippingAddress || selectedRows[0].customerAddress) === "string" ? (selectedRows[0].deliveryAddress || selectedRows[0].shippingAddress || selectedRows[0].customerAddress) : [
                          (selectedRows[0].deliveryAddress || selectedRows[0].shippingAddress || selectedRows[0].customerAddress || {}).addressLine1,
                          (selectedRows[0].deliveryAddress || selectedRows[0].shippingAddress || selectedRows[0].customerAddress || {}).addressLine2,
                          (selectedRows[0].deliveryAddress || selectedRows[0].shippingAddress || selectedRows[0].customerAddress || {}).street,
                          (selectedRows[0].deliveryAddress || selectedRows[0].shippingAddress || selectedRows[0].customerAddress || {}).address,
                          (selectedRows[0].deliveryAddress || selectedRows[0].shippingAddress || selectedRows[0].customerAddress || {}).locality,
                          (selectedRows[0].deliveryAddress || selectedRows[0].shippingAddress || selectedRows[0].customerAddress || {}).city,
                          (selectedRows[0].deliveryAddress || selectedRows[0].shippingAddress || selectedRows[0].customerAddress || {}).district,
                          (selectedRows[0].deliveryAddress || selectedRows[0].shippingAddress || selectedRows[0].customerAddress || {}).postalCode
                        ].filter(Boolean).join(", ")) || "Delivery address not available" : "Select one order to view its complete delivery address."}</p>
                      </div>
                      <div>
                        <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">Locality / City</p>
                        <p className="mt-1 text-sm font-medium text-slate-800">{selectedRows.length === 1 ? selectedRows[0].deliveryLocality || (typeof selectedRows[0].deliveryAddress === "object" ? selectedRows[0].deliveryAddress?.locality || selectedRows[0].deliveryAddress?.city : "") || "Not provided" : "—"}</p>
                      </div>
                      <div>
                        <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">Delivery District</p>
                        <p className="mt-1 text-sm font-medium text-slate-800">{selectedRows.length === 1 ? selectedRows[0].deliveryDistrict || selectedRows[0].destinationDistrict || selectedRows[0].district || "Not provided" : "—"}</p>
                      </div>
                    </div>
                  </section>
                  <section className="overflow-hidden rounded-xl border border-slate-200"><div className="flex items-center gap-2 bg-slate-50 px-3.5 py-3"><Route className="h-4 w-4 text-slate-600"/><h3 className="text-sm font-bold text-slate-900">Route &amp; Dispatch Details</h3></div>
                    <dl className="divide-y divide-slate-100 px-3.5">
                      <div className="grid grid-cols-[105px_minmax(0,1fr)] gap-3 py-3 text-xs"><dt className="text-slate-500">Route Type</dt><dd className="font-semibold text-slate-800">{selectedRouteKey ? selectedRouteConfig?.title : "Multiple route types"}</dd></div>
                      <div className="grid grid-cols-[105px_minmax(0,1fr)] gap-3 py-3 text-xs"><dt className="text-slate-500">Destination</dt><dd className="break-words font-semibold text-slate-800">{selectedDestinations.length === 1 ? selectedDestinations[0] : selectedDestinations.length ? "Multiple destinations" : "Not assigned"}</dd></div>
                      <div className="grid grid-cols-[105px_minmax(0,1fr)] gap-3 py-3 text-xs"><dt className="text-slate-500">Total Quantity</dt><dd className="font-semibold text-slate-800">{totalQuantity} <span className="font-normal text-slate-500">({selectedRows.length} orders)</span></dd></div>
                      <div className="grid grid-cols-[105px_minmax(0,1fr)] gap-3 py-3 text-xs"><dt className="text-slate-500">Current Status</dt><dd className="font-semibold text-slate-800">{selectedStatus}</dd></div>
                      <div className="grid grid-cols-[105px_minmax(0,1fr)] gap-3 py-3 text-xs"><dt className="text-slate-500">Next Stage</dt><dd className="font-semibold text-slate-800">{nextOperation}</dd></div>
                    </dl>
                  </section>
                  {(selectedRouteKeys.length > 1 || selectedSources.length > 1 || selectedStages.length > 1) && <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs leading-5 text-amber-800">Select orders with the same route, source and workflow stage to continue them together.</div>}
                  {blockedSelection && <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs leading-5 text-amber-800">Processing is blocked because at least one selected order needs location or route review.</div>}
                  {sameDistrictWorkflowOpen && operationRouteKey === "same_district" && operationSources.length > 0 && operationSources.every((source: Source) => source === "warehouse" || source === "farmer") && <>
                    <section className="overflow-hidden rounded-xl border border-emerald-200 bg-white">
                      <div className="border-b border-emerald-100 bg-emerald-50 px-3.5 py-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div><h3 className="text-sm font-bold text-emerald-950">Automatic Local Hub Matching</h3><p className="mt-1 text-xs leading-5 text-slate-600">Matches the customer's Taluk to its registered active Local Hub in the same district. No distance or GPS-radius selection is used.</p></div>
                          <Badge className="border-emerald-200 bg-white text-emerald-800">{selectedRows.length} selected</Badge>
                        </div>
                      </div>
                      <div className="space-y-3 p-3.5">
                        {sameDistrictResolving && <div className="flex items-center gap-2 rounded-lg border border-sky-200 bg-sky-50 p-3 text-xs text-sky-900"><RefreshCw className="h-4 w-4 animate-spin"/>Checking customer Taluks, approved Local Hubs and available capacity…</div>}
                        {!sameDistrictResolving && sameDistrictGroups.length > 0 && <div className="rounded-lg border border-emerald-200 bg-emerald-50/70 p-3"><p className="text-sm font-bold text-emerald-950">{sameDistrictGroups.reduce((sum:number,group:any)=>sum+Number(group.orderCount||0),0)} orders matched to {sameDistrictGroups.length} Local Hub group(s)</p><p className="mt-1 text-xs text-emerald-900">Choose a pickup partner separately for each destination group. Orders within the same group will be assigned together.</p></div>}
                        {sameDistrictGroups.map((group:any,index:number)=>{
                          const hubId=String(group.hubId||"");
                          const groupOrderIds=(group.orders||[]).map((order:any)=>String(order.orderId||""));
                          const commonEligibleHubs=(group.orders?.[0]?.eligibleHubs||[]).filter((hub:any)=>(group.orders||[]).every((order:any)=>(order.eligibleHubs||[]).some((candidate:any)=>String(candidate.hubId)===String(hub.hubId))));
                          const groupUsesManualHub=groupOrderIds.some((id:string)=>Boolean(sameDistrictHubOverrides[id]));
                          const trackedGroupTransfers=sameDistrictTransfers.filter((transfer:any)=>
                            String(transfer.localHubId||transfer.destinationWarehouseId||"")===hubId &&
                            groupOrderIds.includes(String(transfer.orderId||""))
                          );
                          const isAssigned=sameDistrictAssignedHubIds.includes(hubId) || (groupOrderIds.length>0 && trackedGroupTransfers.length>=groupOrderIds.length);
                          const authorizedCount=trackedGroupTransfers.filter((transfer:any)=>Boolean(transfer.dispatchAuthorizedAt)).length;
                          const isDispatchAuthorized=sameDistrictDispatchAuthorizedHubIds.includes(hubId) || (groupOrderIds.length>0 && authorizedCount>=groupOrderIds.length);
                          const currentGroupStatus=trackedGroupTransfers.some((transfer:any)=>["in_transit","arrived_at_destination","received"].includes(String(transfer.status||"").toLowerCase())) ? "Transfer In Progress" : isDispatchAuthorized ? "Dispatch Authorized · Awaiting Start" : isAssigned ? "Partner Assigned" : "Ready for Partner Assignment";
                          const assignedPartner=sameDistrictPartners.find((partner:any)=>String(partner.id||partner._id||partner.deliveryPartnerId)===String(sameDistrictPartnerByHubId[hubId]||""));
                          const hubAddress=typeof group.hubAddress==="string"?group.hubAddress:[group.hubAddress?.address,group.hubAddress?.addressLine1,group.hubAddress?.locality,group.hubAddress?.city,group.hubDistrict].filter(Boolean).join(", ");
                          return <div key={hubId} className="space-y-3 rounded-xl border border-emerald-200 p-3">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div><p className="text-sm font-bold text-slate-900">{index+1}. {group.hubName}</p><p className="text-xs text-slate-500">{group.hubDistrict} · Taluk: {(group.hubTaluks||[]).join(", ")||"Not configured"} · {group.orderCount} order(s) · {group.totalQuantity} total units</p></div>
                              <Badge className={isDispatchAuthorized?"border-emerald-300 bg-emerald-100 text-emerald-900":isAssigned?"border-blue-200 bg-blue-100 text-blue-900":"border-slate-200 bg-slate-50 text-slate-700"}>{currentGroupStatus}</Badge>
                            </div>
                            <div className="rounded-lg border border-emerald-200 bg-emerald-50/60 p-3">
                              <div className="flex flex-wrap items-center justify-between gap-2"><div><p className="text-xs font-bold text-emerald-950">Destination Local Hub</p><p className="mt-0.5 text-[11px] text-emerald-900">The Local Hub assigned to this customer's Taluk is selected automatically. Use this dropdown to choose another hub serving the same Taluk.</p></div><Badge className={groupUsesManualHub?"border-blue-200 bg-blue-50 text-blue-800":"border-emerald-200 bg-white text-emerald-800"}>{groupUsesManualHub?"Manual override":"Auto-selected · Taluk mapping"}</Badge></div>
                              <label className="mt-2 block text-[11px] font-semibold text-slate-700" htmlFor={"group-hub-"+hubId}>Destination Local Hub</label>
                              <select id={"group-hub-"+hubId} value={hubId} disabled={isAssigned||sameDistrictResolving||commonEligibleHubs.length===0} onChange={(event)=>{const next={...sameDistrictHubOverrides};for(const id of groupOrderIds){if(event.target.value==="__auto__")delete next[id];else next[id]=event.target.value;}void openSameDistrictTransfer(operationRows,next);}} className="mt-1 h-10 w-full rounded-lg border border-emerald-300 bg-white px-3 text-sm font-semibold text-slate-800"><option value="__auto__">Automatically select the Local Hub assigned to this Taluk</option>{commonEligibleHubs.map((hub:any)=><option key={String(hub.hubId)} value={String(hub.hubId)}>{hub.hubName} · {hub.hubDistrict||group.hubDistrict}</option>)}</select>
                              <p className="mt-1 text-[10px] text-slate-600">{groupUsesManualHub?"You manually changed the destination. Select the automatic option to restore the Taluk-assigned hub.":"Automatically selected: "+String(group.hubName||"Taluk-assigned Local Hub")+". Open the dropdown to choose another hub."}</p>
                            </div>
                            <div className="grid gap-2 rounded-lg bg-slate-50 p-2.5 sm:grid-cols-2">
                              <div><p className="text-[10px] font-semibold uppercase text-slate-500">Automatic match</p><p className="mt-1 text-xs font-semibold text-slate-800">{group.matchLabel}</p><p className="mt-1 text-[10px] text-slate-500">Customer Taluk: {group.matchedTaluk||group.orders?.[0]?.taluk||"Not available"}</p></div>
                              <div><p className="text-[10px] font-semibold uppercase text-slate-500">Assigned Taluk</p><p className="mt-1 text-xs font-semibold text-slate-800">{group.matchedTaluk||group.orders?.[0]?.taluk||"Not available"}</p></div>
                              <div className="sm:col-span-2"><p className="text-[10px] font-semibold uppercase text-slate-500">Local Hub address</p><p className="mt-1 text-xs text-slate-700">{hubAddress||"Address not provided"}</p></div>
                              <div><p className="text-[10px] font-semibold uppercase text-slate-500">Available capacity before selection</p><p className="mt-1 text-xs text-slate-700">{group.availableCapacityBeforeSelection??"Not configured"}</p></div>
                              <div><p className="text-[10px] font-semibold uppercase text-slate-500">Capacity remaining after this group</p><p className="mt-1 text-xs text-slate-700">{group.remainingCapacityAfterSelection??"Not calculated"}</p></div>
                            </div>
                            <div className="overflow-x-auto rounded-lg border border-slate-200">
                              <table className="w-full min-w-[520px] text-left text-xs">
                                <thead className="bg-slate-50 text-[10px] uppercase text-slate-500"><tr><th className="px-2.5 py-2">Order</th><th className="px-2.5 py-2">Customer Taluk</th><th className="px-2.5 py-2">Locality / District</th><th className="px-2.5 py-2">Taluk-based hub assignment</th><th className="px-2.5 py-2">Match</th></tr></thead>
                                <tbody className="divide-y">{(group.orders||[]).map((order:any)=><tr key={order.orderId}><td className="px-2.5 py-2"><p className="font-semibold text-slate-800">{order.orderNumber}</p><p className="text-[10px] text-slate-500">{order.productSummary} · {order.quantity}</p></td><td className="px-2.5 py-2">{order.taluk}</td><td className="px-2.5 py-2">{order.locality} / {order.district}</td><td className="px-2.5 py-2 font-semibold">{order.matchMethod==="taluk_service_area"?"Taluk matched":"Manual Taluk match"}</td><td className="px-2.5 py-2">{order.matchLabel}</td></tr>)}</tbody>
                              </table>
                            </div>
                            {sameDistrictPartnersQuery.isLoading ? <p className="text-xs text-slate-500">Loading approved pickup partners…</p> : sameDistrictPartnersQuery.isError ? <p className="rounded-lg bg-rose-50 p-2 text-xs text-rose-800">Could not load approved pickup partners. Refresh and retry.</p> : sameDistrictPartners.length === 0 ? <p className="rounded-lg bg-amber-50 p-2 text-xs text-amber-900">No approved pickup partner is available for this source warehouse.</p> : <div className="grid gap-2 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end">
                              <div><label className="text-xs font-semibold text-slate-700">Assign pickup / transfer partner for {group.orderCount} order(s)</label><select disabled={isAssigned} value={sameDistrictPartnerByHubId[hubId]||""} onChange={(event)=>setSameDistrictPartnerByHubId((current)=>({...current,[hubId]:event.target.value}))} className="mt-1 h-10 w-full rounded-lg border border-slate-300 bg-white px-3 text-sm"><option value="">Select approved partner</option>{sameDistrictPartners.map((partner:any)=><option key={String(partner.id||partner._id||partner.deliveryPartnerId)} value={String(partner.id||partner._id||partner.deliveryPartnerId)}>{partner.name||"Delivery Partner"}{partner.vehicleNumber?" · "+partner.vehicleNumber:""}</option>)}</select>{assignedPartner&&<p className="mt-1 text-[10px] text-slate-500">Vehicle: {[assignedPartner.vehicleNumber,assignedPartner.vehicleType].filter(Boolean).join(" · ")||"Validated by backend"} · Capacity validated against the whole group.</p>}</div>
                              <Button type="button" className="w-full sm:w-auto" disabled={isAssigned||!sameDistrictPartnerByHubId[hubId]||sameDistrictSubmittingHubId!==null||sameDistrictPartnersQuery.isLoading} onClick={()=>void assignSameDistrictPartner(group)}>{sameDistrictSubmittingHubId===hubId?"Assigning…":isAssigned?"Assigned":"Assign Partner ("+group.orderCount+")"}</Button>
                            </div>}
                            {sameDistrictAssignmentResults[hubId]&&<p role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 p-2.5 text-xs text-emerald-900"><CheckCircle2 className="mr-1 inline h-4 w-4"/>{sameDistrictAssignmentResults[hubId]}</p>}
                            {isAssigned && <div className="space-y-2 rounded-lg border border-blue-200 bg-blue-50/70 p-3">
                              <div className="flex flex-wrap items-center justify-between gap-2"><div><p className="text-xs font-bold text-blue-950">Dispatch authorization</p><p className="mt-0.5 text-[11px] text-blue-900">{authorizedCount} of {groupOrderIds.length} order(s) authorized · Orders remain Partner Assigned until the partner starts the trip.</p></div><Badge className={isDispatchAuthorized?"border-emerald-300 bg-emerald-100 text-emerald-900":"border-blue-200 bg-white text-blue-900"}>{isDispatchAuthorized?"Authorized":"Awaiting Confirmation"}</Badge></div>
                              {!isDispatchAuthorized && <Button type="button" className="w-full bg-emerald-700 hover:bg-emerald-800 sm:w-auto" disabled={sameDistrictDispatchingHubId!==null} onClick={()=>void dispatchSameDistrictGroup(group)}>{sameDistrictDispatchingHubId===hubId?"Confirming Dispatch…":"Confirm & Dispatch ("+groupOrderIds.length+")"}</Button>}
                              {sameDistrictDispatchResults[hubId]&&<p className="text-xs font-medium text-blue-950">{sameDistrictDispatchResults[hubId]}</p>}
                            </div>}
                            {trackedGroupTransfers.length>0 && <div className="space-y-2 rounded-lg border border-slate-200 p-3"><div className="flex items-center justify-between gap-2"><p className="text-xs font-bold text-slate-800">Transfer Tracking</p><span className="text-[10px] text-slate-500">Refreshes every 5 seconds</span></div><div className="space-y-1.5">{trackedGroupTransfers.map((transfer:any)=><div key={String(transfer.id||transfer._id)} className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-slate-50 px-2.5 py-2"><div><p className="text-xs font-semibold text-slate-800">{transfer.orderNumber||transfer.orderId}</p><p className="text-[10px] text-slate-500">{transfer.assignedPartnerName||"Pickup partner"}</p></div><Badge variant="outline" className="text-[10px]">{String(transfer.status||"assigned")==="assigned"?(transfer.dispatchAuthorizedAt?"Dispatch Authorized · Ready to Start":"Partner Assigned · Awaiting Dispatch") : String(transfer.status||"").replace(/_/g," ")}</Badge></div>)}</div></div>}
                          </div>;
                        })}
                        {!sameDistrictResolving && sameDistrictUnresolved.length > 0 && <div className="space-y-2 rounded-xl border border-amber-200 bg-amber-50/70 p-3"><p className="text-sm font-bold text-amber-950">Orders requiring address or hub review ({sameDistrictUnresolved.length})</p><p className="text-xs text-amber-900">These orders were not assigned to a Local Hub. Correct the Taluk, district, delivery coordinates, service coverage or hub capacity, then refresh the matching preview.</p>{sameDistrictUnresolved.map((order:any)=><div key={String(order.orderId)} className="rounded-lg border border-amber-200 bg-white p-2 text-xs"><p className="font-semibold text-slate-900">{order.orderNumber}</p><p className="mt-1 text-amber-900">{order.reason}</p>{order.taluk&&<p className="mt-1 text-slate-600">Taluk: {order.taluk} · District: {order.district||"Not available"}</p>}</div>)}</div>}
                        {!sameDistrictResolving && sameDistrictUnresolved.length > 0 && <div className="space-y-3 rounded-xl border border-emerald-200 bg-emerald-50/50 p-3">
                          <div><p className="text-sm font-bold text-emerald-950">Manually Select Local Hub</p><p className="mt-1 text-xs leading-5 text-slate-700">Choose another Local Hub registered for this customer's Taluk. The server validates its approval, district, Taluk mapping and remaining capacity before creating a transfer.</p></div>
                          {sameDistrictLocalHubsQuery.isLoading ? <p className="text-xs text-slate-600">Loading warehouse Local Hubs…</p> : sameDistrictLocalHubsQuery.isError ? <p role="alert" className="text-xs text-rose-800">Could not load Local Hubs. Refresh and try again.</p> : <>
                            <label className="block text-xs font-semibold text-slate-700" htmlFor="manual-same-district-hub">Destination Local Hub</label>
                            <select id="manual-same-district-hub" value={sameDistrictManualHubId} onChange={(event)=>setSameDistrictManualHubId(event.target.value)} className="h-10 w-full rounded-lg border border-emerald-300 bg-white px-3 text-sm">
                              <option value="">Choose an active Local Hub</option>
                              {sameDistrictLocalHubs.map((hub:any)=><option key={String(hub.id||hub._id)} value={String(hub.id||hub._id)}>{hub.name||hub.warehouseName||"Local Hub"} · {hub.district||hub.address?.district||"District not set"} · {String(hub.status||"active")}</option>)}
                            </select>
                            <Button type="button" className="w-full" disabled={!sameDistrictManualHubId||sameDistrictResolving||sameDistrictLocalHubsQuery.isLoading} onClick={()=>{const overrides:Record<string,string>={...sameDistrictHubOverrides};for(const row of selectedRows){const id=String(row.orderId||"");if(id)overrides[id]=sameDistrictManualHubId;}void openSameDistrictTransfer(selectedRows,overrides);}}>Validate Local Hub &amp; Continue</Button>
                          </>}
                        </div>}
                        {!sameDistrictResolving && sameDistrictGroups.length===0 && sameDistrictUnresolved.length===0 && <p className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-600">Select an eligible Same-District order to begin automatic Local Hub matching.</p>}
                        {sameDistrictError&&<p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-2.5 text-xs text-rose-800">{sameDistrictError}</p>}
                        {sameDistrictSuccess&&<p role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 p-2.5 text-xs text-emerald-800">{sameDistrictSuccess}</p>}
                        <div className="flex flex-wrap gap-2"><Button type="button" variant="outline" disabled={sameDistrictResolving} onClick={()=>void openSameDistrictTransfer(selectedRows)}>Recalculate Local Hubs</Button><Button type="button" variant="outline" onClick={()=>setSameDistrictWorkflowOpen(false)}>Close</Button></div>
                        <p className="text-[11px] leading-4 text-slate-500">The destination is selected automatically using Taluk service-area matching, then same-district distance fallback. Distances shown are straight-line estimates, not road-route distance or ETA. Partner vehicle capacity and Local Hub capacity are rechecked by the backend before transfer records are saved. Each order keeps its own transfer record and status.</p>
                      </div>
                    </section>
                  </>}
                  {correctionTarget && <>
                    <section className="overflow-hidden rounded-2xl border border-sky-200 bg-white shadow-sm">
                      <div className="flex items-center justify-between gap-3 border-b border-sky-100 bg-sky-50 px-4 py-3">
                        <div className="flex min-w-0 items-center gap-2.5">
                          <div className="rounded-lg bg-sky-100 p-2 text-sky-700"><MapPin className="h-4 w-4"/></div>
                          <h3 className="text-sm font-bold text-slate-900">Customer Delivery Address</h3>
                        </div>
                        <Badge className="shrink-0 border-sky-200 bg-sky-100 text-sky-800">Current</Badge>
                      </div>
                      <div className="space-y-3 p-4">
                        {(() => {
                          const currentAddress =
                            correctionTarget.deliveryAddress ||
                            correctionTarget.shippingAddress ||
                            correctionTarget.customerAddress ||
                            correctionTarget.deliveryDetails?.address ||
                            correctionTarget.shippingDetails?.address ||
                            correctionTarget.customer?.deliveryAddress ||
                            correctionTarget.customer?.address ||
                            correctionTarget.address;
                          const addressText = typeof currentAddress === "string" ? currentAddress.trim() : currentAddress && typeof currentAddress === "object" ? [
                            currentAddress.addressLine1, currentAddress.addressLine2, currentAddress.street,
                            currentAddress.address, currentAddress.landmark, currentAddress.locality,
                            currentAddress.village, currentAddress.town, currentAddress.city,
                            currentAddress.state, currentAddress.postalCode || currentAddress.pincode
                          ].filter(Boolean).join(", ") : "";
                          const districtText = correctionTarget.deliveryDistrict ||
                            correctionTarget.destinationDistrict ||
                            correctionTarget.customerDistrict ||
                            correctionTarget.customer?.district ||
                            (currentAddress && typeof currentAddress === "object" ? currentAddress.district || currentAddress.districtName : "") ||
                            correctionTarget.district;
                          const localityText = correctionTarget.deliveryLocality ||
                            correctionTarget.locality ||
                            (currentAddress && typeof currentAddress === "object" ? currentAddress.locality || currentAddress.village || currentAddress.town || currentAddress.city : "") ||
                            correctionTarget.customer?.locality ||
                            correctionTarget.customer?.city;
                          const hasAddress = Boolean(addressText);
                          return <>
                            <p className="break-words text-sm font-semibold leading-6 text-slate-800">{hasAddress ? addressText : "Delivery address not provided"}</p>
                            <p className="text-xs text-slate-600"><span className="font-semibold text-slate-700">Locality:</span> {localityText || "Location unavailable"}</p>
                            <p className="text-xs text-slate-600"><span className="font-semibold text-slate-700">District:</span> {districtText || "Location unavailable"}</p>
                            {!hasAddress && <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2.5 text-xs leading-5 text-amber-800">This order has no saved delivery address. Dispatch remains blocked until the address is corrected in the order record.</div>}
                          </>;
                        })()}
                      </div>
                    </section>
                    <section className="overflow-hidden rounded-2xl border border-emerald-200 bg-white shadow-sm">
                    <div className="flex items-center gap-3 border-b border-emerald-100 bg-emerald-50/70 px-4 py-3">
                      <div className="rounded-xl bg-emerald-100 p-2 text-emerald-700"><Truck className="h-5 w-5"/></div>
                      <div className="min-w-0"><h3 className="text-base font-bold text-slate-900">Route Review &amp; Correction</h3><p className="mt-0.5 text-xs leading-5 text-slate-600">Review and correct the delivery details to make this order ready for dispatch.</p></div>
                    </div>
                    <div className="space-y-3 p-4">
                      <div className="flex items-start gap-3 rounded-xl border border-amber-200 bg-amber-50 px-3 py-3">
                        <div className="mt-0.5 rounded-lg bg-amber-100 p-1.5 text-amber-700"><AlertTriangle className="h-4 w-4"/></div>
                        <div><p className="text-sm font-bold text-amber-900">Route review required</p><p className="mt-0.5 text-xs leading-5 text-amber-800">Dispatch is blocked until the delivery details are updated and the route is checked again.</p></div>
                      </div>
                      <div className="overflow-hidden rounded-xl border border-emerald-200">
                        <div className="border-b border-emerald-100 bg-emerald-50/50 px-4 py-3"><h4 className="text-sm font-bold text-emerald-900">Update Delivery Details</h4><p className="mt-0.5 text-xs text-slate-500">Fields marked * are required</p></div>
                        <div className="space-y-3 p-4">
                          <div className="space-y-1.5"><label className="text-xs font-semibold text-slate-800">Customer Delivery Address <span className="text-rose-600">*</span></label><Input value={correctionAddress} onChange={(event) => setCorrectionAddress(event.target.value)} placeholder="House no., street, area, landmark" minLength={5} maxLength={500} required className="h-10 rounded-lg"/></div>
                          <div className="grid gap-3 sm:grid-cols-2">
                            <div className="space-y-1.5"><label className="text-xs font-semibold text-slate-800">Delivery Locality / City <span className="text-rose-600">*</span></label><Input value={correctionLocality} onChange={(event) => setCorrectionLocality(event.target.value)} placeholder="e.g., Lalgudi" className="h-10 rounded-lg"/></div>
                            <div className="space-y-1.5"><label className="text-xs font-semibold text-slate-800">Delivery District <span className="text-rose-600">*</span></label><Input value={correctionDistrict} onChange={(event) => setCorrectionDistrict(event.target.value)} placeholder="e.g., Tiruchirappalli" className="h-10 rounded-lg"/></div>
                          </div>
                          <div className="flex items-start gap-2.5 rounded-xl border border-blue-200 bg-blue-50 px-3 py-3">
                            <div className="mt-0.5 text-blue-600"><Info className="h-4 w-4"/></div>
                            <div><p className="text-xs font-bold text-slate-900">Source Warehouse District</p><p className="mt-0.5 text-xs leading-5 text-slate-600">Automatically taken from your warehouse address in Warehouse Settings. No manual entry is required.</p></div>
                          </div>
                          {correctionError && <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs leading-5 text-rose-800">{correctionError}</p>}
                          {correctionSuccess && <p role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs leading-5 text-emerald-800">{correctionSuccess}</p>}
                          <Button type="button" className="h-11 w-full rounded-lg bg-emerald-700 font-semibold hover:bg-emerald-800" disabled={correctionSaving} onClick={saveRouteCorrection}>{correctionSaving ? "Saving and rechecking route…" : "Save Delivery Details & Recheck Route"} <ArrowRight className="ml-2 h-4 w-4"/></Button>
                        </div>
                      </div>
                    </div>
                  </section>
                  </>}
                  {completedSelection && <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs leading-5 text-slate-600">Delivered orders cannot be processed again. Remove completed orders to continue.</div>}
                  <Button type="button" className="h-12 w-full bg-emerald-700 text-sm font-semibold shadow-sm hover:bg-emerald-800" disabled={!canProcessSelection} onClick={processSelectedOrders}><Truck className="mr-2 h-4 w-4"/>{selectedRouteKey === "same_district" && selectedSources.length > 0 && selectedSources.every((source: Source) => source === "warehouse" || source === "farmer") && selectedStages[0] === "to_route" ? "Auto-Match Local Hubs & Assign Partners" : "Process Selected Orders"} ({selectedRows.length})<ArrowRight className="ml-2 h-4 w-4"/></Button>
                  <p className="text-center text-[11px] leading-4 text-slate-500">{selectedRouteKey === "same_district" && selectedStages[0] === "to_route" ? "Automatically groups orders by delivery Taluk and its registered Local Hub, then opens pickup-partner assignment for each hub group." : "Opens the existing route-specific workflow with its backend validations."}</p>
                </>
              ) : null}
            </CardContent>
          </Card>
        </div>
      )}
      {nearbyAssignmentOpen && (
        <div className="fixed inset-0 z-[110] flex items-center justify-center bg-slate-950/55 p-3 backdrop-blur-[2px] sm:p-6" role="dialog" aria-modal="true" aria-labelledby="nearby-assignment-title">
          <div className="flex max-h-[94vh] w-full max-w-4xl flex-col overflow-hidden rounded-2xl border border-emerald-300 bg-white shadow-2xl">
            <div className="flex items-start justify-between gap-4 border-b border-emerald-100 bg-gradient-to-r from-emerald-50 via-white to-sky-50 px-5 py-4">
              <div className="flex items-center gap-3">
                <div className="rounded-xl bg-emerald-700 p-3 text-white"><Truck className="h-6 w-6"/></div>
                <div><h2 id="nearby-assignment-title" className="text-xl font-bold text-slate-950">Nearby Direct Delivery</h2><p className="mt-1 text-sm text-slate-600">Assign each fully received order to a verified delivery partner owned by this warehouse.</p></div>
              </div>
              <Button size="sm" variant="outline" disabled={nearbyAssignmentBusy} onClick={() => { setNearbyAssignmentOpen(false); setNearbyAssignmentRows([]); setNearbyPartnerByOrderId({}); setNearbyAssignmentError(""); }}>Close</Button>
            </div>
            <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 sm:p-5">
              <div className="rounded-lg border border-sky-200 bg-sky-50 p-3 text-sm text-sky-900">Nearby eligibility is validated by the backend using the current warehouse-to-customer road/distance classification. Only approved partners belonging to this warehouse are listed here. Orders must pass source-specific receipt, packing and quality checks.</div>
              {nearbyPartnersQuery.isLoading ? <p className="py-8 text-center text-sm text-muted-foreground">Loading approved warehouse delivery partners…</p>
                : nearbyPartnersQuery.isError ? <p className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">Could not load warehouse delivery partners. Refresh the partner list and try again.</p>
                : nearbyPartners.length === 0 ? <div className="rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">No verified and available final-delivery partners are approved for this warehouse. Open Delivery Partner Management and approve an eligible partner first.</div>
                : null}
              <div className="space-y-3">
                {nearbyAssignmentRows.map((row: any) => {
                  const key = String(row.orderId);
                  const selectedPartner = nearbyPartners.find((partner: any) => String(partner.deliveryPartnerId) === String(nearbyPartnerByOrderId[key]));
                  return <section key={key} className="rounded-xl border border-slate-200 p-4">
                    <div className="flex flex-wrap items-start justify-between gap-2"><div><p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Customer order</p><p className="mt-1 font-semibold text-slate-950">{row.orderNumber || key}</p><p className="mt-1 text-sm text-slate-600">{row.customerName || "Customer"} · {row.itemSummary || "Order items"} · {row.quantitySummary || "Quantity unavailable"}</p></div><Badge variant="success">Nearby · {stageMeta[row.stage as Stage]?.label || "Ready to route"}</Badge></div>
                    <div className="mt-3 grid gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(180px,.8fr)] sm:items-end">
                      <label className="block text-xs font-semibold text-slate-700">Warehouse-owned delivery partner
                        <select className="mt-1.5 h-11 w-full rounded-lg border border-slate-300 bg-white px-3 text-sm font-medium" value={nearbyPartnerByOrderId[key] || ""} onChange={(event) => setNearbyPartnerByOrderId((current) => ({ ...current, [key]: event.target.value }))} disabled={nearbyPartnersQuery.isLoading || !nearbyPartners.length || nearbyAssignmentBusy}>
                          <option value="">Select an approved partner</option>
                          {nearbyPartners.map((partner: any) => <option key={partner.deliveryPartnerId} value={String(partner.deliveryPartnerId)}>{partner.name} · {partner.vehicleType || "Vehicle not specified"} · {partner.vehicleNumber || "No vehicle ID"}</option>)}
                        </select>
                      </label>
                      <div className="rounded-lg border bg-slate-50 p-3 text-xs">
                        <p className="font-semibold text-slate-700">Selected vehicle</p><p className="mt-1 text-sm font-semibold text-slate-950">{selectedPartner ? [selectedPartner.vehicleNumber, selectedPartner.vehicleType].filter(Boolean).join(" · ") : "Choose a partner"}</p>
                        <p className="mt-1 text-slate-500">{selectedPartner ? Number(selectedPartner.capacity || 0).toLocaleString("en-IN") + " kg registered capacity" : "Capacity and availability are revalidated by the backend."}</p>
                      </div>
                    </div>
                  </section>;
                })}
              </div>
              {nearbyAssignmentError && <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">{nearbyAssignmentError}</p>}
            </div>
            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-200 bg-slate-50 px-4 py-4">
              <p className="text-xs text-slate-600">{nearbyAssignmentRows.length} order(s) · {nearbyAssignmentRows.filter((row: any) => nearbyPartnerByOrderId[String(row.orderId)]).length} partner(s) selected</p>
              <div className="flex gap-2"><Button variant="outline" disabled={nearbyAssignmentBusy} onClick={() => setNearbyAssignmentOpen(false)}>Cancel</Button><Button disabled={nearbyAssignmentBusy || nearbyPartnersQuery.isLoading || !nearbyPartners.length || nearbyAssignmentRows.some((row: any) => !nearbyPartnerByOrderId[String(row.orderId)])} className="bg-emerald-700 hover:bg-emerald-800" onClick={() => void confirmNearbyAssignments()}>{nearbyAssignmentBusy ? "Assigning…" : "Confirm Nearby Partner Assignment"}<ArrowRight className="ml-2 h-4 w-4"/></Button></div>
            </div>
          </div>
        </div>
      )}
      {transferDialogOpen && (
        <div className="fixed inset-0 z-[100] flex items-center justify-center bg-slate-950/55 p-3 backdrop-blur-[2px] sm:p-6" role="dialog" aria-modal="true" aria-labelledby="transfer-dialog-title">
          <div className="flex max-h-[94vh] w-full max-w-6xl flex-col overflow-hidden rounded-2xl border border-emerald-300 bg-white shadow-2xl">
            <div className="flex shrink-0 items-start justify-between gap-4 border-b border-slate-200 bg-gradient-to-r from-emerald-50 via-white to-sky-50 px-5 py-4 sm:px-6">
              <div className="flex min-w-0 items-center gap-4">
                <div className="rounded-xl bg-emerald-700 p-3 text-white shadow-sm"><Truck className="h-7 w-7"/></div>
                <div><h2 id="transfer-dialog-title" className="text-xl font-bold text-slate-950 sm:text-2xl">Assign Transfer Partner</h2><p className="mt-1 text-sm text-slate-600">Group the selected orders by destination warehouse and choose a transfer partner.</p></div>
              </div>
              <div className="flex shrink-0 items-center gap-2 sm:gap-4"><Badge className="border border-emerald-200 bg-emerald-50 px-3 py-2 text-emerald-900">Selected Orders: {transferRows.length}</Badge><button type="button" aria-label="Close dialog" onClick={() => { setTransferDialogOpen(false); setTransferDialogRows([]); setTransferPartnerByDistrict({}); }} className="rounded-lg p-2 text-slate-500 hover:bg-slate-100 hover:text-slate-900"><span className="text-2xl leading-none">×</span></button></div>
            </div>
            <div className="min-h-0 flex-1 space-y-5 overflow-y-auto p-4 sm:p-5">
              {Object.entries(transferGroups).map(([groupKey, rows]: [string, any[]]) => {
                const selectedPartnerId = transferPartnerByDistrict[groupKey] || "";
                const selectedPartner = transferPartners.find((partner: any) => String(partner.id || partner._id) === selectedPartnerId);
                const groupQuantityParts = rows.map((row: any) => String(row.quantitySummary || "").match(/([\d,.]+)\s*(.*)/));
                const groupUnits = [...new Set(groupQuantityParts.filter(Boolean).map((part: any) => String(part[2] || "").trim()).filter(Boolean))];
                const groupQuantity = groupQuantityParts.length && groupQuantityParts.every(Boolean) && groupUnits.length <= 1
                  ? groupQuantityParts.reduce((sum: number, part: any) => sum + Number(String(part[1]).replace(/,/g, "")), 0).toLocaleString() + " " + (groupUnits[0] || "")
                  : "See individual orders";
                const warehouseTitle = rows[0]?.destinationWarehouseName || rows[0]?.destinationWarehouse?.name || rows[0]?.assignedDestinationWarehouseName || rows[0]?.consolidationWarehouseName || (rows[0]?.destinationWarehouseResolutionStatus === "not_found_or_ambiguous" ? "No registered destination warehouse found" : "Destination warehouse name unavailable");
                const warehouseDistrict = rows[0]?.destinationWarehouseDistrict || rows[0]?.destinationDistrict || rows[0]?.deliveryDistrict || rows[0]?.customerDistrict || rows[0]?.district || "Destination district not verified";
                return (
                  <section key={groupKey} className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
                    <div className="flex flex-wrap items-center justify-between gap-3 border-b border-emerald-100 bg-gradient-to-r from-emerald-50 to-green-50 px-4 py-3">
                      <div className="flex min-w-0 items-center gap-3"><div className="rounded-lg bg-white p-2 text-emerald-700 shadow-sm"><Warehouse className="h-6 w-6"/></div><h3 className="font-bold text-slate-950">{warehouseTitle}<span className="ml-2 font-semibold text-emerald-800">— {warehouseDistrict} District</span></h3></div>
                      <Badge className="bg-emerald-700 px-3 py-1.5 text-white">{rows.length} {rows.length === 1 ? "Order" : "Orders"}</Badge>
                    </div>
                    <div className="px-4 py-2 text-xs text-slate-600">
                      Destination warehouse: <span className="font-semibold text-slate-900">{warehouseTitle}</span>
                      {rows[0]?.destinationWarehouseResolutionStatus === "not_found_or_ambiguous" && <span className="ml-2 font-semibold text-amber-700">Resolve the warehouse mapping before assignment.</span>}
                    </div>
                    <div className="overflow-x-auto px-2 pt-1">
                      <table className="w-full min-w-[760px] text-left text-sm">
                        <thead className="text-slate-700"><tr className="border-b border-slate-200"><th className="px-3 py-3">#</th><th className="px-3 py-3">Order Number</th><th className="px-3 py-3">Customer / Buyer</th><th className="px-3 py-3">Products</th><th className="px-3 py-3">Quantity</th><th className="px-3 py-3">Delivery District</th></tr></thead>
                        <tbody className="divide-y divide-slate-100">{rows.map((row: any, index: number) => <tr key={row.source + ":" + row.id}><td className="px-3 py-3 text-slate-500">{index + 1}</td><td className="px-3 py-3 font-semibold text-emerald-900">{row.orderNumber}</td><td className="px-3 py-3">{row.customerName}</td><td className="px-3 py-3">{row.itemSummary}</td><td className="px-3 py-3 font-medium">{row.quantitySummary}</td><td className="px-3 py-3">{row.district}</td></tr>)}</tbody>
                      </table>
                    </div>
                    <div className="grid gap-3 border-t border-slate-200 bg-slate-50/70 p-4 lg:grid-cols-[1.2fr_1.1fr_.65fr_.65fr] lg:items-end">
                      <label className="block text-xs font-semibold text-slate-700">Transfer Partner <span className="text-rose-600">*</span>
                        <select value={selectedPartnerId} onChange={(event) => setTransferPartnerByDistrict((current) => ({ ...current, [groupKey]: event.target.value }))} disabled={transferPartnersQuery.isLoading || !transferPartners.length} className="mt-1.5 h-11 w-full rounded-lg border border-slate-300 bg-white px-3 text-sm font-medium text-slate-800 outline-none focus:border-emerald-600 focus:ring-2 focus:ring-emerald-100">
                          <option value="">{transferPartnersQuery.isLoading ? "Loading approved partners…" : transferPartners.length ? "Select approved transfer partner" : "No available partners"}</option>
                          {transferPartners.map((partner: any) => <option key={partner.id || partner._id} value={String(partner.id || partner._id)}>{partner.name || "Delivery Partner"}{partner.isAvailable === false ? " (Unavailable)" : " (Available)"}</option>)}
                        </select>
                      </label>
                      <div className="block text-xs font-semibold text-slate-700">Vehicle
                        <div className="mt-1.5 flex h-11 items-center gap-2 rounded-lg border border-slate-300 bg-white px-3 text-sm font-medium text-slate-800"><Truck className="h-4 w-4 shrink-0 text-slate-500"/><span className="truncate">{selectedPartner ? [selectedPartner.vehicleNumber, selectedPartner.vehicleType].filter(Boolean).join(" · ") : "Select a partner to view registered vehicle"}</span></div>
                      </div>
                      <div className="rounded-xl border border-emerald-100 bg-emerald-50 px-3 py-2.5"><p className="text-[11px] font-medium text-emerald-800">Transfer Qty</p><p className="mt-1 text-lg font-bold text-emerald-950">{groupQuantity}</p></div>
                      <div className="rounded-xl border border-sky-100 bg-sky-50 px-3 py-2.5"><p className="text-[11px] font-medium text-sky-800">Vehicle Capacity</p><p className="mt-1 text-sm font-bold text-sky-950">{selectedPartner ? "Checked during assignment" : "Select partner"}</p></div>
                    </div>
                  </section>
                );
              })}
              {transferAssignmentError && <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">{transferAssignmentError}</div>}
              <div className="flex flex-col gap-4 rounded-xl border border-emerald-200 bg-emerald-50/90 p-4 sm:flex-row sm:items-center sm:justify-between">
                <div className="flex items-start gap-3"><div className="rounded-lg bg-white p-2 text-emerald-700"><Package className="h-5 w-5"/></div><div><h3 className="font-bold text-emerald-950">Transfer Summary</h3><p className="mt-1 text-sm text-emerald-900">Warehouses: {Object.keys(transferGroups).length}<span className="mx-2">|</span>Orders: {transferRows.length}<span className="mx-2">|</span>Total Quantity: {transferRows.map((row: any) => String(row.quantitySummary || "").trim()).join(", ")}</p><p className="mt-1 text-xs text-emerald-800">Choose an available approved partner for each destination warehouse. Final vehicle capacity and transfer assignment are validated by the transfer workflow.</p></div></div>
                <div className="flex shrink-0 justify-end gap-2"><Button type="button" variant="outline" disabled={transferAssignmentSubmitting} onClick={() => { setTransferDialogOpen(false); setTransferDialogRows([]); setTransferPartnerByDistrict({}); setTransferAssignmentError(""); }}>Cancel</Button><Button type="button" disabled={transferPartnersQuery.isLoading || transferAssignmentSubmitting || Object.keys(transferGroups).some((district) => !transferPartnerByDistrict[district])} className="bg-emerald-700 hover:bg-emerald-800" onClick={confirmTransferPartnerAssignment}>{transferAssignmentSubmitting ? "Assigning Partner…" : "Assign Pickup Partner"} <ArrowRight className="ml-2 h-4 w-4"/></Button></div>
              </div>
            </div>
          </div>
        </div>
      )}
      {workflowFrame && <Card className="overflow-hidden border-emerald-200 shadow-sm">
        <CardContent className="space-y-3 p-3 sm:p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div><h2 className="font-semibold text-slate-900">{workflowFrame.title}</h2><p className="text-xs text-slate-500">Complete the existing workflow here without leaving Fulfillment &amp; Dispatch. Original validations and API actions are retained.</p></div>
            <Button size="sm" variant="outline" onClick={() => setWorkflowFrame(null)}>Close workflow</Button>
          </div>
          <iframe key={workflowFrame.href} src={workflowFrame.href} title={workflowFrame.title} className="h-[900px] w-full rounded-lg border border-slate-200 bg-white" />
        </CardContent>
      </Card>}
      <p className="text-xs text-slate-500">Farmer Fulfillment and Warehouse Outgoing / Dispatch processes can be completed within this workspace using their existing operational screens and backend validations.</p>
    </div>
  );
}