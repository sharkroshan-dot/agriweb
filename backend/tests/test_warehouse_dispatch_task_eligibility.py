from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId
from fastapi import HTTPException

from app.api.v1 import warehouse as warehouse_api
from app.api.v1.warehouse import (
    WarehouseRouteCorrectionRequest,
    _is_outgoing_transfer_ready,
    _is_explicit_warehouse_fulfillment,
    _is_warehouse_dispatch_task,
    _dispatch_row_identifier,
    _incoming_indicates_warehouse_fulfillment,
    _address_fields,
    _normalized_transfer_statuses,
    _preferred_transfer_status,
    _packing_task_fully_dispatched,
    _reconcile_dispatched_packing_tasks,
    _is_farmer_fulfillment_transfer_order,
    _is_farmer_inter_district_transfer_order,
    _get_farmer_fulfillment_incoming_rows,
)
from app.repositories.order_repository import order_repository
from app.repositories.outgoing_stock_repository import outgoing_stock_repository
from app.services import warehouse_service
from app.services.warehouse_service import WarehouseService


def test_legacy_order_with_matching_warehouse_packing_task_is_dispatchable():
    order_id = ObjectId()
    warehouse_id = ObjectId()
    order = {"_id": order_id}
    task = {"orderId": order_id, "warehouseId": warehouse_id}

    assert _is_warehouse_dispatch_task(order, task, str(warehouse_id))


def test_farmer_transfer_order_recognizes_current_and_legacy_markers():
    assert _is_farmer_fulfillment_transfer_order({
        "logisticsMode": "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner",
    })
    assert _is_farmer_fulfillment_transfer_order({
        "fulfillmentMethod": "farmer_fulfillment",
        "logisticsMode": "",
    })
    assert _is_farmer_fulfillment_transfer_order({
        "sourceMode": "farmer_fulfillment_transfer",
    })
    assert _is_farmer_fulfillment_transfer_order({
        "farmerId": str(ObjectId()),
    })
    assert not _is_farmer_fulfillment_transfer_order({
        "fulfillmentMethod": "warehouse",
        "logisticsMode": "warehouse_to_destination_warehouse",
    })


def test_farmer_inter_district_transfer_recognizes_legacy_route_fields():
    assert _is_farmer_inter_district_transfer_order({
        "fulfillmentMethod": "farmer_fulfillment",
        "routeCategory": "inter-district",
    })
    assert _is_farmer_inter_district_transfer_order({
        "farmerId": str(ObjectId()),
        "logisticsMode": "farmer_to_source_warehouse_to_destination_warehouse",
    })
    assert not _is_farmer_inter_district_transfer_order({
        "fulfillmentMethod": "farmer_fulfillment",
        "routeCategory": "same_district",
    })


def test_farmer_inter_district_transfer_uses_packed_receipt_for_legacy_order():
    legacy_order = {
        "sourceWarehouseId": str(ObjectId()),
        "destinationWarehouseId": str(ObjectId()),
    }

    assert _is_farmer_inter_district_transfer_order(legacy_order, has_farmer_receipt=True)
    assert not _is_farmer_inter_district_transfer_order(legacy_order)
    assert not _is_farmer_inter_district_transfer_order(
        {**legacy_order, "destinationWarehouseId": legacy_order["sourceWarehouseId"]},
        has_farmer_receipt=True,
    )


@pytest.mark.asyncio
async def test_farmer_receipt_resolves_collection_linked_by_legacy_order_number(monkeypatch):
    order_id = str(ObjectId())
    warehouse_id = str(ObjectId())
    collection_id = ObjectId()
    order_number = "ORD-LEGACY-123"
    collection = {
        "_id": collection_id,
        "orderNumber": order_number,
        "warehouseId": ObjectId(warehouse_id),
        "collectionType": "packed_orders_transfer",
        "deletedAt": None,
    }
    receipt = {
        "_id": ObjectId(),
        "warehouseId": ObjectId(warehouse_id),
        "orderNumber": order_number,
        "collectionId": collection_id,
        "status": "received",
    }
    monkeypatch.setattr(
        warehouse_api.warehouse_collection_repository,
        "get_by_order",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        warehouse_api.warehouse_collection_repository,
        "find_many",
        AsyncMock(return_value=[collection]),
    )
    find_receipts = AsyncMock(return_value=[receipt])
    monkeypatch.setattr(warehouse_api.incoming_stock_repository, "find_many", find_receipts)

    rows = await _get_farmer_fulfillment_incoming_rows(
        {"_id": ObjectId(order_id), "orderNumber": order_number},
        warehouse_id,
    )

    assert rows == [receipt]
    assert any("collectionId" in clause for clause in find_receipts.await_args.args[0]["$and"][2]["$or"])


@pytest.mark.parametrize(
    "status",
    [
        "pending",
        "packed",
        "verified",
        "ready_for_dispatch",
        "ready for dispatch",
        "ready-to-dispatch",
        "quality_approved",
        "qc_passed",
        "to_route",
        "ready_for_transfer",
        "ready for transfer",
        "received_transfer",
        "stored",
        "consolidated",
        "consolidation_portions_received",
        "packing_complete",
        "packing_completed",
        "dispatched",
    ],
)
def test_transfer_readiness_accepts_packed_status_variants(status):
    assert _is_outgoing_transfer_ready({"status": status})


@pytest.mark.parametrize(
    "status",
    [
        "in_transit",
        "arrived_at_destination",
        "destination_warehouse_arrived_pending_receipt",
        "received",
        "received_at_destination",
        "destination_warehouse_received",
        "cancelled",
    ],
)
def test_transfer_readiness_rejects_started_or_terminal_statuses(status):
    assert not _is_outgoing_transfer_ready({"status": status})


def test_transfer_statuses_keep_arrival_when_transfer_status_is_stale():
    transfer_leg = {"transferStatus": "destination_warehouse_transfer_assigned"}
    outgoing = {
        "transferStatus": "destination_warehouse_transfer_assigned",
        "status": "arrived_at_destination",
    }
    statuses = _normalized_transfer_statuses(
        transfer_leg,
        outgoing,
    )

    assert "destination_warehouse_transfer_assigned" in statuses
    assert "arrived_at_destination" in statuses
    assert _preferred_transfer_status(transfer_leg, outgoing) == "arrived_at_destination"


def test_transfer_status_resolution_prefers_receipt_over_arrival():
    assert _preferred_transfer_status(
        {"transferStatus": "arrived_at_destination"},
        {"destinationTransferStatus": "received_at_destination"},
    ) == "received_at_destination"


def test_warehouse_dispatch_task_rejects_non_warehouse_orders():
    order_id = ObjectId()
    warehouse_id = ObjectId()
    order = {"_id": order_id, "fulfillmentMethod": "farmer_fulfillment"}
    task = {"orderId": order_id, "warehouseId": warehouse_id}

    assert not _is_warehouse_dispatch_task(order, task, str(warehouse_id))


@pytest.mark.parametrize(
    "method",
    [
        "warehouse",
        "warehouse_fulfillment",
        "warehouse-fulfillment",
        "warehouse_fulfillment_bulk",
        "Warehouse Fulfillment Bulk",
    ],
)
def test_explicit_warehouse_fulfillment_aliases_are_not_farmer_transfers(method):
    assert _is_explicit_warehouse_fulfillment(method)


def test_farmer_fulfillment_is_not_classified_as_warehouse_fulfillment():
    assert not _is_explicit_warehouse_fulfillment("farmer_fulfillment")


def test_dispatch_row_identifier_prefers_persisted_database_id():
    database_id = ObjectId()
    assert _dispatch_row_identifier({"_id": database_id, "id": "display-id"}) == str(database_id)


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ({"id": "synthetic-id"}, "synthetic-id"),
        ({"orderId": "order-id"}, "order-id"),
    ],
)
def test_dispatch_row_identifier_supports_synthetic_rows(row, expected):
    assert _dispatch_row_identifier(row) == expected


def test_dispatch_address_fields_promotes_nested_address_values():
    assert _address_fields({
        "address": {
            "district": "Destination District",
            "city": "Destination City",
            "location": {"coordinates": [76.9, 11.0]},
        },
        "contactName": "Customer",
    }) == {
        "address": {
            "district": "Destination District",
            "city": "Destination City",
            "location": {"coordinates": [76.9, 11.0]},
        },
        "district": "Destination District",
        "city": "Destination City",
        "location": {"coordinates": [76.9, 11.0]},
        "contactName": "Customer",
    }


@pytest.mark.parametrize(
    "field",
    ["fulfillmentMethod", "fulfillmentType", "fulfillment_type", "shipmentType", "sourceMode"],
)
def test_warehouse_incoming_metadata_excludes_order_from_farmer_transfer_feed(field):
    assert _incoming_indicates_warehouse_fulfillment(
        {field: "warehouse_fulfillment_bulk"},
        None,
    )


def test_collection_job_warehouse_metadata_excludes_order_from_farmer_transfer_feed():
    assert _incoming_indicates_warehouse_fulfillment(
        {},
        {"sourceMode": "Warehouse Fulfillment Bulk"},
    )


def test_warehouse_dispatch_task_rejects_farmer_transfer_workflow_without_method():
    order_id = ObjectId()
    warehouse_id = ObjectId()
    order = {
        "_id": order_id,
        "logisticsMode": "farmer_to_warehouse_to_local_hub_to_delivery_partner",
    }
    task = {"orderId": order_id, "warehouseId": warehouse_id}

    assert not _is_warehouse_dispatch_task(order, task, str(warehouse_id))


def test_warehouse_dispatch_task_requires_matching_order_and_warehouse():
    order_id = ObjectId()
    warehouse_id = ObjectId()
    other_warehouse_id = ObjectId()
    order = {"_id": order_id, "fulfillmentMethod": "warehouse"}

    assert not _is_warehouse_dispatch_task(
        order,
        {"orderId": ObjectId(), "warehouseId": warehouse_id},
        str(warehouse_id),
    )
    assert not _is_warehouse_dispatch_task(
        order,
        {"orderId": order_id, "warehouseId": other_warehouse_id},
        str(warehouse_id),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("collection_matches_warehouse", [True, False])
async def test_route_correction_checks_string_linked_collection_assignment(
    monkeypatch, collection_matches_warehouse,
):
    order_id = str(ObjectId())
    warehouse_id = str(ObjectId())
    collection_warehouse_id = warehouse_id if collection_matches_warehouse else str(ObjectId())
    order = {
        "_id": ObjectId(order_id),
        "fulfillmentMethod": "farmer",
        "deliveryAddress": {"addressLine1": "Old address"},
    }
    collection = {
        "_id": ObjectId(),
        "orderId": order_id,
        "warehouseId": collection_warehouse_id,
        "deletedAt": None,
    }
    update_one = AsyncMock(return_value=SimpleNamespace(matched_count=1))
    monkeypatch.setattr(
        warehouse_api.WarehouseService,
        "get_warehouse_by_manager",
        AsyncMock(return_value={"_id": ObjectId(warehouse_id), "district": "Tiruchirappalli"}),
    )
    monkeypatch.setattr(warehouse_api.order_repository, "get_by_id", AsyncMock(return_value=order))
    monkeypatch.setattr(
        warehouse_api.order_repository,
        "_collection",
        SimpleNamespace(update_one=update_one),
    )
    monkeypatch.setattr(
        warehouse_api.warehouse_collection_repository,
        "find_many",
        AsyncMock(return_value=[collection]),
    )
    monkeypatch.setattr(warehouse_api.incoming_stock_repository, "find_many", AsyncMock(return_value=[]))

    class EmptyCollection:
        async def find_one(self, *_args, **_kwargs):
            return None

    monkeypatch.setattr(warehouse_api.MongoDB, "get_collection", lambda _name: EmptyCollection())

    request = WarehouseRouteCorrectionRequest(
        deliveryAddress="12 Market Street",
        deliveryLocality="Lalgudi",
        deliveryDistrict="Tiruchirappalli",
    )
    if collection_matches_warehouse:
        response = await warehouse_api.correct_order_route_details(
            order_id,
            request,
            current_user={"_id": str(ObjectId()), "role": "warehouse"},
        )
        assert response["success"] is True
        assert update_one.await_args.args[1]["$set"]["deliveryAddress"]["locality"] == "Lalgudi"
    else:
        with pytest.raises(HTTPException) as exc_info:
            await warehouse_api.correct_order_route_details(
                order_id,
                request,
                current_user={"_id": str(ObjectId()), "role": "warehouse"},
            )
        assert exc_info.value.status_code == 403
        update_one.assert_not_awaited()


@pytest.mark.asyncio
async def test_inter_district_dispatch_finds_outgoing_rows_with_string_references(monkeypatch):
    order_id = str(ObjectId())
    warehouse_id = str(ObjectId())
    outgoing_id = str(ObjectId())
    outgoing = {
        "_id": ObjectId(outgoing_id),
        "orderId": order_id,
        "warehouseId": warehouse_id,
        "quantity": 2,
        "status": "pending",
    }

    monkeypatch.setattr(
        warehouse_api.WarehouseService,
        "get_warehouse_by_manager",
        AsyncMock(return_value={"_id": ObjectId(warehouse_id)}),
    )
    monkeypatch.setattr(
        warehouse_api.outgoing_stock_repository,
        "get_by_id",
        AsyncMock(return_value=outgoing),
    )
    monkeypatch.setattr(
        warehouse_api.order_repository,
        "get_by_id",
        AsyncMock(return_value={
            "_id": ObjectId(order_id),
            "warehouseId": ObjectId(warehouse_id),
            "fulfillmentMethod": "warehouse",
            "deliveryAddress": {"district": "Destination"},
        }),
    )
    async def find_outgoing(query, **_kwargs):
        order_values = query["orderId"]["$in"]
        warehouse_values = query["warehouseId"]["$in"]
        if order_id in order_values and warehouse_id in warehouse_values:
            return [outgoing]
        return []

    find_many = AsyncMock(side_effect=find_outgoing)
    monkeypatch.setattr(warehouse_api.outgoing_stock_repository, "find_many", find_many)
    monkeypatch.setattr(
        warehouse_api,
        "warehouse_fulfillment_check",
        AsyncMock(return_value={"data": {"readyForDispatch": True}}),
    )
    monkeypatch.setattr(
        warehouse_api,
        "warehouse_for_district",
        AsyncMock(return_value=None),
    )

    with pytest.raises(HTTPException) as exc_info:
        await warehouse_api.dispatch_ordinary_inter_district_order(
            outgoing_id,
            current_user={"_id": str(ObjectId()), "role": "warehouse"},
        )

    query = find_many.await_args.args[0]
    assert order_id in query["orderId"]["$in"]
    assert ObjectId(order_id) in query["orderId"]["$in"]
    assert warehouse_id in query["warehouseId"]["$in"]
    assert ObjectId(warehouse_id) in query["warehouseId"]["$in"]
    assert str(exc_info.value.detail).startswith("No eligible active warehouse")


@pytest.mark.asyncio
async def test_dispatching_outgoing_line_persists_dispatch_timestamp(monkeypatch):
    order_id = ObjectId()
    warehouse_id = ObjectId()
    outgoing_id = str(ObjectId())
    outgoing = {
        "_id": ObjectId(outgoing_id),
        "orderId": order_id,
        "warehouseId": warehouse_id,
        "productId": ObjectId(),
        "quantity": 1,
        "status": "pending",
        "deliveryPartnerRoute": "long_distance",
    }
    order = {
        "_id": order_id,
        "fulfillmentMethod": "warehouse",
        "warehouseFulfillmentStage": "delivery_decision",
        "orderStatus": "processing",
    }
    update_status = AsyncMock(return_value=True)
    monkeypatch.setattr(outgoing_stock_repository, "get_by_id", AsyncMock(return_value=outgoing))
    monkeypatch.setattr(outgoing_stock_repository, "update_status", update_status)
    monkeypatch.setattr(order_repository, "get_by_id", AsyncMock(return_value=order))
    monkeypatch.setattr(order_repository, "update", AsyncMock(return_value=True))
    monkeypatch.setattr(warehouse_service.warehouse_stock_repository, "release_stock", AsyncMock())
    monkeypatch.setattr(warehouse_service.warehouse_repository, "sync_capacity_usage", AsyncMock())
    monkeypatch.setattr(warehouse_service.NotificationService, "send_order_workflow_update", AsyncMock())

    await WarehouseService.update_outgoing_status(
        outgoing_id,
        "dispatched",
        str(warehouse_id),
        {"notes": "Transfer partner assigned"},
    )

    persisted_status_data = update_status.await_args.args[2]
    assert persisted_status_data["notes"] == "Transfer partner assigned"
    assert persisted_status_data["dispatchedAt"] is not None


def test_packing_task_is_dispatched_only_when_every_packed_line_was_dispatched():
    task = {
        "packingItems": [
            {"productId": "product-a", "variantId": None, "packedQuantity": 2},
            {"productId": "product-b", "variantId": "variant-b", "packedQuantity": 1},
        ]
    }

    assert _packing_task_fully_dispatched(task, [
        {"productId": "product-a", "quantity": 2, "status": "dispatched"},
        {"productId": "product-b", "variantId": "variant-b", "quantity": 1, "status": "dispatched"},
    ])
    assert not _packing_task_fully_dispatched(task, [
        {"productId": "product-a", "quantity": 2, "status": "dispatched"},
        {"productId": "product-b", "variantId": "variant-b", "quantity": 1, "status": "pending"},
    ])
    assert not _packing_task_fully_dispatched(task, [
        {"productId": "product-a", "quantity": 2, "status": "dispatched"},
    ])


@pytest.mark.asyncio
async def test_outgoing_refresh_reconciles_fully_dispatched_packing_task(monkeypatch):
    order_id = ObjectId()
    warehouse_id = ObjectId()
    task = {
        "_id": ObjectId(),
        "orderId": order_id,
        "warehouseId": warehouse_id,
        "status": "ready_for_dispatch",
        "packingItems": [
            {"productId": "product-a", "packedQuantity": 2},
        ],
    }
    outgoing = [
        {"productId": "product-a", "quantity": 2, "status": "dispatched"},
    ]
    update_task = AsyncMock(return_value=True)
    monkeypatch.setattr(warehouse_api.order_repository, "get_by_id", AsyncMock(return_value={"_id": order_id}))
    monkeypatch.setattr(warehouse_api.warehouse_packing_repository, "get_by_order_all", AsyncMock(return_value=[task]))
    monkeypatch.setattr(warehouse_api.outgoing_stock_repository, "find_many", AsyncMock(return_value=outgoing))
    monkeypatch.setattr(warehouse_api.warehouse_packing_repository, "update_task", update_task)

    await _reconcile_dispatched_packing_tasks(str(warehouse_id), [str(order_id)])

    update_task.assert_awaited_once()
    assert update_task.await_args.args[1]["status"] == "dispatched"


@pytest.mark.asyncio
async def test_outgoing_refresh_keeps_packing_task_ready_if_any_line_is_not_dispatched(monkeypatch):
    order_id = ObjectId()
    warehouse_id = ObjectId()
    task = {
        "_id": ObjectId(),
        "orderId": order_id,
        "warehouseId": warehouse_id,
        "status": "ready_for_dispatch",
        "packingItems": [
            {"productId": "product-a", "packedQuantity": 2},
        ],
    }
    update_task = AsyncMock(return_value=True)
    monkeypatch.setattr(warehouse_api.order_repository, "get_by_id", AsyncMock(return_value={"_id": order_id}))
    monkeypatch.setattr(warehouse_api.warehouse_packing_repository, "get_by_order_all", AsyncMock(return_value=[task]))
    monkeypatch.setattr(warehouse_api.outgoing_stock_repository, "find_many", AsyncMock(return_value=[
        {"productId": "product-a", "quantity": 2, "status": "pending"},
    ]))
    monkeypatch.setattr(warehouse_api.warehouse_packing_repository, "update_task", update_task)

    await _reconcile_dispatched_packing_tasks(str(warehouse_id), [str(order_id)])

    update_task.assert_not_awaited()
