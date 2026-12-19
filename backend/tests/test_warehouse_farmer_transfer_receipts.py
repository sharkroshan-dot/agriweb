from unittest.mock import AsyncMock

import pytest
from bson import ObjectId

from app.api.v1.warehouse import _farmer_fulfillment_receipt_summary
from app.services import logistics_routing_service


def test_complete_receipt_is_not_blocked_by_duplicate_arrival_placeholder():
    order = {"items": [{"productId": "brinjal-id", "quantity": 1}]}
    received = {
        "productId": "brinjal-id",
        "status": "received",
        "quantity": 1,
        "quantityReceived": 1,
        "qualityCheck": "passed",
        "collectionId": "arrived-collection",
    }
    stale_arrival = {
        "productId": "brinjal-id",
        "status": "arrived_at_destination",
        "quantity": 1,
    }

    summary = _farmer_fulfillment_receipt_summary(order, [stale_arrival, received])

    assert summary == {"receipts": [received], "quantity": 1}


def test_duplicate_placeholder_does_not_cover_an_unreceived_order_quantity():
    order = {"items": [{"productId": "brinjal-id", "quantity": 2}]}
    received = {
        "productId": "brinjal-id",
        "status": "received",
        "quantity": 1,
        "quantityReceived": 1,
        "qualityCheck": "passed",
    }
    stale_arrival = {
        "productId": "brinjal-id",
        "status": "arrived_at_destination",
        "quantity": 1,
    }

    assert _farmer_fulfillment_receipt_summary(order, [received, stale_arrival]) is None


def test_receipt_summary_requires_every_distinct_order_item():
    order = {
        "items": [
            {"productId": "brinjal-id", "quantity": 1},
            {"productId": "tomato-id", "quantity": 2},
        ],
    }
    received = [{
        "productId": "brinjal-id",
        "status": "received",
        "quantity": 1,
        "quantityReceived": 1,
        "qualityCheck": "passed",
    }]

    assert _farmer_fulfillment_receipt_summary(order, received) is None


@pytest.mark.asyncio
async def test_route_setup_reuses_existing_receipt_when_product_id_types_differ(monkeypatch):
    order_id = ObjectId()
    warehouse_id = ObjectId()
    product_id = ObjectId()
    existing_row = {
        "_id": ObjectId(),
        "orderId": order_id,
        "warehouseId": warehouse_id,
        "productId": product_id,
        "variantId": None,
        "sourceMode": "farmer_fulfillment_transfer",
    }

    class IncomingCursor:
        async def to_list(self, length):
            return [existing_row]

    class IncomingCollection:
        def find(self, query):
            self.query = query
            return IncomingCursor()

        async def insert_one(self, document):
            raise AssertionError("A duplicate incoming row must not be inserted")

    incoming_collection = IncomingCollection()
    ensure_collection_job = AsyncMock()
    monkeypatch.setattr(
        logistics_routing_service.MongoDB,
        "get_collection",
        lambda _: incoming_collection,
    )
    monkeypatch.setattr(logistics_routing_service, "ensure_collection_job", ensure_collection_job)

    await logistics_routing_service._create_standard_farmer_pickup(
        {
            "_id": order_id,
            "items": [{"productId": str(product_id), "quantity": 1}],
        },
        {"_id": warehouse_id},
        {},
    )

    assert incoming_collection.query["orderId"]["$in"] == [order_id, str(order_id)]
    ensure_collection_job.assert_not_awaited()
