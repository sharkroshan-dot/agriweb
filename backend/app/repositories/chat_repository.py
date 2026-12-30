from typing import Optional, Dict, Any, List
from datetime import datetime
import asyncio
from bson import ObjectId
from app.repositories.base_repository import BaseRepository
import logging

logger = logging.getLogger(__name__)


class ChatRepository(BaseRepository):
    """Persistent chat conversations + messages in MongoDB.

    Conversation ids are natural strings (e.g. ``delivery-chat-{orderId}``), so
    they are stored as the ``_id`` and a mirror ``id`` field for convenience.
    Messages are separate documents keyed by ``conversation_id`` and sorted by
    ``created_at``.
    """

    def __init__(self):
        super().__init__("chat_conversations")

    async def upsert_conversation(self, conv: Dict[str, Any]) -> None:
        conv_id = conv.get("id")
        if not conv_id:
            return
        data = dict(conv)
        created = data.get("created_at") or datetime.utcnow()
        data["created_at"] = created
        data["updated_at"] = datetime.utcnow()
        set_data = {k: v for k, v in data.items() if k != "created_at"}
        try:
            await self.collection.update_one(
                {"_id": conv_id},
                {"$set": set_data, "$setOnInsert": {"created_at": created}},
                upsert=True,
            )
        except Exception as e:
            logger.error(f"Error upserting conversation {conv_id}: {e}")

    async def get_conversation(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        return await self.find_one({"id": conversation_id})

    async def _delivery_chat_ids_for_user(self, user_id: str) -> List[str]:
        """Conversation ids for `delivery-chat-{orderId}` threads the user may
        access: any order where they are the farmer or the customer."""
        try:
            from app.repositories.order_repository import order_repository

            ids = [user_id]
            try:
                ids.append(str(ObjectId(user_id)))
            except Exception:
                pass
            delivery_profile_ids = []
            try:
                from app.repositories.delivery_repository import delivery_repository
                profile = await delivery_repository.get_by_user_id(user_id)
                if profile and profile.get("_id"):
                    delivery_profile_ids.append(profile["_id"])
                    delivery_profile_ids.append(str(profile["_id"]))
            except Exception:
                logger.debug("Delivery profile lookup skipped for chat inbox", exc_info=True)
            assignment_refs = list(dict.fromkeys(ids + delivery_profile_ids))
            orders = await order_repository.find_many(
                {"$or": [
                    {"farmerId": {"$in": ids}},
                    {"customerId": {"$in": ids}},
                    {"deliveryPartnerId": {"$in": assignment_refs}},
                ]},
                limit=500,
            )
            return [f"delivery-chat-{str(o.get('_id'))}" for o in (orders or []) if o.get("_id")]
        except Exception as e:
            logger.error(f"Failed to resolve delivery chats for {user_id}: {e}")
            return []

    async def _warehouse_chat_ids_for_user(self, user_id: str) -> List[str]:
        """Conversation ids for orders handled by the authenticated warehouse manager."""
        try:
            from app.services.warehouse_service import WarehouseService
            from app.repositories.order_repository import order_repository

            warehouse = await WarehouseService.get_warehouse_by_manager(user_id)
            if not warehouse or not warehouse.get("_id"):
                return []
            wid = str(warehouse["_id"])
            values = [wid]
            try:
                values.append(ObjectId(wid))
            except Exception:
                pass
            orders = await order_repository.find_many(
                {"warehouseId": {"$in": values}},
                limit=500,
            )
            return list(dict.fromkeys(
                [f"delivery-chat-{str(o.get('_id'))}" for o in (orders or []) if o.get("_id")]
                + [f"order-chat-{str(o.get('_id'))}" for o in (orders or []) if o.get("_id")]
            ))
        except Exception as e:
            logger.error(f"Failed to resolve warehouse chats for {user_id}: {e}")
            return []

    async def _order_chat_ids_for_user(self, user_id: str) -> List[str]:
        """Conversation ids for `order-chat-{orderId}` threads the user may
        access (customer <-> farmer threads)."""
        try:
            from app.repositories.order_repository import order_repository

            ids = [user_id]
            try:
                ids.append(str(ObjectId(user_id)))
            except Exception:
                pass
            delivery_profile_ids = []
            try:
                from app.repositories.delivery_repository import delivery_repository
                profile = await delivery_repository.get_by_user_id(user_id)
                if profile and profile.get("_id"):
                    delivery_profile_ids.append(profile["_id"])
                    delivery_profile_ids.append(str(profile["_id"]))
            except Exception:
                logger.debug("Delivery profile lookup skipped for chat inbox", exc_info=True)
            assignment_refs = list(dict.fromkeys(ids + delivery_profile_ids))
            orders = await order_repository.find_many(
                {"$or": [
                    {"farmerId": {"$in": ids}},
                    {"customerId": {"$in": ids}},
                    {"deliveryPartnerId": {"$in": assignment_refs}},
                ]},
                limit=500,
            )
            return [f"order-chat-{str(o.get('_id'))}" for o in (orders or []) if o.get("_id")]
        except Exception as e:
            logger.error(f"Failed to resolve order chats for {user_id}: {e}")
            return []

    async def _rfq_chat_ids_for_user(self, user_id: str) -> List[str]:
        """Conversation ids for `rfq-chat-{rfqId}` threads the user may access:
        RFQs where they are the business buyer or the farmer with an offer."""
        try:
            from app.repositories.base_repository import BaseRepository

            ids = [user_id]
            try:
                ids.append(str(ObjectId(user_id)))
            except Exception:
                pass
            rfq_repo = BaseRepository("b2b_rfqs")
            offer_repo = BaseRepository("b2b_offers")
            # As a business buyer: their own RFQs.
            business_rfqs = await rfq_repo.find_many(
                {"businessUserId": {"$in": ids}, "deletedAt": None},
                limit=500,
            )
            # As a farmer: RFQs they have made an offer on.
            offers = await offer_repo.find_many(
                {"farmerId": {"$in": ids}, "deletedAt": None},
                limit=500,
            )
            rfq_ids = {str(o.get("_id")) for o in (business_rfqs or []) if o.get("_id")}
            rfq_ids.update(str(o.get("rfqId")) for o in (offers or []) if o.get("rfqId"))
            return [f"rfq-chat-{rid}" for rid in rfq_ids if rid]
        except Exception as e:
            logger.error(f"Failed to resolve RFQ chats for {user_id}: {e}")
            return []

    async def _product_chat_ids_for_user(self, user_id: str) -> List[str]:
        """Conversation ids for product discussions owned by the authenticated farmer."""
        try:
            from app.repositories.product_repository import product_repository
            ids = [user_id]
            try:
                ids.append(ObjectId(user_id))
            except Exception:
                pass
            products = await product_repository.find_many(
                {"farmerId": {"$in": ids}, "deletedAt": None},
                limit=500,
            )
            return [f"product-chat-{str(p.get('_id'))}" for p in (products or []) if p.get("_id")]
        except Exception as e:
            logger.error(f"Failed to resolve product chats for {user_id}: {e}")
            return []

    async def _cooperative_chat_ids_for_user(self, user_id: str) -> List[str]:
        """Group-chat ids for active cooperative memberships."""
        try:
            from app.repositories.base_repository import BaseRepository
            ids = [user_id]
            try:
                ids.append(str(ObjectId(user_id)))
            except Exception:
                pass
            member_repo = BaseRepository("cooperative_members")
            memberships = await member_repo.find_many(
                {"userId": {"$in": ids}, "status": "active", "deletedAt": None},
                limit=200,
            )
            return [
                f"cooperative-chat-{str(m.get('cooperativeId'))}"
                for m in (memberships or [])
                if m.get("cooperativeId")
            ]
        except Exception as e:
            logger.error(f"Failed to resolve cooperative chats for {user_id}: {e}")
            return []

    async def _operational_chat_ids_for_user(self, user_id: str) -> List[str]:
        """Discover assigned pickup-route and facility chats from live records."""
        ids: List[str] = []
        user_refs: List[Any] = [user_id]
        if ObjectId.is_valid(str(user_id)):
            user_refs.append(ObjectId(str(user_id)))

        try:
            from app.repositories.base_repository import BaseRepository
            from app.repositories.warehouse_pickup_route_repository import warehouse_pickup_route_repository
            from app.repositories.warehouse_collection_repository import warehouse_collection_repository
            from app.repositories.delivery_repository import delivery_repository

            route_ids = set()
            profile = None
            try:
                profile = await delivery_repository.get_by_user_id(user_id)
            except Exception:
                logger.debug("Delivery profile lookup skipped during operational chat discovery", exc_info=True)
            if profile and profile.get("_id"):
                partner_id = str(profile["_id"])
                if ObjectId.is_valid(partner_id):
                    for route in await warehouse_pickup_route_repository.get_by_partner(partner_id):
                        if route.get("_id"):
                            route_ids.add(str(route["_id"]))
            if ObjectId.is_valid(str(user_id)):
                for route in await warehouse_pickup_route_repository.get_by_partner(str(user_id)):
                    if route.get("_id"):
                        route_ids.add(str(route["_id"]))

            # A farmer sees a route when one of its collection jobs is assigned
            # to that route and belongs to the farmer.
            collection_repo = warehouse_collection_repository
            farmer_jobs = await collection_repo.find_many(
                {
                    "farmerId": {"$in": user_refs},
                    "pickupRouteId": {"$nin": [None, ""]},
                    "deletedAt": None,
                },
                limit=500,
            )
            for job in farmer_jobs or []:
                if job.get("pickupRouteId"):
                    route_ids.add(str(job["pickupRouteId"]))

            # Warehouse managers see every farm-collection route created by
            # their own warehouse.
            try:
                from app.services.warehouse_service import WarehouseService
                warehouse = await WarehouseService.get_warehouse_by_manager(user_id)
            except Exception:
                warehouse = None
            if warehouse and warehouse.get("_id"):
                wid = str(warehouse["_id"])
                for route in await warehouse_pickup_route_repository.get_by_warehouse(wid):
                    if route.get("_id"):
                        route_ids.add(str(route["_id"]))

            # Materialize or refresh each contextual route chat from its actual
            # route, stop, collection and assignment records.
            from app.services.chat_event_service import (
                _ensure_pickup_route_conversation,
                _ensure_facility_conversation,
            )
            for route_id in route_ids:
                try:
                    conversation_id = await _ensure_pickup_route_conversation(route_id)
                    if conversation_id:
                        ids.append(conversation_id)
                except Exception:
                    logger.exception("Could not materialize pickup route chat %s", route_id)

            # Incoming Stock chats are discovered from the receiving record
            # for warehouse managers, farmers, assigned collection teams and
            # route partners. The chat builder rehydrates current participants.
            # Resolve facilities before constructing incoming-stock filters.
            # The previous ordering referenced facility_refs before assignment.
            facilities = BaseRepository("warehouses")
            facility_query = {
                "$or": [
                    {"managerId": {"$in": user_refs}},
                    {"userId": {"$in": user_refs}},
                    {"ownerId": {"$in": user_refs}},
                ],
                "deletedAt": None,
            }
            managed_facilities = await facilities.find_many(facility_query, limit=50)
            facility_ids = set()
            facility_refs: List[Any] = []
            for facility in managed_facilities or []:
                if facility.get("_id"):
                    facility_id = str(facility["_id"])
                    facility_ids.add(facility_id)
                    facility_refs.extend([facility_id, facility["_id"]])
                parent_id = facility.get("parentWarehouseId")
                if parent_id:
                    facility_id = str(parent_id)
                    facility_ids.add(facility_id)
                    facility_refs.extend([facility_id, parent_id])

            incoming_repo = BaseRepository("incoming_stock")
            incoming_filters = []
            if user_refs:
                incoming_filters.extend([
                    {"warehouseId": {"$in": user_refs}},
                    {"farmerId": {"$in": user_refs}},
                ])
            if facility_refs:
                incoming_filters.append({"warehouseId": {"$in": list(dict.fromkeys(facility_refs))}})
            if route_ids:
                route_refs = []
                for route_id in route_ids:
                    route_refs.extend([route_id, ObjectId(route_id) if ObjectId.is_valid(route_id) else route_id])
                incoming_filters.append({"pickupRouteId": {"$in": list(dict.fromkeys(route_refs))}})
            if profile and profile.get("_id"):
                collection_refs = [profile["_id"], str(profile["_id"])]
                team_jobs = await warehouse_collection_repository.find_many({
                    "collectionTeamId": {"$in": collection_refs},
                    "deletedAt": None,
                }, limit=500)
                for job in team_jobs or []:
                    incoming_id = job.get("incomingStockId")
                    if incoming_id:
                        incoming_filters.append({
                            "_id": {"$in": [
                                ObjectId(str(incoming_id)) if ObjectId.is_valid(str(incoming_id)) else str(incoming_id),
                                str(incoming_id),
                            ]}
                        })
            if incoming_filters:
                from app.services.chat_event_service import _ensure_incoming_stock_conversation
                incoming_rows = await incoming_repo.find_many({
                    "$or": incoming_filters,
                    "deletedAt": None,
                }, limit=500)
                for incoming in incoming_rows or []:
                    incoming_id = str(incoming.get("_id") or incoming.get("id") or "")
                    if not incoming_id:
                        continue
                    try:
                        conversation_id = await _ensure_incoming_stock_conversation(incoming_id)
                        if conversation_id:
                            ids.append(conversation_id)
                    except Exception:
                        logger.exception("Could not materialize incoming stock chat %s", incoming_id)

            # Main warehouse and local-hub facility IDs were resolved before
            # incoming-stock discovery so the same canonical IDs can be used
            # for both incoming stock and transfer/facility conversations.
            # Find transfers relevant to this user's managed facility, assigned
            # delivery profile, or own customer/farmer order. These are separate
            # conversation threads from the ordinary order chat.
            try:
                from app.repositories.order_repository import order_repository
                transfer_refs: List[Any] = []
                own_orders = await order_repository.find_many(
                    {"$or": [
                        {"customerId": {"$in": user_refs}},
                        {"farmerId": {"$in": user_refs}},
                        {"deliveryPartnerId": {"$in": (
                            user_refs + [profile.get("_id"), str(profile.get("_id"))]
                            if profile and profile.get("_id") else user_refs
                        )}},
                    ]},
                    limit=500,
                )
                for order in own_orders or []:
                    order_id = order.get("_id") or order.get("id")
                    if order_id:
                        transfer_refs.extend([str(order_id), order_id])
            except Exception:
                logger.debug("Order references for operational transfer chats could not be loaded", exc_info=True)

            transfer_filters = []
            if facility_refs:
                for field in (
                    "sourceWarehouseId", "destinationWarehouseId",
                    "fromWarehouseId", "toWarehouseId", "warehouseId",
                    "hubId", "sourceHubId", "destinationHubId", "localHubId",
                ):
                    transfer_filters.append({field: {"$in": list(dict.fromkeys(facility_refs))}})
            if transfer_refs:
                transfer_filters.append({"orderId": {"$in": list(dict.fromkeys(transfer_refs))}})
            if transfer_filters:
                from app.services.chat_event_service import _ensure_transfer_conversation
                for collection_name in ("warehouse_order_transfers",):
                    try:
                        transfer_repo = BaseRepository(collection_name)
                        transfer_rows = await transfer_repo.find_many(
                            {"$or": transfer_filters, "deletedAt": None},
                            limit=500,
                        )
                        for transfer in transfer_rows or []:
                            transfer_id = str(transfer.get("_id") or transfer.get("id") or "")
                            if not transfer_id:
                                continue
                            conversation_id = await _ensure_transfer_conversation(transfer_id)
                            if conversation_id:
                                ids.append(conversation_id)
                    except Exception:
                        logger.debug("Could not discover %s for %s", collection_name, user_id, exc_info=True)

            for facility_id in facility_ids:
                try:
                    conversation_id = await _ensure_facility_conversation(facility_id)
                    if conversation_id:
                        ids.append(conversation_id)
                except Exception:
                    logger.exception("Could not materialize facility chat %s", facility_id)
        except Exception:
            logger.exception("Could not discover operational conversations for %s", user_id)

        return list(dict.fromkeys(ids))

    async def get_conversations(
        self,
        user_id: Optional[str] = None,
        limit: int = 200,
        role: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if user_id:
            ids = [user_id]
            try:
                ids.append(str(ObjectId(user_id)))
            except Exception:
                pass

            # Discover only the business records that can belong to this role.
            # Running every discovery pipeline for every account caused ordinary
            # customer inbox requests to scan pickup routes, facilities, RFQs,
            # cooperatives and products they could never access.
            normalized_role = str(role or "").strip().lower()
            if not normalized_role:
                try:
                    from app.repositories.user_repository import user_repository
                    user = await user_repository.get_by_id(user_id)
                    normalized_role = str((user or {}).get("role") or "customer").lower()
                except Exception:
                    normalized_role = "customer"

            role_aliases = {
                "buyer": "business", "wholesaler": "business", "business_buyer": "business",
                "cooperative": "farmer", "producer": "farmer",
                "warehouse_manager": "warehouse", "warehouse_admin": "warehouse",
                "warehouse_staff": "warehouse", "main_warehouse": "warehouse",
                "local_hub": "warehouse", "localhub": "warehouse", "hub": "warehouse",
                "hub_manager": "warehouse", "local_hub_manager": "warehouse",
                "delivery_partner": "delivery", "delivery_agent": "delivery",
                "delivery_manager": "delivery", "driver": "delivery", "partner": "delivery",
                "pickup_team": "delivery",
            }
            normalized_role = role_aliases.get(normalized_role, normalized_role)

            discovery = {}
            discovery["delivery"] = self._delivery_chat_ids_for_user(user_id)
            discovery["orders"] = self._order_chat_ids_for_user(user_id)
            if normalized_role in {"farmer", "business", "admin", "super_admin", "operations", "finance", "finance_admin"}:
                discovery["rfq"] = self._rfq_chat_ids_for_user(user_id)
            if normalized_role in {"farmer", "admin", "super_admin", "operations"}:
                discovery["cooperative"] = self._cooperative_chat_ids_for_user(user_id)
            if normalized_role in {"farmer", "admin", "super_admin", "operations", "finance", "finance_admin"}:
                discovery["product"] = self._product_chat_ids_for_user(user_id)
            if normalized_role in {"warehouse", "admin", "super_admin", "operations", "finance", "finance_admin"}:
                discovery["warehouse"] = self._warehouse_chat_ids_for_user(user_id)
            if normalized_role in {"farmer", "warehouse", "delivery", "admin", "super_admin", "operations"}:
                discovery["operational"] = self._operational_chat_ids_for_user(user_id)

            discovery_results = await asyncio.gather(*discovery.values(), return_exceptions=True)
            discovered = {}
            for key, result in zip(discovery.keys(), discovery_results):
                if isinstance(result, Exception):
                    logger.warning("Chat %s discovery failed for %s: %s", key, user_id, result)
                    discovered[key] = []
                else:
                    discovered[key] = result or []

            delivery_ids = discovered.get("delivery", [])
            order_ids = discovered.get("orders", [])
            rfq_ids = discovered.get("rfq", [])
            cooperative_ids = discovered.get("cooperative", [])
            product_ids = discovered.get("product", [])
            warehouse_ids = discovered.get("warehouse", [])
            operational_ids = discovered.get("operational", [])
            support_ids = [f"support-{user_id}"]
            official_ids = [f"official-{user_id}"]
            privileged_context_ids: List[str] = []
            # Admin/Super Admin/Operations/Finance can audit contextual business
            # conversations. Support roles remain limited to support cases.
            # The chat API revalidates every thread before returning it.
            # Staff inboxes can review all user-specific official/payment
            # conversations. Each thread remains owned by one user and access
            # is checked again by the chat API before metadata is returned.
            try:
                if normalized_role in {"support", "admin", "super_admin", "operations", "finance", "finance_admin"}:
                    support_threads = await self.find_many(
                        {"conversation_type": "support", "status": {"$ne": "archived"}},
                        limit=500,
                    )
                    support_ids.extend(str(item.get("id")) for item in support_threads if item.get("id"))
                if role in {"admin", "super_admin", "operations", "finance", "finance_admin"}:
                    official_threads = await self.find_many(
                        {"conversation_type": "official", "status": {"$ne": "archived"}},
                        limit=1000,
                    )
                    official_ids.extend(str(item.get("id")) for item in official_threads if item.get("id"))
                    product_threads = await self.find_many(
                        {"conversation_type": "product", "status": {"$ne": "archived"}},
                        limit=500,
                    )
                    product_ids.extend(str(item.get("id")) for item in product_threads if item.get("id"))
                    audit_threads = await self.find_many(
                        {
                            "conversation_type": {"$in": [
                                "order", "customer", "delivery", "product", "cooperative",
                                "b2b", "rfq", "pickup_route", "transfer", "facility",
                            ]},
                            "status": {"$ne": "archived"},
                        },
                        limit=2000,
                    )
                    privileged_context_ids.extend(
                        str(item.get("id")) for item in audit_threads if item.get("id")
                    )
            except Exception as e:
                logger.warning(f"Unable to expand authorized operations inbox for {user_id}: {e}")
            linked_ids = list(dict.fromkeys(
                delivery_ids + order_ids + rfq_ids + cooperative_ids + product_ids
                + warehouse_ids + operational_ids + support_ids + official_ids
                + privileged_context_ids
            ))
            pipeline = [
                {
                    "$match": {
                        "$or": [
                            {"participants.id": {"$in": ids}},
                            {"id": {"$in": linked_ids}},
                        ]
                    }
                },
                {"$sort": {"updated_at": -1}},
                {"$limit": limit},
            ]
            results = await self.aggregate(pipeline)
            return results or []
        return await self.find_many({}, limit=limit, sort=[("updated_at", -1)])

    async def update_last_message(
        self,
        conversation_id: str,
        last_message: Dict[str, Any],
    ) -> None:
        try:
            created_at = last_message.get("created_at")
            await self.collection.update_one(
                {
                    "id": conversation_id,
                    "$or": [
                        {"last_message.created_at": {"$exists": False}},
                        {"last_message.created_at": None},
                        {"last_message.created_at": {"$lte": created_at}},
                    ],
                },
                {
                    "$set": {
                        "last_message": last_message,
                        "updated_at": datetime.utcnow(),
                    }
                },
            )
        except Exception as e:
            logger.error(f"Error updating last message for {conversation_id}: {e}")

    async def mark_read(self, conversation_id: str, user_id: str) -> None:
        try:
            # Read state is per account. Do not clear another participant's
            # unread count when this user opens the shared conversation.
            await self.collection.update_one(
                {"id": conversation_id},
                {"$set": {
                    f"last_read_by.{user_id}": datetime.utcnow(),
                    "updated_at": datetime.utcnow(),
                }},
            )
        except Exception as e:
            logger.error(f"Error marking conversation read: {e}")


class ChatMessageRepository(BaseRepository):
    def __init__(self):
        super().__init__("chat_messages")

    async def count_unread_for_user(
        self,
        conversation_id: str,
        user_id: str,
        last_read_at: Optional[datetime] = None,
    ) -> int:
        """Count incoming messages after this user's last read marker."""
        query: Dict[str, Any] = {
            "conversation_id": conversation_id,
            "sender_id": {"$ne": user_id},
            # New messages use per-user receipts. Legacy rows that predate
            # read_by are counted only while their old global read_at is empty.
            "$or": [
                {"read_by": {"$exists": True, "$ne": user_id}},
                {"read_by": {"$exists": False}, "read_at": None},
            ],
        }
        if last_read_at:
            query["created_at"] = {"$gt": last_read_at}
        return await self.count(query)

    async def get_attention_counts(
        self,
        conversation_ids: List[str],
        user_id: str,
    ) -> Dict[str, Dict[str, int]]:
        """Summarize urgent and unanswered interactive messages per inbox thread.

        Attention is recipient-specific: messages sent by the current user are
        never counted as actions awaiting their own response.
        """
        ids = [str(value) for value in conversation_ids if value]
        if not ids:
            return {}
        urgent_levels = ["urgent", "high", "critical"]
        pipeline = [
            {
                "$match": {
                    "conversation_id": {"$in": ids},
                    "sender_id": {"$ne": str(user_id)},
                    "$or": [
                        {"action_status": "pending"},
                        {"priority": {"$in": urgent_levels}},
                        {"notification.priority": {"$in": urgent_levels}},
                    ],
                }
            },
            {
                "$group": {
                    "_id": "$conversation_id",
                    "action_required_count": {
                        "$sum": {"$cond": [{"$eq": ["$action_status", "pending"]}, 1, 0]}
                    },
                    "urgent_count": {
                        "$sum": {
                            "$cond": [
                                {
                                    "$or": [
                                        {"$in": ["$priority", urgent_levels]},
                                        {"$in": ["$notification.priority", urgent_levels]},
                                    ]
                                },
                                1,
                                0,
                            ]
                        }
                    },
                    "pinned_message_count": {
                        "$sum": {
                            "$cond": [
                                {"$in": [str(user_id), {"$ifNull": ["$pinned_by", []]}]},
                                1,
                                0,
                            ]
                        }
                    },
                }
            },
        ]
        try:
            rows = await self.aggregate(pipeline)
            summary = {
                str(row.get("_id")): {
                    "action_required_count": int(row.get("action_required_count") or 0),
                    "urgent_count": int(row.get("urgent_count") or 0),
                    "pinned_message_count": 0,
                }
                for row in (rows or [])
                if row.get("_id")
            }
            pinned_rows = await self.aggregate([
                {
                    "$match": {
                        "conversation_id": {"$in": ids},
                        "pinned_by": str(user_id),
                    }
                },
                {"$group": {"_id": "$conversation_id", "count": {"$sum": 1}}},
            ])
            for row in pinned_rows or []:
                if row.get("_id"):
                    summary.setdefault(str(row["_id"]), {
                        "action_required_count": 0, "urgent_count": 0, "pinned_message_count": 0
                    })
                    summary[str(row["_id"])]["pinned_message_count"] = int(row.get("count") or 0)
            return summary
        except Exception as e:
            logger.error("Could not calculate chat attention counts: %s", e, exc_info=True)
            return {}

    async def add_message(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        msg.setdefault("created_at", datetime.utcnow())
        inserted_id = await self.create(msg)
        if not inserted_id:
            return None
        # Mirror the Mongo _id into a stable string `id` field (same convention
        # as conversations) so clients can key and de-duplicate messages.
        try:
            await self.collection.update_one(
                {"_id": ObjectId(inserted_id)},
                {"$set": {"id": inserted_id}},
            )
        except Exception as e:
            logger.error(f"Error mirroring message id for {inserted_id}: {e}")
        return {**msg, "id": inserted_id}

    async def upsert_notification_event(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Idempotently store one notification using its deterministic event key."""
        event_key = str(msg.get("event_key") or "").strip()
        if not event_key:
            return None
        doc = dict(msg)
        doc.pop("_id", None)
        doc.setdefault("created_at", datetime.utcnow())
        doc["id"] = event_key
        try:
            # A deterministic _id makes this safe against duplicate inserts when
            # a live notification and a history backfill arrive concurrently.
            await self.collection.update_one(
                {"_id": event_key},
                {"$setOnInsert": doc},
                upsert=True,
            )
            saved = await self.find_one({"_id": event_key})
            if saved:
                saved.setdefault("id", event_key)
            return saved
        except Exception as e:
            logger.error("Error upserting notification event %s: %s", event_key, e, exc_info=True)
            return None

    async def get_messages(
        self,
        conversation_id: str,
        limit: int = 5000,
    ) -> List[Dict[str, Any]]:
        messages = await self.find_many(
            {"conversation_id": conversation_id},
            limit=limit,
            sort=[("created_at", 1)],
        )
        # Legacy rows created before the `id` mirror exist may lack it; derive
        # it from `_id` so every payload exposes a stable string id.
        for m in messages or []:
            if not m.get("id"):
                m["id"] = str(m.get("_id", ""))
        return messages or []


chat_repository = ChatRepository()
chat_message_repository = ChatMessageRepository()


class ChatUserPreferencesRepository(BaseRepository):
    """Per-account inbox preferences; never written to shared conversation data."""

    ALLOWED_FLAGS = {"pinned_conversations", "priority_conversations", "archived_conversations", "muted_conversations", "deleted_conversations"}

    def __init__(self):
        super().__init__("chat_user_preferences")

    async def get_for_user(self, user_id: str) -> Dict[str, Any]:
        pref = await self.find_one({"_id": str(user_id)}) or {}
        return {
            "pinned_conversations": list(pref.get("pinned_conversations") or []),
            "priority_conversations": list(pref.get("priority_conversations") or []),
            "archived_conversations": list(pref.get("archived_conversations") or []),
            "muted_conversations": list(pref.get("muted_conversations") or []),
            "deleted_conversations": list(pref.get("deleted_conversations") or []),
        }

    async def set_flag(self, user_id: str, conversation_id: str, flag: str, enabled: bool) -> bool:
        if flag not in self.ALLOWED_FLAGS:
            return False
        operator = "$addToSet" if enabled else "$pull"
        try:
            await self.collection.update_one(
                {"_id": str(user_id)},
                {
                    operator: {flag: str(conversation_id)},
                    "$set": {"updated_at": datetime.utcnow()},
                    "$setOnInsert": {"created_at": datetime.utcnow()},
                },
                upsert=True,
            )
            return True
        except Exception as e:
            logger.error("Error updating chat preference for %s: %s", user_id, e, exc_info=True)
            return False


chat_user_preferences_repository = ChatUserPreferencesRepository()
