import {
  isPickupRouteJobVisible,
  pickupJobIdentity,
  pickupOrderNumber,
  resolvePickupStatus,
} from "./pickup-route-jobs";

describe("pickup route job normalization", () => {
  it("uses explicit nested order readiness without relying on an order-number exception", () => {
    expect(resolvePickupStatus({
      status: "scheduled",
      order: { warehouseCollectionStatus: "Ready for Pickup" },
    })).toBe("ready_for_pickup");
  });

  it("does not promote a scheduled job without a persisted ready state or flag", () => {
    expect(resolvePickupStatus({ status: "scheduled", orderNumber: "ORD-123" })).toBe("scheduled");
  });

  it("searches and displays order references from nested API records", () => {
    expect(pickupOrderNumber({ order: { order_number: "ORD-123" } })).toBe("ORD-123");
  });

  it("collapses duplicate jobs for the same order, farm, and product despite different fulfillment IDs", () => {
    const first = {
      orderNumber: "ORD-123",
      eventFulfillmentId: "event-a",
      incomingStockId: "incoming-a",
      farmerId: "farmer-a",
      productId: "product-a",
      productName: "Brinjal",
    };
    const duplicate = {
      ...first,
      eventFulfillmentId: "event-b",
      incomingStockId: "incoming-b",
    };

    expect(pickupJobIdentity(first)).toBe(pickupJobIdentity(duplicate));
  });

  it("keeps the same order and product separate for different farms", () => {
    const first = {
      orderNumber: "ORD-123",
      farmerId: "farmer-a",
      productId: "product-a",
    };

    expect(pickupJobIdentity(first)).not.toBe(
      pickupJobIdentity({ ...first, farmerId: "farmer-b" }),
    );
  });

  it("keeps unfamiliar non-cancelled statuses visible for review", () => {
    expect(isPickupRouteJobVisible({ status: "awaiting_pickup_review" })).toBe(true);
    expect(isPickupRouteJobVisible({ status: "cancelled" })).toBe(false);
  });
});
