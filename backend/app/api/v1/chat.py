import asyncio
import json
import logging
import os
import uuid
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any, Literal
from fastapi import APIRouter, BackgroundTasks, WebSocket, WebSocketDisconnect, Depends, HTTPException, Query, UploadFile, File, Form
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.repositories.chat_repository import (
    chat_repository,
    chat_message_repository,
    chat_user_preferences_repository,
)
from app.repositories.chat_presence_repository import chat_presence_repository
from app.services.chat_ai_service import suggest_replies, translate_text, normalize_language
from app.api.v1.auth import get_current_user
from app.core.security import require_role
from app.core.config import settings
from app.schemas.notification import NotificationType, NotificationPriority
from app.services.notification_service import NotificationService
from app.services.chat_security import (
    is_blocked, block_user, unblock_user, create_report, enforce_message_rate,
    moderate_content, record_moderation_event, is_restricted, register_safety_restriction, detect_repeated_unwanted,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# Completed transaction conversations remain available in the inbox for this
# period. They are then archived read-only; message/audit history is retained.
CHAT_RETENTION_DAYS = 90


class PresenceHeartbeat(BaseModel):
    name: str = ""
    role: str = ""
    active: bool = True


@router.post("/presence/heartbeat")
async def presence_heartbeat(
    body: PresenceHeartbeat,
    current_user: dict = Depends(get_current_user),
):
    return {"status": "success", "data": await chat_presence_repository.heartbeat(
        str(current_user["_id"]), body.name, body.role, body.active
    )}


@router.get("/presence/{user_id}")
async def presence_status(
    user_id: str,
    current_user: dict = Depends(get_current_user),
):
    # Presence is visible only when the authenticated user can legitimately
    # converse with the requested user.
    conversations = await chat_repository.get_conversations(str(current_user["_id"]))
    allowed = False
    for conv in conversations:
        ids = await _conversation_other_ids(conv.get("id", ""), str(current_user["_id"]))
        if str(user_id) in ids:
            allowed = True
            break
    if not allowed and str(user_id) != str(current_user["_id"]):
        raise HTTPException(status_code=403, detail="You don't have access to this user's presence")
    return {"status": "success", "data": await chat_presence_repository.get_status(user_id)}



# Active websocket connections (runtime only — never persisted).
active_connections: dict[str, list[WebSocket]] = {}

_seeded = False

# Seed data used only on first run so a fresh database still has demo threads.
SAMPLE_CONVERSATIONS = {
    "conv-1": {
        "id": "conv-1",
        "conversation_type": "customer",
        "participants": [
            {"id": "user-1", "name": "You", "role": "customer"},
            {"id": "farmer-1", "name": "Rajesh Kumar", "role": "farmer"},
        ],
        "subject": "Fresh Tomatoes Order",
        "last_message": {"content": "Your tomatoes are ready for pickup!", "sender_name": "Rajesh Kumar", "created_at": "2025-07-10T10:30:00Z"},
        "unread_count": 2,
        "status": "active",
        "created_at": "2025-07-01T08:00:00Z",
        "updated_at": "2025-07-10T10:30:00Z",
    },
    "conv-2": {
        "id": "conv-2",
        "conversation_type": "customer",
        "participants": [
            {"id": "user-1", "name": "You", "role": "customer"},
            {"id": "farmer-2", "name": "Priya Devi", "role": "farmer"},
        ],
        "subject": "Organic Oranges Inquiry",
        "last_message": {"content": "Yes, we have fresh stock available.", "sender_name": "Priya Devi", "created_at": "2025-07-09T14:20:00Z"},
        "unread_count": 0,
        "status": "active",
        "created_at": "2025-07-01T09:00:00Z",
        "updated_at": "2025-07-09T14:20:00Z",
    },
    "conv-3": {
        "id": "conv-3",
        "conversation_type": "delivery",
        "participants": [
            {"id": "user-1", "name": "You", "role": "customer"},
            {"id": "delivery-1", "name": "Suresh Delivery", "role": "delivery"},
        ],
        "subject": "Delivery #DEL-045",
        "last_message": {"content": "I am 10 minutes away from your location.", "sender_name": "Suresh Delivery", "created_at": "2025-07-08T16:45:00Z"},
        "unread_count": 1,
        "status": "active",
        "created_at": "2025-07-05T10:00:00Z",
        "updated_at": "2025-07-08T16:45:00Z",
    },
}

SAMPLE_MESSAGES = {
    "conv-1": [
        {"id": "m1", "sender_id": "farmer-1", "sender_name": "Rajesh Kumar", "content": "Hi! Your order for fresh tomatoes has been confirmed.", "created_at": "2025-07-10T09:00:00Z"},
        {"id": "m2", "sender_id": "user-1", "sender_name": "You", "content": "Great, when will they be ready?", "created_at": "2025-07-10T09:05:00Z"},
        {"id": "m3", "sender_id": "farmer-1", "sender_name": "Rajesh Kumar", "content": "Your tomatoes are ready for pickup!", "created_at": "2025-07-10T10:30:00Z"},
    ],
    "conv-2": [
        {"id": "m1", "sender_id": "user-1", "sender_name": "You", "content": "Do you have organic oranges available this week?", "created_at": "2025-07-09T14:00:00Z"},
        {"id": "m2", "sender_id": "farmer-2", "sender_name": "Priya Devi", "content": "Yes, we have fresh stock available.", "created_at": "2025-07-09T14:20:00Z"},
    ],
    "conv-3": [
        {"id": "m1", "sender_id": "user-1", "sender_name": "You", "content": "Where is my delivery?", "created_at": "2025-07-08T16:30:00Z"},
        {"id": "m2", "sender_id": "delivery-1", "sender_name": "Suresh Delivery", "content": "I am 10 minutes away from your location.", "created_at": "2025-07-08T16:45:00Z"},
    ],
}

# Supported conversation types mirror the farmer dashboard categories.
CONVERSATION_TYPES = {"customer", "delivery", "b2b", "support", "cooperative"}

# Quick-action registry: these are structured messages (not free text), so the
# UI renders them as buttons and the backend validates the key.
ACTION_RESPONSE_REQUIRED_KEYS = {
    "accept_order", "reject_order", "confirm_quantity",
    "offer_submitted", "accept_offer", "reject_offer",
    "confirm_pickup", "approve_schedule", "confirm_received",
    "accept_transfer", "reject_transfer",
    "report_problem", "payment_issue", "order_issue", "delivery_issue",
    "quality_dispute", "technical_issue",
}
URGENT_ACTION_KEYS = {
    "report_problem", "payment_issue", "order_issue", "delivery_issue",
    "quality_dispute", "technical_issue",
}
QUICK_ACTIONS = {
    "delivery": [
        {"key": "arriving", "label": "I'm Arriving", "message": "I'm arriving at the location."},
        {"key": "pickup_completed", "label": "Pickup Completed", "message": "Pickup completed."},
        {"key": "confirm_pickup", "label": "Confirm Pickup", "message": "I confirm that the assigned pickup is complete. Please update the pickup workflow."},
        {"key": "report_problem", "label": "Report Problem", "message": "I need to report a problem with this delivery. Please review the linked workflow."},
        {"key": "running_late", "label": "Running Late", "message": "I'm running late by a few minutes."},
        {"key": "cant_deliver", "label": "Can't Deliver", "message": "I can't make this delivery."},
        {"key": "on_the_way", "label": "On The Way", "message": "I'm on the way."},
        {"key": "share_pickup_location", "label": "Share Farm Pickup", "message": "📍 Farm Pickup Location", "kind": "location", "share_kind": "pickup"},
        {"key": "share_delivery_location", "label": "Share Meeting Point", "message": "📍 Delivery Meeting Point", "kind": "location", "share_kind": "delivery"},
    ],
    "customer": [
        {"key": "ready_for_delivery", "label": "Order Ready", "message": "Your order is ready for delivery."},
        {"key": "on_the_way", "label": "On The Way", "message": "Your order is on the way."},
        {"key": "delivered", "label": "Delivered", "message": "Your order has been delivered."},
        {"key": "accept_order", "label": "Accept", "message": "I accept this order update. Please continue through the AgriConnect order workflow."},
        {"key": "reject_order", "label": "Reject", "message": "I cannot accept this order update. Please review the linked AgriConnect workflow."},
        {"key": "report_problem", "label": "Report Problem", "message": "I need help with a problem on this order."},
    ],
    "order": [
        {"key": "accept_order", "label": "Accept", "message": "I accept. Please continue through the AgriConnect order workflow."},
        {"key": "reject_order", "label": "Reject", "message": "I cannot accept this. Please review the order workflow."},
        {"key": "report_problem", "label": "Report Problem", "message": "I need help with a problem on this order."},
        {"key": "confirm_quantity", "label": "Confirm Quantity", "message": "I confirm the quantity shown in the linked order. Please verify it in the order workflow."},
    ],
    "b2b": [
        {"key": "offer_submitted", "label": "Offer Submitted", "message": "My quote has been submitted. Please review it."},
        {"key": "accept_offer", "label": "Accept Offer", "message": "I accept this offer in principle. Please complete the acceptance in the Business Request workflow."},
        {"key": "reject_offer", "label": "Reject Offer", "message": "I cannot accept this offer. Please record the decision in the Business Request workflow."},
        {"key": "confirm_quantity", "label": "Confirm Quantity", "message": "Could you confirm the required quantity?"},
        {"key": "request_advance", "label": "Request Advance", "message": "Could we confirm the advance/payment terms?"},
        {"key": "report_problem", "label": "Report Problem", "message": "I need help with a problem on this Business Request."},
    ],
    "pickup_route": [
        {"key": "confirm_pickup", "label": "Confirm Pickup", "message": "I confirm the assigned farm pickup. Please verify and update the pickup workflow."},
        {"key": "report_problem", "label": "Report Problem", "message": "I need to report a problem with this farm collection trip."},
        {"key": "approve_schedule", "label": "Approve Schedule", "message": "I approve the proposed collection schedule. Please record it in the collection workflow."},
    ],
    "incoming_stock": [
        {"key": "confirm_received", "label": "Confirm Received", "message": "I confirm the stock has been physically received. Please verify quantities in Incoming Stock."},
        {"key": "report_problem", "label": "Report Problem", "message": "I need to report a quantity or quality problem with this incoming stock."},
    ],
    "transfer": [
        {"key": "accept_transfer", "label": "Accept Transfer", "message": "I acknowledge this transfer. Please complete receipt verification in the transfer workflow."},
        {"key": "reject_transfer", "label": "Reject Transfer", "message": "I cannot accept this transfer. Please review the transfer workflow."},
        {"key": "report_problem", "label": "Report Problem", "message": "I need to report a problem with this warehouse transfer."},
    ],
    "facility": [
        {"key": "approve_schedule", "label": "Approve Schedule", "message": "I approve the proposed facility schedule. Please record it in the warehouse workflow."},
        {"key": "report_problem", "label": "Report Problem", "message": "I need to report a problem with this facility coordination."},
    ],
    "product": [
        {"key": "confirm_quantity", "label": "Confirm Quantity", "message": "I confirm the quantity discussed for this product."},
        {"key": "report_problem", "label": "Report Problem", "message": "I need to report a product quality or stock problem."},
    ],
    "support": [
        {"key": "payment_issue", "label": "Payment Issue", "message": "I'm facing an issue with a payment/settlement."},
        {"key": "order_issue", "label": "Order Issue", "message": "I need help with an order."},
        {"key": "delivery_issue", "label": "Delivery Issue", "message": "I need help with a delivery."},
        {"key": "quality_dispute", "label": "Quality Dispute", "message": "I want to raise a quality dispute."},
        {"key": "technical_issue", "label": "Technical Issue", "message": "I'm facing a technical issue with the app."},
    ],
}


CUSTOMER_DELIVERY_QUICK_ACTIONS = [
    {"key": "request_eta", "label": "Ask for ETA", "message": "Could you please share the estimated delivery time for my order?"},
    {"key": "available_to_receive", "label": "Available to Receive", "message": "I am available to receive this order. Please let me know when you are nearby."},
    {"key": "request_delivery_time", "label": "Request Another Time", "message": "I would like to discuss a different delivery time. Please coordinate with me before changing the order schedule."},
    {"key": "report_problem", "label": "Report Problem", "message": "I need to report a problem with this delivery. Please review the linked delivery workflow."},
]

FARMER_DELIVERY_QUICK_ACTIONS = [
    {"key": "ready_for_dispatch", "label": "Ready for Dispatch", "message": "The order is ready for dispatch. Please coordinate the handover through the warehouse workflow."},
    {"key": "confirm_handover_details", "label": "Confirm Handover Details", "message": "I have confirmed the delivery handover details. Please record any required status change in the order workflow."},
    {"key": "report_problem", "label": "Report Problem", "message": "I need to report a problem affecting this order's dispatch or delivery."},
]

WAREHOUSE_DELIVERY_QUICK_ACTIONS = [
    {"key": "dispatch_details_shared", "label": "Dispatch Details Shared", "message": "The dispatch details and delivery instructions have been shared. Please follow the assigned delivery workflow."},
    {"key": "partner_handover_ready", "label": "Partner Handover Ready", "message": "The order is ready for the assigned delivery partner handover. Please confirm receipt in the dispatch workflow."},
    {"key": "report_problem", "label": "Report Problem", "message": "I need to report a dispatch or delivery problem. Please review the linked warehouse workflow."},
]

DELIVERY_PARTNER_QUICK_ACTIONS = [
    action for action in QUICK_ACTIONS["delivery"]
    if action["key"] in {
        "arriving", "running_late", "cant_deliver", "on_the_way",
        "share_delivery_location", "report_problem",
    }
]

DELIVERY_QUICK_ACTIONS_BY_ROLE = {
    "customer": CUSTOMER_DELIVERY_QUICK_ACTIONS,
    "farmer": FARMER_DELIVERY_QUICK_ACTIONS,
    "warehouse": WAREHOUSE_DELIVERY_QUICK_ACTIONS,
    "delivery": DELIVERY_PARTNER_QUICK_ACTIONS,
}


def _normalize_chat_role(role: Any) -> str:
    value = str(role or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "buyer_customer": "customer",
        "producer": "farmer",
        "cooperative": "farmer",
        "delivery_partner": "delivery",
        "delivery_agent": "delivery",
        "delivery_manager": "delivery",
        "partner": "delivery",
        "driver": "delivery",
        "pickup_team": "delivery",
        "pickup": "delivery",
        "warehouse_manager": "warehouse",
        "warehouse_admin": "warehouse",
        "warehouse_staff": "warehouse",
        "main_warehouse": "warehouse",
        "local_hub": "warehouse",
        "localhub": "warehouse",
        "hub": "warehouse",
        "hub_manager": "warehouse",
        "local_hub_manager": "warehouse",
        "super_admin": "admin",
        "operations": "admin",
        "finance": "admin",
        "finance_admin": "admin",
        "security": "admin",
    }
    return aliases.get(value, value)


def _quick_actions_for_role(conversation_type: str, role: Any) -> list:
    normalized_type = str(conversation_type or "").strip().lower()
    normalized_role = _normalize_chat_role(role)
    if normalized_type in {"delivery", "trip", "order", "customer"}:
        # One order thread still exposes only the actions appropriate to the
        # signed-in role. Customers do not receive farmer/delivery controls;
        # delivery partners do not receive customer accept/reject controls.
        if normalized_role in DELIVERY_QUICK_ACTIONS_BY_ROLE:
            return DELIVERY_QUICK_ACTIONS_BY_ROLE[normalized_role]
        return QUICK_ACTIONS.get("order", [])
    return QUICK_ACTIONS.get(normalized_type, [])


def _conv_type(conv_id: str) -> str:
    if conv_id.startswith("incoming-stock-chat-"):
        return "incoming_stock"
    if conv_id.startswith("pickup-route-chat-"):
        return "pickup_route"
    if conv_id.startswith("transfer-chat-"):
        return "transfer"
    if conv_id.startswith("facility-chat-"):
        return "facility"
    if conv_id.startswith("official-"):
        return "official"
    if conv_id.startswith("product-chat-"):
        return "product"
    if conv_id.startswith("cooperative-chat-"):
        return "cooperative"
    if conv_id.startswith("delivery-chat-"):
        return "delivery"
    if conv_id.startswith("order-chat-"):
        return "order"
    if conv_id.startswith("rfq-chat-"):
        return "b2b"
    if conv_id.startswith("support-"):
        return "support"
    return "customer"


async def _ensure_seeded() -> None:
    """Seed demo conversations only in development/debug mode."""
    global _seeded
    if _seeded or not settings.DEBUG:
        return
    try:
        count = await chat_repository.count({})
        if count == 0:
            for conv in SAMPLE_CONVERSATIONS.values():
                await chat_repository.upsert_conversation(conv)
            for conv_id, msgs in SAMPLE_MESSAGES.items():
                for m in msgs:
                    await chat_message_repository.add_message({**m, "conversation_id": conv_id})
    except Exception as e:
        logger.error(f"Chat seed failed: {e}")
    _seeded = True


class MessageSend(BaseModel):
    conversation_id: str
    content: str
    sender_id: str = "user-1"
    sender_name: str = "You"
    sender_role: str = "customer"
    message_type: str = "text"
    action: Optional[str] = None
    attachments: list[dict] = Field(default_factory=list)
    location: Optional[dict] = None


class LocationShare(BaseModel):
    conversation_id: str
    sender_id: str = "user-1"
    sender_name: str = "You"
    sender_role: str = "customer"
    latitude: float
    longitude: float
    label: str = "Shared Location"
    share_kind: str = "pickup"  # pickup | delivery | custom


class QuickActionSend(BaseModel):
    conversation_id: str
    action: str
    sender_id: str = "user-1"
    sender_name: str = "You"
    sender_role: str = "farmer"


class ProductThreadCreate(BaseModel):
    product_id: str
    product_name: Optional[str] = None


class CooperativeThreadCreate(BaseModel):
    cooperative_id: str
    cooperative_name: Optional[str] = None


class SupportThreadCreate(BaseModel):
    user_id: str = "user-1"
    user_name: str = "Farmer"
    user_role: str = "farmer"
    order_id: Optional[str] = None
    order_number: Optional[str] = None
    issue_type: Optional[str] = None
    subject: Optional[str] = None


class OrderThreadCreate(BaseModel):
    order_id: str
    order_number: Optional[str] = None
    customer_id: str
    customer_name: str
    farmer_id: str
    farmer_name: str
    delivery_partner_id: Optional[str] = None
    delivery_partner_name: Optional[str] = None
    product_summary: Optional[str] = None


class RfqThreadCreate(BaseModel):
    rfq_id: str
    rfq_number: Optional[str] = None
    business_user_id: str
    business_name: str
    farmer_id: str
    farmer_name: str
    product_name: Optional[str] = None


async def _delivery_chat_participant(conversation_id: str, user_id: Optional[str] = None) -> Optional[dict]:
    """Resolve the friendly counterpart for a `delivery-chat-{orderId}` thread.

    Delivery threads are created implicitly when an order's live-chat opens, so
    their participants list only contains whoever opened them. Look up the
    order to show the real counterpart (customer <-> farmer).
    """
    if not conversation_id.startswith("delivery-chat-"):
        return None
    try:
        order_id = conversation_id[len("delivery-chat-"):]
        from app.repositories.order_repository import order_repository
        from app.repositories.user_repository import user_repository

        order = await order_repository.get_by_id(order_id)
        if not order:
            return None

        farmer_id = order.get("farmerId")
        customer_id = order.get("customerId")
        customer_name = order.get("customerName") or "Customer"
        farmer_name = order.get("farmerName")
        if not farmer_name and farmer_id:
            farmer_user = await user_repository.get_by_id(str(farmer_id))
            if farmer_user:
                farmer_name = f"{farmer_user.get('firstName', '')} {farmer_user.get('lastName', '')}".strip() or None

        delivery_partner_id = order.get("deliveryPartnerId")
        delivery_partner_name = order.get("deliveryPartnerName")
        delivery_partner_user_id = str(delivery_partner_id or "")
        try:
            if delivery_partner_id:
                from app.repositories.delivery_repository import delivery_repository
                profile = await delivery_repository.get_by_id(str(delivery_partner_id))
                if profile:
                    delivery_partner_user_id = str(profile.get("userId") or delivery_partner_user_id)
                    partner_user = await user_repository.get_by_id(delivery_partner_user_id)
                    if partner_user:
                        delivery_partner_name = _display_name(partner_user)
        except Exception:
            logger.debug("Delivery partner user lookup skipped for delivery conversation", exc_info=True)

        if user_id and str(farmer_id or "") == str(user_id):
            if delivery_partner_id:
                return {"id": delivery_partner_user_id, "name": delivery_partner_name or "Delivery Partner", "role": "delivery"}
            return {"id": str(customer_id or ""), "name": customer_name, "role": "customer"}
        if user_id and str(customer_id or "") == str(user_id):
            if delivery_partner_id:
                return {"id": delivery_partner_user_id, "name": delivery_partner_name or "Delivery Partner", "role": "delivery"}
            return {"id": str(farmer_id or ""), "name": farmer_name or "Farmer", "role": "farmer"}
        if user_id and delivery_partner_user_id == str(user_id):
            return {"id": str(farmer_id or ""), "name": farmer_name or "Farmer", "role": "farmer"}
        if delivery_partner_id:
            return {"id": delivery_partner_user_id, "name": delivery_partner_name or "Delivery Partner", "role": "delivery"}
        return {"id": str(farmer_id or ""), "name": farmer_name or "Farmer", "role": "farmer"}
    except Exception as e:
        logger.error(f"Delivery chat participant lookup failed: {e}")
        return None


async def _order_chat_participant(conversation_id: str, user_id: Optional[str] = None) -> Optional[dict]:
    """Resolve the counterpart for an order chat when participants are not persisted."""
    if not conversation_id.startswith("order-chat-"):
        return None
    try:
        order_id = conversation_id[len("order-chat-"):]
        from app.repositories.order_repository import order_repository
        from app.repositories.user_repository import user_repository
        order = await order_repository.get_by_id(order_id)
        if not order:
            return None
        farmer_id = str(order.get("farmerId") or "")
        customer_id = str(order.get("customerId") or "")
        partner_profile_id = str(order.get("deliveryPartnerId") or "")
        partner_user_id = partner_profile_id
        partner_name = order.get("deliveryPartnerName") or "Delivery Partner"
        try:
            if partner_profile_id:
                from app.repositories.delivery_repository import delivery_repository
                profile = await delivery_repository.get_by_id(partner_profile_id)
                if profile:
                    partner_user_id = str(profile.get("userId") or partner_profile_id)
                    partner_user = await user_repository.get_by_id(partner_user_id)
                    if partner_user:
                        partner_name = _display_name(partner_user)
        except Exception:
            logger.debug("Order chat delivery participant lookup skipped", exc_info=True)

        # The customer/farmer sees the assigned delivery partner in the same
        # order thread once dispatch has been assigned. Before assignment,
        # the counterpart remains the other order participant.
        if user_id and str(order.get("customerId") or "") == str(user_id):
            if partner_profile_id:
                return {"id": partner_user_id, "name": partner_name, "role": "delivery"}
            return {"id": farmer_id, "name": order.get("farmerName") or "Farmer", "role": "farmer"}
        if user_id and farmer_id == str(user_id):
            if partner_profile_id:
                return {"id": partner_user_id, "name": partner_name, "role": "delivery"}
            return {"id": customer_id, "name": order.get("customerName") or "Customer", "role": "customer"}
        if user_id and partner_user_id == str(user_id):
            farmer = await user_repository.get_by_id(farmer_id) if farmer_id else None
            return {"id": farmer_id, "name": _display_name(farmer) if farmer else (order.get("farmerName") or "Farmer"), "role": "farmer"}
        if partner_profile_id:
            return {"id": partner_user_id, "name": partner_name, "role": "delivery"}
        if order.get("farmerId"):
            farmer = await user_repository.get_by_id(farmer_id)
            if farmer:
                name = _display_name(farmer)
                return {"id": farmer_id, "name": name, "role": "farmer"}
        if customer_id:
            return {"id": customer_id, "name": order.get("customerName") or "Customer", "role": "customer"}
    except Exception as e:
        logger.error(f"Order chat participant lookup failed: {e}")
    return None


async def _rfq_chat_participant(conversation_id: str, user_id: Optional[str] = None) -> Optional[dict]:
    """Resolve the friendly counterpart for a `rfq-chat-{rfqId}` thread."""
    if not conversation_id.startswith("rfq-chat-"):
        return None
    try:
        rfq_id = conversation_id[len("rfq-chat-"):]
        from app.repositories.user_repository import user_repository
        from app.repositories.base_repository import BaseRepository

        rfq_repo = BaseRepository("b2b_rfqs")
        from bson import ObjectId
        try:
            rfq = await rfq_repo.find_one({"_id": ObjectId(rfq_id)})
        except Exception:
            rfq = await rfq_repo.find_one({"id": rfq_id})

        business_user_id = rfq.get("businessUserId") if rfq else None
        profile_id = rfq.get("businessProfileId") if rfq else None
        business_name = "Business Buyer"
        if rfq and profile_id:
            profile_repo = BaseRepository("business_profiles")
            try:
                profile = await profile_repo.find_one({"_id": ObjectId(profile_id)})
            except Exception:
                profile = None
            if profile and profile.get("businessName"):
                business_name = profile.get("businessName")

        if user_id and business_user_id and str(business_user_id) == str(user_id):
            return {"id": "", "name": business_name, "role": "business"}
        return {"id": str(business_user_id or ""), "name": business_name, "role": "business"}
    except Exception as e:
        logger.error(f"RFQ chat participant lookup failed: {e}")
        return None


async def _derive_participant(conv: dict, user_id: Optional[str] = None) -> dict:
    """Resolve the other party; never return the authenticated user as contact."""
    participants = conv.get("participants", [])
    conv_id = conv.get("id", "")
    # For a canonical order thread, resolve the live assigned delivery partner
    # before falling back to stored customer/farmer participants.
    if conv_id.startswith("order-chat-"):
        enriched = await _order_chat_participant(conv_id, user_id)
        if enriched and enriched.get("id") and str(enriched.get("id")) != str(user_id):
            return enriched

    # Retain compatibility for any not-yet-migrated legacy records.
    enriched = await _delivery_chat_participant(conv_id, user_id)
    if enriched and enriched.get("id") and str(enriched.get("id")) != str(user_id):
        return enriched
    if user_id:
        for p in participants:
            pid = str(p.get("id", ""))
            if pid and pid != str(user_id):
                return {"id": pid, "name": p.get("name", "Contact"), "role": p.get("role", "")}

    # A thread may have been created before the counterpart was persisted.
    # Resolve the real counterpart from the linked business object instead of
    # displaying the current user as their own chat.
    enriched = await _order_chat_participant(conv_id, user_id)
    if enriched and str(enriched.get("id", "")) != str(user_id):
        return enriched

    enriched = await _delivery_chat_participant(conv_id, user_id)
    if enriched and str(enriched.get("id", "")) != str(user_id):
        return enriched

    enriched = await _rfq_chat_participant(conv_id, user_id)
    if enriched and str(enriched.get("id", "")) != str(user_id):
        return enriched

    if conv_id.startswith("support-"):
        owner_id = conv_id[len("support-"):]
        if user_id and str(user_id) != owner_id:
            try:
                from app.repositories.user_repository import user_repository
                owner = await user_repository.get_by_id(owner_id)
                return {"id": owner_id, "name": _display_name(owner) if owner else "Account", "role": (owner or {}).get("role", "user")}
            except Exception:
                return {"id": owner_id, "name": "Account", "role": "user"}
        return {"id": "support", "name": "AgriConnect Support", "role": "support"}

    if conv_id.startswith("product-chat-"):
        return {"id": "agriconnect-operations", "name": "AgriConnect Operations", "role": "operations"}

    if conv_id.startswith(("pickup-route-chat-", "transfer-chat-", "facility-chat-")):
        other = next((p for p in participants if str(p.get("id") or "") != str(user_id or "")), None)
        return other or {"id": "", "name": "", "role": ""}

    if conv_id.startswith("official-"):
        owner_id = conv_id[len("official-"):]
        if user_id and str(user_id) != owner_id:
            try:
                from app.repositories.user_repository import user_repository
                owner = await user_repository.get_by_id(owner_id)
                return {"id": owner_id, "name": _display_name(owner) if owner else "Account", "role": (owner or {}).get("role", "user")}
            except Exception:
                return {"id": owner_id, "name": "Account", "role": "user"}
        return {"id": "agriconnect-official", "name": "AgriConnect Official", "role": "official"}

    # Empty counterpart means this conversation is not displayable as a
    # direct chat for the current user.
    return {"id": "", "name": "", "role": ""}


def _conversation_doc(conv_id: str, sender_id: str, sender_name: str, sender_role: str, now: datetime) -> dict:
    conv_type = _conv_type(conv_id)
    return {
        "id": conv_id,
        "conversation_type": conv_type,
        "participants": [{"id": sender_id, "name": sender_name, "role": sender_role}],
        "subject": "Delivery Updates" if conv_id.startswith("delivery-chat-") else "Chat",
        "quick_actions": QUICK_ACTIONS.get(conv_type, []),
        "last_message": None,
        "unread_count": 0,
        "status": "active",
        "created_at": now,
        "updated_at": now,
    }


async def _ensure_participant(conv: dict, sender_id: str, sender_name: str, sender_role: str) -> None:
    participants = conv.get("participants", [])
    if not any(str(p.get("id")) == str(sender_id) for p in participants):
        conv.setdefault("participants", []).append(
            {"id": sender_id, "name": sender_name, "role": sender_role}
        )
        await chat_repository.upsert_conversation(conv)


def _display_name(user: dict) -> str:
    """Friendly name for an authenticated user document."""
    first = user.get("firstName") or user.get("first_name") or ""
    last = user.get("lastName") or user.get("last_name") or ""
    return f"{first} {last}".strip() or "User"


async def _allowed_user_ids(conversation_id: str) -> set:
    """The set of user ids that may read/write a conversation.

    Implements the order-centric access-control model: a thread is only
    accessible to the participants of its linked order/RFQ, plus platform
    support for ``support-*`` threads. This prevents strangers from joining or
    spying on a conversation.
    """
    allowed = set()

    if conversation_id.startswith("delivery-chat-") or conversation_id.startswith("order-chat-"):
        try:
            order_id = conversation_id.split("-", 2)[2]
            from app.repositories.order_repository import order_repository

            order = await order_repository.get_by_id(order_id)
            if order:
                for key in ("farmerId", "customerId", "businessUserId"):
                    val = order.get(key)
                    if val:
                        allowed.add(str(val))
                delivery_partner_id = order.get("deliveryPartnerId")
                if delivery_partner_id:
                    allowed.add(str(delivery_partner_id))
                    try:
                        from app.repositories.delivery_repository import delivery_repository
                        partner_profile = await delivery_repository.get_by_id(str(delivery_partner_id))
                        if partner_profile and partner_profile.get("userId"):
                            allowed.add(str(partner_profile["userId"]))
                    except Exception as partner_error:
                        logger.debug("Delivery user ID lookup skipped: %s", partner_error)
                # Include every current facility assignment, not just the
                # original warehouse. Issue/report and dispatch roles may belong
                # to a Local Hub or a source/destination warehouse.
                facility_fields = (
                    "warehouseId", "assignedWarehouseId", "sourceWarehouseId",
                    "destinationWarehouseId", "currentWarehouseId", "localHubId",
                    "assignedHubId", "sourceHubId", "destinationHubId",
                )
                facility_ids = set()
                for field in facility_fields:
                    facility_id = order.get(field)
                    if not facility_id:
                        continue
                    facility_ref = str(facility_id)
                    allowed.add(facility_ref)
                    facility_ids.add(facility_ref)
                if order.get("warehouseManagerId"):
                    allowed.add(str(order["warehouseManagerId"]))
                try:
                    from app.services.warehouse_service import WarehouseService
                    for facility_id in facility_ids:
                        try:
                            warehouse = await WarehouseService.get_warehouse(facility_id)
                            manager_id = (warehouse or {}).get("managerId") or (warehouse or {}).get("userId")
                            if manager_id:
                                allowed.add(str(manager_id))
                        except Exception:
                            logger.debug(
                                "Warehouse manager lookup skipped for %s",
                                facility_id,
                                exc_info=True,
                            )
                except Exception:
                    logger.debug("Warehouse service lookup unavailable", exc_info=True)
        except Exception as e:
            logger.error(f"Order participant lookup failed for {conversation_id}: {e}")

    elif conversation_id.startswith("product-chat-"):
        try:
            from app.repositories.base_repository import BaseRepository
            from bson import ObjectId
            product_id = conversation_id[len("product-chat-"):]
            product_repo = BaseRepository("products")
            try:
                product = await product_repo.find_one({"_id": ObjectId(product_id), "deletedAt": None})
            except Exception:
                product = await product_repo.find_one({"id": product_id, "deletedAt": None})
            if product and product.get("farmerId"):
                allowed.add(str(product["farmerId"]))
        except Exception as e:
            logger.error(f"Product participant lookup failed for {conversation_id}: {e}")

    elif conversation_id.startswith("rfq-chat-"):
        try:
            from app.repositories.base_repository import BaseRepository
            from bson import ObjectId

            rfq_id = conversation_id[len("rfq-chat-"):]
            rfq_repo = BaseRepository("b2b_rfqs")
            offer_repo = BaseRepository("b2b_offers")
            try:
                rfq = await rfq_repo.find_one({"_id": ObjectId(rfq_id)})
            except Exception:
                rfq = None
            if rfq:
                bid = rfq.get("businessUserId")
                if bid:
                    allowed.add(str(bid))
            offers = await offer_repo.find_many({"rfqId": rfq_id, "deletedAt": None}, limit=500)
            for offer in offers or []:
                fid = offer.get("farmerId")
                if fid:
                    allowed.add(str(fid))
        except Exception as e:
            logger.error(f"RFQ participant lookup failed for {conversation_id}: {e}")

    elif conversation_id.startswith("cooperative-chat-"):
        try:
            from app.repositories.base_repository import BaseRepository
            from bson import ObjectId
            coop_id = conversation_id[len("cooperative-chat-"):]
            member_repo = BaseRepository("cooperative_members")
            members = await member_repo.find_many({"cooperativeId": ObjectId(coop_id), "status": "active", "deletedAt": None}, limit=500)
            for member in members or []:
                if member.get("userId"):
                    allowed.add(str(member["userId"]))
        except Exception as e:
            logger.error(f"Cooperative participant lookup failed for {conversation_id}: {e}")

    elif conversation_id.startswith("support-"):
        owner = conversation_id[len("support-"):]
        if owner:
            allowed.add(owner)
        # Pseudo-participant is used only for display; staff access is role-checked
        # in _can_access_conversation and never trusts client-supplied IDs.
        allowed.add("support")

    elif conversation_id.startswith("official-"):
        owner = conversation_id[len("official-"):]
        if owner:
            allowed.add(owner)
        allowed.add("agriconnect-official")

    elif conversation_id.startswith("incoming-stock-chat-"):
        try:
            from app.services.chat_event_service import _ensure_incoming_stock_conversation
            await _ensure_incoming_stock_conversation(conversation_id[len("incoming-stock-chat-"):])
            conv = await chat_repository.get_conversation(conversation_id)
            allowed.update(str(p.get("id")) for p in (conv or {}).get("participants", []) if p.get("id"))
        except Exception:
            logger.exception("Could not resolve incoming-stock participants for %s", conversation_id)

    elif conversation_id.startswith("pickup-route-chat-"):
        try:
            from app.services.chat_event_service import _ensure_pickup_route_conversation
            await _ensure_pickup_route_conversation(conversation_id[len("pickup-route-chat-"):])
            conv = await chat_repository.get_conversation(conversation_id)
            allowed.update(str(p.get("id")) for p in (conv or {}).get("participants", []) if p.get("id"))
        except Exception:
            logger.exception("Could not resolve pickup-route participants for %s", conversation_id)

    elif conversation_id.startswith("transfer-chat-"):
        try:
            from app.services.chat_event_service import _ensure_transfer_conversation
            await _ensure_transfer_conversation(conversation_id[len("transfer-chat-"):])
            conv = await chat_repository.get_conversation(conversation_id)
            allowed.update(str(p.get("id")) for p in (conv or {}).get("participants", []) if p.get("id"))
        except Exception:
            logger.exception("Could not resolve transfer participants for %s", conversation_id)

    elif conversation_id.startswith("facility-chat-"):
        try:
            from app.services.chat_event_service import _ensure_facility_conversation
            await _ensure_facility_conversation(conversation_id[len("facility-chat-"):])
            conv = await chat_repository.get_conversation(conversation_id)
            allowed.update(str(p.get("id")) for p in (conv or {}).get("participants", []) if p.get("id"))
        except Exception:
            logger.exception("Could not resolve facility participants for %s", conversation_id)

    return allowed


async def _can_access_conversation(conversation_id: str, user_id: str) -> bool:
    """Enforce the authoritative ACL for a conversation.

    Linked order, delivery, RFQ, cooperative and support threads are authorized
    against their current business record on every request. Stale participants
    cannot retain access after they are removed from the linked record.
    """
    linked_prefixes = (
        "delivery-chat-", "order-chat-", "rfq-chat-",
        "cooperative-chat-", "support-", "product-chat-", "official-",
        "pickup-route-chat-", "transfer-chat-", "facility-chat-", "incoming-stock-chat-",
    )
    if conversation_id.startswith(linked_prefixes):
        allowed = await _allowed_user_ids(conversation_id)
        if str(user_id) in {str(value) for value in allowed}:
            return True
        try:
            from app.repositories.user_repository import user_repository
            user = await user_repository.get_by_id(str(user_id))
            role = str((user or {}).get("role") or "").lower()
        except Exception:
            role = ""

        # Administrators and operations can audit contextual business threads.
        # Finance staff can see Official payment threads, not customer operations.
        if conversation_id.startswith("official-") and role in {"admin", "super_admin", "operations", "finance", "finance_admin"}:
            return True
        if role in {"admin", "super_admin", "operations"} and conversation_id.startswith((
            "order-chat-", "delivery-chat-", "rfq-chat-", "cooperative-chat-",
            "pickup-route-chat-", "transfer-chat-", "facility-chat-", "incoming-stock-chat-",
        )):
            return True
        if conversation_id.startswith("product-chat-"):
            try:
                from app.repositories.user_repository import user_repository
                user = await user_repository.get_by_id(str(user_id))
                return str((user or {}).get("role") or "").lower() in {"admin", "super_admin", "operations", "support"}
            except Exception:
                return False
        if conversation_id.startswith("support-"):
            try:
                from app.repositories.user_repository import user_repository
                user = await user_repository.get_by_id(str(user_id))
                return str((user or {}).get("role") or "").lower() in {"admin", "super_admin", "operations", "support"}
            except Exception:
                return False
        return False

    # Legacy person-to-person/demo threads are no longer valid chat targets.
    # Only the contextual prefixes above may be read or written.
    return False


async def _canonicalize_conversation_id(conversation_id: str, user_id: str) -> str:
    """Resolve a legacy delivery alias after validating access to its order."""
    conversation_id = str(conversation_id or "")
    if not conversation_id.startswith("delivery-chat-"):
        # Canonical order requests still pass through each endpoint's normal ACL
        # check. Avoid extra repository lookups on every message send/read.
        return conversation_id

    # Do not allow an unauthorised caller to trigger order-thread migration
    # merely by guessing an order id in a legacy URL.
    if not await _can_access_conversation(conversation_id, str(user_id)):
        raise HTTPException(status_code=403, detail="You don't have access to this conversation")

    order_ref = conversation_id[len("delivery-chat-"):]
    try:
        from app.services.chat_event_service import _ensure_order_conversation
        canonical_id = await _ensure_order_conversation(order_ref, delivery=True)
        if not canonical_id:
            raise HTTPException(status_code=404, detail="The linked order could not be found")
        return canonical_id
    except HTTPException:
        raise
    except Exception:
        logger.exception("Could not resolve legacy delivery conversation %s", conversation_id)
        raise HTTPException(status_code=503, detail="The order conversation is temporarily unavailable")


async def _conversation_other_ids(conversation_id: str, user_id: str) -> set[str]:
    conv = await chat_repository.get_conversation(conversation_id)
    ids: set[str] = set()
    if conv:
        ids.update(str(p.get("id")) for p in conv.get("participants", []) if p.get("id"))
    ids.update(await _allowed_user_ids(conversation_id))
    ids.discard(str(user_id))
    ids.discard("support")
    ids.discard("agriconnect-official")
    ids.discard("agriconnect-operations")
    ids.discard("")
    return ids


async def _sync_completed_conversation_archive(
    conversation_id: str,
    conversation: Optional[dict] = None,
) -> Optional[dict]:
    """Archive completed order/delivery chats after retention without deleting history."""
    if not (conversation_id.startswith("order-chat-") or conversation_id.startswith("delivery-chat-")):
        return conversation
    conv = conversation or await chat_repository.get_conversation(conversation_id)
    if not conv:
        return None
    if conv.get("status") == "archived":
        return conv

    try:
        from app.repositories.order_repository import order_repository
        order_id = conversation_id.split("-", 2)[2]
        order = await order_repository.get_by_id(order_id)
        if not order:
            return conv
        status = str(order.get("orderStatus") or order.get("status") or "").lower()
        if status not in {"delivered", "picked_up", "cancelled", "refunded"}:
            return conv

        completed_at = (
            order.get("deliveredAt") or order.get("delivered_at")
            or order.get("completedAt") or order.get("completed_at")
            or order.get("cancelledAt") or order.get("refundedAt")
            or order.get("updatedAt") or order.get("updated_at")
        )
        if isinstance(completed_at, str):
            try:
                completed_at = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
                if completed_at.tzinfo is not None:
                    completed_at = completed_at.replace(tzinfo=None)
            except ValueError:
                completed_at = None
        if not isinstance(completed_at, datetime):
            return conv

        archive_at = completed_at + timedelta(days=CHAT_RETENTION_DAYS)
        now = datetime.utcnow()
        if now < archive_at:
            if conv.get("archive_at") != archive_at:
                await chat_repository.collection.update_one(
                    {"id": conversation_id},
                    {"$set": {
                        "completed_at": completed_at,
                        "archive_at": archive_at,
                        "retention_days": CHAT_RETENTION_DAYS,
                    }},
                )
                conv["completed_at"] = completed_at
                conv["archive_at"] = archive_at
                conv["retention_days"] = CHAT_RETENTION_DAYS
            return conv

        result = await chat_repository.collection.update_one(
            {"id": conversation_id, "status": {"$ne": "archived"}},
            {"$set": {
                "status": "archived",
                "archived_at": now,
                "archive_reason": "completed_order_retention",
                "completed_at": completed_at,
                "archive_at": archive_at,
                "retention_days": CHAT_RETENTION_DAYS,
                "read_only": True,
                "updated_at": now,
            }},
        )
        if getattr(result, "modified_count", 0):
            from app.repositories.base_repository import BaseRepository
            await BaseRepository("chat_audit_events").create({
                "event_type": "conversation_auto_archived",
                "conversation_id": conversation_id,
                "order_id": order_id,
                "completed_at": completed_at,
                "archived_at": now,
                "retention_days": CHAT_RETENTION_DAYS,
                "history_retained": True,
            })
        conv.update({
            "status": "archived",
            "archived_at": now,
            "archive_reason": "completed_order_retention",
            "completed_at": completed_at,
            "archive_at": archive_at,
            "retention_days": CHAT_RETENTION_DAYS,
            "read_only": True,
        })
        return conv
    except Exception as exc:
        logger.warning("Completed conversation archive check skipped for %s: %s", conversation_id, exc)
        return conv


async def archive_expired_completed_conversations() -> Dict[str, int]:
    """Periodically archive completed order/delivery threads after retention.

    This scans the persistent conversation collection, not only the current
    user's inbox, so archive deadlines are enforced even when nobody opens
    Messages. The per-conversation update is atomic; multiple API workers may
    run the sweep safely without writing duplicate archive audit events.
    """
    query = {
        "id": {"$regex": "^(order-chat-|delivery-chat-)"},
        "status": {"$ne": "archived"},
    }
    cursor = chat_repository.collection.find(query).batch_size(200)
    checked = 0
    archived = 0
    async for conversation in cursor:
        checked += 1
        conversation_id = str(conversation.get("id") or "")
        if not conversation_id:
            continue
        was_archived = conversation.get("status") == "archived"
        updated = await _sync_completed_conversation_archive(
            conversation_id, conversation
        )
        if not was_archived and updated and updated.get("status") == "archived":
            archived += 1
    return {"checked": checked, "archived": archived}


async def _assert_chat_open_for_sending(conversation_id: str) -> None:
    """Keep completed transaction chats writable during retention, then archive."""
    conv = await _sync_completed_conversation_archive(conversation_id)
    if conv and conv.get("status") == "archived":
        raise HTTPException(status_code=403, detail="This transaction conversation is archived and read-only")
    if conv and conv.get("read_only"):
        raise HTTPException(status_code=403, detail="This transaction conversation is read-only")


async def _assert_chat_safety(conversation_id: str, user_id: str, content: str) -> dict:
    prefs = await chat_user_preferences_repository.get_for_user(user_id)
    if conversation_id in set(prefs.get("archived_conversations") or []):
        raise HTTPException(
            status_code=403,
            detail="This conversation is archived in your inbox. Restore it before sending.",
        )
    await _assert_chat_open_for_sending(conversation_id)
    for other_id in await _conversation_other_ids(conversation_id, user_id):
        if await is_blocked(user_id, other_id):
            raise HTTPException(
                status_code=403,
                detail="Messaging is unavailable because this user is blocked.",
            )
    try:
        enforce_message_rate(user_id)
    except ValueError as exc:
        raise HTTPException(status_code=429, detail=str(exc))
    result = moderate_content(content)
    repeated = await detect_repeated_unwanted(conversation_id, user_id)
    if repeated.get("flags"):
        result["flags"] = list(dict.fromkeys(result.get("flags", []) + repeated["flags"]))
        result["risk"] = "high"
    if result.get("risk") == "critical":
        await register_safety_restriction(user_id, "critical_message", "critical")
        raise HTTPException(status_code=403, detail="This message was blocked and referred to AgriConnect Safety")
    if result.get("risk") == "high":
        await register_safety_restriction(user_id, "high_risk_message", "high")
        raise HTTPException(status_code=403, detail="Messaging is temporarily restricted pending safety review")
    return result


async def _resolve_sender(
    current_user: Optional[dict],
    fallback_id: str = "user-1",
    fallback_name: str = "You",
    fallback_role: str = "customer",
) -> tuple:
    """Prefer the authenticated user identity over any client-supplied id.

    When a token is present the sender identity always comes from the token, so
    a caller can never impersonate another user. Without a token (seed demo),
    the explicit sender fields are used.
    """
    if current_user:
        return (
            str(current_user["_id"]),
            _display_name(current_user),
            current_user.get("role") or fallback_role,
        )
    return fallback_id, fallback_name, fallback_role


async def _notify_recipients(
    conversation_id: str,
    sender_id: str,
    sender_name: str,
    content: str,
    message_type: str = "text",
) -> None:
    """Send an in-app CHAT notification to everyone allowed in the thread
    except the sender (best-effort — never blocks message delivery)."""
    try:
        recipients = await _allowed_user_ids(conversation_id)
        recipients.add(str(sender_id))
        recipients.discard("support")
        recipients.discard("agriconnect-official")
        recipients.discard("")
        # Official payment/account conversations and support cases are routed
        # to real staff accounts, never to the pseudo display participants.
        try:
            from app.repositories.user_repository import user_repository
            if conversation_id.startswith("official-"):
                for staff_role in ("admin", "super_admin", "operations", "finance", "finance_admin"):
                    staff_users = await user_repository.get_users_by_role(staff_role, limit=500, is_active=True)
                    recipients.update(str(staff.get("_id")) for staff in staff_users or [] if staff.get("_id"))
            elif conversation_id.startswith("support-"):
                for staff_role in ("support", "admin", "super_admin", "operations"):
                    staff_users = await user_repository.get_users_by_role(staff_role, limit=500, is_active=True)
                    recipients.update(str(staff.get("_id")) for staff in staff_users or [] if staff.get("_id"))
            elif conversation_id.startswith("product-chat-"):
                for staff_role in ("admin", "super_admin", "operations", "support"):
                    staff_users = await user_repository.get_users_by_role(staff_role, limit=500, is_active=True)
                    recipients.update(str(staff.get("_id")) for staff in staff_users or [] if staff.get("_id"))
        except Exception:
            logger.exception("Could not resolve staff message notification recipients")
        for uid in recipients:
            if uid == sender_id:
                continue
            try:
                await NotificationService.create_in_app_notification(
                    uid,
                    NotificationType.CHAT,
                    f"New message from {sender_name}",
                    content,
                    data={
                        "conversationId": conversation_id,
                        "senderId": sender_id,
                        "messageType": message_type,
                        "targetType": "conversation",
                        "targetId": conversation_id,
                        "actionUrl": f"/messages?conversationId={conversation_id}",
                    },
                    priority=NotificationPriority.MEDIUM,
                )
            except Exception as e:
                logger.warning(f"Chat notification skipped for {uid}: {e}")
    except Exception as e:
        logger.warning(f"Chat notification broadcast failed: {e}")


def _is_websocket_closed_error(exc: Exception) -> bool:
    """Return True for normal transport disconnects, not application failures."""
    error_type = type(exc)
    module = str(getattr(error_type, "__module__", ""))
    name = str(getattr(error_type, "__name__", ""))
    if isinstance(exc, WebSocketDisconnect):
        return True
    if name in {"ConnectionClosed", "ConnectionClosedError", "ConnectionClosedOK"}:
        return True
    if module.startswith("websockets."):
        return True
    if isinstance(exc, RuntimeError):
        message = str(exc).lower()
        return any(term in message for term in (
            "close message has been sent",
            "websocket is not connected",
            "cannot call send once",
        ))
    return False


async def _safe_websocket_send_text(websocket: WebSocket, message: str) -> bool:
    """Send only while the transport is alive; return False after a disconnect."""
    try:
        await websocket.send_text(message)
        return True
    except Exception as exc:
        if _is_websocket_closed_error(exc):
            return False
        raise


async def _safe_websocket_close(
    websocket: WebSocket,
    code: int = 1000,
    reason: Optional[str] = None,
) -> bool:
    try:
        await websocket.close(code=code, reason=reason)
        return True
    except Exception as exc:
        if _is_websocket_closed_error(exc):
            return False
        raise


async def _broadcast(conv_id: str, payload: dict, exclude: Optional[WebSocket] = None) -> None:
    dead = []
    for ws in active_connections.get(conv_id, []):
        if ws == exclude:
            continue
        try:
            # Revalidate live membership for every delivery. A socket opened
            # before an order reassignment must not keep receiving private data.
            # New clients send credentials in the first WebSocket frame, not
            # the URL. Keep query-token fallback for older clients during rollout.
            token = getattr(ws.state, "access_token", None) or ws.query_params.get("token")
            if not token:
                dead.append(ws)
                continue
            try:
                from app.api.v1.auth import get_current_user as _resolve_ws_user
                connected_user = await _resolve_ws_user(token)
            except HTTPException:
                dead.append(ws)
                continue
            if not await _can_access_conversation(conv_id, str(connected_user["_id"])):
                dead.append(ws)
                await _safe_websocket_close(
                    ws, code=1008, reason="Conversation access revoked"
                )
                dead.append(ws)
                continue
            if not await _safe_websocket_send_text(ws, json.dumps(payload)):
                dead.append(ws)
        except Exception as exc:
            if _is_websocket_closed_error(exc):
                logger.debug("Removing disconnected chat socket from %s", conv_id)
            else:
                logger.exception("Chat broadcast failed for %s", conv_id)
            dead.append(ws)
    for ws in dead:
        if conv_id in active_connections and ws in active_connections[conv_id]:
            active_connections[conv_id].remove(ws)
    if conv_id in active_connections and not active_connections[conv_id]:
        del active_connections[conv_id]


def _subject_for(conv: dict) -> str:
    return conv.get("subject") or "Conversation"


# REST endpoints
@router.get("/conversations")
async def get_conversations(
    background_tasks: BackgroundTasks,
    user_id: str = Query(None),
    order_reference: Optional[str] = Query(None, min_length=1, max_length=128),
    current_user: dict = Depends(get_current_user),
):
    await _ensure_seeded()
    # Never trust a caller-supplied user_id; list only the authenticated user's threads.
    user_id = str(current_user["_id"])
    # Notification links carry an order reference. Resolve that one order
    # directly instead of building/enriching the user's entire inbox first.
    # This keeps opening a notification independent from expensive historical
    # inbox discovery and migration work.
    if order_reference:
        from bson import ObjectId
        from app.repositories.order_repository import order_repository
        from app.services.chat_event_service import _ensure_order_conversation
        order = None
        try:
            if ObjectId.is_valid(order_reference):
                order = await order_repository.get_by_id(order_reference)
            if not order:
                order = await order_repository.get_by_order_number(order_reference)
        except Exception:
            logger.exception("Could not resolve notification order reference %s", order_reference)
        if not order or not order.get("_id"):
            raise HTTPException(status_code=404, detail="The linked order was not found")
        requested_conversation_id = f"order-chat-{str(order['_id'])}"
        if not await _can_access_conversation(requested_conversation_id, user_id):
            raise HTTPException(status_code=403, detail="You don't have access to this order conversation")
        canonical_id = await _ensure_order_conversation(str(order["_id"]))
        if not canonical_id or not await _can_access_conversation(canonical_id, user_id):
            raise HTTPException(status_code=403, detail="You don't have access to this order conversation")
        conversation = await chat_repository.get_conversation(canonical_id)
        if not conversation:
            raise HTTPException(status_code=404, detail="The order conversation is not available")
        participant = await _derive_participant(conversation, user_id)
        preferences = await chat_user_preferences_repository.get_for_user(user_id)
        last_read_at = (conversation.get("last_read_by") or {}).get(user_id)
        conversation["unread_count"] = await chat_message_repository.count_unread_for_user(
            canonical_id, user_id, last_read_at
        )
        conversation["is_pinned"] = canonical_id in set(preferences.get("pinned_conversations") or [])
        conversation["is_priority"] = canonical_id in set(preferences.get("priority_conversations") or [])
        conversation["is_archived_by_me"] = canonical_id in set(preferences.get("archived_conversations") or [])
        conversation["is_archived"] = conversation.get("status") == "archived" or conversation["is_archived_by_me"]
        conversation["is_muted_by_me"] = canonical_id in set(preferences.get("muted_conversations") or [])
        attention = await chat_message_repository.get_attention_counts([canonical_id], user_id)
        counts = attention.get(canonical_id, {})
        conversation["action_required_count"] = int(counts.get("action_required_count") or 0)
        conversation["urgent_count"] = int(counts.get("urgent_count") or 0)
        conversation["needs_attention"] = bool(
            conversation["action_required_count"] or conversation["urgent_count"] or conversation["unread_count"]
        )
        conversation["participant"] = participant
        conversation.setdefault("conversation_type", "order")
        return {"status": "success", "data": [conversation]}

    # Every account gets a persistent Official and Support conversation,
    # even before their first notification or support request.
    try:
        from app.services.chat_event_service import ensure_official_conversation, ensure_support_conversation
        await ensure_official_conversation(user_id)
        await ensure_support_conversation(user_id)
    except Exception:
        logger.exception("Could not initialize role-specific Official/Support conversations")

    # Historical notification backfill can scan and mirror hundreds of rows.
    # It is idempotent and protected by a per-user lease, so run it after the
    # inbox response instead of making every notification click wait for it.
    from app.services.chat_event_service import sync_user_notification_history
    background_tasks.add_task(sync_user_notification_history, user_id)

    convs = await chat_repository.get_conversations(user_id, role=str(current_user.get("role") or "customer"))
    prefs_before_migration = {
        key: set(value)
        for key, value in (await chat_user_preferences_repository.get_for_user(user_id)).items()
    }
    # Refresh linked order threads and absorb any legacy issue threads into
    # their order conversation. Each issue remains a separate business record.
    try:
        from app.services.chat_event_service import (
            _ensure_order_conversation,
            _ensure_issue_conversation,
        )
        for item in convs:
            item_id = str(item.get("id") or "")
            if item.get("merged_into"):
                # Existing migration tombstones are not inbox entries. Their
                # per-user flags are still moved to the surviving conversation.
                if item_id.startswith("issue-chat-"):
                    canonical_id = str(item.get("merged_into") or "")
                    if canonical_id and await _can_access_conversation(canonical_id, user_id):
                        for flag in (
                            "pinned_conversations",
                            "priority_conversations",
                            "archived_conversations",
                        ):
                            if item_id in prefs_before_migration.get(flag, set()):
                                await chat_user_preferences_repository.set_flag(
                                    user_id, canonical_id, flag, True
                                )
                                await chat_user_preferences_repository.set_flag(
                                    user_id, item_id, flag, False
                                )
                continue

            if item_id.startswith(("delivery-chat-", "order-chat-")):
                # The linked order ACL is authoritative for both old and new IDs.
                if not await _can_access_conversation(item_id, user_id):
                    continue
                order_ref = item_id.split("-", 2)[2]
                canonical_id = await _ensure_order_conversation(
                    order_ref,
                    delivery=item_id.startswith("delivery-chat-"),
                )
                if canonical_id:
                    legacy_alias_id = f"delivery-chat-{order_ref}"
                    for flag in (
                        "pinned_conversations",
                        "priority_conversations",
                        "archived_conversations",
                    ):
                        source_ids = {item_id, legacy_alias_id}
                        if source_ids.intersection(prefs_before_migration.get(flag, set())):
                            await chat_user_preferences_repository.set_flag(
                                user_id, canonical_id, flag, True
                            )
                            for source_id in source_ids:
                                if source_id != canonical_id:
                                    await chat_user_preferences_repository.set_flag(
                                        user_id, source_id, flag, False
                                    )
                continue

            if item_id.startswith("issue-chat-"):
                order_ref = str(item.get("order_id") or "").strip()
                if order_ref:
                    canonical_order_id = f"order-chat-{order_ref}"
                    # Do not let stale issue participants trigger migration or gain
                    # access to an unrelated order's shared conversation.
                    if not await _can_access_conversation(canonical_order_id, user_id):
                        continue
                canonical_id = await _ensure_issue_conversation(
                    item_id[len("issue-chat-"):],
                    recipient_user_id=user_id,
                )
                if canonical_id and await _can_access_conversation(canonical_id, user_id):
                    for flag in (
                        "pinned_conversations",
                        "priority_conversations",
                        "archived_conversations",
                    ):
                        if item_id in prefs_before_migration.get(flag, set()):
                            await chat_user_preferences_repository.set_flag(
                                user_id, canonical_id, flag, True
                            )
                            await chat_user_preferences_repository.set_flag(
                                user_id, item_id, flag, False
                            )
        convs = await chat_repository.get_conversations(user_id)
    except Exception:
        logger.exception("Could not reconcile linked conversations for %s", user_id)

    attention_by_conversation = await chat_message_repository.get_attention_counts(
        [str(item.get("id") or "") for item in convs],
        user_id,
    )
    prefs = await chat_user_preferences_repository.get_for_user(user_id)
    pinned_ids = set(prefs["pinned_conversations"])
    priority_ids = set(prefs["priority_conversations"])
    archived_ids = set(prefs["archived_conversations"])
    deleted_ids = set(prefs["deleted_conversations"])
    muted_ids = set(prefs["muted_conversations"])
    # Validate and enrich independent conversations concurrently. The previous
    # serial loop performed several MongoDB round-trips per thread; users with
    # many order and operations chats could exceed the 30-second browser timeout.
    inbox_semaphore = asyncio.Semaphore(12)

    async def prepare_visible_conversation(c: dict) -> Optional[dict]:
        conversation_id = str(c.get("id") or "")
        if c.get("merged_into") or conversation_id.startswith("delivery-chat-"):
            return None
        if conversation_id in deleted_ids:
            return None
        if not conversation_id.startswith((
            "official-", "support-", "order-chat-",
            "product-chat-", "cooperative-chat-", "rfq-chat-",
            "pickup-route-chat-", "transfer-chat-", "facility-chat-", "incoming-stock-chat-",
        )):
            return None

        async with inbox_semaphore:
            if not await _can_access_conversation(conversation_id, user_id):
                return None
            current = await _sync_completed_conversation_archive(conversation_id, c) or c
            participant = await _derive_participant(current, user_id)
            if not participant.get("id") or str(participant.get("id")) == str(user_id):
                return None
            if participant.get("id") not in {"agriconnect-official", "support"}:
                if await is_blocked(user_id, str(participant["id"])):
                    return None

            last_read_at = (current.get("last_read_by") or {}).get(user_id)
            current["unread_count"] = await chat_message_repository.count_unread_for_user(
                conversation_id, user_id, last_read_at
            )
            current["is_pinned"] = conversation_id in pinned_ids
            current["is_priority"] = conversation_id in priority_ids
            current["is_archived_by_me"] = conversation_id in archived_ids
            current["is_archived"] = current.get("status") == "archived" or conversation_id in archived_ids
            current["is_muted_by_me"] = conversation_id in muted_ids
            attention = attention_by_conversation.get(conversation_id, {})
            current["action_required_count"] = int(attention.get("action_required_count") or 0)
            current["urgent_count"] = int(attention.get("urgent_count") or 0)
            current["needs_attention"] = bool(
                current["action_required_count"] or current["urgent_count"] or current["unread_count"]
            )
            current["participant"] = participant
            current.setdefault("conversation_type", _conv_type(conversation_id))
            return current

    prepared = await asyncio.gather(*(prepare_visible_conversation(item) for item in convs))
    visible = [item for item in prepared if item is not None]
    visible.sort(key=lambda item: item.get("updated_at") or datetime.min, reverse=True)
    return {"status": "success", "data": visible}


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: str,
    current_user: dict = Depends(get_current_user),
):
    await _ensure_seeded()
    conversation_id = await _canonicalize_conversation_id(conversation_id, str(current_user["_id"]))
    conv = await chat_repository.get_conversation(conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if not await _can_access_conversation(conversation_id, str(current_user["_id"])):
        raise HTTPException(status_code=403, detail="You don't have access to this conversation")
    conv["participant"] = await _derive_participant(conv, str(current_user["_id"]) if current_user else None)
    conv.setdefault("conversation_type", _conv_type(conv.get("id", "")))
    return {"status": "success", "data": conv}


@router.get("/conversations/{conversation_id}/messages")
async def get_messages(
    conversation_id: str,
    current_user: dict = Depends(get_current_user),
):
    await _ensure_seeded()
    conversation_id = await _canonicalize_conversation_id(conversation_id, str(current_user["_id"]))
    if not await _can_access_conversation(conversation_id, str(current_user["_id"])):
        raise HTTPException(status_code=403, detail="You don't have access to this conversation")
    await _sync_completed_conversation_archive(
        conversation_id, await chat_repository.get_conversation(conversation_id)
    )
    if conversation_id.startswith("order-chat-"):
        try:
            from app.services.chat_event_service import sync_order_notification_history
            order_ref = conversation_id[len("order-chat-"):]
            await sync_order_notification_history(
                str(current_user["_id"]),
                order_ref,
            )
        except Exception:
            # Historical sync is best-effort; existing messages must remain available.
            logger.exception(
                "Could not sync order notification history for %s",
                conversation_id,
            )
    msgs = await chat_message_repository.get_messages(conversation_id)
    user_id = str(current_user["_id"])
    for message in msgs:
        message["is_pinned_by_me"] = user_id in (message.get("pinned_by") or [])
    return {"status": "success", "data": msgs}



class ConversationPreferencesRequest(BaseModel):
    pinned: Optional[bool] = None
    priority: Optional[bool] = None
    archived: Optional[bool] = None


class MessagePinRequest(BaseModel):
    pinned: bool = True


class MessagePriorityRequest(BaseModel):
    priority: Literal["normal", "high"] = "high"


class MessageActionResponseRequest(BaseModel):
    response: Literal["accepted", "rejected", "confirmed", "problem_reported"]
    note: Optional[str] = Field(default=None, max_length=1000)


async def _write_chat_audit_event(
    event_type: str,
    conversation_id: str,
    user_id: str,
    **metadata: Any,
) -> None:
    try:
        from app.repositories.base_repository import BaseRepository
        await BaseRepository("chat_audit_events").create({
            "event_type": event_type,
            "conversation_id": conversation_id,
            "actor_user_id": user_id,
            "metadata": metadata,
            "created_at": datetime.utcnow(),
        })
    except Exception:
        logger.exception("Could not write chat audit event %s", event_type)


@router.post("/conversations/{conversation_id}/preferences")
async def update_conversation_preferences(
    conversation_id: str,
    body: ConversationPreferencesRequest,
    current_user: dict = Depends(get_current_user),
):
    user_id = str(current_user["_id"])
    conversation_id = await _canonicalize_conversation_id(conversation_id, user_id)
    if not await _can_access_conversation(conversation_id, user_id):
        raise HTTPException(status_code=403, detail="You don't have access to this conversation")
    if body.pinned is None and body.priority is None and body.archived is None:
        raise HTTPException(status_code=400, detail="At least one preference is required")
    if body.pinned is not None:
        ok = await chat_user_preferences_repository.set_flag(
            user_id, conversation_id, "pinned_conversations", body.pinned
        )
        if not ok:
            raise HTTPException(status_code=500, detail="Could not update pinned conversation")
    if body.priority is not None:
        ok = await chat_user_preferences_repository.set_flag(
            user_id, conversation_id, "priority_conversations", body.priority
        )
        if not ok:
            raise HTTPException(status_code=500, detail="Could not update conversation priority")
    if body.archived is not None:
        ok = await chat_user_preferences_repository.set_flag(
            user_id, conversation_id, "archived_conversations", body.archived
        )
        if not ok:
            raise HTTPException(status_code=500, detail="Could not update archived conversation state")
    await _write_chat_audit_event(
        "conversation_preferences_updated",
        conversation_id,
        user_id,
        pinned=body.pinned,
        priority=body.priority,
        archived=body.archived,
    )
    prefs = await chat_user_preferences_repository.get_for_user(user_id)
    return {
        "status": "success",
        "data": {
            "pinned": conversation_id in prefs["pinned_conversations"],
            "priority": conversation_id in prefs["priority_conversations"],
            "archived": conversation_id in prefs["archived_conversations"],
            "muted": conversation_id in prefs["muted_conversations"],
            "deleted": conversation_id in prefs["deleted_conversations"],
        },
    }


@router.post("/conversations/{conversation_id}/mute")
async def mute_conversation(
    conversation_id: str,
    body: dict,
    current_user: dict = Depends(get_current_user),
):
    user_id = str(current_user["_id"])
    conversation_id = await _canonicalize_conversation_id(conversation_id, user_id)
    if not await _can_access_conversation(conversation_id, user_id):
        raise HTTPException(status_code=403, detail="You don't have access to this conversation")
    muted = bool(body.get("muted", True))
    if not await chat_user_preferences_repository.set_flag(
        user_id, conversation_id, "muted_conversations", muted
    ):
        raise HTTPException(status_code=500, detail="Could not update mute preference")
    await _write_chat_audit_event(
        "conversation_muted" if muted else "conversation_unmuted",
        conversation_id,
        user_id,
    )
    return {"status": "success", "data": {"conversation_id": conversation_id, "muted": muted}}


@router.delete("/conversations/{conversation_id}")
async def delete_conversation_for_me(
    conversation_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Hide a conversation only from the requesting user's inbox; retain all records."""
    user_id = str(current_user["_id"])
    conversation_id = await _canonicalize_conversation_id(conversation_id, user_id)
    if not await _can_access_conversation(conversation_id, user_id):
        raise HTTPException(status_code=403, detail="You don't have access to this conversation")
    if not await chat_user_preferences_repository.set_flag(
        user_id, conversation_id, "deleted_conversations", True
    ):
        raise HTTPException(status_code=500, detail="Could not delete conversation from your inbox")
    await _write_chat_audit_event(
        "conversation_hidden_for_user",
        conversation_id,
        user_id,
        retention="soft_delete",
    )
    return {"status": "success", "data": {"conversation_id": conversation_id, "deleted": True}}


@router.post("/messages/{message_id}/pin")
async def pin_message(
    message_id: str,
    body: MessagePinRequest,
    current_user: dict = Depends(get_current_user),
):
    user_id = str(current_user["_id"])
    message = await chat_message_repository.find_one({"id": message_id})
    if not message and len(message_id) == 24:
        try:
            from bson import ObjectId
            message = await chat_message_repository.find_one({"_id": ObjectId(message_id)})
        except Exception:
            message = None
    if not message:
        raise HTTPException(status_code=404, detail="Message not found")
    conversation_id = str(message.get("conversation_id") or "")
    if not await _can_access_conversation(conversation_id, user_id):
        raise HTTPException(status_code=403, detail="You don't have access to this message")
    operator = "$addToSet" if body.pinned else "$pull"
    await chat_message_repository.collection.update_one(
        {"_id": message.get("_id")},
        {operator: {"pinned_by": user_id}},
    )
    await _write_chat_audit_event(
        "message_pinned" if body.pinned else "message_unpinned",
        conversation_id,
        user_id,
        message_id=message_id,
    )
    return {"status": "success", "data": {"message_id": message_id, "pinned": body.pinned}}


@router.post("/messages/{message_id}/priority")
async def set_message_priority(
    message_id: str,
    body: MessagePriorityRequest,
    current_user: dict = Depends(get_current_user),
):
    user_id = str(current_user["_id"])
    message = await chat_message_repository.find_one({"id": message_id})
    if not message and len(message_id) == 24:
        try:
            from bson import ObjectId
            message = await chat_message_repository.find_one({"_id": ObjectId(message_id)})
        except Exception:
            message = None
    if not message:
        raise HTTPException(status_code=404, detail="Message not found")
    conversation_id = str(message.get("conversation_id") or "")
    if not await _can_access_conversation(conversation_id, user_id):
        raise HTTPException(status_code=403, detail="You don't have access to this message")

    priority = body.priority
    await chat_message_repository.collection.update_one(
        {"_id": message.get("_id")},
        {"$set": {
            "priority": priority,
            "priority_set_by": user_id,
            "priority_set_at": datetime.utcnow(),
        }},
    )
    await _write_chat_audit_event(
        "message_priority_updated", conversation_id, user_id,
        message_id=message_id, priority=priority,
    )
    updated = await chat_message_repository.find_one({"_id": message.get("_id")})
    if updated:
        updated["id"] = str(updated.get("id") or updated.get("_id"))
        updated["is_pinned_by_me"] = user_id in (updated.get("pinned_by") or [])
        await _broadcast(conversation_id, {
            "type": "message_updated", "data": updated, "conversation_id": conversation_id,
        })
    return {"status": "success", "data": {"message_id": message_id, "priority": priority}}


@router.post("/messages/{message_id}/action-response")
async def respond_to_quick_action(
    message_id: str,
    body: MessageActionResponseRequest,
    current_user: dict = Depends(get_current_user),
):
    """Record one participant's response to a structured chat action."""
    user_id = str(current_user["_id"])
    message = await chat_message_repository.find_one({"id": message_id})
    if not message and len(message_id) == 24:
        try:
            from bson import ObjectId
            message = await chat_message_repository.find_one({"_id": ObjectId(message_id)})
        except Exception:
            message = None
    if not message:
        raise HTTPException(status_code=404, detail="Message not found")

    conversation_id = str(message.get("conversation_id") or "")
    if not await _can_access_conversation(conversation_id, user_id):
        raise HTTPException(status_code=403, detail="You don't have access to this action")
    if message.get("message_type") != "quick_action" or message.get("action") not in ACTION_RESPONSE_REQUIRED_KEYS:
        raise HTTPException(status_code=400, detail="This message does not require an interactive response")
    if str(message.get("sender_id")) == user_id:
        raise HTTPException(status_code=403, detail="The action sender cannot respond to their own request")
    if message.get("action_status") != "pending":
        raise HTTPException(status_code=409, detail="This action has already been answered")

    response_labels = {
        "accepted": "Accepted", "rejected": "Rejected",
        "confirmed": "Confirmed", "problem_reported": "Problem reported",
    }
    response_at = datetime.utcnow()
    result = await chat_message_repository.collection.update_one(
        {
            "_id": message.get("_id"),
            "sender_id": {"$ne": user_id},
            "action_status": "pending",
        },
        {"$set": {
            "action_status": body.response,
            "action_response_by": user_id,
            "action_response_name": _display_name(current_user),
            "action_response_at": response_at,
            "action_response_note": (body.note or "").strip() or None,
        }},
    )
    if not getattr(result, "modified_count", 0):
        raise HTTPException(status_code=409, detail="This action has already been answered")

    updated = await chat_message_repository.find_one({"_id": message.get("_id")})
    if not updated:
        raise HTTPException(status_code=500, detail="Could not reload the action response")
    updated["id"] = str(updated.get("id") or updated.get("_id"))
    updated["is_pinned_by_me"] = user_id in (updated.get("pinned_by") or [])
    await _write_chat_audit_event(
        "quick_action_responded", conversation_id, user_id,
        message_id=message_id, action=message.get("action"), response=body.response,
    )
    response_message = f'{response_labels[body.response]} {str(message.get("action") or "request").replace("_", " ")}'
    if body.note and body.note.strip():
        response_message += f": {body.note.strip()[:1000]}"
    await _notify_recipients(
        conversation_id, user_id, _display_name(current_user),
        response_message, "quick_action_response",
    )
    await _broadcast(conversation_id, {
        "type": "message_updated", "data": updated, "conversation_id": conversation_id,
    })
    return {"status": "success", "data": updated}


class BlockRequest(BaseModel):
    other_user_id: str
    reason: Optional[str] = None


class ReportRequest(BaseModel):
    other_user_id: str
    reason: str
    message_id: Optional[str] = None
    details: Optional[str] = None


@router.post("/conversations/{conversation_id}/block")
async def block_conversation_user(
    conversation_id: str,
    body: BlockRequest,
    current_user: dict = Depends(get_current_user),
):
    user_id = str(current_user["_id"])
    conversation_id = await _canonicalize_conversation_id(conversation_id, user_id)
    if not await _can_access_conversation(conversation_id, user_id):
        raise HTTPException(status_code=403, detail="You don't have access to this conversation")
    if not body.other_user_id or str(body.other_user_id) == user_id:
        raise HTTPException(status_code=400, detail="Invalid user to block")
    await block_user(user_id, str(body.other_user_id), body.reason)
    return {"status": "success", "data": {"blocked": True}}


@router.post("/conversations/{conversation_id}/unblock")
async def unblock_conversation_user(
    conversation_id: str,
    body: BlockRequest,
    current_user: dict = Depends(get_current_user),
):
    user_id = str(current_user["_id"])
    conversation_id = await _canonicalize_conversation_id(conversation_id, user_id)
    if not await _can_access_conversation(conversation_id, user_id):
        raise HTTPException(status_code=403, detail="You don't have access to this conversation")
    await unblock_user(user_id, str(body.other_user_id))
    return {"status": "success", "data": {"blocked": False}}


@router.post("/conversations/{conversation_id}/report")
async def report_conversation_user(
    conversation_id: str,
    body: ReportRequest,
    current_user: dict = Depends(get_current_user),
):
    user_id = str(current_user["_id"])
    conversation_id = await _canonicalize_conversation_id(conversation_id, user_id)
    if not await _can_access_conversation(conversation_id, user_id):
        raise HTTPException(status_code=403, detail="You don't have access to this conversation")
    if not body.other_user_id or str(body.other_user_id) == user_id:
        raise HTTPException(status_code=400, detail="Invalid user to report")
    conversation_users = await _conversation_other_ids(conversation_id, user_id)
    if str(body.other_user_id) not in conversation_users:
        raise HTTPException(status_code=403, detail="You can only report a participant in this conversation")
    report = await create_report(
        reporter_id=user_id,
        reported_id=str(body.other_user_id),
        conversation_id=conversation_id,
        reason=body.reason,
        message_id=body.message_id,
        details=body.details,
    )
    return {"status": "success", "data": report}


@router.get("/conversations/{conversation_id}/safety")
async def conversation_safety(
    conversation_id: str,
    current_user: dict = Depends(get_current_user),
):
    user_id = str(current_user["_id"])
    conversation_id = await _canonicalize_conversation_id(conversation_id, user_id)
    if not await _can_access_conversation(conversation_id, user_id):
        raise HTTPException(status_code=403, detail="You don't have access to this conversation")
    participant = await _derive_participant(
        await chat_repository.get_conversation(conversation_id) or {"id": conversation_id},
        user_id,
    )
    other_id = str(participant.get("id") or "")
    return {
        "status": "success",
        "data": {
            "blocked": bool(other_id and await is_blocked(user_id, other_id)),
            "other_user_id": other_id,
        },
    }


@router.post("/messages")
async def send_message(
    body: MessageSend,
    current_user: dict = Depends(get_current_user),
):
    await _ensure_seeded()
    now = datetime.utcnow()
    conv_id = await _canonicalize_conversation_id(body.conversation_id, str(current_user["_id"]))

    sender_id, sender_name, sender_role = await _resolve_sender(
        current_user,
        body.sender_id,
        body.sender_name,
        body.sender_role,
    )
    if not await _can_access_conversation(conv_id, sender_id):
        raise HTTPException(status_code=403, detail="You don't have access to this conversation")
    if await is_restricted(sender_id):
        raise HTTPException(status_code=403, detail="Messaging access is temporarily restricted pending safety review")
    moderation = await _assert_chat_safety(conv_id, sender_id, body.content)
    if moderation.get("risk") == "critical":
        await register_safety_restriction(sender_id, "critical_message", "critical")
        raise HTTPException(status_code=403, detail="This message was blocked and referred to AgriConnect Safety")
    if moderation.get("risk") == "high":
        await register_safety_restriction(sender_id, "high_risk_message", "high")
        raise HTTPException(status_code=403, detail="Messaging is temporarily restricted pending safety review")
    if not body.content.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    if len(body.content) > 5000:
        raise HTTPException(status_code=400, detail="Message is too long (maximum 5000 characters)")

    if not conv_id.startswith((
        "official-", "support-", "order-chat-", "delivery-chat-",
        "product-chat-", "cooperative-chat-", "rfq-chat-",
        "pickup-route-chat-", "transfer-chat-", "facility-chat-", "incoming-stock-chat-",
    )):
        raise HTTPException(status_code=403, detail="Only Official, Support and AgriConnect business-context conversations can receive messages")
    conv = await chat_repository.get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found. Open the linked AgriConnect workflow first.")
    await _ensure_participant(conv, sender_id, sender_name, sender_role)

    saved = await chat_message_repository.add_message({
        "conversation_id": conv_id,
        "sender_id": sender_id,
        "sender_name": sender_name,
        "sender_role": sender_role,
        "content": body.content,
        "message_type": body.message_type,
        "action": body.action,
        "attachments": body.attachments,
        "location": body.location,
        "created_at": now,
    })
    if not saved:
        raise HTTPException(status_code=500, detail="Failed to save message")
    # If the conversation currently has an active recipient connection,
    # expose a delivered receipt. Read receipts are written by the read endpoint.
    if conv_id in active_connections and active_connections[conv_id]:
        saved["delivered_at"] = now
        await chat_message_repository.collection.update_one(
            {"id": str(saved.get("id", ""))},
            {"$set": {"delivered_at": now}},
        )
    await record_moderation_event(conv_id, sender_id, str(saved.get("id", "")), moderation)

    await chat_repository.update_last_message(conv_id, {
        "content": body.content,
        "sender_name": sender_name,
        "created_at": now,
    })

    await _notify_recipients(conv_id, sender_id, sender_name, body.content, body.message_type)
    await _broadcast(conv_id, {"type": "new_message", "data": saved, "conversation_id": conv_id})

    return {"status": "success", "data": saved}


@router.post("/messages/quick-action")
async def send_quick_action(
    body: QuickActionSend,
    current_user: dict = Depends(get_current_user),
):
    """Send a validated quick-action message (structured, not free text)."""
    await _ensure_seeded()
    now = datetime.utcnow()
    conv_id = await _canonicalize_conversation_id(body.conversation_id, str(current_user["_id"]))

    sender_id, sender_name, sender_role = await _resolve_sender(
        current_user,
        body.sender_id,
        body.sender_name,
        body.sender_role,
    )
    if not await _can_access_conversation(conv_id, sender_id):
        raise HTTPException(status_code=403, detail="You don't have access to this conversation")
    if await is_restricted(sender_id):
        raise HTTPException(status_code=403, detail="Messaging access is temporarily restricted pending safety review")

    conv = await chat_repository.get_conversation(conv_id)
    if not conv:
        conv = _conversation_doc(conv_id, sender_id, sender_name, sender_role, now)
        await chat_repository.upsert_conversation(conv)
    else:
        await _ensure_participant(conv, sender_id, sender_name, sender_role)

    conv_type = str(conv.get("conversation_type") or _conv_type(conv_id))
    if conv_id.startswith("delivery-chat-"):
        conv_type = "delivery"
    elif conv_id.startswith("order-chat-"):
        conv_type = "order"
    registry = _quick_actions_for_role(conv_type, sender_role)
    action_def = next((a for a in registry if a["key"] == body.action), None)
    if action_def is None:
        raise HTTPException(status_code=400, detail=f"Unknown quick action: {body.action}")
    await _assert_chat_open_for_sending(conv_id)
    if await is_restricted(sender_id):
        raise HTTPException(status_code=403, detail="Messaging access is temporarily restricted pending safety review")
    moderation = await _assert_chat_safety(conv_id, sender_id, action_def["message"])

    requires_response = action_def["key"] in ACTION_RESPONSE_REQUIRED_KEYS
    action_priority = "high" if action_def["key"] in URGENT_ACTION_KEYS else "normal"
    saved = await chat_message_repository.add_message({
        "conversation_id": conv_id,
        "sender_id": sender_id,
        "sender_name": sender_name,
        "sender_role": sender_role,
        "content": action_def["message"],
        "message_type": "quick_action",
        "action": action_def["key"],
        "action_status": "pending" if requires_response else None,
        "priority": action_priority,
        "attachments": [],
        "location": None,
        "created_at": now,
    })
    if not saved:
        raise HTTPException(status_code=500, detail="Failed to save message")
    await record_moderation_event(conv_id, sender_id, str(saved.get("id", "")), moderation)

    await chat_repository.update_last_message(conv_id, {
        "content": action_def["message"],
        "sender_name": sender_name,
        "created_at": now,
    })

    await _notify_recipients(conv_id, sender_id, sender_name, action_def["message"], "quick_action")
    await _broadcast(conv_id, {"type": "new_message", "data": saved, "conversation_id": conv_id})
    return {"status": "success", "data": saved}


@router.get("/safety/reports")
async def safety_reports(
    current_user: dict = Depends(require_role("admin")),
):
    from app.repositories.base_repository import BaseRepository
    reports = await BaseRepository("chat_reports").find_many({"status": "pending"}, limit=200)
    return {"status": "success", "data": reports or []}


@router.post("/safety/reports/{report_id}/resolve")
async def resolve_safety_report(
    report_id: str,
    action: str = Query("reviewed"),
    current_user: dict = Depends(require_role("admin")),
):
    from app.repositories.base_repository import BaseRepository
    from bson import ObjectId
    repo = BaseRepository("chat_reports")
    try:
        key = {"_id": ObjectId(report_id)}
    except Exception:
        key = {"id": report_id}
    report = await repo.find_one(key)
    await repo.update(key, {
        "status": "resolved",
        "moderator_action": action,
        "reviewed_by": str(current_user["_id"]),
        "reviewed_at": datetime.utcnow(),
    })
    if action == "restrict" and report and report.get("reported_id"):
        await register_safety_restriction(str(report["reported_id"]), "moderator_action", "high")
    return {"status": "success", "data": {"report_id": report_id, "status": "resolved", "action": action}}


class AppealRequest(BaseModel):
    reason: str = Field(min_length=10, max_length=2000)


@router.post("/safety/appeal")
async def submit_safety_appeal(
    body: AppealRequest,
    current_user: dict = Depends(get_current_user),
):
    from app.repositories.base_repository import BaseRepository
    repo = BaseRepository("chat_appeals")
    doc = {
        "user_id": str(current_user["_id"]),
        "reason": body.reason,
        "status": "pending",
        "created_at": datetime.utcnow(),
    }
    inserted = await repo.create(doc)
    return {"status": "success", "data": {**doc, "id": str(inserted) if inserted else None}}


@router.get("/quick-actions")
async def get_quick_actions(
    conversation_type: str = Query("delivery"),
    conversation_id: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """List contextual quick responses only for an authorized conversation."""
    if conversation_id:
        conversation_id = await _canonicalize_conversation_id(conversation_id, str(current_user["_id"]))
        if not await _can_access_conversation(conversation_id, str(current_user["_id"])):
            raise HTTPException(status_code=403, detail="You don't have access to this conversation")
        conv = await chat_repository.get_conversation(conversation_id)
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        if conversation_id.startswith("delivery-chat-"):
            conversation_type = "delivery"
        elif conversation_id.startswith("order-chat-"):
            conversation_type = "order"
        else:
            conversation_type = str(conv.get("conversation_type") or _conv_type(conversation_id))
    actions = _quick_actions_for_role(conversation_type, current_user.get("role"))
    return {"status": "success", "data": actions}


@router.post("/conversations/{conversation_id}/read")
async def mark_conversation_read(
    conversation_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Mark a conversation as read for the current user."""
    await _ensure_seeded()
    conversation_id = await _canonicalize_conversation_id(conversation_id, str(current_user["_id"]))
    conv = await chat_repository.get_conversation(conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    user_id = str(current_user["_id"])
    if not await _can_access_conversation(conversation_id, user_id):
        raise HTTPException(status_code=403, detail="You don't have access to this conversation")
    reader_id = user_id
    await chat_repository.mark_read(conversation_id, reader_id)
    read_at = datetime.utcnow()
    await chat_message_repository.collection.update_many(
        {
            "conversation_id": conversation_id,
            "sender_id": {"$ne": reader_id},
        },
        {
            "$addToSet": {"read_by": reader_id},
            "$set": {"read_at": read_at},
        },
    )

    # Keep the legacy notification record's read state aligned with Messages.
    # Only private notification IDs stored on this user's mirrored chat events
    # are updated; shared workflow events intentionally have no recipient ID.
    try:
        from bson import ObjectId
        from app.repositories.notification_repository import notification_repository
        from app.schemas.notification import NotificationStatus

        source_ids = await chat_message_repository.collection.distinct(
            "notification.sourceNotificationId",
            {"conversation_id": conversation_id},
        )
        notification_ids = [
            ObjectId(str(value))
            for value in source_ids
            if value and ObjectId.is_valid(str(value))
        ]
        if notification_ids:
            await notification_repository.collection.update_many(
                {
                    "_id": {"$in": notification_ids},
                    "userId": ObjectId(user_id),
                    "deletedAt": None,
                },
                {
                    "$set": {
                        "isRead": True,
                        "readAt": read_at,
                        "status": NotificationStatus.READ.value,
                        "updatedAt": read_at,
                    }
                },
            )
    except Exception:
        # Chat reading must still succeed if a legacy notification cannot be
        # reconciled. The next inbox sync can retry without losing the event.
        logger.exception(
            "Could not synchronize notification read state for conversation %s",
            conversation_id,
        )

    return {"status": "success", "data": {"conversation_id": conversation_id, "unread_count": 0}}


@router.post("/messages/location")
async def share_location(
    body: LocationShare,
    current_user: dict = Depends(get_current_user),
):
    """Share a controlled location (farm pickup / delivery meeting point).

    Only a point, never the farmer's permanent home address. Stored as a
    structured ``location`` message that the UI can render on a map.
    """
    await _ensure_seeded()
    now = datetime.utcnow()
    conv_id = await _canonicalize_conversation_id(body.conversation_id, str(current_user["_id"]))

    sender_id, sender_name, sender_role = await _resolve_sender(
        current_user,
        body.sender_id,
        body.sender_name,
        body.sender_role,
    )
    if not await _can_access_conversation(conv_id, sender_id):
        raise HTTPException(status_code=403, detail="You don't have access to this conversation")

    conv = await chat_repository.get_conversation(conv_id)
    if not conv:
        conv = _conversation_doc(conv_id, sender_id, sender_name, sender_role, now)
        await chat_repository.upsert_conversation(conv)
    else:
        await _ensure_participant(conv, sender_id, sender_name, sender_role)

    kind_label = {
        "pickup": "Farm Pickup Location",
        "delivery": "Delivery Meeting Point",
    }.get(body.share_kind, body.label or "Shared Location")
    if body.share_kind not in {"pickup", "delivery", "custom"}:
        raise HTTPException(status_code=400, detail="Invalid location sharing type")
    moderation = await _assert_chat_safety(conv_id, sender_id, kind_label)
    content = f"📍 {kind_label}"
    location = {
        "kind": body.share_kind,
        "label": kind_label,
        "latitude": body.latitude,
        "longitude": body.longitude,
    }

    saved = await chat_message_repository.add_message({
        "conversation_id": conv_id,
        "sender_id": sender_id,
        "sender_name": sender_name,
        "sender_role": sender_role,
        "content": content,
        "message_type": "location",
        "action": f"share_{body.share_kind}_location",
        "attachments": [],
        "location": location,
        "created_at": now,
    })
    if not saved:
        raise HTTPException(status_code=500, detail="Failed to save message")

    await chat_repository.update_last_message(conv_id, {
        "content": content,
        "sender_name": sender_name,
        "created_at": now,
    })

    await _notify_recipients(conv_id, sender_id, sender_name, content, "location")
    await _broadcast(conv_id, {"type": "new_message", "data": saved, "conversation_id": conv_id})
    return {"status": "success", "data": saved}


@router.get("/messages/attachment/{filename}")
async def get_chat_attachment(
    filename: str,
    current_user: dict = Depends(get_current_user),
):
    """Serve a chat attachment only to an authorized conversation participant."""
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid attachment name")
    message = await chat_message_repository.find_one({
        "attachments.url": f"/chat/messages/attachment/{filename}",
    })
    if not message:
        raise HTTPException(status_code=404, detail="Attachment not found")
    conversation_id = str(message.get("conversation_id") or "")
    if not await _can_access_conversation(conversation_id, str(current_user["_id"])):
        raise HTTPException(status_code=403, detail="You don't have access to this attachment")
    filepath = os.path.join(os.path.dirname(settings.UPLOAD_DIR), "chat_private", filename)
    if not os.path.isfile(filepath):
        raise HTTPException(status_code=404, detail="Attachment file not found")
    return FileResponse(filepath, filename=filename)


@router.post("/messages/attachment")
async def upload_and_send_attachment(
    conversation_id: str = Query(...),
    file: UploadFile = File(...),
    caption: str = Form(""),
    sender_id: str = Form("user-1"),
    sender_name: str = Form("You"),
    sender_role: str = Form("customer"),
    current_user: dict = Depends(get_current_user),
):
    """Upload an image/PDF and attach it to a conversation message.

    Files are validated by magic bytes and stored under the platform uploads
    directory; the URL is served from ``/uploads``. The attachment becomes part
    of the official chat record (and can later be promoted to order evidence).
    """
    from app.utils.file_security import validate_upload, scan_for_malware, UploadValidationError

    conversation_id = await _canonicalize_conversation_id(conversation_id, str(current_user["_id"]))
    sender_id, sender_name, sender_role = await _resolve_sender(
        current_user,
        sender_id,
        sender_name,
        sender_role,
    )
    if not await _can_access_conversation(conversation_id, sender_id):
        raise HTTPException(status_code=403, detail="You don't have access to this conversation")
    if await is_restricted(sender_id):
        raise HTTPException(status_code=403, detail="Messaging access is temporarily restricted pending safety review")
    prefs = await chat_user_preferences_repository.get_for_user(sender_id)
    if conversation_id in set(prefs.get("archived_conversations") or []):
        raise HTTPException(status_code=403, detail="Restore this conversation before sending attachments")
    await _assert_chat_open_for_sending(conversation_id)
    enforce_message_rate(sender_id)

    upload_dir = os.path.join(os.path.dirname(settings.UPLOAD_DIR), "chat_private")
    os.makedirs(upload_dir, exist_ok=True)
    content_bytes = await file.read()
    try:
        ext = validate_upload(
            file.filename or "file",
            content_bytes,
            content_type=file.content_type,
            max_bytes=settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024,
        )
    except UploadValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    try:
        scan_for_malware(content_bytes)
    except UploadValidationError as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    filename = f"chat-{uuid.uuid4().hex}{ext}"
    filepath = os.path.join(upload_dir, filename)
    with open(filepath, "wb") as f:
        f.write(content_bytes)

    url = f"/chat/messages/attachment/{filename}"
    now = datetime.utcnow()
    conv = await chat_repository.get_conversation(conversation_id)
    if not conv:
        conv = _conversation_doc(conversation_id, sender_id, sender_name, sender_role, now)
        await chat_repository.upsert_conversation(conv)
    else:
        await _ensure_participant(conv, sender_id, sender_name, sender_role)

    media_type = (
        "image" if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif")
        else "video" if ext in (".mp4", ".webm", ".mov")
        else "document"
    )
    display_name = os.path.basename((file.filename or "attachment").replace("\\", "/"))[:160]
    attachment = {"type": media_type, "url": url, "name": display_name}
    saved = await chat_message_repository.add_message({
        "conversation_id": conversation_id,
        "sender_id": sender_id,
        "sender_name": sender_name,
        "sender_role": sender_role,
        "content": caption or "📎 Attachment",
        "message_type": "attachment",
        "action": "attach_file",
        "attachments": [attachment],
        "location": None,
        "created_at": now,
    })
    if not saved:
        raise HTTPException(status_code=500, detail="Failed to save message")

    await chat_repository.update_last_message(conversation_id, {
        "content": caption or "📎 Attachment",
        "sender_name": sender_name,
        "created_at": now,
    })

    await _notify_recipients(conversation_id, sender_id, sender_name, caption or "Sent an attachment", "attachment")
    await _broadcast(conversation_id, {"type": "new_message", "data": saved, "conversation_id": conversation_id})
    return {"status": "success", "data": saved}


@router.post("/threads/order")
async def create_order_thread(
    body: OrderThreadCreate,
    current_user: dict = Depends(get_current_user),
):
    """Create or open an order-linked conversation (customer <-> farmer)."""
    await _ensure_seeded()
    if str(current_user["_id"]) not in (body.customer_id, body.farmer_id):
        raise HTTPException(status_code=403, detail="You are not part of this order")
    allowed = await _allowed_user_ids(f"order-chat-{body.order_id}")
    requested = {str(body.customer_id), str(body.farmer_id)}
    if not requested.issubset(allowed):
        raise HTTPException(status_code=403, detail="Conversation participants do not match the order")
    from app.services.chat_event_service import _ensure_order_conversation
    conv_id = await _ensure_order_conversation(body.order_id, delivery=False)
    if not conv_id:
        raise HTTPException(status_code=404, detail="Order not found")
    conv = await chat_repository.get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=500, detail="Could not create the order conversation")
    conv["participant"] = await _derive_participant(conv, str(current_user["_id"]))
    return {"status": "success", "data": conv}


@router.post("/threads/delivery")
async def create_delivery_thread(
    body: OrderThreadCreate,
    current_user: dict = Depends(get_current_user),
):
    """Create or open a delivery-linked conversation (farmer <-> delivery partner)."""
    await _ensure_seeded()
    mine = {body.farmer_id, body.customer_id, body.delivery_partner_id or ""}
    if str(current_user["_id"]) not in mine:
        raise HTTPException(status_code=403, detail="You are not part of this order")
    allowed = await _allowed_user_ids(f"delivery-chat-{body.order_id}")
    requested = {str(body.farmer_id), str(body.customer_id)}
    if body.delivery_partner_id:
        requested.add(str(body.delivery_partner_id))
    if not requested.issubset(allowed):
        raise HTTPException(status_code=403, detail="Conversation participants do not match the order")
    now = datetime.utcnow()
    # Backward-compatible delivery-thread creation now opens the order's
    # canonical conversation. Delivery updates and customer/farmer messages
    # therefore share one history for this order.
    from app.services.chat_event_service import _ensure_order_conversation
    canonical_id = await _ensure_order_conversation(body.order_id, delivery=True)
    if not canonical_id:
        raise HTTPException(status_code=404, detail="Order not found")
    conv = await chat_repository.get_conversation(canonical_id)
    if not conv:
        raise HTTPException(status_code=500, detail="Could not create the order conversation")
    conv["participant"] = await _derive_participant(conv, str(current_user["_id"]))
    return {"status": "success", "data": conv}


@router.post("/threads/rfq")
async def create_rfq_thread(
    body: RfqThreadCreate,
    current_user: dict = Depends(get_current_user),
):
    """Create or open an RFQ-linked conversation (farmer <-> business buyer)."""
    await _ensure_seeded()
    if str(current_user["_id"]) not in (body.farmer_id, body.business_user_id):
        raise HTTPException(status_code=403, detail="You are not part of this RFQ")
    allowed = await _allowed_user_ids(f"rfq-chat-{body.rfq_id}")
    if not {str(body.farmer_id), str(body.business_user_id)}.issubset(allowed):
        raise HTTPException(status_code=403, detail="Conversation participants do not match the RFQ")
    now = datetime.utcnow()
    conv_id = f"rfq-chat-{body.rfq_id}"

    existing = await chat_repository.get_conversation(conv_id)
    if existing:
        existing.setdefault("conversation_type", "b2b")
        existing.setdefault("rfq_id", body.rfq_id)
        existing.setdefault("rfq_number", body.rfq_number)
        existing.setdefault("subject", f"{body.product_name or 'B2B'} Inquiry")
        await chat_repository.upsert_conversation(existing)
        existing["participant"] = await _derive_participant(existing, body.farmer_id)
        return {"status": "success", "data": existing}

    participants = [
        {"id": body.farmer_id, "name": body.farmer_name, "role": "farmer"},
        {"id": body.business_user_id, "name": body.business_name, "role": "business"},
    ]
    conv = {
        "id": conv_id,
        "conversation_type": "b2b",
        "participants": participants,
        "subject": f"{body.product_name or 'B2B'} Inquiry",
        "rfq_id": body.rfq_id,
        "rfq_number": body.rfq_number,
        "quick_actions": QUICK_ACTIONS["b2b"],
        "last_message": None,
        "unread_count": 0,
        "status": "active",
        "created_at": now,
        "updated_at": now,
    }
    await chat_repository.upsert_conversation(conv)
    conv["participant"] = await _derive_participant(conv, body.farmer_id)
    return {"status": "success", "data": conv}


@router.post("/threads/product")
async def create_product_thread(
    body: ProductThreadCreate,
    current_user: dict = Depends(get_current_user),
):
    """Create or open a private product discussion for its owning farmer and authorized operations staff."""
    from app.repositories.base_repository import BaseRepository
    from bson import ObjectId
    product_repo = BaseRepository("products")
    try:
        product = await product_repo.find_one({"_id": ObjectId(body.product_id), "deletedAt": None})
    except Exception:
        product = await product_repo.find_one({"id": body.product_id, "deletedAt": None})
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    farmer_id = str(product.get("farmerId") or "")
    user_id = str(current_user["_id"])
    role = str(current_user.get("role") or "").lower()
    if user_id != farmer_id and role not in {"admin", "super_admin", "operations", "support"}:
        raise HTTPException(status_code=403, detail="Only the product owner or authorized operations staff can access this product chat")
    conv_id = f"product-chat-{body.product_id}"
    now = datetime.utcnow()
    existing = await chat_repository.get_conversation(conv_id)
    if existing:
        existing["subject"] = body.product_name or product.get("name") or "Product discussion"
        existing["product_id"] = body.product_id
        existing["conversation_type"] = "product"
        await chat_repository.upsert_conversation(existing)
        return {"status": "success", "data": existing}
    farmer = await __import__("app.repositories.user_repository", fromlist=["user_repository"]).user_repository.get_by_id(farmer_id) if farmer_id else None
    farmer_name = _display_name(farmer) if farmer else "Farmer"
    conv = {
        "id": conv_id, "conversation_type": "product",
        "participants": [{"id": farmer_id, "name": farmer_name, "role": "farmer"}],
        "subject": body.product_name or product.get("name") or "Product discussion",
        "product_id": body.product_id, "status": "active",
        "last_message": None, "unread_count": 0, "created_at": now, "updated_at": now,
    }
    await chat_repository.upsert_conversation(conv)
    return {"status": "success", "data": conv}


@router.post("/threads/cooperative")
async def create_cooperative_thread(
    body: CooperativeThreadCreate,
    current_user: dict = Depends(get_current_user),
):
    user_id = str(current_user["_id"])
    conv_id = f"cooperative-chat-{body.cooperative_id}"
    allowed = await _allowed_user_ids(conv_id)
    if user_id not in allowed:
        raise HTTPException(status_code=403, detail="You are not an active member of this cooperative")
    now = datetime.utcnow()
    existing = await chat_repository.get_conversation(conv_id)
    if existing:
        existing.setdefault("conversation_type", "cooperative")
        existing.setdefault("cooperative_id", body.cooperative_id)
        existing.setdefault("subject", body.cooperative_name or "Cooperative Members")
        await chat_repository.upsert_conversation(existing)
        return {"status": "success", "data": existing}
    conv = {
        "id": conv_id,
        "conversation_type": "cooperative",
        "participants": [{"id": uid, "name": "Cooperative Member", "role": "farmer"} for uid in allowed],
        "subject": body.cooperative_name or "Cooperative Members",
        "cooperative_id": body.cooperative_id,
        "last_message": None,
        "unread_count": 0,
        "status": "active",
        "created_at": now,
        "updated_at": now,
    }
    await chat_repository.upsert_conversation(conv)
    return {"status": "success", "data": conv}


@router.post("/threads/support")
async def create_support_thread(
    body: SupportThreadCreate,
    current_user: dict = Depends(get_current_user),
):
    """Create or open a support conversation (farmer <-> AgriConnect support)."""
    await _ensure_seeded()
    user_id = str(current_user["_id"])
    user_name = _display_name(current_user)
    user_role = current_user.get("role") or "customer"
    now = datetime.utcnow()
    conv_id = f"support-{user_id}"

    existing = await chat_repository.get_conversation(conv_id)
    if existing:
        existing.setdefault("conversation_type", "support")
        existing.setdefault("order_id", body.order_id)
        existing.setdefault("order_number", body.order_number)
        existing.setdefault("subject", "AgriConnect Support")
        existing["quick_actions"] = QUICK_ACTIONS["support"]
        await chat_repository.upsert_conversation(existing)
        existing["participant"] = {"id": "support", "name": "AgriConnect Support", "role": "support"}
        return {"status": "success", "data": existing}

    participants = [
        {"id": user_id, "name": user_name, "role": user_role},
        {"id": "support", "name": "AgriConnect Support", "role": "support"},
    ]
    conv = {
        "id": conv_id,
        "conversation_type": "support",
        "participants": participants,
        "subject": "AgriConnect Support",
        "order_id": body.order_id,
        "order_number": body.order_number,
        "issue_type": body.issue_type,
        "quick_actions": QUICK_ACTIONS["support"],
        "last_message": None,
        "unread_count": 0,
        "status": "active",
        "created_at": now,
        "updated_at": now,
    }
    await chat_repository.upsert_conversation(conv)
    conv["participant"] = {"id": "support", "name": "AgriConnect Support", "role": "support"}
    return {"status": "success", "data": conv}


class SuggestReplyRequest(BaseModel):
    conversation_id: str
    message: Optional[str] = None
    role: Optional[str] = None
    language: str = "english"
    price: Optional[float] = None


@router.post("/ai/suggest-reply")
async def ai_suggest_reply(
    body: SuggestReplyRequest,
    current_user: dict = Depends(get_current_user),
):
    """Suggest editable replies for the farmer based on the incoming message."""
    await _ensure_seeded()
    lang = normalize_language(body.language)
    suggestions = suggest_replies(
        message=body.message,
        role=body.role,
        language=lang,
        price=body.price,
    )
    return {"status": "success", "data": {"suggestions": suggestions, "language": lang}}


class TranslateRequest(BaseModel):
    text: str
    source_language: str = "english"
    target_language: str = "tamil"


@router.post("/ai/translate")
async def ai_translate(
    body: TranslateRequest,
    current_user: dict = Depends(get_current_user),
):
    """Translate a message to the farmer's target language."""
    result = translate_text(
        text=body.text,
        target_language=body.target_language,
        source_language=body.source_language,
    )
    return {"status": "success", "data": result}


@router.websocket("/ws/{conversation_id}")
async def websocket_endpoint(
    websocket: WebSocket,
    conversation_id: str,
    user_id: str = Query("user-1"),
    user_name: str = Query("You"),
    user_role: str = Query("customer"),
    token: str = Query(None),
):
    await _ensure_seeded()
    now = datetime.utcnow()

    # Browsers cannot attach arbitrary Authorization headers to a WebSocket.
    # Receive the access token as the first frame instead of putting it in the
    # URL, where browser/proxy/server access logs can record it. The query
    # parameter remains temporarily supported for older deployed clients.
    await websocket.accept()
    registered = False
    try:
        if not token:
            try:
                auth_frame = await asyncio.wait_for(websocket.receive_text(), timeout=10)
                auth_payload = json.loads(auth_frame)
                if auth_payload.get("type") != "authenticate":
                    raise ValueError("Authentication frame required")
                token = str(auth_payload.get("token") or "").strip()
                if not token:
                    raise ValueError("Authentication token missing")
            except (asyncio.TimeoutError, json.JSONDecodeError, ValueError):
                await _safe_websocket_send_text(
                    websocket, json.dumps({"type": "error", "data": "Authentication required"})
                )
                await _safe_websocket_close(websocket, code=1008)
                return

        try:
            from app.api.v1.auth import get_current_user as _resolve_ws_user
            user = await _resolve_ws_user(token)
        except HTTPException:
            await _safe_websocket_send_text(
                websocket, json.dumps({"type": "error", "data": "Invalid token"})
            )
            await _safe_websocket_close(websocket, code=1008)
            return

        user_id = str(user["_id"])
        user_name = _display_name(user)
        user_role = user.get("role") or user_role
        conversation_id = await _canonicalize_conversation_id(conversation_id, user_id)
        websocket.state.access_token = token

        if not await _can_access_conversation(conversation_id, user_id):
            await _safe_websocket_send_text(
                websocket, json.dumps({"type": "error", "data": "Access denied"})
            )
            await _safe_websocket_close(websocket, code=1008)
            return

        logger.info("WebSocket connected: %s for user %s", conversation_id, user_name)

        conv = await chat_repository.get_conversation(conversation_id)
        if not conv:
            conv = _conversation_doc(conversation_id, user_id, user_name, user_role, now)
            await chat_repository.upsert_conversation(conv)
        else:
            await _ensure_participant(conv, user_id, user_name, user_role)

        if conversation_id not in active_connections:
            active_connections[conversation_id] = []
        active_connections[conversation_id].append(websocket)
        registered = True

        # The peer may close immediately after the handshake. Send the initial
        # frame inside the lifecycle guard so that disconnects always reach the
        # cleanup block below and never escape as an ASGI application error.
        connected = await _safe_websocket_send_text(websocket, json.dumps({
            "type": "connected",
            "data": {"conversation_id": conversation_id, "user_id": user_id, "user_name": user_name},
        }))
        if not connected:
            logger.info("Chat socket closed before initialization completed: %s", conversation_id)
            return

        while True:
            data = await websocket.receive_text()
            try:
                # Membership can change while a socket is open; re-check before
                # accepting any client event, not only at connection time.
                if not await _can_access_conversation(conversation_id, user_id):
                    await _safe_websocket_close(
                        websocket, code=1008, reason="Conversation access revoked"
                    )
                    break
                msg = json.loads(data)
                if msg.get("type") == "typing":
                    await _broadcast(
                        conversation_id,
                        {"type": "typing", "data": {"user_id": user_id, "typing": bool(msg.get("typing", True))}},
                        exclude=websocket,
                    )
                    continue

                content = msg.get("content", "").strip()
                if not content:
                    continue

                moderation = await _assert_chat_safety(conversation_id, user_id, content)
                saved = await chat_message_repository.add_message({
                    "conversation_id": conversation_id,
                    "sender_id": user_id,
                    "sender_name": user_name,
                    "sender_role": user_role,
                    "content": content,
                    "message_type": msg.get("message_type", "text"),
                    "action": msg.get("action"),
                    "attachments": msg.get("attachments") or [],
                    "location": msg.get("location"),
                    "created_at": datetime.utcnow(),
                })
                if not saved:
                    continue
                await record_moderation_event(conversation_id, user_id, str(saved.get("id", "")), moderation)

                await chat_repository.update_last_message(conversation_id, {
                    "content": content,
                    "sender_name": user_name,
                    "created_at": saved.get("created_at"),
                })

                await _notify_recipients(conversation_id, user_id, user_name, content, msg.get("message_type", "text"))
                await _broadcast(conversation_id, {"type": "new_message", "data": saved, "conversation_id": conversation_id}, exclude=websocket)

                sent = await _safe_websocket_send_text(websocket, json.dumps({
                    "type": "message_sent",
                    "data": saved,
                    "conversation_id": conversation_id,
                }))
                if not sent:
                    break

            except json.JSONDecodeError:
                sent = await _safe_websocket_send_text(
                    websocket, json.dumps({"type": "error", "data": "Invalid JSON"})
                )
                if not sent:
                    break

    except WebSocketDisconnect:
        logger.info("WebSocket disconnected: %s", conversation_id)
    except Exception as exc:
        if _is_websocket_closed_error(exc):
            logger.info("WebSocket transport closed: %s", conversation_id)
        else:
            logger.exception("WebSocket handler failed for %s", conversation_id)
    finally:
        if registered and conversation_id in active_connections:
            active_connections[conversation_id] = [
                ws for ws in active_connections[conversation_id] if ws != websocket
            ]
            if not active_connections[conversation_id]:
                del active_connections[conversation_id]
