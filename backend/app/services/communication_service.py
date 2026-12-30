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
from app.services.notification_service import NotificationService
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
        automatic_enabled = bool(settings.WHATSAPP_CLOUD_API_ENABLED)
        if not automatic_enabled and not settings.WHATSAPP_MANUAL_ENABLED:
            raise CommunicationError("WhatsApp communication is disabled.")
        if automatic_enabled and not (settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID):
            raise CommunicationError("Automatic WhatsApp is enabled but Meta access token or phone number ID is missing.")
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

        provider = "meta_whatsapp_cloud_api" if automatic_enabled else "whatsapp_click_to_chat"
        record = await communication_repository.create_once({
            "eventId": event_id,
            "orderId": order_id,
            "orderNumber": order_number,
            "recipientId": recipient_id,
            "recipientRole": recipient_role,
            "channel": "whatsapp",
            "provider": provider,
            "eventType": event_type,
            "message": message.strip(),
            "status": "pending",
            "createdBy": actor_id,
            "metadata": metadata or {},
        })

        if automatic_enabled:
            if record.get("status") in {"provider_accepted", "delivered", "read"}:
                return {
                    "communication": CommunicationService._safe_record(record),
                    "sendMode": "automatic_cloud_api",
                    "providerAccepted": True,
                    "deliveryTracking": False,
                    "duplicateSuppressed": True,
                }
            claimed = await communication_repository.claim_for_send(str(record["_id"]))
            if not claimed:
                latest = await communication_repository.get_by_id(str(record["_id"]))
                current = latest or record
                return {
                    "communication": CommunicationService._safe_record(current),
                    "sendMode": "automatic_cloud_api",
                    "providerAccepted": current.get("status") in {"provider_accepted", "delivered", "read"},
                    "deliveryTracking": False,
                    "duplicateSuppressed": True,
                }
            provider_result = await NotificationService.send_whatsapp_result(normalized_phone, message.strip())
            sent = bool(provider_result.get("accepted"))
            final_status = "provider_accepted" if sent else "failed"
            await communication_repository.set_send_result(str(record["_id"]), final_status)
            if not sent:
                provider_message = str(provider_result.get("error") or "Meta rejected the request")[:300]
                provider_code = provider_result.get("code")
                suffix = f" (code {provider_code})" if provider_code is not None else ""
                raise CommunicationError("Meta WhatsApp rejected the message: " + provider_message + suffix)
            updated = await communication_repository.get_by_id(str(record["_id"]))
            return {
                "communication": CommunicationService._safe_record(updated or {**record, "status": final_status}),
                "sendMode": "automatic_cloud_api",
                "providerAccepted": True,
                "deliveryTracking": False,
            }

        url = "https://wa.me/{}?text={}".format(
            normalized_phone.lstrip("+"),
            quote(message.strip(), safe=""),
        )
        return {
            "communication": CommunicationService._safe_record(record),
            "whatsappUrl": url,
            "sendMode": "manual_user_confirmation",
            "providerAccepted": False,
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
