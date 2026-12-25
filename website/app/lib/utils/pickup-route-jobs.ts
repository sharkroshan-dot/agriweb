export type PickupRouteJob = Record<string, any>;

export function normalizePickupStatus(value: unknown): string {
  return String(value || "").trim().toLowerCase().replace(/[\s-]+/g, "_");
}

export function pickupOrderNumber(job: PickupRouteJob): string {
  const order = job.order && typeof job.order === "object" ? job.order : {};
  const orderDetails = job.orderDetails && typeof job.orderDetails === "object" ? job.orderDetails : {};
  return String(
    job.orderNumber || job.orderNo || job.order_number || job.order_no ||
    job.referenceNumber || job.eventOrderNumber ||
    order.orderNumber || order.orderNo || order.order_number || order.order_no || order.referenceNumber ||
    orderDetails.orderNumber || orderDetails.orderNo || orderDetails.order_number || orderDetails.order_no ||
    ""
  ).trim();
}

function reference(value: unknown): string {
  if (value && typeof value === "object") {
    const record = value as Record<string, unknown>;
    return String(record.$oid || record._id || record.id || "").trim();
  }
  return String(value || "").trim();
}

function firstReference(...values: unknown[]): string {
  return values.map(reference).find(Boolean) || "";
}

export function pickupJobIdentity(job: PickupRouteJob): string {
  const order = job.order && typeof job.order === "object" ? job.order : {};
  const orderDetails = job.orderDetails && typeof job.orderDetails === "object" ? job.orderDetails : {};
  const farmer = job.farmerProfile || job.farmer || {};
  const location = job.pickupLocation || job.farmLocation || {};
  const orderKey = (pickupOrderNumber(job) || firstReference(
    job.orderId, job.order_id, job.originalOrderId,
    order._id, order.id, orderDetails._id, orderDetails.id,
  )).toLowerCase();

  const locationAddress = typeof location === "string"
    ? location
    : [
        location.formattedAddress,
        typeof location.address === "string" ? location.address : "",
        location.locality,
        location.village,
        location.taluk,
        location.district,
        job.pickupAddress,
        job.farmAddress,
      ].filter(Boolean).join(" ");
  const farmKey = firstReference(
    job.farmId, job.farmProfileId, job.sourceFarmId,
    farmer._id, farmer.id, farmer.userId,
    job.farmerId, job.farmerUserId, job.sellerId,
  ).toLowerCase() || String(locationAddress || job.farmerName || "").trim().toLowerCase().replace(/\s+/g, " ");
  const productKey = [
    firstReference(job.productId, job.product_id).toLowerCase(),
    firstReference(job.variantId, job.variant_id).toLowerCase(),
    String(job.productName || job.eventProductName || job.product_name || "").trim().toLowerCase(),
    firstReference(job.orderItemId, job.orderLineId, job.lineId).toLowerCase(),
  ].filter(Boolean).join(":");

  if (orderKey && farmKey && productKey) {
    return `pickup:${orderKey}:${farmKey}:${productKey}`;
  }

  const eventId = firstReference(job.eventFulfillmentId, job.event_fulfillment_id);
  if (eventId) return `event:${eventId.toLowerCase()}`;

  const incomingId = firstReference(job.incomingStockId, job.incomingId, job.incoming_stock_id);
  if (incomingId) return `incoming:${incomingId.toLowerCase()}`;
  return `job:${firstReference(job._id, job.id, job.collectionJobId, job.jobId, job.collectionId)}`;
}

export function resolvePickupStatus(job: PickupRouteJob): string {
  const order = job.order && typeof job.order === "object" ? job.order : {};
  const orderDetails = job.orderDetails && typeof job.orderDetails === "object" ? job.orderDetails : {};
  const incomingStock = job.incomingStock && typeof job.incomingStock === "object" ? job.incomingStock : {};
  const incoming = job.incoming && typeof job.incoming === "object" ? job.incoming : {};
  const candidates = [
    job.status, job.collectionStatus, job.pickupStatus, job.warehouseCollectionStatus,
    incomingStock.status, incoming.status,
    order.warehouseCollectionStatus, order.collectionStatus, order.pickupStatus,
    order.fulfillmentStage, order.warehouseFulfillmentStage, order.status, order.orderStatus,
    orderDetails.warehouseCollectionStatus, orderDetails.collectionStatus,
    orderDetails.pickupStatus, orderDetails.fulfillmentStage,
    orderDetails.warehouseFulfillmentStage, orderDetails.status, orderDetails.orderStatus,
  ].map(normalizePickupStatus).filter(Boolean);

  const readyFlag = [
    job.readyForPickup, job.transferReadyForPickup, job.warehouseTransferReadyForPickup,
    incomingStock.readyForPickup, incoming.readyForPickup,
    order.readyForPickup, order.transferReadyForPickup, order.warehouseTransferReadyForPickup,
    orderDetails.readyForPickup, orderDetails.transferReadyForPickup,
    orderDetails.warehouseTransferReadyForPickup,
  ].some((value) => value === true || value === 1 || value === "true");
  const explicitReadyState = candidates.includes("ready_for_pickup");
  const rawStatus = normalizePickupStatus(job.status);

  if (rawStatus === "scheduled" && (readyFlag || explicitReadyState)) {
    return "ready_for_pickup";
  }
  return candidates.find((value) => value !== "scheduled") || rawStatus || "scheduled";
}

export function isPickupRouteJobVisible(job: PickupRouteJob): boolean {
  const status = resolvePickupStatus(job);
  return !["cancelled", "canceled", "deleted"].includes(status);
}
