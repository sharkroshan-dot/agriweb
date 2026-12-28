import { getWarehouseDispatchStage } from "./warehouse-dispatch-stage";

describe("getWarehouseDispatchStage", () => {
  it("uses verified packing status instead of the pending outgoing-stock status", () => {
    expect(
      getWarehouseDispatchStage({
        status: "pending",
        packingStatus: "ready_for_dispatch",
      }),
    ).toBe("To Dispatch");
  });

  it("treats a verified packing task as ready for dispatch", () => {
    expect(getWarehouseDispatchStage({ status: "pending", packingVerified: true })).toBe(
      "To Dispatch",
    );
  });

  it("preserves dispatched and delivered stages over packing status", () => {
    expect(
      getWarehouseDispatchStage({
        status: "dispatched",
        packingStatus: "ready_for_dispatch",
      }),
    ).toBe("In Transfer");
    expect(
      getWarehouseDispatchStage({
        status: "delivered",
        packingStatus: "ready_for_dispatch",
      }),
    ).toBe("Delivered");
  });
});
