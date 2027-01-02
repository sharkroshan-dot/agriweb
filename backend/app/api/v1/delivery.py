from fastapi import APIRouter, Depends, HTTPException, status, Query, Body, UploadFile, File, Form
from typing import List, Optional
from typing import Dict, Any
from datetime import datetime, timedelta
from uuid import uuid4
from difflib import SequenceMatcher
import os
import re
import httpx
from bson import ObjectId
from pydantic import BaseModel, Field
from app.core.config import settings
from app.core.constants import INDIAN_DISTRICTS, INDIAN_STATES
from app.database.mongodb import MongoDB
from app.api.v1.auth import get_current_user
from app.schemas.delivery import (
    DeliveryPartnerResponse, DeliveryPartnerCreate, DeliveryPartnerUpdate,
    DeliveryLocationUpdate, RouteOptimizationRequest,
    RouteOptimizationResponse, DeliveryTrackingResponse,
    DeliveryStatus, DeliveryPartnerStatus, VehicleType
)
from app.schemas.order import OrderStatus
from app.services.delivery_service import DeliveryService
from app.services.order_service import geocode_address
from app.services.user_service import UserService
from app.services.farmer_service import FarmerService
from app.repositories.farmer_repository import farmer_repository
from app.services.payment_service import PaymentService
from app.repositories.delivery_assignment_repository import delivery_assignment_repository
from app.repositories.order_repository import order_repository
from app.repositories.product_repository import product_repository
from app.repositories.delivery_repository import delivery_repository
from app.repositories.warehouse_repository import warehouse_repository
from app.repositories.warehouse_pickup_team_repository import warehouse_pickup_team_repository
from app.repositories.warehouse_pickup_route_repository import warehouse_pickup_route_repository
from app.repositories.warehouse_collection_repository import warehouse_collection_repository
from app.services.warehouse_service import WarehouseService
from app.services.warehouse_pickup_route_service import serialize_route, enrich_route_assignment, enrich_pickup_route_display
from app.repositories.wallet_repository import wallet_repository, wallet_transaction_repository
from app.repositories.withdrawal_repository import withdrawal_repository
from app.repositories.cash_settlement_repository import cash_settlement_repository
from app.repositories.base_repository import BaseRepository
from app.services.delivery_job_service import (
    delivery_job_repository,
    serialize_job_for_partner,
    partner_commitment,
    passes_capacity,
    ACCEPTABLE_ORDER_STATUSES,
    build_job_document,
    format_customer_delivery_address,
    eligible_partners_for_job,
    JOB_DEFAULT_EXPIRY_MINUTES,
    passes_vehicle_type,
)
from app.repositories.delivery_job_repository import JOB_OPEN, JOB_ACCEPTED
from app.services.notification_service import NotificationService
from app.schemas.notification import NotificationType, NotificationPriority
from app.services.delivery_priority_service import calculate_order_delivery_priority
from app.services.delivery_availability_service import get_delivery_service_availability, estimate_fastest_eligibility
import logging

logger = logging.getLogger(__name__)

# ---------- Feature helpers ----------

class CODHandoverRequest(BaseModel):
    """A partner requests a facility receipt for a portion of outstanding COD cash."""
    settlementIds: List[str] = Field(..., min_length=1, max_length=200)
    amount: float = Field(..., gt=0)


class PODSubmit(BaseModel):
    recipientName: Optional[str] = None
    note: Optional[str] = None

class SupportMessageSend(BaseModel):
    conversationId: str
    content: str

class WithdrawEarningsRequest(BaseModel):
    amount: Optional[float] = None
    bankAccount: Optional[dict] = None

class ShareLinkResponse(BaseModel):
    shareToken: str
    shareUrl: str


class DeliveryFeeEstimateItem(BaseModel):
    productId: str
    quantity: float = 1.0


class DeliveryFeeEstimateRequest(BaseModel):
    items: List[DeliveryFeeEstimateItem]
    deliveryAddressId: Optional[str] = None
    coordinates: Optional[dict] = None
    method: Optional[str] = "farmer"
    orderAmount: Optional[float] = None


def _partner_user_id(current_user: dict) -> str:
    return str(current_user["_id"])


def _normalize_location(value) -> Optional[dict]:
    """Normalize legacy address coordinate formats to GeoJSON Point."""
    if not isinstance(value, dict):
        return None
    coordinates = value.get("coordinates")
    if isinstance(coordinates, (list, tuple)) and len(coordinates) >= 2:
        try:
            return {"type": "Point", "coordinates": [float(coordinates[0]), float(coordinates[1])]}
        except (TypeError, ValueError):
            return None
    lat = value.get("lat", value.get("latitude"))
    lng = value.get("lng", value.get("lon", value.get("longitude")))
    if lat is not None and lng is not None:
        try:
            return {"type": "Point", "coordinates": [float(lng), float(lat)]}
        except (TypeError, ValueError):
            return None
    return None


def _canonicalize_warehouse_place(district: Any, state: Any) -> tuple[str, str]:
    def canonical_name(value: Any, choices: List[str]) -> str:
        original = str(value or "").strip()
        if not original:
            return ""
        key = "".join(char.casefold() for char in original if char.isalnum())
        normalized_choices = {
            "".join(char.casefold() for char in choice if char.isalnum()): choice
            for choice in choices
        }
        if key in normalized_choices:
            return normalized_choices[key]
        closest = max(
            choices,
            key=lambda choice: SequenceMatcher(
                None,
                key,
                "".join(char.casefold() for char in choice if char.isalnum()),
            ).ratio(),
            default=original,
        )
        closest_key = "".join(char.casefold() for char in closest if char.isalnum())
        return closest if SequenceMatcher(None, key, closest_key).ratio() >= 0.82 else original

    raw_district = str(district or "").strip()
    raw_district = re.sub(r"\s+district$", "", raw_district, flags=re.IGNORECASE).strip()
    raw_state = str(state or "").strip()
    canonical_state = canonical_name(raw_state, INDIAN_STATES)
    if canonical_state not in INDIAN_DISTRICTS:
        canonical_state = ""

    district_options = (
        INDIAN_DISTRICTS[canonical_state]
        if canonical_state
        else list(dict.fromkeys(
            district_name
            for district_names in INDIAN_DISTRICTS.values()
            for district_name in district_names
        ))
    )
    canonical_district = canonical_name(raw_district, district_options)
    matched_states = [
        state_name
        for state_name, district_names in INDIAN_DISTRICTS.items()
        if any(district_name.casefold() == canonical_district.casefold() for district_name in district_names)
    ]
    if canonical_state not in matched_states and len(matched_states) == 1:
        canonical_state = matched_states[0]

    return canonical_district, canonical_state or raw_state


async def _get_partner_profile(partner_id: str) -> dict:
    return await delivery_repository.get_by_id(partner_id)


async def _resolve_pickup_location(order: dict) -> Optional[dict]:
    """Resolve the order's pickup (farm) location as a GeoJSON Point.

    Tries in order: pickup/farm location stored on the order, the farmer's
    profile farm location (geocoding the farm address if needed), then the
    product location from the first order item.
    """
    for key in ("pickupLocation", "farmLocation"):
        loc = order.get(key)
        if loc:
            normalized = _normalize_location(loc)
            if normalized:
                return normalized

    farmer_id = order.get("farmerId")
    profile = None
    if farmer_id:
        try:
            profile = await FarmerService.get_farmer_profile(str(farmer_id))
        except Exception:
            profile = None
        if profile:
            loc = profile.get("farmLocation") or profile.get("location")
            if loc:
                normalized = _normalize_location(loc)
                if normalized:
                    return normalized
            farm_address = profile.get("farmAddress")
            if farm_address:
                try:
                    geocoded = await geocode_address({
                        "address_line1": farm_address,
                        "address_line2": "",
                        "city": profile.get("farmCity", ""),
                        "state": profile.get("farmState", ""),
                        "zip_code": str(profile.get("farmPincode", "") or ""),
                        "country": "India",
                    })
                except Exception:
                    geocoded = None
                if geocoded:
                    return geocoded

    items = order.get("items") or []
    if items:
        product_id = items[0].get("productId")
        if product_id:
            try:
                from app.repositories.product_repository import product_repository
                product = await product_repository.get_by_id(str(product_id))
            except Exception:
                product = None
            if product:
                loc = product.get("location")
                if loc:
                    normalized = _normalize_location(loc)
                    if normalized:
                        return normalized
    return None


async def _resolve_pickup_info(order: dict) -> dict:
    """Pickup (farm) summary for an order: name, address and GeoJSON location."""
    farm_name = "Farm"
    farm_address = order.get("farmAddress") or ""
    farmer_id = order.get("farmerId")
    if farmer_id:
        try:
            profile = await FarmerService.get_farmer_profile(str(farmer_id))
        except Exception:
            profile = None
        if profile:
            farm_name = profile.get("farmName") or profile.get("ownerName") or "Farm"
            farm_address = profile.get("farmAddress") or farm_address
    return {
        "name": farm_name,
        "address": farm_address,
        "location": await _resolve_pickup_location(order),
    }


async def _enrich_assignment(assignment: dict) -> dict:
    """Add order + customer details to an assignment, shaped for the mobile UI."""
    assignment["id"] = str(assignment["_id"])
    oid = str(assignment["orderId"])
    order = await order_repository.get_by_id(oid)
    if not order:
        assignment["status"] = assignment.get("status")
        assignment["orderId"] = oid
        return assignment
    address = order.get("deliveryAddress") or {}
    normalized_location = (
        _normalize_location(address.get("location"))
        or _normalize_location(address.get("deliveryLocation"))
        or _normalize_location(address)
    )
    if normalized_location:
        address["location"] = normalized_location
    elif address:
        address_location = await geocode_address({
            "address_line1": address.get("addressLine1") or address.get("address_line1", ""),
            "address_line2": address.get("addressLine2") or address.get("address_line2", ""),
            "city": address.get("city", ""),
            "state": address.get("state", ""),
            "zip_code": address.get("zipCode") or address.get("zip_code", ""),
            "country": address.get("country", "India"),
        })
        if address_location:
            address["location"] = address_location
    assignment["orderNumber"] = order.get("orderNumber")
    assignment["totalAmount"] = order.get("totalAmount")
    assignment["paymentMethod"] = (
        order.get("paymentMethod")
        or (order.get("payment") or {}).get("method")
        or "cash"
    )
    assignment["address"] = address
    assignment["deliveryAddress"] = address
    assignment["pickup"] = await _resolve_pickup_info(order)
    assignment["items"] = order.get("items", [])
    # Resolve the buyer identity from the canonical customer/user record.
    # Farmer/farm names and email addresses are not customer display names.
    def _usable_customer_name(value: Any) -> str:
        if not isinstance(value, str):
            return ""
        name = " ".join(value.split()).strip()
        if not name or "@" in name or name.casefold() in {
            "customer", "unknown customer", "guest", "farm", "farmer",
            "customer name not provided", "customer details unavailable",
        }:
            return ""
        return name

    customer_profile = None
    customer_id = (
        order.get("customerId") or order.get("userId") or order.get("buyerUserId")
        or (order.get("customer") or {}).get("userId")
    )
    if customer_id:
        try:
            customer_profile = await UserService.get_user_by_id(str(customer_id))
        except Exception:
            logger.warning(
                "Could not resolve customer profile for delivery order %s",
                oid,
                exc_info=True,
            )

    profile_name = ""
    if customer_profile:
        profile_name = " ".join(
            part for part in (
                _usable_customer_name(customer_profile.get("firstName") or customer_profile.get("first_name")),
                _usable_customer_name(customer_profile.get("lastName") or customer_profile.get("last_name")),
            ) if part
        ).strip()
        profile_name = (
            profile_name
            or _usable_customer_name(customer_profile.get("fullName"))
            or _usable_customer_name(customer_profile.get("name"))
            or _usable_customer_name(customer_profile.get("displayName"))
            or _usable_customer_name(customer_profile.get("businessName"))
        )

    order_customer = order.get("customer") if isinstance(order.get("customer"), dict) else {}
    address_contact = address.get("contactName") if isinstance(address, dict) else None
    customer_name = (
        profile_name
        or _usable_customer_name(order.get("customerName"))
        or _usable_customer_name(order.get("buyerName"))
        or _usable_customer_name(order_customer.get("fullName"))
        or _usable_customer_name(order_customer.get("name"))
        or _usable_customer_name(address_contact)
        or "Customer"
    )
    assignment["customerName"] = customer_name
    assignment["customerId"] = str(customer_id) if customer_id else None
    assignment["earnings"] = order.get("deliveryCharge", 0)
    assignment["status"] = assignment.get("status") or order.get("orderStatus")
    priority_order = await calculate_order_delivery_priority(order, persist=True)
    assignment["priority"] = int(priority_order.get("priority", 1) or 1)
    assignment["priorityLabel"] = priority_order.get("priorityLabel") or "Normal"
    assignment["priorityReason"] = priority_order.get("priorityReason")
    assignment["deliveryDeadline"] = priority_order.get("deliveryDeadline")
    assignment["deliveryHoursRemaining"] = priority_order.get("deliveryHoursRemaining")
    assignment["freshnessDeadline"] = priority_order.get("freshnessDeadline")
    assignment["deadlinePassed"] = bool(priority_order.get("deadlinePassed", False))
    assignment["orderId"] = oid
    customer = None
    if order.get("customerId"):
        customer = await UserService.get_user_by_id(str(order["customerId"]))
    if customer:
        assignment["customerName"] = f"{customer.get('firstName', '')} {customer.get('lastName', '')}".strip()
        address_contact = (order.get("deliveryAddress") or {}).get("phoneNumber")
        address_alternative_contact = (order.get("deliveryAddress") or {}).get("alternativePhoneNumber")
        assignment["customerPhone"] = address_contact or customer.get("phone")
        assignment["customerAlternativePhone"] = address_alternative_contact or ""
    return assignment


async def _delivery_charge(order_id: str) -> float:
    """Delivery fee earned for an order."""
    try:
        order = await order_repository.get_by_id(order_id)
    except Exception:
        return 0.0
    return float(order.get("deliveryCharge", 0)) if order else 0.0


async def _partner_completed_deliveries(partner_id: str, user_id: str, limit: int = 1000) -> List[dict]:
    """Every delivered delivery for a partner.

    Merges delivered assignment records keyed by either the delivery profile id
    or the login user id, plus orders delivered directly without an assignment
    record, deduplicated by order id.
    """
    completed = []
    seen_order_ids = set()
    for key in dict.fromkeys((partner_id, user_id)):
        for a in await delivery_assignment_repository.get_by_delivery_partner(
            key, status=DeliveryStatus.DELIVERED, limit=limit
        ):
            order_id = str(a.get("orderId"))
            if not order_id or order_id in seen_order_ids:
                continue
            seen_order_ids.add(order_id)
            completed.append(a)
        for order in await order_repository.get_by_delivery_partner(
            key, status=OrderStatus.DELIVERED.value, limit=limit
        ):
            order_id = str(order["_id"])
            if order_id in seen_order_ids:
                continue
            seen_order_ids.add(order_id)
            order["orderId"] = order_id
            completed.append(order)
    return completed


def _delivery_completed_at(item: dict) -> Optional[datetime]:
    """Best-known completion timestamp for an assignment or order record."""
    if "deliveredAt" in item:
        return item.get("deliveredAt") or item.get("updatedAt")
    return item.get("completedAt") or item.get("updatedAt") or item.get("assignedAt")


async def _available_delivery_balance(partner_id: str, user_id: str) -> float:
    """Withdrawable balance = lifetime earned delivery fees minus withdrawals."""
    completed = await _partner_completed_deliveries(partner_id, user_id)
    total_earned = 0.0
    for item in completed:
        total_earned += await _delivery_charge(item.get("orderId"))
    total_withdrawn = 0.0
    for w in await withdrawal_repository.get_by_user_id(user_id, limit=1000):
        if w.get("status") not in ("failed", "cancelled"):
            total_withdrawn += float(w.get("amount", 0))
    return max(0.0, total_earned - total_withdrawn)

logger = logging.getLogger(__name__)
router = APIRouter()


def _warehouse_transfer_leg_key(row: Dict[str, Any]) -> tuple:
    """Stable key for one order's source→destination transfer leg."""
    order_id = str(row.get("orderId") or row.get("eventRequestId") or row.get("orderNumber") or "")
    source_id = str(row.get("sourceWarehouseId") or row.get("warehouseId") or "")
    destination_id = str(
        row.get("destinationWarehouseId")
        or row.get("targetWarehouseId")
        or row.get("toWarehouseId")
        or ""
    )
    if not order_id or not source_id or not destination_id:
        return ()
    return order_id, source_id, destination_id


def _normalize_warehouse_transfer_status(value: Any) -> str:
    raw = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")
    if raw in {
        "partner_assigned", "dispatched", "ready_for_dispatch", "transfer_pending",
        "destination_warehouse_transfer_assigned", "destination_warehouse_partner_assigned",
        "destination_warehouse_transfer_pending",
    }:
        return "assigned"
    if raw in {"collected_at_source", "source_collection_confirmed"}:
        return "collected_at_source"
    if raw in {
        "started", "destination_warehouse_in_transit",
        "destination_warehouse_transfer_in_transit", "transfer_in_transit",
    }:
        return "in_transit"
    if raw in {
        "destination_warehouse_arrived_pending_receipt", "destination_warehouse_arrived",
        "arrived", "arrived_warehouse", "arrived_at_warehouse", "arrival_recorded",
    }:
        return "arrived_at_destination"
    return raw


def _is_destination_receipt_confirmed_transfer(item: Dict[str, Any]) -> bool:
    """Return true only after the destination warehouse confirms physical receipt.

    Arrival statuses are deliberately not terminal: the delivery partner's
    Arrived at Destination action must leave the transfer visible until the
    receiving warehouse calls the explicit receive-at-destination endpoint.
    Prefer this transfer record's own status over copied parent-order fields so
    an earlier warehouse leg cannot hide a newly assigned leg.
    """
    current_status = _normalize_warehouse_transfer_status(
        item.get("status") or item.get("transferStatus") or item.get("warehouseFulfillmentStage")
    )
    return current_status in {
        "received_at_destination",
        "destination_warehouse_received",
        "warehouse_received",
        "receipt_confirmed",
        "received",
    }


def _active_transfer_status_from_legs(existing_leg: Dict[str, Any], fallback_status: str) -> str:
    """Prefer the exact source→destination leg over stale parent/shipment state."""
    existing_status = _normalize_warehouse_transfer_status(
        existing_leg.get("status")
        or existing_leg.get("transferStatus")
        or existing_leg.get("warehouseFulfillmentStage")
    )
    if existing_status in {
        "assigned", "collected_at_source", "in_transit", "arrived_at_destination",
        "received_at_destination", "destination_warehouse_received", "received",
        "stored", "approved", "completed",
    }:
        return existing_status
    return fallback_status

# B2B fulfillment orders live in their own collection; do not update them through
# order_repository (the customer marketplace orders collection).
b2b_order_repository = BaseRepository("b2b_orders")


@router.post("/availability", response_model=dict)
async def delivery_availability(
    request: DeliveryFeeEstimateRequest,
    current_user: dict = Depends(get_current_user),
) -> dict:
    """Check whether delivery partners can currently serve this destination."""
    destination = _normalize_location(request.coordinates) if request.coordinates else None
    if not destination and request.deliveryAddressId:
        try:
            from app.repositories.address_repository import address_repository
            address = await address_repository.get_address_by_id(
                request.deliveryAddressId, str(current_user["_id"])
            )
            destination = _normalize_location((address or {}).get("location"))
            if not destination and address:
                destination = await geocode_address(address)
        except Exception:
            destination = None
    result = await get_delivery_service_availability(destination=destination)
    return {"success": True, "data": result}


@router.post("/fee-estimate", response_model=dict)
async def delivery_fee_estimate(
    request: DeliveryFeeEstimateRequest,
    current_user: dict = Depends(get_current_user),
) -> dict:
    """Estimate the delivery fee for a set of items before checkout.

    Resolves the farmer origin from the product / farmer profile (geocoding the
    farm address if needed) and the destination from the saved delivery address
    or supplied coordinates (geocoding the address if needed). Every address
    therefore produces its own distance-based rate. The value shown here is
    re-computed and locked when the order is placed.
    """
    from app.services.delivery_fee_service import delivery_fee_service
    from app.services.order_service import _resolve_tracking_origin

    destination = _normalize_location(request.coordinates) if request.coordinates else None
    address = None
    if not destination and request.deliveryAddressId:
        try:
            from app.repositories.address_repository import address_repository
            address = await address_repository.get_address_by_id(
                request.deliveryAddressId, str(current_user["_id"])
            )
            destination = _normalize_location((address or {}).get("location"))
        except Exception:
            address = None
            destination = None
    if not destination and address:
        try:
            destination = await geocode_address({
                "address_line1": address.get("address_line1") or address.get("addressLine1", ""),
                "address_line2": address.get("address_line2") or address.get("addressLine2"),
                "city": address.get("city", ""),
                "state": address.get("state", ""),
                "zip_code": address.get("zip_code") or address.get("zipCode", ""),
                "country": address.get("country", ""),
            })
        except Exception:
            destination = None

    farmer_id = None
    product_farm_district = ""
    weight_kg = 0.0
    order_amount = None
    product_ids = []
    for item in request.items:
        try:
            product = await product_repository.get_by_id(item.productId)
        except Exception:
            product = None
        if not product:
            continue
        farmer_id = farmer_id or product.get("farmerId")
        product_farm_district = product_farm_district or str(
            product.get("farmDistrict") or product.get("farmerDistrict")
            or product.get("district") or product.get("farmCity")
            or product.get("farmerCity") or ""
        ).strip()
        product_ids.append(item.productId)
        qty = float(item.quantity or 0)
        weight_kg += qty
        price = product.get("price") or product.get("salePrice") or product.get("pricePerKg")
        if price is not None:
            order_amount = (order_amount or 0.0) + float(price) * qty

    if request.orderAmount is not None:
        order_amount = float(request.orderAmount)

    origin = None
    if farmer_id or product_ids:
        try:
            origin = await _resolve_tracking_origin({
                "farmerId": farmer_id,
                "items": [{"productId": pid} for pid in product_ids],
            })
        except Exception:
            origin = None

    method = (request.method or "farmer").lower()
    if method not in ("farmer", "partner", "pickup", "bulk"):
        method = "farmer"

    farmer_profile = None
    if farmer_id:
        try:
            # Product.farmerId stores the farmer profile document ID. Resolve
            # that document first; get_farmer_profile expects a user ID and
            # otherwise silently leaves route_type unset for valid products.
            from app.repositories.farmer_repository import farmer_repository
            farmer_profile = await farmer_repository.get_by_id(str(farmer_id))
            if not farmer_profile:
                farmer_profile = await FarmerService.get_farmer_profile(str(farmer_id))
        except Exception:
            farmer_profile = None

    farm_district = str(
        (farmer_profile or {}).get("farmDistrict")
        or (farmer_profile or {}).get("district")
        or (farmer_profile or {}).get("farmCity")
        or (farmer_profile or {}).get("city")
        or product_farm_district
        or ""
    ).strip()
    address_record = address or {}
    customer_district = str(
        address_record.get("deliveryDistrict")
        or address_record.get("district")
        or address_record.get("districtName")
        or ""
    ).strip()
    # Saved addresses often store the village in city and the district in
    # address_line2 (e.g. "Chettikulam, Perambalur"). Resolve an exact known
    # district from all address text before falling back to the locality.
    if not customer_district:
        address_text = " ".join(str(address_record.get(key) or "") for key in (
            "address_line1", "addressLine1", "address_line2", "addressLine2",
            "city", "town", "locality",
        )).casefold()
        state_name = str(address_record.get("state") or "").strip()
        known_districts = INDIAN_DISTRICTS.get(state_name, [])
        for known_district in known_districts:
            if re.search(rf"(?<![a-z]){re.escape(known_district.casefold())}(?![a-z])", address_text):
                customer_district = known_district
                break
    if not customer_district:
        customer_district = str(address_record.get("city") or address_record.get("town") or "").strip()

    def normalize_district(value: str) -> str:
        normalized = re.sub(r"\s+district$", "", str(value or "").strip().casefold())
        normalized = re.sub(r"[^a-z0-9]", "", normalized)
        aliases = {
            "trichy": "tiruchirappalli",
            "tiruchirapalli": "tiruchirappalli",
            "tiruchirappalli": "tiruchirappalli",
        }
        return aliases.get(normalized, normalized)

    # Customer tariffs are classified against the assigned fulfilment
    # warehouse district, not the farmer's locality or road distance.
    warehouse_district = ""
    try:
        from app.services.order_service import OrderService
        warehouse_id = await OrderService.get_farmer_warehouse(str(farmer_id))
        if warehouse_id:
            warehouse = await warehouse_repository.get_by_id(str(warehouse_id))
            warehouse_address = (warehouse or {}).get("address") or {}
            if isinstance(warehouse_address, str):
                warehouse_address = {}
            warehouse_district = str(
                (warehouse or {}).get("district")
                or (warehouse or {}).get("districtName")
                or warehouse_address.get("district")
                or warehouse_address.get("districtName")
                or warehouse_address.get("city")
                or (warehouse or {}).get("city")
                or ""
            ).strip()
    except Exception as exc:
        logger.warning("Could not resolve fulfilment warehouse district for delivery quote: %s", exc)

    source_district = farm_district or warehouse_district
    normalized_source_district = normalize_district(source_district)
    normalized_customer_district = normalize_district(customer_district)
    route_type = (
        "same_district"
        if normalized_source_district and normalized_customer_district
        and normalized_source_district == normalized_customer_district
        else "inter_district"
        if normalized_source_district and normalized_customer_district
        else None
    )
    logger.info(
        "Checkout delivery district comparison: farmer_id=%s product_district=%r farmer_profile_district=%r warehouse_district=%r customer_district=%r normalized_source=%r normalized_customer=%r route_type=%r distance_origin_resolved=%s",
        farmer_id, product_farm_district, farm_district, warehouse_district,
        customer_district, normalized_source_district, normalized_customer_district,
        route_type, bool(origin),
    )
    quote = await delivery_fee_service.calculate_delivery_fee(
        from_location=origin,
        to_location=destination,
        weight_kg=weight_kg,
        method=method,
        order_amount=order_amount,
        route_type=route_type,
    )
    return {
        "success": True,
        "data": {
            "method": quote["method"],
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
            "routeType": quote.get("routeType"),
            "districtComparison": {
                "sourceDistrict": source_district or None,
                "customerDistrict": customer_district or None,
                "routeType": route_type,
            },
            "pricingBand": quote.get("pricingBand"),
            **(await get_delivery_service_availability(destination=destination)),
            **estimate_fastest_eligibility(distance_km=quote.get("distanceKm")),
        },
    }


def _serialize_delivery_data(value):
    """Convert MongoDB values before returning delivery data as JSON."""
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, dict):
        return {key: _serialize_delivery_data(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_serialize_delivery_data(item) for item in value]
    return value

async def _get_or_create_partner(user_id: str) -> dict:
    profile = await DeliveryService.get_delivery_partner(user_id)
    if profile:
        return profile
    dummy = DeliveryPartnerCreate(
        userId=user_id,
        vehicleType=VehicleType.BIKE,
        vehicleNumber="PENDING"
    )
    created = await DeliveryService.create_delivery_partner(user_id, dummy)
    if created:
        return created
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Failed to create delivery partner profile"
    )

@router.get("/me", response_model=DeliveryPartnerResponse)
async def get_my_delivery_profile(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "delivery":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only delivery partners can access this endpoint"
        )
    
    profile = await _get_or_create_partner(str(current_user["_id"]))
    
    user = await UserService.get_user_by_id(str(current_user["_id"]))
    if user:
        profile["name"] = f"{user.get('firstName', '')} {user.get('lastName', '')}"
        profile["phone"] = user.get("phone")
        profile["email"] = user.get("email")

    # The delivery profile MongoDB _id is the canonical Partner ID.
    partner_id = str(profile.get("_id") or profile.get("id") or "")
    if not partner_id:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Delivery partner profile is missing its record ID",
        )
    profile["id"] = partner_id
    profile["partnerId"] = partner_id
    display_id = await delivery_repository.ensure_display_id(partner_id)
    if not display_id:
        raise HTTPException(status_code=500, detail="Could not assign a delivery partner display ID")
    profile["displayId"] = display_id
    # Normalize legacy MongoDB profile documents before response validation.
    # Older records store userId as ObjectId and createdAt instead of joinedDate.
    if profile.get("userId") is not None:
        profile["userId"] = str(profile["userId"])
    if not profile.get("joinedDate"):
        profile["joinedDate"] = profile.get("createdAt") or datetime.utcnow()
    
    # Add verification status from driving license document
    driving_license = profile.get("drivingLicense") or {}
    driving_license_status = str(driving_license.get("status") or "not_submitted")
    profile["isVerified"] = bool(profile.get("isVerified") or driving_license_status == "verified")
    profile["verificationStatus"] = driving_license_status
    
    return profile

@router.put("/me", response_model=DeliveryPartnerResponse)
async def update_my_delivery_profile(
    data: DeliveryPartnerUpdate,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only delivery partners can update their profile"
        )
    
    profile = await _get_or_create_partner(str(current_user["_id"]))
    
    updated = await DeliveryService.update_delivery_partner(
        str(profile["_id"]),
        data
    )
    
    if not updated:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to update profile"
        )
    
    updated["id"] = str(updated["_id"])
    return updated

@router.put("/me/location")
async def update_my_location(
    location: DeliveryLocationUpdate,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only delivery partners can update location"
        )
    
    profile = await _get_or_create_partner(str(current_user["_id"]))
    
    success = await DeliveryService.update_location(
        str(profile["_id"]),
        location.latitude,
        location.longitude
    )
    
    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to update location"
        )
    
    return {
        "success": True,
        "message": "Location updated successfully"
    }

@router.put("/me/status")
async def update_my_status(
    status: DeliveryStatus = Body(..., embed=True),
    is_available: bool = Body(True, embed=True),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only delivery partners can update status"
        )
    
    profile = await _get_or_create_partner(str(current_user["_id"]))
    
    success = await DeliveryService.update_status(
        str(profile["_id"]),
        status,
        is_available
    )
    
    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to update status"
        )
    
    return {
        "success": True,
        "message": f"Status updated to {status}"
    }

@router.get("/me/dashboard")
async def get_my_dashboard(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "delivery":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only delivery partners can access dashboard"
        )
    
    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])
    user_id = str(current_user["_id"])
    
    today = datetime.utcnow()

    async def _fetch_all(key: str) -> list:
        seen = set()
        result = []
        assignments = await DeliveryService.get_partner_deliveries(key)
        for a in assignments:
            oid = str(a["orderId"])
            seen.add(oid)
            a["id"] = str(a["_id"])
            order = await order_repository.get_by_id(str(a["orderId"]))
            if order:
                priority_order = await calculate_order_delivery_priority(order, persist=True)
                a["priority"] = int(priority_order.get("priority", 1) or 1)
                a["priorityLabel"] = priority_order.get("priorityLabel") or "Normal"
                a["priorityReason"] = priority_order.get("priorityReason")
                a["deliveryDeadline"] = priority_order.get("deliveryDeadline")
                a["deliveryHoursRemaining"] = priority_order.get("deliveryHoursRemaining")
                a["freshnessDeadline"] = priority_order.get("freshnessDeadline")
                a["deadlinePassed"] = bool(priority_order.get("deadlinePassed", False))
            result.append(a)
        orders = await order_repository.get_by_delivery_partner(key)
        for o in orders:
            oid = str(o["_id"])
            if oid in seen:
                continue
            seen.add(oid)
            o["id"] = oid
            o["orderId"] = oid
            o["status"] = o.get("orderStatus")
            result.append(o)
        return result

    all_deliveries = await _fetch_all(partner_id)
    if not all_deliveries:
        all_deliveries = await _fetch_all(user_id)
    if not all_deliveries:
        unassigned = await order_repository.find_many({"deliveryPartnerId": None, "deletedAt": None})
        for o in unassigned:
            o["id"] = str(o["_id"])
            o["orderId"] = str(o["_id"])
            o["status"] = o.get("orderStatus", "pending")
            all_deliveries.append(o)

    stats = await DeliveryService.get_delivery_stats(partner_id)
    route = await DeliveryService.get_partner_route(partner_id, today)

    user = await UserService.get_user_by_id(user_id)
    name = ""
    if user:
        name = f"{user.get('firstName', '')} {user.get('lastName', '')}".strip()
        last_login = user.get("lastLoginAt")
    else:
        last_login = None

    completed_count = len([d for d in all_deliveries if d.get("status") in ("delivered", "completed")])
    pending_count = len([d for d in all_deliveries if d.get("status") not in ("delivered", "completed", "cancelled")])

    return {
        "success": True,
        "data": {
            "id": partner_id,
            "name": name,
            "todayEarnings": stats.get("todayEarnings", 0),
            "weekEarnings": stats.get("weekEarnings", 0),
            "onTimeRate": stats.get("onTimeDelivery", 95),
            "pendingDeliveries": pending_count,
            "completedDeliveries": completed_count,
            "rating": stats.get("averageRating", profile.get("rating", 0)),
            "ratingCount": stats.get("ratingCount", profile.get("ratingCount", 0)),
            "ratingSummary": stats.get("ratingSummary", {}),
            "isAvailable": profile.get("isAvailable", True),
            "status": profile.get("status"),
            "totalDeliveries": stats.get("totalDeliveries", 0),
            "todayDeliveries": all_deliveries[:20],
            "lastLoginAt": last_login
        }
    }

@router.get("/me/today")
async def get_my_today_deliveries(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "delivery":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only delivery partners can access this endpoint"
        )

    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])
    user_id = str(current_user["_id"])

    async def _fetch_and_enrich(delivery_partner_key: str) -> list:
        seen = set()
        result = []

        assignments = await DeliveryService.get_partner_deliveries(delivery_partner_key)
        for a in assignments:
            oid = str(a["orderId"])
            if oid in seen:
                continue
            seen.add(oid)
            result.append(await _enrich_assignment(a))

        orders = await order_repository.get_by_delivery_partner(delivery_partner_key)
        for o in orders:
            oid = str(o["_id"])
            if oid in seen:
                continue
            seen.add(oid)
            o["orderId"] = oid
            result.append(await _enrich_assignment(o))

        return result

    enriched = await _fetch_and_enrich(partner_id)
    if not enriched:
        enriched = await _fetch_and_enrich(user_id)



    return _serialize_delivery_data({
        "success": True,
        "data": {
            "deliveries": enriched,
            "count": len(enriched)
        }
    })

@router.get("/me/history")
async def get_my_delivery_history(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    status_filter: str = Query("all", alias="status"),
    current_user: dict = Depends(get_current_user)
):
    """Return terminal delivery records for the authenticated partner."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access this endpoint")

    allowed_filters = {"all", "delivered", "failed", "returned", "cancelled"}
    requested_status = (status_filter or "all").lower()
    if requested_status not in allowed_filters:
        raise HTTPException(status_code=400, detail="Invalid delivery history status")

    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_ids = [str(profile["_id"]), str(current_user["_id"])]

    async def _fetch_history(partner_id: str) -> list:
        # Keep the original delivered query path intact; it is the established
        # path that populated the previous history screen.
        status_map = {
            "delivered": DeliveryStatus.DELIVERED,
            "failed": DeliveryStatus.FAILED,
            "cancelled": DeliveryStatus.CANCELLED,
        }
        records_by_order = {}
        for label, enum_status in status_map.items():
            assignments = await DeliveryService.get_partner_deliveries(
                partner_id, status=enum_status, skip=0, limit=1000
            )
            for assignment in assignments:
                oid = str(assignment.get("orderId") or "")
                if oid:
                    records_by_order[oid] = (assignment, label)

        # Also include matching order documents for legacy records where the
        # assignment row is missing or status was only written to the order.
        for label in ("delivered", "failed", "cancelled", "returned"):
            try:
                orders = await order_repository.get_by_delivery_partner(
                    partner_id, skip=0, limit=1000, status=label
                )
            except Exception:
                orders = []
            for order in orders:
                oid = str(order.get("_id") or "")
                if oid and oid not in records_by_order:
                    records_by_order[oid] = (None, label)

        # Return records are stored under differing workflow labels in older
        # orders; include only explicitly return-labelled order statuses.
        for label in ("return_requested", "returning", "returned"):
            try:
                orders = await order_repository.get_by_delivery_partner(
                    partner_id, skip=0, limit=1000, status=label
                )
            except Exception:
                orders = []
            for order in orders:
                oid = str(order.get("_id") or "")
                if oid:
                    records_by_order[oid] = (None, "returned")

        enriched = []
        for oid, (assignment, label) in records_by_order.items():
            order = await order_repository.get_by_id(oid)
            item = dict(assignment or order or {})
            item["id"] = str((assignment or {}).get("_id") or oid)
            item["orderId"] = oid
            item["historyStatus"] = label
            if order:
                item["orderNumber"] = order.get("orderNumber")
                item["totalAmount"] = order.get("totalAmount")
                item["deliveryAddress"] = order.get("deliveryAddress")
                item["items"] = order.get("items", [])
                item["paymentMethod"] = order.get("paymentMethod")
                item["deliveredAt"] = order.get("deliveredAt") or (assignment or {}).get("completedAt")
                customer_id = order.get("customerId")
                if customer_id:
                    customer = await UserService.get_user_by_id(str(customer_id))
                    if customer:
                        item["customerName"] = f"{customer.get('firstName', '')} {customer.get('lastName', '')}".strip()
                        item["customerPhone"] = customer.get("phone")
            enriched.append(item)
        return enriched

    records = await _fetch_history(partner_ids[0])
    if not records:
        records = await _fetch_history(partner_ids[1])

    counts = {
        "all": len(records),
        "delivered": sum(1 for item in records if item.get("historyStatus") == "delivered"),
        "failed": sum(1 for item in records if item.get("historyStatus") == "failed"),
        "returned": sum(1 for item in records if item.get("historyStatus") == "returned"),
        "cancelled": sum(1 for item in records if item.get("historyStatus") == "cancelled"),
    }
    filtered = records if requested_status == "all" else [
        item for item in records if item.get("historyStatus") == requested_status
    ]

    def _history_sort_value(item):
        value = item.get("deliveredAt") or item.get("completedAt") or item.get("updatedAt") or item.get("createdAt")
        if isinstance(value, datetime):
            return value.timestamp()
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
            except (ValueError, TypeError):
                return 0
        return 0

    filtered.sort(key=_history_sort_value, reverse=True)
    skip = (page - 1) * limit
    return _serialize_delivery_data({
        "success": True,
        "data": {
            "deliveries": filtered[skip:skip + limit],
            "count": len(filtered),
            "counts": counts,
            "page": page,
            "limit": limit
        }
    })

@router.get("/me/profile")
async def get_my_profile(current_user: dict = Depends(get_current_user)):
    """Returns the delivery partner profile shaped for the mobile app."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access this endpoint")

    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])
    user_id = str(current_user["_id"])

    user = await UserService.get_user_by_id(user_id)
    name = ""
    email = ""
    phone = ""
    if user:
        name = f"{user.get('firstName', '')} {user.get('lastName', '')}".strip()
        email = user.get("email") or ""
        phone = user.get("phone") or ""

    display_id = await delivery_repository.ensure_display_id(partner_id)
    if not display_id:
        raise HTTPException(status_code=500, detail="Could not assign a delivery partner display ID")

    stats = await delivery_repository.get_partner_stats(partner_id)
    driving_license = profile.get("drivingLicense") or {}
    driving_license_status = str(driving_license.get("status") or "not_submitted")

    return {
        "success": True,
        "data": {
            "id": partner_id,
            "partnerId": partner_id,
            "displayId": display_id,
            "name": name,
            "email": email,
            "phone": phone,
            "isAvailable": profile.get("isAvailable", True),
            "status": profile.get("status", "offline"),
            "rating": profile.get("rating", 0),
            "totalDeliveries": stats.get("totalDeliveries", 0),
            "totalEarnings": stats.get("totalEarnings", 0),
            "onTimeDelivery": stats.get("onTimeDelivery", 0),
            "vehicle": {
                "type": (profile.get("vehicleType") or "bike").title(),
                "registrationNo": profile.get("vehicleNumber") or "N/A",
                "model": profile.get("vehicleModel") or "N/A",
            },
            "drivingLicense": _serialize_delivery_data(driving_license),
            "isVerified": bool(profile.get("isVerified") or driving_license_status == "verified"),
            "verificationStatus": driving_license_status
        }
    }


# ---------- Driving licence document (security verification) ----------

@router.post("/me/documents/driving-license")
async def upload_driving_license(
    photo: UploadFile = File(...),
    licenseNumber: str = Body("", embed=True),
    expiryDate: str = Body("", embed=True),
    current_user: dict = Depends(get_current_user)
):
    """Upload a delivery partner's driving licence photocopy for verification.

    Multipart form fields: `photo` (required image), optional `licenseNumber`
    and `expiryDate` (ISO date string). The document is stored on the partner's
    delivery profile with `status: "submitted"` until an admin reviews it.
    """
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can upload documents")

    from app.utils.file_security import validate_upload, UploadValidationError

    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])

    upload_dir = settings.UPLOAD_DIR
    os.makedirs(upload_dir, exist_ok=True)
    content = await photo.read()
    try:
        ext = validate_upload(
            photo.filename or "dl",
            content,
            content_type=photo.content_type,
            max_bytes=settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024,
        )
    except UploadValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    filename = f"dl-{uuid4().hex}{ext}"
    filepath = os.path.join(upload_dir, filename)
    with open(filepath, "wb") as f:
        f.write(content)

    driving_license = {
        "photoUrl": f"/uploads/{filename}",
        "licenseNumber": licenseNumber.strip() or None,
        "expiryDate": expiryDate.strip() or None,
        "status": "submitted",
        "uploadedAt": datetime.utcnow(),
    }
    success = await delivery_repository.update(
        {"_id": ObjectId(partner_id)},
        {"drivingLicense": driving_license}
    )
    if not success:
        raise HTTPException(status_code=400, detail="Failed to save driving licence")

    return {
        "success": True,
        "data": _serialize_delivery_data(driving_license),
        "message": "Driving licence submitted for verification"
    }


@router.get("/admin/documents")
async def get_driver_documents(
    status: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user)
):
    """List delivery partners who submitted a driving licence, newest first."""
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only admins can access this endpoint")

    partners = await delivery_repository.find_many(
        {"drivingLicense": {"$exists": True}, "deletedAt": None},
        limit=200,
        sort=[("drivingLicense.uploadedAt", -1)]
    )

    documents = []
    for partner in partners:
        doc = partner.get("drivingLicense") or {}
        if status and doc.get("status") != status:
            continue
        user = await UserService.get_user_by_id(str(partner.get("userId")))
        documents.append({
            "id": str(partner["_id"]),
            "userId": str(partner.get("userId")),
            "name": f"{user.get('firstName', '')} {user.get('lastName', '')}".strip() if user else "Delivery partner",
            "phone": user.get("phone") if user else None,
            "vehicleNumber": partner.get("vehicleNumber"),
            "isVerified": partner.get("isVerified", False),
            "drivingLicense": _serialize_delivery_data(doc),
        })

    return {"success": True, "data": {"documents": documents, "count": len(documents)}}


@router.put("/admin/documents/{partner_id}/verify")
async def verify_driver_document(
    partner_id: str,
    remark: Optional[str] = Body(None, embed=True),
    current_user: dict = Depends(get_current_user)
):
    """Approve a delivery partner's driving licence document."""
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only admins can verify documents")

    partner = await delivery_repository.get_by_id(partner_id)
    if not partner or not partner.get("drivingLicense"):
        raise HTTPException(status_code=404, detail="Document not found")

    doc = partner["drivingLicense"]
    doc["status"] = "verified"
    doc["verifiedAt"] = datetime.utcnow()
    if remark:
        doc["remark"] = remark
    success = await delivery_repository.update(
        {"_id": ObjectId(partner_id)},
        {"drivingLicense": doc, "isVerified": True}
    )
    if not success:
        raise HTTPException(status_code=400, detail="Failed to update document")

    return {"success": True, "data": _serialize_delivery_data(doc), "message": "Driving licence verified"}


@router.put("/admin/documents/{partner_id}/reject")
async def reject_driver_document(
    partner_id: str,
    remark: Optional[str] = Body(None, embed=True),
    current_user: dict = Depends(get_current_user)
):
    """Reject a delivery partner's driving licence document."""
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only admins can reject documents")

    partner = await delivery_repository.get_by_id(partner_id)
    if not partner or not partner.get("drivingLicense"):
        raise HTTPException(status_code=404, detail="Document not found")

    doc = partner["drivingLicense"]
    doc["status"] = "rejected"
    if remark:
        doc["remark"] = remark
    success = await delivery_repository.update(
        {"_id": ObjectId(partner_id)},
        {"drivingLicense": doc}
    )
    if not success:
        raise HTTPException(status_code=400, detail="Failed to update document")

    return {"success": True, "data": _serialize_delivery_data(doc), "message": "Driving licence rejected"}


@router.get("/assignments")
async def get_my_assignments(
    status: str = Query("assigned"),
    limit: int = Query(50, ge=1, le=100),
    lat: Optional[float] = Query(None, ge=-90, le=90),
    lng: Optional[float] = Query(None, ge=-180, le=180),
    current_user: dict = Depends(get_current_user)
):
    """List the partner's assignments, optionally filtered by status (comma-separated).

    Pass `lat` and `lng` (the partner's current location) to also compute
    `pickupDistance` (current location -> farm) and `deliveryDistance`
    (farm -> delivery address).
    """
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access this endpoint")

    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])
    user_id = str(current_user["_id"])

    statuses = [s.strip().lower() for s in status.split(",") if s.strip()]

    # Older records may store either the delivery-profile id or the login
    # user's id. Read both keys and merge them so assigned orders are not
    # silently missing from the delivery workbench.
    assignments = []
    seen_assignment_ids = set()
    for key in dict.fromkeys((partner_id, user_id)):
        for assignment in await delivery_assignment_repository.get_by_delivery_partner(key, limit=limit):
            assignment_id = str(assignment.get("_id"))
            if assignment_id not in seen_assignment_ids:
                seen_assignment_ids.add(assignment_id)
                assignments.append(assignment)

    # Some orders are assigned directly without a delivery_assignments record.
    seen_order_ids = {str(a.get("orderId")) for a in assignments if a.get("orderId")}
    for key in dict.fromkeys((partner_id, user_id)):
        for order in await order_repository.get_by_delivery_partner(key, limit=limit):
            order_id = str(order["_id"])
            if order_id in seen_order_ids:
                continue
            seen_order_ids.add(order_id)
            order["id"] = order_id
            order["orderId"] = order_id
            order["status"] = order.get("orderStatus")
            assignments.append(order)
            if len(assignments) >= limit:
                break
        if len(assignments) >= limit:
            break

    results = []
    origin = (
        {"type": "Point", "coordinates": [lng, lat]}
        if lat is not None and lng is not None
        else None
    )
    for a in assignments:
        a_status = (a.get("status") or "").lower()
        if statuses and statuses != ["all"]:
            matched = any(
                s in a_status or a_status in s
                for s in statuses
            )
            if not matched:
                continue
        enriched = await _enrich_assignment(a)
        if origin:
            pickup_loc = (enriched.get("pickup") or {}).get("location")
            delivery_loc = (enriched.get("address") or {}).get("location")
            if pickup_loc:
                enriched["pickupDistance"] = round(
                    await delivery_repository.calculate_distance(origin, pickup_loc), 1
                )
                if delivery_loc:
                    enriched["deliveryDistance"] = round(
                        await delivery_repository.calculate_distance(pickup_loc, delivery_loc), 1
                    )
        results.append(enriched)

    return _serialize_delivery_data({"success": True, "data": results})


@router.get("/nearby-orders")
async def get_nearby_orders(
    lat: float = Query(..., ge=-90, le=90),
    lng: float = Query(..., ge=-180, le=180),
    radius: int = Query(5, ge=0, le=100000),
    limit: int = Query(100, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
):
    """Return only unassigned ready orders; assigned jobs are private to their partner."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access this endpoint")
    if radius != 0 and radius not in (5, 10, 20, 25, 50):
        raise HTTPException(status_code=400, detail="Radius must be 0 (all), 5, 10, 20, 25, or 50 km")

    origin = {"type": "Point", "coordinates": [lng, lat]}
    results = []
    seen_order_ids = set()

    # Standard ready-for-delivery orders (farmer/customer delivery flow).
    for order in await order_repository.get_ready_for_delivery(limit=limit):
        order_id = str(order["_id"])
        if order_id in seen_order_ids:
            continue
        seen_order_ids.add(order_id)
        order["id"] = order_id
        order["orderId"] = order_id
        order["status"] = order.get("orderStatus") or "ready_for_delivery"
        enriched = await _enrich_assignment(order)
        delivery_loc = (enriched.get("address") or {}).get("location")
        if radius == 0:
            if delivery_loc:
                enriched["distance"] = round(await delivery_repository.calculate_distance(origin, delivery_loc), 1)
            results.append(enriched)
            continue
        if not delivery_loc:
            continue
        distance = await delivery_repository.calculate_distance(origin, delivery_loc)
        if distance <= radius:
            enriched["distance"] = round(distance, 1)
            results.append(enriched)

    # Local Hub "Publish for Delivery" creates a delivery_jobs marketplace
    # record. These jobs are not necessarily present in get_ready_for_delivery
    # (warehouse/hub order statuses differ), so include open, unexpired
    # customer-delivery jobs in the same Order Map feed. Exclude warehouse
    # pickup/transfer jobs: those belong to Pickup Routes, not customer delivery.
    now = datetime.utcnow()
    open_jobs = await delivery_job_repository.find_many(
        {
            "status": JOB_OPEN,
            "deletedAt": None,
            # Farmer-created offers keep the normal expiry window. A job
            # published by a Local Hub represents stock physically received
            # and ready for final-mile delivery, so it must remain discoverable
            # until accepted or closed instead of silently disappearing after
            # the generic two-hour offer window.
            "$or": [
                {"expiresAt": {"$gt": now}},
                {"localHubId": {"$exists": True, "$ne": None}},
            ],
        },
        sort=[("openedAt", -1)],
        limit=limit,
    )
    for job in open_jobs or []:
        if job.get("jobType", "customer_delivery") not in ("customer_delivery", "local_hub_delivery"):
            continue
        order_id = str(job.get("orderId") or "")
        if not order_id or order_id in seen_order_ids:
            continue

        # Load the canonical order alongside the published job. Local Hub
        # jobs can contain only an area label in older records, while the order
        # still has the complete customer address entered at checkout.
        order = await order_repository.get_by_id(order_id)
        order = order or {}
        delivery_loc = _normalize_location(job.get("deliveryLocation"))
        delivery_address = (
            order.get("deliveryAddress")
            or order.get("shippingAddress")
            or order.get("address")
            or {}
        )
        if not delivery_loc:
            delivery_loc = (
                _normalize_location(delivery_address.get("location") if isinstance(delivery_address, dict) else None)
                or _normalize_location(delivery_address.get("deliveryLocation") if isinstance(delivery_address, dict) else None)
                or _normalize_location(delivery_address)
            )
        if not delivery_loc:
            logger.warning("Skipping published delivery job %s: customer delivery coordinates are missing", job.get("_id"))
            continue

        distance = await delivery_repository.calculate_distance(origin, delivery_loc)
        if radius != 0 and distance > radius:
            continue

        area = job.get("deliveryArea") or job.get("deliveryCity") or "Customer delivery"
        # Match the full-address display used by the other ready-for-delivery
        # orders. Never replace the customer's address with only the city name.
        full_address = format_customer_delivery_address(delivery_address, order)
        if not full_address:
            full_address = format_customer_delivery_address(job.get("deliveryAddress"), job)
        if not full_address:
            full_address = area

        marketplace_item = serialize_job_for_partner(
            job,
            distance_from_partner=distance,
            reveal=False,
        )
        # The original job may contain the literal placeholder "Customer"
        # written when the Local Hub published it. Do not treat that placeholder
        # as a real name; resolve the canonical customer from the order's user ID,
        # using the same firstName/lastName fields as _enrich_assignment.
        def usable_customer_name(value):
            name = " ".join(str(value or "").split()).strip()
            return name if name and name.casefold() not in {"customer", "unknown customer", "guest"} else ""

        customer_name = (
            usable_customer_name(order.get("customerName"))
            or usable_customer_name(order.get("buyerName"))
            or usable_customer_name(job.get("customerName"))
        )
        customer_id = (
            order.get("customerId") or order.get("userId") or order.get("buyerUserId")
            or job.get("customerId") or job.get("userId") or job.get("buyerUserId")
            or ((order.get("customer") or {}).get("userId") if isinstance(order.get("customer"), dict) else None)
        )
        if not customer_name and customer_id:
            try:
                customer = await UserService.get_user_by_id(str(customer_id))
                if customer:
                    customer_name = " ".join(
                        part for part in (
                            customer.get("firstName"),
                            customer.get("lastName"),
                        ) if part
                    ).strip()
                    customer_name = (
                        customer_name
                        or usable_customer_name(customer.get("name"))
                        or usable_customer_name(customer.get("fullName"))
                    )
            except Exception:
                logger.warning(
                    "Could not resolve customer name for Local Hub delivery order %s",
                    order_id,
                    exc_info=True,
                )

        marketplace_item.update({
            "id": order_id,
            "orderId": order_id,
            "jobId": str(job["_id"]),
            "isMarketplaceJob": True,
            "status": "ready_for_delivery",
            "orderStatus": job.get("orderStatus") or "ready_for_delivery",
            "customerName": customer_name or "Customer",
            "deliveryAddress": full_address,
            "address": full_address,
            "deliveryLocation": delivery_loc,
            "distance": round(distance, 1),
            "pickup": {
                "name": job.get("pickupName") or "Local Hub",
                "address": job.get("pickupAddress") or "",
                "location": _normalize_location(job.get("pickupLocation")),
            },
        })
        seen_order_ids.add(order_id)
        results.append(marketplace_item)

    results.sort(key=lambda item: item.get("distance", float("inf")))
    return _serialize_delivery_data({"success": True, "data": results[:limit], "radius": radius})

@router.put("/assignments/{assignment_id}/complete")
async def complete_assignment(
    assignment_id: str,
    otp: Optional[str] = Body(None, embed=True),
    current_user: dict = Depends(get_current_user)
):
    """Mark an assignment delivered only after customer OTP verification."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can complete deliveries")

    assignment = await delivery_assignment_repository.get_by_id(assignment_id)
    if not assignment:
        raise HTTPException(status_code=404, detail="Assignment not found")

    proof = assignment.get("proofOfDelivery") or {}
    if not proof.get("photoUrl"):
        raise HTTPException(
            status_code=400,
            detail="Proof of delivery photo is required to complete a delivery"
        )

    delivery_partner_id = str(assignment.get("deliveryPartnerId"))
    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_profile_id = str(profile["_id"])

    if delivery_partner_id != partner_profile_id:
        raise HTTPException(status_code=403, detail="You can only complete your own deliveries")

    order = await order_repository.get_by_id(str(assignment.get("orderId")))
    if not order:
        raise HTTPException(status_code=404, detail="Assigned order not found")
    if not order.get("deliveryVerificationVerifiedAt"):
        supplied = str(otp or "").strip()
        expected = str(order.get("deliveryVerificationCode") or "")
        if not expected or supplied != expected:
            raise HTTPException(status_code=400, detail="Valid customer delivery OTP is required")
        await order_repository.update(
            {"_id": order["_id"]},
            {
                "deliveryVerificationVerifiedAt": datetime.utcnow(),
                "deliveryVerificationMethod": "otp",
                "deliveryVerificationVerifiedBy": str(current_user["_id"]),
                "updatedAt": datetime.utcnow(),
            },
        )

    assignment = await DeliveryService.deliver_order(
        assignment_id,
        partner_profile_id,
        str(otp or order.get("deliveryVerificationCode") or ""),
        delivery_photo=None,
        location=None,
    )

    if not assignment:
        raise HTTPException(status_code=400, detail="Failed to complete delivery")

    # COD is counted as cash collected only after the verified delivery succeeds.
    if _is_cod_order(order):
        await cash_settlement_repository.mark_collected_on_delivery(
            str(order["_id"]),
            [partner_profile_id, str(current_user["_id"])],
            str(current_user["_id"]),
        )

    return {"success": True, "data": await _enrich_assignment(assignment), "message": "Delivery completed!"}


# ---------- Proof of Delivery (POD) ----------

@router.post("/assignments/{assignment_id}/pod")
async def upload_proof_of_delivery(
    assignment_id: str,
    photo: UploadFile = File(...),
    recipientName: str = Body("", embed=True),
    signature: str = Body("", embed=True),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can upload POD")

    from app.utils.file_security import validate_upload, UploadValidationError

    # Ownership check: only the assigned partner may upload the POD.
    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])

    assignment = await delivery_assignment_repository.get_by_id(assignment_id)
    if not assignment:
        raise HTTPException(status_code=404, detail="Assignment not found")
    if str(assignment.get("deliveryPartnerId")) != partner_id:
        raise HTTPException(status_code=403, detail="This delivery is not assigned to you")

    upload_dir = settings.UPLOAD_DIR
    os.makedirs(upload_dir, exist_ok=True)
    content = await photo.read()
    try:
        ext = validate_upload(
            photo.filename or "pod",
            content,
            content_type=photo.content_type,
            max_bytes=settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024,
        )
    except UploadValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    filename = f"pod-{uuid4().hex}{ext}"
    filepath = os.path.join(upload_dir, filename)
    with open(filepath, "wb") as f:
        f.write(content)

    url = f"/uploads/{filename}"
    success = await delivery_assignment_repository.update_status(
        assignment_id,
        DeliveryStatus.DELIVERED,
        {"proofOfDelivery": {"photoUrl": url, "recipientName": recipientName, "signature": signature, "uploadedAt": datetime.utcnow()}}
    )

    if not success:
        raise HTTPException(status_code=400, detail="Failed to save POD")

    completed = await DeliveryService.complete_assignment(
        assignment_id,
        partner_id,
        delivery_photo=url,
        location=None,
    )
    if not completed:
        raise HTTPException(status_code=400, detail="Failed to complete delivery after saving proof")

    return {
        "success": True,
        "data": {"photoUrl": url, "completed": True},
        "message": "Proof of delivery saved and delivery completed",
    }


# ---------- Shareable live tracking link ----------

@router.post("/orders/{order_id}/share")
async def create_share_link(
    order_id: str,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can generate share links")

    order = await order_repository.get_by_id(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    # Ownership check: only the partner assigned to this order may share it.
    profile = await _get_or_create_partner(str(current_user["_id"]))
    if str(order.get("deliveryPartnerId")) != str(profile["_id"]):
        raise HTTPException(status_code=403, detail="This order is not assigned to you")

    order_update = await order_repository.update_order_field(
        order_id, "shareToken", uuid4().hex + uuid4().hex
    )
    updated = await order_repository.get_by_id(order_id)
    token = updated.get("shareToken")
    if not token:
        raise HTTPException(status_code=500, detail="Failed to generate share link")

    base = settings.PUBLIC_BASE_URL or "http://localhost:8000"
    return {
        "success": True,
        "data": {
            "shareToken": token,
            "shareUrl": f"{base}/api/v1/delivery/track/share/{token}"
        }
    }


@router.get("/track/share/{token}")
async def public_tracking_by_share_token(
    token: str,
    current_user: dict = Depends(get_current_user)
):
    """Public tracking lookup via a share token (any authenticated user)."""
    order = await order_repository.find_one({"shareToken": token, "deletedAt": None})
    if not order:
        raise HTTPException(status_code=404, detail="Tracking link not found or expired")

    tracking = await DeliveryService.track_delivery(str(order["_id"]))
    return {
        "success": True,
        "data": tracking or {
            "orderId": str(order["_id"]),
            "orderStatus": order.get("orderStatus"),
            "status": order.get("orderStatus"),
            "message": "Delivery in progress"
        }
    }


# ---------- Delivery partner support chat ----------

class _SupportRepo(BaseRepository):
    def __init__(self):
        super().__init__("delivery_support_threads")

    async def get_by_id(self, thread_id: str) -> Optional[dict]:
        """Get a support thread by ID."""
        try:
            return await self.find_one({"_id": ObjectId(thread_id), "deletedAt": None})
        except Exception as e:
            logger.error(f"Error getting support thread: {str(e)}")
            return None

support_repo = _SupportRepo()


@router.get("/support/conversations")
async def get_support_conversations(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access support")

    convos = await support_repo.find_many(
        {"partnerId": str(current_user["_id"]), "deletedAt": None},
        sort=[("updatedAt", -1)]
    )
    for c in convos:
        c["id"] = str(c["_id"])
    return {"success": True, "data": convos}


@router.post("/support/conversations")
async def create_support_conversation(
    subject: str = Body("Support request", embed=True),
    initialMessage: str = Body("", embed=True),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access")

    convo_id = await support_repo.create({
        "partnerId": str(current_user["_id"]),
        "subject": subject,
        "status": "open",
        "messages": [{
            "senderRole": "delivery",
            "senderName": "You",
            "content": initialMessage,
            "createdAt": datetime.utcnow()
        }]
    })
    convo = await support_repo.get_by_id(convo_id)
    convo["id"] = str(convo["_id"])
    return {"success": True, "data": convo, "message": "Support request created"}


@router.get("/support/conversations/{conversation_id}")
async def get_support_conversation(
    conversation_id: str,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access support")

    convo = await support_repo.get_by_id(conversation_id)
    if not convo:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if str(convo.get("partnerId")) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="Access denied")
    convo["id"] = str(convo["_id"])
    return {"success": True, "data": convo}


@router.post("/support/conversations/{conversation_id}/messages", status_code=201)
async def send_support_message(
    conversation_id: str,
    body: SupportMessageSend,
    current_user: dict = Depends(get_current_user)
):
    convo = await support_repo.get_by_id(conversation_id)
    if not convo:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if str(convo.get("partnerId")) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="Access denied")

    msg = {
        "senderRole": "delivery",
        "senderName": "You",
        "content": body.content,
        "createdAt": datetime.utcnow()
    }
    success = await support_repo.update(
        {"_id": convo["_id"]},
        {"messages": convo.get("messages", []) + [msg], "status": "open", "updatedAt": datetime.utcnow()}
    )
    return {"success": True, "data": msg}


# ---------- Earnings & payout ----------

@router.get("/me/earnings")
async def get_my_earnings(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access this endpoint")

    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])
    user_id = str(current_user["_id"])

    today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1, microsecond=0)

    completed = await _partner_completed_deliveries(partner_id, user_id)

    today_earnings = 0
    week_earnings = 0
    month_earnings = 0
    transactions = []

    for item in completed:
        amt = await _delivery_charge(item.get("orderId"))
        completed_at = _delivery_completed_at(item)
        transactions.append({
            "amount": amt,
            "type": "earnings",
            "description": f"Delivery {item.get('orderNumber', '') or str(item.get('orderId', ''))[-6:]}",
            "createdAt": completed_at,
        })
        if completed_at and completed_at >= today:
            today_earnings += amt
        if completed_at and completed_at >= week_start:
            week_earnings += amt
        if completed_at and completed_at >= month_start:
            month_earnings += amt

    weekly_change = 0
    prev_week_ear = 0
    prev_week_end = week_start - timedelta(days=7)
    for item in completed:
        completed_at = _delivery_completed_at(item)
        if completed_at and completed_at < week_start and completed_at >= prev_week_end:
            prev_week_ear += await _delivery_charge(item.get("orderId"))
    if prev_week_ear > 0:
        weekly_change = round((week_earnings - prev_week_ear) / prev_week_ear * 100)

    available_balance = await _available_delivery_balance(partner_id, user_id)

    cash_totals = await cash_settlement_repository.get_partner_totals(user_id)
    cash_today = await cash_settlement_repository.get_today_total(user_id)
    cod_status = await _cod_eligibility(user_id)

    return {
        "success": True,
        "data": {
            "todayEarnings": today_earnings,
            "weekEarnings": week_earnings,
            "monthEarnings": month_earnings,
            "pendingPayouts": available_balance,
            "walletBalance": available_balance,
            "weeklyChange": weekly_change,
            "recentTransactions": transactions[:20],
            "cashCollectedToday": cash_today,
            "cashCollected": cash_totals["cashCollected"],
            "cashToRemit": cash_totals["pendingRemit"],
            "cashPendingSubmission": cash_totals["pendingSubmission"],
            "cashInVerification": cash_totals["inVerification"],
            "cashDeposited": cash_totals["alreadyDeposited"],
            "codBlocked": cod_status["codBlocked"],
            "codBlockReason": cod_status["reason"],
        }
    }


@router.post("/me/earnings/withdraw")
async def withdraw_earnings(
    data: Optional[WithdrawEarningsRequest] = Body(None),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can withdraw earnings")

    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])
    user_id = str(current_user["_id"])

    available = await _available_delivery_balance(partner_id, user_id)
    amount = data.amount if data and data.amount and data.amount > 0 else available

    if amount <= 0:
        raise HTTPException(status_code=400, detail="No eligible balance to withdraw yet")
    if amount > available + 1e-9:
        raise HTTPException(status_code=400, detail="Insufficient balance")

    # Anti-fraud: block withdrawals to a newly-changed bank account within the
    # configured cooldown window.
    if data and data.bankAccount:
        blocked = await PaymentService._bank_change_cooldown_blocked(user_id, data.bankAccount)
        if blocked:
            raise HTTPException(status_code=400, detail=blocked)

    withdrawal_data = {
        "userId": ObjectId(user_id),
        "deliveryPartnerId": ObjectId(partner_id),
        "amount": round(amount, 2),
        "status": "pending",
        "bankAccount": data.bankAccount if data else None,
        "createdAt": datetime.utcnow(),
    }
    withdrawal_id = await withdrawal_repository.create(withdrawal_data)
    if not withdrawal_id:
        raise HTTPException(status_code=400, detail="Failed to create withdrawal request")

    from app.services.ledger_service import ledger_service
    await ledger_service.record(
        amount=round(amount, 2),
        direction="debit",
        entry_type="withdrawal",
        user_id=user_id,
        reference=withdrawal_id,
    )

    wallet = await wallet_repository.get_by_user_id(user_id)
    if not wallet:
        wallet_id = await wallet_repository.create_wallet({"userId": ObjectId(user_id)})
        wallet = await wallet_repository.get_by_id(wallet_id)
    if wallet:
        await wallet_repository.update_balance(str(wallet["_id"]), amount, "debit")
        wallet_after = await wallet_repository.get_by_id(str(wallet["_id"]))
        await wallet_transaction_repository.create_transaction({
            "walletId": wallet["_id"],
            "userId": wallet["userId"],
            "amount": amount,
            "type": "debit",
            "description": "Delivery earnings withdrawal",
            "referenceId": ObjectId(withdrawal_id),
            "referenceType": "withdrawal",
            "balanceAfter": float(wallet_after.get("balance", 0)) if wallet_after else 0,
        })

    return {
        "success": True,
        "data": {
            "withdrawalId": withdrawal_id,
            "amount": round(amount, 2),
            "status": "pending",
            "availableBalance": round(available - amount, 2),
        },
        "message": f"Withdrawal request of Rs {round(amount, 2)} submitted. Funds will be transferred to your account.",
    }


# ---------- COD cash settlement ----------

async def _cod_eligibility(user_id: str) -> Dict[str, Any]:
    """Return COD blocking state for a delivery partner.

    A partner is blocked from new COD deliveries when they have overdue
    settlements or their outstanding cash exceeds the platform limit.
    """
    totals = await cash_settlement_repository.get_partner_totals(user_id)
    overdue_count = await cash_settlement_repository.count_overdue(user_id)
    max_outstanding = settings.COD_MAX_OUTSTANDING
    blocked = overdue_count > 0 or totals["pendingRemit"] > max_outstanding
    reason = None
    if overdue_count > 0:
        reason = (
            "You have overdue COD settlements that must be cleared before "
            "receiving new cash-on-delivery orders."
        )
    elif totals["pendingRemit"] > max_outstanding:
        reason = (
            "Your outstanding COD cash exceeds the platform limit. Settle your "
            "collections before accepting more cash-on-delivery orders."
        )
    return {
        "codBlocked": blocked,
        "reason": reason,
        "overdueCount": overdue_count,
        "outstanding": round(totals["pendingRemit"], 2),
        "maxOutstanding": round(max_outstanding, 2),
    }

@router.get("/me/cod-orders")
async def get_my_cod_orders(
    limit: int = Query(200, ge=1, le=500),
    current_user: dict = Depends(get_current_user),
):
    """Return this partner's COD orders, but count cash only after verified delivery."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access COD orders")
    user_id = str(current_user["_id"])
    profile = await _get_or_create_partner(user_id)
    partner_id = str(profile.get("_id") or "")
    orders_by_id = {}
    for partner_key in dict.fromkeys((user_id, partner_id)):
        if not partner_key:
            continue
        for order in await order_repository.get_by_delivery_partner(partner_key, limit=limit):
            if _is_cod_order(order):
                orders_by_id[str(order["_id"])] = order

    pending, delivered = [], []
    for order in orders_by_id.values():
        settlement = await cash_settlement_repository.get_by_order_id(str(order["_id"]))
        if not settlement:
            continue
        order_status = str(order.get("orderStatus") or order.get("status") or "").lower()
        is_delivered = order_status == OrderStatus.DELIVERED.value and str(settlement.get("deliveryStatus") or "") == "delivered"
        facility_id = str(settlement.get("assignedFacilityId") or order.get("assignedFacilityId") or "")
        facility_type = str(settlement.get("assignedFacilityType") or order.get("assignedFacilityType") or "").lower()
        facility_name = str(settlement.get("assignedFacilityName") or order.get("assignedFacilityName") or "")
        # Backward compatibility for COD records made before facility ownership
        # was captured on settlement: only infer a Local Hub from the old hub fields.
        legacy_hub_id = str(order.get("nearbyFulfillmentLocationId") or order.get("localHubId") or order.get("hubId") or "")
        if not facility_id and legacy_hub_id:
            facility_id = legacy_hub_id
            facility_type = "local_hub"
            facility_name = str(order.get("nearbyFulfillmentLocationName") or order.get("localHubName") or order.get("hubName") or "")
        row = {
            "id": str(order["_id"]),
            "orderId": str(order["_id"]),
            "settlementId": str(settlement["_id"]),
            "orderNumber": order.get("orderNumber") or str(order["_id"]),
            "routeId": (
                order.get("routeId") or order.get("deliveryRouteId") or order.get("assignedRouteId")
                or (order.get("delivery") or {}).get("routeId") or settlement.get("routeId")
            ),
            "orderDate": order.get("createdAt") or order.get("orderDate"),
            "assignedFacilityId": facility_id or None,
            "assignedFacilityType": facility_type or None,
            "assignedFacilityName": facility_name or ("Local Hub" if facility_type == "local_hub" else "Warehouse" if facility_type == "warehouse" else "Facility"),
            "assignedLocalHubId": facility_id if facility_type == "local_hub" else None,
            "assignedLocalHubName": facility_name if facility_type == "local_hub" else None,
            "amount": float(settlement.get("amount") or order.get("totalAmount") or 0),
            "deliveryFee": float(settlement.get("deliveryFee") or 0),
            "amountToRemit": float(settlement.get("amountToRemit") or 0),
            "deliveryStatus": "delivered" if is_delivered else "pending_delivery",
            "deliveredAt": settlement.get("deliveredAt"),
            "cashCollectedAt": settlement.get("cashCollectedAt"),
            "settlementStatus": settlement.get("status"),
            "customerName": order.get("customerName") or order.get("buyerName") or "Customer",
            "customerAddress": (
                order.get("deliveryAddress") or order.get("shippingAddress") or order.get("address")
                or (order.get("delivery") or {}).get("address") or ""
            ),
            "handoverStatus": settlement.get("handoverStatus"),
            "handoverAmount": settlement.get("handoverAmount"),
            "handoverRequestedAt": settlement.get("handoverRequestedAt"),
            "handoverReceivedAt": settlement.get("handedOverAt") or settlement.get("handoverConfirmedAt") or settlement.get("handoverReceivedAt"),
            "handoverVerifiedAt": settlement.get("handoverConfirmedAt") or settlement.get("handoverVerifiedAt"),
            "handoverReference": settlement.get("handoverReference") or settlement.get("handoverReceiptNumber"),
            "handoverRejectionReason": settlement.get("handoverRejectionReason"),
        }
        (delivered if is_delivered else pending).append(row)
    pending.sort(key=lambda row: row.get("orderNumber") or "")
    delivered.sort(key=lambda row: row.get("deliveredAt") or datetime.min, reverse=True)
    cash_total = round(sum(row["amount"] for row in delivered), 2)
    facilities = {
        (row.get("assignedFacilityId"), row.get("assignedFacilityType"), row.get("assignedFacilityName"))
        for row in delivered if row.get("assignedFacilityId")
    }
    assigned_facility = None
    if len(facilities) == 1:
        facility_id, facility_type, facility_name = next(iter(facilities))
        assigned_facility = {"id": facility_id, "type": facility_type, "name": facility_name}
    return {"success": True, "data": {
        "pendingDelivery": pending,
        "delivered": delivered,
        "cashCollected": cash_total,
        "pendingCount": len(pending),
        "deliveredCount": len(delivered),
        "assignedFacility": assigned_facility,
    }}


@router.post("/me/cod-handover-requests")
async def create_cod_handover_request(data: CODHandoverRequest, current_user: dict = Depends(get_current_user)):
    """Create a facility-scoped COD handover request after verified customer delivery."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can submit COD handovers")
    if not data.settlementIds or data.amount <= 0:
        raise HTTPException(status_code=422, detail="Select delivered COD orders and enter a valid amount")
    user_id = str(current_user["_id"])
    profile = await _get_or_create_partner(user_id)
    partner_id = str(profile.get("_id") or "")
    settlements = []
    for settlement_id in dict.fromkeys(data.settlementIds):
        if not ObjectId.is_valid(settlement_id):
            raise HTTPException(status_code=422, detail="Invalid COD settlement selection")
        settlement = await cash_settlement_repository.get_by_id(settlement_id)
        if not settlement or str(settlement.get("deliveryPartnerId")) not in {user_id, partner_id}:
            raise HTTPException(status_code=404, detail="Selected COD settlement was not found")
        if str(settlement.get("deliveryStatus") or "").lower() != "delivered":
            raise HTTPException(status_code=409, detail="Only delivered COD orders can be handed over")
        if str(settlement.get("handoverStatus") or "").lower() in {"requested", "received", "verified"}:
            raise HTTPException(status_code=409, detail="A handover request already exists for a selected order")
        settlements.append(settlement)
    orders = [await order_repository.get_by_id(str(settlement.get("orderId"))) for settlement in settlements]
    if any(not order for order in orders):
        raise HTTPException(status_code=404, detail="A selected COD order could not be found")

    assigned_facilities = set()
    facility_details = {}
    for order, settlement in zip(orders, settlements):
        facility_id = str(settlement.get("assignedFacilityId") or order.get("assignedFacilityId") or "")
        facility_type = str(settlement.get("assignedFacilityType") or order.get("assignedFacilityType") or "").lower()
        facility_name = str(settlement.get("assignedFacilityName") or order.get("assignedFacilityName") or "")
        if not facility_id:
            # Legacy Local Hub orders used these fields before facility-aware COD.
            facility_id = str(order.get("nearbyFulfillmentLocationId") or order.get("localHubId") or order.get("hubId") or "")
            facility_type = "local_hub" if facility_id else ""
            facility_name = str(order.get("nearbyFulfillmentLocationName") or order.get("localHubName") or order.get("hubName") or "")
        if not ObjectId.is_valid(facility_id) or facility_type not in {"warehouse", "local_hub"}:
            raise HTTPException(status_code=409, detail="The final-delivery facility is not recorded for one or more selected COD orders. Refresh the COD list or contact the assigning facility.")
        facility = await MongoDB.get_collection("warehouses").find_one({"_id": ObjectId(facility_id), "deletedAt": None})
        if not facility:
            raise HTTPException(status_code=404, detail="The facility that assigned final delivery could not be found")
        if not facility_name:
            facility_name = str(facility.get("name") or facility.get("warehouseName") or ("Local Hub" if facility_type == "local_hub" else "Warehouse"))
        key = (facility_id, facility_type)
        assigned_facilities.add(key)
        facility_details[key] = facility_name
    if len(assigned_facilities) != 1:
        raise HTTPException(status_code=409, detail="Select delivered COD orders assigned by the same facility")
    facility_id, facility_type = next(iter(assigned_facilities))
    facility_name = facility_details[(facility_id, facility_type)]

    available = round(sum(float(settlement.get("amount") or 0) for settlement in settlements), 2)
    if abs(data.amount - available) > 0.009:
        raise HTTPException(status_code=422, detail="Handover amount must equal the total cash of the selected orders. Select a different set of orders to hand over a different amount.")
    now = datetime.utcnow()
    request_id = "COD-HO-" + now.strftime("%Y%m%d%H%M%S") + "-" + uuid4().hex[:6].upper()
    document = {
        "requestId": request_id,
        "deliveryPartnerId": ObjectId(user_id),
        "assignedFacilityId": ObjectId(facility_id),
        "assignedFacilityType": facility_type,
        "assignedFacilityName": facility_name,
        "assignedLocalHubId": ObjectId(facility_id) if facility_type == "local_hub" else None,
        "settlementIds": [settlement["_id"] for settlement in settlements],
        "orderIds": [settlement["orderId"] for settlement in settlements],
        "amount": round(data.amount, 2),
        "availableSelectedCash": available,
        "status": "requested",
        "requestedAt": now,
        "createdAt": now,
        "updatedAt": now,
    }
    await MongoDB.get_collection("facility_cod_handovers").insert_one(document)
    for settlement in settlements:
        await cash_settlement_repository.update({"_id": settlement["_id"]}, {
            "handoverStatus": "requested",
            "handoverRequestId": request_id,
            "handoverRequestedAt": now,
            "handoverRequestedBy": user_id,
            "handoverAmount": round(float(settlement.get("amount") or 0), 2),
            "updatedAt": now,
        })
    return {
        "success": True,
        "data": {
            "requestId": request_id,
            "assignedFacilityId": facility_id,
            "assignedFacilityType": facility_type,
            "assignedFacilityName": facility_name,
            "amount": round(data.amount, 2),
            "status": "requested",
        },
        "message": "COD cash handover request submitted to the assigning facility for physical verification.",
    }


@router.get("/me/cash-wallet")
async def get_my_cash_wallet(current_user: dict = Depends(get_current_user)):
    """COD cash wallet for the delivery partner.

    Shows today's cash collected, what is still outstanding, what is awaiting
    verification, and what has already been settled. Also returns the platform
    collection account the partner should pay into and their COD eligibility
    (blocked when overdue or over the outstanding limit).
    """
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access this endpoint")

    user_id = str(current_user["_id"])
    totals = await cash_settlement_repository.get_partner_totals(user_id)
    today = await cash_settlement_repository.get_today_total(user_id)
    overdue_count = await cash_settlement_repository.count_overdue(user_id)

    max_outstanding = settings.COD_MAX_OUTSTANDING
    blocked = (
        overdue_count > 0
        or totals["pendingRemit"] > max_outstanding
    )

    return {
        "success": True,
        "data": {
            "todayCash": round(today, 2),
            "cashCollected": round(totals["cashCollected"], 2),
            "deliveryFees": round(totals["deliveryFees"], 2),
            "toSettle": round(totals["pendingSubmission"], 2),
            "pendingRemit": round(totals["pendingRemit"], 2),
            "inVerification": round(totals["inVerification"], 2),
            "alreadyDeposited": round(totals["alreadyDeposited"], 2),
            "overdueCount": overdue_count,
            "maxOutstanding": round(max_outstanding, 2),
            "codBlocked": blocked,
            "blockReason": (
                "You have overdue COD settlements that must be cleared before new COD deliveries."
                if overdue_count > 0
                else "Your outstanding COD cash exceeds the platform limit. Settle before receiving more COD orders."
                if totals["pendingRemit"] > max_outstanding
                else None
            ),
            "collectionAccount": {
                "upiId": settings.COD_COLLECTION_UPI_ID,
                "accountNumber": settings.COD_COLLECTION_ACCOUNT_NUMBER,
                "accountName": settings.COD_COLLECTION_ACCOUNT_NAME,
                "ifsc": settings.COD_COLLECTION_ACCOUNT_IFSC,
            },
        },
    }


@router.get("/me/cash-settlements")
async def get_my_cash_settlements(
    status: Optional[str] = Query(None, description="pending_remit, submitted, verified, rejected"),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    current_user: dict = Depends(get_current_user)
):
    """List the cash a delivery partner collected on COD orders.

    ``amountToRemit`` = cash collected minus the partner's delivery fee. This is
    the amount they must hand back to the platform; the farmer is paid from it.
    """
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access this endpoint")

    user_id = str(current_user["_id"])
    skip = (page - 1) * limit
    settlements = await cash_settlement_repository.get_by_delivery_partner(
        user_id, status=status, skip=skip, limit=limit
    )
    filter = {"deletedAt": None}
    try:
        filter["deliveryPartnerId"] = {"$in": [user_id, ObjectId(user_id)]}
    except Exception:
        filter["deliveryPartnerId"] = user_id
    if status:
        filter["status"] = status
    total = await cash_settlement_repository.count(filter)

    for s in settlements:
        s["id"] = str(s["_id"])
        s["orderId"] = str(s["orderId"])

    totals = await cash_settlement_repository.get_partner_totals(user_id)

    return {
        "success": True,
        "data": {
            "settlements": settlements,
            "totals": totals,
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "totalPages": (total + limit - 1) // limit if total else 0,
            },
        },
    }


def _is_cod_order(order: dict) -> bool:
    """True when an order is paid by cash on delivery."""
    payment = order.get("payment") or {}
    methods = [
        str(order.get("paymentMethod", "")).lower(),
        str(order.get("paymentType", "")).lower(),
        str(payment.get("method", "")).lower(),
        str(payment.get("paymentMethod", "")).lower(),
    ]
    return "cash" in methods or "cod" in methods


@router.get("/me/cash-settlements/summary")
async def get_my_cash_settlement_summary(current_user: dict = Depends(get_current_user)):
    """Delivery partner settlement section (mirrors the admin finance view).

    Returns:
    - ``today``: today's delivered orders split into COD vs online payment
      (order count + amount for each), so the partner can see exactly how much
      cash-on-delivery they delivered today.
    - ``todaySettlements``: detailed list of today's COD orders with the full
      split (cash collected, delivery fee, farmer share, platform share,
      amount to remit, settlement status).
    - ``totals``: lifetime cash collected / to settle / in verification /
      already deposited.
    - ``collectionAccount``: the agriConnect account to transfer COD cash into.
    """
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access this endpoint")

    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])
    user_id = str(current_user["_id"])

    today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)

    completed = await _partner_completed_deliveries(partner_id, user_id)
    seen_order_ids = set()
    cod_count = 0
    cod_amount = 0.0
    online_count = 0
    online_amount = 0.0
    today_delivered = []
    for item in completed:
        completed_at = _delivery_completed_at(item)
        if not completed_at or completed_at < today_start:
            continue
        order_id = item.get("orderId")
        if not order_id or order_id in seen_order_ids:
            continue
        seen_order_ids.add(order_id)
        order = await order_repository.get_by_id(order_id)
        if not order:
            continue
        amount = float(order.get("totalAmount", 0) or 0)
        is_cod = _is_cod_order(order)
        today_delivered.append({
            "orderId": order_id,
            "orderNumber": order.get("orderNumber"),
            "amount": round(amount, 2),
            "paymentMethod": order.get("paymentMethod") or (order.get("payment") or {}).get("method") or "cash",
            "cod": is_cod,
        })
        if is_cod:
            cod_count += 1
            cod_amount += amount
        else:
            online_count += 1
            online_amount += amount

    today_settlements = await cash_settlement_repository.get_today_settlements(user_id)
    for s in today_settlements:
        s["id"] = str(s["_id"])
        if s.get("orderId"):
            s["orderId"] = str(s["orderId"])

    totals = await cash_settlement_repository.get_partner_totals(user_id)
    today = await cash_settlement_repository.get_today_total(user_id)
    overdue_count = await cash_settlement_repository.count_overdue(user_id)
    max_outstanding = settings.COD_MAX_OUTSTANDING
    blocked = overdue_count > 0 or totals["pendingRemit"] > max_outstanding

    return _serialize_delivery_data({
        "success": True,
        "data": {
            "today": {
                "codOrders": cod_count,
                "codAmount": round(cod_amount, 2),
                "onlineOrders": online_count,
                "onlineAmount": round(online_amount, 2),
                "totalOrders": cod_count + online_count,
                "totalAmount": round(cod_amount + online_amount, 2),
                "deliveredOrders": today_delivered,
            },
            "todaySettlements": today_settlements,
            "todayCash": round(today, 2),
            "todayCodOrders": len(today_settlements),
            "totals": totals,
            "pendingRemit": round(totals["pendingRemit"], 2),
            "pendingSubmission": round(totals["pendingSubmission"], 2),
            "inVerification": round(totals["inVerification"], 2),
            "alreadyDeposited": round(totals["alreadyDeposited"], 2),
            "overdueCount": overdue_count,
            "maxOutstanding": round(max_outstanding, 2),
            "codBlocked": blocked,
            "blockReason": (
                "You have overdue COD settlements that must be cleared before new COD deliveries."
                if overdue_count > 0
                else "Your outstanding COD cash exceeds the platform limit. Settle before receiving more COD orders."
                if totals["pendingRemit"] > max_outstanding
                else None
            ),
            "collectionAccount": {
                "upiId": settings.COD_COLLECTION_UPI_ID,
                "accountNumber": settings.COD_COLLECTION_ACCOUNT_NUMBER,
                "accountName": settings.COD_COLLECTION_ACCOUNT_NAME,
                "ifsc": settings.COD_COLLECTION_ACCOUNT_IFSC,
            },
        },
    })


class SubmitSettlementRequest(BaseModel):
    settlementIds: List[str]
    method: str = "upi"  # upi | bank_transfer | collection_center
    reference: str  # UTR / transaction reference
    notes: Optional[str] = None


@router.post("/me/cash-settlements/submit")
async def submit_cash_settlement(
    data: SubmitSettlementRequest,
    current_user: dict = Depends(get_current_user)
):
    """File a COD cash settlement for verification.

    The partner transfers the outstanding cash to the platform collection
    account, then submits the transfer's UTR/reference. This does NOT settle
    the debt - finance must verify the reference against the bank statement
    first (status becomes ``submitted`` -> ``verified``).
    """
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access this endpoint")
    if not data.settlementIds:
        raise HTTPException(status_code=400, detail="Provide at least one settlementId")
    if data.method not in ("upi", "bank_transfer", "collection_center"):
        raise HTTPException(status_code=400, detail="method must be upi, bank_transfer or collection_center")
    if data.method != "collection_center" and not data.reference.strip():
        raise HTTPException(status_code=400, detail="Provide the transaction reference / UTR number")

    user_id = str(current_user["_id"])
    submitted = 0.0
    count = 0
    for sid in data.settlementIds:
        settlement = await cash_settlement_repository.get_by_id(sid)
        if not settlement:
            continue
        # Ensure the settlement belongs to this partner and is still owing.
        owner = settlement.get("deliveryPartnerId")
        owner_str = str(owner) if owner else None
        if owner_str and owner_str != user_id:
            continue
        if settlement.get("status") not in ("pending_remit", "rejected"):
            continue
        ok = await cash_settlement_repository.submit_settlement(
            sid, data.method, data.reference.strip(), user_id
        )
        if ok:
            submitted += float(settlement.get("amountToRemit", 0))
            count += 1

    remaining = await cash_settlement_repository.get_partner_totals(user_id)
    return {
        "success": True,
        "data": {
            "submittedCount": count,
            "submittedAmount": round(submitted, 2),
            "remainingToSettle": round(remaining["pendingRemit"], 2),
            "status": "submitted",
            "message": "Settlement submitted. Finance will verify the reference before it is marked settled.",
        },
        "message": f"Settlement of Rs {round(submitted, 2)} submitted for verification.",
    }


@router.get("/me/stats")
async def get_my_stats(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "delivery":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only delivery partners can access this endpoint"
        )

    profile = await _get_or_create_partner(str(current_user["_id"]))

    stats = await DeliveryService.get_delivery_stats(str(profile["_id"]))
    return {
        "success": True,
        "data": stats
    }

@router.put("/me/availability")
async def update_my_availability(
    isAvailable: bool = Body(..., embed=True),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only delivery partners can update availability"
        )

    profile = await _get_or_create_partner(str(current_user["_id"]))

    status_value = DeliveryPartnerStatus.AVAILABLE if isAvailable else DeliveryPartnerStatus.OFFLINE
    success = await DeliveryService.update_status(
        str(profile["_id"]),
        status_value,
        isAvailable
    )

    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to update availability"
        )

    return {
        "success": True,
        "data": {
            "isAvailable": isAvailable,
            "status": status_value
        },
        "message": "Availability updated successfully"
    }

@router.get("/assignments/pending")
async def get_pending_assignments(
    limit: int = Query(10, ge=1, le=50),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only delivery partners can access this endpoint"
        )
    
    profile = await _get_or_create_partner(str(current_user["_id"]))
    
    assignments = await delivery_assignment_repository.get_by_delivery_partner(
        str(profile["_id"]),
        status=DeliveryStatus.ASSIGNED,
        limit=limit
    )
    
    for assignment in assignments:
        assignment["id"] = str(assignment["_id"])
        order = await order_repository.get_by_id(str(assignment["orderId"]))
        if order:
            assignment["order"] = {
                "id": str(order["_id"]),
                "orderNumber": order.get("orderNumber"),
                "totalAmount": order.get("totalAmount"),
                "items": order.get("items", [])
            }
            customer = await UserService.get_user_by_id(str(order["customerId"]))
            if customer:
                assignment["customer"] = {
                    "name": f"{customer.get('firstName', '')} {customer.get('lastName', '')}",
                    "phone": customer.get("phone"),
                    "address": order.get("deliveryAddress")
                }
    
    return {
        "success": True,
        "data": assignments
    }

@router.put("/assignments/{assignment_id}/accept")
async def accept_delivery(
    assignment_id: str,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only delivery partners can accept assignments"
        )
    
    profile = await _get_or_create_partner(str(current_user["_id"]))
    assignment = await DeliveryService.accept_delivery(
        assignment_id,
        str(profile["_id"])
    )
    
    if not assignment:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to accept delivery"
        )
    
    return {
        "success": True,
        "data": assignment,
        "message": "Delivery accepted successfully"
    }


@router.put("/orders/{order_id}/accept")
async def accept_available_order(
    order_id: str,
    current_user: dict = Depends(get_current_user)
):
    """Let a delivery partner accept an available ready order from nearby orders."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can accept orders")

    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])
    order = await order_repository.get_by_id(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    if order.get("orderStatus") != "ready_for_delivery":
        raise HTTPException(status_code=409, detail="This order is no longer available. Another delivery partner may have accepted it.")

    is_cod = (
        str(order.get("paymentMethod", "")).lower() == "cash"
        or str(order.get("paymentType", "")).lower() == "cod"
        or (order.get("payment") or {}).get("method") == "cash"
    )
    if is_cod:
        eligibility = await _cod_eligibility(str(current_user["_id"]))
        if eligibility["codBlocked"]:
            raise HTTPException(status_code=400, detail=eligibility["reason"] or "COD deliveries currently blocked")

    # Atomic compare-and-set: only one partner can claim a ready order.
    claimed = await order_repository.claim_for_delivery_partner(order_id, partner_id)
    if not claimed:
        raise HTTPException(status_code=409, detail="This order has already been claimed by another delivery partner. Refresh nearby orders.")

    assignment = await delivery_assignment_repository.get_by_order_id(order_id)
    if assignment and str(assignment.get("deliveryPartnerId")) != partner_id:
        await order_repository.release_delivery_partner_claim(order_id, partner_id)
        raise HTTPException(status_code=409, detail="This order is already assigned to another delivery partner.")

    if not assignment:
        assignment_id = await delivery_assignment_repository.create_assignment({
            "orderId": ObjectId(order_id),
            "deliveryPartnerId": ObjectId(partner_id),
            "status": DeliveryStatus.ASSIGNED,
        })
        if not assignment_id:
            await order_repository.release_delivery_partner_claim(order_id, partner_id)
            raise HTTPException(status_code=500, detail="Could not create the delivery assignment. The order has been released.")
    else:
        assignment_id = str(assignment["_id"])

    success = await delivery_assignment_repository.update_status(assignment_id, DeliveryStatus.ACCEPTED)
    if not success:
        await order_repository.release_delivery_partner_claim(order_id, partner_id)
        raise HTTPException(status_code=500, detail="Could not accept the delivery assignment.")

    accepted_update = await order_repository.update(
        {"_id": ObjectId(order_id), "deliveryPartnerId": ObjectId(partner_id)},
        {"orderStatus": "accepted", "acceptedAt": datetime.utcnow(), "updatedAt": datetime.utcnow()},
    )
    if not accepted_update:
        raise HTTPException(status_code=500, detail="The order was claimed but its status could not be finalized. Contact support.")

    await delivery_repository.update_status(partner_id, DeliveryPartnerStatus.BUSY, is_available=False)
    accepted = await delivery_assignment_repository.get_by_id(assignment_id)

    return {
        "success": True,
        "data": await _enrich_assignment(accepted),
        "message": "Order accepted successfully"
    }

@router.put("/assignments/{assignment_id}/cancel")
async def cancel_assignment_and_reopen(
    assignment_id: str,
    reason: Optional[str] = Body(None, embed=True),
    current_user: dict = Depends(get_current_user),
):
    """Partner (or admin) cancels an assignment — the order falls back automatically.

    The assignment is marked cancelled, the order returns to the unassigned
    pool and a fresh marketplace job is opened so every eligible partner sees
    it again. The farmer is notified immediately, so the order never gets
    stuck with a partner who bailed.
    """
    role = current_user.get("role")
    if role not in ("delivery", "admin"):
        raise HTTPException(status_code=403, detail="Only delivery partners or admins can cancel assignments")

    assignment = await delivery_assignment_repository.get_by_id(assignment_id)
    if not assignment:
        raise HTTPException(status_code=404, detail="Assignment not found")

    if role == "delivery":
        profile = await _get_or_create_partner(str(current_user["_id"]))
        if str(assignment.get("deliveryPartnerId")) != str(profile["_id"]):
            raise HTTPException(status_code=403, detail="This assignment belongs to another partner")

    current_status = str(assignment.get("status") or "").lower()
    if current_status in ("delivered", "completed", "picked_up", "cancelled", "failed"):
        raise HTTPException(
            status_code=400,
            detail=f"Assignment cannot be cancelled at stage '{current_status or 'unknown'}'",
        )

    order_id = str(assignment.get("orderId"))
    order = await order_repository.get_by_id(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    ok = await delivery_assignment_repository.update_status(assignment_id, DeliveryStatus.CANCELLED)
    if not ok:
        raise HTTPException(status_code=400, detail="Failed to cancel the assignment")

    # Return the order to the unassigned pool so it can be re-claimed.
    reverted_status = (
        "ready_for_delivery"
        if order.get("orderStatus") in ("dispatched", "in_transit", "assigned", "accepted")
        else order.get("orderStatus")
    )
    await order_repository.update(
        {"_id": ObjectId(order_id)},
        {
            "deliveryPartnerId": None,
            "partnerRequested": False,
            "selfDelivery": False,
            "partnerAssignmentOpen": True,
            "orderStatus": reverted_status,
            "assignmentCancelReason": (reason or "").strip() or None,
            "updatedAt": datetime.utcnow(),
        },
    )

    # Re-open a marketplace job so other partners can pick it up.
    job_opened = False
    try:
        farmer_id = str(order.get("farmerId"))
        farm = {"name": "Farm", "lat": None, "lng": None, "address": ""}
        try:
            from app.api.v1.farmers import _get_farm_origin, _haversine_km

            farm = await _get_farm_origin(farmer_id)
        except Exception:
            logger.warning("Could not resolve farm origin for cancelled assignment %s", assignment_id)

        distance_km = None
        coords = ((order.get("deliveryAddress") or {}).get("location") or {}).get("coordinates") or []
        if farm.get("lat") is not None and len(coords) == 2:
            distance_km = round(_haversine_km(farm["lat"], farm["lng"], coords[1], coords[0]), 2)

        eligible = []
        try:
            eligible = await eligible_partners_for_job(farm.get("lat") or 0.0, farm.get("lng") or 0.0, 0.0)
        except Exception:
            eligible = []

        job_doc = build_job_document(
            order,
            farm,
            distance_km,
            expires_in_minutes=JOB_DEFAULT_EXPIRY_MINUTES,
            eligible_partner_ids=[p["id"] for p in eligible],
        )
        job_id = await delivery_job_repository.create_job(job_doc)
        if job_id:
            job_opened = True
            for p in eligible:
                try:
                    if p.get("userId"):
                        await NotificationService.send_custom_notification(
                            p["userId"],
                            f"Delivery re-opened near you: order {order.get('orderNumber', '')} ({job_doc['weightKg']} kg, ₹{job_doc['earnings']}).",
                        )
                except Exception:
                    pass
    except Exception:
        logger.warning("Failed to reopen marketplace job after cancellation of %s", assignment_id, exc_info=True)

    try:
        await NotificationService.send_custom_notification(
            str(order.get("farmerId")),
            f"Delivery partner cancelled order {order.get('orderNumber', '')}. It has been reopened to the delivery marketplace.",
        )
    except Exception:
        pass

    return {
        "success": True,
        "data": {
            "assignmentId": assignment_id,
            "orderId": order_id,
            "orderStatus": reverted_status,
            "marketplaceReopened": job_opened,
        },
        "message": "Assignment cancelled and order reopened to the delivery marketplace",
    }


@router.put("/assignments/{assignment_id}/pickup")
async def pickup_delivery(
    assignment_id: str,
    location: Optional[DeliveryLocationUpdate] = None,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only delivery partners can update delivery status"
        )
    
    location_data = None
    if location:
        location_data = {
            "type": "Point",
            "coordinates": [location.longitude, location.latitude]
        }
    
    assignment = await DeliveryService.pick_up_delivery(
        assignment_id,
        str(current_user["_id"]),
        location_data
    )
    
    if not assignment:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to update delivery status"
        )
    
    return {
        "success": True,
        "data": assignment,
        "message": "Delivery picked up successfully"
    }

@router.put("/assignments/{assignment_id}/deliver")
async def deliver_order(
    assignment_id: str,
    otp: str = Body(..., embed=True),
    delivery_photo: Optional[str] = Body(None, embed=True),
    location: Optional[DeliveryLocationUpdate] = None,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only delivery partners can complete deliveries"
        )
    
    location_data = None
    if location:
        location_data = {
            "type": "Point",
            "coordinates": [location.longitude, location.latitude]
        }
    
    assignment = await DeliveryService.deliver_order(
        assignment_id,
        str(current_user["_id"]),
        otp,
        delivery_photo,
        location_data
    )
    
    if not assignment:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to complete delivery. Check OTP or delivery status."
        )

    # COD cash is collected only after the delivery service confirms the OTP
    # and transitions the assignment to Delivered. Keep this idempotent in the
    # settlement repository so repeated callbacks cannot create duplicate cash.
    order = await order_repository.get_by_id(str(assignment.get("orderId") or ""))
    if order and _is_cod_order(order):
        profile = await _get_or_create_partner(str(current_user["_id"]))
        partner_profile_id = str(profile.get("_id") or "")

        # Resolve the facility that actually assigned this final delivery.
        # This must not fall back to the original source warehouse when the
        # final-mile job was assigned by a Local Hub.
        delivery_job_id = str(
            order.get("deliveryPartnerJobId")
            or assignment.get("deliveryPartnerJobId")
            or assignment.get("jobId")
            or ""
        )
        delivery_job = (
            await delivery_job_repository.get_by_id(delivery_job_id)
            if ObjectId.is_valid(delivery_job_id)
            else None
        )
        facility_id = str(
            (delivery_job or {}).get("assignedByFacilityId")
            or (delivery_job or {}).get("localHubId")
            or order.get("assignedFacilityId")
            or ""
        )
        facility_type = str(
            (delivery_job or {}).get("assignedByFacilityType")
            or order.get("assignedFacilityType")
            or ("local_hub" if (delivery_job or {}).get("localHubId") else "")
        ).lower()
        if facility_type not in {"warehouse", "local_hub"} and ObjectId.is_valid(facility_id):
            membership = await MongoDB.get_collection("facility_delivery_partners").find_one({
                "deliveryPartnerId": ObjectId(partner_profile_id),
                "status": "approved",
                "deletedAt": None,
            })
            if membership:
                facility_id = str(membership.get("facilityId") or facility_id)
                facility_type = str(membership.get("facilityType") or "").lower()

        facility_name = ""
        if ObjectId.is_valid(facility_id):
            facility = await MongoDB.get_collection("warehouses").find_one({
                "_id": ObjectId(facility_id),
                "deletedAt": None,
            })
            facility_name = str((facility or {}).get("name") or (facility or {}).get("warehouseName") or "")

        if facility_type in {"warehouse", "local_hub"} and ObjectId.is_valid(facility_id):
            await order_repository.update({"_id": order["_id"]}, {
                "assignedFacilityId": ObjectId(facility_id),
                "assignedFacilityType": facility_type,
                "assignedFacilityName": facility_name,
                "finalDeliveryAssignedAt": order.get("finalDeliveryAssignedAt") or datetime.utcnow(),
            })

        await cash_settlement_repository.mark_collected_on_delivery(
            str(order["_id"]),
            [partner_profile_id, str(current_user["_id"])],
            str(current_user["_id"]),
            facility_id if ObjectId.is_valid(facility_id) else None,
            facility_type if facility_type in {"warehouse", "local_hub"} else None,
            facility_name or None,
        )

    return {
        "success": True,
        "data": assignment,
        "message": "Order delivered successfully!"
    }

@router.get("/track/{order_id}", response_model=DeliveryTrackingResponse)
async def track_delivery(
    order_id: str,
    current_user: dict = Depends(get_current_user)
):
    order = await order_repository.get_by_id(order_id)
    if not order:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found"
        )
    
    user_id = str(current_user["_id"])
    role = current_user.get("role")
    
    if role == "customer" and str(order["customerId"]) != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only track your own orders"
        )
    elif role == "delivery" and str(order.get("deliveryPartnerId")) != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only track deliveries assigned to you"
        )
    elif role not in ["customer", "delivery", "admin"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied"
        )
    
    tracking = await DeliveryService.track_delivery(order_id)
    if not tracking:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Delivery not found or not in transit"
        )
    
    return tracking

@router.post("/route/optimize", response_model=RouteOptimizationResponse)
async def optimize_route(
    request: RouteOptimizationRequest,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") not in ["delivery", "admin", "farmer"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied"
        )
    
    route = await DeliveryService.optimize_route(request)
    return route

@router.get("/route/me")
async def get_my_route(
    date: Optional[str] = None,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only delivery partners can access this endpoint"
        )
    
    profile = await _get_or_create_partner(str(current_user["_id"]))
    
    route_date = None
    if date:
        try:
            route_date = datetime.fromisoformat(date.replace('Z', '+00:00'))
        except Exception:
            pass
    
    route = await DeliveryService.get_partner_route(str(profile["_id"]), route_date)
    
    if not route:
        return {
            "success": True,
            "data": None,
            "message": "No route assigned for this date"
        }
    
    route["id"] = str(route["_id"])
    if route.get("waypoints"):
        for waypoint in route["waypoints"]:
            order = await order_repository.get_by_id(waypoint.get("orderId"))
            if order:
                waypoint["order"] = {
                    "orderNumber": order.get("orderNumber"),
                    "customerName": order.get("customerName", "Customer"),
                    "address": order.get("deliveryAddress")
                }
    
    return {
        "success": True,
        "data": route
    }

class WarehousePickupApplication(BaseModel):
    warehouseId: str
    vehicleType: str
    vehicleNumber: str
    vehicleModel: Optional[str] = None
    vehicleYear: Optional[int] = None
    capacity: Optional[float] = None
    fuelType: Optional[str] = None
    licenseDetails: Optional[Dict[str, Any]] = None
    verificationDetails: Optional[Dict[str, Any]] = None
    notes: Optional[str] = None


@router.get("/me/pickup-team/warehouses")
async def pickup_team_warehouses(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can apply for warehouse pickup teams")
    # Older warehouse records may not have isActive populated. Include those legacy
    # records, but continue excluding warehouses explicitly deactivated by an admin.
    warehouses = await warehouse_repository.find_many({"deletedAt": None}, skip=0, limit=500, sort=[("name", 1)])
    selectable = [w for w in warehouses if (w.get("isActive") is None or bool(w.get("isActive"))) and w.get("deletedAt") is None]
    return {"success": True, "data": {"warehouses": [{
        "id": str(w["_id"]),
        "name": w.get("name") or w.get("warehouseName") or "Warehouse",
        "address": w.get("address") or {},
    } for w in selectable]}}


@router.get("/me/pickup-team")
async def get_my_pickup_team(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access pickup team")
    profile = await _get_or_create_partner(str(current_user["_id"]))
    memberships = await warehouse_pickup_team_repository.get_memberships_for_partner(str(profile["_id"]))
    applications = await warehouse_pickup_team_repository.find_many({
        "deliveryPartnerId": ObjectId(str(profile["_id"])),
        "deletedAt": None,
    }, skip=0, limit=100, sort=[("createdAt", -1)])
    for x in memberships + applications:
        x["id"] = str(x["_id"])
        x["warehouseId"] = str(x["warehouseId"])
        x["deliveryPartnerId"] = str(x["deliveryPartnerId"])
    return {"success": True, "data": {"memberships": memberships, "applications": applications}}


@router.post("/me/pickup-team/apply")
async def apply_for_pickup_team(
    data: WarehousePickupApplication,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can apply for warehouse pickup teams")
    warehouse = await warehouse_repository.find_one({"_id": ObjectId(data.warehouseId), "isActive": True, "deletedAt": None})
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    profile = await _get_or_create_partner(str(current_user["_id"]))
    existing = await warehouse_pickup_team_repository.get_application(data.warehouseId, str(profile["_id"]))
    if existing and existing.get("status") in ("pending", "approved"):
        raise HTTPException(status_code=400, detail=f"You already have a {existing.get('status')} application for this warehouse")
    application_id = await warehouse_pickup_team_repository.create_application({
        "warehouseId": ObjectId(data.warehouseId),
        "deliveryPartnerId": ObjectId(str(profile["_id"])),
        "userId": ObjectId(str(current_user["_id"])),
        "vehicleType": data.vehicleType,
        "vehicleNumber": data.vehicleNumber,
        "vehicleModel": data.vehicleModel,
        "vehicleYear": data.vehicleYear,
        "capacity": data.capacity,
        "fuelType": data.fuelType,
        "licenseDetails": data.licenseDetails or {},
        "verificationDetails": data.verificationDetails or {},
        "notes": data.notes,
    })
    if not application_id:
        raise HTTPException(status_code=400, detail="Failed to submit pickup team application")
    return {"success": True, "data": {"id": application_id, "status": "pending"}, "message": "Application submitted for warehouse approval"}


@router.get("/me/pickup-offers")
async def get_my_pickup_offers(current_user: dict = Depends(get_current_user)):
    """Show today's open and claimed routes for every approved pickup partner.

    Claimed routes stay visible so every partner can see who won the route.
    """
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can view pickup offers")
    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])
    memberships = await warehouse_pickup_team_repository.get_memberships_for_partner(partner_id)
    approved_memberships = [
        m for m in memberships if str(m.get("status") or "").lower() == "approved"
    ]
    warehouse_ids = [str(m["warehouseId"]) for m in approved_memberships if m.get("warehouseId")]

    # Repair legacy B2B orders that were already marked ready_for_pickup before
    # the B2B route-publishing hook existed. Only publish orders whose source
    # warehouse is one of this partner's approved warehouses; the offer remains
    # unassigned until a partner explicitly accepts it.
    if MongoDB.db is not None and warehouse_ids:
        warehouse_object_ids = [ObjectId(value) for value in warehouse_ids if ObjectId.is_valid(value)]
        warehouse_values = list(set(warehouse_ids + [str(value) for value in warehouse_object_ids]))
        warehouse_fields = (
            "assignedWarehouseId", "sourceWarehouseId", "warehouseId",
            "receivingWarehouseId", "pickupWarehouseId", "fulfillmentWarehouseId",
        )
        warehouse_match = [
            {field: {"$in": warehouse_object_ids}}
            for field in warehouse_fields
        ] + [
            {field: {"$in": warehouse_values}}
            for field in warehouse_fields
        ]
        legacy_b2b_orders = await MongoDB.db.b2b_orders.find({
            "status": "ready_for_pickup",
            "deletedAt": None,
            "$or": warehouse_match,
        }).sort("updatedAt", -1).to_list(length=200)
        for b2b_order in legacy_b2b_orders:
            b2b_id = str(b2b_order.get("_id") or "")
            if not b2b_id:
                continue
            # A B2B pickup can be published by both the legacy offer-repair
            # path and the assigned-route repair path. Search all supported
            # reference shapes and both BSON/string IDs before creating anything.
            b2b_id_values = [b2b_id]
            if ObjectId.is_valid(b2b_id):
                b2b_id_values.append(ObjectId(b2b_id))
            existing = await MongoDB.db.warehouse_pickup_routes.find_one({
                "deletedAt": None,
                "status": {"$nin": ["cancelled", "closed", "archived"]},
                "$or": [
                    {"b2bOrderId": {"$in": b2b_id_values}},
                    {"orderIds": {"$in": b2b_id_values}},
                    {"stops.b2bOrderId": {"$in": b2b_id_values}},
                    {"stops.orderId": {"$in": b2b_id_values}},
                    {"stops.orders.b2bOrderId": {"$in": b2b_id_values}},
                    {"stops.orders.orderId": {"$in": b2b_id_values}},
                ],
            })
            if existing:
                continue
            warehouse_id = next((
                str(b2b_order.get(field) or "")
                for field in warehouse_fields
                if str(b2b_order.get(field) or "") in warehouse_ids
                or (
                    isinstance(b2b_order.get(field), ObjectId)
                    and str(b2b_order.get(field)) in warehouse_ids
                )
            ), "")
            if not ObjectId.is_valid(warehouse_id):
                # Handle legacy nested warehouse references.
                for field in ("pickupWarehouse", "assignedWarehouse", "sourceWarehouse"):
                    ref_value = b2b_order.get(field)
                    if isinstance(ref_value, dict):
                        candidate = str(ref_value.get("_id") or ref_value.get("id") or ref_value.get("warehouseId") or "")
                        if candidate in warehouse_ids and ObjectId.is_valid(candidate):
                            warehouse_id = candidate
                            break
            if not ObjectId.is_valid(warehouse_id):
                continue

            farmer_id = str(b2b_order.get("farmerId") or "")
            try:
                farmer_doc = await farmer_repository.get_by_id(farmer_id) if ObjectId.is_valid(farmer_id) else None
            except Exception:
                farmer_doc = None
            farmer_doc = farmer_doc or {}
            farmer_location = farmer_doc.get("location") or farmer_doc.get("farmLocation") or farmer_doc.get("address") or {}
            if isinstance(farmer_location, str):
                farmer_location = {"formattedAddress": farmer_location}
            pickup_address = (
                farmer_doc.get("farmAddress") or farmer_doc.get("address")
                or b2b_order.get("farmAddress") or "Farm address not provided"
            )
            quantity = float(b2b_order.get("packedQuantityKg") or b2b_order.get("quantityKg") or b2b_order.get("quantity") or 0)
            order_number = str(b2b_order.get("orderNumber") or b2b_order.get("orderNo") or f"B2B-{b2b_id[-5:]}")
            collection_jobs = await warehouse_collection_repository.get_by_order(b2b_id, "b2b")
            collection_job = next((
                job for job in collection_jobs
                if str(job.get("status") or "") not in ("collected", "departed_farm", "arrived_warehouse", "cancelled")
            ), None)
            collection_id = str(collection_job.get("_id")) if collection_job else None
            if not collection_job:
                collection_id = await warehouse_collection_repository.create_job({
                    "warehouseId": ObjectId(warehouse_id),
                    "orderId": ObjectId(b2b_id),
                    "b2bOrderId": b2b_id,
                    "orderNumber": order_number,
                    "farmerId": ObjectId(farmer_id) if ObjectId.is_valid(farmer_id) else None,
                    "farmerName": farmer_doc.get("farmName") or farmer_doc.get("ownerName") or farmer_doc.get("name") or b2b_order.get("farmerName") or "Farmer",
                    "productName": b2b_order.get("productName") or "B2B produce",
                    "quantity": quantity,
                    "pickupLocation": farmer_location if isinstance(farmer_location, dict) else {},
                    "pickupAddress": pickup_address,
                    "collectionType": "b2b",
                    "status": "ready_for_pickup",
                    "createdFrom": "b2b_order_recovery",
                })
            now = datetime.utcnow()
            farmer_name = farmer_doc.get("farmName") or farmer_doc.get("ownerName") or farmer_doc.get("name") or b2b_order.get("farmerName") or "Farmer"
            await warehouse_pickup_route_repository.create_route({
                "routeNumber": order_number + "-PICKUP",
                "routeDate": now.strftime("%Y-%m-%d"),
                "warehouseId": ObjectId(warehouse_id),
                "status": "offered",
                "routeType": "b2b_farm_pickup",
                "isB2BPickup": True,
                "b2bOrderId": b2b_id,
                "orderIds": [b2b_id],
                "totalStops": 1,
                "totalOrders": 1,
                "totalQuantity": quantity,
                "stops": [{
                    "sequence": 1,
                    "farmKey": "b2b:" + b2b_id,
                    "b2bOrderId": b2b_id,
                    "collectionId": collection_id,
                    "orderId": b2b_id,
                    "orderNumber": order_number,
                    "farmerId": farmer_id or None,
                    "farmerName": farmer_name,
                    "productName": b2b_order.get("productName") or "B2B produce",
                    "quantity": quantity,
                    "status": "ready_for_pickup",
                    "pickupAddress": pickup_address,
                    "pickupLocation": farmer_location if isinstance(farmer_location, dict) else {},
                    "orders": [{
                        "b2bOrderId": b2b_id,
                        "collectionId": collection_id,
                        "orderId": b2b_id,
                        "orderNumber": order_number,
                        "farmerId": farmer_id or None,
                        "farmerName": farmer_name,
                        "productName": b2b_order.get("productName") or "B2B produce",
                        "quantity": quantity,
                        "status": "ready_for_pickup",
                        "pickupAddress": pickup_address,
                        "pickupLocation": farmer_location if isinstance(farmer_location, dict) else {},
                    }],
                }],
                "createdAt": now,
            })

    routes = await warehouse_pickup_route_repository.get_offered_for_warehouses(
        warehouse_ids, datetime.utcnow().strftime("%Y-%m-%d")
    )

    # Legacy repair may have left duplicate route documents for the same B2B
    # order. Collapse offers by B2B order ID, preferring assigned routes over
    # stale open copies so the same order is not offered twice.
    deduped = {}
    for route in routes:
        order_key = str(route.get("b2bOrderId") or "")
        if not order_key:
            for stop in route.get("stops") or []:
                order_key = str(stop.get("b2bOrderId") or stop.get("orderId") or "")
                if order_key:
                    break
        key = "b2b:" + order_key if order_key else "route:" + str(route.get("_id") or "")
        previous = deduped.get(key)
        if previous is None:
            deduped[key] = route
            continue
        priority = {"assigned": 3, "started": 3, "arrived_at_farm": 3, "collected": 3, "departed_farm": 3, "completed": 3, "returned_to_warehouse": 3, "offered": 1}
        if priority.get(str(route.get("status") or ""), 0) > priority.get(str(previous.get("status") or ""), 0):
            deduped[key] = route

    enriched = []
    for route in deduped.values():
        route = await enrich_route_assignment(route)
        winner_id = str(route.get("deliveryPartnerId") or "")
        route["claimState"] = (
            "open" if not winner_id else
            "mine" if winner_id == partner_id else
            "claimed_by_other"
        )
        route["canAccept"] = route["claimState"] == "open"
        enriched.append(await enrich_pickup_route_display(route))
    return {"success": True, "data": {"routes": enriched}}


@router.post("/me/pickup-offers/{route_id}/accept")
async def accept_pickup_offer(route_id: str, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can accept pickup offers")
    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])
    route = await warehouse_pickup_route_repository.get_by_id(route_id)
    if not route:
        raise HTTPException(status_code=404, detail="Pickup route not found")
    membership = await warehouse_pickup_team_repository.get_membership(str(route["warehouseId"]), partner_id)
    if not membership or str(membership.get("status") or "").lower() != "approved":
        raise HTTPException(status_code=403, detail="You are not an approved pickup partner for this warehouse")

    # Reject stale/duplicate offers before vehicle-capacity validation so a
    # route already claimed or returned to the warehouse cannot show a
    # misleading insufficient-capacity error.
    if str(route.get("status") or "").strip().lower() != "offered" or route.get("deliveryPartnerId"):
        raise HTTPException(
            status_code=409,
            detail="This pickup route is no longer available; refresh the pickup routes list.",
        )

    partner_name = ""
    try:
        partner_user = await UserService.get_user_by_id(str(profile.get("userId") or current_user["_id"]))
        if partner_user:
            partner_name = (
                f"{partner_user.get('firstName', '')} {partner_user.get('lastName', '')}".strip()
                or partner_user.get("name")
                or ""
            )
    except Exception:
        pass
    partner_name = partner_name or profile.get("name") or "Pickup Partner"
    vehicle_type = str(profile.get("vehicleType") or "")
    vehicle_number = str(profile.get("vehicleNumber") or "")
    route_weight = float(route.get("totalQuantity") or sum(float(s.get("quantity") or 0) for s in route.get("stops") or []))
    if not passes_vehicle_type({**profile, "vehicleType": vehicle_type}, route_weight):
        raise HTTPException(status_code=400, detail=f"Your {vehicle_type or 'vehicle'} cannot carry this {route_weight:g} kg pickup route.")
    active_count, committed_weight = await partner_commitment(partner_id)
    if not passes_capacity(profile, committed_weight, route_weight):
        raise HTTPException(status_code=400, detail="Your remaining vehicle capacity is not sufficient for this pickup route.")

    claimed = await warehouse_pickup_route_repository.claim_route(
        route_id,
        partner_id,
        partner_name=partner_name,
        vehicle_type=vehicle_type,
        vehicle_number=vehicle_number,
    )
    if not claimed:
        # Another partner may have won milliseconds earlier. Return the winner
        # details so the losing client can immediately render the correct state.
        latest = await warehouse_pickup_route_repository.get_by_id(route_id)
        if latest and latest.get("deliveryPartnerId"):
            latest = await enrich_route_assignment(latest)
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "This pickup route was already accepted by another pickup partner.",
                    "route": await enrich_pickup_route_display(latest),
                },
            )
        raise HTTPException(status_code=409, detail="This pickup route was already accepted by another pickup partner")

    claimed = await enrich_route_assignment(claimed)
    claimed["assignedBy"] = claimed.get("assignedBy") or ObjectId(partner_id)
    await assign_route(claimed, {**membership, "deliveryPartnerUserId": str(membership.get("userId") or current_user["_id"])})

    warehouse = await warehouse_repository.find_one({"_id": ObjectId(str(claimed["warehouseId"])), "deletedAt": None})
    if warehouse:
        manager_id = str(warehouse.get("managerId") or warehouse.get("userId") or "")
        if manager_id:
            await NotificationService.send_custom_notification(
                manager_id,
                f"Pickup route {claimed.get('routeNumber', route_id)} was accepted by {partner_name}.",
                title="Pickup Route Accepted",
                data={
                    "type": "warehouse_pickup_route_claimed",
                    "routeId": route_id,
                    "deliveryPartnerId": partner_id,
                    "deliveryPartnerName": partner_name,
                    "vehicleType": vehicle_type,
                    "vehicleNumber": vehicle_number,
                },
            )
    members = await warehouse_pickup_team_repository.get_approved_members(str(claimed["warehouseId"]))
    for member in members:
        member_partner_id = str(member.get("deliveryPartnerId") or "")
        if member_partner_id == partner_id:
            continue
        user_id = str(member.get("userId") or "")
        if user_id:
            await NotificationService.send_custom_notification(
                user_id,
                f"Pickup route {claimed.get('routeNumber', route_id)} was accepted by {partner_name}. "
                f"Vehicle: {vehicle_type or 'Not specified'} · {vehicle_number or 'Not specified'}. "
                "You cannot accept this route.",
                title="Pickup Route Already Accepted",
                data={
                    "type": "warehouse_pickup_route_closed",
                    "routeId": route_id,
                    "deliveryPartnerId": partner_id,
                    "deliveryPartnerName": partner_name,
                    "vehicleType": vehicle_type,
                    "vehicleNumber": vehicle_number,
                },
            )
    return {
        "success": True,
        "data": await enrich_pickup_route_display(await warehouse_pickup_route_repository.get_by_id(route_id)),
        "message": "Pickup route accepted successfully",
    }


@router.get("/me/trip-settlements")
async def get_my_farm_trip_settlements(
    base_amount: float = Query(500, ge=0, le=100000),
    current_user: dict = Depends(get_current_user),
):
    """Return completed farm collection trips with earned, paid and outstanding amounts."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can view trip settlements")

    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile.get("_id") or profile.get("id") or "")
    user_id = str(current_user["_id"])
    routes_by_id = {}
    for candidate_id in {partner_id, user_id}:
        if ObjectId.is_valid(candidate_id):
            for route in await warehouse_pickup_route_repository.get_by_partner(candidate_id):
                routes_by_id[str(route.get("_id"))] = route

    completed_statuses = {
        "completed", "returned_to_warehouse", "arrived_warehouse",
        "warehouse_received", "received", "stored",
    }
    route_rows = []
    route_ids = []
    for route in routes_by_id.values():
        route_status = str(route.get("status") or route.get("orderStatus") or route.get("collectionStatus") or "").strip().lower().replace("-", "_").replace(" ", "_")
        if route_status not in completed_statuses:
            continue
        route_id = str(route.get("_id") or route.get("id") or route.get("routeId") or "")
        if not route_id:
            continue
        route_ids.append(route_id)
        route_rows.append((route, route_id))

    # Payout records historically stored either the authenticated user ID
    # or the delivery-partner profile ID. Match both representations so real
    # warehouse payments are not silently displayed as zero.
    payout_rows = []
    if route_ids:
        partner_ids = {value for value in (user_id, partner_id) if value}
        partner_values = []
        for value in partner_ids:
            partner_values.append(value)
            if ObjectId.is_valid(value):
                partner_values.append(ObjectId(value))
        payout_rows = await MongoDB.get_collection("warehouse_partner_payouts").find({
            "deliveryPartnerId": {"$in": partner_values},
            "category": "farm_collection_trip",
            "referenceType": "pickup_route",
            "referenceId": {"$in": route_ids},
            "status": "paid",
            "$or": [{"deletedAt": None}, {"deletedAt": {"$exists": False}}],
        }).sort("paidAt", -1).to_list(length=5000)

    payouts_by_route = {}
    for payout in payout_rows:
        key = str(payout.get("referenceId") or "")
        payouts_by_route.setdefault(key, []).append(payout)

    settlements = []
    for route, route_id in route_rows:
        trip = route.get("tripSettlement") or route.get("settlement") or route.get("payment") or {}
        earned = trip.get("totalAmount")
        if earned is None:
            earned = trip.get("totalTripCost")
        if earned is None:
            earned = trip.get("approvedAmount")
        if earned is None:
            earned = route.get("totalTripCost")
        if earned is None:
            earned = route.get("tripCost")
        if earned is None:
            earned = route.get("transportCost")

        # Resolve the completed route's measured distance. Pickup route records
        # have used several field names over time, so inspect known top-level
        # and nested metrics without inventing a distance.
        distance_keys = (
            "actualDistanceKm", "actualDistance", "actualTravelDistanceKm",
            "distanceTravelledKm", "distanceTraveledKm", "distanceTravelled",
            "distanceTraveled", "totalDistanceKm", "totalDistance",
            "routeDistanceKm", "distanceKm", "distance",
        )
        def find_distance(value, depth=0):
            # Route schemas evolved over time; inspect nested tracking, route,
            # navigation and summary objects instead of relying on one schema.
            if depth > 6:
                return None
            if isinstance(value, dict):
                for key, candidate in value.items():
                    normalized_key = str(key).replace("_", "").replace("-", "").lower()
                    if normalized_key in {item.replace("_", "").lower() for item in distance_keys} and candidate is not None and not isinstance(candidate, bool):
                        try:
                            if isinstance(candidate, str):
                                match = re.search(r"-?\\d+(?:\\.\\d+)?", candidate.replace(",", ""))
                                number = float(match.group(0)) if match else 0
                            else:
                                number = float(candidate)
                            if number > 0:
                                return number
                        except (TypeError, ValueError):
                            pass
                for key, child in value.items():
                    if key in ("latitude", "longitude", "lat", "lng", "coordinates"):
                        continue
                    found = find_distance(child, depth + 1)
                    if found is not None:
                        return found
            elif isinstance(value, list):
                for child in value:
                    found = find_distance(child, depth + 1)
                    if found is not None:
                        return found
            return None

        enriched_route = await enrich_pickup_route_display(route)
        measured_distance_km = find_distance(route) or find_distance(enriched_route)

        # Older completed routes often have no saved distance field. Calculate
        # a road distance from the warehouse through each farm stop and back to
        # the receiving warehouse using the same OSRM driving service used by
        # the pickup-route workspace. Geocode saved addresses only when GPS is
        # absent; never substitute a city-centre/default coordinate.
        if measured_distance_km is None:
            def point_from_location(value, depth=0):
                if depth > 4:
                    return None
                if isinstance(value, (list, tuple)) and len(value) >= 2:
                    try:
                        lng, lat = float(value[0]), float(value[1])
                        if -180 <= lng <= 180 and -90 <= lat <= 90:
                            return (lng, lat)
                    except (TypeError, ValueError):
                        return None
                if isinstance(value, dict):
                    coords = value.get("coordinates")
                    point = point_from_location(coords, depth + 1) if coords is not None else None
                    if point:
                        return point
                    lat = value.get("lat", value.get("latitude"))
                    lng = value.get("lng", value.get("lon", value.get("longitude")))
                    try:
                        lat, lng = float(lat), float(lng)
                        if -90 <= lat <= 90 and -180 <= lng <= 180:
                            return (lng, lat)
                    except (TypeError, ValueError):
                        pass
                    for key in ("location", "geometry", "geo", "point", "coordinates"):
                        nested = value.get(key)
                        if isinstance(nested, dict):
                            point = point_from_location(nested, depth + 1)
                            if point:
                                return point
                return None

            async def resolve_trip_point(location, address_text):
                point = point_from_location(location)
                if point:
                    return point
                address_value = address_text
                if isinstance(location, str) and not address_value:
                    address_value = location
                if isinstance(location, dict) and not address_value:
                    address_value = ", ".join(str(location.get(key)) for key in (
                        "formattedAddress", "address", "farmAddress", "addressLine",
                        "addressLine1", "village", "town", "city", "district", "state", "pincode"
                    ) if location.get(key))
                if not address_value or address_value in ("Farm address not provided", "Address unavailable"):
                    return None
                try:
                    geocoded = await geocode_address({"address_line1": str(address_value), "country": "India"})
                    return point_from_location(geocoded)
                except Exception:
                    return None

            warehouse_location = (
                enriched_route.get("warehouseLocation")
                or enriched_route.get("warehouseAddress")
                or enriched_route.get("destinationAddress")
            )
            warehouse_point = await resolve_trip_point(
                warehouse_location,
                enriched_route.get("warehouseAddress") or enriched_route.get("destinationAddress")
            )
            trip_points = [warehouse_point] if warehouse_point else []
            for stop in enriched_route.get("stops") or []:
                stop_location = stop.get("pickupLocation") or stop.get("farmLocation") or stop.get("location")
                stop_address = stop.get("pickupAddress") or stop.get("farmAddress")
                stop_point = await resolve_trip_point(stop_location, stop_address)
                if stop_point and (not trip_points or trip_points[-1] != stop_point):
                    trip_points.append(stop_point)
            if warehouse_point and len(trip_points) > 1:
                if trip_points[-1] != warehouse_point:
                    trip_points.append(warehouse_point)
                try:
                    coordinates = ";".join(f"{lng},{lat}" for lng, lat in trip_points)
                    async with httpx.AsyncClient(timeout=12) as client:
                        response = await client.get(
                            f"https://router.project-osrm.org/route/v1/driving/{coordinates}",
                            params={"overview": "false", "steps": "false", "alternatives": "false"},
                        )
                        response.raise_for_status()
                        route_data = response.json()
                    driving_route = (route_data.get("routes") or [None])[0] if route_data.get("code") == "Ok" else None
                    if driving_route and float(driving_route.get("distance") or 0) > 0:
                        measured_distance_km = round(float(driving_route["distance"]) / 1000, 2)
                        await warehouse_pickup_route_repository.update_route(route_id, {
                            "actualDistanceKm": measured_distance_km,
                            "distanceSource": "osrm_driving_route",
                            "distanceCalculatedAt": datetime.utcnow(),
                        })
                        route["actualDistanceKm"] = measured_distance_km
                except Exception as exc:
                    logger.warning("Could not calculate driving distance for pickup route %s: %s", route_id, exc)

        # Farm collection trip settlement: base fare covers the first 3 km;
        # the distance rate includes fuel, and collected weight is paid separately.
        included_km = 3.0
        distance_rate = 18.0
        weight_rate = 0.50

        def collected_weight_kg(value, depth=0):
            if depth > 7:
                return 0.0
            if isinstance(value, list):
                return sum(collected_weight_kg(item, depth + 1) for item in value)
            if not isinstance(value, dict):
                return 0.0
            total = 0.0
            nested_orders = value.get("orders")
            if isinstance(nested_orders, list) and nested_orders:
                return sum(collected_weight_kg(item, depth + 1) for item in nested_orders)
            quantity = value.get("actualQuantity")
            if quantity is None:
                quantity = value.get("collectedQuantity")
            if quantity is None:
                quantity = value.get("quantity")
            if quantity is not None:
                try:
                    amount = max(0.0, float(quantity))
                    unit = str(value.get("unit") or value.get("quantityUnit") or "kg").strip().lower()
                    if unit in {"g", "gram", "grams"}:
                        amount /= 1000.0
                    elif unit in {"quintal", "quintals", "q"}:
                        amount *= 100.0
                    elif unit in {"ton", "tonne", "tonnes", "t"}:
                        amount *= 1000.0
                    total += amount
                except (TypeError, ValueError):
                    pass
            # A stop may contain collected totals instead of order rows.
            if quantity is None:
                for key in ("collectedWeightKg", "totalCollectedWeightKg", "totalWeightKg"):
                    try:
                        if value.get(key) is not None:
                            total += max(0.0, float(value[key]))
                            break
                    except (TypeError, ValueError):
                        pass
            return total

        stops = enriched_route.get("stops") or route.get("stops") or route.get("pickupStops") or []
        collected_weight_kg_value = round(collected_weight_kg(stops), 2)
        calculation = None
        if measured_distance_km is not None and collected_weight_kg_value > 0:
            extra_km = max(0.0, measured_distance_km - included_km)
            base_fare = float(base_amount)
            distance_fare = extra_km * distance_rate
            weight_handling = collected_weight_kg_value * weight_rate
            earned = round(base_fare + distance_fare + weight_handling, 2)
            calculation = {
                "baseAmount": round(base_fare, 2),
                "includedDistanceKm": included_km,
                "extraDistanceKm": round(extra_km, 2),
                "distanceRatePerKm": distance_rate,
                "distanceFare": round(distance_fare, 2),
                "collectedWeightKg": collected_weight_kg_value,
                "weightRatePerKg": weight_rate,
                "weightHandling": round(weight_handling, 2),
                "fuelIncluded": True,
                "waitingCharge": 0,
                "tollParking": 0,
                "distanceKm": round(measured_distance_km, 2),
                "totalAmount": earned,
                "formula": "base fare + (distance beyond 3 km × ₹18/km) + (collected weight × ₹0.50/kg); fuel included; no waiting charge",
            }

        earned_amount = round(max(0.0, float(earned)), 2) if earned is not None else None
        trip_payouts = payouts_by_route.get(route_id, [])
        paid_amount = round(sum(float(row.get("amount") or 0) for row in trip_payouts), 2)
        balance = round(max(0.0, earned_amount - paid_amount), 2) if earned_amount is not None else None
        payment_status = (
            "paid" if earned_amount is not None and earned_amount > 0 and balance is not None and balance <= 0.009
            else "partially_paid" if paid_amount > 0 and (earned_amount is None or balance is None or balance > 0.009)
            else "unpaid"
        )
        settlements.append({
            **enriched_route,
            "id": route_id,
            "earnedAmount": earned_amount,
            "distanceKm": measured_distance_km,
            "distanceSource": route.get("distanceSource") or ("saved_trip_distance" if find_distance(route) is not None else "osrm_driving_route" if measured_distance_km is not None else None),
            "settlementCalculation": calculation,
            "collectedWeightKg": collected_weight_kg_value,
            "paidAmount": paid_amount,
            "remainingBalance": balance,
            "paymentStatus": payment_status,
            "payouts": trip_payouts,
        })

    return {"success": True, "data": {"settlements": _serialize_delivery_data(settlements)}}


@router.get("/me/pickup-routes")
async def get_my_pickup_routes(
    date: Optional[str] = None,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access pickup routes")
    profile = await _get_or_create_partner(str(current_user["_id"]))
    # Return recent route history as well as active routes. The delivery-partner
    # page needs completed routes to calculate Today/Yesterday pending/completed
    # summaries accurately. Keep unfinished older routes visible as carryovers.
    partner_id = str(profile["_id"])
    user_id = str(current_user["_id"])
    # Some older assignments stored the delivery profile ID, while newer UI
    # selections can carry the authenticated user ID. Read routes by both IDs
    # and de-duplicate them; this is a compatibility bridge, not a permission bypass.
    routes_by_id = {}
    for candidate_id in {partner_id, user_id}:
        if ObjectId.is_valid(candidate_id):
            for route in await warehouse_pickup_route_repository.get_by_partner(candidate_id):
                routes_by_id[str(route.get("_id"))] = route
    routes = list(routes_by_id.values())

    # B2B orders live in b2b_orders, not the retail orders collection. Repair
    # legacy assignments from the correct collection so existing assignments
    # become visible without asking warehouse staff to reassign them.
    assigned_orders = []
    partner_object_ids = [ObjectId(x) for x in {partner_id, user_id} if ObjectId.is_valid(x)]
    partner_strings = list({partner_id, user_id})
    # Assignment forms have changed over time: some rows store the partner ID,
    # others store the approved membership/application ID. Resolve all approved
    # memberships for this delivery profile and include their IDs in the repair
    # query so an assigned B2B order cannot disappear from the driver's route.
    membership_ids = []
    try:
        memberships = await warehouse_pickup_team_repository.get_memberships_for_partner(partner_id)
        membership_ids = [ObjectId(str(m["_id"])) for m in memberships if ObjectId.is_valid(str(m.get("_id") or ""))]
    except Exception:
        logger.exception("Could not resolve pickup memberships for delivery partner %s", partner_id)
    assignment_ids = list({str(x) for x in (partner_object_ids + membership_ids)})
    assignment_strings = list(set(partner_strings + assignment_ids))
    if MongoDB.db is not None:
        # Older B2B records have used both flat and nested assignment fields,
        # and some legacy records omit deletedAt entirely. Query the known flat
        # fields first, then inspect a bounded set of active pickup orders for
        # nested assignment objects so an already-assigned order is not hidden.
        assignment_fields = (
            "pickupTeam", "pickupPartnerId", "assignedPickupPartnerId",
            "pickupAssignedPartnerId", "pickupDeliveryPartnerId",
            "assignedDeliveryPartnerId", "deliveryPartnerId",
        )
        assignment_ids_objects = [ObjectId(x) for x in assignment_ids if ObjectId.is_valid(x)]
        assignment_query = {
            "$or": [
                *[
                    {field: {"$in": assignment_ids_objects}}
                    for field in assignment_fields
                ],
                *[
                    {field: {"$in": assignment_strings}}
                    for field in assignment_fields
                ],
            ]
        }
        assigned_orders = await MongoDB.db.b2b_orders.find({
            "status": {"$in": ["ready_for_pickup", "picked_up"]},
            "$and": [
                {"$or": assignment_query["$or"]},
                {"$or": [{"deletedAt": None}, {"deletedAt": {"$exists": False}}]},
            ],
        }).sort("pickupAssignedAt", -1).to_list(length=300)
        # Mongo's flat-field query cannot match assignment objects such as
        # pickupAssignment.partnerId. Merge those records by inspecting the
        # same active status queue and matching only IDs belonging to this
        # authenticated delivery partner or their approved membership.
        nested_paths = (
            "pickupAssignment.partnerId", "pickupAssignment.deliveryPartnerId",
            "pickupAssignment.pickupTeam", "pickupAssignment.membershipId",
            "pickup.assignmentId", "pickup.deliveryPartnerId",
            "logistics.pickupTeam", "logistics.deliveryPartnerId",
        )
        nested_query = {"$or": [
            {path: {"$in": assignment_ids_objects}} for path in nested_paths
        ] + [
            {path: {"$in": assignment_strings}} for path in nested_paths
        ]}
        nested_orders = await MongoDB.db.b2b_orders.find({
            "status": {"$in": ["ready_for_pickup", "picked_up"]},
            "$and": [
                {"$or": nested_query["$or"]},
                {"$or": [{"deletedAt": None}, {"deletedAt": {"$exists": False}}]},
            ],
        }).sort("pickupAssignedAt", -1).to_list(length=300)
        seen_order_ids = {str(item.get("_id") or "") for item in assigned_orders}
        assigned_orders.extend(
            item for item in nested_orders
            if str(item.get("_id") or "") not in seen_order_ids
        )
    existing_b2b_ids = {
        str(route.get("b2bOrderId") or "")
        for route in routes
        if route.get("b2bOrderId")
    }
    for order in assigned_orders:
        order_id = str(order.get("_id") or "")
        if not order_id or order_id in existing_b2b_ids:
            continue
        warehouse_id = str(
            order.get("pickupWarehouseId")
            or order.get("assignedWarehouseId")
            or order.get("sourceWarehouseId")
            or order.get("sourceWarehouse")
            or order.get("warehouseId")
            or order.get("fulfillmentWarehouseId")
            or ""
        )
        # Some legacy documents persist the warehouse as a nested reference.
        if not ObjectId.is_valid(warehouse_id):
            warehouse_ref = order.get("pickupWarehouse") or order.get("assignedWarehouse") or order.get("sourceWarehouse")
            if isinstance(warehouse_ref, dict):
                warehouse_id = str(warehouse_ref.get("_id") or warehouse_ref.get("id") or warehouse_ref.get("warehouseId") or "")
        if not ObjectId.is_valid(warehouse_id):
            logger.warning("Skipping B2B pickup route repair for order %s: missing valid pickup warehouse", order_id)
            continue
        membership = await warehouse_pickup_team_repository.get_membership(warehouse_id, partner_id)
        if not membership:
            membership = await warehouse_pickup_team_repository.get_membership(warehouse_id, user_id)
        # The persisted assignment itself is authoritative for legacy rows; still
        # require a valid registered warehouse before creating the route.
        if not membership and not (str(order.get("pickupTeam") or "") in {partner_id, user_id}):
            continue
        farmer_id = str(order.get("farmerId") or "")
        farmer_doc = await farmer_repository.get_by_id(farmer_id) if ObjectId.is_valid(farmer_id) else None
        farmer_doc = farmer_doc or {}
        location = farmer_doc.get("location") or farmer_doc.get("farmLocation") or farmer_doc.get("address") or {}
        if isinstance(location, str):
            location = {"formattedAddress": location}
        pickup_address = farmer_doc.get("farmAddress") or farmer_doc.get("address") or order.get("farmAddress") or "Farm address not provided"
        quantity = float(order.get("packedQuantityKg") or order.get("quantityKg") or order.get("quantity") or 0)
        order_number = str(order.get("orderNumber") or order.get("orderNo") or f"B2B-{order_id[-6:]}")
        collection_jobs = await warehouse_collection_repository.get_by_order(order_id, "b2b")
        collection_job = next((job for job in collection_jobs if str(job.get("status") or "") not in ("collected", "departed_farm", "arrived_warehouse", "cancelled")), None)
        collection_id = str(collection_job.get("_id")) if collection_job else None
        if not collection_job:
            collection_id = await warehouse_collection_repository.create_job({
                "warehouseId": ObjectId(warehouse_id), "orderId": ObjectId(order_id),
                "b2bOrderId": order_id, "orderNumber": order_number,
                "farmerId": ObjectId(farmer_id) if ObjectId.is_valid(farmer_id) else None,
                "farmerName": farmer_doc.get("farmName") or farmer_doc.get("ownerName") or farmer_doc.get("name") or "Farmer",
                "productName": order.get("productName") or "B2B produce", "quantity": quantity,
                "pickupLocation": location if isinstance(location, dict) else {},
                "pickupAddress": pickup_address, "collectionType": "b2b",
                "status": "ready_for_pickup", "createdFrom": "b2b_order",
            })
        now = datetime.utcnow()
        route_data = {
            "warehouseId": ObjectId(warehouse_id), "deliveryPartnerId": ObjectId(partner_id),
            "deliveryPartnerName": membership.get("name") or membership.get("partnerName") or "Pickup partner",
            "deliveryPartnerVehicleType": membership.get("vehicleType"),
            "deliveryPartnerVehicleNumber": order.get("pickupVehicle") or membership.get("vehicleNumber") or "PENDING",
            "routeNumber": order_number + "-PICKUP", "routeDate": now.strftime("%Y-%m-%d"),
            "routeType": "b2b_farm_pickup", "isB2BPickup": True, "b2bOrderId": order_id,
            "orderIds": [order_id], "status": "assigned", "totalStops": 1, "totalOrders": 1,
            "totalQuantity": quantity, "createdAt": now, "assignedAt": order.get("pickupAssignedAt") or now,
            "stops": [{
                "sequence": 1, "farmKey": f"b2b:{order_id}", "b2bOrderId": order_id,
                "collectionId": collection_id, "orderId": order_id, "orderNumber": order_number,
                "farmerId": farmer_id or None,
                "farmerName": farmer_doc.get("farmName") or farmer_doc.get("ownerName") or farmer_doc.get("name") or "Farmer",
                "productName": order.get("productName") or "B2B produce", "quantity": quantity,
                "status": "ready_for_pickup", "pickupAddress": pickup_address,
                "pickupLocation": location if isinstance(location, dict) else {},
                "orders": [{
                    "b2bOrderId": order_id, "collectionId": collection_id, "orderId": order_id,
                    "orderNumber": order_number, "farmerId": farmer_id or None,
                    "productName": order.get("productName") or "B2B produce",
                    "quantity": quantity, "status": "ready_for_pickup", "pickupAddress": pickup_address,
                    "pickupLocation": location if isinstance(location, dict) else {},
                }],
            }],
        }
        route_id = await warehouse_pickup_route_repository.create_route(route_data)
        if route_id:
            created_route = await warehouse_pickup_route_repository.get_by_id(route_id)
            if created_route:
                routes.append(created_route)
                existing_b2b_ids.add(order_id)

    # A B2B pickup route must remain visible to the assigned partner after
    # physical return to the warehouse. Arrival is not receipt: only the
    # warehouse's Confirm Warehouse Receipt action writes warehouseReceivedAt
    # on the original B2B order. Project that confirmed state onto the route
    # response so the partner assignment is completed only after warehouse
    # staff has accepted the goods.
    b2b_collection = MongoDB.db.b2b_orders if MongoDB.db is not None else None
    if b2b_collection is not None:
        for route in routes:
            route_type = str(route.get("routeType") or "").strip().lower()
            if not (route.get("isB2BPickup") or route_type == "b2b_farm_pickup" or route.get("b2bOrderId")):
                continue
            b2b_order_id = str(route.get("b2bOrderId") or "")
            if not ObjectId.is_valid(b2b_order_id):
                continue
            b2b_order = await b2b_collection.find_one({
                "_id": ObjectId(b2b_order_id),
                "$or": [{"deletedAt": None}, {"deletedAt": {"$exists": False}}, {"deletedAt": ""}],
            })
            if not b2b_order:
                continue
            b2b_status = str(b2b_order.get("status") or "").strip().lower()
            warehouse_receipt_confirmed = bool(b2b_order.get("warehouseReceivedAt")) or b2b_status in {
                "warehouse_received", "transfer_in_transit", "destination_warehouse_received",
                "in_transit", "delivered", "completed",
            }
            if warehouse_receipt_confirmed:
                route["status"] = "warehouse_received"
                route["warehouseReceivedAt"] = b2b_order.get("warehouseReceivedAt")
            # Otherwise preserve returned_to_warehouse / arrived_warehouse:
            # the frontend keeps these as active, awaiting warehouse receipt.

    display_routes = []
    for route in routes:
        display_routes.append(await enrich_pickup_route_display(route))
    return {"success": True, "data": {"routes": display_routes}}


@router.put("/me/pickup-routes/{route_id}/status")
async def update_my_pickup_route_status(
    route_id: str,
    route_status: str = Query(..., alias="status", pattern="^(started|arrived_at_farm|collected|departed_farm|completed|returned_to_warehouse)$"),
    collectionId: Optional[str] = Query(None),
    actualQuantity: Optional[float] = Query(None, ge=0),
    notes: Optional[str] = Query(None),
    actualQuantities: Optional[Dict[str, float]] = Body(None),
    current_user: dict = Depends(get_current_user),
):
    """Pickup partner is the source of truth for route and farm-stop progress."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can update pickup routes")

    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])
    route = await warehouse_pickup_route_repository.get_by_id(route_id)
    if not route or str(route.get("deliveryPartnerId")) != partner_id:
        raise HTTPException(status_code=404, detail="Pickup route not found")

    # Normalize legacy routes saved as one stop per order into farm-level stops
    # before processing actions, not just when formatting the response.
    route = await enrich_pickup_route_display(route)
    now = datetime.utcnow()
    stops = route.get("stops") or []

    async def sync_order_status(job: dict, collection_status: str, collected_quantity: Optional[float] = None):
        # B2B orders live in b2b_orders, not the customer orders collection.
        # Resolve the B2B ID separately so pickup progress updates the exact
        # document displayed by /b2b/warehouse/fulfillment.
        b2b_order_id = str(job.get("b2bOrderId") or "")
        linked_order_id = str(job.get("orderId") or "")
        collection_type = str(job.get("collectionType") or "").strip().lower()
        order_number = str(job.get("b2bOrderNumber") or job.get("orderNumber") or "")
        is_b2b_collection = (
            bool(b2b_order_id)
            or collection_type in {"b2b", "bulk_harvest_pickup", "b2b_pickup", "business_order"}
            or order_number.upper().startswith(("B2B-", "ORD-B2B-"))
        )
        # Some legacy collection jobs only saved the readable B2B order number
        # and put the B2B document ID in orderId. Resolve by ID first, then by
        # the stable order number so warehouse progress reaches b2b_orders.
        if is_b2b_collection and not ObjectId.is_valid(b2b_order_id):
            candidate_id = b2b_order_id or linked_order_id
            if ObjectId.is_valid(candidate_id):
                candidate = await b2b_order_repository.get_by_id(candidate_id)
                if candidate:
                    b2b_order_id = str(candidate.get("_id"))
            if not ObjectId.is_valid(b2b_order_id) and order_number:
                candidate = await b2b_order_repository.find_one({
                    "$or": [
                        {"orderNumber": order_number},
                        {"orderNo": order_number},
                        {"referenceNumber": order_number},
                    ],
                    "deletedAt": None,
                })
                if candidate:
                    b2b_order_id = str(candidate.get("_id"))
        primary_order_id = b2b_order_id or linked_order_id
        order_ids = list(dict.fromkeys(
            str(value) for value in (primary_order_id, linked_order_id, b2b_order_id)
            if value and ObjectId.is_valid(str(value))
        ))
        if not order_ids:
            logger.warning(
                "Pickup route %s: unable to resolve linked order for collection job %s (type=%s, orderNumber=%s, b2bOrderId=%s, orderId=%s)",
                route_id, job.get("_id"), collection_type, order_number, b2b_order_id, linked_order_id,
            )
            return
        order_id = b2b_order_id if is_b2b_collection and ObjectId.is_valid(b2b_order_id) else order_ids[0]
        stage_map = {
            "en_route": "collection_en_route",
            "arrived_at_farm": "collection_arrived",
            "collected": "collected",
            "departed_farm": "collection_departed",
            "arrived_warehouse": "warehouse_arrived",
        }
        order_update = {
            "warehouseCollectionStatus": collection_status,
            "warehouseFulfillmentStage": stage_map.get(collection_status, collection_status),
            "updatedAt": datetime.utcnow(),
        }
        # Keep the B2B fulfillment queue in sync with the pickup team's route.
        if is_b2b_collection and collection_status in ("collected", "departed_farm", "arrived_warehouse"):
            order_update["status"] = "picked_up"
            order_update.setdefault("pickedUpAt", datetime.utcnow())
        if str(job.get("collectionType") or "") == "packed_orders_transfer" and collection_status in ("collected", "departed_farm"):
            order_update.update({
                "fulfillmentStage": "dispatched",
                "deliveryDispatchStatus": "in_transit_to_warehouse",
                "deliveryDispatchAt": datetime.utcnow(),
            })
        ignore_terminal_b2b_update = False
        if is_b2b_collection and ObjectId.is_valid(b2b_order_id):
            # Pickup routes can be replayed or updated late. Never let an old
            # collection message reopen a delivered/completed/cancelled B2B order.
            current_b2b = await b2b_order_repository.get_by_id(b2b_order_id)
            ignore_terminal_b2b_update = bool(
                current_b2b
                and (
                    str(current_b2b.get("status") or "").lower() in {"delivered", "completed", "cancelled"}
                    or current_b2b.get("deliveredAt")
                    or current_b2b.get("completedAt")
                    or current_b2b.get("cancelledAt")
                )
            )
            if ignore_terminal_b2b_update:
                logger.warning(
                    "Ignoring stale pickup progress for terminal B2B order %s (status=%s, route=%s, collection=%s)",
                    b2b_order_id, current_b2b.get("status"), route_id, collection_status,
                )
            else:
                # This is the exact collection read by /b2b/warehouse/fulfillment.
                updated_b2b = await b2b_order_repository.update({"_id": ObjectId(b2b_order_id)}, order_update)
                if not updated_b2b:
                    logger.warning("Pickup route %s: B2B order %s was not updated for stage %s", route_id, b2b_order_id, collection_status)
            # A separate customer order may be linked; keep it synchronized only
            # when it is a distinct, valid ID.
            if ObjectId.is_valid(linked_order_id) and linked_order_id != b2b_order_id:
                await order_repository.update({"_id": ObjectId(linked_order_id)}, order_update)
        else:
            for candidate_order_id in order_ids:
                await order_repository.update({"_id": ObjectId(candidate_order_id)}, order_update)
        if ignore_terminal_b2b_update:
            return
        titles = {
            "en_route": ("Collection partner en route", "The assigned pickup partner has started travelling to collect the shipment."),
            "arrived_at_farm": ("Pickup partner arrived at farm", "The pickup partner has arrived at the farm and is checking the shipment."),
            "collected": ("Shipment collected from farm", f"The pickup partner recorded {collected_quantity:g} kg collected." if collected_quantity is not None else "The shipment was collected from the farm."),
            "departed_farm": ("Pickup partner departed farm", "The pickup partner has departed the farm with the collected shipment."),
            "arrived_warehouse": ("Shipment arrived at warehouse", "The pickup route returned to the warehouse. Receiving and quality inspection are now required."),
        }
        title, message = titles[collection_status]
        tracking_repository = b2b_order_repository if is_b2b_collection else order_repository
        await tracking_repository.append_tracking_event(
            order_id,
            f"collection_{collection_status}",
            title,
            message,
            actor_id=str(current_user["_id"]),
            actor_role="delivery",
            metadata={"routeId": route_id, "collectionId": str(job.get("_id"))},
        )
        refreshed = await tracking_repository.get_by_id(order_id)
        if refreshed:
            try:
                await NotificationService.send_order_workflow_update(
                    refreshed,
                    stage=stage_map.get(collection_status, collection_status),
                    title=f"Order #{refreshed.get('orderNumber') or order_id}: {title.lower()}",
                    message=message,
                    actor_role="delivery",
                )
            except Exception:
                logger.exception("Unable to notify about pickup route progress")

    def stop_collection_ids(stop: Dict[str, Any]) -> List[str]:
        values = stop.get("collectionIds") or [
            order.get("collectionId") for order in (stop.get("orders") or [])
        ] or [stop.get("collectionId")]
        return list(dict.fromkeys(
            str(value) for value in values if value and ObjectId.is_valid(str(value))
        ))

    # Starting the route marks every order in every farm group En Route.
    if collectionId is None and route_status == "started":
        current = str(route.get("status") or "assigned")
        if current != "assigned":
            raise HTTPException(status_code=400, detail=f"Invalid route transition: {current} -> started")
        for stop in stops:
            stop["status"] = "en_route"
            for order in stop.get("orders") or []:
                order["status"] = "en_route"
            for stop_collection_id in stop_collection_ids(stop):
                job = await warehouse_collection_repository.get_by_id(stop_collection_id)
                if not job or str(job.get("pickupRouteId") or "") != route_id:
                    continue
                if str(job.get("status") or "") in ("team_assigned", "ready_for_pickup", "pending"):
                    await warehouse_collection_repository.update_job(stop_collection_id, {
                        "status": "en_route",
                        "enRouteAt": now,
                    })
                    await sync_order_status(job, "en_route")
        await warehouse_pickup_route_repository.update_route(route_id, {
            "status": "started",
            "startedAt": now,
            "stops": stops,
        })
        updated = await warehouse_pickup_route_repository.get_by_id(route_id)
        return {"success": True, "data": await enrich_pickup_route_display(updated), "message": "Pickup route started"}

    # A route stop is a FARM. Arrival/departure are farm-level actions, while
    # the actual quantity confirmation is recorded individually for each order.
    if collectionId is not None:
        if route_status not in ("arrived_at_farm", "collected", "departed_farm"):
            raise HTTPException(status_code=400, detail="This action must update a farm stop, not the whole route")
        if str(route.get("status") or "") not in ("started", "arrived_at_farm", "collected", "departed_farm"):
            raise HTTPException(status_code=400, detail="Start the pickup route before updating farm stops")
        if not ObjectId.is_valid(collectionId):
            raise HTTPException(status_code=400, detail="Invalid collection order ID")

        target_stop = next(
            (stop for stop in stops if collectionId in stop_collection_ids(stop)),
            None,
        )
        if target_stop is None:
            raise HTTPException(status_code=404, detail="Farm stop not found on this route")
        farm_collection_ids = stop_collection_ids(target_stop)
        if not farm_collection_ids:
            raise HTTPException(status_code=400, detail="This farm stop has no linked orders")

        async def get_authorized_farm_jobs() -> List[Dict[str, Any]]:
            farm_jobs = []
            for farm_collection_id in farm_collection_ids:
                farm_job = await warehouse_collection_repository.get_by_id(farm_collection_id)
                # The route itself was loaded above and ownership-checked against
                # the authenticated delivery-partner profile. Legacy collection jobs
                # may store collectionTeamId as a membership ID, login-user ID, or
                # stale team reference rather than the partner profile ID. The route
                # link plus route ownership is the authoritative assignment check;
                # requiring collectionTeamId == partner_id incorrectly blocks valid
                # assigned routes when the IDs use different representations.
                if not farm_job:
                    raise HTTPException(
                        status_code=404,
                        detail=f"Farm collection job {farm_collection_id} no longer exists",
                    )

                linked_route_id = str(farm_job.get("pickupRouteId") or "").strip()
                # Older pickup routes can contain a collection ID in their stop
                # payload even though the collection job never received the
                # pickupRouteId back-reference. Since this route was loaded and
                # ownership-checked above, and this job ID is explicitly present
                # in the selected stop, safely repair only a missing back-reference.
                if not linked_route_id:
                    repair = {"pickupRouteId": ObjectId(route_id)}
                    if not farm_job.get("collectionTeamId"):
                        repair["collectionTeamId"] = ObjectId(partner_id)
                    await warehouse_collection_repository.update_job(
                        str(farm_job["_id"]), repair
                    )
                    farm_job = {
                        **farm_job,
                        "pickupRouteId": ObjectId(route_id),
                        **({"collectionTeamId": ObjectId(partner_id)} if not farm_job.get("collectionTeamId") else {}),
                    }
                    linked_route_id = route_id

                if linked_route_id != route_id:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            f"Farm collection job {farm_collection_id} is linked to "
                            "a different pickup route. Refresh/reassign the route before "
                            "recording farm arrival."
                        ),
                    )
                farm_jobs.append(farm_job)
            return farm_jobs

        farm_jobs = await get_authorized_farm_jobs()

        if route_status == "arrived_at_farm":
            # This action is for the physical farm. Orders already collected or
            # departed are kept as-is; only unfinished orders at this farm move
            # to Arrived at Farm.
            allowed_arrival = {"team_assigned", "ready_for_pickup", "en_route", "arrived_at_farm"}
            already_advanced = {"collected", "departed_farm"}
            invalid = [
                job for job in farm_jobs
                if str(job.get("status") or "") not in allowed_arrival | already_advanced
            ]
            if invalid:
                raise HTTPException(
                    status_code=400,
                    detail="One or more orders at this farm cannot move to Arrived at Farm from their current status.",
                )
            for farm_job in farm_jobs:
                current_status = str(farm_job.get("status") or "")
                if current_status in already_advanced or current_status == "arrived_at_farm":
                    continue
                await warehouse_collection_repository.update_job(str(farm_job["_id"]), {
                    "status": "arrived_at_farm",
                    "arrivedAtFarmAt": now,
                })
                await sync_order_status(farm_job, "arrived_at_farm")
            for order in target_stop.get("orders") or []:
                if str(order.get("status") or "") not in already_advanced:
                    order["status"] = "arrived_at_farm"
                    order["arrivedAtFarmAt"] = now
            refreshed_jobs = await get_authorized_farm_jobs()
            refreshed_statuses = [str(value.get("status") or "") for value in refreshed_jobs]
            if all(value == "departed_farm" for value in refreshed_statuses):
                target_stop["status"] = "departed_farm"
            elif all(value in ("collected", "departed_farm") for value in refreshed_statuses):
                target_stop["status"] = "collected"
            else:
                target_stop["status"] = "arrived_at_farm"

        elif route_status == "collected":
            # Packed order transfers already have a verified quantity from
            # Farmer Packing & Checking. Only non-packed collection types need
            # the delivery partner to enter a measured quantity.
            outstanding_farm_jobs = [
                value for value in farm_jobs
                if str(value.get("status") or "") == "arrived_at_farm"
            ]
            all_outstanding_are_packed = bool(outstanding_farm_jobs) and all(
                str(value.get("collectionType") or "") == "packed_orders_transfer"
                for value in outstanding_farm_jobs
            )
            if actualQuantities is not None or all_outstanding_are_packed:
                actual_quantities = actualQuantities or {}
                farm_jobs_by_id = {str(value.get("_id")): value for value in farm_jobs}
                collectible_ids = [
                    key for key, value in farm_jobs_by_id.items()
                    if str(value.get("status") or "") == "arrived_at_farm"
                ]
                if not collectible_ids:
                    raise HTTPException(status_code=400, detail="There are no outstanding orders to collect at this farm")

                manual_quantity_ids = [
                    key for key in collectible_ids
                    if str(farm_jobs_by_id[key].get("collectionType") or "") != "packed_orders_transfer"
                ]
                if set(actual_quantities.keys()) != set(manual_quantity_ids):
                    raise HTTPException(
                        status_code=400,
                        detail="Enter the actual quantity for each order that requires measuring, then confirm all together.",
                    )

                confirmed_quantities: Dict[str, float] = {}
                for order_collection_id in collectible_ids:
                    order_job = farm_jobs_by_id[order_collection_id]
                    collection_type = str(order_job.get("collectionType") or "")
                    qty = None

                    if collection_type == "packed_orders_transfer":
                        # Prefer the exact quantity saved during packing. The
                        # collection job quantity is the final fallback because
                        # incoming stock is created from the packed shipment.
                        qty = order_job.get("actualPackedQuantity")
                        if qty is None:
                            qty = order_job.get("packedQuantity")

                        if qty is None:
                            order_id = str(order_job.get("orderId") or "")
                            packed_order = await order_repository.get_by_id(order_id) if ObjectId.is_valid(order_id) else None
                            items = (packed_order or {}).get("items") or []
                            product_id = str(order_job.get("productId") or "")
                            matching_items = [
                                item for item in items
                                if product_id and str(item.get("productId") or item.get("product_id") or "") == product_id
                            ]
                            if not matching_items and len(items) == 1:
                                matching_items = items
                            for item in matching_items:
                                qty = item.get("actualPackedQuantity")
                                if qty is None:
                                    qty = item.get("packedQuantity")
                                if qty is None:
                                    qty = item.get("quantity")
                                if qty is not None:
                                    break

                        if qty is None:
                            qty = order_job.get("quantity")
                    else:
                        qty = actual_quantities.get(order_collection_id)

                    if qty is None or float(qty) <= 0:
                        raise HTTPException(
                            status_code=400,
                            detail="A valid collection quantity is missing for one order at this farm. Check the packed quantity or enter the measured quantity before confirming collection.",
                        )
                    confirmed_quantities[order_collection_id] = float(qty)

                for order_collection_id in collectible_ids:
                    order_job = farm_jobs_by_id[order_collection_id]
                    qty = confirmed_quantities[order_collection_id]
                    await warehouse_collection_repository.update_job(order_collection_id, {
                        "status": "collected",
                        "collectedAt": now,
                        "actualCollectedQuantity": qty,
                        "quantityVariance": qty - float(order_job.get("quantity") or 0),
                        **({"collectionNotes": notes} if notes else {}),
                    })
                    await sync_order_status(order_job, "collected", qty)
                    for order in target_stop.get("orders") or []:
                        if str(order.get("collectionId") or "") == order_collection_id:
                            order["status"] = "collected"
                            order["actualQuantity"] = qty
                            order["collectedAt"] = now

                refreshed_jobs = await get_authorized_farm_jobs()
                farm_states = [str(value.get("status") or "") for value in refreshed_jobs]
                if all(value == "departed_farm" for value in farm_states):
                    target_stop["status"] = "departed_farm"
                elif all(value in ("collected", "departed_farm") for value in farm_states):
                    target_stop["status"] = "collected"
                else:
                    target_stop["status"] = "arrived_at_farm"
            else:
                # Compatibility for older clients submitting one order per request.
                job = next((value for value in farm_jobs if str(value.get("_id")) == collectionId), None)
                if not job:
                    raise HTTPException(status_code=404, detail="The selected order is not part of this farm stop")
                if str(job.get("status") or "") != "arrived_at_farm":
                    raise HTTPException(
                        status_code=400,
                        detail=f"Confirm arrival at the farm before recording collection (current status: {job.get('status')})",
                    )
                if actualQuantity is None or actualQuantity <= 0:
                    raise HTTPException(status_code=400, detail="Enter the actual collected quantity (kg) before confirming collection")
                await warehouse_collection_repository.update_job(collectionId, {
                    "status": "collected",
                    "collectedAt": now,
                    "actualCollectedQuantity": actualQuantity,
                    "quantityVariance": float(actualQuantity) - float(job.get("quantity") or 0),
                    **({"collectionNotes": notes} if notes else {}),
                })
                for order in target_stop.get("orders") or []:
                    if str(order.get("collectionId") or "") == collectionId:
                        order["status"] = "collected"
                        order["actualQuantity"] = actualQuantity
                        order["collectedAt"] = now
                await sync_order_status(job, "collected", actualQuantity)
                refreshed_jobs = await get_authorized_farm_jobs()
                farm_states = [str(value.get("status") or "") for value in refreshed_jobs]
                target_stop["status"] = (
                    "collected" if all(value in ("collected", "departed_farm") for value in farm_states)
                    else "arrived_at_farm"
                )

        else:  # Depart the physical farm only after every order is collected.
            not_collected = [
                job for job in farm_jobs
                if str(job.get("status") or "") not in ("collected", "departed_farm")
            ]
            if not_collected:
                raise HTTPException(
                    status_code=400,
                    detail=f"Confirm actual quantities for all {len(not_collected)} remaining order(s) at this farm before departing.",
                )
            for farm_job in farm_jobs:
                if str(farm_job.get("status") or "") != "departed_farm":
                    await warehouse_collection_repository.update_job(str(farm_job["_id"]), {
                        "status": "departed_farm",
                        "departedFarmAt": now,
                    })
                    await sync_order_status(farm_job, "departed_farm")
            for order in target_stop.get("orders") or []:
                order["status"] = "departed_farm"
                order["departedFarmAt"] = now
            target_stop["status"] = "departed_farm"

        all_departed = bool(stops) and all(
            str(stop.get("status") or "") == "departed_farm" for stop in stops
        )
        route_update = {
            "stops": stops,
            "status": "departed_farm" if all_departed else "started",
        }
        if all_departed:
            route_update["allStopsDepartedAt"] = now
        await warehouse_pickup_route_repository.update_route(route_id, route_update)
        updated = await warehouse_pickup_route_repository.get_by_id(route_id)
        message = (
            "All farms departed. Complete the pickup route."
            if all_departed
            else f"Farm stop {route_status.replace('_', ' ')}"
        )
        return {"success": True, "data": await enrich_pickup_route_display(updated), "message": message}

    # Completion is enabled only after every farm has been marked departed.
    if route_status == "completed":
        if str(route.get("status") or "") != "departed_farm" or not stops or any(
            str(stop.get("status") or "") != "departed_farm" for stop in stops
        ):
            raise HTTPException(status_code=400, detail="Complete collection at every farm before completing the route")
        await warehouse_pickup_route_repository.update_route(route_id, {
            "status": "completed",
            "completedAt": now,
        })

        # Materialize one Incoming Stock record per collected order as soon as
        # the delivery partner finishes the pickup route. Warehouse staff own
        # the physical receipt, quality check and storage confirmation; this
        # action only makes the expected shipments visible in the warehouse UI.
        incoming_rows = await WarehouseService.create_pickup_route_incoming(route_id)
        for incoming in incoming_rows:
            collection_id = str(incoming.get("collectionId") or "")
            if not ObjectId.is_valid(collection_id):
                continue
            job = await warehouse_collection_repository.get_by_id(collection_id)
            if job and incoming.get("_id"):
                await warehouse_collection_repository.update_job(collection_id, {
                    "incomingStockId": incoming["_id"],
                })

        warehouse = await warehouse_repository.get_by_id(str(route.get("warehouseId")))
        if warehouse:
            manager_id = str(warehouse.get("managerId") or warehouse.get("userId") or "")
            if manager_id:
                try:
                    await NotificationService.send_custom_notification(
                        manager_id,
                        f"Pickup route {route.get('routeNumber', route_id)} is complete. {len(incoming_rows)} expected shipment(s) are available in B2B Pickup & Fulfillment for warehouse receiving.",
                        title="Incoming B2B Pickup Shipments",
                        data={"type": "warehouse_pickup_pending_receipt", "routeId": route_id, "incomingCount": len(incoming_rows)},
                    )
                except Exception:
                    logger.exception("Unable to notify warehouse manager about expected pickup shipments")

        updated = await warehouse_pickup_route_repository.get_by_id(route_id)
        return {
            "success": True,
            "data": await enrich_pickup_route_display(updated),
            "message": f"Pickup route completed; {len(incoming_rows)} shipment(s) sent to warehouse receiving",
        }

    # The partner confirms physical return; this creates incoming-stock records.
    if route_status == "returned_to_warehouse":
        if str(route.get("status") or "") != "completed":
            raise HTTPException(status_code=400, detail="Complete all farm pickups before returning the route to the warehouse")
        await warehouse_pickup_route_repository.update_route(route_id, {
            "status": "returned_to_warehouse",
            "returnedAt": now,
        })
        incoming_rows = await WarehouseService.create_pickup_route_incoming(route_id)
        arrived_at = datetime.utcnow()
        await WarehouseService.sync_pickup_route_arrival(
            route, incoming_rows, arrived_at
        )

        # A returned pickup route has been physically handed over to the source
        # warehouse. Release its accepted delivery-job capacity so the partner
        # can accept another route using the same vehicle. Keep capacity
        # committed while the route is still being collected or in transit.
        try:
            await MongoDB.db.delivery_jobs.update_many(
                {
                    "routeId": {"$in": [route_id, ObjectId(route_id) if ObjectId.is_valid(route_id) else route_id]},
                    "status": "accepted",
                    "deletedAt": None,
                },
                {"$set": {
                    "status": "delivered",
                    "completedAt": arrived_at,
                    "updatedAt": arrived_at,
                    "completionReason": "pickup_route_handed_over_to_warehouse",
                }},
            )
        except Exception:
            logger.exception("Unable to release vehicle capacity after pickup route handover")
        for incoming in incoming_rows:
            collection_id = str(incoming.get("collectionId") or "")
            if not ObjectId.is_valid(collection_id):
                continue
            job = await warehouse_collection_repository.get_by_id(collection_id)
            if not job:
                continue
            update_job = {"status": "arrived_warehouse", "arrivedWarehouseAt": arrived_at}
            if incoming.get("_id"):
                update_job["incomingStockId"] = incoming["_id"]
            await warehouse_collection_repository.update_job(collection_id, update_job)
            await sync_order_status(job, "arrived_warehouse")

        warehouse = await warehouse_repository.get_by_id(str(route.get("warehouseId")))
        if warehouse:
            manager_id = str(warehouse.get("managerId") or warehouse.get("userId") or "")
            if manager_id:
                try:
                    await NotificationService.send_custom_notification(
                        manager_id,
                        f"Pickup route {route.get('routeNumber', route_id)} has arrived at the warehouse. {len(incoming_rows)} incoming stock record(s) are ready for Receive -> Quality Check -> Store.",
                        title="Pickup Route Arrived at Warehouse",
                        data={"type": "warehouse_pickup_arrived", "routeId": route_id, "incomingCount": len(incoming_rows)},
                    )
                except Exception:
                    logger.exception("Unable to notify warehouse manager that pickup returned")
        updated = await warehouse_pickup_route_repository.get_by_id(route_id)
        return {"success": True, "data": await enrich_pickup_route_display(updated), "message": "Pickup returned to warehouse"}

    raise HTTPException(status_code=400, detail=f"Unsupported route action: {route_status}")


@router.get("/me/route")
async def get_my_route_compat(
    date: Optional[str] = None,
    current_user: dict = Depends(get_current_user)
):
    try:
        return await get_my_route(date=date, current_user=current_user)
    except Exception as e:
        return {"success": True, "data": None, "message": "No route data available"}

@router.get("/partners/available")
async def get_available_partners(current_user: dict = Depends(get_current_user)):
    partners = await delivery_repository.get_available_partners(limit=50)
    result = []
    for p in partners:
        user = await UserService.get_user_by_id(str(p.get("userId")))
        result.append({
            "id": str(p["_id"]),
            "name": f"{user.get('firstName', '')} {user.get('lastName', '')}".strip() if user else "Unknown",
            "phone": user.get("phone", "") if user else "",
            "vehicleType": p.get("vehicleType", ""),
            "vehicleNumber": p.get("vehicleNumber", ""),
            "rating": p.get("rating", 0),
            "totalDeliveries": p.get("totalDeliveries", 0),
            "isAvailable": p.get("isAvailable", True)
        })
    return {"success": True, "data": result}

@router.get("/admin/partners")
async def get_all_partners(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    status: Optional[str] = None,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can access this endpoint"
        )
    
    filter = {"deletedAt": None}
    if status:
        filter["status"] = status
    
    skip = (page - 1) * limit
    partners = await delivery_repository.find_many(
        filter,
        skip=skip,
        limit=limit,
        sort=[("createdAt", -1)]
    )
    
    total = await delivery_repository.count(filter)
    
    for partner in partners:
        partner["id"] = str(partner["_id"])
        user = await UserService.get_user_by_id(str(partner["userId"]))
        if user:
            partner["user"] = {
                "name": f"{user.get('firstName', '')} {user.get('lastName', '')}",
                "email": user.get("email"),
                "phone": user.get("phone")
            }
    
    return {
        "success": True,
        "data": {
            "partners": partners,
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "totalPages": (total + limit - 1) // limit
            }
        }
    }

@router.post("/admin/assign/{order_id}")
async def admin_assign_delivery(
    order_id: str,
    partner_id: Optional[str] = Body(None, embed=True),
    auto_assign: bool = Body(True, embed=True),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can assign deliveries"
        )
    
    assignment = await DeliveryService.assign_delivery(
        order_id,
        partner_id,
        auto_assign
    )
    
    if not assignment:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to assign delivery. Check order status or partner availability."
        )
    
    return {
        "success": True,
        "data": assignment,
        "message": "Delivery assigned successfully"
    }

@router.get("/admin/stats")
async def get_delivery_stats(
    period: str = Query("week", description="day, week, month"),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can access this endpoint"
        )
    
    now = datetime.utcnow()
    if period == "day":
        start_date = datetime(now.year, now.month, now.day)
    elif period == "week":
        start_date = now - timedelta(days=7)
    elif period == "month":
        start_date = now - timedelta(days=30)
    else:
        start_date = now - timedelta(days=7)
    
    assignments = await delivery_assignment_repository.find_many({
        "assignedAt": {"$gte": start_date, "$lte": now},
        "deletedAt": None
    })
    
    total = len(assignments)
    completed = len([a for a in assignments if a.get("status") == DeliveryStatus.DELIVERED])
    failed = len([a for a in assignments if a.get("status") == DeliveryStatus.FAILED])
    cancelled = len([a for a in assignments if a.get("status") == DeliveryStatus.CANCELLED])
    in_progress = len([a for a in assignments if a.get("status") in [
        DeliveryStatus.ASSIGNED,
        DeliveryStatus.ACCEPTED,
        DeliveryStatus.PICKED_UP,
        DeliveryStatus.IN_TRANSIT
    ]])
    
    partners = await delivery_repository.find_many({"deletedAt": None})
    available_partners = len([p for p in partners if p.get("isAvailable")])
    
    # ----- Active delivery routes -----
    active_statuses = [
        DeliveryStatus.ASSIGNED,
        DeliveryStatus.ACCEPTED,
        DeliveryStatus.PICKED_UP,
        DeliveryStatus.IN_TRANSIT
    ]
    active_assignments = await delivery_assignment_repository.find_many({
        "status": {"$in": [s.value for s in active_statuses]},
        "deletedAt": None
    })

    routes = []
    if active_assignments:
        by_partner = {}
        for assignment in active_assignments:
            pid = str(assignment.get("deliveryPartnerId"))
            by_partner.setdefault(pid, []).append(assignment)

        order_map = {}
        customer_ids = []
        order_ids = [a.get("orderId") for a in active_assignments if a.get("orderId")]
        if order_ids:
            orders_coll = MongoDB.get_collection("orders")
            orders = await orders_coll.find({"_id": {"$in": order_ids}}).to_list(length=len(order_ids))
            for order in orders:
                order_map[str(order["_id"])] = order
                if order.get("customerId"):
                    customer_ids.append(order["customerId"])

        partner_ids = []
        for pid in by_partner.keys():
            try:
                partner_ids.append(ObjectId(pid))
            except Exception:
                continue
        users_coll = MongoDB.get_collection("users")
        profiles = await delivery_repository.find_many({"_id": {"$in": partner_ids}}) if partner_ids else []
        user_lookup_ids = [p.get("userId") for p in profiles if p.get("userId")]
        user_lookup_ids.extend(customer_ids)
        user_lookup_ids.extend(partner_ids)
        name_by_id = {}
        if user_lookup_ids:
            users = await users_coll.find(
                {"_id": {"$in": user_lookup_ids}}
            ).to_list(length=len(user_lookup_ids))
            for user in users:
                full_name = f"{user.get('firstName', '')} {user.get('lastName', '')}".strip()
                name_by_id[str(user["_id"])] = full_name

        profile_user_by_id = {
            str(p["_id"]): str(p["userId"])
            for p in profiles
            if p.get("userId")
        }

        status_rank = {
            DeliveryStatus.IN_TRANSIT: 4,
            DeliveryStatus.PICKED_UP: 3,
            DeliveryStatus.ACCEPTED: 2,
            DeliveryStatus.ASSIGNED: 1
        }

        for pid, assignments in by_partner.items():
            assignments.sort(key=lambda a: a.get("assignedAt") or datetime.min)
            first = assignments[0]
            current_status = max(
                assignments,
                key=lambda a: status_rank.get(a.get("status"), 0)
            ).get("status", DeliveryStatus.ASSIGNED)

            user_id = profile_user_by_id.get(pid)
            partner_name = name_by_id.get(user_id) or name_by_id.get(pid) or "Delivery partner"

            first_order = order_map.get(str(first.get("orderId"))) if first.get("orderId") else None
            customer_name = ""
            if first_order and first_order.get("customerId"):
                customer_name = name_by_id.get(str(first_order["customerId"])) or ""
            area = (first_order or {}).get("deliveryAddress", {}).get("city") or ""

            routes.append({
                "farmer": customer_name or "Customer delivery",
                "partner": partner_name,
                "area": area,
                "orders": len(assignments),
                "status": current_status,
                "startTime": (first.get("assignedAt") or now).strftime("%H:%M")
            })

        routes.sort(key=lambda r: r["orders"], reverse=True)
    
    return {
        "success": True,
        "data": {
            "period": period,
            "summary": {
                "totalAssignments": total,
                "completed": completed,
                "failed": failed,
                "cancelled": cancelled,
                "inProgress": in_progress,
                "completionRate": round((completed / total * 100) if total > 0 else 0, 1)
            },
            "partners": {
                "total": len(partners),
                "available": available_partners,
                "busy": len(partners) - available_partners
            },
            "routes": routes,
            "trend": []
        }
    }


# ---------- Delivery job marketplace (partner side) ----------

def _haversine_km(lat1, lng1, lat2, lng2) -> Optional[float]:
    if lat1 is None or lng1 is None or lat2 is None or lng2 is None:
        return None
    import math
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlng / 2) ** 2
    )
    return 2 * R * math.asin(math.sqrt(a))


def _partner_current_point(profile: dict) -> Optional[dict]:
    loc = profile.get("currentLocation") or profile.get("location")
    coords = (loc or {}).get("coordinates")
    if coords and len(coords) >= 2:
        return {"lat": float(coords[1]), "lng": float(coords[0])}
    return None


@router.get("/me/assigned-orders")
async def get_my_assigned_delivery_orders(
    status: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
):
    """Return only jobs explicitly assigned to or accepted by this partner.

    Unclaimed marketplace offers are intentionally excluded. They are served
    by /me/jobs and /nearby-orders instead.
    """
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access assigned orders")

    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])
    user_id = str(current_user["_id"])
    partner_values = [partner_id, user_id]
    for value in (partner_id, user_id):
        if ObjectId.is_valid(value):
            partner_values.append(ObjectId(value))
    partner_values = list({str(value): value for value in partner_values}.values())
    statuses = [value.strip().lower() for value in (status or "all").split(",") if value.strip()]

    results = []
    seen_orders = set()

    # First collect the canonical assignment records. This supplies the
    # assignment ID required for pickup, proof-of-delivery and COD workflows.
    assignments = []
    seen_assignment_ids = set()
    for key in (partner_id, user_id):
        for assignment in await delivery_assignment_repository.get_by_delivery_partner(key, limit=limit):
            assignment_id = str(assignment.get("_id") or "")
            if assignment_id and assignment_id not in seen_assignment_ids:
                seen_assignment_ids.add(assignment_id)
                assignments.append(assignment)

    for assignment in assignments:
        order_id = str(assignment.get("orderId") or "")
        if not order_id or order_id in seen_orders:
            continue
        row = await _enrich_assignment(assignment)
        row["assignmentId"] = str(assignment.get("_id") or "")
        row["orderId"] = order_id
        linked_order = await order_repository.get_by_id(order_id)
        linked_job_id = (
            (linked_order or {}).get("deliveryPartnerJobId")
            or assignment.get("deliveryPartnerJobId")
            or ""
        )
        if not linked_job_id:
            linked_job = await delivery_job_repository.get_by_order_id(order_id)
            if linked_job:
                linked_job_partner = str(linked_job.get("assignedPartnerId") or linked_job.get("acceptedBy") or "")
                if linked_job_partner in {partner_id, user_id}:
                    linked_job_id = str(linked_job.get("_id") or "")
        row["jobId"] = str(linked_job_id or "")
        row["isMarketplaceJob"] = False
        row_status = str(row.get("status") or "").lower()
        if statuses and statuses != ["all"] and row_status not in statuses:
            continue
        seen_orders.add(order_id)
        results.append(row)

    # Some older orders have a partner field but no assignment document.
    for key in (partner_id, user_id):
        for order in await order_repository.get_by_delivery_partner(key, limit=limit):
            order_id = str(order.get("_id") or order.get("id") or "")
            if not order_id or order_id in seen_orders:
                continue
            order["id"] = order_id
            order["orderId"] = order_id
            order["status"] = order.get("orderStatus") or order.get("status") or "assigned"
            row = await _enrich_assignment(order)
            row["assignmentId"] = None
            row["orderId"] = order_id
            row["isMarketplaceJob"] = False
            row_status = str(row.get("status") or "").lower()
            if statuses and statuses != ["all"] and row_status not in statuses:
                continue
            seen_orders.add(order_id)
            results.append(row)

    allowed_types = {
        "customer_delivery", "last_mile_delivery", "business_delivery", "b2b_delivery",
        "event_consolidated_delivery", "event_hub_transfer", "event_source_transfer",
        "farmer_fulfillment_consolidated_delivery", "farmer_fulfillment_nearby_delivery",
        "farmer_fulfillment_direct_warehouse_delivery",
    }
    job_statuses = [JOB_OPEN, JOB_ACCEPTED, "picked_up", "in_transit", "delivered", "completed"]
    jobs = await delivery_job_repository.collection.find({
        "$or": [
            {"assignedPartnerId": {"$in": partner_values}},
            {"acceptedBy": {"$in": partner_values}},
        ],
        "jobType": {"$in": sorted(allowed_types)},
        "status": {"$in": job_statuses},
        "deletedAt": None,
    }).sort("updatedAt", -1).to_list(length=limit * 3)

    for job in jobs:
        job_type = str(job.get("jobType") or "").lower()
        if job_type not in allowed_types:
            continue
        assigned_to = str(job.get("assignedPartnerId") or "")
        accepted_by = str(job.get("acceptedBy") or "")
        # Require direct ownership or acceptance by this partner. Being only
        # eligible for an open marketplace offer does not count as assignment.
        if assigned_to != partner_id and accepted_by != partner_id and assigned_to != user_id and accepted_by != user_id:
            continue
        order_id = str(job.get("orderId") or "")
        if not order_id or order_id in seen_orders:
            continue

        serialized = serialize_job_for_partner(job, reveal=True)
        raw_status = str(job.get("status") or "").lower()
        display_status = (
            "assigned" if raw_status == JOB_OPEN else
            "accepted" if raw_status == JOB_ACCEPTED else
            "delivered" if raw_status in {"delivered", "completed"} else
            "in_transit" if raw_status in {"in_transit", "picked_up"} else raw_status
        )
        if statuses and statuses != ["all"] and display_status not in statuses:
            continue
        results.append({
            "id": serialized.get("id") or str(job.get("_id")),
            "jobId": str(job.get("_id")),
            "orderId": order_id,
            "orderNumber": serialized.get("orderNumber") or "",
            "jobType": serialized.get("jobType") or job_type,
            "status": display_status,
            "priority": serialized.get("priority") or 1,
            "priorityLabel": serialized.get("priorityLabel"),
            "customerName": serialized.get("customerName") or "Customer",
            "customerPhone": serialized.get("customerPhone"),
            "address": serialized.get("deliveryAddress") or serialized.get("deliveryArea") or "",
            "deliveryAddress": serialized.get("deliveryAddress") or serialized.get("deliveryArea") or "",
            "pickup": serialized.get("pickup"),
            "pickupName": serialized.get("pickupName"),
            "pickupAddress": serialized.get("pickupAddress"),
            "items": serialized.get("items") or [],
            "totalAmount": serialized.get("earnings") or 0,
            "weightKg": serialized.get("weightKg"),
            "distance": serialized.get("distanceFromPartner") or serialized.get("distanceKm"),
            "assignedAt": (job.get("updatedAt") or job.get("openedAt") or job.get("createdAt")).isoformat()
                if hasattr(job.get("updatedAt") or job.get("openedAt") or job.get("createdAt"), "isoformat")
                else job.get("updatedAt") or job.get("openedAt") or job.get("createdAt"),
            "accepted": accepted_by in {partner_id, user_id},
            "isMarketplaceJob": raw_status == JOB_OPEN and assigned_to in {partner_id, user_id},
        })
        seen_orders.add(order_id)

    results.sort(key=lambda row: (
        0 if str(row.get("status") or "").lower() in {"accepted", "picked_up", "in_transit"} else 1,
        row.get("assignedAt") or "",
        row.get("orderNumber") or "",
    ))
    return {"success": True, "data": {"deliveries": results[:limit], "total": len(results[:limit])}}


@router.get("/me/deliveries")
async def get_my_delivery_page(
    status: Optional[str] = Query(None),
    date: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
):
    """Compatibility feed for the Delivery Partner > Deliveries page.

    Published Local Hub customer-delivery jobs are open marketplace jobs, not
    delivery_assignment rows yet. Read them from delivery_jobs so they appear
    immediately after the hub publishes them. Customer contact/address details
    remain hidden until a partner accepts the job.
    """
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access this endpoint")

    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])
    now = datetime.utcnow()
    allowed_types = {
        "customer_delivery",
        "last_mile_delivery",
        "business_delivery",
        "b2b_delivery",
        "event_consolidated_delivery",
        "event_hub_transfer",
        "event_source_transfer",
        "farmer_fulfillment_consolidated_delivery",
        "farmer_fulfillment_nearby_delivery",
        "farmer_fulfillment_direct_warehouse_delivery",
    }

    point = _partner_current_point(profile)
    # Local Hub publication creates a customer_delivery job in delivery_jobs.
    # The Deliveries page must still list that job when the partner has not yet
    # shared GPS: requiring a 2dsphere near-query here silently hides every
    # published job for partners without currentLocation. Keep customer data
    # private until acceptance; if GPS exists, use it only to rank/filter by
    # the same 200 km service radius.
    open_jobs = await delivery_job_repository.find_many(
        {
            "status": JOB_OPEN,
            "expiresAt": {"$gt": now},
            "deletedAt": None,
            "jobType": {"$in": sorted(allowed_types)},
        },
        sort=[("openedAt", -1)],
        limit=limit,
    )
    accepted_jobs = await delivery_job_repository.get_jobs_for_partner(partner_id)

    rows = []
    for job in (open_jobs or []) + (accepted_jobs or []):
        job_type = str(job.get("jobType") or "customer_delivery").lower()
        if job_type not in allowed_types:
            continue

        accepted_by = str(job.get("acceptedBy") or "")
        assigned_partner = str(job.get("assignedPartnerId") or "")
        eligible_ids = {str(value) for value in (job.get("eligiblePartnerIds") or [])}
        is_accepted_by_me = accepted_by == partner_id
        if job.get("status") == JOB_OPEN:
            if assigned_partner and assigned_partner != partner_id:
                continue
            if eligible_ids and partner_id not in eligible_ids:
                continue
        elif not is_accepted_by_me:
            continue

        distance_from_partner = None
        pickup_coords = (job.get("pickupLocation") or {}).get("coordinates") or []
        if point and len(pickup_coords) >= 2:
            distance_from_partner = _haversine_km(
                point["lat"], point["lng"], float(pickup_coords[1]), float(pickup_coords[0])
            )
            if distance_from_partner > 200:
                continue
        elif point and not pickup_coords:
            # A malformed published job should not be shown as a nearby offer.
            continue

        serialized = serialize_job_for_partner(
            job,
            distance_from_partner=distance_from_partner,
            reveal=is_accepted_by_me,
        )
        raw_status = str(job.get("status") or "").lower()
        display_status = (
            "assigned" if raw_status == JOB_OPEN else
            "accepted" if raw_status == JOB_ACCEPTED else
            "delivered" if raw_status in {"delivered", "completed"} else
            "in_transit" if raw_status in {"in_transit", "picked_up"} else raw_status
        )
        if status and status.lower() != "all" and display_status != status.lower():
            continue

        opened_at = job.get("openedAt") or job.get("createdAt")
        if date and date.lower() not in {"all", "all_time"} and opened_at:
            try:
                job_date = opened_at.date() if hasattr(opened_at, "date") else datetime.fromisoformat(str(opened_at).replace("Z", "+00:00")).date()
                today = now.date()
                if date.lower() == "today" and job_date != today:
                    continue
                if date.lower() == "week" and (today - job_date).days > 7:
                    continue
                if date.lower() == "month" and (today - job_date).days > 31:
                    continue
            except (TypeError, ValueError):
                pass

        rows.append({
            "id": serialized["id"],
            "jobId": serialized["id"],
            "orderId": serialized.get("orderId"),
            "orderNumber": serialized.get("orderNumber") or "",
            "jobType": serialized.get("jobType"),
            "status": display_status,
            "priority": "high" if int(serialized.get("priority") or 1) >= 2 else "normal",
            "customerName": serialized.get("customerName") or "Available customer",
            "customerPhone": serialized.get("customerPhone"),
            "distance": serialized.get("distanceFromPartner") or serialized.get("distanceKm"),
            "eta": None,
            "address": serialized.get("deliveryAddress") or serialized.get("deliveryArea") or "Address available after acceptance",
            "items": serialized.get("items") or [],
            "totalAmount": serialized.get("earnings") or 0,
            "pickupName": serialized.get("pickupName"),
            "pickupAddress": serialized.get("pickupAddress"),
            "deliveryAddress": serialized.get("deliveryAddress"),
            "deliveryArea": serialized.get("deliveryArea"),
            "weightKg": serialized.get("weightKg"),
            "expiresAt": serialized.get("expiresAt"),
            "accepted": is_accepted_by_me,
        })

    rows.sort(key=lambda item: (
        0 if item.get("status") == "accepted" else 1,
        item.get("distance") if item.get("distance") is not None else 1e9,
        item.get("orderNumber") or "",
    ))
    return {"success": True, "data": {"deliveries": rows, "total": len(rows)}}


@router.get("/me/jobs")
async def get_my_delivery_jobs(
    lat: Optional[float] = Query(None, ge=-90, le=90),
    lng: Optional[float] = Query(None, ge=-180, le=180),
    radius: int = Query(60, ge=5, le=200),
    current_user: dict = Depends(get_current_user),
):
    """Open marketplace jobs near the partner plus their accepted jobs.

    ``lat``/``lng`` are the driver's current position; when omitted the
    delivery profile's ``currentLocation`` is used. Open jobs are privacy-safe
    (customer address/phone hidden) until accepted.
    """
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access this endpoint")

    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])

    point = None
    if lat is not None and lng is not None:
        point = {"lat": float(lat), "lng": float(lng)}
    if point is None:
        point = _partner_current_point(profile)
    if point is None:
        raise HTTPException(
            status_code=400,
            detail="Current location is not set. Share your location to see nearby delivery jobs.",
        )

    open_jobs = await delivery_job_repository.find_open_jobs_near(
        point["lng"], point["lat"], radius, limit=100
    )
    open_list = []
    for job in open_jobs or []:
        if job.get("jobType", "customer_delivery") not in ("customer_delivery", "event_consolidated_delivery", "event_hub_transfer", "event_source_transfer", "farmer_fulfillment_consolidated_delivery", "farmer_fulfillment_nearby_delivery", "farmer_fulfillment_direct_warehouse_delivery"):
            continue
        # Nearby Farmer Fulfillment is assigned to a specific partner; do not
        # leak that job to every driver in the open marketplace.
        eligible_ids = {str(value) for value in (job.get("eligiblePartnerIds") or [])}
        assigned_partner = str(job.get("assignedPartnerId") or "")
        if eligible_ids and partner_id not in eligible_ids:
            continue
        if assigned_partner and assigned_partner != partner_id:
            continue
        coords = (job.get("pickupLocation") or {}).get("coordinates")
        dist = None
        if coords and len(coords) >= 2:
            dist = _haversine_km(point["lat"], point["lng"], coords[1], coords[0])
        open_list.append(serialize_job_for_partner(job, distance_from_partner=dist, reveal=False))

    accepted_jobs = await delivery_job_repository.get_jobs_for_partner(partner_id)
    accepted_list = []
    for job in accepted_jobs or []:
        if job.get("jobType", "customer_delivery") not in ("customer_delivery", "event_consolidated_delivery", "event_hub_transfer", "event_source_transfer", "farmer_fulfillment_consolidated_delivery", "farmer_fulfillment_nearby_delivery", "farmer_fulfillment_direct_warehouse_delivery"):
            continue
        accepted_list.append(serialize_job_for_partner(job, reveal=True))
    accepted_list.sort(key=lambda j: (-int(j.get("priority", 1) or 1), j.get("deliveryDeadline") or "9999-12-31"))

    open_list.sort(key=lambda j: (-int(j.get("priority", 1) or 1), j.get("deliveryDeadline") or "9999-12-31", j.get("distanceFromPartner") if j.get("distanceFromPartner") is not None else 1e9))

    return {
        "success": True,
        "data": {
            "openJobs": open_list,
            "acceptedJobs": accepted_list,
            "radius": radius,
        },
    }



@router.get("/me/pickup-jobs")
async def get_my_warehouse_pickup_jobs(
    lat: Optional[float] = Query(None, ge=-90, le=90),
    lng: Optional[float] = Query(None, ge=-180, le=180),
    radius: int = Query(100, ge=5, le=200),
    current_user: dict = Depends(get_current_user),
):
    """Dedicated warehouse-pickup marketplace for delivery partners."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can access warehouse pickup jobs")
    profile = await _get_or_create_partner(str(current_user["_id"]))
    point = {"lat": lat, "lng": lng} if lat is not None and lng is not None else _partner_current_point(profile)
    if not point:
        raise HTTPException(status_code=400, detail="Current location is not set. Share your location to see pickup jobs.")
    jobs = await delivery_job_repository.find_open_jobs_near(point["lng"], point["lat"], radius, limit=100)
    open_jobs = []
    for job in jobs or []:
        if job.get("jobType") != "warehouse_pickup":
            continue
        if job.get("eligiblePartnerIds") and str(profile["_id"]) not in {str(x) for x in job["eligiblePartnerIds"]}:
            continue
        coords = (job.get("pickupLocation") or {}).get("coordinates") or []
        dist = _haversine_km(point["lat"], point["lng"], coords[1], coords[0]) if len(coords) >= 2 else None
        open_jobs.append(serialize_job_for_partner(job, distance_from_partner=dist, reveal=False))
    # Enrich pickup marketplace cards from their authoritative route stops so
    # partner views use current farmer/product/order/address names rather than
    # the stale or ID-based snapshot on the delivery job.
    async def add_route_display(job_data: dict) -> dict:
        route_id = str(job_data.get("routeId") or "")
        route = await warehouse_pickup_route_repository.get_by_id(route_id) if ObjectId.is_valid(route_id) else None
        if route:
            display_route = await enrich_pickup_route_display(route)
            job_data["farmStops"] = display_route.get("stops") or []
            job_data["routeNumber"] = display_route.get("routeNumber") or job_data.get("routeNumber") or "Pickup Route"
            job_data["warehouseName"] = display_route.get("warehouseName") or job_data.get("warehouseName") or "Assigned warehouse"
            job_data["totalStops"] = display_route.get("totalStops") or len(job_data["farmStops"])
            job_data["totalQuantity"] = display_route.get("totalQuantity") or job_data.get("totalQuantity") or 0
        pickup_name = str(job_data.get("pickupName") or "").strip()
        job_data["pickupName"] = pickup_name if pickup_name and not ObjectId.is_valid(pickup_name) else "Farm pickup route"
        return job_data

    open_jobs = [await add_route_display(job) for job in open_jobs]
    accepted = []
    for job in await delivery_job_repository.get_jobs_for_partner(str(profile["_id"])):
        if job.get("jobType") != "warehouse_pickup":
            continue
        accepted.append(
            await add_route_display(serialize_job_for_partner(job, reveal=True))
        )
    return {"success": True, "data": {"openJobs": open_jobs, "acceptedJobs": accepted, "radius": radius}}


@router.post("/jobs/{job_id}/accept")
async def accept_delivery_job(
    job_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Atomically accept an open delivery job (first come, first served)."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can accept jobs")

    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])

    job = await delivery_job_repository.get_by_id(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Delivery job not found")
    if job.get("status") != JOB_OPEN:
        raise HTTPException(status_code=400, detail="This delivery job is no longer available")
    if (job.get("expiresAt") or datetime.utcnow()) <= datetime.utcnow():
        await delivery_job_repository.mark_no_partner_found(job_id)
        raise HTTPException(status_code=400, detail="This delivery job has expired")

    # Verify the partner is still eligible (available, verified, capacity).
    count, committed = await partner_commitment(partner_id)
    is_available = bool(profile.get("isAvailable")) and profile.get("status") in ("available", None)
    if not (is_available and bool(profile.get("isVerified"))):
        raise HTTPException(
            status_code=400,
            detail="Your profile must be available and verified to accept delivery jobs.",
        )
    if not passes_capacity(profile, committed, float(job.get("weightKg") or 0)):
        raise HTTPException(
            status_code=400,
            detail="Your vehicle capacity cannot fit this job. Complete or drop other deliveries first.",
        )
    if not passes_vehicle_type(profile, float(job.get("weightKg") or 0)):
        raise HTTPException(
            status_code=400,
            detail="Your vehicle type cannot safely carry this delivery job.",
        )
    eligible_ids = {str(x) for x in (job.get("eligiblePartnerIds") or [])}
    if eligible_ids and partner_id not in eligible_ids:
        raise HTTPException(status_code=403, detail="This delivery job is not assigned or eligible for your partner profile.")
    assigned_partner_id = str(job.get("assignedPartnerId") or "")
    if assigned_partner_id and assigned_partner_id != partner_id:
        raise HTTPException(status_code=403, detail="This delivery job is assigned to another partner.")
    if not passes_vehicle_type(profile, float(job.get("weightKg") or 0)):
        raise HTTPException(status_code=400, detail="Your vehicle type cannot safely carry this warehouse pickup route.")

    if not await delivery_job_repository.claim_job(job_id, partner_id):
        raise HTTPException(status_code=409, detail="Another partner claimed this job first")

    # Warehouse pickup marketplace jobs represent an entire multi-farm route.
    # They do not use the customer-delivery order acceptance pipeline.
    if job.get("jobType") == "warehouse_pickup":
        route_id = str(job.get("routeId") or "")
        route = await warehouse_pickup_route_repository.get_by_id(route_id)
        if not route:
            await delivery_job_repository.release_job(job_id)
            raise HTTPException(status_code=404, detail="Pickup route no longer exists")
        if route.get("status") != "offered" or route.get("deliveryPartnerId"):
            await delivery_job_repository.release_job(job_id)
            raise HTTPException(status_code=409, detail="This pickup route is no longer available")

        partner_user = await UserService.get_user_by_id(str(profile.get("userId") or str(current_user["_id"])))
        partner_name = (
            f"{partner_user.get('firstName', '')} {partner_user.get('lastName', '')}".strip()
            if partner_user else ""
        ) or profile.get("name") or "Delivery Partner"

        claimed_route = await warehouse_pickup_route_repository.claim_route(
            route_id,
            partner_id,
            partner_name=partner_name,
            vehicle_type=profile.get("vehicleType"),
            vehicle_number=profile.get("vehicleNumber"),
        )
        if not claimed_route:
            # The route claim is the authoritative atomic winner. Do not reopen
            # the marketplace job after another partner has already claimed it.
            await delivery_job_repository.mark_no_partner_found(job_id)
            raise HTTPException(status_code=409, detail="Another partner claimed this pickup route first")

        for stop in claimed_route.get("stops") or []:
            collection_ids = stop.get("collectionIds") or [
                order.get("collectionId") for order in (stop.get("orders") or [])
            ] or [stop.get("collectionId")]
            for collection_id in collection_ids:
                collection_id = str(collection_id or "")
                if not ObjectId.is_valid(collection_id):
                    continue
                await warehouse_collection_repository.update_job(collection_id, {
                    "pickupRouteId": ObjectId(route_id),
                    "collectionTeamId": ObjectId(partner_id),
                    "status": "team_assigned",
                    "teamAssignedAt": datetime.utcnow(),
                })

        await delivery_repository.update_status(partner_id, DeliveryPartnerStatus.BUSY, is_available=False)
        return {
            "success": True,
            "data": {
                "job": serialize_job_for_partner(job, reveal=True),
                "route": await enrich_pickup_route_display(claimed_route),
            },
            "message": "Warehouse pickup route accepted successfully",
        }

    # Source warehouse -> consolidation transfers are individual sealed
    # event portions. The destination warehouse confirms each physical receipt.
    if job.get("jobType") == "event_source_transfer":
        from app.api.v1.bulk_orders import request_repo, event_fulfillment_repo
        request_id = str(job.get("eventRequestId") or "")
        fulfillment_id = str(job.get("eventFulfillmentId") or "")
        request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None}) if ObjectId.is_valid(request_id) else None
        fulfillment = await event_fulfillment_repo.find_one({"_id": ObjectId(fulfillment_id), "requestId": ObjectId(request_id), "deletedAt": None}) if ObjectId.is_valid(fulfillment_id) and ObjectId.is_valid(request_id) else None
        if not request or not fulfillment or str(fulfillment.get("consolidationTransferJobId") or "") != str(job_id):
            await delivery_job_repository.release_job(job_id)
            raise HTTPException(status_code=404, detail="Event portion transfer is no longer linked to its parent request")
        if str(fulfillment.get("status") or "") != "stored" or str(fulfillment.get("consolidationTransferStatus") or "") not in ("in_transit", "assigned"):
            await delivery_job_repository.release_job(job_id)
            raise HTTPException(status_code=409, detail="The source portion is not ready for consolidation transfer")
        await delivery_job_repository.collection.update_one(
            {"_id": ObjectId(job_id), "status": "accepted", "deletedAt": None},
            {"$set": {"eventProgressStatus": "accepted", "updatedAt": datetime.utcnow()}},
        )
        await event_fulfillment_repo.update({"_id": fulfillment["_id"]}, {
            "consolidationTransferStatus": "assigned",
            "consolidationTransferPartnerId": ObjectId(partner_id),
            "updatedAt": datetime.utcnow(),
        })
        await delivery_repository.update_status(partner_id, DeliveryPartnerStatus.BUSY, is_available=False)
        refreshed = await delivery_job_repository.get_by_id(job_id)
        return {"success": True, "data": serialize_job_for_partner(refreshed, reveal=True), "message": "Event portion transfer accepted"}

    # Event consolidation -> local-hub transfers are intermediate logistics
    # jobs, not customer deliveries. The consolidation warehouse confirms receipt.
    if job.get("jobType") == "event_hub_transfer":
        from app.api.v1.bulk_orders import request_repo
        request_id = str(job.get("eventRequestId") or job.get("orderId") or "")
        request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None}) if ObjectId.is_valid(request_id) else None
        if not request or str(request.get("eventHubTransferJobId") or "") != str(job_id):
            await delivery_job_repository.release_job(job_id)
            raise HTTPException(status_code=404, detail="Event hub transfer is no longer linked to the parent request")
        if str(request.get("eventLocalHubStatus") or "") != "in_transit":
            await delivery_job_repository.release_job(job_id)
            raise HTTPException(status_code=409, detail="The event order is not awaiting local-hub transfer")
        await delivery_job_repository.collection.update_one(
            {"_id": ObjectId(job_id), "status": "accepted", "deletedAt": None},
            {"$set": {"eventProgressStatus": "accepted", "updatedAt": datetime.utcnow()}},
        )
        await request_repo.update({"_id": request["_id"]}, {
            "eventHubTransferStatus": "assigned",
            "eventHubTransferPartnerId": ObjectId(partner_id),
            "eventHubTransferPartnerName": profile.get("name") or "Delivery Partner",
            "updatedAt": datetime.utcnow(),
        })
        await delivery_repository.update_status(partner_id, DeliveryPartnerStatus.BUSY, is_available=False)
        refreshed = await delivery_job_repository.get_by_id(job_id)
        return {"success": True, "data": serialize_job_for_partner(refreshed, reveal=True), "message": "Event consolidation-to-local-hub transfer accepted"}

    # Consolidated event/weekly bulk delivery starts at the warehouse and is
    # intentionally not represented by a normal customer order document.
    if job.get("jobType") == "event_consolidated_delivery":
        from app.api.v1.bulk_orders import request_repo
        request_id = str(job.get("eventRequestId") or job.get("orderId") or "")
        request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None}) if ObjectId.is_valid(request_id) else None
        if not request:
            await delivery_job_repository.release_job(job_id)
            raise HTTPException(status_code=404, detail="Event bulk request for this delivery job no longer exists")
        await request_repo.update({"_id": request["_id"]}, {
            "eventDeliveryStatus": "delivery_partner_assigned",
            "eventDeliveryPartnerId": ObjectId(partner_id),
            "eventDeliveryPartnerName": profile.get("name") or "Delivery Partner",
            "updatedAt": datetime.utcnow(),
        })
        await delivery_repository.update_status(partner_id, DeliveryPartnerStatus.BUSY, is_available=False)
        refreshed = await delivery_job_repository.get_by_id(job_id)
        return {
            "success": True,
            "data": serialize_job_for_partner(refreshed, reveal=True),
            "message": "Consolidated event delivery accepted from warehouse",
        }

    # Final Farmer Fulfillment jobs are opened only after local-hub receipt.
    # They must remain a single customer order and a single delivery assignment.
    if job.get("jobType") == "farmer_fulfillment_consolidated_delivery":
        if not bool(job.get("singleFinalDelivery")):
            await delivery_job_repository.release_job(job_id)
            raise HTTPException(status_code=409, detail="Invalid consolidated delivery job")
    # Wire the order + assignment so the existing delivery flow takes over.
    order_id = str(job["orderId"])
    order = await order_repository.get_by_id(order_id)
    if not order:
        await delivery_job_repository.release_job(job_id)
        raise HTTPException(status_code=404, detail="Order for this job no longer exists")

    # A Local Hub may release a job only after physically receiving and
    # quality-verifying the linked shipment. This path must not be blocked by
    # legacy checkout/order statuses: the hub receipt is the authoritative gate.
    order_status = str(order.get("orderStatus") or "")
    assigned_facility_type = str(job.get("assignedByFacilityType") or "")
    if assigned_facility_type == "local_hub":
        hub_id = str(job.get("localHubId") or job.get("assignedByFacilityId") or "")
        if not ObjectId.is_valid(hub_id):
            await delivery_job_repository.release_job(job_id)
            raise HTTPException(status_code=409, detail="Local Hub delivery job has no valid facility owner")
        membership = await MongoDB.get_collection("facility_delivery_partners").find_one({
            "facilityId": ObjectId(hub_id),
            "facilityType": "local_hub",
            "deliveryPartnerId": ObjectId(partner_id),
            "status": "approved",
            "deletedAt": None,
        })
        if not membership:
            await delivery_job_repository.release_job(job_id)
            raise HTTPException(status_code=403, detail="You are no longer an approved delivery partner of this Local Hub")
        transfer = await MongoDB.get_collection("warehouse_order_transfers").find_one({
            "orderId": {"$in": [ObjectId(order_id), order_id]},
            "destinationWarehouseId": {"$in": [ObjectId(hub_id), hub_id]},
            "status": "received",
            "receiptStatus": "approved",
            "deletedAt": None,
        })
        if not transfer:
            await delivery_job_repository.release_job(job_id)
            raise HTTPException(status_code=409, detail="This Local Hub shipment has not passed physical quantity and quality verification")
    elif assigned_facility_type == "warehouse":
        warehouse_id = str(job.get("assignedByFacilityId") or job.get("sourceWarehouseId") or "")
        if (
            not ObjectId.is_valid(warehouse_id)
            or str(job.get("sourceWarehouseId") or warehouse_id) != warehouse_id
            or str(job.get("assignedPartnerId") or "") != partner_id
            or str(order.get("deliveryPartnerJobId") or "") != str(job_id)
        ):
            await delivery_job_repository.release_job(job_id)
            raise HTTPException(status_code=409, detail="Warehouse-directed assignment no longer matches this order and partner")
        warehouse = await MongoDB.get_collection("warehouses").find_one({
            "_id": ObjectId(warehouse_id),
            "deletedAt": None,
            "$or": [
                {"facilityType": {"$ne": "local_hub"}},
                {"facilityType": {"$exists": False}},
            ],
        })
        if not warehouse or warehouse.get("isActive") is False:
            await delivery_job_repository.release_job(job_id)
            raise HTTPException(status_code=404, detail="The assigning warehouse is no longer active")
        membership = await MongoDB.get_collection("facility_delivery_partners").find_one({
            "facilityId": ObjectId(warehouse_id),
            "facilityType": "warehouse",
            "deliveryPartnerId": ObjectId(partner_id),
            "status": "approved",
            "deletedAt": None,
        })
        if not membership:
            await delivery_job_repository.release_job(job_id)
            raise HTTPException(status_code=403, detail="You are no longer an approved final-delivery partner of this warehouse")
        if order_status.lower() in {"cancelled", "canceled", "delivered", "completed", "refunded"}:
            await delivery_job_repository.release_job(job_id)
            raise HTTPException(status_code=409, detail="This order is no longer eligible for final delivery")
    elif order_status not in ACCEPTABLE_ORDER_STATUSES:
        await delivery_job_repository.release_job(job_id)
        raise HTTPException(
            status_code=400,
            detail=(
                f"This order is not ready for pickup yet (status: '{order_status or 'unknown'}'). "
                "The farmer will process it and mark it ready for delivery first."
            ),
        )

    farmer_id = str(order.get("farmerId") or "")
    partner_name = profile.get("name") or ""
    try:
        partner_user = await UserService.get_user_by_id(str(profile.get("userId") or str(current_user["_id"])))
        if partner_user:
            partner_name = (
                f"{partner_user.get('firstName', '')} {partner_user.get('lastName', '')}".strip()
                or partner_user.get("name")
                or partner_name
            )
    except Exception:
        pass
    await order_repository.update_order_field(order_id, "deliveryPartnerId", ObjectId(partner_id))
    await order_repository.update_order_field(order_id, "deliveryPartnerName", partner_name)
    await order_repository.update_order_field(order_id, "deliveryPartnerJobId", ObjectId(str(job_id)))
    assigned_facility_id = str(job.get("assignedByFacilityId") or job.get("localHubId") or "")
    assigned_facility_type = str(job.get("assignedByFacilityType") or ("local_hub" if job.get("localHubId") else "")).lower()
    if ObjectId.is_valid(assigned_facility_id) and assigned_facility_type in {"warehouse", "local_hub"}:
        facility = await MongoDB.get_collection("warehouses").find_one({"_id": ObjectId(assigned_facility_id), "deletedAt": None})
        if facility:
            await order_repository.update_order_field(order_id, "assignedFacilityId", ObjectId(assigned_facility_id))
            await order_repository.update_order_field(order_id, "assignedFacilityType", assigned_facility_type)
            await order_repository.update_order_field(order_id, "assignedFacilityName", facility.get("name") or facility.get("warehouseName") or ("Local Hub" if assigned_facility_type == "local_hub" else "Warehouse"))
    await order_repository.update_order_field(order_id, "partnerAssignmentOpen", False)
    await order_repository.update_order_field(order_id, "partnerRequested", False)

    # Assignment and acceptance do not equal physical dispatch. Keep the order
    # ready until the assigned partner explicitly starts final delivery.
    await delivery_job_repository.sync_order_status(job_id, order_status)

    try:
        existing = await delivery_assignment_repository.get_by_order_id(order_id)
        if existing:
            await delivery_assignment_repository.reassign_open_assignment(order_id, partner_id)
            existing = await delivery_assignment_repository.get_by_id(str(existing["_id"]))
        else:
            await delivery_assignment_repository.create_assignment({
                "orderId": ObjectId(order_id),
                "deliveryPartnerId": ObjectId(partner_id),
                "farmerId": ObjectId(farmer_id) if farmer_id else None,
                "status": DeliveryStatus.ASSIGNED,
                "priority": int(order.get("priority", 1) or 1),
                "priorityLabel": order.get("priorityLabel") or "Normal",
                "deliveryDeadline": order.get("deliveryDeadline"),
                "deliveryHoursRemaining": order.get("deliveryHoursRemaining"),
                "source": "job_marketplace",
                "assignee": "partner",
                "assignmentMethod": "self_service",
            })
            existing = await delivery_assignment_repository.get_by_order_id(order_id)
        if existing:
            await delivery_assignment_repository.update_status(
                str(existing["_id"]),
                DeliveryStatus.ACCEPTED,
            )
    except Exception as e:
        logger.warning(f"Job accept: assignment record error for {order_id}: {e}")

    try:
        if farmer_id:
            from app.services.notification_service import NotificationService
            await NotificationService.send_custom_notification(
                farmer_id,
                f"A delivery partner accepted order {job.get('orderNumber', '')}.",
            )
    except Exception:
        pass

    refreshed = await delivery_job_repository.get_by_id(job_id)
    return {
        "success": True,
        "data": serialize_job_for_partner(refreshed, reveal=True),
        "message": "Delivery job accepted",
    }


@router.put("/jobs/{job_id}/start")
async def start_delivery_job(
    job_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Start an accepted final customer delivery, not merely an assignment."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can start deliveries")
    profile = await _get_or_create_partner(str(current_user["_id"]))
    partner_id = str(profile["_id"])
    job = await delivery_job_repository.get_by_id(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Delivery job not found")
    if str(job.get("acceptedBy") or job.get("assignedPartnerId") or "") != partner_id:
        raise HTTPException(status_code=403, detail="This delivery job is assigned to another partner")
    if str(job.get("status") or "") != JOB_ACCEPTED:
        raise HTTPException(status_code=409, detail="Accept the delivery assignment before starting delivery")
    order_id = str(job.get("orderId") or "")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Delivery job has no valid order reference")
    order = await order_repository.get_by_id(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Assigned order not found")
    if str(order.get("orderStatus") or "").lower() in ("delivered", "completed", "cancelled", "refunded"):
        raise HTTPException(status_code=409, detail="This order is no longer available for delivery")

    now = datetime.utcnow()
    updated = await delivery_job_repository.collection.update_one(
        {"_id": ObjectId(job_id), "status": JOB_ACCEPTED, "deletedAt": None},
        {"$set": {
            "status": "in_transit",
            "eventProgressStatus": "out_for_delivery",
            "outForDeliveryAt": now,
            "startedAt": now,
            "updatedAt": now,
        }},
    )
    if not updated.modified_count:
        raise HTTPException(status_code=409, detail="Delivery status changed while starting. Refresh and try again.")

    await order_repository.update_order_status(
        order_id,
        "in_transit",
        partner_id,
        "Final delivery partner started delivery",
    )
    await order_repository.update({"_id": ObjectId(order_id)}, {
        "outForDeliveryAt": now,
        "deliveryStartedAt": now,
        "updatedAt": now,
    })
    assignment = await delivery_assignment_repository.get_by_order_id(order_id)
    if assignment and str(assignment.get("deliveryPartnerId") or "") == partner_id:
        await delivery_assignment_repository.update_status(
            str(assignment["_id"]),
            DeliveryStatus.IN_TRANSIT,
            {"startedAt": now, "outForDeliveryAt": now},
        )
    return {
        "success": True,
        "data": {
            "jobId": job_id,
            "orderId": order_id,
            "status": "out_for_delivery",
            "startedAt": now.isoformat(),
        },
        "message": "Delivery started",
    }


@router.put("/jobs/{job_id}/event-source-transfer-status")
async def update_event_source_transfer_progress(
    job_id: str,
    progress: str = Query(..., alias="status", pattern="^(picked_up|arrived_at_consolidation)$"),
    current_user: dict = Depends(get_current_user),
):
    """Track an individual sealed event portion from source warehouse to consolidation."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can update event portion transfers")
    profile = await _get_or_create_partner(str(current_user["_id"]))
    job = await delivery_job_repository.get_by_id(job_id)
    if not job or str(job.get("jobType") or "") != "event_source_transfer":
        raise HTTPException(status_code=404, detail="Event source transfer job not found")
    if str(job.get("acceptedBy") or "") != str(profile["_id"]):
        raise HTTPException(status_code=403, detail="This event portion transfer is not assigned to you")
    if str(job.get("status") or "") != "accepted":
        raise HTTPException(status_code=409, detail="This event portion transfer is no longer active")
    request_id = str(job.get("eventRequestId") or "")
    fulfillment_id = str(job.get("eventFulfillmentId") or "")
    from app.api.v1.bulk_orders import request_repo, event_fulfillment_repo
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None}) if ObjectId.is_valid(request_id) else None
    fulfillment = await event_fulfillment_repo.find_one({"_id": ObjectId(fulfillment_id), "requestId": ObjectId(request_id), "deletedAt": None}) if ObjectId.is_valid(fulfillment_id) and ObjectId.is_valid(request_id) else None
    if not request or not fulfillment or str(fulfillment.get("consolidationTransferJobId") or "") != str(job_id):
        raise HTTPException(status_code=404, detail="Parent event or portion transfer link not found")
    current = str(job.get("eventProgressStatus") or "accepted")
    expected_next = {"accepted": "picked_up", "picked_up": "arrived_at_consolidation"}
    if expected_next.get(current) != progress:
        raise HTTPException(status_code=409, detail="Invalid event portion transfer progression from " + current)
    now = datetime.utcnow()
    await delivery_job_repository.collection.update_one(
        {"_id": ObjectId(job_id), "status": "accepted", "acceptedBy": ObjectId(str(profile["_id"])), "deletedAt": None},
        {"$set": {
            "eventProgressStatus": progress,
            "updatedAt": now,
            "pickedUpAt": now if progress == "picked_up" else job.get("pickedUpAt"),
            "arrivedAtConsolidationAt": now if progress == "arrived_at_consolidation" else job.get("arrivedAtConsolidationAt"),
        }},
    )
    await event_fulfillment_repo.update({"_id": fulfillment["_id"]}, {
        "consolidationTransferStatus": progress,
        "consolidationTransferArrivedAt": now if progress == "arrived_at_consolidation" else fulfillment.get("consolidationTransferArrivedAt"),
        "updatedAt": now,
    })
    await request_repo.update({"_id": request["_id"]}, {
        "eventDeliveryStatus": "consolidation_in_transit",
        "eventConsolidationStatus": "consolidation_in_transit",
        "updatedAt": now,
    })
    refreshed = await delivery_job_repository.get_by_id(job_id)
    return {"success": True, "data": serialize_job_for_partner(refreshed, reveal=True), "message": "Event portion transfer updated to " + progress.replace("_", " ")}


@router.put("/jobs/{job_id}/event-hub-transfer-status")
async def update_event_hub_transfer_progress(
    job_id: str,
    progress: str = Query(..., alias="status", pattern="^(picked_up|arrived_at_hub)$"),
    current_user: dict = Depends(get_current_user),
):
    """Track the intermediate sealed transfer; hub receipt still requires warehouse confirmation."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can update event transfer progress")
    profile = await _get_or_create_partner(str(current_user["_id"]))
    job = await delivery_job_repository.get_by_id(job_id)
    if not job or str(job.get("jobType") or "") != "event_hub_transfer":
        raise HTTPException(status_code=404, detail="Event local-hub transfer job not found")
    if str(job.get("acceptedBy") or "") != str(profile["_id"]):
        raise HTTPException(status_code=403, detail="This event transfer is not assigned to you")
    if str(job.get("status") or "") != "accepted":
        raise HTTPException(status_code=409, detail="This event transfer is no longer active")
    request_id = str(job.get("eventRequestId") or "")
    from app.api.v1.bulk_orders import request_repo
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None}) if ObjectId.is_valid(request_id) else None
    if not request or str(request.get("eventHubTransferJobId") or "") != str(job_id):
        raise HTTPException(status_code=404, detail="Parent event order or transfer link not found")
    current = str(job.get("eventProgressStatus") or "accepted")
    expected_next = {"open": "picked_up", "accepted": "picked_up", "picked_up": "arrived_at_hub"}
    if expected_next.get(current) != progress:
        raise HTTPException(status_code=409, detail="Invalid transfer progression from " + current)
    now = datetime.utcnow()
    await delivery_job_repository.collection.update_one(
        {"_id": ObjectId(job_id), "status": "accepted", "acceptedBy": ObjectId(str(profile["_id"])), "deletedAt": None},
        {"$set": {
            "eventProgressStatus": progress,
            "updatedAt": now,
            "pickedUpAt": now if progress == "picked_up" else job.get("pickedUpAt"),
            "arrivedAtHubAt": now if progress == "arrived_at_hub" else job.get("arrivedAtHubAt"),
        }},
    )
    request_update = {
        "eventHubTransferStatus": progress,
        "updatedAt": now,
    }
    if progress == "arrived_at_hub":
        request_update.update({
            "eventLocalHubStatus": "arrived_at_hub",
            "eventLocalHubArrivedAt": now,
            "eventDeliveryStatus": "awaiting_local_hub_receipt",
        })
    await request_repo.update({"_id": request["_id"]}, request_update)
    refreshed = await delivery_job_repository.get_by_id(job_id)
    return {"success": True, "data": serialize_job_for_partner(refreshed, reveal=True), "message": "Event local-hub transfer updated to " + progress.replace("_", " ")}


@router.put("/jobs/{job_id}/event-status")
async def update_event_delivery_progress(
    job_id: str,
    progress: str = Query(..., alias="status", pattern="^(picked_up|out_for_delivery)$"),
    current_user: dict = Depends(get_current_user),
):
    """Advance a claimed event delivery job without requiring a normal orders/assignment row."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can update event delivery progress")
    profile = await _get_or_create_partner(str(current_user["_id"]))
    job = await delivery_job_repository.get_by_id(job_id)
    if not job or str(job.get("jobType") or "") != "event_consolidated_delivery":
        raise HTTPException(status_code=404, detail="Event delivery job not found")
    if str(job.get("acceptedBy") or "") != str(profile["_id"]):
        raise HTTPException(status_code=403, detail="This event delivery is not assigned to you")
    if str(job.get("status") or "") != "accepted":
        raise HTTPException(status_code=409, detail="Only an active accepted event delivery can be updated")
    request_id = str(job.get("eventRequestId") or "")
    from app.api.v1.bulk_orders import request_repo
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None}) if ObjectId.is_valid(request_id) else None
    if not request:
        raise HTTPException(status_code=404, detail="Event request no longer exists")
    current = str(job.get("eventProgressStatus") or "accepted")
    allowed_next = {"accepted": "picked_up", "picked_up": "out_for_delivery"}
    if allowed_next.get(current) != progress:
        raise HTTPException(status_code=409, detail=f"Invalid progress transition from {current} to {progress}")
    now = datetime.utcnow()
    await delivery_job_repository.collection.update_one(
        {"_id": ObjectId(job_id), "status": "accepted", "acceptedBy": ObjectId(str(profile["_id"])), "deletedAt": None},
        {"$set": {"eventProgressStatus": progress, "updatedAt": now, "pickedUpAt": now if progress == "picked_up" else job.get("pickedUpAt"), "outForDeliveryAt": now if progress == "out_for_delivery" else job.get("outForDeliveryAt")}},
    )
    await request_repo.update({"_id": request["_id"]}, {
        "eventDeliveryStatus": progress,
        "updatedAt": now,
    })
    refreshed = await delivery_job_repository.get_by_id(job_id)
    return {"success": True, "data": serialize_job_for_partner(refreshed, reveal=True), "message": "Event delivery progress updated to " + progress.replace("_", " ")}


@router.post("/jobs/{job_id}/event-pod")
async def complete_event_delivery_with_otp_and_pod(
    job_id: str,
    photo: UploadFile = File(...),
    otp: str = Form(...),
    recipientName: str = Form(...),
    signature: Optional[str] = Form(None),
    current_user: dict = Depends(get_current_user),
):
    """Complete an event delivery only with the customer's OTP and a validated POD photo."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can complete event deliveries")
    if not recipientName.strip():
        raise HTTPException(status_code=400, detail="Recipient name is required")
    profile = await _get_or_create_partner(str(current_user["_id"]))
    job = await delivery_job_repository.get_by_id(job_id)
    if not job or str(job.get("jobType") or "") != "event_consolidated_delivery":
        raise HTTPException(status_code=404, detail="Event delivery job not found")
    if str(job.get("acceptedBy") or "") != str(profile["_id"]):
        raise HTTPException(status_code=403, detail="This event delivery is not assigned to you")
    if str(job.get("status") or "") != "accepted" or str(job.get("eventProgressStatus") or "") != "out_for_delivery":
        raise HTTPException(status_code=409, detail="Mark the event order picked up and out for delivery before completing it")
    request_id = str(job.get("eventRequestId") or "")
    from app.api.v1.bulk_orders import request_repo, event_fulfillment_repo, ORDER_DELIVERED
    request = await request_repo.find_one({"_id": ObjectId(request_id), "deletedAt": None}) if ObjectId.is_valid(request_id) else None
    if not request:
        raise HTTPException(status_code=404, detail="Event request no longer exists")
    expected_otp = str(request.get("eventDeliveryVerificationCode") or "")
    if not expected_otp or str(otp).strip() != expected_otp:
        raise HTTPException(status_code=400, detail="Customer delivery OTP is invalid")
    fulfillments = await event_fulfillment_repo.find_many({"requestId": request["_id"], "deletedAt": None}, limit=500)
    if not fulfillments or any(str(row.get("status") or "") != "stored" for row in fulfillments):
        raise HTTPException(status_code=409, detail="All event portions must remain stored and verified through delivery completion")
    from app.utils.file_security import validate_upload, UploadValidationError
    content = await photo.read()
    try:
        ext = validate_upload(
            photo.filename or "event-pod",
            content,
            content_type=photo.content_type,
            max_bytes=settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024,
        )
    except UploadValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    upload_dir = settings.UPLOAD_DIR
    os.makedirs(upload_dir, exist_ok=True)
    filename = "event-pod-" + uuid4().hex + ext
    with open(os.path.join(upload_dir, filename), "wb") as handle:
        handle.write(content)
    photo_url = "/uploads/" + filename
    now = datetime.utcnow()
    result = await delivery_job_repository.collection.update_one(
        {"_id": ObjectId(job_id), "status": "accepted", "acceptedBy": ObjectId(str(profile["_id"])), "eventProgressStatus": "out_for_delivery", "deletedAt": None},
        {"$set": {
            "status": "delivered",
            "eventProgressStatus": "delivered",
            "completedAt": now,
            "updatedAt": now,
            "proofOfDelivery": {"photoUrl": photo_url, "recipientName": recipientName.strip(), "signature": signature or "", "uploadedAt": now, "otpVerified": True},
            "deliveryVerificationVerifiedAt": now,
        }},
    )
    if not result.modified_count:
        raise HTTPException(status_code=409, detail="Event delivery changed while completing; refresh the job and retry")
    await request_repo.update({"_id": request["_id"]}, {
        "status": ORDER_DELIVERED,
        "eventDeliveryStatus": "delivered",
        "eventDeliveryDeliveredAt": now,
        "eventDeliveryVerificationVerifiedAt": now,
        "eventDeliveryProof": {"photoUrl": photo_url, "recipientName": recipientName.strip(), "signature": signature or "", "uploadedAt": now, "deliveryPartnerId": ObjectId(str(profile["_id"]))},
        "updatedAt": now,
    })
    await delivery_repository.update_status(str(profile["_id"]), DeliveryPartnerStatus.AVAILABLE, is_available=True)
    try:
        from app.services.notification_service import NotificationService
        await NotificationService.create_in_app_notification(
            str(request.get("buyerUserId") or ""),
            NotificationType.ORDER,
            "Event order delivered",
            "Your complete event order " + str(request.get("requestNumber") or "") + " was delivered and proof of delivery was recorded.",
            {"requestId": str(request["_id"]), "deliveryJobId": job_id, "type": "event_delivery_completed"},
            NotificationPriority.HIGH,
        )
    except Exception:
        pass
    return {"success": True, "data": {"deliveryJobId": job_id, "status": "delivered", "photoUrl": photo_url, "recipientName": recipientName.strip(), "otpVerified": True}, "message": "Event order delivered with customer OTP and proof of delivery"}


@router.get("/me/b2b-delivery-orders")
async def get_my_b2b_delivery_orders(current_user: dict = Depends(get_current_user)):
    """List B2B business orders assigned for final-mile delivery in a separate Pickup Routes section."""
    role = str(current_user.get("role") or "").lower()
    if role not in ("delivery", "delivery_partner", "delivery_manager", "admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Only delivery partners can view assigned B2B deliveries")
    user_id = str(current_user.get("_id") or "")
    assigned_values: List[Any] = [user_id]
    if ObjectId.is_valid(user_id):
        assigned_values.append(ObjectId(user_id))
    # Use the same profile resolver as the rest of the delivery-partner API.
    # Legacy profiles may store userId as a string/ObjectId or use a service-
    # specific lookup that a raw collection query can miss.
    try:
        profile = await DeliveryService.get_delivery_partner(user_id)
    except Exception:
        profile = None
    if not profile:
        profile = await MongoDB.get_collection("delivery_partners").find_one({
            "$or": [
                {"userId": {"$in": assigned_values}},
                {"user_id": {"$in": assigned_values}},
                {"user": {"$in": assigned_values}},
            ],
            "$or": [{"deletedAt": None}, {"deletedAt": {"$exists": False}}, {"deletedAt": ""}],
        })
    if profile:
        for key in ("_id", "id", "userId", "user_id"):
            value = profile.get(key)
            if value is not None and not isinstance(value, dict):
                assigned_values.extend([value, str(value)])
    # B2B orders may have been assigned using either the user ID or the
    # registered delivery-partner profile ID, and older dispatch records use
    # different assignment field names. Fetch only active B2B deliveries, then
    # normalize assignment IDs in Python so BSON ObjectId/string differences
    # do not silently hide an assigned order.
    query = {
        "$and": [
            {"status": {"$in": ["in_transit", "delivered"]}},
            {"$or": [
                {"businessUserId": {"$exists": True, "$nin": [None, ""]}},
                {"buyerCategory": {"$in": ["business", "organization", "bulk_event"]}},
                {"buyerType": {"$in": ["business", "organization"]}},
                {"requestType": {"$in": ["bulk_event", "b2b", "business"]}},
                {"rfqId": {"$exists": True, "$nin": [None, ""]}},
                {"businessProfileId": {"$exists": True, "$nin": [None, ""]}},
            ]},
            {"$or": [{"deletedAt": None}, {"deletedAt": {"$exists": False}}, {"deletedAt": ""}]},
        ]
    }
    # B2B logistics orders are stored in b2b_orders by the B2B API; legacy
    # business/RFQ orders may exist in orders. Query both collections.
    candidates = []
    for collection_name in ("b2b_orders", "orders"):
        collection = MongoDB.get_collection(collection_name)
        candidates.extend(await collection.find(query).sort("finalDeliveryAssignedAt", -1).to_list(length=500))
    # The B2B collection is authoritative even when a record's older schema
    # lacks explicit business marker fields, so include assigned B2B records
    # by status and assignment regardless of marker presence.
    b2b_query = {
        "status": {"$in": ["in_transit", "delivered", "completed"]},
        "$or": [{"deletedAt": None}, {"deletedAt": {"$exists": False}}, {"deletedAt": ""}],
    }
    candidates.extend(await MongoDB.get_collection("b2b_orders").find(b2b_query).sort("finalDeliveryAssignedAt", -1).to_list(length=500))
    assigned_id_strings = {str(value) for value in assigned_values if value is not None}
    orders = []
    for candidate in candidates:
        assignment_values = [
            candidate.get("finalDeliveryPartner"),
            candidate.get("finalDeliveryPartnerId"),
            candidate.get("finalDeliveryPartnerUserId"),
            candidate.get("deliveryPartner"),
            candidate.get("deliveryPartnerId"),
            candidate.get("deliveryPartnerUserId"),
            candidate.get("assignedDeliveryPartnerId"),
            candidate.get("assignedDeliveryPartner"),
        ]
        normalized_assignments = []
        for value in assignment_values:
            if isinstance(value, dict):
                normalized_assignments.extend(value.get(key) for key in ("_id", "id", "userId", "user_id", "deliveryPartnerId"))
            else:
                normalized_assignments.append(value)
        if any(str(value) in assigned_id_strings for value in normalized_assignments if value not in (None, "")):
            orders.append(candidate)
    # De-duplicate records because B2B records can be present in both queries.
    unique_orders = {}
    for order in orders:
        unique_orders[str(order.get("_id") or "")] = order
    items = []
    for order in unique_orders.values():
        oid = str(order.get("_id") or "")
        items.append({
            "id": oid,
            "orderId": oid,
            "orderNumber": order.get("orderNumber") or ("B2B-" + oid[-6:].upper()),
            "status": order.get("status"),
            # These identity fields let the delivery-partner UI reconstruct
            # the same consolidated buyer/RFQ/destination group that the
            # warehouse Order Consolidation page uses. Never group by buyer
            # name/address alone because one buyer can have multiple RFQs.
            "rfqId": str(order.get("rfqId") or ""),
            "rfqNumber": order.get("rfqNumber") or order.get("rfqReference") or "",
            "businessUserId": str(order.get("businessUserId") or ""),
            "businessProfileId": str(order.get("businessProfileId") or ""),
            "destinationWarehouseId": str(
                order.get("destinationWarehouseId")
                or order.get("receivedAtWarehouseId")
                or (
                    order.get("currentWarehouseId")
                    if str(order.get("currentWarehouseRole") or "").lower() == "destination"
                    else ""
                )
                or order.get("warehouseId") or ""
            ),
            "destinationWarehouseName": order.get("destinationWarehouseName") or order.get("currentWarehouseName") or "",
            "deliveryDeadline": order.get("deliveryDeadline") or order.get("requiredDate") or None,
            "requiredDate": order.get("requiredDate") or None,
            "scheduledDeliveryDate": order.get("scheduledDeliveryDate") or None,
            "nextDeliveryAt": order.get("nextDeliveryAt") or None,
            "createdAt": order.get("createdAt") or None,
            "deliveryTimeSlot": order.get("deliveryTimeSlot") or order.get("timeSlot") or "",
            "contractId": str(order.get("contractId") or ""),
            "isRecurring": bool(order.get("isRecurring")),
            "consolidationStatus": order.get("consolidationStatus") or "",
            "consolidationCompletedAt": order.get("consolidationCompletedAt"),
            "productName": order.get("productName") or order.get("name") or "B2B order",
            "quantityKg": order.get("receivedQuantityKg") or order.get("packedQuantityKg") or order.get("quantityKg") or order.get("quantity"),
            "businessName": order.get("businessName") or order.get("buyerName") or order.get("organizationName") or "Business buyer",
            "deliveryAddress": order.get("deliveryAddress") or order.get("shippingAddress") or order.get("businessAddress") or order.get("deliveryLocation") or {},
            "deliveryNotes": order.get("deliveryNotes") or "",
            "finalDeliveryAssignedAt": order.get("finalDeliveryAssignedAt"),
            "finalDeliveryStartedAt": order.get("finalDeliveryStartedAt"),
            "deliveredAt": order.get("deliveredAt"),
            "deliveryProof": order.get("deliveryProof"),
            "goodsReceipt": order.get("goodsReceipt") or None,
            "paymentMode": order.get("paymentMode") or order.get("paymentMethod"),
            "paymentStatus": order.get("paymentStatus") or "pending",
            "totalAmount": round(float(order.get("totalAmount") or order.get("total") or 0), 2),
            "paidAmount": round(min(max(0.0, float(order.get("totalAmount") or order.get("total") or 0)), max(0.0, float(order.get("totalAmount") or order.get("total") or 0)) if str(order.get("paymentStatus") or "").lower() == "paid" else float(order.get("paidAmount") if order.get("paidAmount") is not None else order.get("advanceAmount") or 0)), 2),
            "amountDue": round(max(0.0, float(order.get("totalAmount") or order.get("total") or 0) - (max(0.0, float(order.get("totalAmount") or order.get("total") or 0)) if str(order.get("paymentStatus") or "").lower() == "paid" else max(0.0, float(order.get("paidAmount") if order.get("paidAmount") is not None else order.get("advanceAmount") or 0)))), 2),
            "onlinePaidAmount": round(float(order.get("onlinePaidAmount") or 0), 2),
            "cashCollectedAmount": order.get("cashCollectedAmount") or 0,
            "cashSettledAmount": order.get("cashSettledAmount") or 0,
            "cashCollectionHistory": order.get("cashCollectionHistory") or [],
        })
    return {"success": True, "data": {"orders": items, "count": len(items)}}



@router.post("/me/b2b-delivery-orders/{order_id}/cash-collection")
async def collect_b2b_cod_payment(order_id: str, payload: Dict[str, Any] = Body(...), current_user: dict = Depends(get_current_user)):
    """Record cash actually received by the assigned final-mile delivery partner."""
    role = str(current_user.get("role") or "").lower()
    if role not in ("delivery", "delivery_partner", "delivery_manager", "admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Only delivery partners can collect B2B COD payments")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid B2B order ID")
    orders = MongoDB.get_collection("b2b_orders")
    order = await orders.find_one({"_id": ObjectId(order_id), "$or": [{"deletedAt": None}, {"deletedAt": {"$exists": False}}, {"deletedAt": ""}]})
    if not order:
        raise HTTPException(status_code=404, detail="B2B order not found")
    user_id = str(current_user.get("_id") or "")
    assigned_values: List[Any] = [user_id]
    if ObjectId.is_valid(user_id):
        assigned_values.append(ObjectId(user_id))
    try:
        profile = await DeliveryService.get_delivery_partner(user_id)
    except Exception:
        profile = None
    if not profile:
        profile = await MongoDB.get_collection("delivery_partners").find_one({"$or": [{"userId": {"$in": assigned_values}}, {"user_id": {"$in": assigned_values}}, {"user": {"$in": assigned_values}}]})
    if profile:
        for key in ("_id", "id", "userId", "user_id"):
            value = profile.get(key)
            if value is not None and not isinstance(value, dict):
                assigned_values.extend([value, str(value)])
    assigned_raw = order.get("finalDeliveryPartner")
    assignment_values = [assigned_raw]
    if isinstance(assigned_raw, dict):
        assignment_values.extend(assigned_raw.get(key) for key in ("_id", "id", "userId", "user_id", "deliveryPartnerId"))
    assignment_values.extend(order.get(key) for key in ("finalDeliveryPartnerId", "finalDeliveryPartnerUserId", "deliveryPartnerId", "deliveryPartnerUserId"))
    allowed_ids = {str(value) for value in assigned_values if value is not None}
    if role not in ("admin", "super_admin") and not any(str(value) in allowed_ids for value in assignment_values if value not in (None, "")):
        raise HTTPException(status_code=403, detail="Only the delivery partner assigned to this B2B order can collect its COD payment")
    if str(order.get("status") or "") != "in_transit" or not order.get("finalDeliveryStartedAt"):
        raise HTTPException(status_code=409, detail="Cash can be collected only after the assigned partner starts final delivery")
    receipt = order.get("goodsReceipt") or {}
    if str(receipt.get("status") or "").lower() not in ("accepted", "resolved"):
        raise HTTPException(status_code=409, detail="The business buyer must confirm the goods receipt before cash collection")
    payment_mode = str(order.get("paymentMode") or order.get("paymentMethod") or "").strip().lower().replace("-", "_").replace(" ", "_")
    if payment_mode not in ("cod", "cash_on_delivery"):
        raise HTTPException(status_code=409, detail="This order is not a cash-on-delivery order. Do not collect cash.")
    total = max(0.0, float(order.get("totalAmount") or order.get("total") or 0))
    paid = min(total, max(0.0, float(order.get("paidAmount") or order.get("advanceAmount") or 0)))
    due = round(max(0.0, total - paid), 2)
    if due <= 0 or str(order.get("paymentStatus") or "").lower() == "paid":
        raise HTTPException(status_code=409, detail="This order is already fully paid. Do not collect cash.")
    try:
        amount = round(float(payload.get("amountReceived") or 0), 2)
    except (TypeError, ValueError):
        amount = 0
    if amount <= 0 or amount > due + 0.001:
        raise HTTPException(status_code=400, detail=f"Enter an amount greater than zero and no more than the outstanding balance of ₹{due:.2f}")
    reference = str(payload.get("receiptReference") or "").strip()
    now = datetime.utcnow()
    new_paid = round(paid + amount, 2)
    new_due = round(max(0.0, total - new_paid), 2)
    history = list(order.get("cashCollectionHistory") or [])
    history.append({"collectionId": str(uuid4()), "amount": amount, "method": "cash", "receiptReference": reference or None, "collectedBy": user_id, "collectedAt": now, "settlementStatus": "awaiting_remittance"})
    query = {"_id": order["_id"], "status": "in_transit", "paidAmount": order.get("paidAmount")} if order.get("paidAmount") is not None else {"_id": order["_id"], "status": "in_transit", "paidAmount": {"$exists": False}}
    result = await orders.update_one(query, {"$set": {"paidAmount": new_paid, "cashCollectedAmount": round(float(order.get("cashCollectedAmount") or 0) + amount, 2), "cashCollectionHistory": history, "paymentStatus": "paid" if new_due <= 0.001 else "advance", "lastCashCollectedAt": now, "updatedAt": now}})
    if not result.modified_count:
        raise HTTPException(status_code=409, detail="Payment record changed while cash was being recorded. Refresh the order before retrying.")
    return {"success": True, "data": {"orderId": order_id, "amountCollected": amount, "paidAmount": new_paid, "amountDue": new_due, "paymentStatus": "paid" if new_due <= 0.001 else "advance", "settlementStatus": "awaiting_remittance"}, "message": f"Recorded ₹{amount:.2f} cash from the business buyer. Hand the collected cash to the warehouse for settlement."}


@router.put("/me/b2b-delivery-orders/{order_id}/status")
async def update_my_b2b_delivery_order_status(
    order_id: str,
    status_value: str = Query(..., alias="status"),
    proof: Optional[str] = Query(None),
    recipient_name: Optional[str] = Query(None),
    goods_condition: Optional[str] = Query(None),
    handover_confirmed: bool = Query(False),
    current_user: dict = Depends(get_current_user),
):
    """Let only the assigned final-mile partner start or complete a B2B business delivery."""
    role = str(current_user.get("role") or "").lower()
    if role not in ("delivery", "delivery_partner", "delivery_manager", "admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Only delivery partners can update B2B delivery")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid B2B order ID")
    orders = MongoDB.get_collection("b2b_orders")
    order = await orders.find_one({"_id": ObjectId(order_id), "$or": [{"deletedAt": None}, {"deletedAt": {"$exists": False}}, {"deletedAt": ""}]})
    if not order:
        raise HTTPException(status_code=404, detail="B2B order not found")
    user_id = str(current_user.get("_id") or "")
    assigned_values: List[Any] = [user_id]
    if ObjectId.is_valid(user_id):
        assigned_values.append(ObjectId(user_id))
    # Resolve the authenticated account using the same canonical helper as
    # the delivery partner profile endpoint. Dispatch currently stores the
    # selected partner profile ID in finalDeliveryPartner, not necessarily the
    # login user's ID.
    try:
        profile = await DeliveryService.get_delivery_partner(user_id)
    except Exception:
        profile = None
    if not profile:
        profile = await MongoDB.get_collection("delivery_partners").find_one({
            "$or": [
                {"userId": {"$in": assigned_values}},
                {"user_id": {"$in": assigned_values}},
                {"user": {"$in": assigned_values}},
            ]
        })
    if profile:
        for key in ("_id", "id", "userId", "user_id"):
            value = profile.get(key)
            if value is not None and not isinstance(value, dict):
                assigned_values.extend([value, str(value)])
    # Some older orders store the assignment as an object instead of a scalar.
    assigned_raw = order.get("finalDeliveryPartner")
    assigned_values_from_order = [assigned_raw]
    if isinstance(assigned_raw, dict):
        assigned_values_from_order.extend(
            assigned_raw.get(key) for key in ("_id", "id", "userId", "user_id", "deliveryPartnerId")
        )
    assigned_values_from_order.extend([
        order.get("finalDeliveryPartnerId"),
        order.get("finalDeliveryPartnerUserId"),
        order.get("deliveryPartnerId"),
        order.get("deliveryPartnerUserId"),
    ])
    authorized = any(
        str(value) in {str(item) for item in assigned_values if item is not None}
        for value in assigned_values_from_order
        if value not in (None, "")
    )
    if role not in ("admin", "super_admin") and not authorized:
        raise HTTPException(status_code=403, detail="This B2B order is assigned to a different delivery partner account. Refresh the assignment or contact the warehouse manager.")
    current = str(order.get("status") or "")
    now = datetime.utcnow()
    if status_value == "started":
        if current != "in_transit":
            raise HTTPException(status_code=409, detail=f"B2B delivery cannot start from status {current}")
        update = {"finalDeliveryStartedAt": now, "updatedAt": now}
        message = "B2B delivery started"
    elif status_value == "delivered":
        if current != "in_transit":
            raise HTTPException(status_code=409, detail=f"B2B delivery cannot complete from status {current}")
        if not order.get("finalDeliveryStartedAt"):
            raise HTTPException(status_code=409, detail="Start the final delivery before confirming the business handover")
        receipt = order.get("goodsReceipt") or {}
        if str(receipt.get("status") or "").lower() not in ("accepted", "resolved"):
            raise HTTPException(status_code=409, detail="The business buyer must inspect the goods and confirm receipt before you can complete the handover")
        payment_mode = str(order.get("paymentMode") or order.get("paymentMethod") or "").strip().lower().replace("-", "_").replace(" ", "_")
        if payment_mode in ("cod", "cash_on_delivery"):
            total = max(0.0, float(order.get("totalAmount") or order.get("total") or 0))
            paid = min(total, max(0.0, float(order.get("paidAmount") or order.get("advanceAmount") or 0)))
            if round(max(0.0, total - paid), 2) > 0:
                raise HTTPException(status_code=409, detail="Collect the outstanding COD amount and record the cash collection before completing delivery")
        recipient = str(recipient_name or "").strip()
        if not recipient:
            raise HTTPException(status_code=400, detail="Recipient name is required to complete B2B delivery")
        if not handover_confirmed:
            raise HTTPException(status_code=400, detail="Confirm that the goods were handed over to the named recipient")
        condition = str(goods_condition or "good").strip().lower()
        if condition != "good":
            raise HTTPException(status_code=409, detail="Goods issue reported. Resolve the issue with the warehouse before completing delivery")
        handover_proof = f"Received by: {recipient}. Goods condition: received in good condition. Handover confirmed by delivery partner."
        update = {
            "status": "delivered",
            "deliveredAt": now,
            "deliveredBy": user_id,
            "deliveryRecipientName": recipient,
            "deliveryGoodsCondition": condition,
            "deliveryHandoverConfirmed": True,
            "deliveryProof": handover_proof,
            "deliveryNotes": handover_proof,
            "updatedAt": now,
        }
        message = "Business receipt verified. B2B delivery handover completed"
    else:
        raise HTTPException(status_code=400, detail="Status must be started or delivered")
    result = await orders.update_one({"_id": order["_id"], "status": current}, {"$set": update})
    if not result.modified_count:
        latest = await orders.find_one({"_id": order["_id"]})
        if status_value == "delivered" and str((latest or {}).get("status")) == "delivered":
            return {"success": True, "data": {"id": order_id, "status": "delivered"}, "message": "B2B order is already delivered"}
        raise HTTPException(status_code=409, detail="B2B order changed while updating. Refresh and try again.")
    return {"success": True, "data": {"id": order_id, "status": update.get("status", current)}, "message": message}


@router.get("/me/warehouse-fulfillment-transfers")
@router.get("/me/farmer-fulfillment-warehouse-transfers")
async def get_my_farmer_fulfillment_warehouse_transfers(current_user: dict = Depends(get_current_user)):
    """List assigned destination-warehouse transfer legs, including Bulk/Event requests."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can view warehouse transfers")
    user_oid = ObjectId(str(current_user["_id"]))
    # Resolve through the same profile service used by the rest of the
    # Delivery Partner workspace. This guarantees the profile ID and login ID
    # used by assignment and by this list endpoint are identical.
    partner_profile = await _get_or_create_partner(str(current_user["_id"]))
    profile_id_text = str(partner_profile.get("_id") or partner_profile.get("id") or "")
    profile_ids = [ObjectId(profile_id_text)] if ObjectId.is_valid(profile_id_text) else []
    assigned_user_values = [user_oid, str(current_user["_id"])]
    assigned_profile_values = profile_ids + [str(x) for x in profile_ids]
    # Be tolerant of historical records that stored the login ID in a profile
    # field or the partner profile ID in a user field.
    all_partner_values = list(dict.fromkeys(assigned_user_values + assigned_profile_values))
    legs = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
    query = {
        "legType": "warehouse_to_destination_warehouse",
        "deletedAt": {"$in": [None, False, ""]},
        "status": {"$in": [
            "assigned", "partner_assigned", "dispatched", "ready_for_dispatch", "transfer_pending", "destination_warehouse_transfer_assigned",
            "destination_warehouse_partner_assigned", "destination_warehouse_transfer_pending",
            "collected_at_source", "source_collection_confirmed",
            "in_transit", "started", "destination_warehouse_in_transit",
            "destination_warehouse_transfer_in_transit", "arrived_at_destination",
            "destination_warehouse_arrived_pending_receipt", "received_at_destination", "completed",
        ]},
        "$or": [
            {"assignedPartnerUserId": {"$in": all_partner_values}},
            {"assignedDeliveryPartnerId": {"$in": all_partner_values}},
            {"assignedTransferPartnerUserId": {"$in": all_partner_values}},
            {"assignedTransferPartnerId": {"$in": all_partner_values}},
            # Legacy transfer manifests used these field names before the
            # current assignment schema was standardized.
            {"transferTeamUserId": {"$in": all_partner_values}},
            {"transferTeamId": {"$in": all_partner_values}},
            {"transferPartnerUserId": {"$in": all_partner_values}},
            {"transferPartnerId": {"$in": all_partner_values}},
            {"deliveryPartnerId": {"$in": all_partner_values}},
            {"partnerId": {"$in": all_partner_values}},
            {"assignedPartnerId": {"$in": all_partner_values}},
            {"assignedToPartnerId": {"$in": all_partner_values}},
            {"assignedToUserId": {"$in": all_partner_values}},
            {"deliveryPartnerUserId": {"$in": all_partner_values}},
            {"partnerUserId": {"$in": all_partner_values}},
        ],
    }
    rows = await legs.find(query).sort("assignedAt", -1).to_list(length=500)

    # Legacy farmer-fulfillment assignments can have a missing/older legType
    # or keep the lifecycle value in transferStatus / warehouseFulfillmentStage
    # instead of status. Recover those partner-owned records without requiring
    # the newer schema fields, then validate that they really represent a
    # physical warehouse-to-warehouse transfer before adding them.
    legacy_partner_legs = await legs.find({
        "deletedAt": {"$in": [None, False, ""]},
        "$or": [
            {"assignedPartnerUserId": {"$in": all_partner_values}},
            {"assignedDeliveryPartnerId": {"$in": all_partner_values}},
            {"assignedTransferPartnerUserId": {"$in": all_partner_values}},
            {"assignedTransferPartnerId": {"$in": all_partner_values}},
            {"transferTeamUserId": {"$in": all_partner_values}},
            {"transferTeamId": {"$in": all_partner_values}},
            {"transferPartnerUserId": {"$in": all_partner_values}},
            {"transferPartnerId": {"$in": all_partner_values}},
            {"deliveryPartnerId": {"$in": all_partner_values}},
            {"partnerId": {"$in": all_partner_values}},
        ],
    }).sort("assignedAt", -1).to_list(length=1000)
    known_leg_ids = {str(row.get("_id") or "") for row in rows}
    for legacy_leg in legacy_partner_legs:
        legacy_id = str(legacy_leg.get("_id") or "")
        if legacy_id and legacy_id in known_leg_ids:
            continue
        legacy_type = str(legacy_leg.get("legType") or "").strip().lower()
        if legacy_type and legacy_type not in {
            "warehouse_to_destination_warehouse", "warehouse_transfer",
            "inter_district_warehouse_transfer",
        }:
            continue
        facility_type = str(
            legacy_leg.get("destinationFacilityType")
            or legacy_leg.get("destinationType")
            or legacy_leg.get("destinationEntityType")
            or ""
        ).strip().lower().replace("-", "_").replace(" ", "_")
        if facility_type in {"local_hub", "hub", "fulfillment_hub"} or legacy_leg.get("isLocalHub") is True:
            continue
        source_value = legacy_leg.get("sourceWarehouseId") or legacy_leg.get("warehouseId")
        destination_value = (
            legacy_leg.get("destinationWarehouseId")
            or legacy_leg.get("targetWarehouseId")
            or legacy_leg.get("toWarehouseId")
        )
        source_text, destination_text = str(source_value or ""), str(destination_value or "")
        if not ObjectId.is_valid(source_text) or not ObjectId.is_valid(destination_text) or source_text == destination_text:
            continue
        legacy_leg["legType"] = "warehouse_to_destination_warehouse"
        legacy_status = str(
            legacy_leg.get("status")
            or legacy_leg.get("transferStatus")
            or legacy_leg.get("warehouseFulfillmentStage")
            or "assigned"
        ).strip().lower()
        if legacy_status in {"dispatched", "ready_for_dispatch", "transfer_pending"}:
            legacy_leg["status"] = "assigned"
        elif legacy_status in {
            "destination_warehouse_transfer_assigned", "destination_warehouse_partner_assigned",
            "destination_warehouse_transfer_pending", "partner_assigned",
        }:
            legacy_leg["status"] = "assigned"
        elif legacy_status in {"destination_warehouse_transfer_in_transit", "destination_warehouse_in_transit", "started"}:
            legacy_leg["status"] = "in_transit"
        elif legacy_status in {"destination_warehouse_arrived_pending_receipt"}:
            legacy_leg["status"] = "arrived_at_destination"
        else:
            legacy_leg["status"] = legacy_status
        rows.append(legacy_leg)
        if legacy_id:
            known_leg_ids.add(legacy_id)

    # Warehouse Fulfillment retail orders use warehouse_order_transfers, not
    # farmer_fulfillment_transfer_legs. Read the canonical warehouse transfer
    # records directly so warehouse-packed orders appear for their assigned partner.
    warehouse_transfers = MongoDB.get_collection("warehouse_order_transfers")
    warehouse_rows = await warehouse_transfers.find({
        "deletedAt": {"$in": [None, False, ""]},
        # Local Hub assignments are served by /me/farmer-fulfillment-hub-transfers.
        # Exclude them here even though Local Hubs are stored in the warehouses collection.
        "destinationFacilityType": {"$ne": "local_hub"},
        "status": {"$in": [
            "assigned", "accepted", "partner_assigned", "dispatched", "ready_for_dispatch", "transfer_pending",
            "destination_warehouse_transfer_assigned", "destination_warehouse_partner_assigned",
            "destination_warehouse_transfer_pending", "destination_warehouse_in_transit",
            "destination_warehouse_transfer_in_transit", "source_collection_confirmed",
            "collected_at_source", "started", "in_transit",
            "destination_warehouse_arrived_pending_receipt", "arrived_at_destination",
            "received_at_destination", "completed",
        ]},
        "$or": [
            {"transferTeamUserId": {"$in": assigned_user_values}},
            {"transferTeamId": {"$in": assigned_profile_values}},
            {"assignedPartnerUserId": {"$in": all_partner_values}},
            {"assignedDeliveryPartnerId": {"$in": all_partner_values}},
        ],
    }).sort("assignedAt", -1).to_list(length=200)
    canonical_warehouse_order_ids = set()
    for transfer in warehouse_rows:
        transfer_order_id = str(transfer.get("orderId") or "")
        if transfer_order_id:
            canonical_warehouse_order_ids.add(transfer_order_id)
        # The canonical warehouse transfer status is authoritative. Do not
        # downgrade in_transit to assigned merely because an older record lacks
        # a timestamp; that made the Start Transfer action reappear after a
        # successful departure update.
        transfer_status = str(transfer.get("status") or "assigned").strip().lower()
        if transfer_status in {"dispatched", "ready_for_dispatch", "transfer_pending"}:
            transfer_status = "assigned"
        rows.append({
            **transfer,
            "legType": "warehouse_to_destination_warehouse",
            "assignedPartnerUserId": transfer.get("transferTeamUserId") or transfer.get("assignedPartnerUserId"),
            "assignedDeliveryPartnerId": transfer.get("transferTeamId") or transfer.get("assignedDeliveryPartnerId"),
            "assignedPartnerName": transfer.get("transferTeamName") or "Delivery Partner",
            "status": transfer_status,
            "isWarehouseFulfillmentOrder": True,
        })
    known_order_ids = {str(row.get("orderId") or "") for row in rows if row.get("orderId") is not None}

    outgoing_collection = MongoDB.get_collection("outgoing_stock")
    # Recover transfer assignments from outgoing_stock as well. The warehouse
    # dispatch workflow writes the assigned partner and transferLegId onto these
    # shipment rows. Some older records have a missing/stale partner reference on
    # the transfer-leg document, so relying on the leg collection alone hides a
    # shipment that was successfully assigned by the warehouse.
    outgoing_assignments = await outgoing_collection.find({
        "$and": [
            {"deletedAt": {"$in": [None, False, ""]}},
            {"$or": [
                {"assignedPartnerUserId": {"$in": all_partner_values}},
                {"assignedDeliveryPartnerId": {"$in": all_partner_values}},
                {"assignedPartnerId": {"$in": all_partner_values}},
                {"assignedToPartnerId": {"$in": all_partner_values}},
                {"assignedToUserId": {"$in": all_partner_values}},
                {"deliveryPartnerUserId": {"$in": all_partner_values}},
                {"partnerUserId": {"$in": all_partner_values}},
                {"assignedTransferPartnerUserId": {"$in": all_partner_values}},
                {"assignedTransferPartnerId": {"$in": all_partner_values}},
            ]},
            {"$or": [
                {"transferStatus": {"$in": [
                    "destination_warehouse_transfer_assigned", "destination_warehouse_partner_assigned",
                    "partner_assigned", "assigned", "dispatched", "ready_for_dispatch", "transfer_pending", "destination_warehouse_in_transit",
                    "destination_warehouse_transfer_in_transit", "in_transit",
                ]}},
                {"status": {"$in": ["dispatched", "in_transit", "transfer_in_transit"]}},
            ]},
        ]
    }).sort("assignedAt", -1).to_list(length=500)
    for shipment in outgoing_assignments:
        order_value = shipment.get("orderId")
        order_id = str(order_value or "")
        source_id = str(shipment.get("warehouseId") or shipment.get("sourceWarehouseId") or "")
        destination_id = str(shipment.get("destinationWarehouseId") or "")
        if not ObjectId.is_valid(order_id) or not ObjectId.is_valid(source_id) or not ObjectId.is_valid(destination_id) or source_id == destination_id:
            continue
        existing_leg = None
        transfer_leg_id = str(shipment.get("transferLegId") or "")
        if ObjectId.is_valid(transfer_leg_id):
            existing_leg = await legs.find_one({"_id": ObjectId(transfer_leg_id), "legType": "warehouse_to_destination_warehouse"})
        if not existing_leg:
            existing_leg = await legs.find_one({
                "orderId": ObjectId(order_id),
                "legType": "warehouse_to_destination_warehouse",
                "sourceWarehouseId": ObjectId(source_id),
                "destinationWarehouseId": ObjectId(destination_id),
                "deletedAt": {"$in": [None, False, ""]},
            })
        parent_order = await order_repository.get_by_id(order_id)
        raw_status = str(shipment.get("transferStatus") or "").strip().lower()
        shipment_status = str(shipment.get("status") or "").strip().lower()
        order_transfer_status = str((parent_order or {}).get("transferStatus") or "").strip().lower()
        arrived_statuses = {
            "destination_warehouse_arrived_pending_receipt",
            "arrived_at_destination",
            "received_at_destination",
        }
        in_transit_statuses = {
            "destination_warehouse_in_transit",
            "destination_warehouse_transfer_in_transit",
            "in_transit",
            "transfer_in_transit",
            "started",
        }
        if raw_status in arrived_statuses or order_transfer_status in arrived_statuses:
            canonical_status = "arrived_at_destination"
        elif (
            raw_status in in_transit_statuses
            or order_transfer_status in in_transit_statuses
            or shipment_status in {"in_transit", "transfer_in_transit", "dispatched"}
        ):
            canonical_status = "in_transit"
        else:
            canonical_status = "assigned"

        # The persisted transfer leg is also authoritative once the partner
        # starts the trip. An older outgoing_stock row can still contain the
        # pre-departure assignment status; recovery must never downgrade an
        # in-transit/arrived leg and make Start Transfer appear again.
        if existing_leg:
            canonical_status = _active_transfer_status_from_legs(existing_leg, canonical_status)
        recovery_fields = {
            "orderId": ObjectId(order_id),
            "orderNumber": (parent_order or {}).get("orderNumber") or shipment.get("orderNumber") or order_id,
            "legType": "warehouse_to_destination_warehouse",
            "sourceWarehouseId": ObjectId(source_id),
            "sourceWarehouseName": shipment.get("sourceWarehouseName") or (parent_order or {}).get("sourceWarehouseName") or "Source Warehouse",
            "destinationWarehouseId": ObjectId(destination_id),
            "destinationWarehouseName": shipment.get("destinationWarehouseName") or (parent_order or {}).get("destinationWarehouseName") or "Destination Warehouse",
            "destinationDistrict": shipment.get("destinationDistrict") or (parent_order or {}).get("destinationDistrict") or (parent_order or {}).get("deliveryDistrict") or "",
            "quantity": shipment.get("quantity") or shipment.get("packedQuantity") or 0,
            "status": canonical_status,
            "assignedDeliveryPartnerId": shipment.get("assignedDeliveryPartnerId") or shipment.get("assignedTransferPartnerId") or (profile_ids[0] if profile_ids else None),
            "assignedPartnerUserId": shipment.get("assignedPartnerUserId") or shipment.get("assignedTransferPartnerUserId") or user_oid,
            "assignedPartnerName": shipment.get("assignedPartnerName") or shipment.get("deliveryPartnerName") or partner_profile.get("name") or "Delivery Partner",
            "assignedAt": shipment.get("assignedAt") or shipment.get("dispatchedAt") or datetime.utcnow(),
            "updatedAt": datetime.utcnow(),
            "deletedAt": None,
        }
        if existing_leg:
            await legs.update_one({"_id": existing_leg["_id"]}, {"$set": recovery_fields})
            recovered_leg = await legs.find_one({"_id": existing_leg["_id"]})
        else:
            recovery_fields["createdAt"] = datetime.utcnow()
            inserted_leg = await legs.insert_one(recovery_fields)
            recovery_fields["_id"] = inserted_leg.inserted_id
            recovered_leg = recovery_fields
        recovered_id = str(recovered_leg.get("orderId") or "")
        if recovered_leg and recovered_id not in known_order_ids:
            rows.append(recovered_leg)
            known_order_ids.add(recovered_id)

    # Recover retail transfer assignments from the parent order as well. This
    # covers older writes where the order assignment was saved but the transfer
    # leg's partner fields were incomplete, which otherwise hides the job from
    # the correct partner's route list.
    orders_collection = MongoDB.get_collection("orders")
    assigned_orders = await orders_collection.find({
        "$and": [
            {"deletedAt": {"$in": [None, False, ""]}},
            {"$or": [
                {"assignedTransferPartnerUserId": {"$in": all_partner_values}},
                {"assignedTransferPartnerId": {"$in": all_partner_values}},
                {"assignedPartnerUserId": {"$in": all_partner_values}},
                {"assignedDeliveryPartnerId": {"$in": all_partner_values}},
                {"transferTeamUserId": {"$in": all_partner_values}},
                {"transferTeamId": {"$in": all_partner_values}},
                {"transferPartnerUserId": {"$in": all_partner_values}},
                {"transferPartnerId": {"$in": all_partner_values}},
                {"deliveryPartnerId": {"$in": all_partner_values}},
                {"partnerId": {"$in": all_partner_values}},
                {"assignedPartnerId": {"$in": all_partner_values}},
                {"assignedToPartnerId": {"$in": all_partner_values}},
                {"assignedToUserId": {"$in": all_partner_values}},
                {"deliveryPartnerUserId": {"$in": all_partner_values}},
                {"partnerUserId": {"$in": all_partner_values}},
            ]},
            {"$or": [
                {"transferStatus": {"$in": [
                    "destination_warehouse_transfer_assigned", "destination_warehouse_partner_assigned",
                    "partner_assigned", "assigned", "destination_warehouse_in_transit",
                    "destination_warehouse_transfer_in_transit", "in_transit",
                    "destination_warehouse_transfer_pending", "source_collection_confirmed",
                    "collected_at_source", "destination_warehouse_arrived_pending_receipt",
                    "arrived_at_destination", "received_at_destination", "destination_warehouse_received", "received", "completed",
                ]}},
                {"warehouseFulfillmentStage": {"$in": [
                    "destination_warehouse_transfer_assigned", "destination_warehouse_partner_assigned",
                    "partner_assigned", "assigned", "destination_warehouse_in_transit",
                    "destination_warehouse_transfer_in_transit", "in_transit",
                    "destination_warehouse_transfer_pending", "source_collection_confirmed",
                    "collected_at_source", "destination_warehouse_arrived_pending_receipt",
                    "arrived_at_destination", "received_at_destination", "destination_warehouse_received", "received", "completed",
                ]}},
                {"status": {"$in": [
                    "dispatched", "ready_for_dispatch", "transfer_pending",
                    "destination_warehouse_transfer_assigned", "destination_warehouse_partner_assigned",
                    "partner_assigned", "assigned", "destination_warehouse_in_transit",
                    "destination_warehouse_transfer_in_transit", "in_transit",
                    "destination_warehouse_transfer_pending", "source_collection_confirmed",
                    "collected_at_source", "destination_warehouse_arrived_pending_receipt",
                    "arrived_at_destination", "received_at_destination", "destination_warehouse_received", "received", "completed",
                ]}},
            ]},
        ]
    }).sort("transferAssignedAt", -1).to_list(length=200)
    known_order_ids.update(str(row.get("orderId") or "") for row in rows if not row.get("isEventOrder"))
    outgoing_collection = MongoDB.get_collection("outgoing_stock")
    for order in assigned_orders:
        order_id = str(order.get("_id") or "")
        source_id = str(order.get("sourceWarehouseId") or order.get("warehouseId") or order.get("fulfillmentWarehouseId") or "")
        destination_id = str(order.get("destinationWarehouseId") or "")
        if not ObjectId.is_valid(order_id):
            continue
        # Do not skip a parent-order assignment just because an older transfer
        # leg for this order was already collected above. That stale leg may have
        # obsolete/missing warehouse IDs and be removed by the final route filters,
        # which previously caused a valid assigned order to disappear entirely.

        # Farmer-fulfillment orders can be assigned after the source warehouse
        # has physically received stock, while older parent order documents may
        # not contain sourceWarehouseId / warehouseId. Recover the real source
        # from the source-side Incoming Stock receipt before dropping the
        # assignment; otherwise the warehouse sees Partner Assigned but the
        # delivery partner never receives the route card.
        if not ObjectId.is_valid(source_id):
            incoming_rows = await MongoDB.get_collection("incoming_stock").find({
                "orderId": {"$in": [ObjectId(order_id), order_id]},
                "deletedAt": {"$in": [None, False, ""]},
                "status": {"$in": [
                    "received", "received_transfer", "quality_check",
                    "quality_passed", "quality_approved", "quality-approved",
                    "ready_to_store", "stored", "approved",
                ]},
            }).sort("updatedAt", -1).to_list(length=100)
            source_candidates = [
                str(incoming.get("warehouseId") or incoming.get("sourceWarehouseId") or "")
                for incoming in incoming_rows
            ]
            source_id = next((candidate for candidate in source_candidates if ObjectId.is_valid(candidate)), "")
        if not ObjectId.is_valid(source_id) or not ObjectId.is_valid(destination_id) or source_id == destination_id:
            logger.warning(
                "Skipping assigned warehouse transfer order %s for partner %s: source=%s destination=%s",
                order.get("orderNumber") or order_id, current_user.get("_id"), source_id, destination_id,
            )
            continue
        existing = await legs.find_one({
            "orderId": ObjectId(order_id),
            "legType": "warehouse_to_destination_warehouse",
            "sourceWarehouseId": ObjectId(source_id),
            "destinationWarehouseId": ObjectId(destination_id),
            "deletedAt": {"$in": [None, False, ""]},
        })
        # Reuse a legacy leg only when its endpoints are missing or already
        # match this assignment. A leg with different warehouse endpoints is
        # a separate journey for the same order and must remain untouched.
        if not existing:
            existing = await legs.find_one({
                "$and": [
                    {
                        "orderId": ObjectId(order_id),
                        "deletedAt": {"$in": [None, False, ""]},
                        "$or": [
                            {"legType": {"$in": ["warehouse_to_destination_warehouse", "warehouse_transfer", "inter_district_warehouse_transfer"]}},
                            {"legType": {"$in": [None, ""]}},
                        ],
                    },
                    {"$or": [
                        {"sourceWarehouseId": {"$exists": False}},
                        {"sourceWarehouseId": None},
                        {"sourceWarehouseId": ""},
                        {"sourceWarehouseId": {"$in": [ObjectId(source_id), source_id]}},
                    ]},
                    {"$or": [
                        {"destinationWarehouseId": {"$exists": False}},
                        {"destinationWarehouseId": None},
                        {"destinationWarehouseId": ""},
                        {"destinationWarehouseId": {"$in": [ObjectId(destination_id), destination_id]}},
                    ]},
                ]
            })
        now = datetime.utcnow()
        if existing:
            # Preserve status only when repairing this exact transfer leg.
            next_leg_status = _active_transfer_status_from_legs(existing, "assigned")
            repair_fields = {
                "legType": "warehouse_to_destination_warehouse",
                "sourceWarehouseId": ObjectId(source_id),
                "destinationWarehouseId": ObjectId(destination_id),
                "sourceWarehouseName": order.get("sourceWarehouseName") or order.get("warehouseName") or existing.get("sourceWarehouseName") or "Source Warehouse",
                "destinationWarehouseName": order.get("destinationWarehouseName") or existing.get("destinationWarehouseName") or "Destination Warehouse",
                "destinationDistrict": order.get("destinationDistrict") or order.get("deliveryDistrict") or existing.get("destinationDistrict") or "",
                "destinationFacilityType": "warehouse",
                "isLocalHub": False,
                "status": next_leg_status,
                "assignedDeliveryPartnerId": profile_ids[0] if profile_ids else existing.get("assignedDeliveryPartnerId"),
                "assignedPartnerUserId": user_oid,
                "assignedPartnerName": order.get("assignedPartnerName") or existing.get("assignedPartnerName") or partner_profile.get("name") or "Delivery Partner",
                "assignedAt": existing.get("assignedAt") or order.get("transferAssignedAt") or now,
                "updatedAt": now,
                "deletedAt": None,
            }
            await legs.update_one({"_id": existing["_id"]}, {"$set": repair_fields})
            recovered = await legs.find_one({"_id": existing["_id"]})
            # Keep the already-collected in-memory row in sync. It is later
            # deduplicated by leg ID, so the repaired canonical route survives.
            for collected_row in rows:
                if str(collected_row.get("_id") or "") == str(existing["_id"]):
                    collected_row.update(repair_fields)
        else:
            outgoing_rows = await outgoing_collection.find({
                "orderId": {"$in": [ObjectId(order_id), order_id]},
                "warehouseId": {"$in": [ObjectId(source_id), source_id]},
                "deletedAt": {"$in": [None, False, ""]},
            }).to_list(length=1000)
            quantity = sum(float(item.get("quantity") or item.get("packedQuantity") or 0) for item in outgoing_rows)
            if quantity <= 0:
                quantity = sum(float(item.get("packedQuantity") or item.get("quantity") or 0) for item in (order.get("items") or []) if isinstance(item, dict))
            leg_doc = {
                "orderId": ObjectId(order_id),
                "orderNumber": order.get("orderNumber") or order_id,
                "legType": "warehouse_to_destination_warehouse",
                "sourceWarehouseId": ObjectId(source_id),
                "sourceWarehouseName": order.get("sourceWarehouseName") or order.get("warehouseName") or "Source Warehouse",
                "destinationWarehouseId": ObjectId(destination_id),
                "destinationWarehouseName": order.get("destinationWarehouseName") or "Destination Warehouse",
                "destinationDistrict": order.get("destinationDistrict") or order.get("deliveryDistrict") or "",
                "quantity": quantity,
                "status": "assigned",
                "assignedDeliveryPartnerId": profile_ids[0] if profile_ids else None,
                "assignedPartnerUserId": user_oid,
                "assignedAt": order.get("transferAssignedAt") or now,
                "assignedBy": order.get("transferAssignedBy"),
                "createdAt": now,
                "updatedAt": now,
                "deletedAt": None,
            }
            inserted = await legs.insert_one(leg_doc)
            leg_doc["_id"] = inserted.inserted_id
            recovered = leg_doc
        if recovered and str(recovered.get("status") or "").strip().lower() in (
            "assigned", "in_transit", "arrived_at_destination",
            "destination_warehouse_arrived_pending_receipt", "received_at_destination",
            "destination_warehouse_received", "completed",
        ):
            rows.append(recovered)
            known_order_ids.add(order_id)

    # Repair legacy Bulk/Event assignments saved on the parent request when the
    # corresponding transfer leg was never persisted. Create a real leg so the
    # existing start/arrival endpoint can operate on it.
    bulk_requests = MongoDB.get_collection("bulk_requests")
    event_fulfillments = MongoDB.get_collection("event_fulfillments")
    assigned_event_or = [
        {"assignedTransferPartnerUserId": {"$in": assigned_user_values}},
        {"assignedTransferPartnerUserId": {"$in": assigned_profile_values}},
        {"assignedTransferPartnerId": {"$in": assigned_profile_values}},
        {"assignedTransferPartnerId": {"$in": assigned_user_values}},
    ]
    assigned_events = await bulk_requests.find({
        "$and": [
            {"deletedAt": {"$in": [None, False, ""]}},
            {"$or": assigned_event_or},
            {"$or": [
                {"transferStatus": {"$in": ["destination_warehouse_transfer_pending", "destination_warehouse_in_transit"]}},
                {"warehouseFulfillmentStage": {"$in": ["destination_warehouse_transfer_pending", "destination_warehouse_in_transit"]}},
            ]},
        ]
    }).to_list(length=200)
    known_event_ids = {str(row.get("orderId") or row.get("eventRequestId") or "") for row in rows if row.get("isEventOrder") or row.get("eventRequestId")}
    for event in assigned_events:
        event_id = str(event.get("_id") or "")
        if not ObjectId.is_valid(event_id) or event_id in known_event_ids:
            continue
        source_id = str(event.get("sourceWarehouseId") or event.get("eventWarehouseId") or event.get("warehouseId") or "")
        destination_id = str(event.get("eventDestinationWarehouseId") or event.get("destinationWarehouseId") or "")
        if not ObjectId.is_valid(source_id) or not ObjectId.is_valid(destination_id) or source_id == destination_id:
            continue
        existing = await legs.find_one({
            "orderId": ObjectId(event_id), "legType": "warehouse_to_destination_warehouse",
            "sourceWarehouseId": ObjectId(source_id), "destinationWarehouseId": ObjectId(destination_id),
            "deletedAt": {"$in": [None, False, ""]},
        })
        if existing:
            await legs.update_one({"_id": existing["_id"]}, {"$set": {
                "assignedPartnerUserId": user_oid,
                "assignedDeliveryPartnerId": profile_ids[0] if profile_ids else existing.get("assignedDeliveryPartnerId"),
                "status": "assigned" if str(existing.get("status") or "") in ("awaiting_team_assignment", "pending_assignment") else existing.get("status"),
                "orderNumber": event.get("requestNumber") or event.get("orderNumber") or ("EVENT-" + event_id[-6:].upper()),
                "isEventOrder": True, "eventRequestId": ObjectId(event_id), "updatedAt": datetime.utcnow(),
            }})
            existing = await legs.find_one({"_id": existing["_id"]})
            if existing and str(existing.get("status") or "") in ("assigned", "in_transit", "arrived_at_destination"):
                rows.append(existing)
            known_event_ids.add(event_id)
            continue
        portions = await event_fulfillments.find({
            "$or": [
                {"requestId": {"$in": [ObjectId(event_id), event_id]}},
                {"eventRequestId": {"$in": [ObjectId(event_id), event_id]}},
                {"bulkRequestId": {"$in": [ObjectId(event_id), event_id]}},
            ],
            "deletedAt": {"$in": [None, False, ""]},
        }).to_list(length=1000)
        item_rows = event.get("items") or event.get("products") or event.get("fulfillmentItems") or []
        quantity = sum(float(x.get("quantity") or x.get("requestedQuantity") or x.get("quantityRequested") or 0) for x in portions)
        if quantity <= 0 and isinstance(item_rows, list):
            quantity = sum(float(x.get("quantity") or x.get("requestedQuantity") or x.get("quantityRequested") or 0) for x in item_rows if isinstance(x, dict))
        now = datetime.utcnow()
        leg_doc = {
            "orderId": ObjectId(event_id), "eventRequestId": ObjectId(event_id), "isEventOrder": True,
            "orderNumber": event.get("requestNumber") or event.get("orderNumber") or ("EVENT-" + event_id[-6:].upper()),
            "legType": "warehouse_to_destination_warehouse",
            "sourceWarehouseId": ObjectId(source_id),
            "sourceWarehouseName": event.get("sourceWarehouseName") or event.get("warehouseName") or "Source Warehouse",
            "destinationWarehouseId": ObjectId(destination_id),
            "destinationWarehouseName": event.get("eventDestinationWarehouseName") or event.get("destinationWarehouseName") or "Destination Warehouse",
            "quantity": quantity, "status": "assigned", "assignedPartnerUserId": user_oid,
            "assignedDeliveryPartnerId": profile_ids[0] if profile_ids else event.get("assignedTransferPartnerId"),
            "assignedAt": event.get("transferAssignedAt") or now, "assignedBy": event.get("transferAssignedBy"),
            "dispatchedAt": event.get("transferDispatchedAt") or event.get("transferAssignedAt") or now,
            "createdAt": now, "updatedAt": now, "deletedAt": None,
        }
        inserted = await legs.insert_one(leg_doc)
        leg_doc["_id"] = inserted.inserted_id
        rows.append(leg_doc)
        known_event_ids.add(event_id)

    # Include B2B business orders dispatched directly from the B2B fulfillment
    # workflow. These live in b2b_orders (not the retail orders collection and
    # not always in farmer_fulfillment_transfer_legs), so surface them in the
    # existing Delivery Partner > Pickup Routes > Warehouse Transfer Routes UI.
    # B2B logistics orders are stored in b2b_orders. Querying the retail
    # orders collection here caused dispatched B2B transfer orders to disappear
    # from the delivery partner's Warehouse Transfer Routes section.
    b2b_orders = MongoDB.get_collection("b2b_orders")
    b2b_assigned_values = [user_oid, str(current_user["_id"])] + profile_ids + [str(x) for x in profile_ids]
    b2b_rows = await b2b_orders.find({
        "status": "transfer_in_transit",
        "$or": [
            {"transferTeam": {"$in": b2b_assigned_values}},
            {"transferPartnerUserId": {"$in": b2b_assigned_values}},
            {"assignedTransferPartnerId": {"$in": b2b_assigned_values}},
        ],
        "$and": [{"$or": [{"deletedAt": None}, {"deletedAt": {"$exists": False}}, {"deletedAt": ""}]}],
    }).sort("transferDispatchedAt", -1).to_list(length=200)
    for b2b in b2b_rows:
        b2b_id = str(b2b.get("_id") or "")
        if not ObjectId.is_valid(b2b_id):
            continue
        # Reuse the same status buttons as existing warehouse transfer routes.
        partner_status = str(b2b.get("transferPartnerStatus") or "assigned")
        if partner_status not in ("assigned", "collected_at_source", "in_transit", "arrived_at_destination"):
            partner_status = "assigned"
        rows.append({
            "_id": b2b["_id"],
            "orderId": b2b["_id"],
            "id": b2b_id,
            "orderNumber": b2b.get("orderNumber") or ("B2B-" + b2b_id[-6:].upper()),
            "legType": "warehouse_to_destination_warehouse",
            "status": partner_status,
            "sourceWarehouseId": b2b.get("sourceWarehouseId"),
            "destinationWarehouseId": b2b.get("destinationWarehouseId"),
            "sourceWarehouseName": b2b.get("sourceWarehouseName"),
            "destinationWarehouseName": b2b.get("destinationWarehouseName"),
            "assignedPartnerUserId": user_oid,
            "assignedAt": b2b.get("transferDispatchedAt") or b2b.get("updatedAt") or datetime.utcnow(),
            "dispatchedAt": b2b.get("transferDispatchedAt"),
            "createdAt": b2b.get("transferDispatchedAt") or b2b.get("createdAt") or datetime.utcnow(),
            "updatedAt": b2b.get("updatedAt") or datetime.utcnow(),
            "isB2BOrder": True,
            "quantityKg": b2b.get("receivedQuantityKg") or b2b.get("packedQuantityKg") or b2b.get("quantityKg"),
            "transferVehicle": b2b.get("transferVehicle"),
        })

    # A Local Hub is stored in fulfillment_hubs, not warehouses. Some legacy
    # transfer rows incorrectly put a hub ID in destinationWarehouseId and omit
    # destinationFacilityType, so filtering only that field leaks hubs into the
    # warehouse-to-warehouse route. Resolve canonical hub IDs before returning.
    fulfillment_hubs = MongoDB.get_collection("fulfillment_hubs")
    active_hubs = await fulfillment_hubs.find({
        "deletedAt": {"$in": [None, False, ""]},
    }, {"_id": 1, "name": 1, "warehouseId": 1, "linkedWarehouseId": 1, "associatedWarehouseId": 1}).to_list(length=5000)
    # In this project Local Hub accounts are also represented in the
    # warehouses collection (with isLocalFulfillmentHub=True). Include those
    # IDs as well; otherwise a hub warehouse-login can be mistaken for a
    # physical destination warehouse simply because it shares a district.
    active_hub_warehouses = await MongoDB.get_collection("warehouses").find({
        "isLocalFulfillmentHub": True,
        "deletedAt": {"$in": [None, False, ""]},
    }, {"_id": 1, "name": 1, "warehouseName": 1, "hubName": 1}).to_list(length=5000)
    local_hub_ids = set()
    local_hub_names = set()
    for hub in [*active_hubs, *active_hub_warehouses]:
        for field in ("_id", "warehouseId", "linkedWarehouseId", "associatedWarehouseId"):
            value = hub.get(field)
            if value is not None:
                local_hub_ids.add(str(value).strip().lower())
        for name_field in ("name", "warehouseName", "hubName"):
            hub_name = str(hub.get(name_field) or "").strip().lower()
            if hub_name:
                local_hub_names.add(" ".join(hub_name.split()))

    # Parent order route classification is authoritative when a legacy transfer
    # leg carries stale Local Hub flags. Check this before the row-level Local Hub
    # filter; otherwise a valid inter-district warehouse transfer is discarded
    # before the later parent-order safeguard can run.
    candidate_order_ids = []
    for candidate_row in rows:
        candidate_order_id = str(candidate_row.get("orderId") or "")
        if ObjectId.is_valid(candidate_order_id):
            candidate_order_ids.append(ObjectId(candidate_order_id))
    explicit_inter_district_order_ids = set()
    if candidate_order_ids:
        explicit_route_orders = await MongoDB.get_collection("orders").find({
            "_id": {"$in": list(set(candidate_order_ids))},
            "$or": [
                {"routeCategory": {"$in": ["inter_district", "inter-district"]}},
                {"warehouseRouteCategory": {"$in": ["inter_district", "inter-district"]}},
                {"farmerFulfillmentRouteType": {"$in": ["inter_district", "inter-district"]}},
            ],
        }, {"_id": 1, "destinationWarehouseId": 1}).to_list(length=2000)
        for explicit_order in explicit_route_orders:
            explicit_destination_id = str(explicit_order.get("destinationWarehouseId") or "").strip().lower()
            # Never use the override to turn a genuine Local Hub into a warehouse.
            if ObjectId.is_valid(explicit_destination_id) and explicit_destination_id not in local_hub_ids:
                explicit_inter_district_order_ids.add(str(explicit_order.get("_id")))

    def _is_local_hub_destination(row):
        order_key = str(row.get("orderId") or "")
        if order_key in explicit_inter_district_order_ids:
            return False
        # The dedicated Local Hub workflow stores its warehouse transfer rows
        # with destinationFacilityType="local_hub". Recovery from outgoing_stock
        # can re-add those rows after the initial Mongo query, so classify every
        # row at the final response boundary.
        facility_type = str(
            row.get("destinationFacilityType")
            or row.get("destinationType")
            or row.get("destinationEntityType")
            or row.get("facilityType")
            or ""
        ).strip().lower().replace("-", "_").replace(" ", "_")
        if facility_type in {"local_hub", "hub", "fulfillment_hub"}:
            return True
        if row.get("isLocalHub") is True or row.get("destinationIsLocalHub") is True:
            return True
        if str(row.get("logisticsMode") or "").strip().lower() == "warehouse_to_local_hub":
            return True
        id_values = (
            row.get("destinationWarehouseId"), row.get("targetWarehouseId"),
            row.get("toWarehouseId"), row.get("destinationHubId"),
            row.get("targetHubId"), row.get("nearbyFulfillmentLocationId"),
            row.get("destinationFacilityId"), row.get("localHubId"),
        )
        if any(str(value).strip().lower() in local_hub_ids for value in id_values if value is not None):
            return True
        nested = row.get("destinationWarehouse") if isinstance(row.get("destinationWarehouse"), dict) else {}
        name_values = (
            row.get("destinationWarehouseName"), row.get("targetWarehouseName"),
            row.get("toWarehouseName"), row.get("destinationHubName"),
            row.get("nearbyFulfillmentLocation"), nested.get("name"),
        )
        return any(
            " ".join(str(value).strip().lower().split()) in local_hub_names
            for value in name_values if value
        )

    rows = [row for row in rows if not _is_local_hub_destination(row)]

    # This endpoint is only for inter-district physical-warehouse transfers.
    # Same-district fulfillment is handled by the dedicated Local Hub workflow,
    # even when an older row incorrectly points at a warehouse-login record.
    warehouse_collection = MongoDB.get_collection("warehouses")
    warehouse_ids_to_check = set()
    for transfer_row in rows:
        for field in ("sourceWarehouseId", "warehouseId", "destinationWarehouseId", "targetWarehouseId"):
            raw_id = str(transfer_row.get(field) or "")
            if ObjectId.is_valid(raw_id):
                warehouse_ids_to_check.add(ObjectId(raw_id))
    warehouse_docs = await warehouse_collection.find(
        {"_id": {"$in": list(warehouse_ids_to_check)}, "deletedAt": {"$in": [None, False, ""]}},
        {"_id": 1, "district": 1, "districtName": 1, "state": 1, "address": 1,
         "isLocalFulfillmentHub": 1, "isActive": 1}
    ).to_list(length=5000)
    warehouse_by_id = {str(doc.get("_id")): doc for doc in warehouse_docs}

    def _district_key(value):
        district, state = _canonicalize_warehouse_place(value, "")
        return "".join(ch.casefold() for ch in str(district or value or "") if ch.isalnum())

    cross_district_rows = []
    for transfer_row in rows:
        source_id = str(transfer_row.get("sourceWarehouseId") or transfer_row.get("warehouseId") or "")
        destination_id = str(transfer_row.get("destinationWarehouseId") or transfer_row.get("targetWarehouseId") or "")
        source_doc = warehouse_by_id.get(source_id) or {}
        destination_doc = warehouse_by_id.get(destination_id) or {}
        if destination_doc.get("isLocalFulfillmentHub") is True:
            continue
        source_address = source_doc.get("address") if isinstance(source_doc.get("address"), dict) else {}
        destination_address = destination_doc.get("address") if isinstance(destination_doc.get("address"), dict) else {}
        source_district = (
            source_doc.get("district") or source_doc.get("districtName")
            or source_address.get("district") or source_address.get("districtName")
            or transfer_row.get("sourceDistrict") or transfer_row.get("sourceWarehouseDistrict")
        )
        destination_district = (
            destination_doc.get("district") or destination_doc.get("districtName")
            or destination_address.get("district") or destination_address.get("districtName")
            or transfer_row.get("destinationDistrict") or transfer_row.get("destinationWarehouseDistrict")
        )
        source_key = _district_key(source_district)
        destination_key = _district_key(destination_district)
        if source_key and destination_key and source_key == destination_key:
            continue
        cross_district_rows.append(transfer_row)
    rows = cross_district_rows

    # Local-hub routes are identified on the ORDER itself as well as on the
    # destination record. Legacy transfer rows can point at a warehouse login
    # profile for a hub and omit destinationFacilityType / use a different ID.
    # Treat the order's fulfillment decision as authoritative so these never
    # leak into the warehouse-to-warehouse route list.
    order_ids_for_hub_check = []
    for transfer_row in rows:
        raw_order_id = str(transfer_row.get("orderId") or transfer_row.get("eventRequestId") or "")
        if ObjectId.is_valid(raw_order_id):
            order_ids_for_hub_check.append(ObjectId(raw_order_id))
    local_hub_order_ids = set()
    if order_ids_for_hub_check:
        local_hub_orders = await MongoDB.get_collection("orders").find({
            "_id": {"$in": list(set(order_ids_for_hub_check))},
            "$or": [
                {"nearbyFulfillmentType": "local_hub"},
                {"logisticsMode": "warehouse_to_local_hub"},
                {"fulfillmentType": "local_hub"},
                {"destinationFacilityType": "local_hub"},
                {"destinationType": "local_hub"},
                {"destinationEntityType": "local_hub"},
                {"warehouseFulfillmentStage": {"$in": ["local_hub_transfer_pending", "local_hub_transfer_in_transit", "hub_arrived_pending_receipt"]}},
                {"fulfillmentDecision.nearbyFulfillmentType": "local_hub"},
                {"fulfillmentDecision.logisticsMode": "warehouse_to_local_hub"},
                {"decision.nearbyFulfillmentType": "local_hub"},
                {"decision.logisticsMode": "warehouse_to_local_hub"},
            ],
        }, {
            "_id": 1, "routeCategory": 1, "warehouseRouteCategory": 1,
            "farmerFulfillmentRouteType": 1, "transferStatus": 1,
            "destinationWarehouseId": 1, "destinationDistrict": 1,
            "fulfillmentMethod": 1, "fulfillment_method": 1, "fulfillmentType": 1,
            "fulfillment_route": 1, "logisticsMode": 1, "sourceMode": 1,
            "farmerId": 1, "farmerName": 1, "sourceFarmerId": 1,
            "assignedTransferPartnerId": 1, "assignedTransferPartnerUserId": 1,
        }).to_list(length=2000)
        # Explicit inter-district warehouse routing takes precedence over stale
        # nearby/local-hub metadata left on older order documents. Otherwise an
        # order can be correctly assigned to a destination warehouse, then
        # silently removed from the partner response by this legacy exclusion.
        local_hub_order_ids = set()
        for local_order in local_hub_orders:
            route_values = {
                str(local_order.get(field) or "").strip().lower().replace("-", "_")
                for field in ("routeCategory", "warehouseRouteCategory", "farmerFulfillmentRouteType")
            }
            if "inter_district" in route_values:
                continue
            # Farmer Fulfillment orders can retain a stale nearby Local Hub
            # decision after a physical destination warehouse was assigned.
            # Keep only explicitly identified farmer orders with a valid
            # non-hub destination and a persisted delivery-partner assignment.
            fulfillment_values = {
                str(local_order.get(field) or "").strip().lower().replace("-", "_").replace(" ", "_")
                for field in ("fulfillmentMethod", "fulfillment_method", "fulfillmentType", "fulfillment_route", "logisticsMode", "sourceMode")
            }
            is_farmer_fulfillment = (
                bool(fulfillment_values.intersection({
                    "farmer", "farm_direct", "farmer_fulfillment",
                    "farmer_fulfillment_transfer", "farmer_to_warehouse",
                    "farmer_to_source_warehouse",
                }))
                or any(value.startswith("farmer_to_") for value in fulfillment_values)
                or bool(local_order.get("farmerId") or local_order.get("farmerName") or local_order.get("sourceFarmerId"))
            )
            destination_id = str(local_order.get("destinationWarehouseId") or "")
            has_partner_assignment = bool(
                local_order.get("assignedTransferPartnerId")
                or local_order.get("assignedTransferPartnerUserId")
            )
            if is_farmer_fulfillment and ObjectId.is_valid(destination_id) and has_partner_assignment:
                destination_doc = warehouse_by_id.get(destination_id) or {}
                if destination_doc and destination_doc.get("isLocalFulfillmentHub") is not True:
                    continue
            if str(local_order.get("transferStatus") or "").strip().lower() in {
                "destination_warehouse_transfer_assigned",
                "destination_warehouse_partner_assigned",
                "destination_warehouse_transfer_in_transit",
                "destination_warehouse_in_transit",
                "destination_warehouse_arrived_pending_receipt",
                "arrived_at_destination",
                "received_at_destination",
            } and local_order.get("destinationWarehouseId"):
                continue
            local_hub_order_ids.add(str(local_order.get("_id")))
    if local_hub_order_ids:
        rows = [
            transfer_row for transfer_row in rows
            if str(transfer_row.get("orderId") or transfer_row.get("eventRequestId") or "") not in local_hub_order_ids
        ]

    output = []
    seen = set()
    # The same transfer can be recovered from a canonical transfer document,
    # a transfer-leg document, and outgoing stock. Prefer canonical warehouse
    # records when they exist, but do not collapse different legs only because
    # they share one parent orderId (an order can move through multiple
    # destination warehouses).
    canonical_leg_keys = {
        _warehouse_transfer_leg_key(row)
        for row in rows
        if row.get("isWarehouseFulfillmentOrder") and _warehouse_transfer_leg_key(row)
    }
    # Only an explicit destination receipt is terminal for the partner route.
    # Arrived-at-destination remains visible while warehouse staff still need
    # to confirm the physical handover.
    for row in rows:
        leg_key = _warehouse_transfer_leg_key(row)
        is_canonical_warehouse = bool(row.get("isWarehouseFulfillmentOrder"))
        if leg_key and leg_key in canonical_leg_keys and not is_canonical_warehouse:
            continue

        leg_id = str(row.get("_id") or "")
        if leg_id and leg_id in seen:
            continue
        if leg_id:
            seen.add(leg_id)

        item = dict(row)
        # A transfer leg's own status is authoritative. Parent order fields
        # may still describe the preceding leg (e.g. arrived at warehouse 1)
        # after a new source->destination-2 leg has been assigned.
        raw_transfer_status = str(
            item.get("status") or item.get("transferStatus") or item.get("warehouseFulfillmentStage") or ""
        ).strip().lower()
        normalized_status = re.sub(r"[^a-z0-9]+", "_", raw_transfer_status).strip("_")
        if _is_destination_receipt_confirmed_transfer(item):
            # Do not remove the row when the partner only records arrival.
            # The row leaves the active route only after the destination
            # warehouse explicitly confirms receipt.
            continue

        for key in ("_id", "orderId", "sourceWarehouseId", "destinationWarehouseId", "assignedDeliveryPartnerId", "assignedPartnerUserId", "eventRequestId"):
            if item.get(key) is not None:
                item[key] = str(item[key])
        item["id"] = item.pop("_id", leg_id)

        # Normalize active lifecycle aliases for the partner UI.
        if normalized_status in {
            "partner_assigned", "dispatched", "ready_for_dispatch", "transfer_pending",
            "destination_warehouse_transfer_assigned", "destination_warehouse_partner_assigned",
            "destination_warehouse_transfer_pending",
        }:
            item["status"] = "assigned"
        elif normalized_status in {"collected_at_source", "source_collection_confirmed"}:
            item["status"] = "collected_at_source"
        elif normalized_status in {
            "started", "destination_warehouse_in_transit", "destination_warehouse_transfer_in_transit",
        }:
            item["status"] = "in_transit"
        elif normalized_status:
            item["status"] = normalized_status

        # Physical arrival and destination receipt are separate facts, but
        # arrived rows have already been removed from this active route feed.
        item["destinationReceiptStatus"] = "pending"
        order_id_for_receipt = str(item.get("orderId") or "")
        destination_id_for_receipt = str(item.get("destinationWarehouseId") or item.get("targetWarehouseId") or "")
        if ObjectId.is_valid(order_id_for_receipt) and ObjectId.is_valid(destination_id_for_receipt):
            incoming_rows = await MongoDB.get_collection("incoming_stock").find({
                "warehouseId": {"$in": [ObjectId(destination_id_for_receipt), destination_id_for_receipt]},
                "orderId": {"$in": [ObjectId(order_id_for_receipt), order_id_for_receipt]},
                "deletedAt": {"$in": [None, False, ""]},
            }).to_list(length=100)
            receipt_statuses = {str(receipt.get("status") or "").strip().lower() for receipt in incoming_rows}
            if receipt_statuses & {"received", "quality_check", "quality_passed", "ready_to_store", "stored", "approved"}:
                item["destinationReceiptStatus"] = "received"
            elif "rejected" in receipt_statuses:
                item["destinationReceiptStatus"] = "issue_reported"
        item["isEventOrder"] = bool(item.get("isEventOrder") or item.get("eventRequestId"))
        order_id = str(row.get("orderId") or row.get("eventRequestId") or "")
        order = await order_repository.get_by_id(order_id) if order_id else None
        if order:
            item["orderNumber"] = order.get("orderNumber") or item.get("orderNumber")
        elif item["isEventOrder"] and order_id and ObjectId.is_valid(order_id):
            event_request = await MongoDB.get_collection("bulk_requests").find_one({"_id": ObjectId(order_id)})
            if event_request:
                item["orderNumber"] = event_request.get("requestNumber") or event_request.get("orderNumber") or item.get("orderNumber") or ("EVENT-" + order_id[-6:].upper())
                item["items"] = event_request.get("items") or event_request.get("products") or event_request.get("fulfillmentItems") or []
                item["purpose"] = event_request.get("purpose") or event_request.get("eventName")
        output.append(item)

    # Enrich transfer rows with canonical warehouse settings and normalized
    # district/state values for consistent map markers and labels.
    warehouses_collection = MongoDB.get_collection("warehouses")
    warehouse_ids = set()
    for item in output:
        # Warehouse Order Transfer records historically store the source under
        # warehouseId, while newer transfer-leg records use sourceWarehouseId.
        # Normalize that alias before resolving either map marker so both
        # endpoints always use the canonical Warehouse Settings document.
        # Warehouse Order Transfer documents are created with sourceWarehouseId.
        # Prefer that explicit transfer endpoint; warehouseId is only a legacy
        # fallback and can refer to a different order/fulfillment context.
        source_value = item.get("sourceWarehouseId") or item.get("warehouseId")
        source_id = str(source_value or "")
        if ObjectId.is_valid(source_id):
            item["sourceWarehouseId"] = ObjectId(source_id)
            warehouse_ids.add(source_id)
        elif isinstance(item.get("sourceWarehouse"), dict):
            nested_source_id = str(item["sourceWarehouse"].get("_id") or item["sourceWarehouse"].get("id") or "")
            if ObjectId.is_valid(nested_source_id):
                item["sourceWarehouseId"] = ObjectId(nested_source_id)
                warehouse_ids.add(nested_source_id)

        destination_value = (
            item.get("destinationWarehouseId")
            or item.get("targetWarehouseId")
            or item.get("toWarehouseId")
            or (item.get("destinationWarehouse") or {}).get("_id")
            or (item.get("destinationWarehouse") or {}).get("id")
        )
        destination_id = str(destination_value or "")
        if ObjectId.is_valid(destination_id):
            item["destinationWarehouseId"] = ObjectId(destination_id)
            warehouse_ids.add(destination_id)
    warehouse_details = {}
    for warehouse_id in warehouse_ids:
        warehouse = await warehouses_collection.find_one({"_id": ObjectId(warehouse_id)})
        if not warehouse:
            continue
        location = warehouse.get("location") or warehouse.get("coordinates") or {}
        # Canonical MongoDB GeoJSON is [longitude, latitude]. Prefer that
        # canonical pair over legacy lat/lng fields, which may be stale or
        # belong to a previous manual location edit.
        coordinates = location.get("coordinates") if isinstance(location, dict) else location if isinstance(location, (list, tuple)) else None
        latitude = None
        longitude = None
        if isinstance(coordinates, (list, tuple)) and len(coordinates) >= 2:
            try:
                longitude = float(coordinates[0])
                latitude = float(coordinates[1])
            except (TypeError, ValueError):
                latitude = None
                longitude = None
        if latitude is None or longitude is None:
            latitude = location.get("lat", location.get("latitude")) if isinstance(location, dict) else None
            longitude = location.get("lng", location.get("lon", location.get("longitude"))) if isinstance(location, dict) else None
        if latitude is None or longitude is None:
            latitude = warehouse.get("latitude", warehouse.get("lat"))
            longitude = warehouse.get("longitude", warehouse.get("lng", warehouse.get("lon")))

        address = warehouse.get("address") or warehouse.get("fullAddress") or warehouse.get("warehouseAddress") or {}
        address_fields = address if isinstance(address, dict) else {}
        location_fields = location if isinstance(location, dict) else {}
        district = next((str(value).strip() for value in (
            warehouse.get("district"), warehouse.get("districtName"), warehouse.get("district_name"),
            address_fields.get("district"), address_fields.get("districtName"), address_fields.get("district_name"),
            location_fields.get("district"), location_fields.get("districtName"), location_fields.get("district_name"),
            address_fields.get("city"), warehouse.get("city"),
        ) if value and str(value).strip()), "")
        if not district:
            district_only_value = location if isinstance(location, str) else address if isinstance(address, str) else ""
            if district_only_value and "," not in district_only_value:
                district = district_only_value.strip()
        state = next((str(value).strip() for value in (
            warehouse.get("state"), warehouse.get("stateName"),
            address_fields.get("state"), address_fields.get("stateName"),
        ) if value and str(value).strip()), "")
        district, state = _canonicalize_warehouse_place(district, state)
        if isinstance(address, dict):
            address_parts = (
                "line1", "line2", "addressLine1", "addressLine2", "street", "area",
                "locality", "village", "town", "city", "district", "districtName",
                "state", "stateName", "postalCode", "pincode", "zipCode", "country",
            )
            address_text = ", ".join(dict.fromkeys(
                str(address.get(key) or "").strip() for key in address_parts
                if str(address.get(key) or "").strip()
            ))
        else:
            address_text = str(address or "").strip()
        if not address_text:
            address_text = ", ".join(str(warehouse.get(key) or "").strip() for key in (
                "addressLine1", "locality", "city", "district", "districtName",
                "state", "stateName", "pincode", "country"
            ) if str(warehouse.get(key) or "").strip())

        lat_value = float(latitude) if latitude is not None else None
        lng_value = float(longitude) if longitude is not None else None
        # Never publish missing/default (0,0), swapped, or out-of-India
        # coordinates as a real warehouse location. The client can geocode
        # the canonical district instead of drawing a false route.
        if not (lat_value is not None and lng_value is not None
                and 6 <= lat_value <= 38.5 and 68 <= lng_value <= 98.5):
            lat_value = None
            lng_value = None

        warehouse_details[warehouse_id] = {
            "id": warehouse_id,
            "name": warehouse.get("name") or "Warehouse",
            "address": address_text,
            "district": district,
            "state": state,
            "location": {"lat": lat_value, "lng": lng_value},
        }
    for item in output:
        source_id = str(item.get("sourceWarehouseId") or item.get("warehouseId") or "")
        destination_id = str(
            item.get("destinationWarehouseId")
            or item.get("targetWarehouseId")
            or item.get("toWarehouseId")
            or (item.get("destinationWarehouse") or {}).get("_id")
            or (item.get("destinationWarehouse") or {}).get("id")
            or ""
        )
        source = warehouse_details.get(source_id)
        destination = warehouse_details.get(destination_id)
        if source:
            item["sourceWarehouseName"] = source["name"]
            item["sourceWarehouseAddress"] = source["address"]
            item["sourceWarehouseDistrict"] = source["district"]
            item["sourceWarehouseState"] = source["state"]
            item["sourceWarehouseLocation"] = source["location"]
        else:
            # Do not leave stale snapshot/order-address fields looking like a
            # warehouse location when the canonical warehouse record is missing.
            item["sourceWarehouseName"] = None
            item["sourceWarehouseAddress"] = None
            item["sourceWarehouseDistrict"] = None
            item["sourceWarehouseState"] = None
            item["sourceWarehouseLocation"] = None
        if destination:
            item["destinationWarehouseName"] = destination["name"]
            item["destinationWarehouseAddress"] = destination["address"]
            item["destinationWarehouseDistrict"] = destination["district"]
            item["destinationWarehouseState"] = destination["state"]
            item["destinationWarehouseLocation"] = destination["location"]
        else:
            item["destinationWarehouseName"] = None
            item["destinationWarehouseAddress"] = None
            item["destinationWarehouseDistrict"] = None
            item["destinationWarehouseState"] = None
            item["destinationWarehouseLocation"] = None

    # Final authoritative classification uses the same canonical Warehouse
    # Settings records used above to render the map. The earlier pre-enrichment
    # filter could miss districts stored under location.district, address.city,
    # or legacy district_name fields, allowing same-district Local Hub work to
    # remain visible as a physical warehouse transfer.
    inter_district_output = []
    for item in output:
        source_district = str(item.get("sourceWarehouseDistrict") or "").strip()
        destination_district = str(item.get("destinationWarehouseDistrict") or "").strip()
        source_key, source_state = _canonicalize_warehouse_place(source_district, item.get("sourceWarehouseState"))
        destination_key, destination_state = _canonicalize_warehouse_place(destination_district, item.get("destinationWarehouseState"))
        source_norm = "".join(ch.casefold() for ch in source_key if ch.isalnum())
        destination_norm = "".join(ch.casefold() for ch in destination_key if ch.isalnum())
        if source_norm and destination_norm and source_norm == destination_norm:
            logger.info(
                "Excluding same-district transfer %s from warehouse route response: %s -> %s",
                item.get("orderNumber") or item.get("orderId"),
                source_district, destination_district,
            )
            continue
        # Missing canonical warehouse metadata must not be treated as proof
        # that this is an inter-district route. Keep the record visible only
        # when its transfer snapshot independently identifies two districts.
        if not source_norm or not destination_norm:
            source_snapshot = str(item.get("sourceDistrict") or item.get("sourceWarehouseDistrict") or "").strip()
            destination_snapshot = str(item.get("destinationDistrict") or item.get("destinationWarehouseDistrict") or "").strip()
            source_snapshot_key, _ = _canonicalize_warehouse_place(source_snapshot, "")
            destination_snapshot_key, _ = _canonicalize_warehouse_place(destination_snapshot, "")
            source_snapshot_norm = "".join(ch.casefold() for ch in source_snapshot_key if ch.isalnum())
            destination_snapshot_norm = "".join(ch.casefold() for ch in destination_snapshot_key if ch.isalnum())
            if source_snapshot_norm and destination_snapshot_norm and source_snapshot_norm == destination_snapshot_norm:
                continue
        inter_district_output.append(item)
    output = inter_district_output

    live_location = await MongoDB.get_collection("delivery_partner_live_locations").find_one(
        {"partnerUserId": str(current_user["_id"])},
        {"_id": 0},
    )
    if live_location:
        live_location["updatedAt"] = live_location.get("updatedAt").isoformat() if live_location.get("updatedAt") else None
    for item in output:
        item["partnerLiveLocation"] = live_location
    return {"success": True, "data": {"transfers": output, "partnerLiveLocation": live_location}}


@router.post("/me/warehouse-fulfillment-transfers/location")
async def update_my_warehouse_transfer_live_location(
    latitude: float = Query(..., ge=6, le=38.5),
    longitude: float = Query(..., ge=68, le=98.5),
    accuracy: Optional[float] = Query(None, ge=0),
    current_user: dict = Depends(get_current_user),
):
    """Persist the authenticated delivery partner's latest GPS position for transfer tracking."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can share transfer location")
    now = datetime.utcnow()
    payload = {
        "partnerUserId": str(current_user["_id"]),
        "latitude": float(latitude),
        "longitude": float(longitude),
        "accuracy": float(accuracy) if accuracy is not None else None,
        "updatedAt": now,
    }
    await MongoDB.get_collection("delivery_partner_live_locations").update_one(
        {"partnerUserId": str(current_user["_id"])},
        {"$set": payload, "$setOnInsert": {"createdAt": now}},
        upsert=True,
    )
    return {"success": True, "data": {"location": {**payload, "updatedAt": now.isoformat()}}, "message": "Live location updated"}


@router.put("/me/warehouse-fulfillment-transfers/{transfer_id}/status")
@router.put("/me/farmer-fulfillment-warehouse-transfers/{transfer_id}/status")
async def update_my_farmer_fulfillment_warehouse_transfer_status(
    transfer_id: str,
    transfer_status: str = Query(..., alias="status", pattern="^(collected_at_source|started|arrived_at_destination)$"),
    current_user: dict = Depends(get_current_user),
):
    """Partner records departure and physical arrival at the destination warehouse."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can update warehouse transfers")
    if not ObjectId.is_valid(transfer_id):
        raise HTTPException(status_code=400, detail="Invalid transfer ID")
    partner_profile = await _get_or_create_partner(str(current_user["_id"]))
    profile_id_text = str(partner_profile.get("_id") or partner_profile.get("id") or "")
    partner_assignment_values = [ObjectId(str(current_user["_id"])), str(current_user["_id"])]
    if ObjectId.is_valid(profile_id_text):
        partner_assignment_values.extend([ObjectId(profile_id_text), profile_id_text])

    # Warehouse Fulfillment transfers are stored in warehouse_order_transfers.
    # Process them here before checking the separate farmer-fulfillment leg store.
    warehouse_transfers = MongoDB.get_collection("warehouse_order_transfers")
    warehouse_transfer = await warehouse_transfers.find_one({
        "_id": ObjectId(transfer_id),
        "deletedAt": {"$in": [None, False, ""]},
        "$or": [
            {"transferTeamUserId": {"$in": partner_assignment_values}},
            {"transferTeamId": {"$in": partner_assignment_values}},
            {"assignedPartnerUserId": {"$in": partner_assignment_values}},
            {"assignedDeliveryPartnerId": {"$in": partner_assignment_values}},
        ],
    })
    if warehouse_transfer:
        current_status = str(warehouse_transfer.get("status") or "").strip().lower()
        if transfer_status == "collected_at_source":
            if current_status != "assigned":
                raise HTTPException(status_code=409, detail=f"Cannot confirm source collection from status {current_status}")
            # Source collection is an explicit delivery-partner operation.
            # GPS/location verification is intentionally not part of this
            # confirmation step; the partner confirms the physical handover.
            # Assignment ownership and the current status are still enforced.
            next_status, time_field = "collected_at_source", "sourceCollectedAt"
        elif transfer_status == "started":
            if current_status != "collected_at_source":
                raise HTTPException(status_code=409, detail=f"Cannot start warehouse transfer before source collection is confirmed (current status: {current_status})")
            next_status, time_field = "in_transit", "startedAt"
        else:
            if current_status != "in_transit":
                raise HTTPException(status_code=409, detail=f"Cannot confirm warehouse arrival from status {current_status}")
            next_status, time_field = "arrived_at_destination", "arrivedAtDestination"
        now = datetime.utcnow()
        updated = await warehouse_transfers.update_one(
            {"_id": warehouse_transfer["_id"], "status": current_status},
            {
                "$set": {
                    "status": next_status,
                    "transferStatus": (
                        "source_collection_confirmed" if transfer_status == "collected_at_source"
                        else "destination_warehouse_transfer_in_transit" if transfer_status == "started"
                        else "destination_warehouse_arrived_pending_receipt"
                    ),
                    time_field: now,
                    **({"sourceCollectionConfirmed": True, "sourceCollectedAt": now} if transfer_status == "collected_at_source" else {"transferStartedAt": now} if transfer_status == "started" else {"transferArrivedAtDestination": now}),
                    "updatedAt": now,
                },
                "$push": {"routeTimeline": {
                    "status": next_status,
                    "label": "Source collection confirmed" if transfer_status == "collected_at_source" else "Transfer started" if transfer_status == "started" else "Arrived at destination warehouse",
                    "recordedAt": now,
                    "recordedBy": str(current_user["_id"]),
                }},
            },
        )
        if not updated.modified_count:
            latest = await warehouse_transfers.find_one({"_id": warehouse_transfer["_id"]})
            if str((latest or {}).get("status") or "") != next_status:
                raise HTTPException(status_code=409, detail="Warehouse transfer status changed. Refresh and try again.")
        order_id = str(warehouse_transfer.get("orderId") or "")
        if ObjectId.is_valid(order_id):
            if transfer_status == "collected_at_source":
                await order_repository.update({"_id": ObjectId(order_id)}, {
                    "transferStatus": "source_collection_confirmed",
                    "warehouseFulfillmentStage": "source_collection_confirmed",
                    "sourceCollectionConfirmed": True,
                    "sourceCollectedAt": now,
                    "updatedAt": now,
                })
                outgoing_collection = MongoDB.get_collection("outgoing_stock")
                await outgoing_collection.update_many(
                    {"orderId": {"$in": [ObjectId(order_id), order_id]},
                     "warehouseId": {"$in": [warehouse_transfer.get("sourceWarehouseId"), str(warehouse_transfer.get("sourceWarehouseId"))]},
                     "deletedAt": {"$in": [None, False, ""]}},
                    {"$set": {"status": "collected_at_source", "transferStatus": "source_collection_confirmed",
                              "sourceCollectionConfirmed": True, "sourceCollectedAt": now, "updatedAt": now}},
                )
            elif transfer_status == "started":
                await order_repository.update({"_id": ObjectId(order_id)}, {
                    "transferStatus": "destination_warehouse_transfer_in_transit",
                    "warehouseFulfillmentStage": "destination_warehouse_transfer_in_transit",
                    "transferStartedAt": now,
                    "updatedAt": now,
                })
                outgoing_collection = MongoDB.get_collection("outgoing_stock")
                await outgoing_collection.update_many(
                    {"orderId": {"$in": [ObjectId(order_id), order_id]},
                     "warehouseId": {"$in": [warehouse_transfer.get("sourceWarehouseId"), str(warehouse_transfer.get("sourceWarehouseId"))]},
                     "deletedAt": {"$in": [None, False, ""]}},
                    {"$set": {"status": "in_transit", "transferStatus": "destination_warehouse_transfer_in_transit",
                              "dispatchedAt": now, "transferStartedAt": now, "updatedAt": now}},
                )
            else:
                await order_repository.update({"_id": ObjectId(order_id)}, {
                    "transferStatus": "destination_warehouse_arrived_pending_receipt",
                    "warehouseFulfillmentStage": "destination_warehouse_arrived_pending_receipt",
                    "transferArrivedAtDestination": now,
                    "updatedAt": now,
                })
                outgoing_collection = MongoDB.get_collection("outgoing_stock")
                await outgoing_collection.update_many(
                    {"orderId": {"$in": [ObjectId(order_id), order_id]},
                     "warehouseId": {"$in": [warehouse_transfer.get("sourceWarehouseId"), str(warehouse_transfer.get("sourceWarehouseId"))]},
                     "deletedAt": {"$in": [None, False, ""]}},
                    {"$set": {"status": "arrived_at_destination", "transferStatus": "destination_warehouse_arrived_pending_receipt",
                              "transferArrivedAtDestination": now, "updatedAt": now}},
                )
                # Create destination-side Incoming Stock records as soon as the
                # partner confirms physical arrival. This is idempotent and does
                # not mark the shipment received or stored.
                try:
                    await WarehouseService.create_warehouse_transfer_incoming(transfer_id)
                    # Synchronize every existing destination Incoming Stock row
                    # for this order. The transfer record and Incoming Stock are
                    # separate collections; changing only the transfer leaves
                    # legacy shipment rows incorrectly visible as In Transit.
                    incoming_collection = MongoDB.get_collection("incoming_stock")
                    destination_id = str(warehouse_transfer.get("destinationWarehouseId") or "")
                    if ObjectId.is_valid(destination_id):
                        await incoming_collection.update_many(
                            {
                                "warehouseId": {"$in": [ObjectId(destination_id), destination_id]},
                                "orderId": {"$in": [ObjectId(order_id), order_id]},
                                "deletedAt": {"$in": [None, False, ""]},
                                "status": {"$nin": [
                                    "received", "quality_check", "quality_passed",
                                    "ready_to_store", "stored", "approved", "rejected",
                                ]},
                            },
                            {"$set": {
                                "status": "arrived_at_destination",
                                "transferStatus": "destination_warehouse_arrived_pending_receipt",
                                "transferArrivedAtDestination": now,
                                "arrivedAtDestination": now,
                                "arrivedWarehouseAt": now,
                                "warehouseArrivalConfirmed": True,
                                "updatedAt": now,
                            }},
                        )
                except Exception:
                    logger.exception("Failed to materialize/synchronize destination Incoming Stock for transfer %s", transfer_id)
                    raise
                order = await order_repository.get_by_id(order_id)
                if order:
                    try:
                        await NotificationService.send_order_workflow_update(
                            order, stage="destination_warehouse_arrived_pending_receipt",
                            title=f"Order #{order.get('orderNumber') or order_id}: arrived at destination warehouse",
                            message="The transfer partner recorded arrival. Destination warehouse staff must confirm physical receipt before continuing.",
                            actor_role="delivery",
                        )
                    except Exception:
                        logger.exception("Unable to notify destination warehouse about warehouse transfer arrival")
        return {"success": True, "data": {"id": transfer_id, "status": next_status, "isWarehouseFulfillmentOrder": True},
                "message": "Warehouse transfer started" if transfer_status == "started" else "Arrival at destination recorded. Destination warehouse receipt is required."}

    legs = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
    profile_id_text = str(partner_profile.get("_id") or partner_profile.get("id") or "")
    partner_assignment_values = [ObjectId(str(current_user["_id"])), str(current_user["_id"])]
    if ObjectId.is_valid(profile_id_text):
        partner_assignment_values.extend([ObjectId(profile_id_text), profile_id_text])
    leg = await legs.find_one({
        "_id": ObjectId(transfer_id),
        "legType": "warehouse_to_destination_warehouse",
        "deletedAt": {"$in": [None, False, ""]},
        "$or": [
            {"assignedPartnerUserId": {"$in": partner_assignment_values}},
            {"assignedDeliveryPartnerId": {"$in": partner_assignment_values}},
            {"assignedTransferPartnerUserId": {"$in": partner_assignment_values}},
            {"assignedTransferPartnerId": {"$in": partner_assignment_values}},
        ],
    })
    # B2B transfers are stored on the original b2b_orders record. Support the
    # same existing Pickup Routes actions without requiring a separate transfer
    # leg to exist for this order.
    if not leg:
        # B2B logistics orders are persisted in b2b_orders, not the retail
        # orders collection. Match the same assignment fields as the transfer
        # list endpoint so Start Transfer works for both user and partner IDs.
        b2b_orders = MongoDB.get_collection("b2b_orders")
        user_id = str(current_user["_id"])
        user_oid = ObjectId(user_id)
        profile = await MongoDB.get_collection("delivery_partners").find_one({
            "$or": [{"userId": user_oid}, {"userId": user_id}, {"user_id": user_oid}, {"user_id": user_id}],
            "deletedAt": {"$in": [None, False, ""]},
        })
        assigned_values = [user_id, user_oid]
        if profile and ObjectId.is_valid(str(profile.get("_id") or "")):
            profile_id = ObjectId(str(profile["_id"]))
            assigned_values.extend([str(profile_id), profile_id])
        b2b = await b2b_orders.find_one({
            "_id": ObjectId(transfer_id),
            "status": "transfer_in_transit",
            "$or": [
                {"transferTeam": {"$in": assigned_values}},
                {"transferPartnerUserId": {"$in": assigned_values}},
                {"assignedTransferPartnerId": {"$in": assigned_values}},
            ],
            "$and": [{"$or": [{"deletedAt": None}, {"deletedAt": {"$exists": False}}, {"deletedAt": ""}]}],
        })
        if not b2b:
            raise HTTPException(status_code=404, detail="Assigned warehouse transfer not found")
        current = str(b2b.get("transferPartnerStatus") or "assigned")
        if transfer_status == "collected_at_source":
            if current != "assigned":
                raise HTTPException(status_code=409, detail=f"Cannot confirm source collection from status {current}")
            next_status, time_field = "collected_at_source", "sourceCollectedAt"
        elif transfer_status == "started":
            if current != "collected_at_source":
                raise HTTPException(status_code=409, detail=f"Cannot start B2B transfer before source collection is confirmed (current status: {current})")
            next_status, time_field = "in_transit", "transferPartnerStartedAt"
        else:
            if current != "in_transit":
                raise HTTPException(status_code=409, detail=f"Cannot confirm destination arrival from status {current}")
            next_status, time_field = "arrived_at_destination", "transferPartnerArrivedAtDestination"
        now = datetime.utcnow()
        # Older B2B orders do not have transferPartnerStatus persisted yet.
        # The UI intentionally treats a missing value as "assigned", so the
        # compare-and-set must accept missing/null as well as an explicit value.
        status_guard = (
            {"transferPartnerStatus": current}
            if b2b.get("transferPartnerStatus") is not None
            else {"$or": [
                {"transferPartnerStatus": {"$exists": False}},
                {"transferPartnerStatus": None},
                {"transferPartnerStatus": ""},
            ]}
        )
        result = await b2b_orders.update_one(
            {"$and": [
                {"_id": b2b["_id"], "status": "transfer_in_transit"},
                {"$or": [
                    {"transferTeam": {"$in": assigned_values}},
                    {"transferPartnerUserId": {"$in": assigned_values}},
                    {"assignedTransferPartnerId": {"$in": assigned_values}},
                ]},
                status_guard,
            ]},
            {"$set": {
                "transferPartnerStatus": next_status, time_field: now, "updatedAt": now,
                **({"sourceCollectionConfirmed": True, "sourceCollectedAt": now} if transfer_status == "collected_at_source" else {}),
            }},
        )
        if not result.modified_count:
            # Return the persisted state when another request already applied
            # this transition, rather than reporting a false conflict.
            latest = await b2b_orders.find_one({"_id": b2b["_id"]})
            latest_status = str((latest or {}).get("transferPartnerStatus") or "")
            if latest_status != next_status:
                raise HTTPException(status_code=409, detail=f"B2B transfer status could not be updated (current transfer status: {latest_status or 'assigned'}). Refresh and try again.")
        return {"success": True, "data": {"id": transfer_id, "status": next_status, "isB2BOrder": True}, "message": "B2B source collection confirmed" if transfer_status == "collected_at_source" else "B2B transfer started" if transfer_status == "started" else "B2B transfer arrival recorded. Destination warehouse receipt is required."}
        return {"success": True, "data": {"id": transfer_id, "status": next_status, "isB2BOrder": True}, "message": "B2B transfer started" if transfer_status == "started" else "B2B transfer arrival recorded. Destination warehouse receipt is required."}
    current = str(leg.get("status") or "").strip().lower()
    assigned_aliases = {
        "assigned", "partner_assigned", "destination_warehouse_transfer_assigned",
        "destination_warehouse_partner_assigned", "destination_warehouse_transfer_pending",
    }
    collected_aliases = {"collected_at_source", "source_collection_confirmed"}
    in_transit_aliases = {
        "in_transit", "started", "destination_warehouse_in_transit",
        "destination_warehouse_transfer_in_transit",
    }
    if transfer_status == "collected_at_source":
        if current not in assigned_aliases:
            raise HTTPException(status_code=409, detail=f"Cannot confirm source collection from status {current}")
        next_status, time_field, allowed_current = "collected_at_source", "sourceCollectedAt", assigned_aliases
    elif transfer_status == "started":
        if current not in collected_aliases:
            raise HTTPException(status_code=409, detail=f"Cannot start transfer before source collection is confirmed (current status: {current})")
        next_status, time_field, allowed_current = "in_transit", "startedAt", collected_aliases
    else:
        if current not in in_transit_aliases:
            raise HTTPException(status_code=409, detail=f"Cannot confirm destination arrival from status {current}")
        next_status, time_field, allowed_current = "arrived_at_destination", "arrivedAtDestination", in_transit_aliases
    now = datetime.utcnow()
    result = await legs.update_one(
        {
            "_id": leg["_id"],
            "status": {"$in": list(allowed_current)},
            "$or": [
                {"assignedPartnerUserId": {"$in": partner_assignment_values}},
                {"assignedDeliveryPartnerId": {"$in": partner_assignment_values}},
                {"assignedTransferPartnerUserId": {"$in": partner_assignment_values}},
                {"assignedTransferPartnerId": {"$in": partner_assignment_values}},
            ],
        },
        {"$set": {
            "status": next_status, time_field: now, "updatedAt": now,
            **({"sourceCollectionConfirmed": True, "sourceCollectedAt": now} if transfer_status == "collected_at_source" else {}),
        }},
    )
    if not result.modified_count:
        raise HTTPException(status_code=409, detail="Transfer status changed. Refresh and try again.")
    if transfer_status == "collected_at_source":
        order_id = str(leg.get("orderId") or "")
        if ObjectId.is_valid(order_id):
            await order_repository.update({"_id": ObjectId(order_id)}, {
                "transferStatus": "source_collection_confirmed",
                "warehouseFulfillmentStage": "source_collection_confirmed",
                "sourceCollectionConfirmed": True,
                "sourceCollectedAt": now,
                "updatedAt": now,
            })
            outgoing_collection = MongoDB.get_collection("outgoing_stock")
            await outgoing_collection.update_many(
                {"orderId": {"$in": [ObjectId(order_id), order_id]},
                 "warehouseId": {"$in": [leg.get("sourceWarehouseId"), str(leg.get("sourceWarehouseId"))]},
                 "deletedAt": {"$in": [None, False, ""]}},
                {"$set": {"status": "collected_at_source", "transferStatus": "source_collection_confirmed",
                          "sourceCollectionConfirmed": True, "sourceCollectedAt": now, "updatedAt": now}},
            )
    if transfer_status == "arrived_at_destination":
        order_id = str(leg.get("orderId") or "")
        if ObjectId.is_valid(order_id):
            await order_repository.update({"_id": ObjectId(order_id)}, {
                "transferStatus": "destination_warehouse_arrived_pending_receipt",
                "warehouseFulfillmentStage": "destination_warehouse_arrived_pending_receipt",
                "transferArrivedAtDestination": now,
                "updatedAt": now,
            })
            # Keep shipment recovery data in sync with the confirmed arrival.
            # Otherwise the GET recovery path can read an older in_transit
            # outgoing_stock row and regress this transfer back to Start Transfer.
            outgoing_collection = MongoDB.get_collection("outgoing_stock")
            await outgoing_collection.update_many(
                {"orderId": {"$in": [ObjectId(order_id), order_id]},
                 "warehouseId": {"$in": [leg.get("sourceWarehouseId"), str(leg.get("sourceWarehouseId"))]},
                 "deletedAt": {"$in": [None, False, ""]}},
                {"$set": {
                    "status": "arrived_at_destination",
                    "transferStatus": "destination_warehouse_arrived_pending_receipt",
                    "transferArrivedAtDestination": now,
                    "updatedAt": now,
                }},
            )
            # Farmer Fulfillment destination receipts are separate from the
            # transfer-leg and parent-order records. Update existing destination
            # Incoming Stock rows immediately so the warehouse sees Arrived.
            destination_id = str(leg.get("destinationWarehouseId") or "")
            if ObjectId.is_valid(destination_id):
                incoming_collection = MongoDB.get_collection("incoming_stock")
                await incoming_collection.update_many(
                    {
                        "warehouseId": {"$in": [ObjectId(destination_id), destination_id]},
                        "orderId": {"$in": [ObjectId(order_id), order_id]},
                        "deletedAt": {"$in": [None, False, ""]},
                        "status": {"$nin": [
                            "received", "quality_check", "quality_passed",
                            "ready_to_store", "stored", "approved", "rejected",
                        ]},
                    },
                    {"$set": {
                        "status": "arrived_at_destination",
                        "transferStatus": "destination_warehouse_arrived_pending_receipt",
                        "transferArrivedAtDestination": now,
                        "arrivedAtDestination": now,
                        "arrivedWarehouseAt": now,
                        "warehouseArrivalConfirmed": True,
                        "updatedAt": now,
                    }},
                )
            order = await order_repository.get_by_id(order_id)
            if order:
                try:
                    await NotificationService.send_order_workflow_update(
                        order, stage="destination_warehouse_arrived_pending_receipt",
                        title=f"Order #{order.get('orderNumber') or order_id}: arrived at destination warehouse",
                        message="The transfer partner recorded arrival. Destination warehouse staff must confirm physical receipt before sending the order to the local hub.",
                        actor_role="delivery",
                    )
                except Exception:
                    logger.exception("Unable to notify destination warehouse about arrival")
    return {"success": True, "data": {"id": transfer_id, "status": next_status}, "message": "Transfer started" if transfer_status == "started" else "Arrival at destination recorded. Warehouse receipt is required."}


@router.get("/me/farmer-fulfillment-hub-transfers")
async def get_my_farmer_fulfillment_hub_transfers(current_user: dict = Depends(get_current_user)):
    """List local-hub transfers assigned to this delivery partner."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can view assigned hub transfers")
    transfers_collection = MongoDB.get_collection("farmer_fulfillment_hub_transfers")
    user_oid = ObjectId(str(current_user["_id"]))
    partner_profile = await _get_or_create_partner(str(current_user["_id"]))
    profile_id = str(partner_profile.get("_id") or partner_profile.get("id") or "")
    assignment_values = [user_oid, str(current_user["_id"])]
    if ObjectId.is_valid(profile_id):
        assignment_values.extend([ObjectId(profile_id), profile_id])
    rows = await transfers_collection.find({
        "assignedPartnerUserId": user_oid,
        "deletedAt": None,
        "status": {"$in": ["assigned", "accepted", "pickup_started", "picked_up", "in_transit", "arrived_at_hub"]},
    }).sort("assignedAt", -1).to_list(length=200)

    # Same-district warehouse fulfillment assignments are saved in
    # warehouse_order_transfers, not farmer_fulfillment_hub_transfers.
    # Include those canonical Local Hub records in this same Delivery Partner
    # section so the assignment made by the warehouse is actually visible.
    warehouse_transfer_collection = MongoDB.get_collection("warehouse_order_transfers")
    canonical_rows = await warehouse_transfer_collection.find({
        "destinationFacilityType": "local_hub",
        "deletedAt": {"$in": [None, False, ""]},
        "status": {"$in": ["assigned", "in_transit", "arrived_at_destination"]},
        "$or": [
            {"transferTeamUserId": {"$in": assignment_values}},
            {"transferTeamId": {"$in": assignment_values}},
            {"assignedPartnerUserId": {"$in": assignment_values}},
            {"assignedDeliveryPartnerId": {"$in": assignment_values}},
        ],
    }).sort("assignedAt", -1).to_list(length=200)
    existing_ids = {str(row.get("_id")) for row in rows}
    for transfer in canonical_rows:
        if str(transfer.get("_id")) in existing_ids:
            continue
        raw_transfer_status = str(transfer.get("status") or "assigned").strip().lower()
        # Repair legacy rows incorrectly marked in transit by warehouse dispatch.
        # A partner must explicitly press Start Transfer, which persists startedAt.
        if raw_transfer_status == "in_transit" and not (
            transfer.get("startedAt") or transfer.get("transferStartedAt")
        ):
            await warehouse_transfer_collection.update_one(
                {"_id": transfer["_id"], "status": "in_transit"},
                {"$set": {"status": "assigned", "updatedAt": datetime.utcnow()}},
            )
            transfer["status"] = "assigned"
            raw_transfer_status = "assigned"
        normalized_status = {
            "arrived_at_destination": "arrived_at_hub",
        }.get(raw_transfer_status, raw_transfer_status)
        rows.append({
            **transfer,
            "localHubId": transfer.get("destinationWarehouseId"),
            "localHubName": transfer.get("localHubName") or transfer.get("destinationWarehouseName") or "Local Hub",
            "assignedPartnerUserId": transfer.get("transferTeamUserId") or transfer.get("assignedPartnerUserId"),
            "assignedDeliveryPartnerId": transfer.get("transferTeamId") or transfer.get("assignedDeliveryPartnerId"),
            "status": normalized_status,
            "isWarehouseFulfillmentOrder": True,
        })
        existing_ids.add(str(transfer.get("_id")))
    output = []
    hubs_collection = MongoDB.get_collection("warehouses")
    warehouses_collection = MongoDB.get_collection("warehouses")
    for row in rows:
        order_id = str(row.get("orderId") or "")
        order = await order_repository.get_by_id(order_id) if ObjectId.is_valid(order_id) else None
        hub_id = str(row.get("localHubId") or "")
        hub = await hubs_collection.find_one({"_id": ObjectId(hub_id), "deletedAt": None}) if ObjectId.is_valid(hub_id) else None
        warehouse_id = str(row.get("sourceWarehouseId") or "")
        source_warehouse = await warehouses_collection.find_one({"_id": ObjectId(warehouse_id), "deletedAt": None}) if ObjectId.is_valid(warehouse_id) else None
        row["orderNumber"] = (order or {}).get("orderNumber") or row.get("orderNumber") or order_id
        row["items"] = [
            {
                "productName": item.get("productName") or item.get("name") or item.get("title") or (item.get("product") or {}).get("name") or "Product",
                "quantity": item.get("quantity") or 0,
                "unit": item.get("unit") or item.get("unitName") or "kg",
            }
            for item in ((order or {}).get("items") or [])
        ]
        row["customerName"] = (order or {}).get("customerName") or (order or {}).get("buyerName") or ""
        row["sourceWarehouseName"] = row.get("sourceWarehouseName") or (source_warehouse or {}).get("name") or (source_warehouse or {}).get("warehouseName") or "Destination warehouse"
        row["sourceWarehouseAddress"] = (source_warehouse or {}).get("address") or (source_warehouse or {}).get("fullAddress") or ""
        row["localHubName"] = row.get("localHubName") or (hub or {}).get("name") or (hub or {}).get("hubName") or "Local Hub"
        row["localHubAddress"] = (hub or {}).get("address") or (hub or {}).get("fullAddress") or ""
        for key in ("_id", "orderId", "localHubId", "sourceWarehouseId", "destinationWarehouseId", "assignedDeliveryPartnerId", "assignedPartnerUserId"):
            if row.get(key) is not None:
                row[key] = str(row[key])
                if key == "_id":
                    row["id"] = row[key]
        output.append(row)
    return {"success": True, "data": {"transfers": output}}


@router.put("/me/farmer-fulfillment-hub-transfers/{transfer_id}/status")
async def update_my_farmer_fulfillment_hub_transfer_status(
    transfer_id: str,
    transfer_status: str = Query(..., alias="status", pattern="^(accepted|pickup_started|picked_up|started|in_transit|arrived_at_hub)$"),
    current_user: dict = Depends(get_current_user),
):
    """Pickup partner starts the warehouse-to-hub journey and confirms physical hub arrival."""
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can update hub transfers")
    if not ObjectId.is_valid(transfer_id):
        raise HTTPException(status_code=400, detail="Invalid transfer ID")
    user_oid = ObjectId(str(current_user["_id"]))
    partner_profile = await _get_or_create_partner(str(current_user["_id"]))
    profile_id = str(partner_profile.get("_id") or partner_profile.get("id") or "")
    assignment_values = [user_oid, str(current_user["_id"])]
    if ObjectId.is_valid(profile_id):
        assignment_values.extend([ObjectId(profile_id), profile_id])

    # Handle the canonical same-district warehouse Local Hub transfer record.
    # This is the collection written by the warehouse Assign Pickup Partner action.
    warehouse_transfer_collection = MongoDB.get_collection("warehouse_order_transfers")
    warehouse_transfer = await warehouse_transfer_collection.find_one({
        "_id": ObjectId(transfer_id),
        "destinationFacilityType": "local_hub",
        "deletedAt": {"$in": [None, False, ""]},
        "$or": [
            {"transferTeamUserId": {"$in": assignment_values}},
            {"transferTeamId": {"$in": assignment_values}},
            {"assignedPartnerUserId": {"$in": assignment_values}},
            {"assignedDeliveryPartnerId": {"$in": assignment_values}},
        ],
    })
    if warehouse_transfer:
        if warehouse_transfer.get("dispatchAuthorizationRequired") and not warehouse_transfer.get("dispatchAuthorizedAt"):
            raise HTTPException(status_code=409, detail="The source warehouse has not confirmed dispatch yet. Wait for the warehouse to press Confirm & Dispatch.")
        current = str(warehouse_transfer.get("status") or "").strip().lower()
        if transfer_status == "started":
            if current != "assigned":
                raise HTTPException(status_code=409, detail=f"Local Hub transfer cannot start from status {current}")
            next_status, time_field = "in_transit", "startedAt"
        elif transfer_status == "arrived_at_hub":
            if current != "in_transit":
                raise HTTPException(status_code=409, detail="The transfer must be in transit before Local Hub arrival can be confirmed")
            next_status, time_field = "arrived_at_destination", "arrivedAtDestination"
        else:
            raise HTTPException(status_code=422, detail="Use Start Transfer or Arrived at Local Hub for this warehouse transfer")
        now = datetime.utcnow()
        result = await warehouse_transfer_collection.update_one(
            {"_id": warehouse_transfer["_id"], "status": current},
            {"$set": { "status": next_status, time_field: now, "updatedAt": now },
             "$push": {"routeTimeline": {
                 "status": next_status,
                 "label": "Transfer started" if transfer_status == "started" else "Arrived at Local Hub",
                 "recordedAt": now,
                 "recordedBy": str(current_user["_id"]),
             }}},
        )
        if not result.modified_count:
            raise HTTPException(status_code=409, detail="Local Hub transfer status changed. Refresh and try again.")
        order_id = str(warehouse_transfer.get("orderId") or "")
        if ObjectId.is_valid(order_id):
            if transfer_status == "started":
                await order_repository.update({"_id": ObjectId(order_id)}, {
                    "transferStatus": "local_hub_transfer_in_transit",
                    "warehouseFulfillmentStage": "local_hub_transfer_in_transit",
                    "transferStartedAt": now,
                    "updatedAt": now,
                })
                await MongoDB.get_collection("outgoing_stock").update_many(
                    {"orderId": {"$in": [ObjectId(order_id), order_id]},
                     "warehouseId": {"$in": [warehouse_transfer.get("sourceWarehouseId"), str(warehouse_transfer.get("sourceWarehouseId"))]},
                     "deletedAt": {"$in": [None, False, ""]}},
                    {"$set": {"status": "in_transit", "transferStatus": "local_hub_transfer_in_transit",
                              "transferStartedAt": now, "updatedAt": now}},
                )
            else:
                await order_repository.update({"_id": ObjectId(order_id)}, {
                    "transferStatus": "hub_arrived_pending_receipt",
                    "warehouseFulfillmentStage": "hub_arrived_pending_receipt",
                    "transferArrivedAtDestination": now,
                    "updatedAt": now,
                })
                await MongoDB.get_collection("outgoing_stock").update_many(
                    {"orderId": {"$in": [ObjectId(order_id), order_id]},
                     "warehouseId": {"$in": [warehouse_transfer.get("sourceWarehouseId"), str(warehouse_transfer.get("sourceWarehouseId"))]},
                     "deletedAt": {"$in": [None, False, ""]}},
                    {"$set": {"status": "arrived_at_destination", "transferStatus": "hub_arrived_pending_receipt",
                              "transferArrivedAtDestination": now, "updatedAt": now}},
                )
                order = await order_repository.get_by_id(order_id)
                if order:
                    try:
                        await NotificationService.send_order_workflow_update(
                            order, stage="hub_arrived_pending_receipt",
                            title=f"Order #{order.get('orderNumber') or order_id}: arrived at local hub",
                            message="The transfer partner recorded arrival at the Local Hub. Hub staff must confirm physical receipt before final delivery can begin.",
                            actor_role="delivery",
                        )
                    except Exception:
                        logger.exception("Unable to notify Local Hub about warehouse transfer arrival")
        return {"success": True, "data": {"id": transfer_id, "status": next_status, "isWarehouseFulfillmentOrder": True},
                "message": "Transfer started" if transfer_status == "started" else "Arrival at Local Hub recorded. Hub staff must confirm receipt."}

    collection = MongoDB.get_collection("farmer_fulfillment_hub_transfers")
    transfer = await collection.find_one({
        "_id": ObjectId(transfer_id),
        "assignedPartnerUserId": user_oid,
        "deletedAt": None,
    })
    if not transfer:
        raise HTTPException(status_code=404, detail="Assigned local-hub transfer not found")
    current = str(transfer.get("status") or "")
    transitions = {
        "assigned": ("accepted", "acceptedAt"),
        "accepted": ("pickup_started", "pickupStartedAt"),
        "pickup_started": ("picked_up", "pickedUpAt"),
        "picked_up": ("in_transit", "startedAt"),
        # Backward compatibility for assignments created before the detailed
        # pickup lifecycle was introduced.
        "started": ("in_transit", "startedAt"),
        "in_transit": ("arrived_at_hub", "arrivedAtHubAt"),
    }
    now = datetime.utcnow()
    if current not in transitions:
        raise HTTPException(status_code=409, detail=f"Transfer cannot advance from status {current}")
    expected_status, time_field = transitions[current]
    if transfer_status not in (expected_status, "started" if current == "assigned" else expected_status):
        raise HTTPException(status_code=409, detail=f"Invalid transfer transition: {current} cannot become {transfer_status}")
    next_status = expected_status
    if transfer_status == "arrived_at_hub" and current != "in_transit":
        raise HTTPException(status_code=409, detail="The transfer must be in transit before hub arrival can be confirmed")
    if transfer_status == "started" and current == "assigned":
        # Preserve compatibility with older clients using the original start action.
        next_status = "in_transit"
        time_field = "startedAt"
    result = await collection.update_one(
        {"_id": transfer["_id"], "status": current, "assignedPartnerUserId": ObjectId(str(current_user["_id"]))},
        {"$set": {"status": next_status, time_field: now, "updatedAt": now}},
    )
    if not result.modified_count:
        raise HTTPException(status_code=409, detail="Transfer status changed. Refresh and try again.")
    if transfer_status == "arrived_at_hub":
        order_id = str(transfer.get("orderId") or "")
        if ObjectId.is_valid(order_id):
            await order_repository.update({"_id": ObjectId(order_id)}, {
                "transferStatus": "hub_arrived_pending_receipt",
                "updatedAt": now,
            })
            order = await order_repository.get_by_id(order_id)
            if order:
                try:
                    await NotificationService.send_order_workflow_update(
                        order,
                        stage="hub_arrived_pending_receipt",
                        title=f"Order #{order.get('orderNumber') or order_id}: arrived at local hub",
                        message="The pickup team recorded arrival at the local hub. Hub staff must confirm physical receipt before final delivery can begin.",
                        actor_role="delivery",
                    )
                except Exception:
                    logger.exception("Unable to notify warehouse about local-hub arrival")
    return {"success": True, "data": {"id": transfer_id, "status": next_status}, "message": {
        "accepted": "Transfer assignment accepted",
        "pickup_started": "Pickup started at the destination warehouse",
        "picked_up": "Order collection confirmed",
        "started": "Transfer started",
        "in_transit": "Transfer is in transit to the local hub",
        "arrived_at_hub": "Arrival at local hub recorded. The hub must confirm receipt.",
    }.get(transfer_status, "Transfer status updated")}

