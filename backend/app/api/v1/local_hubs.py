from datetime import datetime, timedelta
from typing import Optional, List
import secrets
import os
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, EmailStr
from app.api.v1.auth import get_current_user
from app.database.mongodb import MongoDB
from app.repositories.warehouse_repository import warehouse_repository
from app.repositories.user_repository import user_repository
from app.repositories.order_repository import order_repository
from app.repositories.delivery_repository import delivery_repository
from app.repositories.warehouse_pickup_team_repository import warehouse_pickup_team_repository
from app.repositories.warehouse_packing_repository import warehouse_packing_repository
from app.repositories.delivery_job_repository import delivery_job_repository, JOB_OPEN
from app.services.delivery_job_service import (
    build_job_document,
    format_customer_delivery_address,
    partner_commitment,
    passes_vehicle_type,
    passes_capacity,
)
from app.core.security import Security
from app.services.order_service import geocode_address
from app.services.notification_service import NotificationService
from app.services.warehouse_collection_service import warehouse_collection_districts, normalize_collection_district

router = APIRouter()


class HubPasswordChange(BaseModel):
    currentPassword: str = Field(..., min_length=8, max_length=128)
    newPassword: str = Field(..., min_length=8, max_length=128)


class LocalHubCreate(BaseModel):
    name: str = Field(..., min_length=3, max_length=120)
    district: str = Field(..., min_length=2, max_length=100)
    state: str = Field(..., min_length=2, max_length=100)
    address: str = Field(..., min_length=5, max_length=500)
    capacity: float = Field(..., gt=0)
    managerName: str = Field(..., min_length=2, max_length=120)
    username: str = Field(..., min_length=3, max_length=60, pattern=r"^[a-zA-Z0-9_.-]+$")
    email: EmailStr
    serviceAreas: List[str] = Field(default_factory=list, max_items=200)
    pickupRadiusKm: float = Field(default=15, ge=1, le=100)


class LocalHubCoverageUpdate(BaseModel):
    serviceAreas: List[str] = Field(default_factory=list, max_items=200)
    pickupRadiusKm: float = Field(default=15, ge=1, le=100)


def _safe(doc):
    if not doc:
        return doc
    result = dict(doc)
    if result.get("_id") is not None:
        result["id"] = str(result.pop("_id"))
    for key, value in list(result.items()):
        if isinstance(value, ObjectId):
            result[key] = str(value)
        elif isinstance(value, datetime):
            result[key] = value.isoformat()
    return result


def _hub_id(user):
    facility_id = str(user.get("facilityId") or user.get("warehouseId") or "")
    if user.get("facilityType") != "local_hub" or not ObjectId.is_valid(facility_id):
        raise HTTPException(status_code=403, detail="This account is not assigned to a local hub")
    return facility_id


@router.post("/warehouse/me/local-hubs")
async def create_local_hub(payload: LocalHubCreate, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse" or current_user.get("facilityType") == "local_hub":
        raise HTTPException(status_code=403, detail="Only a warehouse manager can create a local hub")
    parent = await warehouse_repository.get_by_manager(str(current_user["_id"]))
    if not parent:
        raise HTTPException(status_code=404, detail="Parent warehouse was not found for this manager")
    parent_districts = warehouse_collection_districts(parent)
    hub_district = normalize_collection_district(payload.district)
    if parent_districts and hub_district not in parent_districts:
        raise HTTPException(status_code=422, detail=f"Local Hub district must be within this warehouse's farm pickup coverage: {', '.join(sorted(parent_districts))}")
    users = MongoDB.get_collection("users")
    email = str(payload.email).lower().strip()
    username = payload.username.strip().lower()
    if await users.find_one({"$or": [{"email": email}, {"username": username}], "deletedAt": None}):
        raise HTTPException(status_code=409, detail="Email or username is already registered")
    # Resolve coordinates from the supplied street address before creating either
    # account or hub records. GeoJSON uses [longitude, latitude] order.
    location = await geocode_address({
        "address_line1": payload.address.strip(),
        "address_line2": "",
        "city": payload.district.strip(),
        "state": payload.state.strip(),
        "zip_code": "",
        "country": "India",
    })
    if not location or not isinstance(location.get("coordinates"), (list, tuple)) or len(location["coordinates"]) < 2:
        raise HTTPException(
            status_code=422,
            detail="Could not locate this address. Check the full address, district and state, then try again.",
        )
    try:
        longitude, latitude = float(location["coordinates"][0]), float(location["coordinates"][1])
    except (TypeError, ValueError, IndexError):
        raise HTTPException(status_code=422, detail="The address did not resolve to valid map coordinates")
    if not (-180 <= longitude <= 180 and -90 <= latitude <= 90):
        raise HTTPException(status_code=422, detail="The address resolved to invalid map coordinates")

    now = datetime.utcnow()
    temporary_password = secrets.token_urlsafe(12)
    user_doc = {
        "firstName": payload.managerName.strip(),
        "lastName": "",
        "name": payload.managerName.strip(),
        "username": username,
        "email": email,
        "passwordHash": Security.get_password_hash(temporary_password),
        "role": "warehouse",
        "facilityType": "local_hub",
        "facilityId": None,
        "isVerified": True,
        "isActive": True,
        "status": "active",
        "mustChangePassword": True,
        "permissions": ["hub.dashboard", "hub.receive", "hub.inspect", "hub.inventory", "hub.delivery_assignment", "hub.complete_orders"],
        "createdBy": ObjectId(str(current_user["_id"])),
        "deletedAt": None,
        "createdAt": now,
        "updatedAt": now,
    }
    manager_id = await user_repository.create_user(user_doc)
    if not manager_id:
        raise HTTPException(status_code=500, detail="Could not create local hub manager account")
    hub_doc = {
        "name": payload.name.strip(),
        "facilityType": "local_hub",
        "parentWarehouseId": parent["_id"],
        "managerId": ObjectId(manager_id),
        "district": payload.district.strip(),
        "state": payload.state.strip(),
        "address": {"address": payload.address.strip(), "city": payload.district.strip(), "state": payload.state.strip()},
        "capacity": float(payload.capacity),
        "serviceAreas": sorted({" ".join(area.strip().split()) for area in payload.serviceAreas if area and area.strip()}, key=str.casefold),
        "pickupRadiusKm": float(payload.pickupRadiusKm),
        "location": {"type": "Point", "coordinates": [longitude, latitude]},
        "geocodedAddress": payload.address.strip(),
        "geocodedAt": now,
        "geocodingSource": location.get("source", "address-geocoding"),
        "status": "active",
        "isActive": True,
        "approvalStatus": "approved",
        "isApproved": True,
        "approvedAt": now,
        "approvedBy": ObjectId(str(current_user["_id"])),
        "createdBy": ObjectId(str(current_user["_id"])),
        "createdAt": now,
        "updatedAt": now,
        "deletedAt": None,
    }
    hubs = MongoDB.get_collection("warehouses")
    inserted = await hubs.insert_one(hub_doc)
    await users.update_one({"_id": ObjectId(manager_id)}, {"$set": {"facilityId": str(inserted.inserted_id), "warehouseId": str(inserted.inserted_id), "updatedAt": now}})
    hub_name = hub_doc["name"]
    login_url = f"{os.getenv('FRONTEND_URL', 'http://localhost:3000').rstrip('/')}/login"
    email_sent = await NotificationService.send_email(
        to=email,
        subject="Your AgriConnect Local Hub Manager Login",
        plain_text=(
            f"Hello {payload.managerName.strip()},\n\n"
            f"Your manager account for {hub_name} has been created.\n"
            f"Username: {username}\n"
            f"Temporary password: {temporary_password}\n"
            f"Login: {login_url}\n\n"
            "Sign in using the Warehouse role and change your temporary password immediately."
        ),
        body=(
            f"<h2>Welcome to AgriConnect</h2>"
            f"<p>Hello {payload.managerName.strip()}, your manager account for <strong>{hub_name}</strong> has been created.</p>"
            f"<p><strong>Username:</strong> {username}<br><strong>Temporary password:</strong> {temporary_password}</p>"
            f"<p><a href=\"{login_url}\">Sign in to AgriConnect</a></p>"
            "<p>Choose the <strong>Warehouse</strong> role and change your temporary password immediately after signing in.</p>"
        ),
    )
    return {
        "success": True,
        "data": {
            "hub": {"id": str(inserted.inserted_id), "name": hub_name, "district": hub_doc["district"], "state": hub_doc["state"], "status": "active"},
            "manager": {"id": manager_id, "username": username, "email": email, "mustChangePassword": True},
            "temporaryPassword": temporary_password,
            "emailSent": email_sent,
        },
        "message": (
            "Local hub and manager account created. Login credentials were emailed to the registered address."
            if email_sent else
            "Local hub and manager account created, but the email could not be sent. Check SMTP configuration and securely copy the temporary password now."
        )
    }


@router.get("/warehouse/me/local-hubs")
async def list_local_hubs(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse" or current_user.get("facilityType") == "local_hub":
        raise HTTPException(status_code=403, detail="Only warehouse managers can manage local hubs")
    parent = await warehouse_repository.get_by_manager(str(current_user["_id"]))
    if not parent:
        raise HTTPException(status_code=404, detail="Parent warehouse not found")
    rows = await MongoDB.get_collection("warehouses").find({"parentWarehouseId": parent["_id"], "facilityType": "local_hub", "deletedAt": None}).sort("createdAt", -1).to_list(length=200)
    output = []
    for row in rows:
        manager = await user_repository.get_by_id(str(row.get("managerId") or ""))
        item = _safe(row)
        item["manager"] = {"name": (manager or {}).get("name"), "username": (manager or {}).get("username"), "email": (manager or {}).get("email"), "isActive": (manager or {}).get("isActive", False)}
        output.append(item)
    return {"success": True, "data": {"hubs": output}}


@router.patch("/warehouse/me/local-hubs/{hub_id}/coverage")
async def update_local_hub_coverage(hub_id: str, payload: LocalHubCoverageUpdate, current_user: dict = Depends(get_current_user)):
    """Update the village/locality coverage and radius fallback for one child hub."""
    if current_user.get("role") != "warehouse" or current_user.get("facilityType") == "local_hub":
        raise HTTPException(status_code=403, detail="Only a parent warehouse manager can update local hub coverage")
    if not ObjectId.is_valid(hub_id):
        raise HTTPException(status_code=400, detail="Invalid local hub id")
    parent = await warehouse_repository.get_by_manager(str(current_user["_id"]))
    if not parent:
        raise HTTPException(status_code=404, detail="Parent warehouse not found")
    areas = sorted({" ".join(area.strip().split()) for area in payload.serviceAreas if area and area.strip()}, key=str.casefold)
    if len(areas) > 200:
        raise HTTPException(status_code=422, detail="A local hub can have at most 200 explicitly assigned areas")
    now = datetime.utcnow()
    result = await MongoDB.get_collection("warehouses").update_one(
        {"_id": ObjectId(hub_id), "parentWarehouseId": parent["_id"], "facilityType": "local_hub", "deletedAt": None},
        {"$set": {"serviceAreas": areas, "pickupRadiusKm": float(payload.pickupRadiusKm), "coverageUpdatedAt": now, "updatedAt": now}},
    )
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="Local hub not found under this warehouse")
    return {"success": True, "data": {"hubId": hub_id, "serviceAreas": areas, "pickupRadiusKm": float(payload.pickupRadiusKm)}, "message": "Local hub pickup coverage updated"}


@router.post("/warehouse/me/local-hubs/{hub_id}/resend-login")
async def resend_local_hub_manager_login(hub_id: str, current_user: dict = Depends(get_current_user)):
    """Generate a fresh temporary password and email it to this hub's registered manager."""
    if current_user.get("role") != "warehouse" or current_user.get("facilityType") == "local_hub":
        raise HTTPException(status_code=403, detail="Only a warehouse manager can resend local hub login details")
    if not ObjectId.is_valid(hub_id):
        raise HTTPException(status_code=400, detail="Invalid local hub id")
    parent = await warehouse_repository.get_by_manager(str(current_user["_id"]))
    if not parent:
        raise HTTPException(status_code=404, detail="Parent warehouse was not found for this manager")
    hubs = MongoDB.get_collection("warehouses")
    hub = await hubs.find_one({"_id": ObjectId(hub_id), "parentWarehouseId": parent["_id"], "facilityType": "local_hub", "deletedAt": None})
    if not hub:
        raise HTTPException(status_code=404, detail="Local hub was not found under your warehouse")
    users = MongoDB.get_collection("users")
    manager_id = hub.get("managerId")
    manager = await users.find_one({"_id": manager_id, "deletedAt": None})
    if not manager or not manager.get("email") or not manager.get("username"):
        raise HTTPException(status_code=409, detail="This local hub has no valid registered manager email or username")
    temporary_password = secrets.token_urlsafe(12)
    previous_hash = manager.get("passwordHash")
    previous_change_flag = manager.get("mustChangePassword", False)
    now = datetime.utcnow()
    await users.update_one(
        {"_id": manager["_id"]},
        {"$set": {"passwordHash": Security.get_password_hash(temporary_password), "mustChangePassword": True, "updatedAt": now}},
    )
    email = str(manager["email"]).strip().lower()
    login_url = f"{os.getenv('FRONTEND_URL', 'http://localhost:3000').rstrip('/')}/login"
    email_sent = await NotificationService.send_email(
        to=email,
        subject="Your AgriConnect Local Hub Manager Login Details",
        plain_text=(
            f"Hello {manager.get('name') or manager.get('firstName') or 'Local Hub Manager'},\n\n"
            f"Hub: {hub.get('name', 'Local Hub')}\n"
            f"Username: {manager['username']}\n"
            f"Temporary password: {temporary_password}\n"
            f"Login: {login_url}\n\n"
            "This is a newly generated temporary password. Choose the Warehouse role and change it immediately after signing in."
        ),
        body=(
            f"<h2>AgriConnect Local Hub Login</h2>"
            f"<p>Your login details for <strong>{hub.get('name', 'Local Hub')}</strong> have been reset.</p>"
            f"<p><strong>Username:</strong> {manager['username']}<br>"
            f"<strong>Temporary password:</strong> {temporary_password}</p>"
            f"<p><a href=\"{login_url}\">Sign in to AgriConnect</a></p>"
            "<p>Choose the <strong>Warehouse</strong> role and change this temporary password immediately after signing in.</p>"
        ),
    )
    if not email_sent:
        rollback = {"updatedAt": now}
        if previous_hash is not None:
            rollback["passwordHash"] = previous_hash
        if previous_change_flag is not None:
            rollback["mustChangePassword"] = previous_change_flag
        else:
            rollback["mustChangePassword"] = False
        await users.update_one({"_id": manager["_id"]}, {"$set": rollback})
        raise HTTPException(
            status_code=503,
            detail="Could not email login details. Check SMTP_USER and SMTP_PASSWORD in the backend .env and verify SMTP access, then retry. The manager's previous password remains unchanged.",
        )
    return {
        "success": True,
        "data": {"hubId": hub_id, "email": email, "username": manager["username"], "emailSent": True},
        "message": f"New temporary login details were emailed to {email}. The manager must change the password after signing in.",
    }


@router.get("/hub/me/dashboard")
async def hub_dashboard(current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    hub = await MongoDB.get_collection("warehouses").find_one({"_id": ObjectId(hub_id), "facilityType": "local_hub", "deletedAt": None})
    if not hub:
        raise HTTPException(status_code=404, detail="Assigned local hub was not found")
    transfers = MongoDB.get_collection("warehouse_order_transfers")
    incoming = await transfers.find({"destinationWarehouseId": {"$in": [ObjectId(hub_id), hub_id]}, "deletedAt": None, "status": {"$in": ["dispatched", "in_transit", "arrived_at_destination", "received", "ready_for_delivery"]}}).sort("updatedAt", -1).to_list(length=300)

    # A legacy/generic dispatch path may have created a second transfer
    # document for the same customer order. The hub must process an order
    # only once, so collapse transfer documents by canonical orderId and
    # keep the furthest verified lifecycle state (then newest update).
    status_rank = {
        "dispatched": 1,
        "in_transit": 2,
        "arrived_at_destination": 3,
        "received": 4,
        "ready_for_delivery": 5,
    }
    canonical_transfers = {}
    for transfer in incoming:
        order_key = str(transfer.get("orderId") or "").strip()
        if not order_key:
            order_key = f"transfer:{transfer.get('_id')}"
        current = canonical_transfers.get(order_key)
        candidate_key = (
            status_rank.get(str(transfer.get("status") or "").strip().lower(), 0),
            str(transfer.get("updatedAt") or transfer.get("createdAt") or ""),
            str(transfer.get("_id") or ""),
        )
        if current is None:
            canonical_transfers[order_key] = transfer
            continue
        current_key = (
            status_rank.get(str(current.get("status") or "").strip().lower(), 0),
            str(current.get("updatedAt") or current.get("createdAt") or ""),
            str(current.get("_id") or ""),
        )
        if candidate_key > current_key:
            canonical_transfers[order_key] = transfer

    rows = []
    for transfer in canonical_transfers.values():
        order_id = str(transfer.get("orderId") or "")
        order = await order_repository.get_by_id(order_id) if ObjectId.is_valid(order_id) else None
        job = await delivery_job_repository.get_by_order_id(order_id) if order else None
        rows.append({
            "transferId": str(transfer["_id"]),
            "orderId": order_id,
            "orderNumber": (order or {}).get("orderNumber") or (order or {}).get("orderNo") or transfer.get("orderNumber") or transfer.get("orderNo") or "Order number unavailable",
            "status": transfer.get("status", "dispatched"),
            "orderStatus": (order or {}).get("orderStatus"),
            "productSummary": ", ".join(str((item.get("productName") or item.get("name") or "Produce")) for item in ((order or {}).get("items") or [])[:3]) or "Order items",
            "quantity": sum(float(item.get("quantity") or 0) for item in ((order or {}).get("items") or [])),
            "deliveryAddress": (order or {}).get("deliveryAddress"),
            "published": bool(job and job.get("status") in (JOB_OPEN, "accepted", "delivered")),
            "jobStatus": (job or {}).get("status"),
        })
    return {"success": True, "data": {"hub": _safe(hub), "mustChangePassword": bool(current_user.get("mustChangePassword")), "orders": rows, "counts": {"incoming": sum(1 for r in rows if r["status"] in ("dispatched", "in_transit", "arrived_at_destination")), "received": sum(1 for r in rows if r["status"] in ("received", "ready_for_delivery")), "published": sum(1 for r in rows if r["published"])}}}


@router.post("/hub/me/transfers/{transfer_id}/receive")
async def receive_hub_transfer(transfer_id: str, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    if not ObjectId.is_valid(transfer_id):
        raise HTTPException(status_code=400, detail="Invalid transfer id")
    transfers = MongoDB.get_collection("warehouse_order_transfers")
    transfer = await transfers.find_one({"_id": ObjectId(transfer_id), "destinationWarehouseId": {"$in": [ObjectId(hub_id), hub_id]}, "deletedAt": None})
    if not transfer:
        raise HTTPException(status_code=404, detail="Transfer not addressed to this hub")
    if transfer.get("status") not in ("dispatched", "in_transit", "arrived_at_destination", "received"):
        raise HTTPException(status_code=409, detail=f"Cannot receive transfer from status {transfer.get('status')}")
    now = datetime.utcnow()
    await transfers.update_one({"_id": transfer["_id"]}, {"$set": {"status": "received", "receivedAt": now, "receivedBy": ObjectId(str(current_user["_id"])), "updatedAt": now}})
    order_id = str(transfer.get("orderId") or "")
    order = await order_repository.get_by_id(order_id) if ObjectId.is_valid(order_id) else None
    if order:
        hub = await MongoDB.get_collection("warehouses").find_one({"_id": ObjectId(hub_id)})
        location = (hub or {}).get("location") or {}
        coords = location.get("coordinates") or []
        await order_repository.update({"_id": ObjectId(order_id)}, {"transferStatus": "hub_received", "nearbyFulfillmentLocationId": ObjectId(hub_id), "nearbyFulfillmentLocation": {"name": (hub or {}).get("name"), "address": (hub or {}).get("address"), "coordinates": coords}, "deliveryPickupLocation": {"name": (hub or {}).get("name"), "address": (hub or {}).get("address"), "coordinates": coords}, "updatedAt": now})
    return {"success": True, "data": {"transferId": transfer_id, "status": "received"}, "message": "Physical receipt recorded. The order can now be published for delivery."}


@router.post("/hub/me/orders/{order_id}/publish")
async def publish_hub_order(order_id: str, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order id")
    order = await order_repository.get_by_id(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    transfers = MongoDB.get_collection("warehouse_order_transfers")
    transfer = await transfers.find_one({"orderId": {"$in": [ObjectId(order_id), order_id]}, "destinationWarehouseId": {"$in": [ObjectId(hub_id), hub_id]}, "status": "received", "deletedAt": None})
    if not transfer:
        raise HTTPException(status_code=409, detail="Confirm physical receipt at this hub before publishing the order")
    existing = await delivery_job_repository.get_by_order_id(order_id)
    if existing and str(existing.get("localHubId") or "") == hub_id and existing.get("status") in (JOB_OPEN, "accepted", "delivered"):
        # Repair older published jobs whose address was saved as only the
        # street line or area. Do not overwrite an address with an empty value.
        complete_address = format_customer_delivery_address(order.get("deliveryAddress"), order)
        if complete_address and complete_address != existing.get("deliveryAddress"):
            await MongoDB.get_collection("delivery_jobs").update_one(
                {"_id": existing["_id"]},
                {"$set": {"deliveryAddress": complete_address, "updatedAt": datetime.utcnow()}},
            )
        return {"success": True, "data": {"jobId": str(existing["_id"]), "status": existing.get("status")}, "message": "Delivery job is already published from this hub; customer address was refreshed"}
    if existing and existing.get("status") in ("accepted", "delivered") and str(existing.get("localHubId") or "") != hub_id:
        raise HTTPException(status_code=409, detail="This order already has a delivery partner or completed delivery from another source")
    hub = await MongoDB.get_collection("warehouses").find_one({"_id": ObjectId(hub_id), "facilityType": "local_hub"})
    if not hub:
        raise HTTPException(status_code=404, detail="Local hub not found")
    order_for_job = dict(order)
    order_for_job["nearbyFulfillmentLocationId"] = ObjectId(hub_id)
    order_for_job["nearbyFulfillmentLocation"] = {"name": hub.get("name"), "address": hub.get("address"), "coordinates": ((hub.get("location") or {}).get("coordinates") or [])}
    order_for_job["deliveryPickupLocation"] = {"name": hub.get("name"), "address": hub.get("address"), "coordinates": ((hub.get("location") or {}).get("coordinates") or [])}
    order_for_job["orderStatus"] = "dispatched"
    hub_coords = ((hub.get("location") or {}).get("coordinates") or [])
    if len(hub_coords) < 2:
        raise HTTPException(status_code=409, detail="Configure the local hub map coordinates before publishing delivery jobs")
    farm = {"name": hub.get("name") or "Local Hub", "address": hub.get("address") or "", "lat": float(hub_coords[1]), "lng": float(hub_coords[0])}
    # Local Hub stock has already been physically received. Give the
    # offer a longer expiry as a safety net; the delivery marketplace also
    # keeps open Local Hub jobs visible until they are claimed or closed.
    job = build_job_document(
        order_for_job,
        farm,
        float(order.get("routeDistanceKm") or 0),
        expires_in_minutes=24 * 60,
    )
    job["jobType"] = "customer_delivery"
    job["localHubId"] = ObjectId(hub_id)
    job["publishedByHubManagerId"] = ObjectId(str(current_user["_id"]))
    job["pickupName"] = hub.get("name") or "Local Hub"
    job["pickupAddress"] = (hub.get("address") or {}).get("address") if isinstance(hub.get("address"), dict) else str(hub.get("address") or "")
    job["status"] = JOB_OPEN
    job_id = await delivery_job_repository.create_job(job)
    if not job_id:
        raise HTTPException(status_code=500, detail="Unable to publish delivery job")
    now = datetime.utcnow()
    await order_repository.update({"_id": ObjectId(order_id)}, {"orderStatus": "dispatched", "transferStatus": "published_to_delivery_partners", "deliveryPickupLocation": order_for_job["deliveryPickupLocation"], "nearbyFulfillmentLocationId": ObjectId(hub_id), "updatedAt": now})
    await transfers.update_one({"_id": transfer["_id"]}, {"$set": {"status": "ready_for_delivery", "deliveryJobId": ObjectId(job_id), "publishedAt": now, "updatedAt": now}})
    return {"success": True, "data": {"jobId": job_id, "status": JOB_OPEN}, "message": "Order published to the delivery-partner marketplace"}


# Legacy duplicate route is intentionally not registered. The canonical handler
# lives in warehouse.py and supports automatic Local Hub groups.
# @router.post("/warehouse/me/local-hubs/{hub_id}/assign-partner")
async def assign_same_district_local_hub_transfer_partner(
    hub_id: str,
    payload: dict,
    current_user: dict = Depends(get_current_user),
):
    """Assign an approved source-warehouse pickup partner to same-district hub orders."""
    if current_user.get("role") != "warehouse" or current_user.get("facilityType") == "local_hub":
        raise HTTPException(status_code=403, detail="Only the source warehouse manager can assign a Local Hub transfer partner")
    if not ObjectId.is_valid(hub_id):
        raise HTTPException(status_code=400, detail="Invalid Local Hub ID")
    order_ids = list(dict.fromkeys(str(value).strip() for value in (payload.get("orderIds") or []) if str(value).strip()))
    partner_id = str(payload.get("deliveryPartnerId") or "").strip()
    # Same-District Local Hub assignment is deliberately a one-order action.
    # Bulk assignment caused one selected order's partner/status to be applied
    # to other visible orders in earlier UI flows. Require a single canonical
    # order ID at the API boundary as well as in the frontend.
    if len(order_ids) != 1 or any(not ObjectId.is_valid(value) for value in order_ids):
        raise HTTPException(status_code=422, detail="Assign one Same-District order at a time. Select exactly one order and try again.")
    if not ObjectId.is_valid(partner_id):
        raise HTTPException(status_code=422, detail="Select a valid approved pickup partner")

    parent = await warehouse_repository.get_by_manager(str(current_user["_id"]))
    if not parent:
        raise HTTPException(status_code=404, detail="Source warehouse not found")
    source_id = str(parent["_id"])
    hubs = MongoDB.get_collection("warehouses")
    hub = await hubs.find_one({
        "_id": ObjectId(hub_id), "parentWarehouseId": parent["_id"],
        "facilityType": "local_hub", "status": "active", "deletedAt": None,
    })
    if not hub:
        raise HTTPException(status_code=404, detail="Select an active Local Hub belonging to your warehouse")

    members = await warehouse_pickup_team_repository.get_approved_members(source_id)
    member = next((row for row in members if str(row.get("deliveryPartnerId") or "") == partner_id), None)
    if not member:
        raise HTTPException(status_code=403, detail="The selected partner is not approved for transfers from this warehouse")
    profile = await delivery_repository.get_by_id(partner_id)
    if not profile:
        raise HTTPException(status_code=404, detail="The selected delivery partner profile was not found")
    partner_user_id = str(profile.get("userId") or member.get("userId") or member.get("deliveryPartnerUserId") or "")
    if not ObjectId.is_valid(partner_user_id):
        raise HTTPException(status_code=409, detail="The selected partner does not have a valid login account")
    if not bool(profile.get("isAvailable", True)) or profile.get("status") not in ("available", None):
        raise HTTPException(status_code=409, detail=f"{profile.get('name') or 'Selected partner'} is currently unavailable")

    prepared = []
    total_quantity = 0.0
    outgoing_collection = MongoDB.get_collection("outgoing_stock")
    transfers = MongoDB.get_collection("warehouse_order_transfers")
    for order_id in order_ids:
        order = await order_repository.get_by_id(order_id)
        if not order:
            raise HTTPException(status_code=404, detail=f"Order {order_id} was not found")
        source_value = str(order.get("sourceWarehouseId") or order.get("warehouseId") or order.get("fulfillmentWarehouseId") or "")
        # Match the canonical customer order against legacy outgoing rows using
        # every supported reference field. Older rows do not always store the
        # Mongo order ID in outgoing_stock.orderId; some use customerOrderId,
        # orderMongoId, or only the human order number.
        warehouse_outgoing_rows = await outgoing_collection.find({
            "warehouseId": {"$in": [parent["_id"], source_id]},
            "deletedAt": {"$in": [None, False, ""]},
        }).to_list(length=2000)
        order_number = str(order.get("orderNumber") or order.get("orderNo") or "").strip()
        order_refs = {order_id, str(order.get("_id") or ""), str(order.get("id") or "")}
        outgoing = []
        for row in warehouse_outgoing_rows:
            row_refs = {
                str(row.get(key) or "").strip()
                for key in ("orderId", "customerOrderId", "orderMongoId", "customerOrderMongoId")
            }
            row_number = str(row.get("orderNumber") or row.get("orderNo") or "").strip()
            if order_refs.intersection(row_refs) or (order_number and row_number == order_number):
                outgoing.append(row)
        if source_value != source_id and not outgoing:
            raise HTTPException(status_code=403, detail=f"Order {order.get('orderNumber') or order_id} is not assigned to your warehouse")
        if not outgoing:
            raise HTTPException(status_code=409, detail=f"No warehouse outgoing/packing record exists for {order.get('orderNumber') or order_id}")
        # The warehouse packing task is the source of truth for readiness.
        # outgoing_stock.status is a stock-ledger lifecycle field and can be
        # stale or already marked dispatched by the legacy warehouse flow; it
        # must not decide whether the order has completed packing.
        packing_tasks = await warehouse_packing_repository.get_by_order_all(order_id)
        ready_packing_statuses = {"packed", "verified", "ready_for_dispatch", "dispatched"}
        eligible_tasks = [
            task for task in packing_tasks
            if str(task.get("warehouseId") or "") == source_id
            and str(task.get("status") or "").strip().lower() in ready_packing_statuses
        ]
        if not eligible_tasks:
            actual_statuses = sorted({
                str(task.get("status") or "unknown").strip().lower()
                for task in packing_tasks
            })
            status_label = ", ".join(actual_statuses) if actual_statuses else "no packing task found"
            raise HTTPException(
                status_code=409,
                detail=f"Order {order.get('orderNumber') or order_id} is not ready for Local Hub transfer. Warehouse packing status: {status_label}. Complete packing and verification first.",
            )
        quantity = sum(float(row.get("quantity") or row.get("packedQuantity") or 0) for row in outgoing)
        if quantity <= 0:
            raise HTTPException(status_code=409, detail=f"Packed quantity is missing for {order.get('orderNumber') or order_id}")
        existing = await transfers.find_one({
            "orderId": {"$in": [ObjectId(order_id), order_id]},
            "destinationWarehouseId": {"$in": [ObjectId(hub_id), hub_id]},
            "sourceWarehouseId": {"$in": [parent["_id"], source_id]},
            "deletedAt": {"$in": [None, False, ""]},
            "status": {"$nin": ["cancelled", "rejected", "deleted"]},
        }, sort=[("updatedAt", -1), ("createdAt", -1)])
        if existing and str(existing.get("status") or "").strip().lower() != "assigned":
            existing_status = str(existing.get("status") or "").strip().lower()
            existing_started_at = (
                existing.get("startedAt")
                or existing.get("transferStartedAt")
                or existing.get("partnerStartedAt")
            )
            # Reuse a not-yet-started transfer instead of inserting a second
            # document. Generic dispatch may also leave a stale dispatched /
            # in_transit status without a partner-start event; that is safe
            # to reset and assign again.
            if existing_status in {"pending", "ready_for_dispatch", "dispatched", "in_transit"} and not existing_started_at:
                await transfers.update_one(
                    {"_id": existing["_id"]},
                    {
                        "$set": {"status": "pending", "updatedAt": datetime.utcnow()},
                        "$unset": {
                            "startedAt": "",
                            "transferStartedAt": "",
                            "partnerStartedAt": "",
                            "assignedDeliveryPartnerId": "",
                            "assignedPartnerUserId": "",
                            "transferTeamId": "",
                            "transferTeamUserId": "",
                            "assignedPartnerName": "",
                            "transferTeamName": "",
                            "assignedAt": "",
                        },
                    },
                )
                existing = await transfers.find_one({"_id": existing["_id"]})
            else:
                raise HTTPException(status_code=409, detail=f"Transfer for {order.get('orderNumber') or order_id} has already started")
        if existing and str(existing.get("transferTeamId") or existing.get("assignedDeliveryPartnerId") or "") not in ("", partner_id):
            raise HTTPException(status_code=409, detail=f"A different pickup partner is already assigned to {order.get('orderNumber') or order_id}")
        prepared.append((order, order_id, outgoing, quantity, existing))
        total_quantity += quantity

    vehicle_data = {**profile, **member}
    if not passes_vehicle_type(vehicle_data, total_quantity):
        raise HTTPException(status_code=409, detail=f"The selected vehicle is not suitable for the total shipment weight ({total_quantity:g} kg)")
    _, committed_weight = await partner_commitment(partner_id)
    if not passes_capacity(vehicle_data, committed_weight, total_quantity):
        raise HTTPException(status_code=409, detail=f"The selected partner has insufficient remaining vehicle capacity for {total_quantity:g} kg")

    now = datetime.utcnow()
    partner_name = profile.get("name") or profile.get("fullName") or "Delivery Partner"
    vehicle_number = profile.get("vehicleNumber") or member.get("vehicleNumber")
    vehicle_type = profile.get("vehicleType") or member.get("vehicleType")
    assigned = []
    for order, order_id, outgoing, quantity, existing in prepared:
        transfer_fields = {
            "orderId": ObjectId(order_id),
            "orderNumber": order.get("orderNumber") or order.get("orderNo"),
            "sourceWarehouseId": parent["_id"],
            "destinationWarehouseId": ObjectId(hub_id),
            "destinationFacilityType": "local_hub",
            "transferTeamId": ObjectId(partner_id),
            "transferTeamUserId": ObjectId(partner_user_id),
            "assignedDeliveryPartnerId": ObjectId(partner_id),
            "assignedPartnerUserId": ObjectId(partner_user_id),
            "assignedPartnerName": partner_name,
            "transferTeamName": partner_name,
            "transferVehicleNumber": vehicle_number,
            "transferVehicleType": vehicle_type,
            "quantity": quantity,
            "status": "assigned",
            "assignedAt": now,
            "assignedBy": ObjectId(str(current_user["_id"])),
            "updatedAt": now,
        }
        if existing:
            await transfers.update_one({"_id": existing["_id"]}, {"$set": transfer_fields})
            transfer_id = str(existing["_id"])
        else:
            transfer_fields.update({"createdAt": now, "deletedAt": None})
            inserted = await transfers.insert_one(transfer_fields)
            transfer_id = str(inserted.inserted_id)
        await order_repository.update({"_id": ObjectId(order_id)}, {
            "transferStatus": "local_hub_partner_assigned",
            "warehouseFulfillmentStage": "local_hub_partner_assigned",
            "localHubId": ObjectId(hub_id),
            "localHubName": hub.get("name"),
            "assignedTransferPartnerId": partner_id,
            "assignedTransferPartnerUserId": partner_user_id,
            "assignedTransferPartnerName": partner_name,
            "transferAssignedAt": now,
            "updatedAt": now,
        })
        for outgoing_row in outgoing:
            await outgoing_collection.update_one(
                {"_id": outgoing_row["_id"]},
                {"$set": {
                    "transferStatus": "local_hub_partner_assigned",
                    "assignedTransferPartnerId": partner_id,
                    "assignedTransferPartnerUserId": partner_user_id,
                    "assignedPartnerName": partner_name,
                    "transferId": ObjectId(transfer_id),
                    "destinationWarehouseId": ObjectId(hub_id),
                    "destinationFacilityType": "local_hub",
                    "updatedAt": now,
                }},
            )
        assigned.append({"orderId": order_id, "transferId": transfer_id, "status": "assigned"})
    return {"success": True, "data": {"hubId": hub_id, "partnerId": partner_id, "orders": assigned, "totalQuantity": total_quantity}, "message": f"{len(assigned)} order(s) assigned to {partner_name}. The partner can now see the transfer and start the trip when ready."}


# Legacy duplicate route is intentionally not registered. The canonical handler
# lives in warehouse.py and supports automatic Local Hub groups.
# @router.post("/warehouse/me/local-hubs/{hub_id}/orders/{order_id}/dispatch")
async def dispatch_order_to_local_hub(hub_id: str, order_id: str, current_user: dict = Depends(get_current_user)):
    """Dispatch an order from the manager's warehouse to one of its local hubs."""
    if current_user.get("role") != "warehouse" or current_user.get("facilityType") == "local_hub":
        raise HTTPException(status_code=403, detail="Only a warehouse manager can dispatch orders to a local hub")
    if not ObjectId.is_valid(hub_id) or not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid hub or order id")
    parent = await warehouse_repository.get_by_manager(str(current_user["_id"]))
    if not parent:
        raise HTTPException(status_code=404, detail="Source warehouse not found")
    hubs = MongoDB.get_collection("warehouses")
    hub = await hubs.find_one({"_id": ObjectId(hub_id), "parentWarehouseId": parent["_id"], "facilityType": "local_hub", "status": "active", "deletedAt": None})
    if not hub:
        raise HTTPException(status_code=404, detail="Active local hub was not found under this warehouse")
    order = await order_repository.get_by_id(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if str(order.get("sourceWarehouseId") or order.get("warehouseId") or "") not in (str(parent["_id"]), ""):
        raise HTTPException(status_code=403, detail="This order is not assigned to your source warehouse")
    status_value = str(order.get("orderStatus") or "").strip().lower()
    packing_stage = str(order.get("warehouseFulfillmentStage") or "").strip().lower()
    # The customer order can legitimately remain "processing" after warehouse
    # packing is finished. Use the authoritative packing verification fields
    # rather than relying on orderStatus alone.
    verified_packing = (
        order.get("packingComplete") is True
        and order.get("packingVerified") is True
        and packing_stage in ("ready_for_dispatch", "delivery_decision", "dispatched")
        and not bool(order.get("shortageResolutionRequired"))
        and packing_stage != "shortage_pending"
    )
    if status_value not in ("packed", "ready_for_delivery", "ready_for_pickup", "dispatched") and not verified_packing:
        raise HTTPException(
            status_code=409,
            detail={
                "message": f"Order must be packed before dispatch (current order status: {status_value or 'unknown'}).",
                "packingComplete": bool(order.get("packingComplete")),
                "packingVerified": bool(order.get("packingVerified")),
                "warehouseFulfillmentStage": packing_stage or "not_set",
                "shortageResolutionRequired": bool(order.get("shortageResolutionRequired")),
                "action": "Finish packing and resolve any shortage before dispatch."
            },
        )
    transfers = MongoDB.get_collection("warehouse_order_transfers")
    existing = await transfers.find_one({
        "orderId": {"$in": [ObjectId(order_id), order_id]},
        "destinationWarehouseId": {"$in": [ObjectId(hub_id), hub_id]},
        "sourceWarehouseId": {"$in": [parent["_id"], str(parent["_id"])]},
        "deletedAt": {"$in": [None, False, ""]},
        "status": {"$in": ["assigned", "in_transit", "arrived_at_destination", "received", "ready_for_delivery"]},
    })
    if not existing or str(existing.get("status") or "") != "assigned":
        raise HTTPException(status_code=409, detail="Assign an approved pickup partner before confirming dispatch.")
    if not (existing.get("transferTeamId") or existing.get("assignedDeliveryPartnerId")):
        raise HTTPException(status_code=409, detail="The selected transfer partner is missing. Assign a partner and try again.")
    now = datetime.utcnow()
    hub_name = hub.get("name") or hub.get("warehouseName") or hub.get("hubName") or "Local hub"
    await transfers.update_one({"_id": existing["_id"], "status": "assigned"}, {"$set": {
        "warehouseDispatchConfirmedAt": now,
        "warehouseDispatchConfirmedBy": ObjectId(str(current_user["_id"])),
        "updatedAt": now,
    }})
    await order_repository.update({"_id": ObjectId(order_id)}, {
        "transferStatus": "local_hub_partner_assigned",
        "warehouseFulfillmentStage": "local_hub_partner_assigned",
        "sourceWarehouseId": parent["_id"],
        "destinationWarehouseId": ObjectId(hub_id),
        "nearbyFulfillmentLocationId": ObjectId(hub_id),
        "localHubId": ObjectId(hub_id),
        "localHubName": hub_name,
        "updatedAt": now,
    })
    return {"success": True, "data": {"transferId": str(existing["_id"]), "orderId": order_id, "hubId": hub_id, "hubName": hub_name, "status": "assigned", "transferStatus": "local_hub_partner_assigned"}, "message": f"Dispatch authorization confirmed for {hub_name}. The assigned partner can now start the transfer."}


@router.post("/hub/me/change-password")
async def change_local_hub_password(payload: HubPasswordChange, current_user: dict = Depends(get_current_user)):
    _hub_id(current_user)
    users = MongoDB.get_collection("users")
    stored_user = await users.find_one({"_id": ObjectId(str(current_user["_id"])), "deletedAt": None})
    if not stored_user or not Security.verify_password(payload.currentPassword, stored_user.get("passwordHash", "")):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    if payload.currentPassword == payload.newPassword:
        raise HTTPException(status_code=400, detail="Choose a new password different from the temporary password")
    now = datetime.utcnow()
    await users.update_one({"_id": ObjectId(str(current_user["_id"]))}, {"$set": {"passwordHash": Security.get_password_hash(payload.newPassword), "mustChangePassword": False, "passwordChangedAt": now, "updatedAt": now}})
    return {"success": True, "message": "Password changed successfully"}



# ---------------------------------------------------------------------------
# Warehouse farm-collection expenses and Local Hub COD cash custody
# ---------------------------------------------------------------------------
class WarehouseCollectionExpenseRequest(BaseModel):
    collectionJobId: str = Field(..., min_length=1)
    transporterName: str = Field(..., min_length=2, max_length=120)
    workDate: str = Field(..., min_length=10, max_length=10)
    amount: float = Field(..., gt=0, le=1000000)
    paymentMethod: str = Field(..., pattern="^(upi|bank_transfer|cash)$")
    paymentReference: Optional[str] = Field(None, max_length=160)
    note: Optional[str] = Field(None, max_length=500)


class HubCodAdminHandoverRequest(BaseModel):
    method: str = Field(..., pattern="^(cash|upi|bank_transfer)$")
    reference: Optional[str] = Field(None, max_length=160)
    notes: Optional[str] = Field(None, max_length=500)


def _finance_doc(row):
    result = dict(row or {})
    for key, value in list(result.items()):
        if isinstance(value, ObjectId):
            result[key] = str(value)
        elif isinstance(value, datetime):
            result[key] = value.isoformat()
        elif isinstance(value, list):
            result[key] = [str(v) if isinstance(v, ObjectId) else v for v in value]
    if result.get("_id") is not None:
        result["id"] = str(result.pop("_id"))
    return result


@router.get("/warehouse/me/finance/collection-expenses")
async def warehouse_collection_expense_summary(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse" or current_user.get("facilityType") == "local_hub":
        raise HTTPException(status_code=403, detail="Only a parent warehouse manager can manage farm-collection transport expenses")
    warehouse = await warehouse_repository.get_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    expenses = MongoDB.get_collection("hub_transport_expenses")
    rows = await expenses.find({"warehouseId": warehouse["_id"], "deletedAt": None}).sort("createdAt", -1).to_list(length=500)
    jobs = await MongoDB.get_collection("warehouse_collections").find({"warehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]}, "deletedAt": None}).sort("createdAt", -1).to_list(length=500)
    existing = {str(row.get("collectionJobId")) for row in rows}
    job_options = [{
        "id": str(job["_id"]),
        "reference": str(job.get("orderNumber") or job.get("collectionReference") or job["_id"]),
        "farmerId": str(job.get("farmerId") or ""),
        "productName": job.get("productName") or "Farm produce",
        "quantity": float(job.get("quantity") or 0),
        "status": job.get("status"),
    } for job in jobs if job.get("status") in ("arrived_warehouse", "completed", "received") and str(job["_id"]) not in existing]
    total = round(sum(float(row.get("amount") or 0) for row in rows), 2)
    pending = round(sum(float(row.get("amount") or 0) for row in rows if row.get("status") != "paid"), 2)
    return {"success": True, "data": {"expenses": [_finance_doc(row) for row in rows], "availableCollectionJobs": job_options, "totals": {"recorded": total, "pending": pending, "paid": round(total-pending, 2)}}}


@router.post("/warehouse/me/finance/collection-expenses")
async def create_warehouse_collection_expense(payload: WarehouseCollectionExpenseRequest, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse" or current_user.get("facilityType") == "local_hub":
        raise HTTPException(status_code=403, detail="Only a parent warehouse manager can record farm-collection transport expenses")
    warehouse = await warehouse_repository.get_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    if not ObjectId.is_valid(payload.collectionJobId):
        raise HTTPException(status_code=400, detail="Invalid farm collection job")
    job = await MongoDB.get_collection("warehouse_collections").find_one({
        "_id": ObjectId(payload.collectionJobId),
        "warehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]},
        "status": {"$in": ["arrived_warehouse", "completed", "received"]},
        "deletedAt": None,
    })
    if not job:
        raise HTTPException(status_code=404, detail="Select a completed farm collection assigned to your warehouse")
    expenses = MongoDB.get_collection("hub_transport_expenses")
    if await expenses.find_one({"collectionJobId": job["_id"], "deletedAt": None}):
        raise HTTPException(status_code=409, detail="Transport cost is already recorded for this farm collection")
    try:
        work_date = datetime.strptime(payload.workDate, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="Work date must use YYYY-MM-DD")
    now = datetime.utcnow()
    doc = {
        "warehouseId": warehouse["_id"],
        "costOwner": "warehouse",
        "collectionJobId": job["_id"],
        "collectionReference": str(job.get("orderNumber") or job.get("collectionReference") or job["_id"]),
        "farmerId": None,
        "orderId": job.get("orderId"),
        "orderNumber": job.get("orderNumber") or job.get("eventOrderNumber"),
        "productName": job.get("productName") or "Farm produce",
        "quantity": float(job.get("quantity") or 0),
        "workDate": work_date,
        "transporterName": payload.transporterName.strip(),
        "amount": round(payload.amount, 2),
        "paymentMethod": payload.paymentMethod,
        "paymentReference": (payload.paymentReference or "").strip() or None,
        "note": payload.note,
        "status": "pending",
        "createdBy": ObjectId(str(current_user["_id"])),
        "createdAt": now,
        "updatedAt": now,
        "deletedAt": None,
    }
    inserted = await expenses.insert_one(doc)
    return {"success": True, "data": {"id": str(inserted.inserted_id), "amount": doc["amount"], "status": "pending"}, "message": "Farm collection transport expense recorded under the warehouse. No farmer deduction is created."}


@router.get("/hub/me/cod-handovers")
async def hub_cod_handovers(current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    rows = await MongoDB.get_collection("hub_cod_handovers").find({"hubId": ObjectId(hub_id), "deletedAt": None}).sort("createdAt", -1).to_list(length=500)
    return {"success": True, "data": {"handovers": [_finance_doc(row) for row in rows]}}


@router.post("/hub/me/cod-handovers/{handover_id}/receive")
async def hub_receive_partner_cod(handover_id: str, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    if not ObjectId.is_valid(handover_id):
        raise HTTPException(status_code=400, detail="Invalid COD handover")
    handovers = MongoDB.get_collection("hub_cod_handovers")
    row = await handovers.find_one({"_id": ObjectId(handover_id), "hubId": ObjectId(hub_id), "deletedAt": None})
    if not row:
        raise HTTPException(status_code=404, detail="COD handover not found for this Local Hub")
    if row.get("status") != "awaiting_hub_receipt":
        raise HTTPException(status_code=409, detail="Only cash awaiting Local Hub receipt can be confirmed")
    now = datetime.utcnow()
    changed = await handovers.update_one({"_id": row["_id"], "status": "awaiting_hub_receipt"}, {"$set": {"status": "received_by_hub", "receivedByHubAt": now, "receivedByHubUserId": ObjectId(str(current_user["_id"])), "updatedAt": now}})
    if not changed.modified_count:
        raise HTTPException(status_code=409, detail="COD handover was updated by another user")
    await MongoDB.get_collection("cash_settlements").update_many({"_id": {"$in": row.get("settlementIds", [])}, "status": "awaiting_hub_receipt"}, {"$set": {"status": "received_by_hub", "receivedByHubAt": now, "updatedAt": now}})
    return {"success": True, "data": {"id": handover_id, "status": "received_by_hub"}, "message": "COD cash receipt confirmed by Local Hub"}


@router.post("/hub/me/cod-handovers/{handover_id}/handover-admin")
async def hub_handover_cod_to_admin(handover_id: str, payload: HubCodAdminHandoverRequest, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    if not ObjectId.is_valid(handover_id):
        raise HTTPException(status_code=400, detail="Invalid COD handover")
    if payload.method in ("upi", "bank_transfer") and not (payload.reference or "").strip():
        raise HTTPException(status_code=422, detail="Enter the UPI or bank transaction reference")
    handovers = MongoDB.get_collection("hub_cod_handovers")
    row = await handovers.find_one({"_id": ObjectId(handover_id), "hubId": ObjectId(hub_id), "deletedAt": None})
    if not row:
        raise HTTPException(status_code=404, detail="COD handover not found for this Local Hub")
    if row.get("status") != "received_by_hub":
        raise HTTPException(status_code=409, detail="Confirm receipt from the delivery partner before handing COD to Admin")
    now = datetime.utcnow()
    changed = await handovers.update_one({"_id": row["_id"], "status": "received_by_hub"}, {"$set": {"status": "handed_to_admin", "adminHandoverMethod": payload.method, "adminHandoverReference": (payload.reference or "").strip() or None, "adminHandoverNotes": payload.notes, "handedToAdminAt": now, "handedToAdminBy": ObjectId(str(current_user["_id"])), "updatedAt": now}})
    if not changed.modified_count:
        raise HTTPException(status_code=409, detail="COD handover was updated by another user")
    await MongoDB.get_collection("cash_settlements").update_many({"_id": {"$in": row.get("settlementIds", [])}, "status": "received_by_hub"}, {"$set": {"status": "handed_to_admin", "updatedAt": now}})
    return {"success": True, "data": {"id": handover_id, "status": "handed_to_admin"}, "message": "COD cash handover recorded for AgriConnect Admin verification"}


@router.get("/admin/finance/cod-handovers")
async def admin_cod_handovers(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only admins can reconcile Local Hub COD handovers")
    rows = await MongoDB.get_collection("hub_cod_handovers").find({"status": "handed_to_admin", "deletedAt": None}).sort("handedToAdminAt", -1).to_list(length=500)
    return {"success": True, "data": {"handovers": [_finance_doc(row) for row in rows]}}


@router.post("/admin/finance/cod-handovers/{handover_id}/verify")
async def admin_verify_cod_handover(handover_id: str, payload: HubCodAdminHandoverRequest, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only admins can verify COD handovers")
    if not ObjectId.is_valid(handover_id):
        raise HTTPException(status_code=400, detail="Invalid COD handover")
    handovers = MongoDB.get_collection("hub_cod_handovers")
    row = await handovers.find_one({"_id": ObjectId(handover_id), "status": "handed_to_admin", "deletedAt": None})
    if not row:
        raise HTTPException(status_code=404, detail="Only COD cash handed over by a Local Hub can be verified")
    now = datetime.utcnow()
    changed = await handovers.update_one({"_id": row["_id"], "status": "handed_to_admin"}, {"$set": {"status": "verified", "adminVerifiedAt": now, "adminVerifiedBy": ObjectId(str(current_user["_id"])), "adminVerificationNotes": payload.notes, "updatedAt": now}})
    if not changed.modified_count:
        raise HTTPException(status_code=409, detail="COD handover was updated by another admin")
    await MongoDB.get_collection("cash_settlements").update_many({"_id": {"$in": row.get("settlementIds", [])}, "status": "handed_to_admin"}, {"$set": {"status": "verified", "verifiedAt": now, "verifiedBy": ObjectId(str(current_user["_id"])), "updatedAt": now}})
    return {"success": True, "data": {"id": handover_id, "status": "verified"}, "message": "COD cash reconciled by AgriConnect Admin"}

# ---------------------------------------------------------------------------
# Local Hub finance: daily partner and farm-collection settlements
# ---------------------------------------------------------------------------
class HubDailyDeliverySettlementRequest(BaseModel):
    partnerUserId: str = Field(..., min_length=1)
    workDate: str = Field(..., min_length=10, max_length=10)
    completedDeliveries: int = Field(default=0, ge=0, le=500)
    shiftPayment: float = Field(default=1000, ge=0, le=100000)
    approvedFuel: float = Field(default=0, ge=0, le=50000)
    approvedOtherExpenses: float = Field(default=0, ge=0, le=50000)
    note: Optional[str] = Field(None, max_length=500)


class WarehouseCollectionTransportExpenseRequest(BaseModel):
    collectionJobId: str = Field(..., min_length=1)
    transporterName: str = Field(..., min_length=2, max_length=120)
    workDate: str = Field(..., min_length=10, max_length=10)
    amount: float = Field(..., gt=0, le=100000)
    paymentMethod: str = Field(..., pattern="^(upi|bank_transfer|cash)$")
    paymentReference: Optional[str] = Field(None, max_length=120)
    farmerPaidDirectly: bool = False
    farmerPaymentReference: Optional[str] = Field(None, max_length=120)
    note: Optional[str] = Field(None, max_length=500)


class HubCollectionTransportPaymentRequest(BaseModel):
    paymentMethod: str = Field(..., pattern="^(upi|bank_transfer|cash)$")
    paymentReference: str = Field(..., min_length=3, max_length=120)
    note: Optional[str] = Field(None, max_length=500)


class HubCollectionTransportExpenseRequest(BaseModel):
    collectionJobId: str = Field(..., min_length=1)
    collectionReference: str = Field(..., min_length=1, max_length=120)
    workDate: str = Field(..., min_length=10, max_length=10)
    transporterName: str = Field(..., min_length=2, max_length=120)
    amount: float = Field(..., gt=0, le=100000)
    paymentMethod: str = Field(..., pattern="^(upi|bank_transfer|cash)$")
    upiId: Optional[str] = Field(None, max_length=120)
    bankAccountName: Optional[str] = Field(None, max_length=120)
    bankAccountNumber: Optional[str] = Field(None, max_length=40)
    bankIfsc: Optional[str] = Field(None, max_length=20)
    note: Optional[str] = Field(None, max_length=500)


def _finance_safe(row):
    result = dict(row or {})
    for key, value in list(result.items()):
        if isinstance(value, ObjectId):
            result[key] = str(value)
        elif isinstance(value, datetime):
            result[key] = value.isoformat()
    if result.get("_id") is not None:
        result["id"] = str(result.pop("_id"))
    return result


@router.get("/warehouse/me/finance/collection-expenses")
async def warehouse_collection_expense_summary(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse" or current_user.get("facilityType") == "local_hub":
        raise HTTPException(status_code=403, detail="Only a parent warehouse manager can record farm collection costs")
    warehouse = await warehouse_repository.get_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found for this manager")
    warehouse_id = warehouse["_id"]
    warehouse_refs = [warehouse_id, str(warehouse_id)]
    jobs = await MongoDB.get_collection("warehouse_collections").find({
        "warehouseId": {"$in": warehouse_refs},
        "status": "arrived_warehouse",
        "deletedAt": None,
        "farmerId": {"$ne": None},
    }).sort("createdAt", -1).to_list(length=500)
    expense_collection = MongoDB.get_collection("hub_transport_expenses")
    expenses = await expense_collection.find({
        "warehouseId": {"$in": warehouse_refs},
        "deletedAt": None,
    }).sort("createdAt", -1).to_list(length=500)
    existing_job_ids = {str(row.get("collectionJobId")) for row in expenses if row.get("collectionJobId")}
    farmer_ids = list({row.get("farmerId") for row in jobs if row.get("farmerId")})
    farmer_users = await MongoDB.get_collection("users").find({"_id": {"$in": farmer_ids}}).to_list(length=500) if farmer_ids else []
    farmer_names = {str(user["_id"]): (f"{user.get('firstName') or ''} {user.get('lastName') or ''}".strip() or user.get("username") or "Farmer") for user in farmer_users}
    available_jobs = [{
        "id": str(job["_id"]),
        "reference": str(job.get("orderNumber") or job.get("collectionReference") or job["_id"]),
        "farmerId": str(job.get("farmerId") or ""),
        "farmerName": farmer_names.get(str(job.get("farmerId")), "Farmer"),
        "productName": job.get("productName") or "Farm produce",
        "quantity": float(job.get("quantity") or 0),
        "status": job.get("status"),
    } for job in jobs if str(job["_id"]) not in existing_job_ids]
    expense_rows = []
    for row in expenses:
        item = _finance_safe(row)
        item["farmerName"] = farmer_names.get(str(row.get("farmerId")), "Farmer")
        expense_rows.append(item)
    return {"success": True, "data": {
        "warehouseId": str(warehouse_id),
        "availableCollectionJobs": available_jobs,
        "expenses": expense_rows,
        "totals": {
            "recorded": round(sum(float(row.get("amount") or 0) for row in expenses), 2),
            "pending": round(sum(float(row.get("amount") or 0) for row in expenses if row.get("status") in ("pending", "approved", "processing")), 2),
            "paid": round(sum(float(row.get("amount") or 0) for row in expenses if row.get("status") in ("paid", "paid_directly")), 2),
            "paidDirectlyByFarmers": round(sum(float(row.get("amount") or 0) for row in expenses if row.get("status") == "paid_directly"), 2),
        },
    }}


@router.post("/warehouse/me/finance/collection-expenses")
async def create_warehouse_collection_transport_expense(payload: WarehouseCollectionTransportExpenseRequest, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse" or current_user.get("facilityType") == "local_hub":
        raise HTTPException(status_code=403, detail="Only a parent warehouse manager can record farm collection costs")
    if not ObjectId.is_valid(payload.collectionJobId):
        raise HTTPException(status_code=400, detail="Invalid farm collection job")
    warehouse = await warehouse_repository.get_by_manager(str(current_user["_id"]))
    if not warehouse:
        raise HTTPException(status_code=404, detail="Warehouse not found for this manager")
    warehouse_id = warehouse["_id"]
    job = await MongoDB.get_collection("warehouse_collections").find_one({
        "_id": ObjectId(payload.collectionJobId),
        "warehouseId": {"$in": [warehouse_id, str(warehouse_id)]},
        "status": "arrived_warehouse",
        "deletedAt": None,
    })
    if not job:
        raise HTTPException(status_code=404, detail="The collection job must be received at this warehouse before its cost can be recorded")
    expenses = MongoDB.get_collection("hub_transport_expenses")
    if await expenses.find_one({"collectionJobId": ObjectId(payload.collectionJobId), "deletedAt": None}):
        raise HTTPException(status_code=409, detail="A transport expense is already recorded for this collection trip")
    try:
        work_date = datetime.strptime(payload.workDate, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="Collection date must use YYYY-MM-DD")
    farmer_id = job.get("farmerId")
    if not farmer_id or not ObjectId.is_valid(str(farmer_id)):
        raise HTTPException(status_code=409, detail="This collection job has no valid farmer account for collection-cost allocation")
    farmer = await MongoDB.get_collection("users").find_one({"_id": ObjectId(str(farmer_id)), "deletedAt": None})
    farmer_name = (f"{(farmer or {}).get('firstName') or ''} {(farmer or {}).get('lastName') or ''}".strip() or (farmer or {}).get("username") or "Farmer")
    amount = round(float(payload.amount), 2)
    now = datetime.utcnow()
    doc = {
        "warehouseId": warehouse_id,
        "collectionJobId": ObjectId(payload.collectionJobId),
        "collectionReference": str(job.get("orderNumber") or job.get("collectionReference") or payload.collectionJobId),
        "orderId": job.get("orderId"),
        "orderNumber": job.get("orderNumber") or job.get("eventOrderNumber"),
        "incomingStockId": job.get("incomingStockId"),
        "farmerId": ObjectId(str(farmer_id)),
        "farmerName": farmer_name,
        "productName": job.get("productName") or "Farm produce",
        "quantity": float(job.get("quantity") or 0),
        "transporterName": payload.transporterName.strip(),
        "workDate": work_date,
        "amount": amount,
        "paymentMethod": payload.paymentMethod,
        "preferredPaymentMethod": payload.paymentMethod,
        "warehouseReference": (payload.paymentReference or "").strip() or None,
        "farmerPaidDirectly": bool(payload.farmerPaidDirectly),
        "farmerPaymentReference": (payload.farmerPaymentReference or "").strip() or None,
        "farmerPaidAt": now if payload.farmerPaidDirectly else None,
        "note": payload.note,
        "costOwner": "farmer",
        "farmerDeductionStatus": "settled_directly" if payload.farmerPaidDirectly else "pending_approval",
        "farmerDeductionRemaining": 0.0 if payload.farmerPaidDirectly else amount,
        "farmerDeductedAmount": 0.0,
        "status": "paid_directly" if payload.farmerPaidDirectly else "pending",
        "createdBy": ObjectId(str(current_user["_id"])),
        "createdAt": now,
        "updatedAt": now,
        "deletedAt": None,
    }
    result = await expenses.insert_one(doc)
    return {"success": True, "data": {"id": str(result.inserted_id), "amount": amount, "status": "paid_directly" if payload.farmerPaidDirectly else "pending", "farmerDeductionStatus": "settled_directly" if payload.farmerPaidDirectly else "pending_approval"}, "message": "Farmer direct payment recorded; no future farmer deduction or Local Hub payout will be made." if payload.farmerPaidDirectly else "Farmer-funded collection transport cost recorded. Admin approval is required before it is deducted from the farmer's next settlement; Local Hub will pay the verified transporter."}


@router.get("/hub/me/finance")
async def hub_finance_summary(current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    settlements = MongoDB.get_collection("hub_daily_partner_settlements")
    hub_filter = {"hubId": ObjectId(hub_id), "deletedAt": None}
    partner_rows = await settlements.find(hub_filter).sort("createdAt", -1).to_list(length=300)
    partner_users = await MongoDB.get_collection("users").find({"role": "delivery", "deletedAt": None}).sort("firstName", 1).to_list(length=500)
    partner_options = [{
        "id": str(user["_id"]),
        "name": f"{user.get('firstName') or ''} {user.get('lastName') or ''}".strip() or user.get("username") or "Delivery partner",
        "phone": user.get("phone") or "",
    } for user in partner_users]
    hub_record = await MongoDB.get_collection("warehouses").find_one({"_id": ObjectId(hub_id), "facilityType": "local_hub", "deletedAt": None})
    parent_warehouse_id = (hub_record or {}).get("parentWarehouseId")
    warehouse_refs = [parent_warehouse_id, str(parent_warehouse_id)] if parent_warehouse_id else [ObjectId(hub_id), hub_id]
    expense_collection = MongoDB.get_collection("hub_transport_expenses")
    expense_rows = await expense_collection.find({"warehouseId": {"$in": warehouse_refs}, "deletedAt": None}).sort("createdAt", -1).to_list(length=300)
    farmer_ids = list({row.get("farmerId") for row in expense_rows if row.get("farmerId")})
    farmer_users = await MongoDB.get_collection("users").find({"_id": {"$in": farmer_ids}}).to_list(length=300) if farmer_ids else []
    farmer_names = {str(user["_id"]): (f"{user.get('firstName') or ''} {user.get('lastName') or ''}".strip() or user.get("username") or "Farmer") for user in farmer_users}
    collection_jobs = await MongoDB.get_collection("warehouse_collections").find({
        "warehouseId": {"$in": warehouse_refs},
        "status": "arrived_warehouse",
        "deletedAt": None,
        "farmerId": {"$ne": None},
    }).sort("createdAt", -1).to_list(length=300)
    farmer_ids = list({row.get("farmerId") for row in collection_jobs + expense_rows if row.get("farmerId")})
    farmer_users = await MongoDB.get_collection("users").find({"_id": {"$in": farmer_ids}}).to_list(length=500) if farmer_ids else []
    farmer_names = {str(user["_id"]): (f"{user.get('firstName') or ''} {user.get('lastName') or ''}".strip() or user.get("username") or "Farmer") for user in farmer_users}
    collection_job_options = [{
        "id": str(job["_id"]),
        "collectionReference": str(job.get("orderNumber") or job.get("collectionReference") or job["_id"]),
        "orderId": str(job.get("orderId") or ""),
        "orderNumber": job.get("orderNumber") or job.get("eventOrderNumber") or "",
        "incomingStockId": str(job.get("incomingStockId") or ""),
        "farmerId": str(job.get("farmerId") or ""),
        "farmerName": farmer_names.get(str(job.get("farmerId")), "Farmer"),
        "productName": job.get("productName") or "Farm produce",
        "quantity": float(job.get("quantity") or 0),
    } for job in collection_jobs]
    total_partner = round(sum(float(x.get("totalPayable") or 0) for x in partner_rows), 2)
    total_collection = round(sum(float(x.get("amount") or 0) for x in expense_rows), 2)
    pending_collection = round(sum(float(x.get("amount") or 0) for x in expense_rows if x.get("status") in ("pending", "approved", "processing")), 2)
    pending_partner = round(sum(float(x.get("totalPayable") or 0) for x in partner_rows if x.get("status") in ("pending", "approved")), 2)
    return {"success": True, "data": {
        "hubId": hub_id,
        "dailyPartnerSettlements": [_finance_safe(x) for x in partner_rows],
        "collectionTransportExpenses": [{**_finance_safe(x), "farmerName": farmer_names.get(str(x.get("farmerId")), x.get("farmerName") or "Farmer")} for x in expense_rows],
        "deliveryPartners": partner_options,
        "availableCollectionJobs": collection_job_options,
        "totals": {"partnerPayable": total_partner, "collectionTransport": total_collection, "pendingCollectionTransport": pending_collection, "pendingPartnerPayable": pending_partner},
        "defaultDailyShiftPayment": 1000,
    }}


@router.post("/hub/me/finance/delivery-settlements")
async def create_hub_daily_delivery_settlement(payload: HubDailyDeliverySettlementRequest, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    if not ObjectId.is_valid(payload.partnerUserId):
        raise HTTPException(status_code=400, detail="Invalid delivery partner account")
    partner = await MongoDB.get_collection("users").find_one({"_id": ObjectId(payload.partnerUserId), "role": "delivery", "deletedAt": None})
    if not partner:
        raise HTTPException(status_code=404, detail="Delivery partner not found")
    try:
        work_date = datetime.strptime(payload.workDate, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="Work date must use YYYY-MM-DD")
    collection = MongoDB.get_collection("hub_daily_partner_settlements")
    existing = await collection.find_one({"hubId": ObjectId(hub_id), "partnerUserId": ObjectId(payload.partnerUserId), "workDate": work_date, "deletedAt": None})
    if existing:
        raise HTTPException(status_code=409, detail="A daily settlement already exists for this partner and date")
    total = round(float(payload.shiftPayment) + float(payload.approvedFuel) + float(payload.approvedOtherExpenses), 2)
    now = datetime.utcnow()
    doc = {
        "hubId": ObjectId(hub_id), "partnerUserId": ObjectId(payload.partnerUserId),
        "partnerName": f"{partner.get('firstName') or ''} {partner.get('lastName') or ''}".strip() or partner.get("username") or "Delivery partner",
        "workDate": work_date, "completedDeliveries": payload.completedDeliveries,
        "shiftPayment": round(payload.shiftPayment, 2), "approvedFuel": round(payload.approvedFuel, 2),
        "approvedOtherExpenses": round(payload.approvedOtherExpenses, 2), "totalPayable": total,
        "status": "pending", "note": payload.note, "createdBy": ObjectId(str(current_user["_id"])),
        "createdAt": now, "updatedAt": now, "deletedAt": None,
    }
    result = await collection.insert_one(doc)
    return {"success": True, "data": {"id": str(result.inserted_id), "totalPayable": total, "status": "pending"}, "message": "Daily delivery partner settlement recorded for review. This records the payable; it does not itself transfer money."}


@router.post("/hub/me/finance/collection-expenses/{expense_id}/pay")
async def pay_hub_collection_transport_expense(expense_id: str, payload: HubCollectionTransportPaymentRequest, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    hub = await MongoDB.get_collection("warehouses").find_one({"_id": ObjectId(hub_id), "facilityType": "local_hub", "deletedAt": None})
    parent_warehouse_id = (hub or {}).get("parentWarehouseId")
    if not parent_warehouse_id or not ObjectId.is_valid(expense_id):
        raise HTTPException(status_code=400, detail="Invalid collection expense or Local Hub assignment")
    expenses = MongoDB.get_collection("hub_transport_expenses")
    row = await expenses.find_one({"_id": ObjectId(expense_id), "warehouseId": {"$in": [parent_warehouse_id, str(parent_warehouse_id)]}, "deletedAt": None})
    if not row:
        raise HTTPException(status_code=404, detail="Farm collection expense was not found under this Local Hub's parent warehouse")
    if row.get("status") == "paid":
        return {"success": True, "data": _finance_safe(row), "message": "This transporter payment was already recorded"}
    if row.get("status") != "approved" or row.get("farmerDeductionStatus") not in ("approved", "partially_deducted", "deducted"):
        raise HTTPException(status_code=409, detail="Admin must approve the farmer-funded collection cost before the Local Hub can pay the transporter")
    now = datetime.utcnow()
    claim = await expenses.update_one(
        {"_id": row["_id"], "status": "approved"},
        {"$set": {"status": "processing", "paymentStartedAt": now, "paymentStartedBy": ObjectId(str(current_user["_id"])), "updatedAt": now}},
    )
    if not claim.modified_count:
        raise HTTPException(status_code=409, detail="Another Local Hub user is already processing this transporter payment")
    try:
        from app.services.ledger_service import ledger_service
        await ledger_service.record(
            amount=round(float(row.get("amount") or 0), 2),
            direction="debit",
            entry_type="farm_collection_transport_payout",
            reference=f"hub_transport_expense:{expense_id}",
            metadata={"warehouseId": str(parent_warehouse_id), "hubId": hub_id, "expenseId": expense_id, "paymentMethod": payload.paymentMethod, "paymentReference": payload.paymentReference.strip()},
        )
        result = await expenses.update_one(
            {"_id": row["_id"], "status": "processing"},
            {"$set": {"status": "paid", "paymentMethod": payload.paymentMethod, "paymentReference": payload.paymentReference.strip(), "paymentNote": payload.note, "paidBy": ObjectId(str(current_user["_id"])), "paidAt": datetime.utcnow(), "updatedAt": datetime.utcnow()}},
        )
        if not result.modified_count:
            raise RuntimeError("Could not finalize the collection transporter payment record")
    except Exception:
        logger = __import__("logging").getLogger(__name__)
        logger.exception("Local Hub collection transporter payout failed")
        await expenses.update_one({"_id": row["_id"], "status": "processing"}, {"$set": {"status": "approved", "updatedAt": datetime.utcnow()}})
        raise HTTPException(status_code=503, detail="Could not record the transporter payment. The expense remains approved.")
    updated = await expenses.find_one({"_id": row["_id"]})
    return {"success": True, "data": _finance_safe(updated), "message": "Farm collection transporter payment recorded by Local Hub"}


@router.post("/hub/me/finance/delivery-settlements/{settlement_id}/pay")
async def pay_hub_delivery_settlement(settlement_id: str, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    if not ObjectId.is_valid(settlement_id):
        raise HTTPException(status_code=400, detail="Invalid settlement reference")
    collection = MongoDB.get_collection("hub_daily_partner_settlements")
    settlement = await collection.find_one({"_id": ObjectId(settlement_id), "hubId": ObjectId(hub_id), "deletedAt": None})
    if not settlement:
        raise HTTPException(status_code=404, detail="Daily partner settlement not found for this hub")
    if settlement.get("status") == "paid":
        return {"success": True, "data": _finance_safe(settlement), "message": "This daily payment was already recorded as paid"}
    if settlement.get("status") not in ("pending", "approved"):
        raise HTTPException(status_code=409, detail="This settlement cannot be paid from its current status")
    now = datetime.utcnow()
    claim = await collection.update_one(
        {"_id": settlement["_id"], "hubId": ObjectId(hub_id), "status": settlement.get("status")},
        {"$set": {"status": "processing", "paymentStartedAt": now, "paidBy": ObjectId(str(current_user["_id"])), "updatedAt": now}},
    )
    if not claim.modified_count:
        raise HTTPException(status_code=409, detail="Another user is already processing this settlement")
    try:
        from app.repositories.wallet_repository import wallet_transaction_repository
        prior_credit = await wallet_transaction_repository.get_by_reference_id(settlement_id, "hub_daily_partner_settlement")
        if prior_credit:
            await collection.update_one({"_id": settlement["_id"], "status": "processing"}, {"$set": {"status": "paid", "paidAt": datetime.utcnow(), "updatedAt": datetime.utcnow()}})
            updated = await collection.find_one({"_id": settlement["_id"]})
            return {"success": True, "data": _finance_safe(updated), "message": "Previously recorded wallet credit reconciled; no duplicate payment was made"}
        from app.services.payment_service import PaymentService
        credited = await PaymentService._credit_wallet(
            str(settlement["partnerUserId"]),
            round(float(settlement.get("totalPayable") or 0), 2),
            f"Local Hub daily shift payment for {settlement.get('workDate').strftime('%Y-%m-%d') if settlement.get('workDate') else 'work date'}",
            settlement_id,
            "hub_daily_partner_settlement",
        )
        if not credited:
            await collection.update_one({"_id": settlement["_id"], "status": "processing"}, {"$set": {"status": "pending", "updatedAt": datetime.utcnow()}})
            raise HTTPException(status_code=503, detail="Partner wallet credit failed. Settlement remains pending.")
        await collection.update_one({"_id": settlement["_id"], "status": "processing"}, {"$set": {"status": "paid", "paidAt": datetime.utcnow(), "updatedAt": datetime.utcnow()}})
        from app.services.ledger_service import ledger_service
        await ledger_service.record(
            amount=round(float(settlement.get("totalPayable") or 0), 2),
            direction="debit",
            entry_type="hub_daily_partner_payout",
            user_id=str(settlement["partnerUserId"]),
            reference=f"hub_daily_partner_settlement:{settlement_id}",
            metadata={"hubId": hub_id, "settlementId": settlement_id},
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Local Hub daily partner payout failed")
        await collection.update_one({"_id": settlement["_id"], "status": "processing"}, {"$set": {"status": "pending", "updatedAt": datetime.utcnow()}})
        raise HTTPException(status_code=503, detail="Could not complete the partner wallet payout; settlement remains pending")
    updated = await collection.find_one({"_id": settlement["_id"]})
    return {"success": True, "data": _finance_safe(updated), "message": "Daily payment credited to the delivery partner wallet"}
