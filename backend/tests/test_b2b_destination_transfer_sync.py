from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId

from app.api.v1.warehouse import _sync_b2b_orders_after_destination_transfer_receipt
from app.services.database import MongoDB


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, length):
        return self.rows[:length]


class FakeIncomingCollection:
    def __init__(self, rows=None):
        self.rows = rows or []

    def find(self, query):
        return FakeCursor(self.rows)


class FakeB2BCollection:
    def __init__(self, orders):
        self.orders = {str(order["_id"]): dict(order) for order in orders}
        self.updates = []

    async def find_one(self, query):
        object_id = query.get("_id")
        if isinstance(object_id, dict):
            object_id = next(iter(object_id.get("$in", [])), None)
        return self.orders.get(str(object_id))

    async def update_one(self, query, update):
        order_id = str(query["_id"])
        if order_id not in self.orders:
            return SimpleNamespace(modified_count=0)
        self.orders[order_id].update(update.get("$set") or {})
        self.updates.append((order_id, update.get("$set") or {}))
        return SimpleNamespace(modified_count=1)


@pytest.mark.asyncio
async def test_destination_receipt_moves_linked_b2b_order_to_destination_workspace(monkeypatch):
    order_id = ObjectId()
    source_id = ObjectId()
    destination_id = ObjectId()
    now = datetime(2026, 12, 21, 10, 0)
    b2b_order = {
        "_id": order_id,
        "status": "transfer_in_transit",
        "sourceWarehouseId": source_id,
        "destinationWarehouseId": destination_id,
        "fulfillmentRoute": "long_distance",
        "statusHistory": [],
    }
    incoming = FakeIncomingCollection([])
    b2b = FakeB2BCollection([b2b_order])
    monkeypatch.setattr(
        MongoDB,
        "get_collection",
        lambda name: incoming if name == "incoming_stock" else b2b,
    )

    changed = await _sync_b2b_orders_after_destination_transfer_receipt(
        str(order_id),
        {"_id": destination_id, "name": "Destination Warehouse"},
        {"orderId": order_id, "sourceWarehouseId": source_id},
        {"_id": ObjectId(), "role": "warehouse"},
        now,
    )

    updated = b2b.orders[str(order_id)]
    assert changed == 1
    assert updated["status"] == "destination_warehouse_received"
    assert updated["transferStatus"] == "destination_warehouse_received"
    assert updated["warehouseFulfillmentStage"] == "destination_warehouse_received"
    assert str(updated["sourceWarehouseId"]) == str(source_id)
    assert str(updated["destinationWarehouseId"]) == str(destination_id)
    assert updated["currentWarehouseRole"] == "destination"
    assert updated["currentWarehouseName"] == "Destination Warehouse"
    assert updated["destinationWarehouseReceivedAt"] == now
    # Receipt is not a quality approval: do not invent a passed QC result.
    assert "destinationQualityCheck" not in updated
    assert updated["statusHistory"][-1]["action"] == "destination_warehouse_received"


@pytest.mark.asyncio
async def test_destination_receipt_uses_b2b_order_id_from_incoming_stock_link(monkeypatch):
    transfer_order_id = ObjectId()
    b2b_order_id = ObjectId()
    destination_id = ObjectId()
    now = datetime(2026, 12, 21, 11, 0)
    b2b_order = {
        "_id": b2b_order_id,
        "status": "transfer_in_transit",
        "destinationWarehouseId": destination_id,
        "statusHistory": [],
    }
    incoming = FakeIncomingCollection([{
        "orderId": transfer_order_id,
        "b2bOrderId": b2b_order_id,
        "warehouseId": destination_id,
        "status": "received",
        "sourceMode": "warehouse_to_warehouse_transfer",
    }])
    b2b = FakeB2BCollection([b2b_order])
    monkeypatch.setattr(
        MongoDB,
        "get_collection",
        lambda name: incoming if name == "incoming_stock" else b2b,
    )

    changed = await _sync_b2b_orders_after_destination_transfer_receipt(
        str(transfer_order_id),
        {"_id": destination_id, "name": "Destination Warehouse"},
        {"orderId": transfer_order_id},
        {"_id": ObjectId(), "role": "warehouse"},
        now,
    )

    assert changed == 1
    assert b2b.orders[str(b2b_order_id)]["status"] == "destination_warehouse_received"


@pytest.mark.asyncio
async def test_destination_receipt_does_not_roll_back_final_delivery_or_wrong_destination(monkeypatch):
    order_id = ObjectId()
    destination_id = ObjectId()
    wrong_destination_id = ObjectId()
    now = datetime(2026, 12, 21, 12, 0)
    final_delivery = {
        "_id": order_id,
        "status": "in_transit",
        "destinationWarehouseId": destination_id,
    }
    wrong_destination = {
        "_id": ObjectId(),
        "status": "transfer_in_transit",
        "destinationWarehouseId": wrong_destination_id,
    }
    incoming = FakeIncomingCollection([])
    b2b = FakeB2BCollection([final_delivery, wrong_destination])
    monkeypatch.setattr(
        MongoDB,
        "get_collection",
        lambda name: incoming if name == "incoming_stock" else b2b,
    )

    changed = await _sync_b2b_orders_after_destination_transfer_receipt(
        str(order_id),
        {"_id": destination_id, "name": "Destination Warehouse"},
        {"orderId": order_id},
        {"_id": ObjectId(), "role": "warehouse"},
        now,
    )

    assert changed == 0
    assert b2b.orders[str(order_id)]["status"] == "in_transit"
    assert not b2b.updates
