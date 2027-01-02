"use client";

import { FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Calendar, Search, CheckCircle, XCircle, Clock, ArrowDown, ArrowRight, RefreshCw, RotateCcw, MoreVertical, Package, Info, ShieldCheck, Warehouse, Truck, Route } from "lucide-react";
import { Card, CardContent } from "../../components/ui/card";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Badge } from "../../components/ui/badge";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "../../components/ui/select";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "../../components/ui/dialog";
import { cn, formatDate } from "../../lib/utils";
import { PrefetchLink as Link } from "../../components/shared/prefetch-link";
import { api } from "../../lib/api/client";
import toast from "react-hot-toast";
import { WarehousePageHeader } from "../../components/warehouse/warehouse-page-header";
import { QRCodeSVG } from "qrcode.react";
import { isIncomingFromOtherWarehouse } from "../../lib/utils/incoming-warehouse-transfer";
import { isFarmerPackedIncoming, requiresIncomingQualityCheck } from "../../lib/utils/incoming-fulfillment";

const statusColors: Record<string, string> = {
  scheduled: "bg-blue-500/10 text-blue-600 border-blue-500/20",
  partner_assigned: "bg-amber-500/10 text-amber-700 border-amber-500/20",
  ready_for_pickup: "bg-amber-500/10 text-amber-700 border-amber-500/20",
  in_transit: "bg-purple-500/10 text-purple-600 border-purple-500/20",
  arrived_at_destination: "bg-sky-500/10 text-sky-700 border-sky-500/20",
  received: "bg-green-500/10 text-green-600 border-green-500/20",
  quality_check: "bg-yellow-500/10 text-yellow-600 border-yellow-500/20",
  stored: "bg-green-500/10 text-green-600 border-green-500/20",
  approved: "bg-green-500/10 text-green-700 border-green-500/20",
  rejected: "bg-red-500/10 text-red-600 border-red-500/20",
  ready_for_route_classification: "bg-emerald-500/10 text-emerald-700 border-emerald-500/20",
};

const statusLabels: Record<string, string> = {
  scheduled: "Awaiting Partner Arrival",
  ready_for_pickup: "Partner Assigned",
  partner_assigned: "Partner Assigned",
  in_transit: "In Transit",
  arrived_at_destination: "Arrived at Destination",
  received: "Received",
  quality_check: "Quality Check Pending",
  stored: "Approved (Quality Passed)",
  approved: "Approved (Quality Passed)",
  rejected: "Rejected (Quality Failed)",
  ready_for_route_classification: "Ready for Fulfillment & Dispatch",
};

const humanIdFallback = (value: any, label: string) => {
  if (!value) return label;
  const text = String(value);
  return /^[a-f0-9]{24}$/i.test(text) ? label : text;
};

const isEventFulfillmentIncoming = (item: any) => {
  const sourceMode = String(item?.sourceMode || "").trim().toLowerCase();
  const collectionType = String(item?.collectionType || "").trim().toLowerCase();
  return sourceMode === "event_fulfillment_transfer" ||
    collectionType === "event_fulfillment_transfer" ||
    Boolean(item?.eventFulfillmentId || item?.eventRequestId || item?.eventOrderNumber);
};

const getFarmGroupKey = (item: any) =>
  (isEventFulfillmentIncoming(item)
    ? "event-fulfillment:"
    : isFarmerPackedIncoming(item) ? "farmer-fulfillment:" : "warehouse-fulfillment:") +
  String(item.farmId || item.farmerId || item.farmName || item.farmerName || item.pickupLocation?.name || item.pickupLocation?.address || "unknown-farm");

const isCustomerOrderIncoming = (item: any) => Boolean(
  item?.orderId || item?.order_id || item?.order?._id || item?.order?.id ||
  /^ORD[-_]/i.test(String(item?.orderNumber || item?.order_number || item?.order?.orderNumber || ""))
);

const getIncomingMatchKeys = (record: any): string[] => {
  if (!record || typeof record !== "object") return [];
  const values = [
    record.customerOrderId, record.customer_order_id,
    record.orderId, record.order_id,
    record.order?.id, record.order?._id, record.order?._id?.toString?.(),
    record.customerOrder?.id, record.customerOrder?._id,
    record.linkedOrderId, record.linked_order_id,
    record.sourceOrderId, record.source_order_id,
    record.orderNumber, record.order_number, record.displayOrderNumber,
    record.order?.orderNumber, record.order?.order_number,
    record.id, record._id,
  ];
  return [...new Set(values.map((value: any) => String(value || "").trim()).filter(Boolean))];
};

const sameIncomingOrder = (left: any, right: any) => {
  const rightKeys = new Set(getIncomingMatchKeys(right));
  return getIncomingMatchKeys(left).some((key: string) => rightKeys.has(key));
};

// Incoming Stock is an order-level workspace. The API can contain multiple
// materialized incoming-stock rows for the same customer order (for example,
// legacy rows created by repeated pickup/arrival synchronization). Collapse
// those rows before rendering or calculating counts so one order is actionable
// only once. Prefer the most advanced persisted stage, then the newest record.
const getIncomingOrderIdentity = (item: any): string => {
  // Collapse repeated copies of the same order/product line, not every line
  // belonging to the same order. Collection/manifest IDs are intentionally
  // excluded because duplicate materializations can have different IDs.
  const orderNumber = item?.orderNumber || item?.order_number || item?.order?.orderNumber ||
    item?.displayOrderNumber || item?.eventOrderNumber || item?.event_order_number ||
    item?.requestNumber || item?.request_number || item?.eventRequest?.requestNumber;
  const orderId = item?.orderId || item?.order_id || item?.order?._id || item?.order?.id ||
    item?.b2bOrderId || item?.b2b_order_id;
  const eventId = item?.eventFulfillmentId || item?.event_fulfillment_id ||
    item?.eventRequestId || item?.event_request_id;
  const orderKey = orderNumber
    ? "order-number:" + String(orderNumber).trim().toLowerCase()
    : orderId
      ? "order-id:" + String(orderId).trim().toLowerCase()
      : eventId
        ? "event:" + String(eventId).trim().toLowerCase()
        : "incoming:" + String(item?.id || item?._id || "").trim().toLowerCase();

  const productKey = String(item?.productId || item?.product_id || item?.product?._id ||
    item?.product?.id || item?.productName || item?.product_name ||
    item?.product?.name || "product-unknown").trim().toLowerCase();
  const variantKey = String(item?.variantId || item?.variant_id || item?.variant?._id ||
    item?.variant?.id || "default-variant").trim().toLowerCase();

  return [orderKey, productKey, variantKey].join("|");
};

const getIncomingStagePriority = (item: any): number => {
  const status = normalizeIncomingStatus(item?.status || item?.displayStatus);
  if (["stored", "approved", "completed"].includes(status)) return 7;
  if (["quality_check"].includes(status)) return 6;
  if (["received"].includes(status) || item?.receivedAt || item?.warehouseReceivedAt) return 5;
  if (["arrived_at_destination"].includes(status) || item?.arrivedWarehouseAt) return 4;
  if (["in_transit"].includes(status)) return 3;
  if (["partner_assigned", "ready_for_pickup"].includes(status)) return 2;
  if (["scheduled"].includes(status)) return 1;
  return 0;
};

const deduplicateIncomingRows = (rows: any[]): any[] => {
  const byOrder = new Map<string, any>();
  for (const row of rows || []) {
    const key = getIncomingOrderIdentity(row);
    const existing = byOrder.get(key);
    if (!existing) {
      byOrder.set(key, row);
      continue;
    }

    const currentTime = new Date(row?.updatedAt || row?.createdAt || 0).getTime() || 0;
    const existingTime = new Date(existing?.updatedAt || existing?.createdAt || 0).getTime() || 0;
    const rowWins = getIncomingStagePriority(row) > getIncomingStagePriority(existing) ||
      (getIncomingStagePriority(row) === getIncomingStagePriority(existing) && currentTime > existingTime);
    const preferred = rowWins ? row : existing;
    const fallback = rowWins ? existing : row;

    // Keep useful metadata from either legacy record, but never add quantities:
    // duplicate materializations represent the same order, not extra stock.
    byOrder.set(key, {
      ...fallback,
      ...preferred,
      orderId: preferred?.orderId || fallback?.orderId,
      orderNumber: preferred?.orderNumber || fallback?.orderNumber,
      productName: preferred?.productName || fallback?.productName,
      productId: preferred?.productId || fallback?.productId,
      farmName: preferred?.farmName || fallback?.farmName,
      farmerName: preferred?.farmerName || fallback?.farmerName,
      sourceMode: preferred?.sourceMode || fallback?.sourceMode,
      fulfillmentMethod: preferred?.fulfillmentMethod || fallback?.fulfillmentMethod,
    });
  }
  return [...byOrder.values()];
};

const normalizeIncomingStatus = (value: any) =>
  String(value || "").trim().toLowerCase().replace(/[-\s]+/g, "_");

const getCanonicalIncomingStatus = (item: any, transfer?: any) => {
  const incomingStatus = normalizeIncomingStatus(item?.status);
  const quality = normalizeIncomingStatus(item?.qualityCheck || item?.quality_check);
  const transferStatuses = [
    transfer?.destinationTransferStatus, transfer?.destination_transfer_status,
    transfer?.transferStatus, transfer?.transfer_status, transfer?.transferLegStatus,
    transfer?.warehouseTransferStatus, transfer?.warehouseFulfillmentStage,
    transfer?.transferPartnerStatus, transfer?.status,
    item?.destinationTransferStatus, item?.destination_transfer_status,
    item?.transferStatus, item?.transfer_status, item?.transferLegStatus,
    item?.warehouseTransferStatus, item?.transferPartnerStatus,
    item?.warehouseFulfillmentStage,
  ].map(normalizeIncomingStatus).filter(Boolean);

  // Once a packed Farmer Fulfillment order has been physically received and
  // its package label verified, show the next workflow stage instead of the
  // stale generic "Received" transport status.
  if (
    isFarmerPackedIncoming(item) &&
    (item?.labelVerification?.verified === true ||
      item?.labelsVerified === true ||
      item?.farmerFulfillmentLabelVerification?.verified === true)
  ) return "ready_for_route_classification";

  // Receipt and quality decisions are later than transport; never let a stale
  // transfer status move a shipment backwards after the warehouse received it.
  if (["rejected", "quality_check", "stored", "approved"].includes(incomingStatus)) return incomingStatus;
  if (["passed", "approved"].includes(quality)) return "approved";
  if (["failed", "rejected"].includes(quality)) return "rejected";
  if (["received", "received_at_destination", "destination_warehouse_received", "destination_received"].includes(incomingStatus)) return "received";

  if (transferStatuses.some((status) => ["received", "received_at_destination", "destination_warehouse_received", "destination_received"].includes(status))) return "received";
  // A recorded arrival timestamp is stronger evidence than a stale incoming
  // snapshot status. This handles legacy records where status remained
  // "in_transit" even though the partner's Arrived action was persisted.
  const hasDestinationArrival = Boolean(
    transfer?.transferArrivedAtDestination ||
    transfer?.transferPartnerArrivedAtDestination ||
    transfer?.arrivedAtDestination ||
    transfer?.destinationArrivedAt ||
    transfer?.destinationWarehouseArrivedAt ||
    item?.transferArrivedAtDestination ||
    item?.transferPartnerArrivedAtDestination ||
    item?.arrivedAtDestination ||
    item?.destinationArrivedAt ||
    item?.destinationWarehouseArrivedAt
  );
  if (hasDestinationArrival) return "arrived_at_destination";
  if (transferStatuses.some((status) => [
    "arrived", "arrived_at_destination", "destination_arrived",
    "awaiting_destination_receipt", "destination_warehouse_arrived_pending_receipt",
    "destination_warehouse_arrived", "transfer_arrived_at_destination",
  ].includes(status))) return "arrived_at_destination";
  if (transferStatuses.some((status) => ["in_transit", "started", "transfer_in_transit", "destination_warehouse_transfer_in_transit"].includes(status))) return "in_transit";
  if (transferStatuses.some((status) => ["assigned", "team_assigned", "partner_assigned", "destination_warehouse_transfer_assigned"].includes(status))) return "partner_assigned";
  if (["arrived_at_destination", "destination_arrived", "awaiting_destination_receipt"].includes(incomingStatus)) return "arrived_at_destination";
  if (["partner_assigned", "team_assigned", "destination_warehouse_transfer_assigned"].includes(incomingStatus)) return "partner_assigned";
  if (["ready_for_pickup", "in_transit", "transfer_in_transit"].includes(incomingStatus)) return incomingStatus === "ready_for_pickup" ? "partner_assigned" : "in_transit";
  return incomingStatus || "scheduled";
};

const getFarmDisplayName = (item: any) =>
  item.farmName || item.farmerName || item.pickupLocation?.farmName ||
  item.pickupLocation?.name || "Farm details unavailable";

const getProductDisplayName = (item: any) =>
  humanIdFallback(item.productName || item.product?.name || item.productId, "Product details unavailable");

// Use the event date that best represents the shipment's current stage.
// For received shipments, prefer the actual receipt time; otherwise use the
// expected delivery date, then creation/update timestamps as fallbacks.
const getIncomingActivityDate = (item: any): Date | null => {
  const rawDate =
    (["received", "quality_check", "stored", "rejected"].includes(String(item?.status))
      ? item?.receivedAt || item?.qualityCheckedAt || item?.storedAt
      : null) ||
    item?.expectedDate ||
    item?.arrivedWarehouseAt ||
    item?.createdAt ||
    item?.updatedAt;
  if (!rawDate) return null;
  const parsed = new Date(rawDate);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
};

const matchesIncomingDateFilter = (item: any, period: string): boolean => {
  if (period === "all") return true;
  const date = getIncomingActivityDate(item);
  if (!date) return false;

  // Calendar boundaries use the browser's local timezone so Today/Week/Month
  // match the dates shown to the warehouse manager.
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

const emptyIncomingForm = {
  productId: "",
  farmerId: "",
  variantId: "",
  orderId: "",
  quantity: "1",
  expectedDate: "",
  batchNumber: "",
  qualityGrade: "",
  storageType: "ambient",
};

const emptyReceiveForm = {
  quantity: "1",
  usableQuantity: "1",
  qualityCheck: "pending",
  notes: "",
};

export default function WarehouseIncomingPage() {
  const [searchTerm, setSearchTerm] = useState("");
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [dateFilter, setDateFilter] = useState<string>("all");
  const [deliveryPartnerFilter, setDeliveryPartnerFilter] = useState<string>("all");
  const [farmFilter, setFarmFilter] = useState<string>("all");
  const [selectedTransferIds, setSelectedTransferIds] = useState<string[]>([]);
  const [currentPage, setCurrentPage] = useState(1);
  const [rowsPerPage, setRowsPerPage] = useState(5);
  const [fulfillmentFilter, setFulfillmentFilter] = useState<"all" | "received_warehouse" | "farmer" | "warehouse">("all");
  const [showScheduleDialog, setShowScheduleDialog] = useState(false);
  const [showReceiveDialog, setShowReceiveDialog] = useState(false);
  const [showQualityDialog, setShowQualityDialog] = useState(false);
  const [showStoreDialog, setShowStoreDialog] = useState(false);
  const [storeForm, setStoreForm] = useState({ usableQuantity: "", storageLocation: "", storageType: "ambient" });
  const [bulkStoreItems, setBulkStoreItems] = useState<any[]>([]);
  const [bulkStoreForm, setBulkStoreForm] = useState({ storageLocation: "", storageType: "ambient", usableQuantities: {} as Record<string, string> });
  const [showBulkStoreDialog, setShowBulkStoreDialog] = useState(false);
  const [bulkStoreErrors, setBulkStoreErrors] = useState<string[]>([]);
  const [showTrackDialog, setShowTrackDialog] = useState(false);
  const [showReceiptDialog, setShowReceiptDialog] = useState(false);
  const [openMenuId, setOpenMenuId] = useState<string | null>(null);
  const [incomingForm, setIncomingForm] = useState(emptyIncomingForm);
  const [receiveForm, setReceiveForm] = useState(emptyReceiveForm);
  const [selectedIncoming, setSelectedIncoming] = useState<any>(null);
  const [selectedIncomingId, setSelectedIncomingId] = useState<string | null>(null);
  const [selectedIncomingIds, setSelectedIncomingIds] = useState<string[]>([]);
  // The checked rows are the persistent master selection. This separate scope
  // determines which fulfillment card's actions are currently shown and run.
  const [activeProcessIds, setActiveProcessIds] = useState<string[]>([]);
  const [operationsView, setOperationsView] = useState<"groups" | "progress">("groups");
  const [selectedTransferId, setSelectedTransferId] = useState<string | null>(null);
  const [transferReceiptStep, setTransferReceiptStep] = useState<"idle" | "review" | "verify_labels" | "ready_dispatch">("idle");
  const [transferReceiptFlowIds, setTransferReceiptFlowIds] = useState<string[]>([]);
  const [transferLabelsConfirmed, setTransferLabelsConfirmed] = useState(false);
  const [qualityNotes, setQualityNotes] = useState("");
  const [showBulkReceiveDialog, setShowBulkReceiveDialog] = useState(false);
  const [showBulkQualityDialog, setShowBulkQualityDialog] = useState(false);
  const [bulkQualityItems, setBulkQualityItems] = useState<any[]>([]);
  const [bulkFarmItems, setBulkFarmItems] = useState<any[]>([]);
  const [bulkMeasuredTotal, setBulkMeasuredTotal] = useState("");
  const [bulkReceiveNotes, setBulkReceiveNotes] = useState("");
  const [isSaving, setIsSaving] = useState(false);
  const [transferActionBusy, setTransferActionBusy] = useState<string | null>(null);
  const [farmLabelPrintItems, setFarmLabelPrintItems] = useState<any[]>([]);
  const [labelPrintedIds, setLabelPrintedIds] = useState<string[]>([]);
  const [farmerLabelPrintReadyIds, setFarmerLabelPrintReadyIds] = useState<string[]>([]);
  const [farmerLabelVerificationChecked, setFarmerLabelVerificationChecked] = useState(false);
  const [nextStepNotice, setNextStepNotice] = useState<{ title: string; description: string; buttonLabel?: string; href?: string } | null>(null);
  const farmLabelPrintWindowRef = useRef<Window | null>(null);

  const getNextStepOrderReferences = (items: any[]): string[] => {
    const collect = (item: any): string[] => {
      if (!item || typeof item !== "object") return [];
      const direct = [
        item.orderId, item.order_id, item.customerOrderId, item.customer_order_id,
        item.order?.id, item.order?._id, item.customerOrder?.id, item.customerOrder?._id,
        item.orderNumber, item.order_number, item.order?.orderNumber, item.orderNo,
        item.displayOrderNumber,
      ].map((value: any) => String(value || "").trim()).filter((value: string) =>
        Boolean(value) && !["—", "unknown order", "order reference unavailable"].includes(value.toLowerCase())
      );
      const nested = Array.isArray(item.incomingItems) ? item.incomingItems.flatMap(collect) : [];
      return [...direct, ...nested];
    };
    return Array.from(new Set((items || []).flatMap(collect)));
  };

  const createNextStepHref = (path: string, items: any[]) => {
    const orderReferences = getNextStepOrderReferences(items);
    return orderReferences.length
      ? path + "?orderIds=" + encodeURIComponent(orderReferences.join(","))
      : path;
  };

  const { data: incomingData, isLoading, refetch } = useQuery({
    // All Incoming Stock filters are applied client-side to the already loaded rows.
    // Keep a stable query key so changing a filter never replaces the whole page with
    // the initial loading state or starts an unnecessary duplicate API request.
    queryKey: ["warehouseIncoming"],
    queryFn: () =>
      api.get("/warehouse/me/incoming", {
        params: {
          limit: 50,
        },
      }),
    refetchInterval: 10000,
    refetchOnWindowFocus: true,
  });

  const { data: transferPayload, isLoading: isLoadingTransfers, refetch: refetchTransfers } = useQuery({
    queryKey: ["incomingStockInterDistrictTransfers"],
    queryFn: () => api.get("/warehouse/me/farmer-fulfillment-transfers"),
    refetchInterval: 15000,
  });
  const receivedWarehouseOrders = useMemo(() => {
    const raw = transferPayload?.data?.transfers ?? transferPayload?.transfers ?? [];
    const rows: any[] = Array.isArray(raw) ? raw : [];
    const destinationTransfers = rows.filter((row: any) =>
      String(row.currentWarehouseRole || "").toLowerCase() === "destination"
    );
    const rawIncoming = incomingData?.data?.incoming;
    const incomingItems: any[] = Array.isArray(rawIncoming)
      ? rawIncoming
      : Array.isArray(rawIncoming?.items)
        ? rawIncoming.items
        : Array.isArray(rawIncoming?.results)
          ? rawIncoming.results
          : [];

    // Transfer manifests and incoming-stock records do not always use the
    // same primary-key field: one API may return orderId while the other
    // returns order_id/customerOrderId and a displayOrderNumber. Index every
    // supported alias so the transfer row retains its canonical customer
    // order reference regardless of the active Incoming filter.
    const byOrder = new Map<string, any>();
    const transferRecords: any[] = [];
    destinationTransfers.forEach((row: any) => {
      const existing = { ...row, incomingItems: [] };
      transferRecords.push(existing);
      getIncomingMatchKeys(row).forEach((key: string) => byOrder.set(key, existing));
    });
    const incomingTransfers = incomingItems.filter((item: any) =>
      isIncomingFromOtherWarehouse(item) ||
      getIncomingMatchKeys(item).some((key: string) => byOrder.has(key))
    );
    incomingTransfers.forEach((item: any) => {
      const keys = getIncomingMatchKeys(item);
      const existing = keys.map((key: string) => byOrder.get(key)).find(Boolean);
      if (existing) {
        if (!(existing.incomingItems || []).some((current: any) =>
          getIncomingMatchKeys(current).some((key: string) => keys.includes(key))
        )) {
          existing.incomingItems = [...(existing.incomingItems || []), item];
        }
        // Backfill the canonical Mongo order ID from the incoming record.
        const customerOrderId = [
          item.customerOrderId, item.customer_order_id, item.orderId, item.order_id,
          item.order?.id, item.order?._id, item.customerOrder?.id, item.customerOrder?._id,
        ].map((value: any) => String(value || "").trim()).find((value: string) => /^[a-f0-9]{24}$/i.test(value));
        if (customerOrderId && !/^[a-f0-9]{24}$/i.test(String(existing.orderId || ""))) {
          existing.orderId = customerOrderId;
        }
        existing.sourceMode = item.sourceMode || existing.sourceMode;
        existing.sourceWarehouseName = item.sourceWarehouseName || existing.sourceWarehouseName;
        existing.transferStatus = item.transferStatus || existing.transferStatus;
        getIncomingMatchKeys(existing).forEach((key: string) => byOrder.set(key, existing));
      } else {
        const created = {
          ...item,
          orderId: item.orderId || item.order_id || item.customerOrderId || item.customer_order_id ||
            item.order?.id || item.order?._id || item.customerOrder?.id || item.customerOrder?._id,
          currentWarehouseRole: "destination",
          transferStatus: item.transferStatus || item.status,
          incomingItems: [item],
        };
        transferRecords.push(created);
        getIncomingMatchKeys(created).forEach((key: string) => byOrder.set(key, created));
      }
    });
    return transferRecords;
  }, [transferPayload, incomingData]);
  const handleInboundTransferAction = async (order: any, action: "receive" | "hub") => {
    // The transfer list row ID can be the manifest ID. Receipt/handoff APIs
    // operate on the customer order ID, so always prefer the canonical orderId.
    const id = String(order.orderId || order.order?.id || order.order?._id || order.id || order._id || "");
    if (!id) { toast.error("Transfer is missing its customer order identifier."); return; }
    const key = id + ":" + action;
    try {
      setTransferActionBusy(key);
      const endpoint = action === "receive" ? "receive-at-destination" : "handoff-local-hub";
      const basePath = action === "receive"
        ? "/warehouse/me/warehouse-fulfillment-transfers/"
        : "/warehouse/me/farmer-fulfillment/";
      await api.post(basePath + id + "/" + endpoint);
      toast.success(action === "receive" ? "Destination warehouse receipt confirmed." : "Order sent to the local hub.");
      await refetch();
    } catch (error: any) { toast.error(error?.message || (action === "receive" ? "Could not confirm destination receipt." : "Could not send order to local hub.")); }
    finally { setTransferActionBusy(null); }
  };
  const farmOptions = useMemo(() => {
    const rawIncoming = incomingData?.data?.incoming;
    const items: any[] = Array.isArray(rawIncoming) ? rawIncoming : Array.isArray(rawIncoming?.items) ? rawIncoming.items : Array.isArray(rawIncoming?.results) ? rawIncoming.results : [];
    const transferItems = receivedWarehouseOrders.flatMap((transfer: any) => Array.isArray(transfer.incomingItems) ? transfer.incomingItems : [transfer]);
    return Array.from(new Set([...items, ...transferItems].map((item: any) => getFarmDisplayName(item).trim()).filter((name: string) => name && name !== "Farm details unavailable"))).sort((a: string, b: string) => a.localeCompare(b));
  }, [incomingData, receivedWarehouseOrders]);

  const visibleReceivedWarehouseOrders = useMemo(() => {
    const query = searchTerm.trim().toLowerCase();
    const selectedPartner = String(deliveryPartnerFilter || "all").trim().toLowerCase();
    return receivedWarehouseOrders.filter((transfer: any) => {
      const rows = Array.isArray(transfer.incomingItems) && transfer.incomingItems.length
        ? transfer.incomingItems
        : [transfer];
      if (farmFilter !== "all" && !rows.some((item: any) => getFarmDisplayName(item) === farmFilter)) return false;

      const partnerNames = rows.map((item: any) =>
        String(item.deliveryPartnerName || item.pickupTeamName || item.collectionTeamName || item.assignedPartnerName || transfer.deliveryPartnerName || transfer.pickupTeamName || "").trim().toLowerCase()
      ).filter(Boolean);
      if (selectedPartner !== "all" && !partnerNames.includes(selectedPartner)) return false;

      const transferStatus = getCanonicalIncomingStatus(rows[0] || transfer, transfer);
      if (statusFilter !== "all" && transferStatus !== statusFilter) return false;
      if (!matchesIncomingDateFilter(transfer, dateFilter) && !rows.some((item: any) => matchesIncomingDateFilter(item, dateFilter))) return false;

      if (query) {
        const searchable = [
          transfer.orderNumber, transfer.displayOrderNumber, transfer.sourceWarehouseName,
          transfer.destinationWarehouseName, transfer.productName,
          ...rows.flatMap((item: any) => [
            item.orderNumber, item.displayOrderNumber, getFarmDisplayName(item),
            getProductDisplayName(item), item.deliveryPartnerName, item.pickupTeamName,
          ]),
        ].filter(Boolean).join(" ").toLowerCase();
        if (!searchable.includes(query)) return false;
      }
      return true;
    });
  }, [receivedWarehouseOrders, farmFilter, deliveryPartnerFilter, statusFilter, dateFilter, searchTerm]);

  const deliveryPartnerOptions = useMemo(() => {
    const rawIncoming = incomingData?.data?.incoming;
    const items: any[] = Array.isArray(rawIncoming) ? rawIncoming : Array.isArray(rawIncoming?.items) ? rawIncoming.items : Array.isArray(rawIncoming?.results) ? rawIncoming.results : [];
    const names = items.map((item: any) => String(item.deliveryPartnerName || item.pickupTeamName || item.collectionTeamName || item.assignedPartnerName || "").trim()).filter((name: string) => name && !["not assigned", "assigned pickup partner"].includes(name.toLowerCase()));
    return Array.from(new Set(names)).sort((a: string, b: string) => a.localeCompare(b));
  }, [incomingData]);

  const incomingTypeCounts = useMemo(() => {
    const rawIncoming = incomingData?.data?.incoming;
    const items: any[] = Array.isArray(rawIncoming)
      ? rawIncoming
      : Array.isArray(rawIncoming?.items)
        ? rawIncoming.items
        : Array.isArray(rawIncoming?.results)
          ? rawIncoming.results
          : [];
    const uniqueItems = deduplicateIncomingRows(items);
    return {
      all: uniqueItems.length,
      received_warehouse: receivedWarehouseOrders.length,
      farmer: uniqueItems.filter((item: any) => isFarmerPackedIncoming(item)).length,
      warehouse: uniqueItems.filter((item: any) =>
        !isFarmerPackedIncoming(item) && !isIncomingFromOtherWarehouse(item) &&
        !receivedWarehouseOrders.some((transfer: any) => sameIncomingOrder(item, transfer))
      ).length,
    };
  }, [incomingData, receivedWarehouseOrders]);

  const incomingList = useMemo(() => {
    const rawIncoming = incomingData?.data?.incoming;
    const rawItems: any[] = Array.isArray(rawIncoming)
      ? rawIncoming
      : Array.isArray(rawIncoming?.items)
        ? rawIncoming.items
        : Array.isArray(rawIncoming?.results)
          ? rawIncoming.results
          : [];
    const items = deduplicateIncomingRows(rawItems);
    const query = searchTerm.trim().toLowerCase();
    const selectedPartner = String(deliveryPartnerFilter || "all").trim().toLowerCase();

    const readableItems = items
      .map((item: any) => {
        const matchingWarehouseTransfer = receivedWarehouseOrders.find((transfer: any) => sameIncomingOrder(item, transfer));
        // Older incoming-stock rows may not carry sourceMode/warehouseTransferId.
        // Enrich them from the canonical transfer record so the UI never offers
        // destination QC for stock already packed and checked at the source.
        const normalizedItem = matchingWarehouseTransfer
          ? {
              ...item,
              ...(!item.sourceMode && matchingWarehouseTransfer.sourceMode ? { sourceMode: matchingWarehouseTransfer.sourceMode } : {}),
              ...(!item.warehouseTransferId && (matchingWarehouseTransfer.warehouseTransferId || matchingWarehouseTransfer.transferId || matchingWarehouseTransfer.id)
                ? { warehouseTransferId: matchingWarehouseTransfer.warehouseTransferId || matchingWarehouseTransfer.transferId || matchingWarehouseTransfer.id }
                : {}),
              fulfillmentMethod: item.fulfillmentMethod || matchingWarehouseTransfer.fulfillmentMethod || "warehouse",
              packingRequired: item.packingRequired ?? matchingWarehouseTransfer.packingRequired ?? false,
            }
          : item;
        const canonicalIncomingStatus = getCanonicalIncomingStatus(normalizedItem, matchingWarehouseTransfer);
        return {
        ...normalizedItem,
        // Label verification is the next completed workflow step for packed
        // Farmer Fulfillment orders. Do not let the upstream source QC flag
        // keep the visible Incoming Stock status stuck at "Approved".
        displayStatus: canonicalIncomingStatus === "ready_for_route_classification"
          ? canonicalIncomingStatus
          : isReceiptQualityPassed(normalizedItem)
            ? "approved"
            : canonicalIncomingStatus,
        displayFarmName: getFarmDisplayName(item),
        displayProductName: getProductDisplayName(item),
        displayOrderNumber: humanIdFallback(
          item.orderNumber || item.order_number || item.order?.orderNumber ||
          item.eventOrderNumber || item.event_order_number ||
          item.requestNumber || item.request_number ||
          item.eventRequest?.requestNumber || item.eventRequest?.orderNumber,
          (item.eventRequestId || item.event_request_id)
            ? "EVENT-" + String(item.eventRequestId || item.event_request_id).slice(-6).toUpperCase()
            : (item.eventFulfillmentId || item.event_fulfillment_id)
              ? "EVENT-" + String(item.eventFulfillmentId || item.event_fulfillment_id).slice(-6).toUpperCase()
              : (item.orderId || item.order_id)
                ? "ORDER-" + String(item.orderId || item.order_id).slice(-6).toUpperCase()
                : "RECEIPT-" + String(item.incomingStockId || item.incoming_stock_id || item.id || item._id || "UNKNOWN").slice(-6).toUpperCase()
        ),
      };
      })
      .filter((item: any) => {
        const partnerName = String(item.deliveryPartnerName || item.pickupTeamName || item.collectionTeamName || item.assignedPartnerName || "").trim().toLowerCase();
        if (selectedPartner !== "all" && partnerName !== selectedPartner) return false;
        if (farmFilter !== "all" && getFarmDisplayName(item) !== farmFilter) return false;
        const receivedFromOtherWarehouse = isIncomingFromOtherWarehouse(item) ||
          receivedWarehouseOrders.some((transfer: any) => sameIncomingOrder(item, transfer));
        if (fulfillmentFilter === "received_warehouse") return receivedFromOtherWarehouse;
        if (fulfillmentFilter === "farmer") return isFarmerPackedIncoming(item);
        if (fulfillmentFilter === "warehouse") return !isFarmerPackedIncoming(item) && !receivedFromOtherWarehouse;
        return true;
      })
      .filter((item: any) => statusFilter === "all" || item.displayStatus === statusFilter)
      .filter((item: any) => matchesIncomingDateFilter(item, dateFilter))
      .filter((item: any) =>
        !query || [
          item.displayFarmName, item.displayProductName, item.displayOrderNumber,
          item.pickupLocation?.address, item.batchNumber, item.deliveryPartnerName, item.pickupTeamName, statusLabels[item.status] || item.status,
        ].filter(Boolean).some((value) => String(value).toLowerCase().includes(query))
      );

    // Keep work that still needs a warehouse action at the top. Shipments whose
    // receipt is complete appear after pending receipt/inspection work.
    const stagePriority = (item: any) => {
      const stage = String(item.displayStatus || item.status || "").toLowerCase();
      if (["scheduled", "in_transit", "ready_for_pickup"].includes(stage)) return 0;
      if (stage === "received") return 1;
      if (stage === "quality_check") return 2;
      if (stage === "approved" || stage === "stored") return 3;
      if (stage === "rejected") return 4;
      return 5;
    };
    return readableItems.sort((a: any, b: any) =>
      stagePriority(a) - stagePriority(b) ||
      new Date(a.expectedDate || a.createdAt || 0).getTime() - new Date(b.expectedDate || b.createdAt || 0).getTime()
    );
  }, [incomingData, receivedWarehouseOrders, searchTerm, statusFilter, fulfillmentFilter, dateFilter, deliveryPartnerFilter, farmFilter]);

  const selectedIncomingRow =
    incomingList.find((item: any) => String(item.id || item._id) === selectedIncomingId) ||
    incomingList[0] ||
    null;
  const selectedTransfer =
    visibleReceivedWarehouseOrders.find((item: any) => String(item.id || item.orderId || item._id) === selectedTransferId) ||
    visibleReceivedWarehouseOrders[0] ||
    null;
  const selectedFarmItems = selectedIncomingRow
    ? incomingList.filter((item: any) => getFarmGroupKey(item) === getFarmGroupKey(selectedIncomingRow))
    : [];
  const selectedEligibleToReceive = selectedFarmItems.filter((item: any) => {
    const status = String(item.displayStatus || getCanonicalIncomingStatus(item, receivedWarehouseOrders.find((transfer: any) => sameIncomingOrder(item, transfer))) || item.status || "").toLowerCase();
    const arrived = status === "arrived_at_destination" ||
      Boolean(item.arrivedWarehouseAt || item.warehouseArrivalConfirmed || String(item.collectionStatus || "").toLowerCase() === "arrived_warehouse");
    const alreadyReceived = ["received", "quality_check", "approved", "stored", "rejected", "packed", "completed"].includes(status) ||
      Boolean(item.receivedAt || item.receivedDate || item.warehouseReceivedAt) ||
      String(item.qualityCheck || item.quality_check || "").toLowerCase() === "passed";
    return arrived && ["scheduled", "in_transit", "ready_for_pickup", "arrived_at_destination"].includes(status) && !alreadyReceived;
  });
  const selectedBatchItems = incomingList.filter((item: any) => selectedIncomingIds.includes(String(item.id || item._id)));
  const selectedBatchOtherWarehouseItems = selectedBatchItems.filter((item: any) =>
    isIncomingFromOtherWarehouse(item) || receivedWarehouseOrders.some((transfer: any) => sameIncomingOrder(item, transfer))
  );
  const selectedBatchFarmerGroupItems = selectedBatchItems.filter((item: any) =>
    !selectedBatchOtherWarehouseItems.includes(item) && isFarmerPackedIncoming(item)
  );
  const selectedBatchWarehouseGroupItems = selectedBatchItems.filter((item: any) =>
    !selectedBatchOtherWarehouseItems.includes(item) && !isFarmerPackedIncoming(item)
  );
  const selectedBatchTotalQuantity = selectedBatchItems.reduce((sum: number, item: any) =>
    sum + Number(item.quantity ?? item.declaredQuantity ?? 0), 0
  );
  // Actions are calculated from the active fulfillment card only. The master
  // selection and all fulfillment cards remain unchanged when another card is opened.
  const processBatchItems = activeProcessIds.length
    ? selectedBatchItems.filter((item: any) => activeProcessIds.includes(String(item.id || item._id)))
    : [];
  const processBatchOtherWarehouseItems = processBatchItems.filter((item: any) =>
    isIncomingFromOtherWarehouse(item) || receivedWarehouseOrders.some((transfer: any) => sameIncomingOrder(item, transfer))
  );
  const processBatchFarmerGroupItems = processBatchItems.filter((item: any) =>
    !processBatchOtherWarehouseItems.includes(item) && isFarmerPackedIncoming(item)
  );
  const canSelectForBatchReceipt = (item: any) => {
    const status = String(item.displayStatus || getCanonicalIncomingStatus(item, receivedWarehouseOrders.find((transfer: any) => sameIncomingOrder(item, transfer))) || item.status || "").toLowerCase();
    // The delivery partner's Arrived at Destination confirmation is the
    // arrival handoff signal for the warehouse receiving workflow.
    const arrived = status === "arrived_at_destination" ||
      Boolean(item.arrivedWarehouseAt || item.warehouseArrivalConfirmed || String(item.collectionStatus || "").toLowerCase() === "arrived_warehouse");
    const received = ["received", "quality_check", "stored", "approved", "rejected", "packed", "completed"].includes(status) ||
      Boolean(item.receivedAt || item.receivedDate || item.warehouseReceivedAt || item.bulkShipmentReceivedAt) ||
      String(item.qualityCheck || item.quality_check || "").toLowerCase() === "passed";
    return arrived && !received && ["scheduled", "in_transit", "ready_for_pickup", "arrived_at_destination"].includes(status);
  };
  const canSelectForBatchQuality = (item: any) => {
    if (!requiresIncomingQualityCheck(item)) return false;
    const status = String(item.status || "").toLowerCase();
    const qc = String(item.qualityCheck || item.quality_check || "").toLowerCase();
    const physicallyReceived = Boolean(item.receivedAt || item.receivedDate || item.warehouseReceivedAt || item.bulkShipmentReceivedAt) ||
      ["received", "quality_check"].includes(status);
    return physicallyReceived && ["received", "quality_check"].includes(status) && !["passed", "failed"].includes(qc);
  };
  const isFarmerLabelVerified = (item: any) => Boolean(item?.labelVerification?.verified === true || item?.labelsVerified === true || item?.farmerFulfillmentLabelVerification?.verified === true);
  const canSelectForNextProcess = (item: any) => {
    const status = String(item.status || item.displayStatus || "").toLowerCase();
    if (["rejected", "failed"].includes(status)) return false;
    const physicallyReceived = Boolean(item.receivedAt || item.receivedDate || item.warehouseReceivedAt || item.bulkShipmentReceivedAt) ||
      ["received", "quality_check", "stored", "approved", "completed"].includes(status);
    if (isFarmerPackedIncoming(item)) return physicallyReceived && isFarmerLabelVerified(item);
    return requiresIncomingQualityCheck(item)
      ? isReceiptQualityPassed(item) && status !== "rejected"
      : physicallyReceived;
  };
  const isIncomingWarehouseOrderPacked = (item: any) => {
    const linkedOrder = item.order || item.customerOrder || {};
    const status = String(item.status || item.displayStatus || linkedOrder.status || "").toLowerCase();
    const packingStatus = String(item.packingStatus || item.fulfillmentStatus || linkedOrder.packingStatus || linkedOrder.fulfillmentStatus || "").toLowerCase();
    return ["packed", "completed", "ready_for_dispatch", "dispatched"].includes(status) ||
      ["packed", "completed", "ready_for_dispatch", "dispatched"].includes(packingStatus) ||
      Boolean(item.packedAt || item.packingCompletedAt || item.isPacked === true ||
        linkedOrder.packedAt || linkedOrder.packingCompletedAt || linkedOrder.isPacked === true);
  };
  const canSelectForFarmerLabelVerification = (item: any) => {
    if (!isFarmerPackedIncoming(item) || isFarmerLabelVerified(item)) return false;
    const status = String(item.status || item.displayStatus || "").toLowerCase();
    const physicallyReceived = Boolean(item.receivedAt || item.receivedDate || item.warehouseReceivedAt) || ["received", "stored", "approved", "completed"].includes(status);
    return physicallyReceived;
  };
  const canSelectForBatchAction = (item: any) =>
    canSelectForBatchReceipt(item) || canSelectForBatchQuality(item) || canSelectForFarmerLabelVerification(item) || canSelectForNextProcess(item) ||
    String(item.status || "").toLowerCase() === "rejected";
  // Every action in the Operations panel is scoped to the rows explicitly
  // selected in the table. Never fall back to the complete incoming dataset.
  const selectedBatchWarehouseEligible = selectedBatchWarehouseGroupItems.filter((item: any) => canSelectForBatchAction(item));
  const selectedBatchFarmerEligible = selectedBatchFarmerGroupItems.filter((item: any) => canSelectForBatchAction(item));
  const selectedBatchOtherWarehouseEligible = selectedBatchOtherWarehouseItems.filter((item: any) => canSelectForBatchAction(item));
  const selectedTransferRows = visibleReceivedWarehouseOrders.filter((item: any) => selectedTransferIds.includes(String(item.id || item.orderId || item._id || item.orderNumber)));
  const selectedTransferIncomingItems = selectedTransferRows.flatMap((transfer: any) => Array.isArray(transfer.incomingItems) && transfer.incomingItems.length ? transfer.incomingItems : [transfer]);
  const selectedTransferReceivableItems = selectedTransferIncomingItems.filter(canSelectForBatchReceipt);
  const selectedTransferQualityItems = selectedTransferIncomingItems.filter((item: any) => requiresIncomingQualityCheck(item) && canSelectForBatchQuality(item));
  const selectedTransferApprovedItems = selectedTransferIncomingItems.filter((item: any) => canSelectForNextProcess(item) && isCustomerOrderIncoming(item));
  const selectedTransferPrimaryAction = selectedTransferReceivableItems.length
    ? { label: "Receive Selected Transfers", count: selectedTransferReceivableItems.length, stage: "receive" }
    : selectedTransferQualityItems.length
      ? { label: "Quality Check Selected Transfers", count: selectedTransferQualityItems.length, stage: "quality" }
      : selectedTransferApprovedItems.length
        ? { label: "Continue to Fulfillment & Dispatch", count: selectedTransferApprovedItems.length, stage: "dispatch" }
        : null;
  const batchEligibleItems = processBatchItems.filter((item: any) => canSelectForBatchReceipt(item));
  const selectedBatchOtherWarehouseReceipts = batchEligibleItems.filter((item: any) => processBatchOtherWarehouseItems.includes(item));
  const selectedBatchFarmerReceipts = batchEligibleItems.filter((item: any) =>
    !processBatchOtherWarehouseItems.includes(item) && isFarmerPackedIncoming(item)
  );
  const selectedBatchWarehouseReceipts = batchEligibleItems.filter((item: any) =>
    !processBatchOtherWarehouseItems.includes(item) &&
    !isFarmerPackedIncoming(item) &&
    requiresIncomingQualityCheck(item)
  );
  // Bulk QC is exclusive to warehouse-fulfillment stock. Farmer-packed,
  // inter-warehouse and event-transfer records must never enter this stage.
  const selectedBatchQualityItems = processBatchItems.filter((item: any) =>
    requiresIncomingQualityCheck(item) &&
    !processBatchOtherWarehouseItems.includes(item) &&
    canSelectForBatchQuality(item)
  );
  const selectedBatchApprovedOtherWarehouse = processBatchItems.filter((item: any) =>
    processBatchOtherWarehouseItems.includes(item) && canSelectForNextProcess(item) && isCustomerOrderIncoming(item)
  );
  const selectedBatchFarmerLabelItems = processBatchItems.filter((item: any) => {
    if (processBatchOtherWarehouseItems.includes(item) || !isFarmerPackedIncoming(item) || isFarmerLabelVerified(item)) return false;
    const status = String(item.status || item.displayStatus || "").toLowerCase();
    return Boolean(item.receivedAt || item.receivedDate || item.warehouseReceivedAt || ["received", "stored", "approved", "completed"].includes(status));
  });
  const selectedBatchApprovedFarmer = processBatchItems.filter((item: any) =>
    !processBatchOtherWarehouseItems.includes(item) && canSelectForNextProcess(item) && isFarmerPackedIncoming(item)
  );
  const selectedBatchApprovedWarehouse = processBatchItems.filter((item: any) =>
    requiresIncomingQualityCheck(item) &&
    !processBatchOtherWarehouseItems.includes(item) &&
    canSelectForNextProcess(item)
  );
  // Warehouse Fulfillment customer orders must enter Order Packing after QC approval.
  // Farmer-packed and received inter-warehouse orders are already packed, so they
  // continue directly to route classification instead of repeating warehouse packing.
  const selectedBatchPackedWarehouseOrders = selectedBatchApprovedWarehouse.filter((item: any) =>
    isCustomerOrderIncoming(item) && isIncomingWarehouseOrderPacked(item)
  );
  const selectedBatchApprovedWarehouseOrders = selectedBatchApprovedWarehouse.filter((item: any) =>
    isCustomerOrderIncoming(item) && !isIncomingWarehouseOrderPacked(item)
  );
  const selectedBatchApprovedDispatch = [
    ...selectedBatchApprovedOtherWarehouse,
    ...selectedBatchApprovedFarmer,
    ...selectedBatchPackedWarehouseOrders,
  ];
  const selectedBatchApprovedStock = selectedBatchApprovedWarehouse.filter((item: any) => !isCustomerOrderIncoming(item));
  // Only warehouse-fulfilled bulk orders need warehouse-side labels after QC.
  // All other fulfillment types arrive already packed/labeled.
  const selectedBatchApprovedForLabels = processBatchItems.filter((item: any) =>
    canSelectForNextProcess(item) && requiresIncomingQualityCheck(item)
  );
  const selectedBatchLabelItems = selectedBatchApprovedForLabels.filter((item: any) => !labelPrintedIds.includes(String(item.id || item._id)));
  const selectedBatchRejected = processBatchItems.filter((item: any) =>
    String(item.status || "").toLowerCase() === "rejected" ||
    String(item.qualityCheck || item.quality_check || "").toLowerCase() === "failed"
  );
  const selectedWarehouseReceiptGroups = selectedBatchWarehouseReceipts.reduce((groups: any[], item: any) => {
    const key = getFarmGroupKey(item);
    const existing = groups.find((group) => group.key === key);
    if (existing) existing.items.push(item);
    else groups.push({ key, label: item.displayFarmName || getFarmDisplayName(item) || "Farm", items: [item] });
    return groups;
  }, []);
  const activeProcessKind = processBatchOtherWarehouseItems.length > 0
    ? "other"
    : processBatchFarmerGroupItems.length > 0
      ? "farmer"
      : processBatchItems.length > 0
        ? "warehouse"
        : "";
  const activeProcessLabel = activeProcessKind === "farmer"
    ? "Farmer Fulfillment"
    : activeProcessKind === "warehouse"
      ? "Warehouse Fulfillment"
      : activeProcessKind === "other"
        ? "Other Warehouse"
        : "";
  // Compute workflow progress from saved receipt, quality, label and packing
  // state. Ready for the next action must not be counted as completed.
  const getIncomingWorkflowState = (item: any, kind: string) => {
    const status = String(item.status || item.displayStatus || item.transferStatus || "").toLowerCase();
    const itemId = String(item.id || item._id || "");
    const received = Boolean(item.receivedAt || item.receivedDate || item.warehouseReceivedAt || item.bulkShipmentReceivedAt) ||
      ["received", "quality_check", "approved", "stored", "rejected", "packed", "completed", "ready_for_dispatch", "dispatched", "ready_for_route_classification"].includes(status);
    const labelsVerified = isFarmerLabelVerified(item) || status === "ready_for_route_classification";
    const qualityPassed = isReceiptQualityPassed(item) || ["approved", "stored", "packed", "completed"].includes(status);
    const linkedOrder = item.order || item.customerOrder || {};
    const labelsPrinted = labelPrintedIds.includes(itemId) ||
      Boolean(item.labelsPrinted === true || item.labelPrinted === true || item.labelsPrintedAt || item.labelPrintedAt ||
        linkedOrder.labelsPrinted === true || linkedOrder.labelPrinted === true || linkedOrder.labelsPrintedAt || linkedOrder.labelPrintedAt);
    const packed = isIncomingWarehouseOrderPacked(item);

    if (kind === "farmer") {
      const complete = received && labelsVerified;
      const completedSteps = complete ? 3 : received ? 1 : 0;
      return {
        stageLabels: ["Receive", "Verify Label", "Complete"],
        stageCompleted: [received, complete, complete],
        completedSteps,
        currentStep: complete ? 3 : completedSteps,
        complete,
        statusLabel: complete ? "Verified · Ready for Dispatch" : received ? "Received · Label pending" : "Awaiting receipt",
      };
    }
    if (kind === "other") {
      const complete = received && labelsVerified;
      const completedSteps = complete ? 3 : received ? 1 : 0;
      return {
        stageLabels: ["Receive Transfer", "Verify Labels", "Complete"],
        stageCompleted: [received, complete, complete],
        completedSteps,
        currentStep: complete ? 3 : completedSteps,
        complete,
        statusLabel: complete ? "Verified · Ready for Dispatch" : received ? "Received · Label check pending" : "Awaiting transfer receipt",
      };
    }
    const completedSteps = packed ? 4 : labelsPrinted ? 3 : qualityPassed ? 2 : received ? 1 : 0;
    return {
      stageLabels: ["Bulk Receive", "Quality Check", "Print Label", "Packing"],
      stageCompleted: [completedSteps >= 1, completedSteps >= 2, completedSteps >= 3, completedSteps >= 4],
      completedSteps,
      currentStep: completedSteps,
      complete: packed,
      statusLabel: status === "rejected" ? "Rejected · On hold" : packed ? "Packed · Complete" : completedSteps === 3 ? "Labels printed · Packing next" : completedSteps === 2 ? "Quality approved · Labels next" : completedSteps === 1 ? "Received · Quality pending" : "Awaiting bulk receipt",
    };
  };

  const getIncomingWorkflowProgress = (items: any[], kind: string) => {
    const stageLabels = kind === "warehouse"
      ? ["Bulk Receive", "Quality Check", "Print Label", "Packing"]
      : kind === "farmer"
        ? ["Receive", "Verify Label", "Complete"]
        : ["Receive Transfer", "Verify Labels", "Complete"];
    const states = items.map((item: any) => getIncomingWorkflowState(item, kind));
    const totalStages = items.length * stageLabels.length;
    const completedSteps = states.reduce((sum: number, state: any) => sum + state.completedSteps, 0);
    const stageCompletedCounts = stageLabels.map((_: string, index: number) =>
      states.filter((state: any) => state.stageCompleted[index]).length
    );
    const completedOrders = states.filter((state: any) => state.complete).length;
    const currentStep = states.length ? Math.min(...states.map((state: any) => state.currentStep)) : 0;
    const nextStep = kind === "farmer"
      ? (states.some((state: any) => state.currentStep === 0) ? "Confirm Farmer Receipt" :
        states.some((state: any) => state.currentStep === 1) ? "Verify / Print Labels" : "Go to Fulfillment & Dispatch")
      : kind === "other"
        ? (states.some((state: any) => state.currentStep === 0) ? "Confirm Transfer Receipt" :
          states.some((state: any) => state.currentStep === 1) ? "Verify / Print Labels" : "Go to Fulfillment & Dispatch")
        : (items.some((item: any) => String(item.status || item.displayStatus || "").toLowerCase() === "rejected" || String(item.qualityCheck || item.quality_check || "").toLowerCase() === "failed") ? "Resolve quality hold" :
          states.some((state: any) => state.currentStep === 0) ? "Bulk Receiving" :
          states.some((state: any) => state.currentStep === 1) ? "Bulk Quality Inspection" :
          states.some((state: any) => state.currentStep === 2) ? "Print Labels" :
          states.some((state: any) => state.currentStep === 3) ? "Go to Order Packing" : "Fulfillment & Dispatch");
    return {
      stageLabels, stageCompletedCounts, completedSteps, totalStages,
      percent: items.length ? Math.round((completedOrders / items.length) * 100) : 0,
      completedOrders, inProgressOrders: Math.max(0, items.length - completedOrders),
      currentStep,
      nextStep,
      statusLabel: items.length > 0 && completedOrders === items.length ? "Completed" : completedSteps > 0 ? "In Progress" : "Not Started",
    };
  };
  const selectedBatchFarmerProgress = getIncomingWorkflowProgress(selectedBatchFarmerGroupItems, "farmer");
  const selectedBatchWarehouseProgress = getIncomingWorkflowProgress(selectedBatchWarehouseGroupItems, "warehouse");
  const selectedBatchOtherProgress = getIncomingWorkflowProgress(selectedBatchOtherWarehouseItems, "other");
  const activeProcessProgress = activeProcessIds.length > 0
    ? getIncomingWorkflowProgress(processBatchItems, activeProcessKind)
    : null;
  const overallSelectedCompleted = selectedBatchFarmerProgress.completedOrders +
    selectedBatchWarehouseProgress.completedOrders + selectedBatchOtherProgress.completedOrders;
  const overallSelectedProgress = selectedBatchItems.length
    ? Math.round((overallSelectedCompleted / selectedBatchItems.length) * 100) : 0;
  const toggleTransferSelection = (id: string) => {
    setSelectedTransferIds((current) => current.includes(id) ? current.filter((value) => value !== id) : [...current, id]);
  };
  const toggleAllVisibleTransfers = () => {
    const eligibleIds = visibleReceivedWarehouseOrders.map((item: any) => String(item.id || item.orderId || item._id || item.orderNumber));
    setSelectedTransferIds((current) => eligibleIds.every((id: string) => current.includes(id))
      ? current.filter((id) => !eligibleIds.includes(id))
      : Array.from(new Set([...current, ...eligibleIds])));
  };
  const beginTransferReceipt = (transfers: any[]) => {
    const rows = (transfers || []).filter(Boolean);
    if (!rows.length) {
      toast.error("Select at least one incoming warehouse transfer.");
      return;
    }
    const ids = rows.map((transfer: any) => String(transfer.id || transfer.orderId || transfer._id || transfer.orderNumber || "").trim()).filter(Boolean);
    if (!ids.length) {
      toast.error("The selected transfer does not have a usable transfer ID.");
      return;
    }
    const pending = rows.some((transfer: any) => {
      const items = Array.isArray(transfer.incomingItems) && transfer.incomingItems.length ? transfer.incomingItems : [transfer];
      return items.some((item: any) => canSelectForBatchReceipt(item));
    });
    setTransferReceiptFlowIds(ids);
    setTransferLabelsConfirmed(false);
    setTransferReceiptStep(pending ? "review" : "verify_labels");
  };

  const processSelectedTransfers = async () => {
    const rows = selectedTransferRows.length ? selectedTransferRows : selectedTransfer ? [selectedTransfer] : [];
    beginTransferReceipt(rows);
  };

  const confirmSelectedTransferReceipt = async () => {
    const rows = visibleReceivedWarehouseOrders.filter((transfer: any) =>
      transferReceiptFlowIds.includes(String(transfer.id || transfer.orderId || transfer._id || transfer.orderNumber || "").trim())
    );
    if (!rows.length) {
      toast.error("The selected transfers could not be reloaded. Refresh the page and select them again.");
      return;
    }
    const pending = rows.filter((transfer: any) => {
      const items = Array.isArray(transfer.incomingItems) && transfer.incomingItems.length ? transfer.incomingItems : [transfer];
      return items.some((item: any) => canSelectForBatchReceipt(item));
    });
    if (!pending.length) {
      setTransferReceiptStep("verify_labels");
      return;
    }

    // The dedicated "Received from Other WH" view is built from transfer
    // manifests, while All Incoming is built from incoming-stock rows. A
    // manifest can have a display order number but no customer order ID. The
    // All Incoming flow resolves that ID by matching its incoming row to the
    // canonical transfer record; do the same here before calling the API.
    const rawIncoming = incomingData?.data?.incoming;
    const allIncomingRows: any[] = Array.isArray(rawIncoming)
      ? rawIncoming
      : Array.isArray(rawIncoming?.items)
        ? rawIncoming.items
        : Array.isArray(rawIncoming?.results)
          ? rawIncoming.results
          : [];
    const collectCustomerOrderIds = (record: any, depth = 0): string[] => {
      if (!record || typeof record !== "object" || depth > 5) return [];
      const direct = [
        record.customerOrderId, record.customer_order_id,
        record.orderId, record.order_id,
        record.order?.id, record.order?._id,
        record.customerOrder?.id, record.customerOrder?._id,
        record.linkedOrderId, record.linked_order_id,
        record.sourceOrderId, record.source_order_id,
      ].map((value: any) => String(value || "").trim()).filter(Boolean);
      const nested = Array.isArray(record.incomingItems)
        ? record.incomingItems.flatMap((item: any) => collectCustomerOrderIds(item, depth + 1))
        : [];
      return [...direct, ...nested];
    };

    setIsSaving(true);
    let succeeded = 0;
    const failures: string[] = [];
    try {
      for (const transfer of pending) {
        const relatedIncomingRows = [...incomingList, ...allIncomingRows]
          .filter((item: any) => sameIncomingOrder(item, transfer));
        const candidateRecords = [
          transfer,
          ...(Array.isArray(transfer.incomingItems) ? transfer.incomingItems : []),
          ...relatedIncomingRows,
        ];
        const orderCandidates = candidateRecords.flatMap((record: any) => collectCustomerOrderIds(record));
        // Prefer a real Mongo customer-order ID. Never send a manifest ID or
        // human-readable order number to the order receipt endpoint.
        const orderId = orderCandidates.find((value: string) => /^[a-f0-9]{24}$/i.test(value)) || "";
        const orderLabel = String(
          transfer.orderNumber || transfer.displayOrderNumber ||
          transfer.incomingItems?.[0]?.orderNumber ||
          relatedIncomingRows[0]?.displayOrderNumber ||
          relatedIncomingRows[0]?.orderNumber ||
          "Unknown order"
        );
        if (!orderId) {
          failures.push(orderLabel + ": linked customer order ID was not present in the transfer or matching incoming shipment. Refresh the shipment data and verify its orderId.");
          continue;
        }
        try {
          const response = await api.post("/warehouse/me/warehouse-fulfillment-transfers/" + encodeURIComponent(orderId) + "/receive-at-destination");
          const payload = response?.data?.data || response?.data || {};
          if (response?.data?.success === false || payload?.success === false) {
            throw new Error(response?.data?.message || payload?.message || "Destination receipt was not confirmed");
          }
          succeeded += 1;
        } catch (error: any) {
          failures.push(orderLabel + ": " + (error?.response?.data?.detail || error?.message || "Receipt failed"));
        }
      }
      await Promise.all([refetch(), refetchTransfers()]);
      if (failures.length) {
        toast.error("Transfer receipt confirmed for " + succeeded + " of " + pending.length + ". " + failures.join(" | "));
        if (succeeded > 0) setTransferReceiptStep("verify_labels");
      } else {
        toast.success("Physical receipt confirmed for " + succeeded + " transfer(s). Continue to label verification.");
        setTransferReceiptStep("verify_labels");
      }
    } finally {
      setIsSaving(false);
    }
  };

  const confirmTransferLabelsAndContinue = () => {
    if (!transferLabelsConfirmed) {
      toast.error("Confirm that the existing package labels are present and readable before continuing.");
      return;
    }
    setTransferReceiptStep("ready_dispatch");
    toast.success("Label verification recorded for this session. Transfers are ready for route classification.");
  };

  const continueTransfersToDispatch = () => {
    const rows = visibleReceivedWarehouseOrders.filter((transfer: any) =>
      transferReceiptFlowIds.includes(String(transfer.id || transfer.orderId || transfer._id || transfer.orderNumber || "").trim())
    );
    // Transfer list records can be keyed by a transfer-leg/manifest ID while
    // their customer order ID is nested in incomingItems. Resolve both shapes
    // before handing off to Fulfillment & Dispatch.
    const extractCustomerOrderIds = (record: any): string[] => {
      if (!record || typeof record !== "object") return [];
      const direct = [
        record.customerOrderId, record.customer_order_id,
        record.orderId, record.order_id,
        record.order?.id, record.order?._id,
        record.customerOrder?.id, record.customerOrder?._id,
      ].map((value: any) => String(value || "").trim()).filter(Boolean);
      const nested = Array.isArray(record.incomingItems)
        ? record.incomingItems.flatMap((item: any) => extractCustomerOrderIds(item))
        : [];
      return [...direct, ...nested];
    };
    const orderIds = Array.from(new Set(rows.flatMap(extractCustomerOrderIds)));
    if (!orderIds.length) {
      toast.error("The selected transfer has no linked customer order ID in its incoming shipment details. Refresh Incoming Stock; if it persists, check the transfer API's orderId and incomingItems fields.");
      return;
    }
    window.location.href = "/warehouse/fulfillment-dispatch?orderIds=" + encodeURIComponent(orderIds.join(","));
  };

  // Keep receipt processing in the Operations panel; selecting Receive focuses the selected orders.
  const openUnifiedIncomingProcess = (items: any[]) => {
    const ids = Array.from(new Set((items || []).map((item: any) => String(item?.id || item?._id || "").trim()).filter(Boolean)));
    if (!ids.length) { toast.error("Select at least one eligible incoming shipment."); return; }
    setNextStepNotice(null);
    // Keep the user's full table selection. Only set a master selection when
    // this action was opened from a single-order detail with no checked rows.
    if (!selectedIncomingIds.length) setSelectedIncomingIds(ids);
    setActiveProcessIds(ids);
    setSelectedIncomingId(ids[0]);
  };

  const toggleIncomingSelection = (id: string) => {
    const item = incomingList.find((row: any) => String(row.id || row._id) === id);
    if (!item || !canSelectForBatchAction(item)) return;
    setNextStepNotice(null);
    setActiveProcessIds([]);
    setSelectedIncomingIds((current) => current.includes(id)
      ? current.filter((value) => value !== id)
      : [...current, id]);
  };
  const toggleAllVisibleIncoming = () => {
    setNextStepNotice(null);
    setActiveProcessIds([]);
    const eligibleVisible = incomingList
      .filter((item: any) => canSelectForBatchAction(item))
      .map((item: any) => String(item.id || item._id));
    if (!eligibleVisible.length) {
      toast.error("There are no shipments ready for receipt, quality inspection or next processing.");
      return;
    }
    setSelectedIncomingIds((current) => eligibleVisible.every((id) => current.includes(id))
      ? current.filter((id) => !eligibleVisible.includes(id))
      : Array.from(new Set([...current, ...eligibleVisible])));
  };
  const handleBatchOtherWarehouseReceipt = async () => {
    const eligible = selectedBatchOtherWarehouseReceipts;
    if (!eligible.length) { toast.error("Select arrived transfers from another warehouse."); return; }
    setIsSaving(true);
    let succeeded = 0;
    const succeededItems: any[] = [];
    const failures: string[] = [];
    try {
      for (const item of eligible) {
        const transfer = receivedWarehouseOrders.find((row: any) => sameIncomingOrder(item, row));
        const orderId = String(item.orderId || item.order_id || item.order?.id || item.order?._id || transfer?.orderId || transfer?.order?.id || transfer?.order?._id || "").trim();
        const label = String(item.displayOrderNumber || item.orderNumber || transfer?.orderNumber || orderId || "Unknown order");
        if (!orderId) { failures.push(label + ": missing customer order ID"); continue; }
        try {
          const response = await api.post("/warehouse/me/warehouse-fulfillment-transfers/" + orderId + "/receive-at-destination");
          const payload = response?.data?.data || response?.data || {};
          if (response?.data?.success === false || payload?.success === false) {
            throw new Error(response?.data?.message || payload?.message || "Destination receipt was not confirmed");
          }
          succeeded += 1;
          succeededItems.push(item);
        } catch (error: any) {
          failures.push(label + ": " + (error?.response?.data?.detail || error?.message || "Receipt failed"));
        }
      }
      await Promise.all([refetch(), refetchTransfers()]);
      if (succeededItems.length) {
        setNextStepNotice({
          title: "Destination receipt completed",
          description: succeededItems.length + " selected transfer(s) have been received. The next process is route classification and dispatch.",
          buttonLabel: "Continue to Fulfillment & Dispatch",
          href: createNextStepHref("/warehouse/fulfillment-dispatch", succeededItems),
        });
      }
      if (failures.length) {
        toast.error("Destination receipt confirmed for " + succeeded + " of " + eligible.length + " transfers. " + failures.join(" | "));
      } else {
        toast.success("Destination receipt confirmed for all " + succeeded + " transfer(s). Continue to Fulfillment & Dispatch for route classification.");
      }
      setStatusFilter("all");
      setCurrentPage(1);
    } finally {
      setIsSaving(false);
    }
  };

  const handleBatchFarmerLabelVerification = async (targetItems?: any[]) => {
    const candidates = targetItems || selectedBatchFarmerLabelItems;
    const eligible = candidates.filter((item: any) => farmerLabelPrintReadyIds.includes(String(item.id || item._id)));
    if (!eligible.length) { toast.error("Print or review the selected Farmer Fulfillment labels before confirming verification."); return; }
    if (!farmerLabelVerificationChecked) { toast.error("Confirm that every package label is attached, readable and matches its order."); return; }
    setIsSaving(true);
    let succeeded = 0;
    const succeededItems: any[] = [];
    const failures: string[] = [];
    try {
      for (const item of eligible) {
        const id = String(item.id || item._id);
        try {
          const response = await api.put("/warehouse/me/incoming/" + id + "/verify-labels", undefined, { params: { labelsVerified: true } });
          const payload = response?.data?.data || response?.data || {};
          if (response?.data?.success === false || payload?.labelsVerified !== true) throw new Error(response?.data?.message || "The server did not save label verification");
          succeeded += 1;
          succeededItems.push(item);
        } catch (error: any) { failures.push(String(item.displayOrderNumber || item.orderNumber || id) + ": " + (error?.response?.data?.detail || error?.message || "Verification failed")); }
      }
      setFarmerLabelPrintReadyIds([]);
      setFarmerLabelVerificationChecked(false);
      await refetch();
      if (succeededItems.length) {
        setNextStepNotice({
          title: "Farmer Fulfillment labels verified",
          description: succeededItems.length + " selected order(s) have completed warehouse receipt and label verification. Next, continue to route classification in Fulfillment & Dispatch.",
          buttonLabel: "Go to Fulfillment & Dispatch",
          href: createNextStepHref("/warehouse/fulfillment-dispatch", succeededItems),
        });
      }
      if (failures.length) toast.error("Labels verified for " + succeeded + " of " + eligible.length + " orders. " + failures.join(" | "));
      else toast.success("Labels verified and saved for all " + succeeded + " Farmer Fulfillment order(s). Continue to Fulfillment & Dispatch.");
    } finally { setIsSaving(false); }
  };

  const handleBatchFarmerReceipt = async () => {
    const eligible = selectedBatchFarmerReceipts;
    if (!eligible.length) { toast.error("Select arrived, packed farmer orders that are awaiting warehouse receipt."); return; }
    if (!window.confirm("Confirm warehouse receipt for " + eligible.length + " selected packed Farmer Fulfillment orders? These orders are already packed and quality-checked at source, so they will proceed directly to Fulfillment & Dispatch.")) return;
    setIsSaving(true);
    let succeeded = 0;
    const succeededItems: any[] = [];
    try {
      for (const item of eligible) {
        const id = String(item.id || item._id);
        const response = await api.put("/warehouse/me/incoming/" + id + "/receive", undefined, { params: { quantity: Number(item.quantity || 0), usableQuantity: Number(item.quantity || 0), quality_check: "passed", notes: "Packed Farmer Fulfillment receipt confirmed. Source packing and quality checks are already complete; no destination QC required." } });
        const saved = response?.data?.data || response?.data || {};
        const savedStatus = String(saved.status || saved.record?.status || "").toLowerCase();
        if (response?.data?.success === false || !["received", "quality_check", "stored"].includes(savedStatus)) {
          throw new Error((response?.data?.message || saved?.message || "The server did not confirm the received status") + " (returned status: " + (savedStatus || "missing") + ")");
        }
        succeeded += 1;
        succeededItems.push(item);
      }
      if (succeededItems.length) {
        setNextStepNotice({
          title: "Farmer warehouse receipt completed",
          description: succeededItems.length + " selected packed order(s) are now received. Next, verify or print their customer labels in Operations.",
        });
      }
      toast.success("Warehouse receipt confirmed for " + succeeded + " Farmer Fulfillment order(s). Verify / Print Labels is the next step.");
      setStatusFilter("all");
      setCurrentPage(1);
      await refetch();
    } catch (error: any) {
      toast.error("Receipt completed for " + succeeded + " of " + eligible.length + " selected orders. Review the updated next step in Operations. " + (error?.response?.data?.detail || error?.message || "Refresh and review before retrying."));
      setStatusFilter("all");
      setCurrentPage(1);
      await refetch();
    } finally { setIsSaving(false); }
  };
  const handleBatchQuality = async (qualityCheck: "passed" | "failed", targetItems: any[] = selectedBatchQualityItems, notesOverride?: string) => {
    const eligible = targetItems;
    if (!eligible.length) { toast.error("Select received orders awaiting quality inspection."); return; }
    const decision = qualityCheck === "passed" ? "approve" : "reject";
    if (!window.confirm(`${decision === "approve" ? "Approve" : "Reject"} quality for ${eligible.length} selected orders?`)) return;
    setIsSaving(true);
    let succeeded = 0;
    const qualityApprovedItems: any[] = [];
    try {
      for (const item of eligible) {
        const id = String(item.id || item._id);
        await api.put("/warehouse/me/incoming/" + id + "/quality", {
          qualityCheck,
          usableQuantity: Number(item.quantityReceived ?? item.receivedQuantity ?? item.quantity ?? 0),
          notes: (notesOverride || "").trim() || (qualityCheck === "failed" ? "Rejected during batch warehouse quality inspection." : "Approved during batch warehouse quality inspection."),
        });
        succeeded += 1;
        if (qualityCheck === "passed") qualityApprovedItems.push(item);
      }
      toast.success(`${decision === "approve" ? "Approved" : "Rejected"} quality for ${succeeded} orders.`);
      if (qualityCheck === "passed" && qualityApprovedItems.length) {
        setNextStepNotice({
          title: "Warehouse quality inspection completed",
          description: qualityApprovedItems.length + " selected warehouse order(s) passed inspection. Next, print their customer labels from Operations.",
        });
      } else if (qualityCheck === "failed" && succeeded > 0) {
        setNextStepNotice({
          title: "Quality inspection rejected",
          description: succeeded + " selected order(s) are on hold. Resolve the quality rejection before continuing to packing or dispatch.",
        });
      }
      await refetch();
      // Label printing is the next explicit workflow action after QC approval.
      // Keep the approved orders selected so the Operations panel can show Print Labels.
    } catch (error: any) {
      toast.error(`Quality decision saved for ${succeeded} of ${eligible.length} orders. ${error?.response?.data?.detail || error?.message || "Refresh and review before retrying."}`);
      await refetch();
    } finally { setIsSaving(false); }
  };

  const processSelectedIncoming = async () => {
    // Advance the selected batch by its earliest outstanding workflow stage.
    // Later-stage orders remain selected and are processed on the next pass.
    if (selectedBatchFarmerReceipts.length > 0) {
      await handleBatchFarmerReceipt();
      return;
    }
    if (selectedBatchFarmerLabelItems.length > 0) {
      const printed = printFarmPackingLabels(selectedBatchFarmerLabelItems);
      if (printed) { setFarmerLabelPrintReadyIds(selectedBatchFarmerLabelItems.map((item: any) => String(item.id || item._id))); setFarmerLabelVerificationChecked(false); }
      return;
    }
    if (selectedWarehouseReceiptGroups.length > 0) {
      if (selectedWarehouseReceiptGroups.length > 1) {
        toast.error("The selected warehouse receipts belong to different farms. Select one farm group at a time so each bulk weight is recorded accurately.");
        return;
      }
      openBulkReceiveDialog(selectedWarehouseReceiptGroups[0].items);
      return;
    }
    if (selectedBatchQualityItems.length > 0) {
      setBulkQualityItems(selectedBatchQualityItems);
      setShowBulkQualityDialog(true);
      return;
    }
    if (selectedBatchLabelItems.length > 0) {
      const printed = printFarmPackingLabels(selectedBatchLabelItems);
      if (printed) {
        setLabelPrintedIds((current) => Array.from(new Set([...current, ...selectedBatchLabelItems.map((item: any) => String(item.id || item._id))])));
        toast.success(`Opened ${selectedBatchLabelItems.length} quality-approved order label(s) for printing. After printing, continue to the next fulfillment step.`);
      }
      return;
    }
    if (selectedBatchApprovedWarehouseOrders.length > 0) {
      const ids = selectedBatchApprovedWarehouseOrders
        .map((item: any) => String(item.orderId || item.order_id || item.order?._id || item.order?.id || item.orderNumber || item.orderNo || ""))
        .filter(Boolean);
      const uniqueIds = Array.from(new Set(ids));
      if (!uniqueIds.length) {
        toast.error("The selected quality-approved Warehouse Fulfillment orders are missing their customer order references. Refresh Incoming Stock and try again.");
        return;
      }
      window.location.href = "/packing?orderIds=" + encodeURIComponent(uniqueIds.join(","));
      return;
    }
    if (selectedBatchApprovedDispatch.length > 0) {
      const ids = selectedBatchApprovedDispatch
        .map((item: any) => String(item.orderId || item.order_id || item.order?._id || item.order?.id || ""))
        .filter(Boolean);
      const uniqueIds = Array.from(new Set(ids));
      if (!uniqueIds.length) {
        toast.error("The selected approved orders are missing their customer order references. Refresh Incoming Stock and try again.");
        return;
      }
      window.location.href = "/warehouse/fulfillment-dispatch?orderIds=" + encodeURIComponent(uniqueIds.join(","));
      return;
    }
    if (selectedBatchApprovedStock.length > 0) {
      const ids = selectedBatchApprovedStock
        .map((item: any) => String(item.orderId || item.order?._id || item.order?.id || item.orderNumber || item.orderNo || item.id || item._id || ""))
        .filter(Boolean);
      window.location.href = "/packing?orderIds=" + encodeURIComponent(Array.from(new Set(ids)).join(","));
      return;
    }
    if (selectedBatchRejected.length > 0) {
      toast.error("Rejected orders are on hold. Resolve the quality rejection before continuing.");
      return;
    }
    toast("No next process is currently available for the selected orders.");
  };

  const selectedBatchPrimaryAction = selectedBatchOtherWarehouseReceipts.length > 0
    ? { label: "Receive Selected Other-Warehouse Transfers", count: selectedBatchOtherWarehouseReceipts.length }
    : selectedBatchFarmerReceipts.length > 0
      ? { label: "Receive Selected Farmer Orders", count: selectedBatchFarmerReceipts.length }
      : selectedBatchFarmerLabelItems.length > 0
        ? { label: "Verify / Print Farmer Order Labels", count: selectedBatchFarmerLabelItems.length }
      : selectedWarehouseReceiptGroups.length > 0
        ? { label: "Receive Selected Warehouse Bulk Stock", count: selectedBatchWarehouseReceipts.length }
        : selectedBatchQualityItems.length > 0
          ? { label: "Approve Warehouse Bulk Quality", count: selectedBatchQualityItems.length }
          : selectedBatchLabelItems.length > 0
            ? { label: "Print Labels for Approved Warehouse Orders", count: selectedBatchLabelItems.length }
            : selectedBatchApprovedWarehouseOrders.length > 0
              ? { label: "Start Order Packing", count: selectedBatchApprovedWarehouseOrders.length }
              : selectedBatchApprovedDispatch.length > 0
                ? { label: "Continue to Fulfillment & Dispatch", count: selectedBatchApprovedDispatch.length }
                : selectedBatchApprovedStock.length > 0
                ? { label: "Continue Inventory Processing", count: selectedBatchApprovedStock.length }
                : null;

  const selectedPackedFarmer = selectedIncomingRow ? isFarmerPackedIncoming(selectedIncomingRow) : false;
  const selectedStatus = selectedIncomingRow ? (isReceiptQualityPassed(selectedIncomingRow) ? "approved" : String(selectedIncomingRow.displayStatus || getCanonicalIncomingStatus(selectedIncomingRow, receivedWarehouseOrders.find((transfer: any) => sameIncomingOrder(selectedIncomingRow, transfer))) || "").toLowerCase()) : "";
  const selectedPhysicallyArrived = Boolean(selectedStatus === "arrived_at_destination" || selectedIncomingRow?.arrivedWarehouseAt || selectedIncomingRow?.warehouseArrivalConfirmed || String(selectedIncomingRow?.collectionStatus || "").toLowerCase() === "arrived_warehouse");
  const selectedReceiptComplete = selectedIncomingRow ? (
    ["received", "quality_check", "approved", "stored", "rejected"].includes(selectedStatus) ||
    Boolean(selectedIncomingRow.receivedAt || selectedIncomingRow.receivedDate || selectedIncomingRow.warehouseReceivedAt) ||
    (Number(selectedIncomingRow.quantity || 0) > 0 && Number(selectedIncomingRow.quantityReceived ?? selectedIncomingRow.receivedQuantity ?? selectedIncomingRow.actualQuantityReceived ?? 0) >= Number(selectedIncomingRow.quantity || 0) - 0.001)
  ) : false;
  const selectedQualityPassed = selectedIncomingRow ? isReceiptQualityPassed(selectedIncomingRow) : false;
  const selectedCanReceive = Boolean(selectedIncomingRow && ["scheduled", "in_transit", "ready_for_pickup", "arrived_at_destination"].includes(selectedStatus) && selectedPhysicallyArrived && !selectedReceiptComplete);
  const selectedCanQualityCheck = Boolean(selectedIncomingRow && requiresIncomingQualityCheck(selectedIncomingRow) && selectedReceiptComplete && !selectedQualityPassed && selectedStatus !== "rejected" && ["received", "quality_check"].includes(selectedStatus));
  useEffect(() => {
    if (fulfillmentFilter === "received_warehouse") {
      if (!visibleReceivedWarehouseOrders.some((item: any) => String(item.id || item.orderId || item._id) === selectedTransferId)) {
        setSelectedTransferId(visibleReceivedWarehouseOrders[0] ? String(visibleReceivedWarehouseOrders[0].id || visibleReceivedWarehouseOrders[0].orderId || visibleReceivedWarehouseOrders[0]._id) : null);
      }
      return;
    }
    if (!incomingList.some((item: any) => String(item.id || item._id) === selectedIncomingId)) {
      setSelectedIncomingId(incomingList[0] ? String(incomingList[0].id || incomingList[0]._id) : null);
    }
  }, [fulfillmentFilter, incomingList, visibleReceivedWarehouseOrders, selectedIncomingId, selectedTransferId]);




  const updateIncomingForm = (field: keyof typeof incomingForm, value: string) => {
    setIncomingForm((current) => ({ ...current, [field]: value }));
  };

  const updateReceiveForm = (field: keyof typeof receiveForm, value: string) => {
    setReceiveForm((current) => ({ ...current, [field]: value }));
  };

  const openScheduleDialog = () => {
    setIncomingForm({
      ...emptyIncomingForm,
      expectedDate: new Date().toISOString().slice(0, 10),
    });
    setShowScheduleDialog(true);
  };

  const openReceiveDialog = (item: any) => {
    setSelectedIncoming(item);
    setReceiveForm({
      quantity: String(item.quantity || 1),
      usableQuantity: String(item.quantity || 1),
      qualityCheck: "pending",
      notes: "",
    });
    setShowReceiveDialog(true);
  };

  const openBulkReceiveDialog = (items: any[]) => {
    setBulkFarmItems(items);
    setBulkMeasuredTotal(String(items.reduce((sum, item) => sum + Number(item.quantity || 0), 0) || ""));
    setBulkReceiveNotes("");
    setShowBulkReceiveDialog(true);
  };

  const handleBulkReceive = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!bulkFarmItems.length) return;
    const declaredTotal = bulkFarmItems.reduce((sum, item) => sum + Number(item.quantity || 0), 0);
    const measuredTotal = Number(bulkMeasuredTotal);
    if (!Number.isFinite(measuredTotal) || measuredTotal <= 0) { toast.error("Enter the actual total weight received for this bulk shipment."); return; }
    const mismatch = Math.abs(measuredTotal - declaredTotal) > 0.001;
    if (mismatch && !bulkReceiveNotes.trim()) { toast.error("Add a note explaining the bulk weight difference before saving."); return; }
    if (mismatch && !window.confirm("The bulk measured weight differs from the declared total. Record the shipment-level discrepancy and continue?")) return;
    setIsSaving(true); let succeeded = 0;
    try {
      for (const item of bulkFarmItems) {
        const response = await api.put("/warehouse/me/incoming/" + String(item.id || item._id) + "/receive-bulk-reference", undefined, { params: { declaredTotal, measuredTotal, quality_check: "pending", notes: [bulkReceiveNotes.trim(), `Bulk lot: ${bulkFarmItems.length} order label references; declared total ${declaredTotal} kg; measured total ${measuredTotal} kg. Physical receipt is recorded; quality inspection is a separate step.`].filter(Boolean).join(" | ") } });
        const saved = response?.data?.data || response?.data || {};
        const savedStatus = String(saved.status || saved.record?.status || "").toLowerCase();
        if (response?.data?.success === false || !["received", "quality_check", "stored"].includes(savedStatus)) {
          throw new Error((response?.data?.message || saved?.message || "The server did not confirm the received status") + " (returned status: " + (savedStatus || "missing") + ")");
        }
        succeeded++;
        // Each row is marked as a packing reference for this accepted bulk lot.
      }
      toast.success(`Warehouse receipt completed for ${succeeded} order reference(s). Continue to Quality Check in Operations.`);
      if (succeeded > 0) {
        setNextStepNotice({
          title: "Bulk receiving completed",
          description: succeeded + " selected warehouse order reference(s) have been received. Next, complete Bulk Quality Inspection in Operations.",
        });
      }
      setShowBulkReceiveDialog(false);
      setBulkMeasuredTotal("");
      // A received shipment no longer belongs to the In Transit filter. Switch to
      // All Incoming before refetching so the selected rows stay visible and the
      // Operations panel can immediately show their Quality Check actions.
      setStatusFilter("all");
      setCurrentPage(1);
      await refetch();
    } catch (error: any) {
      const detail = error?.response?.data?.detail || error?.message || "Unknown error";
      toast.error(`Warehouse receipt completed for ${succeeded} of ${bulkFarmItems.length} order references. Review the updated next step in Operations. Error: ${detail}`);
      setStatusFilter("all");
      setCurrentPage(1);
      await refetch();
    } finally { setIsSaving(false); }
  };
  const handleInlineBulkReceive = async (items: any[]) => {
    if (!items.length) return;
    const declaredTotal = items.reduce((sum, item) => sum + Number(item.quantity || 0), 0);
    const measuredTotal = Number(bulkMeasuredTotal);
    if (!Number.isFinite(measuredTotal) || measuredTotal <= 0) { toast.error("Enter the actual total bulk weight received."); return; }
    const mismatch = Math.abs(measuredTotal - declaredTotal) > 0.001;
    if (mismatch && !bulkReceiveNotes.trim()) { toast.error("Add a note explaining the bulk weight difference before saving."); return; }
    if (mismatch && !window.confirm("The actual bulk weight differs from the declared total. Record this discrepancy and continue?")) return;
    setIsSaving(true); let succeeded = 0;
    try {
      for (const item of items) {
        const response = await api.put("/warehouse/me/incoming/" + String(item.id || item._id) + "/receive-bulk-reference", undefined, {
          params: { declaredTotal, measuredTotal, quality_check: "pending", notes: [bulkReceiveNotes.trim(), `Bulk lot: ${items.length} order references; declared ${declaredTotal} kg; measured ${measuredTotal} kg. Physical receipt recorded; bulk quality inspection is next.`].filter(Boolean).join(" | ") }
        });
        const saved = response?.data?.data || response?.data || {};
        const savedStatus = String(saved.status || saved.record?.status || "").toLowerCase();
        if (response?.data?.success === false || !["received", "quality_check", "stored"].includes(savedStatus)) throw new Error(response?.data?.message || saved?.message || "The server did not confirm the received status.");
        succeeded++;
      }
      toast.success("Bulk receipt recorded for " + succeeded + " order references. Continue to Bulk Quality Inspection in Operations.");
      if (succeeded > 0) {
        setNextStepNotice({
          title: "Bulk receiving completed",
          description: succeeded + " selected warehouse order reference(s) have been received. Next, approve or reject the bulk lot using Quality Inspection in Operations.",
        });
      }
      setBulkMeasuredTotal(""); setBulkReceiveNotes(""); setStatusFilter("all"); await refetch();
    } catch (error: any) {
      toast.error("Bulk receipt saved for " + succeeded + " of " + items.length + " order references. " + (error?.response?.data?.detail || error?.message || "Refresh and review the affected orders."));
      setStatusFilter("all"); await refetch();
    } finally { setIsSaving(false); }
  };

  const handleScheduleIncoming = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();

    if (!incomingForm.productId.trim() || !incomingForm.farmerId.trim()) {
      toast.error("Product ID and Farmer ID are required");
      return;
    }

    try {
      setIsSaving(true);
      await api.post("/warehouse/me/incoming", {
        warehouseId: "current",
        productId: incomingForm.productId.trim(),
        farmerId: incomingForm.farmerId.trim(),
        variantId: incomingForm.variantId.trim() || undefined,
        orderId: incomingForm.orderId.trim() || undefined,
        quantity: Number(incomingForm.quantity),
        expectedDate: new Date(incomingForm.expectedDate).toISOString(),
        batchNumber: incomingForm.batchNumber.trim() || undefined,
        qualityGrade: incomingForm.qualityGrade.trim() || undefined,
        storageType: incomingForm.storageType,
      });
      toast.success("Incoming stock scheduled");
      setShowScheduleDialog(false);
      refetch();
    } catch (error) {
      toast.error("Failed to schedule incoming stock");
    } finally {
      setIsSaving(false);
    }
  };

  const printIncomingPackingReceipt = (item: any, receivedQuantity: number, usableQuantity: number) => {
    const savedReceipt = item?.receipt && typeof item.receipt === "object" ? item.receipt : {};
    const receiptItem = { ...item, ...savedReceipt, receiptNumber: savedReceipt.receiptNumber || item?.receiptNumber || item?.id, receivedAt: savedReceipt.receivedAt || item?.receivedAt || item?.receivedDate, qualityCheck: savedReceipt.qualityResult || item?.qualityCheck || item?.quality_check };
    item = receiptItem;
    receivedQuantity = Number(savedReceipt.receivedQuantity ?? item?.quantityReceived ?? receivedQuantity);
    usableQuantity = Number(savedReceipt.usableQuantity ?? item?.usableQuantity ?? usableQuantity);
    const win = window.open("", "_blank", "width=800,height=900");
    if (!win) {
      toast.error("Allow pop-ups to print the packing receipt. The receipt was saved.");
      return;
    }
    const escapeHtml = (value: unknown) => String(value ?? "—").replace(/[&<>"']/g, (char) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[char] as string));
    const order = item?.order || {};
    const address = item?.deliveryAddress || item?.shippingAddress || order?.deliveryAddress || order?.shippingAddress || order?.address || item?.customer?.address || order?.customer?.address || {};
    const addressValue = (keys: string[]) => {
      if (!address || typeof address !== "object") return "";
      for (const key of keys) {
        const value = address[key];
        if (value !== undefined && value !== null && String(value).trim()) return String(value).trim();
      }
      return "";
    };
    const addressParts = typeof address === "string" ? [address] : [
      addressValue(["addressLine1", "line1", "streetAddress", "street"]),
      addressValue(["addressLine2", "line2", "landmark", "area", "locality", "village"]),
      addressValue(["district", "districtName"]),
      addressValue(["city", "town", "cityName"]),
      addressValue(["state", "stateName", "province"]),
      addressValue(["pinCode", "pincode", "postalCode", "zipCode", "zip"]),
    ].filter(Boolean);
    const addressText = addressParts.join(", ");
    const customerName = item?.customerName || item?.customer?.name || order?.customerName || order?.customer?.name || [order?.customer?.firstName, order?.customer?.lastName].filter(Boolean).join(" ") || "Customer details unavailable";
    const customerPhone = item?.customerPhone || item?.customer?.phone || order?.customerPhone || order?.customer?.phone || order?.phone || "Phone not available";
    const receiptNumber = item?.receiptNumber || item?.receipt?.receiptNumber || item?.id || "Receipt number unavailable";
    const orderNumber = item?.orderNumber || item?.receipt?.orderNumber || order?.orderNumber || (item?.orderId ? String(item.orderId) : "Order number unavailable");
    const receiptDateTime = item?.receivedAt || item?.receivedDate || item?.receipt?.receivedAt;
    const warehouseName = item?.warehouseName || item?.receipt?.warehouseName || item?.warehouse?.name || "Warehouse details unavailable";
    const farmName = item?.displayFarmName || item?.farmName || item?.farmerName || item?.receipt?.farmName || "Farm details unavailable";
    win.document.write(`<!doctype html><html><head><meta charset="utf-8"/><title>AgriConnect Delivery Receipt</title>
      <style>*{box-sizing:border-box}body{font-family:Arial,sans-serif;color:#111;padding:12px;margin:0}.receipt-label{max-width:384px;width:100%;margin:0 auto 12px;border:1px solid #222;border-radius:4px;padding:12px;break-inside:avoid;page-break-after:always}.receipt-label:last-child{page-break-after:auto}.brand{text-align:center;font-size:17px;font-weight:800;letter-spacing:.3px}.subtitle{text-align:center;font-size:8px;color:#444}.rule{border-top:1px solid #ccc;margin:9px 0}.section{font-size:8px;font-weight:700;color:#555;letter-spacing:.3px;margin:10px 0 4px}.row{display:flex;justify-content:space-between;gap:12px;padding:5px 0;border-bottom:1px solid #eee;font-size:9px;line-height:1.4}.row:last-child{border-bottom:0}.label{font-weight:700;min-width:105px}.value{text-align:right;overflow-wrap:anywhere}.muted{color:#555;font-size:8px;line-height:1.4}@media print{body{padding:0}.receipt-label{margin:0 auto;border:1px solid #222}}</style></head><body>
      <main class="receipt-label"><div class="brand">AGRICONNECT</div><div class="subtitle">WAREHOUSE RECEIPT · FARM-TO-HOME</div><div class="rule"></div>
      <div class="section">RECEIPT NUMBER</div><div style="font-size:12px;font-weight:700;overflow-wrap:anywhere">${escapeHtml(receiptNumber)}</div>
      <div class="section">PRODUCT / ORDER</div><div class="row"><span class="label">Order reference</span><span class="value">${escapeHtml(orderNumber)}</span></div>
      <div class="row"><span class="label">Product</span><span class="value">${escapeHtml(item?.displayProductName || item?.productName || item?.product?.name || "Product details unavailable")}</span></div>
      <div class="row"><span class="label">Received quantity</span><span class="value">${escapeHtml(receivedQuantity)} ${escapeHtml(item?.unit || "kg")}</span></div>
      <div class="row"><span class="label">Usable quantity</span><span class="value">${escapeHtml(usableQuantity)} ${escapeHtml(item?.unit || "kg")}</span></div>
      <div class="row"><span class="label">Receipt date</span><span class="value">${escapeHtml(receiptDateTime ? new Date(receiptDateTime).toLocaleString() : "Date/time unavailable")}</span></div>
      <div class="section">ROUTE DETAILS</div>
      <div class="row"><span class="label">Warehouse</span><span class="value">${escapeHtml(warehouseName)}</span></div>
      <div class="row"><span class="label">Source farm</span><span class="value">${escapeHtml(farmName)}</span></div>
      <div class="row"><span class="label">Customer</span><span class="value">${escapeHtml(customerName)}</span></div>
      <div class="row"><span class="label">Phone</span><span class="value">${escapeHtml(customerPhone)}</span></div>
      <div class="section">DELIVERY ADDRESS</div><div class="value">${escapeHtml(addressText || "Delivery address unavailable")}</div>
      <div class="rule"></div><div class="muted">Keep this receipt with the order records. Verify product and quantity before transfer.</div>
      </main><script>window.onload=()=>window.print();</script></body></html>`);
    win.document.close();
  };

  const printFarmPackingLabels = (items: any[]) => {
    if (!items.length) { toast.error("No quality-approved order labels are available to print."); return false; }
    const win = window.open("", "_blank", "width=900,height=900");
    if (!win) { toast.error("Allow pop-ups to print order labels, then try again."); return false; }
    farmLabelPrintWindowRef.current = win;
    setFarmLabelPrintItems(items);
    return true;
  };

  useEffect(() => {
    if (!farmLabelPrintItems.length || !farmLabelPrintWindowRef.current) return;
    const win = farmLabelPrintWindowRef.current;
    const esc = (value: unknown) => String(value ?? "—").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[char] as string));
    const labels = farmLabelPrintItems.map((item, index) => {
      const order = item.order || {};
      const address = item.deliveryAddress || item.shippingAddress || order.deliveryAddress || order.shippingAddress || order.address || item.customer?.address || order.customer?.address || {};
      const addressText = typeof address === "string" ? address : [
        address.formattedAddress, address.fullAddress, address.addressLine1, address.addressLine2,
        address.line1, address.line2, address.streetAddress, address.street, address.area, address.locality,
        address.village, address.district, address.city, address.state,
        address.pinCode || address.pincode || address.postalCode || address.zipCode,
      ].filter(Boolean).join(", ");
      const customer = item.customerName || order.customerName || order.customer?.name || item.customer?.name || "";
      const phone = item.customerPhone || order.customerPhone || order.customer?.phone || item.customer?.phone || "";
      const product = item.displayProductName || item.productName || item.product?.name || "";
      const number = humanIdFallback(order.orderNumber || item.orderNumber || item.displayOrderNumber || item.orderId, "");
      const packageId = item.packageId || item.labelId || (item.id || item._id || item.orderId ? "PKG-" + String(item.id || item._id || item.orderId).slice(-8) : "");
      const paymentRaw = String(item.paymentMethod || item.payment_method || item.paymentMode || item.paymentType || item.payment?.method || order.paymentMethod || order.payment_method || order.paymentMode || order.paymentType || order.payment?.method || (item.cashOnDelivery || order.cashOnDelivery ? "cash" : "")).trim().toLowerCase().replace(/[ -]+/g, "_");
      const isCod = ["cash", "cod", "cash_on_delivery", "cashondelivery", "pay_on_delivery", "pay_later"].includes(paymentRaw);
      const isOnline = ["online", "razorpay", "upi", "card", "netbanking", "wallet", "net_banking"].includes(paymentRaw);
      const payment = isCod ? "COD" : isOnline ? "ONLINE" : "";
      const rawPaymentStatus = String(item.paymentStatus || item.payment_status || item.payment?.status || order.paymentStatus || order.payment_status || order.payment?.status || "").trim().toLowerCase().replace(/[ -]+/g, "_");
      const paymentStatus = ["paid", "success", "successful", "captured", "completed"].includes(rawPaymentStatus) ? "PAID" : "";
      const rawAmount = item.totalAmount ?? item.total ?? order.totalAmount ?? order.total;
      const amount = Number(rawAmount);
      const qr = document.querySelector('[data-farm-label-qr="' + index + '"] svg')?.outerHTML || "";
      const qty = item.quantity ?? item.allocatedQuantity ?? item.orderQuantity;
      const unit = item.unit || item.product?.unit || "";
      const farm = item.displayFarmName || item.farmName || item.farmerName || item.pickupLocation?.farmName || item.pickupLocation?.name || "";
      const warehouse = "";
      const farmAddress = item.pickupLocation?.address || item.farmAddress || item.pickupLocation?.city || "";
      const warehouseAddress = item.warehouseAddress || item.warehouse?.address || "";
      return "<main class='label'><div class='brand'>AGRICONNECT</div><div class='subtitle'>FARM-TO-HOME · DELIVERY LABEL</div><div class='rule'></div>" +
        (number ? "<div class='heading'>ORDER NUMBER</div><div class='order'>" + esc(number) + "</div>" : "") + (packageId ? "<div class='muted'>Package ID: " + esc(packageId) + " · " : "") + "Printed: " + esc(new Date().toLocaleString()) + "</div>" +
        "<div class='heading'>SOURCE FARM</div><div class='value'>" + esc(farm) + "</div>" + (farmAddress ? "<div class='muted'>" + esc(farmAddress) + "</div>" : "") +
        "<div class='heading'>DELIVER TO</div>" + (customer ? "<div class='value'><b>" + esc(customer) + "</b></div>" : "") + (phone ? "<div class='value'>Phone: " + esc(phone) + "</div>" : "") + "<div class='value'>Address: " + esc(addressText || "Delivery address unavailable") + "</div>" +
        (product || qty !== undefined && qty !== null ? "<div class='heading'>PACKED ITEMS · ACTUAL QUANTITY</div><table><tr><td><div class='item-name'>" + esc(product) + "</div><div class='muted'>Fresh produce</div></td><td class='qty'>" + esc(qty ?? "") + (unit ? " " + esc(unit) : "") + "</td></tr></table><div class='muted'>Incoming allocation; final packed quantity is confirmed in Order Packing.</div>" : "") +
       ("<div class='heading'>PAYMENT</div>" + (payment === "COD" ? "<div class='value'>COD · Payable on delivery</div>" + (Number.isFinite(amount) && rawAmount !== undefined && rawAmount !== null ? "<div class='value'><b>₹" + amount.toFixed(2) + "</b></div>" : "") : payment === "ONLINE" && paymentStatus === "PAID" ? "<div class='value'>ONLINE PAYMENT · PAID</div>" : "<div class='value'>PAYMENT DETAILS UNCONFIRMED · Do not dispatch until verified</div>")) +
        "<div class='qr'>" + qr + "<div class='muted'><b>DELIVERY PARTNER QR</b></div><div class='muted'>Scan to open the delivery workspace. Login and assignment authorization are required to access delivery actions and POD.</div><div class='muted' style='margin-top:8px'>Verify the order reference before handover.</div></div></main>";
    }).join("");
    win.document.open();
    win.document.write("<!doctype html><html><head><meta charset='utf-8'/><title>AgriConnect Farm Order Labels</title><style>*{box-sizing:border-box}body{font-family:Arial,sans-serif;color:#111;padding:12px;margin:0}.label{max-width:384px;margin:0 auto 12px;border:1px solid #ddd;border-radius:4px;padding:8px 9px 7px;break-inside:avoid;page-break-after:always}.label:last-child{page-break-after:auto}.brand{text-align:center;font-size:16px;font-weight:800;letter-spacing:.2px}.subtitle{text-align:center;font-size:7px;color:#444}.rule{border-top:1px solid #d5d5d5;margin:9px 0}.heading{font-size:7px;font-weight:500;color:#777;letter-spacing:.25px;margin:9px 0 4px}.value{font-size:9px;line-height:1.45;overflow-wrap:anywhere}.order{font-size:11px;font-weight:700}.muted{font-size:7px;color:#666;line-height:1.4;overflow-wrap:anywhere}.grid{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:5px}.origin{min-width:0}.item-name{font-size:9px}.qty{text-align:right;font-size:9px;font-weight:700;white-space:nowrap}table{width:100%;border-collapse:collapse;font-size:9px}td{padding:7px 0;border-bottom:1px solid #e5e5e5;vertical-align:top}.qr{text-align:center;margin-top:10px;border-top:1px solid #ddd;padding-top:8px}.qr svg{width:40px;height:40px}.qr .muted{font-size:6.5px}@media print{body{padding:0}.label{max-width:384px;width:100%;margin:0 auto;border:1px solid #ddd}}</style></head><body>" + labels + "<script>window.onload=()=>window.print();</script></body></html>");
    win.document.close();
    farmLabelPrintWindowRef.current = null;
    setFarmLabelPrintItems([]);
  }, [farmLabelPrintItems]);

  const handleReceiveStock = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();

    if (!selectedIncoming?.id) {
      toast.error("Select an incoming shipment first");
      return;
    }
    const expectedQuantity = Number(selectedIncoming.quantity || 0);
    const actualQuantity = Number(receiveForm.quantity || 0);
    const isFarmerPacked = isFarmerPackedIncoming(selectedIncoming);
    const quantityMismatch = Math.abs(actualQuantity - expectedQuantity) > 0.001;
    if (!isFarmerPacked && quantityMismatch && !receiveForm.notes.trim()) {
      toast.error("The weight differs from the farmer's declared quantity. Add a discrepancy note before saving.");
      return;
    }
    if (!isFarmerPacked && quantityMismatch) {
      const accepted = window.confirm("The measured weight differs from the declared quantity. Save the receipt as pending until the discrepancy is resolved?");
      if (!accepted) return;
    }

    try {
      setIsSaving(true);
      const receiveResponse = await api.put(`/warehouse/me/incoming/${selectedIncoming.id}/receive`, undefined, {
        params: {
          quantity: Number(receiveForm.quantity),
          usableQuantity: Number(receiveForm.usableQuantity),
          quality_check: isFarmerPacked ? "passed" : "pending",
          notes: receiveForm.notes.trim() || undefined,
        },
      });
      const savedIncoming = receiveResponse?.data?.data || receiveResponse?.data || selectedIncoming;
      if (!isFarmerPacked && !quantityMismatch) {
        printIncomingPackingReceipt({ ...selectedIncoming, ...savedIncoming }, actualQuantity, Number(receiveForm.usableQuantity));
      }
      toast.success(isFarmerPacked
        ? "Packed order receipt recorded. Opening Fulfillment & Dispatch for route classification."
        : "Warehouse receipt recorded. Complete Quality Check and approve or reject this shipment before the next process.");
      setShowReceiveDialog(false);
      await refetch();
      if (isFarmerPacked) {
        const orderId = String(
          selectedIncoming.orderId || selectedIncoming.order?.id || selectedIncoming.order?._id ||
          selectedIncoming.orderNumber || ""
        ).trim();
        window.location.href = "/warehouse/fulfillment-dispatch" +
          (orderId ? "?orderIds=" + encodeURIComponent(orderId) : "");
      }
    } catch (error) {
      toast.error("Failed to receive stock");
    } finally {
      setIsSaving(false);
    }
  };

  const handleQuality = async (qualityCheck: "passed" | "failed") => {
    if (!selectedIncoming?.id) return;
    try {
      setIsSaving(true);
      await api.put(`/warehouse/me/incoming/${selectedIncoming.id}/quality`, {
        qualityCheck,
        usableQuantity: Number(selectedIncoming.quantityReceived || selectedIncoming.quantity || 0),
        notes: qualityNotes.trim() || undefined,
      });
      toast.success(qualityCheck === "passed" ? "Quality approved. Print the customer order label next." : "Quality rejected. Shipment is on hold and cannot proceed.");
      setNextStepNotice(qualityCheck === "passed" ? {
        title: "Warehouse quality approved",
        description: "The shipment passed quality inspection. Next, print the customer order label from the Operations panel, then continue to Order Packing.",
      } : {
        title: "Quality inspection rejected",
        description: "The shipment is on hold. Resolve the quality rejection before storage, packing or dispatch.",
      });
      setShowQualityDialog(false); setQualityNotes(""); await refetch();
      // The Operations panel now exposes Print Order Label as the next step after approval.
    } catch (error: any) { toast.error(error?.message || "Failed to update quality result"); }
    finally { setIsSaving(false); }
  };

  const openQualityDialog = (item: any) => { setSelectedIncoming(item); setQualityNotes(""); setShowQualityDialog(true); };

  function isReceiptQualityPassed(row: any) {
    const qc = String(row.qualityCheck || row.quality_check || "").toLowerCase();
    const status = String(row.status || "").toLowerCase();
    // A saved "passed" quality decision is only possible after receipt; treat it as
    // the authoritative approved workflow stage even if the legacy shipment status
    // field was not advanced by an older API response.
    return qc === "passed" || status === "approved" || status === "stored";
  }

  const openStoreDialog = (item: any) => {
    setSelectedIncoming(item);
    const received = Number(item?.quantityReceived ?? item?.receivedQuantity ?? item?.actualQuantityReceived ?? item?.quantity ?? 0);
    setStoreForm({
      usableQuantity: String(Number(item?.usableQuantity ?? received)),
      storageLocation: String(item?.storageLocation || ""),
      storageType: String(item?.storageType || "ambient"),
    });
    setShowStoreDialog(true);
  };

  const openBulkStoreDialog = (items: any[]) => {
    const eligible = items.filter((item) => !isFarmerPackedIncoming(item) && isReceiptQualityPassed(item) && String(item.status || "").toLowerCase() !== "stored");
    if (!eligible.length) { toast("No quality-approved shipments are waiting to be stored."); return; }
    setBulkStoreItems(eligible);
    setBulkStoreErrors([]);
    setBulkStoreForm({
      storageLocation: "",
      storageType: "ambient",
      usableQuantities: Object.fromEntries(eligible.map((item) => [item.id, String(item.usableQuantity ?? item.quantityReceived ?? item.receivedQuantity ?? item.actualQuantityReceived ?? item.quantity ?? "")])),
    });
    setShowBulkStoreDialog(true);
  };

  const handleBulkStoreIncoming = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!bulkStoreItems.length) return;
    if (!bulkStoreForm.storageLocation.trim()) { toast.error("Enter the storage location before confirming storage."); return; }
    const invalid = bulkStoreItems.find((item) => {
      const received = Number(item.quantityReceived ?? item.receivedQuantity ?? item.actualQuantityReceived ?? item.quantity ?? 0);
      const usable = Number(bulkStoreForm.usableQuantities[item.id] || 0);
      return !Number.isFinite(usable) || usable <= 0 || usable > received;
    });
    if (invalid) { toast.error("Check each usable quantity. It must be greater than zero and no more than the received quantity."); return; }
    setIsSaving(true);
    let stored = 0;
    const storedItems: any[] = [];
    const failures: string[] = [];
    try {
      for (const item of bulkStoreItems) {
        try {
          await api.put("/warehouse/me/incoming/" + item.id + "/store", {
            usableQuantity: Number(bulkStoreForm.usableQuantities[item.id]),
            storageLocation: bulkStoreForm.storageLocation.trim(),
            storageType: bulkStoreForm.storageType,
          });
          stored++;
          storedItems.push(item);
        } catch (error: any) {
          const detail = error?.response?.data?.detail || error?.message || "Storage request failed";
          failures.push((item.displayOrderNumber || item.displayProductName || item.id || "Unknown shipment") + ": " + detail);
        }
      }
      if (stored) {
        toast.success("Approved shipment(s) are ready for Order Packing.");
        setNextStepNotice({
          title: "Warehouse stock approved and stored",
          description: stored + " selected shipment(s) are ready for customer order packing. Continue to the Packing page.",
          buttonLabel: "Go to Order Packing",
          href: createNextStepHref("/packing", storedItems),
        });
      }
      if (failures.length) {
        toast.error(failures.length + " shipment(s) could not be stored. Review the errors below and correct the affected orders.");
        setBulkStoreItems((current) => current.filter((item) => failures.some((failure) => failure.startsWith(String(item.displayOrderNumber || item.displayProductName || item.id || "Unknown shipment") + ":"))));
        setBulkStoreErrors(failures);
      } else {
        setShowBulkStoreDialog(false);
        setBulkStoreErrors([]);
      }
      await refetch();
    } finally { setIsSaving(false); }
  };

  const storeAllApprovedShipments = async () => {
    const items = incomingList.filter((item: any) =>
      !isFarmerPackedIncoming(item) &&
      String(item.qualityCheck || "").toLowerCase() === "passed" &&
      item.status !== "stored" &&
      item.status !== "rejected"
    );
    if (!items.length) {
      toast("No quality-approved shipments are waiting to be stored.");
      return;
    }
    const location = window.prompt("Enter the storage location for these approved shipments (you can still store each shipment individually for different locations):");
    if (!location?.trim()) return;
    setIsSaving(true);
    let stored = 0;
    const storedItems: any[] = [];
    const failures: string[] = [];
    try {
      for (const item of items) {
        try {
          const received = Number(item.quantityReceived ?? item.receivedQuantity ?? item.actualQuantityReceived ?? item.quantity ?? 0);
          const usable = Number(item.usableQuantity ?? received);
          if (!item.id || received <= 0 || usable <= 0 || usable > received) {
            failures.push(item.displayOrderNumber || item.displayProductName || item.id || "Unknown shipment");
            continue;
          }
          await api.put(`/warehouse/me/incoming/${item.id}/store`, {
            usableQuantity: usable,
            storageLocation: location.trim(),
            storageType: item.storageType || "ambient",
          });
          stored += 1;
          storedItems.push(item);
        } catch {
          failures.push(item.displayOrderNumber || item.displayProductName || item.id || "Unknown shipment");
        }
      }
      if (stored) {
        toast.success(`${stored} approved shipment(s) are ready for Order Packing.`);
        setNextStepNotice({
          title: "Approved stock stored",
          description: stored + " shipment(s) are ready for customer order packing. Continue to the Packing page.",
          buttonLabel: "Go to Order Packing",
          href: createNextStepHref("/packing", storedItems),
        });
      }
      if (failures.length) toast.error(`${failures.length} shipment(s) could not be stored. Open each shipment to review its location, quantity, or validation errors.`);
      await refetch();
    } finally {
      setIsSaving(false);
    }
  };

  const handleStoreIncoming = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!selectedIncoming?.id) return;
    const received = Number(selectedIncoming?.quantityReceived ?? selectedIncoming?.receivedQuantity ?? selectedIncoming?.actualQuantityReceived ?? selectedIncoming?.quantity ?? 0);
    const usable = Number(storeForm.usableQuantity);
    if (!Number.isFinite(usable) || usable <= 0 || usable > received) {
      toast.error(`Usable quantity must be greater than zero and no more than the ${received} received.`);
      return;
    }
    if (!storeForm.storageLocation.trim()) {
      toast.error("Enter the storage location before confirming storage.");
      return;
    }
    try {
      setIsSaving(true);
      await api.put(`/warehouse/me/incoming/${selectedIncoming.id}/store`, {
        usableQuantity: usable,
        storageLocation: storeForm.storageLocation.trim(),
        storageType: storeForm.storageType,
      });
      toast.success("Quality-approved stock is ready for Order Packing.");
      setNextStepNotice({
        title: "Warehouse stock stored",
        description: "The next step is customer order packing. Open the Packing page to continue.",
        buttonLabel: "Go to Order Packing",
        href: createNextStepHref("/packing", [selectedIncoming]),
      });
      setShowStoreDialog(false);
      await refetch();
    } catch (error: any) {
      toast.error(error?.message || "Failed to store incoming stock");
    } finally {
      setIsSaving(false);
    }
  };

  // Keep the full Incoming Stock workspace mounted while the API request is
  // loading. The shipment table already renders its own loading state; replacing
  // the whole page here made the filters and Operations panel disappear.
  return (
    <>
    {farmLabelPrintItems.length > 0 && <div aria-hidden="true" style={{ position: "fixed", left: "-10000px", top: 0 }}>{farmLabelPrintItems.map((item: any, index: number) => <div key={String(item.id || item._id || item.orderId || index)} data-farm-label-qr={index}><QRCodeSVG value={typeof window !== "undefined" ? window.location.origin + "/delivery/deliveries?orderId=" + encodeURIComponent(String(item.orderId || item.order?.id || item.order?._id || item.id || item._id || item.orderNumber || "")) : ""} size={160} level="M" /></div>)}</div>}
    <div className="warehouse-incoming-page mx-auto w-full max-w-[1800px] space-y-5 pb-8">
      <WarehousePageHeader
        eyebrow="Inventory receiving"
        title="Incoming Stock"
        description="Review arrivals, confirm receipts and continue each shipment to its next warehouse step."
        actions={
          <>
            <Button type="button" variant="outline" size="icon" aria-label="Refresh incoming stock" onClick={() => { void refetch(); }}><RefreshCw className="h-4 w-4" /></Button>
          </>
        }
      />

      {nextStepNotice && <Card className="border-emerald-200 bg-emerald-50/70 shadow-sm">
        <CardContent className="flex flex-col gap-3 p-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0">
            <p className="text-sm font-bold text-emerald-950">Next step: {nextStepNotice.title}</p>
            <p className="mt-1 text-xs leading-5 text-emerald-900">{nextStepNotice.description}</p>
          </div>
          <div className="flex shrink-0 flex-wrap items-center gap-2">
            {nextStepNotice.href && <Button type="button" onClick={() => window.location.assign(nextStepNotice.href!)}>{nextStepNotice.buttonLabel || "Continue to next page"} <ArrowRight className="ml-2 h-4 w-4" /></Button>}
            <Button type="button" variant="ghost" size="sm" onClick={() => setNextStepNotice(null)}>Dismiss</Button>
          </div>
        </CardContent>
      </Card>}

      <Card className="border-slate-200 shadow-sm">
        <CardContent className="grid gap-3 p-3 sm:grid-cols-2 xl:grid-cols-4">
          {[
            { number: "1", title: "Receive from Partner", detail: "Confirm physical warehouse handover", tone: "emerald" },
            { number: "2", title: "Quality Inspection", detail: "Required for warehouse bulk stock", tone: "blue" },
            { number: "3", title: "Approve / Reject", detail: "Record the quality decision", tone: "violet" },
            { number: "4", title: "Next Process", detail: "Farmer Fulfillment or Order Packing", tone: "amber" },
          ].map((step) => (
            <div key={step.number} className={cn("flex min-w-0 items-center gap-3 rounded-xl border p-3", step.tone === "emerald" ? "border-emerald-200 bg-emerald-50/70" : step.tone === "blue" ? "border-blue-200 bg-blue-50/70" : step.tone === "violet" ? "border-violet-200 bg-violet-50/70" : "border-amber-200 bg-amber-50/70")}>
              <span className={cn("flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-white text-sm font-bold shadow-sm", step.tone === "emerald" ? "text-emerald-700" : step.tone === "blue" ? "text-blue-700" : step.tone === "violet" ? "text-violet-700" : "text-amber-700")}>{step.number}</span>
              <div className="min-w-0"><p className="truncate text-sm font-semibold text-slate-900">{step.title}</p><p className="text-xs leading-5 text-slate-600">{step.detail}</p></div>
            </div>
          ))}
        </CardContent>
      </Card>

      <div className="grid items-start gap-3 2xl:grid-cols-[270px_minmax(620px,1fr)_410px] xl:grid-cols-[245px_minmax(0,1fr)_350px]">
        <aside className="space-y-4 xl:sticky xl:top-4">
          <Card className="border-slate-200 shadow-sm">
            <CardContent className="space-y-4 p-4">
              <div className="flex items-center justify-between gap-2"><h2 className="font-semibold text-slate-900">Filter Shipments</h2><Button type="button" variant="outline" size="sm" className="h-9 shrink-0 gap-2 border-emerald-300 bg-emerald-50 px-3 font-semibold text-emerald-800 shadow-sm hover:border-emerald-400 hover:bg-emerald-100 hover:text-emerald-900 focus-visible:ring-2 focus-visible:ring-emerald-500" onClick={() => { setSearchTerm(""); setStatusFilter("all"); setDateFilter("all"); setDeliveryPartnerFilter("all"); setFarmFilter("all"); setFulfillmentFilter("all"); setSelectedIncomingIds([]); setActiveProcessIds([]); setSelectedTransferIds([]); setCurrentPage(1); }}><RotateCcw className="h-3.5 w-3.5" />Reset filters</Button></div>
              <div className="space-y-2">
                <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Fulfillment Type</p>
                {([
                  { key: "all", label: "All Incoming", count: incomingTypeCounts.all },
                  { key: "farmer", label: "Farmer Fulfillment", count: incomingTypeCounts.farmer },
                  { key: "warehouse", label: "Warehouse Fulfillment", count: incomingTypeCounts.warehouse },
                  { key: "received_warehouse", label: "Received from Other WH", count: incomingTypeCounts.received_warehouse },
                ] as const).map((tab) => (
                  <button key={tab.key} type="button" onClick={() => { setFulfillmentFilter(tab.key); setCurrentPage(1); setSelectedIncomingIds([]); setActiveProcessIds([]); setSelectedTransferIds([]); }} className={cn("flex w-full items-center justify-between rounded-lg px-3 py-2.5 text-left text-sm transition-colors", fulfillmentFilter === tab.key ? "border-emerald-600 bg-emerald-50 font-semibold text-emerald-800" : "border-slate-200 text-slate-700 hover:border-emerald-300 hover:bg-slate-50")}>
                    <span>{tab.label}</span><span className={cn("rounded-full px-2 py-0.5 text-xs", fulfillmentFilter === tab.key ? "bg-emerald-700 text-white" : "bg-slate-100 text-slate-600")}>{tab.count}</span>
                  </button>
                ))}
              </div>
              <div className="space-y-2">
                <label className="text-xs font-semibold uppercase tracking-wide text-slate-500">Shipment Status</label>
                {[
                  { key: "partner_assigned", label: "Partner Assigned" },
                  { key: "in_transit", label: "In Transit" },
                  { key: "arrived_at_destination", label: "Arrived at Destination" },
                  { key: "received", label: "Received" },
                  { key: "quality_check", label: "Quality Check Pending" },
                  { key: "approved", label: "Approved (Quality Passed)" },
                  { key: "rejected", label: "Rejected (Quality Failed)" },
                ].map((option) => (
                  <button key={option.key} type="button" onClick={() => { setStatusFilter(statusFilter === option.key ? "all" : option.key); setCurrentPage(1); }} className="flex w-full items-center gap-3 rounded-md px-1.5 py-1.5 text-left text-sm hover:bg-slate-50">
                    <span className={cn("flex h-4 w-4 items-center justify-center rounded border", statusFilter === option.key ? "border-emerald-600 bg-emerald-600 text-white" : "border-slate-400 bg-white")}>{statusFilter === option.key ? "✓" : ""}</span>
                    <span className="min-w-0 flex-1">{option.label}</span>
                    <span className="rounded-full bg-slate-100 px-2 py-0.5 text-xs text-slate-600">{incomingList.filter((row: any) => String(row.displayStatus || row.status || "").toLowerCase() === option.key).length}</span>
                  </button>
                ))}
              </div>
              <div className="space-y-2">
                <label className="text-xs font-semibold uppercase tracking-wide text-slate-500">Farm</label>
                <Select value={farmFilter} onValueChange={(value) => { setFarmFilter(value); setCurrentPage(1); setSelectedIncomingIds([]); setActiveProcessIds([]); setSelectedTransferIds([]); }}>
                  <SelectTrigger><SelectValue placeholder="All farms" /></SelectTrigger>
                  <SelectContent><SelectItem value="all">All farms</SelectItem>{farmOptions.map((name: string) => <SelectItem key={name} value={name}>{name}</SelectItem>)}</SelectContent>
                </Select>
                {farmOptions.length === 0 && <p className="text-xs text-muted-foreground">Farm names appear when shipment or transfer records include farm details.</p>}
              </div>
              <div className="space-y-2">
                <label className="text-xs font-semibold uppercase tracking-wide text-slate-500">Delivery Partner</label>
                <Select value={deliveryPartnerFilter} onValueChange={(value) => { setDeliveryPartnerFilter(value); setCurrentPage(1); }}>
                  <SelectTrigger><SelectValue placeholder="All delivery partners" /></SelectTrigger>
                  <SelectContent><SelectItem value="all">All delivery partners</SelectItem>{deliveryPartnerOptions.map((name: string) => <SelectItem key={name} value={name}>{name}</SelectItem>)}</SelectContent>
                </Select>
                {deliveryPartnerOptions.length === 0 && <p className="text-xs text-muted-foreground">Partner names appear when a delivery partner is assigned to the pickup route.</p>}
              </div>
              <div className="space-y-2">
                <label className="text-xs font-semibold uppercase tracking-wide text-slate-500">Date Range</label>
                <Select value={dateFilter} onValueChange={(value) => { setDateFilter(value); setCurrentPage(1); }}><SelectTrigger><SelectValue placeholder="All time" /></SelectTrigger><SelectContent><SelectItem value="all">All time</SelectItem><SelectItem value="today">Today</SelectItem><SelectItem value="yesterday">Yesterday</SelectItem><SelectItem value="week">This week</SelectItem><SelectItem value="month">This month</SelectItem></SelectContent></Select>
              </div>
            </CardContent>
          </Card>
        </aside>

        <main className="min-w-0">
          <Card className="overflow-hidden border-slate-200 shadow-sm">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b bg-slate-50/70 px-4 py-3">
              <div><h2 className="font-semibold text-slate-900">{fulfillmentFilter === "received_warehouse" ? "Incoming Warehouse Transfers" : "Incoming Shipments (" + incomingList.length + ")"}</h2><p className="text-xs text-muted-foreground">{fulfillmentFilter === "received_warehouse" ? selectedTransferIds.length + " selected · " + visibleReceivedWarehouseOrders.length + " destination transfer(s)" : selectedIncomingIds.length + " selected · Select rows to process multiple orders together"}</p></div>
              <div className="relative w-full sm:max-w-[290px]"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" /><Input value={searchTerm} onChange={(event) => { setSearchTerm(event.target.value); setCurrentPage(1); }} placeholder="Search by order, farm or product..." className="pl-9" /></div>
            </div>
            {fulfillmentFilter === "received_warehouse" && selectedTransferIds.length > 0 && <div className="flex flex-wrap items-center justify-between gap-3 border-b bg-emerald-50/70 px-4 py-3"><div><p className="text-sm font-semibold text-emerald-900">{selectedTransferIds.length} transfers selected</p><p className="text-xs text-emerald-800">One primary action will process the next outstanding stage for these transfers.</p></div><Button type="button" variant="outline" size="sm" onClick={() => setSelectedTransferIds([])}>Clear selection</Button></div>}
            {fulfillmentFilter !== "received_warehouse" && selectedIncomingIds.length > 0 && <div className="flex flex-wrap items-center justify-between gap-3 border-b bg-emerald-50/70 px-4 py-3"><div><p className="text-sm font-semibold text-emerald-900">{selectedIncomingIds.length} orders selected</p><p className="text-xs text-emerald-800">Selections can include different workflow stages. Available actions below are grouped by each order’s next required step.</p></div><div className="flex flex-wrap gap-2"><Button type="button" variant="outline" size="sm" onClick={() => { setSelectedIncomingIds([]); setActiveProcessIds([]); }}>Clear selection</Button></div></div>}
            {fulfillmentFilter === "received_warehouse" ? (
              isLoadingTransfers ? <div className="p-10 text-center text-sm text-muted-foreground">Loading warehouse transfers…</div> :
              visibleReceivedWarehouseOrders.length === 0 ? <div className="p-10 text-center"><Warehouse className="mx-auto h-9 w-9 text-slate-300" /><p className="mt-3 font-semibold">No incoming warehouse transfers match these filters</p><p className="mt-1 text-sm text-muted-foreground">Change the farm, partner, status, date or search filters to see transfers.</p></div> :
              <div className="overflow-x-auto"><table className="w-full min-w-[700px] text-left text-sm"><thead className="bg-slate-50 text-xs uppercase tracking-wide text-slate-500"><tr><th className="w-10 px-3 py-3"><input aria-label="Select all incoming warehouse transfers" type="checkbox" checked={visibleReceivedWarehouseOrders.length > 0 && visibleReceivedWarehouseOrders.every((item: any) => selectedTransferIds.includes(String(item.id || item.orderId || item._id || item.orderNumber)))} onChange={toggleAllVisibleTransfers} className="h-4 w-4 [appearance:auto] rounded border-slate-300 accent-emerald-600" /></th><th className="px-4 py-3 font-semibold">Order</th><th className="px-4 py-3 font-semibold">Products</th><th className="px-4 py-3 font-semibold">Transfer status</th><th className="px-4 py-3 font-semibold">Action</th></tr></thead><tbody className="divide-y">{visibleReceivedWarehouseOrders.map((order: any) => { const id = String(order.id || order.orderId || order._id || order.orderNumber); const active = id === String(selectedTransfer?.id || selectedTransfer?.orderId || selectedTransfer?._id || selectedTransfer?.orderNumber); const statusSource = order.incomingItems?.[0] || order; const transferDisplayStatus = getCanonicalIncomingStatus(statusSource, order); return <tr key={id} onClick={() => setSelectedTransferId(id)} className={cn("cursor-pointer transition-colors hover:bg-slate-50", active && "bg-emerald-50/70", selectedTransferIds.includes(id) && "bg-emerald-50/50")}><td className="px-3 py-3" onClick={(event) => event.stopPropagation()}><input aria-label={"Select transfer " + (order.orderNumber || id)} type="checkbox" checked={selectedTransferIds.includes(id)} onChange={() => toggleTransferSelection(id)} className="h-4 w-4 [appearance:auto] rounded border-slate-300 accent-emerald-600" /></td><td className="px-4 py-3 font-semibold text-slate-900">{order.orderNumber || order.displayOrderNumber || "Order reference unavailable"}</td><td className="max-w-[180px] truncate px-4 py-3 text-slate-600">{order.productName || (Array.isArray(order.items) ? order.items.map((item: any) => item.productName || item.name).filter(Boolean).join(", ") : "") || "Packed customer order"}</td><td className="px-4 py-3"><Badge variant="outline" className={cn("border", statusColors[transferDisplayStatus] || "border-slate-200")}>{statusLabels[transferDisplayStatus] || transferDisplayStatus.replace(/_/g, " ")}</Badge></td><td className="px-4 py-3 text-xs font-medium text-emerald-700">View operations →</td></tr>; })}</tbody></table></div>
            ) : isLoading ? <div className="p-10 text-center text-sm text-muted-foreground">Loading incoming shipments…</div> :
            incomingList.length === 0 ? <div className="p-10 text-center"><Package className="mx-auto h-9 w-9 text-slate-300" /><p className="mt-3 font-semibold">No incoming shipments found</p><p className="mt-1 text-sm text-muted-foreground">Try changing the filters or search terms.</p></div> :
            <div className="overflow-x-auto"><table className="w-full min-w-[760px] text-left text-sm"><thead className="bg-slate-50 text-xs uppercase tracking-wide text-slate-500"><tr><th className="w-10 px-3 py-3"><input aria-label="Select all visible shipments" type="checkbox" checked={incomingList.some((item: any) => canSelectForBatchAction(item)) && incomingList.filter((item: any) => canSelectForBatchAction(item)).every((item: any) => selectedIncomingIds.includes(String(item.id || item._id)))} onChange={toggleAllVisibleIncoming} className="h-4 w-4 [appearance:auto] rounded border-slate-300 accent-emerald-600" /></th><th className="px-4 py-3 font-semibold">Order / Shipment</th><th className="px-4 py-3 font-semibold">Farm / Product</th><th className="px-4 py-3 font-semibold">Quantity</th><th className="px-4 py-3 font-semibold">Status</th><th className="px-4 py-3 font-semibold">Expected</th></tr></thead><tbody className="divide-y divide-slate-100">{incomingList.map((item: any) => { const id = String(item.id || item._id); const active = id === String(selectedIncomingRow?.id || selectedIncomingRow?._id); const status = String(item.displayStatus || item.status || "scheduled").toLowerCase(); return <tr key={id} onClick={() => setSelectedIncomingId(id)} className={cn("cursor-pointer transition-colors hover:bg-slate-50", active && "bg-emerald-50/70", selectedIncomingIds.includes(id) && "bg-emerald-50/50")}><td className="px-3 py-3" onClick={(event) => event.stopPropagation()}><input aria-label={"Select " + item.displayOrderNumber} type="checkbox" checked={selectedIncomingIds.includes(id)} disabled={!canSelectForBatchAction(item)} title={!canSelectForBatchAction(item) ? "No receiving, quality or next-process action is currently available" : "Select this order; its next available process appears in the Operations panel"} onChange={() => toggleIncomingSelection(id)} className="h-4 w-4 [appearance:auto] rounded border-slate-300 accent-emerald-600 disabled:cursor-not-allowed disabled:opacity-40" /></td><td className="px-4 py-3"><p className="font-semibold text-slate-900">{item.displayOrderNumber || "Order reference unavailable"}</p><p className="mt-0.5 text-xs text-slate-500">{isFarmerPackedIncoming(item) ? "Farmer fulfillment" : "Warehouse fulfillment"}</p></td><td className="px-4 py-3"><p className="font-medium text-slate-800">{item.displayFarmName || getFarmDisplayName(item)}</p><p className="mt-0.5 max-w-[190px] truncate text-xs text-slate-500">{item.displayProductName || getProductDisplayName(item)}</p></td><td className="whitespace-nowrap px-4 py-3 font-medium">{item.quantity ?? "—"} {item.unit || "kg"}</td><td className="px-4 py-3"><div className="flex flex-wrap items-center gap-1.5"><Badge variant="outline" className={cn("border", statusColors[status] || "border-slate-200 bg-slate-50 text-slate-700")}>{statusLabels[item.displayStatus || status] || (item.displayStatus || status).replace(/_/g, " ")}</Badge></div></td><td className="whitespace-nowrap px-4 py-3 text-slate-600">{formatDate(item.expectedDate)}</td></tr>; })}</tbody></table></div>}
          </Card>
          <p className="mt-2 text-xs text-muted-foreground">Select one or more shipments. The Operations panel lists every selection and shows the correct next process for each group.</p>
        </main>

        <aside className="xl:sticky xl:top-4">
          <Card className="border-slate-200 shadow-sm">
            <div className="border-b bg-slate-50/70 px-4 py-3"><div className="flex items-center justify-between gap-2"><h2 className="font-semibold text-slate-900">{activeProcessIds.length>0 ? "Operations — "+activeProcessLabel : "Operations"}</h2><Badge variant="outline">{fulfillmentFilter === "received_warehouse" ? "Transfer" : selectedIncomingIds.length > 0 ? selectedIncomingIds.length + " selected" : "Single shipment"}</Badge></div></div>
            <CardContent className="space-y-4 p-4">
              {fulfillmentFilter === "received_warehouse" && selectedTransferIds.length > 0 ? <div className="space-y-3">
                <div><p className="text-sm font-semibold">{selectedTransferRows.length} selected warehouse transfer(s)</p><p className="text-xs text-muted-foreground">The next action is determined from the selected transfer shipment lines. Existing receipt and quality progress is preserved.</p></div>
                <div className="max-h-64 space-y-2 overflow-y-auto rounded-lg border p-2">{selectedTransferRows.map((transfer: any) => <div key={String(transfer.id || transfer.orderId || transfer._id || transfer.orderNumber)} className="rounded-md bg-slate-50 px-3 py-2"><p className="text-xs font-semibold">{transfer.orderNumber || transfer.displayOrderNumber || "Order reference unavailable"}</p><p className="mt-1 text-xs text-muted-foreground">{transfer.productName || "Packed customer order"} · {String(transfer.transferStatus || transfer.status || "received").replace(/_/g, " ")}</p></div>)}</div>
                {selectedTransferPrimaryAction ? <Button type="button" className="w-full" disabled={isSaving} onClick={processSelectedTransfers}><Route className="mr-2 h-4 w-4" />{isSaving ? "Processing selected transfers…" : selectedTransferPrimaryAction.label + " (" + selectedTransferPrimaryAction.count + ")"}</Button> : <p className="rounded-lg border bg-slate-50 p-3 text-xs text-muted-foreground">No bulk action is available. Review the selected transfer's current status.</p>}
                {transferReceiptStep !== "idle" && <div className="space-y-3 rounded-lg border border-violet-200 bg-violet-50/50 p-3">
                  <div><p className="text-sm font-semibold text-violet-950">Destination Warehouse Receipt</p><p className="text-xs text-violet-800">{transferReceiptFlowIds.length} selected transfer(s) · Confirm the physical handover before proceeding.</p></div>
                  <ol className="space-y-1 text-xs"><li className={cn("rounded-md p-2",transferReceiptStep==="review"?"bg-white font-semibold text-violet-950":"text-slate-600")}>1. Confirm physical receipt</li><li className={cn("rounded-md p-2",transferReceiptStep==="verify_labels"?"bg-white font-semibold text-violet-950":"text-slate-600")}>2. Verify existing package labels</li><li className={cn("rounded-md p-2",transferReceiptStep==="ready_dispatch"?"bg-white font-semibold text-emerald-800":"text-slate-600")}>3. Continue to next warehouse operation</li></ol>
                  {transferReceiptStep==="review" && <><p className="rounded-md border bg-white p-2 text-xs text-slate-700">Confirm that every selected shipment has physically arrived at this warehouse.</p><Button type="button" className="w-full" disabled={isSaving} onClick={()=>void confirmSelectedTransferReceipt()}>{isSaving?"Confirming receipt…":"Confirm Transfer Receipt"}</Button></>}
                  {transferReceiptStep==="verify_labels" && <><label className="flex items-start gap-2 rounded-md border bg-white p-2 text-xs"><input type="checkbox" checked={transferLabelsConfirmed} onChange={event=>setTransferLabelsConfirmed(event.target.checked)} className="mt-0.5"/>I verified that all existing package labels are attached and readable.</label><Button type="button" className="w-full" disabled={!transferLabelsConfirmed} onClick={confirmTransferLabelsAndContinue}>Confirm Label Verification</Button></>}
                  {transferReceiptStep==="ready_dispatch" && <><p className="rounded-md border border-emerald-200 bg-white p-2 text-xs text-emerald-800">Receipt and label verification are complete.</p><Button type="button" className="w-full" onClick={continueTransfersToDispatch}><Route className="mr-2 h-4 w-4"/>Continue to Fulfillment &amp; Dispatch</Button></>}
                  <Button type="button" variant="outline" className="w-full" onClick={()=>{setTransferReceiptStep("idle");setTransferReceiptFlowIds([]);setTransferLabelsConfirmed(false);}}>Close workflow</Button>
                </div>}
                <Button type="button" variant="outline" className="w-full" onClick={() => setSelectedTransferIds([])}>Clear selection</Button>
              </div> : fulfillmentFilter === "received_warehouse" ? !selectedTransfer ? <p className="text-sm text-muted-foreground">Select a warehouse transfer to see its next action.</p> : (() => { const transferStatus = String(selectedTransfer.transferStatus || selectedTransfer.status || "").toLowerCase(); const incomingItems: any[] = selectedTransfer.incomingItems || []; const sourceWarehouseTransfer = incomingItems.some(isIncomingFromOtherWarehouse); const receivableItems = incomingItems.filter(canSelectForBatchReceipt); const qualityItems = incomingItems.filter(canSelectForBatchQuality); const receivedItems = incomingItems.filter((item: any) => ["received", "quality_check", "stored", "rejected"].includes(String(item.status || "").toLowerCase())); const qualityPassed = receivedItems.length > 0 && receivedItems.every(isReceiptQualityPassed); return <><div><p className="text-xs text-muted-foreground">Order number</p><p className="mt-1 break-words font-semibold">{selectedTransfer.orderNumber || selectedTransfer.displayOrderNumber || "Order reference unavailable"}</p><p className="mt-1 text-sm text-muted-foreground">{selectedTransfer.productName || "Packed customer order"}</p>{selectedTransfer.sourceWarehouseName && <p className="mt-1 text-xs text-muted-foreground">From {selectedTransfer.sourceWarehouseName}</p>}</div><div className="rounded-lg border bg-slate-50 p-3"><p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Current stage</p><p className="mt-1 font-semibold capitalize">{transferStatus.replace(/_/g, " ") || "Received"}</p><p className="mt-1 text-xs text-muted-foreground">{sourceWarehouseTransfer ? "Packed warehouse transfer · confirm receipt here; do not send it through warehouse packing." : "Already packed · No bulk receiving or repacking required."}</p></div>
                  {transferReceiptStep !== "idle" && <div className="space-y-3 rounded-lg border border-violet-200 bg-violet-50/50 p-3">
                    <div><p className="text-sm font-semibold text-violet-950">Other-Warehouse Transfer Workflow</p><p className="text-xs text-violet-800">{transferReceiptFlowIds.length} selected transfer(s) · Already packed at source warehouse.</p></div>
                    <ol className="space-y-2 text-xs">
                      <li className={cn("rounded-md p-2",transferReceiptStep==="review"?"bg-white font-semibold text-violet-950":"text-slate-600")}>1. Receive Transfer — review and confirm physical arrival</li>
                      <li className={cn("rounded-md p-2",transferReceiptStep==="verify_labels"?"bg-white font-semibold text-violet-950":transferReceiptStep==="ready_dispatch"?"text-emerald-700":"text-slate-500")}>2. Verify / Print Labels — confirm existing package labels</li>
                      <li className={cn("rounded-md p-2",transferReceiptStep==="ready_dispatch"?"bg-white font-semibold text-emerald-800":"text-slate-500")}>3. Complete Transfer Receipt — continue to Fulfillment &amp; Dispatch</li>
                    </ol>
                    {transferReceiptStep==="review" && <><div className="rounded-md border bg-white p-2 text-xs text-slate-700">Confirm that the listed packed shipment has physically arrived at this destination warehouse. This action updates the saved destination-receipt status.</div><Button type="button" className="w-full" disabled={isSaving} onClick={()=>void confirmSelectedTransferReceipt()}>{isSaving?"Confirming receipt…":"Confirm Transfer Receipt"}</Button></>}
                    {transferReceiptStep==="verify_labels" && <><div className="rounded-md border bg-white p-2 text-xs text-slate-700">These orders were packed at the source warehouse. Check that each package has its correct, readable customer label. Do not run quality inspection or repack.</div><label className="flex items-start gap-2 rounded-md border bg-white p-2 text-xs"><input type="checkbox" checked={transferLabelsConfirmed} onChange={event=>setTransferLabelsConfirmed(event.target.checked)} className="mt-0.5"/>I verified that the existing labels are attached and readable for all selected transfers.</label><Button type="button" className="w-full" disabled={!transferLabelsConfirmed} onClick={confirmTransferLabelsAndContinue}>Confirm Label Verification</Button></>}
                    {transferReceiptStep==="ready_dispatch" && <><div className="rounded-md border border-emerald-200 bg-white p-2 text-xs text-emerald-800">Transfer receipt and label verification are complete. No destination QC or repacking is required.</div><Button type="button" className="w-full" onClick={continueTransfersToDispatch}><Route className="mr-2 h-4 w-4"/>Complete Transfer Receipt &amp; Go to Fulfillment &amp; Dispatch</Button></>}
                    <Button type="button" variant="outline" className="w-full" onClick={()=>{setTransferReceiptStep("idle");setTransferReceiptFlowIds([]);setTransferLabelsConfirmed(false);}}>Close workflow</Button>
                  </div>}{sourceWarehouseTransfer ? <>{receivableItems.length > 0 && <Button type="button" className="w-full" disabled={isSaving} onClick={() => beginTransferReceipt([selectedTransfer])}><Package className="mr-2 h-4 w-4" />Receive Transfer</Button>}{qualityItems.length > 0 && <Button type="button" className="w-full" disabled={isSaving} onClick={() => openQualityDialog(qualityItems[0])}><ShieldCheck className="mr-2 h-4 w-4" />Quality Check{qualityItems.length > 1 ? " (" + qualityItems.length + " lines)" : ""}</Button>}{receivedItems.length > 0 && qualityPassed && <Button asChild className="w-full"><Link href="/warehouse/fulfillment-dispatch"><Route className="mr-2 h-4 w-4" />Open Fulfillment &amp; Dispatch</Link></Button>}{!receivableItems.length && !qualityItems.length && !(receivedItems.length > 0 && qualityPassed) && <p className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">No receipt or quality action is currently available for this transfer. Refresh and verify its current shipment status.</p>}</> : <><Button asChild className="w-full"><Link href="/warehouse/fulfillment-dispatch"><Route className="mr-2 h-4 w-4" />Open Fulfillment &amp; Dispatch</Link></Button><p className="text-xs leading-5 text-muted-foreground">This packed transfer is processed in the central Fulfillment &amp; Dispatch workspace. Continue delivery there; do not send it through Incoming Stock, Farmer Fulfillment or Order Packing.</p></>}</>; })() :
              selectedIncomingIds.length > 0 ? <>
                <div className="space-y-3">
                  <div className="rounded-t-lg bg-emerald-700 px-3 py-2 text-white">
                    <p className="text-sm font-semibold">Operations — {activeProcessIds.length>0 ? activeProcessLabel : "Selected Orders"}</p>
                    <p className="text-[10px] text-emerald-100">Only the orders checked in the table are included below. Unselected orders will not be processed.</p>
                  </div>
                  <div className="grid grid-cols-3 gap-1.5">
                    <div className="rounded-md border border-emerald-200 bg-emerald-50/50 p-2 text-center"><Package className="mx-auto h-4 w-4 text-emerald-700"/><p className="text-[10px] text-muted-foreground">Selected Orders</p><p className="text-lg font-bold">{selectedBatchItems.length}</p></div>
                    <div className="rounded-md border border-emerald-200 bg-emerald-50/50 p-2 text-center"><Warehouse className="mx-auto h-4 w-4 text-emerald-700"/><p className="text-[10px] text-muted-foreground">Selected Quantity</p><p className="text-lg font-bold">{selectedBatchTotalQuantity.toLocaleString()} kg</p></div>
                    <div className="rounded-md border border-emerald-200 bg-emerald-50/50 p-2 text-center"><Route className="mx-auto h-4 w-4 text-emerald-700"/><p className="text-[10px] text-muted-foreground">Fulfillment Types</p><p className="text-lg font-bold">{[selectedBatchWarehouseGroupItems,selectedBatchFarmerGroupItems,selectedBatchOtherWarehouseItems].filter(group=>group.length>0).length}</p></div>
                  </div>
                  <div>
                    <p className="mb-2 text-xs font-semibold">Selected Orders Summary</p>
                    <p className="mb-2 rounded-md border border-blue-200 bg-blue-50 p-2 text-[10px] leading-4 text-blue-900">Clicking Process opens only that fulfillment type's workflow. Your complete checked-order selection is preserved, and the other fulfillment cards remain available until their orders are processed separately.</p>
                    <div className="grid grid-cols-3 gap-1.5">
                      <div className="rounded-md border border-blue-200 bg-blue-50 p-2"><p className="text-[10px] font-semibold text-blue-900">Warehouse</p><p className="text-sm font-bold text-blue-950">{selectedBatchWarehouseGroupItems.length} selected</p><p className="text-[10px] text-blue-800">{selectedBatchWarehouseGroupItems.reduce((n:number,x:any)=>n+Number(x.quantity??x.declaredQuantity??0),0).toLocaleString()} kg</p></div>
                      <div className="rounded-md border border-emerald-200 bg-emerald-50 p-2"><p className="text-[10px] font-semibold text-emerald-900">Farmer</p><p className="text-sm font-bold text-emerald-950">{selectedBatchFarmerGroupItems.length} selected</p><p className="text-[10px] text-emerald-800">{selectedBatchFarmerGroupItems.reduce((n:number,x:any)=>n+Number(x.quantity??x.declaredQuantity??0),0).toLocaleString()} kg</p></div>
                      <div className="rounded-md border border-violet-200 bg-violet-50 p-2"><p className="text-[10px] font-semibold text-violet-900">Other Warehouse</p><p className="text-sm font-bold text-violet-950">{selectedBatchOtherWarehouseItems.length} selected</p><p className="text-[10px] text-violet-800">{selectedBatchOtherWarehouseItems.reduce((n:number,x:any)=>n+Number(x.quantity??x.declaredQuantity??0),0).toLocaleString()} kg</p></div>
                    </div>
                  </div>
                  <div className="grid grid-cols-2 rounded-lg border bg-slate-100 p-1">
                    <button type="button" onClick={()=>setOperationsView("groups")} className={cn("rounded-md px-2 py-1.5 text-xs font-semibold",operationsView==="groups"?"bg-emerald-700 text-white shadow":"text-slate-600")}>Process by Fulfillment Type</button>
                    <button type="button" onClick={()=>setOperationsView("progress")} className={cn("rounded-md px-2 py-1.5 text-xs font-semibold",operationsView==="progress"?"bg-emerald-700 text-white shadow":"text-slate-600")}>Overall Progress</button>
                  </div>
                  {operationsView==="groups" ? <div className="space-y-2">
                    {selectedBatchWarehouseGroupItems.length>0 && <div className="rounded-lg border border-blue-200 bg-blue-50/40 p-2.5"><div className="flex flex-wrap items-center justify-between gap-1"><div className="text-xs font-bold text-blue-950">Warehouse Fulfillment</div><Badge variant="outline">{selectedBatchWarehouseGroupItems.length} Orders · {selectedBatchWarehouseGroupItems.reduce((n:number,x:any)=>n+Number(x.quantity||0),0)} kg</Badge></div><div className="mt-1 flex items-center justify-between gap-1"><Badge className={cn("text-[9px]",selectedBatchWarehouseProgress.statusLabel==="Completed"?"border-emerald-300 bg-emerald-100 text-emerald-900":"border-blue-200 bg-white text-blue-800")} variant="outline">{selectedBatchWarehouseProgress.statusLabel}</Badge>{activeProcessKind==="warehouse"&&<Badge className="border-blue-300 bg-blue-100 text-blue-900" variant="outline">Active workflow</Badge>}</div><p className="mt-2 text-[10px] font-medium text-blue-950">Next: {selectedBatchWarehouseProgress.nextStep}</p><div className="mt-1 flex items-center justify-between text-[10px] text-slate-600"><span>{selectedBatchWarehouseProgress.completedOrders}/{selectedBatchWarehouseGroupItems.length} orders completed</span><span>{selectedBatchWarehouseProgress.percent}%</span></div><div className="mt-1 h-1.5 overflow-hidden rounded-full bg-white"><div className="h-full rounded-full bg-blue-600 transition-all" style={{width:selectedBatchWarehouseProgress.percent+"%"}}/></div><div className="mt-2 flex items-center justify-between gap-1 text-center text-[9px] font-medium text-slate-700"><span>① Bulk Receive</span><span>→</span><span>② Bulk QC</span><span>→</span><span>③ Print Labels</span><span>→</span><span>④ Packing</span></div><Button type="button" size="sm" className="mt-2 w-full" disabled={!selectedBatchWarehouseEligible.length||isSaving} onClick={()=>openUnifiedIncomingProcess(selectedBatchWarehouseEligible)}>Process ({selectedBatchWarehouseEligible.length}) <ArrowRight className="ml-1 h-3 w-3"/></Button></div>}
                    {selectedBatchFarmerGroupItems.length>0 && <div className="rounded-lg border border-emerald-200 bg-emerald-50/40 p-2.5"><div className="flex flex-wrap items-center justify-between gap-1"><div className="text-xs font-bold text-emerald-950">Farmer Fulfillment</div><Badge variant="outline">{selectedBatchFarmerGroupItems.length} Orders · {selectedBatchFarmerGroupItems.reduce((n:number,x:any)=>n+Number(x.quantity||0),0)} kg</Badge></div><div className="mt-1 flex items-center justify-between gap-1"><Badge className={cn("text-[9px]",selectedBatchFarmerProgress.statusLabel==="Completed"?"border-emerald-300 bg-emerald-100 text-emerald-900":"border-emerald-200 bg-white text-emerald-800")} variant="outline">{selectedBatchFarmerProgress.statusLabel}</Badge>{activeProcessKind==="farmer"&&<Badge className="border-emerald-300 bg-emerald-100 text-emerald-900" variant="outline">Active workflow</Badge>}</div><p className="mt-2 text-[10px] font-medium text-emerald-950">Next: {selectedBatchFarmerProgress.nextStep}</p><div className="mt-1 flex items-center justify-between text-[10px] text-slate-600"><span>{selectedBatchFarmerProgress.completedOrders}/{selectedBatchFarmerGroupItems.length} orders completed</span><span>{selectedBatchFarmerProgress.percent}%</span></div><div className="mt-1 h-1.5 overflow-hidden rounded-full bg-white"><div className="h-full rounded-full bg-emerald-600 transition-all" style={{width:selectedBatchFarmerProgress.percent+"%"}}/></div><div className="mt-2 flex items-center justify-between gap-1 text-center text-[9px] font-medium text-slate-700"><span>① Receive</span><span>→</span><span>② Verify / Print Label</span><span>→</span><span>③ Complete</span></div><Button type="button" size="sm" className="mt-2 w-full" disabled={!selectedBatchFarmerEligible.length||isSaving} onClick={()=>openUnifiedIncomingProcess(selectedBatchFarmerEligible)}>Process ({selectedBatchFarmerEligible.length}) <ArrowRight className="ml-1 h-3 w-3"/></Button></div>}
                    {selectedBatchOtherWarehouseItems.length>0 && <div className="rounded-lg border border-violet-200 bg-violet-50/40 p-2.5"><div className="flex flex-wrap items-center justify-between gap-1"><div className="text-xs font-bold text-violet-950">Other Warehouse</div><Badge variant="outline">{selectedBatchOtherWarehouseItems.length} Orders · {selectedBatchOtherWarehouseItems.reduce((n:number,x:any)=>n+Number(x.quantity||0),0)} kg</Badge></div><div className="mt-1 flex items-center justify-between gap-1"><Badge className={cn("text-[9px]",selectedBatchOtherProgress.statusLabel==="Completed"?"border-emerald-300 bg-emerald-100 text-emerald-900":"border-violet-200 bg-white text-violet-800")} variant="outline">{selectedBatchOtherProgress.statusLabel}</Badge>{activeProcessKind==="other"&&<Badge className="border-violet-300 bg-violet-100 text-violet-900" variant="outline">Active workflow</Badge>}</div><p className="mt-2 text-[10px] font-medium text-violet-950">Next: {selectedBatchOtherProgress.nextStep}</p><div className="mt-1 flex items-center justify-between text-[10px] text-slate-600"><span>{selectedBatchOtherProgress.completedOrders}/{selectedBatchOtherWarehouseItems.length} orders completed</span><span>{selectedBatchOtherProgress.percent}%</span></div><div className="mt-1 h-1.5 overflow-hidden rounded-full bg-white"><div className="h-full rounded-full bg-violet-600 transition-all" style={{width:selectedBatchOtherProgress.percent+"%"}}/></div><div className="mt-2 flex items-center justify-between gap-1 text-center text-[9px] font-medium text-slate-700"><span>① Receive Transfer</span><span>→</span><span>② Verify Labels</span><span>→</span><span>③ Complete</span></div><Button type="button" size="sm" className="mt-2 w-full" disabled={!selectedBatchOtherWarehouseEligible.length||isSaving} onClick={()=>openUnifiedIncomingProcess(selectedBatchOtherWarehouseEligible)}>Process ({selectedBatchOtherWarehouseEligible.length}) <ArrowRight className="ml-1 h-3 w-3"/></Button></div>}
                  </div> : <div className="space-y-2 rounded-lg border p-3">
                    <p className="text-xs font-semibold">Overall workflow progress</p>
                    <div className="space-y-3"><div className="grid grid-cols-3 gap-1.5"><div className="rounded-md border bg-white p-2 text-center"><p className="text-[10px] text-muted-foreground">Total Orders</p><p className="text-lg font-bold">{selectedBatchItems.length}</p></div><div className="rounded-md border border-emerald-200 bg-emerald-50 p-2 text-center"><p className="text-[10px] text-emerald-800">Completed</p><p className="text-lg font-bold text-emerald-900">{overallSelectedCompleted}</p></div><div className="rounded-md border bg-white p-2 text-center"><p className="text-[10px] text-muted-foreground">In Process</p><p className="text-lg font-bold">{Math.max(0,selectedBatchItems.length-overallSelectedCompleted)}</p></div></div><div><div className="flex justify-between text-xs"><span>{overallSelectedCompleted} / {selectedBatchItems.length} orders completed</span><strong>{overallSelectedProgress}%</strong></div><div className="mt-1.5 h-2 overflow-hidden rounded-full bg-slate-100"><div className="h-full rounded-full bg-emerald-600 transition-all" style={{width:overallSelectedProgress+"%"}}/></div></div>{([{name:"Farmer Fulfillment",items:selectedBatchFarmerGroupItems,progress:selectedBatchFarmerProgress,color:"bg-emerald-500"},{name:"Warehouse Fulfillment",items:selectedBatchWarehouseGroupItems,progress:selectedBatchWarehouseProgress,color:"bg-blue-500"},{name:"Other Warehouse",items:selectedBatchOtherWarehouseItems,progress:selectedBatchOtherProgress,color:"bg-violet-500"}] as any[]).filter(group=>group.items.length>0).map((group:any)=><div key={group.name} className="space-y-1"><div className="flex justify-between gap-2 text-xs"><span className="font-medium">{group.name}</span><strong>{group.progress.completedOrders}/{group.items.length} completed · {group.progress.percent}%</strong></div><div className="h-2 overflow-hidden rounded-full bg-slate-100"><div className={cn("h-full rounded-full",group.color)} style={{width:group.progress.percent+"%"}}/></div><p className="text-[10px] text-muted-foreground">Next: {group.progress.nextStep} · {group.progress.statusLabel}</p></div>)}</div>
                  </div>}
                  <p className="rounded-md bg-blue-50 p-2 text-[10px] leading-4 text-blue-900"><Info className="mr-1 inline h-3 w-3"/>Quality check is only for Warehouse Fulfillment bulk stock. Farmer and Other Warehouse orders are already packed and only require receipt and label verification.</p>
                </div>
                {operationsView === "groups" && <div className="space-y-3 border-t pt-3">
                  <div className="rounded-lg border bg-slate-50 p-3"><p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Current workflow step</p><p className="mt-1 text-sm font-semibold">{activeProcessIds.length ? activeProcessLabel + " · " + (selectedBatchPrimaryAction?.label || "No next action available") : "Choose Process on a fulfillment card above"}</p><p className="mt-1 text-xs leading-5 text-slate-600">{!activeProcessIds.length?"Your full selection is preserved. Choose Farmer Fulfillment, Warehouse Fulfillment or Other Warehouse to open its actions independently.":selectedBatchFarmerReceipts.length>0?"Farmer orders are already packed. Confirm receipt; no destination QC or repacking is required.":selectedBatchFarmerLabelItems.length>0?"Receipt is saved. Verify or print the existing customer labels and persist the warehouse confirmation before route classification.":selectedWarehouseReceiptGroups.length>0?"Receive the total bulk quantity for the warehouse lot. Bulk quality inspection follows receipt.":selectedBatchQualityItems.length>0?"Inspect the warehouse bulk lot and record one quality decision for the selected warehouse orders.":selectedBatchLabelItems.length>0?"Approved warehouse orders are ready for individual customer labels.":selectedBatchApprovedWarehouseOrders.length>0?"Quality-approved Warehouse Fulfillment orders are ready for Order Packing. The selected orders will be filtered and selected automatically.":selectedBatchApprovedDispatch.length>0?"Packed orders are ready for route classification in Fulfillment & Dispatch.":selectedBatchApprovedStock.length>0?"Approved warehouse stock is ready for Order Packing.":selectedBatchRejected.length>0?"Rejected orders remain on hold.":"Review the selected order statuses."}</p></div>
                  {activeProcessIds.length>0 && activeProcessProgress && <div className="space-y-2 rounded-lg border border-emerald-200 bg-white p-3"><div className="flex items-center justify-between gap-2"><p className="text-xs font-semibold text-slate-900">{activeProcessLabel} · {processBatchItems.length} selected order(s)</p><Badge variant="outline">{activeProcessProgress.statusLabel}</Badge></div><div className={cn("grid gap-1",activeProcessProgress.stageLabels.length===4?"grid-cols-4":"grid-cols-3")}>{activeProcessProgress.stageLabels.map((stage:string,index:number)=>{const doneCount=activeProcessProgress.stageCompletedCounts[index]||0;const allDone=doneCount===processBatchItems.length;const current=activeProcessProgress.currentStep===index;return <div key={stage} className="min-w-0 text-center"><div className={cn("mx-auto flex h-6 w-6 items-center justify-center rounded-full border text-[10px] font-bold",allDone?"border-emerald-600 bg-emerald-600 text-white":current?"border-emerald-600 bg-emerald-50 text-emerald-800":"border-slate-300 bg-white text-slate-500")}>{allDone?"✓":index+1}</div><p className={cn("mt-1 truncate text-[9px] font-semibold",current?"text-emerald-800":allDone?"text-emerald-700":"text-slate-500")}>{stage}</p><p className="text-[8px] text-slate-500">{doneCount}/{processBatchItems.length} done</p></div>;})}</div><div className="border-t pt-2"><p className="mb-1 text-[10px] font-semibold text-slate-600">Selected Orders</p><div className="max-h-36 space-y-1 overflow-y-auto">{processBatchItems.map((item:any)=>{const state=getIncomingWorkflowState(item,activeProcessKind);return <div key={String(item.id||item._id)} className="flex items-center justify-between gap-2 rounded-md bg-slate-50 px-2 py-1.5"><div className="min-w-0"><p className="truncate text-[10px] font-semibold text-slate-800">{item.displayOrderNumber||item.orderNumber||"Order reference unavailable"}</p><p className="truncate text-[9px] text-slate-500">{item.displayProductName||getProductDisplayName(item)} · {item.quantity??"—"} {item.unit||"kg"}</p></div><Badge variant="outline" className="shrink-0 text-[9px]">{state.statusLabel}</Badge></div>;})}</div></div><p className="text-[10px] leading-4 text-slate-600">The highlighted step is the earliest outstanding action. Completed steps are counted from the saved order status.</p></div>}{selectedBatchOtherWarehouseReceipts.length>0 && <div className="space-y-2 rounded-lg border border-violet-200 bg-violet-50/60 p-3"><p className="text-sm font-semibold text-violet-950">Other-Warehouse Transfer Receipt</p><p className="text-xs text-violet-900">{selectedBatchOtherWarehouseReceipts.length} already-packed transfer order(s). Confirm destination receipt; skip quality inspection and repacking.</p><Button type="button" className="w-full" disabled={isSaving} onClick={()=>void handleBatchOtherWarehouseReceipt()}><Package className="mr-2 h-4 w-4"/>{isSaving?"Confirming receipt…":"Confirm Transfer Receipt ("+selectedBatchOtherWarehouseReceipts.length+")"}</Button></div>}
                  {selectedBatchFarmerReceipts.length>0 && <Button type="button" className="w-full" disabled={isSaving} onClick={()=>void handleBatchFarmerReceipt()}><Package className="mr-2 h-4 w-4"/>{isSaving?"Receiving…":"Confirm Farmer Receipt ("+selectedBatchFarmerReceipts.length+")"}</Button>}
                   {selectedBatchFarmerLabelItems.length>0 && <div className="space-y-2 rounded-lg border border-emerald-200 bg-emerald-50/60 p-3"><p className="text-sm font-semibold text-emerald-950">Farmer Fulfillment · Verify / Print Labels</p><p className="text-xs text-emerald-900">{selectedBatchFarmerLabelItems.length} received, already-packed order(s). Print replacement labels if needed, then confirm that every package label is attached, readable and matches its order. No additional quality inspection or repacking is required.</p><Button type="button" variant="outline" className="w-full" disabled={isSaving} onClick={()=>{const ids=selectedBatchFarmerLabelItems.map((item:any)=>String(item.id||item._id));if(printFarmPackingLabels(selectedBatchFarmerLabelItems)){setFarmerLabelPrintReadyIds(ids);setFarmerLabelVerificationChecked(false);}}}><Package className="mr-2 h-4 w-4"/>Verify / Print Labels ({selectedBatchFarmerLabelItems.length})</Button>{farmerLabelPrintReadyIds.length>0 && selectedBatchFarmerLabelItems.some((item:any)=>farmerLabelPrintReadyIds.includes(String(item.id||item._id))) && <><label className="flex items-start gap-2 text-xs leading-5 text-emerald-950"><input type="checkbox" className="mt-1" checked={farmerLabelVerificationChecked} onChange={event=>setFarmerLabelVerificationChecked(event.target.checked)}/><span>I confirm that all selected package labels are attached, readable and match the correct customer orders.</span></label><Button type="button" className="w-full" disabled={isSaving||!farmerLabelVerificationChecked} onClick={()=>void handleBatchFarmerLabelVerification()}>{isSaving?"Saving verification…":"Confirm Label Verification ("+selectedBatchFarmerLabelItems.length+")"}</Button></>}</div>}
                  {selectedWarehouseReceiptGroups.length>0 && <>{selectedWarehouseReceiptGroups.length>1&&<p className="rounded-md border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900">Different farm/product lots must be weighed and received separately.</p>}{selectedWarehouseReceiptGroups.map((group:any,index:number)=>{const declared=group.items.reduce((sum:number,item:any)=>sum+Number(item.quantity||0),0);return <form key={group.key||index} className="space-y-2 rounded-lg border border-emerald-200 bg-emerald-50/60 p-3" onSubmit={event=>{event.preventDefault();void handleInlineBulkReceive(group.items);}}><div><p className="text-sm font-semibold text-emerald-950">Bulk Receiving · {group.farmName||getFarmDisplayName(group.items[0]||{})}</p><p className="text-xs text-emerald-800">{group.items.length} order references · Expected {declared.toLocaleString()} kg</p></div><div><label className="text-xs font-medium">Actual bulk quantity received (kg)</label><Input type="number" min="0.01" step="0.01" value={bulkMeasuredTotal} onChange={event=>setBulkMeasuredTotal(event.target.value)} placeholder={String(declared)} required/></div><div><label className="text-xs font-medium">Discrepancy notes (required if weight differs)</label><Input value={bulkReceiveNotes} onChange={event=>setBulkReceiveNotes(event.target.value)} placeholder="Explain any shortage or excess"/></div><Button type="submit" className="w-full" disabled={isSaving}>{isSaving?"Saving receipt…":"Confirm Warehouse Bulk Receipt"}</Button></form>;})}</>}
                  {selectedBatchQualityItems.length>0 && <div className="space-y-2 rounded-lg border border-amber-200 bg-amber-50/60 p-3"><p className="text-sm font-semibold text-amber-950">Bulk Quality Inspection</p><p className="text-xs text-amber-900">{selectedBatchQualityItems.length} warehouse order references · inspect the received lot as one bulk batch.</p><div className="grid grid-cols-2 gap-2 text-xs"><div className="rounded bg-white p-2">Freshness / colour<br/><strong>Inspect bulk lot</strong></div><div className="rounded bg-white p-2">Damage / spoilage<br/><strong>Inspect bulk lot</strong></div><div className="rounded bg-white p-2">Size / uniformity<br/><strong>Inspect bulk lot</strong></div><div className="rounded bg-white p-2">Overall quality<br/><strong>Record decision</strong></div></div><Input value={qualityNotes} onChange={event=>setQualityNotes(event.target.value)} placeholder="Bulk quality inspection remarks"/><div className="grid grid-cols-2 gap-2"><Button type="button" variant="destructive" disabled={isSaving} onClick={()=>void handleBatchQuality("failed",selectedBatchQualityItems,qualityNotes)}>Reject / Hold</Button><Button type="button" disabled={isSaving} onClick={()=>void handleBatchQuality("passed",selectedBatchQualityItems,qualityNotes)}>Approve Bulk Quality</Button></div></div>}
                  {selectedBatchLabelItems.length>0 && <Button type="button" className="w-full" disabled={isSaving} onClick={()=>void processSelectedIncoming()}><Package className="mr-2 h-4 w-4"/>Print Labels ({selectedBatchLabelItems.length})</Button>}
                  {selectedBatchApprovedWarehouseOrders.length>0 && <Button type="button" className="w-full" disabled={isSaving} onClick={()=>void processSelectedIncoming()}><Package className="mr-2 h-4 w-4"/>Go to Order Packing ({selectedBatchApprovedWarehouseOrders.length})</Button>}
                  {selectedBatchApprovedDispatch.length>0 && <Button type="button" className="w-full" onClick={()=>void processSelectedIncoming()}><Route className="mr-2 h-4 w-4"/>Go to Fulfillment &amp; Dispatch ({selectedBatchApprovedDispatch.length})</Button>}
                  {selectedBatchApprovedStock.length>0 && <Button type="button" className="w-full" onClick={()=>void processSelectedIncoming()}><ArrowRight className="mr-2 h-4 w-4"/>Go to Order Packing ({selectedBatchApprovedStock.length})</Button>}
                  {selectedBatchRejected.length>0 && <p className="rounded-md bg-red-50 p-3 text-xs text-red-700">{selectedBatchRejected.length} rejected order(s) are on hold.</p>}
                  {activeProcessIds.length>0&&!selectedBatchPrimaryAction&&<p className="rounded-md bg-slate-50 p-3 text-xs text-slate-600">No next action is available for this fulfillment group. Its selected orders may already be complete or require a status refresh.</p>}
                </div>}
              </> : !selectedIncomingRow ? <p className="text-sm text-muted-foreground">Select a shipment from the table to view its operations.</p> : <>
                <div><p className="text-xs text-muted-foreground">Selected shipment</p><p className="mt-1 break-words font-semibold text-slate-900">{selectedIncomingRow.displayOrderNumber || "Order reference unavailable"}</p><div className="mt-2 flex flex-wrap items-center gap-2"><Badge variant="outline" className={isFarmerPackedIncoming(selectedIncomingRow) ? "border-emerald-200 bg-emerald-50 text-emerald-800" : "border-blue-200 bg-blue-50 text-blue-800"}>{isFarmerPackedIncoming(selectedIncomingRow) ? "Farmer Fulfillment" : "Warehouse Fulfillment"}</Badge><Badge variant="outline" className={cn("border", statusColors[selectedStatus] || "border-slate-200")}>{statusLabels[selectedStatus] || selectedStatus.replace(/_/g, " ") || "Status unavailable"}</Badge></div><p className="mt-2 text-sm text-muted-foreground">{selectedIncomingRow.displayProductName || getProductDisplayName(selectedIncomingRow)} · {selectedIncomingRow.displayFarmName || getFarmDisplayName(selectedIncomingRow)}</p></div>
                <div className="rounded-lg border bg-slate-50 p-3"><p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Current stage</p><div className="mt-1 flex flex-wrap items-center gap-2"><Badge variant="outline" className={cn("border", statusColors[selectedStatus] || "border-slate-200")}>{statusLabels[selectedStatus] || selectedStatus.replace(/_/g, " ")}</Badge>{selectedIncomingRow.qualityCheck && <Badge variant="outline">QC: {String(selectedIncomingRow.qualityCheck).toUpperCase()}</Badge>}</div><p className="mt-2 text-xs leading-5 text-slate-600">{!selectedPhysicallyArrived && !selectedReceiptComplete ? "Waiting for the delivery partner to confirm physical arrival at this warehouse." : selectedPackedFarmer ? (selectedReceiptComplete ? "The sealed order is received. It is already packed and can continue without another quality check." : "Count the sealed packets and confirm the physical receipt.") : selectedStatus === "quality_check" ? "Receipt recorded. Complete the quality inspection before the next process." : selectedReceiptComplete && selectedQualityPassed ? "Receipt and quality requirements are complete. Continue to the appropriate fulfillment process." : selectedReceiptComplete ? "Receipt recorded. Resolve the quality or quantity hold before continuing." : "Shipment is in the receiving workflow."}</p></div>
                <div className="space-y-1 text-sm"><div className="flex justify-between gap-2"><span className="text-muted-foreground">Declared quantity</span><span className="font-medium">{selectedIncomingRow.quantity ?? "—"} {selectedIncomingRow.unit || "kg"}</span></div><div className="flex justify-between gap-2"><span className="text-muted-foreground">Received quantity</span><span className="font-medium">{selectedIncomingRow.quantityReceived ?? selectedIncomingRow.receivedQuantity ?? "—"} {selectedIncomingRow.unit || "kg"}</span></div><div className="flex justify-between gap-2"><span className="text-muted-foreground">Expected date</span><span className="font-medium">{formatDate(selectedIncomingRow.expectedDate)}</span></div></div>
                <div className="space-y-2 border-t pt-3"><p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Available actions</p>
                  {selectedStatus === "scheduled" && <Button type="button" variant="outline" className="w-full" onClick={() => { setSelectedIncoming(selectedIncomingRow); setShowTrackDialog(true); }}><Clock className="mr-2 h-4 w-4" />Track Shipment</Button>}
                  {selectedCanReceive && <Button type="button" className="w-full" onClick={() => openUnifiedIncomingProcess(selectedIncomingIds.length ? selectedBatchItems.filter(canSelectForBatchReceipt) : (selectedPackedFarmer ? [selectedIncomingRow] : selectedEligibleToReceive))} disabled={isSaving || !(selectedIncomingIds.length ? selectedBatchItems.some(canSelectForBatchReceipt) : selectedPackedFarmer ? canSelectForBatchReceipt(selectedIncomingRow) : selectedEligibleToReceive.length)}><Package className="mr-2 h-4 w-4" />{selectedIncomingIds.length > 1 ? "Receive Selected Orders (" + selectedIncomingIds.length + ")" : "Receive Orders"}</Button>}
                  {selectedCanReceive && <p className="rounded-lg border border-amber-200 bg-amber-50 p-2.5 text-xs leading-5 text-amber-900">{selectedPackedFarmer ? "Verify the sealed, already-packed packets and confirm the warehouse handover. No additional quality check or repacking is required." : "Record the actual bulk weight. Warehouse Fulfillment orders require quality approval after receipt."}</p>}
                  {selectedCanQualityCheck && <Button type="button" className="w-full" onClick={() => openQualityDialog(selectedIncomingRow)}><ShieldCheck className="mr-2 h-4 w-4" />Quality Check (Approve / Reject)</Button>}
                  
                  {selectedReceiptComplete && <Button type="button" variant="outline" className="w-full" onClick={() => { setSelectedIncoming(selectedIncomingRow); setShowReceiptDialog(true); }}><Package className="mr-2 h-4 w-4" />View / Reprint Receipt</Button>}
                  {selectedReceiptComplete && (!requiresIncomingQualityCheck(selectedIncomingRow) || selectedQualityPassed) && requiresIncomingQualityCheck(selectedIncomingRow) && !labelPrintedIds.includes(String(selectedIncomingRow.id || selectedIncomingRow._id)) && <Button type="button" className="w-full" disabled={isSaving} onClick={() => { const printed = printFarmPackingLabels([selectedIncomingRow]); if (printed) { setLabelPrintedIds((current) => Array.from(new Set([...current, String(selectedIncomingRow.id || selectedIncomingRow._id)]))); toast.success("Order label opened for printing. Continue to the next process after printing."); } }}><Package className="mr-2 h-4 w-4" />Print Order Label</Button>}
                  {!selectedPackedFarmer && !requiresIncomingQualityCheck(selectedIncomingRow) && selectedReceiptComplete && selectedStatus !== "rejected" && <Button type="button" className="w-full" onClick={() => { window.location.href = "/warehouse/fulfillment-dispatch"; }}><Route className="mr-2 h-4 w-4" />Open Fulfillment &amp; Dispatch</Button>}
                  {selectedPackedFarmer && selectedReceiptComplete && !isFarmerLabelVerified(selectedIncomingRow) && <div className="space-y-2 rounded-lg border border-emerald-200 bg-emerald-50 p-3"><p className="text-xs text-emerald-900">This order is already packed and quality-checked at the source. Verify its existing label or print a replacement; no destination quality inspection is required.</p><Button type="button" variant="outline" className="w-full" disabled={isSaving} onClick={()=>{if(printFarmPackingLabels([selectedIncomingRow])){setFarmerLabelPrintReadyIds([String(selectedIncomingRow.id||selectedIncomingRow._id)]);setFarmerLabelVerificationChecked(false);}}}><Package className="mr-2 h-4 w-4"/>Verify / Print Label</Button>{farmerLabelPrintReadyIds.includes(String(selectedIncomingRow.id||selectedIncomingRow._id))&&<><label className="flex items-start gap-2 text-xs leading-5"><input type="checkbox" className="mt-1" checked={farmerLabelVerificationChecked} onChange={event=>setFarmerLabelVerificationChecked(event.target.checked)}/><span>I confirm this package label is attached, readable and matches this order.</span></label><Button type="button" className="w-full" disabled={isSaving||!farmerLabelVerificationChecked} onClick={()=>void handleBatchFarmerLabelVerification([selectedIncomingRow])}>{isSaving?"Saving verification…":"Confirm Label Verification"}</Button></>}</div>}
                  {selectedPackedFarmer && selectedReceiptComplete && isFarmerLabelVerified(selectedIncomingRow) && selectedStatus !== "rejected" && <Button type="button" className="w-full" onClick={() => { const orderId=String(selectedIncomingRow.orderId||selectedIncomingRow.order_id||selectedIncomingRow.order?._id||selectedIncomingRow.order?.id||""); window.location.href = "/warehouse/fulfillment-dispatch" + (orderId ? "?orderIds="+encodeURIComponent(orderId) : ""); }}><Route className="mr-2 h-4 w-4" />Go to Fulfillment &amp; Dispatch</Button>}
                  {requiresIncomingQualityCheck(selectedIncomingRow) && selectedReceiptComplete && selectedQualityPassed && labelPrintedIds.includes(String(selectedIncomingRow.id || selectedIncomingRow._id)) && <Button type="button" className="w-full" onClick={() => { window.location.href = selectedIncomingRow.orderId ? "/packing?orderId=" + encodeURIComponent(String(selectedIncomingRow.orderId)) : "/packing"; }}><ArrowRight className="mr-2 h-4 w-4" />Continue to Order Packing</Button>}
                  {!selectedCanReceive && !selectedReceiptComplete && !selectedStatus.includes("quality") && !selectedPhysicallyArrived && <p className="rounded-lg bg-amber-50 p-3 text-xs leading-5 text-amber-800">No receipt action is available until the delivery partner confirms warehouse arrival.</p>}
                  {selectedStatus === "rejected" && <p className="rounded-lg bg-red-50 p-3 text-xs text-red-700">This shipment is rejected or on hold. Contact the farm before further processing.</p>}
                  <Button type="button" variant="ghost" className="w-full" onClick={() => { setSelectedIncoming(selectedIncomingRow); setShowTrackDialog(true); }}>View Shipment Details</Button>
                </div>
              </>}
            </CardContent>
          </Card>
        </aside>
      </div>

      <Dialog open={showBulkQualityDialog} onOpenChange={setShowBulkQualityDialog}>
        <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-xl">
          <DialogHeader>
            <DialogTitle>Quality Inspection — Selected Orders</DialogTitle>
            <DialogDescription>Review the selected received shipments and record one consistent quality decision for this batch. Rejected shipments remain on hold and cannot proceed to Fulfillment &amp; Dispatch.</DialogDescription>
          </DialogHeader>
          <div className="max-h-64 space-y-2 overflow-y-auto rounded-lg border p-3">
            {bulkQualityItems.map((item: any) => (
              <div key={String(item.id || item._id)} className="flex items-center justify-between gap-3 rounded-md bg-slate-50 px-3 py-2">
                <div>
                  <p className="text-sm font-semibold">{item.displayOrderNumber || item.orderNumber || item.id}</p>
                  <p className="text-xs text-muted-foreground">{item.displayProductName || getProductDisplayName(item)} · Received {Number(item.quantityReceived ?? item.receivedQuantity ?? item.quantity ?? 0)} {item.unit || "kg"}</p>
                </div>
                <Badge variant="outline">QC pending</Badge>
              </div>
            ))}
          </div>
          <div className="flex flex-wrap justify-end gap-2">
            <Button type="button" variant="outline" onClick={() => setShowBulkQualityDialog(false)} disabled={isSaving}>Cancel</Button>
            <Button type="button" variant="destructive" onClick={async () => { await handleBatchQuality("failed", bulkQualityItems); setShowBulkQualityDialog(false); }} disabled={isSaving || !bulkQualityItems.length}><XCircle className="mr-2 h-4 w-4" />Reject / Hold</Button>
            <Button type="button" onClick={async () => { await handleBatchQuality("passed", bulkQualityItems); setShowBulkQualityDialog(false); }} disabled={isSaving || !bulkQualityItems.length}><CheckCircle className="mr-2 h-4 w-4" />Approve Quality</Button>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={showBulkReceiveDialog} onOpenChange={setShowBulkReceiveDialog}>
        <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-2xl">
          <DialogHeader><DialogTitle>Receive Bulk Stock — {bulkFarmItems[0]?.displayFarmName || "Farm"}</DialogTitle><DialogDescription>Record the physical receipt and actual bulk weight only. After receipt, use the separate Quality Check action to approve or reject the shipment. Individual customer quantities are allocated during Order Packing.</DialogDescription></DialogHeader>
          <div className="grid grid-cols-2 gap-2 rounded-lg bg-slate-50 p-3 text-sm sm:grid-cols-3"><div><p className="text-muted-foreground">Order labels</p><p className="text-lg font-bold">{bulkFarmItems.length}</p></div><div><p className="text-muted-foreground">Declared bulk total</p><p className="text-lg font-bold">{bulkFarmItems.reduce((sum, item) => sum + Number(item.quantity || 0), 0).toLocaleString()} kg</p></div><div><p className="text-muted-foreground">Actual measured total</p><p className="text-lg font-bold">{bulkMeasuredTotal ? `${Number(bulkMeasuredTotal).toLocaleString()} kg` : "Not entered"}</p></div></div>
          <form className="space-y-4" onSubmit={handleBulkReceive}>
            <div className="rounded-lg border bg-slate-50 p-3"><p className="font-semibold">{bulkFarmItems[0]?.displayFarmName || getFarmDisplayName(bulkFarmItems[0] || {})}</p><p className="text-sm text-muted-foreground">{bulkFarmItems[0]?.pickupLocation?.address || bulkFarmItems[0]?.farmAddress || "Farm address not available"}</p><div className="mt-2 text-sm text-muted-foreground">This bulk receipt contains {bulkFarmItems.length} order label references. The warehouse packing team will weigh/allocate each order and attach its printed label after the bulk stock has been accepted.</div><div className="mt-3 space-y-2">{bulkFarmItems.map((item) => <div key={item.id} className="flex flex-wrap items-center justify-between gap-2 rounded border bg-white px-3 py-2"><div><p className="font-medium">{item.displayProductName || getProductDisplayName(item)}</p><p className="text-xs text-muted-foreground">Order {item.displayOrderNumber || item.orderNumber || item.order?.orderNumber || "reference unavailable"}</p></div><Badge variant="outline">Label / packing reference</Badge></div>)}</div></div>
            <div><label className="text-sm font-medium">Actual total bulk weight received (kg)</label><Input type="number" min="0.01" step="0.01" value={bulkMeasuredTotal} onChange={(e) => setBulkMeasuredTotal(e.target.value)} placeholder="e.g. 100" required /></div>
            <div><label className="text-sm font-medium">Bulk receipt notes / weight discrepancy</label><Input value={bulkReceiveNotes} onChange={(e) => setBulkReceiveNotes(e.target.value)} placeholder="Required if actual total differs from declared total" /></div>
            <div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={() => setShowBulkReceiveDialog(false)}>Cancel</Button><Button type="submit" disabled={isSaving || !bulkMeasuredTotal || Number(bulkMeasuredTotal) <= 0}>{isSaving ? "Saving bulk receipt…" : "Confirm Warehouse Bulk Receipt"}</Button></div>
          </form>
        </DialogContent>
      </Dialog>
      <Dialog open={showTrackDialog} onOpenChange={setShowTrackDialog}>
        <DialogContent>
          <DialogHeader><DialogTitle>Shipment Tracking</DialogTitle><DialogDescription>Current warehouse receiving status and shipment details.</DialogDescription></DialogHeader>
          <div className="space-y-3 text-sm">
            <div className="rounded-lg border p-4">
              <p className="text-lg font-semibold">{selectedIncoming?.productName || selectedIncoming?.productId || "Incoming shipment"}</p>
              <p className="mt-1 text-muted-foreground">Shipment reference: {selectedIncoming?.orderNumber || selectedIncoming?.batchNumber || "Available in shipment record"}</p>
              <p className="mt-1">Status: <span className="font-semibold">{statusLabels[selectedIncoming?.status] || selectedIncoming?.status || "Unknown"}</span></p>
              <p className="mt-1">Expected quantity: {selectedIncoming?.quantity ?? "—"}</p>
              <p className="mt-1">Received quantity: {selectedIncoming?.quantityReceived ?? "Not received yet"}</p>
              <p className="mt-1">Farm: {selectedIncoming?.displayFarmName || getFarmDisplayName(selectedIncoming || {})}</p>
              <p className="mt-1">Expected date: {formatDate(selectedIncoming?.expectedDate)}</p>
              {selectedIncoming?.arrivedWarehouseAt && <p className="mt-1">Warehouse arrival: {formatDate(selectedIncoming.arrivedWarehouseAt)}</p>}
              {selectedIncoming?.pickupRouteNumber && <p className="mt-1">Pickup route: {selectedIncoming.pickupRouteNumber}</p>}
            </div>
            <div className="flex justify-end"><Button variant="outline" onClick={() => setShowTrackDialog(false)}>Close</Button></div>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={showScheduleDialog} onOpenChange={setShowScheduleDialog}>
        <DialogContent>
          <DialogHeader><DialogTitle>Schedule Incoming Stock</DialogTitle><DialogDescription>Create an expected shipment for this warehouse.</DialogDescription></DialogHeader>
          <form className="space-y-4" onSubmit={handleScheduleIncoming}>
            <div className="grid gap-4 sm:grid-cols-2">
              <div><label className="text-sm font-medium">Product ID</label><Input value={incomingForm.productId} onChange={(event) => updateIncomingForm("productId", event.target.value)} className="mt-1" required /></div>
              <div><label className="text-sm font-medium">Farmer ID</label><Input value={incomingForm.farmerId} onChange={(event) => updateIncomingForm("farmerId", event.target.value)} className="mt-1" required /></div>
              <div><label className="text-sm font-medium">Quantity</label><Input type="number" min="1" value={incomingForm.quantity} onChange={(event) => updateIncomingForm("quantity", event.target.value)} className="mt-1" required /></div>
              <div><label className="text-sm font-medium">Expected Date</label><Input type="date" value={incomingForm.expectedDate} onChange={(event) => updateIncomingForm("expectedDate", event.target.value)} className="mt-1" required /></div>
              <div><label className="text-sm font-medium">Batch Number</label><Input value={incomingForm.batchNumber} onChange={(event) => updateIncomingForm("batchNumber", event.target.value)} className="mt-1" /></div>
              <div><label className="text-sm font-medium">Quality Grade</label><Input value={incomingForm.qualityGrade} onChange={(event) => updateIncomingForm("qualityGrade", event.target.value)} className="mt-1" /></div>
            </div>
            <div>
              <label className="text-sm font-medium">Storage Type</label>
              <Select value={incomingForm.storageType} onValueChange={(value) => updateIncomingForm("storageType", value)}>
                <SelectTrigger className="mt-1"><SelectValue placeholder="Select storage type" /></SelectTrigger>
                <SelectContent><SelectItem value="ambient">Ambient</SelectItem><SelectItem value="chilled">Chilled</SelectItem><SelectItem value="frozen">Frozen</SelectItem><SelectItem value="controlled_atmosphere">Controlled Atmosphere</SelectItem></SelectContent>
              </Select>
            </div>
            <div className="flex justify-end gap-2 pt-4"><Button type="button" variant="outline" onClick={() => setShowScheduleDialog(false)}>Cancel</Button><Button type="submit" disabled={isSaving}>{isSaving ? "Saving..." : "Schedule Incoming"}</Button></div>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog open={showBulkStoreDialog} onOpenChange={setShowBulkStoreDialog}>
        <DialogContent className="max-w-2xl max-h-[85vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Continue to Store — Farm Orders</DialogTitle>
            <DialogDescription>Review the order count, total quantity, and order IDs for this farm before continuing.</DialogDescription>
          </DialogHeader>
          <form className="space-y-4" onSubmit={handleBulkStoreIncoming}>
            <div className="rounded-lg border p-4">
              <p className="font-semibold">{bulkStoreItems[0]?.displayFarmName || getFarmDisplayName(bulkStoreItems[0] || {})}</p>
              <div className="mt-3 grid grid-cols-2 gap-3">
                <div><p className="text-xs text-muted-foreground">Total orders</p><p className="text-xl font-semibold">{bulkStoreItems.length}</p></div>
                <div><p className="text-xs text-muted-foreground">Total quantity</p><p className="text-xl font-semibold">{bulkStoreItems.reduce((sum, item) => sum + Number(bulkStoreForm.usableQuantities[item.id] || item.quantityReceived || item.receivedQuantity || item.actualQuantityReceived || item.quantity || 0), 0).toLocaleString()} kg</p></div>
              </div>
            </div>
            <div className="space-y-2">
              <p className="font-medium">Orders included</p>
              {bulkStoreItems.map((item) => {
                const order = item.order || {};
                return <div key={item.id} className="flex items-center justify-between gap-3 rounded-md border p-3">
                  <div><p className="font-medium">{item.displayOrderNumber || item.orderNumber || order.orderNumber || item.orderId || item.id || "Order ID unavailable"}</p><p className="text-sm text-muted-foreground">{item.displayProductName || getProductDisplayName(item)}</p></div>
                  <p className="whitespace-nowrap text-sm font-semibold">{bulkStoreForm.usableQuantities[item.id] || item.quantityReceived || item.receivedQuantity || item.actualQuantityReceived || item.quantity || 0} {item.unit || "kg"}</p>
                </div>;
              })}
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <div><label className="text-sm font-medium">Storage location / bin</label><Input placeholder="e.g. Rack A · Bin 04" value={bulkStoreForm.storageLocation} onChange={(e) => setBulkStoreForm((current) => ({ ...current, storageLocation: e.target.value }))} required /></div>
              <div><label className="text-sm font-medium">Storage condition</label><Select value={bulkStoreForm.storageType} onValueChange={(value) => setBulkStoreForm((current) => ({ ...current, storageType: value }))}><SelectTrigger><SelectValue placeholder="Choose storage condition" /></SelectTrigger><SelectContent><SelectItem value="ambient">Ambient / General</SelectItem><SelectItem value="cold">Cold Storage</SelectItem><SelectItem value="refrigerated">Refrigerated</SelectItem><SelectItem value="frozen">Frozen</SelectItem><SelectItem value="dry">Dry Storage</SelectItem><SelectItem value="other">Other</SelectItem></SelectContent></Select></div>
            </div>
            <div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={() => setShowBulkStoreDialog(false)} disabled={isSaving}>Cancel</Button><Button type="submit" disabled={isSaving}>{isSaving ? "Storing..." : "Continue to Store (" + bulkStoreItems.length + " orders)"}</Button></div>
          </form>
        </DialogContent>
      </Dialog>
      <Dialog open={showStoreDialog} onOpenChange={setShowStoreDialog}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Confirm Storage</DialogTitle>
            <DialogDescription>Confirm the usable quantity and physical storage location. Only quality-approved stock can be added to warehouse inventory.</DialogDescription>
          </DialogHeader>
          <form className="space-y-4" onSubmit={handleStoreIncoming}>
            <div className="rounded-lg border bg-slate-50 p-3 text-sm">
              <p className="font-semibold">{selectedIncoming?.displayProductName || getProductDisplayName(selectedIncoming || {})}</p>
              <p className="mt-1 text-muted-foreground">Received: {Number(selectedIncoming?.quantityReceived ?? selectedIncoming?.receivedQuantity ?? selectedIncoming?.actualQuantityReceived ?? selectedIncoming?.quantity ?? 0)} {selectedIncoming?.unit || "kg"}</p>
              <p className="mt-1 text-muted-foreground">Quality: {String(selectedIncoming?.qualityCheck || "pending").toUpperCase()}</p>
            </div>
            <div>
              <label className="text-sm font-medium">Usable quantity</label>
              <Input type="number" min="0.01" max={Number(selectedIncoming?.quantityReceived ?? selectedIncoming?.receivedQuantity ?? selectedIncoming?.actualQuantityReceived ?? selectedIncoming?.quantity ?? 0)} step="0.01" value={storeForm.usableQuantity} onChange={(e) => setStoreForm((current) => ({ ...current, usableQuantity: e.target.value }))} required />
            </div>
            <div>
              <label className="text-sm font-medium">Storage location / bin</label>
              <Input placeholder="e.g. Cold Room A · Rack 02 · Bin 04" value={storeForm.storageLocation} onChange={(e) => setStoreForm((current) => ({ ...current, storageLocation: e.target.value }))} required />
            </div>
            <div>
              <label className="text-sm font-medium">Storage condition</label>
              <Select value={storeForm.storageType} onValueChange={(value) => setStoreForm((current) => ({ ...current, storageType: value }))}>
                <SelectTrigger><SelectValue placeholder="Choose storage condition" /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="ambient">Ambient / General</SelectItem>
                  <SelectItem value="cold">Cold Storage</SelectItem>
                  <SelectItem value="refrigerated">Refrigerated</SelectItem>
                  <SelectItem value="frozen">Frozen</SelectItem>
                  <SelectItem value="dry">Dry Storage</SelectItem>
                  <SelectItem value="other">Other</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" onClick={() => setShowStoreDialog(false)} disabled={isSaving}>Cancel</Button>
              <Button type="submit" disabled={isSaving}>{isSaving ? "Storing..." : "Confirm Store Stock"}</Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog open={showQualityDialog} onOpenChange={setShowQualityDialog}>
        <DialogContent>
          <DialogHeader><DialogTitle>Quality Inspection</DialogTitle><DialogDescription>Receiving is complete. Decide whether this shipment can enter warehouse inventory.</DialogDescription></DialogHeader>
          <div className="space-y-4">
            <div className="rounded-lg bg-slate-50 p-4 text-sm"><p className="font-semibold">{selectedIncoming?.productName || selectedIncoming?.productId}</p><p className="mt-1 text-muted-foreground">Received: {selectedIncoming?.quantityReceived || selectedIncoming?.quantity || 0}</p></div>
            <Input placeholder="Inspection notes" value={qualityNotes} onChange={e=>setQualityNotes(e.target.value)} />
            <div className="flex justify-end gap-2"><Button variant="outline" onClick={()=>setShowQualityDialog(false)}>Cancel</Button><Button variant="destructive" onClick={()=>handleQuality("failed")} disabled={isSaving}>Reject / Hold</Button><Button onClick={()=>handleQuality("passed")} disabled={isSaving}><CheckCircle className="mr-2 h-4 w-4"/>Approve Quality</Button></div>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={showReceiptDialog} onOpenChange={setShowReceiptDialog}>
        <DialogContent className="max-w-2xl max-h-[85vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Warehouse Receipt History</DialogTitle>
            <DialogDescription>Review the saved receipt for this shipment and reprint it without receiving the stock again.</DialogDescription>
          </DialogHeader>
          {selectedIncoming && (() => {
            const receipt = selectedIncoming.receipt || {};
            const order = selectedIncoming.order || {};
            const receiptNumber = receipt.receiptNumber || selectedIncoming.receiptNumber || selectedIncoming.id;
            const receivedAt = receipt.receivedAt || selectedIncoming.receivedAt || selectedIncoming.receivedDate;
            return <div className="space-y-4">
              <div className="rounded-lg border p-4">
                <div className="flex flex-wrap items-start justify-between gap-3"><div><p className="text-sm text-muted-foreground">Receipt number</p><p className="text-lg font-semibold">{receiptNumber || "Receipt number unavailable"}</p></div><Badge variant="outline">{String(receipt.qualityResult || selectedIncoming.qualityCheck || selectedIncoming.quality_check || "pending").toUpperCase()}</Badge></div>
                <div className="mt-4 grid gap-3 sm:grid-cols-2">
                  <div><p className="text-xs text-muted-foreground">Receipt date / time</p><p className="font-medium">{receivedAt ? new Date(receivedAt).toLocaleString() : "Not recorded"}</p></div>
                  <div><p className="text-xs text-muted-foreground">Order ID / number</p><p className="font-medium break-all">{receipt.orderNumber || selectedIncoming.orderNumber || order.orderNumber || selectedIncoming.orderId || selectedIncoming.id}</p><p className="text-xs text-muted-foreground break-all">{receipt.orderId || selectedIncoming.orderId || "Order ID unavailable"}</p></div>
                  <div><p className="text-xs text-muted-foreground">Farm</p><p className="font-medium">{receipt.farmName || getFarmDisplayName(selectedIncoming)}</p></div>
                  <div><p className="text-xs text-muted-foreground">Warehouse</p><p className="font-medium">{receipt.warehouseName || "Warehouse details unavailable"}</p></div>
                  <div><p className="text-xs text-muted-foreground">Customer</p><p className="font-medium">{receipt.customerName || selectedIncoming.customerName || "Customer details unavailable"}</p><p className="text-sm">{receipt.customerPhone || selectedIncoming.customerPhone || "Phone not available"}</p></div>
                  <div><p className="text-xs text-muted-foreground">Delivery address</p><p className="font-medium">{typeof (receipt.deliveryAddress || selectedIncoming.deliveryAddress) === "string" ? (receipt.deliveryAddress || selectedIncoming.deliveryAddress) : [((receipt.deliveryAddress || selectedIncoming.deliveryAddress) || {}).addressLine1, ((receipt.deliveryAddress || selectedIncoming.deliveryAddress) || {}).addressLine2, ((receipt.deliveryAddress || selectedIncoming.deliveryAddress) || {}).city, ((receipt.deliveryAddress || selectedIncoming.deliveryAddress) || {}).district, ((receipt.deliveryAddress || selectedIncoming.deliveryAddress) || {}).state, ((receipt.deliveryAddress || selectedIncoming.deliveryAddress) || {}).postalCode].filter(Boolean).join(", ") || "Address not available"}</p></div>
                </div>
              </div>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div className="rounded-md bg-muted p-3"><p className="text-xs text-muted-foreground">Declared</p><p className="text-lg font-semibold">{receipt.declaredQuantity ?? selectedIncoming.quantity ?? "—"} {receipt.unit || selectedIncoming.unit || "kg"}</p></div>
                <div className="rounded-md bg-muted p-3"><p className="text-xs text-muted-foreground">Received</p><p className="text-lg font-semibold">{receipt.receivedQuantity ?? selectedIncoming.quantityReceived ?? selectedIncoming.quantity ?? "—"} {receipt.unit || selectedIncoming.unit || "kg"}</p></div>
                <div className="rounded-md bg-muted p-3"><p className="text-xs text-muted-foreground">Usable</p><p className="text-lg font-semibold">{receipt.usableQuantity ?? selectedIncoming.usableQuantity ?? "—"} {receipt.unit || selectedIncoming.unit || "kg"}</p></div>
                <div className="rounded-md bg-muted p-3"><p className="text-xs text-muted-foreground">Rejected</p><p className="text-lg font-semibold">{receipt.rejectedQuantity ?? selectedIncoming.quantityRejected ?? "—"} {receipt.unit || selectedIncoming.unit || "kg"}</p></div>
              </div>
              {receipt.qualityNotes || selectedIncoming.qualityNotes || selectedIncoming.notes ? <p className="text-sm text-muted-foreground">Notes: {receipt.qualityNotes || selectedIncoming.qualityNotes || selectedIncoming.notes}</p> : null}
              {!selectedIncoming.receipt && <p className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">This is a legacy shipment without a saved receipt snapshot. The receipt preview uses the shipment's current stored fields; new receipts are saved permanently.</p>}
              <div className="flex justify-end gap-2"><Button type="button" variant="outline" onClick={() => setShowReceiptDialog(false)}>Close</Button><Button type="button" onClick={() => printIncomingPackingReceipt(selectedIncoming, Number(receipt.receivedQuantity ?? selectedIncoming.quantityReceived ?? selectedIncoming.quantity ?? 0), Number(receipt.usableQuantity ?? selectedIncoming.usableQuantity ?? selectedIncoming.quantityReceived ?? selectedIncoming.quantity ?? 0))}><Package className="mr-2 h-4 w-4" />Reprint Receipt</Button></div>
            </div>;
          })()}
        </DialogContent>
      </Dialog>

      <Dialog open={showReceiveDialog} onOpenChange={setShowReceiveDialog}>
        <DialogContent>
          <DialogHeader><DialogTitle>{isFarmerPackedIncoming(selectedIncoming) ? "Receive Packed Fulfillment Order" : "Receive Warehouse Fulfillment Stock"}</DialogTitle><DialogDescription>{isFarmerPackedIncoming(selectedIncoming) ? "Verify the sealed packets and record physical receipt. Packed orders continue directly to Fulfillment & Dispatch without destination quality inspection." : "Record the physical quantity received only. Then complete the separate Quality Check by approving or rejecting the shipment before Store or Order Packing."}</DialogDescription></DialogHeader>
          <form className="space-y-4" onSubmit={handleReceiveStock}>
            <div className="rounded-lg border bg-slate-50 p-3 text-sm"><p className="font-medium">Farmer declared quantity: {selectedIncoming?.quantity ?? "—"} {selectedIncoming?.unit || "kg"}</p><p className="mt-1 text-muted-foreground">{selectedIncoming?.sourceMode === "farmer_fulfillment_transfer" ? "Count the sealed packets and confirm the number of packed orders received." : "Weigh the bulk stock on the warehouse scale and enter the measured quantity below."}</p></div>
            <div><label className="text-sm font-medium">{selectedIncoming?.sourceMode === "farmer_fulfillment_transfer" ? "Received packet quantity / order units" : "Actual weight measured at warehouse (kg)"}</label><Input type="number" min="0.01" step="0.01" value={receiveForm.quantity} onChange={(event) => updateReceiveForm("quantity", event.target.value)} className="mt-1" required /><p className="mt-1 text-xs text-muted-foreground">Difference: {(Number(receiveForm.quantity || 0) - Number(selectedIncoming?.quantity || 0)).toFixed(2)} {selectedIncoming?.unit || "kg"}</p></div>
            <div><label className="text-sm font-medium">Usable Quantity for Packing</label><Input type="number" min="0" max={receiveForm.quantity} step="0.01" value={receiveForm.usableQuantity} onChange={(event) => updateReceiveForm("usableQuantity", event.target.value)} className="mt-1" required /><p className="mt-1 text-xs text-muted-foreground">A quantity mismatch requires a note and keeps the receipt pending. Failed stock is rejected and must not be stored.</p></div>
            {isFarmerPackedIncoming(selectedIncoming)
              ? <p className="rounded-md bg-emerald-50 p-3 text-sm text-emerald-800">After receipt, this packed order opens Fulfillment & Dispatch automatically for route classification. Storage and destination quality inspection are not required.</p>
              : <p className="rounded-md border border-blue-200 bg-blue-50 p-3 text-sm text-blue-800">Receipt and quality inspection are separate. Saving this receipt moves the shipment to Received; use Quality Check next to Approve or Reject.</p>}
            <div><label className="text-sm font-medium">Notes</label><Input value={receiveForm.notes} onChange={(event) => updateReceiveForm("notes", event.target.value)} className="mt-1" /></div>
            <div className="flex justify-end gap-2 pt-4"><Button type="button" variant="outline" onClick={() => setShowReceiveDialog(false)}>Cancel</Button><Button type="submit" disabled={isSaving}>{isSaving ? "Saving..." : "Save & Print Receipt"}</Button></div>
          </form>
        </DialogContent>
      </Dialog>
    </div>
    </>
  );
}
