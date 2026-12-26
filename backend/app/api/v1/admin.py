from fastapi import APIRouter, HTTPException, Depends, Query, Body
from typing import Optional, List
from datetime import datetime, timedelta
from bson import ObjectId
from pydantic import BaseModel, Field
import logging

from app.database.mongodb import MongoDB
from app.core.security import require_role
from app.schemas.complaint import ComplaintUpdate
from app.utils.helpers import escape_regex

logger = logging.getLogger(__name__)
router = APIRouter()

class PickupAreaMasterRequest(BaseModel):
    district: str = Field(..., min_length=2, max_length=120)
    name: str = Field(..., min_length=2, max_length=120)
    taluk: Optional[str] = Field(None, max_length=120)
    aliases: List[str] = Field(default_factory=list)
    isActive: bool = True


@router.get("/pickup-area-master")
async def list_pickup_area_master(
    district: Optional[str] = Query(None),
    current_user: dict = Depends(require_role("admin")),
):
    collection = MongoDB.get_collection("district_pickup_areas")
    query = {"deletedAt": None}
    if district:
        query["districtKey"] = "".join(ch for ch in district.casefold() if ch.isalnum())
    rows = await collection.find(query).sort([("district", 1), ("name", 1)]).to_list(length=5000)
    for row in rows:
        row["id"] = str(row.pop("_id"))
    return {"success": True, "data": {"areas": rows}}


@router.post("/pickup-area-master")
async def create_pickup_area_master(
    payload: PickupAreaMasterRequest,
    current_user: dict = Depends(require_role("admin")),
):
    collection = MongoDB.get_collection("district_pickup_areas")
    district = " ".join(payload.district.split())
    name = " ".join(payload.name.split())
    district_key = "".join(ch for ch in district.casefold() if ch.isalnum())
    name_key = " ".join(name.casefold().split())
    existing = await collection.find_one({
        "districtKey": district_key, "nameKey": name_key, "deletedAt": None,
    })
    if existing:
        raise HTTPException(status_code=409, detail="This pickup area already exists in the district")
    now = datetime.utcnow()
    doc = {
        "district": district, "districtKey": district_key,
        "name": name, "nameKey": name_key,
        "taluk": " ".join(payload.taluk.split()) if payload.taluk else None,
        "aliases": sorted({" ".join(x.split()) for x in payload.aliases if x and x.strip()}),
        "isActive": payload.isActive, "createdAt": now, "updatedAt": now,
        "createdBy": str(current_user.get("_id") or ""),
        "deletedAt": None,
    }
    result = await collection.insert_one(doc)
    return {"success": True, "data": {"id": str(result.inserted_id)}, "message": "Pickup area created"}


@router.put("/pickup-area-master/{area_id}")
async def update_pickup_area_master(
    area_id: str,
    payload: PickupAreaMasterRequest,
    current_user: dict = Depends(require_role("admin")),
):
    if not ObjectId.is_valid(area_id):
        raise HTTPException(status_code=400, detail="Invalid pickup area ID")
    collection = MongoDB.get_collection("district_pickup_areas")
    district = " ".join(payload.district.split())
    name = " ".join(payload.name.split())
    district_key = "".join(ch for ch in district.casefold() if ch.isalnum())
    name_key = " ".join(name.casefold().split())
    duplicate = await collection.find_one({
        "_id": {"$ne": ObjectId(area_id)}, "districtKey": district_key,
        "nameKey": name_key, "deletedAt": None,
    })
    if duplicate:
        raise HTTPException(status_code=409, detail="This pickup area already exists in the district")
    result = await collection.update_one(
        {"_id": ObjectId(area_id), "deletedAt": None},
        {"$set": {
            "district": district, "districtKey": district_key,
            "name": name, "nameKey": name_key,
            "taluk": " ".join(payload.taluk.split()) if payload.taluk else None,
            "aliases": sorted({" ".join(x.split()) for x in payload.aliases if x and x.strip()}),
            "isActive": payload.isActive, "updatedAt": datetime.utcnow(),
        }},
    )
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="Pickup area not found")
    return {"success": True, "message": "Pickup area updated"}


@router.delete("/pickup-area-master/{area_id}")
async def delete_pickup_area_master(
    area_id: str,
    current_user: dict = Depends(require_role("admin")),
):
    if not ObjectId.is_valid(area_id):
        raise HTTPException(status_code=400, detail="Invalid pickup area ID")
    result = await MongoDB.get_collection("district_pickup_areas").update_one(
        {"_id": ObjectId(area_id), "deletedAt": None},
        {"$set": {"isActive": False, "deletedAt": datetime.utcnow(), "updatedAt": datetime.utcnow()}},
    )
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="Pickup area not found")
    return {"success": True, "message": "Pickup area deleted"}


@router.get("/workflow")
async def platform_workflow(current_user: dict = Depends(require_role("admin"))):
    """Platform-wide transaction workflow state for admin operations."""
    from app.database.mongodb import MongoDB
    orders = MongoDB.get_collection("orders")
    payments = MongoDB.get_collection("payments")
    settlements = MongoDB.get_collection("settlements")
    harvests = MongoDB.get_collection("harvest_plans")
    batches = MongoDB.get_collection("batches")
    products = MongoDB.get_collection("products")

    async def counts(collection, field=None):
        if field:
            rows = await collection.aggregate([{"$group": {"_id": "$" + field, "count": {"$sum": 1}}}]).to_list(100)
            return {str(r.get("_id") or "unknown"): r.get("count", 0) for r in rows}
        return {"total": await collection.count_documents({"deletedAt": None})}

    order_states = await counts(orders, "orderStatus")
    payment_states = await counts(payments, "status")
    settlement_states = await counts(settlements, "status")
    harvest_states = await counts(harvests, "status")
    batch_states = await counts(batches, "qualityStatus")
    product_states = await counts(products, "status")

    stuck = []
    pending_payments = await payments.count_documents({"status": {"$in": ["pending", "failed"]}, "deletedAt": None})
    pending_settlements = await settlements.count_documents({"status": {"$in": ["pending", "approved", "processing"]}, "deletedAt": None})
    delivery_ready = await orders.count_documents({"orderStatus": "ready_for_delivery"})
    if pending_payments:
        stuck.append({"stage": "payment", "count": pending_payments, "nextAction": "Review or retry payment"})
    if delivery_ready:
        stuck.append({"stage": "delivery", "count": delivery_ready, "nextAction": "Assign/accept delivery"})
    if pending_settlements:
        stuck.append({"stage": "settlement", "count": pending_settlements, "nextAction": "Approve/process settlement"})

    return {
        "success": True,
        "data": {
            "workflow": [
                {"stage": "harvest", "states": harvest_states},
                {"stage": "batch", "states": batch_states},
                {"stage": "product", "states": product_states},
                {"stage": "order", "states": order_states},
                {"stage": "payment", "states": payment_states},
                {"stage": "settlement", "states": settlement_states},
            ],
            "stuck": stuck,
        },
    }


@router.get("/dashboard")
async def admin_dashboard(current_user: dict = Depends(require_role("admin"))):
    users_coll = MongoDB.get_collection("users")
    products_coll = MongoDB.get_collection("products")
    orders_coll = MongoDB.get_collection("orders")
    complaints_coll = MongoDB.get_collection("complaints")
    now = datetime.utcnow()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = today_start - timedelta(days=7)

    total_users = await users_coll.count_documents({})
    total_farmers = await users_coll.count_documents({"role": "farmer"})
    total_customers = await users_coll.count_documents({"role": "customer"})
    total_delivery = await users_coll.count_documents({"role": "delivery"})
    total_warehouse = await users_coll.count_documents({"role": "warehouse"})
    total_admins = await users_coll.count_documents({"role": "admin"})
    total_products = await products_coll.count_documents({"deletedAt": None})
    total_orders = await orders_coll.count_documents({})
    today_orders = await orders_coll.count_documents({"createdAt": {"$gte": today_start}})
    pending_orders = await orders_coll.count_documents({"orderStatus": "pending"})
    total_revenue_agg = await orders_coll.aggregate([
        {"$match": {"paymentStatus": "completed"}},
        {"$group": {"_id": None, "total": {"$sum": "$totalAmount"}}}
    ]).to_list(1)
    total_revenue = total_revenue_agg[0]["total"] if total_revenue_agg else 0
    pending_farmers = await users_coll.count_documents({"role": "farmer", "isVerified": False})
    pending_complaints = await complaints_coll.count_documents({"status": "pending"})

    orders_pipeline = [
        {"$match": {"createdAt": {"$gte": week_start}}},
        {"$group": {"_id": {"$dateToString": {"format": "%Y-%m-%d", "date": "$createdAt"}}, "count": {"$sum": 1}}},
        {"$sort": {"_id": 1}}
    ]
    orders_trend = await orders_coll.aggregate(orders_pipeline).to_list(100)

    # Marketplace level distribution: orders whose items come from a single
    # state are "state" level, multiple states are "national", and orders
    # without product-state info are treated as local ("nearby").
    marketplace_pipeline = [
        {"$match": {"deletedAt": None}},
        {"$unwind": "$items"},
        {"$lookup": {
            "from": "products",
            "localField": "items.productId",
            "foreignField": "_id",
            "as": "prod"
        }},
        {"$unwind": {"path": "$prod", "preserveNullAndEmptyArrays": True}},
        {"$group": {
            "_id": "$_id",
            "states": {"$addToSet": "$prod.state"}
        }}
    ]
    marketplace = {"nearby": 0, "state": 0, "national": 0}
    order_state_rows = await orders_coll.aggregate(marketplace_pipeline).to_list(5000)
    for row in order_state_rows:
        valid_states = [s for s in row.get("states", []) if s]
        if len(valid_states) == 0:
            marketplace["nearby"] += 1
        elif len(valid_states) == 1:
            marketplace["state"] += 1
        else:
            marketplace["national"] += 1

    # Recent admin-relevant activity aggregated from existing collections.
    activity = []

    complaint_cursor = complaints_coll.find(
        {"adminResponse": {"$ne": None}}
    ).sort("updatedAt", -1).limit(5)
    for c in await complaint_cursor.to_list(length=5):
        activity.append({
            "type": "complaint",
            "title": "Complaint responded",
            "description": f"Replied to complaint #{str(c['_id'])[-6:]}",
            "timestamp": (c.get("updatedAt") or c.get("createdAt") or now).isoformat()
        })

    product_cursor = products_coll.find({"deletedAt": None}).sort("updatedAt", -1).limit(5)
    for p in await product_cursor.to_list(length=5):
        activity.append({
            "type": "product",
            "title": "Product updated",
            "description": f"\"{p.get('name', 'Unknown product')}\" was updated",
            "timestamp": (p.get("updatedAt") or p.get("createdAt") or now).isoformat()
        })

    farmer_cursor = users_coll.find(
        {"role": "farmer", "isVerified": True}
    ).sort("updatedAt", -1).limit(5)
    for f in await farmer_cursor.to_list(length=5):
        name = f"{f.get('firstName', '')} {f.get('lastName', '')}".strip() or "a farmer"
        activity.append({
            "type": "farmer",
            "title": "Farmer profile updated",
            "description": f"Verified farmer {name}",
            "timestamp": (f.get("updatedAt") or f.get("createdAt") or now).isoformat()
        })

    order_cursor = orders_coll.find({"deletedAt": None}).sort("createdAt", -1).limit(5)
    for o in await order_cursor.to_list(length=5):
        amount = o.get("totalAmount") or 0
        activity.append({
            "type": "order",
            "title": "New order placed",
            "description": f"Order #{o.get('orderNumber') or str(o['_id'])[-6:]} for ₹{amount:,.2f}",
            "timestamp": (o.get("createdAt") or now).isoformat()
        })

    activity.sort(key=lambda a: a["timestamp"], reverse=True)
    recent_activity = activity[:8]

    return {
        "stats": {
            "totalUsers": total_users,
            "totalFarmers": total_farmers,
            "totalCustomers": total_customers,
            "totalDelivery": total_delivery,
            "totalWarehouse": total_warehouse,
            "totalAdmins": total_admins,
            "totalProducts": total_products,
            "totalOrders": total_orders,
            "todayOrders": today_orders,
            "pendingOrders": pending_orders,
            "totalRevenue": total_revenue,
            "pendingFarmers": pending_farmers,
            "pendingComplaints": pending_complaints
        },
        "ordersTrend": [
            {"date": entry["_id"], "count": entry["count"]}
            for entry in orders_trend
        ],
        "marketplace": marketplace,
        "recentActivity": recent_activity
    }

@router.get("/dashboard/regions")
async def demand_heatmap_regions(current_user: dict = Depends(require_role("admin"))):
    """Regional demand intensity derived from real order + product data."""
    orders_coll = MongoDB.get_collection("orders")
    pipeline = [
        {"$match": {"deletedAt": None}},
        {"$unwind": "$items"},
        {"$lookup": {
            "from": "products",
            "localField": "items.productId",
            "foreignField": "_id",
            "as": "prod"
        }},
        {"$unwind": {"path": "$prod", "preserveNullAndEmptyArrays": True}},
        {"$match": {
            "prod.state": {"$nin": [None, ""]},
            "prod.name": {"$nin": [None, ""]}
        }},
        {"$group": {
            "_id": {"state": "$prod.state", "product": "$prod.name"},
            "cnt": {"$sum": 1}
        }},
        {"$sort": {"cnt": -1}},
        {"$group": {
            "_id": "$_id.state",
            "orderCount": {"$sum": "$cnt"},
            "topProduct": {"$first": "$_id.product"}
        }},
        {"$sort": {"orderCount": -1}}
    ]
    rows = await orders_coll.aggregate(pipeline).to_list(200)
    if not rows:
        return {"locations": []}

    max_count = max(r["orderCount"] for r in rows) or 1
    locations = []
    for r in rows:
        ratio = r["orderCount"] / max_count
        if ratio >= 0.7:
            demand = "high"
        elif ratio >= 0.4:
            demand = "medium"
        else:
            demand = "low"
        locations.append({
            "name": r["_id"],
            "demand": demand,
            "topProduct": r.get("topProduct") or "N/A",
            "orderCount": r["orderCount"]
        })
    return {"locations": locations}

@router.get("/farmers")
async def list_farmers(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    isVerified: Optional[bool] = None,
    search: Optional[str] = None,
    current_user: dict = Depends(require_role("admin"))
):
    query = {"role": "farmer"}
    if isVerified is not None:
        query["isVerified"] = isVerified
    if search:
        safe = escape_regex(search)
        query["$or"] = [
            {"firstName": {"$regex": safe, "$options": "i"}},
            {"lastName": {"$regex": safe, "$options": "i"}},
            {"email": {"$regex": safe, "$options": "i"}},
            {"phone": {"$regex": safe, "$options": "i"}}
        ]
    collection = MongoDB.get_collection("users")
    total = await collection.count_documents(query)
    cursor = collection.find(query).sort("createdAt", -1).skip((page - 1) * limit).limit(limit)
    farmers = await cursor.to_list(length=limit)
    return {
        "farmers": [{**f, "id": str(f["_id"])} for f in farmers],
        "total": total,
        "page": page,
        "pages": (total + limit - 1) // limit
    }

@router.put("/farmers/{farmer_id}/verify")
async def verify_farmer(farmer_id: str, current_user: dict = Depends(require_role("admin"))):
    collection = MongoDB.get_collection("users")
    result = await collection.find_one_and_update(
        {"_id": ObjectId(farmer_id), "role": "farmer"},
        {"$set": {"isVerified": True, "updatedAt": datetime.utcnow()}},
        return_document=True
    )
    if not result:
        raise HTTPException(404, "Farmer not found")
    return {"message": "Farmer verified successfully"}

@router.put("/farmers/{farmer_id}/reject")
async def reject_farmer(farmer_id: str, current_user: dict = Depends(require_role("admin"))):
    collection = MongoDB.get_collection("users")
    result = await collection.find_one_and_update(
        {"_id": ObjectId(farmer_id), "role": "farmer"},
        {"$set": {"isVerified": False, "updatedAt": datetime.utcnow()}},
        return_document=True
    )
    if not result:
        raise HTTPException(404, "Farmer not found")
    return {"message": "Farmer rejected"}

@router.get("/products")
async def list_all_products(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    isActive: Optional[bool] = None,
    search: Optional[str] = None,
    current_user: dict = Depends(require_role("admin"))
):
    query = {"deletedAt": None}
    if isActive is not None:
        query["isActive"] = isActive
    if search:
        query["name"] = {"$regex": escape_regex(search), "$options": "i"}
    collection = MongoDB.get_collection("products")
    total = await collection.count_documents(query)
    cursor = collection.find(query).sort("createdAt", -1).skip((page - 1) * limit).limit(limit)
    products = await cursor.to_list(length=limit)
    return {
        "products": [{**p, "id": str(p["_id"])} for p in products],
        "total": total,
        "page": page,
        "pages": (total + limit - 1) // limit
    }

@router.put("/products/{product_id}/approve")
async def approve_product(product_id: str, current_user: dict = Depends(require_role("admin"))):
    collection = MongoDB.get_collection("products")
    result = await collection.find_one_and_update(
        {"_id": ObjectId(product_id)},
        {"$set": {"isActive": True, "updatedAt": datetime.utcnow()}},
        return_document=True
    )
    if not result:
        raise HTTPException(404, "Product not found")
    return {"message": "Product approved"}

@router.put("/products/{product_id}/reject")
async def reject_product(product_id: str, current_user: dict = Depends(require_role("admin"))):
    collection = MongoDB.get_collection("products")
    result = await collection.find_one_and_update(
        {"_id": ObjectId(product_id)},
        {"$set": {"isActive": False, "updatedAt": datetime.utcnow()}},
        return_document=True
    )
    if not result:
        raise HTTPException(404, "Product not found")
    return {"message": "Product rejected"}

@router.get("/orders")
async def list_all_orders(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    orderStatus: Optional[str] = None,
    paymentStatus: Optional[str] = None,
    current_user: dict = Depends(require_role("admin"))
):
    query = {}
    if orderStatus:
        query["orderStatus"] = orderStatus
    if paymentStatus:
        query["paymentStatus"] = paymentStatus
    collection = MongoDB.get_collection("orders")
    total = await collection.count_documents(query)
    cursor = collection.find(query).sort("createdAt", -1).skip((page - 1) * limit).limit(limit)
    orders = await cursor.to_list(length=limit)

    # Enrich orders with Proof of Delivery (POD) data from the delivery assignments
    assignment_by_order = {}
    if orders:
        assignments_coll = MongoDB.get_collection("delivery_assignments")
        order_ids = [o["_id"] for o in orders]
        assignments = await assignments_coll.find(
            {"orderId": {"$in": order_ids}, "deletedAt": None}
        ).to_list(length=len(order_ids))
        for assignment in assignments:
            order_id = str(assignment.get("orderId"))
            if order_id and order_id not in assignment_by_order:
                assignment_by_order[order_id] = assignment

    enriched = []
    for o in orders:
        item = {**o, "id": str(o["_id"])}
        assignment = assignment_by_order.get(str(o["_id"]))
        if assignment:
            proof = assignment.get("proofOfDelivery") or {}
            item["pod"] = {
                "photoUrl": proof.get("photoUrl") or assignment.get("deliveryPhoto"),
                "recipientName": proof.get("recipientName"),
                "signature": proof.get("signature"),
                "uploadedAt": proof.get("uploadedAt"),
                "completedAt": assignment.get("completedAt"),
            }
        enriched.append(item)

    return {
        "orders": enriched,
        "total": total,
        "page": page,
        "pages": (total + limit - 1) // limit
    }

@router.get("/reports")
async def generate_reports(
    period: str = Query("weekly"),
    current_user: dict = Depends(require_role("admin"))
):
    orders_coll = MongoDB.get_collection("orders")
    users_coll = MongoDB.get_collection("users")
    farmer_profiles_coll = MongoDB.get_collection("farmer_profiles")
    now = datetime.utcnow()
    if period == "daily":
        start = now - timedelta(days=1)
    elif period == "weekly":
        start = now - timedelta(days=7)
    elif period == "monthly":
        start = now - timedelta(days=30)
    elif period == "yearly":
        start = now - timedelta(days=365)
    else:
        start = now - timedelta(days=7)

    total_revenue_agg = await orders_coll.aggregate([
        {"$match": {"paymentStatus": "completed", "createdAt": {"$gte": start}}},
        {"$group": {"_id": None, "total": {"$sum": "$totalAmount"}}}
    ]).to_list(1)
    total_revenue = total_revenue_agg[0]["total"] if total_revenue_agg else 0

    total_orders = await orders_coll.count_documents({"createdAt": {"$gte": start}})
    new_users = await users_coll.count_documents({"createdAt": {"$gte": start}})
    new_farmers = await users_coll.count_documents({"role": "farmer", "createdAt": {"$gte": start}})

    top_products = await orders_coll.aggregate([
        {"$match": {"createdAt": {"$gte": start}}},
        {"$unwind": "$items"},
        {"$group": {"_id": "$items.productId", "totalSold": {"$sum": "$items.quantity"}, "revenue": {"$sum": {"$multiply": ["$items.price", "$items.quantity"]}}}},
        {"$sort": {"totalSold": -1}},
        {"$limit": 10}
    ]).to_list(100)

    return {
        "period": period,
        "totalRevenue": total_revenue,
        "totalOrders": total_orders,
        "newUsers": new_users,
        "newFarmers": new_farmers,
        "topProducts": [
            {"productId": str(p["_id"]), "totalSold": p["totalSold"], "revenue": p["revenue"]}
            for p in top_products
        ]
    }

@router.post("/complaints/{complaint_id}/respond")
async def respond_to_complaint(
    complaint_id: str,
    data: ComplaintUpdate,
    current_user: dict = Depends(require_role("admin"))
):
    collection = MongoDB.get_collection("complaints")
    update = {}
    if data.status:
        update["status"] = data.status.value
    if data.adminResponse:
        update["adminResponse"] = data.adminResponse
    if data.status and data.status.value == "resolved":
        update["resolvedAt"] = datetime.utcnow()
    update["updatedAt"] = datetime.utcnow()
    result = await collection.find_one_and_update(
        {"_id": ObjectId(complaint_id)},
        {"$set": update},
        return_document=True
    )
    if not result:
        raise HTTPException(404, "Complaint not found")
    return {"message": "Response submitted", "complaintId": complaint_id}


@router.get("/finance/settlement-overview")
async def admin_finance_settlement_overview(current_user: dict = Depends(require_role("admin"))):
    """Admin reconciliation view for farmer commissions, hub transport and payouts."""
    orders = MongoDB.get_collection("orders")
    partner_settlements = MongoDB.get_collection("hub_daily_partner_settlements")
    collection_expenses = MongoDB.get_collection("hub_transport_expenses")
    farmer_rows = await orders.aggregate([
        {"$match": {"settlementModelVersion": "daily-hub-v1", "deletedAt": None}},
        {"$group": {
            "_id": None,
            "productValue": {"$sum": {"$ifNull": ["$subtotal", 0]}},
            "farmerCommission": {"$sum": {"$ifNull": ["$farmerCommissionAmount", "$platformCommission"]}},
            "farmerPayable": {"$sum": {"$ifNull": ["$farmerNetProductAmount", 0]}},
            "customerDeliveryCollections": {"$sum": {"$ifNull": ["$deliveryCharge", 0]}},
            "agriconnectWeightContribution": {"$sum": {"$ifNull": ["$deliveryChargeAllocation.agriconnectContribution", 0]}},
            "deliveryTransportContribution": {"$sum": {"$ifNull": ["$deliveryChargeAllocation.transportationContribution", 0]}},
        }},
    ]).to_list(length=1)
    partner_rows = await partner_settlements.find({"deletedAt": None}).to_list(length=5000)
    collection_rows = await collection_expenses.find({"deletedAt": None}).to_list(length=5000)
    partner_payable = round(sum(float(row.get("totalPayable") or 0) for row in partner_rows), 2)
    partner_paid = round(sum(float(row.get("totalPayable") or 0) for row in partner_rows if row.get("status") == "paid"), 2)
    collection_total = round(sum(float(row.get("amount") or 0) for row in collection_rows), 2)
    collection_paid_by_hub = round(sum(float(row.get("amount") or 0) for row in collection_rows if row.get("status") == "paid"), 2)
    collection_paid_by_farmer = round(sum(float(row.get("amount") or 0) for row in collection_rows if row.get("status") == "paid_directly" or row.get("farmerDeductionStatus") == "settled_directly"), 2)
    collection_paid = round(collection_paid_by_hub + collection_paid_by_farmer, 2)
    collection_deduction_approved = round(sum(float(row.get("farmerDeductedAmount") or 0) + float(row.get("farmerDeductionRemaining") or 0) for row in collection_rows if row.get("farmerDeductionStatus") in ("approved", "partially_deducted", "deducted")), 2)
    collection_deduction_applied = round(sum(float(row.get("farmerDeductedAmount") or 0) for row in collection_rows), 2)
    collection_deduction_remaining = round(sum(float(row.get("farmerDeductionRemaining") or 0) for row in collection_rows), 2)
    data = farmer_rows[0] if farmer_rows else {}
    partner_detail_rows = await partner_settlements.find({"deletedAt": None}).sort("createdAt", -1).to_list(length=500)
    collection_detail_rows = await collection_expenses.find({"deletedAt": None}).sort("createdAt", -1).to_list(length=500)
    def _finance_row(row):
        result = dict(row)
        if result.get("_id") is not None:
            result["id"] = str(result.pop("_id"))
        for key in ("hubId", "partnerUserId", "createdBy", "paidBy"):
            if result.get(key) is not None:
                result[key] = str(result[key])
        for key, value in list(result.items()):
            if isinstance(value, datetime):
                result[key] = value.isoformat()
            elif isinstance(value, ObjectId):
                result[key] = str(value)
        return result
    return {"success": True, "data": {
        "farmerProductValue": round(float(data.get("productValue") or 0), 2),
        "farmerCommission5Percent": round(float(data.get("farmerCommission") or 0), 2),
        "farmerPayable": round(float(data.get("farmerPayable") or 0), 2),
        "customerDeliveryCollections": round(float(data.get("customerDeliveryCollections") or 0), 2),
        "agriconnectWeightContribution": round(float(data.get("agriconnectWeightContribution") or 0), 2),
        "deliveryTransportContribution": round(float(data.get("deliveryTransportContribution") or 0), 2),
        "deliveryPartnerPayable": partner_payable,
        "deliveryPartnerPaid": partner_paid,
        "deliveryPartnerPending": round(partner_payable - partner_paid, 2),
        "farmCollectionTransportRecorded": collection_total,
        "farmCollectionTransportPaid": collection_paid,
        "farmCollectionTransportPaidByLocalHub": collection_paid_by_hub,
        "farmCollectionTransportPaidDirectlyByFarmer": collection_paid_by_farmer,
        "farmCollectionTransportPending": round(max(collection_total - collection_paid, 0), 2),
        "farmerCollectionDeductionApproved": collection_deduction_approved,
        "farmerCollectionDeductionApplied": collection_deduction_applied,
        "farmerCollectionDeductionRemaining": collection_deduction_remaining,
        "partnerSettlementCount": len(partner_rows),
        "collectionExpenseCount": len(collection_rows),
        "partnerSettlements": [_finance_row(row) for row in partner_detail_rows],
        "collectionTransportExpenses": [_finance_row(row) for row in collection_detail_rows],
        "note": "Gross allocations are not net profit. Admin must reconcile refunds, gateway fees, taxes, reserves and other operating expenses before approving warehouse maintenance budgets.",
    }}


@router.put("/finance/collection-expenses/{expense_id}")
async def admin_update_collection_transport_expense(
    expense_id: str,
    status: str = Body(..., embed=True),
    paymentReference: Optional[str] = Body(None, embed=True),
    note: Optional[str] = Body(None, embed=True),
    current_user: dict = Depends(require_role("admin")),
):
    if not ObjectId.is_valid(expense_id):
        raise HTTPException(status_code=400, detail="Invalid collection expense reference")
    if status not in ("approved", "paid", "rejected"):
        raise HTTPException(status_code=400, detail="Status must be approved, paid or rejected")
    if status == "paid" and not (paymentReference or "").strip():
        raise HTTPException(status_code=400, detail="Enter the bank, UPI or cash transaction reference before marking paid")
    collection = MongoDB.get_collection("hub_transport_expenses")
    row = await collection.find_one({"_id": ObjectId(expense_id), "deletedAt": None})
    if not row:
        raise HTTPException(status_code=404, detail="Farm collection transport expense not found")
    if row.get("status") == "paid":
        raise HTTPException(status_code=409, detail="This expense is already marked as paid")
    if status == "paid" and (row.get("costOwner") == "farmer" or row.get("farmerDeductionStatus") in ("pending_approval", "approved", "partially_deducted", "deducted")):
        raise HTTPException(status_code=409, detail="Admin approves the farmer-funded collection deduction. The Local Hub must record the actual transporter payment after verification.")
    if status == "rejected" and float(row.get("farmerDeductedAmount") or 0) > 0:
        raise HTTPException(status_code=409, detail="A collection expense cannot be rejected after any part has already been deducted from farmer earnings")
    if status == "paid" and row.get("status") != "approved":
        raise HTTPException(status_code=409, detail="Approve the expense before recording transporter payment")
    now = datetime.utcnow()
    from pymongo import ReturnDocument
    updated_row = await collection.find_one_and_update(
        {"_id": row["_id"], "status": row.get("status")},
        {"$set": {
            "status": status,
            "farmerDeductionStatus": ("not_applicable" if row.get("costOwner") == "warehouse" else ("approved" if status == "approved" else ("rejected" if status == "rejected" else row.get("farmerDeductionStatus", "approved")))),
            "paymentReference": (paymentReference or "").strip() or None,
            "adminNote": note,
            "reviewedBy": ObjectId(str(current_user["_id"])),
            "reviewedAt": now,
            "updatedAt": now,
        }},
        return_document=ReturnDocument.AFTER,
    )
    if not updated_row:
        raise HTTPException(status_code=409, detail="This collection expense was changed by another admin. Refresh and try again.")
    from app.services.ledger_service import ledger_service
    if status == "paid":
        await ledger_service.record(
            amount=round(float(row.get("amount") or 0), 2),
            direction="debit",
            entry_type="farm_collection_transport_payout",
            reference=f"hub_transport_expense:{expense_id}",
            metadata={"warehouseId": str(row.get("warehouseId") or ""), "hubId": str(row.get("hubId") or ""), "expenseId": expense_id, "paymentReference": (paymentReference or "").strip(), "costOwner": row.get("costOwner") or "legacy"},
        )
    elif status == "rejected" and not (row.get("costOwner") == "warehouse" or row.get("warehouseId")):
        await collection.update_one({"_id": row["_id"]}, {"$set": {"farmerDeductionStatus": "rejected", "farmerDeductionRemaining": 0.0, "updatedAt": now}})
    updated_row = await collection.find_one({"_id": row["_id"]})
    updated = dict(updated_row or {})
    if updated.get("_id") is not None:
        updated["id"] = str(updated.pop("_id"))
    for key, value in list(updated.items()):
        if isinstance(value, ObjectId):
            updated[key] = str(value)
        elif isinstance(value, datetime):
            updated[key] = value.isoformat()
    return {"success": True, "data": updated, "message": f"Farm collection transport expense marked {status}"}
    updated = await collection.find_one({"_id": row["_id"]})
    safe_updated = dict(updated or {})
    if safe_updated.get("_id") is not None:
        safe_updated["id"] = str(safe_updated.pop("_id"))
    for key, value in list(safe_updated.items()):
        if isinstance(value, ObjectId):
            safe_updated[key] = str(value)
        elif isinstance(value, datetime):
            safe_updated[key] = value.isoformat()
    return {"success": True, "data": safe_updated, "message": f"Farm collection transport expense marked {status}"}
