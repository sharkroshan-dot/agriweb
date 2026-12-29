"""AgriConnect Official issue and schedule communication.

Issues are order-linked, role-authorized records. Proposed schedule changes are
not applied until the customer accepts them (or an authorized admin resolves
the issue), and every proposal/decision is retained in the issue history.
"""
from datetime import datetime, date
from typing import Optional, Literal
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.api.v1.auth import get_current_user
from app.repositories.order_repository import order_repository
from app.repositories.base_repository import BaseRepository
from app.services.notification_service import NotificationService
from app.schemas.notification import NotificationType, NotificationPriority

router = APIRouter()
issue_repository = BaseRepository("official_order_issues")


class IssueCreate(BaseModel):
    order_id: Optional[str] = None
    order_number: Optional[str] = None
    issue_type: Literal[
        "warehouse_delay", "packing_delay", "stock_unavailable", "quality_issue",
        "route_blocked", "vehicle_unavailable", "delivery_delay",
        "customer_unavailable", "address_issue", "payment_issue", "other"
    ]
    description: str = Field(min_length=5, max_length=2000)
    proposed_date: Optional[date] = None
    proposed_time_slot: Optional[str] = Field(None, max_length=80)


class IssueProposal(BaseModel):
    proposed_date: date
    proposed_time_slot: Optional[str] = Field(None, max_length=80)
    resolution_note: str = Field(min_length=5, max_length=1000)


class IssueDecision(BaseModel):
    decision: Literal["accept", "request_another_date", "cancel_request"]
    requested_date: Optional[date] = None
    note: Optional[str] = Field(None, max_length=1000)


def _uid(user: dict) -> str:
    return str(user["_id"])


def _role(user: dict) -> str:
    return str(user.get("role") or "").lower()


async def _order_role_access(order: dict, user: dict) -> bool:
    role, uid = _role(user), _uid(user)
    if role in {"admin", "super_admin", "operations", "support"}:
        return True
    def same(value):
        return value is not None and str(value) == uid
    if role == "customer":
        return same(order.get("customerId"))
    if role == "farmer":
        return same(order.get("farmerId"))
    if role == "delivery":
        return same(order.get("deliveryPartnerId"))
    if role == "warehouse":
        facility_fields = (
            "warehouseId", "assignedWarehouseId", "sourceWarehouseId",
            "destinationWarehouseId", "currentWarehouseId", "localHubId",
            "assignedHubId", "sourceHubId", "destinationHubId", "warehouseManagerId",
        )
        if any(same(order.get(key)) for key in facility_fields):
            return True
        warehouse_ids = [order.get(key) for key in facility_fields if key != "warehouseManagerId" and order.get(key)]
        try:
            from app.services.warehouse_service import WarehouseService
            for warehouse_id in warehouse_ids:
                warehouse = await WarehouseService.get_warehouse(str(warehouse_id))
                if warehouse and same(warehouse.get("managerId")):
                    return True
        except Exception:
            pass
        return False
    if role == "business":
        return same(order.get("businessUserId"))
    return False


async def _issue_access(issue: dict, user: dict) -> bool:
    if _role(user) in {"admin", "super_admin", "operations", "support"}:
        return True
    # Re-check the live order assignment on every request. A replaced delivery
    # partner or reassigned warehouse must not retain access through an old
    # participant snapshot stored on the issue.
    order = await order_repository.get_by_id(str(issue.get("order_id") or ""))
    return bool(order and await _order_role_access(order, user))


async def _notify(user_id: Optional[str], title: str, message: str, data: dict,
                  priority: NotificationPriority = NotificationPriority.HIGH):
    if not user_id:
        return
    try:
        ObjectId(str(user_id))
        await NotificationService.create_in_app_notification(
            user_id=str(user_id), type=NotificationType.SYSTEM, title=title,
            message=message, data=data, priority=priority, mandatory=True
        )
    except Exception:
        # A notification failure must not undo the durable issue/order action.
        import logging
        logging.getLogger(__name__).exception("Official notification delivery failed")


async def _notify_issue_participants(issue: dict, title: str, message: str):
    issue_id = str(issue.get("_id") or issue.get("id") or "")
    order_id = str(issue.get("order_id") or "")
    updated_at = issue.get("updatedAt") or issue.get("updated_at") or issue.get("createdAt") or issue.get("created_at")
    workflow_timestamp = updated_at.isoformat() if isinstance(updated_at, datetime) else str(updated_at or "")
    data = {
        "targetType": "official_issue", "targetId": issue_id,
        "issueId": str(issue.get("issue_number")), "orderId": order_id,
        "orderNumber": issue.get("order_number"),
        "workflowEventId": f"issue:{issue_id}:{workflow_timestamp}:{title}:{message}",
        "actionUrl": f"/messages?conversationId=order-chat-{order_id}" if order_id else "/messages"
    }
    order = await order_repository.get_by_id(str(issue.get("order_id") or ""))
    recipients = set()
    if order:
        recipients = {
            str(order.get(k)) for k in (
                "customerId", "farmerId", "deliveryPartnerId", "businessUserId",
                "warehouseManagerId"
            ) if order.get(k)
        }
    if not recipients:
        recipients = set(str(x) for x in issue.get("participant_ids", []) if x)
    try:
        from app.services.warehouse_service import WarehouseService
        warehouse_ids = [order.get(k) for k in (
            "warehouseId", "assignedWarehouseId", "sourceWarehouseId",
            "destinationWarehouseId", "currentWarehouseId", "localHubId",
            "assignedHubId", "sourceHubId", "destinationHubId",
        ) if order and order.get(k)]
        for warehouse_id in warehouse_ids:
            warehouse = await WarehouseService.get_warehouse(str(warehouse_id))
            if warehouse and warehouse.get("managerId"):
                recipients.add(str(warehouse["managerId"]))
    except Exception:
        pass
    # Operations/admin staff receive issue escalations as well as the order team.
    try:
        admins = await BaseRepository("users").find_many(
            {"role": {"$in": ["admin", "super_admin", "operations"]}, "isActive": True},
            limit=50,
        )
        recipients.update(str(user.get("_id")) for user in admins if user.get("_id"))
    except Exception:
        pass
    for uid in recipients:
        await _notify(uid, title, message, data)


def _public_issue(issue: dict) -> dict:
    result = dict(issue)
    result["id"] = str(result.pop("_id", result.get("id", "")))
    return result


@router.get("/issues")
async def list_official_issues(
    status: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    uid = _uid(current_user)
    query = {"participant_ids": uid}
    if _role(current_user) in {"admin", "super_admin", "operations", "support"}:
        query = {}
    if status:
        query["status"] = status
    issues = await issue_repository.find_many(query, limit=200, sort=[("updatedAt", -1)])
    if _role(current_user) not in {"admin", "super_admin", "operations", "support"}:
        visible = []
        for issue in issues:
            if await _issue_access(issue, current_user):
                visible.append(issue)
        issues = visible
    return {"success": True, "data": [_public_issue(x) for x in issues]}


@router.post("/issues")
async def create_official_issue(body: IssueCreate, current_user: dict = Depends(get_current_user)):
    order = await order_repository.get_by_id(body.order_id) if body.order_id else None
    lookup_number = body.order_number or body.order_id
    if not order and lookup_number:
        order = await order_repository.get_by_order_number(lookup_number)
    if not order or not await _order_role_access(order, current_user):
        raise HTTPException(status_code=404, detail="Order not found or not accessible")
    uid, role = _uid(current_user), _role(current_user)
    participants = {
        str(order.get(k)) for k in (
            "customerId", "farmerId", "warehouseId", "assignedWarehouseId",
            "sourceWarehouseId", "destinationWarehouseId", "currentWarehouseId",
            "localHubId", "assignedHubId", "sourceHubId", "destinationHubId",
            "deliveryPartnerId", "businessUserId"
        ) if order.get(k)
    }
    participants.add(uid)
    order_id = str(order.get("_id"))
    order_number = order.get("orderNumber") or body.order_number or order_id
    now = datetime.utcnow()
    issue_number = "ISS-" + now.strftime("%Y%m%d") + "-" + str(ObjectId())[-6:].upper()
    issue = {
        "issue_number": issue_number, "order_id": order_id,
        "order_number": order_number, "issue_type": body.issue_type,
        "description": body.description.strip(), "reported_by": uid,
        "reported_role": role, "participant_ids": sorted(participants),
        "status": "reported", "proposed_date": body.proposed_date.isoformat() if body.proposed_date else None,
        "proposed_time_slot": body.proposed_time_slot, "resolution_note": None,
        "history": [{"action": "reported", "actor_id": uid, "actor_role": role,
                     "note": body.description.strip(), "at": now}],
        "createdAt": now, "updatedAt": now,
    }
    inserted_id = await issue_repository.create(issue)
    if not inserted_id:
        raise HTTPException(status_code=500, detail="Could not save the issue")
    issue["_id"] = ObjectId(inserted_id)
    await _notify_issue_participants(
        issue, f"Issue reported for {order_number}",
        f"{body.issue_type.replace('_', ' ').title()}: {body.description.strip()}"
    )
    return {"success": True, "data": _public_issue(issue)}


@router.post("/issues/{issue_id}/proposal")
async def propose_issue_resolution(
    issue_id: str, body: IssueProposal, current_user: dict = Depends(get_current_user)
):
    issue = await issue_repository.get_by_id(issue_id)
    if not issue or not await _issue_access(issue, current_user):
        raise HTTPException(status_code=404, detail="Issue not found")
    role = _role(current_user)
    if role not in {"warehouse", "farmer", "delivery", "admin", "super_admin", "operations"}:
        raise HTTPException(status_code=403, detail="Your role cannot propose this schedule change")
    if body.proposed_date <= date.today():
        raise HTTPException(status_code=400, detail="Choose a delivery date after today")
    if issue.get("status") in {"resolved", "cancelled"}:
        raise HTTPException(status_code=409, detail="This issue is already closed")
    order = await order_repository.get_by_id(str(issue.get("order_id")))
    if not order:
        raise HTTPException(status_code=404, detail="Related order not found")
    if role not in {"admin", "super_admin", "operations"} and not await _order_role_access(order, current_user):
        raise HTTPException(status_code=403, detail="You are not assigned to this order")
    deadline = order.get("deliveryDeadline")
    if deadline:
        deadline_date = deadline.date() if isinstance(deadline, datetime) else date.fromisoformat(str(deadline)[:10])
        if body.proposed_date > deadline_date:
            raise HTTPException(status_code=400, detail=f"Proposed date exceeds the order delivery deadline ({deadline_date.isoformat()})")
    old_date = order.get("deliveryDate")
    now = datetime.utcnow()
    update = {
        "status": "awaiting_customer", "proposed_date": body.proposed_date.isoformat(),
        "proposed_time_slot": body.proposed_time_slot,
        "previous_date": str(old_date) if old_date else None,
        "resolution_note": body.resolution_note.strip(), "proposed_by": _uid(current_user),
        "proposed_by_role": role, "updatedAt": now,
    }
    await issue_repository.collection.update_one(
        {"_id": issue["_id"]},
        {"$set": update, "$push": {"history": {
            "action": "schedule_proposed", "actor_id": _uid(current_user),
            "actor_role": role, "note": body.resolution_note.strip(),
            "previous_date": str(old_date) if old_date else None,
            "proposed_date": body.proposed_date.isoformat(), "at": now
        }}}
    )
    issue.update(update)
    await _notify_issue_participants(
        issue, f"New delivery date proposed for {issue.get('order_number')}",
        f"{body.resolution_note.strip()} Proposed date: {body.proposed_date.isoformat()}."
    )
    return {"success": True, "data": _public_issue(issue)}


@router.post("/issues/{issue_id}/decision")
async def decide_issue_resolution(
    issue_id: str, body: IssueDecision, current_user: dict = Depends(get_current_user)
):
    issue = await issue_repository.get_by_id(issue_id)
    if not issue or not await _issue_access(issue, current_user):
        raise HTTPException(status_code=404, detail="Issue not found")
    role = _role(current_user)
    if role not in {"customer", "business", "admin", "super_admin", "operations"}:
        raise HTTPException(status_code=403, detail="Only the order customer, B2B buyer or authorized admin can decide")
    order = await order_repository.get_by_id(str(issue.get("order_id")))
    if not order:
        raise HTTPException(status_code=404, detail="Related order not found")
    if role == "customer" and str(order.get("customerId")) != _uid(current_user):
        raise HTTPException(status_code=403, detail="Only the order customer can decide")
    if role == "business" and str(order.get("businessUserId")) != _uid(current_user):
        raise HTTPException(status_code=403, detail="Only the business buyer for this order can decide")
    if issue.get("status") != "awaiting_customer":
        raise HTTPException(status_code=409, detail="There is no proposed schedule awaiting a decision")
    now = datetime.utcnow()
    if body.decision == "accept":
        proposed_date = issue.get("proposed_date")
        if not proposed_date:
            raise HTTPException(status_code=400, detail="The proposal has no delivery date")
        # Keep the existing calendar field names used by farmer delivery calendar.
        weekday = date.fromisoformat(proposed_date).strftime("%A")
        order_update = await order_repository.collection.update_one(
            {"_id": order["_id"]},
            {"$set": {
                "deliveryDate": proposed_date,
                "deliveryDay": weekday,
                "deliveryTimeSlot": issue.get("proposed_time_slot"),
                "updatedAt": now,
            }, "$push": {"statusHistory": {
                "status": str(order.get("orderStatus") or order.get("status") or "pending"),
                "eventType": "delivery_rescheduled", "title": "Delivery date confirmed",
                "description": issue.get("resolution_note"), "changedBy": _uid(current_user),
                "actorRole": role, "timestamp": now,
                "metadata": {"previousDate": issue.get("previous_date"), "newDate": proposed_date,
                             "issueId": issue.get("issue_number")}
            }}}
        )
        if order_update.matched_count != 1:
            raise HTTPException(status_code=409, detail="Order schedule could not be updated")
        new_status = "resolved"
        title = f"Delivery rescheduled for {issue.get('order_number')}"
        message = f"The customer confirmed the new delivery date: {proposed_date}."
    elif body.decision == "request_another_date":
        if not body.requested_date:
            raise HTTPException(status_code=400, detail="Choose a requested date")
        new_status = "reported"
        title = f"New date requested for {issue.get('order_number')}"
        message = f"The customer requested another date: {body.requested_date.isoformat()}."
    else:
        new_status = "cancellation_requested"
        title = f"Cancellation requested for {issue.get('order_number')}"
        message = body.note or "The customer requested cancellation. Admin review is required."
    await issue_repository.collection.update_one(
        {"_id": issue["_id"]},
        {"$set": {"status": new_status, "customer_decision": body.decision,
                  "customer_requested_date": body.requested_date.isoformat() if body.requested_date else None,
                  "customer_note": body.note, "updatedAt": now},
         "$push": {"history": {"action": body.decision, "actor_id": _uid(current_user),
                              "actor_role": role, "note": body.note, "at": now}}}
    )
    issue.update({"status": new_status, "updatedAt": now})
    await _notify_issue_participants(issue, title, message)
    return {"success": True, "data": _public_issue(issue)}
