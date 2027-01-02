"use client";

import { useQuery } from "@tanstack/react-query";
import { MapPin, Route, CheckCircle2, Navigation, Hand, Warehouse, UserCheck, Lock, Truck, Briefcase, ChevronDown, Clock, Phone, MessageSquare, Layers, ArrowUpRight, RefreshCw, Package } from "lucide-react";
import { Map as InteractiveMap } from "../../../components/shared/map";
import { geocodeAddress } from "../../../lib/geo/geocode";
import { Card, CardContent, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Badge } from "../../../components/ui/badge";
import { Input } from "../../../components/ui/input";
import { api } from "../../../lib/api/client";
import toast from "react-hot-toast";
import { useEffect, useMemo, useRef, useState } from "react";

const normalizeWarehousePoint = (value: any): { lat: number; lng: number } | null => {
  if (!value) return null;
  // Support the coordinate shapes returned by warehouse, address and GeoJSON records.
  const candidate = value?.location || value?.geometry || value;
  let lat: number;
  let lng: number;
  const geoJsonCoordinates = candidate?.coordinates;
  if (Array.isArray(candidate) && candidate.length >= 2) {
    // Coordinate arrays and GeoJSON are always [longitude, latitude].
    lng = Number(candidate[0]);
    lat = Number(candidate[1]);
  } else if (Array.isArray(geoJsonCoordinates) && geoJsonCoordinates.length >= 2) {
    lng = Number(geoJsonCoordinates[0]);
    lat = Number(geoJsonCoordinates[1]);
  } else {
    lat = Number(candidate?.lat ?? candidate?.latitude);
    lng = Number(candidate?.lng ?? candidate?.lon ?? candidate?.longitude);
  }
  // AgriConnect warehouse operations are India-based. Reject swapped, stale,
  // incomplete and out-of-country coordinates rather than pinning the wrong place.
  if (!Number.isFinite(lat) || !Number.isFinite(lng) ||
      lat < 6 || lat > 38.5 || lng < 68 || lng > 98.5) return null;
  return { lat, lng };
};

const isPlausibleWarehousePoint = (value: any): value is { lat: number; lng: number } =>
  normalizeWarehousePoint(value) !== null;

const normalizeTransferStatus = (value: any) =>
  String(value || "").trim().toLowerCase().replace(/[ -]+/g, "_");

const destinationReceiptConfirmedStatuses = new Set([
  "received_at_destination",
  "destination_warehouse_received",
  "warehouse_received",
  "receipt_confirmed",
  "received",
]);

const isDestinationReceiptConfirmed = (item: any) => {
  // Prefer the status of this transfer leg. Do not use a parent order's
  // previous-leg transferStatus to hide a newly assigned next leg.
  const currentLegStatus = normalizeTransferStatus(
    item?.status || item?.transferStatus || item?.warehouseFulfillmentStage
  );
  const receiptStatus = normalizeTransferStatus(
    item?.destinationReceiptStatus ||
    item?.destinationWarehouseReceiptStatus ||
    item?.warehouseReceiptStatus ||
    item?.receiptStatus
  );
  return destinationReceiptConfirmedStatuses.has(currentLegStatus) ||
    ["received", "confirmed"].includes(receiptStatus);
};

const getTransferLifecycleRank = (item: any) => {
  const status = normalizeTransferStatus(item?.status || item?.transferStatus || item?.warehouseFulfillmentStage);
  if ([
    "received", "received_at_destination", "destination_warehouse_received",
    "warehouse_received", "receipt_confirmed", "quality_check", "quality_passed",
    "ready_to_store", "stored", "approved", "completed", "transfer_completed",
  ].includes(status)) return 5;
  if ([
    "arrived", "arrived_at_destination", "destination_warehouse_arrived",
    "destination_warehouse_arrived_pending_receipt", "arrived_at_warehouse",
    "arrived_warehouse", "arrival_recorded", "arrival_at_destination",
    "arrived_at_destination_warehouse",
  ].includes(status)) return 4;
  if ([
    "in_transit", "started", "destination_warehouse_in_transit",
    "destination_warehouse_transfer_in_transit", "transfer_in_transit",
  ].includes(status)) return 3;
  if (["collected_at_source", "source_collection_confirmed"].includes(status)) return 2;
  if ([
    "assigned", "accepted", "partner_assigned", "dispatched", "ready_for_dispatch",
    "transfer_pending", "destination_warehouse_transfer_assigned",
    "destination_warehouse_partner_assigned", "destination_warehouse_transfer_pending",
  ].includes(status)) return 1;
  return 0;
};

const formatTravelMinutes = (minutes: number | null | undefined) => {
  if (minutes == null || !Number.isFinite(minutes) || minutes < 0) return "Not recorded";
  const rounded = Math.round(minutes);
  const hours = Math.floor(rounded / 60);
  const remaining = rounded % 60;
  return hours ? (remaining ? hours + " hr " + remaining + " min" : hours + " hr") : remaining + " min";
};

const getWarehouseMapPoint = (stored: any, addressPoint?: any, _district?: string) => {
  // A point resolved from the registered warehouse address is authoritative.
  // Older warehouse GPS fields may be stale or copied from a partner device;
  // prefer the address-derived point whenever it has been resolved.
  return normalizeWarehousePoint(addressPoint) || normalizeWarehousePoint(stored);
};

const getWarehousePointForTransfer = (
  item: any,
  kind: "source" | "destination",
  districtPoint?: any
): { lat: number; lng: number } | null => {
  const isSource = kind === "source";
  const prefix = isSource ? "sourceWarehouse" : "destinationWarehouse";
  const nested = isSource ? item?.sourceWarehouse : item?.destinationWarehouse;
  const location = isSource
    ? item?.sourceWarehouseLocation || nested?.location
    : item?.destinationWarehouseLocation || nested?.location;
  const stored = normalizeWarehousePoint(location) || normalizeWarehousePoint(nested);
  const latitude = item?.[prefix + "Latitude"] ?? item?.[prefix + "Lat"] ??
    item?.[prefix + "latitude"] ?? nested?.latitude ?? nested?.lat ??
    (isSource ? item?.sourceLatitude : item?.destinationLatitude);
  const longitude = item?.[prefix + "Longitude"] ?? item?.[prefix + "Lng"] ??
    item?.[prefix + "longitude"] ?? nested?.longitude ?? nested?.lng ?? nested?.lon ??
    (isSource ? item?.sourceLongitude : item?.destinationLongitude);
  const scalarPoint = normalizeWarehousePoint({ lat: latitude, lng: longitude });
  return getWarehouseMapPoint(stored || scalarPoint, districtPoint, getWarehouseDistrict(item, kind));
};

const getWarehouseAddressText = (value: any): string => {
  if (typeof value === "string") return value.trim();
  if (!value || typeof value !== "object") return "";
  const direct = value.formattedAddress || value.formatted_address || value.fullAddress || value.full_address;
  if (typeof direct === "string" && direct.trim()) return direct.trim();
  return [
    value.addressLine1, value.addressLine2, value.street, value.locality,
    value.village, value.town, value.city, value.district, value.state,
    value.postalCode, value.pincode,
  ].filter((part) => typeof part === "string" && part.trim()).join(", ");
};

const getWarehouseDistrict = (item: any, kind: "source" | "destination") => {
  const prefix = kind === "source" ? "sourceWarehouse" : "destinationWarehouse";
  const warehouse = item?.[kind === "source" ? "sourceWarehouse" : "destinationWarehouse"];
  const address = warehouse?.address || item?.[`${prefix}Address`];
  return String(
    item?.[`${prefix}District`] ||
    warehouse?.district ||
    warehouse?.districtName ||
    (typeof address === "object" ? address?.district || address?.districtName || address?.city : "") ||
    ""
  ).trim();
};

const normalizeWarehouseDistrictKey = (value: any) => {
  const raw = String(value || "").trim().replace(/\\s+district$/i, "").toLowerCase();
  const key = raw.replace(/[^a-z]/g, "");
  if (["trichy", "tiruchirappalli", "tiruchirapalli", "trichirappalli"].includes(key)) return "tiruchirappalli";
  return key;
};

const isSameDistrictWarehouseTransfer = (item: any) => {
  const sourceDistrict = normalizeWarehouseDistrictKey(getWarehouseDistrict(item, "source"));
  const destinationDistrict = normalizeWarehouseDistrictKey(getWarehouseDistrict(item, "destination"));
  return Boolean(sourceDistrict && destinationDistrict && sourceDistrict === destinationDistrict);
};

const getWarehouseDisplayName = (item: any, kind: "source" | "destination") => {
  const prefix = kind === "source" ? "sourceWarehouse" : "destinationWarehouse";
  const name = item?.[`${prefix}Name`] || (kind === "source" ? "Source warehouse" : "Destination warehouse");
  const rawDistrict = getWarehouseDistrict(item, kind).replace(/\s+district$/i, "").trim();
  // Trichy and Tiruchirappalli are alternate names for the same district.
  // Keep the canonical district label consistent while preserving warehouse names.
  const districtKey = rawDistrict.toLowerCase().replace(/[^a-z]/g, "");
  const district = ["trichy", "tiruchirappalli", "tiruchirapalli", "trichirappalli"].includes(districtKey)
    ? "Tiruchirappalli"
    : rawDistrict;
  const districtLabel = district.replace(/\b[a-z]/g, (letter) => letter.toUpperCase());
  return districtLabel ? `${name} · ${districtLabel} District` : name;
};

const getDistrictGeocodeQuery = (district: string, state: string) => {
  const districtName = `${district.replace(/\s+district$/i, "").trim()} District`;
  return [districtName, state, "India"].filter(Boolean).join(", ");
};

const getWarehouseMapCoordinateKey = (id: string, district: string) =>
  district ? `${id}::${district.trim().toLowerCase()}` : id;

const distanceBetweenWarehousePointsKm = (a: {lat:number;lng:number}, b: {lat:number;lng:number}) => {
  const radians = (degrees:number) => degrees * Math.PI / 180;
  const dLat = radians(b.lat - a.lat);
  const dLng = radians(b.lng - a.lng);
  const value = Math.sin(dLat / 2) ** 2 +
    Math.cos(radians(a.lat)) * Math.cos(radians(b.lat)) * Math.sin(dLng / 2) ** 2;
  return 6371 * 2 * Math.atan2(Math.sqrt(value), Math.sqrt(1 - value));
};

const routeStatusLabel = (value: string) => ({
  offered: "Waiting for partner",
  assigned: "Assigned to you",
  started: "Pickup in progress",
  departed_farm: "All farms departed",
  completed: "Route completed",
  returned_to_warehouse: "Returned to warehouse",
} as Record<string, string>)[value] || value.replace(/_/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());

const routeDayLabel = (route: any) => {
  const value = route.collectionDate || route.scheduledAt || route.routeDate;
  if (!value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", year: "numeric" }).format(date);
};

const isCarryoverRoute = (route: any) => {
  const value = route.routeDate || route.createdAt || route.assignedAt || route.scheduledAt;
  if (!value) return false;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return false;
  const routeDay = new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const today = new Date();
  const todayDay = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
  return routeDay < todayDay;
};

const isPickupCompleted = (item: any) => {
  // Physical arrival is not a completed handover. Keep the route active for
  // the delivery partner while the warehouse receipt is pending. Only a
  // warehouse-confirmed receipt (or subsequent storage) completes the job.
  const status = String(item?.status || item?.orderStatus || item?.collectionStatus || "").trim().toLowerCase().replace(/[ -]+/g, "_");
  return [
    "received",
    "warehouse_received",
    "received_at_warehouse",
    "stored",
  ].includes(status);
};

const isTransferCompleted = (item: any) =>
  // Use the driver's actual arrival statuses only. Downstream receipt or a
  // generic "completed" status must not mark this transfer leg complete.
  ["arrived_at_destination", "arrived_at_hub"].includes(String(item?.status || "").toLowerCase());

// Customer last-mile deliveries belong in My Deliveries / Delivery History,
// never in the farm-to-warehouse pickup workspace. Some legacy API responses
// can include delivered customer orders in the pickup route feed, so filter
// by both explicit workflow metadata and terminal delivery statuses.
const isCustomerDeliveryRecord = (item: any) => {
  const workflowFields = [
    item?.workflowType, item?.workflow, item?.assignmentType,
    item?.jobType, item?.deliveryType, item?.fulfillmentType,
  ].map((value) => String(value || "").toLowerCase().replace(/[ -]+/g, "_"));
  if (workflowFields.some((value) => ["customer_delivery", "last_mile_delivery", "business_delivery", "b2b_delivery"].includes(value))) return true;
  const terminalDeliveryStatuses = new Set(["delivered", "delivery_completed", "completed_delivery", "delivered_to_customer", "delivered_to_business"]);
  const routeStatus = String(item?.status || item?.routeStatus || item?.deliveryStatus || "").toLowerCase().replace(/[ -]+/g, "_");
  if (terminalDeliveryStatuses.has(routeStatus)) return true;
  const nestedOrders = (Array.isArray(item?.orders) ? item.orders : []).concat(
    ...(Array.isArray(item?.stops) ? item.stops.map((stop: any) => Array.isArray(stop?.orders) ? stop.orders : [stop]) : [])
  );
  return nestedOrders.length > 0 && nestedOrders.every((order: any) => {
    const status = String(order?.deliveryStatus || order?.status || order?.orderStatus || "").toLowerCase().replace(/[ -]+/g, "_");
    return terminalDeliveryStatuses.has(status);
  });
};

const routeDateValue = (item: any, workflow: "pickup" | "transfer" = "pickup") => {
  if (workflow === "pickup" && isPickupCompleted(item)) {
    return item?.warehouseArrivalAt || item?.arrivedWarehouseAt || item?.warehouseArrivedAt || item?.returnedAt || item?.completedAt || item?.updatedAt || item?.routeDate || item?.createdAt;
  }
  if (workflow === "transfer" && isTransferCompleted(item)) {
    // These names match the timestamps written by the delivery API.
    return item?.arrivedAtDestination || item?.arrivedAtHubAt || item?.arrivedAtHub || item?.arrivedAt || item?.updatedAt || item?.routeDate || item?.createdAt;
  }
  return item?.routeDate || item?.scheduledAt || item?.assignedAt || item?.createdAt || item?.date;
};

const isInDatePeriod = (item: any, period: "today" | "yesterday", workflow: "pickup" | "transfer" = "pickup") => {
  const value = routeDateValue(item, workflow);
  if (!value) return false;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return false;
  const now = new Date();
  const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const start = period === "today"
    ? todayStart
    : new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  const end = period === "today"
    ? new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1)
    : todayStart;
  return date >= start && date < end;
};

const uniqueById = (items: any[]) => {
  const seen = new Set<string>();
  return (items || []).filter((item: any, index: number) => {
    const id = String(item?.id || item?._id || item?.routeId || item?.jobId || "");
    const key = id || "row:" + index;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
};

const mergeFarmStopsForDisplay = (input: any[]) => {
  const groups: Record<string, any> = {};
  const statusRank: Record<string, number> = {
    pending: 0,
    ready_for_pickup: 1,
    team_assigned: 2,
    en_route: 3,
    started: 3,
    arrived_at_farm: 4,
    collected: 5,
    departed_farm: 6,
    arrived_warehouse: 7,
  };
  for (const source of input || []) {
    const name = String(source.farmerName || "").trim().toLocaleLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
    const address = String(source.pickupAddress || "").trim().toLocaleLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
    const farmId = String(source.farmId || source.farmProfileId || "").trim();
    const key = name && address && !address.includes("farm address not provided")
      ? "farm:" + name + "|" + address
      : farmId
        ? "farm-id:" + farmId
        : name
          ? "farmer:" + name
          : String(source.farmKey || source.collectionId || Object.keys(groups).length);
    if (!groups[key]) {
      groups[key] = {
        ...source,
        farmKey: key,
        orders: [],
        collectionIds: [],
      };
    }
    const group = groups[key];
    const knownCollections = new Set(group.collectionIds.map((value: any) => String(value)));
    const sourceOrders = Array.isArray(source.orders) && source.orders.length ? source.orders : [source];
    for (const order of sourceOrders) {
      const collectionId = String(order.collectionId || "");
      if (collectionId && knownCollections.has(collectionId)) continue;
      group.orders.push(order);
      if (collectionId) {
        group.collectionIds.push(collectionId);
        knownCollections.add(collectionId);
      }
    }
    group.collectionId = group.collectionId || source.collectionId;
    
    group.pickupAddress = group.pickupAddress || source.pickupAddress;
  }

  return Object.values(groups).map((group: any) => {
    const orders = group.orders || [];
    const seen = new Set<string>();
    const uniqueOrders = orders.filter((order: any, index: number) => {
      const id = String(order.collectionId || "");
      if (!id) return true;
      if (seen.has(id)) return false;
      seen.add(id);
      return true;
    });
    const rankValues = uniqueOrders.map((order: any) => statusRank[String(order.status || "pending")] ?? 0);
    const farmStatus = rankValues.length ? uniqueOrders[rankValues.indexOf(Math.min(...rankValues))]?.status || group.status : group.status;
    const customerOrderKeys = new Set(uniqueOrders.map((order: any, index: number) => {
      const orderNumber = String(order.orderNumber || order.orderNo || order.b2bOrderNumber || order.b2bOrderId || order.orderId || "").trim();
      if (orderNumber && orderNumber !== "Order reference unavailable") return "number:" + orderNumber.toLocaleLowerCase();
      if (order.orderId) return "id:" + String(order.orderId);
      return "collection:" + String(order.collectionId || index);
    }));
    return {
      ...group,
      orders: uniqueOrders,
      orderCount: customerOrderKeys.size,
      collectionIds: uniqueOrders.map((order: any) => order.collectionId).filter(Boolean),
      collectionId: uniqueOrders.find((order: any) => order.collectionId)?.collectionId || group.collectionId,
      quantity: uniqueOrders.reduce((sum: number, order: any) => sum + Number(order.quantity || 0), 0),
      actualQuantity: uniqueOrders.reduce((sum: number, order: any) => sum + Number(order.actualQuantity || 0), 0),
      status: farmStatus,
    };
  });
};

const stopStatusLabel = (value: string) => ({
  pending: "Waiting for pickup",
  ready_for_pickup: "Ready for pickup",
  team_assigned: "Assigned to pickup partner",
  en_route: "On the way to farm",
  started: "Pickup started",
  arrived_at_farm: "Arrived at farm",
  collected: "Collected",
  departed_farm: "Departed farm",
  arrived_warehouse: "At warehouse",
} as Record<string, string>)[value] || value.replace(/_/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());

export default function DeliveryPickupRoutesPage() {
  const [routeView, setRouteView] = useState<"pickup" | "transfers" | "hub" | "b2b">("pickup");
  const [selectedRouteId, setSelectedRouteId] = useState<string>("");
  const [datePeriod, setDatePeriod] = useState<"today" | "yesterday">("today");
  const offersQ = useQuery({
    queryKey: ["myPickupOffers"],
    queryFn: () => api.get("/delivery/me/pickup-offers"),
    refetchInterval: 5000,
  });
  const routesQ = useQuery({
    queryKey: ["myPickupRoutes"],
    queryFn: () => api.get("/delivery/me/pickup-routes"),
    refetchInterval: 10000,
  });
  const hubTransfersQ = useQuery({
    queryKey: ["myFarmerFulfillmentHubTransfers"],
    queryFn: () => api.get("/delivery/me/farmer-fulfillment-hub-transfers"),
    refetchInterval: 5000,
  });
  const warehouseTransfersQ = useQuery({
    queryKey: ["myWarehouseFulfillmentTransfers"],
    queryFn: () => api.get("/delivery/me/warehouse-fulfillment-transfers"),
    refetchInterval: 5000,
  });
  const b2bDeliveriesQ = useQuery({
    queryKey: ["myAssignedB2BDeliveries"],
    queryFn: () => api.get("/delivery/me/b2b-delivery-orders"),
    refetchInterval: 5000,
  });
  const [b2bRecipientName, setB2bRecipientName] = useState<Record<string, string>>({});
  const [b2bGoodsCondition, setB2bGoodsCondition] = useState<Record<string, "good" | "issue_reported">>({});
  const [b2bHandoverConfirmed, setB2bHandoverConfirmed] = useState<Record<string, boolean>>({});
  const [b2bGroupRecipientName, setB2bGroupRecipientName] = useState<Record<string, string>>({});
  const [b2bGroupGoodsCondition, setB2bGroupGoodsCondition] = useState<Record<string, "good" | "issue_reported">>({});
  const [b2bGroupHandoverConfirmed, setB2bGroupHandoverConfirmed] = useState<Record<string, boolean>>({});
  const [b2bGroupHandoverBusy, setB2bGroupHandoverBusy] = useState<string>("");
  const [b2bCashAmount, setB2bCashAmount] = useState<Record<string, string>>({});
  const [b2bCashReference, setB2bCashReference] = useState<Record<string, string>>({});
  const [b2bCashBusy, setB2bCashBusy] = useState<string>("");
  const [b2bGroupStartBusy, setB2bGroupStartBusy] = useState<string>("");
  const [expandedFarmStops, setExpandedFarmStops] = useState<Record<string, boolean>>({});
  const [expandedWarehouseStopOrders, setExpandedWarehouseStopOrders] = useState<Record<string, boolean>>({});
  const [warehouseBulkBusy, setWarehouseBulkBusy] = useState<string>("");
  const [hubBulkBusy, setHubBulkBusy] = useState<string>("");
  const [selectedWarehouseRouteKey, setSelectedWarehouseRouteKey] = useState<string>("");
  const [selectedWarehouseMarkerId, setSelectedWarehouseMarkerId] = useState<string>("");
  const [warehouseMapCoordinates, setWarehouseMapCoordinates] = useState<Record<string, {lat:number;lng:number}>>({});
  const [partnerLiveLocation, setPartnerLiveLocation] = useState<{lat:number;lng:number;accuracy:number;timestamp:number} | null>(null);
  const [partnerApproximateLocation, setPartnerApproximateLocation] = useState<{lat:number;lng:number;accuracy:number;timestamp:number} | null>(null);
  const [partnerLocationStatus, setPartnerLocationStatus] = useState("Waiting for GPS permission");
  const [warehouseRouteMetrics, setWarehouseRouteMetrics] = useState<{routeKey:string;distanceKm:number|null;durationMinutes:number|null;source:"driving"|"stored"|"straight_line"|null}>({routeKey:"",distanceKm:null,durationMinutes:null,source:null});
  const lastWarehouseLocationSentAt = useRef(0);
  const marketplaceQ = useQuery({
    queryKey: ["warehousePickupJobs"],
    queryFn: () => api.get("/delivery/me/pickup-jobs"),
    refetchInterval: 5000,
  });
  const allOffers = offersQ.data?.data?.routes || [];
  const allRoutes = routesQ.data?.data?.routes || [];
  const allPickupJobs = marketplaceQ.data?.data?.openJobs || [];
  const allAcceptedPickupJobs = marketplaceQ.data?.data?.acceptedJobs || [];
  const allHubTransfers = hubTransfersQ.data?.data?.transfers || [];
  // Warehouse-to-warehouse routes must never include same-district
  // warehouse-to-Local-Hub legs. Local Hubs have their own route tab and API.
  const isLocalHubDestination = (item: any) => {
    const facilityType = String(item?.destinationFacilityType || item?.destinationType || item?.destinationEntityType || item?.destinationWarehouseType || "").trim().toLowerCase().replace(/[ -]+/g, "_");
    return facilityType === "local_hub" || facilityType === "hub" ||
      item?.isLocalHub === true || item?.destinationIsLocalHub === true ||
      Boolean(item?.localHubId || item?.destinationLocalHubId);
  };
  // This workspace is exclusively for inter-district physical-warehouse legs.
  // Keep Local Hub and same-district records out even if a legacy API row is
  // missing its destinationFacilityType or still points at a hub login profile.
  const warehouseTransferRows = (warehouseTransfersQ.data?.data?.transfers || []).filter((item: any) =>
    !isLocalHubDestination(item) && !isSameDistrictWarehouseTransfer(item)
  );
  // API recovery can return more than one copy of the same exact transfer leg
  // (canonical transfer + legacy leg + outgoing-stock recovery). Select the
  // most advanced status for that leg so an old "Assigned" copy cannot keep
  // an already-arrived leg on the active route. Different endpoints remain
  // distinct even when they share one parent order ID.
  const dedupedWarehouseTransferRows = (() => {
    const byLeg = new Map<string, any>();
    for (const item of warehouseTransferRows) {
      const orderId = String(item?.orderId || item?.eventRequestId || item?.orderNumber || "");
      const sourceId = String(item?.sourceWarehouseId || item?.warehouseId || "");
      const destinationId = String(item?.destinationWarehouseId || item?.targetWarehouseId || item?.toWarehouseId || "");
      const transferId = String(item?.id || item?._id || "");
      const key = orderId && sourceId && destinationId
        ? [orderId, sourceId, destinationId].join("::")
        : transferId || [orderId, sourceId, destinationId].join("::");
      const existing = byLeg.get(key);
      if (!existing) {
        byLeg.set(key, item);
        continue;
      }
      const incomingRank = getTransferLifecycleRank(item);
      const existingRank = getTransferLifecycleRank(existing);
      const incomingCanonical = Boolean(item?.isWarehouseFulfillmentOrder);
      const existingCanonical = Boolean(existing?.isWarehouseFulfillmentOrder);
      const incomingUpdated = new Date(item?.updatedAt || item?.arrivedAtDestination || item?.assignedAt || 0).getTime() || 0;
      const existingUpdated = new Date(existing?.updatedAt || existing?.arrivedAtDestination || existing?.assignedAt || 0).getTime() || 0;
      if (
        incomingRank > existingRank ||
        (incomingRank === existingRank && incomingCanonical && !existingCanonical) ||
        (incomingRank === existingRank && incomingCanonical === existingCanonical && incomingUpdated > existingUpdated)
      ) {
        byLeg.set(key, item);
      }
    }
    return Array.from(byLeg.values());
  })();
  const allWarehouseTransfers = dedupedWarehouseTransferRows.map((item: any) => {
    const rawStatus = normalizeTransferStatus(item?.status || item?.transferStatus || item?.warehouseFulfillmentStage);
    const status = [
      "partner_assigned", "destination_warehouse_transfer_assigned",
      "destination_warehouse_partner_assigned", "destination_warehouse_transfer_pending",
    ].includes(rawStatus)
      ? "assigned"
      : ["collected_at_source", "source_collection_confirmed"].includes(rawStatus)
        ? "collected_at_source"
        : [
            "started", "destination_warehouse_in_transit",
            "destination_warehouse_transfer_in_transit", "transfer_in_transit",
          ].includes(rawStatus)
          ? "in_transit"
          : [
              "destination_warehouse_arrived_pending_receipt", "destination_warehouse_arrived",
              "arrived", "arrived_at_warehouse", "arrived_warehouse", "arrival_recorded",
              "arrival_at_destination", "arrived_at_destination_warehouse",
            ].includes(rawStatus)
            ? "arrived_at_destination"
            : rawStatus || "assigned";
    return { ...item, status };
  }).filter((item: any) => !isDestinationReceiptConfirmed(item));
  const b2bDeliveries = b2bDeliveriesQ.data?.data?.orders || [];
  const b2bDeliveryGroups = useMemo(() => {
    const grouped = new Map<string, any[]>();
    const normalizeAddress = (value: any) => {
      if (typeof value === "string") return value.toLowerCase().split(/\\s+/).filter(Boolean).join(" ");
      if (!value || typeof value !== "object") return "";
      // Keep this normalization identical to warehouse.py's
      // _order_consolidation_address_key helper.
      const fields = [
        value.addressLine1 || value.address_line1 || value.line1 || value.street,
        value.addressLine2 || value.address_line2 || value.line2,
        value.locality || value.town || value.city,
        value.district || value.districtName,
        value.state,
        value.postalCode || value.pincode || value.zipCode,
      ];
      return fields.filter(Boolean).map((part:any)=>String(part).toLowerCase().split(/\\s+/).filter(Boolean).join(" ")).join(" ");
    };
    for (const order of b2bDeliveries) {
      const rfqId = String(order.rfqId || "").trim();
      const buyerId = String(order.businessUserId || "").trim();
      const destinationId = String(order.destinationWarehouseId || "").trim();
      const recurring = Boolean(order.contractId || order.scheduledDeliveryDate || order.isRecurring);
      const orderType = recurring ? "b2b_recurring" : "b2b_one_off";
      const deliveryDate = String(order.scheduledDeliveryDate || order.deliveryDeadline || order.requiredDate || order.nextDeliveryAt || order.createdAt || "").slice(0,10);
      const addressKey = normalizeAddress(order.deliveryAddress);
      const timeSlot = String(order.deliveryTimeSlot || "").trim().toLowerCase();
      // Match the warehouse consolidation identity exactly. RFQ, buyer,
      // destination, recurring type, date, address and time slot must all match.
      // Legacy rows missing identity fields remain separate rather than guessed.
      const key = rfqId && buyerId && destinationId
        ? [orderType, buyerId, rfqId, destinationId, deliveryDate, addressKey, timeSlot].join("|")
        : "single:" + String(order.id || order.orderNumber);
      grouped.set(key, [...(grouped.get(key) || []), order]);
    }
    return [...grouped.entries()].map(([key, rows]) => {
      const orders = rows.slice().sort((a:any,b:any)=>String(a.orderNumber||a.id).localeCompare(String(b.orderNumber||b.id)));
      const first = orders[0];
      const pendingStart = orders.filter((order:any)=>
        String(order.status || "").toLowerCase() === "in_transit" && !order.finalDeliveryStartedAt
      );
      const completed = orders.filter((order:any)=>["delivered","completed","delivered_to_business"].includes(String(order.status||"").toLowerCase()));
      const inProgress = orders.filter((order:any)=>Boolean(order.finalDeliveryStartedAt) && !["delivered","completed","delivered_to_business"].includes(String(order.status||"").toLowerCase()));
      const terminalDeliveryStatuses = ["delivered","completed","delivered_to_business","cancelled"];
      const handoverPendingOrders = orders.filter((order:any)=>!terminalDeliveryStatuses.includes(String(order.status||"").toLowerCase()));
      const handoverReadyOrders = handoverPendingOrders.filter((order:any)=>
        String(order.status||"").toLowerCase()==="in_transit"
        && ["accepted","resolved"].includes(String(order.goodsReceipt?.status||"").toLowerCase())
      );
      const handoverWaitingOrders = handoverPendingOrders.filter((order:any)=>!handoverReadyOrders.includes(order));
      const quantity = orders.reduce((sum:number,order:any)=>sum+Number(order.quantityKg||0),0);
      const paymentLines = orders.map((order:any) => {
        const total = Math.max(0, Number(order.totalAmount || 0));
        const paid = Math.min(total, Math.max(0, Number(order.paidAmount ?? order.advanceAmount ?? 0)));
        const due = Math.max(0, Number(order.amountDue ?? (total - paid)));
        const cashCollected = Math.max(0, Number(order.cashCollectedAmount || 0));
        const onlinePaid = Math.max(0, Number(order.onlinePaidAmount ?? Math.max(0, paid - cashCollected)));
        const rawMode = String(order.paymentMode || order.paymentMethod || "").trim().toLowerCase().replace(/[- ]+/g, "_");
        const isCod = ["cod", "cash_on_delivery"].includes(rawMode);
        const modeLabel = isCod
          ? "Cash on Delivery (COD)"
          : ["online", "prepaid", "upi", "card", "net_banking", "razorpay"].includes(rawMode)
            ? "Online / Prepaid"
            : String(order.paymentMode || order.paymentMethod || "Payment mode not recorded").replace(/_/g, " ");
        return {
          order,
          total,
          due,
          cashCollected,
          onlinePaid,
          isCod,
          modeLabel,
          receiptAccepted: ["accepted", "resolved"].includes(String(order.goodsReceipt?.status || "").toLowerCase()),
        };
      });
      const codPaymentLines = paymentLines.filter((line:any) => line.isCod && line.due > 0.009);
      const onlinePaymentLines = paymentLines.filter((line:any) => !line.isCod && line.due > 0.009);
      const codDue = codPaymentLines.reduce((sum:number,line:any) => sum + line.due, 0);
      const onlineBalanceDue = onlinePaymentLines.reduce((sum:number,line:any) => sum + line.due, 0);
      const cashCollectedTotal = paymentLines.reduce((sum:number,line:any) => sum + line.cashCollected, 0);
      const codReceiptsAccepted = codPaymentLines.length > 0 && codPaymentLines.every((line:any) => line.receiptAccepted);
      const paymentModes = [...new Set(paymentLines.map((line:any) => line.modeLabel))];
      const paymentModeLabel = paymentModes.length === 1 ? paymentModes[0] : "Mixed payment methods";
      const totalOrderValue = paymentLines.reduce((sum:number,line:any) => sum + line.total, 0);
      const totalOnlinePaid = paymentLines.reduce((sum:number,line:any) => sum + line.onlinePaid, 0);
      const address = first.deliveryAddress;
      const addressText = typeof address === "string"
        ? address
        : [address?.addressLine1,address?.address_line1,address?.street,address?.line1,address?.locality,address?.area,address?.city,address?.district,address?.state,address?.pincode].filter(Boolean).join(", ") || "Address not recorded";
      return {
        key,
        orders,
        buyerName: first.businessName || "Business buyer",
        rfqNumber: first.rfqNumber || first.rfqId || "",
        destinationWarehouseName: first.destinationWarehouseName || "",
        deliveryAddress: addressText,
        deliveryDate: first.scheduledDeliveryDate || first.deliveryDeadline || first.requiredDate || first.nextDeliveryAt || first.createdAt || null,
        deliveryTimeSlot: first.deliveryTimeSlot || "",
        pendingStart,
        completed,
        inProgress,
        handoverPendingOrders,
        handoverReadyOrders,
        handoverWaitingOrders,
        handoverDue: paymentLines.reduce((sum:number,line:any)=>sum+line.due,0),
        canCompleteGroupHandover: handoverPendingOrders.length>0 && handoverWaitingOrders.length===0 && handoverReadyOrders.length===handoverPendingOrders.length,
        quantity,
        totalAmount: totalOrderValue,
        paymentLines,
        paymentModes,
        paymentModeLabel,
        totalOrderValue,
        totalOnlinePaid,
        codPaymentLines,
        codDue,
        onlineBalanceDue,
        cashCollectedTotal,
        codReceiptsAccepted,
        allDelivered: orders.length>0 && completed.length===orders.length,
      };
    }).sort((a:any,b:any)=>{
      // Put groups that still need a delivery partner action at the top.
      // Mixed groups (some portions started, some not) stay at the top until
      // every remaining portion has been started. Completed groups go last.
      const priority = (group:any) =>
        group.pendingStart.length > 0 ? 0 :
        group.inProgress.length > 0 ? 1 :
        group.allDelivered ? 2 : 1;
      const priorityDifference = priority(a) - priority(b);
      if (priorityDifference !== 0) return priorityDifference;
      // Within each workflow priority, process the earliest delivery date first.
      return String(a.deliveryDate||"").localeCompare(String(b.deliveryDate||""));
    });
  }, [b2bDeliveries]);

  // Keep unfinished routes from earlier days visible while viewing Today so a
  // delivery partner cannot lose sight of work that still needs handover.
  // Once the warehouse handover is recorded, the farm pickup route leaves
  // the active route workspace and is shown in Pickup History instead.
  const routes = allRoutes.filter((item: any) => {
    if (isCustomerDeliveryRecord(item) || isPickupCompleted(item)) return false;
    const routeType = String(item?.routeType || item?.workflowType || "").toLowerCase().replace(/[ -]+/g, "_");
    const nonPickupTypes = new Set([
      "warehouse_transfer", "warehouse_to_destination_warehouse",
      "warehouse_to_local_hub", "hub_transfer", "customer_delivery",
      "last_mile_delivery", "business_delivery", "b2b_delivery",
    ]);
    if (nonPickupTypes.has(routeType)) return false;
    return isInDatePeriod(item, datePeriod, "pickup") ||
      (datePeriod === "today" && isCarryoverRoute(item));
  });
  const selectedRoute = routes.find((item: any) => String(item.id || item._id) === selectedRouteId) || routes[0] || null;
  // The offers endpoint can return a stale open copy of an order whose valid route
  // is already assigned and visible in My Routes. Match by route ID AND stable
  // business identifiers because legacy duplicate documents may have different Mongo IDs.
  const normalizeRouteKey = (value: any) => String(value ?? "").trim().toLocaleLowerCase();
  const routeBusinessKeys = (route: any) => {
    const keys = new Set<string>();
    const add = (value: any) => {
      const normalized = normalizeRouteKey(value);
      if (normalized && normalized !== "order reference unavailable" && normalized !== "undefined" && normalized !== "null") {
        keys.add(normalized);
      }
    };
    add(route?.id);
    add(route?._id);
    add(route?.routeNumber);
    add(route?.b2bOrderId);
    add(route?.orderNumber);
    add(route?.orderNo);
    for (const id of route?.orderIds || []) add(id);
    for (const stop of route?.stops || []) {
      add(stop?.b2bOrderId);
      add(stop?.orderNumber);
      add(stop?.orderNo);
      add(stop?.orderId);
      for (const order of stop?.orders || []) {
        add(order?.b2bOrderId);
        add(order?.orderNumber);
        add(order?.orderNo);
        add(order?.orderId);
      }
    }
    return keys;
  };
  const activeRouteKeys = new Set<string>();
  for (const route of allRoutes) {
    // Suppress stale duplicate offers while the same business order is assigned,
    // in progress, completed, or already handed over to the warehouse. Otherwise
    // a returned route can reappear as a new offer and fail capacity checks.
    if (["assigned", "started", "arrived_at_farm", "collected", "departed_farm", "completed", "returned_to_warehouse", "arrived_warehouse", "warehouse_received", "received", "stored"].includes(
      normalizeRouteKey(route?.status)
    )) {
      for (const key of routeBusinessKeys(route)) activeRouteKeys.add(key);
    }
  }
  const offers = allOffers.filter((item: any) => {
    if (isCustomerDeliveryRecord(item) || !isInDatePeriod(item, datePeriod, "pickup")) return false;
    // This card is specifically the marketplace of routes still available to
    // claim. Assigned routes (including ones claimed by this partner) belong
    // only in My Farm Pickup Routes and must never appear twice.
    if (normalizeRouteKey(item?.status || "offered") !== "offered") return false;
    const keys = routeBusinessKeys(item);
    return !Array.from(keys).some((key) => activeRouteKeys.has(key));
  });
  const pickupJobs = allPickupJobs.filter((item: any) => !isCustomerDeliveryRecord(item) && isInDatePeriod(item, datePeriod, "pickup"));
  const acceptedPickupJobs = allAcceptedPickupJobs.filter((item: any) =>
    !isCustomerDeliveryRecord(item) && !isPickupCompleted(item) && (
      isInDatePeriod(item, datePeriod, "pickup") ||
      (datePeriod === "today" && isCarryoverRoute(item))
    )
  );
  // Active assignments must remain visible until the partner completes the
  // transfer, even when the original assignment date is older than Today or
  // Yesterday. However, the date filter must never re-add a terminal arrival:
  // the previous "date OR active status" expression brought completed rows
  // from today back into the active route section.
  const isTerminalWarehouseTransfer = (item: any) => isDestinationReceiptConfirmed(item);
  const isActiveWarehouseTransfer = (item: any) => [
    "assigned", "accepted", "collected_at_source", "source_collection_confirmed",
    "started", "in_transit", "partner_assigned", "destination_warehouse_transfer_assigned",
    "destination_warehouse_partner_assigned", "destination_warehouse_transfer_pending",
    "destination_warehouse_in_transit", "destination_warehouse_transfer_in_transit",
    // Arrival remains active until the destination warehouse confirms receipt.
    "arrived", "arrived_at_destination", "destination_warehouse_arrived",
    "destination_warehouse_arrived_pending_receipt", "arrived_at_warehouse",
    "arrived_warehouse", "arrival_recorded", "arrival_at_destination",
    "arrived_at_destination_warehouse",
  ].includes(normalizeRouteKey(item?.status || item?.transferStatus || item?.warehouseFulfillmentStage));
  const hubTransfers = allHubTransfers.filter((item: any) =>
    !isTerminalWarehouseTransfer(item) && (
      isInDatePeriod(item, datePeriod, "transfer") || isActiveWarehouseTransfer(item)
    )
  );
  // Local Hub transfer operations are grouped by source warehouse and
  // destination Local Hub, matching the consolidated Warehouse Transfer view.
  const hubTransferGroups = (() => {
    const groups = new Map<string, any[]>();
    hubTransfers.forEach((item:any) => {
      const source = String(item.sourceWarehouseId || item.warehouseId || item.sourceWarehouseName || "source-unknown");
      const hub = String(item.localHubId || item.destinationLocalHubId || item.destinationHubId || item.localHubName || "hub-unknown");
      const key = source + "::" + hub;
      groups.set(key, [...(groups.get(key) || []), item]);
    });
    return Array.from(groups.entries()).map(([key, transfers]) => ({
      key,
      transfers,
      sourceWarehouseName: transfers[0]?.sourceWarehouseName || transfers[0]?.warehouseName || "Source warehouse",
      localHubName: transfers[0]?.localHubName || transfers[0]?.destinationLocalHubName || transfers[0]?.destinationHubName || "Local Hub",
      assigned: transfers.filter((item:any) => item.status === "assigned"),
      inTransit: transfers.filter((item:any) => ["in_transit","started"].includes(String(item.status || "").toLowerCase())),
      arrived: transfers.filter((item:any) => item.status === "arrived_at_hub"),
      quantity: transfers.reduce((sum:number,item:any) => sum + Number(item.quantity || item.quantityKg || 0), 0),
    }));
  })();
  const warehouseTransfers = allWarehouseTransfers.filter((item: any) =>
    !isTerminalWarehouseTransfer(item) && (
      isInDatePeriod(item, datePeriod, "transfer") || isActiveWarehouseTransfer(item)
    )
  );

  // One map route represents a source → destination warehouse pair. Multiple
  // orders on that same pair are grouped together for selection and bulk work.
  const warehouseRouteGroups = Object.entries(warehouseTransfers.reduce((groups: Record<string, any[]>, transfer: any) => {
    const sourceId = String(transfer.sourceWarehouseId || transfer.warehouseId || transfer.sourceWarehouseName || "source");
    (groups[sourceId] ||= []).push(transfer);
    return groups;
  }, {})).map(([key, transfers]) => ({ key, transfers:[...transfers].sort((l:any,r:any) => {
    const ld=Number(l.distanceKm ?? l.distance ?? Number.POSITIVE_INFINITY), rd=Number(r.distanceKm ?? r.distance ?? Number.POSITIVE_INFINITY);
    return Number.isFinite(ld)&&Number.isFinite(rd)&&ld!==rd ? ld-rd : String(l.destinationWarehouseName||"").localeCompare(String(r.destinationWarehouseName||""));
  }) }));
  const selectedWarehouseRoute = warehouseRouteGroups.find((group) => group.key === selectedWarehouseRouteKey) || warehouseRouteGroups[0] || null;
  const selectedWarehouseTransfers = selectedWarehouseRoute?.transfers || [];
  const selectedSourceWarehouse = selectedWarehouseTransfers[0] || null;
  // Never present a location saved on an old transfer as the partner's current
  // location. Only the fresh browser GPS watcher can populate this value.
  const displayedPartnerLocation = partnerLiveLocation;
  const sourceWarehousePoint = (() => {
    const first = selectedWarehouseTransfers[0] || {};
    const id = String(first.sourceWarehouseId || first.warehouseId || first.sourceWarehouseName || "source");
    const district = getWarehouseDistrict(first, "source");
    return getWarehousePointForTransfer(first, "source", warehouseMapCoordinates[getWarehouseMapCoordinateKey(id, district)]);
  })();
  const liveDistanceToSourceKm = partnerLiveLocation && sourceWarehousePoint
    ? distanceBetweenWarehousePointsKm(partnerLiveLocation, sourceWarehousePoint)
    : null;
  const approximateDistanceToSourceKm = !partnerLiveLocation && partnerApproximateLocation && sourceWarehousePoint
    ? distanceBetweenWarehousePointsKm(partnerApproximateLocation, sourceWarehousePoint)
    : null;
  const selectedAssignedCount = selectedWarehouseTransfers.filter((item:any)=>item.status==="assigned").length;
  const selectedInTransitCount = selectedWarehouseTransfers.filter((item:any)=>item.status==="in_transit").length;
  const groupWarehouseDestinationStops = (items:any[]) => {
    const groups = new Map<string, any[]>();
    items.forEach((item:any) => {
      const key = String(item.destinationWarehouseId || item.destinationWarehouseName || item.id);
      groups.set(key, [...(groups.get(key) || []), item]);
    });
    return Array.from(groups.entries()).map(([key, transfers]) => {
      const arrivedCount = transfers.filter((x:any) => ["arrived_at_destination","completed","received_at_destination"].includes(String(x.status || "").toLowerCase())).length;
      const inTransitCount = transfers.filter((x:any) => ["in_transit","started","destination_warehouse_in_transit","destination_warehouse_transfer_in_transit"].includes(String(x.status || "").toLowerCase())).length;
      const collectedCount = transfers.filter((x:any) => ["collected_at_source","source_collection_confirmed"].includes(String(x.status || "").toLowerCase())).length;
      const assignedCount = transfers.filter((x:any) => ["assigned","accepted","partner_assigned","destination_warehouse_transfer_assigned","destination_warehouse_partner_assigned","destination_warehouse_transfer_pending"].includes(String(x.status || "").toLowerCase())).length;
      const status = inTransitCount ? "in_transit" : assignedCount ? "assigned" : collectedCount ? "collected_at_source" : "arrived_at_destination";
      return { ...transfers[0], id: key, status, destinationTransferCount: transfers.length,
        destinationArrivedCount: arrivedCount, destinationInTransitCount: inTransitCount,
        destinationCollectedCount: collectedCount, destinationAssignedCount: assignedCount };
    });
  };
  const rawSelectedDestinationStops = groupWarehouseDestinationStops(selectedWarehouseTransfers);
  // Preserve the actual workflow order on the map and in the operation panel.
  // Completed stops stay first, the stop currently in transit stays next, and
  // waiting/assigned destinations follow. Re-optimizing all stops by distance
  // can move a completed or active stop and make the blue route disagree with
  // the sequential transfer controls.
  const getWarehouseStopPriority = (item:any) => {
    const status=String(item?.status || "").toLowerCase().replace(/[ -]+/g,"_");
    if (["arrived_at_destination","completed","received_at_destination","destination_warehouse_arrived_pending_receipt"].includes(status)) return 0;
    if (["in_transit","destination_warehouse_in_transit","destination_warehouse_transfer_in_transit"].includes(status)) return 1;
    if (["assigned","accepted","partner_assigned","destination_warehouse_transfer_assigned","destination_warehouse_partner_assigned"].includes(status)) return 2;
    return 3;
  };
  const sortWarehouseStopsByWorkflow = (stops:any[]) =>
    stops.map((stop:any,index:number)=>({stop,index}))
      .sort((a:any,b:any)=>{
        const priority=getWarehouseStopPriority(a.stop)-getWarehouseStopPriority(b.stop);
        if(priority!==0) return priority;
        // When resuming an assigned route, use the partner's latest GPS point
        // to choose the nearest unfinished destination. Preserve API order if
        // GPS or registered destination coordinates are unavailable.
        if(displayedPartnerLocation){
          const distance=(stop:any)=>{
            const id=String(stop.destinationWarehouseId||stop.destinationWarehouseName||stop.id);
            const district=getWarehouseDistrict(stop,"destination");
            const key=getWarehouseMapCoordinateKey(id,district);
            const point=getWarehousePointForTransfer(stop,"destination",warehouseMapCoordinates[key]);
            return point?distanceBetweenWarehousePointsKm(displayedPartnerLocation,point):Number.POSITIVE_INFINITY;
          };
          const da=distance(a.stop),db=distance(b.stop);
          if(Number.isFinite(da)&&Number.isFinite(db)&&Math.abs(da-db)>0.01) return da-db;
        }
        return a.index-b.index;
      })
      .map((entry:any)=>entry.stop);
  // Plan destination order with a nearest-neighbour route: start at the
  // registered source warehouse, then repeatedly choose the closest unvisited
  // destination from the previous warehouse. Never use partner GPS for planning.
  const nearestNeighbourDestinationStops = (() => {
    const first = selectedWarehouseTransfers[0] || {};
    if (!first || rawSelectedDestinationStops.length < 2) return rawSelectedDestinationStops;
    const sourceId = String(first.sourceWarehouseId || first.warehouseId || first.sourceWarehouseName || "source");
    const sourceDistrict = getWarehouseDistrict(first,"source");
    const sourceKey = getWarehouseMapCoordinateKey(sourceId,sourceDistrict);
    const sourcePoint = getWarehousePointForTransfer(first,"source",warehouseMapCoordinates[sourceKey]);
    const candidates = rawSelectedDestinationStops.map((stop:any,index:number)=>{
      const id=String(stop.destinationWarehouseId||stop.destinationWarehouseName||stop.id);
      const district=getWarehouseDistrict(stop,"destination");
      const key=getWarehouseMapCoordinateKey(id,district);
      return {stop,index,point:getWarehousePointForTransfer(stop,"destination",warehouseMapCoordinates[key])};
    });
    // If any warehouse is missing valid coordinates, keep the established
    // workflow order instead of inventing a route or guessing a district centre.
    if (!isPlausibleWarehousePoint(sourcePoint) || candidates.some((entry:any)=>!isPlausibleWarehousePoint(entry.point))) {
      // Do not reorder by status when coordinates are missing: that makes a
      // farther/previously-arrived destination appear ahead of the nearest stop.
      // Preserve API order until every real warehouse location is resolved.
      return rawSelectedDestinationStops;
    }
    const remaining=[...candidates];
    const ordered:any[]=[];
    let current=sourcePoint;
    while(remaining.length){
      remaining.sort((a:any,b:any)=>{
        const da=distanceBetweenWarehousePointsKm(current,a.point);
        const db=distanceBetweenWarehousePointsKm(current,b.point);
        return Math.abs(da-db)>0.001?da-db:a.index-b.index;
      });
      const next=remaining.shift();
      const legDistanceKm=distanceBetweenWarehousePointsKm(current,next.point);
      ordered.push({...next.stop,routeLegDistanceKm:legDistanceKm});
      current=next.point;
    }
    return ordered;
  })();
  const workflowOrderedDestinationStops = nearestNeighbourDestinationStops;
  const orderedDestinationStopsForDisplay = nearestNeighbourDestinationStops
    .map((stop:any,index:number)=>({stop,index}))
    .sort((a:any,b:any)=>{
      const priority=getWarehouseStopPriority(a.stop)-getWarehouseStopPriority(b.stop);
      return priority !== 0 ? priority : a.index-b.index;
    })
    .map((entry:any)=>entry.stop);
  const mapOrderedDestinationStops = orderedDestinationStopsForDisplay;

  const warehouseMapMarkers = Array.from(warehouseRouteGroups.reduce((markers:Map<string,any>,group) => {
    const add=(item:any,kind:"source"|"destination",count:number) => {
      const id=kind==="source"?String(item.sourceWarehouseId||item.warehouseId||item.sourceWarehouseName||"source"):String(item.destinationWarehouseId||item.destinationWarehouseName||item.id);
      const stored=kind==="source"
        ? item.sourceWarehouseLocation || item.sourceWarehouse?.location
        : item.destinationWarehouseLocation || item.destinationWarehouse?.location;
      const district=getWarehouseDistrict(item,kind);
      const coordinateKey=getWarehouseMapCoordinateKey(id,district);
      const point=getWarehousePointForTransfer(item,kind,warehouseMapCoordinates[coordinateKey]);
      const name=getWarehouseDisplayName(item,kind);
      const address=getWarehouseAddressText(kind==="source"
        ? item.sourceWarehouseAddress || item.sourceWarehouse?.address
        : item.destinationWarehouseAddress || item.destinationWarehouse?.address);
      const state=kind==="source"?item.sourceWarehouseState:item.destinationWarehouseState;
      const markerAddress=!point && address
        ? [address,district,state,"India"].filter(Boolean).join(", ")
        : undefined;
      const completed = kind==="source"
        ? group.transfers.length>0 && group.transfers.every((x:any)=>x.status!=="assigned")
        : group.transfers.length>0 && group.transfers.every((x:any)=>["arrived_at_destination","completed","received_at_destination"].includes(String(x.status||"").toLowerCase()));
      const markerType = completed ? "completed" : kind;
      const old=markers.get(id);
      if(old){old.orderCount+=count;old.routeKeys=Array.from(new Set([...old.routeKeys,group.key]));if(!old.roles.includes(kind))old.roles.push(kind);old.completed=old.completed&&completed;old.markerType=old.completed?"completed":old.roles.length>1?"both":old.roles[0];old.color=old.markerType==="completed"?"#15803d":old.markerType==="both"?"#7c3aed":kind==="source"?"#15803d":"#dc2626";old.label=String(old.orderCount);}
      else markers.set(id,{id:"warehouse-"+id,lat:point?.lat!=null?Number(point.lat):undefined,lng:point?.lng!=null?Number(point.lng):undefined,address:markerAddress,title:name||"Warehouse",markerType,completed,roles:[kind],color:completed?"#15803d":kind==="source"?"#15803d":"#dc2626",label:String(count),info:(kind==="source"?"Source · Collect":"Destination · Transfer")+" · "+count+" order(s) · "+(completed?"Completed ✓":"Pending"),routeKey:group.key,routeKeys:[group.key],orderCount:count});
    };
    const first=group.transfers[0]||{};
    add(first,"source",group.transfers.length);
    const dests=new Map<string,any[]>();
    group.transfers.forEach((item:any)=>{const id=String(item.destinationWarehouseId||item.destinationWarehouseName||item.id);dests.set(id,[...(dests.get(id)||[]),item]);});
    dests.forEach(rows=>add(rows[0],"destination",rows.length));
    return markers;
  },new Map<string,any>()).values());
  const selectedWarehouseMarker = warehouseMapMarkers.find((marker:any) =>
    marker.id === selectedWarehouseMarkerId && marker.routeKeys.includes(selectedWarehouseRoute?.key || "")
  ) || null;
  const selectedWarehouseRoutePoints = (() => {
    const first = selectedWarehouseTransfers[0] || {};
    if (!selectedWarehouseRoute || !first) return [];
    const sourceId = String(first.sourceWarehouseId || first.warehouseId || first.sourceWarehouseName || "source");
    const sourceDistrict = getWarehouseDistrict(first,"source");
    const sourceKey = getWarehouseMapCoordinateKey(sourceId,sourceDistrict);
    const source = getWarehousePointForTransfer(first,"source",warehouseMapCoordinates[sourceKey]);
    const destinations = mapOrderedDestinationStops.map((stop:any) => {
      const id = String(stop.destinationWarehouseId || stop.destinationWarehouseName || stop.id);
      const district = getWarehouseDistrict(stop,"destination");
      const key = getWarehouseMapCoordinateKey(id,district);
      return getWarehousePointForTransfer(stop,"destination",warehouseMapCoordinates[key]);
    });
    if (!isPlausibleWarehousePoint(source) || destinations.some((point:any)=>!isPlausibleWarehousePoint(point))) return [];
    // The planned route always starts at the source warehouse. Partner GPS
    // is shown separately and must not distort the source-to-destination route.
    return [source,...destinations].map((point:any)=>({lat:Number(point.lat),lng:Number(point.lng)}));
  })();
  const selectedWarehouseRoutePointsKey = selectedWarehouseRoutePoints.map((point:any)=>point.lat+","+point.lng).join("|");
  // Keep the map marker order aligned with the selected route: source first,
  // then destinations in the same optimized order used by the operation panel.
  // The map can use these markers to draw a route while a missing warehouse
  // coordinate is being geocoded asynchronously.
  const selectedWarehouseRouteMarkers = warehouseMapMarkers
    .filter((marker:any)=>marker.routeKeys.includes(selectedWarehouseRoute?.key||""))
    .sort((a:any,b:any)=>{
      const aSource=a.roles?.includes("source")?0:1;
      const bSource=b.roles?.includes("source")?0:1;
      if(aSource!==bSource) return aSource-bSource;
      const stopOrder=(marker:any)=>{
        const id=String(marker.id||"").replace(/^warehouse-/,"");
        return workflowOrderedDestinationStops.findIndex((stop:any)=>
          String(stop.destinationWarehouseId||stop.destinationWarehouseName||stop.id)===id
        );
      };
      return stopOrder(a)-stopOrder(b);
    });
  // The marker list is built from each warehouse's resolved coordinates. Use it
  // as a resilient route fallback when one transfer record lacks a coordinate
  // field even though its corresponding map marker has a valid resolved point.
  const fullWarehouseRouteDisplayPoints = (
    selectedWarehouseRoutePoints.length > 1
      ? selectedWarehouseRoutePoints
      : selectedWarehouseRouteMarkers
          .filter((marker:any)=>Number.isFinite(Number(marker.lat))&&Number.isFinite(Number(marker.lng)))
          .map((marker:any)=>({lat:Number(marker.lat),lng:Number(marker.lng)}))
  );
  // Bulk actions apply to the entire selected source route, not one map pin.
  const operationWarehouseTransfers = selectedWarehouseTransfers;
  const operationAssignedCount = operationWarehouseTransfers.filter((item:any)=>item.status==="assigned").length;
  const operationCollectedCount = operationWarehouseTransfers.filter((item:any)=>item.status==="collected_at_source").length;
  const operationInTransitCount = operationWarehouseTransfers.filter((item:any)=>item.status==="in_transit").length;
  const operationReceiptPendingCount = operationWarehouseTransfers.filter((item:any) =>
    item.status === "arrived_at_destination" && !isDestinationReceiptConfirmed(item)
  ).length;
  const operationArrivedCount = operationWarehouseTransfers.filter((item:any) =>
    item.status === "arrived_at_destination"
  ).length;
  const rawOperationDestinationStops = groupWarehouseDestinationStops(operationWarehouseTransfers);
  // Use the same nearest-neighbour route order for the operation panel,
  // timeline and map. Keep already-arrived stops first and the active in-transit
  // stop next, but preserve the planned nearest-neighbour order within each
  // progress group so the displayed sequence never contradicts the map.
  const operationDestinationStops = orderedDestinationStopsForDisplay;
  // Visit one destination at a time. The next stop opens only after every
  // transfer assigned to the current destination has recorded physical arrival.
  const operationStopRows = operationDestinationStops.map((stop:any) => {
    const stopId=String(stop.destinationWarehouseId||stop.destinationWarehouseName||stop.id);
    const transfers=operationWarehouseTransfers.filter((x:any)=>String(x.destinationWarehouseId||x.destinationWarehouseName||x.id)===stopId);
    const assigned=transfers.filter((x:any)=>x.status==="assigned");
    const collected=transfers.filter((x:any)=>x.status==="collected_at_source");
    const inTransit=transfers.filter((x:any)=>x.status==="in_transit");
    const arrived=transfers.filter((x:any)=>x.status==="arrived_at_destination");
    const receiptPending=arrived.filter((x:any)=>!isDestinationReceiptConfirmed(x));
    const receiptConfirmed=arrived.filter((x:any)=>isDestinationReceiptConfirmed(x));
    // Physical arrival is not a completed warehouse transfer. Keep the stop
    // active until destination receipt is explicitly confirmed.
    return {stop,stopId,transfers,assigned,collected,inTransit,arrived,receiptPending,receiptConfirmed,complete:transfers.length>0&&receiptConfirmed.length===transfers.length};
  });
  const activeOperationStop=operationStopRows.find((x:any)=>!x.complete&&x.transfers.length>0)||null;
  const activeOperationTransfers=activeOperationStop?.transfers||[];
  const activeOperationAssigned=activeOperationStop?.assigned||[];
  const activeOperationCollected=activeOperationStop?.collected||[];
  const activeOperationInTransit=activeOperationStop?.inTransit||[];
  // Any still-assigned orders are outstanding source collections, even when
  // other orders in this same multi-destination route are already in transit
  // or have arrived. Confirm only those remaining orders; never reset progress.
  const sourceCollectionPending=operationAssignedCount>0;
  const sourceCollectionOrders=operationWarehouseTransfers.filter((item:any)=>item.status==="assigned");
  const completedOperationStops=operationStopRows.filter((x:any)=>x.complete).length;
  const operationRouteComplete=operationStopRows.length>0&&completedOperationStops===operationStopRows.length;
  // Show the full itinerary before departure; after Start Transfer, focus only
  // on the active leg from the source/last completed warehouse to this stop.
  const activeLegInTransit = activeOperationInTransit.length > 0 && Boolean(activeOperationStop);
  const previousCompletedStop = activeLegInTransit
    ? [...operationStopRows].slice(0, operationStopRows.findIndex((entry:any)=>entry.stopId===activeOperationStop.stopId)).filter((entry:any)=>entry.complete).slice(-1)[0]
    : null;
  const activeWarehouseOriginId = activeLegInTransit
    ? String(previousCompletedStop?.stop?.destinationWarehouseId || previousCompletedStop?.stop?.destinationWarehouseName || previousCompletedStop?.stop?.id ||
      selectedWarehouseTransfers[0]?.sourceWarehouseId || selectedWarehouseTransfers[0]?.warehouseId || selectedWarehouseTransfers[0]?.sourceWarehouseName || "")
    : "";
  const activeWarehouseDestinationId = activeLegInTransit
    ? String(activeOperationStop?.stop?.destinationWarehouseId || activeOperationStop?.stop?.destinationWarehouseName || activeOperationStop?.stop?.id || "")
    : "";
  const warehouseMapMarkersForDisplay = activeLegInTransit
    ? selectedWarehouseRouteMarkers.filter((marker:any) => {
        const markerWarehouseId = String(marker.id || "").replace(/^warehouse-/,"");
        return markerWarehouseId === activeWarehouseOriginId || markerWarehouseId === activeWarehouseDestinationId;
      })
    : selectedWarehouseRouteMarkers;
  const activeLegOrigin = previousCompletedStop?.stop || selectedSourceWarehouse;
  const activeLegDestination = activeOperationStop?.stop;
  const getMapPointForWarehouse = (item:any, kind:"source"|"destination") => {
    if (!item) return null;
    const id=String(kind==="source"?(item.sourceWarehouseId||item.warehouseId||item.sourceWarehouseName):(item.destinationWarehouseId||item.destinationWarehouseName||item.id));
    const district=getWarehouseDistrict(item,kind);
    const key=getWarehouseMapCoordinateKey(id,district);
    const point=getWarehousePointForTransfer(item,kind,warehouseMapCoordinates[key]);
    return isPlausibleWarehousePoint(point)?{lat:Number(point.lat),lng:Number(point.lng)}:null;
  };
  const activeLegPoints = activeLegInTransit
    ? [getMapPointForWarehouse(activeLegOrigin,"source"),getMapPointForWarehouse(activeLegDestination,"destination")].filter(Boolean) as {lat:number;lng:number}[]
    : [];
  // Partner GPS is prepended to the complete warehouse itinerary when fresh;
  // the map retains source and all ordered destination stops at every stage.
  const mapPartnerPosition = partnerLiveLocation || partnerApproximateLocation;
  const livePartnerRoutePoint = mapPartnerPosition && isPlausibleWarehousePoint(mapPartnerPosition)
    ? {lat:Number(mapPartnerPosition.lat),lng:Number(mapPartnerPosition.lng)}
    : null;
  const sourceWarehouseRoutePoint = fullWarehouseRouteDisplayPoints[0] || null;
  const firstDestinationRoutePoint = fullWarehouseRouteDisplayPoints[1] || null;
  // Show the complete planned journey in one continuous route:
  // current partner location (when fresh GPS is available) -> source warehouse
  // -> nearest destination warehouse -> next nearest destination warehouse.
  // If GPS permission/location is unavailable, keep the warehouse itinerary
  // visible instead of hiding the entire route or drawing only a single pin.
  const selectedWarehouseRouteDisplayPoints = [
    ...(livePartnerRoutePoint ? [livePartnerRoutePoint] : []),
    ...fullWarehouseRouteDisplayPoints,
  ].filter((point:any, index:number, all:any[]) =>
    index === 0 || Math.abs(Number(point.lat) - Number(all[index - 1].lat)) > 0.000001 ||
      Math.abs(Number(point.lng) - Number(all[index - 1].lng)) > 0.000001
  );
  const locationMarker = partnerLiveLocation
    ? {
        id:"warehouse-partner-live",
        lat:partnerLiveLocation.lat,
        lng:partnerLiveLocation.lng,
        title:"Your current location",
        markerType:"partner",
        roles:["partner"],
        color:"#2563eb",
        label:"YOU",
        info:`Current delivery partner GPS location · accuracy ±${Math.round(partnerLiveLocation.accuracy)} m`,
        routeKeys:[selectedWarehouseRoute?.key||""],
      }
    : partnerApproximateLocation
      ? {
          id:"warehouse-partner-approximate",
          lat:partnerApproximateLocation.lat,
          lng:partnerApproximateLocation.lng,
          title:"Approximate device location",
          markerType:"partner",
          roles:["partner"],
          color:"#d97706",
          label:"YOU ~",
          info:`Approximate device location only · accuracy ±${Math.round(partnerApproximateLocation.accuracy)} m. Not used to confirm collection.`,
          routeKeys:[selectedWarehouseRoute?.key||""],
        }
      : null;
  const warehouseMapMarkersWithPartner = locationMarker
    ? [...warehouseMapMarkersForDisplay.filter((marker:any)=>marker.markerType!=="partner"),locationMarker]
    : warehouseMapMarkersForDisplay;
  const selectedWarehouseRouteDisplayPointsKey = selectedWarehouseRouteDisplayPoints
    .map((point:any)=>point.lat+","+point.lng).join("|");
  // Native Google Maps directions give the transfer map the same road-route
  // presentation as the farm pickup map, including ordered stops and ETAs.
  const selectedWarehouseRouteMapUrl = selectedWarehouseRouteDisplayPoints.length > 1
    ? "https://www.google.com/maps?output=embed&saddr=" +
      encodeURIComponent(selectedWarehouseRouteDisplayPoints[0].lat + "," + selectedWarehouseRouteDisplayPoints[0].lng) +
      "&daddr=" +
      encodeURIComponent(selectedWarehouseRouteDisplayPoints[selectedWarehouseRouteDisplayPoints.length - 1].lat + "," + selectedWarehouseRouteDisplayPoints[selectedWarehouseRouteDisplayPoints.length - 1].lng) +
      (selectedWarehouseRouteDisplayPoints.length > 2
        ? "&waypoints=" + encodeURIComponent(selectedWarehouseRouteDisplayPoints.slice(1, -1).map((point:any)=>point.lat + "," + point.lng).join("|"))
        : "")
    : "";
  const selectedWarehouseRouteOpenUrl = selectedWarehouseRouteMapUrl
    ? selectedWarehouseRouteMapUrl.replace("output=embed&", "")
    : "";

  useEffect(() => {
    let cancelled = false;
    const routeKey = selectedWarehouseRoute?.key || "";
    if (!routeKey) {
      setWarehouseRouteMetrics({routeKey:"",distanceKm:null,durationMinutes:null,source:null});
      return;
    }
    const transfers = selectedWarehouseRoute?.transfers || [];
    const storedDistances = rawSelectedDestinationStops.map((stop:any) => Number(stop.distanceKm ?? stop.distance));
    const storedDistanceKm = storedDistances.length && storedDistances.every((value:number)=>Number.isFinite(value)&&value>0)
      ? storedDistances.reduce((sum:number,value:number)=>sum+value,0)
      : null;
    const storedDurations = rawSelectedDestinationStops.map((stop:any) => {
      const direct = Number(stop.estimatedDurationMinutes ?? stop.estimatedTravelMinutes ?? stop.durationMinutes);
      if (Number.isFinite(direct) && direct > 0) return direct;
      const value = String(stop.estimatedDuration ?? stop.estimatedTime ?? "").trim();
      if (!value) return null;
      const hours = value.match(/(\d+(?:\.\d+)?)\s*(?:h|hr|hour)/i);
      const minutes = value.match(/(\d+(?:\.\d+)?)\s*(?:m|min|minute)/i);
      if (hours || minutes) return Number(hours?.[1] || 0) * 60 + Number(minutes?.[1] || 0);
      const numeric = Number(value);
      return Number.isFinite(numeric) && numeric > 0 ? numeric : null;
    });
    const storedDurationMinutes = storedDurations.length && storedDurations.every((value:any)=>value != null)
      ? storedDurations.reduce((sum:number,value:any)=>sum+Number(value),0)
      : null;
    const points = selectedWarehouseRouteDisplayPoints;
    if (points.length < 2) {
      setWarehouseRouteMetrics({routeKey,distanceKm:storedDistanceKm,durationMinutes:storedDurationMinutes,source:storedDistanceKm != null || storedDurationMinutes != null ? "stored" : null});
      return;
    }
    const coordinates = points.map((point:any)=>point.lng+","+point.lat).join(";");
    const endpoints = [
      "https://router.project-osrm.org/route/v1/driving/"+coordinates+"?overview=false&steps=false&alternatives=false",
      "https://routing.openstreetmap.de/routed-car/route/v1/driving/"+coordinates+"?overview=false&steps=false&alternatives=false",
    ];
    const loadDrivingMetrics = async () => {
      for (const endpoint of endpoints) {
        try {
          const response = await fetch(endpoint);
          if (!response.ok) throw new Error("Driving router returned " + response.status);
          const data = await response.json();
          if (cancelled) return;
          const route = data?.code === "Ok" ? data?.routes?.[0] : null;
          if (!route || !Number.isFinite(Number(route.distance)) || !Number.isFinite(Number(route.duration))) {
            throw new Error("No driving route returned");
          }
          setWarehouseRouteMetrics({routeKey,distanceKm:Number(route.distance)/1000,durationMinutes:Number(route.duration)/60,source:"driving"});
          return;
        } catch {
          if (cancelled) return;
        }
      }
      if (cancelled) return;
      if (storedDistanceKm != null || storedDurationMinutes != null) {
        setWarehouseRouteMetrics({routeKey,distanceKm:storedDistanceKm,durationMinutes:storedDurationMinutes,source:"stored"});
        return;
      }
      // Do not present straight-line distance as a driving estimate.
      setWarehouseRouteMetrics({routeKey,distanceKm:null,durationMinutes:null,source:null});
    };
    void loadDrivingMetrics();
    return ()=>{cancelled=true;};
  },[selectedWarehouseRoute?.key,selectedWarehouseRouteDisplayPointsKey,warehouseMapCoordinates]);

  useEffect(() => {
    if (!warehouseRouteGroups.length) {
      setSelectedWarehouseRouteKey("");
      return;
    }
    if (!warehouseRouteGroups.some((group) => group.key === selectedWarehouseRouteKey)) {
      setSelectedWarehouseRouteKey(warehouseRouteGroups[0].key);
      setSelectedWarehouseMarkerId("");
    }
  }, [warehouseTransfersQ.data, selectedWarehouseRouteKey]);

  useEffect(() => {
    if (!selectedWarehouseRoute) { setSelectedWarehouseMarkerId(""); return; }
    const routeMarkers = warehouseMapMarkers.filter((marker:any)=>marker.routeKeys.includes(selectedWarehouseRoute.key));
    if (!routeMarkers.some((marker:any)=>marker.id===selectedWarehouseMarkerId)) {
      const sourceMarker = routeMarkers.find((marker:any)=>marker.roles?.includes("source")) || routeMarkers[0];
      setSelectedWarehouseMarkerId(sourceMarker?.id || "");
    }
  }, [selectedWarehouseRoute?.key, warehouseMapMarkers.map((marker:any)=>marker.id).join("|"), selectedWarehouseMarkerId]);

  // Resolve the registered warehouse address even when GPS exists. Some legacy
  // warehouse records contain stale coordinates (including a partner's GPS);
  // address-derived coordinates must take precedence for map pins and routes.
  useEffect(() => {
    let cancelled = false;
    const resolveWarehouseLocations = async () => {
      const pending: Array<{key:string; address:string}> = [];
      const seen = new Set<string>();
      warehouseRouteGroups.forEach(({transfers}) => {
        transfers.forEach((transfer:any) => {
          const sourceId = String(transfer.sourceWarehouseId || transfer.warehouseId || transfer.sourceWarehouseName || "source");
          const sourceAddress = getWarehouseAddressText(
            transfer.sourceWarehouseAddress ||
            transfer.sourceWarehouse?.address ||
            transfer.sourceWarehouseLocation?.address ||
            transfer.warehouseAddress ||
            ""
          );
          const sourceDistrict = getWarehouseDistrict(transfer,"source");
          const sourceState = transfer.sourceWarehouseState || transfer.sourceWarehouse?.state || "";
          const sourceName = String(transfer.sourceWarehouseName || transfer.sourceWarehouse?.name || "Source warehouse").trim();
          // Never geocode a warehouse using only its display name or district:
          // names such as "shark" are ambiguous and district centroids are not
          // the physical warehouse. Use its full registered address only.
          const sourceQuery = sourceAddress
            ? [sourceAddress, sourceDistrict, sourceState, "India"].filter(Boolean).join(", ")
            : "";
          const sourceKey = getWarehouseMapCoordinateKey(sourceId,sourceDistrict);
          if (sourceQuery && !seen.has(sourceKey)) {
            pending.push({key:sourceKey,address:sourceQuery});
            seen.add(sourceKey);
          }

          const destinationId = String(transfer.destinationWarehouseId || transfer.destinationWarehouseName || "destination");
          const destinationAddress = getWarehouseAddressText(
            transfer.destinationWarehouseAddress ||
            transfer.destinationWarehouse?.address ||
            transfer.destinationWarehouseLocation?.address ||
            ""
          );
          const destinationDistrict = getWarehouseDistrict(transfer,"destination");
          const destinationState = transfer.destinationWarehouseState || transfer.destinationWarehouse?.state || "";
          const destinationName = String(transfer.destinationWarehouseName || transfer.destinationWarehouse?.name || "Destination warehouse").trim();
          // The destination warehouse must also resolve from its registered
          // address, not a generic warehouse name or district centroid.
          const destinationQuery = destinationAddress
            ? [destinationAddress, destinationDistrict, destinationState, "India"].filter(Boolean).join(", ")
            : "";
          const destinationKey = getWarehouseMapCoordinateKey(destinationId,destinationDistrict);
          if (destinationQuery && !seen.has(destinationKey)) {
            pending.push({key:destinationKey,address:destinationQuery});
            seen.add(destinationKey);
          }
        });
      });
      for (const item of pending) {
        const coords = await geocodeAddress(item.address);
        if (cancelled) return;
        const valid = normalizeWarehousePoint(coords);
        if (valid) setWarehouseMapCoordinates((current) => ({...current,[item.key]:valid}));
      }
    };
    void resolveWarehouseLocations();
    return () => { cancelled = true; };
  }, [warehouseTransfersQ.data]);

  useEffect(() => {
    if (routeView !== "transfers" || !warehouseTransfers.length) {
      setPartnerLiveLocation(null);
      setPartnerApproximateLocation(null);
      setPartnerLocationStatus("Live location tracking starts automatically when a warehouse transfer route is open");
      return;
    }
    if (!navigator.geolocation) {
      setPartnerLiveLocation(null);
      setPartnerApproximateLocation(null);
      setPartnerLocationStatus("This browser does not support automatic device location");
      return;
    }

    let cancelled = false;
    setPartnerLiveLocation(null);
    setPartnerApproximateLocation(null);
    setPartnerLocationStatus("Automatically locating your device…");

    const acceptDevicePosition = (position: GeolocationPosition) => {
      if (cancelled) return;
      const timestamp = Number(position.timestamp);
      const ageMs = Date.now() - timestamp;
      const accuracy = Number(position.coords.accuracy);
      const point = {
        lat: Number(position.coords.latitude),
        lng: Number(position.coords.longitude),
        accuracy,
      };
      if (!isPlausibleWarehousePoint(point) || !Number.isFinite(timestamp) ||
          ageMs < -5000 || ageMs > 120000 || !Number.isFinite(accuracy) ||
          accuracy <= 0 || accuracy > 50000) {
        setPartnerLocationStatus("Waiting for a valid current device location…");
        return;
      }

      const currentPoint = { ...point, timestamp };
      setPartnerApproximateLocation(currentPoint);
      if (accuracy <= 150) {
        setPartnerLiveLocation(currentPoint);
        setPartnerLocationStatus(`Live GPS active · ±${Math.round(accuracy)} m`);
      } else {
        setPartnerLiveLocation(null);
        setPartnerLocationStatus(`Approximate live location · ±${Math.round(accuracy)} m. Collection confirmation requires accuracy within 150 m.`);
      }

      // Persist both precise and coarse readings with their accuracy. The API
      // stores the accuracy value; source collection still rejects readings
      // above 150 m on the server.
      if (Date.now() - lastWarehouseLocationSentAt.current >= 15000) {
        lastWarehouseLocationSentAt.current = Date.now();
        void api.post("/delivery/me/warehouse-fulfillment-transfers/location", undefined, {
          params: { latitude: currentPoint.lat, longitude: currentPoint.lng, accuracy: currentPoint.accuracy },
        }).catch((error: any) => console.warn("Unable to sync live transfer location", error));
      }
    };

    const reportLocationError = (error: GeolocationPositionError) => {
      if (cancelled) return;
      const message = error.code === 1
        ? "Location permission is blocked. Allow location for localhost in Edge to display your live position automatically."
        : error.code === 2
          ? "Windows could not determine a device location. Check Windows Location Services."
          : error.code === 3
            ? "Device location is taking longer than expected. Waiting for the next automatic location update…"
            : "Device location is unavailable. Waiting for the next automatic update…";
      setPartnerLocationStatus(message);
      console.warn("Automatic device location update unavailable", { code: error.code, message: error.message });
    };

    // Request an initial position automatically when this route view opens.
    // If Windows has no GPS hardware, fall back to its network-based location.
    navigator.geolocation.getCurrentPosition(
      acceptDevicePosition,
      error => {
        if (cancelled) return;
        if (error.code === 1) {
          reportLocationError(error);
          return;
        }
        navigator.geolocation.getCurrentPosition(
          acceptDevicePosition,
          reportLocationError,
          { enableHighAccuracy: false, maximumAge: 30000, timeout: 30000 }
        );
      },
      { enableHighAccuracy: true, maximumAge: 0, timeout: 18000 }
    );

    // Keep the device position updated automatically as the partner moves.
    // Use the platform's best available location provider so desktops without
    // a dedicated GPS chip can still supply a coarse live marker.
    const watch = navigator.geolocation.watchPosition(
      acceptDevicePosition,
      error => {
        if (cancelled) return;
        if (error.code === 1) {
          reportLocationError(error);
          return;
        }
        navigator.geolocation.getCurrentPosition(
          acceptDevicePosition,
          reportLocationError,
          { enableHighAccuracy: false, maximumAge: 30000, timeout: 30000 }
        );
      },
      { enableHighAccuracy: false, maximumAge: 5000, timeout: 30000 }
    );

    return () => {
      cancelled = true;
      navigator.geolocation.clearWatch(watch);
    };
  }, [routeView, warehouseTransfers.length]);

  // Precise and approximate device positions both expire after 30 seconds.
  // Only the precise position is eligible for distance checks and status actions.
  useEffect(() => {
    if (!partnerLiveLocation && !partnerApproximateLocation) return;
    const expiryCheck = window.setInterval(() => {
      const now = Date.now();
      if (partnerLiveLocation && now - partnerLiveLocation.timestamp > 30000) {
        setPartnerLiveLocation(null);
        setPartnerLocationStatus("Live GPS fix expired. Waiting for a fresh position…");
      }
      if (partnerApproximateLocation && now - partnerApproximateLocation.timestamp > 120000) {
        setPartnerApproximateLocation(null);
        setPartnerLocationStatus("Approximate device location expired. Use Get Current Location to refresh.");
      }
    }, 5000);
    return () => window.clearInterval(expiryCheck);
  }, [partnerLiveLocation, partnerApproximateLocation]);

  // The same route can appear in both "My Routes" and the offers feed.
  // Count each actual route once; pickup jobs are stops/orders within routes,
  // not additional routes, so they must not inflate these summary totals.
  // Offers can include routes already claimed by another partner. Only count
  // offers still open to claim, plus the routes assigned to this partner.
  const openOffers = offers.filter((item: any) => String(item?.status || "offered").toLowerCase() === "offered");
  const summaryPickupRoutes = uniqueById([...routes, ...openOffers]).filter((item: any) =>
    isInDatePeriod(item, datePeriod, "pickup") ||
    (datePeriod === "today" && isCarryoverRoute(item) && !isPickupCompleted(item))
  );
  const isPickupInProgress = (item: any) =>
    ["started", "arrived_at_farm", "collected", "departed_farm", "pickup_in_progress"].includes(normalizeRouteKey(item?.status));
  const pickupInProgressCount = summaryPickupRoutes.filter(isPickupInProgress).length;
  const pickupCompletedCount = summaryPickupRoutes.filter(isPickupCompleted).length;
  const pickupPendingCount = Math.max(0, summaryPickupRoutes.length - pickupInProgressCount - pickupCompletedCount);

  // Count each transfer once across the two route categories and use the
  // driver's arrival state, not a downstream warehouse/hub receipt state.
  const summaryTransfers = uniqueById(warehouseTransfers);
  const isTransferInProgress = (item: any) =>
    ["started", "picked_up", "collected", "departed_source", "in_transit", "transfer_in_progress", "out_for_delivery"].includes(normalizeRouteKey(item?.status));
  const transferInProgressCount = summaryTransfers.filter(isTransferInProgress).length;
  const transferCompletedCount = summaryTransfers.filter(isTransferCompleted).length;
  const transferPendingCount = Math.max(0, summaryTransfers.length - transferInProgressCount - transferCompletedCount);
  // B2B deliveries have their own lifecycle and are counted separately from
  // farm pickups and warehouse transfers.
  const b2bCompletedCount = b2bDeliveryGroups.filter((group:any) => group.allDelivered).length;
  const b2bInProgressCount = b2bDeliveryGroups.filter((group:any) =>
    group.inProgress.length > 0 && !group.allDelivered
  ).length;
  const b2bPendingCount = Math.max(0, b2bDeliveryGroups.length - b2bCompletedCount - b2bInProgressCount);
  const overduePickupCount = datePeriod === "today"
    ? allRoutes.filter((item: any) => isCarryoverRoute(item) && !isPickupCompleted(item) && !isInDatePeriod(item, "today")).length
    : 0;

  const accept = async (routeId: string) => {
    try {
      await api.post("/delivery/me/pickup-offers/" + routeId + "/accept");
      toast.success("Route accepted. You are now the pickup partner for this route.");
      await Promise.all([offersQ.refetch(), routesQ.refetch()]);
    } catch (e: any) {
      if (e?.response?.status === 409 || e?.status === 409) {
        toast.error("This route was accepted by another partner. Refreshing the accepted-by details.");
      } else {
        toast.error(e?.response?.data?.detail?.message || e?.message || "This route is no longer available");
      }
      await offersQ.refetch();
    }
  };

  const acceptMarketplaceJob = async (jobId: string) => {
    try {
      await api.post("/delivery/jobs/" + jobId + "/accept");
      toast.success("Warehouse pickup job accepted. The full farm route is now assigned to you.");
      await Promise.all([marketplaceQ.refetch(), routesQ.refetch()]);
    } catch (e: any) {
      toast.error(e?.response?.data?.detail || e?.message || "This pickup job is no longer available");
      await marketplaceQ.refetch();
      await routesQ.refetch();
    }
  };

  const actOnWarehouseTransfer = async (transfer:any,status:"started"|"arrived_at_destination") => {
    try {
      await api.put("/delivery/me/warehouse-fulfillment-transfers/"+transfer.id+"/status", undefined, {params:{status}});
      toast.success(status==="started"?"Warehouse-to-warehouse transfer started":"Arrival at destination warehouse recorded. Warehouse staff must confirm receipt.");
      await warehouseTransfersQ.refetch();
    } catch(e:any) {
      toast.error(e?.message || "Unable to update warehouse transfer");
    }
  };

  // Process every eligible order grouped under the same source warehouse.
  // Each transfer still uses its own existing status endpoint so the backend
  // validates and records every order independently.
  const actOnWarehouseGroup = async (group:any[], status:"collected_at_source"|"started"|"arrived_at_destination", groupKey:string) => {
    const eligible = group.filter((transfer:any) =>
      status === "collected_at_source" ? transfer.status === "assigned"
        : status === "started" ? transfer.status === "collected_at_source"
        : transfer.status === "in_transit"
    );
    if (!eligible.length || warehouseBulkBusy) return;
    setWarehouseBulkBusy(groupKey + ":" + status);
    const failures:string[] = [];
    let succeeded = 0;
    for (const transfer of eligible) {
      try {
        await api.put("/delivery/me/warehouse-fulfillment-transfers/"+transfer.id+"/status", undefined, {params:{status}});
        succeeded += 1;
      } catch (error:any) {
        failures.push(String(transfer.orderNumber || transfer.orderId || transfer.id) + ": " + (error?.response?.data?.detail || error?.message || "Failed"));
      }
    }
    setWarehouseBulkBusy("");
    await warehouseTransfersQ.refetch();
    if (failures.length) {
      toast.error(`${succeeded} of ${eligible.length} orders processed. ${failures.length} failed; review the affected orders.`);
      console.error("Warehouse bulk transfer errors", failures);
    } else {
      toast.success(status === "collected_at_source"
        ? `Confirmed source collection for ${succeeded} order(s). You can now start each destination leg.`
        : status === "started"
          ? `Started transfer for all ${succeeded} eligible order(s) from this warehouse.`
          : `Recorded destination arrival for all ${succeeded} eligible order(s) from this warehouse.`);
    }
  };

  const collectB2BGroupCash = async (group: any) => {
    const codLines = (group.codPaymentLines || []).slice().sort((a:any,b:any)=>
      String(a.order.orderNumber || a.order.id).localeCompare(String(b.order.orderNumber || b.order.id))
    );
    if (!codLines.length) {
      toast.error("There is no outstanding COD balance in this consolidated delivery.");
      return;
    }
    if (!group.codReceiptsAccepted) {
      toast.error("Ask the business buyer to inspect and accept every COD product portion before confirming cash collection.");
      return;
    }
    const inputValue = b2bCashAmount[group.key];
    const amount = Number(inputValue === undefined || inputValue.trim() === "" ? group.codDue.toFixed(2) : inputValue);
    if (!Number.isFinite(amount) || amount <= 0) {
      toast.error("Enter the cash amount actually received from the business buyer.");
      return;
    }
    if (amount > Number(group.codDue || 0) + 0.001) {
      toast.error("Cash collected cannot exceed the outstanding COD balance of ₹" + Number(group.codDue).toFixed(2) + ".");
      return;
    }

    setB2bCashBusy(group.key);
    let remaining = Math.round(amount * 100) / 100;
    let recorded = 0;
    const failures:string[] = [];
    const reference = String(b2bCashReference[group.key] || "").trim();

    // Allocate the physical cash received across the original COD order
    // balances in stable order. Each original B2B order gets its own ledger entry.
    for (const line of codLines) {
      if (remaining <= 0.009) break;
      const portion = Math.round(Math.min(line.due, remaining) * 100) / 100;
      if (portion <= 0) continue;
      const orderId = String(line.order.id || line.order.orderId || "").trim();
      if (!orderId) {
        failures.push("One B2B order is missing its ID.");
        break;
      }
      try {
        await api.post(
          "/delivery/me/b2b-delivery-orders/" + encodeURIComponent(orderId) + "/cash-collection",
          { amountReceived: portion, receiptReference: reference },
        );
        recorded = Math.round((recorded + portion) * 100) / 100;
        remaining = Math.round((remaining - portion) * 100) / 100;
      } catch (error:any) {
        failures.push((line.order.orderNumber || orderId) + ": " + (error?.response?.data?.detail || error?.message || "Cash collection failed"));
        break;
      }
    }

    if (recorded > 0) {
      toast.success("Recorded ₹" + recorded.toFixed(2) + " cash against the original B2B order records. Hand the cash to the warehouse for settlement.");
      setB2bCashAmount((old) => ({ ...old, [group.key]: "" }));
      await b2bDeliveriesQ.refetch();
    }
    if (failures.length) {
      toast.error(failures.join("; ") + (recorded > 0 ? " Earlier successful portions remain recorded; refresh before retrying." : ""));
    } else if (remaining > 0.009) {
      toast.error("₹" + remaining.toFixed(2) + " of the entered amount could not be allocated. Refresh the delivery before retrying.");
    }
    setB2bCashBusy("");
  };

  const actOnB2BDelivery = async (order:any,status:"started"|"delivered") => {
    const orderId = String(order?.id || order?._id || "").trim();
    try {
      if (status === "delivered") {
        const recipientName = String(b2bRecipientName[orderId] || "").trim();
        if (!recipientName) {
          toast.error("Enter the name of the person who received the goods.");
          return;
        }
        if (b2bGoodsCondition[orderId] === "issue_reported") {
          toast.error("A goods issue is selected. Resolve it with the warehouse before completing delivery.");
          return;
        }
        if (!b2bHandoverConfirmed[orderId]) {
          toast.error("Confirm that the goods were handed over to the named recipient.");
          return;
        }
      }
      await api.put("/delivery/me/b2b-delivery-orders/"+encodeURIComponent(orderId)+"/status", undefined, {
        params: {
          status,
          ...(status === "delivered" ? {
            recipient_name: String(b2bRecipientName[orderId] || "").trim(),
            goods_condition: b2bGoodsCondition[orderId] || "good",
            handover_confirmed: true,
          } : {}),
        },
      });
      toast.success(status === "started" ? "B2B delivery started" : "B2B order delivered to business");
      await b2bDeliveriesQ.refetch();
    } catch (e:any) {
      toast.error(e?.response?.data?.detail || e?.message || "Unable to update B2B delivery");
    }
  };

  const completeB2BDeliveryGroupHandover = async (group:any) => {
    const pending = group.handoverReadyOrders || [];
    const remaining = group.handoverPendingOrders || [];
    const recipientName = String(b2bGroupRecipientName[group.key] || "").trim();
    const goodsCondition = b2bGroupGoodsCondition[group.key] || "good";

    if (!pending.length || remaining.length !== pending.length) {
      toast.error("The buyer must accept every remaining product portion before the consolidated handover can be completed.");
      return;
    }
    if (!recipientName) {
      toast.error("Enter the name of the person who received the consolidated business order.");
      return;
    }
    if (goodsCondition !== "good") {
      toast.error("A goods issue or damage was reported. Resolve it with the warehouse before completing handover.");
      return;
    }
    if (!b2bGroupHandoverConfirmed[group.key]) {
      toast.error("Confirm that all products were handed over to the named recipient.");
      return;
    }
    if (Number(group.handoverDue || 0) > 0.009) {
      toast.error("Collect the outstanding COD cash or settle online balances before completing handover. Outstanding balance: ₹" + Number(group.handoverDue).toFixed(2) + ".");
      return;
    }

    setB2bGroupHandoverBusy(group.key);
    let completed = 0;
    const failures:string[] = [];
    for (const order of pending) {
      const orderId = String(order.id || order.orderId || order._id || "").trim();
      if (!orderId) {
        failures.push("A product portion is missing its original B2B order ID.");
        break;
      }
      try {
        await api.put(
          "/delivery/me/b2b-delivery-orders/" + encodeURIComponent(orderId) + "/status",
          undefined,
          {
            params: {
              status: "delivered",
              recipient_name: recipientName,
              goods_condition: goodsCondition,
              handover_confirmed: true,
            },
          },
        );
        completed++;
      } catch (error:any) {
        failures.push((order.orderNumber || orderId) + ": " + (error?.response?.data?.detail || error?.message || "Handover confirmation failed"));
        break;
      }
    }

    await b2bDeliveriesQ.refetch();
    setB2bGroupHandoverBusy("");
    if (failures.length) {
      toast.error(completed + " of " + pending.length + " product portion(s) completed. " + failures.join("; ") + " Refresh before retrying; successful portions are already recorded.");
    } else {
      toast.success("Consolidated handover completed for all " + completed + " product portion(s). Recipient: " + recipientName + ".");
      setB2bGroupHandoverConfirmed(old=>({...old,[group.key]:false}));
    }
  };

  const startB2BDeliveryGroup = async (group:any) => {
    const pending = group.pendingStart || [];
    if (!pending.length) {
      toast("All orders in this consolidated delivery have already started or completed.", { icon: "ℹ️" });
      return;
    }
    setB2bGroupStartBusy(group.key);
    let started = 0;
    const failures:string[] = [];
    for (const order of pending) {
      try {
        await api.put(
          "/delivery/me/b2b-delivery-orders/" + encodeURIComponent(String(order.id)) + "/status",
          undefined,
          { params: { status: "started" } },
        );
        started++;
      } catch (error:any) {
        failures.push((order.orderNumber || order.id) + ": " + (error?.response?.data?.detail || error?.message || "Could not start"));
      }
    }
    if (started) toast.success("Started final delivery for " + started + " of " + pending.length + " order portion(s) in " + (group.rfqNumber || "this B2B delivery") + ".");
    if (failures.length) toast.error(failures.slice(0,3).join("; "));
    setB2bGroupStartBusy("");
    await b2bDeliveriesQ.refetch();
  };

  const actOnHubTransfer = async (transfer:any,status:"started"|"arrived_at_hub") => {
    try {
      await api.put("/delivery/me/farmer-fulfillment-hub-transfers/"+transfer.id+"/status", undefined, {params:{status}});
      toast.success(status==="started"?"Warehouse-to-hub transfer started":"Arrival at local hub recorded. Hub staff must confirm receipt.");
      await hubTransfersQ.refetch();
    } catch(e:any) {
      toast.error(e?.message || "Unable to update local-hub transfer");
    }
  };

  // One group action processes every eligible Local Hub order in the
  // selected source-warehouse → Local-Hub route. Individual orders remain
  // visible for tracking, but do not expose separate Start Transfer buttons.
  const actOnHubGroup = async (group:any, status:"started"|"arrived_at_hub") => {
    const eligible = status === "started"
      ? group.assigned.filter((item:any) => !(item.dispatchAuthorizationRequired && !item.dispatchAuthorizedAt))
      : group.inTransit;
    if (!eligible.length || hubBulkBusy) return;
    setHubBulkBusy(group.key + ":" + status);
    const failures:string[] = [];
    let succeeded = 0;
    for (const transfer of eligible) {
      try {
        await api.put("/delivery/me/farmer-fulfillment-hub-transfers/" + transfer.id + "/status", undefined, {params:{status}});
        succeeded += 1;
      } catch (error:any) {
        failures.push(String(transfer.orderNumber || transfer.orderId || transfer.id) + ": " + (error?.response?.data?.detail || error?.message || "Failed"));
      }
    }
    setHubBulkBusy("");
    await hubTransfersQ.refetch();
    if (failures.length) {
      toast.error(succeeded + " of " + eligible.length + " Local Hub orders processed. " + failures.length + " failed; review the affected orders.");
      console.error("Local Hub bulk transfer errors", failures);
    } else {
      toast.success(status === "started"
        ? "Started Local Hub transfer for " + succeeded + " order(s) in this route."
        : "Recorded Local Hub arrival for " + succeeded + " order(s) in this route.");
    }
  };

  const contactFarm = (stop: any, via: "phone" | "message") => {
    const phone = String(
      stop?.farmerPhone ||
      (Array.isArray(stop?.orders) ? stop.orders.find((order: any) => order?.farmerPhone)?.farmerPhone : "") ||
      ""
    ).trim();
    if (!phone) {
      toast.error("Farmer contact number is not available");
      return;
    }
    if (via === "phone") {
      window.location.href = "tel:" + phone;
      return;
    }
    const whatsappNumber = phone.replace(/\\D/g, "");
    if (!whatsappNumber) {
      toast.error("Farmer contact number is invalid");
      return;
    }
    window.open("https://wa.me/" + whatsappNumber, "_blank", "noopener,noreferrer");
  };

  const act = async (
    route: any,
    status: string,
    collectionId?: string,
    actualQuantities?: Record<string, number>,
  ) => {
    try {
      await api.put(
        "/delivery/me/pickup-routes/" + route.id + "/status",
        actualQuantities,
        { params: { status, collectionId } }
      );
      toast.success(status === "collected" && actualQuantities ? "All orders at this farm marked collected" : status.replace(/_/g, " "));
      await routesQ.refetch();
    } catch (e: any) {
      toast.error(e?.message || "Unable to update pickup route");
    }
  };

  return (
    <div className="space-y-6">
      <header className="relative isolate min-h-[150px] overflow-hidden rounded-2xl border border-emerald-100 bg-gradient-to-r from-white via-sky-50 to-emerald-50 shadow-sm sm:min-h-[172px]">
        <div aria-hidden="true" className="absolute inset-y-0 right-0 -z-10 w-full bg-cover bg-center opacity-95 sm:w-[72%]" style={{ backgroundImage: "url('/images/farm-pickup-routes-banner.svg')" }} />
        <div className="absolute inset-0 -z-0 bg-gradient-to-r from-white via-white/90 to-white/10" />
        <div className="relative z-10 flex min-h-[150px] flex-col justify-center gap-4 px-5 py-5 sm:min-h-[172px] sm:flex-row sm:items-center sm:justify-between sm:px-7">
          <div className="flex min-w-0 items-center gap-4">
            <div className="hidden h-16 w-16 shrink-0 items-center justify-center rounded-2xl bg-emerald-700 text-white shadow-md sm:flex"><Route className="h-9 w-9" /></div>
            <div className="max-w-2xl min-w-0">
              <p className="mb-1 text-xs font-bold uppercase tracking-[0.13em] text-emerald-800 sm:text-sm">Delivery Partner Operations</p>
              <h1 className="text-2xl font-extrabold leading-tight tracking-tight text-slate-950 sm:text-4xl">{routeView === "pickup" ? "Farm Pickup Routes" : routeView === "transfers" ? "Warehouse Transfer Routes" : routeView === "hub" ? "Local Hub Transfers" : "B2B Business Deliveries"}</h1>
              <p className="mt-2 max-w-xl text-sm leading-5 text-slate-700 sm:text-base sm:leading-6">
                {routeView === "pickup" ? "Collect packed orders from farms and deliver sealed shipments to the assigned warehouse." : routeView === "transfers" ? "Move sealed shipments between source and destination warehouses." : routeView === "hub" ? "Transport assigned warehouse orders from the source warehouse to the destination Local Hub." : "Deliver assigned business orders and record the recipient handover."}
              </p>
            </div>
          </div>
        </div>
      </header>



      <section aria-labelledby="route-activity-heading" className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
        <div className="flex flex-col gap-4 border-b border-slate-100 bg-gradient-to-r from-white to-emerald-50/60 px-5 py-5 sm:flex-row sm:items-center sm:justify-between sm:px-6">
          <div className="flex items-start gap-3">
            <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-emerald-100 text-emerald-700">
              <Route className="h-5 w-5" />
            </div>
            <div>
              <h2 id="route-activity-heading" className="text-lg font-bold tracking-tight text-slate-950">Route Activity</h2>
              <p className="mt-1 text-sm text-slate-600">Track pending and completed work across your pickup and transfer routes.</p>
            </div>
          </div>
          <div className="inline-flex w-fit items-center rounded-xl border border-slate-200 bg-white p-1 shadow-sm">
            <Button type="button" size="sm" variant={datePeriod === "today" ? "default" : "ghost"} className={datePeriod === "today" ? "rounded-lg bg-emerald-700 px-4 text-white shadow-sm hover:bg-emerald-800" : "rounded-lg px-4 text-slate-600"} onClick={() => setDatePeriod("today")} aria-pressed={datePeriod === "today"}>Today</Button>
            <Button type="button" size="sm" variant={datePeriod === "yesterday" ? "default" : "ghost"} className={datePeriod === "yesterday" ? "rounded-lg bg-emerald-700 px-4 text-white shadow-sm hover:bg-emerald-800" : "rounded-lg px-4 text-slate-600"} onClick={() => setDatePeriod("yesterday")} aria-pressed={datePeriod === "yesterday"}>Yesterday</Button>
          </div>
        </div>

        <div className="grid gap-4 p-4 sm:p-5 lg:grid-cols-3">
          <article className="overflow-hidden rounded-xl border border-emerald-200 bg-white">
            <div className="flex items-center justify-between gap-3 bg-emerald-50/80 px-4 py-3">
              <div className="flex items-center gap-2.5">
                <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-white text-emerald-700 shadow-sm"><Route className="h-5 w-5" /></div>
                <div><h3 className="text-sm font-bold text-emerald-950">Farm Pickup Routes</h3><p className="text-xs text-emerald-800">Farm to assigned warehouse</p></div>
              </div>
              <span className="rounded-full bg-white px-2.5 py-1 text-xs font-semibold text-emerald-800 ring-1 ring-emerald-200">Pickup</span>
            </div>
            <div className="grid grid-cols-3 gap-2 p-4">
              <div className="rounded-xl border border-amber-100 bg-amber-50/70 p-3">
                <div className="flex items-center gap-1.5 text-amber-700"><Clock className="h-4 w-4"/><span className="text-[11px] font-semibold uppercase tracking-wide">Pending</span></div>
                <p className="mt-2 text-2xl font-extrabold tabular-nums text-slate-950">{pickupPendingCount}</p>
              </div>
              <div className="rounded-xl border border-blue-100 bg-blue-50/70 p-3">
                <div className="flex items-center gap-1.5 text-blue-700"><Truck className="h-4 w-4"/><span className="text-[11px] font-semibold uppercase tracking-wide">In progress</span></div>
                <p className="mt-2 text-2xl font-extrabold tabular-nums text-slate-950">{pickupInProgressCount}</p>
              </div>
              <div className="rounded-xl border border-emerald-100 bg-emerald-50/70 p-3">
                <div className="flex items-center gap-1.5 text-emerald-700"><CheckCircle2 className="h-4 w-4"/><span className="text-[11px] font-semibold uppercase tracking-wide">Completed</span></div>
                <p className="mt-2 text-2xl font-extrabold tabular-nums text-slate-950">{pickupCompletedCount}</p>
              </div>
            </div>
            {overduePickupCount > 0 && datePeriod === "today" && <div className="mx-4 mb-4 flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs leading-5 text-amber-800"><Clock className="mt-0.5 h-4 w-4 shrink-0"/><span>{overduePickupCount} unfinished route(s) from earlier days remain visible below.</span></div>}
          </article>

          <article className="overflow-hidden rounded-xl border border-blue-200 bg-white">
            <div className="flex items-center justify-between gap-3 bg-blue-50/80 px-4 py-3">
              <div className="flex items-center gap-2.5">
                <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-white text-blue-700 shadow-sm"><Truck className="h-5 w-5" /></div>
                <div><h3 className="text-sm font-bold text-blue-950">Warehouse Transfer Routes</h3><p className="text-xs text-blue-800">Warehouse to destination warehouse only</p></div>
              </div>
              <span className="rounded-full bg-white px-2.5 py-1 text-xs font-semibold text-blue-800 ring-1 ring-blue-200">Transfer</span>
            </div>
            <div className="grid grid-cols-3 gap-2 p-4">
              <div className="rounded-xl border border-amber-100 bg-amber-50/70 p-3">
                <div className="flex items-center gap-1.5 text-amber-700"><Clock className="h-4 w-4"/><span className="text-[11px] font-semibold uppercase tracking-wide">Pending</span></div>
                <p className="mt-2 text-2xl font-extrabold tabular-nums text-slate-950">{transferPendingCount}</p>
              </div>
              <div className="rounded-xl border border-blue-100 bg-blue-50/70 p-3">
                <div className="flex items-center gap-1.5 text-blue-700"><Truck className="h-4 w-4"/><span className="text-[11px] font-semibold uppercase tracking-wide">In progress</span></div>
                <p className="mt-2 text-2xl font-extrabold tabular-nums text-slate-950">{transferInProgressCount}</p>
              </div>
              <div className="rounded-xl border border-emerald-100 bg-emerald-50/70 p-3">
                <div className="flex items-center gap-1.5 text-emerald-700"><CheckCircle2 className="h-4 w-4"/><span className="text-[11px] font-semibold uppercase tracking-wide">Completed</span></div>
                <p className="mt-2 text-2xl font-extrabold tabular-nums text-slate-950">{transferCompletedCount}</p>
              </div>
            </div>
          </article>

          <article className="overflow-hidden rounded-xl border border-violet-200 bg-white">
            <div className="flex items-center justify-between gap-3 bg-violet-50/80 px-4 py-3">
              <div className="flex items-center gap-2.5">
                <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-white text-violet-700 shadow-sm"><Briefcase className="h-5 w-5" /></div>
                <div><h3 className="text-sm font-bold text-violet-950">B2B Business Deliveries</h3><p className="text-xs text-violet-800">Warehouse to business buyer</p></div>
              </div>
              <span className="rounded-full bg-white px-2.5 py-1 text-xs font-semibold text-violet-800 ring-1 ring-violet-200">B2B</span>
            </div>
            <div className="grid grid-cols-3 gap-2 p-4">
              <div className="rounded-xl border border-amber-100 bg-amber-50/70 p-3">
                <div className="flex items-center gap-1.5 text-amber-700"><Clock className="h-4 w-4"/><span className="text-[11px] font-semibold uppercase tracking-wide">Pending</span></div>
                <p className="mt-2 text-2xl font-extrabold tabular-nums text-slate-950">{b2bPendingCount}</p>
              </div>
              <div className="rounded-xl border border-blue-100 bg-blue-50/70 p-3">
                <div className="flex items-center gap-1.5 text-blue-700"><Truck className="h-4 w-4"/><span className="text-[11px] font-semibold uppercase tracking-wide">In progress</span></div>
                <p className="mt-2 text-2xl font-extrabold tabular-nums text-slate-950">{b2bInProgressCount}</p>
              </div>
              <div className="rounded-xl border border-emerald-100 bg-emerald-50/70 p-3">
                <div className="flex items-center gap-1.5 text-emerald-700"><CheckCircle2 className="h-4 w-4"/><span className="text-[11px] font-semibold uppercase tracking-wide">Completed</span></div>
                <p className="mt-2 text-2xl font-extrabold tabular-nums text-slate-950">{b2bCompletedCount}</p>
              </div>
            </div>
          </article>
        </div>
      </section>

      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-4 sm:gap-3">
        <Button
          type="button"
          variant={routeView === "pickup" ? "default" : "outline"}
          className={routeView === "pickup" ? "h-12 rounded-xl bg-emerald-700 text-sm font-semibold shadow-sm hover:bg-emerald-800 sm:text-base" : "h-12 rounded-xl border-slate-200 bg-white text-sm font-semibold text-slate-700 shadow-sm hover:bg-emerald-50 sm:text-base"}
          onClick={() => setRouteView("pickup")}
          aria-pressed={routeView === "pickup"}
        >
          <Route className="mr-2 h-5 w-5" /> Farm Pickup Routes
          <Badge className="ml-2" variant={routeView === "pickup" ? "secondary" : "outline"}>{summaryPickupRoutes.length}</Badge>
        </Button>
        <Button
          type="button"
          variant={routeView === "transfers" ? "default" : "outline"}
          className={routeView === "transfers" ? "h-12 rounded-xl bg-emerald-700 text-sm font-semibold shadow-sm hover:bg-emerald-800 sm:text-base" : "h-12 rounded-xl border-slate-200 bg-white text-sm font-semibold text-slate-700 shadow-sm hover:bg-emerald-50 sm:text-base"}
          onClick={() => setRouteView("transfers")}
          aria-pressed={routeView === "transfers"}
        >
          <Truck className="mr-2 h-5 w-5" /> Warehouse Transfer Routes
          <Badge className="ml-2" variant={routeView === "transfers" ? "secondary" : "outline"}>{warehouseTransfers.length}</Badge>
        </Button>
        <Button
          type="button"
          variant={routeView === "hub" ? "default" : "outline"}
          className={routeView === "hub" ? "h-12 rounded-xl bg-emerald-700 text-sm font-semibold shadow-sm hover:bg-emerald-800 sm:text-base" : "h-12 rounded-xl border-slate-200 bg-white text-sm font-semibold text-slate-700 shadow-sm hover:bg-emerald-50 sm:text-base"}
          onClick={() => setRouteView("hub")}
          aria-pressed={routeView === "hub"}
        >
          <Warehouse className="mr-2 h-5 w-5" /> Local Hub Transfers
          <Badge className="ml-2" variant={routeView === "hub" ? "secondary" : "outline"}>{hubTransfers.length}</Badge>
        </Button>
        <Button
          type="button"
          variant={routeView === "b2b" ? "default" : "outline"}
          className={routeView === "b2b" ? "h-12 rounded-xl bg-emerald-700 text-sm font-semibold shadow-sm hover:bg-emerald-800 sm:text-base" : "h-12 rounded-xl border-slate-200 bg-white text-sm font-semibold text-slate-700 shadow-sm hover:bg-emerald-50 sm:text-base"}
          onClick={() => setRouteView("b2b")}
          aria-pressed={routeView === "b2b"}
        >
          <Truck className="mr-2 h-5 w-5" /> B2B Business Deliveries
          <Badge className="ml-2" variant={routeView === "b2b" ? "secondary" : "outline"}>{b2bDeliveryGroups.length}</Badge>
        </Button>
      </div>

      {routeView === "b2b" && (
        <section className="space-y-4">
          <Card className="border-emerald-200">
            <CardHeader className="border-b bg-emerald-50/70">
              <CardTitle className="flex items-center gap-2 text-base"><Truck className="h-5 w-5"/>B2B Business Deliveries</CardTitle>
              <p className="text-sm text-muted-foreground">Only B2B orders assigned to your delivery-partner account appear here. Farm pickups and warehouse transfers remain in their own sections.</p>
            </CardHeader>
            <CardContent className="space-y-3 p-5">
              {b2bDeliveriesQ.isLoading ? (
                <p className="text-sm text-muted-foreground">Loading assigned B2B deliveries…</p>
              ) : b2bDeliveries.length === 0 ? (
                <div className="py-8 text-center">
                  <Truck className="mx-auto h-9 w-9 text-slate-400"/>
                  <h3 className="mt-3 font-semibold">No assigned B2B business deliveries</h3>
                  <p className="mt-1 text-sm text-muted-foreground">When a warehouse assigns and dispatches a B2B order to you, it will appear here.</p>
                  <Button className="mt-4" variant="outline" onClick={() => void b2bDeliveriesQ.refetch()}>Refresh B2B Deliveries</Button>
                </div>
              ) : b2bDeliveryGroups.map((group:any) => (
                <div key={group.key} className="overflow-hidden rounded-xl border border-emerald-200 bg-white">
                  <div className="flex flex-col gap-3 border-b border-emerald-100 bg-emerald-50/60 p-4 sm:flex-row sm:items-start sm:justify-between">
                    <div className="min-w-0 space-y-1">
                      <p className="text-base font-bold text-slate-950">{group.buyerName}</p>
                      <p className="text-xs font-semibold text-emerald-800">{group.rfqNumber ? "RFQ " + group.rfqNumber : "B2B delivery"} · {group.orders.length} product portion(s)</p>
                      <p className="text-xs text-slate-600">Delivery address: {group.deliveryAddress}</p>
                      <p className="text-xs text-slate-600">Delivery: {group.deliveryDate ? new Date(group.deliveryDate).toLocaleDateString("en-IN") : "Date not recorded"} {group.deliveryTimeSlot ? "· " + group.deliveryTimeSlot : ""}</p>
                      {group.destinationWarehouseName && <p className="text-xs text-slate-600">Dispatch warehouse: {group.destinationWarehouseName}</p>}
                    </div>
                    <div className="flex shrink-0 flex-wrap items-center gap-2">
                      <Badge variant={group.allDelivered ? "success" : group.pendingStart.length ? "secondary" : "outline"}>
                        {group.allDelivered
                          ? "Delivered"
                          : group.pendingStart.length && group.inProgress.length
                            ? group.inProgress.length + " in delivery · " + group.pendingStart.length + " ready"
                            : group.pendingStart.length
                              ? group.pendingStart.length + " ready to start"
                              : group.inProgress.length
                                ? "In delivery"
                                : "Delivery updated"}
                      </Badge>
                      {group.pendingStart.length>0 && <Button disabled={b2bGroupStartBusy===group.key} onClick={()=>startB2BDeliveryGroup(group)}><Truck className="mr-2 h-4 w-4"/>{b2bGroupStartBusy===group.key ? "Starting delivery..." : "Start Delivery"}</Button>}
                      <Button type="button" variant="outline" onClick={()=>void b2bDeliveriesQ.refetch()}><RefreshCw className="mr-2 h-4 w-4"/>Refresh</Button>
                    </div>
                  </div>
                  <div className="divide-y divide-slate-100 px-4">
                    {group.orders.map((order:any) => (
                      <div key={order.id} className="py-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="min-w-0">
                            <p className="text-sm font-bold text-slate-900">{order.orderNumber || order.id}</p>
                            <p className="text-sm text-slate-700">{order.productName || "B2B order"} · {order.quantityKg ?? "—"} kg</p>
                          </div>
                          <div className="flex flex-wrap items-center gap-2">
                            <Badge variant={order.status==="delivered" ? "success" : "outline"}>{String(order.status || "in_transit").replace(/_/g," ")}</Badge>
                            {order.status==="in_transit" && order.goodsReceipt?.status==="accepted" && <Badge variant="success">Buyer accepted</Badge>}
                            {order.status==="in_transit" && order.goodsReceipt?.status!=="accepted" && <Badge variant="warning">Waiting for buyer confirmation</Badge>}
                          </div>
                        </div>

                        {order.status === "in_transit" && order.goodsReceipt?.status === "dispute_open" && (
                          <p className="mt-3 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">The business reported a quantity or quality issue for this product portion. Delivery completion is blocked until the issue is resolved.</p>
                        )}
                      </div>
                    ))}
                  </div>
                  {group.handoverPendingOrders.length>0 && (
                    <section className="space-y-3 border-t border-emerald-200 bg-emerald-50/40 p-4">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <p className="text-sm font-bold text-emerald-950">Consolidated business handover</p>
                          <p className="text-xs text-emerald-800">One recipient confirmation applies to all product portions in this delivery group.</p>
                        </div>
                        <Badge variant={group.canCompleteGroupHandover ? "success" : "warning"}>
                          {group.handoverReadyOrders.length} of {group.handoverPendingOrders.length} products accepted
                        </Badge>
                      </div>
                      {group.handoverWaitingOrders.length>0 ? (
                        <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs leading-5 text-amber-900">
                          Waiting for the business buyer to accept all remaining products before one common handover can be confirmed:
                          <ul className="mt-1 list-disc pl-5">
                            {group.handoverWaitingOrders.map((order:any)=>(
                              <li key={order.id}>{order.orderNumber} · {order.productName || "Product"} — {order.status==="in_transit" ? String(order.goodsReceipt?.status||"goods receipt pending").replace(/_/g," ") : String(order.status||"not in transit").replace(/_/g," ")}</li>
                            ))}
                          </ul>
                        </div>
                      ) : (
                        <>
                          <div className="rounded-lg border border-emerald-100 bg-white p-3">
                            <p className="mb-2 text-xs font-semibold text-slate-700">Products included in this handover</p>
                            <div className="flex flex-wrap gap-2">
                              {group.handoverReadyOrders.map((order:any)=>(
                                <span key={order.id} className="rounded-md bg-emerald-50 px-2.5 py-1.5 text-xs font-medium text-emerald-900">
                                  {order.orderNumber} · {order.productName || "Product"} · {order.quantityKg ?? "—"} kg
                                </span>
                              ))}
                            </div>
                          </div>
                          <div className="grid gap-3 rounded-lg border border-emerald-100 bg-white p-3 md:grid-cols-2">
                            <div className="min-w-0">
                              <label className="mb-1 block text-sm font-semibold text-slate-900">Recipient name <span className="text-red-600">*</span></label>
                              <Input required value={b2bGroupRecipientName[group.key] || ""} onChange={e=>setB2bGroupRecipientName(old=>({...old,[group.key]:e.target.value}))} placeholder="Enter the person receiving the complete order"/>
                              <p className="mt-1 text-xs text-slate-500">Use one recipient for all products in this consolidated delivery.</p>
                            </div>
                            <div className="min-w-0 space-y-2">
                              <p className="text-sm font-semibold text-slate-900">Overall goods condition</p>
                              <div className="grid gap-2 sm:grid-cols-2">
                                <Button className="h-auto min-h-10 whitespace-normal px-3 py-2" type="button" size="sm" variant={(b2bGroupGoodsCondition[group.key] || "good")==="good"?"default":"outline"} onClick={()=>setB2bGroupGoodsCondition(old=>({...old,[group.key]:"good"}))}>All products received in good condition</Button>
                                <Button className="h-auto min-h-10 whitespace-normal px-3 py-2" type="button" size="sm" variant={b2bGroupGoodsCondition[group.key]==="issue_reported"?"destructive":"outline"} onClick={()=>setB2bGroupGoodsCondition(old=>({...old,[group.key]:"issue_reported"}))}>Issue / damage reported</Button>
                              </div>
                              {b2bGroupGoodsCondition[group.key]==="issue_reported" && <p className="text-xs text-amber-800">Handover completion is blocked. Resolve the affected goods issue with the warehouse first.</p>}
                            </div>
                            <label className="flex cursor-pointer items-start gap-2 text-sm text-slate-700 md:col-span-2">
                              <input type="checkbox" className="mt-0.5 h-4 w-4 accent-emerald-700" checked={Boolean(b2bGroupHandoverConfirmed[group.key])} onChange={e=>setB2bGroupHandoverConfirmed(old=>({...old,[group.key]:e.target.checked}))}/>
                              <span>I confirm that all products in this consolidated order were handed over to {b2bGroupRecipientName[group.key]?.trim() || "the named recipient"}.</span>
                            </label>
                            {group.handoverDue>0.009 && <p className="rounded-md border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900 md:col-span-2">Outstanding payment: ₹{group.handoverDue.toFixed(2)}. Collect COD cash using the consolidated payment section below, or settle the online balance before confirming handover.</p>}
                            <div className="md:col-span-2">
                              <Button className="w-full sm:w-auto" disabled={!!b2bGroupHandoverBusy || !String(b2bGroupRecipientName[group.key]||"").trim() || !b2bGroupHandoverConfirmed[group.key] || b2bGroupGoodsCondition[group.key]==="issue_reported" || group.handoverDue>0.009} onClick={()=>completeB2BDeliveryGroupHandover(group)}>
                                <CheckCircle2 className="mr-2 h-4 w-4"/>{b2bGroupHandoverBusy===group.key?"Confirming consolidated handover…":"Confirm Handover & Complete Delivery"}
                              </Button>
                            </div>
                          </div>
                        </>
                      )}
                    </section>
                  )}
                  <div className="space-y-3 border-t border-blue-100 bg-blue-50/50 p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <p className="text-sm font-bold text-slate-950">Consolidated payment summary</p>
                        <p className="text-xs text-slate-600">Payment is tracked against each original B2B order, even though this is one delivery.</p>
                      </div>
                      <Badge variant={group.codDue > 0.009 ? "warning" : group.onlineBalanceDue > 0.009 ? "secondary" : "success"}>
                        {group.codDue > 0.009 ? "COD cash required" : group.onlineBalanceDue > 0.009 ? "Online balance due" : "No payment due"}
                      </Badge>
                    </div>
                    <div className="overflow-x-auto rounded-lg border border-blue-100 bg-white">
                      <table className="w-full min-w-[560px] text-left text-xs">
                        <thead className="bg-slate-50 text-[10px] uppercase tracking-wide text-slate-500">
                          <tr><th className="px-3 py-2">Order / Product</th><th className="px-3 py-2">Payment mode</th><th className="px-3 py-2">Order total</th><th className="px-3 py-2">Paid online</th><th className="px-3 py-2">Balance</th></tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {group.paymentLines.map((line:any)=>(
                            <tr key={line.order.id}>
                              <td className="px-3 py-2"><p className="font-semibold text-slate-900">{line.order.orderNumber || line.order.id}</p><p className="text-slate-500">{line.order.productName || "B2B order"} · {line.order.quantityKg ?? "—"} kg</p></td>
                              <td className="px-3 py-2 font-medium text-slate-700">{line.modeLabel}</td>
                              <td className="px-3 py-2 font-semibold text-slate-800">₹{line.total.toFixed(2)}</td>
                              <td className="px-3 py-2 text-emerald-700">₹{line.onlinePaid.toFixed(2)}</td>
                              <td className="px-3 py-2 font-bold">{line.due > 0.009 ? "₹"+line.due.toFixed(2) : "₹0.00"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    <div className="grid gap-2 sm:grid-cols-3">
                      <div className="rounded-lg border border-slate-200 bg-white p-3"><p className="text-[11px] text-slate-500">Total order value</p><p className="mt-1 text-lg font-bold text-slate-900">₹{group.totalOrderValue.toFixed(2)}</p></div>
                      <div className="rounded-lg border border-slate-200 bg-white p-3"><p className="text-[11px] text-slate-500">Online / advance paid</p><p className="mt-1 text-lg font-bold text-emerald-700">₹{group.totalOnlinePaid.toFixed(2)}</p></div>
                      <div className="rounded-lg border border-amber-200 bg-amber-50 p-3"><p className="text-[11px] text-amber-800">{group.codDue > 0.009 ? "Total COD cash to collect" : "COD cash to collect"}</p><p className="mt-1 text-lg font-extrabold text-amber-900">₹{group.codDue.toFixed(2)}</p></div>
                    </div>
                    {group.cashCollectedTotal > 0 && <p className="rounded-md border border-emerald-200 bg-emerald-50 p-2 text-xs font-medium text-emerald-800">Cash already recorded across these orders: ₹{group.cashCollectedTotal.toFixed(2)}. Hand the collected cash to the warehouse for settlement.</p>}
                    {group.onlineBalanceDue > 0.009 && <p className="rounded-md border border-blue-200 bg-white p-3 text-xs leading-5 text-blue-900">Online / prepaid balance still due: ₹{group.onlineBalanceDue.toFixed(2)}. The business buyer must pay this online. Do not collect it in cash.</p>}
                    {group.codDue > 0.009 && (
                      <div className="space-y-2 rounded-lg border border-amber-200 bg-amber-50 p-3">
                        {group.codReceiptsAccepted ? (
                          <>
                            <p className="text-sm font-semibold text-amber-950">Collect ₹{group.codDue.toFixed(2)} COD cash from the business buyer.</p>
                            <label className="block text-xs font-semibold text-slate-700">Cash actually received (₹)</label>
                            <Input type="number" min="0.01" max={group.codDue} step="0.01" value={b2bCashAmount[group.key] ?? group.codDue.toFixed(2)} onChange={e=>setB2bCashAmount(old=>({...old,[group.key]:e.target.value}))}/>
                            <label className="block text-xs font-semibold text-slate-700">Cash receipt reference (optional)</label>
                            <Input value={b2bCashReference[group.key] || ""} onChange={e=>setB2bCashReference(old=>({...old,[group.key]:e.target.value}))} placeholder="One receipt reference for this consolidated COD collection"/>
                            <Button className="w-full sm:w-auto" disabled={b2bCashBusy===group.key} onClick={()=>collectB2BGroupCash(group)}>
                              <CheckCircle2 className="mr-2 h-4 w-4"/>{b2bCashBusy===group.key ? "Recording cash..." : "Confirm Cash Collected"}
                            </Button>
                            <p className="text-xs text-slate-600">Click only after physically receiving the cash. The amount is allocated to the original COD orders and recorded separately in each order's payment history. Partial collection leaves the remaining balance due.</p>
                          </>
                        ) : (
                          <p className="text-xs leading-5 text-amber-950">COD amount to collect: ₹{group.codDue.toFixed(2)}. First ask the business buyer to inspect and accept each COD product portion in Business → Orders. Cash confirmation becomes available when all COD receipts are accepted.</p>
                        )}
                      </div>
                    )}
                    {group.codDue <= 0.009 && group.onlineBalanceDue <= 0.009 && <p className="rounded-md border border-emerald-200 bg-emerald-50 p-3 text-xs font-semibold text-emerald-800">All payment balances are settled. Do not collect additional money.</p>}
                  </div>
                </div>
              ))}
            </CardContent>
          </Card>
        </section>
      )}

      {routeView === "transfers" && (
        <>
      {warehouseTransfers.length === 0 && (
        <Card>
          <CardContent className="p-8 text-center">
            <Truck className="mx-auto h-10 w-10 text-slate-400" />
            <h3 className="mt-3 font-semibold text-slate-900">No transfers for {datePeriod}</h3>
            <p className="mt-1 text-sm text-muted-foreground">Transfers assigned to your delivery-partner account appear here. Check Today/Yesterday or confirm that the warehouse assigned the transfer to your account.</p>
            <Button className="mt-4" variant="outline" onClick={() => void warehouseTransfersQ.refetch()}>Refresh warehouse transfers</Button>
          </CardContent>
        </Card>
      )}

      {warehouseTransfers.length > 0 && (
        <section className="space-y-4">
          <div className="flex flex-wrap items-end justify-between gap-3"><div><h2 className="flex items-center gap-2 text-xl font-bold"><Truck className="h-6 w-6 text-emerald-700"/>Warehouse Transfer Routes</h2><p className="text-sm text-slate-600">Collect at the source warehouse, then visit the assigned destination warehouses.</p></div><div className="flex gap-2"><Badge className={partnerLiveLocation?"bg-emerald-100 text-emerald-800":"bg-slate-100 text-slate-600"}>{partnerLiveLocation?"Live GPS active":partnerApproximateLocation?"Approximate GPS":"GPS unavailable"}</Badge><Button variant="outline" size="sm" onClick={()=>void warehouseTransfersQ.refetch()}><RefreshCw className="mr-2 h-4 w-4"/>Refresh</Button></div></div>
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1.6fr)_minmax(320px,0.8fr)]">
            <Card className="flex h-full min-h-0 flex-col overflow-hidden"><CardHeader className="shrink-0 border-b bg-slate-50 py-3"><div className="flex items-center justify-between gap-3"><div><CardTitle className="text-base">Live 4-wheeler driving route</CardTitle><p className="mt-1 text-xs text-slate-500">{activeLegInTransit
                ? "Timeline: current device location → active destination warehouse"
                : sourceCollectionPending
                  ? "Timeline: current device location → source warehouse"
                  : activeOperationCollected.length > 0
                    ? "Timeline: source warehouse → next destination warehouse"
                    : activeOperationStop?.arrived?.length > 0
                      ? "Timeline: arrived at destination · waiting for warehouse receipt"
                      : "Timeline: source warehouse → ordered destination warehouses"}</p></div>{selectedWarehouseRouteOpenUrl && <a href={selectedWarehouseRouteOpenUrl} target="_blank" rel="noreferrer" className="shrink-0 text-xs font-semibold text-emerald-700 hover:underline">Open in Maps</a>}</div></CardHeader><CardContent className="flex min-h-0 flex-1 flex-col p-0"><div className="relative min-h-[420px] flex-1">
              <InteractiveMap
                center={partnerLiveLocation
                  ? { lat: partnerLiveLocation.lat, lng: partnerLiveLocation.lng }
                  : partnerApproximateLocation
                    ? { lat: partnerApproximateLocation.lat, lng: partnerApproximateLocation.lng }
                    : selectedWarehouseRouteDisplayPoints[0] || {lat:11.0,lng:78.0}}
                zoom={7}
                markers={warehouseMapMarkersWithPartner}
                route={selectedWarehouseRouteDisplayPoints}
                height="100%"
                className="h-full min-h-[420px] w-full"
                drawRoute={selectedWarehouseRouteDisplayPoints.length > 1}
              />
              <div className="pointer-events-none absolute left-3 top-3 flex max-w-[min(95%,420px)] flex-wrap gap-2"><span className="rounded-full bg-white/95 px-3 py-1.5 text-xs font-bold text-emerald-800 shadow">{activeLegInTransit && previousCompletedStop ? "FROM · " + getWarehouseDisplayName(previousCompletedStop.stop,"destination") : "S · SOURCE · " + (selectedSourceWarehouse ? getWarehouseDisplayName(selectedSourceWarehouse,"source") : "Warehouse")}</span>{(activeLegInTransit && activeOperationStop ? [activeOperationStop.stop] : mapOrderedDestinationStops).map((stop:any,index:number)=><span key={String(stop.destinationWarehouseId||stop.id)} className="rounded-full bg-white/95 px-3 py-1.5 text-xs font-bold text-red-700 shadow">{activeLegInTransit ? "TO · " : (index+1)+" · "}{getWarehouseDisplayName(stop,"destination")}</span>)}{displayedPartnerLocation&&<span className="rounded-full bg-white/95 px-3 py-1.5 text-xs font-semibold text-blue-700 shadow">P · LIVE PARTNER GPS</span>}{!displayedPartnerLocation&&partnerApproximateLocation&&<span className="rounded-full bg-white/95 px-3 py-1.5 text-xs font-semibold text-amber-700 shadow">YOU ~ · APPROXIMATE LOCATION</span>}</div>
            </div></CardContent></Card>
            <Card className="flex h-full min-h-[520px] flex-col overflow-hidden border-emerald-200 shadow-sm">
            <CardHeader className="border-b bg-gradient-to-r from-emerald-50 to-white py-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <CardTitle className="flex items-center gap-2 text-lg"><Warehouse className="h-5 w-5 text-emerald-700"/>Operation Panel</CardTitle>
                {selectedWarehouseRoute && <Badge className={operationInTransitCount>0?"bg-blue-100 text-blue-800":operationAssignedCount>0?"bg-amber-100 text-amber-800":operationArrivedCount>0?"bg-emerald-100 text-emerald-800":"bg-slate-100 text-slate-700"}>{operationInTransitCount>0?"In Transit":operationAssignedCount>0?"Partner Assigned":operationArrivedCount===operationWarehouseTransfers.length&&operationWarehouseTransfers.length?"Arrival Recorded":"Awaiting Transfer"}</Badge>}
              </div>
              <p className="text-xs text-slate-600">Sequential transfer control: complete one destination stop before starting the next leg.</p>
              {selectedWarehouseMarker && <p className="mt-2 rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-xs font-semibold text-blue-900">Selected on map: {selectedWarehouseMarker.title} · {selectedWarehouseMarker.roles?.includes("source") ? "Source warehouse" : "Destination warehouse"} · The action button applies only to the current destination stop.</p>}
            </CardHeader>
            <CardContent className="space-y-3 p-4">
              {selectedSourceWarehouse ? <>
                <div className="grid grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] items-center gap-2">
                  <div className="min-w-0 rounded-xl border border-emerald-200 bg-emerald-50 p-3">
                    <Warehouse className="mb-1 h-5 w-5 text-emerald-700"/>
                    <p className="text-[10px] font-bold uppercase tracking-wide text-emerald-800">Source · Collect</p>
                    <p className="break-words text-sm font-bold text-slate-900">{getWarehouseDisplayName(selectedSourceWarehouse,"source")}</p>
                  </div>
                  <span className="text-xl font-bold text-slate-400">→</span>
                  <div className="min-w-0 rounded-xl border border-red-200 bg-red-50 p-3">
                    <Warehouse className="mb-1 h-5 w-5 text-red-600"/>
                    <p className="text-[10px] font-bold uppercase tracking-wide text-red-700">Destination</p>
                    <p className="break-words text-sm font-bold text-slate-900">{operationDestinationStops.length===1?getWarehouseDisplayName(operationDestinationStops[0],"destination"):operationDestinationStops.length+" destination warehouses"}</p>
                  </div>
                </div>
                <div className="rounded-lg border bg-slate-50 px-3 py-2">
                  <p className="text-[10px] font-bold uppercase tracking-wide text-slate-500">Route summary</p>
                  <p className="mt-1 text-sm font-semibold text-slate-800"><span className="text-emerald-700">S · SOURCE:</span> {getWarehouseDisplayName(selectedSourceWarehouse,"source")} {mapOrderedDestinationStops.map((stop:any,index:number)=><span key={String(stop.destinationWarehouseId||stop.id)}> <span className="text-emerald-700">→</span> <span className="font-bold text-red-700">{index+1} · DESTINATION:</span> {getWarehouseDisplayName(stop,"destination")}</span>)}</p>
                </div>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
                  {[
                    {label:"Total Orders",value:operationWarehouseTransfers.length,tone:"border-slate-200 bg-white",valueTone:"text-slate-900"},
                    {label:"Assigned",value:operationAssignedCount,tone:"border-amber-200 bg-amber-50",valueTone:"text-amber-700"},
                    {label:"Collected",value:operationCollectedCount,tone:"border-slate-200 bg-slate-50",valueTone:"text-slate-700"},
                    {label:"In Transit",value:operationInTransitCount,tone:"border-blue-200 bg-blue-50",valueTone:"text-blue-700"},
                    {label:"Arrived · Receipt Pending",value:operationReceiptPendingCount,tone:"border-amber-200 bg-amber-50",valueTone:"text-amber-700"},
                    {label:"Total Quantity",value:operationWarehouseTransfers.reduce((n:number,x:any)=>n+Number(x.quantity??x.quantityKg??0),0).toLocaleString("en-IN"),tone:"border-slate-200 bg-white",valueTone:"text-slate-900"}
                  ].map((metric:any)=><div key={metric.label} className={ "rounded-xl border p-3 "+metric.tone }><p className="text-[11px] text-slate-500">{metric.label}</p><p className={"mt-1 text-2xl font-extrabold "+metric.valueTone}>{metric.value}</p>{metric.label==="Total Quantity"&&<p className="text-[10px] text-slate-500">Units / quantity</p>}</div>)}
                </div>
                <div className="space-y-2 rounded-xl border p-3">
                  <div className="flex items-start gap-2 text-sm"><MapPin className="mt-0.5 h-4 w-4 shrink-0 text-slate-500"/><span className="text-slate-600">Partner location</span><strong className="ml-auto max-w-[65%] text-right">{displayedPartnerLocation?"Live GPS ±"+Math.round(displayedPartnerLocation.accuracy)+" m · "+displayedPartnerLocation.lat.toFixed(5)+", "+displayedPartnerLocation.lng.toFixed(5):partnerApproximateLocation?"Approximate ±"+Math.round(partnerApproximateLocation.accuracy)+" m · "+partnerApproximateLocation.lat.toFixed(5)+", "+partnerApproximateLocation.lng.toFixed(5):partnerLocationStatus}</strong></div>
                  <div className="flex items-center gap-2 text-sm"><Truck className="h-4 w-4 text-slate-500"/><span className="text-slate-600">Current status</span><strong className="ml-auto text-right">{operationRouteComplete?(operationReceiptPendingCount>0?"Transport complete · "+operationReceiptPendingCount+" receipt(s) pending":"All destination receipts confirmed"):activeOperationInTransit.length?"In Transit · "+(activeOperationStop?.stop?.destinationWarehouseName||"Current destination"):activeOperationCollected.length?"Source collected · Ready to depart":activeOperationAssigned.length?"Awaiting source collection":operationArrivedCount?"Arrival recorded":"Awaiting transfer"}</strong></div>
                  <div className="flex items-center gap-2 text-sm"><MapPin className="h-4 w-4 text-slate-500"/><span className="text-slate-600">Car route distance</span><strong className="ml-auto text-right">{warehouseRouteMetrics.routeKey===selectedWarehouseRoute?.key&&warehouseRouteMetrics.distanceKm!=null?warehouseRouteMetrics.distanceKm.toFixed(1)+" km"+(warehouseRouteMetrics.source==="straight_line"?" (approx.)":warehouseRouteMetrics.source==="driving"?" (car route)":""):"Calculating route…"}</strong></div>
                  <div className="flex items-center gap-2 text-sm"><Clock className="h-4 w-4 text-slate-500"/><span className="text-slate-600">4-wheeler driving ETA</span><strong className="ml-auto text-right">{warehouseRouteMetrics.routeKey===selectedWarehouseRoute?.key?formatTravelMinutes(warehouseRouteMetrics.durationMinutes):"Calculating…"}</strong></div>
                </div>
                <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3">
                  <div className="flex items-center justify-between gap-2">
                    <p className="flex items-center gap-2 text-sm font-bold text-emerald-900"><Warehouse className="h-4 w-4"/>Source Warehouse · Pickup</p>
                    <Badge className={sourceCollectionPending?"bg-amber-100 text-amber-800":"bg-emerald-700"}>{sourceCollectionPending?"Collection Pending":"✓ Collection Complete"}</Badge>
                  </div>
                  <p className="mt-1 text-sm font-semibold">{selectedSourceWarehouse?getWarehouseDisplayName(selectedSourceWarehouse,"source"):"Source warehouse not identified"}</p>
                  <p className="mt-1 text-xs text-slate-600">{sourceCollectionOrders.length} order(s) still awaiting collection · {operationCollectedCount} collected · {operationInTransitCount} in transit</p>
                  <p className="mt-1 text-xs text-slate-600">{liveDistanceToSourceKm!==null?"Your verified GPS is "+liveDistanceToSourceKm.toFixed(1)+" km from the source.":approximateDistanceToSourceKm!==null?"Your approximate device location is "+approximateDistanceToSourceKm.toFixed(1)+" km from the source (±"+Math.round(partnerApproximateLocation!.accuracy)+" m accuracy).":"Waiting for automatic device location. Your route will update when the device position is available."}</p>
                </div>
                <div className="space-y-2">
                  <div className="flex items-center justify-between"><p className="flex items-center gap-2 text-sm font-bold"><MapPin className="h-4 w-4 text-red-600"/>Destination Stops</p><Badge variant="outline">{operationDestinationStops.length} stops</Badge></div>
                  {operationStopRows.length?operationStopRows.map((entry:any,i:number)=>{
                    const {stop,transfers:rows,assigned,inTransit,arrived,complete}=entry;
                    const qty=rows.reduce((n:number,x:any)=>n+Number(x.quantity??x.quantityKg??0),0);
                    const latestArrival=rows.map((x:any)=>x.transferPartnerArrivedAtDestination||x.arrivedAtDestination||x.transferArrivedAtDestination).filter(Boolean).sort((a:any,b:any)=>new Date(b).getTime()-new Date(a).getTime())[0];
                    const active=activeOperationStop?.stopId===entry.stopId;
                    return <div key={entry.stopId} className={"flex items-center gap-2 rounded-lg border p-2.5 "+(active?"border-blue-300 bg-blue-50":"bg-white")}>
                      <span className={"flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-xs font-bold text-white "+(complete?"bg-emerald-600":"bg-red-600")}>{complete?"✓":i+1}</span>
                      <div className="min-w-0 flex-1"><p className="truncate text-sm font-semibold">{getWarehouseDisplayName(stop,"destination")} {active?"· Current stop":""}</p><p className="text-[11px] text-slate-500">{rows.length} orders · Qty {qty}{(stop.routeLegDistanceKm??stop.distanceKm)!=null?" · "+Number(stop.routeLegDistanceKm??stop.distanceKm).toFixed(1)+" km from previous stop":""}</p>{latestArrival&&<p className="mt-1 text-[10px] text-emerald-700">Arrived: {new Date(latestArrival).toLocaleString()}</p>}</div>
                      <Badge variant="outline" className="shrink-0">{complete?(entry.receiptPending.length?entry.receiptPending.length+" receipt pending":"Receipt Confirmed"):arrived.length>0?"Partially Arrived · "+arrived.length+"/"+rows.length:inTransit.length?"In Transit · "+inTransit.length:entry.collected.length?"Collected · "+entry.collected.length+"/"+rows.length:assigned.length?"Partner Assigned · "+assigned.length:"Review"}</Badge>
                    </div>;
                  }):<p className="rounded-lg border border-dashed p-3 text-xs text-slate-500">No destination warehouses are attached to this route.</p>}
                </div>
                <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3">
                  <p className="flex items-center gap-2 text-sm font-bold text-emerald-900"><Navigation className="h-4 w-4"/>Next Operation</p>
                  <p className="mt-1 text-xs leading-5 text-emerald-900">{operationRouteComplete?"All destination warehouse receipts are confirmed.":activeOperationInTransit.length?"Continue to "+(activeOperationStop?.stop?.destinationWarehouseName||"the current destination")+" and record physical arrival. Destination warehouse receipt is a separate action.":activeOperationCollected.length?"Source collection is confirmed for "+activeOperationCollected.length+" order(s). Start the transfer to "+(activeOperationStop?.stop?.destinationWarehouseName||"the next unfinished destination")+".":sourceCollectionPending?"Travel to "+(selectedWarehouseRoute?.sourceWarehouseName|| (selectedSourceWarehouse?getWarehouseDisplayName(selectedSourceWarehouse,"source"):"the source warehouse"))+". After collecting the assigned orders, confirm source collection below.":operationReceiptPendingCount>0?"Arrived at destination. Waiting for the destination warehouse to confirm receipt. The order remains visible until receipt is confirmed.":"Waiting for the next eligible transfer operation."}</p>
                </div>
                <div className="space-y-2 border-t pt-3">
                  {activeOperationInTransit.length>0 ? (
                    <div className="space-y-2">
                      <Button
                        type="button"
                        variant="outline"
                        className="w-full border-blue-300 bg-white py-5 text-base font-bold text-blue-800 hover:bg-blue-50"
                        onClick={() => {
                          const originStop = previousCompletedStop?.stop || selectedSourceWarehouse;
                          const originKind = previousCompletedStop ? "destination" : "source";
                          const originPoint = getMapPointForWarehouse(originStop, originKind);
                          const destinationPoint = getMapPointForWarehouse(activeOperationStop?.stop, "destination");
                          const originAddress = getWarehouseAddressText(
                            previousCompletedStop
                              ? originStop?.destinationWarehouseAddress || originStop?.destinationWarehouse?.address
                              : originStop?.sourceWarehouseAddress || originStop?.sourceWarehouse?.address || originStop?.warehouseAddress
                          );
                          const destinationAddress = getWarehouseAddressText(
                            activeOperationStop?.stop?.destinationWarehouseAddress ||
                            activeOperationStop?.stop?.destinationWarehouse?.address
                          );
                          const origin = originPoint
                            ? originPoint.lat + "," + originPoint.lng
                            : originAddress || getWarehouseDisplayName(originStop, originKind);
                          const destination = destinationPoint
                            ? destinationPoint.lat + "," + destinationPoint.lng
                            : destinationAddress || getWarehouseDisplayName(activeOperationStop?.stop, "destination");
                          const url = "https://www.google.com/maps/dir/?api=1&origin=" +
                            encodeURIComponent(origin) + "&destination=" +
                            encodeURIComponent(destination) + "&travelmode=driving";
                          window.open(url, "_blank", "noopener,noreferrer");
                        }}
                      >
                        <Navigation className="mr-2 h-5 w-5"/>
                        Navigate to {getWarehouseDisplayName(activeOperationStop?.stop, "destination")}
                      </Button>
                      <Button variant="outline" className="w-full border-emerald-300 py-5 text-base font-bold text-emerald-800 hover:bg-emerald-50" disabled={!!warehouseBulkBusy} onClick={()=>void actOnWarehouseGroup(activeOperationTransfers,"arrived_at_destination",selectedWarehouseRoute!.key)}><MapPin className="mr-2 h-5 w-5"/>{warehouseBulkBusy.endsWith(":arrived_at_destination")?"Recording arrival…":`Mark Arrived at Stop ${operationStopRows.findIndex((x:any)=>x.stopId===activeOperationStop?.stopId)+1} · ${getWarehouseDisplayName(activeOperationStop?.stop,"destination")} · ${activeOperationInTransit.length} orders`}</Button>
                    </div>
                  ) : sourceCollectionPending ? (
                    <div className="space-y-2">
                      <Button
                        type="button"
                        variant="outline"
                        className="w-full border-emerald-300 bg-white py-5 text-base font-bold text-emerald-800 hover:bg-emerald-50"
                        onClick={() => {
                          const point = getMapPointForWarehouse(selectedSourceWarehouse, "source");
                          const url = point
                            ? "https://www.google.com/maps/dir/?api=1&destination=" + encodeURIComponent(point.lat + "," + point.lng) + "&travelmode=driving"
                            : "https://www.google.com/maps/search/?api=1&query=" + encodeURIComponent(getWarehouseDisplayName(selectedSourceWarehouse, "source"));
                          window.open(url, "_blank", "noopener,noreferrer");
                        }}
                      >
                        <Navigation className="mr-2 h-5 w-5"/>
                        Navigate to Source Warehouse · {sourceCollectionOrders.length} orders
                      </Button>
                      <Button
                        className="w-full bg-emerald-700 py-5 text-base font-bold hover:bg-emerald-800"
                        disabled={!!warehouseBulkBusy || sourceCollectionOrders.length === 0}
                        onClick={() => void actOnWarehouseGroup(sourceCollectionOrders,"collected_at_source",selectedWarehouseRoute!.key)}
                      >
                        <CheckCircle2 className="mr-2 h-5 w-5"/>
                        {warehouseBulkBusy.endsWith(":collected_at_source")
                          ? "Confirming collection…"
                          : `Confirm Source Collection · ${sourceCollectionOrders.length} orders`}
                      </Button>
                    </div>
                  ) : activeOperationCollected.length>0 ? (
                    <Button className="w-full bg-emerald-700 py-5 text-base font-bold hover:bg-emerald-800" disabled={!!warehouseBulkBusy} onClick={()=>void actOnWarehouseGroup(activeOperationCollected,"started",selectedWarehouseRoute!.key)}><Navigation className="mr-2 h-5 w-5"/>{warehouseBulkBusy.endsWith(":started")?"Starting transfer…":`Start Transfer to Stop ${operationStopRows.findIndex((x:any)=>x.stopId===activeOperationStop?.stopId)+1} · ${getWarehouseDisplayName(activeOperationStop?.stop,"destination")} · ${activeOperationCollected.length} orders`}</Button>
                  ) : null}
                  {operationRouteComplete&&operationReceiptPendingCount>0&&<div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-3 text-sm font-semibold text-amber-900">Physical transport to all {operationStopRows.length} destination warehouses is complete. {operationReceiptPendingCount} order(s) are still awaiting destination warehouse receipt. Keep this route visible until those receipts are confirmed.</div>}{operationRouteComplete&&operationReceiptPendingCount===0&&<div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-3 text-sm font-semibold text-emerald-900">All {operationStopRows.length} destination warehouses have confirmed receipt. The warehouse transfer route is fully completed.</div>}
                </div>
              </>:<p className="py-6 text-center text-sm text-slate-500">Select a source warehouse marker or route to view its details.</p>}
            </CardContent>
          </Card>
          </div>
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1.45fr)_minmax(320px,0.9fr)]">
            <Card className="flex h-full min-h-0 flex-col overflow-hidden"><CardHeader className="shrink-0 border-b py-3"><CardTitle className="text-base">Route & Orders</CardTitle><p className="text-xs text-slate-500">Source collection followed by numbered destination stops.</p></CardHeader><CardContent className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3">
              {selectedWarehouseRoute?<><div className="rounded-lg border border-emerald-200 bg-emerald-50 p-3"><Badge className="bg-emerald-700">S · SOURCE WAREHOUSE · START</Badge><p className="font-bold">{selectedSourceWarehouse?getWarehouseDisplayName(selectedSourceWarehouse,"source"):"Source warehouse"}</p><p className="text-xs text-slate-600">{operationAssignedCount>0?operationAssignedCount+" order(s) awaiting source collection":operationCollectedCount>0?operationCollectedCount+" order(s) collected at source":"Source collection recorded for the active transfer orders"}</p>{sourceCollectionPending&&<p className="mt-1 text-xs font-semibold text-amber-800">{liveDistanceToSourceKm!==null?"Partner is "+liveDistanceToSourceKm.toFixed(1)+" km from this source.":"Live GPS is required to confirm collection."}</p>}</div>
                <div className="space-y-3">
                  {workflowOrderedDestinationStops.map((stop:any,i:number)=>{
                    const stopKey=String(stop.destinationWarehouseId||stop.destinationWarehouseName||stop.id);
                    const rows=selectedWarehouseTransfers.filter((x:any)=>String(x.destinationWarehouseId||x.destinationWarehouseName||x.id)===stopKey);
                    const assigned=rows.filter((x:any)=>["assigned","accepted","partner_assigned","destination_warehouse_transfer_assigned","destination_warehouse_partner_assigned"].includes(String(x.status||"").toLowerCase())).length;
                    const collected=rows.filter((x:any)=>["collected_at_source","source_collection_confirmed"].includes(String(x.status||"").toLowerCase())).length;
                    const moving=rows.filter((x:any)=>["in_transit","started","destination_warehouse_in_transit","destination_warehouse_transfer_in_transit"].includes(String(x.status||"").toLowerCase())).length;
                    const arrived=rows.filter((x:any)=>["arrived_at_destination","completed","received_at_destination"].includes(String(x.status||"").toLowerCase())).length;
                    const receiptPending=rows.filter((x:any)=>["arrived_at_destination","completed","received_at_destination"].includes(String(x.status||"").toLowerCase())&&x.destinationReceiptStatus!=="received").length;
                    const quantity=rows.reduce((n:number,x:any)=>n+Number(x.quantity??x.quantityKg??0),0);
                    return <section key={stopKey} className="overflow-hidden rounded-xl border border-rose-200 bg-white">
                      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-rose-100 bg-rose-50/70 px-3 py-2.5">
                        <div className="flex min-w-0 items-center gap-2"><Badge className="shrink-0 bg-rose-600 text-white">{i+1} · DESTINATION</Badge><div className="min-w-0"><p className="truncate text-sm font-semibold text-slate-900">{getWarehouseDisplayName(stop,"destination")}</p><p className="text-xs text-slate-500">{rows.length} {rows.length===1?"order":"orders"} · {quantity} units{(stop.routeLegDistanceKm??stop.distanceKm)!=null?" · "+Number(stop.routeLegDistanceKm??stop.distanceKm).toFixed(1)+" km from previous stop":""}</p></div></div>
                        <div className="flex flex-wrap gap-1.5"><Badge variant="outline">{assigned} assigned</Badge><Badge variant="outline">{collected} collected</Badge><Badge variant="outline">{moving} in transit</Badge><Badge variant="outline">{arrived} arrived</Badge>{arrived>0&&<Badge variant="outline">{receiptPending} receipt pending</Badge>}{arrived>0&&<Badge variant="outline">{arrived-receiptPending} received</Badge>}</div>
                      </div>
                      <div className="px-3 py-2.5">
                        {rows.length ? (
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <p className="text-xs text-slate-500">{rows.length} assigned order{rows.length===1?"":"s"} · {quantity} units total</p>
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              aria-expanded={Boolean(expandedWarehouseStopOrders[String(selectedWarehouseRoute.key)+"::"+stopKey])}
                              onClick={() => setExpandedWarehouseStopOrders((current) => ({
                                ...current,
                                [String(selectedWarehouseRoute.key)+"::"+stopKey]: !current[String(selectedWarehouseRoute.key)+"::"+stopKey],
                              }))}
                            >
                              {expandedWarehouseStopOrders[String(selectedWarehouseRoute.key)+"::"+stopKey] ? "Hide orders" : "View orders"}
                              <ChevronDown className={"ml-1 h-3.5 w-3.5 transition-transform "+(expandedWarehouseStopOrders[String(selectedWarehouseRoute.key)+"::"+stopKey]?"rotate-180":"")} />
                            </Button>
                          </div>
                        ) : <p className="py-2 text-center text-xs text-slate-500">No orders are currently assigned to this destination.</p>}
                        {rows.length>0 && expandedWarehouseStopOrders[String(selectedWarehouseRoute.key)+"::"+stopKey] && (
                          <div className="mt-2 divide-y overflow-hidden rounded-lg border border-slate-200 bg-slate-50">
                            {rows.map((order:any,orderIndex:number)=>(
                              <div key={order.id||order.orderId||order.orderNumber||orderIndex} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5">
                                <div className="min-w-0">
                                  <p className="truncate text-sm font-semibold text-slate-800">{order.orderNumber||order.orderId||"Order reference unavailable"}</p>
                                  <p className="text-xs text-slate-500">Quantity: {order.quantity??order.quantityKg??"—"}</p>
                                </div>
                                <Badge variant="outline">{["arrived_at_destination","completed","received_at_destination"].includes(String(order.status||"").toLowerCase())?(order.destinationReceiptStatus==="received"?"Received at Destination":"Arrived · Receipt Pending"):String(order.status||"assigned").replace(/_/g," ")}</Badge>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    </section>;
                  })}
                </div>
              </>:<p className="py-8 text-center text-sm text-slate-500">Select a source route.</p>}
            </CardContent></Card>
            <Card className="flex h-full min-h-0 flex-col overflow-hidden border-emerald-200"><CardHeader className="shrink-0 border-b bg-emerald-50/60 py-3"><div className="flex items-center justify-between gap-2"><CardTitle className="text-base">Route Review · Live Timeline</CardTitle><Badge className={partnerLiveLocation?"bg-emerald-100 text-emerald-800":"bg-slate-100 text-slate-600"}>{partnerLiveLocation?"Live":"GPS unavailable"}</Badge></div><p className="text-xs text-slate-600">Partner position and warehouse transfer progress.</p></CardHeader><CardContent className="min-h-0 flex-1 overflow-y-auto p-4">{selectedWarehouseRoute?<ol className="relative ml-2 space-y-4 border-l-2 border-emerald-200 pl-5">
              <li className="relative"><span className="absolute -left-[29px] top-1 h-4 w-4 rounded-full border-2 border-white bg-blue-600"/><p className="text-sm font-semibold">Your live location</p><p className="text-xs text-slate-500">{partnerLiveLocation?partnerLiveLocation.lat.toFixed(5)+", "+partnerLiveLocation.lng.toFixed(5)+" · ±"+Math.round(partnerLiveLocation.accuracy)+" m accuracy":"Allow device location access. A fresh GPS fix within 150 m accuracy is required for live tracking."}</p></li>
              <li className="relative"><span className="absolute -left-[29px] top-1 h-4 w-4 rounded-full border-2 border-white bg-emerald-700"/><p className="text-sm font-semibold">S · SOURCE WAREHOUSE · START — {selectedSourceWarehouse?getWarehouseDisplayName(selectedSourceWarehouse,"source"):"Source warehouse"}</p><p className="text-xs text-slate-500">{selectedWarehouseTransfers.length} transfer orders assigned to this source</p>{(()=>{const awaiting=selectedWarehouseTransfers.filter((x:any)=>x.status==="assigned").length;const progressed=selectedWarehouseTransfers.length-awaiting;const collectedAt=selectedWarehouseTransfers.map((x:any)=>x.sourceCollectedAt||x.sourceCollectionConfirmedAt||x.transferSourceCollectedAt).filter(Boolean).sort((a:any,b:any)=>new Date(a).getTime()-new Date(b).getTime())[0];const label=awaiting===selectedWarehouseTransfers.length?"Awaiting source collection":awaiting>0?`${progressed}/${selectedWarehouseTransfers.length} collected or beyond · ${awaiting} awaiting pickup`:"All orders collected at source";return <><Badge variant="outline">{label}</Badge>{collectedAt&&<p className="mt-1 text-[11px] text-slate-500">First collection: {new Date(collectedAt).toLocaleString()}</p>}</>;})()}</li>
              {mapOrderedDestinationStops.map((stop:any,i:number)=>{const rows=selectedWarehouseTransfers.filter((x:any)=>String(x.destinationWarehouseId||x.destinationWarehouseName||x.id)===String(stop.destinationWarehouseId||stop.destinationWarehouseName||stop.id));const arrivedCount=rows.filter((x:any)=>["arrived_at_destination","completed","received_at_destination"].includes(String(x.status||"").toLowerCase())).length;const receiptPending=rows.filter((x:any)=>["arrived_at_destination","completed","received_at_destination"].includes(String(x.status||"").toLowerCase())&&x.destinationReceiptStatus!=="received").length;const inTransit=rows.filter((x:any)=>["in_transit","started"].includes(String(x.status||"").toLowerCase())).length;const collected=rows.filter((x:any)=>["collected_at_source","source_collection_confirmed"].includes(String(x.status||"").toLowerCase())).length;const assigned=rows.filter((x:any)=>["assigned","accepted","partner_assigned","destination_warehouse_transfer_assigned","destination_warehouse_partner_assigned"].includes(String(x.status||"").toLowerCase())).length;const fullyArrived=rows.length>0&&arrivedCount===rows.length;const statusLabel=fullyArrived?(receiptPending>0?"Arrived · "+receiptPending+" Receipt Pending":"Receipt Confirmed"):arrivedCount>0?"Partially Arrived · "+arrivedCount+"/"+rows.length:inTransit>0?"In Transit · "+inTransit:collected>0?"Collected at Source · "+collected+"/"+rows.length:assigned>0?"Partner Assigned · "+assigned:"Status unavailable";const latestArrival=rows.map((x:any)=>x.transferPartnerArrivedAtDestination||x.arrivedAtDestination||x.transferArrivedAtDestination).filter(Boolean).sort((a:any,b:any)=>new Date(b).getTime()-new Date(a).getTime())[0];return <li key={String(stop.destinationWarehouseId||stop.id)} className="relative"><span className={"absolute -left-[29px] top-1 h-4 w-4 rounded-full border-2 border-white "+(fullyArrived?"bg-emerald-600":inTransit>0?"bg-blue-600":arrivedCount>0?"bg-amber-500":"bg-slate-300")}/><p className="text-sm font-semibold">{i+1} · DESTINATION WAREHOUSE — {getWarehouseDisplayName(stop,"destination")}</p><p className="text-xs text-slate-500">{rows.length} orders · {(stop.routeLegDistanceKm??stop.distanceKm)!=null?Number(stop.routeLegDistanceKm??stop.distanceKm).toFixed(1)+" km from previous stop":"Distance unavailable — checking warehouse coordinates"}</p><Badge variant="outline">{statusLabel}</Badge>{receiptPending>0&&<p className="mt-1 text-[11px] text-amber-700">{receiptPending} order(s) awaiting destination warehouse receipt</p>}{latestArrival&&<p className="mt-1 text-[11px] text-emerald-700">Latest arrival: {new Date(latestArrival).toLocaleString()}</p>}</li>;})}
            </ol>:<p className="text-sm text-slate-500">Select a route to review the timeline.</p>}</CardContent></Card>
          </div>
        </section>
      )}

        </>
      )}

      {routeView === "hub" && (
        <section className="space-y-4">
          {hubTransfers.length === 0 ? (
            <Card className="border-indigo-200">
              <CardContent className="p-8 text-center">
                <Warehouse className="mx-auto h-10 w-10 text-slate-400"/>
                <h3 className="mt-3 font-semibold text-slate-900">No Local Hub transfers assigned</h3>
                <p className="mt-1 text-sm text-muted-foreground">Warehouse-to-Local-Hub assignments appear here after a warehouse assigns you as the pickup partner. Warehouse-to-warehouse transfers are kept in the separate Warehouse Transfer Routes section.</p>
                <Button className="mt-4" variant="outline" onClick={() => void hubTransfersQ.refetch()}><RefreshCw className="mr-2 h-4 w-4"/>Refresh Local Hub Transfers</Button>
              </CardContent>
            </Card>
          ) : (
            <section className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div><h2 className="flex items-center gap-2 text-lg font-bold"><Warehouse className="h-5 w-5 text-emerald-700"/>Local Hub Transfer Routes</h2><p className="text-xs text-slate-600">Orders are grouped by source warehouse and destination Local Hub. Process each route together.</p></div>
                <Button variant="outline" size="sm" onClick={() => void hubTransfersQ.refetch()}><RefreshCw className="mr-2 h-4 w-4"/>Refresh</Button>
              </div>
              {hubTransferGroups.map((group:any)=>(
                <Card key={group.key} className="overflow-hidden border-indigo-200">
                  <CardContent className="grid grid-cols-1 gap-3 p-3 md:grid-cols-[minmax(0,1fr)_minmax(260px,0.85fr)] md:gap-4">
                    <div className="min-w-0 rounded-lg border border-indigo-100 bg-indigo-50/40 p-3">
                      <div className="flex items-center gap-2"><Warehouse className="h-5 w-5 text-indigo-700"/><p className="text-xs font-bold uppercase tracking-wide text-indigo-700">Destination Local Hub</p></div>
                      <h3 className="mt-1 text-lg font-bold text-slate-950">{group.localHubName}</h3>
                      <div className="mt-3 space-y-1.5 text-xs">
                        <p><span className="text-slate-500">Source warehouse:</span> <span className="font-semibold text-slate-800">{group.sourceWarehouseName}</span></p>
                        <p><span className="text-slate-500">Total orders:</span> <span className="font-semibold text-slate-800">{group.transfers.length}</span></p>
                        <p><span className="text-slate-500">Total quantity:</span> <span className="font-semibold text-slate-800">{group.quantity.toLocaleString("en-IN")} kg</span></p>
                      </div>
                      <div className="mt-3 grid grid-cols-3 gap-1.5">
                        <div className="rounded-md border bg-white px-2 py-1.5"><p className="text-[10px] text-slate-500">Assigned</p><p className="text-base font-bold">{group.assigned.length}</p></div>
                        <div className="rounded-md border bg-white px-2 py-1.5"><p className="text-[10px] text-slate-500">In transit</p><p className="text-base font-bold text-blue-700">{group.inTransit.length}</p></div>
                        <div className="rounded-md border bg-white px-2 py-1.5"><p className="text-[10px] text-slate-500">Arrived</p><p className="text-base font-bold text-emerald-700">{group.arrived.length}</p></div>
                      </div>
                    </div>
                    <div className="flex min-w-0 flex-col gap-2 rounded-lg border bg-white p-3">
                      <div><h3 className="text-sm font-semibold text-slate-900">Transfer operations</h3><p className="text-xs text-slate-500">Process all eligible orders assigned to this Local Hub route.</p></div>
                      {group.assigned.length>0 && <Button size="sm" className="h-9 w-full" disabled={!!hubBulkBusy||group.assigned.every((item:any)=>item.dispatchAuthorizationRequired&&!item.dispatchAuthorizedAt)} onClick={()=>actOnHubGroup(group,"started")}><Navigation className="mr-2 h-4 w-4"/>{hubBulkBusy===group.key+":started"?"Starting route…":"Start Local Hub Transfer ("+group.assigned.filter((item:any)=>!(item.dispatchAuthorizationRequired&&!item.dispatchAuthorizedAt)).length+" orders)"}</Button>}
                      {group.assigned.some((item:any)=>item.dispatchAuthorizationRequired&&!item.dispatchAuthorizedAt)&&<Badge className="justify-center border-amber-200 bg-amber-50 px-3 py-2 text-amber-800">Waiting for warehouse dispatch confirmation</Badge>}
                      {group.inTransit.length>0 && <Button size="sm" className="h-9 w-full" variant="outline" disabled={!!hubBulkBusy} onClick={()=>actOnHubGroup(group,"arrived_at_hub")}><MapPin className="mr-2 h-4 w-4"/>{hubBulkBusy===group.key+":arrived_at_hub"?"Recording arrival…":"Record Local Hub Arrival ("+group.inTransit.length+" orders)"}</Button>}
                      {group.assigned.length===0&&group.inTransit.length===0&&<p className="rounded-md bg-emerald-50 px-3 py-2 text-xs text-emerald-800">No pending transfer action. All orders have reached the Local Hub.</p>}
                      <details className="mt-1 rounded-lg border bg-slate-50">
                        <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-3 py-2.5 text-sm font-semibold text-slate-800">
                          <span className="flex items-center gap-2"><Package className="h-4 w-4 text-emerald-700"/>View Orders ({group.transfers.length})</span>
                          <span className="text-xs text-slate-500">Show / hide</span>
                        </summary>
                        <div className="border-t bg-white">
                          {group.transfers.map((transfer:any)=><div key={transfer.id} className="flex flex-wrap items-center justify-between gap-2 border-b px-3 py-2 last:border-b-0"><div className="min-w-0"><p className="text-xs font-semibold text-slate-900">Order {transfer.orderNumber||transfer.orderId}</p><p className="text-[11px] text-slate-500">Quantity: {transfer.quantity??"See sealed manifest"}</p>{transfer.status==="assigned"&&transfer.dispatchAuthorizationRequired&&!transfer.dispatchAuthorizedAt&&<p className="text-[10px] text-amber-700">Awaiting warehouse dispatch confirmation.</p>}</div><Badge variant="outline">{String(transfer.status||"assigned").replace(/_/g," ")}</Badge></div>)}
                        </div>
                      </details>
                      {group.arrived.length>0&&<p className="rounded-md bg-emerald-50 px-3 py-2 text-xs text-emerald-800">{group.arrived.length} order(s) arrived. The Local Hub must separately confirm physical receipt.</p>}
                    </div>
                  </CardContent>
                </Card>
              ))}
            </section>
          )}
        </section>
      )}

      {routeView === "pickup" && (
        <>
      {pickupJobs.length > 0 && (
        <Card className="border-blue-200">
          <CardHeader className="border-b bg-blue-50/70">
            <CardTitle className="flex items-center gap-2 text-base">
              <Briefcase className="h-5 w-5" /> Warehouse Pickup Jobs
            </CardTitle>
            <p className="text-sm text-muted-foreground">
              No approved pickup partner was available for these routes. They are open to eligible delivery partners based on availability and remaining vehicle capacity.
            </p>
          </CardHeader>
          <CardContent className="space-y-4 p-5">
            {pickupJobs.map((job: any) => (
              <div key={job.id} className="rounded-xl border p-4">
                <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
                  <div>
                    <p className="font-semibold"><Truck className="mr-2 inline h-4 w-4" />{job.routeNumber || job.orderNumber}</p>
                    <p className="text-sm text-muted-foreground">
                      {mergeFarmStopsForDisplay(job.farmStops || []).length} farms · {mergeFarmStopsForDisplay(job.farmStops || []).reduce((sum: number, stop: any) => sum + (stop.orderCount || stop.orders?.length || 1), 0)} orders · {mergeFarmStopsForDisplay(job.farmStops || []).reduce((sum: number, stop: any) => sum + Number(stop.quantity || 0), 0)} kg · {job.distanceKm || 0} km route
                    </p>
                    <p className="mt-1 text-sm text-muted-foreground">
                      Farms → {job.warehouseName || "Warehouse"}
                    </p>
                  </div>
                  <Button onClick={() => acceptMarketplaceJob(job.id)}>
                    <Hand className="mr-2 h-4 w-4" /> Accept Pickup Job
                  </Button>
                </div>
                <div className="mt-4 space-y-2">
                  {mergeFarmStopsForDisplay(job.farmStops || []).map((stop: any, i: number) => {
                    const orders = Array.isArray(stop.orders) && stop.orders.length ? stop.orders : [stop];
                    return (
                      <div key={stop.farmKey || stop.collectionId || i} className="rounded-lg border bg-slate-50 p-3">
                        <div className="flex items-start gap-3">
                          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-blue-100 text-sm font-bold text-blue-700">{i + 1}</span>
                          <div className="min-w-0 flex-1">
                            <p className="text-sm font-semibold">{stop.farmerName || "Farmer details unavailable"}</p>
                            <p className="text-xs text-muted-foreground">{orders.length} {orders.length === 1 ? "order" : "orders"} · {stop.quantity || 0} kg</p>
                            <p className="mt-1 text-xs text-muted-foreground">{stop.pickupAddress || "Farm address not provided"}</p>
                          </div>
                        </div>
                        <div className="mt-3 space-y-2 border-t pt-3">
                          {orders.map((order: any, orderIndex: number) => (
                            <div key={order.collectionId || order.orderId || orderIndex} className="rounded-md bg-white p-2">
                              <p className="text-sm font-medium">{order.orderNumber || order.orderNo || order.b2bOrderNumber ? "Order " + (order.orderNumber || order.orderNo || order.b2bOrderNumber) : order.b2bOrderId || order.orderId ? "B2B Order " + String(order.b2bOrderId || order.orderId).slice(-8).toUpperCase() : "Order " + (orderIndex + 1)}</p>
                              <p className="text-xs text-muted-foreground">{order.productName || "Product details unavailable"} · {order.quantity || 0} kg</p>
                            </div>
                          ))}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      {acceptedPickupJobs.length > 0 && (
        <Card className="border-emerald-200">
          <CardHeader className="border-b bg-emerald-50/70">
            <CardTitle>My Warehouse Pickup Jobs</CardTitle>
            <p className="text-sm text-muted-foreground">Accepted marketplace pickup routes are now being processed in the same pickup workflow below.</p>
          </CardHeader>
          <CardContent className="space-y-3 p-5">
            {acceptedPickupJobs.map((job: any) => (
              <div key={job.id} className="rounded-xl border p-4">
                <div className="flex items-center justify-between gap-3">
                  <div>
                    <p className="font-semibold">{job.routeNumber || job.orderNumber}</p>
                    <p className="text-sm text-muted-foreground">{mergeFarmStopsForDisplay(job.farmStops || []).length} farms · {mergeFarmStopsForDisplay(job.farmStops || []).reduce((sum: number, stop: any) => sum + (stop.orderCount || stop.orders?.length || 1), 0)} orders · {mergeFarmStopsForDisplay(job.farmStops || []).reduce((sum: number, stop: any) => sum + Number(stop.quantity || 0), 0)} kg → {job.warehouseName || "Warehouse"}</p>
                  </div>
                  <Badge variant="success">Accepted</Badge>
                </div>
              <div className="mt-4 space-y-2">
                {mergeFarmStopsForDisplay(job.farmStops || []).map((stop: any, index: number) => {
                  const orders = Array.isArray(stop.orders) && stop.orders.length ? stop.orders : [stop];
                  return (
                    <div key={stop.farmKey || stop.collectionId || index} className="rounded-lg border bg-slate-50 p-3">
                      <p className="font-semibold">{stop.farmerName || "Farmer details unavailable"}</p>
                      <p className="text-xs text-muted-foreground">{orders.length} {orders.length === 1 ? "order" : "orders"} · {stop.quantity || 0} kg</p>
                      <p className="mt-1 text-xs text-muted-foreground">{stop.pickupAddress || "Farm address not provided"}</p>
                      <div className="mt-3 space-y-2 border-t pt-3">
                        {orders.map((order: any, orderIndex: number) => (
                          <div key={order.collectionId || order.orderId || orderIndex} className="rounded-md bg-white p-2">
                            <p className="text-sm font-medium">{order.orderNumber ? "Order " + order.orderNumber : "Order " + (orderIndex + 1)}</p>
                            <p className="text-xs text-muted-foreground">{order.productName || "Product details unavailable"} · {order.quantity || 0} kg</p>
                            {order.actualQuantity != null && <p className="mt-1 text-xs font-medium text-emerald-700">Collected: {order.actualQuantity} kg</p>}
                          </div>
                        ))}
                      </div>
                    </div>
                  );
                })}
              </div>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      {offers.length > 0 && (
        <Card className="border-amber-200">
          <CardHeader className="border-b bg-amber-50/70">
            <CardTitle className="flex items-center gap-2 text-base">
              <Hand className="h-5 w-5" /> Available Warehouse Pickup Routes
            </CardTitle>
            <p className="text-sm text-muted-foreground">
              Review the farms and orders before accepting. The first eligible partner to accept a route gets it.
            </p>
          </CardHeader>
          <CardContent className="space-y-4 p-5">
            {offers.map((r: any) => {
              const mine = r.claimState === "mine";
              const claimedByOther = r.claimState === "claimed_by_other";
              const offerStops = mergeFarmStopsForDisplay(r.stops || []);
              return (
                <div key={r.id} className="rounded-xl border p-4">
                  <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                    <div>
                      <p className="font-semibold">🚚 {r.routeNumber || "Pickup Route"}</p>
                      <p className="mt-1 text-sm text-muted-foreground">
                        {offerStops.length} farms · {offerStops.reduce((sum: number, stop: any) => sum + (stop.orderCount || stop.orders?.length || 1), 0)} orders · {offerStops.reduce((sum: number, stop: any) => sum + Number(stop.quantity || 0), 0)} kg
                      </p>
                      <p className="mt-1 text-xs text-muted-foreground">Destination: {r.warehouseName || "Assigned warehouse"}</p>
                    </div>
                    {r.claimState === "open" && (
                      <Button onClick={() => accept(r.id)}>
                        <Hand className="mr-2 h-4 w-4" /> Accept Route
                      </Button>
                    )}
                  </div>

                  {mine && (
                    <div className="mt-3 rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-800">
                      <p className="font-semibold"><UserCheck className="mr-2 inline h-4 w-4" /> Route accepted by you</p>
                      <p className="mt-1 text-xs">Vehicle: {r.deliveryPartnerVehicleType || "Not specified"} · {r.deliveryPartnerVehicleNumber || "Not specified"}</p>
                    </div>
                  )}
                  {claimedByOther && (
                    <div className="mt-3 rounded-lg border border-orange-200 bg-orange-50 p-3 text-sm text-orange-900">
                      <p className="font-semibold"><Lock className="mr-2 inline h-4 w-4" /> Already accepted by {r.deliveryPartnerName || "another pickup partner"}</p>
                      <p className="mt-1 text-xs">Vehicle: {r.deliveryPartnerVehicleType || "Not specified"} · {r.deliveryPartnerVehicleNumber || "Not specified"}</p>
                    </div>
                  )}

                  <div className="mt-4 space-y-3">
                    {offerStops.map((stop: any, index: number) => {
                      const orders = Array.isArray(stop.orders) && stop.orders.length ? stop.orders : [stop];
                      return (
                        <div key={stop.farmKey || stop.collectionId || index} className="rounded-lg border bg-slate-50 p-3">
                          <div className="flex items-start justify-between gap-3">
                            <div>
                              <p className="font-semibold">{stop.farmerName || "Farmer details unavailable"}</p>
                              <p className="mt-1 text-xs text-muted-foreground">{orders.length} orders · Expected {stop.quantity || 0} kg</p>
                              <p className="mt-1 text-xs text-muted-foreground">{stop.pickupAddress || "Farm address not provided"}</p>
                            </div>
                            <Badge variant="outline">{stopStatusLabel(String(stop.status || "pending"))}</Badge>
                          </div>
                          <div className="mt-3 divide-y rounded-md border bg-white">
                            {orders.map((order: any, orderIndex: number) => (
                              <div key={order.collectionId || order.orderId || orderIndex} className="p-3">
                                <p className="text-sm font-medium">{order.orderNumber ? "Order " + order.orderNumber : "Order " + (orderIndex + 1)}</p>
                                <p className="mt-1 text-xs text-muted-foreground">{order.productName || "Product details unavailable"} · {order.quantity || 0} kg</p>
                              </div>
                            ))}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              );
            })}
          </CardContent>
        </Card>
      )}

      {routes.length === 0 ? (
        <Card className="border-dashed border-emerald-200 bg-white">
          <CardContent className="px-6 py-14 text-center">
            <Route className="mx-auto h-12 w-12 text-emerald-700" />
            <h2 className="mt-4 text-lg font-bold text-slate-900">{offers.length ? "No route assigned yet" : "No pickup route assigned"}</h2>
            <p className="mx-auto mt-2 max-w-lg text-sm text-slate-500">{offers.length ? "Accept an available route to add it to your pickup workspace." : "New routes assigned by the warehouse will appear here. Unfinished routes remain visible until warehouse handover is complete."}</p>
            <Button className="mt-5 bg-emerald-700 hover:bg-emerald-800" onClick={() => { void Promise.all([routesQ.refetch(), offersQ.refetch()]); }}>Refresh Routes</Button>
          </CardContent>
        </Card>
      ) : (
        <div className="grid min-w-0 gap-4 xl:grid-cols-[320px_minmax(0,1fr)]">
          <Card className="h-fit overflow-hidden border-slate-200">
            <CardHeader className="border-b bg-white px-4 py-4">
              <div className="flex items-center justify-between"><CardTitle className="text-base">My Farm Pickup Routes</CardTitle><Badge variant="outline">{routes.length} active</Badge></div>
              <p className="text-xs text-slate-500">Choose a route to view its map, farms and collection details</p>
            </CardHeader>
            <CardContent className="space-y-3 p-3">
              {routes.map((route: any) => {
                const stops = mergeFarmStopsForDisplay(route.stops || []);
                const qty = stops.reduce((sum: number, stop: any) => sum + Number(stop.quantity || 0), 0);
                const orders = stops.reduce((sum: number, stop: any) => sum + (stop.orderCount || stop.orders?.length || 1), 0);
                const active = String(selectedRoute?.id || selectedRoute?._id) === String(route.id || route._id);
                return (
                  <button key={route.id || route._id} type="button" onClick={() => setSelectedRouteId(String(route.id || route._id))} aria-pressed={active}
                    className={"w-full rounded-xl border p-4 text-left transition " + (active ? "border-emerald-500 bg-emerald-50/70 ring-1 ring-emerald-200" : "border-slate-200 bg-white hover:border-emerald-300 hover:bg-emerald-50/30")}>
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex min-w-0 gap-2.5"><span className={"flex h-9 w-9 shrink-0 items-center justify-center rounded-lg " + (active ? "bg-emerald-700 text-white" : "bg-emerald-50 text-emerald-700")}><MapPin className="h-4 w-4"/></span>
                        <div className="min-w-0"><p className="truncate text-sm font-bold text-slate-900">{route.routeName || route.routeNumber || "Farm Pickup Route"}</p><p className="mt-1 truncate text-xs text-slate-500">{route.routeNumber || route.id || "Assigned route"}</p></div></div>
                      <Badge variant={route.status === "assigned" ? "success" : "outline"}>{routeStatusLabel(String(route.status || "assigned"))}</Badge>
                    </div>
                    <div className="mt-4 grid grid-cols-3 gap-2 border-y border-slate-200 py-3">
                      <div><p className="text-[11px] text-slate-500">Farms</p><p className="text-sm font-bold">{stops.length}</p></div>
                      <div><p className="text-[11px] text-slate-500">Orders</p><p className="text-sm font-bold">{orders}</p></div>
                      <div><p className="text-[11px] text-slate-500">Load</p><p className="text-sm font-bold">{qty} kg</p></div>
                    </div>
                    <p className="mt-3 flex items-center gap-1.5 truncate text-xs text-slate-600"><Warehouse className="h-3.5 w-3.5 text-emerald-700"/>{route.warehouseName || "Assigned warehouse"}</p>
                    {routeDayLabel(route) && <p className="mt-2 text-[11px] text-slate-500">Route date: {routeDayLabel(route)}</p>}
                    {isCarryoverRoute(route) && <p className="mt-2 rounded bg-amber-50 px-2 py-1 text-[11px] text-amber-800">Continued from an earlier day</p>}
                  </button>
                );
              })}
            </CardContent>
          </Card>

          {selectedRoute && (() => {
            const r = selectedRoute;
            const farmStops = mergeFarmStopsForDisplay(r.stops || []);
            const totalOrders = farmStops.reduce((sum: number, stop: any) => sum + (stop.orderCount || stop.orders?.length || 1), 0);
            const totalQuantity = farmStops.reduce((sum: number, stop: any) => sum + Number(stop.quantity || 0), 0);
            const mapPoint = (address: any, location: any) => {
              if (typeof address === "string" && address.trim() && address !== "Farm address not provided") return address.trim();
              const raw = location?.location || location;
              const coords = Array.isArray(raw?.coordinates) ? raw.coordinates : null;
              if (coords && coords.length >= 2) return String(coords[1]) + "," + String(coords[0]);
              const lat = raw?.lat ?? raw?.latitude;
              const lng = raw?.lng ?? raw?.lon ?? raw?.longitude;
              return lat != null && lng != null ? String(lat) + "," + String(lng) : "";
            };
            const locations = farmStops.map((stop: any) => mapPoint(stop.pickupAddress, stop.pickupLocation)).filter(Boolean);
            const wh = r.warehouseAddress || r.destinationAddress || r.warehouseLocation?.address || r.warehouseLocation;
            const warehousePoint = mapPoint(typeof wh === "string" ? wh : wh?.address || wh?.formattedAddress || "", wh);
            if (warehousePoint) locations.push(warehousePoint);
            const mapUrl = locations.length > 1 ? "https://www.google.com/maps?output=embed&saddr=" + encodeURIComponent(locations[0]) + "&daddr=" + encodeURIComponent(locations[locations.length - 1]) + (locations.length > 2 ? "&waypoints=" + encodeURIComponent(locations.slice(1, -1).join("|")) : "") : "";
            const dateValue = r.scheduledAt || r.collectionDate || r.routeDate;
            const scheduleDate = dateValue && !Number.isNaN(new Date(dateValue).getTime()) ? new Intl.DateTimeFormat("en-IN", {day:"2-digit",month:"short",year:"numeric"}).format(new Date(dateValue)) : routeDayLabel(r);
            const rawWindow = r.collectionWindow || r.pickupWindow;
            const scheduleWindow = typeof rawWindow === "string"
              ? rawWindow
              : rawWindow && typeof rawWindow === "object"
                ? [rawWindow.start || rawWindow.startTime, rawWindow.end || rawWindow.endTime].filter(Boolean).join(" – ") || "8:00 PM – 6:00 AM IST"
                : r.pickupWindowStart && r.pickupWindowEnd
                  ? String(r.pickupWindowStart) + " – " + String(r.pickupWindowEnd)
                  : "8:00 PM – 6:00 AM IST";
            return (
              <Card className="min-w-0 overflow-hidden border-slate-200">
                <CardHeader className="border-b bg-white px-4 py-4 sm:px-5">
                  <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
                    <div className="min-w-0"><div className="flex flex-wrap items-center gap-2"><CardTitle className="text-xl">{r.routeName || r.routeNumber || "Farm Pickup Route"}</CardTitle><Badge variant={r.status === "assigned" ? "success" : "outline"}>{routeStatusLabel(String(r.status || "assigned"))}</Badge></div>
                      <p className="mt-1 text-sm text-slate-500">Route ID: {r.routeNumber || r.id || r._id}</p><p className="mt-2 flex items-center gap-1.5 text-sm text-slate-600"><Warehouse className="h-4 w-4 text-emerald-700"/>{r.warehouseName || "Assigned warehouse"}</p></div>
                    <div className="flex flex-wrap gap-2"><Button size="sm" variant="outline" onClick={() => window.location.assign("/delivery/orders")}><Briefcase className="mr-2 h-4 w-4"/>View Orders</Button>{r.warehousePhone && <Button size="sm" variant="outline" onClick={() => window.location.href = "tel:" + r.warehousePhone}><Warehouse className="mr-2 h-4 w-4"/>Contact Warehouse</Button>}</div>
                  </div>
                </CardHeader>
                <CardContent className="space-y-4 p-4 sm:p-5">
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                    <div className="rounded-xl border border-emerald-100 bg-emerald-50/70 p-3"><p className="text-xs text-emerald-800">Farm stops</p><p className="mt-1 text-xl font-extrabold">{farmStops.length}</p></div>
                    <div className="rounded-xl border border-blue-100 bg-blue-50/70 p-3"><p className="text-xs text-blue-800">Orders</p><p className="mt-1 text-xl font-extrabold">{totalOrders}</p></div>
                    <div className="rounded-xl border border-violet-100 bg-violet-50/70 p-3"><p className="text-xs text-violet-800">Total collection</p><p className="mt-1 text-xl font-extrabold">{totalQuantity} kg</p></div>
                    <div className="rounded-xl border border-slate-200 bg-slate-50 p-3"><p className="text-xs text-slate-600">Route distance</p><p className="mt-1 text-xl font-extrabold">{r.distanceKm != null ? Number(r.distanceKm).toFixed(1) + " km" : "Not recorded"}</p></div>
                  </div>
                  <div className="grid min-w-0 gap-4 2xl:grid-cols-[minmax(0,1.05fr)_minmax(340px,0.95fr)]">
                    <section className="min-w-0 overflow-hidden rounded-xl border border-slate-200">
                      <div className="flex items-center justify-between border-b bg-slate-50 px-4 py-3"><div><h3 className="text-sm font-bold">Route map</h3><p className="text-xs text-slate-500">Farm stops and assigned warehouse</p></div>{mapUrl && <a className="text-xs font-semibold text-emerald-700 hover:underline" href={mapUrl.replace("output=embed&","")} target="_blank" rel="noreferrer">Open in Maps</a>}</div>
                      {mapUrl ? <iframe title="Farm pickup route map" src={mapUrl} className="h-[300px] w-full border-0 sm:h-[370px]" loading="lazy" referrerPolicy="no-referrer-when-downgrade"/> :
                        <div className="flex h-[300px] flex-col items-center justify-center bg-gradient-to-br from-emerald-50 via-white to-sky-50 px-6 text-center sm:h-[370px]"><MapPin className="h-9 w-9 text-emerald-700"/><p className="mt-3 text-sm font-semibold">Map locations are not available yet</p><p className="mt-1 max-w-sm text-xs leading-5 text-slate-500">Farm addresses and the warehouse destination will appear here when location details are available.</p></div>}
                      <div className="grid grid-cols-3 divide-x border-t bg-white"><div className="p-3 text-center"><p className="text-sm font-bold">{r.distanceKm != null ? Number(r.distanceKm).toFixed(1) + " km" : "Not recorded"}</p><p className="text-[11px] text-slate-500">Total distance</p></div><div className="p-3 text-center"><p className="text-sm font-bold">{r.estimatedDuration || r.estimatedTime || "Not recorded"}</p><p className="text-[11px] text-slate-500">Est. travel</p></div><div className="p-3 text-center"><p className="text-sm font-bold">{totalQuantity} kg</p><p className="text-[11px] text-slate-500">Total collection</p></div></div>
                    </section>
                    <section className="min-w-0 space-y-3">
                      <div className="overflow-hidden rounded-xl border border-slate-200"><div className="flex items-center justify-between border-b bg-slate-50 px-4 py-3"><h3 className="text-sm font-bold">Pickup Stops ({farmStops.length})</h3><span className="text-xs text-slate-500">{totalOrders} orders</span></div>
                        <div className="divide-y">
                          {farmStops.map((stop: any, i: number) => {
                            const orders = Array.isArray(stop.orders) && stop.orders.length ? stop.orders : [stop];
                            const status = String(stop.status || "pending");
                            const key = String(r.id || r.routeNumber || "route") + ":" + String(stop.farmKey || stop.collectionId || i);
                            const expanded = Boolean(expandedFarmStops[key]);
                            const panelId = "farm-orders-" + i + "-" + String(r.id || "").replace(/[^a-zA-Z0-9_-]/g,"");
                            const collected = orders.length > 0 && orders.every((o: any) => ["collected","departed_farm"].includes(String(o.status || "")));
                            const departed = orders.length > 0 && orders.every((o: any) => String(o.status || "") === "departed_farm");
                            const entries = orders.filter((o: any) => String(o.status || "") === "arrived_at_farm");
                            const canArrive = ["pending","ready_for_pickup","team_assigned","en_route","started"].includes(status);
                            const expectedQuantities = Object.fromEntries(entries
                              .filter((order: any) => order.collectionId && String(order.collectionType || "") !== "packed_orders_transfer")
                              .map((order: any) => [order.collectionId, Number(order.quantity || 0)]));
                            return <div key={stop.farmKey || stop.collectionId || i} className="p-3 sm:p-4"><div className="flex items-start gap-3"><span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-emerald-700 text-sm font-bold text-white">{i+1}</span><div className="min-w-0 flex-1">
                              <div className="flex flex-wrap items-start justify-between gap-3">
                                <div className="min-w-0 flex-1">
                                  <p className="text-sm font-bold">{stop.farmerName || "Farmer details unavailable"}</p>
                                  <p className="mt-1 text-xs text-slate-500">{orders.length} {orders.length===1?"order":"orders"} · Expected {stop.quantity || 0} kg</p>
                                  <p className="mt-1 flex items-start gap-1 text-xs text-slate-600"><MapPin className="mt-0.5 h-3 w-3 shrink-0 text-emerald-700"/>{stop.pickupAddress || "Farm address not provided"}</p>
                                </div>
                                <div className="flex shrink-0 items-center gap-1.5">
                                  <Badge variant="outline">{stopStatusLabel(status)}</Badge>
                                  <Button type="button" variant="ghost" size="icon" className="h-8 w-8 text-emerald-700 hover:bg-emerald-50" title="Call farmer" aria-label={"Call " + (stop.farmerName || "farmer")} onClick={() => contactFarm(stop,"phone")}><Phone className="h-4 w-4"/></Button>
                                  <Button type="button" variant="ghost" size="icon" className="h-8 w-8 text-emerald-700 hover:bg-emerald-50" title="Message farmer on WhatsApp" aria-label={"Message " + (stop.farmerName || "farmer")} onClick={() => contactFarm(stop,"message")}><MessageSquare className="h-4 w-4"/></Button>
                                </div>
                              </div>
                              <div className="mt-3 flex flex-wrap gap-2"><Button size="sm" variant="outline" onClick={() => setExpandedFarmStops(prev => ({...prev,[key]:!prev[key]}))} aria-expanded={expanded}>{expanded?"Hide orders":"View orders"}<ChevronDown className={"ml-1 h-3.5 w-3.5 "+(expanded?"rotate-180":"")}/></Button>
                                {r.status!=="assigned" && canArrive && <Button size="sm" className="bg-emerald-600 text-white hover:bg-emerald-700 focus-visible:ring-emerald-500" onClick={() => act(r,"arrived_at_farm",stop.collectionId)}><MapPin className="mr-1 h-3.5 w-3.5"/>Arrived</Button>}
                                {r.status!=="assigned" && status==="arrived_at_farm" && !collected && <Button size="sm" onClick={() => act(r,"collected",stop.collectionId,expectedQuantities)}><CheckCircle2 className="mr-1 h-3.5 w-3.5"/>Confirm collection</Button>}
                                {r.status!=="assigned" && collected && !departed && <Button size="sm" onClick={() => act(r,"departed_farm",stop.collectionId)}><Truck className="mr-1 h-3.5 w-3.5"/>Depart farm</Button>}</div>
                              {expanded && <div id={panelId} className="mt-3 divide-y rounded-lg border bg-slate-50">{orders.map((o:any,oi:number)=><div key={o.collectionId||o.orderId||oi} className="flex flex-col gap-2 p-3 sm:flex-row sm:items-center sm:justify-between"><div><p className="text-xs font-semibold">{o.orderNumber?"Order "+o.orderNumber:"Order "+(oi+1)}</p><p className="text-xs text-slate-500">{o.productName||"Product details unavailable"} · {o.quantity||0} kg</p>{o.actualQuantity!=null&&<p className="text-xs font-semibold text-emerald-700">Collected: {o.actualQuantity} kg</p>}</div></div>)}</div>}
                            </div></div></div>;
                          })}
                        </div>
                      </div>
                      <div className="rounded-xl border border-emerald-200 bg-emerald-50/70 p-4"><div className="flex items-center gap-2 text-emerald-900"><Clock className="h-4 w-4"/><p className="text-sm font-bold">Collection Schedule</p></div><p className="mt-2 text-sm font-semibold">{scheduleDate || "Schedule set by warehouse"}</p><p className="mt-1 text-sm text-slate-700">Farm collection window: {scheduleWindow}</p><p className="mt-2 text-xs leading-5 text-slate-600">Review your assigned route in advance. Begin farm collection during the scheduled collection window.</p></div>
                      <div className="rounded-xl border border-slate-200 bg-white p-4"><div className="flex items-center gap-2"><Truck className="h-4 w-4 text-emerald-700"/><p className="text-sm font-bold">My Vehicle</p></div><p className="mt-2 text-sm font-semibold">{r.deliveryPartnerVehicleNumber || r.vehicleNumber || "Vehicle not specified"}</p><p className="mt-1 text-xs text-slate-500">{r.deliveryPartnerVehicleType || r.vehicleType || "Vehicle type not specified"}</p>{r.vehicleCapacity!=null&&<p className="mt-2 text-xs text-slate-600">Capacity: {r.vehicleCapacity} kg · Planned load: {totalQuantity} kg</p>}{r.warehousePhone&&<p className="mt-2 text-xs text-slate-600">Warehouse contact: {r.warehousePhone}</p>}</div>
                    </section>
                  </div>
                  <div className="flex flex-col gap-3 border-t pt-4 sm:flex-row sm:items-center sm:justify-between"><p className="text-xs text-slate-500">Assigned to your account · Other partners cannot accept this route</p><div className="flex flex-wrap gap-2">
                    {r.status==="assigned"&&<Button className="bg-emerald-700 hover:bg-emerald-800" onClick={() => act(r,"started")}><Navigation className="mr-2 h-4 w-4"/>Start Collection (8 PM – 6 AM)</Button>}
                    {r.status==="departed_farm"&&<Button onClick={() => act(r,"completed")}>Complete Pickup Route</Button>}
                    {r.status==="completed"&&<Button onClick={() => act(r,"returned_to_warehouse")}><Warehouse className="mr-2 h-4 w-4"/>Arrived at Warehouse</Button>}
                    {r.status==="returned_to_warehouse"&&<Badge variant="outline">Waiting for warehouse receipt</Badge>}
                  </div></div>
                  {r.status==="completed"&&<div className="rounded-lg border border-blue-200 bg-blue-50 p-3 text-xs leading-5 text-blue-900">All farm pickups are complete. Record warehouse arrival only when the vehicle and produce physically reach the assigned warehouse. Warehouse staff must still confirm receipt, inspect quality and store the stock.</div>}
                  {r.status==="returned_to_warehouse"&&<div className="rounded-lg border border-blue-200 bg-blue-50 p-3 text-xs leading-5 text-blue-900">Warehouse arrival has been recorded. The warehouse team must now confirm receipt, inspect quality and store the stock in Incoming Stock.</div>}
                </CardContent>
              </Card>
            );
          })()}
        </div>
      )}
        </>
      )}
      {routeView === "transfers" && warehouseTransfers.length === 0 && hubTransfers.length === 0 && (
        <Card className="p-10 text-center">
          <Truck className="mx-auto h-10 w-10 text-muted-foreground" />
          <h2 className="mt-3 font-semibold">No warehouse transfer routes for {datePeriod === "today" ? "today" : "yesterday"}</h2>
          <p className="mt-1 text-sm text-muted-foreground">Assigned warehouse-to-warehouse and warehouse-to-local-hub transfers will appear here. Farm collections remain under Farm Pickup Routes.</p>
        </Card>
      )}
    </div>
  );
}