"""Publish notification events into the correct AgriConnect business conversation.

The notification centre remains the source for notification inbox actions/read state.
This module mirrors the human-readable event into the relevant contextual chat so
order, delivery, product, support and payment updates are not lost in generic chats.
"""
import hashlib
import json
import logging
from datetime import datetime
from typing import Any, Dict, Optional

from bson import ObjectId

from app.repositories.chat_repository import chat_repository, chat_message_repository
from app.repositories.user_repository import user_repository

logger = logging.getLogger(__name__)

OFFICIAL_STAFF_ROLES = {"admin", "super_admin", "operations", "finance"}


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
    from app.repositories.order_repository import order_repository

    try:
        order = await order_repository.get_by_id(order_id)
    except Exception:
        order = None
    if not order:
        return None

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
            pass
        await add_user(partner_user_id, partner_name, "delivery")

    warehouse_id = order.get("warehouseId")
    if warehouse_id:
        try:
            from app.services.warehouse_service import WarehouseService
            warehouse = await WarehouseService.get_warehouse(_id(warehouse_id))
            if warehouse and warehouse.get("managerId"):
                await add_user(warehouse.get("managerId"), warehouse.get("name") or "Warehouse", "warehouse")
        except Exception:
            logger.debug("Warehouse conversation participant lookup skipped", exc_info=True)

    conv_id = f"{'delivery-chat' if delivery else 'order-chat'}-{order_id}"
    now = datetime.utcnow()
    existing = await chat_repository.get_conversation(conv_id)
    current_participants = (existing or {}).get("participants") or []
    for participant in participants:
        if not any(str(p.get("id")) == participant["id"] for p in current_participants):
            current_participants.append(participant)
    order_number = order.get("orderNumber") or order_id
    if existing:
        existing.update({
            "participants": current_participants,
            "conversation_type": "delivery" if delivery else "order",
            "order_id": order_id,
            "order_number": order_number,
            "subject": existing.get("subject") or (f"Delivery #{order_number}" if delivery else f"Order #{order_number}"),
            "status": existing.get("status") or "active",
        })
        await chat_repository.upsert_conversation(existing)
    else:
        await chat_repository.upsert_conversation({
            "id": conv_id,
            "conversation_type": "delivery" if delivery else "order",
            "participants": current_participants,
            "subject": f"Delivery #{order_number}" if delivery else f"Order #{order_number}",
            "order_id": order_id,
            "order_number": order_number,
            "status": "active",
            "last_message": None,
            "unread_count": 0,
            "created_at": now,
            "updated_at": now,
        })
    return conv_id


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


def _event_key(title: str, message: str, data: Dict[str, Any], conversation_id: str) -> str:
    event_id = data.get("eventId") or data.get("event_id") or data.get("workflowEventId")
    if event_id:
        source = str(event_id)
    else:
        stable = {
            key: data.get(key)
            for key in (
                "orderId", "orderNumber", "productId", "rfqId", "cooperativeId",
                "tripId", "transferId", "incomingId", "settlementId",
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


async def publish_notification_event(
    user_id: str,
    notification_type: str,
    title: str,
    message: str,
    data: Optional[Dict[str, Any]] = None,
    priority: str = "medium",
) -> bool:
    """Mirror one persisted in-app alert into its business conversation.

    Payments and general platform notices live in the per-account Official
    thread. Order and delivery updates live in their order-specific threads.
    Notifications themselves remain in /notifications with their full actions.
    """
    data = data or {}
    kind = str(notification_type or "").lower()
    if kind == "chat" or data.get("conversationId"):
        return False

    conversation_id: Optional[str] = None
    try:
        # The platform/admin team handles every payment communication.
        if kind == "payment":
            conversation_id = await ensure_official_conversation(user_id)
        elif data.get("orderId") or data.get("order_id"):
            order_id = _id(data.get("orderId") or data.get("order_id"))
            is_delivery = kind == "delivery" or str(data.get("type") or "").lower() == "delivery"
            conversation_id = await _ensure_order_conversation(order_id, delivery=is_delivery)
        elif data.get("productId") or data.get("product_id"):
            conversation_id = await _ensure_product_conversation(_id(data.get("productId") or data.get("product_id")))
        elif data.get("rfqId") or data.get("rfq_id"):
            candidate = f"rfq-chat-{_id(data.get('rfqId') or data.get('rfq_id'))}"
            if await chat_repository.get_conversation(candidate):
                conversation_id = candidate
        elif data.get("cooperativeId") or data.get("cooperative_id"):
            candidate = f"cooperative-chat-{_id(data.get('cooperativeId') or data.get('cooperative_id'))}"
            if await chat_repository.get_conversation(candidate):
                conversation_id = candidate
        elif data.get("issueId") or data.get("issue_id"):
            conversation_id = await ensure_support_conversation(user_id)
        else:
            # Announcements, rewards, security and other platform updates have
            # no transaction-specific thread; keep them in Official, not in a
            # miscellaneous generic conversation.
            conversation_id = await ensure_official_conversation(user_id)

        if not conversation_id:
            conversation_id = await ensure_official_conversation(user_id)
        if not conversation_id:
            return False

        event_key = _event_key(title, message, data, conversation_id)
        existing = await chat_message_repository.find_one({
            "conversation_id": conversation_id,
            "event_key": event_key,
        })
        if existing:
            return True

        now = datetime.utcnow()
        action_url = data.get("actionUrl") or data.get("url")
        if isinstance(action_url, dict):
            action_url = action_url.get("url") or action_url.get("path")
        if not isinstance(action_url, str):
            action_url = None
        category = "delivery" if kind == "delivery" else "payment" if kind == "payment" else "order" if kind in {"order", "warehouse", "farmer"} else "official"
        saved = await chat_message_repository.add_message({
            "conversation_id": conversation_id,
            "sender_id": "agriconnect-system",
            "sender_name": "AgriConnect Official" if category in {"payment", "official"} else "AgriConnect Updates",
            "sender_role": "official",
            "content": message or title,
            "message_type": "notification_event",
            "notification": {
                "title": title,
                "category": category,
                "priority": priority,
                "actionUrl": action_url,
                "actionLabel": data.get("actionLabel") or "View Details",
                "resourceId": data.get("orderId") or data.get("productId") or data.get("tripId"),
            },
            "event_key": event_key,
            "created_at": now,
        })
        if not saved:
            return False
        await chat_repository.update_last_message(conversation_id, {
            "content": message or title,
            "sender_name": "AgriConnect Official" if category in {"payment", "official"} else "AgriConnect Updates",
            "sender_role": "official",
            "message_type": "notification_event",
            "created_at": now,
        })
        return True
    except Exception:
        logger.exception("Could not mirror notification into AgriConnect Messages for %s", user_id)
        return False
