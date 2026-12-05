import pytest
from bson import ObjectId

from app.repositories.outgoing_stock_repository import outgoing_stock_repository


@pytest.mark.asyncio
async def test_get_by_order_id_finds_string_ids_and_scopes_warehouse(monkeypatch):
    order_id = str(ObjectId())
    product_id = str(ObjectId())
    warehouse_id = str(ObjectId())
    existing = {
        "_id": ObjectId(),
        "orderId": order_id,
        "productId": product_id,
        "variantId": None,
        "warehouseId": warehouse_id,
    }

    async def find_one(query):
        def matches(field, value):
            condition = query[field]
            return value in condition["$in"] if isinstance(condition, dict) else value == condition

        fields = ("orderId", "productId", "variantId", "warehouseId")
        return existing if all(matches(field, existing[field]) for field in fields) else None

    monkeypatch.setattr(outgoing_stock_repository, "find_one", find_one)

    result = await outgoing_stock_repository.get_by_order_id(
        order_id, product_id, warehouse_id=warehouse_id
    )

    assert result == existing
