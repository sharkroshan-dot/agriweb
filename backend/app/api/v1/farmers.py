from fastapi import APIRouter, Depends, HTTPException, status, Query
from fastapi.responses import StreamingResponse
from typing import Optional
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import asyncio

from pydantic import BaseModel, Field
from bson import ObjectId

from app.api.v1.auth import get_current_user
from app.database.mongodb import MongoDB
from app.services.analytics_service import AnalyticsService
from app.services.farmer_service import FarmerService
from app.services.order_service import OrderService
from app.services.product_service import ProductService
from app.repositories.order_repository import order_repository
from app.repositories.product_repository import product_repository
from app.repositories.inventory_repository import inventory_repository
from app.repositories.analytics_repository import _build_revenue_trend
from app.repositories.delivery_repository import delivery_repository
from app.repositories.delivery_assignment_repository import delivery_assignment_repository
from app.repositories.payment_repository import payment_repository
from app.repositories.payment_split_repository import payment_split_repository
from app.repositories.wallet_repository import wallet_repository, wallet_transaction_repository
from app.repositories.withdrawal_repository import withdrawal_repository
from app.services.user_service import UserService
from app.services.notification_service import NotificationService
from app.schemas.notification import NotificationType, NotificationPriority
from app.repositories.user_repository import user_repository
from app.schemas.order import OrderStatusUpdate, PaymentStatus, DeliveryType
from app.utils.delivery_map_events import delivery_map_event_broker
from app.services.delivery_job_service import (
    delivery_job_repository,
    build_job_document,
    serialize_job_for_farmer,
    eligible_partners_for_job,
    job_weight_kg,
    job_earnings,
    JOB_DEFAULT_EXPIRY_MINUTES,
)
from app.repositories.delivery_job_repository import (
    JOB_OPEN,
    JOB_ACCEPTED,
    JOB_DELIVERED,
    JOB_NO_PARTNER_FOUND,
)
from app.services.farmer_settings_service import farmer_settings_service
from app.services.logistics_routing_service import apply_partner_route, is_packed_farmer_order
from app.services.delivery_priority_service import calculate_order_delivery_priority
from app.ai.models.route_optimization import route_optimization_model
from collections import Counter
import math
import httpx
import logging

logger = logging.getLogger(__name__)

class FarmerReturnDecisionRequest(BaseModel):
    decision: str = Field(..., pattern="^(accept|reject)$")
    notes: Optional[str] = Field(None, max_length=1000)

class UpdateFarmerProfileRequest(BaseModel):
    farmName: Optional[str] = None
    ownerName: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    city: Optional[str] = None
    weeklyPickupWindow: Optional[str] = None
    farmAddress: Optional[str] = None
    farmVillage: Optional[str] = Field(None, max_length=120)
    farmTaluk: Optional[str] = Field(None, max_length=120)
    pickupInstructions: Optional[str] = None
    profileImage: Optional[str] = None

router = APIRouter()

@router.get("/me/warehouse-returns")
async def get_warehouse_returns(current_user: dict = Depends(get_current_user)):
    """List warehouse -> farmer return requests awaiting farmer action."""
    _ensure_farmer(current_user)
    transfers = MongoDB.get_collection("warehouse_farmer_transfers")
    rows = await transfers.find({
        "farmerId": ObjectId(str(current_user["_id"])),
        "direction": "warehouse_to_farmer",
        "deletedAt": None,
    }).sort("createdAt", -1).to_list(length=200)
    for row in rows:
        row["id"] = str(row["_id"])
        row["_id"] = str(row["_id"])
        for key in ("orderId", "farmerId", "warehouseId", "createdBy"):
            if row.get(key) is not None:
                row[key] = str(row[key])
    return {"success": True, "data": {"returns": rows}}


@router.put("/me/warehouse-returns/{transfer_id}/receive")
async def receive_warehouse_return(
    transfer_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Farmer confirms physical receipt of a warehouse return."""
    _ensure_farmer(current_user)
    if not ObjectId.is_valid(transfer_id):
        raise HTTPException(status_code=400, detail="Invalid return transfer ID")
    transfers = MongoDB.get_collection("warehouse_farmer_transfers")
    transfer = await transfers.find_one({
        "_id": ObjectId(transfer_id),
        "farmerId": ObjectId(str(current_user["_id"])),
        "direction": "warehouse_to_farmer",
        "deletedAt": None,
    })
    if not transfer:
        raise HTTPException(status_code=404, detail="Warehouse return not found")
    if transfer.get("status") != "in_transit_to_farmer":
        raise HTTPException(status_code=400, detail="Return is not currently in transit")

    now = datetime.utcnow()
    await transfers.update_one({"_id": transfer["_id"]}, {"$set": {
        "status": "received_by_farmer",
        "receivedAt": now,
        "updatedAt": now,
    }})
    await order_repository.update({"_id": transfer["orderId"]}, {
        "transferStatus": "warehouse_to_farmer_received",
        "warehouseReturnStatus": "received_by_farmer",
        "warehouseReturnReceivedAt": now,
        "updatedAt": now,
    })
    try:
        await order_repository.append_tracking_event(
            str(transfer["orderId"]), "warehouse_return_received",
            "Warehouse return received by farmer",
            "The farmer confirmed receipt of the returned shipment.",
            actor_id=str(current_user["_id"]), actor_role="farmer",
            metadata={"transferId": transfer_id},
        )
    except Exception:
        logger.exception("Failed to append warehouse return receipt event")
    return {"success": True, "data": {"transferId": transfer_id, "status": "received_by_farmer"}}


@router.put("/me/warehouse-returns/{transfer_id}")
async def decide_warehouse_return(
    transfer_id: str,
    payload: FarmerReturnDecisionRequest,
    current_user: dict = Depends(get_current_user),
):
    """Farmer accepts/rejects a warehouse return request."""
    _ensure_farmer(current_user)
    if not ObjectId.is_valid(transfer_id):
        raise HTTPException(status_code=400, detail="Invalid return transfer ID")

    transfers = MongoDB.get_collection("warehouse_farmer_transfers")
    transfer = await transfers.find_one({
        "_id": ObjectId(transfer_id),
        "farmerId": ObjectId(str(current_user["_id"])),
        "direction": "warehouse_to_farmer",
        "deletedAt": None,
    })
    if not transfer:
        raise HTTPException(status_code=404, detail="Warehouse return request not found")
    if transfer.get("status") != "pending_farmer_acceptance":
        raise HTTPException(status_code=409, detail="This return request has already been decided")

    now = datetime.utcnow()
    accepted = payload.decision == "accept"
    new_status = "accepted" if accepted else "rejected"
    await transfers.update_one(
        {"_id": transfer["_id"]},
        {"$set": {
            "status": new_status,
            "farmerDecision": payload.decision,
            "farmerNotes": payload.notes,
            "farmerDecidedAt": now,
            "updatedAt": now,
        }},
    )

    order = await order_repository.get_by_id(str(transfer["orderId"]))
    if order:
        order_update = {
            "warehouseReturnStatus": new_status,
            "warehouseReturnFarmerDecidedAt": now,
            "warehouseReturnFarmerNotes": payload.notes,
            "updatedAt": now,
        }
        if accepted:
            order_update.update({
                "transferStatus": "warehouse_to_farmer_accepted",
                "orderStatus": "processing",
            })
        else:
            order_update["transferStatus"] = "warehouse_to_farmer_rejected"
        await order_repository.update({"_id": transfer["orderId"]}, order_update)
        try:
            await order_repository.append_tracking_event(
                str(transfer["orderId"]),
                "warehouse_return_decision",
                "Warehouse return decision",
                f"Farmer {payload.decision}ed the warehouse return request.",
                actor_id=str(current_user["_id"]),
                actor_role="farmer",
                metadata={"transferId": transfer_id, "decision": payload.decision},
            )
        except Exception:
            logger.exception("Failed to append warehouse return tracking event")

        warehouse = None
        try:
            from app.repositories.warehouse_repository import warehouse_repository
            warehouse = await warehouse_repository.get_by_id(str(transfer["warehouseId"]))
        except Exception:
            pass
        if warehouse and warehouse.get("managerId"):
            try:
                await NotificationService.create_in_app_notification(
                    str(warehouse["managerId"]),
                    NotificationType.WAREHOUSE,
                    f"Farmer {payload.decision}ed warehouse return",
                    f"Order {order.get('orderNumber', str(transfer['orderId']))}: the farmer has {payload.decision}ed the return request.",
                    data={"type": "warehouse_to_farmer_return_decision", "transferId": transfer_id, "orderId": str(transfer["orderId"])},
                    priority=NotificationPriority.HIGH,
                    mandatory=True,
                )
            except Exception:
                logger.exception("Failed to notify warehouse about farmer return decision")

    return {
        "success": True,
        "data": {"transferId": transfer_id, "status": new_status},
        "message": f"Warehouse return {new_status}.",
    }




def _ensure_farmer(user: dict) -> None:
    if user.get("role") != "farmer":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only farmers can access this endpoint",
        )


@router.get("/me/dashboard")
async def get_my_dashboard(
    period: str = Query("week", description="today, week, month, year"),
    current_user: dict = Depends(get_current_user),
):
    _ensure_farmer(current_user)
    now = datetime.utcnow()
    if period == "today":
        from_date = datetime(now.year, now.month, now.day)
        to_date = from_date + timedelta(days=1)
    elif period == "week":
        from_date = now - timedelta(days=7)
        to_date = now
    elif period == "month":
        from_date = now - timedelta(days=30)
        to_date = now
    elif period == "year":
        from_date = now - timedelta(days=365)
        to_date = now
    else:
        from_date = None
        to_date = None

    farmer_id = str(current_user["_id"])
    summary = await order_repository.get_order_summary(
        farmer_id=farmer_id,
        date_from=from_date,
        date_to=to_date,
    )

    today_revenue = summary.get("totalRevenue", 0)
    if period == "today":
        try:
            today_orders = await order_repository.find_many(
                {"farmerId": ObjectId(farmer_id), "deletedAt": None},
                limit=500
            )
            today_revenue = sum(
                o.get("totalAmount", 0) for o in today_orders
                if o.get("orderDate") and from_date <= o["orderDate"] < to_date
            )
        except Exception:
            today_revenue = summary.get("totalRevenue", 0)

    average_rating = 0.0
    rating_count = 0
    try:
        products = await product_repository.find_many({"farmerId": ObjectId(farmer_id), "deletedAt": None})
        rated = [p.get("ratings", {}) for p in products if (p.get("ratings") or {}).get("count", 0) > 0]
        if rated:
            rating_count = sum(r.get("count", 0) for r in rated)
            average_rating = round(sum(r.get("average", 0) for r in rated) / len(rated), 1)
    except Exception:
        pass

    stats = {
        "totalRevenue": {"value": today_revenue, "change": "+0%", "trend": "up"},
        "totalOrders": {"value": summary.get("totalOrders", 0), "change": "+0%", "trend": "up"},
        "productsSold": {"value": summary.get("deliveredOrders", 0), "change": "+0%", "trend": "up"},
        "averageRating": {"value": average_rating, "ratingCount": rating_count, "change": "+0%", "trend": "up"},
    }

    revenueTrend = []
    try:
        orders_trend = []
        if from_date and to_date:
            orders_trend = await order_repository.find_many({
                "farmerId": ObjectId(farmer_id),
                "orderDate": {"$gte": from_date, "$lte": to_date},
                "deletedAt": None
            })
        revenueTrend = _build_revenue_trend(orders_trend, from_date, to_date, period)
    except Exception:
        revenueTrend = []

    categoryDistribution = []
    try:
        products = await product_repository.find_many({"farmerId": ObjectId(farmer_id), "deletedAt": None})
        cat_counts = {}
        for p in products:
            cat = p.get("category", "Other")
            cat_counts[cat] = cat_counts.get(cat, 0) + 1
        total = sum(cat_counts.values()) or 1
        categoryDistribution = [{"name": c, "value": round(cnt / total * 100)} for c, cnt in cat_counts.items()]
    except Exception:
        categoryDistribution = []

    return {
        "stats": stats,
        "revenueTrend": revenueTrend,
        "categoryDistribution": categoryDistribution,
    }


@router.get("/me/earnings")
async def get_my_earnings(current_user: dict = Depends(get_current_user)):
    _ensure_farmer(current_user)
    user_id = str(current_user["_id"])

    wallet = await wallet_repository.get_by_user_id(user_id)
    available_balance = round(float(wallet.get("balance", 0)), 2) if wallet else 0.0

    today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1, microsecond=0)

    transactions = await wallet_transaction_repository.get_by_user_id(user_id, limit=100)
    total_earnings = 0.0
    today_earnings = 0.0
    week_earnings = 0.0
    month_earnings = 0.0
    recent = []

    for txn in transactions:
        amt = float(txn.get("amount", 0))
        created_at = txn.get("createdAt")
        if txn.get("type") == "credit":
            total_earnings += amt
            if created_at:
                if created_at >= today:
                    today_earnings += amt
                if created_at >= week_start:
                    week_earnings += amt
                if created_at >= month_start:
                    month_earnings += amt
        recent.append({
            "amount": round(amt, 2),
            "type": txn.get("type"),
            "description": txn.get("description"),
            "createdAt": created_at,
        })
        if len(recent) >= 20:
            break

    pending_earnings = round(await payment_split_repository.get_farmer_pending(user_id), 2)
    total_withdrawn = round(await withdrawal_repository.get_pending_total(user_id), 2)

    from app.repositories.pickup_commission_repository import pickup_commission_repository
    outstanding_pickup_commission = round(
        await pickup_commission_repository.get_outstanding_total(user_id), 2
    )

    # Show the farmer-funded farm-to-warehouse collection charge separately
    # from the 5% commission. Direct farmer payments are already settled and
    # therefore excluded from future deductions.
    collection_expenses = MongoDB.get_collection("hub_transport_expenses")
    farmer_expenses = await collection_expenses.find({
        "farmerId": {"$in": [ObjectId(user_id), user_id]},
        "costOwner": "farmer",
        "deletedAt": None,
    }).sort("createdAt", -1).to_list(length=500)
    collection_total = round(sum(float(x.get("amount") or 0) for x in farmer_expenses), 2)
    collection_deducted = round(sum(float(x.get("farmerDeductedAmount") or 0) for x in farmer_expenses), 2)
    collection_remaining = round(sum(float(x.get("farmerDeductionRemaining") or 0) for x in farmer_expenses if x.get("farmerDeductionStatus") in ("approved", "partially_deducted")), 2)
    collection_pending = round(sum(float(x.get("amount") or 0) for x in farmer_expenses if x.get("farmerDeductionStatus") == "pending_approval"), 2)
    collection_direct_paid = round(sum(float(x.get("amount") or 0) for x in farmer_expenses if x.get("farmerDeductionStatus") == "settled_directly" or x.get("status") == "paid_directly"), 2)
    collection_history = [{
        "id": str(x["_id"]),
        "collectionReference": x.get("collectionReference") or x.get("orderNumber") or "Farm collection",
        "transporterName": x.get("transporterName") or "Collection transporter",
        "productName": x.get("productName") or "Farm produce",
        "quantity": round(float(x.get("quantity") or 0), 2),
        "amount": round(float(x.get("amount") or 0), 2),
        "deductedAmount": round(float(x.get("farmerDeductedAmount") or 0), 2),
        "remainingDeduction": round(float(x.get("farmerDeductionRemaining") or 0), 2),
        "deductionStatus": x.get("farmerDeductionStatus") or "pending_approval",
        "paymentStatus": x.get("status") or "pending",
        "farmerPaidDirectly": bool(x.get("farmerPaidDirectly")),
        "farmerPaymentReference": x.get("farmerPaymentReference"),
        "createdAt": x.get("createdAt"),
    } for x in farmer_expenses]

    # Trip-based farm collection allocations. These are displayed separately
    # from legacy individual expense records to prevent duplicate deductions.
    trip_collection = MongoDB.get_collection("farm_collection_trips")
    trip_rows = await trip_collection.find({
        "farmerAllocations.farmerId": user_id,
        "status": {"$in": ["reconciled", "paid"]},
        "deletedAt": None,
    }).sort("createdAt", -1).to_list(length=500)
    trip_history = []
    trip_expected = trip_recovered = trip_remaining = trip_shortfall = 0.0
    for trip in trip_rows:
        allocation = next((item for item in (trip.get("farmerAllocations") or []) if str(item.get("farmerId")) == user_id), None)
        if not allocation:
            continue
        expected = round(float(allocation.get("approvedRecoveryAmount") or 0), 2)
        recovered = round(float(allocation.get("recoveredAmount") or 0), 2)
        remaining = round(float(allocation.get("remainingRecovery") or max(expected - recovered, 0)), 2)
        trip_expected += expected
        trip_recovered += recovered
        trip_remaining += remaining
        trip_shortfall += round(float(trip.get("recoveryShortfall") or 0) * (float(allocation.get("weightKg") or 0) / max(float(trip.get("totalWeightKg") or 1), 1)), 2)
        trip_history.append({
            "id": str(trip["_id"]),
            "vehicle": trip.get("vehicleLabel") or trip.get("vehicleType") or "Collection vehicle",
            "transporterName": trip.get("transporterName") or "Collection transporter",
            "collectionReferences": allocation.get("references") or [],
            "weightKg": round(float(allocation.get("weightKg") or 0), 2),
            "actualTripCost": round(float(trip.get("actualCost") or 0), 2),
            "allocatedShare": round(float(allocation.get("shareAmount") or 0), 2),
            "approvedRecovery": expected,
            "recoveredAmount": recovered,
            "remainingRecovery": remaining,
            "recoveryStatus": allocation.get("recoveryStatus") or "pending",
            "recoveryShortfall": round(float(trip.get("recoveryShortfall") or 0), 2),
            "shortfallWarning": bool(trip.get("shortfallWarning")),
            "status": trip.get("status"),
            "createdAt": trip.get("createdAt"),
        })
    trip_collection_summary = {
        "allocatedShare": round(sum(float((next((item for item in (trip.get("farmerAllocations") or []) if str(item.get("farmerId")) == user_id), {}) or {}).get("shareAmount") or 0) for trip in trip_rows), 2),
        "approvedRecovery": round(trip_expected, 2),
        "recoveredAmount": round(trip_recovered, 2),
        "remainingRecovery": round(trip_remaining, 2),
        "unrecoveredTripShortfall": round(trip_shortfall, 2),
        "history": trip_history,
    }

    withdrawals = await withdrawal_repository.get_by_user_id(user_id, limit=20)
    withdrawal_list = []
    for w in withdrawals:
        withdrawal_list.append({
            "id": str(w["_id"]),
            "amount": round(float(w.get("amount", 0)), 2),
            "status": w.get("status"),
            "razorpayPayoutId": w.get("razorpayPayoutId"),
            "simulated": bool(w.get("simulated", False)),
            "bankAccount": w.get("bankAccount") or {},
            "createdAt": w.get("createdAt"),
        })

    return {
        "success": True,
        "data": {
            "totalEarnings": round(total_earnings, 2),
            "todayEarnings": round(today_earnings, 2),
            "weekEarnings": round(week_earnings, 2),
            "monthEarnings": round(month_earnings, 2),
            "pendingEarnings": pending_earnings,
            "availableBalance": available_balance,
            "totalWithdrawn": total_withdrawn,
            "outstandingPickupCommission": outstanding_pickup_commission,
            "farmCollectionTransport": {
                "tripBased": trip_collection_summary,
                "totalRecorded": collection_total,
                "deductedFromSettlements": collection_deducted,
                "approvedPendingDeduction": collection_remaining,
                "awaitingAdminApproval": collection_pending,
                "paidDirectlyByFarmer": collection_direct_paid,
                "history": collection_history,
            },
            "recentTransactions": recent,
            "withdrawals": withdrawal_list,
        }
    }


@router.get("/me/orders")
async def get_my_orders(
    status: Optional[str] = None,
    page: int = Query(1, ge=1),
    limit: int = Query(500, ge=1, le=500),
    current_user: dict = Depends(get_current_user),
):
    _ensure_farmer(current_user)
    skip = (page - 1) * limit
    orders = await order_repository.get_by_farmer(str(current_user["_id"]), skip, limit, status)
    total_filter = {"farmerId": current_user["_id"], "deletedAt": None}
    if status:
        total_filter["orderStatus"] = status
    total = await order_repository.count(total_filter)

    for order in orders:
        order["id"] = str(order["_id"])
        order["_id"] = str(order["_id"])
        if order.get("deliveryPartnerId"):
            try:
                partner = await delivery_repository.get_by_id(str(order["deliveryPartnerId"]))
                if partner:
                    user = await UserService.get_user_by_id(str(partner.get("userId")))
                    if user:
                        order["deliveryPartnerName"] = f"{user.get('firstName', '')} {user.get('lastName', '')}".strip()
            except Exception:
                pass

    return {
        "success": True,
        "data": {
            "orders": orders,
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "totalPages": (total + limit - 1) // limit,
            },
        },
    }


@router.get("/me/top-products")
async def get_my_top_products(
    limit: int = Query(10, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
):
    _ensure_farmer(current_user)
    products = await product_repository.get_by_farmer(
        str(current_user["_id"]), 0, limit,
        include_inactive=True, include_basket_only=True
    )
    for product in products:
        product["id"] = str(product["_id"])
        product["_id"] = str(product["_id"])

    return {
        "success": True,
        "data": {
            "products": products,
        },
    }


@router.get("/me/products")
async def get_my_products(
    search: Optional[str] = None,
    status: Optional[str] = None,
    include_basket_only: bool = Query(False, alias="includeBasketOnly"),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
):
    _ensure_farmer(current_user)
    skip = (page - 1) * limit
    products, total = await ProductService.get_farmer_products(
        str(current_user["_id"]), skip, limit, include_inactive=True, include_basket_only=include_basket_only
    )

    if search:
        search_lower = search.lower()
        products = [
            product
            for product in products
            if search_lower in str(product.get("name", "")).lower()
            or search_lower in str(product.get("category", "")).lower()
        ]

    # Build stock map for out-of-stock detection
    inventory_list = await inventory_repository.get_by_farmer(str(current_user["_id"]))
    stock_map = {
        str(inv["product_id"]): {
            "total": inv.get("total_stock", 0) or 0,
            "reserved": inv.get("reserved_stock", 0) or 0,
            "sold": inv.get("sold_stock", 0) or 0,
        }
        for inv in inventory_list
    }

    # Count orders placed per product (exact, one aggregation)
    order_counts = {}
    product_oids = [ObjectId(str(p["_id"])) for p in products]
    if product_oids:
        pipeline = [
            {"$match": {"items.productId": {"$in": product_oids}}},
            {"$unwind": "$items"},
            {"$match": {"items.productId": {"$in": product_oids}}},
            {"$group": {"_id": "$items.productId", "count": {"$sum": 1}}},
        ]
        for row in await order_repository.aggregate(pipeline):
            order_counts[str(row["_id"])] = row["count"]

    def effective_status(product: dict) -> str:
        stock = stock_map.get(str(product["_id"]))
        if stock is not None:
            available = stock["total"] - stock["reserved"] - stock["sold"]
        else:
            available = product.get("quantity", 0) or 0
        if available <= 0:
            return "out_of_stock"
        if not product.get("isActive", True):
            return "inactive"
        return product.get("status") or ("active" if product.get("isActive", True) else "inactive")

    if status and status != "all":
        products = [product for product in products if effective_status(product) == status]

    for p in products:
        p["id"] = str(p["_id"])
        p["_id"] = str(p["_id"])
        stock = stock_map.get(str(p["id"]))
        if stock is not None:
            p["totalStock"] = stock["total"]
            p["reservedQuantity"] = stock["reserved"]
            p["soldQuantity"] = stock["sold"]
            p["availableQuantity"] = max(0, stock["total"] - stock["reserved"] - stock["sold"])
        else:
            p["totalStock"] = p.get("quantity", 0) or 0
            p["reservedQuantity"] = 0
            p["soldQuantity"] = 0
            p["availableQuantity"] = p["totalStock"]
        p["status"] = effective_status(p)
        p["orders"] = order_counts.get(str(p["id"]), 0)
        for k in ("farmerId", "categoryId", "subCategoryId"):
            if k in p and p[k] is not None:
                p[k] = str(p[k])

    return {
        "success": True,
        "data": {
            "products": products,
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "totalPages": (total + limit - 1) // limit,
            },
        },
    }


@router.get("/me/customers")
async def get_my_customers(
    period: str = Query("all", pattern="^(today|week|month|year|all)$"),
    current_user: dict = Depends(get_current_user),
):
    """Return lifetime customer cards and date-filtered customer KPIs."""
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    orders = await order_repository.get_by_farmer(farmer_id, 0, 1000)

    now = datetime.now(ZoneInfo("Asia/Kolkata"))
    if period == "today":
        local_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == "week":
        local_start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == "month":
        local_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    elif period == "year":
        local_start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        local_start = None
    period_start = local_start.astimezone(timezone.utc).replace(tzinfo=None) if local_start else None

    def parse_order_date(value):
        if isinstance(value, datetime):
            return value.replace(tzinfo=None) if value.tzinfo else value
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
            except ValueError:
                return None
        return None

    period_orders = []
    for order in orders:
        order_date = parse_order_date(order.get("orderDate") or order.get("createdAt"))
        if period_start is None or (order_date is not None and order_date >= period_start):
            period_orders.append(order)

    period_customer_counts = Counter(str(order.get("customerId")) for order in period_orders if order.get("customerId"))
    period_stats = {
        "ordersReceived": len(period_orders),
        "repeatCustomers": sum(1 for count in period_customer_counts.values() if count > 1),
        "totalCustomerSpend": round(sum(float(order.get("totalAmount") or 0) for order in period_orders), 2),
    }

    customer_map = {}
    for order in orders:
        cid = str(order["customerId"])
        if cid not in customer_map:
            customer_map[cid] = {
                "customerId": cid,
                "orderCount": 0,
                "totalSpent": 0,
                "lastOrderDate": None,
            }
        customer_map[cid]["orderCount"] += 1
        customer_map[cid]["totalSpent"] += order.get("totalAmount", 0)
        od = order.get("orderDate")
        if od and (not customer_map[cid]["lastOrderDate"] or od > customer_map[cid]["lastOrderDate"]):
            customer_map[cid]["lastOrderDate"] = od

    customers = []
    for cid, info in customer_map.items():
        user = await UserService.get_user_by_id(cid)
        if user:
            info["name"] = user.get("name", "Unknown")
            info["email"] = user.get("email", "")
            info["phone"] = user.get("phone", "")
            customers.append(info)

    customers.sort(key=lambda c: c["orderCount"], reverse=True)
    return {"success": True, "data": {"customers": customers, "stats": period_stats, "period": period}}


@router.get("/me/reviews")
async def get_my_reviews(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
):
    """Return every customer rating across all of the farmer's products.

    Includes a per-product rating summary and the full list of individual
    customer reviews (product, customer, rating, comment, date).
    """
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])

    products = await product_repository.find_many(
        {"farmerId": ObjectId(farmer_id), "deletedAt": None},
        limit=10000,
    )

    empty_response = {
        "success": True,
        "data": {
            "products": [],
            "reviews": [],
            "summary": {"totalReviews": 0, "averageRating": 0.0},
            "pagination": {"page": page, "limit": limit, "total": 0, "totalPages": 0},
        },
    }
    if not products:
        return empty_response

    from app.repositories.product_review_repository import product_review_repository

    product_ids = [str(p["_id"]) for p in products]
    name_map = {str(p["_id"]): p.get("name", "Product") for p in products}

    skip = (page - 1) * limit
    total = await product_review_repository.count_by_products(product_ids)
    reviews = await product_review_repository.get_by_products(product_ids, skip, limit)

    result = []
    for r in reviews:
        user = await UserService.get_user_by_id(str(r.get("userId", "")))
        customer_name = "Customer"
        if user:
            customer_name = (
                user.get("name")
                or f"{user.get('firstName', '')} {user.get('lastName', '')}".strip()
                or "Customer"
            )
        result.append({
            "id": str(r["_id"]),
            "productId": str(r.get("productId", "")),
            "productName": name_map.get(str(r.get("productId", "")), "Product"),
            "customerName": customer_name,
            "rating": r.get("rating", 0),
            "comment": r.get("comment", ""),
            "isVerifiedPurchase": r.get("isVerifiedPurchase", False),
            "createdAt": r.get("createdAt"),
        })

    rated_products = [
        {
            "productId": str(p["_id"]),
            "productName": p.get("name", "Product"),
            "average": (p.get("ratings") or {}).get("average", 0),
            "count": (p.get("ratings") or {}).get("count", 0),
        }
        for p in products
        if (p.get("ratings") or {}).get("count", 0) > 0
    ]
    rated_products.sort(key=lambda x: x["average"], reverse=True)

    total_reviews = sum(rp["count"] for rp in rated_products)
    average_rating = (
        round(sum(rp["average"] * rp["count"] for rp in rated_products) / total_reviews, 1)
        if total_reviews
        else 0.0
    )

    return {
        "success": True,
        "data": {
            "products": rated_products,
            "reviews": result,
            "summary": {"totalReviews": total_reviews, "averageRating": average_rating},
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "totalPages": (total + limit - 1) // limit,
            },
        },
    }


@router.get("/me/profile")
async def get_my_profile(
    current_user: dict = Depends(get_current_user),
):
    _ensure_farmer(current_user)
    profile = await FarmerService.get_farmer_profile(str(current_user["_id"]))
    if not profile:
        raise HTTPException(status_code=404, detail="Farmer profile not found")

    products = await product_repository.find_many(
        {"farmerId": ObjectId(profile["_id"]), "deletedAt": None},
        limit=10000
    )
    rated = [p.get("ratings", {}) for p in products if (p.get("ratings") or {}).get("count", 0) > 0]
    if rated:
        profile["rating"] = round(sum(r.get("average", 0) for r in rated) / len(rated), 1)
        profile["ratingCount"] = sum(r.get("count", 0) for r in rated)
    else:
        profile["rating"] = 0.0
        profile["ratingCount"] = 0

    profile["id"] = str(profile["_id"])
    del profile["_id"]
    return {"success": True, "data": profile}


@router.put("/me/profile")
async def update_my_profile(
    body: UpdateFarmerProfileRequest,
    current_user: dict = Depends(get_current_user),
):
    _ensure_farmer(current_user)
    data = body.model_dump(exclude_none=True)
    if not data:
        raise HTTPException(status_code=400, detail="No fields to update")
    updated = await FarmerService.update_farmer_profile(str(current_user["_id"]), data)
    if not updated:
        raise HTTPException(status_code=404, detail="Farmer profile not found")
    return {"success": True, "message": "Profile updated"}


@router.get("/me/analytics")
async def get_my_analytics(
    range: str = Query("30d"),
    period: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    _ensure_farmer(current_user)
    now = datetime.utcnow()
    selected = period or range
    if selected in ("7d", "week"):
        from_date = now - timedelta(days=7)
    elif selected in ("90d",):
        from_date = now - timedelta(days=90)
    elif selected in ("year", "12m", "365d"):
        from_date = now - timedelta(days=365)
    elif selected in ("month", "30d"):
        from_date = now - timedelta(days=30)
    else:
        from_date = now - timedelta(days=30)

    report = await AnalyticsService.get_farmer_analytics(
        str(current_user["_id"]),
        from_date,
        now,
    )
    return {
        "success": True,
        "data": report,
    }


@router.get("/me/advisor")
async def get_my_advisor(
    period: Optional[str] = Query("30d"),
    current_user: dict = Depends(get_current_user),
):
    """AI Farm Advisor - a decision dashboard built from the farmer's real data."""
    _ensure_farmer(current_user)
    if not await farmer_settings_service.ai_enabled(str(current_user["_id"]), "smartRecommendations"):
        raise HTTPException(
            status_code=403,
            detail="Smart recommendations are disabled in your settings. Enable them under AI & analytics.",
        )
    from app.services.advisor_service import build_advisor
    report = await build_advisor(current_user, period or "30d")
    return {"success": True, "data": report}


_CALENDAR_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_CALENDAR_SLOT_ORDER = {"Morning": 0, "Mid-day": 1, "Afternoon": 2}


@router.get("/me/delivery-calendar")
async def get_delivery_calendar(
    orderIds: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """Return date-specific current and historical farmer delivery calendar entries."""
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    capacity = await _get_delivery_capacity(farmer_id)
    calendar_statuses = [
        "pending", "confirmed", "processing", "ready_for_delivery",
        "ready_for_pickup", "dispatched", "in_transit",
        "delivered", "completed", "picked_up",
    ]
    workflow_ids = _parse_workflow_order_ids(orderIds)
    calendar_query = {
        "farmerId": ObjectId(farmer_id),
        "orderStatus": {"$in": calendar_statuses},
        "deletedAt": None,
        # Older order documents may not have deliveryType or fulfillmentMethod.
        # Resolve those legacy defaults in Python after fetching by farmer.
    }
    if workflow_ids:
        calendar_query["_id"] = {"$in": workflow_ids}
    orders = await order_repository.find_many(calendar_query) or []
    # Legacy orders can omit deliveryType/fulfillmentMethod. Treat a missing
    # deliveryType as normal delivery, and keep only farmer-direct fulfilment.
    orders = [
        order for order in orders
        if str(order.get("deliveryType") or DeliveryType.DELIVERY.value) != DeliveryType.PICKUP.value
        and str(order.get("fulfillmentMethod") or "farmer") == "farmer"
    ]
    farm = await _get_farm_origin(farmer_id)

    def _calendar_date_value(value):
        if isinstance(value, datetime):
            return value.date()
        if hasattr(value, "year") and hasattr(value, "month") and hasattr(value, "day"):
            try:
                return value
            except Exception:
                return None
        if isinstance(value, str) and value.strip():
            try:
                return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).date()
            except (TypeError, ValueError):
                try:
                    return datetime.strptime(value.strip()[:10], "%Y-%m-%d").date()
                except (TypeError, ValueError):
                    return None
        return None

    today = datetime.utcnow().date()
    groups: dict[tuple[str, str], list] = {}
    total_distance = 0.0
    total_revenue = 0.0
    self_total = 0
    partner_total = 0
    for order in orders:
        oid = str(order["_id"])
        status_value = str(order.get("orderStatus") or "").lower()
        is_partnered = bool(order.get("deliveryPartnerId")) or order.get("deliveryResponsibility") == "delivery_partner"

        # Prefer the scheduled date, then the actual completion timestamp for
        # historical orders. Older active orders only stored a weekday, so
        # map those to the next matching calendar date as a compatibility fallback.
        scheduled_date = _calendar_date_value(order.get("deliveryDate"))
        if scheduled_date is None:
            for field in ("deliveredAt", "completedAt", "pickedUpAt", "actualDeliveryDate"):
                scheduled_date = _calendar_date_value(order.get(field))
                if scheduled_date is not None:
                    break
        if scheduled_date is None and status_value in ("delivered", "completed", "picked_up"):
            # Older status transitions may have only been recorded in history.
            history = order.get("statusHistory") or []
            completion_events = [
                event for event in history
                if str(event.get("status") or "").lower() in ("delivered", "completed", "picked_up")
            ]
            if completion_events:
                completion_events.sort(
                    key=lambda event: _calendar_date_value(event.get("timestamp")) or datetime.min.date()
                )
                scheduled_date = _calendar_date_value(completion_events[-1].get("timestamp"))
            if scheduled_date is None:
                for field in ("updatedAt", "createdAt"):
                    scheduled_date = _calendar_date_value(order.get(field))
                    if scheduled_date is not None:
                        break
        if scheduled_date is None:
            legacy_day = order.get("deliveryDay")
            if legacy_day in _CALENDAR_DAYS:
                target_weekday = _CALENDAR_DAYS.index(legacy_day)
                scheduled_date = today + timedelta(days=(target_weekday - today.weekday()) % 7)
            else:
                scheduled_date = _calendar_date_value(order.get("createdAt")) or today

        day = scheduled_date.strftime("%A")
        date_key = scheduled_date.isoformat()
        time_slot = order.get("deliveryTimeSlot") or "Morning"
        if time_slot not in _CALENDAR_SLOT_ORDER:
            time_slot = "Morning"

        try:
            await calculate_order_delivery_priority(order, persist=True)
        except Exception:
            logger.warning("Could not refresh calendar freshness priority for order %s", oid, exc_info=True)

        addr = order.get("deliveryAddress", {}) or {}
        dist = 0.0
        if farm.get("lat") is not None:
            lat, lng = await _stop_coords(addr, oid)
            if lat is not None:
                dist = _haversine_km(farm["lat"], farm["lng"], lat, lng)
        total_distance += dist
        total_revenue += float(order.get("totalAmount", 0) or 0)
        if is_partnered:
            partner_total += 1
        else:
            self_total += 1

        delivery = {
            "id": oid,
            "orderId": oid,
            "customerName": order.get("customerName", "Customer"),
            "address": addr.get("address") or addr.get("addressLine1") or "Delivery address",
            "items": len(order.get("items", []) or []),
            "total": float(order.get("totalAmount", 0) or 0),
            "status": order.get("orderStatus", "pending"),
            "distance": round(dist, 2),
            "deliveryType": order.get("deliveryType", "delivery"),
            "assignment": "partner" if is_partnered else "self",
            "isCOD": str(order.get("paymentMethod", "") or "").lower() == "cash",
            "priority": int(order.get("priority", 1) or 1),
            "priorityLabel": order.get("priorityLabel") or "normal",
            "priorityReason": order.get("priorityReason") or "",
            "deliveryDeadline": order.get("deliveryDeadline"),
            "deliveryHoursRemaining": order.get("deliveryHoursRemaining"),
            "freshnessDeadline": order.get("freshnessDeadline"),
            "shelfLifeDays": order.get("shelfLifeDays"),
        }
        groups.setdefault((date_key, time_slot), []).append(delivery)

    slots = []
    for (date_key, time_slot), items in groups.items():
        cell_distance = round(sum(float(d["distance"] or 0) for d in items), 2)
        cell_self = sum(1 for d in items if d["assignment"] == "self")
        cell_partner = len(items) - cell_self
        cell_minutes = round(cell_distance / 25 * 60 + max(0, cell_self - 1) * 10 + cell_partner * 5)
        slots.append({
            "date": date_key,
            "dateKey": date_key,
            "day": datetime.strptime(date_key, "%Y-%m-%d").strftime("%A"),
            "timeSlot": time_slot,
            "count": len(items),
            "selfCount": cell_self,
            "partnerCount": cell_partner,
            "distanceKm": cell_distance,
            "estimatedMinutes": cell_minutes,
            "income": round(sum(float(d.get("total") or 0) for d in items), 2),
            "overloaded": cell_self > int(capacity.get("maxOrders") or 20),
            "deliveries": items,
        })
    slots.sort(key=lambda s: (s["dateKey"], _CALENDAR_SLOT_ORDER.get(s["timeSlot"], 99)))

    fuel_cost_per_km = float(capacity.get("fuelCostPerKm") or 4.5)
    fuel_cost = round(total_distance * fuel_cost_per_km, 2)
    est_time_min = round(total_distance / 25 * 60 + len(orders) * 10, 0)
    hours = int(est_time_min // 60)
    minutes = int(est_time_min % 60)
    estimated_time = f"{hours} hrs {minutes} min" if hours else f"{minutes} min"
    summary = {
        "totalDeliveries": len(orders),
        "selfDeliveries": self_total,
        "partnerDeliveries": partner_total,
        "pendingPickups": sum(1 for o in orders if o.get("orderStatus") == "ready_for_pickup"),
        "pendingDeliveries": sum(1 for o in orders if o.get("orderStatus") == "ready_for_delivery"),
        "confirmed": sum(1 for o in orders if o.get("orderStatus") == "confirmed"),
        "totalDistance": f"{round(total_distance, 2)} km",
        "fuelCost": fuel_cost,
        "expectedIncome": round(total_revenue, 2),
        "estimatedTime": estimated_time,
    }
    return {"slots": slots, "summary": summary, "capacity": capacity}


@router.get("/me/smart-route")
async def get_smart_route(
    orderIds: Optional[str] = Query(None),
    originLat: Optional[float] = Query(None),
    originLng: Optional[float] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """Return a road-distance-aware route for confirmed farmer self-delivery orders."""
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    origin = await _get_farm_origin(farmer_id)
    # When the farmer shares a valid live GPS fix, optimize from that exact
    # position rather than the registered farm. This is refreshed after each
    # completed delivery so the next leg starts from the farmer's new location.
    if originLat is not None and originLng is not None and _valid_coord(originLat, originLng):
        origin = {
            "name": "Current location",
            "lat": float(originLat),
            "lng": float(originLng),
            "address": "Live GPS position",
        }
    if not _valid_coord(origin.get("lat"), origin.get("lng")) and origin.get("address"):
        coords = await _geocode(origin["address"])
        if coords:
            origin["lat"], origin["lng"] = coords

    workflow_ids = _parse_workflow_order_ids(orderIds)
    smart_route_query = {
        "farmerId": ObjectId(farmer_id),
        "orderStatus": {"$in": _ACTIVE_DELIVERY_STATUSES},
        "deletedAt": None,
        "deliveryType": DeliveryType.DELIVERY.value,
        "fulfillmentMethod": "farmer",
        "fulfillmentStage": {"$in": ["packed", "dispatched"]},
        "deliveryResponsibility": "farmer",
        "selfDelivery": True,
    }
    if workflow_ids:
        smart_route_query["_id"] = {"$in": workflow_ids}
    orders = await order_repository.find_many(smart_route_query) or []

    raw_stops = []
    for order in orders:
        if order.get("deliveryPartnerId") or order.get("partnerRequested"):
            continue
        try:
            await calculate_order_delivery_priority(order, persist=True)
        except Exception:
            logger.warning("Could not refresh smart-route freshness priority for order %s", order.get("_id"), exc_info=True)
        oid = str(order["_id"])
        addr = order.get("deliveryAddress", {}) or {}
        lat, lng = await _stop_coords(addr, oid)
        raw_stops.append({
            "orderId": oid,
            "orderNumber": order.get("orderNumber", ""),
            "customerName": order.get("customerName", "Customer"),
            "address": addr.get("address") or addr.get("addressLine1") or "Delivery address",
            "landmark": addr.get("landmark") or addr.get("nearbyLandmark") or addr.get("landmarkName") or "",
            "city": addr.get("city", ""),
            "lat": lat,
            "lng": lng,
            "deliveryType": order.get("deliveryType", "delivery"),
            "timeSlot": order.get("deliveryTimeSlot", "Morning"),
            "status": order.get("orderStatus", "ready_for_delivery"),
            "items": [
                {"name": item.get("productName", item.get("name", "Item")), "quantity": item.get("quantity", 1)}
                for item in (order.get("items", []) or [])
            ],
            "total": float(order.get("totalAmount", 0) or 0),
            "deliveryCharge": float(order.get("deliveryCharge", 0) or 0),
            "deliveryWindow": f"{order.get('deliveryTimeSlot', 'Morning')} ({order.get('deliveryDay', 'Today')})",
            "priority": int(order.get("priority", 1) or 1),
            "priorityLabel": order.get("priorityLabel") or "normal",
            "priorityReason": order.get("priorityReason") or "",
            "deliveryDeadline": order.get("deliveryDeadline"),
            "deliveryHoursRemaining": order.get("deliveryHoursRemaining"),
            "freshnessDeadline": order.get("freshnessDeadline"),
            "safeDeliveryDate": order.get("safeDeliveryDate") or order.get("freshnessDeadline"),
            "shelfLifeDays": order.get("shelfLifeDays"),
        })

    located = [s for s in raw_stops if _valid_coord(s.get("lat"), s.get("lng"))]
    unlocated = [s for s in raw_stops if not _valid_coord(s.get("lat"), s.get("lng"))]
    road_matrix = None
    road_durations = None
    optimized_located = []
    distance_method = "straight_line_estimate"
    algorithm_label = "Straight-line estimate; route order by nearest neighbour + 2-opt"
    total_distance = 0.0
    estimated_drive_minutes = 0.0

    if _valid_coord(origin.get("lat"), origin.get("lng")) and located:
        points = [origin] + located
        matrix_result = await _get_osrm_route_matrix(points)
        if matrix_result:
            road_matrix, road_durations = matrix_result
            optimized_located = _optimize_stop_indices(road_matrix, located)
            distance_method = "road_network"
            algorithm_label = "Road-network route optimization (OSRM driving distance + 2-opt)"
            route_indices = [0] + [located.index(stop) + 1 for stop in optimized_located] + [0]
            total_distance = sum(road_matrix[a][b] for a, b in zip(route_indices, route_indices[1:])) / 1000.0
            estimated_drive_minutes = sum(road_durations[a][b] for a, b in zip(route_indices, route_indices[1:])) / 60.0
            previous_index = 0
            for stop in optimized_located:
                current_index = located.index(stop) + 1
                stop["distance"] = round(road_matrix[previous_index][current_index] / 1000.0, 2)
                stop["legDurationMinutes"] = round(road_durations[previous_index][current_index] / 60.0)
                previous_index = current_index
        else:
            optimized_located = _optimize_stops(origin, located)
            _assign_stop_distances(origin, optimized_located)
            total_distance = _route_total_distance(origin, optimized_located)
            algorithm_label = "Straight-line estimate; road routing service unavailable"
    else:
        optimized_located = _optimize_stops(origin, located)
        _assign_stop_distances(origin, optimized_located)
        total_distance = _route_total_distance(origin, optimized_located)
        if not located:
            algorithm_label = "No geocoded delivery stops; distances unavailable"

    optimized_stops = optimized_located + unlocated
    for stop in unlocated:
        stop["distance"] = None
        stop["legDurationMinutes"] = None

    # Keep urgency/deadline order ahead of normal orders, while optimizing
    # geography within each urgency tier. The optimizer preserves this ordering.
    if len(optimized_stops) > 1:
        def urgency_key(stop):
            deadline = stop.get("deliveryDeadline")
            deadline_value = deadline.timestamp() if isinstance(deadline, datetime) else float("inf")
            return (-int(stop.get("priority", 1) or 1), deadline_value)
        optimized_stops = sorted(optimized_stops, key=urgency_key) if not road_matrix else optimized_stops

    capacity = await _get_delivery_capacity(farmer_id)
    fuel_cost_per_km = float(capacity.get("fuelCostPerKm") or 4.5)
    fuel_cost = round(total_distance * fuel_cost_per_km, 2)
    expected_income = round(sum(s["total"] for s in optimized_stops), 2)
    if distance_method == "road_network":
        est_time_min = round(estimated_drive_minutes + len(optimized_stops) * 10)
    else:
        est_time_min = round(total_distance / 25 * 60 + len(optimized_stops) * 10) if total_distance else 0

    # Compare against the original database order, using the same road matrix
    # when all stops are geocoded; otherwise retain the explicitly labelled estimate.
    naive_distance = _route_total_distance(origin, raw_stops)
    if road_matrix and len(located) == len(raw_stops):
        naive_indices = [0] + [located.index(stop) + 1 for stop in raw_stops] + [0]
        naive_distance = sum(road_matrix[a][b] for a, b in zip(naive_indices, naive_indices[1:])) / 1000.0

    savings_distance = round(max(0.0, naive_distance - total_distance), 2)
    savings = {
        "distance": savings_distance,
        "time": round(savings_distance / 25 * 60),
        "fuel": round(savings_distance * fuel_cost_per_km, 2),
    }
    partner_handoff_cost = round(
        sum(job_earnings({"deliveryCharge": s.get("deliveryCharge", 0)}, s.get("distance") or 0) for s in optimized_stops), 2
    )
    self_net = round(expected_income - fuel_cost, 2)
    partner_net = round(expected_income - partner_handoff_cost, 2)
    if not optimized_stops:
        recommendation = "No active orders to deliver yet."
    elif self_net >= partner_net:
        recommendation = "Self-delivery earns more on this route."
    else:
        recommendation = f"Handing off to partners may earn ₹{round(partner_net - self_net, 2)} more than driving yourself."

    summary = {
        "totalStops": len(optimized_stops),
        "totalOrders": len(optimized_stops),
        "totalDistance": round(total_distance, 2),
        "naiveDistance": round(naive_distance, 2),
        "estimatedTime": est_time_min,
        "fuelCost": fuel_cost,
        "expectedIncome": expected_income,
        "netIncome": round(expected_income - fuel_cost, 2),
        "customersCount": len(set(s["customerName"] for s in optimized_stops)),
        "savings": savings,
        "distanceMethod": distance_method,
        "unlocatedStops": len(unlocated),
        "profitability": {
            "revenue": expected_income,
            "fuelCost": fuel_cost,
            "selfNet": self_net,
            "partnerFeeEstimate": partner_handoff_cost,
            "partnerNet": partner_net,
            "advantage": round(self_net - partner_net, 2),
            "recommendation": recommendation,
        },
        "algorithm": algorithm_label,
    }
    return {"summary": summary, "stops": optimized_stops, "origin": origin}


class DeliverySlotUpdateRequest(BaseModel):
    day: str
    timeSlot: str
    deliveryDate: Optional[str] = None


@router.put("/me/orders/{order_id}/delivery-slot")
async def update_order_delivery_slot(
    order_id: str,
    body: DeliverySlotUpdateRequest,
    current_user: dict = Depends(get_current_user),
):
    """Assign a delivery day + time slot to one of the farmer's active orders.

    The calendar endpoint groups orders by these fields, so updating them
    reschedules the order on the farmer's delivery calendar.
    """
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    order = await order_repository.get_by_id(order_id)
    if not order or str(order.get("farmerId")) != farmer_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")

    day = body.day.strip()
    time_slot = body.timeSlot.strip()
    if day not in _CALENDAR_DAYS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"day must be one of {', '.join(_CALENDAR_DAYS)}",
        )
    if time_slot not in _CALENDAR_SLOT_ORDER:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"timeSlot must be one of {', '.join(_CALENDAR_SLOT_ORDER)}",
        )

    try:
        await calculate_order_delivery_priority(order, persist=True)
    except Exception:
        pass

    deadline = order.get("deliveryDeadline")
    requested_date = None
    if body.deliveryDate:
        try:
            requested_date = datetime.fromisoformat(body.deliveryDate.replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="deliveryDate must be ISO format YYYY-MM-DD")
    else:
        weekday_index = _CALENDAR_DAYS.index(day)
        today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        days_ahead = (weekday_index - today.weekday()) % 7
        requested_date = today + timedelta(days=days_ahead)

    if deadline and requested_date:
        deadline_dt = deadline.replace(tzinfo=None) if getattr(deadline, "tzinfo", None) else deadline
        if requested_date.date() > deadline_dt.date():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot schedule this order for {requested_date.date().isoformat()}. Delivery deadline is {deadline_dt.date().isoformat()}.",
            )

    ok = await order_repository.update_order_field(order_id, "deliveryDay", day)
    ok = await order_repository.update_order_field(order_id, "deliveryTimeSlot", time_slot) and ok
    if requested_date:
        ok = await order_repository.update_order_field(order_id, "deliveryDate", requested_date.date().isoformat()) and ok
    if not ok:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Failed to update delivery slot")
    return {"success": True, "message": "Delivery slot updated"}


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two coordinates in km."""
    if lat1 is None or lng1 is None or lat2 is None or lng2 is None:
        return 0.0
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlng / 2) ** 2
    )
    return 2 * R * math.asin(math.sqrt(a))


_GEOCODE_REJECT_TYPES = {"state", "country", "province", "region"}


async def _geocode(address: str):
    """Best-effort geocoding.

    Tries Photon (more lenient rate limits, exposes result admin level) then
    Nominatim. State/country-level matches are skipped so we don't collapse an
    address to a region centroid. Returns (lat, lng) or None.
    """
    if not address:
        return None
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                "https://photon.komoot.io/api/",
                params={"q": address, "limit": 1},
                headers={"User-Agent": "AgriConnect/1.0"},
            )
            resp.raise_for_status()
            features = resp.json().get("features") or []
            if features:
                props = features[0].get("properties", {}) or {}
                if props.get("type") not in _GEOCODE_REJECT_TYPES:
                    coords = features[0].get("geometry", {}).get("coordinates")
                    if coords:
                        return coords[1], coords[0]
    except Exception as e:
        logger.warning(f"Geocoding (photon) failed for '{address[:60]}': {e}")
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            resp = await client.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": address, "format": "json", "limit": 1},
                headers={"User-Agent": "AgriConnect/1.0"},
            )
            resp.raise_for_status()
            data = resp.json()
            if data:
                return float(data[0]["lat"]), float(data[0]["lon"])
    except Exception as e:
        logger.warning(f"Geocoding (nominatim) failed for '{address[:60]}': {e}")
    return None


async def _get_farm_origin(farmer_id: str) -> dict:
    """Resolve the farmer's farm location (profile -> user doc -> geocode -> defaults)."""
    farm = {"name": "My Farm", "lat": None, "lng": None, "address": ""}
    try:
        profile = await FarmerService.get_farmer_profile(farmer_id)
    except Exception:
        profile = None
    if profile:
        farm["name"] = profile.get("farmName") or profile.get("ownerName") or "My Farm"
        farm["address"] = profile.get("farmAddress") or ""
        loc = profile.get("farmLocation") or profile.get("location")
        if loc and loc.get("coordinates"):
            farm["lng"], farm["lat"] = loc["coordinates"][0], loc["coordinates"][1]
    # Fall back to the user document: many farmers never created a profile row.
    if farm["lat"] is None:
        try:
            user = await UserService.get_user_by_id(farmer_id)
            if user:
                if farm["name"] == "My Farm":
                    farm["name"] = user.get("name") or user.get("firstName") or "My Farm"
                farm["address"] = (
                    farm["address"]
                    or user.get("farmAddress")
                    or user.get("address")
                    or user.get("city")
                    or ""
                )
                loc = user.get("farmLocation") or user.get("location")
                if loc and loc.get("coordinates"):
                    farm["lng"], farm["lat"] = loc["coordinates"][0], loc["coordinates"][1]
        except Exception:
            pass
    if farm["lat"] is None and farm["address"]:
        coords = await _geocode(farm["address"])
        if coords:
            farm["lat"], farm["lng"] = coords
    return farm


async def _get_osrm_route_matrix(points: list):
    """Fetch a road distance/duration matrix from the public OSRM driving service.

    Coordinates are sent in OSRM's required longitude,latitude order. Returns
    (distance_matrix_metres, duration_matrix_seconds), or None on any failure.
    """
    if len(points) < 2 or len(points) > 51:
        return None
    if any(not _valid_coord(p.get("lat"), p.get("lng")) for p in points):
        return None
    coordinates = ";".join(f"{float(p['lng'])},{float(p['lat'])}" for p in points)
    url = f"https://router.project-osrm.org/table/v1/driving/{coordinates}"
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(url, params={"annotations": "distance,duration"})
            response.raise_for_status()
            payload = response.json()
        distances = payload.get("distances")
        durations = payload.get("durations")
        if payload.get("code") != "Ok" or not distances or not durations:
            return None
        size = len(points)
        if len(distances) != size or len(durations) != size:
            return None
        if any(len(row) != size for row in distances) or any(len(row) != size for row in durations):
            return None
        if any(value is None for row in distances for value in row):
            return None
        if any(value is None for row in durations for value in row):
            return None
        return distances, durations
    except Exception:
        logger.warning("OSRM road matrix request failed; using labelled straight-line estimates", exc_info=True)
        return None


def _optimize_stop_indices(distance_matrix: list, stops: list) -> list:
    """Nearest-neighbour + 2-opt using road-network distances, starting at farm.

    Matrix index 0 is the farm; stop i is matrix index i+1. Return stop objects.
    """
    remaining = list(range(1, len(stops) + 1))
    route = [0]
    while remaining:
        current = route[-1]
        next_index = min(remaining, key=lambda idx: distance_matrix[current][idx])
        route.append(next_index)
        remaining.remove(next_index)
    route.append(0)

    # 2-opt: reverse a segment whenever it shortens the full round trip.
    improved = True
    while improved:
        improved = False
        for i in range(1, len(route) - 2):
            for j in range(i + 1, len(route) - 1):
                a, b = route[i - 1], route[i]
                c, d = route[j], route[j + 1]
                old_cost = distance_matrix[a][b] + distance_matrix[c][d]
                new_cost = distance_matrix[a][c] + distance_matrix[b][d]
                if new_cost + 1.0 < old_cost:
                    route[i:j + 1] = reversed(route[i:j + 1])
                    improved = True
    return [stops[idx - 1] for idx in route[1:-1]]


def _route_total_distance(origin: dict, stops: list) -> float:
    """Round-trip distance (km) visiting stops in the given order."""
    total = 0.0
    prev_lat, prev_lng = origin.get("lat"), origin.get("lng")
    for s in stops:
        if prev_lat is None or s.get("lat") is None:
            prev_lat, prev_lng = s.get("lat"), s.get("lng")
            continue
        total += _haversine_km(prev_lat, prev_lng, s["lat"], s["lng"])
        prev_lat, prev_lng = s["lat"], s["lng"]
    if prev_lat is not None and origin.get("lat") is not None:
        total += _haversine_km(prev_lat, prev_lng, origin["lat"], origin["lng"])
    return total


def _optimize_stops(origin: dict, stops: list) -> list:
    """Nearest-neighbour ordering of stops starting from the farm."""
    remaining = [dict(s) for s in stops]
    ordered = []
    cur_lat, cur_lng = origin.get("lat"), origin.get("lng")
    while remaining:
        best_i, best_d = 0, float("inf")
        for i, s in enumerate(remaining):
            if cur_lat is None or s.get("lat") is None:
                d = 0.0
            else:
                d = _haversine_km(cur_lat, cur_lng, s["lat"], s["lng"])
            if d < best_d:
                best_d, best_i = d, i
        stop = remaining.pop(best_i)
        ordered.append(stop)
        cur_lat, cur_lng = stop.get("lat"), stop.get("lng")
    return ordered


_SMART_ROUTE_ALGORITHM_LABELS = {
    "nearest_neighbor_2opt": "AI route optimization (nearest-neighbour + 2-opt) from farm location",
    "simple": "Nearest-neighbour ordering from farm location",
}


def _optimize_stops_ai(origin: dict, stops: list) -> tuple[list, str]:
    """Order stops with the AI model (nearest-neighbour + 2-opt).

    Only stops with known coordinates can be fed to the distance matrix;
    unlocated stops keep their relative order at the end of the sequence.
    Falls back to plain nearest-neighbour when the model can't be used.
    Returns (ordered_stops, algorithm_label).
    """
    fallback_label = _SMART_ROUTE_ALGORITHM_LABELS["simple"]
    located = [s for s in stops if s.get("lat") is not None and s.get("lng") is not None]
    unlocated = [s for s in stops if not (s.get("lat") is not None and s.get("lng") is not None)]
    origin_lat, origin_lng = origin.get("lat"), origin.get("lng")

    if origin_lat is None or len(located) < 2:
        fallback = _optimize_stops(origin, stops)
        return sorted(
            fallback,
            key=lambda s: (-int(s.get("priority", 1) or 1), s.get("deliveryDeadline") or datetime.max),
        ), fallback_label

    by_order_id = {s["orderId"]: s for s in located}
    try:
        result = route_optimization_model.optimize(
            start_location={"coordinates": [origin_lng, origin_lat]},
            destinations=[
                {"orderId": s["orderId"], "location": {"coordinates": [s["lng"], s["lat"]]}}
                for s in located
            ],
        )
        ordered_ids = [w["orderId"] for w in result.get("optimized_route", [])]
        ordered = [by_order_id[oid] for oid in ordered_ids if oid in by_order_id]
        # Keep any located stop the model dropped (defensive) in naive order.
        ordered += [s for s in located if s["orderId"] not in set(ordered_ids)]
        label = _SMART_ROUTE_ALGORITHM_LABELS.get(result.get("algorithm"), fallback_label)
        # Freshness/deadline priority always outranks pure distance optimization.
        # Keep urgent/high orders ahead of normal orders, while preserving the
        # optimizer's distance ordering inside each priority group.
        def priority_key(stop: dict):
            priority = int(stop.get("priority", 1) or 1)
            deadline = stop.get("deliveryDeadline")
            deadline_value = deadline.timestamp() if isinstance(deadline, datetime) else float("inf")
            return (-priority, deadline_value)
        ordered = sorted(ordered, key=priority_key)
        return ordered + unlocated, label
    except Exception as e:
        logger.warning(f"AI smart-route optimization failed, falling back to nearest-neighbour: {e}")
        fallback = _optimize_stops(origin, stops)
        fallback = sorted(fallback, key=lambda s: (-int(s.get("priority", 1) or 1), s.get("deliveryDeadline") or datetime.max))
        return fallback, fallback_label


def _assign_stop_distances(origin: dict, stops: list) -> None:
    """Fill each stop's `distance` with the leg distance from the previous stop."""
    prev_lat, prev_lng = origin.get("lat"), origin.get("lng")
    for s in stops:
        if prev_lat is not None and s.get("lat") is not None:
            s["distance"] = round(_haversine_km(prev_lat, prev_lng, s["lat"], s["lng"]), 2)
        else:
            s["distance"] = 0
        prev_lat, prev_lng = s.get("lat"), s.get("lng")


def _strip_pin(part: str) -> str:
    q = part.rstrip("0123456789")
    q = q.rstrip("-– ").strip()
    return q


_GEOCODE_STATE_ONLY = {
    "tamilnadu", "tamil nadu", "tamil", "andhra pradesh", "andhrapradesh", "telangana",
    "kerala", "karnataka", "maharashtra", "delhi", "puducherry", "pondicherry",
    "gujarat", "rajasthan", "uttar pradesh", "west bengal", "odisha", "orissa", "bihar",
    "madhya pradesh", "haryana", "punjab", "chhattisgarh", "assam", "jharkhand", "goa",
    "himachal pradesh", "uttarakhand", "tripura", "manipur", "meghalaya", "nagaland",
    "mizoram", "sikkim", "arunachal pradesh", "india",
}


def _looks_like_place(part: str) -> bool:
    """A geocodable part: not a bare state/country, not a house number, long enough."""
    cleaned = _strip_pin(part)
    if not cleaned:
        return False
    if cleaned[0].isdigit():
        return False
    if len(cleaned) < 3:
        return False
    return cleaned.lower() not in _GEOCODE_STATE_ONLY


def _address_suffixes(address: str) -> list:
    """Progressively shorter address candidates for geocoder retries.

    Nominatim often fails on long Indian addresses, so we retry with shorter
    suffixes (keeping at least two parts), then individual place-like parts.
    Bare state/country names are skipped so geocoding does not collapse to a
    state-level centroid.
    """
    parts = [p.strip() for p in address.split(",") if p.strip()]
    candidates = [address.strip()] if address.strip() else []
    for i in range(len(parts)):
        if len(parts) - i >= 2:
            candidates.append(", ".join(parts[i:]))
    for p in parts:
        if _looks_like_place(p):
            candidates.append(p)
            cleaned = _strip_pin(p)
            if cleaned and cleaned != p:
                candidates.append(cleaned)
    seen, result = set(), []
    for c in candidates:
        c = c.strip()
        key = c.lower()
        if c and key not in seen:
            seen.add(key)
            result.append(c)
    return result


async def _geocode_cached(address: str):
    """Geocode with a persistent DB cache (``geocode_cache``) keyed by address.

    This keeps the map fast (no Nominatim call per request) while letting us
    replace fake/seed coordinates with the real location of the address.
    Long addresses are retried with progressively shorter suffixes.
    """
    if not address:
        return None
    try:
        col = MongoDB.get_collection("geocode_cache")
    except Exception:
        return None
    for candidate in _address_suffixes(address):
        key = " ".join(candidate.lower().split())
        if not key:
            continue
        try:
            cached = await col.find_one({"_id": key})
            if cached and cached.get("lat") is not None:
                return cached["lat"], cached["lng"]
        except Exception:
            return None
        coords = await _geocode(candidate)
        if not coords or not _looks_like_place(candidate):
            continue
        try:
            await col.update_one(
                {"_id": key},
                {"$set": {"lat": coords[0], "lng": coords[1], "updatedAt": datetime.utcnow()}},
                upsert=True,
            )
            full_key = " ".join(address.lower().split())
            if full_key and full_key != key:
                await col.update_one(
                    {"_id": full_key},
                    {"$set": {"lat": coords[0], "lng": coords[1], "updatedAt": datetime.utcnow()}},
                    upsert=True,
                )
        except Exception:
            pass
        return coords
    return None


async def _stop_coords(addr: dict, order_id: Optional[str] = None, refresh: bool = False):
    """Resolve stop coordinates (lat, lng).

    Prefers the stored GeoJSON location. When ``refresh`` is set, the stored
    location is re-checked against the geocoder so fake/seed coordinates get
    replaced with the real position of the delivery address. Geocoded results
    are cached in ``geocode_cache``. Returns (lat, lng) or (None, None).
    """
    loc = (
        addr.get("location")
        or addr.get("deliveryLocation")
        or addr.get("geo")
        or {}
    )
    # Some checkout versions stored plain lat/lng instead of GeoJSON.
    direct_lat = addr.get("lat") if addr.get("lat") is not None else addr.get("latitude")
    direct_lng = addr.get("lng") if addr.get("lng") is not None else addr.get("longitude")
    if _valid_coord(direct_lat, direct_lng) and not refresh:
        return float(direct_lat), float(direct_lng)
    if loc.get("coordinates") and not refresh:
        return loc["coordinates"][1], loc["coordinates"][0]
    if _valid_coord(loc.get("lat"), loc.get("lng")) and not refresh:
        return float(loc["lat"]), float(loc["lng"])
    parts = []
    # Checkout data has used several address shapes over time. Include
    # every useful component so a packed order is not lost merely because
    # its coordinates were not persisted at checkout.
    for k in (
        "addressLine1", "addressLine2", "line1", "line2", "address", "street",
        "area", "locality", "landmark", "city", "district", "state",
        "postalCode", "pincode", "zipCode", "zip_code",
    ):
        if addr.get(k):
            parts.append(str(addr[k]))
    query = ", ".join(parts).strip()
    # Give Indian geocoders a country hint when the saved address does not
    # already contain one. This materially improves resolution of short or
    # older checkout addresses such as "Anna Nagar, Chennai, 600040".
    if query and "india" not in query.lower():
        query = f"{query}, India"
    if not query:
        if loc.get("coordinates"):
            return loc["coordinates"][1], loc["coordinates"][0]
        if _valid_coord(loc.get("lat"), loc.get("lng")):
            return float(loc["lat"]), float(loc["lng"])
        return None, None
    coords = await _geocode_cached(query)
    if not coords:
        if loc.get("coordinates"):
            return loc["coordinates"][1], loc["coordinates"][0]
        return None, None
    lat, lng = coords
    if order_id:
        try:
            existing = loc.get("coordinates")
            stale = not existing or _haversine_km(lat, lng, existing[1], existing[0]) > 2
            if stale:
                await order_repository.update_order_field(
                    order_id,
                    "deliveryAddress.location",
                    {"type": "Point", "coordinates": [lng, lat]},
                )
        except Exception:
            pass
    return lat, lng


class RouteStopUpdateRequest(BaseModel):
    status: str = "delivered"
    note: Optional[str] = None

class FarmerRouteLocationRequest(BaseModel):
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)
    accuracy: Optional[float] = Field(None, ge=0, le=100000)
    heading: Optional[float] = Field(None, ge=0, lt=360)
    speed: Optional[float] = Field(None, ge=0, le=500)
    recordedAt: Optional[datetime] = None



_ACTIVE_DELIVERY_STATUSES = [
    "pending",
    "confirmed",
    "processing",
    "packed",
    "ready_for_delivery",
    "ready_for_pickup",
    "dispatched",
    "in_transit",
]
_FINISHED_DELIVERY_STATUSES = ("delivered", "picked_up", "cancelled", "refunded", "completed")
_ROUTE_COMPLETABLE_STATUSES = ("ready_for_delivery", "ready_for_pickup")
_DELIVERED_WINDOWS = ("today", "week", "month", "year", "all")


def _parse_workflow_order_ids(value: Optional[str]) -> list[ObjectId]:
    ids: list[ObjectId] = []
    if not value:
        return ids
    for raw in value.split(","):
        raw = raw.strip()
        if not raw: continue
        try: ids.append(ObjectId(raw))
        except Exception: continue
    return ids


def _delivered_window_start(window: str, now: datetime) -> Optional[datetime]:
    """Start of the delivered-history window, or None when 'all'."""
    if window == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if window == "week":
        return now - timedelta(days=7)
    if window == "month":
        return now - timedelta(days=30)
    if window == "year":
        return now - timedelta(days=365)
    return None


@router.get("/me/deliveries")
async def get_my_deliveries(current_user: dict = Depends(get_current_user)):
    """All of the farmer's active self-delivery orders (any status).

    A single feed used by the Route, Order Map and Smart Route pages so every
    page shows the same set of deliveries the farmer plans to handle himself.
    Orders already handed to a delivery partner are excluded.
    """
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    orders = await order_repository.find_many(
        {"farmerId": ObjectId(farmer_id), "orderStatus": {"$in": _ACTIVE_DELIVERY_STATUSES}, "deletedAt": None}
    )
    orders = orders or []
    farm = await _get_farm_origin(farmer_id)

    deliveries = []
    total_distance = 0.0
    total_quantity = 0
    total_revenue = 0.0
    cod_collection = 0.0
    online_orders = 0.0
    for order in orders:
        # Handed off to a partner -> partner queue, not self-delivery.
        if order.get("deliveryPartnerId") or order.get("partnerRequested"):
            continue
        oid = str(order["_id"])
        delivery_type = order.get("deliveryType", "delivery")
        addr = order.get("deliveryAddress", {}) or {}
        items = order.get("items", []) or []
        qty = sum(int(i.get("quantity", 0) or 0) for i in items)
        first = items[0] if items else {}
        product = first.get("productName") or first.get("name") or "Items"

        lat = lng = None
        if delivery_type == DeliveryType.PICKUP.value:
            lat, lng = farm["lat"], farm["lng"]
        else:
            lat, lng = await _stop_coords(addr, oid)

        dist = 0.0
        if delivery_type != DeliveryType.PICKUP.value and farm["lat"] is not None and lat is not None:
            dist = _haversine_km(farm["lat"], farm["lng"], lat, lng)

        status = order.get("orderStatus", "pending")
        total = float(order.get("totalAmount", 0) or 0)
        payment_method = str(order.get("paymentMethod", "") or "").lower()
        is_cod = payment_method == "cash"
        time_slot = order.get("deliveryTimeSlot") or "Morning"

        total_distance += dist
        total_quantity += qty
        total_revenue += total
        if is_cod:
            cod_collection += total
        else:
            online_orders += total

        deliveries.append({
            "id": oid,
            "orderId": oid,
            "orderNumber": order.get("orderNumber", ""),
            "buyerName": order.get("customerName") or "Customer",
            "customerName": order.get("customerName") or "Customer",
            "customerPhone": order.get("customerPhone") or "",
            "location": addr.get("address") or addr.get("addressLine1") or "Pickup at farm",
            "address": addr.get("address") or addr.get("addressLine1") or "Pickup at farm",
            "city": addr.get("city", ""),
            "lat": lat,
            "lng": lng,
            "quantity": f"{qty} kg",
            "quantityKg": qty,
            "product": product,
            "items": [
                {"name": i.get("productName") or i.get("name") or "Item", "quantity": i.get("quantity", 1)}
                for i in items
            ],
            "status": status,
            "time": time_slot,
            "deliveryDay": order.get("deliveryDay", ""),
            "deliveryTimeSlot": time_slot,
            "timeWindow": f"{time_slot} ({order.get('deliveryDay') or 'Today'})",
            "deliveryType": delivery_type,
            "isPickup": delivery_type == DeliveryType.PICKUP.value,
            "distance": round(dist, 2),
            "total": total,
            "paymentMethod": payment_method,
            "isCOD": is_cod,
            "priority": int(order.get("priority", 0) or 0),
            "selfDelivery": bool(order.get("selfDelivery")),
            "canComplete": status in _ROUTE_COMPLETABLE_STATUSES,
        })

    deliveries.sort(key=lambda d: d["distance"] if d["distance"] is not None else 1e9)
    total_duration = round(total_distance / 25 * 60 + len(deliveries) * 10, 0)
    summary = {
        "totalStops": len(deliveries),
        "totalOrders": len(deliveries),
        "totalDistance": round(total_distance, 2),
        "totalDuration": total_duration,
        "totalQuantity": total_quantity,
        "totalRevenue": round(total_revenue, 2),
        "codCollection": round(cod_collection, 2),
        "onlineOrders": round(online_orders, 2),
        "fuelCost": round(total_distance * 4.5, 2),
        "pendingStops": len([d for d in deliveries if d["status"] not in _FINISHED_DELIVERY_STATUSES]),
    }
    return {"success": True, "data": {"deliveries": deliveries, "summary": summary, "farm": farm}}


@router.get("/me/route")
async def get_my_route(
    orderIds: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """Get farmer's optimized pickup/delivery route for today."""
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    active_statuses = ["ready_for_delivery", "ready_for_pickup"]
    workflow_ids = _parse_workflow_order_ids(orderIds)
    route_query = {
        "farmerId": ObjectId(farmer_id),
        "orderStatus": {"$in": active_statuses},
        "deletedAt": None,
        "deliveryType": DeliveryType.DELIVERY.value,
        "fulfillmentMethod": "farmer",
        "fulfillmentStage": {"$in": ["packed", "dispatched"]},
        "deliveryResponsibility": "farmer",
        "selfDelivery": True,
    }
    if workflow_ids:
        route_query["_id"] = {"$in": workflow_ids}
    orders = await order_repository.find_many(route_query) or []

    # Customer-pickup orders do not travel through the farmer/partner delivery
    # route, but the route workspace also hosts their separate OTP/QR pickup
    # confirmation card. Keep them visible without requiring selfDelivery.
    pickup_query = {
        "farmerId": ObjectId(farmer_id),
        "orderStatus": "ready_for_pickup",
        "deletedAt": None,
        "deliveryType": DeliveryType.PICKUP.value,
        "fulfillmentMethod": "farmer",
    }
    if workflow_ids:
        pickup_query["_id"] = {"$in": workflow_ids}
    pickup_orders = await order_repository.find_many(pickup_query) or []
    pickup_orders = [
        order for order in pickup_orders
        if str(order.get("fulfillmentStage") or "").lower() in ("packed", "dispatched")
        or bool(order.get("packingComplete"))
    ]
    existing_route_ids = {str(order.get("_id")) for order in orders}
    orders.extend(
        order for order in pickup_orders
        if str(order.get("_id")) not in existing_route_ids
    )

    farm = await _get_farm_origin(farmer_id)

    stops = []
    total_distance = 0.0
    total_quantity = 0
    for order in orders:
        oid = str(order["_id"])
        try:
            await calculate_order_delivery_priority(order, persist=True)
        except Exception:
            logger.warning("Could not refresh route freshness priority for order %s", oid, exc_info=True)
        delivery_type = order.get("deliveryType", "delivery")
        addr = order.get("deliveryAddress", {}) or {}
        items = order.get("items", []) or []
        qty = sum(int(i.get("quantity", 0) or 0) for i in items)
        first = items[0] if items else {}
        product = first.get("productName") or first.get("name") or "Items"

        lat = lng = None
        if delivery_type == "delivery":
            lat, lng = await _stop_coords(addr, oid)
        else:
            lat, lng = farm["lat"], farm["lng"]

        dist = 0.0
        if delivery_type == "delivery":
            if farm["lat"] is not None and lat is not None:
                dist = _haversine_km(farm["lat"], farm["lng"], lat, lng)

        total_distance += dist
        total_quantity += qty
        stops.append({
            "id": oid,
            "orderId": oid,
            "orderNumber": order.get("orderNumber", ""),
            "buyerName": order.get("customerName", "Customer"),
            "location": addr.get("address") or addr.get("addressLine1") or "Pickup at farm",
            "city": addr.get("city", ""),
            "lat": lat,
            "lng": lng,
            "quantity": f"{qty} kg",
            "quantityKg": qty,
            "product": product,
            "items": [
                {"name": i.get("productName") or i.get("name") or "Item", "quantity": i.get("quantity", 1)}
                for i in items
            ],
            "status": order.get("orderStatus", "ready_for_delivery"),
            "time": order.get("deliveryTimeSlot", "Morning"),
            "deliveryType": delivery_type,
            "distance": round(dist, 2),
            "total": float(order.get("totalAmount", 0) or 0),
            "customerPhone": order.get("customerPhone", ""),
            "priority": int(order.get("priority", 1) or 1),
            "priorityLabel": order.get("priorityLabel") or "normal",
            "priorityReason": order.get("priorityReason") or "",
            "deliveryDeadline": order.get("deliveryDeadline"),
            "deliveryHoursRemaining": order.get("deliveryHoursRemaining"),
            "freshnessDeadline": order.get("freshnessDeadline"),
            "shelfLifeDays": order.get("shelfLifeDays"),
        })

    # Fresh priority is recalculated for every stop just above. Urgent orders
    # execute first, then high, then normal; deadline and distance break ties.
    def _route_execution_key(stop: dict):
        deadline = stop.get("deliveryDeadline")
        if isinstance(deadline, datetime):
            deadline_key = deadline.replace(tzinfo=None)
        elif isinstance(deadline, str):
            try:
                deadline_key = datetime.fromisoformat(deadline.replace("Z", "+00:00")).replace(tzinfo=None)
            except ValueError:
                deadline_key = datetime.max
        else:
            deadline_key = datetime.max
        return (
            -int(stop.get("priority") or 1),
            deadline_key,
            float(stop.get("distance") or 0),
        )

    if workflow_ids:
        # Preserve the optimized Smart Route order during execution.
        route_position = {str(order_id): index for index, order_id in enumerate(workflow_ids)}
        stops.sort(key=lambda stop: route_position.get(str(stop.get("orderId")), len(route_position)))
    else:
        stops.sort(key=_route_execution_key)
    total_duration = round(total_distance / 25 * 60 + len(stops) * 10, 0)
    summary = {
        "totalDistance": round(total_distance, 2),
        "totalDuration": total_duration,
        "totalQuantity": total_quantity,
        "totalRevenue": round(sum(s["total"] for s in stops), 2),
        "totalStops": len(stops),
        "pendingStops": len([s for s in stops if s["status"] not in ("delivered", "picked_up")]),
    }
    return {"success": True, "data": {"route": stops, "summary": summary, "farm": farm}}


@router.put("/me/route/start")
async def start_my_route(
    orderIds: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """Mark the current route's delivery orders as self-delivery."""
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    active_statuses = ["ready_for_delivery"]
    workflow_ids = _parse_workflow_order_ids(orderIds)
    start_query = {"farmerId": ObjectId(farmer_id), "orderStatus": {"$in": active_statuses}, "deletedAt": None}
    if workflow_ids: start_query["_id"] = {"$in": workflow_ids}
    orders = await order_repository.find_many(start_query)
    updated = 0
    for order in orders or []:
        if order.get("deliveryType") != "delivery":
            continue
        if str(order.get("deliveryDecision") or "").lower() != "self_delivery":
            continue
        # Route start is the actual dispatch point. Confirmation only reserves
        # the order for farmer self-delivery and does not dispatch it.
        now = datetime.utcnow()
        try:
            await calculate_order_delivery_priority(order, persist=True)
        except Exception:
            logger.warning("Could not refresh route-start priority for order %s", order.get("_id"), exc_info=True)
        ok = await order_repository.update(
            {"_id": order["_id"]},
            {
                "selfDelivery": True,
                "orderStatus": "ready_for_delivery",
                "fulfillmentStage": "dispatched",
                "dispatchedAt": now,
                "dispatchReadyChecklistComplete": True,
                "deliveryDispatchStatus": "dispatched",
                "deliveryDispatchAt": now,
                "deliveryDecisionStatus": "route_started",
                "deliveryRouteStartedAt": now,
                "updatedAt": now,
            },
        )
        if ok:
            updated += 1
    return {"success": True, "data": {"updatedStops": updated}, "message": "Route started"}


@router.post("/me/route/location")
async def update_my_route_location(
    body: FarmerRouteLocationRequest,
    current_user: dict = Depends(get_current_user),
):
    """Persist the farmer's latest GPS fix against their active self-delivery orders."""
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    now = datetime.utcnow()
    recorded_at = body.recordedAt or now
    query = {
        "farmerId": ObjectId(farmer_id),
        "deletedAt": None,
        "deliveryType": DeliveryType.DELIVERY.value,
        "fulfillmentMethod": "farmer",
        "deliveryResponsibility": "farmer",
        "selfDelivery": True,
        "deliveryDecisionStatus": "route_started",
        "orderStatus": {"$in": ["ready_for_delivery", "in_transit"]},
    }
    active_orders = await order_repository.find_many(query) or []
    location = {
        "lat": body.lat,
        "lng": body.lng,
        "accuracy": body.accuracy,
        "heading": body.heading,
        "speed": body.speed,
        "recordedAt": recorded_at,
    }
    updated = 0
    for order in active_orders:
        if await order_repository.update({"_id": order["_id"]}, {
            "farmerLiveLocation": location,
            "farmerLastLocationAt": now,
            "updatedAt": now,
        }):
            updated += 1
    return {
        "success": True,
        "data": {"updatedOrders": updated, "recordedAt": recorded_at},
        "message": "Farmer route location updated",
    }


@router.put("/me/route/{order_id}/status")
async def update_route_stop_status(
    order_id: str,
    body: RouteStopUpdateRequest,
    current_user: dict = Depends(get_current_user),
):
    """Complete a single route stop.

    - delivery orders: ready_for_delivery -> delivered (farmer self-delivery)
    - pickup orders: ready_for_pickup -> picked_up (farmer confirms hand-off)
    """
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    order = await order_repository.get_by_id(order_id)
    if not order or str(order.get("farmerId")) != farmer_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")

    is_pickup = order.get("deliveryType") == DeliveryType.PICKUP.value
    if is_pickup:
        if body.status != "picked_up":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Pickup stops can only be marked picked_up",
            )
        ok = await order_repository.update_order_status(
            order_id, "picked_up", farmer_id, body.note or "Farmer confirmed pickup on route"
        )
        if not ok:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Failed to update stop")
        try:
            await payment_repository.update_payment_status(order_id, PaymentStatus.PAID)
        except Exception:
            pass
        try:
            await OrderService.update_inventory_after_delivery(order_id)
        except Exception:
            pass
        try:
            await order_repository.update_order_field(order_id, "pickedUpAt", datetime.utcnow())
        except Exception:
            pass
        try:
            await NotificationService.send_custom_notification(
                str(order["customerId"]),
                "Thank you for picking up your order! Your payment has been processed.",
            )
        except Exception:
            pass
    else:
        if body.status != "delivered":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Delivery stops can only be marked delivered",
            )
        # Refresh freshness/deadline priority immediately before the final farmer hand-off.
        try:
            refreshed_priority = await calculate_order_delivery_priority(order, persist=True)
            order.update(refreshed_priority)
            await order_repository.update(
                {"_id": order["_id"]},
                {"priorityLastCheckedAt": datetime.utcnow(), "updatedAt": datetime.utcnow()},
            )
        except Exception:
            logger.warning("Could not refresh delivery stop priority for order %s", order_id, exc_info=True)
        if not order.get("selfDelivery"):
            await order_repository.update_order_field(order_id, "selfDelivery", True)
        updated = await OrderService.update_order_status(
            order_id,
            farmer_id,
            "farmer",
            OrderStatusUpdate(status="delivered", note=body.note or "Farmer completed delivery on route"),
        )
        if not updated:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid status transition or access denied",
            )
        await delivery_job_repository.complete_by_order(order_id)

    _notify_delivery_map(
        farmer_id,
        "order.delivered",
        orderId=order_id,
        orderNumber=order.get("orderNumber", ""),
        status=body.status,
    )

    return {"success": True, "message": "Route stop updated"}


class PickupVerifyRequest(BaseModel):
    code: str = Field(..., min_length=4, max_length=12, description="Pickup verification code shown by the customer")


@router.put("/me/orders/{order_id}/confirm-pickup")
async def confirm_farm_pickup(
    order_id: str,
    body: PickupVerifyRequest,
    current_user: dict = Depends(get_current_user),
):
    """Farmer confirms a farm-pickup hand-off.

    The customer presents the 6-digit pickup code (or scans its QR) at the
    farm. The farmer enters the code and confirms; only a matching code
    advances the order to ``picked_up``, preventing false collection.
    """
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    order = await order_repository.get_by_id(order_id)
    if not order or str(order.get("farmerId")) != farmer_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")

    is_pickup = order.get("deliveryType") == DeliveryType.PICKUP.value
    if not is_pickup:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Not a pickup order")
    if order.get("orderStatus") != "ready_for_pickup":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Order is not ready for pickup",
        )

    expected = order.get("pickupCode")
    if not expected:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No pickup code issued for this order")
    if body.code.strip() != str(expected):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid pickup code")

    updated = await OrderService.update_order_status(
        order_id,
        farmer_id,
        "farmer",
        OrderStatusUpdate(status="picked_up", note="Farmer verified pickup code and confirmed hand-off"),
    )
    if not updated:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to confirm pickup",
        )

    _notify_delivery_map(
        farmer_id,
        "order.picked_up",
        orderId=order_id,
        orderNumber=order.get("orderNumber", ""),
        status="picked_up",
    )

    return {"success": True, "message": "Pickup confirmed successfully"}


class DeliveryProblemReport(BaseModel):
    category: str
    note: Optional[str] = None


DELIVERY_PROBLEM_CATEGORIES = [
    "customer_unavailable",
    "wrong_address",
    "customer_cancelled",
    "vehicle_problem",
    "product_damaged",
    "payment_problem",
    "weather_problem",
    "other",
]


@router.get("/me/delivery-problem-categories")
async def delivery_problem_categories(current_user: dict = Depends(get_current_user)):
    """Categories offered when reporting a delivery problem."""
    _ensure_farmer(current_user)
    return {"success": True, "data": {"categories": DELIVERY_PROBLEM_CATEGORIES}}


@router.post("/me/route/{order_id}/problem")
async def report_route_problem(
    order_id: str,
    body: DeliveryProblemReport,
    current_user: dict = Depends(get_current_user),
):
    """Report a delivery problem instead of silently failing the order.

    The report is stored on the order (so the map/calendar flag it) and the
    farmer is pointed at the follow-up actions: retry later via reschedule,
    open the order to the partner marketplace, or cancel the delivery request.
    """
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    order = await order_repository.get_by_id(order_id)
    if not order or str(order.get("farmerId")) != farmer_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")

    category = (body.category or "").strip()
    if category not in DELIVERY_PROBLEM_CATEGORIES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"category must be one of {', '.join(DELIVERY_PROBLEM_CATEGORIES)}",
        )

    report = {
        "category": category,
        "note": (body.note or "").strip() or None,
        "reportedAt": datetime.utcnow().isoformat(),
        "orderStatus": order.get("orderStatus", ""),
    }
    ok = await order_repository.update_order_field(order_id, "deliveryProblem", report)
    if not ok:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Failed to save problem report")

    _notify_delivery_map(
        farmer_id,
        "order.problem",
        orderId=order_id,
        orderNumber=order.get("orderNumber", ""),
        category=category,
    )
    return {
        "success": True,
        "data": {
            "orderId": order_id,
            **report,
            "suggestedActions": ["reschedule", "open_marketplace", "self_deliver", "cancel_request"],
        },
        "message": "Problem reported. Choose the next step for this order.",
    }


# ---------------------------------------------------------------------------
# Order Map — radius-based self-delivery / delivery-partner assignment
# ---------------------------------------------------------------------------

# Fixed business rule for automatic nearby-vs-long-distance routing.
# The user-selected map radius is a visual filter, not a routing threshold.
NEARBY_DELIVERY_THRESHOLD_KM = 15.0

class DeliveryMapRadiusRequest(BaseModel):
    radius: int = Field(15, ge=1, le=200)
    maxOrders: Optional[int] = Field(None, ge=1, le=500)
    maxWeightKg: Optional[float] = Field(None, ge=1, le=10000)
    maxRouteMinutes: Optional[int] = Field(None, ge=15, le=1440)


class AssignOutsideRequest(BaseModel):
    radius: int = Field(15, ge=1, le=200)
    mode: str = "marketplace"  # "marketplace" | "ai" | "manual"
    partnerIds: Optional[dict] = None  # orderId -> partnerId (explicit manual picks)


class SelfDeliveryPlanRequest(BaseModel):
    method: str = Field(..., pattern="^(route|radius)$")
    orderIds: list[str] = Field(default_factory=list, max_length=500)
    radius: float = Field(15, ge=1, le=200)
    destination: Optional[dict] = None


class AssignmentUpdateRequest(BaseModel):
    mode: str  # "self" | "partner"
    partnerId: Optional[str] = None


class PartnerRouteRequest(BaseModel):
    route: str = Field(..., pattern="^(nearby|long_distance)$")
    radius: int = Field(15, ge=1, le=200)
    orderIds: Optional[list[str]] = None
    mode: str = Field("marketplace", pattern="^(marketplace|manual|ai)$")


class JobExpiryRequest(BaseModel):
    minutes: int = Field(JOB_DEFAULT_EXPIRY_MINUTES, ge=15, le=720)


class DeliveryCapacityRequest(BaseModel):
    maxOrders: int = Field(20, ge=1, le=500)
    maxWeightKg: float = Field(100, ge=1, le=10000)
    maxRouteMinutes: int = Field(180, ge=30, le=1440)
    fuelCostPerKm: float = Field(4.5, ge=0, le=200)


_DEFAULT_DELIVERY_CAPACITY: dict = {
    "maxOrders": 20,
    "maxWeightKg": 100.0,
    "maxRouteMinutes": 180,
    "fuelCostPerKm": 4.5,
}


async def _get_delivery_capacity(farmer_id: str) -> dict:
    """Farmer's delivery capacity settings (with sensible defaults)."""
    cap = dict(_DEFAULT_DELIVERY_CAPACITY)
    try:
        user = await UserService.get_user_by_id(farmer_id)
        stored = (user or {}).get("deliveryCapacity") or {}
        for key in cap:
            if stored.get(key) is not None:
                cap[key] = float(stored[key])
        cap["maxOrders"] = int(cap["maxOrders"])
        cap["maxRouteMinutes"] = int(cap["maxRouteMinutes"])
    except Exception:
        logger.warning("Could not load delivery capacity for farmer %s", farmer_id, exc_info=True)
    return cap


@router.get("/me/delivery-capacity")
async def get_delivery_capacity(current_user: dict = Depends(get_current_user)):
    """Get the farmer's delivery capacity (orders / weight / route time / fuel rate)."""
    _ensure_farmer(current_user)
    return {"success": True, "data": await _get_delivery_capacity(str(current_user["_id"]))}


@router.put("/me/delivery-capacity")
async def update_delivery_capacity(
    body: DeliveryCapacityRequest,
    current_user: dict = Depends(get_current_user),
):
    """Save the farmer's delivery capacity used by bulk-accept and profitability."""
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    data = {
        "maxOrders": body.maxOrders,
        "maxWeightKg": body.maxWeightKg,
        "maxRouteMinutes": body.maxRouteMinutes,
        "fuelCostPerKm": body.fuelCostPerKm,
    }
    ok = await user_repository.update({"_id": ObjectId(farmer_id)}, {"deliveryCapacity": data})
    if not ok:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Failed to save delivery capacity")
    return {"success": True, "data": data, "message": "Delivery capacity updated"}


def _valid_coord(lat, lng) -> bool:
    try:
        lat = float(lat)
        lng = float(lng)
    except (TypeError, ValueError):
        return False
    return -90 <= lat <= 90 and -180 <= lng <= 180


async def _partner_display(partner: dict) -> dict:
    """Human-friendly partner info (id, name, phone, userId)."""
    name = "Delivery Partner"
    phone = ""
    user_id = str(partner.get("userId") or "")
    try:
        user = await UserService.get_user_by_id(user_id) if user_id else None
        if user:
            name = (
                f"{user.get('firstName', '')} {user.get('lastName', '')}".strip()
                or user.get("name")
                or name
            )
            phone = user.get("phone") or ""
    except Exception:
        pass
    return {"id": str(partner["_id"]), "name": name, "phone": phone, "userId": user_id}


async def _available_partners_with_load(center: dict, radius_km: int = 50) -> list:
    """Available verified delivery partners near the center with current load."""
    partners = []
    if center.get("lat") is not None:
        try:
            partners = await delivery_repository.get_nearby_partners(
                center["lat"], center["lng"], radius_km, limit=30
            )
        except Exception:
            partners = []
    if not partners:
        # Fallback when the $near query fails (e.g. the 2dsphere index on
        # currentLocation is missing): filter available partners by haversine.
        all_available = await delivery_repository.get_available_partners(None, None, limit=50)
        for p in all_available or []:
            coords = (p.get("currentLocation") or {}).get("coordinates")
            if not coords:
                partners.append(p)
            elif center.get("lat") is not None:
                d = _haversine_km(center["lat"], center["lng"], coords[1], coords[0])
                if d <= radius_km:
                    partners.append(p)
    result = []
    for p in partners or []:
        info = await _partner_display(p)
        load = await delivery_assignment_repository.count_active_for_partner(str(p["_id"]))
        dist = None
        coords = (p.get("currentLocation") or {}).get("coordinates")
        if center.get("lat") is not None and coords:
            dist = round(_haversine_km(center["lat"], center["lng"], coords[1], coords[0]), 2)
        result.append({
            **info,
            "rating": round(float(p.get("rating", 0) or 0), 1),
            "vehicleType": p.get("vehicleType", "bike"),
            "vehicleNumber": p.get("vehicleNumber", ""),
            "capacity": p.get("capacity"),
            "activeLoad": load,
            "distanceKm": dist,
            "isAvailable": bool(p.get("isAvailable")),
            "status": p.get("status", "offline"),
            "isVerified": bool(p.get("isVerified")),
        })
    result.sort(key=lambda x: (x["activeLoad"], x["distanceKm"] if x["distanceKm"] is not None else 1e9))
    return result


async def _map_order_payload(
    order: dict,
    farm: dict,
    center: dict,
    radius: float,
    customers: Optional[dict] = None,
    refresh_coords: bool = False,
    job_info: Optional[dict] = None,
) -> dict:
    """Build the delivery-map order payload and classify it into a radius bucket.

    ``customers`` maps customerId -> user document so the map shows the real
    customer name/phone even when the order row only stores a customerId.
    ``refresh_coords`` re-geocodes the delivery address so fake/seed stored
    coordinates are replaced with the true location.
    """
    oid = str(order["_id"])
    try:
        await calculate_order_delivery_priority(order, persist=True)
    except Exception:
        logger.warning("Could not refresh freshness priority for order %s", oid, exc_info=True)
    delivery_type = order.get("deliveryType", "delivery")
    addr = order.get("deliveryAddress", {}) or {}
    items = order.get("items", []) or []
    qty = sum(int(i.get("quantity", 0) or 0) for i in items)
    first = items[0] if items else {}
    product = first.get("productName") or first.get("name") or "Items"
    product_id = first.get("productId") or first.get("product_id") or first.get("variantId") or first.get("variant_id")
    status = order.get("orderStatus", "pending")
    fulfillment_method = str(order.get("fulfillmentMethod") or "").lower()
    fulfillment_stage = str(order.get("fulfillmentStage") or "").lower()
    total = float(order.get("totalAmount", 0) or 0)
    payment_method = str(order.get("paymentMethod", "") or "").lower()
    time_slot = order.get("deliveryTimeSlot") or "Morning"
    is_pickup = delivery_type == DeliveryType.PICKUP.value

    cust = (customers or {}).get(str(order.get("customerId"))) or {}
    # Keep the customer's stored address available as a final geocoding source.
    # This is important for older orders whose checkout record has no
    # coordinates yet.
    if not addr:
        for candidate in (
            cust.get("deliveryAddress"),
            cust.get("shippingAddress"),
            cust.get("address"),
            cust.get("location"),
        ):
            if isinstance(candidate, dict) and candidate:
                addr = candidate
                break
            if isinstance(candidate, str) and candidate.strip():
                addr = {"address": candidate.strip()}
                break
    first_name = cust.get("firstName") or cust.get("name") or ""
    last_name = cust.get("lastName") or ""
    real_name = " ".join(p for p in (first_name, last_name) if p).strip()
    customer_name = order.get("customerName") or real_name or "Customer"
    customer_phone = order.get("customerPhone") or cust.get("phone") or cust.get("mobile") or ""

    lat = lng = None
    if is_pickup:
        lat, lng = farm.get("lat"), farm.get("lng")
    else:
        # Orders created through different checkout versions can store the
        # destination under deliveryAddress, shippingAddress, or customerAddress.
        # Resolve them in that order so every genuinely packed order gets its
        # real customer location instead of silently becoming an unlocated stop.
        address_candidates = [
            addr,
            order.get("shippingAddress") or {},
            order.get("customerAddress") or {},
            order.get("address") or {},
        ]
        seen_queries = set()
        for candidate in address_candidates:
            if not isinstance(candidate, dict):
                continue
            key = repr(sorted((str(k), str(v)) for k, v in candidate.items() if k != "location"))
            if key in seen_queries:
                continue
            seen_queries.add(key)
            lat, lng = await _stop_coords(candidate, oid, refresh=refresh_coords)
            if lat is not None and lng is not None:
                # Keep the payload address consistent with the resolved
                # destination so the marker/details refer to the same place.
                if not addr and candidate:
                    addr = candidate
                break

        # Last fallback: use customer profile address/location when checkout
        # did not copy the destination onto the order document.
        if lat is None or lng is None:
            customer_candidates = [
                cust.get("location") if isinstance(cust, dict) else None,
                cust.get("address") if isinstance(cust, dict) else None,
                cust.get("deliveryAddress") if isinstance(cust, dict) else None,
                cust.get("shippingAddress") if isinstance(cust, dict) else None,
            ]
            for candidate in customer_candidates:
                if not isinstance(candidate, dict):
                    continue
                lat, lng = await _stop_coords(candidate, oid, refresh=False)
                if lat is not None and lng is not None:
                    break

    dist = None
    if lat is not None and center.get("lat") is not None:
        dist = round(_haversine_km(center["lat"], center["lng"], lat, lng), 2)

    in_radius = dist is not None and dist <= radius

    has_partner = bool(order.get("deliveryPartnerId"))
    is_delivered = status in ("delivered", "picked_up")
    is_problem = status == "failed" or bool(order.get("deliveryProblem"))
    job = job_info or {}
    job_status = job.get("status")
    no_partner_found = job_status in (JOB_NO_PARTNER_FOUND, "expired")
    if is_delivered:
        delivery_state = "delivered"
    elif is_problem:
        delivery_state = "problem"
    elif is_pickup or order.get("selfDelivery"):
        delivery_state = "self_delivery"
    elif has_partner:
        delivery_state = "partner_assigned"
    elif order.get("partnerAssignmentOpen") or job_status == JOB_OPEN:
        delivery_state = "partner_assignment_open"
    elif order.get("partnerRequested"):
        delivery_state = "partner_assignment_pending"
    else:
        delivery_state = "pending_assignment"

    # The three-way assignment bucket drives the map markers, the per-order
    # assignment selector and the summary counts (self / partner / unassigned).
    if has_partner or order.get("partnerRequested"):
        assignment = "partner"
    elif is_pickup or order.get("selfDelivery"):
        assignment = "self"
    else:
        assignment = "unassigned"

    return {
        "id": oid,
        "orderId": oid,
        "orderNumber": order.get("orderNumber", ""),
        "customerId": str(order.get("customerId")) if order.get("customerId") else None,
        "memberId": str(order.get("memberId")) if order.get("memberId") else None,
        "buyerName": customer_name,
        "customerName": customer_name,
        "customerPhone": customer_phone,
        "location": addr.get("address") or addr.get("addressLine1") or "Pickup at farm",
        "address": addr.get("address") or addr.get("addressLine1") or "Pickup at farm",
        "city": addr.get("city", ""),
        "lat": lat,
        "lng": lng,
        "quantity": f"{qty} kg",
        "quantityKg": qty,
        "product": product,
        "productId": str(product_id) if product_id else None,
        "items": [
            {"name": i.get("productName") or i.get("name") or "Item", "quantity": i.get("quantity", 1)}
            for i in items
        ],
        "status": status,
        "fulfillmentMethod": fulfillment_method or None,
        "fulfillmentSource": str(order.get("fulfillmentSource") or "").lower() or None,
        "fulfillmentStage": fulfillment_stage or None,
        "packingComplete": bool(order.get("packingComplete")),
        "readyForFarmerRoute": (
            delivery_type == DeliveryType.DELIVERY.value
            and fulfillment_method == "farmer"
            and fulfillment_stage == "packed"
            and not has_partner
            and str(order.get("deliveryResponsibility") or "") in ("", "farmer")
            and not is_delivered
            and not is_problem
        ),
        "time": time_slot,
        "deliveryDay": order.get("deliveryDay", ""),
        "deliveryTimeSlot": time_slot,
        "timeWindow": f"{time_slot} ({order.get('deliveryDay') or 'Today'})",
        "deliveryType": delivery_type,
        "deliveryResponsibility": order.get("deliveryResponsibility"),
        "isPickup": is_pickup,
        "distance": dist,
        "inRadius": in_radius,
        "deliveryDistanceFromFarmKm": order.get("deliveryDistanceFromFarmKm", dist),
        "deliveryDecision": order.get("deliveryDecision"),
        "deliveryDecisionSource": order.get("deliveryDecisionSource"),
        "deliveryDecisionThresholdKm": order.get("deliveryDecisionThresholdKm", radius),
        "automaticDecisionPreview": (
            "nearby" if dist is not None and dist <= radius else
            "long_distance" if dist is not None else None
        ),
        "total": total,
        "paymentMethod": payment_method,
        "isCOD": payment_method == "cash",
        "priority": int(order.get("priority", 0) or 0),
        "priorityLabel": order.get("priorityLabel") or "normal",
        "priorityReason": order.get("priorityReason") or "",
        "deliveryDeadline": order.get("deliveryDeadline"),
        "deliveryHoursRemaining": order.get("deliveryHoursRemaining"),
        "deliveryWindowDays": order.get("deliveryWindowDays", 4),
        "freshnessDeadline": order.get("freshnessDeadline"),
        "harvestDate": order.get("harvestDate"),
        "shelfLifeDays": order.get("shelfLifeDays"),
        "deadlinePassed": bool(order.get("deadlinePassed")),
        "selfDelivery": bool(order.get("selfDelivery")),
        "deliveryPartnerId": str(order["deliveryPartnerId"]) if has_partner else None,
        "deliveryPartnerName": order.get("deliveryPartnerName") or "",
        "assignment": assignment,
        "deliveryState": delivery_state,
        "deliveryProblem": is_problem,
        "partnerAssignmentOpen": bool(order.get("partnerAssignmentOpen")) or job_status == JOB_OPEN,
        "jobStatus": job_status,
        "noPartnerFound": no_partner_found,
        "jobExpiresAt": job.get("expiresAt") if job else None,
        "canComplete": status in _ROUTE_COMPLETABLE_STATUSES,
        "deliveredAt": order.get("deliveredAt") or order.get("updatedAt"),
        "isDelivered": is_delivered,
        "physicalStopKey": (
            f"{float(lat):.6f},{float(lng):.6f}"
            if lat is not None and lng is not None else None
        ),
    }


def _annotate_physical_stops(payloads: list[dict]) -> None:
    """Annotate independent orders with shared physical-stop metadata.

    Same coordinates mean one physical visit, regardless of customer/product.
    This is display/routing metadata only; it never merges order records.
    """
    groups: dict[str, list[dict]] = {}
    for payload in payloads:
        key = payload.get("physicalStopKey")
        if key:
            groups.setdefault(key, []).append(payload)
    for key, group in groups.items():
        names = list(dict.fromkeys(str(p.get("customerName") or "Customer") for p in group))
        products = list(dict.fromkeys(str(p.get("product") or "Items") for p in group))
        total_weight = round(sum(float(p.get("quantityKg") or 0) for p in group), 2)
        for payload in group:
            payload["physicalStopOrderCount"] = len(group)
            payload["physicalStopCustomerCount"] = len(names)
            payload["physicalStopProductCount"] = len(products)
            payload["physicalStopTotalWeight"] = total_weight
            payload["physicalStopCustomers"] = names
            payload["physicalStopProducts"] = products
            payload["isGroupedPhysicalStop"] = len(group) > 1


@router.get("/me/delivery-map")
async def get_my_delivery_map(
    radius: int = Query(15, ge=1, le=200),
    lat: Optional[float] = Query(None),
    lng: Optional[float] = Query(None),
    delivered: str = Query("today"),
    current_user: dict = Depends(get_current_user),
):
    """All orders on a map, split into within / outside radius buckets.

    ``radius`` is measured from the farm (or from the supplied ``lat``/``lng``
    override). The within-radius bucket is determined with a MongoDB
    ``$geoWithin`` spherical query on the order's GeoJSON delivery address.

    ``delivered`` selects the time window for the whole map (today | week |
    month | year | all). It filters active orders by their creation date and
    completed deliveries by their delivered date, so every panel on the page
    (within / outside / unlocated / delivered / summary) reflects the same
    selected window.
    """
    _ensure_farmer(current_user)
    delivered_window = (delivered or "today").strip().lower()
    if delivered_window not in _DELIVERED_WINDOWS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="delivered must be one of today, week, month, year, all",
        )
    farmer_id = str(current_user["_id"])
    farm = await _get_farm_origin(farmer_id)
    if _valid_coord(lat, lng):
        farm = {**farm, "lat": float(lat), "lng": float(lng)}
    center = {"lat": farm.get("lat"), "lng": farm.get("lng")}
    window_start = _delivered_window_start(delivered_window, datetime.utcnow())

    # Fetch the farmer's non-deleted orders first, then determine packed
    # eligibility from the packing state. Do not rely on orderStatus alone:
    # packing can complete while the order remains in "processing".
    orders_filter = {
        "farmerId": ObjectId(farmer_id),
        "deletedAt": None,
    }
    # Active packed Farmer Fulfillment orders are the source of the
    # Farmer Order Map. Do NOT apply the delivered-window date filter to these
    # orders: a packed order must remain visible until its delivery decision is
    # completed, even if it was packed before the selected reporting window.
    orders = await order_repository.find_many(orders_filter)
    orders = orders or []
    # Keep every active packed Farmer Fulfillment order visible on the map.
    # Customer-pickup orders are displayed in their own section by the UI;
    # the self-delivery-plan API below excludes them from delivery routing.
    # Terminal orders and orders already assigned a delivery decision are
    # excluded from the fresh delivery-decision queue.
    orders = [
        o for o in orders
        if str(o.get("fulfillmentMethod") or o.get("fulfillment_route") or "").lower()
        in ("farmer", "farm_direct")
        and str(o.get("orderStatus") or o.get("status") or "").lower()
        not in _FINISHED_DELIVERY_STATUSES
        and not bool(o.get("packingCancelled"))
        and is_packed_farmer_order(o)
        and not bool(o.get("deliveryPartnerId"))
        and not bool(o.get("partnerRequested"))
        and not bool(o.get("selfDelivery"))
        and str(o.get("deliveryDecision") or "").lower()
        not in ("self_delivery", "nearby", "long_distance")
    ]

    # Index delivery jobs without re-reading every order from MongoDB. The
    # delivery-map request can contain many packed orders, so the old N+1
    # order lookup made this endpoint slow enough to hit the frontend timeout.
    await delivery_job_repository.sweep_expired(farmer_id)
    farmer_jobs = await delivery_job_repository.get_jobs_by_farmer(farmer_id)
    jobs_by_order = {}
    orders_by_id = {str(o["_id"]): o for o in orders}
    for j in (farmer_jobs or []):
        jid, oid = str(j["_id"]), str(j.get("orderId"))
        order = orders_by_id.get(oid)
        if not order:
            continue
        o_status = order.get("orderStatus")
        if o_status in ("delivered", "picked_up") and j.get("status") == JOB_ACCEPTED:
            await delivery_job_repository.complete_by_order(oid)
            j["status"] = JOB_DELIVERED
        elif j.get("orderStatus") != o_status:
            await delivery_job_repository.sync_order_status(jid, o_status)
            j["orderStatus"] = o_status
        if order.get("selfDelivery") and j.get("status") == JOB_OPEN:
            await delivery_job_repository.cancel_by_order(oid, "Order switched to self delivery")
            j["status"] = "cancelled"
        jobs_by_order[oid] = j

    delivered_filter = {"farmerId": ObjectId(farmer_id), "orderStatus": "delivered", "deletedAt": None}
    dstart = _delivered_window_start(delivered_window, datetime.utcnow())
    if dstart is not None:
        delivered_filter["deliveredAt"] = {"$gte": dstart}
    delivered_orders = await order_repository.find_many(delivered_filter)
    delivered_orders = delivered_orders or []

    # Keep automatically decided long-distance Farmer Fulfillment orders
    # visible after they leave the fresh-decision queue. The farmer needs a
    # persistent place to inspect warehouse allocation and pending handoffs.
    long_distance_orders = await order_repository.find_many({
        "farmerId": ObjectId(farmer_id),
        "deletedAt": None,
        "deliveryType": {"$ne": DeliveryType.PICKUP.value},
        "orderStatus": {"$nin": list(_FINISHED_DELIVERY_STATUSES)},
        "$or": [
            {"deliveryDecision": "long_distance"},
            {"deliveryPartnerRoute": "long_distance"},
        ],
    }) or []
    long_distance_orders = [
        o for o in long_distance_orders
        if str(o.get("fulfillmentMethod") or o.get("fulfillment_route") or "").lower()
        in ("farmer", "farm_direct")
    ]

    customer_ids = {
        str(o.get("customerId"))
        for o in (orders + delivered_orders + long_distance_orders)
        if o.get("customerId")
    }
    customers = {}
    if customer_ids:
        try:
            for c in (await user_repository.get_by_ids(list(customer_ids))) or []:
                customers[str(c["_id"])] = c
        except Exception:
            logger.warning("Failed to resolve delivery-map customer details", exc_info=True)

    # Resolve map payloads concurrently. Address geocoding is the expensive
    # part of this endpoint; doing it sequentially caused timeouts when several
    # packed orders had older checkout addresses without saved coordinates.
    delivered_payloads = await asyncio.gather(*[
        _map_order_payload(order, farm, center, radius, customers=customers)
        for order in delivered_orders
    ])
    for payload in delivered_payloads:
        payload["isDelivered"] = True
    delivered_payloads.sort(key=lambda p: (p["distance"] or 0))
    _annotate_physical_stops(delivered_payloads)

    payloads = await asyncio.gather(*[
        _map_order_payload(
            order, farm, center, radius, customers=customers,
            refresh_coords=True, job_info=jobs_by_order.get(str(order["_id"])),
        )
        for order in orders
    ])
    _annotate_physical_stops(payloads)

    long_distance_payloads = await asyncio.gather(*[
        _map_order_payload(
            order, farm, center, radius, customers=customers,
            refresh_coords=False,
        )
        for order in long_distance_orders
    ])
    for payload, order in zip(long_distance_payloads, long_distance_orders):
        allocations = []
        for allocation in (order.get("warehouseAllocations") or []):
            if not isinstance(allocation, dict):
                continue
            allocations.append({
                "warehouseId": str(allocation.get("warehouseId") or ""),
                "warehouseName": allocation.get("warehouseName") or "Warehouse",
                "productName": allocation.get("productName") or "Product",
                "quantity": float(allocation.get("quantity") or 0),
                "unit": allocation.get("unit") or "kg",
                "batchNumber": allocation.get("batchNumber"),
            })
        warehouse_ids = order.get("warehouseIds") or []
        payload.update({
            "deliveryDecision": "long_distance",
            "deliveryDecisionStatus": order.get("deliveryDecisionStatus"),
            "transferStatus": order.get("transferStatus") or order.get("deliveryDecisionStatus") or "warehouse_transfer_pending",
            "logisticsMode": order.get("logisticsMode") or "farmer_to_warehouse_to_local_hub_to_delivery_partner",
            "warehouseCount": int(order.get("warehouseCount") or len(warehouse_ids) or len({
                str(a.get("warehouseId")) for a in allocations if a.get("warehouseId")
            })),
            "warehouseAllocations": allocations,
            "consolidationWarehouseName": order.get("consolidationWarehouseName"),
            "finalLocalHub": (
                order.get("nearbyFulfillmentLocation")
                if isinstance(order.get("nearbyFulfillmentLocation"), dict)
                else None
            ),
            "routeSetupError": order.get("partnerRouteSetupError"),
        })

    within = [p for p in payloads if p["inRadius"]]
    outside = [p for p in payloads if not p["inRadius"] and p["distance"] is not None]
    unlocated = [p for p in payloads if p["distance"] is None]
    outside.sort(key=lambda p: (p["distance"] or 0))
    within.sort(key=lambda p: (p["distance"] or 0))

    cod_collection = round(sum(p["total"] for p in payloads if p["isCOD"]), 2)
    online_orders = round(sum(p["total"] for p in payloads if not p["isCOD"]), 2)

    # Order Summary panel: value, product weight and estimated travel distance.
    total_value = round(sum(p["total"] for p in payloads), 2)
    within_value = round(sum(p["total"] for p in within), 2)
    outside_value = round(sum(p["total"] for p in outside), 2)
    total_weight = round(sum(float(p.get("quantityKg") or 0) for p in payloads), 2)
    within_weight = round(sum(float(p.get("quantityKg") or 0) for p in within), 2)
    outside_weight = round(sum(float(p.get("quantityKg") or 0) for p in outside), 2)
    # Estimated distance: straight-line round-trip covering every active stop.
    est_distance = round(
        sum(float(p.get("distance") or 0) for p in payloads) * 2, 2
    )
    within_distance = round(sum(float(p.get("distance") or 0) for p in within) * 2, 2)
    outside_distance = round(sum(float(p.get("distance") or 0) for p in outside) * 2, 2)

    physical_stop_keys = {p.get("physicalStopKey") for p in payloads if p.get("physicalStopKey")}
    within_physical_stop_keys = {p.get("physicalStopKey") for p in within if p.get("physicalStopKey")}
    outside_physical_stop_keys = {p.get("physicalStopKey") for p in outside if p.get("physicalStopKey")}

    summary = {
        "radius": radius,
        "totalOrders": len(payloads),
        "physicalStops": len(physical_stop_keys),
        "withinPhysicalStops": len(within_physical_stop_keys),
        "outsidePhysicalStops": len(outside_physical_stop_keys),
        "withinRadius": len(within),
        "outsideRadius": len(outside),
        "unlocated": len(unlocated),
        "selfDelivery": sum(1 for p in payloads if p["assignment"] == "self"),
        "partnerAssigned": sum(1 for p in payloads if p["assignment"] == "partner"),
        "unassigned": sum(1 for p in payloads if p["assignment"] == "unassigned"),
        "waitingForPartner": sum(1 for p in payloads if p["deliveryState"] == "partner_assignment_open"),
        "noPartnerFound": sum(1 for p in payloads if p.get("noPartnerFound")),
        "delivered": len(delivered_payloads),
        "deliveredWindow": delivered_window,
        "codCollection": cod_collection,
        "onlineOrders": online_orders,
        "totalValue": total_value,
        "withinValue": within_value,
        "outsideValue": outside_value,
        "totalWeight": total_weight,
        "withinWeight": within_weight,
        "outsideWeight": outside_weight,
        "estimatedDistance": est_distance,
        "withinDistance": within_distance,
        "outsideDistance": outside_distance,
        "deliveryProblem": sum(1 for p in payloads if p.get("deliveryProblem")),
    }

    partners = await _available_partners_with_load(center, max(radius, 50))

    return {
        "success": True,
        "data": {
            "farm": farm,
            "radius": radius,
            "summary": summary,
            "withinRadius": within,
            "outsideRadius": outside,
            "unlocated": unlocated,
            "delivered": delivered_payloads,
            "longDistanceOrders": long_distance_payloads,
            "partners": partners,
        },
    }


def _notify_delivery_map(farmer_id: str, event_type: str, **payload) -> None:
    """Broadcast a realtime event to the farmer's Order Map SSE stream.

    Fire-and-forget: a failed publish must never break the mutation that
    triggered it. The client keeps a polling fallback for multi-process runs.
    """
    try:
        asyncio.create_task(
            delivery_map_event_broker.publish(farmer_id, {"type": event_type, **payload})
        )
    except Exception as e:  # pragma: no cover - defensive
        logger.warning("Delivery map event publish failed: %s", e)


@router.get("/me/delivery-map/events")
async def delivery_map_events(current_user: dict = Depends(get_current_user)):
    """Server-Sent-Events stream for the farmer's Order Map.

    Emits ``order.accepted``, ``order.assigned`` and ``order.delivered`` events
    so the map refreshes in real time when an order is claimed, assigned,
    switched, cancelled or completed — without a full page reload. The client
    auto-reconnects and falls back to polling if the stream drops.
    """
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])

    async def event_stream():
        queue = delivery_map_event_broker.subscribe(farmer_id)
        try:
            yield ": connected\n\n"
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=25)
                    yield f"data: {message}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            delivery_map_event_broker.unsubscribe(farmer_id, queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/me/delivery-map/partners")
async def get_my_delivery_partners(
    radius: int = Query(50, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
):
    """Available delivery partners near the farm with current workload."""
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    farm = await _get_farm_origin(farmer_id)
    partners = await _available_partners_with_load({"lat": farm.get("lat"), "lng": farm.get("lng")}, radius)
    return {"success": True, "data": {"partners": partners, "farm": farm}}


@router.put("/me/delivery-map/accept-within")
async def accept_within_for_self_delivery(
    body: DeliveryMapRadiusRequest,
    current_user: dict = Depends(get_current_user),
):
    """Accept orders inside the radius for farmer self-delivery, nearest first.

    Claims respect the farmer's delivery capacity (max orders, total weight and
    estimated route time). Candidates are filled nearest-first until a limit is
    reached; orders that no longer fit stay unassigned and are reported back so
    the UI can offer to open them on the delivery marketplace.
    Each order is claimed with an atomic compare-and-set so concurrent actions
    can never double-claim the same order.
    """
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    radius = max(1, min(body.radius, 200))
    farm = await _get_farm_origin(farmer_id)
    center = {"lat": farm.get("lat"), "lng": farm.get("lng")}
    if center.get("lat") is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Farm location is not set. Please add your farm address in Settings first.",
        )

    cap = await _get_delivery_capacity(farmer_id)
    max_orders = int(body.maxOrders) if body.maxOrders else int(cap["maxOrders"])
    max_weight = float(body.maxWeightKg) if body.maxWeightKg else float(cap["maxWeightKg"])
    max_minutes = int(body.maxRouteMinutes) if body.maxRouteMinutes else int(cap["maxRouteMinutes"])

    within_ids = set()
    within = await order_repository.get_active_by_farmer_within_radius(
        farmer_id, center["lng"], center["lat"], radius, _ACTIVE_DELIVERY_STATUSES
    )
    within_ids = {str(o["_id"]) for o in (within or [])}

    orders = await order_repository.find_many(
        {"farmerId": ObjectId(farmer_id), "orderStatus": {"$in": _ACTIVE_DELIVERY_STATUSES}, "deletedAt": None}
    )

    # Collect claimable candidates first so they can be filled nearest-first
    # under the capacity limits instead of claiming in arbitrary doc order.
    candidates: list[tuple[float, str, dict]] = []
    already_self = 0
    skipped_partner = 0
    skipped_other = 0
    for order in orders or []:
        oid = str(order["_id"])
        if order.get("deliveryType") != DeliveryType.DELIVERY.value:
            continue
        # Order Map is the Farmer Fulfillment delivery-decision workspace. Only
        # packed farmer orders enter the route decision. Dispatch is created
        # only for the delivery-partner branch.
        if str(order.get("fulfillmentMethod") or "").lower() != "farmer":
            skipped_other += 1
            continue
        if str(order.get("fulfillmentStage") or "").lower() != "packed":
            skipped_other += 1
            continue
        if order.get("deliveryPartnerId"):
            skipped_partner += 1
            continue
        if order.get("selfDelivery"):
            already_self += 1
            continue
        addr = order.get("deliveryAddress", {}) or {}
        lat, lng = await _stop_coords(addr, oid)
        if lat is None:
            skipped_other += 1
            continue
        dist = _haversine_km(center["lat"], center["lng"], lat, lng)
        if oid not in within_ids and dist > radius:
            skipped_other += 1
            continue
        candidates.append((dist, oid, order))
    candidates.sort(key=lambda t: t[0])

    claimed = 0
    claimed_weight = 0.0
    est_minutes = 0.0
    over_capacity = 0
    claimed_ids = []
    for dist, oid, order in candidates:
        weight = job_weight_kg(order)
        leg_minutes = dist / 25.0 * 60.0 + 10.0
        next_weight = claimed_weight + weight
        next_minutes = est_minutes + leg_minutes
        if claimed + 1 > max_orders or next_weight > max_weight + 1e-9 or next_minutes > max_minutes:
            over_capacity += 1
            continue
        if await order_repository.claim_for_self_delivery(oid, farmer_id, _ACTIVE_DELIVERY_STATUSES):
            claimed += 1
            claimed_weight += weight
            est_minutes += leg_minutes
            claimed_ids.append(oid)
            dispatch_at = datetime.utcnow()
            await order_repository.update(
                {"_id": ObjectId(oid)},
                {"$set": {
                    "orderStatus": "ready_for_delivery",
                    "deliveryResponsibility": "farmer",
                    "fulfillmentStage": "dispatched",
                    "dispatchedAt": dispatch_at,
                    "dispatchReadyChecklistComplete": True,
                    "deliveryDispatchStatus": "dispatched",
                    "deliveryDispatchAt": dispatch_at,
                    "deliveryPartnerRoute": "self_delivery",
                    "deliveryRouteSequence": ["packed", "self_delivery", "dispatch", "farmer", "customer"],
                    "partnerAssignmentOpen": False,
                    "updatedAt": dispatch_at,
                }}
            )
            await delivery_assignment_repository.cancel_by_order_id(
                oid, "Farmer accepted order for self-delivery"
            )
            await delivery_job_repository.cancel_by_order(oid, "Farmer accepted order for self-delivery")
            await order_repository.update_order_field(oid, "partnerAssignmentOpen", False)
            try:
                await NotificationService.send_custom_notification(
                    str(order.get("customerId")),
                    f"Your order {order.get('orderNumber', '')} has been dispatched for farmer self-delivery.",
                )
            except Exception:
                pass

    _notify_delivery_map(
        farmer_id,
        "orders.accepted",
        radius=radius,
        count=claimed,
        orderIds=claimed_ids,
        overCapacity=over_capacity,
    )

    message = f"{claimed} of {len(candidates)} nearby orders accepted for self-delivery within {radius} km"
    if over_capacity:
        message += f" · {over_capacity} left out by your capacity limits"
    return {
        "success": True,
        "data": {
            "radius": radius,
            "considered": len(candidates),
            "claimed": claimed,
            "alreadySelf": already_self,
            "skipped": skipped_partner + skipped_other,
            "skippedPartner": skipped_partner,
            "acceptedWeightKg": round(claimed_weight, 2),
            "estimatedMinutes": round(est_minutes),
            "capacity": {
                "maxOrders": max_orders,
                "maxWeightKg": max_weight,
                "maxRouteMinutes": max_minutes,
            },
            "overCapacity": over_capacity,
        },
        "message": message,
    }


def _manual_partner_plan(targets, available: list, partner_ids: dict) -> list:
    """Assign each target order to the least-loaded partner (or an explicit pick)."""
    load = {p["id"]: p["activeLoad"] for p in available}
    plan = []
    for order, dist in sorted(targets, key=lambda t: t[1]):
        oid = str(order["_id"])
        pid = (partner_ids or {}).get(oid)
        if pid and any(p["id"] == pid for p in available):
            partner = next(p for p in available if p["id"] == pid)
            reason = "Manual partner selection"
        else:
            partner = min(
                available,
                key=lambda p: (load[p["id"]], p["distanceKm"] if p.get("distanceKm") is not None else 1e9),
            )
            reason = "Least-loaded available partner"
        load[partner["id"]] += 1
        plan.append((order, partner, reason))
    return plan


def _ai_partner_plan(targets, available: list) -> list:
    """Score-based AI assignment for the orders outside the farmer's radius.

    Each order (nearest first) is handed to the available partner with the best
    score, considering:

    - delivery partner rating
    - current workload (number of already-active orders)
    - distance from the partner to the farm
    - vehicle capacity vs. the order weight already committed (running load)
    - delivery time slot balance (avoid piling the whole batch into one slot)

    This is a deterministic heuristic in the same spirit as the app's other
    on-device 'AI' models (route optimisation, demand clustering).
    """
    max_rating = max((p["rating"] for p in available), default=1) or 1
    max_load = max((p["activeLoad"] for p in available), default=1) or 1
    running_weight = {p["id"]: 0.0 for p in available}
    running_slots: dict = {p["id"]: Counter() for p in available}
    plan = []
    for order, dist in sorted(targets, key=lambda t: t[1]):
        qty = sum(int(i.get("quantity", 0) or 0) for i in (order.get("items") or []))
        slot = str(order.get("deliveryTimeSlot") or order.get("deliveryDay") or "").strip() or "Morning"
        best, best_score = None, -1e9
        for p in available:
            pdist = p.get("distanceKm") if p.get("distanceKm") is not None else 50.0
            capacity = float(p.get("capacity") or 0) or None
            remaining = capacity - running_weight[p["id"]] if capacity else None
            capacity_ok = remaining is None or remaining >= qty - 1e-9
            slot_load = running_slots[p["id"]].get(slot, 0)
            slot_fit = 1.0 - min(slot_load / max(p["activeLoad"] + 1, 1), 0.5)
            score = (
                0.30 * (p["rating"] / max_rating)
                + 0.25 * (1 - (p["activeLoad"] / max_load))
                + 0.25 * (1 - min(pdist / 50.0, 1.0))
                + 0.20 * slot_fit
            )
            if not capacity_ok:
                score -= 0.75
            if score > best_score:
                best_score = score
                best = p
        if best:
            running_weight[best["id"]] += qty
            running_slots[best["id"]][slot] += 1
            plan.append((order, best, f"AI match (score {round(best_score, 2)})"))
    return plan


@router.get("/me/orders/{order_id}/fulfillment-check")
async def farmer_fulfillment_check(order_id: str, current_user: dict = Depends(get_current_user)):
    """Final packing checkpoint for Farmer Fulfillment before the Order Map."""
    _ensure_farmer(current_user)
    order = await order_repository.get_by_id(order_id)
    if not order or str(order.get("farmerId")) != str(current_user["_id"]):
        raise HTTPException(status_code=404, detail="Farmer order not found")
    if str(order.get("fulfillmentMethod") or "") != "farmer":
        raise HTTPException(status_code=400, detail="This order is not Farmer Fulfillment")

    items = order.get("items") or []
    checklist = order.get("packingChecklist") or []
    by_key = {(str(x.get("productId")), str(x.get("variantId") or "")): x for x in checklist}
    missing = []
    for item in items:
        key = (str(item.get("productId")), str(item.get("variantId") or ""))
        x = by_key.get(key)
        final_qty = float((x or {}).get("finalQuantity", (x or {}).get("quantityRequired", item.get("quantity") or 0)) or 0)
        packed = float((x or {}).get("packedQuantity") or 0)
        if not x or packed + 1e-9 < final_qty or x.get("verified") is not True:
            missing.append({
                "productId": key[0],
                "variantId": key[1] or None,
                "productName": item.get("productName") or "Product",
                "required": float(item.get("quantity") or 0),
                "finalQuantity": final_qty,
                "packed": packed,
            })

    cancelled = order.get("shortageCancelledItems") or []
    shortage_detected = bool(order.get("shortageDetected"))
    shortage_resolved = bool(order.get("shortageResolved")) if shortage_detected else True
    ready = (
        bool(items)
        and not missing
        and bool(order.get("packingComplete"))
        and str(order.get("fulfillmentStage")) == "packed"
        and (not shortage_detected or shortage_resolved)
    )
    return {
        "success": True,
        "data": {
            "orderId": order_id,
            "orderNumber": order.get("orderNumber"),
            "readyForDispatch": ready,
            "packingComplete": not missing and bool(order.get("packingComplete")),
            "itemCount": len(items),
            "packedItemCount": len(items) - len(missing),
            "missingItems": missing,
            "shortageDetected": shortage_detected,
            "shortageResolved": shortage_resolved,
            "cancelledShortageItems": cancelled,
            "finalPayableAmount": float(order.get("finalPayableAmount", order.get("totalAmount", 0)) or 0),
            "paymentMethod": order.get("paymentMethod"),
            "paymentHandling": order.get("shortagePaymentHandling"),
            "nextAction": "Open Farmer Order Map" if ready else "Finalize packing and resolve any shortage before the Order Map",
        },
    }

@router.post("/me/delivery-map/self-delivery-plan")
async def create_self_delivery_plan(
    body: SelfDeliveryPlanRequest,
    current_user: dict = Depends(get_current_user),
):
    """Finalize the Farmer Order Map delivery decision.

    The farmer first chooses either a route-based or radius-based self-delivery
    method and selects the packed orders they will personally deliver. Every
    remaining packed Farmer Fulfillment order is automatically classified by
    distance and moved into the delivery-partner routing flow. Nearby orders
    Dispatch -> local hub -> partner; long-distance orders Dispatch -> warehouse
    -> local hub -> partner.
    """
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    farm = await _get_farm_origin(farmer_id)
    if farm.get("lat") is None or farm.get("lng") is None:
        raise HTTPException(status_code=400, detail="Farm location is not set")

    # Keep this eligibility query aligned with GET /me/delivery-map.
    # Packed Farmer Fulfillment orders can remain in a processing/packing
    # status while they are waiting for the delivery decision. The old query
    # required _ACTIVE_DELIVERY_STATUSES and deliveryResponsibility="farmer",
    # which caused the map to show orders that this endpoint then silently
    # ignored, producing "0 self / 0 partner" after Confirm Selection.
    orders = await order_repository.find_many({
        "farmerId": ObjectId(farmer_id),
        "deletedAt": None,
    }) or []
    eligible_orders = []
    for order in orders:
        fulfillment_method = str(
            order.get("fulfillmentMethod") or order.get("fulfillment_route") or ""
        ).lower()
        order_status = str(
            order.get("orderStatus") or order.get("status") or ""
        ).lower()
        fulfillment_stage = str(order.get("fulfillmentStage") or "").lower()

        is_packed = is_packed_farmer_order(order)
        delivery_type = str(order.get("deliveryType") or DeliveryType.DELIVERY.value).lower()
        delivery_decision = str(order.get("deliveryDecision") or "").lower()
        if (
            fulfillment_method in ("farmer", "farm_direct")
            and delivery_type == DeliveryType.DELIVERY.value.lower()
            and order_status not in _FINISHED_DELIVERY_STATUSES
            and not bool(order.get("packingCancelled"))
            and is_packed
            and not bool(order.get("deliveryPartnerId"))
            and not bool(order.get("partnerRequested"))
            and not bool(order.get("selfDelivery"))
            and delivery_decision not in ("self_delivery", "nearby", "long_distance")
        ):
            eligible_orders.append(order)

    orders = eligible_orders

    selected_ids = {str(x).strip() for x in body.orderIds if str(x).strip()}

    # When the selected radius/route contains no orders, an empty explicit
    # self-delivery selection is valid: all eligible packed delivery orders
    # remain in the automatic distance-routing queue below. A route destination
    # is required only when the farmer selected one or more orders to deliver
    # personally along that route.
    if body.method == "route" and selected_ids and not body.destination:
        raise HTTPException(
            status_code=400,
            detail="A route destination is required when selecting orders for Farmer Self Delivery.",
        )
    eligible_ids = {str(order["_id"]) for order in orders}
    stale_ids = sorted(selected_ids - eligible_ids)
    if stale_ids:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Some selected orders are no longer eligible for delivery planning. Refresh the Order Map and select again.",
                "orderIds": stale_ids,
            },
        )

    # Load customer profile addresses as a fallback for older checkout records
    # that do not contain delivery coordinates.
    customer_ids = {str(o.get("customerId")) for o in orders if o.get("customerId")}
    customer_profiles = {}
    if customer_ids:
        try:
            for customer in (await user_repository.get_by_ids(list(customer_ids))) or []:
                customer_profiles[str(customer["_id"])] = customer
        except Exception:
            logger.warning("Could not load customer addresses for automatic routing", exc_info=True)
    selected = []
    remaining = []
    invalid_selected = []
    for order in orders:
        oid = str(order["_id"])
        if order.get("selfDelivery") or order.get("deliveryPartnerId"):
            continue
        if oid in selected_ids:
            addr = order.get("deliveryAddress") or {}
            lat, lng = await _stop_coords(addr, oid)
            if lat is None or lng is None:
                customer = customer_profiles.get(str(order.get("customerId"))) or {}
                for candidate in (
                    customer.get("deliveryAddress"),
                    customer.get("shippingAddress"),
                    customer.get("address"),
                    customer.get("location"),
                ):
                    if isinstance(candidate, dict):
                        lat, lng = await _stop_coords(candidate, oid)
                    if lat is not None and lng is not None:
                        break
            if lat is None or lng is None:
                invalid_selected.append({
                    "orderId": oid,
                    "reason": "Customer location unavailable. Add or correct the delivery address before selecting this order for self-delivery.",
                })
                continue
            distance_km = _haversine_km(farm["lat"], farm["lng"], lat, lng)
            if body.method == "radius" and distance_km > body.radius:
                invalid_selected.append({"orderId": oid, "reason": f"Order is {round(distance_km, 2)} km from the farm and outside the selected {body.radius} km radius"})
                continue
            selected.append(order)
        else:
            remaining.append(order)

    if invalid_selected:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "One or more selected orders do not match the selected self-delivery radius.",
                "invalidOrders": invalid_selected,
            },
        )

    # Process every explicitly selected order as Farmer Self Delivery. The
    # remaining set is independent of the active radius/route filter.
    selected_results = []
    skipped_partner = []
    for order in selected:
        oid = str(order["_id"])
        active = await delivery_assignment_repository.get_by_order_id(oid)
        if active and active.get("status") in ("accepted", "picked_up", "in_transit"):
            skipped_partner.append({
                "orderId": oid,
                "reason": "A delivery partner has already accepted or collected this order.",
            })
            continue
        try:
            await calculate_order_delivery_priority(order, persist=True)
        except Exception:
            logger.warning("Could not refresh priority for self-delivery order %s", oid, exc_info=True)
        ok = await order_repository.reclaim_for_self_delivery(
            oid, farmer_id, _ACTIVE_DELIVERY_STATUSES
        )
        if not ok:
            skipped_partner.append({
                "orderId": oid,
                "reason": "Order could not be claimed for self-delivery; refresh and review its current status.",
            })
            continue
        await delivery_assignment_repository.cancel_by_order_id(
            oid, "Farmer selected this order for self delivery"
        )
        await delivery_job_repository.cancel_by_order(oid, "Farmer selected this order for self delivery")
        dispatch_at = datetime.utcnow()
        await order_repository.update(
            {"_id": ObjectId(oid)},
            {
                "orderStatus": "ready_for_delivery",
                "deliveryResponsibility": "farmer",
                "fulfillmentStage": "packed",
                "deliveryDispatchStatus": "pending_route_start",
                "deliveryPartnerRoute": "self_delivery",
                "deliveryDecision": "self_delivery",
                "deliveryDecisionStatus": "confirmed_self",
                "deliveryDecisionCompletedAt": dispatch_at,
                "deliveryRouteSequence": ["packed", "self_delivery_confirmed", "delivery_calendar", "smart_route", "route", "dispatch", "farmer", "customer"],
                "partnerAssignmentOpen": False,
                "selfDelivery": True,
                "deliveryVerificationPlanned": True,
                "updatedAt": dispatch_at,
            },
        )
        selected_results.append(oid)
        try:
            await NotificationService.send_custom_notification(
                str(order.get("customerId")),
                f"Your order {order.get('orderNumber', '')} will be delivered directly by the farmer.",
            )
        except Exception:
            pass
        _notify_delivery_map(
            farmer_id, "order.updated", orderId=oid, mode="self",
            orderNumber=order.get("orderNumber", ""),
        )

    # Every eligible packed delivery order not explicitly selected above is
    # automatically classified, irrespective of whether the UI filter showed
    # it inside/outside a radius or along/off the selected route.
    partner_results = []
    pending_resource_results = []
    nearby_count = 0
    long_distance_count = 0

    # Recalculate perishable priority before dispatch, then process urgent and
    # high-priority deadlines before normal orders. This is a fresh execution
    # check, separate from the priority badge shown on the map.
    for order in remaining:
        try:
            await calculate_order_delivery_priority(order, persist=True)
        except Exception:
            logger.warning("Could not refresh priority for automatic order %s", order.get("_id"), exc_info=True)
    remaining.sort(
        key=lambda item: (
            -int(item.get("priority") or 1),
            (item.get("deliveryDeadline").replace(tzinfo=None)
             if isinstance(item.get("deliveryDeadline"), datetime) else datetime.max),
        )
    )

    for order in remaining:
        oid = str(order["_id"])

        # The map and initial plan may have been loaded before a concurrent
        # packing/status update, and legacy records may contain string flags.
        # Re-read the authoritative order immediately before making a route
        # decision so we never route a stale snapshot.
        current_order = await order_repository.get_by_id(oid)
        if not current_order:
            skipped_partner.append({
                "orderId": oid,
                "orderNumber": order.get("orderNumber"),
                "reason": "Order no longer exists. Refresh the Order Map.",
            })
            continue

        current_method = str(
            current_order.get("fulfillmentMethod")
            or current_order.get("fulfillment_route")
            or ""
        ).strip().lower()
        current_status = str(
            current_order.get("orderStatus") or current_order.get("status") or ""
        ).strip().lower()
        current_decision = str(current_order.get("deliveryDecision") or "").strip().lower()
        is_terminal = current_status in _FINISHED_DELIVERY_STATUSES
        already_claimed = (
            bool(current_order.get("deliveryPartnerId"))
            or bool(current_order.get("partnerRequested"))
            or bool(current_order.get("selfDelivery"))
            or current_decision in ("self_delivery", "nearby", "long_distance")
        )

        if (
            current_method not in ("farmer", "farm_direct")
            or str(current_order.get("deliveryType") or DeliveryType.DELIVERY.value).lower()
                != DeliveryType.DELIVERY.value.lower()
            or is_terminal
            or bool(current_order.get("packingCancelled"))
            or already_claimed
        ):
            skipped_partner.append({
                "orderId": oid,
                "orderNumber": current_order.get("orderNumber"),
                "reason": "Order state changed after the map loaded; it is no longer eligible for automatic delivery routing. Refresh the Order Map.",
                "fulfillmentStage": current_order.get("fulfillmentStage"),
                "packingComplete": current_order.get("packingComplete"),
                "orderStatus": current_status,
                "deliveryDecision": current_decision or None,
            })
            continue

        if not is_packed_farmer_order(current_order):
            skipped_partner.append({
                "orderId": oid,
                "orderNumber": current_order.get("orderNumber"),
                "reason": "Packing is incomplete. Finish Packing & Checking and mark the order Packing Complete before delivery routing.",
                "fulfillmentStage": current_order.get("fulfillmentStage") or "missing",
                "packingComplete": current_order.get("packingComplete", False),
                "orderStatus": current_status,
            })
            continue

        # Use the reloaded source of truth for distance, route, and delivery
        # persistence, instead of the stale map snapshot.
        order = current_order
        addr = order.get("deliveryAddress") or {}
        lat, lng = await _stop_coords(addr, oid)

        # Older orders may have the real address only on the customer profile.
        if lat is None or lng is None:
            customer = customer_profiles.get(str(order.get("customerId"))) or {}
            for candidate in (
                customer.get("deliveryAddress"),
                customer.get("shippingAddress"),
                customer.get("address"),
                customer.get("location"),
            ):
                if isinstance(candidate, dict):
                    lat, lng = await _stop_coords(candidate, oid)
                if lat is not None and lng is not None:
                    break

        stored_distance = order.get("deliveryDistanceFromFarmKm")
        try:
            fallback_distance = float(stored_distance) if stored_distance is not None else None
        except (TypeError, ValueError):
            fallback_distance = None

        if lat is not None and lng is not None:
            distance_km = _haversine_km(farm["lat"], farm["lng"], lat, lng)
            partner_route = "nearby" if distance_km <= body.radius else "long_distance"
        elif fallback_distance is not None:
            distance_km = fallback_distance
            partner_route = "nearby" if distance_km <= body.radius else "long_distance"
        else:
            # A distance decision cannot be made honestly without coordinates
            # or a trusted stored distance. Leave the order unassigned and tell
            # the farmer what must be corrected instead of fabricating a
            # long-distance route.
            skipped_partner.append({
                "orderId": oid,
                "reason": "Customer location unavailable. Add or correct the delivery address and retry.",
                "needsLocation": True,
            })
            continue

        try:
            # Supply the resolved farm and customer coordinates to the routing
            # service. Older checkout orders may have address text but no
            # coordinates on the order document; without this normalized copy,
            # warehouse allocation and the farm collection pickup location would
            # be created without reliable endpoints.
            routing_order = dict(order)
            routing_order["farmLocation"] = routing_order.get("farmLocation") or {
                "lat": farm["lat"],
                "lng": farm["lng"],
                "address": farm.get("address") or farm.get("farmAddress") or "",
                "name": farm.get("name") or "Farm",
            }
            routing_order["deliveryAddress"] = {
                **(addr if isinstance(addr, dict) else {}),
                "lat": lat,
                "lng": lng,
                "location": {"lat": lat, "lng": lng},
            }
            route_result = await apply_partner_route(routing_order, partner_route, NEARBY_DELIVERY_THRESHOLD_KM)
            refreshed = await order_repository.get_by_id(oid) or order

            # Nearby orders can go to the local hub and then the delivery
            # partner. Long-distance orders first go to the warehouse, then
            # local hub, then delivery partner. The partner job is opened only
            # when the physical handoff is ready.
            job = None
            resource_pending = bool((route_result or {}).get("resourcePending"))
            if partner_route == "nearby":
                if not resource_pending:
                    job = await _open_job_for_order(refreshed, farm, farmer_id)
                nearby_count += 1
            else:
                long_distance_count += 1

            if resource_pending:
                pending_resource_results.append({
                    "orderId": oid,
                    "route": partner_route,
                    "reason": "The distance decision was saved, but a required warehouse or local hub is not available yet.",
                })

            partner_results.append({
                "orderId": oid,
                "distanceKm": round(distance_km, 2) if distance_km is not None else None,
                "route": partner_route,
                "deliveryJob": job,
                "deliveryDecisionStatus": (
                    "hub_handoff_pending" if resource_pending and partner_route == "nearby"
                    else "warehouse_transfer_pending" if resource_pending and partner_route == "long_distance"
                    else "partner_pending" if partner_route == "nearby"
                    else "warehouse_transfer_pending"
                ),
                **(route_result or {}),
            })
            _notify_delivery_map(
                farmer_id,
                "order.updated",
                orderId=oid,
                mode="delivery_partner",
                route=partner_route,
                orderNumber=order.get("orderNumber", ""),
            )
        except Exception as exc:
            logger.exception("Failed to route remaining order %s through delivery partner flow", oid)
            # apply_partner_route persists the distance decision before building
            # multi-warehouse transfer legs. If downstream setup fails after
            # that commit, do not hide the order as a generic skipped result:
            # preserve an explicit pending handoff and surface it in the UI.
            if any(str(item.get("orderId")) == oid for item in partner_results):
                # The route result was already recorded; only a later event
                # notification failed, so do not duplicate the result.
                continue
            try:
                persisted_order = await order_repository.get_by_id(oid) or order
            except Exception:
                persisted_order = order
            persisted_decision = str(persisted_order.get("deliveryDecision") or "").lower()
            if persisted_decision == partner_route:
                reason = "Route decision saved, but logistics setup needs attention: " + str(exc)[:500]
                pending_status = (
                    "hub_handoff_pending" if partner_route == "nearby"
                    else "warehouse_transfer_pending"
                )
                transfer_status = (
                    "hub_handoff_pending" if partner_route == "nearby"
                    else "warehouse_consolidation_pending"
                )
                try:
                    await MongoDB.get_collection("orders").update_one(
                        {"_id": persisted_order["_id"]},
                        {"$set": {
                            "deliveryDecisionStatus": pending_status,
                            "transferStatus": transfer_status,
                            "partnerAssignmentOpen": False,
                            "partnerRouteSetupError": str(exc)[:1000],
                            "updatedAt": datetime.utcnow(),
                        }},
                    )
                except Exception:
                    logger.exception("Could not persist pending logistics state for order %s", oid)
                pending_resource_results.append({
                    "orderId": oid,
                    "route": partner_route,
                    "reason": reason,
                })
                if partner_route == "nearby":
                    nearby_count += 1
                else:
                    long_distance_count += 1
                partner_results.append({
                    "orderId": oid,
                    "distanceKm": round(distance_km, 2) if distance_km is not None else None,
                    "route": partner_route,
                    "deliveryJob": None,
                    "deliveryDecisionStatus": pending_status,
                    "resourcePending": True,
                    "setupError": str(exc)[:500],
                })
            else:
                skipped_partner.append({"orderId": oid, "reason": str(exc)})

    partner_count = len(partner_results)
    automatic_order_ids = [str(item["orderId"]) for item in partner_results]
    automatic_nearby_ids = [
        str(item["orderId"]) for item in partner_results if item.get("route") == "nearby"
    ]
    automatic_long_distance_ids = [
        str(item["orderId"]) for item in partner_results if item.get("route") == "long_distance"
    ]
    _notify_delivery_map(
        farmer_id,
        "delivery.plan.finalized",
        method=body.method,
        selfDeliveryCount=len(selected_results),
        partnerCount=partner_count,
        nearbyCount=nearby_count,
        longDistanceCount=long_distance_count,
    )
    return {
        "success": True,
        "data": {
            # The Order Map checks this marker to detect a stale backend process.
            "routingValidationVersion": "farmer-packing-v2",
            "method": body.method,
            "selfDeliveryOrderIds": selected_results,
            "selfDeliveryCount": len(selected_results),
            "partnerCount": partner_count,
            "nearbyCount": nearby_count,
            "longDistanceCount": long_distance_count,
            "automaticOrderIds": automatic_order_ids,
            "automaticNearbyOrderIds": automatic_nearby_ids,
            "automaticLongDistanceOrderIds": automatic_long_distance_ids,
            "partnerResults": partner_results,
            "pendingResources": pending_resource_results,
            "pendingResourceOrderIds": [item["orderId"] for item in pending_resource_results],
            "skipped": skipped_partner,
            "remainingOrderIds": [str(o["_id"]) for o in remaining],
            "radius": body.radius,
            "destination": body.destination,
        },
        "message": (
            f"Delivery plan finalized: {len(selected_results)} self-delivery · "
            f"{nearby_count} nearby partner route · {long_distance_count} long-distance warehouse route"
        ),
    }


@router.post("/me/delivery-map/partner-route")
async def choose_delivery_partner_route(
    body: PartnerRouteRequest,
    current_user: dict = Depends(get_current_user),
):
    """Choose how delivery-partner orders physically move after Farmer Fulfillment.

    nearby: farm -> local hub -> delivery partner -> customer
    long_distance: farm -> warehouse -> local hub -> delivery partner -> customer
    """
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    farm = await _get_farm_origin(farmer_id)
    if farm.get("lat") is None:
        raise HTTPException(status_code=400, detail="Farm location is not set")

    orders = await order_repository.find_many({
        "farmerId": ObjectId(farmer_id),
        "orderStatus": {"$in": _ACTIVE_DELIVERY_STATUSES},
        "fulfillmentMethod": "farmer",
        "fulfillmentStage": "packed",
        "deliveryType": {"$ne": DeliveryType.PICKUP.value},
        "deletedAt": None,
    }) or []

    # Explicit selection is mandatory. Radius/route is only a filter and
    # must never cause an implicit delivery assignment.
    selected = {str(x) for x in (body.orderIds or []) if str(x)}
    if not selected:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select at least one packed order before choosing a delivery-partner route.",
        )
    targets = []
    for order in orders:
        oid = str(order["_id"])
        if oid not in selected:
            continue
        if order.get("selfDelivery") or order.get("deliveryPartnerId"):
            continue
        addr = order.get("deliveryAddress") or {}
        lat, lng = await _stop_coords(addr, oid)
        if lat is None:
            continue
        dist = _haversine_km(farm["lat"], farm["lng"], lat, lng)
        is_nearby = dist <= NEARBY_DELIVERY_THRESHOLD_KM
        if (body.route == "nearby" and not is_nearby) or (body.route == "long_distance" and is_nearby):
            continue
        targets.append((order, dist))

    if not targets:
        return {"success": True, "data": {"route": body.route, "processed": 0, "results": []}}

    results = []
    for order, dist in targets:
        route = await apply_partner_route(order, body.route, NEARBY_DELIVERY_THRESHOLD_KM)
        # The delivery partner receives the order only after the physical
        # route has been selected. Nearby and long-distance both use the
        # delivery marketplace; the difference is the upstream handoff path.
        refreshed = await order_repository.get_by_id(str(order["_id"])) or order
        # Nearby orders can immediately enter the partner marketplace because
        # the hub is their pickup point. Long-distance farmer-fulfilled orders
        # must first reach the warehouse and then the local hub; the partner
        # job is opened only after warehouse dispatch.
        job = None
        if body.route == "nearby":
            job = await _open_job_for_order(refreshed, farm, farmer_id)
        results.append({
            "orderId": str(order["_id"]),
            "distanceKm": round(dist, 2),
            "deliveryJob": job,
            **route,
        })

    return {
        "success": True,
        "data": {"route": body.route, "processed": len(results), "results": results},
        "message": (
            f"{len(results)} nearby orders routed through local hubs"
            if body.route == "nearby"
            else f"{len(results)} long-distance orders routed through warehouse and local hubs"
        ),
    }


@router.post("/me/delivery-map/assign-outside")
async def assign_outside_to_partners(
    body: AssignOutsideRequest,
    current_user: dict = Depends(get_current_user),
):
    """Assign every order outside the radius to delivery partners.

    - ``mode=marketplace`` (default): posts every outside order as an open
      marketplace job. ALL eligible delivery partners see it in their app and
      the first one to accept wins (atomic compare-and-set, so two or more
      partners can never both accept the same order). Once accepted, the order
      moves to ``in_transit`` and the job disappears from other partners.
    - ``mode=manual``: nearest / least-loaded partner (or explicit ``partnerIds``).
    - ``mode=ai``: heuristic score combining rating, load and proximity.
    Each direct-assigned order is handed off with an atomic compare-and-set.
    """
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    radius = max(1, min(body.radius, 200))
    farm = await _get_farm_origin(farmer_id)
    center = {"lat": farm.get("lat"), "lng": farm.get("lng")}
    if center.get("lat") is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Farm location is not set. Please add your farm address in Settings first.",
        )

    within_ids = set()
    within = await order_repository.get_active_by_farmer_within_radius(
        farmer_id, center["lng"], center["lat"], radius, _ACTIVE_DELIVERY_STATUSES
    )
    within_ids = {str(o["_id"]) for o in (within or [])}

    # Order Map only handles the post-dispatch Farmer Fulfillment branch.
    # Warehouse Fulfillment stays entirely inside warehouse operations.
    orders = await order_repository.find_many(
        {
            "farmerId": ObjectId(farmer_id),
            "orderStatus": {"$in": _ACTIVE_DELIVERY_STATUSES},
            "fulfillmentMethod": "farmer",
            "fulfillmentStage": "packed",
            "deletedAt": None,
        }
    )

    targets = []
    for order in orders or []:
        if order.get("deliveryType") == DeliveryType.PICKUP.value:
            continue
        if order.get("selfDelivery") or order.get("deliveryPartnerId"):
            continue
        oid = str(order["_id"])
        addr = order.get("deliveryAddress", {}) or {}
        lat, lng = await _stop_coords(addr, oid)
        if lat is None:
            continue
        dist = _haversine_km(center["lat"], center["lng"], lat, lng)
        if oid not in within_ids and dist > radius:
            targets.append((order, dist))

    if not targets:
        return {"success": True, "data": {"assigned": 0, "targets": 0, "results": [], "mode": body.mode, "radius": radius}}

    # Marketplace mode: broadcast every outside order to ALL eligible delivery
    # partners. Each order becomes an open job; the first partner to accept it
    # (claim_job is an atomic compare-and-set) locks the order for everyone
    # else and the order advances to in_transit.
    if body.mode == "marketplace":
        opened = 0
        skipped = 0
        results = []
        for order, _dist in targets:
            oid = str(order["_id"])
            existing = await delivery_job_repository.get_by_order_id(oid)
            if existing and existing.get("status") == JOB_OPEN:
                results.append({
                    "orderId": oid,
                    "jobId": str(existing["_id"]),
                    "status": "already_open",
                    "job": serialize_job_for_farmer(existing),
                })
                continue
            res = await _open_job_for_order(order, farm, farmer_id)
            if res["status"] == "open":
                opened += 1
            else:
                skipped += 1
            results.append(res)
        _notify_delivery_map(farmer_id, "jobs.opened", count=opened)
        return {
            "success": True,
            "data": {
                "opened": opened,
                "skipped": skipped,
                "targets": len(targets),
                "results": results,
                "mode": "marketplace",
                "radius": radius,
            },
            "message": f"Posted {opened} orders for all delivery partners to accept",
        }

    available = await _available_partners_with_load(center, max(radius, 50))
    eligible = [p for p in available if p["isAvailable"] and p["isVerified"]]
    if not eligible:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No available verified delivery partners nearby. Please try a larger radius or contact support.",
        )

    if body.mode == "ai":
        plan = _ai_partner_plan(targets, eligible)
    else:
        plan = _manual_partner_plan(targets, eligible, body.partnerIds or {})

    assigned = 0
    results = []
    for order, partner, reason in plan:
        oid = str(order["_id"])
        if not await order_repository.assign_partner_safe(oid, farmer_id, partner["id"], _ACTIVE_DELIVERY_STATUSES):
            results.append({"orderId": oid, "status": "skipped", "reason": "Already assigned or no longer eligible"})
            continue
        try:
            await order_repository.update_order_field(oid, "deliveryPartnerName", partner["name"])
        except Exception:
            pass
        try:
            existing = await delivery_assignment_repository.get_by_order_id(oid)
            if existing:
                await delivery_assignment_repository.reassign_open_assignment(oid, partner["id"])
            else:
                await delivery_assignment_repository.create_assignment({
                    "orderId": ObjectId(oid),
                    "deliveryPartnerId": ObjectId(partner["id"]),
                    "farmerId": ObjectId(farmer_id),
                    "priority": 1,
                    "source": "farmer_order_map",
                    "assignee": "farmer",
                    "assignmentMethod": "ai" if body.mode == "ai" else "manual",
                })
        except Exception as e:
            logger.warning(f"Assignment record error for {oid}: {e}")
        try:
            if partner.get("userId"):
                await NotificationService.send_custom_notification(
                    partner["userId"],
                    f"New delivery assigned: order {order.get('orderNumber', '')}.",
                )
        except Exception:
            pass
        assigned += 1
        results.append({
            "orderId": oid,
            "partnerId": partner["id"],
            "partnerName": partner["name"],
            "status": "assigned",
            "reason": reason,
        })
        _notify_delivery_map(
            farmer_id,
            "order.assigned",
            orderId=oid,
            partnerId=partner["id"],
            partnerName=partner["name"],
        )

    _notify_delivery_map(farmer_id, "orders.assigned", radius=radius, count=assigned)

    return {
        "success": True,
        "data": {"assigned": assigned, "targets": len(targets), "results": results, "mode": body.mode, "radius": radius},
        "message": f"{assigned} orders assigned to delivery partners",
    }


@router.put("/me/delivery-map/orders/{order_id}/assignment")
async def update_order_assignment(
    order_id: str,
    body: AssignmentUpdateRequest,
    current_user: dict = Depends(get_current_user),
):
    """Switch a single packed Farmer Fulfillment order between self-delivery and partner routing."""
    _ensure_farmer(current_user)
    if body.mode not in ("self", "partner"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="mode must be 'self' or 'partner'")
    farmer_id = str(current_user["_id"])
    order = await order_repository.get_by_id(order_id)
    if not order or str(order.get("farmerId")) != farmer_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    if order.get("deliveryType") == DeliveryType.PICKUP.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Pickup orders are handled at the farm and cannot be re-assigned",
        )

    if body.mode == "self":
        # Block reclaiming an order a partner has already accepted/picked up.
        active = await delivery_assignment_repository.get_by_order_id(order_id)
        if active and active.get("status") in ("accepted", "picked_up", "in_transit"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A delivery partner has already accepted this order and it cannot be switched back.",
            )
        if await order_repository.reclaim_for_self_delivery(order_id, farmer_id, _ACTIVE_DELIVERY_STATUSES):
            # A packed farmer-fulfilled order is already prepared for delivery.
            # Self delivery follows its own Dispatch handoff before the farmer
            # starts final delivery.
            await delivery_assignment_repository.cancel_by_order_id(
                order_id, "Farmer switched order to self-delivery"
            )
            await delivery_job_repository.cancel_by_order(order_id, "Farmer switched order to self-delivery")
            dispatch_at = datetime.utcnow()
            await order_repository.update(
                {"_id": ObjectId(order_id)},
                {"$set": {
                    "orderStatus": "ready_for_delivery",
                    "deliveryResponsibility": "farmer",
                    "fulfillmentStage": "dispatched",
                    "dispatchedAt": dispatch_at,
                    "dispatchReadyChecklistComplete": True,
                    "deliveryDispatchStatus": "dispatched",
                    "deliveryDispatchAt": dispatch_at,
                    "deliveryPartnerRoute": "self_delivery",
                    "deliveryRouteSequence": ["packed", "self_delivery", "dispatch", "farmer", "customer"],
                    "partnerAssignmentOpen": False,
                    "updatedAt": dispatch_at,
                }}
            )
            try:
                await NotificationService.send_custom_notification(
                    str(order.get("customerId")),
                    f"Your order {order.get('orderNumber', '')} has been dispatched for farmer self-delivery.",
                )
            except Exception:
                pass
            _notify_delivery_map(farmer_id, "order.updated", orderId=order_id, mode="self", orderNumber=order.get("orderNumber", ""))
            return {"success": True, "message": "Order switched to self delivery and dispatched to farmer"}
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Order could not be switched to self delivery (it was already marked for self delivery).",
        )

    if body.mode == "partner":
        # Partner assignment is downstream of the explicit route decision.
        # Nearby must use the local hub as pickup; long-distance must wait until
        # the warehouse -> local-hub transfer is completed.
        route = str(order.get("deliveryPartnerRoute") or "")
        if route not in ("nearby", "long_distance"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Choose Nearby or Long Distance delivery-partner routing first.",
            )
        if route == "long_distance" and order.get("transferStatus") not in (
            "hub_handoff_pending",
            "hub_received",
            "warehouse_dispatched",
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Long-distance delivery partner assignment opens after the warehouse transfer reaches the local hub.",
            )

        partner_id = body.partnerId
        if not partner_id:
            pickup = order.get("deliveryPickupLocation") or {}
            coords = pickup.get("coordinates") if isinstance(pickup, dict) else None
            pickup_point = None
            if isinstance(coords, (list, tuple)) and len(coords) >= 2:
                pickup_point = {"lat": float(coords[1]), "lng": float(coords[0])}
            if not pickup_point:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="The delivery pickup location is not ready yet.",
                )
            nearby = await _available_partners_with_load(pickup_point, 50)
            partner = nearby[0] if nearby else None
            if not partner:
                await order_repository.update_order_field(order_id, "partnerRequested", True)
                return {
                    "success": True,
                    "message": "No delivery partner is available near the selected pickup location; order remains open for partner acceptance.",
                }
            partner_id = partner["id"]
            partner_info = partner
        else:
            partner = await delivery_repository.get_by_id(partner_id)
            if not partner:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Delivery partner not found")
            partner_info = await _partner_display(partner)

        if await order_repository.assign_partner_safe(order_id, farmer_id, partner_id, _ACTIVE_DELIVERY_STATUSES):
            await order_repository.update_order_field(order_id, "deliveryResponsibility", "delivery_partner");
            try:
                await order_repository.update_order_field(order_id, "deliveryPartnerName", partner_info["name"])
            except Exception:
                pass
            try:
                existing = await delivery_assignment_repository.get_by_order_id(order_id)
                if existing:
                    await delivery_assignment_repository.reassign_open_assignment(order_id, partner_id)
                else:
                    await delivery_assignment_repository.create_assignment({
                        "orderId": ObjectId(order_id),
                        "deliveryPartnerId": ObjectId(partner_id),
                        "farmerId": ObjectId(farmer_id),
                        "priority": 1,
                        "source": "farmer_order_map",
                        "assignee": "farmer",
                        "assignmentMethod": "manual",
                    })
            except Exception:
                pass
            try:
                if partner_info.get("userId"):
                    await NotificationService.send_custom_notification(
                        partner_info["userId"],
                        f"New delivery assigned: order {order.get('orderNumber', '')}.",
                    )
            except Exception:
                pass
            _notify_delivery_map(farmer_id, "order.updated", orderId=order_id, mode="partner", partnerId=partner_id, orderNumber=order.get("orderNumber", ""))
            return {"success": True, "message": "Delivery partner assigned"}
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Order could not be assigned (already self-delivery or an accepted partner assignment exists)",
        )


async def _open_job_for_order(order: dict, farm: dict, farmer_id: str, expires_in_minutes: int = JOB_DEFAULT_EXPIRY_MINUTES) -> dict:
    """Open (or refresh) the marketplace delivery job for a single order.

    Resolves the delivery coordinates for the distance/earnings estimate, finds
    the eligible partners and snapshots their ids onto the job so their app can
    be notified of removal later. Returns a summary of the result.
    """
    oid = str(order["_id"])
    addr = order.get("deliveryAddress", {}) or {}
    lat, lng = await _stop_coords(addr, oid)
    distance_km = None
    if lat is not None and farm.get("lat") is not None:
        distance_km = round(_haversine_km(farm["lat"], farm["lng"], lat, lng), 2)

    eligible = await eligible_partners_for_job(
        farm.get("lat") or 0.0,
        farm.get("lng") or 0.0,
        job_weight_kg(order),
    )
    eligible_ids = [p["id"] for p in eligible]

    job_doc = build_job_document(
        order,
        farm,
        distance_km,
        expires_in_minutes=expires_in_minutes,
        eligible_partner_ids=eligible_ids,
    )
    job_id = await delivery_job_repository.create_job(job_doc)
    await order_repository.update_order_field(oid, "partnerAssignmentOpen", True)
    await order_repository.update_order_field(oid, "partnerRequested", False)
    try:
        await order_repository.update_order_field(oid, "partnerAssignmentOpenedAt", datetime.utcnow())
    except Exception:
        pass
    if job_id:
        await delivery_job_repository.sync_order_status(job_id, order.get("orderStatus", "pending"))

    for p in eligible:
        try:
            if p.get("userId"):
                await NotificationService.send_custom_notification(
                    p["userId"],
                    f"New delivery available near you: order {order.get('orderNumber', '')} ({job_doc['weightKg']} kg, ₹{job_doc['earnings']}).",
                )
        except Exception:
            pass

    job = await delivery_job_repository.get_by_id(job_id) if job_id else None
    return {
        "orderId": oid,
        "jobId": job_id,
        "status": "open" if job else "failed",
        "weightKg": job_doc["weightKg"],
        "earnings": job_doc["earnings"],
        "distanceKm": job_doc["distanceKm"],
        "eligibleCount": len(eligible_ids),
        "expiresAt": job_doc["expiresAt"],
        "job": serialize_job_for_farmer(job) if job else None,
    }


@router.get("/me/delivery-map/jobs")
async def list_my_delivery_jobs(
    current_user: dict = Depends(get_current_user),
):
    """All marketplace delivery jobs opened by the farmer, newest first."""
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    await delivery_job_repository.sweep_expired(farmer_id)
    jobs = await delivery_job_repository.get_jobs_by_farmer(farmer_id)
    serialized = []
    for job in jobs or []:
        order = await order_repository.get_by_id(str(job.get("orderId")))
        if not order:
            continue
        o_status = order.get("orderStatus")
        j_status = job.get("status")
        if o_status in ("delivered", "picked_up") and j_status == JOB_ACCEPTED:
            await delivery_job_repository.complete_by_order(str(order["_id"]))
        elif job.get("orderStatus") != o_status:
            await delivery_job_repository.sync_order_status(str(job["_id"]), o_status)
        payload = serialize_job_for_farmer(job)
        payload["orderStatus"] = o_status
        payload["selfDelivery"] = bool(order.get("selfDelivery"))
        if j_status == JOB_ACCEPTED and job.get("acceptedBy"):
            try:
                partner_doc = await delivery_repository.get_by_id(str(job["acceptedBy"]))
                if partner_doc:
                    display = await _partner_display(partner_doc)
                    payload["partnerName"] = display.get("name") or "Delivery Partner"
                    payload["partnerPhone"] = display.get("phone") or ""
            except Exception:
                logger.warning("Could not resolve accepted partner for job %s", job.get("_id"))
        serialized.append(payload)
    return {
        "success": True,
        "data": {
            "jobs": serialized,
        },
    }


@router.post("/me/delivery-map/jobs/open-remaining")
async def open_jobs_for_remaining_orders(
    body: JobExpiryRequest,
    current_user: dict = Depends(get_current_user),
):
    """Open marketplace jobs for every unassigned, non-pickup active order."""
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    farm = await _get_farm_origin(farmer_id)
    if farm.get("lat") is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Farm location is not set. Please add your farm address in Settings first.",
        )

    orders = await order_repository.find_many(
        {"farmerId": ObjectId(farmer_id), "orderStatus": {"$in": _ACTIVE_DELIVERY_STATUSES}, "deletedAt": None}
    )
    orders = orders or []
    results = []
    opened = 0
    skipped = 0
    for order in orders:
        oid = str(order["_id"])
        if order.get("deliveryType") == DeliveryType.PICKUP.value:
            skipped += 1
            continue
        if order.get("selfDelivery") or order.get("deliveryPartnerId"):
            skipped += 1
            continue
        existing = await delivery_job_repository.get_by_order_id(oid)
        if existing and existing.get("status") == JOB_OPEN:
            results.append({
                "orderId": oid,
                "jobId": str(existing["_id"]),
                "status": "already_open",
                "job": serialize_job_for_farmer(existing),
            })
            continue
        res = await _open_job_for_order(order, farm, farmer_id, body.minutes)
        if res["status"] == "open":
            opened += 1
        results.append(res)

    _notify_delivery_map(farmer_id, "jobs.opened", count=opened)

    return {
        "success": True,
        "data": {"opened": opened, "skipped": skipped, "total": len(orders), "results": results},
        "message": f"Delivery jobs opened for {opened} orders",
    }


@router.post("/me/delivery-map/jobs/{order_id}/open")
async def open_job_for_order(
    order_id: str,
    body: JobExpiryRequest,
    current_user: dict = Depends(get_current_user),
):
    """Open a marketplace delivery job for a single order."""
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    order = await order_repository.get_by_id(order_id)
    if not order or str(order.get("farmerId")) != farmer_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    if order.get("deliveryType") == DeliveryType.PICKUP.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Pickup orders are handled at the farm and cannot be posted to delivery partners",
        )
    if order.get("selfDelivery"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This order is marked for farmer self-delivery. Switch it back to partner first.",
        )
    if order.get("deliveryPartnerId"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A delivery partner is already assigned to this order.",
        )
    farm = await _get_farm_origin(farmer_id)
    if farm.get("lat") is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Farm location is not set. Please add your farm address in Settings first.",
        )

    existing = await delivery_job_repository.get_by_order_id(order_id)
    if existing and existing.get("status") == JOB_OPEN:
        return {
            "success": True,
            "data": serialize_job_for_farmer(existing),
            "message": "Delivery job is already open",
        }

    res = await _open_job_for_order(order, farm, farmer_id, body.minutes)
    _notify_delivery_map(farmer_id, "job.opened", orderId=order_id, jobId=res["jobId"])
    if res["status"] != "open":
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Could not open delivery job")
    return {"success": True, "data": res, "message": "Delivery job opened for partners"}


@router.post("/me/delivery-map/jobs/{order_id}/close")
async def close_job_for_order(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Close/cancel a marketplace job for an order (partners stop seeing it)."""
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    order = await order_repository.get_by_id(order_id)
    if not order or str(order.get("farmerId")) != farmer_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    job = await delivery_job_repository.get_by_order_id(order_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No open delivery job for this order")
    if job.get("status") == JOB_ACCEPTED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A delivery partner has already accepted this job. Complete or cancel the assignment instead.",
        )
    await delivery_job_repository.cancel_by_order(order_id, "Closed by farmer")
    await order_repository.update_order_field(order_id, "partnerAssignmentOpen", False)
    _notify_delivery_map(farmer_id, "job.closed", orderId=order_id)
    return {"success": True, "message": "Delivery job closed"}


@router.post("/me/delivery-map/jobs/{order_id}/extend")
async def extend_job_expiry(
    order_id: str,
    body: JobExpiryRequest,
    current_user: dict = Depends(get_current_user),
):
    """Re-open / extend the expiry of a job (e.g. after no_partner_found)."""
    _ensure_farmer(current_user)
    farmer_id = str(current_user["_id"])
    order = await order_repository.get_by_id(order_id)
    if not order or str(order.get("farmerId")) != farmer_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    if order.get("deliveryPartnerId"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A delivery partner is already assigned to this order.",
        )
    job = await delivery_job_repository.get_by_order_id(order_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No delivery job for this order")
    if job.get("status") == JOB_ACCEPTED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A delivery partner has already accepted this job.",
        )
    await delivery_job_repository.extend_expiry(str(job["_id"]), body.minutes)
    await order_repository.update_order_field(order_id, "partnerAssignmentOpen", True)
    refreshed = await delivery_job_repository.get_by_order_id(order_id)
    _notify_delivery_map(farmer_id, "job.extended", orderId=order_id)
    return {
        "success": True,
        "data": serialize_job_for_farmer(refreshed) if refreshed else None,
        "message": f"Delivery job extended by {body.minutes} minutes",
    }


async def _advance_job_order(order_id: str, farmer_id: str, target_status: str) -> dict:
    """Advance a job's order through the order-map pipeline and sync the job.

    Uses OrderService.update_order_status so validation, status history and
    customer notifications behave exactly like the order map.
    """
    order = await order_repository.get_by_id(order_id)
    if not order or str(order.get("farmerId")) != farmer_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    updated = await OrderService.update_order_status(
        order_id,
        farmer_id,
        "farmer",
        OrderStatusUpdate(status=target_status),
    )
    if not updated:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Order cannot move from '{order.get('orderStatus', 'unknown')}' "
                f"to '{target_status}'. Advance it through the order map pipeline first."
            ),
        )
    job = await delivery_job_repository.get_by_order_id(order_id)
    if job:
        await delivery_job_repository.sync_order_status(str(job["_id"]), target_status)
    _notify_delivery_map(farmer_id, "job.pipeline", orderId=order_id, orderStatus=target_status)
    return {
        "orderId": order_id,
        "orderStatus": target_status,
        "job": serialize_job_for_farmer(job) if job else None,
    }


@router.post("/me/delivery-map/jobs/{order_id}/process")
async def process_job_order(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Advance a job's order to 'processing' (same as the order map)."""
    _ensure_farmer(current_user)
    result = await _advance_job_order(order_id, str(current_user["_id"]), "processing")
    return {"success": True, "data": result, "message": "Order is now being processed"}


@router.post("/me/delivery-map/jobs/{order_id}/ready")
async def mark_job_order_ready(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Advance a job's order to 'ready_for_delivery' (same as the order map).

    Once ready, delivery partners can accept the job from their app.
    """
    _ensure_farmer(current_user)
    result = await _advance_job_order(order_id, str(current_user["_id"]), "ready_for_delivery")
    return {"success": True, "data": result, "message": "Order is ready for delivery"}



