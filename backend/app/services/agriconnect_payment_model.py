"""AgriConnect's canonical customer pricing and logistics calculations.

All monetary values are INR. Delivery-partner mileage is a single conservative
platform-wide assumption (40 km/L) for bike/auto operations; vehicle-specific
mileage is intentionally not configurable.
"""
from typing import Any, Dict

CUSTOMER_PLATFORM_FEE_PER_KG = 1.0
FARMER_COMMISSION_RATE = 0.05
DELIVERY_PARTNER_FIXED_MILEAGE_KM_PER_LITRE = 40.0


def money(value: Any) -> float:
    try:
        return round(max(0.0, float(value or 0)), 2)
    except (TypeError, ValueError):
        return 0.0


def chargeable_weight_kg(items: list) -> float:
    """Count only quantities explicitly sold by weight in kilograms.

    Older order/cart records without a unit retain the produce-market default
    of kg; explicit piece, packet, bunch, litre, or other units are excluded.
    """
    kg_units = {"kg", "kgs", "kilogram", "kilograms"}
    total = 0.0
    for item in items or []:
        unit = str(item.get("unit") or "kg").strip().lower()
        if unit in kg_units:
            total += money(item.get("quantity"))
    return round(total, 3)


def calculate_customer_platform_fee(items: list) -> float:
    return money(chargeable_weight_kg(items) * CUSTOMER_PLATFORM_FEE_PER_KG)


def calculate_farmer_commission(product_base_value: float) -> float:
    return money(money(product_base_value) * FARMER_COMMISSION_RATE)


def calculate_delivery_partner_fuel_cost(
    approved_route_km: float,
    fuel_price_per_litre: float,
) -> float:
    """Use one common conservative 40 km/L mileage for bike and auto."""
    distance = money(approved_route_km)
    fuel_price = money(fuel_price_per_litre)
    return money((distance / DELIVERY_PARTNER_FIXED_MILEAGE_KM_PER_LITRE) * fuel_price)


def calculate_provider_trip_payout(
    base_route: float,
    approved_route_km: float,
    fuel_price_per_litre: float,
    weight_handling: float,
) -> Dict[str, float]:
    base = money(base_route)
    fuel = calculate_delivery_partner_fuel_cost(approved_route_km, fuel_price_per_litre)
    handling = money(weight_handling)
    return {
        "baseRoute": base,
        "fuel": fuel,
        "weightHandling": handling,
        "total": money(base + fuel + handling),
        "approvedRouteKm": money(approved_route_km),
        "mileageKmPerLitre": DELIVERY_PARTNER_FIXED_MILEAGE_KM_PER_LITRE,
    }


def calculate_order_payment_allocation(
    *,
    product_subtotal: float,
    discount: float,
    platform_fee: float,
    farmer_commission: float,
    customer_delivery_contribution: float,
    farmer_delivery_contribution: float = 0.0,
    farmer_logistics_deduction: float = 0.0,
    upstream_logistics_payout: float = 0.0,
) -> Dict[str, float]:
    """Allocate the customer payment using explicit financial components.

    Discounts and farmer-funded logistics are deducted from farmer proceeds.
    The farmer's delivery contribution is routed to the delivery provider, so
    the provider receives customer + farmer funding without a percentage split.
    """
    subtotal = money(product_subtotal)
    discount_value = money(discount)
    fee = money(platform_fee)
    commission = money(farmer_commission)
    customer_delivery = money(customer_delivery_contribution)
    farmer_delivery = money(farmer_delivery_contribution)
    logistics = money(farmer_logistics_deduction)
    upstream_payout = money(upstream_logistics_payout)

    if discount_value > subtotal:
        raise ValueError("Discount cannot exceed product subtotal.")
    if commission > subtotal:
        raise ValueError("Farmer commission cannot exceed product subtotal.")

    farmer_net = money(subtotal - discount_value - commission - farmer_delivery - logistics)
    provider_payout = money(customer_delivery + farmer_delivery)
    platform_revenue = money(fee + commission)
    customer_total = money(subtotal - discount_value + fee + customer_delivery)
    allocated_total = money(farmer_net + provider_payout + upstream_payout + platform_revenue)
    if abs(allocated_total - customer_total) > 0.01:
        raise ValueError("Payment allocation does not reconcile to the customer total.")

    return {
        "customerTotal": customer_total,
        "farmerNet": farmer_net,
        "farmerCommission": commission,
        "platformFee": fee,
        "platformRevenue": platform_revenue,
        "customerDeliveryContribution": customer_delivery,
        "farmerDeliveryContribution": farmer_delivery,
        "providerPayout": provider_payout,
        "upstreamLogisticsPayout": upstream_payout,
        "farmerLogisticsDeduction": logistics,
        "discount": discount_value,
        "allocatedTotal": allocated_total,
    }
