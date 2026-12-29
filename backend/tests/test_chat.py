"""Chat message tests: order-scoped access control, quick actions, location
sharing, attachments, AI suggestions, and message notifications.

All tests monkeypatch repositories - no MongoDB / network required.
"""
from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest

from app.api.v1 import chat as chat_mod
from app.repositories.chat_repository import chat_repository, chat_message_repository
from fastapi import WebSocketDisconnect

from app.services.chat_event_service import (
    _event_key,
    _notification_details,
    _is_delivery_notification,
)

OID = "507f1f77bcf86cd799439011"  # farmer
OID2 = "507f1f77bcf86cd799439012"  # customer
OID3 = "507f1f77bcf86cd799439013"  # delivery partner
ORDER_OID = "507f1f77bcf86cd799439020"
RFQ_OID = "507f1f77bcf86cd799439030"


def _farmer_user():
    return {"_id": OID, "role": "farmer", "firstName": "Kumar", "lastName": "Rao"}


def _customer_user():
    return {"_id": OID2, "role": "customer", "firstName": "Asha", "lastName": "Devi"}


def _delivery_user():
    return {"_id": OID3, "role": "delivery", "firstName": "Ravi", "lastName": "Das"}


def _order(order_id=ORDER_OID, delivery_partner_id=OID3):
    return {
        "_id": order_id,
        "farmerId": OID,
        "customerId": OID2,
        "deliveryPartnerId": delivery_partner_id,
    }


def _order_conversation(participants=None):
    return {
        "id": f"order-chat-{ORDER_OID}",
        "conversation_type": "customer",
        "participants": participants
        or [
            {"id": OID, "name": "Kumar Rao", "role": "farmer"},
            {"id": OID2, "name": "Asha Devi", "role": "customer"},
        ],
        "subject": "Order AG-100",
        "last_message": None,
        "unread_count": 0,
        "status": "active",
        "created_at": datetime.utcnow(),
        "updated_at": datetime.utcnow(),
    }


def _message(conversation_id="order-chat-507f1f77bcf86cd799439020", sender_id=OID2):
    return {
        "id": "msg-1",
        "conversation_id": conversation_id,
        "sender_id": sender_id,
        "sender_name": "Asha Devi",
        "sender_role": "customer",
        "content": "Can you deliver this tomorrow?",
        "message_type": "text",
        "attachments": [],
        "location": None,
        "created_at": datetime.utcnow(),
    }


# ============ Access control ============

@pytest.mark.asyncio
async def test_order_thread_rejects_stranger(monkeypatch):
    stranger = {"_id": "507f1f77bcf86cd799439099", "role": "customer", "firstName": "X", "lastName": "Y"}
    body = chat_mod.OrderThreadCreate(
        order_id=ORDER_OID,
        order_number="AG-100",
        customer_id=OID2,
        customer_name="Asha Devi",
        farmer_id=OID,
        farmer_name="Kumar Rao",
        delivery_partner_id=OID3,
        delivery_partner_name="Ravi Das",
    )
    with pytest.raises(Exception) as excinfo:
        await chat_mod.create_order_thread(body, stranger)
    assert "not part" in str(excinfo.value.detail)


@pytest.mark.asyncio
async def test_delivery_thread_rejects_stranger(monkeypatch):
    stranger = {"_id": "507f1f77bcf86cd799439099", "role": "customer", "firstName": "X", "lastName": "Y"}
    body = chat_mod.OrderThreadCreate(
        order_id=ORDER_OID,
        order_number="AG-100",
        customer_id=OID2,
        customer_name="Asha Devi",
        farmer_id=OID,
        farmer_name="Kumar Rao",
        delivery_partner_id=OID3,
        delivery_partner_name="Ravi Das",
    )
    with pytest.raises(Exception) as excinfo:
        await chat_mod.create_delivery_thread(body, stranger)
    assert "not part" in str(excinfo.value.detail)


@pytest.mark.asyncio
async def test_support_thread_is_per_user(monkeypatch):
    body = chat_mod.SupportThreadCreate(
        user_id=OID,
        user_name="Kumar Rao",
        user_role="farmer",
        subject="Settlement issue",
    )
    # A different user cannot create a thread as the farmer.
    with pytest.raises(Exception) as excinfo:
        await chat_mod.create_support_thread(body, _customer_user())
    assert "per-user" in str(excinfo.value.detail)


@pytest.mark.asyncio
async def test_access_check_uses_order_participants(monkeypatch):
    async def fake_get_conversation(cid):
        return _order_conversation()

    async def fake_allowed(cid):
        return {OID, OID2, OID3}

    monkeypatch.setattr(chat_repository, "get_conversation", fake_get_conversation)
    monkeypatch.setattr(chat_mod, "_allowed_user_ids", fake_allowed)

    assert await chat_mod._can_access_conversation(f"order-chat-{ORDER_OID}", OID) is True
    assert await chat_mod._can_access_conversation(f"order-chat-{ORDER_OID}", OID3) is True
    assert await chat_mod._can_access_conversation(f"order-chat-{ORDER_OID}", "unknown-user") is False


# ============ Sending messages + notifications ============

@pytest.mark.asyncio
async def test_send_message_notifies_recipients(monkeypatch):
    saved = _message()

    async def fake_add_message(data):
        saved.update(data)
        saved["id"] = "msg-1"
        return dict(saved)

    async def fake_get_conversation(cid):
        return _order_conversation()

    async def fake_update_last_message(*a, **k):
        return None

    async def fake_broadcast(*a, **k):
        return None

    created = {}

    async def fake_notify(*args, **kwargs):
        created["called"] = True
        created["recipients"] = args
        return None

    async def fake_mark_read(*a, **k):
        return None

    monkeypatch.setattr(chat_message_repository, "add_message", fake_add_message)
    monkeypatch.setattr(chat_repository, "get_conversation", fake_get_conversation)
    monkeypatch.setattr(chat_repository, "update_last_message", fake_update_last_message)
    monkeypatch.setattr(chat_repository, "mark_read", fake_mark_read)
    monkeypatch.setattr(chat_mod, "_broadcast", fake_broadcast)
    monkeypatch.setattr(chat_mod, "_notify_recipients", fake_notify)
    monkeypatch.setattr(chat_mod, "_conversation_other_ids", lambda *args: _async_set(OID2))
    monkeypatch.setattr(chat_mod, "detect_repeated_unwanted", AsyncMock(return_value={"flags": []}))
    monkeypatch.setattr(chat_mod, "is_restricted", AsyncMock(return_value=False))

    body = chat_mod.MessageSend(
        conversation_id=f"order-chat-{ORDER_OID}",
        content="Yes, delivery between 9-11 AM.",
        sender_id=OID,
        sender_name="Kumar Rao",
        sender_role="farmer",
    )
    result = await chat_mod.send_message(body, _farmer_user())
    assert result["status"] == "success"
    assert created["called"] is True


@pytest.mark.asyncio
async def test_sender_identity_comes_from_token(monkeypatch):
    """When authenticated, the token identity wins over client-supplied fields."""
    assert await chat_mod._resolve_sender(
        _farmer_user(), "attacker", "Attacker", "customer"
    ) == (OID, "Kumar Rao", "farmer")


# ============ Quick actions ============

@pytest.mark.asyncio
async def test_quick_action_validates_key(monkeypatch):
    async def fake_get_conversation(cid):
        return _order_conversation()

    monkeypatch.setattr(chat_repository, "get_conversation", fake_get_conversation)

    with pytest.raises(Exception) as excinfo:
        await chat_mod.send_quick_action(
            chat_mod.QuickActionSend(
                conversation_id=f"order-chat-{ORDER_OID}",
                action="bogus_action",
                sender_id=OID,
                sender_name="Kumar Rao",
                sender_role="farmer",
            ),
            _farmer_user(),
        )
    assert "Unknown quick action" in str(excinfo.value.detail)


@pytest.mark.asyncio
async def test_quick_actions_include_location(monkeypatch):
    actions = chat_mod.QUICK_ACTIONS["delivery"]
    keys = {a["key"] for a in actions}
    assert "share_pickup_location" in keys
    assert "share_delivery_location" in keys


@pytest.mark.asyncio
async def test_customer_delivery_quick_actions_are_not_delivery_partner_controls(monkeypatch):
    conversation_id = f"order-chat-{ORDER_OID}"

    async def fake_get_conversation(cid):
        return {
            "id": conversation_id,
            "conversation_type": "order",
            "participants": [
                {"id": OID2, "name": "Asha Devi", "role": "customer"},
                {"id": OID, "name": "Kumar Rao", "role": "farmer"},
                {"id": OID3, "name": "Ravi Das", "role": "delivery"},
            ],
        }

    monkeypatch.setattr(chat_mod, "_can_access_conversation", AsyncMock(return_value=True))
    monkeypatch.setattr(chat_repository, "get_conversation", fake_get_conversation)

    response = await chat_mod.get_quick_actions("delivery", conversation_id, _customer_user())
    keys = {action["key"] for action in response["data"]}

    assert {"request_eta", "available_to_receive", "request_delivery_time", "report_problem"} <= keys
    assert not {"arriving", "pickup_completed", "confirm_pickup", "running_late", "cant_deliver"} & keys


@pytest.mark.asyncio
async def test_delivery_partner_keeps_delivery_status_quick_actions(monkeypatch):
    conversation_id = f"order-chat-{ORDER_OID}"

    async def fake_get_conversation(cid):
        return {"id": conversation_id, "conversation_type": "order"}

    monkeypatch.setattr(chat_mod, "_can_access_conversation", AsyncMock(return_value=True))
    monkeypatch.setattr(chat_repository, "get_conversation", fake_get_conversation)

    response = await chat_mod.get_quick_actions("delivery", conversation_id, _delivery_user())
    keys = {action["key"] for action in response["data"]}

    assert {"arriving", "running_late", "cant_deliver", "on_the_way"} <= keys
    assert "confirm_pickup" not in keys


@pytest.mark.asyncio
async def test_customer_cannot_send_delivery_partner_only_quick_action(monkeypatch):
    conversation_id = f"order-chat-{ORDER_OID}"

    async def fake_get_conversation(cid):
        return {
            "id": conversation_id,
            "conversation_type": "order",
            "participants": [
                {"id": OID2, "name": "Asha Devi", "role": "customer"},
                {"id": OID, "name": "Kumar Rao", "role": "farmer"},
                {"id": OID3, "name": "Ravi Das", "role": "delivery"},
            ],
        }

    monkeypatch.setattr(chat_mod, "_ensure_seeded", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_mod, "_can_access_conversation", AsyncMock(return_value=True))
    monkeypatch.setattr(chat_mod, "is_restricted", AsyncMock(return_value=False))
    monkeypatch.setattr(chat_repository, "get_conversation", fake_get_conversation)

    with pytest.raises(Exception) as excinfo:
        await chat_mod.send_quick_action(
            chat_mod.QuickActionSend(
                conversation_id=conversation_id,
                action="arriving",
                sender_id=OID2,
                sender_name="Asha Devi",
                sender_role="customer",
            ),
            _customer_user(),
        )
    assert excinfo.value.status_code == 400


@pytest.mark.asyncio
async def test_legacy_delivery_chat_id_resolves_to_single_order_thread(monkeypatch):
    from app.services import chat_event_service

    canonical_id = f"order-chat-{ORDER_OID}"
    ensure = AsyncMock(return_value=canonical_id)
    monkeypatch.setattr(chat_mod, "_can_access_conversation", AsyncMock(return_value=True))
    monkeypatch.setattr(chat_event_service, "_ensure_order_conversation", ensure)

    resolved = await chat_mod._canonicalize_conversation_id(
        f"delivery-chat-{ORDER_OID}", OID2
    )

    assert resolved == canonical_id
    ensure.assert_awaited_once_with(ORDER_OID, delivery=True)


@pytest.mark.asyncio
async def test_legacy_delivery_chat_cannot_trigger_migration_without_order_access(monkeypatch):
    from app.services import chat_event_service

    ensure = AsyncMock(return_value=f"order-chat-{ORDER_OID}")
    monkeypatch.setattr(chat_mod, "_can_access_conversation", AsyncMock(return_value=False))
    monkeypatch.setattr(chat_event_service, "_ensure_order_conversation", ensure)

    with pytest.raises(Exception) as excinfo:
        await chat_mod._canonicalize_conversation_id(
            f"delivery-chat-{ORDER_OID}", "507f1f77bcf86cd799439099"
        )

    assert excinfo.value.status_code == 403
    ensure.assert_not_awaited()


def test_order_conversation_quick_actions_are_role_specific():
    customer_keys = {item["key"] for item in chat_mod._quick_actions_for_role("order", "customer")}
    delivery_keys = {item["key"] for item in chat_mod._quick_actions_for_role("order", "delivery")}
    farmer_keys = {item["key"] for item in chat_mod._quick_actions_for_role("order", "farmer")}

    assert {"request_eta", "available_to_receive", "request_delivery_time"} <= customer_keys
    assert not {"arriving", "running_late", "cant_deliver", "ready_for_dispatch"} & customer_keys
    assert {"arriving", "running_late", "cant_deliver", "on_the_way"} <= delivery_keys
    assert not {"request_eta", "available_to_receive"} & delivery_keys
    assert {"ready_for_dispatch", "confirm_handover_details"} <= farmer_keys


# ============ Location sharing ============

@pytest.mark.asyncio
async def test_share_location_creates_location_message(monkeypatch):
    saved = {}

    async def fake_add_message(data):
        saved.update(data)
        saved["id"] = "msg-loc"
        return dict(saved)

    async def fake_get_conversation(cid):
        return _order_conversation()

    async def fake_update_last_message(*a, **k):
        return None

    async def fake_broadcast(*a, **k):
        return None

    async def fake_notify(*a, **k):
        return None

    monkeypatch.setattr(chat_message_repository, "add_message", fake_add_message)
    monkeypatch.setattr(chat_repository, "get_conversation", fake_get_conversation)
    monkeypatch.setattr(chat_repository, "update_last_message", fake_update_last_message)
    monkeypatch.setattr(chat_mod, "_broadcast", fake_broadcast)
    monkeypatch.setattr(chat_mod, "_notify_recipients", fake_notify)
    monkeypatch.setattr(chat_mod, "_conversation_other_ids", lambda *args: _async_set(OID2))
    monkeypatch.setattr(chat_mod, "detect_repeated_unwanted", AsyncMock(return_value={"flags": []}))
    monkeypatch.setattr(chat_mod, "is_restricted", AsyncMock(return_value=False))

    body = chat_mod.LocationShare(
        conversation_id=f"order-chat-{ORDER_OID}",
        latitude=11.0168,
        longitude=76.9558,
        share_kind="pickup",
        label="Farm Pickup Location",
        sender_id=OID,
        sender_name="Kumar Rao",
        sender_role="farmer",
    )
    result = await chat_mod.share_location(body, _farmer_user())
    assert result["status"] == "success"
    assert result["data"]["message_type"] == "location"
    assert result["data"]["location"]["kind"] == "pickup"
    assert result["data"]["location"]["latitude"] == 11.0168


# ============ Mark read ============

@pytest.mark.asyncio
async def test_mark_read_sets_unread_zero(monkeypatch):
    async def fake_get_conversation(cid):
        return _order_conversation()

    calls = {}

    async def fake_mark_read(cid, uid):
        calls["cid"] = cid
        calls["uid"] = uid

    monkeypatch.setattr(chat_repository, "get_conversation", fake_get_conversation)
    monkeypatch.setattr(chat_repository, "mark_read", fake_mark_read)
    monkeypatch.setattr(chat_message_repository, "_collection", type("DummyCollection", (), {"update_many": AsyncMock(return_value=None)})(), raising=False)

    result = await chat_mod.mark_conversation_read(f"order-chat-{ORDER_OID}", _farmer_user())
    assert result["status"] == "success"
    assert calls["cid"] == f"order-chat-{ORDER_OID}"


# ============ AI suggestions ============

def test_ai_suggestion_english_freshness():
    suggestions = chat_mod.suggest_replies("Is the tomato fresh?", role="farmer", language="english")
    assert suggestions
    assert suggestions[0]["intent"] == "fresh"


def test_ai_translate_tamil():
    result = chat_mod.translate_text("Can you deliver tomorrow?", target_language="tamil")
    assert result["target_language"] == "tamil"
    assert result["mode"] in ("dictionary", "passthrough")

# ============ Security controls ============

@pytest.mark.asyncio
async def test_blocked_user_cannot_send(monkeypatch):
    async def fake_get_conversation(cid):
        return _order_conversation()
    async def fake_blocked(*args, **kwargs):
        return True
    monkeypatch.setattr(chat_repository, "get_conversation", fake_get_conversation)
    monkeypatch.setattr(chat_mod, "is_blocked", fake_blocked)
    monkeypatch.setattr(chat_mod, "is_restricted", AsyncMock(return_value=False))
    monkeypatch.setattr(chat_mod, "_conversation_other_ids", lambda *args: _async_set(OID2))
    with pytest.raises(Exception) as excinfo:
        await chat_mod.send_message(
            chat_mod.MessageSend(conversation_id=f"order-chat-{ORDER_OID}", content="hello"),
            _farmer_user(),
        )
    assert excinfo.value.status_code == 403


@pytest.mark.asyncio
async def test_stranger_cannot_block_or_report(monkeypatch):
    stranger = {"_id": "507f1f77bcf86cd799439099", "role": "customer"}
    async def fake_access(*args, **kwargs):
        return False
    monkeypatch.setattr(chat_mod, "_can_access_conversation", fake_access)
    with pytest.raises(Exception) as block_exc:
        await chat_mod.block_conversation_user(
            f"order-chat-{ORDER_OID}",
            chat_mod.BlockRequest(other_user_id=OID2),
            stranger,
        )
    assert block_exc.value.status_code == 403
    with pytest.raises(Exception) as report_exc:
        await chat_mod.report_conversation_user(
            f"order-chat-{ORDER_OID}",
            chat_mod.ReportRequest(other_user_id=OID2, reason="spam"),
            stranger,
        )
    assert report_exc.value.status_code == 403


@pytest.mark.asyncio
async def test_critical_message_is_blocked(monkeypatch):
    async def fake_access(*args, **kwargs):
        return True
    monkeypatch.setattr(chat_mod, "_can_access_conversation", fake_access)
    monkeypatch.setattr(chat_mod, "_assert_chat_open_for_sending", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_mod, "_conversation_other_ids", lambda *args: _async_set(OID2))
    monkeypatch.setattr(chat_mod, "detect_repeated_unwanted", AsyncMock(return_value={"flags": []}))
    monkeypatch.setattr(chat_mod, "is_restricted", AsyncMock(return_value=False))
    async def fake_blocked(*args, **kwargs):
        return False
    monkeypatch.setattr(chat_mod, "is_blocked", fake_blocked)
    async def fake_rate(*args, **kwargs):
        return None
    monkeypatch.setattr(chat_mod, "enforce_message_rate", fake_rate)
    with pytest.raises(Exception) as excinfo:
        await chat_mod.send_message(
            chat_mod.MessageSend(
                conversation_id=f"order-chat-{ORDER_OID}",
                content="I will kill you",
            ),
            _farmer_user(),
        )
    assert excinfo.value.status_code == 403


async def _async_set(*items):
    return set(items)



# ============ Notification event history ============

def test_notification_event_key_is_stable_per_original_notification():
    payload = {"orderId": ORDER_OID, "type": "order", "status": "confirmed"}
    first = _event_key(
        "Order confirmed", "Your order was confirmed", payload,
        f"order-chat-{ORDER_OID}", notification_id="notification-1",
    )
    repeated = _event_key(
        "Order confirmed", "Your order was confirmed", payload,
        f"order-chat-{ORDER_OID}", notification_id="notification-1",
    )
    separate_alert = _event_key(
        "Order confirmed", "Your order was confirmed", payload,
        f"order-chat-{ORDER_OID}", notification_id="notification-2",
    )
    assert first == repeated
    assert first != separate_alert


def test_notification_details_excludes_private_wallet_balance():
    details = _notification_details({
        "orderNumber": "ORD-100",
        "orderStatus": "confirmed",
        "balance": 12500,
        "amountPaid": 500,
    })
    assert details["Order Number"] == "ORD-100"
    assert details["Order Status"] == "confirmed"
    assert "Amount Paid" not in details
    assert "Order Total" not in details
    assert "Delivery Fee" not in details
    assert "Commission" not in details
    assert "Platform Fee" not in details
    assert "Balance Due" not in details


def test_notification_details_include_safe_delivery_context_and_items():
    details = _notification_details({
        "orderDate": "2026-12-28",
        "deliveryStatus": "out_for_delivery",
        "deliveryType": "home_delivery",
        "items": [
            {"productName": "Tomato", "quantity": 4, "unit": "kg", "totalPrice": 120},
            {"productName": "Brinjal", "quantity": 2, "unit": "kg", "totalPrice": 60},
        ],
        "orderTotal": 180,
        "deliveryAddress": "private address",
    })
    assert details["Order Date"] == "2026-12-28"
    assert details["Delivery Status"] == "out_for_delivery"
    assert details["Delivery Type"] == "home_delivery"
    assert "Tomato × 4 kg · ₹120" in details["Items"]
    assert "Brinjal × 2 kg · ₹60" in details["Items"]
    assert details["Order Total"] == "180"
    assert "Delivery Address" not in details


def test_legacy_order_notification_with_delivery_status_uses_delivery_thread():
    assert _is_delivery_notification(
        "order",
        "Your order is on the way",
        "The delivery partner has started the route.",
        {"orderStatus": "out_for_delivery"},
    )
    assert not _is_delivery_notification(
        "order",
        "Your order has been confirmed",
        "The farmer has accepted the order.",
        {"orderStatus": "confirmed"},
    )



# ============ WebSocket disconnect lifecycle ============

def test_websocket_disconnect_is_treated_as_normal_cleanup():
    assert chat_mod._is_websocket_closed_error(WebSocketDisconnect())


@pytest.mark.asyncio
async def test_websocket_send_returns_false_when_peer_has_disconnected():
    class DisconnectedSocket:
        async def send_text(self, message):
            raise WebSocketDisconnect()

    assert await chat_mod._safe_websocket_send_text(
        DisconnectedSocket(), '{"type":"connected"}'
    ) is False


@pytest.mark.asyncio
async def test_websocket_send_does_not_hide_unexpected_server_errors():
    class BrokenSocket:
        async def send_text(self, message):
            raise RuntimeError("unexpected internal failure")

    with pytest.raises(RuntimeError, match="unexpected internal failure"):
        await chat_mod._safe_websocket_send_text(
            BrokenSocket(), '{"type":"connected"}'
        )



# ============ Inbox pins, priority, unread and actions ============

def test_contextual_quick_actions_cover_requested_workflows():
    assert {"accept_order", "reject_order", "report_problem"}.issubset(
        {action["key"] for action in chat_mod.QUICK_ACTIONS["order"]}
    )
    assert {"confirm_pickup", "report_problem", "approve_schedule"}.issubset(
        {action["key"] for action in chat_mod.QUICK_ACTIONS["pickup_route"]}
    )
    assert {"accept_offer", "reject_offer", "report_problem"}.issubset(
        {action["key"] for action in chat_mod.QUICK_ACTIONS["b2b"]}
    )
    assert {"payment_issue", "order_issue", "delivery_issue"}.issubset(
        {action["key"] for action in chat_mod.QUICK_ACTIONS["support"]}
    )


@pytest.mark.asyncio
async def test_unread_count_uses_per_user_receipts(monkeypatch):
    captured = {}

    async def fake_count(query):
        captured["query"] = query
        return 3

    monkeypatch.setattr(chat_message_repository, "count", fake_count)
    result = await chat_message_repository.count_unread_for_user(
        f"order-chat-{ORDER_OID}", OID2
    )

    assert result == 3
    query = captured["query"]
    assert query["conversation_id"] == f"order-chat-{ORDER_OID}"
    assert query["sender_id"] == {"$ne": OID2}
    assert query["$or"] == [
        {"read_by": {"$exists": True, "$ne": OID2}},
        {"read_by": {"$exists": False}, "read_at": None},
    ]


@pytest.mark.asyncio
async def test_unread_count_applies_this_users_last_read_timestamp(monkeypatch):
    captured = {}
    last_read = datetime(2026, 12, 29, 10, 0, 0)

    async def fake_count(query):
        captured["query"] = query
        return 1

    monkeypatch.setattr(chat_message_repository, "count", fake_count)
    result = await chat_message_repository.count_unread_for_user(
        f"order-chat-{ORDER_OID}", OID2, last_read
    )

    assert result == 1
    assert captured["query"]["created_at"] == {"$gt": last_read}



# ============ Scheduled conversation retention ============

@pytest.mark.asyncio
async def test_scheduled_archive_sweep_checks_order_and_delivery_conversations(monkeypatch):
    class FakeCursor:
        def __init__(self, rows):
            self.rows = rows
            self.batch_size_value = None

        def batch_size(self, value):
            self.batch_size_value = value
            return self

        def __aiter__(self):
            async def iterate():
                for row in self.rows:
                    yield row
            return iterate()

    rows = [
        {"id": f"order-chat-{ORDER_OID}", "status": "active"},
        {"id": f"delivery-chat-{ORDER_OID}", "status": "active"},
    ]
    captured = {}

    class FakeCollection:
        def find(self, query):
            captured["query"] = query
            cursor = FakeCursor(rows)
            captured["cursor"] = cursor
            return cursor

    async def fake_sync(conversation_id, conversation):
        conversation["status"] = "archived"
        return conversation

    monkeypatch.setattr(chat_repository, "collection", FakeCollection())
    monkeypatch.setattr(chat_mod, "_sync_completed_conversation_archive", fake_sync)

    result = await chat_mod.archive_expired_completed_conversations()

    assert result == {"checked": 2, "archived": 2}
    assert captured["query"]["id"]["$regex"] == "^(order-chat-|delivery-chat-)"
    assert captured["cursor"].batch_size_value == 200


@pytest.mark.asyncio
async def test_scheduled_archive_sweep_does_not_count_already_archived_conversations(monkeypatch):
    class FakeCursor:
        def batch_size(self, value):
            return self

        def __aiter__(self):
            async def iterate():
                yield {"id": f"order-chat-{ORDER_OID}", "status": "active"}
                yield {"id": f"delivery-chat-{ORDER_OID}", "status": "archived"}
            return iterate()

    class FakeCollection:
        def find(self, query):
            return FakeCursor()

    async def fake_sync(conversation_id, conversation):
        conversation["status"] = "archived"
        return conversation

    monkeypatch.setattr(chat_repository, "collection", FakeCollection())
    monkeypatch.setattr(chat_mod, "_sync_completed_conversation_archive", fake_sync)

    result = await chat_mod.archive_expired_completed_conversations()

    assert result == {"checked": 2, "archived": 1}


@pytest.mark.asyncio
async def test_order_issue_uses_canonical_order_chat_and_migrates_legacy_messages(monkeypatch):
    from bson import ObjectId
    from app.repositories import base_repository
    from app.repositories.order_repository import order_repository
    from app.services import chat_event_service

    issue_id = "507f1f77bcf86cd799439044"
    issue_chat_id = f"issue-chat-{issue_id}"
    canonical_id = f"order-chat-{ORDER_OID}"
    issue = {
        "_id": ObjectId(issue_id),
        "order_id": ORDER_OID,
        "issue_number": "ISS-102",
        "category": "damaged_product",
        "status": "under_review",
        "reported_by": OID2,
        "created_at": datetime.utcnow(),
    }
    legacy_preview = {
        "content": "The product arrived damaged.",
        "sender_name": "Asha Devi",
        "created_at": datetime.utcnow(),
    }
    legacy = {
        "id": issue_chat_id,
        "conversation_type": "issue",
        "order_id": ORDER_OID,
        "last_message": legacy_preview,
        "last_read_by": {OID2: datetime.utcnow()},
        "participants": [{"id": OID2, "name": "Asha Devi", "role": "customer"}],
    }
    canonical = {
        "id": canonical_id,
        "conversation_type": "order",
        "last_message": None,
        "last_read_by": {},
        "linked_issue_ids": [],
        "linked_issues": [],
    }

    class FakeIssueRepository:
        async def find_one(self, query):
            return issue if "_id" in query else None

    monkeypatch.setattr(
        base_repository,
        "BaseRepository",
        lambda collection_name: FakeIssueRepository(),
    )
    monkeypatch.setattr(order_repository, "get_by_id", AsyncMock(return_value=_order()))
    monkeypatch.setattr(
        chat_event_service,
        "_ensure_order_conversation",
        AsyncMock(return_value=canonical_id),
    )
    async def fake_get_conversation(conversation_id):
        if conversation_id == issue_chat_id:
            return dict(legacy)
        if conversation_id == canonical_id:
            return dict(canonical)
        return None

    upserts = []
    async def fake_upsert(conversation):
        upserts.append(dict(conversation))

    migrate_messages = AsyncMock()
    monkeypatch.setattr(chat_repository, "get_conversation", fake_get_conversation)
    monkeypatch.setattr(chat_repository, "upsert_conversation", fake_upsert)
    monkeypatch.setattr(chat_message_repository.collection, "update_many", migrate_messages)

    result = await chat_event_service._ensure_issue_conversation(
        issue_id,
        recipient_user_id=OID2,
    )

    assert result == canonical_id
    migrate_messages.assert_awaited_once()
    query, update = migrate_messages.await_args.args
    assert query == {"conversation_id": issue_chat_id}
    assert update["$set"]["conversation_id"] == canonical_id
    assert update["$set"]["source_issue_id"] == issue_id

    canonical_update = next(item for item in upserts if item["id"] == canonical_id)
    assert issue_id in canonical_update["linked_issue_ids"]
    assert canonical_update["linked_issues"][0]["number"] == "ISS-102"
    assert canonical_update["last_message"]["content"] == legacy_preview["content"]
    assert OID2 in canonical_update["last_read_by"]

    legacy_update = next(item for item in upserts if item["id"] == issue_chat_id)
    assert legacy_update["merged_into"] == canonical_id
    assert legacy_update["read_only"] is True


@pytest.mark.asyncio
async def test_issue_without_order_uses_reporters_support_conversation(monkeypatch):
    from bson import ObjectId
    from app.repositories import base_repository
    from app.services import chat_event_service

    issue_id = "507f1f77bcf86cd799439045"
    issue = {
        "_id": ObjectId(issue_id),
        "order_id": None,
        "reported_by": OID2,
    }

    class FakeIssueRepository:
        async def find_one(self, query):
            return issue if "_id" in query else None

    monkeypatch.setattr(
        base_repository,
        "BaseRepository",
        lambda collection_name: FakeIssueRepository(),
    )
    support = AsyncMock(return_value=f"support-{OID2}")
    monkeypatch.setattr(chat_event_service, "ensure_support_conversation", support)

    result = await chat_event_service._ensure_issue_conversation(issue_id)

    assert result == f"support-{OID2}"
    support.assert_awaited_once_with(OID2)
