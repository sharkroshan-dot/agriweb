from fastapi import APIRouter, Depends, HTTPException, status, Query
from typing import List, Optional
from app.api.v1.auth import get_current_user
from app.schemas.user import (
    UserResponse, UserUpdate, UserProfileResponse,
    AddressResponse, AddressCreate, AddressUpdate,
    ChangePasswordRequest
)
from app.services.user_service import UserService
from app.services.auth_service import AuthService
from app.services.order_service import _convert_objectids
from app.repositories.user_repository import user_repository
from app.core.security import Security
from app.utils.helpers import normalize_phone_number
import logging
from datetime import datetime

logger = logging.getLogger(__name__)
router = APIRouter()


def _serialize_user_response(user: dict, fallback_user: Optional[dict] = None) -> dict:
    """Normalize MongoDB user documents for the public UserResponse schema.

    Database user documents use _id and a mix of camelCase/snake_case fields.
    This explicit allow-list also prevents passwordHash and other private
    account fields from being included in the API response.
    """
    source = user or {}
    fallback = fallback_user or {}
    return {
        "id": str(source.get("_id") or source.get("id") or fallback.get("_id") or ""),
        "email": source.get("email") or fallback.get("email") or "",
        "phone": str(source.get("phone") or fallback.get("phone") or ""),
        "first_name": source.get("firstName") or source.get("first_name") or fallback.get("firstName") or fallback.get("first_name") or "",
        "last_name": source.get("lastName") or source.get("last_name") or fallback.get("lastName") or fallback.get("last_name") or "",
        "role": source.get("role") or fallback.get("role") or "customer",
        "avatar_url": source.get("avatar_url") or source.get("avatarUrl") or fallback.get("avatar_url") or fallback.get("avatarUrl"),
        "is_verified": bool(source.get("isVerified", source.get("is_verified", fallback.get("isVerified", fallback.get("is_verified", False))))),
        "is_active": bool(source.get("isActive", source.get("is_active", fallback.get("isActive", fallback.get("is_active", True))))),
        "created_at": source.get("createdAt") or source.get("created_at") or fallback.get("createdAt") or fallback.get("created_at") or datetime.utcnow(),
        "updated_at": source.get("updatedAt") or source.get("updated_at") or fallback.get("updatedAt") or fallback.get("updated_at"),
    }


def _has_valid_address_coordinates(location) -> bool:
    """Reject missing, malformed, out-of-range and (0, 0) placeholder points."""
    if not isinstance(location, dict) or location.get("type") != "Point":
        return False
    coords = location.get("coordinates")
    if not isinstance(coords, (list, tuple)) or len(coords) < 2:
        return False
    try:
        lng, lat = float(coords[0]), float(coords[1])
    except (TypeError, ValueError, OverflowError):
        return False
    return (
        -90 <= lat <= 90
        and -180 <= lng <= 180
        and not (abs(lat) < 1e-9 and abs(lng) < 1e-9)
    )


async def _geocode_address_data(address_data) -> Optional[dict]:
    """Geocode a manually-typed address so every saved address carries real
    coordinates (street-level via Nominatim/Photon, city-centre as fallback).
    Returns None if the address cannot be resolved; the caller saves it without
    coordinates and on-the-fly geocoding still runs at fee-estimate time."""
    from app.services.order_service import geocode_address
    try:
        return await geocode_address({
            "address_line1": address_data.address_line1,
            "address_line2": address_data.address_line2 or "",
            "city": address_data.city,
            "state": address_data.state,
            "zip_code": address_data.zip_code,
            "country": address_data.country,
        })
    except Exception as e:
        logger.warning("Address geocoding failed: %s", e)
        return None

@router.get("/me", response_model=UserProfileResponse)
async def get_my_profile(current_user: dict = Depends(get_current_user)):
    """
    Get current user's complete profile.
    
    Returns user details, role-specific profile, addresses, and stats.
    """
    user_id = str(current_user["_id"])
    profile = await UserService.get_user_profile(user_id)
    if not profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )
    
    profile = _convert_objectids(profile)
    
    return profile

@router.put("/me", response_model=dict)
async def update_my_profile(
    update_data: UserUpdate,
    current_user: dict = Depends(get_current_user)
):
    """
    Update current user's profile.
    
    - **firstName**: Updated first name
    - **lastName**: Updated last name
    - **avatarUrl**: Updated avatar URL
    - **phone**: Updated phone number
    """
    user_id = str(current_user["_id"])

    # Compare against the persisted user record, not just the token dependency
    # snapshot. This also handles legacy phone formatting and stale auth data.
    stored_user = await UserService.get_user_by_id(user_id)
    if not stored_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )

    phone_update_skipped = False
    if update_data.phone:
        requested_phone = normalize_phone_number(update_data.phone)
        stored_phone = ""
        if stored_user.get("phone"):
            try:
                stored_phone = normalize_phone_number(str(stored_user["phone"]))
            except ValueError:
                stored_phone = str(stored_user.get("phone") or "").strip()

        if requested_phone == stored_phone:
            # The customer retained their own number. Do not write the phone
            # field again or let a legacy duplicate block unrelated profile edits.
            safe_payload = update_data.dict(exclude_unset=True)
            safe_payload.pop("phone", None)
            update_data = UserUpdate(**safe_payload)
        else:
            existing_user = await UserService.get_user_by_phone_excluding_user(
                requested_phone, user_id
            )
            if existing_user:
                # Do not let a phone-number conflict prevent independent profile
                # fields (name/avatar) from being saved. If the user submitted
                # only this conflicting phone number, return a clear validation error.
                other_updates = update_data.dict(exclude_unset=True)
                other_updates.pop("phone", None)
                phone_update_skipped = True
                if not other_updates:
                    response_payload = _serialize_user_response(stored_user, current_user)
                    response_payload["warning"] = (
                        "The phone number was not changed because another account already uses it. "
                        "All other profile information remains unchanged."
                    )
                    return response_payload
                update_data = UserUpdate(**other_updates)
            else:
                # Persist the canonical phone format only when it is genuinely new.
                update_data.phone = requested_phone

    updated_user = await UserService.update_user(user_id, update_data)
    if not updated_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )
    
    response_payload = _serialize_user_response(updated_user, current_user)
    if phone_update_skipped:
        response_payload["warning"] = (
            "Your other profile details were saved, but the phone number was not changed "
            "because another account already uses it."
        )
    return response_payload

@router.post("/me/change-password")
async def change_password(
    request: ChangePasswordRequest,
    current_user: dict = Depends(get_current_user)
):
    """
    Change user's password.
    
    - **currentPassword**: Current password
    - **newPassword**: New password (must meet strength requirements)
    """
    user_id = str(current_user["_id"])
    
    success = await UserService.change_password(
        user_id,
        request.currentPassword,
        request.newPassword
    )
    
    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect"
        )
    
    return {
        "success": True,
        "message": "Password changed successfully"
    }

@router.post("/me/avatar")
async def upload_avatar(
    # avatar: UploadFile = File(...),  # Would handle file upload
    current_user: dict = Depends(get_current_user)
):
    """
    Upload user avatar.
    
    Currently returns a placeholder. In production, this would handle
    file upload to S3/Cloudinary and return the URL.
    """
    # TODO: Implement file upload
    # For now, return a placeholder
    return {
        "success": True,
        "data": {
            "avatarUrl": "https://storage.agriconnect.ai/avatars/default.jpg"
        },
        "message": "Avatar upload functionality will be implemented with S3 integration"
    }

# Address Management
@router.get("/me/addresses", response_model=List[AddressResponse])
async def get_my_addresses(current_user: dict = Depends(get_current_user)):
    """Get all addresses for the current user."""
    user_id = str(current_user["_id"])
    addresses = await UserService.get_addresses(user_id)
    
    # Convert ObjectId to string for response
    for address in addresses:
        address["id"] = str(address["_id"])
        address["user_id"] = str(address["userId"])
        address["created_at"] = address["createdAt"]
        address["updated_at"] = address["updatedAt"]
    
    return addresses

@router.post("/me/addresses", response_model=AddressResponse, status_code=status.HTTP_201_CREATED)
async def create_address(
    address_data: AddressCreate,
    current_user: dict = Depends(get_current_user)
):
    """
    Create a new address for the current user.
    
    - **addressLine1**: Street address
    - **addressLine2**: Apartment, suite, etc. (optional)
    - **city**: City name
    - **state**: State name
    - **zipCode**: Postal code
    - **country**: Country name (default: India)
    - **addressType**: home, work, farm, warehouse, other
    - **isDefault**: Set as default address
    - **location**: GeoJSON point {type: "Point", coordinates: [lng, lat]}
    """
    user_id = str(current_user["_id"])
    
    # Validate supplied GeoJSON shape, then geocode whenever coordinates
    # are absent or are the legacy (0, 0) placeholder.
    if address_data.location and (
        not isinstance(address_data.location, dict)
        or address_data.location.get("type") != "Point"
        or not address_data.location.get("coordinates")
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid location format. Must be GeoJSON Point"
        )
    if not _has_valid_address_coordinates(address_data.location):
        address_data.location = await _geocode_address_data(address_data)
    
    try:
        address = await UserService.create_address(user_id, address_data)
    except Exception as e:
        logger.error(f"Failed to create address for user {user_id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )
    if not address:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create address"
        )
    
    address["id"] = str(address["_id"])
    address["user_id"] = str(address["userId"])
    address["created_at"] = address["createdAt"]
    address["updated_at"] = address["updatedAt"]
    
    return address

@router.put("/me/addresses/{address_id}", response_model=AddressResponse)
async def update_address(
    address_id: str,
    address_data: AddressUpdate,
    current_user: dict = Depends(get_current_user)
):
    """
    Update an existing address.
    """
    user_id = str(current_user["_id"])
    
    if not _has_valid_address_coordinates(address_data.location):
        address_data.location = await _geocode_address_data(address_data)
    
    address = await UserService.update_address(user_id, address_id, address_data)
    if not address:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Address not found"
        )
    
    address["id"] = str(address["_id"])
    address["user_id"] = str(address["userId"])
    address["created_at"] = address["createdAt"]
    address["updated_at"] = address["updatedAt"]
    
    return address

@router.delete("/me/addresses/{address_id}")
async def delete_address(
    address_id: str,
    current_user: dict = Depends(get_current_user)
):
    """
    Delete an address.
    """
    user_id = str(current_user["_id"])
    
    success = await UserService.delete_address(user_id, address_id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Address not found"
        )
    
    return {
        "success": True,
        "message": "Address deleted successfully"
    }

@router.put("/me/addresses/{address_id}/default")
async def set_default_address(
    address_id: str,
    current_user: dict = Depends(get_current_user)
):
    """
    Set an address as default.
    """
    user_id = str(current_user["_id"])
    
    success = await UserService.set_default_address(user_id, address_id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Address not found"
        )
    
    return {
        "success": True,
        "message": "Default address updated successfully"
    }

@router.put("/me/addresses/{address_id}/permanent")
async def set_permanent_address(
    address_id: str,
    current_user: dict = Depends(get_current_user)
):
    """
    Set an address as the permanent address.
    """
    user_id = str(current_user["_id"])
    
    success = await UserService.set_permanent_address(user_id, address_id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Address not found"
        )
    
    return {
        "success": True,
        "message": "Permanent address updated successfully"
    }

# Admin endpoints
@router.get("/", response_model=List[UserResponse])
async def get_users(
    skip: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    role: Optional[str] = None,
    search: Optional[str] = None,
    current_user: dict = Depends(get_current_user)
):
    """
    Get users (Admin only).
    
    - **skip**: Number of users to skip (pagination)
    - **limit**: Number of users to return
    - **role**: Filter by role (customer, farmer, delivery, warehouse, admin)
    - **search**: Search by name, email, or phone
    """
    # Check if admin
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can access this endpoint"
        )
    
    if search:
        users = await UserService.search_users(search, skip, limit)
    elif role:
        users = await UserService.get_users_by_role(role, skip, limit)
    else:
        users = await user_repository.get_active_users(skip, limit)

    from app.api.v1.auth import _build_user_response
    return [_build_user_response(user) for user in users]

@router.get("/{user_id}", response_model=UserProfileResponse)
async def get_user_profile(
    user_id: str,
    current_user: dict = Depends(get_current_user)
):
    """
    Get user profile by ID (Admin only).
    """
    # Check if admin or viewing own profile
    if current_user.get("role") != "admin" and str(current_user["_id"]) != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only view your own profile"
        )
    
    profile = await UserService.get_user_profile(user_id)
    if not profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )
    
    return profile

@router.put("/{user_id}/suspend")
async def suspend_user(
    user_id: str,
    reason: str = Query(..., description="Reason for suspension"),
    current_user: dict = Depends(get_current_user)
):
    """
    Suspend a user account (Admin only).
    """
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can suspend users"
        )
    
    success = await UserService.suspend_user(user_id, reason)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )
    
    return {
        "success": True,
        "message": "User suspended successfully"
    }

@router.put("/{user_id}/activate")
async def activate_user(
    user_id: str,
    current_user: dict = Depends(get_current_user)
):
    """
    Activate a suspended user account (Admin only).
    """
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can activate users"
        )
    
    success = await UserService.activate_user(user_id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )
    
    return {
        "success": True,
        "message": "User activated successfully"
    }

@router.delete("/{user_id}")
async def delete_user(
    user_id: str,
    current_user: dict = Depends(get_current_user)
):
    """
    Delete a user account (Admin only).
    """
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can delete users"
        )
    
    success = await UserService.delete_user(user_id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )
    
    return {
        "success": True,
        "message": "User deleted successfully"
    }
