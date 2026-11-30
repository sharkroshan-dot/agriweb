export type WarehouseDispatchStage = "To Route" | "In Transfer" | "To Dispatch" | "Delivered";

const normalizeStatus = (value: unknown) =>
  String(value ?? "").trim().toLowerCase().replace(/[\s-]+/g, "_");

export function getWarehouseDispatchStage(order: Record<string, unknown>): WarehouseDispatchStage {
  const statuses = [
    order.status,
    order.dispatchStatus,
    order.packingStatus,
    order.warehouseFulfillmentStage,
  ].map(normalizeStatus);

  if (statuses.some((status) => ["delivered", "completed"].includes(status))) {
    return "Delivered";
  }
  if (statuses.some((status) => ["dispatched", "in_transit"].includes(status))) {
    return "In Transfer";
  }
  if (
    order.packingVerified === true ||
    statuses.some((status) =>
      ["packed", "verified", "packing_completed", "packing_complete", "ready_for_dispatch"].includes(status),
    )
  ) {
    return "To Dispatch";
  }
  return "To Route";
}
