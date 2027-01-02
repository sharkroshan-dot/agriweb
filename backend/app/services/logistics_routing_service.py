from __future__ import annotations

from typing import Any, Dict, Optional, Tuple
from datetime import datetime
from math import isfinite
from bson import ObjectId
from app.database.mongodb import MongoDB
from app.services.warehouse_collection_service import (
    ensure_collection_job,
    normalize_collection_district,
)
from app.services.notification_service import NotificationService
from app.schemas.notification import NotificationPriority, NotificationType


def warehouse_district(warehouse: Dict[str, Any]) -> str:
    """Resolve the registered district across supported warehouse field shapes."""
    address = warehouse.get("address") or warehouse.get("warehouseAddress") or {}
    location = warehouse.get("location") or warehouse.get("coordinates") or {}
    address = address if isinstance(address, dict) else {}
    location = location if isinstance(location, dict) else {}
    for value in (
        warehouse.get("district"),
        warehouse.get("districtName"),
        warehouse.get("district_name"),
        address.get("district"),
        address.get("districtName"),
        address.get("district_name"),
        address.get("city"),
        address.get("town"),
        location.get("district"),
        location.get("districtName"),
        location.get("district_name"),
        warehouse.get("city"),
        warehouse.get("town"),
    ):
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def is_packed_farmer_order(order: Dict[str, Any]) -> bool:
    """Use one packing rule across the delivery map and routing service.

    A normalized packed/dispatched stage is authoritative. The boolean flag
    supports legacy packed orders whose stage was not migrated. String values
    are parsed explicitly so values such as "false" are not treated as truthy.
    """
    stage = str(order.get("fulfillmentStage") or "").strip().lower()
    if stage in ("packed", "dispatched"):
        return True

    packing_complete = order.get("packingComplete")
    if packing_complete is True:
        return True
    return str(packing_complete or "").strip().lower() in ("true", "1", "yes")


def _point(value: Any) -> Optional[Tuple[float, float]]:
    """Return validated (latitude, longitude); reject placeholder/null-island points."""
    if not isinstance(value, dict):
        return None
    coords = value.get("coordinates")
    try:
        if isinstance(coords, (list, tuple)) and len(coords) >= 2:
            lat, lng = float(coords[1]), float(coords[0])
        else:
            lat = value.get("lat", value.get("latitude"))
            lng = value.get("lng", value.get("lon", value.get("longitude")))
            if lat is None or lng is None:
                return None
            lat, lng = float(lat), float(lng)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return None
    # MongoDB / legacy forms sometimes use (0, 0) to mean "not geocoded".
    if abs(lat) < 1e-9 and abs(lng) < 1e-9:
        return None
    return lat, lng


async def geocode_address_location(address: Any) -> Optional[Dict[str, Any]]:
    """Resolve a text address to a GeoJSON point using the shared geocoder."""
    if isinstance(address, str):
        address = {"address_line1": address}
    if not isinstance(address, dict):
        return None
    nested = address.get("address") if isinstance(address.get("address"), dict) else {}
    def pick(*keys):
        for source in (address, nested):
            for key in keys:
                value = source.get(key)
                if value is not None and str(value).strip():
                    return str(value).strip()
        return ""
    # Taluk is the key service-area locality for Local Hub routing. Include
    # it explicitly in the geocoding query so a district-centre coordinate is
    # not returned when the customer/hub is actually in a different Taluk.
    taluk = pick("taluk", "talukName", "taluk_name", "taluka", "subDistrict", "sub_district", "tehsil", "mandal")
    locality = pick("locality", "city", "town", "village", "area") or taluk
    district = pick("district", "districtName", "district_name")
    city_parts = []
    for value in (locality, taluk, district):
        if value and value.casefold() not in {part.casefold() for part in city_parts}:
            city_parts.append(value)
    city_query = ", ".join(city_parts)
    # Include both locality and district in the geocoder query. Older checkout
    # records often put the locality in "city" and keep the actual district in
    # a separate field; using only the first value can geocode to the wrong
    # town or return an unusable city-centre fallback.
    query = {
        "address_line1": pick("addressLine1", "address_line1", "street", "address"),
        "address_line2": pick("addressLine2", "address_line2", "landmark"),
        "city": city_query,
        "state": pick("state", "stateName"),
        "zip_code": pick("zipCode", "zip_code", "pincode", "postalCode", "postal_code"),
        "country": pick("country") or "India",
    }
    if not any(query.values()):
        return None
    try:
        from app.services.order_service import geocode_address
        point = await geocode_address(query)
        if not point or _point(point) is None:
            return None
        return point
    except Exception:
        return None


def distance_km(a: Any, b: Any) -> Optional[float]:
    from math import radians, sin, cos, asin, sqrt
    pa, pb = _point(a), _point(b)
    if not pa or not pb:
        return None
    lat1, lon1, lat2, lon2 = map(radians, [pa[0], pa[1], pb[0], pb[1]])
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    return round(6371.0088 * 2 * asin(sqrt(h)), 2)


def classify_farmer_fulfillment_route(
    route_distance_km: Optional[float],
    threshold_km: float,
    source_district: str,
    destination_district: str,
    direct_delivery_configured: bool,
    is_multi_warehouse: bool = False,
) -> str:
    """Compare districts first; only same-district orders use verified distance."""
    if is_multi_warehouse:
        return "multi_warehouse"

    # Normalize known Taluk/town aliases to their registered parent district.
    # District ownership decides the route before distance or optional address
    # completeness is considered.
    source = normalize_collection_district(source_district)
    destination = normalize_collection_district(destination_district)

    if source and destination and source != destination:
        return "inter_district"
    if not source or not destination:
        return "needs_location"

    # Same-district orders require an actual, plausible warehouse-to-customer
    # distance. Missing, negative, non-finite, or implausible values must not
    # silently become a Local Hub route.
    try:
        distance = float(route_distance_km)
    except (TypeError, ValueError):
        return "needs_location"
    if not isfinite(distance) or distance < 0 or distance > 1000:
        return "needs_location"

    try:
        threshold = float(threshold_km)
    except (TypeError, ValueError):
        threshold = 15.0
    if not isfinite(threshold) or threshold <= 0:
        threshold = 15.0

    # Whether direct delivery is configured controls available actions, not
    # classification. At exactly 15 km the order remains Nearby.
    return "nearby" if distance <= threshold else "same_district"


def farmer_receipts_quality_approved(receipts: list[Dict[str, Any]]) -> bool:
    """Require a complete physical receipt and an explicit passing QC result per line."""
    if not receipts:
        return False

    approved_values = {"passed", "pass", "approved", "accepted", "good", "ok"}
    for row in receipts:
        status = str(row.get("status") or "").strip().lower()
        quality = str(row.get("qualityCheck") or row.get("quality_check") or row.get("qualityStatus") or "").strip().lower()
        if status not in {"received", "stored"} or quality not in approved_values:
            return False

        expected_value = next(
            (row.get(key) for key in ("quantity", "expectedQuantity", "plannedQuantity", "declaredQuantity") if row.get(key) is not None),
            0,
        )
        received_value = next(
            (row.get(key) for key in (
                "quantityReceived", "receivedQuantity", "actualQuantityReceived",
                "actualReceivedQuantity", "receivedQty", "usableQuantity",
            ) if row.get(key) is not None),
            expected_value,
        )
        try:
            expected = float(expected_value or 0)
            received = float(received_value or 0)
        except (TypeError, ValueError):
            return False
        if expected < 0 or received + 1e-9 < expected:
            return False

    return True


async def nearest_warehouse(origin: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    docs = await MongoDB.get_collection("warehouses").find({
        "deletedAt": None,
        "$or": [
            {
                "status": {"$regex": "^(active|approved|operational)$", "$options": "i"},
                "isActive": {"$ne": False},
            },
            {
                "isActive": True,
                "$or": [
                    {"status": {"$exists": False}},
                    {"status": None},
                ],
            },
        ],
    }).to_list(length=100)
    candidates = []
    for doc in docs:
        d = distance_km(origin, doc.get("location") or doc.get("coordinates"))
        if d is not None:
            candidates.append((d, doc))
    candidates.sort(key=lambda x: x[0])
    return candidates[0][1] if candidates else None


def _routing_local_hub_district(hub: Dict[str, Any]) -> str:
    address = hub.get("address") if isinstance(hub.get("address"), dict) else {}
    nested = address.get("address") if isinstance(address.get("address"), dict) else {}
    location = hub.get("location") if isinstance(hub.get("location"), dict) else {}
    raw = next((value for value in (
        hub.get("district"), hub.get("districtName"), hub.get("district_name"),
        address.get("district"), address.get("districtName"), address.get("district_name"),
        nested.get("district"), nested.get("districtName"),
        location.get("district"), location.get("districtName"),
    ) if value is not None and str(value).strip()), "")
    return normalize_collection_district(raw)


def _routing_local_hub_available_capacity(hub: Dict[str, Any]) -> float:
    for key in ("availableCapacity", "available_capacity", "remainingCapacity", "capacityAvailable"):
        if hub.get(key) is not None:
            try:
                return max(0.0, float(hub.get(key)))
            except (TypeError, ValueError):
                return 0.0
    total = next((hub.get(key) for key in (
        "storageCapacity", "capacity", "totalCapacity", "capacityKg",
        "maxCapacity", "maxCapacityKg",
    ) if hub.get(key) is not None), None)
    try:
        used = float(
            hub.get("usedCapacity") or hub.get("occupiedCapacity")
            or hub.get("reservedCapacity") or 0
        )
        return max(0.0, float(total) - used) if total is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


async def _routing_local_hub_reserved_capacity(
    hub: Dict[str, Any],
    exclude_order_id: Optional[str] = None,
) -> float:
    """Calculate active transfer reservations for this Local Hub, once per order."""
    hub_id = str(hub.get("_id") or "")
    if not ObjectId.is_valid(hub_id):
        return 0.0
    hub_ref = ObjectId(hub_id)
    rows = await MongoDB.get_collection("farmer_fulfillment_hub_transfers").find({
        "$and": [
            {"$or": [
                {"localHubId": {"$in": [hub_ref, hub_id]}},
                {"hubId": {"$in": [hub_ref, hub_id]}},
            ]},
            {"status": {"$in": [
                "awaiting_team_assignment", "assigned", "started",
                "in_transit", "arrived_at_hub",
            ]}},
            {"deletedAt": {"$in": [None, False, ""]}},
        ]
    }).sort("updatedAt", -1).to_list(length=2000)
    seen_orders = set()
    reserved_quantity = 0.0
    for row in rows:
        order_ref = str(row.get("orderId") or row.get("orderNumber") or row.get("_id") or "")
        if not order_ref or order_ref in seen_orders:
            continue
        seen_orders.add(order_ref)
        if exclude_order_id and order_ref == str(exclude_order_id):
            continue
        try:
            reserved_quantity += max(0.0, float(row.get("quantity") or 0))
        except (TypeError, ValueError):
            continue
    return reserved_quantity


async def local_hub_is_eligible_for_destination(
    destination: Dict[str, Any],
    hub: Optional[Dict[str, Any]],
    quantity: float = 0,
    destination_district: Optional[str] = None,
    exclude_order_id: Optional[str] = None,
) -> bool:
    """Validate a selected Local Hub against the same rules as automatic matching."""
    if not isinstance(hub, dict) or hub.get("deletedAt") not in (None, False, ""):
        return False
    facility_type = str(hub.get("facilityType") or "").strip().lower().replace("-", "_").replace(" ", "_")
    is_local_hub = hub.get("isLocalFulfillmentHub") is True or facility_type in {"local_hub", "localhub"}
    if not is_local_hub:
        return False
    status = str(hub.get("status") or "").strip().lower()
    approval = str(hub.get("approvalStatus") or "").strip().lower()
    approved = approval in {"approved", "active"} or hub.get("isApproved") is True or (
        bool(hub.get("managerId")) and not approval and hub.get("isApproved") is not False
    )
    active = hub.get("isActive") is True or status in {"active", "approved", "operational"}
    if hub.get("isActive") is False or not active or not approved:
        return False

    expected_district = normalize_collection_district(destination_district)
    hub_district = _routing_local_hub_district(hub)
    if not expected_district or not hub_district or hub_district != expected_district:
        return False

    distance = distance_km(destination, hub.get("location") or hub.get("coordinates"))
    if distance is None:
        return False
    try:
        service_radius = float(next((hub.get(key) for key in (
            "serviceRadiusKm", "service_radius_km", "pickupRadiusKm",
            "deliveryRadiusKm", "coverageRadiusKm", "serviceRadius",
            "pickupRadius", "deliveryRadius", "radiusKm",
        ) if hub.get(key) not in (None, "")), 15))
    except (TypeError, ValueError):
        return False
    if not isfinite(service_radius) or service_radius <= 0 or distance > service_radius:
        return False

    try:
        requested_quantity = max(0.0, float(quantity or 0))
    except (TypeError, ValueError):
        return False
    reserved_capacity = await _routing_local_hub_reserved_capacity(hub, exclude_order_id)
    remaining_capacity = max(0.0, _routing_local_hub_available_capacity(hub) - reserved_capacity)
    return remaining_capacity + 1e-9 >= requested_quantity


async def nearest_local_hub(
    destination: Dict[str, Any],
    quantity: float = 0,
    require_capacity: bool = True,
    destination_district: Optional[str] = None,
    exclude_order_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Return the nearest active, approved hub in the customer's district/service radius."""
    # Local Hubs created from Warehouse > Manage Local Hubs are stored in
    # the warehouses collection. Older deployments also have fulfillment_hubs.
    # Read both schemas so every warehouse-created hub can participate in the
    # same validated automatic/manual destination workflow.
    docs = await MongoDB.get_collection("fulfillment_hubs").find({
        "deletedAt": {"$in": [None, False, ""]},
    }).to_list(length=500)
    warehouse_hubs = await MongoDB.get_collection("warehouses").find({
        "deletedAt": {"$in": [None, False, ""]},
        "$or": [
            {"facilityType": {"$in": ["local_hub", "localhub"]}},
            {"isLocalFulfillmentHub": True},
        ],
    }).to_list(length=500)
    by_id = {}
    for doc in docs + warehouse_hubs:
        if doc.get("_id") is not None:
            by_id[str(doc["_id"])] = doc
    docs = [doc for doc in by_id.values() if (
        (doc.get("isLocalFulfillmentHub") is True
         or str(doc.get("facilityType") or "").strip().lower().replace("-", "_").replace(" ", "_") in {"local_hub", "localhub"})
        and doc.get("isActive") is not False
        and str(doc.get("status") or "active").strip().lower() in {"active", "approved", "operational"}
        and (
            str(doc.get("approvalStatus") or "").strip().lower() in {"approved", "active"}
            or doc.get("isApproved") is True
            or (bool(doc.get("managerId")) and not doc.get("approvalStatus") and doc.get("isApproved") is not False)
        )
    )]
    candidates = []
    for doc in docs:
        if destination_district:
            if not await local_hub_is_eligible_for_destination(
                destination, doc, quantity, destination_district, exclude_order_id
            ):
                continue
        else:
            # Legacy callers without a district retain the previous contract.
            # All warehouse Local Hub handoff paths pass the customer district.
            distance = distance_km(destination, doc.get("location") or doc.get("coordinates"))
            if distance is None or (require_capacity and _routing_local_hub_available_capacity(doc) < quantity):
                continue
        d = distance_km(destination, doc.get("location") or doc.get("coordinates"))
        if d is not None:
            candidates.append((d, doc))
    candidates.sort(key=lambda x: x[0])
    return candidates[0][1] if candidates else None



async def allocate_farmer_fulfillment_warehouses(
    order: Dict[str, Any],
    origin: Optional[Dict[str, Any]],
    destination: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Split one already-packed farmer order across suitable warehouses.

    The customer still owns one order. Warehouse allocations are internal
    transfer legs only; no warehouse packing task is created.
    """
    warehouses = await MongoDB.get_collection("warehouses").find({
        "deletedAt": None,
        "$or": [
            {
                "status": {"$regex": "^(active|approved|operational)$", "$options": "i"},
                "isActive": {"$ne": False},
            },
            {
                "isActive": True,
                "$or": [
                    {"status": {"$exists": False}},
                    {"status": None},
                ],
            },
        ],
    }).to_list(length=200)

    if not warehouses:
        raise ValueError("No active warehouses are available for farmer fulfillment transfer.")

    # Allocation uses live inventory-derived capacity, not stale warehouse profile values.
    for warehouse in warehouses:
        try:
            from app.repositories.warehouse_repository import warehouse_repository
            await warehouse_repository.sync_capacity_usage(str(warehouse["_id"]))
            refreshed = await warehouse_repository.get_by_id(str(warehouse["_id"]))
            if refreshed:
                warehouse.update(refreshed)
        except Exception:
            continue

    item_lines = []
    for item in order.get("items") or []:
        qty = float(item.get("quantity") or 0)
        if qty <= 0:
            continue
        item_lines.append({
            "productId": item.get("productId"),
            "variantId": item.get("variantId"),
            "productName": item.get("productName") or item.get("name") or "Product",
            "quantity": qty,
            "unit": item.get("unit") or "kg",
            "batchNumber": item.get("batchNumber"),
        })

    if not item_lines:
        raise ValueError("Farmer fulfillment order has no transferable packed items.")

    def capacity(w: Dict[str, Any]) -> float:
        total = float(w.get("totalCapacity") or 0)
        used = float(w.get("usedCapacity") or 0)
        # A warehouse with no configured capacity must not become an
        # unlimited fallback. Only explicit positive capacity is eligible.
        if total <= 0:
            return 0.0
        return max(0.0, total - used)

    scored = []
    for warehouse in warehouses:
        point = warehouse.get("location") or warehouse.get("coordinates")
        farm_distance = distance_km(origin, point) if origin and point else None
        customer_distance = distance_km(destination, point) if destination and point else None
        score = (farm_distance or 10**6) + (customer_distance or 10**6) * 0.75
        scored.append((score, farm_distance or 10**6, warehouse))
    scored.sort(key=lambda x: (x[0], x[1]))

    allocations = []
    for line in item_lines:
        remaining = float(line["quantity"])
        for _, _, warehouse in scored:
            if remaining <= 1e-9:
                break
            available = capacity(warehouse)
            already_allocated = sum(
                float(a["quantity"])
                for a in allocations
                if str(a["warehouseId"]) == str(warehouse["_id"])
            )
            take = min(remaining, max(0.0, available - already_allocated))
            if take <= 1e-9:
                continue
            allocations.append({
                "warehouseId": warehouse["_id"],
                "warehouseName": warehouse.get("name") or warehouse.get("warehouseName") or "Warehouse",
                "productId": line["productId"],
                "variantId": line["variantId"],
                "productName": line["productName"],
                "quantity": round(take, 3),
                "unit": line["unit"],
                "batchNumber": line.get("batchNumber"),
            })
            remaining -= take
        if remaining > 1e-9:
            raise ValueError(
                f"Insufficient warehouse transfer capacity for {line['productName']}: "
                f"{remaining:g} {line['unit']} still needs a warehouse."
            )

    warehouse_ids = []
    for allocation in allocations:
        wid = str(allocation["warehouseId"])
        if wid not in warehouse_ids:
            warehouse_ids.append(wid)

    # Prefer a dedicated consolidation warehouse that is not one of the source
    # warehouses. If none is configured, the best source warehouse becomes the
    # consolidation point so the order never gets stuck waiting for a missing
    # resource.
    consolidation_candidates = [
        w for _, _, w in scored
        if str(w["_id"]) not in warehouse_ids and bool(w.get("isConsolidationHub"))
    ]
    if not consolidation_candidates:
        consolidation_candidates = [
            w for _, _, w in scored
            if str(w["_id"]) not in warehouse_ids
        ]
    if not consolidation_candidates:
        consolidation_candidates = [w for _, _, w in scored]
    consolidation = consolidation_candidates[0]

    destination_point = destination or {}
    total_quantity = sum(float(x["quantity"]) for x in allocations)
    local_hub = await nearest_local_hub(destination_point, total_quantity) if destination_point else None

    now = datetime.utcnow()
    transfer_collection = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
    consolidation_collection = MongoDB.get_collection("farmer_fulfillment_consolidations")

    existing = await consolidation_collection.find_one({
        "orderId": order["_id"],
        "deletedAt": None,
    })
    consolidation_id = existing["_id"] if existing else None

    if not consolidation_id:
        consolidation_doc = {
            "orderId": order["_id"],
            "orderNumber": order.get("orderNumber"),
            "farmerId": order.get("farmerId"),
            "sourceWarehouseIds": [ObjectId(x) for x in warehouse_ids],
            "consolidationWarehouseId": consolidation["_id"],
            "consolidationWarehouseName": consolidation.get("name") or consolidation.get("warehouseName") or "Consolidation Hub",
            "localHubId": local_hub["_id"] if local_hub else None,
            "localHubName": local_hub.get("name") if local_hub else None,
            "status": "collecting_from_warehouses",
            "createdAt": now,
            "updatedAt": now,
            "deletedAt": None,
        }
        ins = await consolidation_collection.insert_one(consolidation_doc)
        consolidation_id = ins.inserted_id
    else:
        await consolidation_collection.update_one(
            {"_id": consolidation_id},
            {"$set": {
                "sourceWarehouseIds": [ObjectId(x) for x in warehouse_ids],
                "consolidationWarehouseId": consolidation["_id"],
                "consolidationWarehouseName": consolidation.get("name") or consolidation.get("warehouseName") or "Consolidation Hub",
                "localHubId": local_hub["_id"] if local_hub else None,
                "localHubName": local_hub.get("name") if local_hub else None,
                "updatedAt": now,
            }},
        )

    # Rebuild only open/pending legs for idempotency.
    await transfer_collection.update_many(
        {"orderId": order["_id"], "legType": "warehouse_to_consolidation", "status": {"$in": ["pending", "in_transit"]}, "deletedAt": None},
        {"$set": {"deletedAt": now, "updatedAt": now}},
    )

    for allocation in allocations:
        await transfer_collection.insert_one({
            "orderId": order["_id"],
            "orderNumber": order.get("orderNumber"),
            "consolidationId": consolidation_id,
            "legType": "warehouse_to_consolidation",
            "sourceWarehouseId": allocation["warehouseId"],
            "sourceWarehouseName": allocation["warehouseName"],
            "destinationWarehouseId": consolidation["_id"],
            "destinationWarehouseName": consolidation.get("name") or consolidation.get("warehouseName") or "Consolidation Hub",
            "productId": ObjectId(str(allocation["productId"])) if allocation.get("productId") and ObjectId.is_valid(str(allocation["productId"])) else allocation.get("productId"),
            "variantId": ObjectId(str(allocation["variantId"])) if allocation.get("variantId") and ObjectId.is_valid(str(allocation["variantId"])) else None,
            "productName": allocation["productName"],
            "quantity": allocation["quantity"],
            "unit": allocation["unit"],
            # Every portion starts pending. A source warehouse that is
            # also the consolidation warehouse is marked received there only
            # after its incoming packed shipment has been received and stored.
            "status": "pending",
            "createdAt": now,
            "updatedAt": now,
            "deletedAt": None,
        })
    # A source allocation must never be considered received at the
    # consolidation warehouse merely because the source warehouse stored it.
    # The destination warehouse has an explicit receive action.
    # Create one packed-transfer incoming record per warehouse allocation.
    # These are receiving records, not warehouse packing tasks.
    incoming_collection = MongoDB.get_collection("incoming_stock")
    collection_jobs_by_warehouse: Dict[str, list] = {}
    await incoming_collection.update_many(
        {"orderId": order["_id"], "sourceMode": "farmer_fulfillment_transfer", "deletedAt": None},
        {"$set": {"deletedAt": now, "updatedAt": now}},
    )
    for allocation in allocations:
        wid = ObjectId(str(allocation["warehouseId"]))
        pid = ObjectId(str(allocation["productId"])) if allocation.get("productId") and ObjectId.is_valid(str(allocation["productId"])) else allocation.get("productId")
        vid = ObjectId(str(allocation["variantId"])) if allocation.get("variantId") and ObjectId.is_valid(str(allocation["variantId"])) else None
        incoming_doc = {
            "warehouseId": wid,
            "productId": pid,
            "variantId": vid,
            "productName": allocation.get("productName") or "Product",
            "unit": allocation.get("unit") or "kg",
            "farmerId": ObjectId(str(order.get("farmerId") or order.get("farmer_id"))) if ObjectId.is_valid(str(order.get("farmerId") or order.get("farmer_id") or "")) else None,
            "orderId": order["_id"],
            # Preserve the allocated quantity exactly; farmer-packed orders may
            # contain fractional weights (for example 2.5 kg).
            "quantity": float(allocation["quantity"]),
            "quantityReceived": 0,
            "usableQuantity": 0,
            "qualityCheck": "pending",
            "warehouseTransferType": "packed_order_transfer",
            "packingRequired": False,
            "warehousePackingRequired": False,
            "transferReadyForPickup": True,
            "warehouseTransferReadyForPickup": True,
            "warehouseTransferReadyAt": now,
            # The packed shipment is ready for collection, but is not in
            # physical transit until the collection team marks it collected.
            "readyForPickup": True,
            "readyForPickupAt": now,
            "pickupLocation": origin or order.get("farmLocation") or order.get("originLocation") or order.get("pickupLocation") or {},
            "farmLocation": origin or {},
            "status": "scheduled",
            "sourceMode": "farmer_fulfillment_transfer",
            "consolidationId": consolidation_id,
            "consolidationWarehouseId": consolidation["_id"],
            "batchNumber": allocation.get("batchNumber"),
            "createdAt": now,
            "updatedAt": now,
            "deletedAt": None,
        }
        incoming_result = await incoming_collection.insert_one(incoming_doc)
        incoming_doc["_id"] = incoming_result.inserted_id
        # Create the warehouse-side farm collection task tied to this incoming
        # stock line. It appears in Farm Collection Queue and progresses
        # ready_for_pickup -> team_assigned -> ... -> arrived_warehouse.
        collection_job = await ensure_collection_job(
            incoming_doc,
            collection_type="packed_orders_transfer",
            source_mode="farmer_fulfillment_transfer",
        )
        collection_jobs_by_warehouse.setdefault(str(wid), []).append({
            "incomingStockId": str(incoming_doc["_id"]),
            "collectionJobId": str(collection_job.get("_id")) if collection_job and collection_job.get("_id") else None,
            "productName": allocation.get("productName") or "Product",
            "quantity": float(allocation["quantity"]),
            "unit": allocation.get("unit") or "kg",
        })

    # Notify each assigned warehouse once, after its pickup queue records
    # exist. The warehouse manager still chooses/assigns the collection team;
    # the system never auto-assigns a human pickup team.
    warehouse_by_id = {str(w.get("_id")): w for w in warehouses}
    for warehouse_key, lines in collection_jobs_by_warehouse.items():
        source_warehouse = warehouse_by_id.get(warehouse_key) or {}
        # Older warehouse records may link the manager through userId rather than managerId.
        # Route-time notifications should resolve the same account that warehouse login resolves.
        manager_id = (
            source_warehouse.get("managerId")
            or source_warehouse.get("manager_id")
            or source_warehouse.get("userId")
            or source_warehouse.get("user_id")
        )
        if not manager_id or not ObjectId.is_valid(str(manager_id)):
            import logging
            logging.getLogger(__name__).warning(
                "Skipping farmer-fulfillment pickup notification: warehouse manager ID is missing or invalid",
                extra={"orderId": str(order["_id"]), "warehouseId": warehouse_key},
            )
            continue
        manager_id = str(ObjectId(str(manager_id)))
        item_summary = ", ".join(
            f"{line['productName']} {line['quantity']:g} {line['unit']}"
            for line in lines
        )
        try:
            created_notification = await NotificationService.create_in_app_notification(
                str(manager_id),
                NotificationType.WAREHOUSE,
                f"Packed order #{order.get('orderNumber') or str(order['_id'])} ready for pickup",
                (
                    f"Long-distance Farmer Fulfillment is ready for farm collection. "
                    f"Allocated items: {item_summary}. Open Warehouse → Incoming Stock → "
                    f"Farm Collection Queue and assign a pickup team. The shipment must "
                    f"be physically collected and marked Arrived Warehouse before receiving."
                ),
                data={
                    "type": "farmer_fulfillment_pickup_ready",
                    "orderId": str(order["_id"]),
                    "orderNumber": order.get("orderNumber"),
                    "warehouseId": warehouse_key,
                    "url": "/incoming",
                    "actionUrl": "/incoming",
                    "incomingStockIds": [line["incomingStockId"] for line in lines],
                    "collectionJobIds": [line["collectionJobId"] for line in lines if line["collectionJobId"]],
                    "logisticsMode": "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner",
                },
                priority=NotificationPriority.HIGH,
                mandatory=True,
            )
            if not created_notification:
                import logging
                logging.getLogger(__name__).warning(
                    "Warehouse pickup notification was not persisted",
                    extra={"orderId": str(order["_id"]), "warehouseId": warehouse_key, "managerId": manager_id},
                )
        except Exception:
            # A notification failure must not erase the route or the pickup job.
            import logging
            logging.getLogger(__name__).exception(
                "Failed to notify warehouse manager of farmer-packed pickup",
                extra={"orderId": str(order["_id"]), "warehouseId": warehouse_key},
            )


    return {
        "allocations": allocations,
        "warehouseIds": warehouse_ids,
        "warehouseCount": len(warehouse_ids),
        "consolidationId": str(consolidation_id),
        "consolidationWarehouse": {
            "id": str(consolidation["_id"]),
            "name": consolidation.get("name") or consolidation.get("warehouseName") or "Consolidation Hub",
        },
        "localHub": {
            "id": str(local_hub["_id"]),
            "name": local_hub.get("name") or local_hub.get("hubName") or "Local Fulfillment Hub",
            "address": local_hub.get("address") or "",
            "coordinates": (local_hub.get("location") or {}).get("coordinates")
                or (local_hub.get("coordinates") or {}).get("coordinates") or [],
        } if local_hub else None,
    }

def _normalized_district(value: Any) -> str:
    if isinstance(value, dict):
        value = (
            value.get("district") or value.get("city") or value.get("town")
            or value.get("county") or value.get("name") or ""
        )
    import re
    normalized = " ".join(str(value or "").strip().lower().replace(",", " ").split())
    normalized = re.sub(r"\bdistrict\b", " ", normalized)
    normalized = re.sub(r"[^a-z0-9\s]", " ", normalized)
    return " ".join(normalized.split())


def _order_districts(order: Dict[str, Any]) -> Tuple[str, str]:
    farm = order.get("farmAddress") or order.get("pickupAddress") or {}
    delivery = order.get("deliveryAddress") or {}
    farm_district = _normalized_district(
        order.get("farmDistrict") or order.get("originDistrict") or farm
    )
    delivery_district = _normalized_district(
        delivery.get("district") or order.get("deliveryDistrict") or delivery
    )
    return farm_district, delivery_district


def _warehouse_serves_district(warehouse: Dict[str, Any], district: str) -> bool:
    normalized = _normalized_district(district)
    if not normalized:
        return False
    address_value = warehouse.get("address")
    address = address_value if isinstance(address_value, dict) else {}
    location_value = warehouse.get("location")
    location = location_value if isinstance(location_value, dict) else {}
    nested_address = address.get("address") if isinstance(address.get("address"), dict) else {}
    nested_location_address = location.get("address") if isinstance(location.get("address"), dict) else {}

    # Current warehouse settings use address: Dict[str, str] and serviceAreas.
    # Older records may only contain a free-text address line, so inspect all
    # address/location text values as well as structured district/city fields.
    structured_candidates = (
        warehouse.get("district"), warehouse.get("city"), warehouse.get("town"),
        address.get("district"), address.get("city"), address.get("town"),
        location.get("district"), location.get("city"), location.get("town"),
        nested_address.get("district"), nested_address.get("city"),
        nested_location_address.get("district"), nested_location_address.get("city"),
    )
    if any(_normalized_district(value) == normalized for value in structured_candidates if value):
        return True

    text_values = [
        value for container in (address, location, nested_address, nested_location_address)
        for value in container.values()
        if isinstance(value, str) and value.strip()
    ]
    # A free-text address such as "Perambalur, Tamil Nadu" can establish a
    # district match, but only when the normalized district is a whole phrase.
    import re
    for value in text_values:
        normalized_text = _normalized_district(value)
        if normalized_text == normalized or re.search(rf"\b{re.escape(normalized)}\b", normalized_text):
            return True

    service_areas = (
        warehouse.get("serviceAreas") or warehouse.get("service_areas")
        or warehouse.get("serviceDistricts") or warehouse.get("service_districts")
        or warehouse.get("serviceableDistricts") or warehouse.get("deliveryDistricts")
        or warehouse.get("operatingDistricts") or warehouse.get("coverageDistricts") or []
    )
    if isinstance(service_areas, str):
        service_areas = [service_areas]
    for area in service_areas:
        if _normalized_district(area) == normalized:
            return True
    return False


def _warehouse_physically_in_district(warehouse: Dict[str, Any], district: str) -> bool:
    """Match the warehouse's registered physical district, never service-area coverage."""
    normalized = _normalized_district(district)
    if not normalized:
        return False
    address = warehouse.get("address") if isinstance(warehouse.get("address"), dict) else {}
    location = warehouse.get("location") if isinstance(warehouse.get("location"), dict) else {}
    nested_address = address.get("address") if isinstance(address.get("address"), dict) else {}
    nested_location = location.get("address") if isinstance(location.get("address"), dict) else {}
    fields = (
        warehouse.get("district"), warehouse.get("districtName"), warehouse.get("district_name"),
        warehouse.get("city"), warehouse.get("cityName"), warehouse.get("city_name"),
        address.get("district"), address.get("districtName"), address.get("district_name"),
        address.get("city"), address.get("cityName"), address.get("city_name"),
        location.get("district"), location.get("districtName"), location.get("district_name"),
        location.get("city"), location.get("cityName"), location.get("city_name"),
        nested_address.get("district"), nested_address.get("districtName"), nested_address.get("district_name"),
        nested_address.get("city"), nested_location.get("district"), nested_location.get("districtName"),
        nested_location.get("district_name"), nested_location.get("city"),
    )
    return any(_normalized_district(value) == normalized for value in fields if value)


def _warehouse_available_capacity(warehouse: Dict[str, Any]) -> Optional[float]:
    def _number(*values):
        for value in values:
            if value is None or value == "":
                continue
            try:
                return float(value)
            except (TypeError, ValueError):
                continue
        return None

    total_capacity = _number(
        warehouse.get("totalCapacity"), warehouse.get("total_capacity"),
        warehouse.get("storageCapacity"), warehouse.get("storage_capacity"),
        warehouse.get("capacity"), warehouse.get("capacityKg"), warehouse.get("capacity_kg"),
        warehouse.get("maxCapacity"), warehouse.get("max_capacity"),
        warehouse.get("warehouseCapacity"), warehouse.get("warehouse_capacity"),
        warehouse.get("capacityLimit"), warehouse.get("capacity_limit"),
    )
    used_capacity = _number(
        warehouse.get("usedCapacity"), warehouse.get("used_capacity"),
        warehouse.get("currentUsage"), warehouse.get("current_usage"),
    ) or 0.0
    if total_capacity is not None:
        return max(0.0, total_capacity - used_capacity)

    return _number(
        warehouse.get("availableCapacity"), warehouse.get("available_capacity"),
        warehouse.get("availableCapacityKg"), warehouse.get("available_capacity_kg"),
    )


async def warehouse_for_district(
    district: str,
    required_capacity: float = 0,
    exclude_warehouse_id: Optional[str] = None,
    allow_capacity_override: bool = False,
    allow_regional_fallback: bool = True,
    physical_district_only: bool = False,
) -> Optional[Dict[str, Any]]:
    """Find an active warehouse serving a district with enough available capacity.

    Warehouse profiles have evolved over time, so evaluate legacy and current
    active/status/capacity fields consistently instead of excluding valid records
    in a Mongo query before checking their schema.
    """
    normalized = _normalized_district(district)
    if not normalized:
        return None

    collection = MongoDB.get_collection("warehouses")
    docs = await collection.find({}).to_list(length=2000)
    matches = []
    over_capacity_district_matches = []

    def _is_active(doc: Dict[str, Any]) -> bool:
        status_value = str(doc.get("status") or doc.get("approvalStatus") or "").strip().lower()
        # Explicit inactive flags/statuses win. Legacy records commonly have
        # isActive=True but a workflow status such as "pending_setup".
        if doc.get("isActive") is False or doc.get("is_active") is False or doc.get("active") is False:
            return False
        if doc.get("deletedAt") is not None or doc.get("deleted_at") is not None:
            return False
        if status_value in {"inactive", "disabled", "suspended", "rejected", "deleted", "deactivated"}:
            return False
        explicit_active_flag = any(key in doc for key in ("isActive", "is_active", "active", "isOperational", "is_operational"))
        if explicit_active_flag:
            return any(doc.get(key) is True for key in ("isActive", "is_active", "active", "isOperational", "is_operational"))
        if status_value:
            return status_value in {"active", "approved", "operational", "enabled"}
        # Legacy warehouse documents may predate isActive/status fields. Treat
        # them as eligible unless an explicit inactive/deleted signal exists;
        # capacity and destination routing checks still apply.
        return True

    for doc in docs:
        doc_id = str(doc.get("_id") or "")
        if exclude_warehouse_id and doc_id == str(exclude_warehouse_id):
            continue
        if not _is_active(doc) or not (_warehouse_physically_in_district(doc, normalized) if physical_district_only else _warehouse_serves_district(doc, normalized)):
            continue

        try:
            await warehouse_repository.sync_capacity_usage(doc_id)
            refreshed = await warehouse_repository.get_by_id(doc_id)
            if refreshed:
                doc = refreshed
        except Exception:
            # Capacity can still be read from the stored profile if usage sync is
            # unavailable; do not turn a temporary sync error into an unhandled 500.
            pass

        available = _warehouse_available_capacity(doc)
        # Some older warehouse profiles have no capacity field at all. Do not
        # permanently block a sealed, already-received customer order solely
        # because the legacy profile lacks the newer capacity schema. If a
        # capacity value is present, it must still be sufficient.
        if available is not None and available + 1e-9 < float(required_capacity or 0):
            if allow_capacity_override:
                doc["_availableCapacity"] = available
                doc["_requiredCapacity"] = float(required_capacity or 0)
                doc["_capacityOverride"] = True
                over_capacity_district_matches.append(doc)
            continue
        matches.append(doc)

    matches.sort(key=lambda item: str(item.get("name") or item.get("warehouseName") or item.get("_id") or ""))
    if matches:
        # A strict district must map to one physical warehouse. Never silently
        # choose between duplicate active records for the same district.
        if physical_district_only and len(matches) > 1:
            return None
        return matches[0]

    # Do not dead-end an already received, sealed customer order merely because
    # no warehouse explicitly lists the customer's district in its service-area
    # settings. Fall back to another active warehouse with sufficient capacity;
    # annotate the selected record so the caller/UI can disclose that it is a
    # regional fallback and staff can confirm the destination before dispatch.
    # Strict routing is used by inter-district transfers: never silently send
    # an order to a warehouse outside the customer's delivery district.
    if not allow_regional_fallback:
        return None

    # Optional regional fallback for legacy workflows that explicitly permit it.
    fallback_matches = []
    over_capacity_fallback_matches = []
    for doc in docs:
        doc_id = str(doc.get("_id") or "")
        if exclude_warehouse_id and doc_id == str(exclude_warehouse_id):
            continue
        if not _is_active(doc):
            continue
        try:
            await warehouse_repository.sync_capacity_usage(doc_id)
            refreshed = await warehouse_repository.get_by_id(doc_id)
            if refreshed:
                doc = refreshed
        except Exception:
            pass
        available = _warehouse_available_capacity(doc)
        if available is not None and available + 1e-9 < float(required_capacity or 0):
            if allow_capacity_override:
                doc["_availableCapacity"] = available
                doc["_requiredCapacity"] = float(required_capacity or 0)
                doc["_capacityOverride"] = True
                doc["_districtFallback"] = True
                over_capacity_fallback_matches.append(doc)
            continue
        doc["_districtFallback"] = True
        fallback_matches.append(doc)
    fallback_matches.sort(key=lambda item: str(item.get("name") or item.get("warehouseName") or item.get("_id") or ""))
    if fallback_matches:
        return fallback_matches[0]
    if over_capacity_district_matches:
        over_capacity_district_matches.sort(
            key=lambda item: (
                -float(item.get("_availableCapacity") or 0),
                str(item.get("name") or item.get("warehouseName") or item.get("_id") or ""),
            )
        )
        return over_capacity_district_matches[0]
    if over_capacity_fallback_matches:
        over_capacity_fallback_matches.sort(
            key=lambda item: (
                -float(item.get("_availableCapacity") or 0),
                str(item.get("name") or item.get("warehouseName") or item.get("_id") or ""),
            )
        )
        return over_capacity_fallback_matches[0]
    return None

async def _create_standard_farmer_pickup(order: Dict[str, Any], warehouse: Dict[str, Any], origin: Optional[Dict[str, Any]]) -> None:
    """Create farm collection work for a single-source packed transfer.

    This is a transfer of sealed farmer-packed goods, not warehouse fulfillment
    inventory and not a multi-source consolidation job.
    """
    now = datetime.utcnow()
    incoming_collection = MongoDB.get_collection("incoming_stock")
    warehouse_id = warehouse["_id"]
    farmer_id = order.get("farmerId") or order.get("farmer_id")
    order_id = order["_id"]
    existing_rows = await incoming_collection.find({
        "orderId": {"$in": [order_id, str(order_id)]},
        "warehouseId": {"$in": [warehouse_id, str(warehouse_id)]},
        "sourceMode": "farmer_fulfillment_transfer",
        "deletedAt": None,
    }).to_list(length=1000)
    for item in order.get("items") or []:
        quantity = float(item.get("quantity") or 0)
        if quantity <= 0:
            continue
        product_id = item.get("productId") or item.get("product_id")
        variant_id = item.get("variantId") or item.get("variant_id")
        existing = next(
            (
                row for row in existing_rows
                if str(row.get("productId") or row.get("product_id") or "") == str(product_id or "")
                and str(row.get("variantId") or row.get("variant_id") or "") == str(variant_id or "")
            ),
            None,
        )
        if existing:
            continue
        if product_id and ObjectId.is_valid(str(product_id)):
            product_id = ObjectId(str(product_id))
        incoming = {
            "warehouseId": warehouse_id,
            "productId": product_id,
            "variantId": ObjectId(str(variant_id)) if variant_id and ObjectId.is_valid(str(variant_id)) else None,
            "productName": item.get("productName") or item.get("name") or "Product",
            "quantity": quantity,
            "quantityReceived": 0,
            "usableQuantity": 0,
            "unit": item.get("unit") or "kg",
            "farmerId": ObjectId(str(farmer_id)) if farmer_id and ObjectId.is_valid(str(farmer_id)) else None,
            "orderId": order["_id"],
            "orderNumber": order.get("orderNumber"),
            "qualityCheck": "pending",
            "warehouseTransferType": "packed_order_transfer",
            "packingRequired": False,
            "warehousePackingRequired": False,
            "readyForPickup": True,
            "readyForPickupAt": now,
            "transferReadyForPickup": True,
            "warehouseTransferReadyForPickup": True,
            "pickupLocation": origin or order.get("farmLocation") or {},
            "farmLocation": origin or {},
            "status": "scheduled",
            "sourceMode": "farmer_fulfillment_transfer",
            "logisticsMode": order.get("logisticsMode"),
            "createdAt": now,
            "updatedAt": now,
            "deletedAt": None,
        }
        inserted = await incoming_collection.insert_one(incoming)
        incoming["_id"] = inserted.inserted_id
        existing_rows.append(incoming)
        await ensure_collection_job(
            incoming,
            collection_type="packed_orders_transfer",
            source_mode="farmer_fulfillment_transfer",
        )


async def apply_partner_route(
    order: Dict[str, Any],
    route_mode: str,
    radius_km: float,
    warehouse_id: Optional[str] = None,
    hub_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Persist the physical delivery-partner route after the Farmer Order Map
    delivery decision.

    Farmer fulfillment:
      packed -> nearby -> Dispatch -> Local Hub -> Delivery Partner
      packed -> long_distance -> Dispatch -> Warehouse -> Local Hub -> Delivery Partner

    Self delivery is dispatched separately by the Farmer Order Map:
      packed -> self delivery -> Dispatch -> Farmer -> Customer.
    """
    requested_mode = "nearby" if route_mode == "nearby" else "long_distance"
    mode = requested_mode
    if str(order.get("fulfillmentMethod") or order.get("fulfillment_route") or "").lower() in ("farmer", "farm_direct"):
        # The Order Map, plan endpoint, and routing service share this rule.
        is_packed = is_packed_farmer_order(order)
        if not is_packed:
            raise ValueError("Farmer order must be packed before delivery routing.")
        if str(order.get("orderStatus") or order.get("status") or "").lower() in (
            "cancelled", "delivered", "picked_up", "refunded", "completed"
        ):
            raise ValueError("Farmer order is no longer eligible for delivery routing.")

    items = order.get("items") or []
    quantity = float(sum(float(i.get("quantity") or 0) for i in items))
    origin = order.get("farmLocation") or order.get("originLocation") or order.get("pickupLocation")
    delivery_address = order.get("deliveryAddress") or {}
    destination = (
        delivery_address.get("location")
        or delivery_address.get("deliveryLocation")
        or delivery_address.get("geo")
    )
    if not destination:
        lat = delivery_address.get("lat", delivery_address.get("latitude"))
        lng = delivery_address.get("lng", delivery_address.get("longitude"))
        if lat is not None and lng is not None:
            destination = {"lat": lat, "lng": lng}

    # Distance is the source of truth for automatic route selection whenever
    # both farm and customer coordinates are available. The radius is supplied
    # by the Farmer Order Map and acts as the nearby/direct-pickup threshold.
    # If geocoding is incomplete, preserve the explicit UI decision rather than
    # silently guessing a route.
    measured_distance_km = distance_km(origin, destination) if origin and destination else None
    if measured_distance_km is not None:
        mode = "nearby" if measured_distance_km <= max(float(radius_km or 0), 0) else "long_distance"

    hub = None
    warehouse = None
    if hub_id:
        hub = await MongoDB.get_collection("fulfillment_hubs").find_one({"_id": ObjectId(hub_id), "deletedAt": None})
    if not hub and destination:
        hub = await nearest_local_hub(destination, quantity)

    if mode == "long_distance":
        if warehouse_id:
            warehouse = await MongoDB.get_collection("warehouses").find_one({"_id": ObjectId(warehouse_id), "deletedAt": None})
        if not warehouse and origin:
            warehouse = await nearest_warehouse(origin)

    warehouse_route = str(order.get("fulfillmentMethod") or "") == "warehouse"
    if warehouse_route and mode == "nearby":
        logistics_mode = "warehouse_to_delivery_partner"
        route_requires_hub = False
        transfer_status = "warehouse_handoff_pending"
    elif warehouse_route and mode == "long_distance":
        logistics_mode = "warehouse_to_local_hub_to_delivery_partner"
        route_requires_hub = True
        transfer_status = "hub_handoff_pending"
    elif mode == "nearby":
        # Nearby farmer-packed orders go directly from farm to the delivery
        # partner. A local hub is not part of this route.
        logistics_mode = "farmer_to_delivery_partner"
        route_requires_hub = False
        transfer_status = "partner_pending"
    else:
        logistics_mode = "farmer_to_warehouse_to_local_hub_to_delivery_partner"
        route_requires_hub = True
        transfer_status = "pending"

    if warehouse_route and mode == "nearby":
        hub = None

    # Resource availability must not cancel the Farmer Order Map decision.
    # The route decision is automatic and should be persisted even when the
    # selected warehouse/hub is temporarily unavailable or has insufficient
    # capacity. The downstream handoff remains pending until the resource is
    # available; the farmer must not be asked to re-select the order.
    resource_pending = False
    if warehouse_route and mode == "long_distance" and not hub:
        resource_pending = True
    elif not warehouse_route and mode == "long_distance" and (not warehouse or not hub):
        resource_pending = True

    pickup = None
    if mode == "nearby" and warehouse:
        location = warehouse.get("location") or warehouse.get("coordinates") or {}
        coords = location.get("coordinates") if isinstance(location, dict) else None
        pickup = {
            "type": "warehouse",
            "id": str(warehouse.get("_id")),
            "name": warehouse.get("name") or warehouse.get("warehouseName") or "Warehouse",
            "address": warehouse.get("address") or "",
            "coordinates": coords or [],
        }
    elif mode == "long_distance" and hub:
        pickup = {
            "type": "local_hub",
            "id": str(hub.get("_id")),
            "name": hub.get("name") or hub.get("hubName") or "Local Fulfillment Hub",
            "address": hub.get("address") or "",
            "coordinates": (hub.get("location") or {}).get("coordinates") or (hub.get("coordinates") or {}).get("coordinates") or [],
        }
    elif hub and mode != "nearby":
        pickup = {
            "type": "local_hub",
            "id": str(hub.get("_id")),
            "name": hub.get("name") or hub.get("hubName") or "Local Fulfillment Hub",
            "address": hub.get("address") or "",
            "coordinates": (hub.get("location") or {}).get("coordinates") or (hub.get("coordinates") or {}).get("coordinates") or [],
        }

    update: Dict[str, Any] = {
        "deliveryPartnerRoute": mode,
        "deliveryDecision": mode,
        "deliveryDispatchStatus": "pending",
        "deliveryDispatchAt": None,
        "deliveryRouteSequence": (
            ["packed", "farm_pickup", "delivery_partner", "customer"]
            if mode == "nearby"
            else ["packed", "dispatch", "warehouse", "local_hub", "delivery_partner", "customer"]
        ),
        "deliveryDecisionSource": "distance",
        "deliveryPartnerRouteSelectedAt": datetime.utcnow(),
        "deliveryResponsibility": "delivery_partner",
        "deliveryDecisionStatus": (
            "hub_handoff_pending"
            if resource_pending and mode == "nearby"
            else "warehouse_transfer_pending"
            if resource_pending and mode == "long_distance"
            else "partner_pending"
            if mode == "nearby"
            else "warehouse_transfer_pending"
        ),
        "partnerAssignmentOpen": (mode == "nearby" and not resource_pending),
        "partnerRequested": False,
        "nearbyFulfillmentRequired": route_requires_hub,
        "nearbyFulfillmentType": "local_hub" if route_requires_hub else None,
        "nearbyFulfillmentLocationId": hub.get("_id") if route_requires_hub and hub else None,
        "nearbyFulfillmentLocation": ({
            "id": str(hub.get("_id")),
            "name": hub.get("name") or hub.get("hubName") or "Local Fulfillment Hub",
            "address": hub.get("address") or "",
            "coordinates": (hub.get("location") or {}).get("coordinates") or (hub.get("coordinates") or {}).get("coordinates") or [],
        } if route_requires_hub and hub else None),
        "deliveryPickupLocation": pickup,
        "deliveryRadiusKm": radius_km,
        "farmToCustomerDistanceKm": measured_distance_km,
        "distanceRoutingApplied": measured_distance_km is not None,
        "distanceRoutingThresholdKm": float(radius_km or 0),
        "logisticsMode": logistics_mode,
        "transferStatus": transfer_status,
        "updatedAt": datetime.utcnow(),
    }
    if warehouse:
        update["warehouseId"] = warehouse.get("_id")
        update["fulfillmentSource"] = "warehouse"
        update["warehouseRequiredForLastMile"] = True
        update["currentFulfillmentLocation"] = warehouse.get("location")
    else:
        update["fulfillmentSource"] = order.get("fulfillmentSource") or "farmer"

    # Warehouse Fulfillment: nearby means the partner collects directly from
    # the warehouse; long-distance means warehouse -> local hub -> partner.
    if not warehouse_route and mode == "long_distance":
        # The route decision creates farm-pickup collection work first. The
        # warehouse must not appear to have received the package until its
        # collection lifecycle reaches arrived_warehouse.
        update["warehouseFulfillmentStage"] = "awaiting_warehouse_receipt"
        update["warehouseCollectionStatus"] = "ready_for_pickup"

    if warehouse_route and mode == "nearby":
        update["nearbyFulfillmentRequired"] = False
        update["nearbyFulfillmentLocationId"] = None
        update["nearbyFulfillmentLocation"] = None
        update["transferStatus"] = "warehouse_handoff_pending"
        update["logisticsMode"] = "warehouse_to_delivery_partner"
    elif warehouse_route and mode == "long_distance":
        update["nearbyFulfillmentRequired"] = True
        update["nearbyFulfillmentType"] = "local_hub"
        update["transferStatus"] = "hub_handoff_pending"
        update["logisticsMode"] = "warehouse_to_local_hub_to_delivery_partner"

    # A long-distance farmer-packed order is not dispatched merely because
    # distance routing was chosen. It remains packed/in processing until the
    # farm collection team physically collects it for the warehouse transfer.
    # Warehouse dispatch and final delivery-job creation happen at their own
    # later handoff steps.
    if not warehouse_route and mode == "long_distance":
        update["fulfillmentStage"] = "packed"
        update["orderStatus"] = "processing"
        update["dispatchReadyChecklistComplete"] = False
        update["deliveryDispatchStatus"] = "pending"
        update["deliveryDispatchAt"] = None
        update["warehouseFulfillmentStage"] = "awaiting_warehouse_receipt"
        update["warehouseCollectionStatus"] = "ready_for_pickup"
    elif not warehouse_route:
        dispatch_at = datetime.utcnow()
        update["fulfillmentStage"] = "dispatched"
        update["orderStatus"] = "ready_for_delivery"
        update["dispatchedAt"] = dispatch_at
        update["dispatchReadyChecklistComplete"] = True
        update["deliveryDispatchStatus"] = "dispatched"
        update["deliveryDispatchAt"] = dispatch_at

    await MongoDB.get_collection("orders").update_one({"_id": order["_id"]}, {"$set": update})

    # Farmer Fulfillment + long distance may use several warehouses. The initial
    # route decision is saved above; merge the allocation/consolidation metadata
    # and persist it again so the customer order remains the single source of truth.
    #
    # transfer point. The farmer has already packed the individual order, so
    # the warehouse must never create another packing task for this route.
    multi_warehouse = None
    is_farmer_fulfillment = str(order.get("fulfillmentMethod") or order.get("fulfillment_route") or "").lower() in ("farmer", "farm_direct")
    if mode == "long_distance" and is_farmer_fulfillment:
        # Consolidation is opt-in and only for a customer order explicitly
        # assembled from multiple supply sources. A normal packed order uses
        # one source warehouse; district boundaries determine the transfer path.
        explicit_consolidation = (
            order.get("isMultiWarehouseConsolidation") is True
            or order.get("fulfillmentPurpose") in ("event_bulk", "multi_source_customer_order")
            or bool(order.get("consolidationRequested"))
        )
        farm_district, delivery_district = _order_districts(order)
        inter_district = bool(farm_district and delivery_district and farm_district != delivery_district)
        if explicit_consolidation:
            multi_warehouse = await allocate_farmer_fulfillment_warehouses(order, origin, destination)
            update["warehouseIds"] = [ObjectId(x) for x in multi_warehouse["warehouseIds"]]
            update["warehouseCount"] = multi_warehouse["warehouseCount"]
            update["warehouseAllocations"] = multi_warehouse["allocations"]
            update["warehouseId"] = ObjectId(multi_warehouse["warehouseIds"][0]) if len(multi_warehouse["warehouseIds"]) == 1 else None
            update["consolidationId"] = ObjectId(multi_warehouse["consolidationId"])
            update["consolidationWarehouseId"] = ObjectId(multi_warehouse["consolidationWarehouse"]["id"])
            update["consolidationWarehouseName"] = multi_warehouse["consolidationWarehouse"]["name"]
            update["consolidationStatus"] = "collecting_from_warehouses"
            if multi_warehouse.get("localHub"):
                update["nearbyFulfillmentLocationId"] = ObjectId(multi_warehouse["localHub"]["id"])
                update["nearbyFulfillmentLocation"] = multi_warehouse["localHub"]
            update["transferStatus"] = "warehouse_consolidation_pending"
            update["logisticsMode"] = "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner"
        else:
            if not warehouse and origin:
                warehouse = await nearest_warehouse(origin)
            if not warehouse:
                update["resourcePending"] = True
                update["transferStatus"] = "warehouse_assignment_pending"
                update["logisticsMode"] = "farmer_to_warehouse_to_local_hub_to_delivery_partner"
            else:
                update["warehouseId"] = warehouse["_id"]
                update["warehouseIds"] = [warehouse["_id"]]
                update["warehouseCount"] = 1
                update["warehouseName"] = warehouse.get("name") or warehouse.get("warehouseName") or "Warehouse"
                update["fulfillmentSource"] = "farmer"
                update["warehouseRequiredForLastMile"] = True
                update["currentFulfillmentLocation"] = warehouse.get("location") or warehouse.get("coordinates")
                update["logisticsMode"] = (
                    "farmer_to_source_warehouse_to_destination_warehouse_to_local_hub_to_delivery_partner"
                    if inter_district
                    else "farmer_to_warehouse_to_local_hub_to_delivery_partner"
                )
                update["transferStatus"] = "source_warehouse_pickup_pending"
                update["farmerFulfillmentRouteType"] = "inter_district" if inter_district else "same_district"
                update["sourceDistrict"] = farm_district or None
                update["destinationDistrict"] = delivery_district or None
                if inter_district and delivery_district:
                    destination_warehouse = await warehouse_for_district(
                        delivery_district,
                        required_capacity=quantity,
                        exclude_warehouse_id=str(warehouse.get("_id") or ""),
                    )
                    if destination_warehouse:
                        update["destinationWarehouseId"] = destination_warehouse["_id"]
                        update["destinationWarehouseName"] = destination_warehouse.get("name") or destination_warehouse.get("warehouseName") or "Destination Warehouse"
                await _create_standard_farmer_pickup(order, warehouse, origin)
        await MongoDB.get_collection("orders").update_one({"_id": order["_id"]}, {"$set": update})

    return {
        "route": mode,
        "requestedRoute": requested_mode,
        "distanceKm": measured_distance_km,
        "distanceRoutingApplied": measured_distance_km is not None,
        "distanceThresholdKm": float(radius_km or 0),
        "warehouse": {"id": str(warehouse["_id"]), "name": warehouse.get("name")} if warehouse else None,
        "hub": {"id": str(hub["_id"]), "name": hub.get("name")} if hub else None,
        "logisticsMode": update["logisticsMode"],
        "transferStatus": update["transferStatus"],
        "resourcePending": resource_pending,
        "warehouseAllocations": (multi_warehouse or {}).get("allocations", []),
        "warehouseCount": (multi_warehouse or {}).get("warehouseCount", 1 if warehouse else 0),
        "consolidationWarehouse": (multi_warehouse or {}).get("consolidationWarehouse"),
        "consolidationId": (multi_warehouse or {}).get("consolidationId"),
        "finalLocalHub": (multi_warehouse or {}).get("localHub") or ({"id": str(hub["_id"]), "name": hub.get("name")} if hub else None),
    }
