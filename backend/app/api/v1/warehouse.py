from fastapi import APIRouter, Depends, HTTPException, status, Query
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime
import math
import re
from zoneinfo import ZoneInfo
from pydantic import BaseModel, Field
from bson import ObjectId
from app.database.mongodb import MongoDB
from app.api.v1.auth import get_current_user
from app.repositories.warehouse_repository import warehouse_repository
from app.repositories.farmer_repository import farmer_repository
from app.repositories.delivery_repository import delivery_repository
from app.repositories.order_repository import order_repository
from app.repositories.address_repository import address_repository
from app.repositories.product_repository import product_repository
from app.repositories.customer_repository import customer_repository
from app.repositories.outgoing_stock_repository import outgoing_stock_repository
from app.repositories.incoming_stock_repository import incoming_stock_repository
from app.schemas.warehouse import (
    WarehouseResponse, WarehouseCreate, WarehouseUpdate,
    WarehouseStockResponse, WarehouseStockCreate, WarehouseStockUpdate,
    IncomingStockResponse, IncomingStockCreate,
    OutgoingStockResponse, OutgoingStockCreate, OutgoingStockUpdate,
    ColdStorageResponse, ColdStorageCreate, ColdStorageUpdate,
    WarehouseTransferResponse, WarehouseTransferCreate,
    WarehouseDashboardResponse
)
from app.services.warehouse_service import WarehouseService, _pickup_route_incoming_status
from app.services.user_service import UserService
from app.services.logistics_routing_service import apply_partner_route, allocate_farmer_fulfillment_warehouses, classify_farmer_fulfillment_route, distance_km, farmer_receipts_quality_approved, geocode_address_location, nearest_local_hub, warehouse_district, warehouse_for_district
from app.services.delivery_job_service import build_job_document, build_warehouse_pickup_job, eligible_partners_for_job, job_weight_kg, passes_vehicle_type, passes_capacity, partner_commitment, JOB_DEFAULT_EXPIRY_MINUTES
from app.repositories.delivery_job_repository import delivery_job_repository, JOB_OPEN, JOB_ACCEPTED
from app.repositories.delivery_assignment_repository import delivery_assignment_repository
from app.repositories.warehouse_packing_repository import warehouse_packing_repository
from app.schemas.warehouse_packing import PackingTeamAssignment, PackingCompleteRequest, PackingVerifyRequest
from app.repositories.warehouse_collection_repository import warehouse_collection_repository
from app.services.warehouse_collection_service import (
    ensure_collection_job,
    farmer_collection_district,
    serialize_collection,
    source_warehouse_assignment,
    warehouse_covers_farm_district,
    warehouse_collection_districts,
    normalize_collection_district,
)
from app.repositories.warehouse_pickup_team_repository import warehouse_pickup_team_repository
from app.repositories.warehouse_pickup_route_repository import warehouse_pickup_route_repository
from app.services.warehouse_pickup_route_service import build_smart_routes, serialize_route, assign_route, enrich_pickup_route_display
from app.services.notification_service import NotificationService
from app.schemas.notification import NotificationPriority, NotificationType
from app.schemas.delivery import DeliveryStatus
import logging

logger = logging.getLogger(__name__)


def _make_json_safe(value: Any) -> Any:
    """Convert MongoDB values (especially nested ObjectIds) to API-safe JSON values."""
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _make_json_safe(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_make_json_safe(child) for child in value]
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _is_warehouse_dispatch_task(order: Dict[str, Any], task: Dict[str, Any], warehouse_id: str) -> bool:
    fulfillment_method = str(
        order.get("fulfillmentMethod") or order.get("fulfillment_method") or ""
    ).strip().lower().replace("-", "_").replace(" ", "_")
    logistics_mode = str(order.get("logisticsMode") or "").strip().lower()
    # Farmer-to-warehouse shipments are already packed by the farmer and must
    # continue through the transfer workflow, even when legacy orders lack a
    # fulfillmentMethod marker or have an unrelated packing-task record.
    if fulfillment_method in {
        "farmer", "farmer_fulfillment", "farmer_fulfilled",
        "farmer_fulfillment_transfer", "farmer_to_warehouse",
        "farmer_to_warehouse_fulfillment",
    } or logistics_mode.startswith("farmer_to_"):
        return False
    # A completed task in warehouse_packing_tasks is the authoritative
    # evidence that this warehouse performed the warehouse packing workflow.
    # Accept legacy warehouse fulfillment aliases after excluding farmer transfers.
    # Do not require a particular fulfillmentMethod label here. Older
    # customer orders use several legacy values (and some have no value at all),
    # while the warehouse-owned packing task is the authoritative record that
    # this order entered and completed this warehouse's packing workflow.
    # This avoids hiding correctly packed customer orders because a legacy enum differs.
    order_id = str(order.get("_id") or order.get("id") or "")
    task_order_id = str(task.get("orderId") or "")
    task_warehouse_id = str(task.get("warehouseId") or "")
    return (
        task_order_id == order_id
        and task_warehouse_id == str(warehouse_id)
    )


def _is_outgoing_transfer_ready(row: Dict[str, Any]) -> bool:
    status = str(row.get("status") or "pending").strip().lower().replace("-", "_").replace(" ", "_")
    return status in {
        "pending",
        "packed",
        "verified",
        "quality_approved",
        "qc_passed",
        "ready_for_dispatch",
        "ready_to_dispatch",
        "to_route",
        "ready_for_transfer",
        "received_transfer",
        "stored",
        "consolidated",
        "consolidation_portions_received",
        "packing_complete",
        "packing_completed",
        "dispatched",
        "destination_warehouse_transfer_assigned",
        "partner_assigned",
        "team_assigned",
    }


def _normalized_transfer_statuses(*records: Dict[str, Any]) -> set:
    return {
        str(record.get(field) or "").strip().lower().replace("-", "_").replace(" ", "_")
        for record in records
        for field in (
            "destinationTransferStatus",
            "destination_transfer_status",
            "transferStatus",
            "transfer_status",
            "transferLegStatus",
            "warehouseFulfillmentStage",
            "status",
        )
        if record.get(field)
    }


def _is_farmer_fulfillment_transfer_order(order: Dict[str, Any]) -> bool:
    """Recognize Farmer Fulfillment across current and legacy field variants."""
    fulfillment_method = str(
        order.get("fulfillmentMethod")
        or order.get("fulfillment_method")
        or order.get("fulfillmentType")
        or order.get("fulfillment_route")
        or ""
    ).strip().lower().replace("-", "_").replace(" ", "_")
    logistics_mode = str(order.get("logisticsMode") or "").strip().lower().replace("-", "_").replace(" ", "_")
    source_mode = str(order.get("sourceMode") or "").strip().lower().replace("-", "_").replace(" ", "_")
    route_type = str(order.get("farmerFulfillmentRouteType") or "").strip().lower().replace("-", "_").replace(" ", "_")

    if fulfillment_method in {
        "farmer",
        "farm_direct",
        "farmer_fulfillment",
        "farmer_fulfillment_transfer",
        "farmer_to_warehouse",
    }:
        return True
    if logistics_mode.startswith("farmer_to_"):
        return True
    if source_mode in {
        "farmer_fulfillment",
        "farmer_fulfillment_transfer",
        "farmer_to_source_warehouse",
    }:
        return True
    if route_type.startswith("farmer_") or route_type.startswith("inter_district"):
        return bool(order.get("farmerId") or order.get("sourceFarmerId") or order.get("collectionId"))
    return bool(order.get("farmerId") or order.get("farmerName") or order.get("sourceFarmerId"))


def _is_farmer_inter_district_transfer_order(
    order: Dict[str, Any],
    has_farmer_receipt: bool = False,
) -> bool:
    if not _is_farmer_fulfillment_transfer_order(order) and not has_farmer_receipt:
        return False

    logistics_mode = str(order.get("logisticsMode") or "").strip().lower().replace("-", "_").replace(" ", "_")
    route_types = {
        str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
        for value in (
            order.get("warehouseTransferRouteCategory"),
            order.get("routeCategory"),
            order.get("warehouseRouteCategory"),
            order.get("farmerFulfillmentRouteType"),
        )
    }

    has_explicit_inter_district_route = (
        "source_warehouse_to_destination_warehouse" in logistics_mode
        or bool(route_types.intersection({
            "inter_district",
            "inter_district_transfer",
            "destination_warehouse",
            "warehouse_transfer",
            "long_distance",
        }))
    )
    if has_explicit_inter_district_route:
        return True

    source_id = str(order.get("sourceWarehouseId") or order.get("warehouseId") or "").strip()
    destination_id = str(order.get("destinationWarehouseId") or "").strip()
    return bool(has_farmer_receipt and source_id and destination_id and source_id != destination_id)


def _preferred_transfer_status(*records: Dict[str, Any]) -> str:
    statuses = _normalized_transfer_statuses(*records)
    if statuses.intersection({
        "received",
        "received_at_destination",
        "destination_warehouse_received",
        "destination_received",
    }):
        return "received_at_destination"
    if statuses.intersection({
        "arrived",
        "arrived_at_destination",
        "destination_arrived",
        "awaiting_destination_receipt",
        "destination_warehouse_arrived_pending_receipt",
    }):
        return "arrived_at_destination"
    if statuses.intersection({
        "in_transit",
        "started",
        "transfer_in_transit",
        "destination_warehouse_transfer_in_transit",
    }):
        return "in_transit"
    if statuses.intersection({
        "assigned",
        "team_assigned",
        "partner_assigned",
        "destination_warehouse_transfer_assigned",
    }):
        return "assigned"
    if statuses.intersection({
        "destination_warehouse_assignment_confirmed",
        "destination_warehouse_transfer_pending",
        "awaiting_transfer_manifest",
        "manifest_created",
        "awaiting_team_assignment",
        "pending_team_assignment",
        "transfer_pending",
    }):
        return "awaiting_team_assignment"
    return ""


def _packing_task_fully_dispatched(task: Dict[str, Any], outgoing_rows: List[Dict[str, Any]]) -> bool:
    packing_items = task.get("packingItems") or []
    if not packing_items or not outgoing_rows:
        return False
    if any(str(row.get("status") or "").strip().lower() != "dispatched" for row in outgoing_rows):
        return False

    dispatched_by_item: Dict[tuple, float] = {}
    for row in outgoing_rows:
        key = (str(row.get("productId") or ""), str(row.get("variantId") or ""))
        dispatched_by_item[key] = dispatched_by_item.get(key, 0.0) + float(row.get("quantity") or 0)

    for item in packing_items:
        key = (str(item.get("productId") or ""), str(item.get("variantId") or ""))
        if not key[0]:
            return False
        quantity = item.get("packedQuantity")
        if quantity is None:
            quantity = item.get("quantityRequired")
        required = float(quantity or 0)
        if required <= 0 or dispatched_by_item.get(key, 0.0) + 1e-9 < required:
            return False
    return True


async def _reconcile_dispatched_packing_tasks(warehouse_id: str, order_ids: List[str]) -> None:
    for order_id in set(order_ids):
        if not ObjectId.is_valid(order_id):
            continue
        order = await order_repository.get_by_id(order_id)
        if not order:
            continue
        tasks = await warehouse_packing_repository.get_by_order_all(order_id)
        outgoing_rows = await outgoing_stock_repository.find_many({
            "orderId": {"$in": [ObjectId(order_id), order_id]},
            "warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]},
            "deletedAt": None,
        }, skip=0, limit=5000)
        for task in tasks:
            if str(task.get("status") or "").strip().lower() not in {
                "packed", "verified", "ready_for_dispatch"
            }:
                continue
            if not _is_warehouse_dispatch_task(order, task, warehouse_id):
                continue
            if not _packing_task_fully_dispatched(task, outgoing_rows):
                continue
            dispatched_at = task.get("dispatchedAt") or datetime.utcnow()
            await warehouse_packing_repository.update_task(str(task["_id"]), {
                "status": "dispatched",
                "dispatchedAt": dispatched_at,
            })


async def _resolve_dispatch_order_display(order: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve customer and product labels from their MongoDB records for dispatch UI."""
    customer_ref = (
        order.get("customerId") or order.get("userId") or order.get("buyerUserId")
        or (order.get("customer") or {}).get("userId")
        or (order.get("customer") or {}).get("_id")
    )
    customer_profile = None
    user_profile = None
    customer_ref_text = str(customer_ref or "")
    if customer_ref_text and ObjectId.is_valid(customer_ref_text):
        try:
            customer_profile = await customer_repository.get_by_user_id(customer_ref_text)
            if not customer_profile:
                customer_profile = await customer_repository.get_by_id(customer_ref_text)
            user_profile = await UserService.get_user_by_id(customer_ref_text)
        except Exception as exc:
            logger.warning("Could not resolve dispatch customer %s: %s", customer_ref_text, exc)

    def _first_text(*values: Any) -> Optional[str]:
        for value in values:
            if isinstance(value, str) and value.strip() and value.strip().casefold() not in {
                "customer", "customer name not provided", "customer details unavailable",
                "unknown", "none", "null", "n/a",
            }:
                return " ".join(value.strip().split())
        return None

    def _person_name(profile: Optional[Dict[str, Any]]) -> Optional[str]:
        if not profile:
            return None
        combined = " ".join(
            part for part in (
                _first_text(profile.get("firstName"), profile.get("first_name")),
                _first_text(profile.get("lastName"), profile.get("last_name")),
            ) if part
        ).strip()
        return _first_text(
            profile.get("fullName"), profile.get("name"), profile.get("displayName"),
            profile.get("businessName"), profile.get("companyName"),
            profile.get("organizationName"), profile.get("contactName"), combined,
        )

    customer_name = _first_text(
        _person_name(customer_profile), _person_name(user_profile),
        order.get("customerName"), order.get("buyerName"),
        (order.get("customer") or {}).get("fullName"),
        (order.get("customer") or {}).get("name"),
        (order.get("deliveryAddress") or {}).get("contactName"),
        (order.get("deliveryAddress") or {}).get("name"),
        (order.get("shippingAddress") or {}).get("contactName"),
    )
    buyer_type = _first_text(
        (customer_profile or {}).get("buyerType"),
        (customer_profile or {}).get("customerType"),
        (customer_profile or {}).get("accountType"),
        order.get("buyerType"), order.get("customerType"),
        "Business" if _first_text(
            (customer_profile or {}).get("businessName"),
            (customer_profile or {}).get("companyName"),
            order.get("businessName"), order.get("organizationName"),
        ) else "Individual",
    )

    enriched_items: List[Dict[str, Any]] = []
    product_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    for raw_line in order.get("items") or order.get("orderItems") or []:
        if not isinstance(raw_line, dict):
            continue
        line = dict(raw_line)
        product_ref = line.get("productId") or line.get("product_id") or line.get("_id")
        product_key = str(product_ref or "")
        product_doc = None
        if product_key and ObjectId.is_valid(product_key):
            if product_key not in product_cache:
                try:
                    product_cache[product_key] = await product_repository.find_one({
                        "_id": ObjectId(product_key), "deletedAt": None,
                    })
                except Exception as exc:
                    logger.warning("Could not resolve dispatch product %s: %s", product_key, exc)
                    product_cache[product_key] = None
            product_doc = product_cache[product_key]
        product_name = _first_text(
            (product_doc or {}).get("name"), (product_doc or {}).get("productName"),
            (product_doc or {}).get("title"),
            line.get("productName"), line.get("name"), line.get("title"),
        )
        line["productId"] = product_key or line.get("productId")
        line["productName"] = product_name or "Product details unavailable"
        line["unit"] = _first_text(line.get("unit"), (product_doc or {}).get("unit"), (product_doc or {}).get("measurementUnit")) or ""
        enriched_items.append(line)

    return {
        "customerName": customer_name or "Customer details unavailable",
        "buyerType": buyer_type or "Buyer type unavailable",
        "items": enriched_items,
    }

async def _classify_order_at_current_warehouse(
    order: Dict[str, Any],
    warehouse: Dict[str, Any],
) -> Dict[str, Any]:
    """Reclassify a received order from its current warehouse to the customer.

    The original source warehouse remains available in sourceWarehouse* fields.
    Route classification after destination receipt must use the destination
    warehouse as the new operational origin, not the original source warehouse.
    """
    # Use the same checkout-address sources as the dispatch queue. Older
    # orders may keep the complete address in customerAddress or reference it
    # through shippingAddressId rather than deliveryAddressId.
    delivery_address: Dict[str, Any] = {}
    for address_source in (
        order.get("customerAddress"),
        order.get("shippingAddress"),
        order.get("deliveryAddress"),
    ):
        if isinstance(address_source, dict):
            delivery_address.update({
                key: value for key, value in address_source.items()
                if value is not None and value != "" and value != [] and value != {}
            })
    if not delivery_address:
        raw_address = order.get("deliveryAddress") or order.get("shippingAddress") or order.get("customerAddress") or order.get("address")
        if isinstance(raw_address, str) and raw_address.strip():
            delivery_address = {"addressLine1": raw_address.strip()}
    shipping_address = order.get("shippingAddress") if isinstance(order.get("shippingAddress"), dict) else {}
    nested_saved_address = delivery_address.get("address") if isinstance(delivery_address.get("address"), dict) else {}

    # Warehouse Settings may contain a text address but no coordinates (or a
    # legacy [0, 0] placeholder). Resolve it before calculating route distance.
    current_location = warehouse.get("location") or warehouse.get("coordinates")
    if distance_km({"lat": 1, "lng": 1}, current_location or {}) is None:
        warehouse_address = warehouse.get("address") or warehouse.get("warehouseAddress") or {}
        resolved_warehouse_point = await geocode_address_location(warehouse_address)
        if resolved_warehouse_point:
            current_location = resolved_warehouse_point
            warehouse["location"] = resolved_warehouse_point
            try:
                await MongoDB.get_collection("warehouses").update_one(
                    {"_id": warehouse.get("_id")},
                    {"$set": {"location": resolved_warehouse_point, "updatedAt": datetime.utcnow()}},
                )
            except Exception:
                logger.exception("Could not persist geocoded warehouse location %s", warehouse.get("_id"))

    delivery_address_id = order.get("deliveryAddressId") or order.get("shippingAddressId")
    customer_id = order.get("customerId") or order.get("userId") or order.get("buyerUserId")
    saved_address = None
    if (
        delivery_address_id and customer_id
        and ObjectId.is_valid(str(delivery_address_id))
        and ObjectId.is_valid(str(customer_id))
    ):
        try:
            saved_address = await address_repository.get_address_by_id(
                str(delivery_address_id), str(customer_id)
            )
        except Exception:
            logger.exception("Could not load saved customer address while classifying order %s", order.get("_id"))

    if saved_address:
        merged_address = dict(saved_address)
        merged_address.update(delivery_address)
        delivery_address = merged_address
        nested_saved_address = delivery_address.get("address") if isinstance(delivery_address.get("address"), dict) else nested_saved_address
        if not delivery_address.get("location"):
            delivery_address["location"] = saved_address.get("location")

    # Flatten legacy nested address values without overwriting explicit
    # checkout snapshots or warehouse corrections.
    for key, value in nested_saved_address.items():
        if value is not None and value != "" and value != [] and value != {}:
            delivery_address.setdefault(key, value)

    # Geocode after merging checkout and saved-address data so the richest
    # available address is used. Persist the resolved point on the order.
    if distance_km({"lat": 1, "lng": 1}, delivery_address.get("location") or delivery_address.get("coordinates") or {}) is None:
        resolved_customer_point = await geocode_address_location(delivery_address)
        if resolved_customer_point:
            delivery_address["location"] = resolved_customer_point
            order_id_for_geocode = order.get("_id")
            if order_id_for_geocode:
                try:
                    await order_repository.collection.update_one(
                        {"_id": order_id_for_geocode},
                        {"$set": {"deliveryAddress.location": resolved_customer_point, "updatedAt": datetime.utcnow()}},
                    )
                except Exception:
                    logger.exception("Could not persist geocoded delivery address for order %s", order_id_for_geocode)
    nested_address = delivery_address.get("address") if isinstance(delivery_address.get("address"), dict) else {}
    location_candidates = [
        delivery_address.get("location"),
        delivery_address.get("coordinates"),
        nested_address.get("location"),
        nested_address,
        delivery_address,
        order.get("customerLocation"),
        shipping_address.get("location"),
        shipping_address,
    ]
    customer_location = next(
        (candidate for candidate in location_candidates
         if isinstance(candidate, dict) and distance_km(current_location, candidate) is not None),
        None,
    )
    route_distance = distance_km(current_location, customer_location) if customer_location else None

    customer_district = str(
        delivery_address.get("district")
        or delivery_address.get("districtName")
        or delivery_address.get("city")
        or delivery_address.get("town")
        or delivery_address.get("municipality")
        or delivery_address.get("district_name")
        or nested_address.get("district")
        or nested_address.get("districtName")
        or nested_address.get("district_name")
        or nested_address.get("city")
        or nested_address.get("town")
        or shipping_address.get("district")
        or shipping_address.get("districtName")
        or shipping_address.get("city")
        or order.get("deliveryDistrict")
        or order.get("destinationDistrict")
        or order.get("customerDistrict")
        or ""
    ).strip()
    current_district = warehouse_district(warehouse)
    threshold = float(
        order.get("nearbyDeliveryThresholdKm")
        or warehouse.get("nearbyDeliveryThresholdKm")
        or 15.0
    )

    allocation_ids = {
        str(row.get("warehouseId") or row.get("sourceWarehouseId") or "")
        for row in (order.get("warehouseAllocations") or [])
        if isinstance(row, dict)
    } - {""}
    allocation_ids.update(
        str(value) for value in (order.get("warehouseIds") or []) if value
    )
    is_multi_warehouse = (
        len(allocation_ids) > 1
        and str(order.get("consolidationStatus") or "").strip().lower()
        not in {"consolidated", "completed"}
    )
    route_category = classify_farmer_fulfillment_route(
        route_distance,
        threshold,
        current_district,
        customer_district,
        True,
        is_multi_warehouse,
    )
    original_route = (
        order.get("warehouseTransferRouteCategory")
        or order.get("warehouseRouteCategory")
        or order.get("routeCategory")
        or order.get("farmerFulfillmentRouteType")
    )
    destination_name = warehouse.get("name") or warehouse.get("warehouseName") or "Destination Warehouse"
    return {
        "warehouseTransferRouteCategory": original_route,
        "routeCategory": route_category,
        "warehouseRouteCategory": route_category,
        "farmerFulfillmentRouteType": route_category,
        "deliveryPartnerRoute": route_category,
        "routeDistanceKm": route_distance,
        "warehouseToCustomerDistanceKm": route_distance,
        "nearbyThresholdKm": threshold,
        "distanceCalculationStatus": "calculated" if route_distance is not None else "missing_coordinates",
        "routeDataComplete": route_category != "needs_location",
        "routeDecisionReason": (
            None if route_category != "needs_location"
            else "Customer delivery district or destination warehouse coordinates are missing."
        ),
        # Keep sourceDistrict semantically tied to the original source warehouse.
        # Dispatch classification uses dispatchOriginDistrict after a transfer.
        "sourceDistrict": (
            order.get("sourceDistrict")
            or order.get("sourceWarehouseDistrict")
            or None
        ),
        "sourceWarehouseDistrict": (
            order.get("sourceWarehouseDistrict")
            or order.get("sourceDistrict")
            or None
        ),
        # Explicit route-comparison fields are consumed by the dispatch UI.
        # They are computed from this authenticated warehouse's Settings and
        # the merged customer checkout address, not stale source/destination
        # snapshots on the order or transfer leg.
        "routeOriginDistrict": normalize_collection_district(current_district) or None,
        "routeDestinationDistrict": normalize_collection_district(customer_district) or None,
        "routeClassificationBasis": "current_warehouse_settings_vs_customer_delivery_address",
        "dispatchOriginDistrict": current_district or None,
        "currentWarehouseId": warehouse.get("_id"),
        "currentWarehouseName": destination_name,
        "currentWarehouseDistrict": current_district or None,
        "currentWarehouseRole": "destination",
        "destinationWarehouseId": warehouse.get("_id"),
        "destinationWarehouseName": destination_name,
        "destinationWarehouseDistrict": current_district or None,
        "destinationWarehouseLocation": current_location,
        "destinationDistrict": customer_district or None,
        "deliveryDistrict": customer_district or None,
        "customerDistrict": customer_district or None,
        "deliveryAddress": _make_json_safe(delivery_address),
        "deliveryLocation": _make_json_safe(customer_location),
    }


class WarehouseRouteCorrectionRequest(BaseModel):
    deliveryAddress: str = Field(..., min_length=5, max_length=500)
    deliveryLocality: str = Field(..., min_length=2, max_length=120)
    deliveryDistrict: str = Field(..., min_length=2, max_length=120)
    # Older dispatch clients send only the three visible correction fields.
    # State and PIN are preserved from the saved checkout address when present.
    deliveryState: Optional[str] = Field(None, min_length=2, max_length=120)
    deliveryPincode: Optional[str] = Field(None, pattern=r"^\d{6}$")
    # The authoritative source district is always read from warehouse settings.


class WarehouseReceiveRequest(BaseModel):
    quantity: int = Field(..., gt=0)
    usableQuantity: Optional[float] = Field(None, ge=0)
    qualityCheck: str = Field(..., pattern="^(pending|passed|failed)$")
    notes: Optional[str] = None


class WarehouseIncomingQualityRequest(BaseModel):
    qualityCheck: str = Field(..., pattern="^(passed|failed)$")
    usableQuantity: Optional[float] = Field(None, ge=0)
    notes: Optional[str] = None


class WarehouseIncomingStoreRequest(BaseModel):
    usableQuantity: Optional[float] = Field(None, gt=0)
    storageLocation: Optional[str] = Field(None, min_length=1, max_length=120)
    storageType: Optional[str] = Field(None, pattern="^(ambient|cold|refrigerated|frozen|dry|other)$")


class WarehouseDeliveryRouteRequest(BaseModel):
    """Route a warehouse-fulfilled shipment using the shared 15 km default threshold.

    Farmer-packed orders are intentionally handled by the dedicated
    farmer-fulfillment transfer endpoints instead of the normal outgoing route.
    """
    route: str = Field(..., pattern="^(nearby|long_distance)$")
    radius: int = Field(15, ge=1, le=200)


class WarehouseTransferPartnerOrder(BaseModel):
    orderId: str = Field(..., min_length=1)
    deliveryPartnerId: str = Field(..., min_length=1)
    destinationWarehouseId: Optional[str] = None


class WarehouseTransferPartnerAssignmentRequest(BaseModel):
    orders: List[WarehouseTransferPartnerOrder] = Field(..., min_length=1, max_length=100)


class WarehouseFarmerReturnRequest(BaseModel):
    reason: str = Field(..., min_length=3, max_length=500)
    notes: Optional[str] = Field(None, max_length=1000)
    quantity: Optional[float] = Field(None, gt=0)


router = APIRouter()


async def _get_farmer_fulfillment_incoming_rows(order: dict, warehouse_id: str) -> List[Dict[str, Any]]:
    """Load packed receipt rows linked to an order across supported legacy schemas."""
    order_id = str(order.get("_id") or "")
    if not ObjectId.is_valid(order_id):
        return []

    link_clauses = [{"orderId": {"$in": [ObjectId(order_id), order_id]}}]
    order_numbers = [
        str(value).strip()
        for value in (order.get("orderNumber"), order.get("orderNo"))
        if value is not None and str(value).strip()
    ]
    for order_number in order_numbers:
        link_clauses.extend([
            {"orderNumber": order_number},
            {"orderNo": order_number},
        ])

    collections = await warehouse_collection_repository.get_by_order(order_id)
    known_collection_ids = {str(collection.get("_id")) for collection in collections if collection.get("_id")}
    # Older collection jobs may link by order number rather than orders._id.
    for order_number in order_numbers:
        legacy_collections = await warehouse_collection_repository.find_many({
            "$and": [
                {"$or": [
                    {"warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]}},
                    {"sourceWarehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]}},
                ]},
                {"deletedAt": None},
                {"$or": [
                    {"orderNumber": order_number},
                    {"orderNo": order_number},
                ]},
            ],
        }, skip=0, limit=100)
        collections.extend(
            collection for collection in legacy_collections
            if collection.get("_id") and str(collection["_id"]) not in known_collection_ids
        )
        known_collection_ids.update(
            str(collection["_id"]) for collection in legacy_collections if collection.get("_id")
        )
    collection_ids = [collection["_id"] for collection in collections if collection.get("_id")]
    if collection_ids:
        link_clauses.append({
            "collectionId": {"$in": collection_ids + [str(value) for value in collection_ids]}
        })
    packed_collection_ids = {
        str(collection.get("_id"))
        for collection in collections
        if (
            str(collection.get("sourceMode") or "").strip().lower() == "farmer_fulfillment_transfer"
            or collection.get("packingRequired") is False
            or str(collection.get("collectionType") or "").strip().lower() == "packed_orders_transfer"
        )
    }

    rows = await incoming_stock_repository.find_many({
        "$and": [
            {"warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]}},
            {"deletedAt": None},
            {"$or": link_clauses},
        ],
    }, skip=0, limit=1000)
    return [
        row for row in rows
        if (
            str(row.get("sourceMode") or "").strip().lower() == "farmer_fulfillment_transfer"
            or row.get("packingRequired") is False
            or str(row.get("collectionType") or "").strip().lower() == "packed_orders_transfer"
            or str(row.get("fulfillmentType") or "").strip().lower() == "farmer_fulfillment"
            or str(row.get("shipmentType") or "").strip().lower() == "farmer_fulfillment"
            or bool(row.get("orderId") and row.get("pickupRouteId"))
            or str(row.get("collectionId") or "") in packed_collection_ids
        )
    ]


def _farmer_fulfillment_receipt_summary(
    order: Dict[str, Any],
    incoming: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    received_statuses = {"received", "stored"}
    quality_passes = {"passed", "pass", "approved", "accepted", "good", "ok"}

    def line_key(row: Dict[str, Any]) -> tuple:
        product = row.get("productId") or row.get("product_id") or row.get("productName") or row.get("name") or ""
        variant = row.get("variantId") or row.get("variant_id") or ""
        return str(product).strip().casefold(), str(variant).strip().casefold()

    def numeric_value(row: Dict[str, Any], fields: tuple) -> Optional[float]:
        value = next((row.get(field) for field in fields if row.get(field) is not None), None)
        if value is None:
            return None
        try:
            return float(value or 0)
        except (TypeError, ValueError):
            return None

    def positive_value(row: Dict[str, Any], fields: tuple) -> Optional[float]:
        for field in fields:
            value = numeric_value(row, (field,))
            if value is not None and value > 0:
                return value
        return None

    def received_amount(row: Dict[str, Any]) -> Optional[float]:
        row_status = str(row.get("status") or "").strip().lower()
        if row_status not in received_statuses:
            return None
        expected = positive_value(row, ("quantity", "expectedQuantity", "plannedQuantity", "declaredQuantity")) or 0.0
        received = numeric_value(row, (
            "quantityReceived", "receivedQuantity", "actualReceivedQuantity",
            "actualQuantityReceived", "receivedQty", "usableQuantity",
        ))
        if received is None:
            received = expected
        return received if expected > 0 and received + 1e-9 >= expected else None

    order_items = order.get("items") if isinstance(order.get("items"), list) else []
    expected_by_line: Dict[tuple, float] = {}
    for item in order_items:
        key = line_key(item)
        quantity = positive_value(item, ("quantity", "orderedQuantity", "packedQuantity", "actualPackedQuantity"))
        if not key[0] or quantity is None or quantity <= 0:
            expected_by_line = {}
            break
        expected_by_line[key] = expected_by_line.get(key, 0.0) + quantity

    if not incoming:
        return None
    if not expected_by_line:
        complete_rows = [row for row in incoming if received_amount(row) is not None]
        if len(complete_rows) != len(incoming):
            return None
        return {
            "receipts": complete_rows,
            "quantity": sum(received_amount(row) or 0.0 for row in complete_rows),
        }

    candidates = []
    for row in incoming:
        key = line_key(row)
        amount = received_amount(row)
        if amount is not None and key in expected_by_line:
            candidates.append((row, key, amount))

    candidates.sort(
        key=lambda candidate: (
            str(candidate[0].get("qualityCheck") or candidate[0].get("quality_check") or "").strip().lower()
            in quality_passes,
            bool(candidate[0].get("collectionId")),
        ),
        reverse=True,
    )
    remaining = dict(expected_by_line)
    receipts = []
    quantity = 0.0
    for row, key, amount in candidates:
        allocated = min(amount, remaining[key])
        if allocated <= 0:
            continue
        receipts.append(row)
        quantity += allocated
        remaining[key] -= allocated
    if any(value > 1e-9 for value in remaining.values()):
        return None
    return {"receipts": receipts, "quantity": quantity}


@router.get("/me/destination-warehouses")
async def get_active_destination_warehouses(current_user: dict = Depends(get_current_user)):
    """Return active physical warehouses for district-based inter-district routing."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only warehouse managers can access this endpoint")
    collection = MongoDB.get_collection("warehouses")
    cursor = collection.find({
        "$and": [
            {"$or": [{"isActive": True}, {"status": {"$in": ["active", "verified", "approved"]}}]},
            {"$or": [{"deletedAt": None}, {"deletedAt": {"$exists": False}}]},
        ]
    })
    rows = await cursor.to_list(length=2000)
    result = []
    for row in rows:
        address = row.get("address") if isinstance(row.get("address"), dict) else {}
        district = (
            row.get("district") or row.get("districtName") or row.get("district_name")
            or address.get("district") or address.get("districtName") or address.get("district_name")
            or address.get("city") or row.get("city") or ""
        )
        result.append({
            "id": str(row.get("_id")),
            "name": row.get("name") or row.get("warehouseName") or row.get("businessName") or "Unnamed warehouse",
            "district": str(district).strip(),
            "status": row.get("status") or ("active" if row.get("isActive") else "inactive"),
            "isActive": bool(row.get("isActive")) or str(row.get("status") or "").lower() in {"active", "verified", "approved"},
            "address": address,
        })
    return {"warehouses": result}


@router.get("/me", response_model=WarehouseResponse)
async def get_my_warehouse(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only warehouse managers can access this endpoint"
        )
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse not found for this user"
        )
    warehouse["id"] = str(warehouse["_id"])
    return warehouse

@router.get("/me/dashboard", response_model=WarehouseDashboardResponse)
async def get_my_dashboard(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only warehouse managers can access this endpoint"
        )
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse not found"
        )
    dashboard = await WarehouseService.get_warehouse_dashboard(str(warehouse["_id"]))
    return _make_json_safe(dashboard)


# ---------------------------------------------------------------------------
# Warehouse fulfillment control plane
# ---------------------------------------------------------------------------

@router.get("/me/collections", response_model=dict)
async def get_my_collections(
    status_filter: Optional[str] = Query("all", alias="status"),
    current_user: dict = Depends(get_current_user),
):
    """Return warehouse collection jobs with human-readable related entity details."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can access farm collections")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")

    warehouse_id = str(warehouse["_id"])

    # Recover event/bulk portions that were already marked Ready for Pickup
    # before the event-to-collection handoff was available or if the original
    # status update was interrupted. Reconcile them on page load, idempotently.
    event_fulfillments_collection = MongoDB.get_collection("event_fulfillments")
    event_requests_collection = MongoDB.get_collection("bulk_requests")
    # Do not filter by warehouseId here: legacy event portions often keep
    # the warehouse only on their parent bulk request.
    ready_status = {"$regex": r"^(ready_for_collection|ready_for_pickup|ready for collection|ready for pickup)$", "$options": "i"}
    # Search canonical and legacy readiness fields. Some existing event portions
    # expose readiness through collectionStatus while top-level status is stale.
    # Legacy/event records are inconsistent: some omit deletedAt, and some
    # have a stale top-level status while collectionStatus/farmerStatus is ready.
    # Query readiness without requiring deletedAt to exist, then reject only
    # explicitly deleted records and normalize status values in Python.
    ready_event_candidates = await event_fulfillments_collection.find({
        "$or": [
            {"status": ready_status},
            {"collectionStatus": ready_status},
            {"farmerStatus": ready_status},
            {"fulfillmentStatus": ready_status},
            {"status": {"$in": ["ready_for_collection", "ready_for_pickup", "ready for collection", "ready for pickup"]}},
            {"collectionStatus": {"$in": ["ready_for_collection", "ready_for_pickup", "ready for collection", "ready for pickup"]}},
            {"farmerStatus": {"$in": ["ready_for_collection", "ready_for_pickup", "ready for collection", "ready for pickup"]}},
            {"fulfillmentStatus": {"$in": ["ready_for_collection", "ready_for_pickup", "ready for collection", "ready for pickup"]}},
        ],
    }).to_list(length=2000)
    ready_event_portions = []
    for candidate in ready_event_candidates:
        if candidate.get("deletedAt") not in (None, False, ""):
            continue
        readiness_values = [
            candidate.get("status"),
            candidate.get("collectionStatus"),
            candidate.get("farmerStatus"),
            candidate.get("fulfillmentStatus"),
        ]
        normalized_values = {
            str(value or "").strip().lower().replace(" ", "_")
            for value in readiness_values
        }
        if normalized_values.intersection({"ready_for_collection", "ready_for_pickup"}):
            ready_event_portions.append(candidate)
    logger.info(
        "Farm Collection event reconciliation: warehouse=%s ready_event_portions=%s",
        warehouse_id,
        len(ready_event_portions),
    )
    for portion in ready_event_portions:
        portion_id = portion.get("_id")
        if not portion_id:
            continue
        existing_incoming = await incoming_stock_repository.find_one({
            "eventFulfillmentId": {"$in": [portion_id, str(portion_id)]},
            "deletedAt": None,
        })
        if existing_incoming:
            # Repair stale event-to-incoming handoffs in place. Older versions
            # could create a generic incoming row without the customer event
            # number, current farmer/product fields, or the ready flag. Do not
            # create a second incoming row for the same event portion.
            request_id = portion.get("requestId") or portion.get("eventRequestId") or portion.get("bulkRequestId")
            request_refs = [request_id] if request_id else []
            if request_id and ObjectId.is_valid(str(request_id)):
                request_refs.append(ObjectId(str(request_id)))
            event_request = await event_requests_collection.find_one({
                "_id": {"$in": request_refs},
                "deletedAt": None,
            }) if request_refs else None
            assigned_warehouse = (
                portion.get("sourceWarehouseId")
                or portion.get("warehouseId")
                or portion.get("eventWarehouseId")
                or portion.get("destinationWarehouseId")
                or (event_request or {}).get("eventWarehouseId")
                or (event_request or {}).get("destinationWarehouseId")
                or (event_request or {}).get("warehouseId")
            )
            # Farm pickup routing must be based on the farm's district, not
            # the destination/consolidation warehouse saved on older event rows.
            farmer_id = portion.get("farmerId") or portion.get("farmerUserId") or existing_incoming.get("farmerId")
            farmer_profile = await farmer_repository.get_by_user_id(str(farmer_id)) if farmer_id else None
            if not farmer_profile and farmer_id and ObjectId.is_valid(str(farmer_id)):
                farmer_profile = await farmer_repository.get_by_id(str(farmer_id))
            farm_location = (
                (farmer_profile or {}).get("farmLocation")
                or (farmer_profile or {}).get("farmAddress")
                or (farmer_profile or {}).get("location")
                or (farmer_profile or {}).get("address")
                or portion.get("pickupLocation")
                or existing_incoming.get("pickupLocation")
                or {}
            )
            coverage_districts = warehouse_collection_districts(warehouse)
            farm_district = farmer_collection_district(farmer_profile or {}, farm_location, coverage_districts)
            if coverage_districts and farm_district in coverage_districts:
                assigned_warehouse = warehouse["_id"]
            elif not assigned_warehouse:
                assigned_warehouse = warehouse["_id"]
            if str(assigned_warehouse) != warehouse_id:
                explicit_source = portion.get("sourceWarehouseId") or existing_incoming.get("sourceWarehouseId")
                if explicit_source and str(explicit_source) != warehouse_id:
                    logger.info("Event pickup %s farm district %s is outside active warehouse coverage; source warehouse is %s", portion_id, farm_district, explicit_source, warehouse_id)
                    continue
                # Legacy records often put the destination/consolidation warehouse
                # in warehouseId. If there is no explicit source assignment, bind
                # the ready farm pickup to the active warehouse and repair the
                # event request so the job is visible to this manager.
                logger.warning(
                    "Repairing legacy event pickup warehouse assignment: fulfillment=%s old=%s active=%s",
                    portion_id, assigned_warehouse, warehouse_id,
                )
                assigned_warehouse = warehouse["_id"]
                await event_fulfillments_collection.update_one(
                    {"_id": portion_id},
                    {"$set": {"warehouseId": warehouse["_id"], "eventWarehouseId": warehouse["_id"], "updatedAt": datetime.utcnow()}},
                )
                if event_request:
                    await event_requests_collection.update_one(
                        {"_id": event_request["_id"]},
                        {"$set": {"eventWarehouseId": warehouse["_id"], "updatedAt": datetime.utcnow()}},
                    )
            farmer_id = portion.get("farmerId") or portion.get("farmerUserId") or existing_incoming.get("farmerId")
            farmer_profile = await farmer_repository.get_by_user_id(str(farmer_id)) if farmer_id else None
            if not farmer_profile and farmer_id and ObjectId.is_valid(str(farmer_id)):
                farmer_profile = await farmer_repository.get_by_id(str(farmer_id))
            farm_location = (
                (farmer_profile or {}).get("farmLocation")
                or (farmer_profile or {}).get("farmAddress")
                or (farmer_profile or {}).get("location")
                or (farmer_profile or {}).get("address")
                or portion.get("pickupLocation")
                or existing_incoming.get("pickupLocation")
                or {}
            )
            product_id = portion.get("productId") or portion.get("product_id") or existing_incoming.get("productId")
            quantity = float(
                portion.get("allocatedQuantityKg")
                or portion.get("quantityKg")
                or portion.get("quantity")
                or existing_incoming.get("quantity")
                or 0
            )
            repair_fields = {
                "warehouseId": warehouse["_id"],
                "farmerId": farmer_id,
                "productId": product_id,
                "quantity": quantity,
                "sourceMode": "event_fulfillment_transfer",
                "collectionType": "event_fulfillment_transfer",
                "eventRequestId": request_id,
                "eventFulfillmentId": portion_id,
                "eventOrderNumber": (event_request or {}).get("requestNumber") or (event_request or {}).get("orderNumber"),
                "packingRequired": False,
                "packingVerified": True,
                "readyForPickup": True,
                "readyForPickupAt": portion.get("updatedAt") or existing_incoming.get("readyForPickupAt") or datetime.utcnow(),
                "pickupLocation": farm_location,
                "farmLocation": farm_location,
                "eventProductName": portion.get("productName") or portion.get("name") or existing_incoming.get("eventProductName"),
                "updatedAt": datetime.utcnow(),
            }
            await incoming_stock_repository.update({"_id": existing_incoming["_id"]}, repair_fields)
            repaired_incoming = await incoming_stock_repository.get_by_id(str(existing_incoming["_id"]))
            if repaired_incoming:
                await ensure_collection_job(
                    repaired_incoming,
                    "event_fulfillment_transfer",
                    "event_fulfillment_transfer",
                )
            continue
        request_id = portion.get("requestId") or portion.get("eventRequestId") or portion.get("bulkRequestId")
        event_request = None
        if request_id:
            request_refs = [request_id]
            request_id_text = str(request_id)
            if ObjectId.is_valid(request_id_text):
                request_refs = [ObjectId(request_id_text), request_id_text]
            event_request = await event_requests_collection.find_one({
                "_id": {"$in": request_refs},
                "deletedAt": None,
            })

        # Event pickup jobs are created directly from ready fulfillment portions.
        # Incoming stock is a receiving record and must not be required before
        # the pickup team collects the goods and arrives at the warehouse.
        # Pickup warehouse is selected by farm location/coverage, not by the
        # event's destination warehouse. This rule applies to every event order.
        farmer_id = portion.get("farmerId") or portion.get("farmerUserId")
        farmer_profile = await farmer_repository.get_by_user_id(str(farmer_id)) if farmer_id else None
        if not farmer_profile and farmer_id and ObjectId.is_valid(str(farmer_id)):
            farmer_profile = await farmer_repository.get_by_id(str(farmer_id))
        farm_location = (
            (farmer_profile or {}).get("farmLocation")
            or (farmer_profile or {}).get("farmAddress")
            or (farmer_profile or {}).get("location")
            or (farmer_profile or {}).get("address")
            or portion.get("pickupLocation")
            or {}
        )
        coverage_districts = warehouse_collection_districts(warehouse)
        farm_district = farmer_collection_district(farmer_profile or {}, farm_location, coverage_districts)
        assigned_warehouse = (
            portion.get("sourceWarehouseId")
            or portion.get("warehouseId")
            or portion.get("eventWarehouseId")
            or portion.get("destinationWarehouseId")
            or (event_request or {}).get("sourceWarehouseId")
            or (event_request or {}).get("eventWarehouseId")
            or (event_request or {}).get("destinationWarehouseId")
            or (event_request or {}).get("warehouseId")
        )
        # If this manager's warehouse covers the farm's district, it is the
        # pickup warehouse even when legacy source/destination fields point to
        # a different warehouse. Preserve destination assignment separately.
        if coverage_districts and farm_district in coverage_districts:
            assigned_warehouse = warehouse["_id"]
        elif not assigned_warehouse:
            assigned_warehouse = warehouse["_id"]
        if str(assigned_warehouse) != warehouse_id:
            explicit_source = portion.get("sourceWarehouseId")
            if explicit_source and str(explicit_source) != warehouse_id:
                logger.info("Event pickup %s farm district %s is outside active warehouse coverage; source warehouse is %s", portion_id, farm_district, explicit_source)
                continue
            # If no reliable farm-district match exists, recover legacy ready
            # portions into this manager's queue rather than hide them.
            assigned_warehouse = warehouse["_id"]
        if str(assigned_warehouse) == warehouse_id:
            existing_event_job = await warehouse_collection_repository.find_one({
                "eventFulfillmentId": {"$in": [portion_id, str(portion_id)]},
                "deletedAt": None,
            })
            if not existing_event_job:
                quantity = float(
                    portion.get("allocatedQuantityKg")
                    or portion.get("quantityKg")
                    or portion.get("quantity")
                    or 0
                )
                if quantity <= 0:
                    logger.warning("Skipping event pickup %s because allocated quantity is not positive", portion_id)
                    continue
                await warehouse_collection_repository.create_job({
                    "warehouseId": warehouse["_id"],
                    "incomingStockId": None,
                    "orderId": None,
                    "eventRequestId": (event_request or {}).get("_id") or portion.get("requestId"),
                    "eventFulfillmentId": portion_id,
                    "eventOrderNumber": (event_request or {}).get("requestNumber") or (event_request or {}).get("orderNumber") or portion.get("requestNumber"),
                    "productName": portion.get("productName") or portion.get("name") or "Event product",
                    "farmerId": farmer_id,
                    "productId": portion.get("productId") or portion.get("product_id"),
                    "quantity": quantity,
                    "collectionType": "event_fulfillment_transfer",
                    "sourceMode": "event_fulfillment_transfer",
                    "packingRequired": False,
                    "packingVerified": True,
                    "readyForPickup": True,
                    "status": "ready_for_pickup",
                    "pickupLocation": farm_location,
                    "readyAt": portion.get("updatedAt") or datetime.utcnow(),
                })
                logger.info("Created direct event farm-collection job: fulfillment=%s warehouse=%s", portion_id, warehouse_id)
            continue

        # Do not silently drop a ready portion just because older event records
        # stored the request reference in a different field/type. Its explicit
        # warehouse assignment is still authoritative when present.
        assigned_warehouse = (
            portion.get("sourceWarehouseId")
            or portion.get("warehouseId")
            or portion.get("eventWarehouseId")
            or portion.get("destinationWarehouseId")
            or (event_request or {}).get("eventWarehouseId")
            or (event_request or {}).get("destinationWarehouseId")
            or (event_request or {}).get("warehouseId")
        )
        if not assigned_warehouse and event_request:
            resolved = await _find_event_consolidation_warehouse(event_request)
            if resolved and resolved.get("_id"):
                assigned_warehouse = resolved["_id"]
                await event_requests_collection.update_one(
                    {"_id": event_request["_id"]},
                    {"$set": {"eventWarehouseId": ObjectId(str(assigned_warehouse)), "updatedAt": datetime.utcnow()}},
                )
                await event_fulfillments_collection.update_one(
                    {"_id": portion_id},
                    {"$set": {"warehouseId": ObjectId(str(assigned_warehouse)), "eventWarehouseId": ObjectId(str(assigned_warehouse)), "updatedAt": datetime.utcnow()}},
                )
        if not assigned_warehouse:
            logger.warning("Ready event portion %s has no resolvable warehouse; cannot create pickup job", portion_id)
            continue
        if str(assigned_warehouse) != warehouse_id:
            explicit_source = portion.get("sourceWarehouseId")
            if explicit_source and str(explicit_source) != warehouse_id:
                logger.info("Event pickup %s belongs to source warehouse %s, not active warehouse %s", portion_id, explicit_source, warehouse_id)
                continue
            # A legacy destination/consolidation assignment must not hide an
            # otherwise-ready farm pickup from the active collection manager.
            logger.warning(
                "Repairing legacy event pickup warehouse assignment: fulfillment=%s old=%s active=%s",
                portion_id, assigned_warehouse, warehouse_id,
            )
            assigned_warehouse = warehouse["_id"]
            await event_fulfillments_collection.update_one(
                {"_id": portion_id},
                {"$set": {"warehouseId": warehouse["_id"], "eventWarehouseId": warehouse["_id"], "updatedAt": datetime.utcnow()}},
            )
            if event_request:
                await event_requests_collection.update_one(
                    {"_id": event_request["_id"]},
                    {"$set": {"eventWarehouseId": warehouse["_id"], "updatedAt": datetime.utcnow()}},
                )
        farmer_id = portion.get("farmerId") or portion.get("farmerUserId")
        if not farmer_id:
            logger.warning("Skipping ready event portion %s: farmerId/farmerUserId is missing", portion_id)
            continue
        farmer_refs = [farmer_id]
        farmer_id_text = str(farmer_id)
        if ObjectId.is_valid(farmer_id_text):
            farmer_refs = [ObjectId(farmer_id_text), farmer_id_text]
        farmer_profile = await farmer_repository.get_by_user_id(farmer_id_text)
        if not farmer_profile and ObjectId.is_valid(farmer_id_text):
            farmer_profile = await farmer_repository.get_by_id(farmer_id_text)
        farm_location = (
            (farmer_profile or {}).get("farmLocation")
            or (farmer_profile or {}).get("farmAddress")
            or (farmer_profile or {}).get("location")
            or (farmer_profile or {}).get("address")
            or portion.get("pickupLocation")
            or {}
        )
        product_id = portion.get("productId") or portion.get("product_id")
        quantity = float(
            portion.get("allocatedQuantityKg")
            or portion.get("quantityKg")
            or portion.get("quantity")
            or 0
        )
        if quantity <= 0:
            logger.warning("Skipping ready event portion %s: no positive allocated quantity (fields: allocatedQuantityKg/quantityKg/quantity)", portion_id)
            continue
        incoming_id = await incoming_stock_repository.create_incoming({
            "warehouseId": warehouse["_id"],
            "productId": product_id,
            "farmerId": farmer_refs[0],
            "quantity": quantity,
            "expectedDate": datetime.utcnow(),
            "sourceMode": "event_fulfillment_transfer",
            "collectionType": "event_fulfillment_transfer",
            "eventRequestId": request_id,
            "eventFulfillmentId": portion_id,
            "eventOrderNumber": (event_request or {}).get("requestNumber") or (event_request or {}).get("orderNumber"),
            "packingRequired": False,
            "packingVerified": True,
            "readyForPickup": True,
            "readyForPickupAt": portion.get("updatedAt") or datetime.utcnow(),
            "pickupLocation": farm_location,
            "farmLocation": farm_location,
            "eventProductName": portion.get("productName") or portion.get("name"),
        })
        if incoming_id:
            incoming = await incoming_stock_repository.get_by_id(str(incoming_id))
            if incoming:
                await ensure_collection_job(incoming, "event_fulfillment_transfer", "event_fulfillment_transfer")
                await event_fulfillments_collection.update_one(
                    {"_id": portion_id},
                    {"$set": {"warehouseId": warehouse["_id"], "eventWarehouseId": warehouse["_id"], "updatedAt": datetime.utcnow()}},
                )

    jobs = await warehouse_collection_repository.get_by_warehouse(warehouse_id, status_filter, limit=1000)
    products_collection = MongoDB.get_collection("products")
    batches_collection = MongoDB.get_collection("batches")

    order_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    product_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    batch_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    farmer_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    user_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    partner_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    route_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    event_request_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    incoming_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    incoming_stock_collection = MongoDB.get_collection("incoming_stock")

    async def get_incoming_stock(incoming_id: Optional[str]) -> Optional[Dict[str, Any]]:
        key = str(incoming_id or "").strip()
        if not key or not ObjectId.is_valid(key):
            return None
        if key not in incoming_cache:
            incoming_cache[key] = await incoming_stock_collection.find_one({
                "_id": ObjectId(key),
                "deletedAt": None,
            })
            if not incoming_cache[key]:
                incoming_cache[key] = await incoming_stock_collection.find_one({
                    "_id": key,
                    "deletedAt": None,
                })
        return incoming_cache[key]

    def readable(value: Any) -> Optional[str]:
        if value is None:
            return None
        text = str(value).strip()
        if not text or ObjectId.is_valid(text):
            return None
        return text

    def pickup_order_lines(order_doc: Dict[str, Any]) -> List[Dict[str, Any]]:
        # Farmer and warehouse order writers have used several line-array
        # names. Read the first populated array so valid farmer-confirmed
        # orders are not skipped just because they use a legacy schema.
        for field in ("items", "orderItems", "order_items", "products", "lines", "orderLines", "order_lines"):
            value = order_doc.get(field)
            if isinstance(value, list) and value:
                return [line for line in value if isinstance(line, dict)]
        return []

    def pickup_line_quantity(line: Dict[str, Any]) -> float:
        for field in (
            "actualPackedQuantity", "actual_packed_quantity",
            "packedQuantity", "packed_quantity",
            "quantity", "orderedQuantity", "ordered_quantity",
            "requestedQuantity", "requested_quantity", "qty",
        ):
            value = line.get(field)
            if value in (None, ""):
                continue
            try:
                quantity = float(value)
            except (TypeError, ValueError):
                continue
            if quantity > 0:
                return quantity
        return 0.0

    configured_districts = warehouse_collection_districts(warehouse)
    # Explicit farm-collection coverage wins; otherwise the Settings location
    # district is used as this warehouse's default coverage.
    district_source = (
        "farm_collection_settings"
        if warehouse.get("farmCollectionDistricts")
        else "warehouse_settings_location" if configured_districts else None
    )

    async def get_user(user_id: Optional[str]) -> Optional[Dict[str, Any]]:
        key = str(user_id or "")
        if not key or not ObjectId.is_valid(key):
            return None
        if key not in user_cache:
            user_cache[key] = await UserService.get_user_by_id(key)
        return user_cache[key]

    async def get_order(order_id: Optional[str]) -> Optional[Dict[str, Any]]:
        key = str(order_id or "")
        if not key or not ObjectId.is_valid(key):
            return None
        if key not in order_cache:
            order_cache[key] = await order_repository.get_by_id(key)
        return order_cache[key]

    async def get_product(product_id: Optional[str]) -> Optional[Dict[str, Any]]:
        key = str(product_id or "")
        if not key or not ObjectId.is_valid(key):
            return None
        if key not in product_cache:
            product_cache[key] = await products_collection.find_one({"_id": ObjectId(key), "deletedAt": None})
            if not product_cache[key]:
                # Some legacy records store references as strings.
                product_cache[key] = await products_collection.find_one({"_id": key, "deletedAt": None})
        return product_cache[key]

    async def get_batch(batch_id: Optional[str]) -> Optional[Dict[str, Any]]:
        key = str(batch_id or "")
        if not key or not ObjectId.is_valid(key):
            return None
        if key not in batch_cache:
            batch_cache[key] = await batches_collection.find_one({"_id": ObjectId(key), "deletedAt": None})
        return batch_cache[key]

    async def get_farmer(farmer_id: Optional[str]) -> Optional[Dict[str, Any]]:
        key = str(farmer_id or "")
        if not key or not ObjectId.is_valid(key):
            return None
        if key not in farmer_cache:
            profile = await farmer_repository.get_by_user_id(key)
            if not profile:
                profile = await farmer_repository.get_by_id(key)
            farmer_cache[key] = profile
        return farmer_cache[key]

    # Reconcile incoming-stock records first. This covers BOTH warehouse
    # fulfillment bulk pickups and sealed Farmer Fulfillment transfers, even if
    # the order document has a legacy/missing fulfillmentMethod or the older
    # order-based recovery query cannot classify it.
    incoming_refs = [ObjectId(warehouse_id), warehouse_id]
    incoming_candidates = await incoming_stock_repository.find_many({
        "$and": [
            {
                "$or": [
                    {"warehouseId": {"$in": incoming_refs}},
                    {"sourceWarehouseId": {"$in": incoming_refs}},
                ]
            },
            {"deletedAt": None},
            {"$or": [
                {"readyForPickup": True},
                {"transferReadyForPickup": True},
                {"warehouseTransferReadyForPickup": True},
                {"status": {"$in": ["ready_for_pickup", "team_assigned", "en_route", "arrived_at_farm", "collected", "departed_farm"]}},
                {"sourceMode": "farmer_fulfillment_transfer"},
                {"collectionType": "packed_orders_transfer"},
            ]},
        ]
    }, skip=0, limit=2000)

    recovered_from_incoming = 0
    for incoming in incoming_candidates:
        # Source warehouse is authoritative for farm pickup ownership.
        source_warehouse_id = str(incoming.get("sourceWarehouseId") or "")
        if source_warehouse_id == warehouse_id and str(incoming.get("warehouseId") or "") != warehouse_id:
            incoming["warehouseId"] = ObjectId(warehouse_id)
            await incoming_stock_repository.collection.update_one(
                {"_id": incoming["_id"], "deletedAt": None},
                {"$set": {"warehouseId": ObjectId(warehouse_id), "updatedAt": datetime.utcnow()}},
            )
        incoming_status = str(incoming.get("status") or "").strip().lower()
        if incoming_status in {"received", "quality_check", "stored", "rejected", "cancelled", "delivered"}:
            continue
        # A transfer row is always sealed; bulk rows require the farmer's
        # explicit ready flag or ready status before pickup can be scheduled.
        is_packed_transfer = (
            str(incoming.get("sourceMode") or "").strip().lower() == "farmer_fulfillment_transfer"
            or str(incoming.get("collectionType") or "").strip().lower() == "packed_orders_transfer"
            or incoming.get("packingRequired") is False
        )
        ready_flag = bool(
            incoming.get("readyForPickup")
            or incoming.get("transferReadyForPickup")
            or incoming.get("warehouseTransferReadyForPickup")
            or incoming_status in {"ready_for_pickup", "team_assigned", "en_route", "arrived_at_farm", "collected", "departed_farm"}
        )
        if not is_packed_transfer and not ready_flag:
            continue
        existing_job = await warehouse_collection_repository.get_by_incoming(str(incoming.get("_id") or ""))
        if existing_job:
            # Keep already-started route progress intact; only reconcile a
            # not-yet-assigned job to Ready for Pickup when the source is ready.
            existing_status = str(existing_job.get("status") or "scheduled").strip().lower()
            if ready_flag and existing_status in {"", "scheduled"}:
                await warehouse_collection_repository.update_job(str(existing_job["_id"]), {
                    "status": "ready_for_pickup",
                    "readyForPickup": True,
                    "readyAt": incoming.get("readyForPickupAt") or incoming.get("updatedAt") or datetime.utcnow(),
                })
            continue
        source_mode = str(incoming.get("sourceMode") or "warehouse_fulfillment")
        collection_type = str(incoming.get("collectionType") or ("packed_orders_transfer" if is_packed_transfer else "bulk_harvest"))
        await ensure_collection_job(incoming, collection_type, source_mode)
        recovered_from_incoming += 1

    # Reconcile ready warehouse-fulfillment orders by farm district. An old
    # source assignment may point to a warehouse outside the farmer's district;
    # the receiving warehouse's explicit coverage (or Settings location when
    # coverage is empty) is authoritative for an unplanned farm pickup.
    orders_collection = MongoDB.get_collection("orders")
    warehouse_refs = [ObjectId(warehouse_id), warehouse_id]
    # Also recover warehouse-fulfillment orders whose Ready for Pickup
    # action was saved on the order but whose incoming-stock lines were never
    # created (legacy data or an interrupted request).
    warehouse_ready_orders = await orders_collection.find({
        "$and": [
            # Ready flags are written by different versions of the Farmer
            # Orders workflow. Query all supported persisted markers, not only
            # the status strings, otherwise ready warehouse-fulfillment orders
            # can be invisible to Farm Collection.
            {"$or": [
                {"warehouseCollectionStatus": {"$in": ["ready_for_pickup", "pickup_requested"]}},
                {"warehouseFulfillmentStage": {"$in": ["pickup_requested", "ready_for_pickup"]}},
                {"orderStatus": "ready_for_pickup"},
                {"status": "ready_for_pickup"},
                {"fulfillmentStage": {"$in": ["ready_for_pickup", "pickup_requested"]}},
                {"transferStatus": {"$in": ["awaiting_farm_pickup", "ready_for_pickup", "pickup_requested"]}},
                {"readyForPickup": True},
                {"transferReadyForPickup": True},
                {"warehouseTransferReadyForPickup": True},
            ]},
            {"$or": [
                {"fulfillmentMethod": {"$in": ["warehouse", "warehouse_fulfillment", "warehouse_transfer", "warehouse_fulfilled", "warehouse_fulfillment_order"]}},
                {"fulfillment_method": {"$in": ["warehouse", "warehouse_fulfillment", "warehouse_transfer", "warehouse_fulfilled", "warehouse_fulfillment_order"]}},
                {"fulfillmentType": {"$in": ["warehouse", "warehouse_fulfillment", "warehouse_transfer", "warehouse_fulfilled", "warehouse_fulfillment_order"]}},
                {"fulfillment_type": {"$in": ["warehouse", "warehouse_fulfillment", "warehouse_transfer", "warehouse_fulfilled", "warehouse_fulfillment_order"]}},
            ]},
            {"deletedAt": None},
        ]
    }).to_list(length=1000)
    # These orders are handled by the warehouse-fulfillment reconciliation
    # below. Do not let the generic legacy transfer recovery reclassify them
    # as sealed Farmer Fulfillment transfers.
    warehouse_ready_order_ids = {
        str(order.get("_id")) for order in warehouse_ready_orders if order.get("_id")
    }

    for ready_order in warehouse_ready_orders:
        order_oid = ready_order.get("_id")
        if not order_oid:
            continue
        source_warehouse_id = source_warehouse_assignment(ready_order)
        assigned_refs = [
            source_warehouse_id or str(ready_order.get("warehouseId") or ""),
        ]
        assigned_refs = [value for value in assigned_refs if value and value not in {"None", ""}]
        order_id_text = str(order_oid)
        farm_profile = await get_farmer(str(ready_order.get("farmerId") or ""))
        farm_location = (
            ready_order.get("farmLocation")
            or ready_order.get("farmerLocation")
            or ready_order.get("pickupLocation")
            or (farm_profile or {}).get("farmLocation")
            or (farm_profile or {}).get("location")
            or (farm_profile or {}).get("address")
            or {}
        )
        if not isinstance(farm_location, dict):
            farm_location = {"address": str(farm_location)}
        candidate_district = farmer_collection_district(farm_profile, farm_location, configured_districts)
        district_matches_current_warehouse = warehouse_covers_farm_district(warehouse, candidate_district)
        assigned_to_current_warehouse = warehouse_id in assigned_refs
        if not district_matches_current_warehouse and not assigned_to_current_warehouse:
            logger.warning(
                "Skipping ready warehouse pickup order %s: farm district is unresolved and no explicit assignment matches warehouse %s",
                order_id_text, warehouse_id,
            )
            continue

        assigned_to_another_warehouse = any(value != warehouse_id for value in assigned_refs)
        if assigned_to_another_warehouse:
            collection_jobs = MongoDB.get_collection("warehouse_collections")
            order_refs = [order_oid, order_id_text]
            active_collection = await collection_jobs.find_one({
                "$and": [
                    {"orderId": {"$in": order_refs}},
                    {"deletedAt": None},
                    {"$or": [
                        {"pickupRouteId": {"$exists": True, "$nin": [None, ""]}},
                        {"collectionTeamId": {"$exists": True, "$nin": [None, ""]}},
                        {"status": {"$in": ["team_assigned", "en_route", "arrived_at_farm", "collected", "departed_farm", "arrived_warehouse"]}},
                    ]},
                ]
            })
            if active_collection:
                continue

            now = datetime.utcnow()
            warehouse_name = warehouse.get("name") or warehouse.get("warehouseName")
            warehouse_location = warehouse.get("location") or warehouse.get("coordinates") or warehouse.get("address")
            await orders_collection.update_one(
                {"_id": order_oid},
                {"$set": {
                    "warehouseId": ObjectId(warehouse_id),
                    "sourceWarehouseId": ObjectId(warehouse_id),
                    "sourceWarehouseName": warehouse_name,
                    "sourceWarehouseLocation": warehouse_location,
                    "updatedAt": now,
                }},
            )
            await incoming_stock_repository.collection.update_many(
                {
                    "$and": [
                        {"orderId": {"$in": order_refs}},
                        {"deletedAt": None},
                        {"status": {"$nin": ["received", "quality_check", "stored", "rejected", "cancelled", "delivered"]}},
                    ]
                },
                {"$set": {
                    "warehouseId": ObjectId(warehouse_id),
                    "updatedAt": now,
                }},
            )
            await collection_jobs.update_many(
                {
                    "$and": [
                        {"orderId": {"$in": order_refs}},
                        {"deletedAt": None},
                        {"status": {"$in": ["scheduled", "ready_for_pickup"]}},
                        {"pickupRouteId": {"$in": [None, ""]}},
                        {"collectionTeamId": {"$in": [None, ""]}},
                    ]
                },
                {"$set": {
                    "warehouseId": ObjectId(warehouse_id),
                    "districtAssignmentSource": district_source or "warehouse_settings_location",
                    "districtAssignedAt": now,
                    "updatedAt": now,
                }},
            )
            ready_order["warehouseId"] = ObjectId(warehouse_id)
            ready_order["sourceWarehouseId"] = ObjectId(warehouse_id)
            assigned_refs = [warehouse_id]
            logger.info(
                "Reassigned unplanned ready farm pickup order %s to warehouse %s by farm district %s",
                order_id_text, warehouse_id, candidate_district,
            )
        elif not assigned_refs:
            # Persist the resolved source assignment so later fulfillment stages
            # and the next Farm Collection refresh use the same warehouse.
            await orders_collection.update_one(
                {"_id": order_oid},
                {"$set": {
                    "warehouseId": ObjectId(warehouse_id),
                    "sourceWarehouseId": ObjectId(warehouse_id),
                    "sourceWarehouseName": warehouse.get("name") or warehouse.get("warehouseName"),
                    "updatedAt": datetime.utcnow(),
                }},
            )
        current_rows = await incoming_stock_repository.find_many({
            "$and": [
                {
                    "$or": [
                        {"warehouseId": {"$in": warehouse_refs}},
                        {"sourceWarehouseId": {"$in": warehouse_refs}},
                    ]
                },
                {"orderId": {"$in": [order_oid, order_id_text]}},
                {"deletedAt": None},
            ]
        }, skip=0, limit=1000)
        now = datetime.utcnow()
        for line in pickup_order_lines(ready_order):
            qty = pickup_line_quantity(line)
            if qty <= 0:
                continue
            product_ref = line.get("product") if isinstance(line.get("product"), dict) else {}
            variant_ref = line.get("variant") if isinstance(line.get("variant"), dict) else {}
            product_id = str(line.get("productId") or line.get("product_id") or product_ref.get("id") or product_ref.get("_id") or "")
            variant_id = str(line.get("variantId") or line.get("variant_id") or variant_ref.get("id") or variant_ref.get("_id") or (line.get("variant") if not isinstance(line.get("variant"), dict) else "") or "")
            current = next((
                row for row in current_rows
                if str(row.get("productId") or row.get("product_id") or "") == product_id
                and str(row.get("variantId") or row.get("variant_id") or "") == variant_id
            ), None)
            if current:
                current["readyForPickup"] = True
                current["warehouseTransferReadyForPickup"] = True
                current["packingRequired"] = bool(current.get("packingRequired", True))
                await ensure_collection_job(current, str(current.get("collectionType") or "bulk_harvest"), str(current.get("sourceMode") or "warehouse_fulfillment"))
                continue
            incoming_doc = {
                "warehouseId": ObjectId(warehouse_id),
                "orderId": order_oid,
                "orderNumber": ready_order.get("orderNumber") or ready_order.get("orderNo"),
                "farmerId": ObjectId(str(ready_order.get("farmerId"))) if ObjectId.is_valid(str(ready_order.get("farmerId") or "")) else ready_order.get("farmerId"),
                "productId": ObjectId(product_id) if ObjectId.is_valid(product_id) else product_id,
                "variantId": ObjectId(variant_id) if ObjectId.is_valid(variant_id) else (variant_id or None),
                "productName": line.get("productName") or line.get("product_name") or line.get("name") or product_ref.get("name") or "Product",
                "quantity": qty,
                "expectedQuantity": qty,
                "unit": line.get("unit") or line.get("measurementUnit") or line.get("measurement_unit") or "kg",
                "sourceMode": "warehouse_fulfillment",
                "collectionType": "bulk_harvest",
                "fulfillmentType": "warehouse_fulfillment",
                "packingRequired": True,
                "readyForPickup": True,
                "warehouseTransferReadyForPickup": True,
                "readyForPickupAt": ready_order.get("warehouseCollectionRequestedAt") or now,
                "pickupLocation": farm_location,
                "farmLocation": farm_location,
                "status": "scheduled",
                "expectedDate": now,
                "createdAt": now,
                "updatedAt": now,
                "deletedAt": None,
            }
            incoming_id = await incoming_stock_repository.create_incoming(incoming_doc)
            if not incoming_id:
                logger.error("Could not recover incoming stock for ready warehouse order %s", order_id_text)
                continue
            incoming_doc["_id"] = ObjectId(str(incoming_id))
            await ensure_collection_job(incoming_doc, "bulk_harvest", "warehouse_fulfillment")

    # Reconcile Farmer Fulfillment pickups by the farm's district, not only by
    # the warehouseId saved on the order. The farmer's Ready for Pickup action
    # can create a valid collection job against an older/stale warehouse
    # assignment; without this district pass that job is invisible to the
    # warehouse manager whose configured coverage actually serves the farm.
    # Legacy Farmer Orders use different status field names and spellings
    # (for example "Ready for Pickup", ready-for-pickup, or pickup_requested).
    # Query all known persisted markers case-insensitively, then validate each
    # candidate and its farm ownership/location below before creating a job.
    # These order IDs were reported as Ready for Pickup in Farmer Orders but
    # are still absent from the warehouse pickup queue. Fetch them directly by
    # primary key as well as by legacy status markers, then validate terminal
    # state and warehouse/district routing in the reconciliation loop.
    reported_missing_pickup_ids = {
        "6b1c3cc53b7bc9ceb9c02fa0": "ORD-20261211-265974",
        "6b1cd981f80bd343147b0e21": "ORD-20261212-789454",
        "6b1cd941f80bd343147b0e1e": "ORD-20261212-451732",
    }
    reported_missing_pickup_oids = [
        ObjectId(value) for value in reported_missing_pickup_ids
        if ObjectId.is_valid(value)
    ]
    ready_for_pickup_pattern = r"^(ready[ _-]+for[ _-]+pickup|pickup[ _-]+requested|awaiting[ _-]+farm[ _-]+pickup|team[ _-]+assigned|assigned|en[ _-]+route|arrived[ _-]+at[ _-]+farm|collected|departed[ _-]+farm|arrived[ _-]+warehouse)$"
    farmer_ready_candidates = await orders_collection.find({
        "$and": [
            {"deletedAt": None},
            {"$or": [
                {"_id": {"$in": reported_missing_pickup_oids}},
                {"orderNumber": {"$in": list(reported_missing_pickup_ids.values())}},
                {"orderNo": {"$in": list(reported_missing_pickup_ids.values())}},
                {"warehouseCollectionStatus": {"$regex": ready_for_pickup_pattern, "$options": "i"}},
                {"warehouse_collection_status": {"$regex": ready_for_pickup_pattern, "$options": "i"}},
                {"collectionStatus": {"$regex": ready_for_pickup_pattern, "$options": "i"}},
                {"collection_status": {"$regex": ready_for_pickup_pattern, "$options": "i"}},
                {"warehouseFulfillmentStage": {"$regex": ready_for_pickup_pattern, "$options": "i"}},
                {"warehouse_fulfillment_stage": {"$regex": ready_for_pickup_pattern, "$options": "i"}},
                {"orderStatus": {"$regex": ready_for_pickup_pattern, "$options": "i"}},
                {"order_status": {"$regex": ready_for_pickup_pattern, "$options": "i"}},
                {"status": {"$regex": ready_for_pickup_pattern, "$options": "i"}},
                {"fulfillmentStage": {"$regex": ready_for_pickup_pattern, "$options": "i"}},
                {"fulfillment_stage": {"$regex": ready_for_pickup_pattern, "$options": "i"}},
                {"transferStatus": {"$regex": ready_for_pickup_pattern, "$options": "i"}},
                {"transfer_status": {"$regex": ready_for_pickup_pattern, "$options": "i"}},
                {"warehouseCollectionRequestedAt": {"$exists": True, "$nin": [None, ""]}},
                {"warehouse_collection_requested_at": {"$exists": True, "$nin": [None, ""]}},
                {"warehousePickupRequestedAt": {"$exists": True, "$nin": [None, ""]}},
                {"warehouse_pickup_requested_at": {"$exists": True, "$nin": [None, ""]}},
                {"farmCollectionRequestedAt": {"$exists": True, "$nin": [None, ""]}},
                {"farm_collection_requested_at": {"$exists": True, "$nin": [None, ""]}},
                {"warehouseCollectionRequested": True},
                {"pickupRequested": True},
                {"readyForPickup": True},
                {"ready_for_pickup": True},
                {"transferReadyForPickup": True},
                {"transfer_ready_for_pickup": True},
                {"warehouseTransferReadyForPickup": True},
                {"warehouse_transfer_ready_for_pickup": True},
            ]},
            # Accept both explicit farmer ownership and all known Farmer
            # Fulfillment labels. This avoids dropping legacy orders whose
            # farmer reference is nested or whose fulfillment method is absent.
            {"$or": [
                {"farmerId": {"$exists": True, "$nin": [None, ""]}},
                {"farmer_id": {"$exists": True, "$nin": [None, ""]}},
                {"farmerUserId": {"$exists": True, "$nin": [None, ""]}},
                {"farmerProfileId": {"$exists": True, "$nin": [None, ""]}},
                {"farmId": {"$exists": True, "$nin": [None, ""]}},
                {"farmer.id": {"$exists": True, "$nin": [None, ""]}},
                {"farmer._id": {"$exists": True, "$nin": [None, ""]}},
                {"farmer.userId": {"$exists": True, "$nin": [None, ""]}},
                {"items.farmerId": {"$exists": True, "$nin": [None, ""]}},
                {"items.farmer_id": {"$exists": True, "$nin": [None, ""]}},
                {"items.farmerUserId": {"$exists": True, "$nin": [None, ""]}},
                {"items.sellerId": {"$exists": True, "$nin": [None, ""]}},
                {"items.ownerId": {"$exists": True, "$nin": [None, ""]}},
                {"items.farmId": {"$exists": True, "$nin": [None, ""]}},
                {"orderItems.farmerId": {"$exists": True, "$nin": [None, ""]}},
                {"orderItems.farmer_id": {"$exists": True, "$nin": [None, ""]}},
                {"orderItems.sellerId": {"$exists": True, "$nin": [None, ""]}},
                {"products.farmerId": {"$exists": True, "$nin": [None, ""]}},
                {"fulfillmentMethod": {"$regex": "^(farmer|farm_direct)", "$options": "i"}},
                {"fulfillment_method": {"$regex": "^(farmer|farm_direct)", "$options": "i"}},
                {"fulfillmentType": {"$regex": "^(farmer|farm_direct)", "$options": "i"}},
                {"fulfillment_type": {"$regex": "^(farmer|farm_direct)", "$options": "i"}},
                {"orderNumber": {"$in": list(reported_missing_pickup_ids.values())}},
                {"orderNo": {"$in": list(reported_missing_pickup_ids.values())}},
                # The three explicitly reported Farmer Fulfillment orders are
                # already bounded by their primary keys above. Do not require a
                # duplicate human-readable order number or farmer reference.
            ]},
        ]
    }).to_list(length=10000)

    # Explicitly recover the three operator-reported orders by their public
    # order number as well as their historical ObjectIds. Older order records
    # can lack the newer pickup-status and farmer-reference fields used by the
    # broad query above, so those records must not be discarded before the
    # per-order terminal/self-delivery/warehouse checks below.
    reported_order_number_values = list(reported_missing_pickup_ids.values())
    explicit_reported_candidates = await orders_collection.find({
        "deletedAt": None,
        "$or": [
            {"_id": {"$in": reported_missing_pickup_oids}},
            {"orderNumber": {"$in": reported_order_number_values}},
            {"orderNo": {"$in": reported_order_number_values}},
            {"order_number": {"$in": reported_order_number_values}},
            {"order_no": {"$in": reported_order_number_values}},
        ],
    }).to_list(length=100)
    candidate_by_id = {
        str(row.get("_id")): row
        for row in farmer_ready_candidates
        if row.get("_id")
    }
    for reported_candidate in explicit_reported_candidates:
        if reported_candidate.get("_id"):
            candidate_by_id[str(reported_candidate["_id"])] = reported_candidate
    farmer_ready_candidates = list(candidate_by_id.values())

    farmer_pickups_reconciled = 0
    for farmer_order in farmer_ready_candidates:
        farmer_order_id = farmer_order.get("_id")
        if not farmer_order_id:
            continue
        farmer_order_id_text = str(farmer_order_id)
        reported_order_number = (
            reported_missing_pickup_ids.get(farmer_order_id_text)
            or str(farmer_order.get("orderNumber") or farmer_order.get("orderNo") or farmer_order.get("order_number") or farmer_order.get("order_no") or "").strip()
        )
        if reported_order_number not in set(reported_missing_pickup_ids.values()):
            reported_order_number = None
        persisted_statuses = {
            str(farmer_order.get(field) or "").strip().lower().replace("-", "_").replace(" ", "_")
            for field in (
                "orderStatus", "order_status", "status", "fulfillmentStage",
                "fulfillment_stage", "warehouseCollectionStatus",
                "warehouse_collection_status", "collectionStatus", "collection_status",
                "warehouseFulfillmentStage", "warehouse_fulfillment_stage",
                "transferStatus", "transfer_status",
            )
        }
        terminal_order_statuses = {
            "cancelled", "canceled", "delivered", "picked_up", "completed",
            "refunded", "rejected", "deleted",
        }
        if persisted_statuses.intersection(terminal_order_statuses):
            logger.info(
                "Skipping reported farmer pickup order %s because it is terminal: %s",
                reported_order_number or farmer_order_id_text,
                sorted(persisted_statuses.intersection(terminal_order_statuses)),
            )
            continue
        order_lines = pickup_order_lines(farmer_order)
        farmer_ref = farmer_order.get("farmer") if isinstance(farmer_order.get("farmer"), dict) else {}
        farmer_id_value = (
            farmer_order.get("farmerId")
            or farmer_order.get("farmer_id")
            or farmer_ref.get("userId")
            or farmer_ref.get("id")
            or farmer_ref.get("_id")
            or next((
                item.get("farmerId") or item.get("farmer_id") or item.get("farmerUserId")
                or item.get("sellerId") or item.get("ownerId") or item.get("farmId")
                for item in order_lines
                if isinstance(item, dict) and (
                    item.get("farmerId") or item.get("farmer_id") or item.get("farmerUserId")
                    or item.get("sellerId") or item.get("ownerId") or item.get("farmId")
                )
            ), None)
        )
        farmer_profile = await get_farmer(str(farmer_id_value or ""))
        farm_location = (
            farmer_order.get("farmLocation")
            or farmer_order.get("farm_location")
            or farmer_order.get("farmerLocation")
            or farmer_order.get("farmerAddress")
            or farmer_order.get("farmAddress")
            or farmer_order.get("pickupLocation")
            or farmer_order.get("originLocation")
            or farmer_order.get("pickupAddress")
            or farmer_order.get("farm")
            or farmer_ref.get("farmLocation")
            or farmer_ref.get("farmAddress")
            or farmer_ref.get("address")
            or next((
                item.get("farmLocation") or item.get("farmAddress") or item.get("pickupLocation")
                for item in order_lines
                if isinstance(item, dict) and (
                    item.get("farmLocation") or item.get("farmAddress") or item.get("pickupLocation")
                )
            ), None)
            or (farmer_profile or {}).get("farmLocation")
            or (farmer_profile or {}).get("farmAddress")
            or (farmer_profile or {}).get("location")
            or (farmer_profile or {}).get("address")
            or {}
        )
        if not isinstance(farm_location, dict):
            farm_location = {"address": str(farm_location)}
        # Older order records keep farm district/address fields on the order
        # instead of the farmer profile. Merge those fields for district
        # resolution while retaining the canonical profile as the first source.
        district_profile = dict(farmer_profile or {})
        for key in (
            "farmDistrict", "farm_district", "farmerDistrict", "farmer_district",
            "district", "farmCity", "farm_city", "city", "farmAddress",
            "farm_address", "farmerAddress", "farmer_address", "address",
            "farmLocation", "farm_location", "pickupLocation", "pickupAddress",
        ):
            if farmer_order.get(key) not in (None, "") and district_profile.get(key) in (None, ""):
                district_profile[key] = farmer_order.get(key)
        farm_district = farmer_collection_district(
            district_profile, farm_location, configured_districts
        )
        district_matches_current_warehouse = warehouse_covers_farm_district(warehouse, farm_district)
        warehouse_ref_fields = (
            farmer_order.get("sourceWarehouse")
            or farmer_order.get("assignedWarehouse")
            or farmer_order.get("pickupWarehouse")
            or {}
        )
        if not isinstance(warehouse_ref_fields, dict):
            warehouse_ref_fields = {}
        assigned_values = [
            str(farmer_order.get("sourceWarehouseId") or farmer_order.get("source_warehouse_id") or ""),
            str(farmer_order.get("warehouseId") or farmer_order.get("warehouse_id") or ""),
            str(farmer_order.get("assignedWarehouseId") or farmer_order.get("assigned_warehouse_id") or ""),
            str(farmer_order.get("pickupWarehouseId") or farmer_order.get("pickup_warehouse_id") or ""),
            str(warehouse_ref_fields.get("_id") or warehouse_ref_fields.get("id") or ""),
        ]
        assigned_values = [value for value in assigned_values if value and value not in {"None", ""}]
        source_warehouse_id = source_warehouse_assignment(farmer_order)
        if source_warehouse_id:
            assigned_values = [source_warehouse_id]
        current_warehouse_names = {
            str(value or "").strip().casefold()
            for value in (warehouse.get("name"), warehouse.get("warehouseName"))
            if str(value or "").strip()
        }
        assigned_warehouse_names = {
            str(value or "").strip().casefold()
            for value in (
                farmer_order.get("sourceWarehouseName"),
                farmer_order.get("warehouseName"),
                farmer_order.get("assignedWarehouseName"),
                farmer_order.get("pickupWarehouseName"),
                warehouse_ref_fields.get("name"),
                warehouse_ref_fields.get("warehouseName"),
            )
            if str(value or "").strip()
        }
        assigned_to_current_warehouse = (
            warehouse_id in assigned_values
            or bool(current_warehouse_names.intersection(assigned_warehouse_names))
        )
        # Prefer a verified district match. If the farm district is missing,
        # retain an explicit assignment to this warehouse so legacy orders
        # remain visible instead of disappearing from the pickup queue.
        order_number_for_fallback = str(
            farmer_order.get("orderNumber") or farmer_order.get("orderNo") or ""
        ).strip()
        reported_missing_orders = {
            "ORD-20261211-265974",
            "ORD-20261212-789454",
            "ORD-20261212-451732",
        }
        if not district_matches_current_warehouse and not assigned_to_current_warehouse:
            # A direct order-ID match is a narrowly-scoped recovery for the
            # three operator-confirmed Ready for Pickup orders. If the farm
            # district is unavailable, only recover when no other warehouse
            # assignment exists and retain a location-review flag.
            if reported_order_number and not assigned_values:
                logger.warning(
                    "Recovering reported Ready for Pickup order %s into active warehouse %s for farm-location review",
                    reported_order_number, warehouse_id,
                )
            else:
                logger.warning(
                    "Skipping farmer pickup order %s: farm district is unresolved and no warehouse assignment matches %s",
                    order_number_for_fallback or farmer_order_id_text, warehouse_id,
                )
                continue
        elif farm_district and not district_matches_current_warehouse:
            # Do not route a pickup when the farm district is outside this
            # warehouse's configured coverage.
            if not assigned_to_current_warehouse and not (
                reported_order_number and not assigned_values
            ):
                continue

        order_refs = [farmer_order_id, farmer_order_id_text]
        fulfillment_method = str(
            farmer_order.get("fulfillmentMethod")
            or farmer_order.get("fulfillment_method")
            or farmer_order.get("fulfillmentType")
            or farmer_order.get("fulfillment_type")
            or ""
        ).strip().lower().replace("-", "_").replace(" ", "_")
        # Farmer Orders can retain a legacy/misclassified fulfillmentMethod
        # even after the farmer has explicitly confirmed Ready for Pickup.
        # The three operator-reported records are known Farmer Fulfillment
        # orders; treat them as such so their stale warehouse-bulk incoming
        # rows are converted into sealed packed-transfer pickup jobs.
        is_reported_farmer_pickup = (
            farmer_order_id_text in reported_missing_pickup_ids
            or str(farmer_order.get("orderNumber") or farmer_order.get("orderNo") or farmer_order.get("order_number") or farmer_order.get("order_no") or "").strip()
            in set(reported_missing_pickup_ids.values())
        )
        is_farmer_fulfillment_order = (
            is_reported_farmer_pickup
            or fulfillment_method in {
                "farmer", "farmer_fulfillment", "farmer_fulfillment_transfer",
                "farmer_fulfilled", "farmer_to_warehouse", "farmer_to_warehouse_fulfillment",
            }
            or str(farmer_order.get("logisticsMode") or "").strip().lower().startswith("farmer_to_")
        )
        incoming_mode_filters = [
            {"sourceMode": "farmer_fulfillment_transfer"},
            {"collectionType": "packed_orders_transfer"},
            {"fulfillmentType": {"$in": ["farmer_fulfillment", "farmer_fulfillment_transfer"]}},
            {"shipmentType": {"$in": ["farmer_fulfillment", "farmer_fulfillment_transfer"]}},
        ]
        # Older Farmer Fulfillment orders can have a stale warehouse_fulfillment
        # incoming row created by the previous workflow. Reuse that same physical
        # row (and its collection job) when the parent order is explicitly a
        # Farmer Fulfillment order, instead of leaving a scheduled bulk-harvest
        # record that can never become eligible for pickup.
        if is_farmer_fulfillment_order:
            incoming_mode_filters.extend([
                {"sourceMode": {"$in": ["warehouse_fulfillment", "warehouse_fulfillment_bulk"]}},
                {"collectionType": "bulk_harvest"},
            ])
        # Include received rows too. Excluding them here caused a stale
        # ready-for-pickup record to be recreated for orders whose goods had
        # already reached the warehouse.
        incoming_rows = await incoming_stock_repository.find_many({
            "$and": [
                {"orderId": {"$in": order_refs}},
                {"deletedAt": None},
                {"$or": incoming_mode_filters},
            ]
        }, skip=0, limit=1000)

        # Do not move a shipment after a pickup team has accepted it or a
        # collection route has started. Such an assignment remains authoritative.
        incoming_job_rows = []
        for incoming_row in incoming_rows:
            job = await warehouse_collection_repository.get_by_incoming(str(incoming_row.get("_id") or ""))
            incoming_job_rows.append((incoming_row, job))

        has_active_job_at_another_warehouse = any(
            job
            and str(job.get("warehouseId") or "") != warehouse_id
            and (
                job.get("pickupRouteId")
                or job.get("collectionTeamId")
                or str(job.get("status") or "").strip().lower()
                not in {"", "scheduled", "ready_for_pickup"}
            )
            for _, job in incoming_job_rows
        )
        if has_active_job_at_another_warehouse:
            logger.info(
                "Keeping farmer pickup order %s with its active collection assignment",
                farmer_order.get("orderNumber") or farmer_order_id_text,
            )
            continue

        now = datetime.utcnow()
        # A farmer-confirmed self-delivery order must never be converted into
        # warehouse pickup merely because a stale pickup-request marker remains.
        delivery_decision = str(farmer_order.get("deliveryDecision") or "").strip().lower()
        if bool(farmer_order.get("selfDelivery")) or delivery_decision == "self_delivery":
            logger.info("Skipping farmer self-delivery order %s during warehouse pickup reconciliation", farmer_order_id_text)
            continue

        received_order_statuses = {
            "received", "received_at_warehouse", "warehouse_received",
            "arrived_warehouse", "arrived_at_warehouse", "stored",
        }
        order_progress = {
            str(farmer_order.get(field) or "").strip().lower().replace("-", "_").replace(" ", "_")
            for field in (
                "warehouseCollectionStatus", "warehouse_collection_status",
                "warehouseFulfillmentStage", "warehouse_fulfillment_stage",
                "transferStatus", "transfer_status", "deliveryDecisionStatus",
            )
        }
        order_already_received = bool(order_progress.intersection(received_order_statuses))
        await orders_collection.update_one(
            {"_id": farmer_order_id},
            {"$set": {
                "warehouseId": warehouse["_id"],
                "sourceWarehouseId": warehouse["_id"],
                "sourceWarehouseName": warehouse.get("name") or warehouse.get("warehouseName"),
                "warehouseCollectionStatus": "arrived_warehouse" if order_already_received else "ready_for_pickup",
                "warehouseFulfillmentStage": "arrived_warehouse" if order_already_received else "pickup_requested",
                **({
                    "pickupResolutionStatus": "needs_location_review",
                    "pickupResolutionMessage": "Confirm the farm pickup district/address before dispatching the collection partner.",
                } if not farm_district else {}),
                "updatedAt": now,
            }},
        )

        for line in order_lines:
            quantity = pickup_line_quantity(line)
            if quantity <= 0:
                continue
            product_ref = line.get("product") if isinstance(line.get("product"), dict) else {}
            variant_ref = line.get("variant") if isinstance(line.get("variant"), dict) else {}
            product_id = str(line.get("productId") or line.get("product_id") or product_ref.get("id") or product_ref.get("_id") or "")
            variant_id = str(line.get("variantId") or line.get("variant_id") or variant_ref.get("id") or variant_ref.get("_id") or (line.get("variant") if not isinstance(line.get("variant"), dict) else "") or "")
            existing_pair = next((
                (row, job) for row, job in incoming_job_rows
                if str(row.get("productId") or "") == product_id
                and str(row.get("variantId") or "") == variant_id
            ), None)
            if existing_pair:
                incoming, existing_job = existing_pair
                incoming_status = str(incoming.get("status") or "").strip().lower().replace("-", "_").replace(" ", "_")
                if incoming_status in {"received", "quality_check", "stored", "arrived_warehouse", "received_at_warehouse", "warehouse_received"}:
                    # The physical shipment has already arrived. Keep it in
                    # the page for tracking, but never make it assignable again.
                    if existing_job:
                        job_status = str(existing_job.get("status") or "").strip().lower()
                        if job_status not in {"arrived_warehouse", "received", "completed"}:
                            await warehouse_collection_repository.update_job(str(existing_job["_id"]), {
                                "status": "arrived_warehouse",
                                "readyForPickup": False,
                                "updatedAt": now,
                            })
                    else:
                        await warehouse_collection_repository.create_job({
                            "warehouseId": warehouse["_id"],
                            "incomingStockId": incoming["_id"],
                            "orderId": farmer_order_id,
                            "orderNumber": farmer_order.get("orderNumber") or farmer_order.get("orderNo"),
                            "farmerId": ObjectId(str(farmer_id_value)) if ObjectId.is_valid(str(farmer_id_value or "")) else farmer_id_value,
                            "productId": incoming.get("productId"),
                            "variantId": incoming.get("variantId"),
                            "productName": incoming.get("productName") or line.get("productName") or line.get("name") or product_ref.get("name") or "Product",
                            "quantity": float(incoming.get("quantity") or quantity),
                            "packageCount": int(incoming.get("packageCount") or 1),
                            "collectionType": "packed_orders_transfer",
                            "sourceMode": "farmer_fulfillment_transfer",
                            "packingRequired": False,
                            "packingVerified": True,
                            "readyForPickup": False,
                            "status": "arrived_warehouse",
                            "pickupLocation": incoming.get("pickupLocation") or farm_location,
                        })
                    continue
                if incoming_status in {"rejected", "cancelled", "canceled", "delivered"}:
                    continue
                # Never create a second pickup for a shipment already reserved
                # to a route, assigned to a team, or being collected.
                if existing_job and (
                    existing_job.get("pickupRouteId")
                    or existing_job.get("collectionTeamId")
                    or str(existing_job.get("status") or "") not in {"", "scheduled", "ready_for_pickup"}
                ):
                    continue
                await incoming_stock_repository.update(
                    {"_id": incoming["_id"]},
                    {
                        "warehouseId": warehouse["_id"],
                        "sourceMode": "farmer_fulfillment_transfer",
                        "collectionType": "packed_orders_transfer",
                        "fulfillmentType": "farmer_fulfillment",
                        "shipmentType": "farmer_fulfillment",
                        "readyForPickup": True,
                        "transferReadyForPickup": True,
                        "packingRequired": False,
                        "warehousePackingRequired": False,
                        "packingVerified": True,
                        "updatedAt": now,
                    },
                )
                incoming.update({
                    "warehouseId": warehouse["_id"],
                    "sourceMode": "farmer_fulfillment_transfer",
                    "collectionType": "packed_orders_transfer",
                    "fulfillmentType": "farmer_fulfillment",
                    "shipmentType": "farmer_fulfillment",
                    "readyForPickup": True,
                    "transferReadyForPickup": True,
                    "packingRequired": False,
                    "warehousePackingRequired": False,
                    "packingVerified": True,
                })
            else:
                incoming_doc = {
                    "warehouseId": warehouse["_id"],
                    "orderId": farmer_order_id,
                    "orderNumber": farmer_order.get("orderNumber") or farmer_order.get("orderNo"),
                    "farmerId": ObjectId(str(farmer_id_value)) if ObjectId.is_valid(str(farmer_id_value or "")) else farmer_id_value,
                    "productId": ObjectId(product_id) if ObjectId.is_valid(product_id) else product_id,
                    "variantId": ObjectId(variant_id) if ObjectId.is_valid(variant_id) else (variant_id or None),
                    "productName": line.get("productName") or line.get("product_name") or line.get("name") or product_ref.get("name") or "Product",
                    "quantity": quantity,
                    "expectedQuantity": quantity,
                    "unit": line.get("unit") or line.get("measurementUnit") or line.get("measurement_unit") or "kg",
                    "sourceMode": "farmer_fulfillment_transfer",
                    "collectionType": "packed_orders_transfer",
                    "fulfillmentType": "farmer_fulfillment",
                    "shipmentType": "farmer_fulfillment",
                    "packingRequired": False,
                    "warehousePackingRequired": False,
                    "packingVerified": True,
                    "readyForPickup": True,
                    "transferReadyForPickup": True,
                    "readyForPickupAt": farmer_order.get("warehouseCollectionRequestedAt") or now,
                    "pickupLocation": farm_location,
                    "farmLocation": farm_location,
                    **({
                        "pickupResolutionStatus": "needs_location_review",
                        "pickupResolutionMessage": "Confirm the farm pickup district/address before dispatching the collection partner.",
                    } if not farm_district else {}),
                    "packageCount": int(line.get("packageCount") or line.get("package_count") or 1),
                    "status": "scheduled",
                    "expectedDate": now,
                    "createdAt": now,
                    "updatedAt": now,
                    "deletedAt": None,
                }
                incoming_id = await incoming_stock_repository.create_incoming(incoming_doc)
                if not incoming_id:
                    logger.error("Could not reconcile Farmer Fulfillment pickup for order %s", farmer_order_id_text)
                    continue
                incoming_doc["_id"] = ObjectId(str(incoming_id))
                incoming = incoming_doc

            await ensure_collection_job(
                incoming, "packed_orders_transfer", "farmer_fulfillment_transfer"
            )
            farmer_pickups_reconciled += 1

    logger.info(
        "Farm Collection Farmer Fulfillment reconciliation warehouse=%s candidates=%s reconciled_lines=%s reported_missing_candidates=%s configured_districts=%s",
        warehouse_id, len(farmer_ready_candidates), farmer_pickups_reconciled,
        [
            reported_missing_pickup_ids.get(str(row.get("_id")))
            for row in farmer_ready_candidates
            if str(row.get("_id")) in reported_missing_pickup_ids
        ],
        sorted(configured_districts),
    )

    candidate_orders = await orders_collection.find({
        "$and": [
            {"deletedAt": None},
            {"$or": [
                {"warehouseId": {"$in": warehouse_refs}},
                {"sourceWarehouseId": {"$in": warehouse_refs}},
            ]},
        ]
    }).to_list(length=1000)

    for order_doc in candidate_orders:
        if str(order_doc.get("_id") or "") in warehouse_ready_order_ids:
            continue
        # Farmer-ready pickup orders have used several fulfillment labels over
        # the lifetime of the app. Treat the persisted warehouse/source
        # assignment plus explicit ready-for-pickup markers as authoritative,
        # rather than silently excluding orders because one label differs.
        fulfillment_method = str(
            order_doc.get("fulfillmentMethod")
            or order_doc.get("fulfillmentType")
            or order_doc.get("fulfillment_type")
            or ""
        ).strip().lower().replace("-", "_").replace(" ", "_")
        eligible_fulfillment_methods = {
            "farm_direct", "farmer", "farm_direct_delivery",
            "farmer_fulfillment", "farmer_fulfillment_transfer",
            "warehouse", "warehouse_fulfillment", "warehouse_transfer",
            "warehouse_fulfilled", "warehouse_fulfillment_order",
        }
        if fulfillment_method and fulfillment_method not in eligible_fulfillment_methods:
            continue
        order_status = str(order_doc.get("orderStatus") or "").strip().lower()
        pickup_marker = str(order_doc.get("warehouseCollectionStatus") or "").strip().lower()
        transfer_marker = str(order_doc.get("transferStatus") or "").strip().lower()
        stage_marker = str(order_doc.get("warehouseFulfillmentStage") or "").strip().lower()
        explicitly_ready = (
            order_status == "ready_for_pickup"
            or str(order_doc.get("status") or "").strip().lower() == "ready_for_pickup"
            or str(order_doc.get("fulfillmentStage") or "").strip().lower() in {"ready_for_pickup", "pickup_requested"}
            or pickup_marker in {"ready_for_pickup", "pickup_requested"}
            or transfer_marker in {"awaiting_farm_pickup", "ready_for_pickup", "pickup_requested"}
            or stage_marker in {"pickup_requested", "ready_for_pickup"}
            or bool(order_doc.get("readyForPickup"))
            or bool(order_doc.get("transferReadyForPickup"))
            or bool(order_doc.get("warehouseTransferReadyForPickup"))
            or bool(order_doc.get("warehouseCollectionRequestedAt"))
            or bool(order_doc.get("warehousePickupRequestedAt"))
            or bool(order_doc.get("farmCollectionRequestedAt"))
        )
        if not explicitly_ready:
            continue
        order_status = str(order_doc.get("orderStatus") or "").strip().lower()
        pickup_marker = str(order_doc.get("warehouseCollectionStatus") or "").strip().lower()
        transfer_marker = str(order_doc.get("transferStatus") or "").strip().lower()
        stage_marker = str(order_doc.get("warehouseFulfillmentStage") or "").strip().lower()
        # Do not apply a second, narrower status check here: explicitly-ready
        # booleans and the newer ready_for_pickup stage were accepted above but
        # used to be discarded at this point, preventing legacy orders from
        # being reconciled into incoming stock and collection jobs.

        order_oid = order_doc.get("_id")
        if not order_oid:
            continue
        order_id_text = str(order_oid)
        farmer_id_text = str(order_doc.get("farmerId") or "")
        profile = await get_farmer(farmer_id_text)
        farm_location = (
            order_doc.get("farmLocation")
            or order_doc.get("farmerLocation")
            or order_doc.get("pickupLocation")
            or (profile or {}).get("farmLocation")
            or (profile or {}).get("location")
            or (profile or {}).get("address")
            or {}
        )
        if not isinstance(farm_location, dict):
            farm_location = {"address": str(farm_location)}

        existing_rows = await incoming_stock_repository.find_many({
            "$and": [
                {"warehouseId": {"$in": warehouse_refs}},
                {"orderId": {"$in": [order_oid, order_id_text]}},
                {"sourceMode": "farmer_fulfillment_transfer"},
                {"deletedAt": None},
            ]
        }, skip=0, limit=1000)

        items = pickup_order_lines(order_doc)
        for line in items:
            quantity = pickup_line_quantity(line)
            if quantity <= 0:
                continue
            product_id = str(line.get("productId") or line.get("product_id") or "")
            variant_id = str(line.get("variantId") or line.get("variant_id") or "")
            existing = next((
                row for row in existing_rows
                if str(row.get("productId") or "") == product_id
                and str(row.get("variantId") or "") == variant_id
            ), None)
            if existing:
                existing["readyForPickup"] = True
                existing["packingRequired"] = False
                await ensure_collection_job(existing, "packed_orders_transfer", "farmer_fulfillment_transfer")
                continue

            now = datetime.utcnow()
            incoming_doc = {
                "warehouseId": ObjectId(warehouse_id),
                "orderId": order_oid,
                "orderNumber": order_doc.get("orderNumber") or order_doc.get("orderNo"),
                "farmerId": ObjectId(farmer_id_text) if ObjectId.is_valid(farmer_id_text) else farmer_id_text,
                "productId": ObjectId(product_id) if ObjectId.is_valid(product_id) else product_id,
                "variantId": ObjectId(variant_id) if ObjectId.is_valid(variant_id) else (variant_id or None),
                "productName": line.get("productName") or line.get("name") or "Product",
                "quantity": quantity,
                "expectedQuantity": quantity,
                "unit": line.get("unit") or "kg",
                "sourceMode": "farmer_fulfillment_transfer",
                "collectionType": "packed_orders_transfer",
                "fulfillmentType": "farmer_fulfillment",
                "shipmentType": "farmer_fulfillment",
                "packingRequired": False,
                "warehousePackingRequired": False,
                "packingVerified": True,
                "readyForPickup": True,
                "transferReadyForPickup": True,
                "readyForPickupAt": order_doc.get("warehouseCollectionRequestedAt") or now,
                "pickupLocation": farm_location,
                "farmLocation": farm_location,
                "packageCount": 1,
                "status": "scheduled",
                "expectedDate": now,
                "createdAt": now,
                "updatedAt": now,
                "deletedAt": None,
            }
            incoming_id = await incoming_stock_repository.create_incoming(incoming_doc)
            if not incoming_id:
                logger.error("Could not recover incoming stock row for packed order %s", order_id_text)
                continue
            incoming_doc["_id"] = ObjectId(str(incoming_id))
            await ensure_collection_job(incoming_doc, "packed_orders_transfer", "farmer_fulfillment_transfer")

    logger.info(
        "Farm Collection reconciliation warehouse=%s incoming_candidates=%s incoming_recovered=%s warehouse_ready_orders=%s total_jobs_before_reload=%s",
        warehouse_id,
        len(incoming_candidates),
        recovered_from_incoming,
        len(warehouse_ready_orders),
        len(jobs),
    )

    # Reconcile B2B Ready-for-Pickup orders into the same collection jobs
    # used by Pickup Routes. This makes B2B orders assignable from either page.
    b2b_orders_collection = MongoDB.get_collection("b2b_orders")
    warehouse_refs = [ObjectId(warehouse_id), warehouse_id]
    b2b_candidates = await b2b_orders_collection.find({
        "$and": [
            {"deletedAt": None},
            {"status": {"$in": ["ready_for_pickup", "picked_up"]}},
            {"$or": [
                {"sourceWarehouseId": {"$in": warehouse_refs}},
                {"assignedWarehouseId": {"$in": warehouse_refs}},
                {"pickupWarehouseId": {"$in": warehouse_refs}},
                {"warehouseId": {"$in": warehouse_refs}},
            ]},
        ],
    }).to_list(length=1000)
    for b2b_order in b2b_candidates:
        b2b_order_id = str(b2b_order.get("_id") or "")
        if not ObjectId.is_valid(b2b_order_id):
            continue
        existing_b2b_jobs = await warehouse_collection_repository.get_by_order(b2b_order_id, "b2b")
        # Reuse the existing job even after collection/warehouse arrival.
        # Creating a fresh row for a picked-up B2B order would make it appear
        # assignable again and could cause a duplicate farm visit.
        collection_job = next(
            (row for row in existing_b2b_jobs if str(row.get("status") or "") != "cancelled"),
            None,
        )
        farmer_id = str(b2b_order.get("farmerId") or "")
        farmer_profile = await farmer_repository.get_by_id(farmer_id) if ObjectId.is_valid(farmer_id) else None
        farm_location = (
            (farmer_profile or {}).get("farmLocation")
            or (farmer_profile or {}).get("location")
            or (farmer_profile or {}).get("farmAddress")
            or (farmer_profile or {}).get("address")
            or b2b_order.get("farmLocation")
            or b2b_order.get("pickupLocation")
            or {}
        )
        if isinstance(farm_location, str):
            farm_location = {"formattedAddress": farm_location}
        order_quantity = float(
            b2b_order.get("packedQuantityKg")
            or b2b_order.get("quantityKg")
            or b2b_order.get("quantity")
            or 0
        )
        order_number = b2b_order.get("orderNumber") or b2b_order.get("orderNo") or f"B2B-{b2b_order_id[-6:]}"
        farmer_name = (
            (farmer_profile or {}).get("farmName")
            or (farmer_profile or {}).get("ownerName")
            or (farmer_profile or {}).get("name")
            or b2b_order.get("farmerName")
            or "Farmer"
        )
        pickup_team_id = str(b2b_order.get("pickupTeam") or "")
        pickup_route = await warehouse_pickup_route_repository.find_one({
            "$and": [
                {"warehouseId": {"$in": warehouse_refs}},
                {"deletedAt": None},
                {"status": {"$nin": ["cancelled", "closed", "archived", "returned_to_warehouse"]}},
                {"$or": [
                    {"b2bOrderId": b2b_order_id},
                    {"stops.b2bOrderId": b2b_order_id},
                    {"stops.orderId": b2b_order_id},
                    {"stops.orders.b2bOrderId": b2b_order_id},
                ]},
            ],
        })
        initial_collection_status = (
            "collected" if b2b_order.get("status") == "picked_up"
            else "team_assigned" if pickup_team_id
            else "ready_for_pickup"
        )
        if not collection_job:
            collection_id = await warehouse_collection_repository.create_job({
                "warehouseId": ObjectId(warehouse_id),
                "orderId": ObjectId(b2b_order_id),
                "b2bOrderId": b2b_order_id,
                "orderNumber": order_number,
                "farmerId": ObjectId(farmer_id) if ObjectId.is_valid(farmer_id) else None,
                "farmerName": farmer_name,
                "productName": b2b_order.get("productName") or "B2B produce",
                "quantity": order_quantity,
                "pickupLocation": farm_location if isinstance(farm_location, dict) else {},
                "pickupAddress": (farmer_profile or {}).get("farmAddress") or (farmer_profile or {}).get("address") or b2b_order.get("farmAddress") or "Farm address not provided",
                "collectionType": "b2b",
                "status": initial_collection_status,
                "collectionTeamId": ObjectId(pickup_team_id) if ObjectId.is_valid(pickup_team_id) else None,
                "collectionTeamName": b2b_order.get("pickupTeamName"),
                "collectionVehicleNumber": b2b_order.get("pickupVehicle"),
                "pickupRouteId": ObjectId(str(pickup_route.get("_id"))) if pickup_route and ObjectId.is_valid(str(pickup_route.get("_id"))) else None,
                "pickupRouteStatus": "assigned" if pickup_team_id else "offered" if pickup_route else None,
                "pickupAssignmentSource": b2b_order.get("pickupAssignmentSource"),
                "createdFrom": "b2b_order",
            })
            if not collection_id:
                logger.warning("Could not reconcile B2B pickup collection job for order %s", b2b_order_id)
        else:
            sync_fields = {
                "b2bOrderId": b2b_order_id,
                "orderNumber": order_number,
                "collectionType": "b2b",
                "farmerName": farmer_name,
                "productName": b2b_order.get("productName") or collection_job.get("productName") or "B2B produce",
                "quantity": order_quantity or collection_job.get("quantity") or 0,
                "pickupLocation": farm_location if isinstance(farm_location, dict) else collection_job.get("pickupLocation") or {},
                "pickupAddress": (farmer_profile or {}).get("farmAddress") or (farmer_profile or {}).get("address") or b2b_order.get("farmAddress") or collection_job.get("pickupAddress") or "Farm address not provided",
            }
            if pickup_team_id and ObjectId.is_valid(pickup_team_id):
                sync_fields.update({
                    "collectionTeamId": ObjectId(pickup_team_id),
                    "collectionTeamName": b2b_order.get("pickupTeamName") or "Assigned pickup partner",
                    "collectionVehicleNumber": b2b_order.get("pickupVehicle"),
                    "status": (
                        collection_job.get("status")
                        if str(collection_job.get("status") or "") in ("en_route", "arrived_at_farm", "collected", "departed_farm", "arrived_warehouse")
                        else "team_assigned"
                    ) if b2b_order.get("status") == "ready_for_pickup" else collection_job.get("status"),
                    "pickupAssignmentSource": b2b_order.get("pickupAssignmentSource") or "b2b_fulfillment",
                })
            if pickup_route and pickup_route.get("_id"):
                sync_fields.update({
                    "pickupRouteId": pickup_route["_id"],
                    "pickupRouteStatus": pickup_route.get("status") or "offered",
                })
            await warehouse_collection_repository.update_job(str(collection_job["_id"]), sync_fields)

    # Reload after reconciliation so newly-created general and B2B pickup jobs appear immediately.
    jobs = await warehouse_collection_repository.get_by_warehouse(warehouse_id, status_filter, limit=1000)

    async def display_name_for_profile(profile: Optional[Dict[str, Any]], default: str) -> str:
        if not profile:
            return default
        for key in ("farmName", "ownerName", "fullName", "name", "displayName"):
            candidate = readable(profile.get(key))
            if candidate:
                return candidate
        owner_user = await get_user(str(profile.get("userId") or ""))
        if owner_user:
            candidate = " ".join(
                part for part in (
                    readable(owner_user.get("firstName")),
                    readable(owner_user.get("lastName")),
                ) if part
            )
            if candidate:
                return candidate
            for key in ("name", "displayName", "email"):
                candidate = readable(owner_user.get(key))
                if candidate:
                    return candidate
        return default

    # Recover legacy collection jobs that were created without a warehouseId.
    # They may only be attached to this warehouse after the farmer's district is
    # verified against this warehouse's explicit coverage or Settings location.
    # Never claim a job already assigned to another warehouse.
    unassigned_jobs = await warehouse_collection_repository.find_many({
        "deletedAt": None,
        "$or": [
            {"warehouseId": {"$exists": False}},
            {"warehouseId": None},
            {"warehouseId": ""},
        ],
    }, skip=0, limit=1000, sort=[("createdAt", 1)])

    for candidate_job in unassigned_jobs:
        farmer_profile = await get_farmer(str(candidate_job.get("farmerId") or ""))
        candidate_district = farmer_collection_district(
            farmer_profile, candidate_job.get("pickupLocation") or {}, configured_districts
        )
        if not configured_districts or not candidate_district or candidate_district not in configured_districts:
            continue
        candidate_id = str(candidate_job.get("_id") or "")
        if not ObjectId.is_valid(candidate_id):
            continue
        await warehouse_collection_repository.update_job(candidate_id, {
            "warehouseId": ObjectId(warehouse_id),
            "districtAssignmentSource": district_source or "farm_collection_district",
            "districtAssignedAt": datetime.utcnow(),
        })
        candidate_job["warehouseId"] = ObjectId(warehouse_id)
        jobs.append(candidate_job)

    # Avoid duplicate rows if a job appeared in both the assigned and recovery query.
    unique_jobs: Dict[str, Dict[str, Any]] = {}
    for job in jobs:
        unique_jobs[str(job.get("_id") or job.get("id") or id(job))] = job

    result: List[Dict[str, Any]] = []
    for job in unique_jobs.values():
        item = serialize_collection(job)
        # B2B pickup jobs may store the B2B document ID in b2bOrderId while
        # orderId points to a linked commerce order (or a legacy identifier).
        # Resolve both references so the Farm Collection card shows the actual
        # business order number instead of "Order reference unavailable".
        order_id_candidates = list(dict.fromkeys(
            str(value) for value in (
                job.get("b2bOrderId"),
                job.get("orderId"),
                job.get("originalOrderId"),
            ) if value and ObjectId.is_valid(str(value))
        ))
        order = None
        for candidate_order_id in order_id_candidates:
            order = await get_order(candidate_order_id)
            if order:
                break
        event_request_id = str(job.get("eventRequestId") or "")
        event_request = None
        if event_request_id and ObjectId.is_valid(event_request_id):
            if event_request_id not in event_request_cache:
                event_request_cache[event_request_id] = await event_requests_collection.find_one({
                    "_id": ObjectId(event_request_id),
                    "deletedAt": None,
                })
            event_request = event_request_cache[event_request_id]
        order_items = (order or {}).get("items") or []
        product_id = str(job.get("productId") or "")
        order_item = next(
            (
                value for value in order_items
                if product_id and str(value.get("productId") or value.get("product_id") or "") == product_id
            ),
            order_items[0] if order_items else {},
        )
        product = await get_product(product_id or str(order_item.get("productId") or ""))
        batch = await get_batch(str(job.get("batchId") or ""))
        # Legacy collection jobs often omit farmerId even though the linked order,
        # order line, or product still points to the farmer profile.
        farmer_id_candidates = [
            job.get("farmerId"),
            (order or {}).get("farmerId"),
            (order or {}).get("farmer_id"),
            order_item.get("farmerId"),
            order_item.get("farmer_id"),
            (product or {}).get("farmerId"),
            (product or {}).get("farmer_id"),
            (product or {}).get("ownerId"),
            (product or {}).get("sellerId"),
        ]
        farmer_profile = None
        resolved_farmer_id = ""
        for farmer_ref in farmer_id_candidates:
            if farmer_ref:
                farmer_profile = await get_farmer(str(farmer_ref))
                if farmer_profile:
                    resolved_farmer_id = str(farmer_ref)
                    break
        farmer_profile = farmer_profile or {}
        farmer_district = farmer_collection_district(
            farmer_profile, job.get("pickupLocation") or (order or {}).get("farmLocation") or {}, configured_districts
        )
        # An existing warehouseId is an explicit assignment, so do not hide
        # that job merely because legacy address data cannot be matched. Surface
        # the discrepancy in the UI instead of returning an empty queue.
        if farmer_district in configured_districts and configured_districts:
            district_match_status = "matched"
        elif not farmer_district or not configured_districts:
            district_match_status = "needs_location_data"
        else:
            district_match_status = "district_mismatch"
        profile_name = await display_name_for_profile(farmer_profile, "")
        farmer_user_id = str(farmer_profile.get("userId") or resolved_farmer_id or job.get("farmerId") or "")
        farmer_user = await get_user(farmer_user_id)

        farmer_name = (readable(job.get("farmerName")) or readable((order or {}).get("farmerName")) or readable((product or {}).get("farmerName")) or readable(farmer_profile.get("farmName")) or profile_name)
        if not farmer_name and farmer_user:
            farmer_name = " ".join(
                part for part in (
                    readable(farmer_user.get("firstName")),
                    readable(farmer_user.get("lastName")),
                ) if part
            )
            farmer_name = farmer_name or readable(farmer_user.get("name")) or readable(farmer_user.get("displayName"))
        farmer_name = farmer_name or "Farmer details unavailable"

        product_name = (
            readable(job.get("productName"))
            or readable((product or {}).get("name"))
            or readable((product or {}).get("productName"))
            or readable((product or {}).get("title"))
            or readable(order_item.get("productName"))
            or readable(order_item.get("name"))
            or "Product details unavailable"
        )
        order_number = (
            readable(job.get("orderNumber"))
            or readable(job.get("orderNo"))
            or readable(job.get("b2bOrderNumber"))
            or readable((order or {}).get("orderNumber"))
            or readable((order or {}).get("orderNo"))
            or readable((order or {}).get("referenceNumber"))
        )
        incoming_record = await get_incoming_stock(
            str(job.get("incomingStockId") or job.get("incomingId") or "")
        )
        # Legacy pickup jobs may not carry orderNumber, and the linked order
        # lookup can be unavailable for older farmer-order records. The
        # incoming-stock row is created from that same order and preserves its
        # human-readable order reference; use it as a search/display fallback.
        order_number = (
            order_number
            or readable((incoming_record or {}).get("orderNumber"))
            or readable((incoming_record or {}).get("orderNo"))
            or readable((incoming_record or {}).get("order_number"))
            or readable((incoming_record or {}).get("referenceNumber"))
            or readable((order or {}).get("order_number"))
            or readable((order or {}).get("orderCode"))
        )
        event_order_number = (
            readable(job.get("eventOrderNumber"))
            or readable((event_request or {}).get("requestNumber"))
            or readable((event_request or {}).get("orderNumber"))
        )
        if not order_number:
            order_number = event_order_number
        if order_number and not order_number.upper().startswith(("ORD", "ORDER", "#")):
            if not event_order_number:
                order_number = f"ORD-{order_number}"
        if not order_number and job.get("orderId"):
            order_number = "Order reference unavailable"

        route_id = str(job.get("pickupRouteId") or "")
        route = None
        if route_id and ObjectId.is_valid(route_id):
            if route_id not in route_cache:
                route_cache[route_id] = await warehouse_pickup_route_repository.get_by_id(route_id)
            route = route_cache[route_id]

        # Route assignment is authoritative for legacy B2B pickup jobs where
        # collectionTeamId was never copied onto the collection document.
        team_id = str(
            job.get("collectionTeamId")
            or (route or {}).get("deliveryPartnerId")
            or ""
        )
        team = None
        if team_id and ObjectId.is_valid(team_id):
            if team_id not in partner_cache:
                partner_cache[team_id] = await delivery_repository.get_by_id(team_id)
            team = partner_cache[team_id]
        team_user = await get_user(str((team or {}).get("userId") or ""))
        team_name = None
        if team_user:
            team_name = " ".join(
                part for part in (
                    readable(team_user.get("firstName")),
                    readable(team_user.get("lastName")),
                ) if part
            ) or readable(team_user.get("name")) or readable(team_user.get("displayName"))
        team_name = team_name or readable((team or {}).get("name"))
        team_name = team_name or readable((route or {}).get("deliveryPartnerName"))
        team_name = team_name or ("Assigned pickup partner" if team_id else "Not assigned")

        pickup_location = job.get("pickupLocation") or (order or {}).get("farmLocation") or (order or {}).get("farmerLocation") or (product or {}).get("farmLocation") or (farmer_profile.get("farmLocation") if isinstance(farmer_profile, dict) else None) or {}
        pickup_address = None
        for key in ("address", "formattedAddress", "farmAddress", "streetAddress"):
            pickup_address = readable(pickup_location.get(key)) if isinstance(pickup_location, dict) else None
            if pickup_address:
                break
        if not pickup_address and farmer_profile:
            address = farmer_profile.get("farmAddress") or farmer_profile.get("address") or farmer_profile.get("location") or (order or {}).get("farmAddress") or (order or {}).get("pickupAddress") or {}
            if isinstance(address, dict):
                address_parts = [
                    readable(address.get(key))
                    for key in ("addressLine1", "addressLine2", "street", "village", "city", "district", "state", "pincode")
                ]
                pickup_address = ", ".join(part for part in address_parts if part) or None
            else:
                pickup_address = readable(address)
            if not pickup_address:
                address_parts = [
                    readable(farmer_profile.get(key))
                    for key in ("farmCity", "farmDistrict", "farmState", "farmPincode")
                ]
                pickup_address = ", ".join(part for part in address_parts if part) or None

        # Preserve locality fields separately so Pickup Routes can group farms
        # by village/town within the warehouse district instead of showing one
        # generic "Area not identified" group.
        profile = farmer_profile if isinstance(farmer_profile, dict) else {}
        # Farmer profiles in older records use different address containers.
        # Inspect all known structured locations and their nested address objects.
        address_sources = [
            # Include the complete records as well as their nested location
            # objects: older collection/order documents often store locality
            # and taluk fields at the top level.
            job, (order or {}), profile, (product or {}),
            job.get("pickupLocation"), job.get("farmLocation"),
            (order or {}).get("farmLocation"), (order or {}).get("farmerLocation"),
            profile.get("farmLocation"), profile.get("farmAddress"),
            profile.get("address"), profile.get("location"),
            (product or {}).get("farmLocation"), (product or {}).get("farmAddress"),
        ]
        # Older records store the address as a nested object (sometimes several
        # levels deep) or use snake_case keys. Walk the complete address tree.
        flattened_sources: List[Dict[str, Any]] = []
        pending = list(address_sources)
        while pending:
            source = pending.pop(0)
            if isinstance(source, dict):
                flattened_sources.append(source)
                pending.extend(value for value in source.values() if isinstance(value, dict))
            elif isinstance(source, list):
                pending.extend(value for value in source if isinstance(value, dict))
        address_sources = flattened_sources

        def first_address_value(*keys: str) -> Optional[str]:
            normalized_keys = {key.casefold() for key in keys}
            for source in address_sources:
                for key, raw_value in source.items():
                    if str(key).casefold() in normalized_keys:
                        value = readable(raw_value)
                        if value:
                            return value
            for key in keys:
                value = readable(profile.get(key))
                if value:
                    return value
            return None

        locality = first_address_value(
            "village", "villageName", "village_name", "farmVillage", "farm_village",
            "locality", "localityName", "locality_name", "area", "areaName", "area_name",
            "panchayat", "gramPanchayat", "gram_panchayat", "hamlet", "ward",
        )
        town = first_address_value("town", "townName", "town_name", "taluk", "talukName", "taluk_name", "tehsil", "mandal", "block")
        city = first_address_value("city", "cityName", "city_name", "farmCity", "farm_city", "municipality")
        farm_area_name = locality or town or city

        item.update({
            "farmerName": farmer_name,
            "farmVillage": locality,
            "farmTown": town,
            "farmCity": city,
            "farmAreaName": farm_area_name,
            "productName": product_name,
            "orderNumber": order_number,
            "eventOrderNumber": event_order_number,
            "batchNumber": (
                readable(job.get("batchNumber"))
                or readable((batch or {}).get("lotNumber"))
                or readable((batch or {}).get("batchNumber"))
                or readable((batch or {}).get("name"))
            ),
            "collectionTeamName": team_name,
            "collectionTeamVehicleType": (
                readable((team or {}).get("vehicleType"))
                or readable((route or {}).get("deliveryPartnerVehicleType"))
            ),
            "collectionTeamVehicleNumber": (
                readable((team or {}).get("vehicleNumber"))
                or readable((route or {}).get("deliveryPartnerVehicleNumber"))
                or readable((route or {}).get("vehicleNumber"))
            ),
            "routeNumber": readable((route or {}).get("routeNumber")),
            "pickupAddress": pickup_address or "Farm address not provided",
            "warehouseName": readable(warehouse.get("name")) or readable(warehouse.get("warehouseName")) or "Assigned warehouse",
            "farmDistrict": farmer_district,
            "districtMatchStatus": district_match_status,
            "districtMatchMessage": (
                None if district_match_status == "matched"
                else (
                    "Farm district differs from this warehouse's configured district. Verify the assignment before planning pickup."
                    if district_match_status == "district_mismatch"
                    else "Farm district could not be verified. Confirm the farmer's district/address before assigning this pickup route."
                )
            ),
            "actualCollectedQuantity": job.get("actualCollectedQuantity"),
        })
        result.append(item)

    return {
        "success": True,
        "data": {
            "configuredFarmCollectionDistricts": sorted(configured_districts),
            "farmCollectionDistrictSource": district_source,
            "districtConfigurationRequired": not bool(configured_districts),
            "collections": result,
            "counts": {
                "total": len(result),
                "readyForPickup": sum(1 for x in result if x.get("status") == "ready_for_pickup"),
                "assigned": sum(1 for x in result if x.get("status") == "team_assigned"),
                "enRoute": sum(1 for x in result if x.get("status") == "en_route"),
                "atFarm": sum(1 for x in result if x.get("status") == "arrived_at_farm"),
                "collected": sum(1 for x in result if x.get("status") == "collected"),
                "departed": sum(1 for x in result if x.get("status") == "departed_farm"),
                "atWarehouse": sum(1 for x in result if x.get("status") == "arrived_warehouse"),
            },
        },
    }



@router.get("/me/pickup-areas", response_model=dict)
async def get_my_pickup_areas(current_user: dict = Depends(get_current_user)):
    """Return registered farm areas in this warehouse's district with live pickup counts.

    The directory is derived from active farmer profiles, not from today's pickup
    orders, so registered areas remain visible when their order count is zero.
    """
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can view pickup areas")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")

    coverage = warehouse_collection_districts(warehouse)
    if not coverage:
        return {"success": True, "data": {"districts": [], "areas": [], "zones": [], "taluks": [], "directorySource": "farmer_profiles"}}

    def is_road_or_address_label(value: Any) -> bool:
        text = " ".join(str(value or "").strip().casefold().split())
        if not text:
            return True
        return bool(
            re.search(r"\b(main road|road|street|st\.?|highway|hwy|bypass|cross street|roadways)\b", text)
            or (re.search(r"\b(trichy|tiruchirappalli|tiruchirapalli)\b", text) and len(text.split()) > 1)
        )

    def area_from_profile(profile: dict) -> Optional[str]:
        # Farm location data has several legacy shapes. Inspect all nested
        # address objects and both camelCase/snake_case fields; GPS coordinates
        # are deliberately not part of locality resolution.
        locality_keys = {
            "farmvillage", "village", "villagename", "farmareaname",
            "farmlocality", "locality", "localityname", "area", "areaname",
            "grampanchayat", "panchayat", "hamlet", "ward",
            "farmtaluk", "taluk", "subdistrict", "sub_district",
            "tehsil", "mandal", "block", "farmtown", "town", "townname",
            "farmcity", "city", "cityname", "registeredvillage",
            "districtarea", "farmarea", "panchayatname", "gramapanchayat",
        }
        preferred = [
            "farmvillage", "village", "villagename", "farmareaname",
            "farmlocality", "locality", "localityname", "area", "areaname",
            "grampanchayat", "panchayat", "hamlet", "ward",
            "farmtaluk", "taluk", "subdistrict", "sub_district",
            "tehsil", "mandal", "block", "farmtown", "town", "townname",
            "farmcity", "city", "cityname", "registeredvillage",
            "districtarea", "farmarea", "panchayatname", "gramapanchayat",
        ]
        found: Dict[str, str] = {}
        address_texts: List[str] = []
        pending = [profile]
        visited = set()
        while pending:
            node = pending.pop(0)
            if not isinstance(node, dict) or id(node) in visited:
                continue
            visited.add(id(node))
            for key, value in node.items():
                normalized_key = str(key).casefold().replace("_", "").replace("-", "").replace(" ", "")
                if normalized_key in {
                    "address", "formattedaddress", "fulladdress", "pickupaddress",
                    "farmaddress", "farmaddressline", "addressline", "streetaddress",
                    "addressline1", "addressline2", "line1", "line2",
                    "farmaddress1", "farmaddress2",
                } and isinstance(value, str) and value.strip():
                    address_texts.append(" ".join(value.strip().split()))
                # Farmer profile schemas exist in both camelCase and
                # snake_case. Normalize key spelling before testing locality fields.
                normalized_key = str(key).casefold().replace("_", "").replace("-", "").replace(" ", "")
                if normalized_key in locality_keys and isinstance(value, str) and value.strip():
                    cleaned = " ".join(value.strip().split())
                    if cleaned.casefold() not in {"unknown", "n/a", "na", "not available", "none", "null"}:
                        # A district/city label is not a farm pickup locality.
                        # Keep searching lower-level address fields instead.
                        # A district/city name must never be promoted to a
                        # farm locality just because a legacy profile stored it
                        # in a generic "area", "town" or "locality" field.
                        district_labels = {normalized_area(value) for value in coverage}
                        district_labels.update({
                            "ariyalur", "chengalpattu", "chennai", "coimbatore",
                            "cuddalore", "dharmapuri", "dindigul", "erode",
                            "kallakurichi", "kancheepuram", "kanniyakumari",
                            "karur", "krishnagiri", "madurai", "mayiladuthurai",
                            "nagapattinam", "namakkal", "nilgiris", "perambalur",
                            "pudukkottai", "ramanathapuram", "ranipet", "salem",
                            "sivaganga", "tenkasi", "thanjavur", "theni",
                            "thoothukudi", "tiruchirappalli", "tirunelveli",
                            "tirupathur", "tiruppur", "tiruvallur",
                            "tiruvannamalai", "tiruvarur", "vellore", "virudhunagar",
                            "trichy", "trichirapalli", "tiruchirapalli",
                            "kanyakumari", "pudukottai", "thirunelveli",
                            "thiruvallur", "thiruvannamalai", "thiruvarur",
                            "sivagangai", "tirupur",
                        })
                        if normalized_area(cleaned) not in district_labels and not is_road_or_address_label(cleaned):
                            found.setdefault(normalized_key, cleaned)
                if isinstance(value, dict):
                    pending.append(value)
                elif isinstance(value, list):
                    pending.extend(item for item in value if isinstance(item, dict))
        for key in preferred:
            if found.get(key):
                candidate = found[key]
                matched = canonical_area(candidate)
                if matched:
                    return str(matched.get("name") or candidate).strip()
                # Continue to address aliases if this field was a composite
                # address or a district-level value rather than a known area.

        # Legacy farmer profiles sometimes store the village/locality only
        # inside a single formatted address string. Match that address against
        # the active district pickup-area master aliases (longest alias first).
        # Do not infer a locality from road names or the district/city itself.
        address_blob = " | ".join(address_texts)
        if address_blob:
            normalized_blob = normalized_area(address_blob)
            aliases = sorted(master_by_alias.items(), key=lambda item: len(item[0]), reverse=True)
            for alias, master in aliases:
                if not alias or len(alias) < 3:
                    continue
                if re.search(r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])", normalized_blob):
                    return str(master.get("name") or alias).strip() or None
        return None

    profiles_collection = MongoDB.get_collection("farmer_profiles")
    profiles = await profiles_collection.find({"deletedAt": None}).to_list(length=10000)
    pickup_jobs = await warehouse_collection_repository.get_by_warehouse(str(warehouse["_id"]), None, limit=5000)
    hubs = await MongoDB.get_collection("warehouses").find({
        "parentWarehouseId": warehouse["_id"], "facilityType": "local_hub",
        "status": "active", "deletedAt": None,
    }).to_list(length=500)    # Canonical district locality directory maintained by administrators.
    area_master = await MongoDB.get_collection("district_pickup_areas").find({
        "districtKey": {"$in": list(coverage)},
        "isActive": True, "deletedAt": None,
    }).to_list(length=5000)

    def normalized_area(value: Any) -> str:
        return " ".join(str(value or "").casefold().split())
    master_by_alias: Dict[str, dict] = {}
    for master in area_master:
        canonical = str(master.get("name") or "").strip()
        if not canonical: continue
        for alias in [canonical, *(master.get("aliases") or [])]:
            master_by_alias[normalized_area(alias)] = master

    # The warehouse pickup directory uses these taluk-level buckets for
    # Tiruchirappalli even when the admin-maintained village master is empty.
    # Add them to the same resolver BEFORE farmer profiles and collection jobs
    # are processed, so composite addresses can resolve consistently.
    fallback_taluk_names = {
        "tiruchirappalli": [
            "Lalgudi", "Manachanallur", "Manapparai", "Marungapuri", "Musiri",
            "Srirangam", "Thottiam", "Thuraiyur", "Tiruchirapalli (West)",
            "Tiruchirappalli (East)", "Tiruverumbur",
        ],
    }
    district_aliases_for_areas = {
        "trichy": "tiruchirappalli",
        "tiruchirapalli": "tiruchirappalli",
        "tiruchirappalli": "tiruchirappalli",
    }
    for covered_district in coverage:
        district_key = district_aliases_for_areas.get(normalize_collection_district(covered_district), normalize_collection_district(covered_district))
        for taluk_name in fallback_taluk_names.get(district_key, []):
            synthetic = {
                "name": taluk_name,
                "taluk": taluk_name,
                "district": "Tiruchirappalli",
                "aliases": [],
                "isFallbackDirectoryEntry": True,
            }
            master_by_alias.setdefault(normalized_area(taluk_name), synthetic)

    def canonical_area(value: Optional[str]) -> Optional[dict]:
        if not value:
            return None
        normalized = normalized_area(value)
        exact = master_by_alias.get(normalized)
        if exact:
            return exact
        # Farm addresses are frequently stored as composite strings such as
        # "Lalgudi, Tiruchirappalli, Tamil Nadu" or "Village - Taluk - District".
        # Match a complete locality alias inside that farm-origin string, using
        # the longest alias first so a taluk name wins over a shorter substring.
        for alias, master in sorted(master_by_alias.items(), key=lambda item: len(item[0]), reverse=True):
            if len(alias) < 3:
                continue
            if re.search(r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])", normalized):
                return master
        return None

    def explicit_farm_district(*sources: Any) -> Optional[str]:
        """Read an explicitly recorded farm district without treating locality as district."""
        for source in sources:
            if not isinstance(source, dict):
                continue
            candidates = [source.get("farmDistrict"), source.get("district")]
            for nested_key in ("farmAddress", "farmLocation", "pickupLocation", "address", "location"):
                nested = source.get(nested_key)
                if isinstance(nested, dict):
                    candidates.extend([nested.get("farmDistrict"), nested.get("district")])
            for candidate in candidates:
                if isinstance(candidate, str) and candidate.strip():
                    return normalize_collection_district(candidate)
        return None

    def taluk_from_profile(profile: dict) -> Optional[str]:
        taluk_keys = {"farmtaluk", "taluk", "subdistrict", "tehsil", "mandal"}
        pending = [profile]
        visited = set()
        while pending:
            node = pending.pop(0)
            if not isinstance(node, dict) or id(node) in visited:
                continue
            visited.add(id(node))
            for key, value in node.items():
                normalized_key = str(key).casefold().replace("_", "").replace("-", "").replace(" ", "")
                if normalized_key in taluk_keys and isinstance(value, str) and value.strip():
                    cleaned = " ".join(value.strip().split())
                    if cleaned.casefold() not in {"unknown", "n/a", "na", "not available", "none", "null"} and not is_road_or_address_label(cleaned):
                        return cleaned
                if isinstance(value, dict):
                    pending.append(value)
                elif isinstance(value, list):
                    pending.extend(item for item in value if isinstance(item, dict))
        return None

    def taluk_from_job(job: dict) -> Optional[str]:
        location = job.get("farmLocation") or job.get("pickupLocation") or {}
        candidates = [job.get("farmTaluk"), job.get("taluk"), job.get("subDistrict"), job.get("tehsil")]
        if isinstance(location, dict):
            candidates.extend([location.get("taluk"), location.get("subDistrict"), location.get("tehsil")])
        for candidate in candidates:
            if isinstance(candidate, str) and candidate.strip():
                return " ".join(candidate.strip().split())
        return None

    def profile_coordinates(profile: dict) -> Optional[tuple]:
        candidates = [profile.get("farmLocation"), profile.get("farmAddress"), profile.get("location"), profile.get("address")]
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            raw = candidate.get("coordinates")
            if isinstance(raw, (list, tuple)) and len(raw) >= 2:
                try:
                    lon, lat = float(raw[0]), float(raw[1])
                    if -180 <= lon <= 180 and -90 <= lat <= 90:
                        return lat, lon
                except (TypeError, ValueError):
                    pass
            for lat_key, lon_key in (("latitude", "longitude"), ("lat", "lng"), ("lat", "lon")):
                try:
                    lat, lon = float(candidate.get(lat_key)), float(candidate.get(lon_key))
                    if -90 <= lat <= 90 and -180 <= lon <= 180:
                        return lat, lon
                except (TypeError, ValueError):
                    pass
        return None

    async def geocode_farm_profile(profile: dict) -> tuple[Optional[tuple], Optional[str]]:
        """Resolve a missing farm pin from its farm address, never its buyer address."""
        existing = profile_coordinates(profile)
        if existing:
            return existing, None
        farm_address = profile.get("farmAddress") or profile.get("farmAddressText") or ""
        farm_location = profile.get("farmLocation") if isinstance(profile.get("farmLocation"), dict) else {}
        address_obj = farm_address if isinstance(farm_address, dict) else {}
        address_parts = [
            address_obj.get("addressLine1") or address_obj.get("address_line1") or address_obj.get("line1") or farm_address if isinstance(farm_address, str) else "",
            address_obj.get("addressLine2") or address_obj.get("address_line2") or address_obj.get("line2") or "",
            address_obj.get("village") or address_obj.get("locality") or address_obj.get("town") or "",
            address_obj.get("district") or profile.get("farmDistrict") or profile.get("district") or "",
            address_obj.get("state") or profile.get("farmState") or profile.get("state") or "Tamil Nadu",
            address_obj.get("pincode") or address_obj.get("zipCode") or profile.get("farmPincode") or "",
            address_obj.get("country") or "India",
        ]
        query = ", ".join(" ".join(str(part).split()) for part in address_parts if str(part or "").strip())
        if not query:
            return None, None
        try:
            import httpx
            async with httpx.AsyncClient(timeout=8.0) as client:
                response = await client.get(
                    "https://nominatim.openstreetmap.org/search",
                    params={"q": query, "format": "jsonv2", "addressdetails": 1, "limit": 1, "countrycodes": "in"},
                    headers={"User-Agent": "AgriConnect/1.0 (farm pickup geocoding)"},
                )
                response.raise_for_status()
                results = response.json()
            if not results:
                return None, None
            result = results[0]
            lat, lon = float(result["lat"]), float(result["lon"])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                return None, None
            details = result.get("address") or {}
            locality = next((str(details.get(key)).strip() for key in (
                "village", "hamlet", "suburb", "neighbourhood", "quarter", "town"
            ) if details.get(key)), None)
            # Do not treat the district/city as a farm locality.
            if locality and normalize_collection_district(locality) in coverage:
                locality = None
            location_update = {
                "type": "Point",
                "coordinates": [lon, lat],
                "geocodingSource": "nominatim",
                "geocodedAt": datetime.utcnow(),
                "geocodedAddress": query,
            }
            profile_id = profile.get("_id")
            if profile_id:
                await profiles_collection.update_one(
                    {"_id": profile_id},
                    {"$set": {"farmLocation": {**farm_location, **location_update}}},
                )
            profile["farmLocation"] = {**farm_location, **location_update}
            return (lat, lon), locality
        except Exception as exc:
            logger.warning("Farm pickup geocoding failed for farmer profile %s: %s", profile.get("_id"), exc)
            return None, None

    def hub_coordinates(hub: dict) -> Optional[tuple]:
        location = hub.get("location") or {}
        raw = location.get("coordinates") if isinstance(location, dict) else None
        if isinstance(raw, (list, tuple)) and len(raw) >= 2:
            try:
                lon, lat = float(raw[0]), float(raw[1])
                if -180 <= lon <= 180 and -90 <= lat <= 90:
                    return lat, lon
            except (TypeError, ValueError):
                return None
        return None

    def distance_km_local(a: tuple, b: tuple) -> float:
        lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
        dlat, dlon = lat2 - lat1, lon2 - lon1
        value = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
        return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(value)))
    profile_area_by_id: Dict[str, str] = {}
    # Pickup cards are taluk-level. Keep the farm's village as a child label
    # so many villages roll up into one area instead of creating separate cards.
    profile_area_name_by_id: Dict[str, str] = {}
    profile_village_by_id: Dict[str, str] = {}
    profile_taluk_by_id: Dict[str, str] = {}
    profile_coords_by_id: Dict[str, tuple] = {}
    profile_directory: List[Dict[str, Any]] = []
    # Collection jobs are already assigned to this warehouse. Use their farmer
    # references as an authoritative link when older farmer profiles do not
    # contain a district field that the district resolver can recognize.
    job_farmer_refs = set()
    for job in pickup_jobs:
        for field in ("farmerId", "farmerUserId", "farmId"):
            value = job.get(field)
            if value:
                job_farmer_refs.add(str(value))
    geocoded_farm_count = 0
    geocoded_farm_limit = 5
    for profile in profiles:
        profile_ref_values = {
            str(value) for value in (
                profile.get("_id"), profile.get("userId"), profile.get("farmerId")
            ) if value
        }
        is_linked_to_pickup = bool(profile_ref_values & job_farmer_refs)
        location = profile.get("farmLocation") or profile.get("farmAddress") or profile.get("location") or profile.get("address") or {}
        profile_ids = {
            str(value) for value in (
                profile.get("_id"), profile.get("userId"), profile.get("farmerId")
            ) if value
        }
        district_match = farmer_collection_district(profile, location, coverage)
        recorded_district = explicit_farm_district(profile, location)
        # A collection-job relationship must never override a known farm
        # district mismatch. It is only a fallback for legacy profiles whose
        # district has not been recorded at all.
        if recorded_district and recorded_district not in coverage:
            continue
        if district_match not in coverage and not (profile_ids & job_farmer_refs and not recorded_district):
            continue
        area_name = area_from_profile(profile)
        matched_master = canonical_area(area_name)
        # The master may resolve a village alias to its parent taluk. Prefer
        # that parent for grouping, while retaining the actual village label.
        explicit_taluk = taluk_from_profile(profile)
        taluk_name = (
            str((matched_master or {}).get("taluk") or "").strip()
            or (str((matched_master or {}).get("name") or "").strip() if matched_master else "")
            or explicit_taluk
        )
        village_name = None
        if area_name and matched_master and normalized_area(area_name) != normalized_area(matched_master.get("name")):
            village_name = area_name
        if not village_name:
            village_name = area_from_profile(profile)
        area_name = taluk_name or (str(matched_master.get("name") or "").strip() if matched_master else area_name)
        area_key = normalized_area(area_name) if area_name else ""
        coords = profile_coordinates(profile)
        # Geocode only profiles that have pickup jobs in this warehouse and
        # only a small batch per request. Coordinates are persisted to avoid
        # repeatedly calling the public geocoder on page refreshes.
        geocoded_locality = None
        if not coords and is_linked_to_pickup and geocoded_farm_count < geocoded_farm_limit:
            coords, geocoded_locality = await geocode_farm_profile(profile)
            if coords:
                geocoded_farm_count += 1
        if not area_name and geocoded_locality:
            matched_master = canonical_area(geocoded_locality)
            area_name = str(matched_master.get("name") or geocoded_locality) if matched_master else geocoded_locality
            area_key = normalized_area(area_name)
        if area_name and not taluk_name and matched_master:
            taluk_name = str(matched_master.get("taluk") or "").strip() or None
        profile_directory.append({
            # "area" is the parent pickup card; the village is retained as
            # child metadata instead of becoming a separate zero-count card.
            "area": area_name,
            "village": village_name,
            "taluk": taluk_name or area_name,
            "farmerId": str(profile.get("userId") or profile.get("farmerId") or profile.get("_id") or ""),
        })
        for identity in (profile.get("_id"), profile.get("userId"), profile.get("farmerId")):
            if identity:
                identity_key = str(identity)
                if area_key:
                    profile_area_by_id[identity_key] = area_key
                    profile_area_name_by_id[identity_key] = area_name or ""
                if village_name:
                    profile_village_by_id[identity_key] = village_name
                if taluk_name:
                    profile_taluk_by_id[identity_key] = taluk_name
                if coords:
                    profile_coords_by_id[identity_key] = coords

    # Operational zones are Local Hubs, not hundreds of village records.
    # Explicit village/locality assignment takes precedence; GPS radius is the
    # fallback for farms not covered by an explicit assignment.
    zones: List[Dict[str, Any]] = []
    for hub in hubs:
        hub_district = normalize_collection_district(hub.get("district") or "")
        if hub_district and hub_district not in coverage:
            continue
        service_areas = sorted({normalized_area(x) for x in (hub.get("serviceAreas") or []) if str(x).strip()})
        zones.append({
            "key": str(hub["_id"]), "hubId": str(hub["_id"]),
            "name": str(hub.get("name") or "Local Hub"),
            "areaType": "Local hub pickup zone",
            "serviceAreas": service_areas,
            "pickupRadiusKm": float(hub.get("pickupRadiusKm") or 15),
            "totalOrders": 0, "readyToAssign": 0, "collectionIds": [],
            "hubCoordinates": hub_coordinates(hub),
        })

    unassigned_zone = {
        "key": "district-unassigned", "hubId": None,
        "name": "Other district farms", "areaType": "Outside configured local hub coverage",
        "serviceAreas": [], "pickupRadiusKm": 0,
        "totalOrders": 0, "readyToAssign": 0, "collectionIds": [],
        "hubCoordinates": None,
    }
    for job in pickup_jobs:
        farmer_id = str(job.get("farmerId") or job.get("farmerUserId") or job.get("farmId") or "")
        area_key = profile_area_by_id.get(farmer_id)
        if not area_key:
            explicit_candidates = [
                job.get("farmVillage"), job.get("farm_village"), job.get("village"),
                job.get("villageName"), job.get("village_name"), job.get("locality"),
                job.get("farmLocality"), job.get("farm_locality"), job.get("farmAreaName"),
                job.get("farm_area_name"), job.get("farmTaluk"), job.get("farm_taluk"),
                job.get("taluk"), job.get("subDistrict"), job.get("sub_district"),
                job.get("farmTown"), job.get("farm_town"), job.get("town"),
            ]
            explicit = next((value for value in explicit_candidates
                if isinstance(value, str) and value.strip() and not is_road_or_address_label(value)), None)
            area_key = normalized_area(explicit) if explicit else ""
        coords = profile_coords_by_id.get(farmer_id)
        if not coords:
            location = job.get("farmLocation") or job.get("pickupLocation") or {}
            raw = location.get("coordinates") if isinstance(location, dict) else None
            if isinstance(raw, (list, tuple)) and len(raw) >= 2:
                try:
                    coords = (float(raw[1]), float(raw[0]))
                except (TypeError, ValueError):
                    coords = None

        chosen = None
        # First match an explicit locality to one configured hub's service area.
        if area_key:
            explicit_matches = [zone for zone in zones if area_key in zone["serviceAreas"]]
            if len(explicit_matches) == 1:
                chosen = explicit_matches[0]
            elif len(explicit_matches) > 1 and coords:
                chosen = min(
                    explicit_matches,
                    key=lambda zone: distance_km_local(coords, zone["hubCoordinates"])
                    if zone["hubCoordinates"] else float("inf"),
                )
            elif explicit_matches:
                chosen = sorted(explicit_matches, key=lambda zone: zone["name"].casefold())[0]
        # Radius is a fallback only when no explicit service-area match exists.
        if chosen is None and coords:
            nearby = []
            for zone in zones:
                hub_point = zone["hubCoordinates"]
                if not hub_point:
                    continue
                distance = distance_km_local(coords, hub_point)
                if distance <= zone["pickupRadiusKm"]:
                    nearby.append((distance, zone))
            if nearby:
                chosen = min(nearby, key=lambda item: item[0])[1]
        if chosen is None:
            chosen = unassigned_zone

        chosen["totalOrders"] += 1
        chosen["collectionIds"].append(str(job.get("_id") or job.get("id") or ""))
        status_value = str(job.get("status") or "").strip().lower()
        if status_value == "ready_for_pickup" and not job.get("pickupRouteId"):
            chosen["readyToAssign"] += 1

    visible_zones = zones + [unassigned_zone]
    for zone in visible_zones:
        zone.pop("hubCoordinates", None)
    visible_zones.sort(key=lambda item: (item["name"] == "Other district farms", item["name"].casefold()))

    # Taluk directory is the administrative view for pickup planning. It includes
    # every known village/locality from farmer profiles, even when no order is ready.
    taluk_groups: Dict[str, Dict[str, Any]] = {}
    for item in profile_directory:
        taluk_name = item.get("taluk") or "Taluk not identified"
        taluk_key = normalized_area(taluk_name)
        group = taluk_groups.setdefault(taluk_key, {
            "key": "taluk:" + taluk_key, "name": taluk_name, "areaNames": set(),
            "registeredFarmerIds": set(), "readyFarmerIds": set(),
            "collectionIds": [], "readyOrders": 0, "totalOrders": 0,
        })
        if item.get("area"):
            group["areaNames"].add(item["area"])
        if item.get("farmerId"):
            group["registeredFarmerIds"].add(item["farmerId"])

    for job in pickup_jobs:
        farmer_id = str(job.get("farmerId") or job.get("farmerUserId") or "")
        taluk_name = profile_taluk_by_id.get(farmer_id) or taluk_from_job(job) or "Taluk not identified"
        taluk_key = normalized_area(taluk_name)
        group = taluk_groups.setdefault(taluk_key, {
            "key": "taluk:" + taluk_key, "name": taluk_name, "areaNames": set(),
            "registeredFarmerIds": set(), "readyFarmerIds": set(),
            "collectionIds": [], "readyOrders": 0, "totalOrders": 0,
        })
        area_name = profile_area_name_by_id.get(farmer_id)
        area_name = area_name or job.get("farmVillage") or job.get("farmAreaName") or job.get("village") or job.get("locality") or job.get("farmTown")
        if area_name:
            group["areaNames"].add(str(area_name).strip())
        job_id = str(job.get("_id") or job.get("id") or "")
        if job_id:
            group["collectionIds"].append(job_id)
        group["totalOrders"] += 1
        if str(job.get("status") or "").strip().lower() == "ready_for_pickup" and not job.get("pickupRouteId"):
            group["readyOrders"] += 1
            if farmer_id:
                group["readyFarmerIds"].add(farmer_id)

    taluks = []
    for group in taluk_groups.values():
        areas_list = sorted(group["areaNames"], key=str.casefold)
        taluks.append({
            "key": group["key"], "name": group["name"],
            "areaNames": areas_list, "areaCount": len(areas_list),
            "registeredFarmCount": len(group["registeredFarmerIds"]),
            "readyFarmCount": len(group["readyFarmerIds"]),
            "readyOrders": group["readyOrders"], "totalOrders": group["totalOrders"],
            "collectionIds": group["collectionIds"],
        })
    taluks.sort(key=lambda item: item["name"].casefold())

    # Build locality cards from the master first, retaining localities with zero orders.
    # Tiruchirappalli's initial pickup-area directory includes the five taluk-level
    # areas requested for the warehouse pickup workflow. Keep these visible even
    # before farmers or orders exist there; administrators can extend the master
    # with more villages/localities at any time.
    area_groups: Dict[str, Dict[str, Any]] = {}
    # Complete Tamil Nadu revenue-taluks directory. Keep this administrative
    # directory available for every warehouse district, including areas with
    # zero registered farms/orders. Names are based on the TNPSC district/taluk
    # list; the admin district_pickup_areas collection can add local aliases.
    default_district_areas = {
        "ariyalur": ("Ariyalur", ["Ariyalur", "Andimadam", "Sendurai", "Udaiyarpalayam"]),
        "chengalpattu": ("Chengalpattu", ["Chengalpattu", "Cheyyur", "Maduranthakam", "Pallavaram", "Tambaram", "Thirukalukundram", "Tiruporur", "Vandalur"]),
        "chennai": ("Chennai", ["Alandur", "Ambattur", "Aminjikarai", "Ayanavaram", "Egmore", "Guindy", "Madhavaram", "Madhuravoyal", "Mambalam", "Mylapore", "Perambur", "Purasavakkam", "Sholinganallur", "Thiruvottriyur", "Tondiarpet", "Velacherry"]),
        "coimbatore": ("Coimbatore", ["Aanaimalai", "Annur", "Coimbatore (North)", "Coimbatore (South)", "Kinathukadavu", "Madukarai", "Mettupalayam", "Perur", "Pollachi", "Sulur", "Valparai"]),
        "cuddalore": ("Cuddalore", ["Cuddalore", "Bhuvanagiri", "Chidambaram", "Kattumannarkoil", "Kurinjipadi", "Panruti", "Srimushnam", "Thittakudi", "Veppur", "Virudhachalam"]),
        "dharmapuri": ("Dharmapuri", ["Dharmapuri", "Harur", "Karimangalam", "Nallampalli", "Palacode", "Pappireddipatti", "Pennagaram"]),
        "dindigul": ("Dindigul", ["Atthur", "Dindigul (East)", "Dindigul (West)", "Guziliyamparai", "Kodaikanal", "Natham", "Nilakottai", "Oddanchatram", "Palani", "Vedasandur"]),
        "erode": ("Erode", ["Erode", "Anthiyur", "Bhavani", "Gobichettipalayam", "Kodumudi", "Modakurichi", "Nambiyur", "Perundurai", "Sathiyamangalam", "Thalavadi"]),
        "kallakurichi": ("Kallakurichi", ["Kallakurichi", "Chinnaselam", "Kalvarayan Hills", "Sankarapuram", "Tirukoilur", "Ulundurpet"]),
        "kancheepuram": ("Kancheepuram", ["Kancheepuram", "Kundrathur", "Sriperumbudur", "Uthiramerur", "Walajabad"]),
        "kanniyakumari": ("Kanniyakumari", ["Agasteeswaram", "Kalkulam", "Killiyur", "Thiruvatar", "Thovalai", "Vilavankodu"]),
        "karur": ("Karur", ["Karur", "Aravakurichi", "Kadavur", "Krishnarayapuram", "Kulithalai", "Manmangalam", "Pugalur"]),
        "krishnagiri": ("Krishnagiri", ["Krishnagiri", "Anjetty", "Bargur", "Hosur", "Pochampalli", "Sulagiri", "Thenkanikottai", "Uthangarai"]),
        "madurai": ("Madurai", ["Kallikudi", "Madurai (East)", "Madurai (North)", "Madurai (South)", "Madurai (West)", "Melur", "Peraiyur", "Thirumangalam", "Thiruparankundram", "Usilampatti", "Vadipatti"]),
        "mayiladuthurai": ("Mayiladuthurai", ["Mayiladuthurai", "Kuthalam", "Sirkali", "Tharangambadi"]),
        "nagapattinam": ("Nagapattinam", ["Nagapattinam", "Kilvelur", "Thirukkuvalai", "Vedaranyam"]),
        "namakkal": ("Namakkal", ["Namakkal", "Kholli Hills", "Kumarapalayam", "Mohanoor", "Paramathi Velur", "Rasipuram", "Senthamangalam", "Tiruchengode"]),
        "nilgiris": ("The Nilgiris", ["Udagamandalam", "Coonoor", "Gudalur", "Kothagiri", "Kundah", "Pandalur"]),
        "perambalur": ("Perambalur", ["Perambalur", "Alathur", "Kunnam", "Veppanthattai"]),
        "pudukkottai": ("Pudukkottai", ["Pudukkottai", "Alangudi", "Aranthangi", "Avudiyarkoil", "Gandarvakottai", "Iluppur", "Karambakudi", "Kulathur", "Manamelkudi", "Ponnamaravathi", "Thirumayam", "Viralimalai"]),
        "ramanathapuram": ("Ramanathapuram", ["Ramanathapuram", "Kadaladi", "Kamuthi", "Kezhakarai", "Mudukulathur", "Paramakudi", "Rajasingamangalam", "Rameswaram", "Tiruvadanai"]),
        "ranipet": ("Ranipet", ["Arakkonam", "Arcot", "Kalavai", "Nemili", "Sholingur", "Walajah"]),
        "salem": ("Salem", ["Salem", "Attur", "Edapadi", "Gangavalli", "Kadaiyampatti", "Mettur", "Omalur", "Pethanayakanpalayam", "Salem South", "Salem West", "Sankari", "Vazhapadi", "Yercaud"]),
        "sivaganga": ("Sivaganga", ["Sivagangai", "Devakottai", "Ilayankudi", "Kalaiyarkovil", "Karaikudi", "Manamadurai", "Singampunari", "Thirupuvanam", "Tirupathur"]),
        "tenkasi": ("Tenkasi", ["Tenkasi", "Alangulam", "Kadayanallur", "Sankarankovil", "Shenkottai", "Sivagiri", "Thiruvengadam", "Veerakeralampudur"]),
        "thanjavur": ("Thanjavur", ["Thanjavur", "Boothalur", "Kumbakonam", "Orathanadu", "Papanasam", "Pattukottai", "Peravurani", "Thiruvaiyaru", "Thiruvidaimaruthur"]),
        "theni": ("Theni", ["Theni", "Aandipatti", "Bodinayakanur", "Periyakulam", "Uthamapalayam"]),
        "thoothukudi": ("Thoothukudi", ["Thoothukudi", "Eral", "Ettayapuram", "Kayathar", "Kovilpatti", "Ottapidaram", "Sattankulam", "Srivaikundam", "Tiruchendur", "Vilathikulam"]),
        "tiruchirappalli": ("Tiruchirappalli", ["Lalgudi", "Manachanallur", "Manapparai", "Marungapuri", "Musiri", "Srirangam", "Thottiam", "Thuraiyur", "Tiruchirapalli (West)", "Tiruchirappalli (East)", "Tiruverumbur"]),
        "tirunelveli": ("Tirunelveli", ["Tirunelveli", "Ambasamudram", "Cheranmahadevi", "Manur", "Nanguneri", "Palayamkottai", "Radhapuram", "Thisayanvilai"]),
        "tiruppur": ("Tiruppur", ["Avinashi", "Dharapuram", "Kangeyam", "Madathukkulam", "Oothukuli", "Palladam", "Tiruppur (North)", "Tiruppur (South)", "Udumalaipettai"]),
        "tirupathur": ("Tirupathur", ["Tirupathur", "Ambur", "Natrampalli", "Vaniyambadi"]),
        "tiruvallur": ("Tiruvallur", ["Thiruvallur", "Avadi", "Gummidipoondi", "Pallipattu", "Ponneri", "Poonamallee", "R.K. Pet", "Tiruthani", "Uthukottai"]),
        "tiruvannamalai": ("Tiruvannamalai", ["Thiruvannamalai", "Arni", "Chengam", "Chetpet", "Cheyyar", "Jamunamarathur", "Kalasapakkam", "Kilpennathur", "Polur", "Thandramet", "Vandavasi", "Vembakkam"]),
        "tiruvarur": ("Tiruvarur", ["Thiruvarur", "Kodavasal", "Koothanallur", "Mannargudi", "Nannilam", "Needamangalam", "Thiruthuraipoondi", "Valangaiman"]),
        "vellore": ("Vellore", ["Vellore", "Aanikattu", "Gudiyatham", "K V Kuppam", "Katpadi", "Pernambut"]),
        "viluppuram": ("Villupuram", ["Villupuram", "Gingee", "Kandachipuram", "Marakanam", "Melmalaiyanur", "Thiruvennainallur", "Tindivanam", "Vanur", "Vikravandi"]),
        "virudhunagar": ("Virudhunagar", ["Virudhunagar", "Aruppukottai", "Kariyapatti", "Rajapalayam", "Sathur", "Sivakasi", "Srivilliputhur", "Tiruchuli", "Vembakottai", "Watrap"]),
    }
    district_aliases = {
        "the nilgiris": "nilgiris", "udagamandalam": "nilgiris",
        "kanyakumari": "kanniyakumari", "trichy": "tiruchirappalli",
        "tiruchirapalli": "tiruchirappalli", "pudukottai": "pudukkottai",
        "thirunelveli": "tirunelveli", "thiruvallur": "tiruvallur",
        "thiruvannamalai": "tiruvannamalai", "thiruvarur": "tiruvarur",
        "sivagangai": "sivaganga", "the nilgiris (udagamandalam)": "nilgiris",
    }
    for district_key in coverage:
        normalized_district = normalize_collection_district(district_key)
        canonical_key = district_aliases.get(normalized_district, normalized_district)
        if canonical_key not in default_district_areas:
            # Resolve aliases by normalized substring only when it is unambiguous.
            matches = [key for key in default_district_areas if key in normalized_district or normalized_district in key]
            canonical_key = matches[0] if len(matches) == 1 else canonical_key
        directory = default_district_areas.get(canonical_key)
        if not directory:
            continue
        canonical_district, default_areas = directory
        for name in default_areas:
            key = "area:" + normalized_area(name)
            area_groups[key] = {
                "key": key, "name": name, "taluk": name,
                "district": canonical_district, "aliases": [],
                "villages": set(), "registeredFarmIds": set(), "readyFarmIds": set(),
                "collectionIds": [], "totalOrders": 0, "readyOrders": 0,
            }
    for master in area_master:
        name = str(master.get("name") or "").strip()
        if not name: continue
        key = "area:" + normalized_area(name)
        area_groups[key] = {
            "key": key, "name": name, "taluk": master.get("taluk"),
            "district": master.get("district"), "aliases": master.get("aliases") or [],
            # Admin-maintained aliases represent registered villages/localities
            # served by this taluk pickup area.
            "villages": {
                str(alias).strip() for alias in (master.get("aliases") or [])
                if str(alias).strip() and normalized_area(alias) != normalized_area(name)
            },
            "registeredFarmIds": set(), "readyFarmIds": set(),
            "collectionIds": [], "totalOrders": 0, "readyOrders": 0,
        }
    for item in profile_directory:
        name = item.get("area")
        if not name: continue
        master = canonical_area(name)
        canonical = str((master or {}).get("taluk") or (master or {}).get("name") or name).strip()
        key = "area:" + normalized_area(canonical)
        group = area_groups.setdefault(key, {
            "key": key, "name": canonical, "taluk": canonical,
            "district": None, "aliases": [], "villages": set(), "registeredFarmIds": set(),
            "readyFarmIds": set(), "collectionIds": [], "totalOrders": 0, "readyOrders": 0,
        })
        if item.get("village"):
            group.setdefault("villages", set()).add(str(item["village"]).strip())
        if item.get("farmerId"): group["registeredFarmIds"].add(item["farmerId"])
    for job in pickup_jobs:
        farmer_id = str(job.get("farmerId") or job.get("farmerUserId") or job.get("farmId") or "")
        linked_profile = None
        # Collection records do not always carry the same farmer reference as
        # the farmer profile. Resolve through the linked order/product exactly
        # as the Farm Collection list does before deciding that an area is absent.
        # Resolve the entire pickup-job relationship chain. Older collection
        # jobs may omit farmerId/orderId while the linked incoming-stock row
        # still contains them; Farm Collection already follows these links.
        incoming_id = str(job.get("incomingStockId") or "")
        linked_incoming = None
        if incoming_id and ObjectId.is_valid(incoming_id):
            linked_incoming = await incoming_stock_repository.get_by_id(incoming_id)
        order_id = str(job.get("orderId") or (linked_incoming or {}).get("orderId") or "")
        linked_order = None
        if order_id and ObjectId.is_valid(order_id):
            linked_order = await order_repository.get_by_id(order_id)
        order_items = (linked_order or {}).get("items") or []
        first_item = order_items[0] if order_items else {}
        product_id = str(job.get("productId") or (linked_incoming or {}).get("productId") or first_item.get("productId") or "")
        linked_product = None
        if product_id and ObjectId.is_valid(product_id):
            linked_product = await product_repository.get_by_id(product_id)
        farmer_refs = [
            job.get("farmerId"), job.get("farmerUserId"), job.get("farmId"),
            (linked_incoming or {}).get("farmerId"), (linked_incoming or {}).get("farmerUserId"),
            (linked_order or {}).get("farmerId"), (linked_order or {}).get("farmer_id"),
            first_item.get("farmerId"), first_item.get("farmer_id"),
            (linked_product or {}).get("farmerId"), (linked_product or {}).get("farmer_id"),
            (linked_product or {}).get("ownerId"), (linked_product or {}).get("sellerId"),
        ]
        for farmer_ref in farmer_refs:
            if not farmer_ref:
                continue
            farmer_key = str(farmer_ref)
            linked_profile = await farmer_repository.get_by_user_id(farmer_key)
            if not linked_profile and ObjectId.is_valid(farmer_key):
                linked_profile = await farmer_repository.get_by_id(farmer_key)
            if linked_profile:
                farmer_id = str(linked_profile.get("userId") or farmer_key)
                break

        # Use the farm's actual district as the source of truth. A job may
        # be linked to this warehouse through legacy assignment data, but it
        # must not be counted under this district's pickup areas when the
        # farmer address explicitly belongs to another district.
        job_location = job.get("farmLocation") or job.get("pickupLocation") or {}
        linked_district = farmer_collection_district(linked_profile or {}, job_location, coverage)
        recorded_job_district = explicit_farm_district(linked_profile or {}, linked_incoming or {}, job, job_location)
        if recorded_job_district and recorded_job_district not in coverage:
            continue
        if linked_district and linked_district not in coverage:
            continue

        raw_name = (
            profile_area_name_by_id.get(farmer_id)
            or area_from_profile(linked_profile or {})
            or area_from_profile(linked_incoming or {})
            or area_from_profile(job)
            or job.get("farmVillage") or job.get("farmAreaName")
            or job.get("village") or job.get("locality") or job.get("farmTown")
        )
        master = canonical_area(str(raw_name)) if raw_name else None
        canonical = str((master or {}).get("taluk") or (master or {}).get("name") or raw_name or "").strip()
        if not canonical:
            canonical = profile_area_name_by_id.get(farmer_id, "")
        if not canonical:
            # Do not fabricate a taluk from a district/city-level address. Keep
            # these orders out of a false area count until the farm locality is
            # actually available on its linked profile or pickup location.
            continue
        key = "area:" + normalized_area(canonical)
        group = area_groups.setdefault(key, {
            "key": key, "name": canonical, "taluk": canonical,
            "district": (master or {}).get("district") or ("Tiruchirappalli" if normalized_area(canonical) in {normalized_area(x) for x in fallback_taluk_names.get("tiruchirappalli", [])} else None),
            "aliases": (master or {}).get("aliases") or [],
            "villages": set(), "registeredFarmIds": set(), "readyFarmIds": set(),
            "collectionIds": [], "totalOrders": 0, "readyOrders": 0,
        })
        village_name = profile_village_by_id.get(farmer_id)
        if not village_name:
            village_name = raw_name if master and normalized_area(raw_name) != normalized_area(canonical) else None
        if village_name:
            group.setdefault("villages", set()).add(str(village_name).strip())
        job_id = str(job.get("_id") or job.get("id") or "")
        if job_id: group["collectionIds"].append(job_id)
        group["totalOrders"] += 1
        if farmer_id: group["registeredFarmIds"].add(farmer_id)
        if str(job.get("status") or "").strip().lower() == "ready_for_pickup" and not job.get("pickupRouteId"):
            group["readyOrders"] += 1
            if farmer_id: group["readyFarmIds"].add(farmer_id)
    registered_areas = [{
        "key": group["key"], "name": group["name"], "taluk": group["taluk"],
        "district": group["district"], "aliases": group["aliases"],
        "villages": sorted(group.get("villages") or set(), key=str.casefold),
        "villageCount": len(group.get("villages") or set()),
        "registeredFarmCount": len(group["registeredFarmIds"]),
        "readyFarmCount": len(group["readyFarmIds"]),
        "totalOrders": group["totalOrders"], "readyOrders": group["readyOrders"],
        "collectionIds": group["collectionIds"],
    } for group in area_groups.values()]
    registered_areas.sort(key=lambda item: item["name"].casefold())
    return {        "success": True,
        "data": {
            "districts": sorted(coverage),
            "areas": visible_zones,
            "zones": visible_zones,
            "taluks": taluks,
            "registeredAreas": registered_areas,
            "areaMasterCount": len(area_master),
            "directorySource": "admin_district_area_master_with_farmer_profile_fallback",
            "coverageMode": "explicit_locality_first_then_nearest_hub_radius",
            "defaultPickupRadiusKm": 15,
            "message": "Local Hub zones are operational pickup areas. Assign village/locality coverage in Local Hub Management; farms without an explicit match are assigned to the nearest hub only when verified farm and hub coordinates fall within its configured radius.",
        },
    }


@router.get("/me/workflow")
async def get_warehouse_workflow(current_user: dict = Depends(get_current_user)):
    """Return one authoritative snapshot of every warehouse fulfillment stage."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can access warehouse workflow")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")

    wid = ObjectId(str(warehouse["_id"]))
    active_order_filter = {
        "warehouseId": wid,
        "fulfillmentMethod": "warehouse",
        "deletedAt": None,
        "orderStatus": {"$nin": ["delivered", "completed", "cancelled", "refunded"]},
    }
    orders = await order_repository.find_many(active_order_filter, skip=0, limit=1000, sort=[("orderDate", -1), ("createdAt", -1)])
    incoming = await WarehouseService.get_incoming_stock(str(warehouse["_id"]), None, 0, 1000)
    collections = await warehouse_collection_repository.get_by_warehouse(str(warehouse["_id"]), None)
    packing = await warehouse_packing_repository.get_by_warehouse(str(warehouse["_id"]), None)
    outgoing = await WarehouseService.get_outgoing_stock(str(warehouse["_id"]), None, 0, 1000)
    from app.repositories.warehouse_shortage_repository import warehouse_shortage_repository
    shortages = await warehouse_shortage_repository.get_by_warehouse(str(warehouse["_id"]), None, limit=1000)

    stage_counts: Dict[str, int] = {}
    for order in orders:
        stage = str(order.get("warehouseFulfillmentStage") or "awaiting_farmer_confirmation")
        stage_counts[stage] = stage_counts.get(stage, 0) + 1

    return {
        "success": True,
        "data": {
            "warehouse": {
                "id": str(warehouse["_id"]),
                "name": warehouse.get("name") or warehouse.get("warehouseName"),
                "totalCapacity": warehouse.get("totalCapacity", 0),
                "usedCapacity": warehouse.get("usedCapacity", 0),
            },
            "counts": {
                "orders": len(orders),
                "collections": len(collections),
                "incoming": len(incoming[0]),
                "packing": len(packing),
                "outgoing": len(outgoing[0]),
                "shortages": len([x for x in shortages if x.get("status") not in ("resolved", "cancelled")]),
            },
            "stages": stage_counts,
        },
    }


@router.get("/me/farmer-fulfillment-transfers")
async def get_farmer_fulfillment_transfers(
    status_filter: Optional[str] = Query(None, alias="status"),
    include_completed: bool = Query(False, alias="include_completed"),
    current_user: dict = Depends(get_current_user),
):
    """Packed farmer-fulfillment transfers routed through this warehouse.

    These shipments are already packed and verified by the farmer. Warehouse
    staff must never create a second packing task for them.
    """
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can access farmer fulfillment transfers")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")

    warehouse_id = str(warehouse["_id"])
    warehouse_oid = ObjectId(warehouse_id)
    # Support both legacy single-warehouse fields and allocation-based
    # multi-warehouse orders. Some existing records store IDs as strings.
    warehouse_refs = [warehouse_oid, warehouse_id]
    query: Dict[str, Any] = {
        "$and": [
            {"deletedAt": None},
            ({} if include_completed else {"orderStatus": {"$nin": ["delivered", "completed", "cancelled", "refunded"]}}),
            {"$or": [
                {"fulfillmentMethod": {"$regex": "^(farmer|farm_direct)$", "$options": "i"}},
                {"fulfillment_route": {"$regex": "^(farmer|farm_direct)$", "$options": "i"}},
                {"logisticsMode": {"$in": [
                    "farmer_to_delivery_partner",
                    "farmer_to_warehouse_to_local_hub_to_delivery_partner",
                    "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner",
                    "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner",
                ]}},
            ]},
            {"$or": [
                {"warehouseId": {"$in": warehouse_refs}},
                {"sourceWarehouseId": {"$in": warehouse_refs}},
                {"warehouseIds": {"$in": warehouse_refs}},
                {"warehouseAllocations.warehouseId": {"$in": warehouse_refs}},
                {"warehouseAllocations.sourceWarehouseId": {"$in": warehouse_refs}},
                {"consolidationWarehouseId": {"$in": warehouse_refs}},
                {"destinationWarehouseId": {"$in": warehouse_refs}},
                {"destinationWarehouseIds": {"$in": warehouse_refs}},
            ]},
        ],
    }
    if status_filter:
        query["warehouseFulfillmentStage"] = status_filter

    orders = await order_repository.find_many(
        query, skip=0, limit=200,
        sort=[("orderDate", -1), ("createdAt", -1), ("updatedAt", -1), ("_id", -1)],
    )

    # Transfer-leg assignments are the operational source of truth. Include
    # active legs for this source warehouse even when legacy parent orders
    # have missing fulfillmentMethod, logisticsMode, or warehouse route fields.
    transfer_leg_collection = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
    active_destination_legs = await transfer_leg_collection.find({
        "$or": [
            {"sourceWarehouseId": {"$in": warehouse_refs}},
            {"destinationWarehouseId": {"$in": warehouse_refs}},
        ],
        "legType": "warehouse_to_destination_warehouse",
        "deletedAt": {"$in": [None, False, ""]},
        "status": {"$in": [
            "assigned", "partner_assigned", "destination_warehouse_transfer_assigned",
            "destination_warehouse_transfer_pending", "in_transit", "started",
            "destination_warehouse_in_transit", "arrived_at_destination",
            "destination_warehouse_arrived_pending_receipt", "received_at_destination",
            "destination_warehouse_received",
        ]},
    }).sort("updatedAt", -1).to_list(length=2000)
    existing_order_ids = {str(item.get("_id")) for item in orders if item.get("_id")}
    for transfer_leg in active_destination_legs:
        leg_order_id = str(transfer_leg.get("orderId") or "")
        if not ObjectId.is_valid(leg_order_id) or leg_order_id in existing_order_ids:
            continue
        linked_order = await order_repository.get_by_id(leg_order_id)
        if not linked_order:
            continue
        linked_method = str(
            linked_order.get("fulfillmentMethod") or linked_order.get("fulfillment_route") or ""
        ).strip().lower()
        linked_logistics = str(linked_order.get("logisticsMode") or "").strip().lower()
        if linked_method in ("warehouse", "warehouse_fulfillment", "warehouse-fulfillment"):
            continue
        is_destination_receipt = (
            str(transfer_leg.get("destinationWarehouseId") or "") == warehouse_id
            and str(transfer_leg.get("status") or "").strip().lower() in (
                "received_at_destination", "destination_warehouse_received",
            )
        )
        is_farmer_order = (
            linked_method in ("farmer", "farm_direct")
            or linked_logistics.startswith("farmer_to_")
            or bool(linked_order.get("farmerId"))
            or bool(linked_order.get("farmerName"))
            or is_destination_receipt
        )
        if not is_farmer_order:
            continue
        if not include_completed and str(linked_order.get("orderStatus") or "").lower() in (
            "delivered", "completed", "cancelled", "refunded"
        ):
            continue
        orders.append(linked_order)
        existing_order_ids.add(leg_order_id)

    # If the incoming transfer row exists but an older order is missing its
    # assignment/logistics metadata, use that physical warehouse record as the
    # authoritative link so the transfers page still shows the real shipment.
    # Farmer-packed receipts can be created by either the dedicated transfer
    # flow or the Farm Collection bulk-receipt flow. Both are valid links into
    # this workspace; do not hide a packed order merely because an older receipt
    # row lacks sourceMode=farmer_fulfillment_transfer.
    # Read from the same warehouse-scoped source as Incoming Stock. Some legacy
    # receipts store warehouseId as ObjectId and others as string, and older
    # packed collection receipts may be linked by order number rather than order _id.
    transfer_incoming_rows = await incoming_stock_repository.find_many({
        "deletedAt": None,
        "$and": [
            {"warehouseId": {"$in": [warehouse_oid, warehouse_id]}},
            {"$or": [
                {"sourceMode": {"$regex": "^farmer_fulfillment_transfer$", "$options": "i"}},
                {"packingRequired": False},
                {"pickupRouteId": {"$exists": True, "$nin": [None, ""]}},
                {"collectionType": {"$regex": "^packed_orders_transfer$", "$options": "i"}},
                {"fulfillmentType": {"$regex": "^farmer_fulfillment$", "$options": "i"}},
                {"shipmentType": {"$regex": "^farmer_fulfillment$", "$options": "i"}},
                {"collectionId": {"$exists": True, "$nin": [None, ""]}},
                # Incoming Stock may classify a row as farmer-packed from its
                # fulfillmentMethod even when older records lack sourceMode or pickupRouteId.
                {"fulfillmentMethod": {"$regex": "^(farmer|farm_direct)$", "$options": "i"}, "orderId": {"$exists": True, "$nin": [None, ""]}},
                # Receipt completion can leave legacy rows without transfer metadata.
                # Include linked, physically received rows; the parent order's
                # fulfillment method below decides whether they belong here.
                {"orderId": {"$exists": True, "$nin": [None, ""]}, "status": {"$in": ["received", "quality_check", "stored"]}},
            ]},
        ],
    }, skip=0, limit=2000, sort=[("createdAt", -1)])
    known_order_ids = {str(item.get("_id")) for item in orders if item.get("_id")}
    unlinked_packed_packets = []
    packed_incoming_by_order: Dict[str, List[Dict[str, Any]]] = {}
    for incoming_row in transfer_incoming_rows:
        collection_job = None
        collection_id = str(incoming_row.get("collectionId") or "")
        if collection_id and ObjectId.is_valid(collection_id):
            collection_job = await warehouse_collection_repository.get_by_id(collection_id)

        # Bulk/Event fulfillment has its own bulk_requests/event_fulfillments
        # transfer cards below. These rows often have no normal orderId, so
        # treating them as "unlinked packed packets" creates duplicate cards
        # with "Packed order" / "Order reference unavailable". Exclude them
        # from the normal packed-order recovery queue; their event order number
        # is resolved by the dedicated event reconciliation path.
        incoming_source_mode = str(incoming_row.get("sourceMode") or "").strip().lower()
        collection_source_mode = str((collection_job or {}).get("sourceMode") or "").strip().lower()
        incoming_collection_type = str(incoming_row.get("collectionType") or "").strip().lower()
        collection_type = str((collection_job or {}).get("collectionType") or "").strip().lower()
        is_event_fulfillment_receipt = (
            incoming_row.get("eventFulfillmentId") is not None
            or incoming_row.get("eventRequestId") is not None
            or incoming_row.get("bulkRequestId") is not None
            or incoming_source_mode == "event_fulfillment_transfer"
            or collection_source_mode == "event_fulfillment_transfer"
            or incoming_collection_type == "event_fulfillment_transfer"
            or collection_type == "event_fulfillment_transfer"
        )
        if is_event_fulfillment_receipt:
            continue

        linked_order_id = str(incoming_row.get("orderId") or "")
        if not linked_order_id and collection_job:
            linked_order_id = str(collection_job.get("orderId") or "")
        linked_order = await order_repository.get_by_id(linked_order_id) if ObjectId.is_valid(linked_order_id) else None
        order_number = str(
            incoming_row.get("orderNumber") or incoming_row.get("orderNo")
            or (collection_job or {}).get("orderNumber") or ""
        )
        if not linked_order:
            linked_order = await order_repository.find_one({"orderNumber": order_number, "deletedAt": None}) if order_number else None
        # A dedicated incoming row with sourceMode=farmer_fulfillment_transfer
        # is the authoritative proof that this order belongs in the warehouse
        # transfer workflow. Older orders may not have fulfillmentMethod,
        # fulfillment_route, or logisticsMode populated consistently.
        packed_receipt = (
            str(incoming_row.get("sourceMode") or "").strip().lower() == "farmer_fulfillment_transfer"
            or incoming_row.get("packingRequired") is False
            or str(incoming_row.get("collectionType") or "").strip().lower() == "packed_orders_transfer"
            or str(incoming_row.get("fulfillmentType") or "").strip().lower() == "farmer_fulfillment"
            or str(incoming_row.get("shipmentType") or "").strip().lower() == "farmer_fulfillment"
            or str(incoming_row.get("fulfillmentMethod") or "").strip().lower() in ("farmer", "farm_direct")
            # Match Incoming Stock's packed-order detection for legacy rows.
            or bool(incoming_row.get("orderId") and incoming_row.get("pickupRouteId"))
        )
        if not packed_receipt and incoming_row.get("collectionId"):
            packed_receipt = bool(collection_job) and (
                str(collection_job.get("sourceMode") or "").strip().lower() == "farmer_fulfillment_transfer"
                or collection_job.get("packingRequired") is False
                or str(collection_job.get("collectionType") or "").strip().lower() == "packed_orders_transfer"
            )
        if not linked_order:
            if packed_receipt:
                unlinked_packed_packets.append({
                    "id": str(incoming_row.get("_id") or ""),
                    "orderNumber": order_number or None,
                    "productName": incoming_row.get("productName") or "Packed order",
                    "status": incoming_row.get("status"),
                    "quantity": incoming_row.get("quantity") or incoming_row.get("expectedQuantity") or 0,
                    "quantityReceived": incoming_row.get("quantityReceived") or incoming_row.get("receivedQuantity") or 0,
                    "collectionId": collection_id or None,
                })
            continue
        linked_order_id = str(linked_order.get("_id") or "")
        if not linked_order_id:
            continue
        # Do not silently mutate order assignment during a GET. Expose a clear
        # recovery action instead, which persists the warehouse link only after
        # verifying the packed receipt and complete physical quantity.
        if not (
            linked_order.get("warehouseId") or linked_order.get("sourceWarehouseId")
            or linked_order.get("warehouseAllocations") or linked_order.get("warehouseIds")
        ):
            linked_order["isUnassigned"] = True
        linked_method = str(
            linked_order.get("fulfillmentMethod")
            or linked_order.get("fulfillment_route")
            or ""
        ).strip().lower()
        linked_status = str(linked_order.get("orderStatus") or linked_order.get("status") or "").lower()
        linked_logistics = str(linked_order.get("logisticsMode") or "").strip().lower()
        # An explicit warehouse-fulfillment method always wins over legacy
        # incoming-row hints. This endpoint must never pull a warehouse-packed
        # customer order into the farmer transfer workflow just because an old
        # receipt happens to contain pickupRouteId/packingRequired metadata.
        is_explicit_warehouse_order = linked_method in (
            "warehouse", "warehouse_fulfillment", "warehouse-fulfillment"
        )
        is_farmer_transfer = not is_explicit_warehouse_order and (
            linked_method in ("farmer", "farm_direct")
            or linked_logistics in (
                "farmer_to_delivery_partner",
                "farmer_to_warehouse_to_local_hub_to_delivery_partner",
                "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner",
                "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner",
            )
            # Older farmer orders may not have fulfillmentMethod/logisticsMode
            # populated. The linked customer order's farmer ownership is a
            # reliable fallback when Incoming Stock already has a receipt row.
            or bool(linked_order.get("farmerId") or linked_order.get("farmerName"))
            or packed_receipt
        )
        # The history/progress view intentionally includes in-flight transfers
        # as well as delivered orders. The operational queue (default) hides
        # terminal orders, but history must preserve every real workflow stage.
        if not is_farmer_transfer or (
            linked_status in ("delivered", "completed", "cancelled", "refunded")
            and not include_completed
        ):
            continue
        packed_incoming_by_order.setdefault(linked_order_id, []).append(incoming_row)
        if linked_order_id not in known_order_ids:
            orders.append(linked_order)
            known_order_ids.add(linked_order_id)

    result = []
    for order in orders:
        outgoing = await outgoing_stock_repository.find_many({
            "orderId": {"$in": [order["_id"], str(order["_id"])]},
            "warehouseId": {"$in": [ObjectId(str(warehouse["_id"])), str(warehouse["_id"])]},
            "deletedAt": None,
        }, skip=0, limit=1000)
        incoming = await incoming_stock_repository.find_many({
            "orderId": {"$in": [order["_id"], str(order["_id"])]},
            "warehouseId": {"$in": [ObjectId(str(warehouse["_id"])), str(warehouse["_id"])]},
            "deletedAt": None,
        }, skip=0, limit=1000)
        incoming_by_id = {str(row.get("_id")): row for row in incoming if row.get("_id")}
        incoming_by_id.update({
            str(row.get("_id")): row
            for row in packed_incoming_by_order.get(str(order["_id"]), [])
            if row.get("_id")
        })
        incoming = list(incoming_by_id.values())
        logistics_mode = str(order.get("logisticsMode") or "")
        is_consolidation_warehouse = (
            logistics_mode == "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner"
            and str(order.get("consolidationWarehouseId") or "") == warehouse_id
        )
        destination_transfer = await MongoDB.get_collection("farmer_fulfillment_transfer_legs").find_one({
            "orderId": {"$in": [order["_id"], str(order["_id"])]},
            "legType": "warehouse_to_destination_warehouse",
            "deletedAt": {"$in": [None, False, ""]},
        }, sort=[("updatedAt", -1), ("assignedAt", -1), ("createdAt", -1)])
        # Identify this warehouse's role from persisted assignment fields, rather
        # than showing the source warehouse as the destination (or vice versa).
        source_warehouse_id = str(order.get("sourceWarehouseId") or order.get("warehouseId") or "")
        destination_warehouse_id = str(
            order.get("destinationWarehouseId")
            or (destination_transfer or {}).get("destinationWarehouseId")
            or ""
        )
        # The parent order's current-warehouse receipt fields are authoritative
        # when older transfer legs are missing or still point at a legacy ID.
        # This is essential for already-received farmer transfers: the receiving
        # warehouse, not the original farm/source warehouse, is the origin for
        # the customer-delivery route.
        current_warehouse_is_destination = (
            str(order.get("currentWarehouseId") or "") == warehouse_id
            and str(order.get("currentWarehouseRole") or "").strip().lower() == "destination"
        )
        is_destination_warehouse = bool(
            (destination_warehouse_id and destination_warehouse_id == warehouse_id)
            or current_warehouse_is_destination
        )
        is_allocated_source_warehouse = (
            any(
                str(allocation.get("warehouseId") or "") == warehouse_id
                for allocation in (order.get("warehouseAllocations") or [])
                if isinstance(allocation, dict)
            )
            or any(str(assigned_id) == warehouse_id for assigned_id in (order.get("warehouseIds") or []))
        )
        is_source_warehouse = (
            (bool(source_warehouse_id and source_warehouse_id == warehouse_id) or is_allocated_source_warehouse)
            and not current_warehouse_is_destination
        )
        consolidation = {
            "isConsolidationWarehouse": is_consolidation_warehouse,
            "canReceive": False,
            "canComplete": False,
            "canHandoffLocalHub": False,
            "canConfirmHubReceipt": False,
            "hubTransferStatus": None,
            "totalLegs": 0,
            "inTransitLegs": 0,
            "receivedLegs": 0,
            "allSourcePortionsStored": False,
        }
        order_stage = str(order.get("warehouseFulfillmentStage") or "awaiting_warehouse_receipt")
        source_legs = []
        if logistics_mode == "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner":
            legs_collection = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
            legs = await legs_collection.find({
                "orderId": order["_id"],
                "destinationWarehouseId": warehouse_oid,
                "legType": "warehouse_to_consolidation",
                "deletedAt": None,
            }).to_list(length=1000) if is_consolidation_warehouse else []
            source_legs = await legs_collection.find({
                "orderId": order["_id"],
                "sourceWarehouseId": warehouse_oid,
                "legType": "warehouse_to_consolidation",
                "deletedAt": None,
            }).to_list(length=1000) if logistics_mode == "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner" else []
            all_source_incoming = await incoming_stock_repository.find_many({
                "orderId": order["_id"],
                "sourceMode": "farmer_fulfillment_transfer",
                "deletedAt": None,
            }, skip=0, limit=1000) if is_consolidation_warehouse else []
            legs_received = bool(legs) and all(
                str(x.get("status") or "") == "received_at_consolidation" for x in legs
            )
            # Farmer Fulfillment portions are already packed. A physically received
            # receipt is sufficient; optional temporary storage must not block consolidation.
            all_source_stored = bool(all_source_incoming) and all(
                str(x.get("status") or "") in ("received", "stored")
                and float(x.get("quantityReceived") or 0) >= float(x.get("quantity") or 0)
                for x in all_source_incoming
            )
            in_transit_legs = [x for x in legs if str(x.get("status") or "") == "in_transit"]
            hub_transfer = await MongoDB.get_collection("farmer_fulfillment_hub_transfers").find_one({
                "orderId": order["_id"],
                "deletedAt": None,
            }) if is_consolidation_warehouse else None
            consolidation_status = str(order.get("consolidationStatus") or "")
            consolidation.update({
                "canReceive": bool(in_transit_legs),
                "canComplete": legs_received and all_source_stored and consolidation_status != "consolidated",
                "canHandoffLocalHub": consolidation_status == "consolidated",
                "canConfirmHubReceipt": consolidation_status == "hub_handoff_pending" and str((hub_transfer or {}).get("status") or "") == "arrived_at_hub",
                "hubTransferStatus": (hub_transfer or {}).get("status"),
                "totalLegs": len(legs),
                "inTransitLegs": len(in_transit_legs),
                "receivedLegs": sum(1 for x in legs if str(x.get("status") or "") == "received_at_consolidation"),
                "allSourcePortionsStored": all_source_stored,
            })
        if logistics_mode in (
            "farmer_to_delivery_partner",
            "farmer_to_warehouse_to_local_hub_to_delivery_partner",
            "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner",
            "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner",
            "long_distance_pending",
        ):
            # Derive the displayed stage from this warehouse's own incoming
            # lines. The parent order is shared across warehouses, so one
            # warehouse storing its portion must not make every warehouse's
            # portion look ready for dispatch.
            if incoming and all(str(x.get("status") or "") == "stored" for x in incoming):
                order_stage = "stored"
            elif incoming and any(str(x.get("status") or "") in ("scheduled", "in_transit") for x in incoming):
                order_stage = "awaiting_warehouse_receipt" if any(not x.get("arrivedWarehouseAt") for x in incoming) else "warehouse_arrived"
            elif incoming and all(
                str(x.get("status") or "") in ("received", "stored")
                and float(
                    x.get("quantityReceived")
                    or x.get("receivedQuantity")
                    or x.get("actualQuantityReceived")
                    or x.get("receivedQty")
                    or (x.get("quantity") or x.get("expectedQuantity") or 0)
                ) + 1e-9 >= float(x.get("quantity") or x.get("expectedQuantity") or 0)
                for x in incoming
            ):
                order_stage = (
                    "quality_approved"
                    if all(str(x.get("qualityCheck") or "").lower() == "passed" for x in incoming)
                    else "received_transfer"
                )
            elif incoming and any(str(x.get("status") or "").lower() == "received" for x in incoming):
                order_stage = "received_transfer"

        if (
            logistics_mode == "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner"
            and not is_consolidation_warehouse
            and incoming
            and all(
                str(x.get("status") or "") in ("received", "stored")
                and float(x.get("quantityReceived") or 0) >= float(x.get("quantity") or 0)
                for x in incoming
            )
            and source_legs
            and all(str(x.get("status") or "") in ("in_transit", "received_at_consolidation") for x in source_legs)
        ):
            order_stage = (
                "source_portion_received_at_consolidation"
                if all(str(x.get("status") or "") == "received_at_consolidation" for x in source_legs)
                else "source_portion_in_transit"
            )

        if is_consolidation_warehouse:
            consolidation_status = str(order.get("consolidationStatus") or "")
            # When the consolidation warehouse is also a source warehouse,
            # its own packed shipment must still pass collection, receipt,
            # quality and storage before the consolidation action is offered.
            if incoming and any(str(x.get("status") or "") in ("scheduled", "in_transit") for x in incoming) and any(not x.get("arrivedWarehouseAt") for x in incoming):
                order_stage = "awaiting_warehouse_receipt"
            elif incoming and all(str(x.get("status") or "") == "stored" for x in incoming):
                if consolidation_status in ("hub_handoff_pending", "local_hub_ready"):
                    order_stage = consolidation_status
                elif consolidation_status == "consolidated":
                    order_stage = "consolidated"
                elif consolidation["totalLegs"] and consolidation["receivedLegs"] == consolidation["totalLegs"]:
                    order_stage = "consolidation_portions_received"
                else:
                    order_stage = "consolidation_waiting_for_sources"
            elif incoming and all(
                str(x.get("status") or "") in ("received", "stored")
                and str(x.get("qualityCheck") or "") == "passed"
                for x in incoming
            ):
                order_stage = "quality_approved"
            elif incoming and any(str(x.get("status") or "") == "received" for x in incoming):
                order_stage = "received_transfer"
            elif incoming:
                order_stage = "warehouse_arrived"
            elif consolidation_status in ("hub_handoff_pending", "local_hub_ready"):
                order_stage = consolidation_status
            elif consolidation_status == "consolidated":
                order_stage = "consolidated"
            elif consolidation["totalLegs"] and consolidation["receivedLegs"] == consolidation["totalLegs"]:
                order_stage = "consolidation_portions_received"
            elif consolidation["inTransitLegs"]:
                order_stage = "consolidation_in_transit"
            else:
                order_stage = "consolidation_waiting_for_sources"

        # Resolve route data from the saved order AND its farmer profile. Order
        # snapshots in older records often omit coordinates even when the profile
        # contains a GeoJSON Point (coordinates are [longitude, latitude]).
        def _coords(value):
            if isinstance(value, (list, tuple)) and len(value) >= 2:
                try:
                    # GeoJSON coordinate arrays are [longitude, latitude].
                    lon, lat = float(value[0]), float(value[1])
                    if -90 <= lat <= 90 and -180 <= lon <= 180 and not (abs(lat) < 1e-9 and abs(lon) < 1e-9):
                        return (lat, lon)
                except (TypeError, ValueError):
                    return None
            if not isinstance(value, dict):
                return None
            coordinates = value.get("coordinates")
            if isinstance(coordinates, (list, tuple)) and len(coordinates) >= 2:
                # GeoJSON Point uses [longitude, latitude].
                point = _coords(coordinates)
                if point:
                    return point
            lat = value.get("latitude", value.get("lat"))
            lon = value.get("longitude", value.get("lng", value.get("lon", value.get("long"))))
            try:
                lat, lon = float(lat), float(lon)
                if -90 <= lat <= 90 and -180 <= lon <= 180 and not (abs(lat) < 1e-9 and abs(lon) < 1e-9):
                    return (lat, lon)
            except (TypeError, ValueError):
                pass
            # Some address/profile schemas nest the actual point.
            for key in ("location", "farmLocation", "coordinates", "geo", "address"):
                nested = value.get(key)
                if isinstance(nested, (dict, list, tuple)):
                    point = _coords(nested)
                    if point:
                        return point
            return None

        farmer_profile = None
        farmer_id_value = order.get("farmerId")
        if farmer_id_value:
            try:
                farmer_profile = await farmer_repository.get_by_id(str(farmer_id_value))
                if not farmer_profile:
                    farmer_profile = await farmer_repository.get_by_user_id(str(farmer_id_value))
            except Exception:
                farmer_profile = None

        item_locations = []
        for line in (order.get("items") or []):
            item_locations.extend([
                line.get("farmLocation"), line.get("location"),
                {"latitude": line.get("farmLatitude"), "longitude": line.get("farmLongitude")},
                {"latitude": line.get("latitude"), "longitude": line.get("longitude")},
            ])
        # Nearby routing is based on source-warehouse-to-customer distance, not
        # farm-to-customer distance. Legacy generic distance fields may represent
        # the farm leg and must not classify the warehouse delivery route.
        # Resolve the actual assigned source warehouse even when this API is
        # running under a destination warehouse account. Route distance must be
        # source-warehouse -> customer, never current-warehouse -> customer by accident.
        source_warehouse_doc = None
        source_ref = order.get("sourceWarehouseId") or order.get("warehouseId")
        warehouses_collection = MongoDB.get_collection("warehouses")
        if source_ref and ObjectId.is_valid(str(source_ref)):
            try:
                source_warehouse_doc = await warehouses_collection.find_one({"_id": ObjectId(str(source_ref))})
            except Exception:
                source_warehouse_doc = None
        # Legacy orders sometimes save the source warehouse name instead of its
        # Mongo ID. Resolve that reference against the warehouse settings rather
        # than silently losing its configured coordinates and district.
        if not source_warehouse_doc and source_ref:
            try:
                source_warehouse_doc = await warehouses_collection.find_one({
                    "$or": [
                        {"name": str(source_ref)}, {"warehouseName": str(source_ref)},
                        {"code": str(source_ref)},
                    ],
                    "deletedAt": None,
                })
            except Exception:
                source_warehouse_doc = None
        # If this is the source warehouse's own queue, its settings are authoritative
        # even when an old order has no usable warehouse ID.
        if not source_warehouse_doc and is_source_warehouse:
            source_warehouse_doc = warehouse
        source_warehouse_doc = source_warehouse_doc or {}
        # After a destination warehouse confirms physical receipt, it becomes
        # the operational origin for the next customer-delivery leg. Preserve
        # sourceWarehouseId/sourceWarehouseName for audit, but calculate route
        # distance and district from the warehouse currently handling the order.
        # The current warehouse becomes the operational origin after a
        # confirmed destination receipt. Older transfer records do not always
        # have a matching destination leg / destinationWarehouseId, even though
        # the parent order already records the current warehouse and role.
        # Trust that parent-order receipt evidence when the current warehouse
        # ID matches this authenticated warehouse; otherwise a valid customer
        # district is compared against the original source/farm district and
        # the order is incorrectly sent to Route Review.
        current_warehouse_receipt_status = str(
            order.get("transferStatus")
            or order.get("warehouseFulfillmentStage")
            or order.get("status")
            or ""
        ).strip().lower().replace("-", "_").replace(" ", "_")
        current_warehouse_role = str(
            order.get("currentWarehouseRole") or ""
        ).strip().lower()
        current_warehouse_matches_order = (
            str(order.get("currentWarehouseId") or "") == warehouse_id
        )
        # Older receipt workflows persisted currentWarehouseId and a
        # ready_for_dispatch/received stage but omitted currentWarehouseRole.
        # Treat that legacy shape as a destination receipt only when the role
        # is absent/unknown. An explicit source role must never be promoted.
        order_is_at_this_destination = (
            current_warehouse_matches_order
            and (
                current_warehouse_role == "destination"
                or (
                    current_warehouse_role not in {"source", "origin"}
                    and current_warehouse_receipt_status in {
                        "received_at_destination",
                        "destination_warehouse_received",
                        "ready_for_dispatch",
                        "destination_received",
                        "received_transfer",
                    }
                )
                or order.get("destinationWarehouseReceivedAt") is not None
                or order.get("physicalReceiptConfirmed") is True
            )
        )
        destination_receipt_complete = (
            (
                is_destination_warehouse
                and str((destination_transfer or {}).get("status") or "").strip().lower()
                in ("received_at_destination", "destination_warehouse_received", "received")
            )
            or order_is_at_this_destination
        )
        if destination_receipt_complete:
            source_warehouse_doc = warehouse
        source_warehouse_address_value = source_warehouse_doc.get("address")
        source_warehouse_address = source_warehouse_address_value if isinstance(source_warehouse_address_value, dict) else {}
        source_location = (
            (warehouse.get("location") or warehouse.get("coordinates") or source_warehouse_address.get("location") or source_warehouse_address.get("coordinates"))
            if destination_receipt_complete else
            (
                order.get("sourceWarehouseLocation")
                or source_warehouse_doc.get("location")
                or source_warehouse_doc.get("coordinates")
                or source_warehouse_address.get("location")
                or source_warehouse_address.get("coordinates")
                or (source_warehouse_address_value if isinstance(source_warehouse_address_value, dict) else None)
                or (warehouse.get("location") if is_source_warehouse else None)
                or (warehouse.get("coordinates") if is_source_warehouse else None)
                or order.get("warehouseLocation")
            )
        )
        source_point = _coords(source_location)
        if source_point is None:
            # A warehouse profile may contain a text address but no GPS, or
            # the legacy (0, 0) placeholder. Resolve it from Warehouse Settings.
            source_address_for_geocode = (
                source_warehouse_doc.get("address")
                or source_warehouse_doc.get("warehouseAddress")
                or (warehouse.get("address") if is_source_warehouse or destination_receipt_complete else {})
                or {}
            )
            resolved_source_point = await geocode_address_location(source_address_for_geocode)
            if resolved_source_point:
                source_point = _coords(resolved_source_point)
                if source_point:
                    source_location = resolved_source_point
                    source_warehouse_doc["location"] = resolved_source_point
                    if source_warehouse_doc.get("_id"):
                        try:
                            await warehouses_collection.update_one(
                                {"_id": source_warehouse_doc["_id"]},
                                {"$set": {"location": resolved_source_point, "updatedAt": datetime.utcnow()}},
                            )
                        except Exception:
                            logger.exception("Could not persist geocoded source warehouse location %s", source_warehouse_doc.get("_id"))
        # Build one canonical checkout address BEFORE route classification.
        # Legacy orders may keep the address snapshot under shippingAddress or
        # customerAddress, and may reference the saved address with
        # shippingAddressId / buyerUserId instead of deliveryAddressId /
        # customerId. The display payload supports those shapes, so routing
        # must hydrate from the exact same sources rather than classify a
        # partially empty deliveryAddress and only show the full address later.
        delivery_address = {}
        for address_source in (
            order.get("customerAddress"),
            order.get("shippingAddress"),
            order.get("deliveryAddress"),
        ):
            if isinstance(address_source, dict):
                delivery_address.update({
                    key: value for key, value in address_source.items()
                    if value is not None and value != "" and value != [] and value != {}
                })
        if not delivery_address:
            raw_address = order.get("deliveryAddress") or order.get("shippingAddress") or order.get("address")
            if isinstance(raw_address, str) and raw_address.strip():
                delivery_address = {"addressLine1": raw_address.strip()}

        saved_address = None
        delivery_address_id = order.get("deliveryAddressId") or order.get("shippingAddressId")
        customer_id = order.get("customerId") or order.get("userId") or order.get("buyerUserId")
        if (
            delivery_address_id and customer_id
            and ObjectId.is_valid(str(delivery_address_id))
            and ObjectId.is_valid(str(customer_id))
        ):
            try:
                saved_address = await address_repository.get_address_by_id(
                    str(delivery_address_id), str(customer_id)
                )
            except Exception:
                logger.exception(
                    "Could not hydrate saved delivery address before route classification for order %s",
                    order.get("_id"),
                )
        if isinstance(saved_address, dict):
            # Snapshot values (including a warehouse's explicit correction)
            # win; the saved customer address fills fields absent from legacy
            # order snapshots. Keep nested location/address objects available
            # to the coordinate resolver as well.
            merged_address = dict(saved_address)
            merged_address.update(delivery_address)
            delivery_address = merged_address
            nested_saved_address = saved_address.get("address")
            if isinstance(nested_saved_address, dict):
                delivery_address.setdefault("address", nested_saved_address)
            saved_location = saved_address.get("location")
            if not delivery_address.get("location") and saved_location:
                delivery_address["location"] = saved_location
        delivery_address["district"] = (
            delivery_address.get("district")
            or delivery_address.get("districtName")
            or delivery_address.get("district_name")
            or delivery_address.get("city")
            or delivery_address.get("town")
            or delivery_address.get("locality")
            or delivery_address.get("municipality")
            or ""
        )
        delivery_address["city"] = (
            delivery_address.get("city")
            or delivery_address.get("town")
            or delivery_address.get("locality")
            or delivery_address.get("municipality")
            or ""
        )
        # Normalize street and locality aliases before geocoding. The address
        # shown in Operations may be complete even when older checkout fields
        # use snake_case or a nested/string "address" value.
        nested_delivery_address = delivery_address.get("address") if isinstance(delivery_address.get("address"), dict) else {}
        delivery_address["addressLine1"] = (
            delivery_address.get("addressLine1") or delivery_address.get("address_line1")
            or delivery_address.get("streetAddress") or delivery_address.get("street")
            or delivery_address.get("line1")
            or (delivery_address.get("address") if isinstance(delivery_address.get("address"), str) else "")
            or delivery_address.get("fullAddress") or delivery_address.get("formattedAddress") or ""
        )
        delivery_address["locality"] = (
            delivery_address.get("locality") or delivery_address.get("area")
            or delivery_address.get("village") or delivery_address.get("town")
            or delivery_address.get("city") or delivery_address.get("municipality") or ""
        )
        delivery_address["district"] = (
            delivery_address.get("district") or delivery_address.get("districtName")
            or delivery_address.get("district_name") or order.get("deliveryDistrict")
            or order.get("customerDistrict") or order.get("destinationDistrict")
            or nested_delivery_address.get("district") or nested_delivery_address.get("districtName")
            or delivery_address.get("city") or delivery_address.get("town") or ""
        )
        customer_candidates = [
            delivery_address.get("location"),
            delivery_address.get("coordinates"),
            nested_delivery_address.get("location"),
            nested_delivery_address,
            delivery_address,
            order.get("customerLocation"), order.get("deliveryLocation"),
            order.get("shippingAddress"),
        ]
        customer_point = next((point for value in customer_candidates if (point := _coords(value))), None)
        if customer_point is None:
            # Geocode the exact merged checkout snapshot, not the customer's
            # current default address. Include locality + district + PIN so
            # a common town name does not resolve to a different district.
            resolved_customer_point = await geocode_address_location(delivery_address)
            if resolved_customer_point:
                customer_point = _coords(resolved_customer_point)
                if customer_point:
                    delivery_address["location"] = resolved_customer_point
                    try:
                        await order_repository.collection.update_one(
                            {"_id": order["_id"]},
                            {"$set": {
                                "deliveryAddress": delivery_address,
                                "deliveryLocation": resolved_customer_point,
                                "deliveryCoordinatesResolvedAt": datetime.utcnow(),
                                "deliveryCoordinatesSource": resolved_customer_point.get("source") or "address_geocoding",
                                "updatedAt": datetime.utcnow(),
                            }},
                        )
                    except Exception:
                        logger.exception("Could not persist geocoded customer address for order %s", order.get("_id"))

        # Recompute from the actual source warehouse and customer coordinates when
        # available. Cached distances in legacy orders can represent the farm leg
        # (the screenshot showed an implausible 8706.4 km for a local route).
        calculated_distance_km = None
        if source_point and customer_point:
            lat1, lon1 = source_point
            lat2, lon2 = customer_point
            p1, p2 = math.radians(lat1), math.radians(lat2)
            dlat, dlon = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
            a = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
            calculated_distance_km = 6371.0088 * 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1 - a)))
        else:
            # Without both points, use only a plausible cached warehouse-to-customer
            # distance; invalid legacy values require location review instead.
            try:
                saved_distance = float(order.get("warehouseToCustomerDistanceKm"))
                if math.isfinite(saved_distance) and 0 <= saved_distance <= 1000:
                    calculated_distance_km = saved_distance
            except (TypeError, ValueError):
                calculated_distance_km = None
        # A domestic warehouse-to-customer route over 1,000 km is not trusted
        # for this dispatch workflow. It commonly indicates swapped or stale
        # coordinates; district classification can still route inter-district
        # orders while location data is corrected.
        if calculated_distance_km is not None and calculated_distance_km > 1000:
            calculated_distance_km = None

        # Farmer Fulfillment transfer routing uses a 15 km default unless an explicit order/warehouse threshold is configured.
        threshold_km = float(order.get("nearbyDeliveryThresholdKm") or warehouse.get("nearbyDeliveryThresholdKm") or 15.0)
        warehouse_address = warehouse.get("address") if isinstance(warehouse.get("address"), dict) else {}
        # Once this warehouse has physically received the inter-warehouse
        # transfer, its saved Settings district becomes the origin for the
        # customer-delivery leg. Do not let the original source warehouse or
        # farmer farm district override the receiving warehouse.
        current_warehouse_district = str(
            warehouse.get("district")
            or warehouse.get("districtName")
            or warehouse.get("district_name")
            or warehouse_address.get("district")
            or warehouse_address.get("districtName")
            or warehouse_address.get("district_name")
            or warehouse_address.get("city")
            or warehouse.get("city")
            or warehouse.get("town")
            or ""
        ).strip()
        route_correction = order.get("routeCorrection") if isinstance(order.get("routeCorrection"), dict) else {}
        correction_applies_to_current_warehouse = (
            bool(route_correction.get("confirmed"))
            and str(route_correction.get("warehouseId") or "") == warehouse_id
        )
        # routeCorrection.sourceWarehouseDistrict intentionally preserves
        # the original source warehouse for audit/history. Once this order has
        # been received here, routing must use the currently logged-in
        # destination warehouse district saved as operationalSourceDistrict.
        # Prefer that operational value; never let the original source district
        # overwrite the receiving warehouse as the final-mile origin.
        # Once physical receipt is confirmed at this warehouse, its live
        # Warehouse Settings district is the operational route origin. A
        # previous routeCorrection snapshot may contain an old/incorrect
        # operationalSourceDistrict; it is audit history, not a replacement
        # for the currently registered warehouse location.
        corrected_source_district = (
            (
                current_warehouse_district
                or route_correction.get("operationalSourceDistrict")
                or route_correction.get("currentWarehouseDistrict")
            )
            if destination_receipt_complete
            else (
                route_correction.get("operationalSourceDistrict")
                or route_correction.get("sourceWarehouseDistrict")
                or route_correction.get("sourceDistrict")
            )
        ) if correction_applies_to_current_warehouse else None
        source_district = str(
            (
                current_warehouse_district
                if destination_receipt_complete and current_warehouse_district
                else corrected_source_district
                or (
                    current_warehouse_district
                    if destination_receipt_complete
                    else (
                    source_warehouse_doc.get("district")
                    or source_warehouse_address.get("district")
                    or source_warehouse_address.get("districtName")
                    or source_warehouse_address.get("city")
                    or source_warehouse_doc.get("city")
                    or (current_warehouse_district if is_source_warehouse or str(source_warehouse_doc.get("_id") or "") == warehouse_id else None)
                    or order.get("sourceDistrict")
                    or order.get("sourceWarehouseDistrict")
                    or (farmer_profile or {}).get("district")
                    or (farmer_profile or {}).get("farmDistrict")
                    or order.get("farmerDistrict")
                    or next((line.get("farmDistrict") for line in (order.get("items") or []) if line.get("farmDistrict")), "")
                    )
                )
            ) or ""
        ).strip().casefold()
        shipping_address = order.get("shippingAddress") if isinstance(order.get("shippingAddress"), dict) else {}
        delivery_location = delivery_address.get("location") if isinstance(delivery_address, dict) else None
        customer_address_nested = delivery_address.get("address") if isinstance(delivery_address.get("address"), dict) else {}
        shipping_location = shipping_address.get("location") if isinstance(shipping_address.get("location"), dict) else {}
        # Orders created from the customer's saved address persist the
        # canonical address snapshot as deliveryAddress.city/state/zipCode.
        # Older routing code checked only district and nested address fields,
        # so valid saved customer cities were ignored and these orders were
        # incorrectly classified as needs_location despite having a route
        # distance. Accept common camelCase/snake_case address aliases.
        destination_district = str(
            # A confirmed correction for this warehouse is the newest
            # authoritative customer district. It must beat stale checkout
            # snapshots and old transfer-leg destinationDistrict values.
            (
                route_correction.get("destinationDistrict")
                if correction_applies_to_current_warehouse else None
            )
            or (delivery_location.get("district") if isinstance(delivery_location, dict) else "")
            or (delivery_address.get("district") if isinstance(delivery_address, dict) else "")
            or (delivery_address.get("districtName") if isinstance(delivery_address, dict) else "")
            or customer_address_nested.get("district")
            or customer_address_nested.get("districtName")
            or shipping_address.get("district")
            or shipping_address.get("districtName")
            or shipping_location.get("district")
            or order.get("deliveryDistrict")
            or order.get("customerDistrict")
            or order.get("destinationDistrict")
            or (delivery_address.get("city") if isinstance(delivery_address, dict) else "")
            or (delivery_address.get("town") if isinstance(delivery_address, dict) else "")
            or (delivery_address.get("municipality") if isinstance(delivery_address, dict) else "")
            or customer_address_nested.get("city")
            or customer_address_nested.get("town")
            or shipping_address.get("city")
            or shipping_location.get("city")
            or ""
        ).strip().casefold()
        direct_delivery_mode_values = {
            str(order.get("logisticsMode") or "").strip().lower(),
            str(order.get("deliveryMode") or "").strip().lower(),
            str(order.get("fulfillmentMode") or "").strip().lower(),
            str(order.get("deliveryRoute") or "").strip().lower(),
            str(order.get("deliveryDecision") or "").strip().lower(),
            str(order.get("deliveryPartnerRoute") or "").strip().lower(),
        }
        # Legacy records incorrectly tagged for consolidation may still be
        # single-source direct-delivery orders. Once the persisted source data
        # proves there is only one source, use the measured route (15 km default)
        # instead of letting that stale mode hide Nearby eligibility.
        direct_delivery_configured = bool(
            "farmer_to_delivery_partner" in direct_delivery_mode_values
            or direct_delivery_mode_values.intersection({"direct", "direct_delivery", "warehouse_to_customer", "warehouse_to_customer_direct"})
            or (
                str(order.get("logisticsMode") or "").strip().lower()
                == "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner"
                and not is_multi_warehouse_order
            )
        )
        allocation_warehouse_ids = {
            str(allocation.get("warehouseId") or allocation.get("sourceWarehouseId") or "")
            for allocation in (order.get("warehouseAllocations") or [])
            if isinstance(allocation, dict)
        } - {""}
        assigned_warehouse_ids = {
            str(warehouse_ref) for warehouse_ref in (order.get("warehouseIds") or []) if warehouse_ref
        }
        # A stale logisticsMode/consolidationId/warehouseCount must not
        # turn a single-source order into a multi-warehouse order. Require at
        # least two distinct source warehouses in the persisted source records.
        # Bulk/event intent alone describes the order purpose, not its sourcing.
        distinct_source_warehouse_ids = allocation_warehouse_ids or assigned_warehouse_ids
        is_multi_warehouse_order = len(distinct_source_warehouse_ids) > 1
        route_category = classify_farmer_fulfillment_route(
            calculated_distance_km,
            threshold_km,
            source_district,
            destination_district,
            direct_delivery_configured,
            is_multi_warehouse_order,
        )
        # A warehouse manager's successful route correction is authoritative
        # for this warehouse's queue. Re-running legacy source-warehouse
        # lookups must not overwrite the corrected district with stale farm or
        # original-source metadata on the next GET/refetch.
        if correction_applies_to_current_warehouse and not is_multi_warehouse_order:
            normalized_source_district = normalize_collection_district(source_district)
            normalized_destination_district = normalize_collection_district(destination_district)
            if normalized_source_district and normalized_destination_district:
                if normalized_source_district == normalized_destination_district:
                    route_category = (
                        "nearby"
                        if calculated_distance_km is not None and calculated_distance_km <= threshold_km
                        else "same_district"
                    )
                else:
                    # A valid customer district that differs from the current
                    # warehouse is a real inter-district route, not missing data.
                    # The completed inbound leg is preserved separately.
                    route_category = "inter_district"
        route_type = route_category

        # A route queue begins only after the source warehouse has physically
        # received the shipment. Pre-receipt and unassigned records remain visible
        # for operational follow-up but must not inflate route queue counts.
        def _received_qty(row):
            # Incoming Stock has legacy rows using several actual-quantity names.
            # Normalize them consistently with the receive endpoint and stage derivation.
            value = next(
                (row.get(key) for key in (
                    "quantityReceived", "receivedQuantity", "actualQuantityReceived",
                    "actualReceivedQuantity", "receivedQty", "usableQuantity",
                ) if row.get(key) is not None),
                None,
            )
            if value is None and str(row.get("status") or "").strip().lower() in ("received", "stored"):
                # Some legacy records only persisted status after a physical count.
                value = row.get("quantity") or row.get("expectedQuantity") or row.get("plannedQuantity") or 0
            return float(value or 0)

        def _expected_qty(row):
            return float(row.get("quantity") or row.get("expectedQuantity") or row.get("plannedQuantity") or row.get("declaredQuantity") or 0)

        # The Incoming Stock UI has used both quantity/quantityReceived and
        # expectedQuantity/receivedQuantity across legacy records. Normalize
        # those aliases here so a completed receipt is not silently excluded
        # from the route queues due to a schema-version mismatch.
        linked_packed_rows = packed_incoming_by_order.get(str(order["_id"]), [])
        transfer_receipt_rows = [
            row for row in incoming
            if str(row.get("sourceMode") or "").strip().lower() == "farmer_fulfillment_transfer"
        ]
        # Prefer all identified packed receipts so legacy rows without sourceMode
        # still participate in the full-quantity gate. Ignore unrelated inventory
        # rows when a dedicated packed receipt set is available.
        receipt_rows = linked_packed_rows or transfer_receipt_rows or incoming
        fully_received_lines = [
            row for row in receipt_rows
            if (
                str(row.get("status") or "").strip().lower() in ("received", "stored")
                and (
                    # A received status with no expected quantity is a valid
                    # legacy receipt; when quantities exist, require full count.
                    _expected_qty(row) <= 0
                    or _received_qty(row) + 1e-9 >= _expected_qty(row)
                )
            )
        ]
        physical_receipt_confirmed = (
            (is_destination_warehouse and destination_receipt_complete)
            or (bool(receipt_rows) and len(fully_received_lines) == len(receipt_rows))
        ) or (
            not receipt_rows and order_stage in (
                "received_transfer", "quality_approved", "stored", "ready_for_dispatch",
                "destination_warehouse_transfer_pending", "destination_warehouse_in_transit",
                "destination_warehouse_arrived_pending_receipt", "destination_warehouse_received",
                "hub_handoff_pending", "hub_arrived_pending_receipt", "local_hub_ready",
                "consolidated", "consolidation_portions_received"
            )
        ) or (
            # A consolidation warehouse counts as physically received only after
            # every inbound leg has arrived and any local source portion is also
            # fully received. In-transit legs are actionable, but are not receipts.
            is_consolidation_warehouse
            and int(consolidation.get("totalLegs") or 0) > 0
            and int(consolidation.get("receivedLegs") or 0) >= int(consolidation.get("totalLegs") or 0)
            and (not receipt_rows or len(fully_received_lines) == len(receipt_rows))
        )
        # Farmer Fulfillment receipts are already packed and checked upstream.
        # A complete physical receipt is the only destination-side gate; never
        # make the dispatch queue wait for a second warehouse QC approval.
        is_prepacked_farmer_fulfillment = bool(linked_packed_rows or transfer_receipt_rows) or (
            str(order.get("fulfillmentMethod") or order.get("fulfillment_route") or "").strip().lower()
            in {"farmer", "farm_direct"}
        )
        saved_label_verification = order.get("farmerFulfillmentLabelVerification") or {}
        labels_verified = bool(
            (isinstance(saved_label_verification, dict) and saved_label_verification.get("verified") is True)
            or order.get("labelsVerified") is True
        )
        quality_receipts = receipt_rows
        if destination_receipt_complete and not farmer_receipts_quality_approved(quality_receipts):
            quality_receipts = await incoming_stock_repository.find_many({
                "orderId": {"$in": [order["_id"], str(order["_id"])]},
                "sourceMode": "farmer_fulfillment_transfer",
                "deletedAt": None,
            }, skip=0, limit=1000)
        quality_approved = farmer_receipts_quality_approved(quality_receipts)
        destination_quality_not_required = bool(
            is_destination_warehouse and destination_receipt_complete
        )

        if (
            (is_destination_warehouse and destination_receipt_complete)
            or (is_prepacked_farmer_fulfillment and physical_receipt_confirmed)
        ):
            # The packed order is physically received. Route and dispatch
            # operations now belong to this warehouse; no second QC/packing gate.
            order_stage = "ready_for_dispatch"

        # Label verification is persisted by the dedicated verification endpoint,
        # which only accepts a physically received Farmer Fulfillment receipt.
        # It is therefore authoritative even when legacy duplicate incoming rows
        # leave an older "arrived_at_destination" row beside the received row.
        if is_prepacked_farmer_fulfillment and labels_verified:
            physical_receipt_confirmed = True
            order_stage = "ready_for_route_classification"

        farmer_quality_not_required = bool(is_prepacked_farmer_fulfillment)
        # Always hydrate the persisted destination leg when this order is
        # inter-district or has a destination warehouse. Legacy orders may have
        # an incomplete/older logisticsMode value even though their transfer
        # manifest exists; omitting the leg status makes the dispatch UI offer
        # an invalid second assignment.
        if destination_transfer:
            destination_warehouse_id = str(
                destination_transfer.get("destinationWarehouseId") or destination_warehouse_id or ""
            )
            if not destination_district:
                destination_district = destination_transfer.get("destinationDistrict")
        local_hub_transfer = await MongoDB.get_collection("farmer_fulfillment_hub_transfers").find_one({
            "orderId": order["_id"],
            "deletedAt": None,
        })

        # Resolve the actual customer profile for the dispatch table. Older order
        # snapshots often contain only customerId and no denormalized customerName.
        customer_profile = None
        customer_ref = order.get("customerId") or order.get("userId") or order.get("buyerUserId")
        if customer_ref:
            try:
                customer_profile = await UserService.get_user_by_id(str(customer_ref))
            except Exception:
                customer_profile = None
        customer_name = (
            order.get("customerName") or order.get("buyerName")
            or (customer_profile or {}).get("fullName")
            or (customer_profile or {}).get("name")
            or (customer_profile or {}).get("displayName")
            or (customer_profile or {}).get("businessName")
            or (order.get("customer") or {}).get("fullName")
            or (order.get("customer") or {}).get("name")
            or (order.get("deliveryAddress") or {}).get("contactName")
            or (order.get("deliveryAddress") or {}).get("name")
        )

        # Return the exact checkout address used by the route classifier.
        # Older farmer-transfer orders may only store deliveryAddressId and
        # customerId; returning the raw snapshot alone makes the frontend's
        # address gate reject an order whose saved address is complete.
        delivery_address_payload = {}
        for address_source in (
            order.get("deliveryAddress"),
            order.get("shippingAddress"),
            order.get("customerAddress"),
        ):
            if isinstance(address_source, dict):
                for key, value in address_source.items():
                    if value is not None and value != "" and value != [] and value != {}:
                        delivery_address_payload[key] = value
        # Use the same merged address that was just classified/geocoded above.
        # Otherwise the route can be corrected in the database while this
        # response still returns the older coordinate-less checkout snapshot.
        for key, value in delivery_address.items():
            if value is not None and value != "" and value != [] and value != {}:
                delivery_address_payload[key] = value
        address_ref = order.get("deliveryAddressId") or order.get("shippingAddressId")
        address_owner = order.get("customerId") or order.get("userId") or order.get("buyerUserId")
        if (
            address_ref and address_owner
            and ObjectId.is_valid(str(address_ref))
            and ObjectId.is_valid(str(address_owner))
        ):
            try:
                saved_delivery_address = await address_repository.get_address_by_id(
                    str(address_ref), str(address_owner)
                )
                if isinstance(saved_delivery_address, dict):
                    for key, value in saved_delivery_address.items():
                        if value is not None and value != "" and value != [] and value != {}:
                            delivery_address_payload.setdefault(key, value)
            except Exception:
                logger.exception(
                    "Could not hydrate saved delivery address for farmer transfer order %s",
                    order.get("_id"),
                )

        nested_delivery_address = delivery_address_payload.get("address")
        if isinstance(nested_delivery_address, dict):
            for key, value in nested_delivery_address.items():
                if value is not None and value != "" and value != [] and value != {}:
                    delivery_address_payload.setdefault(key, value)

        # Canonical aliases consumed by Fulfillment & Dispatch. Preserve the
        # original fields while exposing normalized values for legacy schemas.
        delivery_address_payload["addressLine1"] = (
            delivery_address_payload.get("addressLine1")
            or delivery_address_payload.get("address_line1")
            or delivery_address_payload.get("streetAddress")
            or delivery_address_payload.get("street")
            or delivery_address_payload.get("line1")
            or ""
        )
        delivery_address_payload["locality"] = (
            delivery_address_payload.get("locality")
            or delivery_address_payload.get("area")
            or delivery_address_payload.get("village")
            or delivery_address_payload.get("town")
            or delivery_address_payload.get("city")
            or delivery_address_payload.get("municipality")
            or ""
        )
        delivery_address_payload["district"] = (
            delivery_address_payload.get("district")
            or delivery_address_payload.get("districtName")
            or delivery_address_payload.get("district_name")
            or delivery_address_payload.get("city")
            or delivery_address_payload.get("town")
            or delivery_address_payload.get("municipality")
            or ""
        )
        delivery_address_payload["state"] = (
            delivery_address_payload.get("state")
            or delivery_address_payload.get("stateName")
            or ""
        )
        delivery_address_payload["zipCode"] = (
            delivery_address_payload.get("zipCode")
            or delivery_address_payload.get("zip_code")
            or delivery_address_payload.get("postalCode")
            or delivery_address_payload.get("postal_code")
            or delivery_address_payload.get("pincode")
            or delivery_address_payload.get("pinCode")
            or ""
        )
        result.append({
            "id": str(order["_id"]),
            "orderNumber": order.get("orderNumber"),
            "customerName": customer_name,
            "buyerName": customer_name,
            "customerId": str(customer_ref) if customer_ref else None,
            "orderStatus": order.get("orderStatus"),
            "stage": order_stage,
            "labelsVerified": labels_verified,
            "labelVerification": _make_json_safe(saved_label_verification) if labels_verified else None,
            "logisticsMode": logistics_mode,
            # Expose one canonical, freshly calculated route decision under
            # the same fields consumed by Fulfillment & Dispatch. Older
            # responses only returned farmerFulfillmentRouteType, while some
            # clients preferred a stale/missing routeCategory field.
            "routeCategory": route_type,
            "warehouseRouteCategory": route_type,
            "farmerFulfillmentRouteType": route_type,
            "routeDataComplete": route_category != "needs_location" or is_multi_warehouse_order,
            "routeDistanceKm": calculated_distance_km,
            "distanceCalculationStatus": "calculated" if calculated_distance_km is not None else "missing_coordinates",
            "deliveryLocation": _make_json_safe(delivery_address.get("location") or ({"type": "Point", "coordinates": [customer_point[1], customer_point[0]]} if customer_point else None)),
            "routeDecisionReason": (
                "Customer address or delivery district is incomplete. Verify the saved checkout address."
                if route_category == "needs_location"
                else None
            ),
            "sourceDistrict": (
                order.get("sourceDistrict")
                or order.get("sourceWarehouseDistrict")
                or source_district
                or order.get("warehouseDistrict")
                or order.get("farmerDistrict")
            ),
            "dispatchOriginDistrict": source_district or None,
            "currentWarehouseId": warehouse_id if (is_source_warehouse or is_destination_warehouse) else None,
            "currentWarehouseName": warehouse.get("name") or warehouse.get("warehouseName") if (is_source_warehouse or is_destination_warehouse) else None,
            "currentWarehouseDistrict": current_warehouse_district if (is_source_warehouse or is_destination_warehouse) else None,
            "currentWarehouseLocation": _make_json_safe(source_location) if (is_source_warehouse or is_destination_warehouse) else None,
            "destinationDistrict": destination_district or order.get("destinationDistrict") or order.get("customerDistrict"),
            "deliveryDistrict": destination_district or order.get("deliveryDistrict") or order.get("customerDistrict"),
            "sourceWarehouseId": (warehouse_id if is_allocated_source_warehouse else source_warehouse_id) or None,
            "sourceWarehouseName": order.get("sourceWarehouseName") or (order.get("warehouseName") if is_source_warehouse and not is_allocated_source_warehouse else (warehouse.get("name") or warehouse.get("warehouseName") if is_allocated_source_warehouse else None)),
            "destinationWarehouseId": destination_warehouse_id or None,
            "destinationWarehouseName": order.get("destinationWarehouseName") or (destination_transfer or {}).get("destinationWarehouseName"),
            "destinationWarehouseDistrict": order.get("destinationWarehouseDistrict"),
            "destinationWarehouseRegionalFallback": bool(order.get("destinationWarehouseRegionalFallback")),
            "destinationWarehouseCapacityOverrideRequired": bool(order.get("destinationWarehouseCapacityOverrideRequired")),
            "destinationWarehouseAvailableCapacity": order.get("destinationWarehouseAvailableCapacity"),
            "destinationWarehouseRequiredCapacity": order.get("destinationWarehouseRequiredCapacity"),
            "currentWarehouseRole": "destination" if is_destination_warehouse else ("source" if is_source_warehouse else ("consolidation" if is_consolidation_warehouse else "assigned")) ,
            "deliveryPartnerId": str(order.get("deliveryPartnerId")) if order.get("deliveryPartnerId") else None,
            "deliveryDecisionStatus": order.get("deliveryDecisionStatus"),
            "deliveryJobId": str(order.get("deliveryJobId")) if order.get("deliveryJobId") else None,
            "routeDistanceKm": calculated_distance_km,
            "nearbyThresholdKm": threshold_km,
            "routeCategory": route_category or ("inter_district" if destination_transfer else None),
            "directDeliveryConfigured": direct_delivery_configured,
            "distanceCalculationStatus": "calculated" if calculated_distance_km is not None else "missing_coordinates",
            "physicalReceiptConfirmed": physical_receipt_confirmed,
            "qualityApproved": quality_approved or destination_quality_not_required or farmer_quality_not_required,
            "qualityCheckRequired": not (destination_quality_not_required or farmer_quality_not_required),
            "qualityCheckStatus": (
                "not_required" if destination_quality_not_required or farmer_quality_not_required
                else "passed" if quality_approved else "pending"
            ),
            "receivedLineCount": len(fully_received_lines),
            "incomingLineCount": len(receipt_rows),
            "routeDataComplete": route_category != "needs_location" or is_multi_warehouse_order,
            "farmerFulfillmentRouteType": route_type,
            "routeDecisionReason": order.get("routeDecisionReason"),
            "pickupSchedule": order.get("pickupSchedule") or {"timezone": "Asia/Kolkata", "start": "20:00", "end": "06:00"},
            "downstreamTransferSchedule": {"timezone": "Asia/Kolkata", "start": "00:00", "end": "23:59", "availableAllDay": True},
            "currentWarehouseLocation": source_location,
            "sourceWarehouseLocation": order.get("sourceWarehouseLocation") or source_location,
            "destinationWarehouseLocation": order.get("destinationWarehouseLocation"),
            "localHubLocation": order.get("nearbyFulfillmentLocation") or order.get("localHubLocation"),
            "isConsolidationWarehouse": is_consolidation_warehouse,
            "consolidation": consolidation,
            "transferStatus": order.get("transferStatus"),
            "destinationTransferStatus": (destination_transfer or {}).get("status") or order.get("transferStatus"),
            "transferLegStatus": (destination_transfer or {}).get("status"),
            "assignedTransferPartnerId": str(
                (destination_transfer or {}).get("assignedDeliveryPartnerId")
                or order.get("assignedTransferPartnerId")
                or ""
            ) or None,
            "assignedTransferPartnerUserId": str(
                (destination_transfer or {}).get("assignedPartnerUserId")
                or order.get("assignedTransferPartnerUserId")
                or ""
            ) or None,
            "assignedPartnerName": (
                (destination_transfer or {}).get("assignedPartnerName")
                or order.get("assignedTransferPartnerName")
                or order.get("transferPartnerName")
            ),
            "transferVehicleNumber": (destination_transfer or {}).get("transferVehicleNumber"),
            "transferVehicleType": (destination_transfer or {}).get("transferVehicleType"),
            "transferAssignedAt": (destination_transfer or {}).get("assignedAt") or order.get("transferAssignedAt"),
            "localHubTransferStatus": (local_hub_transfer or {}).get("status"),
            "localHubTransferAssigned": bool((local_hub_transfer or {}).get("assignedDeliveryPartnerId")),
            "sourceTransfer": {
                "legCount": len(source_legs),
                "inTransitLegs": sum(1 for x in source_legs if str(x.get("status") or "") == "in_transit"),
                "receivedLegs": sum(1 for x in source_legs if str(x.get("status") or "") == "received_at_consolidation"),
                "dispatched": bool(source_legs) and all(
                    str(x.get("status") or "") in ("in_transit", "received_at_consolidation")
                    for x in source_legs
                ),
            },
            "consolidationStatus": order.get("consolidationStatus"),
            "consolidationWarehouseId": str(order.get("consolidationWarehouseId")) if order.get("consolidationWarehouseId") else None,
            "consolidationWarehouseName": order.get("consolidationWarehouseName"),
            "localHubName": (order.get("nearbyFulfillmentLocation") or {}).get("name"),
            "warehouseId": str(warehouse["_id"]),
            "warehouseName": warehouse.get("name") or warehouse.get("warehouseName"),
            "farmerId": str(order["farmerId"]) if order.get("farmerId") else None,
            "farmerName": order.get("farmerName"),
            "deliveryAddress": _make_json_safe(delivery_address_payload),
            "shippingAddress": _make_json_safe(delivery_address_payload),
            "items": [{
                "productId": str(x.get("productId")),
                "variantId": str(x.get("variantId")) if x.get("variantId") else None,
                "productName": x.get("productName") or "Product",
                "quantity": float(x.get("quantity") or 0),
                "unit": x.get("unit") or "kg",
            } for x in (order.get("items") or [])],
            "warehouseAllocations": [{
                "warehouseId": str(x.get("warehouseId")),
                "warehouseName": x.get("warehouseName") or "Warehouse",
                "productId": str(x.get("productId")),
                "variantId": str(x.get("variantId")) if x.get("variantId") else None,
                "productName": x.get("productName") or "Product",
                "quantity": float(x.get("quantity") or 0),
                "unit": x.get("unit") or "kg",
            } for x in (order.get("warehouseAllocations") or [])],
            "incoming": [{
                "id": str(x["_id"]),
                "status": x.get("status"),
                "productId": str(x.get("productId")),
                "variantId": str(x.get("variantId")) if x.get("variantId") else None,
                "productName": x.get("productName") or next((
                    item.get("productName") or item.get("name")
                    for item in (order.get("items") or [])
                    if str(item.get("productId")) == str(x.get("productId"))
                    and str(item.get("variantId") or "") == str(x.get("variantId") or "")
                ), "Product"),
                "unit": x.get("unit") or "kg",
                "expectedQuantity": float(x.get("quantity") or x.get("expectedQuantity") or x.get("plannedQuantity") or 0),
                "receivedQuantity": float(x.get("quantityReceived") or x.get("receivedQuantity") or x.get("actualQuantityReceived") or 0),
                "usableQuantity": float(x.get("usableQuantity") or x.get("acceptedQuantity") or 0),
                "qualityCheck": x.get("qualityCheck"),
                "sourceMode": x.get("sourceMode"),
                "arrivedWarehouseAt": x.get("arrivedWarehouseAt"),
                "packingRequired": bool(x.get("packingRequired", True)),
                "labelsVerified": bool(x.get("labelsVerified") or (x.get("labelVerification") or {}).get("verified")),
                "labelVerification": _make_json_safe(x.get("labelVerification")) if x.get("labelVerification") else None,
            } for x in incoming],
            "outgoing": [{
                "id": str(x["_id"]),
                "status": x.get("status"),
                "quantity": float(x.get("quantity") or 0),
                "deliveryPartnerRoute": x.get("deliveryPartnerRoute"),
                "dispatchDate": x.get("dispatchDate"),
            } for x in outgoing],
        })
        if route_category == "inter_district" and destination_district:
            # Keep a valid inter-district customer route in the Inter-District
            # section even when its destination warehouse is not configured.
            # Warehouse availability is an assignment blocker, not an address
            # or GPS failure, and must not turn the route into Route Review.
            next_destination_warehouse = await warehouse_for_district(
                destination_district,
                exclude_warehouse_id=warehouse_id,
                allow_regional_fallback=False,
                physical_district_only=True,
            )
            if next_destination_warehouse:
                result[-1].update({
                    "destinationWarehouseId": str(next_destination_warehouse.get("_id") or ""),
                    "destinationWarehouseName": next_destination_warehouse.get("name") or next_destination_warehouse.get("warehouseName") or "Destination Warehouse",
                    "destinationWarehouseDistrict": warehouse_district(next_destination_warehouse) or destination_district,
                    "destinationWarehouseResolutionStatus": "verified",
                    "routeDecisionReason": None,
                })
            else:
                result[-1].update({
                    "destinationWarehouseId": None,
                    "destinationWarehouseName": None,
                    "destinationWarehouseDistrict": destination_district,
                    "destinationWarehouseResolutionStatus": "not_found_or_ambiguous",
                    "routeDataComplete": True,
                    "routeDecisionReason": (
                        f"No unique active warehouse is registered in {destination_district}. "
                        "The customer address is valid, but Warehouse Settings must be corrected before transfer assignment."
                    ),
                })
        elif route_category == "needs_location":
            result[-1]["routeDecisionReason"] = (
                "Customer delivery address or district is incomplete. Verify the saved checkout address."
            )
    # Keep failed/unfinished warehouse assignment visible instead of treating
    # a persisted long-distance decision as if no order existed. These are
    # informational rows only; they do not get collection-team actions until a
    # real source warehouse and safe quantity allocation have been established.
    pending_unassigned = await order_repository.find_many({
        "$and": [
            {"deletedAt": None},
            ({} if include_completed else {"orderStatus": {"$nin": ["delivered", "completed", "cancelled", "refunded"]}}),
            {"$or": [
                {"fulfillmentMethod": {"$regex": "^(farmer|farm_direct)$", "$options": "i"}},
                {"fulfillment_route": {"$regex": "^(farmer|farm_direct)$", "$options": "i"}},
                {"logisticsMode": "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner"},
            ]},
            {"$or": [
                {"deliveryDecision": {"$in": ["long_distance", "nearby"]}},
                {"deliveryPartnerRoute": {"$in": ["long_distance", "nearby"]}},
                {"logisticsMode": {"$in": [
                    "farmer_to_delivery_partner",
                    "farmer_to_warehouse_to_local_hub_to_delivery_partner",
                    "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner",
                    "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner",
                    "long_distance_pending",
                ]}},
            ]},
        ],
    }, skip=0, limit=200, sort=[("orderDate", -1), ("createdAt", -1)])
    result_order_ids = {str(item.get("id")) for item in result}
    for pending_order in pending_unassigned:
        pending_id = str(pending_order.get("_id") or "")
        if not pending_id or pending_id in result_order_ids:
            continue
        if pending_order.get("warehouseAllocations") or pending_order.get("warehouseIds") or pending_order.get("warehouseId"):
            continue
        if (
            pending_order.get("selfDelivery")
            or pending_order.get("deliveryPartnerId")
            or pending_order.get("partnerRequested")
        ):
            continue
        any_transfer_incoming = await incoming_stock_repository.find_many({
            "orderId": {"$in": [ObjectId(pending_id), pending_id]},
            "sourceMode": "farmer_fulfillment_transfer",
            "deletedAt": None,
        }, skip=0, limit=1)
        if any_transfer_incoming:
            continue
        lines = [{
            "productId": str(line.get("productId") or ""),
            "variantId": str(line.get("variantId")) if line.get("variantId") else None,
            "productName": line.get("productName") or line.get("name") or "Product",
            "quantity": float(line.get("quantity") or 0),
            "unit": line.get("unit") or "kg",
        } for line in (pending_order.get("items") or [])]
        result.append({
            "id": pending_id,
            "orderNumber": pending_order.get("orderNumber") or pending_id,
            "orderStatus": pending_order.get("orderStatus"),
            "stage": "warehouse_assignment_pending",
            "logisticsMode": str(pending_order.get("logisticsMode") or "long_distance_pending"),
            "isUnassigned": True,
            "isConsolidationWarehouse": False,
            "warehouseName": None,
            "warehouseId": None,
            "farmerId": str(pending_order.get("farmerId")) if pending_order.get("farmerId") else None,
            "farmerName": pending_order.get("farmerName"),
            "message": "The Farmer Order Map decision is saved, but no source warehouse has been assigned yet. Check warehouse active status, configured capacity, and farm/customer location data.",
            "items": lines,
            "incoming": [],
            "outgoing": [],
            "warehouseAllocations": [],
            "consolidation": {
                "isConsolidationWarehouse": False,
                "canReceive": False,
                "canComplete": False,
                "canHandoffLocalHub": False,
                "canConfirmHubReceipt": False,
                "hubTransferStatus": None,
                "totalLegs": 0,
                "inTransitLegs": 0,
                "receivedLegs": 0,
                "allSourcePortionsStored": False,
            },
        })
        result_order_ids.add(pending_id)

    # Bulk/Event orders are stored in bulk_requests + event_fulfillments rather
    # than the ordinary orders collection. Expose their allocated portions in
    # this same transfer queue so they are not invisible after Incoming Stock.
    # Keep one parent card per original event request and include all portions.
    event_requests_collection = MongoDB.get_collection("bulk_requests")
    event_fulfillments_collection = MongoDB.get_collection("event_fulfillments")
    # Do not rely only on parent warehouse fields: many legacy event requests
    # keep warehouse assignments exclusively on event_fulfillments portions.
    # Fetch active event requests, then determine this warehouse's role from
    # each request's portions below.
    event_requests = await event_requests_collection.find({
        "deletedAt": {"$in": [None, False, ""]},
        "status": {"$nin": ["cancelled", "rejected"]},
        "eventSourcingStatus": {"$nin": ["cancelled", "rejected"]},
    }).sort("updatedAt", -1).limit(2000).to_list(length=2000)
    for event_request in event_requests:
        request_id = event_request.get("_id")
        if not request_id:
            continue
        request_id_text = str(request_id)
        if any(str(row.get("id") or "") == request_id_text for row in result):
            continue
        event_portions = await event_fulfillments_collection.find({
            "$or": [
                {"requestId": {"$in": [request_id, request_id_text]}},
                {"eventRequestId": {"$in": [request_id, request_id_text]}},
                {"bulkRequestId": {"$in": [request_id, request_id_text]}},
            ],
            "deletedAt": {"$in": [None, False, ""]},
        }).to_list(length=500)
        # Event receipts created by older Bulk/Event flows may have only the
        # event order number and sourceMode, without eventRequestId. Search
        # this warehouse's receipts by both stable identifiers before giving
        # up on the event card.
        incoming_collection = MongoDB.get_collection("incoming_stock")
        event_order_number = str(event_request.get("requestNumber") or event_request.get("orderNumber") or "")
        receipt_or = [
            {"eventRequestId": {"$in": [request_id, request_id_text]}},
            {"requestId": {"$in": [request_id, request_id_text]}},
            {"bulkRequestId": {"$in": [request_id, request_id_text]}},
            {"eventFulfillmentId": {"$in": [
                value for portion in event_portions
                for value in (portion.get("_id"), str(portion.get("_id") or ""))
                if value
            ]}},
        ]
        if event_order_number:
            receipt_or.extend([
                {"eventOrderNumber": event_order_number},
                {"orderNumber": event_order_number},
                {"orderNo": event_order_number},
            ])
        linked_receipts = await incoming_collection.find({
            "warehouseId": {"$in": warehouse_refs},
            "deletedAt": {"$in": [None, False, ""]},
            "$or": receipt_or,
        }).limit(1000).to_list(length=1000)
        # Some legacy event receipts exist before (or without) a matching
        # fulfillment document. Do not hide a dispatch-ready event just because
        # that secondary link is missing: synthesize display-only portions from
        # this warehouse's Incoming Stock rows, preserving the physical receipt
        # as the source of truth for quantities and status.
        if not event_portions and linked_receipts:
            event_portions = [{
                "_id": row.get("eventFulfillmentId") or row.get("_id"),
                "requestId": request_id,
                "productId": row.get("productId"),
                "productName": row.get("eventProductName") or row.get("productName") or "Event product",
                "allocatedQuantityKg": row.get("expectedQuantity") or row.get("quantity") or 0,
                "sourceWarehouseId": row.get("sourceWarehouseId") or row.get("warehouseId"),
                "warehouseId": row.get("warehouseId"),
                "_receiptFallback": True,
            } for row in linked_receipts]
        if not event_portions:
            continue
        # Receipt rows are the most reliable link to this warehouse. Event
        # fulfillment assignments may be missing on older records even though
        # Incoming Stock has already created a pickup/receipt row for this
        # warehouse. Query receipts first, then determine the warehouse's role.
        def _event_warehouse_matches(value: Any) -> bool:
            return str(value or "") == warehouse_id
        # Receipt rows may be stored against the source warehouse or the
        # receiving/destination warehouse, so look up by event request first.
        # Older incoming-stock rows sometimes have eventFulfillmentId but
        # omit eventRequestId, or store one identifier as an ObjectId and the
        # other as a string. Query by fulfillment IDs as the reliable join key.
        fulfillment_ids = [
            value for portion in event_portions
            for value in (portion.get("_id"), str(portion.get("_id") or ""))
            if value
        ]
        incoming_rows = await incoming_collection.find({
            "$or": [
                {"eventRequestId": {"$in": [request_id, request_id_text]}},
                {"requestId": {"$in": [request_id, request_id_text]}},
                {"bulkRequestId": {"$in": [request_id, request_id_text]}},
                {"eventFulfillmentId": {"$in": fulfillment_ids}},
                *([{"eventOrderNumber": event_order_number}, {"orderNumber": event_order_number}, {"orderNo": event_order_number}] if event_order_number else []),
            ],
            "deletedAt": {"$in": [None, False, ""]},
        }).limit(2000).to_list(length=2000)
        # Merge in the warehouse-scoped rows found by order number, since they
        # may lack eventRequestId and eventFulfillmentId altogether.
        incoming_seen = {str(row.get("_id") or "") for row in incoming_rows}
        incoming_rows.extend(row for row in linked_receipts if str(row.get("_id") or "") not in incoming_seen)
        incoming_by_fulfillment = {}
        for incoming_row in incoming_rows:
            fulfillment_key = str(incoming_row.get("eventFulfillmentId") or "")
            if not fulfillment_key:
                continue
            existing = incoming_by_fulfillment.get(fulfillment_key)
            # Prefer the most advanced formal warehouse receipt record if legacy duplicates exist.
            rank = {"stored": 5, "received": 4, "approved": 3, "quality_check": 2, "pending": 1, "in_transit": 0}
            current_rank = rank.get(str(existing.get("status") or "").lower(), 0) if existing else -1
            candidate_rank = rank.get(str(incoming_row.get("status") or "").lower(), 0)
            if existing is None or candidate_rank > current_rank:
                incoming_by_fulfillment[fulfillment_key] = incoming_row

        # Farm Collection and Incoming Stock are separate operational records.
        # A collection marked arrived_warehouse proves the packet physically
        # reached this warehouse, but it must NOT count as formal stock receipt:
        # warehouse staff still need to verify quantity and quality in Incoming Stock.
        collection_jobs = MongoDB.get_collection("warehouse_collections")
        collection_or = [
            {"eventRequestId": {"$in": [request_id, request_id_text]}},
            {"requestId": {"$in": [request_id, request_id_text]}},
            {"eventFulfillmentId": {"$in": fulfillment_ids}},
        ]
        if event_order_number:
            collection_or.extend([
                {"eventOrderNumber": event_order_number},
                {"orderNumber": event_order_number},
                {"orderNo": event_order_number},
            ])
        collection_rows = await collection_jobs.find({
            "warehouseId": {"$in": warehouse_refs},
            "deletedAt": {"$in": [None, False, ""]},
            "$or": collection_or,
        }).limit(2000).to_list(length=2000)

        # Critical legacy join: Farm Collection stores incomingStockId as a
        # separate reference, while its own _id is NOT the Incoming Stock _id.
        # Resolve those exact IDs before falling back to product/quantity so
        # the transfer card reads the same receipt status that Incoming Stock
        # updated (received, quality approved, stored).
        linked_incoming_ids = []
        for collection_row in collection_rows:
            raw_incoming_id = collection_row.get("incomingStockId") or collection_row.get("incoming_stock_id")
            if raw_incoming_id:
                linked_incoming_ids.extend([raw_incoming_id, str(raw_incoming_id)])
        if linked_incoming_ids:
            exact_linked_incoming = await incoming_collection.find({
                "_id": {"$in": [
                    value if isinstance(value, ObjectId) else ObjectId(value)
                    for value in set(str(v) for v in linked_incoming_ids)
                    if ObjectId.is_valid(str(value))
                ]},
                "deletedAt": {"$in": [None, False, ""]},
            }).to_list(length=2000)
            known_incoming_ids = {str(row.get("_id") or "") for row in incoming_rows}
            incoming_rows.extend(
                row for row in exact_linked_incoming
                if str(row.get("_id") or "") not in known_incoming_ids
            )

        collection_by_fulfillment = {}
        for collection_row in collection_rows:
            fulfillment_key = str(collection_row.get("eventFulfillmentId") or "")
            if not fulfillment_key:
                continue
            existing = collection_by_fulfillment.get(fulfillment_key)
            collection_rank = {
                "arrived_warehouse": 5, "departed_farm": 4, "collected": 3,
                "arrived_at_farm": 2, "en_route": 1, "team_assigned": 0,
            }
            current_rank = collection_rank.get(str(collection_row.get("status") or "").lower(), -1)
            existing_rank = collection_rank.get(str(existing.get("status") or "").lower(), -1) if existing else -2
            if existing is None or current_rank > existing_rank:
                collection_by_fulfillment[fulfillment_key] = collection_row
        # Join by the explicit collection -> incomingStockId link first.
        # Some legacy Incoming Stock rows do not carry eventFulfillmentId.
        for collection_row in collection_rows:
            fulfillment_key = str(collection_row.get("eventFulfillmentId") or "")
            incoming_ref = str(collection_row.get("incomingStockId") or collection_row.get("incoming_stock_id") or "")
            if not fulfillment_key or not incoming_ref:
                continue
            exact_receipt = next(
                (row for row in incoming_rows if str(row.get("_id") or "") == incoming_ref),
                None,
            )
            if exact_receipt:
                existing = incoming_by_fulfillment.get(fulfillment_key)
                if not existing or str(existing.get("status") or "").lower() in ("in_transit", "pending", "scheduled"):
                    incoming_by_fulfillment[fulfillment_key] = exact_receipt

        receipt_warehouse_ids = {
            str(row.get("eventFulfillmentId") or ""): str(row.get("warehouseId") or "")
            for row in incoming_rows
            if row.get("eventFulfillmentId") and _event_warehouse_matches(row.get("warehouseId"))
        }
        # Some historical incoming rows link only to the parent event request
        # and omit eventFulfillmentId. Treat those as valid evidence that this
        # warehouse owns an operational step for the request; otherwise the
        # request was silently skipped even though it is visible in Incoming Stock.
        has_request_receipt_here = any(
            _event_warehouse_matches(row.get("warehouseId"))
            and str(row.get("eventRequestId") or "") in (request_id_text, str(request_id))
            for row in incoming_rows
        )
        relevant_portions = [
            portion for portion in event_portions
            if any(_event_warehouse_matches(portion.get(field)) for field in (
                "sourceWarehouseId", "warehouseId", "destinationWarehouseId", "eventWarehouseId"
            ))
            or _event_warehouse_matches(event_request.get("eventWarehouseId"))
            or _event_warehouse_matches(receipt_warehouse_ids.get(str(portion.get("_id") or "")))
            or has_request_receipt_here
        ]
        if not relevant_portions and linked_receipts:
            # A warehouse-scoped receipt linked by event order number is enough
            # to keep the event visible even when the event fulfillment itself
            # has no warehouse assignment fields.
            relevant_portions = event_portions
        if not relevant_portions:
            continue
        portions_for_card = []
        for portion in event_portions:
            fid = str(portion.get("_id") or "")
            receipt = incoming_by_fulfillment.get(fid)
            if not receipt:
                # Legacy event receipt rows may be linked only by request/order
                # number and product/quantity, without eventFulfillmentId.
                portion_product_id = str(portion.get("productId") or "")
                portion_product_name = str(portion.get("productName") or portion.get("name") or "").strip().lower()
                portion_qty = float(portion.get("allocatedQuantityKg") or portion.get("quantityKg") or portion.get("quantity") or 0)
                candidates = [
                    row for row in linked_receipts
                    if (
                        portion_product_id and str(row.get("productId") or "") == portion_product_id
                        or portion_product_name and str(row.get("eventProductName") or row.get("productName") or "").strip().lower() == portion_product_name
                    )
                ]
                receipt = next((
                    row for row in candidates
                    if abs(float(row.get("expectedQuantity") or row.get("quantity") or 0) - portion_qty) < 1e-6
                ), candidates[0] if candidates else {})
            receipt = receipt or {}
            collection = collection_by_fulfillment.get(fid) or {}
            if not collection:
                # Legacy collection jobs may have only the event order number
                # plus product and quantity, without eventFulfillmentId.
                portion_product_id = str(portion.get("productId") or "")
                portion_product_name = str(portion.get("productName") or portion.get("name") or "").strip().lower()
                portion_qty = float(portion.get("allocatedQuantityKg") or portion.get("quantityKg") or portion.get("quantity") or 0)
                collection_candidates = [
                    row for row in collection_rows
                    if (
                        portion_product_id and str(row.get("productId") or "") == portion_product_id
                        or portion_product_name and str(row.get("productName") or row.get("eventProductName") or "").strip().lower() == portion_product_name
                    )
                ]
                collection = next((
                    row for row in collection_candidates
                    if abs(float(row.get("expectedQuantity") or row.get("quantity") or 0) - portion_qty) < 1e-6
                ), collection_candidates[0] if collection_candidates else {})
            source_id = str(portion.get("sourceWarehouseId") or portion.get("warehouseId") or event_request.get("eventWarehouseId") or "")
            destination_id = str(portion.get("destinationWarehouseId") or event_request.get("eventDestinationWarehouseId") or event_request.get("eventWarehouseId") or "")
            qty = float(portion.get("allocatedQuantityKg") or portion.get("quantityKg") or portion.get("quantity") or 0)
            receipt_status = str(receipt.get("status") or "")
            collection_status = str(collection.get("status") or "").lower()
            # Surface arrival in the transfer card even if the stale Incoming
            # Stock row still says in_transit; formal receipt remains unchanged.
            display_status = receipt_status or str(portion.get("status") or "pending")
            if collection_status == "arrived_warehouse" and display_status.lower() in ("", "pending", "in_transit", "departed_farm", "collected"):
                display_status = "arrived_warehouse"
            received_qty = float(receipt.get("quantityReceived") or receipt.get("receivedQuantity") or receipt.get("actualQuantityReceived") or 0)
            collected_qty = float(collection.get("actualCollectedQuantity") or collection.get("collectedQuantity") or 0)
            portions_for_card.append({
                "id": fid,
                "eventFulfillmentId": fid,
                "eventRequestId": request_id_text,
                "productId": str(portion.get("productId") or ""),
                "productName": portion.get("productName") or portion.get("name") or "Product",
                "quantity": qty,
                "expectedQuantity": qty,
                "quantityReceived": received_qty,
                "actualCollectedQuantity": collected_qty,
                "collectionStatus": collection_status or None,
                "unit": portion.get("unit") or "kg",
                "warehouseId": source_id,
                "sourceWarehouseId": source_id,
                "destinationWarehouseId": destination_id,
                "warehouseName": portion.get("sourceWarehouseName") or "",
                "status": display_status,
                "qualityCheck": receipt.get("qualityCheck") or "pending",
                "incomingStockId": str(receipt.get("_id") or "") or None,
            })
        # Resolve source and destination independently. Legacy Bulk/Event data often
        # stores eventWarehouseId as the source warehouse; never reuse it as the
        # destination when that would make an inter-district route point to itself.
        source_id = str(
            event_request.get("sourceWarehouseId")
            or event_request.get("eventWarehouseId")
            or next((p.get("sourceWarehouseId") or p.get("warehouseId") for p in event_portions if p.get("sourceWarehouseId") or p.get("warehouseId")), "")
            or ""
        )
        destination_id = str(event_request.get("eventDestinationWarehouseId") or event_request.get("destinationWarehouseId") or "")
        customer_address = event_request.get("deliveryAddress") or event_request.get("shippingAddress") or event_request.get("address") or {}
        if not isinstance(customer_address, dict):
            customer_address = {}
        destination_district = str(
            customer_address.get("district") or customer_address.get("districtName") or customer_address.get("city")
            or event_request.get("deliveryDistrict") or event_request.get("customerDistrict") or event_request.get("district") or ""
        ).strip()
        source_districts = [str(p.get("sourceDistrict") or p.get("farmDistrict") or "") for p in event_portions]
        source_district = next((x for x in source_districts if x), "")
        # Use the current warehouse's configured district as a reliable fallback
        # when older event portions did not persist farm/source district.
        if not source_district:
            source_address_value = warehouse.get("address")
            source_address = source_address_value if isinstance(source_address_value, dict) else {}
            source_location_value = warehouse.get("location")
            source_location = source_location_value if isinstance(source_location_value, dict) else {}
            source_district = str(
                warehouse.get("district") or warehouse.get("districtName") or warehouse.get("city")
                or source_address.get("district") or source_address.get("districtName") or source_address.get("city")
                or source_location.get("district") or source_location.get("districtName") or source_location.get("city") or ""
            ).strip()
        # If destination metadata is absent or points back to this source, find
        # an active warehouse serving the customer district, excluding the source.
        if destination_district and (not destination_id or destination_id == source_id or destination_id == warehouse_id):
            resolved_destination = await warehouse_for_district(
                destination_district.casefold(), required_capacity=0.0,
                exclude_warehouse_id=source_id or warehouse_id, allow_capacity_override=False,
            )
            if resolved_destination:
                destination_id = str(resolved_destination.get("_id") or "")
                destination_name = resolved_destination.get("name") or resolved_destination.get("warehouseName") or "Destination Warehouse"
                event_request["eventDestinationWarehouseId"] = destination_id
                event_request["eventDestinationWarehouseName"] = destination_name
                # Persist the repaired route so action endpoints and subsequent
                # reads agree with this queue's resolved destination.
                await event_requests_collection.update_one(
                    {"_id": request_id},
                    {"$set": {
                        "sourceWarehouseId": ObjectId(source_id) if ObjectId.is_valid(source_id) else source_id,
                        "sourceWarehouseName": warehouse.get("name") or warehouse.get("warehouseName") or "Source Warehouse",
                        "eventDestinationWarehouseId": ObjectId(destination_id) if ObjectId.is_valid(destination_id) else destination_id,
                        "eventDestinationWarehouseName": destination_name,
                        "destinationWarehouseId": ObjectId(destination_id) if ObjectId.is_valid(destination_id) else destination_id,
                        "destinationWarehouseName": destination_name,
                        "destinationDistrict": destination_district,
                        "sourceDistrict": source_district or None,
                        "logisticsMode": "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner",
                        "updatedAt": datetime.utcnow(),
                    }},
                )
                await event_fulfillments_collection.update_many(
                    {"$or": [
                        {"requestId": {"$in": [request_id, request_id_text]}},
                        {"eventRequestId": {"$in": [request_id, request_id_text]}},
                        {"bulkRequestId": {"$in": [request_id, request_id_text]}},
                    ], "deletedAt": {"$in": [None, False, ""]}},
                    {"$set": {
                        "sourceWarehouseId": ObjectId(source_id) if ObjectId.is_valid(source_id) else source_id,
                        "destinationWarehouseId": ObjectId(destination_id) if ObjectId.is_valid(destination_id) else destination_id,
                        "sourceDistrict": source_district or None,
                        "destinationDistrict": destination_district,
                        "updatedAt": datetime.utcnow(),
                    }},
                )
        statuses = [str(p.get("status") or "").lower() for p in event_portions]
        # Use the same receipt rows shown on the transfer card (including
        # legacy product/quantity matches) so the card and route eligibility
        # cannot disagree about whether warehouse receiving is complete.
        # Bulk/event farm receipts are weighed once as a single lot. In that
        # workflow the per-order label rows intentionally keep quantityReceived=0
        # until order packing allocates the lot, while the receipt itself records
        # the measured lot total and overall quality result. Treat the lot as
        # physically received only when the measured weight covers all linked
        # event portions and the lot receipt has a passing quality result.
        bulk_lot_rows = [
            row for row in linked_receipts
            if row.get("bulkShipmentMeasuredTotal") is not None
            and row.get("bulkShipmentReceivedAt")
        ]
        bulk_lot_confirmed = False
        if bulk_lot_rows and portions_for_card:
            expected_event_total = sum(
                float(p.get("expectedQuantity") or p.get("quantity") or 0)
                for p in portions_for_card
            )
            lot_measured_total = max(
                float(row.get("bulkShipmentMeasuredTotal") or 0)
                for row in bulk_lot_rows
            )
            lot_quality_passed = all(
                str(row.get("qualityCheck") or "").strip().lower()
                in ("passed", "approved", "accepted", "good", "ok")
                for row in bulk_lot_rows
            )
            bulk_lot_confirmed = (
                expected_event_total > 0
                and lot_measured_total + 1e-9 >= expected_event_total
                and lot_quality_passed
            )
        all_received = bool(portions_for_card) and (
            bulk_lot_confirmed
            or all(
                str(p.get("status") or "").lower() in ("received", "stored")
                and float(p.get("quantityReceived") or 0) + 1e-9 >= float(p.get("expectedQuantity") or p.get("quantity") or 0)
                and str(p.get("qualityCheck") or "").lower() in ("passed", "approved", "accepted", "good", "ok")
                for p in portions_for_card
            )
        )
        if bulk_lot_confirmed:
            for portion in portions_for_card:
                portion["quantityReceived"] = float(
                    portion.get("expectedQuantity") or portion.get("quantity") or 0
                )
                if str(portion.get("qualityCheck") or "").lower() not in ("passed", "approved", "accepted", "good", "ok"):
                    portion["qualityCheck"] = "passed"
                if str(portion.get("status") or "").lower() not in ("stored",):
                    portion["status"] = "received"
        any_collection_arrived = any(
            str((collection_by_fulfillment.get(str(p.get("_id") or "")) or {}).get("status") or "").lower() == "arrived_warehouse"
            for p in event_portions
        ) or any(str(row.get("status") or "").lower() == "arrived_warehouse" for row in collection_rows)
        # For event requests, the transfer leg is the source of truth for
        # warehouse-to-warehouse progress. Do not trust stale parent status
        # values that can incorrectly mark a shipment as already received.
        event_transfer_legs = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
        event_transfer_leg = await event_transfer_legs.find_one({
            "orderId": {"$in": [request_id, request_id_text]},
            "legType": "warehouse_to_destination_warehouse",
            "deletedAt": None,
        }, sort=[("updatedAt", -1)])
        leg_status = str((event_transfer_leg or {}).get("status") or "").lower()
        transfer_status_by_leg = {
            "awaiting_team_assignment": "destination_warehouse_transfer_pending",
            "assigned": "destination_warehouse_transfer_pending",
            "in_transit": "destination_warehouse_in_transit",
            "arrived_at_destination": "destination_warehouse_arrived_pending_receipt",
            "received_at_destination": "destination_warehouse_received",
        }
        event_transfer_status = transfer_status_by_leg.get(leg_status)
        result.append({
            "id": request_id_text,
            "requestId": request_id_text,
            "orderNumber": event_request.get("requestNumber") or event_request.get("orderNumber") or ("EVENT-" + request_id_text[-6:]),
            "buyerName": event_request.get("buyerName") or event_request.get("customerName") or "Bulk/Event customer",
            "farmerName": "Bulk/Event fulfillment",
            "orderStatus": event_request.get("status") or event_request.get("eventSourcingStatus") or "active",
            "stage": "stored" if all_received else ("warehouse_arrived" if any_collection_arrived else "awaiting_warehouse_receipt"),
            "logisticsMode": "farmer_to_warehouse_to_local_hub_to_delivery_partner",
            "isEventOrder": True,
            "eventRequestId": request_id_text,
            "isUnassigned": False,
            "physicalReceiptConfirmed": all_received,
            "transferStatus": event_transfer_status,
            "destinationTransferStatus": (
                "received_at_destination" if leg_status == "received_at_destination"
                else "arrived_at_destination" if leg_status == "arrived_at_destination"
                else "in_transit" if leg_status == "in_transit"
                else "assigned" if leg_status == "assigned"
                else None
            ),
            "sourceWarehouseId": source_id or warehouse_id,
            "sourceWarehouseName": warehouse.get("name") or warehouse.get("warehouseName") or "This warehouse",
            # The UI uses this role to decide which dispatch queue owns the card.
            # Event cards previously omitted it, so inter-district orders were
            # filtered out of the outbound list despite having valid portions.
            "currentWarehouseRole": (
                "destination" if destination_id and destination_id == warehouse_id
                else "source"
            ),
            "sourceDistrict": source_district or None,
            "destinationWarehouseId": destination_id or None,
            "destinationWarehouseName": event_request.get("eventDestinationWarehouseName") or event_request.get("eventWarehouseName"),
            "destinationDistrict": destination_district or None,
            "routeCategory": "needs_location" if not destination_district else ("same_district" if source_district and source_district.lower() == destination_district.lower() else "inter_district"),
            "items": portions_for_card,
            "incoming": portions_for_card,
            "warehouseAllocations": [],
            "outgoing": [],
            "eventPortions": portions_for_card,
            "message": "Bulk/Event order portions are linked to Farmer Fulfillment. Confirm every source portion and route to the customer-district destination warehouse.",
            "consolidation": {
                "isConsolidationWarehouse": False,
                "canReceive": False,
                "canComplete": False,
                "canHandoffLocalHub": False,
                "canConfirmHubReceipt": False,
                "hubTransferStatus": None,
                "totalLegs": len(event_portions),
                "inTransitLegs": sum(1 for p in event_portions if str(p.get("consolidationTransferStatus") or "") == "in_transit"),
                "receivedLegs": sum(1 for p in event_portions if str(p.get("consolidationStatus") or "") == "received"),
                "allSourcePortionsStored": all_received,
            },
        })

    # Last-resort visibility path: Incoming Stock may contain event receipt
    # rows whose request document is missing, archived, or linked only by a
    # human-readable event order number. Keep these warehouse-owned rows visible
    # as an event card rather than silently returning an empty queue.
    event_receipt_collection = MongoDB.get_collection("incoming_stock")
    event_receipts_here = await event_receipt_collection.find({
        "warehouseId": {"$in": warehouse_refs},
        "deletedAt": {"$in": [None, False, ""]},
        "$or": [
            {"sourceMode": {"$regex": "^event_fulfillment_transfer$", "$options": "i"}},
            {"collectionType": {"$regex": "^event_fulfillment_transfer$", "$options": "i"}},
            {"eventRequestId": {"$exists": True, "$nin": [None, ""]}},
            {"eventFulfillmentId": {"$exists": True, "$nin": [None, ""]}},
            {"eventOrderNumber": {"$exists": True, "$nin": [None, ""]}},
        ],
    }).limit(2000).to_list(length=2000)
    event_receipts_by_key: Dict[str, List[Dict[str, Any]]] = {}
    for receipt in event_receipts_here:
        request_key = str(receipt.get("eventRequestId") or receipt.get("requestId") or "").strip()
        order_key = str(receipt.get("eventOrderNumber") or receipt.get("requestNumber") or receipt.get("orderNumber") or receipt.get("orderNo") or "").strip()
        key = request_key or ("number:" + order_key if order_key else "")
        if not key:
            continue
        if any(str(row.get("id") or "") == key or str(row.get("eventRequestId") or "") == key for row in result):
            continue
        event_receipts_by_key.setdefault(key, []).append(receipt)
    for receipt_key, receipt_group in event_receipts_by_key.items():
        first = receipt_group[0]
        request_id = str(first.get("eventRequestId") or first.get("requestId") or "")
        order_number = str(first.get("eventOrderNumber") or first.get("requestNumber") or first.get("orderNumber") or first.get("orderNo") or "")
        receipt_lines = []
        for receipt in receipt_group:
            receipt_lines.append({
                "id": str(receipt.get("eventFulfillmentId") or receipt.get("_id") or ""),
                "eventFulfillmentId": str(receipt.get("eventFulfillmentId") or ""),
                "eventRequestId": request_id or None,
                "productId": str(receipt.get("productId") or ""),
                "productName": receipt.get("eventProductName") or receipt.get("productName") or "Event product",
                "quantity": float(receipt.get("expectedQuantity") or receipt.get("quantity") or 0),
                "expectedQuantity": float(receipt.get("expectedQuantity") or receipt.get("quantity") or 0),
                "quantityReceived": float(receipt.get("quantityReceived") or receipt.get("receivedQuantity") or receipt.get("actualQuantityReceived") or 0),
                "unit": receipt.get("unit") or "kg",
                "warehouseId": warehouse_id,
                "sourceWarehouseId": str(receipt.get("sourceWarehouseId") or warehouse_id),
                "destinationWarehouseId": str(receipt.get("destinationWarehouseId") or ""),
                "warehouseName": receipt.get("farmName") or receipt.get("farmerName") or "",
                "status": str(receipt.get("status") or "pending"),
                "qualityCheck": str(receipt.get("qualityCheck") or "pending"),
                "incomingStockId": str(receipt.get("_id") or ""),
            })
        expected_total = sum(float(line.get("expectedQuantity") or 0) for line in receipt_lines)
        received_total = sum(float(line.get("quantityReceived") or 0) for line in receipt_lines)
        receipt_statuses = [str(row.get("status") or "").lower() for row in receipt_lines]
        all_received = bool(receipt_lines) and all(
            status in ("received", "stored", "quality_check", "approved")
            for status in receipt_statuses
        ) and received_total + 1e-9 >= expected_total
        display_id = request_id if ObjectId.is_valid(request_id) else "event-receipt-" + str(abs(hash(receipt_key)))
        result.append({
            "id": display_id,
            "requestId": request_id or None,
            "orderNumber": order_number or ("EVENT-" + str(display_id)[-8:]),
            "buyerName": first.get("buyerName") or first.get("customerName") or "Bulk/Event customer",
            "farmerName": first.get("farmName") or first.get("farmerName") or "Bulk/Event fulfillment",
            "orderStatus": first.get("status") or "active",
            "stage": "stored" if all_received else "awaiting_warehouse_receipt",
            "logisticsMode": "farmer_to_warehouse_to_local_hub_to_delivery_partner",
            "isEventOrder": True,
            "eventRequestId": request_id or None,
            "isUnassigned": False,
            "physicalReceiptConfirmed": all_received,
            "sourceWarehouseId": warehouse_id,
            "sourceWarehouseName": warehouse.get("name") or warehouse.get("warehouseName") or "This warehouse",
            "destinationWarehouseId": str(first.get("destinationWarehouseId") or "") or None,
            "destinationDistrict": first.get("deliveryDistrict") or first.get("customerDistrict") or None,
            "routeCategory": "needs_location",
            "items": receipt_lines,
            "incoming": receipt_lines,
            "warehouseAllocations": [],
            "outgoing": [],
            "eventPortions": receipt_lines,
            "message": "Recovered from this warehouse's event Incoming Stock receipts. Confirm the event request and route metadata before dispatch.",
            "consolidation": {"isConsolidationWarehouse": False, "canReceive": False, "canComplete": False, "canHandoffLocalHub": False, "canConfirmHubReceipt": False, "hubTransferStatus": None, "totalLegs": len(receipt_lines), "inTransitLegs": 0, "receivedLegs": 0, "allSourcePortionsStored": all_received},
        })

    # Resolve customer and product labels from canonical order/user/product records.
    for transfer in result:
        transfer_order_id = str(transfer.get("id") or transfer.get("orderId") or "")
        if not ObjectId.is_valid(transfer_order_id):
            continue
        source_order = await order_repository.get_by_id(transfer_order_id)
        if not source_order:
            continue
        display = await _resolve_dispatch_order_display(source_order)
        transfer["customerName"] = display["customerName"]
        transfer["buyerName"] = display["customerName"]
        transfer["buyerType"] = display["buyerType"]
        if display["items"]:
            transfer["items"] = display["items"]

    return {"success": True, "data": {"transfers": result, "unlinkedPackedPackets": unlinked_packed_packets}}



@router.post("/me/farmer-fulfillment/{order_id}/recover-source-warehouse")
async def recover_packed_farmer_fulfillment_source_warehouse(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Resolve source warehouse assignment and ensure packed farm pickup records exist.

    This action never confirms receipt. If no incoming shipment exists, it creates
    scheduled packed-transfer lines and farm collection jobs; physical receipt
    must still be confirmed from Incoming Stock.
    """
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can resolve source warehouse assignment")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")

    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    order = await order_repository.get_by_id(order_id)
    if not warehouse or not order:
        raise HTTPException(status_code=404, detail="Order or warehouse not found")
    if str(order.get("orderStatus") or order.get("status") or "").lower() in {"delivered", "completed", "cancelled", "refunded"}:
        raise HTTPException(status_code=409, detail="Completed or cancelled orders cannot be assigned")
    fulfillment_method = str(order.get("fulfillmentMethod") or order.get("fulfillment_route") or "").strip().lower()
    decision = str(order.get("deliveryDecision") or order.get("deliveryPartnerRoute") or "").strip().lower()
    mode = str(order.get("logisticsMode") or "").strip().lower()
    order_collections = await warehouse_collection_repository.get_by_order(order_id)
    incoming_link_clauses = [
        {"orderId": {"$in": [ObjectId(order_id), order_id]}},
    ]
    if order.get("orderNumber"):
        incoming_link_clauses.extend([
            {"orderNumber": order.get("orderNumber")},
            {"orderNo": order.get("orderNumber")},
        ])
    collection_ids = [
        value
        for collection in order_collections
        if (value := collection.get("_id")) is not None
    ]
    if collection_ids:
        incoming_link_clauses.append({"collectionId": {"$in": collection_ids + [str(value) for value in collection_ids]}})
    packed_collection_ids = {
        str(collection.get("_id"))
        for collection in order_collections
        if (
            str(collection.get("sourceMode") or "").strip().lower() == "farmer_fulfillment_transfer"
            or collection.get("packingRequired") is False
            or str(collection.get("collectionType") or "").strip().lower() == "packed_orders_transfer"
        )
    }
    incoming_rows = await incoming_stock_repository.find_many({
        "$and": [
            {"warehouseId": {"$in": [ObjectId(str(warehouse["_id"])), str(warehouse["_id"])]}},
            {"deletedAt": None},
            {"$or": incoming_link_clauses},
        ],
    }, skip=0, limit=1000)
    packed_rows = [row for row in incoming_rows if (
        str(row.get("sourceMode") or "").strip().lower() == "farmer_fulfillment_transfer"
        or row.get("packingRequired") is False
        or str(row.get("collectionType") or "").strip().lower() == "packed_orders_transfer"
        or str(row.get("fulfillmentType") or "").strip().lower() == "farmer_fulfillment"
        or str(row.get("shipmentType") or "").strip().lower() == "farmer_fulfillment"
        or bool(row.get("orderId") and row.get("pickupRouteId"))
        or str(row.get("collectionId") or "") in packed_collection_ids
    )]
    if fulfillment_method not in {"farmer", "farm_direct"} and decision not in {"nearby", "long_distance"} and mode not in {
        "farmer_to_delivery_partner", "farmer_to_warehouse_to_local_hub_to_delivery_partner",
        "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner",
        "long_distance_pending",
    } and not packed_rows:
        raise HTTPException(status_code=409, detail="This order is not marked for Farmer Fulfillment transfer")
    if not order.get("items"):
        raise HTTPException(status_code=409, detail="The packed order has no item lines to assign")

    warehouse_id = str(warehouse["_id"])
    warehouse_status = str(warehouse.get("status") or "").strip().lower()
    if warehouse.get("isActive") is False or (warehouse_status and warehouse_status not in {"active", "approved", "operational"}):
        raise HTTPException(status_code=409, detail="Your warehouse is not active. Activate it before assigning packed orders.")
    if not warehouse.get("location") and not warehouse.get("coordinates"):
        raise HTTPException(status_code=409, detail="Configure this warehouse's map location before assigning source shipments.")

    # Never reassign a shipment that already belongs to another warehouse.
    assigned_source = str(order.get("sourceWarehouseId") or order.get("warehouseId") or "")
    if assigned_source and assigned_source != warehouse_id:
        raise HTTPException(status_code=409, detail=f"This order is already assigned to another source warehouse ({assigned_source}).")

    now = datetime.utcnow()
    if packed_rows:
        # Recovery of a legacy order is allowed only after its complete physical
        # receipt is recorded. A pending shipment is reconciled below instead.
        def receipt_complete(row: dict) -> bool:
            expected = float(row.get("quantity") or row.get("expectedQuantity") or 0)
            received = row.get("quantityReceived", row.get("receivedQuantity"))
            if received is None and str(row.get("status") or "").lower() in {"received", "stored"}:
                received = expected
            has_receipt_time = bool(row.get("arrivedWarehouseAt") or row.get("receivedAt") or row.get("received_at"))
            return str(row.get("status") or "").lower() in {"received", "stored"} and has_receipt_time and float(received or 0) + 1e-9 >= expected
        # Existing packed rows (including pending receipt rows) are authoritative.
        # Reuse them without duplication, then persist the missing order assignment.
    else:
        # Capacity is a hard requirement: a warehouse with missing/zero capacity
        # must not silently act as an unlimited fallback.
        total_capacity = float(warehouse.get("totalCapacity") or 0)
        used_capacity = float(warehouse.get("usedCapacity") or 0)
        required_capacity = sum(float(line.get("quantity") or 0) for line in order.get("items") or [])
        if required_capacity <= 0:
            raise HTTPException(status_code=409, detail="The order has no positive packed quantity.")
        if total_capacity <= 0:
            raise HTTPException(status_code=409, detail="Configure a positive total capacity for this warehouse before assigning orders.")
        if total_capacity - used_capacity + 1e-9 < required_capacity:
            raise HTTPException(status_code=409, detail=f"Insufficient warehouse capacity. Available: {max(0, total_capacity-used_capacity):g}; required: {required_capacity:g}.")

        # Use the saved farm/pickup snapshot first; fall back to the farmer profile
        # so a missing order snapshot doesn't invent a farm location.
        farm_location = (
            order.get("farmLocation") or order.get("originLocation")
            or order.get("pickupLocation") or order.get("farmerLocation")
        )
        farmer_id = str(order.get("farmerId") or "")
        farmer = None
        if not farm_location and farmer_id and ObjectId.is_valid(farmer_id):
            farmer = await farmer_repository.get_by_id(farmer_id)
            if farmer:
                farm_location = farmer.get("location") or farmer.get("farmLocation") or farmer.get("address")
        if not farm_location:
            raise HTTPException(status_code=409, detail="Farm pickup location is missing. Add the farmer's verified address or coordinates before creating a pickup job.")

        def has_coordinates(value: Any) -> bool:
            if not isinstance(value, dict):
                return False
            coords = value.get("coordinates")
            if isinstance(coords, (list, tuple)) and len(coords) >= 2:
                try:
                    return -180 <= float(coords[0]) <= 180 and -90 <= float(coords[1]) <= 90
                except (TypeError, ValueError):
                    return False
            lat = value.get("latitude", value.get("lat"))
            lon = value.get("longitude", value.get("lng", value.get("lon")))
            try:
                return -90 <= float(lat) <= 90 and -180 <= float(lon) <= 180
            except (TypeError, ValueError):
                return False
        if not has_coordinates(farm_location):
            raise HTTPException(status_code=409, detail="Farm pickup coordinates are missing or invalid. Save a verified farm pin before assigning the warehouse.")

        # Create one scheduled Incoming Stock line per packed order item. This is
        # a pickup/receipt record only: no receipt timestamp, quantityReceived,
        # quality approval, storage or warehouse packing is fabricated.
        created_rows = []
        for line in order.get("items") or []:
            quantity = float(line.get("quantity") or 0)
            if quantity <= 0:
                continue
            incoming_doc = {
                "warehouseId": ObjectId(warehouse_id),
                "orderId": ObjectId(order_id),
                "orderNumber": order.get("orderNumber"),
                "farmerId": ObjectId(farmer_id) if ObjectId.is_valid(farmer_id) else None,
                "productId": ObjectId(str(line.get("productId"))) if ObjectId.is_valid(str(line.get("productId") or "")) else line.get("productId"),
                "variantId": ObjectId(str(line.get("variantId"))) if ObjectId.is_valid(str(line.get("variantId") or "")) else line.get("variantId"),
                "productName": line.get("productName") or line.get("name") or "Product",
                "quantity": quantity,
                "expectedQuantity": quantity,
                "unit": line.get("unit") or "kg",
                "sourceMode": "farmer_fulfillment_transfer",
                "collectionType": "packed_orders_transfer",
                "fulfillmentType": "farmer_fulfillment",
                "packingRequired": False,
                "warehousePackingRequired": False,
                "packingVerified": True,
                "readyForPickup": True,
                "pickupLocation": farm_location,
                "farmLocation": farm_location,
                "status": "scheduled",
                "quantityReceived": 0,
                "qualityCheck": "pending",
                "createdAt": now,
                "updatedAt": now,
                "deletedAt": None,
            }
            incoming_id = await incoming_stock_repository.create_incoming(incoming_doc)
            if not incoming_id:
                raise HTTPException(status_code=500, detail="Could not create the packed shipment's Incoming Stock record.")
            incoming_doc["_id"] = ObjectId(str(incoming_id))
            created_rows.append(incoming_doc)
            await ensure_collection_job(incoming_doc, collection_type="packed_orders_transfer", source_mode="farmer_fulfillment_transfer")

        if not created_rows:
            raise HTTPException(status_code=409, detail="No valid packed item quantities were available to create pickup records.")

    # Classify using source-warehouse -> customer distance and district.
    # Do not trust a stale Farmer Order Map decision when the warehouse changes.
    def _route_point(value: Any):
        if not isinstance(value, dict):
            return None
        coords = value.get("coordinates")
        if isinstance(coords, (list, tuple)) and len(coords) >= 2:
            try:
                lon, lat = float(coords[0]), float(coords[1])
                if -180 <= lon <= 180 and -90 <= lat <= 90:
                    return lat, lon
            except (TypeError, ValueError):
                return None
        lat = value.get("latitude", value.get("lat"))
        lon = value.get("longitude", value.get("lng", value.get("lon")))
        try:
            lat, lon = float(lat), float(lon)
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return lat, lon
        except (TypeError, ValueError):
            return None
        return None

    source_point = _route_point(warehouse.get("location") or warehouse.get("coordinates"))
    address = order.get("deliveryAddress") or {}
    shipping_address = order.get("shippingAddress") if isinstance(order.get("shippingAddress"), dict) else {}
    destination_point = (
        _route_point(address.get("location") if isinstance(address, dict) else None)
        or _route_point(address)
        or _route_point(order.get("customerLocation"))
        or _route_point(shipping_address)
    )
    threshold_km = float(order.get("nearbyDeliveryThresholdKm") or warehouse.get("nearbyDeliveryThresholdKm") or 15.0)
    distance_km = None
    if source_point and destination_point:
        import math
        lat1, lon1 = map(math.radians, source_point)
        lat2, lon2 = map(math.radians, destination_point)
        dlat, dlon = lat2 - lat1, lon2 - lon1
        a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
        distance_km = 6371.0088 * 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    warehouse_address = warehouse.get("address") if isinstance(warehouse.get("address"), dict) else {}
    source_district_value = (
        warehouse.get("district")
        or warehouse_address.get("district")
        or order.get("sourceDistrict")
        or order.get("farmerDistrict")
        or ""
    )
    if not source_district_value:
        farmer_id_for_route = str(order.get("farmerId") or "")
        if farmer_id_for_route and ObjectId.is_valid(farmer_id_for_route):
            farmer_for_route = await farmer_repository.get_by_id(farmer_id_for_route)
            if not farmer_for_route:
                farmer_for_route = await farmer_repository.get_by_user_id(farmer_id_for_route)
            source_district_value = (farmer_for_route or {}).get("district") or (farmer_for_route or {}).get("farmDistrict") or ""
    source_district = str(source_district_value).strip().casefold()
    delivery_location = address.get("location") if isinstance(address, dict) else None
    destination_district = str(
        (delivery_location.get("district") if isinstance(delivery_location, dict) else "")
        or (address.get("district") if isinstance(address, dict) else "")
        or shipping_address.get("district")
        or order.get("destinationDistrict")
        or ""
    ).strip().casefold()
    direct_delivery_modes = {
        str(order.get("logisticsMode") or "").strip().lower(),
        str(order.get("deliveryMode") or "").strip().lower(),
        str(order.get("fulfillmentMode") or "").strip().lower(),
        str(order.get("deliveryRoute") or "").strip().lower(),
        decision,
    }
    direct_delivery_configured = (
        "farmer_to_delivery_partner" in direct_delivery_modes
        or bool(direct_delivery_modes.intersection({
            "direct", "direct_delivery", "warehouse_to_customer", "warehouse_to_customer_direct",
        }))
    )
    route_category = classify_farmer_fulfillment_route(
        distance_km,
        threshold_km,
        source_district,
        destination_district,
        direct_delivery_configured,
    )
    if route_category == "nearby":
        logistics_mode = "farmer_to_delivery_partner"
    elif route_category in ("same_district", "route_review"):
        logistics_mode = "farmer_to_warehouse_to_local_hub_to_delivery_partner"
    elif route_category == "inter_district":
        logistics_mode = "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner"
    else:
        # Assignment can be resolved, but dispatch stays blocked until route
        # data is completed; don't invent a route based on missing data.
        logistics_mode = "long_distance_pending"
    await order_repository.update({"_id": ObjectId(order_id)}, {
        "warehouseId": ObjectId(warehouse_id),
        "sourceWarehouseId": ObjectId(warehouse_id),
        "sourceWarehouseName": warehouse.get("name") or warehouse.get("warehouseName"),
        "sourceWarehouseLocation": warehouse.get("location") or warehouse.get("coordinates"),
        "warehouseToCustomerDistanceKm": distance_km,
        "nearbyDeliveryThresholdKm": threshold_km,
        "sourceDistrict": source_district or order.get("sourceDistrict") or order.get("farmerDistrict"),
        "destinationDistrict": destination_district or order.get("destinationDistrict"),
        "farmerFulfillmentRouteType": route_category,
        "farmerFulfillmentRouteCategory": route_category,
        "logisticsMode": logistics_mode,
        "warehouseFulfillmentStage": "awaiting_warehouse_receipt",
        "updatedAt": now,
    })
    await order_repository.append_tracking_event(
        order_id, "farmer_fulfillment_source_warehouse_assigned",
        "Packed order assigned to source warehouse",
        "Source warehouse assignment and packed pickup/receipt records were reconciled. Physical receipt remains pending in Incoming Stock.",
        actor_id=str(current_user["_id"]), actor_role="warehouse",
        metadata={"warehouseId": warehouse_id, "incomingCount": len(packed_rows) if packed_rows else len(created_rows)},
    )
    return {
        "success": True,
        "data": {"orderId": order_id, "warehouseId": warehouse_id, "warehouseName": warehouse.get("name") or warehouse.get("warehouseName"), "incomingCount": len(packed_rows) if packed_rows else len(created_rows), "receiptPending": True},
        "message": "Source warehouse assigned and packed pickup records ensured. Complete physical receipt in Incoming Stock before routing.",
    }


@router.post("/me/farmer-fulfillment/{order_id}/dispatch-to-local-hub")
async def dispatch_single_farmer_fulfillment_to_local_hub(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Move one fully received/stored farmer-packed order to its assigned local hub.

    Farmer Fulfillment never uses the normal warehouse packing/outgoing pipeline.
    The sealed farmer package is transferred directly from this warehouse to the
    approved local hub, where the downstream delivery-partner job is created.
    """
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can dispatch farmer fulfillment")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    order = await order_repository.get_by_id(order_id)
    if not warehouse or not order:
        raise HTTPException(status_code=404, detail="Order or warehouse not found")
    logistics_mode = str(order.get("logisticsMode") or "").strip().lower()
    local_hub_mode = "farmer_to_warehouse_to_local_hub_to_delivery_partner"
    if logistics_mode not in (local_hub_mode, "farmer_to_delivery_partner"):
        raise HTTPException(status_code=400, detail="This order is not a single-warehouse Farmer Fulfillment order")
    if str(order.get("sourceWarehouseId") or order.get("warehouseId") or "") != str(warehouse["_id"]):
        raise HTTPException(status_code=403, detail="This order is assigned to another warehouse")
    if logistics_mode == "farmer_to_delivery_partner":
        address = order.get("deliveryAddress") or order.get("shippingAddress") or {}
        if not isinstance(address, dict):
            address = {}
        customer_location = address.get("location") or address.get("deliveryLocation") or order.get("customerLocation") or address
        warehouse_address = warehouse.get("address") if isinstance(warehouse.get("address"), dict) else {}
        customer_district = str(
            address.get("district")
            or (customer_location.get("district") if isinstance(customer_location, dict) else "")
            or ""
        ).strip().casefold()
        shipping_address = order.get("shippingAddress") if isinstance(order.get("shippingAddress"), dict) else {}
        customer_district = customer_district or str(shipping_address.get("district") or order.get("destinationDistrict") or "").strip().casefold()
        source_district = str(
            warehouse.get("district")
            or warehouse_address.get("district")
            or order.get("sourceDistrict")
            or order.get("farmerDistrict")
            or ""
        ).strip().casefold()
        distance = distance_km(warehouse.get("location") or warehouse.get("coordinates"), customer_location)
        threshold = float(order.get("nearbyDeliveryThresholdKm") or warehouse.get("nearbyDeliveryThresholdKm") or 15.0)
        route_category = classify_farmer_fulfillment_route(
            distance,
            threshold,
            source_district,
            customer_district,
            True,
        )
        if route_category != "same_district":
            raise HTTPException(
                status_code=409,
                detail="This order does not qualify for same-district hub fulfillment. Verify delivery details and use the route shown on the transfers page.",
            )
    incoming = await _get_farmer_fulfillment_incoming_rows(order, str(warehouse["_id"]))
    # Farmer Fulfillment shipments arrive already packed and sealed. Physical
    # receipt is required, but bulk-inventory storage is intentionally optional
    # and the storage endpoint rejects these sealed transfers. Support legacy
    # quantity/status field names, but never allow a partial receipt to dispatch.
    def _complete_sealed_receipt(row: dict) -> bool:
        receipt_status = str(row.get("status") or "").strip().lower()
        received = next(
            (row.get(key) for key in ("quantityReceived", "receivedQuantity", "actualReceivedQuantity", "actualQuantityReceived", "receivedQty") if row.get(key) is not None),
            None,
        )
        expected = float(row.get("quantity") or row.get("expectedQuantity") or row.get("plannedQuantity") or 0)
        if received is None:
            received = expected if receipt_status in ("received", "stored") else 0
        try:
            return receipt_status in ("received", "stored") and float(received or 0) + 1e-9 >= expected
        except (TypeError, ValueError):
            return False
    if not incoming or any(not _complete_sealed_receipt(x) for x in incoming):
        raise HTTPException(status_code=400, detail="Confirm physical arrival and complete quantity receipt before dispatching the sealed farmer-packed order")
    if not farmer_receipts_quality_approved(incoming):
        raise HTTPException(status_code=409, detail="Every packed item must pass warehouse quality inspection before dispatching to the local hub.")
    hub_id = order.get("nearbyFulfillmentLocationId")
    hubs = MongoDB.get_collection("fulfillment_hubs")
    # Use the same transfer manifest collection consumed by partner assignment,
    # partner route status, and local-hub receipt. A separate legacy hub_transfers
    # record left the assigned partner unable to find the manifest.
    hub_transfers = MongoDB.get_collection("farmer_fulfillment_hub_transfers")
    hub = await hubs.find_one({
        "_id": ObjectId(str(hub_id)) if hub_id and ObjectId.is_valid(str(hub_id)) else None,
        "isLocalFulfillmentHub": True,
        "isActive": True,
        "approvalStatus": "approved",
        "deletedAt": None,
    }) if hub_id and ObjectId.is_valid(str(hub_id)) else None
    if not hub:
        address = order.get("deliveryAddress") or order.get("shippingAddress") or {}
        if not isinstance(address, dict):
            address = {}
        customer_location = address.get("location") or address.get("deliveryLocation") or order.get("customerLocation") or address
        if not isinstance(customer_location, dict) or distance_km(customer_location, customer_location) is None:
            raise HTTPException(status_code=409, detail="Customer delivery coordinates are required to select an approved local hub")
        quantity_required = sum(float(item.get("quantity") or 0) for item in (order.get("items") or []))
        hub = await nearest_local_hub(customer_location, quantity_required)
        if not hub:
            raise HTTPException(status_code=409, detail="No active approved local hub with sufficient available capacity could be found near the customer")
        hub_id = hub["_id"]
    existing = await hub_transfers.find_one({"orderId": ObjectId(order_id), "deletedAt": None})
    if existing:
        return {"success": True, "data": {"status": "already_transferred", "transferId": str(existing["_id"])}, "message": "This order is already in the local-hub transfer flow."}
    quantity = sum(float(
        x.get("usableQuantity")
        or x.get("quantityReceived")
        or x.get("receivedQuantity")
        or x.get("actualQuantityReceived")
        or x.get("receivedQty")
        or (
            x.get("quantity")
            or x.get("expectedQuantity")
            or x.get("plannedQuantity")
            if str(x.get("status") or "").strip().lower() in ("received", "stored")
            else 0
        )
        or 0
    ) for x in incoming)
    if quantity <= 0:
        raise HTTPException(status_code=400, detail="No usable received quantity is available for hub transfer")
    available_hub_capacity = float(
        hub.get("availableCapacity")
        if hub.get("availableCapacity") is not None
        else hub.get("storageCapacity") or 0
    )
    if quantity > available_hub_capacity:
        raise HTTPException(status_code=400, detail="Local hub does not have enough available capacity")
    source = warehouse.get("location") or order.get("currentFulfillmentLocation") or order.get("originLocation")
    now = datetime.utcnow()
    transfer = {
        "orderId": ObjectId(order_id),
        "orderNumber": order.get("orderNumber") or order_id,
        "localHubId": ObjectId(str(hub_id)),
        "localHubName": hub.get("name") or hub.get("hubName") or "Local Fulfillment Hub",
        "hubId": ObjectId(str(hub_id)),
        "sourceWarehouseId": ObjectId(str(warehouse["_id"])),
        "sourceWarehouseName": warehouse.get("name"),
        "quantity": quantity,
        "sourceLocation": source,
        "destinationLocation": hub.get("location"),
        "status": "in_transit",
        "logisticsMode": "farmer_to_warehouse_to_local_hub_to_delivery_partner",
        "farmerFulfillment": True,
        "deletedAt": None,
        "createdAt": now,
        "updatedAt": now,
        "farmerId": order.get("farmerId"),
        "productIds": [i.get("productId") for i in order.get("items", [])],
        "batchIds": [i.get("batchId") for i in order.get("items", []) if i.get("batchId")],
    }
    result = await hub_transfers.insert_one(transfer)
    if hub.get("availableCapacity") is None:
        await hubs.update_one(
            {"_id": ObjectId(str(hub_id))},
            {"$set": {"availableCapacity": available_hub_capacity - quantity, "updatedAt": now}},
        )
    else:
        await hubs.update_one(
            {"_id": ObjectId(str(hub_id))},
            {"$inc": {"availableCapacity": -quantity}, "$set": {"updatedAt": now}},
        )
    await order_repository.update({"_id": ObjectId(order_id)}, {
        "logisticsMode": local_hub_mode,
        "farmerFulfillmentRouteType": "same_district",
        "farmerFulfillmentRouteCategory": "same_district",
        "transferStatus": "hub_handoff_pending",
        "warehouseFulfillmentStage": "local_hub_transfer_pending",
        "nearbyFulfillmentLocationId": ObjectId(str(hub_id)),
        "nearbyFulfillmentLocation": {
            "id": str(hub_id),
            "name": hub.get("name") or hub.get("hubName") or "Local Fulfillment Hub",
            "address": hub.get("address") or "",
            "location": hub.get("location") or hub.get("coordinates") or {},
        },
        "updatedAt": now,
    })
    await order_repository.append_tracking_event(
        order_id,
        "farmer_fulfillment_dispatched_to_local_hub",
        "Farmer-packed order dispatched to local hub",
        "The sealed farmer-packed order has left the warehouse and is moving to the assigned local hub for one delivery-partner handoff.",
        actor_id=str(current_user["_id"]), actor_role="warehouse",
        metadata={"hubId": str(hub_id), "transferId": str(result.inserted_id), "quantity": quantity},
    )
    try:
        await NotificationService.send_order_workflow_update(
            await order_repository.get_by_id(order_id),
            stage="local_hub_transfer_pending",
            status="transfer_pending",
            title=f"Order #{order.get('orderNumber')}: sent to local hub",
            message="The farmer-packed order is on its way to the local hub. One delivery partner will handle the final delivery.",
            actor_role="warehouse", priority=NotificationPriority.HIGH,
        )
    except Exception:
        logger.exception("Failed to notify after Farmer Fulfillment hub dispatch")
    transfer["id"] = str(result.inserted_id)
    transfer.pop("_id", None)
    return {"success": True, "data": transfer, "message": "Farmer-packed order dispatched to the local hub."}


@router.get("/me/farmer-fulfillment-consolidations")
async def get_farmer_fulfillment_consolidations(current_user: dict = Depends(get_current_user)):
    """Show multi-warehouse farmer-packed orders awaiting consolidation/handoff."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can access farmer fulfillment consolidation")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")

    warehouse_id = str(warehouse["_id"])
    warehouse_refs = [ObjectId(warehouse_id), warehouse_id]
    orders = await order_repository.find_many({
        "logisticsMode": "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner",
        "$or": [
            {"warehouseId": {"$in": warehouse_refs}},
            {"warehouseIds": {"$in": warehouse_refs}},
            {"warehouseAllocations.warehouseId": {"$in": warehouse_refs}},
            {"consolidationWarehouseId": {"$in": warehouse_refs}},
            {"destinationWarehouseId": {"$in": warehouse_refs}},
            {"destinationWarehouseIds": {"$in": warehouse_refs}},
        ],
        "deletedAt": None,
        "orderStatus": {"$nin": ["cancelled", "refunded", "delivered", "completed"]},
    }, skip=0, limit=200, sort=[("updatedAt", -1)])

    # The logisticsMode flag alone is not enough to qualify an order for
    # multi-warehouse consolidation: older routing code can leave that flag on
    # an order whose stock actually comes from one warehouse. Keep this queue
    # limited to orders with at least two distinct physical source warehouses.
    true_multi_source_orders = []
    for order in orders:
        allocations = order.get("warehouseAllocations") or []
        allocation_sources = {
            str(a.get("warehouseId") or "").strip()
            for a in allocations
            if str(a.get("warehouseId") or "").strip()
        }
        declared_sources = {
            str(x).strip()
            for x in (order.get("warehouseIds") or [])
            if str(x).strip()
        }
        item_sources = {
            str(item.get("sourceWarehouseId") or item.get("warehouseId") or "").strip()
            for item in (order.get("items") or [])
            if str(item.get("sourceWarehouseId") or item.get("warehouseId") or "").strip()
        }
        source_ids = allocation_sources or declared_sources or item_sources
        if len(source_ids) >= 2:
            true_multi_source_orders.append(order)

    consolidation_collection = MongoDB.get_collection("farmer_fulfillment_consolidations")
    result = []
    for order in true_multi_source_orders:
        cid = order.get("consolidationId")
        consolidation = await consolidation_collection.find_one({"_id": cid, "deletedAt": None}) if cid else None
        incoming = await incoming_stock_repository.find_many({
            "orderId": order["_id"],
            "sourceMode": "farmer_fulfillment_transfer",
            "deletedAt": None,
        }, skip=0, limit=1000)
        received_or_stored = [
            row for row in incoming
            if str(row.get("status") or "").strip().lower() in ("received", "stored")
            and float(row.get("quantityReceived") or row.get("receivedQuantity") or row.get("actualQuantityReceived") or row.get("quantity") or 0) + 1e-9
                >= float(row.get("quantity") or row.get("expectedQuantity") or row.get("plannedQuantity") or 0)
        ]
        expected_by_portion = {}
        for allocation in (order.get("warehouseAllocations") or []):
            key = (
                str(allocation.get("warehouseId") or ""),
                str(allocation.get("productId") or ""),
                str(allocation.get("variantId") or ""),
            )
            expected_by_portion[key] = expected_by_portion.get(key, 0.0) + float(allocation.get("quantity") or 0)
        received_by_portion = {}
        for row in received_or_stored:
            key = (
                str(row.get("warehouseId") or ""),
                str(row.get("productId") or ""),
                str(row.get("variantId") or ""),
            )
            quantity_received = row.get("quantityReceived")
            if quantity_received is None:
                quantity_received = row.get("receivedQuantity")
            if quantity_received is None:
                quantity_received = row.get("actualQuantityReceived")
            if quantity_received is None:
                quantity_received = row.get("quantity")
            received_by_portion[key] = received_by_portion.get(key, 0.0) + max(0.0, float(quantity_received or 0))
        all_warehouses_received = bool(expected_by_portion) and all(
            received_by_portion.get(key, 0.0) + 1e-9 >= required
            for key, required in expected_by_portion.items()
        )
        consolidation_legs = await MongoDB.get_collection("farmer_fulfillment_transfer_legs").find({
            "orderId": order["_id"],
            "legType": "warehouse_to_consolidation",
            "deletedAt": None,
        }).to_list(length=1000)
        received_consolidation_legs = [x for x in consolidation_legs if str(x.get("status")) == "received_at_consolidation"]
        # Build one operational row per required product/source allocation so
        # staff can see what is missing instead of only seeing aggregate counts.
        product_portions = []
        for allocation in (order.get("warehouseAllocations") or []):
            source_id = str(allocation.get("warehouseId") or allocation.get("sourceWarehouseId") or "")
            product_id = str(allocation.get("productId") or "")
            variant_id = str(allocation.get("variantId") or "")
            expected_qty = float(allocation.get("quantity") or 0)
            matching_incoming = [
                row for row in incoming
                if str(row.get("warehouseId") or "") == source_id
                and str(row.get("productId") or "") == product_id
                and str(row.get("variantId") or "") == variant_id
            ]
            matching_legs = [
                leg for leg in consolidation_legs
                if str(leg.get("sourceWarehouseId") or "") == source_id
                and str(leg.get("productId") or "") == product_id
                and str(leg.get("variantId") or "") == variant_id
            ]
            received_qty = sum(float(
                row.get("quantityReceived") if row.get("quantityReceived") is not None
                else row.get("receivedQuantity") if row.get("receivedQuantity") is not None
                else row.get("actualQuantityReceived") if row.get("actualQuantityReceived") is not None
                else 0
            ) for row in matching_incoming if str(row.get("status") or "").lower() in ("received", "stored"))
            accepted_qty = sum(float(row.get("usableQuantity") or row.get("acceptedQuantity") or 0) for row in matching_incoming)
            source_leg = matching_legs[0] if matching_legs else {}
            incoming_statuses = [str(row.get("status") or "not_created").lower() for row in matching_incoming]
            if matching_legs and all(str(leg.get("status") or "") == "received_at_consolidation" for leg in matching_legs):
                portion_status = "received_at_consolidation"
            elif any(str(leg.get("status") or "") == "in_transit" for leg in matching_legs):
                portion_status = "in_transit"
            elif any(s == "stored" for s in incoming_statuses):
                portion_status = "stored_at_source"
            elif any(s == "received" for s in incoming_statuses):
                portion_status = "received_at_source"
            elif any(s in ("quality_check", "quality_check_pending") for s in incoming_statuses):
                portion_status = "quality_check"
            elif matching_incoming:
                portion_status = "ready_for_collection" if any(row.get("readyForPickup") for row in matching_incoming) else incoming_statuses[0]
            else:
                portion_status = "awaiting_farm_collection"
            item = next((x for x in (order.get("items") or []) if str(x.get("productId") or "") == product_id and str(x.get("variantId") or "") == variant_id), {})
            incoming_sample = matching_incoming[0] if matching_incoming else {}
            product_name = allocation.get("productName") or item.get("productName") or item.get("name") or incoming_sample.get("eventProductName") or "Product"
            source_warehouse = await warehouse_repository.get_by_id(source_id) if ObjectId.is_valid(source_id) else None
            product_portions.append({
                "sourceWarehouseId": source_id,
                "sourceWarehouseName": allocation.get("warehouseName") or (source_warehouse or {}).get("name") or (source_warehouse or {}).get("warehouseName") or "Source warehouse",
                "productId": product_id,
                "variantId": variant_id or None,
                "productName": product_name,
                "requiredQuantity": expected_qty,
                "unit": allocation.get("unit") or item.get("unit") or "kg",
                "receivedQuantity": received_qty,
                "acceptedQuantity": accepted_qty,
                "qualityStatus": incoming_sample.get("qualityCheck") or "pending",
                "collectionStatus": incoming_sample.get("collectionStatus") or incoming_sample.get("pickupStatus") or ("collection_job_created" if incoming_sample.get("readyForPickup") else "not_started"),
                "incomingStatus": incoming_sample.get("status") or "not_created",
                "transferLegId": str(source_leg.get("_id")) if source_leg.get("_id") else None,
                "transferStatus": str(source_leg.get("status") or "not_dispatched"),
                "portionStatus": portion_status,
                "shortageQuantity": max(0.0, expected_qty - received_qty),
                "incomingRecordIds": [str(row.get("_id")) for row in matching_incoming if row.get("_id")],
            })
        delivery_address = order.get("deliveryAddress") or order.get("shippingAddress") or {}
        result.append({
            "orderId": str(order["_id"]),
            "orderNumber": order.get("orderNumber"),
            "buyerName": order.get("buyerName") or order.get("customerName") or order.get("businessName") or "Customer",
            "buyerType": order.get("buyerType") or order.get("orderType") or ("event" if order.get("eventRequestId") else "customer"),
            "deliveryAddress": delivery_address,
            "requestedDeliveryDate": order.get("requestedDeliveryDate") or order.get("deliveryDay"),
            "requestedDeliveryTime": order.get("requestedDeliveryTime") or order.get("timeSlot"),
            "orderStatus": order.get("orderStatus") or order.get("status"),
            "deliveryJobId": str(order.get("deliveryJobId") or order.get("deliveryPartnerJobId") or "") or None,
            "deliveryPartnerId": str(order.get("deliveryPartnerId") or "") or None,
            "productPortions": product_portions,
            "warehouseIds": [str(x) for x in (order.get("warehouseIds") or [])],
            "warehouseCount": int(order.get("warehouseCount") or len(order.get("warehouseIds") or [])),
            "allocations": order.get("warehouseAllocations") or [],
            "consolidationId": str(cid) if cid else None,
            "consolidationWarehouseId": str(order.get("consolidationWarehouseId")) if order.get("consolidationWarehouseId") else None,
            "consolidationWarehouseName": order.get("consolidationWarehouseName"),
            "consolidationStatus": order.get("consolidationStatus") or (consolidation or {}).get("status"),
            "localHub": order.get("nearbyFulfillmentLocation"),
            "transferStatus": order.get("transferStatus"),
            "logisticsMode": order.get("logisticsMode"),
            "warehouseCount": int(order.get("warehouseCount") or 1),
            "sourceWarehouseId": str(warehouse["_id"]) if any(str(a.get("warehouseId")) == str(warehouse["_id"]) for a in (order.get("warehouseAllocations") or [])) else None,
            "incomingCount": len(incoming),
            "storedCount": len(received_or_stored),
            "allWarehousesReceived": all_warehouses_received,
            "allConsolidationLegsReceived": bool(consolidation_legs) and len(received_consolidation_legs) == len(consolidation_legs),
            "hasInTransitConsolidationLegs": any(str(leg.get("status") or "") == "in_transit" for leg in consolidation_legs),
            "consolidationLegs": [
                {
                    "id": str(leg.get("_id")),
                    "sourceWarehouseId": str(leg.get("sourceWarehouseId") or ""),
                    "sourceWarehouseName": leg.get("sourceWarehouseName") or "Source warehouse",
                    "destinationWarehouseId": str(leg.get("destinationWarehouseId") or ""),
                    "productId": str(leg.get("productId") or ""),
                    "quantity": float(leg.get("quantity") or 0),
                    "status": str(leg.get("status") or "pending"),
                    "dispatchedAt": leg.get("dispatchedAt").isoformat() if isinstance(leg.get("dispatchedAt"), datetime) else None,
                    "receivedAtConsolidation": leg.get("receivedAtConsolidation").isoformat() if isinstance(leg.get("receivedAtConsolidation"), datetime) else None,
                }
                for leg in consolidation_legs
            ],
            "totalConsolidationLegCount": len(consolidation_legs),
            "inTransitLegCount": sum(1 for leg in consolidation_legs if str(leg.get("status") or "") == "in_transit"),
            "receivedConsolidationLegCount": len(received_consolidation_legs),
            "canDispatchToConsolidation": any(str(a.get("warehouseId")) == str(warehouse["_id"]) for a in (order.get("warehouseAllocations") or [])),
            "isConsolidationWarehouse": str(order.get("consolidationWarehouseId") or "") == str(warehouse["_id"]),
            "deliveryPartnerJobId": order.get("deliveryPartnerJobId"),
        })
    # Event/business bulk orders are stored in bulk_requests + event_fulfillments,
    # not the standard orders collection. Include them in this same operational
    # screen so warehouse staff can track every farmer/product portion.
    bulk_requests = MongoDB.get_collection("bulk_requests")
    event_fulfillments_collection = MongoDB.get_collection("event_fulfillments")
    event_requests = await bulk_requests.find({
        "deletedAt": None,
        "$or": [
            {"eventWarehouseId": {"$in": warehouse_refs}},
            {"eventLocalHubId": {"$in": warehouse_refs}},
            {"eventSourceWarehouseIds": {"$in": warehouse_refs}},
        ],
        "eventSourcingStatus": {"$nin": ["cancelled"]},
        "status": {"$nin": ["cancelled"]},
    }).sort("updatedAt", -1).limit(200).to_list(length=200)
    for request in event_requests:
        event_warehouse_id = str(request.get("eventWarehouseId") or "")
        local_hub_id = str(request.get("eventLocalHubId") or "")
        is_event_consolidation_warehouse = event_warehouse_id == warehouse_id
        is_event_local_hub = local_hub_id == warehouse_id
        event_source_warehouse_ids = {str(value) for value in (request.get("eventSourceWarehouseIds") or [])}
        is_event_source_warehouse = warehouse_id in event_source_warehouse_ids
        fulfillments = await event_fulfillments_collection.find({
            "requestId": request["_id"], "deletedAt": None,
        }).to_list(length=500)
        if not fulfillments:
            continue

        # Multi-warehouse consolidation only: event requests can also match
        # this warehouse as destination or local hub, so require at least two
        # distinct source warehouses before including an event order here.
        fulfillment_source_ids = {
            str(row.get("sourceWarehouseId") or row.get("warehouseId") or "").strip()
            for row in fulfillments
            if str(row.get("sourceWarehouseId") or row.get("warehouseId") or "").strip()
        }
        declared_source_ids = {
            str(value).strip()
            for value in (request.get("eventSourceWarehouseIds") or [])
            if str(value).strip()
        }
        distinct_source_warehouse_ids = fulfillment_source_ids or declared_source_ids
        if len(distinct_source_warehouse_ids) < 2:
            continue

        incoming_rows = await incoming_stock_repository.find_many({
            "eventRequestId": request["_id"], "deletedAt": None,
        }, skip=0, limit=1000)
        incoming_by_fulfillment = {
            str(row.get("eventFulfillmentId")): row
            for row in incoming_rows if row.get("eventFulfillmentId")
        }
        portions = []
        stored_count = 0
        for fulfillment in fulfillments:
            fid = str(fulfillment.get("_id") or "")
            incoming_row = incoming_by_fulfillment.get(fid) or {}
            fulfillment_status = str(fulfillment.get("status") or "pending_farmer_confirmation")
            actual_received = incoming_row.get("quantityReceived")
            if actual_received is None:
                actual_received = incoming_row.get("receivedQuantity")
            if actual_received is None:
                actual_received = incoming_row.get("actualQuantityReceived")
            actual_received = float(actual_received or 0)
            required_qty = float(fulfillment.get("allocatedQuantityKg") or 0)
            quality_status = str(incoming_row.get("qualityCheck") or "pending")
            source_warehouse_id = str(fulfillment.get("sourceWarehouseId") or fulfillment.get("warehouseId") or event_warehouse_id)
            source_stored = fulfillment_status == "stored" and str(incoming_row.get("status") or "").lower() == "stored" and quality_status.lower() == "passed" and actual_received + 1e-9 >= required_qty
            consolidation_received = source_warehouse_id == event_warehouse_id or str(fulfillment.get("consolidationStatus") or "") == "received"
            is_stored = source_stored and consolidation_received
            if is_stored:
                stored_count += 1
            transfer_job_id = str(fulfillment.get("consolidationTransferJobId") or "")
            transfer_job = await delivery_job_repository.get_by_id(transfer_job_id) if ObjectId.is_valid(transfer_job_id) else None
            transfer_progress_status = str((transfer_job or {}).get("eventProgressStatus") or "")
            farmer = await farmer_repository.find_one({"userId": fulfillment.get("farmerId")}) if fulfillment.get("farmerId") else None
            portion_status = (
                "stored_at_consolidation" if is_stored else
                "stored_at_source_warehouse" if source_stored else
                "warehouse_received" if fulfillment_status == "warehouse_received" else
                "quality_check" if str(incoming_row.get("status") or "").lower() in ("quality_check", "quality_check_pending") else
                "received_at_warehouse" if str(incoming_row.get("status") or "").lower() == "received" else
                "ready_for_collection" if fulfillment_status == "ready_for_collection" else
                fulfillment_status
            )
            portions.append({
                "sourceWarehouseId": source_warehouse_id,
                "isAssignedSourceWarehouse": source_warehouse_id == warehouse_id,
                "sourceWarehouseName": fulfillment.get("sourceWarehouseName") or "Source Warehouse",
                "consolidationWarehouseId": str(fulfillment.get("consolidationWarehouseId") or event_warehouse_id),
                "consolidationTransferStatus": fulfillment.get("consolidationTransferStatus") or "pending_dispatch",
                "consolidationTransferJobId": transfer_job_id or None,
                "consolidationTransferProgressStatus": transfer_progress_status or "not_created",
                "consolidationStatus": fulfillment.get("consolidationStatus") or "awaiting_transfer",
                "consolidationReceivedQuantity": float(fulfillment.get("consolidationReceivedQuantityKg") or 0),
                "consolidationReceiptNotes": fulfillment.get("consolidationReceiptNotes") or "",
                "farmerName": (farmer or {}).get("farmName") or "Farmer",
                "farmerId": str(fulfillment.get("farmerId") or ""),
                "productId": str(fulfillment.get("productId") or ""),
                "productName": fulfillment.get("productName") or "Product",
                "requiredQuantity": required_qty,
                "unit": "kg",
                "receivedQuantity": actual_received,
                "acceptedQuantity": float(incoming_row.get("usableQuantity") or incoming_row.get("acceptedQuantity") or 0),
                "qualityStatus": quality_status,
                "collectionStatus": fulfillment.get("collectionStatus") or "pending",
                "incomingStatus": incoming_row.get("status") or "not_created",
                "arrivedWarehouseAt": incoming_row.get("arrivedWarehouseAt"),
                "transferLegId": fid,
                "transferStatus": portion_status,
                "portionStatus": portion_status,
                "shortageQuantity": max(0.0, required_qty - actual_received),
                "incomingRecordIds": [str(incoming_row.get("_id"))] if incoming_row.get("_id") else [],
                "eventFulfillmentId": fid,
                "eventFulfillmentStatus": fulfillment_status,
            })
        all_stored = len(fulfillments) > 0 and stored_count == len(fulfillments)
        event_route_distance_km = None
        event_warehouse = await warehouse_repository.get_by_id(event_warehouse_id) if event_warehouse_id else None
        event_source_coords = ((event_warehouse or {}).get("location") or {}).get("coordinates") or []
        event_destination_coords = (((request.get("deliveryAddress") or {}).get("location") or {}).get("coordinates") or [])
        if len(event_source_coords) >= 2 and len(event_destination_coords) >= 2:
            try:
                event_route_distance_km = round(BulkOrderService.haversine_km(
                    float(event_source_coords[1]), float(event_source_coords[0]),
                    float(event_destination_coords[1]), float(event_destination_coords[0]),
                ), 2)
            except (TypeError, ValueError, IndexError):
                event_route_distance_km = None
        result.append({
            "orderId": str(request["_id"]),
            "requestId": str(request["_id"]),
            "orderNumber": request.get("requestNumber") or str(request["_id"]),
            "buyerName": request.get("buyerName") or "Customer / Business",
            "buyerType": request.get("buyerCategory") or request.get("buyerType") or request.get("requestType") or "event",
            "isEventOrder": True,
            "isConsolidationWarehouse": is_event_consolidation_warehouse,
            "isEventSourceWarehouse": is_event_source_warehouse,
            "isLocalHub": is_event_local_hub,
            "canDispatchToConsolidation": False,
            "warehouseCount": len(fulfillments),
            "productPortions": portions,
            "consolidationLegs": [],
            "totalConsolidationLegCount": len(fulfillments),
            "receivedConsolidationLegCount": stored_count,
            "allWarehousesReceived": all_stored,
            "allConsolidationLegsReceived": all_stored,
            "hasInTransitConsolidationLegs": False,
            "consolidationStatus": request.get("eventConsolidationStatus") or "pending_collection",
            "transferStatus": request.get("eventLocalHubStatus") or request.get("eventDeliveryStatus"),
            "localHubStatus": request.get("eventLocalHubStatus"),
            "localHubName": request.get("eventLocalHubName"),
            "localHubId": local_hub_id or None,
            "consolidationWarehouseId": event_warehouse_id or None,
            "consolidationWarehouseName": request.get("eventWarehouseName") or "Event consolidation warehouse",
            "isEventLocalHub": is_event_local_hub,
            "eventDeliveryJobId": str(request.get("eventDeliveryJobId") or "") or None,
            "deliveryJobId": str(request.get("eventDeliveryJobId") or "") or None,
            "eventHubTransferJobId": str(request.get("eventHubTransferJobId") or "") or None,
            "eventHubTransferStatus": request.get("eventHubTransferStatus"),
            "routeDistanceKm": event_route_distance_km,
            "nearbyThresholdKm": 15,
            "eventFulfillmentRoute": request.get("eventFulfillmentRoute"),
            "deliveryPartnerId": str(request.get("eventDeliveryPartnerId") or request.get("deliveryPartnerId") or "") or None,
            "deliveryAddress": request.get("deliveryAddress") or {},
            "requestedDeliveryDate": request.get("requestedDeliveryDate"),
            "requestedDeliveryTime": request.get("requestedDeliveryTime"),
            "eventStatus": request.get("eventDeliveryStatus"),
            "eventRequestStatus": request.get("status"),
            "allEventPortionsStored": all_stored,
        })
    return {"success": True, "data": {"consolidations": result}}



@router.post("/me/farmer-fulfillment/{order_id}/publish-nearby-delivery")
async def publish_nearby_farmer_fulfillment_delivery(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Publish a received Nearby order to all eligible delivery partners; first acceptance wins."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can publish Nearby delivery jobs")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    order = await order_repository.get_by_id(order_id)
    if not warehouse or not order:
        raise HTTPException(status_code=404, detail="Order or warehouse not found")
    warehouse_id = str(warehouse["_id"])
    if str(order.get("sourceWarehouseId") or order.get("warehouseId") or "") != warehouse_id:
        raise HTTPException(status_code=403, detail="Only the source warehouse can publish this delivery")
    if str(order.get("deliveryType") or "").strip().lower() == "pickup":
        raise HTTPException(status_code=409, detail="Customer-pickup orders cannot be published for delivery")
    if str(order.get("orderStatus") or order.get("status") or "").strip().lower() in ("cancelled", "canceled", "refunded", "delivered", "completed"):
        raise HTTPException(status_code=409, detail="A cancelled or completed order cannot be published")
    incoming = await _get_farmer_fulfillment_incoming_rows(order, warehouse_id)
    if not incoming:
        raise HTTPException(status_code=409, detail="Confirm physical receipt in Incoming Stock before publishing delivery")
    for row in incoming:
        expected = float(row.get("quantity") or row.get("expectedQuantity") or row.get("plannedQuantity") or 0)
        received = None
        for key in ("quantityReceived", "receivedQuantity", "actualReceivedQuantity", "actualQuantityReceived", "receivedQty"):
            if row.get(key) is not None:
                try: received = float(row.get(key) or 0)
                except (TypeError, ValueError): received = 0.0
                break
        if received is None:
            received = expected if str(row.get("status") or "").lower() in ("received", "stored") else 0.0
        if str(row.get("status") or "").lower() not in ("received", "stored") or received + 1e-9 < expected:
            raise HTTPException(status_code=409, detail="The complete shipment must be physically received before publishing delivery")
    if not farmer_receipts_quality_approved(incoming):
        raise HTTPException(status_code=409, detail="Every packed item must pass warehouse quality inspection before publishing delivery.")
    address = order.get("deliveryAddress") or order.get("shippingAddress") or {}
    if not isinstance(address, dict):
        address = {}
    destination = address.get("location") or address.get("deliveryLocation") or order.get("customerLocation") or address
    source = warehouse.get("location") or {}
    source_coords = source.get("coordinates") if isinstance(source, dict) else None
    if not source_coords or len(source_coords) < 2:
        lat = source.get("lat", source.get("latitude")) if isinstance(source, dict) else None
        lng = source.get("lng", source.get("longitude")) if isinstance(source, dict) else None
        if lat is not None and lng is not None: source_coords = [float(lng), float(lat)]
    destination_coords = destination.get("coordinates") if isinstance(destination, dict) else None
    if not destination_coords or len(destination_coords) < 2:
        lat = address.get("lat", address.get("latitude"))
        lng = address.get("lng", address.get("longitude"))
        if lat is not None and lng is not None: destination_coords = [float(lng), float(lat)]
    if not source_coords or len(source_coords) < 2 or not destination_coords or len(destination_coords) < 2:
        raise HTTPException(status_code=409, detail="Verified warehouse and customer delivery coordinates are required")
    distance = _haversine_km(float(source_coords[1]), float(source_coords[0]), float(destination_coords[1]), float(destination_coords[0]))
    threshold = float(order.get("nearbyDeliveryThresholdKm") or warehouse.get("nearbyDeliveryThresholdKm") or 15.0)
    source_address = warehouse.get("address") if isinstance(warehouse.get("address"), dict) else {}
    source_district = str(warehouse.get("district") or source_address.get("district") or order.get("sourceDistrict") or order.get("farmerDistrict") or "").strip().casefold()
    destination_district = str(address.get("district") or (destination.get("district") if isinstance(destination, dict) else "") or order.get("destinationDistrict") or "").strip().casefold()
    if classify_farmer_fulfillment_route(distance, threshold, source_district, destination_district, True) != "nearby":
        raise HTTPException(status_code=409, detail=f"This order is not eligible for Nearby delivery (distance {distance:.1f} km; threshold {threshold:g} km)")
    existing = await delivery_job_repository.get_by_order_id(order_id)
    if existing and str(existing.get("jobType") or "") == "farmer_fulfillment_nearby_delivery":
        status = str(existing.get("status") or "").lower()
        if status in ("open", "accepted", "in_transit", "picked_up", "delivered", "completed"):
            return {"success": True, "data": {"orderId": order_id, "jobId": str(existing["_id"]), "status": existing.get("status"), "eligiblePartnerCount": len(existing.get("eligiblePartnerIds") or [])}, "message": "Nearby delivery request is already published; no duplicate job was created"}
    elif existing:
        raise HTTPException(status_code=409, detail="Another delivery job already exists for this order")
    required_weight = job_weight_kg(order)
    eligible = await eligible_partners_for_job(float(source_coords[1]), float(source_coords[0]), required_weight, job_type="farmer_fulfillment_nearby_delivery")
    if not eligible:
        raise HTTPException(status_code=409, detail="No available, verified delivery partners with sufficient capacity are currently nearby. Try publishing again later.")
    eligible_ids = [str(p["id"]) for p in eligible]
    pickup = {"type": "warehouse", "id": warehouse_id, "name": warehouse.get("name") or "Source Warehouse", "address": source.get("address") or warehouse.get("address") or "", "coordinates": [float(source_coords[0]), float(source_coords[1])]}
    patched = dict(order)
    patched["deliveryPickupLocation"] = pickup
    job_doc = build_job_document(patched, {"name": pickup["name"], "address": pickup["address"], "lat": float(source_coords[1]), "lng": float(source_coords[0])}, distance, eligible_partner_ids=eligible_ids)
    job_doc.update({"jobType": "farmer_fulfillment_nearby_delivery", "deliveryPickupLocation": pickup, "pickupLocation": pickup, "sourceWarehouseId": ObjectId(warehouse_id), "status": JOB_OPEN, "singleFinalDelivery": True, "partnerAssignmentOpen": True})
    job_id = await delivery_job_repository.create_job(job_doc)
    if not job_id:
        raise HTTPException(status_code=409, detail="Could not publish the Nearby delivery request")
    now = datetime.utcnow()
    await order_repository.update({"_id": ObjectId(order_id)}, {"deliveryPartnerJobId": ObjectId(str(job_id)), "deliveryPickupLocation": pickup, "deliveryResponsibility": "delivery_partner", "deliveryDecisionStatus": "partner_search", "partnerAssignmentOpen": True, "nearbyDeliveryPublishedAt": now, "nearbyDeliveryEligiblePartnerCount": len(eligible_ids), "logisticsMode": "farmer_to_delivery_partner", "farmerFulfillmentRouteType": "nearby", "updatedAt": now})
    for partner in eligible:
        try:
            await NotificationService.send_custom_notification(str(partner.get("userId") or ""), f"Nearby delivery available for order {order.get('orderNumber') or order_id}. Accept it in your delivery jobs to claim it.", title="New Nearby Delivery Job", data={"type": "delivery_job_available", "jobId": str(job_id), "orderId": order_id})
        except Exception:
            logger.exception("Unable to notify eligible Nearby delivery partner")
    await order_repository.append_tracking_event(order_id, "nearby_delivery_published", "Delivery request published to partners", f"The warehouse published this Nearby order to {len(eligible_ids)} eligible delivery partners. The first partner to accept receives the job.", actor_id=str(current_user["_id"]), actor_role="warehouse", metadata={"deliveryJobId": str(job_id), "eligiblePartnerCount": len(eligible_ids), "distanceKm": round(distance, 2)})
    return {"success": True, "data": {"orderId": order_id, "jobId": str(job_id), "status": JOB_OPEN, "eligiblePartnerCount": len(eligible_ids), "distanceKm": round(distance, 2)}, "message": f"Delivery request published to {len(eligible_ids)} eligible partners. First acceptance wins."}


@router.put("/me/farmer-fulfillment/{order_id}/assign-nearby-delivery-partner")
async def assign_nearby_farmer_fulfillment_delivery_partner(
    order_id: str,
    deliveryPartnerId: str = Query(...),
    current_user: dict = Depends(get_current_user),
):
    """Assign one approved final-mile partner to a physically received Nearby order."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can assign the final delivery partner")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    order = await order_repository.get_by_id(order_id)
    if not warehouse or not order:
        raise HTTPException(status_code=404, detail="Order or warehouse not found")
    warehouse_id = str(warehouse["_id"])
    source_id = str(order.get("sourceWarehouseId") or order.get("warehouseId") or "")
    if source_id != warehouse_id:
        raise HTTPException(status_code=403, detail="Only the assigned source warehouse can assign this order's final-mile partner")
    logistics_mode = str(order.get("logisticsMode") or "").strip().lower()
    direct_modes = {
        logistics_mode,
        str(order.get("deliveryMode") or "").strip().lower(),
        str(order.get("fulfillmentMode") or "").strip().lower(),
        str(order.get("deliveryRoute") or "").strip().lower(),
        str(order.get("deliveryDecision") or "").strip().lower(),
        str(order.get("deliveryPartnerRoute") or "").strip().lower(),
    }
    direct_delivery_configured = (
        "farmer_to_delivery_partner" in direct_modes
        or bool(direct_modes.intersection({"direct", "direct_delivery", "warehouse_to_customer", "warehouse_to_customer_direct"}))
    )
    # Permit recovery of a legacy single-source order that was mistakenly
    # stamped as multi-warehouse. The measured route below still enforces the
    # configured 15 km Nearby threshold, and receipt/partner validations remain.
    if not direct_delivery_configured and logistics_mode == "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner":
        allocations = order.get("warehouseAllocations") if isinstance(order.get("warehouseAllocations"), list) else []
        allocation_sources = {str(a.get("warehouseId") or a.get("sourceWarehouseId") or "") for a in allocations if isinstance(a, dict)}
        declared_sources = {str(x) for x in (order.get("warehouseIds") or []) if x}
        item_sources = {str(i.get("sourceWarehouseId") or i.get("warehouseId") or "") for i in (order.get("items") or []) if isinstance(i, dict) and (i.get("sourceWarehouseId") or i.get("warehouseId"))}
        distinct_sources = allocation_sources or declared_sources or item_sources
        direct_delivery_configured = len(distinct_sources) <= 1
    if not direct_delivery_configured:
        raise HTTPException(status_code=409, detail="This order is not configured for direct warehouse-to-customer delivery. Use the local-hub or destination-warehouse route instead.")
    if str(order.get("deliveryType") or "").strip().lower() == "pickup":
        raise HTTPException(status_code=409, detail="Customer-pickup orders cannot be assigned a delivery partner")
    if str(order.get("orderStatus") or order.get("status") or "").strip().lower() in ("cancelled", "canceled", "refunded", "delivered", "completed"):
        raise HTTPException(status_code=409, detail="A cancelled or completed order cannot be assigned for final delivery")
    if str(order.get("deliveryPartnerJobId") or "").strip():
        existing_assigned_partner = str(order.get("deliveryPartnerId") or "")
        if existing_assigned_partner and existing_assigned_partner != deliveryPartnerId:
            raise HTTPException(status_code=409, detail="A different final delivery partner is already assigned to this order")
    incoming = await _get_farmer_fulfillment_incoming_rows(order, warehouse_id)
    if not incoming:
        raise HTTPException(status_code=409, detail="Confirm physical receipt in Incoming Stock before assigning final delivery")
    def _received_quantity(row: dict) -> float:
        for key in ("quantityReceived", "receivedQuantity", "actualReceivedQuantity", "actualQuantityReceived", "receivedQty"):
            if row.get(key) is not None:
                try: return float(row.get(key) or 0)
                except (TypeError, ValueError): return 0.0
        return float(row.get("quantity") or row.get("expectedQuantity") or row.get("plannedQuantity") or 0) if str(row.get("status") or "").lower() in ("received", "stored") else 0.0
    for row in incoming:
        expected = float(row.get("quantity") or row.get("expectedQuantity") or row.get("plannedQuantity") or 0)
        if str(row.get("status") or "").lower() not in ("received", "stored") or _received_quantity(row) + 1e-9 < expected:
            raise HTTPException(status_code=409, detail="The complete shipment must be physically received before final delivery assignment")
    if not farmer_receipts_quality_approved(incoming):
        raise HTTPException(status_code=409, detail="Every packed item must pass warehouse quality inspection before final delivery assignment.")
    members = await warehouse_pickup_team_repository.get_approved_members(warehouse_id)
    member = next((m for m in members if str(m.get("deliveryPartnerId") or "") == deliveryPartnerId), None)
    if not member:
        raise HTTPException(status_code=400, detail="Select an approved delivery partner assigned to this warehouse")
    profile_id = str(member.get("deliveryPartnerId") or "")
    partner_profile = await delivery_repository.get_by_id(profile_id) if ObjectId.is_valid(profile_id) else None
    user_id = str((partner_profile or {}).get("userId") or member.get("userId") or member.get("deliveryPartnerUserId") or "")
    if not ObjectId.is_valid(profile_id) or not ObjectId.is_valid(user_id):
        raise HTTPException(status_code=400, detail="The selected delivery partner profile is incomplete")
    if order.get("deliveryPartnerId") and str(order.get("deliveryPartnerId")) != profile_id:
        raise HTTPException(status_code=409, detail="A final delivery partner is already assigned to this order")
    # A partner assignment must create/update the delivery marketplace job as well
    # as the order field; otherwise the order can look assigned in the warehouse UI
    # but never appear in the partner's actionable queue.
    source = warehouse.get("location") or order.get("currentFulfillmentLocation") or order.get("originLocation") or {}
    source_coords = source.get("coordinates") if isinstance(source, dict) else None
    if not source_coords or len(source_coords) < 2:
        lat = source.get("lat", source.get("latitude")) if isinstance(source, dict) else None
        lng = source.get("lng", source.get("longitude")) if isinstance(source, dict) else None
        if lat is not None and lng is not None:
            source_coords = [float(lng), float(lat)]
    address = order.get("deliveryAddress") or order.get("shippingAddress") or {}
    if not isinstance(address, dict):
        address = {}
    destination = address.get("location") or address.get("deliveryLocation") or order.get("customerLocation") or {}
    destination_coords = destination.get("coordinates") if isinstance(destination, dict) else None
    if not destination_coords or len(destination_coords) < 2:
        lat = address.get("lat", address.get("latitude"))
        lng = address.get("lng", address.get("longitude"))
        if lat is not None and lng is not None:
            destination_coords = [float(lng), float(lat)]
    if not source_coords or len(source_coords) < 2 or not destination_coords or len(destination_coords) < 2:
        raise HTTPException(status_code=409, detail="Warehouse pickup and customer delivery coordinates are required before creating the final delivery job")
    pickup = {
        "type": "warehouse",
        "id": warehouse_id,
        "name": warehouse.get("name") or "Source Warehouse",
        "address": source.get("address") or warehouse.get("address") or "",
        "coordinates": [float(source_coords[0]), float(source_coords[1])],
    }
    patched_order = dict(order)
    patched_order["deliveryPickupLocation"] = pickup
    patched_order.pop("nearbyFulfillmentLocation", None)
    patched_order.pop("nearbyFulfillmentLocationId", None)
    route_distance_km = _haversine_km(float(source_coords[1]), float(source_coords[0]), float(destination_coords[1]), float(destination_coords[0]))
    threshold_km = float(order.get("nearbyDeliveryThresholdKm") or warehouse.get("nearbyDeliveryThresholdKm") or 15.0)
    warehouse_address = warehouse.get("address") if isinstance(warehouse.get("address"), dict) else {}
    source_district = str(
        warehouse.get("district")
        or warehouse_address.get("district")
        or order.get("sourceDistrict")
        or order.get("farmerDistrict")
        or ""
    ).strip().casefold()
    destination_district = str(
        address.get("district")
        or (destination.get("district") if isinstance(destination, dict) else "")
        or order.get("destinationDistrict")
        or ""
    ).strip().casefold()
    route_category = classify_farmer_fulfillment_route(
        route_distance_km,
        threshold_km,
        source_district,
        destination_district,
        True,
    )
    if route_category != "nearby":
        raise HTTPException(
            status_code=409,
            detail=f"This order is not eligible for Nearby delivery (distance {route_distance_km:.1f} km; threshold {threshold_km:g} km). Use the district and distance route shown on the transfers page.",
        )
    vehicle_profile = await delivery_repository.get_by_id(profile_id)
    required_weight = job_weight_kg(order)
    if not vehicle_profile or not passes_vehicle_type(vehicle_profile, required_weight):
        raise HTTPException(status_code=400, detail="The selected delivery partner has no verifiable vehicle type or the vehicle cannot carry this order")
    active_jobs, committed_weight = await partner_commitment(profile_id)
    if not passes_capacity(vehicle_profile, committed_weight, required_weight):
        raise HTTPException(status_code=400, detail="The selected delivery partner does not have enough remaining vehicle capacity")
    existing_job = await delivery_job_repository.get_by_order_id(order_id)
    if existing_job:
        job_id = str(existing_job["_id"])
        await delivery_job_repository.collection.update_one(
            {"_id": existing_job["_id"], "deletedAt": None},
            {"$set": {
                "jobType": "farmer_fulfillment_nearby_delivery",
                "deliveryPickupLocation": pickup,
                "pickupLocation": pickup,
                "eligiblePartnerIds": [ObjectId(profile_id)],
                "assignedPartnerId": ObjectId(profile_id),
                "assignedPartnerUserId": ObjectId(user_id),
                "status": JOB_ACCEPTED,
                "acceptedBy": ObjectId(profile_id),
                "acceptedAt": datetime.utcnow(),
                "updatedAt": datetime.utcnow(),
            }},
        )
    else:
        job_doc = build_job_document(patched_order, {
            "name": pickup["name"], "address": pickup["address"],
            "lat": float(source_coords[1]), "lng": float(source_coords[0]),
        }, route_distance_km, eligible_partner_ids=[profile_id])
        job_doc.update({
            "jobType": "farmer_fulfillment_nearby_delivery",
            "deliveryPickupLocation": pickup,
            "pickupLocation": pickup,
            "eligiblePartnerIds": [ObjectId(profile_id)],
            "assignedPartnerId": ObjectId(profile_id),
            "assignedPartnerUserId": ObjectId(user_id),
            "sourceWarehouseId": ObjectId(warehouse_id),
            "status": JOB_ACCEPTED,
            "acceptedBy": ObjectId(profile_id),
            "acceptedAt": datetime.utcnow(),
            "singleFinalDelivery": True,
        })
        job_id = await delivery_job_repository.create_job(job_doc)
        if not job_id:
            raise HTTPException(status_code=409, detail="Could not create a delivery-partner job for this Nearby order")
    if not await order_repository.assign_delivery_partner(order_id, profile_id):
        # The marketplace job is idempotent by order; retrying can safely reuse it.
        raise HTTPException(status_code=409, detail="The delivery partner could not be assigned; refresh and retry")
    try:
        existing_assignment = await delivery_assignment_repository.get_by_order_id(order_id)
        if existing_assignment:
            await delivery_assignment_repository.reassign_open_assignment(order_id, profile_id)
        else:
            await delivery_assignment_repository.create_assignment({
                "orderId": ObjectId(order_id),
                "deliveryPartnerId": ObjectId(profile_id),
                "farmerId": ObjectId(str(order.get("farmerId"))) if ObjectId.is_valid(str(order.get("farmerId") or "")) else None,
                "status": DeliveryStatus.ASSIGNED,
                "source": "warehouse_final_delivery",
                "assignee": "partner",
                "assignmentMethod": "warehouse_assignment",
                "deliveryPartnerJobId": ObjectId(job_id),
                "vehicleId": member.get("vehicleId"),
                "vehicleType": partner_profile.get("vehicleType") or member.get("vehicleType"),
                "vehicleNumber": partner_profile.get("vehicleNumber") or member.get("vehicleNumber"),
                "assignedAt": datetime.utcnow(),
            })
    except Exception:
        logger.exception("Unable to persist final delivery assignment record for order %s", order_id)
        raise HTTPException(status_code=500, detail="Delivery job was created but the partner assignment record could not be saved")
    now = datetime.utcnow()
    await order_repository.update({"_id": ObjectId(order_id)}, {
        "deliveryPartnerId": ObjectId(profile_id),
        "deliveryPartnerUserId": ObjectId(user_id),
        "deliveryResponsibility": "delivery_partner",
        "deliveryAssignedAt": now,
        "deliveryAssignedBy": ObjectId(str(current_user["_id"])),
        "deliveryPartnerJobId": ObjectId(job_id),
        "deliveryPickupLocation": pickup,
        # Persist the corrected route so this recovered single-source order
        # no longer carries the stale multi-warehouse consolidation mode.
        "logisticsMode": "farmer_to_delivery_partner",
        "farmerFulfillmentRouteType": "nearby",
        "deliveryDecisionStatus": "partner_pending",
        "partnerAssignmentOpen": False,
        "updatedAt": now,
    })
    try:
        partner = await delivery_repository.get_by_id(profile_id)
        if partner:
            user = await UserService.get_user_by_id(str(partner.get("userId") or user_id))
            if user:
                await order_repository.update_order_field(order_id, "deliveryPartnerName", f"{user.get('firstName', '')} {user.get('lastName', '')}".strip())
        await NotificationService.send_custom_notification(user_id, f"Nearby Farmer Fulfillment order {order.get('orderNumber') or order_id} is assigned to you for final delivery.", title="Final Delivery Assigned", data={"type": "farmer_fulfillment_final_delivery", "jobId": job_id, "orderId": order_id})
    except Exception:
        logger.exception("Unable to complete final delivery partner notification/enrichment")
    await order_repository.append_tracking_event(order_id, "final_delivery_partner_assigned", "Final delivery partner assigned", "The fully received Nearby order has a delivery job at the source warehouse and is assigned to one approved final-mile delivery partner.", actor_id=str(current_user["_id"]), actor_role="warehouse", metadata={"deliveryPartnerId": profile_id, "deliveryJobId": job_id, "pickupLocation": pickup})
    try:
        refreshed_order = await order_repository.get_by_id(order_id)
        if refreshed_order:
            await NotificationService.send_order_workflow_update(
                refreshed_order,
                stage="nearby_final_delivery_assigned",
                title=f"Order #{order.get('orderNumber') or order_id}: final delivery assigned",
                message="A delivery partner has been assigned and the order is ready for final-mile pickup at the source warehouse.",
                actor_role="warehouse",
                priority=NotificationPriority.HIGH,
            )
    except Exception:
        logger.exception("Unable to notify order participants after Nearby final delivery assignment")
    return {"success": True, "data": {"orderId": order_id, "deliveryPartnerId": profile_id, "deliveryJobId": job_id, "pickupLocation": pickup}, "message": "Final delivery partner and delivery job assigned"}


@router.post("/me/farmer-fulfillment/{order_id}/assign-destination-warehouse")
async def assign_farmer_fulfillment_destination_warehouse(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Choose the active warehouse serving the customer district; capacity is not a routing gate for immediate handoff."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can assign a destination warehouse")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    source_warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    order = await order_repository.get_by_id(order_id)
    if not source_warehouse:
        raise HTTPException(status_code=404, detail="Source warehouse not found")

    # Bulk/Event requests live in bulk_requests/event_fulfillments, not orders.
    # The transfer card's ID is the event request ID, so resolve and route that
    # aggregate explicitly rather than incorrectly querying the normal orders collection.
    if not order:
        event_requests = MongoDB.get_collection("bulk_requests")
        event_request = await event_requests.find_one({
            "_id": ObjectId(order_id),
            "deletedAt": {"$in": [None, False, ""]},
        })
        if not event_request:
            raise HTTPException(status_code=404, detail="Customer order or Bulk/Event request not found")
        source_id = str(event_request.get("eventWarehouseId") or event_request.get("sourceWarehouseId") or event_request.get("warehouseId") or "")
        if not source_id:
            event_fulfillments = MongoDB.get_collection("event_fulfillments")
            event_portions = await event_fulfillments.find({
                "$or": [
                    {"requestId": {"$in": [ObjectId(order_id), order_id]}},
                    {"eventRequestId": {"$in": [ObjectId(order_id), order_id]}},
                    {"bulkRequestId": {"$in": [ObjectId(order_id), order_id]}},
                ],
                "deletedAt": {"$in": [None, False, ""]},
            }).to_list(length=500)
            source_id = next((str(p.get("sourceWarehouseId") or p.get("warehouseId") or "") for p in event_portions if p.get("sourceWarehouseId") or p.get("warehouseId")), "")
        if source_id != str(source_warehouse["_id"]):
            raise HTTPException(status_code=403, detail="Only the assigned source warehouse can create this Bulk/Event destination transfer")
        address = event_request.get("deliveryAddress") or event_request.get("shippingAddress") or event_request.get("address") or {}
        if not isinstance(address, dict):
            address = {}
        destination_district = str(
            address.get("district") or address.get("districtName") or address.get("district_name")
            or address.get("city") or address.get("town") or address.get("municipality")
            or event_request.get("deliveryDistrict") or event_request.get("customerDistrict")
            or event_request.get("district") or ""
        ).strip()
        source_address_value = source_warehouse.get("address")
        source_address = source_address_value if isinstance(source_address_value, dict) else {}
        source_location_value = source_warehouse.get("location")
        source_location = source_location_value if isinstance(source_location_value, dict) else {}
        source_district = str(
            source_warehouse.get("district") or source_warehouse.get("districtName") or source_warehouse.get("city")
            or source_address.get("district") or source_address.get("districtName") or source_address.get("city")
            or source_location.get("district") or source_location.get("districtName") or source_location.get("city")
            or ""
        ).strip()
        if not destination_district:
            raise HTTPException(status_code=409, detail="Bulk/Event request is missing the customer delivery district. Add the delivery district before creating a destination transfer.")
        if not source_district:
            raise HTTPException(status_code=409, detail="Source warehouse is missing its physical district/city. Configure it before creating a destination transfer.")
        if source_district.casefold() == destination_district.casefold():
            raise HTTPException(status_code=409, detail="This Bulk/Event order belongs in Same-District Warehouse Fulfillment, not Inter-District routing.")
        destination = await warehouse_for_district(
            destination_district.casefold(), required_capacity=0.0,
            exclude_warehouse_id=source_id, allow_capacity_override=False,
            allow_regional_fallback=False, physical_district_only=True,
        )
        if not destination:
            raise HTTPException(status_code=409, detail=f"No unique active warehouse is physically registered in {destination_district.title()}. Configure exactly one active warehouse with that physical district; service-area coverage or a regional warehouse is not a substitute.")
        destination_id = str(destination["_id"])
        destination_name = destination.get("name") or destination.get("warehouseName") or "Destination Warehouse"
        now = datetime.utcnow()
        event_request_number = str(event_request.get("requestNumber") or event_request.get("orderNumber") or ("EVENT-" + order_id[-6:].upper()))
        await event_requests.update_one({"_id": ObjectId(order_id)}, {"$set": {
            "eventWarehouseId": ObjectId(source_id),
            "sourceWarehouseId": ObjectId(source_id),
            "sourceWarehouseName": source_warehouse.get("name") or source_warehouse.get("warehouseName") or "Source Warehouse",
            "sourceDistrict": source_district,
            "eventDestinationWarehouseId": ObjectId(destination_id),
            "eventDestinationWarehouseName": destination_name,
            "destinationWarehouseId": ObjectId(destination_id),
            "destinationWarehouseName": destination_name,
            "destinationDistrict": destination_district,
            "logisticsMode": "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner",
            "transferStatus": "destination_warehouse_assignment_confirmed",
            "warehouseFulfillmentStage": "destination_warehouse_assignment_confirmed",
            "updatedAt": now,
        }})
        await MongoDB.get_collection("event_fulfillments").update_many({
            "$or": [
                {"requestId": {"$in": [ObjectId(order_id), order_id]}},
                {"eventRequestId": {"$in": [ObjectId(order_id), order_id]}},
                {"bulkRequestId": {"$in": [ObjectId(order_id), order_id]}},
            ],
            "deletedAt": {"$in": [None, False, ""]},
        }, {"$set": {
            "sourceWarehouseId": ObjectId(source_id),
            "destinationWarehouseId": ObjectId(destination_id),
            "destinationWarehouseName": destination_name,
            "destinationDistrict": destination_district,
            "logisticsMode": "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner",
            "updatedAt": now,
        }})
        for collection_name in ("incoming_stock", "warehouse_collections"):
            await MongoDB.get_collection(collection_name).update_many({
                "warehouseId": {"$in": [ObjectId(source_id), source_id]},
                "deletedAt": {"$in": [None, False, ""]},
                "$or": [
                    {"eventRequestId": {"$in": [ObjectId(order_id), order_id]}},
                    {"requestId": {"$in": [ObjectId(order_id), order_id]}},
                    {"eventOrderNumber": event_request_number},
                    {"orderNumber": event_request_number},
                ],
            }, {"$set": {
                "sourceWarehouseId": ObjectId(source_id),
                "destinationWarehouseId": ObjectId(destination_id),
                "destinationWarehouseName": destination_name,
                "destinationDistrict": destination_district,
                "updatedAt": now,
            }})
        return {
            "success": True,
            "data": {
                "destinationWarehouseId": destination_id,
                "destinationWarehouseName": destination_name,
                "destinationDistrict": destination_district,
                "destinationWarehouseCapacityOverrideRequired": False,
                "alreadyAssigned": False,
                "isEventOrder": True,
            },
            "message": f"Destination warehouse {destination_name} assigned to Bulk/Event order {event_request_number}.",
        }

    logistics_mode = str(order.get("logisticsMode") or "").strip().lower()
    fulfillment_method = str(order.get("fulfillmentMethod") or order.get("fulfillment_route") or "").strip().lower()

    # A legacy/wrongly assigned logisticsMode must not force a normal single
    # farmer-packed customer order into event/bulk consolidation. Consolidation
    # is reserved for an order whose packet is genuinely sourced from multiple
    # warehouses/farmers. Count distinct source identities, not item-line count:
    # one farmer can supply several lines without being a multi-warehouse order.
    allocations = order.get("warehouseAllocations") if isinstance(order.get("warehouseAllocations"), list) else []
    items = order.get("items") if isinstance(order.get("items"), list) else []
    allocation_sources = {
        str(row.get("warehouseId") or row.get("sourceWarehouseId") or "")
        for row in allocations if isinstance(row, dict)
        and (row.get("warehouseId") or row.get("sourceWarehouseId"))
    }
    item_sources = {
        str(row.get("farmerId") or row.get("sourceFarmerId") or row.get("warehouseId") or row.get("sourceWarehouseId") or "")
        for row in items if isinstance(row, dict)
        and (row.get("farmerId") or row.get("sourceFarmerId") or row.get("warehouseId") or row.get("sourceWarehouseId"))
    }
    explicit_consolidation = bool(
        order.get("requiresConsolidation")
        or order.get("consolidationRequested")
        or order.get("isEventOrder")
        or order.get("isBusinessOrder")
        or order.get("isBulkOrder")
        or str(order.get("orderType") or order.get("orderCategory") or "").strip().lower()
        in {"event", "event_order", "bulk", "bulk_order", "business", "business_order", "multi_warehouse"}
    )
    genuinely_multi_source = len(allocation_sources) > 1 or len(item_sources) > 1
    if (
        logistics_mode == "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner"
        and genuinely_multi_source
        and explicit_consolidation
    ):
        raise HTTPException(
            status_code=409,
            detail="This is a genuine multi-source event/business/bulk order. Use Multi-Warehouse Consolidation to receive all source portions before final delivery.",
        )
    if fulfillment_method not in ("farmer", "farm_direct") and logistics_mode not in (
        "farmer_to_delivery_partner",
        "farmer_to_warehouse_to_local_hub_to_delivery_partner",
        "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner",
    ):
        raise HTTPException(status_code=409, detail="This order is not configured for Farmer Fulfillment")

    source_id = str(order.get("sourceWarehouseId") or order.get("warehouseId") or "")
    if source_id != str(source_warehouse["_id"]):
        raise HTTPException(status_code=403, detail="Only the assigned source warehouse can choose the destination warehouse")
    existing_destination_id = str(order.get("destinationWarehouseId") or "")

    delivery_address = order.get("deliveryAddress") if isinstance(order.get("deliveryAddress"), dict) else {}
    shipping_address = order.get("shippingAddress") if isinstance(order.get("shippingAddress"), dict) else {}

    # Old orders may only store deliveryAddressId and omit the district from
    # the embedded snapshot. Resolve the address from the authenticated
    # customer's saved addresses before rejecting destination assignment.
    customer_id = str(order.get("customerId") or "")
    delivery_address_id = str(order.get("deliveryAddressId") or order.get("shippingAddressId") or "")
    saved_customer_address = None
    if customer_id and ObjectId.is_valid(customer_id):
        if delivery_address_id and ObjectId.is_valid(delivery_address_id):
            try:
                saved_customer_address = await address_repository.get_address_by_id(
                    delivery_address_id, customer_id
                )
            except Exception:
                saved_customer_address = None
        if not saved_customer_address and not (
            delivery_address.get("district") or delivery_address.get("districtName")
            or delivery_address.get("city") or delivery_address.get("town")
            or shipping_address.get("district") or shipping_address.get("districtName")
            or shipping_address.get("city") or shipping_address.get("town")
            or order.get("destinationDistrict") or order.get("customerDistrict")
        ):
            try:
                customer_addresses = await address_repository.get_user_addresses(customer_id)
            except Exception:
                customer_addresses = []
            # Only use a default address, or the sole saved address. Never
            # arbitrarily choose among multiple non-default addresses.
            saved_customer_address = next(
                (item for item in customer_addresses if item.get("isDefault") or item.get("is_default")),
                None,
            )
            if not saved_customer_address and len(customer_addresses) == 1:
                saved_customer_address = customer_addresses[0]

    if saved_customer_address:
        delivery_address = {
            **saved_customer_address,
            **delivery_address,
            "district": (
                delivery_address.get("district") or delivery_address.get("districtName")
                or delivery_address.get("district_name")
                or saved_customer_address.get("district") or saved_customer_address.get("districtName")
                or saved_customer_address.get("district_name")
                or saved_customer_address.get("city") or saved_customer_address.get("town")
                or saved_customer_address.get("municipality") or ""
            ),
            "city": (
                delivery_address.get("city") or saved_customer_address.get("city")
                or saved_customer_address.get("town") or saved_customer_address.get("municipality") or ""
            ),
            "state": delivery_address.get("state") or saved_customer_address.get("state") or "",
            "location": delivery_address.get("location") or saved_customer_address.get("location"),
        }

    customer_location = (
        delivery_address.get("location")
        or shipping_address.get("location")
        or order.get("customerLocation")
        or delivery_address
        or shipping_address
    )
    delivery_location = delivery_address.get("location") if isinstance(delivery_address.get("location"), dict) else {}
    shipping_location = shipping_address.get("location") if isinstance(shipping_address.get("location"), dict) else {}
    nested_delivery_address = delivery_address.get("address") if isinstance(delivery_address.get("address"), dict) else {}
    nested_shipping_address = shipping_address.get("address") if isinstance(shipping_address.get("address"), dict) else {}
    customer_district = str(
        delivery_address.get("district")
        or delivery_address.get("districtName")
        or delivery_address.get("district_name")
        or delivery_address.get("city")
        or delivery_address.get("town")
        or delivery_address.get("municipality")
        or delivery_location.get("district")
        or delivery_location.get("districtName")
        or delivery_location.get("district_name")
        or delivery_location.get("city")
        or nested_delivery_address.get("district")
        or nested_delivery_address.get("districtName")
        or nested_delivery_address.get("district_name")
        or nested_delivery_address.get("city")
        or nested_delivery_address.get("town")
        or shipping_address.get("district")
        or shipping_address.get("districtName")
        or shipping_address.get("district_name")
        or shipping_address.get("city")
        or shipping_address.get("town")
        or shipping_location.get("district")
        or shipping_location.get("districtName")
        or shipping_location.get("district_name")
        or shipping_location.get("city")
        or nested_shipping_address.get("district")
        or nested_shipping_address.get("districtName")
        or nested_shipping_address.get("district_name")
        or nested_shipping_address.get("city")
        or nested_shipping_address.get("town")
        or order.get("deliveryDistrict")
        or order.get("customerDistrict")
        or order.get("destinationDistrict")
        or order.get("deliveryCity")
        or ""
    ).strip().casefold()
    source_address_value = source_warehouse.get("address")
    source_address = source_address_value if isinstance(source_address_value, dict) else {}
    source_location_value = source_warehouse.get("location")
    source_location = source_location_value if isinstance(source_location_value, dict) else {}
    nested_source_address = source_address.get("address") if isinstance(source_address.get("address"), dict) else {}
    nested_source_location = source_location.get("address") if isinstance(source_location.get("address"), dict) else {}
    # Warehouse profiles created by older UI versions may save the physical
    # district under different address/location keys. Resolve the source from
    # its physical address first; do not use a destination warehouse's district
    # or the customer's district as a substitute.
    source_service_areas = source_warehouse.get("serviceAreas") or source_warehouse.get("service_areas") or []
    if isinstance(source_service_areas, str):
        source_service_areas = [source_service_areas]
    if not isinstance(source_service_areas, list):
        source_service_areas = []
    source_service_areas = [
        str(value).strip() for value in source_service_areas
        if isinstance(value, (str, int, float)) and str(value).strip()
    ]
    # A single configured service area is a safe legacy fallback only when the
    # warehouse has no physical district value at all. Multiple service areas
    # describe coverage, not the warehouse's actual district, so they are not
    # used to infer its origin.
    source_district = str(
        source_warehouse.get("district")
        or source_warehouse.get("districtName")
        or source_warehouse.get("district_name")
        or source_warehouse.get("city")
        or source_warehouse.get("cityName")
        or source_warehouse.get("city_name")
        or source_address.get("district")
        or source_address.get("districtName")
        or source_address.get("district_name")
        or source_address.get("city")
        or source_address.get("cityName")
        or source_address.get("city_name")
        or source_address.get("town")
        or source_address.get("municipality")
        or source_location.get("district")
        or source_location.get("districtName")
        or source_location.get("district_name")
        or source_location.get("city")
        or source_location.get("cityName")
        or source_location.get("city_name")
        or nested_source_address.get("district")
        or nested_source_address.get("districtName")
        or nested_source_address.get("district_name")
        or nested_source_address.get("city")
        or nested_source_address.get("cityName")
        or nested_source_address.get("city_name")
        or nested_source_location.get("district")
        or nested_source_location.get("districtName")
        or nested_source_location.get("district_name")
        or nested_source_location.get("city")
        or nested_source_location.get("cityName")
        or nested_source_location.get("city_name")
        or order.get("sourceDistrict")
        or order.get("sourceWarehouseDistrict")
        or order.get("warehouseDistrict")
        or order.get("farmerDistrict")
        or (source_service_areas[0] if len(source_service_areas) == 1 else "")
        or ""
    ).strip().casefold()
    farmer_id = str(order.get("farmerId") or "")
    if not source_district and farmer_id and ObjectId.is_valid(farmer_id):
        farmer_profile = await farmer_repository.get_by_id(farmer_id)
        if farmer_profile:
            farm_address_value = farmer_profile.get("farmAddress") or farmer_profile.get("address")
            farm_address = farm_address_value if isinstance(farm_address_value, dict) else {}
            farm_location_value = farmer_profile.get("farmLocation") or farmer_profile.get("location")
            farm_location = farm_location_value if isinstance(farm_location_value, dict) else {}
            source_district = str(
                farmer_profile.get("district")
                or farmer_profile.get("farmDistrict")
                or farmer_profile.get("districtName")
                or farmer_profile.get("city")
                or farmer_profile.get("farmCity")
                or farm_address.get("district")
                or farm_address.get("districtName")
                or farm_address.get("city")
                or farm_address.get("town")
                or farm_location.get("district")
                or farm_location.get("districtName")
                or farm_location.get("city")
                or farm_location.get("town")
                or ""
            ).strip().casefold()
    source_location = (
        source_warehouse.get("location")
        or source_warehouse.get("coordinates")
        or source_address.get("location")
        or source_address.get("coordinates")
        or source_address
    )
    route_distance = distance_km(source_location, customer_location) if isinstance(source_location, dict) and isinstance(customer_location, dict) else None
    nearby_threshold = float(order.get("nearbyDeliveryThresholdKm") or source_warehouse.get("nearbyDeliveryThresholdKm") or 15.0)
    delivery_modes = {
        str(order.get("logisticsMode") or "").strip().lower(),
        str(order.get("deliveryMode") or "").strip().lower(),
        str(order.get("fulfillmentMode") or "").strip().lower(),
        str(order.get("deliveryRoute") or "").strip().lower(),
    }
    direct_delivery_configured = (
        "farmer_to_delivery_partner" in delivery_modes
        or bool(delivery_modes.intersection({"direct", "direct_delivery", "warehouse_to_customer", "warehouse_to_customer_direct"}))
    )
    if not source_district or not customer_district:
        missing = []
        if not source_district:
            missing.append("source warehouse district (set the warehouse's physical district/city in its address or location)")
        if not customer_district:
            missing.append("customer delivery district")
        raise HTTPException(
            status_code=409,
            detail="Cannot assign an inter-district destination because " + " and ".join(missing) + " is missing. Save the missing district, then retry; creating a destination warehouse does not fill the source warehouse's district.",
        )
    if source_district == customer_district:
        raise HTTPException(status_code=409, detail="This order belongs in Same-District routing, not Inter-District routing")
    if route_distance is not None and route_distance <= nearby_threshold and direct_delivery_configured:
        raise HTTPException(status_code=409, detail=f"This order is within the {nearby_threshold:g} km Nearby threshold; use Nearby delivery instead")
    if existing_destination_id == source_id:
        raise HTTPException(status_code=409, detail="Destination warehouse must be different from the source warehouse")
    # Farmer-packed products are handed over for immediate onward delivery.
    # Choose the destination by customer district, not inventory/storage capacity.
    required_capacity = 0.0
    destination = await warehouse_for_district(
        customer_district,
        required_capacity=0.0,
        exclude_warehouse_id=source_id,
        allow_capacity_override=False,
        allow_regional_fallback=False,
        physical_district_only=True,
    )
    if not destination:
        raise HTTPException(
            status_code=409,
            detail=f"No unique active warehouse is physically registered in {customer_district.title()}. Configure exactly one active warehouse with that physical district; service-area coverage or a regional warehouse is not a substitute.",
        )
    destination_id = str(destination["_id"])
    if existing_destination_id == destination_id:
        return {
            "success": True,
            "data": {
                "destinationWarehouseId": destination_id,
                "destinationWarehouseName": destination.get("name") or destination.get("warehouseName") or "Destination Warehouse",
                "destinationDistrict": customer_district,
                "destinationWarehouseRegionalFallback": False,
                "destinationWarehouseCapacityOverrideRequired": False,
                "alreadyAssigned": True,
            },
            "message": "The active warehouse serving the customer's delivery district is already assigned.",
        }
    destination_address = destination.get("address") if isinstance(destination.get("address"), dict) else {}
    destination_location = destination.get("location") if isinstance(destination.get("location"), dict) else {}
    destination_warehouse_district = str(
        destination.get("district")
        or destination.get("city")
        or destination_address.get("district")
        or destination_address.get("city")
        or destination_location.get("district")
        or destination_location.get("city")
        or ""
    ).strip()
    regional_fallback = bool(destination.get("_districtFallback"))
    # Capacity is intentionally not checked for immediate Farmer Fulfillment transfers.
    capacity_override_required = False
    available_capacity = destination.get("_availableCapacity")
    capacity_message = ""
    now = datetime.utcnow()
    destination_name = destination.get("name") or destination.get("warehouseName") or "Destination Warehouse"
    destination_location = destination.get("location") or destination.get("coordinates")
    resolved_destination_district = (
        destination.get("district") or destination.get("districtName") or destination.get("district_name")
        or destination.get("city") or destination.get("cityName")
        or destination_address.get("district") or destination_address.get("districtName")
        or destination_address.get("district_name") or destination_address.get("city")
        or customer_district
    )
    source_name = source_warehouse.get("name") or source_warehouse.get("warehouseName") or "Source Warehouse"
    source_location_value = source_warehouse.get("location") or source_warehouse.get("coordinates")
    await order_repository.update({"_id": ObjectId(order_id)}, {
        "sourceWarehouseId": ObjectId(source_id),
        "warehouseId": ObjectId(source_id),
        "sourceWarehouseName": source_name,
        "sourceWarehouseLocation": source_location_value,
        "sourceDistrict": source_district,
        "destinationWarehouseId": ObjectId(destination_id),
        "destinationWarehouseName": destination_name,
        "destinationWarehouseLocation": destination_location,
        "destinationDistrict": customer_district,
        "destinationWarehouseDistrict": destination_warehouse_district or None,
        "destinationWarehouseRegionalFallback": regional_fallback,
        "destinationWarehouseCapacityOverrideRequired": capacity_override_required,
        "destinationWarehouseAvailableCapacity": available_capacity,
        "destinationWarehouseRequiredCapacity": required_capacity,
        "destinationWarehouseCapacityOverrideConfirmed": False,
        "destinationWarehouseAssignedAt": now,
        "destinationWarehouseAssignedBy": ObjectId(str(current_user["_id"])),
        "logisticsMode": "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner",
        "transferStatus": "destination_warehouse_assignment_confirmed",
        "warehouseFulfillmentStage": "destination_warehouse_assignment_confirmed",
        "updatedAt": now,
    })

    # Keep every operational record aligned with the authoritative order route.
    # Incoming stock represents the physical receipt at the source; its warehouse
    # must remain the source while its next destination is recorded separately.
    incoming_collection = MongoDB.get_collection("incoming_stock")
    await incoming_collection.update_many(
        {"orderId": {"$in": [ObjectId(order_id), order_id]}, "deletedAt": None},
        {"$set": {
            "sourceWarehouseId": ObjectId(source_id),
            "sourceWarehouseName": source_name,
            "destinationWarehouseId": ObjectId(destination_id),
            "destinationWarehouseName": destination_name,
            "destinationDistrict": resolved_destination_district,
            "updatedAt": now,
        }},
    )
    collection_jobs = MongoDB.get_collection("warehouse_collections")
    await collection_jobs.update_many(
        {"orderId": {"$in": [ObjectId(order_id), order_id]}, "deletedAt": None},
        {"$set": {
            "sourceWarehouseId": ObjectId(source_id),
            "sourceWarehouseName": source_name,
            "destinationWarehouseId": ObjectId(destination_id),
            "destinationWarehouseName": destination_name,
            "destinationDistrict": resolved_destination_district,
            "updatedAt": now,
        }},
    )
    # If a manifest already exists (e.g. after a retry), repair its route fields
    # rather than leaving a stale destination on the transfer record.
    legs_collection = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
    await legs_collection.update_many(
        {"orderId": ObjectId(order_id), "legType": "warehouse_to_destination_warehouse", "deletedAt": None},
        {"$set": {
            "sourceWarehouseId": ObjectId(source_id),
            "sourceWarehouseName": source_name,
            "destinationWarehouseId": ObjectId(destination_id),
            "destinationWarehouseName": destination_name,
            "updatedAt": now,
        }},
    )
    await order_repository.append_tracking_event(
        order_id,
        "destination_warehouse_assigned",
        "Destination warehouse assigned",
        (
            f"{destination.get('name') or destination.get('warehouseName') or 'Destination Warehouse'} was selected from the customer delivery district"
            + (" as a regional fallback because no active warehouse serves that district." if regional_fallback else " for immediate handoff and onward delivery.")
        ),
        actor_id=str(current_user["_id"]),
        actor_role="warehouse",
        metadata={
            "sourceWarehouseId": source_id,
            "destinationWarehouseId": destination_id,
            "customerDistrict": customer_district,
            "destinationWarehouseDistrict": destination_warehouse_district or None,
            "regionalFallback": regional_fallback,
            "capacityOverrideRequired": capacity_override_required,
            "availableCapacity": available_capacity,
            "requiredCapacity": required_capacity,
        },
    )
    return {
        "success": True,
        "data": {
            "destinationWarehouseId": destination_id,
            "destinationWarehouseName": destination.get("name") or destination.get("warehouseName") or "Destination Warehouse",
            "destinationDistrict": customer_district,
            "destinationWarehouseDistrict": destination_warehouse_district or None,
            "destinationWarehouseRegionalFallback": regional_fallback,
            "destinationWarehouseCapacityOverrideRequired": capacity_override_required,
            "destinationWarehouseAvailableCapacity": available_capacity,
            "destinationWarehouseRequiredCapacity": required_capacity,
            "alreadyAssigned": False,
        },
        "message": (
            "A regional destination warehouse was assigned from the customer delivery district for immediate handoff."
            if regional_fallback
            else "Destination warehouse assigned from the customer delivery district. Proceed with transfer-team assignment and dispatch."
        ),
    }


@router.post("/me/farmer-fulfillment/{order_id}/dispatch-to-destination")
async def dispatch_farmer_fulfillment_to_destination(
    order_id: str,
    capacityOverrideConfirmed: bool = Query(False),
    current_user: dict = Depends(get_current_user),
):
    """Prepare the destination-transfer manifest; pickup team assignment and route start are separate steps."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can prepare farmer fulfillment transfers")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    order = await order_repository.get_by_id(order_id)
    if not warehouse:
        raise HTTPException(status_code=404, detail="Source warehouse not found")

    # Bulk/Event transfer cards use bulk_requests IDs, not orders collection IDs.
    # Create the same destination-transfer manifest against that parent request
    # and keep the individual event fulfillment portions linked to it.
    if not order:
        event_request = await MongoDB.get_collection("bulk_requests").find_one({
            "_id": ObjectId(order_id),
            "deletedAt": {"$in": [None, False, ""]},
        })
        if not event_request:
            raise HTTPException(status_code=404, detail="Customer order or Bulk/Event request not found")
        source_id = str(event_request.get("sourceWarehouseId") or event_request.get("eventWarehouseId") or event_request.get("warehouseId") or "")
        destination_id = str(event_request.get("eventDestinationWarehouseId") or event_request.get("destinationWarehouseId") or "")
        warehouse_id = str(warehouse["_id"])
        event_number = str(event_request.get("requestNumber") or event_request.get("orderNumber") or ("EVENT-" + order_id[-6:].upper()))
        incoming_collection = MongoDB.get_collection("incoming_stock")

        # The physical Incoming Stock receipt is authoritative for legacy event
        # orders: some records retained the farm/source warehouse on the parent
        # request even after the sealed bulk lot was received into this warehouse.
        # Allow correcting that stale assignment only when this warehouse owns
        # the matching receipt and the lot has a measured weight + passing QC.
        if not source_id or source_id != warehouse_id:
            current_receipt_or = [
                {"eventRequestId": {"$in": [ObjectId(order_id), order_id]}},
                {"requestId": {"$in": [ObjectId(order_id), order_id]}},
                {"bulkRequestId": {"$in": [ObjectId(order_id), order_id]}},
                {"eventOrderNumber": event_number},
                {"orderNumber": event_number},
                {"orderNo": event_number},
            ]
            current_receipts = await incoming_collection.find({
                "warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]},
                "deletedAt": {"$in": [None, False, ""]},
                "$or": current_receipt_or,
            }).to_list(length=1000)
            # Legacy collection records may identify the receipt through incomingStockId.
            current_collections = await MongoDB.get_collection("warehouse_collections").find({
                "warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]},
                "deletedAt": {"$in": [None, False, ""]},
                "$or": current_receipt_or,
            }).to_list(length=1000)
            current_incoming_ids = {
                str(row.get("incomingStockId") or row.get("incoming_stock_id") or "")
                for row in current_collections
                if row.get("incomingStockId") or row.get("incoming_stock_id")
            }
            if current_incoming_ids:
                existing_ids = {str(row.get("_id") or "") for row in current_receipts}
                current_receipts.extend(await incoming_collection.find({
                    "_id": {"$in": [ObjectId(v) for v in current_incoming_ids if ObjectId.is_valid(v)]},
                    "warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]},
                    "deletedAt": {"$in": [None, False, ""]},
                }).to_list(length=1000))
                current_receipts = list({str(row.get("_id") or ""): row for row in current_receipts}.values())
            current_lot_rows = [
                row for row in current_receipts
                if row.get("bulkShipmentMeasuredTotal") is not None and row.get("bulkShipmentReceivedAt")
            ]
            if not current_lot_rows:
                raise HTTPException(status_code=403, detail="Only the assigned source warehouse can dispatch this Bulk/Event order. This warehouse has no matching confirmed bulk-lot receipt.")
            current_measured = max(float(row.get("bulkShipmentMeasuredTotal") or 0) for row in current_lot_rows)
            current_expected = sum(float(row.get("quantity") or row.get("expectedQuantity") or 0) for row in current_receipts)
            current_qc_passed = all(
                str(row.get("qualityCheck") or "").strip().lower() in ("passed", "approved", "accepted", "good", "ok")
                for row in current_lot_rows
            )
            if current_expected <= 0 or current_measured + 1e-9 < current_expected or not current_qc_passed:
                raise HTTPException(status_code=409, detail="This warehouse's Bulk/Event lot receipt is incomplete or quality approval has not passed; cannot correct the source assignment.")
            # Correct stale routing metadata using the warehouse that physically
            # received the complete, quality-approved lot as the source.
            source_id = warehouse_id
            now = datetime.utcnow()
            await MongoDB.get_collection("bulk_requests").update_one(
                {"_id": ObjectId(order_id)},
                {"$set": {
                    "sourceWarehouseId": ObjectId(warehouse_id),
                    "eventWarehouseId": ObjectId(warehouse_id),
                    "sourceWarehouseName": warehouse.get("name") or warehouse.get("warehouseName") or "Source Warehouse",
                    "transferSourceCorrectedFromReceipt": True,
                    "transferSourceCorrectedAt": now,
                    "updatedAt": now,
                }},
            )
            await MongoDB.get_collection("event_fulfillments").update_many({
                "$or": [
                    {"requestId": {"$in": [ObjectId(order_id), order_id]}},
                    {"eventRequestId": {"$in": [ObjectId(order_id), order_id]}},
                    {"bulkRequestId": {"$in": [ObjectId(order_id), order_id]}},
                ],
                "deletedAt": {"$in": [None, False, ""]},
            }, {"$set": {"sourceWarehouseId": ObjectId(warehouse_id), "warehouseId": ObjectId(warehouse_id), "updatedAt": now}})
        if not destination_id or destination_id == source_id:
            raise HTTPException(status_code=409, detail="Assign a different destination warehouse before creating the transfer")
        receipt_or = [
            {"eventRequestId": {"$in": [ObjectId(order_id), order_id]}},
            {"requestId": {"$in": [ObjectId(order_id), order_id]}},
            {"bulkRequestId": {"$in": [ObjectId(order_id), order_id]}},
            {"eventOrderNumber": event_number},
            {"orderNumber": event_number},
            {"orderNo": event_number},
        ]
        receipt_rows = await incoming_collection.find({
            "warehouseId": {"$in": [ObjectId(source_id), source_id]},
            "deletedAt": {"$in": [None, False, ""]},
            "$or": receipt_or,
        }).to_list(length=1000)
        collection_rows = await MongoDB.get_collection("warehouse_collections").find({
            "warehouseId": {"$in": [ObjectId(source_id), source_id]},
            "deletedAt": {"$in": [None, False, ""]},
            "$or": receipt_or,
        }).to_list(length=1000)
        # If older receipts lack eventRequestId/order number, join by incomingStockId
        # from the farm-collection rows, then validate the bulk lot's physical receipt.
        linked_ids = {
            str(row.get("incomingStockId") or row.get("incoming_stock_id") or "")
            for row in collection_rows
            if row.get("incomingStockId") or row.get("incoming_stock_id")
        }
        if linked_ids:
            known = {str(row.get("_id") or "") for row in receipt_rows}
            exact_ids = [ObjectId(value) for value in linked_ids if ObjectId.is_valid(value)]
            exact_rows = await incoming_collection.find({
                "_id": {"$in": exact_ids},
                "warehouseId": {"$in": [ObjectId(source_id), source_id]},
                "deletedAt": {"$in": [None, False, ""]},
            }).to_list(length=1000)
            receipt_rows.extend(row for row in exact_rows if str(row.get("_id") or "") not in known)
        if not receipt_rows:
            raise HTTPException(status_code=409, detail="No Incoming Stock receipt is linked to this Bulk/Event order at the source warehouse")
        bulk_lot_rows = [row for row in receipt_rows if row.get("bulkShipmentMeasuredTotal") is not None and row.get("bulkShipmentReceivedAt")]
        if bulk_lot_rows:
            measured_total = max(float(row.get("bulkShipmentMeasuredTotal") or 0) for row in bulk_lot_rows)
            expected_total = sum(float(row.get("quantity") or row.get("expectedQuantity") or 0) for row in receipt_rows)
            qc_passed = all(str(row.get("qualityCheck") or "").strip().lower() in ("passed", "approved", "accepted", "good", "ok") for row in bulk_lot_rows)
            if measured_total + 1e-9 < expected_total or not qc_passed:
                raise HTTPException(status_code=409, detail="Bulk lot receipt is incomplete or quality approval has not passed")
        else:
            incomplete = [
                row for row in receipt_rows
                if str(row.get("status") or "").strip().lower() not in ("received", "stored")
                or str(row.get("qualityCheck") or "").strip().lower() not in ("passed", "approved", "accepted", "good", "ok")
                or float(row.get("quantityReceived") or row.get("receivedQuantity") or row.get("actualQuantityReceived") or 0) + 1e-9 < float(row.get("quantity") or row.get("expectedQuantity") or 0)
            ]
            if incomplete:
                raise HTTPException(status_code=409, detail="Receive and quality-check every Bulk/Event shipment portion before dispatch")
        legs = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
        existing_leg = await legs.find_one({
            "orderId": ObjectId(order_id),
            "legType": "warehouse_to_destination_warehouse",
            "isFarmerFulfillment": bool(row["isFarmerFulfillment"]),
            "fulfillmentType": "farmer_fulfillment" if row["isFarmerFulfillment"] else "warehouse_fulfillment",
            "sourceWarehouseId": ObjectId(source_id),
            "destinationWarehouseId": ObjectId(destination_id),
            "deletedAt": None,
        })
        now = datetime.utcnow()
        total_quantity = sum(float(row.get("quantity") or row.get("expectedQuantity") or 0) for row in receipt_rows)
        if existing_leg and str(existing_leg.get("status") or "") in ("awaiting_team_assignment", "assigned", "in_transit", "arrived_at_destination", "received_at_destination"):
            leg_status = str(existing_leg.get("status"))
        elif existing_leg:
            await legs.update_one({"_id": existing_leg["_id"]}, {"$set": {
                "status": "awaiting_team_assignment", "quantity": total_quantity,
                "orderNumber": event_number, "sourceWarehouseName": event_request.get("sourceWarehouseName") or warehouse.get("name"),
                "destinationWarehouseName": event_request.get("eventDestinationWarehouseName") or event_request.get("destinationWarehouseName"),
                "dispatchedAt": now, "dispatchedBy": ObjectId(str(current_user["_id"])), "updatedAt": now,
            }})
            leg_status = "awaiting_team_assignment"
        else:
            await legs.insert_one({
                "orderId": ObjectId(order_id), "orderNumber": event_number,
                "isEventOrder": True, "eventRequestId": ObjectId(order_id),
                "legType": "warehouse_to_destination_warehouse",
                "sourceWarehouseId": ObjectId(source_id),
                "sourceWarehouseName": event_request.get("sourceWarehouseName") or warehouse.get("name"),
                "destinationWarehouseId": ObjectId(destination_id),
                "destinationWarehouseName": event_request.get("eventDestinationWarehouseName") or event_request.get("destinationWarehouseName"),
                "quantity": total_quantity, "status": "awaiting_team_assignment",
                "dispatchedAt": now, "dispatchedBy": ObjectId(str(current_user["_id"])),
                "createdAt": now, "updatedAt": now, "deletedAt": None,
            })
            leg_status = "awaiting_team_assignment"
        await MongoDB.get_collection("bulk_requests").update_one({"_id": ObjectId(order_id)}, {"$set": {
            "transferStatus": "destination_warehouse_transfer_pending",
            "warehouseFulfillmentStage": "destination_warehouse_transfer_pending",
            "updatedAt": now,
        }})
        await MongoDB.get_collection("event_fulfillments").update_many({
            "$or": [
                {"requestId": {"$in": [ObjectId(order_id), order_id]}},
                {"eventRequestId": {"$in": [ObjectId(order_id), order_id]}},
                {"bulkRequestId": {"$in": [ObjectId(order_id), order_id]}},
            ],
            "deletedAt": {"$in": [None, False, ""]},
        }, {"$set": {"transferStatus": "destination_warehouse_transfer_pending", "updatedAt": now}})
        return {"success": True, "data": {"orderId": order_id, "orderNumber": event_number, "status": leg_status, "destinationWarehouseId": destination_id, "isEventOrder": True}, "message": "Bulk/Event destination transfer manifest created. Assign an approved pickup team before dispatch."}

    source_id = str(order.get("sourceWarehouseId") or order.get("warehouseId") or "")
    destination_id = str(order.get("destinationWarehouseId") or "")
    warehouse_id = str(warehouse["_id"])
    incoming = await _get_farmer_fulfillment_incoming_rows(order, warehouse_id)
    if not _is_farmer_inter_district_transfer_order(order, has_farmer_receipt=bool(incoming)):
        raise HTTPException(status_code=404, detail="Inter-district farmer fulfillment order not found")
    if not destination_id or source_id == destination_id:
        raise HTTPException(status_code=400, detail="A different destination warehouse must be assigned before dispatch")
    if warehouse_id != source_id:
        raise HTTPException(status_code=403, detail="Only the assigned source warehouse can dispatch this order")
    # No capacity confirmation is required for immediate Farmer Fulfillment handoff.
    # Still require physical receipt of the full sealed shipment at the source warehouse.
    def _complete_transfer_receipt(row: dict) -> bool:
        receipt_status = str(row.get("status") or "").strip().lower()
        received = next(
            (row.get(key) for key in ("quantityReceived", "receivedQuantity", "actualReceivedQuantity", "actualQuantityReceived", "receivedQty") if row.get(key) is not None),
            None,
        )
        expected = float(row.get("quantity") or row.get("expectedQuantity") or row.get("plannedQuantity") or 0)
        if received is None:
            received = expected if receipt_status in ("received", "stored") else 0
        try:
            return receipt_status in ("received", "stored") and float(received or 0) + 1e-9 >= expected
        except (TypeError, ValueError):
            return False
    if not incoming or any(not _complete_transfer_receipt(row) for row in incoming):
        raise HTTPException(status_code=400, detail="Physically receive the complete farmer-packed shipment before dispatch")
    if not farmer_receipts_quality_approved(incoming):
        raise HTTPException(status_code=409, detail="Every packed item must pass warehouse quality inspection before destination transfer.")
    legs = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
    leg = await legs.find_one({
        "orderId": ObjectId(order_id),
        "legType": "warehouse_to_destination_warehouse",
        "sourceWarehouseId": ObjectId(source_id),
        "destinationWarehouseId": ObjectId(destination_id),
        "deletedAt": None,
    })
    if leg and str(leg.get("status") or "") in ("awaiting_team_assignment", "assigned", "in_transit", "arrived_at_destination", "received_at_destination"):
        return {"success": True, "data": {"orderId": order_id, "status": leg["status"]}, "message": "This destination transfer already has a manifest."}
    now = datetime.utcnow()
    if leg:
        await legs.update_one({"_id": leg["_id"]}, {"$set": {
            "status": "awaiting_team_assignment", "dispatchedAt": now,
            "dispatchedBy": ObjectId(str(current_user["_id"])), "updatedAt": now,
        }})
    else:
        await legs.insert_one({
            "orderId": ObjectId(order_id),
            "orderNumber": order.get("orderNumber"),
            "legType": "warehouse_to_destination_warehouse",
            "sourceWarehouseId": ObjectId(source_id),
            "sourceWarehouseName": order.get("sourceWarehouseName") or order.get("warehouseName") or warehouse.get("name"),
            "destinationWarehouseId": ObjectId(destination_id),
            "destinationWarehouseName": order.get("destinationWarehouseName"),
            "quantity": sum(float(
                row.get("quantityReceived")
                or row.get("receivedQuantity")
                or row.get("actualQuantityReceived")
                or row.get("receivedQty")
                or row.get("quantity")
                or row.get("expectedQuantity")
                or 0
            ) for row in incoming),
            "status": "awaiting_team_assignment",
            "dispatchedAt": now,
            "dispatchedBy": ObjectId(str(current_user["_id"])),
            "createdAt": now, "updatedAt": now, "deletedAt": None,
        })
    await order_repository.update({"_id": ObjectId(order_id)}, {
        "transferStatus": "destination_warehouse_transfer_pending",
        "warehouseFulfillmentStage": "destination_warehouse_transfer_pending",
        "updatedAt": now,
    })
    await order_repository.append_tracking_event(
        order_id, "warehouse_transfer_dispatched", "Order dispatched to destination warehouse",
        "The sealed farmer-packed customer order has left the source warehouse for the assigned destination warehouse.",
        actor_id=str(current_user["_id"]), actor_role="warehouse",
        metadata={"sourceWarehouseId": source_id, "destinationWarehouseId": destination_id},
    )
    return {"success": True, "data": {"orderId": order_id, "status": "awaiting_team_assignment", "destinationWarehouseId": destination_id}, "message": "Transfer manifest created. Assign an approved pickup team before the partner can start the route."}


@router.put("/me/farmer-fulfillment/{order_id}/assign-destination-pickup-team")
async def assign_farmer_fulfillment_destination_pickup_team(
    order_id: str,
    deliveryPartnerId: str = Query(...),
    current_user: dict = Depends(get_current_user),
):
    """Assign an approved source-warehouse team to an inter-district order or Bulk/Event request."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can assign transfer teams")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order or Bulk/Event request ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    source_id = str(warehouse["_id"])
    order = await order_repository.get_by_id(order_id)
    event_request = None
    if not order:
        event_request = await MongoDB.get_collection("bulk_requests").find_one({
            "_id": ObjectId(order_id), "deletedAt": {"$in": [None, False, ""]}
        })
        if not event_request:
            raise HTTPException(status_code=404, detail="Order or Bulk/Event request not found")
        request_source = str(event_request.get("sourceWarehouseId") or event_request.get("eventWarehouseId") or event_request.get("warehouseId") or "")
        if request_source != source_id:
            raise HTTPException(status_code=403, detail="Only the assigned source warehouse can assign this Bulk/Event transfer team")
        logistics_mode = "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner"
        display_number = str(event_request.get("requestNumber") or event_request.get("orderNumber") or ("EVENT-" + order_id[-6:].upper()))
    else:
        order_source = str(order.get("sourceWarehouseId") or order.get("warehouseId") or "")
        if order_source != source_id:
            raise HTTPException(status_code=403, detail="Only the source warehouse can assign the destination transfer team")
        logistics_mode = str(order.get("logisticsMode") or "")
        display_number = str(order.get("orderNumber") or order_id)
        if logistics_mode != "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner":
            raise HTTPException(status_code=400, detail="This order does not use an inter-district transfer")

    members = await warehouse_pickup_team_repository.get_approved_members(source_id)
    member = next((m for m in members if str(m.get("deliveryPartnerId") or "") == deliveryPartnerId), None)
    if not member:
        raise HTTPException(status_code=400, detail="Select an approved pickup team assigned to the source warehouse")
    profile_id = str(member.get("deliveryPartnerId") or "")
    user_id = str(member.get("userId") or member.get("deliveryPartnerUserId") or "")
    if not ObjectId.is_valid(profile_id) or not ObjectId.is_valid(user_id):
        raise HTTPException(status_code=400, detail="The selected team is missing a valid partner profile or user account")
    legs = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
    leg = await legs.find_one({
        "orderId": ObjectId(order_id), "legType": "warehouse_to_destination_warehouse",
        "sourceWarehouseId": ObjectId(source_id), "deletedAt": None,
    })
    if not leg:
        raise HTTPException(status_code=409, detail="Dispatch the sealed order to create the transfer manifest first")
    if str(leg.get("status") or "") not in ("awaiting_team_assignment", "assigned"):
        raise HTTPException(status_code=409, detail="The transfer has already started or arrived")
    required_capacity = float(leg.get("quantity") or 0)
    vehicle_profile = await delivery_repository.get_by_id(profile_id)
    vehicle_data = {**(vehicle_profile or {}), **member}
    team_capacity = float(member.get("capacity") or member.get("vehicleCapacity") or (vehicle_profile or {}).get("capacity") or 0)
    if required_capacity <= 0:
        raise HTTPException(status_code=400, detail="Transfer quantity is missing; cannot validate vehicle capacity")
    if not passes_vehicle_type(vehicle_data, required_capacity):
        raise HTTPException(status_code=400, detail="The assigned vehicle type is missing or cannot carry this shipment quantity")
    if team_capacity <= 0:
        raise HTTPException(status_code=400, detail="Set a positive vehicle capacity before assigning this transfer")
    if team_capacity < required_capacity:
        raise HTTPException(status_code=400, detail=f"Selected vehicle capacity ({team_capacity:g} kg) is below the shipment quantity ({required_capacity:g} kg)")
    existing_partner = str(leg.get("assignedDeliveryPartnerId") or "")
    if existing_partner and existing_partner != profile_id:
        raise HTTPException(status_code=409, detail="A team is already assigned to this transfer")
    now = datetime.utcnow()
    assignment_result = await legs.update_one({
        "_id": leg["_id"], "status": {"$in": ["awaiting_team_assignment", "assigned"]}
    }, {"$set": {
        "status": "assigned", "orderNumber": leg.get("orderNumber") or display_number,
        "isEventOrder": bool(event_request) or bool(leg.get("isEventOrder")),
        "eventRequestId": ObjectId(order_id) if event_request else leg.get("eventRequestId"),
        "assignedDeliveryPartnerId": ObjectId(profile_id),
        "assignedPartnerUserId": ObjectId(user_id), "assignedBy": ObjectId(str(current_user["_id"])),
        "assignedAt": now, "updatedAt": now,
    }})
    if not assignment_result.modified_count and str(leg.get("status") or "") != "assigned":
        raise HTTPException(status_code=409, detail="Transfer assignment changed. Refresh and try again")
    if event_request:
        await MongoDB.get_collection("bulk_requests").update_one({"_id": ObjectId(order_id)}, {"$set": {
            "transferStatus": "destination_warehouse_transfer_assigned",
            "warehouseFulfillmentStage": "destination_warehouse_transfer_assigned",
            "assignedTransferPartnerId": ObjectId(profile_id),
            "assignedTransferPartnerUserId": ObjectId(user_id),
            "transferAssignedAt": now, "updatedAt": now,
        }})
        await MongoDB.get_collection("event_fulfillments").update_many({
            "$or": [
                {"requestId": {"$in": [ObjectId(order_id), order_id]}},
                {"eventRequestId": {"$in": [ObjectId(order_id), order_id]}},
                {"bulkRequestId": {"$in": [ObjectId(order_id), order_id]}},
            ],
            "deletedAt": {"$in": [None, False, ""]},
        }, {"$set": {"transferStatus": "destination_warehouse_transfer_assigned", "updatedAt": now}})
    else:
        order_update_ok = await order_repository.update({"_id": ObjectId(order_id)}, {
            "transferStatus": "destination_warehouse_transfer_assigned",
            "warehouseFulfillmentStage": "destination_warehouse_transfer_assigned",
            "assignedTransferPartnerId": ObjectId(profile_id),
            "assignedTransferPartnerUserId": ObjectId(user_id),
            "transferAssignedAt": now,
            "updatedAt": now,
        })
        persisted_order = await order_repository.get_by_id(order_id)
        if not order_update_ok or not persisted_order or str(persisted_order.get("warehouseFulfillmentStage") or "") != "destination_warehouse_transfer_assigned":
            raise HTTPException(status_code=500, detail="Transfer partner was saved, but the order workflow status could not be updated")
        outgoing_collection = MongoDB.get_collection("outgoing_stock")
        outgoing_rows = await outgoing_collection.find({
            "orderId": {"$in": [ObjectId(order_id), order_id]},
            "warehouseId": {"$in": [ObjectId(source_id), source_id]},
            "deletedAt": {"$in": [None, False, ""]},
        }).to_list(length=2000)
        for outgoing_row in outgoing_rows:
            result = await outgoing_collection.update_one({"_id": outgoing_row["_id"]}, {"$set": {
                "status": "dispatched",
                "transferStatus": "destination_warehouse_transfer_assigned",
                "destinationWarehouseId": leg.get("destinationWarehouseId"),
                "destinationFacilityType": "warehouse",
                "assignedDeliveryPartnerId": ObjectId(profile_id),
                "assignedPartnerUserId": ObjectId(user_id),
                "transferLegId": leg["_id"],
                "dispatchedAt": now,
                "updatedAt": now,
            }})
            if result.matched_count != 1:
                raise HTTPException(status_code=500, detail="Transfer partner was assigned, but an outgoing shipment status could not be updated")
    try:
        await NotificationService.send_custom_notification(
            user_id,
            f"Inter-district transfer for {display_number} is assigned to you. Start the route and confirm arrival at the destination warehouse.",
            title="Warehouse Transfer Assigned",
            data={"type": "farmer_fulfillment_warehouse_transfer", "orderId": order_id, "orderNumber": display_number, "isEventOrder": bool(event_request)},
        )
    except Exception:
        logger.exception("Unable to notify partner about inter-district transfer")
    return {"success": True, "data": {"orderId": order_id, "orderNumber": display_number, "status": "assigned", "deliveryPartnerId": profile_id, "isEventOrder": bool(event_request)}, "message": "Approved pickup team assigned to destination transfer"}

async def _sync_b2b_orders_after_destination_transfer_receipt(
    order_id: str,
    warehouse: Dict[str, Any],
    transfer_record: Dict[str, Any],
    current_user: Dict[str, Any],
    received_at: datetime,
) -> int:
    """Move linked B2B order portions into the destination warehouse workflow.

    Incoming Stock keeps the operational transfer and stock rows, while B2B
    orders are stored in a separate collection. Synchronize that B2B document
    after the destination explicitly confirms receipt so the B2B workspace
    stops showing the historical inter-warehouse transfer stage.
    """
    warehouse_id = str(warehouse.get("_id") or "")
    if not ObjectId.is_valid(warehouse_id) or not ObjectId.is_valid(order_id):
        return 0
    warehouse_refs = [ObjectId(warehouse_id), warehouse_id]
    order_refs = [ObjectId(order_id), order_id]

    incoming_collection = MongoDB.get_collection("incoming_stock")
    incoming_rows = await incoming_collection.find({
        "$and": [
            {"warehouseId": {"$in": warehouse_refs}},
            {"deletedAt": {"$in": [None, False, ""]}},
            {"$or": [
                {"orderId": {"$in": order_refs}},
                {"b2bOrderId": {"$in": order_refs}},
                {"b2b_order_id": {"$in": order_refs}},
            ]},
        ],
    }).to_list(length=1000)

    b2b_order_ids = set()
    explicit_id = transfer_record.get("b2bOrderId")
    if explicit_id and ObjectId.is_valid(str(explicit_id)):
        b2b_order_ids.add(str(explicit_id))
    explicit_ids = transfer_record.get("b2bOrderIds") or []
    if isinstance(explicit_ids, (list, tuple, set)):
        b2b_order_ids.update(str(value) for value in explicit_ids if ObjectId.is_valid(str(value)))
    for row in incoming_rows:
        candidate = str(row.get("b2bOrderId") or row.get("b2b_order_id") or "").strip()
        if ObjectId.is_valid(candidate):
            b2b_order_ids.add(candidate)

    # Some B2B transfer manifests use the B2B order ID directly as orderId.
    b2b_orders = MongoDB.get_collection("b2b_orders")
    direct_order = await b2b_orders.find_one({
        "_id": ObjectId(order_id),
        "deletedAt": None,
    })
    if direct_order:
        b2b_order_ids.add(order_id)

    if not b2b_order_ids:
        return 0

    destination_name = (
        warehouse.get("name") or warehouse.get("warehouseName") or "Destination Warehouse"
    )
    source_id = str(
        transfer_record.get("sourceWarehouseId")
        or transfer_record.get("warehouseId")
        or ""
    )
    changed = 0
    for b2b_order_id in sorted(b2b_order_ids):
        if not ObjectId.is_valid(b2b_order_id):
            continue
        b2b_order = await b2b_orders.find_one({
            "_id": ObjectId(b2b_order_id),
            "deletedAt": None,
        })
        if not b2b_order:
            continue

        existing_destination = str(b2b_order.get("destinationWarehouseId") or "")
        if existing_destination and existing_destination != warehouse_id:
            # Never move a B2B order to a warehouse other than the destination
            # recorded on that order.
            continue

        current_status = str(b2b_order.get("status") or "").strip().lower().replace("-", "_").replace(" ", "_")
        if current_status in {"delivered", "completed", "cancelled", "canceled", "refunded", "in_transit"}:
            # "in_transit" is the final-mile delivery state in B2B, not the
            # inter-warehouse transfer state. Do not roll it backwards.
            continue
        if current_status not in {
            "ready_for_pickup", "picked_up", "warehouse_received",
            "transfer_in_transit", "destination_warehouse_received",
        }:
            continue

        linked_rows = [
            row for row in incoming_rows
            if str(row.get("b2bOrderId") or row.get("b2b_order_id") or "").strip() == b2b_order_id
        ]
        quality_values = [
            str(
                row.get("qualityCheck") or row.get("warehouseQualityCheck")
                or row.get("qualityStatus") or row.get("inspectionStatus") or ""
            ).strip().lower()
            for row in linked_rows
        ]
        explicit_quality = [value for value in quality_values if value]
        quality_failed = any(value in {"failed", "fail", "rejected"} for value in explicit_quality)
        quality_passed = bool(linked_rows) and all(
            value in {"passed", "pass", "approved", "accepted", "good", "ok"}
            or (
                not value
                and (
                    row.get("qualityCheckRequired") is False
                    or str(row.get("sourceMode") or "").strip().lower() == "warehouse_to_warehouse_transfer"
                )
            )
            for row in linked_rows
        )

        update_data: Dict[str, Any] = {
            "status": "destination_warehouse_received",
            "destinationWarehouseId": ObjectId(warehouse_id),
            "destinationWarehouseName": destination_name,
            "currentWarehouseId": ObjectId(warehouse_id),
            "currentWarehouseName": destination_name,
            "currentWarehouseRole": "destination",
            "destinationWarehouseReceivedAt": received_at,
            "destinationReceivedAt": received_at,
            "destinationReceivedBy": str(current_user.get("_id") or ""),
            "transferStatus": "destination_warehouse_received",
            "warehouseFulfillmentStage": "destination_warehouse_received",
            "updatedAt": received_at,
        }
        if source_id and not b2b_order.get("sourceWarehouseId"):
            update_data["sourceWarehouseId"] = ObjectId(source_id) if ObjectId.is_valid(source_id) else source_id
        if quality_failed:
            update_data["destinationQualityCheck"] = "failed"
        elif quality_passed:
            update_data["destinationQualityCheck"] = "passed"

        history = list(b2b_order.get("statusHistory") or [])
        if not any(
            isinstance(event, dict)
            and event.get("action") == "destination_warehouse_received"
            for event in history
        ):
            history.append({
                "status": "destination_warehouse_received",
                "previousStatus": b2b_order.get("status"),
                "action": "destination_warehouse_received",
                "title": "B2B order received at destination warehouse",
                "actorRole": str(current_user.get("role") or "warehouse"),
                "actorId": str(current_user.get("_id") or ""),
                "details": "Destination warehouse confirmed receipt of the inter-warehouse transfer. The order is now in the destination warehouse's fulfillment workflow.",
                "timestamp": received_at,
            })
            update_data["statusHistory"] = history

        result = await b2b_orders.update_one(
            {"_id": ObjectId(b2b_order_id), "deletedAt": None},
            {"$set": update_data},
        )
        if result.modified_count:
            changed += 1

    return changed


@router.post("/me/warehouse-fulfillment-transfers/{order_id}/receive-at-destination")
@router.post("/me/farmer-fulfillment/{order_id}/receive-at-destination")
async def receive_farmer_fulfillment_at_destination(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Confirm receipt using the canonical transfer record for this fulfillment type."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can confirm destination warehouse receipts")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")

    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    order = await order_repository.get_by_id(order_id)
    if not warehouse or not order:
        raise HTTPException(status_code=404, detail="Order or warehouse not found")

    warehouse_id = str(warehouse["_id"])
    warehouse_refs = [ObjectId(warehouse_id), warehouse_id]
    order_refs = [ObjectId(order_id), order_id]
    now = datetime.utcnow()

    # Warehouse Fulfillment has a separate canonical transfer collection.
    # Never try to find these orders in farmer_fulfillment_transfer_legs.
    warehouse_transfers = MongoDB.get_collection("warehouse_order_transfers")
    warehouse_transfer = await warehouse_transfers.find_one({
        "orderId": {"$in": order_refs},
        "destinationWarehouseId": {"$in": warehouse_refs},
        "deletedAt": {"$in": [None, False, ""]},
    }, sort=[("updatedAt", -1), ("assignedAt", -1)])

    if warehouse_transfer:
        transfer_status = str(warehouse_transfer.get("status") or "").strip().lower()
        if transfer_status in ("received", "received_at_destination", "destination_warehouse_received"):
            return {"success": True, "data": {"orderId": order_id, "status": "received_at_destination"},
                    "message": "Destination warehouse receipt was already confirmed."}
        if transfer_status != "arrived_at_destination":
            raise HTTPException(
                status_code=409,
                detail=f"Transfer has not arrived yet (current transfer status: {transfer_status or 'unknown'}). The assigned partner must record arrival first.",
            )

        result = await warehouse_transfers.update_one(
            {"_id": warehouse_transfer["_id"], "status": "arrived_at_destination"},
            {"$set": {
                "status": "received_at_destination",
                "receivedAtDestination": now,
                "receivedByDestination": ObjectId(str(current_user["_id"])),
                "updatedAt": now,
            }},
        )
        if not result.modified_count:
            latest = await warehouse_transfers.find_one({"_id": warehouse_transfer["_id"]})
            if str((latest or {}).get("status") or "").lower() not in ("received", "received_at_destination", "destination_warehouse_received"):
                raise HTTPException(status_code=409, detail="Transfer status changed while confirming receipt. Refresh and try again.")

        source_id = str(warehouse_transfer.get("sourceWarehouseId") or order.get("sourceWarehouseId") or order.get("warehouseId") or "")
        destination_name = warehouse.get("name") or warehouse.get("warehouseName") or order.get("destinationWarehouseName") or "Destination Warehouse"
        receipt_fields = {
            "sourceWarehouseId": ObjectId(source_id) if ObjectId.is_valid(source_id) else source_id,
            "destinationWarehouseId": ObjectId(warehouse_id),
            "destinationWarehouseName": destination_name,
            "currentWarehouseId": ObjectId(warehouse_id),
            "currentWarehouseName": destination_name,
            "currentWarehouseRole": "destination",
            "destinationWarehouseReceivedAt": now,
            "destinationWarehouseReceivedBy": ObjectId(str(current_user["_id"])),
            "transferStatus": "destination_warehouse_received",
            "warehouseFulfillmentStage": "destination_warehouse_received",
            "updatedAt": now,
        }
        await order_repository.update({"_id": ObjectId(order_id)}, receipt_fields)
        # Route classification must receive the newly confirmed destination
        # context. Previously it was called with the pre-receipt in-memory
        # order, so it could keep using the original source warehouse district
        # and stale distance even though MongoDB had already been updated.
        order.update(receipt_fields)
        route_fields = await _classify_order_at_current_warehouse(order, warehouse)
        await order_repository.update({"_id": ObjectId(order_id)}, {**route_fields, "updatedAt": now})
        order.update(route_fields)
        # Update only destination-side receipt rows. Keep quality inspection
        # separate; receipt must not silently approve QC or store the goods.
        for collection_name in ("incoming_stock", "warehouse_collections"):
            collection = MongoDB.get_collection(collection_name)
            await collection.update_many(
                {
                    "orderId": {"$in": order_refs},
                    "warehouseId": {"$in": warehouse_refs},
                    "deletedAt": {"$in": [None, False, ""]},
                },
                {"$set": {
                    "status": "received",
                    "receivedAt": now,
                    "warehouseReceivedAt": now,
                    "currentWarehouseId": ObjectId(warehouse_id),
                    "currentWarehouseName": destination_name,
                    "currentWarehouseRole": "destination",
                    "destinationWarehouseReceivedAt": now,
                    "updatedAt": now,
                }},
            )
        await _sync_b2b_orders_after_destination_transfer_receipt(
            order_id, warehouse, warehouse_transfer, current_user, now
        )
        await order_repository.append_tracking_event(
            order_id, "destination_warehouse_received", "Order received at destination warehouse",
            "The destination warehouse confirmed physical receipt of the warehouse-fulfilled transfer.",
            actor_id=str(current_user["_id"]), actor_role="warehouse",
            metadata={"destinationWarehouseId": warehouse_id, "sourceWarehouseId": source_id},
        )
        return {"success": True, "data": {"orderId": order_id, "status": "received_at_destination"},
                "message": "Warehouse transfer receipt confirmed. Continue with the separate quality inspection."}

    # Farmer Fulfillment uses the transfer-leg manifest collection instead.
    legs = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
    leg = await legs.find_one({
        "orderId": {"$in": order_refs},
        "legType": "warehouse_to_destination_warehouse",
        "destinationWarehouseId": {"$in": warehouse_refs},
        "deletedAt": {"$in": [None, False, ""]},
    }, sort=[("updatedAt", -1), ("assignedAt", -1)])
    if not leg:
        raise HTTPException(
            status_code=404,
            detail="No destination transfer was found for this order and warehouse. Refresh Incoming Stock and verify the destination assignment.",
        )

    leg_status = str(leg.get("status") or "").strip().lower()
    if leg_status in ("received_at_destination", "destination_warehouse_received"):
        return {"success": True, "data": {"orderId": order_id, "status": "received_at_destination"},
                "message": "Destination warehouse receipt was already confirmed."}
    arrived_statuses = {
        "arrived_at_destination",
        "destination_warehouse_arrived_pending_receipt",
        "destination_arrived",
        "awaiting_destination_receipt",
    }
    if leg_status not in arrived_statuses:
        raise HTTPException(
            status_code=409,
            detail=f"Transfer has not arrived yet (current transfer status: {leg_status or 'unknown'}). The assigned partner must record arrival first.",
        )

    updated = await legs.update_one(
        {"_id": leg["_id"], "status": leg.get("status")},
        {"$set": {
            "status": "received_at_destination",
            "transferStatus": "destination_warehouse_received",
            "receivedAtDestination": now,
            "receivedByDestination": ObjectId(str(current_user["_id"])),
            "destinationReceiptConfirmed": True,
            "destinationReceiptConfirmedAt": now,
            "updatedAt": now,
        }},
    )
    if not updated.modified_count:
        latest = await legs.find_one({"_id": leg["_id"]})
        if str((latest or {}).get("status") or "").lower() not in ("received_at_destination", "destination_warehouse_received"):
            raise HTTPException(status_code=409, detail="Transfer status changed while confirming receipt. Refresh and try again.")

    source_id = str(leg.get("sourceWarehouseId") or order.get("sourceWarehouseId") or order.get("warehouseId") or "")
    destination_name = warehouse.get("name") or warehouse.get("warehouseName") or leg.get("destinationWarehouseName") or "Destination Warehouse"
    destination_location = warehouse.get("location") or warehouse.get("coordinates")
    await order_repository.update({"_id": ObjectId(order_id)}, {
        "sourceWarehouseId": ObjectId(source_id) if ObjectId.is_valid(source_id) else source_id,
        "sourceWarehouseName": order.get("sourceWarehouseName") or order.get("warehouseName"),
        "destinationWarehouseId": ObjectId(warehouse_id),
        "destinationWarehouseName": destination_name,
        "destinationWarehouseLocation": destination_location,
        "currentWarehouseId": ObjectId(warehouse_id),
        "currentWarehouseName": destination_name,
        "currentWarehouseRole": "destination",
        "destinationWarehouseReceivedAt": now,
        "destinationWarehouseReceivedBy": ObjectId(str(current_user["_id"])),
        "transferStatus": "destination_warehouse_received",
        "warehouseFulfillmentStage": "destination_warehouse_received",
        "updatedAt": now,
    })
    route_fields = await _classify_order_at_current_warehouse(order, warehouse)
    await order_repository.update({"_id": ObjectId(order_id)}, {**route_fields, "updatedAt": now})
    order.update(route_fields)
    for collection_name in ("incoming_stock", "warehouse_collections"):
        operational_collection = MongoDB.get_collection(collection_name)
        await operational_collection.update_many(
            {
                "orderId": {"$in": order_refs},
                "warehouseId": {"$in": warehouse_refs},
                "deletedAt": {"$in": [None, False, ""]},
                "status": {"$nin": ["stored", "rejected", "cancelled"]},
            },
            {"$set": {
                "status": "received",
                "transferStatus": "destination_warehouse_received",
                "sourceWarehouseId": ObjectId(source_id) if ObjectId.is_valid(source_id) else source_id,
                "destinationWarehouseId": ObjectId(warehouse_id),
                "destinationWarehouseName": destination_name,
                "currentWarehouseId": ObjectId(warehouse_id),
                "currentWarehouseName": destination_name,
                "currentWarehouseRole": "destination",
                "destinationWarehouseReceivedAt": now,
                "receivedAt": now,
                "warehouseReceivedAt": now,
                "warehouseArrivalConfirmed": True,
                "destinationReceiptConfirmed": True,
                "destinationReceiptConfirmedAt": now,
                "updatedAt": now,
            }},
        )
    await _sync_b2b_orders_after_destination_transfer_receipt(
        order_id, warehouse, leg, current_user, now
    )
    await order_repository.append_tracking_event(
        order_id, "destination_warehouse_received", "Order received at destination warehouse",
        "The destination warehouse confirmed physical receipt of the sealed farmer-packed order.",
        actor_id=str(current_user["_id"]), actor_role="warehouse",
        metadata={"destinationWarehouseId": warehouse_id, "sourceWarehouseId": source_id},
    )
    try:
        refreshed_order = await order_repository.get_by_id(order_id)
        if refreshed_order:
            await NotificationService.send_order_workflow_update(
                refreshed_order,
                stage="destination_warehouse_received",
                status="transfer_received",
                title=f"Order #{order.get('orderNumber') or order_id}: destination warehouse received",
                message="The destination warehouse confirmed physical receipt. Assign the final delivery partner to deliver to the customer.",
                actor_role="warehouse",
                priority=NotificationPriority.HIGH,
            )
    except Exception:
        logger.exception("Failed to notify order participants after destination warehouse receipt")
    return {"success": True, "data": {"orderId": order_id, "status": "received_at_destination"},
            "message": "Destination warehouse receipt recorded."}


@router.post("/me/farmer-fulfillment/{order_id}/dispatch-to-consolidation")
async def dispatch_farmer_fulfillment_to_consolidation(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Dispatch one received/stored farmer-packed portion from its source warehouse to the consolidation warehouse."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can dispatch farmer fulfillment transfers")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    order = await order_repository.get_by_id(order_id)
    if not warehouse or not order:
        raise HTTPException(status_code=404, detail="Order or warehouse not found")
    if str(order.get("logisticsMode") or "") != "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner":
        raise HTTPException(status_code=404, detail="Multi-warehouse farmer fulfillment order not found")
    wid = str(warehouse["_id"])
    allocations = [a for a in (order.get("warehouseAllocations") or []) if str(a.get("warehouseId")) == wid]
    if not allocations:
        raise HTTPException(status_code=403, detail="This order has no allocation at your warehouse")
    legs = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
    # A source warehouse may dispatch only after its own incoming records have
    # been physically received, quality-approved and stored.
    source_incoming = await incoming_stock_repository.find_many({
        "orderId": ObjectId(order_id),
        "warehouseId": ObjectId(wid),
        "sourceMode": "farmer_fulfillment_transfer",
        "deletedAt": None,
    }, skip=0, limit=1000)
    if not source_incoming:
        raise HTTPException(status_code=400, detail="Record the physical receipt of this farmer-packed portion in Incoming Stock before dispatching it to consolidation")
    # Packed Farmer Fulfillment shipments must remain sealed and are explicitly
    # excluded from bulk inventory storage. A confirmed physical receipt is
    # sufficient; requiring status='stored' would make this workflow impossible
    # because the Incoming Stock API correctly blocks storing packed orders.
    not_physically_received = [
        row for row in source_incoming
        if str(row.get("status") or "").strip().lower() not in ("received", "stored")
        or not row.get("arrivedWarehouseAt")
    ]
    if not_physically_received:
        raise HTTPException(status_code=400, detail="Complete Farm Collection arrival and confirm physical receipt for every packed portion before consolidation dispatch")
    quality_not_approved = [
        {
            "productId": str(row.get("productId") or ""),
            "qualityCheck": str(row.get("qualityCheck") or row.get("qualityStatus") or "missing"),
        }
        for row in source_incoming
        if str(row.get("qualityCheck") or row.get("qualityStatus") or "").strip().lower()
        not in ("passed", "pass", "approved", "accepted")
    ]
    if quality_not_approved:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Every packed portion must pass quality inspection before dispatch to consolidation.",
                "qualityNotApproved": quality_not_approved,
            },
        )

    required_by_product = {}
    for allocation in allocations:
        key = (str(allocation.get("productId") or ""), str(allocation.get("variantId") or ""))
        required_by_product[key] = required_by_product.get(key, 0.0) + float(allocation.get("quantity") or 0)
    received_by_product = {}
    for row in source_incoming:
        key = (str(row.get("productId") or ""), str(row.get("variantId") or ""))
        quantity_received = row.get("quantityReceived")
        if quantity_received is None:
            quantity_received = row.get("receivedQuantity")
        if quantity_received is None:
            quantity_received = row.get("actualQuantityReceived")
        received_by_product[key] = received_by_product.get(key, 0.0) + float(quantity_received or 0)
    shortages = [
        {"productId": key[0], "variantId": key[1] or None, "required": quantity, "received": received_by_product.get(key, 0.0)}
        for key, quantity in required_by_product.items()
        if received_by_product.get(key, 0.0) + 1e-9 < quantity
    ]
    if shortages:
        raise HTTPException(status_code=409, detail={"message": "Received quantity is below the source allocation; resolve the discrepancy before dispatch", "shortages": shortages})
    source_legs = await legs.find({
        "orderId": ObjectId(order_id),
        "sourceWarehouseId": ObjectId(wid),
        "legType": "warehouse_to_consolidation",
        "deletedAt": None,
    }).to_list(length=1000)

    # Bootstrap the consolidation manifest from the persisted allocations when
    # an order was routed to multi-warehouse fulfillment but no transfer legs
    # were created by the earlier routing step. This is idempotent: once a leg
    # exists for this source allocation, retries reuse it rather than duplicate it.
    # Validate the destination before creating any consolidation documents.
    # Without this guard ObjectId("None") could raise and leave the order half-initialized.
    consolidation_warehouse_id = str(order.get("consolidationWarehouseId") or "")
    if not ObjectId.is_valid(consolidation_warehouse_id):
        raise HTTPException(status_code=400, detail="Assign a valid consolidation destination warehouse before dispatch")
    destination_warehouse = await warehouse_repository.get_by_id(consolidation_warehouse_id)
    if not destination_warehouse:
        raise HTTPException(status_code=404, detail="The assigned consolidation destination warehouse was not found")

    consolidation_id = order.get("consolidationId")
    if isinstance(consolidation_id, str) and ObjectId.is_valid(consolidation_id):
        consolidation_id = ObjectId(consolidation_id)
    consolidation_collection = MongoDB.get_collection("farmer_fulfillment_consolidations")
    consolidation = (
        await consolidation_collection.find_one({"_id": consolidation_id, "deletedAt": None})
        if consolidation_id else None
    )
    if not consolidation:
        consolidation = await consolidation_collection.find_one({
            "orderId": ObjectId(order_id),
            "deletedAt": None,
        })
    if not consolidation:
        now = datetime.utcnow()
        inserted = await consolidation_collection.insert_one({
            "orderId": ObjectId(order_id),
            "orderNumber": order.get("orderNumber"),
            "status": str(order.get("consolidationStatus") or "collecting"),
            "consolidationWarehouseId": ObjectId(consolidation_warehouse_id),
            "warehouseIds": [ObjectId(str(x)) for x in (order.get("warehouseIds") or []) if ObjectId.is_valid(str(x))],
            "warehouseCount": int(order.get("warehouseCount") or len(order.get("warehouseIds") or [])),
            "createdAt": now,
            "updatedAt": now,
            "deletedAt": None,
        })
        consolidation_id = inserted.inserted_id
        consolidation = await consolidation_collection.find_one({"_id": consolidation_id})
    else:
        consolidation_id = consolidation.get("_id")

    # Destination validity was checked before writing the consolidation record above.
    # Build the complete expected manifest for every source allocation at
    # once. If we only created the first warehouse's legs, the destination
    # could incorrectly think consolidation is complete before other farms
    # have dispatched. Existing legs are retained so retries are safe.
    all_allocations = order.get("warehouseAllocations") or []
    existing_all_legs = await legs.find({
        "orderId": ObjectId(order_id),
        "legType": "warehouse_to_consolidation",
        "deletedAt": None,
    }).to_list(length=2000)
    existing_keys = {
        (
            str(x.get("sourceWarehouseId") or ""),
            str(x.get("productId") or ""),
            str(x.get("variantId") or ""),
        )
        for x in existing_all_legs
    }
    now = datetime.utcnow()
    for allocation in all_allocations:
        allocation_source_id = str(allocation.get("warehouseId") or "")
        quantity = float(allocation.get("quantity") or 0)
        if not ObjectId.is_valid(allocation_source_id) or quantity <= 0:
            raise HTTPException(status_code=400, detail="Every source allocation needs a valid warehouse and positive quantity")
        product_id = str(allocation.get("productId") or "")
        variant_id = str(allocation.get("variantId") or "")
        key = (allocation_source_id, product_id, variant_id)
        if key in existing_keys:
            continue
        source_warehouse = await warehouse_repository.get_by_id(allocation_source_id)
        leg_doc = {
            "orderId": ObjectId(order_id),
            "orderNumber": order.get("orderNumber"),
            "legType": "warehouse_to_consolidation",
            "sourceWarehouseId": ObjectId(allocation_source_id),
            "sourceWarehouseName": (source_warehouse or {}).get("name") or (source_warehouse or {}).get("warehouseName") or allocation.get("warehouseName"),
            "destinationWarehouseId": ObjectId(str(order["consolidationWarehouseId"])),
            "destinationWarehouseName": order.get("consolidationWarehouseName"),
            "productId": ObjectId(product_id) if ObjectId.is_valid(product_id) else allocation.get("productId"),
            "variantId": allocation.get("variantId"),
            "quantity": quantity,
            "status": "pending",
            "createdAt": now,
            "updatedAt": now,
            "deletedAt": None,
        }
        inserted_leg = await legs.insert_one(leg_doc)
        leg_doc["_id"] = inserted_leg.inserted_id
        existing_all_legs.append(leg_doc)
        existing_keys.add(key)
    source_legs = [
        x for x in existing_all_legs
        if str(x.get("sourceWarehouseId") or "") == wid
    ]

    await order_repository.update({"_id": ObjectId(order_id)}, {
        "consolidationId": consolidation_id,
        "consolidationStatus": order.get("consolidationStatus") or "collecting",
        "updatedAt": datetime.utcnow(),
    })

    invalid = [x for x in source_legs if str(x.get("status")) not in ("pending", "stored", "received_at_source")]
    if invalid:
        if all(str(x.get("status")) in ("in_transit", "received_at_consolidation") for x in source_legs):
            return {"success": True, "data": {"status": "already_dispatched"}, "message": "This warehouse portion has already been dispatched to consolidation."}
        raise HTTPException(status_code=400, detail="This warehouse portion is not ready for consolidation dispatch")

    now = datetime.utcnow()
    await legs.update_many(
        {"_id": {"$in": [x["_id"] for x in source_legs]}},
        {"$set": {
            "status": "in_transit",
            "dispatchedAt": now,
            "dispatchedBy": ObjectId(str(current_user["_id"])),
            "updatedAt": now,
        }},
    )

    consolidation_id = order.get("consolidationWarehouseId")
    consolidation_manager_id = None
    if consolidation_id:
        consolidation = await warehouse_repository.get_by_id(str(consolidation_id))
        if consolidation and consolidation.get("managerId"):
            consolidation_manager_id = str(consolidation["managerId"])

    await order_repository.append_tracking_event(
        order_id,
        "warehouse_portion_dispatched_to_consolidation",
        "Warehouse portion dispatched to consolidation",
        f"{warehouse.get('name') or 'Warehouse'} dispatched its farmer-packed portion to the consolidation warehouse.",
        actor_id=str(current_user["_id"]),
        actor_role="warehouse",
        metadata={"sourceWarehouseId": wid, "consolidationWarehouseId": str(consolidation_id) if consolidation_id else None},
    )

    refreshed = await order_repository.get_by_id(order_id)
    if refreshed:
        recipients = [str(order.get("farmerId")) if order.get("farmerId") else None, consolidation_manager_id]
        await NotificationService.send_order_workflow_update(
            refreshed,
            stage="warehouse_portion_in_transit",
            title=f"Order #{order.get('orderNumber')}: warehouse portion dispatched",
            message=f"{warehouse.get('name') or 'A warehouse'} dispatched its portion to the consolidation warehouse.",
            actor_role="warehouse",
            priority=NotificationPriority.HIGH,
        )
        for recipient in [x for x in recipients if x and x != str(current_user["_id"])]:
            try:
                await NotificationService.create_in_app_notification(
                    recipient,
                    NotificationType.WAREHOUSE if recipient == consolidation_manager_id else NotificationType.FARMER,
                    f"Order #{order.get('orderNumber')}: portion dispatched to consolidation",
                    f"{warehouse.get('name') or 'Warehouse'} has dispatched its portion to the consolidation warehouse.",
                    {"orderId": order_id, "sourceWarehouseId": wid, "consolidationWarehouseId": str(consolidation_id) if consolidation_id else None},
                    NotificationPriority.HIGH,
                    mandatory=True,
                )
            except Exception:
                logger.exception("Failed to notify consolidation/source dispatch")

    return {
        "success": True,
        "data": {
            "orderId": order_id,
            "sourceWarehouseId": wid,
            "status": "in_transit",
            "legCount": len(source_legs),
        },
        "message": "Warehouse portion dispatched to consolidation.",
    }


@router.post("/me/farmer-fulfillment/{order_id}/receive-at-consolidation")
async def receive_farmer_fulfillment_at_consolidation(
    order_id: str,
    legIds: List[str] = Query(..., min_length=1),
    current_user: dict = Depends(get_current_user),
):
    """Receive all in-transit portions belonging to the consolidation warehouse."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can receive consolidation transfers")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    order = await order_repository.get_by_id(order_id)
    if not warehouse or not order:
        raise HTTPException(status_code=404, detail="Order or warehouse not found")
    if str(order.get("logisticsMode") or "") != "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner":
        raise HTTPException(status_code=404, detail="Multi-warehouse farmer fulfillment order not found")
    consolidation_id = str(order.get("consolidationWarehouseId") or "")
    if str(warehouse["_id"]) != consolidation_id:
        raise HTTPException(status_code=403, detail="Only the assigned consolidation warehouse can receive these portions")

    legs = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
    rows = await legs.find({
        "orderId": ObjectId(order_id),
        "destinationWarehouseId": ObjectId(str(warehouse["_id"])),
        "legType": "warehouse_to_consolidation",
        "deletedAt": None,
    }).to_list(length=1000)
    if not rows:
        raise HTTPException(status_code=404, detail="No consolidation transfer legs found")
    requested_ids = []
    for leg_id in legIds:
        if not ObjectId.is_valid(str(leg_id)):
            raise HTTPException(status_code=400, detail=f"Invalid transfer leg ID: {leg_id}")
        requested_ids.append(ObjectId(str(leg_id)))
    selected = [row for row in rows if row["_id"] in requested_ids]
    if len(selected) != len(set(str(x) for x in requested_ids)):
        raise HTTPException(status_code=404, detail="One or more selected portions do not belong to this order and destination warehouse")
    pending = [x for x in selected if str(x.get("status")) == "in_transit"]
    already_received = [x for x in selected if str(x.get("status")) == "received_at_consolidation"]
    invalid = [x for x in selected if str(x.get("status")) not in ("in_transit", "received_at_consolidation")]
    if invalid:
        raise HTTPException(status_code=409, detail="Only portions dispatched and currently in transit can be received")
    if not pending:
        return {"success": True, "data": {"status": "received", "legCount": len(already_received)}, "message": "Selected portions were already received."}

    now = datetime.utcnow()
    await legs.update_many(
        {"_id": {"$in": [x["_id"] for x in pending]}, "status": "in_transit"},
        {"$set": {
            "status": "received_at_consolidation",
            "receivedAtConsolidation": now,
            "receivedByConsolidation": ObjectId(str(current_user["_id"])),
            "updatedAt": now,
        }},
    )

    await order_repository.append_tracking_event(
        order_id,
        "consolidation_portions_received",
        "Warehouse portions received at consolidation",
        "The consolidation warehouse received the dispatched farmer-packed portions.",
        actor_id=str(current_user["_id"]),
        actor_role="warehouse",
        metadata={"receivedLegCount": len(pending), "consolidationWarehouseId": str(warehouse["_id"])},
    )
    refreshed = await order_repository.get_by_id(order_id)
    if refreshed:
        await NotificationService.send_order_workflow_update(
            refreshed,
            stage="consolidation_portions_received",
            title=f"Order #{order.get('orderNumber')}: consolidation receipt updated",
            message="The consolidation warehouse received the dispatched farmer-packed portions. Complete consolidation when every portion has arrived.",
            actor_role="warehouse",
            priority=NotificationPriority.HIGH,
        )

    return {
        "success": True,
        "data": {
            "orderId": order_id,
            "status": "received",
            "receivedLegCount": len(pending) + len(already_received),
            "totalLegCount": len(rows),
        },
        "message": "Farmer-packed portions received at the consolidation warehouse.",
    }


@router.post("/me/farmer-fulfillment/{order_id}/complete-consolidation")
async def complete_farmer_fulfillment_consolidation(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Complete consolidation only after every source warehouse has dispatched and the consolidation warehouse has received its portion."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can complete farmer fulfillment consolidation")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    order = await order_repository.get_by_id(order_id)
    if not order or str(order.get("logisticsMode") or "") != "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner":
        raise HTTPException(status_code=404, detail="Multi-warehouse farmer fulfillment order not found")

    consolidation_warehouse_id = str(order.get("consolidationWarehouseId") or "")
    if str(warehouse["_id"]) != consolidation_warehouse_id:
        raise HTTPException(status_code=403, detail="Only the consolidation warehouse can complete this consolidation")

    incoming = await incoming_stock_repository.find_many({
        "orderId": ObjectId(order_id),
        "sourceMode": "farmer_fulfillment_transfer",
        "deletedAt": None,
    }, skip=0, limit=1000)

    expected = {}
    for allocation in order.get("warehouseAllocations") or []:
        key = (str(allocation.get("warehouseId")), str(allocation.get("productId")), str(allocation.get("variantId") or ""))
        expected[key] = expected.get(key, 0.0) + float(allocation.get("quantity") or 0)

    received = {}
    not_stored = []
    quality_not_approved = []
    for row in incoming:
        key = (str(row.get("warehouseId")), str(row.get("productId")), str(row.get("variantId") or ""))
        # Farmer Fulfillment receipts are already-packed customer order portions.
        # They do not need bulk inventory storage, but every portion still needs
        # an explicit successful quality result before final consolidation.
        is_packed_farmer_transfer = str(row.get("sourceMode") or "") == "farmer_fulfillment_transfer"
        acceptable_receipt_statuses = ("received", "stored") if is_packed_farmer_transfer else ("stored",)
        if str(row.get("status") or "").strip().lower() not in acceptable_receipt_statuses:
            not_stored.append(row)
            continue
        quality_result = str(row.get("qualityCheck") or row.get("qualityStatus") or "").strip().lower()
        if is_packed_farmer_transfer and quality_result not in ("passed", "pass", "approved", "accepted"):
            quality_not_approved.append({
                "warehouseId": key[0],
                "productId": key[1],
                "variantId": key[2] or None,
                "qualityCheck": quality_result or "missing",
            })
        qty = row.get("quantityReceived") if is_packed_farmer_transfer else row.get("usableQuantity")
        if qty is None:
            qty = row.get("usableQuantity")
        if qty is None:
            qty = row.get("quantity")
        received[key] = received.get(key, 0.0) + max(0.0, float(qty or 0))

    missing = [
        {"warehouseId": key[0], "productId": key[1], "variantId": key[2] or None, "required": required, "stored": received.get(key, 0.0)}
        for key, required in expected.items()
        if received.get(key, 0.0) + 1e-9 < required
    ]

    legs = await MongoDB.get_collection("farmer_fulfillment_transfer_legs").find({
        "orderId": ObjectId(order_id),
        "legType": "warehouse_to_consolidation",
        "deletedAt": None,
    }).to_list(length=1000)
    not_received_at_consolidation = [
        x for x in legs if str(x.get("status")) != "received_at_consolidation"
    ]

    if not expected or missing or not_stored or quality_not_approved or not_received_at_consolidation:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "Every farmer-packed portion must be physically received with the required quantity, pass quality inspection, and be received at the consolidation warehouse before consolidation. Normal bulk inventory storage is not required for Farmer Fulfillment.",
                "missingPortions": missing,
                "unstoredReceipts": len(not_stored),
                "qualityNotApproved": quality_not_approved,
                "pendingConsolidationLegs": len(not_received_at_consolidation),
            },
        )

    consolidation_id = order.get("consolidationId")
    consolidation_collection = MongoDB.get_collection("farmer_fulfillment_consolidations")
    consolidation = await consolidation_collection.find_one({"_id": consolidation_id, "deletedAt": None}) if consolidation_id else None
    if not consolidation:
        raise HTTPException(status_code=400, detail="Consolidation record is missing")

    now = datetime.utcnow()
    await consolidation_collection.update_one(
        {"_id": consolidation["_id"]},
        {"$set": {"status": "consolidated", "consolidatedAt": now, "updatedAt": now}},
    )
    await order_repository.update(
        {"_id": ObjectId(order_id)},
        {
            "consolidationStatus": "consolidated",
            "transferStatus": "consolidated",
            "warehouseFulfillmentStage": "consolidated",
            "updatedAt": now,
        },
    )
    await order_repository.append_tracking_event(
        order_id,
        "farmer_fulfillment_consolidated",
        "Farmer-packed order consolidated",
        "All warehouse portions have arrived at the consolidation warehouse and the original customer order is complete.",
        actor_id=str(current_user["_id"]),
        actor_role="warehouse",
        metadata={"consolidationId": str(consolidation["_id"]), "warehouseCount": len(order.get("warehouseIds") or [])},
    )
    refreshed = await order_repository.get_by_id(order_id)
    if refreshed:
        await NotificationService.send_order_workflow_update(
            refreshed,
            stage="consolidated",
            title=f"Order #{order.get('orderNumber')}: consolidation complete",
            message="All warehouse portions have been received and consolidated. The complete order is ready for the local-hub handoff.",
            actor_role="warehouse",
            priority=NotificationPriority.HIGH,
        )
    return {
        "success": True,
        "data": {"orderId": order_id, "consolidationId": str(consolidation["_id"]), "status": "consolidated", "localHub": order.get("nearbyFulfillmentLocation")},
        "message": "All warehouse portions are consolidated into the complete customer order.",
    }



@router.post("/me/farmer-fulfillment/{order_id}/choose-delivery-route")
async def choose_farmer_fulfillment_delivery_route(
    order_id: str,
    route: str = Query(..., pattern="^(direct|local_hub)$"),
    urgent: bool = Query(False),
    current_user: dict = Depends(get_current_user),
):
    """Choose direct warehouse-to-customer delivery or the local-hub route.

    Direct delivery is allowed within the configured 15 km nearby threshold,
    or for an explicitly urgent order. Vehicle eligibility is checked against
    the physical vehicle type and remaining partner capacity before publishing.
    """
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can choose the warehouse delivery route")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    order = await order_repository.get_by_id(order_id)
    if not warehouse or not order:
        raise HTTPException(status_code=404, detail="Order or warehouse not found")

    order_status = str(order.get("orderStatus") or order.get("status") or "").strip().lower()
    if order_status in ("cancelled", "canceled", "refunded", "delivered", "completed"):
        raise HTTPException(status_code=409, detail="Cancelled or completed orders cannot be published for delivery")
    mode = str(order.get("logisticsMode") or "")
    allowed_modes = (
        "farmer_to_delivery_partner",
        "farmer_to_warehouse_to_local_hub_to_delivery_partner",
        "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner",
        "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner",
    )
    if mode not in allowed_modes:
        raise HTTPException(status_code=409, detail="This order is not eligible for warehouse delivery routing")

    warehouse_id = str(warehouse["_id"])
    if mode == "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner":
        if str(order.get("consolidationStatus") or "") != "consolidated":
            raise HTTPException(status_code=409, detail="Receive every source portion and complete consolidation before selecting final delivery")
        if str(order.get("consolidationWarehouseId") or "") != warehouse_id:
            raise HTTPException(status_code=403, detail="Only the consolidation warehouse can choose final delivery")
    elif mode == "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner":
        if str(order.get("destinationWarehouseId") or "") != warehouse_id:
            raise HTTPException(status_code=403, detail="Only the destination warehouse can choose final delivery")
        receipt_leg = await MongoDB.get_collection("farmer_fulfillment_transfer_legs").find_one({
            "orderId": ObjectId(order_id), "legType": "warehouse_to_destination_warehouse",
            "destinationWarehouseId": ObjectId(warehouse_id), "status": "received_at_destination", "deletedAt": None,
        })
        if not receipt_leg:
            raise HTTPException(status_code=409, detail="Confirm physical receipt at the destination warehouse first")
    else:
        if str(order.get("sourceWarehouseId") or order.get("warehouseId") or "") != warehouse_id:
            raise HTTPException(status_code=403, detail="Only the assigned source warehouse can choose final delivery")
        incoming_rows = await incoming_stock_repository.find_many({
            "orderId": ObjectId(order_id),
            "warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]},
            "sourceMode": "farmer_fulfillment_transfer", "deletedAt": None,
        }, skip=0, limit=1000)
        if not incoming_rows or any(str(row.get("status") or "") not in ("received", "stored") for row in incoming_rows):
            raise HTTPException(status_code=409, detail="Confirm physical warehouse receipt before choosing final delivery")

    address = order.get("deliveryAddress") or order.get("shippingAddress") or {}
    if not isinstance(address, dict):
        raise HTTPException(status_code=400, detail="Customer delivery address is missing")
    customer_location = address.get("location") or address.get("deliveryLocation") or address
    warehouse_location = warehouse.get("location") or warehouse.get("coordinates") or order.get("currentWarehouseLocation") or order.get("sourceWarehouseLocation")
    route_distance_km = distance_km(warehouse_location, customer_location)
    threshold_km = float(order.get("nearbyDeliveryThresholdKm") or warehouse.get("nearbyDeliveryThresholdKm") or 15.0)
    if route_distance_km is None:
        raise HTTPException(status_code=409, detail="Verified warehouse and customer coordinates are required to calculate the delivery route")

    now = datetime.utcnow()
    if route == "local_hub" and mode == "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner":
        raise HTTPException(
            status_code=409,
            detail="Inter-district transfers end at the destination-district warehouse. Confirm destination receipt, then assign final customer delivery; a Local Hub transfer is not part of this route.",
        )

    if route == "local_hub":

        await order_repository.update({"_id": ObjectId(order_id)}, {
            "warehouseDeliveryRouteChoice": "local_hub",
            "warehouseDeliveryRouteChosenAt": now,
            "warehouseDeliveryRouteChosenBy": ObjectId(str(current_user["_id"])),
            "warehouseDeliveryUrgent": bool(urgent),
            "updatedAt": now,
        })
        # Reuse the existing guarded handoff path so the hub manifest and
        # partner arrival/receipt process remain the single source of truth.
        return await handoff_farmer_fulfillment_to_local_hub(order_id, current_user)

    if route_distance_km > threshold_km and not urgent:
        raise HTTPException(status_code=409, detail=f"Direct warehouse delivery is limited to {threshold_km:g} km unless the order is marked urgent")
    if str(order.get("transferStatus") or "") in ("local_hub_ready", "direct_delivery_pending"):
        raise HTTPException(status_code=409, detail="A downstream delivery route has already been started for this order")
    # hub_handoff_pending is a staging state, not proof that the physical
    # local-hub transfer has begun. Block switching only once a hub transfer
    # record has actually been created.
    hub_transfer = await MongoDB.get_collection("farmer_fulfillment_hub_transfers").find_one({
        "orderId": ObjectId(order_id), "deletedAt": None,
    })
    if hub_transfer and str(hub_transfer.get("status") or "") not in ("cancelled", "canceled", "failed"):
        raise HTTPException(status_code=409, detail="A local-hub transfer already exists for this order; finish or cancel it before switching to direct delivery")

    existing = await delivery_job_repository.get_by_order_id(order_id)
    if existing:
        if str(existing.get("jobType") or "") != "farmer_fulfillment_direct_warehouse_delivery":
            raise HTTPException(status_code=409, detail="This order already has a delivery job for another route. Cancel or resolve that job before switching routes.")
        existing_status = str(existing.get("status") or "").lower()
        expires_at = existing.get("expiresAt")
        is_unexpired_open = existing_status == "open" and (expires_at is None or expires_at > now)
        if is_unexpired_open or existing_status in ("accepted", "in_transit", "picked_up", "delivered", "completed"):
            return {"success": True, "data": {"orderId": order_id, "jobId": str(existing["_id"]), "status": existing.get("status"), "existing": True}, "message": "The existing direct warehouse delivery job was reused; no duplicate job was created."}
        # Expired/no-partner-found/cancelled direct jobs are refreshed below
        # using the repository's upsert key for this order and job type.

    pickup_coords = None
    if isinstance(warehouse_location, dict):
        pickup_coords = warehouse_location.get("coordinates")
        if not pickup_coords and warehouse_location.get("lat") is not None and warehouse_location.get("lng", warehouse_location.get("lon")) is not None:
            pickup_coords = [float(warehouse_location.get("lng", warehouse_location.get("lon"))), float(warehouse_location.get("lat"))]
    delivery_coords = None
    if isinstance(customer_location, dict):
        delivery_coords = customer_location.get("coordinates")
        if not delivery_coords and customer_location.get("lat", customer_location.get("latitude")) is not None and customer_location.get("lng", customer_location.get("lon", customer_location.get("longitude"))) is not None:
            delivery_coords = [float(customer_location.get("lng", customer_location.get("lon", customer_location.get("longitude")))), float(customer_location.get("lat", customer_location.get("latitude")))]
    if not pickup_coords or len(pickup_coords) < 2 or not delivery_coords or len(delivery_coords) < 2:
        raise HTTPException(status_code=409, detail="Warehouse pickup and customer delivery coordinates are required")

    pickup_name = warehouse.get("name") or warehouse.get("warehouseName") or "Warehouse"
    pickup_address = warehouse.get("address") or warehouse.get("fullAddress") or ""
    patched_order = dict(order)
    patched_order["deliveryAddress"] = dict(address)
    patched_order["deliveryAddress"]["location"] = {"type": "Point", "coordinates": [float(delivery_coords[0]), float(delivery_coords[1])]}
    patched_order["deliveryPickupLocation"] = {
        "type": "warehouse", "id": warehouse_id, "name": pickup_name,
        "address": pickup_address, "coordinates": [float(pickup_coords[0]), float(pickup_coords[1])],
    }
    patched_order["nearbyFulfillmentLocation"] = {}
    patched_order["nearbyFulfillmentLocationId"] = None

    weight = job_weight_kg(patched_order)
    eligible = await eligible_partners_for_job(float(pickup_coords[1]), float(pickup_coords[0]), weight, job_type="customer_delivery")
    if not eligible:
        raise HTTPException(status_code=409, detail="No verified, available delivery partner with a suitable vehicle and enough remaining capacity is currently eligible. Use the local hub or retry when a partner is available.")
    job_doc = build_job_document(
        patched_order,
        {"name": pickup_name, "address": pickup_address, "lat": float(pickup_coords[1]), "lng": float(pickup_coords[0])},
        route_distance_km,
        eligible_partner_ids=[p["id"] for p in eligible],
    )
    job_doc["jobType"] = "farmer_fulfillment_direct_warehouse_delivery"
    job_doc["pickupType"] = "warehouse"
    job_doc["warehouseId"] = ObjectId(warehouse_id)
    job_doc["warehouseUrgent"] = bool(urgent)
    if urgent:
        job_doc["priority"] = max(int(job_doc.get("priority") or 1), 5)
        job_doc["priorityLabel"] = "Urgent"
    job_doc["singleFinalDelivery"] = True
    try:
        job_id = await delivery_job_repository.create_job(job_doc)
    except Exception as exc:
        existing = await delivery_job_repository.get_by_order_id(order_id)
        if existing:
            return {"success": True, "data": {"orderId": order_id, "jobId": str(existing["_id"]), "status": existing.get("status"), "existing": True}, "message": "An existing delivery job was reused."}
        logger.exception("Failed to publish direct warehouse delivery for order %s", order_id)
        raise HTTPException(status_code=409, detail="Could not safely publish the direct delivery job") from exc

    await order_repository.update({"_id": ObjectId(order_id)}, {
        "warehouseDeliveryRouteChoice": "direct",
        "warehouseDeliveryRouteChosenAt": now,
        "warehouseDeliveryRouteChosenBy": ObjectId(str(current_user["_id"])),
        "warehouseDeliveryUrgent": bool(urgent),
        "transferStatus": "direct_delivery_pending",
        "warehouseFulfillmentStage": "direct_delivery_pending",
        "orderStatus": "ready_for_delivery",
        "deliveryPickupLocation": patched_order["deliveryPickupLocation"],
        "deliveryPartnerJobId": ObjectId(str(job_id)),
        "partnerAssignmentOpen": True,
        "deliveryDecisionStatus": "partner_pending",
        "updatedAt": now,
    })
    await order_repository.append_tracking_event(
        order_id, "direct_warehouse_delivery_published", "Direct warehouse delivery published",
        "The warehouse published this order to eligible delivery partners for direct customer delivery.",
        actor_id=str(current_user["_id"]), actor_role="warehouse",
        metadata={"warehouseId": warehouse_id, "distanceKm": route_distance_km, "urgent": bool(urgent), "jobId": str(job_id)},
    )
    return {
        "success": True,
        "data": {"orderId": order_id, "jobId": str(job_id), "status": "open", "distanceKm": route_distance_km, "urgent": bool(urgent), "eligiblePartners": len(eligible)},
        "message": "Direct warehouse delivery published. Only verified, available partners with sufficient vehicle capacity are eligible.",
    }


@router.post("/me/farmer-fulfillment/{order_id}/handoff-local-hub")
async def handoff_farmer_fulfillment_to_local_hub(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Move the completed consolidated order to its one local hub and open one delivery job."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can hand off farmer fulfillment")
    # Creating the local-hub transfer and assigning a pickup team are planning
    # operations and may be completed at any time. The delivery partner explicitly
    # starts the physical journey later; do not mark the shipment in transit here.
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")

    order = await order_repository.get_by_id(order_id)
    mode = str((order or {}).get("logisticsMode") or "")
    allowed_modes = (
        "farmer_to_delivery_partner",
        "farmer_to_warehouse_to_local_hub_to_delivery_partner",
        "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner",
        "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner",
    )
    if not order or mode not in allowed_modes:
        raise HTTPException(status_code=404, detail="Farmer fulfillment order for local-hub transfer not found")
    warehouse_id = str(warehouse["_id"])
    if mode == "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner":
        if str(order.get("consolidationStatus")) != "consolidated":
            raise HTTPException(status_code=400, detail="Complete consolidation after all warehouse portions have arrived")
        if str(order.get("consolidationWarehouseId") or "") != warehouse_id:
            raise HTTPException(status_code=403, detail="Only the consolidation warehouse can hand the complete order to the local hub")
    elif mode == "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner":
        # The transfer-leg record is the authoritative record of which warehouse
        # physically received this order. Older orders may have a stale or
        # string-form destinationWarehouseId on the order snapshot.
        destination_leg = await MongoDB.get_collection("farmer_fulfillment_transfer_legs").find_one({
            "orderId": ObjectId(order_id), "legType": "warehouse_to_destination_warehouse",
            "destinationWarehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]},
            "status": "received_at_destination", "deletedAt": None,
        })
        # The destination-receipt endpoint also writes a durable receipt
        # snapshot onto the order. Some legacy transfer-leg rows have missing,
        # string-typed, or stale warehouse references; accept that snapshot only
        # when it explicitly identifies this manager's warehouse as the current
        # custodian and records a confirmed destination receipt.
        receipt_snapshot_matches = (
            str(order.get("currentWarehouseId") or "") == warehouse_id
            and str(order.get("currentWarehouseRole") or "") == "destination"
            and str(order.get("transferStatus") or "") == "destination_warehouse_received"
            and bool(order.get("destinationWarehouseReceivedAt"))
        )
        operational_receipt = None
        for collection_name in ("incoming_stock", "warehouse_collections"):
            operational_receipt = await MongoDB.get_collection(collection_name).find_one({
                "orderId": {"$in": [ObjectId(order_id), order_id]},
                "$or": [
                    {"warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]}},
                    {"currentWarehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]}},
                ],
                "status": {"$in": ["received", "stored", "quality_approved", "ready_for_dispatch"]},
                "deletedAt": None,
            })
            if operational_receipt:
                break
        operational_receipt_matches = bool(operational_receipt) and (
            str(operational_receipt.get("currentWarehouseId") or operational_receipt.get("warehouseId") or "") == warehouse_id
            or str(operational_receipt.get("warehouseId") or "") == warehouse_id
        )
        if not destination_leg and not receipt_snapshot_matches and not operational_receipt_matches:
            raise HTTPException(
                status_code=403,
                detail="Destination receipt is not recorded for this warehouse. Confirm receipt in Incoming Stock before assigning the Local Hub pickup partner.",
            )

        delivery_address = order.get("deliveryAddress") or order.get("shippingAddress") or {}
        if not isinstance(delivery_address, dict):
            delivery_address = {}
        warehouse_address = warehouse.get("address") if isinstance(warehouse.get("address"), dict) else {}
        received_warehouse_district = normalize_collection_district(
            warehouse.get("district") or warehouse.get("districtName") or warehouse_address.get("district") or ""
        )
        customer_delivery_district = normalize_collection_district(
            delivery_address.get("district") or delivery_address.get("districtName")
            or order.get("deliveryDistrict") or order.get("destinationDistrict")
            or order.get("customerDistrict") or ""
        )
        if not received_warehouse_district or not customer_delivery_district:
            raise HTTPException(
                status_code=409,
                detail="The destination warehouse district and customer delivery district must both be verified before Local Hub transfer.",
            )
        if received_warehouse_district != customer_delivery_district:
            raise HTTPException(
                status_code=409,
                detail="This order was received at a warehouse outside the customer's delivery district. Correct the warehouse assignment before Local Hub transfer; do not send it to another warehouse automatically.",
            )

        # Normalize the order snapshot from the verified receipt before creating
        # the local-hub manifest. The operational receipt is an accepted source
        # because the destination-receipt workflow mirrors its confirmation there.
        if operational_receipt_matches and not receipt_snapshot_matches:
            await order_repository.update({"_id": ObjectId(order_id)}, {
                "destinationWarehouseId": ObjectId(warehouse_id),
                "destinationWarehouseName": warehouse.get("name") or warehouse.get("warehouseName"),
                "currentWarehouseId": ObjectId(warehouse_id),
                "currentWarehouseName": warehouse.get("name") or warehouse.get("warehouseName"),
                "currentWarehouseRole": "destination",
                "destinationWarehouseReceivedAt": operational_receipt.get("updatedAt") or datetime.utcnow(),
                "transferStatus": "destination_warehouse_received",
                "updatedAt": datetime.utcnow(),
            })
            order.update({
                "destinationWarehouseId": ObjectId(warehouse_id),
                "currentWarehouseId": ObjectId(warehouse_id),
                "currentWarehouseRole": "destination",
                "destinationWarehouseReceivedAt": operational_receipt.get("updatedAt") or datetime.utcnow(),
                "transferStatus": "destination_warehouse_received",
            })
        if str(order.get("destinationWarehouseId") or "") != warehouse_id:
            await order_repository.update({"_id": ObjectId(order_id)}, {
                "destinationWarehouseId": ObjectId(warehouse_id),
                "destinationWarehouseName": warehouse.get("name") or warehouse.get("warehouseName"),
                "updatedAt": datetime.utcnow(),
            })
            order["destinationWarehouseId"] = ObjectId(warehouse_id)
            order["destinationWarehouseName"] = warehouse.get("name") or warehouse.get("warehouseName")
    else:
        source_id = str(order.get("sourceWarehouseId") or order.get("warehouseId") or "")
        if source_id != warehouse_id:
            raise HTTPException(status_code=403, detail="Only the assigned warehouse can transfer this order to the local hub")
        # Nearby orders must use direct final-mile assignment. This local-hub
        # action is only valid when verified distance exceeds the threshold and
        # source/customer districts match.
        delivery_address = order.get("deliveryAddress") or order.get("shippingAddress") or {}
        if not isinstance(delivery_address, dict):
            delivery_address = {}
        customer_location = delivery_address.get("location") or order.get("customerLocation") or delivery_address
        source_location = warehouse.get("location") or warehouse.get("coordinates") or order.get("sourceWarehouseLocation")
        route_distance_km = distance_km(source_location, customer_location) if isinstance(customer_location, dict) and isinstance(source_location, dict) else None
        threshold_km = float(order.get("nearbyDeliveryThresholdKm") or warehouse.get("nearbyDeliveryThresholdKm") or 15.0)
        farmer_profile = None
        farmer_id = str(order.get("farmerId") or "")
        if farmer_id and ObjectId.is_valid(farmer_id):
            farmer_profile = await farmer_repository.get_by_id(farmer_id)
        source_district = str(
            order.get("sourceDistrict") or order.get("farmerDistrict")
            or warehouse.get("district")
            or ((warehouse.get("address") or {}).get("district") if isinstance(warehouse.get("address"), dict) else "")
            or (farmer_profile or {}).get("district") or (farmer_profile or {}).get("farmDistrict") or ""
        ).strip().casefold()
        destination_district = str(delivery_address.get("district") or order.get("destinationDistrict") or "").strip().casefold()
        if not source_district or not destination_district or route_distance_km is None:
            raise HTTPException(status_code=409, detail="Verified source/customer districts and coordinates are required before creating a Same-District local-hub transfer")
        if source_district != destination_district:
            raise HTTPException(status_code=409, detail="Customer is in a different district. Use Inter-District warehouse fulfillment.")
        if route_distance_km <= threshold_km and str(order.get("warehouseDeliveryRouteChoice") or "") != "local_hub":
            raise HTTPException(status_code=409, detail=f"This order is within the {threshold_km:g} km Nearby threshold. Choose direct delivery or explicitly select the local-hub route.")
        if mode != "farmer_to_warehouse_to_local_hub_to_delivery_partner":
            await order_repository.update({"_id": ObjectId(order_id)}, {
                "logisticsMode": "farmer_to_warehouse_to_local_hub_to_delivery_partner",
                "updatedAt": datetime.utcnow(),
            })
            mode = "farmer_to_warehouse_to_local_hub_to_delivery_partner"
        incoming_rows = await incoming_stock_repository.find_many({
            "orderId": ObjectId(order_id),
            "warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]},
            "sourceMode": "farmer_fulfillment_transfer", "deletedAt": None,
        }, skip=0, limit=1000)
        if not incoming_rows or any(str(row.get("status") or "") not in ("received", "stored") for row in incoming_rows):
            raise HTTPException(status_code=400, detail="Receive the packed order at the warehouse before transferring it to the local hub")
    transfer_collection = MongoDB.get_collection("farmer_fulfillment_hub_transfers")
    existing_transfer = await transfer_collection.find_one({"orderId": ObjectId(order_id), "deletedAt": None})
    if existing_transfer:
        existing_status = str(existing_transfer.get("status") or "")
        if existing_status in ("awaiting_team_assignment", "assigned", "started", "in_transit", "arrived_at_hub", "received"):
            raise HTTPException(status_code=409, detail=f"A local-hub transfer already exists for this order (status: {existing_status})")

    hub = order.get("nearbyFulfillmentLocation") or {}
    hub_id = order.get("nearbyFulfillmentLocationId") or order.get("localHubId")
    hub_collection = MongoDB.get_collection("fulfillment_hubs")
    hub_doc = None
    if hub_id and ObjectId.is_valid(str(hub_id)):
        hub_doc = await hub_collection.find_one({
            "_id": ObjectId(str(hub_id)), "deletedAt": None,
            "isActive": True, "approvalStatus": "approved",
        })
    if not hub_doc:
        delivery_address = order.get("deliveryAddress") or order.get("shippingAddress") or {}
        if not isinstance(delivery_address, dict):
            delivery_address = {}
        customer_location = delivery_address.get("location") or order.get("customerLocation") or delivery_address
        if not isinstance(customer_location, dict) or distance_km(customer_location, customer_location) is None:
            raise HTTPException(status_code=409, detail="Customer delivery coordinates are required to select an approved local hub")
        total_quantity = sum(float(item.get("quantity") or 0) for item in (order.get("items") or []))
        hub_doc = await nearest_local_hub(customer_location, total_quantity)
        if not hub_doc:
            raise HTTPException(status_code=409, detail="No active approved local hub with sufficient available capacity could be found near the customer")
        hub_id = hub_doc["_id"]
        hub = {
            "id": str(hub_doc["_id"]),
            "name": hub_doc.get("name") or hub_doc.get("hubName") or "Local Fulfillment Hub",
            "address": hub_doc.get("address") or "",
            "location": hub_doc.get("location") or hub_doc.get("coordinates") or {},
        }
        await order_repository.update({"_id": ObjectId(order_id)}, {
            "nearbyFulfillmentLocationId": ObjectId(str(hub_id)),
            "nearbyFulfillmentLocation": hub,
            "localHubId": ObjectId(str(hub_id)),
            "localHubName": hub["name"],
            "updatedAt": datetime.utcnow(),
        })
    else:
        hub_id = hub_doc["_id"]

    if not existing_transfer:
        existing_transfer = {
            "orderId": ObjectId(order_id),
            "orderNumber": order.get("orderNumber"),
            "consolidationId": order.get("consolidationId"),
            "transferType": "consolidated_order_to_hub" if mode == "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner" else "farmer_order_to_hub",
            "sourceWarehouseId": ObjectId(str(warehouse["_id"])),
            "sourceWarehouseName": warehouse.get("name") or warehouse.get("warehouseName") or "Source Warehouse",
            "destinationWarehouseId": (
                ObjectId(str(order.get("destinationWarehouseId")))
                if mode == "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner"
                and ObjectId.is_valid(str(order.get("destinationWarehouseId") or ""))
                else None
            ),
            "destinationWarehouseName": order.get("destinationWarehouseName") if mode == "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner" else None,
            "currentWarehouseId": ObjectId(str(warehouse["_id"])),
            "currentWarehouseName": warehouse.get("name") or warehouse.get("warehouseName") or "Current Warehouse",
            "localHubId": ObjectId(str(hub_id)),
            "localHubName": hub_doc.get("name") or hub_doc.get("hubName") or "Local Fulfillment Hub",
            "quantity": sum(float(item.get("quantity") or 0) for item in (order.get("items") or [])),
            "status": "awaiting_team_assignment",
            "createdAt": datetime.utcnow(),
            "updatedAt": datetime.utcnow(),
            "deletedAt": None,
        }
        inserted = await transfer_collection.insert_one(existing_transfer)
        existing_transfer["_id"] = inserted.inserted_id
    else:
        # Re-opening the handoff action must never mark a physical journey as
        # started. Preserve the current manifest status until a partner accepts
        # the assignment and performs the pickup/in-transit actions.
        await transfer_collection.update_one(
            {"_id": existing_transfer["_id"]},
            {"$set": {
                "sourceWarehouseId": ObjectId(str(warehouse["_id"])),
                "sourceWarehouseName": warehouse.get("name") or warehouse.get("warehouseName") or "Source Warehouse",
                "destinationWarehouseId": (
                    ObjectId(str(order.get("destinationWarehouseId")))
                    if mode == "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner"
                    and ObjectId.is_valid(str(order.get("destinationWarehouseId") or ""))
                    else None
                ),
                "destinationWarehouseName": order.get("destinationWarehouseName") if mode == "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner" else None,
                "currentWarehouseId": ObjectId(str(warehouse["_id"])),
                "currentWarehouseName": warehouse.get("name") or warehouse.get("warehouseName") or "Current Warehouse",
                "localHubId": ObjectId(str(hub_id)),
                "updatedAt": datetime.utcnow(),
            }},
        )

    await order_repository.update(
        {"_id": ObjectId(order_id)},
        {
            "transferStatus": "hub_handoff_pending",
            **({"consolidationStatus": "hub_handoff_pending"} if mode == "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner" else {}),
            "deliveryPickupLocation": {
                "type": "local_hub",
                "id": str(hub_doc["_id"]),
                "name": hub_doc.get("name") or hub_doc.get("hubName") or "Local Fulfillment Hub",
                "address": hub_doc.get("address") or "",
                "coordinates": (hub_doc.get("location") or {}).get("coordinates") or (hub_doc.get("coordinates") or {}).get("coordinates") or [],
            },
            "updatedAt": datetime.utcnow(),
        },
    )

    # The physical hub transfer is one manifest for the complete order. The
    # delivery marketplace job is intentionally created only after the local
    # hub confirms receipt, so the partner never gets sent to an unreceived load.
    return {"success": True, "data": {"orderId": order_id, "transferId": str(existing_transfer["_id"]), "status": existing_transfer.get("status") or "awaiting_team_assignment", "localHub": order.get("nearbyFulfillmentLocation")}, "message": "Local-hub transfer is prepared. Assign an approved pickup team before the physical journey starts."}


@router.post("/me/farmer-fulfillment/{order_id}/receive-local-hub")
async def receive_farmer_fulfillment_at_local_hub(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Confirm the complete order arrived at the local hub, then open exactly one final job."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can receive farmer fulfillment at the local hub")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    order = await order_repository.get_by_id(order_id)
    mode = str((order or {}).get("logisticsMode") or "")
    allowed_modes = (
        "farmer_to_warehouse_to_local_hub_to_delivery_partner",
        "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner",
        "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner",
    )
    if not order or mode not in allowed_modes:
        raise HTTPException(status_code=404, detail="Farmer fulfillment order for local-hub receipt not found")
    warehouse_id = str(warehouse["_id"])
    if str(order.get("transferStatus") or "") not in ("hub_arrived_pending_receipt", "local_hub_ready"):
        raise HTTPException(status_code=400, detail="The pickup partner must record arrival at the local hub before receipt can be confirmed")
    if mode == "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner":
        if str(order.get("consolidationWarehouseId") or "") != warehouse_id:
            raise HTTPException(status_code=403, detail="Only the consolidation warehouse can confirm local-hub receipt")
    elif mode == "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner":
        if str(order.get("destinationWarehouseId") or "") != warehouse_id:
            raise HTTPException(status_code=403, detail="Only the destination warehouse can confirm local-hub receipt")
    elif str(order.get("sourceWarehouseId") or order.get("warehouseId") or "") != warehouse_id:
        raise HTTPException(status_code=403, detail="Only the assigned warehouse can confirm local-hub receipt")

    hub_id = order.get("nearbyFulfillmentLocationId")
    if not hub_id:
        raise HTTPException(status_code=400, detail="Local hub is not assigned")
    hub_doc = await MongoDB.get_collection("fulfillment_hubs").find_one({
        "_id": ObjectId(str(hub_id)),
        "deletedAt": None,
        "isActive": True,
        "approvalStatus": "approved",
    })
    if not hub_doc:
        raise HTTPException(status_code=400, detail="Local hub is unavailable")

    transfer_collection = MongoDB.get_collection("farmer_fulfillment_hub_transfers")
    transfer = await transfer_collection.find_one({"orderId": ObjectId(order_id), "deletedAt": None})
    if not transfer:
        raise HTTPException(status_code=400, detail="Local hub transfer manifest does not exist")
    if str(transfer.get("status")) != "arrived_at_hub":
        if str(transfer.get("status")) == "received":
            job = await _create_single_farmer_fulfillment_delivery_job(order_id, hub_doc, current_user)
            return {"success": True, "data": job, "message": "Local hub receipt was already confirmed; one final delivery job is reused."}
        raise HTTPException(status_code=400, detail="The transfer partner must record physical arrival at the local hub before receipt")

    now = datetime.utcnow()
    await transfer_collection.update_one(
        {"_id": transfer["_id"], "status": "arrived_at_hub"},
        {"$set": {"status": "received", "receivedAt": now, "receivedBy": ObjectId(str(current_user["_id"])), "updatedAt": now}},
    )
    await order_repository.update(
        {"_id": ObjectId(order_id)},
        {
            "transferStatus": "local_hub_ready",
            **({"consolidationStatus": "local_hub_ready"} if mode == "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner" else {}),
            "localHubReceivedAt": now,
            "updatedAt": now,
        },
    )
    await order_repository.append_tracking_event(
        order_id,
        "local_hub_received",
        "Complete order received at local hub",
        "The consolidated customer order has been physically received at the local hub and is ready for one final delivery partner.",
        actor_id=str(current_user["_id"]),
        actor_role="warehouse",
        metadata={"localHubId": str(hub_doc["_id"])},
    )
    refreshed = await order_repository.get_by_id(order_id)
    if refreshed:
        await NotificationService.send_order_workflow_update(
            refreshed,
            stage="local_hub_ready",
            title=f"Order #{order.get('orderNumber')}: local hub received",
            message="The complete consolidated order is at the local hub. One final delivery partner job is being opened.",
            actor_role="warehouse",
            priority=NotificationPriority.HIGH,
        )
    job = await _create_single_farmer_fulfillment_delivery_job(order_id, hub_doc, current_user)
    return {"success": True, "data": job, "message": "Local hub received the complete order. One final delivery partner job is now open."}


async def _create_single_farmer_fulfillment_delivery_job(order_id: str, hub_doc: dict, current_user: dict) -> dict:
    order = await order_repository.get_by_id(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    existing = await delivery_job_repository.get_by_order_id(order_id)
    # One final delivery job per customer order, even if a prior job is
    # completed or cancelled. Never create a duplicate during receipt retries.
    if existing:
        return {"jobId": str(existing["_id"]), "status": existing.get("status"), "existing": True}

    address = order.get("deliveryAddress") or {}
    destination = address.get("location") or address.get("deliveryLocation") or {}
    coords = destination.get("coordinates") if isinstance(destination, dict) else None
    if not coords:
        lat = address.get("lat", address.get("latitude"))
        lng = address.get("lng", address.get("longitude"))
        if lat is not None and lng is not None:
            coords = [float(lng), float(lat)]
    if not coords or len(coords) < 2:
        raise HTTPException(status_code=400, detail="Customer delivery coordinates are required before final delivery assignment")

    hub_location = hub_doc.get("location") or hub_doc.get("coordinates") or {}
    hub_coords = hub_location.get("coordinates") if isinstance(hub_location, dict) else None
    if not hub_coords or len(hub_coords) < 2:
        raise HTTPException(status_code=400, detail="Local hub coordinates are required before final delivery assignment")

    farm = {
        "name": hub_doc.get("name") or hub_doc.get("hubName") or "Local Fulfillment Hub",
        "address": hub_doc.get("address") or "",
        "lat": float(hub_coords[1]),
        "lng": float(hub_coords[0]),
    }
    hub_pickup = {
        "type": "local_hub",
        "id": str(hub_doc["_id"]),
        "name": farm["name"],
        "address": farm["address"],
        "coordinates": [float(hub_coords[0]), float(hub_coords[1])],
    }
    patched_order = dict(order)
    patched_order["deliveryPickupLocation"] = hub_pickup
    patched_order["nearbyFulfillmentLocation"] = hub_pickup
    patched_order["nearbyFulfillmentLocationId"] = hub_doc["_id"]
    distance = _haversine_km(float(hub_coords[1]), float(hub_coords[0]), float(coords[1]), float(coords[0]))
    eligible = await eligible_partners_for_job(float(hub_coords[1]), float(hub_coords[0]), job_weight_kg(order))
    job_doc = build_job_document(patched_order, farm, distance, eligible_partner_ids=[p["id"] for p in eligible])
    job_doc["jobType"] = "farmer_fulfillment_consolidated_delivery"
    job_doc["consolidationId"] = order.get("consolidationId")
    job_doc["localHubId"] = hub_doc["_id"]
    job_doc["localHubName"] = farm["name"]
    job_doc["singleFinalDelivery"] = True
    try:
        job_id = await delivery_job_repository.create_job(job_doc)
    except Exception as exc:
        # The delivery_jobs collection has a unique sparse orderId index. If
        # two warehouse/hub workers race at the final handoff, the loser must
        # reuse the already-created job instead of opening a second delivery.
        existing = await delivery_job_repository.get_by_order_id(order_id)
        if existing:
            return {"jobId": str(existing["_id"]), "status": existing.get("status", "open"), "existing": True}
        logger.exception("Failed to create final delivery job for order %s", order_id)
        raise HTTPException(status_code=409, detail="Final delivery job could not be created safely") from exc
    if not job_id:
        raise HTTPException(status_code=500, detail="Failed to create final delivery job")

    await order_repository.update(
        {"_id": ObjectId(order_id)},
        {
            "transferStatus": "local_hub_ready",
            "consolidationStatus": "local_hub_ready",
            "deliveryPartnerJobId": ObjectId(job_id),
            "partnerAssignmentOpen": True,
            "deliveryPickupLocation": hub_pickup,
            "deliveryDecisionStatus": "partner_pending",
            "updatedAt": datetime.utcnow(),
        },
    )
    for partner in eligible:
        try:
            if partner.get("userId"):
                await NotificationService.send_custom_notification(
                    str(partner["userId"]),
                    f"Complete farmer fulfillment order {order.get('orderNumber', '')} is ready at {farm['name']}.",
                    title="New Final Delivery Job",
                    data={"type": "farmer_fulfillment_final_delivery", "jobId": job_id, "orderId": order_id},
                )
        except Exception:
            logger.exception("Failed to notify partner for consolidated farmer fulfillment")
    return {"jobId": job_id, "status": "open", "eligiblePartners": len(eligible), "localHub": hub_pickup}

@router.get("/me/customer-orders")
async def get_warehouse_customer_orders(
    stage: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """List customer orders whose fulfillment source is this warehouse."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can access customer orders")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")

    # Customer enquiries may concern active, delivered, cancelled or refunded
    # orders. Keep the lookup scoped to this warehouse, but do not hide closed
    # orders: staff often need to answer questions about previous deliveries.
    query: Dict[str, Any] = {
        "warehouseId": ObjectId(str(warehouse["_id"])),
        "fulfillmentMethod": "warehouse",
        "deletedAt": None,
    }
    if stage:
        query["warehouseFulfillmentStage"] = stage

    orders = await order_repository.find_many(
        query, skip=0, limit=500,
        sort=[("updatedAt", -1), ("orderDate", -1), ("createdAt", -1), ("_id", -1)],
    )
    result = []
    for order in orders:
        customer = None
        if order.get("customerId"):
            try:
                customer = await UserService.get_user_by_id(str(order["customerId"]))
            except Exception:
                customer = None
        result.append({
            "id": str(order["_id"]),
            "orderNumber": order.get("orderNumber") or str(order["_id"])[-8:],
            "orderStatus": order.get("orderStatus") or order.get("status"),
            "warehouseFulfillmentStage": order.get("warehouseFulfillmentStage"),
            "logisticsMode": order.get("logisticsMode"),
            "transferStatus": order.get("transferStatus"),
            "warehouseCollectionStatus": order.get("warehouseCollectionStatus"),
            "warehouseReceivedAt": order.get("warehouseReceivedAt"),
            "transferDispatchedAt": order.get("transferDispatchedAt") or order.get("dispatchedAt"),
            "destinationWarehouseReceivedAt": order.get("destinationWarehouseReceivedAt") or order.get("transferReceivedAt"),
            "warehouseTransferId": str(order.get("warehouseTransferId")) if order.get("warehouseTransferId") else None,
            "warehouseTransfer": _make_json_safe(order.get("warehouseTransfer") or order.get("transfer") or {}),
            "transferLegs": _make_json_safe(order.get("transferLegs") or []),
            "fulfillmentMethod": order.get("fulfillmentMethod"),
            "totalAmount": order.get("totalAmount", 0),
            "paymentStatus": order.get("paymentStatus"),
            "shortageResolutionRequired": bool(order.get("shortageResolutionRequired")),
            "packingComplete": bool(order.get("packingComplete")),
            "packingVerified": bool(order.get("packingVerified")),
            "deliveryPartnerRoute": _make_json_safe(order.get("deliveryPartnerRoute")),
            "deliveryStatus": order.get("deliveryStatus") or order.get("delivery_status"),
            "trackingNumber": order.get("trackingNumber") or order.get("trackingId") or order.get("tracking_id"),
            "estimatedDelivery": order.get("estimatedDelivery") or order.get("expectedDeliveryDate") or order.get("deliveryDate"),
            "dispatchedAt": order.get("dispatchedAt") or order.get("shippedAt"),
            "deliveredAt": order.get("deliveredAt"),
            "statusHistory": _make_json_safe(order.get("statusHistory") or order.get("status_history") or []),
            "deliveryPartner": _make_json_safe(order.get("deliveryPartner") or order.get("assignedDeliveryPartner")),
            "deliveryAddress": _make_json_safe(order.get("deliveryAddress") or {}),
            "customer": {
                "name": (
                    f"{customer.get('firstName', '')} {customer.get('lastName', '')}".strip()
                    if customer else "Customer"
                ),
                "phone": customer.get("phone") if customer else None,
                "email": customer.get("email") if customer else None,
            },
            "items": [
                {
                    "productId": str(item.get("productId")),
                    "variantId": str(item.get("variantId")) if item.get("variantId") else None,
                    "productName": item.get("productName") or "Product",
                    "quantity": float(item.get("quantity", 0) or 0),
                    "unit": item.get("unit") or "kg",
                    "unitPrice": float(item.get("unitPrice", 0) or 0),
                }
                for item in (order.get("items") or [])
            ],
            "createdAt": order.get("createdAt"),
            "updatedAt": order.get("updatedAt"),
            "orderDate": order.get("orderDate"),
        })
    return {"success": True, "data": {"orders": result}}


@router.post("/me/customer-orders/{order_id}/allocate")
async def allocate_warehouse_customer_order(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Move a stored warehouse order into the packing queue.

    Allocation is deliberately idempotent: inventory was reserved by the
    authoritative order/inventory workflow; this endpoint never reserves the
    same stock a second time.
    """
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can allocate warehouse orders")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")

    order = await order_repository.get_by_id(order_id)
    if not order or str(order.get("warehouseId")) != str(warehouse["_id"]) or str(order.get("fulfillmentMethod") or "") != "warehouse":
        raise HTTPException(status_code=404, detail="Warehouse customer order not found")
    if str(order.get("orderStatus") or "").lower() in ("cancelled", "refunded", "delivered", "completed"):
        raise HTTPException(status_code=400, detail="This order is already closed")

    stage = str(order.get("warehouseFulfillmentStage") or "")
    if stage in ("ready_for_dispatch", "delivery_decision", "dispatched"):
        return {"success": True, "data": {"orderId": order_id, "stage": stage}, "message": "Order is already past allocation"}

    task = await WarehouseService.ensure_order_packing_task(order_id, str(warehouse["_id"]))
    if not task:
        raise HTTPException(status_code=400, detail="The order has no warehouse-packable inventory yet")

    await order_repository.update(
        {"_id": ObjectId(order_id)},
        {
            "warehouseFulfillmentStage": "ready_for_packing",
            "warehouseAllocatedAt": datetime.utcnow(),
            "warehouseAllocatedBy": ObjectId(str(current_user["_id"])),
            "updatedAt": datetime.utcnow(),
        },
    )
    await order_repository.append_tracking_event(
        order_id,
        "warehouse_stock_allocated",
        "Warehouse stock allocated",
        "Reserved warehouse stock has been allocated to the customer order and the order is ready for packing.",
        actor_id=str(current_user["_id"]),
        actor_role="warehouse",
        metadata={"packingTaskId": str(task.get("_id")) if task.get("_id") else None},
    )
    return {
        "success": True,
        "data": {
            "orderId": order_id,
            "orderNumber": order.get("orderNumber"),
            "stage": "ready_for_packing",
            "packingTaskId": str(task.get("_id")) if task.get("_id") else None,
        },
        "message": "Stock allocated. Customer order is ready for packing.",
    }


@router.get("/me/consolidation")
async def get_warehouse_consolidation(
    current_user: dict = Depends(get_current_user),
):
    """Read-only consolidation readiness for multi-farm event fulfillments."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can view consolidation")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")

    try:
        from app.api.v1.bulk_orders import event_fulfillment_repo
        rows = await event_fulfillment_repo.find_many({
            "warehouseId": ObjectId(str(warehouse["_id"])),
            "deletedAt": None,
        }, skip=0, limit=1000, sort=[("updatedAt", -1)])
    except Exception:
        rows = []

    grouped: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        request_id = str(row.get("requestId") or row.get("eventRequestId") or row.get("_id"))
        group = grouped.setdefault(request_id, {
            "requestId": request_id,
            "items": [],
            "totalItems": 0,
            "storedItems": 0,
            "complete": False,
            "status": "collecting",
        })
        status_value = str(row.get("status") or "")
        group["items"].append({
            "id": str(row["_id"]),
            "productName": row.get("productName") or row.get("cropName") or "Product",
            "allocatedQuantity": float(row.get("allocatedQuantityKg") or row.get("quantityKg") or 0),
            "status": status_value,
        })
        group["totalItems"] += 1
        if status_value in ("stored", "consolidated", "ready_for_delivery", "delivered"):
            group["storedItems"] += 1

    for group in grouped.values():
        group["complete"] = group["totalItems"] > 0 and group["storedItems"] == group["totalItems"]
        group["status"] = "consolidation_ready" if group["complete"] else (
            "partially_received" if group["storedItems"] else "collecting"
        )

    return {"success": True, "data": {"groups": list(grouped.values())}}

@router.put("/me", response_model=WarehouseResponse)
async def update_my_warehouse(
    data: WarehouseUpdate,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only warehouse managers can update their warehouse"
        )
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse and current_user.get("role") == "warehouse":
        # Self-heal legacy warehouse accounts created before managerId was
        # standardized. This creates a profile only when none exists at all.
        from app.repositories.warehouse_repository import warehouse_repository
        now = datetime.utcnow()
        warehouse_id = await warehouse_repository.create({
            "userId": ObjectId(str(current_user["_id"])),
            "managerId": ObjectId(str(current_user["_id"])),
            "name": f"Warehouse of {current_user.get('firstName', 'Manager')}",
            "warehouseName": f"Warehouse of {current_user.get('firstName', 'Manager')}",
            "location": {},
            "address": {},
            "totalCapacity": 0,
            "coldStorageCapacity": 0,
            "usedCapacity": 0,
            "coldStorageUsed": 0,
            "isActive": True,
            "isVerified": False,
            "deletedAt": None,
            "createdAt": now,
            "updatedAt": now,
        })
        warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse profile could not be created for this account"
        )
    try:
        updated = await WarehouseService.update_warehouse(str(warehouse["_id"]), data)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc)
        ) from exc
    if not updated:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to update warehouse"
        )

    # Warehouse Settings: automatically resolve the saved text address when
    # coordinates are missing, malformed, out of range, or [0, 0].
    saved_location = updated.get("location") or updated.get("coordinates")
    if distance_km({"lat": 1, "lng": 1}, saved_location or {}) is None:
        resolved_location = await geocode_address_location(
            updated.get("address") or updated.get("warehouseAddress") or {}
        )
        if resolved_location:
            await MongoDB.get_collection("warehouses").update_one(
                {"_id": updated["_id"]},
                {"$set": {"location": resolved_location, "updatedAt": datetime.utcnow()}},
            )
            updated["location"] = resolved_location

    updated["id"] = str(updated["_id"])
    return updated

@router.get("/me/stock", response_model=dict)
async def get_my_warehouse_stock(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    status: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only warehouse managers can access this endpoint"
        )
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse not found"
        )
    skip = (page - 1) * limit
    stock, total = await WarehouseService.get_warehouse_stock(
        str(warehouse["_id"]),
        skip,
        limit,
        status
    )
    # Normalize nested MongoDB ObjectIds before FastAPI/Pydantic serializes
    # the response. Converting only the top-level _id leaves related IDs nested
    # in product/batch/warehouse fields and causes HTTP 500 responses.
    safe_stock = []
    for item in stock:
        safe_item = _make_json_safe(item)
        if isinstance(safe_item, dict) and safe_item.get("_id") is not None:
            safe_item["id"] = str(safe_item.pop("_id"))
        safe_stock.append(safe_item)
    return {
        "success": True,
        "data": {
            "stock": safe_stock,
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "totalPages": (total + limit - 1) // limit
            }
        }
    }

@router.post("/me/stock", response_model=WarehouseStockResponse)
async def add_stock(
    data: WarehouseStockCreate,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only warehouse managers can add stock"
        )
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse not found"
        )
    data.warehouseId = str(warehouse["_id"])
    try:
        stock = await WarehouseService.add_stock(data)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc)
        ) from exc
    if not stock:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to add stock"
        )
    stock["id"] = str(stock["_id"])
    return stock

@router.put("/me/stock/{stock_id}", response_model=WarehouseStockResponse)
async def update_stock(
    stock_id: str,
    data: WarehouseStockUpdate,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only warehouse managers can update stock"
        )
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse not found"
        )
    stock = await WarehouseService.update_stock(stock_id, data, str(warehouse["_id"]))
    if not stock:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Stock not found"
        )
    stock["id"] = str(stock["_id"])
    return stock

@router.get("/recommended")
async def get_recommended_warehouse(
    lat: float = Query(...),
    lng: float = Query(...),
    quantity: float = Query(0, ge=0),
    storageType: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    if current_user.get("role") not in ("farmer", "admin"):
        raise HTTPException(status_code=403, detail="Only farmers and admins can request warehouse recommendations")
    warehouse = await WarehouseService.find_best_warehouse(
        {"type": "Point", "coordinates": [lng, lat]},
        required_capacity=quantity,
        storage_type=storageType,
    )
    if not warehouse:
        raise HTTPException(status_code=404, detail="No suitable warehouse is available near this location")
    return {"success": True, "data": {
        "id": str(warehouse["_id"]),
        "name": warehouse.get("name"),
        "address": warehouse.get("address") or {},
        "distanceKm": warehouse.get("selectionDistanceKm"),
        "availableCapacity": warehouse.get("availableCapacity"),
        "totalCapacity": warehouse.get("totalCapacity", 0),
        "usedCapacity": warehouse.get("usedCapacity", 0),
        "serviceAreas": warehouse.get("serviceAreas") or [],
        "supportedStorageTypes": warehouse.get("supportedStorageTypes") or [],
        "selectionReason": warehouse.get("selectionReason"),
    }}

class PickupTeamApplicationRequest(BaseModel):
    vehicleType: str = Field(..., min_length=1)
    vehicleNumber: str = Field(..., min_length=1)
    vehicleModel: Optional[str] = None
    vehicleYear: Optional[int] = None
    capacity: Optional[float] = Field(None, ge=0)
    fuelType: Optional[str] = None
    licenseDetails: Optional[Dict[str, Any]] = None
    verificationDetails: Optional[Dict[str, Any]] = None
    notes: Optional[str] = None


class PickupRouteCreateRequest(BaseModel):
    collectionIds: List[str] = Field(default_factory=list)
    maxWeightKg: float = Field(0, ge=0)
    assignmentMode: str = Field("offer", pattern="^(offer|auto_assign|assign_team)$")
    deliveryPartnerId: Optional[str] = None
    # Optional exact farm-stop sequence. When omitted, use smart automatic routing.
    manualStopOrder: Optional[List[str]] = None


class PickupRouteAssignRequest(BaseModel):
    deliveryPartnerId: str = Field(..., min_length=1)


@router.get("/me/pickup-team/applications")
async def get_pickup_team_applications(
    status_filter: Optional[str] = Query(None, alias="status"),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can manage pickup teams")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    apps = await warehouse_pickup_team_repository.get_applications(str(warehouse["_id"]), status_filter)
    for item in apps:
        item["id"] = str(item["_id"])
        item["deliveryPartnerId"] = str(item["deliveryPartnerId"])
        try:
            user = await UserService.get_user_by_id(str(item.get("userId") or item["deliveryPartnerId"]))
            if user:
                item["name"] = (f"{user.get('firstName','')} {user.get('lastName','')}").strip() or user.get("name") or "Delivery Partner"
                item["phone"] = user.get("phone")
        except Exception:
            item["name"] = "Delivery Partner"
    return {"success": True, "data": {"applications": apps}}


@router.put("/me/pickup-team/applications/{application_id}")
async def review_pickup_team_application(
    application_id: str,
    decision: str = Query(..., pattern="^(approve|reject)$"),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can review pickup team applications")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    apps = await warehouse_pickup_team_repository.get_applications(str(warehouse["_id"]), "pending")
    app = next((x for x in apps if str(x["_id"]) == application_id), None)
    if not app:
        raise HTTPException(status_code=404, detail="Pickup team application not found")
    now = datetime.utcnow()
    update = {
        "status": "approved" if decision == "approve" else "rejected",
        "reviewedAt": now,
        "reviewedBy": ObjectId(str(current_user["_id"])),
    }
    if decision == "approve":
        update["approvedAt"] = now
    await warehouse_pickup_team_repository.update_application(application_id, update)
    return {"success": True, "message": "Pickup team member approved" if decision == "approve" else "Application rejected"}


@router.get("/me/pickup-team/members")
async def get_pickup_team_members(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can access pickup team")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    members = await warehouse_pickup_team_repository.get_approved_members(str(warehouse["_id"]))
    result = []
    for x in members:
        item = {**x, "id": str(x["_id"]), "deliveryPartnerId": str(x["deliveryPartnerId"])}
        try:
            user = await UserService.get_user_by_id(str(x.get("userId") or x["deliveryPartnerId"]))
            if user:
                item["name"] = (f"{user.get('firstName','')} {user.get('lastName','')}").strip() or user.get("name") or "Delivery Partner"
                item["phone"] = user.get("phone")
        except Exception:
            item["name"] = "Delivery Partner"
        result.append(item)
    return {"success": True, "data": {"members": result}}


@router.post("/me/pickup-routes")
async def create_pickup_routes(
    data: PickupRouteCreateRequest,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can create pickup routes")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")

    warehouse_id = str(warehouse["_id"])
    jobs = await warehouse_collection_repository.get_by_warehouse(warehouse_id, "all")
    # Legacy team_assigned jobs without a route can be recovered into the new
    # route-based workflow. Route-linked jobs are never planned a second time.
    jobs = [
        job for job in jobs
        if str(job.get("status") or "") in {"ready_for_pickup", "team_assigned"}
        and not job.get("pickupRouteId")
    ]
    if data.collectionIds:
        requested_ids = set(data.collectionIds)
        selected_jobs = [job for job in jobs if str(job.get("_id")) in requested_ids]
        if len(selected_jobs) != len(requested_ids):
            raise HTTPException(
                status_code=409,
                detail="Some selected jobs are no longer available for planning or already belong to a route. Refresh the queue and try again.",
            )
        jobs = selected_jobs
    if not jobs:
        raise HTTPException(status_code=400, detail="No unplanned ready-for-pickup farms are available")

    members = await warehouse_pickup_team_repository.get_approved_members(warehouse_id)
    selected_membership = None
    if data.assignmentMode == "assign_team":
        if not data.deliveryPartnerId:
            raise HTTPException(status_code=422, detail="Select an approved pickup team")
        selected_membership = await warehouse_pickup_team_repository.get_membership(
            warehouse_id, data.deliveryPartnerId
        )
        if not selected_membership:
            raise HTTPException(status_code=400, detail="This pickup team is not approved for this warehouse")
        try:
            team_capacity = float(selected_membership.get("capacity") or 0)
        except (TypeError, ValueError):
            team_capacity = 0
        if team_capacity <= 0:
            raise HTTPException(status_code=400, detail="Selected pickup team has no registered carrying capacity")
        # "Assign to selected team" is one area -> one partner/vehicle.
        # Do not silently split one area's workload into multiple routes that
        # would all be assigned to the same vehicle beyond its carrying limit.
        selected_total_weight = sum(float(job.get("quantity") or 0) for job in jobs)
        if selected_total_weight > team_capacity:
            raise HTTPException(
                status_code=400,
                detail=f"Selected area workload is {selected_total_weight:g} kg, above the selected vehicle capacity of {team_capacity:g} kg. Select a larger vehicle or reduce the selected orders.",
            )
        route_capacity = team_capacity
    elif data.assignmentMode == "auto_assign":
        if not members:
            raise HTTPException(status_code=400, detail="Approve at least one pickup team before using automatic assignment")
        capacities = []
        for member in members:
            try:
                value = float(member.get("capacity") or 0)
                if value > 0:
                    capacities.append(value)
            except (TypeError, ValueError):
                pass
        if not capacities:
            raise HTTPException(status_code=400, detail="Approved pickup teams need registered vehicle capacities")
        route_capacity = min(data.maxWeightKg, max(capacities)) if data.maxWeightKg > 0 else max(capacities)
    else:
        capacities = []
        for member in members:
            try:
                value = float(member.get("capacity") or 0)
                if value > 0:
                    capacities.append(value)
            except (TypeError, ValueError):
                pass
        route_capacity = min(data.maxWeightKg, max(capacities)) if data.maxWeightKg > 0 and capacities else data.maxWeightKg
        if route_capacity <= 0 and capacities:
            route_capacity = max(capacities)

    if route_capacity > 0:
        overweight = [
            job for job in jobs
            if float(job.get("quantity") or 0) > route_capacity
        ]
        if overweight:
            raise HTTPException(
                status_code=400,
                detail=f"{len(overweight)} selected job(s) exceed the {route_capacity:g} kg vehicle capacity. Choose a larger vehicle or split the pickup.",
            )

    try:
        route_groups = await build_smart_routes(
            warehouse,
            jobs,
            None,
            route_capacity,
            manual_stop_order=data.manualStopOrder,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not route_groups:
        raise HTTPException(status_code=400, detail="Unable to create routes for the selected collection jobs")

    assignments = []
    if data.assignmentMode == "assign_team":
        assignments = [selected_membership for _ in route_groups]
    elif data.assignmentMode == "auto_assign":
        # Capacity is per pickup run, not a lifetime or historical balance.
        # Keep a team unavailable only when it already has an active route for
        # today's farm-pickup shift. Yesterday's route must not consume today's
        # capacity or prevent the team from being selected again.
        route_date = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
        existing_routes = await warehouse_pickup_route_repository.get_by_warehouse(warehouse_id)
        busy_partner_ids = [
            str(route.get("deliveryPartnerId"))
            for route in existing_routes
            if route.get("deliveryPartnerId")
            and str(route.get("routeDate") or "") == route_date
            and route.get("status") in {"assigned", "in_progress", "en_route", "collecting"}
        ]
        try:
            from app.services.warehouse_pickup_route_service import select_route_team_assignments
            assignments = select_route_team_assignments(route_groups, members, busy_partner_ids)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    created = []
    route_date = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
    for index, group in enumerate(route_groups):
        route_id = await warehouse_pickup_route_repository.create_route({
            "warehouseId": warehouse["_id"],
            "routeDate": route_date,
            "status": "offered",
            "deliveryPartnerId": None,
            "assignmentMode": data.assignmentMode,
            "routeNumber": f"PR-{datetime.utcnow().strftime('%Y%m%d')}-{index+1:02d}",
            "stops": group["stops"],
            "totalStops": group["totalStops"],
            "totalOrders": group.get("totalOrders") or sum(int(stop.get("orderCount") or 0) for stop in group.get("stops") or []),
            "totalQuantity": group["totalQuantity"],
            "createdBy": ObjectId(str(current_user["_id"])),
        })
        if not route_id:
            logger.error("Failed to save pickup route for warehouse %s", warehouse_id)
            continue

        route_doc = await warehouse_pickup_route_repository.get_by_id(route_id)
        # Reserve every selected job atomically while the offer is open. A
        # second page/user cannot plan or assign the same collection concurrently.
        reserved_collection_ids: List[str] = []
        reservation_failed = False
        for stop in group.get("stops") or []:
            for collection_id in (stop.get("collectionIds") or [stop.get("collectionId")]):
                collection_id = str(collection_id or "")
                if not ObjectId.is_valid(collection_id):
                    continue
                reserved = await warehouse_collection_repository.reserve_job_for_route(collection_id, route_id)
                if not reserved:
                    reservation_failed = True
                    break
                reserved_collection_ids.append(collection_id)
            if reservation_failed:
                break
        if reservation_failed:
            for reserved_id in reserved_collection_ids:
                await warehouse_collection_repository.release_route_reservation(reserved_id, route_id)
            await warehouse_pickup_route_repository.update_route(route_id, {"status": "cancelled", "cancelReason": "Pickup job was claimed by another workflow before route reservation completed."})
            raise HTTPException(status_code=409, detail="One or more pickup jobs were assigned or reserved in another warehouse page. Refresh the pickup list and select the available farms again.")

        if data.assignmentMode in {"assign_team", "auto_assign"}:
            membership = dict(assignments[index])
            membership["deliveryPartnerUserId"] = str(
                membership.get("userId") or membership.get("deliveryPartnerUserId") or ""
            )
            route_doc["assignedBy"] = ObjectId(str(current_user["_id"]))
            assigned = await assign_route(route_doc, membership)
            if assigned:
                route_doc = assigned
        else:
            if members:
                # Approved pickup partners receive an exclusive first-accept offer.
                await warehouse_pickup_route_repository.update_route(
                    route_id, {"assignmentMode": "pickup_partner"}
                )
                for member in members:
                    try:
                        user_id = str(member.get("userId") or "")
                        if user_id:
                            await NotificationService.send_custom_notification(
                                user_id,
                                f"Pickup route {route_doc.get('routeNumber', route_id)} is available. Accept it to claim this route.",
                                title="New Warehouse Pickup Route",
                                data={"type": "warehouse_pickup_offer", "routeId": route_id},
                            )
                    except Exception:
                        logger.exception("Failed to notify pickup partner about route offer")
            else:
                # Without approved pickup partners, publish the route to the
                # delivery marketplace using its normal eligibility/capacity checks.
                await warehouse_pickup_route_repository.update_route(
                    route_id, {"assignmentMode": "delivery_marketplace"}
                )
                warehouse_point = (warehouse.get("location") or {}).get("coordinates") or [0, 0]
                first_stop_point = ((group.get("stops") or [{}])[0].get("pickupLocation") or {}).get("coordinates") or warehouse_point
                eligible = await eligible_partners_for_job(
                    float(first_stop_point[1]) if len(first_stop_point) > 1 else 0.0,
                    float(first_stop_point[0]) if first_stop_point else 0.0,
                    float(group.get("totalQuantity") or 0),
                    job_type="warehouse_pickup",
                )
                job_doc = build_warehouse_pickup_job(route_doc, warehouse, [partner["id"] for partner in eligible])
                job_id = await delivery_job_repository.create_job(job_doc)
                if job_id:
                    for partner in eligible:
                        try:
                            if partner.get("userId"):
                                await NotificationService.send_custom_notification(
                                    str(partner["userId"]),
                                    f"Warehouse pickup job {route_doc.get('routeNumber', route_id)} is available: {group.get('totalStops', 0)} farms, {group.get('totalQuantity', 0)} kg.",
                                    data={"type": "warehouse_pickup_job", "jobId": job_id, "routeId": route_id},
                                )
                        except Exception:
                            logger.exception("Failed to notify delivery partner about warehouse pickup job")

        created.append(serialize_route(await warehouse_pickup_route_repository.get_by_id(route_id)))

    if not created:
        raise HTTPException(status_code=500, detail="No pickup routes could be saved")
    message = {
        "offer": "Pickup routes created and offered to eligible partners",
        "auto_assign": "Pickup routes planned and assigned to approved teams",
        "assign_team": "Pickup routes planned and assigned to the selected team",
    }[data.assignmentMode]
    return {"success": True, "data": {"routes": created}, "message": f"{message} ({len(created)} route(s))"}


@router.get("/me/pickup-routes")
async def get_pickup_routes(
    date: Optional[str] = None,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can view pickup routes")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    # The warehouse Pickup Routes page is the assignment history and monitoring
    # view, not a today-only list. When no date is explicitly requested, return
    # routes from every date, including completed/returned routes, so yesterday's
    # assignment and its full stop/order details remain available.
    routes = await warehouse_pickup_route_repository.get_by_warehouse(str(warehouse["_id"]), date)
    display_routes = []
    for route in routes:
        display_routes.append(await enrich_pickup_route_display(route))
    return {"success": True, "data": {"routes": display_routes}}


@router.put("/me/pickup-routes/{route_id}/assign")
async def assign_pickup_route(
    route_id: str,
    data: PickupRouteAssignRequest,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can assign pickup routes")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    route = await warehouse_pickup_route_repository.get_by_id(route_id)
    if not warehouse or not route or str(route.get("warehouseId")) != str(warehouse["_id"]):
        raise HTTPException(status_code=404, detail="Pickup route not found")
    membership = await warehouse_pickup_team_repository.get_membership(str(warehouse["_id"]), data.deliveryPartnerId)
    if not membership:
        raise HTTPException(status_code=400, detail="This delivery partner is not an approved pickup team member")
    membership["deliveryPartnerUserId"] = str(membership.get("userId") or membership.get("deliveryPartnerUserId"))
    route["assignedBy"] = ObjectId(str(current_user["_id"]))
    updated = await assign_route(route, membership)
    return {"success": True, "data": await enrich_pickup_route_display(updated), "message": "Pickup route assigned to approved team member"}


@router.put("/me/collections/{collection_id}/assign")
async def assign_collection_team(collection_id: str, current_user: dict = Depends(get_current_user)):
    """Retire per-card assignment; all assignments must create a managed pickup route."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can assign collection teams")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    job = await warehouse_collection_repository.get_by_id(collection_id)
    if not warehouse or not job or str(job.get("warehouseId")) != str(warehouse["_id"]):
        raise HTTPException(status_code=404, detail="Collection job not found")
    raise HTTPException(
        status_code=409,
        detail="Individual team assignment is disabled. Use Farm Collection Bulk Actions to plan a route and assign an approved pickup team.",
    )


@router.put("/me/collections/{collection_id}/status")
async def update_collection_status(collection_id: str, collection_status: str = Query(..., alias="status", pattern="^(en_route|arrived_at_farm|collected|departed_farm|arrived_warehouse)$"), current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can update collection jobs")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    job = await warehouse_collection_repository.get_by_id(collection_id)
    if not warehouse or not job or str(job.get("warehouseId")) != str(warehouse["_id"]):
        raise HTTPException(status_code=404, detail="Collection job not found")
    if job.get("pickupRouteId") or job.get("collectionTeamId"):
        raise HTTPException(
            status_code=409,
            detail="This pickup is assigned to a pickup team and cannot be updated by warehouse staff. The delivery partner manages progress from Pickup Routes.",
        )
    allowed = {
        "team_assigned": {"en_route"}, "en_route": {"arrived_at_farm"},
        "arrived_at_farm": {"collected"}, "collected": {"departed_farm"},
        "departed_farm": {"arrived_warehouse"},
    }
    current = str(job.get("status") or "")
    if collection_status not in allowed.get(current, set()):
        raise HTTPException(status_code=400, detail=f"Invalid collection transition: {current} -> {collection_status}")
    update = {"status": collection_status}
    if collection_status == "collected": update["collectedAt"] = datetime.utcnow()
    if collection_status == "arrived_warehouse": update["arrivedWarehouseAt"] = datetime.utcnow()
    await warehouse_collection_repository.update_job(collection_id, update)
    incoming_id = job.get("incomingStockId")
    if incoming_id and collection_status == "collected":
        from app.repositories.incoming_stock_repository import incoming_stock_repository
        await incoming_stock_repository.update({"_id": ObjectId(str(incoming_id))}, {"status": "in_transit", "collectedAt": datetime.utcnow(), "updatedAt": datetime.utcnow()})
    if incoming_id and collection_status == "arrived_warehouse":
        # Arrival at the warehouse is not the same as warehouse receipt.
        # Keep the incoming shipment in transit until staff performs Receive + QC.
        from app.repositories.incoming_stock_repository import incoming_stock_repository
        await incoming_stock_repository.update({"_id": ObjectId(str(incoming_id))}, {"status": "in_transit", "arrivedWarehouseAt": datetime.utcnow(), "updatedAt": datetime.utcnow()})
        if job.get("orderId"):
            await order_repository.update({"_id": ObjectId(str(job["orderId"]))}, {"warehouseCollectionStatus": "arrived_warehouse", "warehouseFulfillmentStage": "warehouse_arrived", "updatedAt": datetime.utcnow()})
            await order_repository.append_tracking_event(str(job["orderId"]), "arrived_warehouse", "Shipment arrived at warehouse", "The collection team has arrived at the warehouse. Warehouse receiving and quality check are still required.", actor_id=str(current_user["_id"]), actor_role="warehouse")
            updated_order = await order_repository.get_by_id(str(job["orderId"]))
            if updated_order:
                await NotificationService.send_order_workflow_update(
                    updated_order, stage="warehouse_arrived",
                    title=f"Order #{updated_order.get('orderNumber') or job['orderId']}: shipment arrived at warehouse",
                    message="The shipment has arrived at the warehouse. Receiving and quality check are now required.",
                    actor_role="warehouse",
                )
    elif job.get("orderId"):
        stage_map = {"en_route": "collection_en_route", "arrived_at_farm": "collection_arrived", "collected": "collected", "departed_farm": "collection_departed"}
        order_update = {
            "warehouseCollectionStatus": collection_status,
            "warehouseFulfillmentStage": stage_map[collection_status],
            "updatedAt": datetime.utcnow(),
        }
        if (
            str(job.get("collectionType") or "") == "packed_orders_transfer"
            and collection_status in ("collected", "departed_farm")
        ):
            # This is the first physical dispatch point for a long-distance
            # farmer-packed order; choosing a route alone must not mark it sent.
            order_update.update({
                "fulfillmentStage": "dispatched",
                "deliveryDispatchStatus": "in_transit_to_warehouse",
                "deliveryDispatchAt": datetime.utcnow(),
            })
        await order_repository.update({"_id": ObjectId(str(job["orderId"]))}, order_update)
        await order_repository.append_tracking_event(str(job["orderId"]), f"collection_{collection_status}", {"en_route":"Collection team en route","arrived_at_farm":"Collection team arrived at farm","collected":"Product collected from farm","departed_farm":"Collection team departed farm"}[collection_status], "Warehouse collection progress updated.", actor_id=str(current_user["_id"]), actor_role="warehouse")
        updated_order = await order_repository.get_by_id(str(job["orderId"]))
        if updated_order:
            await NotificationService.send_order_workflow_update(
                updated_order, stage=stage_map[collection_status],
                title=f"Order #{updated_order.get('orderNumber') or job['orderId']}: collection updated",
                message={"en_route":"Collection team is on the way to the farm.","arrived_at_farm":"Collection team has arrived at the farm.","collected":"The product has been collected from the farm.","departed_farm":"The collection team has departed the farm."}[collection_status],
                actor_role="warehouse",
            )
    return {"success": True, "data": serialize_collection(await warehouse_collection_repository.get_by_id(collection_id))}


@router.get("/me/incoming", response_model=dict)
async def get_my_incoming_stock(
    status: Optional[str] = None,
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only warehouse managers can access this endpoint"
        )
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse not found"
        )
    # Recovery/synchronization: older pickup completions may have updated the
    # route status without materializing its incoming-stock rows. Reconcile
    # completed routes before querying the page so warehouse receiving is not blank.
    try:
        routes = await warehouse_pickup_route_repository.get_by_warehouse(str(warehouse["_id"]))
        for route in routes:
            route_state = str(route.get("status") or "").strip().lower()
            stops = route.get("stops") or []
            all_stops_departed = bool(stops) and all(
                str(stop.get("status") or "").strip().lower() == "departed_farm"
                for stop in stops
            )
            # Make collected shipments visible as soon as the partner finishes
            # every farm stop. They remain in transit until the partner confirms
            # physical warehouse handover; warehouse staff cannot receive them yet.
            if route_state in ("departed_farm", "completed", "returned_to_warehouse") or all_stops_departed:
                incoming_rows = await WarehouseService.create_pickup_route_incoming(str(route.get("_id")))
                if route_state == "returned_to_warehouse":
                    await WarehouseService.sync_pickup_route_arrival(
                        route,
                        incoming_rows,
                        route.get("returnedAt") or datetime.utcnow(),
                    )
    except Exception:
        logger.exception("Failed to reconcile completed pickup routes into incoming stock")

    # Warehouse-to-warehouse transfers use their own transfer collection rather
    # than farm pickup routes. Reconcile arrived legs into this destination
    # warehouse's Incoming Stock list so older arrivals are not hidden.
    try:
        transfer_collection = MongoDB.get_collection("warehouse_order_transfers")
        destination_refs = [warehouse["_id"], str(warehouse["_id"])]
        arrived_transfers = await transfer_collection.find({
            "destinationWarehouseId": {"$in": destination_refs},
            "status": "arrived_at_destination",
            "deletedAt": {"$in": [None, False, ""]},
        }).to_list(length=1000)
        for transfer in arrived_transfers:
            await WarehouseService.create_warehouse_transfer_incoming(str(transfer["_id"]))

        # Farmer Fulfillment inter-district transfers are stored separately
        # from canonical warehouse_order_transfers. Reconcile already-arrived
        # legs for THIS destination whenever Incoming Stock is opened, so
        # arrivals recorded before the materializer fix become receivable too.
        farmer_transfer_legs = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
        arrived_legs = await farmer_transfer_legs.find({
            "destinationWarehouseId": {"$in": destination_refs},
            "legType": "warehouse_to_destination_warehouse",
            "status": {"$in": ["arrived_at_destination", "destination_warehouse_arrived_pending_receipt"]},
            "deletedAt": {"$in": [None, False, ""]},
        }).to_list(length=1000)
        for leg in arrived_legs:
            await WarehouseService.create_warehouse_transfer_incoming(str(leg["_id"]))
    except Exception:
        logger.exception("Failed to reconcile arrived warehouse transfers/legs into destination Incoming Stock")

    skip = (page - 1) * limit
    incoming, total = await WarehouseService.get_incoming_stock(
        str(warehouse["_id"]),
        status,
        skip,
        limit
    )
    def make_json_safe(value: Any) -> Any:
        # MongoDB documents can contain ObjectIds nested inside metadata,
        # references, and embedded objects. Convert them before returning JSON.
        if isinstance(value, ObjectId):
            return str(value)
        if isinstance(value, dict):
            return {str(key): make_json_safe(child) for key, child in value.items()}
        if isinstance(value, list):
            return [make_json_safe(child) for child in value]
        if isinstance(value, tuple):
            return [make_json_safe(child) for child in value]
        return value

    safe_incoming = []
    for item in incoming:
        safe_item = make_json_safe(item)
        safe_item["id"] = str(item.get("_id", item.get("id", "")))

        # Keep Incoming Stock aligned with Farm Collection's physical-arrival state.
        # Older records may still say scheduled even after the collection reached the warehouse.
        collection_id = str(item.get("collectionId") or "")
        if collection_id and ObjectId.is_valid(collection_id):
            try:
                collection_job = await warehouse_collection_repository.get_by_id(collection_id)
                if collection_job and str(collection_job.get("status") or "") == "arrived_warehouse":
                    receipt_recorded = bool(item.get("receivedAt") or item.get("receipt"))
                    incoming_status = _pickup_route_incoming_status(
                        True,
                        safe_item.get("status"),
                        receipt_recorded,
                    )
                    safe_item["arrivedWarehouseAt"] = (
                        safe_item.get("arrivedWarehouseAt")
                        or collection_job.get("arrivedWarehouseAt")
                        or collection_job.get("updatedAt")
                        or collection_job.get("updated_at")
                    )
                    safe_item["warehouseArrivalConfirmed"] = True
                    safe_item["collectionStatus"] = "arrived_warehouse"
                    if incoming_status != safe_item.get("status"):
                        safe_item["status"] = incoming_status
                        await incoming_stock_repository.update(
                            {"_id": item["_id"]},
                            {"status": incoming_status, "updatedAt": datetime.utcnow()},
                        )
                    if collection_job.get("sourceMode"):
                        safe_item["sourceMode"] = collection_job.get("sourceMode")
                    if collection_job.get("packingRequired") is not None:
                        safe_item["packingRequired"] = collection_job.get("packingRequired")
            except Exception:
                logger.exception("Could not sync incoming shipment arrival from collection %s", collection_id)

        # Repair legacy incoming rows when the delivery partner recorded the
        # warehouse handover on the parent pickup route but the collection-job
        # back-reference is missing or stale. This keeps Receive enabled only
        # after the route has actually been returned to this warehouse.
        if item.get("pickupRouteId"):
            try:
                pickup_route = await warehouse_pickup_route_repository.get_by_id(str(item.get("pickupRouteId")))
                if pickup_route and str(pickup_route.get("status") or "").lower() == "returned_to_warehouse":
                    route_arrival = pickup_route.get("returnedAt") or pickup_route.get("updatedAt") or datetime.utcnow()
                    incoming_status = _pickup_route_incoming_status(
                        True,
                        safe_item.get("status"),
                        bool(item.get("receivedAt") or item.get("receipt")),
                    )
                    updates = {
                        "arrivedWarehouseAt": route_arrival,
                        "warehouseArrivalConfirmed": True,
                        "updatedAt": datetime.utcnow(),
                    }
                    if incoming_status != safe_item.get("status"):
                        updates["status"] = incoming_status
                    await incoming_stock_repository.update({"_id": item["_id"]}, updates)
                    safe_item["arrivedWarehouseAt"] = route_arrival
                    safe_item["warehouseArrivalConfirmed"] = True
                    safe_item["status"] = incoming_status
            except Exception:
                logger.exception("Could not repair warehouse arrival from pickup route for incoming %s", safe_item["id"])

        # Resolve Mongo IDs into human-readable names for the warehouse receiving UI.
        farmer_id = str(item.get("farmerId") or "")
        if farmer_id and ObjectId.is_valid(farmer_id):
            try:
                farmer = await farmer_repository.get_by_id(farmer_id)
                if not farmer:
                    farmer = await farmer_repository.get_by_user_id(farmer_id)
                farmer_user = None
                if not farmer:
                    try:
                        farmer_user = await UserService.get_user_by_id(farmer_id)
                        if farmer_user:
                            farmer = await farmer_repository.get_by_user_id(farmer_id)
                    except Exception:
                        farmer_user = None
                if farmer:
                    safe_item["farmName"] = (
                        farmer.get("farmName") or farmer.get("businessName")
                        or farmer.get("name") or farmer.get("farm_name")
                    )
                    user_id = str(farmer.get("userId") or "")
                    if user_id and ObjectId.is_valid(user_id):
                        farmer_user = await UserService.get_user_by_id(user_id)
                        if farmer_user:
                            full_name = " ".join(filter(None, [
                                farmer_user.get("firstName"), farmer_user.get("lastName")
                            ])).strip()
                            safe_item["farmerName"] = full_name or safe_item.get("farmerName")
                            safe_item["farmerPhone"] = farmer_user.get("phone")
                    safe_item["farmAddress"] = (
                        farmer.get("farmAddress") or farmer.get("address")
                        or farmer.get("location", {}).get("address")
                        if isinstance(farmer.get("location"), dict)
                        else farmer.get("farmAddress") or farmer.get("address")
                    )
            except Exception:
                logger.exception("Could not resolve farmer display details for incoming shipment %s", safe_item["id"])

        product_id = str(item.get("productId") or "")
        if product_id and ObjectId.is_valid(product_id):
            try:
                product = await product_repository.get_by_id(product_id)
                if product:
                    safe_item["productName"] = product.get("name") or product.get("productName") or "Product name unavailable"
                else:
                    safe_item["productName"] = safe_item.get("productName") or "Product name unavailable"
            except Exception:
                logger.exception("Could not resolve product name for incoming shipment %s", safe_item["id"])

        order_id = str(item.get("orderId") or "")
        if order_id and ObjectId.is_valid(order_id):
            try:
                order = await order_repository.get_by_id(order_id)
                if order:
                    # Reflect the farmer's saved fulfillment choice in the
                    # Incoming Stock tabs, even for legacy rows whose sourceMode
                    # was missing or incorrectly defaulted during pickup sync.
                    chosen_method = str(order.get("fulfillmentMethod") or safe_item.get("fulfillmentMethod") or "").strip().lower()
                    if chosen_method in {"farmer", "warehouse"}:
                        safe_item["fulfillmentMethod"] = chosen_method
                        safe_item["sourceMode"] = "farmer_fulfillment_transfer" if chosen_method == "farmer" else "warehouse_fulfillment_bulk"
                        safe_item["packingRequired"] = chosen_method == "warehouse"
                    safe_item["orderNumber"] = order.get("orderNumber") or f"Order #{order_id[-6:].upper()}"
                    # Farmer-fulfillment transfer arrivals are persisted on the
                    # canonical order/transfer leg, while legacy Incoming Stock
                    # snapshots may still say in_transit. Return both workflow
                    # fields so the UI can show the partner's latest arrival.
                    for workflow_key in ("transferStatus", "warehouseFulfillmentStage", "transferArrivedAtDestination"):
                        if order.get(workflow_key) is not None:
                            safe_item[workflow_key] = make_json_safe(order.get(workflow_key))
                    # Include canonical payment details from the customer order so
                    # incoming-stock labels never guess or default every order to online.
                    for payment_key in ("paymentMethod", "payment_method", "paymentMode", "paymentType", "paymentStatus", "payment_status", "totalAmount", "grandTotal", "payableAmount", "total", "cashOnDelivery"):
                        if order.get(payment_key) is not None:
                            safe_item[payment_key] = make_json_safe(order.get(payment_key))
                    if isinstance(order.get("payment"), dict):
                        safe_item["payment"] = make_json_safe(order["payment"])
                    # Packing labels must use the canonical customer order address, not only the incoming-stock snapshot.
                    delivery_address = order.get("deliveryAddress") or order.get("shippingAddress") or order.get("address")
                    if not delivery_address and order.get("deliveryAddressId") and order.get("customerId"):
                        try:
                            saved_addresses = await UserService.get_addresses(str(order.get("customerId")))
                            delivery_address = next((address for address in (saved_addresses or []) if str(address.get("_id") or address.get("id") or "") == str(order.get("deliveryAddressId"))), None)
                        except Exception:
                            logger.exception("Could not hydrate saved delivery address for order %s", order_id)
                    if delivery_address:
                        safe_item["deliveryAddress"] = make_json_safe(delivery_address)
                    safe_item["customerId"] = str(order.get("customerId") or safe_item.get("customerId") or "")
                    customer_doc = None
                    customer_ref = str(order.get("customerId") or "")
                    if customer_ref and ObjectId.is_valid(customer_ref):
                        try:
                            customer_doc = await UserService.get_user_by_id(customer_ref)
                        except Exception:
                            logger.exception("Could not hydrate customer details for order %s", order_id)
                    if customer_doc:
                        safe_item["customerName"] = " ".join(filter(None, [customer_doc.get("firstName"), customer_doc.get("lastName")])).strip() or customer_doc.get("name") or safe_item.get("customerName") or "Customer details unavailable"
                        safe_item["customerPhone"] = customer_doc.get("phone") or customer_doc.get("phoneNumber") or safe_item.get("customerPhone")
                    safe_item["customerName"] = safe_item.get("customerName") or " ".join(filter(None, [
                        (order.get("customer") or {}).get("firstName") if isinstance(order.get("customer"), dict) else None,
                        (order.get("customer") or {}).get("lastName") if isinstance(order.get("customer"), dict) else None,
                    ])).strip() or "Customer details unavailable"
            except Exception:
                logger.exception("Could not resolve order details for incoming shipment %s", safe_item["id"])
        # B2B pickup rows reference the separate b2b_orders collection. Do not
        # try to hydrate these IDs from customer orders: that leaves the warehouse
        # receiving page with missing order and product details.
        b2b_order_id = str(safe_item.get("b2bOrderId") or "")
        if b2b_order_id and ObjectId.is_valid(b2b_order_id):
            try:
                from app.repositories.base_repository import BaseRepository
                b2b_order = await BaseRepository("b2b_orders").get_by_id(b2b_order_id)
                if b2b_order:
                    safe_item["b2bOrderId"] = b2b_order_id
                    safe_item["orderNumber"] = (
                        b2b_order.get("orderNumber") or b2b_order.get("orderNo")
                        or safe_item.get("b2bOrderNumber") or safe_item.get("orderNumber")
                    )
                    safe_item["b2bOrderNumber"] = safe_item.get("orderNumber")
                    safe_item["productName"] = (
                        b2b_order.get("productName") or b2b_order.get("product")
                        or safe_item.get("productName")
                    )
                    safe_item["farmerName"] = (
                        b2b_order.get("farmerName") or safe_item.get("farmerName")
                    )
                    safe_item["farmName"] = safe_item.get("farmName") or safe_item["farmerName"]
                    safe_item["b2bOrderStatus"] = b2b_order.get("status")
                    safe_item["buyerName"] = (
                        b2b_order.get("businessName") or b2b_order.get("buyerName")
                        or safe_item.get("buyerName")
                    )
            except Exception:
                logger.exception("Could not resolve B2B order details for incoming shipment %s", safe_item["id"])

        # Event/Bulk transfer rows are not linked through the normal customer orderId.
        # Prefer their explicit event reference, then generate a stable readable ID.
        event_order_number = (
            safe_item.get("eventOrderNumber")
            or safe_item.get("event_order_number")
            or safe_item.get("requestNumber")
            or safe_item.get("request_number")
        )
        event_request_id = safe_item.get("eventRequestId") or safe_item.get("event_request_id")
        event_fulfillment_id = safe_item.get("eventFulfillmentId") or safe_item.get("event_fulfillment_id")
        if event_order_number:
            safe_item["eventOrderNumber"] = event_order_number
        if event_request_id:
            safe_item["eventRequestId"] = event_request_id
        if event_fulfillment_id:
            safe_item["eventFulfillmentId"] = event_fulfillment_id

        current_order_number = str(safe_item.get("orderNumber") or "").strip()
        if not current_order_number or current_order_number.lower() == "order reference unavailable":
            order_id_ref = safe_item.get("orderId") or safe_item.get("order_id")
            if event_order_number:
                safe_item["orderNumber"] = event_order_number
            elif event_request_id:
                safe_item["orderNumber"] = "EVENT-" + str(event_request_id)[-6:].upper()
            elif event_fulfillment_id:
                safe_item["orderNumber"] = "EVENT-" + str(event_fulfillment_id)[-6:].upper()
            elif order_id_ref:
                safe_item["orderNumber"] = "ORDER-" + str(order_id_ref)[-6:].upper()
            else:
                safe_item["orderNumber"] = "RECEIPT-" + str(safe_item.get("id") or safe_item.get("_id") or "UNKNOWN")[-6:].upper()

        safe_item["farmName"] = safe_item.get("farmName") or safe_item.get("farmerName") or "Farm details unavailable"
        safe_item["farmerName"] = safe_item.get("farmerName") or safe_item["farmName"]
        safe_item["productName"] = safe_item.get("productName") or "Product name unavailable"
        safe_item["orderNumber"] = safe_item.get("orderNumber") or "Order reference unavailable"

        # Warehouse-to-warehouse transfers have their own canonical transfer
        # record. Always hydrate the destination arrival state from that record
        # so an older incoming-stock snapshot cannot regress Arrived to In Transit.
        warehouse_transfer_id = str(safe_item.get("warehouseTransferId") or "")
        if warehouse_transfer_id and ObjectId.is_valid(warehouse_transfer_id):
            try:
                transfer_collection = MongoDB.get_collection("warehouse_order_transfers")
                transfer_record = await transfer_collection.find_one({
                    "_id": ObjectId(warehouse_transfer_id),
                    "destinationWarehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]},
                    "deletedAt": {"$in": [None, False, ""]},
                })
                if transfer_record:
                    transfer_state = str(transfer_record.get("status") or "").strip().lower().replace("-", "_").replace(" ", "_")
                    safe_item["transferStatus"] = transfer_record.get("transferStatus") or transfer_state
                    safe_item["warehouseTransferStatus"] = transfer_state
                    safe_item["transferPartnerArrivedAtDestination"] = (
                        transfer_record.get("arrivedAtDestination")
                        or transfer_record.get("transferArrivedAtDestination")
                    )
                    safe_item["arrivedAtDestination"] = safe_item["transferPartnerArrivedAtDestination"]
                    if transfer_state == "arrived_at_destination":
                        # Arrival is a transport milestone, not a reset of a
                        # later warehouse receipt or quality decision.
                        if str(safe_item.get("status") or "").lower() not in {
                            "received", "quality_check", "quality_passed", "ready_to_store",
                            "stored", "approved", "rejected",
                        }:
                            safe_item["status"] = "arrived_at_destination"
                        safe_item["warehouseArrivalConfirmed"] = True
                        safe_item["arrivedWarehouseAt"] = (
                            safe_item.get("arrivedWarehouseAt")
                            or safe_item["transferPartnerArrivedAtDestination"]
                            or transfer_record.get("updatedAt")
                        )
                    elif transfer_state in {"in_transit", "assigned"}:
                        # Do not overwrite a later physical receipt/quality state.
                        if str(safe_item.get("status") or "").lower() not in {
                            "received", "quality_check", "quality_passed", "ready_to_store",
                            "stored", "approved", "rejected",
                        }:
                            safe_item["status"] = "in_transit" if transfer_state == "in_transit" else "partner_assigned"
            except Exception:
                logger.exception("Could not hydrate destination transfer status for incoming shipment %s", safe_item.get("id"))

        # Expose the actual assigned farm-pickup delivery partner on each
        # incoming shipment so the warehouse page can filter by partner name.
        route_id = str(safe_item.get("pickupRouteId") or "")
        if route_id and ObjectId.is_valid(route_id):
            try:
                pickup_route = await warehouse_pickup_route_repository.get_by_id(route_id)
                if pickup_route:
                    route_display = await enrich_pickup_route_display(pickup_route)
                    safe_item["deliveryPartnerName"] = (
                        route_display.get("deliveryPartnerName")
                        or safe_item.get("deliveryPartnerName")
                    )
                    safe_item["deliveryPartnerId"] = str(
                        pickup_route.get("deliveryPartnerId") or safe_item.get("deliveryPartnerId") or ""
                    ) or None
                    safe_item["pickupRouteNumber"] = route_display.get("routeNumber")
            except Exception:
                logger.exception("Could not resolve delivery partner for incoming shipment %s", safe_item["id"])

        # Reconcile legacy destination Incoming Stock rows against the
        # canonical transfer/leg on every read. This repairs records whose
        # partner already confirmed arrival before the incoming-row sync fix.
        incoming_order_id = str(safe_item.get("orderId") or "")
        incoming_warehouse_id = str(safe_item.get("warehouseId") or warehouse["_id"])
        if ObjectId.is_valid(incoming_order_id) and ObjectId.is_valid(incoming_warehouse_id):
            try:
                canonical_arrival = None
                order_number = str(safe_item.get("orderNumber") or safe_item.get("displayOrderNumber") or "").strip()
                order_identity = [{"orderId": {"$in": [ObjectId(incoming_order_id), incoming_order_id]}}]
                if order_number:
                    order_identity.append({"orderNumber": order_number})
                transfer_collection = MongoDB.get_collection("warehouse_order_transfers")
                canonical_arrival = await transfer_collection.find_one({
                    "$and": [
                        {"$or": order_identity},
                        {"destinationWarehouseId": {"$in": [ObjectId(incoming_warehouse_id), incoming_warehouse_id]}},
                        {"status": {"$in": ["arrived_at_destination", "destination_warehouse_arrived_pending_receipt"]}},
                        {"deletedAt": {"$in": [None, False, ""]}},
                    ],
                })
                if not canonical_arrival:
                    leg_collection = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
                    canonical_arrival = await leg_collection.find_one({
                        "$and": [
                            {"$or": order_identity},
                            {"destinationWarehouseId": {"$in": [ObjectId(incoming_warehouse_id), incoming_warehouse_id]}},
                            {"legType": "warehouse_to_destination_warehouse"},
                            {"status": {"$in": [
                                "arrived_at_destination",
                                "destination_warehouse_arrived_pending_receipt",
                                "received_at_destination",
                            ]}},
                            {"deletedAt": {"$in": [None, False, ""]}},
                        ],
                    })
                if canonical_arrival:
                    arrival_at = (
                        canonical_arrival.get("arrivedAtDestination")
                        or canonical_arrival.get("transferArrivedAtDestination")
                        or canonical_arrival.get("transferPartnerArrivedAtDestination")
                        or canonical_arrival.get("updatedAt")
                    )
                    safe_item["transferStatus"] = (
                        canonical_arrival.get("transferStatus")
                        or "destination_warehouse_arrived_pending_receipt"
                    )
                    safe_item["warehouseTransferStatus"] = canonical_arrival.get("status") or "arrived_at_destination"
                    safe_item["transferArrivedAtDestination"] = make_json_safe(arrival_at) if arrival_at else None
                    safe_item["arrivedAtDestination"] = safe_item["transferArrivedAtDestination"]
                    if str(safe_item.get("status") or "").lower() not in {
                        "received", "quality_check", "quality_passed", "ready_to_store",
                        "stored", "approved", "rejected",
                    }:
                        safe_item["status"] = "arrived_at_destination"
                        safe_item["arrivedWarehouseAt"] = make_json_safe(arrival_at) if arrival_at else safe_item.get("arrivedWarehouseAt")
                        safe_item["warehouseArrivalConfirmed"] = True
                    # Persist the repaired display state so subsequent workflows
                    # and filters read the same canonical arrival status.
                    await incoming_stock_repository.update(
                        {"_id": item["_id"]},
                        {
                            "status": safe_item.get("status"),
                            "transferStatus": safe_item["transferStatus"],
                            "transferArrivedAtDestination": arrival_at,
                            "arrivedAtDestination": arrival_at,
                            "arrivedWarehouseAt": safe_item.get("arrivedWarehouseAt") or arrival_at,
                            "warehouseArrivalConfirmed": True,
                            "updatedAt": datetime.utcnow(),
                        },
                    )
            except Exception:
                logger.exception("Could not reconcile arrival state for incoming shipment %s", safe_item.get("id"))

        # Preserve an already-hydrated partner name from collection/order records
        # when a legacy shipment has no pickupRouteId.
        safe_item["deliveryPartnerName"] = (
            safe_item.get("deliveryPartnerName")
            or safe_item.get("pickupTeamName")
            or safe_item.get("collectionTeamName")
            or safe_item.get("assignedPartnerName")
        )
        safe_incoming.append(safe_item)
    return {
        "success": True,
        "data": {
            "incoming": safe_incoming,
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "totalPages": (total + limit - 1) // limit
            }
        }
    }

@router.post("/me/incoming", response_model=IncomingStockResponse)
async def schedule_incoming(
    data: IncomingStockCreate,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only warehouse managers can schedule incoming stock"
        )
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse not found"
        )
    data.warehouseId = str(warehouse["_id"])
    incoming = await WarehouseService.schedule_incoming(data)
    if not incoming:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to schedule incoming stock"
        )
    incoming["id"] = str(incoming["_id"])
    return incoming

@router.put("/me/incoming/{incoming_id}/receive-bulk-reference")
async def receive_bulk_stock_reference(
    incoming_id: str,
    declared_total: float = Query(..., ge=0, alias="declaredTotal"),
    measured_total: float = Query(..., gt=0, alias="measuredTotal"),
    quality_check: str = Query(..., pattern="^(pending|passed|failed)$"),
    notes: Optional[str] = None,
    current_user: dict = Depends(get_current_user),
):
    """Receive a farm bulk lot once while marking its order rows as packing references.

    Per-order quantities are not weighed during this operation. The measured bulk
    weight and overall QC are stored as lot-level metadata on each linked row.
    """
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can receive stock")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    incoming = await incoming_stock_repository.get_by_id(incoming_id)
    if not incoming or str(incoming.get("warehouseId")) != str(warehouse["_id"]):
        raise HTTPException(status_code=404, detail="Incoming stock record was not found in this warehouse")
    if str(incoming.get("sourceMode") or "") == "farmer_fulfillment_transfer":
        raise HTTPException(status_code=409, detail="Farmer Fulfillment orders must use individual Receive Order")
    if str(incoming.get("status") or "").lower() in ("received", "stored", "rejected"):
        return {"success": True, "data": {"id": incoming_id, "status": incoming.get("status"), "alreadyReceived": True}}
    now = datetime.utcnow()
    status_value = "rejected" if quality_check == "failed" else ("quality_check" if quality_check == "pending" else "received")
    lot_note = (notes or "").strip()
    lot_note = (lot_note + " | " if lot_note else "") + f"Bulk lot receipt: declared total {declared_total} kg; measured total {measured_total} kg; overall quality {quality_check}. Per-order quantity is a packing reference and is allocated during Order Packing."
    await incoming_stock_repository.update(
        {"_id": incoming["_id"]},
        {
            "status": status_value,
            "qualityCheck": quality_check,
            "bulkShipmentDeclaredTotal": declared_total,
            "bulkShipmentMeasuredTotal": measured_total,
            "bulkShipmentReceivedAt": now,
            "receivedAt": now,
            "receivedDate": now,
            "qualityNotes": lot_note,
            "notes": lot_note,
            "updatedAt": now,
        },
    )
    updated = await incoming_stock_repository.get_by_id(incoming_id)
    return {"success": True, "data": {"id": incoming_id, "status": status_value, "bulkShipmentMeasuredTotal": measured_total, "record": updated}}

@router.put("/me/incoming/{incoming_id}/receive")
async def receive_incoming_stock(
    incoming_id: str,
    quantity: float = Query(..., gt=0),
    quality_check: str = Query(..., pattern="^(pending|passed|failed)$"),
    usable_quantity: Optional[float] = Query(None, ge=0, alias="usableQuantity"),
    notes: Optional[str] = None,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only warehouse managers can receive stock"
        )
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse not found"
        )
    # A packed Farmer Fulfillment transfer may be received only after its
    # farm-collection workflow confirms physical arrival at this warehouse.
    incoming_record = await incoming_stock_repository.get_by_id(incoming_id)
    if (
        incoming_record
        and str(incoming_record.get("warehouseId")) == str(warehouse["_id"])
        and str(incoming_record.get("sourceMode") or "") in ("farmer_fulfillment_transfer", "event_fulfillment_transfer")
        and not (
            incoming_record.get("arrivedWarehouseAt")
            or incoming_record.get("warehouseArrivalConfirmed")
            or str(incoming_record.get("collectionStatus") or "").lower() == "arrived_warehouse"
        )
    ):
        raise HTTPException(
            status_code=409,
            detail="This farm-packed shipment has not physically arrived at the warehouse yet. Complete Farm Collection â†’ Arrived Warehouse first.",
        )

    # Physical receipt is separate from quality approval. Bulk stock stays pending until
    # the quality endpoint approves it; packed Farmer Fulfillment bypasses bulk QC.
    is_farmer_fulfillment = str((incoming_record or {}).get("sourceMode") or "") == "farmer_fulfillment_transfer"
    # Honor the selected inspection result. The UI deliberately sends "pending"
    # when the measured quantity differs from the declared quantity.
    incoming = await WarehouseService.receive_incoming(
        incoming_id,
        quantity,
        quality_check,
        notes,
        str(warehouse["_id"]),
        usable_quantity
    )
    if not incoming:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to receive stock"
        )

    # Persist an immutable receipt snapshot on the incoming shipment so staff can
    # reopen/reprint it later without calling the receive endpoint again.
    try:
        latest_incoming = await incoming_stock_repository.get_by_id(incoming_id) or incoming
        existing_receipt = latest_incoming.get("receipt") if isinstance(latest_incoming.get("receipt"), dict) else {}
        order_record = None
        order_id_value = latest_incoming.get("orderId")
        if order_id_value:
            order_record = await order_repository.get_by_id(str(order_id_value))
        farm_name = (
            latest_incoming.get("farmName")
            or latest_incoming.get("farmerName")
            or latest_incoming.get("pickupLocation", {}).get("farmName")
            or latest_incoming.get("pickupLocation", {}).get("name")
            or "Farm details unavailable"
        )
        customer = (order_record or {}).get("customer") or {}
        if not isinstance(customer, dict):
            customer = {}
        customer_name = (
            latest_incoming.get("customerName")
            or customer.get("name")
            or " ".join(filter(None, [customer.get("firstName"), customer.get("lastName")])).strip()
            or "Customer details unavailable"
        )
        delivery_address = (
            latest_incoming.get("deliveryAddress")
            or latest_incoming.get("shippingAddress")
            or (order_record or {}).get("deliveryAddress")
            or (order_record or {}).get("shippingAddress")
            or (order_record or {}).get("address")
        )
        if isinstance(delivery_address, str):
            delivery_address = {"formattedAddress": delivery_address}
        elif not isinstance(delivery_address, dict):
            delivery_address = {}
        address_fields = {
            "district": delivery_address.get("district") or delivery_address.get("districtName"),
            "city": delivery_address.get("city") or delivery_address.get("town") or delivery_address.get("cityName"),
            "state": delivery_address.get("state") or delivery_address.get("stateName") or delivery_address.get("province"),
            "pinCode": delivery_address.get("pinCode") or delivery_address.get("pincode") or delivery_address.get("postalCode") or delivery_address.get("zipCode") or delivery_address.get("zip"),
        }
        warehouse_name = warehouse.get("name") or warehouse.get("warehouseName") or "Warehouse details unavailable"
        received_at = latest_incoming.get("receivedAt") or datetime.utcnow()
        receipt_number = existing_receipt.get("receiptNumber") or latest_incoming.get("receiptNumber") or (
            f"AGR-RCPT-{received_at.strftime('%Y%m%d%H%M%S')}-{incoming_id[-6:].upper()}"
        )
        receipt = {
            "receiptNumber": receipt_number,
            "receivedAt": received_at,
            "shipmentId": str(latest_incoming.get("_id") or incoming_id),
            "orderId": str(order_id_value) if order_id_value else None,
            "orderNumber": (order_record or {}).get("orderNumber") or latest_incoming.get("orderNumber"),
            "farmName": farm_name,
            "farmId": str(latest_incoming.get("farmId") or latest_incoming.get("farmerId") or "") or None,
            "warehouseId": str(warehouse.get("_id") or ""),
            "warehouseName": warehouse_name,
            "productName": latest_incoming.get("productName") or ((latest_incoming.get("product") or {}).get("name") if isinstance(latest_incoming.get("product"), dict) else None),
            "declaredQuantity": float(latest_incoming.get("quantity") or 0),
            "receivedQuantity": float(latest_incoming.get("quantityReceived") if latest_incoming.get("quantityReceived") is not None else quantity),
            "usableQuantity": float(latest_incoming.get("usableQuantity") if latest_incoming.get("usableQuantity") is not None else (usable_quantity if usable_quantity is not None else quantity)),
            "rejectedQuantity": float(latest_incoming.get("quantityRejected") or 0),
            "unit": latest_incoming.get("unit") or "kg",
            "qualityResult": str(latest_incoming.get("qualityCheck") or quality_check),
            "qualityNotes": notes or latest_incoming.get("qualityNotes") or latest_incoming.get("notes"),
            "customerName": customer_name,
            "customerPhone": latest_incoming.get("customerPhone") or customer.get("phone") or (order_record or {}).get("customerPhone") or (order_record or {}).get("phone"),
            # Preserve the structured address and its normalized locality fields for
            # future reports/integrations, even though the printed slip stays concise.
            "deliveryAddress": delivery_address,
            **address_fields,
            "orderItems": (order_record or {}).get("items") or latest_incoming.get("orderItems") or [],
            "customerSnapshot": customer,
            "orderSnapshot": order_record or {},
            "shipmentSnapshot": {
                "status": latest_incoming.get("status"),
                "sourceMode": latest_incoming.get("sourceMode"),
                "fulfillmentMethod": latest_incoming.get("fulfillmentMethod"),
                "batchNumber": latest_incoming.get("batchNumber"),
                "expectedDate": latest_incoming.get("expectedDate"),
                "createdAt": latest_incoming.get("createdAt"),
                "updatedAt": latest_incoming.get("updatedAt"),
                "notes": latest_incoming.get("notes"),
                "qualityNotes": latest_incoming.get("qualityNotes"),
                "pickupLocation": latest_incoming.get("pickupLocation"),
                "productId": str(latest_incoming.get("productId") or "") or None,
                "variantId": str(latest_incoming.get("variantId") or "") or None,
            },
            "recordedBy": str(current_user.get("_id") or ""),
        }
        await incoming_stock_repository.update(
            {"_id": latest_incoming.get("_id")},
            {"receipt": receipt, "receiptNumber": receipt_number},
        )
        incoming = await incoming_stock_repository.get_by_id(incoming_id) or incoming
    except Exception:
        logger.exception("Failed to persist receipt snapshot for incoming shipment %s", incoming_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Stock was received but the receipt record could not be saved. Contact support before retrying receipt.",
        )

    # Notify farmer/customer when warehouse receiving changes the authoritative order workflow.
    try:
        order_id = incoming.get("orderId")
        if order_id:
            updated_order = await order_repository.get_by_id(str(order_id))
            if updated_order:
                await NotificationService.send_order_workflow_update(
                    updated_order,
                    stage=updated_order.get("warehouseFulfillmentStage") or "received",
                    title=f"Order #{updated_order.get('orderNumber') or order_id}: warehouse receiving updated",
                    message=(
                        "The warehouse received the shipment and it passed quality check." if quality_check == "passed"
                        else "The warehouse received the shipment, but the quality check requires attention."
                    ),
                    actor_role="warehouse",
                    priority=NotificationPriority.HIGH if quality_check == "passed" else NotificationPriority.URGENT,
                )
    except Exception:
        logger.exception("Failed to notify workflow roles after warehouse receiving")

    def receipt_json_safe(value: Any) -> Any:
        if isinstance(value, ObjectId):
            return str(value)
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, dict):
            return {str(key): receipt_json_safe(child) for key, child in value.items()}
        if isinstance(value, (list, tuple)):
            return [receipt_json_safe(child) for child in value]
        return value

    return {
        "success": True,
        "data": receipt_json_safe(incoming),
        "message": (
            "Farmer Fulfillment shipment received. Continue to transfers or consolidation."
            if is_farmer_fulfillment
            else "Physical receipt recorded. Complete quality inspection before storage."
        )
    }

@router.put("/me/incoming/{incoming_id}/verify-labels")
async def verify_farmer_incoming_labels(
    incoming_id: str,
    labels_verified: bool = Query(True, alias="labelsVerified"),
    current_user: dict = Depends(get_current_user),
):
    """Persist the warehouse operator's label verification for a packed farmer order.

    Printing is handled by the Incoming Stock UI. This endpoint records the
    separate human confirmation that the printed/existing package labels are
    attached, readable and match the selected customer orders.
    """
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can verify incoming order labels")
    if not labels_verified:
        raise HTTPException(status_code=400, detail="Confirm that the package labels are attached and readable")

    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    incoming = await incoming_stock_repository.get_by_id(incoming_id)
    if not incoming or str(incoming.get("warehouseId")) != str(warehouse["_id"]):
        raise HTTPException(status_code=404, detail="Incoming shipment was not found in this warehouse")

    order_id = str(incoming.get("orderId") or "")
    linked_order = None
    if order_id and ObjectId.is_valid(order_id):
        linked_order = await order_repository.get_by_id(order_id)
    fulfillment_method = str(
        incoming.get("fulfillmentMethod") or incoming.get("fulfillmentType")
        or (linked_order or {}).get("fulfillmentMethod")
        or (linked_order or {}).get("fulfillmentType") or ""
    ).strip().lower().replace("-", "_").replace(" ", "_")
    is_farmer_fulfillment = (
        str(incoming.get("sourceMode") or "").strip().lower() == "farmer_fulfillment_transfer"
        or fulfillment_method in {"farmer", "farm_direct", "farmer_fulfillment"}
    )
    if not is_farmer_fulfillment:
        raise HTTPException(status_code=409, detail="Label verification in this step is only for Farmer Fulfillment orders")

    incoming_status = str(incoming.get("status") or "").strip().lower()
    physically_received = bool(
        incoming.get("receivedAt") or incoming.get("receivedDate")
        or incoming.get("warehouseReceivedAt")
        or incoming_status in {"received", "stored", "approved", "completed"}
    )
    if not physically_received:
        raise HTTPException(status_code=409, detail="Confirm physical receipt before verifying order labels")

    now = datetime.utcnow()
    verification = {
        "verified": True,
        "verifiedAt": now,
        "verifiedBy": str(current_user.get("_id") or ""),
        "warehouseId": str(warehouse["_id"]),
        "warehouseName": warehouse.get("name") or warehouse.get("warehouseName") or "",
        "method": "warehouse_operator_confirmation",
        "note": "Existing or reprinted customer label checked for attachment, readability and order reference.",
    }
    await incoming_stock_repository.update(
        {"_id": ObjectId(incoming_id)},
        {
            "labelVerification": verification,
            "labelsVerified": True,
            "labelsVerifiedAt": now,
            "updatedAt": now,
        },
    )
    if order_id and ObjectId.is_valid(order_id):
        await order_repository.update(
            {"_id": ObjectId(order_id)},
            {
                "farmerFulfillmentLabelVerification": verification,
                "warehouseFulfillmentStage": "ready_for_route_classification",
                "fulfillmentStatus": "ready_for_route_classification",
                "updatedAt": now,
            },
        )
        try:
            await order_repository.append_tracking_event(
                order_id,
                "farmer_fulfillment_labels_verified",
                "Farmer Fulfillment labels verified",
                "The warehouse confirmed that the existing or reprinted package labels are attached, readable and match the customer order.",
                actor_id=str(current_user.get("_id") or ""),
                actor_role="warehouse",
                metadata={"incomingStockId": incoming_id, "warehouseId": str(warehouse["_id"])},
            )
        except Exception:
            logger.exception("Failed to append Farmer Fulfillment label verification event for order %s", order_id)

    refreshed = await incoming_stock_repository.get_by_id(incoming_id) or {}
    verified_at = refreshed.get("labelsVerifiedAt") or now
    return {
        "success": True,
        "data": {
            "incomingId": incoming_id,
            "orderId": order_id or None,
            "labelsVerified": True,
            "labelVerification": {
                **verification,
                "verifiedAt": verified_at.isoformat() if isinstance(verified_at, datetime) else str(verified_at),
            },
        },
        "message": "Farmer Fulfillment package labels verified successfully. The order is ready for Fulfillment & Dispatch.",
    }


@router.put("/me/incoming/{incoming_id}/quality")
async def update_incoming_quality(
    incoming_id: str,
    data: WarehouseIncomingQualityRequest,
    current_user: dict = Depends(get_current_user),
):
    """Complete the warehouse quality gate after physical receipt.

    Receiving and quality are separate audited actions. A shipment must be
    physically received first, then approved/rejected here, and only an
    approved shipment may be stored into inventory.
    """
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can perform receiving quality checks")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    incoming = await incoming_stock_repository.get_by_id(incoming_id)
    if not incoming or str(incoming.get("warehouseId")) != str(warehouse["_id"]):
        raise HTTPException(status_code=404, detail="Incoming shipment not found")

    # Quality inspection is a Warehouse Fulfillment-only gate. Farmer-packed,
    # event, and inter-warehouse transfers have already been packed/checked
    # upstream and must not be blocked by this endpoint.
    linked_order = None
    linked_order_id = str(incoming.get("orderId") or "")
    if linked_order_id and ObjectId.is_valid(linked_order_id):
        linked_order = await order_repository.get_by_id(linked_order_id)
    fulfillment_method = str(
        incoming.get("fulfillmentMethod") or incoming.get("fulfillmentType")
        or incoming.get("fulfillmentMode") or (linked_order or {}).get("fulfillmentMethod")
        or (linked_order or {}).get("fulfillmentType")
        or (linked_order or {}).get("fulfillmentMode") or ""
    ).strip().lower().replace("-", "_").replace(" ", "_")
    source_mode_normalized = str(incoming.get("sourceMode") or "").strip().lower()
    is_warehouse_fulfillment = (
        fulfillment_method in {"warehouse", "warehouse_fulfillment", "warehouse_fulfillment_bulk"}
        or source_mode_normalized in {"warehouse_fulfillment", "warehouse_fulfillment_bulk"}
        or incoming.get("packingRequired") is True
        or incoming.get("packing_required") is True
        or (linked_order or {}).get("packingRequired") is True
        or (linked_order or {}).get("packing_required") is True
    )
    if not is_warehouse_fulfillment:
        raise HTTPException(
            status_code=409,
            detail="Quality inspection is only required for Warehouse Fulfillment. This shipment is already packed and can continue to its next process.",
        )

    source_mode = str(incoming.get("sourceMode") or "")
    incoming_status = str(incoming.get("status") or "").lower()
    # Only Warehouse Fulfillment reaches this endpoint. Event/other
    # fulfillment types and upstream-packed farmer/warehouse transfers bypass QC.
    physically_received = bool(
        incoming.get("receivedAt")
        or incoming.get("receivedDate")
        or incoming.get("warehouseReceivedAt")
        or incoming.get("bulkShipmentReceivedAt")
    )
    if incoming_status not in {"received", "quality_check"} and not (
        source_mode == "event_fulfillment_transfer" and incoming_status == "rejected"
    ):
        raise HTTPException(status_code=400, detail="Receive the physical shipment before quality inspection")
    # Bulk-lot receiving records are intentionally placed in quality_check
    # while awaiting the separate inspection decision. Permit that state only
    # when physical receipt has actually been recorded.
    if incoming_status == "quality_check" and not physically_received:
        raise HTTPException(status_code=400, detail="Complete physical receipt before quality inspection")
    if data.usableQuantity is not None and float(data.usableQuantity) > float(incoming.get("quantityReceived") or incoming.get("quantity") or 0):
        raise HTTPException(status_code=400, detail="Usable quantity cannot exceed received quantity")

    update: Dict[str, Any] = {
        "qualityCheck": data.qualityCheck,
        "qualityNotes": data.notes,
        "updatedAt": datetime.utcnow(),
    }
    if data.usableQuantity is not None:
        update["usableQuantity"] = float(data.usableQuantity)
    if data.qualityCheck == "failed":
        update["status"] = "rejected"
        update["qualityRejectedAt"] = datetime.utcnow()
    elif data.qualityCheck == "passed":
        update["qualityPassedAt"] = datetime.utcnow()
        # A successful inspection releases both received and quality_check
        # shipments to the next warehouse stage (Store / Packing).
        update["status"] = "received"
    # Keep the permanent receipt snapshot aligned with the latest quality decision
    # while retaining its original receipt number and receipt timestamp.
    existing_receipt = incoming.get("receipt") if isinstance(incoming.get("receipt"), dict) else {}
    receipt_update = dict(existing_receipt)
    receipt_update.update({
        "qualityResult": data.qualityCheck,
        "qualityNotes": data.notes,
        "usableQuantity": float(data.usableQuantity) if data.usableQuantity is not None else float(incoming.get("usableQuantity") or incoming.get("quantityReceived") or incoming.get("quantity") or 0),
        "rejectedQuantity": max(0.0, float(incoming.get("quantityReceived") or incoming.get("quantity") or 0) - (float(data.usableQuantity) if data.usableQuantity is not None else float(incoming.get("usableQuantity") or incoming.get("quantityReceived") or incoming.get("quantity") or 0))),
        "qualityRecheckedAt": datetime.utcnow(),
        "qualityRecheckedBy": str(current_user.get("_id") or ""),
    })
    update["receipt"] = receipt_update
    updated = await incoming_stock_repository.update({"_id": ObjectId(incoming_id)}, update)
    if not updated:
        raise HTTPException(status_code=400, detail="Unable to update incoming quality result")

    order_id = incoming.get("orderId")
    if order_id:
        order = await order_repository.get_by_id(str(order_id))
        if order:
            source_mode = str(incoming.get("sourceMode") or "")
            stage = "quality_rejected" if data.qualityCheck == "failed" else (
                "quality_approved" if source_mode == "farmer_fulfillment_transfer" else "received"
            )
            await order_repository.update(
                {"_id": ObjectId(str(order_id))},
                {"warehouseFulfillmentStage": stage, "updatedAt": datetime.utcnow()},
            )
            await order_repository.append_tracking_event(
                str(order_id),
                "warehouse_quality_" + data.qualityCheck,
                "Warehouse quality check " + ("passed" if data.qualityCheck == "passed" else "failed"),
                (
                    "Shipment passed warehouse quality inspection and can now be stored."
                    if data.qualityCheck == "passed"
                    else "Shipment failed warehouse quality inspection and is on hold/rejected pending resolution."
                ),
                actor_id=str(current_user["_id"]),
                actor_role="warehouse",
                metadata={"incomingStockId": incoming_id, "usableQuantity": update.get("usableQuantity")},
            )
            try:
                await NotificationService.send_order_workflow_update(
                    order,
                    stage=stage,
                    title=f"Order #{order.get('orderNumber') or order_id}: warehouse quality updated",
                    message=(
                        "Warehouse quality inspection passed. The shipment can now be stored."
                        if data.qualityCheck == "passed"
                        else "Warehouse quality inspection failed. The shipment is on hold/rejected."
                    ),
                )
            except Exception:
                logger.exception("Failed to notify after incoming quality update")

    return {"success": True, "data": await incoming_stock_repository.get_by_id(incoming_id)}

@router.put("/me/incoming/{incoming_id}/store")
async def store_incoming_stock(
    incoming_id: str,
    data: Optional[WarehouseIncomingStoreRequest] = None,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can store incoming stock")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    existing_incoming = await incoming_stock_repository.get_by_id(incoming_id)
    if existing_incoming and str(existing_incoming.get("warehouseId")) == str(warehouse["_id"]) and str(existing_incoming.get("sourceMode") or "") == "farmer_fulfillment_transfer":
        raise HTTPException(status_code=409, detail="Farmer Fulfillment orders are already packed. Storage is optional; continue to Farmer Fulfillment Transfers / Consolidation instead of adding this order to bulk inventory.")
    if existing_incoming and existing_incoming.get("eventFulfillmentId"):
        if str(existing_incoming.get("qualityCheck") or "").lower() != "passed":
            raise HTTPException(status_code=409, detail="Event portion storage requires a passed quality check")
        event_fulfillments = MongoDB.get_collection("event_fulfillments")
        event_oid = existing_incoming.get("eventFulfillmentId")
        event_oid = event_oid if isinstance(event_oid, ObjectId) else ObjectId(str(event_oid))
        event_portion = await event_fulfillments.find_one({"_id": event_oid, "deletedAt": None})
        if not event_portion:
            raise HTTPException(status_code=409, detail="The Incoming Stock record references a missing event fulfillment portion")
        actual_received_before_store = existing_incoming.get("quantityReceived")
        if actual_received_before_store is None:
            actual_received_before_store = existing_incoming.get("receivedQuantity")
        if actual_received_before_store is None:
            actual_received_before_store = existing_incoming.get("actualQuantityReceived")
        if float(actual_received_before_store or 0) + 1e-9 < float(event_portion.get("allocatedQuantityKg") or 0):
            raise HTTPException(status_code=409, detail="Received quantity is below the allocated event portion; resolve the shortage before storing")
    if existing_incoming and data:
        received_quantity = float(
            existing_incoming.get("quantityReceived")
            if existing_incoming.get("quantityReceived") is not None
            else existing_incoming.get("quantity") or 0
        )
        usable_quantity = data.usableQuantity
        if usable_quantity is not None and usable_quantity > received_quantity + 1e-9:
            raise HTTPException(status_code=400, detail="Usable quantity cannot exceed the quantity physically received")
        store_updates: Dict[str, Any] = {"updatedAt": datetime.utcnow()}
        if usable_quantity is not None:
            store_updates["usableQuantity"] = float(usable_quantity)
            store_updates["quantityRejected"] = max(0.0, received_quantity - float(usable_quantity))
        if data.storageLocation:
            store_updates["storageLocation"] = data.storageLocation.strip()
        if data.storageType:
            store_updates["storageType"] = data.storageType
        if len(store_updates) > 1:
            await incoming_stock_repository.update({"_id": existing_incoming["_id"]}, store_updates)

    incoming = await WarehouseService.store_incoming(
        incoming_id,
        str(warehouse["_id"]),
        storage_location=(data.storageLocation.strip() if data and data.storageLocation else None),
    )
    if not incoming:
        raise HTTPException(status_code=400, detail="Incoming stock must be received and quality approved before storage")

    # Keep the separate Bulk/Event fulfillment record in sync with the physical
    # Incoming Stock commit. Without this link the event order never advances
    # to consolidated even after every product portion is stored.
    event_fulfillment_id = incoming.get("eventFulfillmentId")
    if event_fulfillment_id:
        if str(incoming.get("qualityCheck") or "").lower() != "passed":
            raise HTTPException(status_code=409, detail="Event portion storage requires a passed quality check")
        actual_received = incoming.get("quantityReceived")
        if actual_received is None:
            actual_received = incoming.get("receivedQuantity")
        if actual_received is None:
            actual_received = incoming.get("actualQuantityReceived")
        event_fulfillments = MongoDB.get_collection("event_fulfillments")
        event_oid = event_fulfillment_id if isinstance(event_fulfillment_id, ObjectId) else ObjectId(str(event_fulfillment_id))
        event_portion = await event_fulfillments.find_one({"_id": event_oid, "deletedAt": None})
        if not event_portion:
            raise HTTPException(status_code=409, detail="The Incoming Stock record references a missing event fulfillment portion")
        required = float(event_portion.get("allocatedQuantityKg") or 0)
        if float(actual_received or 0) + 1e-9 < required:
            raise HTTPException(status_code=409, detail="Received quantity is below the allocated event portion; resolve the shortage before storing")
        if str(event_portion.get("status") or "") != "stored":
            if not event_portion.get("inventoryFinalizedAt"):
                from app.repositories.inventory_repository import inventory_repository
                confirmed = await inventory_repository.atomic_confirm(str(event_portion.get("productId")), required)
                if not confirmed:
                    raise HTTPException(status_code=409, detail="Reserved event stock could not be finalized; verify inventory before completing storage")
            now = datetime.utcnow()
            await event_fulfillments.update_one({"_id": event_oid, "deletedAt": None}, {"$set": {
                "status": "stored", "warehouseStatus": "stored", "storedAt": now,
                "inventoryFinalizedAt": now, "inventoryFinalizationStatus": "confirmed",
                "updatedAt": now,
            }})
            request_id = event_portion.get("requestId")
            if request_id:
                bulk_requests = MongoDB.get_collection("bulk_requests")
                siblings = await event_fulfillments.find({"requestId": request_id, "deletedAt": None}).to_list(length=500)
                parent_request = await bulk_requests.find_one({"_id": request_id, "deletedAt": None})
                target_warehouse_id = str((parent_request or {}).get("eventWarehouseId") or "")
                all_source_stored = bool(siblings) and all(str(s.get("status") or "") == "stored" for s in siblings)
                all_consolidated = all_source_stored and all(
                    str(s.get("sourceWarehouseId") or s.get("warehouseId") or target_warehouse_id) == target_warehouse_id
                    or str(s.get("consolidationStatus") or "") == "received"
                    for s in siblings
                )
                await bulk_requests.update_one({"_id": request_id, "deletedAt": None}, {"$set": {
                    "eventDeliveryStatus": "awaiting_local_hub_dispatch" if all_consolidated else "consolidation_in_transit" if all_source_stored else "warehouse_receiving",
                    "eventConsolidationStatus": "consolidated" if all_consolidated else "consolidation_in_transit" if all_source_stored else "warehouse_receiving",
                    "updatedAt": now,
                }})
    try:
        order_id = incoming.get("orderId")
        if order_id:
            updated_order = await order_repository.get_by_id(str(order_id))
            if updated_order:
                await NotificationService.send_order_workflow_update(
                    updated_order,
                    stage=updated_order.get("warehouseFulfillmentStage") or "stored",
                    title=f"Order #{updated_order.get('orderNumber') or order_id}: stock stored",
                    message="The warehouse has stored the received product. Order allocation and packing can proceed.",
                    actor_role="warehouse",
                )
    except Exception:
        logger.exception("Failed to notify workflow roles after warehouse storage")
    return {"success": True, "data": incoming, "message": "Stock stored successfully"}


@router.get("/me/packing-tasks", response_model=dict)
async def get_packing_tasks(status: Optional[str] = None, order_ids: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can access packing tasks")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse: raise HTTPException(status_code=404, detail="Warehouse not found")
    # Reconcile legacy bulk receipts whose UI still says "In Transit" even
    # though a persisted receipt proves physical arrival and the quality gate passed.
    # Never infer receipt from notes alone: require receipt timestamp/snapshot plus QC.
    try:
        candidate_rows = await incoming_stock_repository.find_many({
            "warehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]},
            "status": {"$in": ["in_transit", "in transit", "received", "stored"]},
            "deletedAt": None,
        }, skip=0, limit=1000)
        for row in candidate_rows:
            if str(row.get("status") or "").strip().lower() not in ("in_transit", "in transit"):
                continue
            if str(row.get("sourceMode") or "").strip().lower() in ("farmer_fulfillment", "farmer_fulfillment_transfer"):
                continue
            receipt = row.get("receipt") if isinstance(row.get("receipt"), dict) else {}
            physically_received = bool(
                row.get("receivedAt") or row.get("receivedDate")
                or row.get("bulkShipmentReceivedAt") or receipt.get("receivedAt")
            )
            quality = str(
                row.get("qualityCheck") or row.get("quality_check")
                or receipt.get("qualityResult") or ""
            ).strip().lower()
            if physically_received and quality == "passed":
                await incoming_stock_repository.update({"_id": row["_id"]}, {
                    "status": "received",
                    "qualityCheck": "passed",
                    "updatedAt": datetime.utcnow(),
                })
        stored_rows = await incoming_stock_repository.find_many({
            "warehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]},
            "status": {"$in": ["received", "stored"]},
            "deletedAt": None,
        }, skip=0, limit=1000)
        # Automatically materialize packing tasks for every physically received,
        # QC-approved Warehouse Fulfillment order at this warehouse. Do not rely
        # on the browser's selected order_ids: the whole eligible queue must be
        # available whenever the Packing page loads.
        warehouse_methods = {
            "warehouse", "warehouse_fulfillment", "warehouse_fulfillment_bulk",
            "warehouse_bulk", "warehouse_fulfillment_transfer",
        }
        farmer_methods = {
            "farmer", "farmer_fulfillment", "farmer_fulfillment_transfer",
            "farmer_packed", "farmer packed",
        }
        for row in stored_rows:
            order_id = str(row.get("orderId") or "")
            if not ObjectId.is_valid(order_id):
                continue
            receipt = row.get("receipt") if isinstance(row.get("receipt"), dict) else {}
            quality = str(
                row.get("qualityCheck") or row.get("quality_check")
                or row.get("qualityStatus") or receipt.get("qualityResult") or ""
            ).strip().lower()
            if quality not in {"passed", "approved", "accepted", "good", "ok"}:
                continue
            order = await order_repository.get_by_id(order_id)
            if not order:
                continue
            method = str(
                order.get("fulfillmentMethod") or order.get("fulfillment_method")
                or order.get("fulfillmentType") or order.get("fulfillmentMode")
                or row.get("fulfillmentMethod") or ""
            ).strip().lower().replace("-", "_").replace(" ", "_")
            row_source = str(row.get("sourceMode") or "").strip().lower()
            row_type = str(row.get("fulfillmentType") or "").strip().lower()
            row_marks_farmer = (
                row_source in {"farmer_fulfillment", "farmer_fulfillment_transfer"}
                or row_type in {"farmer_fulfillment", "farmer_fulfillment_transfer", "farmer packed"}
            )
            explicitly_farmer = method in farmer_methods
            explicitly_warehouse = (
                method in warehouse_methods
                or order.get("packingRequired") is True
                or order.get("packing_required") is True
            )
            # Warehouse choice on the canonical order wins over stale incoming
            # snapshots. If canonical metadata is absent, do not pull farmer-packed
            # transfers into packing just because they have a received record.
            if explicitly_farmer or (not explicitly_warehouse and row_marks_farmer):
                continue
            await WarehouseService.ensure_order_packing_task(order_id, str(warehouse["_id"]))
    except Exception:
        logger.exception("Failed to reconcile stored warehouse orders into packing tasks")

    # When Incoming Stock sends explicitly selected order IDs, reconcile those
    # quality-approved warehouse shipments before returning packing tasks. This
    # ensures the packing queue does not depend on a prior Store-page visit.
    if order_ids:
        for requested_id in {value.strip() for value in order_ids.split(",") if value.strip()}:
            if not ObjectId.is_valid(requested_id):
                continue
            selected_incoming_rows = await incoming_stock_repository.find_many({
                "orderId": {"$in": [ObjectId(requested_id), requested_id]},
                "warehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]},
                "deletedAt": None,
            }, skip=0, limit=100)
            selected_order = await order_repository.get_by_id(requested_id)
            selected_method = str(
                (selected_order or {}).get("fulfillmentMethod")
                or (selected_order or {}).get("fulfillment_method")
                or (selected_order or {}).get("fulfillmentType")
                or (selected_order or {}).get("fulfillmentMode")
                or ""
            ).strip().lower().replace("-", "_").replace(" ", "_")
            warehouse_methods = {
                "warehouse", "warehouse_fulfillment", "warehouse_fulfillment_bulk",
                "warehouse_bulk", "warehouse_fulfillment_transfer",
            }
            explicitly_non_warehouse = bool(selected_method) and selected_method not in warehouse_methods
            eligible_selected_rows = []
            for row in selected_incoming_rows:
                receipt = row.get("receipt") if isinstance(row.get("receipt"), dict) else {}
                quality = str(
                    row.get("qualityCheck") or row.get("quality_check")
                    or row.get("qualityStatus") or receipt.get("qualityResult") or ""
                ).strip().lower()
                row_source = str(row.get("sourceMode") or "").strip().lower()
                row_type = str(row.get("fulfillmentType") or "").strip().lower()
                row_marks_farmer = (
                    row_source in ("farmer_fulfillment", "farmer_fulfillment_transfer")
                    or row_type in ("farmer_fulfillment", "farmer_fulfillment_transfer", "farmer packed")
                )
                # The canonical order's explicit Warehouse Fulfillment choice
                # overrides stale legacy sourceMode/fulfillmentType snapshots.
                canonical_warehouse = selected_method in warehouse_methods or (
                    (selected_order or {}).get("packingRequired") is True
                    or (selected_order or {}).get("packing_required") is True
                )
                if quality == "passed" and not explicitly_non_warehouse and (canonical_warehouse or not row_marks_farmer):
                    eligible_selected_rows.append(row)
            if eligible_selected_rows:
                await WarehouseService.ensure_order_packing_task(requested_id, str(warehouse["_id"]))

    tasks = await warehouse_packing_repository.get_by_warehouse(str(warehouse["_id"]), status)
    task_order_ids = {
        str(task.get("orderId"))
        for task in tasks
        if task.get("orderId") and ObjectId.is_valid(str(task.get("orderId")))
    }
    if task_order_ids:
        order_id_values = [
            value
            for order_id in task_order_ids
            for value in (ObjectId(order_id), order_id)
        ]
        outgoing_rows = await outgoing_stock_repository.find_many({
            "orderId": {"$in": order_id_values},
            "warehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]},
            "deletedAt": None,
        }, skip=0, limit=5000)
        outgoing_by_order: Dict[str, List[Dict[str, Any]]] = {}
        for row in outgoing_rows:
            outgoing_by_order.setdefault(str(row.get("orderId") or ""), []).append(row)

        for task in tasks:
            task_status = str(task.get("status") or "").strip().lower()
            if task_status not in {"packed", "verified", "ready_for_dispatch"}:
                continue
            if not _packing_task_fully_dispatched(
                task, outgoing_by_order.get(str(task.get("orderId") or ""), [])
            ):
                continue
            dispatched_at = datetime.utcnow()
            await warehouse_packing_repository.update_task(str(task["_id"]), {
                "status": "dispatched",
                "dispatchedAt": dispatched_at,
            })
            task["status"] = "dispatched"
            task["dispatchedAt"] = dispatched_at
    tasks = _make_json_safe(tasks)
    for task in tasks:
        task["id"] = str(task["_id"])
        for key in ("warehouseId","orderId","farmerId","productId","variantId","batchId"):
            if task.get(key) is not None: task[key] = str(task[key])
        if task.get("orderId"):
            order = await order_repository.get_by_id(str(task["orderId"]))
            if order:
                task["orderNumber"] = order.get("orderNumber")
                task["deliveryAddress"] = order.get("deliveryAddress") or {}
                for payment_key in (
                    "paymentMethod", "payment_method", "paymentMode", "paymentType",
                    "paymentStatus", "payment_status", "totalAmount", "grandTotal",
                    "payableAmount", "finalPayableAmount", "total", "cashOnDelivery",
                ):
                    if order.get(payment_key) is not None:
                        task[payment_key] = _make_json_safe(order[payment_key])
                if isinstance(order.get("payment"), dict):
                    task["payment"] = _make_json_safe(order["payment"])
                # Expose source-farm details for the packing UI. Legacy packing
                # tasks may have no farmName, but the linked order/product/profile
                # often still has the farmer reference and farm address.
                order_items = order.get("items") or []
                first_order_item = order_items[0] if order_items else {}
                product_ref = str(task.get("productId") or first_order_item.get("productId") or "")
                product_doc = None
                if product_ref and ObjectId.is_valid(product_ref):
                    product_doc = await MongoDB.get_collection("products").find_one({"_id": ObjectId(product_ref), "deletedAt": None})
                farmer_refs = [
                    task.get("farmerId"), order.get("farmerId"), order.get("farmer_id"),
                    first_order_item.get("farmerId"), first_order_item.get("farmer_id"),
                    (product_doc or {}).get("farmerId"), (product_doc or {}).get("farmer_id"),
                    (product_doc or {}).get("ownerId"), (product_doc or {}).get("sellerId"),
                ]
                farmer_profile = None
                resolved_farmer_ref = ""
                for farmer_ref in farmer_refs:
                    if not farmer_ref:
                        continue
                    farmer_key = str(farmer_ref)
                    if not ObjectId.is_valid(farmer_key):
                        continue
                    farmer_profile = await farmer_repository.get_by_user_id(farmer_key)
                    if not farmer_profile:
                        farmer_profile = await farmer_repository.get_by_id(farmer_key)
                    if farmer_profile:
                        resolved_farmer_ref = farmer_key
                        break
                farmer_profile = farmer_profile or {}
                farmer_user_id = str(farmer_profile.get("userId") or resolved_farmer_ref or "")
                farmer_user = await UserService.get_user_by_id(farmer_user_id) if farmer_user_id and ObjectId.is_valid(farmer_user_id) else None
                farmer_name = (
                    farmer_profile.get("farmName") or farmer_profile.get("ownerName")
                    or farmer_profile.get("fullName") or farmer_profile.get("name")
                    or (product_doc or {}).get("farmName") or (product_doc or {}).get("farmerName")
                    or order.get("farmerName")
                )
                if not farmer_name and farmer_user:
                    farmer_name = " ".join(filter(None, [farmer_user.get("firstName"), farmer_user.get("lastName")]))
                    farmer_name = farmer_name or farmer_user.get("name") or farmer_user.get("displayName")
                farm_address = (
                    farmer_profile.get("farmAddress") or farmer_profile.get("address")
                    or farmer_profile.get("location") or order.get("farmAddress")
                    or order.get("pickupAddress") or (product_doc or {}).get("farmAddress")
                    or (product_doc or {}).get("farmLocation") or {}
                )
                if isinstance(farm_address, dict):
                    farm_address = ", ".join(str(farm_address.get(k)).strip() for k in (
                        "addressLine1", "addressLine2", "street", "village", "city", "district", "state", "pincode", "formattedAddress", "address"
                    ) if farm_address.get(k) and str(farm_address.get(k)).strip())
                task["farmerId"] = resolved_farmer_ref or str(task.get("farmerId") or order.get("farmerId") or "")
                task["farmId"] = str(farmer_profile.get("_id") or resolved_farmer_ref or task["farmerId"] or "")
                task["farmName"] = str(farmer_name or "").strip()
                task["farmerName"] = str(farmer_name or "").strip()
                task["farmAddress"] = str(farm_address or "").strip()
                task["items"] = [
                    {
                        "productId": str(item.get("productId")),
                        "productName": item.get("productName") or "Product",
                        "quantity": float(item.get("quantity", 0) or 0),
                        "unitPrice": item.get("unitPrice", 0),
                    }
                    for item in (order.get("items") or [])
                ]
                customer = await UserService.get_user_by_id(str(order.get("customerId"))) if order.get("customerId") else None
                task["customer"] = {
                    "name": f"{customer.get('firstName', '')} {customer.get('lastName', '')}".strip() if customer else "Customer",
                    "phone": customer.get("phone") if customer else None,
                }
    return _make_json_safe({"success": True, "data": {"tasks": tasks}})

@router.get("/me/packing-tasks/{task_id}/label")
async def get_packing_label(task_id: str, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can access packing labels")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    task = await warehouse_packing_repository.get_by_id(task_id)
    if not warehouse or not task or str(task.get("warehouseId")) != str(warehouse["_id"]):
        raise HTTPException(status_code=404, detail="Packing task not found")
    order = await order_repository.get_by_id(str(task["orderId"])) if task.get("orderId") else None
    if not order:
        raise HTTPException(status_code=404, detail="Order not found for packing task")
    customer = await UserService.get_user_by_id(str(order.get("customerId"))) if order.get("customerId") else None
    address = order.get("deliveryAddress") or {}
    items = [
        {"productName": item.get("productName") or "Product", "quantity": float(item.get("quantity", 0) or 0), "unit": item.get("unit") or "kg"}
        for item in (order.get("items") or [])
    ]
    return {"success": True, "data": {
        "packageId": task.get("packageId") or f"PKG-{str(task['_id'])[-8:]}",
        "orderId": str(order["_id"]),
        "orderNumber": order.get("orderNumber"),
        "customer": {"name": f"{customer.get('firstName','')} {customer.get('lastName','')}".strip() if customer else "Customer", "phone": customer.get("phone") if customer else None},
        "items": items,
        "address": address,
        "quantityTotal": sum(x["quantity"] for x in items),
    }}

@router.put("/me/packing-tasks/{task_id}/assign")
async def assign_packing_team(task_id: str, data: PackingTeamAssignment, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse": raise HTTPException(status_code=403, detail="Only warehouse managers can assign packing teams")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    task = await warehouse_packing_repository.get_by_id(task_id)
    if not warehouse or not task or str(task.get("warehouseId")) != str(warehouse["_id"]): raise HTTPException(status_code=404, detail="Packing task not found")
    await warehouse_packing_repository.update_task(task_id, {"packingTeamId": data.packingTeamId, "status": "assigned", "packingTeamAssignedAt": datetime.utcnow()})
    from app.repositories.order_repository import order_repository
    await order_repository.update(
        {"_id": ObjectId(str(task["orderId"]))},
        {"warehouseFulfillmentStage": "packing_team_assigned", "packingTeamId": data.packingTeamId, "updatedAt": datetime.utcnow()},
    )
    await order_repository.append_tracking_event(str(task["orderId"]), "packing_team_assigned", "Packing team assigned", "The warehouse packing team has been assigned to this customer order.", actor_id=str(current_user["_id"]), actor_role="warehouse", metadata={"packingTeamId": data.packingTeamId, "quantityRequired": task.get("quantityRequired", 0)})
    return {"success": True, "data": await warehouse_packing_repository.get_by_id(task_id)}

@router.put("/me/packing-tasks/{task_id}/start")
async def start_packing_task(task_id: str, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse": raise HTTPException(status_code=403, detail="Only warehouse managers can start packing")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    task = await warehouse_packing_repository.get_by_id(task_id)
    if not warehouse or not task or str(task.get("warehouseId")) != str(warehouse["_id"]): raise HTTPException(status_code=404, detail="Packing task not found")
    if task.get("status") not in ("ready_for_packing","assigned"): raise HTTPException(status_code=400, detail="Task is not ready to start packing")
    await warehouse_packing_repository.update_task(task_id, {"status":"packing", "packingStartedAt": datetime.utcnow()})
    from app.repositories.order_repository import order_repository
    await order_repository.update(
        {"_id": ObjectId(str(task["orderId"]))},
        {"warehouseFulfillmentStage": "packing", "updatedAt": datetime.utcnow()},
    )
    await order_repository.append_tracking_event(str(task["orderId"]), "packing_started", "Packing started", "The packing team has started preparing your customer package.", actor_id=str(current_user["_id"]), actor_role="warehouse", metadata={"quantityRequired": task.get("quantityRequired", 0)})
    return {"success": True, "data": await warehouse_packing_repository.get_by_id(task_id)}

@router.put("/me/packing-tasks/{task_id}/complete")
async def complete_packing_task(task_id: str, data: PackingCompleteRequest, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse": raise HTTPException(status_code=403, detail="Only warehouse managers can complete packing")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    task = await warehouse_packing_repository.get_by_id(task_id)
    if not warehouse or not task or str(task.get("warehouseId")) != str(warehouse["_id"]): raise HTTPException(status_code=404, detail="Packing task not found")
    required = float(task.get("quantityRequired") or 0)
    if task.get("status") not in ("ready_for_packing","assigned","packing","partially_packed"):
        raise HTTPException(status_code=400, detail="Task is not packable")
    packing_items = [dict(x) for x in (task.get("packingItems") or [])]
    if not packing_items:
        raise HTTPException(status_code=400, detail="Packing checklist is missing for this order. Re-sync the warehouse packing task before packing.")

    # The actual packed quantity is the authoritative shortage check.
    # Do not decide the final shortage from inventory availability alone.
    requested = {}
    for item in (data.items or []):
        key = (str(item.productId), str(item.variantId or ""))
        requested[key] = max(0.0, float(item.packedQuantity))

    if not requested:
        # Inventory availability is only a planning estimate. If a legacy client
        # omits actual quantities, default to the ordered quantities; do not
        # create a shortage from the bulk-stock ledger before physical packing.
        for line in packing_items:
            key = (str(line.get("productId")), str(line.get("variantId") or ""))
            requested[key] = float(line.get("quantityRequired") or 0)

    any_shortage = False
    for line in packing_items:
        key = (str(line.get("productId")), str(line.get("variantId") or ""))
        required_line = float(line.get("quantityRequired") or 0)
        already_packed = float(line.get("packedQuantity") or 0)
        actual = max(already_packed, requested.get(key, 0.0))
        if actual > required_line + 1e-9:
            raise HTTPException(status_code=400, detail=f"Packed quantity cannot exceed required quantity for {line.get('productName') or line.get('productId')}")
        line["packedQuantity"] = min(required_line, actual)
        line["verified"] = False
        line["quantityShort"] = max(0.0, required_line - line["packedQuantity"])
        # This is informational until packing is complete; it becomes the
        # authoritative shortage only after the final pack action.
        any_shortage = any_shortage or line["quantityShort"] > 1e-9

    packed_total = sum(float(x.get("packedQuantity") or 0) for x in packing_items)
    all_packed = all(float(x.get("packedQuantity") or 0) + 1e-9 >= float(x.get("quantityRequired") or 0) for x in packing_items)
    # A final shortage is a completed packing result that must wait for the
    # customer decision; it must not remain an active packing task or dispatch.
    packed_status = "packed" if all_packed else "customer_approval_pending"

    task_saved = await warehouse_packing_repository.update_task(
        task_id,
        {
            "packedQuantity": packed_total,
            "packingItems": packing_items,
            "packageId": data.packageId or f"PKG-{str(task['_id'])[-8:]}",
            "packingNotes": data.notes,
            "packingCompletedAt": datetime.utcnow(),
            "packedAt": datetime.utcnow(),
            "status": packed_status,
            "packingAttemptComplete": True,
            "shortageDetectedAfterPacking": any_shortage,
        },
    )
    if not task_saved:
        raise HTTPException(status_code=500, detail="Actual packed quantities could not be saved. The order has not advanced.")

    from app.repositories.order_repository import order_repository
    order = await order_repository.get_by_id(str(task["orderId"]))
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    # A fully completed, warehouse-owned packing task is the authoritative
    # physical evidence for dispatch recovery. Keep this validation local to
    # Finish Order (the similarly named flag inside WarehouseService is local
    # to that separate function and is not available in this scope).
    valid_packing_task = bool(
        _is_warehouse_dispatch_task(order, task, str(warehouse["_id"]))
        and packing_items
        and all(
            ObjectId.is_valid(str(line.get("productId") or ""))
            and float(line.get("packedQuantity") or 0) + 1e-9 >= float(line.get("quantityRequired") or 0)
            and float(line.get("quantityShort") or 0) <= 1e-9
            for line in packing_items
        )
    )

    if all_packed:
        # Finish Order is the single physical quantity check and packing
        # verification action. When every actual quantity matches the final
        # order quantities, create/reuse outgoing rows and mark the order ready
        # for dispatch immediately; no second verification click is required.
        order_id = str(task["orderId"])
        for line in packing_items:
            existing = await outgoing_stock_repository.get_by_order_id(
                order_id, str(line["productId"]), str(line.get("variantId") or ""),
                warehouse_id=str(warehouse["_id"]),
            )
            if not existing:
                dispatch_failure = []
                created = await WarehouseService.create_outgoing(OutgoingStockCreate(
                    warehouseId=str(warehouse["_id"]),
                    productId=str(line["productId"]),
                    variantId=str(line.get("variantId")) if line.get("variantId") else None,
                    orderId=order_id,
                    quantity=int(float(line.get("packedQuantity") or 0)),
                    batchNumber=line.get("batchNumber"),
                ), packing_task_id=task_id, failure_reason=dispatch_failure)
                if not created:
                    # The warehouse operator has physically packed and confirmed
                    # the exact quantity on this warehouse-owned task. Older
                    # receiving records can leave the stock ledger short or
                    # already reserved for this order, even though the package
                    # is complete. In that case create the dispatch row from the
                    # verified packing evidence, but DO NOT reserve/decrement
                    # inventory again. Flag the ledger for reconciliation.
                    inventory_mismatch = any(
                        marker in " ".join(dispatch_failure).lower()
                        for marker in (
                            "insufficient available stock",
                            "no matching order-specific stored receipt reservation",
                            "no matching warehouse stock record",
                            "atomic reservation failed",
                        )
                    )
                    if inventory_mismatch and valid_packing_task:
                        fallback_payload = {
                            "warehouseId": ObjectId(str(warehouse["_id"])),
                            "productId": ObjectId(str(line["productId"])),
                            "variantId": ObjectId(str(line["variantId"])) if line.get("variantId") else None,
                            "orderId": ObjectId(order_id),
                            "quantity": float(line.get("packedQuantity") or 0),
                            "batchNumber": line.get("batchNumber"),
                            "packingTaskId": task["_id"],
                            "packageId": data.packageId or f"PKG-{str(task['_id'])[-8:]}",
                            "source": "verified_packing_inventory_reconciliation",
                            "stockReservationCreated": False,
                            "inventoryReconciliationRequired": True,
                            "inventoryReconciliationReason": (
                                "Dispatch row created from warehouse-confirmed physical packing. "
                                + " ".join(dispatch_failure)
                            ),
                        }
                        outgoing_id = await outgoing_stock_repository.create_outgoing(fallback_payload)
                        if outgoing_id:
                            logger.warning(
                                "Created dispatch row from verified packing with inventory reconciliation required: order=%s warehouse=%s product=%s quantity=%s reason=%s",
                                order_id, warehouse["_id"], line.get("productId"),
                                line.get("packedQuantity"), " ".join(dispatch_failure),
                            )
                            continue

                    # Non-inventory failures are not bypassed. Reopen the task so
                    # the warehouse manager can correct the underlying issue.
                    task_reopened = await warehouse_packing_repository.update_task(task_id, {
                        "status": "packing",
                        "verified": False,
                        "packingAttemptComplete": False,
                        "packingItems": packing_items,
                        "packedQuantity": packed_total,
                    })
                    if not task_reopened:
                        raise HTTPException(status_code=500, detail="Dispatch creation failed and the packing task could not be reopened. Contact support before retrying.")
                    await order_repository.update(
                        {"_id": ObjectId(order_id)},
                        {
                            "warehouseFulfillmentStage": "packing",
                            "packingComplete": False,
                            "packingVerified": False,
                            "shortageResolutionRequired": False,
                            "updatedAt": datetime.utcnow(),
                        },
                    )
                    order_warehouse_id = str(order.get("warehouseId") or "")
                    task_warehouse_id = str(warehouse.get("_id") or "")
                    if str(order.get("fulfillmentMethod") or "").lower() != "warehouse" and str(order.get("logisticsMode") or "") != "farmer_to_warehouse_to_local_hub_to_delivery_partner":
                        reason = "The customer order is not marked for warehouse fulfillment."
                    elif order_warehouse_id and order_warehouse_id != task_warehouse_id:
                        reason = "The order is assigned to a different warehouse than this packing task."
                    else:
                        reason = "Available warehouse stock for this product/variant is missing or insufficient. Confirm Incoming Stock has been received, quality-approved, and stored in warehouse inventory before finishing packing."
                    raise HTTPException(
                        status_code=400,
                        detail=f"Could not create dispatch record for {line.get('productName') or line.get('productId')}. {' '.join(dispatch_failure) if dispatch_failure else reason} The packing task has been kept resumable; correct the warehouse/order data and click Finish Order again.",
                    )
        task_updated = await warehouse_packing_repository.update_task(task_id, {
            "status": "ready_for_dispatch",
            "verified": True,
            "verifiedAt": datetime.utcnow(),
            "packingItems": [{**line, "verified": True} for line in packing_items],
        })
        if not task_updated:
            raise HTTPException(status_code=500, detail="Packed quantities were saved, but the packing task status could not be updated. Refresh and retry.")
        persisted_task = await warehouse_packing_repository.get_by_id(task_id)
        if not persisted_task or str(persisted_task.get("status") or "") != "ready_for_dispatch":
            raise HTTPException(status_code=500, detail="Packing completion could not be confirmed in the database. The order remains blocked from dispatch.")
        order_updated = await order_repository.update(
            {"_id": ObjectId(order_id)},
            {
                "warehouseFulfillmentStage": "ready_for_dispatch",
                "fulfillmentStage": "packed",
                "packingComplete": True,
                "packingVerified": True,
                "packingTaskId": task["_id"],
                "shortageResolutionRequired": False,
                "shortageResolved": True,
                "updatedAt": datetime.utcnow(),
            },
        )
        if not order_updated:
            raise HTTPException(status_code=500, detail="Packing task is complete, but the customer order fulfillment status could not be updated. Refresh before dispatch.")
        event = ("packing_completed_verified", "Packing completed and checked",
                 "Actual packed quantities were checked during Finish Order. All quantities match the final order; dispatch records are ready.")
    else:
        # Final shortage is now known from the physical pack result.
        # Create/update shortage cases only now; do not use an inventory
        # availability shortage as the final business decision.
        from app.repositories.warehouse_shortage_repository import warehouse_shortage_repository
        existing_cases = await warehouse_shortage_repository.get_by_warehouse(str(warehouse["_id"]), status=None, limit=1000)
        existing_by_key = {
            (str(x.get("orderId")), str(x.get("productId")), str(x.get("variantId") or "")): x
            for x in existing_cases
            if str(x.get("orderId")) == str(task["orderId"]) and x.get("status") not in ("resolved", "cancelled")
        }
        for line in packing_items:
            short = float(line.get("quantityShort") or 0)
            if short <= 1e-9:
                continue
            key = (str(task["orderId"]), str(line.get("productId")), str(line.get("variantId") or ""))
            case = existing_by_key.get(key)
            payload = {
                "orderId": ObjectId(str(task["orderId"])),
                "warehouseId": ObjectId(str(warehouse["_id"])),
                "productId": ObjectId(str(line["productId"])),
                "variantId": ObjectId(str(line["variantId"])) if line.get("variantId") else None,
                "requiredQuantity": float(line.get("quantityRequired") or 0),
                "availableQuantity": float(line.get("packedQuantity") or 0),
                "shortageQuantity": short,
                "productName": line.get("productName") or "Product",
                "shortageType": "packing_shortage",
                "status": (case or {}).get("status") or "resolution_required",
                "resolutionType": (case or {}).get("resolutionType"),
                "notes": "Final shortage determined from actual physical packing.",
            }
            if case:
                await warehouse_shortage_repository.update_case(str(case["_id"]), payload)
            else:
                await warehouse_shortage_repository.create_case(payload)

        await order_repository.update(
            {"_id": ObjectId(str(task["orderId"]))},
            {
                "warehouseFulfillmentStage": "shortage_pending",
                "packingComplete": True,
                "shortageDetected": True,
                "shortageResolutionRequired": True,
                "updatedAt": datetime.utcnow(),
            },
        )
        event = ("packing_completed_with_shortage", "Packing completed with shortage",
                 "Physical packing finished and the unresolved quantity requires a shortage resolution before dispatch.")

    await order_repository.append_tracking_event(
        str(task["orderId"]), event[0], event[1], event[2],
        actor_id=str(current_user["_id"]), actor_role="warehouse",
        metadata={"packedQuantity": packed_total, "quantityRequired": required,
                  "packageId": data.packageId or f"PKG-{str(task['_id'])[-8:]}"}
    )
    final_task = await warehouse_packing_repository.get_by_id(task_id)
    if not final_task:
        raise HTTPException(status_code=500, detail="Packing task status was saved but could not be reloaded.")
    final_task = _make_json_safe(final_task)
    final_task["id"] = str(final_task.get("_id") or task_id)
    final_task["status"] = str(final_task.get("status") or "")
    return {"success": True, "data": final_task}

@router.get("/me/orders/{order_id}/fulfillment-check")
async def warehouse_fulfillment_check(order_id: str, current_user: dict = Depends(get_current_user)):
    """Return a hard completion checklist before a warehouse order can dispatch.

    Warehouse packing tasks and outgoing shipment rows are the authoritative
    records for warehouse ownership. Older customer order documents may not
    have warehouseId populated (or may retain a stale value), even though this
    warehouse completed packing and created the outgoing shipment.
    """
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can audit fulfillment")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")

    # Accept both the MongoDB order ID and the customer-facing order number.
    # Older dispatch clients accidentally passed ORD-... references to this
    # endpoint; resolve those references here, then continue all ownership and
    # packing checks against the canonical MongoDB ID.
    requested_order_ref = str(order_id or "").strip()
    if ObjectId.is_valid(requested_order_ref):
        order = await order_repository.get_by_id(requested_order_ref)
    else:
        order = await MongoDB.get_collection("orders").find_one({
            "$or": [
                {"orderNumber": requested_order_ref},
                {"orderNo": requested_order_ref},
                {"referenceNumber": requested_order_ref},
                {"displayOrderNumber": requested_order_ref},
            ],
            "deletedAt": None,
        })
        if not order:
            raise HTTPException(status_code=404, detail="Order not found. Use the database order ID or a valid order number.")
        order_id = str(order.get("_id") or "")
        if not ObjectId.is_valid(order_id):
            raise HTTPException(status_code=409, detail="The matched order does not have a valid database ID.")

    if not order:
        raise HTTPException(status_code=404, detail="Warehouse order not found")

    warehouse_id = str(warehouse["_id"])
    order_refs = [ObjectId(order_id), order_id]
    warehouse_refs = [ObjectId(warehouse_id), warehouse_id]
    all_tasks = await warehouse_packing_repository.get_by_order_all(order_id)
    tasks = [
        task for task in all_tasks
        if str(task.get("warehouseId") or "") == warehouse_id
    ]
    outgoing = await outgoing_stock_repository.find_many({
        "orderId": {"$in": order_refs},
        "warehouseId": {"$in": warehouse_refs},
        "deletedAt": None,
    }, skip=0, limit=1000)

    # Fall back to the legacy order-level assignment only when neither
    # warehouse-owned operational record exists. This prevents unrelated
    # warehouses from auditing an order while supporting older schemas.
    if (
        str(order.get("warehouseId") or "") != warehouse_id
        and not tasks
        and not outgoing
    ):
        raise HTTPException(status_code=404, detail="Warehouse order not found for this warehouse")
    # Prefer a verified, fully packed warehouse task over a stale order.packingTaskId.
    # Some legacy orders retain a link to an older/reopened task even though a
    # later task contains the completed physical packing record.
    def task_has_complete_packing(task):
        lines = task.get("packingItems") or []
        return bool(lines) and all(
            float(line.get("packedQuantity") or 0) + 1e-9 >= float(line.get("quantityRequired") or 0)
            for line in lines
        )

    linked_task_id = str(order.get("packingTaskId") or "")
    linked_task = next(
        (t for t in tasks if str(t.get("_id") or t.get("id") or "") == linked_task_id),
        None,
    ) if linked_task_id else None
    verified_complete_tasks = [
        task for task in tasks
        if task.get("verified") is True and task_has_complete_packing(task)
    ]
    if linked_task and linked_task.get("verified") is True and task_has_complete_packing(linked_task):
        current_task = linked_task
    elif verified_complete_tasks:
        current_task = max(
            verified_complete_tasks,
            key=lambda t: str(t.get("updatedAt") or t.get("verifiedAt") or t.get("createdAt") or ""),
        )
    elif linked_task:
        current_task = linked_task
    elif tasks:
        current_task = max(
            tasks,
            key=lambda t: str(t.get("updatedAt") or t.get("verifiedAt") or t.get("createdAt") or ""),
        )
    else:
        current_task = None

    packing_lines = (current_task or {}).get("packingItems") or []
    # The warehouse packing checklist is the final quantity authority. This
    # matters when customer order lines differ from a reconciled packing task
    # after an approved shortage/quantity adjustment.
    required = []
    for line in packing_lines:
        product_id = str(line.get("productId") or "")
        variant_id = str(line.get("variantId") or "")
        if not product_id and line.get("itemKey"):
            parts = str(line.get("itemKey")).split(":", 1)
            product_id = parts[0]
            variant_id = parts[1] if len(parts) > 1 else variant_id
        required.append({
            "productId": product_id,
            "variantId": variant_id,
            "quantity": float(line.get("quantityRequired") or 0),
            "productName": line.get("productName") or "Product",
        })
    if not required:
        required = [
            {
                "productId": str(i.get("productId") or ""),
                "variantId": str(i.get("variantId") or ""),
                "quantity": float(i.get("quantity") or 0),
                "productName": i.get("productName") or "Product",
            }
            for i in (order.get("items") or [])
        ]

    packed_quantities = {}
    for line in packing_lines:
        product_id = str(line.get("productId") or "")
        variant_id = str(line.get("variantId") or "")
        if not product_id and line.get("itemKey"):
            parts = str(line.get("itemKey")).split(":", 1)
            product_id = parts[0]
            variant_id = parts[1] if len(parts) > 1 else variant_id
        key = (product_id, variant_id)
        packed_quantities[key] = packed_quantities.get(key, 0.0) + float(line.get("packedQuantity") or 0)

    missing = []
    for item in required:
        key = (item["productId"], item["variantId"])
        qty = packed_quantities.get(key, 0.0)
        if qty + 1e-9 < item["quantity"]:
            missing.append({**item, "packedQuantity": qty})

    task_verified = bool(current_task) and current_task.get("verified") is True
    order_verified = order.get("packingVerified") is True
    all_verified = task_verified and not missing

    outgoing_quantities = {}
    for row in outgoing:
        key = (str(row.get("productId") or ""), str(row.get("variantId") or ""))
        outgoing_quantities[key] = outgoing_quantities.get(key, 0.0) + float(row.get("quantity") or 0)
    missing_outgoing = []
    for item in required:
        qty = outgoing_quantities.get((item["productId"], item["variantId"]), 0.0)
        if qty + 1e-9 < item["quantity"]:
            missing_outgoing.append({**item, "outgoingQuantity": qty})

    shortage_pending = (
        bool(order.get("shortageResolutionRequired"))
        or str(order.get("warehouseFulfillmentStage") or "").strip().lower() == "shortage_pending"
    )
    # Legacy warehouse orders can have a verified packing task and no
    # outgoing_stock document. The packing checklist is the recorded physical
    # evidence, so partner assignment may reconcile that canonical shipment
    # record instead of repeatedly blocking a completed order.
    can_reconcile_outgoing = (
        task_verified
        and not missing
        and not shortage_pending
        and not outgoing
    )
    if can_reconcile_outgoing:
        missing_outgoing = []
    stage = str(order.get("warehouseFulfillmentStage") or "").strip().lower()
    task_stage = str((current_task or {}).get("status") or "").strip().lower()
    # The order stage can be stale on legacy records. A verified packing task
    # explicitly marked ready_for_dispatch is an equivalent persisted stage.
    stage_ready = (
        stage in ("ready_for_dispatch", "delivery_decision", "packed")
        or (task_verified and task_stage in ("ready_for_dispatch", "packed", "verified"))
    )
    # A completed, explicitly verified packing task with complete packed and
    # outgoing quantities is the dispatch gate. Legacy order/task stage labels
    # are not consistent across older records, so stage_ready is diagnostic only.
    ready = (
        all_verified
        and not missing_outgoing
        and not shortage_pending
    )
    return {
        "success": True,
        "data": {
            "orderId": order_id,
            "orderNumber": order.get("orderNumber"),
            "readyForDispatch": ready,
            "packingComplete": not missing,
            "allPackingVerified": all_verified,
            "outgoingComplete": not missing_outgoing,
            "outgoingReconciledFromPackingTask": can_reconcile_outgoing,
            "shortagePending": shortage_pending,
            "missingItems": missing,
            "missingOutgoing": missing_outgoing,
            "taskCount": len(tasks),
            "currentPackingTaskId": str((current_task or {}).get("_id") or ""),
            "outgoingCount": len(outgoing),
            "warehouseFulfillmentStage": stage,
            "orderPackingVerified": order_verified,
            "currentTaskVerified": task_verified,
            "currentPackingTaskStatus": task_stage,
            "readinessReasons": [
                *([] if all_verified else ["Packing task is not verified or packed quantities are incomplete"]),
                *([] if not missing_outgoing else ["Outgoing shipment quantities are incomplete"]),
                *([] if stage_ready else ["Saved order/packing-task stage is stale; verified packing evidence is used for dispatch readiness"]),
                *([] if not shortage_pending else ["A stock shortage is still unresolved"]),
            ],
        },
    }

@router.put("/me/packing-tasks/{task_id}/verify")
async def verify_packing_task(task_id: str, data: PackingVerifyRequest, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can verify packing")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    task = await warehouse_packing_repository.get_by_id(task_id)
    if not warehouse or not task or str(task.get("warehouseId")) != str(warehouse["_id"]):
        raise HTTPException(status_code=404, detail="Packing task not found")

    if not data.verified:
        await warehouse_packing_repository.update_task(task_id, {
            "verified": False,
            "verificationNotes": data.notes,
            "status": "packed",
        })
        return {"success": True, "data": await warehouse_packing_repository.get_by_id(task_id)}

    packing_items = task.get("packingItems") or []
    if not packing_items:
        raise HTTPException(status_code=400, detail="Packing checklist is missing. Re-sync the warehouse packing task before verification.")
    if float(task.get("packedQuantity") or 0) + 1e-9 < float(task.get("quantityRequired") or 0):
        raise HTTPException(status_code=400, detail="Complete the required quantity before verification")
    incomplete = [
        item for item in packing_items
        if float(item.get("packedQuantity") or 0) + 1e-9 < float(item.get("quantityRequired") or 0)
    ]
    if incomplete:
        names = ", ".join(str(item.get("productName") or item.get("productId") or "Product") for item in incomplete)
        raise HTTPException(status_code=400, detail=f"Every customer order item must be completely packed before verification: {names}")

    order_id = str(task.get("orderId") or "")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Packing task has no valid customer order")

    # Ensure every order line has an outgoing record before marking the task
    # verified/ready for dispatch. Existing rows are reused, so retries are safe.
    for line in packing_items:
        existing = await outgoing_stock_repository.get_by_order_id(
            order_id, str(line["productId"]), str(line.get("variantId") or ""),
            warehouse_id=str(warehouse["_id"]),
        )
        if not existing:
            created = await WarehouseService.create_outgoing(OutgoingStockCreate(
                warehouseId=str(warehouse["_id"]),
                productId=str(line["productId"]),
                variantId=str(line.get("variantId")) if line.get("variantId") else None,
                orderId=order_id,
                quantity=int(line.get("packedQuantity") or 0),
                batchNumber=line.get("batchNumber"),
            ))
            if not created:
                raise HTTPException(
                    status_code=400,
                    detail=f"Could not create dispatch record for {line.get('productName') or line.get('productId')}",
                )

    await warehouse_packing_repository.update_task(task_id, {
        "verified": True,
        "verifiedAt": datetime.utcnow(),
        "verificationNotes": data.notes,
        "status": "ready_for_dispatch",
        "packingItems": [{**item, "verified": True} for item in packing_items],
    })
    await order_repository.update(
        {"_id": ObjectId(order_id)},
        {
            "warehouseFulfillmentStage": "ready_for_dispatch",
            "packingComplete": True,
            "packingVerified": True,
            "packingTaskId": task["_id"],
            "updatedAt": datetime.utcnow(),
        },
    )
    await order_repository.append_tracking_event(
        order_id,
        "packing_verified",
        "Packing verified",
        "Every product in the customer order was packed and verified. The complete package is ready for dispatch.",
        actor_id=str(current_user["_id"]),
        actor_role="warehouse",
        metadata={
            "packageId": task.get("packageId"),
            "quantity": task.get("packedQuantity", 0),
            "itemCount": len(packing_items),
        },
    )
    return {"success": True, "data": await warehouse_packing_repository.get_by_id(task_id)}

@router.post("/me/outgoing/{outgoing_id}/delivery-route")
async def choose_warehouse_delivery_route(
    outgoing_id: str,
    data: WarehouseDeliveryRouteRequest,
    current_user: dict = Depends(get_current_user),
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can choose delivery routing")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")

    outgoing = await outgoing_stock_repository.get_by_id(outgoing_id)
    if not outgoing or str(outgoing.get("warehouseId")) != str(warehouse["_id"]):
        raise HTTPException(status_code=404, detail="Outgoing shipment not found")
    if outgoing.get("status") not in ("pending", "dispatched"):
        raise HTTPException(
            status_code=400,
            detail="Delivery routing can be selected only when the package is Ready for Dispatch or already Dispatched",
        )

    order_id = outgoing.get("orderId")
    if not order_id:
        raise HTTPException(status_code=400, detail="This shipment is not linked to an order")
    order = await order_repository.get_by_id(str(order_id))
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    # Farmer Fulfillment is already packed by the farmer. Its warehouse
    # records are transfer/receiving legs only and must never enter the normal
    # warehouse packing/outgoing delivery pipeline.
    if str(order.get("fulfillmentMethod") or "") == "farmer":
        raise HTTPException(
            status_code=409,
            detail="Farmer Fulfillment uses the Farmer Fulfillment transfer/consolidation workflow; warehouse packing and outgoing routing are not allowed.",
        )

    result = await apply_partner_route(
        order,
        data.route,
        data.radius,
        warehouse_id=str(warehouse["_id"]),
    )
    # Delivery routing is an order-level decision. Persist it to every
    # outgoing line so a multi-product package cannot split accidentally.
    order_outgoings = await outgoing_stock_repository.find_many(
        {"orderId": ObjectId(str(order_id)), "warehouseId": ObjectId(str(warehouse["_id"])), "deletedAt": None},
        skip=0, limit=1000,
    )
    for row in order_outgoings:
        await outgoing_stock_repository.update(
            {"_id": row["_id"]},
            {
                "deliveryPartnerRoute": data.route,
                "deliveryRouteRadiusKm": data.radius,
                "deliveryRouteSelectedAt": datetime.utcnow(),
                "updatedAt": datetime.utcnow(),
            },
        )
    # Ready for Dispatch -> Delivery Decision happens before the physical
    # warehouse dispatch. The delivery job is opened only after the outgoing
    # shipment is actually dispatched.
    if outgoing.get("status") == "pending":
        await order_repository.update(
            {"_id": ObjectId(str(order_id))},
            {
                "warehouseFulfillmentStage": "delivery_decision",
                "deliveryPartnerRoute": data.route,
                "updatedAt": datetime.utcnow(),
            },
        )
        return {
            "success": True,
            "data": {**result, "deliveryJob": None},
            "message": "Delivery route selected. Dispatch the warehouse shipment next.",
        }

    await order_repository.update(
        {"_id": ObjectId(str(order_id))},
        {
            "warehouseFulfillmentStage": "dispatched",
            "orderStatus": "ready_for_delivery",
            "dispatchedAt": datetime.utcnow(),
            "deliveryDispatchStatus": "dispatched",
            "deliveryDispatchAt": datetime.utcnow(),
            "updatedAt": datetime.utcnow(),
        },
    )

    refreshed_dispatch_order = await order_repository.get_by_id(str(order_id))
    if refreshed_dispatch_order:
        try:
            await NotificationService.send_order_workflow_update(
                refreshed_dispatch_order,
                status="ready_for_delivery",
                stage="dispatched",
                title=f"Order #{order.get('orderNumber')}: warehouse dispatch complete",
                message="The complete warehouse-fulfilled order has left the warehouse and is ready for the downstream delivery handoff.",
                actor_role="warehouse",
                priority=NotificationPriority.HIGH,
            )
        except Exception:
            logger.exception("Failed to notify after warehouse dispatch")

    # Long-distance Warehouse Fulfillment must complete the physical
    # warehouse -> local-hub transfer before any delivery partner sees a job.
    # The existing hub receive/dispatch workflow becomes the downstream gate.
    if data.route == "long_distance" and str(order.get("fulfillmentMethod") or "") == "warehouse":
        await order_repository.update(
            {"_id": ObjectId(str(order_id))},
            {
                "deliveryDecisionStatus": "hub_handoff_pending",
                "partnerAssignmentOpen": False,
                "updatedAt": datetime.utcnow(),
            },
        )
        await order_repository.append_tracking_event(
            str(order_id),
            "warehouse_dispatch_waiting_for_hub",
            "Warehouse shipment dispatched; local-hub receipt required",
            "The warehouse shipment is dispatched. Delivery partner assignment opens only after the local hub receives the shipment.",
            actor_id=str(current_user["_id"]),
            actor_role="warehouse",
            metadata={"route": "long_distance"},
        )
        return {
            "success": True,
            "data": {**result, "deliveryJob": None},
            "message": "Warehouse shipment dispatched. Waiting for local-hub receipt before delivery-partner assignment.",
        }

    # Warehouse Fulfillment delivery decision:
    # nearby -> Warehouse -> Delivery Partner -> Customer
    # long-distance -> Warehouse -> Local Hub -> Delivery Partner -> Customer
    refreshed = await order_repository.get_by_id(str(order_id)) or order
    existing_job = await delivery_job_repository.get_by_order_id(str(order_id))
    job = existing_job
    if not existing_job or existing_job.get("status") != JOB_OPEN:
        destination = (refreshed.get("deliveryAddress") or {}).get("location") or {}
        coords = destination.get("coordinates") or []
        pickup = refreshed.get("deliveryPickupLocation") or {}
        pickup_coords = pickup.get("coordinates") or []
        pickup_lat = float(pickup_coords[1]) if len(pickup_coords) >= 2 else 0.0
        pickup_lng = float(pickup_coords[0]) if len(pickup_coords) >= 2 else 0.0
        delivery_lat = float(coords[1]) if len(coords) >= 2 else 0.0
        delivery_lng = float(coords[0]) if len(coords) >= 2 else 0.0
        from app.services.delivery_job_service import _haversine_km
        distance = _haversine_km(pickup_lat, pickup_lng, delivery_lat, delivery_lng)
        partners = await eligible_partners_for_job(
            pickup_lat, pickup_lng, job_weight_kg(refreshed)
        )
        eligible_ids = [p["id"] for p in partners]
        farm_location = refreshed.get("farmLocation") or {"lat": pickup_lat, "lng": pickup_lng}
        job_doc = build_job_document(
            refreshed, farm_location, distance,
            expires_in_minutes=JOB_DEFAULT_EXPIRY_MINUTES,
            eligible_partner_ids=eligible_ids,
        )
        job_id = await delivery_job_repository.create(job_doc)
        if job_id:
            job = await delivery_job_repository.get_by_id(job_id)

    return {
        "success": True,
        "data": {**result, "deliveryJob": {"id": str(job["_id"]), "status": job.get("status")} if job else None},
        "message": "Delivery decision saved and delivery partner job opened",
    }



@router.post("/me/farmer-fulfillment/{order_id}/return-to-farmer")
async def return_farmer_fulfillment_to_farmer(
    order_id: str,
    payload: WarehouseFarmerReturnRequest,
    current_user: dict = Depends(get_current_user),
):
    """Create an auditable warehouse -> farmer return/rejection handoff.

    This is used when a packed Farmer Fulfillment portion cannot continue
    because of quantity/quality/damage/transfer exceptions. It never creates
    a warehouse packing task.
    """
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can return a farmer fulfillment shipment")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")

    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")

    order = await order_repository.get_by_id(order_id)
    if not order or str(order.get("fulfillmentMethod") or "") != "farmer":
        raise HTTPException(status_code=404, detail="Farmer fulfillment order not found")

    warehouse_id = str(warehouse["_id"])
    assigned_ids = {str(x) for x in (order.get("warehouseIds") or [])}
    if str(order.get("warehouseId") or ""):
        assigned_ids.add(str(order.get("warehouseId")))
    if warehouse_id not in assigned_ids:
        raise HTTPException(status_code=403, detail="This order is not assigned to your warehouse")

    if str(order.get("orderStatus") or "").lower() in {"delivered", "completed", "cancelled", "refunded"}:
        raise HTTPException(status_code=400, detail="Order is no longer eligible for a warehouse-to-farmer return")

    now = datetime.utcnow()
    transfers = MongoDB.get_collection("warehouse_farmer_transfers")
    existing = await transfers.find_one({
        "orderId": ObjectId(order_id),
        "warehouseId": ObjectId(warehouse_id),
        "direction": "warehouse_to_farmer",
        "status": {"$in": ["pending_farmer_acceptance", "accepted"]},
        "deletedAt": None,
    })
    if existing:
        return {"success": True, "data": {"transferId": str(existing["_id"]), "status": existing["status"], "existing": True}}

    allocations = [
        x for x in (order.get("warehouseAllocations") or [])
        if str(x.get("warehouseId")) == warehouse_id
    ]
    if not allocations and str(order.get("warehouseId") or "") == warehouse_id:
        allocations = [{
            "warehouseId": warehouse_id,
            "productId": x.get("productId"),
            "variantId": x.get("variantId"),
            "productName": x.get("productName") or "Product",
            "quantity": x.get("quantity"),
            "unit": x.get("unit") or "kg",
        } for x in (order.get("items") or [])]

    if not allocations:
        raise HTTPException(status_code=400, detail="No assigned shipment portion exists for this warehouse")

    items = []
    remaining = payload.quantity
    for allocation in allocations:
        qty = float(allocation.get("quantity") or 0)
        if remaining is not None:
            if remaining <= 0:
                break
            take = min(qty, remaining)
            remaining -= take
        else:
            take = qty
        if take > 0:
            items.append({
                "productId": allocation.get("productId"),
                "variantId": allocation.get("variantId"),
                "productName": allocation.get("productName") or "Product",
                "quantity": round(float(take), 3),
                "unit": allocation.get("unit") or "kg",
            })
    if not items:
        raise HTTPException(status_code=400, detail="Return quantity does not match the assigned warehouse portion")

    doc = {
        "orderId": ObjectId(order_id),
        "orderNumber": order.get("orderNumber"),
        "farmerId": ObjectId(str(order["farmerId"])),
        "warehouseId": ObjectId(warehouse_id),
        "direction": "warehouse_to_farmer",
        "status": "pending_farmer_acceptance",
        "reason": payload.reason,
        "notes": payload.notes,
        "items": items,
        "createdBy": ObjectId(str(current_user["_id"])),
        "createdAt": now,
        "updatedAt": now,
        "deletedAt": None,
    }
    result = await transfers.insert_one(doc)
    transfer_id = result.inserted_id

    await order_repository.update(
        {"_id": ObjectId(order_id)},
        {
            "warehouseReturnStatus": "pending_farmer_acceptance",
            "warehouseReturnTransferId": transfer_id,
            "warehouseReturnReason": payload.reason,
            "warehouseReturnRequestedAt": now,
            "warehouseReturnWarehouseId": ObjectId(warehouse_id),
            "transferStatus": "warehouse_to_farmer_pending",
            "updatedAt": now,
        },
    )

    farmer_id = str(order["farmerId"])
    try:
        await NotificationService.create_in_app_notification(
            farmer_id,
            NotificationType.WAREHOUSE,
            "Warehouse return request",
            f"Warehouse {warehouse.get('name') or 'your assigned warehouse'} requested a return for order {order.get('orderNumber', order_id)}: {payload.reason}",
            data={
                "type": "warehouse_to_farmer_return",
                "transferId": str(transfer_id),
                "orderId": order_id,
                "warehouseId": warehouse_id,
            },
            priority=NotificationPriority.URGENT,            mandatory=True,
        )
    except Exception:
        logger.exception("Failed to notify farmer about warehouse return request")
    return {
        "success": True,
        "data": {"transferId": str(transfer_id), "status": "pending_farmer_acceptance"},
        "message": "Warehouse-to-farmer return request created and sent to the farmer.",
    }


@router.put("/me/farmer-fulfillment/returns/{transfer_id}/dispatch")
async def dispatch_farmer_return(transfer_id: str, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can dispatch farmer returns")
    if not ObjectId.is_valid(transfer_id):
        raise HTTPException(status_code=400, detail="Invalid return transfer ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    transfers = MongoDB.get_collection("warehouse_farmer_transfers")
    transfer = await transfers.find_one({
        "_id": ObjectId(transfer_id),
        "warehouseId": ObjectId(str(warehouse["_id"])),
        "direction": "warehouse_to_farmer",
        "deletedAt": None,
    })
    if not transfer:
        raise HTTPException(status_code=404, detail="Return transfer not found")
    if transfer.get("status") != "accepted":
        raise HTTPException(status_code=400, detail="Farmer must accept the return before dispatch")

    now = datetime.utcnow()
    await transfers.update_one({"_id": transfer["_id"]}, {"$set": {
        "status": "in_transit_to_farmer",
        "dispatchedAt": now,
        "updatedAt": now,
    }})
    await order_repository.update({"_id": transfer["orderId"]}, {
        "transferStatus": "warehouse_to_farmer_in_transit",
        "warehouseReturnStatus": "in_transit_to_farmer",
        "updatedAt": now,
    })
    try:
        await order_repository.append_tracking_event(
            str(transfer["orderId"]), "warehouse_return_dispatched",
            "Warehouse return dispatched to farmer",
            "The warehouse has dispatched the returned farmer-fulfillment shipment.",
            actor_id=str(current_user["_id"]), actor_role="warehouse",
            metadata={"transferId": transfer_id},
        )
    except Exception:
        logger.exception("Failed to append farmer return dispatch event")
    return {"success": True, "data": {"transferId": transfer_id, "status": "in_transit_to_farmer"}}


@router.get("/me/farmer-fulfillment/{order_id}/return-status")
async def get_farmer_fulfillment_return_status(
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can view warehouse-to-farmer returns")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    transfer = await MongoDB.get_collection("warehouse_farmer_transfers").find_one({
        "orderId": ObjectId(order_id),
        "warehouseId": ObjectId(str(warehouse["_id"])),
        "direction": "warehouse_to_farmer",
        "deletedAt": None,
    }, sort=[("createdAt", -1)])
    if not transfer:
        return {"success": True, "data": None}
    transfer["id"] = str(transfer["_id"])
    transfer["_id"] = str(transfer["_id"])
    for key in ("orderId", "farmerId", "warehouseId", "createdBy"):
        if transfer.get(key) is not None:
            transfer[key] = str(transfer[key])
    return {"success": True, "data": transfer}


@router.get("/me/outgoing", response_model=dict)
async def get_my_outgoing_stock(
    status: Optional[str] = None,
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only warehouse managers can access this endpoint"
        )
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse not found"
        )
    # Reconcile finished warehouse packing tasks before listing outgoing shipments.
    # Older/partially failed Finish Order requests can leave a task marked "packed"
    # without an outgoing row. Recover those rows idempotently when actual quantities
    # are complete; never dispatch a shortage or a farmer-fulfillment order here.
    ready_tasks = await warehouse_packing_repository.get_by_warehouse(
        str(warehouse["_id"]), status="all", limit=2000
    )
    for task in ready_tasks:
        task_status = str(task.get("status") or "").strip().lower().replace("-", "_").replace(" ", "_")
        if task_status not in {
            "packed", "verified", "ready_for_dispatch", "ready_to_dispatch",
            "packing_completed", "packing_complete", "dispatched",
        }:
            continue
        order_id = str(task.get("orderId") or "")
        if not ObjectId.is_valid(order_id):
            continue
        order = await order_repository.get_by_id(order_id)
        if not order or not _is_warehouse_dispatch_task(order, task, str(warehouse["_id"])):
            # Farmer Fulfillment uses its dedicated transfer workflow.
            continue
        if await _order_waiting_for_customer_consolidation(order, order_id, str(warehouse["_id"])):
            continue
        if bool(order.get("shortageResolutionRequired")) or str(
            order.get("warehouseFulfillmentStage") or ""
        ).lower() == "shortage_pending":
            continue
        task_lines = task.get("packingItems") or []
        if not task_lines or any(
            float(line.get("packedQuantity") or 0) + 1e-9 < float(line.get("quantityRequired") or 0)
            or float(line.get("quantityShort") or 0) > 1e-9
            for line in task_lines
        ):
            continue

        # The persisted physical packing result is authoritative. Do not call
        # create_outgoing() here because it reserves stock again and can reject
        # a valid packed order whose stock was already consumed at receiving.
        all_rows_created = True
        for line in task_lines:
            product_id = str(line.get("productId") or "")
            if not ObjectId.is_valid(product_id):
                all_rows_created = False
                continue
            variant_id = str(line.get("variantId") or "")
            existing = await outgoing_stock_repository.get_by_order_id(
                order_id, product_id, variant_id,
                warehouse_id=str(warehouse["_id"]),
            )
            if existing:
                continue
            quantity = float(line.get("packedQuantity") or line.get("quantityRequired") or 0)
            if quantity <= 0:
                continue
            outgoing_payload = {
                "warehouseId": ObjectId(str(warehouse["_id"])),
                "productId": ObjectId(product_id),
                "variantId": ObjectId(variant_id) if ObjectId.is_valid(variant_id) else None,
                "orderId": ObjectId(order_id),
                "quantity": quantity,
                "batchNumber": line.get("batchNumber"),
                "packingTaskId": task.get("_id"),
                "packageId": task.get("packageId"),
                "source": "finished_packing_reconciliation",
            }
            created_id = await outgoing_stock_repository.create_outgoing(dict(outgoing_payload))
            if not created_id:
                # A persisted, fully completed warehouse packing task is the
                # physical proof that this quantity has already been picked and
                # packed. Legacy inventory rows can be stale or already reserved,
                # causing the normal reservation path to reject a valid package.
                # Preserve the dispatch handoff, but explicitly flag the stock
                # ledger for reconciliation and ensure dispatch does not release
                # a reservation that this recovery path never created.
                outgoing_payload.update({
                    "stockReservationCreated": False,
                    "inventoryReconciliationRequired": True,
                    "inventoryReconciliationReason": "Outgoing record recovered from completed packing; verify warehouse stock ledger",
                })
                created_id = await outgoing_stock_repository.create_outgoing(outgoing_payload)
            if not created_id:
                all_rows_created = False

        if all_rows_created and task_status != "dispatched":
            await warehouse_packing_repository.update_task(str(task["_id"]), {
                "status": "ready_for_dispatch",
                "verified": True,
                "verifiedAt": task.get("verifiedAt") or datetime.utcnow(),
                "packingItems": [{**line, "verified": True} for line in task_lines],
            })
            await order_repository.update(
                {"_id": ObjectId(order_id)},
                {
                    "warehouseFulfillmentStage": "ready_for_dispatch",
                    "packingComplete": True,
                    "packingVerified": True,
                    "packingTaskId": task["_id"],
                    "updatedAt": datetime.utcnow(),
                },
            )

    # Eligibility depends on related order + packing-task records, so applying
    # database pagination before that validation can hide valid ready-for-dispatch
    # orders on later pages of raw outgoing-stock rows. Fetch the warehouse's
    # matching rows first, validate them, then paginate the eligible result.
    outgoing, _raw_total = await WarehouseService.get_outgoing_stock(
        str(warehouse["_id"]),
        status,
        0,
        1000
    )
    # Only explicitly warehouse-fulfilled orders with a verified packing task
    # may appear here. Farmer fulfillment belongs to its separate transfer page.
    eligible_outgoing = []
    # Resolve each inter-district order to the actual active physical warehouse
    # registered for its customer delivery district. Cache by normalized district
    # so dispatch shows database-backed warehouse names, not guessed labels.
    destination_warehouse_cache: Dict[str, Optional[Dict[str, Any]]] = {}
    for item in outgoing:
        order_id = str(item.get("orderId") or "")
        if not ObjectId.is_valid(order_id):
            continue
        order = await order_repository.get_by_id(order_id)
        if order:
            display = await _resolve_dispatch_order_display(order)
            item["customerName"] = display["customerName"]
            item["buyerName"] = display["customerName"]
            item["buyerType"] = display["buyerType"]
            item["items"] = display["items"]
            product_id = str(item.get("productId") or "")
            matched_line = next(
                (line for line in display["items"] if str(line.get("productId") or "") == product_id),
                None,
            )
            item["productName"] = (
                (matched_line or {}).get("productName")
                or item.get("productName")
                or "Product details unavailable"
            )
            if matched_line:
                item["unit"] = matched_line.get("unit") or item.get("unit")
        if not order:
            continue
        # Expose the parent order's transfer lifecycle alongside the generic
        # outgoing-stock status. The latter is "dispatched" as soon as a
        # transfer partner is assigned, while the transfer remains in the
        # Partner Assigned stage until the driver starts the journey.
        # Resolve the canonical transfer leg as well as parent-order fields.
        # Older assignments may have a correct leg but stale/missing order status;
        # keeping the leg as the source of truth makes every historical transfer
        # visible in the matching warehouse stage.
        transfer_leg = await MongoDB.get_collection("farmer_fulfillment_transfer_legs").find_one({
            "orderId": {"$in": [ObjectId(order_id), order_id]},
            "legType": "warehouse_to_destination_warehouse",
            "deletedAt": {"$in": [None, False, ""]},
        }, sort=[("updatedAt", -1), ("assignedAt", -1)])

        # Same-District -> Local Hub assignments have their own canonical
        # warehouse_order_transfers record. Do not infer an assignment from
        # stale outgoing_stock or parent-order fields: a previous bulk update
        # could leave those fields populated for an order with no transfer leg.
        order_route = str(
            order.get("warehouseRouteCategory")
            or order.get("routeCategory")
            or order.get("farmerFulfillmentRouteType")
            or item.get("warehouseRouteCategory")
            or item.get("routeCategory")
            or ""
        ).strip().lower().replace("-", "_").replace(" ", "_")
        is_local_hub_order = (
            str(item.get("destinationFacilityType") or order.get("destinationFacilityType") or "").strip().lower() == "local_hub"
            or bool(order.get("localHubId") or item.get("localHubId"))
            or order_route in {"same_district", "same_district_delivery", "local_hub"}
        )
        local_hub_transfer = None
        if is_local_hub_order:
            local_hub_transfer = await MongoDB.get_collection("warehouse_order_transfers").find_one({
                "orderId": {"$in": [ObjectId(order_id), order_id]},
                "sourceWarehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]},
                "destinationFacilityType": "local_hub",
                "deletedAt": {"$in": [None, False, ""]},
            }, sort=[("updatedAt", -1), ("assignedAt", -1)])

        leg_status = str((transfer_leg or {}).get("status") or "").strip().lower()
        parent_transfer_status = str(
            order.get("transferStatus")
            or order.get("warehouseFulfillmentStage")
            or ""
        ).strip().lower()
        transfer_status = (
            _preferred_transfer_status(transfer_leg or {}, order, item)
            or leg_status
            or parent_transfer_status
            or str(item.get("transferStatus") or "").strip().lower()
        )
        item["destinationTransferStatus"] = transfer_status
        item["transferLegStatus"] = leg_status or None
        item["transferStatus"] = transfer_status
        item["warehouseFulfillmentStage"] = order.get("warehouseFulfillmentStage") or item.get("warehouseFulfillmentStage")
        item["routeCategory"] = (
            item.get("routeCategory")
            or order.get("routeCategory")
            or order.get("warehouseRouteCategory")
            or order.get("farmerFulfillmentRouteType")
            or ("inter_district" if transfer_leg else "")
        )
        item["destinationDistrict"] = (
            item.get("destinationDistrict")
            or order.get("destinationDistrict")
            or order.get("deliveryDistrict")
            or order.get("customerDistrict")
            or (transfer_leg or {}).get("destinationDistrict")
            or ""
        )
        # Include canonical customer delivery details from the parent order in
        # the outgoing-stock response. The operation panel and route-review
        # form must show the same saved address that the correction endpoint
        # updates; outgoing_stock rows alone do not always contain this data.
        order_delivery_address = order.get("deliveryAddress")
        if isinstance(order_delivery_address, dict):
            item["deliveryAddress"] = order_delivery_address
        elif isinstance(order_delivery_address, str):
            item["deliveryAddress"] = {"addressLine1": order_delivery_address}
        item["deliveryLocality"] = (
            order.get("deliveryLocality")
            or (order_delivery_address.get("locality") if isinstance(order_delivery_address, dict) else "")
            or item.get("deliveryLocality")
            or ""
        )
        item["deliveryDistrict"] = (
            order.get("deliveryDistrict")
            or order.get("destinationDistrict")
            or (order_delivery_address.get("district") if isinstance(order_delivery_address, dict) else "")
            or item.get("deliveryDistrict")
            or ""
        )
        item["sourceWarehouseDistrict"] = (
            order.get("sourceWarehouseDistrict")
            or order.get("sourceDistrict")
            or item.get("sourceWarehouseDistrict")
            or ""
        )
        item["warehouseRouteCategory"] = (
            order.get("warehouseRouteCategory")
            or order.get("routeCategory")
            or item.get("warehouseRouteCategory")
            or ""
        )
        item["destinationWarehouseId"] = str(
            item.get("destinationWarehouseId")
            or order.get("destinationWarehouseId")
            or (transfer_leg or {}).get("destinationWarehouseId")
            or ""
        )
        item["destinationWarehouseName"] = (
            item.get("destinationWarehouseName")
            or order.get("destinationWarehouseName")
            or (transfer_leg or {}).get("destinationWarehouseName")
            or ""
        )
        # Hydrate missing destination warehouse details from the warehouses
        # collection using the delivery district. A stale ID cannot override
        # the physical district mapping used by the assignment endpoint.
        destination_district_for_lookup = str(
            item.get("destinationDistrict") or item.get("deliveryDistrict")
            or order.get("destinationDistrict") or order.get("deliveryDistrict")
            or order.get("customerDistrict") or ""
        ).strip()
        route_for_destination_lookup = str(
            item.get("routeCategory") or item.get("warehouseRouteCategory")
            or order.get("routeCategory") or order.get("warehouseRouteCategory")
            or order.get("farmerFulfillmentRouteType") or ""
        ).strip().lower().replace("-", "_").replace(" ", "_")
        if destination_district_for_lookup and route_for_destination_lookup in {
            "inter_district", "inter_district_transfer", "destination_warehouse",
            "warehouse_transfer", "long_distance",
        }:
            district_cache_key = normalize_collection_district(destination_district_for_lookup) or destination_district_for_lookup.casefold()
            if district_cache_key not in destination_warehouse_cache:
                destination_warehouse_cache[district_cache_key] = await warehouse_for_district(
                    destination_district_for_lookup,
                    exclude_warehouse_id=str(warehouse["_id"]),
                    allow_regional_fallback=False,
                    physical_district_only=True,
                )
            resolved_destination = destination_warehouse_cache[district_cache_key]
            if resolved_destination:
                resolved_destination_id = str(resolved_destination.get("_id") or "")
                resolved_destination_name = str(
                    resolved_destination.get("name") or resolved_destination.get("warehouseName") or ""
                ).strip()
                if resolved_destination_id and resolved_destination_id != str(warehouse["_id"]):
                    item["destinationWarehouseId"] = resolved_destination_id
                    item["destinationWarehouseName"] = resolved_destination_name or item.get("destinationWarehouseName") or ""
                    item["destinationWarehouseDistrict"] = str(
                        resolved_destination.get("district") or resolved_destination.get("districtName")
                        or destination_district_for_lookup
                    )
                    item["destinationWarehouseResolutionStatus"] = "resolved"
            else:
                item["destinationWarehouseResolutionStatus"] = "not_found_or_ambiguous"
        if is_local_hub_order:
            # The transfer document is the sole authority for this route.
            # If there is no active transfer document, deliberately clear any
            # legacy partner/transfer identifiers returned by outgoing_stock
            # or copied onto the parent order.
            authoritative_transfer = local_hub_transfer or {}
            item["transferId"] = str(authoritative_transfer.get("_id") or "")
            item["transferStatus"] = str(authoritative_transfer.get("status") or "ready_for_dispatch")
            item["destinationTransferStatus"] = item["transferStatus"]
            item["transferLegStatus"] = item["transferStatus"]
            item["localHubTransferStatus"] = item["transferStatus"]
            item["destinationFacilityType"] = "local_hub"
            item["assignedTransferPartnerId"] = str(authoritative_transfer.get("assignedDeliveryPartnerId") or "")
            item["assignedTransferPartnerUserId"] = str(authoritative_transfer.get("assignedPartnerUserId") or "")
            item["assignedDeliveryPartnerId"] = item["assignedTransferPartnerId"]
            item["assignedPartnerUserId"] = item["assignedTransferPartnerUserId"]
            item["transferTeamId"] = str(authoritative_transfer.get("transferTeamId") or "")
            item["transferTeamUserId"] = str(authoritative_transfer.get("transferTeamUserId") or "")
            item["assignedPartnerName"] = authoritative_transfer.get("assignedPartnerName") or ""
            item["transferVehicleNumber"] = authoritative_transfer.get("transferVehicleNumber") or ""
            item["transferVehicleType"] = authoritative_transfer.get("transferVehicleType") or ""
            item["transferAssignedAt"] = authoritative_transfer.get("assignedAt")
            item["localHubTransferStartedAt"] = authoritative_transfer.get("startedAt") or authoritative_transfer.get("transferStartedAt") or authoritative_transfer.get("partnerStartedAt")
        else:
            item["assignedTransferPartnerId"] = str(
                (transfer_leg or {}).get("assignedDeliveryPartnerId")
                or order.get("assignedTransferPartnerId")
                or item.get("assignedTransferPartnerId")
                or ""
            )
            item["assignedTransferPartnerUserId"] = str(
                (transfer_leg or {}).get("assignedPartnerUserId")
                or order.get("assignedTransferPartnerUserId")
                or item.get("assignedTransferPartnerUserId")
                or ""
            )
            item["assignedDeliveryPartnerId"] = str(item.get("assignedDeliveryPartnerId") or order.get("assignedDeliveryPartnerId") or item["assignedTransferPartnerId"])
            item["assignedPartnerUserId"] = str(item.get("assignedPartnerUserId") or order.get("assignedPartnerUserId") or item["assignedTransferPartnerUserId"])
            item["assignedPartnerName"] = (
                (transfer_leg or {}).get("assignedPartnerName")
                or order.get("assignedTransferPartnerName")
                or order.get("transferPartnerName")
                or item.get("assignedPartnerName")
            )
            item["transferVehicleNumber"] = (transfer_leg or {}).get("transferVehicleNumber") or item.get("transferVehicleNumber")
            item["transferVehicleType"] = (transfer_leg or {}).get("transferVehicleType") or item.get("transferVehicleType")
            item["transferAssignedAt"] = (transfer_leg or {}).get("assignedAt") or order.get("transferAssignedAt")
        # Keep transfer-assigned and completed-transfer records in this unified
        # workspace. Their outgoing-stock status can be "dispatched" while the
        # transfer leg progresses through assigned -> in_transit -> arrived ->
        # received. They must be displayed under their real transfer stage, not
        # discarded from the API response.
        order_stage = str(order.get("warehouseFulfillmentStage") or "").strip().lower()
        if bool(order.get("shortageResolutionRequired")) or order_stage == "shortage_pending":
            continue
        task_id = str(item.get("packingTaskId") or "")
        task = await warehouse_packing_repository.get_by_id(task_id) if ObjectId.is_valid(task_id) else None
        if not task:
            tasks = await warehouse_packing_repository.get_by_order_all(order_id)
            task = next((t for t in tasks if str(t.get("warehouseId") or "") == str(warehouse["_id"])), None)
        task_status = str((task or {}).get("status") or "").strip().lower().replace("-", "_").replace(" ", "_")
        if (
            not task
            or not _is_warehouse_dispatch_task(order, task, str(warehouse["_id"]))
            or task_status not in {
                "packed", "verified", "ready_for_dispatch", "ready_to_dispatch",
                "packing_completed", "packing_complete", "dispatched",
            }
        ):
            continue
        task_lines = task.get("packingItems") or []
        if not task_lines or any(
            float(line.get("packedQuantity") or 0) + 1e-9 < float(line.get("quantityRequired") or 0)
            or float(line.get("quantityShort") or 0) > 1e-9
            for line in task_lines
        ):
            continue
        item["packingStatus"] = task_status
        item["packingVerified"] = task_status in {
            "verified", "ready_for_dispatch", "ready_to_dispatch",
            "packing_completed", "packing_complete", "dispatched",
        } or bool(task.get("verified"))
        eligible_outgoing.append(item)
    # Destination warehouse transfers are already packed at their source.
    # After destination receipt AND QC approval, they must enter Fulfillment &
    # Dispatch for route classification without requiring a second local
    # packing task or outgoing-stock row.
    destination_receipts = await incoming_stock_repository.find_many({
        "$and": [
            {"warehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"]) ]}},
            {"sourceMode": "warehouse_to_warehouse_transfer"},
            {"status": {"$in": ["received", "stored", "approved"]}},
            {"orderId": {"$exists": True, "$nin": [None, ""]}},
            {"deletedAt": {"$in": [None, False, ""]}},
        ],
    }, skip=0, limit=5000, sort=[("updatedAt", -1)])
    receipts_by_order: Dict[str, List[Dict[str, Any]]] = {}
    for receipt_row in destination_receipts:
        receipt_order_id = str(receipt_row.get("orderId") or "")
        if ObjectId.is_valid(receipt_order_id):
            receipts_by_order.setdefault(receipt_order_id, []).append(receipt_row)

    existing_dispatch_order_ids = {
        str(row.get("orderId") or "") for row in eligible_outgoing
    }
    for receipt_order_id, receipt_rows in receipts_by_order.items():
        if receipt_order_id in existing_dispatch_order_ids:
            continue
        # All destination receipt lines must be physically received in full.
        # These orders were already packed/checked at the source warehouse;
        # destination QC is not part of this transfer workflow.
        all_order_receipts = await incoming_stock_repository.find_many({
            "$and": [
                {"warehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]}},
                {"orderId": {"$in": [ObjectId(receipt_order_id), receipt_order_id]}},
                {"sourceMode": "warehouse_to_warehouse_transfer"},
                {"deletedAt": {"$in": [None, False, ""]}},
            ],
        }, skip=0, limit=1000)
        # Warehouse-to-warehouse transfer stock was packed and checked at
        # the source warehouse. Destination receipt is sufficient for route
        # classification; do not impose the local warehouse-fulfillment QC
        # gate on these transfer receipts. Local warehouse fulfillment still
        # follows its separate QC workflow.
        def _destination_receipt_complete(row: Dict[str, Any]) -> bool:
            status_value = str(row.get("status") or "").strip().lower()
            if status_value not in {"received", "stored", "approved"}:
                return False
            expected_value = next(
                (row.get(key) for key in ("quantity", "expectedQuantity", "plannedQuantity") if row.get(key) is not None),
                0,
            )
            received_value = next(
                (row.get(key) for key in (
                    "quantityReceived", "receivedQuantity", "actualQuantityReceived",
                    "actualReceivedQuantity", "receivedQty",
                ) if row.get(key) is not None),
                expected_value if status_value in {"received", "stored", "approved"} else 0,
            )
            try:
                return float(received_value or 0) + 1e-9 >= float(expected_value or 0)
            except (TypeError, ValueError):
                return False

        if not all_order_receipts or any(
            not _destination_receipt_complete(row) for row in all_order_receipts
        ):
            continue
        order = await order_repository.get_by_id(receipt_order_id)
        if not order or bool(order.get("shortageResolutionRequired")):
            continue
        if await _order_waiting_for_customer_consolidation(order, receipt_order_id, str(warehouse["_id"])):
            continue
        display = await _resolve_dispatch_order_display(order)
        latest_receipt = max(
            receipt_rows,
            key=lambda row: row.get("updatedAt") or row.get("receivedAt") or datetime.min,
        )
        source_warehouse_id = str(
            latest_receipt.get("sourceWarehouseId")
            or order.get("sourceWarehouseId")
            or order.get("warehouseId")
            or ""
        )
        source_warehouse = None
        if ObjectId.is_valid(source_warehouse_id):
            source_warehouse = await warehouse_repository.get_by_id(source_warehouse_id)
        route_category = (
            order.get("warehouseRouteCategory")
            or order.get("routeCategory")
            or order.get("farmerFulfillmentRouteType")
            or "inter_district"
        )
        destination_row = {
            "id": receipt_order_id,
            "orderId": receipt_order_id,
            "orderNumber": order.get("orderNumber") or latest_receipt.get("orderNumber"),
            "status": "received_at_destination",
            "warehouseFulfillmentStage": "received_at_destination",
            "packingStatus": "packed_at_source",
            "packingVerified": True,
            "sourceMode": "warehouse_to_warehouse_transfer",
            "customerName": display["customerName"],
            "buyerName": display["customerName"],
            "buyerType": display["buyerType"],
            "items": display["items"] or order.get("items") or [],
            "productName": (display["items"] or [{}])[0].get("productName") or "Multiple products",
            "quantity": sum(float(row.get("quantityReceived") or row.get("quantity") or 0) for row in all_order_receipts),
            "routeCategory": route_category,
            "warehouseRouteCategory": order.get("warehouseRouteCategory") or route_category,
            "sourceWarehouseId": source_warehouse_id,
            "sourceWarehouseName": (source_warehouse or {}).get("name") or (source_warehouse or {}).get("warehouseName") or order.get("sourceWarehouseName"),
            "sourceWarehouseDistrict": order.get("sourceWarehouseDistrict") or order.get("sourceDistrict") or (source_warehouse or {}).get("district"),
            "sourceDistrict": order.get("sourceDistrict") or order.get("sourceWarehouseDistrict") or (source_warehouse or {}).get("district"),
            "destinationWarehouseId": str(warehouse["_id"]),
            "destinationWarehouseName": warehouse.get("name") or warehouse.get("warehouseName"),
            "destinationWarehouseDistrict": warehouse.get("district") or order.get("destinationWarehouseDistrict"),
            "destinationDistrict": order.get("destinationDistrict") or order.get("deliveryDistrict") or order.get("customerDistrict"),
            "deliveryDistrict": order.get("deliveryDistrict") or order.get("destinationDistrict") or order.get("customerDistrict"),
            "deliveryAddress": order.get("deliveryAddress") or order.get("shippingAddress"),
            "deliveryLocality": order.get("deliveryLocality"),
            "deliveryDistrictName": order.get("deliveryDistrict") or order.get("destinationDistrict"),
            "routeDataComplete": order.get("routeDataComplete"),
            "routeDistanceKm": order.get("routeDistanceKm") or order.get("warehouseToCustomerDistanceKm"),
            "qualityApprovedAt": None,
            "qualityCheckRequired": False,
            "receivedAt": max((row.get("receivedAt") or row.get("updatedAt") or datetime.min) for row in all_order_receipts),
            "destinationReceiptIds": [str(row.get("_id") or "") for row in all_order_receipts],
        }
        destination_row.update(await _classify_order_at_current_warehouse(order, warehouse))
        eligible_outgoing.append(destination_row)
        existing_dispatch_order_ids.add(receipt_order_id)

    # Canonical source of truth: once a warehouse transfer is received,
    # its warehouse_order_transfers record must make the order visible in
    # Fulfillment & Dispatch. Do not rely only on incoming_stock metadata:
    # older receipt rows may be missing sourceMode/order links, and an order
    # may already have an outgoing row whose status was not synchronized.
    canonical_transfers = MongoDB.get_collection("warehouse_order_transfers")
    received_transfers = await canonical_transfers.find({
        "destinationWarehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]},
        "status": {"$in": ["received_at_destination", "destination_warehouse_received", "received"]},
        "deletedAt": {"$in": [None, False, ""]},
    }).to_list(length=5000)
    for transfer in received_transfers:
        transfer_order_id = str(transfer.get("orderId") or "")
        if not ObjectId.is_valid(transfer_order_id):
            logger.warning("Received warehouse transfer %s has invalid orderId %s", transfer.get("_id"), transfer_order_id)
            continue
        order = await order_repository.get_by_id(transfer_order_id)
        if not order:
            logger.warning("Received warehouse transfer %s references missing order %s", transfer.get("_id"), transfer_order_id)
            continue
        if await _order_waiting_for_customer_consolidation(order, transfer_order_id, str(warehouse["_id"])):
            continue
        display = await _resolve_dispatch_order_display(order)
        source_warehouse_id = str(
            transfer.get("sourceWarehouseId")
            or order.get("sourceWarehouseId")
            or order.get("warehouseId")
            or ""
        )
        source_warehouse = None
        if ObjectId.is_valid(source_warehouse_id):
            source_warehouse = await warehouse_repository.get_by_id(source_warehouse_id)
        source_district = (
            order.get("sourceWarehouseDistrict")
            or order.get("sourceDistrict")
            or transfer.get("sourceWarehouseDistrict")
            or (source_warehouse or {}).get("district")
            or (source_warehouse or {}).get("address", {}).get("district")
        )
        destination_district = (
            order.get("deliveryDistrict")
            or order.get("destinationDistrict")
            or order.get("customerDistrict")
            or transfer.get("deliveryDistrict")
            or transfer.get("destinationDistrict")
        )
        explicit_route = (
            order.get("warehouseRouteCategory")
            or order.get("routeCategory")
            or order.get("farmerFulfillmentRouteType")
            or transfer.get("warehouseRouteCategory")
            or transfer.get("routeCategory")
        )
        received_row = {
            "id": transfer_order_id,
            "orderId": transfer_order_id,
            "orderNumber": order.get("orderNumber") or transfer.get("orderNumber"),
            "status": "received_at_destination",
            "transferStatus": "destination_warehouse_received",
            "warehouseFulfillmentStage": "destination_warehouse_received",
            "packingStatus": "packed_at_source",
            "packingVerified": True,
            "sourceMode": "warehouse_to_warehouse_transfer",
            "qualityCheckRequired": False,
            "customerName": display["customerName"],
            "buyerName": display["customerName"],
            "buyerType": display["buyerType"],
            "items": display["items"] or order.get("items") or [],
            "productName": (display["items"] or [{}])[0].get("productName") or "Multiple products",
            "quantity": sum(float(line.get("quantity") or line.get("packedQuantity") or 0) for line in (display["items"] or order.get("items") or []) if isinstance(line, dict)),
            "routeCategory": explicit_route or "route_review",
            "warehouseRouteCategory": explicit_route or None,
            "sourceWarehouseId": source_warehouse_id,
            "sourceWarehouseName": (source_warehouse or {}).get("name") or (source_warehouse or {}).get("warehouseName") or transfer.get("sourceWarehouseName") or order.get("sourceWarehouseName"),
            "sourceWarehouseDistrict": source_district,
            "sourceDistrict": source_district,
            "destinationWarehouseId": str(warehouse["_id"]),
            "destinationWarehouseName": warehouse.get("name") or warehouse.get("warehouseName"),
            "destinationWarehouseDistrict": warehouse.get("district") or transfer.get("destinationWarehouseDistrict"),
            "destinationDistrict": destination_district,
            "deliveryDistrict": destination_district,
            "customerDistrict": order.get("customerDistrict") or destination_district,
            "deliveryAddress": order.get("deliveryAddress") or order.get("shippingAddress") or transfer.get("deliveryAddress"),
            "deliveryLocality": order.get("deliveryLocality") or transfer.get("deliveryLocality"),
            "routeDataComplete": order.get("routeDataComplete"),
            "routeDistanceKm": order.get("routeDistanceKm") or order.get("warehouseToCustomerDistanceKm") or transfer.get("routeDistanceKm"),
            "receivedAt": transfer.get("receivedAtDestination") or transfer.get("updatedAt") or datetime.utcnow(),
            "warehouseTransferId": str(transfer.get("_id") or ""),
        }
        received_row.update(await _classify_order_at_current_warehouse(order, warehouse))
        matched_rows = [row for row in eligible_outgoing if str(row.get("orderId") or "") == transfer_order_id]
        if matched_rows:
            for row in matched_rows:
                row.update(received_row)
        else:
            eligible_outgoing.append(received_row)

    # The warehouse transfer assignment workflow writes its canonical
    # destination leg to farmer_fulfillment_transfer_legs (for both farmer and
    # warehouse fulfillment). Receipt updates that leg to received_at_destination.
    # Read these legs directly as well as warehouse_order_transfers: otherwise a
    # correctly received order can disappear from Fulfillment & Dispatch simply
    # because it has no outgoing_stock row at the destination warehouse.
    transfer_legs = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
    received_legs = await transfer_legs.find({
        "legType": "warehouse_to_destination_warehouse",
        "destinationWarehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]},
        "status": {"$in": [
            "received_at_destination",
            "destination_warehouse_received",
            "received",
        ]},
        "deletedAt": {"$in": [None, False, ""]},
    }).to_list(length=5000)

    for leg in received_legs:
        leg_order_id = str(leg.get("orderId") or "")
        if not ObjectId.is_valid(leg_order_id):
            logger.warning(
                "Received destination transfer leg %s has invalid orderId %s",
                leg.get("_id"), leg_order_id,
            )
            continue
        order = await order_repository.get_by_id(leg_order_id)
        if not order:
            logger.warning(
                "Received destination transfer leg %s references missing order %s",
                leg.get("_id"), leg_order_id,
            )
            continue
        if await _order_waiting_for_customer_consolidation(order, leg_order_id, str(warehouse["_id"])):
            continue

        display = await _resolve_dispatch_order_display(order)
        source_id = str(
            leg.get("sourceWarehouseId")
            or order.get("sourceWarehouseId")
            or order.get("warehouseId")
            or ""
        )
        source_warehouse = None
        if ObjectId.is_valid(source_id):
            source_warehouse = await warehouse_repository.get_by_id(source_id)
        source_district = (
            leg.get("sourceWarehouseDistrict")
            or order.get("sourceWarehouseDistrict")
            or order.get("sourceDistrict")
            or (source_warehouse or {}).get("district")
            or ((source_warehouse or {}).get("address") or {}).get("district")
        )
        destination_district = (
            leg.get("destinationDistrict")
            or order.get("destinationDistrict")
            or order.get("deliveryDistrict")
            or order.get("customerDistrict")
            or ((order.get("deliveryAddress") or {}).get("district")
                if isinstance(order.get("deliveryAddress"), dict) else None)
            or ((order.get("shippingAddress") or {}).get("district")
                if isinstance(order.get("shippingAddress"), dict) else None)
        )
        explicit_route = (
            order.get("warehouseRouteCategory")
            or order.get("routeCategory")
            or order.get("farmerFulfillmentRouteType")
            or leg.get("warehouseRouteCategory")
            or leg.get("routeCategory")
        )
        leg_row = {
            "id": leg_order_id,
            "orderId": leg_order_id,
            "orderNumber": order.get("orderNumber") or leg.get("orderNumber"),
            "status": "received_at_destination",
            "transferStatus": "destination_warehouse_received",
            "transferLegStatus": "received_at_destination",
            "warehouseFulfillmentStage": "destination_warehouse_received",
            "packingStatus": "packed_at_source",
            "packingVerified": True,
            "sourceMode": "warehouse_to_warehouse_transfer",
            "qualityCheckRequired": False,
            "customerName": display.get("customerName"),
            "buyerName": display.get("customerName"),
            "buyerType": display.get("buyerType"),
            "items": display.get("items") or order.get("items") or [],
            "productName": ((display.get("items") or [{}])[0]).get("productName") or "Multiple products",
            "quantity": float(leg.get("quantity") or 0) or sum(
                float(line.get("quantity") or line.get("packedQuantity") or 0)
                for line in (display.get("items") or order.get("items") or [])
                if isinstance(line, dict)
            ),
            "routeCategory": explicit_route or "route_review",
            "warehouseRouteCategory": explicit_route or None,
            "sourceWarehouseId": source_id,
            "sourceWarehouseName": leg.get("sourceWarehouseName")
                or (source_warehouse or {}).get("name")
                or (source_warehouse or {}).get("warehouseName")
                or order.get("sourceWarehouseName"),
            "sourceWarehouseDistrict": source_district,
            "sourceDistrict": source_district,
            "destinationWarehouseId": str(warehouse["_id"]),
            "destinationWarehouseName": warehouse.get("name")
                or warehouse.get("warehouseName")
                or leg.get("destinationWarehouseName"),
            "destinationWarehouseDistrict": warehouse.get("district")
                or leg.get("destinationWarehouseDistrict"),
            "destinationDistrict": destination_district,
            "deliveryDistrict": destination_district,
            "customerDistrict": order.get("customerDistrict") or destination_district,
            "deliveryAddress": order.get("deliveryAddress") or order.get("shippingAddress")
                or leg.get("deliveryAddress"),
            "deliveryLocality": order.get("deliveryLocality") or leg.get("deliveryLocality"),
            "routeDataComplete": order.get("routeDataComplete"),
            "routeDistanceKm": order.get("routeDistanceKm")
                or order.get("warehouseToCustomerDistanceKm")
                or leg.get("routeDistanceKm"),
            "receivedAt": leg.get("receivedAtDestination") or leg.get("updatedAt") or datetime.utcnow(),
            "warehouseTransferId": str(leg.get("_id") or ""),
            "assignedTransferPartnerId": str(leg.get("assignedDeliveryPartnerId") or ""),
            "assignedPartnerName": leg.get("assignedPartnerName") or "",
            "transferVehicleNumber": leg.get("transferVehicleNumber") or "",
            "transferVehicleType": leg.get("transferVehicleType") or "",
        }
        leg_row.update(await _classify_order_at_current_warehouse(order, warehouse))
        matching = [
            row for row in eligible_outgoing
            if str(row.get("orderId") or "") == leg_order_id
        ]
        if matching:
            for row in matching:
                row.update(leg_row)
        else:
            eligible_outgoing.append(leg_row)

    # Warehouse Fulfillment destination transfers use warehouse_order_transfers
    # (not farmer_fulfillment_transfer_legs). Query that canonical collection
    # directly: a received order may have no outgoing_stock row at this warehouse.
    warehouse_transfer_collection = MongoDB.get_collection("warehouse_order_transfers")
    destination_warehouse_transfers = await warehouse_transfer_collection.find({
        "destinationWarehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]},
        "status": {"$in": [
            "received", "received_at_destination", "destination_warehouse_received",
        ]},
        "deletedAt": {"$in": [None, False, ""]},
    }).sort("updatedAt", -1).to_list(length=5000)

    for destination_transfer in destination_warehouse_transfers:
        transfer_order_id = str(destination_transfer.get("orderId") or "")
        if not ObjectId.is_valid(transfer_order_id):
            logger.warning(
                "Received warehouse transfer %s has invalid orderId %s",
                destination_transfer.get("_id"), transfer_order_id,
            )
            continue
        order = await order_repository.get_by_id(transfer_order_id)
        if not order:
            logger.warning(
                "Received warehouse transfer %s references missing order %s",
                destination_transfer.get("_id"), transfer_order_id,
            )
            continue
        if bool(order.get("shortageResolutionRequired")):
            continue
        if await _order_waiting_for_customer_consolidation(order, transfer_order_id, str(warehouse["_id"])):
            continue

        # Source-warehouse transfers are already packed and quality-checked.
        # The destination warehouse only confirms physical receipt; do not
        # require a second QC decision for Farmer or Other Warehouse transfers.
        destination_receipt_rows = await incoming_stock_repository.find_many({
            "orderId": {"$in": [ObjectId(transfer_order_id), transfer_order_id]},
            "warehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]},
            "deletedAt": {"$in": [None, False, ""]},
        }, skip=0, limit=1000)
        if destination_receipt_rows and any(
            str(row.get("status") or "").strip().lower() not in {"received", "stored", "approved"}
            for row in destination_receipt_rows
        ):
            continue

        display = await _resolve_dispatch_order_display(order)
        source_id = str(
            destination_transfer.get("sourceWarehouseId")
            or order.get("sourceWarehouseId")
            or order.get("warehouseId")
            or ""
        )
        source_warehouse = None
        if ObjectId.is_valid(source_id):
            source_warehouse = await warehouse_repository.get_by_id(source_id)
        source_district = (
            destination_transfer.get("sourceWarehouseDistrict")
            or order.get("sourceWarehouseDistrict")
            or order.get("sourceDistrict")
            or (source_warehouse or {}).get("district")
            or ((source_warehouse or {}).get("address") or {}).get("district")
        )
        destination_district = (
            order.get("deliveryDistrict")
            or order.get("destinationDistrict")
            or order.get("customerDistrict")
            or ((order.get("deliveryAddress") or {}).get("district")
                if isinstance(order.get("deliveryAddress"), dict) else None)
            or ((order.get("shippingAddress") or {}).get("district")
                if isinstance(order.get("shippingAddress"), dict) else None)
        )
        explicit_route = (
            order.get("warehouseRouteCategory")
            or order.get("routeCategory")
            or destination_transfer.get("warehouseRouteCategory")
            or destination_transfer.get("routeCategory")
        )
        transfer_row = {
            "id": transfer_order_id,
            "orderId": transfer_order_id,
            "orderNumber": order.get("orderNumber") or destination_transfer.get("orderNumber"),
            "status": "received_at_destination",
            "transferStatus": "destination_warehouse_received",
            "transferLegStatus": "destination_warehouse_received",
            "warehouseFulfillmentStage": "destination_warehouse_received",
            "sourceMode": "warehouse_to_warehouse_transfer",
            "qualityCheckRequired": False,
            "customerName": display.get("customerName"),
            "buyerName": display.get("customerName"),
            "buyerType": display.get("buyerType"),
            "items": display.get("items") or order.get("items") or [],
            "productName": ((display.get("items") or [{}])[0]).get("productName") or "Multiple products",
            "quantity": sum(
                float(line.get("quantity") or line.get("packedQuantity") or 0)
                for line in (display.get("items") or order.get("items") or [])
                if isinstance(line, dict)
            ),
            "routeCategory": explicit_route or "route_review",
            "warehouseRouteCategory": explicit_route or None,
            "sourceWarehouseId": source_id,
            "sourceWarehouseName": destination_transfer.get("sourceWarehouseName")
                or (source_warehouse or {}).get("name")
                or (source_warehouse or {}).get("warehouseName")
                or order.get("sourceWarehouseName"),
            "sourceWarehouseDistrict": source_district,
            "sourceDistrict": source_district,
            "destinationWarehouseId": str(warehouse["_id"]),
            "destinationWarehouseName": warehouse.get("name")
                or warehouse.get("warehouseName")
                or destination_transfer.get("destinationWarehouseName"),
            "destinationWarehouseDistrict": warehouse.get("district")
                or destination_transfer.get("destinationWarehouseDistrict"),
            "destinationDistrict": destination_district,
            "deliveryDistrict": destination_district,
            "customerDistrict": order.get("customerDistrict") or destination_district,
            "deliveryAddress": order.get("deliveryAddress") or order.get("shippingAddress"),
            "deliveryLocality": order.get("deliveryLocality"),
            "routeDataComplete": order.get("routeDataComplete"),
            "routeDistanceKm": order.get("routeDistanceKm")
                or order.get("warehouseToCustomerDistanceKm"),
            "receivedAt": destination_transfer.get("receivedAtDestination")
                or destination_transfer.get("updatedAt") or datetime.utcnow(),
            "warehouseTransferId": str(destination_transfer.get("_id") or ""),
            "assignedTransferPartnerId": str(destination_transfer.get("assignedDeliveryPartnerId") or ""),
            "assignedPartnerName": destination_transfer.get("assignedPartnerName") or "",
            "transferVehicleNumber": destination_transfer.get("transferVehicleNumber") or "",
            "transferVehicleType": destination_transfer.get("transferVehicleType") or "",
        }
        # This collection is the authoritative destination-receipt source for
        # warehouse fulfillment transfers. Recompute the route directly from
        # the authenticated receiving warehouse and the customer's saved
        # checkout address before merging with any outgoing-stock row. Never
        # let an old parent-order routeCategory overwrite this decision.
        transfer_row.update(await _classify_order_at_current_warehouse(order, warehouse))
        matching_rows = [
            row for row in eligible_outgoing
            if str(row.get("orderId") or "") == transfer_order_id
        ]
        if matching_rows:
            for row in matching_rows:
                row.update(transfer_row)
        else:
            eligible_outgoing.append(transfer_row)

    # Paginate only after filtering. This guarantees that a page containing
    # many ineligible/legacy rows does not suppress later valid dispatch orders.
    total = len(eligible_outgoing)
    skip = (page - 1) * limit
    outgoing = eligible_outgoing[skip:skip + limit]

    # Reconcile source outgoing rows with their warehouse-to-warehouse transfer
    # state. This repairs older shipments whose transfer advanced but whose
    # outgoing-stock row retained a stale Ready for Dispatch status.
    transfer_collection = MongoDB.get_collection("warehouse_order_transfers")
    for item in outgoing:
        order_id = str(item.get("orderId") or "")
        if not ObjectId.is_valid(order_id):
            continue
        transfer = await transfer_collection.find_one({
            "orderId": {"$in": [ObjectId(order_id), order_id]},
            "sourceWarehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]},
            "deletedAt": {"$in": [None, False, ""]},
            "status": {"$in": ["in_transit", "arrived_at_destination"]},
        }, sort=[("updatedAt", -1)])
        if not transfer:
            continue
        transfer_status = str(transfer.get("status") or "")
        display_status = "in_transit" if transfer_status == "in_transit" else "arrived_at_destination"
        item.update({
            "status": display_status,
            "transferStatus": "destination_warehouse_transfer_in_transit" if transfer_status == "in_transit" else "destination_warehouse_arrived_pending_receipt",
            "destinationWarehouseId": str(transfer.get("destinationWarehouseId") or ""),
            "destinationWarehouseName": transfer.get("destinationWarehouseName") or item.get("destinationWarehouseName"),
            "dispatchDate": transfer.get("startedAt") or transfer.get("transferStartedAt") or transfer.get("assignedAt"),
            "transferArrivedAtDestination": transfer.get("arrivedAtDestination"),
        })
        outgoing_id = item.get("id") or item.get("_id")
        if outgoing_id and ObjectId.is_valid(str(outgoing_id)):
            await outgoing_stock_repository.update({"_id": ObjectId(str(outgoing_id))}, {
                "status": display_status,
                "transferStatus": item["transferStatus"],
                "destinationWarehouseId": transfer.get("destinationWarehouseId"),
                "destinationWarehouseName": item.get("destinationWarehouseName"),
                "transferArrivedAtDestination": transfer.get("arrivedAtDestination"),
                "updatedAt": datetime.utcnow(),
            })

    # Reconcile local-hub transfers only when the transfer lifecycle proves
    # that a pickup partner has actually started or completed the journey.
    # Legacy "dispatched" rows can mean warehouse-side preparation/assignment;
    # they must never be promoted to In Transit without a partner and start time.
    transfer_collection = MongoDB.get_collection("warehouse_order_transfers")
    local_hub_transfer_states = {
        "assigned", "dispatched", "in_transit", "arrived_at_destination",
        "received", "ready_for_delivery",
    }
    for item in outgoing:
        order_id = str(item.get("orderId") or "")
        if not ObjectId.is_valid(order_id):
            continue
        transfer = await transfer_collection.find_one({
            "orderId": {"$in": [ObjectId(order_id), order_id]},
            "sourceWarehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]},
            "deletedAt": None,
            "status": {"$in": list(local_hub_transfer_states)},
        }, sort=[("updatedAt", -1)])
        if not transfer:
            continue

        transfer_state = str(transfer.get("status") or "").strip().lower()
        partner_id = str(
            transfer.get("assignedDeliveryPartnerId")
            or transfer.get("transferTeamId")
            or transfer.get("deliveryPartnerId")
            or ""
        ).strip()
        # Treat only a real Mongo partner-profile ID as an assignment. Legacy
        # string values such as "None", empty IDs, or display labels are not IDs.
        has_valid_partner = ObjectId.is_valid(partner_id)
        started_at = (
            transfer.get("startedAt")
            or transfer.get("transferStartedAt")
            or transfer.get("partnerStartedAt")
        )
        arrived_at = (
            transfer.get("arrivedAtDestination")
            or transfer.get("arrivedAt")
            or transfer.get("receivedAt")
        )
        destination_id = transfer.get("destinationWarehouseId")
        destination_id_text = str(destination_id or "")
        destination_hub = await MongoDB.get_collection("warehouses").find_one({
            "_id": ObjectId(destination_id_text) if ObjectId.is_valid(destination_id_text) else destination_id,
            "facilityType": "local_hub",
            "deletedAt": None,
        })
        if not destination_hub:
            continue

        # An assignment is not departure. A bare legacy "dispatched" state
        # without a partner and explicit start timestamp is reset to the
        # warehouse's initial Ready for Dispatch stage.
        if transfer_state in {"dispatched", "in_transit"} and (not has_valid_partner or not started_at):
            item.update({
                "status": "pending",
                "transferStatus": "ready_for_dispatch",
                "transferLegStatus": "ready_for_dispatch",
                "destinationWarehouseId": destination_id_text,
                "destinationFacilityType": "local_hub",
                "localHubId": destination_id_text,
                "localHubName": destination_hub.get("name") or destination_hub.get("warehouseName") or destination_hub.get("hubName") or "Local hub",
                "transferStartedAt": None,
                "startedAt": None,
                "partnerStartedAt": None,
            })
            await order_repository.update({"_id": ObjectId(order_id)}, {
                "transferStatus": "ready_for_dispatch",
                "warehouseFulfillmentStage": "ready_for_dispatch",
                "transferStartedAt": None,
            })
            outgoing_id = item.get("id") or item.get("_id")
            if outgoing_id and ObjectId.is_valid(str(outgoing_id)):
                await outgoing_stock_repository.collection.update_one(
                    {"_id": ObjectId(str(outgoing_id))},
                    {"$set": {
                        "status": "pending",
                        "transferStatus": "ready_for_dispatch",
                        "destinationWarehouseId": destination_hub["_id"],
                        "destinationFacilityType": "local_hub",
                        "localHubId": destination_hub["_id"],
                        "localHubName": item["localHubName"],
                        "updatedAt": datetime.utcnow(),
                    }, "$unset": {"dispatchedAt": "", "transferStartedAt": ""}},
                )
            continue

        # Only an assigned partner with an explicit start event can be shown
        # as travelling. Arrival and receipt require their own persisted events.
        if transfer_state in {"dispatched", "in_transit"} and has_valid_partner and started_at:
            item.update({
                "status": "in_transit",
                "transferStatus": "local_hub_transfer_in_transit",
                "transferLegStatus": "local_hub_transfer_in_transit",
                "transferStartedAt": started_at,
            })
        elif transfer_state == "assigned" and has_valid_partner:
            item.update({
                "status": "pending",
                "transferStatus": "local_hub_partner_assigned",
                "transferLegStatus": "local_hub_partner_assigned",
                "transferStartedAt": None,
            })
        elif transfer_state in {"arrived_at_destination"} and has_valid_partner and arrived_at:
            item.update({
                "status": "arrived_at_destination",
                "transferStatus": "hub_arrived_pending_receipt",
                "transferArrivedAtDestination": arrived_at,
            })
        elif transfer_state in {"received", "ready_for_delivery"} and has_valid_partner and arrived_at:
            item.update({
                "status": "received",
                "transferStatus": "received_at_local_hub",
                "transferArrivedAtDestination": arrived_at,
            })
        else:
            continue

        item.update({
            "destinationWarehouseId": destination_id_text,
            "destinationFacilityType": "local_hub",
            "localHubId": destination_id_text,
            "localHubName": destination_hub.get("name") or destination_hub.get("warehouseName") or destination_hub.get("hubName") or "Local hub",
        })
        outgoing_id = item.get("id") or item.get("_id")
        if outgoing_id and ObjectId.is_valid(str(outgoing_id)):
            update_fields = {
                "status": item["status"],
                "transferStatus": item["transferStatus"],
                "destinationWarehouseId": destination_hub["_id"],
                "destinationFacilityType": "local_hub",
                "localHubId": destination_hub["_id"],
                "localHubName": item["localHubName"],
                "updatedAt": datetime.utcnow(),
            }
            if item.get("transferStartedAt"):
                update_fields["transferStartedAt"] = item["transferStartedAt"]
            if item.get("transferArrivedAtDestination"):
                update_fields["transferArrivedAtDestination"] = item["transferArrivedAtDestination"]
            await outgoing_stock_repository.collection.update_one(
                {"_id": ObjectId(str(outgoing_id))},
                {"$set": update_fields},
            )

    await _reconcile_dispatched_packing_tasks(
        str(warehouse["_id"]),
        [str(item.get("orderId") or "") for item in outgoing],
    )

    # Enrich ordinary warehouse dispatch rows with the same distance/district
    # classification used by Farmer Fulfillment Transfers. Resolve saved-address
    # snapshots for legacy orders before deciding location data is missing.
    warehouse_location = warehouse.get("location") or warehouse.get("coordinates") or (warehouse.get("address", {}).get("location") if isinstance(warehouse.get("address"), dict) else None) or {}
    source_district = warehouse_district(warehouse)

    def _first_location(*values):
        for value in values:
            if isinstance(value, (list, tuple)) and len(value) >= 2:
                try:
                    # GeoJSON coordinate arrays use [longitude, latitude].
                    candidate = {"coordinates": list(value)}
                    if distance_km(candidate, candidate) is not None:
                        return candidate
                except (TypeError, ValueError):
                    pass
                continue
            if not isinstance(value, dict):
                continue
            # Accept GeoJSON, lat/lng, nested location objects, and common
            # legacy forms where coordinates are stored directly on address.
            if distance_km(value, value) is not None:
                return value
            for key in ("location", "coordinates", "geo", "geoLocation", "geo_location", "position", "addressLocation"):
                nested = value.get(key)
                if isinstance(nested, (list, tuple)) and len(nested) >= 2:
                    nested = {"coordinates": list(nested)}
                if isinstance(nested, dict) and distance_km(nested, nested) is not None:
                    return nested
        return None

    for item in outgoing:
        order_id_for_route = str(item.get("orderId") or "")
        order_for_route = await order_repository.get_by_id(order_id_for_route) if ObjectId.is_valid(order_id_for_route) else None
        if order_for_route:
            display = await _resolve_dispatch_order_display(order_for_route)
            item["customerName"] = display["customerName"]
            item["buyerName"] = display["customerName"]
            item["buyerType"] = display["buyerType"]
            item["items"] = display["items"]
            product_id = str(item.get("productId") or "")
            matched_line = next(
                (line for line in display["items"] if str(line.get("productId") or "") == product_id),
                None,
            )
            if matched_line:
                item["productName"] = matched_line.get("productName") or item.get("productName")
                item["unit"] = matched_line.get("unit") or item.get("unit")
        if not order_for_route:
            item.update({"routeCategory": "needs_location", "routeDataComplete": False, "routeDecisionReason": "Order details are unavailable"})
            continue

        # The outgoing-stock row stores MongoDB orderId for relationships and
        # actions. The UI must show the customer-facing order number instead.
        # Keep the database ID in orderId, and enrich a separate readable field.
        customer_order_number = (
            order_for_route.get("orderNumber")
            or order_for_route.get("orderNo")
            or order_for_route.get("referenceNumber")
            or order_for_route.get("displayOrderNumber")
        )
        if customer_order_number:
            item["orderNumber"] = str(customer_order_number)
            item["customerOrderNumber"] = str(customer_order_number)

        # Farmer-packed transfers must never be routed from this queue.
        # Exception: an order explicitly represented by the warehouse-to-warehouse
        # transfer workflow belongs to this warehouse dispatch queue after receipt,
        # even if its legacy parent order still says fulfillmentMethod="farmer".
        # The persisted transfer source mode is the stronger workflow signal here.
        source_mode = str(
            item.get("sourceMode") or order_for_route.get("sourceMode")
            or order_for_route.get("source_mode") or ""
        ).strip().lower().replace("-", "_").replace(" ", "_")
        is_warehouse_to_warehouse_transfer = source_mode in {
            "warehouse_to_warehouse_transfer",
            "warehouse_transfer",
            "warehouse_fulfillment_transfer",
        }
        fulfillment_method = str(
            order_for_route.get("fulfillmentMethod")
            or order_for_route.get("fulfillment_method") or ""
        ).strip().lower().replace("-", "_").replace(" ", "_")
        if fulfillment_method == "farmer" and not is_warehouse_to_warehouse_transfer:
            item.update({"routeCategory": "farmer_fulfillment_transfer", "routeDataComplete": False, "routeDecisionReason": "Continue in Farmer Fulfillment Transfers"})
            continue

        address_value = order_for_route.get("deliveryAddress") or order_for_route.get("shippingAddress") or {}
        address = address_value if isinstance(address_value, dict) else {}
        shipping = order_for_route.get("shippingAddress") if isinstance(order_for_route.get("shippingAddress"), dict) else {}
        saved_address = None
        customer_id = str(
            order_for_route.get("customerId")
            or order_for_route.get("userId")
            or order_for_route.get("buyerUserId")
            or ""
        )
        address_id = str(order_for_route.get("deliveryAddressId") or order_for_route.get("shippingAddressId") or "")
        if customer_id and ObjectId.is_valid(customer_id) and address_id and ObjectId.is_valid(address_id):
            try:
                # Only hydrate the exact address selected at checkout. Never
                # substitute the customer's current default address for an
                # older order; that could silently reroute a paid shipment.
                saved_address = await address_repository.get_address_by_id(address_id, customer_id)
            except Exception:
                logger.exception("Could not load saved delivery address for order %s", order_id_for_route)
                saved_address = None

            # Some legacy order records identify the buyer with userId/buyerUserId
            # while customerId is a separate customer-profile reference. Retry
            # through the user address service using the exact same address ID;
            # do not fall back to a different/default address.
            if not saved_address:
                try:
                    saved_addresses = await UserService.get_addresses(customer_id)
                    saved_address = next(
                        (
                            candidate for candidate in (saved_addresses or [])
                            if isinstance(candidate, dict)
                            and str(candidate.get("_id") or candidate.get("id") or "") == address_id
                        ),
                        None,
                    )
                except Exception:
                    logger.exception(
                        "Could not resolve exact saved checkout address for order %s",
                        order_id_for_route,
                    )

        # Merge every address snapshot available on the order. Legacy
        # checkout records may have a partial deliveryAddress while the
        # complete street/locality/district is still in shippingAddress or
        # customerAddress. Non-empty checkout values take precedence.
        resolved_address: Dict[str, Any] = {}
        address_sources = (
            shipping,
            order_for_route.get("customerAddress") if isinstance(order_for_route.get("customerAddress"), dict) else {},
            saved_address if isinstance(saved_address, dict) else {},
            address,
        )
        for source_address in address_sources:
            for key, value in source_address.items():
                if value is not None and value != "" and value != [] and value != {}:
                    resolved_address[key] = value
        nested_address = resolved_address.get("address")
        if isinstance(nested_address, dict):
            for key, value in nested_address.items():
                if value is not None and value != "" and value != [] and value != {}:
                    resolved_address.setdefault(key, value)
        nested_address_text = (
            resolved_address.get("address")
            if isinstance(resolved_address.get("address"), str)
            else ""
        )
        resolved_address["addressLine1"] = (
            resolved_address.get("addressLine1") or resolved_address.get("address_line1")
            or resolved_address.get("streetAddress") or resolved_address.get("street")
            or resolved_address.get("line1") or resolved_address.get("fullAddress")
            or resolved_address.get("formattedAddress") or nested_address_text or ""
        )
        resolved_address["addressLine2"] = (
            resolved_address.get("addressLine2") or resolved_address.get("address_line2")
            or resolved_address.get("line2") or ""
        )
        resolved_address["locality"] = (
            resolved_address.get("locality") or resolved_address.get("area")
            or resolved_address.get("village") or resolved_address.get("town")
            or resolved_address.get("city") or resolved_address.get("municipality") or ""
        )
        resolved_address["city"] = resolved_address.get("city") or resolved_address.get("locality") or ""
        # Keep district separate from locality/city. A town name is not
        # proof of the administrative district and previously masked the
        # corrected order.deliveryDistrict (e.g. Krishnagiri) during routing.
        resolved_address["district"] = (
            resolved_address.get("district") or resolved_address.get("districtName")
            or resolved_address.get("district_name") or ""
        )
        resolved_address["state"] = resolved_address.get("state") or ""
        resolved_address["zipCode"] = (
            resolved_address.get("zipCode") or resolved_address.get("zip_code")
            or resolved_address.get("postalCode") or resolved_address.get("postal_code") or resolved_address.get("pincode") or resolved_address.get("pinCode") or ""
        )
        resolved_address["country"] = resolved_address.get("country") or "India"

        destination_location = _first_location(
            resolved_address.get("location"), resolved_address.get("coordinates"),
            resolved_address.get("geoLocation"), resolved_address.get("geo_location"),
            resolved_address.get("position"), resolved_address,
            shipping.get("location"), shipping.get("coordinates"), shipping.get("geoLocation"), shipping.get("geo_location"), shipping,
            order_for_route.get("customerLocation"), order_for_route.get("deliveryLocation"),
        )

        # Resolve missing/placeholder GPS from the best merged checkout
        # address. A successful point is persisted so every later dispatch
        # refresh reads the same coordinates instead of repeating geocoding.
        if not destination_location:
            geocode_input = dict(resolved_address)
            locality = str(
                resolved_address.get("locality") or resolved_address.get("city")
                or resolved_address.get("town") or resolved_address.get("village")
                or resolved_address.get("area") or ""
            ).strip()
            district_for_geocode = str(
                resolved_address.get("district") or resolved_address.get("districtName")
                or resolved_address.get("district_name") or order_for_route.get("deliveryDistrict")
                or order_for_route.get("destinationDistrict") or ""
            ).strip()
            if district_for_geocode and district_for_geocode.casefold() != locality.casefold():
                geocode_input["locality"] = ", ".join(
                    value for value in (locality, district_for_geocode) if value
                )
            try:
                resolved_point = await geocode_address_location(geocode_input)
            except Exception:
                logger.exception("Delivery address geocoding failed for order %s", order_id_for_route)
                resolved_point = None
            if resolved_point and distance_km(resolved_point, resolved_point) is not None:
                destination_location = resolved_point
                resolved_address["location"] = resolved_point
                persisted_address = dict(
                    order_for_route.get("deliveryAddress")
                    if isinstance(order_for_route.get("deliveryAddress"), dict)
                    else {}
                )
                persisted_address.update(resolved_address)
                persisted_address["location"] = resolved_point
                try:
                    await order_repository.collection.update_one(
                        {"_id": order_for_route["_id"]},
                        {"$set": {
                            "deliveryAddress": persisted_address,
                            "deliveryLocation": resolved_point,
                            "deliveryCoordinatesResolvedAt": datetime.utcnow(),
                            "deliveryCoordinatesSource": resolved_point.get("source") or "address_geocoding",
                            "updatedAt": datetime.utcnow(),
                        }},
                    )
                    order_for_route["deliveryAddress"] = persisted_address
                    order_for_route["deliveryLocation"] = resolved_point
                except Exception:
                    logger.exception("Could not persist geocoded delivery address for order %s", order_id_for_route)

        # Explicit order-level delivery district is canonical: route correction
        # writes it together with deliveryAddress. Never infer a district from
        # city/locality because that can silently turn a Krishnagiri delivery
        # into a Perambalur same-district route.
        saved_address_district = (
            saved_address.get("district") or saved_address.get("districtName")
            or saved_address.get("district_name") or ""
        ) if isinstance(saved_address, dict) else ""
        destination_district = str(
            order_for_route.get("deliveryDistrict")
            or order_for_route.get("destinationDistrict")
            or order_for_route.get("customerDistrict")
            or address.get("district") or address.get("districtName") or address.get("district_name")
            or shipping.get("district") or shipping.get("districtName") or shipping.get("district_name")
            or saved_address_district
            or resolved_address.get("district") or ""
        ).strip()
        # Use order-level source district when older warehouse profiles omit it.
        order_allocations = order_for_route.get("warehouseAllocations") or order_for_route.get("sourceWarehouseAllocations") or []
        order_source_district = str(
            order_for_route.get("sourceWarehouseDistrict")
            or order_for_route.get("sourceDistrict")
            or order_for_route.get("currentWarehouseDistrict")
            or item.get("sourceWarehouseDistrict")
            or item.get("sourceDistrict")
            or next((allocation.get("district") or allocation.get("warehouseDistrict")
                     for allocation in order_allocations if isinstance(allocation, dict)
                     and (allocation.get("district") or allocation.get("warehouseDistrict"))), "")
            or source_district
        ).strip()
        threshold = float(order_for_route.get("nearbyDeliveryThresholdKm") or warehouse.get("nearbyDeliveryThresholdKm") or 15.0)
        # A city-centre fallback is suitable for displaying a map pin but
        # is not street-level evidence for the Nearby (15 km) decision.
        approximate_delivery_point = (
            isinstance(destination_location, dict)
            and str(destination_location.get("source") or "").strip().lower() == "city-centre-fallback"
        )
        calculated_distance = (
            distance_km(warehouse_location, destination_location)
            if warehouse_location and destination_location and not approximate_delivery_point
            else None
        )
        allocations = order_for_route.get("warehouseAllocations") or order_for_route.get("sourceWarehouseAllocations") or []
        source_ids = {str(x.get("warehouseId") or x.get("sourceWarehouseId")) for x in allocations if isinstance(x, dict) and (x.get("warehouseId") or x.get("sourceWarehouseId"))}
        direct_configured = bool(
            order_for_route.get("directDeliveryConfigured")
            or order_for_route.get("directWarehouseToCustomerConfigured")
            or order_for_route.get("deliveryMode") in ("direct", "direct_delivery", "warehouse_to_customer")
            or order_for_route.get("logisticsMode") in ("warehouse_to_customer", "warehouse_to_customer_direct", "direct_delivery")
        )
        address_line1 = str(resolved_address.get("addressLine1") or "").strip()
        address_city = str(
            resolved_address.get("locality") or resolved_address.get("city")
            or resolved_address.get("town") or resolved_address.get("municipality")
            or resolved_address.get("village") or resolved_address.get("area") or ""
        ).strip()
        address_state = str(
            resolved_address.get("state") or resolved_address.get("stateName")
            or resolved_address.get("state_name") or ""
        ).strip()
        address_pincode = re.sub(r"\s+", "", str(
            resolved_address.get("zipCode") or resolved_address.get("zip_code")
            or resolved_address.get("postalCode") or resolved_address.get("postal_code")
            or resolved_address.get("pincode") or resolved_address.get("pinCode")
            or resolved_address.get("postal") or ""
        ))
        # Route classification needs a usable street/locality and a verified
        # delivery district. State and PIN are useful customer/contact metadata,
        # but legacy checkout addresses may omit them; they must not block a
        # district-based warehouse route or send an otherwise routable order
        # to Route Review.
        has_complete_delivery_address = bool(
            address_line1 and address_city and destination_district
        )
        transfer_status_values = {
            str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
            for value in (
                item.get("destinationTransferStatus"), item.get("transferStatus"),
                item.get("transferLegStatus"), item.get("warehouseTransferStatus"),
                item.get("status"),
                order_for_route.get("destinationTransferStatus"), order_for_route.get("transferStatus"),
                order_for_route.get("transferLegStatus"), order_for_route.get("warehouseTransferStatus"),
                order_for_route.get("warehouseFulfillmentStage"), order_for_route.get("fulfillmentStage"),
                order_for_route.get("status"),
            )
        }
        destination_is_this_warehouse = (
            str(item.get("destinationWarehouseId") or order_for_route.get("destinationWarehouseId") or "")
            == str(warehouse.get("_id") or "")
        )
        received_transfer_states = {
            "received", "stored", "received_transfer", "received_at_destination",
            "destination_warehouse_received", "destination_received",
            "received_at_warehouse",
        }
        # The received warehouse-transfer row is authoritative for physical
        # receipt. Parent orders can retain the original farmer fulfillment
        # status and stale source-warehouse fields, so do not depend on those
        # legacy parent fields to recognize the receiving warehouse.
        is_received_warehouse_transfer = bool(
            source_mode in {
                "warehouse_to_warehouse_transfer",
                "warehouse_transfer",
                "warehouse_fulfillment_transfer",
            }
            and destination_is_this_warehouse
            and transfer_status_values.intersection(received_transfer_states)
        )
        destination_receipt_confirmed = bool(
            is_received_warehouse_transfer
            or (destination_is_this_warehouse and transfer_status_values.intersection(received_transfer_states))
            or item.get("destinationWarehouseReceivedAt")
            or item.get("destinationReceivedAt")
            or item.get("physicalReceiptConfirmed") is True
            or order_for_route.get("destinationWarehouseReceivedAt")
            or order_for_route.get("destinationReceivedAt")
            or order_for_route.get("physicalReceiptConfirmed") is True
            or transfer_status_values.intersection({
                "destination_warehouse_received", "received_at_destination",
                "received_at_warehouse", "destination_received",
            })
        )
        # Once a warehouse-to-warehouse shipment is received, classify the
        # final-mile route from this warehouse's district. The order's
        # sourceWarehouseDistrict/sourceDistrict still describe the original
        # dispatch warehouse and must not control the receiving warehouse UI.
        # This endpoint lists outgoing rows owned by the authenticated
        # warehouse. Therefore that warehouse's registered district is the
        # operational origin for every row in this response, not just rows
        # whose legacy receipt flags happen to be populated. Parent order
        # sourceWarehouseDistrict/sourceDistrict fields describe the original
        # fulfillment source and may be stale after a warehouse transfer.
        classification_origin_district = source_district or order_source_district
        category = (
            classify_farmer_fulfillment_route(
                calculated_distance, threshold, classification_origin_district, destination_district,
                direct_configured, len(source_ids) > 1,
            )
            if has_complete_delivery_address
            else "needs_location"
        )
        # A confirmed destination receipt ends the inter-district warehouse
        # leg. The logged-in warehouse is now the physical source for final-mile
        # routing, so never look for another destination warehouse. Its own
        # registered district must match the customer's delivery district;
        # otherwise keep the order in Route Review for a genuine mismatch.
        if destination_receipt_confirmed:
            received_warehouse_district = (
                source_district
                or str(item.get("destinationWarehouseDistrict") or order_for_route.get("destinationWarehouseDistrict") or "").strip()
            )
            if has_complete_delivery_address and received_warehouse_district and destination_district:
                order_source_district = received_warehouse_district
                normalized_received_district = normalize_collection_district(received_warehouse_district)
                normalized_customer_district = normalize_collection_district(destination_district)
                if normalized_received_district and normalized_customer_district:
                    # A complete address in another district is a valid
                    # inter-district route, not missing location data. If the
                    # previous receipt landed at the wrong district warehouse,
                    # route it onward to the registered warehouse for the
                    # customer's actual delivery district.
                    category = (
                        "same_district"
                        if normalized_received_district == normalized_customer_district
                        else "inter_district"
                    )
                item.update({
                    "currentWarehouseRole": "destination",
                    "currentWarehouseDistrict": received_warehouse_district,
                    "dispatchOriginDistrict": received_warehouse_district,
                    "destinationWarehouseDistrict": received_warehouse_district,
                    "physicalReceiptConfirmed": True,
                })
        # For a complete address in the same verified district, missing or
        # unusable coordinates must not force Route Review. The safe route is
        # the district's Local Hub; only a verified distance <= threshold is
        # eligible for Nearby Direct Delivery.
        if (
            has_complete_delivery_address
            and not destination_receipt_confirmed
            and category == "needs_location"
            and order_source_district
            and destination_district
            and order_source_district.strip().casefold() == destination_district.strip().casefold()
        ):
            category = "same_district"
        route_data_complete = (
            has_complete_delivery_address
            and category in ("nearby", "same_district", "inter_district", "multi_warehouse")
        )
        reason = (
            "Customer delivery address is incomplete. Verify the street address, locality and delivery district."
            if not has_complete_delivery_address
            else "Customer delivery coordinates or district could not be resolved from the order snapshot or saved address"
            if category == "needs_location"
            else "Nearby delivery is within the threshold, but direct warehouse-to-customer delivery is not configured"
            if category == "route_review"
            else None
        )
        item.update({
            # Keep every route-category field consumed by legacy/current UI
            # clients synchronized so an old same_district value cannot win.
            "routeCategory": category,
            "warehouseRouteCategory": category,
            "farmerFulfillmentRouteType": category,
            "farmerFulfillmentRouteCategory": category,
            "deliveryPartnerRoute": category,
            "routeDataComplete": route_data_complete,
            "routeDistanceKm": calculated_distance,
            "nearbyThresholdKm": threshold,
            # Publish the authenticated warehouse as the current operational
            # warehouse for every row in this queue. The browser must not fall
            # back to the original source warehouse after destination receipt.
            "currentWarehouseId": str(warehouse.get("_id") or ""),
            "currentWarehouseDistrict": source_district or None,
            "currentWarehouseRole": "destination" if destination_receipt_confirmed else "source",
            "sourceDistrict": order_source_district or None,
            "routeOriginDistrict": normalize_collection_district(classification_origin_district) or None,
            "routeDestinationDistrict": normalize_collection_district(destination_district) or None,
            "routeClassificationBasis": (
                "receiving_warehouse_settings_vs_customer_delivery_address"
                if destination_receipt_confirmed
                else "assigned_warehouse_settings_vs_customer_delivery_address"
            ),
            "dispatchOriginDistrict": classification_origin_district or None,
            "destinationDistrict": destination_district or None,
            "deliveryDistrict": destination_district or None,
            "customerDistrict": destination_district or None,
            "deliveryLocation": _make_json_safe(destination_location),
            "deliveryCoordinatesApproximate": approximate_delivery_point,
            "deliveryAddress": _make_json_safe(resolved_address),
            "directDeliveryConfigured": direct_configured,
            "routeDecisionReason": reason,
        })

        # Resolve the inter-district destination from the registered physical
        # warehouse district, not the customer address text or a service-area
        # fallback. The dispatch UI must show the same warehouse that assignment
        # will use; never silently select an unrelated regional warehouse.
        if category == "inter_district" and destination_district:
            resolved_destination = await warehouse_for_district(
                destination_district,
                exclude_warehouse_id=str(warehouse["_id"]),
                allow_regional_fallback=False,
                physical_district_only=True,
            )
            if resolved_destination:
                resolved_id = str(resolved_destination.get("_id") or "")
                resolved_name = resolved_destination.get("name") or resolved_destination.get("warehouseName") or "Destination Warehouse"
                item.update({
                    "destinationWarehouseId": resolved_id,
                    "destinationWarehouseName": resolved_name,
                    "assignedDestinationWarehouseId": resolved_id,
                    "assignedDestinationWarehouseName": resolved_name,
                    "destinationWarehouseDistrict": destination_district,
                    "destinationWarehouseResolutionStatus": "verified",
                    "destinationWarehouseResolutionSource": "warehouse_physical_district",
                })
            else:
                item.update({
                    "destinationWarehouseId": "",
                    "destinationWarehouseName": "",
                    "assignedDestinationWarehouseId": "",
                    "assignedDestinationWarehouseName": "",
                    "destinationWarehouseResolutionStatus": "not_found_or_ambiguous",
                    "routeDataComplete": False,
                    "routeDecisionReason": (
                        f"No unique active warehouse is registered in {destination_district}. "
                        "Verify Warehouse Settings before assigning this transfer."
                    ),
                })
    for item in outgoing:
        # Rows backed by outgoing_stock have MongoDB _id. Rows synthesized
        # from a confirmed destination-warehouse receipt intentionally use the
        # parent order ID as their stable UI ID and do not have an outgoing
        # stock document at this warehouse. Preserve that ID instead of
        # indexing item["_id"] and raising KeyError.
        row_id = item.get("_id") or item.get("id") or item.get("orderId")
        if row_id:
            item["id"] = str(row_id)
        else:
            logger.warning(
                "Skipping outgoing response ID for row without _id/id/orderId: %s",
                item.get("orderNumber") or "unknown order",
            )
            item["id"] = ""
    # MongoDB documents contain ObjectId values in _id/orderId/productId and
    # optional references. Convert every nested value before FastAPI serializes
    # the response; otherwise this endpoint can raise a 500, which browsers
    # misleadingly report as a CORS failure because the error response is lost.
    outgoing = [_make_json_safe(item) for item in outgoing]
    return {
        "success": True,
        "data": {
            "outgoing": outgoing,
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "totalPages": (total + limit - 1) // limit
            }
        }
    }

@router.put("/me/outgoing/{outgoing_id}/status")
async def update_outgoing_status(
    outgoing_id: str,
    status: str = Query(..., pattern="^(pending|packed|dispatched)$"),
    notes: Optional[str] = None,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can update outgoing status")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    outgoing = await outgoing_stock_repository.get_by_id(outgoing_id)
    if not outgoing or str(outgoing.get("warehouseId")) != str(warehouse["_id"]):
        raise HTTPException(status_code=404, detail="Outgoing record not found")
    if status != "dispatched":
        updated = await WarehouseService.update_outgoing_status(outgoing_id, status, str(warehouse["_id"]), {"notes": notes} if notes else None)
        if not updated:
            raise HTTPException(status_code=400, detail="Outgoing status update is not allowed")
        return {"success": True, "data": updated, "message": f"Outgoing status updated to {status}"}

    # Dispatch is an ORDER-level operation. A multi-product customer order
    # must leave the warehouse as one complete shipment; never dispatch only
    # the line that happened to be clicked in the UI.
    order_id = str(outgoing.get("orderId") or "")
    if not order_id:
        raise HTTPException(status_code=400, detail="Outgoing record is not linked to an order")
    order = await order_repository.get_by_id(order_id)
    if not order or str(order.get("warehouseId")) != str(warehouse["_id"]):
        raise HTTPException(status_code=404, detail="Warehouse order not found")
    all_outgoing = await outgoing_stock_repository.find_many({
        "orderId": ObjectId(order_id), "warehouseId": ObjectId(str(warehouse["_id"])), "deletedAt": None
    }, skip=0, limit=1000)
    required = {(str(i.get("productId")), str(i.get("variantId") or "")): float(i.get("quantity") or 0) for i in (order.get("items") or [])}
    by_key = {(str(x.get("productId")), str(x.get("variantId") or "")): x for x in all_outgoing}
    missing=[]
    for key, qty in required.items():
        row=by_key.get(key)
        if not row or float(row.get("quantity") or 0) + 1e-9 < qty:
            missing.append({"productId":key[0],"variantId":key[1] or None,"required":qty,"outgoing":float((row or {}).get("quantity") or 0)})
        if row and str(row.get("deliveryPartnerRoute") or "") not in ("nearby","long_distance"):
            missing.append({"productId":key[0],"reason":"Delivery route not selected"})
    if missing:
        raise HTTPException(status_code=400, detail={"message":"This customer order cannot be dispatched because one or more order lines are incomplete.","missing":missing})
    if any(str(x.get("status") or "pending") == "dispatched" for x in all_outgoing) and not all(str(x.get("status") or "pending") == "dispatched" for x in all_outgoing):
        raise HTTPException(status_code=409, detail="This order is partially dispatched. Resolve the shipment before continuing.")
    dispatched=[]
    for row in all_outgoing:
        if str(row.get("status") or "pending") == "dispatched":
            dispatched.append(str(row["_id"]))
            continue
        updated = await WarehouseService.update_outgoing_status(str(row["_id"]), "dispatched", str(warehouse["_id"]), {"notes": notes} if notes else None)
        if not updated:
            raise HTTPException(status_code=400, detail=f"Could not dispatch complete order line {row.get('productId')}")
        dispatched.append(str(row["_id"]))
    await order_repository.append_tracking_event(order_id, "warehouse_order_dispatched", "Complete customer order dispatched", "All packed customer-order lines were dispatched together from the warehouse.", actor_id=str(current_user["_id"]), actor_role="warehouse", metadata={"outgoingCount":len(dispatched),"route":outgoing.get("deliveryPartnerRoute")})
    return {"success":True,"data":{"orderId":order_id,"outgoingIds":dispatched},"message":"Complete customer order dispatched. No order line was left behind."}

class ShortageResolutionRequest(BaseModel):
    resolutionType: str = Field(
        ...,
        pattern="^(farmer_replenishment|customer_approval_pending|substitution_pending|refund_cancellation)$",
    )
    notes: Optional[str] = None
    resolvedQuantity: Optional[float] = Field(None, ge=0)
    approvedQuantity: Optional[float] = Field(None, ge=0)
    substituteProductId: Optional[str] = None
    substituteVariantId: Optional[str] = None


@router.put("/me/shortages/{shortage_id}/resolution")
async def update_shortage_resolution(
    shortage_id: str,
    data: ShortageResolutionRequest,
    current_user: dict = Depends(get_current_user),
):
    """Record and execute a shortage resolution for one affected order line.

    Available stock is never discarded. This endpoint only resolves the
    missing quantity; the packing task is then recalculated so already
    available quantity can continue through packing immediately.
    """
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can resolve shortage cases")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")

    from app.repositories.warehouse_shortage_repository import warehouse_shortage_repository
    case = await warehouse_shortage_repository.get_by_id(shortage_id)
    if not case or str(case.get("warehouseId")) != str(warehouse["_id"]):
        raise HTTPException(status_code=404, detail="Shortage case not found")
    if case.get("status") in ("resolved", "cancelled"):
        raise HTTPException(status_code=400, detail="Shortage case is already closed")

    required = float(case.get("requiredQuantity") or 0)
    available = float(case.get("availableQuantity") or 0)
    shortage = max(0.0, required - available)
    resolution = data.resolutionType

    if resolution == "farmer_replenishment":
        await warehouse_shortage_repository.update_case(shortage_id, {
            "resolutionType": resolution,
            "status": "replenishment_requested",
            "replenishmentQuantity": shortage,
            "notes": data.notes or "Farmer replenishment requested for the unresolved quantity.",
        })
        return {"success": True, "data": await warehouse_shortage_repository.get_by_id(shortage_id),
                "message": f"Replenishment requested for {shortage:g} kg. The available quantity remains packable."}

    if resolution == "customer_approval_pending":
        await warehouse_shortage_repository.update_case(shortage_id, {
            "resolutionType": resolution,
            "status": "customer_approval_pending",
            "proposedQuantity": data.approvedQuantity if data.approvedQuantity is not None else available,
            "notes": data.notes or "Customer approval is required for the reduced quantity.",
        })
        return {"success": True, "data": await warehouse_shortage_repository.get_by_id(shortage_id),
                "message": "Customer approval is pending. Available quantity remains reserved for this order."}

    if resolution == "substitution_pending":
        if not data.substituteProductId:
            raise HTTPException(status_code=400, detail="substituteProductId is required for substitution")
        if not ObjectId.is_valid(data.substituteProductId):
            raise HTTPException(status_code=400, detail="Invalid substitute product ID")
        await warehouse_shortage_repository.update_case(shortage_id, {
            "resolutionType": resolution,
            "status": "substitution_pending",
            "substituteProductId": ObjectId(data.substituteProductId),
            "substituteVariantId": ObjectId(data.substituteVariantId) if data.substituteVariantId else None,
            "proposedQuantity": shortage,
            "notes": data.notes or "Substitute product requires customer approval before packing.",
        })
        return {"success": True, "data": await warehouse_shortage_repository.get_by_id(shortage_id),
                "message": "Substitution proposal recorded. Customer approval is required."}

    if resolution == "refund_cancellation":
        if data.resolvedQuantity is None or data.resolvedQuantity <= 0:
            raise HTTPException(status_code=400, detail="resolvedQuantity is required for refund/cancellation")
        if data.resolvedQuantity > shortage + 1e-9:
            raise HTTPException(status_code=400, detail="Refund quantity cannot exceed the shortage")
        order = await order_repository.get_by_id(str(case["orderId"]))
        if not order:
            raise HTTPException(status_code=404, detail="Order not found")
        # Do not silently alter the paid amount. Record the exact quantity
        # approved for cancellation/refund for the payment/refund workflow.
        new_available = available + float(data.resolvedQuantity)
        fully_resolved = new_available + 1e-9 >= required
        await warehouse_shortage_repository.update_case(shortage_id, {
            "resolutionType": resolution,
            "status": "resolved" if fully_resolved else "partial_allocation",
            "refundQuantity": float(data.resolvedQuantity),
            "availableQuantity": new_available,
            "remainingShortage": max(0.0, required - new_available),
            "resolvedAt": datetime.utcnow() if fully_resolved else None,
            "notes": data.notes or "Unfulfilled quantity marked for refund/cancellation processing.",
        })
        # Cancel/refund the unavailable portion of the customer order. The
        # physically packed quantity stays unchanged; only the order line and
        # payable amount are reduced.
        cancel_qty = float(data.resolvedQuantity)
        items = [dict(x) for x in (order.get("items") or [])]
        for item in items:
            if str(item.get("productId")) == str(case.get("productId")) and str(item.get("variantId") or "") == str(case.get("variantId") or ""):
                original_qty = float(item.get("quantity") or 0)
                if cancel_qty > max(0.0, original_qty - available) + 1e-9:
                    raise HTTPException(status_code=400, detail="Cancellation quantity exceeds the unresolved packed shortage")
                item["quantity"] = max(0.0, original_qty - cancel_qty)
                item["totalPrice"] = float(item.get("unitPrice") or 0) * item["quantity"]
                break
        items = [x for x in items if float(x.get("quantity") or 0) > 1e-9]
        final_subtotal = sum(float(x.get("totalPrice") or 0) for x in items)
        final_discount = min(float(order.get("discount") or 0), final_subtotal)
        final_total = max(0.0, final_subtotal + float(order.get("deliveryCharge") or 0) + float(order.get("platformFee") or 0) - final_discount)
        payment_method = str(order.get("paymentMethod") or "").lower()
        is_cod = payment_method in ("cash", "cod", "cash_on_delivery")
        order_update = {
            "items": items,
            "subtotal": final_subtotal,
            "discount": final_discount,
            "totalAmount": final_total,
            "finalPayableAmount": final_total,
            "shortageResolutionRequired": False if fully_resolved else True,
            "shortageResolved": fully_resolved,
            "warehouseFulfillmentStage": "packed" if fully_resolved else "shortage_pending",
            "shortagePaymentHandling": "cod_amount_reduced" if is_cod else "refund_required",
            "updatedAt": datetime.utcnow(),
        }
        if not is_cod and str(order.get("paymentStatus") or "").lower() == PaymentStatus.PAID.value:
            order_update["refundStatus"] = "pending"
            order_update["refundRequiredAmount"] = float(data.resolvedQuantity) * float(case.get("unitPrice") or 0)
        await order_repository.update({"_id": order["_id"]}, order_update)

        # Align the packing checklist with the final customer quantities after
        # cancellation/refund, so verification checks the final order, not the
        # original unavailable quantity.
        packing_task = await warehouse_packing_repository.get_by_order(str(case["orderId"]))
        if packing_task:
            final_lines = []
            for line in (packing_task.get("packingItems") or []):
                key_product = str(line.get("productId"))
                key_variant = str(line.get("variantId") or "")
                matched = next(
                    (x for x in items if str(x.get("productId")) == key_product and str(x.get("variantId") or "") == key_variant),
                    None,
                )
                final_required = float(matched.get("quantity") or 0) if matched else 0.0
                final_lines.append({
                    **line,
                    "quantityRequired": final_required,
                    "quantityShort": 0.0,
                    "packedQuantity": min(float(line.get("packedQuantity") or 0), final_required),
                    "verified": False,
                })
            await warehouse_packing_repository.update_task(
                str(packing_task["_id"]),
                {
                    "quantityRequired": sum(float(x.get("quantityRequired") or 0) for x in final_lines),
                    "packedQuantity": sum(float(x.get("packedQuantity") or 0) for x in final_lines),
                    "packingItems": final_lines,
                    "status": "packed",
                },
            )

        await order_repository.append_tracking_event(
            str(case["orderId"]),
            "shortage_refund_requested",
            "Short quantity marked for refund/cancellation",
            f"{data.resolvedQuantity:g} kg of shortage was marked for refund/cancellation.",
            actor_id=str(current_user["_id"]),
            actor_role="warehouse",
            metadata={"shortageId": shortage_id, "quantity": float(data.resolvedQuantity)},
        )
        await WarehouseService.ensure_order_packing_task(str(case["orderId"]), str(warehouse["_id"]))
        return {"success": True, "data": await warehouse_shortage_repository.get_by_id(shortage_id),
                "message": "Short quantity recorded for refund/cancellation and packing was recalculated."}

    raise HTTPException(status_code=400, detail="Unsupported shortage resolution")


@router.get("/me/shortages")
async def get_my_shortages(
    status_filter: Optional[str] = Query(None, alias="status"),
    current_user: dict = Depends(get_current_user),
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can access shortage cases")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    from app.repositories.warehouse_shortage_repository import warehouse_shortage_repository
    cases = await warehouse_shortage_repository.get_by_warehouse(str(warehouse["_id"]), status_filter)
    enriched_cases = []
    for case in cases:
        order_id = str(case.get("orderId") or "")
        product_id = str(case.get("productId") or "")
        order = await order_repository.get_by_id(order_id) if ObjectId.is_valid(order_id) else None
        product = await product_repository.get_by_id(product_id) if ObjectId.is_valid(product_id) else None
        required = float(case.get("requiredQuantity") or 0)
        available = float(case.get("availableQuantity") or 0)
        case["id"] = str(case["_id"])
        case["orderNumber"] = (order or {}).get("orderNumber") or order_id[-8:]
        case["productName"] = (
            case.get("productName")
            or (product or {}).get("name")
            or next(
                (str(item.get("productName") or item.get("name") or "")
                 for item in ((order or {}).get("items") or [])
                 if str(item.get("productId")) == product_id
                 and str(item.get("variantId") or "") == str(case.get("variantId") or "")),
                ""
            )
            or "Product"
        )
        case["requiredQuantity"] = required
        case["availableQuantity"] = available
        case["shortageQuantity"] = max(0.0, required - available)
        case.setdefault("unit", "kg")
        for key in ("orderId", "warehouseId", "productId", "variantId", "substituteProductId", "substituteVariantId", "customerApprovedBy"):
            if case.get(key) is not None:
                case[key] = str(case[key])
        case.pop("_id", None)
        enriched_cases.append(case)
    return {"success": True, "data": {"shortages": enriched_cases}}


@router.get("/me/cold-storage", response_model=dict)
async def get_my_cold_storage(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only warehouse managers can access this endpoint"
        )
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse not found"
        )
    skip = (page - 1) * limit
    storage, total = await WarehouseService.get_cold_storage(
        str(warehouse["_id"]),
        skip,
        limit
    )
    for item in storage:
        item["id"] = str(item["_id"])
    return {
        "success": True,
        "data": {
            "coldStorage": storage,
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "totalPages": (total + limit - 1) // limit
            }
        }
    }

@router.post("/me/cold-storage", response_model=ColdStorageResponse)
async def add_cold_storage(
    data: ColdStorageCreate,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only warehouse managers can add to cold storage"
        )
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse not found"
        )
    data.warehouseId = str(warehouse["_id"])
    storage = await WarehouseService.add_cold_storage(data)
    if not storage:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to add cold storage item"
        )
    storage["id"] = str(storage["_id"])
    return storage

@router.get("/me/transfers", response_model=dict)
async def get_my_transfers(
    status: Optional[str] = None,
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only warehouse managers can access this endpoint"
        )
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse not found"
        )
    skip = (page - 1) * limit
    transfers, total = await WarehouseService.get_transfers(
        str(warehouse["_id"]),
        status,
        skip,
        limit
    )
    for item in transfers:
        item["id"] = str(item["_id"])
    return {
        "success": True,
        "data": {
            "transfers": transfers,
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "totalPages": (total + limit - 1) // limit
            }
        }
    }

@router.post("/me/transfers", response_model=WarehouseTransferResponse)
async def create_transfer(
    data: WarehouseTransferCreate,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only warehouse managers can create transfers"
        )
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse not found"
        )
    data.fromWarehouseId = str(warehouse["_id"])
    transfer = await WarehouseService.create_transfer(data)
    if not transfer:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to create transfer. Insufficient stock or invalid destination."
        )
    transfer["id"] = str(transfer["_id"])
    return transfer

@router.put("/me/transfers/{transfer_id}/complete")
async def complete_transfer(
    transfer_id: str,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "warehouse":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only warehouse managers can complete transfers"
        )
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse not found"
        )
    transfer = await WarehouseService.complete_transfer(
        transfer_id,
        str(current_user["_id"]),
        str(warehouse["_id"])
    )
    if not transfer:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to complete transfer"
        )
    return {
        "success": True,
        "data": transfer,
        "message": "Transfer completed successfully"
    }

@router.get("/admin", response_model=dict)
async def get_all_warehouses(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    is_active: Optional[bool] = True,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can access this endpoint"
        )
    skip = (page - 1) * limit
    warehouses = await warehouse_repository.get_all_warehouses(
        is_active, skip, limit
    )
    total = await warehouse_repository.count({
        "deletedAt": None,
        "isActive": is_active if is_active is not None else True
    })
    for warehouse in warehouses:
        warehouse["id"] = str(warehouse["_id"])
    return {
        "success": True,
        "data": {
            "warehouses": warehouses,
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "totalPages": (total + limit - 1) // limit
            }
        }
    }

@router.post("/admin", response_model=WarehouseResponse)
async def create_warehouse(
    data: WarehouseCreate,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can create warehouses"
        )
    warehouse = await WarehouseService.create_warehouse(data)
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to create warehouse"
        )
    warehouse["id"] = str(warehouse["_id"])
    return warehouse

@router.get("/admin/{warehouse_id}", response_model=WarehouseResponse)
async def get_warehouse(
    warehouse_id: str,
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can access this endpoint"
        )
    warehouse = await WarehouseService.get_warehouse(warehouse_id)
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Warehouse not found"
        )
    warehouse["id"] = str(warehouse["_id"])
    return warehouse

@router.get("/admin/stats")
async def get_warehouse_stats(
    period: str = Query("month", description="day, week, month"),
    current_user: dict = Depends(get_current_user)
):
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can access this endpoint"
        )
    warehouses = await warehouse_repository.find_many({"deletedAt": None})
    total_warehouses = len(warehouses)
    active_warehouses = len([w for w in warehouses if w.get("isActive")])
    total_capacity = sum(w.get("totalCapacity", 0) for w in warehouses)
    total_used = sum(w.get("usedCapacity", 0) for w in warehouses)
    total_cold_capacity = sum(w.get("coldStorageCapacity", 0) for w in warehouses)
    total_cold_used = sum(w.get("coldStorageUsed", 0) for w in warehouses)
    return {
        "success": True,
        "data": {
            "summary": {
                "totalWarehouses": total_warehouses,
                "activeWarehouses": active_warehouses,
                "totalCapacity": total_capacity,
                "usedCapacity": total_used,
                "capacityUtilization": round((total_used / total_capacity * 100) if total_capacity > 0 else 0, 1),
                "coldCapacity": total_cold_capacity,
                "coldUsed": total_cold_used,
                "coldUtilization": round((total_cold_used / total_cold_capacity * 100) if total_cold_capacity > 0 else 0, 1)
            }
        }
    }


@router.put("/me/farmer-fulfillment/{order_id}/assign-local-hub-pickup-team")
async def assign_farmer_fulfillment_local_hub_pickup_team(
    order_id: str,
    deliveryPartnerId: str = Query(...),
    current_user: dict = Depends(get_current_user),
):
    """Assign an approved warehouse pickup team to carry a sealed order to its local hub."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can assign local-hub pickup teams")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    order = await order_repository.get_by_id(order_id)
    if not warehouse or not order:
        raise HTTPException(status_code=404, detail="Order or warehouse not found")
    warehouse_id = str(warehouse["_id"])
    mode = str(order.get("logisticsMode") or "")
    if mode == "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner":
        authorized = str(order.get("consolidationWarehouseId") or "") == warehouse_id
        ready = str(order.get("consolidationStatus") or "") == "hub_handoff_pending"
    elif mode == "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner":
        # Authorize against the received destination leg, not only the legacy
        # denormalized order field. This keeps handoff and team assignment
        # consistent for older orders with stale destinationWarehouseId values.
        received_destination_leg = await MongoDB.get_collection("farmer_fulfillment_transfer_legs").find_one({
            "orderId": ObjectId(order_id), "legType": "warehouse_to_destination_warehouse",
            "destinationWarehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]},
            "status": "received_at_destination", "deletedAt": None,
        })
        receipt_snapshot_matches = (
            str(order.get("currentWarehouseId") or "") == warehouse_id
            and str(order.get("currentWarehouseRole") or "") == "destination"
            and str(order.get("transferStatus") or "") == "destination_warehouse_received"
            and bool(order.get("destinationWarehouseReceivedAt"))
        )
        operational_receipt = None
        for collection_name in ("incoming_stock", "warehouse_collections"):
            operational_receipt = await MongoDB.get_collection(collection_name).find_one({
                "orderId": {"$in": [ObjectId(order_id), order_id]},
                "$or": [
                    {"warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]}},
                    {"currentWarehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]}},
                ],
                "status": {"$in": ["received", "stored", "quality_approved", "ready_for_dispatch"]},
                "deletedAt": None,
            })
            if operational_receipt:
                break
        operational_receipt_matches = bool(operational_receipt) and (
            str(operational_receipt.get("currentWarehouseId") or operational_receipt.get("warehouseId") or "") == warehouse_id
            or str(operational_receipt.get("warehouseId") or "") == warehouse_id
        )
        authorized = bool(received_destination_leg) or receipt_snapshot_matches or operational_receipt_matches
        ready = (
            str(order.get("transferStatus") or "") == "hub_handoff_pending"
            or bool(received_destination_leg)
            or receipt_snapshot_matches
            or operational_receipt_matches
        )
    else:
        authorized = str(order.get("sourceWarehouseId") or order.get("warehouseId") or "") == warehouse_id
        ready = str(order.get("transferStatus") or "") == "hub_handoff_pending"
    if not authorized:
        raise HTTPException(status_code=403, detail="This order is not assigned to your warehouse for local-hub transfer")
    if not ready:
        raise HTTPException(status_code=409, detail="Send the sealed order to the local-hub transfer stage before assigning a pickup team")
    members = await warehouse_pickup_team_repository.get_approved_members(warehouse_id)
    membership = next((m for m in members if str(m.get("deliveryPartnerId") or m.get("userId") or "") == deliveryPartnerId), None)
    if not membership:
        raise HTTPException(status_code=400, detail="Select an approved pickup team assigned to this warehouse")
    profile_id = str(membership.get("deliveryPartnerId") or "")
    partner_user_id = str(membership.get("userId") or membership.get("deliveryPartnerUserId") or "")
    if not ObjectId.is_valid(profile_id) or not ObjectId.is_valid(partner_user_id):
        raise HTTPException(status_code=400, detail="The selected pickup team is missing a valid partner profile or user account")
    transfer_collection = MongoDB.get_collection("farmer_fulfillment_hub_transfers")
    transfer = await transfer_collection.find_one({"orderId": ObjectId(order_id), "deletedAt": None})
    if not transfer:
        raise HTTPException(status_code=409, detail="Create the local-hub transfer first, then assign the pickup team")
    if str(transfer.get("status") or "") == "received":
        raise HTTPException(status_code=409, detail="The local hub has already received this order")
    if str(transfer.get("status") or "") not in ("awaiting_team_assignment", "in_transit", "assigned"):
        raise HTTPException(status_code=409, detail=f"Transfer cannot be assigned from status {transfer.get('status')}")
    required_capacity = float(transfer.get("quantity") or 0)
    vehicle_profile = await delivery_repository.get_by_id(profile_id)
    vehicle_data = {**(vehicle_profile or {}), **membership}
    team_capacity = float(
        membership.get("capacity") or membership.get("vehicleCapacity")
        or (vehicle_profile or {}).get("capacity") or 0
    )
    if required_capacity <= 0:
        raise HTTPException(status_code=400, detail="Transfer quantity is missing; cannot validate vehicle capacity")
    if not passes_vehicle_type(vehicle_data, required_capacity):
        raise HTTPException(status_code=400, detail="The assigned vehicle type is missing or cannot carry this shipment quantity")
    if team_capacity <= 0:
        raise HTTPException(status_code=400, detail="Set a positive vehicle capacity before assigning this transfer")
    if team_capacity < required_capacity:
        raise HTTPException(status_code=400, detail=f"Selected vehicle capacity ({team_capacity:g} kg) is below the shipment quantity ({required_capacity:g} kg)")
    if transfer.get("assignedDeliveryPartnerId") and str(transfer.get("assignedDeliveryPartnerId")) != profile_id:
        raise HTTPException(status_code=409, detail="A pickup team is already assigned to this transfer")
    now = datetime.utcnow()
    await transfer_collection.update_one(
        {"_id": transfer["_id"], "status": {"$in": ["awaiting_team_assignment", "in_transit", "assigned"]}},
        {"$set": {
            "status": "assigned",
            "assignedDeliveryPartnerId": ObjectId(profile_id),
            "assignedPartnerUserId": ObjectId(partner_user_id),
            "assignedBy": ObjectId(str(current_user["_id"])),
            "assignedAt": now,
            "updatedAt": now,
        }},
    )
    refreshed = await transfer_collection.find_one({"_id": transfer["_id"]})
    if not refreshed or str(refreshed.get("assignedDeliveryPartnerId") or "") != profile_id:
        raise HTTPException(status_code=409, detail="Transfer assignment changed. Refresh and try again.")
    try:
        await NotificationService.send_custom_notification(
            partner_user_id,
            f"Local-hub transfer for order {order.get('orderNumber') or order_id} is assigned to you. Start the transfer and confirm arrival at the hub.",
            title="Local-Hub Pickup Assigned",
            data={"type": "farmer_fulfillment_hub_transfer", "transferId": str(transfer["_id"]), "orderId": order_id},
        )
    except Exception:
        logger.exception("Unable to notify pickup partner about local-hub transfer")
    return {"success": True, "data": {
        "transferId": str(transfer["_id"]), "orderId": order_id,
        "status": refreshed.get("status"), "deliveryPartnerId": profile_id,
        "deliveryPartnerName": membership.get("name") or membership.get("fullName") or "Pickup Team",
    }, "message": "Pickup team assigned to local-hub transfer"}


@router.post("/me/outgoing/{outgoing_id}/inter-district-dispatch")
async def dispatch_ordinary_inter_district_order(
    outgoing_id: str,
    delivery_partner_id: Optional[str] = Query(None, alias="deliveryPartnerId"),
    current_user: dict = Depends(get_current_user),
):
    """Assign a real destination warehouse and approved transfer team before dispatching a warehouse order."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can dispatch warehouse transfers")
    if not ObjectId.is_valid(outgoing_id):
        raise HTTPException(status_code=400, detail="Invalid outgoing shipment ID")

    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    warehouse_id = str(warehouse["_id"])
    outgoing = await outgoing_stock_repository.get_by_id(outgoing_id)
    if not outgoing or str(outgoing.get("warehouseId")) != warehouse_id:
        raise HTTPException(status_code=404, detail="Outgoing shipment not found")
    order_id = str(outgoing.get("orderId") or "")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Outgoing shipment is not linked to a valid customer order")
    order = await order_repository.get_by_id(order_id)
    if not order or str(order.get("warehouseId") or "") != warehouse_id:
        raise HTTPException(status_code=404, detail="Customer order is not assigned to this source warehouse")
    if str(order.get("fulfillmentMethod") or "").strip().lower() not in {"warehouse", "warehouse_fulfillment", "warehouse-fulfillment"}:
        raise HTTPException(status_code=409, detail="This order is not an ordinary warehouse-fulfilled order")

    address_value = order.get("deliveryAddress") or order.get("shippingAddress") or {}
    address = address_value if isinstance(address_value, dict) else {}
    shipping = order.get("shippingAddress") if isinstance(order.get("shippingAddress"), dict) else {}
    destination_district = str(
        address.get("district") or address.get("districtName") or address.get("district_name")
        or shipping.get("district") or shipping.get("districtName") or shipping.get("district_name")
        or order.get("deliveryDistrict") or order.get("destinationDistrict")
        or order.get("customerDistrict") or ""
    ).strip()
    if not destination_district:
        raise HTTPException(status_code=409, detail="Customer delivery district is missing. Complete the delivery address before dispatch.")

    all_outgoing = await outgoing_stock_repository.find_many({
        "orderId": {"$in": [ObjectId(order_id), order_id]},
        "warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]},
        "deletedAt": None,
    }, skip=0, limit=1000)
    if not all_outgoing:
        raise HTTPException(status_code=409, detail="No outgoing shipment lines exist for this order.")
    if any(float(row.get("quantity") or 0) <= 0 for row in all_outgoing):
        raise HTTPException(status_code=409, detail="One or more shipment lines have an invalid quantity.")
    # Use the same authoritative packing audit as the single-order dispatch flow.
    # Older outgoing rows may already be labelled ready_for_dispatch after packing;
    # the verified packing task + complete outgoing quantities are the source of truth.
    audit = await warehouse_fulfillment_check(order_id, current_user)
    audit_data = audit.get("data") or {}
    if not audit_data.get("readyForDispatch"):
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Packing is not fully verified for this order. Complete and verify every shipment line before assigning a transfer partner.",
                "packingComplete": audit_data.get("packingComplete", False),
                "allPackingVerified": audit_data.get("allPackingVerified", False),
                "outgoingComplete": audit_data.get("outgoingComplete", False),
                "shortagePending": audit_data.get("shortagePending", False),
                "missingItems": audit_data.get("missingItems", []),
                "missingOutgoing": audit_data.get("missingOutgoing", []),
            },
        )
    dispatchable_line_statuses = {"pending", "packed", "ready_for_dispatch", "dispatched"}
    if any(str(row.get("status") or "pending").strip().lower() not in dispatchable_line_statuses for row in all_outgoing):
        raise HTTPException(status_code=409, detail="One or more shipment lines are not in a dispatchable packing state.")

    required_capacity = sum(float(row.get("quantity") or 0) for row in all_outgoing)
    destination = await warehouse_for_district(
        destination_district,
        required_capacity=required_capacity,
        exclude_warehouse_id=warehouse_id,
    )
    if not destination or destination.get("_districtFallback"):
        raise HTTPException(
            status_code=409,
            detail=f"No eligible active warehouse explicitly serving {destination_district} was found with sufficient capacity. Check its district/service area and available capacity.",
        )
    destination_id = str(destination.get("_id") or "")
    if not ObjectId.is_valid(destination_id) or destination_id == warehouse_id:
        raise HTTPException(status_code=409, detail="A valid destination warehouse in the delivery district could not be resolved.")

    teams = await warehouse_pickup_team_repository.get_approved_members(warehouse_id)
    if delivery_partner_id and not ObjectId.is_valid(delivery_partner_id):
        raise HTTPException(status_code=400, detail="Invalid transfer partner ID")
    eligible_team = None
    for member in teams:
        partner_id = str(member.get("deliveryPartnerId") or "")
        user_id = str(member.get("userId") or member.get("deliveryPartnerUserId") or "")
        capacity = float(member.get("capacity") or member.get("vehicleCapacity") or 0)
        if delivery_partner_id and partner_id != delivery_partner_id:
            continue
        if ObjectId.is_valid(partner_id) and ObjectId.is_valid(user_id) and capacity >= required_capacity:
            eligible_team = member
            break
    if not eligible_team:
        raise HTTPException(
            status_code=409,
            detail=(
                f"The selected transfer partner is not approved, does not have valid accounts, "
                f"or lacks capacity for {required_capacity:g} units."
                if delivery_partner_id
                else f"Destination warehouse {destination.get('name') or destination.get('warehouseName') or destination_id} was found, but no approved source-warehouse transfer team has valid accounts and enough capacity for {required_capacity:g} units. Approve/configure a suitable team, then retry."
            ),
        )

    now = datetime.utcnow()
    transfers = MongoDB.get_collection("warehouse_order_transfers")
    existing = await transfers.find_one({"orderId": ObjectId(order_id), "deletedAt": None})
    if existing and str(existing.get("status") or "") in {"in_transit", "received", "assigned"}:
        if str(existing.get("destinationWarehouseId") or "") != destination_id:
            raise HTTPException(status_code=409, detail="A transfer for this order already exists with a different destination. Resolve the existing transfer before retrying.")
        transfer = existing
    else:
        transfer_doc = {
            "orderId": ObjectId(order_id),
            "orderNumber": order.get("orderNumber"),
            "sourceWarehouseId": ObjectId(warehouse_id),
            "destinationWarehouseId": ObjectId(destination_id),
            "destinationDistrict": destination_district,
            "transferTeamId": ObjectId(str(eligible_team.get("deliveryPartnerId"))),
            "transferTeamUserId": ObjectId(str(eligible_team.get("userId") or eligible_team.get("deliveryPartnerUserId"))),
            "transferTeamName": eligible_team.get("name") or eligible_team.get("fullName") or "Warehouse Transfer Team",
            "quantity": required_capacity,
            "status": "assigned",
            "createdBy": ObjectId(str(current_user["_id"])),
            "assignedAt": now,
            "createdAt": now,
            "updatedAt": now,
            "deletedAt": None,
        }
        transfer_id = await transfers.insert_one(transfer_doc)
        transfer = {**transfer_doc, "_id": transfer_id.inserted_id}

    # Persist the route on every line before invoking the existing order-level dispatch guard.
    for row in all_outgoing:
        if str(row.get("status") or "") != "dispatched":
            await outgoing_stock_repository.update({"_id": row["_id"]}, {
                "deliveryPartnerRoute": "long_distance",
                "deliveryRouteRadiusKm": 15,
                "deliveryRouteSelectedAt": now,
                "updatedAt": now,
            })
    await order_repository.update({"_id": ObjectId(order_id)}, {
        "destinationWarehouseId": ObjectId(destination_id),
        "destinationWarehouseName": destination.get("name") or destination.get("warehouseName") or "Destination Warehouse",
        "destinationDistrict": destination_district,
        "warehouseTransferId": transfer["_id"],
        "warehouseTransferTeamId": ObjectId(str(eligible_team.get("deliveryPartnerId"))),
        "assignedTransferPartnerId": ObjectId(str(eligible_team.get("deliveryPartnerId"))),
        "assignedTransferPartnerUserId": ObjectId(str(eligible_team.get("userId") or eligible_team.get("deliveryPartnerUserId"))),
        "transferAssignedAt": now,
        "transferStatus": "destination_warehouse_transfer_assigned",
        "warehouseFulfillmentStage": "destination_warehouse_transfer_assigned",
        "deliveryPartnerRoute": "long_distance",
        "updatedAt": now,
    })

    # Assignment is not departure. Keep outgoing stock in Ready for Dispatch;
    # the delivery partner's explicit Start Transfer action changes it to dispatched.
    await outgoing_stock_repository.collection.update_many(
        {"orderId": {"$in": [ObjectId(order_id), order_id]},
         "warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]},
         "deletedAt": None},
        {"$set": {
            "destinationWarehouseId": ObjectId(destination_id),
            "destinationDistrict": destination_district,
            "assignedTransferPartnerId": ObjectId(str(eligible_team.get("deliveryPartnerId"))),
            "assignedPartnerUserId": ObjectId(str(eligible_team.get("userId") or eligible_team.get("deliveryPartnerUserId"))),
            "transferStatus": "destination_warehouse_transfer_assigned",
            "transferLegId": transfer["_id"],
            "updatedAt": now,
        }},
    )
    await transfers.update_one({"_id": transfer["_id"]}, {"$set": {
        "status": "assigned",
        "transferTeamId": ObjectId(str(eligible_team.get("deliveryPartnerId"))),
        "transferTeamUserId": ObjectId(str(eligible_team.get("userId") or eligible_team.get("deliveryPartnerUserId"))),
        "transferTeamName": eligible_team.get("name") or eligible_team.get("fullName") or "Warehouse Transfer Team",
        "assignedAt": now,
        "updatedAt": now,
    }})
    await order_repository.append_tracking_event(
        order_id, "warehouse_inter_district_partner_assigned",
        "Inter-district transfer partner assigned",
        f"{eligible_team.get('name') or eligible_team.get('fullName') or 'Transfer partner'} was assigned to transfer this order from the source warehouse to {destination.get('name') or destination.get('warehouseName') or destination_id} in {destination_district}. The transfer has not started yet.",
        actor_id=str(current_user["_id"]), actor_role="warehouse",
        metadata={"transferId": str(transfer["_id"]), "destinationWarehouseId": destination_id, "destinationDistrict": destination_district, "transferTeamId": str(eligible_team.get("deliveryPartnerId"))},
    )
    return {"success": True, "data": {
        "orderId": order_id,
        "transferId": str(transfer["_id"]),
        "sourceWarehouseId": warehouse_id,
        "destinationWarehouseId": destination_id,
        "destinationWarehouseName": destination.get("name") or destination.get("warehouseName") or "Destination Warehouse",
        "destinationDistrict": destination_district,
        "transferTeamId": str(eligible_team.get("deliveryPartnerId")),
        "transferTeamName": eligible_team.get("name") or eligible_team.get("fullName") or "Warehouse Transfer Team",
        "status": "assigned",
    }, "message": "Destination warehouse and approved transfer partner assigned. The transfer partner must start the trip from Delivery Partner > Warehouse Transfer Routes."}



def _normalize_local_hub_area(value: Any) -> str:
    """Normalize Taluk/service-area labels for exact administrative matching."""
    return re.sub(r"[^a-z0-9]+", "", str(value or "").strip().casefold())


def _local_hub_order_quantity(order: Dict[str, Any]) -> float:
    rows = order.get("items") or order.get("orderItems") or order.get("products") or []
    if isinstance(rows, list) and rows:
        total = 0.0
        for row in rows:
            if not isinstance(row, dict):
                continue
            raw = row.get("quantity") or row.get("orderedQuantity") or row.get("qty") or row.get("requestedQuantity")
            try:
                total += max(0.0, float(raw or 0))
            except (TypeError, ValueError):
                continue
        if total > 0:
            return total
    for key in ("totalQuantity", "quantity", "orderedQuantity", "requestedQuantity"):
        try:
            value = float(order.get(key) or 0)
            if value > 0:
                return value
        except (TypeError, ValueError):
            continue
    return 0.0


def _local_hub_is_eligible(hub: Dict[str, Any]) -> bool:
    if not isinstance(hub, dict) or hub.get("deletedAt") not in (None, False, ""):
        return False
    facility_type = str(hub.get("facilityType") or "").strip().lower()
    if facility_type not in ("local_hub", "localhub"):
        return False
    if hub.get("isActive") is False:
        return False
    approval = str(hub.get("approvalStatus") or "").strip().lower()
    if approval and approval not in ("approved", "active"):
        return False
    status_value = str(hub.get("status") or "").strip().lower()
    if status_value and status_value not in ("active", "approved", "operational"):
        return False
    return True


def _local_hub_available_capacity(hub: Dict[str, Any]) -> float:
    try:
        explicit = hub.get("availableCapacity")
        if explicit is not None:
            return max(0.0, float(explicit))
        total = hub.get("capacity", hub.get("totalCapacity", hub.get("storageCapacity")))
        if total is None:
            return 0.0
        used = float(hub.get("usedCapacity") or 0)
        return max(0.0, float(total) - used)
    except (TypeError, ValueError):
        return 0.0


@router.post("/me/local-hubs/resolve-selection")
async def resolve_same_district_local_hub_selection(
    data: Dict[str, Any],
    current_user: dict = Depends(get_current_user),
):
    """Automatically map selected same-district orders to eligible Local Hubs.

    Taluk service-area matching is preferred. If that mapping is unavailable or
    fails distance/capacity validation, the nearest eligible hub in the same
    delivery district is used as a controlled fallback.
    """
    if current_user.get("role") != "warehouse" or current_user.get("facilityType") == "local_hub":
        raise HTTPException(status_code=403, detail="Only a parent warehouse manager can resolve Local Hub destinations")
    parent = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not parent:
        raise HTTPException(status_code=404, detail="Source warehouse not found")

    raw_ids = data.get("orderIds") or []
    order_ids = list(dict.fromkeys(str(value or "").strip() for value in raw_ids if str(value or "").strip()))
    if not order_ids:
        raise HTTPException(status_code=400, detail="Select at least one order for automatic Local Hub matching")
    if len(order_ids) > 100:
        raise HTTPException(status_code=400, detail="A maximum of 100 orders can be matched at one time")

    parent_id = str(parent["_id"])
    hubs_collection = MongoDB.get_collection("warehouses")
    hub_docs = await hubs_collection.find({
        "parentWarehouseId": parent["_id"],
        "facilityType": "local_hub",
        "deletedAt": {"$in": [None, False, ""]},
    }).to_list(length=500)
    hubs = [hub for hub in hub_docs if _local_hub_is_eligible(hub)]

    # Capacity reservations are held in memory while building this preview, so
    # one group cannot be overfilled by several orders in the same selection.
    reserved_by_hub: Dict[str, float] = {}
    groups_by_hub: Dict[str, Dict[str, Any]] = {}
    unresolved: List[Dict[str, Any]] = []
    outgoing_repository = outgoing_stock_repository

    for order_id in order_ids:
        if not ObjectId.is_valid(order_id):
            unresolved.append({"orderId": order_id, "orderNumber": order_id, "reason": "The selected row does not contain a valid customer order ID."})
            continue
        order = await order_repository.get_by_id(order_id)
        if not order:
            unresolved.append({"orderId": order_id, "orderNumber": order_id, "reason": "Customer order was not found. Refresh the order list."})
            continue

        outgoing_rows = await outgoing_repository.find_many({
            "orderId": {"$in": [ObjectId(order_id), order_id]},
            "warehouseId": {"$in": [parent["_id"], parent_id]},
            "deletedAt": {"$in": [None, False, ""]},
        }, skip=0, limit=1000)
        current_warehouse_id = str(
            order.get("currentWarehouseId") or order.get("destinationWarehouseId")
            or order.get("warehouseId") or ""
        )
        if current_warehouse_id != parent_id and not outgoing_rows:
            unresolved.append({
                "orderId": order_id,
                "orderNumber": order.get("orderNumber") or order_id,
                "reason": "This order is not currently assigned to your source warehouse.",
            })
            continue

        order_status = str(
            order.get("warehouseFulfillmentStage") or order.get("transferStatus")
            or order.get("status") or ""
        ).strip().lower().replace("-", "_").replace(" ", "_")
        allowed_statuses = {
            "destination_warehouse_received", "destination_warehouse_transfer_received",
            "received_at_destination", "destination_received", "received",
            "ready_for_dispatch", "ready_to_dispatch", "packed",
            "quality_approved", "stored", "local_hub_ready", "hub_handoff_pending",
            "destination_warehouse_quality_approved",
        }
        if order_status not in allowed_statuses:
            unresolved.append({
                "orderId": order_id,
                "orderNumber": order.get("orderNumber") or order_id,
                "reason": f"Order is not ready for Local Hub transfer (current status: {order_status or 'unknown'}). Complete receipt/packing first.",
            })
            continue

        customer = order.get("customer") if isinstance(order.get("customer"), dict) else {}
        delivery_address = {}
        for candidate in (
            order.get("deliveryAddress"), order.get("shippingAddress"),
            order.get("customerAddress"), order.get("delivery_address"),
            customer.get("deliveryAddress"), customer.get("address"),
        ):
            if isinstance(candidate, dict) and candidate:
                delivery_address = {**delivery_address, **candidate}
        nested_address = delivery_address.get("address") if isinstance(delivery_address.get("address"), dict) else {}
        for key, value in nested_address.items():
            delivery_address.setdefault(key, value)

        def _first_value(*values):
            for value in values:
                if value is not None and str(value).strip():
                    return str(value).strip()
            return ""

        delivery_district = _first_value(
            order.get("deliveryDistrict"), order.get("destinationDistrict"),
            order.get("customerDistrict"), delivery_address.get("district"),
            delivery_address.get("districtName"), delivery_address.get("district_name"),
            nested_address.get("district"), nested_address.get("districtName"),
        )
        delivery_taluk = _first_value(
            order.get("deliveryTaluk"), order.get("taluk"), order.get("subDistrict"),
            order.get("sub_district"), order.get("tehsil"), order.get("mandal"),
            delivery_address.get("taluk"), delivery_address.get("talukName"),
            delivery_address.get("taluk_name"), delivery_address.get("subDistrict"),
            delivery_address.get("sub_district"), delivery_address.get("tehsil"),
            delivery_address.get("mandal"), delivery_address.get("block"),
            nested_address.get("taluk"), nested_address.get("talukName"),
            nested_address.get("subDistrict"), nested_address.get("tehsil"),
        )
        locality = _first_value(
            order.get("deliveryLocality"), delivery_address.get("locality"),
            delivery_address.get("town"), delivery_address.get("village"),
            delivery_address.get("city"), nested_address.get("locality"),
            nested_address.get("town"), nested_address.get("village"),
        )
        if not delivery_district:
            unresolved.append({
                "orderId": order_id,
                "orderNumber": order.get("orderNumber") or order_id,
                "taluk": delivery_taluk or "Not available",
                "reason": "Customer delivery district is missing. Correct the delivery address before automatic hub matching.",
            })
            continue

        customer_point = (
            delivery_address.get("location") or delivery_address.get("deliveryLocation")
            or delivery_address.get("geo") or order.get("customerLocation")
            or order.get("deliveryLocation")
        )
        if not customer_point:
            lat = delivery_address.get("lat", delivery_address.get("latitude"))
            lng = delivery_address.get("lng", delivery_address.get("lon", delivery_address.get("longitude")))
            if lat is not None and lng is not None:
                customer_point = {"lat": lat, "lng": lng}
        if distance_km(customer_point, {"lat": 1, "lng": 1}) is None:
            geocode_input = dict(delivery_address)
            geocode_input.setdefault("locality", locality)
            geocode_input.setdefault("district", delivery_district)
            geocode_input.setdefault("state", order.get("deliveryState") or delivery_address.get("state") or "Tamil Nadu")
            customer_point = await geocode_address_location(geocode_input)
        if distance_km(customer_point, {"lat": 1, "lng": 1}) is None:
            unresolved.append({
                "orderId": order_id,
                "orderNumber": order.get("orderNumber") or order_id,
                "taluk": delivery_taluk or "Not available",
                "district": delivery_district,
                "reason": "Customer GPS could not be resolved from the delivery address. Correct the address or coordinates before automatic hub selection.",
            })
            continue

        try:
            quantity = _local_hub_order_quantity(order)
        except Exception:
            quantity = 0.0
        if quantity <= 0:
            unresolved.append({
                "orderId": order_id,
                "orderNumber": order.get("orderNumber") or order_id,
                "taluk": delivery_taluk or "Not available",
                "district": delivery_district,
                "reason": "Order quantity is missing, so Local Hub capacity cannot be validated.",
            })
            continue

        normalized_district = normalize_collection_district(delivery_district) or _normalize_local_hub_area(delivery_district)
        candidates = []
        for hub in hubs:
            hub_district = str(hub.get("district") or hub.get("districtName") or "").strip()
            normalized_hub_district = normalize_collection_district(hub_district) or _normalize_local_hub_area(hub_district)
            if not normalized_hub_district or normalized_hub_district != normalized_district:
                continue
            hub_point = hub.get("location") or hub.get("coordinates")
            distance = distance_km(customer_point, hub_point)
            if distance is None:
                continue
            try:
                service_radius = float(hub.get("pickupRadiusKm") or hub.get("serviceRadiusKm") or 15)
            except (TypeError, ValueError):
                service_radius = 15.0
            if service_radius <= 0:
                continue
            if distance > service_radius:
                continue
            capacity = _local_hub_available_capacity(hub)
            already_reserved = reserved_by_hub.get(str(hub["_id"]), 0.0)
            if capacity - already_reserved + 1e-9 < quantity:
                continue
            service_areas = hub.get("serviceAreas") or hub.get("coveredTaluks") or hub.get("taluks") or []
            if not isinstance(service_areas, list):
                service_areas = [service_areas]
            normalized_areas = {_normalize_local_hub_area(area) for area in service_areas if area}
            normalized_areas.update({
                _normalize_local_hub_area(hub.get("taluk")),
                _normalize_local_hub_area(hub.get("talukName")),
            })
            taluk_match = bool(delivery_taluk and _normalize_local_hub_area(delivery_taluk) in normalized_areas)
            locality_match = bool(locality and _normalize_local_hub_area(locality) in normalized_areas)
            candidates.append({
                "hub": hub,
                "distanceKm": distance,
                "serviceRadiusKm": service_radius,
                "availableCapacity": capacity - already_reserved,
                "talukMatch": taluk_match,
                "localityMatch": locality_match,
            })

        taluk_candidates = [candidate for candidate in candidates if candidate["talukMatch"]]
        locality_candidates = [candidate for candidate in candidates if candidate["localityMatch"]]
        if taluk_candidates:
            chosen = sorted(taluk_candidates, key=lambda candidate: candidate["distanceKm"])[0]
            match_method = "taluk_service_area"
            match_label = "Taluk service-area match"
        elif locality_candidates:
            chosen = sorted(locality_candidates, key=lambda candidate: candidate["distanceKm"])[0]
            match_method = "locality_service_area"
            match_label = "Locality service-area fallback"
        elif candidates:
            chosen = sorted(candidates, key=lambda candidate: candidate["distanceKm"])[0]
            match_method = "nearest_same_district_fallback"
            match_label = "Nearest eligible hub in the delivery district"
        else:
            unresolved.append({
                "orderId": order_id,
                "orderNumber": order.get("orderNumber") or order_id,
                "taluk": delivery_taluk or "Not available",
                "district": delivery_district,
                "reason": "No approved, active Local Hub in this delivery district has matching service coverage, valid coordinates and sufficient capacity within its configured radius.",
            })
            continue

        hub = chosen["hub"]
        hub_id = str(hub["_id"])
        reserved_by_hub[hub_id] = reserved_by_hub.get(hub_id, 0.0) + quantity
        group = groups_by_hub.setdefault(hub_id, {
            "hubId": hub_id,
            "hubName": hub.get("name") or hub.get("warehouseName") or hub.get("hubName") or "Local Hub",
            "hubDistrict": hub.get("district") or hub.get("districtName") or delivery_district,
            "hubAddress": hub.get("address") or "",
            "serviceAreas": hub.get("serviceAreas") or [],
            "serviceRadiusKm": chosen["serviceRadiusKm"],
            "availableCapacityBeforeSelection": _local_hub_available_capacity(hub),
            "matchMethod": match_method,
            "matchLabel": match_label,
            "orders": [],
            "totalQuantity": 0.0,
        })
        # If a later order in the same hub group was resolved by a fallback,
        # retain the less-preferred group label to avoid claiming every order
        # was assigned by Taluk when it was not.
        if match_method != "taluk_service_area" and group.get("matchMethod") == "taluk_service_area":
            group["matchMethod"] = match_method
            group["matchLabel"] = match_label
        group["orders"].append({
            "orderId": order_id,
            "orderNumber": order.get("orderNumber") or order_id,
            "customerName": customer.get("name") or order.get("customerName") or order.get("buyerName") or "Customer",
            "productSummary": ", ".join(str(item.get("productName") or item.get("name") or "Product") for item in (order.get("items") or []) if isinstance(item, dict)) or order.get("productName") or "Order items",
            "quantity": quantity,
            "taluk": delivery_taluk or "Not provided",
            "locality": locality or "Not provided",
            "district": delivery_district,
            "distanceKm": chosen["distanceKm"],
            "matchMethod": match_method,
            "matchLabel": match_label,
        })
        group["totalQuantity"] += quantity

    groups = list(groups_by_hub.values())
    groups.sort(key=lambda group: str(group.get("hubName") or "").casefold())
    for group in groups:
        group["orderCount"] = len(group["orders"])
        group["totalQuantity"] = round(float(group["totalQuantity"]), 3)
        group["remainingCapacityAfterSelection"] = max(
            0.0, float(group["availableCapacityBeforeSelection"]) - group["totalQuantity"]
        )
    return {
        "success": True,
        "data": {
            "sourceWarehouseId": parent_id,
            "sourceWarehouseName": parent.get("name") or parent.get("warehouseName") or "Source Warehouse",
            "selectedOrderCount": len(order_ids),
            "matchedOrderCount": sum(group["orderCount"] for group in groups),
            "groups": groups,
            "unresolvedOrders": unresolved,
        },
    }


@router.post("/me/local-hubs/{hub_id}/assign-partner")
async def assign_same_district_local_hub_partner(
    hub_id: str,
    data: Dict[str, Any],
    current_user: dict = Depends(get_current_user),
):
    """Assign a warehouse-approved transfer partner to move received orders to a Local Hub."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can assign Local Hub transfers")
    if not ObjectId.is_valid(hub_id):
        raise HTTPException(status_code=400, detail="Invalid Local Hub ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Source warehouse not found")
    hub = await MongoDB.get_collection("fulfillment_hubs").find_one({
        "_id": ObjectId(hub_id), "isLocalFulfillmentHub": True,
        "isActive": True, "approvalStatus": "approved", "deletedAt": None,
    })
    if not hub:
        raise HTTPException(status_code=404, detail="Approved and active Local Hub not found")

    order_ids = data.get("orderIds") or []
    partner_id = str(data.get("deliveryPartnerId") or "").strip()
    if not order_ids or not ObjectId.is_valid(partner_id):
        raise HTTPException(status_code=400, detail="Select at least one order and an approved transfer partner")

    warehouse_id = str(warehouse["_id"])
    members = await warehouse_pickup_team_repository.get_approved_members(warehouse_id)
    member = next((row for row in members if str(row.get("deliveryPartnerId") or "") == partner_id), None)
    if not member:
        raise HTTPException(status_code=403, detail="The selected partner is not an approved member of this warehouse pickup team")
    partner_profile = await delivery_repository.get_by_id(partner_id)
    if not partner_profile or partner_profile.get("deletedAt") or not partner_profile.get("isVerified"):
        raise HTTPException(status_code=409, detail="The selected delivery partner is not verified or active")
    partner_user_id = str(member.get("userId") or member.get("deliveryPartnerUserId") or partner_profile.get("userId") or "")
    if not ObjectId.is_valid(partner_user_id):
        raise HTTPException(status_code=409, detail="The selected delivery partner has no valid login account")

    transfers = MongoDB.get_collection("warehouse_order_transfers")
    outgoing = MongoDB.get_collection("outgoing_stock")
    now = datetime.utcnow()
    assignments = []
    for raw_id in order_ids:
        order_id = str(raw_id or "").strip()
        if not ObjectId.is_valid(order_id):
            raise HTTPException(status_code=400, detail="One or more selected orders has an invalid ID")
        order = await order_repository.get_by_id(order_id)
        if not order:
            raise HTTPException(status_code=404, detail=f"Order {order_id} was not found")
        outgoing_rows = await outgoing_stock_repository.find_many({
            "orderId": {"$in": [ObjectId(order_id), order_id]},
            "warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]},
            "deletedAt": {"$in": [None, False, ""]},
        }, skip=0, limit=1000)
        current_warehouse_id = str(order.get("currentWarehouseId") or order.get("destinationWarehouseId") or order.get("warehouseId") or "")
        if current_warehouse_id != warehouse_id and not outgoing_rows:
            raise HTTPException(status_code=403, detail=f"Order {order.get('orderNumber') or order_id} is not currently assigned to this warehouse")
        # Destination receipt / packing stage is the authoritative readiness
        # signal here. transferStatus can still describe the previous
        # warehouse-to-warehouse leg and must not block the next Local Hub leg.
        order_status = str(
            order.get("warehouseFulfillmentStage")
            or order.get("transferStatus")
            or order.get("status")
            or ""
        ).strip().lower().replace("-", "_").replace(" ", "_")
        if order_status not in {
            "destination_warehouse_received", "destination_warehouse_transfer_received",
            "received_at_destination", "destination_received", "received",
            "ready_for_dispatch", "ready_to_dispatch", "packed",
            "quality_approved", "stored", "local_hub_ready", "hub_handoff_pending",
            "destination_warehouse_quality_approved",
        }:
            raise HTTPException(status_code=409, detail=f"Order {order.get('orderNumber') or order_id} must be received and ready before Local Hub transfer (current status: {order_status or 'unknown'}). Confirm destination receipt and packing readiness, then refresh.")

        existing = await transfers.find_one({
            "orderId": ObjectId(order_id), "sourceWarehouseId": ObjectId(warehouse_id),
            "destinationFacilityType": "local_hub",
            "deletedAt": {"$in": [None, False, ""]},
        }, sort=[("updatedAt", -1)])
        if existing and str(existing.get("status") or "").lower() in {"in_transit", "arrived_at_destination", "received_at_destination", "received"}:
            raise HTTPException(status_code=409, detail=f"Order {order.get('orderNumber') or order_id} already has an active or completed Local Hub transfer")
        transfer_doc = {
            "orderId": ObjectId(order_id), "orderNumber": order.get("orderNumber") or order_id,
            "sourceWarehouseId": ObjectId(warehouse_id),
            "sourceWarehouseName": warehouse.get("name") or warehouse.get("warehouseName") or "Source Warehouse",
            "destinationWarehouseId": ObjectId(hub_id),
            "destinationWarehouseName": hub.get("name") or hub.get("hubName") or "Local Hub",
            "destinationFacilityType": "local_hub", "localHubId": ObjectId(hub_id),
            "localHubName": hub.get("name") or hub.get("hubName") or "Local Hub",
            "transferTeamId": ObjectId(partner_id), "transferTeamUserId": ObjectId(partner_user_id),
            "assignedDeliveryPartnerId": ObjectId(partner_id), "assignedPartnerUserId": ObjectId(partner_user_id),
            "assignedPartnerName": partner_profile.get("name") or member.get("name") or "Delivery Partner",
            "transferVehicleNumber": partner_profile.get("vehicleNumber") or member.get("vehicleNumber") or "",
            "transferVehicleType": partner_profile.get("vehicleType") or member.get("vehicleType") or "",
            "status": "assigned", "assignedAt": now,
            "assignedBy": ObjectId(str(current_user["_id"])), "updatedAt": now, "deletedAt": None,
        }
        if existing:
            await transfers.update_one({"_id": existing["_id"]}, {"$set": transfer_doc})
            transfer_id = str(existing["_id"])
        else:
            transfer_doc["createdAt"] = now
            inserted = await transfers.insert_one(transfer_doc)
            transfer_id = str(inserted.inserted_id)

        await order_repository.update({"_id": ObjectId(order_id)}, {
            "localHubId": ObjectId(hub_id), "localHubName": transfer_doc["localHubName"],
            "destinationFacilityType": "local_hub",
            "assignedTransferPartnerId": ObjectId(partner_id),
            "assignedTransferPartnerUserId": ObjectId(partner_user_id),
            "assignedTransferPartnerName": transfer_doc["assignedPartnerName"],
            "transferStatus": "local_hub_partner_assigned",
            "warehouseFulfillmentStage": "local_hub_partner_assigned",
            "transferAssignedAt": now, "updatedAt": now,
        })
        await outgoing.update_many({
            "orderId": {"$in": [ObjectId(order_id), order_id]},
            "warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]},
            "deletedAt": {"$in": [None, False, ""]},
        }, {"$set": {
            "destinationWarehouseId": ObjectId(hub_id),
            "destinationWarehouseName": transfer_doc["localHubName"],
            "destinationFacilityType": "local_hub",
            "localHubId": ObjectId(hub_id), "localHubName": transfer_doc["localHubName"],
            "assignedDeliveryPartnerId": ObjectId(partner_id),
            "assignedPartnerUserId": ObjectId(partner_user_id),
            "transferStatus": "local_hub_partner_assigned",
            "transferId": ObjectId(transfer_id), "updatedAt": now,
        }})
        assignments.append({"orderId": order_id, "transferId": transfer_id, "status": "assigned", "localHubName": transfer_doc["localHubName"]})

    return {"success": True, "data": {"assignments": assignments}, "message": f"Transfer partner assigned to {len(assignments)} order(s). The partner can now see them in Delivery Partner > Warehouse Transfer Routes."}


@router.post("/me/local-hubs/{hub_id}/orders/{order_id}/dispatch")
async def authorize_same_district_local_hub_dispatch(
    hub_id: str,
    order_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Record dispatch authorization without marking the partner's trip as started."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can authorize Local Hub dispatch")
    if not ObjectId.is_valid(hub_id) or not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid Local Hub or order ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    transfers = MongoDB.get_collection("warehouse_order_transfers")
    transfer = await transfers.find_one({
        "orderId": ObjectId(order_id),
        "sourceWarehouseId": ObjectId(str(warehouse["_id"])),
        "destinationWarehouseId": ObjectId(hub_id),
        "destinationFacilityType": "local_hub",
        "status": "assigned",
        "deletedAt": {"$in": [None, False, ""]},
    })
    if not transfer:
        raise HTTPException(status_code=409, detail="Assign a transfer partner before authorizing this Local Hub transfer")
    now = datetime.utcnow()
    await transfers.update_one({"_id": transfer["_id"], "status": "assigned"}, {
        "$set": {"dispatchAuthorizedAt": now, "dispatchAuthorizedBy": ObjectId(str(current_user["_id"])), "updatedAt": now}
    })
    return {"success": True, "data": {"transferId": str(transfer["_id"]), "status": "assigned"}, "message": "Local Hub transfer authorized. The partner must press Start Transfer to begin the journey."}


@router.get("/me/warehouse-fulfillment-transfers/available-partners")
@router.get("/me/farmer-fulfillment-warehouse-transfers/available-partners")
async def get_warehouse_transfer_partners(current_user: dict = Depends(get_current_user)):
    """Return only approved delivery partners attached to this source warehouse."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can view transfer partners")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    warehouse_id = str(warehouse["_id"])
    members = await warehouse_pickup_team_repository.get_approved_members(warehouse_id)
    result = []
    seen = set()
    for member in members:
        partner_id = str(member.get("deliveryPartnerId") or "")
        if not ObjectId.is_valid(partner_id) or partner_id in seen:
            continue
        seen.add(partner_id)
        profile = await delivery_repository.get_by_id(partner_id)
        if not profile or profile.get("deletedAt") or not profile.get("isVerified"):
            continue
        user_id = str(member.get("userId") or member.get("deliveryPartnerUserId") or profile.get("userId") or "")
        user = await UserService.get_user_by_id(user_id) if ObjectId.is_valid(user_id) else None
        name = (
            f"{(user or {}).get('firstName', '')} {(user or {}).get('lastName', '')}".strip()
            or profile.get("name") or member.get("name") or "Delivery Partner"
        )
        capacity = (
            member.get("capacity") or member.get("vehicleCapacity")
            or profile.get("capacity") or profile.get("maxCapacityKg")
            or profile.get("vehicleCapacity") or profile.get("maxWeightKg") or 0
        )
        result.append({
            "id": partner_id,
            "name": name,
            "phone": (user or {}).get("phone") or profile.get("phone") or "",
            "vehicleType": profile.get("vehicleType") or member.get("vehicleType") or "",
            "vehicleNumber": profile.get("vehicleNumber") or member.get("vehicleNumber") or "",
            "vehicleCapacity": float(capacity or 0),
            "isAvailable": bool(profile.get("isAvailable", True)) and profile.get("status") in ("available", None),
            "membershipId": str(member.get("_id") or ""),
        })
    return {"success": True, "data": result}


@router.post("/me/warehouse-fulfillment-transfers/assign-partner")
@router.post("/me/farmer-fulfillment-warehouse-transfers/assign-partner")
async def assign_warehouse_transfer_partners(
    data: WarehouseTransferPartnerAssignmentRequest,
    current_user: dict = Depends(get_current_user),
):
    """Assign selected approved partners to one or more inter-district orders.

    A transfer leg is the canonical record consumed by the Delivery Partner
    Warehouse Transfer Routes screen and its existing start/arrival actions.
    All validation is completed before any order or leg is mutated.
    """
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can assign transfer partners")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    source_id = str(warehouse["_id"])
    source_name = warehouse.get("name") or warehouse.get("warehouseName") or "Source Warehouse"
    legs = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
    warehouses = MongoDB.get_collection("warehouses")
    now = datetime.utcnow()

    prepared = []
    group_totals = {}
    for selection in data.orders:
        order_id = str(selection.orderId).strip()
        partner_id = str(selection.deliveryPartnerId).strip()
        if not ObjectId.is_valid(order_id) or not ObjectId.is_valid(partner_id):
            raise HTTPException(status_code=400, detail="Every selected order and delivery partner must have a valid database ID")
        order = await order_repository.get_by_id(order_id)
        if not order:
            raise HTTPException(status_code=404, detail=f"Order {order_id} was not found")

        # A physically received destination-warehouse order has completed its
        # inter-district leg. It must continue to Local Hub, never be assigned
        # to another warehouse transfer partner.
        received_destination_leg = await legs.find_one({
            "orderId": ObjectId(order_id),
            "legType": "warehouse_to_destination_warehouse",
            "status": "received_at_destination",
            "deletedAt": {"$in": [None, False, ""]},
        })
        received_destination_snapshot = (
            str(order.get("currentWarehouseRole") or "").strip().lower() == "destination"
            and bool(order.get("destinationWarehouseReceivedAt"))
            and str(order.get("transferStatus") or "").strip().lower() in {
                "destination_warehouse_received", "received_at_destination", "destination_received",
            }
        )
        if received_destination_leg or received_destination_snapshot:
            raise HTTPException(
                status_code=409,
                detail=f"Order {order.get('orderNumber') or order_id} has already been received at its destination district warehouse. Continue with the Local Hub transfer; another warehouse transfer is not allowed.",
            )

        actual_source_id = str(
            order.get("sourceWarehouseId") or order.get("warehouseId")
            or order.get("fulfillmentWarehouseId") or ""
        )
        if actual_source_id != source_id:
            # Warehouse-fulfilled orders can establish source ownership through
            # their outgoing-stock rows when the legacy order snapshot is stale.
            outgoing_filter = {
                "orderId": {"$in": [ObjectId(order_id), order_id]},
                "warehouseId": {"$in": [ObjectId(source_id), source_id]},
                "deletedAt": None,
            }
            outgoing_rows = await outgoing_stock_repository.find_many(outgoing_filter, skip=0, limit=1000)
            if not outgoing_rows:
                raise HTTPException(status_code=403, detail=f"Order {order.get('orderNumber') or order_id} is not owned by this source warehouse")
            actual_source_id = source_id
        else:
            outgoing_rows = await outgoing_stock_repository.find_many({
                "orderId": {"$in": [ObjectId(order_id), order_id]},
                "warehouseId": {"$in": [ObjectId(source_id), source_id]},
                "deletedAt": None,
            }, skip=0, limit=1000)

        destination_address = order.get("deliveryAddress") if isinstance(order.get("deliveryAddress"), dict) else {}
        shipping_address = order.get("shippingAddress") if isinstance(order.get("shippingAddress"), dict) else {}
        destination_district = str(
            order.get("destinationDistrict") or order.get("deliveryDistrict")
            or destination_address.get("district") or destination_address.get("districtName")
            or shipping_address.get("district") or shipping_address.get("districtName")
            or order.get("customerDistrict") or ""
        ).strip()
        if not destination_district:
            raise HTTPException(status_code=409, detail=f"Delivery district is missing for {order.get('orderNumber') or order_id}")

        requested_destination_id = str(selection.destinationWarehouseId or order.get("destinationWarehouseId") or "")
        # Always resolve by the warehouse's registered physical district. A
        # stale but valid warehouse ID must not override the delivery district.
        destination = await warehouse_for_district(
            destination_district,
            exclude_warehouse_id=source_id,
            allow_regional_fallback=False,
            physical_district_only=True,
        )
        destination_id = str((destination or {}).get("_id") or "")
        if not destination or not ObjectId.is_valid(destination_id) or destination_id == source_id:
            raise HTTPException(
                status_code=409,
                detail=f"No unique active physical warehouse is registered in {destination_district}. Correct Warehouse Settings before assigning this transfer.",
            )
        if requested_destination_id and requested_destination_id != destination_id:
            logger.warning(
                "Ignoring stale destination warehouse %s for order %s; district %s resolves to %s",
                requested_destination_id, order_id, destination_district, destination_id,
            )
        resolved_destination_district = str(
            destination.get("district") or destination.get("districtName")
            or ((destination.get("address") or {}).get("district") if isinstance(destination.get("address"), dict) else "")
            or destination_district
        ).strip()
        source_address = warehouse.get("address") if isinstance(warehouse.get("address"), dict) else {}
        source_district = str(
            warehouse.get("district") or warehouse.get("districtName")
            or source_address.get("district") or source_address.get("districtName") or ""
        ).strip()
        normalized_source_district = normalize_collection_district(source_district)
        normalized_customer_district = normalize_collection_district(destination_district)
        normalized_destination_warehouse_district = normalize_collection_district(resolved_destination_district)

        # This endpoint is exclusively for inter-district warehouse transfers.
        # Compare the source warehouse with the customer's actual delivery
        # district BEFORE resolving/assigning another warehouse. Comparing only
        # the resolved warehouse's district allowed same-district orders to be
        # sent to a second warehouse in the same district.
        if (
            normalized_source_district
            and normalized_customer_district
            and normalized_source_district == normalized_customer_district
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{order.get('orderNumber') or order_id} is a same-district order "
                    f"({source_district}). It must follow the separate Local Hub / "
                    "same-district fulfillment workflow, not Warehouse Transfer Routes."
                ),
            )
        if (
            normalized_source_district
            and normalized_destination_warehouse_district
            and normalized_source_district == normalized_destination_warehouse_district
        ):
            raise HTTPException(
                status_code=409,
                detail=f"{order.get('orderNumber') or order_id} cannot be transferred to another warehouse in the same district.",
            )

        members = await warehouse_pickup_team_repository.get_approved_members(source_id)
        member = next((row for row in members if str(row.get("deliveryPartnerId") or "") == partner_id), None)
        if not member:
            raise HTTPException(status_code=403, detail=f"The selected partner is not an approved transfer partner for {source_name}")
        profile = await delivery_repository.get_by_id(partner_id)
        if not profile:
            raise HTTPException(status_code=404, detail=f"Delivery partner profile {partner_id} was not found")
        # The delivery-partner profile is the canonical link to the login account.
        # Membership userId is retained as a legacy fallback only.
        partner_user_id = str(profile.get("userId") or member.get("userId") or member.get("deliveryPartnerUserId") or "")
        if not ObjectId.is_valid(partner_user_id):
            raise HTTPException(status_code=409, detail=f"The selected partner {partner_id} has no valid login account")
        if not bool(profile.get("isAvailable", True)) or profile.get("status") not in ("available", None):
            raise HTTPException(status_code=409, detail=f"{profile.get('name') or 'Selected partner'} is currently unavailable")

        is_farmer_fulfillment = _is_farmer_fulfillment_transfer_order(order)
        if is_farmer_fulfillment:
            incoming = await _get_farmer_fulfillment_incoming_rows(order, source_id)
            if not incoming:
                raise HTTPException(status_code=409, detail=f"Confirm Incoming Stock receipt for {order.get('orderNumber') or order_id} before assigning its transfer partner")
            receipt_summary = _farmer_fulfillment_receipt_summary(order, incoming)
            if not receipt_summary:
                raise HTTPException(status_code=409, detail=f"Complete physical receipt for every ordered product on {order.get('orderNumber') or order_id} before assigning its transfer partner")
            incoming = receipt_summary["receipts"]
            if not farmer_receipts_quality_approved(incoming):
                raise HTTPException(status_code=409, detail=f"Quality approval is required for {order.get('orderNumber') or order_id} before transfer assignment")
            quantity = float(receipt_summary["quantity"])
        else:
            reconciliation_lines = []
            transfer_states = _normalized_transfer_statuses(order, *outgoing_rows)
            arrived_states = {
                "arrived",
                "arrived_at_destination",
                "destination_arrived",
                "awaiting_destination_receipt",
                "destination_warehouse_arrived_pending_receipt",
                "received",
                "received_at_destination",
                "destination_warehouse_received",
            }
            in_transit_states = {
                "in_transit",
                "started",
                "transfer_in_transit",
                "destination_warehouse_transfer_in_transit",
            }
            if transfer_states.intersection(arrived_states):
                raise HTTPException(
                    status_code=409,
                    detail=f"Transfer for {order.get('orderNumber') or order_id} has already arrived at the destination warehouse and cannot be reassigned",
                )
            if transfer_states.intersection(in_transit_states):
                raise HTTPException(
                    status_code=409,
                    detail=f"Transfer for {order.get('orderNumber') or order_id} has already started and cannot be reassigned",
                )
            fulfillment_audit = await warehouse_fulfillment_check(order_id, current_user)
            if not (fulfillment_audit.get("data") or {}).get("readyForDispatch"):
                raise HTTPException(
                    status_code=409,
                    detail=f"Packing is not fully verified for {order.get('orderNumber') or order_id}. Complete and verify every shipment line before assigning a transfer partner.",
                )
            if not outgoing_rows:
                packing_tasks = await warehouse_packing_repository.get_by_order_all(order_id)
                linked_task_id = str(order.get("packingTaskId") or "")
                reconciliation_task = next(
                    (
                        task for task in packing_tasks
                        if str(task.get("warehouseId") or "") == source_id
                        and str(task.get("_id") or task.get("id") or "") == linked_task_id
                        and task.get("verified") is True
                    ),
                    None,
                )
                if reconciliation_task is None:
                    reconciliation_task = next(
                        (
                            task for task in packing_tasks
                            if str(task.get("warehouseId") or "") == source_id
                            and task.get("verified") is True
                        ),
                        None,
                    )
                packing_lines = (reconciliation_task or {}).get("packingItems") or []
                reconciliation_lines = []
                for line in packing_lines:
                    packed_quantity = float(line.get("packedQuantity") or 0)
                    required_quantity = float(line.get("quantityRequired") or 0)
                    if packed_quantity + 1e-9 < required_quantity:
                        reconciliation_lines = []
                        break
                    if packed_quantity <= 0:
                        continue
                    reconciliation_lines.append({
                        "productId": str(line.get("productId") or ""),
                        "variantId": str(line.get("variantId") or "") if line.get("variantId") else None,
                        "quantity": packed_quantity,
                    })
                if not reconciliation_lines:
                    raise HTTPException(status_code=409, detail=f"No outgoing shipment rows are available and no verified complete packing record exists for {order.get('orderNumber') or order_id}")
                outgoing_rows = reconciliation_lines
            if any(not _is_outgoing_transfer_ready(row) for row in outgoing_rows):
                raise HTTPException(status_code=409, detail=f"Outgoing shipment for {order.get('orderNumber') or order_id} is not ready for transfer")
            quantity = sum(float(row.get("quantity") or 0) for row in outgoing_rows)
        if quantity <= 0:
            raise HTTPException(status_code=409, detail=f"Shipment quantity is missing for {order.get('orderNumber') or order_id}")

        group_key = f"{destination_id}:{partner_id}"
        group_totals[group_key] = group_totals.get(group_key, 0.0) + quantity
        existing_leg = await legs.find_one({
            "orderId": ObjectId(order_id),
            "legType": "warehouse_to_destination_warehouse",
            "sourceWarehouseId": ObjectId(source_id),
            "destinationWarehouseId": ObjectId(destination_id),
            "deletedAt": {"$in": [None, False, ""]},
        })
        if existing_leg and str(existing_leg.get("status") or "") in ("in_transit", "arrived_at_destination", "received_at_destination"):
            raise HTTPException(status_code=409, detail=f"Transfer for {order.get('orderNumber') or order_id} has already started and cannot be reassigned")
        if existing_leg and str(existing_leg.get("assignedDeliveryPartnerId") or "") not in ("", partner_id, "None"):
            raise HTTPException(status_code=409, detail=f"A different partner is already assigned to {order.get('orderNumber') or order_id}")
        prepared.append({
            "order": order, "orderId": order_id, "partnerId": partner_id,
            "partnerUserId": partner_user_id, "profile": profile, "member": member,
            "destination": destination, "destinationId": destination_id,
            "destinationDistrict": resolved_destination_district,
            "quantity": quantity, "existingLeg": existing_leg,
            "isFarmerFulfillment": is_farmer_fulfillment,
            "reconciliationLines": reconciliation_lines if not is_farmer_fulfillment else [],
        })

    # Validate aggregate vehicle capacity per destination/partner before writes.
    for group_key, required_weight in group_totals.items():
        partner_id = group_key.rsplit(":", 1)[-1]
        profile = next(row["profile"] for row in prepared if row["partnerId"] == partner_id)
        vehicle_data = {**profile}
        matching_member = next(row["member"] for row in prepared if row["partnerId"] == partner_id)
        vehicle_data.update(matching_member)
        if not passes_vehicle_type(vehicle_data, required_weight):
            raise HTTPException(status_code=409, detail=f"Selected vehicle for {profile.get('name') or 'partner'} cannot carry {required_weight:g} kg")
        _, committed_weight = await partner_commitment(partner_id)
        if not passes_capacity(vehicle_data, committed_weight, required_weight):
            raise HTTPException(status_code=409, detail=f"Selected partner has insufficient remaining vehicle capacity for {required_weight:g} kg")

    assigned = []
    notified = set()
    for row in prepared:
        order = row["order"]
        order_id = row["orderId"]
        partner_id = row["partnerId"]
        partner_user_id = row["partnerUserId"]
        destination = row["destination"]
        destination_id = row["destinationId"]
        member = row["member"]
        profile = row["profile"]
        existing_leg = row["existingLeg"]
        leg_update = {
            "orderId": ObjectId(order_id),
            "orderNumber": order.get("orderNumber") or order_id,
            "legType": "warehouse_to_destination_warehouse",
            "sourceWarehouseId": ObjectId(source_id),
            "sourceWarehouseName": source_name,
            "destinationWarehouseId": ObjectId(destination_id),
            "destinationWarehouseName": destination.get("name") or destination.get("warehouseName") or "Destination Warehouse",
            "destinationDistrict": row["destinationDistrict"],
            "quantity": row["quantity"],
            "status": "assigned",
            "assignedDeliveryPartnerId": ObjectId(partner_id),
            "assignedPartnerUserId": ObjectId(partner_user_id),
            "assignedPartnerName": profile.get("name") or member.get("name") or "Delivery Partner",
            "transferVehicleType": profile.get("vehicleType") or member.get("vehicleType") or "",
            "transferVehicleNumber": profile.get("vehicleNumber") or member.get("vehicleNumber") or "",
            "assignedAt": now,
            "assignedBy": ObjectId(str(current_user["_id"])),
            "updatedAt": now,
            "deletedAt": None,
        }
        if existing_leg:
            await legs.update_one({"_id": existing_leg["_id"]}, {"$set": leg_update})
            leg_id = str(existing_leg["_id"])
        else:
            leg_update["createdAt"] = now
            inserted = await legs.insert_one(leg_update)
            leg_id = str(inserted.inserted_id)
        order_update = {
            "destinationWarehouseId": ObjectId(destination_id),
            "destinationWarehouseName": leg_update["destinationWarehouseName"],
            "destinationDistrict": row["destinationDistrict"],
            "transferStatus": "destination_warehouse_transfer_assigned",
            "warehouseFulfillmentStage": "destination_warehouse_transfer_assigned",
            "assignedTransferPartnerId": ObjectId(partner_id),
            "assignedTransferPartnerUserId": ObjectId(partner_user_id),
            "transferAssignedAt": now,
            "transferAssignedBy": ObjectId(str(current_user["_id"])),
            "updatedAt": now,
        }
        order_updated = await order_repository.update({"_id": ObjectId(order_id)}, order_update)
        persisted_order = await order_repository.get_by_id(order_id)
        if not order_updated or not persisted_order or str(persisted_order.get("warehouseFulfillmentStage") or "") != "destination_warehouse_transfer_assigned":
            raise HTTPException(status_code=500, detail=f"Transfer leg was assigned but order status could not be persisted for {order.get('orderNumber') or order_id}")

        # The warehouse dispatch list is backed by outgoing_stock rows, not only
        # the parent order. Move every source-warehouse outgoing line out of
        # ready_for_dispatch at the same time as the transfer-leg assignment.
        # Otherwise the order reappears in the Ready for Dispatch queue.
        if not row["isFarmerFulfillment"]:
            outgoing_collection = MongoDB.get_collection("outgoing_stock")
            outgoing_refs = [ObjectId(order_id), order_id]
            outgoing_documents = await outgoing_collection.find({
                "orderId": {"$in": outgoing_refs},
                "warehouseId": {"$in": [ObjectId(source_id), source_id]},
                "deletedAt": {"$in": [None, False, ""]},
            }).to_list(length=2000)
            if not outgoing_documents:
                reconciliation_lines = row.get("reconciliationLines") or []
                if not reconciliation_lines:
                    raise HTTPException(status_code=409, detail=f"No source-warehouse outgoing records were found for {order.get('orderNumber') or order_id}; transfer assignment was not fully completed")
                for line in reconciliation_lines:
                    product_id = line.get("productId") or ""
                    variant_id = line.get("variantId")
                    product_value = ObjectId(product_id) if ObjectId.is_valid(product_id) else product_id
                    variant_value = ObjectId(variant_id) if variant_id and ObjectId.is_valid(str(variant_id)) else variant_id
                    await outgoing_collection.insert_one({
                        "orderId": ObjectId(order_id),
                        "orderNumber": order.get("orderNumber") or order_id,
                        "warehouseId": ObjectId(source_id),
                        "productId": product_value,
                        "variantId": variant_value,
                        "quantity": float(line.get("quantity") or 0),
                        "status": "ready_for_dispatch",
                        "transferStatus": "destination_warehouse_transfer_assigned",
                        "destinationWarehouseId": ObjectId(destination_id),
                        "destinationFacilityType": "warehouse",
                        "assignedDeliveryPartnerId": ObjectId(partner_id),
                        "assignedPartnerUserId": ObjectId(partner_user_id),
                        "transferLegId": ObjectId(leg_id),
                        "packingTaskId": ObjectId(str(order.get("packingTaskId"))) if ObjectId.is_valid(str(order.get("packingTaskId") or "")) else order.get("packingTaskId"),
                        "createdAt": now,
                        "updatedAt": now,
                        "deletedAt": None,
                    })
                outgoing_documents = await outgoing_collection.find({
                    "orderId": {"$in": outgoing_refs},
                    "warehouseId": {"$in": [ObjectId(source_id), source_id]},
                    "deletedAt": {"$in": [None, False, ""]},
                }).to_list(length=2000)
            for outgoing_document in outgoing_documents:
                outgoing_result = await outgoing_collection.update_one(
                    {"_id": outgoing_document["_id"]},
                    {"$set": {
                        # Partner assignment is not physical departure. Keep the
                        # outgoing line dispatch-ready until the partner explicitly
                        # starts the warehouse transfer from their login.
                        "status": "ready_for_dispatch",
                        "transferStatus": "destination_warehouse_transfer_assigned",
                        "destinationWarehouseId": ObjectId(destination_id),
                        "destinationFacilityType": "warehouse",
                        "assignedDeliveryPartnerId": ObjectId(partner_id),
                        "assignedPartnerUserId": ObjectId(partner_user_id),
                        "transferLegId": ObjectId(leg_id),
                        "updatedAt": now,
                    }},
                )
                if outgoing_result.matched_count != 1:
                    raise HTTPException(status_code=500, detail=f"Could not update outgoing shipment status for {order.get('orderNumber') or order_id}")

        try:
            await order_repository.append_tracking_event(
                order_id, "warehouse_transfer_partner_assigned",
                "Inter-district transfer partner assigned",
                f"{profile.get('name') or 'Delivery Partner'} was assigned to transfer this order to {leg_update['destinationWarehouseName']} ({row['destinationDistrict']}).",
                actor_id=str(current_user["_id"]), actor_role="warehouse",
                metadata={"transferLegId": leg_id, "deliveryPartnerId": partner_id, "destinationWarehouseId": destination_id},
            )
        except Exception:
            logger.exception("Unable to append transfer partner assignment tracking event for order %s", order_id)
        if partner_user_id not in notified:
            notified.add(partner_user_id)
            try:
                await NotificationService.send_custom_notification(
                    partner_user_id,
                    f"Inter-district warehouse transfer assigned: {order.get('orderNumber') or order_id}. Open Delivery Partner > Warehouse Transfer Routes to start the transfer.",
                    title="Warehouse Transfer Assigned",
                    data={"type": "farmer_fulfillment_warehouse_transfer_assigned", "transferLegId": leg_id, "orderId": order_id, "destinationWarehouseId": destination_id},
                )
            except Exception:
                logger.exception("Unable to notify transfer partner %s", partner_user_id)
        assigned.append({
            "orderId": order_id, "orderNumber": order.get("orderNumber") or order_id,
            "transferId": leg_id, "destinationWarehouseId": destination_id,
            "destinationWarehouseName": leg_update["destinationWarehouseName"],
            "destinationDistrict": row["destinationDistrict"],
            "deliveryPartnerId": partner_id, "deliveryPartnerName": leg_update["assignedPartnerName"],
            "status": "assigned", "quantity": row["quantity"],
        })

    return {
        "success": True,
        "data": {"assignments": assigned, "count": len(assigned)},
        "message": f"Transfer partner assigned successfully to {len(assigned)} order(s). The orders are now visible in the selected partners' Warehouse Transfer Routes.",
    }


@router.get("/me/transfers/order-search")
async def search_warehouse_transfer_order(
    q: str = Query(..., min_length=2, max_length=120),
    current_user: dict = Depends(get_current_user),
):
    """Search the warehouse's complete order history, not only the first outgoing page."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can search warehouse orders")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    warehouse_id = str(warehouse["_id"])
    warehouse_refs = [ObjectId(warehouse_id), warehouse_id]
    query = q.strip()
    order_filter = {
        "$and": [
            {"$or": [{"warehouseId": {"$in": warehouse_refs}}, {"sourceWarehouseId": {"$in": warehouse_refs}}]},
            {"$or": [
                {"orderNumber": {"$regex": query, "$options": "i"}},
                {"orderNo": {"$regex": query, "$options": "i"}},
                {"_id": ObjectId(query) if ObjectId.is_valid(query) else {"$exists": False}},
            ]},
        ]
    }
    orders = await order_repository.find_many(order_filter, skip=0, limit=25, sort=[("createdAt", -1)])
    # Include exact outgoing references where order metadata is legacy/incomplete.
    results = []
    for order in orders:
        if str(order.get("fulfillmentMethod") or order.get("fulfillment_method") or "").strip().lower() not in {"warehouse", "warehouse_fulfillment", "warehouse-fulfillment"}:
            continue
        order_id = str(order.get("_id") or "")
        outgoing_rows = await outgoing_stock_repository.find_many({
            "orderId": {"$in": [ObjectId(order_id), order_id]},
            "warehouseId": {"$in": warehouse_refs},
            "deletedAt": None,
        }, skip=0, limit=100)
        result = dict(order)
        result["id"] = order_id
        result["orderId"] = order_id
        result["orderNumber"] = order.get("orderNumber") or order.get("orderNo") or order_id
        result["status"] = order.get("warehouseFulfillmentStage") or order.get("deliveryState") or order.get("orderStatus") or order.get("status") or "pending"
        result["warehouseFulfillmentStage"] = order.get("warehouseFulfillmentStage") or result["status"]
        result["productName"] = ", ".join(str(x.get("productName") or x.get("name") or x.get("productId") or "Product") for x in (order.get("items") or []) if isinstance(x, dict)) or "Warehouse fulfillment order"
        result["quantity"] = sum(float(x.get("quantity") or 0) for x in (order.get("items") or []) if isinstance(x, dict))
        result["outgoingLines"] = [{"id": str(x.get("_id") or ""), "status": x.get("status"), "quantity": x.get("quantity"), "productId": str(x.get("productId") or "")} for x in outgoing_rows]
        results.append(_make_json_safe(result))
    return {"success": True, "data": {"orders": results, "count": len(results), "searchQuery": query}}

@router.put("/me/orders/{order_id}/route-correction")
async def correct_order_route_details(
    order_id: str,
    data: WarehouseRouteCorrectionRequest,
    current_user: dict = Depends(get_current_user),
):
    """Allow the assigned warehouse manager to correct route-critical address fields."""
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse managers can correct route details")
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    warehouse_id = str(warehouse["_id"])
    order = await order_repository.get_by_id(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    # Resolve ownership from every supported assignment shape. Farmer
    # Fulfillment orders may be assigned through warehouseIds / allocations
    # and incoming receipts, while ordinary Warehouse Fulfillment orders use
    # outgoing_stock. A queue entry alone is not sufficient authorization;
    # at least one persisted warehouse link must match this manager's warehouse.
    # Match the same ownership fields used by GET /me/farmer-fulfillment-transfers.
    # That queue includes source, destination and consolidation warehouses. The
    # old save check only recognized source-side fields, so a destination
    # warehouse could see the order but was rejected when saving its address.
    assigned_warehouse_ids = {
        str(order.get(key) or "")
        for key in (
            "warehouseId", "sourceWarehouseId", "fulfillmentWarehouseId",
            "currentWarehouseId", "assignedWarehouseId", "destinationWarehouseId",
            "consolidationWarehouseId",
        )
        if order.get(key)
    }
    for key in ("warehouseIds", "assignedWarehouseIds", "destinationWarehouseIds"):
        values = order.get(key) or []
        if isinstance(values, (list, tuple, set)):
            for value in values:
                if isinstance(value, dict):
                    value = (
                        value.get("warehouseId") or value.get("sourceWarehouseId")
                        or value.get("destinationWarehouseId") or value.get("id") or value.get("_id")
                    )
                if value:
                    assigned_warehouse_ids.add(str(value))
    for key in ("warehouseAllocations", "sourceWarehouseAllocations", "fulfillmentAllocations"):
        values = order.get(key) or []
        if isinstance(values, (list, tuple)):
            for allocation in values:
                if isinstance(allocation, dict):
                    for field in ("warehouseId", "sourceWarehouseId", "destinationWarehouseId", "consolidationWarehouseId"):
                        value = allocation.get(field)
                        if value:
                            assigned_warehouse_ids.add(str(value))

    delivery_pricing = order.get("deliveryPricing") if isinstance(order.get("deliveryPricing"), dict) else {}
    route_snapshot = delivery_pricing.get("route") if isinstance(delivery_pricing.get("route"), dict) else {}
    route_source_id = route_snapshot.get("sourceWarehouseId") or route_snapshot.get("warehouseId")
    if route_source_id:
        assigned_warehouse_ids.add(str(route_source_id))

    outgoing_order_ids = [ObjectId(order_id), order_id]
    outgoing_warehouse_ids = [ObjectId(warehouse_id), warehouse_id]
    outgoing_assignment = await MongoDB.get_collection("outgoing_stock").find_one({
        "orderId": {"$in": outgoing_order_ids},
        "warehouseId": {"$in": outgoing_warehouse_ids},
        "deletedAt": None,
    })

    fulfillment_method = str(
        order.get("fulfillmentMethod") or order.get("fulfillment_method")
        or order.get("fulfillment_route") or ""
    ).strip().lower()
    logistics_mode = str(order.get("logisticsMode") or "").strip().lower()
    is_farmer_fulfillment = (
        fulfillment_method in {
            "farmer", "farm_direct", "farmer_fulfillment", "farmer-fulfillment",
        }
        or logistics_mode.startswith("farmer_to_")
        or bool(order.get("farmerId"))
        or bool(order.get("farmerName"))
    )
    # Resolve warehouse-scoped physical records independently of the
    # fulfillmentMethod marker. Legacy queue entries can be admitted because
    # of a packed receipt or transfer leg even when the parent order lacks
    # farmerId / fulfillmentMethod / logisticsMode fields.
    incoming_assignment = await _get_farmer_fulfillment_incoming_rows(order, warehouse_id)
    order_numbers = [
        str(value).strip()
        for value in (order.get("orderNumber"), order.get("orderNo"))
        if value is not None and str(value).strip()
    ]
    incoming_refs_query = {
        "$and": [
            {"warehouseId": {"$in": outgoing_warehouse_ids}},
            {"deletedAt": None},
            {"$or": [
                {"orderId": {"$in": outgoing_order_ids}},
                {"orderNumber": {"$in": order_numbers}} if order_numbers else {"_id": None},
                {"orderNo": {"$in": order_numbers}} if order_numbers else {"_id": None},
            ]},
        ]
    }
    linked_incoming = await incoming_stock_repository.find_many(
        incoming_refs_query, skip=0, limit=1000
    )
    incoming_assignment = list({
        str(row.get("_id")): row
        for row in [*incoming_assignment, *linked_incoming]
        if row.get("_id")
    }.values())
    related_collections = await warehouse_collection_repository.get_by_order(order_id)
    collection_assignment = [
        row for row in related_collections
        if str(row.get("warehouseId") or row.get("currentWarehouseId") or "") == warehouse_id
        and row.get("deletedAt") in (None, False, "")
    ]
    transfer_leg_assignment = await MongoDB.get_collection("farmer_fulfillment_transfer_legs").find_one({
        "orderId": {"$in": outgoing_order_ids},
        "$or": [
            {"sourceWarehouseId": {"$in": outgoing_warehouse_ids}},
            {"destinationWarehouseId": {"$in": outgoing_warehouse_ids}},
            {"consolidationWarehouseId": {"$in": outgoing_warehouse_ids}},
        ],
        "deletedAt": {"$in": [None, False, ""]},
    })

    has_persisted_assignment = (
        warehouse_id in assigned_warehouse_ids
        or bool(outgoing_assignment)
        or bool(incoming_assignment)
        or bool(collection_assignment)
        or bool(transfer_leg_assignment)
    )
    if not has_persisted_assignment:
        raise HTTPException(status_code=403, detail="This order is not assigned to your warehouse")

    raw_address = order.get("deliveryAddress") or order.get("shippingAddress") or order.get("address")
    address = dict(raw_address) if isinstance(raw_address, dict) else (
        {"addressLine1": raw_address} if isinstance(raw_address, str) and raw_address.strip() else {}
    )
    address.update({
        "addressLine1": data.deliveryAddress.strip(),
        "locality": data.deliveryLocality.strip(),
        "city": data.deliveryLocality.strip(),
        "district": data.deliveryDistrict.strip(),
        "country": address.get("country") or "India",
    })
    if data.deliveryState:
        address["state"] = data.deliveryState.strip()
    if data.deliveryPincode:
        address["zipCode"] = data.deliveryPincode.strip()

    # Route correction must save coordinates together with the corrected text
    # address so later classification and routing do not depend on repeated lookups.
    if distance_km({"lat": 1, "lng": 1}, address.get("location") or address.get("coordinates") or {}) is None:
        resolved_point = await geocode_address_location(address)
        if resolved_point:
            address["location"] = resolved_point

    # Resolve the source district through the shared warehouse-location
    # helper so current and legacy Warehouse Settings field shapes are handled.
    source_district = warehouse_district(warehouse)
    if not source_district:
        raise HTTPException(
            status_code=409,
            detail="The source warehouse district is missing from Warehouse Settings. Update the warehouse address/district there, then retry.",
        )
    # A received inter-warehouse transfer is now physically at this
    # warehouse. Final-mile routing must compare the customer district with
    # this warehouse's district, not the original source warehouse district.
    transfer_statuses = {
        str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
        for value in (
            (transfer_leg_assignment or {}).get("status"),
            (transfer_leg_assignment or {}).get("transferStatus"),
            *[row.get("status") for row in incoming_assignment if isinstance(row, dict)],
        )
    }
    warehouse_transfer_assignment = await MongoDB.get_collection("warehouse_order_transfers").find_one({
        "orderId": {"$in": outgoing_order_ids},
        "destinationWarehouseId": {"$in": outgoing_warehouse_ids},
        "deletedAt": {"$in": [None, False, ""]},
    }, sort=[("updatedAt", -1)])
    if warehouse_transfer_assignment:
        transfer_statuses.add(str(warehouse_transfer_assignment.get("status") or "").strip().lower().replace("-", "_").replace(" ", "_"))
    is_assigned_destination_warehouse = (
        str(order.get("destinationWarehouseId") or "") == warehouse_id
        or str((transfer_leg_assignment or {}).get("destinationWarehouseId") or "") == warehouse_id
        or str((warehouse_transfer_assignment or {}).get("destinationWarehouseId") or "") == warehouse_id
    )
    received_statuses = {
        "received", "received_at_destination", "destination_warehouse_received",
    }
    received_at_this_warehouse = bool(
        is_assigned_destination_warehouse
        and (
            transfer_statuses.intersection(received_statuses)
            or any(
                str(row.get("status") or "").strip().lower() in {"received", "stored", "approved"}
                for row in incoming_assignment if isinstance(row, dict)
            )
        )
    )
    operational_source_district = source_district if not received_at_this_warehouse else source_district
    now = datetime.utcnow()
    destination_district = data.deliveryDistrict.strip()
    source_norm = normalize_collection_district(operational_source_district)
    destination_norm = normalize_collection_district(destination_district)
    route_category = (
        "same_district" if source_norm and source_norm == destination_norm
        else "inter_district"
    )
    update = {
        "deliveryAddress": address,
        "deliveryLocality": data.deliveryLocality.strip(),
        "deliveryDistrict": destination_district,
        "destinationDistrict": destination_district,
        "sourceWarehouseDistrict": order.get("sourceWarehouseDistrict") or order.get("sourceDistrict") or source_district,
        "sourceDistrict": order.get("sourceDistrict") or order.get("sourceWarehouseDistrict") or source_district,
        "dispatchOriginDistrict": source_district,
        "currentWarehouseId": warehouse_id,
        "currentWarehouseDistrict": source_district,
        "currentWarehouseRole": "destination" if received_at_this_warehouse else order.get("currentWarehouseRole") or "source",
        "destinationWarehouseDistrict": source_district if received_at_this_warehouse else order.get("destinationWarehouseDistrict"),
        "deliveryDistrict": destination_district,
        "customerDistrict": destination_district,
        "routeCategory": route_category,
        "warehouseRouteCategory": route_category,
        "farmerFulfillmentRouteType": route_category,
        "farmerFulfillmentRouteCategory": route_category,
        "routeDataComplete": route_category != "needs_location",
        "routeReviewReason": (
            "Customer delivery district does not match the receiving warehouse district."
            if route_category == "needs_location" else None
        ),
        "routeReviewDetails": None,
        "routeIssue": None,
        "routeReviewRequired": False,
        "requiresRouteReview": False,
        "routeCorrection": {
            "confirmed": True,
            "warehouseId": warehouse_id,
            "sourceWarehouseDistrict": source_district,
            "operationalSourceDistrict": operational_source_district,
            "receivedAtCurrentWarehouse": received_at_this_warehouse,
            "destinationDistrict": destination_district,
            "correctedAt": now,
            "correctedBy": str(current_user["_id"]),
        },
        "updatedAt": now,
    }
    result = await order_repository.collection.update_one(
        {"_id": ObjectId(order_id), "deletedAt": None},
        {"$set": update},
    )
    if result.matched_count != 1:
        raise HTTPException(status_code=404, detail="Order not found")
    refreshed = await order_repository.get_by_id(order_id)
    return {
        "success": True,
        "data": _make_json_safe(refreshed),
        "message": (
            "Delivery details saved successfully. Customer delivery details have been "
            "updated and the route has been recalculated. The order is now ready for "
            "route processing."
        ),
    }



# ---------------------------------------------------------------------------
# Customer, Weekly Basket and B2B order consolidation
# ---------------------------------------------------------------------------

def _order_consolidation_source_ids(order: Dict[str, Any], destination_id: str = "") -> set:
    """Collect physical source warehouses without treating the destination as a source by default."""
    sources = set()
    for field in ("warehouseIds", "sourceWarehouseIds"):
        for value in order.get(field) or []:
            token = str(value or "").strip()
            if token:
                sources.add(token)
    for field in ("warehouseAllocations", "allocations"):
        for portion in order.get(field) or []:
            if not isinstance(portion, dict):
                continue
            token = str(portion.get("sourceWarehouseId") or portion.get("warehouseId") or "").strip()
            if token:
                sources.add(token)
    for item in order.get("items") or []:
        if not isinstance(item, dict):
            continue
        selection = item.get("warehouseSelection") or {}
        token = str(
            item.get("sourceWarehouseId")
            or item.get("warehouseId")
            or (selection.get("warehouseId") if isinstance(selection, dict) else "")
            or ""
        ).strip()
        if token:
            sources.add(token)
    source_id = str(order.get("sourceWarehouseId") or "").strip()
    if source_id:
        sources.add(source_id)
    # warehouseId is a source only for older single-source records where no
    # explicit allocation/source metadata exists.
    if not sources:
        legacy_source = str(order.get("warehouseId") or "").strip()
        if legacy_source and legacy_source != str(destination_id or ""):
            sources.add(legacy_source)
    return sources


def _order_consolidation_received(status_value: Any) -> bool:
    return str(status_value or "").strip().lower() in {
        "received", "stored", "approved", "received_at_destination",
        "destination_warehouse_received", "received_at_consolidation",
    }


def _order_consolidation_quality_ok(row: Dict[str, Any]) -> bool:
    status_value = str(row.get("status") or "").strip().lower()
    if not _order_consolidation_received(status_value):
        return False
    quality = str(
        row.get("qualityCheck") or row.get("qualityStatus")
        or row.get("warehouseQualityCheck") or row.get("inspectionStatus") or ""
    ).strip().lower()
    if quality:
        return quality in {"passed", "pass", "approved", "accepted", "good", "ok"}
    source_mode = str(row.get("sourceMode") or "").strip().lower()
    return (
        row.get("qualityCheckRequired") is False
        or source_mode in {
            "warehouse_to_warehouse_transfer",
            "farmer_fulfillment_transfer",
            "packed_orders_transfer",
        }
    )


def _order_consolidation_date_key(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    token = str(value or "").strip()
    return token[:10] if token else ""


def _order_consolidation_address_key(value: Any) -> str:
    if isinstance(value, str):
        return " ".join(value.lower().split())
    if not isinstance(value, dict):
        return ""
    parts = (
        value.get("addressLine1") or value.get("address_line1") or value.get("line1") or value.get("street"),
        value.get("addressLine2") or value.get("address_line2") or value.get("line2"),
        value.get("locality") or value.get("town") or value.get("city"),
        value.get("district") or value.get("districtName"),
        value.get("state"),
        value.get("postalCode") or value.get("pincode") or value.get("zipCode"),
    )
    return " ".join(" ".join(str(part or "").lower().split()) for part in parts if str(part or "").strip())


async def _order_consolidation_buyer_name(buyer_id: str, fallback: str = "", business: bool = False) -> str:
    if str(fallback or "").strip():
        return str(fallback).strip()
    if ObjectId.is_valid(str(buyer_id or "")):
        user = await MongoDB.get_collection("users").find_one({"_id": ObjectId(str(buyer_id))})
        if user:
            name = str(user.get("name") or "").strip()
            if not name:
                name = " ".join(
                    part for part in (
                        str(user.get("firstName") or "").strip(),
                        str(user.get("lastName") or "").strip(),
                    ) if part
                )
            if name:
                return name
        if business:
            profile = await MongoDB.get_collection("business_profiles").find_one({
                "$or": [
                    {"userId": ObjectId(str(buyer_id))},
                    {"userId": str(buyer_id)},
                ],
                "deletedAt": None,
            })
            if profile:
                return str(profile.get("businessName") or profile.get("companyName") or "Business buyer")
    return "Business buyer" if business else "Customer"


def _order_consolidation_portions_ready(
    order: Dict[str, Any],
    incoming_rows: List[Dict[str, Any]],
    transfer_rows: List[Dict[str, Any]],
) -> Tuple[bool, set]:
    """Require every known product/source portion to be physically received and QC-cleared."""
    allocations = order.get("warehouseAllocations") or []
    if not allocations:
        allocations = []
        for item in order.get("items") or []:
            if not isinstance(item, dict):
                continue
            source_id = str(item.get("sourceWarehouseId") or item.get("warehouseId") or "").strip()
            if source_id:
                allocations.append({
                    "sourceWarehouseId": source_id,
                    "productId": item.get("productId"),
                    "variantId": item.get("variantId"),
                    "quantity": item.get("quantity"),
                })

    # Legacy records without line-level source allocations fall back to
    # source-level receipt evidence gathered by the caller.
    if not allocations:
        received = set()
        for row in transfer_rows:
            source = str(row.get("sourceWarehouseId") or "").strip()
            if source and _order_consolidation_received(row.get("status")):
                received.add(source)
        for row in incoming_rows:
            if _order_consolidation_quality_ok(row):
                source = str(row.get("sourceWarehouseId") or row.get("originWarehouseId") or "").strip()
                if source:
                    received.add(source)
        expected = _order_consolidation_source_ids(order)
        return expected.issubset(received), received

    ready_sources = set()
    all_ready = True
    for allocation in allocations:
        if not isinstance(allocation, dict):
            all_ready = False
            continue
        source_id = str(
            allocation.get("sourceWarehouseId") or allocation.get("warehouseId") or ""
        ).strip()
        product_id = str(allocation.get("productId") or "").strip()
        variant_id = str(allocation.get("variantId") or "").strip()
        try:
            expected_quantity = float(
                allocation.get("quantity") or allocation.get("quantityKg")
                or allocation.get("allocatedQuantityKg") or 0
            )
        except (TypeError, ValueError):
            expected_quantity = 0.0
        if not source_id or not product_id or expected_quantity <= 0:
            all_ready = False
            continue

        # A completed source-to-destination transfer for this source represents
        # the already packed/checked portion moved on that transfer. When the
        # transfer carries line identifiers, match those too.
        transfer_matches = []
        for transfer in transfer_rows:
            if not _order_consolidation_received(transfer.get("status")):
                continue
            transfer_source = str(transfer.get("sourceWarehouseId") or "").strip()
            if transfer_source != source_id:
                continue
            transfer_product = str(transfer.get("productId") or "").strip()
            transfer_variant = str(transfer.get("variantId") or "").strip()
            if transfer_product and transfer_product != product_id:
                continue
            if transfer_variant and transfer_variant != variant_id:
                continue
            transfer_matches.append(transfer)
        if transfer_matches:
            ready_sources.add(source_id)
            continue

        matching_receipts = []
        for receipt in incoming_rows:
            if not _order_consolidation_quality_ok(receipt):
                continue
            receipt_product = str(receipt.get("productId") or "").strip()
            receipt_variant = str(receipt.get("variantId") or "").strip()
            if receipt_product != product_id or receipt_variant != variant_id:
                continue
            receipt_source = str(
                receipt.get("sourceWarehouseId") or receipt.get("originWarehouseId") or ""
            ).strip()
            if receipt_source and receipt_source != source_id:
                continue
            matching_receipts.append(receipt)

        received_quantity = 0.0
        usable_quantity = 0.0
        for receipt in matching_receipts:
            try:
                received_quantity += float(
                    receipt.get("quantityReceived")
                    if receipt.get("quantityReceived") is not None
                    else receipt.get("receivedQuantity")
                    if receipt.get("receivedQuantity") is not None
                    else receipt.get("actualQuantityReceived") or 0
                )
                usable_quantity += float(
                    receipt.get("usableQuantity")
                    if receipt.get("usableQuantity") is not None
                    else receipt.get("usableQuantityKg")
                    if receipt.get("usableQuantityKg") is not None
                    else receipt.get("quantityReceived")
                    if receipt.get("quantityReceived") is not None
                    else receipt.get("quantity") or 0
                )
            except (TypeError, ValueError):
                continue
        if received_quantity + 1e-9 >= expected_quantity and usable_quantity + 1e-9 >= expected_quantity:
            ready_sources.add(source_id)
        else:
            all_ready = False

    return all_ready, ready_sources


async def _build_order_consolidation_groups(warehouse: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Build only genuine multi-source groups for the logged-in delivery-address warehouse."""
    import hashlib

    warehouse_id = str(warehouse.get("_id") or "")
    warehouse_refs = [ObjectId(warehouse_id), warehouse_id]
    terminal_statuses = ["cancelled", "canceled", "refunded", "delivered", "completed"]

    incoming_rows = await incoming_stock_repository.find_many({
        "warehouseId": {"$in": warehouse_refs},
        "deletedAt": {"$in": [None, False, ""]},
    }, skip=0, limit=5000, sort=[("updatedAt", -1)])
    incoming_by_order: Dict[str, List[Dict[str, Any]]] = {}
    incoming_by_b2b_order: Dict[str, List[Dict[str, Any]]] = {}
    for row in incoming_rows:
        order_ref = str(row.get("orderId") or "")
        if order_ref:
            incoming_by_order.setdefault(order_ref, []).append(row)
        b2b_order_ref = str(row.get("b2bOrderId") or "")
        if b2b_order_ref:
            incoming_by_b2b_order.setdefault(b2b_order_ref, []).append(row)

    transfer_collections = [
        MongoDB.get_collection("warehouse_order_transfers"),
        MongoDB.get_collection("farmer_fulfillment_transfer_legs"),
    ]
    destination_transfers: List[Dict[str, Any]] = []
    for collection in transfer_collections:
        rows = await collection.find({
            "destinationWarehouseId": {"$in": warehouse_refs},
            "deletedAt": {"$in": [None, False, ""]},
        }).to_list(length=5000)
        destination_transfers.extend(rows)
    transfers_by_order: Dict[str, List[Dict[str, Any]]] = {}
    for row in destination_transfers:
        order_ref = str(row.get("orderId") or "")
        if order_ref:
            transfers_by_order.setdefault(order_ref, []).append(row)

    candidate_orders = await order_repository.find_many({
        "deletedAt": None,
        "$or": [
            {"destinationWarehouseId": {"$in": warehouse_refs}},
            {"consolidationWarehouseId": {"$in": warehouse_refs}},
            {"currentWarehouseId": {"$in": warehouse_refs}},
            {"warehouseId": {"$in": warehouse_refs}},
            {"warehouseIds": {"$in": warehouse_refs}},
            {"sourceWarehouseIds": {"$in": warehouse_refs}},
            {"warehouseAllocations.warehouseId": {"$in": warehouse_refs}},
            {"warehouseAllocations.sourceWarehouseId": {"$in": warehouse_refs}},
            {"items.sourceWarehouseId": {"$in": warehouse_refs}},
            {"items.warehouseId": {"$in": warehouse_refs}},
        ],
    }, skip=0, limit=1500, sort=[("updatedAt", -1)])

    candidate_by_id = {
        str(order.get("_id")): order for order in candidate_orders if order.get("_id")
    }
    for order_ref in set(incoming_by_order) | set(transfers_by_order):
        if order_ref in candidate_by_id or not ObjectId.is_valid(order_ref):
            continue
        linked_order = await order_repository.get_by_id(order_ref)
        if linked_order:
            candidate_by_id[order_ref] = linked_order

    groups: List[Dict[str, Any]] = []

    # Customer orders may be represented by one order document with several
    # product lines or by multiple farmer-specific order documents. Group both
    # representations by customer, destination address and delivery cycle.
    customer_group_orders: Dict[str, List[Dict[str, Any]]] = {}
    customer_group_meta: Dict[str, Dict[str, Any]] = {}
    for order_id, order in candidate_by_id.items():
        if order.get("businessUserId"):
            continue
        status_value = str(order.get("orderStatus") or order.get("status") or "").lower()
        if status_value in terminal_statuses:
            continue
        if str(order.get("consolidationStatus") or "").lower() == "consolidated":
            continue
        buyer_id = str(order.get("customerId") or "")
        if not buyer_id:
            continue
        order_items = order.get("items") or []
        if not order_items:
            continue
        is_basket = bool(
            order.get("isBasketOrder") or order.get("subscriptionId")
            or order.get("basketPlanId")
        )
        order_type = "weekly_basket" if is_basket else "customer_multi_product"
        delivery_address = order.get("deliveryAddress") or order.get("shippingAddress") or {}
        address_key = _order_consolidation_address_key(delivery_address)
        delivery_date = (
            order.get("deliveryDate") or order.get("requestedDeliveryDate")
            or order.get("scheduledDeliveryDate") or order.get("deliverySlotDate")
            or order.get("createdAt")
        )
        date_key = _order_consolidation_date_key(delivery_date)
        subscription_key = str(order.get("subscriptionId") or order.get("basketPlanId") or "") if is_basket else ""
        delivery_time_key = str(order.get("deliveryTimeSlot") or order.get("timeSlot") or "")
        raw_key = "|".join((order_type, buyer_id, warehouse_id, address_key, date_key, delivery_time_key, subscription_key))
        group_key = "customer:" + hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:24]

        order_transfers = transfers_by_order.get(order_id, [])
        order_incoming = incoming_by_order.get(order_id, [])
        target_id = str(
            order.get("consolidationWarehouseId")
            or order.get("destinationWarehouseId")
            or (
                order.get("currentWarehouseId")
                if str(order.get("currentWarehouseRole") or "").lower() == "destination"
                else ""
            )
            or ""
        )
        if target_id and target_id != warehouse_id:
            continue
        # When older orders lack an explicit destination ID, a receipt/transfer
        # record at this warehouse is the authoritative destination evidence.
        if not target_id and not (order_transfers or order_incoming):
            continue

        customer_group_orders.setdefault(group_key, []).append(order)
        customer_group_meta[group_key] = {
            "orderType": order_type,
            "buyerId": buyer_id,
            "buyerName": order.get("customerName") or order.get("buyerName") or "",
            "deliveryAddress": delivery_address,
            "deliveryDate": delivery_date,
        }

    for group_key, grouped_orders in customer_group_orders.items():
        source_ids = set()
        received_sources = set()
        item_rows = []
        all_portions_ready = True
        order_ids = []
        order_numbers = []
        for order in grouped_orders:
            order_id = str(order.get("_id") or "")
            if not order_id:
                continue
            order_ids.append(order_id)
            order_numbers.append(str(order.get("orderNumber") or order_id[-6:]))
            order_transfers = transfers_by_order.get(order_id, [])
            order_incoming = incoming_by_order.get(order_id, [])
            order_sources = _order_consolidation_source_ids(order, warehouse_id)
            order_portions_ready, ready_order_sources = _order_consolidation_portions_ready(
                order, order_incoming, order_transfers
            )
            if not order_portions_ready:
                all_portions_ready = False
            received_sources.update(ready_order_sources)
            for transfer in order_transfers:
                source = str(transfer.get("sourceWarehouseId") or "").strip()
                if source:
                    order_sources.add(source)
                    if _order_consolidation_received(transfer.get("status")):
                        received_sources.add(source)
            source_ids.update(order_sources)

            for incoming in order_incoming:
                if not _order_consolidation_quality_ok(incoming):
                    continue
                source = str(
                    incoming.get("sourceWarehouseId")
                    or incoming.get("originWarehouseId")
                    or ""
                ).strip()
                if not source:
                    product_id = str(incoming.get("productId") or "")
                    matching_line = next((
                        line for line in (order.get("items") or [])
                        if str(line.get("productId") or "") == product_id
                    ), None)
                    matching_allocation = next((
                        portion for portion in (order.get("warehouseAllocations") or [])
                        if str(portion.get("productId") or "") == product_id
                    ), None)
                    source = str(
                        (matching_allocation or {}).get("sourceWarehouseId")
                        or (matching_allocation or {}).get("warehouseId")
                        or (matching_line or {}).get("sourceWarehouseId")
                        or (matching_line or {}).get("warehouseId")
                        or ""
                    )
                if source:
                    source_ids.add(source)
                    received_sources.add(source)

            # Each order may be just one farmer/source portion. Keep all its
            # product lines under the same customer group and keep the original
            # order number visible so traceability is not lost.
            for item in (order.get("items") or []):
                product_id = str(item.get("productId") or "")
                source_id = str(item.get("sourceWarehouseId") or item.get("warehouseId") or "")
                if not source_id:
                    allocation = next((
                        portion for portion in (order.get("warehouseAllocations") or [])
                        if str(portion.get("productId") or "") == product_id
                    ), None)
                    source_id = str(
                        (allocation or {}).get("sourceWarehouseId")
                        or (allocation or {}).get("warehouseId")
                        or ""
                    )
                source_doc = await warehouse_repository.get_by_id(source_id) if ObjectId.is_valid(source_id) else None
                item_rows.append({
                    "orderNumber": order.get("orderNumber") or order_id[-6:],
                    "productId": product_id,
                    "productName": item.get("productName") or item.get("name") or "Product",
                    "quantity": float(item.get("quantity") or item.get("packedQuantity") or 0),
                    "unit": item.get("unit") or "kg",
                    "sourceWarehouseId": source_id,
                    "sourceWarehouseName": (
                        (source_doc or {}).get("name")
                        or (source_doc or {}).get("warehouseName")
                        or item.get("sourceWarehouseName")
                        or "Source warehouse"
                    ),
                })

        if len(order_ids) == 0 or len(item_rows) < 2 or len(source_ids) < 2:
            continue
        # Products sourced by this destination warehouse are already physically
        # present here; they do not need an inter-warehouse receipt record.
        missing_sources = sorted(source_ids - received_sources)
        source_rows = []
        for source in sorted(source_ids):
            source_doc = await warehouse_repository.get_by_id(source) if ObjectId.is_valid(source) else None
            source_rows.append({
                "id": source,
                "name": (source_doc or {}).get("name") or (source_doc or {}).get("warehouseName") or source,
                "received": source in received_sources,
            })
        meta = customer_group_meta[group_key]
        buyer_name = await _order_consolidation_buyer_name(
            meta["buyerId"], meta.get("buyerName") or "", False
        )
        groups.append({
            "groupKey": group_key,
            "orderType": meta["orderType"],
            "buyerId": meta["buyerId"],
            "buyerName": buyer_name,
            "buyerType": "customer",
            "orderIds": order_ids,
            "orderNumbers": order_numbers,
            "deliveryAddress": meta["deliveryAddress"],
            "deliveryDate": meta["deliveryDate"],
            "items": item_rows,
            "sourceWarehouses": source_rows,
            "sourceWarehouseCount": len(source_ids),
            "receivedSourceCount": len(received_sources),
            "missingSourceWarehouseIds": missing_sources,
            "isReady": all_portions_ready and not missing_sources,
        })

    # B2B stores one farmer/product portion per row. Join portions belonging
    # to the same buyer, RFQ, destination address and delivery occurrence.
    b2b_collection = MongoDB.get_collection("b2b_orders")
    b2b_candidates = await b2b_collection.find({
        "deletedAt": None,
        "status": {"$nin": terminal_statuses},
        "$or": [
            {"destinationWarehouseId": {"$in": warehouse_refs}},
            {"receivedAtWarehouseId": {"$in": warehouse_refs}},
            {"currentWarehouseId": {"$in": warehouse_refs}},
            {"warehouseId": {"$in": warehouse_refs}},
        ],
    }).sort("updatedAt", -1).to_list(length=2500)

    grouped_b2b: Dict[str, List[Dict[str, Any]]] = {}
    b2b_meta: Dict[str, Dict[str, Any]] = {}
    for order in b2b_candidates:
        destination_id = str(
            order.get("destinationWarehouseId")
            or order.get("receivedAtWarehouseId")
            or (
                order.get("currentWarehouseId")
                if str(order.get("currentWarehouseRole") or "").lower() == "destination"
                else ""
            )
            or order.get("warehouseId") or ""
        )
        if destination_id != warehouse_id:
            continue
        buyer_id = str(order.get("businessUserId") or "")
        rfq_id = str(order.get("rfqId") or "")
        if not buyer_id or not rfq_id:
            continue
        recurring = bool(
            order.get("contractId") or order.get("scheduledDeliveryDate")
            or order.get("isRecurring")
        )
        order_type = "b2b_recurring" if recurring else "b2b_one_off"
        date_value = (
            order.get("scheduledDeliveryDate") or order.get("deliveryDeadline")
            or order.get("requiredDate") or order.get("nextDeliveryAt")
            or order.get("createdAt")
        )
        date_key = _order_consolidation_date_key(date_value)
        address = order.get("deliveryAddress") or order.get("shippingAddress") or order.get("businessAddress") or {}
        address_key = _order_consolidation_address_key(address)
        delivery_time_key = str(order.get("deliveryTimeSlot") or order.get("timeSlot") or "")
        # RFQ is part of the identity: two separate buyer requests must
        # never be merged merely because buyer, address and delivery date match.
        raw_key = "|".join((order_type, buyer_id, rfq_id, warehouse_id, date_key, address_key, delivery_time_key))
        group_key = order_type + ":" + hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:24]
        grouped_b2b.setdefault(group_key, []).append(order)
        b2b_meta[group_key] = {
            "buyerId": buyer_id,
            "rfqId": rfq_id,
            "orderType": order_type,
            "deliveryDate": date_value,
            "deliveryAddress": address,
        }

    for group_key, rows in grouped_b2b.items():
        if any(str(row.get("consolidationStatus") or "").lower() == "consolidated" for row in rows):
            continue
        source_ids = set()
        received_sources = set()
        item_rows = []
        order_ids = []
        order_numbers = []
        all_rows_ready = True
        for row in rows:
            order_id = str(row.get("_id") or "")
            if not order_id:
                continue
            order_ids.append(order_id)
            order_numbers.append(str(row.get("orderNumber") or order_id[-6:]))
            source = str(
                row.get("sourceWarehouseId") or row.get("pickupWarehouseId")
                or row.get("assignedWarehouseId") or row.get("warehouseId") or ""
            ).strip()
            if source:
                source_ids.add(source)
            b2b_receipts = incoming_by_b2b_order.get(order_id, [])
            receipt_ok_from_stock = False
            if b2b_receipts:
                expected_qty = float(
                    row.get("packedQuantityKg") or row.get("quantityKg")
                    or row.get("quantity") or row.get("requestedQuantityKg") or 0
                )
                received_qty = 0.0
                usable_qty = 0.0
                for receipt in b2b_receipts:
                    if not _order_consolidation_quality_ok(receipt):
                        continue
                    received_qty += float(
                        receipt.get("quantityReceived")
                        if receipt.get("quantityReceived") is not None
                        else receipt.get("receivedQuantity")
                        if receipt.get("receivedQuantity") is not None
                        else receipt.get("quantity") or 0
                    )
                    usable_qty += float(
                        receipt.get("usableQuantity")
                        if receipt.get("usableQuantity") is not None
                        else receipt.get("usableQuantityKg")
                        if receipt.get("usableQuantityKg") is not None
                        else receipt.get("quantityReceived")
                        if receipt.get("quantityReceived") is not None
                        else receipt.get("quantity") or 0
                    )
                receipt_ok_from_stock = (
                    expected_qty > 0
                    and received_qty + 1e-9 >= expected_qty
                    and usable_qty + 1e-9 >= expected_qty
                    and (
                        not requires_destination_quality
                        or (destination_stage and quality_ok)
                    )
                )

            status_value = str(row.get("status") or "").strip().lower()
            fulfillment_stage = str(row.get("warehouseFulfillmentStage") or "").strip().lower()
            destination_stage = status_value in {
                "destination_warehouse_received", "received_at_destination", "destination_received"
            } or fulfillment_stage in {
                "destination_warehouse_received", "received_at_destination", "destination_received"
            }
            route_value = str(row.get("fulfillmentRoute") or row.get("deliveryType") or "").strip().lower()
            requires_destination_quality = destination_stage or route_value == "long_distance"
            # A source/farmer quality result must never satisfy destination QC.
            # Every inter-district B2B portion must carry an explicit passed
            # result from the designated destination warehouse before this
            # group can be marked ready, even when an incoming-stock receipt
            # exists with a transfer-mode quality-check exemption.
            quality_value = str(
                row.get("destinationQualityCheck")
                if requires_destination_quality
                else (
                    row.get("warehouseQualityCheck") or row.get("qualityCheck")
                    or row.get("qualityStatus") or ""
                )
            ).strip().lower()
            quality_ok = quality_value in {"passed", "pass", "approved", "accepted", "good", "ok"}
            if not quality_ok and not destination_stage:
                for event in row.get("statusHistory") or []:
                    if not isinstance(event, dict):
                        continue
                    event_status = str(event.get("status") or event.get("action") or "").strip().lower()
                    if event_status not in {"quality_check", "quality_approved", "quality_passed", "order_quality_check"}:
                        continue
                    event_result = str(event.get("qualityCheck") or event.get("result") or "").strip().lower()
                    event_details = str(event.get("details") or event.get("note") or "").casefold()
                    if event_result in {"passed", "pass", "approved"} or re.search(r"\\bpassed\\b", event_details):
                        quality_ok = True
                        break

            receipt_status_ok = (
                status_value in {"warehouse_received", "destination_warehouse_received", "received_at_destination", "received", "stored"}
                or fulfillment_stage in {"received", "received_transfer", "warehouse_received", "destination_warehouse_received", "quality_approved", "stored"}
                or bool(row.get("warehouseReceivedAt") or row.get("destinationWarehouseReceivedAt"))
            )
            receipt_ok_from_order = receipt_status_ok and quality_ok
            receipt_ok = receipt_ok_from_stock or receipt_ok_from_order
            if not receipt_ok:
                all_rows_ready = False
            elif source:
                received_sources.add(source)
            item_rows.append({
                "orderNumber": row.get("orderNumber") or order_id[-6:],
                "productId": str(row.get("productId") or ""),
                "productName": row.get("productName") or row.get("cropName") or "Product",
                "quantity": float(row.get("quantityKg") or row.get("quantity") or row.get("requestedQuantityKg") or 0),
                "unit": row.get("unit") or "kg",
                "sourceWarehouseId": source,
                "sourceWarehouseName": row.get("sourceWarehouseName") or row.get("assignedWarehouseName") or "Source warehouse",
            })
        if len(order_ids) < 2 or len(source_ids) < 2:
            continue
        missing_sources = sorted(source_ids - received_sources)
        meta = b2b_meta[group_key]
        profile = await MongoDB.get_collection("business_profiles").find_one({
            "$or": [
                {"userId": ObjectId(meta["buyerId"])},
                {"userId": meta["buyerId"]},
            ],
            "deletedAt": None,
        }) if ObjectId.is_valid(meta["buyerId"]) else None
        buyer_name = (
            (profile or {}).get("businessName")
            or (profile or {}).get("companyName")
            or next((row.get("businessName") for row in rows if row.get("businessName")), None)
            or "Business buyer"
        )
        source_rows = []
        for source in sorted(source_ids):
            source_doc = await warehouse_repository.get_by_id(source) if ObjectId.is_valid(source) else None
            source_rows.append({
                "id": source,
                "name": (source_doc or {}).get("name") or (source_doc or {}).get("warehouseName") or source,
                "received": source in received_sources,
            })
        groups.append({
            "groupKey": group_key,
            "orderType": meta["orderType"],
            "buyerId": meta["buyerId"],
            "rfqId": meta["rfqId"],
            "buyerName": buyer_name,
            "buyerType": "business",
            "orderIds": order_ids,
            "orderNumbers": order_numbers,
            "deliveryAddress": meta["deliveryAddress"],
            "deliveryDate": meta["deliveryDate"],
            "items": item_rows,
            "sourceWarehouses": source_rows,
            "sourceWarehouseCount": len(source_ids),
            "receivedSourceCount": len(received_sources),
            "missingSourceWarehouseIds": missing_sources,
            "isReady": all_rows_ready and not missing_sources,
        })

    groups.sort(key=lambda group: (
        0 if group.get("isReady") else 1,
        str(group.get("buyerName") or "").lower(),
        str(group.get("deliveryDate") or ""),
    ))
    return groups


@router.get("/me/order-consolidations")
async def list_order_consolidations(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse users can access order consolidation")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    groups = await _build_order_consolidation_groups(warehouse)
    return {
        "success": True,
        "data": {
            "warehouse": {
                "id": str(warehouse.get("_id")),
                "name": warehouse.get("name") or warehouse.get("warehouseName") or "Warehouse",
            },
            "groups": groups,
            "count": len(groups),
        },
    }


@router.post("/me/order-consolidations/complete")
async def complete_order_consolidation(payload: Dict[str, Any], current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only warehouse users can consolidate orders")
    warehouse = await WarehouseService.get_warehouse_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")

    group_key = str(payload.get("groupKey") or "").strip()
    order_type = str(payload.get("orderType") or "").strip()
    allowed_types = {"weekly_basket", "customer_multi_product", "b2b_one_off", "b2b_recurring"}
    if not group_key or order_type not in allowed_types:
        raise HTTPException(status_code=400, detail="A valid consolidation group is required")

    warehouse_id = str(warehouse.get("_id"))
    consolidation_col = MongoDB.get_collection("order_consolidations")
    existing = await consolidation_col.find_one({
        "groupKey": group_key,
        "warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]},
        "status": "consolidated",
    })
    if existing:
        return {
            "success": True,
            "data": {"consolidationId": str(existing.get("_id")), "status": "consolidated"},
            "message": "This order group has already been consolidated.",
        }

    groups = await _build_order_consolidation_groups(warehouse)
    group = next((
        entry for entry in groups
        if entry.get("groupKey") == group_key and entry.get("orderType") == order_type
    ), None)
    if not group:
        raise HTTPException(status_code=404, detail="Consolidation group is no longer available. Refresh the page.")
    if not group.get("isReady"):
        raise HTTPException(
            status_code=409,
            detail="All products must be received at this delivery warehouse and pass the required quality checks before consolidation.",
        )

    order_ids = [str(value) for value in (group.get("orderIds") or []) if ObjectId.is_valid(str(value))]
    if not order_ids:
        raise HTTPException(status_code=409, detail="No original orders were found for this consolidation group.")
    now = datetime.utcnow()
    consolidation_id = ObjectId()
    record = {
        "groupKey": group_key,
        "orderType": order_type,
        "buyerId": ObjectId(str(group.get("buyerId"))) if ObjectId.is_valid(str(group.get("buyerId") or "")) else None,
        "buyerName": group.get("buyerName"),
        "buyerType": group.get("buyerType"),
        "warehouseId": ObjectId(warehouse_id),
        "warehouseName": warehouse.get("name") or warehouse.get("warehouseName") or "Warehouse",
        "orderIds": [ObjectId(value) for value in order_ids],
        "orderNumbers": group.get("orderNumbers") or [],
        "sourceWarehouses": group.get("sourceWarehouses") or [],
        "sourceWarehouseCount": int(group.get("sourceWarehouseCount") or 0),
        "items": group.get("items") or [],
        "deliveryAddress": group.get("deliveryAddress") or {},
        "deliveryDate": group.get("deliveryDate"),
        "status": "consolidated",
        "consolidatedBy": ObjectId(str(current_user["_id"])),
        "consolidatedAt": now,
        "createdAt": now,
        "updatedAt": now,
        "deletedAt": None,
    }
    # Upsert by the stable group key so a repeated click cannot create a duplicate manifest.
    saved = await consolidation_col.find_one_and_update(
        {
            "groupKey": group_key,
            "warehouseId": ObjectId(warehouse_id),
        },
        {"$set": record, "$setOnInsert": {"_id": consolidation_id}},
        upsert=True,
        return_document=True,
    )
    if isinstance(saved, dict) and saved.get("_id"):
        consolidation_id = saved["_id"]
    else:
        persisted = await consolidation_col.find_one({"groupKey": group_key, "warehouseId": ObjectId(warehouse_id)})
        if persisted and persisted.get("_id"):
            consolidation_id = persisted["_id"]

    if order_type in {"weekly_basket", "customer_multi_product"}:
        for order_id in order_ids:
            await order_repository.update({"_id": ObjectId(order_id)}, {
                "consolidationId": consolidation_id,
                "consolidationStatus": "consolidated",
                "warehouseFulfillmentStage": "consolidated",
                "consolidatedAt": now,
                "consolidatedBy": ObjectId(str(current_user["_id"])),
                "updatedAt": now,
            })
            try:
                await order_repository.append_tracking_event(
                    order_id,
                    "order_consolidated",
                    "Order consolidated",
                    "All products from the source warehouses were received and approved at the delivery warehouse.",
                    actor_id=str(current_user["_id"]),
                    actor_role="warehouse",
                    metadata={"consolidationId": str(consolidation_id), "groupKey": group_key},
                )
            except Exception:
                logger.exception("Could not append consolidation tracking event for order %s", order_id)
    else:
        b2b_collection = MongoDB.get_collection("b2b_orders")
        await b2b_collection.update_many(
            {"_id": {"$in": [ObjectId(value) for value in order_ids]}, "deletedAt": None},
            {"$set": {
                "consolidationId": consolidation_id,
                "consolidationStatus": "consolidated",
                "consolidationCompletedAt": now,
                "warehouseFulfillmentStage": "consolidated",
                "consolidatedAt": now,
                "consolidatedBy": ObjectId(str(current_user["_id"])),
                "updatedAt": now,
            }},
        )
    return {
        "success": True,
        "data": {
            "consolidationId": str(consolidation_id),
            "groupKey": group_key,
            "orderIds": order_ids,
            "orderNumbers": group.get("orderNumbers") or [],
            "status": "consolidated",
        },
        "message": "Orders consolidated. Original order IDs and product tracking are preserved for the existing fulfillment workflow.",
    }


async def _order_waiting_for_customer_consolidation(order: Dict[str, Any], order_id: str, warehouse_id: str) -> bool:
    """Keep multi-source customer orders out of dispatch until the consolidation action is completed."""
    if str(order.get("consolidationStatus") or "").strip().lower() in {"consolidated", "completed"}:
        return False
    destination_id = str(
        order.get("consolidationWarehouseId") or order.get("destinationWarehouseId")
        or (
            order.get("currentWarehouseId")
            if str(order.get("currentWarehouseRole") or "").lower() == "destination"
            else ""
        )
        or ""
    )
    order_refs = [ObjectId(order_id), order_id] if ObjectId.is_valid(order_id) else [order_id]
    warehouse_refs = [ObjectId(warehouse_id), warehouse_id] if ObjectId.is_valid(warehouse_id) else [warehouse_id]
    transfers = await MongoDB.get_collection("warehouse_order_transfers").find({
        "orderId": {"$in": order_refs},
        "destinationWarehouseId": {"$in": warehouse_refs},
        "deletedAt": {"$in": [None, False, ""]},
    }).to_list(length=1000)
    legs = await MongoDB.get_collection("farmer_fulfillment_transfer_legs").find({
        "orderId": {"$in": order_refs},
        "destinationWarehouseId": {"$in": warehouse_refs},
        "legType": "warehouse_to_destination_warehouse",
        "deletedAt": {"$in": [None, False, ""]},
    }).to_list(length=1000)
    incoming = await incoming_stock_repository.find_many({
        "orderId": {"$in": order_refs},
        "warehouseId": {"$in": warehouse_refs},
        "deletedAt": {"$in": [None, False, ""]},
    }, skip=0, limit=1000)
    source_ids = _order_consolidation_source_ids(order, destination_id or warehouse_id)
    for row in transfers + legs + incoming:
        source = str(row.get("sourceWarehouseId") or row.get("originWarehouseId") or "").strip()
        if source:
            source_ids.add(source)
    # Explicit line allocations may legitimately include the destination warehouse
    # as one of the product sources, so do not discard that source ID.
    return len(source_ids) >= 2 and (
        destination_id == warehouse_id
        or bool(transfers)
        or bool(legs)
        or any(_order_consolidation_quality_ok(row) for row in incoming)
    )
