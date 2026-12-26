import pytest

from app.services.financial_rules_service import (
    calculate_delivery_funding,
    calculate_product_pricing,
    calculate_route_payout,
    _rate,
)


def test_product_pricing_splits_customer_and_farmer_commission():
    result = calculate_product_pricing(50, 1, 0.05, 0.05)
    assert result["unitPrice"] == 52.50
    assert result["customerCommissionAmount"] == 2.50
    assert result["farmerCommissionAmount"] == 2.50
    assert result["farmerNetBeforeLogistics"] == 47.50
    assert result["grossPlatformCommission"] == 5.00


def test_delivery_funding_never_assumes_farmer_contribution_without_agreement():
    result = calculate_delivery_funding(30, customer_contribution=20, farmer_contribution=10)
    assert result["farmerContribution"] == 0
    assert result["platformSubsidy"] == 0
    assert result["funded"] is False
    assert result["unfundedAmount"] == 10


def test_delivery_funding_requires_full_funding():
    result = calculate_delivery_funding(
        30, customer_contribution=20, farmer_contribution=10,
        farmer_contribution_agreed=True,
    )
    assert result["funded"] is True
    assert result["platformSubsidy"] == 0


def test_route_payout_uses_one_base_and_fuel_and_weight_slab():
    result = calculate_route_payout(
        base_route_amount=300,
        approved_distance_km=50,
        vehicle_mileage=10,
        fuel_price=100,
        weight_kg=100,
        weight_slabs=[{"upToKg": 100, "amount": 50}],
    )
    assert result == {
        "baseRoute": 300.0,
        "fuelReimbursement": 500.0,
        "weightHandling": 50.0,
        "totalPayout": 850.0,
    }


def test_route_payout_rejects_missing_mileage():
    with pytest.raises(ValueError):
        calculate_route_payout(100, 10, 0, 100, 10, [])


def test_admin_percentage_values_are_normalized_to_fractional_rates():
    assert _rate(5, 0.05) == 0.05
    assert _rate(12.5, 0.05) == 0.125
    assert _rate(0.05, 0.05) == 0.05
    assert _rate(101, 0.05) == 0.05
