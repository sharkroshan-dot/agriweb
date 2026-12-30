"""Scheduled conversation retention and archive maintenance."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict

from celery import shared_task

from app.database.mongodb import MongoDB

logger = logging.getLogger(__name__)

TERMINAL_ORDER_STATES = ["delivered", "picked_up", "cancelled", "refunded"]


async def archive_completed_conversations_async() -> Dict[str, int]:
    """Archive eligible order and delivery chats without deleting their history.

    The chat service owns the retention calculation and audit event. This
    scheduled task simply discovers terminal orders and asks that service to
    evaluate both contextual conversation IDs. It is safe to run repeatedly.
    """
    await MongoDB.connect()
    scanned = 0
    archived = 0
    errors = 0
    try:
        from app.repositories.order_repository import order_repository
        from app.repositories.chat_repository import chat_repository
        from app.api.v1.chat import _sync_completed_conversation_archive

        orders = await order_repository.find_many(
            {
                "deletedAt": None,
                "$or": [
                    {"orderStatus": {"$in": TERMINAL_ORDER_STATES}},
                    {"status": {"$in": TERMINAL_ORDER_STATES}},
                ],
            },
            limit=5000,
            sort=[("updatedAt", 1)],
        )

        for order in orders or []:
            order_id = str(order.get("_id") or order.get("id") or "").strip()
            if not order_id:
                continue
            for prefix in ("order-chat-", "delivery-chat-"):
                conversation_id = f"{prefix}{order_id}"
                try:
                    conversation = await chat_repository.get_conversation(conversation_id)
                    if not conversation:
                        continue
                    scanned += 1
                    was_archived = conversation.get("status") == "archived"
                    updated = await _sync_completed_conversation_archive(
                        conversation_id, conversation
                    )
                    if not was_archived and updated and updated.get("status") == "archived":
                        archived += 1
                except Exception:
                    errors += 1
                    logger.exception(
                        "Scheduled conversation retention check failed for %s",
                        conversation_id,
                    )
        logger.info(
            "Conversation retention sweep completed: scanned=%s newly_archived=%s errors=%s",
            scanned,
            archived,
            errors,
        )
        return {"scanned": scanned, "archived": archived, "errors": errors}
    finally:
        await MongoDB.close()


@shared_task(bind=True, name="agriconnect.chat.archive_completed_conversations")
def archive_completed_conversations_task(self) -> Dict[str, Any]:
    """Celery entry point invoked by Beat every 15 minutes."""
    return asyncio.run(archive_completed_conversations_async())
