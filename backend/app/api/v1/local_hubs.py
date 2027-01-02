from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Optional, List
import secrets
import os
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, EmailStr, validator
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
from app.core.security import Security, validate_password_strength
from app.services.auth_service import AuthService
from app.utils.helpers import normalize_phone_number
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
    serviceAreas: List[str] = Field(default_factory=list, max_length=200)
    pickupRadiusKm: float = Field(default=15, ge=1, le=100)




class WarehouseDeliveryPartnerCreate(BaseModel):
    firstName: str = Field(..., min_length=1, max_length=60)
    lastName: str = Field(..., min_length=1, max_length=60)
    phone: str = Field(..., min_length=8, max_length=20)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    address: str = Field(..., min_length=5, max_length=500)
    emergencyContact: Optional[str] = Field(None, max_length=20)
    dateOfBirth: Optional[str] = None
    identityType: Optional[str] = Field(None, max_length=40)
    identityNumber: Optional[str] = Field(None, max_length=80)
    drivingLicenseNumber: Optional[str] = Field(None, max_length=80)
    drivingLicenseExpiry: Optional[str] = None
    vehicleType: str = Field(..., min_length=2, max_length=40)
    vehicleNumber: str = Field(..., min_length=4, max_length=30)
    vehicleModel: Optional[str] = Field(None, max_length=100)
    vehicleYear: Optional[int] = Field(None, ge=1980, le=2100)
    fuelType: Optional[str] = Field(None, max_length=30)
    capacity: float = Field(..., gt=0, le=5000)
    insuranceNumber: Optional[str] = Field(None, max_length=100)
    insuranceExpiry: Optional[str] = None

    @validator("phone")
    def normalize_partner_phone(cls, value):
        return normalize_phone_number(value)

    @validator("email")
    def normalize_partner_email(cls, value):
        return str(value).strip().lower()


class WarehouseExistingPartnerAdd(BaseModel):
    identifier: str = Field(..., min_length=3, max_length=160)

class LocalHubCoverageUpdate(BaseModel):
    serviceAreas: List[str] = Field(default_factory=list, max_length=200)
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



async def _facility_record(facility_id: str, facility_type: str):
    query = {"_id": ObjectId(facility_id), "deletedAt": None}
    if facility_type == "local_hub":
        query["facilityType"] = "local_hub"
    else:
        query["$or"] = [{"facilityType": {"$ne": "local_hub"}}, {"facilityType": {"$exists": False}}]
    facility = await MongoDB.get_collection("warehouses").find_one(query)
    if not facility or facility.get("isActive") is False:
        return None
    if str(facility.get("status") or "active").lower() not in ("active", "approved"):
        return None
    return facility


async def _facility_manager_context(current_user: dict):
    if current_user.get("role") != "warehouse":
        raise HTTPException(status_code=403, detail="Only facility managers can manage delivery partners")
    if current_user.get("facilityType") == "local_hub":
        facility_id = _hub_id(current_user)
        facility_type = "local_hub"
        facility = await _facility_record(facility_id, facility_type)
    else:
        facility = await warehouse_repository.get_by_manager(str(current_user["_id"]))
        facility_id = str((facility or {}).get("_id") or "")
        facility_type = "warehouse"
    if not facility or not ObjectId.is_valid(facility_id):
        raise HTTPException(status_code=404, detail="The facility assigned to this manager was not found")
    return facility_id, facility_type, facility


async def _facility_delivery_partner_rows(facility_id: str, facility_type: str, status_filter: Optional[str] = None):
    query = {"facilityId": ObjectId(facility_id), "facilityType": facility_type, "deletedAt": None}
    if status_filter and status_filter != "all":
        query["status"] = status_filter
    rows = await MongoDB.get_collection("facility_delivery_partners").find(query).sort("createdAt", -1).to_list(length=500)
    users = MongoDB.get_collection("users")
    output = []
    for row in rows:
        partner_id = str(row.get("deliveryPartnerId") or "")
        profile = await delivery_repository.get_by_id(partner_id) if ObjectId.is_valid(partner_id) else None
        user_id = str(row.get("userId") or (profile or {}).get("userId") or "")
        user = await users.find_one({"_id": ObjectId(user_id)}) if ObjectId.is_valid(user_id) else None
        full_name = " ".join(part for part in (str((user or {}).get("firstName") or "").strip(), str((user or {}).get("lastName") or "").strip()) if part).strip()
        created_at = row.get("createdAt")
        approved_at = row.get("approvedAt")
        output.append({
            "id": str(row.get("_id") or ""),
            "deliveryPartnerId": partner_id,
            "partnerCode": await delivery_repository.ensure_display_id(partner_id) if ObjectId.is_valid(partner_id) else "",
            "name": full_name or (profile or {}).get("name") or "Delivery Partner",
            "phone": (user or {}).get("phone") or (profile or {}).get("phone") or "",
            "email": (user or {}).get("email") or "",
            "vehicleType": row.get("vehicleType") or (profile or {}).get("vehicleType") or "",
            "vehicleNumber": row.get("vehicleNumber") or (profile or {}).get("vehicleNumber") or "",
            "vehicleModel": row.get("vehicleModel") or (profile or {}).get("vehicleModel") or "",
            "capacity": row.get("capacity") or (profile or {}).get("capacity") or (profile or {}).get("maxCapacityKg") or 0,
            "fuelType": row.get("fuelType") or (profile or {}).get("fuelType") or "",
            "status": row.get("status") or "pending",
            "isVerified": bool((profile or {}).get("isVerified")),
            "isAvailable": bool((profile or {}).get("isAvailable", True)) and (profile or {}).get("status") in ("available", None),
            "createdAt": created_at.isoformat() if isinstance(created_at, datetime) else created_at,
            "approvedAt": approved_at.isoformat() if isinstance(approved_at, datetime) else approved_at,
            "ownershipTransferredFrom": str(row.get("transferredFromFacilityId") or "") or None,
        })
    return output


@router.get("/delivery/me/facility-directory")
async def delivery_facility_directory(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can view facilities")
    facilities = await MongoDB.get_collection("warehouses").find({"deletedAt": None}).sort("name", 1).to_list(length=1000)
    output = []
    for facility in facilities:
        facility_type = "local_hub" if facility.get("facilityType") == "local_hub" else "warehouse"
        if facility.get("isActive") is False or str(facility.get("status") or "active").lower() not in ("active", "approved"):
            continue
        output.append({
            "id": str(facility["_id"]),
            "facilityType": facility_type,
            "name": facility.get("name") or facility.get("warehouseName") or ("Local Hub" if facility_type == "local_hub" else "Warehouse"),
            "district": facility.get("district") or (facility.get("address") or {}).get("district") or "",
            "address": facility.get("address") or {},
        })
    return {"success": True, "data": {"facilities": output}}


@router.get("/delivery/me/facility-partners")
async def delivery_my_facility_memberships(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can view facility memberships")
    profile = await delivery_repository.get_by_user_id(str(current_user["_id"]))
    if not profile:
        raise HTTPException(status_code=409, detail="Complete your delivery partner profile before applying to a facility")
    rows = await MongoDB.get_collection("facility_delivery_partners").find({
        "deliveryPartnerId": ObjectId(str(profile["_id"])), "deletedAt": None,
    }).sort("createdAt", -1).to_list(length=100)
    facilities = MongoDB.get_collection("warehouses")
    output = []
    for row in rows:
        facility_id = str(row.get("facilityId") or "")
        facility = await facilities.find_one({"_id": ObjectId(facility_id)}) if ObjectId.is_valid(facility_id) else None
        created_at = row.get("createdAt")
        approved_at = row.get("approvedAt")
        transferred_at = row.get("transferredAt")
        output.append({
            "id": str(row["_id"]),
            "facilityId": facility_id,
            "facilityType": row.get("facilityType"),
            "facilityName": (facility or {}).get("name") or (facility or {}).get("warehouseName") or "Facility",
            "status": row.get("status"),
            "createdAt": created_at.isoformat() if isinstance(created_at, datetime) else created_at,
            "approvedAt": approved_at.isoformat() if isinstance(approved_at, datetime) else approved_at,
            "transferredAt": transferred_at.isoformat() if isinstance(transferred_at, datetime) else transferred_at,
        })
    return {"success": True, "data": {"memberships": output, "activeOwner": next((row for row in output if row["status"] == "approved"), None)}}


@router.post("/delivery/me/facility-partners/apply")
async def delivery_apply_for_facility(payload: dict, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can apply to a facility")
    facility_id = str(payload.get("facilityId") or "").strip()
    facility_type = str(payload.get("facilityType") or "").strip().lower()
    if not ObjectId.is_valid(facility_id) or facility_type not in ("warehouse", "local_hub"):
        raise HTTPException(status_code=422, detail="Select a valid warehouse or Local Hub")
    facility = await _facility_record(facility_id, facility_type)
    if not facility:
        raise HTTPException(status_code=404, detail="The selected facility is not active")
    profile = await delivery_repository.get_by_user_id(str(current_user["_id"]))
    if not profile:
        raise HTTPException(status_code=409, detail="Complete your delivery partner profile before applying")
    partner_id = str(profile["_id"])
    collection = MongoDB.get_collection("facility_delivery_partners")
    existing_owner = await collection.find_one({
        "deliveryPartnerId": ObjectId(partner_id), "status": "approved", "deletedAt": None,
        "$or": [{"facilityId": {"$ne": ObjectId(facility_id)}}, {"facilityType": {"$ne": facility_type}}],
    })
    if existing_owner:
        raise HTTPException(status_code=409, detail="You already belong to another facility. Ask that facility manager to complete an explicit ownership transfer before applying here.")
    existing = await collection.find_one({
        "facilityId": ObjectId(facility_id), "facilityType": facility_type,
        "deliveryPartnerId": ObjectId(partner_id), "deletedAt": None, "status": {"$in": ["pending", "approved"]},
    })
    if existing:
        raise HTTPException(status_code=409, detail=f"You already have a {existing.get('status')} application for this facility")
    now = datetime.utcnow()
    result = await collection.insert_one({
        "facilityId": ObjectId(facility_id), "facilityType": facility_type,
        "deliveryPartnerId": ObjectId(partner_id), "userId": ObjectId(str(current_user["_id"])),
        "vehicleType": profile.get("vehicleType"), "vehicleNumber": profile.get("vehicleNumber"),
        "vehicleModel": profile.get("vehicleModel"), "capacity": profile.get("capacity") or profile.get("maxCapacityKg") or profile.get("vehicleCapacity"),
        "fuelType": profile.get("fuelType"), "status": "approved", "createdAt": now, "updatedAt": now, "deletedAt": None,
    })
    return {"success": True, "data": {"applicationId": str(result.inserted_id), "status": "pending"}, "message": "Facility delivery partner application submitted"}


@router.get("/facility/me/delivery-partner-directory")
async def facility_delivery_partner_directory(current_user: dict = Depends(get_current_user)):
    source_id, source_type, _ = await _facility_manager_context(current_user)
    facilities = await MongoDB.get_collection("warehouses").find({"deletedAt": None}).sort("name", 1).to_list(length=1000)
    output = []
    for facility in facilities:
        facility_type = "local_hub" if facility.get("facilityType") == "local_hub" else "warehouse"
        facility_id = str(facility.get("_id") or "")
        if facility_id == source_id and facility_type == source_type:
            continue
        if facility.get("isActive") is False or str(facility.get("status") or "active").lower() not in ("active", "approved"):
            continue
        output.append({
            "id": facility_id,
            "facilityType": facility_type,
            "name": facility.get("name") or facility.get("warehouseName") or ("Local Hub" if facility_type == "local_hub" else "Warehouse"),
            "district": facility.get("district") or ((facility.get("address") or {}).get("district") if isinstance(facility.get("address"), dict) else "") or "",
            "address": facility.get("address") or {},
        })
    return {"success": True, "data": {"facilities": output}}




@router.post("/facility/me/delivery-partners/create")
@router.post("/warehouse/me/delivery-partners/create")
async def create_warehouse_delivery_partner(payload: WarehouseDeliveryPartnerCreate, current_user: dict = Depends(get_current_user)):
    """Create a delivery login/profile and assign it directly to this warehouse."""
    import logging
    logger = logging.getLogger(__name__)
    facility_id, facility_type, facility = await _facility_manager_context(current_user)
    users = MongoDB.get_collection("users")
    memberships = MongoDB.get_collection("facility_delivery_partners")
    email = str(payload.email).strip().lower()
    phone = normalize_phone_number(payload.phone)

    # Unique indexes also include soft-deleted documents. Detect an abandoned
    # account from a previous failed attempt by this same warehouse and clean
    # only that orphan before retrying; never delete an unrelated account.
    prior = await users.find_one({"$or": [{"email": email}, {"phone": phone}]})
    if prior:
        prior_id = str(prior.get("_id") or "")
        prior_facility = str(prior.get("createdByFacilityId") or "")
        prior_role = prior.get("role")
        prior_membership = await memberships.find_one({
            "userId": prior.get("_id"), "deletedAt": None,
            "status": "approved",
        })
        if prior.get("deletedAt") is not None and prior_role == "delivery" and prior_facility in ("", facility_id) and str(prior.get("email") or "").strip().lower() == email and normalize_phone_number(str(prior.get("phone") or "")) == phone and not prior_membership:
            # A previous failed registration may have soft-deleted the user
            # before facility metadata was written. The email AND phone both
            # match this submitted payload, and no active membership exists.
            prior_profile_query = {"userId": {"$in": [prior["_id"], str(prior["_id"])]}}
            await MongoDB.get_collection("delivery_profiles").delete_many(prior_profile_query)
            await users.delete_one({"_id": prior["_id"], "deletedAt": {"$ne": None}})
        else:
            raise HTTPException(status_code=409, detail="This email address or mobile number already belongs to an account. Use Add Existing Partner to assign an existing Delivery Partner, or enter unused contact details.")

    valid_password, password_message = validate_password_strength(payload.password)
    if not valid_password:
        raise HTTPException(status_code=422, detail=password_message)

    now = datetime.utcnow()
    user = None
    profile = None
    stage = "account registration"
    try:
        user_data = {
            "email": email, "phone": phone, "password": payload.password,
            "first_name": payload.firstName.strip(), "last_name": payload.lastName.strip(),
            "role": "delivery", "vehicleType": payload.vehicleType,
            "vehicleNumber": payload.vehicleNumber.strip().upper(),
            "vehicleModel": payload.vehicleModel, "vehicleYear": payload.vehicleYear,
            "capacity": float(payload.capacity), "fuelType": payload.fuelType,
        }
        user = await AuthService.register_user(user_data)
        if not user or not user.get("_id"):
            raise RuntimeError("User account could not be saved")
        user_id = str(user["_id"])

        stage = "facility ownership setup"
        await users.update_one({"_id": ObjectId(user_id)}, {"$set": {
            "mustChangePassword": True, "createdByFacilityId": ObjectId(facility_id),
            "createdByFacilityType": facility_type, "updatedAt": now,
        }})

        stage = "delivery profile lookup"
        profile = await delivery_repository.get_by_user_id(user_id)
        if not profile:
            raise RuntimeError("Delivery profile was not found after account registration")

        stage = "delivery profile details"
        profile_updated = await delivery_repository.update({"_id": profile["_id"]}, {
            "address": payload.address.strip(), "emergencyContact": payload.emergencyContact,
            "dateOfBirth": payload.dateOfBirth, "identityType": payload.identityType,
            "identityNumber": payload.identityNumber, "drivingLicenseNumber": payload.drivingLicenseNumber,
            "drivingLicenseExpiry": payload.drivingLicenseExpiry, "insuranceNumber": payload.insuranceNumber,
            "insuranceExpiry": payload.insuranceExpiry, "vehicleNumber": payload.vehicleNumber.strip().upper(),
            "vehicleType": payload.vehicleType, "vehicleModel": payload.vehicleModel,
            "vehicleYear": payload.vehicleYear, "fuelType": payload.fuelType,
            "capacity": float(payload.capacity), "isVerified": False, "updatedAt": now,
        })
        if not profile_updated:
            raise RuntimeError("Delivery profile details could not be saved")

        stage = "Partner ID generation"
        partner_id = str(profile["_id"])
        display_id = await delivery_repository.ensure_display_id(partner_id)
        if not display_id:
            raise RuntimeError("Partner ID could not be generated")

        stage = "facility membership creation"
        membership_result = await memberships.insert_one({
            "facilityId": ObjectId(facility_id), "facilityType": facility_type,
            "deliveryPartnerId": ObjectId(partner_id), "userId": ObjectId(user_id),
            "vehicleType": payload.vehicleType, "vehicleNumber": payload.vehicleNumber.strip().upper(),
            "vehicleModel": payload.vehicleModel, "capacity": float(payload.capacity),
            "fuelType": payload.fuelType, "status": "approved", "createdAt": now,
            "createdBy": ObjectId(str(current_user["_id"])), "updatedAt": now, "deletedAt": None,
        })
        membership_id = str(membership_result.inserted_id)
    except Exception as exc:
        logger.exception("Delivery partner onboarding failed during %s for warehouse %s", stage, facility_id)
        # Roll back only records created by this request. Hard deletion is
        # required here because users.email and users.phone have global unique
        # indexes; soft-deleting would still block a retry with the same values.
        if user and user.get("_id"):
            user_id_for_cleanup = str(user["_id"])
            await memberships.delete_many({
                "facilityId": ObjectId(facility_id),
                "userId": ObjectId(user_id_for_cleanup),
                "createdBy": ObjectId(str(current_user["_id"])),
            })
            profile_for_cleanup = await delivery_repository.get_by_user_id(user_id_for_cleanup)
            if profile_for_cleanup:
                await MongoDB.get_collection("delivery_profiles").delete_one({"_id": profile_for_cleanup["_id"]})
            await users.delete_one({"_id": ObjectId(user_id_for_cleanup)})
        if isinstance(exc, HTTPException):
            raise
        safe_detail = str(exc).strip() or "Unknown database or validation error"
        raise HTTPException(status_code=500, detail=f"Delivery partner creation failed during {stage}: {safe_detail}") from exc

    otp_sent = False
    try:
        from app.api.v1.auth import _send_registration_otp
        otp_result = await _send_registration_otp(user, phone)
        otp_sent = bool(otp_result.get("sent"))
    except Exception:
        logger.exception("Delivery partner created but registration OTP could not be sent")
    return {"success": True, "data": {
        "userId": user_id, "deliveryPartnerId": partner_id, "partnerCode": display_id,
        "membershipId": membership_id, "loginMethods": ["email", "phone"],
        "verificationRequired": True, "otpSent": otp_sent, "membershipStatus": "approved",
        "facilityName": facility.get("name") or facility.get("warehouseName") or ("Local Hub" if facility_type == "local_hub" else "Main Warehouse"),
    }, "message": "Delivery partner account created and assigned to this facility. Mobile verification and KYC are still required before delivery assignment."}


@router.get("/facility/me/delivery-partners/search-existing")
@router.get("/warehouse/me/delivery-partners/search-existing")
async def search_existing_warehouse_delivery_partner(q: str = Query(..., min_length=3, max_length=160), current_user: dict = Depends(get_current_user)):
    facility_id, facility_type, _ = await _facility_manager_context(current_user)
    term = q.strip()
    users = MongoDB.get_collection("users")
    candidates = []
    if "@" in term:
        candidates = await users.find({"email": term.lower(), "role": "delivery", "deletedAt": None}, {"passwordHash": 0}).limit(10).to_list(length=10)
    else:
        candidates = await users.find({"$or": [{"phone": term}, {"username": term.lower()}], "role": "delivery", "deletedAt": None}, {"passwordHash": 0}).limit(10).to_list(length=10)
    profiles = await MongoDB.get_collection("delivery_profiles").find({"displayId": term, "deletedAt": None}).limit(10).to_list(length=10)
    known_user_ids = {str(user.get("_id")) for user in candidates}
    for profile_match in profiles:
        profile_user_id = str(profile_match.get("userId") or "")
        if ObjectId.is_valid(profile_user_id) and profile_user_id not in known_user_ids:
            matched_user = await users.find_one({"_id": ObjectId(profile_user_id), "role": "delivery", "deletedAt": None}, {"passwordHash": 0})
            if matched_user:
                candidates.append(matched_user)
                known_user_ids.add(profile_user_id)
    output = []
    for user in candidates:
        uid = str(user["_id"])
        profile = await delivery_repository.get_by_user_id(uid)
        if not profile:
            continue
        partner_id = str(profile["_id"])
        membership = await MongoDB.get_collection("facility_delivery_partners").find_one({"deliveryPartnerId": ObjectId(partner_id), "status": "approved", "deletedAt": None})
        same_facility = bool(membership and str(membership.get("facilityId")) == facility_id and membership.get("facilityType") == facility_type)
        output.append({
            "userId": uid, "deliveryPartnerId": partner_id,
            "partnerCode": await delivery_repository.ensure_display_id(partner_id),
            "name": " ".join(x for x in [user.get("firstName", ""), user.get("lastName", "")] if x).strip(),
            "phone": user.get("phone") or "", "email": user.get("email") or "",
            "username": user.get("username") or "", "isVerified": bool(user.get("isVerified") and profile.get("isVerified")),
            "vehicleType": profile.get("vehicleType") or "", "vehicleNumber": profile.get("vehicleNumber") or "",
            "capacity": profile.get("capacity") or profile.get("maxCapacityKg") or 0,
            "currentFacility": membership.get("facilityId") if membership else None,
            "alreadyInThisFacility": same_facility, "alreadyInThisWarehouse": same_facility,
            "ownedByAnotherFacility": bool(membership and not same_facility),
        })
    return {"success": True, "data": {"partners": output}}


@router.post("/facility/me/delivery-partners/add-existing")
@router.post("/warehouse/me/delivery-partners/add-existing")
async def add_existing_warehouse_delivery_partner(payload: WarehouseExistingPartnerAdd, current_user: dict = Depends(get_current_user)):
    facility_id, facility_type, _ = await _facility_manager_context(current_user)
    term = payload.identifier.strip()
    users = MongoDB.get_collection("users")
    user = await users.find_one({"$or": [{"email": term.lower()}, {"phone": term}, {"username": term.lower()}], "role": "delivery", "deletedAt": None})
    if not user:
        raise HTTPException(status_code=404, detail="No existing Delivery Partner account found. Create a new partner account instead.")
    profile = await delivery_repository.get_by_user_id(str(user["_id"]))
    if not profile:
        raise HTTPException(status_code=409, detail="This account does not have a completed Delivery Partner profile.")
    if not bool(user.get("isVerified")) or not bool(profile.get("isVerified")):
        raise HTTPException(status_code=409, detail="This existing partner must complete mobile verification and KYC before being added.")
    partner_id = str(profile["_id"])
    memberships = MongoDB.get_collection("facility_delivery_partners")
    owner = await memberships.find_one({"deliveryPartnerId": ObjectId(partner_id), "status": "approved", "deletedAt": None})
    if owner:
        if str(owner.get("facilityId")) == facility_id and owner.get("facilityType") == facility_type:
            raise HTTPException(status_code=409, detail="This partner is already assigned to your warehouse.")
        raise HTTPException(status_code=409, detail="This partner already belongs to another facility. Use the formal ownership-transfer workflow.")
    pending = await memberships.find_one({"facilityId": ObjectId(facility_id), "facilityType": "warehouse", "deliveryPartnerId": ObjectId(partner_id), "status": "pending", "deletedAt": None})
    if pending:
        raise HTTPException(status_code=409, detail="An application for this partner is already pending.")
    now = datetime.utcnow()
    result = await memberships.insert_one({
        "facilityId": ObjectId(facility_id), "facilityType": facility_type,
        "deliveryPartnerId": ObjectId(partner_id), "userId": user["_id"],
        "vehicleType": profile.get("vehicleType"), "vehicleNumber": profile.get("vehicleNumber"),
        "vehicleModel": profile.get("vehicleModel"), "capacity": profile.get("capacity") or profile.get("maxCapacityKg"),
        "fuelType": profile.get("fuelType"), "status": "approved", "approvedAt": now, "createdAt": now,
        "createdBy": ObjectId(str(current_user["_id"])), "updatedAt": now, "deletedAt": None,
    })
    return {"success": True, "data": {"deliveryPartnerId": partner_id, "membershipId": str(result.inserted_id), "status": "approved"}, "message": "Verified delivery partner assigned to this facility."}

@router.get("/facility/me/delivery-partners")
@router.get("/warehouse/me/delivery-partners")
async def list_warehouse_delivery_partners(current_user: dict = Depends(get_current_user)):
    facility_id, facility_type, facility = await _facility_manager_context(current_user)
    rows = await _facility_delivery_partner_rows(facility_id, facility_type, "all")
    return {"success": True, "data": {"facility": {"id": facility_id, "facilityType": facility_type, "name": facility.get("name") or facility.get("warehouseName") or ("Local Hub" if facility_type == "local_hub" else "Warehouse")}, "applications": rows,
        "members": [row for row in rows if row["status"] == "approved"],
        "counts": {"all": len(rows), "pending": sum(1 for row in rows if row["status"] == "pending"), "approved": sum(1 for row in rows if row["status"] == "approved"), "rejected": sum(1 for row in rows if row["status"] == "rejected"), "revoked": sum(1 for row in rows if row["status"] == "revoked")}}}


@router.put("/warehouse/me/delivery-partners/applications/{application_id}")
async def review_warehouse_delivery_partner_application(application_id: str, decision: str = Query(..., pattern="^(approve|reject)$"), current_user: dict = Depends(get_current_user)):
    facility_id, facility_type, _ = await _facility_manager_context(current_user)
    if facility_type != "warehouse":
        raise HTTPException(status_code=403, detail="Only main warehouse managers can review warehouse delivery partner applications")
    if not ObjectId.is_valid(application_id):
        raise HTTPException(status_code=400, detail="Invalid partner application ID")
    collection = MongoDB.get_collection("facility_delivery_partners")
    application = await collection.find_one({"_id": ObjectId(application_id), "facilityId": ObjectId(facility_id), "facilityType": "warehouse", "status": "pending", "deletedAt": None})
    if not application:
        raise HTTPException(status_code=404, detail="Pending application not found for this warehouse")
    partner_id = str(application.get("deliveryPartnerId") or "")
    profile = await delivery_repository.get_by_id(partner_id) if ObjectId.is_valid(partner_id) else None
    if decision == "approve":
        if not profile or profile.get("deletedAt") or not profile.get("isVerified"):
            raise HTTPException(status_code=409, detail="Only an active, verified delivery partner can be approved")
        other_owner = await collection.find_one({"deliveryPartnerId": ObjectId(partner_id), "status": "approved", "deletedAt": None, "facilityId": {"$ne": ObjectId(facility_id)}})
        if other_owner:
            raise HTTPException(status_code=409, detail="This delivery partner is owned by another facility. Complete an explicit ownership transfer first.")
    now = datetime.utcnow()
    update = {"status": "approved" if decision == "approve" else "rejected", "reviewedAt": now, "reviewedBy": ObjectId(str(current_user["_id"])), "updatedAt": now}
    if decision == "approve":
        update["approvedAt"] = now
    await collection.update_one({"_id": application["_id"], "status": "pending"}, {"$set": update})
    return {"success": True, "data": {"applicationId": application_id, "deliveryPartnerId": partner_id, "status": update["status"]}, "message": "Delivery partner " + update["status"]}


@router.delete("/warehouse/me/delivery-partners/{partner_id}")
async def remove_warehouse_delivery_partner(partner_id: str, current_user: dict = Depends(get_current_user)):
    """Revoke this warehouse's membership without deleting the partner's login or profile."""
    facility_id, facility_type, _ = await _facility_manager_context(current_user)
    if facility_type != "warehouse":
        raise HTTPException(status_code=403, detail="Only main warehouse managers can remove warehouse delivery partners")
    if not ObjectId.is_valid(partner_id):
        raise HTTPException(status_code=400, detail="Invalid delivery partner ID")
    collection = MongoDB.get_collection("facility_delivery_partners")
    member = await collection.find_one({
        "facilityId": ObjectId(facility_id), "facilityType": "warehouse",
        "deliveryPartnerId": ObjectId(partner_id), "status": {"$in": ["approved", "pending", "rejected"]},
        "deletedAt": None,
    })
    if not member:
        raise HTTPException(status_code=404, detail="Active or pending partner membership was not found for this warehouse")

    if member.get("status") == "approved":
        active_job = await MongoDB.get_collection("delivery_jobs").find_one({
            "assignedByFacilityId": ObjectId(facility_id),
            "assignedPartnerId": ObjectId(partner_id),
            "status": {"$in": [JOB_OPEN, "accepted", "picked_up", "in_transit"]},
            "deletedAt": None,
        })
        if active_job:
            raise HTTPException(status_code=409, detail="Reassign or complete this partner's active delivery before removing them")

    now = datetime.utcnow()
    await collection.update_one(
        {"_id": member["_id"], "status": member.get("status")},
        {"$set": {
            "status": "revoked", "revokedAt": now,
            "revokedBy": ObjectId(str(current_user["_id"])),
            "revokedFromStatus": member.get("status"), "updatedAt": now,
        }},
    )
    await MongoDB.get_collection("delivery_jobs").update_many(
        {"assignedByFacilityId": ObjectId(facility_id), "status": JOB_OPEN, "assignedPartnerId": {"$exists": False}},
        {"$pull": {"eligiblePartnerIds": ObjectId(partner_id)}},
    )
    return {"success": True, "data": {"deliveryPartnerId": partner_id, "status": "revoked"}, "message": "Delivery partner removed from this warehouse. Their AgriConnect login and profile remain active."}


@router.post("/facility/me/delivery-partners/{partner_id}/transfer-ownership")
async def transfer_facility_delivery_partner_ownership(partner_id: str, payload: dict, current_user: dict = Depends(get_current_user)):
    source_id, source_type, _ = await _facility_manager_context(current_user)
    if not ObjectId.is_valid(partner_id):
        raise HTTPException(status_code=400, detail="Invalid delivery partner ID")
    target_id = str(payload.get("targetFacilityId") or "").strip()
    target_type = str(payload.get("targetFacilityType") or "").strip().lower()
    if not ObjectId.is_valid(target_id) or target_type not in ("warehouse", "local_hub"):
        raise HTTPException(status_code=422, detail="Select a valid destination facility")
    if target_id == source_id and target_type == source_type:
        raise HTTPException(status_code=422, detail="The partner is already assigned to this facility")
    target = await _facility_record(target_id, target_type)
    if not target:
        raise HTTPException(status_code=404, detail="Destination facility is not active")
    collection = MongoDB.get_collection("facility_delivery_partners")
    current = await collection.find_one({"facilityId": ObjectId(source_id), "facilityType": source_type, "deliveryPartnerId": ObjectId(partner_id), "status": "approved", "deletedAt": None})
    if not current:
        raise HTTPException(status_code=404, detail="This facility does not own the selected delivery partner")
    if await collection.find_one({"facilityId": ObjectId(target_id), "facilityType": target_type, "deliveryPartnerId": ObjectId(partner_id), "status": "approved", "deletedAt": None}):
        raise HTTPException(status_code=409, detail="The destination facility already owns this delivery partner")
    active_job = await MongoDB.get_collection("delivery_jobs").find_one({"assignedPartnerId": ObjectId(partner_id), "status": {"$in": [JOB_OPEN, "accepted", "picked_up", "in_transit"]}, "deletedAt": None})
    if active_job:
        raise HTTPException(status_code=409, detail="Complete or reassign all active delivery jobs before transferring partner ownership")
    now = datetime.utcnow()
    await collection.update_one({"_id": current["_id"], "status": "approved"}, {"$set": {"status": "transferred", "transferredAt": now, "transferredToFacilityId": ObjectId(target_id), "transferredToFacilityType": target_type, "transferredBy": ObjectId(str(current_user["_id"])), "updatedAt": now}})
    new_row = {key: current.get(key) for key in ("deliveryPartnerId", "userId", "vehicleType", "vehicleNumber", "vehicleModel", "capacity", "fuelType")}
    new_row.update({"facilityId": ObjectId(target_id), "facilityType": target_type, "status": "approved", "createdAt": now, "updatedAt": now, "approvedAt": now, "transferredFromFacilityId": ObjectId(source_id), "transferredFromFacilityType": source_type, "transferredAt": now, "transferredBy": ObjectId(str(current_user["_id"])), "deletedAt": None})
    result = await collection.insert_one(new_row)
    return {"success": True, "data": {"deliveryPartnerId": partner_id, "fromFacilityId": source_id, "toFacilityId": target_id, "newMembershipId": str(result.inserted_id), "status": "approved"}, "message": "Delivery partner ownership transferred successfully"}


@router.post("/hub/me/delivery-partners/{partner_id}/transfer-ownership")
async def transfer_hub_delivery_partner_ownership(partner_id: str, payload: dict, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    current_user["role"] = "warehouse"
    current_user["facilityId"] = hub_id
    current_user["facilityType"] = "local_hub"
    return await transfer_facility_delivery_partner_ownership(partner_id, payload, current_user)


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
    parent_values = [parent["_id"], str(parent["_id"])]
    rows = await MongoDB.get_collection("warehouses").find({
        "$or": [
            {"parentWarehouseId": {"$in": parent_values}},
            {"sourceWarehouseId": {"$in": parent_values}},
            {"warehouseId": {"$in": parent_values}},
        ],
        "facilityType": {"$in": ["local_hub", "localhub"]},
        "deletedAt": {"$in": [None, False, ""]},
    }).sort("createdAt", -1).to_list(length=500)
    output = []
    parent_id = str(parent["_id"])
    for row in rows:
        linked_parent_ids = {
            str(row.get("parentWarehouseId") or ""),
            str(row.get("sourceWarehouseId") or ""),
            str(row.get("warehouseId") or ""),
        }
        if parent_id not in linked_parent_ids:
            continue
        if row.get("isActive") is False or str(row.get("status") or "active").strip().lower() not in ("active", "approved", "operational"):
            continue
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
    hub_id_values = [ObjectId(hub_id), hub_id]
    incoming_statuses = [
        "pending", "dispatched", "assigned", "accepted", "started", "in_transit",
        "arrived_at_destination", "arrived_at_hub", "hub_arrived_pending_receipt",
        "destination_warehouse_arrived_pending_receipt", "received_at_destination",
        "receipt_review_required", "completed", "received", "ready_for_delivery",
    ]
    destination_fields = (
        "destinationWarehouseId", "destinationFacilityId", "localHubId",
        "destinationHubId", "hubId", "assignedLocalHubId",
    )

    transfers = MongoDB.get_collection("warehouse_order_transfers")
    incoming = await transfers.find({
        "$or": [{field: {"$in": hub_id_values}} for field in destination_fields],
        "deletedAt": {"$in": [None, False, ""]},
        "status": {"$in": incoming_statuses},
    }).sort("updatedAt", -1).to_list(length=500)

    # Farmer-fulfillment transfers use a separate collection. Include every
    # known destination-key variant because older transfer writers persisted
    # different hub reference names. Keep the query status-limited.
    farmer_hub_transfers = MongoDB.get_collection("farmer_fulfillment_hub_transfers")
    farmer_incoming = await farmer_hub_transfers.find({
        "$or": [{field: {"$in": hub_id_values}} for field in destination_fields],
        "deletedAt": {"$in": [None, False, ""]},
        "status": {"$in": incoming_statuses},
    }).sort("updatedAt", -1).to_list(length=500)
    known_transfer_ids = {str(row.get("_id") or "") for row in incoming}
    incoming.extend(row for row in farmer_incoming if str(row.get("_id") or "") not in known_transfer_ids)

    # Assignment also persists the canonical hub reference on the customer
    # order. Recover arrival-pending orders through that reference if a legacy
    # transfer row has a missing/old destination field or a soft-delete shape
    # that prevents the direct transfer query from matching.
    orders_collection = MongoDB.get_collection("orders")
    hub_orders = await orders_collection.find({
        "localHubId": {"$in": hub_id_values},
        "transferStatus": {"$in": [
            "local_hub_partner_assigned", "local_hub_transfer_in_transit",
            "hub_arrived_pending_receipt", "hub_receipt_review_required",
        ]},
        "deletedAt": {"$in": [None, False, ""]},
    }).sort("updatedAt", -1).to_list(length=500)
    for hub_order in hub_orders:
        order_id_value = hub_order.get("_id")
        if not order_id_value:
            continue
        order_ref_values = [order_id_value, str(order_id_value)]
        matching_transfer = await transfers.find_one({
            "orderId": {"$in": order_ref_values},
            "deletedAt": {"$in": [None, False, ""]},
        }, sort=[("updatedAt", -1), ("createdAt", -1)])
        if not matching_transfer:
            matching_transfer = await farmer_hub_transfers.find_one({
                "orderId": {"$in": order_ref_values},
                "deletedAt": {"$in": [None, False, ""]},
            }, sort=[("updatedAt", -1), ("createdAt", -1)])
        if matching_transfer and str(matching_transfer.get("_id") or "") not in known_transfer_ids:
            incoming.append(matching_transfer)
            known_transfer_ids.add(str(matching_transfer.get("_id") or ""))

    # A legacy/generic dispatch path may have created a second transfer
    # document for the same customer order. The hub must process an order
    # only once, so collapse transfer documents by canonical orderId and
    # keep the furthest verified lifecycle state (then newest update).
    status_rank = {
        "dispatched": 1,
        "in_transit": 2,
        "arrived_at_destination": 3,
        "arrived_at_hub": 3,
        "hub_arrived_pending_receipt": 3,
        "destination_warehouse_arrived_pending_receipt": 3,
        "received_at_destination": 3,
        "receipt_review_required": 3.5,
        "completed": 4,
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
            "items": [{
                "itemId": str(item.get("_id") or item.get("id") or index),
                "productId": str(item.get("productId") or item.get("product_id") or ""),
                "productName": item.get("productName") or item.get("name") or item.get("title") or (item.get("product") or {}).get("name") or "Produce",
                "expectedQuantity": float(item.get("quantity") or item.get("expectedQuantity") or item.get("allocatedQuantity") or item.get("packedQuantity") or 0),
                "unit": item.get("unit") or item.get("measurementUnit") or item.get("unitName") or "kg",
            } for index, item in enumerate((order or {}).get("items") or transfer.get("items") or [])],
            "receiptStatus": transfer.get("receiptStatus") or ("approved" if transfer.get("status") in ("received", "ready_for_delivery") else "pending"),
            "receiptNotes": transfer.get("receiptNotes") or "",
            "deliveryAddress": (order or {}).get("deliveryAddress"),
            "published": bool(job and job.get("status") in (JOB_OPEN, "accepted", "delivered")),
            "jobStatus": (job or {}).get("status"),
        })
    return {"success": True, "data": {"hub": _safe(hub), "mustChangePassword": bool(current_user.get("mustChangePassword")), "orders": rows, "counts": {"incoming": sum(1 for r in rows if str(r["status"] or "").lower() in ("pending", "dispatched", "assigned", "accepted", "started", "in_transit", "arrived_at_destination", "arrived_at_hub", "hub_arrived_pending_receipt", "destination_warehouse_arrived_pending_receipt", "received_at_destination", "receipt_review_required")), "received": sum(1 for r in rows if r["status"] in ("received", "ready_for_delivery")), "published": sum(1 for r in rows if r["published"])}}}



@router.get("/hub/me/delivery-partners")
async def list_hub_delivery_partners(current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    hub = await _facility_record(hub_id, "local_hub")
    if not hub:
        raise HTTPException(status_code=404, detail="Assigned Local Hub was not found")
    applications = await _facility_delivery_partner_rows(hub_id, "local_hub", "all")
    return {
        "success": True,
        "data": {
            "hub": {"id": hub_id, "name": hub.get("name") or hub.get("warehouseName") or "Local Hub"},
            "applications": applications,
            "members": [row for row in applications if row["status"] == "approved"],
            "counts": {
                "all": len(applications),
                "pending": sum(1 for row in applications if row["status"] == "pending"),
                "approved": sum(1 for row in applications if row["status"] == "approved"),
                "rejected": sum(1 for row in applications if row["status"] == "rejected"),
            },
        },
    }


@router.put("/hub/me/delivery-partners/applications/{application_id}")
async def review_hub_delivery_partner_application(
    application_id: str,
    decision: str = Query(..., pattern="^(approve|reject)$"),
    current_user: dict = Depends(get_current_user),
):
    hub_id = _hub_id(current_user)
    if not ObjectId.is_valid(application_id):
        raise HTTPException(status_code=400, detail="Invalid partner application ID")
    collection = MongoDB.get_collection("facility_delivery_partners")
    application = await collection.find_one({
        "_id": ObjectId(application_id),
        "facilityId": ObjectId(hub_id),
        "facilityType": "local_hub",
        "status": "pending",
        "deletedAt": None,
    })
    if not application:
        raise HTTPException(status_code=404, detail="Pending partner application was not found for this Local Hub")
    partner_id = str(application.get("deliveryPartnerId") or "")
    profile = await delivery_repository.get_by_id(partner_id) if ObjectId.is_valid(partner_id) else None
    if decision == "approve":
        if not profile or profile.get("deletedAt") or not profile.get("isVerified"):
            raise HTTPException(status_code=409, detail="Only an active, verified delivery partner can be approved")
        other_owner = await collection.find_one({
            "deliveryPartnerId": ObjectId(partner_id),
            "status": "approved",
            "deletedAt": None,
            "facilityId": {"$ne": ObjectId(hub_id)},
        })
        if other_owner:
            raise HTTPException(status_code=409, detail="This delivery partner is already owned by another facility. Complete an explicit ownership transfer before approving here.")
    now = datetime.utcnow()
    update = {
        "status": "approved" if decision == "approve" else "rejected",
        "reviewedAt": now,
        "reviewedBy": ObjectId(str(current_user["_id"])),
        "updatedAt": now,
    }
    if decision == "approve":
        update["approvedAt"] = now
    result = await collection.update_one({"_id": application["_id"], "status": "pending"}, {"$set": update})
    if not result.modified_count:
        raise HTTPException(status_code=409, detail="Application changed while it was being reviewed. Refresh and retry.")
    return {
        "success": True,
        "data": {"applicationId": application_id, "deliveryPartnerId": partner_id, "status": update["status"]},
        "message": "Delivery partner " + update["status"],
    }


@router.delete("/hub/me/delivery-partners/{partner_id}")
async def remove_hub_delivery_partner(partner_id: str, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    if not ObjectId.is_valid(partner_id):
        raise HTTPException(status_code=400, detail="Invalid delivery partner ID")
    collection = MongoDB.get_collection("facility_delivery_partners")
    member = await collection.find_one({
        "facilityId": ObjectId(hub_id),
        "facilityType": "local_hub",
        "deliveryPartnerId": ObjectId(partner_id),
        "status": "approved",
        "deletedAt": None,
    })
    if not member:
        raise HTTPException(status_code=404, detail="Approved partner was not found under this Local Hub")
    jobs = MongoDB.get_collection("delivery_jobs")
    active_job = await jobs.find_one({
        "assignedByFacilityId": ObjectId(hub_id),
        "assignedPartnerId": ObjectId(partner_id),
        "status": {"$in": [JOB_OPEN, "accepted", "picked_up", "in_transit"]},
        "deletedAt": None,
    })
    if active_job:
        raise HTTPException(status_code=409, detail="This partner still has an active Local Hub delivery. Reassign or complete it before removing the partner.")
    now = datetime.utcnow()
    result = await collection.update_one(
        {"_id": member["_id"], "status": "approved"},
        {"$set": {"status": "revoked", "revokedAt": now, "revokedBy": ObjectId(str(current_user["_id"])), "updatedAt": now}},
    )
    if not result.modified_count:
        raise HTTPException(status_code=409, detail="Partner membership changed. Refresh and retry.")
    await jobs.update_many(
        {"assignedByFacilityId": ObjectId(hub_id), "status": JOB_OPEN, "assignedPartnerId": {"$exists": False}, "deletedAt": None},
        {"$pull": {"eligiblePartnerIds": ObjectId(partner_id)}},
    )
    return {"success": True, "data": {"deliveryPartnerId": partner_id, "status": "revoked"}, "message": "Delivery partner removed from this Local Hub"}


@router.post("/hub/me/orders/{order_id}/assign-partner")
async def assign_hub_delivery_partner(
    order_id: str,
    payload: dict,
    current_user: dict = Depends(get_current_user),
):
    hub_id = _hub_id(current_user)
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order ID")
    partner_id = str(payload.get("deliveryPartnerId") or "").strip()
    if not ObjectId.is_valid(partner_id):
        raise HTTPException(status_code=422, detail="Select a valid delivery partner")
    membership = await MongoDB.get_collection("facility_delivery_partners").find_one({
        "facilityId": ObjectId(hub_id),
        "facilityType": "local_hub",
        "deliveryPartnerId": ObjectId(partner_id),
        "status": "approved",
        "deletedAt": None,
    })
    if not membership:
        raise HTTPException(status_code=403, detail="The selected partner is not an approved member of this Local Hub")
    profile = await delivery_repository.get_by_id(partner_id)
    # KYC-pending partners can be assigned by their Local Hub manager. Keep
    # account deletion and live availability checks, but do not block a partner
    # solely because KYC verification is still pending.
    if not profile or profile.get("deletedAt"):
        raise HTTPException(status_code=409, detail="The selected delivery partner account is inactive")
    # Local Hub managers can assign an approved member even when the partner
    # profile is currently marked unavailable (for example, while KYC is
    # pending). The delivery partner remains responsible for accepting/starting
    # the job from their account; deleted accounts and revoked memberships are
    # still blocked above.
    transfer = await MongoDB.get_collection("warehouse_order_transfers").find_one({
        "orderId": {"$in": [ObjectId(order_id), order_id]},
        "destinationWarehouseId": {"$in": [ObjectId(hub_id), hub_id]},
        "status": {"$in": ["received", "ready_for_delivery"]},
        "receiptStatus": "approved",
        "deletedAt": None,
    })
    if not transfer:
        raise HTTPException(status_code=409, detail="The order must be physically received at this Local Hub before final delivery assignment")
    job = await delivery_job_repository.get_by_order_id(order_id)
    if not job or str(job.get("localHubId") or "") != hub_id:
        raise HTTPException(status_code=404, detail="Published delivery job from this Local Hub was not found")
    if job.get("status") not in (JOB_OPEN, "accepted"):
        raise HTTPException(status_code=409, detail="Only an open or already accepted Local Hub delivery can be assigned")
    current_partner = str(job.get("assignedPartnerId") or job.get("acceptedBy") or "")
    if current_partner and current_partner != partner_id:
        raise HTTPException(status_code=409, detail="This delivery has already been accepted or assigned to another partner")
    now = datetime.utcnow()
    result = await MongoDB.get_collection("delivery_jobs").update_one(
        {"_id": job["_id"], "localHubId": {"$in": [ObjectId(hub_id), hub_id]}, "status": {"$in": [JOB_OPEN, "accepted"]}},
        {"$set": {
            "assignedPartnerId": ObjectId(partner_id),
            "eligiblePartnerIds": [ObjectId(partner_id)],
            "assignedByFacilityId": ObjectId(hub_id),
            "assignedByFacilityType": "local_hub",
            "assignedByFacilityManagerId": ObjectId(str(current_user["_id"])),
            "assignmentMode": "facility_directed",
            "updatedAt": now,
        }},
    )
    if not result.modified_count:
        latest = await delivery_job_repository.get_by_order_id(order_id)
        if not latest or str(latest.get("assignedPartnerId") or "") != partner_id:
            raise HTTPException(status_code=409, detail="Delivery job changed while assigning the partner. Refresh and retry.")

    order = await order_repository.get_by_id(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order linked to the Local Hub delivery job was not found")
    await order_repository.update_order_field(order_id, "deliveryPartnerJobId", ObjectId(str(job["_id"])))
    await order_repository.update_order_field(order_id, "assignedFacilityId", ObjectId(hub_id))
    await order_repository.update_order_field(order_id, "assignedFacilityType", "local_hub")
    await order_repository.update_order_field(order_id, "assignedFacilityName", (await _facility_record(hub_id, "local_hub") or {}).get("name") or "Local Hub")
    await order_repository.update_order_field(order_id, "deliveryPartnerId", ObjectId(partner_id))
    # A confirmed, facility-directed assignment is the attendance check-in event.
    # Reassignments retain the original check-in timestamp for this partner only;
    # the new partner receives their own attendance record.
    attendance = MongoDB.get_collection("local_hub_daily_attendance")
    work_date = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
    await attendance.update_one(
        {"hubId": ObjectId(hub_id), "deliveryPartnerId": ObjectId(partner_id), "workDate": work_date},
        {"$set": {"attendanceStatus": "full_day", "source": "confirmed_delivery_assignment", "lastAssignedAt": now, "updatedAt": now},
         "$setOnInsert": {"hubId": ObjectId(hub_id), "deliveryPartnerId": ObjectId(partner_id), "workDate": work_date, "createdAt": now}},
        upsert=True,
    )
    await MongoDB.get_collection("delivery_jobs").update_one(
        {"_id": job["_id"]},
        {"$set": {"assignmentConfirmedAt": now, "assignmentWorkDate": work_date}},
    )
    return {"success": True, "data": {"orderId": order_id, "deliveryPartnerId": partner_id, "deliveryPartnerJobId": str(job["_id"]), "status": "assigned", "attendanceStatus": "full_day", "workDate": work_date}, "message": "Order assigned to an approved Local Hub delivery partner. Full-day attendance recorded."}



class HubDailyTargetRequest(BaseModel):
    dailyDeliveryTarget: int = Field(..., ge=1, le=100)


@router.get("/hub/me/daily-settlements")
async def get_hub_daily_settlements(date: str = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"), current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    work_date = date or datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
    try:
        datetime.strptime(work_date, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=422, detail="Date must use YYYY-MM-DD format")
    hub = await _facility_record(hub_id, "local_hub")
    target = int((hub or {}).get("dailyDeliveryTarget") or 10)
    members = await _facility_delivery_partner_rows(hub_id, "local_hub", "approved")
    attendance_collection = MongoDB.get_collection("local_hub_daily_attendance")
    settlement_collection = MongoDB.get_collection("local_hub_daily_settlements")
    jobs_collection = MongoDB.get_collection("delivery_jobs")
    rows = []
    for member in members:
        partner_id = member["deliveryPartnerId"]
        attendance = await attendance_collection.find_one({"hubId": ObjectId(hub_id), "deliveryPartnerId": ObjectId(partner_id), "workDate": work_date})
        completed = await jobs_collection.count_documents({
            "localHubId": {"$in": [ObjectId(hub_id), hub_id]},
            "assignedPartnerId": {"$in": [ObjectId(partner_id), partner_id]},
            "status": {"$in": ["delivered", "completed"]},
            "deletedAt": None,
            "$or": [{"deliveredAt": {"$gte": datetime.strptime(work_date, "%Y-%m-%d"), "$lt": datetime.strptime(work_date, "%Y-%m-%d") + timedelta(days=1)}},
                    {"completedAt": {"$gte": datetime.strptime(work_date, "%Y-%m-%d"), "$lt": datetime.strptime(work_date, "%Y-%m-%d") + timedelta(days=1)}}],
        })
        settlement = await settlement_collection.find_one({"hubId": ObjectId(hub_id), "deliveryPartnerId": ObjectId(partner_id), "workDate": work_date})
        allocation = await MongoDB.get_collection("local_hub_fund_allocations").find_one({"hubId": ObjectId(hub_id), "deliveryPartnerId": ObjectId(partner_id), "workDate": work_date})
        assigned_today = bool(attendance and attendance.get("source") == "confirmed_delivery_assignment")
        assigned_count = await jobs_collection.count_documents({
            "localHubId": {"$in": [ObjectId(hub_id), hub_id]},
            "assignedPartnerId": {"$in": [ObjectId(partner_id), partner_id]},
            "assignmentWorkDate": work_date,
            "assignmentConfirmedAt": {"$ne": None},
            "deletedAt": None,
        })
        eligible = assigned_today
        rows.append({
            **member,
            "attendanceStatus": "full_day" if assigned_today else "not_assigned",
            "assignedToday": assigned_today,
            "assignedOrderCount": assigned_count,
            "deliveredCount": completed,
            "dailyDeliveryTarget": target,
            "eligibleAmount": 1000 if eligible else 0,
            "fundingStatus": "consumed" if allocation and allocation.get("status") == "consumed" else ("allocated" if allocation else "not_allocated"),
            "allocatedAmount": float((allocation or {}).get("amount") or 0),
            "paymentStatus": "paid" if settlement and settlement.get("status") == "paid" else ("eligible" if eligible else "not_eligible"),
            "settlement": {"id": str(settlement.get("_id")), "amount": settlement.get("amount"), "paidAt": settlement.get("paidAt").isoformat() if isinstance(settlement.get("paidAt"), datetime) else settlement.get("paidAt"), "paymentMethod": settlement.get("paymentMethod"), "reference": settlement.get("reference")} if settlement else None,
        })
    return {"success": True, "data": {"date": work_date, "dailyDeliveryTarget": target, "dailyRate": 1000, "partners": rows}}


@router.get("/delivery/me/daily-earnings")
async def get_delivery_daily_earnings(date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"), current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "delivery":
        raise HTTPException(status_code=403, detail="Only delivery partners can view daily earnings")
    profile = await delivery_repository.get_by_user_id(str(current_user["_id"]))
    if not profile:
        raise HTTPException(status_code=404, detail="Delivery partner profile not found")
    partner_id = str(profile["_id"])
    work_date = date or datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
    jobs = MongoDB.get_collection("delivery_jobs")
    assignments = await jobs.find({"assignedPartnerId": {"$in": [ObjectId(partner_id), partner_id]}, "assignmentWorkDate": work_date, "assignmentConfirmedAt": {"$ne": None}, "deletedAt": None}).to_list(length=1000)
    memberships = MongoDB.get_collection("facility_delivery_partners")
    settlements = MongoDB.get_collection("local_hub_daily_settlements")
    output = []
    for membership in await memberships.find({"deliveryPartnerId": ObjectId(partner_id), "status": "approved", "facilityType": "local_hub", "deletedAt": None}).to_list(length=100):
        hub_id = membership.get("facilityId")
        hub = await MongoDB.get_collection("warehouses").find_one({"_id": hub_id}) if isinstance(hub_id, ObjectId) else None
        hub_jobs = [job for job in assignments if str(job.get("localHubId") or "") == str(hub_id)]
        if not hub_jobs:
            continue
        settlement = await settlements.find_one({"hubId": hub_id, "deliveryPartnerId": ObjectId(partner_id), "workDate": work_date})
        output.append({"facilityName": (hub or {}).get("name") or "Local Hub", "assignedOrders": len(hub_jobs), "deliveredOrders": sum(1 for job in hub_jobs if str(job.get("status") or "").lower() in ("delivered", "completed")), "amount": 1000, "status": "paid" if settlement and settlement.get("status") == "paid" else "pending", "paymentMethod": (settlement or {}).get("paymentMethod"), "reference": (settlement or {}).get("reference"), "paidAt": (settlement or {}).get("paidAt").isoformat() if isinstance((settlement or {}).get("paidAt"), datetime) else (settlement or {}).get("paidAt")})
    return {"success": True, "data": {"date": work_date, "dailyRate": 1000, "assigned": bool(assignments), "assignedOrders": len(assignments), "deliveredOrders": sum(1 for job in assignments if str(job.get("status") or "").lower() in ("delivered", "completed")), "earnedAmount": 1000 if assignments else 0, "paymentStatus": "paid" if output and all(row["status"] == "paid" for row in output) else ("pending" if assignments else "not_assigned"), "settlements": output}}

@router.patch("/hub/me/daily-delivery-target")
async def update_hub_daily_target(payload: HubDailyTargetRequest, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    result = await MongoDB.get_collection("warehouses").update_one(
        {"_id": ObjectId(hub_id), "facilityType": "local_hub", "deletedAt": None},
        {"$set": {"dailyDeliveryTarget": payload.dailyDeliveryTarget, "updatedAt": datetime.utcnow()}},
    )
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="Local Hub not found")
    return {"success": True, "data": {"dailyDeliveryTarget": payload.dailyDeliveryTarget}, "message": "Daily delivery target updated"}


class HubDailyPaymentRequest(BaseModel):
    paymentMethod: str = Field(..., pattern=r"^(cash|bank_transfer|upi)$")
    reference: Optional[str] = Field(default=None, max_length=120)
    notes: Optional[str] = Field(default=None, max_length=500)

class HubBankAccountUpdate(BaseModel):
    accountHolderName: str = Field(..., min_length=2, max_length=120)
    bankName: str = Field(..., min_length=2, max_length=120)
    accountNumber: str = Field(..., min_length=6, max_length=34, pattern=r"^[0-9]+$")
    ifscCode: str = Field(..., min_length=11, max_length=11, pattern=r"^[A-Za-z]{4}0[A-Za-z0-9]{6}$")


class HubBankAccountConfirmation(BaseModel):
    accountNumber: str = Field(..., min_length=6, max_length=34, pattern=r"^[0-9]+$")


class HubFundRequestCreate(BaseModel):
    workDate: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    partnerIds: List[str] = Field(..., min_length=1, max_length=300)
    notes: Optional[str] = Field(default=None, max_length=1000)


class WarehouseFundRequestDecision(BaseModel):
    action: str = Field(..., pattern=r"^(approve|partial|reject)$")
    approvedPartnerIds: List[str] = Field(default_factory=list, max_length=300)
    notes: Optional[str] = Field(default=None, max_length=1000)




@router.get("/hub/me/bank-account")
async def get_hub_bank_account(current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    hub = await _facility_record(hub_id, "local_hub")
    account = (hub or {}).get("payoutBankAccount") or {}
    if not account:
        return {"success": True, "data": {"bankAccount": None}}
    number = str(account.get("accountNumber") or "")
    return {"success": True, "data": {"bankAccount": {
        "accountHolderName": account.get("accountHolderName") or "",
        "bankName": account.get("bankName") or "",
        "maskedAccountNumber": ("•••• " + number[-4:]) if len(number) >= 4 else "",
        "ifscCode": account.get("ifscCode") or "",
        "verificationStatus": "confirmed" if account.get("confirmedAt") else "pending_confirmation",
        "confirmedAt": account.get("confirmedAt").isoformat() if isinstance(account.get("confirmedAt"), datetime) else account.get("confirmedAt"),
        "updatedAt": account.get("updatedAt").isoformat() if isinstance(account.get("updatedAt"), datetime) else account.get("updatedAt"),
    }}}


@router.put("/hub/me/bank-account")
async def save_hub_bank_account(payload: HubBankAccountUpdate, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    now = datetime.utcnow()
    account = {
        "accountHolderName": payload.accountHolderName.strip(),
        "bankName": payload.bankName.strip(),
        "accountNumber": payload.accountNumber.strip(),
        "ifscCode": payload.ifscCode.strip().upper(),
        "confirmedAt": None,
        "updatedAt": now,
        "updatedBy": ObjectId(str(current_user["_id"])),
    }
    result = await MongoDB.get_collection("warehouses").update_one(
        {"_id": ObjectId(hub_id), "facilityType": "local_hub", "deletedAt": None},
        {"$set": {"payoutBankAccount": account, "updatedAt": now}},
    )
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="Local Hub not found")
    return {"success": True, "data": {"verificationStatus": "pending_confirmation", "maskedAccountNumber": "•••• " + payload.accountNumber[-4:]}, "message": "Local Hub bank account saved. Re-enter the account number to confirm it."}


@router.post("/hub/me/bank-account/confirm")
async def confirm_hub_bank_account(payload: HubBankAccountConfirmation, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    collection = MongoDB.get_collection("warehouses")
    hub = await collection.find_one({"_id": ObjectId(hub_id), "facilityType": "local_hub", "deletedAt": None})
    account = (hub or {}).get("payoutBankAccount") or {}
    if not account or not account.get("accountNumber"):
        raise HTTPException(status_code=409, detail="Save the Local Hub bank account before confirming it")
    if not secrets.compare_digest(str(account.get("accountNumber")), payload.accountNumber.strip()):
        raise HTTPException(status_code=422, detail="The account number does not match the saved Local Hub bank account")
    now = datetime.utcnow()
    await collection.update_one(
        {"_id": ObjectId(hub_id), "facilityType": "local_hub", "payoutBankAccount.accountNumber": payload.accountNumber.strip()},
        {"$set": {"payoutBankAccount.confirmedAt": now, "payoutBankAccount.confirmedBy": ObjectId(str(current_user["_id"])), "payoutBankAccount.updatedAt": now}},
    )
    return {"success": True, "data": {"verificationStatus": "confirmed"}, "message": "Local Hub bank account confirmed"}


@router.post("/hub/me/fund-requests")
async def create_hub_fund_request(payload: HubFundRequestCreate, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    hub = await _facility_record(hub_id, "local_hub")
    parent_id = str((hub or {}).get("parentWarehouseId") or "")
    if not ObjectId.is_valid(parent_id):
        raise HTTPException(status_code=409, detail="This Local Hub has no valid parent warehouse")
    bank_account = (hub or {}).get("payoutBankAccount") or {}
    if not bank_account.get("accountNumber") or not bank_account.get("confirmedAt"):
        raise HTTPException(status_code=409, detail="Save and confirm this Local Hub's bank account before requesting funds")
    try:
        datetime.strptime(payload.workDate, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=422, detail="Work date must use YYYY-MM-DD")
    snapshot = await get_hub_daily_settlements(payload.workDate, current_user)
    eligible = {row["deliveryPartnerId"]: row for row in snapshot["data"]["partners"] if row.get("eligibleAmount") == 1000 and row.get("paymentStatus") != "paid"}
    partner_ids = list(dict.fromkeys(str(value) for value in payload.partnerIds))
    if any(not ObjectId.is_valid(value) for value in partner_ids) or any(value not in eligible for value in partner_ids):
        raise HTTPException(status_code=409, detail="Only unpaid, eligible partner settlements can be requested")
    requests = MongoDB.get_collection("local_hub_fund_requests")
    existing = await requests.find_one({"hubId": ObjectId(hub_id), "workDate": payload.workDate, "partnerIds": {"$in": [ObjectId(value) for value in partner_ids]}, "status": {"$in": ["submitted", "under_review"]}})
    if existing:
        raise HTTPException(status_code=409, detail="One or more settlements are already awaiting a warehouse decision")
    already_allocated = await MongoDB.get_collection("local_hub_fund_allocations").find_one({"hubId": ObjectId(hub_id), "workDate": payload.workDate, "deliveryPartnerId": {"$in": [ObjectId(value) for value in partner_ids]}})
    if already_allocated:
        raise HTTPException(status_code=409, detail="One or more selected settlements already have a warehouse allocation")
    now = datetime.utcnow()
    amount = len(partner_ids) * 1000
    result = await requests.insert_one({
        "hubId": ObjectId(hub_id), "parentWarehouseId": ObjectId(parent_id),
        "workDate": payload.workDate, "partnerIds": [ObjectId(value) for value in partner_ids],
        "requestedAmount": amount, "approvedPartnerIds": [], "approvedAmount": 0,
        "bankAccount": {
            "accountHolderName": bank_account.get("accountHolderName") or "",
            "bankName": bank_account.get("bankName") or "",
            "accountNumber": bank_account.get("accountNumber") or "",
            "ifscCode": bank_account.get("ifscCode") or "",
            "confirmedAt": bank_account.get("confirmedAt"),
        },
        "partnerDetails": [{"deliveryPartnerId": ObjectId(value), "partnerCode": eligible[value].get("partnerCode") or "", "name": eligible[value].get("name") or "Delivery Partner"} for value in partner_ids],
        "status": "submitted", "notes": payload.notes, "decisionNotes": None,
        "requestedBy": ObjectId(str(current_user["_id"])), "requestedAt": now, "createdAt": now, "updatedAt": now,
    })
    await MongoDB.get_collection("local_hub_settlement_audit_logs").insert_one({"event": "fund_request_submitted", "requestId": result.inserted_id, "parentWarehouseId": ObjectId(parent_id), "hubId": ObjectId(hub_id), "partnerIds": [ObjectId(value) for value in partner_ids], "amount": amount, "actorId": ObjectId(str(current_user["_id"])), "createdAt": now})
    return {"success": True, "data": {"requestId": str(result.inserted_id), "requestedAmount": amount, "status": "submitted"}, "message": "Funding request submitted to the parent warehouse"}


@router.get("/hub/me/fund-requests")
async def get_hub_fund_requests(current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    rows = await MongoDB.get_collection("local_hub_fund_requests").find({"hubId": ObjectId(hub_id)}).sort("requestedAt", -1).to_list(length=500)
    allocations = await MongoDB.get_collection("local_hub_fund_allocations").find({"hubId": ObjectId(hub_id)}).to_list(length=5000)
    return {"success": True, "data": {
        "requests": [{
            "id": str(row.get("_id")), "workDate": row.get("workDate"),
            "partnerIds": [str(value) for value in row.get("partnerIds", [])],
            "approvedPartnerIds": [str(value) for value in row.get("approvedPartnerIds", [])],
            "partnerDetails": [{**item, "deliveryPartnerId": str(item.get("deliveryPartnerId") or "")} for item in row.get("partnerDetails", [])],
            "requestedAmount": float(row.get("requestedAmount") or 0), "approvedAmount": float(row.get("approvedAmount") or 0),
            "status": row.get("status"), "notes": row.get("notes") or "", "decisionNotes": row.get("decisionNotes") or "",
            "requestedAt": row.get("requestedAt").isoformat() if isinstance(row.get("requestedAt"), datetime) else row.get("requestedAt"),
            "decidedAt": row.get("decidedAt").isoformat() if isinstance(row.get("decidedAt"), datetime) else row.get("decidedAt"),
        } for row in rows],
        "allocatedAmount": sum(float(row.get("amount") or 0) for row in allocations),
        "usedAmount": sum(float(row.get("usedAmount") or 0) for row in allocations),
        "availableAmount": sum(max(0, float(row.get("amount") or 0)-float(row.get("usedAmount") or 0)) for row in allocations),
    }}


class WarehouseDeliveryPartnerSettlementRequest(BaseModel):
    amount: float = Field(..., gt=0, le=100000000)
    paymentMethod: str = Field(..., pattern="^(upi|bank_transfer|cash)$")
    reference: Optional[str] = Field(default=None, max_length=160)
    notes: Optional[str] = Field(default=None, max_length=500)
    periodStart: str = Field(..., pattern=r"^\\d{4}-\\d{2}-\\d{2}$")
    periodEnd: str = Field(..., pattern=r"^\\d{4}-\\d{2}-\\d{2}$")


@router.get("/warehouse/me/delivery-partner-settlements")
async def get_warehouse_delivery_partner_settlements(start_date: str = Query(..., alias="startDate", pattern=r"^\\d{4}-\\d{2}-\\d{2}$"), end_date: str = Query(..., alias="endDate", pattern=r"^\\d{4}-\\d{2}-\\d{2}$"), current_user: dict = Depends(get_current_user)):
    facility_id, facility_type, facility = await _facility_manager_context(current_user)
    if facility_type != "warehouse":
        raise HTTPException(status_code=403, detail="Only Main Warehouse managers can access this settlement page")
    try:
        start_day = datetime.strptime(start_date, "%Y-%m-%d")
        end_day = datetime.strptime(end_date, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=422, detail="Dates must use YYYY-MM-DD format")
    if end_day < start_day or (end_day-start_day).days > 366:
        raise HTTPException(status_code=422, detail="Choose a valid settlement period of up to 367 days")
    end_exclusive = end_day + timedelta(days=1)
    members = await _facility_delivery_partner_rows(facility_id, "warehouse", "approved")
    jobs = MongoDB.get_collection("delivery_jobs")
    payout_collection = MongoDB.get_collection("warehouse_delivery_partner_settlements")
    rows = []
    for member in members:
        partner_id = str(member.get("deliveryPartnerId") or "")
        if not ObjectId.is_valid(partner_id):
            continue
        assignment_filter = {
            "assignedPartnerId": {"$in": [ObjectId(partner_id), partner_id]},
            "assignmentConfirmedAt": {"$ne": None},
            "assignmentWorkDate": {"$gte": start_date, "$lte": end_date},
            "deletedAt": None,
            "$or": [
                {"warehouseId": ObjectId(facility_id)}, {"warehouseId": facility_id},
                {"facilityId": ObjectId(facility_id)}, {"facilityId": facility_id},
                {"sourceWarehouseId": ObjectId(facility_id)}, {"sourceWarehouseId": facility_id},
            ],
        }
        assignment_rows = await jobs.find(assignment_filter, {"assignmentWorkDate": 1}).to_list(length=10000)
        assigned_dates = sorted({str(row.get("assignmentWorkDate")) for row in assignment_rows if row.get("assignmentWorkDate")})
        delivered = await jobs.count_documents({
            **assignment_filter, "status": {"$in": ["delivered", "completed"]},
        })
        payouts = await payout_collection.find({
            "warehouseId": ObjectId(facility_id), "deliveryPartnerId": ObjectId(partner_id),
            "periodStart": {"$lte": end_date}, "periodEnd": {"$gte": start_date},
            "status": "paid",
        }).to_list(length=1000)
        # Earnings are accrued at ₹1,000 for each distinct assigned work date.
        # Existing settled periods are deducted from the overlapping accrued dates.
        gross = len(assigned_dates) * 1000
        already_paid = sum(float(row.get("amount") or 0) for row in payouts)
        payable = max(0, gross - already_paid)
        rows.append({
            **member, "deliveryPartnerId": partner_id, "assignedDays": len(assigned_dates),
            "assignedOrderCount": len(assignment_rows), "deliveredCount": delivered,
            "earnedAmount": gross, "paidAmount": already_paid, "payableAmount": payable,
            "paymentStatus": "settled" if payable <= 0 and gross > 0 else ("pending" if payable > 0 else "not_assigned"),
        })
    history_cursor = payout_collection.find({"warehouseId": ObjectId(facility_id)}).sort("paidAt", -1).limit(1000)
    history_rows = await history_cursor.to_list(length=1000)
    history = [{
        "id": str(row.get("_id") or ""), "deliveryPartnerId": str(row.get("deliveryPartnerId") or ""),
        "partnerName": row.get("partnerName") or "Delivery Partner",
        "periodStart": row.get("periodStart"), "periodEnd": row.get("periodEnd"),
        "amount": float(row.get("amount") or 0), "paymentMethod": row.get("paymentMethod") or "",
        "reference": row.get("reference") or "",
        "paidAt": row.get("paidAt").isoformat() if isinstance(row.get("paidAt"), datetime) else row.get("paidAt"),
    } for row in history_rows]
    total_earned = sum(row["earnedAmount"] for row in rows)
    total_paid = sum(row["paidAmount"] for row in rows)
    total_pending = sum(row["payableAmount"] for row in rows)
    return {"success": True, "data": {
        "facility": {"id": facility_id, "name": facility.get("name") or facility.get("warehouseName") or "Main Warehouse"},
        "periodStart": start_date, "periodEnd": end_date, "partners": rows, "history": history,
        "summary": {"totalPartners": len(rows), "activePartners": sum(1 for row in rows if row["assignedDays"]),
                    "totalEarned": total_earned, "totalPaid": total_paid, "totalPending": total_pending},
    }}


@router.post("/warehouse/me/delivery-partner-settlements/{partner_id}/pay")
async def pay_warehouse_delivery_partner_settlement(partner_id: str, payload: WarehouseDeliveryPartnerSettlementRequest, current_user: dict = Depends(get_current_user)):
    facility_id, facility_type, facility = await _facility_manager_context(current_user)
    if facility_type != "warehouse":
        raise HTTPException(status_code=403, detail="Only Main Warehouse managers can settle Main Warehouse delivery partners")
    if not ObjectId.is_valid(partner_id):
        raise HTTPException(status_code=400, detail="Invalid delivery partner")
    if payload.paymentMethod in ("upi", "bank_transfer") and not (payload.reference or "").strip():
        raise HTTPException(status_code=422, detail="A successful UPI / bank transaction reference is required")
    if payload.periodEnd < payload.periodStart:
        raise HTTPException(status_code=422, detail="Settlement end date must be on or after the start date")
    membership = await MongoDB.get_collection("facility_delivery_partners").find_one({
        "facilityId": ObjectId(facility_id), "facilityType": "warehouse",
        "deliveryPartnerId": ObjectId(partner_id), "status": "approved", "deletedAt": None,
    })
    if not membership:
        raise HTTPException(status_code=403, detail="Partner is not an approved member of this Main Warehouse")
    snapshot = await get_warehouse_delivery_partner_settlements(payload.periodStart, payload.periodEnd, current_user)
    partner = next((row for row in snapshot["data"]["partners"] if row["deliveryPartnerId"] == partner_id), None)
    amount = round(float(payload.amount), 2)
    if not partner or amount <= 0 or amount > float(partner["payableAmount"]) + 0.001:
        raise HTTPException(status_code=409, detail="Settlement amount exceeds the partner's unpaid earned balance. Refresh and try again.")
    now = datetime.utcnow()
    payout_collection = MongoDB.get_collection("warehouse_delivery_partner_settlements")
    payout_id = ObjectId()
    record = {
        "_id": payout_id, "warehouseId": ObjectId(facility_id), "deliveryPartnerId": ObjectId(partner_id),
        "partnerName": partner.get("name") or partner.get("fullName") or "Delivery Partner",
        "periodStart": payload.periodStart, "periodEnd": payload.periodEnd,
        "amount": amount, "status": "paid", "paymentMethod": payload.paymentMethod,
        "reference": (payload.reference or "").strip(), "notes": payload.notes,
        "paidAt": now, "paidBy": ObjectId(str(current_user["_id"])), "createdAt": now,
    }
    # Conditional insert plus an overlap check prevents a second payout from
    # being recorded for an already settled period.
    overlap = await payout_collection.find_one({
        "warehouseId": ObjectId(facility_id), "deliveryPartnerId": ObjectId(partner_id),
        "status": "paid", "periodStart": {"$lte": payload.periodEnd},
        "periodEnd": {"$gte": payload.periodStart},
    })
    if overlap:
        raise HTTPException(status_code=409, detail="This settlement period overlaps an existing payout. Select only the unpaid period.")
    await payout_collection.insert_one(record)
    await MongoDB.get_collection("warehouse_financial_ledger").insert_one({
        "warehouseId": ObjectId(facility_id), "category": "customer_delivery_partner_settlement",
        "type": "partner_payment", "amount": -amount, "deliveryPartnerId": ObjectId(partner_id),
        "periodStart": payload.periodStart, "periodEnd": payload.periodEnd,
        "settlementId": str(payout_id), "createdBy": ObjectId(str(current_user["_id"])), "createdAt": now,
    })
    return {"success": True, "data": {"settlementId": str(payout_id), "amount": amount, "status": "paid", "paidAt": now.isoformat()}, "message": "Delivery partner settlement recorded"}


@router.get("/warehouse/me/local-hub-finance")
async def get_warehouse_local_hub_finance(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse" or current_user.get("facilityType") == "local_hub":
        raise HTTPException(status_code=403, detail="Only a Main Warehouse manager can manage Local Hub finance")
    parent = await warehouse_repository.get_by_manager(str(current_user["_id"]))
    if not parent:
        raise HTTPException(status_code=404, detail="Parent warehouse not found")
    parent_id = parent["_id"]
    hubs = await MongoDB.get_collection("warehouses").find({"parentWarehouseId": parent_id, "facilityType": "local_hub", "deletedAt": None}).sort("name", 1).to_list(length=500)
    requests = await MongoDB.get_collection("local_hub_fund_requests").find({"parentWarehouseId": parent_id}).sort("requestedAt", -1).to_list(length=1000)
    allocations = await MongoDB.get_collection("local_hub_fund_allocations").find({"parentWarehouseId": parent_id}).to_list(length=5000)
    payments = await MongoDB.get_collection("local_hub_daily_settlements").find({"parentWarehouseId": parent_id, "status": "paid"}).sort("paidAt", -1).to_list(length=5000)
    ledger = await MongoDB.get_collection("local_hub_financial_ledger").find({"parentWarehouseId": parent_id}).sort("createdAt", -1).to_list(length=5000)
    hub_map = {str(row["_id"]): row for row in hubs}
    request_rows = []
    for row in requests:
        hub = hub_map.get(str(row.get("hubId")), {})
        request_rows.append({
            "id": str(row.get("_id")), "hubId": str(row.get("hubId")), "hubName": hub.get("name") or "Local Hub",
            "district": hub.get("district") or "", "workDate": row.get("workDate"),
            "partnerIds": [str(value) for value in row.get("partnerIds", [])],
            "approvedPartnerIds": [str(value) for value in row.get("approvedPartnerIds", [])],
            "requestedAmount": float(row.get("requestedAmount") or 0), "approvedAmount": float(row.get("approvedAmount") or 0),
            "status": row.get("status") or "submitted", "notes": row.get("notes") or "",
            "bankAccount": {
                "accountHolderName": (row.get("bankAccount") or {}).get("accountHolderName") or "",
                "bankName": (row.get("bankAccount") or {}).get("bankName") or "",
                "accountNumber": (row.get("bankAccount") or {}).get("accountNumber") or "",
                "maskedAccountNumber": ("•••• " + str((row.get("bankAccount") or {}).get("accountNumber") or "")[-4:]) if (row.get("bankAccount") or {}).get("accountNumber") else "",
                "ifscCode": (row.get("bankAccount") or {}).get("ifscCode") or "",
                "verificationStatus": "confirmed" if (row.get("bankAccount") or {}).get("confirmedAt") else "pending_confirmation",
            },
            "decisionNotes": row.get("decisionNotes") or "",
            "requestedAt": row.get("requestedAt").isoformat() if isinstance(row.get("requestedAt"), datetime) else row.get("requestedAt"),
        })
    allocated = sum(float(row.get("amount") or 0) for row in allocations)
    used = sum(float(row.get("usedAmount") or 0) for row in allocations)
    hub_finance = []
    for hub in hubs:
        hub_id = hub["_id"]
        hub_requests = [row for row in requests if row.get("hubId") == hub_id]
        hub_allocations = [row for row in allocations if row.get("hubId") == hub_id]
        hub_payments = [row for row in payments if row.get("hubId") == hub_id]
        hub_finance.append({
            "id": str(hub_id), "name": hub.get("name") or "Local Hub",
            "district": hub.get("district") or "", "managerName": hub.get("managerName") or "",
            "requestedAmount": sum(float(row.get("requestedAmount") or 0) for row in hub_requests),
            "approvedAmount": sum(float(row.get("amount") or 0) for row in hub_allocations),
            "allocatedAmount": sum(float(row.get("amount") or 0) for row in hub_allocations),
            "paidAmount": sum(float(row.get("amount") or 0) for row in hub_payments),
            "availableAmount": sum(max(0, float(row.get("amount") or 0)-float(row.get("usedAmount") or 0)) for row in hub_allocations),
            "pendingAmount": sum(float(row.get("requestedAmount") or 0) for row in hub_requests if row.get("status") in ("submitted", "under_review")),
            "requestCount": len(hub_requests),
        })
    payment_rows = []
    for row in payments:
        hub = hub_map.get(str(row.get("hubId")), {})
        partner_id = str(row.get("deliveryPartnerId") or "")
        profile = await delivery_repository.get_by_id(partner_id) if ObjectId.is_valid(partner_id) else None
        paid_at = row.get("paidAt")
        payment_rows.append({
            "settlementId": str(row.get("_id") or ""), "hubId": str(row.get("hubId") or ""),
            "hubName": hub.get("name") or "Local Hub", "deliveryPartnerId": partner_id,
            "partnerCode": await delivery_repository.ensure_display_id(partner_id) if ObjectId.is_valid(partner_id) else "",
            "partnerName": (profile or {}).get("name") or "Delivery Partner",
            "workDate": row.get("workDate"), "amount": float(row.get("amount") or 0),
            "paymentMethod": row.get("paymentMethod") or "", "reference": row.get("reference") or "",
            "notes": row.get("notes") or "", "paidAt": paid_at.isoformat() if isinstance(paid_at, datetime) else paid_at,
        })
    ledger_rows = [{
        "id": str(row.get("_id") or ""), "hubId": str(row.get("hubId") or ""),
        "type": row.get("type") or "", "amount": float(row.get("amount") or 0),
        "workDate": row.get("workDate") or "", "createdAt": row.get("createdAt").isoformat() if isinstance(row.get("createdAt"), datetime) else row.get("createdAt"),
    } for row in ledger]
    return {"success": True, "data": {
        "warehouse": {"id": str(parent_id), "name": parent.get("name") or parent.get("warehouseName") or "Main Warehouse"},
        "hubs": [{"id": str(row["_id"]), "name": row.get("name") or "Local Hub", "district": row.get("district") or ""} for row in hubs],
        "hubFinance": hub_finance, "requests": request_rows, "payments": payment_rows, "ledger": ledger_rows,
        "allocatedAmount": allocated, "paidAmount": used, "availableAllocatedAmount": max(0, allocated-used),
    }}


@router.post("/warehouse/me/local-hub-finance/requests/{request_id}/decision")
async def decide_warehouse_local_hub_fund_request(request_id: str, payload: WarehouseFundRequestDecision, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse" or current_user.get("facilityType") == "local_hub":
        raise HTTPException(status_code=403, detail="Only a Main Warehouse manager can decide Local Hub funding requests")
    if not ObjectId.is_valid(request_id):
        raise HTTPException(status_code=400, detail="Invalid funding request")
    parent = await warehouse_repository.get_by_manager(str(current_user["_id"]))
    if not parent:
        raise HTTPException(status_code=404, detail="Parent warehouse not found")

    requests = MongoDB.get_collection("local_hub_fund_requests")
    request_oid = ObjectId(request_id)
    request = await requests.find_one({"_id": request_oid, "parentWarehouseId": parent["_id"]})
    if not request:
        raise HTTPException(status_code=404, detail="Funding request not found under this warehouse")
    prior_status = request.get("status")
    if prior_status not in ("submitted", "under_review"):
        raise HTTPException(status_code=409, detail="This funding request has already been decided or is being processed")

    requested_ids = [str(value) for value in request.get("partnerIds", [])]
    approved_ids = list(dict.fromkeys(payload.approvedPartnerIds if payload.action == "partial" else requested_ids))
    if payload.action != "reject" and (not approved_ids or any(value not in requested_ids or not ObjectId.is_valid(value) for value in approved_ids)):
        raise HTTPException(status_code=422, detail="Choose valid partner settlements from this request")
    if payload.action == "reject" and not (payload.notes or "").strip():
        raise HTTPException(status_code=422, detail="A rejection reason is required")

    now = datetime.utcnow()
    actor_id = ObjectId(str(current_user["_id"]))
    # Claim the request before creating allocations. Only one concurrent warehouse
    # decision can move a submitted request into processing.
    claim = await requests.update_one(
        {"_id": request_oid, "parentWarehouseId": parent["_id"], "status": prior_status},
        {"$set": {"status": "processing", "processingBy": actor_id, "processingAt": now, "updatedAt": now}},
    )
    if not claim.modified_count:
        raise HTTPException(status_code=409, detail="Another warehouse action is already processing this request")

    allocations = MongoDB.get_collection("local_hub_fund_allocations")
    ledger = MongoDB.get_collection("local_hub_financial_ledger")
    audit = MongoDB.get_collection("local_hub_settlement_audit_logs")

    if payload.action == "reject":
        result = await requests.update_one(
            {"_id": request_oid, "parentWarehouseId": parent["_id"], "status": "processing", "processingBy": actor_id},
            {"$set": {"status": "rejected", "decisionNotes": payload.notes.strip(), "decidedBy": actor_id, "decidedAt": now, "updatedAt": now},
             "$unset": {"processingBy": "", "processingAt": ""}},
        )
        if not result.modified_count:
            raise HTTPException(status_code=409, detail="The request could not be finalized; refresh and retry")
        await audit.insert_one({"event": "fund_request_rejected", "requestId": request_oid, "parentWarehouseId": parent["_id"], "hubId": request["hubId"], "amount": float(request.get("requestedAmount") or 0), "reason": payload.notes.strip(), "actorId": actor_id, "createdAt": now})
        return {"success": True, "data": {"status": "rejected"}, "message": "Funding request rejected"}

    amount = len(approved_ids) * 1000
    allocation_docs = [{
        "parentWarehouseId": parent["_id"], "hubId": request["hubId"], "requestId": request_oid,
        "deliveryPartnerId": ObjectId(partner_id), "workDate": request["workDate"],
        "amount": 1000, "usedAmount": 0, "status": "available",
        "allocatedBy": actor_id, "allocatedAt": now, "createdAt": now,
    } for partner_id in approved_ids]
    try:
        for partner_id in approved_ids:
            duplicate = await allocations.find_one({
                "hubId": request["hubId"], "deliveryPartnerId": ObjectId(partner_id),
                "workDate": request["workDate"],
            })
            if duplicate:
                raise HTTPException(status_code=409, detail="An allocation already exists for one of these settlements")
        await allocations.insert_many(allocation_docs)
        new_status = "approved" if len(approved_ids) == len(requested_ids) else "partially_approved"
        finalized = await requests.update_one(
            {"_id": request_oid, "parentWarehouseId": parent["_id"], "status": "processing", "processingBy": actor_id},
            {"$set": {
                "status": new_status, "approvedPartnerIds": [ObjectId(value) for value in approved_ids],
                "approvedAmount": amount, "decisionNotes": payload.notes, "decidedBy": actor_id,
                "decidedAt": now, "updatedAt": now,
            }, "$unset": {"processingBy": "", "processingAt": ""}},
        )
        if not finalized.modified_count:
            raise HTTPException(status_code=409, detail="The request could not be finalized; refresh and retry")
        await ledger.insert_one({
            "parentWarehouseId": parent["_id"], "hubId": request["hubId"], "requestId": request_oid,
            "type": "fund_allocation", "amount": amount, "workDate": request["workDate"],
            "partnerIds": [ObjectId(value) for value in approved_ids], "createdBy": actor_id, "createdAt": now,
        })
        await audit.insert_one({
            "event": "fund_request_" + new_status, "requestId": request_oid,
            "parentWarehouseId": parent["_id"], "hubId": request["hubId"],
            "partnerIds": [ObjectId(value) for value in approved_ids], "amount": amount,
            "notes": payload.notes, "actorId": actor_id, "createdAt": now,
        })
    except Exception:
        # Compensate partial writes if the approval flow fails. Keep the request
        # retryable rather than leaving a processing request or orphan allocation.
        await allocations.delete_many({"requestId": request_oid})
        await ledger.delete_many({"requestId": request_oid, "type": "fund_allocation"})
        await requests.update_one(
            {"_id": request_oid, "parentWarehouseId": parent["_id"], "status": "processing", "processingBy": actor_id},
            {"$set": {"status": prior_status, "updatedAt": datetime.utcnow()},
             "$unset": {"processingBy": "", "processingAt": ""}},
        )
        raise

    return {"success": True, "data": {"status": new_status, "approvedAmount": amount, "approvedPartnerCount": len(approved_ids)}, "message": "Funds allocated to the Local Hub"}

@router.get("/hub/me/daily-settlements/history")
async def get_hub_daily_settlement_history(limit: int = Query(default=100, ge=1, le=500), current_user: dict = Depends(get_current_user)):
    """Return paid daily customer-delivery settlements for the authenticated Local Hub only."""
    hub_id = _hub_id(current_user)
    rows = await MongoDB.get_collection("local_hub_daily_settlements").find({
        "hubId": ObjectId(hub_id), "status": "paid"
    }).sort([("paidAt", -1), ("workDate", -1)]).to_list(length=limit)
    members = await _facility_delivery_partner_rows(hub_id, "local_hub", "approved")
    member_by_id = {str(row.get("deliveryPartnerId")): row for row in members}
    history = []
    for row in rows:
        partner_id = str(row.get("deliveryPartnerId") or "")
        member = member_by_id.get(partner_id, {})
        paid_at = row.get("paidAt")
        history.append({
            "settlementId": str(row.get("_id") or ""),
            "deliveryPartnerId": partner_id,
            "partnerCode": member.get("partnerCode") or member.get("partnerId") or "",
            "partnerName": member.get("name") or member.get("fullName") or "Delivery Partner",
            "phone": member.get("phone") or "",
            "workDate": row.get("workDate"),
            "amount": float(row.get("amount") or 0),
            "paymentMethod": row.get("paymentMethod") or "",
            "reference": row.get("reference") or "",
            "notes": row.get("notes") or "",
            "paidAt": paid_at.isoformat() if isinstance(paid_at, datetime) else paid_at,
        })
    return {"success": True, "data": {"history": history, "count": len(history)}}


@router.post("/hub/me/daily-settlements/{partner_id}/pay")
async def pay_hub_daily_settlement(partner_id: str, payload: HubDailyPaymentRequest, date: str = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"), current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    work_date = date or datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
    if not ObjectId.is_valid(partner_id):
        raise HTTPException(status_code=400, detail="Invalid delivery partner")
    membership = await MongoDB.get_collection("facility_delivery_partners").find_one({"facilityId": ObjectId(hub_id), "facilityType": "local_hub", "deliveryPartnerId": ObjectId(partner_id), "status": "approved", "deletedAt": None})
    if not membership:
        raise HTTPException(status_code=403, detail="Partner is not an approved member of this Local Hub")
    snapshot = await get_hub_daily_settlements(work_date, current_user)
    partner = next((row for row in snapshot["data"]["partners"] if row["deliveryPartnerId"] == partner_id), None)
    if not partner or partner["paymentStatus"] == "paid":
        raise HTTPException(status_code=409, detail="Daily settlement is already paid or the partner is not eligible")
    if partner["eligibleAmount"] != 1000:
        raise HTTPException(status_code=409, detail="₹1,000 is payable only after a confirmed customer delivery assignment")
    allocation = await MongoDB.get_collection("local_hub_fund_allocations").find_one({"hubId": ObjectId(hub_id), "deliveryPartnerId": ObjectId(partner_id), "workDate": work_date, "status": "available", "usedAmount": {"$lt": 1000}})
    if not allocation:
        raise HTTPException(status_code=409, detail="The parent warehouse must allocate funds for this partner and work date before payment")
    now = datetime.utcnow()
    settlement_id = f"{hub_id}:{partner_id}:{work_date}"
    collection = MongoDB.get_collection("local_hub_daily_settlements")
    allocations = MongoDB.get_collection("local_hub_fund_allocations")

    # Atomically reserve this partner's one-day allocation before recording payment.
    # This prevents concurrent requests from consuming the same allocation twice.
    claimed = await allocations.update_one(
        {"_id": allocation["_id"], "hubId": ObjectId(hub_id), "deliveryPartnerId": ObjectId(partner_id),
         "workDate": work_date, "status": "available", "usedAmount": {"$lt": 1000}},
        {"$set": {"usedAmount": 1000, "status": "consumed", "paidAt": now, "settlementId": settlement_id}},
    )
    if not claimed.modified_count:
        raise HTTPException(status_code=409, detail="This partner allocation has already been used. Refresh the settlement list.")

    try:
        await collection.insert_one({
            "_id": settlement_id, "hubId": ObjectId(hub_id), "parentWarehouseId": allocation["parentWarehouseId"],
            "deliveryPartnerId": ObjectId(partner_id), "workDate": work_date, "amount": 1000,
            "status": "paid", "paymentMethod": payload.paymentMethod, "reference": payload.reference,
            "notes": payload.notes, "fundAllocationId": allocation["_id"], "paidAt": now,
            "paidBy": ObjectId(str(current_user["_id"])), "createdAt": now,
        })
    except Exception:
        # Release the allocation only when this request did not create the unique settlement.
        await allocations.update_one(
            {"_id": allocation["_id"], "settlementId": settlement_id, "status": "consumed"},
            {"$set": {"usedAmount": 0, "status": "available"}, "$unset": {"paidAt": "", "settlementId": ""}},
        )
        raise HTTPException(status_code=409, detail="A settlement already exists for this partner and date")

    await MongoDB.get_collection("local_hub_financial_ledger").insert_one({
        "parentWarehouseId": allocation["parentWarehouseId"], "hubId": ObjectId(hub_id),
        "type": "partner_payment", "amount": -1000, "workDate": work_date,
        "deliveryPartnerId": ObjectId(partner_id), "allocationId": allocation["_id"],
        "settlementId": settlement_id, "createdBy": ObjectId(str(current_user["_id"])), "createdAt": now,
    })
    return {"success": True, "data": {"settlementId": settlement_id, "amount": 1000, "status": "paid", "paidAt": now.isoformat()}, "message": "Daily delivery payment recorded"}




class HubReceiptLine(BaseModel):
    itemId: Optional[str] = None
    productId: Optional[str] = None
    receivedQuantity: float = Field(..., ge=0)
    damagedQuantity: float = Field(default=0, ge=0)
    rejectedQuantity: float = Field(default=0, ge=0)
    notes: Optional[str] = Field(default=None, max_length=300)


class HubReceiptRequest(BaseModel):
    items: List[HubReceiptLine] = Field(..., min_length=1, max_length=200)
    qualityApproved: bool = False
    notes: Optional[str] = Field(default=None, max_length=1000)


@router.get("/hub/me/reports")
async def get_hub_reports(current_user: dict = Depends(get_current_user)):
    """Facility-scoped operations and COD handover ledger for the current hub."""
    hub_id = _hub_id(current_user)
    transfer_rows = await MongoDB.get_collection("warehouse_order_transfers").find({
        "destinationWarehouseId": {"$in": [ObjectId(hub_id), hub_id]},
        "deletedAt": None,
    }).sort("updatedAt", -1).to_list(length=5000)
    jobs = await MongoDB.get_collection("delivery_jobs").find({
        "localHubId": {"$in": [ObjectId(hub_id), hub_id]},
        "deletedAt": None,
    }).sort("updatedAt", -1).to_list(length=5000)
    handovers = await MongoDB.get_collection("local_hub_cod_handovers").find({
        "assignedLocalHubId": {"$in": [ObjectId(hub_id), hub_id]},
    }).sort("requestedAt", -1).to_list(length=5000)
    pending = [row for row in handovers if str(row.get("status") or "").lower() in ("requested", "under_review")]
    received = [row for row in handovers if str(row.get("status") or "").lower() == "received"]
    rejected = [row for row in handovers if str(row.get("status") or "").lower() == "rejected"]
    def serial(row):
        return {
            "id": str(row.get("_id") or ""),
            "requestId": row.get("requestId"),
            "deliveryPartnerId": str(row.get("deliveryPartnerId") or ""),
            "amount": round(float(row.get("amount") or 0), 2),
            "receivedAmount": round(float(row.get("receivedAmount") or 0), 2),
            "status": row.get("status"),
            "receiptNumber": row.get("receiptNumber"),
            "requestedAt": row.get("requestedAt").isoformat() if isinstance(row.get("requestedAt"), datetime) else row.get("requestedAt"),
            "confirmedAt": row.get("confirmedAt").isoformat() if isinstance(row.get("confirmedAt"), datetime) else row.get("confirmedAt"),
            "rejectionReason": row.get("rejectionReason"),
            "notes": row.get("notes"),
        }
    return {
        "success": True,
        "data": {
            "summary": {
                "incomingTransfers": len(transfer_rows),
                "receivedOrders": sum(1 for row in transfer_rows if str(row.get("status") or "").lower() in ("received", "ready_for_delivery")),
                "receiptReviewRequired": sum(1 for row in transfer_rows if str(row.get("status") or "").lower() == "receipt_review_required"),
                "publishedDeliveries": len(jobs),
                "deliveredOrders": sum(1 for row in jobs if str(row.get("status") or "").lower() in ("delivered", "completed")),
                "pendingCodHandovers": round(sum(float(row.get("amount") or 0) for row in pending), 2),
                "confirmedCodHandovers": round(sum(float(row.get("receivedAmount") or row.get("amount") or 0) for row in received), 2),
                "rejectedCodHandovers": len(rejected),
            },
            "cashLedger": [serial(row) for row in handovers],
            "updatedAt": datetime.utcnow().isoformat(),
        },
    }


class CODHandoverConfirm(BaseModel):
    receivedAmount: float = Field(..., gt=0)
    notes: Optional[str] = Field(default=None, max_length=500)

class CODHandoverReject(BaseModel):
    reason: str = Field(..., min_length=5, max_length=500)

@router.get("/hub/me/cod-handover-requests")
async def list_hub_cod_handovers(current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    collection = MongoDB.get_collection("local_hub_cod_handovers")
    rows = await collection.find({"assignedLocalHubId": {"$in": [hub_id, ObjectId(hub_id)]}}).sort("requestedAt", -1).to_list(length=500)
    users = MongoDB.get_collection("users")
    output = []
    for row in rows:
        partner_id = str(row.get("deliveryPartnerId") or "")
        partner = await users.find_one({"_id": ObjectId(partner_id)}) if ObjectId.is_valid(partner_id) else None
        orders = []
        for order_id in row.get("orderIds") or []:
            oid = str(order_id)
            order = await order_repository.get_by_id(oid) if ObjectId.is_valid(oid) else None
            if order:
                orders.append({"orderId": oid, "orderNumber": order.get("orderNumber") or order.get("orderNo") or oid, "customerName": order.get("customerName") or (order.get("deliveryAddress") or {}).get("name"), "amount": 0})
        settlements = await MongoDB.get_collection("cash_settlements").find({"_id": {"$in": row.get("settlementIds") or []}}).to_list(length=250)
        by_id = {str(s.get("_id")): s for s in settlements}
        for item, sid in zip(orders, row.get("settlementIds") or []):
            item["amount"] = float((by_id.get(str(sid)) or {}).get("amount") or 0)
        output.append({"id": str(row["_id"]), "requestId": row.get("requestId"), "status": row.get("status"),
            "amount": float(row.get("amount") or 0), "availableSelectedCash": float(row.get("availableSelectedCash") or 0),
            "requestedAt": row.get("requestedAt").isoformat() if isinstance(row.get("requestedAt"), datetime) else row.get("requestedAt"),
            "confirmedAt": row.get("confirmedAt").isoformat() if isinstance(row.get("confirmedAt"), datetime) else row.get("confirmedAt"),
            "receiptNumber": row.get("receiptNumber"), "rejectionReason": row.get("rejectionReason"),
            "deliveryPartner": {"id": partner_id, "name": (partner or {}).get("name") or "Delivery Partner", "phone": (partner or {}).get("phone")},
            "orders": orders, "notes": row.get("notes")})
    return {"success": True, "data": {"requests": output,
        "counts": {"pending": sum(1 for x in output if x["status"] in ("requested", "under_review")),
                   "received": sum(1 for x in output if x["status"] == "received"),
                   "rejected": sum(1 for x in output if x["status"] == "rejected")}}}

@router.post("/hub/me/cod-handover-requests/{request_id}/confirm")
async def confirm_hub_cod_handover(request_id: str, payload: CODHandoverConfirm, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    if not ObjectId.is_valid(request_id):
        raise HTTPException(status_code=400, detail="Invalid handover request ID")
    collection = MongoDB.get_collection("local_hub_cod_handovers")
    request = await collection.find_one({"_id": ObjectId(request_id), "assignedLocalHubId": {"$in": [hub_id, ObjectId(hub_id)]}})
    if not request:
        raise HTTPException(status_code=404, detail="Handover request not found for this Local Hub")
    if request.get("status") != "requested":
        raise HTTPException(status_code=409, detail=f"This request is already {request.get('status')}")
    requested_amount = round(float(request.get("amount") or 0), 2)
    if abs(float(payload.receivedAmount) - requested_amount) > 0.009:
        raise HTTPException(status_code=422, detail="Received amount must match the requested amount. Reject the request and ask the partner to submit the corrected amount.")
    now = datetime.utcnow()
    receipt = "HUB-COD-" + now.strftime("%Y%m%d") + "-" + secrets.token_hex(4).upper()
    result = await collection.update_one({"_id": request["_id"], "status": "requested"}, {"$set": {
        "status": "received", "receivedAmount": requested_amount, "confirmedAt": now, "confirmedBy": ObjectId(str(current_user["_id"])),
        "receiptNumber": receipt, "notes": payload.notes, "updatedAt": now}})
    if not result.modified_count:
        raise HTTPException(status_code=409, detail="This handover request has already been processed")
    settlements = MongoDB.get_collection("cash_settlements")
    await settlements.update_many({"_id": {"$in": request.get("settlementIds") or []}, "handoverRequestId": request.get("requestId"), "handoverStatus": "requested"}, {"$set": {
        "handoverStatus": "received", "handedOverAt": now, "handoverConfirmedAt": now, "handoverConfirmedBy": ObjectId(str(current_user["_id"])),
        "handoverReceiptNumber": receipt, "handoverReceivedAmount": requested_amount, "updatedAt": now}})
    return {"success": True, "data": {"requestId": request.get("requestId"), "receiptNumber": receipt, "receivedAmount": requested_amount, "status": "received"},
        "message": "Cash handover confirmed. Receipt generated and partner settlement records updated."}

@router.post("/hub/me/cod-handover-requests/{request_id}/reject")
async def reject_hub_cod_handover(request_id: str, payload: CODHandoverReject, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    if not ObjectId.is_valid(request_id):
        raise HTTPException(status_code=400, detail="Invalid handover request ID")
    collection = MongoDB.get_collection("local_hub_cod_handovers")
    request = await collection.find_one({"_id": ObjectId(request_id), "assignedLocalHubId": {"$in": [hub_id, ObjectId(hub_id)]}, "status": "requested"})
    if not request:
        raise HTTPException(status_code=404, detail="Pending handover request not found")
    now = datetime.utcnow()
    result = await collection.update_one({"_id": request["_id"], "status": "requested"}, {"$set": {"status": "rejected",
        "rejectionReason": payload.reason.strip(), "rejectedAt": now, "rejectedBy": ObjectId(str(current_user["_id"])), "updatedAt": now}})
    if not result.modified_count:
        raise HTTPException(status_code=409, detail="This handover request has already been processed")
    await MongoDB.get_collection("cash_settlements").update_many({"_id": {"$in": request.get("settlementIds") or []}, "handoverRequestId": request.get("requestId"), "handoverStatus": "requested"}, {"$set": {"handoverStatus": "rejected", "handoverRejectedAt": now, "handoverRejectionReason": payload.reason.strip(), "updatedAt": now}})
    return {"success": True, "data": {"requestId": request.get("requestId"), "status": "rejected", "reason": payload.reason.strip()}, "message": "Handover request rejected with reason recorded."}

@router.get("/facility/me/cod-handover-requests")
async def list_facility_cod_handovers(current_user: dict = Depends(get_current_user)):
    """List COD cash requests addressed to the facility that owns this account."""
    facility_id, facility_type, facility = await _facility_manager_context(current_user)
    collection = MongoDB.get_collection("facility_cod_handovers")
    rows = await collection.find({
        "assignedFacilityId": ObjectId(facility_id),
        "assignedFacilityType": facility_type,
    }).sort("requestedAt", -1).to_list(length=500)
    users = MongoDB.get_collection("users")
    settlements = MongoDB.get_collection("cash_settlements")
    output = []
    for row in rows:
        partner_id = str(row.get("deliveryPartnerId") or "")
        partner = await users.find_one({"_id": ObjectId(partner_id)}) if ObjectId.is_valid(partner_id) else None
        partner_name = " ".join(part for part in (
            str((partner or {}).get("firstName") or "").strip(),
            str((partner or {}).get("lastName") or "").strip(),
        ) if part).strip() or (partner or {}).get("name") or "Delivery Partner"
        order_ids = row.get("orderIds") or []
        settlement_ids = row.get("settlementIds") or []
        order_rows = []
        for index, order_ref in enumerate(order_ids):
            order_id = str(order_ref)
            order = await order_repository.get_by_id(order_id) if ObjectId.is_valid(order_id) else None
            settlement_ref = settlement_ids[index] if index < len(settlement_ids) else None
            settlement = await settlements.find_one({"_id": settlement_ref}) if settlement_ref else None
            if order:
                order_rows.append({
                    "orderId": order_id,
                    "orderNumber": order.get("orderNumber") or order.get("orderNo") or order_id,
                    "customerName": order.get("customerName") or order.get("buyerName") or "Customer",
                    "amount": round(float((settlement or {}).get("amount") or 0), 2),
                })
        requested_at = row.get("requestedAt")
        confirmed_at = row.get("confirmedAt")
        rejected_at = row.get("rejectedAt")
        output.append({
            "id": str(row.get("_id") or ""),
            "requestId": row.get("requestId"),
            "facilityId": facility_id,
            "facilityType": facility_type,
            "facilityName": facility.get("name") or facility.get("warehouseName") or "Facility",
            "status": row.get("status") or "requested",
            "amount": round(float(row.get("amount") or 0), 2),
            "receivedAmount": round(float(row.get("receivedAmount") or 0), 2),
            "requestedAt": requested_at.isoformat() if isinstance(requested_at, datetime) else requested_at,
            "confirmedAt": confirmed_at.isoformat() if isinstance(confirmed_at, datetime) else confirmed_at,
            "rejectedAt": rejected_at.isoformat() if isinstance(rejected_at, datetime) else rejected_at,
            "receiptNumber": row.get("receiptNumber"),
            "rejectionReason": row.get("rejectionReason"),
            "notes": row.get("notes"),
            "deliveryPartner": {
                "id": partner_id,
                "name": partner_name,
                "phone": (partner or {}).get("phone"),
            },
            "orders": order_rows,
        })
    return {
        "success": True,
        "data": {
            "facility": {
                "id": facility_id,
                "type": facility_type,
                "name": facility.get("name") or facility.get("warehouseName") or "Facility",
            },
            "requests": output,
            "counts": {
                "pending": sum(1 for row in output if row["status"] in ("requested", "under_review")),
                "received": sum(1 for row in output if row["status"] == "received"),
                "rejected": sum(1 for row in output if row["status"] == "rejected"),
            },
        },
    }


@router.post("/facility/me/cod-handover-requests/{request_id}/confirm")
async def confirm_facility_cod_handover(
    request_id: str,
    payload: CODHandoverConfirm,
    current_user: dict = Depends(get_current_user),
):
    """Confirm physical COD cash at the facility that assigned final delivery."""
    facility_id, facility_type, _ = await _facility_manager_context(current_user)
    if not ObjectId.is_valid(request_id):
        raise HTTPException(status_code=400, detail="Invalid handover request ID")
    collection = MongoDB.get_collection("facility_cod_handovers")
    request = await collection.find_one({
        "_id": ObjectId(request_id),
        "assignedFacilityId": ObjectId(facility_id),
        "assignedFacilityType": facility_type,
        "status": "requested",
    })
    if not request:
        raise HTTPException(status_code=404, detail="Pending COD handover request was not found for this facility")
    expected_amount = round(float(request.get("amount") or 0), 2)
    if abs(float(payload.receivedAmount) - expected_amount) > 0.009:
        raise HTTPException(status_code=422, detail="Received cash must match the request total. Reject the request and ask the partner to correct the amount.")
    now = datetime.utcnow()
    receipt_number = "COD-" + now.strftime("%Y%m%d") + "-" + secrets.token_hex(4).upper()
    result = await collection.update_one(
        {
            "_id": request["_id"],
            "assignedFacilityId": ObjectId(facility_id),
            "assignedFacilityType": facility_type,
            "status": "requested",
        },
        {"$set": {
            "status": "received",
            "receivedAmount": expected_amount,
            "confirmedAt": now,
            "confirmedBy": ObjectId(str(current_user["_id"])),
            "receiptNumber": receipt_number,
            "notes": payload.notes,
            "updatedAt": now,
        }},
    )
    if not result.modified_count:
        raise HTTPException(status_code=409, detail="This handover request has already been processed")
    await MongoDB.get_collection("cash_settlements").update_many(
        {
            "_id": {"$in": request.get("settlementIds") or []},
            "handoverRequestId": request.get("requestId"),
            "handoverStatus": "requested",
        },
        {"$set": {
            "handoverStatus": "received",
            "handedOverAt": now,
            "handoverConfirmedAt": now,
            "handoverConfirmedBy": ObjectId(str(current_user["_id"])),
            "handoverReceiptNumber": receipt_number,
            "handoverReceivedAmount": expected_amount,
            "updatedAt": now,
        }},
    )
    return {
        "success": True,
        "data": {
            "requestId": request.get("requestId"),
            "receiptNumber": receipt_number,
            "receivedAmount": expected_amount,
            "facilityId": facility_id,
            "facilityType": facility_type,
            "status": "received",
        },
        "message": "COD cash handover confirmed. Receipt generated and settlement history updated.",
    }


@router.post("/facility/me/cod-handover-requests/{request_id}/reject")
async def reject_facility_cod_handover(
    request_id: str,
    payload: CODHandoverReject,
    current_user: dict = Depends(get_current_user),
):
    """Reject a cash request with a reason, retaining its audit trail."""
    facility_id, facility_type, _ = await _facility_manager_context(current_user)
    if not ObjectId.is_valid(request_id):
        raise HTTPException(status_code=400, detail="Invalid handover request ID")
    collection = MongoDB.get_collection("facility_cod_handovers")
    request = await collection.find_one({
        "_id": ObjectId(request_id),
        "assignedFacilityId": ObjectId(facility_id),
        "assignedFacilityType": facility_type,
        "status": "requested",
    })
    if not request:
        raise HTTPException(status_code=404, detail="Pending COD handover request was not found for this facility")
    now = datetime.utcnow()
    reason = payload.reason.strip()
    result = await collection.update_one(
        {"_id": request["_id"], "status": "requested"},
        {"$set": {
            "status": "rejected",
            "rejectionReason": reason,
            "rejectedAt": now,
            "rejectedBy": ObjectId(str(current_user["_id"])),
            "updatedAt": now,
        }},
    )
    if not result.modified_count:
        raise HTTPException(status_code=409, detail="This handover request has already been processed")
    await MongoDB.get_collection("cash_settlements").update_many(
        {
            "_id": {"$in": request.get("settlementIds") or []},
            "handoverRequestId": request.get("requestId"),
            "handoverStatus": "requested",
        },
        {"$set": {
            "handoverStatus": "rejected",
            "handoverRejectedAt": now,
            "handoverRejectionReason": reason,
            "updatedAt": now,
        }},
    )
    return {
        "success": True,
        "data": {"requestId": request.get("requestId"), "status": "rejected", "reason": reason},
        "message": "COD handover rejected. Reason recorded in settlement history.",
    }


@router.post("/hub/me/transfers/{transfer_id}/receive")
async def receive_hub_transfer(
    transfer_id: str,
    payload: HubReceiptRequest,
    current_user: dict = Depends(get_current_user),
):
    """Record actual item quantities and quality before releasing a hub order."""
    hub_id = _hub_id(current_user)
    if not ObjectId.is_valid(transfer_id):
        raise HTTPException(status_code=400, detail="Invalid transfer id")
    transfers = MongoDB.get_collection("warehouse_order_transfers")
    hub_id_values = [ObjectId(hub_id), hub_id]
    destination_fields = (
        "destinationWarehouseId", "destinationFacilityId", "localHubId",
        "destinationHubId", "hubId", "assignedLocalHubId",
    )
    transfer = await transfers.find_one({
        "_id": ObjectId(transfer_id),
        "$or": [{field: {"$in": hub_id_values}} for field in destination_fields],
        "deletedAt": {"$in": [None, False, ""]},
    })
    if not transfer:
        # Farmer-fulfillment transfer records are stored separately and arrive
        # with status arrived_at_hub. Resolve them here so the same receipt
        # verification screen can safely process either transfer workflow.
        transfers = MongoDB.get_collection("farmer_fulfillment_hub_transfers")
        transfer = await transfers.find_one({
            "_id": ObjectId(transfer_id),
            "$or": [{field: {"$in": hub_id_values}} for field in destination_fields],
            "deletedAt": {"$in": [None, False, ""]},
        })
    if not transfer:
        # Last-resort recovery for legacy transfer rows whose destination field
        # is stale: authorize through the order's canonical localHubId instead.
        candidate = await transfers.find_one({"_id": ObjectId(transfer_id), "deletedAt": {"$in": [None, False, ""]}})
        if not candidate:
            candidate = await MongoDB.get_collection("farmer_fulfillment_hub_transfers").find_one({
                "_id": ObjectId(transfer_id), "deletedAt": {"$in": [None, False, ""]},
            })
        candidate_order_id = str((candidate or {}).get("orderId") or "")
        candidate_order = await order_repository.get_by_id(candidate_order_id) if ObjectId.is_valid(candidate_order_id) else None
        if candidate and candidate_order and str(candidate_order.get("localHubId") or "") == hub_id:
            transfer = candidate
            transfers = MongoDB.get_collection(
                "farmer_fulfillment_hub_transfers"
                if await MongoDB.get_collection("farmer_fulfillment_hub_transfers").find_one({"_id": ObjectId(transfer_id)})
                else "warehouse_order_transfers"
            )
    if not transfer:
        raise HTTPException(status_code=404, detail="Transfer not addressed to this hub")
    allowed_statuses = ("dispatched", "assigned", "in_transit", "arrived_at_destination", "arrived_at_hub", "hub_arrived_pending_receipt", "receipt_review_required")
    if transfer.get("status") == "received":
        raise HTTPException(status_code=409, detail="This shipment has already passed receipt verification")
    if transfer.get("status") not in allowed_statuses:
        raise HTTPException(status_code=409, detail=f"Cannot receive transfer from status {transfer.get('status')}")

    order_id = str(transfer.get("orderId") or "")
    order = await order_repository.get_by_id(order_id) if ObjectId.is_valid(order_id) else None
    if not order:
        raise HTTPException(status_code=404, detail="The customer order linked to this transfer could not be found")
    expected_items = order.get("items") or transfer.get("items") or []
    if not expected_items:
        raise HTTPException(status_code=409, detail="This shipment has no item-level expected quantities. Correct the source transfer before receiving it.")

    submitted = payload.items
    receipt_rows = []
    all_quantities_match = True
    submitted_by_product = {}
    submitted_by_item = {}
    for line in submitted:
        if line.productId:
            submitted_by_product[line.productId] = line
        if line.itemId:
            submitted_by_item[line.itemId] = line

    for index, expected in enumerate(expected_items):
        item_id = str(expected.get("_id") or expected.get("id") or index)
        product_id = str(expected.get("productId") or expected.get("product_id") or "")
        line = submitted_by_item.get(item_id) or (submitted_by_product.get(product_id) if product_id else None)
        if not line and len(expected_items) == len(submitted):
            line = submitted[index]
        if not line:
            raise HTTPException(status_code=422, detail=f"Enter actual received quantity and quality for {expected.get('productName') or expected.get('name') or 'every item'}")
        expected_quantity = float(expected.get("quantity") or expected.get("allocatedQuantity") or expected.get("packedQuantity") or 0)
        accepted_quantity = float(line.receivedQuantity or 0)
        damaged_quantity = float(line.damagedQuantity or 0)
        rejected_quantity = float(line.rejectedQuantity or 0)
        total_counted = accepted_quantity + damaged_quantity + rejected_quantity
        line_matches = (
            accepted_quantity + 1e-9 >= expected_quantity
            and damaged_quantity <= 1e-9
            and rejected_quantity <= 1e-9
        )
        if abs(total_counted - expected_quantity) > 0.0001:
            line_matches = False
        all_quantities_match = all_quantities_match and line_matches
        receipt_rows.append({
            "itemId": item_id,
            "productId": product_id or None,
            "productName": expected.get("productName") or expected.get("name") or "Produce",
            "expectedQuantity": expected_quantity,
            "receivedQuantity": accepted_quantity,
            "damagedQuantity": damaged_quantity,
            "rejectedQuantity": rejected_quantity,
            "unit": expected.get("unit") or expected.get("measurementUnit") or "kg",
            "notes": line.notes,
            "quantityMatched": line_matches,
        })

    quality_passed = bool(payload.qualityApproved) and all_quantities_match
    receipt_status = "approved" if quality_passed else "review_required"
    next_transfer_status = "received" if quality_passed else "receipt_review_required"
    now = datetime.utcnow()
    await transfers.update_one(
        {"_id": transfer["_id"], "status": {"$in": list(allowed_statuses)}},
        {"$set": {
            "status": next_transfer_status,
            "receiptStatus": receipt_status,
            "receiptVerification": {
                "items": receipt_rows,
                "qualityApproved": bool(payload.qualityApproved),
                "quantityMatched": all_quantities_match,
                "submittedAt": now,
                "submittedBy": ObjectId(str(current_user["_id"])),
                "notes": payload.notes,
            },
            "receiptNotes": payload.notes or "",
            "receivedAt": now if quality_passed else None,
            "receivedBy": ObjectId(str(current_user["_id"])),
            "updatedAt": now,
        }},
    )
    hub = await MongoDB.get_collection("warehouses").find_one({"_id": ObjectId(hub_id)})
    location = (hub or {}).get("location") or {}
    coords = location.get("coordinates") or []
    if quality_passed:
        await order_repository.update({"_id": ObjectId(order_id)}, {
            "transferStatus": "hub_received",
            "nearbyFulfillmentLocationId": ObjectId(hub_id),
            "nearbyFulfillmentLocation": {"name": (hub or {}).get("name"), "address": (hub or {}).get("address"), "coordinates": coords},
            "deliveryPickupLocation": {"name": (hub or {}).get("name"), "address": (hub or {}).get("address"), "coordinates": coords},
            "updatedAt": now,
        })
    else:
        await order_repository.update({"_id": ObjectId(order_id)}, {
            "transferStatus": "hub_receipt_review_required",
            "hubReceiptStatus": receipt_status,
            "updatedAt": now,
        })
    return {
        "success": True,
        "data": {
            "transferId": transfer_id,
            "status": next_transfer_status,
            "receiptStatus": receipt_status,
            "qualityApproved": bool(payload.qualityApproved),
            "quantityMatched": all_quantities_match,
            "items": receipt_rows,
        },
        "message": "Physical quantities and quality verified. The order can now be released for delivery." if quality_passed else "Receipt discrepancy recorded. Correct the quantities or quality findings and submit verification again before publishing.",
    }


@router.post("/hub/me/orders/{order_id}/publish")
async def publish_hub_order(order_id: str, current_user: dict = Depends(get_current_user)):
    hub_id = _hub_id(current_user)
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="Invalid order id")
    order = await order_repository.get_by_id(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    transfers = MongoDB.get_collection("warehouse_order_transfers")
    transfer = await transfers.find_one({
        "orderId": {"$in": [ObjectId(order_id), order_id]},
        "destinationWarehouseId": {"$in": [ObjectId(hub_id), hub_id]},
        "status": "received",
        "receiptStatus": "approved",
        "deletedAt": None,
    })
    if not transfer:
        raise HTTPException(status_code=409, detail="Complete item quantity and quality verification at this hub before publishing the order")
    # Every customer-delivery job published by a Local Hub is restricted to
    # that hub's own verified partner pool. It must never become a global job
    # visible to delivery partners belonging to other facilities.
    memberships = await MongoDB.get_collection("facility_delivery_partners").find({
        "facilityId": ObjectId(hub_id),
        "facilityType": "local_hub",
        "status": "approved",
        "deletedAt": None,
    }).to_list(length=500)
    eligible_partner_ids = []
    for membership in memberships:
        partner_id = str(membership.get("deliveryPartnerId") or "")
        if not ObjectId.is_valid(partner_id):
            continue
        profile = await delivery_repository.get_by_id(partner_id)
        # Local Hub membership approval controls visibility; KYC status is
        # surfaced to the manager and does not suppress an active hub member.
        if not profile or profile.get("deletedAt"):
            continue
        eligible_partner_ids.append(ObjectId(partner_id))
    eligible_partner_ids = list({str(value): value for value in eligible_partner_ids}.values())
    if not eligible_partner_ids:
        raise HTTPException(
            status_code=409,
            detail="Approve and add at least one active delivery partner to this Local Hub before publishing final delivery.",
        )

    existing = await delivery_job_repository.get_by_order_id(order_id)
    if existing and str(existing.get("localHubId") or "") == hub_id and existing.get("status") in (JOB_OPEN, "accepted", "delivered"):
        # Repair older published jobs so their eligibility is narrowed to
        # this facility's approved partner pool as well as refreshing address.
        complete_address = format_customer_delivery_address(order.get("deliveryAddress"), order)
        await MongoDB.get_collection("delivery_jobs").update_one(
            {"_id": existing["_id"], "localHubId": {"$in": [ObjectId(hub_id), hub_id]}},
            {"$set": {
                "deliveryAddress": complete_address or existing.get("deliveryAddress"),
                "eligiblePartnerIds": eligible_partner_ids,
                "assignedByFacilityId": ObjectId(hub_id),
                "assignedByFacilityType": "local_hub",
                "publishedByHubManagerId": ObjectId(str(current_user["_id"])),
                "updatedAt": datetime.utcnow(),
            }},
        )
        return {"success": True, "data": {"jobId": str(existing["_id"]), "status": existing.get("status")}, "message": "Delivery job is available only to this Local Hub's approved delivery partners"}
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
    job["eligiblePartnerIds"] = eligible_partner_ids
    job["assignedByFacilityId"] = ObjectId(hub_id)
    job["assignedByFacilityType"] = "local_hub"
    job["assignmentMode"] = "facility_marketplace"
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
