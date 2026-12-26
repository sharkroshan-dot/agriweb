"""Authoritative AgriConnect financial calculations.

All rates are read from versioned admin settings and snapshotted onto each order.
This module deliberately does not invent a farmer logistics contribution or a
provider route payout: those require explicit agreement and an assigned,
verified route respectively.
"""
from __future__ import annotations

from typing import Any, Dict, Optional


DEFAULT_FINANCIAL_RULES: Dict[str, Any] = {
    # Customer-side percentage markup is replaced by the transparent ₹1/kg
    # contribution embedded inside the delivery charge.
    "customerCommissionRate": 0.0,
    "farmerCommissionRate": 0.05,
    "customerContributionPerKg": 1.0,
    "dailyDeliveryPartnerPayment": 1000.0,
    "platformSubsidyEnabled": False,
    "rateVersion": 2,
}


def _rate(value: Any, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    # Admin UI stores percentage values (e.g. 5), while calculation
    # functions consume fractions (e.g. 0.05). Accept both representations.
    if parsed > 1 and parsed <= 100:
        parsed = parsed / 100.0
    if parsed < 0 or parsed > 1:
        return default
    return parsed


async def load_financial_rules() -> Dict[str, Any]:
    """Load validated commission rules from Admin platform settings."""
    rules = dict(DEFAULT_FINANCIAL_RULES)
    try:
        from app.repositories.settings_repository import platform_settings_repository
        document = await platform_settings_repository.get_single()
        fees = ((document or {}).get("data") or {}).get("fees") or {}
        # Do not revive the legacy customer percentage markup from old Admin
        # settings. Customer platform contribution is now ₹1/kg inside delivery.
        rules["customerCommissionRate"] = 0.0
        rules["farmerCommissionRate"] = _rate(
            fees.get("farmerCommissionRate"), rules["farmerCommissionRate"]
        )
        try:
            per_kg = float(fees.get("customerContributionPerKg", rules["customerContributionPerKg"]))
            rules["customerContributionPerKg"] = per_kg if 0 <= per_kg <= 100 else rules["customerContributionPerKg"]
        except (TypeError, ValueError):
            pass
        try:
            daily_pay = float(fees.get("dailyDeliveryPartnerPayment", rules["dailyDeliveryPartnerPayment"]))
            rules["dailyDeliveryPartnerPayment"] = daily_pay if 0 < daily_pay <= 10000 else rules["dailyDeliveryPartnerPayment"]
        except (TypeError, ValueError):
            pass
        # Legacy commissionRate represented the farmer-side rate only.
        if "farmerCommissionRate" not in fees and "commissionRate" in fees:
            rules["farmerCommissionRate"] = _rate(
                fees.get("commissionRate"), rules["farmerCommissionRate"]
            )
        rules["rateVersion"] = int(fees.get("financialRateVersion") or rules["rateVersion"])
        # Subsidies are prohibited by this settlement model, regardless of a
        # stale legacy free-delivery toggle.
        rules["platformSubsidyEnabled"] = False
    except Exception:
        # Defaults preserve checkout availability; the snapshot records the
        # exact rates used so later Admin edits cannot rewrite existing orders.
        pass
    return rules


def calculate_product_pricing(
    base_unit_price: float,
    quantity: float,
    customer_rate: float,
    farmer_rate: float,
) -> Dict[str, float]:
    """Calculate customer selling price and both commission contributions."""
    base = round(max(0.0, float(base_unit_price)), 2)
    qty = max(0.0, float(quantity))
    customer_rate = _rate(customer_rate, DEFAULT_FINANCIAL_RULES["customerCommissionRate"])
    farmer_rate = _rate(farmer_rate, DEFAULT_FINANCIAL_RULES["farmerCommissionRate"])
    customer_commission = round(base * customer_rate, 2)
    farmer_commission = round(base * farmer_rate, 2)
    selling_unit_price = round(base + customer_commission, 2)
    return {
        "baseUnitPrice": base,
        "unitPrice": selling_unit_price,
        "quantity": qty,
        "customerCommissionRate": customer_rate,
        "farmerCommissionRate": farmer_rate,
        "customerCommissionPerUnit": customer_commission,
        "farmerCommissionPerUnit": farmer_commission,
        "customerCommissionAmount": round(customer_commission * qty, 2),
        "farmerCommissionAmount": round(farmer_commission * qty, 2),
        "farmerNetBeforeLogistics": round((base - farmer_commission) * qty, 2),
        "customerProductTotal": round(selling_unit_price * qty, 2),
        "grossPlatformCommission": round((customer_commission + farmer_commission) * qty, 2),
    }


def calculate_delivery_funding(
    optimized_delivery_cost: float,
    customer_contribution: Optional[float] = None,
    farmer_contribution: float = 0.0,
    farmer_contribution_agreed: bool = False,
) -> Dict[str, Any]:
    """Require explicitly agreed contributions to cover the actual route cost."""
    cost = round(max(0.0, float(optimized_delivery_cost)), 2)
    farmer = round(max(0.0, float(farmer_contribution)), 2) if farmer_contribution_agreed else 0.0
    customer = cost - farmer if customer_contribution is None else round(max(0.0, float(customer_contribution)), 2)
    funded = round(customer + farmer, 2)
    return {
        "optimizedDeliveryCost": cost,
        "customerContribution": customer,
        "farmerContribution": farmer,
        "farmerContributionAgreed": bool(farmer_contribution_agreed),
        "platformSubsidy": 0.0,
        "fundedAmount": funded,
        "funded": funded + 0.00001 >= cost,
        "unfundedAmount": round(max(0.0, cost - funded), 2),
    }


def calculate_route_payout(
    base_route_amount: float,
    approved_distance_km: float,
    vehicle_mileage: float,
    fuel_price: float,
    weight_kg: float,
    weight_slabs: list[dict],
    handling_adjustment: float = 0.0,
) -> Dict[str, float]:
    """Calculate one route payout; callers must persist a unique route/trip ID."""
    base = max(0.0, float(base_route_amount))
    km = max(0.0, float(approved_distance_km))
    mileage = float(vehicle_mileage)
    if km and mileage <= 0:
        raise ValueError("Approved vehicle mileage must be greater than zero.")
    fuel = round((km / mileage) * max(0.0, float(fuel_price)), 2) if km else 0.0
    weight = max(0.0, float(weight_kg))
    handling = 0.0
    for slab in sorted(weight_slabs or [], key=lambda item: float(item.get("upToKg", 0))):
        if weight <= float(slab.get("upToKg", 0)):
            handling = max(0.0, float(slab.get("amount", 0)))
            break
    else:
        if weight_slabs:
            handling = max(0.0, float(weight_slabs[-1].get("amount", 0)))
    handling = round(handling + max(0.0, float(handling_adjustment)), 2)
    return {
        "baseRoute": round(base, 2),
        "fuelReimbursement": fuel,
        "weightHandling": handling,
        "totalPayout": round(base + fuel + handling, 2),
    }



def calculate_delivery_charge_allocation(
    delivery_charge: float,
    weight_kg: float,
    contribution_per_kg: float = 1.0,
) -> Dict[str, float]:
    """Split the displayed delivery charge into the ₹/kg platform reserve and
    the remaining pooled transport funding. The contribution is never added
    on top of the customer-facing delivery charge.
    """
    total = round(max(0.0, float(delivery_charge)), 2)
    weight = max(0.0, float(weight_kg))
    rate = max(0.0, float(contribution_per_kg))
    kg_contribution = round(min(total, weight * rate), 2)
    return {
        "customerWeightKg": round(weight, 3),
        "customerContributionPerKg": round(rate, 2),
        "customerWeightContribution": kg_contribution,
        "transportFundingPool": round(max(0.0, total - kg_contribution), 2),
        "deliveryCharge": total,
    }



def quantity_to_kg(quantity: float, unit: str = "", product: Optional[Dict[str, Any]] = None) -> float:
    """Convert a product quantity to kg only when its unit/pack weight is known."""
    qty = max(0.0, float(quantity or 0))
    normalized = str(unit or "").strip().lower().replace(" ", "")
    if normalized in ("kg", "kgs", "kilogram", "kilograms"):
        return round(qty, 3)
    if normalized in ("g", "gm", "gms", "gram", "grams"):
        return round(qty / 1000.0, 3)
    if normalized in ("ton", "tonne", "tonnes", "metricton"):
        return round(qty * 1000.0, 3)
    details = product or {}
    unit_weight = (
        details.get("weightPerUnitKg")
        or details.get("unitWeightKg")
        or details.get("netWeightKg")
        or details.get("weightKg")
    )
    try:
        return round(qty * max(0.0, float(unit_weight)), 3) if unit_weight is not None else 0.0
    except (TypeError, ValueError):
        return 0.0
