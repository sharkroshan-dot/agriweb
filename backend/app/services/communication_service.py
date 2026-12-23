"""Central event-to-WhatsApp preparation service.

This free production path opens an official WhatsApp chat for a human to review
and send. It deliberately does not claim that opening a chat means delivery.
"""
from datetime import datetime
from typing import Any, Dict, Optional
from urllib.parse import quote
from bson import ObjectId
from app.core.config import settings
from app.repositories.communication_repository import communication_repository
from app.repositories.user_repository import user_repository
from app.utils.helpers import normalize_phone_number


class CommunicationError(ValueError):
    pass


class CommunicationService:
    @staticmethod
    def _safe_record(document: Dict[str, Any]) -> Dict[str, Any]:
        result = dict(document)
        result["id"] = str(result.pop("_id"))
        for key in ("recipientId", "orderId", "createdBy"):
            if isinstance(result.get(key), ObjectId):
                result[key] = str(result[key])
        return result

    @staticmethod
    async def prepare_whatsapp(
        *,
        event_id: str,
        recipient_id: str,
        recipient_role: str,
        event_type: str,
        message: str,
        actor_id: str,
        order_id: Optional[str] = None,
        order_number: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        recipient_phone: Optional[str] = None,
        consent_granted: Optional[bool] = None,
    ) -> Dict[str, Any]:
        if not settings.WHATSAPP_MANUAL_ENABLED:
            raise CommunicationError("Manual WhatsApp communication is disabled.")
        if not ObjectId.is_valid(recipient_id):
            raise CommunicationError("Recipient account is invalid.")
        if not message or not message.strip():
            raise CommunicationError("Message cannot be empty.")

        recipient = await user_repository.get_by_id(recipient_id)
        if not recipient:
            raise CommunicationError("Recipient account was not found.")
        phone = recipient_phone or recipient.get("phone") or recipient.get("mobile") or recipient.get("phoneNumber")
        if not phone:
            raise CommunicationError("Recipient has no registered phone number.")
        try:
            normalized_phone = normalize_phone_number(str(phone))
        except Exception as exc:
            raise CommunicationError("Recipient phone number is invalid.") from exc

        # Consent is explicit: a missing/false opt-in must not trigger a
        # WhatsApp contact action. The profile UI must expose this preference.
        opted_in = consent_granted if consent_granted is not None else recipient.get("whatsappOptIn") is True
        if not opted_in:
            raise CommunicationError("Recipient has not opted in to WhatsApp updates.")

        record = await communication_repository.create_once({
            "eventId": event_id,
            "orderId": order_id,
            "orderNumber": order_number,
            "recipientId": recipient_id,
            "recipientRole": recipient_role,
            "channel": "whatsapp",
            "provider": "whatsapp_click_to_chat",
            "eventType": event_type,
            "message": message.strip(),
            "status": "pending",
            "createdBy": actor_id,
            "metadata": metadata or {},
        })
        # WhatsApp click-to-chat requires the international number without '+'.
        url = "https://wa.me/{}?text={}".format(
            normalized_phone.lstrip("+"),
            quote(message.strip(), safe=""),
        )
        return {
            "communication": CommunicationService._safe_record(record),
            "whatsappUrl": url,
            "sendMode": "manual_user_confirmation",
            "deliveryTracking": False,
        }

    @staticmethod
    async def list_mine(user_id: str, skip: int = 0, limit: int = 50) -> Dict[str, Any]:
        records = await communication_repository.get_for_recipient(user_id, skip, limit)
        return {"items": [CommunicationService._safe_record(item) for item in records]}

    @staticmethod
    async def update_mine_status(
        communication_id: str, user_id: str, status: str
    ) -> bool:
        if status not in {"opened", "manually_confirmed_sent", "cancelled"}:
            raise CommunicationError("Unsupported communication status.")
        return await communication_repository.update_status(
            communication_id, user_id, status
        )


communication_service = CommunicationService()
