from typing import Optional, Dict, Any, List
from bson import ObjectId
from datetime import datetime
from app.database.mongodb import MongoDB
from app.repositories.warehouse_repository import warehouse_repository
from app.repositories.warehouse_stock_repository import warehouse_stock_repository
from app.repositories.incoming_stock_repository import incoming_stock_repository
from app.repositories.warehouse_pickup_route_repository import warehouse_pickup_route_repository
from app.repositories.outgoing_stock_repository import outgoing_stock_repository
from app.repositories.cold_storage_repository import cold_storage_repository
from app.repositories.warehouse_transfer_repository import warehouse_transfer_repository
from app.schemas.warehouse import (
    WarehouseCreate, WarehouseUpdate,
    WarehouseStockCreate, WarehouseStockUpdate,
    IncomingStockCreate,
    OutgoingStockCreate, OutgoingStockUpdate,
    ColdStorageCreate, ColdStorageUpdate,
    WarehouseTransferCreate
)
from app.services.notification_service import NotificationService
from app.services.user_service import UserService
import logging

logger = logging.getLogger(__name__)

_PICKUP_ROUTE_RECEIPT_STATUSES = {
    "received", "quality_check", "quality_passed", "ready_to_store",
    "stored", "approved", "rejected", "cancelled",
}


def _pickup_route_incoming_status(
    route_has_returned: bool,
    current_status: Optional[str],
    receipt_recorded: bool = False,
) -> str:
    status = str(current_status or "").strip().lower()
    if status in _PICKUP_ROUTE_RECEIPT_STATUSES:
        return current_status or "in_transit"
    if receipt_recorded:
        return "received"
    if route_has_returned:
        return "arrived_at_destination"
    return current_status or "in_transit"


class WarehouseService:
    """Warehouse service with business logic."""

    @staticmethod
    async def create_warehouse(data: WarehouseCreate) -> Optional[Dict[str, Any]]:
        warehouse_id = await warehouse_repository.create_warehouse(data.dict())
        if not warehouse_id:
            return None
        return await warehouse_repository.get_by_id(warehouse_id)

    @staticmethod
    async def get_warehouse(warehouse_id: str) -> Optional[Dict[str, Any]]:
        return await warehouse_repository.get_by_id(warehouse_id)

    @staticmethod
    async def get_warehouse_by_manager(manager_id: str) -> Optional[Dict[str, Any]]:
        """Resolve the warehouse owned by a warehouse account.

        Older accounts may not have a warehouse profile yet. Provision a minimal
        profile on first authenticated access so warehouse APIs do not return 404.
        Physical capacity is configured by the manager; used capacity is derived
        from live inventory records.
        """
        warehouse = await warehouse_repository.get_by_manager(manager_id)
        if warehouse:
            return warehouse
        try:
            user = await UserService.get_user_by_id(manager_id)
            if not user or str(user.get("role") or "").lower() != "warehouse":
                return None
            first = str(user.get("firstName") or user.get("name") or "Warehouse").strip()
            last = str(user.get("lastName") or "").strip()
            display_name = f"{first} {last}".strip()
            now = datetime.utcnow()
            warehouse_id = await warehouse_repository.create_warehouse({
                "userId": ObjectId(manager_id),
                "managerId": ObjectId(manager_id),
                "name": f"{display_name} Warehouse",
                "warehouseName": f"{display_name} Warehouse",
                "location": {},
                "address": {},
                "totalCapacity": 0,
                "coldStorageCapacity": 0,
                "usedCapacity": 0,
                "coldStorageUsed": 0,
                "serviceAreas": [],
                "supportedStorageTypes": [],
                "isActive": True,
                "isVerified": False,
                "deletedAt": None,
                "createdAt": now,
                "updatedAt": now,
            })
            if warehouse_id:
                return await warehouse_repository.get_by_manager(manager_id)
        except Exception:
            logger.exception("Failed to provision warehouse profile for manager %s", manager_id)
        return None

    @staticmethod
    async def find_best_warehouse(
        location: Dict[str, Any],
        required_capacity: float = 0,
        storage_type: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Select the nearest suitable warehouse instead of using a district mapping."""
        if not isinstance(location, dict):
            return None
        coordinates = location.get("coordinates")
        if isinstance(coordinates, (list, tuple)) and len(coordinates) >= 2:
            lng, lat = float(coordinates[0]), float(coordinates[1])
        else:
            lat = location.get("lat", location.get("latitude"))
            lng = location.get("lng", location.get("lon", location.get("longitude")))
            if lat is None or lng is None:
                return None
            lat, lng = float(lat), float(lng)
        return await warehouse_repository.find_best_warehouse(
            lat=lat,
            lng=lng,
            required_capacity=float(required_capacity or 0),
            storage_type=storage_type,
        )

    @staticmethod
    async def update_warehouse(
        warehouse_id: str,
        data: WarehouseUpdate
    ) -> Optional[Dict[str, Any]]:
        warehouse = await warehouse_repository.get_by_id(warehouse_id)
        if not warehouse:
            return None
        update_data = data.dict(exclude_unset=True)

        if "totalCapacity" in update_data:
            total_capacity = float(update_data["totalCapacity"] or 0)
            await warehouse_repository.sync_capacity_usage(warehouse_id)
            current = await warehouse_repository.get_by_id(warehouse_id)
            current_used = float(current.get("usedCapacity", 0) or 0) if current else 0
            if total_capacity < current_used:
                raise ValueError(
                    f"Total capacity cannot be lower than current used capacity ({current_used:g})."
                )

        if "coldStorageCapacity" in update_data:
            cold_capacity = float(update_data["coldStorageCapacity"] or 0)
            current = await warehouse_repository.get_by_id(warehouse_id)
            current_cold_used = float(current.get("coldStorageUsed", 0) or 0) if current else 0
            if cold_capacity < current_cold_used:
                raise ValueError(
                    f"Cold storage capacity cannot be lower than current used cold storage ({current_cold_used:g})."
                )

        success = await warehouse_repository.update_warehouse(warehouse_id, update_data)
        if not success:
            return None
        return await warehouse_repository.get_by_id(warehouse_id)

    @staticmethod
    async def get_warehouse_dashboard(warehouse_id: str) -> Dict[str, Any]:
        warehouse = await warehouse_repository.get_by_id(warehouse_id)
        if not warehouse:
            return {}
        await warehouse_repository.sync_capacity_usage(warehouse_id)
        stats = await warehouse_repository.get_warehouse_stats(warehouse_id)
        low_stock = await warehouse_stock_repository.get_low_stock_items(warehouse_id, limit=10)
        return {
            "warehouse": warehouse,
            "stockSummary": stats,
            "capacityUtilization": stats.get("capacityUtilization", 0),
            "coldStorageUtilization": stats.get("coldStorageUtilization", 0),
            "incomingToday": stats.get("incomingToday", 0),
            "outgoingToday": stats.get("outgoingToday", 0),
            "lowStockItems": low_stock,
            "recentActivities": []
        }

    @staticmethod
    async def add_stock(data: WarehouseStockCreate) -> Optional[Dict[str, Any]]:
        existing = await warehouse_stock_repository.find_one({
            "warehouseId": ObjectId(data.warehouseId),
            "productId": ObjectId(data.productId),
            "variantId": ObjectId(data.variantId) if data.variantId else None,
            "deletedAt": None
        })

        warehouse = await warehouse_repository.get_by_id(data.warehouseId)
        if not warehouse:
            return None
        current_used = float(warehouse.get("usedCapacity", 0) or 0)
        existing_quantity = float(existing.get("quantity", 0) or 0) if existing else 0
        new_total = current_used - existing_quantity + float(data.quantity)
        total_capacity = float(warehouse.get("totalCapacity", 0) or 0)
        if total_capacity > 0 and new_total > total_capacity:
            raise ValueError(
                f"Warehouse capacity exceeded. Available: {max(0, total_capacity - current_used):g}, requested: {data.quantity:g}."
            )

        if existing:
            new_quantity = existing.get("quantity", 0) + data.quantity
            await warehouse_stock_repository.update_stock(
                str(existing["_id"]),
                {"quantity": new_quantity}
            )
            return await warehouse_stock_repository.get_by_id(str(existing["_id"]))

        stock_id = await warehouse_stock_repository.create_stock(data.dict())
        if not stock_id:
            return None
        return await warehouse_stock_repository.get_by_id(stock_id)

    @staticmethod
    async def update_stock(
        stock_id: str,
        data: WarehouseStockUpdate,
        warehouse_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        stock = await warehouse_stock_repository.get_by_id(stock_id)
        if stock and warehouse_id and str(stock.get("warehouseId")) != str(warehouse_id):
            return None
        if not stock:
            return None
        update_data = data.dict(exclude_unset=True)
        success = await warehouse_stock_repository.update_stock(stock_id, update_data)
        if not success:
            return None
        return await warehouse_stock_repository.get_by_id(stock_id)

    @staticmethod
    async def get_warehouse_stock(
        warehouse_id: str,
        skip: int = 0,
        limit: int = 100,
        status: Optional[str] = None,
    ) -> tuple[List[Dict[str, Any]], int]:
        stock = await warehouse_stock_repository.get_by_warehouse_id(
            warehouse_id, skip, limit, status
        )
        count_filter = {"warehouseId": ObjectId(warehouse_id), "deletedAt": None}
        if status:
            count_filter["status"] = status
        total = await warehouse_stock_repository.count(count_filter)
        return stock, total

    @staticmethod
    async def schedule_incoming(data: IncomingStockCreate) -> Optional[Dict[str, Any]]:
        incoming_id = await incoming_stock_repository.create_incoming(data.dict())
        if not incoming_id:
            return None
        incoming = await incoming_stock_repository.get_by_id(incoming_id)
        if incoming:
            warehouse = await warehouse_repository.get_by_id(data.warehouseId)
            if warehouse and warehouse.get("managerId"):
                await NotificationService.send_delivery_assignment(
                    str(warehouse["managerId"]),
                    incoming_id
                )
        return await incoming_stock_repository.get_by_id(incoming_id)

    @staticmethod
    async def create_warehouse_transfer_incoming(transfer_id: str) -> List[Dict[str, Any]]:
        """Materialize an arrived warehouse-to-warehouse transfer as destination Incoming Stock.

        One incoming row is created per source outgoing product row. The operation
        is idempotent and never marks stock received/stored; destination staff must
        complete their normal physical receipt, quality check and storage workflow.
        """
        if not ObjectId.is_valid(str(transfer_id)):
            return []
        transfers = MongoDB.get_collection("warehouse_order_transfers")
        transfer = await transfers.find_one({
            "_id": ObjectId(str(transfer_id)),
            "deletedAt": {"$in": [None, False, ""]},
            "status": {"$in": ["arrived_at_destination", "destination_warehouse_arrived_pending_receipt"]},
        })
        transfer_collection = transfers
        if not transfer:
            # Farmer-fulfillment inter-district legs use their own collection.
            # They must materialize destination Incoming Stock as soon as the
            # delivery partner confirms arrival, just like canonical transfers.
            transfer_collection = MongoDB.get_collection("farmer_fulfillment_transfer_legs")
            transfer = await transfer_collection.find_one({
                "_id": ObjectId(str(transfer_id)),
                "legType": "warehouse_to_destination_warehouse",
                "deletedAt": {"$in": [None, False, ""]},
                "status": {"$in": ["arrived_at_destination", "destination_warehouse_arrived_pending_receipt"]},
            })
        if not transfer:
            logger.warning("No arrived warehouse transfer or farmer-fulfillment leg found for %s", transfer_id)
            return []

        destination_id = str(transfer.get("destinationWarehouseId") or "")
        source_id = str(transfer.get("sourceWarehouseId") or "")
        order_id = str(transfer.get("orderId") or "")
        if not ObjectId.is_valid(destination_id) or not ObjectId.is_valid(source_id) or not ObjectId.is_valid(order_id):
            logger.warning("Cannot create destination incoming stock for transfer %s: invalid warehouse/order reference", transfer_id)
            return []

        order = await MongoDB.get_collection("orders").find_one({"_id": ObjectId(order_id), "deletedAt": {"$in": [None, False, ""]}})
        if not order:
            return []
        outgoing_rows = await outgoing_stock_repository.find_many({
            "orderId": {"$in": [ObjectId(order_id), order_id]},
            "warehouseId": {"$in": [ObjectId(source_id), source_id]},
            "deletedAt": {"$in": [None, False, ""]},
        }, skip=0, limit=1000)

        # Some older warehouse transfers were assigned and dispatched before
        # their outgoing_stock snapshots were materialized. Do not hide a
        # physically arrived order from the destination warehouse for that
        # reason: recover its product lines from the canonical order itself.
        if not outgoing_rows:
            order_lines = order.get("items") or order.get("products") or []
            recovered_rows = []
            if isinstance(order_lines, list):
                for index, line in enumerate(order_lines):
                    if not isinstance(line, dict):
                        continue
                    product_id = str(line.get("productId") or line.get("product_id") or line.get("product") or "")
                    quantity = line.get("actualPackedQuantity")
                    if quantity is None:
                        quantity = line.get("packedQuantity")
                    if quantity is None:
                        quantity = line.get("quantity") or line.get("orderedQuantity")
                    if ObjectId.is_valid(product_id) and float(quantity or 0) > 0:
                        recovered_rows.append({
                            "productId": product_id,
                            "variantId": line.get("variantId") or line.get("variant_id"),
                            "quantity": float(quantity),
                            "itemKey": str(line.get("itemId") or line.get("sku") or index),
                        })
            if not recovered_rows:
                product_id = str(order.get("productId") or "")
                quantity = order.get("actualPackedQuantity") or order.get("packedQuantity") or order.get("quantity")
                if ObjectId.is_valid(product_id) and float(quantity or 0) > 0:
                    recovered_rows.append({"productId": product_id, "quantity": float(quantity), "itemKey": "order"})
            outgoing_rows = recovered_rows
            if not outgoing_rows:
                logger.warning("No outgoing-stock or recoverable order product lines for arrived warehouse transfer %s", transfer_id)
                return []

        source = await warehouse_repository.get_by_id(source_id)
        destination = await warehouse_repository.get_by_id(destination_id)
        now = transfer.get("arrivedAtDestination") or datetime.utcnow()
        created_rows: List[Dict[str, Any]] = []
        incoming_ids = []
        for outgoing in outgoing_rows:
            product_id = str(outgoing.get("productId") or "")
            if not ObjectId.is_valid(product_id):
                continue
            variant_id = str(outgoing.get("variantId") or "")
            quantity = float(outgoing.get("quantity") or outgoing.get("packedQuantity") or 0)
            if quantity <= 0:
                continue
            identity = {
                "warehouseId": {"$in": [ObjectId(destination_id), destination_id]},
                "orderId": {"$in": [ObjectId(order_id), order_id]},
                "productId": {"$in": [ObjectId(product_id), product_id]},
                "deletedAt": {"$in": [None, False, ""]},
            }
            if outgoing.get("_id") is not None:
                identity["sourceOutgoingStockId"] = {"$in": [outgoing["_id"], str(outgoing["_id"])]}
            incoming = await incoming_stock_repository.find_one(identity)
            # Backward-compatible duplicate guard for records created before the
            # sourceOutgoingStockId link was added.
            if not incoming:
                incoming = await incoming_stock_repository.find_one({
                    "warehouseId": {"$in": [ObjectId(destination_id), destination_id]},
                    "orderId": {"$in": [ObjectId(order_id), order_id]},
                    "productId": {"$in": [ObjectId(product_id), product_id]},
                    "warehouseTransferId": {"$in": [transfer["_id"], str(transfer["_id"])]},
                    "deletedAt": {"$in": [None, False, ""]},
                })
            fields = {
                "warehouseId": ObjectId(destination_id),
                "sourceWarehouseId": ObjectId(source_id),
                "sourceWarehouseName": (source or {}).get("name") or (source or {}).get("warehouseName") or transfer.get("sourceWarehouseName") or "Source Warehouse",
                "destinationWarehouseId": ObjectId(destination_id),
                "destinationWarehouseName": (destination or {}).get("name") or (destination or {}).get("warehouseName") or transfer.get("destinationWarehouseName") or "Destination Warehouse",
                "warehouseTransferId": transfer["_id"],
                **({"sourceOutgoingStockId": outgoing["_id"]} if outgoing.get("_id") is not None else {}),
                "orderId": ObjectId(order_id),
                "orderNumber": order.get("orderNumber") or transfer.get("orderNumber"),
                "productId": ObjectId(product_id),
                "variantId": ObjectId(variant_id) if ObjectId.is_valid(variant_id) else None,
                "quantity": quantity,
                "expectedDate": now,
                "arrivedWarehouseAt": now,
                "warehouseArrivalConfirmed": True,
                "sourceMode": "warehouse_to_warehouse_transfer",
                "fulfillmentMethod": "warehouse",
                "packingRequired": True,
                "deliveryPartnerName": transfer.get("transferTeamName") or "Delivery Partner",
                "assignedPartnerName": transfer.get("transferTeamName") or "Delivery Partner",
                "transferStatus": "arrived_at_destination",
                "updatedAt": datetime.utcnow(),
            }
            if incoming:
                # Do not reset a receipt, quality decision, or stored inventory.
                preserve = str(incoming.get("status") or "").lower() in {"received", "quality_check", "quality_passed", "ready_to_store", "stored", "rejected", "cancelled"} or bool(incoming.get("receivedAt") or incoming.get("receipt"))
                if not preserve:
                    # This materializer is called only after the partner's
                    # persisted arrived_at_destination transition. Do not
                    # recreate an already-arrived shipment as In Transit.
                    fields["status"] = "arrived_at_destination"
                await incoming_stock_repository.update({"_id": incoming["_id"]}, fields)
                incoming = await incoming_stock_repository.get_by_id(str(incoming["_id"]))
            else:
                payload = {**fields, "status": "arrived_at_destination", "createdAt": datetime.utcnow(), "deletedAt": None}
                incoming_id = await incoming_stock_repository.create(payload)
                incoming = await incoming_stock_repository.get_by_id(str(incoming_id)) if incoming_id else None
            if incoming:
                created_rows.append(incoming)
                incoming_ids.append(incoming["_id"])

        if incoming_ids:
            await transfer_collection.update_one({"_id": transfer["_id"]}, {"$set": {
                "destinationIncomingStockIds": incoming_ids,
                "destinationIncomingCreatedAt": datetime.utcnow(),
                "updatedAt": datetime.utcnow(),
            }})
        return created_rows

    @staticmethod
    async def create_pickup_route_incoming(route_id: str) -> List[Dict[str, Any]]:
        route = await warehouse_pickup_route_repository.get_by_id(route_id)
        if not route or str(route.get("status") or "").strip().lower() not in ("departed_farm", "completed", "returned_to_warehouse"):
            return []
        created = []

        # A route stop represents a physical farm. Incoming stock remains
        # order-level, so fan each farm group back into one incoming record per
        # order/collection to preserve product, quantity, batch and order links.
        from app.repositories.order_repository import order_repository
        from app.repositories.base_repository import BaseRepository
        from app.repositories.warehouse_collection_repository import warehouse_collection_repository

        b2b_order_repository = BaseRepository("b2b_orders")
        route_status = str(route.get("status") or "").strip().lower()
        route_has_returned = route_status == "returned_to_warehouse"
        route_returned_at = route.get("returnedAt") or datetime.utcnow()

        route_orders: List[Dict[str, Any]] = []
        for farm_stop in route.get("stops") or []:
            orders = farm_stop.get("orders") or [farm_stop]
            for order in orders:
                row = dict(order)
                for key in ("farmerId", "farmerName", "pickupLocation", "collectionTeamName"):
                    if not row.get(key) and farm_stop.get(key):
                        row[key] = farm_stop[key]
                row.setdefault("collectionId", order.get("collectionId") or farm_stop.get("collectionId"))
                row.setdefault("incomingStockId", order.get("incomingStockId") or farm_stop.get("incomingStockId"))
                row.setdefault("farmerId", order.get("farmerId") or farm_stop.get("farmerId"))
                route_orders.append(row)

        for order in route_orders:
            collection_id = str(order.get("collectionId") or "")
            collection_job = (
                await warehouse_collection_repository.get_by_id(collection_id)
                if ObjectId.is_valid(collection_id) else None
            )
            if collection_job:
                # Legacy B2B route stops can omit product/farmer/order fields.
                # Recover those values from the persisted farm collection job.
                for key in (
                    "productId", "farmerId", "orderId", "b2bOrderId",
                    "quantity", "actualCollectedQuantity", "actualQuantity",
                    "variantId", "batchNumber", "storageType", "fulfillmentMethod",
                    "packingRequired", "sourceMode", "productName", "farmerName",
                    "pickupLocation", "orderNumber", "b2bOrderNumber",
                ):
                    if collection_job.get(key) is not None and (
                        key in ("actualCollectedQuantity", "actualQuantity", "quantity")
                        or not order.get(key)
                    ):
                        order[key] = collection_job[key]
            incoming_stock_id = str(order.get("incomingStockId") or (collection_job or {}).get("incomingStockId") or "")
            existing = await incoming_stock_repository.get_by_id(incoming_stock_id) if ObjectId.is_valid(incoming_stock_id) else None

            # The farmer's persisted fulfillment choice is authoritative. Both
            # fulfillment types can travel through Farm Collection, but they
            # must enter different Incoming Stock workflows after arrival.
            linked_order = None
            b2b_order_id = str(
                order.get("b2bOrderId")
                or (collection_job or {}).get("b2bOrderId")
                or (existing or {}).get("b2bOrderId")
                or ""
            )
            order_id = str(
                order.get("orderId")
                or (collection_job or {}).get("orderId")
                or (existing or {}).get("orderId")
                or ""
            )
            if ObjectId.is_valid(b2b_order_id):
                linked_order = await b2b_order_repository.get_by_id(b2b_order_id)
            elif ObjectId.is_valid(order_id):
                linked_order = await order_repository.get_by_id(order_id)
            fulfillment_method = str(
                (linked_order or {}).get("fulfillmentMethod")
                or order.get("fulfillmentMethod")
                or (existing or {}).get("fulfillmentMethod")
                or ""
            ).strip().lower()
            legacy_source_mode = str(
                order.get("sourceMode") or (existing or {}).get("sourceMode") or ""
            ).strip().lower()
            if fulfillment_method not in {"farmer", "warehouse"}:
                if legacy_source_mode in {"farmer_fulfillment_transfer", "farmer_fulfillment"} or order.get("packingRequired") is False or (existing or {}).get("packingRequired") is False:
                    fulfillment_method = "farmer"
                elif legacy_source_mode in {"warehouse_fulfillment_bulk", "warehouse_fulfillment"} or order.get("packingRequired") is True or (existing or {}).get("packingRequired") is True:
                    fulfillment_method = "warehouse"
            is_farmer_fulfillment = fulfillment_method == "farmer"
            source_mode = "farmer_fulfillment_transfer" if is_farmer_fulfillment else "warehouse_fulfillment_bulk"
            packing_required = not is_farmer_fulfillment

            quantity_value = order.get("actualQuantity")
            if quantity_value is None:
                quantity_value = order.get("actualCollectedQuantity")
            if quantity_value is None:
                quantity_value = order.get("quantity")
            if quantity_value is None and linked_order:
                quantity_value = sum(
                    float(line.get("actualPackedQuantity", line.get("packedQuantity", line.get("quantity", 0))) or 0)
                    for line in (linked_order.get("items") or [])
                    if isinstance(line, dict)
                )

            if existing:
                # This function is also called by the Incoming Stock GET endpoint
                # as a recovery/reconciliation pass. It MUST be idempotent: never
                # reset a receipt, quality decision, usable quantity or stored
                # inventory state just because the page refreshed.
                qty = float(quantity_value if quantity_value is not None else existing.get("quantity") or 0)
                preserve_completed_receipt = (
                    str(existing.get("status") or "").lower() in _PICKUP_ROUTE_RECEIPT_STATUSES
                    or bool(existing.get("receivedAt") or existing.get("receipt"))
                )
                update_fields = {
                    "pickupRouteId": ObjectId(route_id),
                    "collectionId": ObjectId(collection_id) if ObjectId.is_valid(collection_id) else collection_id,
                    "sourceMode": source_mode,
                    "fulfillmentMethod": fulfillment_method or ("farmer" if not packing_required else "warehouse"),
                    "packingRequired": packing_required,
                    "updatedAt": datetime.utcnow(),
                }
                if not preserve_completed_receipt:
                    update_fields["quantity"] = int(qty)
                update_fields["status"] = _pickup_route_incoming_status(
                    route_has_returned,
                    existing.get("status"),
                    preserve_completed_receipt,
                )
                if b2b_order_id and ObjectId.is_valid(b2b_order_id):
                    update_fields["b2bOrderId"] = ObjectId(b2b_order_id)
                    update_fields["b2bOrderNumber"] = order.get("b2bOrderNumber") or (collection_job or {}).get("b2bOrderNumber") or (existing or {}).get("b2bOrderNumber")
                if route_has_returned:
                    update_fields["arrivedWarehouseAt"] = existing.get("arrivedWarehouseAt") or (collection_job or {}).get("arrivedWarehouseAt") or route_returned_at
                    update_fields["warehouseArrivalConfirmed"] = True
                await incoming_stock_repository.update({"_id": existing["_id"]}, update_fields)
                existing = await incoming_stock_repository.get_by_id(str(existing["_id"]))
                if existing:
                    created.append(existing)
                continue

            collection_key = ObjectId(collection_id) if ObjectId.is_valid(collection_id) else collection_id
            existing = await incoming_stock_repository.find_one({
                "pickupRouteId": ObjectId(route_id),
                "collectionId": collection_key,
                "deletedAt": None,
            }) if collection_id else None
            if existing:
                # A second idempotency lookup catches older rows whose
                # incomingStockId was not copied back to the collection job.
                repair_fields = {
                    "pickupRouteId": ObjectId(route_id),
                    "collectionId": ObjectId(collection_id) if ObjectId.is_valid(collection_id) else collection_id,
                    "sourceMode": source_mode,
                    "fulfillmentMethod": fulfillment_method or ("farmer" if not packing_required else "warehouse"),
                    "packingRequired": packing_required,
                    "updatedAt": datetime.utcnow(),
                }
                if b2b_order_id and ObjectId.is_valid(b2b_order_id):
                    repair_fields["b2bOrderId"] = ObjectId(b2b_order_id)
                    repair_fields["b2bOrderNumber"] = order.get("b2bOrderNumber") or (collection_job or {}).get("b2bOrderNumber") or existing.get("b2bOrderNumber")
                if route_has_returned:
                    repair_fields["arrivedWarehouseAt"] = existing.get("arrivedWarehouseAt") or (collection_job or {}).get("arrivedWarehouseAt") or route_returned_at
                    repair_fields["warehouseArrivalConfirmed"] = True
                    repair_fields["status"] = _pickup_route_incoming_status(
                        True,
                        existing.get("status"),
                        bool(existing.get("receivedAt") or existing.get("receipt")),
                    )
                await incoming_stock_repository.update({"_id": existing["_id"]}, repair_fields)
                refreshed_existing = await incoming_stock_repository.get_by_id(str(existing["_id"]))
                created.append(refreshed_existing or existing)
                continue

            product_id = str(order.get("productId") or "")
            farmer_id = str(order.get("farmerId") or "")
            if not ObjectId.is_valid(product_id) or not ObjectId.is_valid(farmer_id):
                continue
            qty = float(quantity_value or 0)
            if qty <= 0:
                continue
            incoming_id = await incoming_stock_repository.create_incoming({
                "warehouseId": ObjectId(str(route["warehouseId"])),
                "productId": ObjectId(product_id),
                "variantId": ObjectId(str(order["variantId"])) if ObjectId.is_valid(str(order.get("variantId") or "")) else None,
                "farmerId": ObjectId(farmer_id),
                "orderId": ObjectId(order_id) if ObjectId.is_valid(order_id) else None,
                **({"b2bOrderId": ObjectId(b2b_order_id)} if ObjectId.is_valid(b2b_order_id) else {}),
                **({"b2bOrderNumber": order.get("b2bOrderNumber") or (collection_job or {}).get("b2bOrderNumber")} if (order.get("b2bOrderNumber") or (collection_job or {}).get("b2bOrderNumber")) else {}),
                "quantity": int(qty),
                "expectedDate": datetime.utcnow(),
                "batchNumber": order.get("batchNumber"),
                "qualityGrade": order.get("qualityGrade"),
                "storageType": order.get("storageType") or "ambient",
                "pickupRouteId": ObjectId(route_id),
                "collectionId": ObjectId(collection_id) if ObjectId.is_valid(collection_id) else collection_id,
                "sourceMode": source_mode,
                "fulfillmentMethod": fulfillment_method or ("farmer" if not packing_required else "warehouse"),
                "packingRequired": packing_required,
                **({"status": "arrived_at_destination"} if route_has_returned else {}),
                **({"arrivedWarehouseAt": route_returned_at, "warehouseArrivalConfirmed": True} if route_has_returned else {}),
                # Arrival is only stamped after the delivery partner confirms the
                # physical handover at the assigned warehouse.
            })
            if incoming_id:
                row = await incoming_stock_repository.get_by_id(incoming_id)
                if row:
                    created.append(row)
        if created:
            await warehouse_pickup_route_repository.update_route(route_id, {
                "incomingStockIds": [row["_id"] for row in created if row.get("_id")],
            })
        return created

    @staticmethod
    async def sync_pickup_route_arrival(
        route: Dict[str, Any],
        incoming_rows: List[Dict[str, Any]],
        arrived_at: Optional[datetime] = None,
    ) -> None:
        warehouse_id = route.get("warehouseId")
        if not warehouse_id or not incoming_rows:
            return

        incoming_ids = [
            row["_id"] for row in incoming_rows if row.get("_id") is not None
        ]
        order_values = []
        for row in incoming_rows:
            for key in ("orderId", "b2bOrderId"):
                value = str(row.get(key) or "")
                if ObjectId.is_valid(value):
                    order_values.extend([ObjectId(value), value])
        arrival_match = []
        if incoming_ids:
            arrival_match.append({"_id": {"$in": incoming_ids}})
        if order_values:
            arrival_match.extend([
                {"orderId": {"$in": order_values}},
                {"b2bOrderId": {"$in": order_values}},
            ])
        if not arrival_match:
            return

        arrival_time = arrived_at or route.get("returnedAt") or datetime.utcnow()
        incoming_collection = MongoDB.get_collection("incoming_stock")
        await incoming_collection.update_many(
            {
                "warehouseId": {"$in": [warehouse_id, str(warehouse_id)]},
                "$or": arrival_match,
                "deletedAt": {"$in": [None, False, ""]},
                "status": {"$nin": [
                    "received", "quality_check", "quality_passed",
                    "ready_to_store", "stored", "approved", "rejected",
                    "cancelled",
                ]},
                "receivedAt": {"$in": [None, ""]},
                "receipt": {"$in": [None, ""]},
            },
            {"$set": {
                "status": "arrived_at_destination",
                "arrivedWarehouseAt": arrival_time,
                "warehouseArrivalConfirmed": True,
                "updatedAt": arrival_time,
            }},
        )

    @staticmethod
    async def _sync_pickup_route_handoff(incoming: Dict[str, Any]) -> None:
        route_id = incoming.get("pickupRouteId")
        if not route_id: return
        try:
            rows = await incoming_stock_repository.get_by_route(str(route_id))
            statuses = {str(x.get("status") or "").strip().lower() for x in rows}
            # Reflect warehouse progress on the parent pickup route as each
            # shipment advances. Rejected stock is still physically received;
            # it must not make the whole route look as if it never arrived.
            physically_received = {
                "received", "quality_check", "quality_passed",
                "ready_to_store", "stored", "rejected",
            }
            if rows and statuses.issubset({"stored"}):
                await warehouse_pickup_route_repository.update_route(str(route_id), {
                    "status": "stored",
                    "storedAt": datetime.utcnow(),
                })
            elif rows and statuses.issubset(physically_received):
                await warehouse_pickup_route_repository.update_route(str(route_id), {
                    "status": "received",
                    "receivedAt": datetime.utcnow(),
                })
        except Exception:
            logger.exception("Failed to synchronize pickup route warehouse handoff")

    @staticmethod
    async def receive_incoming(
        incoming_id: str,
        quantity: float,
        quality_check: str,
        notes: Optional[str] = None,
        warehouse_id: Optional[str] = None,
        usable_quantity: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        incoming = await incoming_stock_repository.get_by_id(incoming_id)
        if not incoming:
            return None
        if warehouse_id and str(incoming.get("warehouseId")) != str(warehouse_id):
            return None
        if incoming.get("status") in ("received", "rejected"):
            return None
        if quantity <= 0:
            return None

        expected_quantity = incoming.get("quantity", 0)
        if quantity > expected_quantity:
            return None

        usable_quantity = float(quantity if usable_quantity is None else usable_quantity)
        if usable_quantity > float(quantity):
            return None
        success = await incoming_stock_repository.receive_stock(
            incoming_id,
            quantity,
            quality_check,
            notes,
            usable_quantity=usable_quantity,
        )
        if not success:
            return None

                # Receive records the physical receipt only. Inventory is committed by Store.
        received = await incoming_stock_repository.get_by_id(incoming_id)
        if received and str(received.get("sourceMode") or "") == "event_fulfillment_transfer" and quality_check == "passed" and str(received.get("status")) == "received":
            try:
                from app.api.v1.bulk_orders import event_fulfillment_repo
                fulfillment_id = received.get("eventFulfillmentId")
                if fulfillment_id:
                    await event_fulfillment_repo.update({"_id": ObjectId(str(fulfillment_id))}, {"status": "warehouse_received", "warehouseStatus": "received", "warehouseReceivedAt": datetime.utcnow(), "updatedAt": datetime.utcnow()})
            except Exception:
                logger.exception("Failed to synchronize event fulfillment after warehouse receipt")
        # Use the refreshed record: the original `incoming` object still has
        # its pre-receipt status (usually in_transit). Checking it here silently
        # skipped every linked-order update after a successful warehouse receipt.
        if received:
            source_mode = str(received.get("sourceMode") or "")
            b2b_order_id = str(received.get("b2bOrderId") or "")
            order_id = str(received.get("orderId") or "")
            is_farmer_transfer = source_mode == "farmer_fulfillment_transfer"
            should_sync_order = (
                received.get("status") == "received"
                and (is_farmer_transfer or quality_check == "passed")
            )
            if should_sync_order and (b2b_order_id or order_id):
                try:
                    from app.repositories.order_repository import order_repository
                    from app.repositories.base_repository import BaseRepository

                    target_repository = order_repository
                    target_id = order_id
                    if b2b_order_id and ObjectId.is_valid(b2b_order_id):
                        target_repository = BaseRepository("b2b_orders")
                        target_id = b2b_order_id
                    if target_id and ObjectId.is_valid(target_id):
                        stage = "received_transfer" if is_farmer_transfer else "received"
                        order_update = {
                            "warehouseFulfillmentStage": stage,
                            "warehouseCollectionStatus": "arrived_warehouse",
                            "warehouseReceivedAt": received.get("receivedAt") or datetime.utcnow(),
                            "updatedAt": datetime.utcnow(),
                        }
                        await target_repository.update({"_id": ObjectId(target_id)}, order_update)
                        event_type = "farmer_fulfillment_warehouse_received" if is_farmer_transfer else "warehouse_received"
                        event_title = "Farmer-packed order received at warehouse" if is_farmer_transfer else "Warehouse received the shipment"
                        event_message = (
                            "The warehouse confirmed physical receipt. Continue to the transfer or consolidation workflow; do not repack this order."
                            if is_farmer_transfer
                            else "Warehouse staff received the shipment after collection. Quality and storage remain separate steps."
                        )
                        await target_repository.append_tracking_event(
                            target_id,
                            event_type,
                            event_title,
                            event_message,
                            actor_role="warehouse",
                            metadata={
                                "incomingStockId": str(received.get("_id")),
                                "nextAction": "farmer_fulfillment_transfer_or_consolidation" if is_farmer_transfer else "quality_inspection_then_store",
                            },
                        )
                except Exception:
                    logger.exception("Failed to synchronize linked order after warehouse receipt")

        await WarehouseService._sync_pickup_route_handoff(received or incoming)

        # Outgoing work is intentionally created after the explicit Store step.
        return await incoming_stock_repository.get_by_id(incoming_id)

    @staticmethod
    async def store_incoming(
        incoming_id: str,
        warehouse_id: str,
        storage_location: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        incoming = await incoming_stock_repository.get_by_id(incoming_id)
        if not incoming or str(incoming.get("warehouseId")) != str(warehouse_id):
            return None
        incoming_status = str(incoming.get("status") or "").strip().lower()
        quality_check = str(incoming.get("qualityCheck") or incoming.get("quality_check") or "").strip().lower()
        if incoming_status != "received":
            logger.warning("Cannot store incoming %s: status is %s, expected received", incoming_id, incoming_status or "missing")
            return None
        if quality_check != "passed":
            logger.warning("Cannot store incoming %s: qualityCheck is %s, expected passed", incoming_id, quality_check or "missing")
            return None
        if incoming.get("inventoryPostedAt"):
            return await incoming_stock_repository.get_by_id(incoming_id)

        # Store is the single point where physically received stock becomes
        # warehouse inventory. This keeps Receive and Store auditable and
        # prevents double-counting if the operator retries the action.
        usable = float(incoming.get("usableQuantity") or 0)
        received_quantity = float(incoming.get("quantityReceived") if incoming.get("quantityReceived") is not None else incoming.get("quantity") or 0)
        if usable <= 0 or usable > received_quantity + 1e-9:
            logger.warning("Cannot store incoming %s: usable quantity %s, received quantity %s", incoming_id, usable, received_quantity)
            return None
        warehouse = await warehouse_repository.get_by_id(warehouse_id)
        if not warehouse:
            return None
        await warehouse_repository.sync_capacity_usage(warehouse_id)
        warehouse = await warehouse_repository.get_by_id(warehouse_id)
        current_used = float(warehouse.get("usedCapacity", 0) or 0)
        total_capacity = float(warehouse.get("totalCapacity", 0) or 0)
        if total_capacity > 0 and current_used + usable > total_capacity:
            return None
        stock_filter = {
            "warehouseId": ObjectId(warehouse_id),
            "productId": ObjectId(str(incoming["productId"])),
            "variantId": ObjectId(str(incoming["variantId"])) if incoming.get("variantId") else None,
            "deletedAt": None,
        }
        existing_stock = await warehouse_stock_repository.find_one(stock_filter)
        is_packed_transfer = str(incoming.get("sourceMode") or "") == "farmer_fulfillment_transfer"
        stock_data = {
            "warehouseId": ObjectId(warehouse_id),
            "productId": ObjectId(str(incoming["productId"])),
            "variantId": ObjectId(str(incoming["variantId"])) if incoming.get("variantId") else None,
            "quantity": float(usable) if is_packed_transfer else int(usable),
            "reservedQuantity": float(usable) if is_packed_transfer else 0,
            "batchNumber": incoming.get("batchNumber"),
            "storageType": incoming.get("storageType", "ambient"),
            "storageLocation": storage_location or incoming.get("storageLocation"),
            "storageLocations": [storage_location or incoming.get("storageLocation")] if (storage_location or incoming.get("storageLocation")) else [],
            "holdReason": "farmer_fulfillment_transfer" if is_packed_transfer else None,
        }
        if existing_stock:
            stock_update = {
                "quantity": float(existing_stock.get("quantity", 0) or 0) + (float(usable) if is_packed_transfer else int(usable))
            }
            location = storage_location or incoming.get("storageLocation")
            if location:
                locations = list(existing_stock.get("storageLocations") or [])
                if location not in locations:
                    locations.append(location)
                stock_update["storageLocations"] = locations
                stock_update["storageLocation"] = location
            if is_packed_transfer:
                stock_update["reservedQuantity"] = float(existing_stock.get("reservedQuantity", 0) or 0) + float(usable)
            await warehouse_stock_repository.update_stock(str(existing_stock["_id"]), stock_update)
        else:
            if not await warehouse_stock_repository.create_stock(stock_data):
                return None

        updated = await incoming_stock_repository.update(
            {"_id": incoming["_id"]},
            {
                "status": "stored",
                "storedAt": datetime.utcnow(),
                "inventoryPostedAt": datetime.utcnow(),
                "storageLocation": storage_location or incoming.get("storageLocation"),
                "updatedAt": datetime.utcnow(),
            },
        )
        if not updated:
            return None

        await WarehouseService._sync_pickup_route_handoff(await incoming_stock_repository.get_by_id(incoming_id) or incoming)

        if incoming.get("orderId"):
            try:
                from app.repositories.order_repository import order_repository
                await order_repository.update(
                    {"_id": ObjectId(str(incoming["orderId"]))},
                    {"warehouseFulfillmentStage": "stored", "updatedAt": datetime.utcnow()},
                )
                await order_repository.append_tracking_event(str(incoming["orderId"]), "stock_stored", "Stock stored at warehouse", "Quality-approved stock has been stored and is ready for order allocation.", actor_role="warehouse", metadata={"incomingStockId": str(incoming["_id"])})

                # If this warehouse is also the consolidation point, it has no
                # physical inter-warehouse leg to dispatch. Mark that local leg
                # received only after every packed line has been stored here.
                order = await order_repository.get_by_id(str(incoming["orderId"]))
                is_local_consolidation = bool(
                    order
                    and str(order.get("logisticsMode") or "") == "farmer_to_multiple_warehouses_to_consolidation_to_local_hub_to_delivery_partner"
                    and str(order.get("consolidationWarehouseId") or "") == str(warehouse_id)
                )
                if is_local_consolidation:
                    local_rows = await incoming_stock_repository.find_many({
                        "orderId": ObjectId(str(incoming["orderId"])),
                        "warehouseId": ObjectId(str(warehouse_id)),
                        "sourceMode": "farmer_fulfillment_transfer",
                        "deletedAt": None,
                    }, skip=0, limit=1000)
                    if local_rows and all(str(row.get("status") or "") == "stored" for row in local_rows):
                        now = datetime.utcnow()
                        await MongoDB.get_collection("farmer_fulfillment_transfer_legs").update_many(
                            {
                                "orderId": ObjectId(str(incoming["orderId"])),
                                "sourceWarehouseId": ObjectId(str(warehouse_id)),
                                "destinationWarehouseId": ObjectId(str(warehouse_id)),
                                "legType": "warehouse_to_consolidation",
                                "status": "pending",
                                "deletedAt": None,
                            },
                            {"$set": {
                                "status": "received_at_consolidation",
                                "receivedAtConsolidation": now,
                                "updatedAt": now,
                            }},
                        )
            except Exception:
                logger.exception("Failed to update farmer order warehouse stage after storage")

        # Event fulfillment transfers are already packed. Store makes the
        # warehouse inventory authoritative, then the parent event progresses
        # only when every farmer fulfillment has reached stored.
        if incoming.get("sourceMode") == "event_fulfillment_transfer":
            try:
                from app.api.v1.bulk_orders import event_fulfillment_repo, _finalize_event_after_warehouse_storage
                from app.repositories.inventory_repository import inventory_repository
                fulfillment_id = incoming.get("eventFulfillmentId")
                if fulfillment_id:
                    fulfillment = await event_fulfillment_repo.find_one({
                        "_id": ObjectId(str(fulfillment_id)),
                        "deletedAt": None,
                    })
                    # The reservation belongs to the farmer inventory. It is
                    # committed exactly once when the physical shipment has
                    # passed warehouse receiving/QC and is stored.
                    if fulfillment and not fulfillment.get("inventoryFinalizedAt"):
                        confirmed = await inventory_repository.atomic_confirm(
                            str(fulfillment["productId"]),
                            float(fulfillment["allocatedQuantityKg"]),
                        )
                        if not confirmed:
                            raise RuntimeError("Reserved farmer stock could not be finalized for event fulfillment")
                        await event_fulfillment_repo.update(
                            {"_id": fulfillment["_id"]},
                            {
                                "inventoryFinalizedAt": datetime.utcnow(),
                                "inventoryFinalizationStatus": "confirmed",
                                "status": "stored",
                                "warehouseStatus": "stored",
                                "storedAt": datetime.utcnow(),
                                "updatedAt": datetime.utcnow(),
                            },
                        )
                    request_id = incoming.get("eventRequestId")
                    if request_id:
                        await _finalize_event_after_warehouse_storage(str(request_id))
            except Exception:
                logger.exception("Failed to finalize event fulfillment after warehouse storage")
                raise
            return await incoming_stock_repository.get_by_id(incoming_id)

        # Farmer Fulfillment transfers are already packed and sealed. They are
        # held as reserved physical stock only; they never enter warehouse
        # packing or the normal outgoing/dispatch queue.
        b2b_order_id = str(incoming.get("b2bOrderId") or "")
        linked_order_id = str(incoming.get("orderId") or "")

        if incoming.get("sourceMode") == "farmer_fulfillment_transfer" and incoming.get("packingRequired") is False:
            try:
                from app.repositories.order_repository import order_repository
                from app.repositories.base_repository import BaseRepository
                target_repository = order_repository
                target_id = linked_order_id
                if b2b_order_id and ObjectId.is_valid(b2b_order_id):
                    target_repository = BaseRepository("b2b_orders")
                    target_id = b2b_order_id
                if target_id and ObjectId.is_valid(target_id):
                    await target_repository.update(
                        {"_id": ObjectId(target_id)},
                        {
                            "warehouseFulfillmentStage": "stored_transfer",
                            "transferStatus": "warehouse_received_stored",
                            "warehouseStoredAt": datetime.utcnow(),
                            "updatedAt": datetime.utcnow(),
                        },
                    )
                    await target_repository.append_tracking_event(
                        target_id,
                        "farmer_fulfillment_transfer_stored",
                        "Packed farmer order held at warehouse",
                        "The warehouse verified and stored the sealed farmer-packed shipment. No warehouse repacking is required.",
                        actor_role="warehouse",
                        metadata={"incomingStockId": str(incoming["_id"]), "warehouseId": warehouse_id},
                    )
            except Exception:
                logger.exception("Failed to update farmer transfer after storage")
            return await incoming_stock_repository.get_by_id(incoming_id)

        # B2B business orders are stored in b2b_orders, not customer orders.
        # Synchronize their warehouse stage here and keep them out of the
        # customer order-packing task pipeline.
        if b2b_order_id and ObjectId.is_valid(b2b_order_id):
            try:
                from app.repositories.base_repository import BaseRepository
                b2b_repository = BaseRepository("b2b_orders")
                await b2b_repository.update(
                    {"_id": ObjectId(b2b_order_id)},
                    {
                        "warehouseFulfillmentStage": "stored",
                        "warehouseStoredAt": datetime.utcnow(),
                        "updatedAt": datetime.utcnow(),
                    },
                )
                await b2b_repository.append_tracking_event(
                    b2b_order_id,
                    "warehouse_stock_stored",
                    "B2B stock stored at warehouse",
                    "The warehouse has completed receipt, quality approval and storage for this business order.",
                    actor_role="warehouse",
                    metadata={"incomingStockId": str(incoming["_id"]), "warehouseId": warehouse_id},
                )
            except Exception:
                logger.exception("Failed to synchronize B2B order after warehouse storage")
            return await incoming_stock_repository.get_by_id(incoming_id)

        # Warehouse fulfillment creates exactly one order-level packing task.
        # The task is created only after EVERY inbound line for the order is stored.
        # This prevents a multi-product customer order from being treated as packed
        # when only one product line reached the packing queue.
        if incoming.get("orderId") and str(incoming.get("sourceMode") or "") != "farmer_fulfillment_transfer":
            await WarehouseService.ensure_order_packing_task(str(incoming["orderId"]), str(warehouse_id))
        return await incoming_stock_repository.get_by_id(incoming_id)

    @staticmethod
    async def ensure_order_packing_task(order_id: str, warehouse_id: str) -> Optional[Dict[str, Any]]:
        """Synchronize one complete customer-order packing task with usable stock.

        Partial usable stock is packable immediately. Only the unresolved
        quantity remains a shortage. The task is never created line-by-line,
        so the final dispatch audit can still prove every customer-order line.
        """
        from app.repositories.order_repository import order_repository
        from app.repositories.warehouse_packing_repository import warehouse_packing_repository
        from app.repositories.warehouse_shortage_repository import warehouse_shortage_repository

        order = await order_repository.get_by_id(order_id)
        if not order:
            return None

        # Load linked physical stock before deciding fulfillment eligibility.
        # Legacy customer orders can lack fulfillmentMethod even though their
        # incoming-stock rows identify a normal warehouse shipment.
        incoming_rows = await incoming_stock_repository.find_many({
            "$and": [
                {"orderId": {"$in": [ObjectId(order_id), order_id]}},
                {"warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]}},
                {"deletedAt": None},
            ]
        }, skip=0, limit=1000)
        # Older shipment records may lack packingRequired even though their
        # linked order explicitly uses warehouse fulfillment. Include those
        # rows, but never farmer-packed transfers, and only count stock that
        # has completed the Store step.
        fulfillment_method = str(
            order.get("fulfillmentMethod") or order.get("fulfillment_method")
            or order.get("fulfillmentType") or order.get("fulfillmentMode") or ""
        ).strip().lower().replace("-", "_").replace(" ", "_")
        warehouse_methods = {
            "warehouse", "warehouse_fulfillment", "warehouse_fulfillment_bulk",
            "warehouse_bulk", "warehouse_fulfillment_transfer",
        }
        canonical_warehouse = (
            fulfillment_method in warehouse_methods
            or order.get("packingRequired") is True
            or order.get("packing_required") is True
        )
        incoming = []
        for row in incoming_rows:
            receipt = row.get("receipt") if isinstance(row.get("receipt"), dict) else {}
            quality = str(
                row.get("qualityCheck") or row.get("quality_check")
                or row.get("qualityStatus") or receipt.get("qualityResult") or ""
            ).strip().lower()
            row_source = str(row.get("sourceMode") or "").strip().lower()
            row_type = str(row.get("fulfillmentType") or "").strip().lower()
            row_marks_farmer = (
                row_source in ("farmer_fulfillment", "farmer_fulfillment_transfer")
                or row_type in ("farmer_fulfillment", "farmer_fulfillment_transfer", "farmer packed")
            )
            # A passed QC result on a physically received incoming record is
            # the gate. Legacy status labels can lag behind the receipt snapshot.
            # Prefer the canonical customer order's fulfillment choice over stale
            # sourceMode/fulfillmentType values copied onto old incoming records.
            received_evidence = bool(
                row.get("receivedAt") or row.get("receivedDate")
                or row.get("warehouseReceivedAt") or row.get("bulkShipmentReceivedAt")
                or receipt.get("receivedAt") or str(row.get("status") or "").strip().lower()
                in ("received", "stored", "quality_check", "quality_approved", "approved", "quality_passed")
            )
            if quality == "passed" and received_evidence and (canonical_warehouse or not row_marks_farmer):
                incoming.append(row)
        # A linked, quality-passed warehouse incoming row is authoritative when
        # legacy order metadata is absent. Explicit non-warehouse methods remain
        # excluded, so farmer-packed transfers cannot enter this workflow.
        # Reject only an explicitly non-warehouse canonical order method.
        # Keep this check consistent with the normalized eligibility check above;
        # legacy snapshots may use older labels or stale sourceMode values.
        explicitly_non_warehouse = bool(fulfillment_method) and fulfillment_method not in warehouse_methods
        if explicitly_non_warehouse or not incoming:
            return None

        usable_by_key: Dict[tuple, float] = {}
        for row in incoming:
            key = (str(row.get("productId")), str(row.get("variantId") or ""))
            usable_value = row.get("usableQuantity")
            # A passed QC receipt with an unset/zero usableQuantity still has
            # the physically received quantity available. Preserve a positive
            # explicitly recorded usableQuantity when one exists.
            usable = float(
                usable_value
                if usable_value is not None and float(usable_value) > 0
                else row.get("quantityReceived") or row.get("receivedQuantity")
                or row.get("actualReceivedQuantity") or row.get("quantity") or 0
            )
            usable_by_key[key] = usable_by_key.get(key, 0.0) + max(0.0, usable)

        existing = await warehouse_packing_repository.get_by_order(order_id, warehouse_id)
        existing_items = (existing or {}).get("packingItems") or []
        existing_by_key = {str(x.get("itemKey")): x for x in existing_items}

        packing_items = []
        shortages = []
        for item in order.get("items") or []:
            key = (str(item.get("productId")), str(item.get("variantId") or ""))
            item_key = f"{key[0]}:{key[1]}"
            required = float(item.get("quantity") or 0)
            available = min(required, max(0.0, usable_by_key.get(key, 0.0)))
            short = max(0.0, required - available)
            old = existing_by_key.get(item_key) or {}
            packed = min(
                required,
                max(0.0, float(old.get("packedQuantity") or 0)),
            )
            packing_items.append({
                "itemKey": item_key,
                "productId": key[0],
                "variantId": key[1] or None,
                "productName": item.get("productName") or "Product",
                "quantityRequired": required,
                "quantityAvailable": available,
                "quantityShort": (max(0.0, required - packed) if bool((existing or {}).get("packingAttemptComplete")) or str((existing or {}).get("status") or "").lower() in {"customer_approval_pending", "packed", "verified", "ready_for_dispatch", "dispatched"} else 0.0),
                "packedQuantity": packed,
                "unit": item.get("unit") or "kg",
                "verified": bool(old.get("verified")) if (short <= 1e-9 or bool((existing or {}).get("packingAttemptComplete"))) else False,
            })
            if short > 1e-9:
                shortages.append({
                    "productId": key[0],
                    "variantId": key[1] or None,
                    "required": required,
                    "available": available,
                    "shortage": short,
                })

        # Do not create a business shortage during allocation. Inventory availability
        # is only a planning signal. The authoritative shortage is created after
        # the packing team records actual packed quantities.
        total_required = sum(x["quantityRequired"] for x in packing_items)
        total_available = sum(x["quantityAvailable"] for x in packing_items)
        total_packed = sum(x["packedQuantity"] for x in packing_items)
        # No final shortage exists until actual packing is completed.
        has_shortage = False
        has_packable_stock = total_available > 1e-9

        if existing:
            # A packing-task GET/reconciliation must never move an order back
            # to an earlier workflow stage. Preserve any stage already reached
            # by the warehouse operator; only initialize legacy/unstarted tasks.
            existing_status = str(existing.get("status") or "ready_for_packing").lower()
            progressed_statuses = {
                "assigned",
                "packing",
                "partially_packed",
                "packed",
                "customer_approval_pending",
                "verified",
                "ready_for_dispatch",
                "dispatched",
            }
            if existing_status in progressed_statuses:
                next_status = existing_status
            else:
                next_status = "packed" if total_packed + 1e-9 >= total_required else "ready_for_packing"

            task_updates = {
                "packingItems": packing_items,
                "quantityRequired": total_required,
                "packedQuantity": total_packed,
                "status": next_status,
            }
            await warehouse_packing_repository.update_task(str(existing["_id"]), task_updates)
            task = await warehouse_packing_repository.get_by_id(str(existing["_id"]))
        else:
            first = packing_items[0] if packing_items else {}
            farmer_ref = str(order.get("farmerId") or order.get("farmer_id") or "")
            task_id = await warehouse_packing_repository.create_task({
                "warehouseId": ObjectId(warehouse_id),
                "orderId": ObjectId(order_id),
                "farmerId": ObjectId(farmer_ref) if ObjectId.is_valid(farmer_ref) else None,
                "productId": ObjectId(str(first["productId"])) if ObjectId.is_valid(str(first.get("productId") or "")) else None,
                "variantId": ObjectId(str(first["variantId"])) if ObjectId.is_valid(str(first.get("variantId") or "")) else None,
                "quantityRequired": total_required,
                "packedQuantity": total_packed,
                "packingItems": packing_items,
                "orderPacking": True,
                "status": "ready_for_packing",
                "packingResponsibility": "warehouse",
            })
            task = await warehouse_packing_repository.get_by_id(str(task_id)) if task_id else None

        # Keep the order-level stage aligned with the saved packing task.
        # This function is also called while reading the packing page, so it
        # must not reset a started/packed order to ready_for_packing.
        saved_status = str((task or {}).get("status") or "ready_for_packing").lower()
        stage_by_status = {
            "ready_for_packing": "ready_for_packing",
            "assigned": "packing_team_assigned",
            "packing": "packing",
            "partially_packed": "packing",
            "packed": "packed",
            "customer_approval_pending": "shortage_pending",
            "verified": "ready_for_dispatch",
            "ready_for_dispatch": "ready_for_dispatch",
            "dispatched": "dispatched",
        }
        stage = stage_by_status.get(saved_status, str(order.get("warehouseFulfillmentStage") or "ready_for_packing"))
        order_update = {
            "warehouseFulfillmentStage": stage,
            "packingReadiness": {
                "complete": not has_shortage,
                "partial": has_shortage and has_packable_stock,
                "missingItems": [],
                "shortagePending": has_shortage,
                "totalRequired": total_required,
                "totalAvailable": total_available,
                "totalPacked": total_packed,
            },
            "packingTaskId": task.get("_id") if task else None,
            "updatedAt": datetime.utcnow(),
        }
        # Do not clear an existing shortage decision when the task is merely
        # reconciled/read. Only packing completion or customer resolution owns it.
        if saved_status not in ("customer_approval_pending", "shortage_pending"):
            order_update["shortageResolutionRequired"] = has_shortage
        await order_repository.update({"_id": ObjectId(order_id)}, order_update)
        return task
    @staticmethod
    async def get_incoming_stock(
        warehouse_id: str,
        status: Optional[str] = None,
        skip: int = 0,
        limit: int = 100
    ) -> tuple[List[Dict[str, Any]], int]:
        incoming = await incoming_stock_repository.get_by_warehouse_id(
            warehouse_id, status, skip, limit
        )
        total = await incoming_stock_repository.count({
            "warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]},
            "deletedAt": None
        })
        return incoming, total

    @staticmethod
    async def create_outgoing(data: OutgoingStockCreate, packing_task_id: Optional[str] = None, failure_reason: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
        from app.repositories.order_repository import order_repository
        order = await order_repository.get_by_id(data.orderId)
        if not order:
            if failure_reason is not None: failure_reason.append("The customer order record could not be found.")
            return None
        # A warehouse-owned packing task is direct evidence that this order
        # entered this warehouse's packing workflow. Older orders may not have
        # fulfillmentMethod or a linked incoming receipt, so validate the task
        # as an alternative workflow authorization; inventory quantity checks
        # below remain mandatory.
        valid_packing_task = False
        if packing_task_id:
            from app.repositories.warehouse_packing_repository import warehouse_packing_repository
            packing_task = await warehouse_packing_repository.get_by_id(packing_task_id)
            valid_packing_task = bool(
                packing_task
                and str(packing_task.get("orderId")) == str(data.orderId)
                and str(packing_task.get("warehouseId")) == str(data.warehouseId)
                and str(packing_task.get("status") or "") in ("packing", "partially_packed", "assigned", "ready_for_packing", "packed")
                and any(
                    str(line.get("productId")) == str(data.productId)
                    and str(line.get("variantId") or "") == str(data.variantId or "")
                    for line in (packing_task.get("packingItems") or [])
                )
            )
            if not valid_packing_task and failure_reason is not None:
                failure_reason.append("The packing task does not authorize this order, product and warehouse combination.")
        fulfillment_method = str(order.get("fulfillmentMethod") or "").strip().lower()
        transfer_only = str(order.get("logisticsMode") or "") == "farmer_to_warehouse_to_local_hub_to_delivery_partner"

        # Some older customer orders do not carry fulfillmentMethod/warehouseId
        # even though Incoming Stock was physically received and stored against
        # this exact order. Treat a verified receipt as authoritative evidence of
        # warehouse fulfillment; never infer it from stock alone.
        incoming_rows = await incoming_stock_repository.find_many({
            "$and": [
                {"orderId": {"$in": [ObjectId(data.orderId), data.orderId]}},
                {"warehouseId": {"$in": [ObjectId(data.warehouseId), data.warehouseId]}},
                {"productId": {"$in": [ObjectId(data.productId), data.productId]}},
                {"variantId": {"$in": [ObjectId(data.variantId), data.variantId]} if data.variantId else {"$in": [None, ""]}},
                {"status": "stored"},
                {"$or": [{"qualityCheck": "passed"}, {"quality_check": "passed"}]},
                {"inventoryPostedAt": {"$exists": True, "$ne": None}},
                {"deletedAt": None},
            ]
        }, skip=0, limit=1000)
        valid_receipts = [
            row for row in incoming_rows
            if str(row.get("sourceMode") or "").strip().lower() not in ("farmer_fulfillment", "farmer_fulfillment_transfer")
            and str(row.get("fulfillmentType") or "").strip().lower() not in ("farmer_fulfillment", "farmer_fulfillment_transfer", "farmer packed")
        ]
        has_verified_warehouse_receipt = bool(valid_receipts)
        if fulfillment_method != "warehouse" and not transfer_only and not has_verified_warehouse_receipt and not valid_packing_task:
            if failure_reason is not None: failure_reason.append("The order is not marked for warehouse fulfillment and has no verified stored incoming-stock receipt or valid warehouse packing task.")
            return None
        assigned_warehouse_id = str(order.get("warehouseId") or "")
        if assigned_warehouse_id and assigned_warehouse_id != str(data.warehouseId):
            if failure_reason is not None: failure_reason.append(f"The order is assigned to warehouse {assigned_warehouse_id}, not the active packing warehouse {data.warehouseId}.")
            return None

        warehouse_ref = ObjectId(data.warehouseId)
        product_ref = ObjectId(data.productId)
        variant_ref = ObjectId(data.variantId) if data.variantId else None
        stock = await warehouse_stock_repository.find_one({
            "warehouseId": {"$in": [warehouse_ref, data.warehouseId]},
            "productId": {"$in": [product_ref, data.productId]},
            "variantId": {"$in": [variant_ref, str(variant_ref)]} if variant_ref else {"$in": [None, ""]},
            "deletedAt": None,
        })
        physical_quantity = float(stock.get("quantity", 0) or 0) if stock else 0.0
        reserved_quantity = float(stock.get("reservedQuantity", 0) or 0) if stock else 0.0
        available_quantity = max(0.0, physical_quantity - reserved_quantity)
        if not stock:
            if failure_reason is not None:
                failure_reason.append("No matching warehouse stock record exists for this warehouse/product/variant.")
            return None

        # Farmer-fulfillment transfers arrive already reserved for this exact
        # customer order. Requiring free stock here double-reserves the same
        # physical quantity (e.g. physical=1, reserved=1, available=0) and
        # incorrectly blocks packing. Only recognize the reservation when a
        # stored, inventory-posted incoming transfer is linked to this order,
        # warehouse, product and variant.
        # Any verified, stored receipt tied to this exact order + warehouse +
        # product + variant is order-scoped inventory evidence. The receipt may
        # already have reserved the quantity (including ordinary warehouse
        # receipts, not only farmer-fulfillment transfers). Do not require free
        # stock a second time when that same order's quantity is already held.
        order_scoped_receipt_quantity = sum(
            float(row.get("usableQuantity") or row.get("quantityReceived") or row.get("quantity") or 0)
            for row in valid_receipts
            if str(row.get("status") or "").strip().lower() == "stored"
            and row.get("inventoryPostedAt")
        )
        order_transfer_reserved = sum(
            float(row.get("usableQuantity") or row.get("quantityReceived") or row.get("quantity") or 0)
            for row in incoming_rows
            if str(row.get("sourceMode") or "").strip().lower() == "farmer_fulfillment_transfer"
            and str(row.get("status") or "").strip().lower() == "stored"
            and row.get("inventoryPostedAt")
        )
        order_scoped_reserved_quantity = max(order_scoped_receipt_quantity, order_transfer_reserved)
        quantity_to_dispatch = float(data.quantity)
        consumes_existing_order_reservation = (
            order_scoped_reserved_quantity + 1e-9 >= quantity_to_dispatch
            and reserved_quantity + 1e-9 >= quantity_to_dispatch
        )
        if not consumes_existing_order_reservation and available_quantity + 1e-9 < quantity_to_dispatch:
            reason = f"Insufficient available stock: requested {data.quantity}, physical {physical_quantity}, reserved {reserved_quantity}, available {available_quantity}. No matching order-specific stored receipt reservation was found."
            if failure_reason is not None:
                failure_reason.append(reason)
            logger.warning(
                "Cannot create outgoing stock: available inventory insufficient order=%s warehouse=%s product=%s variant=%s requested=%s physical=%s reserved=%s available=%s order_scoped_receipt_quantity=%s stock_id=%s",
                data.orderId, data.warehouseId, data.productId, data.variantId, data.quantity,
                physical_quantity, reserved_quantity, available_quantity, order_scoped_reserved_quantity,
                str(stock.get("_id")),
            )
            return None

        # A farmer-fulfillment transfer already reserved its quantity when it
        # was stored at the destination warehouse. Consume that reservation
        # later at physical dispatch; do not reserve it a second time here.
        # Ordinary warehouse stock still receives a fresh atomic reservation.
        reservation_created_here = False
        if not consumes_existing_order_reservation:
            reserved = await warehouse_stock_repository.reserve_stock(
                data.productId,
                data.quantity,
                data.warehouseId,
                data.variantId,
                stock_id=str(stock["_id"]),
            )
            if not reserved:
                if failure_reason is not None:
                    failure_reason.append("The stock record was found, but its atomic reservation failed. Refresh inventory and check concurrent reservations.")
                return None
            reservation_created_here = True

        outgoing_id = await outgoing_stock_repository.create_outgoing(data.dict())
        if not outgoing_id:
            if failure_reason is not None:
                failure_reason.append("Warehouse stock was reserved, but the outgoing dispatch record could not be created.")
            if reservation_created_here:
                await warehouse_stock_repository.release_reservation(
                    data.productId,
                    data.quantity,
                    data.warehouseId,
                    data.variantId,
                )
            return None
        return await outgoing_stock_repository.get_by_id(outgoing_id)

    @staticmethod
    async def update_outgoing_status(
        outgoing_id: str,
        status: str,
        warehouse_id: Optional[str] = None,
        data: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        outgoing = await outgoing_stock_repository.get_by_id(outgoing_id)
        if not outgoing:
            return None
        current_status = str(outgoing.get("status") or "pending")
        # Packing verification creates an outgoing record in "pending",
        # which represents the UI stage "Ready for Dispatch".
        # Delivery Decision must be recorded before the physical dispatch.
        allowed = {
            "pending": {"dispatched"},
            "packed": {"dispatched"},
            "dispatched": set(),
        }
        if status not in allowed.get(current_status, set()):
            return None
        if warehouse_id and str(outgoing.get("warehouseId")) != str(warehouse_id):
            return None
        from app.repositories.order_repository import order_repository
        order = await order_repository.get_by_id(str(outgoing.get("orderId"))) if outgoing.get("orderId") else None
        if not order:
            return None
        transfer_only = str(order.get("logisticsMode") or "") == "farmer_to_warehouse_to_local_hub_to_delivery_partner"
        if str(order.get("fulfillmentMethod") or "farmer") != "warehouse" and not transfer_only:
            return None

        # Exact warehouse sequence:
        # Ready for Dispatch -> Delivery Decision -> Warehouse Dispatch.
        # Never allow a package to leave the warehouse without a selected
        # nearby/long-distance delivery route.
        if status == "dispatched":
            route = str(outgoing.get("deliveryPartnerRoute") or "")
            if route not in ("nearby", "long_distance"):
                return None
            if str(order.get("warehouseFulfillmentStage") or "") not in (
                "ready_for_dispatch", "delivery_decision", "dispatched"
            ):
                return None

        status_data = dict(data or {})
        if status == "dispatched":
            status_data.setdefault("dispatchedAt", datetime.utcnow())
        success = await outgoing_stock_repository.update_status(outgoing_id, status, status_data)
        if not success:
            return None
        try:
            stage_map = {"packed": "packed", "dispatched": "dispatched"}
            if str(outgoing.get("orderId")) in ("", "None"):
                pass
            elif status in stage_map:
                from app.repositories.order_repository import order_repository
                await order_repository.update(
                    {"_id": ObjectId(str(outgoing["orderId"]))},
                    {"warehouseFulfillmentStage": stage_map[status], "updatedAt": datetime.utcnow()},
                )
        except Exception:
            logger.exception("Failed to update farmer order warehouse stage for outgoing %s", outgoing_id)

        if status == "dispatched":
            # The order workflow notifier informs customer/farmer/delivery after
            # the warehouse has actually completed the physical dispatch.
            try:
                updated_order = await order_repository.get_by_id(str(outgoing.get("orderId"))) if outgoing.get("orderId") else None
                if updated_order:
                    await NotificationService.send_order_workflow_update(
                        updated_order,
                        status="ready_for_delivery",
                        stage="dispatched",
                        title=f"Order #{updated_order.get('orderNumber') or outgoing.get('orderId')}: dispatched from warehouse",
                        message="The warehouse has dispatched the customer package. Delivery processing can continue.",
                        actor_role="warehouse",
                    )
            except Exception:
                logger.exception("Failed to send warehouse dispatch workflow notification")
            # Recovered dispatch rows created from an already completed packing
            # task may not have reserved stock through this service. Do not release
            # an unrelated reservation when that explicit marker is false.
            if outgoing.get("stockReservationCreated") is not False:
                await warehouse_stock_repository.release_stock(
                    str(outgoing["productId"]),
                    outgoing.get("quantity", 0),
                    str(outgoing["warehouseId"]) if outgoing.get("warehouseId") else None,
                    str(outgoing["variantId"]) if outgoing.get("variantId") else None,
                )
                await warehouse_repository.sync_capacity_usage(str(outgoing["warehouseId"]))
            # Complete the warehouse -> delivery handoff. An outgoing record
            # always carries orderId, so dispatching it must move the order
            # into the delivery-ready state instead of leaving the order stuck
            # in warehouse operations.
            order_id = outgoing.get("orderId")
            if order_id:
                from app.repositories.order_repository import order_repository
                order = await order_repository.get_by_id(str(order_id))
                if order and str(order.get("orderStatus") or "").lower() not in ("delivered", "completed", "cancelled"):
                    await order_repository.update(
                        {"_id": order["_id"]},
                        {
                            "orderStatus": "ready_for_delivery",
                            "warehouseDispatchedAt": datetime.utcnow(),
                            "updatedAt": datetime.utcnow(),
                        },
                    )
                    try:
                        updated_order = await order_repository.get_by_id(str(order["_id"]))
                        if updated_order:
                            await NotificationService.send_order_workflow_update(
                                updated_order,
                                status="ready_for_delivery",
                                stage="dispatched",
                                title=f"Order #{updated_order.get('orderNumber') or order['_id']}: warehouse dispatch complete",
                                message="Your order has left the warehouse and is ready for delivery routing.",
                                actor_role="warehouse",
                            )
                    except Exception:
                        logger.exception("Failed to notify roles after warehouse dispatch")
        return await outgoing_stock_repository.get_by_id(outgoing_id)

    @staticmethod
    async def get_outgoing_stock(
        warehouse_id: str,
        status: Optional[str] = None,
        skip: int = 0,
        limit: int = 100
    ) -> tuple[List[Dict[str, Any]], int]:
        outgoing = await outgoing_stock_repository.get_by_warehouse_id(
            warehouse_id, status, skip, limit
        )
        total = await outgoing_stock_repository.count({
            "warehouseId": ObjectId(warehouse_id),
            "deletedAt": None
        })
        return outgoing, total

    @staticmethod
    async def add_cold_storage(
        data: ColdStorageCreate,
        created_by: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        # Never merge by product: two orders from the same farmer may contain
        # the same product but must remain independently traceable.
        now = datetime.utcnow()
        payload = data.dict(exclude_none=True)
        warehouse_id = str(payload.get("warehouseId") or "")
        quantity = float(payload.get("quantity") or 0)
        if not warehouse_id or quantity <= 0:
            return None

        warehouse = await warehouse_repository.get_by_id(warehouse_id)
        if not warehouse:
            return None
        capacity = float(warehouse.get("coldStorageCapacity") or 0)
        current_cold_used = float(warehouse.get("coldStorageUsed") or 0)
        if capacity > 0 and current_cold_used + quantity > capacity:
            raise ValueError(
                f"Cold-storage capacity exceeded. Available: {max(0, capacity - current_cold_used):g}, requested: {quantity:g}."
            )

        for key in ("warehouseId", "productId", "variantId", "farmerId"):
            value = payload.get(key)
            if value and ObjectId.is_valid(str(value)):
                payload[key] = ObjectId(str(value))

        # If this product already exists in the warehouse stock ledger, hold
        # the exact quantity from normal allocation. If it does not exist yet,
        # retain a manual-only record and clearly require inventory reconciliation
        # before the product can be released into normal fulfillment.
        inventory_hold_applied = False
        inventory_hold_reason = "No matching catalogue stock row; inventory reconciliation required before release."
        held_stock_id = None
        product_id = payload.get("productId")
        variant_id = payload.get("variantId")
        if isinstance(product_id, ObjectId):
            stock_rows = await warehouse_stock_repository.get_by_warehouse_id(
                warehouse_id, skip=0, limit=100000
            )
            candidates = [
                row for row in stock_rows
                if str(row.get("productId") or "") == str(product_id)
                and str(row.get("variantId") or "") == str(variant_id or "")
                and row.get("_id") is not None
            ]
            for row in candidates:
                available = float(row.get("quantity") or 0) - float(row.get("reservedQuantity") or 0)
                if available + 1e-9 < quantity:
                    continue
                reserved = await warehouse_stock_repository.reserve_stock(
                    str(product_id),
                    quantity,
                    warehouse_id,
                    str(variant_id) if variant_id else None,
                    str(row["_id"]),
                )
                if reserved:
                    inventory_hold_applied = True
                    held_stock_id = row["_id"]
                    inventory_hold_reason = None
                    break
            if candidates and not inventory_hold_applied:
                raise ValueError(
                    "The matching warehouse stock does not have enough unreserved quantity. "
                    "Refresh inventory and verify the product, variant and quantity before adding it to cold storage."
                )

        payload["inventoryHoldApplied"] = inventory_hold_applied
        payload["inventoryHoldStatus"] = "held" if inventory_hold_applied else "unlinked"
        if inventory_hold_reason:
            payload["inventoryHoldReason"] = inventory_hold_reason
        if held_stock_id:
            payload["warehouseStockId"] = held_stock_id

        storage_token = str(ObjectId())[-6:].upper()
        payload["storageCode"] = f"CS-{now:%Y%m%d}-{storage_token}"
        payload["addedDate"] = now
        payload["status"] = "in_storage"
        payload["inspectionStatus"] = payload.get("inspectionStatus") or "pending"
        payload["releasedQuantity"] = float(payload.get("releasedQuantity") or 0)
        payload["disposedQuantity"] = float(payload.get("disposedQuantity") or 0)
        payload["createdBy"] = created_by
        payload["history"] = [{
            "event": "created",
            "quantity": quantity,
            "inventoryHoldApplied": inventory_hold_applied,
            "notes": "Manually added to cold storage",
            "actorId": created_by,
            "timestamp": now,
        }]
        storage_id = await cold_storage_repository.create_cold_storage(payload)
        if not storage_id:
            if inventory_hold_applied and held_stock_id:
                await warehouse_stock_repository.change_cold_storage_hold(
                    str(held_stock_id), quantity, "release"
                )
            return None
        return await cold_storage_repository.get_by_id(storage_id)

    @staticmethod
    async def update_cold_storage(
        storage_id: str,
        data: ColdStorageUpdate,
        warehouse_id: Optional[str] = None,
        actor_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        storage = await cold_storage_repository.get_by_id(storage_id)
        if not storage or (warehouse_id and str(storage.get("warehouseId")) != str(warehouse_id)):
            return None
        update_data = data.dict(exclude_unset=True)
        if not update_data:
            return storage
        now = datetime.utcnow()
        linked_stock_id = None
        if "productId" in update_data:
            if storage.get("inventoryHoldApplied"):
                if str(update_data.get("productId") or "") != str(storage.get("productId") or ""):
                    raise ValueError("The inventory link cannot be changed after stock has been held. Release the entry first.")
            else:
                product_ref = str(update_data.get("productId") or "").strip()
                if not ObjectId.is_valid(product_ref):
                    raise ValueError("Enter a valid catalogue product ID to link this entry to warehouse stock.")
                stock_rows = await warehouse_stock_repository.get_by_warehouse_id(
                    str(storage.get("warehouseId")), skip=0, limit=100000
                )
                candidates = [
                    row for row in stock_rows
                    if str(row.get("productId") or "") == product_ref
                    and str(row.get("variantId") or "") == str(update_data.get("variantId") or storage.get("variantId") or "")
                    and row.get("_id") is not None
                ]
                for row in candidates:
                    available = float(row.get("quantity") or 0) - float(row.get("reservedQuantity") or 0)
                    if available + 1e-9 < float(storage.get("quantity") or 0):
                        continue
                    reserved = await warehouse_stock_repository.reserve_stock(
                        product_ref,
                        float(storage.get("quantity") or 0),
                        str(storage.get("warehouseId")),
                        str(update_data.get("variantId") or storage.get("variantId") or "") or None,
                        str(row["_id"]),
                    )
                    if reserved:
                        linked_stock_id = row["_id"]
                        break
                if candidates and not linked_stock_id:
                    raise ValueError("The matching warehouse stock does not have enough unreserved quantity.")
                if not linked_stock_id:
                    raise ValueError("No matching warehouse stock row was found. Verify the product ID and variant.")
                update_data["productId"] = ObjectId(product_ref)
                update_data["warehouseStockId"] = linked_stock_id
                update_data["inventoryHoldApplied"] = True
                update_data["inventoryHoldStatus"] = "held"
                update_data["inventoryHoldReason"] = None
        for key in ("variantId",):
            value = update_data.get(key)
            if value and ObjectId.is_valid(str(value)):
                update_data[key] = ObjectId(str(value))
        if "inspectionStatus" in update_data:
            update_data["lastInspectionAt"] = now
        history = list(storage.get("history") or [])
        history.append({
            "event": "inspection_updated" if "inspectionStatus" in update_data else "details_updated",
            "inspectionStatus": update_data.get("inspectionStatus"),
            "notes": update_data.get("inspectionNotes") or update_data.get("conditionNotes"),
            "actorId": actor_id,
            "timestamp": now,
        })
        update_data["history"] = history
        query = {"_id": ObjectId(storage_id)}
        if warehouse_id:
            warehouse_ref = ObjectId(warehouse_id)
            query["warehouseId"] = {"$in": [warehouse_ref, warehouse_id]}
        success = await cold_storage_repository.update(query, update_data)
        if not success:
            if linked_stock_id:
                await warehouse_stock_repository.change_cold_storage_hold(
                    str(linked_stock_id), float(storage.get("quantity") or 0), "release"
                )
            return None
        return await cold_storage_repository.get_by_id(storage_id)

    @staticmethod
    async def change_cold_storage_quantity(
        storage_id: str,
        warehouse_id: str,
        quantity: float,
        action: str,
        actor_id: Optional[str] = None,
        notes: Optional[str] = None,
        destination: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        storage = await cold_storage_repository.get_by_id(storage_id)
        if not storage or str(storage.get("warehouseId")) != str(warehouse_id):
            return None
        current_quantity = float(storage.get("quantity") or 0)
        action_quantity = float(quantity)
        if action_quantity <= 0 or action_quantity > current_quantity:
            raise ValueError("Quantity must be greater than zero and no more than the quantity currently in cold storage.")
        if action == "release" and str(storage.get("inspectionStatus") or "pending") != "approved":
            raise ValueError("Inspect and approve this product before releasing it from cold storage.")
        if action not in {"release", "dispose"}:
            raise ValueError("Unsupported cold-storage quantity action.")
        if action == "release" and not storage.get("inventoryHoldApplied"):
            raise ValueError(
                "This manual entry is not linked to a warehouse stock row. Reconcile its product and inventory first; it cannot be released to normal fulfillment yet."
            )
        held_stock_id = storage.get("warehouseStockId")
        if storage.get("inventoryHoldApplied") and not held_stock_id:
            raise ValueError("The inventory hold reference is missing. Contact the warehouse administrator before processing this entry.")
        if storage.get("inventoryHoldApplied"):
            stock_updated = await warehouse_stock_repository.change_cold_storage_hold(
                str(held_stock_id), action_quantity, action
            )
            if not stock_updated:
                raise ValueError(
                    "The linked warehouse stock hold could not be updated. Refresh inventory and verify available quantity before continuing."
                )
        remaining = round(current_quantity - action_quantity, 4)
        now = datetime.utcnow()
        history = list(storage.get("history") or [])
        history.append({
            "event": "released" if action == "release" else "disposed",
            "quantity": action_quantity,
            "remainingQuantity": remaining,
            "notes": notes,
            "destination": destination,
            "actorId": actor_id,
            "timestamp": now,
        })
        updates = {
            "quantity": remaining,
            "status": ("released" if action == "release" else "disposed") if remaining <= 0 else "in_storage",
            "releasedQuantity": float(storage.get("releasedQuantity") or 0) + (action_quantity if action == "release" else 0),
            "disposedQuantity": float(storage.get("disposedQuantity") or 0) + (action_quantity if action == "dispose" else 0),
            "releaseDestination": destination if action == "release" else storage.get("releaseDestination"),
            "history": history,
        }
        # Compare the current quantity in the update filter to avoid two staff
        # members releasing or disposing of the same physical quantity.
        query = {
            "_id": ObjectId(storage_id),
            "warehouseId": ObjectId(warehouse_id),
            "quantity": storage.get("quantity"),
        }
        success = await cold_storage_repository.update(query, updates)
        if not success:
            if storage.get("inventoryHoldApplied") and held_stock_id:
                if action == "release":
                    await warehouse_stock_repository.reserve_stock(
                        str(storage.get("productId")),
                        action_quantity,
                        warehouse_id,
                        str(storage.get("variantId")) if storage.get("variantId") else None,
                        str(held_stock_id),
                    )
                else:
                    await warehouse_stock_repository.restore_cold_storage_disposal(
                        str(held_stock_id), action_quantity
                    )
            raise ValueError("This entry changed while you were processing it. Refresh the page and try again.")
        return await cold_storage_repository.get_by_id(storage_id)

    @staticmethod
    async def get_cold_storage(
        warehouse_id: str,
        skip: int = 0,
        limit: int = 100
    ) -> tuple[List[Dict[str, Any]], int]:
        storage = await cold_storage_repository.get_by_warehouse_id(
            warehouse_id, skip, limit
        )
        total = await cold_storage_repository.count({
            "warehouseId": {"$in": [ObjectId(warehouse_id), warehouse_id]},
            "deletedAt": None
        })
        return storage, total

    @staticmethod
    async def create_transfer(data: WarehouseTransferCreate) -> Optional[Dict[str, Any]]:
        destination = await warehouse_repository.get_by_id(data.toWarehouseId)
        if not destination or str(data.fromWarehouseId) == str(data.toWarehouseId):
            return None
        source_stock = await warehouse_stock_repository.find_one({
            "warehouseId": ObjectId(data.fromWarehouseId),
            "productId": ObjectId(data.productId),
            "variantId": ObjectId(data.variantId) if data.variantId else None,
            "deletedAt": None
        })
        if not source_stock or source_stock.get("quantity", 0) < data.quantity:
            return None
        transfer_id = await warehouse_transfer_repository.create_transfer(data.dict())
        if not transfer_id:
            return None
        reserved = await warehouse_stock_repository.reserve_stock(
            data.productId,
            data.quantity,
            data.fromWarehouseId,
            data.variantId,
        )
        if not reserved:
            await warehouse_transfer_repository.cancel_transfer(
                transfer_id,
                "Stock reservation failed"
            )
            return None
        return await warehouse_transfer_repository.get_by_id(transfer_id)

    @staticmethod
    async def complete_transfer(
        transfer_id: str,
        received_by: str,
        warehouse_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        transfer = await warehouse_transfer_repository.get_by_id(transfer_id)
        if not transfer:
            return None
        if warehouse_id and str(transfer.get("toWarehouseId")) != str(warehouse_id):
            return None
        success = await warehouse_transfer_repository.complete_transfer(
            transfer_id,
            received_by
        )
        if not success:
            return None
        await warehouse_stock_repository.release_stock(
            str(transfer["productId"]),
            transfer.get("quantity", 0),
            str(transfer["fromWarehouseId"]) if transfer.get("fromWarehouseId") else None
        )
        await warehouse_repository.sync_capacity_usage(str(transfer["fromWarehouseId"]))
        stock_data = {
            "warehouseId": transfer["toWarehouseId"],
            "productId": transfer["productId"],
            "variantId": transfer.get("variantId"),
            "quantity": transfer.get("quantity", 0),
            "batchNumber": transfer.get("batchNumber")
        }
        await warehouse_stock_repository.create_stock(stock_data)
        await warehouse_repository.sync_capacity_usage(str(transfer["toWarehouseId"]))
        return await warehouse_transfer_repository.get_by_id(transfer_id)

    @staticmethod
    async def get_transfers(
        warehouse_id: str,
        status: Optional[str] = None,
        skip: int = 0,
        limit: int = 100
    ) -> tuple[List[Dict[str, Any]], int]:
        transfers = await warehouse_transfer_repository.get_by_warehouse_id(
            warehouse_id, status, skip, limit
        )
        total = await warehouse_transfer_repository.count({
            "$or": [
                {"fromWarehouseId": ObjectId(warehouse_id)},
                {"toWarehouseId": ObjectId(warehouse_id)}
            ],
            "deletedAt": None
        })
        return transfers, total


warehouse_service = WarehouseService()
