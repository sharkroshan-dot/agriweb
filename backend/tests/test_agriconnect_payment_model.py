"""Unit tests for the agreed AgriConnect payment calculations."""
from app.services.agriconnect_payment_model import (
    calculate_customer_platform_fee,
    calculate_farmer_commission,
    calculate_delivery_partner_fuel_cost,
    calculate_provider_trip_payout,
)


def test_customer_platform_fee_is_one_rupee_per_kg():
    assert calculate_customer_platform_fee([
        {"quantity": 4.5},
        {"quantity": 5.5},
    ]) == 10.0


def test_farmer_commission_is_five_percent_of_product_value():
    assert calculate_farmer_commission(500) == 25.0


def test_delivery_partner_fuel_uses_fixed_forty_km_per_litre():
    # 100 km / 40 km per litre * ₹100 per litre = ₹250.
    assert calculate_delivery_partner_fuel_cost(100, 100) == 250.0


def test_provider_trip_payout_has_only_base_fuel_and_weight_handling():
    result = calculate_provider_trip_payout(
        base_route=100,
        approved_route_km=100,
        fuel_price_per_litre=100,
        weight_handling=50,
    )
    assert result == {
        "baseRoute": 100.0,
        "fuel": 250.0,
        "weightHandling": 50.0,
        "total": 400.0,
        "approvedRouteKm": 100.0,
        "mileageKmPerLitre": 40.0,
    }


def test_platform_fee_ignores_non_weight_units():
    assert calculate_customer_platform_fee([
        {"quantity": 2, "unit": "kg"},
        {"quantity": 3, "unit": "piece"},
        {"quantity": 1, "unit": "packet"},
        {"quantity": 0.5, "unit": "kilogram"},
    ]) == 2.5


def test_platform_fee_keeps_legacy_missing_unit_as_kg():
    assert calculate_customer_platform_fee([{"quantity": 2}]) == 2.0


from app.services.agriconnect_payment_model import calculate_order_payment_allocation


def test_order_allocation_uses_components_not_percentages():
    result = calculate_order_payment_allocation(
        product_subtotal=500,
        discount=0,
        platform_fee=10,
        farmer_commission=25,
        customer_delivery_contribution=120,
        farmer_delivery_contribution=30,
        farmer_logistics_deduction=100,
        upstream_logistics_payout=100,
    )
    assert result["customerTotal"] == 630.0
    assert result["farmerNet"] == 345.0
    assert result["providerPayout"] == 150.0
    assert result["upstreamLogisticsPayout"] == 100.0
    assert result["platformRevenue"] == 35.0
    assert result["allocatedTotal"] == 630.0


def test_order_allocation_reduces_farmer_net_for_discount():
    result = calculate_order_payment_allocation(
        product_subtotal=500,
        discount=20,
        platform_fee=10,
        farmer_commission=25,
        customer_delivery_contribution=100,
    )
    assert result["customerTotal"] == 590.0
    assert result["farmerNet"] == 455.0
    assert result["allocatedTotal"] == 590.0
