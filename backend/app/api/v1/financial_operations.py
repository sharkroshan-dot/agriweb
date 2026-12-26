"""Admin financial operations: route payouts, warehouse expenses and reconciliation summary."""
from datetime import datetime
from typing import Any, Dict, Optional
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Body, Query
from pydantic import BaseModel, Field
from app.api.v1.auth import get_current_user
from app.repositories.base_repository import BaseRepository
from app.services.route_payout_service import RoutePayoutService, RoutePayoutError

router = APIRouter()
route_payouts = BaseRepository("route_payouts")
warehouse_expenses = BaseRepository("warehouse_expenses")
ledger_entries = BaseRepository("ledger_entries")
settlements = BaseRepository("settlements")


class RoutePayoutRequest(BaseModel):
    routeId: str = Field(..., min_length=1, max_length=160)
    tripId: str = Field(..., min_length=1, max_length=160)
    providerId: str
    providerType: str
    providerUserId: Optional[str] = None
    vehicleRegistration: str = ""
    fuelType: str = "petrol"
    vehicleType: str = "bike"
    approvedDistanceKm: float = Field(..., gt=0)
    weightKg: float = Field(0, ge=0)
    gps: Dict[str, Any]
    detourApproved: bool = False
    returnJourneyApproved: bool = False
    approvedHandlingAdjustment: float = Field(0, ge=0)


class WarehouseExpenseRequest(BaseModel):
    warehouseId: str
    expenseType: str = Field(..., min_length=2, max_length=80)
    amount: float = Field(..., gt=0)
    reference: str = Field(..., min_length=2, max_length=160)
    description: str = Field(..., min_length=3, max_length=500)
    orderId: Optional[str] = None
    transferId: Optional[str] = None
    receiptUrl: Optional[str] = None


def _admin(user: dict):
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")


def _serial(row: dict) -> dict:
    result = dict(row)
    if result.get("_id") is not None:
        result["id"] = str(result.pop("_id"))
    for key, value in list(result.items()):
        if isinstance(value, ObjectId):
            result[key] = str(value)
    return result


@router.get("/admin/overview")
async def financial_overview(current_user: dict = Depends(get_current_user)):
    _admin(current_user)
    payments = await BaseRepository("payments").find_many({"deletedAt": None}, limit=10000)
    orders = await BaseRepository("orders").find_many({"deletedAt": None}, limit=10000)
    settlements_rows = await settlements.find_many({"deletedAt": None}, limit=10000)
    payouts = await route_payouts.find_many({"deletedAt": None}, limit=10000)
    expenses = await warehouse_expenses.find_many({"deletedAt": None}, limit=10000)
    ledger = await ledger_entries.find_many({"deletedAt": None}, limit=20000)
    paid_payments = [p for p in payments if str(p.get("status", "")).lower() in ("success", "succeeded", "paid", "completed")]
    paid_settlements = [s for s in settlements_rows if s.get("status") == "paid"]
    pending_settlements = [s for s in settlements_rows if s.get("status") in ("pending", "approved", "processing", "failed")]
    return {"success": True, "data": {
        "paymentCount": len(payments),
        "collectedAmount": round(sum(float(p.get("amount") or 0) for p in paid_payments), 2),
        "orderCount": len(orders),
        "grossCommission": round(sum(float(o.get("grossPlatformCommission") or o.get("platformCommission") or 0) for o in orders), 2),
        "deliveryCollected": round(sum(float(o.get("deliveryCharge") or 0) for o in orders), 2),
        "settlementPaid": round(sum(float(s.get("amount") or 0) for s in paid_settlements), 2),
        "settlementOutstanding": round(sum(float(s.get("amount") or 0) for s in pending_settlements), 2),
        "routePayoutTotal": round(sum(float(p.get("totalPayout") or 0) for p in payouts if p.get("status") in ("approved", "paid")), 2),
        "warehouseExpenseTotal": round(sum(float(e.get("amount") or 0) for e in expenses if e.get("status") == "approved"), 2),
        "refundTotal": round(sum(float(x.get("amount") or 0) for x in ledger if x.get("type") == "refund" and x.get("direction") == "debit"), 2),
        "gatewayFees": round(sum(float(x.get("metadata", {}).get("gatewayFee") or 0) for x in ledger), 2),
        "taxRecorded": round(sum(float(x.get("metadata", {}).get("taxAmount") or 0) for x in ledger), 2),
        "unreconciledSettlementCount": len(pending_settlements),
        "routePayoutCount": len(payouts),
        "warehouseExpenseCount": len(expenses),
        "note": "Gateway fees and taxes are shown only where gateway/tax integrations have recorded source values; zero means no source record, not confirmed zero liability."
    }}


@router.get("/admin/route-payouts")
async def list_route_payouts(status: Optional[str] = Query(None), current_user: dict = Depends(get_current_user)):
    _admin(current_user)
    query = {"deletedAt": None}
    if status:
        query["status"] = status
    rows = await route_payouts.find_many(query, sort=[("createdAt", -1)], limit=1000)
    return {"success": True, "data": [_serial(row) for row in rows]}


@router.post("/admin/route-payouts")
async def create_route_payout(payload: RoutePayoutRequest, current_user: dict = Depends(get_current_user)):
    _admin(current_user)
    try:
        result = await RoutePayoutService.create_verified_payout(payload.model_dump(), str(current_user["_id"]))
        return {"success": True, "data": _serial(result)}
    except RoutePayoutError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/admin/warehouse-expenses")
async def list_warehouse_expenses(warehouse_id: Optional[str] = Query(None), current_user: dict = Depends(get_current_user)):
    if current_user.get("role") not in ("admin", "warehouse"):
        raise HTTPException(status_code=403, detail="Warehouse or admin access required")
    query = {"deletedAt": None}
    if warehouse_id:
        query["warehouseId"] = ObjectId(warehouse_id) if ObjectId.is_valid(warehouse_id) else warehouse_id
    elif current_user.get("role") == "warehouse":
        profile = await BaseRepository("warehouses").find_one({"userId": ObjectId(str(current_user["_id"])), "deletedAt": None})
        if not profile:
            raise HTTPException(status_code=403, detail="Warehouse profile not found")
        query["warehouseId"] = profile["_id"]
    rows = await warehouse_expenses.find_many(query, sort=[("createdAt", -1)], limit=1000)
    return {"success": True, "data": [_serial(row) for row in rows]}


@router.post("/admin/warehouse-expenses")
async def create_warehouse_expense(payload: WarehouseExpenseRequest, current_user: dict = Depends(get_current_user)):
    _admin(current_user)
    if not ObjectId.is_valid(payload.warehouseId):
        raise HTTPException(status_code=400, detail="Invalid warehouse ID")
    if payload.orderId and not ObjectId.is_valid(payload.orderId):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    existing = await warehouse_expenses.find_one({"reference": payload.reference, "deletedAt": None})
    if existing:
        return {"success": True, "data": _serial(existing), "duplicate": True}
    doc = payload.model_dump()
    doc.update({
        "warehouseId": ObjectId(payload.warehouseId),
        "orderId": ObjectId(payload.orderId) if payload.orderId else None,
        "status": "pending",
        "recordedBy": ObjectId(str(current_user["_id"])),
        "createdAt": datetime.utcnow(),
        "updatedAt": datetime.utcnow(),
    })
    expense_id = await warehouse_expenses.create(doc)
    if not expense_id:
        raise HTTPException(status_code=500, detail="Could not record warehouse expense")
    doc["_id"] = ObjectId(expense_id)
    return {"success": True, "data": _serial(doc)}


@router.put("/admin/warehouse-expenses/{expense_id}/approve")
async def approve_warehouse_expense(expense_id: str, current_user: dict = Depends(get_current_user)):
    _admin(current_user)
    if not ObjectId.is_valid(expense_id):
        raise HTTPException(status_code=400, detail="Invalid expense ID")
    row = await warehouse_expenses.get_by_id(expense_id)
    if not row:
        raise HTTPException(status_code=404, detail="Warehouse expense not found")
    if row.get("status") != "pending":
        raise HTTPException(status_code=400, detail="Only pending expenses can be approved")
    await warehouse_expenses.update({"_id": ObjectId(expense_id), "status": "pending"}, {
        "status": "approved", "approvedBy": ObjectId(str(current_user["_id"])), "approvedAt": datetime.utcnow()
    })
    updated = await warehouse_expenses.get_by_id(expense_id)
    return {"success": True, "data": _serial(updated)}
