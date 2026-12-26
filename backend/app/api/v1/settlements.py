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
hub_daily_operations_repository = BaseRepository("hub_daily_operations")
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




@router.post("/warehouse/daily-operations")
async def create_hub_daily_operation(payload: dict = Body(...), current_user: dict = Depends(get_current_user)):
    """Record one completed Local Hub delivery shift and its approved costs.

    Order funding is derived from paid orders; the hub cannot manually inflate
    customer collections or the ₹1/kg reserve.
    """
    if current_user.get("role") not in ("warehouse", "admin"):
        raise HTTPException(status_code=403, detail="Only Local Hub warehouse managers can record daily operations")
    from app.repositories.order_repository import order_repository
    from app.repositories.delivery_repository import delivery_repository
    from app.services.financial_rules_service import load_financial_rules

    shift_id = str(payload.get("shiftId") or "").strip()
    shift_date = str(payload.get("shiftDate") or "").strip()
    partner_profile_id = str(payload.get("deliveryPartnerId") or "").strip()
    order_ids = list(dict.fromkeys(str(value) for value in (payload.get("orderIds") or []) if value))
    if not shift_id or not shift_date or not partner_profile_id or not order_ids:
        raise HTTPException(status_code=400, detail="Shift ID, shift date, delivery partner and completed order IDs are required")
    if not ObjectId.is_valid(partner_profile_id) or not ObjectId.is_valid(shift_id):
        raise HTTPException(status_code=400, detail="Shift ID and delivery partner ID must be valid IDs")
    try:
        datetime.strptime(shift_date, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="Shift date must use YYYY-MM-DD")
    existing = await hub_daily_operations_repository.find_one({
        "shiftId": ObjectId(shift_id), "deletedAt": None
    })
    if existing:
        raise HTTPException(status_code=409, detail="A daily operation record already exists for this shift")

    warehouse = None
    if current_user.get("role") == "warehouse":
        warehouse = await warehouse_repository.get_by_user_id(str(current_user["_id"]))
    else:
        warehouse_id = str(payload.get("warehouseId") or "")
        if ObjectId.is_valid(warehouse_id):
            warehouse = await warehouse_repository.get_by_id(warehouse_id)
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse / Local Hub profile not found")

    partner = await delivery_repository.get_by_id(partner_profile_id)
    if not partner:
        raise HTTPException(status_code=404, detail="Delivery partner profile not found")

    orders = []
    for order_id in order_ids:
        if not ObjectId.is_valid(order_id):
            raise HTTPException(status_code=400, detail=f"Invalid order ID: {order_id}")
        order = await order_repository.get_by_id(order_id)
        if not order:
            raise HTTPException(status_code=404, detail=f"Order {order_id} was not found")
        if str(order.get("paymentStatus", "")).lower() not in ("success", "paid", "completed"):
            raise HTTPException(status_code=400, detail=f"Order {order.get('orderNumber', order_id)} is not paid")
        if str(order.get("deliveryPartnerId") or "") != partner_profile_id:
            raise HTTPException(status_code=400, detail=f"Order {order.get('orderNumber', order_id)} is not assigned to this delivery partner")
        orders.append(order)

    all_recorded_orders = await hub_daily_operations_repository.find_many({"deletedAt": None}, limit=10000)
    already_used = {
        str(value)
        for row in all_recorded_orders
        for value in (row.get("orderIds") or [])
    }
    duplicate_orders = [order for order in orders if str(order["_id"]) in already_used]
    if duplicate_orders:
        raise HTTPException(status_code=409, detail="One or more orders are already included in a daily hub operation")

    transport_pool = round(sum(float(order.get("transportFundingPool") or 0) for order in orders), 2)
    weight_contribution = round(sum(float(order.get("deliveryChargeAllocation") or 0) for order in orders), 2)
    rules = await load_financial_rules()
    daily_partner_pay = round(float(payload.get("partnerDailyPay", rules.get("dailyDeliveryPartnerPayment", 1000))), 2)
    fuel = round(float(payload.get("approvedFuelAmount") or 0), 2)
    farm_collection = round(float(payload.get("farmCollectionTransportAmount") or 0), 2)
    other_costs = round(float(payload.get("otherApprovedTransportCosts") or 0), 2)
    if min(daily_partner_pay, fuel, farm_collection, other_costs) < 0:
        raise HTTPException(status_code=400, detail="Daily payment and approved costs cannot be negative")
    if daily_partner_pay > 10000 or fuel > 10000 or farm_collection > 100000 or other_costs > 100000:
        raise HTTPException(status_code=400, detail="One or more daily amounts exceed the permitted limit")

    transport_costs = round(daily_partner_pay + fuel + farm_collection + other_costs, 2)
    transport_shortfall = round(max(0.0, transport_costs - transport_pool), 2)
    remaining_transport_balance = round(max(0.0, transport_pool - transport_costs), 2)
    platform_maintenance_reserve = round(weight_contribution + remaining_transport_balance, 2)
    doc = {
        "shiftId": ObjectId(shift_id),
        "shiftDate": shift_date,
        "warehouseId": warehouse["_id"],
        "deliveryPartnerId": partner["_id"],
        "deliveryPartnerUserId": ObjectId(str(partner.get("userId"))) if partner.get("userId") and ObjectId.is_valid(str(partner.get("userId"))) else None,
        "orderIds": [order["_id"] for order in orders],
        "orderCount": len(orders),
        "transportFundingPool": transport_pool,
        "customerWeightContributionReserve": weight_contribution,
        "partnerDailyPay": daily_partner_pay,
        "approvedFuelAmount": fuel,
        "farmCollectionTransportAmount": farm_collection,
        "otherApprovedTransportCosts": other_costs,
        "totalTransportCosts": transport_costs,
        "transportShortfall": transport_shortfall,
        "remainingTransportBalance": remaining_transport_balance,
        "platformMaintenanceReserve": platform_maintenance_reserve,
        "partnerPayoutStatus": "pending",
        "farmCollectionPayoutStatus": "pending" if farm_collection > 0 else "not_applicable",
        "status": "recorded",
        "notes": str(payload.get("notes") or "").strip(),
        "recordedBy": ObjectId(str(current_user["_id"])),
        "createdAt": datetime.utcnow(),
        "updatedAt": datetime.utcnow(),
    }
    operation_id = await hub_daily_operations_repository.create(doc)
    if not operation_id:
        raise HTTPException(status_code=500, detail="Could not save the Local Hub daily operation")
    return {"success": True, "data": {
        "id": operation_id, "shiftId": shift_id, "orderCount": len(orders),
        "transportFundingPool": transport_pool,
        "customerWeightContributionReserve": weight_contribution,
        "partnerDailyPay": daily_partner_pay,
        "approvedFuelAmount": fuel,
        "farmCollectionTransportAmount": farm_collection,
        "totalTransportCosts": transport_costs,
        "transportShortfall": transport_shortfall,
        "remainingTransportBalance": remaining_transport_balance,
        "platformMaintenanceReserve": platform_maintenance_reserve,
        "partnerPayoutStatus": "pending",
    }}


@router.get("/warehouse/daily-operations")
async def list_hub_daily_operations(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") not in ("warehouse", "admin"):
        raise HTTPException(status_code=403, detail="Only Local Hub warehouse managers can view daily operations")
    query = {"deletedAt": None}
    if current_user.get("role") == "warehouse":
        warehouse = await warehouse_repository.get_by_user_id(str(current_user["_id"]))
        if not warehouse:
            raise HTTPException(status_code=404, detail="Warehouse profile not found")
        query["warehouseId"] = warehouse["_id"]
    rows = await hub_daily_operations_repository.find_many(query, sort=[("createdAt", -1)], limit=300)
    for row in rows:
        row["id"] = str(row.pop("_id"))
        for key in ("shiftId", "warehouseId", "deliveryPartnerId", "deliveryPartnerUserId", "recordedBy"):
            if row.get(key) is not None:
                row[key] = str(row[key])
        row["orderIds"] = [str(value) for value in (row.get("orderIds") or [])]
    return {"success": True, "data": rows}


@router.put("/warehouse/daily-operations/{operation_id}/settle")
async def settle_hub_daily_operation(operation_id: str, payload: dict = Body(...), current_user: dict = Depends(get_current_user)):
    if current_user.get("role") not in ("warehouse", "admin"):
        raise HTTPException(status_code=403, detail="Only Local Hub warehouse managers can record daily payouts")
    if not ObjectId.is_valid(operation_id):
        raise HTTPException(status_code=400, detail="Invalid daily operation ID")
    row = await hub_daily_operations_repository.get_by_id(operation_id)
    if not row:
        raise HTTPException(status_code=404, detail="Daily operation record not found")
    if current_user.get("role") == "warehouse":
        warehouse = await warehouse_repository.get_by_user_id(str(current_user["_id"]))
        if not warehouse or str(warehouse["_id"]) != str(row.get("warehouseId")):
            raise HTTPException(status_code=403, detail="This daily operation belongs to another warehouse")
    partner_reference = str(payload.get("partnerPayoutReference") or "").strip()
    farm_reference = str(payload.get("farmCollectionPayoutReference") or "").strip()
    if not partner_reference:
        raise HTTPException(status_code=400, detail="Partner payment reference is required to record the daily payment")
    if float(row.get("farmCollectionTransportAmount") or 0) > 0 and not farm_reference:
        raise HTTPException(status_code=400, detail="Farm collection transport payment reference is required")
    await hub_daily_operations_repository.update({"_id": ObjectId(operation_id)}, {
        "partnerPayoutStatus": "paid",
        "partnerPayoutReference": partner_reference,
        "partnerPaidAt": datetime.utcnow(),
        "partnerPaidBy": ObjectId(str(current_user["_id"])),
        "farmCollectionPayoutStatus": "paid" if farm_reference else row.get("farmCollectionPayoutStatus", "not_applicable"),
        "farmCollectionPayoutReference": farm_reference or None,
        "farmCollectionPaidAt": datetime.utcnow() if farm_reference else None,
        "status": "settled",
        "updatedAt": datetime.utcnow(),
    })
    updated = await hub_daily_operations_repository.get_by_id(operation_id)
    return {"success": True, "data": {
        "id": operation_id, "partnerPayoutStatus": updated.get("partnerPayoutStatus"),
        "farmCollectionPayoutStatus": updated.get("farmCollectionPayoutStatus"),
        "partnerPayoutReference": updated.get("partnerPayoutReference"),
        "farmCollectionPayoutReference": updated.get("farmCollectionPayoutReference"),
        "status": updated.get("status"),
    }}

@router.get("/admin/financial-summary")
async def admin_financial_summary(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only admins can view the financial summary")
    payments = await BaseRepository("payments").find_many({"deletedAt": None}, limit=10000)
    settlements = await settlement_repository.find_many({"deletedAt": None}, limit=10000)
    payouts = await route_payout_repository.find_many({"deletedAt": None}, limit=10000)
    expenses = await warehouse_expense_repository.find_many({"deletedAt": None}, limit=10000)
    hub_operations = await hub_daily_operations_repository.find_many({"deletedAt": None}, limit=10000)
    ledger = await ledger_repository.find_many({"deletedAt": None}, limit=20000)
    paid_payments = [p for p in payments if str(p.get("status", "")).lower() in ("success", "succeeded", "paid", "completed")]
    return {"success": True, "data": {
        "collections": round(sum(float(p.get("amount") or 0) for p in paid_payments), 2),
        "paymentCount": len(paid_payments),
        "grossCommission": round(sum(float((e.get("metadata") or {}).get("grossCommissionAmount") or e.get("amount") or 0) for e in ledger if e.get("type") == "platform_commission" and e.get("direction") == "credit"), 2),
        "settlements": {state: {"count": sum(1 for row in settlements if row.get("status") == state), "amount": round(sum(float(row.get("amount") or 0) for row in settlements if row.get("status") == state), 2)} for state in ("pending", "approved", "processing", "paid", "failed", "reversed")},
        "routePayouts": {"count": len(payouts), "amount": round(sum(float(row.get("totalPayout") or 0) for row in payouts), 2), "delivery": round(sum(float(row.get("totalPayout") or 0) for row in payouts if row.get("providerType") == "delivery"), 2), "transport": round(sum(float(row.get("totalPayout") or 0) for row in payouts if row.get("providerType") == "transport"), 2)},
        "warehouseExpenses": {"count": len(expenses), "amount": round(sum(float(row.get("amount") or 0) for row in expenses), 2)},
        "hubDailyOperations": {
            "count": len(hub_operations),
            "partnerPayables": round(sum(float(row.get("partnerDailyPay") or 0) for row in hub_operations), 2),
            "fuel": round(sum(float(row.get("approvedFuelAmount") or 0) for row in hub_operations), 2),
            "farmCollectionTransport": round(sum(float(row.get("farmCollectionTransportAmount") or 0) for row in hub_operations), 2),
            "maintenanceReserve": round(sum(float(row.get("platformMaintenanceReserve") or 0) for row in hub_operations), 2),
            "shortfall": round(sum(float(row.get("transportShortfall") or 0) for row in hub_operations), 2),
            "unpaidPartnerShifts": sum(1 for row in hub_operations if row.get("partnerPayoutStatus") != "paid"),
        },
        "ledgerEntries": len(ledger),
    }}
