"""Bulk / Event order engine - purchase requests, farmer offers, and bulk orders.

One common "request -> offer -> selection -> order" engine for BOTH:
  - customer event orders (weddings/functions/festivals)  buyer_type=CUSTOMER
  - business RFQs (restaurants/hotels/wholesalers)         buyer_type=BUSINESS

Farmers see a unified "Purchase Requests" inbox; buyers compare farmer offers
(optionally split across several farmers) and accept to create bulk orders.

Collections:
  - bulk_requests:  the buyer's purchase request (event or RFQ)
  - bulk_offers:    a farmer's supply offer against a request
  - bulk_orders:    an accepted offer -> one order allocation per farmer
"""
from datetime import datetime, timedelta
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query, Body
from pydantic import BaseModel, Field
from bson import ObjectId
import logging
import secrets

from app.api.v1.auth import get_current_user
from app.core.config import settings
from app.repositories.payment_repository import payment_repository
from app.services.payment_service import PaymentService, razorpay_client
from app.database.mongodb import MongoDB
from app.repositories.base_repository import BaseRepository
from app.repositories.farmer_repository import farmer_repository
from app.repositories.product_repository import product_repository
from app.repositories.address_repository import address_repository
from app.services.notification_service import NotificationService
from app.services.delivery_job_service import eligible_partners_for_job, JOB_DEFAULT_EXPIRY_MINUTES
from app.repositories.delivery_job_repository import delivery_job_repository
from app.repositories.warehouse_repository import warehouse_repository
from app.repositories.delivery_repository import delivery_repository
from app.schemas.delivery import DeliveryPartnerStatus
from app.repositories.incoming_stock_repository import incoming_stock_repository
from app.services.warehouse_service import WarehouseService
from app.services.logistics_routing_service import nearest_local_hub
from app.services.warehouse_collection_service import ensure_collection_job
from app.schemas.notification import NotificationType, NotificationPriority
from app.services.inventory_service import InventoryService
from app.services.bulk_order_service import (
    BulkOrderService,
    request_repo,
    offer_repo,
    order_repo,
    REQUEST_OPEN,
    REQUEST_OFFERS,
    REQUEST_AWARDED,
    REQUEST_CANCELLED,
    OFFER_PENDING,
    OFFER_ACCEPTED,
    OFFER_DECLINED,
    ORDER_CONFIRMED,
    ORDER_DELIVERED,
    ORDER_CANCELLED,
    VALID_ORDER_FLOW,
)

logger = logging.getLogger(__name__)
router = APIRouter()
event_payment_fulfillment_repo = BaseRepository("event_fulfillments")


# ================== SCHEMAS ==================

class BulkLocation(BaseModel):
    latitude: Optional[float] = None
    longitude: Optional[float] = None


class BulkAddress(BaseModel):
    addressLine1: Optional[str] = None
    address_line1: Optional[str] = None
    addressLine2: Optional[str] = None
    address_line2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    zipCode: Optional[str] = None
    zip_code: Optional[str] = None
    location: Optional[BulkLocation] = None


class BulkItemCreate(BaseModel):
    name: str = Field(..., min_length=1)
    category: Optional[str] = None
    quantityKg: float = Field(..., gt=0)
    qualityGrade: Optional[str] = None
    notes: Optional[str] = None


class BulkRequestCreate(BaseModel):
    requestType: str = Field(..., description="bulk_event | b2b")
    buyerCategory: Optional[str] = Field("event_organizer", description="individual | event_organizer | business | institution")
    organizationName: Optional[str] = None
    organizationType: Optional[str] = None
    purpose: str = Field(..., description="event, household, business, or institutional purchase purpose")
    eventDate: Optional[str] = None
    guestCount: Optional[int] = Field(None, gt=0)
    familySize: Optional[int] = Field(None, gt=0)
    deliveryDay: Optional[str] = None
    purchaseMode: Optional[str] = Field("event", description="event | family_weekly")
    requestedDeliveryDate: str
    requestedDeliveryTime: Optional[str] = None
    deliveryCity: Optional[str] = None
    deliveryAddressId: Optional[str] = None
    deliveryAddress: Optional[BulkAddress] = None
    items: List[BulkItemCreate] = Field(..., min_length=1)
    budget: Optional[float] = Field(None, gt=0)
    notes: Optional[str] = None


class BulkOfferItem(BaseModel):
    name: str = Field(..., min_length=1)
    quantityKg: float = Field(..., gt=0)
    pricePerKg: float = Field(..., gt=0)


class BulkOfferCreate(BaseModel):
    items: List[BulkOfferItem] = Field(..., min_length=1)
    deliveryAvailable: bool = True
    deliveryNote: Optional[str] = None


class OfferAccept(BaseModel):
    deliveryMethod: str = Field("farmer_delivery", description="farmer_delivery | delivery_partner | farm_pickup")
    paymentMethod: str = Field("cod", description="online | cod")


class BulkOrderStatusUpdate(BaseModel):
    status: str


# ================== HELPERS ==================

def _buyer_label(user: dict) -> str:
    name = f"{user.get('firstName') or ''} {user.get('lastName') or ''}".strip()
    return name or user.get("phone") or "Buyer"


def _coerce_address(data: BulkAddress) -> dict:
    line1 = data.addressLine1 or data.address_line1
    line2 = data.addressLine2 or data.address_line2
    loc = None
    if data.location and data.location.latitude is not None and data.location.longitude is not None:
        loc = {"type": "Point", "coordinates": [data.location.longitude, data.location.latitude]}
    return {
        "addressLine1": line1,
        "addressLine2": line2,
        "city": data.city,
        "state": data.state,
        "zipCode": data.zipCode or data.zip_code,
        "location": loc,
    }


async def _resolve_delivery_address(user_id: str, data: BulkRequestCreate) -> dict:
    if data.deliveryAddressId:
        addr = await address_repository.get_address_by_id(data.deliveryAddressId, str(user_id))
        if addr:
            loc = None
            loc_raw = addr.get("location")
            if isinstance(loc_raw, dict):
                loc = loc_raw
            return {
                "addressLine1": addr.get("address_line1") or addr.get("addressLine1"),
                "addressLine2": addr.get("address_line2") or addr.get("addressLine2"),
                "city": addr.get("city"),
                "state": addr.get("state"),
                "zipCode": addr.get("zip_code") or addr.get("zipCode"),
                "location": loc,
            }
    if data.deliveryAddress:
        return _coerce_address(data.deliveryAddress)
    return {}


def _stringify_request(r: dict) -> dict:
    def convert(value):
        if isinstance(value, ObjectId):
            return str(value)
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, dict):
            return {key: convert(item) for key, item in value.items()}
        if isinstance(value, list):
            return [convert(item) for item in value]
        return value

    r = convert(dict(r))
    r["id"] = str(r.get("_id") or "")
    r["buyerUserId"] = str(r.get("buyerUserId") or "")
    # The customer OTP is returned only by the authenticated buyer tracking
    # endpoint; never expose it through farmer request lists or admin summaries.
    r.pop("eventDeliveryVerificationCode", None)
    if r.get("deliveryAddressId"):
        r["deliveryAddressId"] = str(r["deliveryAddressId"])
    return r


async def _stringify_offer(o: dict) -> dict:
    o["id"] = str(o["_id"])
    o["requestId"] = str(o.get("requestId"))
    o["farmerId"] = str(o.get("farmerId"))
    farmer = await farmer_repository.find_one({"userId": ObjectId(o["farmerId"])})
    o["farmerInfo"] = {
        "farmName": (farmer or {}).get("farmName"),
        "rating": (farmer or {}).get("rating"),
        "city": (farmer or {}).get("farmCity") or (farmer or {}).get("city"),
        "isVerified": bool((farmer or {}).get("isVerified")),
    }
    return o


async def _stringify_order(o: dict) -> dict:
    o["id"] = str(o["_id"])
    o["requestId"] = str(o.get("requestId"))
    o["buyerUserId"] = str(o.get("buyerUserId"))
    o["farmerId"] = str(o.get("farmerId"))
    farmer = await farmer_repository.find_one({"userId": ObjectId(o["farmerId"])})
    o["farmerInfo"] = {"farmName": (farmer or {}).get("farmName"), "rating": (farmer or {}).get("rating")}
    return o


# ================== REQUESTS ==================

@router.post("/requests")
async def create_request(
    data: BulkRequestCreate,
    current_user: dict = Depends(get_current_user),
):
    """Publish a bulk / event purchase request (Customer or Business)."""
    role = current_user.get("role")
    if role not in ("customer", "business"):
        raise HTTPException(status_code=403, detail="Only customers and business accounts can create requests")
    if data.purchaseMode == "family_weekly":
        raise HTTPException(
            status_code=400,
            detail="Weekly baskets are recurring subscriptions. Create them from Farm Basket Subscriptions.",
        )

    buyer_category = (data.buyerCategory or ("business" if role == "business" else "event_organizer")).strip().lower()
    allowed_buyer_categories = {"individual", "event_organizer", "business", "institution"}
    if buyer_category not in allowed_buyer_categories:
        raise HTTPException(status_code=400, detail="buyerCategory must be individual, event_organizer, business, or institution")
    if role == "business":
        buyer_category = "business"
    buyer_type = "business" if buyer_category == "business" else "customer"
    request_type = "bulk_event" if (data.purchaseMode or "event") == "family_weekly" else ("b2b" if buyer_category in ("business", "institution") or role == "business" else (data.requestType or "bulk_event"))
    if request_type not in ("bulk_event", "b2b"):
        raise HTTPException(status_code=400, detail="requestType must be bulk_event or b2b")
    if buyer_category in ("business", "institution") and not data.organizationName and role == "business":
        data.organizationName = current_user.get("businessName") or current_user.get("companyName") or current_user.get("firstName")
    if buyer_category in ("business", "institution") and not (data.organizationName or "").strip():
        raise HTTPException(status_code=400, detail="Organization name is required for business and institutional bulk orders")

    delivery_address = await _resolve_delivery_address(str(current_user["_id"]), data)
    if not delivery_address.get("addressLine1") and not data.deliveryCity:
        raise HTTPException(status_code=400, detail="A delivery location (address or city) is required")

    req = {
        "buyerType": buyer_type,
        "buyerCategory": buyer_category,
        "organizationName": (data.organizationName or "").strip() or None,
        "organizationType": (data.organizationType or "").strip() or None,
        "requestType": request_type,
        "buyerUserId": ObjectId(current_user["_id"]),
        "buyerName": _buyer_label(current_user),
        "purpose": data.purpose.strip(),
        "eventDate": data.eventDate,
        "guestCount": data.guestCount,
        "familySize": data.familySize if (data.purchaseMode or "event") == "family_weekly" else None,
        "deliveryDay": data.deliveryDay if (data.purchaseMode or "event") == "family_weekly" else None,
        "purchaseMode": data.purchaseMode or "event",
        "isManualWeeklyFamilyBasket": (data.purchaseMode or "event") == "family_weekly",
        "requestedDeliveryDate": data.requestedDeliveryDate,
        "requestedDeliveryTime": data.requestedDeliveryTime,
        "deliveryCity": data.deliveryCity,
        "deliveryAddress": delivery_address,
        "items": [i.model_dump() for i in data.items],
        "budget": data.budget,
        "notes": data.notes,
        "requestNumber": BulkOrderService.request_number(),
        "status": REQUEST_OPEN,
    }
    req_id = await request_repo.create(req)
    if not req_id:
        raise HTTPException(status_code=400, detail="Failed to create request")
    req["_id"] = ObjectId(req_id)

    return {
        "success": True,
        "data": _stringify_request(req),
        "message": "Request published; farmers can now submit offers",
    }


@router.get("/requests")
async def list_requests(
    scope: str = Query("mine", description="mine | open"),
    status: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
):
    """List purchase requests. Buyers see their own; farmers see open, matched ones."""
    role = current_user.get("role")

    if role in ("customer", "business"):
        match = {"buyerUserId": ObjectId(current_user["_id"]), "deletedAt": None}
        if status and status != "all":
            match["status"] = status
    elif role == "farmer":
        if scope == "mine":
            offered = await offer_repo.find_many({"farmerId": ObjectId(current_user["_id"]), "deletedAt": None}, limit=limit)
            ids = [o.get("requestId") for o in offered]
            match = {"_id": {"$in": ids}, "deletedAt": None} if ids else {"_id": {"$in": []}}
        else:
            match = {"status": {"$in": [REQUEST_OPEN, REQUEST_OFFERS]}, "deletedAt": None}
            # Planned event RFQs are only visible to farmers selected by smart sourcing.
            # Only planned events are quote-driven. Urgent events and weekly
            # family baskets are smart-sourced directly and must never appear in
            # the farmer RFQ inbox.
            farmer_id = ObjectId(current_user["_id"])
            match["$or"] = [
                {"requestType": {"$nin": ["bulk_event", "b2b"]}},
                {"requestType": "b2b", "eventFulfillmentMode": {"$exists": False}},
                {"requestType": {"$in": ["bulk_event", "b2b"]}, "eventFulfillmentMode": "planned", "rfqFarmerIds": farmer_id},
                {"requestType": {"$in": ["bulk_event", "b2b"]}, "eventFulfillmentMode": "planned", "rfqFarmerIds": str(current_user["_id"])},
            ]
    elif role in ("admin", "super_admin"):
        match = {"deletedAt": None}
        if status and status != "all":
            match["status"] = status
    else:
        raise HTTPException(status_code=403, detail="Not allowed to browse requests")

    requests = await request_repo.find_many(match, sort=[("createdAt", -1)], limit=limit)
    results = []
    for r in requests:
        r = _stringify_request(r)
        if role == "farmer":
            m = await BulkOrderService.match_request_for_farmer(r, str(current_user["_id"]))
            if scope == "mine":
                r["myMatch"] = m
            else:
                if not m["canSupply"]:
                    continue
                r["matchInfo"] = m
            my_offer = await offer_repo.find_one({
                "requestId": ObjectId(r["id"]),
                "farmerId": ObjectId(current_user["_id"]),
                "deletedAt": None,
            })
            r["myOfferStatus"] = (my_offer or {}).get("status")
            r["myOfferId"] = str(my_offer["_id"]) if my_offer else None
        r["offerCount"] = await offer_repo.count({"requestId": ObjectId(r["id"]), "deletedAt": None})
        results.append(r)

    return {"success": True, "data": {"requests": results, "count": len(results)}}


@router.get("/requests/{request_id}")
async def get_request(
    request_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Request detail with offers (buyer also gets the AI recommendation)."""
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Request not found")

    role = current_user.get("role")
    is_buyer = str(request.get("buyerUserId")) == str(current_user["_id"])
    is_farmer = role == "farmer"
    is_admin = role in ("admin", "super_admin")
    if not (is_buyer or is_farmer or is_admin):
        raise HTTPException(status_code=403, detail="Not allowed to view this request")

    request = _stringify_request(request)

    offers = await offer_repo.find_many(
        {"requestId": ObjectId(request_id), "deletedAt": None},
        sort=[("createdAt", -1)],
    )
    enriched = []
    for o in offers:
        enriched.append(await _stringify_offer(o))
    request["offers"] = enriched

    if is_buyer or is_admin:
        request["recommendation"] = await BulkOrderService.recommend(request, enriched)
    if is_farmer:
        request["matchInfo"] = await BulkOrderService.match_request_for_farmer(request, str(current_user["_id"]))

    return {"success": True, "data": request}


@router.post("/requests/{request_id}/cancel")
async def cancel_request(
    request_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Buyer cancels their open request."""
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Request not found")
    if str(request.get("buyerUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="Not your request")
    if request.get("status") == REQUEST_AWARDED:
        raise HTTPException(status_code=400, detail="Awarded requests cannot be cancelled")

    await request_repo.update({"_id": request["_id"]}, {"status": REQUEST_CANCELLED})
    await offer_repo.collection.update_many(
        {"requestId": request["_id"], "status": OFFER_PENDING},
        {"$set": {"status": OFFER_DECLINED, "updatedAt": datetime.utcnow()}},
    )
    return {"success": True, "data": {"id": request_id}, "message": "Request cancelled"}


# ================== OFFERS ==================

@router.post("/requests/{request_id}/offers")
async def submit_offer(
    request_id: str,
    data: BulkOfferCreate,
    current_user: dict = Depends(get_current_user),
):
    """Submit a supply offer against a request (Farmer)."""
    if current_user.get("role") != "farmer":
        raise HTTPException(status_code=403, detail="Only farmers can submit offers")

    farmer = await farmer_repository.find_one({"userId": ObjectId(current_user["_id"])})
    if farmer and farmer.get("isVerified") is False:
        raise HTTPException(status_code=403, detail="Your farmer account must be verified to submit offers")

    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Request not found")
    if request.get("status") not in (REQUEST_OPEN, REQUEST_OFFERS):
        raise HTTPException(status_code=400, detail="This request is no longer accepting offers")

    if request.get("requestType") in ("bulk_event", "b2b") and str(request.get("eventFulfillmentMode") or "").startswith("urgent"):
        raise HTTPException(status_code=400, detail="This request uses urgent smart sourcing; farmer quotes are not required")

    if request.get("requestType") == "bulk_event":
        if request.get("purchaseMode") == "family_weekly":
            raise HTTPException(status_code=400, detail="Weekly family baskets use smart sourcing and do not accept farmer quotes")
        if request.get("eventFulfillmentMode") != "planned":
            raise HTTPException(status_code=400, detail="This event is using urgent smart sourcing; quotes are not required")
        allowed_farmer_ids = {str(x) for x in (request.get("rfqFarmerIds") or [])}
        if allowed_farmer_ids and str(current_user["_id"]) not in allowed_farmer_ids:
            raise HTTPException(status_code=403, detail="This planned RFQ was not sent to your farm")

    existing = await offer_repo.find_one({
        "requestId": ObjectId(request_id),
        "farmerId": ObjectId(current_user["_id"]),
        "status": {"$ne": OFFER_DECLINED},
        "deletedAt": None,
    })
    if existing:
        raise HTTPException(status_code=400, detail="You already have an offer on this request")

    request_items = {item.get("name", "").strip().lower(): float(item.get("quantityKg") or 0) for item in request.get("items", [])}
    normalized = []
    for item in data.items:
        key = item.name.strip().lower()
        if key not in request_items:
            raise HTTPException(status_code=400, detail=f"'{item.name}' is not in the request")
        normalized.append({
            "name": item.name.strip(),
            "quantityKg": item.quantityKg,
            "pricePerKg": item.pricePerKg,
        })

    # Planned event RFQs are product-wise: a farmer quotes only the product(s)
    # they were smart-sourced for, and the quoted quantity must exist in their
    # current inventory. This prevents a farmer from claiming unrelated event
    # lines and keeps one parent event split into clean farmer fulfillments.
    if request.get("eventFulfillmentMode") == "planned":
        distinct_keys = {BulkOrderService._normalize(i["name"]) for i in normalized}
        if len(distinct_keys) > 1:
            raise HTTPException(status_code=400, detail="For planned event RFQs, each farmer should quote one product line")
        farmer_products = await product_repository.get_by_farmer(str(current_user["_id"]), limit=500)
        for quoted in normalized:
            qkey = BulkOrderService._normalize(quoted["name"])
            matched = next(
                (
                    p for p in farmer_products
                    if BulkOrderService._normalize(p.get("name")) == qkey
                    or qkey in BulkOrderService._normalize(p.get("name"))
                    or BulkOrderService._normalize(p.get("name")) in qkey
                ),
                None,
            )
            if not matched:
                raise HTTPException(status_code=400, detail=f"You do not currently supply {quoted['name']}")
            available = float(await InventoryService.get_available_stock(str(matched["_id"])))
            if available + 1e-6 < float(quoted["quantityKg"]):
                raise HTTPException(
                    status_code=409,
                    detail=f"Only {available:g} kg of {quoted['name']} is currently available",
                )

    total_price = sum(float(i["quantityKg"]) * float(i["pricePerKg"]) for i in normalized)
    covered = sum(request_items.get(i["name"].lower(), 0) for i in normalized)
    total_qty = sum(request_items.values())
    coverage = (covered / total_qty * 100.0) if total_qty else 0.0

    offer = {
        "requestId": ObjectId(request_id),
        "buyerUserId": request.get("buyerUserId"),
        "farmerId": ObjectId(current_user["_id"]),
        "items": normalized,
        "deliveryAvailable": bool(data.deliveryAvailable),
        "deliveryNote": data.deliveryNote,
        "totalPrice": round(total_price, 2),
        "coveragePercent": round(coverage, 1),
        "status": OFFER_PENDING,
    }
    offer_id = await offer_repo.create(offer)
    if not offer_id:
        raise HTTPException(status_code=400, detail="Failed to submit offer")
    offer["_id"] = ObjectId(offer_id)

    await request_repo.update({"_id": request["_id"]}, {"status": REQUEST_OFFERS})
    await NotificationService.create_in_app_notification(
        str(request.get("buyerUserId")),
        NotificationType.PROMOTION,
        "New offer on your bulk request 🎉",
        f"{(farmer or {}).get('farmName') or 'A farmer'} offered an estimate of Rs {offer['totalPrice']:.0f} for {request.get('requestNumber')}.",
        {"requestId": request_id, "offerId": str(offer_id), "type": "bulk"},
        NotificationPriority.HIGH,
    )

    return {
        "success": True,
        "data": await _stringify_offer(offer),
        "message": "Offer submitted",
    }


@router.get("/requests/{request_id}/offers")
async def list_offers(
    request_id: str,
    current_user: dict = Depends(get_current_user),
):
    """List offers on a request (its buyer, or farmers, or admins)."""
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Request not found")
    can_view = (
        current_user.get("role") in ("admin", "super_admin")
        or str(request.get("buyerUserId")) == str(current_user["_id"])
        or current_user.get("role") == "farmer"
    )
    if not can_view:
        raise HTTPException(status_code=403, detail="Not allowed to view offers")

    offers = await offer_repo.find_many({"requestId": ObjectId(request_id), "deletedAt": None}, sort=[("createdAt", -1)])
    results = [await _stringify_offer(o) for o in offers]
    return {"success": True, "data": {"offers": results, "count": len(results)}}


# ================== ACCEPT -> ORDER (supports split) ==================

@router.post("/offers/{offer_id}/accept")
async def accept_offer(
    offer_id: str,
    data: OfferAccept = Body(default=OfferAccept()),
    current_user: dict = Depends(get_current_user),
):
    """Buyer accepts a farmer offer, creating a bulk order. Split supported: multiple offers on the same request can be accepted (coverage accumulates until the request is awarded)."""
    role = current_user.get("role")
    if role not in ("customer", "business"):
        raise HTTPException(status_code=403, detail="Only buyers can accept offers")

    offer = await offer_repo.find_one({"_id": ObjectId(offer_id), "deletedAt": None})
    if not offer:
        raise HTTPException(status_code=404, detail="Offer not found")
    request = await request_repo.find_one({"_id": offer.get("requestId"), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Request not found")
    if str(request.get("buyerUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="Not your request")
    if request.get("status") == REQUEST_CANCELLED:
        raise HTTPException(status_code=400, detail="Request was cancelled")
    if offer.get("status") != OFFER_PENDING:
        raise HTTPException(status_code=400, detail="Offer is no longer pending")

    await offer_repo.update({"_id": offer["_id"]}, {"status": OFFER_ACCEPTED, "acceptedAt": datetime.utcnow()})

    total_amount = float(offer.get("totalPrice") or 0)
    delivery_charge = 0.0
    delivery_details = None
    delivery_method = (data.deliveryMethod or "farmer_delivery").lower()
    if delivery_method not in ("farm_pickup", "buyer_pickup"):
        # Bulk / event delivery pricing: vehicle base + distance + weight/load.
        from app.services.delivery_fee_service import delivery_fee_service
        from app.services.order_service import geocode_address

        weight_kg = sum(float(i.get("quantityKg") or 0) for i in offer.get("items", []))
        farmer_profile = await farmer_repository.find_one({"userId": ObjectId(offer.get("farmerId"))})
        origin = None
        farm_loc = (farmer_profile or {}).get("farmLocation") or (farmer_profile or {}).get("location")
        if farm_loc:
            origin = farm_loc
        elif (farmer_profile or {}).get("farmAddress"):
            try:
                origin = await geocode_address({
                    "address_line1": farmer_profile.get("farmAddress") or "",
                    "city": farmer_profile.get("farmCity") or "",
                    "country": "India",
                })
            except Exception:
                origin = None

        dest = (request.get("deliveryAddress") or {}).get("location")
        if not dest:
            addr = request.get("deliveryAddress") or {}
            try:
                dest = await geocode_address({
                    "address_line1": addr.get("addressLine1") or addr.get("address_line1") or "",
                    "address_line2": addr.get("addressLine2") or "",
                    "city": addr.get("city") or request.get("deliveryCity") or "",
                    "state": addr.get("state") or "",
                    "zip_code": addr.get("zipCode") or addr.get("zip_code") or "",
                    "country": addr.get("country") or "India",
                })
            except Exception:
                dest = None

        quote = await delivery_fee_service.calculate_delivery_fee(
            from_location=origin,
            to_location=dest,
            weight_kg=weight_kg,
            method="bulk",
        )
        delivery_charge = quote["fee"]
        delivery_details = {
            "method": "bulk",
            "distanceKm": quote["distanceKm"],
            "weightKg": quote["weightKg"],
            "baseFee": quote["baseFee"],
            "distanceFee": quote["distanceFee"],
            "weightFee": quote["weightFee"],
            "minimumApplied": quote["minimumApplied"],
            "fee": quote["fee"],
            "freeDelivery": quote["freeDelivery"],
            "subsidy": quote["subsidy"],
            "distanceAvailable": quote["distanceAvailable"],
        }
        total_amount = round(total_amount + delivery_charge, 2)

    order = {
        "requestId": offer.get("requestId"),
        "requestNumber": request.get("requestNumber"),
        "orderNumber": BulkOrderService.order_number(),
        "buyerUserId": request.get("buyerUserId"),
        "buyerType": request.get("buyerType"),
        "buyerName": request.get("buyerName"),
        "farmerId": offer.get("farmerId"),
        "items": offer.get("items", []),
        "totalAmount": total_amount,
        "deliveryCharge": delivery_charge,
        "deliveryDetails": delivery_details,
        "deliveryMethod": data.deliveryMethod,
        "paymentMethod": data.paymentMethod,
        "purpose": request.get("purpose"),
        "eventDate": request.get("eventDate"),
        "requestedDeliveryDate": request.get("requestedDeliveryDate"),
        "requestedDeliveryTime": request.get("requestedDeliveryTime"),
        "deliveryAddress": request.get("deliveryAddress"),
        "status": ORDER_CONFIRMED,
        "statusHistory": [{"status": ORDER_CONFIRMED, "at": datetime.utcnow()}],
    }
    order_id = await order_repo.create(order)
    order["_id"] = ObjectId(order_id)

    # Accumulate coverage across accepted offers; award when fully covered.
    accepted = await offer_repo.find_many({
        "requestId": offer.get("requestId"),
        "status": OFFER_ACCEPTED,
        "deletedAt": None,
    })
    request_items = {item.get("name", "").strip().lower(): float(item.get("quantityKg") or 0) for item in request.get("items", [])}
    covered = sum(
        float(i["quantityKg"])
        for o in accepted
        for i in o.get("items", [])
        if i.get("name", "").strip().lower() in request_items
    )
    total_qty = sum(request_items.values())
    fully_covered = total_qty > 0 and covered >= total_qty

    if fully_covered:
        await request_repo.update({"_id": request["_id"]}, {"status": REQUEST_AWARDED})
        await offer_repo.collection.update_many(
            {"requestId": offer.get("requestId"), "status": OFFER_PENDING},
            {"$set": {"status": OFFER_DECLINED, "updatedAt": datetime.utcnow()}},
        )

    await NotificationService.create_in_app_notification(
        str(offer.get("farmerId")),
        NotificationType.ORDER,
        "Your offer was accepted! 🎉",
        f"Offer accepted for {request.get('requestNumber')}. Deliver {offer.get('coveragePercent', 0)}% of the requested quantity.",
        {"requestId": str(request["_id"]), "orderId": order_id, "type": "bulk"},
        NotificationPriority.HIGH,
    )

    return {
        "success": True,
        "data": {"order": await _stringify_order(order), "offerId": offer_id, "requestStatus": request.get("status")},
        "message": "Offer accepted; bulk order created",
    }


# ================== ORDERS ==================

@router.get("/orders")
async def list_bulk_orders(current_user: dict = Depends(get_current_user)):
    """List bulk orders for the current buyer or farmer."""
    role = current_user.get("role")
    if role in ("customer", "business"):
        match = {"buyerUserId": ObjectId(current_user["_id"]), "deletedAt": None}
    elif role == "farmer":
        match = {"farmerId": ObjectId(current_user["_id"]), "deletedAt": None}
    elif role in ("admin", "super_admin"):
        match = {"deletedAt": None}
    else:
        raise HTTPException(status_code=403, detail="Only buyers and farmers can view bulk orders")

    orders = await order_repo.find_many(match, sort=[("createdAt", -1)], limit=200)
    results = [await _stringify_order(o) for o in orders]
    return {"success": True, "data": {"orders": results, "count": len(results)}}


@router.put("/orders/{order_id}/status")
async def update_order_status(
    order_id: str,
    data: BulkOrderStatusUpdate,
    current_user: dict = Depends(get_current_user),
):
    """Advance a bulk order status. Farmers move it along the delivery pipeline; buyers can cancel while confirmed."""
    order = await order_repo.find_one({"_id": ObjectId(order_id), "deletedAt": None})
    if not order:
        raise HTTPException(status_code=404, detail="Bulk order not found")

    role = current_user.get("role")
    is_farmer = role == "farmer" and str(order.get("farmerId")) == str(current_user["_id"])
    is_buyer = role in ("customer", "business") and str(order.get("buyerUserId")) == str(current_user["_id"])
    is_admin = role in ("admin", "super_admin")
    if not (is_farmer or is_buyer or is_admin):
        raise HTTPException(status_code=403, detail="Not allowed to update this order")

    new_status = data.status
    current_status = order.get("status", ORDER_CONFIRMED)

    if new_status == ORDER_CANCELLED and current_status == ORDER_CONFIRMED and (is_buyer or is_admin):
        pass
    elif new_status == ORDER_DELIVERED and (is_farmer or is_admin):
        if new_status not in VALID_ORDER_FLOW:
            raise HTTPException(status_code=400, detail="Invalid status")
    elif is_farmer or is_admin:
        if new_status not in VALID_ORDER_FLOW:
            raise HTTPException(status_code=400, detail="Invalid status")
        try:
            current_idx = VALID_ORDER_FLOW.index(current_status)
            new_idx = VALID_ORDER_FLOW.index(new_status)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid status")
        if new_idx <= current_idx:
            raise HTTPException(status_code=400, detail="Cannot move the order backwards")
    else:
        raise HTTPException(status_code=403, detail="Not allowed to make this status change")

    history = list(order.get("statusHistory") or [])
    history.append({"status": new_status, "at": datetime.utcnow()})
    await order_repo.update({"_id": order["_id"]}, {"status": new_status, "statusHistory": history})
    order["status"] = new_status
    order["statusHistory"] = history

    return {
        "success": True,
        "data": await _stringify_order(order),
        "message": f"Bulk order status updated to {new_status}",
    }


# ================== EVENT SMART SOURCING ==================

event_fulfillment_repo = BaseRepository("event_fulfillments")


async def _find_event_consolidation_warehouse(request: dict) -> Optional[dict]:
    """Resolve the consolidation warehouse for an event delivery destination."""
    address = request.get("deliveryAddress") or {}
    destination = address.get("location") or {}
    if isinstance(destination, dict) and destination.get("coordinates"):
        selected = await WarehouseService.find_best_warehouse(destination, required_capacity=0)
        if selected:
            return selected

    active = await warehouse_repository.get_all_warehouses(is_active=True, limit=500)
    active = [
        w for w in active
        if w.get("deletedAt") is None
        and w.get("isActive", True) is not False
        and isinstance(w.get("location"), dict)
        and w.get("location", {}).get("coordinates")
    ]
    if not active:
        return None

    city = str(address.get("city") or request.get("deliveryCity") or "").strip().casefold()
    state = str(address.get("state") or "").strip().casefold()
    if city or state:
        for warehouse in active:
            warehouse_address = warehouse.get("address") or {}
            areas = warehouse.get("serviceAreas") or []
            searchable = [
                str(warehouse.get("name") or ""),
                str(warehouse.get("warehouseName") or ""),
                str(warehouse_address.get("city") or ""),
                str(warehouse_address.get("district") or ""),
                str(warehouse_address.get("state") or ""),
            ]
            for area in areas:
                if isinstance(area, dict):
                    searchable.extend(str(area.get(k) or "") for k in ("city", "district", "state", "name", "pincode", "zipCode"))
                else:
                    searchable.append(str(area))
            searchable_text = " ".join(searchable).casefold()
            if (city and city in searchable_text) or (state and state in searchable_text):
                return warehouse

    # Legacy address metadata can be incomplete. Do not fail solely because
    # the destination cannot be geocoded; use a configured active warehouse.
    return active[0]


class EventSourceConfirm(BaseModel):
    allocations: List[dict] = Field(..., min_length=1)


class EventFulfillmentStatusUpdate(BaseModel):
    status: str
    packedQuantityKg: Optional[float] = Field(None, gt=0)
    qualityCheck: Optional[str] = None
    qualityNotes: Optional[str] = None
    qualityChecklist: Optional[dict] = None


def _event_deadline(request: dict) -> Optional[datetime]:
    """Return the requested delivery deadline using the delivery date + first time in the slot.
    
    The UI stores delivery slots such as "6:00 AM – 9:00 AM". We use the
    beginning of the slot because sourcing must be ready before delivery starts.
    """
    raw_date = request.get("requestedDeliveryDate") or request.get("eventDate")
    if not raw_date:
        return None
    try:
        date_text = str(raw_date).strip()[:10]
        time_text = str(request.get("requestedDeliveryTime") or "").strip()
        if time_text:
            import re
            match = re.search(r"(\\d{1,2}:\\d{2})\\s*(AM|PM)", time_text, re.IGNORECASE)
            if match:
                parsed = datetime.strptime(
                    f"{date_text} {match.group(1)} {match.group(2).upper()}",
                    "%Y-%m-%d %I:%M %p",
                )
                return parsed
        return datetime.fromisoformat(date_text)
    except Exception:
        return None


def _event_location(request: dict):
    return ((request.get("deliveryAddress") or {}).get("location"))


def _distance_for_farmer(request: dict, farmer: dict) -> float:
    dest = _event_location(request)
    origin = (farmer or {}).get("farmLocation") or (farmer or {}).get("location")
    try:
        dc = (dest or {}).get("coordinates")
        oc = (origin or {}).get("coordinates")
        if dc and oc and len(dc) >= 2 and len(oc) >= 2:
            return round(BulkOrderService.haversine_km(dc[1], dc[0], oc[1], oc[0]), 1)
    except Exception:
        pass
    return 999.0


async def _event_candidates(request: dict) -> dict:
    """Build a product-by-product sourcing plan, optionally retaining prior weekly farmers."""
    farmers = await farmer_repository.find_many({"deletedAt": None}, limit=1000)

    prefer_same_farmers = bool(request.get("preferSameFarmers"))
    previous_farmers_by_product = {}
    previous_request = None
    if (
        prefer_same_farmers
        and request.get("isRecurringBasketOrder")
        and request.get("subscriptionId")
    ):
        try:
            bulk_requests = MongoDB.get_collection("bulk_requests")
            previous_query = {
                "subscriptionId": request.get("subscriptionId"),
                "isRecurringBasketOrder": True,
                "eventSourcingStatus": "confirmed",
            }
            current_delivery_date = request.get("subscriptionDeliveryDate")
            if current_delivery_date:
                previous_query["subscriptionDeliveryDate"] = {"$lt": current_delivery_date}
            previous_request = await bulk_requests.find_one(
                previous_query,
                sort=[("subscriptionDeliveryDate", -1)],
            )
            if previous_request:
                previous_rows = await event_fulfillment_repo.find_many({
                    "requestId": previous_request["_id"],
                    "deletedAt": None,
                }, limit=500)
                for previous_row in previous_rows:
                    if str(previous_row.get("status") or "") in ("cancelled", "warehouse_rejected"):
                        continue
                    product_key = BulkOrderService._normalize(previous_row.get("productName"))
                    farmer_id = str(previous_row.get("farmerId") or "")
                    if product_key and farmer_id:
                        previous_farmers_by_product.setdefault(product_key, set()).add(farmer_id)
        except Exception as exc:
            logger.warning(
                "Could not load previous weekly basket farmer preferences for request %s: %s",
                request.get("requestNumber") or request.get("_id"),
                exc,
            )
            previous_farmers_by_product = {}

    deadline = _event_deadline(request)
    hours_left = None
    if deadline:
        hours_left = round((deadline - datetime.utcnow()).total_seconds() / 3600, 1)
    urgent = hours_left is not None and hours_left <= 24

    plan = []
    missing = []

    for requested in request.get("items", []):
        required = float(requested.get("quantityKg") or 0)
        name = BulkOrderService._normalize(requested.get("name"))
        candidates = []

        for farmer in farmers:
            farmer_id = farmer.get("userId")
            if not farmer_id:
                continue
            products = await product_repository.get_by_farmer(str(farmer_id), limit=500)
            for product in products:
                product_name = BulkOrderService._normalize(product.get("name"))
                if product_name != name and name not in product_name and product_name not in name:
                    continue
                try:
                    available = float(await InventoryService.get_available_stock(str(product["_id"])))
                except Exception:
                    available = 0.0
                if available <= 0:
                    continue

                distance = _distance_for_farmer(request, farmer)
                coverage = min(available, required) / required * 100 if required else 0
                rating = float(farmer.get("rating") or 0)
                distance_score = max(0.0, 100.0 - min(distance, 100.0))
                if urgent:
                    score = distance_score * 0.55 + min(coverage, 100.0) * 0.30 + (rating / 5.0) * 100 * 0.15
                else:
                    score = distance_score * 0.35 + min(coverage, 100.0) * 0.35 + (rating / 5.0) * 100 * 0.20 + (100.0 if available >= required else 50.0) * 0.10

                preferred_from_previous_week = str(farmer_id) in previous_farmers_by_product.get(name, set())
                candidates.append({
                    "farmerId": str(farmer_id),
                    "farmName": farmer.get("farmName") or farmer.get("name") or "Farmer",
                    "productId": str(product["_id"]),
                    "productName": product.get("name"),
                    "availableKg": round(available, 2),
                    "distanceKm": distance,
                    "rating": rating,
                    "score": round(score, 1),
                    "preferredFromPreviousWeek": preferred_from_previous_week,
                })

        # Previous confirmed suppliers are tried first when they still have
        # matching live stock. Other eligible farmers automatically cover any
        # remaining quantity.
        candidates.sort(
            key=lambda x: (bool(x.get("preferredFromPreviousWeek")), x["score"], -x["distanceKm"]),
            reverse=True,
        )
        remaining = required
        selected = []
        for candidate in candidates:
            if remaining <= 0:
                break
            qty = min(remaining, candidate["availableKg"])
            if qty <= 0:
                continue
            selected.append({
                **candidate,
                "quantityKg": round(qty, 2),
            })
            remaining -= qty

        plan.append({
            "productName": requested.get("name"),
            "requiredKg": required,
            "selectedKg": round(required - remaining, 2),
            "shortageKg": round(max(0.0, remaining), 2),
            "allocations": selected,
            "candidates": candidates[:10],
        })
        if remaining > 0:
            missing.append({
                "productName": requested.get("name"),
                "requiredKg": required,
                "availableKg": round(required - remaining, 2),
                "shortageKg": round(remaining, 2),
            })

    preferred_farmer_count = len({
        farmer_id
        for farmer_ids in previous_farmers_by_product.values()
        for farmer_id in farmer_ids
    })
    return {
        "urgent": urgent,
        "hoursUntilDelivery": hours_left,
        "searchStrategy": "same_farmers_first" if prefer_same_farmers else ("nearby_first" if urgent else "balanced"),
        "preferSameFarmers": prefer_same_farmers,
        "previousCycleFound": previous_request is not None,
        "preferredFarmerCount": preferred_farmer_count,
        "plan": plan,
        "missing": missing,
        "canFulfill": len(missing) == 0,
    }


@router.post("/requests/{request_id}/smart-source")
async def smart_source_event(
    request_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Find nearby live inventory and split an event requirement across farmers."""
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Event request not found")
    if str(request.get("buyerUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="Not your event request")
    if request.get("requestType") not in ("bulk_event", "b2b") or request.get("purchaseMode") not in ("event", "family_weekly"):
        raise HTTPException(status_code=400, detail="Smart sourcing is only available for supported bulk, event, business, and weekly family requests")

    # City/address-only event requests are geocoded once so nearby sourcing still
    # works when the customer did not provide GPS coordinates.
    destination = _event_location(request)
    if not destination:
        try:
            from app.services.order_service import geocode_address
            addr = request.get("deliveryAddress") or {}
            destination = await geocode_address({
                "address_line1": addr.get("addressLine1") or "",
                "address_line2": addr.get("addressLine2") or "",
                "city": addr.get("city") or request.get("deliveryCity") or "",
                "state": addr.get("state") or "",
                "zip_code": addr.get("zipCode") or "",
                "country": "India",
            })
            if destination:
                await request_repo.update({"_id": request["_id"]}, {
                    "deliveryAddress": {**addr, "location": destination},
                    "updatedAt": datetime.utcnow(),
                })
                request["deliveryAddress"] = {**addr, "location": destination}
        except Exception:
            pass

    sourcing = await _event_candidates(request)
    if request.get("purchaseMode") == "family_weekly":
        # Weekly baskets never enter the RFQ system. The delivery deadline
        # only changes the smart-sourcing priority:
        # <=24h = urgent weekly, >24h = planned weekly.
        mode = "urgent_weekly" if sourcing["urgent"] else "planned_weekly"
        sourcing["weeklySourcingMode"] = mode
        sourcing["sourcingMode"] = mode
    else:
        mode = "urgent_nearby" if sourcing["urgent"] else "planned"
        sourcing["sourcingMode"] = mode
    await request_repo.update(
        {"_id": request["_id"]},
        {
            "eventFulfillmentMode": mode,
            "eventSourcingPlan": sourcing,
            "eventSourcingStatus": "plan_ready",
            "eventSourcingUpdatedAt": datetime.utcnow(),
        },
    )
    return {"success": True, "data": sourcing}


@router.post("/requests/{request_id}/planned-source")
async def planned_event_source(
    request_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Run smart sourcing for a planned event and open an RFQ for the eligible farmers.
    
    No inventory is reserved at this stage. Farmers quote against the live
    requirement; reservation happens only after the buyer selects quotes.
    """
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Event request not found")
    if str(request.get("buyerUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="Not your event request")
    if request.get("requestType") not in ("bulk_event", "b2b") or request.get("purchaseMode") != "event":
        raise HTTPException(status_code=400, detail="Planned RFQ is only available for event, business, and institutional bulk orders")

    sourcing = await _event_candidates(request)
    if sourcing.get("urgent"):
        raise HTTPException(status_code=409, detail="This event is within 24 hours and must use urgent smart sourcing")

    farmer_ids = sorted({
        str(candidate.get("farmerId"))
        for row in sourcing.get("plan", [])
        for candidate in (row.get("candidates") or [])
        if candidate.get("farmerId")
    })
    if not farmer_ids:
        raise HTTPException(status_code=409, detail="No eligible farmers with live inventory were found")

    rfq_object_ids = []
    for farmer_id in farmer_ids:
        try:
            rfq_object_ids.append(ObjectId(farmer_id))
        except Exception:
            continue

    sourcing["sourcingMode"] = "planned_rfq"
    sourcing["eligibleFarmerIds"] = farmer_ids

    await request_repo.update(
        {"_id": request["_id"]},
        {
            "eventFulfillmentMode": "planned",
            "eventSourcingPlan": sourcing,
            "eventSourcingStatus": "rfq_open",
            "eventSourcingUpdatedAt": datetime.utcnow(),
            "rfqFarmerIds": rfq_object_ids,
            "rfqOpenedAt": datetime.utcnow(),
        },
    )

    for farmer_id in farmer_ids:
        try:
            await NotificationService.create_in_app_notification(
                farmer_id,
                NotificationType.PROMOTION,
                "New planned event RFQ",
                f"{request.get('requestNumber')} needs {len(request.get('items') or [])} product line(s) for {request.get('requestedDeliveryDate')}. Submit your price, quantity and delivery availability.",
                {"requestId": request_id, "type": "planned_event_rfq"},
                NotificationPriority.HIGH,
            )
        except Exception:
            continue

    return {
        "success": True,
        "data": {
            **sourcing,
            "sourcingMode": "planned_rfq",
            "eligibleFarmerIds": farmer_ids,
            "message": "RFQ opened for smart-sourced eligible farmers",
        },
    }


@router.post("/requests/{request_id}/planned-confirm")
async def planned_event_confirm(
    request_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    """Confirm selected planned-event quotes, validate live stock, reserve it atomically, and create product-wise fulfillments."""
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Event request not found")
    if str(request.get("buyerUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="Not your event request")
    if request.get("eventSourcingStatus") in ("confirmed", "cancelled"):
        raise HTTPException(status_code=400, detail="Event sourcing is already finalized")
    if request.get("eventFulfillmentMode") != "planned":
        raise HTTPException(status_code=400, detail="This event is not using planned sourcing")

    offer_ids = [str(x) for x in (data.get("offerIds") or []) if x]
    if not offer_ids:
        raise HTTPException(status_code=400, detail="Select at least one farmer quote")

    offers = []
    for offer_id in offer_ids:
        try:
            oid = ObjectId(offer_id)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid quote selection")
        offer = await offer_repo.find_one({"_id": oid, "requestId": request["_id"], "deletedAt": None})
        if not offer or offer.get("status") != OFFER_PENDING:
            raise HTTPException(status_code=400, detail="One or more selected quotes are no longer available")
        offers.append(offer)

    required = {
        str(i.get("name")).strip().lower(): float(i.get("quantityKg") or 0)
        for i in request.get("items", [])
    }
    covered = {name: 0.0 for name in required}
    allocations = []
    from app.repositories.inventory_repository import inventory_repository

    for offer in offers:
        farmer_id = str(offer.get("farmerId"))
        farmer = await farmer_repository.find_one({"userId": ObjectId(farmer_id)})
        products = await product_repository.get_by_farmer(farmer_id, limit=500)
        product_by_name = {}
        for product in products:
            key = BulkOrderService._normalize(product.get("name"))
            if key not in product_by_name:
                product_by_name[key] = product

        for quoted in offer.get("items", []):
            name = str(quoted.get("name") or "").strip()
            key = BulkOrderService._normalize(name)
            if key not in required:
                continue
            qty = float(quoted.get("quantityKg") or 0)
            remaining = required[key] - covered[key]
            if qty <= 0 or remaining <= 1e-6:
                continue
            qty = min(qty, remaining)
            product = product_by_name.get(key)
            if not product:
                # Fall back to the same fuzzy matching used by smart sourcing.
                product = next(
                    (p for p in products if key in BulkOrderService._normalize(p.get("name")) or BulkOrderService._normalize(p.get("name")) in key),
                    None,
                )
            if not product:
                raise HTTPException(status_code=409, detail=f"{name} is no longer supplied by the selected farmer")
            available = float(await InventoryService.get_available_stock(str(product["_id"])))
            if available + 1e-6 < qty:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "STOCK_SHORTAGE",
                        "productId": str(product["_id"]),
                        "productName": name,
                        "requestedQuantity": qty,
                        "availableQuantity": max(0.0, available),
                        "message": f"Only {max(0.0, available):g} kg of {name} is currently available. Please review the quantity and confirm again.",
                    },
                )
            distance = _distance_for_farmer(request, farmer or {})
            covered[key] += qty
            allocations.append({
                "offerId": offer["_id"],
                "farmerId": farmer_id,
                "productId": str(product["_id"]),
                "productName": name,
                "quantityKg": round(qty, 2),
                "farmName": (farmer or {}).get("farmName") or "Farmer",
                "distanceKm": distance,
                "pricePerKg": float(quoted.get("pricePerKg") or 0),
            })

    shortages = [
        {"productName": name, "requiredKg": qty, "selectedKg": round(covered.get(name, 0), 2), "shortageKg": round(max(0, qty - covered.get(name, 0)), 2)}
        for name, qty in required.items()
        if covered.get(name, 0) + 1e-6 < qty
    ]
    if shortages:
        raise HTTPException(status_code=400, detail={"message": "Selected quotes do not fully cover the event", "shortages": shortages})

    destination = ((request.get("deliveryAddress") or {}).get("location") or {})
    # The customer's delivery area selects the consolidation warehouse. Immediate
    # event transfers must not be blocked by a bulk storage-capacity reservation.
    event_warehouse = await _find_event_consolidation_warehouse(request)
    if not event_warehouse:
        raise HTTPException(
            status_code=409,
            detail="No active warehouse is configured. Activate at least one warehouse in Warehouse Management, add its location/service area, then retry sourcing.",
        )

    created = []
    reserved = []
    source_warehouse_ids = set()
    try:
        for allocation in allocations:
            # Reserve the customer-confirmed quote atomically against concurrent
            # normal and event checkouts. Farmer acceptance remains a separate step.
            reserved_ok = await inventory_repository.atomic_reserve(
                allocation["productId"], allocation["quantityKg"]
            )
            if not reserved_ok:
                available_now = float(await InventoryService.get_available_stock(allocation["productId"]))
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "STOCK_SHORTAGE",
                        "productId": allocation["productId"],
                        "productName": allocation["productName"],
                        "requestedQuantity": allocation["quantityKg"],
                        "availableQuantity": max(0.0, available_now),
                        "message": f"Only {max(0.0, available_now):g} kg of {allocation['productName']} is currently available. Please review the quantity and confirm again.",
                    },
                )
            reserved.append(allocation)
            required_qty = required[BulkOrderService._normalize(allocation["productName"])]
            farmer_doc = await farmer_repository.find_one({"userId": ObjectId(allocation["farmerId"])})
            farm_location = (farmer_doc or {}).get("farmLocation") or (farmer_doc or {}).get("location") or {}
            farm_coordinates = farm_location.get("coordinates") if isinstance(farm_location, dict) else None
            source_warehouse = await WarehouseService.find_best_warehouse(farm_location) if farm_coordinates and len(farm_coordinates) >= 2 else None
            source_warehouse = source_warehouse or event_warehouse
            source_warehouse_id = source_warehouse["_id"]
            source_warehouse_ids.add(str(source_warehouse_id))
            fulfillment = {
                "requestId": request["_id"],
                "requestNumber": request.get("requestNumber"),
                "buyerUserId": request.get("buyerUserId"),
                "warehouseId": source_warehouse_id,
                "sourceWarehouseId": source_warehouse_id,
                "sourceWarehouseName": source_warehouse.get("name") or source_warehouse.get("warehouseName") or "Source Warehouse",
                "consolidationWarehouseId": event_warehouse["_id"],
                "consolidationStatus": "received" if str(source_warehouse_id) == str(event_warehouse["_id"]) else "awaiting_transfer",
                "consolidationTransferStatus": "not_required" if str(source_warehouse_id) == str(event_warehouse["_id"]) else "pending_dispatch",
                "eventWarehouseId": event_warehouse["_id"],
                "farmerId": ObjectId(allocation["farmerId"]),
                "productId": ObjectId(allocation["productId"]),
                "productName": allocation["productName"],
                "requiredQuantityKg": required_qty,
                "allocatedQuantityKg": allocation["quantityKg"],
                "status": "pending_farmer_confirmation",
                "inventoryReservedAt": datetime.utcnow(),
                "packingStatus": "not_started",
                "collectionStatus": "pending",
                "deliveryStatus": "pending_consolidation",
                "distanceKm": allocation.get("distanceKm"),
                "farmName": allocation.get("farmName"),
                "sourceOfferId": allocation["offerId"],
                "pricePerKg": allocation.get("pricePerKg"),
                "quoteTotal": round(allocation["quantityKg"] * allocation.get("pricePerKg", 0), 2),
            }
            fid = await event_fulfillment_repo.create(fulfillment)
            if not fid:
                raise RuntimeError("Failed to create planned event fulfillment")
            fulfillment["_id"] = ObjectId(fid)
            created.append(fulfillment)

        await request_repo.update(
            {"_id": request["_id"]},
            {
                "status": REQUEST_AWARDED,
                "eventSourcingStatus": "confirmed",
                "eventFulfillmentMode": "planned",
                "eventDeliveryStatus": "awaiting_farmer_confirmation",
                "eventConsolidationStatus": "pending_collection",
                "eventFulfillmentIds": [x["_id"] for x in created],
                "eventWarehouseId": event_warehouse["_id"],
                "eventWarehouseName": event_warehouse.get("name") or event_warehouse.get("warehouseName"),
                "eventSourceWarehouseIds": [ObjectId(value) for value in source_warehouse_ids],
                "eventWarehouseStatus": "awaiting_fulfillment",
                "selectedOfferIds": [x["_id"] for x in offers],
                "updatedAt": datetime.utcnow(),
            },
        )
        await offer_repo.collection.update_many(
            {"requestId": request["_id"], "status": OFFER_PENDING},
            {"$set": {"status": OFFER_DECLINED, "updatedAt": datetime.utcnow()}},
        )
        for offer in offers:
            await offer_repo.update({"_id": offer["_id"]}, {"status": OFFER_ACCEPTED, "acceptedAt": datetime.utcnow()})
    except HTTPException:
        for allocation in reserved:
            await inventory_repository.atomic_release(allocation["productId"], allocation["quantityKg"])
        raise
    except Exception as exc:
        for allocation in reserved:
            await inventory_repository.atomic_release(allocation["productId"], allocation["quantityKg"])
        raise HTTPException(status_code=500, detail=f"Failed to confirm planned event sourcing: {exc}")

    for allocation in created:
        await NotificationService.create_in_app_notification(
            str(allocation["farmerId"]),
            NotificationType.ORDER,
            "Your event fulfillment was selected",
            f"{allocation['productName']} {allocation['allocatedQuantityKg']} kg for {request.get('requestNumber')} is confirmed.",
            {"requestId": request_id, "type": "event_fulfillment"},
            NotificationPriority.HIGH,
        )

    return {
        "success": True,
        "data": {
            "requestId": request_id,
            "fulfillments": [await _stringify_event_fulfillment(x) for x in created],
        },
        "message": "Planned event quotes confirmed and stock reserved",
    }


@router.post("/requests/{request_id}/confirm-source")
async def confirm_event_source(
    request_id: str,
    data: EventSourceConfirm,
    current_user: dict = Depends(get_current_user),
):
    """Atomically reserve selected live stock and create one fulfillment per farmer allocation."""
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Event request not found")
    if str(request.get("buyerUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="Not your event request")
    if request.get("eventSourcingStatus") in ("confirmed", "cancelled"):
        raise HTTPException(status_code=400, detail="Event sourcing is already finalized")

    sourcing = request.get("eventSourcingPlan") or {}
    if not sourcing:
        raise HTTPException(status_code=400, detail="Run smart sourcing before confirming")

    plan_lookup = {}
    for row in sourcing.get("plan", []):
        for a in row.get("allocations", []):
            plan_lookup[(str(row["productName"]).strip().lower(), str(a["farmerId"]), str(a["productId"]))] = a

    normalized = []
    for raw in data.allocations:
        key = (
            str(raw.get("productName") or "").strip().lower(),
            str(raw.get("farmerId") or ""),
            str(raw.get("productId") or ""),
        )
        allowed = plan_lookup.get(key)
        qty = float(raw.get("quantityKg") or 0)
        if not allowed or qty <= 0 or qty > float(allowed.get("quantityKg") or 0) + 1e-6:
            raise HTTPException(status_code=400, detail=f"Invalid allocation for {key[0] or 'product'}")
        normalized.append({
            "productName": raw.get("productName"),
            "productId": str(raw.get("productId")),
            "farmerId": str(raw.get("farmerId")),
            "quantityKg": qty,
            "farmName": allowed.get("farmName"),
            "distanceKm": allowed.get("distanceKm"),
        })

    selected_by_key = {}
    for a in normalized:
        key = (a["productName"].strip().lower(), a["farmerId"], a["productId"])
        selected_by_key[key] = selected_by_key.get(key, 0) + a["quantityKg"]
    for key, qty in selected_by_key.items():
        allowed = plan_lookup[key]
        if qty > float(allowed.get("quantityKg") or 0) + 1e-6:
            raise HTTPException(status_code=400, detail=f"Allocation exceeds the smart-sourcing plan for {key[0]}")

    required = {
        str(i.get("name")).strip().lower(): float(i.get("quantityKg") or 0)
        for i in request.get("items", [])
    }
    covered = {}
    for a in normalized:
        covered[a["productName"].strip().lower()] = covered.get(a["productName"].strip().lower(), 0) + a["quantityKg"]
    shortages = [
        {"productName": name, "requiredKg": qty, "selectedKg": round(covered.get(name, 0), 2), "shortageKg": round(max(0, qty - covered.get(name, 0)), 2)}
        for name, qty in required.items()
        if covered.get(name, 0) + 1e-6 < qty
    ]
    if shortages:
        raise HTTPException(status_code=400, detail={"message": "Every event requirement must be fully sourced", "shortages": shortages})

    # One warehouse must be able to consolidate the complete parent order.
    destination = ((request.get("deliveryAddress") or {}).get("location") or {})
    # Choose the consolidation warehouse by the customer's delivery area.
    # This workflow transfers sealed portions through the warehouse promptly;
    # do not block sourcing on a bulk inventory-capacity reservation.
    event_warehouse = await _find_event_consolidation_warehouse(request)
    if not event_warehouse:
        raise HTTPException(status_code=409, detail="No active consolidation warehouse is available for the customer delivery area")
    event_warehouse_id = event_warehouse["_id"]

    created = []
    reserved = []
    source_warehouse_ids = set()
    try:
        for a in normalized:
            # Reserve the customer-confirmed quantity atomically so a simultaneous
            # normal checkout cannot claim the same stock. Farmer acceptance remains
            # a separate fulfillment decision; this reservation is not a sale.
            from app.repositories.inventory_repository import inventory_repository
            reserved_ok = await inventory_repository.atomic_reserve(a["productId"], a["quantityKg"])
            if not reserved_ok:
                available_now = float(await InventoryService.get_available_stock(a["productId"]))
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "STOCK_SHORTAGE",
                        "productId": a["productId"],
                        "productName": a["productName"],
                        "requestedQuantity": a["quantityKg"],
                        "availableQuantity": max(0.0, available_now),
                        "message": f"Only {max(0.0, available_now):g} kg of {a['productName']} is currently available. Please review the quantity and confirm again.",
                    },
                )
            reserved.append(a)
            farmer_doc = await farmer_repository.find_one({"userId": ObjectId(a["farmerId"])})
            farm_location = (farmer_doc or {}).get("farmLocation") or (farmer_doc or {}).get("location") or {}
            farm_coordinates = farm_location.get("coordinates") if isinstance(farm_location, dict) else None
            source_warehouse = await WarehouseService.find_best_warehouse(farm_location) if farm_coordinates and len(farm_coordinates) >= 2 else None
            source_warehouse = source_warehouse or event_warehouse
            source_warehouse_id = source_warehouse["_id"]
            source_warehouse_ids.add(str(source_warehouse_id))

            fulfillment = {
                "requestId": request["_id"],
                "requestNumber": request.get("requestNumber"),
                "buyerUserId": request.get("buyerUserId"),
                "farmerId": ObjectId(a["farmerId"]),
                "productId": ObjectId(a["productId"]),
                "productName": a["productName"],
                "requiredQuantityKg": next((x["quantityKg"] for x in request.get("items", []) if str(x.get("name")).strip().lower() == a["productName"].strip().lower()), a["quantityKg"]),
                "allocatedQuantityKg": a["quantityKg"],
                "status": "pending_farmer_confirmation",
                "inventoryReservedAt": datetime.utcnow(),
                "packingStatus": "not_started",
                "collectionStatus": "pending",
                "deliveryStatus": "pending_consolidation",
                "distanceKm": a.get("distanceKm"),
                "farmName": a.get("farmName"),
                "warehouseId": source_warehouse_id,
                "sourceWarehouseId": source_warehouse_id,
                "sourceWarehouseName": source_warehouse.get("name") or source_warehouse.get("warehouseName") or "Source Warehouse",
                "consolidationWarehouseId": event_warehouse_id,
                "consolidationStatus": "received" if str(source_warehouse_id) == str(event_warehouse_id) else "awaiting_transfer",
                "consolidationTransferStatus": "not_required" if str(source_warehouse_id) == str(event_warehouse_id) else "pending_dispatch",
            }
            fid = await event_fulfillment_repo.create(fulfillment)
            if not fid:
                raise RuntimeError("Failed to create event fulfillment")
            fulfillment["_id"] = ObjectId(fid)
            created.append(fulfillment)

        await request_repo.update({"_id": request["_id"]}, {
            "status": REQUEST_AWARDED,
            "eventSourcingStatus": "confirmed",
            "eventFulfillmentMode": (
                "urgent_weekly"
                if request.get("purchaseMode") == "family_weekly" and sourcing.get("urgent")
                else "planned_weekly"
                if request.get("purchaseMode") == "family_weekly"
                else "urgent_nearby"
                if sourcing.get("urgent")
                else "planned"
            ),
            "eventDeliveryStatus": "awaiting_farmer_confirmation",
            "eventConsolidationStatus": "pending_collection",
            "eventFulfillmentIds": [x["_id"] for x in created],
            "eventWarehouseId": event_warehouse_id,
            "eventWarehouseName": event_warehouse.get("name") or event_warehouse.get("warehouseName"),
            "eventSourceWarehouseIds": [ObjectId(value) for value in source_warehouse_ids],
            "eventWarehouseStatus": "awaiting_fulfillment",
            "updatedAt": datetime.utcnow(),
        })
    except HTTPException:
        from app.repositories.inventory_repository import inventory_repository
        for a in reserved:
            await inventory_repository.atomic_release(a["productId"], a["quantityKg"])
        raise
    except Exception as exc:
        from app.repositories.inventory_repository import inventory_repository
        for a in reserved:
            await inventory_repository.atomic_release(a["productId"], a["quantityKg"])
        raise HTTPException(status_code=500, detail=f"Failed to confirm event sourcing: {exc}")

    for a in created:
        await NotificationService.create_in_app_notification(
            str(a["farmerId"]),
            NotificationType.ORDER,
            "New event fulfillment request 🎉",
            f"{a['productName']} {a['allocatedQuantityKg']} kg for {request.get('purpose') or 'event'} • {request.get('requestNumber')}.",
            {"requestId": request_id, "type": "event_fulfillment"},
            NotificationPriority.HIGH,
        )

    return {"success": True, "data": {"requestId": request_id, "fulfillments": [await _stringify_event_fulfillment(x) for x in created]}, "message": "Event sourcing confirmed and stock reserved"}


async def _create_event_delivery_job(request: dict, fulfillments: list) -> Optional[str]:
    """Create exactly one final delivery job after all event portions are physically stored and a valid route is selected."""
    target_warehouse_id = str(request.get("eventWarehouseId") or "")
    if not fulfillments or any(
        str(f.get("status") or "") != "stored"
        or (
            str(f.get("sourceWarehouseId") or f.get("warehouseId") or target_warehouse_id) != target_warehouse_id
            and str(f.get("consolidationStatus") or "") != "received"
        )
        for f in fulfillments
    ):
        return None
    route = str(request.get("eventFulfillmentRoute") or "")
    local_hub_route = route == "local_hub"
    direct_route = route in ("nearby_direct", "urgent_direct")
    if not (local_hub_route or direct_route):
        return None
    if local_hub_route and str(request.get("eventLocalHubStatus") or "") != "received":
        return None

    warehouse_id = request.get("eventLocalHubId") if local_hub_route else request.get("eventWarehouseId")
    if local_hub_route:
        warehouse = await MongoDB.get_collection("fulfillment_hubs").find_one({
            "_id": ObjectId(str(warehouse_id)), "deletedAt": None,
            "isLocalFulfillmentHub": True, "isActive": True, "approvalStatus": "approved",
        }) if warehouse_id and ObjectId.is_valid(str(warehouse_id)) else None
    else:
        warehouse = await warehouse_repository.get_by_id(str(warehouse_id)) if warehouse_id else None
    if not warehouse:
        return None

    warehouse_location = warehouse.get("location") or warehouse.get("coordinates") or {}
    warehouse_coords = warehouse_location.get("coordinates") if isinstance(warehouse_location, dict) else warehouse_location
    destination = request.get("deliveryAddress") or {}
    destination_location = destination.get("location") or {}
    destination_coords = destination_location.get("coordinates") or []
    if not isinstance(warehouse_coords, (list, tuple)) or len(warehouse_coords) < 2 or len(destination_coords) < 2:
        return None

    total_weight = round(sum(float(f.get("allocatedQuantityKg") or 0) for f in fulfillments), 2)
    delivery_repo = BaseRepository("delivery_jobs")
    existing = await delivery_repo.find_one({"eventRequestId": request["_id"], "jobType": "event_consolidated_delivery", "deletedAt": None})
    if existing:
        return str(existing["_id"])

    pickup_lat, pickup_lng = float(warehouse_coords[1]), float(warehouse_coords[0])
    delivery_lat, delivery_lng = float(destination_coords[1]), float(destination_coords[0])
    distance = round(BulkOrderService.haversine_km(pickup_lat, pickup_lng, delivery_lat, delivery_lng), 2)
    partners = await eligible_partners_for_job(pickup_lat, pickup_lng, total_weight, job_type="customer_delivery")
    urgent = route == "urgent_direct" or str(request.get("eventFulfillmentMode") or "").startswith("urgent")
    now = datetime.utcnow()
    job = {
        "jobType": "event_consolidated_delivery",
        "eventRequestId": request["_id"],
        "requestNumber": request.get("requestNumber"),
        "orderId": request["_id"],
        "orderNumber": request.get("requestNumber") or "EVENT",
        "status": "open",
        "openedAt": now,
        "expiresAt": now + timedelta(minutes=JOB_DEFAULT_EXPIRY_MINUTES),
        "acceptedBy": None,
        "acceptedAt": None,
        "eligiblePartnerIds": [str(p.get("id")) for p in partners if p.get("id")],
        "pickupLocation": {"type": "Point", "coordinates": [pickup_lng, pickup_lat]},
        "pickupName": warehouse.get("name") or warehouse.get("warehouseName") or ("Event Local Hub" if local_hub_route else "Event Consolidation Warehouse"),
        "pickupAddress": warehouse.get("address") or "",
        **({"pickupHubId": warehouse["_id"]} if local_hub_route else {"pickupWarehouseId": warehouse["_id"]}),
        "deliveryLocation": {"type": "Point", "coordinates": [delivery_lng, delivery_lat]},
        "deliveryArea": destination.get("area") or request.get("deliveryCity") or "",
        "deliveryCity": destination.get("city") or request.get("deliveryCity") or "",
        "deliveryAddress": destination.get("addressLine1") or destination.get("address") or "",
        "customerName": request.get("buyerName") or "Customer",
        "customerPhone": request.get("buyerPhone") or "",
        "distanceKm": distance,
        "weightKg": total_weight,
        "itemCount": len(fulfillments),
        "eventDelivery": True,
        "eventFulfillmentRoute": route,
        "eventFulfillmentIds": [f["_id"] for f in fulfillments],
        "deliveryDay": request.get("requestedDeliveryDate"),
        "timeSlot": request.get("requestedDeliveryTime") or "Event delivery",
        "priority": 3 if urgent else 2,
        "priorityLabel": "Urgent" if urgent else "High",
        "orderStatus": "ready_for_delivery",
        "warehouseConsolidated": True,
        "createdAt": now,
        "updatedAt": now,
        "deletedAt": None,
    }
    job_id = await delivery_job_repository.create_job(job)
    if not job_id:
        return None
    verification_code = str(request.get("eventDeliveryVerificationCode") or f"{secrets.randbelow(900000) + 100000}")
    request_update = {
        "eventDeliveryJobId": ObjectId(job_id),
        "eventDeliveryVerificationCode": verification_code,
        "eventDeliveryStatus": "delivery_partner_assignment",
        "eventConsolidationStatus": "consolidated",
        "eventFulfillmentRoute": route,
        "updatedAt": datetime.utcnow(),
    }
    if local_hub_route:
        request_update.update({
            "eventLocalHubId": ObjectId(str(warehouse_id)),
            "eventLocalHubName": warehouse.get("name") or warehouse.get("warehouseName"),
            "consolidationHubId": ObjectId(str(request.get("eventWarehouseId"))) if request.get("eventWarehouseId") else None,
            "consolidationHubName": request.get("eventWarehouseName") or "Event consolidation warehouse",
        })
    await request_repo.update({"_id": request["_id"]}, request_update)
    try:
        await NotificationService.create_in_app_notification(
            str(request.get("buyerUserId") or ""),
            NotificationType.ORDER,
            "Event delivery verification code",
            f"Your event order {request.get('requestNumber') or ''} is ready for final delivery. Share verification code {verification_code} with the delivery partner only when the complete order arrives.",
            {"requestId": str(request["_id"]), "deliveryJobId": str(job_id), "type": "event_delivery_otp"},
            NotificationPriority.HIGH,
        )
    except Exception:
        pass
    for partner in partners:
        try:
            await NotificationService.create_in_app_notification(
                str(partner.get("userId") or partner.get("id")),
                NotificationType.ORDER,
                "New event delivery job",
                str(request.get("requestNumber") or "Event order") + " is consolidated and ready for final delivery.",
                {"requestId": str(request["_id"]), "deliveryJobId": str(job_id), "type": "event_delivery_job"},
                NotificationPriority.HIGH,
            )
        except Exception:
            continue
    return str(job_id)


async def _ensure_event_warehouse_inbound(request: dict, fulfillment: dict) -> Optional[dict]:
    """Idempotently hand a farmer-ready event portion to the source warehouse pickup queue."""
    if str(fulfillment.get("status")) != "ready_for_collection" or not request:
        return None

    fulfillment_id = fulfillment.get("_id")
    if not fulfillment_id:
        return None
    fulfillment_refs = [fulfillment_id, str(fulfillment_id)]
    existing = await incoming_stock_repository.find_one({
        "eventFulfillmentId": {"$in": fulfillment_refs},
        "deletedAt": None,
    })
    if existing:
        # Repair the handoff record so the collection page has the exact order
        # reference, source warehouse, farmer, product, quantity and readiness.
        # Farm pickup belongs to the source/collection warehouse, not
        # necessarily the event's destination/consolidation warehouse.
        warehouse_id = (
            fulfillment.get("sourceWarehouseId")
            or request.get("sourceWarehouseId")
            or existing.get("sourceWarehouseId")
            or existing.get("warehouseId")
            or fulfillment.get("warehouseId")
            or request.get("eventWarehouseId")
            or request.get("destinationWarehouseId")
        )
        if not warehouse_id:
            resolved_warehouse = await _find_event_consolidation_warehouse(request)
            warehouse_id = (resolved_warehouse or {}).get("_id")
        if not warehouse_id:
            logger.error("Ready event fulfillment %s has no source warehouse; no collection job can be assigned", fulfillment_id)
            return existing
        ready_at = existing.get("readyForPickupAt") or fulfillment.get("updatedAt") or datetime.utcnow()
        repair = {
            "warehouseId": ObjectId(str(warehouse_id)) if ObjectId.is_valid(str(warehouse_id)) else warehouse_id,
            "farmerId": fulfillment.get("farmerId") or existing.get("farmerId"),
            "productId": fulfillment.get("productId") or existing.get("productId"),
            "quantity": float(fulfillment.get("allocatedQuantityKg") or existing.get("quantity") or 0),
            "sourceMode": "event_fulfillment_transfer",
            "collectionType": "event_fulfillment_transfer",
            "eventRequestId": request.get("_id"),
            "eventFulfillmentId": fulfillment_id,
            "eventOrderNumber": request.get("requestNumber") or request.get("orderNumber"),
            "eventProductName": fulfillment.get("productName") or existing.get("eventProductName"),
            "packingRequired": False,
            "packingVerified": True,
            "readyForPickup": True,
            "readyForPickupAt": ready_at,
            "updatedAt": datetime.utcnow(),
        }
        await incoming_stock_repository.update({"_id": existing["_id"]}, repair)
        repaired = await incoming_stock_repository.get_by_id(str(existing["_id"])) or {**existing, **repair}
        await ensure_collection_job(repaired, "event_fulfillment_transfer", "event_fulfillment_transfer")
        logger.info("Reconciled event pickup handoff: request=%s fulfillment=%s incoming=%s warehouse=%s", request.get("_id"), fulfillment_id, existing.get("_id"), warehouse_id)
        return repaired

    # Prefer an explicitly configured source collection warehouse. The
    # eventWarehouseId may refer to consolidation/destination, which can make
    # a valid farm pickup invisible to the source warehouse's Farm Collection.
    warehouse_id = (
        fulfillment.get("sourceWarehouseId")
        or request.get("sourceWarehouseId")
        or fulfillment.get("warehouseId")
        or request.get("eventWarehouseId")
        or request.get("destinationWarehouseId")
    )
    resolved_warehouse = None
    if not warehouse_id:
        resolved_warehouse = await _find_event_consolidation_warehouse(request)
        warehouse_id = (resolved_warehouse or {}).get("_id")
    if not warehouse_id:
        logger.error(
            "Event fulfillment %s is ready for pickup but request %s has no resolvable source/consolidation warehouse",
            fulfillment_id, request.get("_id"),
        )
        return None

    warehouse_ref = ObjectId(str(warehouse_id)) if ObjectId.is_valid(str(warehouse_id)) else warehouse_id
    farmer_id = fulfillment.get("farmerId")
    farmer = None
    if farmer_id:
        farmer_text = str(farmer_id)
        farmer = await farmer_repository.find_one({"userId": ObjectId(farmer_text)}) if ObjectId.is_valid(farmer_text) else None
        if not farmer:
            farmer = await farmer_repository.find_one({"userId": farmer_id})
    farm_location = (
        (farmer or {}).get("farmLocation")
        or (farmer or {}).get("farmAddress")
        or (farmer or {}).get("location")
        or (farmer or {}).get("address")
        or fulfillment.get("pickupLocation")
        or {}
    )
    incoming_id = await incoming_stock_repository.create_incoming({
        "warehouseId": warehouse_ref,
        "productId": fulfillment.get("productId"),
        "farmerId": farmer_id,
        "quantity": float(fulfillment.get("allocatedQuantityKg") or 0),
        "expectedDate": datetime.utcnow(),
        "batchNumber": fulfillment.get("batchNumber"),
        "qualityGrade": fulfillment.get("qualityGrade"),
        "storageType": fulfillment.get("storageType") or "ambient",
        "sourceMode": "event_fulfillment_transfer",
        "collectionType": "event_fulfillment_transfer",
        "eventRequestId": request.get("_id"),
        "eventFulfillmentId": fulfillment_id,
        "eventOrderNumber": request.get("requestNumber") or request.get("orderNumber"),
        "packingRequired": False,
        "packingVerified": True,
        "readyForPickup": True,
        "readyForPickupAt": fulfillment.get("updatedAt") or datetime.utcnow(),
        "pickupLocation": farm_location,
        "farmLocation": farm_location,
        "eventProductName": fulfillment.get("productName"),
    })
    if not incoming_id:
        logger.error("Could not create incoming stock for ready event fulfillment %s", fulfillment_id)
        return None
    incoming = await incoming_stock_repository.get_by_id(str(incoming_id))
    if not incoming:
        logger.error("Incoming stock %s was created but could not be reloaded for event fulfillment %s", incoming_id, fulfillment_id)
        return None
    job = await ensure_collection_job(incoming, "event_fulfillment_transfer", "event_fulfillment_transfer")
    logger.info(
        "Created event farm-collection handoff: request=%s fulfillment=%s incoming=%s collectionJob=%s warehouse=%s",
        request.get("_id"), fulfillment_id, incoming_id, (job or {}).get("_id"), warehouse_id,
    )
    return incoming


async def _finalize_event_after_warehouse_storage(request_id: str) -> Optional[str]:
    """When every event fulfillment is stored, create the single warehouse -> customer job."""
    request = await request_repo.find_one({"_id": ObjectId(str(request_id)), "deletedAt": None})
    if not request:
        return None
    fulfillments = await event_payment_fulfillment_repo.find_many({"requestId": request["_id"], "deletedAt": None}, limit=500)
    if not fulfillments or any(str(f.get("status")) != "stored" for f in fulfillments):
        return None
    return await _create_event_delivery_job(request, fulfillments)

async def _stringify_event_fulfillment(f: dict) -> dict:
    def convert(value):
        if isinstance(value, ObjectId):
            return str(value)
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, dict):
            return {key: convert(item) for key, item in value.items()}
        if isinstance(value, list):
            return [convert(item) for item in value]
        return value
    result = convert(dict(f))
    result["id"] = str(result.get("_id") or "")
    result["requestId"] = str(result.get("requestId") or "")
    result["farmerId"] = str(result.get("farmerId") or "")
    result["productId"] = str(result.get("productId") or "")
    return result


@router.post("/event-orders/{request_id}/portions/{fulfillment_id}/dispatch-to-consolidation")
async def dispatch_event_portion_to_consolidation(
    request_id: str,
    fulfillment_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Create a tracked source-warehouse -> consolidation transfer for one stored event portion."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse staff can dispatch event portions")
    if not ObjectId.is_valid(request_id) or not ObjectId.is_valid(fulfillment_id):
        raise HTTPException(status_code=400, detail="Invalid event or fulfillment ID")
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    fulfillment = await event_fulfillment_repo.find_one({"_id": ObjectId(fulfillment_id), "requestId": ObjectId(request_id), "deletedAt": None})
    if not request or not fulfillment:
        raise HTTPException(status_code=404, detail="Event request or fulfillment portion not found")
    source_warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    source_id = str(fulfillment.get("sourceWarehouseId") or fulfillment.get("warehouseId") or request.get("eventWarehouseId") or "")
    target_id = str(request.get("eventWarehouseId") or "")
    if not source_warehouse or str(source_warehouse.get("_id")) != source_id:
        raise HTTPException(status_code=403, detail="Only the portion's assigned source warehouse can dispatch it")
    if not target_id or source_id == target_id:
        raise HTTPException(status_code=409, detail="This portion is already assigned directly to the consolidation warehouse; no transfer is required")
    if str(fulfillment.get("status") or "") != "stored":
        raise HTTPException(status_code=409, detail="The source warehouse must receive, quality-approve, reconcile, and store the portion before dispatch")
    existing_job_id = str(fulfillment.get("consolidationTransferJobId") or "")
    if existing_job_id and str(fulfillment.get("consolidationTransferStatus") or "") in ("in_transit", "assigned", "picked_up", "arrived_at_consolidation", "received", "shortage_reported"):
        return {"success": True, "data": {"transferJobId": existing_job_id, "status": fulfillment.get("consolidationTransferStatus")}, "message": "This event portion's consolidation transfer is already recorded"}
    incoming = await incoming_stock_repository.find_one({"eventFulfillmentId": fulfillment["_id"], "deletedAt": None})
    if not incoming or str(incoming.get("status") or "").lower() != "stored" or str(incoming.get("qualityCheck") or "").lower() != "passed":
        raise HTTPException(status_code=409, detail="The source Incoming Stock record must be stored and quality-approved before dispatch")
    actual = incoming.get("quantityReceived", incoming.get("receivedQuantity", incoming.get("actualQuantityReceived", 0)))
    if float(actual or 0) + 1e-9 < float(fulfillment.get("allocatedQuantityKg") or 0):
        raise HTTPException(status_code=409, detail="Received quantity is below the event allocation; resolve the shortage before dispatch")
    target_warehouse = await warehouse_repository.get_by_id(target_id)
    if not target_warehouse:
        raise HTTPException(status_code=409, detail="Assigned consolidation warehouse is unavailable")
    source_coords = ((source_warehouse.get("location") or {}).get("coordinates") or [])
    target_coords = ((target_warehouse.get("location") or {}).get("coordinates") or [])
    if len(source_coords) < 2 or len(target_coords) < 2:
        raise HTTPException(status_code=409, detail="Source and consolidation warehouse coordinates are required for a safe transfer")
    source_lat, source_lng = float(source_coords[1]), float(source_coords[0])
    target_lat, target_lng = float(target_coords[1]), float(target_coords[0])
    quantity = float(fulfillment.get("allocatedQuantityKg") or 0)
    partners = await eligible_partners_for_job(source_lat, source_lng, quantity, job_type="customer_delivery")
    now = datetime.utcnow()
    transfer_job = {
        "jobType": "event_source_transfer",
        "eventRequestId": request["_id"],
        "eventFulfillmentId": fulfillment["_id"],
        "requestNumber": request.get("requestNumber"),
        # Intermediate jobs are unique per fulfillment portion; the parent is tracked separately.
        "orderId": fulfillment["_id"],
        "orderNumber": str(request.get("requestNumber") or "EVENT") + " · " + str(fulfillment.get("productName") or "Portion"),
        "status": "open",
        "openedAt": now,
        "expiresAt": now + timedelta(minutes=JOB_DEFAULT_EXPIRY_MINUTES),
        "acceptedBy": None,
        "acceptedAt": None,
        "eligiblePartnerIds": [str(p.get("id")) for p in partners if p.get("id")],
        "pickupLocation": {"type": "Point", "coordinates": [source_lng, source_lat]},
        "pickupName": source_warehouse.get("name") or source_warehouse.get("warehouseName") or "Source Warehouse",
        "pickupAddress": source_warehouse.get("address") or "",
        "pickupWarehouseId": source_warehouse["_id"],
        "deliveryLocation": {"type": "Point", "coordinates": [target_lng, target_lat]},
        "deliveryArea": target_warehouse.get("district") or target_warehouse.get("city") or "Consolidation Warehouse",
        "deliveryCity": target_warehouse.get("city") or target_warehouse.get("district") or "",
        "deliveryAddress": target_warehouse.get("address") or target_warehouse.get("name") or "Consolidation Warehouse",
        "customerName": "Warehouse transfer",
        "distanceKm": round(BulkOrderService.haversine_km(source_lat, source_lng, target_lat, target_lng), 2),
        "weightKg": quantity,
        "itemCount": 1,
        "eventTransferType": "source_to_consolidation",
        "eventProgressStatus": "open",
        "priority": 2,
        "priorityLabel": "High",
        "orderStatus": "ready_for_delivery",
        "createdAt": now,
        "updatedAt": now,
        "deletedAt": None,
    }
    job_id = await delivery_job_repository.create_job(transfer_job)
    if not job_id:
        raise HTTPException(status_code=500, detail="Could not create the source-to-consolidation transfer job")
    await event_fulfillment_repo.update({"_id": fulfillment["_id"]}, {
        "consolidationTransferJobId": ObjectId(job_id),
        "consolidationTransferStatus": "in_transit",
        "consolidationStatus": "in_transit",
        "consolidationDispatchedAt": now,
        "consolidationDispatchedBy": ObjectId(str(current_user["_id"])),
        "updatedAt": now,
    })
    await request_repo.update({"_id": request["_id"]}, {
        "eventDeliveryStatus": "consolidation_in_transit",
        "eventConsolidationStatus": "consolidation_in_transit",
        "updatedAt": now,
    })
    for partner in partners:
        try:
            await NotificationService.create_in_app_notification(
                str(partner.get("userId") or partner.get("id")),
                NotificationType.ORDER,
                "Event portion transfer available",
                str(request.get("requestNumber") or "Event order") + " needs a sealed " + str(fulfillment.get("productName") or "product") + " transfer to the consolidation warehouse.",
                {"requestId": str(request["_id"]), "fulfillmentId": str(fulfillment["_id"]), "deliveryJobId": job_id, "type": "event_source_transfer"},
                NotificationPriority.HIGH,
            )
        except Exception:
            continue
    return {"success": True, "data": {"transferJobId": job_id, "status": "in_transit"}, "message": "Source-to-consolidation transfer job created"}


@router.post("/event-orders/{request_id}/portions/{fulfillment_id}/receive-at-consolidation")
async def receive_event_portion_at_consolidation(
    request_id: str,
    fulfillment_id: str,
    quantity_received: Optional[float] = Query(None, alias="quantityReceived", gt=0),
    notes: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """Confirm the physical arrival of one source-warehouse portion at consolidation."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse staff can receive consolidation portions")
    if not ObjectId.is_valid(request_id) or not ObjectId.is_valid(fulfillment_id):
        raise HTTPException(status_code=400, detail="Invalid event or fulfillment ID")
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    fulfillment = await event_fulfillment_repo.find_one({"_id": ObjectId(fulfillment_id), "requestId": ObjectId(request_id), "deletedAt": None})
    if not request or not fulfillment:
        raise HTTPException(status_code=404, detail="Event request or fulfillment portion not found")
    target_warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not target_warehouse or str(target_warehouse.get("_id")) != str(request.get("eventWarehouseId") or ""):
        raise HTTPException(status_code=403, detail="Only the assigned consolidation warehouse can receive this portion")
    source_id = str(fulfillment.get("sourceWarehouseId") or fulfillment.get("warehouseId") or request.get("eventWarehouseId") or "")
    if str(fulfillment.get("consolidationStatus") or "") == "received":
        return {"success": True, "data": {"status": "received", "allConsolidated": str(request.get("eventConsolidationStatus") or "") == "consolidated"}, "message": "This portion's consolidation receipt is already recorded"}
    if source_id == str(request.get("eventWarehouseId") or ""):
        return {"success": True, "data": {"status": "received", "transferRequired": False}, "message": "This portion was collected directly into the consolidation warehouse"}
    if str(fulfillment.get("status") or "") != "stored":
        raise HTTPException(status_code=409, detail="The source portion must remain stored and quality-approved")
    incoming = await incoming_stock_repository.find_one({"eventFulfillmentId": fulfillment["_id"], "deletedAt": None})
    if not incoming or str(incoming.get("status") or "").lower() != "stored" or str(incoming.get("qualityCheck") or "").lower() != "passed":
        raise HTTPException(status_code=409, detail="Source receipt, quality approval, and storage must be complete")
    actual = incoming.get("quantityReceived", incoming.get("receivedQuantity", incoming.get("actualQuantityReceived", 0)))
    if float(actual or 0) + 1e-9 < float(fulfillment.get("allocatedQuantityKg") or 0):
        raise HTTPException(status_code=409, detail="Source received quantity is short; reconcile it before consolidation receipt")
    expected_quantity = float(fulfillment.get("allocatedQuantityKg") or 0)
    actual_at_consolidation = float(quantity_received if quantity_received is not None else actual or 0)
    if actual_at_consolidation > expected_quantity + 1e-9:
        raise HTTPException(status_code=409, detail="Consolidation received quantity exceeds the allocated portion. Recount and reconcile the excess before confirming receipt")
    transfer_job_id = str(fulfillment.get("consolidationTransferJobId") or "")
    transfer_job = await delivery_job_repository.get_by_id(transfer_job_id) if ObjectId.is_valid(transfer_job_id) else None
    if not transfer_job or str(transfer_job.get("jobType") or "") != "event_source_transfer" or str(transfer_job.get("eventProgressStatus") or "") != "arrived_at_consolidation":
        raise HTTPException(status_code=409, detail="The transfer partner must record arrival at the consolidation warehouse first")
    now = datetime.utcnow()
    partner_id = str(transfer_job.get("acceptedBy") or "")
    if actual_at_consolidation + 1e-9 < expected_quantity:
        await delivery_job_repository.collection.update_one(
            {"_id": transfer_job["_id"], "jobType": "event_source_transfer", "deletedAt": None},
            {"$set": {"status": "delivered", "eventProgressStatus": "received_with_discrepancy", "completedAt": now, "updatedAt": now}},
        )
        if partner_id:
            await delivery_repository.update_status(partner_id, DeliveryPartnerStatus.AVAILABLE, is_available=True)
        await event_fulfillment_repo.update({"_id": fulfillment["_id"]}, {
            "consolidationTransferStatus": "shortage_reported",
            "consolidationStatus": "shortage",
            "consolidationReceivedQuantityKg": actual_at_consolidation,
            "consolidationReceiptNotes": notes,
            "consolidationReceivedAt": now,
            "consolidationReceivedBy": ObjectId(str(current_user["_id"])),
            "updatedAt": now,
        })
        await request_repo.update({"_id": request["_id"]}, {
            "eventDeliveryStatus": "replacement_required",
            "eventConsolidationStatus": "replacement_required",
            "updatedAt": now,
        })
        return {"success": True, "data": {"status": "shortage_reported", "expectedQuantity": expected_quantity, "receivedQuantity": actual_at_consolidation, "shortageQuantity": round(expected_quantity - actual_at_consolidation, 3), "replacementRequired": True}, "message": "Consolidation shortage recorded. The parent order is blocked until the missing quantity is replaced."}

    await delivery_job_repository.collection.update_one(
        {"_id": transfer_job["_id"], "jobType": "event_source_transfer", "deletedAt": None},
        {"$set": {"status": "delivered", "eventProgressStatus": "received_at_consolidation", "completedAt": now, "updatedAt": now}},
    )
    if partner_id:
        await delivery_repository.update_status(partner_id, DeliveryPartnerStatus.AVAILABLE, is_available=True)
    await event_fulfillment_repo.update({"_id": fulfillment["_id"]}, {
        "consolidationTransferStatus": "received",
        "consolidationStatus": "received",
        "consolidationReceivedQuantityKg": actual_at_consolidation,
        "consolidationReceiptNotes": notes,
        "consolidationReceivedAt": now,
        "consolidationReceivedBy": ObjectId(str(current_user["_id"])),
        "updatedAt": now,
    })
    siblings = await event_fulfillment_repo.find_many({"requestId": request["_id"], "deletedAt": None}, limit=500)
    target_id = str(request.get("eventWarehouseId") or "")
    all_consolidated = bool(siblings) and all(
        str(row.get("status") or "") == "stored"
        and (
            str(row.get("sourceWarehouseId") or row.get("warehouseId") or target_id) == target_id
            or str(row.get("consolidationStatus") or "") == "received"
        )
        for row in siblings
    )
    await request_repo.update({"_id": request["_id"]}, {
        "eventDeliveryStatus": "awaiting_local_hub_dispatch" if all_consolidated else "consolidation_in_transit",
        "eventConsolidationStatus": "consolidated" if all_consolidated else "consolidation_in_transit",
        "updatedAt": now,
    })
    return {"success": True, "data": {"status": "received", "allConsolidated": all_consolidated}, "message": "Portion physically received at consolidation"}


@router.post("/event-orders/{request_id}/dispatch-local-hub")
async def dispatch_event_order_to_local_hub(
    request_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Dispatch a fully consolidated event order to a distinct local hub."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse staff can dispatch an event order to a local hub")
    if not ObjectId.is_valid(request_id):
        raise HTTPException(status_code=400, detail="Invalid event request ID")
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Event order not found")
    manager_warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not manager_warehouse or str(request.get("eventWarehouseId") or "") != str(manager_warehouse["_id"]):
        raise HTTPException(status_code=403, detail="Only the consolidation warehouse can dispatch this event order")
    fulfillments = await event_fulfillment_repo.find_many({"requestId": request["_id"], "deletedAt": None}, limit=500)
    if not fulfillments or any(
        str(row.get("status") or "") != "stored"
        or (
            str(row.get("sourceWarehouseId") or row.get("warehouseId") or request.get("eventWarehouseId") or "") != str(request.get("eventWarehouseId") or "")
            and str(row.get("consolidationStatus") or "") != "received"
        )
        for row in fulfillments
    ):
        raise HTTPException(status_code=409, detail="Every required farmer portion must be physically received, quality-approved, stored, and received at the consolidation warehouse before final route selection")
    incoming_rows = await incoming_stock_repository.find_many({"eventRequestId": request["_id"], "deletedAt": None}, skip=0, limit=1000)
    if len(incoming_rows) < len(fulfillments):
        raise HTTPException(status_code=409, detail="One or more farmer portions have no Incoming Stock record")
    for portion in fulfillments:
        incoming = next((row for row in incoming_rows if str(row.get("eventFulfillmentId") or "") == str(portion["_id"])), None)
        if not incoming or str(incoming.get("status") or "").lower() != "stored" or str(incoming.get("qualityCheck") or "").lower() != "passed":
            raise HTTPException(status_code=409, detail=f"Portion {portion.get('productName') or portion.get('productId')} is not stored and quality-approved")
        actual = incoming.get("quantityReceived", incoming.get("receivedQuantity", incoming.get("actualQuantityReceived", 0)))
        if float(actual or 0) + 1e-9 < float(portion.get("allocatedQuantityKg") or 0):
            raise HTTPException(status_code=409, detail=f"Received quantity is short for {portion.get('productName') or portion.get('productId')}")
    if str(request.get("eventDeliveryJobId") or "") and str(request.get("eventFulfillmentRoute") or "") != "local_hub":
        raise HTTPException(status_code=409, detail="A direct delivery job already exists for this event order")
    if str(request.get("eventLocalHubStatus") or "") in ("in_transit", "arrived_at_hub", "received"):
        return {"success": True, "data": {"status": request.get("eventLocalHubStatus"), "localHubName": request.get("eventLocalHubName"), "transferJobId": str(request.get("eventHubTransferJobId") or "") or None}, "message": "The local-hub transfer is already recorded"}
    destination = (request.get("deliveryAddress") or {}).get("location") or {}
    if not destination.get("coordinates"):
        raise HTTPException(status_code=409, detail="Customer delivery coordinates are required to select the local hub")
    total_weight = round(sum(float(row.get("allocatedQuantityKg") or 0) for row in fulfillments), 2)
    hub = await nearest_local_hub(destination, total_weight, require_capacity=False)
    if not hub:
        raise HTTPException(status_code=409, detail="No eligible local hub is available for this customer address and order weight")
    if str(hub.get("_id") or "") == str(manager_warehouse.get("_id") or ""):
        raise HTTPException(status_code=409, detail="The selected consolidation warehouse is also the nearest hub. Configure a distinct local hub before dispatching")
    warehouse_coords = (manager_warehouse.get("location") or {}).get("coordinates") or []
    hub_location = hub.get("location") or hub.get("coordinates") or {}
    hub_coords = hub_location.get("coordinates") if isinstance(hub_location, dict) else hub_location
    if not isinstance(hub_coords, (list, tuple)) or len(hub_coords) < 2 or len(warehouse_coords) < 2:
        raise HTTPException(status_code=409, detail="The consolidation warehouse and selected local hub must both have valid map coordinates")
    pickup_lat, pickup_lng = float(warehouse_coords[1]), float(warehouse_coords[0])
    hub_lat, hub_lng = float(hub_coords[1]), float(hub_coords[0])
    partners = await eligible_partners_for_job(pickup_lat, pickup_lng, total_weight, job_type="customer_delivery")
    now = datetime.utcnow()
    transfer_job_id = str(request.get("eventHubTransferJobId") or "")
    if not transfer_job_id:
        transfer_job = {
            "jobType": "event_hub_transfer",
            "eventRequestId": request["_id"],
            "requestNumber": request.get("requestNumber"),
            "orderId": request["_id"],
            "orderNumber": request.get("requestNumber") or "EVENT",
            "status": "open",
            "openedAt": now,
            "expiresAt": now + timedelta(minutes=JOB_DEFAULT_EXPIRY_MINUTES),
            "acceptedBy": None,
            "acceptedAt": None,
            "eligiblePartnerIds": [str(p.get("id")) for p in partners if p.get("id")],
            "pickupLocation": {"type": "Point", "coordinates": [pickup_lng, pickup_lat]},
            "pickupName": manager_warehouse.get("name") or manager_warehouse.get("warehouseName") or "Event Consolidation Warehouse",
            "pickupAddress": manager_warehouse.get("address") or "",
            "pickupWarehouseId": manager_warehouse["_id"],
            "deliveryLocation": {"type": "Point", "coordinates": [float(hub_coords[0]), float(hub_coords[1])]},
            "deliveryArea": hub.get("city") or hub.get("district") or "Local Hub",
            "deliveryCity": hub.get("city") or hub.get("district") or "",
            "deliveryAddress": (
                hub.get("address") if isinstance(hub.get("address"), str)
                else (hub.get("address") or {}).get("addressLine1") or (hub.get("address") or {}).get("formattedAddress")
                or hub.get("name") or "Approved Local Hub"
            ),
            "customerName": request.get("buyerName") or "Event buyer",
            "distanceKm": round(BulkOrderService.haversine_km(pickup_lat, pickup_lng, hub_lat, hub_lng), 2),
            "weightKg": total_weight,
            "itemCount": len(fulfillments),
            "eventTransferType": "consolidation_to_local_hub",
            "eventProgressStatus": "open",
            "priority": 2,
            "priorityLabel": "High",
            "orderStatus": "ready_for_delivery",
            "createdAt": now,
            "updatedAt": now,
            "deletedAt": None,
        }
        created_job_id = await delivery_job_repository.create_job(transfer_job)
        if not created_job_id:
            raise HTTPException(status_code=500, detail="Could not create the consolidation-to-local-hub transfer job")
        transfer_job_id = str(created_job_id)
        for partner in partners:
            try:
                await NotificationService.create_in_app_notification(
                    str(partner.get("userId") or partner.get("id")),
                    NotificationType.ORDER,
                    "Event consolidation transfer available",
                    str(request.get("requestNumber") or "Event order") + " needs a sealed transfer from the consolidation warehouse to the local hub.",
                    {"requestId": str(request["_id"]), "deliveryJobId": transfer_job_id, "type": "event_hub_transfer"},
                    NotificationPriority.HIGH,
                )
            except Exception:
                continue
    await request_repo.update({"_id": request["_id"]}, {
        "eventLocalHubId": hub["_id"],
        "eventLocalHubName": hub.get("name") or hub.get("warehouseName") or "Local Hub",
        "eventHubTransferJobId": ObjectId(transfer_job_id),
        "eventHubTransferStatus": request.get("eventHubTransferStatus") or "open",
        "eventFulfillmentRoute": "local_hub",
        "eventLocalHubStatus": "in_transit",
        "eventLocalHubDispatchedAt": now,
        "eventLocalHubDispatchedBy": ObjectId(str(current_user["_id"])),
        "eventDeliveryStatus": "local_hub_in_transit",
        "eventConsolidationStatus": "consolidated",
        "updatedAt": now,
    })
    return {"success": True, "data": {"status": "in_transit", "transferJobId": transfer_job_id, "localHubId": str(hub["_id"]), "localHubName": hub.get("name") or hub.get("warehouseName")}, "message": "Consolidated order transfer job created; a delivery partner must record arrival at the local hub before warehouse receipt."}


@router.post("/event-orders/{request_id}/choose-delivery-route")
async def choose_event_delivery_route(
    request_id: str,
    route: str = Query(..., pattern="^(direct|local_hub)$"),
    urgent: bool = Query(False),
    current_user: dict = Depends(get_current_user),
):
    """Choose nearby direct, local-hub, or urgent direct for a fully stored event order."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse staff can choose an event delivery route")
    if not ObjectId.is_valid(request_id):
        raise HTTPException(status_code=400, detail="Invalid event request ID")
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Event order not found")
    manager_warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not manager_warehouse or str(request.get("eventWarehouseId") or "") != str(manager_warehouse["_id"]):
        raise HTTPException(status_code=403, detail="Only the assigned consolidation warehouse can choose the final event route")

    fulfillments = await event_fulfillment_repo.find_many({"requestId": request["_id"], "deletedAt": None}, limit=500)
    if not fulfillments or any(
        str(row.get("status") or "") != "stored"
        or (
            str(row.get("sourceWarehouseId") or row.get("warehouseId") or request.get("eventWarehouseId") or "") != str(request.get("eventWarehouseId") or "")
            and str(row.get("consolidationStatus") or "") != "received"
        )
        for row in fulfillments
    ):
        raise HTTPException(status_code=409, detail="Every event portion must be physically received, quality-approved, quantity-reconciled, stored, and received at consolidation before route selection")
    incoming_rows = await incoming_stock_repository.find_many({"eventRequestId": request["_id"], "deletedAt": None}, skip=0, limit=1000)
    for portion in fulfillments:
        incoming = next((row for row in incoming_rows if str(row.get("eventFulfillmentId") or "") == str(portion["_id"])), None)
        if not incoming or str(incoming.get("status") or "").lower() != "stored" or str(incoming.get("qualityCheck") or "").lower() != "passed":
            raise HTTPException(status_code=409, detail=f"Portion {portion.get('productName') or portion.get('productId')} is not stored and quality-approved")
        actual = incoming.get("quantityReceived", incoming.get("receivedQuantity", incoming.get("actualQuantityReceived", 0)))
        if float(actual or 0) + 1e-9 < float(portion.get("allocatedQuantityKg") or 0):
            raise HTTPException(status_code=409, detail=f"Received quantity is short for {portion.get('productName') or portion.get('productId')}")

    requested_route = "local_hub" if route == "local_hub" else ("urgent_direct" if urgent else "nearby_direct")
    existing_job_id = str(request.get("eventDeliveryJobId") or "")
    if existing_job_id:
        if str(request.get("eventFulfillmentRoute") or "") == requested_route:
            return {"success": True, "data": {"route": requested_route, "deliveryJobId": existing_job_id}, "message": "The selected event delivery route and job are already recorded"}
        raise HTTPException(status_code=409, detail="A final event delivery job already exists; do not create a second route or delivery job")

    if route == "local_hub":
        if urgent:
            raise HTTPException(status_code=400, detail="Urgent is only valid for direct delivery")
        return await dispatch_event_order_to_local_hub(request_id, current_user)

    if str(request.get("eventFulfillmentRoute") or "") == "local_hub" and str(request.get("eventLocalHubStatus") or "") in ("in_transit", "arrived_at_hub", "received"):
        raise HTTPException(status_code=409, detail="This order is already on the local-hub route; do not switch routes while the transfer is active")
    warehouse_location = manager_warehouse.get("location") or {}
    warehouse_coords = warehouse_location.get("coordinates") or []
    destination = request.get("deliveryAddress") or {}
    destination_coords = ((destination.get("location") or {}).get("coordinates") or [])
    if len(warehouse_coords) < 2 or len(destination_coords) < 2:
        raise HTTPException(status_code=409, detail="Verified consolidation-warehouse and customer delivery coordinates are required before direct routing")
    try:
        distance_km = BulkOrderService.haversine_km(
            float(warehouse_coords[1]), float(warehouse_coords[0]),
            float(destination_coords[1]), float(destination_coords[0]),
        )
    except (TypeError, ValueError, IndexError):
        raise HTTPException(status_code=409, detail="The customer delivery route coordinates are invalid")
    if not urgent and distance_km > 15:
        raise HTTPException(status_code=409, detail=f"Direct delivery is {distance_km:.1f} km, beyond the 15 km default threshold. Choose Local Hub or Urgent Direct.")
    if str(request.get("eventLocalHubStatus") or "") == "received":
        raise HTTPException(status_code=409, detail="The order has already been received at the local hub; continue the local-hub delivery route")

    route_value = "urgent_direct" if urgent else "nearby_direct"
    await request_repo.update({"_id": request["_id"]}, {
        "eventFulfillmentRoute": route_value,
        "eventDeliveryStatus": "ready_for_event_delivery",
        "eventConsolidationStatus": "consolidated",
        "updatedAt": datetime.utcnow(),
    })
    refreshed = await request_repo.find_one({"_id": request["_id"], "deletedAt": None})
    job_id = await _create_event_delivery_job(refreshed, fulfillments)
    if not job_id:
        raise HTTPException(status_code=409, detail="Route was selected but the delivery job could not be created. Verify warehouse/customer coordinates and eligible delivery partners, then retry.")
    return {"success": True, "data": {"route": route_value, "distanceKm": round(distance_km, 2), "thresholdKm": 15, "deliveryJobId": job_id}, "message": "Final event delivery job created for the complete consolidated order"}


@router.post("/event-orders/{request_id}/receive-local-hub")
async def receive_event_order_at_local_hub(
    request_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Record physical local-hub receipt before opening the one final delivery job."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only local-hub warehouse staff can confirm receipt")
    if not ObjectId.is_valid(request_id):
        raise HTTPException(status_code=400, detail="Invalid event request ID")
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Event order not found")
    manager_warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    # Physical receipt is confirmed by the destination local hub, not by the
    # origin consolidation warehouse. The latter dispatches the transfer.
    if not manager_warehouse or str(request.get("eventLocalHubId") or "") != str(manager_warehouse["_id"]):
        raise HTTPException(status_code=403, detail="Only the destination local hub assigned to this event order can confirm physical receipt")
    if str(request.get("eventLocalHubStatus") or "") == "received" and request.get("eventDeliveryJobId"):
        return {"success": True, "data": {"status": "received", "deliveryJobId": str(request.get("eventDeliveryJobId"))}, "message": "Local-hub receipt and final delivery job are already recorded"}
    if str(request.get("eventLocalHubStatus") or "") != "arrived_at_hub":
        raise HTTPException(status_code=409, detail="The transfer partner must record arrival at the assigned local hub before warehouse receipt can be confirmed")
    transfer_job_id = str(request.get("eventHubTransferJobId") or "")
    transfer_job = await delivery_job_repository.get_by_id(transfer_job_id) if ObjectId.is_valid(transfer_job_id) else None
    if not transfer_job or str(transfer_job.get("jobType") or "") != "event_hub_transfer" or str(transfer_job.get("eventProgressStatus") or "") != "arrived_at_hub":
        raise HTTPException(status_code=409, detail="The consolidation-to-local-hub transfer has not recorded physical arrival")
    fulfillments = await event_fulfillment_repo.find_many({"requestId": request["_id"], "deletedAt": None}, limit=500)
    if not fulfillments or any(str(row.get("status") or "") != "stored" for row in fulfillments):
        raise HTTPException(status_code=409, detail="All required portions must remain verified and stored before hub receipt")
    now = datetime.utcnow()
    await delivery_job_repository.collection.update_one(
        {"_id": transfer_job["_id"], "jobType": "event_hub_transfer", "deletedAt": None},
        {"$set": {"status": "delivered", "eventProgressStatus": "received_at_hub", "completedAt": now, "updatedAt": now}},
    )
    transfer_partner_id = str(transfer_job.get("acceptedBy") or "")
    if transfer_partner_id:
        await delivery_repository.update_status(transfer_partner_id, DeliveryPartnerStatus.AVAILABLE, is_available=True)
    await request_repo.update({"_id": request["_id"]}, {
        "eventLocalHubStatus": "received",
        "eventHubTransferStatus": "received",
        "eventLocalHubReceivedAt": now,
        "eventLocalHubReceivedBy": ObjectId(str(current_user["_id"])),
        "eventDeliveryStatus": "local_hub_received",
        "updatedAt": now,
    })
    refreshed = await request_repo.find_one({"_id": request["_id"], "deletedAt": None})
    job_id = await _finalize_event_after_warehouse_storage(str(request["_id"]))
    if not job_id:
        raise HTTPException(status_code=409, detail="Local-hub receipt was recorded, but the final delivery job could not be created. Check local-hub/customer coordinates and delivery-partner availability, then retry.")
    await request_repo.update({"_id": request["_id"]}, {
        "eventDeliveryJobId": ObjectId(job_id),
        "eventDeliveryStatus": "delivery_partner_assignment",
        "updatedAt": datetime.utcnow(),
    })
    return {"success": True, "data": {"status": "received", "deliveryJobId": job_id}, "message": "Local-hub receipt confirmed; the single final delivery job is ready for partner assignment."}


@router.get("/event-orders/fulfillments")
async def list_event_fulfillments(
    request_id: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    role = current_user.get("role")
    match = {"deletedAt": None}
    if request_id:
        match["requestId"] = ObjectId(request_id)
    if role == "farmer":
        match["farmerId"] = ObjectId(current_user["_id"])
    elif role in ("customer", "business"):
        match["buyerUserId"] = ObjectId(current_user["_id"])
    elif role not in ("admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Not allowed")

    rows = await event_fulfillment_repo.find_many(match, sort=[("createdAt", -1)], limit=500)
    return {"success": True, "data": {"fulfillments": [await _stringify_event_fulfillment(x) for x in rows]}}


@router.put("/event-orders/fulfillments/{fulfillment_id}/status")
async def update_event_fulfillment_status(
    fulfillment_id: str,
    data: EventFulfillmentStatusUpdate,
    current_user: dict = Depends(get_current_user),
):
    fulfillment = await event_fulfillment_repo.find_one({"_id": ObjectId(fulfillment_id), "deletedAt": None})
    if not fulfillment:
        raise HTTPException(status_code=404, detail="Event fulfillment not found")

    role = current_user.get("role")
    farmer_ok = role == "farmer" and str(fulfillment.get("farmerId")) == str(current_user["_id"])
    warehouse_ok = role == "warehouse" and str(fulfillment.get("warehouseId") or fulfillment.get("eventWarehouseId") or "") != ""
    admin_ok = role in ("admin", "super_admin")
    if not (farmer_ok or warehouse_ok or admin_ok):
        raise HTTPException(status_code=403, detail="Only the assigned farmer, warehouse, or administrator can update this fulfillment")

    allowed = [
        "pending_farmer_confirmation",
        "accepted",
        "packing",
        "packed",
        "ready_for_collection",
        "collected",
        "warehouse_received",
        "stored",
        "warehouse_rejected",
        "cancelled",
    ]
    new_status = data.status
    current = fulfillment.get("status") or allowed[0]
    if new_status not in allowed:
        raise HTTPException(status_code=400, detail="Invalid event fulfillment status")

    # Farmer event packing must follow the complete sequence. A client cannot
    # skip packing or quality inspection by submitting a later status directly.
    if new_status == "packing" and current != "accepted":
        raise HTTPException(status_code=409, detail="Confirm the event product portion before starting packing.")
    if new_status == "packed":
        if current != "packing":
            raise HTTPException(status_code=409, detail="Start packing before completing packing and quality check.")
        if data.packedQuantityKg is None:
            raise HTTPException(status_code=422, detail="Enter the actual packed quantity before completing packing.")
        allocated_quantity = float(fulfillment.get("allocatedQuantityKg") or 0)
        if abs(float(data.packedQuantityKg) - allocated_quantity) > 0.01:
            raise HTTPException(
                status_code=409,
                detail=f"Packed quantity must match the allocated quantity of {allocated_quantity:g} kg. Resolve the quantity difference before pickup.",
            )
        required_checks = ("freshness", "sorting", "packaging")
        checklist = data.qualityChecklist or {}
        if any(checklist.get(key) is not True for key in required_checks):
            raise HTTPException(status_code=409, detail="Complete freshness, sorting and packaging checks before approving farmer quality.")
        if str(data.qualityCheck or "").strip().lower() != "passed":
            raise HTTPException(status_code=409, detail="Farmer quality check must pass before marking the portion packed.")
    if new_status == "ready_for_collection":
        if current != "packed":
            raise HTTPException(status_code=409, detail="Complete packing and pass the farmer quality check before marking this portion ready for pickup.")
        allocated_quantity = float(fulfillment.get("allocatedQuantityKg") or 0)
        packed_quantity = float(fulfillment.get("packedQuantityKg") or 0)
        stored_checklist = fulfillment.get("qualityChecklist") or {}
        if (
            str(fulfillment.get("qualityCheck") or "").strip().lower() != "passed"
            or abs(packed_quantity - allocated_quantity) > 0.01
            or any(stored_checklist.get(key) is not True for key in ("freshness", "sorting", "packaging"))
        ):
            raise HTTPException(status_code=409, detail="Packing quantity and farmer quality approval must be recorded before pickup.")
    
    # Keep farm-side milestones restricted to the assigned farmer. A warehouse
    # must not be able to accept or mark packing complete on the farmer's behalf.
    farmer_stage = new_status in ("accepted", "packing", "packed", "ready_for_collection", "cancelled")
    if farmer_stage and not (farmer_ok or admin_ok):
        raise HTTPException(status_code=403, detail="Only the assigned farmer can update farm preparation and pickup readiness")
    # Warehouse stages are authoritative warehouse operations. Farmers may
    # advance only their farm-side stages through collection.
    # Collection is a pickup-team action, never a farmer action. The farmer
    # can only make the portion ready; the assigned warehouse/pickup workflow
    # records physical collection through this status endpoint.
    if new_status == "collected" and not (warehouse_ok or admin_ok):
        raise HTTPException(status_code=403, detail="Only the assigned pickup/warehouse team can mark this portion collected")

    warehouse_stage = new_status in ("warehouse_received", "stored", "warehouse_rejected")
    if warehouse_stage:
        if role not in ("warehouse", "admin", "super_admin"):
            raise HTTPException(status_code=403, detail="Only the assigned warehouse can update warehouse fulfillment stages")
        request_for_warehouse = await request_repo.find_one({"_id": fulfillment["requestId"], "deletedAt": None})
        if not request_for_warehouse:
            raise HTTPException(status_code=404, detail="Event order not found")
        if role == "warehouse":
            manager_warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
            assigned_source_warehouse = str(fulfillment.get("sourceWarehouseId") or fulfillment.get("warehouseId") or request_for_warehouse.get("eventWarehouseId") or "")
            if not manager_warehouse or assigned_source_warehouse != str(manager_warehouse["_id"]):
                raise HTTPException(status_code=403, detail="This farm portion is not assigned to your source warehouse")

    # Warehouse milestones must be backed by the actual Incoming Stock
    # record. The status endpoint must not let a user skip physical receipt,
    # quality inspection, or storage by posting a later event status directly.
    if new_status in ("warehouse_received", "stored"):
        incoming_record = await incoming_stock_repository.find_one({
            "eventFulfillmentId": fulfillment["_id"],
            "deletedAt": None,
        })
        if not incoming_record:
            raise HTTPException(
                status_code=409,
                detail="No farm-collection shipment exists for this fulfillment. Mark the farmer portion ready for collection first.",
            )
        if not incoming_record.get("arrivedWarehouseAt"):
            raise HTTPException(
                status_code=409,
                detail="The shipment has not been physically marked as arrived at the assigned warehouse.",
            )
        incoming_status = str(incoming_record.get("status") or "").strip().lower()
        if new_status == "warehouse_received" and incoming_status not in ("received", "stored"):
            raise HTTPException(
                status_code=409,
                detail="Confirm the actual physical quantity in Incoming Stock before recording warehouse receipt.",
            )
        if new_status == "stored":
            if incoming_status != "stored" or str(incoming_record.get("qualityCheck") or "").lower() != "passed":
                raise HTTPException(
                    status_code=409,
                    detail="Approve the quality check and store the received portion in Incoming Stock before marking it stored.",
                )
            actual_received = incoming_record.get("quantityReceived")
            if actual_received is None:
                actual_received = incoming_record.get("receivedQuantity")
            if actual_received is None:
                actual_received = incoming_record.get("actualQuantityReceived")
            if float(actual_received or 0) + 1e-9 < float(fulfillment.get("allocatedQuantityKg") or 0):
                raise HTTPException(
                    status_code=409,
                    detail="The physically received quantity is below the reserved fulfillment quantity. Resolve the discrepancy before storage.",
                )

    from app.repositories.inventory_repository import inventory_repository

    # Stock becomes reserved only when the farmer explicitly accepts the portion.
    # Until then, merely listing/quoting/confirming the customer sourcing plan
    # must not reduce available quantity.
    if new_status == "accepted" and current == "pending_farmer_confirmation" and not fulfillment.get("inventoryReservedAt"):
        # Legacy fulfillments created before customer-confirmed stock holds still
        # reserve here; new fulfillments already hold stock from customer confirmation.
        reserved_ok = await inventory_repository.atomic_reserve(
            str(fulfillment["productId"]),
            float(fulfillment.get("allocatedQuantityKg") or 0),
        )
        if not reserved_ok:
            available_now = float(await InventoryService.get_available_stock(str(fulfillment["productId"])))
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "STOCK_SHORTAGE",
                    "productId": str(fulfillment["productId"]),
                    "productName": fulfillment.get("productName"),
                    "requestedQuantity": float(fulfillment.get("allocatedQuantityKg") or 0),
                    "availableQuantity": max(0.0, available_now),
                    "message": f"Only {max(0.0, available_now):g} kg is currently available. The customer must confirm an updated quantity.",
                },
            )
        fulfillment["inventoryReservedAt"] = datetime.utcnow()

    if new_status == "cancelled":
        if current not in ("pending_farmer_confirmation", "accepted"):
            raise HTTPException(status_code=400, detail="Event fulfillment can only be declined before packing starts")
        if fulfillment.get("inventoryReservedAt") and not fulfillment.get("inventoryFinalizedAt"):
            released = await inventory_repository.atomic_release(
                str(fulfillment["productId"]), float(fulfillment["allocatedQuantityKg"])
            )
            if not released:
                raise HTTPException(status_code=409, detail="Reserved stock could not be released safely")
    elif new_status != "pending_farmer_confirmation":
        try:
            if allowed.index(new_status) <= allowed.index(current):
                raise HTTPException(status_code=400, detail="Fulfillment cannot move backwards")
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid fulfillment state")

    # A warehouse "stored" event is the commit point for the reservation:
    # reserved stock becomes sold/committed only after physical receipt,
    # quality approval and storage. This is deliberately after collection.
    if new_status == "stored" and fulfillment.get("inventoryReservedAt") and not fulfillment.get("inventoryFinalizedAt"):
        confirmed = await inventory_repository.atomic_confirm(
            str(fulfillment["productId"]),
            float(fulfillment["allocatedQuantityKg"]),
        )
        if not confirmed:
            raise HTTPException(status_code=409, detail="Reserved stock could not be finalized; verify the warehouse quantity before storing")

    if new_status == "warehouse_rejected" and fulfillment.get("inventoryReservedAt") and not fulfillment.get("inventoryFinalizedAt"):
        released = await inventory_repository.atomic_release(
            str(fulfillment["productId"]),
            float(fulfillment["allocatedQuantityKg"]),
        )
        if not released:
            raise HTTPException(status_code=409, detail="Reserved stock could not be released safely")

    await event_fulfillment_repo.update({"_id": fulfillment["_id"]}, {
        "status": new_status,
        "updatedAt": datetime.utcnow(),
        **({"packingStartedAt": datetime.utcnow()} if new_status == "packing" else {}),
        **({
            "packedQuantityKg": float(data.packedQuantityKg),
            "qualityCheck": "passed",
            "qualityNotes": data.qualityNotes,
            "qualityChecklist": data.qualityChecklist,
            "packedAt": datetime.utcnow(),
        } if new_status == "packed" else {}),
        **({"inventoryReservedAt": fulfillment.get("inventoryReservedAt")} if fulfillment.get("inventoryReservedAt") else {}),
        **({"inventoryFinalizedAt": datetime.utcnow()} if new_status == "stored" and fulfillment.get("inventoryReservedAt") and not fulfillment.get("inventoryFinalizedAt") else {}),
        **({"inventoryReservedAt": None} if new_status in ("cancelled", "warehouse_rejected") else {}),
        "packingStatus": "started" if new_status == "packing" else "completed" if new_status in ("packed", "ready_for_collection", "collected") else fulfillment.get("packingStatus", "not_started"),
        "collectionStatus": "ready" if new_status == "ready_for_collection" else ("collected" if new_status == "collected" else fulfillment.get("collectionStatus", "pending")),
        "warehouseStatus": (
            "received" if new_status == "warehouse_received"
            else "stored" if new_status == "stored"
            else "rejected" if new_status == "warehouse_rejected"
            else fulfillment.get("warehouseStatus")
        ),
        "warehouseReceivedAt": datetime.utcnow() if new_status == "warehouse_received" else fulfillment.get("warehouseReceivedAt"),
        "storedAt": datetime.utcnow() if new_status == "stored" else fulfillment.get("storedAt"),
        "inventoryFinalizedAt": datetime.utcnow() if new_status == "stored" and not fulfillment.get("inventoryFinalizedAt") else fulfillment.get("inventoryFinalizedAt"),
        "inventoryFinalizationStatus": "confirmed" if new_status == "stored" else fulfillment.get("inventoryFinalizationStatus"),
    })
    fulfillment["status"] = new_status

    siblings = await event_fulfillment_repo.find_many({"requestId": fulfillment["requestId"], "deletedAt": None}, limit=500)
    statuses = [s.get("status") for s in siblings]
    if new_status in ("cancelled", "warehouse_rejected"):
        await request_repo.update({"_id": fulfillment["requestId"]}, {
            "eventSourcingStatus": "replacement_required",
            "eventDeliveryStatus": "replacement_required",
            "eventConsolidationStatus": "replacement_required",
            "updatedAt": datetime.utcnow(),
        })
    elif new_status == "ready_for_collection":
        request_for_job = await request_repo.find_one({"_id": fulfillment["requestId"], "deletedAt": None})
        await _ensure_event_warehouse_inbound(request_for_job, fulfillment)
        await request_repo.update({"_id": fulfillment["requestId"]}, {
            "eventDeliveryStatus": "collection_in_progress",
            "eventConsolidationStatus": "awaiting_farm_collection",
            "updatedAt": datetime.utcnow(),
        })
    elif new_status == "warehouse_received":
        await request_repo.update({"_id": fulfillment["requestId"]}, {
            "eventDeliveryStatus": "warehouse_receiving",
            "eventConsolidationStatus": "warehouse_receiving",
            "updatedAt": datetime.utcnow(),
        })
    elif statuses and all(s == "stored" for s in statuses):
        # Storage completes consolidation only. The final delivery job is
        # intentionally blocked until the receiving local hub confirms arrival.
        await request_repo.update({"_id": fulfillment["requestId"]}, {
            "eventDeliveryStatus": "awaiting_local_hub_dispatch",
            "eventConsolidationStatus": "consolidated",
            "updatedAt": datetime.utcnow(),
        })
        job_id = await _finalize_event_after_warehouse_storage(fulfillment["requestId"])
        if job_id:
            await request_repo.update({"_id": fulfillment["requestId"]}, {
                "eventDeliveryStatus": "delivery_partner_assignment",
                "eventDeliveryJobId": ObjectId(job_id),
                "updatedAt": datetime.utcnow(),
            })
    elif any(s == "ready_for_collection" for s in statuses):
        await request_repo.update({"_id": fulfillment["requestId"]}, {
            "eventDeliveryStatus": "collection_in_progress",
        })

    updated = await event_fulfillment_repo.find_one({"_id": fulfillment["_id"]})
    return {"success": True, "data": await _stringify_event_fulfillment(updated), "message": f"Event fulfillment updated to {new_status}"}


@router.get("/event-orders/{request_id}/summary")
async def event_order_summary(
    request_id: str,
    current_user: dict = Depends(get_current_user),
):
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Event order not found")
    if str(request.get("buyerUserId")) != str(current_user["_id"]) and current_user.get("role") not in ("admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Not allowed")

    rows = await event_fulfillment_repo.find_many({"requestId": request["_id"], "deletedAt": None}, limit=500)
    required_by_product = {
        str(item.get("name")): float(item.get("quantityKg") or 0)
        for item in request.get("items", [])
    }
    grouped = {}
    for row in rows:
        key = str(row.get("productName"))
        grouped.setdefault(key, {"requiredKg": required_by_product.get(key, 0), "allocatedKg": 0, "status": []})
        grouped[key]["allocatedKg"] += float(row.get("allocatedQuantityKg") or 0)
        grouped[key]["status"].append(row.get("status"))
    request = _stringify_request(request)
    request["fulfillmentSummary"] = grouped
    request["fulfillmentCount"] = len(rows)
    request["eventDeliveryStatus"] = request.get("eventDeliveryStatus", "not_started")
    request["eventSourcingStatus"] = request.get("eventSourcingStatus", "not_started")
    return {"success": True, "data": request}


@router.get("/event-orders/{request_id}/tracking")
async def bulk_order_tracking(
    request_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Unified customer tracking for event and one-time weekly bulk purchases."""
    try:
        oid = ObjectId(request_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid bulk request id")

    request = await request_repo.find_one({"_id": oid, "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Bulk order not found")
    role = current_user.get("role")
    if str(request.get("buyerUserId")) != str(current_user["_id"]) and role not in ("admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Not allowed")

    fulfillments = await event_fulfillment_repo.find_many(
        {"requestId": oid, "deletedAt": None},
        sort=[("createdAt", 1)],
        limit=500,
    )

    # Legacy/generic bulk orders are also linked to the same request. They are
    # included so the tracker works for older quote -> order records as well.
    bulk_orders = await order_repo.find_many(
        {"requestId": oid, "deletedAt": None},
        sort=[("createdAt", 1)],
        limit=500,
    )
    order_ids = [o.get("_id") for o in bulk_orders if o.get("_id")]

    delivery_repo = BaseRepository("delivery_jobs")
    delivery_jobs = await delivery_repo.find_many(
        {"$or": [{"orderId": {"$in": order_ids}} if order_ids else {"orderId": {"$exists": False}}, {"eventRequestId": oid}], "deletedAt": None},
        sort=[("createdAt", -1)],
        limit=200,
    )

    fulfillment_statuses = [str(f.get("status") or "") for f in fulfillments]
    # Intermediate consolidation-to-hub transfer completion is not the parent
    # customer's delivery completion. Only final customer delivery jobs advance
    # the parent to Delivered.
    final_delivery_jobs = [j for j in delivery_jobs if str(j.get("jobType") or "") not in ("event_hub_transfer", "event_source_transfer")]
    job_statuses = [str(j.get("status") or "") for j in final_delivery_jobs]
    order_statuses = [str(o.get("status") or "") for o in bulk_orders]
    sourcing_status = str(request.get("eventSourcingStatus") or "")
    delivery_status = str(request.get("eventDeliveryStatus") or "")
    consolidation_status = str(request.get("eventConsolidationStatus") or "")

    if request.get("status") == REQUEST_CANCELLED or "cancelled" in fulfillment_statuses:
        current_stage = "cancelled"
    elif any(s in ("delivered", "completed") for s in job_statuses + order_statuses):
        current_stage = "delivered"
    elif any(s in ("in_transit", "out_for_delivery", "picked_up") for s in job_statuses) or "out_for_delivery" in order_statuses or delivery_status in ("picked_up", "out_for_delivery"):
        current_stage = "out_for_delivery"
    elif any(s in ("accepted", "confirmed") for s in job_statuses) or delivery_status == "delivery_partner_assignment":
        current_stage = "delivery_partner"
    elif str(request.get("eventLocalHubStatus") or "") in ("in_transit", "arrived_at_hub") or delivery_status == "awaiting_local_hub_receipt":
        current_stage = "local_hub_receipt"
    elif any(s in ("dispatched", "ready_for_delivery") for s in job_statuses) or delivery_status == "ready_for_event_delivery":
        current_stage = "ready_for_delivery"
    elif any(s in ("accepted", "confirmed") for s in job_statuses) or delivery_status in ("delivery_partner_assignment", "delivery_partner_assigned"):
        current_stage = "delivery_partner"
    elif consolidation_status == "consolidation_in_transit" or delivery_status == "consolidation_in_transit":
        current_stage = "consolidation_transfer"
    elif consolidation_status in ("consolidated", "consolidation_ready") or (fulfillment_statuses and all(s == "collected" for s in fulfillment_statuses)):
        current_stage = "consolidation"
    elif any(s == "warehouse_received" for s in fulfillment_statuses) or delivery_status == "warehouse_receiving":
        current_stage = "warehouse_receiving"
    elif any(s == "ready_for_collection" for s in fulfillment_statuses) or delivery_status == "collection_in_progress":
        current_stage = "collection"
    elif any(s == "stored" for s in fulfillment_statuses) or delivery_status == "warehouse_stored":
        current_stage = "consolidation"
    elif any(s in ("packing", "packed") for s in fulfillment_statuses):
        current_stage = "packing"
    elif any(s == "accepted" for s in fulfillment_statuses) or delivery_status == "awaiting_farmer_confirmation":
        current_stage = "farmer_confirmation"
    elif sourcing_status == "confirmed":
        current_stage = "stock_reserved"
    elif sourcing_status in ("rfq_open", "plan_ready"):
        current_stage = "sourcing"
    else:
        current_stage = "order_created"

    def serialize_job(job):
        def convert(value):
            if isinstance(value, ObjectId):
                return str(value)
            if isinstance(value, dict):
                return {k: convert(v) for k, v in value.items()}
            if isinstance(value, list):
                return [convert(v) for v in value]
            return value
        result = convert(dict(job))
        result["id"] = str(result.pop("_id", ""))
        return result

    # Product-level summary preserves the single parent event order while
    # exposing requested, allocated, and outstanding quantities per product.
    product_summary = []
    for requested_item in request.get("items", []) or []:
        requested_name = str(requested_item.get("name") or "").strip()
        matching = [
            f for f in fulfillments
            if str(f.get("productName") or "").strip().casefold() == requested_name.casefold()
        ]
        requested_qty = float(requested_item.get("quantityKg") or 0)
        allocated_qty = sum(float(f.get("allocatedQuantityKg") or 0) for f in matching)
        product_summary.append({
            "productName": requested_name,
            "category": requested_item.get("category"),
            "qualityGrade": requested_item.get("qualityGrade"),
            "requestedQuantityKg": requested_qty,
            "allocatedQuantityKg": allocated_qty,
            "remainingQuantityKg": max(0.0, requested_qty - allocated_qty),
            "sourceCount": len(matching),
            "sourceStatuses": [
                {
                    "fulfillmentId": str(f.get("_id") or ""),
                    "farmerId": str(f.get("farmerId") or ""),
                    "farmName": f.get("farmName") or f.get("farmerName"),
                    "allocatedQuantityKg": float(f.get("allocatedQuantityKg") or 0),
                    "status": str(f.get("status") or "pending"),
                    "collectionStatus": str(f.get("collectionStatus") or "not_started"),
                    "warehouseStatus": str(f.get("warehouseStatus") or f.get("receiptStatus") or "not_received"),
                    "qualityStatus": str(f.get("qualityStatus") or "pending"),
                }
                for f in matching
            ],
            "status": (
                "not_sourced" if not matching else
                "complete" if allocated_qty >= requested_qty and all(
                    str(f.get("status") or "") not in ("cancelled", "rejected") for f in matching
                ) else
                "partially_sourced" if allocated_qty > 0 else "awaiting_allocation"
            ),
        })

    return {
        "success": True,
        "data": {
            "request": _stringify_request(dict(request)),
            "purchaseMode": request.get("purchaseMode") or "event",
            "productSummary": product_summary,
            "fulfillments": [await _stringify_event_fulfillment(dict(f)) for f in fulfillments],
            "orders": [await _stringify_order(dict(o)) for o in bulk_orders],
            "deliveryJobs": [serialize_job(j) for j in delivery_jobs],
            "deliveryVerificationCode": request.get("eventDeliveryVerificationCode") if role in ("customer", "business") else None,
            "currentStage": current_stage,
            "isActive": current_stage not in ("delivered", "cancelled"),
        },
    }

# ================== BULK / EVENT PAYMENTS ==================

def _event_payment_total(request: dict, fulfillments: list) -> float:
    """Derive the payable amount from server-side confirmed sourcing, never the browser."""
    explicit_total = request.get("confirmedTotalAmount") or request.get("totalAmount")
    if explicit_total is not None:
        try:
            amount = round(float(explicit_total), 2)
            if amount > 0:
                return amount
        except (TypeError, ValueError):
            pass
    # Confirmed sourcing rows retain the price-per-unit and allocated quantity.
    # This includes multi-farmer allocations without charging once per parent item.
    total = 0.0
    for row in fulfillments:
        qty = float(row.get("allocatedQuantityKg") or 0)
        unit_price = float(row.get("pricePerKg") or 0)
        total += qty * unit_price
    if total <= 0:
        plan = (request.get("eventSourcingPlan") or {}).get("plan") or []
        for product in plan:
            for allocation in product.get("allocations") or []:
                total += float(allocation.get("quantityKg") or 0) * float(allocation.get("pricePerKg") or 0)
    return round(total, 2)


@router.post("/requests/{request_id}/payment/create-intent")
async def create_bulk_event_payment_intent(
    request_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Create a Razorpay intent for the confirmed parent bulk/event request."""
    if not ObjectId.is_valid(request_id):
        raise HTTPException(status_code=400, detail="Invalid request ID")
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Bulk/event request not found")
    if str(request.get("buyerUserId")) != str(current_user["_id"]) and current_user.get("role") not in ("admin", "super_admin"):
        raise HTTPException(status_code=403, detail="You cannot pay for this request")
    if request.get("status") != REQUEST_AWARDED or request.get("eventSourcingStatus") != "confirmed":
        raise HTTPException(status_code=409, detail="Confirm sourcing before payment")
    if request.get("paymentStatus") == "paid":
        raise HTTPException(status_code=409, detail="This event order is already paid")

    fulfillments = await event_fulfillment_repo.find_many(
        {"requestId": ObjectId(request_id), "deletedAt": None}, skip=0, limit=2000
    )
    amount = _event_payment_total(request, fulfillments)
    if amount <= 0:
        raise HTTPException(status_code=409, detail="No confirmed payable total is available. Confirm product prices and event charges before collecting payment.")
    if not (settings.RAZORPAY_KEY_ID and settings.RAZORPAY_KEY_SECRET):
        raise HTTPException(status_code=503, detail="Online payment is unavailable until Razorpay keys are configured")

    payment_id = await payment_repository.create_payment({
        "orderId": ObjectId(request_id),
        "userId": ObjectId(str(current_user["_id"])),
        "amount": amount,
        "currency": "INR",
        "paymentMethod": "razorpay",
        "status": "pending",
        "paymentContext": "bulk_event",
        "bulkRequestId": ObjectId(request_id),
        "requestNumber": request.get("requestNumber"),
    })
    if not payment_id:
        raise HTTPException(status_code=500, detail="Could not create payment record")
    try:
        gateway_order = razorpay_client.order.create({
            "amount": int(round(amount * 100)),
            "currency": "INR",
            "receipt": f"bulk_{payment_id}",
            "notes": {"payment_id": payment_id, "bulk_request_id": request_id, "request_number": str(request.get("requestNumber") or "")},
        })
        await payment_repository.update_transaction_id(payment_id, gateway_order["id"])
    except Exception:
        logger.exception("Could not create Razorpay order for bulk request %s", request_id)
        await payment_repository.update_payment_status(payment_id, "failed", {"reason": "gateway_order_creation_failed"})
        raise HTTPException(status_code=503, detail="Could not start online payment. No payment has been taken.")

    return {
        "success": True,
        "data": {
            "paymentId": payment_id,
            "keyId": settings.RAZORPAY_KEY_ID,
            "razorpayOrderId": gateway_order["id"],
            "amount": gateway_order["amount"],
            "currency": gateway_order["currency"],
            "requestId": request_id,
            "requestNumber": request.get("requestNumber"),
            "paymentStatus": "pending",
        },
    }


@router.post("/requests/{request_id}/payment/verify")
async def verify_bulk_event_payment(
    request_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    """Verify the Razorpay signature, then mark the parent event request paid."""
    if not ObjectId.is_valid(request_id):
        raise HTTPException(status_code=400, detail="Invalid request ID")
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Bulk/event request not found")
    if str(request.get("buyerUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="You cannot verify payment for this request")
    payment_id = str(data.get("paymentId") or "")
    payment = await payment_repository.get_by_id(payment_id)
    if not payment or str(payment.get("bulkRequestId") or "") != request_id or str(payment.get("userId") or "") != str(current_user["_id"]):
        raise HTTPException(status_code=400, detail="Payment record does not belong to this event request")
    verified = await PaymentService.verify_razorpay_payment(
        payment_id,
        str(data.get("razorpayOrderId") or ""),
        str(data.get("razorpayPaymentId") or ""),
        str(data.get("razorpaySignature") or ""),
    )
    if not verified:
        raise HTTPException(status_code=400, detail="Payment verification failed")
    now = datetime.utcnow()
    await request_repo.update(
        {"_id": ObjectId(request_id)},
        {"paymentStatus": "paid", "paymentMethod": "online", "paidAt": now, "paidAmount": float(payment.get("amount") or 0), "paymentId": ObjectId(payment_id), "updatedAt": now},
    )
    return {"success": True, "data": {"requestId": request_id, "paymentId": payment_id, "paymentStatus": "paid", "paidAmount": float(payment.get("amount") or 0)}}


@router.post("/requests/{request_id}/payment/cod")
async def select_bulk_event_cod(
    request_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Record COD only for eligible small bulk/event requests; no online payment is implied."""
    if not ObjectId.is_valid(request_id):
        raise HTTPException(status_code=400, detail="Invalid request ID")
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Bulk/event request not found")
    if str(request.get("buyerUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="You cannot select payment for this request")
    if request.get("status") != REQUEST_AWARDED or request.get("eventSourcingStatus") != "confirmed":
        raise HTTPException(status_code=409, detail="Confirm sourcing before selecting COD")
    fulfillments = await event_fulfillment_repo.find_many({"requestId": ObjectId(request_id), "deletedAt": None}, skip=0, limit=2000)
    amount = _event_payment_total(request, fulfillments)
    # COD is intentionally limited by a server policy; larger events require prepayment.
    cod_limit = float(getattr(settings, "BULK_EVENT_COD_LIMIT_INR", 10000) or 10000)
    if amount <= 0 or amount > cod_limit or request.get("codEligible") is False:
        raise HTTPException(status_code=409, detail=f"Cash on Delivery is not available for this event order. Online full payment is required (COD limit ₹{cod_limit:,.0f}).")
    await request_repo.update(
        {"_id": ObjectId(request_id)},
        {"paymentStatus": "cod_pending", "paymentMethod": "cod", "codAmountDue": amount, "codEligible": True, "updatedAt": datetime.utcnow()},
    )
    return {"success": True, "data": {"requestId": request_id, "paymentStatus": "cod_pending", "paymentMethod": "cod", "amountDueAtDelivery": amount}}


# ================== AI RECOMMENDATION ==================

@router.post("/requests/{request_id}/ai-recommend")
async def ai_recommend(
    request_id: str,
    current_user: dict = Depends(get_current_user),
):
    """AI-assisted offer recommendation for the buyer (deterministic scoring)."""
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None})
    if not request:
        raise HTTPException(status_code=404, detail="Request not found")
    if str(request.get("buyerUserId")) != str(current_user["_id"]) and current_user.get("role") not in ("admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Not allowed")

    offers = await offer_repo.find_many({"requestId": ObjectId(request_id), "deletedAt": None})
    enriched = [await _stringify_offer(o) for o in offers]
    request = _stringify_request(request)
    return {"success": True, "data": await BulkOrderService.recommend(request, enriched)}