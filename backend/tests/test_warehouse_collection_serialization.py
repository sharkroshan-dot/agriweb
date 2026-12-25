from unittest.mock import AsyncMock

import pytest
from bson import ObjectId

from app.repositories.warehouse_collection_repository import WarehouseCollectionRepository
from app.services.warehouse_collection_service import (
    _serialize_mongo_values,
    farmer_collection_district,
    source_warehouse_assignment,
    warehouse_covers_farm_district,
    warehouse_collection_districts,
)


@pytest.mark.asyncio
async def test_collection_lookup_matches_object_id_and_string_order_references(monkeypatch):
    repository = WarehouseCollectionRepository()
    order_id = str(ObjectId())
    find_many = AsyncMock(return_value=[])
    monkeypatch.setattr(repository, "find_many", find_many)

    await repository.get_by_order(order_id)

    query = find_many.await_args.args[0]
    assert query["orderId"]["$in"] == [ObjectId(order_id), order_id]


def test_serialize_mongo_values_converts_nested_object_ids():
    nested_id = ObjectId()
    root_id = ObjectId()

    payload = {
        "_id": root_id,
        "pickupLocation": {
            "locationId": nested_id,
            "coordinates": [1.0, 2.0],
        },
        "metadata": (
            {"relatedIds": [nested_id]},
        ),
    }

    result = _serialize_mongo_values(payload)

    assert result["_id"] == str(root_id)
    assert result["pickupLocation"]["locationId"] == str(nested_id)
    assert result["pickupLocation"]["coordinates"] == [1.0, 2.0]
    assert result["metadata"][0]["relatedIds"] == [str(nested_id)]
    assert isinstance(result["metadata"], list)


def test_explicit_farm_collection_districts_override_settings_location():
    warehouse = {
        "farmCollectionDistricts": ["Perambalur"],
        "address": {"city": "Krishnagiri"},
    }

    assert warehouse_collection_districts(warehouse) == {"perambalur"}


def test_settings_city_is_fallback_when_farm_collection_districts_are_empty():
    warehouse = {
        "farmCollectionDistricts": [],
        "address": {"city": "Trichirapalli"},
    }

    assert warehouse_collection_districts(warehouse) == {"tiruchirappalli"}


def test_manachanallur_farm_location_matches_tiruchirappalli_coverage():
    profile = {"farmCity": "Manachanallur"}

    assert farmer_collection_district(profile, {}, {"tiruchirappalli"}) == "tiruchirappalli"


def test_farmer_address_district_matches_warehouse_coverage_alias():
    profile = {"farmAddress": {"formattedAddress": "Near Trichy, Tamil Nadu"}}

    assert farmer_collection_district(profile, {}, {"tiruchirappalli"}) == "tiruchirappalli"
    assert farmer_collection_district(profile, {}, {"krishnagiri"}) is None


def test_source_warehouse_assignment_takes_precedence_over_destination():
    order = {
        "sourceWarehouseId": ObjectId("6ad3a4fe5ed499a7e166f274"),
        "warehouseId": ObjectId("6a509a84475f52463b1b42af"),
    }

    assert source_warehouse_assignment(order) == "6ad3a4fe5ed499a7e166f274"


def test_source_warehouse_assignment_accepts_nested_legacy_reference():
    assert source_warehouse_assignment({
        "source_warehouse_id": {"id": "source-warehouse"},
        "warehouseId": "destination-warehouse",
    }) == "source-warehouse"


def test_farm_district_coverage_takes_precedence_over_a_stale_source_assignment():
    trichy_warehouse = {"farmCollectionDistricts": ["Tiruchirappalli"]}
    manachanallur_farm_district = farmer_collection_district(
        {"farmCity": "Manachanallur"},
        {},
        warehouse_collection_districts(trichy_warehouse),
    )
    stale_source_warehouse = {"farmCollectionDistricts": ["Perambalur"]}

    assert warehouse_covers_farm_district(trichy_warehouse, manachanallur_farm_district)
    assert not warehouse_covers_farm_district(stale_source_warehouse, manachanallur_farm_district)
