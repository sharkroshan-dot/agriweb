from unittest.mock import AsyncMock

import pytest
from bson import ObjectId

from app.api.v1 import warehouse as warehouse_api
from app.api.v1.warehouse import (
    _is_warehouse_dispatch_task,
    _packing_task_fully_dispatched,
    _reconcile_dispatched_packing_tasks,
)


def test_legacy_order_with_matching_warehouse_packing_task_is_dispatchable():
    order_id = ObjectId()
    warehouse_id = ObjectId()
    order = {"_id": order_id}
    task = {"orderId": order_id, "warehouseId": warehouse_id}

    assert _is_warehouse_dispatch_task(order, task, str(warehouse_id))


def test_warehouse_dispatch_task_rejects_non_warehouse_orders():
    order_id = ObjectId()
    warehouse_id = ObjectId()
    order = {"_id": order_id, "fulfillmentMethod": "farmer_fulfillment"}
    task = {"orderId": order_id, "warehouseId": warehouse_id}

    assert not _is_warehouse_dispatch_task(order, task, str(warehouse_id))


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
