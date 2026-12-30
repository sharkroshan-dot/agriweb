"""MongoDB persistence for prepared WhatsApp communications."""
from datetime import datetime
from typing import Any, Dict, List, Optional
from pymongo import ASCENDING, DESCENDING
from app.repositories.base_repository import BaseRepository


class CommunicationRepository(BaseRepository):
    def __init__(self):
        super().__init__("communications")

    async def ensure_indexes(self) -> None:
        await self.collection.create_index(
            [("eventId", ASCENDING), ("recipientId", ASCENDING), ("channel", ASCENDING)],
            unique=True,
            name="uq_communication_event_recipient_channel",
        )
        await self.collection.create_index(
            [("recipientId", ASCENDING), ("createdAt", DESCENDING)],
            name="ix_communication_recipient_created",
        )
        await self.collection.create_index(
            [("orderId", ASCENDING), ("createdAt", DESCENDING)],
            name="ix_communication_order_created",
        )

    async def create_once(self, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Insert one event/recipient record; return the existing record on duplicate."""
        now = datetime.utcnow()
        document = {**data, "createdAt": now, "updatedAt": now}
        try:
            result = await self.collection.insert_one(document)
            document["_id"] = result.inserted_id
            return document
        except Exception as exc:
            # Duplicate event delivery is expected under retries; only return a
            # matching record when the unique idempotency key already exists.
            existing = await self.find_one({
                "eventId": data["eventId"],
                "recipientId": data["recipientId"],
                "channel": data.get("channel", "whatsapp"),
            })
            if existing:
                return existing
            raise exc

    async def claim_for_send(self, communication_id: str) -> bool:
        """Atomically claim a pending communication before calling a provider."""
        from bson import ObjectId
        from bson.errors import InvalidId
        from pymongo import ReturnDocument

        try:
            oid = ObjectId(communication_id)
        except (InvalidId, TypeError):
            return False
        claimed = await self.collection.find_one_and_update(
            {"_id": oid, "status": "pending", "deletedAt": None},
            {"$set": {"status": "sending", "updatedAt": datetime.utcnow()}},
            return_document=ReturnDocument.AFTER,
        )
        return claimed is not None

    async def set_send_result(self, communication_id: str, status: str) -> bool:
        from bson import ObjectId
        from bson.errors import InvalidId

        if status not in {"provider_accepted", "failed"}:
            return False
        try:
            oid = ObjectId(communication_id)
        except (InvalidId, TypeError):
            return False
        now = datetime.utcnow()
        return await self.update(
            {"_id": oid, "deletedAt": None},
            {"status": status, "providerAcceptedAt": now if status == "provider_accepted" else None, "updatedAt": now},
        )

    async def get_for_order(self, order_id: str, skip: int = 0, limit: int = 50) -> List[Dict[str, Any]]:
        return await self.find_many(
            {"orderId": order_id, "deletedAt": None},
            skip=skip,
            limit=limit,
            sort=[("createdAt", DESCENDING)],
        )

    async def get_for_recipient(
        self, recipient_id: str, skip: int = 0, limit: int = 50
    ) -> List[Dict[str, Any]]:
        return await self.find_many(
            {"recipientId": recipient_id, "deletedAt": None},
            skip=skip,
            limit=limit,
            sort=[("createdAt", -1)],
        )

    async def update_status(
        self, communication_id: str, recipient_id: str, status: str
    ) -> bool:
        from bson import ObjectId
        from bson.errors import InvalidId

        try:
            oid = ObjectId(communication_id)
        except (InvalidId, TypeError):
            return False
        now = datetime.utcnow()
        fields: Dict[str, Any] = {"status": status, "updatedAt": now}
        if status == "opened":
            fields["openedAt"] = now
        elif status == "manually_confirmed_sent":
            fields["manuallyConfirmedSentAt"] = now
        return await self.update(
            {"_id": oid, "recipientId": recipient_id, "deletedAt": None},
            fields,
        )


communication_repository = CommunicationRepository()
