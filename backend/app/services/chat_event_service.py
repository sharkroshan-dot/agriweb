"""Publish notification events into the correct AgriConnect business conversation.

The notification centre remains the source for notification inbox actions/read state.
This module mirrors the human-readable event into the relevant contextual chat so
order, delivery, product, support and payment updates are not lost in generic chats.
"""
import hashlib
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from bson import ObjectId

from app.repositories.chat_repository import chat_repository, chat_message_repository
from app.repositories.user_repository import user_repository

logger = logging.getLogger(__name__)

OFFICIAL_STAFF_ROLES = {"admin", "super_admin", "operations", "finance", "finance_admin"}


def _id(value: Any) -> str:
    return str(value) if value is not None else ""


def _user_name(user: Optional[dict], fallback: str) -> str:
    if not user:
        return fallback
    first = user.get("firstName") or user.get("first_name") or ""
    last = user.get("lastName") or user.get("last_name") or ""
    return f"{first} {last}".strip() or fallback


async def ensure_official_conversation(user_id: str) -> Optional[str]:
    """Create the user's private AgriConnect Official thread if it does not exist."""
    user = await user_repository.get_by_id(str(user_id))
    if not user:
        return None
    conv_id = f"official-{user_id}"
    now = datetime.utcnow()
    official_participant = {
        "id": "agriconnect-official",
        "name": "AgriConnect Official",
        "role": "official",
    }
    existing = await chat_repository.get_conversation(conv_id)
    if existing:
        participants = existing.get("participants") or []
        if not any(str(p.get("id")) == "agriconnect-official" for p in participants):
            participants.append(official_participant)
        if not any(str(p.get("id")) == str(user_id) for p in participants):
            participants.append({
                "id": str(user_id),
                "name": _user_name(user, "Account"),
                "role": str(user.get("role") or "user"),
            })
        existing.update({
            "participants": participants,
            "conversation_type": "official",
            "subject": "AgriConnect Official",
            "status": existing.get("status") or "active",
        })
        await chat_repository.upsert_conversation(existing)
        return conv_id

    await chat_repository.upsert_conversation({
        "id": conv_id,
        "conversation_type": "official",
        "participants": [
            {
                "id": str(user_id),
                "name": _user_name(user, "Account"),
                "role": str(user.get("role") or "user"),
            },
            official_participant,
        ],
        "subject": "AgriConnect Official",
        "status": "active",
        "last_message": None,
        "unread_count": 0,
        "created_at": now,
        "updated_at": now,
    })
    return conv_id


async def ensure_support_conversation(user_id: str) -> Optional[str]:
    """Create the user's private support case inbox if it does not exist."""
    user = await user_repository.get_by_id(str(user_id))
    if not user:
        return None
    conv_id = f"support-{user_id}"
    now = datetime.utcnow()
    existing = await chat_repository.get_conversation(conv_id)
    participants = (existing or {}).get("participants") or []
    required = [
        {
            "id": str(user_id),
            "name": _user_name(user, "Account"),
            "role": str(user.get("role") or "user"),
        },
        {"id": "support", "name": "AgriConnect Support", "role": "support"},
    ]
    for participant in required:
        if not any(str(p.get("id")) == participant["id"] for p in participants):
            participants.append(participant)
    if existing:
        existing.update({
            "participants": participants,
            "conversation_type": "support",
            "subject": existing.get("subject") or "AgriConnect Support",
            "status": existing.get("status") or "active",
        })
        await chat_repository.upsert_conversation(existing)
    else:
        await chat_repository.upsert_conversation({
            "id": conv_id,
            "conversation_type": "support",
            "participants": participants,
            "subject": "AgriConnect Support",
            "status": "active",
            "last_message": None,
            "unread_count": 0,
            "created_at": now,
            "updated_at": now,
        })
    return conv_id


async def _ensure_order_conversation(order_id: str, delivery: bool = False) -> Optional[str]:
    """Create one canonical conversation for an order and all delivery activity.

    The former order-chat and delivery-chat identifiers represented the same
    order but split the customer's history into two inbox rows. Keep order-chat
    as the single thread and migrate legacy delivery messages and participants.
    """
    from app.repositories.order_repository import order_repository

    try:
        order = None
        if ObjectId.is_valid(str(order_id)):
            order = await order_repository.get_by_id(str(order_id))
        if not order:
            order = await order_repository.get_by_order_number(str(order_id))
    except Exception:
        order = None
    if not order:
        return None

    canonical_order_id = _id(order.get("_id") or order.get("id") or order_id)
    if not canonical_order_id:
        return None

    canonical_id = f"order-chat-{canonical_order_id}"
    legacy_delivery_id = f"delivery-chat-{canonical_order_id}"
    now = datetime.utcnow()

    existing = await chat_repository.get_conversation(canonical_id)
    legacy_delivery = await chat_repository.get_conversation(legacy_delivery_id)

    participants = []
    async def add_user(user_id: Any, name: str, role: str) -> None:
        uid = _id(user_id)
        if not uid:
            return
        user = await user_repository.get_by_id(uid)
        participants.append({
            "id": uid,
            "name": name or _user_name(user, role.replace("_", " ").title()),
            "role": role,
        })

    await add_user(order.get("customerId"), order.get("customerName") or "Customer", "customer")
    await add_user(order.get("farmerId"), order.get("farmerName") or "Farmer", "farmer")
    await add_user(order.get("businessUserId"), order.get("businessName") or "Business Buyer", "business")

    partner_id = order.get("deliveryPartnerId")
    if partner_id:
        partner_user_id = _id(partner_id)
        partner_name = order.get("deliveryPartnerName") or "Delivery Partner"
        try:
            from app.repositories.delivery_repository import delivery_repository
            profile = await delivery_repository.get_by_id(_id(partner_id))
            if profile:
                partner_user_id = _id(profile.get("userId") or partner_id)
                linked_user = await user_repository.get_by_id(partner_user_id)
                partner_name = _user_name(linked_user, partner_name)
        except Exception:
            logger.debug("Delivery partner participant lookup skipped", exc_info=True)
        await add_user(partner_user_id, partner_name, "delivery")

    # Add every currently assigned warehouse and hub manager to the same
    # order conversation so issue updates and operational messages stay visible
    # to the people responsible for source, destination and local-hub handling.
    for field in (
        "warehouseId", "assignedWarehouseId", "sourceWarehouseId",
        "destinationWarehouseId", "currentWarehouseId", "localHubId",
        "assignedHubId", "sourceHubId", "destinationHubId",
    ):
        if order.get(field):
            await _add_warehouse_manager(participants, order.get(field))
    await add_user(
        order.get("warehouseManagerId"),
        order.get("warehouseName") or "Warehouse",
        "warehouse",
    )

    # Preserve participants from both former threads and merge current roles.
    merged_participants = []
    for source in (existing or {}, legacy_delivery or {}):
        for participant in source.get("participants") or []:
            pid = _id(participant.get("id"))
            if pid and not any(_id(item.get("id")) == pid for item in merged_participants):
                merged_participants.append(dict(participant))
    for participant in participants:
        pid = _id(participant.get("id"))
        if pid and not any(_id(item.get("id")) == pid for item in merged_participants):
            merged_participants.append(participant)

    order_number = order.get("orderNumber") or order_id
    desired_subject = f"Order #{order_number}"
    subject = str((existing or {}).get("subject") or "").strip()
    if not subject or subject.lower() in {"chat", "general", "delivery conversation"} or subject.lower().startswith("delivery"):
        subject = desired_subject

    def timestamp_rank(value: Any) -> float:
        if isinstance(value, datetime):
            try:
                return value.timestamp()
            except (OverflowError, OSError, ValueError):
                return 0
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is not None:
                    parsed = parsed.replace(tzinfo=None)
                return parsed.timestamp()
            except (TypeError, ValueError, OverflowError, OSError):
                return 0
        return 0

    # Read markers are per user. Retain the newest marker from either thread.
    last_read_by = {}
    for source in (existing or {}, legacy_delivery or {}):
        for reader_id, read_at in (source.get("last_read_by") or {}).items():
            current = last_read_by.get(reader_id)
            if current is None or timestamp_rank(read_at) > timestamp_rank(current):
                last_read_by[reader_id] = read_at

    # Keep the latest last-message preview from either thread.
    last_message = None
    for source in (existing or {}, legacy_delivery or {}):
        candidate = source.get("last_message")
        if not isinstance(candidate, dict):
            continue
        candidate_time = candidate.get("created_at")
        current_time = (last_message or {}).get("created_at")
        if last_message is None or timestamp_rank(candidate_time) > timestamp_rank(current_time):
            last_message = dict(candidate)

    created_at_values = [
        value for value in (
            (existing or {}).get("created_at"),
            (legacy_delivery or {}).get("created_at"),
        ) if isinstance(value, datetime)
    ]
    created_at = min(created_at_values) if created_at_values else now
    legacy_ids = set((existing or {}).get("legacy_conversation_ids") or [])
    legacy_ids.add(legacy_delivery_id)

    canonical_conversation = {
        **(existing or {}),
        "id": canonical_id,
        "conversation_type": "order",
        "participants": merged_participants,
        "subject": subject,
        "order_id": canonical_order_id,
        "order_number": order_number,
        "last_message": last_message,
        "last_read_by": last_read_by,
        "legacy_conversation_ids": sorted(legacy_ids),
        "status": (
            "archived"
            if (existing or {}).get("status") == "archived" or (legacy_delivery or {}).get("status") == "archived"
            else (existing or {}).get("status") or (legacy_delivery or {}).get("status") or "active"
        ),
        "archived_at": (existing or {}).get("archived_at") or (legacy_delivery or {}).get("archived_at"),
        "archive_at": (existing or {}).get("archive_at") or (legacy_delivery or {}).get("archive_at"),
        "archive_reason": (existing or {}).get("archive_reason") or (legacy_delivery or {}).get("archive_reason"),
        "completed_at": (existing or {}).get("completed_at") or (legacy_delivery or {}).get("completed_at"),
        "retention_days": (existing or {}).get("retention_days") or (legacy_delivery or {}).get("retention_days"),
        "read_only": bool((existing or {}).get("read_only") or (legacy_delivery or {}).get("read_only")),
        "created_at": created_at,
        "updated_at": now,
    }
    fields_to_compare = (
        "conversation_type", "participants", "subject", "order_id",
        "order_number", "last_message", "last_read_by",
        "legacy_conversation_ids", "status", "archived_at", "archive_at",
        "archive_reason", "completed_at", "retention_days", "read_only",
        "created_at",
    )
    has_canonical_changes = not existing or any(
        existing.get(field) != canonical_conversation.get(field)
        for field in fields_to_compare
    )
    if has_canonical_changes:
        await chat_repository.upsert_conversation(canonical_conversation)

    legacy_needs_migration = bool(
        legacy_delivery and legacy_delivery.get("merged_into") != canonical_id
    )
    if legacy_needs_migration:
        # Preserve all text, attachments, locations, notification cards, read
        # receipts and action state while moving old delivery messages.
        await chat_message_repository.collection.update_many(
            {"conversation_id": legacy_delivery_id},
            {"$set": {"conversation_id": canonical_id}},
        )
        legacy_delivery["merged_into"] = canonical_id
        legacy_delivery["merged_at"] = now
        await chat_repository.upsert_conversation(legacy_delivery)

    return canonical_id


def _refs(value: Any) -> list:
    value_id = _id(value)
    if not value_id:
        return []
    values = [value_id]
    if ObjectId.is_valid(value_id):
        values.append(ObjectId(value_id))
    return values


async def _add_user_participant(participants: list, user_id: Any, name: str, role: str) -> None:
    uid = _id(user_id)
    if not uid or uid in {"support", "agriconnect-official", "agriconnect-system"}:
        return
    if any(str(item.get("id")) == uid for item in participants):
        return
    user = await user_repository.get_by_id(uid)
    participants.append({
        "id": uid,
        "name": name or _user_name(user, role.replace("_", " ").title()),
        "role": role,
    })


async def _add_warehouse_manager(participants: list, warehouse_id: Any) -> Optional[dict]:
    from app.repositories.base_repository import BaseRepository

    refs = _refs(warehouse_id)
    if not refs:
        return None
    warehouse = await BaseRepository("warehouses").find_one({
        "_id": refs[1] if len(refs) > 1 else refs[0],
        "deletedAt": None,
    })
    if not warehouse:
        warehouse = await BaseRepository("warehouses").find_one({
            "_id": refs[0],
            "deletedAt": None,
        })
    if not warehouse:
        return None
    manager_id = warehouse.get("managerId") or warehouse.get("userId") or warehouse.get("ownerId")
    await _add_user_participant(
        participants,
        manager_id,
        warehouse.get("name") or "Warehouse",
        "local_hub" if warehouse.get("facilityType") == "local_hub" else "warehouse",
    )
    return warehouse


async def _add_delivery_profile_participant(participants: list, profile_id: Any) -> None:
    from app.repositories.delivery_repository import delivery_repository

    pid = _id(profile_id)
    if not pid:
        return
    profile = await delivery_repository.get_by_id(pid)
    user_id = _id((profile or {}).get("userId") or pid)
    user = await user_repository.get_by_id(user_id)
    await _add_user_participant(
        participants,
        user_id,
        _user_name(user, (profile or {}).get("name") or "Delivery Partner"),
        "delivery",
    )


async def _ensure_incoming_stock_conversation(incoming_id: str) -> Optional[str]:
    """Build an incoming-stock conversation from its persisted receiving record."""
    from app.repositories.incoming_stock_repository import incoming_stock_repository
    from app.repositories.warehouse_collection_repository import warehouse_collection_repository
    from app.repositories.warehouse_pickup_route_repository import warehouse_pickup_route_repository

    incoming = await incoming_stock_repository.get_by_id(str(incoming_id))
    if not incoming:
        return None

    participants: list = []
    warehouse = await _add_warehouse_manager(participants, incoming.get("warehouseId"))
    await _add_user_participant(
        participants,
        incoming.get("farmerId"),
        incoming.get("farmerName") or "Farmer",
        "farmer",
    )

    collection = None
    collection_id = _id(incoming.get("collectionId"))
    if collection_id:
        collection = await warehouse_collection_repository.get_by_id(collection_id)
    if collection:
        await _add_user_participant(
            participants,
            collection.get("farmerId"),
            collection.get("farmerName") or "Farmer",
            "farmer",
        )
        await _add_delivery_profile_participant(
            participants,
            collection.get("collectionTeamId"),
        )

    route_id = _id(incoming.get("pickupRouteId") or (collection or {}).get("pickupRouteId"))
    if route_id:
        route = await warehouse_pickup_route_repository.get_by_id(route_id)
        if route:
            await _add_delivery_profile_participant(
                participants,
                route.get("deliveryPartnerId") or route.get("assignedPartnerId"),
            )
            for stop in route.get("stops") or []:
                if isinstance(stop, dict):
                    await _add_user_participant(
                        participants,
                        stop.get("farmerId") or stop.get("userId"),
                        stop.get("farmerName") or stop.get("name") or "Farmer",
                        "farmer",
                    )

    order_id = _id(incoming.get("orderId") or (collection or {}).get("orderId"))
    if order_id:
        try:
            from app.repositories.order_repository import order_repository
            order = await order_repository.get_by_id(order_id)
            if order:
                await _add_user_participant(
                    participants,
                    order.get("customerId"),
                    order.get("customerName") or "Customer",
                    "customer",
                )
                await _add_user_participant(
                    participants,
                    order.get("farmerId"),
                    order.get("farmerName") or "Farmer",
                    "farmer",
                )
        except Exception:
            logger.debug("Incoming stock linked order lookup skipped", exc_info=True)

    if not participants:
        return None

    incoming_ref = _id(incoming.get("_id") or incoming_id)
    product_name = str(incoming.get("productName") or "").strip()
    if not product_name and incoming.get("productId"):
        try:
            from app.repositories.product_repository import product_repository
            product = await product_repository.get_by_id(_id(incoming.get("productId")))
            product_name = str((product or {}).get("name") or "").strip()
        except Exception:
            logger.debug("Incoming stock product name lookup skipped", exc_info=True)

    incoming_number = incoming.get("incomingNumber") or incoming.get("referenceNumber") or incoming_ref[-8:]
    subject = f"Incoming Stock {incoming_number}"
    if product_name:
        subject += f" · {product_name}"
    conv_id = f"incoming-stock-chat-{incoming_ref}"
    now = datetime.utcnow()
    existing = await chat_repository.get_conversation(conv_id)
    if existing:
        existing.update({
            "participants": participants,
            "conversation_type": "incoming_stock",
            "incoming_stock_id": incoming_ref,
            "warehouse_id": _id(incoming.get("warehouseId")),
            "farmer_id": _id(incoming.get("farmerId")),
            "order_id": order_id or None,
            "pickup_route_id": route_id or None,
            "subject": subject,
            "status": existing.get("status") or "active",
        })
        await chat_repository.upsert_conversation(existing)
    else:
        await chat_repository.upsert_conversation({
            "id": conv_id,
            "conversation_type": "incoming_stock",
            "participants": participants,
            "incoming_stock_id": incoming_ref,
            "warehouse_id": _id(incoming.get("warehouseId")),
            "farmer_id": _id(incoming.get("farmerId")),
            "order_id": order_id or None,
            "pickup_route_id": route_id or None,
            "subject": subject,
            "status": "active",
            "last_message": None,
            "unread_count": 0,
            "created_at": now,
            "updated_at": now,
        })
    return conv_id


async def _ensure_pickup_route_conversation(route_id: str) -> Optional[str]:
    """Build the real farm-collection trip conversation from its pickup route."""
    from app.repositories.base_repository import BaseRepository

    refs = _refs(route_id)
    if not refs:
        return None
    routes = BaseRepository("warehouse_pickup_routes")
    route = await routes.find_one({"_id": refs[-1], "deletedAt": None})
    if not route:
        route = await routes.find_one({"id": route_id, "deletedAt": None})
    if not route:
        return None

    participants: list = []
    warehouse = await _add_warehouse_manager(participants, route.get("warehouseId"))
    await _add_delivery_profile_participant(
        participants,
        route.get("deliveryPartnerId") or route.get("assignedPartnerId"),
    )

    collection_repo = BaseRepository("warehouse_collections")
    collection_refs = _refs(route.get("_id") or route_id)
    collection_jobs = await collection_repo.find_many({
        "pickupRouteId": {"$in": collection_refs},
        "deletedAt": None,
    }, limit=500)
    for job in collection_jobs or []:
        await _add_user_participant(
            participants,
            job.get("farmerId"),
            job.get("farmerName") or "Farmer",
            "farmer",
        )
        await _add_delivery_profile_participant(
            participants,
            job.get("collectionTeamId"),
        )
        if job.get("orderId"):
            try:
                from app.repositories.order_repository import order_repository
                order = await order_repository.get_by_id(_id(job.get("orderId")))
                if order:
                    await _add_user_participant(participants, order.get("customerId"), order.get("customerName") or "Customer", "customer")
                    await _add_user_participant(participants, order.get("farmerId"), order.get("farmerName") or "Farmer", "farmer")
            except Exception:
                logger.debug("Pickup route linked order lookup skipped", exc_info=True)

    for stop in route.get("stops") or []:
        if isinstance(stop, dict):
            await _add_user_participant(
                participants,
                stop.get("farmerId") or stop.get("userId"),
                stop.get("farmerName") or stop.get("name") or "Farmer",
                "farmer",
            )

    if not participants:
        return None

    conv_id = f"pickup-route-chat-{_id(route.get('_id') or route_id)}"
    route_number = route.get("routeNumber") or route.get("displayId") or _id(route.get("_id") or route_id)[-8:]
    subject = f"Farm Collection Route {route_number}"
    now = datetime.utcnow()
    existing = await chat_repository.get_conversation(conv_id)
    if existing:
        existing.update({
            "participants": participants,
            "conversation_type": "pickup_route",
            "route_id": _id(route.get("_id") or route_id),
            "warehouse_id": _id(route.get("warehouseId")),
            "subject": subject,
            "status": existing.get("status") or "active",
        })
        await chat_repository.upsert_conversation(existing)
    else:
        await chat_repository.upsert_conversation({
            "id": conv_id,
            "conversation_type": "pickup_route",
            "participants": participants,
            "route_id": _id(route.get("_id") or route_id),
            "warehouse_id": _id(route.get("warehouseId")),
            "subject": subject,
            "status": "active",
            "last_message": None,
            "unread_count": 0,
            "created_at": now,
            "updated_at": now,
        })
    return conv_id


async def _ensure_facility_conversation(facility_id: str) -> Optional[str]:
    """Build one canonical Main Warehouse <-> its Local Hubs coordination thread.

    Both a warehouse manager and each child-hub manager resolve to the same
    parent-warehouse conversation, preventing duplicate parent/hub threads.
    """
    from app.repositories.base_repository import BaseRepository

    refs = _refs(facility_id)
    if not refs:
        return None
    warehouses = BaseRepository("warehouses")
    facility = await warehouses.find_one({"_id": refs[-1], "deletedAt": None})
    if not facility:
        facility = await warehouses.find_one({"_id": refs[0], "deletedAt": None})
    if not facility:
        return None

    # A Local Hub always resolves to its parent Main Warehouse as the thread key.
    if str(facility.get("facilityType") or "").lower() == "local_hub" and facility.get("parentWarehouseId"):
        parent_refs = _refs(facility.get("parentWarehouseId"))
        parent = await warehouses.find_one({"_id": parent_refs[-1], "deletedAt": None}) if parent_refs else None
        if parent:
            facility = parent

    facility_ref = _id(facility.get("_id") or facility_id)
    facility_refs = _refs(facility.get("_id") or facility_id)
    participants: list = []
    await _add_warehouse_manager(participants, facility.get("_id") or facility_id)

    child_hubs = await warehouses.find_many({
        "parentWarehouseId": {"$in": facility_refs},
        "facilityType": "local_hub",
        "deletedAt": None,
    }, limit=200)
    for hub in child_hubs or []:
        await _add_warehouse_manager(participants, hub.get("_id"))

    if len(participants) < 2:
        # There is no distinct Main Warehouse/Local Hub counterpart to coordinate.
        return None

    hub_names = [str(hub.get("name") or "").strip() for hub in (child_hubs or []) if hub.get("name")]
    hub_summary = ", ".join(hub_names[:3])
    if len(hub_names) > 3:
        hub_summary += f" +{len(hub_names) - 3} more"
    subject = f"Main Warehouse Coordination — {facility.get('name') or facility_ref[-8:]}"
    if hub_summary:
        subject += f" · {hub_summary}"

    conv_id = f"facility-chat-{facility_ref}"
    now = datetime.utcnow()
    existing = await chat_repository.get_conversation(conv_id)
    if existing:
        existing.update({
            "participants": participants,
            "conversation_type": "facility",
            "facility_id": facility_ref,
            "facility_type": "warehouse",
            "child_hub_ids": [_id(hub.get("_id")) for hub in (child_hubs or []) if hub.get("_id")],
            "subject": subject,
            "status": existing.get("status") or "active",
        })
        await chat_repository.upsert_conversation(existing)
    else:
        await chat_repository.upsert_conversation({
            "id": conv_id,
            "conversation_type": "facility",
            "participants": participants,
            "facility_id": facility_ref,
            "facility_type": "warehouse",
            "child_hub_ids": [_id(hub.get("_id")) for hub in (child_hubs or []) if hub.get("_id")],
            "subject": subject,
            "status": "active",
            "last_message": None,
            "unread_count": 0,
            "created_at": now,
            "updated_at": now,
        })
    return conv_id


async def _ensure_transfer_conversation(transfer_id: str) -> Optional[str]:
    """Build a warehouse/local-hub transfer conversation from its real transfer record."""
    from app.repositories.base_repository import BaseRepository

    refs = _refs(transfer_id)
    if not refs:
        return None
    transfer = None
    source_collection = None
    # This is the canonical persisted collection used by warehouse and
    # local-hub transfer APIs.
    for collection_name in ("warehouse_order_transfers",):
        repository = BaseRepository(collection_name)
        transfer = await repository.find_one({"_id": refs[-1], "deletedAt": None})
        if not transfer:
            transfer = await repository.find_one({"id": transfer_id, "deletedAt": None})
        if transfer:
            source_collection = collection_name
            break
    if not transfer:
        return None

    participants: list = []
    warehouse_ids = []
    for key in (
        "sourceWarehouseId", "destinationWarehouseId", "fromWarehouseId",
        "toWarehouseId", "warehouseId", "hubId", "sourceHubId",
        "destinationHubId", "localHubId",
    ):
        value = transfer.get(key)
        if value and _id(value) not in warehouse_ids:
            warehouse_ids.append(_id(value))
            await _add_warehouse_manager(participants, value)

    order_id = _id(transfer.get("orderId") or transfer.get("order_id"))
    if order_id:
        try:
            from app.repositories.order_repository import order_repository
            order = await order_repository.get_by_id(order_id)
            if order:
                await _add_user_participant(participants, order.get("customerId"), order.get("customerName") or "Customer", "customer")
                await _add_user_participant(participants, order.get("farmerId"), order.get("farmerName") or "Farmer", "farmer")
                await _add_delivery_profile_participant(participants, order.get("deliveryPartnerId"))
        except Exception:
            logger.debug("Transfer linked order lookup skipped", exc_info=True)

    await _add_user_participant(participants, transfer.get("farmerId"), "Farmer", "farmer")
    # Transfer records persist both the delivery profile ID and the
    # linked account user ID. Resolve the real user for chat authorization.
    transfer_partner_user_id = (
        transfer.get("transferTeamUserId")
        or transfer.get("assignedPartnerUserId")
    )
    if transfer_partner_user_id:
        await _add_user_participant(
            participants,
            transfer_partner_user_id,
            transfer.get("transferTeamName") or transfer.get("assignedPartnerName") or "Delivery Partner",
            "delivery",
        )
    await _add_delivery_profile_participant(
        participants,
        transfer.get("transferTeamId")
        or transfer.get("assignedDeliveryPartnerId")
        or transfer.get("deliveryPartnerId")
        or transfer.get("assignedPartnerId")
        or transfer.get("pickupTeamId"),
    )
    for key in ("createdBy", "assignedBy", "dispatchedBy", "receivedBy", "requestedBy"):
        await _add_user_participant(participants, transfer.get(key), "Operations", "warehouse")

    if not participants:
        return None
    transfer_ref = _id(transfer.get("_id") or transfer_id)
    conv_id = f"transfer-chat-{transfer_ref}"
    transfer_number = transfer.get("transferNumber") or transfer.get("referenceNumber") or transfer_ref[-8:]
    subject = f"Transfer {transfer_number}"
    now = datetime.utcnow()
    existing = await chat_repository.get_conversation(conv_id)
    if existing:
        existing.update({
            "participants": participants,
            "conversation_type": "transfer",
            "transfer_id": transfer_ref,
            "transfer_collection": source_collection,
            "order_id": order_id or None,
            "subject": subject,
            "status": existing.get("status") or "active",
        })
        await chat_repository.upsert_conversation(existing)
    else:
        await chat_repository.upsert_conversation({
            "id": conv_id,
            "conversation_type": "transfer",
            "participants": participants,
            "transfer_id": transfer_ref,
            "transfer_collection": source_collection,
            "order_id": order_id or None,
            "subject": subject,
            "status": "active",
            "last_message": None,
            "unread_count": 0,
            "created_at": now,
            "updated_at": now,
        })
    return conv_id


async def _ensure_issue_conversation(
    issue_id: str,
    recipient_user_id: Optional[str] = None,
) -> Optional[str]:
    """Attach order-linked issue activity to the canonical order conversation.

    The official issue record remains the source of truth for issue status and
    resolution. Chat is only the shared communication timeline; it never
    replaces or deletes the issue record.
    """
    from app.repositories.base_repository import BaseRepository
    from app.repositories.order_repository import order_repository

    issue_repo = BaseRepository("official_order_issues")
    issue = None
    refs = _refs(issue_id)
    if refs:
        issue = await issue_repo.find_one({"_id": refs[-1]})
        if not issue:
            issue = await issue_repo.find_one({"_id": refs[0]})
    if not issue:
        issue = await issue_repo.find_one({"issue_number": issue_id})
    if not issue:
        return None

    issue_ref = _id(issue.get("_id") or issue_id)
    issue_chat_id = f"issue-chat-{issue_ref}"
    order_ref = _id(issue.get("order_id"))
    order = None
    if order_ref:
        try:
            order = await order_repository.get_by_id(order_ref)
            if not order:
                order = await order_repository.get_by_order_number(order_ref)
        except Exception:
            logger.exception("Could not resolve order for issue %s", issue_ref)

    # An issue without an order belongs to the reporter's private Support
    # conversation. Do not expose its old group thread to other recipients.
    if not order:
        reporter_id = _id(issue.get("reported_by"))
        requested_user_id = _id(recipient_user_id)
        if reporter_id and requested_user_id and reporter_id != requested_user_id:
            return None
        support_owner = reporter_id or requested_user_id
        if not support_owner:
            return None
        support_id = await ensure_support_conversation(support_owner)
        if not support_id:
            return None

        legacy_issue = await chat_repository.get_conversation(issue_chat_id)
        if legacy_issue and legacy_issue.get("merged_into") != support_id:
            support = await chat_repository.get_conversation(support_id) or {
                "id": support_id,
                "conversation_type": "support",
                "participants": [],
                "subject": "AgriConnect Support",
                "status": "active",
                "last_message": None,
                "last_read_by": {},
                "created_at": now if "now" in locals() else datetime.utcnow(),
                "updated_at": datetime.utcnow(),
            }
            await chat_message_repository.collection.update_many(
                {"conversation_id": issue_chat_id},
                {"$set": {
                    "conversation_id": support_id,
                    "source_issue_id": issue_ref,
                    "source_issue_number": str(issue.get("issue_number") or issue_ref[-8:]),
                }},
            )

            # Carry forward read markers and the most recent preview without
            # exposing the issue thread to other participants.
            def orphan_timestamp_rank(value: Any) -> float:
                if isinstance(value, datetime):
                    try:
                        return value.timestamp()
                    except (OverflowError, OSError, ValueError):
                        return 0
                if isinstance(value, str):
                    try:
                        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                        if parsed.tzinfo is not None:
                            parsed = parsed.replace(tzinfo=None)
                        return parsed.timestamp()
                    except (TypeError, ValueError, OverflowError, OSError):
                        return 0
                return 0

            merged_read_markers = dict(support.get("last_read_by") or {})
            for reader_id, read_at in (legacy_issue.get("last_read_by") or {}).items():
                current = merged_read_markers.get(reader_id)
                if current is None or orphan_timestamp_rank(read_at) > orphan_timestamp_rank(current):
                    merged_read_markers[reader_id] = read_at
            support["last_read_by"] = merged_read_markers

            legacy_preview = legacy_issue.get("last_message")
            support_preview = support.get("last_message")
            if isinstance(legacy_preview, dict):
                if (
                    not isinstance(support_preview, dict)
                    or orphan_timestamp_rank(legacy_preview.get("created_at"))
                    > orphan_timestamp_rank(support_preview.get("created_at"))
                ):
                    support["last_message"] = dict(legacy_preview)
            await chat_repository.upsert_conversation(support)

            legacy_issue["merged_into"] = support_id
            legacy_issue["merged_at"] = datetime.utcnow()
            legacy_issue["read_only"] = True
            legacy_issue["updated_at"] = datetime.utcnow()
            await chat_repository.upsert_conversation(legacy_issue)
        return support_id

    canonical_order_id = _id(order.get("_id") or order.get("id") or order_ref)
    canonical_id = await _ensure_order_conversation(canonical_order_id, delivery=False)
    if not canonical_id:
        return None

    issue_number = str(issue.get("issue_number") or issue_ref[-8:])
    now = datetime.utcnow()
    canonical = await chat_repository.get_conversation(canonical_id)
    if not canonical:
        logger.warning("Canonical order conversation %s is missing for issue %s", canonical_id, issue_ref)
        return None

    # Keep a lightweight pointer to the separately persisted issue record so
    # staff can audit multiple issues without creating multiple chat threads.
    linked_issue_ids = list(canonical.get("linked_issue_ids") or [])
    if issue_ref not in {str(value) for value in linked_issue_ids}:
        linked_issue_ids.append(issue_ref)
    linked_issues = list(canonical.get("linked_issues") or [])
    issue_summary = {
        "id": issue_ref,
        "number": issue_number,
        "category": str(issue.get("category") or issue.get("issue_type") or ""),
        "status": str(issue.get("status") or "open"),
        "proposed_date": issue.get("proposed_date"),
        "proposed_time_slot": issue.get("proposed_time_slot"),
        "customer_requested_date": issue.get("customer_requested_date"),
        "resolution_note": issue.get("resolution_note"),
        "created_at": issue.get("createdAt") or issue.get("created_at"),
        "updated_at": issue.get("updatedAt") or issue.get("updated_at"),
    }
    existing_summary_index = next(
        (index for index, item in enumerate(linked_issues)
         if str((item or {}).get("id") or "") == issue_ref),
        None,
    )
    if existing_summary_index is None:
        linked_issues.append(issue_summary)
    else:
        linked_issues[existing_summary_index] = {
            **(linked_issues[existing_summary_index] or {}),
            **issue_summary,
        }

    legacy_issue = await chat_repository.get_conversation(issue_chat_id)
    if legacy_issue and legacy_issue.get("merged_into") != canonical_id:
        # Re-home the old issue messages without rewriting their content,
        # attachments, sender, receipts, action responses or timestamps.
        await chat_message_repository.collection.update_many(
            {"conversation_id": issue_chat_id},
            {"$set": {
                "conversation_id": canonical_id,
                "source_issue_id": issue_ref,
                "source_issue_number": issue_number,
            }},
        )

        # Preserve per-user read markers and the latest preview when the old
        # issue thread contains newer activity than the order conversation.
        merged_read_markers = dict(canonical.get("last_read_by") or {})

        def marker_rank(value: Any) -> float:
            if isinstance(value, datetime):
                try:
                    return value.timestamp()
                except (OverflowError, OSError, ValueError):
                    return 0
            if isinstance(value, str):
                try:
                    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    if parsed.tzinfo is not None:
                        parsed = parsed.replace(tzinfo=None)
                    return parsed.timestamp()
                except (TypeError, ValueError, OverflowError, OSError):
                    return 0
            return 0
        for reader_id, read_at in (legacy_issue.get("last_read_by") or {}).items():
            current = merged_read_markers.get(reader_id)
            if current is None or marker_rank(read_at) > marker_rank(current):
                merged_read_markers[reader_id] = read_at
        canonical["last_read_by"] = merged_read_markers

        legacy_preview = legacy_issue.get("last_message")
        current_preview = canonical.get("last_message")
        if isinstance(legacy_preview, dict):
            legacy_time = marker_rank(legacy_preview.get("created_at"))
            current_time = marker_rank((current_preview or {}).get("created_at"))
            if current_preview is None or legacy_time > current_time:
                canonical["last_message"] = dict(legacy_preview)

        legacy_issue["merged_into"] = canonical_id
        legacy_issue["merged_at"] = now
        legacy_issue["read_only"] = True
        legacy_issue["updated_at"] = now
        await chat_repository.upsert_conversation(legacy_issue)

    canonical["linked_issue_ids"] = sorted({str(value) for value in linked_issue_ids})
    canonical["linked_issues"] = linked_issues
    await chat_repository.upsert_conversation(canonical)
    return canonical_id

async def _ensure_product_conversation(product_id: str) -> Optional[str]:
    from app.repositories.base_repository import BaseRepository

    try:
        product_oid = ObjectId(product_id)
        product = await BaseRepository("products").find_one({"_id": product_oid, "deletedAt": None})
    except Exception:
        product = await BaseRepository("products").find_one({"id": product_id, "deletedAt": None})
    if not product or not product.get("farmerId"):
        return None
    farmer_id = _id(product.get("farmerId"))
    farmer = await user_repository.get_by_id(farmer_id)
    conv_id = f"product-chat-{product_id}"
    existing = await chat_repository.get_conversation(conv_id)
    participant = {
        "id": farmer_id,
        "name": _user_name(farmer, "Farmer"),
        "role": "farmer",
    }
    now = datetime.utcnow()
    if existing:
        participants = existing.get("participants") or []
        if not any(str(p.get("id")) == farmer_id for p in participants):
            participants.append(participant)
        existing.update({
            "participants": participants,
            "conversation_type": "product",
            "product_id": product_id,
            "subject": product.get("name") or existing.get("subject") or "Product discussion",
        })
        await chat_repository.upsert_conversation(existing)
    else:
        await chat_repository.upsert_conversation({
            "id": conv_id,
            "conversation_type": "product",
            "participants": [participant],
            "product_id": product_id,
            "subject": product.get("name") or "Product discussion",
            "status": "active",
            "last_message": None,
            "unread_count": 0,
            "created_at": now,
            "updated_at": now,
        })
    return conv_id


_SAFE_NOTIFICATION_DETAIL_LABELS = {
    "orderNumber": "Order Number", "order_number": "Order Number",
    "orderDate": "Order Date", "order_date": "Order Date",
    "orderStatus": "Order Status", "order_status": "Order Status",
    "orderTotal": "Order Total", "totalAmount": "Order Total",
    "subtotal": "Subtotal", "status": "Status", "stage": "Workflow Stage",
    "productName": "Product", "product_name": "Product",
    "quantity": "Quantity", "totalQuantity": "Total Quantity", "unit": "Unit",
    "itemCount": "Item Count", "totalItems": "Total Items",
    "deliveryType": "Delivery Type", "delivery_type": "Delivery Type",
    "deliveryStatus": "Delivery Status", "delivery_status": "Delivery Status",
    "dispatchStatus": "Dispatch Status", "shipmentStatus": "Shipment Status",
    "pickupStatus": "Pickup Status", "pickupDate": "Pickup Date",
    "pickupTime": "Pickup Time", "handoverStatus": "Handover Status",
    "deliveryPartnerName": "Delivery Partner", "warehouseName": "Warehouse",
    "hubName": "Local Hub", "routeNumber": "Route", "tripNumber": "Trip",
    "transferNumber": "Transfer", "incomingNumber": "Incoming Stock",
    "scheduledDate": "Scheduled Date", "proposedDate": "Proposed Date",
    "proposed_date": "Proposed Date", "proposedTimeSlot": "Proposed Time",
    "proposed_time_slot": "Proposed Time", "timeSlot": "Time Slot",
    "issueNumber": "Issue Number", "issueType": "Issue Type",
    "expectedDate": "Expected Date", "expectedDeliveryDate": "Expected Delivery Date",
    "deliveryDate": "Delivery Date", "estimatedDelivery": "Estimated Delivery",
    "estimatedArrival": "Estimated Arrival", "estimatedArrivalTime": "Estimated Arrival Time",
    "deliveredAt": "Delivered At", "trackingStatus": "Tracking Status",
    "productStatus": "Product Status", "stockStatus": "Stock Status",
    "availableStock": "Available Stock", "availableQuantity": "Available Quantity",
    "reservedStock": "Reserved Stock", "receivedQuantity": "Received Quantity",
    "expectedQuantity": "Expected Quantity", "resolutionNote": "Resolution",
    "issueReason": "Issue Reason",
}


def _notification_details(data: Dict[str, Any]) -> Dict[str, str]:
    """Return a strict allowlist of useful, non-sensitive event details for chat cards."""
    details: Dict[str, str] = {}
    sources = [data]
    for key in ("details", "order", "payment", "delivery", "settlement"):
        nested = data.get(key)
        if isinstance(nested, dict):
            sources.append(nested)

    for source in sources:
        for key, label in _SAFE_NOTIFICATION_DETAIL_LABELS.items():
            value = source.get(key)
            if value is None or isinstance(value, (dict, list, tuple, set)):
                continue
            rendered = str(value).strip()
            if not rendered or rendered.lower() in {"none", "null", "unknown"}:
                continue
            details.setdefault(label, rendered[:240])

        items = next((
            source.get(key)
            for key in ("items", "orderItems", "order_items", "products")
            if isinstance(source.get(key), list)
        ), None)
        if isinstance(items, list) and "Items" not in details:
            summary = []
            for item in items[:5]:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("productName") or item.get("name") or "Product").strip()
                quantity = item.get("quantity")
                unit = str(item.get("unit") or item.get("unitName") or "").strip()
                line = name
                if quantity is not None:
                    line += f" × {quantity}{(' ' + unit) if unit else ''}"
                line_total = item.get("totalPrice")
                if line_total is None:
                    line_total = item.get("itemTotal")
                if line_total is None and item.get("unitPrice") is not None and quantity is not None:
                    try:
                        line_total = float(item["unitPrice"]) * float(quantity)
                    except (TypeError, ValueError):
                        line_total = None
                if line_total is not None:
                    try:
                        line += f" · ₹{float(line_total):,.2f}".rstrip("0").rstrip(".")
                    except (TypeError, ValueError):
                        pass
                summary.append(line[:160])
            if summary:
                details["Items"] = "; ".join(summary)[:480]
    return details


def _event_key(
    title: str,
    message: str,
    data: Dict[str, Any],
    conversation_id: str,
    notification_id: Optional[str] = None,
) -> str:
    # Every persisted notification has its own identity, even when two alerts
    # have identical text and refer to the same order/status.
    event_id = notification_id or data.get("eventId") or data.get("event_id") or data.get("workflowEventId")
    if event_id:
        source = str(event_id)
    else:
        stable = {
            key: data.get(key)
            for key in (
                "orderId", "orderNumber", "productId", "rfqId", "cooperativeId",
                "tripId", "transferId", "incomingId", "incomingStockId", "settlementId",
                "withdrawalId", "status", "stage", "type", "kind",
            )
            if data.get(key) is not None
        }
        source = json.dumps(
            {"title": title, "message": message, "context": stable},
            sort_keys=True,
            default=str,
        )
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    return f"notification-event:{conversation_id}:{digest}"


def _is_delivery_notification(
    notification_type: str,
    title: str,
    message: str,
    data: Dict[str, Any],
) -> bool:
    """Recognize delivery updates even when legacy producers use type=order."""
    event_kind = str(data.get("type") or data.get("kind") or "").lower()
    statuses = " ".join(
        str(data.get(key) or "")
        for key in (
            "status", "orderStatus", "order_status", "deliveryStatus",
            "delivery_status", "dispatchStatus", "shipmentStatus", "trackingStatus",
        )
    ).lower()
    searchable = " ".join((notification_type, event_kind, title, message, statuses)).lower()
    searchable = searchable.replace("_", " ").replace("-", " ")
    terms = (
        "delivery", "dispatch", "shipment", "shipped", "in transit",
        "out for delivery", "delivered", "pickup", "pick up", "handover",
        "hand over", "tracking", "courier", "estimated arrival",
    )
    return any(term in searchable for term in terms)


async def publish_notification_event(
    user_id: str,
    notification_type: str,
    title: str,
    message: str,
    data: Optional[Dict[str, Any]] = None,
    priority: str = "medium",
    notification_id: Optional[str] = None,
    created_at: Optional[datetime] = None,
    is_read: Optional[bool] = None,
    notification_status: Optional[str] = None,
    notify_admin: bool = True,
    order_id: Optional[str] = None,
) -> bool:
    """Mirror one persisted in-app alert into its business conversation.

    Payments and general platform notices live in the per-account Official
    thread. Order and delivery updates live in their order-specific threads.
    Notifications themselves remain in /notifications with their full actions.
    """
    data = data or {}
    kind = str(notification_type or "").lower()
    if kind == "chat" or data.get("conversationId") or data.get("conversation_id"):
        # Chat alerts already point at a saved chat message; mirroring them as
        # another notification card would create duplicates and recursive loops.
        return False

    event_created_at = created_at if isinstance(created_at, datetime) else None
    if event_created_at is None and isinstance(created_at, str):
        try:
            event_created_at = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            if event_created_at.tzinfo is not None:
                event_created_at = event_created_at.replace(tzinfo=None)
        except ValueError:
            event_created_at = None
    event_created_at = event_created_at or datetime.utcnow()
    source_notification_id = _id(notification_id) or None

    conversation_id: Optional[str]
    try:
        # The platform/admin team handles every payment, refund and settlement conversation.
        event_kind = str(data.get("type") or data.get("kind") or "").lower()
        payment_terms = (
            "payment", "payout", "settlement", "withdrawal", "refund",
            "remittance", "cash handover", "cash collection", "farmer withdrawal",
        )
        payment_event = (
            kind == "payment"
            or any(data.get(key) is not None for key in (
                "paymentId", "payment_id", "paymentStatus", "payment_status",
                "paymentMethod", "payment_method", "paymentIntentId", "transactionId",
                "settlementId", "settlement_id", "settlementStatus", "withdrawalId",
                "withdrawal_id", "withdrawalStatus", "payoutId", "payout_id",
                "cashSettlementId", "refundId", "refund_id", "refundStatus",
                "tripSettlementId", "trip_settlement_id", "amountPaid",
                "amountRequested", "requestedAmount", "approvedAmount", "refundAmount",
            ))
            or any(token in event_kind for token in payment_terms)
            or any(token in f"{title} {message}".lower() for token in payment_terms)
        )
        issue_record_id = (
            data.get("issueRecordId")
            or (data.get("targetId") if data.get("targetType") == "official_issue" else None)
        )
        nested_order_for_routing = data.get("order") if isinstance(data.get("order"), dict) else {}
        nested_details_for_routing = data.get("details") if isinstance(data.get("details"), dict) else {}
        order_reference_for_routing = (
            data.get("orderId") or data.get("order_id")
            or data.get("orderNumber") or data.get("order_number")
            or nested_order_for_routing.get("_id") or nested_order_for_routing.get("id")
            or nested_order_for_routing.get("orderNumber") or nested_order_for_routing.get("order_number")
            or nested_details_for_routing.get("orderId") or nested_details_for_routing.get("order_id")
            or nested_details_for_routing.get("orderNumber") or nested_details_for_routing.get("order_number")
        )
        if issue_record_id:
            conversation_id = await _ensure_issue_conversation(
                _id(issue_record_id), recipient_user_id=_id(user_id)
            )
        elif data.get("issueId") or data.get("issue_id"):
            conversation_id = (
                await _ensure_order_conversation(_id(order_reference_for_routing), delivery=False)
                if order_reference_for_routing
                else await ensure_support_conversation(user_id)
            )
            conversation_id = await ensure_support_conversation(user_id)
        elif payment_event:
            # Payment, refund, wallet, withdrawal, payout, COD and settlement
            # notifications contain recipient-specific financial information.
            # Keep every one in that account's private Official conversation,
            # even when the notification also carries an order or trip ID.
            conversation_id = await ensure_official_conversation(user_id)
        elif order_reference_for_routing:
            # Order-linked delivery, transfer, warehouse and fulfillment updates
            # must be visible in the same order timeline for every participant.
            conversation_id = await _ensure_order_conversation(
                _id(order_reference_for_routing),
                delivery=_is_delivery_notification(kind, title, message, data),
            )
        elif data.get("incomingId") or data.get("incoming_id") or data.get("incomingStockId") or data.get("incoming_stock_id"):
            incoming_id = _id(
                data.get("incomingId") or data.get("incoming_id")
                or data.get("incomingStockId") or data.get("incoming_stock_id")
            )
            conversation_id = await _ensure_incoming_stock_conversation(incoming_id)
        elif data.get("routeId") or data.get("route_id") or data.get("pickupRouteId") or data.get("pickup_route_id") or data.get("tripId") or data.get("trip_id"):
            route_id = _id(
                data.get("routeId") or data.get("route_id")
                or data.get("pickupRouteId") or data.get("pickup_route_id")
                or data.get("tripId") or data.get("trip_id")
            )
            conversation_id = await _ensure_pickup_route_conversation(route_id)
        elif data.get("transferId") or data.get("transfer_id") or data.get("warehouseTransferId") or data.get("hubTransferId"):
            transfer_id = _id(data.get("transferId") or data.get("transfer_id") or data.get("warehouseTransferId") or data.get("hubTransferId"))
            conversation_id = await _ensure_transfer_conversation(transfer_id)
        elif data.get("productId") or data.get("product_id"):
            product_id = _id(data.get("productId") or data.get("product_id"))
            product = None
            try:
                from app.repositories.product_repository import product_repository
                product = await product_repository.get_by_id(product_id)
            except Exception:
                logger.debug("Product recipient ownership lookup skipped", exc_info=True)
            product_owner_id = _id((product or {}).get("farmerId"))
            recipient = await user_repository.get_by_id(str(user_id))
            recipient_role = str((recipient or {}).get("role") or "").lower()
            if product_owner_id != str(user_id) and recipient_role not in OFFICIAL_STAFF_ROLES and recipient_role != "support":
                # A customer-facing product alert has no shared farmer thread.
                # Keep it visible in that customer's private Official inbox.
                conversation_id = await ensure_official_conversation(user_id)
            else:
                conversation_id = await _ensure_product_conversation(product_id)
        elif data.get("rfqId") or data.get("rfq_id"):
            candidate = f"rfq-chat-{_id(data.get('rfqId') or data.get('rfq_id'))}"
            if await chat_repository.get_conversation(candidate):
                conversation_id = candidate
        elif data.get("cooperativeId") or data.get("cooperative_id"):
            candidate = f"cooperative-chat-{_id(data.get('cooperativeId') or data.get('cooperative_id'))}"
            if await chat_repository.get_conversation(candidate):
                conversation_id = candidate
        elif data.get("facilityId") or data.get("facility_id") or data.get("warehouseId") or data.get("warehouse_id") or data.get("hubId") or data.get("hub_id"):
            facility_id = _id(
                data.get("facilityId") or data.get("facility_id")
                or data.get("warehouseId") or data.get("warehouse_id")
                or data.get("hubId") or data.get("hub_id")
            )
            conversation_id = await _ensure_facility_conversation(facility_id)
        else:
            # Announcements, rewards, security and other platform updates have
            # no transaction-specific thread; keep them in Official, not in a
            # miscellaneous generic conversation.
            conversation_id = await ensure_official_conversation(user_id)

        if not conversation_id:
            conversation_id = await ensure_official_conversation(user_id)
        if not conversation_id:
            return False

        # A backfill invoked from an already-authorized order conversation may
        # place an order-linked alert in that canonical order thread even when
        # the original alert also contains a transfer/route reference. Issue
        # records must independently resolve to the same order before sharing.
        if order_id and not (payment_event and not issue_record_id):
            forced_order_conversation = await _ensure_order_conversation(_id(order_id), delivery=False)
            if not forced_order_conversation:
                return False
            if issue_record_id and conversation_id != forced_order_conversation:
                return False
            conversation_id = forced_order_conversation

        shared_order_event = conversation_id.startswith("order-chat-") and not payment_event

        # Notification cards show useful operational details only. Never copy
        # recipient-specific dashboard links or arbitrary payloads into shared chats.
        category = (
            "payment" if payment_event
            else "delivery" if (
                conversation_id.startswith("delivery-chat-")
                or _is_delivery_notification(kind, title, message, data)
            )
            else "order" if conversation_id.startswith("order-chat-")
            else "incoming_stock" if conversation_id.startswith("incoming-stock-chat-")
            else "transfer" if conversation_id.startswith("transfer-chat-")
            else "operations" if conversation_id.startswith(("pickup-route-chat-", "facility-chat-"))
            else "product" if conversation_id.startswith("product-chat-")
            else "cooperative" if conversation_id.startswith("cooperative-chat-")
            else "support" if conversation_id.startswith("support-")
            else "official"
        )
        nested_order = data.get("order") if isinstance(data.get("order"), dict) else {}
        notification_card = {
            "title": title,
            "category": category,
            "priority": priority,
            "resourceId": (
                data.get("orderId") or data.get("order_id")
                or data.get("orderNumber") or data.get("order_number")
                or nested_order.get("_id") or nested_order.get("id")
                or data.get("productId") or data.get("product_id")
                or data.get("tripId") or data.get("trip_id")
                or data.get("incomingId") or data.get("incoming_id")
                or data.get("incomingStockId") or data.get("incoming_stock_id")
                or data.get("routeId") or data.get("route_id")
                or data.get("transferId") or data.get("transfer_id")
                or data.get("warehouseId") or data.get("warehouse_id")
                or data.get("hubId") or data.get("hub_id")
                or data.get("settlementId") or data.get("withdrawalId")
            ),
            "details": _notification_details(data),
            # Issue updates are shared order-chat events. Per-recipient
            # notification IDs/read states stay in the notification centre.
            "sourceNotificationId": None if issue_record_id or shared_order_event else source_notification_id,
            "originalCreatedAt": event_created_at,
            "wasReadInNotificationCentre": None if issue_record_id or shared_order_event else is_read,
            "sourceStatus": notification_status,
            "sourceType": kind,
        }
        shared_issue_event_id = (
            data.get("workflowEventId")
            or f"issue:{_id(issue_record_id)}:{title}:{message}"
        ) if issue_record_id else None
        shared_workflow_event_id = (
            data.get("workflowEventId") or data.get("eventId") or data.get("event_id")
        ) if shared_order_event else None
        event_key = _event_key(
            title,
            message,
            data,
            conversation_id,
            shared_issue_event_id or shared_workflow_event_id or (
                None if shared_order_event else source_notification_id
            ),
        )
        legacy_event_key = (
            _event_key(title, message, data, conversation_id)
            if source_notification_id and not issue_record_id and not shared_order_event
            else None
        )

        existing = await chat_message_repository.find_one({
            "conversation_id": conversation_id,
            "event_key": event_key,
        })
        if not existing and source_notification_id:
            # After order/delivery thread consolidation, the old notification
            # event key may still contain the former delivery-chat ID. Match
            # by the original persisted notification ID before inserting a new
            # event so migration/backfill retries cannot duplicate the alert.
            existing = await chat_message_repository.find_one({
                "conversation_id": conversation_id,
                "notification.sourceNotificationId": source_notification_id,
            })
        if existing:
            existing_id = existing.get("_id")
            if existing_id is not None:
                update_fields = {
                    "content": message or title,
                    "message_type": "notification_event",
                    "event_key": event_key,
                    "conversation_id": conversation_id,
                }
                # A single order issue transition is mirrored once for all
                # authorized participants. Do not overwrite the shared event
                # with another recipient's private notification metadata.
                if not issue_record_id or shared_order_event:
                    update_fields["notification"] = notification_card
                if not issue_record_id and not shared_order_event:
                    update_fields["created_at"] = event_created_at
                await chat_message_repository.collection.update_one(
                    {"_id": existing_id},
                    {"$set": update_fields},
                )
            return True

        # Adopt earlier live-only events and upgrade them to the full safe card.
        if legacy_event_key:
            legacy = await chat_message_repository.find_one({
                "conversation_id": conversation_id,
                "event_key": legacy_event_key,
            })
            if legacy:
                legacy_id = legacy.get("_id")
                if legacy_id is not None:
                    await chat_message_repository.collection.update_one(
                        {"_id": legacy_id},
                        {"$set": {
                            "event_key": event_key,
                            "created_at": event_created_at,
                            "content": message or title,
                            "message_type": "notification_event",
                            "notification": notification_card,
                        }},
                    )
                await chat_repository.update_last_message(conversation_id, {
                    "content": message or title,
                    "sender_name": legacy.get("sender_name") or "AgriConnect Updates",
                    "sender_role": "official",
                    "message_type": "notification_event",
                    "created_at": event_created_at,
                })
                return True

        saved = await chat_message_repository.upsert_notification_event({
            "conversation_id": conversation_id,
            "sender_id": "agriconnect-system",
            "sender_name": "AgriConnect Official" if category in {"payment", "official"} else "AgriConnect Updates",
            "sender_role": "official",
            "content": message or title,
            "message_type": "notification_event",
            "notification": notification_card,
            "event_key": event_key,
            "created_at": event_created_at,
        })
        if not saved:
            return False
        await chat_repository.update_last_message(conversation_id, {
            "content": message or title,
            "sender_name": "AgriConnect Official" if category in {"payment", "official"} else "AgriConnect Updates",
            "sender_role": "official",
            "message_type": "notification_event",
            "created_at": event_created_at,
        })

        # Alert the authorized officials when a user-facing payment event arrives.
        # The alert points to that user's private Official conversation so staff
        # can respond in the same audited thread; it never exposes the account
        # to other customers or farmers.
        if payment_event and notify_admin:
            try:
                from app.schemas.notification import NotificationType, NotificationPriority
                from app.services.notification_service import NotificationService
                staff_by_id: Dict[str, dict] = {}
                # Legacy Finance/Finance Admin permissions are intentionally
                # limited to private Official threads. Only Admin can audit
                # an order-linked conversation, so notify only Admin there.
                staff_roles = (
                    OFFICIAL_STAFF_ROLES
                    if conversation_id.startswith("official-")
                    else {"admin"}
                )
                for staff_role in staff_roles:
                    staff_users = await user_repository.get_users_by_role(
                        staff_role, limit=500, is_active=True
                    )
                    for staff in staff_users or []:
                        staff_id = _id(staff.get("_id"))
                        if staff_id and staff_id != str(user_id):
                            staff_by_id[staff_id] = staff

                for staff_id in staff_by_id:
                    await NotificationService.create_in_app_notification(
                        user_id=staff_id,
                        type=NotificationType.CHAT,
                        title=f"Official payment conversation: {title or 'Payment update'}",
                        message=message or title,
                        data={
                            "conversationId": conversation_id,
                            "senderId": str(user_id),
                            "messageType": "notification_event",
                            "targetType": "conversation",
                            "targetId": conversation_id,
                            "actionUrl": f"/messages?conversationId={conversation_id}",
                        },
                        priority=NotificationPriority.MEDIUM,
                        mandatory=True,
                    )
            except Exception:
                logger.exception("Could not alert official staff about payment event for %s", conversation_id)
        return True
    except Exception:
        logger.exception("Could not mirror notification into AgriConnect Messages for %s", user_id)
        return False


def _notification_matches_order(
    data: Dict[str, Any],
    order_id: str,
    order_number: Optional[str] = None,
    title: str = "",
    message: str = "",
) -> bool:
    """Match an alert to exactly one order across current and legacy payload shapes."""
    target_id = str(order_id)
    order_refs: list[str] = []
    sources = [data]
    # Notification producers have used several nested shapes over time.
    # Walk a bounded set of common payload containers so legacy events still
    # resolve to their exact order without matching unrelated records.
    container_keys = (
        "order", "details", "shipment", "delivery", "transfer",
        "entity", "resource", "relatedOrder", "related_order",
        "relatedEntity", "related_entity", "data",
    )
    cursor = 0
    while cursor < len(sources) and cursor < 40:
        source = sources[cursor]
        cursor += 1
        for key in container_keys:
            value = source.get(key)
            if isinstance(value, dict) and value not in sources:
                sources.append(value)

    order_id_keys = (
        "orderId", "order_id", "relatedOrderId", "related_order_id",
        "parentOrderId", "parent_order_id",
    )
    order_number_keys = ("orderNumber", "order_number", "displayOrderNumber")
    for source in sources:
        for key in order_id_keys:
            value = source.get(key)
            if value is not None:
                order_refs.append(_id(value))
        if source is not data:
            for key in ("_id", "id"):
                value = source.get(key)
                if value is not None:
                    order_refs.append(_id(value))
        if order_number:
            for key in order_number_keys:
                value = source.get(key)
                if value is not None and str(value).strip().casefold() == str(order_number).strip().casefold():
                    return True

    if any(value == target_id for value in order_refs):
        return True

    # Some notification producers use a generic target/resource reference.
    target_type = str(data.get("targetType") or data.get("target_type") or data.get("resourceType") or "").lower()
    generic_ref = data.get("targetId") or data.get("target_id") or data.get("resourceId") or data.get("resource_id")
    if generic_ref is not None and (
        target_type in {"order", "orders", "customer_order", "delivery_order"}
        and _id(generic_ref) == target_id
    ):
        return True

    # Older alerts sometimes contain only the exact human order number in text.
    if order_number:
        pattern = rf"(?<![A-Za-z0-9]){re.escape(str(order_number).strip())}(?![A-Za-z0-9])"
        return bool(re.search(pattern, f"{title} {message}", re.IGNORECASE))
    return False


async def sync_order_notification_history(
    user_id: str,
    order_id: str,
) -> Dict[str, Any]:
    """Backfill this user's order-related notifications into the one order chat.

    Only notifications that identify this order are imported. Payment/refund
    notifications remain in the account's private Official conversation.
    Deterministic event keys make retries safe.
    """
    from app.repositories.base_repository import BaseRepository
    from app.repositories.notification_repository import notification_repository
    from app.repositories.order_repository import order_repository

    uid = _id(user_id)
    order_ref = _id(order_id)
    if not uid or not order_ref:
        return {"status": "skipped", "synced": 0, "failed": 0}

    try:
        order = None
        if ObjectId.is_valid(order_ref):
            order = await order_repository.get_by_id(order_ref)
        if not order:
            order = await order_repository.get_by_order_number(order_ref)
    except Exception:
        logger.exception("Could not load order %s for notification history sync", order_ref)
        return {"status": "unavailable", "synced": 0, "failed": 0}
    if not order:
        return {"status": "not_found", "synced": 0, "failed": 0}

    canonical_order_id = _id(order.get("_id") or order.get("id") or order_ref)
    order_number = str(order.get("orderNumber") or "")
    conversation_id = f"order-chat-{canonical_order_id}"
    marker_id = f"{uid}:{canonical_order_id}"
    marker_collection = BaseRepository("chat_order_notification_backfills").collection
    now = datetime.utcnow()

    marker = await marker_collection.find_one({"_id": marker_id}) or {}
    # Version 2 deliberately rescans legacy history once. Earlier backfills
    # could miss notifications whose order reference used targetId/resourceId
    # or a nested legacy payload, and their old watermark would hide those rows.
    scan_version = 2
    last_synced_at = marker.get("lastSyncedAt") if marker.get("scanVersion") == scan_version else None
    last_attempt_at = marker.get("updatedAt")
    if isinstance(last_attempt_at, datetime) and now - last_attempt_at < timedelta(seconds=20):
        return {"status": "throttled", "synced": 0, "failed": 0}

    failed_ids = [
        ObjectId(value)
        for value in (marker.get("failedNotificationIds") or [])
        if ObjectId.is_valid(str(value))
    ]

    order_values: list[Any] = [canonical_order_id]
    if ObjectId.is_valid(canonical_order_id):
        order_values.append(ObjectId(canonical_order_id))
    order_matches: list[Dict[str, Any]] = []
    for field in (
        "orderId", "order_id", "relatedOrderId", "related_order_id",
        "parentOrderId", "parent_order_id",
    ):
        for prefix in ("data.", "data.order.", "data.details.", "data.transfer.", "data.delivery.", "data.shipment."):
            order_matches.append({f"{prefix}{field}": {"$in": order_values}})
    # Generic target/resource IDs are valid only for order-typed alerts.
    for type_field in ("targetType", "target_type", "resourceType"):
        for id_field in ("targetId", "target_id", "resourceId", "resource_id"):
            order_matches.append({
                f"data.{type_field}": {"$in": ["order", "orders", "customer_order", "delivery_order"]},
                f"data.{id_field}": {"$in": order_values},
            })
    if order_number:
        for field in ("orderNumber", "order_number", "displayOrderNumber"):
            for prefix in ("data.", "data.order.", "data.details.", "data.transfer.", "data.delivery.", "data.shipment."):
                order_matches.append({f"{prefix}{field}": order_number})
        # Some older producers store the order number only in the notification text.
        text_pattern = rf"(?<![A-Za-z0-9]){re.escape(order_number)}(?![A-Za-z0-9])"
        order_matches.extend([
            {"title": {"$regex": text_pattern, "$options": "i"}},
            {"message": {"$regex": text_pattern, "$options": "i"}},
        ])
    # A few legacy producers store the order reference at notification root.
    order_matches.extend([
        {"orderId": {"$in": order_values}},
        {"order_id": {"$in": order_values}},
    ])
    # Nested legacy references (e.g. data.details.order._id).
    for prefix in (
        "data.order.", "data.details.order.", "data.details.relatedOrder.",
        "data.transfer.order.", "data.delivery.order.", "data.shipment.order.",
        "data.entity.", "data.resource.", "data.relatedOrder.",
    ):
        for field in ("_id", "id", "orderId", "order_id", "relatedOrderId"):
            order_matches.append({f"{prefix}{field}": {"$in": order_values}})
    if order_number:
        order_matches.extend([
            {"orderNumber": order_number},
            {"order_number": order_number},
            {"data.details.order.orderNumber": order_number},
            {"data.details.order.order_number": order_number},
            {"data.transfer.order.orderNumber": order_number},
            {"data.delivery.order.orderNumber": order_number},
        ])

    query: Dict[str, Any] = {
        "userId": ObjectId(uid),
        "deletedAt": None,
        "$and": [{"$or": order_matches}],
    }
    if isinstance(last_synced_at, datetime):
        incremental_matches: list[Dict[str, Any]] = [
            {"createdAt": {"$gt": last_synced_at}}
        ]
        if failed_ids:
            incremental_matches.append({"_id": {"$in": failed_ids}})
        query["$and"].append({"$or": incremental_matches})

    try:
        limit = 1000 if isinstance(last_synced_at, datetime) else 5000
        notifications = await notification_repository.collection.find(query).sort(
            "createdAt", 1
        ).limit(limit).to_list(length=limit)
    except Exception:
        logger.exception("Could not read order notifications for %s", canonical_order_id)
        await marker_collection.update_one(
            {"_id": marker_id},
            {"$set": {"updatedAt": now, "lastErrorAt": now}},
            upsert=True,
        )
        return {"status": "unavailable", "synced": 0, "failed": 0}

    synced = 0
    failed_ids_out: list[str] = []
    skipped = 0
    max_scanned_at = last_synced_at if isinstance(last_synced_at, datetime) else None

    for notification in notifications or []:
        created_at = notification.get("createdAt") or notification.get("created_at")
        if isinstance(created_at, datetime) and (
            max_scanned_at is None or created_at > max_scanned_at
        ):
            max_scanned_at = created_at

        data = notification.get("data") if isinstance(notification.get("data"), dict) else {}
        notification_type = str(notification.get("type") or "").lower()
        title = str(notification.get("title") or "AgriConnect Update")
        message = str(notification.get("message") or "")
        if (
            notification_type == "chat"
            or data.get("conversationId")
            or data.get("conversation_id")
            or not _notification_matches_order(
                data, canonical_order_id, order_number, title, message
            )
        ):
            skipped += 1
            continue

        notification_id = _id(notification.get("_id") or notification.get("id")) or None
        ok = await publish_notification_event(
            user_id=uid,
            notification_type=notification_type,
            title=title,
            message=message,
            data=data,
            priority=str(notification.get("priority") or "medium"),
            notification_id=notification_id,
            created_at=created_at,
            is_read=bool(notification.get("isRead", False)),
            notification_status=str(notification.get("status") or ""),
            notify_admin=False,
            order_id=canonical_order_id,
        )
        if ok:
            synced += 1
        elif notification_id:
            failed_ids_out.append(notification_id)

    completed_at = datetime.utcnow()
    new_last_synced_at = max_scanned_at or last_synced_at or completed_at
    await marker_collection.update_one(
        {"_id": marker_id},
        {
            "$set": {
                "userId": uid,
                "orderId": canonical_order_id,
                "conversationId": conversation_id,
                "lastSyncedAt": new_last_synced_at,
                "scanVersion": scan_version,
                "failedNotificationIds": failed_ids_out,
                "lastSyncedCount": synced,
                "lastFailedCount": len(failed_ids_out),
                "updatedAt": completed_at,
            },
            "$setOnInsert": {"createdAt": completed_at},
        },
        upsert=True,
    )
    return {
        "status": "completed" if not failed_ids_out else "partial",
        "synced": synced,
        "failed": len(failed_ids_out),
        "skipped": skipped,
    }

async def sync_user_notification_history(user_id: str) -> Dict[str, Any]:
    """Backfill this account's existing notification history into Messages once.

    Notification documents remain the source of truth. This creates linked,
    deduplicated chat event cards and never marks, deletes or rewrites a
    notification. A short lease prevents concurrent tabs from running the
    same full history migration at the same time.
    """
    from app.repositories.base_repository import BaseRepository
    from app.repositories.notification_repository import notification_repository

    uid = _id(user_id)
    if not uid:
        return {"status": "skipped", "synced": 0, "failed": 0}

    marker_collection = BaseRepository("chat_notification_backfills_v2").collection
    now = datetime.utcnow()

    existing_marker = await marker_collection.find_one({"_id": uid})
    if existing_marker and existing_marker.get("status") == "completed":
        # Reconcile notifications created since the last successful inbox
        # sync. The overlap protects against timestamp ties and delayed writes.
        last_synced_at = existing_marker.get("lastSyncedAt") or existing_marker.get("completedAt")
        if not isinstance(last_synced_at, datetime):
            last_synced_at = now - timedelta(days=1)
        scan_from = last_synced_at - timedelta(minutes=10)
        failed_ids = [
            ObjectId(value)
            for value in (existing_marker.get("failedNotificationIds") or [])
            if ObjectId.is_valid(str(value))
        ]
        query: Dict[str, Any] = {
            "userId": ObjectId(uid),
            "deletedAt": None,
            "$or": [{"createdAt": {"$gte": scan_from}}],
        }
        if failed_ids:
            query["$or"].append({"_id": {"$in": failed_ids}})

        try:
            recent = await notification_repository.collection.find(query).sort(
                "createdAt", 1
            ).limit(1000).to_list(length=1000)
        except Exception:
            logger.exception("Could not reconcile recent notifications for %s", uid)
            return {"status": "unavailable", "synced": 0, "failed": 0}

        reconciled = 0
        failed_recent: list[str] = []
        skipped_recent = 0
        for notification in recent or []:
            data = notification.get("data") if isinstance(notification.get("data"), dict) else {}
            notification_type = str(notification.get("type") or "").lower()
            if notification_type == "chat" or data.get("conversationId") or data.get("conversation_id"):
                skipped_recent += 1
                continue
            notification_id = _id(notification.get("_id") or notification.get("id"))
            ok = await publish_notification_event(
                user_id=uid,
                notification_type=notification_type,
                title=str(notification.get("title") or "AgriConnect Update"),
                message=str(notification.get("message") or ""),
                data=data,
                priority=str(notification.get("priority") or "medium"),
                notification_id=notification_id or None,
                created_at=notification.get("createdAt") or notification.get("created_at"),
                is_read=bool(notification.get("isRead", False)),
                notification_status=str(notification.get("status") or ""),
                notify_admin=False,
            )
            if ok:
                reconciled += 1
            elif notification_id:
                failed_recent.append(notification_id)

        reconciled_at = datetime.utcnow()
        await marker_collection.update_one(
            {"_id": uid},
            {"$set": {
                "lastSyncedAt": reconciled_at,
                "failedNotificationIds": failed_recent,
                "recentReconciledCount": reconciled,
                "recentFailedCount": len(failed_recent),
                "updatedAt": reconciled_at,
            }},
        )
        return {
            "status": "completed" if not failed_recent else "partial",
            "synced": reconciled,
            "failed": len(failed_recent),
            "skipped": skipped_recent,
        }

    lease_until = now + timedelta(minutes=15)
    try:
        claim = await marker_collection.update_one(
            {
                "_id": uid,
                "status": {"$ne": "completed"},
                "$or": [
                    {"leaseUntil": {"$lte": now}},
                    {"leaseUntil": {"$exists": False}},
                    {"leaseUntil": None},
                ],
            },
            {
                "$set": {
                    "userId": uid,
                    "status": "in_progress",
                    "leaseUntil": lease_until,
                    "updatedAt": now,
                },
                "$setOnInsert": {"createdAt": now},
            },
            upsert=True,
        )
    except Exception:
        # A duplicate-key upsert means another request already owns this
        # account's marker, or its migration has completed.
        marker = await marker_collection.find_one({"_id": uid})
        if marker and marker.get("status") == "completed":
            return {"status": "completed", "synced": 0, "failed": 0}
        if marker and marker.get("status") != "completed" and marker.get("leaseUntil") and marker["leaseUntil"] > now:
            return {"status": "in_progress", "synced": 0, "failed": 0}
        logger.exception("Could not claim notification history sync for %s", uid)
        return {"status": "unavailable", "synced": 0, "failed": 0}

    if not (getattr(claim, "matched_count", 0) or getattr(claim, "upserted_id", None)):
        return {"status": "in_progress", "synced": 0, "failed": 0}

    synced = 0
    failed = 0
    failed_ids: list[str] = []
    skipped = 0
    offset = 0
    batch_size = 200
    try:
        while True:
            batch = await notification_repository.get_by_user_id(
                uid, skip=offset, limit=batch_size
            )
            if not batch:
                break

            # Query order is newest-first for the notification centre. Process
            # each page oldest-first; update_last_message also guards against an
            # older page replacing a newer message preview.
            for notification in reversed(batch):
                data = notification.get("data") if isinstance(notification.get("data"), dict) else {}
                notification_type = str(notification.get("type") or "").lower()
                if notification_type == "chat" or data.get("conversationId") or data.get("conversation_id"):
                    skipped += 1
                    continue

                notification_id = _id(notification.get("_id") or notification.get("id")) or None
                ok = await publish_notification_event(
                    user_id=uid,
                    notification_type=notification_type,
                    title=str(notification.get("title") or "AgriConnect Update"),
                    message=str(notification.get("message") or ""),
                    data=data,
                    priority=str(notification.get("priority") or "medium"),
                    notification_id=notification_id,
                    created_at=notification.get("createdAt") or notification.get("created_at"),
                    is_read=bool(notification.get("isRead", False)),
                    notification_status=str(notification.get("status") or ""),
                    notify_admin=False,
                )
                if ok:
                    synced += 1
                else:
                    failed += 1
                    if notification_id:
                        failed_ids.append(notification_id)

            offset += len(batch)
            if len(batch) < batch_size:
                break

        completed_at = datetime.utcnow()
        final_status = "completed" if failed == 0 else "partial"
        await marker_collection.update_one(
            {"_id": uid},
            {"$set": {
                "status": final_status,
                "syncedCount": synced,
                "failedCount": failed,
                "failedNotificationIds": failed_ids,
                "skippedChatNotifications": skipped,
                "lastSyncedAt": completed_at,
                "completedAt": completed_at if failed == 0 else None,
                "leaseUntil": completed_at if failed == 0 else completed_at + timedelta(minutes=5),
                "updatedAt": completed_at,
            }},
        )
        return {"status": final_status, "synced": synced, "failed": failed, "skipped": skipped}
    except Exception:
        logger.exception("Notification history sync failed for account %s", uid)
        failed += 1
        failed_at = datetime.utcnow()
        await marker_collection.update_one(
            {"_id": uid},
            {"$set": {
                "status": "partial",
                "syncedCount": synced,
                "failedCount": failed,
                "failedNotificationIds": failed_ids,
                "skippedChatNotifications": skipped,
                "lastSyncedAt": failed_at,
                "leaseUntil": failed_at + timedelta(minutes=5),
                "updatedAt": failed_at,
            }},
        )
        return {"status": "partial", "synced": synced, "failed": failed, "skipped": skipped}
