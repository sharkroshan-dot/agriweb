import { destinationLegStatus } from "./warehouse-transfer-status";

describe("destinationLegStatus", () => {
  it("uses arrived status when older transfer fields still say assigned", () => {
    expect(destinationLegStatus({
      destinationTransferStatus: "destination_warehouse_transfer_assigned",
      status: "arrived_at_destination",
    })).toBe("arrived_at_destination");
    expect(destinationLegStatus({
      destinationTransferStatus: "destination_warehouse_transfer_assigned",
      outgoingTransferStatuses: ["arrived_at_destination"],
    })).toBe("arrived_at_destination");
  });

  it("prefers receipt over stale arrival and assignment states", () => {
    expect(destinationLegStatus({
      transferStatus: "destination_warehouse_transfer_assigned",
      status: "arrived_at_destination",
      outgoingTransferStatuses: ["received_at_destination"],
    })).toBe("received_at_destination");
  });

  it("recognizes pending destination receipt over a stale incoming in-transit status", () => {
    expect(destinationLegStatus({
      transferStatus: "destination_warehouse_arrived_pending_receipt",
      status: "in_transit",
    })).toBe("arrived_at_destination");
  });
});
