from app.services.logistics_routing_service import (
    _warehouse_available_capacity,
    _warehouse_serves_district,
    classify_farmer_fulfillment_route,
    farmer_receipts_quality_approved,
    warehouse_district,
)


def test_nearby_route_is_classified_by_district_and_distance():
    assert classify_farmer_fulfillment_route(10, 15, "north", "north", True) == "nearby"
    assert classify_farmer_fulfillment_route(10, 15, "north", "north", False) == "nearby"
    assert classify_farmer_fulfillment_route(15, 15, "north", "north", False) == "nearby"


def test_inter_district_route_uses_delivery_district_even_within_threshold():
    assert classify_farmer_fulfillment_route(10, 15, "north", "south", False) == "inter_district"
    assert classify_farmer_fulfillment_route(10, 15, "north", "south", True) == "inter_district"
    assert classify_farmer_fulfillment_route(None, 15, "north", "south", True) == "inter_district"
    assert classify_farmer_fulfillment_route(30, 15, "north", "south", False) == "inter_district"


def test_same_district_route_requires_verified_distance():
    assert classify_farmer_fulfillment_route(0, 15, "north", "north", False) == "nearby"
    assert classify_farmer_fulfillment_route(15, 15, "north", "north", False) == "nearby"
    assert classify_farmer_fulfillment_route(15.01, 15, "north", "north", False) == "same_district"
    assert classify_farmer_fulfillment_route(20, 15, "north", "north", False) == "same_district"
    assert classify_farmer_fulfillment_route(None, 15, "north", "north", False) == "needs_location"
    assert classify_farmer_fulfillment_route(-1, 15, "north", "north", False) == "needs_location"
    assert classify_farmer_fulfillment_route(1001, 15, "north", "north", False) == "needs_location"


def test_multi_warehouse_route_is_not_overridden_by_distance_or_delivery_mode():
    assert classify_farmer_fulfillment_route(5, 15, "north", "south", True, True) == "multi_warehouse"


def test_warehouse_capacity_uses_total_minus_used_over_stale_available_value():
    assert _warehouse_available_capacity({
        "totalCapacity": 100,
        "usedCapacity": 35,
        "availableCapacity": 0,
    }) == 65


def test_warehouse_capacity_uses_legacy_available_value_when_total_is_missing():
    assert _warehouse_available_capacity({"availableCapacity": 25}) == 25


def test_warehouse_matches_district_in_free_text_address():
    assert _warehouse_serves_district(
        {"address": {"fullAddress": "Perambalur, Tamil Nadu, India"}},
        "Perambalur",
    )


def test_warehouse_district_resolves_legacy_snake_case_fields():
    source_district = warehouse_district({"district_name": "Perambalur"})
    assert source_district == "Perambalur"
    assert warehouse_district({"address": {"district_name": "Perambalur"}}) == "Perambalur"
    assert classify_farmer_fulfillment_route(
        423.4, 15, source_district, "Chennai", False,
    ) == "inter_district"


def test_warehouse_district_resolves_registered_location_and_city():
    assert warehouse_district({"location": {"district": "Perambalur"}}) == "Perambalur"
    assert warehouse_district({"city": "Perambalur"}) == "Perambalur"


def test_farmer_receipts_require_every_line_to_be_received_fully_and_quality_approved():
    approved_receipt = {
        "status": "received",
        "quantity": 3,
        "quantityReceived": 3,
        "qualityCheck": "passed",
    }

    assert farmer_receipts_quality_approved([approved_receipt])
    assert not farmer_receipts_quality_approved([])
    assert not farmer_receipts_quality_approved([{**approved_receipt, "qualityCheck": "pending"}])
    assert not farmer_receipts_quality_approved([{**approved_receipt, "quantityReceived": 2}])
    assert not farmer_receipts_quality_approved([
        approved_receipt,
        {**approved_receipt, "qualityCheck": "failed"},
    ])
