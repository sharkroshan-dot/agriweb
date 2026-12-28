import { isIncomingFromOtherWarehouse } from "./incoming-warehouse-transfer";

type IncomingFulfillmentRecord = {
  fulfillmentMethod?: unknown;
  fulfillmentType?: unknown;
  fulfillment_type?: unknown;
  fulfillmentMode?: unknown;
  fulfillment_mode?: unknown;
  sourceMode?: unknown;
  source_mode?: unknown;
  packingRequired?: unknown;
  packing_required?: unknown;
  eventFulfillmentId?: unknown;
  eventRequestId?: unknown;
  eventOrderNumber?: unknown;
  collectionType?: unknown;
};

const normalize = (value: unknown) =>
  String(value ?? "").trim().toLowerCase().replace(/[\s-]+/g, "_");

const farmerMethods = new Set([
  "farmer",
  "farm_direct",
  "farm_direct_delivery",
  "farmer_fulfillment",
  "farmer_fulfillment_transfer",
]);

const warehouseMethods = new Set([
  "warehouse",
  "warehouse_fulfillment",
  "warehouse_fulfillment_bulk",
]);

const eventMethods = new Set([
  "event_fulfillment",
  "event_fulfillment_transfer",
]);

const isEventFulfillmentIncoming = (
  item: IncomingFulfillmentRecord | null | undefined
): boolean => {
  if (!item || typeof item !== "object") return false;

  return eventMethods.has(normalize(
    item.fulfillmentMethod || item.fulfillmentType || item.fulfillment_type ||
    item.fulfillmentMode || item.fulfillment_mode
  )) ||
  normalize(item.sourceMode || item.source_mode) === "event_fulfillment_transfer" ||
  normalize(item.collectionType) === "event_fulfillment_transfer" ||
  Boolean(item.eventFulfillmentId || item.eventRequestId || item.eventOrderNumber);
};

export const isFarmerPackedIncoming = (
  item: IncomingFulfillmentRecord | null | undefined
): boolean => {
  // Dialogs and async list updates can briefly leave the selected row empty.
  // Treat an absent record as not farmer-packed instead of crashing the page.
  if (!item || typeof item !== "object") return false;
  if (isEventFulfillmentIncoming(item)) return false;
  const method = normalize(
    item.fulfillmentMethod || item.fulfillmentType || item.fulfillment_type ||
    item.fulfillmentMode || item.fulfillment_mode
  );
  if (farmerMethods.has(method)) return true;
  if (warehouseMethods.has(method)) return false;

  const sourceMode = normalize(item.sourceMode || item.source_mode);
  if (farmerMethods.has(sourceMode) || sourceMode.startsWith("farmer_to_")) return true;
  if (
    warehouseMethods.has(sourceMode) ||
    sourceMode === "warehouse_to_warehouse_transfer" ||
    sourceMode === "event_fulfillment_transfer"
  ) return false;

  if (item.packingRequired === false || item.packing_required === false) return true;
  return false;
};

export const requiresIncomingQualityCheck = (item: IncomingFulfillmentRecord | null | undefined) => {
  if (!item || isEventFulfillmentIncoming(item) || isIncomingFromOtherWarehouse(item)) return false;

  const method = normalize(
    item.fulfillmentMethod || item.fulfillmentType || item.fulfillment_type ||
    item.fulfillmentMode || item.fulfillment_mode
  );
  if (farmerMethods.has(method)) return false;
  if (warehouseMethods.has(method)) return true;

  const sourceMode = normalize(item.sourceMode || item.source_mode);
  if (farmerMethods.has(sourceMode) || sourceMode.startsWith("farmer_to_")) return false;
  if (warehouseMethods.has(sourceMode)) return true;
  if (item.packingRequired === true || item.packing_required === true) return true;
  if (item.packingRequired === false || item.packing_required === false) return false;

  return true;
};
