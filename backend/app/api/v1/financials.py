"""Admin finance operations for route payouts, warehouse expenses and reconciliation."""
from datetime import datetime
from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, HTTPException, Body, Query
from pydantic import BaseModel, Field
from bson import ObjectId

from app.api.v1.auth import get_current_user
from app.repositories.base_repository import BaseRepository
from app.services.route_payout_service import RoutePayoutService, RoutePayoutError

router = APIRouter()


def _admin(user: dict) -> None:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only administrators can access finance operations")


class WarehouseExpenseCreate(BaseModel):
    warehouseId: str = Field(..., min_length=1)
    expenseType: str = Field(..., min_length=2, max_length=80)
    amount: float = Field(..., gt=0, le=100000000)
    description: str = Field(..., min_length=3, max_length=500)
    reference: str = Field(..., min_length=3, max_length=120)
    orderId: Optional[str] = None
    transferId: Optional[str] = None
    incurredAt: Optional[datetime] = None


@router.post("/admin/route-payouts")
async def create_route_payout(payload: Dict[str, Any] = Body(...), current_user: dict = Depends(get_current_user)):
    _admin(current_user)
    try:
        result = await RoutePayoutService.create_verified_payout(payload, str(current_user["_id"]))
    except (RoutePayoutError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    result["id"] = str(result.get("_id"))
    result.pop("_id", None)
    for key in ("providerId", "providerUserId", "approvedBy"):
        if result.get(key) is not None:
            result[key] = str(result[key])
    return {"success": True, "data": result}


@router.get("/admin/route-payouts")
async def list_route_payouts(
    providerType: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=1000),
    current_user: dict = Depends(get_current_user),
):
    _admin(current_user)
    query: Dict[str, Any] = {"deletedAt": None}
    if providerType:
        if providerType not in ("delivery", "transport"):
            raise HTTPException(status_code=400, detail="Invalid provider type")
        query["providerType"] = providerType
    if status:
        query["status"] = status
    rows = await BaseRepository("route_payouts").find_many(query, sort=[("createdAt", -1)], limit=limit)
    for row in rows:
        row["id"] = str(row.pop("_id"))
        for key in ("providerId", "providerUserId", "approvedBy"):
            if row.get(key) is not None:
                row[key] = str(row[key])
    return {"success": True, "data": rows}


@router.post("/admin/warehouse-expenses")
async def create_warehouse_expense(payload: WarehouseExpenseCreate, current_user: dict = Depends(get_current_user)):
    _admin(current_user)
    if not ObjectId.is_valid(payload.warehouseId):
        raise HTTPException(status_code=400, detail="Invalid warehouse ID")
    if payload.orderId and not ObjectId.is_valid(payload.orderId):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    if payload.transferId and len(payload.transferId) > 120:
        raise HTTPException(status_code=400, detail="Invalid transfer reference")
    repository = BaseRepository("warehouse_financial_expenses")
    existing = await repository.find_one({"reference": payload.reference, "deletedAt": None})
    if existing:
        raise HTTPException(status_code=409, detail="This expense reference has already been recorded")
    doc = {
        "warehouseId": ObjectId(payload.warehouseId),
        "expenseType": payload.expenseType.strip(),
        "amount": round(payload.amount, 2),
        "description": payload.description.strip(),
        "reference": payload.reference.strip(),
        "orderId": ObjectId(payload.orderId) if payload.orderId else None,
        "transferId": payload.transferId,
        "incurredAt": payload.incurredAt or datetime.utcnow(),
        "recordedBy": ObjectId(str(current_user["_id"])),
        "status": "recorded",
        "createdAt": datetime.utcnow(),
        "updatedAt": datetime.utcnow(),
    }
    expense_id = await repository.create(doc)
    if not expense_id:
        raise HTTPException(status_code=500, detail="Could not record warehouse expense")
    from app.services.ledger_service import ledger_service
    await ledger_service.record(
        amount=payload.amount,
        direction="debit",
        entry_type="warehouse_expense",
        order_id=payload.orderId,
        reference=f"warehouse_expense:{payload.reference}",
        created_by=str(current_user["_id"]),
        metadata={"warehouseId": payload.warehouseId, "expenseType": payload.expenseType, "transferId": payload.transferId},
    )
    return {"success": True, "data": {"id": expense_id, **doc, "warehouseId": payload.warehouseId, "orderId": payload.orderId}}


@router.get("/admin/warehouse-expenses")
async def list_warehouse_expenses(
    warehouseId: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=1000),
    current_user: dict = Depends(get_current_user),
):
    _admin(current_user)
    query: Dict[str, Any] = {"deletedAt": None}
    if warehouseId:
        if not ObjectId.is_valid(warehouseId):
            raise HTTPException(status_code=400, detail="Invalid warehouse ID")
        query["warehouseId"] = ObjectId(warehouseId)
    rows = await BaseRepository("warehouse_financial_expenses").find_many(query, sort=[("incurredAt", -1)], limit=limit)
    for row in rows:
        row["id"] = str(row.pop("_id"))
        row["warehouseId"] = str(row["warehouseId"])
        row["recordedBy"] = str(row["recordedBy"])
        if row.get("orderId"):
            row["orderId"] = str(row["orderId"])
    return {"success": True, "data": rows}


@router.get("/admin/overview")
async def financial_overview(current_user: dict = Depends(get_current_user)):
    _admin(current_user)
    payments = BaseRepository("payments")
    splits = BaseRepository("payment_splits")
    settlements = BaseRepository("settlements")
    ledger = BaseRepository("ledger_entries")
    route_payouts = BaseRepository("route_payouts")
    warehouse_expenses = BaseRepository("warehouse_financial_expenses")
    orders = BaseRepository("orders")

    payment_rows = await payments.find_many({"deletedAt": None}, limit=10000)
    split_rows = await splits.find_many({"deletedAt": None}, limit=10000)
    settlement_rows = await settlements.find_many({"deletedAt": None}, limit=10000)
    payout_rows = await route_payouts.find_many({"deletedAt": None}, limit=10000)
    expense_rows = await warehouse_expenses.find_many({"deletedAt": None}, limit=10000)
    ledger_rows = await ledger.find_many({"deletedAt": None}, limit=20000)
    order_rows = await orders.find_many({"deletedAt": None}, limit=10000)

    paid_payments = [p for p in payment_rows if str(p.get("status", "")).lower() in ("success", "succeeded", "paid", "completed")]
    sum_amount = lambda rows, field: round(sum(float(row.get(field) or 0) for row in rows), 2)
    platform_commission = sum_amount([r for r in ledger_rows if r.get("type") == "platform_commission" and r.get("direction") == "credit"], "amount")
    refunds = sum_amount([r for r in ledger_rows if r.get("type") == "refund" and r.get("direction") == "credit"], "amount")
    route_total = sum_amount(payout_rows, "totalPayout")
    warehouse_total = sum_amount(expense_rows, "amount")
    settlement_pending = sum_amount([r for r in settlement_rows if r.get("status") not in ("paid", "reversed")], "amount")
    return {"success": True, "data": {
        "currency": "INR",
        "grossCollections": sum_amount(paid_payments, "amount"),
        "paidPaymentCount": len(paid_payments),
        "orderCount": len(order_rows),
        "grossPlatformCommissionLedger": platform_commission,
        "refundLedgerCredits": refunds,
        "providerRoutePayouts": route_total,
        "deliveryRoutePayouts": sum_amount([p for p in payout_rows if p.get("providerType") == "delivery"], "totalPayout"),
        "transportRoutePayouts": sum_amount([p for p in payout_rows if p.get("providerType") == "transport"], "totalPayout"),
        "warehouseExpenses": warehouse_total,
        "pendingSettlements": settlement_pending,
        "settlementCount": len(settlement_rows),
        "routePayoutCount": len(payout_rows),
        "warehouseExpenseCount": len(expense_rows),
        "ledgerEntryCount": len(ledger_rows),
        "generatedAt": datetime.utcnow(),
    }}
