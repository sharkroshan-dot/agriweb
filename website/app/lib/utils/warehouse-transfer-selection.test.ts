import {
  buildTransferSelectionRows,
  transferWarehouseGroupKey,
} from "./warehouse-transfer-selection";

describe("warehouse transfer selection", () => {
  it("keeps every uniquely selected order in the frozen dialog selection", () => {
    const selectedIds = [
      "warehouse:order-1",
      "warehouse:order-2",
      "farmer:order-3",
      "farmer:order-4",
    ];
    const latestRows = selectedIds.map((key) => {
      const [source, id] = key.split(":");
      return { source, id, orderId: id };
    });

    expect(buildTransferSelectionRows(selectedIds, latestRows, {})).toHaveLength(4);
  });

  it("groups orders by the resolved warehouse record instead of display district", () => {
    expect(transferWarehouseGroupKey({
      destinationWarehouseId: "warehouse-a",
      destinationWarehouseName: "Warehouse of Perambalur",
      destinationWarehouseDistrict: "Perambalur",
    })).toBe("warehouse:warehouse-a");
  });
});
