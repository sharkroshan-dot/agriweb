import { isFarmerPackedIncoming, requiresIncomingQualityCheck } from "./incoming-fulfillment";

describe("incoming fulfillment classification", () => {
  it.each(["warehouse", "Warehouse Fulfillment", "warehouse_fulfillment", "warehouse-fulfillment-bulk"])(
    "requires QC for warehouse fulfillment type %s",
    (fulfillmentMethod) => {
      expect(requiresIncomingQualityCheck({ fulfillmentMethod })).toBe(true);
      expect(isFarmerPackedIncoming({ fulfillmentMethod })).toBe(false);
    }
  );

  it("does not require destination QC for farmer-packed fulfillment", () => {
    expect(requiresIncomingQualityCheck({
      fulfillmentMethod: "farmer_fulfillment",
      packingRequired: false,
    })).toBe(false);
    expect(isFarmerPackedIncoming({
      fulfillmentMethod: "farmer_fulfillment",
      packingRequired: false,
    })).toBe(true);
  });

  it("does not require repacking or destination QC for an inter-warehouse transfer", () => {
    expect(requiresIncomingQualityCheck({
      sourceMode: "warehouse_to_warehouse_transfer",
      packingRequired: true,
    })).toBe(false);
  });

  it("does not require warehouse QC for event fulfillment transfers", () => {
    expect(requiresIncomingQualityCheck({
      fulfillmentMethod: "event_fulfillment_transfer",
    })).toBe(false);
  });

  it("treats ambiguous incoming stock conservatively as requiring QC", () => {
    expect(requiresIncomingQualityCheck({ orderId: "order-1", pickupRouteId: "route-1" })).toBe(true);
    expect(isFarmerPackedIncoming({ orderId: "order-1", pickupRouteId: "route-1" })).toBe(false);
  });
});
