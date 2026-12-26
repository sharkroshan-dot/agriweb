from fastapi import APIRouter, Depends, HTTPException, Body
from typing import Any, Dict
import json
from app.api.v1.auth import get_current_user
from app.repositories.settings_repository import (
    user_settings_repository,
    platform_settings_repository,
)
import logging

logger = logging.getLogger(__name__)
router = APIRouter()

USER_SETTING_ROLES = {"customer", "farmer", "business", "delivery", "warehouse", "admin"}
MAX_SETTINGS_BYTES = 250_000


def _role_of(current_user: dict) -> str:
    return (current_user.get("role") or "").lower()


@router.get("/mine")
async def get_my_settings(current_user: dict = Depends(get_current_user)):
    """Return the current user's role settings (defaults to empty object)."""
    role = _role_of(current_user)
    if role not in USER_SETTING_ROLES:
        return {"success": True, "role": role, "data": {}}
    user_id = str(current_user["_id"])
    doc = await user_settings_repository.get_by_user(user_id, role)
    return {"success": True, "role": role, "data": doc.get("data", {}) if doc else {}}


@router.put("/mine")
async def update_my_settings(
    payload: Dict[str, Any] = Body(...),
    current_user: dict = Depends(get_current_user)
):
    """Upsert the current user's role settings."""
    role = _role_of(current_user)
    if role not in USER_SETTING_ROLES:
        raise HTTPException(status_code=400, detail="Settings are not available for this role")

    try:
        size = len(json.dumps(payload, default=str).encode("utf-8"))
    except Exception:
        size = 0
    if size > MAX_SETTINGS_BYTES:
        raise HTTPException(status_code=413, detail="Settings payload too large")

    user_id = str(current_user["_id"])
    ok = await user_settings_repository.upsert(user_id, role, payload)
    if not ok:
        raise HTTPException(status_code=500, detail="Failed to save settings")

    return {"success": True, "message": "Settings saved", "data": payload}


@router.get("/platform")
async def get_platform_settings(current_user: dict = Depends(get_current_user)):
    """Admin: read platform-wide settings."""
    if _role_of(current_user) != "admin":
        raise HTTPException(status_code=403, detail="Only admins can access platform settings")
    doc = await platform_settings_repository.get_single()
    return {"success": True, "data": doc.get("data", {}) if doc else {}}


@router.put("/platform")
async def update_platform_settings(
    payload: Dict[str, Any] = Body(...),
    current_user: dict = Depends(get_current_user)
):
    """Admin: update platform-wide settings."""
    if _role_of(current_user) != "admin":
        raise HTTPException(status_code=403, detail="Only admins can update platform settings")

    try:
        size = len(json.dumps(payload, default=str).encode("utf-8"))
    except Exception:
        size = 0
    if size > MAX_SETTINGS_BYTES:
        raise HTTPException(status_code=413, detail="Settings payload too large")

    # Enforce financial policy on the server; clients cannot turn subsidy
    # back on or submit invalid commission, fuel, mileage or weight tiers.
    saved_payload = dict(payload)
    fees = dict(saved_payload.get("fees") or {})
    old_doc = await platform_settings_repository.get_single()
    old_fees = ((old_doc or {}).get("data") or {}).get("fees") or {}
    for key in ("customerCommissionRate", "farmerCommissionRate"):
        value = float(fees.get(key, 5))
        if not 0 <= value <= 100:
            raise HTTPException(status_code=400, detail=f"{key} must be between 0 and 100 percent")
    for key in (
        "deliveryBaseRouteAmount", "transportBaseRouteAmount",
        "petrolPricePerLitre", "dieselPricePerLitre", "evPricePerKwh",
        "bikeMileageKmPerUnit", "carMileageKmPerUnit",
        "vanMileageKmPerUnit", "truckMileageKmPerUnit",
        "customerDeliveryContribution", "farmerDeliveryContribution",
    ):
        if float(fees.get(key, 0) or 0) < 0:
            raise HTTPException(status_code=400, detail=f"{key} cannot be negative")
    slabs = fees.get("weightHandlingSlabs") or []
    previous_limit = 0.0
    for slab in slabs:
        limit = float(slab.get("upToKg") or 0)
        amount = float(slab.get("amount") or 0)
        if limit <= previous_limit or amount < 0:
            raise HTTPException(status_code=400, detail="Weight handling slabs must have increasing weight limits and non-negative amounts")
        previous_limit = limit
    fees["platformSubsidyEnabled"] = False
    fees["freeDeliveryMinOrderAmount"] = 0
    fees["freeDeliveryMaxDistanceKm"] = 0
    fees["financialRateVersion"] = int(old_fees.get("financialRateVersion") or 1) + (
        1 if any(fees.get(key) != old_fees.get(key) for key in (
            "customerCommissionRate", "farmerCommissionRate",
            "deliveryBaseRouteAmount", "transportBaseRouteAmount",
            "petrolPricePerLitre", "dieselPricePerLitre", "evPricePerKwh",
            "bikeMileageKmPerUnit", "carMileageKmPerUnit",
            "vanMileageKmPerUnit", "truckMileageKmPerUnit", "weightHandlingSlabs",
        )) else 0
    )
    saved_payload["fees"] = fees
    ok = await platform_settings_repository.upsert(saved_payload)
    if not ok:
        raise HTTPException(status_code=500, detail="Failed to save platform settings")

    return {"success": True, "message": "Platform settings saved", "data": saved_payload}
