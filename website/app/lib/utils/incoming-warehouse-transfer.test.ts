import { isIncomingFromOtherWarehouse } from "./incoming-warehouse-transfer";

describe("isIncomingFromOtherWarehouse", () => {
  it("recognizes incoming records created for warehouse transfers", () => {
    expect(isIncomingFromOtherWarehouse({
      sourceMode: "warehouse_to_warehouse_transfer",
    })).toBe(true);
    expect(isIncomingFromOtherWarehouse({
      warehouseTransferId: "transfer-id",
    })).toBe(true);
  });

  it("does not classify ordinary warehouse fulfillment as an inbound transfer", () => {
    expect(isIncomingFromOtherWarehouse({
      sourceMode: "warehouse_fulfillment_bulk",
      fulfillmentMethod: "warehouse",
    })).toBe(false);
  });
});
