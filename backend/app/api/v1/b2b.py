"""B2B marketplace - verified business buyers procure bulk produce from farmers.

The B2B flow is different from the customer marketplace:
    business needs produce -> publishes an RFQ -> farmers submit quotes ->
    business compares (with AI ranking) -> selects one or more farmers
    (split procurement) -> B2B order -> farmer prepares/dispatches ->
    business receives -> payment/settlement -> invoice + two-way rating.

Collections:
  - business_profiles:   buyer business profile
  - b2b_rfqs:            request for quote from a business buyer
  - b2b_offers:          farmer quote against an RFQ
  - b2b_orders:          accepted quote -> fulfillment order (one per farmer)
  - b2b_ratings:         two-way ratings after delivery
"""
import random
import re
from datetime import datetime, timezone, timedelta
from io import BytesIO
from typing import Any, Dict, List, Optional, Tuple
from fastapi import APIRouter, Depends, HTTPException, Query, Body
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from bson import ObjectId
import logging
import os
import httpx

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.api.v1.auth import get_current_user
from app.repositories.base_repository import BaseRepository
from app.repositories.user_repository import user_repository
from app.repositories.farmer_repository import farmer_repository
from app.repositories.product_repository import product_repository
from app.services.inventory_service import InventoryService
from app.services.payment_service import PaymentService
from app.services.order_service import geocode_address
from app.services.notification_service import NotificationService
from app.services.communication_service import communication_service, CommunicationError
from app.repositories.warehouse_pickup_team_repository import warehouse_pickup_team_repository
from app.repositories.warehouse_pickup_route_repository import warehouse_pickup_route_repository
from app.repositories.warehouse_collection_repository import warehouse_collection_repository
from app.services.warehouse_pickup_route_service import assign_route
from app.services.warehouse_service import WarehouseService
from app.services.warehouse_collection_service import (
    farmer_collection_district,
    normalize_collection_district,
    warehouse_collection_districts,
)
from app.schemas.notification import NotificationType, NotificationPriority
from app.services.bulk_order_service import haversine_km, _coords, _farmer_location
from app.database.mongodb import MongoDB

logger = logging.getLogger(__name__)
router = APIRouter()

profile_repo = BaseRepository("business_profiles")
rfq_repo = BaseRepository("b2b_rfqs")
offer_repo = BaseRepository("b2b_offers")
order_repo = BaseRepository("b2b_orders")
rating_repo = BaseRepository("b2b_ratings")
contract_repo = BaseRepository("b2b_supply_contracts")
farmer_profile_repo = BaseRepository("farmer_profiles")
warehouse_repo = BaseRepository("warehouses")
cooperative_contribution_repo = BaseRepository("cooperative_order_contributions")


async def _valid_b2b_business_order_owner(
    order: Dict[str, Any],
    cache: Optional[Dict[str, bool]] = None,
) -> bool:
    """Require a valid business buyer and an RFQ owned by that same buyer."""
    if not isinstance(order, dict):
        return False
    buyer_id = str(order.get("businessUserId") or "").strip()
    rfq_id = str(order.get("rfqId") or "").strip()
    if not ObjectId.is_valid(buyer_id) or not ObjectId.is_valid(rfq_id):
        return False
    cache_key = f"{rfq_id}:{buyer_id}"
    if cache is not None and cache_key in cache:
        return cache[cache_key]

    rfq = await rfq_repo.find_one({"_id": ObjectId(rfq_id)})
    valid = bool(rfq and str(rfq.get("businessUserId") or "") == buyer_id)
    if valid:
        order_profile_id = str(order.get("businessProfileId") or "").strip()
        rfq_profile_id = str(rfq.get("businessProfileId") or "").strip()
        if order_profile_id and rfq_profile_id and order_profile_id != rfq_profile_id:
            valid = False
    if cache is not None:
        cache[cache_key] = valid
    return valid

RFQ_OPEN = "open"
RFQ_AWARDED = "awarded"
RFQ_CLOSED = "closed"
RFQ_CANCELLED = "cancelled"
OFFER_PENDING = "pending"
OFFER_ACCEPTED = "accepted"
OFFER_DECLINED = "declined"

ORDER_CONFIRMED = "confirmed"
ORDER_PREPARING = "preparing"
ORDER_QUALITY_CHECK = "quality_check"
ORDER_DISPATCHED = "dispatched"
ORDER_IN_TRANSIT = "in_transit"
ORDER_DELIVERED = "delivered"
ORDER_COMPLETED = "completed"
ORDER_CANCELLED = "cancelled"
ORDER_READY_FOR_PICKUP = "ready_for_pickup"
ORDER_PICKED_UP = "picked_up"
ORDER_WAREHOUSE_RECEIVED = "warehouse_received"
ORDER_TRANSFER_IN_TRANSIT = "transfer_in_transit"
ORDER_DESTINATION_RECEIVED = "destination_warehouse_received"
ORDER_FLOW = [
    ORDER_CONFIRMED,
    ORDER_PREPARING,
    ORDER_QUALITY_CHECK,
    ORDER_READY_FOR_PICKUP,
    ORDER_PICKED_UP,
    ORDER_WAREHOUSE_RECEIVED,
    ORDER_IN_TRANSIT,
    ORDER_DELIVERED,
    ORDER_COMPLETED,
]
ACTIVE_ORDER_STATUSES = [ORDER_CONFIRMED, ORDER_PREPARING, ORDER_QUALITY_CHECK, ORDER_DISPATCHED, ORDER_IN_TRANSIT]

PAYMENT_PENDING = "pending"
PAYMENT_PAID = "paid"
PAYMENT_ADVANCE = "advance"


def _b2b_paid_amount(order: Dict[str, Any]) -> float:
    """Return the amount actually collected for a B2B order."""
    total = max(0.0, float(order.get("totalAmount") or order.get("total") or 0))
    status = str(order.get("paymentStatus") or PAYMENT_PENDING).lower()
    if status == PAYMENT_PAID:
        return total
    if order.get("paidAmount") is not None:
        return min(total, max(0.0, float(order.get("paidAmount") or 0)))
    if status == PAYMENT_ADVANCE:
        return min(total, max(0.0, float(order.get("advanceAmount") or 0)))
    return 0.0


def _b2b_amount_due(order: Dict[str, Any]) -> float:
    """Return the outstanding balance without trusting client-supplied values."""
    total = max(0.0, float(order.get("totalAmount") or order.get("total") or 0))
    return round(max(0.0, total - _b2b_paid_amount(order)), 2)


def _build_b2b_invoice_snapshot(
    order: Dict[str, Any],
    profile: Optional[Dict[str, Any]] = None,
    farmer: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build a stable procurement invoice view from the accepted B2B order.

    Final invoices are available only after the buyer confirms receipt. Pricing
    comes from the saved order totals, never from a fresh recalculation using
    current RFQ/quote values.
    """
    profile = profile or {}
    farmer = farmer or {}
    quantity = round(float(order.get("quantityKg") or 0), 2)
    rate = round(float(order.get("pricePerKg") or 0), 2)
    subtotal = round(float(
        order.get("productSubtotal")
        if order.get("productSubtotal") is not None
        else quantity * rate
    ), 2)
    delivery = round(float(order.get("deliveryCharge") or 0), 2)
    taxes = round(float(order.get("taxAmount") or 0), 2)
    other_charges = round(float(order.get("otherCharges") or 0), 2)
    calculated_total = round(subtotal + delivery + taxes + other_charges, 2)
    total = round(float(
        order.get("totalAmount")
        if order.get("totalAmount") is not None
        else calculated_total
    ), 2)
    paid = round(_b2b_paid_amount(order), 2)
    amount_due = round(max(0.0, total - paid), 2)
    order_number = order.get("orderNumber") or f"B2B-{str(order.get('_id') or '')[-6:]}"
    issued_at = order.get("invoiceIssuedAt") or order.get("completedAt") or order.get("updatedAt")
    delivery_address = order.get("deliveryAddress") or {}
    if not isinstance(delivery_address, dict):
        delivery_address = {"address": delivery_address}

    return {
        "orderId": str(order.get("_id") or ""),
        "invoiceNumber": order.get("invoiceNumber") or f"INV-{order_number}",
        "invoiceType": "B2B procurement invoice",
        "orderNumber": order_number,
        "issuedAt": issued_at,
        "invoiceIssuedAtEstimated": not bool(order.get("invoiceIssuedAt") or order.get("completedAt")),
        "buyer": {
            "name": profile.get("businessName") or profile.get("companyName") or "Business",
            "type": profile.get("businessType"),
            "gstin": profile.get("gstin"),
            "city": profile.get("city"),
            "address": profile.get("address"),
        },
        "seller": {
            "name": farmer.get("farmName") or "Farm",
            "phone": farmer.get("phone") or farmer.get("contactNumber"),
            "city": farmer.get("city") or farmer.get("district"),
            "gstin": farmer.get("gstin") or farmer.get("GSTIN"),
        },
        "items": [{
            "product": order.get("productName") or "Product",
            "quality": order.get("qualityGrade"),
            "quantityKg": quantity,
            "ratePerKg": rate,
            "amount": subtotal,
        }],
        "productName": order.get("productName"),
        "quantityKg": quantity,
        "qualityGrade": order.get("qualityGrade"),
        "subtotal": subtotal,
        "deliveryCharge": delivery,
        "taxRate": round(float(order.get("taxRate") or 0), 2),
        "taxes": taxes,
        "otherCharges": other_charges,
        "total": total,
        "paidAmount": paid,
        "amountDue": amount_due,
        "paymentStatus": order.get("paymentStatus") or PAYMENT_PENDING,
        "paymentMode": order.get("paymentMode"),
        "paymentTerms": order.get("paymentTerms"),
        "advanceAmount": round(float(order.get("advanceAmount") or 0), 2),
        "paymentTransactionId": order.get("paymentTransactionId"),
        "farmName": farmer.get("farmName") or "Farm",
        "farmerContact": farmer.get("phone") or farmer.get("contactNumber") or "",
        "farmerLocation": " · ".join(filter(None, [
            farmer.get("village") or farmer.get("addressLine1"),
            farmer.get("city") or farmer.get("district"),
        ])),
        "buyerName": profile.get("companyName") or profile.get("businessName") or "Business",
        "buyerContact": "",
        "buyerLocation": " · ".join(filter(None, [profile.get("city"), profile.get("state")])),
        "deliveryAddress": delivery_address,
        "deliveryCity": order.get("deliveryCity"),
        "deliveryState": order.get("deliveryState"),
        "deliveryMethod": order.get("deliveryMethod"),
        "status": order.get("status"),
        "notes": order.get("notes"),
        "recurring": bool(order.get("recurring")),
        "contractNumber": order.get("contractNumber"),
        "scheduledDeliveryDate": order.get("scheduledDeliveryDate"),
    }




DELIVERY_METHODS = ["farmer_delivery", "delivery_partner", "dedicated_transport", "buyer_pickup"]
VISIBILITY = ["nearby", "district", "state", "national"]
QUALITY_GRADES = ["Grade A", "Grade B", "Grade C", "Premium", "Organic", "Standard"]


async def _next_number(prefix: str, repo: BaseRepository) -> str:
    count = await repo.count({"deletedAt": None})
    return f"{prefix}-{count + 1 + random.randint(0, 9):05d}"


def _naive_utc(value: Any) -> Optional[datetime]:
    """Return a naive UTC datetime (as stored/compared everywhere in this module)."""
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _closing_in(deadline: Any) -> Optional[str]:
    deadline = _naive_utc(deadline)
    if not deadline:
        return None
    delta = deadline - datetime.utcnow()
    if delta.total_seconds() <= 0:
        return "Closed"
    hours = int(delta.total_seconds() // 3600)
    minutes = int((delta.total_seconds() % 3600) // 60)
    return f"{hours:02d}h {minutes:02d}m"


async def _maybe_close_rfq(rfq: Dict[str, Any]) -> None:
    """Auto-close RFQs whose deadline has passed."""
    if rfq.get("status") != RFQ_OPEN:
        return
    deadline = _naive_utc(rfq.get("deadline"))
    if deadline and deadline < datetime.utcnow():
        await rfq_repo.update({"_id": rfq["_id"]}, {
            "status": RFQ_CLOSED,
            "closedAt": datetime.utcnow(),
            "updatedAt": datetime.utcnow(),
        })
        rfq["status"] = RFQ_CLOSED


def _rfq_quantity(rfq: Dict[str, Any]) -> float:
    qty = rfq.get("quantityKg") if not rfq.get("recurring") else None
    if qty is None:
        qty = rfq.get("quantityPerWeekKg") or 0
    return float(qty)


def _rfq_product_lines(rfq: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return normalized product rows for both multi-product and legacy RFQs."""
    rows = rfq.get("products")
    if isinstance(rows, list) and rows:
        return [dict(row) for row in rows if isinstance(row, dict)]
    name = str(rfq.get("productName") or "").strip()
    if not name:
        return []
    return [{
        "productName": name,
        "category": rfq.get("category"),
        "quantityKg": rfq.get("quantityKg"),
        "quantityPerDeliveryKg": rfq.get("quantityPerWeekKg") if rfq.get("recurring") else None,
        "unit": "kg",
        "qualityGrade": rfq.get("qualityGrade"),
        "priceCeilingPerKg": rfq.get("priceCeilingPerKg"),
        "budgetMinPerKg": rfq.get("budgetMinPerKg"),
        "budgetMaxPerKg": rfq.get("budgetMaxPerKg"),
        "notes": None,
    }]


def _rfq_product_quantity(rfq: Dict[str, Any], line: Dict[str, Any]) -> float:
    if rfq.get("recurring"):
        return float(line.get("quantityPerDeliveryKg") or line.get("quantityKg") or 0)
    return float(line.get("quantityKg") or 0)


# Configurable B2B delivery pricing (INR). Override with backend environment variables.
B2B_DELIVERY_BASE_FEE = max(0.0, float(os.getenv("B2B_DELIVERY_BASE_FEE", "40")))
B2B_DELIVERY_RATE_PER_KM = max(0.0, float(os.getenv("B2B_DELIVERY_RATE_PER_KM", "8")))
B2B_DELIVERY_RATE_PER_KG = max(0.0, float(os.getenv("B2B_DELIVERY_RATE_PER_KG", "1.5")))


def _calculate_b2b_delivery_fee(distance_km: float, quantity_kg: float) -> float:
    """Distance + shipment-weight pricing, in INR, rounded to paise."""
    distance_component = max(0.0, distance_km) * B2B_DELIVERY_RATE_PER_KM
    weight_component = max(0.0, quantity_kg) * B2B_DELIVERY_RATE_PER_KG
    return round(B2B_DELIVERY_BASE_FEE + distance_component + weight_component, 2)


def _distance_km(farmer: Optional[Dict[str, Any]], rfq: Dict[str, Any]) -> Optional[float]:
    f_loc = _farmer_location(farmer or {})
    r_loc = _coords(rfq.get("deliveryLocation"))
    if f_loc and r_loc:
        return round(haversine_km(r_loc[1], r_loc[0], f_loc[1], f_loc[0]), 1)
    return None


def _location_coords_from_doc(doc: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    """Return validated (longitude, latitude), correcting legacy India lat/lng arrays."""
    country = str(doc.get("country") or doc.get("countryName") or "").strip().lower()
    state = str(doc.get("state") or doc.get("stateName") or "").strip().lower()
    district = str(doc.get("district") or doc.get("districtName") or "").strip().lower()
    is_india = country in {"india", "in"} or state in {
        "tamil nadu", "andhra pradesh", "telangana", "kerala", "karnataka",
        "maharashtra", "gujarat", "rajasthan", "madhya pradesh", "uttar pradesh",
        "bihar", "west bengal", "odisha", "punjab", "haryana", "assam",
    } or bool(district and doc.get("countryCode") == "IN")

    def normalize(lng: float, lat: float, is_geojson: bool = False) -> Tuple[float, float]:
        # GeoJSON Point is always [longitude, latitude]. Legacy non-GeoJSON
        # arrays are inconsistent across older records and may contain [lat, lng].
        # Infer the swap from the coordinate ranges as well as metadata: warehouse
        # documents often do not have country/state fields populated.
        normal_in_india = 6 <= lat <= 38.5 and 67 <= lng <= 99
        swapped_in_india = 6 <= lng <= 38.5 and 67 <= lat <= 99
        # GeoJSON mandates [longitude, latitude], but some legacy records were
        # saved as [latitude, longitude] even after being labelled Point. Prefer
        # the ordering that places the point inside India's geographic bounds.
        # This range-based check is country-neutral unless one ordering uniquely
        # matches the supported India bounds; all other countries retain the
        # documented coordinate order.
        if swapped_in_india and not normal_in_india:
            lng, lat = lat, lng
        # Reject invalid coordinates instead of letting a malformed pair generate
        # a plausible-looking but wildly incorrect OSRM distance.
        if not (-180 <= lng <= 180 and -90 <= lat <= 90):
            raise ValueError("Coordinates are outside valid longitude/latitude ranges")
        # (0, 0) is a common placeholder for missing warehouse GPS, not a
        # valid location for a farm or warehouse in India. Reject it so callers
        # recover coordinates from the district instead of routing to the Gulf
        # of Guinea and producing thousands of false kilometres.
        if abs(lng) < 0.0001 and abs(lat) < 0.0001:
            raise ValueError("Coordinates are missing (0, 0) placeholder")
        if is_india and not (67 <= lng <= 99 and 6 <= lat <= 38.5):
            # Reject out-of-region coordinates on Indian records; a later
            # district fallback is safer than a plausible-looking wrong route.
            raise ValueError("Coordinates are outside India's geographic bounds")
        return lng, lat

    for key in ("location", "farmLocation", "coordinates", "geoLocation"):
        value = doc.get(key)
        if isinstance(value, dict):
            coords = value.get("coordinates")
            if isinstance(coords, (list, tuple)) and len(coords) >= 2:
                try:
                    is_geojson = str(value.get("type") or "").lower() == "point"
                    return normalize(float(coords[0]), float(coords[1]), is_geojson)
                except (TypeError, ValueError):
                    continue
            lat = value.get("latitude", value.get("lat"))
            lng = value.get("longitude", value.get("lng", value.get("lon")))
            if lat is not None and lng is not None:
                try:
                    return normalize(float(lng), float(lat))
                except (TypeError, ValueError):
                    continue
        if isinstance(value, (list, tuple)) and len(value) >= 2:
            try:
                return normalize(float(value[0]), float(value[1]))
            except (TypeError, ValueError):
                continue
    lat = doc.get("latitude", doc.get("lat"))
    lng = doc.get("longitude", doc.get("lng", doc.get("lon")))
    if lat is not None and lng is not None:
        try:
            return normalize(float(lng), float(lat))
        except (TypeError, ValueError):
            return None
    return None


async def _road_distance_km_between(
    start: Tuple[float, float], end: Tuple[float, float]
) -> Optional[float]:
    """Return actual driving-road distance from OSRM, or None when unavailable."""
    try:
        url = (
            "https://router.project-osrm.org/route/v1/driving/"
            f"{start[0]},{start[1]};{end[0]},{end[1]}"
        )
        async with httpx.AsyncClient(timeout=8.0) as client:
            response = await client.get(url, params={"overview": "false"})
            response.raise_for_status()
            routes = response.json().get("routes") or []
            if not routes or routes[0].get("distance") is None:
                return None
            return round(float(routes[0]["distance"]) / 1000.0, 1)
    except Exception as exc:
        logger.warning("B2B road distance lookup failed; using validated straight-line distance: %s", exc)
        return None

# Approximate district/city-centre coordinates used only when registered warehouse
# GPS and the external geocoder are unavailable. Tuple format is (longitude, latitude).
# These are planning fallbacks, not exact warehouse pins.
_TN_DISTRICT_CENTRE_COORDS: Dict[str, Tuple[float, float]] = {
    "trichy": (78.7047, 10.7905),
    "trichirapalli": (78.7047, 10.7905),
    "tiruchirapalli": (78.7047, 10.7905),
    "tiruchirappalli": (78.7047, 10.7905),
    "thiruchirapalli": (78.7047, 10.7905),
    "thiruchirappalli": (78.7047, 10.7905),
    "perambalur": (78.8801, 11.2342),
}

def _fallback_tamil_nadu_district_coords(district: str) -> Optional[Tuple[float, float]]:
    token = re.sub(r"[^a-z0-9]", "", (district or "").lower())
    return _TN_DISTRICT_CENTRE_COORDS.get(token)

async def _geocode_indian_district(district: str) -> Optional[Tuple[float, float]]:
    """Resolve a Tamil Nadu district to (longitude, latitude) as a recovery path."""
    if not district or not district.strip():
        return None
    try:
        async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": "AgriConnect-B2B-routing/1.0"}) as client:
            response = await client.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": district.strip() + ", Tamil Nadu, India", "format": "jsonv2", "limit": 1, "countrycodes": "in"},
            )
            response.raise_for_status()
            results = response.json()
            if not results:
                return None
            lat, lon = float(results[0]["lat"]), float(results[0]["lon"])
            if not (6 <= lat <= 14.5 and 76 <= lon <= 81.5):
                return None
            return lon, lat
    except Exception as exc:
        logger.warning("B2B district geocoding failed for %s: %s", district, exc)
        return None

def _b2b_location_district_candidates(doc: Optional[Dict[str, Any]]) -> List[str]:
    """Collect district/city labels from legacy farmer and RFQ address shapes."""
    if not isinstance(doc, dict):
        return []
    values: List[str] = []
    for key in ("district", "districtName", "city", "town", "village", "taluk", "addressLine", "address", "formattedAddress", "farmAddress", "farmerAddress", "businessAddress"):
        value = doc.get(key)
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    for key in ("location", "farmLocation", "farmerLocation", "farmAddress", "farmerAddress", "deliveryLocation", "businessAddress", "addressDetails", "businessInfo", "profile", "farm", "farmDetails"):
        value = doc.get(key)
        if isinstance(value, dict):
            values.extend(_b2b_location_district_candidates(value))
        elif isinstance(value, str) and value.strip():
            values.append(value.strip())
    return values


async def _recover_b2b_location_coords(doc: Optional[Dict[str, Any]]) -> Optional[Tuple[float, float]]:
    """Use a district/city-centre fallback only when precise GPS is absent."""
    coords = _location_coords_from_doc(doc or {})
    if coords:
        return coords
    for label in _b2b_location_district_candidates(doc):
        # Prefer a known Tamil Nadu district-centre mapping, then a validated
        # geocoder result. Never fabricate coordinates from an arbitrary address.
        coords = _fallback_tamil_nadu_district_coords(label)
        if not coords:
            coords = await _geocode_indian_district(label)
        if coords:
            return coords
    return None


async def _warehouse_route_for_b2b(
    farmer: Optional[Dict[str, Any]], rfq: Dict[str, Any]
) -> Dict[str, Any]:
    """Select nearest active source/destination warehouses and price each route leg."""
    farm_coords = await _recover_b2b_location_coords(farmer or {})
    buyer_doc = dict(rfq)
    if isinstance(rfq.get("deliveryLocation"), dict):
        buyer_doc["location"] = rfq.get("deliveryLocation")
    # Older RFQs may not carry GPS/district on deliveryLocation; recover the
    # buyer's registered address from their business profile before failing.
    if rfq.get("businessProfileId"):
        try:
            profile_id = rfq.get("businessProfileId")
            if not isinstance(profile_id, ObjectId):
                profile_id = ObjectId(str(profile_id))
            buyer_profile = await profile_repo.find_one({"_id": profile_id})
            if buyer_profile:
                buyer_doc["businessInfo"] = buyer_profile
                for key in ("district", "districtName", "city", "town", "state", "country", "address", "location", "coordinates", "latitude", "longitude", "lat", "lng"):
                    if buyer_doc.get(key) in (None, "", {}):
                        if buyer_profile.get(key) not in (None, "", {}):
                            buyer_doc[key] = buyer_profile[key]
        except Exception as exc:
            logger.warning("Could not recover B2B buyer profile location for routing: %s", exc)
    farm_coords = farm_coords or await _recover_b2b_location_coords(farmer or {})
    buyer_coords = await _recover_b2b_location_coords(buyer_doc)
    if not farm_coords or not buyer_coords:
        missing = "farm" if not farm_coords else "business"
        return {"available": False, "reason": f"{missing.capitalize()} coordinates and a recognized district/city fallback are missing."}

    warehouses = await warehouse_repo.find_many({"deletedAt": None}, limit=500)
    candidates = []
    for warehouse in warehouses:
        status = str(warehouse.get("status") or warehouse.get("operationalStatus") or "active").lower()
        if status not in ("active", "operational", "enabled", "open"):
            continue
        coords = _location_coords_from_doc(warehouse)
        if not coords:
            continue
        candidates.append((warehouse, coords))
    if not candidates:
        return {"available": False, "reason": "No active warehouse with valid coordinates is configured."}

    source = min(candidates, key=lambda row: haversine_km(farm_coords[1], farm_coords[0], row[1][1], row[1][0]))
    destination = min(candidates, key=lambda row: haversine_km(buyer_coords[1], buyer_coords[0], row[1][1], row[1][0]))
    source_doc, source_coords = source
    destination_doc, destination_coords = destination

    farm_to_source = round(haversine_km(farm_coords[1], farm_coords[0], source_coords[1], source_coords[0]), 2)
    source_to_destination = round(haversine_km(source_coords[1], source_coords[0], destination_coords[1], destination_coords[0]), 2)
    destination_to_buyer = round(haversine_km(destination_coords[1], destination_coords[0], buyer_coords[1], buyer_coords[0]), 2)
    # Do not charge a warehouse-to-warehouse leg when both route endpoints select the same warehouse.
    if str(source_doc.get("_id")) == str(destination_doc.get("_id")):
        source_to_destination = 0.0
    return {
        "available": True,
        "sourceWarehouseId": str(source_doc.get("_id")),
        "sourceWarehouseName": source_doc.get("name") or source_doc.get("warehouseName") or source_doc.get("code") or "Source Warehouse",
        "destinationWarehouseId": str(destination_doc.get("_id")),
        "destinationWarehouseName": destination_doc.get("name") or destination_doc.get("warehouseName") or destination_doc.get("code") or "Destination Warehouse",
        "farmToSourceKm": farm_to_source,
        "warehouseTransferKm": source_to_destination,
        "destinationToBuyerKm": destination_to_buyer,
    }


def _calculate_warehouse_delivery_fee(route: Dict[str, Any], quantity_kg: float) -> Dict[str, Any]:
    """Price the three warehouse-based legs using configurable INR rates."""
    pickup = round(route["farmToSourceKm"] * B2B_DELIVERY_RATE_PER_KM, 2)
    transfer = round(route["warehouseTransferKm"] * B2B_DELIVERY_RATE_PER_KM, 2)
    final_delivery = round(route["destinationToBuyerKm"] * B2B_DELIVERY_RATE_PER_KM, 2)
    weight = round(max(0.0, quantity_kg) * B2B_DELIVERY_RATE_PER_KG, 2)
    handling = B2B_DELIVERY_BASE_FEE
    total = round(pickup + transfer + final_delivery + weight + handling, 2)
    return {
        "farmPickupFee": pickup,
        "warehouseTransferFee": transfer,
        "finalDeliveryFee": final_delivery,
        "weightCharge": weight,
        "handlingFee": handling,
        "total": total,
    }


def _visibility_match(
    rfq: Dict[str, Any],
    farmer: Dict[str, Any],
    distance_km: Optional[float],
    region_sources: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """Apply the business-selected RFQ audience using the farmer's saved location.

    Farmer profiles historically store farmAddress/city rather than always
    storing state and district at the profile root. Include saved product
    location metadata and nested address fields so State/District RFQs are not
    hidden simply because the profile uses the older address-only shape.
    Nearby remains coordinate-and-distance based; unknown locations never
    widen a restricted RFQ to every farmer.
    """
    visibility = str(rfq.get("visibility") or "state").strip().lower()
    if visibility == "national":
        return True

    def key(value: Any) -> str:
        return re.sub(r"[^a-z0-9]", "", str(value or "").strip().lower())

    sources = [item for item in (region_sources or []) if isinstance(item, dict)]
    if isinstance(farmer, dict):
        sources.insert(0, farmer)

    def collect_values(field_names: set[str]) -> List[str]:
        values: List[str] = []
        nested_fields = {
            "location", "farmLocation", "addressDetails", "farmAddressDetails",
            "address", "farmAddress",
        }
        nested_value_fields = {
            "state", "stateName", "district", "districtName", "city", "town",
            "village", "suburb", "county", "state_district", "taluk",
            "address", "formattedAddress", "displayName", "name",
        }
        for source in sources:
            for field in field_names:
                value = source.get(field)
                if isinstance(value, str) and value.strip():
                    values.append(value.strip())
            for container_name in nested_fields:
                nested = source.get(container_name)
                if isinstance(nested, str) and nested.strip() and container_name in ("address", "farmAddress"):
                    values.append(nested.strip())
                elif isinstance(nested, dict):
                    for nested_name in nested_value_fields:
                        nested_value = nested.get(nested_name)
                        if isinstance(nested_value, str) and nested_value.strip():
                            values.append(nested_value.strip())
        return values

    def matches_target(target: Any, direct_values: List[str], address_values: List[str]) -> bool:
        target_key = key(target)
        if not target_key:
            return False
        if any(key(value) == target_key for value in direct_values):
            return True
        # farmAddress values commonly look like "Village, District, State, India".
        # Normalize punctuation/spacing but require the complete target token.
        return len(target_key) >= 4 and any(target_key in key(value) for value in address_values)

    if visibility == "nearby":
        # Do not substitute same-city or missing-coordinate guesses for a
        # measured distance. If we cannot establish distance, do not expose it.
        return distance_km is not None and distance_km <= 50

    address_values = collect_values({
        "farmAddress", "address", "formattedAddress", "addressLine",
        "farmVillage", "farmTaluk", "city", "village", "town",
    })
    if visibility == "district":
        farmer_districts = collect_values({"district", "districtName", "farmDistrict"})
        return matches_target(rfq.get("deliveryDistrict"), farmer_districts, address_values)

    farmer_states = collect_values({"state", "stateName", "farmState"})
    target_state = rfq.get("deliveryState")
    if visibility == "state":
        return matches_target(target_state, farmer_states, address_values)

    # Unknown legacy visibility values remain state-scoped, not global.
    return matches_target(target_state, farmer_states, address_values)


async def _farmer_can_supply(farmer_user_id: str, product_name: str) -> Dict[str, Any]:
    """Best available stock a farmer holds for a product name (fuzzy match)."""
    name_key = (product_name or "").strip().lower()
    products = await product_repository.get_by_farmer(farmer_user_id, limit=500)
    best: Optional[Dict[str, Any]] = None
    for p in products:
        k = (p.get("name") or "").strip().lower()
        if k == name_key or (name_key and (name_key in k or k in name_key)):
            stock = await InventoryService.get_available_stock(str(p["_id"]))
            if best is None or stock > best["availableKg"]:
                best = {
                    "productId": str(p["_id"]),
                    "availableKg": stock,
                    "pricePerKg": float(p.get("bulkPrice") or p.get("price") or 0),
                }
    return {
        "canSupply": best is not None,
        "availableKg": best["availableKg"] if best else 0,
        "pricePerKg": best["pricePerKg"] if best else 0,
    }



async def _live_offer_available_quantity(offer: Dict[str, Any], product_name: str) -> float:
    """Return the live available stock behind a quote, not its stale quoted quantity.

    Normal offers carry supplyAllocations with product IDs. Read inventory for
    each allocated product so reserved/sold stock is respected. Legacy offers
    without allocations fall back to the farmer's current product inventory.
    """
    allocations = offer.get("supplyAllocations")
    if isinstance(allocations, list) and allocations:
        total = 0.0
        seen = set()
        for allocation in allocations:
            if not isinstance(allocation, dict):
                continue
            farmer_id = str(allocation.get("farmerId") or offer.get("farmerId") or "").strip()
            product_id = str(allocation.get("productId") or "").strip()
            key = (farmer_id, product_id)
            if not product_id or key in seen or not ObjectId.is_valid(product_id):
                continue
            seen.add(key)
            product = await product_repository.find_one({
                "_id": ObjectId(product_id),
                "deletedAt": None,
                "isActive": {"$ne": False},
            })
            if not product:
                continue
            # Never count another farmer's product merely because a legacy
            # allocation contains its product ID.
            if farmer_id and str(product.get("farmerId") or "") != farmer_id:
                continue
            current_stock = await InventoryService.get_available_stock(product_id)
            total += max(0.0, float(current_stock or 0))
        # Some older quotes contain stale or incomplete allocation product IDs.
        # If none of those allocations resolve to usable stock, fall through to
        # the farmer's current active products for the same crop instead of
        # incorrectly reporting zero merely because the quote allocation is stale.
        if total > 0:
            return round(total, 2)

    farmer_id = str(offer.get("farmerId") or "").strip()
    if not farmer_id:
        return 0.0
    supply = await _farmer_can_supply(farmer_id, product_name)
    return round(max(0.0, float(supply.get("availableKg") or 0)), 2)


async def _cooperative_context(user_id: str) -> Optional[Dict[str, Any]]:
    coop_repo = BaseRepository("cooperatives")
    member_repo = BaseRepository("cooperative_members")
    membership = await member_repo.find_one({"userId": ObjectId(user_id), "role": "manager", "status": "active", "deletedAt": None})
    if not membership:
        return None
    return await coop_repo.find_one({"_id": membership.get("cooperativeId"), "status": "active", "deletedAt": None})


async def _cooperative_can_supply(coop_id: ObjectId, product_name: str) -> Dict[str, Any]:
    """Read only quantities explicitly contributed to this cooperative inventory."""
    member_repo = BaseRepository("cooperative_members")
    inventory_repo = BaseRepository("cooperative_inventory")
    members = await member_repo.find_many({"cooperativeId": coop_id, "status": "active", "deletedAt": None}, limit=500)
    member_ids = {str(x.get("userId")) for x in members if x.get("userId")}
    name_key = (product_name or "").strip().lower()
    inventory_rows = await inventory_repo.find_many({"cooperativeId": coop_id, "status": "active", "deletedAt": None}, limit=5000)
    rows = []
    total = 0.0
    for item in inventory_rows:
        farmer_id = str(item.get("farmerId") or "")
        product_name_key = str(item.get("productName") or "").strip().lower()
        if farmer_id not in member_ids or not name_key or not (product_name_key == name_key or name_key in product_name_key or product_name_key in name_key):
            continue
        available = max(0.0, float(item.get("availableQuantityKg") or 0) - float(item.get("reservedQuantityKg") or 0))
        if available <= 0:
            continue
        rows.append({"farmerId": farmer_id, "productId": str(item.get("productId")), "productName": item.get("productName"), "availableKg": available, "pricePerKg": float(item.get("pricePerKg") or 0), "qualityGrade": item.get("qualityGrade") or "Standard"})
        total += available
    return {"canSupply": total > 0, "availableKg": round(total, 2), "rows": rows}


def _build_cooperative_allocations(rows: List[Dict[str, Any]], quantity: float) -> List[Dict[str, Any]]:
    remaining = float(quantity)
    allocations = []
    for row in sorted(rows, key=lambda x: -float(x.get("availableKg") or 0)):
        if remaining <= 0:
            break
        take = min(remaining, float(row.get("availableKg") or 0))
        if take > 0:
            allocations.append({"farmerId": row["farmerId"], "productId": row["productId"], "productName": row.get("productName"), "quantityKg": round(take, 2), "pricePerKg": float(row.get("pricePerKg") or 0), "qualityGrade": row.get("qualityGrade") or "Standard"})
            remaining -= take
    return allocations if remaining <= 0.001 else []

async def _enrich_business_info(rfq: Dict[str, Any]) -> None:
    if not rfq.get("businessProfileId"):
        rfq["businessInfo"] = {}
        return
    profile = await profile_repo.find_one({"_id": rfq.get("businessProfileId")})
    rfq["businessInfo"] = {
        "businessName": (profile or {}).get("businessName"),
        "businessType": (profile or {}).get("businessType"),
        "city": (profile or {}).get("city"),
        "state": (profile or {}).get("state"),
        "isVerified": bool((profile or {}).get("isVerified")),
    }


async def _stringify_rfq(rfq: Dict[str, Any]) -> Dict[str, Any]:
    rfq["id"] = str(rfq["_id"])
    rfq["businessUserId"] = str(rfq.get("businessUserId"))
    if rfq.get("businessProfileId"):
        rfq["businessProfileId"] = str(rfq["businessProfileId"])
    # These linkage fields are stored as ObjectIds by replacement sourcing but
    # are exposed to the farmer quote page as JSON-safe identifiers.
    if rfq.get("replacementSourcingContractId"):
        rfq["replacementSourcingContractId"] = str(rfq["replacementSourcingContractId"])
    if rfq.get("replacementSourcingRequestedBy"):
        rfq["replacementSourcingRequestedBy"] = str(rfq["replacementSourcingRequestedBy"])
    await _enrich_business_info(rfq)
    offer_count_filter = {"rfqId": rfq["_id"], "deletedAt": None}
    if not (rfq.get("recurring") and rfq.get("replacementSourcingOpen")):
        offer_count_filter["status"] = {"$ne": OFFER_DECLINED}
    rfq["offerCount"] = await offer_repo.count(offer_count_filter)
    product_lines = _rfq_product_lines(rfq)
    accepted_by_product = dict(rfq.get("acceptedProductQuantities") or {})
    if product_lines:
        serialized_products = []
        total_required = 0.0
        total_accepted = 0.0
        for index, line in enumerate(product_lines):
            required = _rfq_product_quantity(rfq, line)
            accepted = float(accepted_by_product.get(str(index), 0) or 0)
            if not accepted_by_product and len(product_lines) == 1:
                accepted = float(rfq.get("acceptedQuantityKg") or 0)
            remaining = max(0.0, required - accepted)
            total_required += required
            total_accepted += min(required, accepted)
            serialized_products.append({
                **line,
                "productIndex": index,
                "totalQuantityKg": round(required, 2),
                "acceptedQuantityKg": round(min(required, accepted), 2),
                "remainingQuantityKg": round(remaining, 2),
            })
        rfq["products"] = serialized_products
        rfq["totalQuantityKg"] = round(total_required, 2)
        rfq["acceptedQuantityKg"] = round(total_accepted, 2)
        rfq["remainingQuantityKg"] = round(max(0.0, total_required - total_accepted), 2)
    else:
        rfq["remainingQuantityKg"] = round(max(0.0, _rfq_quantity(rfq) - float(rfq.get("acceptedQuantityKg") or 0)), 2)
    rfq["closingIn"] = _closing_in(rfq.get("deadline"))
    # Mongo stores UTC datetimes as naive values. Expose an explicit Z suffix so
    # browsers never interpret the UTC timestamp as the viewer's local timezone.
    raw_deadline = rfq.get("deadline")
    if isinstance(raw_deadline, datetime):
        utc_deadline = raw_deadline.replace(tzinfo=timezone.utc) if raw_deadline.tzinfo is None else raw_deadline.astimezone(timezone.utc)
        rfq["deadline"] = utc_deadline.isoformat().replace("+00:00", "Z")
    if rfq.get("rfqNumber") is None:
        rfq["rfqNumber"] = f"RFQ-{str(rfq['_id'])[-6:]}"
    return rfq


def _b2b_order_has_passed_quality_check(order: Dict[str, Any]) -> bool:
    if str(order.get("qualityCheck") or "").strip().lower() == "passed":
        return True
    for event in order.get("statusHistory") or []:
        if not isinstance(event, dict) or str(event.get("status") or "").lower() != ORDER_QUALITY_CHECK:
            continue
        result = str(event.get("qualityCheck") or event.get("result") or "").strip().lower()
        if result == "passed":
            return True
        details = str(event.get("details") or "").casefold()
        if "failed" in details or "not passed" in details or "did not pass" in details:
            continue
        if re.search(r"\bpassed\b", details):
            return True
    return False


def _reconcile_legacy_one_off_ready_order(order: Dict[str, Any], *, now: Optional[datetime] = None) -> bool:
    """Restore a legacy one-off order to the latest stage supported by evidence.

    Earlier versions could create a one-off order as ready_for_pickup without a
    successful quality check. Do not roll back recurring contract occurrences,
    replacement supply orders, or orders already assigned/collected by pickup.
    For a one-off order with no successful quality evidence, recover the last
    legitimate farmer stage from the recorded quality result, packed quantity,
    and existing activity history.
    """
    if str(order.get("status") or "") != ORDER_READY_FOR_PICKUP:
        return False
    if order.get("contractId") or order.get("scheduledDeliveryDate") or order.get("isReplacementSupply"):
        return False
    if _b2b_order_has_passed_quality_check(order):
        order["qualityCheck"] = "passed"
        return False
    if any(order.get(key) for key in (
        "pickupTeam", "pickupAssignedAt", "pickupAssignment",
        "pickedUpAt", "warehouseReceivedAt",
        "warehouseCollectionStatus", "warehouseFulfillmentStage",
        "destinationReceivedAt", "deliveredAt", "completedAt", "cancelledAt",
    )) or any(
        isinstance(event, dict)
        and str(event.get("eventType") or "").strip().lower().startswith(("collection_", "pickup_"))
        for event in (order.get("statusHistory") or [])
    ):
        return False
    if any(
        isinstance(event, dict)
        and str(event.get("status") or "").lower() in {
            ORDER_PICKED_UP,
            ORDER_WAREHOUSE_RECEIVED,
            ORDER_TRANSFER_IN_TRANSIT,
            ORDER_DESTINATION_RECEIVED,
            ORDER_IN_TRANSIT,
            ORDER_DELIVERED,
            ORDER_COMPLETED,
        }
        for event in (order.get("statusHistory") or [])
    ):
        # Do not rewind an order whose later pickup/warehouse/delivery stage is
        # present in its audit history, even if older status fields are stale.
        return False

    event_time = now or datetime.utcnow()
    created_at = order.get("createdAt") or order.get("startedAt") or event_time
    previous_history = list(order.get("statusHistory") or [])

    # Remove the earlier compatibility patch's synthetic "created directly at
    # ready for pickup" event. It described the bad stage, not a real action.
    history = [
        event for event in previous_history
        if not (
            isinstance(event, dict)
            and event.get("action") == "order_created"
            and (
                event.get("isDerived") is True
                or (
                    str(event.get("status") or "") == ORDER_READY_FOR_PICKUP
                    and "created in the Ready for Pickup stage" in str(event.get("details") or "")
                )
            )
        )
    ]

    # Decide the furthest stage supported by real evidence. A failed/pending
    # quality inspection belongs at quality_check; a prior preparation event
    # or recorded packed quantity belongs at preparing; otherwise it is confirmed.
    has_quality_event = any(
        isinstance(event, dict) and str(event.get("status") or "").lower() == ORDER_QUALITY_CHECK
        for event in history
    )
    has_preparing_event = any(
        isinstance(event, dict) and str(event.get("status") or "").lower() == ORDER_PREPARING
        for event in history
    )
    quality_value = str(order.get("qualityCheck") or "").strip().lower()
    packed_quantity = float(order.get("packedQuantityKg") or 0)
    if has_quality_event or quality_value == "failed" or packed_quantity > 0:
        corrected_status = ORDER_QUALITY_CHECK
    elif has_preparing_event:
        corrected_status = ORDER_PREPARING
    else:
        corrected_status = ORDER_CONFIRMED

    if not history or not any(
        isinstance(event, dict)
        and (event.get("action") == "order_created" or str(event.get("status") or "") == ORDER_CONFIRMED)
        for event in history
    ):
        history.insert(0, {
            "status": ORDER_CONFIRMED,
            "previousStatus": None,
            "action": "order_created",
            "actorRole": "system",
            "actorId": "",
            "details": "Business accepted the farmer quote. The order entered the farmer preparation workflow.",
            "timestamp": created_at,
        })

    history.append({
        "status": corrected_status,
        "previousStatus": ORDER_READY_FOR_PICKUP,
        "action": corrected_status,
        "actorRole": "system",
        "actorId": "",
        "details": (
            f"Stage corrected from Ready for Pickup to {corrected_status.replace('_', ' ').title()} "
            "because no successful farmer quality-check approval was recorded. "
            "Complete the remaining farmer preparation and quality steps before pickup."
        ),
        "timestamp": event_time,
    })
    order.update({
        "status": corrected_status,
        "qualityCheck": "failed" if quality_value == "failed" else "pending",
        "statusHistory": history,
        "updatedAt": event_time,
    })
    return True


def _is_primary_recurring_occurrence(order: Dict[str, Any], contract: Dict[str, Any]) -> bool:
    """Whether this order is the original contracted farmer's scheduled occurrence."""
    return bool(
        order.get("contractId")
        and order.get("scheduledDeliveryDate")
        and not order.get("isReplacementSupply")
        and str(order.get("farmerId") or "") == str(contract.get("farmerId") or "")
    )


def _build_recurring_ready_history(
    order: Dict[str, Any],
    confirmation: Dict[str, Any],
    *,
    farmer_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Build truthful history for a recurring occurrence the farmer marked ready."""
    history = [
        event
        for event in (order.get("statusHistory") or [])
        if not (
            isinstance(event, dict)
            and event.get("isDerived") is True
            and str(event.get("status") or "").lower() == ORDER_READY_FOR_PICKUP
            and str(event.get("action") or "").lower() == ORDER_READY_FOR_PICKUP
        )
    ]
    created_at = order.get("createdAt") or order.get("startedAt") or datetime.utcnow()
    if not history:
        history.append({
            "status": ORDER_CONFIRMED,
            "previousStatus": None,
            "action": "order_created",
            "actorRole": "system",
            "actorId": "",
            "details": "Scheduled B2B delivery occurrence created for farmer preparation.",
            "timestamp": created_at,
        })
    if not any(
        isinstance(event, dict)
        and event.get("isDerived") is not True
        and (
            event.get("action") == "farmer_confirmed_ready_for_pickup"
            or (
                event.get("action") == "ready_for_pickup"
                and str(event.get("actorRole") or "").lower() == "farmer"
            )
        )
        for event in history
    ):
        packed = float(confirmation.get("packedQuantityKg") or order.get("packedQuantityKg") or order.get("quantityKg") or 0)
        available = float(confirmation.get("availableQuantityKg") or order.get("availableQuantityKg") or packed)
        scheduled_date = str(confirmation.get("scheduledDate") or order.get("scheduledDeliveryDate") or "")
        notes = str(confirmation.get("notes") or "").strip()
        details = (
            f"Farmer confirmed {packed:g} kg packed from {available:g} kg available"
            + (f" for scheduled delivery {scheduled_date}" if scheduled_date else "")
            + " and marked the occurrence ready for pickup."
        )
        if notes:
            details += f" Farmer note: {notes}"
        actor = confirmation.get("confirmedBy") or farmer_id or order.get("farmerId") or ""
        history.append({
            "status": ORDER_READY_FOR_PICKUP,
            "previousStatus": ORDER_CONFIRMED,
            "action": "farmer_confirmed_ready_for_pickup",
            "actorRole": "farmer",
            "actorId": str(actor),
            "details": details,
            "timestamp": confirmation.get("confirmedAt") or confirmation.get("updatedAt") or created_at,
        })
    return history


def _reconcile_terminal_b2b_status(order: Dict[str, Any], history: List[Dict[str, Any]]) -> bool:
    """Restore terminal status after stale updates without invalidating older history."""
    def parse_event_time(value: Any) -> Optional[datetime]:
        if isinstance(value, datetime):
            return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value
        if isinstance(value, str) and value.strip():
            try:
                parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
                return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed
            except ValueError:
                return None
        return None

    terminal_facts = [
        (ORDER_COMPLETED, parse_event_time(order.get("completedAt"))),
        (ORDER_DELIVERED, parse_event_time(order.get("deliveredAt"))),
        (ORDER_CANCELLED, parse_event_time(order.get("cancelledAt"))),
    ]
    terminal_facts = [(status, stamp) for status, stamp in terminal_facts if stamp is not None]
    current = str(order.get("status") or "").strip().lower()
    changed = False

    if terminal_facts:
        latest_status, latest_timestamp = max(terminal_facts, key=lambda item: item[1])
        terminal_rank = {ORDER_DELIVERED: 1, ORDER_COMPLETED: 2}
        current_rank = terminal_rank.get(current, 0)
        latest_rank = terminal_rank.get(latest_status, 0)

        # Promote a delivered record to completed when a later completion time
        # exists. Never demote a completed order merely because an older record
        # has deliveredAt but lost completedAt.
        should_restore = (
            current not in {ORDER_DELIVERED, ORDER_COMPLETED, ORDER_CANCELLED}
            or (
                current in {ORDER_DELIVERED, ORDER_COMPLETED}
                and latest_rank > current_rank
            )
        )
        if should_restore:
            order["status"] = latest_status
            current = latest_status
            changed = True

        # Mark only actions that occurred at/after the terminal timestamp as
        # invalid. Older historical warehouse actions remain genuine activity.
        authoritative_status = current if current in {ORDER_DELIVERED, ORDER_COMPLETED, ORDER_CANCELLED} else latest_status
        authoritative_timestamp = next(
            (stamp for status, stamp in terminal_facts if status == authoritative_status),
            latest_timestamp,
        )
        terminal_statuses = {ORDER_DELIVERED, ORDER_COMPLETED, ORDER_CANCELLED}
        previous_stage_timestamps = {
            ORDER_PREPARING: ("preparationStartedAt", "preparingAt", "preparedAt"),
            ORDER_QUALITY_CHECK: ("qualityCheckedAt",),
            ORDER_READY_FOR_PICKUP: ("readyForPickupAt",),
            ORDER_PICKED_UP: ("pickedUpAt", "collectedAt"),
            ORDER_WAREHOUSE_RECEIVED: ("warehouseReceivedAt", "receivedAt"),
            ORDER_TRANSFER_IN_TRANSIT: ("transferDispatchedAt",),
            ORDER_DESTINATION_RECEIVED: ("destinationReceivedAt", "destinationWarehouseReceivedAt"),
            ORDER_IN_TRANSIT: ("finalDeliveryAssignedAt", "finalDeliveryStartedAt"),
        }
        for event_index, event in enumerate(history):
            if not isinstance(event, dict) or event.get("isInvalidTransition") is True:
                continue
            previous = str(event.get("previousStatus") or "").strip().lower()
            target = str(event.get("status") or "").strip().lower()
            if target in terminal_statuses:
                continue
            event_timestamp = parse_event_time(event.get("timestamp") or event.get("createdAt"))
            if not event_timestamp:
                continue
            if event_timestamp < authoritative_timestamp:
                earlier_history_supports_previous = any(
                    isinstance(prior, dict)
                    and prior.get("isInvalidTransition") is not True
                    and (
                        str(prior.get("status") or "").strip().lower() == previous
                        or str(prior.get("action") or "").strip().lower() == previous
                        or str(prior.get("eventType") or "").strip().lower() == previous
                    )
                    for prior in history[:event_index]
                )
                timestamp_supports_previous = any(
                    order.get(field)
                    for field in previous_stage_timestamps.get(previous, ())
                )
                # The event itself predates completion/delivery, so preserve it.
                # Flag only a previous-stage label that cannot be supported by
                # an earlier activity event or a saved timestamp. "confirmed"
                # is the known initial stage and its creation event may be
                # synthesized just after this reconciliation pass.
                if (
                    previous in terminal_statuses
                    or (
                        previous
                        and previous != ORDER_CONFIRMED
                        and not earlier_history_supports_previous
                        and not timestamp_supports_previous
                    )
                ):
                    event["isInconsistentPreviousStatus"] = True
                    event["previousStatusReconciliationNote"] = (
                        f"The saved previous-stage label ({previous.replace('_', ' ')}) could not be verified "
                        f"against earlier activity for this event. The action happened before the recorded "
                        f"{authoritative_status.replace('_', ' ')} time, so it is retained as valid history."
                    )
                continue
            event["isInvalidTransition"] = True
            event["isIgnoredForLifecycle"] = True
            event["reconciliationNote"] = (
                f"This recorded {str(event.get('action') or 'operation').replace('_', ' ')} "
                f"attempt occurred after the order had already reached {authoritative_status.replace('_', ' ')}. "
                "The backward transition is ignored and the terminal order status is restored."
            )
    return changed


def _ensure_b2b_order_activity_history(order: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Ensure the timeline contains milestones supported by persisted evidence."""
    history = order.get("statusHistory")
    if not isinstance(history, list):
        history = []
    order["statusHistory"] = history

    _reconcile_terminal_b2b_status(order, history)
    _reconcile_legacy_one_off_ready_order(order)
    # Legacy reconciliation may replace statusHistory with a corrected copy.
    # Rebind the working list so later timeline normalization never discards
    # those persisted correction events.
    reconciled_history = order.get("statusHistory")
    if isinstance(reconciled_history, list) and reconciled_history is not history:
        history = reconciled_history

    terminal = {ORDER_DELIVERED, ORDER_COMPLETED, ORDER_CANCELLED}

    def has_stage_event(stage: str, *, include_derived: bool = True) -> bool:
        for event in history:
            if not isinstance(event, dict) or event.get("isInvalidTransition") is True:
                continue
            action = str(event.get("action") or "").strip().lower()
            event_type = str(event.get("eventType") or "").strip().lower()
            event_status = str(event.get("status") or "").strip().lower()
            details = str(event.get("details") or "")
            if (
                include_derived is False
                and event.get("isDerived") is True
            ):
                continue
            # Remove the older generic current-stage placeholder from the
            # evidence check; a real stage transition supersedes it.
            if event.get("isDerived") is True and details.startswith("The order's stored current stage is "):
                continue
            if action == stage or event_type == stage:
                return True
            # Tracking events carry the current status as a snapshot. They do
            # not prove that the order entered that stage.
            if event_status != stage or event_type:
                continue
            previous = str(event.get("previousStatus") or "").strip().lower()
            if previous and previous != stage:
                # A terminal order cannot move backwards to a non-terminal stage.
                if previous in terminal and stage not in terminal:
                    continue
                return True
            if not previous and (
                not action
                or (stage == ORDER_CONFIRMED and action == "order_created")
                or (stage == ORDER_READY_FOR_PICKUP and action == "farmer_confirmed_ready_for_pickup")
            ):
                return True
        return False

    created_at = order.get("createdAt") or order.get("startedAt")
    if not any(
        isinstance(event, dict)
        and (
            event.get("action") == "order_created"
            or (
                str(event.get("status") or "").lower() == ORDER_CONFIRMED
                and not event.get("eventType")
                and not event.get("isInvalidTransition")
            )
        )
        for event in history
    ):
        history.insert(0, {
            "status": ORDER_CONFIRMED,
            "previousStatus": None,
            "action": "order_created",
            "actorRole": "system",
            "actorId": "",
            "details": "B2B order created after the business accepted the farmer quote.",
            "timestamp": created_at,
            "isDerived": True,
        })

    current_status = str(order.get("status") or "").strip().lower()
    is_recurring_occurrence = bool(
        order.get("contractId")
        and order.get("scheduledDeliveryDate")
        and not order.get("isReplacementSupply")
    )
    current_stage_index = ORDER_FLOW.index(current_status) if current_status in ORDER_FLOW else -1
    packed_quantity = float(order.get("packedQuantityKg") or 0)

    # A replacement farmer uses the one-off preparation and inspection flow,
    # even though the order remains linked to the recurring contract schedule.
    if (
        not is_recurring_occurrence
        and current_stage_index >= ORDER_FLOW.index(ORDER_QUALITY_CHECK)
        and packed_quantity > 0
        and not has_stage_event(ORDER_PREPARING)
    ):
        preparing_event = {
            "status": ORDER_PREPARING,
            "previousStatus": ORDER_CONFIRMED,
            "action": ORDER_PREPARING,
            "actorRole": "farmer",
            "actorId": str(order.get("farmerId") or ""),
            "details": (
                f"The saved packed quantity ({packed_quantity:g} kg) confirms that farmer preparation was completed. "
                "The original preparation activity event is unavailable in this legacy record."
            ),
            "timestamp": (
                order.get("preparationStartedAt")
                or order.get("preparingAt")
                or order.get("preparedAt")
                or order.get("qualityCheckedAt")
                or order.get("readyForPickupAt")
                or created_at
            ),
            "isDerived": True,
        }
        # Preparation must precede inspection in the timeline. For a failed
        # inspection, appending the reconstructed preparation event would
        # incorrectly make it appear that the farmer prepared the order again
        # after the failure.
        quality_event_index = next(
            (
                index for index, event in enumerate(history)
                if isinstance(event, dict)
                and (
                    str(event.get("status") or "").strip().lower() == ORDER_QUALITY_CHECK
                    or str(event.get("action") or "").strip().lower() == "quality_check"
                )
            ),
            None,
        )
        if quality_event_index is None:
            history.append(preparing_event)
        else:
            history.insert(quality_event_index, preparing_event)

    if (
        not is_recurring_occurrence
        and current_stage_index >= ORDER_FLOW.index(ORDER_READY_FOR_PICKUP)
        and str(order.get("qualityCheck") or "").lower() == "passed"
        and not has_stage_event(ORDER_QUALITY_CHECK)
    ):
        history.append({
            "status": ORDER_QUALITY_CHECK,
            "previousStatus": ORDER_PREPARING,
            "action": "quality_check",
            "actorRole": "farmer",
            "actorId": str(order.get("farmerId") or ""),
            "details": "The order record confirms that the farmer quality check passed; the original quality-check activity entry is unavailable.",
            "timestamp": order.get("qualityCheckedAt") or order.get("readyForPickupAt") or created_at,
            "isDerived": True,
        })

    # Reconstruct delivery/completion using their own persisted facts, rather
    # than inventing the event at the order's unrelated last-updated time.
    if current_status in (ORDER_DELIVERED, ORDER_COMPLETED) and order.get("deliveredAt") and not has_stage_event(ORDER_DELIVERED):
        history.append({
            "status": ORDER_DELIVERED,
            "previousStatus": ORDER_IN_TRANSIT,
            "action": "confirm_delivery",
            "title": "Business delivery confirmed",
            "actorRole": "delivery",
            "actorId": str(order.get("deliveredBy") or ""),
            "details": (
                str(order.get("deliveryProof") or order.get("deliveryNotes") or "").strip()
                or "The order record confirms that the delivery partner completed handover to the business. The original delivery activity event is unavailable."
            ),
            "timestamp": order.get("deliveredAt"),
            "isDerived": True,
        })

    if current_status == ORDER_COMPLETED and order.get("completedAt") and not has_stage_event(ORDER_COMPLETED):
        history.append({
            "status": ORDER_COMPLETED,
            "previousStatus": ORDER_DELIVERED,
            "action": "complete_order",
            "title": "Business confirmed receipt and completed the order",
            "actorRole": "business",
            "actorId": str(order.get("completedBy") or ""),
            "details": "The saved completion timestamp confirms that the business completed this delivered order. The original completion activity event is unavailable.",
            "timestamp": order.get("completedAt"),
            "isDerived": True,
        })

    # Remove old generic current-stage placeholders when an actual transition is
    # now present. Keep all genuine tracking activity and derived evidence.
    if current_status and has_stage_event(current_status):
        history = [
            event for event in history
            if not (
                isinstance(event, dict)
                and event.get("isDerived") is True
                and str(event.get("action") or "").lower() == current_status
                and str(event.get("details") or "").startswith("The order's stored current stage is ")
            )
        ]

    if current_status and not has_stage_event(current_status):
        stage_timestamp_fields = {
            ORDER_CONFIRMED: ("createdAt", "startedAt"),
            ORDER_PREPARING: ("preparationStartedAt", "preparingAt", "preparedAt"),
            ORDER_QUALITY_CHECK: ("qualityCheckedAt",),
            ORDER_READY_FOR_PICKUP: ("readyForPickupAt",),
            ORDER_PICKED_UP: ("pickedUpAt", "collectedAt"),
            ORDER_WAREHOUSE_RECEIVED: ("warehouseReceivedAt", "receivedAt"),
            ORDER_TRANSFER_IN_TRANSIT: ("transferDispatchedAt",),
            ORDER_DESTINATION_RECEIVED: ("destinationReceivedAt", "destinationWarehouseReceivedAt"),
            ORDER_IN_TRANSIT: ("finalDeliveryAssignedAt", "finalDeliveryStartedAt"),
            ORDER_DELIVERED: ("deliveredAt",),
            ORDER_COMPLETED: ("completedAt",),
            ORDER_CANCELLED: ("cancelledAt",),
        }
        timestamp = next(
            (order.get(field) for field in stage_timestamp_fields.get(current_status, ()) if order.get(field)),
            None,
        )
        uses_last_update_fallback = timestamp is None and bool(order.get("updatedAt"))
        if uses_last_update_fallback:
            timestamp = order.get("updatedAt")
        details = (
            f"The order's stored current stage is {current_status.replace('_', ' ')}. "
            "The original activity event and a stage-specific timestamp are unavailable in this legacy record."
        )
        if uses_last_update_fallback:
            details += (
                " The displayed time is the last saved order-record update, not a verified "
                "timestamp for this specific stage transition."
            )
        history.append({
            "status": current_status,
            "previousStatus": None,
            "action": current_status,
            "actorRole": "system",
            "actorId": "",
            "details": details,
            "timestamp": timestamp,
            "isDerived": True,
        })

    order["statusHistory"] = history
    return history


async def _b2b_product_image_snapshot(offer: Dict[str, Any], farmer_id: Any) -> Dict[str, Optional[str]]:
    """Resolve the selected farmer's exact product and uploaded photo for B2B order snapshots."""
    allocations = offer.get("supplyAllocations") or []
    farmer_key = str(farmer_id or offer.get("farmerId") or "")
    selected = next(
        (
            item for item in allocations
            if isinstance(item, dict)
            and str(item.get("farmerId") or item.get("farmer_id") or "") == farmer_key
            and ObjectId.is_valid(str(item.get("productId") or item.get("product_id") or ""))
        ),
        None,
    )
    if selected is None:
        selected = next(
            (
                item for item in allocations
                if isinstance(item, dict)
                and ObjectId.is_valid(str(item.get("productId") or item.get("product_id") or ""))
            ),
            None,
        )
    product_id = str(
        (selected or {}).get("productId")
        or (selected or {}).get("product_id")
        or offer.get("productId")
        or offer.get("product_id")
        or ""
    )
    if not ObjectId.is_valid(product_id):
        return {"productId": None, "productImage": None}

    db = MongoDB.db
    if db is None:
        return {"productId": product_id, "productImage": None}
    product = await db["products"].find_one({"_id": ObjectId(product_id)})
    if not product:
        return {"productId": product_id, "productImage": None}

    def photo_url(value: Any) -> Optional[str]:
        if isinstance(value, str):
            return value.strip() or None
        if isinstance(value, dict):
            for key in ("url", "imageUrl", "image_url", "src", "secure_url", "path"):
                candidate = value.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    return candidate.strip()
        return None

    images = product.get("images") or []
    image = (
        next((photo_url(item) for item in images if photo_url(item)), None)
        if isinstance(images, list) else None
    )
    image = (
        image
        or photo_url(product.get("primaryImage"))
        or photo_url(product.get("image"))
        or photo_url(product.get("imageUrl"))
        or photo_url(product.get("image_url"))
    )
    return {"productId": product_id, "productImage": image}


async def _build_order(rfq: Dict[str, Any], offer: Dict[str, Any], qty: float, accept: Optional["OfferAccept"]) -> Dict[str, Any]:
    # Calculate delivery using Farm -> Source Warehouse -> Destination Warehouse -> Business.
    # Resolve the farmer across legacy identifier shapes and profile collections:
    # some older quotes store a farmer document id while newer ones store userId.
    farmer_id = str(offer.get("farmerId") or "")
    farmer = None
    farmer_profile = None
    farmer_user = None
    if farmer_id:
        id_variants: List[Any] = [farmer_id]
        if ObjectId.is_valid(farmer_id):
            id_variants.append(ObjectId(farmer_id))
        # Older RFQs are inconsistent about whether farmerId is a user id or
        # a farmer-profile document id. Try both collections and both id shapes.
        for query in (
            {"userId": {"$in": id_variants}},
            {"user_id": {"$in": id_variants}},
            {"_id": ObjectId(farmer_id)} if ObjectId.is_valid(farmer_id) else {"_id": None},
        ):
            if farmer is None:
                farmer = await farmer_repository.find_one(query)
            if farmer_profile is None:
                farmer_profile = await farmer_profile_repo.find_one(query)
        if farmer is None and hasattr(farmer_repository, "get_by_user_id"):
            try:
                farmer = await farmer_repository.get_by_user_id(farmer_id)
            except Exception:
                farmer = None
        if farmer_profile is None:
            # Last-resort matching covers legacy records whose user id is stored
            # as a nested object or under a differently named field.
            try:
                profiles = await farmer_profile_repo.find_many({"deletedAt": None}, limit=1000) or []
                farmer_profile = next((
                    item for item in profiles
                    if str(item.get("userId") or item.get("user_id") or item.get("user") or "") == farmer_id
                    or str((item.get("user") or {}).get("_id") or "") == farmer_id
                ), None)
            except Exception as exc:
                logger.warning("Could not scan legacy farmer profiles for route location: %s", exc)
        try:
            farmer_user = await user_repository.get_by_id(farmer_id)
        except Exception:
            farmer_user = None

        # Repository helpers can filter out legacy records (for example, records
        # without deletedAt) or use a different ID type. Query the underlying
        # collections directly as a final location-only recovery path.
        db = MongoDB.db
        if db is not None:
            direct_queries: List[Dict[str, Any]] = []
            if ObjectId.is_valid(farmer_id):
                farmer_oid = ObjectId(farmer_id)
                direct_queries.extend([
                    {"userId": farmer_oid}, {"userId": farmer_id},
                    {"user_id": farmer_oid}, {"user_id": farmer_id},
                    {"_id": farmer_oid},
                ])
            else:
                direct_queries.extend([{"userId": farmer_id}, {"user_id": farmer_id}])
            for collection_name in ("farmer_profiles", "farmers"):
                try:
                    collection = db[collection_name]
                    for query in direct_queries:
                        direct_record = await collection.find_one(query)
                        if direct_record:
                            if collection_name == "farmer_profiles" and farmer_profile is None:
                                farmer_profile = direct_record
                            elif collection_name == "farmers" and farmer is None:
                                farmer = direct_record
                            # Stop searching a collection after finding the matching farmer.
                            break
                except Exception as exc:
                    logger.warning("Direct B2B farmer location lookup failed in %s: %s", collection_name, exc)

    # Merge all available registered location sources; the order still belongs
    # to the selected quote farmer. Preserve non-empty values from each source.
    farmer_location: Dict[str, Any] = {}
    for source in (farmer_user, farmer_profile, farmer):
        if isinstance(source, dict):
            for key, value in source.items():
                if value not in (None, "", {}, []) and (
                    key not in farmer_location or farmer_location.get(key) in (None, "", {}, [])
                ):
                    farmer_location[key] = value
    # Flatten common legacy nested address objects for the coordinate resolver.
    for nested_key in ("profile", "user", "addressDetails", "farm", "farmDetails", "farmAddress", "farmerAddress", "location", "farmLocation", "address", "contactInfo", "personalInfo"):
        nested = farmer_location.get(nested_key)
        if isinstance(nested, dict):
            for key, value in nested.items():
                if value not in (None, "", {}, []) and (
                    key not in farmer_location or farmer_location.get(key) in (None, "", {}, [])
                ):
                    farmer_location[key] = value
    # Some farmer profiles store the address as a list of structured address
    # records rather than a single object.
    for list_key in ("addresses", "farmAddresses"):
        entries = farmer_location.get(list_key)
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict):
                    for key, value in entry.items():
                        if value not in (None, "", {}, []) and (
                            key not in farmer_location or farmer_location.get(key) in (None, "", {}, [])
                        ):
                            farmer_location[key] = value

    # Some RFQ quote snapshots already carry the farmer's address/location.
    for key in ("farmLocation", "farmerLocation", "farmerAddress", "farmAddress", "location", "address", "district", "districtName", "city", "town", "village", "taluk", "coordinates", "latitude", "longitude", "lat", "lng"):
        value = offer.get(key)
        if value not in (None, "", {}, []):
            if farmer_location.get(key) in (None, "", {}, []):
                farmer_location[key] = value
    route = await _warehouse_route_for_b2b(farmer_location or None, rfq)
    if not route.get("available"):
        raise HTTPException(status_code=400, detail=f"Cannot calculate warehouse-based delivery fee: {route.get('reason')}")
    distance_km = round(
        float(route["farmToSourceKm"]) + float(route["warehouseTransferKm"]) + float(route["destinationToBuyerKm"]), 2
    )
    fee_breakdown = _calculate_warehouse_delivery_fee(route, qty)
    delivery_charge = fee_breakdown["total"]
    product_subtotal = round(float(qty) * float(offer.get("pricePerKg") or 0), 2)
    # Only apply tax/other charges when explicitly configured.
    configured_tax_rate = offer.get("taxRate")
    if configured_tax_rate is None:
        configured_tax_rate = offer.get("taxPercent")
    if configured_tax_rate is None:
        configured_tax_rate = rfq.get("taxRate")
    if configured_tax_rate is None:
        configured_tax_rate = rfq.get("taxPercent", 0)
    tax_rate = max(0.0, float(configured_tax_rate or 0))
    tax_amount = round(product_subtotal * tax_rate / 100, 2)
    other_charges = max(0.0, float(offer.get("otherCharges", rfq.get("otherCharges", 0)) or 0))
    total = round(product_subtotal + delivery_charge + tax_amount + other_charges, 2)
    # requiredDate is commonly a date-only value from the business form.
    # Resolve the chosen morning delivery slot before calculating preparation,
    # pickup and transfer deadlines; treating the date as midnight can reject
    # valid deliveries or incorrectly report them as feasible.
    delivery_deadline = _parse_b2b_delivery_deadline(rfq)
    cross_district_transfer = str(route.get("sourceWarehouseId")) != str(route.get("destinationWarehouseId"))
    if isinstance(delivery_deadline, datetime):
        # Cross-district orders need a two-day lead: farm pickup on D-2,
        # source receiving/processing and transfer on D-1, business delivery on D.
        # Same-district orders can be prepared and collected on D-1.
        preparation_days_before = 2 if cross_district_transfer else 1
        preparation_day = (delivery_deadline - timedelta(days=preparation_days_before)).date()
        preparation_deadline = datetime.combine(preparation_day, datetime.min.time()).replace(hour=16)
        planned_pickup_deadline = datetime.combine(preparation_day, datetime.min.time()).replace(hour=18)
        planned_transfer_dispatch = (delivery_deadline - timedelta(days=1)).date().isoformat() if cross_district_transfer else None
    else:
        preparation_deadline = None
        planned_pickup_deadline = None
        planned_transfer_dispatch = None
    created_at = datetime.utcnow()
    # New B2B orders always use the farmer's account userId as the canonical
    # owner. Older quotes may contain a farmer-profile document ID instead;
    # preserve that source ID separately so those records remain traceable.
    canonical_farmer_user_id: Any = farmer_id
    for source in (farmer_profile, farmer):
        if isinstance(source, dict) and source.get("userId") not in (None, ""):
            canonical_farmer_user_id = source.get("userId")
            break
    if ObjectId.is_valid(str(canonical_farmer_user_id)):
        canonical_farmer_user_id = ObjectId(str(canonical_farmer_user_id))
    farmer_profile_id = (
        (farmer_profile or {}).get("_id")
        or ((farmer or {}).get("_id") if isinstance(farmer, dict) else None)
    )
    order = {
        "orderNumber": await _next_number("B2B", order_repo),
        "rfqId": rfq["_id"],
        "businessUserId": rfq.get("businessUserId"),
        "businessProfileId": rfq.get("businessProfileId"),
        "farmerId": canonical_farmer_user_id,
        "farmerUserId": canonical_farmer_user_id,
        "farmerProfileId": farmer_profile_id,
        "farmerSourceId": offer.get("farmerId"),
        # Set only for genuinely collective fulfilment (multiple farmer contributions).
        "cooperativeId": offer.get("cooperativeId") if len(offer.get("supplyAllocations") or []) > 1 else None,
        "supplyAllocations": offer.get("supplyAllocations") or [],
        "fulfillmentMode": "cooperative" if len(offer.get("supplyAllocations") or []) > 1 else "individual",
        "offerId": offer["_id"],
        "productName": offer.get("productName"),
        "category": rfq.get("category"),
        "qualityGrade": offer.get("qualityGrade") or rfq.get("qualityGrade"),
        "quantityKg": round(float(qty), 2),
        "pricePerKg": float(offer.get("pricePerKg") or 0),
        "productSubtotal": product_subtotal,
        "deliveryCharge": delivery_charge,
        "deliveryDistanceKm": distance_km,
        "deliveryPricing": {
            "baseFee": B2B_DELIVERY_BASE_FEE,
            "ratePerKm": B2B_DELIVERY_RATE_PER_KM,
            "ratePerKg": B2B_DELIVERY_RATE_PER_KG,
            "distanceComponent": round(distance_km * B2B_DELIVERY_RATE_PER_KM, 2),
            "weightComponent": round(float(qty) * B2B_DELIVERY_RATE_PER_KG, 2),
            "route": route,
            "breakdown": fee_breakdown,
        },
        "sourceWarehouseId": route["sourceWarehouseId"],
        "sourceWarehouseName": route["sourceWarehouseName"],
        "destinationWarehouseId": route["destinationWarehouseId"],
        "destinationWarehouseName": route["destinationWarehouseName"],
        "taxRate": tax_rate,
        "taxAmount": tax_amount,
        "otherCharges": round(other_charges, 2),
        "totalAmount": total,
        "recurring": bool(rfq.get("recurring")),
        "paymentTerms": rfq.get("paymentTerms") or ("net_7" if rfq.get("recurring") else "cod"),
        "deliveryMethod": (accept.deliveryMethod if accept and accept.deliveryMethod else (offer.get("deliveryMethod") or DELIVERY_METHODS[0])),
        "requiredDate": delivery_deadline,
        "deliveryTimeSlot": rfq.get("deliveryTimeSlot"),
        "deliveryDeadline": delivery_deadline,
        # Plan farmer preparation and pickup before the business delivery. For
        # long-distance district transfers, dispatch is planned for the previous
        # calendar day; warehouse staff must bring pickup earlier if route cutoff
        # or estimated transit time requires it.
        "farmerPrepareBy": preparation_deadline,
        "pickupDate": planned_transfer_dispatch,
        "pickupDeadline": planned_pickup_deadline,
        "pickupWindowStart": "18:00",
        "pickupWindowEnd": "23:59",
        "transferDispatchDate": planned_transfer_dispatch if cross_district_transfer else None,
        "transferTimingRule": (
            "Dispatch one day before delivery; warehouse must calculate travel time and move pickup earlier when transit or cutoff requires it."
            if cross_district_transfer and delivery_deadline
            else "Local warehouse delivery; follow the assigned pickup deadline."
        ),
        "schedulePlanningStatus": "pending_route_feasibility" if cross_district_transfer and delivery_deadline else ("scheduled" if delivery_deadline else "delivery_date_missing"),
        "deliveryCity": rfq.get("deliveryCity"),
        "deliveryState": rfq.get("deliveryState"),
        "deliveryAddress": rfq.get("deliveryAddress"),
        "expectedDeliveryDate": offer.get("expectedDeliveryDate"),
        "paymentMode": (accept.paymentMode if accept and accept.paymentMode else "cod"),
        "advanceAmount": float(accept.advanceAmount) if accept and accept.advanceAmount else 0.0,
        "paymentStatus": PAYMENT_PENDING,
        "status": ORDER_CONFIRMED,
        "qualityCheck": "pending",
        "notes": (accept.notes if accept else None) or offer.get("message"),
        "startedAt": created_at,
        "deliveredAt": None,
        "completedAt": None,
        "createdAt": created_at,
    }
    # Persist the farmer's canonical product reference and uploaded image on
    # the order itself. Recurring/rescheduled orders copy this snapshot forward,
    # so the contracts page does not have to guess by product name.
    order.update(await _b2b_product_image_snapshot(offer, order.get("farmerId")))
    order["statusHistory"] = [{
        "status": ORDER_CONFIRMED,
        "previousStatus": None,
        "action": "order_created",
        "actorRole": "system",
        "actorId": "",
        "details": "Business accepted the farmer quote. Order is awaiting farmer preparation.",
        "timestamp": created_at,
    }]
    return order

# ================== BUSINESS PROFILE ==================

class BusinessProfileCreate(BaseModel):
    businessName: str
    businessType: str = Field(..., description="restaurant, hotel, canteen, supermarket, caterer, processor, wholesaler, cafe")
    gstin: Optional[str] = None
    contactPerson: Optional[str] = None
    phone: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    district: Optional[str] = None
    address: Optional[str] = None
    location: Optional[dict] = None


@router.post("/business/profile")
async def create_business_profile(
    data: BusinessProfileCreate,
    current_user: dict = Depends(get_current_user),
):
    """Create/update the caller's business buyer profile."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only business accounts can create a business profile")

    existing = await profile_repo.find_one({"userId": ObjectId(current_user["_id"]), "deletedAt": None})
    payload = {
        "userId": ObjectId(current_user["_id"]),
        "businessName": data.businessName.strip(),
        "businessType": data.businessType,
        "gstin": data.gstin,
        "contactPerson": data.contactPerson,
        "phone": data.phone or current_user.get("phone"),
        "city": data.city,
        "state": data.state,
        "district": data.district,
        "address": data.address,
        "location": data.location,
        "isVerified": existing.get("isVerified", False) if existing else False,
        "updatedAt": datetime.utcnow(),
    }
    if existing:
        ok = await profile_repo.update({"_id": existing["_id"]}, payload)
        if not ok:
            raise HTTPException(status_code=400, detail="Failed to update profile")
        profile = await profile_repo.find_one({"_id": existing["_id"]})
    else:
        payload["createdAt"] = datetime.utcnow()
        profile_id = await profile_repo.create(payload)
        if not profile_id:
            raise HTTPException(status_code=400, detail="Failed to create profile")
        profile = await profile_repo.find_one({"_id": ObjectId(profile_id)})

    profile["id"] = str(profile["_id"])
    profile["userId"] = str(profile["userId"])
    return {"success": True, "data": profile}


@router.get("/business/profile")
async def get_business_profile(current_user: dict = Depends(get_current_user)):
    """Get the caller's business profile."""
    profile = await profile_repo.find_one({"userId": ObjectId(current_user["_id"]), "deletedAt": None})
    if not profile:
        raise HTTPException(status_code=404, detail="Business profile not found")
    profile["id"] = str(profile["_id"])
    profile["userId"] = str(profile["userId"])
    return {"success": True, "data": profile}


# ================== REQUESTS FOR QUOTE ==================

class RFQProductLine(BaseModel):
    productName: str = Field(..., min_length=1, max_length=120)
    category: Optional[str] = None
    quantityKg: Optional[float] = Field(None, gt=0)
    quantityPerDeliveryKg: Optional[float] = Field(None, gt=0)
    unit: str = "kg"
    qualityGrade: Optional[str] = None
    priceCeilingPerKg: Optional[float] = Field(None, gt=0)
    budgetMinPerKg: Optional[float] = Field(None, ge=0)
    budgetMaxPerKg: Optional[float] = Field(None, gt=0)
    notes: Optional[str] = None


class RFQCreate(BaseModel):
    productName: Optional[str] = None
    products: Optional[List[RFQProductLine]] = None
    category: Optional[str] = None
    quantityPerWeekKg: Optional[float] = Field(None, gt=0)
    quantityKg: Optional[float] = Field(None, gt=0)
    qualityGrade: Optional[str] = None
    priceCeilingPerKg: Optional[float] = Field(None, gt=0)
    budgetMinPerKg: Optional[float] = Field(None, ge=0)
    budgetMaxPerKg: Optional[float] = Field(None, gt=0)
    requiredDate: Optional[str] = None
    deliveryTimeSlot: Optional[str] = None
    deliveryCity: Optional[str] = None
    deliveryState: Optional[str] = None
    deliveryDistrict: Optional[str] = None
    deliveryAddress: Optional[str] = None
    deliveryLocation: Optional[dict] = None
    deliveryDays: Optional[str] = None
    recurring: bool = False
    recurrenceFrequency: Optional[str] = None
    recurrenceInterval: int = Field(1, ge=1, le=12)

    @field_validator("recurrenceInterval", mode="before")
    @classmethod
    def normalize_recurrence_interval(cls, value: Any) -> int:
        """Accept numeric form values while keeping the API field an integer."""
        if value is None or value == "":
            return 1
        if isinstance(value, bool):
            raise ValueError("recurrenceInterval must be a whole number between 1 and 12")
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            if value.is_integer():
                return int(value)
            raise ValueError("recurrenceInterval must be a whole number between 1 and 12")
        if isinstance(value, str):
            token = value.strip()
            if not token:
                return 1
            if token.isdigit():
                return int(token)
        raise ValueError("recurrenceInterval must be a whole number between 1 and 12")

    scheduleStartDate: Optional[datetime] = None
    scheduleEndDate: Optional[datetime] = None
    contractRequired: bool = False
    paymentTerms: Optional[str] = None
    cancellationTerms: Optional[str] = None
    deadline: Optional[datetime] = None

    @field_validator("deadline", mode="before")
    @classmethod
    def normalize_rfq_deadline_timezone(cls, value: Any) -> Any:
        """Treat timezone-naive browser datetime-local values as India time."""
        if value is None or value == "":
            return None
        parsed = value
        if isinstance(value, str):
            token = value.strip()
            if not token:
                return None
            try:
                parsed = datetime.fromisoformat(token.replace("Z", "+00:00"))
            except ValueError:
                return value
        if isinstance(parsed, datetime) and parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone(timedelta(hours=5, minutes=30)))
        return parsed

    visibility: str = "state"
    notes: Optional[str] = None


@router.post("/rfqs")
async def create_rfq(
    data: RFQCreate,
    current_user: dict = Depends(get_current_user),
):
    """Publish a request for quote (Business buyer)."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only business accounts can create RFQs")

    product_lines = [item.model_dump() for item in (data.products or [])]
    if not product_lines and data.productName:
        product_lines = [{
            "productName": data.productName,
            "category": data.category,
            "quantityKg": data.quantityKg,
            "quantityPerDeliveryKg": data.quantityPerWeekKg if data.recurring else None,
            "unit": "kg",
            "qualityGrade": data.qualityGrade,
            "priceCeilingPerKg": data.priceCeilingPerKg,
            "budgetMinPerKg": data.budgetMinPerKg,
            "budgetMaxPerKg": data.budgetMaxPerKg,
            "notes": None,
        }]
    if not product_lines:
        raise HTTPException(status_code=400, detail="Add at least one product to the RFQ")
    normalized_names = [str(line.get("productName") or "").strip().casefold() for line in product_lines]
    if any(not name for name in normalized_names):
        raise HTTPException(status_code=400, detail="Every product must have a name")
    if len(set(normalized_names)) != len(normalized_names):
        raise HTTPException(status_code=400, detail="Remove duplicate product names from this RFQ")
    for line in product_lines:
        quantity = line.get("quantityPerDeliveryKg") if data.recurring else line.get("quantityKg")
        if not quantity or float(quantity) <= 0:
            raise HTTPException(status_code=400, detail=f"Enter a valid {'per-delivery' if data.recurring else 'one-off'} quantity for {line['productName']}")
        # New multi-product RFQs must carry independent price bounds for each
        # item. Keep the legacy one-product endpoint compatible when callers
        # still submit the older top-level RFQ fields without a products array.
        if data.products is not None:
            minimum = line.get("budgetMinPerKg")
            maximum = line.get("budgetMaxPerKg")
            ceiling = line.get("priceCeilingPerKg")
            if minimum is None or maximum is None:
                raise HTTPException(
                    status_code=400,
                    detail=f"Enter both minimum and maximum budgets for {line['productName']}",
                )
            if float(minimum) < 0 or float(maximum) <= 0 or float(maximum) < float(minimum):
                raise HTTPException(
                    status_code=400,
                    detail=f"Budget maximum for {line['productName']} must be greater than zero and at least its minimum budget",
                )
            if ceiling is not None and (float(ceiling) <= 0 or float(ceiling) < float(maximum)):
                raise HTTPException(
                    status_code=400,
                    detail=f"Price ceiling for {line['productName']} cannot be below its maximum budget",
                )
    primary_product = product_lines[0]
    if not data.productName:
        data.productName = str(primary_product["productName"]).strip()
    if data.category is None:
        data.category = primary_product.get("category")
    if data.qualityGrade is None:
        data.qualityGrade = primary_product.get("qualityGrade")
    if not data.priceCeilingPerKg:
        data.priceCeilingPerKg = primary_product.get("priceCeilingPerKg")
    if data.budgetMinPerKg is None:
        data.budgetMinPerKg = primary_product.get("budgetMinPerKg")
    if data.budgetMaxPerKg is None:
        data.budgetMaxPerKg = primary_product.get("budgetMaxPerKg")
    if data.recurring and not data.quantityPerWeekKg:
        data.quantityPerWeekKg = float(primary_product.get("quantityPerDeliveryKg") or 0)
    if not data.recurring and not data.quantityKg:
        data.quantityKg = float(primary_product.get("quantityKg") or 0)

    if data.recurring and not data.quantityPerWeekKg:
        raise HTTPException(status_code=400, detail="quantityPerWeekKg is required for recurring RFQs")
    if data.recurring and (not data.recurrenceFrequency or not data.scheduleStartDate or not data.scheduleEndDate):
        raise HTTPException(status_code=400, detail="Recurring RFQs require frequency, schedule start date and schedule end date")
    if data.recurring and data.recurrenceFrequency not in ("daily", "weekly", "monthly"):
        raise HTTPException(status_code=400, detail="recurrenceFrequency must be daily, weekly or monthly")
    if data.recurring and data.scheduleStartDate and data.scheduleEndDate:
        start_date = data.scheduleStartDate.replace(tzinfo=None)
        end_date = data.scheduleEndDate.replace(tzinfo=None)
        if end_date < start_date:
            raise HTTPException(status_code=400, detail="Schedule end date must be on or after the start date")
        if start_date < datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0):
            raise HTTPException(status_code=400, detail="Schedule start date cannot be in the past")
    if not data.paymentTerms:
        raise HTTPException(status_code=400, detail="Select payment terms before publishing the RFQ")
    if data.paymentTerms not in ("advance", "cod", "net_7", "net_15", "net_30"):
        raise HTTPException(status_code=400, detail="Unsupported payment terms")
    if not data.recurring and not data.quantityKg:
        raise HTTPException(status_code=400, detail="quantityKg is required for one-off RFQs")
    if data.visibility not in VISIBILITY:
        raise HTTPException(status_code=400, detail="visibility must be nearby, district, state or national")

    deadline = data.deadline
    if deadline is not None:
        if deadline.tzinfo is not None:
            deadline = deadline.astimezone(timezone.utc).replace(tzinfo=None)
        if deadline < datetime.utcnow():
            raise HTTPException(status_code=400, detail="RFQ deadline must be in the future")

    profile = await profile_repo.find_one({"userId": ObjectId(current_user["_id"]), "deletedAt": None})
    rfq = {
        "rfqNumber": await _next_number("RFQ", rfq_repo),
        "businessUserId": ObjectId(current_user["_id"]),
        "businessProfileId": profile["_id"] if profile else None,
        "productName": data.productName.strip(),
        "products": product_lines,
        "category": data.category,
        "recurring": bool(data.recurring),
        "quantityPerWeekKg": data.quantityPerWeekKg if data.recurring else None,
        "quantityKg": data.quantityKg if not data.recurring else None,
        "qualityGrade": data.qualityGrade,
        "priceCeilingPerKg": data.priceCeilingPerKg,
        "budgetMinPerKg": data.budgetMinPerKg,
        "budgetMaxPerKg": data.budgetMaxPerKg,
        "requiredDate": data.requiredDate,
        "deliveryTimeSlot": data.deliveryTimeSlot,
        "deliveryCity": data.deliveryCity,
        "deliveryState": data.deliveryState,
        "deliveryDistrict": data.deliveryDistrict,
        "deliveryAddress": data.deliveryAddress,
        "deliveryLocation": data.deliveryLocation,
        "deliveryDays": data.deliveryDays,
        "recurrenceFrequency": data.recurrenceFrequency if data.recurring else None,
        "recurrenceInterval": data.recurrenceInterval if data.recurring else None,
        "scheduleStartDate": data.scheduleStartDate if data.recurring else None,
        "scheduleEndDate": data.scheduleEndDate if data.recurring else None,
        "contractRequired": bool(data.recurring and data.contractRequired),
        "paymentTerms": data.paymentTerms,
        "cancellationTerms": data.cancellationTerms if data.recurring else None,
        "deadline": deadline,
        "visibility": data.visibility,
        "notes": data.notes,
        "status": RFQ_OPEN,
        "acceptedQuantityKg": 0.0,
        "awardedOfferIds": [],
        "createdAt": datetime.utcnow(),
    }
    rfq_id = await rfq_repo.create(rfq)
    if not rfq_id:
        raise HTTPException(status_code=400, detail="Failed to create RFQ")
    rfq["_id"] = ObjectId(rfq_id)
    rfq["id"] = str(rfq_id)

    farmer_docs = await farmer_profile_repo.find_many({"deletedAt": None}, limit=20)
    for fdoc in farmer_docs:
        try:
            await NotificationService.create_in_app_notification(
                str(fdoc.get("userId")),
                NotificationType.PROMOTION,
                "New B2B opportunity 💼",
                f"{', '.join(str(line.get('productName')) for line in product_lines)} · {len(product_lines)} product line(s) needed near {rfq.get('deliveryCity') or 'you'}.",
                {"rfqId": str(rfq_id), "type": "b2b"},
                NotificationPriority.HIGH,
            )
        except Exception as exc:  # broadcast must never block RFQ creation
            logger.warning("B2B RFQ broadcast failed: %s", exc)
    return {"success": True, "data": rfq, "message": "RFQ published"}


@router.get("/rfqs")
async def list_rfqs(
    status: Optional[str] = Query(RFQ_OPEN),
    scope: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
):
    """List RFQs. Farmers see open + visible ones; business buyers see their own."""
    role = current_user.get("role")
    if role == "business":
        match: Dict[str, Any] = {"businessUserId": ObjectId(current_user["_id"]), "deletedAt": None}
        if status:
            match["status"] = status
    elif role == "farmer":
        # Match open status case-insensitively in MongoDB so legacy values like
        # "Open" / "OPEN" are included without fetching closed RFQs first.
        match = {
            "$or": [
                {"status": {"$regex": f"^{RFQ_OPEN}$", "$options": "i"}},
                {"status": RFQ_AWARDED, "recurring": True, "replacementSourcingOpen": True},
            ],
            "deletedAt": None,
        }
    else:
        raise HTTPException(status_code=403, detail="Only business buyers and farmers can browse RFQs")

    rfqs = await rfq_repo.find_many(match, sort=[("createdAt", -1)], limit=limit)

    farmer: Optional[Dict[str, Any]] = None
    farmer_region_sources: List[Dict[str, Any]] = []
    if role == "farmer":
        farmer = await farmer_repository.get_by_user_id(str(current_user["_id"]))
        if farmer:
            farmer_region_sources.append(farmer)
        farmer_region_sources.append(current_user)
        # Product records already carry normalized state/district fields when
        # saved from the farm address. Use them as a location fallback because
        # older farmer_profiles only contain city and farmAddress.
        farmer_product_owner_ids = []
        if farmer and farmer.get("_id"):
            farmer_product_owner_ids.append(farmer["_id"])
        try:
            if ObjectId.is_valid(str(current_user.get("_id"))):
                farmer_product_owner_ids.append(ObjectId(str(current_user["_id"])))
            if farmer_product_owner_ids:
                farmer_products = await product_repository.find_many(
                    {
                        "farmerId": {"$in": list({str(value): value for value in farmer_product_owner_ids}.values())},
                        "deletedAt": None,
                    },
                    limit=100,
                )
                farmer_region_sources.extend(
                    product for product in farmer_products if isinstance(product, dict)
                )
        except Exception as exc:
            logger.warning("Could not load farmer product location metadata for RFQ visibility: %s", exc)

    results: List[Dict[str, Any]] = []
    for r in rfqs:
        await _maybe_close_rfq(r)
        await _stringify_rfq(r)
        if role == "farmer":
            # Farmers should only bid on open requests, but compare normalized
            # values so legacy records with OPEN/Open status remain visible.
            rfq_status = str(r.get("status") or "").strip().lower()
            is_replacement_sourcing = bool(
                r.get("recurring")
                and r.get("replacementSourcingOpen")
                and rfq_status == str(RFQ_AWARDED).strip().lower()
            )
            if rfq_status != str(RFQ_OPEN).strip().lower() and not is_replacement_sourcing:
                continue
            r["replacementSourcingOpen"] = is_replacement_sourcing
            if farmer:
                distance = _distance_km(farmer, r)
                if not _visibility_match(r, farmer, distance, farmer_region_sources):
                    continue
                r["distanceKm"] = distance
                product_availability = []
                for product_index, product_line in enumerate(_rfq_product_lines(r)):
                    supply = await _farmer_can_supply(str(current_user["_id"]), product_line.get("productName") or "")
                    product_availability.append({
                        **product_line,
                        "productIndex": product_index,
                        "canSupply": supply["canSupply"],
                        "availableKg": supply["availableKg"],
                    })
                if product_availability:
                    r["products"] = product_availability
                    r["canSupplyAnyProduct"] = any(item["canSupply"] for item in product_availability)
                    r["availableProductsCount"] = sum(1 for item in product_availability if item["canSupply"])
                # Keep the legacy primary-product fields for older clients.
                primary_supply = next((item for item in product_availability if item["productIndex"] == 0), None)
                r["canSupply"] = bool(primary_supply and primary_supply["canSupply"])
                r["availableKg"] = primary_supply.get("availableKg", 0) if primary_supply else 0
            # A farmer can quote each product line once within this single RFQ.
            my_products = await offer_repo.find_many({
                "rfqId": r["_id"],
                "farmerId": ObjectId(current_user["_id"]),
                "status": {"$ne": OFFER_DECLINED},
                "deletedAt": None,
            }, limit=100)
            r["myProductOffers"] = [{
                "productName": offer.get("productName") or r.get("productName"),
                "productIndex": offer.get("rfqProductIndex", 0),
                "offerId": str(offer["_id"]),
                "status": offer.get("status"),
            } for offer in my_products]
            # Retain legacy fields for single-product RFQs and existing screens.
            first_offer = next((offer for offer in my_products if int(offer.get("rfqProductIndex", 0) or 0) == 0), None)
            r["myOfferId"] = str(first_offer["_id"]) if first_offer else None
            r["myOfferStatus"] = first_offer.get("status") if first_offer else None
        results.append(r)
    return {"success": True, "data": {"rfqs": results, "count": len(results)}}


@router.get("/rfqs/{rfq_id}")
async def get_rfq(
    rfq_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Full RFQ detail for a farmer (quote form) or its business buyer."""
    rfq = await rfq_repo.find_one({"_id": ObjectId(rfq_id), "deletedAt": None})
    if not rfq:
        raise HTTPException(status_code=404, detail="RFQ not found")

    role = current_user.get("role")
    is_owner = str(rfq.get("businessUserId")) == str(current_user["_id"])
    if role not in ("admin", "super_admin") and not is_owner and role != "farmer":
        raise HTTPException(status_code=403, detail="Not allowed to view this RFQ")

    await _maybe_close_rfq(rfq)
    await _stringify_rfq(rfq)
    if role == "farmer":
        farmer = await farmer_repository.get_by_user_id(str(current_user["_id"]))
        rfq["distanceKm"] = _distance_km(farmer, rfq) if farmer else None
        product_availability = []
        for product_index, product_line in enumerate(_rfq_product_lines(rfq)):
            product_supply = await _farmer_can_supply(str(current_user["_id"]), product_line.get("productName") or "")
            product_availability.append({
                **product_line,
                "productIndex": product_index,
                "canSupply": product_supply["canSupply"],
                "availableKg": product_supply["availableKg"],
            })
        rfq["products"] = product_availability
        rfq["canSupply"] = bool(product_availability and product_availability[0]["canSupply"])
        rfq["availableKg"] = product_availability[0]["availableKg"] if product_availability else 0
        my_products = await offer_repo.find_many({
            "rfqId": rfq["_id"],
            "farmerId": ObjectId(current_user["_id"]),
            "deletedAt": None,
        }, limit=100)
        rfq["myProductOffers"] = [{
            "productName": offer.get("productName") or rfq.get("productName"),
            "productIndex": offer.get("rfqProductIndex", 0),
            "offerId": str(offer["_id"]),
            "status": offer.get("status"),
        } for offer in my_products if offer.get("status") != OFFER_DECLINED]
        my = await offer_repo.find_one({
            "rfqId": rfq["_id"],
            "farmerId": ObjectId(current_user["_id"]),
            "deletedAt": None,
        })
        rfq["myOfferId"] = str(my["_id"]) if my else None
        rfq["myOfferStatus"] = my.get("status") if my else None
    return {"success": True, "data": rfq}


# ================== FARMER OFFERS ==================

class OfferCreate(BaseModel):
    productName: Optional[str] = None
    pricePerKg: float = Field(..., gt=0)
    availableQuantityKg: Optional[float] = Field(None, gt=0)
    minOrderKg: Optional[float] = Field(0, ge=0)
    deliveryCharge: Optional[float] = Field(0, ge=0)
    deliveryMethod: Optional[str] = None
    expectedDeliveryDate: Optional[str] = None
    qualityGrade: Optional[str] = None
    message: Optional[str] = None
    deliveryNote: Optional[str] = None


@router.post("/rfqs/{rfq_id}/offers")
async def submit_offer(
    rfq_id: str,
    data: OfferCreate,
    current_user: dict = Depends(get_current_user),
):
    """Submit a supply quote against an RFQ (Farmer)."""
    if current_user.get("role") != "farmer":
        raise HTTPException(status_code=403, detail="Only farmers can submit offers")

    rfq = await rfq_repo.find_one({"_id": ObjectId(rfq_id), "deletedAt": None})
    if not rfq:
        raise HTTPException(status_code=404, detail="RFQ not found")
    await _maybe_close_rfq(rfq)
    rfq_status = str(rfq.get("status") or "").strip().lower()
    replacement_sourcing_open = bool(
        rfq.get("recurring")
        and rfq.get("replacementSourcingOpen")
        and rfq_status == str(RFQ_AWARDED).strip().lower()
    )
    if rfq_status != str(RFQ_OPEN).strip().lower() and not replacement_sourcing_open:
        raise HTTPException(status_code=400, detail="RFQ is no longer open for quotes")
    if replacement_sourcing_open:
        source_contract_id = rfq.get("replacementSourcingContractId")
        source_date = str(rfq.get("replacementSourcingScheduledDate") or "")
        source_contract = await contract_repo.find_one({
            "_id": ObjectId(source_contract_id) if source_contract_id and ObjectId.is_valid(str(source_contract_id)) else None,
            "rfqId": rfq["_id"],
            "deletedAt": None,
        }) if source_contract_id else None
        source_confirmation = (
            (source_contract or {}).get("deliveryConfirmations") or {}
        ).get(source_date) if source_contract else None
        if (
            not source_contract
            or source_contract.get("status") != "active"
            or str(source_contract.get("farmerId")) == str(current_user["_id"])
            or not source_confirmation
            or str(source_confirmation.get("status") or "").lower() not in ("shortage", "backup_required", "partial_approved")
        ):
            raise HTTPException(status_code=409, detail="This replacement request has been resolved or is no longer available")

    if data.deliveryMethod and data.deliveryMethod not in DELIVERY_METHODS:
        raise HTTPException(status_code=400, detail="Invalid delivery method")

    product_lines = _rfq_product_lines(rfq)
    requested_product_name = str(data.productName or rfq.get("productName") or "").strip()
    product_index = next(
        (index for index, line in enumerate(product_lines)
         if str(line.get("productName") or "").strip().casefold() == requested_product_name.casefold()),
        None,
    )
    if product_index is None and product_lines:
        raise HTTPException(status_code=400, detail="Choose a product that belongs to this RFQ")
    if not product_lines:
        raise HTTPException(status_code=400, detail="This RFQ has no valid product lines")
    selected_line = product_lines[product_index]
    selected_product_name = str(selected_line.get("productName") or "").strip()
    requested_quantity = _rfq_product_quantity(rfq, selected_line)
    if requested_quantity <= 0:
        raise HTTPException(status_code=400, detail=f"The requested quantity for {selected_product_name} is invalid")

    # A farmer may only quote a product that is actually present in their
    # own active farm inventory with positive sellable stock. A quote must
    # never be accepted merely because the product appears in the buyer RFQ
    # or because a cooperative has stock the farmer does not personally list.
    individual_supply = await _farmer_can_supply(str(current_user["_id"]), selected_product_name)
    individual_available = float(individual_supply.get("availableKg") or 0)
    if not individual_supply.get("canSupply") or individual_available <= 0:
        raise HTTPException(
            status_code=400,
            detail=f"You cannot quote {selected_product_name} because it is not listed in your farm inventory or has no available stock. Add the product and record available stock before submitting a quote.",
        )

    existing_query = {
        "rfqId": ObjectId(rfq_id),
        "farmerId": ObjectId(current_user["_id"]),
        "status": {"$ne": OFFER_DECLINED},
        "deletedAt": None,
    }
    # A farmer may submit one quote for each product line within the same RFQ.
    if len(product_lines) > 1:
        existing_query["rfqProductIndex"] = product_index
    existing = await offer_repo.find_one(existing_query)
    if existing:
        raise HTTPException(status_code=400, detail=f"You already have an active quote for {selected_product_name} in this RFQ")
    previously_declined = None
    if replacement_sourcing_open:
        previously_declined = await offer_repo.find_one({
            "rfqId": ObjectId(rfq_id),
            "farmerId": ObjectId(current_user["_id"]),
            "status": OFFER_DECLINED,
            "deletedAt": None,
        })

    qty = data.availableQuantityKg or data.minOrderKg or requested_quantity
    if float(qty) - requested_quantity > 0.001:
        raise HTTPException(status_code=400, detail=f"Quote quantity for {selected_product_name} cannot exceed the requested {requested_quantity:g} kg")
    ceiling = selected_line.get("priceCeilingPerKg") or selected_line.get("budgetMaxPerKg") or rfq.get("priceCeilingPerKg") or rfq.get("budgetMaxPerKg")
    # Prefer direct fulfilment whenever this farmer can meet the selected product line.
    # Use the cooperative only when the individual farmer is short and the active
    # cooperative members together can cover that same product requirement.
    cooperative = None
    cooperative_supply = {"canSupply": False, "availableKg": 0, "rows": []}
    if float(individual_supply.get("availableKg") or 0) < float(qty):
        cooperative = await _cooperative_context(str(current_user["_id"]))
        cooperative_supply = await _cooperative_can_supply(cooperative["_id"], selected_product_name) if cooperative else cooperative_supply
    if cooperative and float(cooperative_supply.get("availableKg") or 0) >= float(qty):
        supply_allocations = _build_cooperative_allocations(cooperative_supply["rows"], float(qty))
    elif float(qty) <= float(individual_supply.get("availableKg") or 0):
        supply_allocations = [{"farmerId": str(current_user["_id"]), "productId": individual_supply.get("productId"), "productName": selected_product_name, "quantityKg": float(qty)}]
    else:
        raise HTTPException(status_code=400, detail="Your available stock is insufficient and your cooperative cannot cover the full B2B quantity")
    if not supply_allocations:
        raise HTTPException(status_code=400, detail="Unable to allocate the requested quantity from available supply")
    offer = {
        "rfqId": ObjectId(rfq_id),
        "rfqNumber": rfq.get("rfqNumber"),
        "businessUserId": rfq.get("businessUserId"),
        "farmerId": ObjectId(current_user["_id"]),
        "cooperativeId": cooperative["_id"] if cooperative and len(supply_allocations) > 1 else None,
        "supplyAllocations": supply_allocations,
        "productName": selected_product_name,
        "rfqProductIndex": product_index,
        "requestedQuantityKg": requested_quantity,
        "pricePerKg": data.pricePerKg,
        "qualityGrade": (data.qualityGrade or "").strip() or None,
        "availableQuantityKg": float(data.availableQuantityKg) if data.availableQuantityKg else float(qty),
        "minOrderKg": data.minOrderKg,
        "deliveryCharge": float(data.deliveryCharge or 0),
        "deliveryMethod": data.deliveryMethod or DELIVERY_METHODS[0],
        "expectedDeliveryDate": data.expectedDeliveryDate,
        "message": data.message,
        "deliveryNote": data.deliveryNote,
        "aboveBudget": bool(ceiling and data.pricePerKg > ceiling),
        "status": OFFER_PENDING,
        "createdAt": datetime.utcnow(),
    }
    if replacement_sourcing_open:
        offer.update({
            "replacementResubmission": True,
            "replacementRequestContractId": rfq.get("replacementSourcingContractId"),
            "replacementScheduledDate": rfq.get("replacementSourcingScheduledDate"),
        })
    if previously_declined:
        history = list(previously_declined.get("replacementQuoteHistory") or [])
        history.append({
            "pricePerKg": previously_declined.get("pricePerKg"),
            "availableQuantityKg": previously_declined.get("availableQuantityKg"),
            "minOrderKg": previously_declined.get("minOrderKg"),
            "deliveryCharge": previously_declined.get("deliveryCharge"),
            "deliveryMethod": previously_declined.get("deliveryMethod"),
            "expectedDeliveryDate": previously_declined.get("expectedDeliveryDate"),
            "status": previously_declined.get("status"),
            "createdAt": previously_declined.get("createdAt"),
        })
        offer["replacementQuoteHistory"] = history
        await offer_repo.update({"_id": previously_declined["_id"]}, offer)
        offer_id = str(previously_declined["_id"])
        offer["_id"] = previously_declined["_id"]
    else:
        offer_id = await offer_repo.create(offer)
        if not offer_id:
            raise HTTPException(status_code=400, detail="Failed to submit offer")
        offer["_id"] = ObjectId(offer_id)
    offer["id"] = str(offer_id)

    farmer = await farmer_repository.find_one({"userId": ObjectId(current_user["_id"])})
    await NotificationService.create_in_app_notification(
        str(rfq.get("businessUserId")),
        NotificationType.PROMOTION,
        "New quote on your RFQ 💼",
        f"A farmer quoted ₹{data.pricePerKg}/kg for {selected_product_name} (RFQ {rfq.get('rfqNumber')}).",
        {"rfqId": rfq_id, "offerId": str(offer_id), "type": "b2b"},
        NotificationPriority.HIGH,
    )

    return {
        "success": True,
        "data": offer,
        "message": f"Quote submitted - {(farmer or {}).get('farmName') or 'Farm'} @ ₹{data.pricePerKg}/kg",
    }


@router.get("/rfqs/{rfq_id}/offers")
async def list_offers_for_rfq(
    rfq_id: str,
    current_user: dict = Depends(get_current_user),
):
    """List quotes on an RFQ (its business buyer, or the offering farmer)."""
    rfq = await rfq_repo.find_one({"_id": ObjectId(rfq_id), "deletedAt": None})
    if not rfq:
        raise HTTPException(status_code=404, detail="RFQ not found")

    can_view = (
        current_user.get("role") in ("admin", "super_admin")
        or str(rfq.get("businessUserId")) == str(current_user["_id"])
        or current_user.get("role") == "farmer"
    )
    if not can_view:
        raise HTTPException(status_code=403, detail="Not allowed to view offers")

    offers = await offer_repo.find_many(
        {"rfqId": ObjectId(rfq_id), "deletedAt": None},
        sort=[("pricePerKg", 1)],
    )
    for o in offers:
        o["id"] = str(o["_id"])
        o["farmerId"] = str(o.get("farmerId"))
        if o.get("rfqId"):
            o["rfqId"] = str(o["rfqId"])
        farmer = await farmer_repository.find_one({"userId": o["farmerId"]})
        if not farmer:
            try:
                farmer = await farmer_repository.find_one({"userId": ObjectId(o["farmerId"])})
            except Exception:
                farmer = None
        qty = float(o.get("availableQuantityKg") or o.get("minOrderKg") or 0)
        route = await _warehouse_route_for_b2b(farmer, rfq)
        distance_km = None
        fee_breakdown = None
        if route.get("available"):
            distance_km = round(
                float(route["farmToSourceKm"]) + float(route["warehouseTransferKm"]) + float(route["destinationToBuyerKm"]), 2
            )
            fee_breakdown = _calculate_warehouse_delivery_fee(route, qty)
        o["deliveryDistanceKm"] = distance_km
        o["deliveryFeeEstimate"] = fee_breakdown["total"] if fee_breakdown else None
        o["deliveryPricing"] = {
            "baseFee": B2B_DELIVERY_BASE_FEE,
            "ratePerKm": B2B_DELIVERY_RATE_PER_KM,
            "ratePerKg": B2B_DELIVERY_RATE_PER_KG,
            "route": route if route.get("available") else None,
            "breakdown": fee_breakdown,
        }
        o["deliveryFeeRequiresLocation"] = not route.get("available")
        o["deliveryFeeUnavailableReason"] = route.get("reason") if not route.get("available") else None
        o["totalPrice"] = round(
            float(o.get("pricePerKg") or 0) * qty + float(o["deliveryFeeEstimate"] or 0), 2
        ) if fee_breakdown else None
        o["farmerInfo"] = {
            "farmName": (farmer or {}).get("farmName"),
            "rating": (farmer or {}).get("rating"),
            "ratingCount": (farmer or {}).get("ratingCount") or 0,
            "isVerified": bool((farmer or {}).get("isVerified")),
            "city": (farmer or {}).get("city"),
        }
    return {"success": True, "data": {"offers": offers, "count": len(offers)}}


# ================== AWARD / ORDER ==================

class OfferAccept(BaseModel):
    quantityKg: Optional[float] = Field(None, gt=0)
    deliveryMethod: Optional[str] = None
    paymentMode: Optional[str] = None
    advanceAmount: Optional[float] = Field(None, ge=0)
    deliveryCharge: Optional[float] = Field(None, ge=0)
    notes: Optional[str] = None


class OfferBatchItem(BaseModel):
    offerId: str
    quantityKg: float = Field(..., gt=0)


class OfferBatchAccept(BaseModel):
    items: List[OfferBatchItem] = Field(..., min_length=1, max_length=50)
    idempotencyKey: str = Field(..., min_length=8, max_length=128)
    deliveryMethod: Optional[str] = "dedicated_transport"
    paymentMode: Optional[str] = "cod"
    advanceAmount: Optional[float] = Field(0, ge=0)
    deliveryCharge: Optional[float] = Field(None, ge=0)
    notes: Optional[str] = None


@router.post("/offers/accept-batch")
async def accept_offer_batch(
    data: OfferBatchAccept,
    current_user: dict = Depends(get_current_user),
):
    """Atomically accept multiple offers for a single RFQ.

    Every write (RFQ quantity reservation, offer status changes, orders and
    idempotency record) runs in one MongoDB transaction. A retry with the same
    key returns the committed result rather than creating duplicate orders.
    Requires MongoDB replica set/sharded-cluster transaction support.
    """
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only business accounts can accept offers")
    if len({item.offerId for item in data.items}) != len(data.items):
        raise HTTPException(status_code=400, detail="Each offer can only appear once in a batch")
    try:
        offer_ids = [ObjectId(item.offerId) for item in data.items]
    except Exception:
        raise HTTPException(status_code=404, detail="One or more offer IDs are invalid")

    db = MongoDB.db
    client = MongoDB.client
    if db is None or client is None:
        raise HTTPException(status_code=503, detail="Database is not ready")
    batches = db["b2b_acceptance_batches"]
    existing_batch = await batches.find_one({
        "businessUserId": ObjectId(current_user["_id"]),
        "idempotencyKey": data.idempotencyKey,
    })
    if existing_batch:
        prior_items = sorted(
            [(str(row.get("offerId")), round(float(row.get("quantityKg") or 0), 2)) for row in existing_batch.get("items", [])]
        )
        incoming_items = sorted([(item.offerId, round(float(item.quantityKg), 2)) for item in data.items])
        if prior_items != incoming_items:
            raise HTTPException(status_code=409, detail="This idempotency key was already used for a different selection. Keep the original selection to retry, or change the selection and submit again.")
        stored_orders = await order_repo.collection.find({"_id": {"$in": existing_batch.get("orderIds", [])}}).to_list(length=50)
        for order in stored_orders:
            order["id"] = str(order["_id"])
            order["offerId"] = str(order.get("offerId"))
        return {"success": True, "data": {"orders": stored_orders, "batchId": str(existing_batch["_id"]), "replayed": True}, "message": "Previously committed batch returned"}

    # All offers must belong to the same RFQ so the balance is reserved as one unit.
    offers = await offer_repo.collection.find({"_id": {"$in": offer_ids}, "deletedAt": None}).to_list(length=50)
    if len(offers) != len(offer_ids):
        raise HTTPException(status_code=404, detail="One or more offers no longer exist")
    rfq_ids = {str(offer.get("rfqId")) for offer in offers}
    if len(rfq_ids) != 1:
        raise HTTPException(status_code=400, detail="All selected offers must belong to the same RFQ")
    rfq_id = offers[0]["rfqId"]
    rfq = await rfq_repo.find_one({"_id": rfq_id, "deletedAt": None})
    if not rfq:
        raise HTTPException(status_code=404, detail="RFQ not found")
    if str(rfq.get("businessUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="Not your RFQ")
    await _maybe_close_rfq(rfq)
    if rfq.get("status") not in (RFQ_OPEN, RFQ_AWARDED):
        raise HTTPException(status_code=409, detail="RFQ is closed or cancelled")
    if rfq.get("replacementSourcingOpen"):
        raise HTTPException(
            status_code=409,
            detail="This recurring RFQ is collecting replacement quotes for a specific shortage. Do not accept quotes as a normal RFQ award; assign a replacement from the linked supply-contract shortage panel.",
        )
    product_lines = _rfq_product_lines(rfq)
    if not product_lines:
        raise HTTPException(status_code=409, detail="This RFQ has no valid product lines")
    requested_by_product = {
        index: _rfq_product_quantity(rfq, line)
        for index, line in enumerate(product_lines)
    }
    total_qty = sum(requested_by_product.values())
    accepted_by_product = {
        str(index): float(value or 0)
        for index, value in dict(rfq.get("acceptedProductQuantities") or {}).items()
    }
    if len(product_lines) == 1 and not accepted_by_product:
        accepted_by_product["0"] = float(rfq.get("acceptedQuantityKg") or 0)

    offers_by_id = {str(offer["_id"]): offer for offer in offers}
    requested_total = 0.0
    requested_for_batch: Dict[str, float] = {}
    order_specs = []
    for item in data.items:
        offer = offers_by_id[item.offerId]
        if offer.get("status") != OFFER_PENDING:
            raise HTTPException(status_code=409, detail=f"Offer {item.offerId} is no longer pending")
        product_index = offer.get("rfqProductIndex")
        try:
            product_index = int(product_index) if product_index is not None else None
        except (TypeError, ValueError):
            product_index = None
        offer_product_name = str(offer.get("productName") or "").strip().casefold()
        if product_index is None or product_index not in requested_by_product:
            product_index = next(
                (index for index, line in enumerate(product_lines)
                 if str(line.get("productName") or "").strip().casefold() == offer_product_name),
                0,
            )
        product_line = product_lines[product_index]
        product_name = str(product_line.get("productName") or "Product")
        requested_for_product = requested_by_product[product_index]
        already_accepted = accepted_by_product.get(str(product_index), 0.0)
        previously_selected = requested_for_batch.get(str(product_index), 0.0)
        remaining_for_product = max(0.0, requested_for_product - already_accepted - previously_selected)
        available = float(offer.get("availableQuantityKg") or offer.get("minOrderKg") or requested_for_product)
        qty = round(float(item.quantityKg), 2)
        if qty <= 0 or qty - available > 0.001:
            raise HTTPException(status_code=400, detail=f"Requested quantity exceeds {product_name} offer availability for {item.offerId} (maximum {available:g} kg)")
        if qty - remaining_for_product > 0.001:
            raise HTTPException(status_code=409, detail=f"Selected {qty:g} kg of {product_name}, but only {remaining_for_product:g} kg remains to source")
        requested_total += qty
        requested_for_batch[str(product_index)] = previously_selected + qty
        accept_data = OfferAccept(
            quantityKg=qty,
            deliveryMethod=data.deliveryMethod,
            paymentMode=data.paymentMode,
            advanceAmount=data.advanceAmount,
            deliveryCharge=data.deliveryCharge,
            notes=data.notes,
        )
        line_rfq = dict(rfq)
        line_rfq.update({
            "productName": product_name,
            "category": product_line.get("category") or rfq.get("category"),
            "qualityGrade": product_line.get("qualityGrade") or rfq.get("qualityGrade"),
            "priceCeilingPerKg": product_line.get("priceCeilingPerKg") or rfq.get("priceCeilingPerKg"),
            "budgetMinPerKg": product_line.get("budgetMinPerKg", rfq.get("budgetMinPerKg")),
            "budgetMaxPerKg": product_line.get("budgetMaxPerKg", rfq.get("budgetMaxPerKg")),
            "quantityKg": None if rfq.get("recurring") else requested_for_product,
            "quantityPerWeekKg": requested_for_product if rfq.get("recurring") else None,
            "products": [product_line],
        })
        order_specs.append((offer, qty, accept_data, product_index, product_line, line_rfq))
    if requested_total <= 0:
        raise HTTPException(status_code=400, detail="Batch quantity must be greater than zero")

    now = datetime.utcnow()
    # A recurring RFQ creates a contract, not an immediate fulfillment order.
    # The first B2B order must be created only by the schedule generator when due;
    # otherwise the accepted quote and the first schedule would create duplicate deliveries.
    order_docs = []
    if not rfq.get("recurring"):
        for offer, qty, accept_data, product_index, product_line, line_rfq in order_specs:
            order = await _build_order(line_rfq, offer, qty, accept_data)
            order["rfqProductIndex"] = product_index
            order["batchIdempotencyKey"] = data.idempotencyKey
            order["createdAt"] = now
            order_docs.append(order)

    # MongoDB multi-document transactions require a replica set. Detect a standalone
    # deployment early and return a precise setup message instead of the misleading
    # generic "batch outcome could not be confirmed" error.
    try:
        hello = await db.command("hello")
    except Exception as exc:
        logger.exception("Could not inspect MongoDB transaction capability")
        raise HTTPException(status_code=503, detail="Could not verify MongoDB transaction support. Check the MongoDB connection and logs.") from exc
    if not hello.get("setName") and not hello.get("msg") == "isdbgrid":
        raise HTTPException(
            status_code=503,
            detail=(
                "B2B offer acceptance requires MongoDB transactions, but this MongoDB "
                "server is running standalone. Configure MongoDB as a single-node replica "
                "set (for local development) or connect to a replica set/sharded cluster, "
                "then restart the backend. No batch acceptance was started."
            ),
        )

    session = await client.start_session()
    try:
        async with session:
            async with session.start_transaction():
                # Recheck ownership, RFQ status, and available balance inside the transaction.
                live_rfq = await rfq_repo.collection.find_one(
                    {"_id": rfq_id, "businessUserId": ObjectId(current_user["_id"]), "status": {"$in": [RFQ_OPEN, RFQ_AWARDED]}, "deletedAt": None},
                    session=session,
                )
                if not live_rfq:
                    raise HTTPException(status_code=409, detail="RFQ is no longer open for acceptance")
                if live_rfq.get("replacementSourcingOpen"):
                    raise HTTPException(
                        status_code=409,
                        detail="This RFQ is in replacement-only sourcing mode. Finish replacement assignment from the supply-contract shortage panel.",
                    )
                live_accepted = float(live_rfq.get("acceptedQuantityKg") or 0)
                live_product_acceptances = {
                    str(index): float(value or 0)
                    for index, value in dict(live_rfq.get("acceptedProductQuantities") or {}).items()
                }
                if len(product_lines) == 1 and not live_product_acceptances:
                    live_product_acceptances["0"] = live_accepted
                for product_key, selected_qty in requested_for_batch.items():
                    product_index = int(product_key)
                    line_total = requested_by_product[product_index]
                    already_accepted = live_product_acceptances.get(product_key, 0.0)
                    if already_accepted + selected_qty > line_total + 1e-9:
                        product_name = product_lines[product_index].get("productName") or "Product"
                        raise HTTPException(status_code=409, detail=f"RFQ balance changed for {product_name}. Remaining quantity: {max(0.0, line_total-already_accepted):g} kg")
                    live_product_acceptances[product_key] = already_accepted + selected_qty
                if live_accepted + requested_total > total_qty + 1e-9:
                    raise HTTPException(status_code=409, detail=f"RFQ balance changed. Remaining quantity: {max(0.0, total_qty-live_accepted):g} kg")
                reserve = await rfq_repo.collection.update_one(
                    {"_id": rfq_id, "businessUserId": ObjectId(current_user["_id"]), "status": {"$in": [RFQ_OPEN, RFQ_AWARDED]},
                     "$expr": {"$eq": [{"$ifNull": ["$acceptedQuantityKg", 0]}, live_accepted]}},
                    {"$inc": {"acceptedQuantityKg": requested_total},
                     "$push": {"awardedOfferIds": {"$each": offer_ids}},
                     "$set": {"acceptedProductQuantities": live_product_acceptances, "updatedAt": now}},
                    session=session,
                )
                if reserve.modified_count != 1:
                    raise HTTPException(status_code=409, detail="RFQ balance was claimed by another request; no orders were created")
                for offer, qty, _, product_index, _, _ in order_specs:
                    claim = await offer_repo.collection.update_one(
                        {"_id": offer["_id"], "status": OFFER_PENDING, "deletedAt": None},
                        {"$set": {"status": OFFER_ACCEPTED, "acceptedAt": now, "acceptedQuantityKg": qty, "updatedAt": now}},
                        session=session,
                    )
                    if claim.modified_count != 1:
                        raise HTTPException(status_code=409, detail="An offer was accepted concurrently; the whole batch was rolled back")
                # Reserve each farmer's contributed cooperative inventory in the same
                # transaction as RFQ acceptance and B2B order creation.
                cooperative_inventory_collection = db["cooperative_inventory"]
                for accepted_offer, accepted_qty, _, product_index, _, _ in order_specs:
                    if not accepted_offer.get("cooperativeId") or len(accepted_offer.get("supplyAllocations") or []) <= 1:
                        continue
                    allocated_total = 0.0
                    for line in accepted_offer.get("supplyAllocations") or []:
                        farmer_id = str(line.get("farmerId") or "")
                        product_id = str(line.get("productId") or "")
                        line_qty = round(float(line.get("quantityKg") or 0), 3)
                        if not ObjectId.is_valid(farmer_id) or not ObjectId.is_valid(product_id) or line_qty <= 0:
                            raise HTTPException(status_code=409, detail="Cooperative contribution allocation is invalid; no order was created")
                        reserved = await cooperative_inventory_collection.update_one(
                            {
                                "cooperativeId": accepted_offer["cooperativeId"],
                                "farmerId": ObjectId(farmer_id),
                                "productId": ObjectId(product_id),
                                "status": "active",
                                "deletedAt": None,
                                "$expr": {"$gte": [
                                    {"$subtract": [
                                        {"$ifNull": ["$availableQuantityKg", 0]},
                                        {"$ifNull": ["$reservedQuantityKg", 0]},
                                    ]},
                                    line_qty,
                                ]},
                            },
                            {"$inc": {"reservedQuantityKg": line_qty}, "$set": {"updatedAt": now}},
                            session=session,
                        )
                        if reserved.modified_count != 1:
                            raise HTTPException(status_code=409, detail=f"Cooperative stock changed for {line.get('productName') or 'a product'}; refresh the quote and retry")
                        allocated_total += line_qty
                    if abs(allocated_total - accepted_qty) > 0.02:
                        raise HTTPException(status_code=409, detail="Cooperative farmer allocations do not match the accepted B2B order quantity")
                if order_docs:
                    await order_repo.collection.insert_many(order_docs, ordered=True, session=session)
                # A recurring RFQ creates one pending supply agreement per accepted farmer quote.
                # The farmer must accept the contract before the scheduled-order generator can run.
                if live_rfq.get("recurring"):
                    for accepted_offer, accepted_qty, _, product_index, product_line, line_rfq in order_specs:
                        existing_contract = await contract_repo.collection.find_one(
                            {"rfqId": rfq_id, "offerId": accepted_offer["_id"], "deletedAt": None},
                            session=session,
                        )
                        if not existing_contract:
                            schedule_start = live_rfq.get("scheduleStartDate") or live_rfq.get("requiredDate") or now
                            schedule_end = live_rfq.get("scheduleEndDate")
                            await contract_repo.collection.insert_one({
                                "contractNumber": await _next_number("CTR", contract_repo),
                                "businessUserId": ObjectId(current_user["_id"]),
                                "farmerId": accepted_offer["farmerId"],
                                "farmerName": accepted_offer.get("farmName") or accepted_offer.get("farmerName") or "Farmer",
                                "businessName": ((await profile_repo.find_one({"userId": ObjectId(current_user["_id"]), "deletedAt": None})) or {}).get("companyName") or current_user.get("name") or "Business",
                                "rfqId": rfq_id,
                                "rfqNumber": live_rfq.get("rfqNumber"),
                                "offerId": accepted_offer["_id"],
                                "cropName": product_line.get("productName") or accepted_offer.get("productName") or live_rfq.get("productName"),
                                "rfqProductIndex": product_index,
                                "quantityPerDeliveryKg": float(accepted_qty),
                                "quantityPerMonthKg": float(accepted_qty),
                                "pricePerKg": float(accepted_offer.get("pricePerKg") or 0),
                                "frequency": live_rfq.get("recurrenceFrequency") or "weekly",
                                "recurrenceInterval": int(live_rfq.get("recurrenceInterval") or 1),
                                "startDate": schedule_start,
                                "endDate": schedule_end,
                                "durationMonths": max(1, int(((schedule_end - schedule_start).days / 30) if isinstance(schedule_end, datetime) and isinstance(schedule_start, datetime) else 1)),
                                "nextDeliveryAt": schedule_start,
                                "paymentTerms": live_rfq.get("paymentTerms") or "net_7",
                                "cancellationTerms": live_rfq.get("cancellationTerms"),
                                "deliveryAddress": live_rfq.get("deliveryAddress"),
                                "deliveryCity": live_rfq.get("deliveryCity"),
                                "deliveryState": live_rfq.get("deliveryState"),
                                "deliveryDistrict": live_rfq.get("deliveryDistrict"),
                                "deliveryLocation": live_rfq.get("deliveryLocation"),
                                "deliveryTimeSlot": live_rfq.get("deliveryTimeSlot"),
                                "status": "pending",
                                "generatedScheduleKeys": [],
                                "createdAt": now,
                                "updatedAt": now,
                                "deletedAt": None,
                            }, session=session)
                accepted_now = live_accepted + requested_total
                all_products_covered = all(
                    live_product_acceptances.get(str(index), 0.0) >= line_total - 1e-9
                    for index, line_total in requested_by_product.items()
                )
                if all_products_covered:
                    await rfq_repo.collection.update_one({"_id": rfq_id}, {"$set": {"status": RFQ_AWARDED, "updatedAt": now}}, session=session)
                    await offer_repo.collection.update_many(
                        {"rfqId": rfq_id, "_id": {"$nin": offer_ids}, "status": OFFER_PENDING},
                        {"$set": {"status": OFFER_DECLINED, "updatedAt": now}},
                        session=session,
                    )
                batch_doc = {
                    "businessUserId": ObjectId(current_user["_id"]),
                    "rfqId": rfq_id,
                    "idempotencyKey": data.idempotencyKey,
                    "orderIds": [order["_id"] for order in order_docs],
                    "offerIds": offer_ids,
                    "items": [{
                        "offerId": offer["_id"],
                        "quantityKg": qty,
                        "productIndex": product_index,
                        "productName": product_line.get("productName"),
                    } for offer, qty, _, product_index, product_line, _ in order_specs],
                    "quantityKg": requested_total,
                    "createdAt": now,
                }
                await batches.insert_one(batch_doc, session=session)
        for order in order_docs:
            order["id"] = str(order["_id"])
            order["offerId"] = str(order.get("offerId"))
        # Notifications are deliberately outside the transaction; notification failure
        # must not undo a committed procurement batch.
        orders_by_offer_id = {
            str(order.get("offerId")): order
            for order in order_docs
            if order.get("offerId")
        }
        for offer, qty, _, product_index, product_line, _ in order_specs:
            try:
                created_order = orders_by_offer_id.get(str(offer.get("_id")))
                notification_data = {
                    "rfqId": str(rfq_id),
                    "type": "b2b",
                    "batchKey": data.idempotencyKey,
                }
                if created_order:
                    notification_data["orderId"] = str(created_order.get("_id"))
                    notification_data["orderNumber"] = created_order.get("orderNumber")
                await NotificationService.create_in_app_notification(
                    str(offer.get("farmerId")), NotificationType.ORDER, "Offer accepted! 🎉",
                    f"Your quote for {offer.get('productName')} @ ₹{offer.get('pricePerKg')}/kg was accepted.",
                    notification_data,
                    NotificationPriority.HIGH,
                )
            except Exception:
                logger.exception("Batch committed but notification failed for offer %s", offer.get("_id"))
        return {"success": True, "data": {"orders": order_docs, "batchId": str(batch_doc["_id"]), "acceptedQuantityKg": round(requested_total, 2), "remainingQuantityKg": round(max(0.0, total_qty-accepted_now), 2), "replayed": False}, "message": "All selected offers accepted atomically"}
    except HTTPException:
        raise
    except Exception as exc:
        # A transaction can commit successfully while the HTTP response is lost,
        # or a concurrent retry can hit the unique idempotency index. Before
        # reporting failure, reconcile against the durable batch record. The
        # batch record and its orders are written in the same transaction, so a
        # visible record is proof that the whole batch committed.
        try:
            committed = await batches.find_one({
                "businessUserId": ObjectId(current_user["_id"]),
                "idempotencyKey": data.idempotencyKey,
            })
            if committed:
                committed_items = sorted(
                    (str(row.get("offerId")), round(float(row.get("quantityKg") or 0), 2))
                    for row in committed.get("items", [])
                )
                requested_items = sorted(
                    (item.offerId, round(float(item.quantityKg), 2))
                    for item in data.items
                )
                if committed_items != requested_items:
                    raise HTTPException(
                        status_code=409,
                        detail="This idempotency key belongs to a different batch selection.",
                    )
                recovered_orders = await order_repo.collection.find(
                    {"_id": {"$in": committed.get("orderIds", [])}}
                ).to_list(length=50)
                for recovered_order in recovered_orders:
                    recovered_order["id"] = str(recovered_order["_id"])
                    recovered_order["offerId"] = str(recovered_order.get("offerId"))
                if len(recovered_orders) == len(committed.get("orderIds", [])):
                    logger.warning(
                        "Recovered committed B2B acceptance batch after an ambiguous transaction response: %s",
                        data.idempotencyKey,
                    )
                    return {
                        "success": True,
                        "data": {
                            "orders": recovered_orders,
                            "batchId": str(committed["_id"]),
                            "acceptedQuantityKg": round(float(committed.get("quantityKg") or 0), 2),
                            "replayed": True,
                        },
                        "message": "Recovered previously committed batch; no duplicate orders were created",
                    }
        except HTTPException:
            raise
        except Exception:
            logger.exception("Could not reconcile B2B batch after transaction error")
        logger.exception("Atomic B2B offer batch failed; transaction should roll back")
        raise HTTPException(
            status_code=503,
            detail="Batch outcome could not be confirmed. Retry the exact same selection with the same idempotency key; committed batches are recovered without creating duplicate orders. MongoDB transactions require a replica set or sharded cluster.",
        ) from exc
    finally:
        await session.end_session()


@router.post("/offers/{offer_id}/accept")
async def accept_offer(
    offer_id: str,
    data: OfferAccept = Body(default=None),
    current_user: dict = Depends(get_current_user),
):
    """Compatibility endpoint routed through the atomic transaction path."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only business accounts can accept offers")
    try:
        offer_oid = ObjectId(offer_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Offer not found")
    offer = await offer_repo.find_one({"_id": offer_oid, "deletedAt": None})
    if not offer:
        raise HTTPException(status_code=404, detail="Offer not found")
    rfq = await rfq_repo.find_one({"_id": offer.get("rfqId"), "deletedAt": None})
    if not rfq:
        raise HTTPException(status_code=404, detail="RFQ not found")
    if str(rfq.get("businessUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="Not your RFQ")
    offer_product_index = offer.get("rfqProductIndex")
    try:
        offer_product_index = int(offer_product_index) if offer_product_index is not None else None
    except (TypeError, ValueError):
        offer_product_index = None
    offer_product_name = str(offer.get("productName") or "").strip().casefold()
    product_lines = _rfq_product_lines(rfq)
    selected_line = None
    if offer_product_index is not None and 0 <= offer_product_index < len(product_lines):
        selected_line = product_lines[offer_product_index]
    if selected_line is None:
        selected_line = next(
            (line for line in product_lines
             if str(line.get("productName") or "").strip().casefold() == offer_product_name),
            product_lines[0] if product_lines else {},
        )
    requested_for_offer = float(
        offer.get("requestedQuantityKg")
        or (_rfq_product_quantity(rfq, selected_line) if selected_line else _rfq_quantity(rfq))
    )
    default_quantity = (
        requested_for_offer
        if rfq.get("recurring")
        else float(offer.get("availableQuantityKg") or offer.get("minOrderKg") or requested_for_offer)
    )
    quantity = float(data.quantityKg) if data and data.quantityKg is not None else default_quantity
    stable_key = f"single-{offer_id}-{quantity:.2f}"
    batch_request = OfferBatchAccept(
        items=[OfferBatchItem(offerId=offer_id, quantityKg=quantity)],
        idempotencyKey=stable_key,
        deliveryMethod=(data.deliveryMethod if data and data.deliveryMethod else "dedicated_transport"),
        paymentMode=(data.paymentMode if data and data.paymentMode else "cod"),
        advanceAmount=(data.advanceAmount if data and data.advanceAmount is not None else 0),
        deliveryCharge=(data.deliveryCharge if data else None),
        notes=(data.notes if data else None),
    )
    result = await accept_offer_batch(batch_request, current_user)
    orders = result.get("data", {}).get("orders") or []
    order = orders[0] if orders else None
    if order:
        return {
            "success": True,
            "data": {
                "order": order,
                "offerId": offer_id,
                "remainingQuantityKg": result["data"].get("remainingQuantityKg"),
                "acceptedQuantityKg": result["data"].get("acceptedQuantityKg"),
                "replayed": result["data"].get("replayed", False),
            },
            "message": result.get("message", "Quote accepted; B2B order created"),
        }
    # Idempotent replay of older batches still returns their persisted order IDs.
    return result


@router.post("/orders/{order_id}/payment-intent")
async def create_b2b_payment_intent(
    order_id: str,
    payment_method: str = Body("razorpay", embed=True),
    current_user: dict = Depends(get_current_user),
):
    """Start payment for a B2B order through the shared verified payment pipeline."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only business buyers can pay B2B orders")
    order = await order_repo.get_by_id(order_id)
    if not order or str(order.get("businessUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=404, detail="B2B order not found")
    receipt_status = str((order.get("goodsReceipt") or {}).get("status") or "").lower()
    if receipt_status in ("dispute_open", "response_received"):
        raise HTTPException(
            status_code=409,
            detail="Online payment is paused while the goods-receipt dispute is unresolved. Review the supplier response and record an agreed resolution first.",
        )
    amount_due = _b2b_amount_due(order)
    if amount_due <= 0:
        raise HTTPException(status_code=400, detail="B2B order has no outstanding payment balance")
    if order.get("status") == ORDER_CANCELLED:
        raise HTTPException(status_code=400, detail="Cancelled orders cannot be paid")
    if payment_method not in ("razorpay", "card", "upi", "netbanking"):
        raise HTTPException(status_code=400, detail="Choose UPI, card, net banking or Razorpay for online payment")
    result = await PaymentService.create_payment_intent(
        order_id, amount_due, payment_method
    )
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return {"success": True, "data": result}


@router.post("/orders/{order_id}/verify-payment")
async def verify_b2b_payment(
    order_id: str,
    payment_id: str = Body(..., embed=True),
    razorpay_order_id: str = Body(..., embed=True),
    razorpay_payment_id: str = Body(..., embed=True),
    razorpay_signature: str = Body(..., embed=True),
    current_user: dict = Depends(get_current_user),
):
    """Verify B2B Razorpay payment and move the order to confirmed/fulfillment."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only business buyers can verify B2B payments")
    order = await order_repo.get_by_id(order_id)
    if not order or str(order.get("businessUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=404, detail="B2B order not found")
    payment = await payment_repo_for_b2b().get_by_id(payment_id)
    if (
        not payment
        or str(payment.get("userId")) != str(current_user["_id"])
        or str(payment.get("orderId") or "") != str(order.get("_id"))
        or str(payment.get("transactionId") or "") != str(razorpay_order_id)
    ):
        raise HTTPException(status_code=400, detail="Payment verification failed for this B2B order")
    verified = await PaymentService.verify_razorpay_payment(
        payment_id, razorpay_order_id, razorpay_payment_id, razorpay_signature
    )
    if not verified:
        raise HTTPException(status_code=400, detail="Payment verification failed")
    return {"success": True, "data": verified}


@router.post("/orders/group-payment-intent")
async def create_b2b_group_payment_intent(
    order_ids: List[str] = Body(..., embed=True),
    payment_method: str = Body("razorpay", embed=True),
    current_user: dict = Depends(get_current_user),
):
    """Create one verified payment intent for every outstanding order in a consolidated buyer RFQ."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only the purchasing business can pay this B2B order group")
    if payment_method not in ("razorpay", "card", "upi", "netbanking"):
        raise HTTPException(status_code=400, detail="Choose UPI, card, net banking or Razorpay")
    normalized_ids = list(dict.fromkeys(str(value).strip() for value in order_ids if str(value).strip()))
    if len(normalized_ids) < 2 or len(normalized_ids) > 25:
        raise HTTPException(status_code=400, detail="A consolidated payment must contain 2 to 25 original B2B order portions")
    if any(not ObjectId.is_valid(value) for value in normalized_ids):
        raise HTTPException(status_code=400, detail="One or more B2B order identifiers are invalid")

    buyer_id = str(current_user.get("_id") or "")
    orders = []
    for order_id in normalized_ids:
        order = await order_repo.get_by_id(order_id)
        if not order or str(order.get("businessUserId") or "") != buyer_id:
            raise HTTPException(status_code=404, detail="One or more B2B orders do not belong to your business account")
        if str(order.get("status") or "").lower() in (ORDER_CANCELLED,):
            raise HTTPException(status_code=409, detail=f"Cancelled order {order.get('orderNumber') or order_id} cannot be included in a combined payment")
        receipt_status = str((order.get("goodsReceipt") or {}).get("status") or "").lower()
        if receipt_status in ("dispute_open", "response_received"):
            raise HTTPException(status_code=409, detail=f"Resolve the goods-receipt issue for {order.get('orderNumber') or order_id} before paying the combined order")
        orders.append(order)

    def normalized_address(value: Any) -> str:
        if isinstance(value, str):
            return " ".join(value.lower().split())
        if not isinstance(value, dict):
            return ""
        parts = [
            value.get("addressLine1") or value.get("address_line1") or value.get("line1") or value.get("street"),
            value.get("addressLine2") or value.get("address_line2") or value.get("line2"),
            value.get("locality") or value.get("town") or value.get("city"),
            value.get("district") or value.get("districtName"),
            value.get("state"),
            value.get("postalCode") or value.get("pincode") or value.get("zipCode"),
        ]
        return " ".join(" ".join(str(part).lower().split()) for part in parts if part)

    def consolidation_identity(order: Dict[str, Any]) -> Tuple[str, ...]:
        buyer = str(order.get("businessUserId") or "")
        rfq = str(order.get("rfqId") or "")
        destination = str(
            order.get("destinationWarehouseId")
            or order.get("consolidationWarehouseId")
            or (
                order.get("currentWarehouseId")
                if str(order.get("currentWarehouseRole") or "").lower() == "destination"
                else ""
            )
            or order.get("warehouseId")
            or ""
        )
        recurring = bool(order.get("contractId") or order.get("scheduledDeliveryDate") or order.get("isRecurring"))
        order_type = "b2b_recurring" if recurring else "b2b_one_off"
        delivery_date = str(
            order.get("scheduledDeliveryDate") or order.get("deliveryDeadline")
            or order.get("requiredDate") or order.get("nextDeliveryAt")
            or order.get("createdAt") or ""
        )[:10]
        address = normalized_address(
            order.get("deliveryAddress") or order.get("shippingAddress")
            or order.get("businessAddress") or {}
        )
        slot = str(order.get("deliveryTimeSlot") or order.get("timeSlot") or "").strip().lower()
        return (order_type, buyer, rfq, destination, delivery_date, address, slot)

    identities = {consolidation_identity(order) for order in orders}
    reference_identity = consolidation_identity(orders[0])
    # Buyer, RFQ and destination are mandatory group keys. Date, address and
    # time slot may be blank on legacy orders; blank values still participate
    # in the equality check so only identically-missing fields can group.
    has_required_identity = bool(reference_identity[1] and reference_identity[2] and reference_identity[3])
    if len(identities) != 1 or not has_required_identity:
        raise HTTPException(
            status_code=409,
            detail="These orders do not share the same buyer, RFQ, destination warehouse, delivery type, date, address and time slot. Pay them separately.",
        )

    allocations = []
    for order in orders:
        due = _b2b_amount_due(order)
        if due > 0.009:
            allocations.append({"orderId": str(order["_id"]), "amount": due})
    if not allocations:
        raise HTTPException(status_code=400, detail="All product portions in this business order are already paid")

    result = await PaymentService.create_b2b_group_payment_intent(
        buyer_id,
        allocations,
        description=f"Consolidated B2B RFQ {orders[0].get('rfqNumber') or orders[0].get('orderNumber') or 'Business order'} ({len(allocations)} balances)",
    )
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return {
        "success": True,
        "data": result,
        "message": f"One online payment created for {len(allocations)} original B2B order portions.",
    }


@router.post("/orders/group-verify-payment")
async def verify_b2b_group_payment(
    payment_id: str = Body(..., embed=True),
    razorpay_order_id: str = Body(..., embed=True),
    razorpay_payment_id: str = Body(..., embed=True),
    razorpay_signature: str = Body(..., embed=True),
    current_user: dict = Depends(get_current_user),
):
    """Verify one Razorpay transaction and allocate it to each original B2B order."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only the purchasing business can verify this payment")
    payment = await payment_repo_for_b2b().get_by_id(payment_id)
    if (
        not payment
        or payment.get("paymentContext") != "b2b_group"
        or str(payment.get("userId") or "") != str(current_user.get("_id") or "")
        or str(payment.get("transactionId") or "") != str(razorpay_order_id)
    ):
        raise HTTPException(status_code=400, detail="Consolidated B2B payment verification failed")
    if payment.get("status") == "success" and payment.get("groupAllocationCompletedAt"):
        return {"success": True, "data": payment, "message": "Combined payment was already verified and allocated."}

    verified = await PaymentService.verify_razorpay_payment(
        payment_id, razorpay_order_id, razorpay_payment_id, razorpay_signature
    )
    if not verified:
        raise HTTPException(status_code=400, detail="Razorpay signature verification failed or payment allocation is incomplete")
    if verified.get("paymentContext") == "b2b_group" and verified.get("groupAllocationStatus") != "completed":
        raise HTTPException(status_code=500, detail="Payment was verified but one or more B2B order allocations need reconciliation. Do not retry payment; contact support.")
    return {
        "success": True,
        "data": verified,
        "message": "Combined payment verified and allocated to the original B2B orders.",
    }


def payment_repo_for_b2b():
    from app.repositories.payment_repository import payment_repository
    return payment_repository


# ================== ORDERS ==================

async def _farmer_b2b_order_owner_ids(current_user: Dict[str, Any]) -> List[Any]:
    """Resolve user and profile IDs used by current and legacy B2B order records."""
    raw_user_id = current_user.get("_id") or current_user.get("id")
    values: Dict[str, Any] = {}
    def add(value: Any) -> None:
        if value in (None, ""):
            return
        token = str(value)
        values[token] = value
        if ObjectId.is_valid(token):
            values[token] = ObjectId(token)
            values[f"str:{token}"] = token

    add(raw_user_id)
    user_token = str(raw_user_id or "")
    if user_token:
        try:
            farmer_profile = await farmer_repository.get_by_user_id(user_token)
        except Exception:
            farmer_profile = None
        if isinstance(farmer_profile, dict):
            add(farmer_profile.get("_id"))
            add(farmer_profile.get("userId"))
    return list(values.values())


async def _b2b_order_belongs_to_farmer(order: Dict[str, Any], owner_ids: List[Any]) -> bool:
    allowed = {str(value) for value in owner_ids if value not in (None, "")}
    if any(
        str(order.get(field) or "") in allowed
        for field in ("farmerId", "farmerUserId", "farmerProfileId", "farmerSourceId")
    ):
        return True

    # A few early B2B order records have an incomplete/legacy farmerId. The
    # accepted offer is the authoritative supplier relationship for that order.
    offer_id = order.get("offerId")
    try:
        offer_oid = offer_id if isinstance(offer_id, ObjectId) else ObjectId(str(offer_id))
    except Exception:
        return False
    offer = await offer_repo.find_one({"_id": offer_oid, "deletedAt": None})
    return bool(offer and str(offer.get("farmerId") or "") in allowed)


async def _enrich_order(o: Dict[str, Any]) -> None:
    previous_status = o.get("status")
    previous_quality_check = o.get("qualityCheck")
    previous_history = [
        dict(event) if isinstance(event, dict) else event
        for event in (o.get("statusHistory") or [])
    ]

    # Recover the farmer's real recurring-occurrence confirmation even when
    # an older order already has a partial history (for example, only the
    # creation event). The contract confirmation is authoritative evidence for
    # packed quantity, available stock, readiness, actor and timestamp.
    has_recurring_ready_event = any(
        isinstance(event, dict)
        and event.get("isDerived") is not True
        and (
            event.get("action") == "farmer_confirmed_ready_for_pickup"
            or (
                event.get("action") == "ready_for_pickup"
                and str(event.get("actorRole") or "").lower() == "farmer"
            )
        )
        for event in previous_history
    )
    if (
        not has_recurring_ready_event
        and o.get("contractId")
        and o.get("scheduledDeliveryDate")
        and not o.get("isReplacementSupply")
    ):
        try:
            contract_oid = ObjectId(str(o.get("contractId")))
        except Exception:
            contract_oid = None
        if contract_oid:
            contract = await contract_repo.find_one({"_id": contract_oid, "deletedAt": None})
            # Never attach one farmer's contract confirmation to a replacement
            # order created for another farmer for the same occurrence.
            if contract and _is_primary_recurring_occurrence(o, contract):
                confirmations = (contract or {}).get("deliveryConfirmations") or {}
                key = str(o.get("scheduledDeliveryDate"))[:10]
                confirmation = confirmations.get(key) if isinstance(confirmations, dict) else None
                if isinstance(confirmation, dict) and confirmation.get("readyForPickup") is True:
                    o["statusHistory"] = _build_recurring_ready_history(o, confirmation)

    _ensure_b2b_order_activity_history(o)
    if (
        str(o.get("status") or "") != str(previous_status or "")
        or str(o.get("qualityCheck") or "") != str(previous_quality_check or "")
        or o.get("statusHistory") != previous_history
    ):
        await order_repo.update({"_id": o["_id"]}, {
            "status": o.get("status"),
            "qualityCheck": o.get("qualityCheck"),
            "statusHistory": o.get("statusHistory") or [],
            "updatedAt": o.get("updatedAt") or datetime.utcnow(),
        })
    o["id"] = str(o["_id"])
    o["farmerId"] = str(o.get("farmerId"))
    if o.get("businessUserId"):
        o["businessUserId"] = str(o["businessUserId"])
    if o.get("rfqId"):
        o["rfqId"] = str(o["rfqId"])
    if o.get("offerId"):
        o["offerId"] = str(o["offerId"])
    farmer = await farmer_repository.find_one({"userId": o["farmerId"]})
    o["farmerInfo"] = {
        "farmName": (farmer or {}).get("farmName"),
        "rating": (farmer or {}).get("rating"),
        "isVerified": bool((farmer or {}).get("isVerified")),
        "city": (farmer or {}).get("city"),
    }
    profile = None
    if o.get("businessProfileId"):
        profile = await profile_repo.find_one({"_id": o["businessProfileId"]})
        o["businessProfileId"] = str(o["businessProfileId"])
    if not profile and o.get("businessUserId"):
        profile = await profile_repo.find_one({"userId": str(o["businessUserId"])})
    # The buyer's account is the authoritative fallback for contact details;
    # never expose the warehouse user's own phone number by mistake.
    buyer_user = None
    buyer_user_id = str(o.get("businessUserId") or "")
    if ObjectId.is_valid(buyer_user_id):
        buyer_user = await user_repository.get_by_id(buyer_user_id)
    business_phone = (
        (profile or {}).get("phone")
        or (profile or {}).get("phoneNumber")
        or (profile or {}).get("mobile")
        or (profile or {}).get("contactNumber")
        or (buyer_user or {}).get("phone")
        or (buyer_user or {}).get("phoneNumber")
        or (buyer_user or {}).get("mobile")
        or (buyer_user or {}).get("contactNumber")
    )
    o["businessInfo"] = {
        "businessName": (profile or {}).get("businessName") or (profile or {}).get("companyName") or (buyer_user or {}).get("name") or "Business buyer",
        "businessType": (profile or {}).get("businessType"),
        "city": (profile or {}).get("city"),
        "gstin": (profile or {}).get("gstin"),
        "phone": str(business_phone).strip() if business_phone else "",
        "isVerified": bool((profile or {}).get("isVerified")),
    }


@router.get("/orders")
async def list_b2b_orders(current_user: dict = Depends(get_current_user)):
    """List B2B purchase orders for the current business buyer or farmer."""
    role = current_user.get("role")
    if role == "business":
        match = {"businessUserId": ObjectId(current_user["_id"]), "deletedAt": None}
    elif role == "farmer":
        owner_ids = await _farmer_b2b_order_owner_ids(current_user)
        match = {
            "$and": [
                {"deletedAt": None},
                {"$or": [
                    {"farmerId": {"$in": owner_ids}},
                    {"farmerUserId": {"$in": owner_ids}},
                    {"farmerProfileId": {"$in": owner_ids}},
                    {"farmerSourceId": {"$in": owner_ids}},
                ]},
            ]
        }
    else:
        raise HTTPException(status_code=403, detail="Only business buyers and farmers can view B2B orders")

    orders = await order_repo.find_many(match, sort=[("startedAt", -1)], limit=200)
    if role == "farmer":
        # Recover orders linked to this farmer's accepted offers even when a
        # legacy order document has a profile ID in a different owner field.
        accepted_offers = await offer_repo.find_many(
            {
                "farmerId": {"$in": owner_ids},
                "status": OFFER_ACCEPTED,
                "deletedAt": None,
            },
            sort=[("updatedAt", -1)],
            limit=200,
        ) or []
        accepted_offer_ids = [offer["_id"] for offer in accepted_offers if offer.get("_id")]
        if accepted_offer_ids:
            linked_orders = await order_repo.find_many(
                {"offerId": {"$in": accepted_offer_ids}, "deletedAt": None},
                sort=[("startedAt", -1)],
                limit=200,
            ) or []
            orders_by_id = {str(order.get("_id")): order for order in orders}
            for linked_order in linked_orders:
                orders_by_id[str(linked_order.get("_id"))] = linked_order
            orders = sorted(
                orders_by_id.values(),
                key=lambda order: order.get("startedAt") or datetime.min,
                reverse=True,
            )[:200]
    for o in orders:
        await _enrich_order(o)
    return {"success": True, "data": {"orders": orders, "count": len(orders)}}



@router.get("/orders/{order_id}")
async def get_b2b_order(order_id: str, current_user: dict = Depends(get_current_user)):
    """Get one B2B order for its owning farmer or business buyer."""
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=404, detail="B2B order not found")
    role = str(current_user.get("role") or "").lower()
    if role == "farmer":
        owner_ids = await _farmer_b2b_order_owner_ids(current_user)
        ownership = {"$or": [
            {"farmerId": {"$in": owner_ids}},
            {"farmerUserId": {"$in": owner_ids}},
            {"farmerProfileId": {"$in": owner_ids}},
            {"farmerSourceId": {"$in": owner_ids}},
        ]}
    elif role == "business":
        ownership = {"businessUserId": ObjectId(str(current_user["_id"]))}
    else:
        raise HTTPException(status_code=403, detail="Only the farmer or business buyer can view this B2B order")
    order = await order_repo.find_one({
        "$and": [
            {"_id": ObjectId(order_id), "deletedAt": None},
            ownership,
        ]
    })
    if not order and role == "farmer":
        # For a legacy order with a mismatched farmerId, verify the accepted
        # offer's supplier identity before returning the order.
        candidate = await order_repo.find_one({
            "_id": ObjectId(order_id),
            "deletedAt": None,
        })
        if candidate and await _b2b_order_belongs_to_farmer(candidate, owner_ids):
            order = candidate
    if not order:
        raise HTTPException(status_code=404, detail="B2B order not found")
    await _enrich_order(order)
    return {"success": True, "data": order}


class OrderStatusUpdate(BaseModel):
    status: str
    qualityCheck: Optional[str] = None
    paymentStatus: Optional[str] = None
    packedQuantityKg: Optional[float] = Field(None, ge=0)
    qualityNotes: Optional[str] = None


class GoodsReceiptSubmit(BaseModel):
    receivedQuantityKg: float = Field(ge=0)
    acceptedQuantityKg: float = Field(ge=0)
    issues: List[str] = Field(default_factory=list)
    notes: Optional[str] = Field(None, max_length=3000)
    evidenceUrls: List[str] = Field(default_factory=list)


class GoodsReceiptFarmerResponse(BaseModel):
    proposal: str
    notes: str = Field(min_length=3, max_length=3000)
    evidenceUrls: List[str] = Field(default_factory=list)


class GoodsReceiptResolution(BaseModel):
    resolution: str
    notes: str = Field(min_length=3, max_length=3000)
    replacementReceivedQuantityKg: float = Field(0, ge=0)


def _validate_goods_receipt_evidence_urls(urls: List[str]) -> List[str]:
    if len(urls) > 5:
        raise HTTPException(status_code=400, detail="Attach no more than five evidence links.")
    clean_urls = []
    for raw_url in urls:
        url = str(raw_url or "").strip()
        if not url:
            continue
        if len(url) > 2048 or not re.match(r"^https?://", url, re.IGNORECASE):
            raise HTTPException(status_code=400, detail="Evidence links must be valid HTTP or HTTPS URLs.")
        clean_urls.append(url)
    return clean_urls


def _append_goods_receipt_history(
    order: Dict[str, Any],
    *,
    action: str,
    actor_role: str,
    actor_id: str,
    details: str,
    timestamp: datetime,
) -> List[Dict[str, Any]]:
    history = _ensure_b2b_order_activity_history(order)
    history.append({
        "status": str(order.get("status") or ORDER_DELIVERED),
        "previousStatus": str(order.get("status") or ORDER_DELIVERED),
        "action": action,
        "eventType": action,
        "title": action.replace("_", " ").title(),
        "description": details,
        "details": details,
        "actorRole": actor_role,
        "actorId": actor_id,
        "timestamp": timestamp,
    })
    return history


@router.put("/orders/{order_id}/status")
async def update_order_status(
    order_id: str,
    data: OrderStatusUpdate,
    current_user: dict = Depends(get_current_user),
):
    """Advance a B2B order along its lifecycle. Farmers prepare/dispatch/deliver;
    the business buyer confirms receipt (completed) and may cancel while confirmed."""
    order = await order_repo.find_one({"_id": ObjectId(order_id), "deletedAt": None})
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    _ensure_b2b_order_activity_history(order)
    if data.paymentStatus is not None:
        raise HTTPException(
            status_code=400,
            detail="Payment status cannot be changed through the order-status endpoint. Use verified payment checkout or COD settlement.",
        )
    role = current_user.get("role")
    if role == "farmer":
        owner_ids = await _farmer_b2b_order_owner_ids(current_user)
        if not await _b2b_order_belongs_to_farmer(order, owner_ids):
            raise HTTPException(status_code=403, detail="Not your order")
    if role == "business" and str(order.get("businessUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="Not your order")
    if role not in ("farmer", "business"):
        raise HTTPException(status_code=403, detail="Only the farmer or business buyer can update this order")

    current = order.get("status")
    if current == ORDER_CANCELLED:
        raise HTTPException(status_code=400, detail="Order is already cancelled")
    if current == ORDER_COMPLETED:
        raise HTTPException(status_code=400, detail="Order is already completed")

    event_time = datetime.utcnow()
    update: Dict[str, Any] = {"status": data.status, "updatedAt": event_time}
    # Persist a customer-visible audit trail on the original B2B order. Every
    # role action adds a timeline event so the business buyer can track the
    # whole process without depending on separate pickup/transfer collections.
    actor_id = str(current_user.get("_id") or current_user.get("id") or "")
    def add_status_history(target: Dict[str, Any], *, event_status: Optional[str] = None, details: Optional[str] = None) -> None:
        history = list(order.get("statusHistory") or [])
        history.append({
            "status": event_status or data.status,
            "previousStatus": current,
            "action": event_status or data.status,
            "actorRole": str(role or "unknown"),
            "actorId": actor_id,
            "details": details or data.qualityNotes or "",
            "timestamp": event_time,
        })
        target["statusHistory"] = history

    if data.status == ORDER_CANCELLED:
        if current != ORDER_CONFIRMED:
            raise HTTPException(status_code=400, detail="Only confirmed orders can be cancelled")
        update["cancelledAt"] = event_time
        add_status_history(update, details="Order cancelled")
        await order_repo.update({"_id": order["_id"]}, update)

        # If a replacement order is cancelled before preparation begins, reopen
        # the contract shortage so the business cannot mistake the missing
        # quantity for secured supply and can choose another pending RFQ quote.
        if order.get("isReplacementSupply") and order.get("contractId") and order.get("scheduledDeliveryDate"):
            contract_id = order.get("contractId")
            try:
                contract_oid = ObjectId(str(contract_id))
            except Exception:
                contract_oid = None
            if contract_oid:
                contract = await contract_repo.find_one({"_id": contract_oid, "deletedAt": None})
                reopened = False
                schedule_key = str(order.get("scheduledDeliveryDate"))[:10]
                if contract:
                    confirmations = dict(contract.get("deliveryConfirmations") or {})
                    confirmation = confirmations.get(schedule_key)
                    if (
                        isinstance(confirmation, dict)
                        and str(confirmation.get("replacementOrderId") or "") == str(order["_id"])
                        and confirmation.get("status") == "replacement_assigned"
                    ):
                        notes = str(confirmation.get("resolutionNotes") or "").strip()
                        cancellation_note = f"Replacement order {order.get('orderNumber') or order['_id']} was cancelled before preparation."
                        confirmation.update({
                            "status": "backup_required",
                            "resolution": "replacement_cancelled",
                            "resolutionNotes": f"{notes} {cancellation_note}".strip(),
                            "replacementCancelledAt": event_time,
                            "updatedAt": event_time,
                        })
                        confirmations[schedule_key] = confirmation
                        await contract_repo.update({"_id": contract_oid}, {
                            "deliveryConfirmations": confirmations,
                            "latestDeliveryStatus": "backup_required",
                            "latestDeliveryDate": schedule_key,
                            "updatedAt": event_time,
                        })
                        reopened = True
                # Only reopen a quote if this order was the active replacement
                # attached to the current contract occurrence.
                offer_id = order.get("offerId")
                if reopened and offer_id:
                    try:
                        await offer_repo.collection.update_one(
                            {
                                "_id": ObjectId(str(offer_id)),
                                "status": OFFER_ACCEPTED,
                                "replacementForContractId": contract_oid,
                                "replacementScheduledDate": schedule_key,
                            },
                            {
                                "$set": {"status": OFFER_PENDING, "updatedAt": event_time},
                                "$unset": {
                                    "acceptedQuantityKg": "",
                                    "acceptedAt": "",
                                    "replacementForContractId": "",
                                    "replacementScheduledDate": "",
                                },
                            },
                        )
                    except Exception as exc:
                        logger.warning("Could not reopen quote after replacement order cancellation %s: %s", order.get("orderNumber"), exc)

        other = str(order.get("businessUserId")) if role == "farmer" else str(order.get("farmerId"))
        await NotificationService.create_in_app_notification(
            other, NotificationType.ORDER, "B2B order cancelled",
            f"Order {order.get('orderNumber')} ({order.get('productName')}) was cancelled.",
            {"orderId": order_id, "type": "b2b"}, NotificationPriority.HIGH,
        )
        return {"success": True, "message": "Order cancelled"}

    if role == "farmer":
        if current not in ORDER_FLOW or data.status not in ORDER_FLOW:
            raise HTTPException(status_code=400, detail="Invalid status")

        # Quality approval is a decision within the quality_check stage, not a
        # status transition. Keep the order there until the farmer explicitly
        # marks it ready_for_pickup.
        if current == ORDER_QUALITY_CHECK and data.status == ORDER_QUALITY_CHECK:
            if data.qualityCheck not in ("passed", "failed"):
                raise HTTPException(status_code=400, detail="Choose passed or failed for the quality check.")
            update["qualityCheck"] = data.qualityCheck
            if data.qualityNotes:
                update["qualityNotes"] = data.qualityNotes
            add_status_history(update, event_status="quality_check", details=f"Quality check {data.qualityCheck}" + (f": {data.qualityNotes}" if data.qualityNotes else ""))
            await order_repo.update({"_id": order["_id"]}, update)
            return {"success": True, "message": f"Quality check marked {data.qualityCheck}"}

        nxt = ORDER_FLOW[ORDER_FLOW.index(current) + 1] if current in ORDER_FLOW and ORDER_FLOW.index(current) < len(ORDER_FLOW) - 1 else None
        if data.status != nxt:
            raise HTTPException(status_code=400, detail=f"Invalid transition from {current} to {data.status}")
        if data.status == ORDER_QUALITY_CHECK:
            # Accept camelCase and snake_case payloads. Older frontend builds may
            # send the snake_case form; when no explicit quantity arrives, use the
            # accepted order quantity as the default packed quantity shown in UI.
            raw_packed_quantity = (
                data.packedQuantityKg
                if data.packedQuantityKg is not None
                else order.get("packedQuantityKg", order.get("quantityKg"))
            )
            if raw_packed_quantity is None:
                raise HTTPException(
                    status_code=400,
                    detail="Packed quantity is missing. Enter the actual packed quantity and try again.",
                )
            if float(raw_packed_quantity) <= 0:
                raise HTTPException(status_code=400, detail="Packed quantity must be greater than zero.")
            update["packedQuantityKg"] = round(float(raw_packed_quantity), 2)
            update["qualityCheck"] = "pending"
            if data.qualityNotes:
                update["qualityNotes"] = data.qualityNotes
        if data.status == ORDER_READY_FOR_PICKUP:
            if order.get("qualityCheck") != "passed":
                raise HTTPException(status_code=400, detail="Pass the quality check before marking this order ready for pickup.")
            # Never let a one-time B2B order with a shortage enter pickup as if
            # the full contracted quantity were packed. Partial delivery requires
            # an explicit business-side resolution before warehouse collection.
            required_quantity = float(order.get("quantityKg") or 0)
            packed_quantity = float(order.get("packedQuantityKg") or 0)
            if required_quantity > 0 and packed_quantity + 1e-6 < required_quantity:
                raise HTTPException(
                    status_code=409,
                    detail=f"Packed quantity is {packed_quantity:g} kg but the order requires {required_quantity:g} kg. Record and resolve the shortage with the business before marking ready for pickup.",
                )
            # Orders may enter the claimable pickup queue before a warehouse
            # is selected. The warehouse that assigns the registered pickup team
            # becomes the operational source warehouse. If a warehouse is already
            # specified, validate it rather than silently accepting a stale ID.
            pickup_warehouse_id = str(
                order.get("pickupWarehouseId")
                or order.get("assignedWarehouseId")
                or order.get("sourceWarehouseId")
                or order.get("warehouseId")
                or order.get("receivingWarehouseId")
                or ""
            )
            if pickup_warehouse_id:
                if not ObjectId.is_valid(pickup_warehouse_id):
                    raise HTTPException(
                        status_code=409,
                        detail="The configured pickup warehouse ID is invalid. Clear or correct the warehouse assignment before continuing.",
                    )
                pickup_warehouse = await warehouse_repo.find_one({
                    "_id": ObjectId(pickup_warehouse_id), "deletedAt": None
                })
                if not pickup_warehouse:
                    raise HTTPException(
                        status_code=409,
                        detail="The configured pickup warehouse is not registered. Correct the warehouse assignment or let a warehouse claim this order from the pickup queue.",
                    )
                update["pickupWarehouseId"] = pickup_warehouse_id
        if data.status == ORDER_PICKED_UP:
            update["pickedUpAt"] = datetime.utcnow()
        if data.status == ORDER_WAREHOUSE_RECEIVED:
            update["warehouseReceivedAt"] = datetime.utcnow()
        if data.status == ORDER_DISPATCHED:
            if data.qualityCheck != "passed":
                raise HTTPException(status_code=400, detail="Pass the quality check before dispatching this B2B order.")
            update["qualityCheck"] = "passed"
            if data.qualityNotes:
                update["qualityNotes"] = data.qualityNotes
        if data.status == ORDER_DELIVERED:
            update["deliveredAt"] = event_time
        add_status_history(update, details=data.qualityNotes or "")
        await order_repo.update({"_id": order["_id"]}, update)

        # Publish a farmer-marked B2B order to the existing delivery-partner
        # pickup-route queue. That queue reads warehouse_pickup_routes, so merely
        # changing b2b_orders.status leaves the order invisible to pickup partners.
        if data.status == ORDER_READY_FOR_PICKUP:
            pickup_warehouse_id = str(
                order.get("pickupWarehouseId")
                or order.get("assignedWarehouseId")
                or order.get("sourceWarehouseId")
                or order.get("warehouseId")
                or order.get("receivingWarehouseId")
                or ""
            )
            if pickup_warehouse_id and ObjectId.is_valid(pickup_warehouse_id):
                pickup_warehouse = await warehouse_repo.find_one({
                    "_id": ObjectId(pickup_warehouse_id), "deletedAt": None
                })
                if pickup_warehouse:
                    existing_route = await warehouse_pickup_route_repository.find_one({
                        "b2bOrderId": str(order["_id"]), "deletedAt": None,
                        "status": {"$nin": ["cancelled", "closed", "archived"]},
                    })
                    if not existing_route:
                        now = datetime.utcnow()
                        farmer_doc = None
                        farmer_id = str(order.get("farmerId") or "")
                        if ObjectId.is_valid(farmer_id):
                            farmer_doc = await farmer_repository.find_one({"_id": ObjectId(farmer_id), "deletedAt": None})
                        farmer_location = (
                            (farmer_doc or {}).get("location")
                            or (farmer_doc or {}).get("farmLocation")
                            or (farmer_doc or {}).get("address")
                            or {}
                        )
                        if isinstance(farmer_location, str):
                            farmer_location = {"formattedAddress": farmer_location}
                        farmer_name = (
                            (farmer_doc or {}).get("farmName")
                            or (farmer_doc or {}).get("ownerName")
                            or (farmer_doc or {}).get("name")
                            or order.get("farmerName")
                            or "Farmer"
                        )
                        quantity = float(order.get("packedQuantityKg") or order.get("quantityKg") or order.get("quantity") or 0)
                        order_number = str(order.get("orderNumber") or order.get("orderNo") or f"B2B-{str(order['_id'])[-6:]}")
                        # The warehouse Farm Collection queue reads warehouse_collections,
                        # while the partner route page reads warehouse_pickup_routes.
                        # Create one collection job so the same B2B order appears in both.
                        collection_jobs = await warehouse_collection_repository.get_by_order(str(order["_id"]), "b2b")
                        collection_job = next(
                            (job for job in collection_jobs if str(job.get("status") or "") not in
                             ("collected", "departed_farm", "arrived_warehouse", "cancelled")),
                            None,
                        )
                        collection_id = str(collection_job.get("_id")) if collection_job else None
                        if not collection_job:
                            collection_id = await warehouse_collection_repository.create_job({
                                "warehouseId": ObjectId(pickup_warehouse_id),
                                "orderId": order["_id"],
                                "b2bOrderId": str(order["_id"]),
                                "orderNumber": order_number,
                                "farmerId": ObjectId(farmer_id) if ObjectId.is_valid(farmer_id) else None,
                                "farmerName": farmer_name,
                                "productName": order.get("productName") or "B2B produce",
                                "quantity": quantity,
                                "pickupLocation": farmer_location if isinstance(farmer_location, dict) else {},
                                "pickupAddress": (
                                    (farmer_doc or {}).get("farmAddress")
                                    or (farmer_doc or {}).get("address")
                                    or order.get("farmAddress")
                                    or "Farm address not provided"
                                ),
                                "collectionType": "b2b",
                                "status": "ready_for_pickup",
                                "createdFrom": "b2b_order",
                            })
                        await warehouse_pickup_route_repository.create_route({
                            "routeNumber": order_number + "-PICKUP",
                            "routeDate": now.strftime("%Y-%m-%d"),
                            "warehouseId": ObjectId(pickup_warehouse_id),
                            "status": "offered",
                            "routeType": "b2b_farm_pickup",
                            "isB2BPickup": True,
                            "b2bOrderId": str(order["_id"]),
                            "orderIds": [str(order["_id"])],
                            "totalStops": 1,
                            "totalOrders": 1,
                            "totalQuantity": quantity,
                            "stops": [{
                                "sequence": 1,
                                "farmKey": f"b2b:{str(order['_id'])}",
                                "b2bOrderId": str(order["_id"]),
                                "collectionId": collection_id,
                                "orderId": str(order["_id"]),
                                "orderNumber": order_number,
                                "farmerId": farmer_id or None,
                                "farmerName": farmer_name,
                                "productName": order.get("productName") or "B2B produce",
                                "quantity": quantity,
                                "status": "ready_for_pickup",
                                "pickupAddress": (
                                    (farmer_doc or {}).get("farmAddress")
                                    or (farmer_doc or {}).get("address")
                                    or order.get("farmAddress")
                                    or "Farm address not provided"
                                ),
                                "pickupLocation": farmer_location if isinstance(farmer_location, dict) else {},
                                "orders": [{
                                    "b2bOrderId": str(order["_id"]),
                                    "collectionId": collection_id,
                                    "orderId": str(order["_id"]),
                                    "orderNumber": order_number,
                                    "farmerId": farmer_id or None,
                                    "farmerName": farmer_name,
                                    "productName": order.get("productName") or "B2B produce",
                                    "quantity": quantity,
                                    "status": "ready_for_pickup",
                                    "pickupAddress": (
                                        (farmer_doc or {}).get("farmAddress")
                                        or (farmer_doc or {}).get("address")
                                        or order.get("farmAddress")
                                        or "Farm address not provided"
                                    ),
                                    "pickupLocation": farmer_location if isinstance(farmer_location, dict) else {},
                                }],
                            }],
                            "createdBy": ObjectId(str(current_user["_id"])) if ObjectId.is_valid(str(current_user.get("_id") or "")) else None,
                            "createdAt": now,
                        })
            else:
                logger.warning(
                    "B2B order %s is ready for pickup but has no valid assigned/source warehouse; "
                    "it cannot be offered on the warehouse pickup routes page until a warehouse is assigned.",
                    str(order.get("_id")),
                )

        if data.status in (ORDER_DISPATCHED, ORDER_DELIVERED):
            await NotificationService.create_in_app_notification(
                str(order.get("businessUserId")), NotificationType.ORDER,
                f"B2B order {data.status.replace('_', ' ')} 🚚",
                f"Order {order.get('orderNumber')} ({order.get('productName')}) is now {data.status.replace('_', ' ')}.",
                {"orderId": order_id, "type": "b2b"}, NotificationPriority.HIGH,
            )
        return {"success": True, "message": f"Order updated to {data.status}"}

    # business role
    if data.status == ORDER_COMPLETED:
        if current != ORDER_DELIVERED:
            raise HTTPException(status_code=400, detail="You can mark the order completed only after delivery")
        receipt = order.get("goodsReceipt") or {}
        receipt_status = str(receipt.get("status") or "").lower()
        if receipt_status not in ("accepted", "resolved"):
            raise HTTPException(
                status_code=409,
                detail="Record and accept the delivered goods receipt before completing this order. Open a dispute first if quantity or quality does not match.",
            )
        update["completedAt"] = event_time
        update["invoiceIssuedAt"] = order.get("invoiceIssuedAt") or event_time
        update["completedBy"] = actor_id
        # Completing receipt is not proof of payment collection. Payment state
        # remains unchanged until verified online payment or COD settlement.
        add_status_history(
            update,
            event_status=ORDER_COMPLETED,
            details="Business confirmed receipt and marked the delivered B2B order completed.",
        )
        await order_repo.update({"_id": order["_id"]}, update)
        await NotificationService.create_in_app_notification(
            str(order.get("farmerId")), NotificationType.ORDER, "Order completed & settled ✅",
            f"Order {order.get('orderNumber')} was received and settled (₹{order.get('totalAmount')}).",
            {"orderId": order_id, "type": "b2b"}, NotificationPriority.HIGH,
        )
        return {"success": True, "message": "Order completed"}

    raise HTTPException(status_code=400, detail="Business buyers can only complete or cancel orders")


@router.post("/orders/{order_id}/goods-receipt")
async def submit_b2b_goods_receipt(
    order_id: str,
    data: GoodsReceiptSubmit,
    current_user: dict = Depends(get_current_user),
):
    """Record business-side quantity and quality inspection for a delivered B2B order.

    The business can inspect after the assigned delivery partner starts the
    final-mile journey. Acceptance authorizes the partner to confirm handover;
    only then can the business complete the order. Discrepancies open a dispute.
    Payment balances are never changed by this endpoint.
    """
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only the purchasing business can inspect a B2B delivery")
    try:
        order_oid = ObjectId(order_id)
    except Exception:
        raise HTTPException(status_code=404, detail="B2B order not found")

    order = await order_repo.find_one({
        "_id": order_oid,
        "businessUserId": ObjectId(current_user["_id"]),
        "deletedAt": None,
    })
    if not order:
        raise HTTPException(status_code=404, detail="B2B order not found")
    if str(order.get("status") or "").lower() != ORDER_IN_TRANSIT or not order.get("finalDeliveryStartedAt"):
        raise HTTPException(status_code=409, detail="Goods receipt can be recorded only after the assigned delivery partner starts the final-mile journey")
    if order.get("goodsReceipt"):
        raise HTTPException(status_code=409, detail="A goods receipt or quality dispute has already been recorded for this order")

    requested_quantity = float(order.get("quantityKg") or order.get("quantity") or 0)
    received_quantity = float(data.receivedQuantityKg)
    accepted_quantity = float(data.acceptedQuantityKg)
    if requested_quantity <= 0:
        raise HTTPException(status_code=409, detail="The saved order quantity is missing; contact support before recording receipt")
    if received_quantity > requested_quantity + 1e-6:
        raise HTTPException(status_code=400, detail=f"Received quantity cannot exceed the ordered quantity ({requested_quantity:g} kg)")
    if accepted_quantity > received_quantity + 1e-6:
        raise HTTPException(status_code=400, detail="Accepted quantity cannot exceed the received quantity")

    allowed_issues = {
        "missing_quantity",
        "rejected_quantity",
        "quality_issue",
        "damaged_goods",
        "wrong_product",
        "packaging_issue",
    }
    issues = list(dict.fromkeys(str(issue).strip().lower() for issue in data.issues if str(issue).strip()))
    unsupported = [issue for issue in issues if issue not in allowed_issues]
    if unsupported:
        raise HTTPException(status_code=400, detail=f"Unsupported goods-receipt issue: {unsupported[0]}")
    if received_quantity + 1e-6 < requested_quantity:
        issues.append("missing_quantity") if "missing_quantity" not in issues else None
    if accepted_quantity + 1e-6 < received_quantity:
        issues.append("rejected_quantity") if "rejected_quantity" not in issues else None
    if accepted_quantity + 1e-6 < requested_quantity and not issues:
        issues.append("quantity_discrepancy")

    evidence_urls = _validate_goods_receipt_evidence_urls(data.evidenceUrls)
    now = datetime.utcnow()
    actor_id = str(current_user.get("_id") or "")
    has_discrepancy = bool(issues) or accepted_quantity + 1e-6 < requested_quantity
    receipt_status = "dispute_open" if has_discrepancy else "accepted"
    receipt = {
        "status": receipt_status,
        "requestedQuantityKg": round(requested_quantity, 2),
        "receivedQuantityKg": round(received_quantity, 2),
        "acceptedQuantityKg": round(accepted_quantity, 2),
        "issueTypes": issues,
        "notes": str(data.notes or "").strip(),
        "evidenceUrls": evidence_urls,
        "submittedBy": actor_id,
        "submittedAt": now,
        "updatedAt": now,
    }
    update: Dict[str, Any] = {
        "goodsReceipt": receipt,
        "updatedAt": now,
    }
    history = _append_goods_receipt_history(
        order,
        action="goods_receipt_dispute_reported" if has_discrepancy else "goods_receipt_accepted",
        actor_role="business",
        actor_id=actor_id,
        details=(
            f"Business received {received_quantity:g} kg and accepted {accepted_quantity:g} kg "
            f"from {requested_quantity:g} kg ordered."
            + (f" Issues: {', '.join(issues)}." if issues else " Quantity and quality accepted in full.")
            + (f" Notes: {receipt['notes']}" if receipt["notes"] else "")
        ),
        timestamp=now,
    )
    update["statusHistory"] = history

    if not has_discrepancy:
        update["businessReceiptConfirmedAt"] = now
        update["businessReceiptConfirmedBy"] = actor_id
        history.append({
            "status": ORDER_IN_TRANSIT,
            "previousStatus": ORDER_IN_TRANSIT,
            "action": "business_confirmed_goods_receipt",
            "eventType": "business_goods_receipt_confirmed",
            "title": "Business accepted goods receipt",
            "description": "The business accepted the delivered quantity and quality. The assigned delivery partner can now confirm the handover.",
            "details": "Business confirmed full goods receipt. Final delivery partner confirmation is now enabled.",
            "actorRole": "business",
            "actorId": actor_id,
            "timestamp": now,
        })

    saved = await order_repo.update({
        "_id": order_oid,
        "businessUserId": ObjectId(current_user["_id"]),
        "status": ORDER_IN_TRANSIT,
        "finalDeliveryStartedAt": {"$exists": True, "$ne": None},
        "goodsReceipt": {"$exists": False},
    }, update)
    if not saved:
        raise HTTPException(status_code=409, detail="The order changed while goods receipt was being saved. Refresh and try again.")

    farmer_id = str(order.get("farmerId") or "")
    if farmer_id:
        try:
            await NotificationService.create_in_app_notification(
                farmer_id,
                NotificationType.ORDER,
                "B2B delivery inspection recorded",
                (
                    f"The business accepted the full delivery for {order.get('orderNumber')}."
                    if not has_discrepancy
                    else f"The business reported a quantity or quality issue for {order.get('orderNumber')}. Open your B2B orders and respond to the goods-receipt dispute."
                ),
                {"orderId": order_id, "type": "b2b", "goodsReceipt": True},
                NotificationPriority.HIGH,
                mandatory=True,
            )
        except Exception:
            logger.exception("Could not notify farmer about B2B goods receipt for order %s", order_id)

    return {
        "success": True,
        "message": (
            "Business receipt confirmed. The assigned delivery partner can now confirm the handover."
            if not has_discrepancy
            else "Goods receipt saved. The order is on hold while the supplier responds to the dispute."
        ),
        "data": {
            "goodsReceipt": receipt,
            "orderStatus": ORDER_IN_TRANSIT,
            "paymentStatus": order.get("paymentStatus") or PAYMENT_PENDING,
            "amountDue": _b2b_amount_due(order),
        },
    }


@router.post("/orders/{order_id}/goods-receipt/respond")
async def respond_to_b2b_goods_receipt_dispute(
    order_id: str,
    data: GoodsReceiptFarmerResponse,
    current_user: dict = Depends(get_current_user),
):
    """Let the supplying farmer respond to the buyer's documented discrepancy."""
    if current_user.get("role") != "farmer":
        raise HTTPException(status_code=403, detail="Only the supplying farmer can respond to this goods-receipt dispute")
    try:
        order_oid = ObjectId(order_id)
    except Exception:
        raise HTTPException(status_code=404, detail="B2B order not found")
    order = await order_repo.find_one({
        "_id": order_oid,
        "farmerId": ObjectId(current_user["_id"]),
        "deletedAt": None,
    })
    if not order:
        raise HTTPException(status_code=404, detail="B2B order not found")
    receipt = dict(order.get("goodsReceipt") or {})
    if str(order.get("status") or "").lower() != ORDER_DELIVERED or receipt.get("status") != "dispute_open":
        raise HTTPException(status_code=409, detail="There is no open goods-receipt dispute to respond to")
    if data.proposal not in {"replacement", "credit_or_refund", "explanation", "contest"}:
        raise HTTPException(status_code=400, detail="Choose a supported dispute response")
    evidence_urls = _validate_goods_receipt_evidence_urls(data.evidenceUrls)
    now = datetime.utcnow()
    actor_id = str(current_user.get("_id") or "")
    farmer_response = {
        "proposal": data.proposal,
        "notes": data.notes.strip(),
        "evidenceUrls": evidence_urls,
        "submittedBy": actor_id,
        "submittedAt": now,
    }
    receipt.update({
        "status": "response_received",
        "farmerResponse": farmer_response,
        "updatedAt": now,
    })
    history = _append_goods_receipt_history(
        order,
        action="goods_receipt_farmer_response",
        actor_role="farmer",
        actor_id=actor_id,
        details=f"Supplier response: {data.proposal.replace('_', ' ')}. {farmer_response['notes']}",
        timestamp=now,
    )
    saved = await order_repo.update({
        "_id": order_oid,
        "farmerId": ObjectId(current_user["_id"]),
        "status": ORDER_IN_TRANSIT,
        "goodsReceipt.status": "dispute_open",
    }, {
        "goodsReceipt": receipt,
        "statusHistory": history,
        "updatedAt": now,
    })
    if not saved:
        raise HTTPException(status_code=409, detail="The dispute changed while the response was being saved. Refresh and try again.")

    try:
        await NotificationService.create_in_app_notification(
            str(order.get("businessUserId")),
            NotificationType.ORDER,
            "Supplier responded to goods-receipt dispute",
            f"The supplier responded to the inspection for {order.get('orderNumber')}. Review the response in Orders & Deliveries.",
            {"orderId": order_id, "type": "b2b", "goodsReceipt": True},
            NotificationPriority.HIGH,
            mandatory=True,
        )
    except Exception:
        logger.exception("Could not notify business about B2B goods receipt response for order %s", order_id)

    return {"success": True, "message": "Your response was sent to the business", "data": {"goodsReceipt": receipt}}


@router.post("/orders/{order_id}/goods-receipt/resolve")
async def resolve_b2b_goods_receipt_dispute(
    order_id: str,
    data: GoodsReceiptResolution,
    current_user: dict = Depends(get_current_user),
):
    """Record the buyer-agreed outcome. This does not post a refund or change payment balances."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only the purchasing business can resolve this goods-receipt dispute")
    try:
        order_oid = ObjectId(order_id)
    except Exception:
        raise HTTPException(status_code=404, detail="B2B order not found")
    order = await order_repo.find_one({
        "_id": order_oid,
        "businessUserId": ObjectId(current_user["_id"]),
        "deletedAt": None,
    })
    if not order:
        raise HTTPException(status_code=404, detail="B2B order not found")
    receipt = dict(order.get("goodsReceipt") or {})
    current_order_status = str(order.get("status") or "").lower()
    if current_order_status not in (ORDER_IN_TRANSIT, ORDER_DELIVERED) or receipt.get("status") not in ("dispute_open", "response_received"):
        raise HTTPException(status_code=409, detail="There is no unresolved goods-receipt dispute for this order")
    if data.resolution not in {"replacement_received", "accept_as_is", "credit_or_refund_agreed", "withdrawn"}:
        raise HTTPException(status_code=400, detail="Choose a supported goods-receipt resolution")

    requested = float(receipt.get("requestedQuantityKg") or order.get("quantityKg") or 0)
    accepted = float(receipt.get("acceptedQuantityKg") or 0)
    replacement_quantity = float(data.replacementReceivedQuantityKg or 0)
    if data.resolution == "replacement_received":
        remaining_shortfall = max(0.0, requested - accepted)
        if replacement_quantity + 1e-6 < remaining_shortfall:
            raise HTTPException(
                status_code=400,
                detail=f"Replacement received must cover the remaining {remaining_shortfall:g} kg shortfall.",
            )
        if replacement_quantity > remaining_shortfall + 1e-6:
            raise HTTPException(
                status_code=400,
                detail=f"Replacement received cannot exceed the remaining {remaining_shortfall:g} kg shortfall.",
            )
        receipt["replacementReceivedQuantityKg"] = round(replacement_quantity, 2)
        receipt["acceptedQuantityKg"] = round(min(requested, accepted + replacement_quantity), 2)
        receipt["receivedQuantityKg"] = round(float(receipt.get("receivedQuantityKg") or 0) + replacement_quantity, 2)

    expected_receipt_status = str(receipt.get("status") or "")
    now = datetime.utcnow()
    actor_id = str(current_user.get("_id") or "")
    receipt.update({
        "status": "resolved",
        "resolution": data.resolution,
        "resolutionNotes": data.notes.strip(),
        "resolvedBy": actor_id,
        "resolvedAt": now,
        "updatedAt": now,
    })
    history = _append_goods_receipt_history(
        order,
        action="goods_receipt_dispute_resolved",
        actor_role="business",
        actor_id=actor_id,
        details=f"Business recorded dispute resolution: {data.resolution.replace('_', ' ')}. {data.notes.strip()}",
        timestamp=now,
    )
    saved = await order_repo.update({
        "_id": order_oid,
        "businessUserId": ObjectId(current_user["_id"]),
        "status": order.get("status"),
        "goodsReceipt.status": expected_receipt_status,
    }, {
        "goodsReceipt": receipt,
        "statusHistory": history,
        "updatedAt": now,
    })
    if not saved:
        raise HTTPException(status_code=409, detail="The dispute changed while the resolution was being saved. Refresh and try again.")

    try:
        await NotificationService.create_in_app_notification(
            str(order.get("farmerId")),
            NotificationType.ORDER,
            "B2B goods-receipt dispute resolved",
            f"The business recorded a resolution for {order.get('orderNumber')}: {data.resolution.replace('_', ' ')}.",
            {"orderId": order_id, "type": "b2b", "goodsReceipt": True},
            NotificationPriority.HIGH,
            mandatory=True,
        )
    except Exception:
        logger.exception("Could not notify farmer about B2B goods receipt resolution for order %s", order_id)

    return {
        "success": True,
        "message": (
            "Resolution saved. Confirm final receipt when ready."
            if data.resolution != "credit_or_refund_agreed"
            else "Resolution saved. Any agreed credit/refund must be processed separately; the payment balance was not changed."
        ),
        "data": {
            "goodsReceipt": receipt,
            "paymentStatus": order.get("paymentStatus") or PAYMENT_PENDING,
            "amountDue": _b2b_amount_due(order),
        },
    }


class CooperativeWarehouseContributionReceipt(BaseModel):
    actualQuantityKg: float = Field(..., ge=0, le=10000000)
    qualityCheck: str = Field(..., pattern="^(passed|failed)$")
    notes: Optional[str] = Field(None, max_length=1000)


async def _require_cooperative_warehouse_order(order_id: str, current_user: Dict[str, Any]) -> Dict[str, Any]:
    role = str(current_user.get("role") or "").lower()
    if role not in ("warehouse", "warehouse_manager", "warehouse_staff", "admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Warehouse staff access required")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid B2B order ID")
    order = await order_repo.find_one({"_id": ObjectId(order_id), "deletedAt": None})
    if not order:
        raise HTTPException(status_code=404, detail="B2B order not found")
    if not order.get("cooperativeId"):
        raise HTTPException(status_code=404, detail="This B2B order is not assigned to a cooperative")
    if role not in ("admin", "super_admin"):
        warehouse_id = await _resolve_b2b_current_warehouse_id(current_user)
        if not ObjectId.is_valid(warehouse_id):
            raise HTTPException(status_code=409, detail="Your account is not linked to a registered warehouse")
        assigned_source = str(order.get("sourceWarehouseId") or order.get("assignedWarehouseId") or order.get("warehouseId") or "")
        if assigned_source and assigned_source != warehouse_id:
            raise HTTPException(status_code=403, detail="Only the assigned source warehouse can record farmer-wise cooperative receipt and quality")
    return order


async def _ensure_cooperative_order_contributions(order: Dict[str, Any]) -> List[Dict[str, Any]]:
    cooperative_id = order.get("cooperativeId")
    if not cooperative_id:
        return []
    order_id = order.get("_id")
    rows = await cooperative_contribution_repo.find_many(
        {"cooperativeId": cooperative_id, "orderId": order_id, "deletedAt": None},
        limit=500,
    )
    existing = {str(row.get("farmerId")) + "|" + str(row.get("productId")) for row in rows}
    for allocation in order.get("supplyAllocations") or []:
        farmer_id = str(allocation.get("farmerId") or "")
        product_id = str(allocation.get("productId") or "")
        key = farmer_id + "|" + product_id
        if not farmer_id or not product_id or key in existing or not ObjectId.is_valid(farmer_id):
            continue
        inventory = await BaseRepository("cooperative_inventory").find_one({
            "cooperativeId": cooperative_id,
            "farmerId": ObjectId(farmer_id),
            "productId": ObjectId(product_id) if ObjectId.is_valid(product_id) else product_id,
            "deletedAt": None,
        })
        contribution = {
            "cooperativeId": cooperative_id,
            "orderId": order_id,
            "orderNumber": order.get("orderNumber"),
            "farmerId": ObjectId(farmer_id),
            "productId": ObjectId(product_id) if ObjectId.is_valid(product_id) else product_id,
            "productName": allocation.get("productName") or order.get("productName") or "Product",
            "assignedQuantityKg": float(allocation.get("quantityKg") or 0),
            "unitPricePerKg": float((inventory or {}).get("pricePerKg") or allocation.get("pricePerKg") or 0),
            "actualQuantityKg": None,
            "acceptedQuantityKg": 0.0,
            "status": "assigned",
            "qualityStatus": "pending",
            "warehouseQualityStatus": "pending",
            "createdAt": datetime.utcnow(),
            "updatedAt": datetime.utcnow(),
            "deletedAt": None,
        }
        new_id = await cooperative_contribution_repo.create(contribution)
        if new_id:
            rows.append({**contribution, "_id": ObjectId(new_id)})
            existing.add(key)
    return rows


@router.get("/warehouse/fulfillment/{order_id}/cooperative-contributions")
async def get_warehouse_cooperative_contributions(order_id: str, current_user: dict = Depends(get_current_user)):
    order = await _require_cooperative_warehouse_order(order_id, current_user)
    rows = await _ensure_cooperative_order_contributions(order)
    farmer_ids = list({row.get("farmerId") for row in rows if isinstance(row.get("farmerId"), ObjectId)})
    farmers = await user_repository.find_many({"_id": {"$in": farmer_ids}}, limit=500) if farmer_ids else []
    names = {str(user["_id"]): (f"{user.get('firstName', '')} {user.get('lastName', '')}".strip() or user.get("email") or "Farmer") for user in farmers}
    contributions = [{
        "id": str(row["_id"]),
        "farmerId": str(row.get("farmerId") or ""),
        "farmerName": names.get(str(row.get("farmerId")), "Farmer"),
        "productName": row.get("productName") or order.get("productName") or "Produce",
        "assignedQuantityKg": float(row.get("assignedQuantityKg") or 0),
        "actualQuantityKg": row.get("actualQuantityKg"),
        "acceptedQuantityKg": float(row.get("acceptedQuantityKg") or 0),
        "qualityStatus": row.get("warehouseQualityStatus") or row.get("qualityStatus") or "pending",
        "notes": row.get("warehouseQualityNotes") or "",
    } for row in rows]
    return {"success": True, "data": {"orderId": order_id, "orderNumber": order.get("orderNumber"), "contributions": contributions, "count": len(contributions)}}


@router.patch("/warehouse/fulfillment/{order_id}/cooperative-contributions/{contribution_id}")
async def update_warehouse_cooperative_contribution(
    order_id: str,
    contribution_id: str,
    data: CooperativeWarehouseContributionReceipt,
    current_user: dict = Depends(get_current_user),
):
    order = await _require_cooperative_warehouse_order(order_id, current_user)
    if not ObjectId.is_valid(contribution_id):
        raise HTTPException(status_code=400, detail="Invalid contribution ID")
    if order.get("status") not in (ORDER_PICKED_UP, ORDER_WAREHOUSE_RECEIVED):
        raise HTTPException(status_code=409, detail="Farmer-wise receipt can be recorded only after farm pickup")
    rows = await _ensure_cooperative_order_contributions(order)
    contribution = next((row for row in rows if str(row.get("_id")) == contribution_id), None)
    if not contribution:
        raise HTTPException(status_code=404, detail="Contribution does not belong to this cooperative B2B order")
    assigned = float(contribution.get("assignedQuantityKg") or 0)
    if data.actualQuantityKg > assigned:
        raise HTTPException(status_code=400, detail=f"Actual received quantity cannot exceed this farmer's assigned {assigned:g} kg")
    now = datetime.utcnow()
    passed = data.qualityCheck == "passed"
    values = {
        "actualQuantityKg": round(data.actualQuantityKg, 3),
        "warehouseQualityStatus": data.qualityCheck,
        "qualityStatus": "passed" if passed else "failed",
        "acceptedQuantityKg": round(data.actualQuantityKg, 3) if passed else 0.0,
        "status": "quality_passed" if passed else "quality_failed",
        "warehouseQualityNotes": (data.notes or "").strip(),
        "warehouseReceivedAt": now,
        "warehouseReceivedBy": str(current_user.get("_id") or ""),
        "updatedAt": now,
    }
    updated = await cooperative_contribution_repo.update(
        {"_id": contribution["_id"], "cooperativeId": order["cooperativeId"], "orderId": order["_id"]},
        values,
    )
    if not updated:
        raise HTTPException(status_code=409, detail="Contribution changed while saving. Refresh and retry.")
    return {"success": True, "data": {"contributionId": contribution_id, **values}, "message": "Farmer-wise warehouse quantity and quality saved"}


class B2BLogisticsAction(BaseModel):
    action: str
    # Both fields are accepted because older UI forms use qualityNotes while
    # the current B2B fulfillment page submits notes.
    notes: Optional[str] = None
    qualityNotes: Optional[str] = None
    pickupTeam: Optional[str] = None
    transferTeam: Optional[str] = None
    transferTeamName: Optional[str] = None
    transferVehicle: Optional[str] = None
    vehicle: Optional[str] = None
    receivedQuantityKg: Optional[float] = Field(None, ge=0)
    qualityCheck: Optional[str] = None
    destinationWarehouseId: Optional[str] = None
    fulfillmentRoute: Optional[str] = None
    deliveryPartner: Optional[str] = None
    estimatedTransferHours: Optional[float] = Field(None, gt=0)
    transferDispatchCutoff: Optional[str] = None
    newDeliveryDeadline: Optional[str] = None
    newDeliveryTimeSlot: Optional[str] = None
    rescheduleReason: Optional[str] = None
    notes: Optional[str] = None


def _b2b_warehouse_workflow_is_complete(order: Dict[str, Any]) -> bool:
    """Archive only after final delivery to the business is recorded.

    Destination warehouse receipt and quality inspection are intermediate
    steps: the destination warehouse must still assign a delivery team and
    deliver the order to the business. Those orders belong in the active queue.
    """
    # A business delivery is terminal for the warehouse workflow once
    # delivery is recorded. Older records may use "delivered" without a
    # separate completedAt timestamp; keep them out of Active Fulfillments.
    status = str(order.get("status") or "").lower()
    delivered_at = order.get("deliveredAt") or order.get("businessDeliveredAt") or order.get("finalDeliveredAt")
    return bool(
        delivered_at
        and status in (ORDER_DELIVERED, ORDER_COMPLETED, "delivered_to_business", "business_delivered")
    )


@router.get("/warehouse/fulfillment/completed")
async def list_b2b_completed_warehouse_fulfillment(current_user: dict = Depends(get_current_user)):
    """Read-only archive only after the business buyer confirms receipt."""
    role = str(current_user.get("role") or "").lower()
    allowed = ("warehouse", "warehouse_manager", "warehouse_staff", "admin", "super_admin")
    if role not in allowed:
        raise HTTPException(status_code=403, detail="Warehouse role required")

    # Include legacy rows with stale status values, then decide completion from
    # terminal workflow evidence rather than status alone.
    # Query all non-deleted B2B orders in the bounded archive window. Legacy
    # rows can have a status reset to warehouse_received, while the decisive
    # destination receipt/inspection fields remain populated.
    candidates = await order_repo.find_many(
        {"deletedAt": None},
        sort=[("updatedAt", -1)],
        limit=2000,
    )
    archived = [order for order in candidates if _b2b_warehouse_workflow_is_complete(order)]
    business_link_cache: Dict[str, bool] = {}
    verified_archived = []
    for order in archived:
        if await _valid_b2b_business_order_owner(order, business_link_cache):
            verified_archived.append(order)
    archived = verified_archived

    warehouse_id = await _resolve_b2b_current_warehouse_id(current_user) if role not in ("admin", "super_admin") else ""
    if role not in ("admin", "super_admin"):
        if not ObjectId.is_valid(warehouse_id):
            raise HTTPException(status_code=409, detail="Your warehouse account is not linked to a registered warehouse.")
        warehouse_doc = await warehouse_repo.get_by_id(warehouse_id)
        warehouse_names = {
            str((warehouse_doc or {}).get(key) or "").strip().casefold()
            for key in ("name", "warehouseName", "displayName", "code")
            if (warehouse_doc or {}).get(key)
        }
        filtered = []
        for order in archived:
            related_warehouses = {
                str(order.get(key) or "")
                for key in ("sourceWarehouseId", "assignedWarehouseId", "warehouseId", "pickupWarehouseId", "receivedAtWarehouseId", "destinationWarehouseId")
            }
            related_names = {
                str(order.get(key) or "").strip().casefold()
                for key in ("sourceWarehouseName", "assignedWarehouseName", "warehouseName", "pickupWarehouseName", "destinationWarehouseName")
                if order.get(key)
            }
            if warehouse_id in related_warehouses or bool(warehouse_names & related_names):
                filtered.append(order)
        archived = filtered

    for order in archived:
        await _enrich_order(order)
        order["id"] = str(order.get("_id") or order.get("id") or "")
        for key in ("_id", "businessUserId", "farmerId", "rfqId", "offerId", "sourceWarehouseId", "destinationWarehouseId", "pickupAssignedBy", "warehouseReceivedBy", "destinationReceivedBy", "finalDeliveryAssignedBy", "deliveredBy"):
            if order.get(key) is not None:
                order[key] = str(order[key])
    return {"success": True, "data": {"orders": archived, "count": len(archived)}}


@router.get("/warehouse/fulfillment")
async def list_b2b_warehouse_fulfillment(current_user: dict = Depends(get_current_user)):
    """Warehouse-facing queue for B2B orders ready for pickup through final delivery."""
    role = str(current_user.get("role") or "").lower()
    # This is the warehouse control-center queue. Delivery partners must use
    # their assigned pickup/transfer/final-delivery queues, not a global list
    # of every business order.
    if role not in ("warehouse", "warehouse_manager", "warehouse_staff", "admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Warehouse staff access required")
    # Consolidation can be saved as the warehouse fulfillment stage while the
    # primary B2B status remains destination-received (or is normalized to
    # "consolidated"). Keep both representations in the final-delivery queue.
    statuses = [ORDER_READY_FOR_PICKUP, ORDER_PICKED_UP, ORDER_WAREHOUSE_RECEIVED, ORDER_TRANSFER_IN_TRANSIT, ORDER_DESTINATION_RECEIVED, ORDER_IN_TRANSIT, ORDER_DELIVERED, "consolidated", "ready_for_business_delivery"]
    orders = await order_repo.find_many({
        "$and": [
            {"deletedAt": None},
            {"$or": [
                {"status": {"$in": statuses}},
                {"warehouseCollectionStatus": {"$in": ["collected", "departed_farm", "arrived_warehouse", "warehouse_arrived"]}},
                {"warehouseFulfillmentStage": {"$in": ["collected", "collection_departed", "warehouse_arrived", "consolidated", "ready_for_business_delivery"]}},
            ]},
        ]
    }, sort=[("updatedAt", -1)], limit=500)
    current_warehouse_id = (
        await _resolve_b2b_current_warehouse_id(current_user)
        if role in ("warehouse", "warehouse_manager", "warehouse_staff")
        else ""
    )

    business_link_cache: Dict[str, bool] = {}
    verified_orders = []
    for order in orders:
        if await _valid_b2b_business_order_owner(order, business_link_cache):
            verified_orders.append(order)
    orders = verified_orders

    # Reconcile legacy B2B orders from their authoritative farm-collection and
    # pickup-route records. Older jobs may not have written status to b2b_orders,
    # even though the pickup partner has already returned the route to warehouse.
    # This makes the warehouse queue self-healing when it is opened/refreshed.
    for order in orders:
        order_id = str(order.get("_id") or "")
        if order.get("status") == ORDER_READY_FOR_PICKUP and ObjectId.is_valid(order_id):
            collection_job = await warehouse_collection_repository.find_one({
                "$and": [
                    {"deletedAt": None},
                    {"$or": [
                        {"b2bOrderId": order_id},
                        {"b2bOrderId": ObjectId(order_id)},
                        {"orderId": order_id},
                        {"orderId": ObjectId(order_id)},
                        {"orderNumber": order.get("orderNumber")} if order.get("orderNumber") else {"_id": {"$exists": False}},
                        {"b2bOrderNumber": order.get("orderNumber")} if order.get("orderNumber") else {"_id": {"$exists": False}},
                    ]},
                    {"status": {"$in": ["collected", "departed_farm", "arrived_warehouse"]}},
                ]
            })
            if collection_job:
                route_id = str(collection_job.get("pickupRouteId") or "")
                route = await warehouse_pickup_route_repository.get_by_id(route_id) if ObjectId.is_valid(route_id) else None
                route_status = str((route or {}).get("status") or "").lower()
                collection_status = str(collection_job.get("status") or "").lower()
                if collection_status in ("collected", "departed_farm", "arrived_warehouse") or route_status in ("completed", "returned_to_warehouse"):
                    next_status = ORDER_WAREHOUSE_RECEIVED if collection_status == "arrived_warehouse" and collection_job.get("warehouseReceivedAt") else ORDER_PICKED_UP
                    sync_update = {
                        "status": next_status,
                        "warehouseCollectionStatus": collection_status or ("arrived_warehouse" if route_status == "returned_to_warehouse" else "departed_farm"),
                        "warehouseFulfillmentStage": "warehouse_arrived" if route_status == "returned_to_warehouse" else ("collection_departed" if collection_status == "departed_farm" else collection_status),
                        "updatedAt": datetime.utcnow(),
                    }
                    if next_status == ORDER_PICKED_UP:
                        sync_update["pickedUpAt"] = collection_job.get("collectedAt") or collection_job.get("departedFarmAt") or datetime.utcnow()
                    await order_repo.update({"_id": ObjectId(order_id)}, sync_update)
                    order.update(sync_update)

        await _enrich_order(order)
        # Expose the number of distinct farmer portions for the B2B-only UI.
        # The frontend uses this to show consolidation controls only when needed.
        order["b2bFarmerCount"] = 1
        if order.get("rfqId") is not None and order.get("businessUserId") is not None:
            sibling_rows = await order_repo.find_many({
                "rfqId": order.get("rfqId"),
                "businessUserId": order.get("businessUserId"),
                "deletedAt": None,
            }, limit=500)
            farmer_keys = {
                str(p.get("farmerId") or p.get("farmerUserId") or (p.get("farmerInfo") or {}).get("id") or (p.get("farmer") or {}).get("id") or p.get("_id"))
                for p in sibling_rows
            }
            order["b2bFarmerCount"] = max(1, len(farmer_keys))
        # Expose a stable frontend identifier while retaining the Mongo ID as a string.
        order["id"] = str(order.get("_id"))
        source_id = str(order.get("sourceWarehouseId") or order.get("warehouseId") or order.get("receivedAtWarehouseId") or "")
        destination_id = str(order.get("destinationWarehouseId") or "")
        # A transfer remains the same B2B order, but is visible in both warehouse
        # work queues with an explicit side label: source = outbound, destination = inbound.
        if current_warehouse_id and destination_id and current_warehouse_id == destination_id and source_id and source_id != destination_id:
            # Destination warehouse must see only the inbound/receipt workflow,
            # even if an older record still carries a stale source-stage status.
            order["warehouseTransferSide"] = (
                "destination_received"
                if order.get("status") == ORDER_DESTINATION_RECEIVED
                else "destination_incoming"
                if order.get("status") == ORDER_TRANSFER_IN_TRANSIT and order.get("transferPartnerStatus") == "arrived_at_destination"
                else "destination_incoming"
            )
        elif current_warehouse_id and source_id and current_warehouse_id == source_id and destination_id and source_id != destination_id and order.get("status") in (ORDER_TRANSFER_IN_TRANSIT, ORDER_DESTINATION_RECEIVED):
            order["warehouseTransferSide"] = "source_outgoing"
        elif order.get("status") == ORDER_TRANSFER_IN_TRANSIT:
            order["warehouseTransferSide"] = "transfer_in_transit"
        else:
            order["warehouseTransferSide"] = None
        for key in ("_id", "businessUserId", "farmerId", "rfqId", "offerId", "sourceWarehouseId", "destinationWarehouseId", "pickupAssignedBy", "warehouseReceivedBy", "destinationReceivedBy", "finalDeliveryAssignedBy", "deliveredBy"):
            if order.get(key) is not None:
                order[key] = str(order[key])

    # A legacy order corrected from Ready for Pickup back to Confirmed
    # must not remain visible in an actionable warehouse queue.
    orders = [
        order for order in orders
        if str(order.get("status") or "") in statuses
        or str(order.get("warehouseCollectionStatus") or "").lower() in ("collected", "departed_farm", "arrived_warehouse", "warehouse_arrived")
        or str(order.get("warehouseFulfillmentStage") or "").lower() in ("collected", "collection_departed", "warehouse_arrived", "consolidated", "ready_for_business_delivery")
    ]

    # Warehouse queue ownership is stage-based. Farm pickup is district-scoped:
    # only the warehouse in the farmer's registered district can claim it.
    # Once a source warehouse owns the order, its ID controls processing; transfer
    # arrival/receipt then moves responsibility to the destination warehouse.
    if role in ("warehouse", "warehouse_manager", "warehouse_staff") and ObjectId.is_valid(current_warehouse_id):
        current_warehouse = await warehouse_repo.get_by_id(current_warehouse_id)
        warehouse_district = _district_from_doc(current_warehouse)
        configured_districts = warehouse_collection_districts(current_warehouse or {})
        scoped_orders = []
        for order in orders:
            farm_district = (
                await _b2b_farm_district(order, configured_districts)
                if order.get("status") == ORDER_READY_FOR_PICKUP
                and not str(order.get("pickupTeam") or "").strip()
                else ""
            )
            if _b2b_order_visible_to_warehouse(
                order,
                current_warehouse_id,
                warehouse_district,
                farm_district,
                configured_districts,
            ):
                scoped_orders.append(order)
        orders = scoped_orders

    # Hydrate legacy claimable pickups, but warehouse users must still pass
    # the same farm-district ownership check below before they are appended.
    ready_pickup_orders = await order_repo.find_many({
        "$and": [
            {"deletedAt": None},
            {"status": ORDER_READY_FOR_PICKUP},
            {"$or": [
                {"pickupTeam": {"$exists": False}},
                {"pickupTeam": None},
                {"pickupTeam": ""},
            ]},
        ]
    }, sort=[("updatedAt", -1)], limit=500)
    existing_order_ids = {str(item.get("_id") or item.get("id") or "") for item in orders}
    for pickup_order in ready_pickup_orders:
        pickup_id = str(pickup_order.get("_id") or pickup_order.get("id") or "")
        if not pickup_id or pickup_id in existing_order_ids:
            continue
        if not await _valid_b2b_business_order_owner(pickup_order, business_link_cache):
            continue
        await _enrich_order(pickup_order)
        if pickup_order.get("status") != ORDER_READY_FOR_PICKUP:
            continue
        pickup_order["id"] = pickup_id
        pickup_order["b2bFarmerCount"] = 1
        for key in ("_id", "businessUserId", "farmerId", "rfqId", "offerId", "sourceWarehouseId", "destinationWarehouseId", "pickupAssignedBy", "warehouseReceivedBy", "destinationReceivedBy", "finalDeliveryAssignedBy", "deliveredBy"):
            if pickup_order.get(key) is not None:
                pickup_order[key] = str(pickup_order[key])
        pickup_order["warehouseTransferSide"] = None
        if role in ("warehouse", "warehouse_manager", "warehouse_staff"):
            if not ObjectId.is_valid(current_warehouse_id):
                continue
            current_warehouse = await warehouse_repo.get_by_id(current_warehouse_id)
            warehouse_district = _district_from_doc(current_warehouse)
            farm_district = await _b2b_farm_district(
                pickup_order,
                warehouse_collection_districts(current_warehouse or {}),
            )
            if not _b2b_order_visible_to_warehouse(
                pickup_order,
                current_warehouse_id,
                warehouse_district,
                farm_district,
                warehouse_collection_districts(current_warehouse or {}),
            ):
                continue
        orders.append(pickup_order)
        existing_order_ids.add(pickup_id)

    # Terminal workflow records belong only in the archive. This also hides
    # legacy orders whose status was accidentally reset to warehouse_received
    # after destination receipt or business-confirmed delivery.
    orders = [order for order in orders if not _b2b_warehouse_workflow_is_complete(order)]

    # Final stage ownership filter: pickup is strictly farm-district based;
    # all later processing belongs to the assigned source until transfer arrival,
    # then the destination warehouse owns receipt and final delivery.
    if role in ("warehouse", "warehouse_manager", "warehouse_staff") and ObjectId.is_valid(current_warehouse_id):
        current_warehouse = await warehouse_repo.get_by_id(current_warehouse_id)
        warehouse_district = _district_from_doc(current_warehouse)
        configured_districts = warehouse_collection_districts(current_warehouse or {})
        scoped_orders = []
        for item in orders:
            farm_district = (
                await _b2b_farm_district(item, configured_districts)
                if item.get("status") == ORDER_READY_FOR_PICKUP
                and not str(item.get("pickupTeam") or "").strip()
                else ""
            )
            if _b2b_order_visible_to_warehouse(
                item,
                current_warehouse_id,
                warehouse_district,
                farm_district,
                configured_districts,
            ):
                scoped_orders.append(item)
        orders = scoped_orders

    # Dashboard counters must use the exact same warehouse-scoped actionable
    # queue returned to the UI. Global database counts make every warehouse see
    # other warehouses' stages (for example "2 ready for pickup" with no cards).
    def has_value(value: Any) -> bool:
        return value is not None and str(value).strip() != ""

    summary = {
        "readyForFarmPickup": sum(
            1 for order in orders
            if order.get("status") == ORDER_READY_FOR_PICKUP
            and not has_value(order.get("pickupTeam"))
        ),
        "pickupAssigned": sum(
            1 for order in orders
            if order.get("status") == ORDER_READY_FOR_PICKUP
            and has_value(order.get("pickupTeam"))
        ),
        "collectedFromFarm": sum(1 for order in orders if order.get("status") == ORDER_PICKED_UP),
        "warehouseReceived": sum(1 for order in orders if order.get("status") == ORDER_WAREHOUSE_RECEIVED),
        "routingRequired": sum(
            1 for order in orders
            if order.get("status") == ORDER_WAREHOUSE_RECEIVED
            and not has_value(order.get("fulfillmentRoute"))
        ),
        "awaitingConsolidation": sum(
            1 for order in orders
            if order.get("fulfillmentRoute") == "nearby_multi_farmer"
            and order.get("status") in (ORDER_WAREHOUSE_RECEIVED, ORDER_DESTINATION_RECEIVED)
            and not has_value(order.get("consolidationCompletedAt"))
        ),
        "warehouseTransferInTransit": sum(1 for order in orders if order.get("status") == ORDER_TRANSFER_IN_TRANSIT),
        "readyForDirectDelivery": sum(
            1 for order in orders
            if (
                order.get("status") == ORDER_WAREHOUSE_RECEIVED
                and order.get("warehouseQualityCheck") == "passed"
                and (
                    order.get("fulfillmentRoute") == "nearby_single_farmer"
                    or (
                        order.get("fulfillmentRoute") == "nearby_multi_farmer"
                        and has_value(order.get("consolidationCompletedAt"))
                    )
                )
            ) or (
                order.get("status") == ORDER_DESTINATION_RECEIVED
                and order.get("destinationQualityCheck") == "passed"
                and order.get("fulfillmentRoute") == "long_distance"
                and (
                    int(order.get("b2bFarmerCount") or 1) <= 1
                    or has_value(order.get("consolidationCompletedAt"))
                )
            )
        ),
        "directDeliveryInTransit": sum(1 for order in orders if order.get("status") == ORDER_IN_TRANSIT),
        "deliveredToBusiness": sum(1 for order in orders if order.get("status") in (ORDER_DELIVERED, ORDER_COMPLETED)),
    }
    return {"success": True, "data": {"orders": orders, "count": len(orders), "summary": summary}}


@router.post("/warehouse/fulfillment/{order_id}/route-recommendation")
async def recommend_b2b_fulfillment_route_post(
    order_id: str,
    body: Dict[str, Any],
    current_user: dict = Depends(get_current_user),
):
    """POST-compatible route recommendation for clients using body-validating API middleware."""
    # The order ID is taken from the path; require an explicit JSON object to avoid
    # the middleware's "body field required" validation error on this action.
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="A JSON object body is required")
    return await recommend_b2b_fulfillment_route(order_id=order_id, current_user=current_user)


async def _resolve_b2b_delivery_location(order: Dict[str, Any]) -> Tuple[Optional[Tuple[float, float]], Optional[Dict[str, Any]]]:
    """Resolve legacy B2B delivery addresses to coordinates and persist the result."""
    candidates: List[Dict[str, Any]] = []
    for key in ("deliveryLocation", "deliveryAddress", "businessAddress", "shippingAddress", "address"):
        value = order.get(key)
        if isinstance(value, dict):
            candidates.append(value)
        elif isinstance(value, str) and value.strip():
            candidates.append({"address_line1": value.strip()})
    for key, target in (("deliveryCity", "city"), ("deliveryDistrict", "district"), ("deliveryState", "state"), ("deliveryPostalCode", "zip_code"), ("deliveryPincode", "zip_code"), ("deliveryCountry", "country")):
        if order.get(key):
            if not candidates:
                candidates.append({})
            candidates[0][target] = str(order[key])
    for address in candidates:
        coords = _location_coords_from_doc({"location": address}) or _location_coords_from_doc(address)
        if coords:
            return coords, {"type": "Point", "coordinates": [coords[0], coords[1]]}
    raw_address = next((order.get(k) for k in ("deliveryAddress", "businessAddress", "shippingAddress", "address", "deliveryLocation") if isinstance(order.get(k), str) and order.get(k).strip()), "")
    if not raw_address:
        for key in ("deliveryLocation", "deliveryAddress", "businessAddress", "shippingAddress", "address"):
            value = order.get(key)
            if isinstance(value, dict):
                raw_address = ", ".join(str(value.get(part) or "").strip() for part in ("formattedAddress", "addressLine1", "address_line1", "street", "line1", "addressLine2", "address_line2") if str(value.get(part) or "").strip())
                if raw_address:
                    break
    city = order.get("deliveryCity") or order.get("city") or order.get("deliveryDistrict") or order.get("district") or ""
    state = order.get("deliveryState") or order.get("state") or "Tamil Nadu"
    country = order.get("deliveryCountry") or order.get("country") or "India"
    try:
        geocoded = await geocode_address({"address_line1": str(raw_address or ""), "address_line2": str(order.get("deliveryAddressLine2") or ""), "city": str(city), "state": str(state), "zip_code": str(order.get("deliveryPostalCode") or order.get("deliveryPincode") or order.get("pincode") or ""), "country": str(country)})
        coords = _location_coords_from_doc({"location": geocoded or {}})
        if coords:
            return coords, geocoded
    except Exception:
        logger.exception("Failed to geocode B2B delivery address for order %s", order.get("_id"))
    return None, None

def _parse_b2b_delivery_deadline(order: Dict[str, Any]) -> Optional[datetime]:
    """Return the business delivery deadline as a naive UTC datetime.

    Date-only values are interpreted in India Standard Time and combined with
    the start of the requested delivery slot (for example, "6–9 AM"). Full
    timestamp values retain their explicit timezone when supplied.
    """
    raw = order.get("deliveryDeadline") or order.get("requiredDate") or order.get("scheduledDeliveryDate") or order.get("nextDeliveryAt")
    slot = str(order.get("deliveryTimeSlot") or "").strip()
    parsed: Optional[datetime] = None
    date_only = False
    if isinstance(raw, datetime):
        parsed = raw
        date_only = parsed.hour == 0 and parsed.minute == 0 and parsed.second == 0 and parsed.tzinfo is None
    elif isinstance(raw, str) and raw.strip():
        token = raw.strip()
        try:
            parsed = datetime.fromisoformat(token.replace("Z", "+00:00"))
            date_only = len(token) <= 10 or (
                parsed.hour == 0 and parsed.minute == 0 and parsed.second == 0 and parsed.tzinfo is None
            )
        except (TypeError, ValueError):
            try:
                parsed = datetime.strptime(token[:10], "%Y-%m-%d")
                date_only = True
            except (TypeError, ValueError):
                return None
    if parsed is None:
        return None

    # When the form supplies a date plus a morning slot, the slot's START is
    # the delivery deadline. Common values include "6–9 AM", "7:00 AM - 9:00 AM",
    # and "06:00-09:00". A missing AM/PM on the first time inherits the slot's
    # final AM/PM marker (e.g. 6–9 AM).
    if date_only and slot:
        matches = list(re.finditer(r"(?<!\d)(\d{1,2})(?::(\d{2}))?\s*(AM|PM)?", slot, re.IGNORECASE))
        if matches:
            first = matches[0]
            meridiem = first.group(3) or next(
                (m.group(3) for m in reversed(matches) if m.group(3)), None
            )
            hour = int(first.group(1))
            minute = int(first.group(2) or 0)
            if meridiem:
                if hour < 1 or hour > 12 or minute > 59:
                    return None
                hour = hour % 12 + (12 if meridiem.upper() == "PM" else 0)
            elif hour > 23 or minute > 59:
                return None
            parsed = parsed.replace(hour=hour, minute=minute, second=0, microsecond=0)

    # Naive date-only business schedules are local India time. Convert them to
    # UTC-naive so comparisons against datetime.utcnow() are consistent.
    ist = timezone(timedelta(hours=5, minutes=30))
    if parsed.tzinfo is not None:
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    if date_only:
        return parsed.replace(tzinfo=ist).astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _normalized_b2b_business_district(
    order: Dict[str, Any],
    known_warehouses: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Resolve the buyer's administrative district without mistaking a PIN for one.

    Prefer a district token that matches a registered warehouse district anywhere
    in the structured or formatted delivery address. A six-digit Indian PIN is
    never accepted as a district. If no warehouse match exists, retain a valid
    non-numeric explicit district so the UI can report the missing destination.
    """
    known_by_key: Dict[str, str] = {}
    for warehouse in known_warehouses or []:
        # Warehouse profiles may identify their district only through service-area settings.
        district = _normalized_district(warehouse)
        if district:
            known_by_key[_district_key(district)] = district
        for field in ("serviceAreas", "serviceDistricts", "supportedDistricts", "districts", "operatingDistricts"):
            configured = warehouse.get(field)
            if isinstance(configured, str):
                configured = [configured]
            if isinstance(configured, (list, tuple, set)):
                for entry in configured:
                    if isinstance(entry, dict):
                        entry = entry.get("district") or entry.get("districtName") or entry.get("name") or entry.get("city")
                    candidate = str(entry or "").strip()
                    token = re.sub(r"[^a-z0-9]", "", candidate.casefold())
                    if token and not token.isdigit():
                        known_by_key[_district_key(candidate)] = candidate

    explicit_values = [
        order.get("deliveryDistrict"),
        order.get("businessDeliveryDistrict"),
        order.get("shippingDistrict"),
    ]
    address_values: List[Any] = []
    for key in ("deliveryLocation", "deliveryAddress", "businessAddress", "shippingAddress", "address"):
        value = order.get(key)
        if value is not None:
            address_values.append(value)
        if isinstance(value, dict):
            explicit_values.extend(value.get(k) for k in (
                "deliveryDistrict", "businessDeliveryDistrict", "district", "districtName",
                "administrativeDistrict", "city", "cityName", "town", "municipality", "locality",
            ))
            for address_key in (
                "formattedAddress", "fullAddress", "addressLine1", "address_line1",
                "addressLine2", "address_line2", "street", "village", "taluk",
            ):
                if value.get(address_key):
                    address_values.append(value.get(address_key))

    # The RFQ stores city separately; it is a useful candidate only when it
    # actually matches a configured warehouse district.
    explicit_values.extend((
        order.get("deliveryCity"), order.get("city"),
        order.get("deliveryAddressDistrict"), order.get("businessDistrict"),
    ))

    address_tokens: List[str] = []
    for value in address_values:
        if isinstance(value, str):
            address_tokens.extend(value.split(","))
        elif isinstance(value, dict):
            for key in ("formattedAddress", "fullAddress", "city", "district", "districtName", "locality", "town"):
                if isinstance(value.get(key), str):
                    address_tokens.extend(value[key].split(","))

    def token_of(value: Any) -> str:
        return re.sub(r"[^a-z0-9]", "", str(value or "").strip().casefold())

    # Address match wins over a stale/mis-mapped explicit field such as
    # deliveryDistrict='621104' when the full address contains 'Perambalur'.
    for value in [*explicit_values, *address_tokens]:
        token = token_of(value)
        if not token or token.isdigit():
            continue
        district_key = _district_key(token)
        if district_key in known_by_key:
            return district_key

    for value in explicit_values:
        token = token_of(value)
        if token and not token.isdigit():
            return _district_key(token)

    # Last-resort parsing is safe only when the address component is textual;
    # PIN codes, state and country are deliberately excluded.
    ignored = {"india", "tamilnadu", "tn"}
    for value in address_tokens:
        token = token_of(value)
        if token and not token.isdigit() and token not in ignored:
            district_key = _district_key(token)
            if district_key in known_by_key:
                return district_key
    return ""


def _normalized_district(doc: Optional[Dict[str, Any]]) -> str:
    """Return a verified district/locality token from common warehouse/address schemas.

    Explicit administrative district fields win. City/town is a fallback for older
    records that only store the destination as 'locality, district'; state/country
    are deliberately never used as district guesses.
    """
    if not isinstance(doc, dict):
        return ""
    nested_values = []
    for key in ("deliveryLocation", "location", "address", "deliveryAddress", "shippingAddress", "warehouseAddress", "addressDetails"):
        value = doc.get(key)
        if isinstance(value, dict):
            nested_values.append(value)
    explicit_keys = ("deliveryDistrict", "district", "districtName", "administrativeDistrict")
    for source in [doc, *nested_values]:
        for key in explicit_keys:
            value = source.get(key)
            token = re.sub(r"[^a-z0-9]", "", str(value or "").lower())
            # Never interpret a six-digit PIN or other numeric postal value as a district.
            if token and not token.isdigit():
                return _district_key(token)
    # Legacy warehouse records often have only city/town. This allows a registered
    # warehouse with city=Perambalur to match a business address ending in Perambalur.
    locality_keys = ("city", "town", "municipality", "locality", "deliveryCity")
    for source in [doc, *nested_values]:
        for key in locality_keys:
            value = source.get(key)
            token = re.sub(r"[^a-z0-9]", "", str(value or "").lower())
            # A legacy city/locality field can also contain a postal code.
            if token and not token.isdigit():
                return _district_key(token)
    raw_values = []
    for key in ("deliveryAddress", "businessAddress", "shippingAddress", "address", "deliveryLocation", "formattedAddress", "warehouseAddress", "addressDetails"):
        value = doc.get(key)
        if isinstance(value, str) and value.strip():
            raw_values.append(value)
        elif isinstance(value, dict):
            for address_key in ("formattedAddress", "fullAddress", "addressLine1", "address_line1", "street", "city", "district", "districtName", "town", "municipality", "locality", "village", "taluk"):
                part = value.get(address_key)
                if isinstance(part, str) and part.strip():
                    raw_values.append(part)
    for raw in raw_values:
        parts = [re.sub(r"[^a-z0-9]", "", part.lower()) for part in raw.split(",")]
        parts = [part for part in parts if part and not part.isdigit() and part not in {"india", "tamilnadu", "tn"}]
        if len(parts) >= 2:
            return _district_key(parts[-1])
    return ""


@router.get("/warehouse/fulfillment/{order_id}/route-recommendation")
async def recommend_b2b_fulfillment_route(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Recommend B2B routing strictly by district, never by a kilometre threshold."""
    role = str(current_user.get("role") or "").lower()
    if role not in ("warehouse", "warehouse_manager", "warehouse_staff", "admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Only warehouse staff can request B2B fulfillment routing")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid B2B order ID")
    order = await order_repo.find_one({"_id": ObjectId(order_id), "deletedAt": None})
    if not order:
        raise HTTPException(status_code=404, detail="B2B order not found")
    if order.get("status") != ORDER_WAREHOUSE_RECEIVED:
        raise HTTPException(status_code=400, detail="Routing is available only after warehouse receipt")
    if order.get("warehouseQualityCheck") != "passed":
        raise HTTPException(status_code=400, detail="Quality must pass before route recommendation")

    source_id = str(order.get("sourceWarehouseId") or order.get("receivedAtWarehouseId") or order.get("warehouseId") or "")
    if not ObjectId.is_valid(source_id):
        return {"success": True, "data": {"available": False, "reason": "The warehouse that physically received this B2B order is not recorded. Confirm the source warehouse before routing."}}
    source = await warehouse_repo.find_one({"_id": ObjectId(source_id), "deletedAt": None})
    if not source:
        return {"success": True, "data": {"available": False, "reason": "The recorded source warehouse is not registered or has been deactivated."}}
    source_status = str(source.get("status") or source.get("operationalStatus") or "active").lower()
    if source_status not in ("active", "operational", "enabled", "open"):
        return {"success": True, "data": {"available": False, "reason": "The source warehouse is not active."}}

    # Resolve against the actual registered warehouse districts. This also
    # recovers the district from a full address when a legacy field contains a
    # PIN code (for example deliveryDistrict='621104').
    warehouses = await warehouse_repo.find_many({"deletedAt": None}, limit=1000)
    buyer_district = _normalized_b2b_business_district(order, warehouses)
    source_district = _district_key(_normalized_district(source))
    if not buyer_district:
        return {"success": True, "data": {"available": False, "reason": "The B2B business delivery district is missing. Add the district to the business delivery address before routing."}}
    if not source_district:
        return {"success": True, "data": {"available": False, "reason": "The source warehouse has no configured district. Add its official district before routing."}}

    def is_active_warehouse(w: Dict[str, Any]) -> bool:
        # Support the status variants used by older warehouse records while
        # still excluding explicitly disabled/deleted warehouses.
        if w.get("deletedAt") not in (None, ""):
            return False
        if w.get("isActive") is False or w.get("active") is False or w.get("isOperational") is False:
            return False
        status_values = [
            str(w.get("status") or "").strip().lower(),
            str(w.get("operationalStatus") or "").strip().lower(),
        ]
        status_values = [value for value in status_values if value]
        return not status_values or any(value in ("active", "operational", "enabled", "open", "approved", "verified") for value in status_values)

    active = [w for w in warehouses if is_active_warehouse(w)]

    # Warehouse records in this project have used several schemas over time.
    # Match the buyer district against administrative fields, legacy city/town
    # fields, nested addresses and explicitly configured service-district lists.
    # Compare normalized whole tokens; do not use substring matching.
    def district_tokens(doc: Dict[str, Any]) -> set:
        tokens = set()
        sources = [doc]
        for key in ("address", "location", "deliveryLocation", "shippingAddress", "serviceArea", "warehouseAddress", "addressDetails", "warehouseLocation"):
            value = doc.get(key)
            if isinstance(value, dict):
                sources.append(value)
            elif isinstance(value, str) and value.strip():
                for part in value.split(","):
                    token = _district_key(part)
                    if token and not token.isdigit() and token not in {"india", "tamilnadu", "tn"}:
                        tokens.add(token)

        district_keys = (
            "district", "districtName", "administrativeDistrict", "deliveryDistrict",
            "city", "cityName", "town", "municipality", "locality", "deliveryCity",
        )
        for item in sources:
            for key in district_keys:
                value = item.get(key)
                if isinstance(value, str) and value.strip():
                    token = _district_key(value)
                    if token:
                        tokens.add(token)
            # A few legacy address records only contain a formatted address.
            for key in ("formattedAddress", "fullAddress", "addressLine1", "address_line1", "address", "street", "village", "taluk"):
                value = item.get(key)
                if isinstance(value, str) and value.strip():
                    for part in value.split(","):
                        token = _district_key(part)
                        if token and not token.isdigit() and token not in {"india", "tamilnadu", "tn"}:
                            tokens.add(token)

        for key in ("serviceAreas", "serviceDistricts", "supportedDistricts", "districts", "operatingDistricts"):
            values = doc.get(key)
            if isinstance(values, str):
                values = [values]
            if isinstance(values, (list, tuple, set)):
                for value in values:
                    if isinstance(value, dict):
                        value = value.get("district") or value.get("districtName") or value.get("name") or value.get("city")
                    token = _district_key(value)
                    if token and not token.isdigit():
                        tokens.add(token)
        return tokens

    # A source warehouse must never be selected as the destination for
    # a different business district, even if its service-area list includes it.
    destination_matches = [
        w for w in active
        if buyer_district in district_tokens(w)
        and str(w.get("_id") or "") != source_id
    ]
    # If the business is in the source district, the stock stays in the warehouse
    # that received it. It must not be transferred to another warehouse in that district.
    same_district = source_district == buyer_district
    if same_district:
        destination = source
        route = "nearby_single_farmer"  # finalized after farmer portions are counted below
        destination_id = source_id
        destination_name = source.get("name") or source.get("warehouseName") or source.get("code") or "Source District Warehouse"
        reason = f"Business district ({buyer_district}) matches the source warehouse district. Keep the stock at the source district warehouse."
    else:
        # Each district must have one designated active warehouse. Do not guess
        # between duplicates or fall back to nearest-by-distance.
        unique_matches = {str(w.get("_id")): w for w in destination_matches if w.get("_id")}
        if not unique_matches:
            return {"success": True, "data": {"available": False, "fulfillmentRoute": "long_distance", "sourceWarehouseId": source_id, "sourceWarehouseName": source.get("name") or source.get("warehouseName") or "Source Warehouse", "sourceDistrict": source_district, "businessDistrict": buyer_district, "reason": f"No active designated warehouse is configured for business district '{buyer_district}'. Configure that district's warehouse before dispatch."}}
        if len(unique_matches) > 1:
            # Legacy data can contain multiple active warehouse records for a
            # district. Prefer an explicitly designated district warehouse.
            # If none is configured, select deterministically rather than
            # blocking fulfillment; prefer capacity sufficient for this order.
            designated = [
                w for w in unique_matches.values()
                if w.get("isDistrictPrimary") is True
                or w.get("isPrimaryForDistrict") is True
                or w.get("districtWarehouse") is True
            ]
            candidates = designated or list(unique_matches.values())
            required_kg = float(order.get("receivedQuantityKg") or order.get("packedQuantityKg") or order.get("quantityKg") or order.get("quantity") or 0)

            def destination_rank(warehouse: Dict[str, Any]) -> Tuple[int, int, str]:
                try:
                    total = float(warehouse.get("totalCapacity", warehouse.get("capacity")))
                    used = float(warehouse.get("usedCapacity", warehouse.get("occupiedCapacity", 0)) or 0)
                    has_capacity = int(total - used >= required_kg)
                except (TypeError, ValueError):
                    has_capacity = 0
                explicit_district = re.sub(r"[^a-z0-9]", "", str(warehouse.get("district") or warehouse.get("districtName") or "").lower())
                exact_district = int(explicit_district == buyer_district)
                return (-has_capacity, -exact_district, str(warehouse.get("_id") or ""))

            destination = sorted(candidates, key=destination_rank)[0]
        else:
            destination = next(iter(unique_matches.values()))
        destination_id = str(destination.get("_id"))
        destination_name = destination.get("name") or destination.get("warehouseName") or destination.get("code") or "Destination District Warehouse"
    # Warehouse names may be duplicated in legacy records. Show the destination
    # district alongside the name so the UI cannot misleadingly show the source
    # and destination as the same warehouse.
    destination_district_label = _normalized_district(destination) or buyer_district
    source_name_label = source.get("name") or source.get("warehouseName") or source.get("code") or "Source Warehouse"
    if not same_district:
        # Every cross-district order must be routed to the destination district
        # warehouse regardless of whether warehouse names happen to match.
        route = "long_distance"
        reason = f"Business district ({buyer_district}) differs from source district ({source_district}). Transfer to the designated warehouse for {buyer_district}; distance is not used for routing."
        if str(destination_name).strip().casefold() == str(source_name_label).strip().casefold():
            destination_name = f"{destination_name} — {destination_district_label.title()} District"

    required_kg = float(order.get("receivedQuantityKg") or order.get("packedQuantityKg") or order.get("quantityKg") or order.get("quantity") or 0)
    try:
        available_capacity = float(destination.get("totalCapacity", destination.get("capacity"))) - float(destination.get("usedCapacity", destination.get("occupiedCapacity", 0)) or 0)
    except (TypeError, ValueError):
        available_capacity = None
    if required_kg <= 0:
        return {"success": True, "data": {"available": False, "reason": "The B2B order has no valid positive received quantity."}}
    if available_capacity is None or available_capacity < required_kg:
        return {"success": True, "data": {"available": False, "fulfillmentRoute": route, "sourceWarehouseId": source_id, "sourceWarehouseName": source.get("name") or source.get("warehouseName") or "Source Warehouse", "destinationWarehouseId": destination_id, "destinationWarehouseName": destination_name, "sourceDistrict": source_district, "businessDistrict": buyer_district, "requiredCapacityKg": round(required_kg, 2), "destinationAvailableCapacityKg": round(available_capacity, 2) if available_capacity is not None else None, "reason": f"The designated warehouse for district '{buyer_district}' does not have enough recorded available capacity. Increase capacity or resolve capacity usage before routing."}}

    siblings_query: Dict[str, Any] = {"deletedAt": None}
    if order.get("rfqId") is not None:
        siblings_query["rfqId"] = order.get("rfqId")
    if order.get("businessUserId") is not None:
        siblings_query["businessUserId"] = order.get("businessUserId")
    siblings = await order_repo.find_many(siblings_query, limit=500) if "rfqId" in siblings_query and "businessUserId" in siblings_query else [order]
    portions = [p for p in siblings if p.get("farmerId") or p.get("farmerUserId") or p.get("farmerInfo") or p.get("farmer")]
    multi_farmer = len({str(p.get("farmerId") or p.get("farmerUserId") or (p.get("farmerInfo") or {}).get("id") or (p.get("farmer") or {}).get("id") or p.get("_id")) for p in portions}) > 1
    if same_district:
        route = "nearby_multi_farmer" if multi_farmer else "nearby_single_farmer"

    # Delivery planning is separate from district routing. Calculate the
    # source-to-destination distance when coordinates exist, then evaluate the
    # deadline using only configured transit/cutoff values. If operational data
    # is missing, show "needs_review" instead of falsely promising on-time delivery.
    delivery_deadline = _parse_b2b_delivery_deadline(order)

    source_coords = _location_coords_from_doc(source)
    destination_coords = _location_coords_from_doc(destination)
    # A warehouse may have a saved placeholder (0, 0) or malformed GPS.
    # Resolve missing coordinates from its own district before asking OSRM.
    if not source_coords:
        source_coords = await _geocode_indian_district(source_district) or _fallback_tamil_nadu_district_coords(source_district)
    if not destination_coords:
        destination_coords = await _geocode_indian_district(buyer_district) or _fallback_tamil_nadu_district_coords(buyer_district)
    transfer_distance_km = None
    used_road_distance = False
    if source_coords and destination_coords:
        # Prefer real driving-road distance for dispatch planning. The straight-
        # line fallback is only used when the road-routing service is unavailable.
        transfer_distance_km = await _road_distance_km_between(source_coords, destination_coords)
        used_road_distance = transfer_distance_km is not None
        if transfer_distance_km is None:
            transfer_distance_km = round(
                haversine_km(source_coords[1], source_coords[0], destination_coords[1], destination_coords[0]), 1
            )
        # Do not present a multi-thousand-kilometre route for two warehouses
        # registered in Indian districts unless the route can be independently
        # validated. This catches coordinates still corrupted in the database
        # and prevents a false urgent/late classification based on bad geometry.
        india_states = {
            "tamil nadu", "andhra pradesh", "telangana", "kerala", "karnataka",
            "maharashtra", "gujarat", "rajasthan", "madhya pradesh", "uttar pradesh",
            "bihar", "west bengal", "odisha", "punjab", "haryana", "assam",
        }
        source_state = str(source.get("state") or source.get("stateName") or "").strip().lower()
        destination_state = str(destination.get("state") or destination.get("stateName") or "").strip().lower()
        source_country = str(source.get("country") or source.get("countryName") or "").strip().lower()
        destination_country = str(destination.get("country") or destination.get("countryName") or "").strip().lower()
        india_route = (
            source_country in {"india", "in"} or destination_country in {"india", "in"}
            or source_state in india_states or destination_state in india_states
            or (source_state and destination_state and source_state == destination_state and source_state in india_states)
        )
        source_district_token = re.sub(r"[^a-z0-9]", "", source_district.lower())
        destination_district_token = re.sub(r"[^a-z0-9]", "", buyer_district.lower())
        tamil_nadu_district_tokens = {
            # Include common spellings used by older warehouse records.
            "trichy", "trichirapalli", "tiruchirapalli", "tiruchirappalli",
            "thiruchirapalli", "thiruchirappalli", "perambalur", "ariyalur",
            "karur", "pudukkottai", "thanjavur", "thiruvarur", "nagapattinam",
            "mayiladuthurai", "salem", "namakkal", "erode", "coimbatore", "tiruppur",
            "dindigul", "madurai", "theni", "virudhunagar", "sivaganga",
            "ramanathapuram", "tirunelveli", "thoothukudi", "kanniyakumari", "tenkasi",
            "chengalpattu", "chennai", "kancheepuram", "tiruvallur", "thiruvallur",
            "vellore", "ranipet", "tirupattur", "krishnagiri", "dharmapuri",
            "villupuram", "kallakurichi", "cuddalore", "tiruvannamalai", "nilgiris",
        }
        inferred_tamil_nadu_route = source_district_token in tamil_nadu_district_tokens and destination_district_token in tamil_nadu_district_tokens
        if (india_route or inferred_tamil_nadu_route) and transfer_distance_km is not None and transfer_distance_km > 1500:
            logger.error(
                "B2B warehouse route distance rejected as implausible for Indian warehouses: "
                "source_id=%s source_coords=%s destination_id=%s destination_coords=%s distance_km=%s",
                source_id, source_coords, destination_id, destination_coords, transfer_distance_km,
            )
            transfer_distance_km = None
            used_road_distance = False
            if inferred_tamil_nadu_route:
                geocoded_source = await _geocode_indian_district(source_district)
                geocoded_destination = await _geocode_indian_district(buyer_district)
                if geocoded_source and geocoded_destination:
                    recovered_distance = await _road_distance_km_between(geocoded_source, geocoded_destination)
                    # District-centre routing is a recovery path for corrupted
                    # warehouse coordinates, not a reason to accept another
                    # implausible result. For Tamil Nadu districts, reject any
                    # recovered distance that is still clearly outside the region.
                    if recovered_distance is not None and 0 < recovered_distance <= 1500:
                        transfer_distance_km = recovered_distance
                        used_road_distance = True
            # Never return a multi-thousand-kilometre distance for a known
            # Tamil Nadu district pair. If coordinates cannot be recovered,
            # fall back to an explicitly configured lead time or needs_review.
            if inferred_tamil_nadu_route and transfer_distance_km is not None and transfer_distance_km > 1500:
                logger.error(
                    "B2B route remains implausible after district geocoding; suppressing distance: "
                    "source_district=%s destination_district=%s distance_km=%s",
                    source_district, buyer_district, transfer_distance_km,
                )
                transfer_distance_km = None
                used_road_distance = False

    # If warehouse coordinates are missing (not just corrupted), recover a
    # useful regional estimate from the source and business district centres.
    # This is explicitly a district-to-district planning estimate, not a claim
    # that the exact warehouse pins were located. It prevents the UI getting
    # stuck at NEEDS REVIEW solely because older warehouse records lack GPS.
    if transfer_distance_km is None and inferred_tamil_nadu_route:
        geocoded_source = await _geocode_indian_district(source_district) or _fallback_tamil_nadu_district_coords(source_district)
        geocoded_destination = await _geocode_indian_district(buyer_district) or _fallback_tamil_nadu_district_coords(buyer_district)
        if geocoded_source and geocoded_destination:
            recovered_distance = await _road_distance_km_between(geocoded_source, geocoded_destination)
            if recovered_distance is not None and 0 < recovered_distance <= 1500:
                transfer_distance_km = recovered_distance
                used_road_distance = True
                transit_estimate_basis = "district_centre_road_estimate_plus_2h_handling_buffer"
            else:
                # If the road router is unavailable, use the district-centre
                # straight-line distance with a road detour factor.
                straight_line_km = haversine_km(
                    geocoded_source[1], geocoded_source[0],
                    geocoded_destination[1], geocoded_destination[0],
                )
                if 0 < straight_line_km <= 1200:
                    transfer_distance_km = round(straight_line_km, 1)
                    used_road_distance = False
                    transit_estimate_basis = "district_centre_straight_line_fallback_plus_road_factor_and_2h_buffer"

    # Do not trust per-order lead times here: older orders may contain an ETA
    # persisted from malformed/swapped coordinates (for example, hundreds of
    # hours for a short regional transfer). Recalculate from the current validated
    # warehouse-to-warehouse route every time the recommendation is requested.
    # Prefer road distance; when OSRM is unavailable, the fallback is straight-line
    # distance, so apply a road factor before estimating travel and handling time.
    estimated_transit_hours = None
    transit_estimate_basis = "needs_review"
    if transfer_distance_km is not None and transfer_distance_km >= 0:
        road_distance_for_eta = transfer_distance_km
        if not used_road_distance:
            road_distance_for_eta = transfer_distance_km * 1.25
            transit_estimate_basis = "straight_line_fallback_road_factor_plus_2h_handling_buffer"
        else:
            transit_estimate_basis = "road_distance_plus_2h_handling_buffer"
        estimated_transit_hours = round((road_distance_for_eta / 35.0) + 2.0, 1)
    else:
        # If valid coordinates are unavailable, only use an explicit warehouse
        # operational lead time. Ignore stale order-level values.
        for configured in (
            source.get("estimatedTransferHours"),
            source.get("transferLeadTimeHours"),
            destination.get("estimatedTransferHours"),
            destination.get("transferLeadTimeHours"),
        ):
            try:
                parsed = float(configured) if configured is not None else None
                if parsed is not None and 0 < parsed <= 168:
                    estimated_transit_hours = parsed
                    transit_estimate_basis = "warehouse_configured_lead_time_coordinates_unavailable"
                    break
            except (TypeError, ValueError):
                continue

    dispatch_cutoff = (
        order.get("transferDispatchCutoff")
        or source.get("transferDispatchCutoff")
        or source.get("dispatchCutoff")
        or destination.get("transferDispatchCutoff")
        or destination.get("dispatchCutoff")
    )
    if isinstance(dispatch_cutoff, str):
        try:
            dispatch_cutoff = datetime.fromisoformat(dispatch_cutoff.replace("Z", "+00:00"))
            if dispatch_cutoff.tzinfo is not None:
                dispatch_cutoff = dispatch_cutoff.astimezone(timezone.utc).replace(tzinfo=None)
        except (TypeError, ValueError):
            dispatch_cutoff = None

    if same_district and not delivery_deadline:
        schedule_status = "needs_review"
        schedule_reason = "Local delivery cannot be scheduled until the business delivery date and morning time slot are confirmed."
    elif same_district:
        schedule_status = "local_delivery"
        schedule_reason = "No inter-warehouse transfer is required. Assign a local delivery team and stage the order before the confirmed morning slot."
    elif not delivery_deadline:
        schedule_status = "needs_review"
        schedule_reason = "Delivery date/time is missing or invalid; confirm a business delivery date and morning time slot before dispatch."
    elif estimated_transit_hours is None:
        schedule_status = "needs_review"
        schedule_reason = "Transfer travel-time estimate is not configured. Set estimatedTransferHours/transferLeadTimeHours before confirming on-time feasibility."
    else:
        now_for_plan = datetime.utcnow()
        required_arrival = delivery_deadline
        planned_arrival = now_for_plan + timedelta(hours=estimated_transit_hours)
        # Warehouse transfer timing is based on whether stock can reach the
        # destination warehouse before the business deadline. A previous-day
        # dispatch rule or farmer pickup window must not independently make a
        # transfer urgent; the destination warehouse handles last-mile delivery.
        if planned_arrival > required_arrival:
            schedule_status = "urgent"
            schedule_reason = "Estimated arrival at the destination warehouse is after the business delivery deadline. Mark this order urgent so the destination warehouse can coordinate recovery and final delivery."
        else:
            schedule_status = "feasible"
            schedule_reason = "Estimated arrival at the destination warehouse is before the business delivery deadline. The destination warehouse has time to process the order and complete final delivery."

    return {"success": True, "data": {
        "available": True,
        "fulfillmentRoute": route,
        "routingBasis": "district",
        "sourceWarehouseId": source_id,
        "sourceWarehouseName": source.get("name") or source.get("warehouseName") or source.get("code") or "Source Warehouse",
        "destinationWarehouseId": destination_id,
        "destinationWarehouseName": destination_name,
        "sourceDistrict": source_district,
        "destinationDistrict": _normalized_district(destination),
        "businessDistrict": buyer_district,
        "farmerCount": len({str(p.get("farmerId") or p.get("farmerUserId") or (p.get("farmerInfo") or {}).get("id") or (p.get("farmer") or {}).get("id") or p.get("_id")) for p in portions}) or 1,
        "portionCount": max(1, len(portions)),
        "destinationAvailableCapacityKg": round(available_capacity, 2),
        "schedulePlan": {
            "status": schedule_status,
            "currentTime": now_for_plan.isoformat() if not same_district and isinstance(delivery_deadline, datetime) and estimated_transit_hours is not None else None,
            "estimatedArrivalAt": planned_arrival.isoformat() if not same_district and isinstance(delivery_deadline, datetime) and estimated_transit_hours is not None else None,
            "deliveryDeadline": delivery_deadline.isoformat() if isinstance(delivery_deadline, datetime) else None,
            "arrivalComparison": (
                "after_deadline" if planned_arrival > delivery_deadline else "before_deadline"
            ) if not same_district and isinstance(delivery_deadline, datetime) and estimated_transit_hours is not None else None,
            "transferDistanceKm": transfer_distance_km,
            "estimatedTransitHours": estimated_transit_hours,
            "transitEstimateBasis": transit_estimate_basis if not same_district else "not_required",
            "dispatchCutoff": dispatch_cutoff.isoformat() if isinstance(dispatch_cutoff, datetime) else None,
            "recommendedDispatchDate": (delivery_deadline.date() - timedelta(days=1)).isoformat() if isinstance(delivery_deadline, datetime) and not same_district else None,
            "reason": schedule_reason,
        },
        "reason": reason,
    }}


@router.get("/warehouse/fulfillment/destination-warehouses")
async def list_b2b_destination_warehouses(
    orderId: str = Query(...),
    current_user: dict = Depends(get_current_user),
):
    """Return active, sufficiently-capacitated warehouses in the buyer's delivery district."""
    role = str(current_user.get("role") or "").lower()
    if role not in ("warehouse", "warehouse_manager", "warehouse_staff", "admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Only warehouse staff can select a destination warehouse")
    if not ObjectId.is_valid(orderId):
        raise HTTPException(status_code=400, detail="Invalid B2B order ID")
    order = await order_repo.find_one({"_id": ObjectId(orderId), "deletedAt": None})
    if not order:
        raise HTTPException(status_code=404, detail="B2B order not found")
    if order.get("status") != ORDER_WAREHOUSE_RECEIVED or order.get("warehouseQualityCheck") != "passed":
        raise HTTPException(status_code=400, detail="Source warehouse receipt and passed quality inspection are required")
    required_kg = float(order.get("receivedQuantityKg") or order.get("packedQuantityKg") or order.get("quantityKg") or 0)
    if required_kg <= 0:
        raise HTTPException(status_code=400, detail="Order quantity is required before selecting a destination")

    warehouses = await warehouse_repo.find_many({"deletedAt": None}, limit=500)
    buyer_district = _normalized_b2b_business_district(order, warehouses)
    if not buyer_district:
        return {
            "success": True,
            "data": {
                "warehouses": [],
                "requiredCapacityKg": round(required_kg, 2),
                "deliveryDistrict": "",
                "message": "The business delivery district could not be identified from its saved address. Correct the delivery district before selecting a destination warehouse.",
            },
        }

    buyer_coords = _location_coords_from_doc({"location": order.get("deliveryLocation")}) or _location_coords_from_doc(order)
    options = []
    for warehouse in warehouses:
        wid = str(warehouse.get("_id") or warehouse.get("id") or "")
        if not wid or wid == str(order.get("sourceWarehouseId") or ""):
            continue
        state = str(warehouse.get("status") or warehouse.get("operationalStatus") or "active").lower()
        if state not in ("active", "operational", "enabled", "open"):
            continue

        # Resolve the warehouse district from its explicit profile fields first,
        # then from its configured district/service-area list.
        warehouse_district = _normalized_district(warehouse)
        if not warehouse_district:
            for field in ("serviceAreas", "serviceDistricts", "supportedDistricts", "districts", "operatingDistricts"):
                configured = warehouse.get(field)
                if isinstance(configured, str):
                    configured = [configured]
                if not isinstance(configured, (list, tuple, set)):
                    continue
                for entry in configured:
                    if isinstance(entry, dict):
                        entry = entry.get("district") or entry.get("districtName") or entry.get("name") or entry.get("city")
                    candidate = str(entry or "").strip()
                    if candidate and not candidate.isdigit() and _district_key(candidate) == buyer_district:
                        warehouse_district = buyer_district
                        break
                if warehouse_district:
                    break
        if not warehouse_district or _district_key(warehouse_district) != buyer_district:
            continue

        total = warehouse.get("totalCapacity", warehouse.get("capacity"))
        used = warehouse.get("usedCapacity", warehouse.get("occupiedCapacity", 0))
        try:
            spare = float(total) - float(used or 0)
        except (TypeError, ValueError):
            # Do not present a warehouse as eligible when capacity is unknown.
            continue
        if spare < required_kg:
            continue

        coords = _location_coords_from_doc(warehouse)
        distance = None
        if buyer_coords and coords:
            distance = round(haversine_km(buyer_coords[1], buyer_coords[0], coords[1], coords[0]), 1)
        options.append({
            "id": wid,
            "name": warehouse.get("name") or warehouse.get("warehouseName") or warehouse.get("code") or f"Warehouse {wid[-6:]}",
            "district": warehouse_district,
            "city": warehouse.get("city"),
            "availableCapacityKg": round(spare, 2),
            "requiredCapacityKg": round(required_kg, 2),
            "distanceToBusinessKm": distance,
        })

    options.sort(key=lambda item: (item["distanceToBusinessKm"] is None, item["distanceToBusinessKm"] or 0, item["name"].lower()))
    return {
        "success": True,
        "data": {
            "warehouses": options,
            "requiredCapacityKg": round(required_kg, 2),
            "deliveryDistrict": buyer_district,
            "message": None if options else f"No active warehouse in {buyer_district} has at least {required_kg:g} kg of available capacity.",
        },
    }


def _district_key(value: Any) -> str:
    """Normalize district/locality labels before comparing farm pickup ownership."""
    key = re.sub(r"[^a-z0-9]", "", str(value or "").strip().casefold())
    # Known locality names seen in existing AgriConnect farmer addresses.
    # These are aliases for district matching only; do not change stored addresses.
    aliases = {
        "trichy": "tiruchirappalli",
        "trichirapalli": "tiruchirappalli",
        "tiruchirapalli": "tiruchirappalli",
        "manachanallur": "tiruchirappalli",
        "manachanallurtrichy": "tiruchirappalli",
        "chettikulam": "perambalur",
    }
    return aliases.get(key, key)


def _b2b_order_visible_to_warehouse(
    order: Dict[str, Any],
    warehouse_id: str,
    warehouse_district: str = "",
    farm_district: str = "",
    configured_districts: Optional[set[str]] = None,
) -> bool:
    """Apply warehouse ownership rules consistently to a B2B order."""
    warehouse_id = str(warehouse_id or "")
    status = str(order.get("status") or "")
    source_id = str(
        order.get("sourceWarehouseId")
        or order.get("receivedAtWarehouseId")
        or order.get("warehouseId")
        or order.get("pickupWarehouseId")
        or ""
    )
    route = (order.get("deliveryPricing") or {}).get("route") if isinstance(order.get("deliveryPricing"), dict) else {}
    source_ids = {
        str(value)
        for value in (
            order.get("sourceWarehouseId"),
            order.get("receivedAtWarehouseId"),
            order.get("warehouseId"),
            order.get("pickupWarehouseId"),
            order.get("assignedWarehouseId"),
            route.get("sourceWarehouseId") if isinstance(route, dict) else None,
        )
        if value
    }
    destination_id = str(order.get("destinationWarehouseId") or "")

    # Once consolidation is completed, final delivery ownership belongs to
    # the warehouse that holds the consolidated stock. For inter-district
    # routes this is the destination warehouse; for same-district routes it
    # remains the source/current warehouse.
    transfer_stage = str(
        order.get("transferStatus") or order.get("warehouseFulfillmentStage") or ""
    ).strip().lower().replace("-", "_").replace(" ", "_")
    consolidation_status = str(order.get("consolidationStatus") or "").strip().lower()
    consolidation_completed = bool(
        order.get("consolidationCompletedAt") or order.get("consolidatedAt")
        or transfer_stage in {"consolidated", "ready_for_business_delivery"}
        or consolidation_status in {"consolidated", "completed"}
        or status in {"consolidated", "ready_for_business_delivery"}
    )
    if consolidation_completed:
        delivery_owner_id = destination_id or source_id
        return bool(warehouse_id and delivery_owner_id == warehouse_id)

    # Destination receipt is the warehouse-ownership hand-off. Prefer the
    # explicit receipt fields / transfer stage over a stale primary status so
    # the source warehouse cannot keep processing an order already received.
    destination_received = (
        status == ORDER_DESTINATION_RECEIVED
        or transfer_stage in {
            "destination_warehouse_received",
            "destination_received",
            "received_at_destination",
        }
        or bool(order.get("destinationReceivedAt") or order.get("destinationWarehouseReceivedAt"))
    )
    if destination_received:
        return bool(warehouse_id and destination_id == warehouse_id)

    if status == ORDER_READY_FOR_PICKUP:
        if str(order.get("pickupTeam") or "").strip():
            pickup_owner = str(
                order.get("pickupWarehouseId")
                or order.get("assignedWarehouseId")
                or source_id
            )
            return bool(warehouse_id and pickup_owner == warehouse_id)

        farm_key = _district_key(normalize_collection_district(farm_district))
        if not farm_key:
            return bool(warehouse_id and warehouse_id in source_ids)

        coverage = {
            _district_key(normalize_collection_district(value))
            for value in (configured_districts or set())
            if str(value or "").strip()
        }
        if not coverage and warehouse_district:
            coverage.add(_district_key(normalize_collection_district(warehouse_district)))
        coverage.discard("")
        return farm_key in coverage

    if status == ORDER_TRANSFER_IN_TRANSIT:
        if order.get("transferPartnerStatus") == "arrived_at_destination":
            return bool(warehouse_id and destination_id == warehouse_id)
        return bool(warehouse_id and source_id == warehouse_id)

    if status == ORDER_DESTINATION_RECEIVED:
        return bool(warehouse_id and destination_id == warehouse_id)

    if status in (ORDER_IN_TRANSIT, ORDER_DELIVERED):
        if destination_id and source_id != destination_id and order.get("fulfillmentRoute") == "long_distance":
            return bool(warehouse_id and destination_id == warehouse_id)
        return bool(warehouse_id and warehouse_id in (source_id, destination_id))

    return bool(warehouse_id and source_id == warehouse_id)


def _district_from_doc(doc: Optional[Dict[str, Any]]) -> str:
    if not isinstance(doc, dict):
        return ""
    for key in ("district", "districtName", "farmDistrict", "warehouseDistrict", "deliveryDistrict"):
        value = doc.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for parent_key in (
        "address", "location", "farmAddress", "farmerAddress", "warehouseAddress",
        "profile", "farmLocation", "farmDetails", "farm", "addressDetails",
        "farmerInfo", "businessAddress", "contactInfo",
    ):
        parent = doc.get(parent_key)
        if isinstance(parent, dict):
            for key in ("district", "districtName", "district_name", "farmDistrict", "warehouseDistrict"):
                value = parent.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        elif isinstance(parent, list):
            for entry in parent:
                if isinstance(entry, dict):
                    for key in ("district", "districtName", "district_name", "farmDistrict"):
                        value = entry.get(key)
                        if isinstance(value, str) and value.strip():
                            return value.strip()
    # Older farmer profiles sometimes only retain the farm locality/city field.
    for key in ("farmCity", "village", "town", "city", "locality"):
        value = doc.get(key)
        if isinstance(value, str) and value.strip():
            normalized = _district_key(normalize_collection_district(value))
            canonical_names = {
                "tiruchirappalli": "Tiruchirappalli",
                "perambalur": "Perambalur",
            }
            return canonical_names.get(normalized, value.strip())
    return ""

def _b2b_farm_district_in_coverage(
    doc: Optional[Dict[str, Any]],
    configured_districts: set[str],
) -> str:
    if not isinstance(doc, dict) or not configured_districts:
        return ""
    sources = [doc]
    for key in (
        "profile", "user", "farm", "farmDetails", "addressDetails",
        "addresses", "farmAddresses", "farmerInfo",
    ):
        value = doc.get(key)
        if isinstance(value, dict):
            sources.append(value)
        elif isinstance(value, list):
            sources.extend(item for item in value if isinstance(item, dict))

    for source in sources:
        for location_key in (
            "farmAddress", "farmerAddress", "farmLocation", "location",
            "address", "formattedAddress",
        ):
            matched = farmer_collection_district(
                source,
                source.get(location_key),
                configured_districts,
            )
            if matched:
                return matched
    return ""


async def _b2b_farm_district(
    order: Dict[str, Any],
    configured_districts: Optional[set[str]] = None,
) -> str:
    """Resolve farm district across current and legacy farmer/profile schemas."""
    farmer_id = order.get("farmerId") or order.get("farmerUserId")
    farmer_docs: List[Dict[str, Any]] = []
    if farmer_id:
        farmer_id_text = str(farmer_id).strip()
        values: List[Any] = [farmer_id_text]
        if ObjectId.is_valid(farmer_id_text):
            values.append(ObjectId(farmer_id_text))
        queries = [
            {"userId": {"$in": values}},
            {"user_id": {"$in": values}},
            {"_id": {"$in": values}},
        ]
        for query in queries:
            try:
                doc = await farmer_repository.find_one(query)
                if doc and doc not in farmer_docs:
                    farmer_docs.append(doc)
            except Exception:
                continue
            try:
                doc = await farmer_profile_repo.find_one(query)
                if doc and doc not in farmer_docs:
                    farmer_docs.append(doc)
            except Exception:
                continue
        # Repository filters may miss old records without deletedAt. Search the
        # concrete collections as a fallback, using both string and ObjectId IDs.
        db = MongoDB.db
        if db is not None:
            for collection_name in ("farmer_profiles", "farmers"):
                for query in queries:
                    try:
                        doc = await db[collection_name].find_one(query)
                        if doc and doc not in farmer_docs:
                            farmer_docs.append(doc)
                    except Exception:
                        continue
    for farmer_doc in farmer_docs:
        district = _b2b_farm_district_in_coverage(
            farmer_doc,
            configured_districts or set(),
        )
        if district:
            return district
        district = _district_from_doc(farmer_doc)
        if district:
            return district
        for parent_key in ("profile", "user", "farm", "farmDetails", "addressDetails", "addresses", "farmAddresses"):
            parent = farmer_doc.get(parent_key)
            if isinstance(parent, dict):
                district = _district_from_doc(parent)
                if district:
                    return district
            if isinstance(parent, list):
                for entry in parent:
                    if isinstance(entry, dict):
                        district = _district_from_doc(entry)
                        if district:
                            return district
    district = _b2b_farm_district_in_coverage(order, configured_districts or set())
    if district:
        return district
    # Some legacy order records snapshot the farm location at order creation.
    for key in ("farmDistrict", "farmerDistrict", "sourceDistrict", "farmCity", "farmerCity", "farmVillage"):
        value = order.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for parent_key in (
        "farmAddress", "farmerAddress", "farmLocation", "farmerInfo",
        "farmer", "farmDetails", "addressDetails", "addresses", "farmAddresses",
    ):
        parent = order.get(parent_key)
        if isinstance(parent, dict):
            district = _district_from_doc(parent)
            if district:
                return district
        elif isinstance(parent, list):
            for entry in parent:
                if isinstance(entry, dict):
                    district = _district_from_doc(entry)
                    if district:
                        return district
    return ""


def _b2b_audit_json(value: Any) -> Any:
    """Convert MongoDB values in B2B audit details into JSON-safe values."""
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _b2b_audit_json(item) for key, item in value.items() if not str(key).startswith("_")}
    if isinstance(value, (list, tuple)):
        return [_b2b_audit_json(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


@router.get("/warehouse/orders/{order_id}/details")
async def get_b2b_warehouse_order_details(order_id: str, current_user: dict = Depends(get_current_user)):
    """Return buyer, fulfillment, payment, delivery and issue audit details to the owning warehouse."""
    role = str(current_user.get("role") or "").lower()
    if role not in ("warehouse", "warehouse_manager", "warehouse_staff", "admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Only warehouse staff can view B2B order details")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid B2B order ID")
    order = await MongoDB.get_collection("b2b_orders").find_one({
        "_id": ObjectId(order_id),
        "$or": [{"deletedAt": None}, {"deletedAt": {"$exists": False}}, {"deletedAt": ""}],
    })
    if not order:
        raise HTTPException(status_code=404, detail="B2B order not found")
    warehouse_id = await _resolve_b2b_current_warehouse_id(current_user) if role not in ("admin", "super_admin") else ""
    warehouse_ids = {
        str(order.get(key) or "")
        for key in ("sourceWarehouseId", "assignedWarehouseId", "warehouseId", "receivingWarehouseId", "destinationWarehouseId")
        if order.get(key) not in (None, "")
    }
    if role not in ("admin", "super_admin") and (not warehouse_id or warehouse_id not in warehouse_ids):
        raise HTTPException(status_code=403, detail="This B2B order is not assigned to your warehouse")
    # Return an allow-listed operational record, not the complete MongoDB document.
    fields = (
        "orderNumber", "rfqNumber", "rfqId", "status", "createdAt", "updatedAt",
        "businessName", "buyerName", "businessUserId", "businessProfileId",
        "businessInfo", "buyerInfo", "buyerDetails", "contactName", "contactPerson",
        "contactPhone", "businessPhone", "buyerPhone", "phone", "contactEmail",
        "businessEmail", "buyerEmail", "email", "deliveryAddress", "businessAddress",
        "shippingAddress", "deliveryLocation", "deliveryDistrict", "deliveryCity",
        "items", "productName", "category", "quantityKg", "quantity", "unitPrice",
        "totalAmount", "subtotal", "deliveryFee", "taxAmount", "packedQuantityKg",
        "receivedQuantityKg", "destinationReceivedQuantityKg", "warehouseQualityCheck",
        "qualityCheck", "qualityNotes", "warehouseQualityNotes", "destinationQualityCheck",
        "sourceWarehouseId", "sourceWarehouseName", "assignedWarehouseId", "warehouseId",
        "receivingWarehouseId", "destinationWarehouseId", "destinationWarehouseName",
        "fulfillmentRoute", "deliveryType", "warehouseTransferSide", "transferDispatchedAt",
        "destinationReceivedAt", "pickupTeam", "pickupTeamName", "pickupVehicle",
        "finalDeliveryPartner", "finalDeliveryPartnerId", "finalDeliveryPartnerUserId",
        "finalDeliveryPartnerName", "finalDeliveryStartedAt", "deliveredAt", "deliveredBy",
        "deliveryRecipientName", "deliveryGoodsCondition", "deliveryHandoverConfirmed",
        "deliveryProof", "deliveryNotes", "paymentMode", "paymentMethod", "paymentStatus",
        "paidAmount", "onlinePaidAmount", "cashCollectedAmount", "cashSettledAmount",
        "cashSettlementStatus", "cashCollectionHistory", "cashSettlementHistory",
        "paymentHistory", "transactions", "paymentTransactionId", "gatewayPaymentId",
        "gatewayOrderId", "paymentVerifiedAt", "lastOnlinePaymentAt", "lastCashCollectedAt",
        "lastCashSettledAt", "goodsReceipt", "issues", "complaints", "disputes",
        "issueHistory", "resolutionHistory", "deliveryDeadline", "requiredDate",
        "scheduledDeliveryDate", "deliveryTimeSlot", "pickupDate", "pickupWindowStart",
        "pickupWindowEnd", "completedAt",
    )
    data = {field: order.get(field) for field in fields if field in order}
    data["id"] = str(order["_id"])
    data["orderNumber"] = data.get("orderNumber") or ("B2B-" + str(order["_id"])[-6:].upper())

    # Business profile is the canonical source for buyer contact information;
    # the B2B order itself may only retain the profile/user references.
    profile_id = order.get("businessProfileId")
    profile = None
    try:
        if profile_id and not isinstance(profile_id, ObjectId):
            profile_id = ObjectId(str(profile_id))
        if isinstance(profile_id, ObjectId):
            profile = await profile_repo.find_one({"_id": profile_id})
    except Exception:
        profile = None
    if profile:
        data["businessInfo"] = {
            **(data.get("businessInfo") if isinstance(data.get("businessInfo"), dict) else {}),
            "businessName": data.get("businessName") or profile.get("businessName"),
            "businessType": profile.get("businessType"),
            "contactPerson": profile.get("contactPerson"),
            "phone": profile.get("phone"),
            "email": profile.get("email"),
            "gstin": profile.get("gstin"),
            "address": profile.get("address"),
            "district": profile.get("district"),
            "city": profile.get("city"),
            "state": profile.get("state"),
        }
        data["businessName"] = data.get("businessName") or profile.get("businessName")
        data["contactName"] = data.get("contactName") or profile.get("contactPerson")
        data["contactPhone"] = data.get("contactPhone") or data.get("businessPhone") or profile.get("phone")
        data["contactEmail"] = data.get("contactEmail") or data.get("businessEmail") or profile.get("email")
        data["businessAddress"] = data.get("businessAddress") or profile.get("address")
    business_user_id = order.get("businessUserId")
    try:
        if business_user_id and not isinstance(business_user_id, ObjectId):
            business_user_id = ObjectId(str(business_user_id))
        if isinstance(business_user_id, ObjectId):
            buyer_user = await user_repository.find_one({"_id": business_user_id})
            if buyer_user:
                data["contactName"] = data.get("contactName") or " ".join(
                    part for part in (str(buyer_user.get("firstName") or "").strip(), str(buyer_user.get("lastName") or "").strip()) if part
                ) or buyer_user.get("name")
                data["contactPhone"] = data.get("contactPhone") or buyer_user.get("phone") or buyer_user.get("mobile")
                data["contactEmail"] = data.get("contactEmail") or buyer_user.get("email")
    except Exception:
        pass

    total = max(0.0, float(order.get("totalAmount") or order.get("total") or 0))
    paid = min(total, max(0.0, float(order.get("paidAmount") or order.get("advanceAmount") or 0)))
    data["totalAmount"] = round(total, 2)
    data["paidAmount"] = round(paid, 2)
    data["amountDue"] = round(max(0.0, total - paid), 2)
    data["cashCollectedAmount"] = round(float(order.get("cashCollectedAmount") or 0), 2)
    data["cashSettledAmount"] = round(float(order.get("cashSettledAmount") or 0), 2)
    data["cashAwaitingSettlement"] = round(max(0.0, data["cashCollectedAmount"] - data["cashSettledAmount"]), 2)
    return {"success": True, "data": {"order": _b2b_audit_json(data)}}


async def _require_b2b_warehouse_audit_order(order_id: str, current_user: dict) -> Dict[str, Any]:
    role = str(current_user.get("role") or "").lower()
    if role not in ("warehouse", "warehouse_manager", "warehouse_staff", "admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Only warehouse staff can manage B2B order issues")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid B2B order ID")
    order = await MongoDB.get_collection("b2b_orders").find_one({"_id": ObjectId(order_id), "$or": [{"deletedAt": None}, {"deletedAt": {"$exists": False}}, {"deletedAt": ""}]})
    if not order:
        raise HTTPException(status_code=404, detail="B2B order not found")
    warehouse_id = await _resolve_b2b_current_warehouse_id(current_user) if role not in ("admin", "super_admin") else ""
    warehouse_ids = {str(order.get(key) or "") for key in ("sourceWarehouseId", "assignedWarehouseId", "warehouseId", "receivingWarehouseId", "destinationWarehouseId") if order.get(key) not in (None, "")}
    if role not in ("admin", "super_admin") and (not warehouse_id or warehouse_id not in warehouse_ids):
        raise HTTPException(status_code=403, detail="This B2B order is not assigned to your warehouse")
    return order


@router.post("/warehouse/orders/{order_id}/issues")
async def create_b2b_warehouse_order_issue(order_id: str, payload: Dict[str, Any] = Body(...), current_user: dict = Depends(get_current_user)):
    order = await _require_b2b_warehouse_audit_order(order_id, current_user)
    category = str(payload.get("category") or "other").strip().lower()
    description = str(payload.get("description") or "").strip()
    if not description:
        raise HTTPException(status_code=400, detail="Enter an issue description")
    if len(description) > 2000:
        raise HTTPException(status_code=400, detail="Issue description must be 2000 characters or fewer")
    issue = {
        "id": str(ObjectId()),
        "category": category,
        "description": description,
        "status": "open",
        "reportedBy": str(current_user.get("_id") or ""),
        "reportedByRole": str(current_user.get("role") or ""),
        "reportedAt": datetime.utcnow(),
        "updatedAt": datetime.utcnow(),
        "resolutionNotes": "",
    }
    history = list(order.get("issueHistory") or [])
    history.append(issue)
    await MongoDB.get_collection("b2b_orders").update_one({"_id": order["_id"]}, {"$set": {"issueHistory": history, "updatedAt": datetime.utcnow()}})
    return {"success": True, "data": {"issue": _b2b_audit_json(issue)}, "message": "B2B order issue recorded"}


@router.patch("/warehouse/orders/{order_id}/issues/{issue_id}/resolve")
async def resolve_b2b_warehouse_order_issue(order_id: str, issue_id: str, payload: Dict[str, Any] = Body(...), current_user: dict = Depends(get_current_user)):
    order = await _require_b2b_warehouse_audit_order(order_id, current_user)
    notes = str(payload.get("resolutionNotes") or "").strip()
    if not notes:
        raise HTTPException(status_code=400, detail="Enter resolution notes before closing the issue")
    history = list(order.get("issueHistory") or [])
    issue = next((item for item in history if str(item.get("id") or item.get("_id") or "") == issue_id), None)
    if not issue:
        raise HTTPException(status_code=404, detail="Issue not found for this B2B order")
    if str(issue.get("status") or "").lower() == "resolved":
        raise HTTPException(status_code=409, detail="This issue is already resolved")
    now = datetime.utcnow()
    issue.update({"status": "resolved", "resolutionNotes": notes, "resolvedBy": str(current_user.get("_id") or ""), "resolvedAt": now, "updatedAt": now})
    await MongoDB.get_collection("b2b_orders").update_one({"_id": order["_id"]}, {"$set": {"issueHistory": history, "updatedAt": now}})
    return {"success": True, "data": {"issue": _b2b_audit_json(issue)}, "message": "B2B order issue marked resolved"}


@router.get("/warehouse/cash-collections")
async def list_b2b_cod_cash_collections(current_user: dict = Depends(get_current_user)):
    role = str(current_user.get("role") or "").lower()
    if role not in ("warehouse", "warehouse_manager", "warehouse_staff", "admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Only warehouse staff can view COD cash collections")
    warehouse_id = await _resolve_b2b_current_warehouse_id(current_user) if role not in ("admin", "super_admin") else ""
    orders = await MongoDB.get_collection("b2b_orders").find({"cashCollectedAmount": {"$gt": 0}, "$or": [{"deletedAt": None}, {"deletedAt": {"$exists": False}}, {"deletedAt": ""}]}).sort("lastCashCollectedAt", -1).to_list(length=500)
    items = []
    for order in orders:
        source_ids = {str(order.get(key) or "") for key in ("sourceWarehouseId", "assignedWarehouseId", "warehouseId", "receivingWarehouseId", "destinationWarehouseId")}
        if role not in ("admin", "super_admin") and (not warehouse_id or warehouse_id not in source_ids): continue
        collected = round(float(order.get("cashCollectedAmount") or 0), 2)
        settled = round(float(order.get("cashSettledAmount") or 0), 2)
        due = round(max(0.0, collected - settled), 2)
        if due <= 0: continue
        items.append({"orderId": str(order.get("_id")), "orderNumber": order.get("orderNumber") or ("B2B-" + str(order.get("_id"))[-6:].upper()), "businessName": order.get("businessName") or order.get("buyerName") or "Business buyer", "deliveryPartner": order.get("finalDeliveryPartnerName") or str(order.get("finalDeliveryPartner") or ""), "cashCollectedAmount": collected, "cashSettledAmount": settled, "awaitingSettlement": due, "lastCashCollectedAt": order.get("lastCashCollectedAt")})
    return {"success": True, "data": {"collections": items, "count": len(items), "totalAwaitingSettlement": round(sum(item["awaitingSettlement"] for item in items), 2)}}


@router.post("/warehouse/cash-collections/{order_id}/confirm-settlement")
async def confirm_b2b_cod_cash_settlement(order_id: str, current_user: dict = Depends(get_current_user)):
    role = str(current_user.get("role") or "").lower()
    if role not in ("warehouse", "warehouse_manager", "warehouse_staff", "admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Only warehouse staff can confirm COD cash settlement")
    if not ObjectId.is_valid(order_id): raise HTTPException(status_code=400, detail="Invalid B2B order ID")
    orders = MongoDB.get_collection("b2b_orders")
    order = await orders.find_one({"_id": ObjectId(order_id)})
    if not order: raise HTTPException(status_code=404, detail="B2B order not found")
    warehouse_id = await _resolve_b2b_current_warehouse_id(current_user) if role not in ("admin", "super_admin") else ""
    source_ids = {str(order.get(key) or "") for key in ("sourceWarehouseId", "assignedWarehouseId", "warehouseId", "receivingWarehouseId", "destinationWarehouseId")}
    if role not in ("admin", "super_admin") and (not warehouse_id or warehouse_id not in source_ids):
        raise HTTPException(status_code=403, detail="This B2B order is not assigned to your warehouse")
    collected = round(float(order.get("cashCollectedAmount") or 0), 2)
    settled = round(float(order.get("cashSettledAmount") or 0), 2)
    due = round(max(0.0, collected - settled), 2)
    if due <= 0: raise HTTPException(status_code=409, detail="There is no outstanding partner cash to settle")
    now = datetime.utcnow()
    history = list(order.get("cashSettlementHistory") or [])
    history.append({"amount": due, "confirmedBy": str(current_user.get("_id") or ""), "confirmedAt": now, "warehouseId": warehouse_id or None, "status": "settled"})
    result = await orders.update_one({"_id": order["_id"], "cashCollectedAmount": collected, "cashSettledAmount": settled}, {"$set": {"cashSettledAmount": collected, "cashSettlementHistory": history, "cashSettlementStatus": "settled", "lastCashSettledAt": now, "updatedAt": now}})
    if not result.modified_count: raise HTTPException(status_code=409, detail="Cash settlement changed while confirming. Refresh and try again.")
    return {"success": True, "data": {"orderId": order_id, "settledAmount": due, "cashSettlementStatus": "settled"}, "message": f"Confirmed receipt of ₹{due:.2f} COD cash from the delivery partner."}


async def _resolve_b2b_current_warehouse_id(current_user: Dict[str, Any]) -> str:
    """Resolve the warehouse attached to the signed-in warehouse account."""
    direct = str(current_user.get("warehouseId") or current_user.get("assignedWarehouseId") or "").strip()
    if ObjectId.is_valid(direct):
        registered = await warehouse_repo.find_one({"_id": ObjectId(direct), "deletedAt": None})
        if registered:
            return direct
    user_id = str(current_user.get("_id") or current_user.get("id") or "").strip()
    user_values: List[Any] = [user_id]
    if ObjectId.is_valid(user_id):
        user_values.append(ObjectId(user_id))
    links: List[Dict[str, Any]] = [
        {"userId": {"$in": user_values}},
        {"user_id": {"$in": user_values}},
        {"managerId": {"$in": user_values}},
        {"managerUserId": {"$in": user_values}},
        {"ownerId": {"$in": user_values}},
        {"warehouseManagerId": {"$in": user_values}},
        {"accountId": {"$in": user_values}},
        {"createdBy": {"$in": user_values}},
        {"staffUserIds": {"$in": user_values}},
        {"staffIds": {"$in": user_values}},
        {"members.userId": {"$in": user_values}},
        {"members.user_id": {"$in": user_values}},
        {"users.userId": {"$in": user_values}},
    ]
    email = str(current_user.get("email") or "").strip().lower()
    if email:
        links.extend([
            {"managerEmail": email}, {"contactEmail": email}, {"email": email},
            {"staffEmails": email}, {"members.email": email}, {"users.email": email},
        ])
    warehouse = await warehouse_repo.find_one({"deletedAt": None, "$or": links})
    if warehouse and warehouse.get("_id") is not None:
        return str(warehouse["_id"])
    return ""


@router.put("/warehouse/fulfillment/{order_id}")
async def update_b2b_warehouse_fulfillment(
    order_id: str,
    data: B2BLogisticsAction,
    current_user: dict = Depends(get_current_user),
):
    """Role-checked pickup, warehouse receiving, transfer, and final-delivery actions."""
    role = str(current_user.get("role") or "").lower()
    allowed_warehouse = ("warehouse", "warehouse_manager", "warehouse_staff", "admin", "super_admin")
    allowed_delivery = ("delivery", "delivery_partner", "delivery_manager", "admin", "super_admin")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid B2B order ID")
    order = await order_repo.find_one({"_id": ObjectId(order_id), "deletedAt": None})
    if not order:
        raise HTTPException(status_code=404, detail="B2B order not found")
    original_stage = order.get("status")
    _ensure_b2b_order_activity_history(order)
    if order.get("status") != original_stage:
        await order_repo.update({"_id": order["_id"]}, {
            "status": order.get("status"),
            "qualityCheck": order.get("qualityCheck"),
            "statusHistory": order.get("statusHistory") or [],
            "updatedAt": order.get("updatedAt") or datetime.utcnow(),
        })
    current = order.get("status")
    update: Dict[str, Any] = {"updatedAt": datetime.utcnow()}
    action = data.action

    # Once the warehouse workflow reaches its terminal stage, reject every
    # repeated logistics action even if a stale status field was later changed.
    if _b2b_warehouse_workflow_is_complete(order):
        raise HTTPException(status_code=409, detail="This B2B order has completed its warehouse workflow and cannot be processed again.")

    if action == "assign_pickup":
        if role not in allowed_warehouse:
            raise HTTPException(status_code=403, detail="Only warehouse staff can assign farm pickup")
        if current != ORDER_READY_FOR_PICKUP:
            raise HTTPException(status_code=400, detail="Only orders marked Ready for Pickup can be assigned")
        if order.get("pickupTeam"):
            raise HTTPException(status_code=409, detail="A pickup partner is already assigned through another warehouse page. Refresh to view the existing assignment.")
        if not data.pickupTeam or not data.vehicle:
            raise HTTPException(status_code=400, detail="Pickup team and vehicle are required")
        pickup_partner_id = data.pickupTeam.strip()
        if not ObjectId.is_valid(pickup_partner_id):
            raise HTTPException(status_code=400, detail="Select a registered pickup partner from the approved team list.")
        acting_warehouse_id = await _resolve_b2b_current_warehouse_id(current_user)
        pickup_warehouse_id = str(
            acting_warehouse_id
            or order.get("assignedWarehouseId")
            or order.get("sourceWarehouseId")
            or order.get("warehouseId")
            or order.get("receivingWarehouseId")
            or ""
        )
        if not ObjectId.is_valid(pickup_warehouse_id):
            raise HTTPException(status_code=409, detail="This B2B order has no valid source warehouse. Assign its actual pickup warehouse before assigning a pickup partner.")
        pickup_warehouse = await warehouse_repo.find_one({"_id": ObjectId(pickup_warehouse_id), "deletedAt": None})
        if not pickup_warehouse:
            raise HTTPException(status_code=409, detail="The source warehouse assigned to this B2B order is not registered.")
        if role in ("warehouse", "warehouse_manager", "warehouse_staff") and acting_warehouse_id:
            warehouse_district = _district_from_doc(pickup_warehouse)
            configured_districts = warehouse_collection_districts(pickup_warehouse)
            farm_district = await _b2b_farm_district(order, configured_districts)
            pickup_ownership_matches = _b2b_order_visible_to_warehouse(
                order, acting_warehouse_id, warehouse_district, farm_district, configured_districts
            )
            if not pickup_ownership_matches:
                raise HTTPException(
                    status_code=403,
                    detail=f"Farm pickup can only be assigned by the farm's district warehouse or its explicitly assigned source warehouse. Farm district: {farm_district or 'unknown'}; selected warehouse district: {warehouse_district or 'unknown'}.",
                )
        membership = await warehouse_pickup_team_repository.get_membership(pickup_warehouse_id, pickup_partner_id)
        if not membership:
            raise HTTPException(status_code=403, detail="The selected delivery partner is not an approved pickup-team member of this order's source warehouse.")
        try:
            vehicle_capacity = float(membership.get("capacity") or membership.get("vehicleCapacity") or 0)
        except (TypeError, ValueError):
            vehicle_capacity = 0
        quantity = float(order.get("packedQuantityKg") or order.get("quantityKg") or order.get("quantity") or 0)
        if vehicle_capacity <= 0 or quantity <= 0 or quantity > vehicle_capacity:
            raise HTTPException(status_code=409, detail="The selected pickup vehicle has no valid capacity or cannot carry this B2B order quantity.")

        # Check an existing Pickup Routes reservation before claiming the B2B
        # order. An offered route may be assigned here, but an already assigned
        # route belongs to its confirmed partner and cannot be reassigned.
        routes_collection = MongoDB.get_collection("warehouse_pickup_routes")
        existing_pickup_route = await routes_collection.find_one({
            "$and": [
                {"warehouseId": {"$in": [ObjectId(pickup_warehouse_id), pickup_warehouse_id]}},
                {"deletedAt": None},
                {"status": {"$nin": ["cancelled", "closed", "archived", "returned_to_warehouse"]}},
                {"$or": [
                    {"b2bOrderId": str(order["_id"])},
                    {"stops.b2bOrderId": str(order["_id"])},
                    {"stops.orderId": str(order["_id"])},
                    {"stops.orders.b2bOrderId": str(order["_id"])},
                ]},
            ]
        })
        if existing_pickup_route and existing_pickup_route.get("deliveryPartnerId") and str(existing_pickup_route.get("deliveryPartnerId")) != pickup_partner_id:
            raise HTTPException(status_code=409, detail="This B2B order is already included in a route assigned to another pickup partner.")

        # Atomically claim the B2B order. This is the cross-page lock:
        # Pickup Routes and B2B Fulfillment cannot both win the same order.
        now = datetime.utcnow()
        assignment_source = "b2b_fulfillment"
        claim = await order_repo.collection.update_one(
            {
                "_id": order["_id"],
                "status": ORDER_READY_FOR_PICKUP,
                "$or": [
                    {"pickupTeam": {"$exists": False}},
                    {"pickupTeam": None},
                    {"pickupTeam": ""},
                ],
            },
            {"$set": {
                "pickupTeam": pickup_partner_id,
                "pickupTeamName": membership.get("name") or membership.get("partnerName") or membership.get("displayName") or "Assigned pickup partner",
                "pickupVehicle": data.vehicle.strip(),
                "pickupAssignedAt": now,
                "pickupAssignedBy": str(current_user.get("_id") or ""),
                "pickupWarehouseId": pickup_warehouse_id,
                "sourceWarehouseId": pickup_warehouse_id,
                "assignedWarehouseId": pickup_warehouse_id,
                "pickupAssignmentSource": assignment_source,
                "updatedAt": now,
            }},
        )
        if claim.modified_count != 1:
            latest = await order_repo.find_one({"_id": order["_id"]})
            winner = (latest or {}).get("pickupTeamName") or (latest or {}).get("pickupTeam")
            raise HTTPException(status_code=409, detail=f"This B2B pickup was assigned in another page{f' to {winner}' if winner else ''}. Refresh to view the current assignment.")

        async def release_b2b_pickup_claim() -> None:
            # Release only this request's still-ready claim; never undo a pickup
            # that has already started or been claimed by another partner.
            await order_repo.collection.update_one(
                {"_id": order["_id"], "status": ORDER_READY_FOR_PICKUP, "pickupTeam": pickup_partner_id},
                {"$unset": {
                    "pickupTeam": "", "pickupTeamName": "", "pickupVehicle": "",
                    "pickupAssignedAt": "", "pickupAssignedBy": "",
                    "pickupAssignmentSource": "", "pickupRouteId": "",
                }, "$set": {"updatedAt": datetime.utcnow()}},
            )

        update.update({
            "sourceWarehouseId": pickup_warehouse_id,
            "assignedWarehouseId": pickup_warehouse_id,
            "pickupWarehouseId": pickup_warehouse_id,
            "pickupTeam": pickup_partner_id,
            "pickupTeamName": membership.get("name") or membership.get("partnerName") or membership.get("displayName") or "Assigned pickup partner",
            "pickupVehicle": data.vehicle.strip(),
            "pickupAssignedAt": now,
            "pickupAssignedBy": str(current_user.get("_id") or ""),
            "pickupAssignmentSource": assignment_source,
        })

        # Reuse the same collection job and route records as Pickup Routes.
        collection_jobs = await warehouse_collection_repository.get_by_order(str(order["_id"]), "b2b")
        collection_job = next(
            (job for job in collection_jobs if str(job.get("status") or "") not in ("collected", "departed_farm", "arrived_warehouse", "received", "completed", "cancelled")),
            None,
        )
        farmer_id = str(order.get("farmerId") or "")
        farmer_doc = await farmer_repository.find_one({"_id": ObjectId(farmer_id), "deletedAt": None}) if ObjectId.is_valid(farmer_id) else None
        location = (farmer_doc or {}).get("location") or (farmer_doc or {}).get("farmLocation") or (farmer_doc or {}).get("address") or {}
        if isinstance(location, str):
            location = {"formattedAddress": location}
        farmer_name = (farmer_doc or {}).get("farmName") or (farmer_doc or {}).get("ownerName") or (farmer_doc or {}).get("name") or "Farmer"
        order_number = str(order.get("orderNumber") or order.get("orderNo") or f"B2B-{str(order['_id'])[-6:]}")
        pickup_address = (farmer_doc or {}).get("farmAddress") or (farmer_doc or {}).get("address") or order.get("farmAddress") or "Farm address not provided"
        if not collection_job:
            collection_id = await warehouse_collection_repository.create_job({
                "warehouseId": ObjectId(pickup_warehouse_id),
                "orderId": order["_id"],
                "b2bOrderId": str(order["_id"]),
                "orderNumber": order_number,
                "farmerId": ObjectId(farmer_id) if ObjectId.is_valid(farmer_id) else None,
                "farmerName": farmer_name,
                "productName": order.get("productName") or "B2B produce",
                "quantity": quantity,
                "pickupLocation": location if isinstance(location, dict) else {},
                "pickupAddress": pickup_address,
                "collectionType": "b2b",
                "status": "ready_for_pickup",
                "createdFrom": "b2b_order",
            })
            collection_job = await warehouse_collection_repository.get_by_id(str(collection_id)) if collection_id else None
        if not collection_job:
            await release_b2b_pickup_claim()
            raise HTTPException(status_code=500, detail="The shared farm collection job could not be created. The pickup assignment was released; refresh and try again.")

        # If Pickup Routes already planned this order in a multi-farm offer,
        # assigning it here assigns that complete route to this selected team.
        routes_collection = MongoDB.get_collection("warehouse_pickup_routes")
        active_route = await routes_collection.find_one({
            "$and": [
                {"warehouseId": {"$in": [ObjectId(pickup_warehouse_id), pickup_warehouse_id]}},
                {"deletedAt": None},
                {"status": {"$nin": ["cancelled", "closed", "archived", "returned_to_warehouse"]}},
                {"$or": [
                    {"b2bOrderId": str(order["_id"])},
                    {"stops.b2bOrderId": str(order["_id"])},
                    {"stops.orderId": str(order["_id"])},
                    {"stops.orders.b2bOrderId": str(order["_id"])},
                ]},
            ]
        })
        if active_route and active_route.get("deliveryPartnerId") and str(active_route.get("deliveryPartnerId")) != pickup_partner_id:
            await release_b2b_pickup_claim()
            raise HTTPException(status_code=409, detail="This B2B order is already included in a route assigned to another pickup partner.")
        if not active_route:
            route_payload = {
                "warehouseId": ObjectId(pickup_warehouse_id),
                "routeNumber": order_number + "-PICKUP",
                "routeDate": now.strftime("%Y-%m-%d"),
                "routeType": "b2b_farm_pickup",
                "isB2BPickup": True,
                "assignmentSource": assignment_source,
                "status": "offered",
                "deliveryPartnerId": None,
                "totalStops": 1,
                "totalOrders": 1,
                "totalQuantity": quantity,
                "b2bOrderId": str(order["_id"]),
                "orderIds": [str(order["_id"])],
                "stops": [{
                    "sequence": 1,
                    "farmKey": f"b2b:{str(order['_id'])}",
                    "b2bOrderId": str(order["_id"]),
                    "collectionId": str(collection_job["_id"]),
                    "collectionIds": [str(collection_job["_id"])],
                    "orderId": str(order["_id"]),
                    "orderNumber": order_number,
                    "farmerId": farmer_id or None,
                    "farmerName": farmer_name,
                    "productName": order.get("productName") or "B2B produce",
                    "quantity": quantity,
                    "status": "ready_for_pickup",
                    "pickupAddress": pickup_address,
                    "pickupLocation": location if isinstance(location, dict) else {},
                    "orders": [{
                        "b2bOrderId": str(order["_id"]),
                        "collectionId": str(collection_job["_id"]),
                        "orderId": str(order["_id"]),
                        "orderNumber": order_number,
                        "farmerId": farmer_id or None,
                        "farmerName": farmer_name,
                        "productName": order.get("productName") or "B2B produce",
                        "quantity": quantity,
                        "status": "ready_for_pickup",
                        "pickupAddress": pickup_address,
                        "pickupLocation": location if isinstance(location, dict) else {},
                    }],
                }],
                "createdBy": ObjectId(str(current_user["_id"])) if ObjectId.is_valid(str(current_user.get("_id") or "")) else None,
                "createdAt": now,
            }
            route_id = await warehouse_pickup_route_repository.create_route(route_payload)
            active_route = await warehouse_pickup_route_repository.get_by_id(str(route_id)) if route_id else None
        if not active_route:
            await release_b2b_pickup_claim()
            raise HTTPException(status_code=500, detail="The shared pickup route could not be created. The pickup assignment was released; refresh and try again.")
        active_route["assignmentSource"] = assignment_source
        active_route["assignedBy"] = ObjectId(str(current_user["_id"])) if ObjectId.is_valid(str(current_user.get("_id") or "")) else None
        membership_for_route = {
            **membership,
            "deliveryPartnerUserId": str(membership.get("userId") or membership.get("deliveryPartnerUserId") or ""),
        }
        try:
            assigned_route = await assign_route(active_route, membership_for_route)
        except ValueError as exc:
            await release_b2b_pickup_claim()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not assigned_route:
            await release_b2b_pickup_claim()
            raise HTTPException(status_code=500, detail="Pickup assignment could not be synchronized to the shared route. The order claim was released; refresh and retry.")

    elif action == "confirm_pickup":
        if role not in ("pickup_team", "pickup", "admin", "super_admin"):
            raise HTTPException(status_code=403, detail="Only the assigned pickup partner can confirm farm collection")
        if current != ORDER_READY_FOR_PICKUP or not order.get("pickupTeam") or not order.get("pickupVehicle"):
            raise HTTPException(status_code=400, detail="Assign a pickup team and vehicle before confirming collection")
        assigned_pickup_partner = str(order.get("pickupTeam") or "")
        acting_partner_ids = {
            str(current_user.get("_id") or ""),
            str(current_user.get("id") or ""),
            str(current_user.get("userId") or ""),
            str(current_user.get("user_id") or ""),
        }
        acting_partner_ids.discard("")
        if role not in ("admin", "super_admin") and assigned_pickup_partner not in acting_partner_ids:
            raise HTTPException(status_code=403, detail="Only the pickup partner assigned to this B2B order can confirm farm collection")
        update.update({"status": ORDER_PICKED_UP, "pickedUpAt": datetime.utcnow(), "pickupNotes": data.notes})
    elif action == "receive_stock":
        if role not in allowed_warehouse:
            raise HTTPException(status_code=403, detail="Only warehouse staff can receive B2B stock")
        # Never let a stale collection record roll a delivered/completed order
        # back into warehouse_received. Completed orders belong in the archive.
        if current in (ORDER_WAREHOUSE_RECEIVED, ORDER_TRANSFER_IN_TRANSIT, ORDER_DESTINATION_RECEIVED, ORDER_IN_TRANSIT, ORDER_DELIVERED, ORDER_COMPLETED) or order.get("warehouseReceivedAt") or order.get("destinationReceivedAt") or order.get("deliveredAt") or order.get("completedAt"):
            raise HTTPException(status_code=409, detail="Warehouse receipt has already been recorded for this B2B order. Continue with routing, transfer, destination receipt, or delivery; do not receive it again.")
        collection_stage = str(order.get("warehouseCollectionStatus") or order.get("warehouseFulfillmentStage") or "").strip().lower()
        if current != ORDER_PICKED_UP and collection_stage not in ("collected", "departed_farm", "arrived_warehouse", "warehouse_arrived", "collection_departed"):
            raise HTTPException(status_code=400, detail="Stock can be received only after the pickup partner has collected the order and returned to the warehouse")
        if data.receivedQuantityKg is None or data.receivedQuantityKg <= 0:
            raise HTTPException(status_code=400, detail="Enter the received quantity in kg")
        if data.qualityCheck not in ("passed", "failed"):
            raise HTTPException(status_code=400, detail="Record a passed or failed quality inspection")
        if order.get("cooperativeId"):
            cooperative_rows = await _ensure_cooperative_order_contributions(order)
            if not cooperative_rows:
                raise HTTPException(status_code=409, detail="This cooperative order has no farmer contribution allocations. Verify the accepted cooperative offer before warehouse receipt.")
            missing_receipts = [
                row for row in cooperative_rows
                if row.get("actualQuantityKg") is None or row.get("warehouseQualityStatus") not in ("passed", "failed")
            ]
            if missing_receipts:
                raise HTTPException(
                    status_code=409,
                    detail=f"Record actual received quantity and quality for all {len(cooperative_rows)} farmer contribution(s) before confirming the combined cooperative receipt.",
                )
            farmer_received_total = round(sum(float(row.get("actualQuantityKg") or 0) for row in cooperative_rows), 3)
            if abs(farmer_received_total - float(data.receivedQuantityKg)) > 0.01:
                raise HTTPException(
                    status_code=409,
                    detail=f"Combined receipt must equal the farmer-wise received total ({farmer_received_total:g} kg). Do not enter a different combined quantity.",
                )
            all_farmer_quality_passed = all(row.get("warehouseQualityStatus") == "passed" for row in cooperative_rows)
            expected_quality = "passed" if all_farmer_quality_passed else "failed"
            if data.qualityCheck != expected_quality:
                raise HTTPException(
                    status_code=409,
                    detail=f"Combined cooperative quality must be marked {expected_quality} based on the individual farmer inspections.",
                )
        receiving_warehouse_id = await _resolve_b2b_current_warehouse_id(current_user)
        if not receiving_warehouse_id:
            raise HTTPException(status_code=409, detail="Your warehouse account is not linked to a registered warehouse. Link this account to the warehouse that physically receives the stock before confirming receipt.")
        expected_source_id = str(order.get("sourceWarehouseId") or order.get("assignedWarehouseId") or order.get("warehouseId") or "")
        if expected_source_id and receiving_warehouse_id != expected_source_id and role not in ("admin", "super_admin"):
            raise HTTPException(status_code=403, detail="Only the order's assigned source warehouse can confirm farm-pickup stock receipt.")
        if receiving_warehouse_id:
            if not ObjectId.is_valid(receiving_warehouse_id):
                raise HTTPException(status_code=400, detail="The receiving warehouse assignment is invalid; select/configure the actual warehouse before receiving stock")
            receiving_warehouse = await warehouse_repo.find_one({"_id": ObjectId(receiving_warehouse_id), "deletedAt": None})
            if not receiving_warehouse:
                raise HTTPException(status_code=400, detail="The receiving warehouse is not registered")
            receiving_status = str(receiving_warehouse.get("status") or receiving_warehouse.get("operationalStatus") or "active").lower()
            if receiving_status not in ("active", "operational", "enabled", "open"):
                raise HTTPException(status_code=400, detail="The receiving warehouse is not active")
            update["sourceWarehouseId"] = receiving_warehouse_id
            update["sourceWarehouseName"] = receiving_warehouse.get("name") or receiving_warehouse.get("warehouseName") or receiving_warehouse.get("code")
        update.update({"status": ORDER_WAREHOUSE_RECEIVED, "receivedQuantityKg": round(data.receivedQuantityKg, 2), "warehouseQualityCheck": data.qualityCheck, "warehouseReceivedAt": datetime.utcnow(), "warehouseReceivedBy": str(current_user.get("_id")), "warehouseNotes": data.notes})
    elif action == "set_fulfillment_route":
        if role not in allowed_warehouse:
            raise HTTPException(status_code=403, detail="Only warehouse staff can plan B2B fulfillment")
        if current != ORDER_WAREHOUSE_RECEIVED or order.get("warehouseQualityCheck") != "passed":
            raise HTTPException(status_code=400, detail="Warehouse receipt and passed quality inspection are required before routing")
        if data.fulfillmentRoute not in ("nearby_single_farmer", "nearby_multi_farmer", "long_distance"):
            raise HTTPException(status_code=400, detail="Choose a valid fulfillment route")
        source_id_for_route = str(order.get("sourceWarehouseId") or order.get("warehouseId") or order.get("receivedAtWarehouseId") or "")
        if not ObjectId.is_valid(source_id_for_route):
            raise HTTPException(status_code=400, detail="Actual receiving warehouse is missing. Record the warehouse that physically received the stock before confirming a route.")
        source_for_route = await warehouse_repo.find_one({"_id": ObjectId(source_id_for_route), "deletedAt": None})
        if not source_for_route:
            raise HTTPException(status_code=400, detail="Actual source warehouse is not registered.")
        route_warehouses = await warehouse_repo.find_many({"deletedAt": None}, limit=1000)
        source_district_for_route = _district_key(_normalized_district(source_for_route))
        business_district_for_route = _normalized_b2b_business_district(order, route_warehouses)
        if not source_district_for_route or not business_district_for_route:
            raise HTTPException(status_code=409, detail="Could not verify both districts. Check the business delivery address (district must be a district name, not a PIN code) and the source warehouse district before routing.")
        same_district_for_route = source_district_for_route == _district_key(business_district_for_route)
        if same_district_for_route and data.fulfillmentRoute == "long_distance":
            raise HTTPException(status_code=409, detail="The business and source warehouse are in the same district. Select the same-district delivery/consolidation route.")
        if not same_district_for_route and data.fulfillmentRoute in ("nearby_single_farmer", "nearby_multi_farmer"):
            raise HTTPException(status_code=409, detail="The business is in a different district. Use the district warehouse transfer route.")
        if data.fulfillmentRoute == "long_distance":
            if not data.destinationWarehouseId or str(data.destinationWarehouseId) == source_id_for_route:
                raise HTTPException(status_code=400, detail="Select a different eligible destination warehouse for long-distance fulfillment")
            if not ObjectId.is_valid(str(data.destinationWarehouseId)):
                raise HTTPException(status_code=400, detail="Invalid destination warehouse ID")
            destination = await warehouse_repo.find_one({"_id": ObjectId(str(data.destinationWarehouseId)), "deletedAt": None})
            if not destination:
                raise HTTPException(status_code=400, detail="Destination warehouse is not registered")
            destination_status = str(destination.get("status") or destination.get("operationalStatus") or "active").lower()
            if destination_status not in ("active", "operational", "enabled", "open"):
                raise HTTPException(status_code=400, detail="Destination warehouse is not active")
            required_kg = float(order.get("receivedQuantityKg") or order.get("packedQuantityKg") or order.get("quantityKg") or 0)
            try:
                available_kg = float(destination.get("totalCapacity", destination.get("capacity"))) - float(destination.get("usedCapacity", destination.get("occupiedCapacity", 0)) or 0)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="Destination warehouse capacity is missing or invalid")
            if required_kg <= 0 or available_kg < required_kg:
                raise HTTPException(status_code=409, detail="Destination warehouse does not have enough available capacity")
            destination_district = _district_key(_normalized_district(destination))
            business_district = _normalized_b2b_business_district(order, route_warehouses)
            if not business_district:
                delivery_doc = order.get("deliveryLocation") or order.get("deliveryAddress") or order.get("businessAddress") or order.get("shippingAddress")
                if isinstance(delivery_doc, dict):
                    for district_key in ("deliveryDistrict", "district", "districtName", "administrativeDistrict"):
                        if delivery_doc.get(district_key):
                            business_district = re.sub(r"[^a-z0-9]", "", str(delivery_doc[district_key]).lower())
                            break
            if not business_district or not destination_district or destination_district != _district_key(business_district):
                raise HTTPException(status_code=409, detail="Destination warehouse must be the designated warehouse in the business delivery district. Verify the district fields on the business address and warehouse record.")
            update["destinationWarehouseId"] = str(data.destinationWarehouseId)
        else:
            update["destinationWarehouseId"] = str(order.get("sourceWarehouseId") or "")
        # Persist the same schedule inputs used by the recommendation so that
        # later dispatch validation evaluates the plan the operator confirmed.
        if data.estimatedTransferHours is not None:
            if data.estimatedTransferHours <= 0:
                raise HTTPException(status_code=400, detail="Estimated transfer lead time must be greater than zero")
            update["estimatedTransferHours"] = data.estimatedTransferHours
        if data.transferDispatchCutoff:
            try:
                cutoff = datetime.fromisoformat(data.transferDispatchCutoff.replace("Z", "+00:00"))
                if cutoff.tzinfo is not None:
                    cutoff = cutoff.astimezone(timezone.utc).replace(tzinfo=None)
                update["transferDispatchCutoff"] = cutoff
            except ValueError:
                raise HTTPException(status_code=400, detail="Transfer dispatch cutoff must be a valid ISO date/time")
        update.update({
            "fulfillmentRoute": data.fulfillmentRoute,
            "fulfillmentRoutePlannedAt": datetime.utcnow(),
            "fulfillmentRoutePlannedBy": str(current_user.get("_id")),
            "updatedAt": datetime.utcnow(),
        })
    elif action == "dispatch_to_destination":
        if role not in allowed_warehouse:
            raise HTTPException(status_code=403, detail="Only warehouse staff can dispatch a warehouse transfer")
        if current != ORDER_WAREHOUSE_RECEIVED or order.get("warehouseQualityCheck") != "passed":
            raise HTTPException(status_code=400, detail="Source warehouse must receive and pass quality inspection before transfer")
        if order.get("fulfillmentRoute") != "long_distance":
            raise HTTPException(status_code=400, detail="Save the Long Distance route before dispatching a warehouse transfer")
        actual_source_id = str(order.get("sourceWarehouseId") or order.get("receivedAtWarehouseId") or order.get("warehouseId") or "")
        destination_id = str(order.get("destinationWarehouseId") or "")
        if not actual_source_id or not ObjectId.is_valid(actual_source_id):
            raise HTTPException(status_code=400, detail="The actual receiving/source warehouse is missing. Record the warehouse that holds this stock before dispatch.")
        if not destination_id or not ObjectId.is_valid(destination_id):
            raise HTTPException(status_code=400, detail="Select a valid registered destination warehouse before dispatch")
        if destination_id == actual_source_id:
            raise HTTPException(status_code=409, detail="The selected destination is the same warehouse that holds the stock. Select a different eligible destination warehouse.")
        source_record = await warehouse_repo.find_one({"_id": ObjectId(actual_source_id), "deletedAt": None})
        destination_record = await warehouse_repo.find_one({"_id": ObjectId(destination_id), "deletedAt": None})
        if not source_record or not destination_record:
            raise HTTPException(status_code=400, detail="Source or destination warehouse record could not be found. Refresh warehouse records before dispatch.")

        # Enforce schedule feasibility on the server as well as in the UI. A
        # client-side disabled button alone is not a safe deadline control.
        delivery_deadline = _parse_b2b_delivery_deadline(order)
        if not isinstance(delivery_deadline, datetime):
            raise HTTPException(status_code=409, detail="Delivery deadline is missing or invalid. Confirm a feasible business delivery date/time before dispatch.")
        transit_value = (
            order.get("estimatedTransferHours")
            or order.get("transferLeadTimeHours")
            or destination_record.get("estimatedTransferHours")
            or destination_record.get("transferLeadTimeHours")
            or source_record.get("estimatedTransferHours")
            or source_record.get("transferLeadTimeHours")
        )
        try:
            transit_hours = float(transit_value) if transit_value is not None else None
        except (TypeError, ValueError):
            transit_hours = None
        if (transit_hours is None or transit_hours <= 0):
            source_coords = _location_coords_from_doc(source_record)
            destination_coords = _location_coords_from_doc(destination_record)
            if source_coords and destination_coords:
                distance_km = haversine_km(source_coords[1], source_coords[0], destination_coords[1], destination_coords[0])
                transit_hours = round((distance_km / 35.0) + 2.0, 1)
                update["estimatedTransferHours"] = transit_hours
                update["transferEstimateBasis"] = "distance_estimate_35_kmh_plus_2h_handling_buffer"
        if transit_hours is None or transit_hours <= 0:
            raise HTTPException(status_code=409, detail="Transfer lead time cannot be calculated because warehouse coordinates and configured lead time are missing. Add coordinates or configure estimatedTransferHours before dispatch.")
        now_for_transfer = datetime.utcnow()
        estimated_destination_arrival = now_for_transfer + timedelta(hours=transit_hours)
        if estimated_destination_arrival > delivery_deadline:
            # Late arrival is an urgency signal, not a reason to strand stock at
            # the source warehouse. Dispatch is allowed; destination operations
            # must prioritize receipt, processing and final delivery recovery.
            update["deliveryPriority"] = "urgent"
            update["scheduleRisk"] = "destination_arrival_after_business_deadline"
        else:
            update["deliveryPriority"] = order.get("deliveryPriority") or "normal"
            update["scheduleRisk"] = None

        if not data.transferTeam or not ObjectId.is_valid(str(data.transferTeam)):
            raise HTTPException(status_code=400, detail="Select a registered transfer team before dispatch")
        if not data.transferVehicle or not str(data.transferVehicle).strip():
            raise HTTPException(status_code=400, detail="The selected transfer team's registered vehicle is required before dispatch")
        # The roster's deliveryPartnerId is the member's user ID; it is not
        # necessarily the pickup-team membership document ID. Validate membership
        # against the source warehouse's approved roster instead of treating it as
        # a standalone user/document ID.
        warehouse_id = str(current_user.get("warehouseId") or current_user.get("assignedWarehouseId") or "")
        source_warehouse = None
        if not warehouse_id:
            source_warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user.get("_id")))
            warehouse_id = str((source_warehouse or {}).get("_id") or "")
        if not warehouse_id:
            raise HTTPException(status_code=400, detail="Your account is not linked to the source warehouse. Link the warehouse account before assigning a transfer team.")
        membership = await warehouse_pickup_team_repository.get_membership(warehouse_id, str(data.transferTeam))
        if not membership:
            raise HTTPException(status_code=400, detail="The selected team is not an approved member of this source warehouse. Refresh the registered transfer-team list.")
        team_user_id = str(membership.get("userId") or membership.get("deliveryPartnerId") or data.transferTeam)
        team_user = await user_repository.get_by_id(team_user_id)
        if not team_user:
            raise HTTPException(status_code=400, detail="The approved transfer team member has no valid user account. Update the team registration before dispatch.")
        registered_vehicle = " · ".join(str(membership.get(key) or team_user.get(key)) for key in ("vehicleNumber", "vehicleRegistrationNumber", "registrationNumber", "vehicleType") if membership.get(key) or team_user.get(key))
        if registered_vehicle and str(data.transferVehicle).strip() not in registered_vehicle and str(data.transferVehicle).strip() not in [str(membership.get(key) or team_user.get(key) or "") for key in ("vehicleNumber", "vehicleRegistrationNumber", "registrationNumber", "vehicleType")]:
            raise HTTPException(status_code=400, detail="Selected vehicle does not match the registered vehicle for this approved team member.")
        update.update({
            "status": ORDER_TRANSFER_IN_TRANSIT,
            "transferTeam": team_user_id,
            "transferTeamMembershipId": str(membership.get("_id") or membership.get("id") or ""),
            "transferTeamName": str(data.transferTeamName or membership.get("name") or team_user.get("name") or team_user.get("fullName") or team_user.get("email") or "Registered transfer team"),
            "transferVehicle": str(data.transferVehicle).strip(),
            "transferDispatchedAt": datetime.utcnow(),
            "transferDispatchedBy": str(current_user.get("_id")),
            "sourceWarehouseId": actual_source_id,
            "sourceWarehouseName": source_record.get("name") or source_record.get("warehouseName") or source_record.get("city") or "Source warehouse",
            "destinationWarehouseId": destination_id,
            "destinationWarehouseName": destination_record.get("name") or destination_record.get("warehouseName") or destination_record.get("city") or "Destination warehouse",
            "transferNotes": data.notes,
        })
    elif action == "receive_at_destination":
        if role not in allowed_warehouse:
            raise HTTPException(status_code=403, detail="Only destination warehouse staff can receive a transfer")
        if current != ORDER_TRANSFER_IN_TRANSIT:
            raise HTTPException(status_code=400, detail="No warehouse transfer is in transit")
        if str(order.get("transferPartnerStatus") or "") != "arrived_at_destination":
            raise HTTPException(status_code=409, detail="The assigned transfer partner must confirm physical arrival before destination receipt.")
        transfer_source_id = str(order.get("sourceWarehouseId") or order.get("receivedAtWarehouseId") or order.get("warehouseId") or "")
        transfer_destination_id = str(order.get("destinationWarehouseId") or "")
        if not transfer_source_id or not transfer_destination_id or transfer_source_id == transfer_destination_id:
            raise HTTPException(status_code=409, detail="Invalid transfer record: source and destination must be different registered warehouses. Correct the destination warehouse assignment before receiving this transfer.")
        receiving_warehouse_id = await _resolve_b2b_current_warehouse_id(current_user)
        if role not in ("admin", "super_admin") and not receiving_warehouse_id:
            raise HTTPException(status_code=409, detail="Your warehouse account is not linked to a registered warehouse. Configure the destination warehouse assignment before receiving this transfer.")
        if role not in ("admin", "super_admin") and receiving_warehouse_id != transfer_destination_id:
            raise HTTPException(status_code=403, detail="Only the designated destination warehouse can receive this transfer.")
        if data.receivedQuantityKg is None or data.receivedQuantityKg <= 0:
            raise HTTPException(status_code=400, detail="Enter destination received quantity")
        if data.qualityCheck not in ("passed", "failed"):
            raise HTTPException(status_code=400, detail="Destination quality inspection must be explicitly marked passed or failed")
        update.update({"status": ORDER_DESTINATION_RECEIVED, "destinationReceivedQuantityKg": round(data.receivedQuantityKg, 2), "destinationReceivedAt": datetime.utcnow(), "destinationReceivedBy": str(current_user.get("_id")), "destinationQualityCheck": data.qualityCheck, "destinationWarehouseNotes": data.notes})
    elif action == "complete_consolidation":
        if role not in allowed_warehouse:
            raise HTTPException(status_code=403, detail="Only warehouse staff can complete B2B consolidation")
        route = str(order.get("fulfillmentRoute") or "")
        is_same_district = route == "nearby_multi_farmer" and current == ORDER_WAREHOUSE_RECEIVED and order.get("warehouseQualityCheck") == "passed"
        is_inter_district = route == "long_distance" and current == ORDER_DESTINATION_RECEIVED and order.get("destinationQualityCheck") == "passed"
        if not (is_same_district or is_inter_district):
            raise HTTPException(status_code=400, detail="Consolidation is allowed only after all required portions reach the correct district warehouse and pass quality inspection")
        rfq_id = order.get("rfqId")
        business_id = order.get("businessUserId")
        if not rfq_id or not business_id:
            raise HTTPException(status_code=400, detail="The original RFQ and business buyer are required to identify all portions")
        portions = await order_repo.find_many({"rfqId": rfq_id, "businessUserId": business_id, "deletedAt": None}, limit=500)
        distinct_farmers = {
            str(p.get("farmerId") or p.get("farmerUserId") or (p.get("farmerInfo") or {}).get("id") or (p.get("farmer") or {}).get("id") or p.get("_id"))
            for p in portions
        }
        if len(distinct_farmers) < 2:
            raise HTTPException(status_code=400, detail="This B2B order contains fewer than two distinct farmers; consolidation is not required")
        if is_same_district:
            outstanding = [
                p for p in portions
                if p.get("status") != ORDER_WAREHOUSE_RECEIVED
                or p.get("warehouseQualityCheck") != "passed"
                or p.get("fulfillmentRoute") != "nearby_multi_farmer"
            ]
        else:
            destination_id = str(order.get("destinationWarehouseId") or "")
            outstanding = [
                p for p in portions
                if p.get("status") != ORDER_DESTINATION_RECEIVED
                or p.get("destinationQualityCheck") != "passed"
                or p.get("fulfillmentRoute") != "long_distance"
                or str(p.get("destinationWarehouseId") or "") != destination_id
            ]
        if outstanding:
            raise HTTPException(status_code=409, detail=f"Consolidation blocked: {len(outstanding)} farmer portion(s) have not reached the required warehouse or have not passed quality inspection")
        now = datetime.utcnow()
        for portion in portions:
            history = list(portion.get("statusHistory") or [])
            already_recorded = any(
                isinstance(event, dict)
                and event.get("action") == "complete_consolidation"
                for event in history
            )
            update_data = {
                "consolidationCompletedAt": portion.get("consolidationCompletedAt") or now,
                "consolidationCompletedBy": portion.get("consolidationCompletedBy") or str(current_user.get("_id")),
                "consolidationStatus": "completed",
                "updatedAt": now,
            }
            if not already_recorded:
                history.append({
                    "status": str(portion.get("status") or current),
                    "previousStatus": portion.get("status"),
                    "action": "complete_consolidation",
                    "title": "B2B farmer portions consolidated",
                    "actorRole": role,
                    "actorId": str(current_user.get("_id") or ""),
                    "details": "All farmer portions for this RFQ have reached the required warehouse and passed the required quality inspection. Consolidation is complete.",
                    "timestamp": now,
                })
                update_data["statusHistory"] = history
            await order_repo.update({"_id": portion["_id"]}, update_data)
        return {"success": True, "message": "All required B2B farmer portions are received and quality-passed; consolidation completed", "orderId": str(order["_id"]), "portionCount": len(portions)}
    elif action == "dispatch_to_buyer":
        if role not in allowed_warehouse:
            raise HTTPException(status_code=403, detail="Only warehouse staff can dispatch B2B orders")
        valid_current = current == ORDER_WAREHOUSE_RECEIVED and str(order.get("sourceWarehouseId") or "") == str(order.get("destinationWarehouseId") or "") or current == ORDER_DESTINATION_RECEIVED
        quality = order.get("destinationQualityCheck") if current == ORDER_DESTINATION_RECEIVED else order.get("warehouseQualityCheck")
        route = order.get("fulfillmentRoute")
        if current == ORDER_WAREHOUSE_RECEIVED and not (route == "nearby_single_farmer" or (route == "nearby_multi_farmer" and order.get("consolidationCompletedAt"))):
            raise HTTPException(status_code=400, detail="Choose and complete the required fulfillment route before final delivery")
        if current == ORDER_DESTINATION_RECEIVED and route != "long_distance":
            raise HTTPException(status_code=400, detail="Destination receipt is only valid for a long-distance route")
        if route == "nearby_multi_farmer" and not order.get("consolidationCompletedAt"):
            raise HTTPException(status_code=400, detail="Direct delivery is blocked until every required farmer portion is received, inspected, and consolidation is completed")
        if route == "long_distance" and order.get("rfqId") and order.get("businessUserId") and not order.get("consolidationCompletedAt"):
            sibling_portions = await order_repo.find_many({"rfqId": order.get("rfqId"), "businessUserId": order.get("businessUserId"), "deletedAt": None}, limit=500)
            distinct_farmers = {str(p.get("farmerId") or p.get("farmerUserId") or (p.get("farmerInfo") or {}).get("id") or (p.get("farmer") or {}).get("id") or p.get("_id")) for p in sibling_portions}
            if len(distinct_farmers) > 1:
                raise HTTPException(status_code=400, detail="Final delivery is blocked until all farmer portions arrive at the destination district warehouse and consolidation is completed")
        if route == "long_distance" and current == ORDER_WAREHOUSE_RECEIVED:
            if not order.get("destinationWarehouseId") or str(order.get("destinationWarehouseId")) == str(order.get("sourceWarehouseId")):
                raise HTTPException(status_code=400, detail="An eligible destination warehouse must be selected before transfer dispatch")
        if not valid_current or quality != "passed":
            raise HTTPException(status_code=400, detail="The correct warehouse must receive and pass quality inspection before final delivery")
        if not data.deliveryPartner or not str(data.deliveryPartner).strip():
            raise HTTPException(status_code=400, detail="Select a registered delivery team before dispatch")

        # Final-mile dispatch belongs to the warehouse that physically holds
        # the order. For inter-district orders this is the destination warehouse,
        # not the original source warehouse that initiated the transfer.
        delivery_warehouse_id = str(
            order.get("destinationWarehouseId")
            if current == ORDER_DESTINATION_RECEIVED
            else order.get("sourceWarehouseId") or order.get("assignedWarehouseId")
                or order.get("warehouseId") or order.get("receivedAtWarehouseId") or ""
        )
        final_delivery_partner_id = str(data.deliveryPartner).strip()
        final_delivery_partner_name = ""
        if role not in ("admin", "super_admin"):
            acting_warehouse_id = await _resolve_b2b_current_warehouse_id(current_user)
            if not ObjectId.is_valid(delivery_warehouse_id) or acting_warehouse_id != delivery_warehouse_id:
                raise HTTPException(
                    status_code=403,
                    detail="Only the warehouse currently holding this B2B order can assign its final delivery partner.",
                )
            membership = await warehouse_pickup_team_repository.get_membership(
                delivery_warehouse_id, final_delivery_partner_id
            )
            if not membership:
                raise HTTPException(
                    status_code=403,
                    detail="The selected final delivery partner is not an approved member of the order's current warehouse.",
                )
            final_delivery_partner_id = str(
                membership.get("userId") or membership.get("deliveryPartnerId") or final_delivery_partner_id
            )
            partner_user = await user_repository.get_by_id(final_delivery_partner_id)
            if not partner_user:
                raise HTTPException(
                    status_code=400,
                    detail="The approved final delivery partner has no valid user account. Update the warehouse pickup-team registration.",
                )
            final_delivery_partner_name = str(
                membership.get("name") or partner_user.get("name")
                or partner_user.get("fullName") or partner_user.get("email") or "Registered delivery partner"
            )
            try:
                vehicle_capacity = float(
                    membership.get("capacityKg") or membership.get("vehicleCapacityKg")
                    or membership.get("capacity") or membership.get("vehicleCapacity") or 0
                )
            except (TypeError, ValueError):
                vehicle_capacity = 0
            order_quantity = float(
                order.get("packedQuantityKg") or order.get("destinationReceivedQuantityKg")
                or order.get("quantityKg") or order.get("quantity") or 0
            )
            if vehicle_capacity <= 0 or order_quantity <= 0 or order_quantity > vehicle_capacity:
                raise HTTPException(
                    status_code=409,
                    detail="The selected final delivery partner's registered vehicle capacity is insufficient for this B2B portion.",
                )
        delivery_deadline = _parse_b2b_delivery_deadline(order)
        if not isinstance(delivery_deadline, datetime):
            raise HTTPException(status_code=409, detail="Business delivery date and morning time slot are required before final-mile dispatch")
        if datetime.utcnow() >= delivery_deadline:
            raise HTTPException(status_code=409, detail="The scheduled business delivery slot has passed. Agree on a new delivery schedule before dispatch")
        if route == "long_distance" and current == ORDER_DESTINATION_RECEIVED and not order.get("destinationReceivedAt"):
            raise HTTPException(status_code=400, detail="Destination warehouse receipt must be recorded before final delivery")
        update.update({
            "status": ORDER_IN_TRANSIT,
            "finalDeliveryPartner": final_delivery_partner_id,
            "finalDeliveryPartnerName": final_delivery_partner_name or order.get("finalDeliveryPartnerName") or "",
            "finalDeliveryAssignedAt": datetime.utcnow(),
            "finalDeliveryAssignedBy": str(current_user.get("_id")),
            "deliveryNotes": data.notes,
        })
    elif action == "reschedule_delivery":
        if role not in allowed_warehouse and role not in ("admin", "super_admin"):
            raise HTTPException(status_code=403, detail="Only warehouse staff can request a revised B2B delivery schedule")
        if current in (ORDER_DELIVERED, ORDER_COMPLETED, "cancelled"):
            raise HTTPException(status_code=409, detail="A delivered, completed or cancelled order cannot be rescheduled")
        if not data.newDeliveryDeadline or not data.newDeliveryTimeSlot or not data.rescheduleReason or not data.rescheduleReason.strip():
            raise HTTPException(status_code=400, detail="New delivery date, morning time slot and reason are required")
        # Parse the agreed date and slot with the same IST-aware deadline
        # parser used by dispatch validation. Comparing a date-only value at
        # midnight incorrectly rejects a valid later slot selected for today.
        proposed = _parse_b2b_delivery_deadline({
            "requiredDate": data.newDeliveryDeadline,
            "deliveryTimeSlot": data.newDeliveryTimeSlot,
        })
        if not isinstance(proposed, datetime):
            raise HTTPException(status_code=400, detail="Enter a valid new delivery date and morning time slot")
        if proposed <= datetime.utcnow():
            raise HTTPException(status_code=400, detail="The new delivery date/time slot must be in the future")
        old_deadline = _parse_b2b_delivery_deadline(order)
        update.update({
            "requiredDate": data.newDeliveryDeadline,
            "deliveryDeadline": proposed,
            "deliveryTimeSlot": data.newDeliveryTimeSlot.strip(),
            "scheduleRecoveryStatus": "rescheduled",
            "scheduleRecoveryReason": data.rescheduleReason.strip(),
            "previousDeliveryDeadline": old_deadline,
            "rescheduledAt": datetime.utcnow(),
            "rescheduledBy": str(current_user.get("_id") or ""),
        })
        update["statusHistory"] = list(order.get("statusHistory") or []) + [{
            "status": str(current or "updated"),
            "previousStatus": current,
            "action": "reschedule_delivery",
            "actorRole": role,
            "actorId": str(current_user.get("_id") or ""),
            "details": data.rescheduleReason.strip(),
            "timestamp": datetime.utcnow(),
        }]
        await order_repo.update({"_id": order["_id"]}, update)
        business_id = str(order.get("businessUserId") or "")
        if ObjectId.is_valid(business_id):
            await NotificationService.create_in_app_notification(
                business_id, NotificationType.ORDER,
                "B2B delivery schedule revised",
                f"Order {order.get('orderNumber') or order_id} was rescheduled to {data.newDeliveryDeadline} ({data.newDeliveryTimeSlot}). Reason: {data.rescheduleReason.strip()}",
                {"orderId": order_id, "type": "b2b", "action": "reschedule_delivery"},
                NotificationPriority.HIGH,
            )
        return {"success": True, "message": "Delivery schedule updated and business buyer notified", "status": current, "orderId": str(order["_id"])}
    elif action == "confirm_delivery":
        if role not in allowed_delivery:
            raise HTTPException(status_code=403, detail="Only delivery staff can confirm business delivery")
        if current != ORDER_IN_TRANSIT:
            raise HTTPException(status_code=400, detail="Order must be in transit before delivery confirmation")
        if not data.notes or not data.notes.strip():
            raise HTTPException(status_code=400, detail="Delivery proof / handoff notes are required")
        assigned_partner = str(order.get("finalDeliveryPartner") or "")
        current_user_id = str(current_user.get("_id") or current_user.get("id") or "")
        acting_delivery_ids = {
            current_user_id,
            str(current_user.get("userId") or ""),
            str(current_user.get("user_id") or ""),
        }
        acting_delivery_ids.discard("")
        if role not in ("admin", "super_admin") and not assigned_partner:
            raise HTTPException(status_code=409, detail="Assign a final delivery partner before confirming business delivery")
        if role not in ("admin", "super_admin") and assigned_partner not in acting_delivery_ids:
            raise HTTPException(status_code=403, detail="Only the delivery partner assigned to this order can confirm delivery")
        update.update({"status": ORDER_DELIVERED, "deliveredAt": datetime.utcnow(), "deliveredBy": current_user_id, "deliveryProof": data.notes.strip(), "deliveryNotes": data.notes.strip()})
    else:
        raise HTTPException(status_code=400, detail="Unknown B2B logistics action")

    # Append an audit event for every warehouse/pickup/transfer/final-mile
    # action, including actions that do not change the top-level order status.
    history = list(order.get("statusHistory") or [])
    history.append({
        "status": str(update.get("status") or current or "updated"),
        "previousStatus": current,
        "action": action,
        "actorRole": role,
        "actorId": str(current_user.get("_id") or current_user.get("id") or ""),
        "details": str(data.notes or data.qualityNotes or ""),
        "timestamp": datetime.utcnow(),
    })
    update["statusHistory"] = history
    await order_repo.update({"_id": order["_id"]}, update)
    return {"success": True, "message": "B2B fulfillment updated", "status": update.get("status", current), "orderId": str(order["_id"])}



@router.post("/warehouse/fulfillment/{order_id}/send-buyer-whatsapp")
async def send_b2b_buyer_schedule_whatsapp(
    order_id: str,
    payload: Dict[str, Any] = Body(default={}),
    current_user: dict = Depends(get_current_user),
):
    """Send the buyer schedule update through the configured WhatsApp channel."""
    role = str(current_user.get("role") or "").lower()
    if role not in ("warehouse", "warehouse_manager", "warehouse_staff", "admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Only authorized warehouse staff can contact the B2B buyer")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid B2B order ID")
    order = await order_repo.find_one({"_id": ObjectId(order_id), "deletedAt": None})
    if not order:
        raise HTTPException(status_code=404, detail="B2B order not found")

    if role not in ("admin", "super_admin"):
        warehouse_id = await _resolve_b2b_current_warehouse_id(current_user)
        order_warehouses = {
            str(order.get(key) or "")
            for key in ("sourceWarehouseId", "assignedWarehouseId", "warehouseId",
                        "receivingWarehouseId", "destinationWarehouseId", "pickupWarehouseId")
        }
        if not warehouse_id or warehouse_id not in order_warehouses:
            raise HTTPException(status_code=403, detail="This B2B order is not assigned to your warehouse")

    proposed_date = str(payload.get("newDeliveryDeadline") or "").strip()
    proposed_slot = str(payload.get("newDeliveryTimeSlot") or "").strip()
    reason = str(payload.get("rescheduleReason") or "").strip()
    if not proposed_date or not proposed_slot:
        raise HTTPException(status_code=400, detail="Select the proposed delivery date and time slot before preparing WhatsApp")
    proposed_deadline = _parse_b2b_delivery_deadline({
        "requiredDate": proposed_date,
        "deliveryTimeSlot": proposed_slot,
    })
    if not isinstance(proposed_deadline, datetime) or proposed_deadline <= datetime.utcnow():
        raise HTTPException(status_code=400, detail="The proposed delivery date and time slot must be in the future")

    profile = None
    profile_id = order.get("businessProfileId")
    if profile_id:
        try:
            profile_oid = profile_id if isinstance(profile_id, ObjectId) else ObjectId(str(profile_id))
            profile = await profile_repo.find_one({"_id": profile_oid, "deletedAt": None})
        except Exception:
            profile = None
    buyer_id = str(order.get("businessUserId") or "")
    if not profile and buyer_id:
        profile = await profile_repo.find_one({"userId": buyer_id, "deletedAt": None})
    buyer_user = await user_repository.get_by_id(buyer_id) if ObjectId.is_valid(buyer_id) else None
    phone = (
        (profile or {}).get("phone") or (profile or {}).get("phoneNumber")
        or (profile or {}).get("mobile") or (profile or {}).get("contactNumber")
        or (buyer_user or {}).get("phone") or (buyer_user or {}).get("phoneNumber")
        or (buyer_user or {}).get("mobile") or (buyer_user or {}).get("contactNumber")
    )
    if not phone:
        raise HTTPException(status_code=409, detail="The business buyer has no registered phone number.")

    # Require affirmative opt-in stored on the business profile or buyer account.
    whatsapp_opt_in = (profile or {}).get("whatsappOptIn") is True or (buyer_user or {}).get("whatsappOptIn") is True
    if not whatsapp_opt_in:
        raise HTTPException(status_code=409, detail="The business buyer has not opted in to WhatsApp updates.")
    buyer_name = (profile or {}).get("businessName") or (profile or {}).get("companyName") or (buyer_user or {}).get("name") or "Business buyer"
    order_number = str(order.get("orderNumber") or f"B2B-{str(order['_id'])[-6:]}")
    message = (
        f"Hello {buyer_name}, AgriConnect Warehouse Team here. We request your confirmation for "
        f"B2B order {order_number}: revised delivery date {proposed_date}, time slot {proposed_slot}. "
        + (f"Reason: {reason}. " if reason else "")
        + "Please review this schedule and reply to the warehouse if you need a change. Thank you."
    )
    event_id = f"b2b-schedule:{order_id}:{proposed_date}:{proposed_slot}"
    try:
        result = await communication_service.prepare_whatsapp(
            event_id=event_id,
            order_id=order_id,
            order_number=order_number,
            recipient_id=buyer_id,
            recipient_role="business",
            event_type="delivery_schedule_confirmation",
            message=message,
            actor_id=str(current_user.get("_id") or ""),
            recipient_phone=str(phone),
            consent_granted=whatsapp_opt_in,
            metadata={"proposedDate": proposed_date, "proposedSlot": proposed_slot, "reason": reason},
        )
    except CommunicationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    automatic_sent = result.get("sendMode") == "automatic_cloud_api" and result.get("providerAccepted") is True
    return {
        "success": True,
        "message": "WhatsApp message accepted by Meta for automatic delivery." if automatic_sent else "WhatsApp message prepared. Open WhatsApp and press Send.",
        "data": result,
    }


@router.get("/warehouse/fulfillment/{order_id}/communications")
async def get_b2b_order_communications(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    role = str(current_user.get("role") or "").lower()
    if role not in ("warehouse", "warehouse_manager", "warehouse_staff", "admin", "super_admin"):
        raise HTTPException(status_code=403, detail="Only authorized warehouse staff can view this communication history")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid B2B order ID")
    order = await order_repo.find_one({"_id": ObjectId(order_id), "deletedAt": None})
    if not order:
        raise HTTPException(status_code=404, detail="B2B order not found")
    if role not in ("admin", "super_admin"):
        warehouse_id = await _resolve_b2b_current_warehouse_id(current_user)
        order_warehouses = {
            str(order.get(key) or "")
            for key in ("sourceWarehouseId", "assignedWarehouseId", "warehouseId",
                        "receivingWarehouseId", "destinationWarehouseId", "pickupWarehouseId")
        }
        if not warehouse_id or warehouse_id not in order_warehouses:
            raise HTTPException(status_code=403, detail="This B2B order is not assigned to your warehouse")
    from app.repositories.communication_repository import communication_repository
    rows = await communication_repository.get_for_order(order_id, limit=50)
    safe_rows = []
    for row in rows:
        item = dict(row)
        item["id"] = str(item.pop("_id"))
        for key in ("recipientId", "createdBy"):
            if isinstance(item.get(key), ObjectId):
                item[key] = str(item[key])
        safe_rows.append(item)
    return {"success": True, "data": {"communications": safe_rows}}


@router.get("/orders/{order_id}/invoice")
async def get_order_invoice(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Return the final B2B procurement invoice after buyer receipt confirmation."""
    try:
        oid = ObjectId(order_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Order not found")

    order = await order_repo.find_one({"_id": oid, "deletedAt": None})
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    role = current_user.get("role")
    is_business_owner = role == "business" and str(order.get("businessUserId")) == str(current_user["_id"])
    is_supplier = role == "farmer" and str(order.get("farmerId")) == str(current_user["_id"])
    if role not in ("admin", "super_admin") and not (is_business_owner or is_supplier):
        raise HTTPException(status_code=403, detail="Not allowed to view this invoice")

    if str(order.get("status") or "").lower() != ORDER_COMPLETED:
        raise HTTPException(
            status_code=409,
            detail="The final invoice becomes available after the business confirms receipt and completes the order.",
        )

    profile = await profile_repo.find_one({"_id": order.get("businessProfileId")}) if order.get("businessProfileId") else None
    if not profile:
        profile = await profile_repo.find_one({"userId": str(order.get("businessUserId") or "")})
    farmer = await farmer_repository.find_one({"userId": str(order.get("farmerId"))})
    invoice = _build_b2b_invoice_snapshot(order, profile, farmer)
    invoice["buyer"]["contact"] = (
        (current_user or {}).get("phone") or (current_user or {}).get("email") or ""
    ) if is_business_owner else invoice["buyer"].get("contact", "")
    return {"success": True, "data": {"invoice": invoice}}



def _b2b_group_invoice_identity(order: Dict[str, Any]) -> Tuple[str, ...]:
    def normalize_address(value: Any) -> str:
        if isinstance(value, str):
            return " ".join(value.lower().split())
        if not isinstance(value, dict):
            return ""
        parts = [
            value.get("addressLine1") or value.get("address_line1") or value.get("line1") or value.get("street"),
            value.get("addressLine2") or value.get("address_line2") or value.get("line2"),
            value.get("locality") or value.get("town") or value.get("city"),
            value.get("district") or value.get("districtName"),
            value.get("state"),
            value.get("postalCode") or value.get("pincode") or value.get("zipCode"),
        ]
        return " ".join(" ".join(str(part).lower().split()) for part in parts if part)

    buyer_id = str(order.get("businessUserId") or "")
    rfq_id = str(order.get("rfqId") or "")
    destination_id = str(
        order.get("destinationWarehouseId")
        or order.get("consolidationWarehouseId")
        or (
            order.get("currentWarehouseId")
            if str(order.get("currentWarehouseRole") or "").lower() == "destination"
            else ""
        )
        or order.get("warehouseId")
        or ""
    )
    recurring = bool(order.get("contractId") or order.get("scheduledDeliveryDate") or order.get("isRecurring"))
    order_type = "b2b_recurring" if recurring else "b2b_one_off"
    delivery_date = str(
        order.get("scheduledDeliveryDate") or order.get("deliveryDeadline")
        or order.get("requiredDate") or order.get("nextDeliveryAt")
        or order.get("createdAt") or ""
    )[:10]
    address = normalize_address(
        order.get("deliveryAddress") or order.get("shippingAddress")
        or order.get("businessAddress") or {}
    )
    time_slot = str(order.get("deliveryTimeSlot") or order.get("timeSlot") or "").strip().lower()
    return (order_type, buyer_id, rfq_id, destination_id, delivery_date, address, time_slot)


async def _build_grouped_b2b_invoice_snapshot(
    order_ids: List[str],
    current_user: dict,
) -> Dict[str, Any]:
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only the purchasing business can view this consolidated invoice")
    normalized_ids = list(dict.fromkeys(str(value).strip() for value in order_ids if str(value).strip()))
    if len(normalized_ids) < 2 or len(normalized_ids) > 25:
        raise HTTPException(status_code=400, detail="A consolidated invoice must contain 2 to 25 original B2B order portions")
    if any(not ObjectId.is_valid(value) for value in normalized_ids):
        raise HTTPException(status_code=404, detail="One or more B2B orders were not found")

    buyer_oid = ObjectId(str(current_user["_id"]))
    orders: List[Dict[str, Any]] = []
    for order_id in normalized_ids:
        order = await order_repo.find_one({
            "_id": ObjectId(order_id),
            "businessUserId": buyer_oid,
            "deletedAt": None,
        })
        if not order:
            raise HTTPException(status_code=404, detail="One or more B2B orders do not belong to this business account")
        if str(order.get("status") or "").lower() != ORDER_COMPLETED:
            raise HTTPException(status_code=409, detail="The consolidated invoice is available only after every product order is completed")
        orders.append(order)

    identities = {_b2b_group_invoice_identity(order) for order in orders}
    identity = _b2b_group_invoice_identity(orders[0])
    if len(identities) != 1 or not (identity[1] and identity[2] and identity[3]):
        raise HTTPException(status_code=409, detail="These orders do not belong to the same consolidated buyer RFQ and delivery")

    # Resolve the original RFQ and profile using the same ObjectId types used
    # by RFQ/profile creation. Legacy records may still store string IDs, so
    # support both shapes without losing the authoritative RFQ delivery data.
    raw_rfq_id = orders[0].get("rfqId")
    try:
        rfq_oid = raw_rfq_id if isinstance(raw_rfq_id, ObjectId) else ObjectId(str(raw_rfq_id))
    except Exception:
        rfq_oid = None
    rfq = await rfq_repo.find_one({
        "_id": rfq_oid,
        "businessUserId": buyer_oid,
        "deletedAt": None,
    }) if rfq_oid else None
    if not rfq and raw_rfq_id:
        rfq = await rfq_repo.find_one({"_id": raw_rfq_id, "businessUserId": buyer_oid, "deletedAt": None})

    profile_id = orders[0].get("businessProfileId") or (rfq or {}).get("businessProfileId")
    if isinstance(profile_id, str) and ObjectId.is_valid(profile_id):
        profile_id = ObjectId(profile_id)
    buyer_profile = await profile_repo.find_one({"_id": profile_id, "deletedAt": None}) if profile_id else None
    if not buyer_profile:
        buyer_profile = await profile_repo.find_one({
            "userId": {"$in": [buyer_oid, str(buyer_oid)]},
            "deletedAt": None,
        })
    if not buyer_profile:
        buyer_profile = {}

    try:
        buyer_user = await user_repository.get_by_id(str(buyer_oid)) or {}
    except Exception:
        buyer_user = {}

    snapshots: List[Dict[str, Any]] = []
    for order in orders:
        farmer = await farmer_repository.find_one({"userId": str(order.get("farmerId") or "")}) or {}
        farmer_user = await user_repository.get_by_id(str(order.get("farmerId") or ""))
        snapshot = _build_b2b_invoice_snapshot(order, buyer_profile, farmer)
        # Older B2B order rows may contain only part of the RFQ destination
        # snapshot. The original RFQ is authoritative for the delivery details.
        address_value = (
            order.get("deliveryAddress")
            or order.get("shippingAddress")
            or (rfq or {}).get("deliveryAddress")
            or {}
        )
        if isinstance(address_value, dict):
            snapshot["deliveryAddress"] = address_value
        elif str(address_value or "").strip():
            snapshot["deliveryAddress"] = {"address": str(address_value).strip()}
        else:
            snapshot["deliveryAddress"] = {}
        snapshot["deliveryCity"] = order.get("deliveryCity") or (rfq or {}).get("deliveryCity")
        snapshot["deliveryState"] = order.get("deliveryState") or (rfq or {}).get("deliveryState")
        snapshot["deliveryDistrict"] = order.get("deliveryDistrict") or (rfq or {}).get("deliveryDistrict")
        snapshot["deliveryLocation"] = order.get("deliveryLocation") or (rfq or {}).get("deliveryLocation")
        snapshot["deliveryDate"] = (
            order.get("scheduledDeliveryDate")
            or order.get("requiredDate")
            or order.get("deliveryDeadline")
            or (rfq or {}).get("requiredDate")
            or (rfq or {}).get("scheduleStartDate")
        )
        snapshot["deliveryTimeSlot"] = order.get("deliveryTimeSlot") or (rfq or {}).get("deliveryTimeSlot")
        snapshot["farmerContact"] = (farmer_user or {}).get("phone") or farmer.get("contactNumber") or ""
        snapshot["farmerLocation"] = " · ".join(filter(None, [
            farmer.get("village") or farmer.get("addressLine1"),
            farmer.get("city") or farmer.get("district"),
        ]))
        snapshots.append(snapshot)

    first = snapshots[0]
    items: List[Dict[str, Any]] = []
    for snapshot in snapshots:
        for line in snapshot.get("items") or []:
            items.append({
                **line,
                "orderNumber": snapshot.get("orderNumber"),
                "invoiceNumber": snapshot.get("invoiceNumber"),
                "supplierName": snapshot.get("seller", {}).get("name") or snapshot.get("farmName") or "Farm",
                "supplierGstin": snapshot.get("seller", {}).get("gstin") or "",
            })

    sum_field = lambda key: round(sum(float(snapshot.get(key) or 0) for snapshot in snapshots), 2)
    total = sum_field("total")
    paid = sum_field("paidAmount")
    amount_due = round(max(0.0, total - paid), 2)
    quantities = sum(float(snapshot.get("quantityKg") or 0) for snapshot in snapshots)
    subtotal = sum_field("subtotal")
    payment_modes = sorted({str(snapshot.get("paymentMode") or "—").replace("_", " ") for snapshot in snapshots})
    payment_status = "paid" if amount_due <= 0.009 else ("advance" if paid > 0.009 else PAYMENT_PENDING)
    delivery_methods = sorted({str(snapshot.get("deliveryMethod") or "—").replace("_", " ") for snapshot in snapshots})
    supplier_names = list(dict.fromkeys(item["supplierName"] for item in items))
    order_numbers = [snapshot.get("orderNumber") for snapshot in snapshots]
    raw_rfq_number = (
        (rfq or {}).get("rfqNumber")
        or orders[0].get("rfqNumber")
        or orders[0].get("rfqReference")
    )
    raw_rfq_number = str(raw_rfq_number or "").strip()
    if not raw_rfq_number:
        raw_rfq_number = "RFQ-" + str(raw_rfq_id or "")[-6:].upper()
    rfq_suffix = re.sub(r"[^A-Za-z0-9]", "", raw_rfq_number)[-16:].upper()
    issued_values = [snapshot.get("issuedAt") for snapshot in snapshots if snapshot.get("issuedAt")]
    issued_at = max(
        issued_values,
        key=lambda value: value.isoformat() if isinstance(value, datetime) else str(value),
    ) if issued_values else datetime.utcnow()

    buyer_name = (
        buyer_profile.get("businessName")
        or buyer_profile.get("companyName")
        or (rfq or {}).get("businessName")
        or buyer_user.get("businessName")
        or buyer_user.get("name")
        or "Business"
    )
    buyer_city = buyer_profile.get("city") or buyer_profile.get("town") or ""
    buyer_district = buyer_profile.get("district") or ""
    buyer_state = buyer_profile.get("state") or ""
    buyer_address = buyer_profile.get("address") or buyer_profile.get("businessAddress") or ""
    buyer_phone = buyer_profile.get("phone") or buyer_profile.get("contactNumber") or buyer_user.get("phone") or ""
    buyer_email = buyer_user.get("email") or buyer_profile.get("email") or ""
    buyer_contact_person = buyer_profile.get("contactPerson") or buyer_user.get("name") or ""
    buyer_info = {
        "name": buyer_name,
        "type": buyer_profile.get("businessType"),
        "gstin": buyer_profile.get("gstin") or buyer_profile.get("GSTIN"),
        "contactPerson": buyer_contact_person,
        "phone": buyer_phone,
        "email": buyer_email,
        "address": buyer_address,
        "city": buyer_city,
        "district": buyer_district,
        "state": buyer_state,
    }
    first_delivery = first.get("deliveryAddress") or {}
    if not isinstance(first_delivery, dict):
        first_delivery = {"address": str(first_delivery)}
    location = first.get("deliveryLocation") or {}
    delivery_date = first.get("deliveryDate")
    delivery_slot = first.get("deliveryTimeSlot") or ""

    return {
        "isConsolidated": True,
        "invoiceType": "Consolidated B2B procurement statement",
        "invoiceNumber": f"INV-GROUP-{rfq_suffix or 'B2B'}",
        "rfqNumber": raw_rfq_number,
        "orderNumber": f"{raw_rfq_number} · {', '.join(order_numbers)}",
        "orderNumbers": order_numbers,
        "originalInvoices": [snapshot.get("invoiceNumber") for snapshot in snapshots],
        "issuedAt": issued_at,
        "invoiceIssuedAtEstimated": any(bool(snapshot.get("invoiceIssuedAtEstimated")) for snapshot in snapshots),
        "buyer": buyer_info,
        "seller": {"name": "Multiple suppliers", "gstin": ""},
        "supplierNames": supplier_names,
        "farmName": "Multiple suppliers",
        "farmerContact": "",
        "farmerLocation": "",
        "buyerName": buyer_name,
        "buyerContact": " · ".join(filter(None, [
            buyer_contact_person,
            buyer_phone,
            buyer_email,
        ])),
        "buyerLocation": " · ".join(filter(None, [buyer_address, buyer_city, buyer_district, buyer_state])),
        "buyerAddress": buyer_address,
        "buyerPhone": buyer_phone,
        "buyerEmail": buyer_email,
        "buyerContactPerson": buyer_contact_person,
        "items": items,
        "productName": "Multiple products",
        "quantityKg": round(quantities, 2),
        "qualityGrade": "See product lines",
        "subtotal": subtotal,
        "deliveryCharge": sum_field("deliveryCharge"),
        "otherCharges": sum_field("otherCharges"),
        "taxes": sum_field("taxes"),
        "taxRate": 0,
        "total": total,
        "paidAmount": paid,
        "amountDue": amount_due,
        "paymentStatus": payment_status,
        "paymentMode": payment_modes[0] if len(payment_modes) == 1 else "mixed",
        "paymentTerms": first.get("paymentTerms"),
        "advanceAmount": sum_field("advanceAmount"),
        "paymentTransactionId": ", ".join(filter(None, [snapshot.get("paymentTransactionId") for snapshot in snapshots])),
        "deliveryAddress": first_delivery,
        "deliveryAddressText": first_delivery.get("address") or ", ".join(filter(None, [
            first_delivery.get("addressLine1"),
            first_delivery.get("addressLine2"),
            first_delivery.get("locality"),
            first_delivery.get("landmark"),
        ])),
        "deliveryCity": first.get("deliveryCity"),
        "deliveryDistrict": first.get("deliveryDistrict"),
        "deliveryState": first.get("deliveryState"),
        "deliveryLocation": location,
        "deliveryDate": delivery_date,
        "deliveryTimeSlot": delivery_slot,
        "deliveryMethod": delivery_methods[0] if len(delivery_methods) == 1 else "multiple",
        "status": ORDER_COMPLETED,
        "notes": "Consolidated buyer-facing procurement statement for original B2B orders: " + ", ".join(order_numbers)
            + ". Supplier invoices: " + ", ".join(str(value) for value in [snapshot.get("invoiceNumber") for snapshot in snapshots] if value),
        "recurring": bool(first.get("recurring")),
        "contractNumber": first.get("contractNumber"),
        "scheduledDeliveryDate": first.get("scheduledDeliveryDate"),
        "buyerProfile": buyer_profile,
    }


@router.get("/consolidated-orders/invoice")
async def get_grouped_b2b_invoice(
    order_ids: List[str] = Query(...),
    current_user: dict = Depends(get_current_user),
):
    invoice = await _build_grouped_b2b_invoice_snapshot(order_ids, current_user)
    return {"success": True, "data": {"invoice": invoice}}






# ================== TWO-WAY RATINGS ==================

class B2BRatingCreate(BaseModel):
    direction: str  # business_to_farmer | farmer_to_business
    quality: Optional[float] = Field(None, ge=1, le=5)
    quantityAccuracy: Optional[float] = Field(None, ge=1, le=5)
    delivery: Optional[float] = Field(None, ge=1, le=5)
    communication: Optional[float] = Field(None, ge=1, le=5)
    paymentReliability: Optional[float] = Field(None, ge=1, le=5)
    orderAccuracy: Optional[float] = Field(None, ge=1, le=5)
    comment: Optional[str] = None


@router.post("/orders/{order_id}/rate")
async def rate_order(
    order_id: str,
    data: B2BRatingCreate,
    current_user: dict = Depends(get_current_user),
):
    """Rate the counterparty after a delivered/completed B2B order."""
    order = await order_repo.find_one({"_id": ObjectId(order_id), "deletedAt": None})
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.get("status") not in (ORDER_DELIVERED, ORDER_COMPLETED):
        raise HTTPException(status_code=400, detail="Ratings open after the order is delivered/completed")

    role = current_user.get("role")
    if data.direction == "business_to_farmer":
        if role != "business" or str(order.get("businessUserId")) != str(current_user["_id"]):
            raise HTTPException(status_code=403, detail="Only this order's business buyer can rate the farmer")
        target_id = str(order.get("farmerId"))
    elif data.direction == "farmer_to_business":
        if role != "farmer" or str(order.get("farmerId")) != str(current_user["_id"]):
            raise HTTPException(status_code=403, detail="Only this order's farmer can rate the business")
        target_id = str(order.get("businessUserId"))
    else:
        raise HTTPException(status_code=400, detail="direction must be business_to_farmer or farmer_to_business")

    existing = await rating_repo.find_one({"orderId": ObjectId(order_id), "direction": data.direction, "deletedAt": None})
    if existing:
        raise HTTPException(status_code=400, detail="You already rated this order")

    rating = {
        "orderId": ObjectId(order_id),
        "orderNumber": order.get("orderNumber"),
        "rfqId": order.get("rfqId"),
        "direction": data.direction,
        "businessUserId": order.get("businessUserId"),
        "farmerId": order.get("farmerId"),
        "targetUserId": ObjectId(target_id) if ObjectId.is_valid(target_id) else target_id,
        "quality": data.quality,
        "quantityAccuracy": data.quantityAccuracy,
        "delivery": data.delivery,
        "communication": data.communication,
        "paymentReliability": data.paymentReliability,
        "orderAccuracy": data.orderAccuracy,
        "comment": data.comment,
        "createdAt": datetime.utcnow(),
    }
    rating_id = await rating_repo.create(rating)
    if not rating_id:
        raise HTTPException(status_code=400, detail="Failed to save rating")

    await NotificationService.create_in_app_notification(
        target_id, NotificationType.PROMOTION, "New B2B rating ⭐",
        "You received a rating for a completed B2B order.",
        {"orderId": order_id, "type": "b2b"}, NotificationPriority.HIGH,
    )
    return {"success": True, "data": {"id": str(rating_id)}, "message": "Rating submitted"}


@router.get("/ratings/me")
async def my_ratings(current_user: dict = Depends(get_current_user)):
    """Ratings received by the caller, with per-dimension averages."""
    role = current_user.get("role")
    if role == "business":
        match = {"businessUserId": ObjectId(current_user["_id"]), "direction": "farmer_to_business", "deletedAt": None}
    elif role == "farmer":
        match = {"farmerId": ObjectId(current_user["_id"]), "direction": "business_to_farmer", "deletedAt": None}
    else:
        raise HTTPException(status_code=403, detail="Not allowed")

    ratings = await rating_repo.find_many(match, sort=[("createdAt", -1)], limit=100)
    dims = ["quality", "quantityAccuracy", "delivery", "communication", "paymentReliability", "orderAccuracy"]
    values: Dict[str, List[float]] = {d: [] for d in dims}
    for r in ratings:
        r["id"] = str(r["_id"])
        for d in dims:
            v = r.get(d)
            if isinstance(v, (int, float)):
                values[d].append(float(v))
    averages = {d: round(sum(v) / len(v), 2) if v else None for d, v in values.items()}
    return {"success": True, "data": {"ratings": ratings, "count": len(ratings), "averages": averages}}


# ================== ANALYTICS ==================

@router.get("/analytics/me")
async def b2b_analytics(current_user: dict = Depends(get_current_user)):
    """B2B performance for the current farmer (sales) or business (procurement)."""
    role = current_user.get("role")
    if role == "farmer":
        orders = await order_repo.find_many({"farmerId": ObjectId(current_user["_id"]), "deletedAt": None}, limit=500)
        settled = [o for o in orders if o.get("status") in (ORDER_DELIVERED, ORDER_COMPLETED)]
        total_sales = sum(float(o.get("totalAmount") or 0) for o in settled)
        order_count = len(settled)
        active = [o for o in orders if o.get("status") in ACTIVE_ORDER_STATUSES]
        top_products: Dict[str, float] = {}
        top_buyers: Dict[str, Dict[str, Any]] = {}
        for o in settled:
            top_products[o.get("productName") or "Unknown"] = top_products.get(o.get("productName") or "Unknown", 0) + float(o.get("totalAmount") or 0)
            if o.get("businessProfileId"):
                p = await profile_repo.find_one({"_id": o["businessProfileId"]})
                name = (p or {}).get("businessName") or "Business"
            else:
                name = "Business"
            entry = top_buyers.setdefault(name, {"total": 0.0, "orders": 0})
            entry["total"] += float(o.get("totalAmount") or 0)
            entry["orders"] += 1

        open_rfqs = await rfq_repo.count({"status": RFQ_OPEN, "deletedAt": None})
        farmer_doc = await farmer_repository.get_by_user_id(str(current_user["_id"]))
        if farmer_doc:
            visible = 0
            for r in await rfq_repo.find_many({"status": RFQ_OPEN, "deletedAt": None}, limit=200):
                distance = _distance_km(farmer_doc, r)
                if _visibility_match(r, farmer_doc, distance):
                    visible += 1
            open_rfqs = visible
        my_quotes = await offer_repo.count({"farmerId": ObjectId(current_user["_id"]), "status": OFFER_PENDING, "deletedAt": None})
        won = await offer_repo.count({"farmerId": ObjectId(current_user["_id"]), "status": OFFER_ACCEPTED, "deletedAt": None})

        return {"success": True, "data": {
            "totalSales": round(total_sales, 2),
            "orderCount": order_count,
            "avgOrder": round(total_sales / order_count, 2) if order_count else 0,
            "activeOrders": len(active),
            "openRfqs": open_rfqs,
            "myQuotes": my_quotes,
            "wonOffers": won,
            "topProducts": [{"name": k, "value": round(v, 2)} for k, v in sorted(top_products.items(), key=lambda x: -x[1])[:5]],
            "topBuyers": [{"name": k, "total": round(v["total"], 2), "orders": v["orders"]} for k, v in sorted(top_buyers.items(), key=lambda x: -x[1]["total"])[:5]],
        }}

    if role == "business":
        orders = await order_repo.find_many({"businessUserId": ObjectId(current_user["_id"]), "deletedAt": None}, limit=500)
        settled = [o for o in orders if o.get("status") in (ORDER_DELIVERED, ORDER_COMPLETED)]
        spend = sum(float(o.get("totalAmount") or 0) for o in settled)
        open_rfqs = await rfq_repo.count({"businessUserId": ObjectId(current_user["_id"]), "status": RFQ_OPEN, "deletedAt": None})
        my_rfqs = await rfq_repo.count({"businessUserId": ObjectId(current_user["_id"]), "deletedAt": None})
        offers_received = 0
        my_rfq_docs = await rfq_repo.find_many({"businessUserId": ObjectId(current_user["_id"]), "deletedAt": None}, limit=200)
        for r in my_rfq_docs:
            offers_received += await offer_repo.count({"rfqId": r["_id"], "status": {"$ne": OFFER_DECLINED}, "deletedAt": None})
        suppliers: Dict[str, Dict[str, Any]] = {}
        top_products: Dict[str, float] = {}
        for o in settled:
            f = await farmer_repository.find_one({"userId": str(o.get("farmerId"))})
            name = (f or {}).get("farmName") or "Farmer"
            entry = suppliers.setdefault(name, {"total": 0.0, "orders": 0, "rating": (f or {}).get("rating")})
            entry["total"] += float(o.get("totalAmount") or 0)
            entry["orders"] += 1
            top_products[o.get("productName") or "Unknown"] = top_products.get(o.get("productName") or "Unknown", 0) + float(o.get("totalAmount") or 0)

        # monthly procurement trend (bucket by year-month string)
        months: Dict[str, Dict[str, Any]] = {}
        for o in orders:
            if not o.get("startedAt"):
                continue
            key = o["startedAt"].strftime("%b %Y") if isinstance(o["startedAt"], datetime) else None
            if not key:
                continue
            bucket = months.setdefault(key, {"name": key, "spend": 0.0, "orders": 0})
            bucket["orders"] += 1
            if o.get("status") in (ORDER_DELIVERED, ORDER_COMPLETED):
                bucket["spend"] += float(o.get("totalAmount") or 0)

        paid_amount = sum(float(o.get("totalAmount") or 0) for o in orders if (o.get("paymentStatus") or PAYMENT_PENDING) == PAYMENT_PAID)
        pending_amount = sum(float(o.get("totalAmount") or 0) for o in orders if (o.get("paymentStatus") or PAYMENT_PENDING) != PAYMENT_PAID)
        recent_orders = sorted(orders, key=lambda x: x.get("startedAt") or datetime.min, reverse=True)[:6]

        return {"success": True, "data": {
            "totalSpend": round(spend, 2),
            "rfqCount": my_rfqs,
            "openRfqCount": open_rfqs,
            "offerCount": offers_received,
            "avgOrderValue": round(spend / len(settled), 2) if settled else 0,
            "completedOrders": len(settled),
            "activeOrders": sum(1 for o in orders if o.get("status") in ACTIVE_ORDER_STATUSES),
            "topSuppliers": [{"name": k, "total": round(v["total"], 2), "orders": v["orders"], "rating": v["rating"]} for k, v in sorted(suppliers.items(), key=lambda x: -x[1]["total"])[:5]],
            "topProducts": [{"name": k, "value": round(v, 2)} for k, v in sorted(top_products.items(), key=lambda x: -x[1])[:5]],
            "monthlyTrend": [months[k] for k in sorted(months.keys())][-7:],
            "paidAmount": round(paid_amount, 2),
            "pendingAmount": round(pending_amount, 2),
            "recentOrders": recent_orders,
        }}

    raise HTTPException(status_code=403, detail="Only business buyers and farmers have B2B analytics")


# ================== AI SUPPLIER RANKING (comparison) ==================

async def _farmer_on_time_rate(farmer_id: str) -> float:
    """Approximate on-time delivery rate from a farmer's completed B2B orders."""
    orders = await order_repo.find_many({"farmerId": ObjectId(farmer_id), "deletedAt": None}, limit=200)
    closed = [o for o in orders if o.get("status") in (ORDER_DELIVERED, ORDER_COMPLETED)]
    if not closed:
        return 90.0
    late = sum(1 for o in closed if o.get("deliveredAt") and o.get("expectedDeliveryDate")
               and o.get("deliveredAt") > _parse_delivery_date(o.get("expectedDeliveryDate")))
    return round(max(0.0, min(100.0, 100.0 - (late / len(closed)) * 100.0)), 1)


def _parse_delivery_date(value: Any) -> datetime:
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%d/%m/%Y", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(str(value).strip(), fmt)
        except Exception:
            continue
    return datetime.utcnow()


async def _offer_ai_scores(rfq: Dict[str, Any], offers: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Deterministic AI ranking of pending farmer quotes for one RFQ.

    Blends price, quantity coverage, quality grade, farmer rating, distance,
    on-time delivery history, verification and delivery method into a 0-100 score.
    """
    required = _rfq_quantity(rfq)
    ceiling = rfq.get("priceCeilingPerKg") or rfq.get("budgetMaxPerKg")

    pending = [o for o in offers if o.get("status") == OFFER_PENDING]
    if not pending:
        return {"scores": [], "best": None, "recommendedOfferIds": [], "reason": "No pending quotes to compare."}

    prices = [float(o.get("pricePerKg") or 0) for o in pending if o.get("pricePerKg")]
    lowest_price = min(prices) if prices else 0.0

    scores: List[Dict[str, Any]] = []
    for o in pending:
        farmer = await farmer_repository.find_one({"userId": str(o.get("farmerId"))})
        farm_name = (farmer or {}).get("farmName") or "Farm"
        rating = float((farmer or {}).get("rating") or 0)
        verified = bool((farmer or {}).get("isVerified"))
        distance = _distance_km(farmer, rfq)

        price = float(o.get("pricePerKg") or 0)
        price_score = 100.0 if (not lowest_price or price <= 0) else max(0.0, min(100.0, (lowest_price / price) * 100))
        if ceiling and price > float(ceiling):
            price_score *= 0.6  # above the buyer's ceiling is penalised heavily

        avail = float(o.get("availableQuantityKg") or o.get("minOrderKg") or required or 0)
        coverage = 100.0 if not required else max(0.0, min(100.0, (avail / required) * 100))

        qg = (o.get("qualityGrade") or rfq.get("qualityGrade") or "").strip().lower()
        quality_score = 90.0
        if qg:
            quality_score = 100.0 if "premium" in qg or "organic" in qg else (95.0 if qg == "grade a" else 80.0)

        rating_score = (rating / 5.0) * 100.0 if rating else 55.0
        distance_score = 100.0 if distance is None else max(0.0, min(100.0, 100.0 - distance * 1.2))
        on_time = await _farmer_on_time_rate(str(o.get("farmerId")))
        delivery_score = 100.0 if on_time >= 95 else (60.0 if on_time >= 80 else 40.0)
        method_score = 100.0 if (o.get("deliveryMethod") or "farmer_delivery") in ("farmer_delivery", "dedicated_transport") else 90.0
        verified_score = 100.0 if verified else 70.0

        total = (
            price_score * 0.30
            + coverage * 0.20
            + quality_score * 0.12
            + rating_score * 0.12
            + distance_score * 0.10
            + delivery_score * 0.08
            + verified_score * 0.05
            + method_score * 0.03
        )
        scores.append({
            "offerId": str(o["_id"]),
            "farmerId": str(o.get("farmerId")),
            "farmName": farm_name,
            "rating": round(rating, 1),
            "pricePerKg": round(price, 2),
            "availableQuantityKg": round(avail, 2),
            "qualityGrade": o.get("qualityGrade") or rfq.get("qualityGrade"),
            "distanceKm": distance,
            "onTimeRate": on_time,
            "isVerified": verified,
            "deliveryMethod": o.get("deliveryMethod") or "farmer_delivery",
            "expectedDeliveryDate": o.get("expectedDeliveryDate"),
            "deliveryCharge": float(o.get("deliveryCharge") or 0),
            "totalPrice": round(float(price) * min(avail, required or avail) + float(o.get("deliveryCharge") or 0), 2) if required else None,
            "aboveBudget": bool(o.get("aboveBudget")),
            "aiScore": round(total, 1),
            "dimensions": {
                "price": round(price_score, 1),
                "coverage": round(coverage, 1),
                "quality": round(quality_score, 1),
                "rating": round(rating_score, 1),
                "distance": round(distance_score, 1),
                "delivery": round(delivery_score, 1),
                "verified": round(verified_score, 1),
            },
        })

    scores.sort(key=lambda s: s["aiScore"], reverse=True)
    best = scores[0] if scores else None

    reason = None
    if best:
        cheapest = min(scores, key=lambda s: s["pricePerKg"])
        if cheapest["offerId"] == best["offerId"]:
            reason = f"{best['farmName']} offers the lowest price AND the strongest all-round score."
        else:
            diff = round(float(cheapest["pricePerKg"]) - float(best["pricePerKg"]), 2)
            reason = (
                f"{cheapest['farmName']} is ₹{diff}/kg cheaper, but {best['farmName']} "
                f"wins on {', '.join(k for k, v in best['dimensions'].items() if v >= 95) or 'overall balance'} "
                f"({best['aiScore']} vs {cheapest['aiScore']} AI score)."
            )

    return {
        "scores": scores,
        "best": best,
        "recommendedOfferIds": [best["offerId"]] if best else [],
        "reason": reason,
        "requiredQuantityKg": required,
    }


@router.post("/rfqs/{rfq_id}/ai-rank")
async def ai_rank_rfq_offers(
    rfq_id: str,
    current_user: dict = Depends(get_current_user),
):
    """AI supplier comparison & ranking for one RFQ (business buyer)."""
    rfq = await rfq_repo.find_one({"_id": ObjectId(rfq_id), "deletedAt": None})
    if not rfq:
        raise HTTPException(status_code=404, detail="RFQ not found")
    if current_user.get("role") not in ("admin", "super_admin") and str(rfq.get("businessUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="Only this RFQ's buyer can rank quotes")

    offers = await offer_repo.find_many({"rfqId": rfq["_id"], "deletedAt": None}, sort=[("createdAt", 1)])
    ranking = await _offer_ai_scores(rfq, offers)
    return {"success": True, "data": ranking}


# ================== AI SPLIT PROCUREMENT ==================

@router.post("/rfqs/{rfq_id}/ai-split")
async def ai_split_procurement(
    rfq_id: str,
    current_user: dict = Depends(get_current_user),
):
    """AI-suggested split of an RFQ quantity across multiple farmers when no
    single farmer can cover the full requirement."""
    rfq = await rfq_repo.find_one({"_id": ObjectId(rfq_id), "deletedAt": None})
    if not rfq:
        raise HTTPException(status_code=404, detail="RFQ not found")
    if current_user.get("role") not in ("admin", "super_admin") and str(rfq.get("businessUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="Only this RFQ's buyer can get split suggestions")

    offers = await offer_repo.find_many({"rfqId": rfq["_id"], "status": OFFER_PENDING, "deletedAt": None})
    ranking = await _offer_ai_scores(rfq, offers)
    scores = ranking["scores"]
    required = _rfq_quantity(rfq)
    remaining = float(rfq.get("acceptedQuantityKg") or 0)

    if not required or not scores:
        return {"success": True, "data": {"possible": False, "reason": "No quotes to split yet.", "rows": [], "totalQuantityKg": 0, "estimatedTotal": 0}}

    target = required - remaining
    if target <= 0:
        return {"success": True, "data": {"possible": True, "reason": "RFQ quantity already fully covered.", "rows": [], "totalQuantityKg": target, "estimatedTotal": 0}}

    rows: List[Dict[str, Any]] = []
    covered = 0.0
    total_cost = 0.0
    for s in scores:
        if covered >= target - 1e-9:
            break
        take = min(float(s["availableQuantityKg"]), target - covered)
        if take <= 0:
            continue
        covered += take
        total_cost += take * float(s["pricePerKg"])
        rows.append({
            "offerId": s["offerId"],
            "farmerId": s["farmerId"],
            "farmName": s["farmName"],
            "quantityKg": round(take, 2),
            "pricePerKg": s["pricePerKg"],
            "amount": round(take * float(s["pricePerKg"]), 2),
            "deliveryCharge": s["deliveryCharge"],
        })

    possible = covered >= target - 1e-9
    return {"success": True, "data": {
        "possible": possible,
        "reason": "AI split suggestion by best-ranked suppliers." if possible else f"Quoted availability covers only {round(covered, 2)} of {round(target, 2)} kg.",
        "rows": rows,
        "totalQuantityKg": round(covered, 2),
        "targetQuantityKg": round(target, 2),
        "estimatedTotal": round(total_cost, 2),
    }}


# ================== SUPPLIERS ==================

@router.get("/suppliers")
async def list_b2b_suppliers(current_user: dict = Depends(get_current_user)):
    """Procurement suppliers for the current business buyer, with performance."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only business buyers have suppliers")

    orders = await order_repo.find_many({"businessUserId": ObjectId(current_user["_id"]), "deletedAt": None}, limit=500)
    suppliers: Dict[str, Dict[str, Any]] = {}
    for o in orders:
        fid = str(o.get("farmerId"))
        entry = suppliers.setdefault(fid, {"farmerId": fid, "orders": 0, "totalSpend": 0.0, "onTime": 0, "products": set(), "lastOrder": None})
        entry["orders"] += 1
        entry["products"].add(o.get("productName") or "Unknown")
        if o.get("status") in (ORDER_DELIVERED, ORDER_COMPLETED):
            entry["totalSpend"] += float(o.get("totalAmount") or 0)
        if o.get("status") in (ORDER_DELIVERED, ORDER_COMPLETED):
            entry["onTime"] += 1
        if o.get("startedAt") and (entry["lastOrder"] is None or o.get("startedAt") > entry["lastOrder"]):
            entry["lastOrder"] = o.get("startedAt")

    results: List[Dict[str, Any]] = []
    for fid, entry in suppliers.items():
        farmer = await farmer_repository.find_one({"userId": fid})
        entry["farmName"] = (farmer or {}).get("farmName") or "Farm"
        entry["rating"] = (farmer or {}).get("rating")
        entry["ratingCount"] = (farmer or {}).get("ratingCount") or 0
        entry["isVerified"] = bool((farmer or {}).get("isVerified"))
        entry["city"] = (farmer or {}).get("city")
        entry["state"] = (farmer or {}).get("state")
        entry["products"] = sorted(entry["products"])
        entry["totalSpend"] = round(entry["totalSpend"], 2)
        entry["onTimeRate"] = round(entry["onTime"] / entry["orders"] * 100, 1) if entry["orders"] else 100.0
        entry.pop("onTime", None)
        entry["lastOrderDate"] = entry["lastOrder"].isoformat() if entry.get("lastOrder") else None
        entry.pop("lastOrder", None)
        results.append(entry)

    results.sort(key=lambda s: (-s["totalSpend"], -s["orders"]))
    return {"success": True, "data": {"suppliers": results, "count": len(results)}}


# ================== PAYMENTS & INVOICES ==================

@router.get("/payments")
async def list_b2b_payments(current_user: dict = Depends(get_current_user)):
    """Payment summary + history for the current business buyer."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only business buyers have B2B payments")

    orders = await order_repo.find_many({"businessUserId": ObjectId(current_user["_id"]), "deletedAt": None}, sort=[("startedAt", -1)], limit=500)
    now = datetime.utcnow()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    total_month = 0.0
    paid = 0.0
    pending = 0.0
    payments: List[Dict[str, Any]] = []
    for o in orders:
        total = float(o.get("totalAmount") or 0)
        ps = o.get("paymentStatus") or PAYMENT_PENDING
        if o.get("startedAt") and o["startedAt"] >= month_start:
            total_month += total
        paid_for_order = _b2b_paid_amount(o)
        due_for_order = _b2b_amount_due(o)
        paid += paid_for_order
        pending += due_for_order
        farmer = await farmer_repository.find_one({"userId": str(o.get("farmerId"))})
        payments.append({
            "orderId": str(o["_id"]),
            "orderNumber": o.get("orderNumber"),
            "productName": o.get("productName"),
            "quantityKg": o.get("quantityKg"),
            "totalAmount": round(total, 2),
            "paymentStatus": ps,
            "paymentMode": o.get("paymentMode"),
            "advanceAmount": round(float(o.get("advanceAmount") or 0), 2),
            "paidAmount": round(paid_for_order, 2),
            "amountDue": round(due_for_order, 2),
            "farmName": (farmer or {}).get("farmName") or "Farm",
            "startedAt": o.get("startedAt").isoformat() if o.get("startedAt") else None,
        })

    return {"success": True, "data": {
        "totalMonth": round(total_month, 2),
        "paid": round(paid, 2),
        "pending": round(pending, 2),
        "payments": payments,
    }}


@router.get("/invoices")
async def list_b2b_invoices(current_user: dict = Depends(get_current_user)):
    """List final invoices for completed one-off and recurring B2B orders."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only business buyers have B2B invoices")

    orders = await order_repo.find_many(
        {
            "businessUserId": ObjectId(current_user["_id"]),
            "deletedAt": None,
            "status": ORDER_COMPLETED,
        },
        sort=[("invoiceIssuedAt", -1), ("completedAt", -1)],
        limit=500,
    )
    invoices: List[Dict[str, Any]] = []
    for order in orders:
        profile = await profile_repo.find_one({"_id": order.get("businessProfileId")}) if order.get("businessProfileId") else None
        if not profile:
            profile = await profile_repo.find_one({"userId": str(order.get("businessUserId") or current_user["_id"])})
        farmer = await farmer_repository.find_one({"userId": str(order.get("farmerId"))})
        invoice = _build_b2b_invoice_snapshot(order, profile, farmer)
        invoice["farmName"] = (farmer or {}).get("farmName") or "Farm"
        invoice["buyerContact"] = (
            (profile or {}).get("phone")
            or (profile or {}).get("contactNumber")
            or current_user.get("phone")
            or current_user.get("email")
            or ""
        )
        invoices.append(invoice)

    return {"success": True, "data": {"invoices": invoices, "count": len(invoices)}}




def _build_invoice_pdf(inv: Dict[str, Any]) -> BytesIO:
    """Render a B2B procurement invoice as a PDF with all order details."""
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=16 * mm)
    styles = getSampleStyleSheet()

    brand = ParagraphStyle("brand", parent=styles["Normal"], fontSize=20, textColor=colors.HexColor("#059669"), spaceAfter=2)
    title = ParagraphStyle("title", parent=styles["Normal"], fontSize=13, textColor=colors.HexColor("#334155"), spaceAfter=2, tracking=2)
    label = ParagraphStyle("label", parent=styles["Normal"], fontSize=7.5, textColor=colors.HexColor("#94a3b8"), spaceAfter=1)
    body = ParagraphStyle("body", parent=styles["Normal"], fontSize=10, leading=14)
    body_sm = ParagraphStyle("body_sm", parent=body, fontSize=9, leading=13)
    right = ParagraphStyle("right", parent=body, alignment=TA_RIGHT)
    right_sm = ParagraphStyle("right_sm", parent=body_sm, alignment=TA_RIGHT)
    small = ParagraphStyle("small", parent=styles["Normal"], fontSize=8, textColor=colors.HexColor("#94a3b8"), leading=11)

    esc = lambda v: str(v or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    num = lambda v: f"₹{float(v or 0):,.2f}"
    dstr = lambda v: v.strftime("%d %b %Y") if isinstance(v, datetime) else (str(v or "—"))

    qty = float(inv.get("quantityKg") or 0)
    subtotal = float(inv.get("subtotal") or 0)
    delivery = float(inv.get("deliveryCharge") or 0)
    total = float(inv.get("total") or 0)
    rate = round(subtotal / qty, 2) if qty else 0
    paid_amount = round(float(inv.get("paidAmount") or 0), 2)
    amount_due = round(float(inv.get("amountDue") if inv.get("amountDue") is not None else max(0.0, total - paid_amount)), 2)
    payment_label = "PAID IN FULL" if amount_due <= 0 else ("PARTIALLY PAID" if paid_amount > 0 else "PAYMENT DUE")
    is_consolidated = bool(inv.get("isConsolidated"))
    rate_display = "Multiple supplier rates" if is_consolidated else f"{num(rate)}/kg"
    addr = inv.get("deliveryAddress") or {}
    if not isinstance(addr, dict):
        addr = {"address": addr}
    addr_text = str(inv.get("deliveryAddressText") or "").strip() or ", ".join([
        str(addr.get(k)) for k in (
            "formattedAddress", "address", "street", "addressLine1",
            "addressLine2", "locality", "landmark", "village",
        )
        if str(addr.get(k) or "").strip()
    ]) or "—"
    city = str(addr.get("city") or inv.get("deliveryCity") or "—")
    district = str(addr.get("district") or inv.get("deliveryDistrict") or "").strip()
    state = str(addr.get("state") or inv.get("deliveryState") or "").strip()
    pincode = str(addr.get("pincode") or addr.get("postalCode") or "").strip()
    state_pin = " ".join(part for part in (state, pincode) if part).strip() or "—"
    delivery_date = inv.get("deliveryDate") or inv.get("scheduledDeliveryDate") or inv.get("requiredDate")
    delivery_slot = str(inv.get("deliveryTimeSlot") or addr.get("timeSlot") or "").strip()
    delivery_location = inv.get("deliveryLocation") or {}
    if isinstance(delivery_location, dict):
        delivery_location_text = str(
            delivery_location.get("address")
            or delivery_location.get("formattedAddress")
            or delivery_location.get("name")
            or ""
        ).strip()
    else:
        delivery_location_text = str(delivery_location or "").strip()

    flow: List[Any] = []

    # --- Header band ---
    head = Table([
        [
            Paragraph("AgriConnect", brand),
            Paragraph(
                f"{esc(inv.get('invoiceNumber') or '')}<br/>"
                f"<font size=9>{esc(inv.get('orderNumber') or '')}</font>",
                ParagraphStyle("hdr_r", parent=title, alignment=TA_RIGHT)),
        ],
    ], colWidths=[90 * mm, 84 * mm])
    head.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, 0), 1, colors.HexColor("#059669")),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    flow.append(head)
    flow.append(Spacer(1, 2 * mm))
    flow.append(Paragraph(
        f"<font size=8>ISSUED: {esc(dstr(inv.get('issuedAt')))} &nbsp;&nbsp;|&nbsp;&nbsp; "
        f"ORDER STATUS: {esc((inv.get('status') or '—').replace('_', ' ').upper())}</font> &nbsp;&nbsp;",
        ParagraphStyle("subhead", parent=small, fontSize=8)))
    flow.append(Paragraph(
        payment_label,
        ParagraphStyle("badge", parent=body, fontSize=9,
            textColor=colors.HexColor("#166534") if paid_amount > 0 and amount_due <= 0.009 else colors.HexColor("#92400e"),
            backColor=colors.HexColor("#dcfce7") if paid_amount > 0 and amount_due <= 0.009 else colors.HexColor("#fef3c7"))))
    flow.append(Spacer(1, 4 * mm))

    # --- Parties: Supplier | Buyer ---
    supplier_lines = inv.get("supplierNames") or [inv.get("farmName") or "Farm"]
    supplier_text = "<br/>".join(esc(name) for name in supplier_lines)
    if is_consolidated:
        supplier_text += "<br/><font size=8>Original orders: " + esc(", ".join(inv.get("orderNumbers") or [])) + "</font>"
    parties = Table([
        [Paragraph("SUPPLIERS" if is_consolidated else "SUPPLIER", label), Paragraph("BILL TO", label)],
        [Paragraph(f"<b>{supplier_text}</b>", body),
         Paragraph(f"<b>{esc(inv.get('buyerName') or 'Business')}</b><br/>{esc(inv.get('buyer', {}).get('gstin') or '')}", body)],
        [Paragraph(esc(inv.get("farmerContact") or "") if not is_consolidated else "Multiple supplier contacts", body_sm),
         Paragraph(esc(inv.get("buyerContact") or ""), body_sm)],
        [Paragraph(esc(inv.get("farmerLocation") or "") if not is_consolidated else "", body_sm),
         Paragraph(esc(inv.get("buyerLocation") or ""), body_sm)],
    ], colWidths=[87 * mm, 87 * mm])
    parties.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOX", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
        ("BACKGROUND", (0, 0), (0, 0), colors.HexColor("#f0fdf4")),
        ("BACKGROUND", (1, 0), (1, 0), colors.HexColor("#f0fdf4")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
    ]))
    flow.append(parties)
    flow.append(Spacer(1, 5 * mm))

    # --- Order details ---
    flow.append(Paragraph("ORDER DETAILS", ParagraphStyle("sect", parent=label, textColor=colors.HexColor("#059669"), fontSize=9, spaceAfter=2)))
    detail_rows = [
        [Paragraph("Order type", label), Paragraph("<b>Consolidated B2B order</b>" if is_consolidated else "<b>B2B procurement</b>", body),
         Paragraph("Product portions", label), Paragraph(f"<b>{len(inv.get('items') or []) if is_consolidated else 1}</b>", body)],
        [Paragraph("Total quantity", label), Paragraph(f"<b>{qty:g} kg</b>", body),
         Paragraph("Rate", label), Paragraph(f"<b>{esc(rate_display)}</b>", body)],
        [Paragraph("Delivery Method", label), Paragraph(f"<b>{esc((inv.get('deliveryMethod') or '—').replace('_', ' ').upper())}</b>", body),
         Paragraph("Payment Method", label), Paragraph(f"<b>{esc(inv.get('paymentMode') or '—').replace('_', ' ').upper()}</b>", body)],
        [Paragraph("Payment Terms", label), Paragraph(f"<b>{esc(inv.get('paymentTerms') or '—').replace('_', ' ').upper()}</b>", body),
         Paragraph("Invoice Type", label), Paragraph("<b>CONSOLIDATED PROCUREMENT STATEMENT</b>" if is_consolidated else "<b>B2B PROCUREMENT</b>", body)],
        [Paragraph("Delivery City", label), Paragraph(f"<b>{esc(city)}</b>", body),
         Paragraph("Delivery District", label), Paragraph(f"<b>{esc(district or '—')}</b>", body)],
        [Paragraph("Delivery State", label), Paragraph(f"<b>{esc(state_pin)}</b>", body),
         Paragraph("Delivery Date", label), Paragraph(f"<b>{esc(dstr(delivery_date))}</b>", body)],
        [Paragraph("Delivery Time Slot", label), Paragraph(f"<b>{esc(delivery_slot or '—')}</b>", body),
         Paragraph("Destination", label), Paragraph(f"<b>{esc(delivery_location_text or city)}</b>", body)],
    ]
    details = Table(detail_rows, colWidths=[32 * mm, 55 * mm, 32 * mm, 55 * mm])
    details.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, -2), 0.3, colors.HexColor("#e2e8f0")),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    flow.append(details)
    flow.append(Spacer(1, 2 * mm))
    flow.append(Paragraph("DELIVERY ADDRESS", label))
    delivery_parts = [addr_text, city, district, state_pin]
    delivery_display = ", ".join(part for part in delivery_parts if part and part != "—")
    flow.append(Paragraph(f"<b>{esc(delivery_display or 'Delivery address not provided')}</b>", body_sm))
    flow.append(Spacer(1, 5 * mm))

    # --- Original product/order line items ---
    invoice_lines = inv.get("items") or [{
        "product": inv.get("productName") or "—",
        "quality": inv.get("qualityGrade") or "—",
        "quantityKg": qty,
        "ratePerKg": rate,
        "amount": subtotal,
        "supplierName": inv.get("farmName") or "Farm",
        "orderNumber": inv.get("orderNumber") or "",
    }]
    item_rows = [[
        Paragraph("<b>Product / original order</b>", label),
        Paragraph("<b>Supplier</b>", label),
        Paragraph("<b>Quality</b>", label),
        Paragraph("<b>Qty</b>", label),
        Paragraph("<b>Rate/kg</b>", label),
        Paragraph("<b>Amount</b>", label),
    ]]
    for item in invoice_lines:
        product_label = esc(item.get("product") or "—")
        order_ref = esc(item.get("orderNumber") or "")
        if order_ref:
            product_label += f"<br/><font size=7 color='#64748b'>{order_ref}</font>"
        item_rows.append([
            Paragraph(product_label, body_sm),
            Paragraph(esc(item.get("supplierName") or inv.get("farmName") or "Farm"), body_sm),
            Paragraph(esc(item.get("quality") or "—"), body_sm),
            Paragraph(f"{float(item.get('quantityKg') or 0):g} kg", body_sm),
            Paragraph(num(item.get("ratePerKg")), body_sm),
            Paragraph(num(item.get("amount")), right_sm),
        ])
    items = Table(item_rows, colWidths=[40 * mm, 36 * mm, 24 * mm, 20 * mm, 24 * mm, 28 * mm], repeatRows=1)
    items.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
        ("ALIGN", (2, 0), (2, -1), "RIGHT"),
        ("ALIGN", (3, 0), (4, -1), "RIGHT"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    flow.append(items)
    flow.append(Spacer(1, 4 * mm))

    # --- Totals (right aligned, fixed width) ---
    totals = Table([
        [Paragraph("Subtotal", right), Paragraph(num(subtotal), right)],
        [Paragraph("Delivery charge", right), Paragraph(num(delivery), right)],
        [Paragraph("Other charges", right), Paragraph(num(inv.get("otherCharges")), right)],
        [Paragraph(
            "Combined taxes (saved supplier amounts)" if is_consolidated else f"Tax ({float(inv.get('taxRate') or 0):g}%)",
            right,
        ), Paragraph(num(inv.get("taxes")), right)],
        [Paragraph("<b>Invoice total</b>", ParagraphStyle("gt", parent=right, fontSize=12, textColor=colors.HexColor("#059669"))),
         Paragraph(f"<b>{num(total)}</b>", ParagraphStyle("gtn", parent=right, fontSize=12, textColor=colors.HexColor("#059669")))],
        [Paragraph("Amount paid", right), Paragraph(num(paid_amount), right)],
        [Paragraph("<b>Balance due</b>", ParagraphStyle("bd", parent=right, fontSize=11, textColor=colors.HexColor("#92400e"))),
         Paragraph(f"<b>{num(amount_due)}</b>", ParagraphStyle("bdn", parent=right, fontSize=11, textColor=colors.HexColor("#92400e")))],
    ], colWidths=[126 * mm, 48 * mm], hAlign="RIGHT")
    totals.setStyle(TableStyle([
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("LINEABOVE", (0, 4), (-1, 4), 1, colors.HexColor("#059669")),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    flow.append(totals)
    flow.append(Spacer(1, 6 * mm))

    # --- Notes ---
    notes = inv.get("notes")
    if notes:
        flow.append(Paragraph("NOTES", label))
        flow.append(Paragraph(esc(notes), body_sm))
        flow.append(Spacer(1, 5 * mm))

    flow.append(Paragraph(
        (
            "This is a system-generated consolidated B2B procurement statement combining the buyer's completed product order portions. "
            "The individual supplier invoice references and supplier-level line items are retained above. "
            "It is not a substitute for the statutory GST tax invoices that each registered supplier must issue where applicable. "
            "Each supplier remains responsible for its own statutory tax invoice."
        ) if is_consolidated else (
            "This is a system-generated B2B procurement invoice for the order record. "
            "It is not a substitute for a statutory GST tax invoice where one is required. "
            "The registered supplier must issue the applicable tax invoice with all required statutory particulars."
        ),
        small))
    doc.build(flow)
    buf.seek(0)
    return buf


@router.get("/invoices/group-pdf")
async def download_grouped_b2b_invoice_pdf(
    order_ids: List[str] = Query(...),
    current_user: dict = Depends(get_current_user),
):
    invoice = await _build_grouped_b2b_invoice_snapshot(order_ids, current_user)
    pdf = _build_invoice_pdf(invoice)
    filename = f"{invoice['invoiceNumber']}.pdf"
    return StreamingResponse(
        pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/invoices/{order_id}/pdf")
async def download_b2b_invoice_pdf(order_id: str, current_user: dict = Depends(get_current_user)):
    """Download the final procurement invoice after the buyer completes receipt."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only business buyers have B2B invoices")

    try:
        oid = ObjectId(order_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Order not found")

    order = await order_repo.find_one({
        "_id": oid,
        "businessUserId": ObjectId(current_user["_id"]),
        "deletedAt": None,
    })
    if not order:
        raise HTTPException(status_code=404, detail="Invoice not found")
    if str(order.get("status") or "").lower() != ORDER_COMPLETED:
        raise HTTPException(
            status_code=409,
            detail="The final invoice is available after the business confirms receipt and completes the order.",
        )

    farmer = await farmer_repository.find_one({"userId": str(order.get("farmerId"))})
    farmer_user = await user_repository.get_by_id(str(order.get("farmerId")))
    business = await profile_repo.find_one({"userId": str(current_user["_id"])})
    invoice = _build_b2b_invoice_snapshot(order, business, farmer)
    invoice["buyerContact"] = (current_user or {}).get("phone") or (current_user or {}).get("email") or ""
    invoice["farmerContact"] = (farmer_user or {}).get("phone") or (farmer or {}).get("contactNumber") or ""
    invoice["farmerLocation"] = " · ".join(filter(None, [
        (farmer or {}).get("village") or (farmer or {}).get("addressLine1"),
        (farmer or {}).get("city") or (farmer or {}).get("district"),
    ]))
    invoice["buyerLocation"] = " · ".join(filter(None, [
        (business or {}).get("city"),
        (business or {}).get("state"),
    ]))

    pdf = _build_invoice_pdf(invoice)
    filename = f"{invoice['invoiceNumber']}.pdf"
    return StreamingResponse(
        pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ================== AI #1 - PRICE INTELLIGENCE ==================

class PriceRecommendationRequest(BaseModel):
    productName: str
    city: Optional[str] = None
    qualityGrade: Optional[str] = None


QUALITY_FACTORS = {
    "premium": 1.15,
    "organic": 1.10,
    "grade a": 1.0,
    "grade b": 0.90,
    "grade c": 0.85,
    "standard": 1.0,
}


def _quality_factor(grade: Optional[str]) -> float:
    return QUALITY_FACTORS.get((grade or "").strip().lower(), 1.0)


def _normalize_name(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-zA-Z0-9 ]", " ", (value or "").lower())).strip()


def _name_regex(value: str) -> List[Dict[str, Any]]:
    """Word-boundary regex per token so 'tomato' also matches 'tomatoes'."""
    patterns: List[Dict[str, Any]] = []
    for tok in _normalize_name(value).split():
        base = re.escape(tok)
        patterns.append({"$regex": rf"(^|[^a-z]){base}s?([^a-z]|$)", "$options": "i"})
    return patterns


def _match_filter(key: str, regexes: List[Dict[str, Any]]) -> Dict[str, Any]:
    if len(regexes) == 1:
        return {key: regexes[0]}
    return {key: {"$and": regexes}}


def _ts(value: Any) -> float:
    if isinstance(value, datetime):
        return value.timestamp()
    if value:
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        except Exception:
            return 0
    return 0


def _percentile(sorted_values: List[float], q: float) -> float:
    if not sorted_values:
        return 0.0
    idx = (len(sorted_values) - 1) * q
    lo = int(idx)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = idx - lo
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac


def _iqr_bounds(prices: List[float]) -> Tuple[float, float]:
    """1.5x IQR outlier bounds; falls back to min/max for tiny samples."""
    if len(prices) < 4:
        return (min(prices), max(prices)) if prices else (0.0, 0.0)
    s = sorted(prices)
    q1, q3 = _percentile(s, 0.25), _percentile(s, 0.75)
    iqr = q3 - q1
    return (q1 - 1.5 * iqr, q3 + 1.5 * iqr)


def _weighted_percentile(pairs: List[Tuple[float, float]], q: float) -> float:
    """pairs = [(price, weight)] sorted ascending by price."""
    if not pairs:
        return 0.0
    total = sum(w for _, w in pairs)
    if total <= 0:
        return pairs[0][0]
    target = q * total
    acc = 0.0
    for price, w in pairs:
        acc += w
        if acc >= target:
            return price
    return pairs[-1][0]


def _time_weight(ts: float, now: float, half_life_days: float = 30.0) -> float:
    if ts <= 0:
        return 0.5  # unknown date -> neutral weight
    age_days = max(0.0, (now - ts) / 86400.0)
    return max(0.1, 0.5 ** (age_days / half_life_days))


def _price_trend(rows: List[Dict[str, Any]]) -> str:
    if len(rows) < 4:
        return "n/a"
    s = sorted(rows, key=lambda r: r["ts"])
    mid = len(s) // 2
    older = [r["price"] for r in s[:mid]]
    newer = [r["price"] for r in s[mid:]]
    if not older or not newer:
        return "n/a"
    avg_older = sum(older) / len(older)
    avg_newer = sum(newer) / len(newer)
    if avg_newer > avg_older * 1.05:
        return "rising"
    if avg_newer < avg_older * 0.95:
        return "falling"
    return "stable"


def _confidence_label(count: int, has_orders: bool) -> Tuple[str, int]:
    if count >= 10 and has_orders:
        return ("high", 87)
    if count >= 4:
        return ("medium", 64)
    if count > 0:
        return ("low", 42)
    return ("none", 0)


def _empty_price_summary(name: str, city_matched: bool) -> Dict[str, Any]:
    return {
        "productName": name,
        "source": "none",
        "count": 0,
        "sampleSize": 0,
        "minPerKg": None, "maxPerKg": None, "avgPerKg": None,
        "medianPerKg": None, "p25PerKg": None, "p75PerKg": None,
        "recommendedMin": None, "recommendedMax": None,
        "suggestedPricePerKg": None,
        "confidence": "none",
        "confidenceScore": 0,
        "trend": "n/a",
        "cityMatched": city_matched,
        "sourcesUsed": {"orders": 0, "quotes": 0, "marketplace": 0},
        "reasons": [],
        "notes": "Not enough price data yet. Publish a budget range and farmers will bid.",
    }


@router.post("/ai/price-recommendation")
async def price_recommendation(
    data: PriceRecommendationRequest,
    current_user: dict = Depends(get_current_user),
):
    """AI #1 - weighted multi-source price intelligence.

    Blends settled B2B orders (authoritative, quantity-weighted), farmer quotes
    (recency-weighted) and marketplace listings (lowest trust) into a recommended
    RFQ price band, adjusted for quality grade, location and outliers.
    """
    name = (data.productName or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="productName is required")
    city_key = (data.city or "").strip().lower()
    req_factor = _quality_factor(data.qualityGrade)
    now = datetime.utcnow().timestamp()
    regexes = _name_regex(name)

    orders: List[Dict[str, Any]] = []
    offers: List[Dict[str, Any]] = []
    products: List[Dict[str, Any]] = []
    rfqs_by_id: Dict[str, Dict[str, Any]] = {}
    if regexes:
        orders = await order_repo.find_many(
            {**_match_filter("productName", regexes), "deletedAt": None, "status": {"$ne": ORDER_CANCELLED}},
            sort=[("startedAt", -1)],
            limit=200,
        ) or []
        offers = await offer_repo.find_many(
            {**_match_filter("productName", regexes), "deletedAt": None},
            sort=[("createdAt", -1)],
            limit=200,
        ) or []
        rfq_ids = [o.get("rfqId") for o in offers if o.get("rfqId")]
        if rfq_ids:
            for rfq in await rfq_repo.find_many({"_id": {"$in": rfq_ids}}, limit=200) or []:
                rfqs_by_id[str(rfq["_id"])] = rfq
        products = await product_repository.find_many(
            {**_match_filter("name", regexes), "isActive": True, "deletedAt": None},
            limit=200,
        ) or []

    def _loc_weight(r_city: str, r_state: str) -> Tuple[float, bool]:
        if not city_key:
            return 1.0, False
        if city_key in r_city or r_city in city_key or (r_state and city_key in r_state):
            return 1.0, True
        return 0.5, False

    order_rows: List[Dict[str, Any]] = []
    quote_rows: List[Dict[str, Any]] = []
    prod_rows: List[Dict[str, Any]] = []

    for o in orders:
        price = float(o.get("pricePerKg") or 0)
        if price <= 0:
            continue
        grade = _quality_factor(o.get("qualityGrade") or "standard")
        adj = price * req_factor / grade
        w, matched = _loc_weight((o.get("deliveryCity") or "").lower(), (o.get("deliveryState") or "").lower())
        weight = float(o.get("quantityKg") or 1) * _time_weight(_ts(o.get("startedAt")), now) * w
        order_rows.append({"price": adj, "weight": weight, "ts": _ts(o.get("startedAt")), "loc_match": matched})

    for o in offers:
        price = float(o.get("pricePerKg") or 0)
        if price <= 0:
            continue
        rfq = rfqs_by_id.get(str(o.get("rfqId")))
        grade = _quality_factor((rfq or {}).get("qualityGrade") or "standard")
        adj = price * req_factor / grade
        w, matched = _loc_weight(((rfq or {}).get("deliveryCity") or "").lower(), ((rfq or {}).get("deliveryState") or "").lower())
        weight = 0.6 * _time_weight(_ts(o.get("createdAt")), now) * w
        quote_rows.append({"price": adj, "weight": weight, "ts": _ts(o.get("createdAt")), "loc_match": matched})

    for p in products:
        price = float(p.get("bulkPrice") or p.get("price") or 0)
        if price <= 0:
            continue
        adj = price * req_factor  # marketplace treated as Standard grade
        w, matched = _loc_weight((p.get("city") or "").lower(), (p.get("state") or "").lower())
        prod_rows.append({"price": adj, "weight": 0.3 * w, "ts": 0, "loc_match": matched})

    all_rows = order_rows + quote_rows + prod_rows
    if not all_rows:
        return {"success": True, "data": _empty_price_summary(name, False)}

    # Remove IQR outliers so one extreme quote cannot skew the band.
    lo_b, hi_b = _iqr_bounds([r["price"] for r in all_rows])
    kept = [r for r in all_rows if lo_b <= r["price"] <= hi_b] or all_rows

    city_matched = bool(city_key) and any(r["loc_match"] for r in kept)
    pairs = sorted((r["price"], r["weight"]) for r in kept)

    weighted_median = _weighted_percentile(pairs, 0.5)
    weighted_p25 = _weighted_percentile(pairs, 0.25)
    weighted_p75 = _weighted_percentile(pairs, 0.75)
    total_weight = sum(w for _, w in pairs) or 1.0
    avg = sum(p * w for p, w in pairs) / total_weight
    low, high = pairs[0][0], pairs[-1][0]

    rec_min = round(max(weighted_p25, weighted_median * 0.9), 2)
    rec_max = round(min(weighted_p75, weighted_median * 1.1), 2)
    if rec_min > rec_max:
        rec_min, rec_max = round(weighted_median * 0.95, 2), round(weighted_median * 1.05, 2)

    sources_used = {"orders": len(order_rows), "quotes": len(quote_rows), "marketplace": len(prod_rows)}
    n_sources = sum(1 for v in sources_used.values() if v > 0)
    if n_sources > 1:
        source = "blended"
    elif order_rows:
        source = "orders"
    elif quote_rows:
        source = "quotes"
    else:
        source = "marketplace"

    confidence, confidence_score = _confidence_label(len(kept), bool(order_rows))
    trend = _price_trend([{"price": r["price"], "ts": r["ts"]} for r in order_rows + quote_rows])

    if source == "blended":
        notes = (
            f"Blend of {sources_used['orders']} settled order(s), {sources_used['quotes']} quote(s) "
            f"and {sources_used['marketplace']} marketplace listing(s). Aim for the ₹{rec_min}–₹{rec_max}/kg band."
        )
    elif source == "orders":
        notes = f"Based on {sources_used['orders']} settled B2B order(s) — real negotiated prices. Aim for the ₹{rec_min}–₹{rec_max}/kg band."
    elif source == "quotes":
        notes = f"Based on {sources_used['quotes']} farmer quote(s). Quotes are asking prices, so expect final deals slightly below the band."
    else:
        notes = f"Based on {sources_used['marketplace']} active marketplace listing(s). Listings reflect asking price, not negotiated rates."

    reasons = [
        f"Market range ₹{round(low, 2)}–₹{round(high, 2)}/kg",
        f"Recent price trend: {trend}",
        f"Quality: {(data.qualityGrade or 'Standard')}",
        "Weighted by quantity and recency",
    ]
    if city_matched:
        reasons.append("Local market (your city) weighted higher")
    if source == "orders":
        reasons.append("Based on settled order prices")
    elif source == "blended":
        reasons.append("Settled orders dominate the estimate")

    return {"success": True, "data": {
        "productName": name,
        "source": source,
        "count": len(all_rows),
        "sampleSize": len(kept),
        "minPerKg": round(low, 2),
        "maxPerKg": round(high, 2),
        "avgPerKg": round(avg, 2),
        "medianPerKg": round(weighted_median, 2),
        "p25PerKg": round(weighted_p25, 2),
        "p75PerKg": round(weighted_p75, 2),
        "recommendedMin": rec_min,
        "recommendedMax": rec_max,
        "suggestedPricePerKg": round(weighted_median, 1),
        "confidence": confidence,
        "confidenceScore": confidence_score,
        "trend": trend,
        "cityMatched": city_matched,
        "sourcesUsed": sources_used,
        "reasons": reasons,
        "notes": notes,
    }}


# ================== AI DEMAND FORECAST (business buyer) ==================

@router.get("/ai/demand-forecast")
async def demand_forecast(current_user: dict = Depends(get_current_user)):
    """Expected weekly demand for the buyer's products from recent B2B orders."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only business buyers can view demand forecasts")

    orders = await order_repo.find_many(
        {"businessUserId": ObjectId(current_user["_id"]), "deletedAt": None},
        sort=[("startedAt", -1)],
        limit=500,
    )
    orders = orders or []

    cutoff = datetime.utcnow() - timedelta(days=60)
    by_product: Dict[str, List[float]] = {}
    for o in orders:
        started = o.get("startedAt")
        if started:
            try:
                if isinstance(started, datetime):
                    ts = started
                else:
                    ts = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                if ts < cutoff.replace(tzinfo=timezone.utc):
                    continue
            except Exception:
                pass
        name = (o.get("productName") or "").strip()
        qty = float(o.get("quantityKg") or 0)
        if name and qty > 0:
            by_product.setdefault(name, []).append(qty)

    items = []
    for name, qtys in by_product.items():
        total = sum(qtys)
        weekly = round(total / 8.57, 1)  # ~60 days ≈ 8.57 weeks
        avg_order = round(total / len(qtys), 1)
        level = "HIGH" if total >= 100 else ("MEDIUM" if total >= 40 else "LOW")
        if len(qtys) >= 2 and qtys[-1] > qtys[0] * 1.1:
            trend = "rising"
        elif len(qtys) >= 2 and qtys[-1] < qtys[0] * 0.9:
            trend = "falling"
        else:
            trend = "stable"
        rec = {
            "HIGH": "Lock in recurring supply contracts early to avoid shortages.",
            "MEDIUM": "Maintain current supply arrangement and review monthly.",
            "LOW": "Keep flexible spot purchasing; avoid long-term commitments.",
        }[level]
        items.append({
            "productName": name,
            "orderCount": len(qtys),
            "totalKg": round(total, 1),
            "avgKgPerOrder": avg_order,
            "expectedKgPerWeek": weekly,
            "level": level,
            "trend": trend,
            "recommendation": rec,
        })
    items.sort(key=lambda x: x["expectedKgPerWeek"], reverse=True)
    return {"success": True, "data": {"items": items, "count": len(items)}}

# ================== RECURRING SUPPLY CONTRACTS ==================

class SupplyContractCreate(BaseModel):
    farmerName: Optional[str] = None
    farmerId: Optional[str] = None
    rfqId: Optional[str] = None
    offerId: Optional[str] = None
    cropName: str
    quantityPerMonthKg: Optional[float] = Field(None, gt=0)
    quantityPerDeliveryKg: Optional[float] = Field(None, gt=0)
    pricePerKg: float = Field(..., gt=0)
    durationMonths: int = Field(1, ge=1, le=36)
    startDate: datetime
    frequency: Optional[str] = None
    recurrenceInterval: int = Field(1, ge=1, le=12)
    endDate: Optional[datetime] = None
    paymentTerms: Optional[str] = None
    cancellationTerms: Optional[str] = None


class SupplyContractStatusUpdate(BaseModel):
    status: str


def _contract_public(row: Dict[str, Any]) -> Dict[str, Any]:
    result = dict(row)
    if result.get("_id") is not None:
        result["id"] = str(result["_id"])
        result["_id"] = str(result["_id"])
    for key in ("businessUserId", "farmerId", "rfqId", "offerId"):
        if result.get(key) is not None:
            result[key] = str(result[key])
    # Expose each scheduled delivery as a JSON-safe, date-sorted history.
    confirmations = result.get("deliveryConfirmations") or {}
    history = []
    if isinstance(confirmations, dict):
        for schedule_key, raw in confirmations.items():
            if not isinstance(raw, dict):
                continue
            item = dict(raw)
            item.setdefault("scheduledDate", schedule_key)
            for date_key in ("confirmedAt", "updatedAt", "resolvedAt", "rescheduledTo"):
                value = item.get(date_key)
                if isinstance(value, datetime):
                    item[date_key] = value.isoformat()
            if item.get("confirmedBy") is not None:
                item["confirmedBy"] = str(item["confirmedBy"])
            history.append(item)
    result["deliveryHistory"] = sorted(history, key=lambda item: str(item.get("scheduledDate") or ""), reverse=True)
    pending_farmer_actions = [
        str(item.get("scheduledDate") or "")
        for item in history
        if item.get("scheduledDate")
        and (
            (
                item.get("isRescheduledOccurrence")
                and str(item.get("status") or "").lower() in ("awaiting_confirmation", "shortage", "partial_approved", "backup_required")
            )
            or (
                str(item.get("status") or "").lower() in ("partial_approved", "replacement_assigned")
                and float(item.get("approvedQuantityKg") or 0) > 0
                and not item.get("originalOrderId")
            )
        )
    ]
    result["pendingFarmerDeliveryDate"] = min(pending_farmer_actions) if pending_farmer_actions else None
    # Keep the explicit name for older clients while the general field also
    # covers an original farmer contribution waiting beside a replacement order.
    result["pendingRescheduledDeliveryDate"] = result["pendingFarmerDeliveryDate"]
    result.pop("deliveryConfirmations", None)
    return result


async def _sync_contract_order_numbers(contract: Dict[str, Any], orders_collection=None) -> None:
    """Assign stable, contract-linked public IDs to every original recurring occurrence.

    Mongo _id values remain untouched and continue to power all API relationships.
    Public references are deterministic by scheduled date: B2B-00012-1A, -1B, ...
    """
    db = MongoDB.db
    collection = orders_collection if orders_collection is not None else (db["b2b_orders"] if db is not None else None)
    if collection is None or not contract.get("_id"):
        return
    contract_number = str(contract.get("contractNumber") or "")
    match = re.search(r"(\d+)$", contract_number)
    contract_suffix = match.group(1) if match else str(contract.get("_id"))[-6:].upper()
    root = f"B2B-{contract_suffix}"
    cursor = collection.find({
        "contractId": contract["_id"],
        "isReplacementSupply": {"$ne": True},
        "deletedAt": None,
    }).sort([("scheduledDeliveryDate", 1), ("createdAt", 1), ("_id", 1)])
    orders = await cursor.to_list(length=2000)
    for index, order in enumerate(orders, start=1):
        group = ((index - 1) // 26) + 1
        letter = chr(ord("A") + ((index - 1) % 26))
        public_number = f"{root}-{group}{letter}"
        if order.get("orderNumber") != public_number or order.get("contractNumber") != contract_number:
            await collection.update_one(
                {"_id": order["_id"]},
                {"$set": {
                    "orderNumber": public_number,
                    "contractNumber": contract_number,
                    "contractOrderSequence": index,
                    "updatedAt": datetime.utcnow(),
                }},
            )


@router.get("/contracts")
async def list_business_supply_contracts(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only business accounts can view their supply contracts")
    rows = await contract_repo.find_many({
        "businessUserId": ObjectId(current_user["_id"]), "deletedAt": None
    }, sort=[("createdAt", -1)], limit=500) or []
    for contract_row in rows:
        await _sync_contract_order_numbers(contract_row)
    public_rows = [_contract_public(row) for row in rows]

    # Hydrate replacement references so the business can see the real order
    # number and current fulfillment status without conflating it with the
    # original farmer's order or the contract's shortage-resolution status.
    db = MongoDB.db
    replacement_order_ids = set()
    for row in rows:
        confirmations = row.get("deliveryConfirmations") or {}
        if not isinstance(confirmations, dict):
            continue
        for confirmation in confirmations.values():
            if not isinstance(confirmation, dict):
                continue
            order_id = str(confirmation.get("replacementOrderId") or "")
            if ObjectId.is_valid(order_id):
                replacement_order_ids.add(order_id)
    order_lookup = {}
    if db is not None and replacement_order_ids:
        cursor = db["b2b_orders"].find({
            "_id": {"$in": [ObjectId(value) for value in replacement_order_ids]},
            "deletedAt": None,
        })
        for order in await cursor.to_list(length=500):
            order_lookup[str(order.get("_id"))] = order

    # Join every real scheduled/replacement order to its recurring contract.
    # This makes the business page an order tracker rather than only a stock-confirmation timeline.
    contract_order_lookup: Dict[str, List[Dict[str, Any]]] = {}
    contract_ids = [row.get("_id") for row in rows if row.get("_id") is not None]
    if db is not None and contract_ids:
        cursor = db["b2b_orders"].find({
            "contractId": {"$in": contract_ids},
            "deletedAt": None,
        }).sort("scheduledDeliveryDate", 1)
        for order in await cursor.to_list(length=2000):
            contract_key = str(order.get("contractId") or "")
            contract_order_lookup.setdefault(contract_key, []).append(order)

    # Resolve the exact photo uploaded by the farmer for each product.
    # B2B orders created by older flows may not contain a productImage snapshot,
    # so hydrate from the canonical products collection by productId and then
    # by farmer + product name as a compatibility fallback.
    def _product_photo_url(value: Any) -> Optional[str]:
        if isinstance(value, str):
            return value.strip() or None
        if isinstance(value, dict):
            for key in ("url", "imageUrl", "image_url", "src", "secure_url", "path"):
                candidate = value.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    return candidate.strip()
        return None

    product_image_lookup: Dict[str, Optional[str]] = {}
    product_farmer_name_image_lookup: Dict[str, Optional[str]] = {}
    all_linked_orders = [order for order_list in contract_order_lookup.values() for order in order_list]
    product_ids = {
        str(order.get("productId") or order.get("product_id") or "")
        for order in all_linked_orders
        if ObjectId.is_valid(str(order.get("productId") or order.get("product_id") or ""))
    }
    for product_id in product_ids:
        product = await product_repository.find_one({"_id": ObjectId(product_id), "deletedAt": None})
        if not product:
            continue
        images = product.get("images") or []
        primary_image = next((_product_photo_url(item) for item in images if _product_photo_url(item)), None) if isinstance(images, list) else None
        photo = (
            primary_image
            or _product_photo_url(product.get("image"))
            or _product_photo_url(product.get("imageUrl"))
            or _product_photo_url(product.get("primaryImage"))
        )
        if photo:
            product_image_lookup[product_id] = photo
            product_farmer_name_image_lookup[f"{str(product.get('farmerId') or '')}:{str(product.get('name') or '').strip().lower()}"] = photo

    # Recurring orders created by older versions may not store productId.
    # The accepted farmer offer retains the canonical supplyAllocations with the
    # farmer's productId, so use that source to recover the exact uploaded photo.
    contract_product_image_lookup: Dict[str, Optional[str]] = {}
    offer_ids = {
        str(row.get("offerId"))
        for row in rows
        if row.get("offerId") is not None and ObjectId.is_valid(str(row.get("offerId")))
    }
    offer_lookup: Dict[str, Dict[str, Any]] = {}
    if db is not None and offer_ids:
        cursor = db["b2b_offers"].find({
            "_id": {"$in": [ObjectId(value) for value in offer_ids]},
        })
        for offer in await cursor.to_list(length=500):
            offer_lookup[str(offer.get("_id"))] = offer

    for contract in rows:
        contract_id = str(contract.get("_id") or "")
        offer = offer_lookup.get(str(contract.get("offerId") or ""), {})
        allocations = offer.get("supplyAllocations") or []
        selected_allocation = next(
            (line for line in allocations
             if str(line.get("farmerId") or "") == str(contract.get("farmerId") or "")
             and ObjectId.is_valid(str(line.get("productId") or ""))),
            None,
        )
        if selected_allocation is None:
            selected_allocation = next(
                (line for line in allocations if ObjectId.is_valid(str(line.get("productId") or ""))),
                None,
            )
        product_id = str((selected_allocation or {}).get("productId") or "")
        if not product_id:
            continue
        if product_id not in product_image_lookup and db is not None:
            product_doc = await db["products"].find_one({"_id": ObjectId(product_id)})
            if product_doc:
                images = product_doc.get("images") or []
                photo = (
                    next((_product_photo_url(item) for item in images if _product_photo_url(item)), None)
                    if isinstance(images, list) else None
                ) or _product_photo_url(product_doc.get("image")) or _product_photo_url(product_doc.get("imageUrl"))
                if photo:
                    product_image_lookup[product_id] = photo
                    product_farmer_name_image_lookup[f"{str(product_doc.get('farmerId') or '')}:{str(product_doc.get('name') or '').strip().lower()}"] = photo
        contract_product_image_lookup[contract_id] = product_image_lookup.get(product_id)

    # Older B2B order snapshots may omit productId; use the exact product name
    # and farmer's accepted offer as fallbacks, without substituting a generic photo.
    for order in all_linked_orders:
        product_name = str(order.get("productName") or "").strip().lower()
        if not product_name:
            continue
        farmer_id = order.get("farmerId")
        product = None
        if farmer_id is not None and ObjectId.is_valid(str(farmer_id)):
            product = await product_repository.find_one({
                "name": {"$regex": f"^{re.escape(product_name)}$", "$options": "i"},
                "farmerId": ObjectId(str(farmer_id)),
                "deletedAt": None,
            })
        # Product records store farmerId as a string in current schemas, while
        # older B2B orders may carry a Mongo ObjectId or the farmer user id.
        # Try the product repository first, then the collection with both ID shapes.
        if product is None and db is not None:
            farmer_keys = [str(farmer_id)] if farmer_id is not None else []
            if farmer_id is not None and ObjectId.is_valid(str(farmer_id)):
                farmer_keys.append(ObjectId(str(farmer_id)))
            for farmer_key in farmer_keys:
                product = await db["products"].find_one({
                    "name": {"$regex": f"^{re.escape(product_name)}$", "$options": "i"},
                    "farmerId": farmer_key,
                })
                if product:
                    break
        if product:
            images = product.get("images") or []
            photo = (
                next((_product_photo_url(item) for item in images if _product_photo_url(item)), None)
                if isinstance(images, list) else None
            ) or _product_photo_url(product.get("primaryImage")) or _product_photo_url(product.get("image")) or _product_photo_url(product.get("imageUrl")) or _product_photo_url(product.get("image_url"))
            if photo:
                product_farmer_name_image_lookup[f"{str(product.get('farmerId') or '')}:{product_name}"] = photo

    for public_contract in public_rows:
        contract_key = str(public_contract.get("id") or "")
        linked_orders = contract_order_lookup.get(contract_key, [])
        public_contract["linkedOrders"] = [{
            "id": str(order.get("_id")),
            "orderNumber": order.get("orderNumber"),
            "scheduledDeliveryDate": order.get("scheduledDeliveryDate"),
            "productName": order.get("productName") or public_contract.get("cropName"),
            "productImage": (
                _product_photo_url(order.get("productImage"))
                or _product_photo_url(order.get("image"))
                or _product_photo_url(order.get("imageUrl"))
                or (
                    next((_product_photo_url(item) for item in order.get("images", []) if _product_photo_url(item)), None)
                    if isinstance(order.get("images"), list) else None
                )
                or product_image_lookup.get(str(order.get("productId") or order.get("product_id") or ""))
                or product_farmer_name_image_lookup.get(f"{str(order.get('farmerId') or '')}:{str(order.get('productName') or '').strip().lower()}")
                or contract_product_image_lookup.get(str(public_contract.get("id") or ""))
            ),
            "quantityKg": float(order.get("quantityKg") or 0),
            "confirmedQuantityKg": float(order.get("confirmedQuantityKg") or order.get("approvedQuantityKg") or order.get("quantityKg") or 0),
            "packedQuantityKg": float(order.get("packedQuantityKg") or 0),
            "deliveredQuantityKg": float(order.get("deliveredQuantityKg") or 0),
            "status": order.get("status"),
            "isReplacementSupply": bool(order.get("isReplacementSupply")),
        } for order in linked_orders]
        # Expose a contract-level image for the contract card header as well.
        # Prefer an order snapshot, then the accepted farmer offer's product image.
        public_contract["productImage"] = next(
            (order.get("productImage") for order in public_contract["linkedOrders"] if order.get("productImage")),
            None,
        ) or contract_product_image_lookup.get(contract_key)

        orders_by_date = {
            str(order.get("scheduledDeliveryDate") or "")[:10]: order
            for order in linked_orders
            if order.get("scheduledDeliveryDate")
        }
        for delivery in public_contract.get("deliveryHistory") or []:
            scheduled_key = str(delivery.get("scheduledDate") or "")[:10]
            original_order = orders_by_date.get(scheduled_key)
            if original_order and not original_order.get("isReplacementSupply"):
                delivery["fulfillmentOrderId"] = str(original_order.get("_id"))
                delivery["fulfillmentOrderNumber"] = original_order.get("orderNumber")
                delivery["fulfillmentStatus"] = original_order.get("status")
                delivery["fulfilledQuantityKg"] = float(original_order.get("deliveredQuantityKg") or 0)

        for delivery in public_contract.get("deliveryHistory") or []:
            order_id = str(delivery.get("replacementOrderId") or "")
            replacement_order = order_lookup.get(order_id)
            if replacement_order:
                delivery["replacementOrderNumber"] = replacement_order.get("orderNumber")
                delivery["replacementOrderStatus"] = replacement_order.get("status")
                delivery["replacementQuantityKg"] = replacement_order.get("quantityKg", delivery.get("replacementQuantityKg"))
    return {"success": True, "data": {"contracts": public_rows}}


@router.get("/contracts/me")
async def list_farmer_supply_contracts(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "farmer":
        raise HTTPException(status_code=403, detail="Only farmers can view their supply contracts")
    farmer_oid = ObjectId(current_user["_id"])
    rows = await contract_repo.find_many({
        "farmerId": farmer_oid, "deletedAt": None
    }, sort=[("createdAt", -1)], limit=500) or []

    # Stock confirmation is not proof of delivery. Join the farmer's original
    # scheduled B2B orders so the calendar can report fulfillment only after
    # the actual order reaches a delivered/completed state.
    public_contracts = []
    for row in rows:
        await _sync_contract_order_numbers(row)
        public_contract = _contract_public(row)
        contract_id = row.get("_id")
        scheduled_orders = await order_repo.find_many({
            "contractId": contract_id,
            "farmerId": farmer_oid,
            "isReplacementSupply": {"$ne": True},
            "deletedAt": None,
        }, sort=[("scheduledDeliveryDate", 1)], limit=1000) or []
        orders_by_date = {}
        for order in scheduled_orders:
            scheduled_date = str(order.get("scheduledDeliveryDate") or "")[:10]
            if scheduled_date:
                orders_by_date[scheduled_date] = order

        for occurrence in public_contract.get("deliveryHistory") or []:
            schedule_key = str(occurrence.get("scheduledDate") or "")[:10]
            order = orders_by_date.get(schedule_key)
            if not order:
                occurrence["fulfillmentStatus"] = "not_created"
                continue
            order_status = str(order.get("status") or "").lower()
            occurrence["fulfillmentStatus"] = order_status
            occurrence["fulfillmentOrderId"] = str(order.get("_id"))
            occurrence["fulfillmentOrderNumber"] = order.get("orderNumber")
            occurrence["fulfilledQuantityKg"] = (
                float(order.get("deliveredQuantityKg") or order.get("quantityKg") or 0)
                if order_status in (ORDER_DELIVERED, ORDER_COMPLETED) else 0
            )
            delivered_at = order.get("deliveredAt") or order.get("completedAt")
            if isinstance(delivered_at, datetime):
                occurrence["fulfilledAt"] = delivered_at.isoformat()
        public_contracts.append(public_contract)

    return {"success": True, "data": {"contracts": public_contracts}}


@router.post("/contracts")
async def create_supply_contract(data: SupplyContractCreate, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only business accounts can create supply contracts")

    rfq = None
    offer = None
    farmer_id = data.farmerId
    farmer_name = (data.farmerName or "").strip()
    if data.rfqId:
        try:
            rfq = await rfq_repo.find_one({"_id": ObjectId(data.rfqId), "deletedAt": None})
        except Exception:
            rfq = None
        if not rfq or str(rfq.get("businessUserId")) != str(current_user["_id"]):
            raise HTTPException(status_code=404, detail="Recurring RFQ not found")
        if not rfq.get("recurring"):
            raise HTTPException(status_code=400, detail="Supply contracts can only be created from recurring RFQs")
        if data.offerId:
            try:
                offer = await offer_repo.find_one({"_id": ObjectId(data.offerId), "rfqId": rfq["_id"], "deletedAt": None})
            except Exception:
                offer = None
            if not offer:
                raise HTTPException(status_code=404, detail="Farmer quote not found for this RFQ")
            farmer_id = str(offer.get("farmerId"))
            farmer_name = farmer_name or offer.get("farmName") or offer.get("farmerName") or ""
    if not farmer_id and farmer_name:
        name_filter = {"$regex": re.escape(farmer_name), "$options": "i"}
        farmer_doc = await farmer_profile_repo.find_one({"$or": [{"farmName": name_filter}, {"name": name_filter}], "deletedAt": None})
        if farmer_doc and farmer_doc.get("userId"):
            farmer_id = str(farmer_doc["userId"])
    try:
        farmer_oid = ObjectId(farmer_id) if farmer_id else None
    except Exception:
        farmer_oid = None
    if farmer_oid is None:
        raise HTTPException(status_code=400, detail="Select a registered farmer from a recurring RFQ quote; a free-text farmer name is not sufficient")

    now = datetime.utcnow()
    frequency = (data.frequency or (rfq or {}).get("recurrenceFrequency") or "monthly").lower()
    if frequency not in ("daily", "weekly", "monthly"):
        raise HTTPException(status_code=400, detail="Frequency must be daily, weekly or monthly")
    quantity = float(data.quantityPerDeliveryKg or data.quantityPerMonthKg or (rfq or {}).get("quantityPerWeekKg") or 0)
    if quantity <= 0:
        raise HTTPException(status_code=400, detail="Quantity per scheduled delivery is required")
    if data.startDate.replace(tzinfo=None) < now - timedelta(days=1):
        raise HTTPException(status_code=400, detail="Contract start date cannot be in the past")
    existing = await contract_repo.find_one({
        "businessUserId": ObjectId(current_user["_id"]),
        "rfqId": rfq["_id"] if rfq else None,
        "offerId": offer["_id"] if offer else None,
        "deletedAt": None,
        "status": {"$nin": ["cancelled", "completed"]},
    }) if rfq and offer else None
    if existing:
        return {"success": True, "data": _contract_public(existing), "message": "Contract already exists for this quote"}

    end_date = data.endDate or (rfq or {}).get("scheduleEndDate")
    if end_date is None:
        raise HTTPException(status_code=400, detail="Recurring supply contracts require an end date. Set the schedule end date on the recurring RFQ.")
    start_date_value = data.startDate.replace(tzinfo=None)
    end_date_value = end_date.replace(tzinfo=None) if isinstance(end_date, datetime) else datetime.fromisoformat(str(end_date).replace("Z", "+00:00")).replace(tzinfo=None)
    if end_date_value.date() < start_date_value.date():
        raise HTTPException(status_code=400, detail="Contract end date must be on or after the start date")
    contract = {
        "contractNumber": await _next_number("CTR", contract_repo),
        "businessUserId": ObjectId(current_user["_id"]),
        "farmerId": farmer_oid,
        "farmerName": farmer_name or "Farmer",
        "businessName": ((await profile_repo.find_one({"userId": ObjectId(current_user["_id"]), "deletedAt": None})) or {}).get("companyName") or current_user.get("name") or "Business",
        "rfqId": rfq["_id"] if rfq else None,
        "rfqNumber": (rfq or {}).get("rfqNumber"),
        "offerId": offer["_id"] if offer else None,
        "cropName": (rfq or {}).get("productName") or data.cropName,
        "deliveryAddress": (rfq or {}).get("deliveryAddress"),
        "deliveryCity": (rfq or {}).get("deliveryCity"),
        "deliveryState": (rfq or {}).get("deliveryState"),
        "deliveryDistrict": (rfq or {}).get("deliveryDistrict"),
        "deliveryLocation": (rfq or {}).get("deliveryLocation"),
        "deliveryTimeSlot": (rfq or {}).get("deliveryTimeSlot"),
        "quantityPerDeliveryKg": quantity,
        "quantityPerMonthKg": float(data.quantityPerMonthKg or quantity),
        "pricePerKg": float(data.pricePerKg),
        "frequency": frequency,
        "recurrenceInterval": int(data.recurrenceInterval or 1),
        "durationMonths": int(data.durationMonths),
        "startDate": data.startDate,
        "endDate": end_date,
        "nextDeliveryAt": data.startDate,
        "paymentTerms": data.paymentTerms or (rfq or {}).get("paymentTerms") or "net_7",
        "cancellationTerms": data.cancellationTerms or (rfq or {}).get("cancellationTerms"),
        "status": "pending",
        "generatedScheduleKeys": [],
        "createdAt": now,
        "updatedAt": now,
        "deletedAt": None,
    }
    created_id = await contract_repo.create(contract)
    if not created_id:
        raise HTTPException(status_code=500, detail="Could not create supply contract")
    contract["_id"] = ObjectId(created_id)
    return {"success": True, "data": _contract_public(contract), "message": "Contract sent to farmer for confirmation"}


@router.put("/contracts/{contract_id}/status")
async def update_supply_contract_status(contract_id: str, data: SupplyContractStatusUpdate, current_user: dict = Depends(get_current_user)):
    if data.status not in ("active", "paused", "completed", "cancelled"):
        raise HTTPException(status_code=400, detail="Unsupported contract status")
    try:
        oid = ObjectId(contract_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Supply contract not found")
    contract = await contract_repo.find_one({"_id": oid, "deletedAt": None})
    if not contract:
        raise HTTPException(status_code=404, detail="Supply contract not found")
    role = current_user.get("role")
    is_business = role == "business" and str(contract.get("businessUserId")) == str(current_user["_id"])
    is_farmer = role == "farmer" and str(contract.get("farmerId")) == str(current_user["_id"])
    if not (is_business or is_farmer):
        raise HTTPException(status_code=403, detail="You cannot change this contract")
    current_status = contract.get("status")
    if current_status in ("completed", "cancelled"):
        raise HTTPException(status_code=409, detail="A completed or cancelled contract cannot be changed")
    if is_farmer:
        if data.status not in ("active", "cancelled"):
            raise HTTPException(status_code=403, detail="Farmers can only accept or decline a pending contract")
        if current_status != "pending":
            raise HTTPException(status_code=409, detail="Only pending contracts can be accepted or declined")
    if is_business:
        allowed_transitions = {
            "pending": {"cancelled"},
            "active": {"paused", "cancelled"},
            "paused": {"active", "cancelled"},
        }
        if data.status not in allowed_transitions.get(current_status, set()):
            raise HTTPException(
                status_code=409,
                detail="Invalid contract transition. The assigned farmer must accept a pending contract before scheduled orders can be generated.",
            )
    await contract_repo.update({"_id": oid}, {"status": data.status, "acceptedAt": datetime.utcnow() if is_farmer and data.status == "active" else contract.get("acceptedAt"), "updatedAt": datetime.utcnow()})
    updated = await contract_repo.find_one({"_id": oid})
    return {"success": True, "data": _contract_public(updated or {**contract, "status": data.status}), "message": "Contract status updated"}


class DeliveryStockConfirmation(BaseModel):
    availableQuantityKg: float = Field(..., ge=0)
    packedQuantityKg: Optional[float] = Field(None, ge=0)
    readyForPickup: bool = True
    scheduledDate: Optional[str] = None
    notes: Optional[str] = None


class DeliveryShortageResolution(BaseModel):
    action: str
    scheduledDate: Optional[str] = None
    newDeliveryDate: Optional[datetime] = None
    approvedQuantityKg: Optional[float] = Field(None, gt=0)
    replacementOfferId: Optional[str] = None
    replacementMode: Optional[str] = None
    notes: Optional[str] = None


@router.post("/contracts/{contract_id}/delivery-confirmation")
async def confirm_contract_delivery_stock(
    contract_id: str,
    data: DeliveryStockConfirmation,
    current_user: dict = Depends(get_current_user),
):
    """Farmer confirms actual quantity for the next scheduled contract delivery."""
    if current_user.get("role") != "farmer":
        raise HTTPException(status_code=403, detail="Only the contracted farmer can confirm delivery stock")
    try:
        oid = ObjectId(contract_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Supply contract not found")
    contract = await contract_repo.find_one({"_id": oid, "deletedAt": None})
    if not contract or str(contract.get("farmerId")) != str(current_user["_id"]):
        raise HTTPException(status_code=404, detail="Supply contract not found")
    if contract.get("status") != "active":
        raise HTTPException(status_code=409, detail="Only active contracts can confirm scheduled stock")
    next_at = contract.get("nextDeliveryAt")
    if isinstance(next_at, str):
        try:
            next_at = datetime.fromisoformat(next_at.replace("Z", "+00:00")).replace(tzinfo=None)
        except Exception:
            raise HTTPException(status_code=409, detail="Contract has an invalid next delivery date")
    if not isinstance(next_at, datetime):
        raise HTTPException(status_code=409, detail="Contract has no valid next delivery date")
    schedule_key = (data.scheduledDate or next_at.strftime("%Y-%m-%d")).strip()
    try:
        scheduled_day = datetime.strptime(schedule_key, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="scheduledDate must use YYYY-MM-DD")
    if scheduled_day < next_at.date() and schedule_key not in (contract.get("deliveryConfirmations") or {}):
        raise HTTPException(status_code=409, detail="This date is not an open scheduled delivery for the contract")
    confirmations = dict(contract.get("deliveryConfirmations") or {})
    existing_confirmation = dict(confirmations.get(schedule_key) or {})
    if str(existing_confirmation.get("resolution") or "").lower() == "replacement_supplier_full":
        raise HTTPException(
            status_code=409,
            detail="This scheduled delivery was reassigned to another farmer. You must not pack or deliver it.",
        )
    requested = float(
        existing_confirmation.get("requestedQuantityKg")
        or contract.get("quantityPerDeliveryKg")
        or contract.get("quantityPerMonthKg")
        or 0
    )
    available = float(data.availableQuantityKg)
    packed = float(data.packedQuantityKg if data.packedQuantityKg is not None else available)
    if packed > available:
        raise HTTPException(status_code=400, detail="Packed quantity cannot exceed the reported available quantity")
    approved_qty_raw = existing_confirmation.get("approvedQuantityKg")
    confirmation_resolution = str(existing_confirmation.get("resolution") or "").lower()
    has_partial_approval = approved_qty_raw is not None and confirmation_resolution in ("partial", "replacement_supplier")
    approved_qty = float(approved_qty_raw) if has_partial_approval else None

    if has_partial_approval:
        # A follow-up stock update must preserve the approved split. When a
        # replacement is already assigned, keep that resolution visible while
        # the original farmer confirms the separately packed portion.
        if available >= approved_qty and packed >= approved_qty:
            status = "replacement_assigned" if confirmation_resolution == "replacement_supplier" else "partial_approved"
        else:
            status = "shortage"
        order_quantity = approved_qty
    else:
        status = "confirmed" if available >= requested and packed >= requested and data.readyForPickup else "shortage"
        order_quantity = requested

    ready_for_order = bool(data.readyForPickup and packed >= order_quantity and available >= order_quantity)
    record = dict(existing_confirmation)
    record.update({
        "scheduledDate": schedule_key,
        "requestedQuantityKg": requested,
        "availableQuantityKg": available,
        "packedQuantityKg": packed,
        "readyForPickup": ready_for_order,
        "status": status,
        "notes": (data.notes or "").strip() or existing_confirmation.get("notes"),
        "confirmedBy": ObjectId(current_user["_id"]),
        "confirmedAt": datetime.utcnow(),
        "updatedAt": datetime.utcnow(),
    })
    confirmations[schedule_key] = record
    await contract_repo.update({"_id": oid}, {
        "deliveryConfirmations": confirmations,
        "latestDeliveryStatus": status,
        "latestDeliveryDate": schedule_key,
        "updatedAt": datetime.utcnow(),
    })

    # A full, packed confirmation must create the actual B2B order immediately.
    # The warehouse queue reads b2b_orders, not contract deliveryConfirmations;
    # previously the farmer could confirm stock and the business page would update
    # while no warehouse-visible order existed until a separate generation action.
    created_order_id = None
    # The farmer UI submits the actual delivery date. Do not silently skip order
    # creation just because nextDeliveryAt was advanced or stored with a different
    # date than the submitted occurrence; the scheduled-date validation above is
    # the guard against invalid dates.
    if status in ("confirmed", "partial_approved", "replacement_assigned") and order_quantity > 0 and ready_for_order:
        db = MongoDB.db
        if db is None:
            raise HTTPException(status_code=503, detail="Database is not ready")
        orders_collection = db["b2b_orders"]
        existing_order = await orders_collection.find_one({
            "contractId": oid,
            "scheduledDeliveryDate": schedule_key,
            "farmerId": contract.get("farmerId"),
            "isReplacementSupply": {"$ne": True},
            "deletedAt": None,
        })
        if existing_order:
            created_order_id = str(existing_order.get("_id"))
        else:
            rfq = await rfq_repo.find_one({"_id": contract.get("rfqId"), "deletedAt": None}) if contract.get("rfqId") else None
            offer = await offer_repo.find_one({"_id": contract.get("offerId"), "deletedAt": None}) if contract.get("offerId") else None
            if not rfq or not offer:
                raise HTTPException(
                    status_code=409,
                    detail=f"Contract {contract.get('contractNumber') or oid} is missing its original RFQ or accepted farmer quote; warehouse order could not be created.",
                )
            occurrence_rfq = dict(rfq)
            occurrence_rfq.update({
                "requiredDate": schedule_key,
                "deliveryDeadline": schedule_key,
                "deliveryTimeSlot": contract.get("deliveryTimeSlot") or rfq.get("deliveryTimeSlot"),
            })
            order = await _build_order(occurrence_rfq, offer, order_quantity, None)
            order.update({
                # This recurring order is initially unassigned to a warehouse.
                # The warehouse queue exposes unassigned pickup orders so a
                # warehouse can claim one during pickup-team assignment.
                "sourceWarehouseId": order.get("sourceWarehouseId"),
                "assignedWarehouseId": order.get("assignedWarehouseId"),
                "pickupWarehouseId": order.get("pickupWarehouseId"),
                "contractId": oid,
                "contractNumber": contract.get("contractNumber"),
                "scheduledDeliveryDate": schedule_key,
                "farmerPrepareBy": order.get("farmerPrepareBy") or datetime.combine(scheduled_day - timedelta(days=1), datetime.min.time()).replace(hour=16),
                "pickupDate": order.get("pickupDate") or (scheduled_day - timedelta(days=1)).isoformat(),
                "pickupWindowStart": "18:00",
                "pickupWindowEnd": "23:59",
                "transferDispatchDate": order.get("transferDispatchDate"),
                "transferTimingRule": "Cross-district: pickup D-2, source processing and transfer by D-1. Same-district: pickup D-1. Dispatch must meet receiving, inspection and final-delivery cutoffs.",
                # _build_order received the exact scheduled occurrence and
                # already resolved its delivery time slot in India time. Keep
                # that timestamp instead of replacing it with the RFQ's first
                # delivery date or midnight.
                "businessUserId": contract["businessUserId"],
                "farmerId": contract["farmerId"],
                "rfqId": contract.get("rfqId"),
                "offerId": contract.get("offerId"),
                "productName": contract.get("cropName") or order.get("productName"),
                "deliveryAddress": contract.get("deliveryAddress") or order.get("deliveryAddress") or {},
                "deliveryCity": contract.get("deliveryCity") or order.get("deliveryCity"),
                "deliveryState": contract.get("deliveryState") or order.get("deliveryState"),
                "deliveryDistrict": contract.get("deliveryDistrict") or order.get("deliveryDistrict"),
                "deliveryLocation": contract.get("deliveryLocation") or order.get("deliveryLocation"),
                "deliveryTimeSlot": contract.get("deliveryTimeSlot") or order.get("deliveryTimeSlot"),
                "quantityKg": order_quantity,
                "packedQuantityKg": packed,
                "availableQuantityKg": available,
                "pricePerKg": float(contract.get("pricePerKg") or offer.get("pricePerKg") or 0),
                "productSubtotal": round(order_quantity * float(contract.get("pricePerKg") or offer.get("pricePerKg") or 0), 2),
                "totalAmount": round(order_quantity * float(contract.get("pricePerKg") or offer.get("pricePerKg") or 0) + float(order.get("deliveryCharge") or 0) + float(order.get("taxAmount") or 0) + float(order.get("otherCharges") or 0), 2),
                "status": ORDER_READY_FOR_PICKUP,
                # This explicit farmer confirmation includes actual available and
                # packed quantities plus a ready-for-pickup decision for the occurrence.
                "statusHistory": _build_recurring_ready_history(
                    order, record, farmer_id=str(current_user.get("_id") or "")
                ),
                "paymentStatus": PAYMENT_PENDING,
                "deliveryMethod": "dedicated_transport",
                "startedAt": datetime.utcnow(),
                "createdAt": datetime.utcnow(),
                "updatedAt": datetime.utcnow(),
                "deletedAt": None,
            })
            inserted = await orders_collection.insert_one(order)
            created_order_id = str(inserted.inserted_id)

        # Normalize public references after create/reuse, including legacy orders.
        await _sync_contract_order_numbers(contract, orders_collection)

        # Link this farmer's original order to the occurrence so the business
        # can see that the original contribution and replacement are tracked
        # separately, and the farmer's rescheduled/shortage action clears.
        record["originalOrderId"] = created_order_id
        confirmations[schedule_key] = record

        # Advance only after this occurrence is safely represented by a B2B order.
        # Keep the schedule key as an idempotency guard for the legacy generator.
        frequency = contract.get("frequency") or "monthly"
        interval = int(contract.get("recurrenceInterval") or 1)
        contract_update = {
            "deliveryConfirmations": confirmations,
            "updatedAt": datetime.utcnow(),
        }
        if not record.get("isRescheduledOccurrence") and schedule_key not in (contract.get("generatedScheduleKeys") or []):
            if frequency == "daily":
                next_at = next_at + timedelta(days=interval)
            elif frequency == "weekly":
                next_at = next_at + timedelta(weeks=interval)
            else:
                import calendar
                month = next_at.month - 1 + interval
                year = next_at.year + month // 12
                month = month % 12 + 1
                next_at = next_at.replace(year=year, month=month, day=min(next_at.day, calendar.monthrange(year, month)[1]))
            contract_update["nextDeliveryAt"] = next_at
            contract_update["generatedScheduleKeys"] = list(set((contract.get("generatedScheduleKeys") or []) + [schedule_key]))
        await contract_repo.update({"_id": oid}, contract_update)

    # Notify the business with the actual resolution state; an approved partial
    # contribution must not be described as a fresh unresolved shortage.
    try:
        shortage_kg = max(
            0,
            requested - (order_quantity if has_partial_approval else min(available, packed)),
        )
        farmer_name = contract.get("farmerName") or "Your farmer"
        product_name = contract.get("cropName") or "produce"
        if status == "confirmed":
            title = "Recurring supply update: full supply confirmed"
            message = f"{farmer_name} confirmed {packed:g} kg of {product_name} for {schedule_key} (required {requested:g} kg)."
        elif status == "partial_approved":
            title = "Recurring supply update: approved partial quantity confirmed" if ready_for_order else "Recurring supply update: approved partial supply awaiting readiness"
            message = f"{farmer_name} reports {available:g} kg available and {packed:g} kg packed for {schedule_key}. The approved original contribution is {order_quantity:g} kg; {shortage_kg:g} kg remains outside this original farmer order."
            if created_order_id:
                message += f" Original order {created_order_id} is ready for farm pickup."
        elif status == "replacement_assigned":
            title = "Recurring supply update: original contribution confirmed" if ready_for_order else "Recurring supply update: original contribution awaiting readiness"
            message = f"{farmer_name} reports {available:g} kg available and {packed:g} kg packed for {schedule_key}. The original farmer contribution is {order_quantity:g} kg; the contract tracks the remaining {shortage_kg:g} kg in a separate replacement order."
            if created_order_id:
                message += f" Original order {created_order_id} is ready for farm pickup."
        else:
            title = "Recurring supply update: shortage reported"
            message = f"{farmer_name} reports {shortage_kg:g} kg shortage for {product_name} on {schedule_key}. Available: {available:g} kg; packed: {packed:g} kg. Please review the contract."
        await NotificationService.create_in_app_notification(
            str(contract.get("businessUserId")),
            NotificationType.PROMOTION,
            title,
            message,
            {"type": "b2b_recurring_delivery", "contractId": str(oid), "scheduledDate": schedule_key, "status": status, "warehouseOrderId": created_order_id},
            NotificationPriority.HIGH if status == "shortage" else NotificationPriority.MEDIUM,
        )
    except Exception as exc:
        logger.warning("Recurring supply business notification failed for contract %s: %s", oid, exc)
    return {
        "success": True,
        "data": {"contractId": str(oid), "scheduledDeliveryDate": schedule_key,
                 "requestedQuantityKg": requested, "availableQuantityKg": available,
                 "packedQuantityKg": packed, "readyForPickup": ready_for_order,
                 "status": status, "warehouseOrderId": created_order_id,
                 "approvedQuantityKg": order_quantity if has_partial_approval else None,
                 "shortageKg": max(0, round(requested - (order_quantity if has_partial_approval else min(available, packed)), 2))},
        "message": (
            f"Stock confirmed for {schedule_key}. B2B warehouse order {created_order_id} is ready for farm pickup."
            if ready_for_order and created_order_id and status in ("confirmed", "partial_approved", "replacement_assigned") else
            f"The approved quantity ({order_quantity:g} kg) is recorded for {schedule_key}. Mark it ready once the approved amount is packed; the normal warehouse order has not been created yet."
            if has_partial_approval and status in ("partial_approved", "replacement_assigned") else
            "Stock and packing confirmed. The warehouse order will be available after the scheduled delivery enters the planning window."
            if status == "confirmed" else
            "A stock or packing shortage was recorded. No full-quantity pickup will be scheduled until the business approves a resolution."
        ),
    }


@router.get("/contracts/{contract_id}/replacement-offers")
async def list_contract_replacement_offers(
    contract_id: str,
    scheduledDate: Optional[str] = Query(None),
    replacementMode: Optional[str] = Query("shortage"),
    current_user: dict = Depends(get_current_user),
):
    """List same-RFQ replacement quotes with live stock and shortage eligibility."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only the business buyer can source replacement farmers")
    try:
        oid = ObjectId(contract_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Supply contract not found")
    contract = await contract_repo.find_one({"_id": oid, "businessUserId": ObjectId(current_user["_id"]), "deletedAt": None})
    if not contract:
        raise HTTPException(status_code=404, detail="Supply contract not found")

    next_at = contract.get("nextDeliveryAt")
    if isinstance(next_at, str):
        try:
            next_at = datetime.fromisoformat(next_at.replace("Z", "+00:00")).replace(tzinfo=None)
        except Exception:
            next_at = None
    schedule_key = (scheduledDate or contract.get("latestDeliveryDate") or (
        next_at.strftime("%Y-%m-%d") if isinstance(next_at, datetime) else ""
    )).strip()
    if not schedule_key:
        raise HTTPException(status_code=409, detail="No scheduled delivery date is available for this shortage")
    try:
        datetime.strptime(schedule_key, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="scheduledDate must use YYYY-MM-DD")

    confirmations = contract.get("deliveryConfirmations") or {}
    confirmation = confirmations.get(schedule_key) if isinstance(confirmations, dict) else None
    if not confirmation or confirmation.get("status") not in ("shortage", "backup_required", "partial_approved"):
        raise HTTPException(status_code=409, detail=f"No unresolved stock shortage exists for scheduled delivery {schedule_key}")

    requested = float(confirmation.get("requestedQuantityKg") or contract.get("quantityPerDeliveryKg") or contract.get("quantityPerMonthKg") or 0)
    available_original = float(confirmation.get("availableQuantityKg") or 0)
    packed_original = float(confirmation.get("packedQuantityKg") or 0)
    approved_ceiling = (
        float(confirmation.get("approvedQuantityKg"))
        if confirmation.get("approvedQuantityKg") is not None
        else min(available_original, packed_original)
    )
    approved_original = min(approved_ceiling, available_original, packed_original)
    mode = str(replacementMode or "shortage").strip().lower()
    if mode not in ("shortage", "full"):
        raise HTTPException(status_code=400, detail="replacementMode must be 'shortage' or 'full'")
    shortage_kg = round(requested if mode == "full" else max(0.0, requested - approved_original), 2)
    if shortage_kg <= 0:
        raise HTTPException(status_code=409, detail="There is no remaining shortage to source")

    accepted_offer = None
    accepted_offer_id = contract.get("offerId")
    if accepted_offer_id:
        accepted_offer = await offer_repo.find_one({"_id": accepted_offer_id, "deletedAt": None})
    benchmark_rate = float((accepted_offer or {}).get("pricePerKg") or contract.get("pricePerKg") or 0)
    benchmark_quantity = float(
        (accepted_offer or {}).get("availableQuantityKg")
        or (accepted_offer or {}).get("minOrderKg")
        or requested
    )
    if not contract.get("rfqId"):
        return {"success": True, "data": {
            "offers": [], "scheduledDate": schedule_key, "requestedQuantityKg": requested,
            "shortageKg": shortage_kg, "replacementMode": mode, "benchmarkPricePerKg": benchmark_rate,
            "benchmarkQuantityKg": benchmark_quantity,
        }}

    source_rfq = await rfq_repo.find_one({
        "_id": contract["rfqId"],
        "businessUserId": ObjectId(current_user["_id"]),
        "deletedAt": None,
    })
    if not source_rfq:
        raise HTTPException(status_code=404, detail="The originating RFQ for this contract could not be found")

    # Awarding an RFQ commonly marks losing bids as declined. Those quotes
    # remain valid historical offers for replacement sourcing on the SAME RFQ,
    # for one-off and recurring procurement. Never reuse accepted quotes.
    can_reuse_award_declined_quotes = (
        str(source_rfq.get("status") or "").lower() == str(RFQ_AWARDED).lower()
    )
    offers = await offer_repo.find_many({"rfqId": contract["rfqId"], "deletedAt": None}, limit=500) or []
    result = []
    for offer in offers:
        farmer_id = str(offer.get("farmerId") or "")
        offer_status = str(offer.get("status") or "submitted").strip().lower()
        if not farmer_id or farmer_id == str(contract.get("farmerId")):
            continue
        if offer_status not in (OFFER_PENDING, "submitted") and not (
            offer_status == OFFER_DECLINED and can_reuse_award_declined_quotes
        ):
            continue
        live_available = await _live_offer_available_quantity(offer, str(contract.get("cropName") or offer.get("productName") or ""))
        quoted_quantity = float(offer.get("availableQuantityKg") or offer.get("minOrderKg") or 0)
        enough_stock = live_available + 1e-6 >= shortage_kg
        quote_covers_shortage = quoted_quantity + 1e-6 >= shortage_kg
        eligible = enough_stock and quote_covers_shortage
        farmer_doc = await farmer_repository.find_one({"userId": farmer_id})
        if not farmer_doc and ObjectId.is_valid(farmer_id):
            farmer_doc = await farmer_repository.find_one({"userId": ObjectId(farmer_id)})
        assignable_quantity = min(quoted_quantity, live_available)
        if not enough_stock:
            reason = f"Live stock is {live_available:g} kg; {shortage_kg:g} kg is required."
        elif not quote_covers_shortage:
            reason = f"This quote covers only {quoted_quantity:g} kg; a new or updated quote is needed for {shortage_kg:g} kg."
        else:
            reason = None
        result.append({
            "id": str(offer.get("_id")),
            "farmerId": farmer_id,
            "farmerName": offer.get("farmerName") or offer.get("farmName") or (farmer_doc or {}).get("farmName") or (farmer_doc or {}).get("name") or "Replacement farmer",
            "productName": offer.get("productName") or contract.get("cropName"),
            "quotedQuantityKg": quoted_quantity,
            "availableQuantityKg": live_available,
            "liveAvailableQuantityKg": live_available,
            "assignableQuantityKg": round(max(0.0, assignable_quantity), 2),
            "shortageQuantityKg": shortage_kg,
            "eligible": eligible,
            "ineligibleReason": reason,
            "pricePerKg": float(offer.get("pricePerKg") or 0),
            "status": offer_status,
            "quoteType": "previously_submitted" if offer_status == OFFER_DECLINED else "current",
            "stockCheckedAt": datetime.utcnow().isoformat() + "Z",
        })
    # Eligible suppliers appear first irrespective of sort mode; the UI ranks
    # eligible candidates against the accepted quote's price and quantity.
    result.sort(key=lambda row: (not row["eligible"], row["pricePerKg"], -row["availableQuantityKg"], row["farmerName"].casefold()))
    return {"success": True, "data": {
        "offers": result,
        "scheduledDate": schedule_key,
        "requestedQuantityKg": requested,
        "shortageKg": shortage_kg,
        "replacementMode": mode,
        "benchmarkPricePerKg": benchmark_rate,
        "benchmarkQuantityKg": benchmark_quantity,
        "rfqId": str(source_rfq["_id"]),
        "rfqNumber": source_rfq.get("rfqNumber"),
        "replacementSourcingOpen": bool(source_rfq.get("replacementSourcingOpen")),
        "stockCheckedAt": datetime.utcnow().isoformat() + "Z",
    }}


class ReplacementSourcingRequest(BaseModel):
    scheduledDate: str


@router.post("/contracts/{contract_id}/replacement-sourcing")
async def request_replacement_sourcing(
    contract_id: str,
    data: ReplacementSourcingRequest,
    current_user: dict = Depends(get_current_user),
):
    """Open the originating awarded recurring RFQ for replacement-only quotes."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only the business buyer can request replacement quotes")
    if not ObjectId.is_valid(contract_id):
        raise HTTPException(status_code=404, detail="Supply contract not found")
    contract_id_obj = ObjectId(contract_id)
    contract = await contract_repo.find_one({
        "_id": contract_id_obj,
        "businessUserId": ObjectId(current_user["_id"]),
        "deletedAt": None,
    })
    if not contract or contract.get("status") != "active":
        raise HTTPException(status_code=404, detail="Active supply contract not found")

    try:
        scheduled_day = datetime.strptime(data.scheduledDate, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="scheduledDate must use YYYY-MM-DD")
    schedule_key = scheduled_day.strftime("%Y-%m-%d")
    confirmation = (contract.get("deliveryConfirmations") or {}).get(schedule_key)
    if not confirmation or str(confirmation.get("status") or "").lower() not in ("shortage", "backup_required", "partial_approved"):
        raise HTTPException(status_code=409, detail=f"No unresolved shortage exists for {schedule_key}")

    rfq_id = contract.get("rfqId")
    if not rfq_id:
        raise HTTPException(status_code=409, detail="This supply contract has no originating RFQ")
    source_rfq = await rfq_repo.find_one({
        "_id": rfq_id,
        "businessUserId": ObjectId(current_user["_id"]),
        "deletedAt": None,
    })
    if not source_rfq or not source_rfq.get("recurring"):
        raise HTTPException(status_code=409, detail="Replacement sourcing is only available for the originating recurring RFQ")
    if str(source_rfq.get("status") or "").lower() != str(RFQ_AWARDED).lower():
        raise HTTPException(status_code=409, detail="The originating RFQ is no longer in the awarded state")

    db = MongoDB.db
    if db is None:
        raise HTTPException(status_code=503, detail="Database is not ready")
    existing_replacement = await db["b2b_orders"].find_one({
        "contractId": contract_id_obj,
        "scheduledDeliveryDate": schedule_key,
        "replacementForFarmerId": contract.get("farmerId"),
        "status": {"$ne": ORDER_CANCELLED},
        "deletedAt": None,
    })
    if existing_replacement:
        raise HTTPException(status_code=409, detail="A replacement order already exists for this delivery; refresh the contract status")

    already_open = bool(source_rfq.get("replacementSourcingOpen"))
    open_contract_id = str(source_rfq.get("replacementSourcingContractId") or "")
    open_schedule_date = str(source_rfq.get("replacementSourcingScheduledDate") or "")
    if already_open and (open_contract_id != str(contract_id_obj) or open_schedule_date != schedule_key):
        raise HTTPException(
            status_code=409,
            detail=f"Replacement sourcing is already open for {open_schedule_date or 'another delivery'} on this RFQ. Resolve that request before opening another.",
        )
    if already_open and open_contract_id == str(contract_id_obj) and open_schedule_date == schedule_key:
        return {"success": True, "data": {
            "rfqId": str(rfq_id),
            "rfqNumber": source_rfq.get("rfqNumber"),
            "scheduledDate": schedule_key,
            "notifiedFarmers": 0,
            "replacementSourcingOpen": True,
            "alreadyOpen": True,
        }, "message": "Replacement sourcing is already open for this delivery. Use the same RFQ to review new and previously submitted quotes."}

    now = datetime.utcnow()
    await rfq_repo.update({"_id": rfq_id}, {
        "replacementSourcingOpen": True,
        "replacementSourcingContractId": contract_id_obj,
        "replacementSourcingScheduledDate": schedule_key,
        "replacementSourcingOpenedAt": now,
        "replacementSourcingRequestedBy": ObjectId(current_user["_id"]),
        "updatedAt": now,
    })

    notified = 0
    farmer_profiles = await farmer_profile_repo.find_many({"deletedAt": None}, limit=500) or []
    for farmer_profile in farmer_profiles:
        farmer_user_id = str(farmer_profile.get("userId") or "")
        if not farmer_user_id or farmer_user_id == str(contract.get("farmerId")):
            continue
        farmer_doc = await farmer_repository.get_by_user_id(farmer_user_id)
        if not farmer_doc and ObjectId.is_valid(farmer_user_id):
            farmer_doc = await farmer_repository.find_one({"userId": ObjectId(farmer_user_id)})
        # Missing profile/location fields should not crash the whole sourcing
        # request; the visibility helper is deliberately permissive when location
        # data cannot prove that a farmer is outside the RFQ's target area.
        farmer_context = farmer_doc or {}
        distance = _distance_km(farmer_context, source_rfq)
        if not _visibility_match(source_rfq, farmer_context, distance):
            continue
        try:
            await NotificationService.create_in_app_notification(
                farmer_user_id,
                NotificationType.PROMOTION,
                "Replacement produce quote requested",
                f"A business needs replacement supply of {source_rfq.get('productName')} for delivery on {schedule_key}. Submit or update your quote on RFQ {source_rfq.get('rfqNumber') or str(rfq_id)[-6:]}.",
                {
                    "rfqId": str(rfq_id),
                    "contractId": str(contract_id_obj),
                    "scheduledDate": schedule_key,
                    "type": "b2b_replacement_sourcing",
                    "url": "/farmer/b2b/rfqs",
                },
                NotificationPriority.HIGH,
                mandatory=True,
            )
            notified += 1
        except Exception as exc:
            logger.warning("Replacement sourcing notification failed for farmer %s: %s", farmer_user_id, exc)

    return {"success": True, "data": {
        "rfqId": str(rfq_id),
        "rfqNumber": source_rfq.get("rfqNumber"),
        "scheduledDate": schedule_key,
        "notifiedFarmers": notified,
        "replacementSourcingOpen": True,
    }, "message": f"Replacement quote request opened on the original RFQ. {notified} eligible farmer(s) were notified."}


@router.post("/contracts/{contract_id}/delivery-resolution")
async def resolve_contract_delivery_shortage(
    contract_id: str,
    data: DeliveryShortageResolution,
    current_user: dict = Depends(get_current_user),
):
    """Business approves a partial delivery, reschedule, or marks backup sourcing as required."""
    if current_user.get("role") != "business":
        raise HTTPException(status_code=403, detail="Only the business buyer can resolve a delivery shortage")
    try:
        oid = ObjectId(contract_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Supply contract not found")
    contract = await contract_repo.find_one({"_id": oid, "deletedAt": None})
    if not contract or str(contract.get("businessUserId")) != str(current_user["_id"]):
        raise HTTPException(status_code=404, detail="Supply contract not found")
    next_at = contract.get("nextDeliveryAt")
    if isinstance(next_at, str):
        try:
            next_at = datetime.fromisoformat(next_at.replace("Z", "+00:00")).replace(tzinfo=None)
        except Exception:
            raise HTTPException(status_code=409, detail="Contract has an invalid next delivery date")
    if not isinstance(next_at, datetime):
        raise HTTPException(status_code=409, detail="Contract has no valid next delivery date")
    schedule_key = (data.scheduledDate or next_at.strftime("%Y-%m-%d")).strip()
    try:
        datetime.strptime(schedule_key, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="scheduledDate must use YYYY-MM-DD")
    confirmations = dict(contract.get("deliveryConfirmations") or {})
    confirmation = confirmations.get(schedule_key)
    if not confirmation or confirmation.get("status") not in ("shortage", "backup_required", "partial_approved"):
        raise HTTPException(status_code=409, detail=f"No unresolved shortage exists for scheduled delivery {schedule_key}")
    action = data.action.strip().lower()
    now = datetime.utcnow()
    if action == "partial":
        quantity = float(data.approvedQuantityKg or 0)
        available = float(confirmation.get("availableQuantityKg") or 0)
        requested_quantity = float(confirmation.get("requestedQuantityKg") or contract.get("quantityPerDeliveryKg") or 0)
        if quantity <= 0 or quantity > available or quantity > requested_quantity:
            raise HTTPException(status_code=400, detail="Approved partial quantity must be greater than zero and no more than the reported available stock or contracted quantity")
        confirmation.update({"status": "partial_approved", "approvedQuantityKg": quantity,
                             # A business approval is not itself a farmer pickup-ready confirmation.
                             "readyForPickup": bool(
                                 confirmation.get("readyForPickup")
                                 and float(confirmation.get("availableQuantityKg") or 0) >= quantity
                                 and float(confirmation.get("packedQuantityKg") or 0) >= quantity
                             ),
                             "resolution": "partial", "resolutionNotes": data.notes, "resolvedAt": now})
        confirmations[schedule_key] = confirmation
        await contract_repo.update({"_id": oid}, {"deliveryConfirmations": confirmations,
            "latestDeliveryStatus": "partial_approved", "latestDeliveryDate": schedule_key, "updatedAt": now})
        try:
            await NotificationService.create_in_app_notification(
                str(contract.get("farmerId")), NotificationType.PROMOTION,
                "Business approved partial recurring supply",
                f"The business approved {quantity:g} kg for {schedule_key}. Review the updated pickup quantity.",
                {"type": "b2b_recurring_delivery", "contractId": str(oid), "scheduledDate": schedule_key, "status": "partial_approved"},
                NotificationPriority.HIGH,
            )
        except Exception as exc:
            logger.warning("Recurring supply farmer notification failed for contract %s: %s", oid, exc)
        return {"success": True, "data": {"status": "partial_approved", "scheduledDeliveryDate": schedule_key,
            "approvedQuantityKg": quantity}, "message": "Partial delivery approved. The farmer must confirm that the approved quantity is packed and ready before the B2B order is created."}
    if action == "reschedule":
        new_date = data.newDeliveryDate
        if not new_date:
            raise HTTPException(status_code=400, detail="newDeliveryDate is required for rescheduling")
        new_date = new_date.replace(tzinfo=None)
        if new_date.date() <= datetime.utcnow().date():
            raise HTTPException(status_code=400, detail="Choose a future delivery date")
        new_schedule_key = new_date.strftime("%Y-%m-%d")
        if new_schedule_key == schedule_key:
            raise HTTPException(status_code=400, detail="Choose a different date for the rescheduled delivery")
        existing_target = confirmations.get(new_schedule_key)
        if existing_target:
            raise HTTPException(status_code=409, detail=f"A delivery occurrence is already recorded for {new_schedule_key}. Choose another date.")

        requested_quantity = float(confirmation.get("requestedQuantityKg") or contract.get("quantityPerDeliveryKg") or contract.get("quantityPerMonthKg") or 0)
        confirmation.update({"status": "rescheduled", "resolution": "reschedule",
                             "resolutionNotes": data.notes, "resolvedAt": now, "rescheduledTo": new_date})
        confirmations[schedule_key] = confirmation
        # Preserve the recurring series: mark this occurrence rescheduled and advance
        # its regular cursor once. The rescheduled occurrence is stored separately.
        resume_next_at = next_at
        if next_at.strftime("%Y-%m-%d") == schedule_key:
            frequency = str(contract.get("frequency") or "monthly").lower()
            interval = max(1, int(contract.get("recurrenceInterval") or 1))
            if frequency == "daily":
                resume_next_at = next_at + timedelta(days=interval)
            elif frequency == "weekly":
                resume_next_at = next_at + timedelta(weeks=interval)
            else:
                import calendar
                month = next_at.month - 1 + interval
                year = next_at.year + month // 12
                month = month % 12 + 1
                resume_next_at = next_at.replace(year=year, month=month, day=min(next_at.day, calendar.monthrange(year, month)[1]))
        # Delivery confirmations are keyed by calendar date, so a rescheduled
        # occurrence cannot collide with any future occurrence in the recurring
        # series (not just the immediately following date).
        regular_candidate = resume_next_at
        recurrence_frequency = str(contract.get("frequency") or "monthly").lower()
        recurrence_interval = max(1, int(contract.get("recurrenceInterval") or 1))
        for _ in range(5000):
            if regular_candidate.date() == new_date.date():
                raise HTTPException(
                    status_code=409,
                    detail="The selected date is already part of the regular recurring schedule. Choose a different date.",
                )
            if regular_candidate.date() > new_date.date():
                break
            if recurrence_frequency == "daily":
                regular_candidate = regular_candidate + timedelta(days=recurrence_interval)
            elif recurrence_frequency == "weekly":
                regular_candidate = regular_candidate + timedelta(weeks=recurrence_interval)
            else:
                import calendar
                month = regular_candidate.month - 1 + recurrence_interval
                year = regular_candidate.year + month // 12
                month = month % 12 + 1
                regular_candidate = regular_candidate.replace(
                    year=year,
                    month=month,
                    day=min(regular_candidate.day, calendar.monthrange(year, month)[1]),
                )

        confirmations[new_schedule_key] = {
            "scheduledDate": new_schedule_key,
            "requestedQuantityKg": requested_quantity,
            "availableQuantityKg": 0.0,
            "packedQuantityKg": 0.0,
            "readyForPickup": False,
            "status": "awaiting_confirmation",
            "notes": None,
            "isRescheduledOccurrence": True,
            "rescheduledFromDate": schedule_key,
            "createdAt": now,
            "updatedAt": now,
        }
        await contract_repo.update({"_id": oid}, {
            "deliveryConfirmations": confirmations,
            "nextDeliveryAt": resume_next_at,
            "latestDeliveryStatus": "rescheduled",
            "latestDeliveryDate": schedule_key,
            "updatedAt": now,
        })
        try:
            await NotificationService.create_in_app_notification(
                str(contract.get("farmerId")), NotificationType.PROMOTION,
                "Recurring supply delivery rescheduled",
                f"The business rescheduled the delivery originally planned for {schedule_key} to {new_schedule_key}. Confirm stock and packing for the new date in your supply contracts.",
                {"type": "b2b_recurring_delivery", "contractId": str(oid), "scheduledDate": new_schedule_key, "originalScheduledDate": schedule_key, "status": "awaiting_confirmation"},
                NotificationPriority.HIGH,
            )
        except Exception as exc:
            logger.warning("Recurring supply farmer notification failed for contract %s: %s", oid, exc)
        return {"success": True, "data": {"status": "rescheduled", "rescheduledDeliveryDate": new_schedule_key,
            "nextDeliveryAt": resume_next_at.isoformat()},
            "message": f"Delivery moved to {new_schedule_key}. The farmer must confirm stock and packing for that occurrence."}
    if action == "assign_replacement":
        if not data.replacementOfferId:
            raise HTTPException(status_code=400, detail="Choose an eligible replacement farmer quote")
        try:
            replacement_offer_id = ObjectId(data.replacementOfferId)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid replacement quote")
        rfq_id = contract.get("rfqId")
        if not rfq_id:
            raise HTTPException(status_code=409, detail="This contract has no originating recurring RFQ for replacement sourcing")
        replacement_offer = await offer_repo.find_one({"_id": replacement_offer_id, "rfqId": rfq_id, "deletedAt": None})
        if not replacement_offer:
            raise HTTPException(status_code=404, detail="Replacement quote not found for this recurring RFQ")
        source_rfq_for_assignment = await rfq_repo.find_one({
            "_id": rfq_id,
            "businessUserId": ObjectId(current_user["_id"]),
            "deletedAt": None,
        })
        replacement_offer_status = str(replacement_offer.get("status") or "submitted").strip().lower()
        can_assign_award_declined_quote = bool(
            source_rfq_for_assignment
            and source_rfq_for_assignment.get("recurring")
            and str(source_rfq_for_assignment.get("status") or "").lower() == str(RFQ_AWARDED).lower()
            and replacement_offer_status == OFFER_DECLINED
        )
        replacement_farmer_id = str(replacement_offer.get("farmerId") or "")
        if not replacement_farmer_id or replacement_farmer_id == str(contract.get("farmerId")):
            raise HTTPException(status_code=400, detail="Replacement must be a different registered farmer")
        if replacement_offer_status not in (OFFER_PENDING, "submitted") and not can_assign_award_declined_quote:
            raise HTTPException(status_code=409, detail="This replacement quote is no longer eligible. Refresh the quote list.")
        requested = float(confirmation.get("requestedQuantityKg") or contract.get("quantityPerDeliveryKg") or 0)
        available = float(confirmation.get("availableQuantityKg") or 0)
        packed = float(confirmation.get("packedQuantityKg") or 0)
        replacement_mode = str(data.replacementMode or "shortage").strip().lower()
        if replacement_mode not in ("shortage", "full"):
            raise HTTPException(status_code=400, detail="replacementMode must be 'shortage' or 'full'")
        approved_ceiling = (
            float(confirmation.get("approvedQuantityKg"))
            if confirmation.get("approvedQuantityKg") is not None
            else min(available, packed)
        )
        original_approved = 0.0 if replacement_mode == "full" else min(approved_ceiling, available, packed)
        missing = requested if replacement_mode == "full" else max(0.0, requested - original_approved)
        if missing <= 0:
            raise HTTPException(status_code=409, detail="There is no remaining shortage to source")
        # Recheck stock at assignment time. Quote quantities are snapshots and
        # may have changed since the business opened the replacement list.
        quoted_available = float(replacement_offer.get("availableQuantityKg") or replacement_offer.get("minOrderKg") or 0)
        if quoted_available + 1e-6 < missing:
            raise HTTPException(
                status_code=409,
                detail=f"The selected quote covers only {quoted_available:g} kg; {missing:g} kg is required. Choose a larger quote.",
            )
        replacement_available = await _live_offer_available_quantity(
            replacement_offer,
            str(contract.get("cropName") or replacement_offer.get("productName") or ""),
        )
        if replacement_available + 1e-6 < missing:
            raise HTTPException(
                status_code=409,
                detail=f"Live stock changed: {replacement_offer.get('farmerName') or 'Replacement farmer'} now has {replacement_available:g} kg available; {missing:g} kg is required. Refresh the list and choose another eligible quote.",
            )
        rfq = await rfq_repo.find_one({"_id": rfq_id, "deletedAt": None})
        if not rfq:
            raise HTTPException(status_code=409, detail="Original recurring RFQ is unavailable")
        occurrence_rfq = dict(rfq)
        occurrence_rfq.update({
            "requiredDate": schedule_key,
            "deliveryDeadline": schedule_key,
            "deliveryTimeSlot": contract.get("deliveryTimeSlot") or rfq.get("deliveryTimeSlot"),
        })
        replacement_order = await _build_order(occurrence_rfq, replacement_offer, missing, None)
        db = MongoDB.db
        if db is None:
            raise HTTPException(status_code=503, detail="Database is not ready")
        existing_replacement = await db["b2b_orders"].find_one({
            "contractId": oid, "scheduledDeliveryDate": schedule_key,
            "replacementForFarmerId": contract.get("farmerId"),
            "status": {"$ne": ORDER_CANCELLED},
            "deletedAt": None,
        })
        if existing_replacement:
            raise HTTPException(status_code=409, detail="A replacement order already exists for this scheduled delivery")
        replacement_order.update({
            "contractId": oid, "contractNumber": contract.get("contractNumber"),
            "scheduledDeliveryDate": schedule_key, "replacementForFarmerId": contract.get("farmerId"),
            "replacementForShortageKg": missing, "isReplacementSupply": True,
            "farmerId": replacement_offer.get("farmerId"), "businessUserId": contract.get("businessUserId"),
            "productName": contract.get("cropName") or replacement_order.get("productName"),
            "quantityKg": missing, "status": ORDER_CONFIRMED,
            "statusHistory": [{
                "status": ORDER_CONFIRMED,
                "previousStatus": None,
                "action": "replacement_order_created",
                "actorRole": "business",
                "actorId": str(current_user.get("_id") or ""),
                "details": f"Replacement supply order created for {missing:g} kg. Farmer preparation and quality checks are pending.",
                "timestamp": now,
            }],
            "packedQuantityKg": 0, "qualityCheck": "pending",
            "requiredDate": replacement_order.get("requiredDate"),
            # Preserve route-derived preparation/pickup/transfer dates and the
            # slot-adjusted delivery deadline from _build_order for this date.
            "farmerPrepareBy": replacement_order.get("farmerPrepareBy"),
            "pickupDate": replacement_order.get("pickupDate"),
            "transferDispatchDate": replacement_order.get("transferDispatchDate"),
            "deliveryDeadline": replacement_order.get("deliveryDeadline"),
            "deliveryTimeSlot": contract.get("deliveryTimeSlot") or replacement_order.get("deliveryTimeSlot"),
            "pickupWindowStart": replacement_order.get("pickupWindowStart") or "18:00",
            "pickupWindowEnd": replacement_order.get("pickupWindowEnd") or "23:59",
            "createdAt": now, "updatedAt": now, "deletedAt": None,
        })
        inserted = await db["b2b_orders"].insert_one(replacement_order)
        # Claim this quote so it cannot also be accepted as a second purchase
        # after its stock has been committed to the replacement order.
        quote_claim = await offer_repo.collection.update_one(
            {"_id": replacement_offer_id, "status": replacement_offer_status, "deletedAt": None},
            {"$set": {
                "status": OFFER_ACCEPTED,
                "acceptedQuantityKg": missing,
                "acceptedAt": now,
                "updatedAt": now,
                "replacementForContractId": oid,
                "replacementScheduledDate": schedule_key,
            }},
        )
        if quote_claim.modified_count != 1:
            await db["b2b_orders"].delete_one({"_id": inserted.inserted_id})
            raise HTTPException(
                status_code=409,
                detail="This replacement quote was accepted or changed by another request. Refresh the live stock and quote list.",
            )
        cancelled_original_order_id = None
        if replacement_mode == "full":
            # Full replacement means the original farmer must not also deliver
            # the same occurrence. Cancel any original order already created and
            # remove its unassigned pickup route from the claimable queue.
            original_order = await db["b2b_orders"].find_one({
                "contractId": oid,
                "scheduledDeliveryDate": schedule_key,
                "farmerId": contract.get("farmerId"),
                "isReplacementSupply": {"$ne": True},
                "deletedAt": None,
                "status": {"$ne": ORDER_CANCELLED},
            })
            if original_order:
                cancelled_original_order_id = str(original_order.get("_id"))
                _ensure_b2b_order_activity_history(original_order)
                history = list(original_order.get("statusHistory") or [])
                history.append({
                    "status": ORDER_CANCELLED,
                    "previousStatus": original_order.get("status"),
                    "actorRole": "business",
                    "actorId": str(current_user["_id"]),
                    "details": f"Reassigned in full to replacement farmer for scheduled delivery {schedule_key}; do not deliver.",
                    "timestamp": now,
                })
                await db["b2b_orders"].update_one(
                    {"_id": original_order["_id"]},
                    {"$set": {
                        "status": ORDER_CANCELLED,
                        "cancelledAt": now,
                        "cancelReason": "Full replacement farmer assignment",
                        "replacementFulfilledByOther": True,
                        "replacementOrderId": str(inserted.inserted_id),
                        "updatedAt": now,
                        "statusHistory": history,
                    }},
                )
                try:
                    await db["warehouse_pickup_routes"].update_many(
                        {"b2bOrderId": str(original_order["_id"]), "deletedAt": None},
                        {"$set": {"status": "cancelled", "updatedAt": now, "cancelReason": "Order fully reassigned to replacement farmer"}},
                    )
                except Exception as exc:
                    logger.warning("Could not close original pickup route %s after full replacement: %s", original_order.get("orderNumber"), exc)
            confirmation.update({
                "status": "replacement_assigned",
                "approvedQuantityKg": 0.0,
                "readyForPickup": False,
                "resolution": "replacement_supplier_full",
                "originalOrderCancelledId": cancelled_original_order_id,
            })
        else:
            confirmation.update({
                "status": "replacement_assigned", "approvedQuantityKg": original_approved,
                # For a shortage-only replacement, the original farmer keeps
                # their approved share and can prepare it independently.
                "readyForPickup": bool(
                    confirmation.get("readyForPickup")
                    and original_approved > 0
                    and available >= original_approved
                    and packed >= original_approved
                ),
                "resolution": "replacement_supplier",
            })
        confirmation.update({
            "resolutionNotes": data.notes, "replacementOfferId": str(replacement_offer_id),
            "replacementFarmerId": replacement_farmer_id, "replacementOrderId": str(inserted.inserted_id),
            "replacementQuantityKg": missing, "resolvedAt": now,
        })
        confirmations[schedule_key] = confirmation
        contract_update = {
            "deliveryConfirmations": confirmations,
            "latestDeliveryStatus": "replacement_assigned",
            "latestDeliveryDate": schedule_key,
            "updatedAt": now,
        }
        if original_approved <= 0 and isinstance(next_at, datetime) and next_at.strftime("%Y-%m-%d") == schedule_key:
            frequency = str(contract.get("frequency") or "monthly").lower()
            interval = max(1, int(contract.get("recurrenceInterval") or 1))
            if frequency == "daily":
                next_at = next_at + timedelta(days=interval)
            elif frequency == "weekly":
                next_at = next_at + timedelta(weeks=interval)
            else:
                import calendar
                month = next_at.month - 1 + interval
                year = next_at.year + month // 12
                month = month % 12 + 1
                next_at = next_at.replace(year=year, month=month, day=min(next_at.day, calendar.monthrange(year, month)[1]))
            contract_update["nextDeliveryAt"] = next_at
            contract_update["generatedScheduleKeys"] = list(set((contract.get("generatedScheduleKeys") or []) + [schedule_key]))
        await contract_repo.update({"_id": oid}, contract_update)
        # Stop exposing the RFQ to new replacement quote submissions after an
        # eligible replacement has been assigned for this schedule.
        await rfq_repo.update({"_id": rfq_id}, {
            "replacementSourcingOpen": False,
            "replacementSourcingResolvedAt": now,
            "updatedAt": now,
        })
        try:
            await NotificationService.create_in_app_notification(
                str(contract.get("businessUserId")), NotificationType.PROMOTION,
                "Replacement supplier assigned",
                f"A replacement farmer was assigned {missing:g} kg for {contract.get('cropName') or 'produce'} on {schedule_key}.",
                {"type": "b2b_recurring_delivery", "contractId": str(oid), "scheduledDate": schedule_key, "replacementOrderId": str(inserted.inserted_id)},
                NotificationPriority.HIGH,
            )
        except Exception as exc:
            logger.warning("Replacement supplier business notification failed for contract %s: %s", oid, exc)
        try:
            await NotificationService.create_in_app_notification(
                replacement_farmer_id,
                NotificationType.ORDER,
                "Replacement B2B supply assigned to you",
                f"You were selected to supply {missing:g} kg of {contract.get('cropName') or 'produce'} for delivery on {schedule_key}. Open your B2B orders to prepare, pack, and complete quality checks before pickup.",
                {"type": "b2b", "orderId": str(inserted.inserted_id), "contractId": str(oid), "scheduledDeliveryDate": schedule_key, "status": ORDER_CONFIRMED},
                NotificationPriority.HIGH,
            )
        except Exception as exc:
            logger.warning("Replacement farmer notification failed for order %s: %s", inserted.inserted_id, exc)
        if replacement_mode == "full":
            try:
                await NotificationService.create_in_app_notification(
                    str(contract.get("farmerId")),
                    NotificationType.ORDER,
                    "Do not deliver — this occurrence was reassigned",
                    f"The business assigned the full {requested:g} kg of {contract.get('cropName') or 'produce'} for {schedule_key} to another farmer. Do not pack, hand over, or deliver this scheduled occurrence. Your original order was cancelled if it had already been created. This change applies only to this delivery date; future contract deliveries remain unchanged.",
                    {"type": "b2b_recurring_delivery", "contractId": str(oid), "scheduledDate": schedule_key, "status": "replacement_assigned_full", "replacementOrderId": str(inserted.inserted_id)},
                    NotificationPriority.HIGH,
                )
            except Exception as exc:
                logger.warning("Original farmer full-replacement notification failed for contract %s: %s", oid, exc)
        return {"success": True, "data": {"status": "replacement_assigned", "mode": replacement_mode, "scheduledDeliveryDate": schedule_key,
            "replacementOrderId": str(inserted.inserted_id), "replacementQuantityKg": missing,
            "originalFarmerQuantityKg": original_approved, "originalOrderCancelledId": cancelled_original_order_id},
            "message": (
                f"Full replacement assigned for {missing:g} kg. The original farmer was notified not to deliver this occurrence."
                if replacement_mode == "full" else
                f"Replacement order created for the {missing:g} kg shortage. The original farmer can still deliver the approved {original_approved:g} kg share."
            )}
    if action == "backup_required":
        confirmation.update({"status": "backup_required", "resolution": "backup_required",
                             "resolutionNotes": data.notes, "resolvedAt": now})
        confirmations[schedule_key] = confirmation
        await contract_repo.update({"_id": oid}, {"deliveryConfirmations": confirmations,
            "latestDeliveryStatus": "backup_required", "latestDeliveryDate": schedule_key, "updatedAt": now})
        try:
            await NotificationService.create_in_app_notification(
                str(contract.get("farmerId")), NotificationType.PROMOTION,
                "Business requested replacement sourcing",
                f"The business requested backup sourcing for the recurring delivery on {schedule_key}. Do not treat the original quantity as fulfilled.",
                {"type": "b2b_recurring_delivery", "contractId": str(oid), "scheduledDate": schedule_key, "status": "backup_required"},
                NotificationPriority.HIGH,
            )
        except Exception as exc:
            logger.warning("Recurring supply farmer notification failed for contract %s: %s", oid, exc)
        return {"success": True, "data": {"status": "backup_required", "scheduledDeliveryDate": schedule_key},
                "message": "Backup sourcing required. The delivery is blocked until an approved replacement supplier is assigned."}
    raise HTTPException(status_code=400, detail="action must be partial, reschedule, or backup_required")


@router.post("/contracts/generate-due-orders")
async def generate_due_supply_orders(current_user: dict = Depends(get_current_user)):
    """Idempotently generate confirmed scheduled B2B orders ahead of the delivery date.

    The scheduler looks ahead so farmers and warehouse teams have time to prepare.
    A batch is only created after the farmer confirms both available and packed stock.
    """
    if current_user.get("role") not in ("admin", "super_admin", "business"):
        raise HTTPException(status_code=403, detail="Not permitted to run recurring order generation")
    now = datetime.utcnow()
    # The contract end date is inclusive. Expire contracts only from the next
    # calendar day, so a delivery scheduled on the final date remains eligible.
    today_start = datetime.combine(now.date(), datetime.min.time())
    await contract_repo.collection.update_many(
        {"status": "active", "deletedAt": None, "endDate": {"$lt": today_start}},
        {"$set": {"status": "completed", "completedAt": now, "updatedAt": now}},
    )
    # Generate up to 48 hours ahead. This is essential for night pickup and
    # cross-district transfers that must depart one day before morning delivery.
    planning_horizon = now + timedelta(days=2)
    # Include active contracts with stored delivery confirmations so separately
    # rescheduled occurrences can be processed even when the regular nextDeliveryAt
    # is later than the planning horizon. The regular schedule is still guarded below.
    rescheduled_date_queries = []
    candidate_day = now.date()
    while candidate_day <= planning_horizon.date():
        date_key = candidate_day.strftime("%Y-%m-%d")
        rescheduled_date_queries.append({
            f"deliveryConfirmations.{date_key}.isRescheduledOccurrence": True,
        })
        candidate_day += timedelta(days=1)
    query = {
        "status": "active",
        "deletedAt": None,
        "$or": [
            {"nextDeliveryAt": {"$lte": planning_horizon}},
            *rescheduled_date_queries,
        ],
    }
    if current_user.get("role") == "business":
        query["businessUserId"] = ObjectId(current_user["_id"])
    contracts = await contract_repo.find_many(query, limit=500) or []
    generated = []

    # Rescheduled occurrences have their own confirmation key and must not depend
    # on the contract's regular nextDeliveryAt cursor. Process only confirmed,
    # ready-to-pick-up occurrences inside the same 48-hour planning window.
    db = MongoDB.db
    if db is None:
        raise HTTPException(status_code=503, detail="Database is not ready")
    orders_collection = db["b2b_orders"]
    for contract in contracts:
        confirmations = dict(contract.get("deliveryConfirmations") or {})
        confirmations_changed = False
        for occurrence_key, occurrence_confirmation in list(confirmations.items()):
            if not isinstance(occurrence_confirmation, dict) or occurrence_confirmation.get("isRescheduledOccurrence") is not True:
                continue
            try:
                occurrence_day = datetime.strptime(str(occurrence_key), "%Y-%m-%d").date()
            except ValueError:
                logger.warning("Ignoring invalid rescheduled delivery date %s on contract %s", occurrence_key, contract.get("_id"))
                continue
            if datetime.combine(occurrence_day, datetime.min.time()) > planning_horizon:
                continue
            contract_start = contract.get("startDate")
            contract_end = contract.get("endDate")
            try:
                if isinstance(contract_start, str):
                    contract_start = datetime.fromisoformat(contract_start.replace("Z", "+00:00"))
                if isinstance(contract_end, str):
                    contract_end = datetime.fromisoformat(contract_end.replace("Z", "+00:00"))
                if isinstance(contract_start, datetime) and occurrence_day < contract_start.date():
                    continue
                if isinstance(contract_end, datetime) and occurrence_day > contract_end.date():
                    continue
            except (TypeError, ValueError):
                logger.warning("Ignoring invalid contract period for recurring contract %s", contract.get("_id"))
                continue
            occurrence_status = str(occurrence_confirmation.get("status") or "").lower()
            if occurrence_status not in ("confirmed", "partial_approved", "replacement_assigned"):
                continue

            quantity = float(
                occurrence_confirmation.get("approvedQuantityKg")
                or occurrence_confirmation.get("requestedQuantityKg")
                or 0
            )
            available = float(occurrence_confirmation.get("availableQuantityKg") or 0)
            packed = float(occurrence_confirmation.get("packedQuantityKg") or 0)
            if (
                quantity <= 0
                or available < quantity
                or packed < quantity
                or occurrence_confirmation.get("readyForPickup") is not True
            ):
                # Do not generate a warehouse order for an unready occurrence.
                continue

            existing_order = await orders_collection.find_one({
                "contractId": contract["_id"],
                "scheduledDeliveryDate": str(occurrence_key),
                "farmerId": contract.get("farmerId"),
                "isReplacementSupply": {"$ne": True},
                "deletedAt": None,
            })
            if existing_order:
                order_id = str(existing_order.get("_id"))
            else:
                rfq = await rfq_repo.find_one({"_id": contract.get("rfqId"), "deletedAt": None}) if contract.get("rfqId") else None
                offer = await offer_repo.find_one({"_id": contract.get("offerId"), "deletedAt": None}) if contract.get("offerId") else None
                if not rfq or not offer:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Contract {contract.get('contractNumber') or contract['_id']} is missing its original RFQ or accepted farmer quote; rescheduled order was not created.",
                    )
                occurrence_rfq = dict(rfq)
                occurrence_rfq.update({
                    "requiredDate": str(occurrence_key),
                    "deliveryDeadline": str(occurrence_key),
                    "deliveryTimeSlot": contract.get("deliveryTimeSlot") or rfq.get("deliveryTimeSlot"),
                })
                order = await _build_order(occurrence_rfq, offer, quantity, None)
                order.update({
                    "contractId": contract["_id"],
                    "contractNumber": contract.get("contractNumber"),
                    "scheduledDeliveryDate": str(occurrence_key),
                    "isRescheduledOccurrence": True,
                    "rescheduledFromDate": occurrence_confirmation.get("rescheduledFromDate"),
                    "businessUserId": contract["businessUserId"],
                    "farmerId": contract["farmerId"],
                    "rfqId": contract.get("rfqId"),
                    "offerId": contract.get("offerId"),
                    "productName": contract.get("cropName") or order.get("productName"),
                    "deliveryAddress": contract.get("deliveryAddress") or order.get("deliveryAddress") or {},
                    "deliveryCity": contract.get("deliveryCity") or order.get("deliveryCity"),
                    "deliveryState": contract.get("deliveryState") or order.get("deliveryState"),
                    "deliveryDistrict": contract.get("deliveryDistrict") or order.get("deliveryDistrict"),
                    "deliveryLocation": contract.get("deliveryLocation") or order.get("deliveryLocation"),
                    "deliveryTimeSlot": contract.get("deliveryTimeSlot") or order.get("deliveryTimeSlot"),
                    "quantityKg": quantity,
                    "availableQuantityKg": available,
                    "packedQuantityKg": packed,
                    "pricePerKg": float(contract.get("pricePerKg") or offer.get("pricePerKg") or 0),
                    "productSubtotal": round(quantity * float(contract.get("pricePerKg") or offer.get("pricePerKg") or 0), 2),
                    "totalAmount": round(quantity * float(contract.get("pricePerKg") or offer.get("pricePerKg") or 0) + float(order.get("deliveryCharge") or 0) + float(order.get("taxAmount") or 0) + float(order.get("otherCharges") or 0), 2),
                    "status": ORDER_READY_FOR_PICKUP,
                    "statusHistory": _build_recurring_ready_history(order, occurrence_confirmation),
                    "paymentStatus": PAYMENT_PENDING,
                    "deliveryMethod": "dedicated_transport",
                    "farmerPrepareBy": order.get("farmerPrepareBy") or datetime.combine(occurrence_day - timedelta(days=1), datetime.min.time()).replace(hour=16),
                    "pickupDate": order.get("pickupDate") or (occurrence_day - timedelta(days=1)).isoformat(),
                    "pickupWindowStart": "18:00",
                    "pickupWindowEnd": "23:59",
                    "transferDispatchDate": order.get("transferDispatchDate"),
                    "startedAt": now,
                    "createdAt": now,
                    "updatedAt": now,
                    "deletedAt": None,
                })
                inserted = await orders_collection.insert_one(order)
                order_id = str(inserted.inserted_id)
                await _sync_contract_order_numbers(contract, orders_collection)
                generated.append({
                    "orderId": order_id,
                    "contractId": str(contract["_id"]),
                    "scheduledDeliveryDate": str(occurrence_key),
                    "rescheduled": True,
                })

            await _sync_contract_order_numbers(contract, orders_collection)
            occurrence_confirmation["originalOrderId"] = order_id
            occurrence_confirmation["orderGeneratedAt"] = occurrence_confirmation.get("orderGeneratedAt") or now
            confirmations[str(occurrence_key)] = occurrence_confirmation
            confirmations_changed = True

        if confirmations_changed:
            await contract_repo.update(
                {"_id": contract["_id"]},
                {"deliveryConfirmations": confirmations, "updatedAt": now},
            )

    for contract in contracts:
        next_at = contract.get("nextDeliveryAt")
        if isinstance(next_at, str):
            try:
                next_at = datetime.fromisoformat(next_at.replace("Z", "+00:00")).replace(tzinfo=None)
            except Exception:
                continue
        if not isinstance(next_at, datetime):
            continue
        # This query also includes contracts fetched only for rescheduled
        # occurrences. Do not accidentally process their future regular delivery.
        if next_at > planning_horizon:
            continue
        schedule_key = next_at.strftime("%Y-%m-%d")
        end_at = contract.get("endDate")
        if isinstance(end_at, str):
            try:
                end_at = datetime.fromisoformat(end_at.replace("Z", "+00:00"))
            except ValueError:
                end_at = None
        if isinstance(end_at, datetime) and next_at.date() > end_at.date():
            await contract_repo.update({"_id": contract["_id"]}, {"status": "completed", "completedAt": now, "updatedAt": now})
            continue
        start_at = contract.get("startDate")
        if isinstance(start_at, str):
            try:
                start_at = datetime.fromisoformat(start_at.replace("Z", "+00:00"))
            except ValueError:
                start_at = None
        if isinstance(start_at, datetime) and next_at.date() < start_at.date():
            continue
        if schedule_key in (contract.get("generatedScheduleKeys") or []):
            continue
        # Do not generate an order until the farmer confirms the real quantity
        # for this delivery, and the business has approved any partial supply.
        confirmations = contract.get("deliveryConfirmations") or {}
        confirmation = confirmations.get(schedule_key) if isinstance(confirmations, dict) else None
        if not confirmation or confirmation.get("status") not in ("confirmed", "partial_approved", "replacement_assigned"):
            continue
        confirmed_quantity = float(
            confirmation.get("approvedQuantityKg")
            or confirmation.get("requestedQuantityKg")
            or 0
        )
        available_quantity = float(confirmation.get("availableQuantityKg") or 0)
        packed_quantity = float(confirmation.get("packedQuantityKg", available_quantity) or 0)
        if (
            confirmed_quantity <= 0
            or available_quantity < confirmed_quantity
            or packed_quantity < confirmed_quantity
            or confirmation.get("readyForPickup", confirmation.get("status") == "confirmed") is not True
        ):
            continue
        db = MongoDB.db
        if db is None:
            raise HTTPException(status_code=503, detail="Database is not ready")
        orders_collection = db["b2b_orders"]
        exists = await orders_collection.find_one({
            "contractId": contract["_id"],
            "scheduledDeliveryDate": schedule_key,
            "farmerId": contract.get("farmerId"),
            "isReplacementSupply": {"$ne": True},
            "deletedAt": None,
        })
        if exists:
            original_order_id = str(exists.get("_id"))
        else:
            # Build scheduled orders through the same warehouse-route calculation as
            # one-off orders. A recurring order without a source warehouse cannot
            # be assigned to a pickup team, so do not create an unusable order.
            rfq = await rfq_repo.find_one({"_id": contract.get("rfqId"), "deletedAt": None}) if contract.get("rfqId") else None
            offer = await offer_repo.find_one({"_id": contract.get("offerId"), "deletedAt": None}) if contract.get("offerId") else None
            if not rfq or not offer:
                raise HTTPException(status_code=409, detail=f"Contract {contract.get('contractNumber') or contract['_id']} is missing its original RFQ or accepted farmer quote; scheduled order was not created.")
            quantity = confirmed_quantity
            if quantity <= 0:
                raise HTTPException(status_code=409, detail=f"Contract {contract.get('contractNumber') or contract['_id']} has no valid scheduled delivery quantity.")
            occurrence_rfq = dict(rfq)
            occurrence_rfq.update({
                "requiredDate": schedule_key,
                "deliveryDeadline": schedule_key,
                "deliveryTimeSlot": contract.get("deliveryTimeSlot") or rfq.get("deliveryTimeSlot"),
            })
            order = await _build_order(occurrence_rfq, offer, quantity, None)
            order.update({
                "contractId": contract["_id"],
                "contractNumber": contract.get("contractNumber"),
                "scheduledDeliveryDate": schedule_key,
                # Keep the route-aware backward plan from _build_order. For
                # cross-district deliveries this means pickup D-2 and transfer D-1.
                "farmerPrepareBy": order.get("farmerPrepareBy") or datetime.combine(next_at.date() - timedelta(days=1), datetime.min.time()).replace(hour=16),
                "pickupDate": order.get("pickupDate") or (next_at.date() - timedelta(days=1)).isoformat(),
                "pickupWindowStart": "18:00",
                "pickupWindowEnd": "23:59",
                "transferDispatchDate": order.get("transferDispatchDate"),
                "transferTimingRule": "Cross-district: pickup D-2, source processing and transfer by D-1. Same-district: pickup D-1. Dispatch must meet receiving, inspection and final-delivery cutoffs.",
                "deliveryDeadline": order.get("deliveryDeadline") or next_at,
                "businessUserId": contract["businessUserId"],
                "farmerId": contract["farmerId"],
                "rfqId": contract.get("rfqId"),
                "offerId": contract.get("offerId"),
                "productName": contract.get("cropName") or order.get("productName"),
                "deliveryAddress": contract.get("deliveryAddress") or order.get("deliveryAddress") or {},
                "deliveryCity": contract.get("deliveryCity") or order.get("deliveryCity"),
                "deliveryState": contract.get("deliveryState") or order.get("deliveryState"),
                "deliveryDistrict": contract.get("deliveryDistrict") or order.get("deliveryDistrict"),
                "deliveryLocation": contract.get("deliveryLocation") or order.get("deliveryLocation"),
                "deliveryTimeSlot": contract.get("deliveryTimeSlot") or order.get("deliveryTimeSlot"),
                "quantityKg": quantity,
                "pricePerKg": float(contract.get("pricePerKg") or offer.get("pricePerKg") or 0),
                "productSubtotal": round(quantity * float(contract.get("pricePerKg") or offer.get("pricePerKg") or 0), 2),
                "totalAmount": round(quantity * float(contract.get("pricePerKg") or offer.get("pricePerKg") or 0) + float(order.get("deliveryCharge") or 0) + float(order.get("taxAmount") or 0) + float(order.get("otherCharges") or 0), 2),
                "status": ORDER_READY_FOR_PICKUP,
                "statusHistory": _build_recurring_ready_history(order, confirmation),
                "paymentStatus": PAYMENT_PENDING,
                "deliveryMethod": "dedicated_transport",
                "startedAt": now,
                "createdAt": now,
                "updatedAt": now,
                "deletedAt": None,
            })
            result = await orders_collection.insert_one(order)
            original_order_id = str(result.inserted_id)
            generated.append({"orderId": original_order_id, "contractId": str(contract["_id"]), "scheduledDeliveryDate": schedule_key})
        await _sync_contract_order_numbers(contract, orders_collection)
        confirmations[schedule_key]["originalOrderId"] = original_order_id
        frequency = contract.get("frequency") or "monthly"
        interval = int(contract.get("recurrenceInterval") or 1)
        if frequency == "daily":
            next_at = next_at + timedelta(days=interval)
        elif frequency == "weekly":
            next_at = next_at + timedelta(weeks=interval)
        else:
            # Calendar-month arithmetic avoids drifting on 29th-31st.
            month = next_at.month - 1 + interval
            year = next_at.year + month // 12
            month = month % 12 + 1
            import calendar
            next_at = next_at.replace(year=year, month=month, day=min(next_at.day, calendar.monthrange(year, month)[1]))
        await contract_repo.update({"_id": contract["_id"]}, {
            "nextDeliveryAt": next_at,
            "generatedScheduleKeys": list(set((contract.get("generatedScheduleKeys") or []) + [schedule_key])),
            "deliveryConfirmations": confirmations,
            "updatedAt": now,
        })
    return {"success": True, "data": {"generated": generated, "count": len(generated)}}
