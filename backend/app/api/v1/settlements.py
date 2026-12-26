from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Body
from app.api.v1.auth import get_current_user
from bson import ObjectId
from datetime import datetime
from app.repositories.base_repository import BaseRepository
from app.repositories.warehouse_repository import warehouse_repository
from app.services.settlement_service import SettlementService, settlement_repository
from app.services.route_payout_service import RoutePayoutService, RoutePayoutError

route_payout_repository = BaseRepository("route_payouts")
warehouse_expense_repository = BaseRepository("warehouse_expenses")
ledger_repository = BaseRepository("ledger_entries")

router = APIRouter()


@router.get("/me")
async def my_settlements(status: Optional[str] = Query(None), current_user: dict = Depends(get_current_user)):
    if current_user.get("role") not in ("farmer", "delivery"):
        raise HTTPException(status_code=403, detail="Only earning parties can view settlements")
    return {"success": True, "data": await SettlementService.list_for_user(str(current_user["_id"]), status)}


@router.get("/admin")
async def admin_settlements(status: Optional[str] = Query(None), current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only admins can access settlements")
    query = {"deletedAt": None}
    if status:
        query["status"] = status
    rows = await settlement_repository.find_many(query, sort=[("createdAt", -1)], limit=500)
    for row in rows:
        row["id"] = str(row["_id"])
        for field in ("paymentId", "orderId", "partyId"):
            if row.get(field):
                row[field] = str(row[field])
    return {"success": True, "data": rows}


@router.put("/admin/{settlement_id}")
async def update_settlement(
    settlement_id: str,
    status: str = Body(..., embed=True),
    note: Optional[str] = Body(None, embed=True),
    payout_reference: Optional[str] = Body(None, embed=True),
    current_user: dict = Depends(get_current_user),
):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only admins can update settlements")
    try:
        row = await SettlementService.admin_update(
            settlement_id, status, str(current_user["_id"]), note, payout_reference
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not row:
        raise HTTPException(status_code=400, detail="Invalid settlement or status")
    row["id"] = str(row["_id"])
    return {"success": True, "data": row}


@router.post("/admin/route-payouts")
async def create_route_payout(payload: dict = Body(...), current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only admins can approve route payouts")
    try:
        payout = await RoutePayoutService.create_verified_payout(payload, str(current_user["_id"]))
    except (RoutePayoutError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    payout["id"] = str(payout.get("_id", ""))
    payout.pop("_id", None)
    for key in ("providerId", "providerUserId", "approvedBy"):
        if payout.get(key) is not None:
            payout[key] = str(payout[key])
    return {"success": True, "data": payout}


@router.get("/admin/route-payouts")
async def list_route_payouts(
    status: Optional[str] = Query(None),
    provider_type: Optional[str] = Query(None, alias="providerType"),
    current_user: dict = Depends(get_current_user),
):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only admins can view route payouts")
    query = {"deletedAt": None}
    if status:
        query["status"] = status
    if provider_type:
        query["providerType"] = provider_type
    rows = await route_payout_repository.find_many(query, sort=[("createdAt", -1)], limit=1000)
    for row in rows:
        row["id"] = str(row.pop("_id"))
        for key in ("providerId", "providerUserId", "approvedBy"):
            if row.get(key) is not None:
                row[key] = str(row[key])
    return {"success": True, "data": rows}


@router.post("/warehouse/expenses")
async def record_warehouse_expense(payload: dict = Body(...), current_user: dict = Depends(get_current_user)):
    if current_user.get("role") not in ("warehouse", "admin"):
        raise HTTPException(status_code=403, detail="Only warehouse managers can record warehouse expenses")
    amount = round(float(payload.get("amount") or 0), 2)
    category = str(payload.get("category") or "").strip().lower()
    description = str(payload.get("description") or "").strip()
    if amount <= 0 or not category or not description:
        raise HTTPException(status_code=400, detail="Positive amount, category and description are required")
    warehouse = None
    if current_user.get("role") == "warehouse":
        warehouse = await warehouse_repository.get_by_user_id(str(current_user["_id"]))
        if not warehouse:
            raise HTTPException(status_code=404, detail="Warehouse profile not found")
    else:
        warehouse_id = str(payload.get("warehouseId") or "")
        if not ObjectId.is_valid(warehouse_id):
            raise HTTPException(status_code=400, detail="Admin must specify a valid warehouseId")
        warehouse = await warehouse_repository.get_by_id(warehouse_id)
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    allowed = {"handling", "storage", "transfer", "packaging", "utilities", "maintenance", "other"}
    if category not in allowed:
        raise HTTPException(status_code=400, detail="Unsupported warehouse expense category")
    doc = {
        "warehouseId": warehouse["_id"],
        "recordedBy": ObjectId(str(current_user["_id"])),
        "category": category,
        "description": description,
        "amount": amount,
        "currency": "INR",
        "reference": str(payload.get("reference") or "").strip() or None,
        "orderId": ObjectId(str(payload["orderId"])) if payload.get("orderId") and ObjectId.is_valid(str(payload["orderId"])) else None,
        "status": "recorded",
        "createdAt": datetime.utcnow(),
        "updatedAt": datetime.utcnow(),
    }
    expense_id = await warehouse_expense_repository.create(doc)
    if not expense_id:
        raise HTTPException(status_code=500, detail="Could not record warehouse expense")
    return {"success": True, "data": {"id": expense_id, "warehouseId": str(warehouse["_id"]), "category": category, "amount": amount, "status": "recorded"}}


@router.get("/warehouse/expenses")
async def list_warehouse_expenses(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") not in ("warehouse", "admin"):
        raise HTTPException(status_code=403, detail="Only warehouse managers can view warehouse expenses")
    query = {"deletedAt": None}
    if current_user.get("role") == "warehouse":
        warehouse = await warehouse_repository.get_by_user_id(str(current_user["_id"]))
        if not warehouse:
            raise HTTPException(status_code=404, detail="Warehouse profile not found")
        query["warehouseId"] = warehouse["_id"]
    rows = await warehouse_expense_repository.find_many(query, sort=[("createdAt", -1)], limit=1000)
    for row in rows:
        row["id"] = str(row.pop("_id"))
        for key in ("warehouseId", "recordedBy", "orderId"):
            if row.get(key) is not None:
                row[key] = str(row[key])
    return {"success": True, "data": rows}


@router.get("/admin/financial-summary")
async def admin_financial_summary(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only admins can view the financial summary")
    payments = await BaseRepository("payments").find_many({"deletedAt": None}, limit=10000)
    settlements = await settlement_repository.find_many({"deletedAt": None}, limit=10000)
    payouts = await route_payout_repository.find_many({"deletedAt": None}, limit=10000)
    expenses = await warehouse_expense_repository.find_many({"deletedAt": None}, limit=10000)
    ledger = await ledger_repository.find_many({"deletedAt": None}, limit=20000)
    paid_payments = [p for p in payments if str(p.get("status", "")).lower() in ("success", "succeeded", "paid", "completed")]
    return {"success": True, "data": {
        "collections": round(sum(float(p.get("amount") or 0) for p in paid_payments), 2),
        "paymentCount": len(paid_payments),
        "grossCommission": round(sum(float((e.get("metadata") or {}).get("grossCommissionAmount") or e.get("amount") or 0) for e in ledger if e.get("type") == "platform_commission" and e.get("direction") == "credit"), 2),
        "settlements": {state: {"count": sum(1 for row in settlements if row.get("status") == state), "amount": round(sum(float(row.get("amount") or 0) for row in settlements if row.get("status") == state), 2)} for state in ("pending", "approved", "processing", "paid", "failed", "reversed")},
        "routePayouts": {"count": len(payouts), "amount": round(sum(float(row.get("totalPayout") or 0) for row in payouts), 2), "delivery": round(sum(float(row.get("totalPayout") or 0) for row in payouts if row.get("providerType") == "delivery"), 2), "transport": round(sum(float(row.get("totalPayout") or 0) for row in payouts if row.get("providerType") == "transport"), 2)},
        "warehouseExpenses": {"count": len(expenses), "amount": round(sum(float(row.get("amount") or 0) for row in expenses), 2)},
        "ledgerEntries": len(ledger),
    }}
