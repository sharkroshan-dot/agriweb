from datetime import datetime
from typing import Optional, List
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.v1.auth import get_current_user
from app.database.mongodb import MongoDB

router = APIRouter()


def _oid(value: str, label: str):
    if not ObjectId.is_valid(value):
        raise HTTPException(status_code=400, detail=f"Invalid {label}")
    return ObjectId(value)


def _safe(value):
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, list):
        return [_safe(item) for item in value]
    if isinstance(value, dict):
        return {key: _safe(item) for key, item in value.items() if key != "_id"} | ({"id": str(value["_id"])} if value.get("_id") else {})
    return value


def _warehouse_user(user):
    if user.get("role") != "warehouse" or user.get("facilityType") == "local_hub":
        raise HTTPException(status_code=403, detail="Only a parent warehouse manager can manage farm collection trips")


async def _warehouse(user):
    from app.repositories.warehouse_repository import warehouse_repository
    row = await warehouse_repository.get_by_manager(str(user["_id"]))
    if not row:
        raise HTTPException(status_code=404, detail="Warehouse not found")
    return row


class VehicleRateInput(BaseModel):
    vehicleType: str = Field(..., pattern="^(4_wheeler|6_wheeler)$")
    vehicleLabel: str = Field(..., min_length=3, max_length=60)
    fixedBase: float = Field(..., ge=0, le=100000)
    includedKm: float = Field(..., ge=0, le=5000)
    extraKmRate: float = Field(..., ge=0, le=10000)
    minimumTripCharge: float = Field(default=0, ge=0, le=100000)
    maxCapacityKg: float = Field(..., gt=0, le=100000)
    active: bool = True


class CreateTripInput(BaseModel):
    collectionJobIds: List[str] = Field(..., min_length=2, max_length=100)
    vehicleType: str = Field(..., pattern="^(4_wheeler|6_wheeler)$")
    estimatedKm: float = Field(..., gt=0, le=5000)
    fuelAdjustment: float = Field(default=0, ge=0, le=100000)
    transporterName: str = Field(..., min_length=2, max_length=120)
    workDate: str = Field(..., min_length=10, max_length=10)
    note: Optional[str] = Field(None, max_length=500)


class CompleteTripInput(BaseModel):
    actualKm: float = Field(..., gt=0, le=5000)
    actualFuelAdjustment: float = Field(default=0, ge=0, le=100000)
    actualTransporterAmount: Optional[float] = Field(None, ge=0, le=1000000)
    handoverReference: Optional[str] = Field(None, max_length=160)
    note: Optional[str] = Field(None, max_length=500)


class FarmerRecoveryInput(BaseModel):
    farmerId: str = Field(..., min_length=1)
    recoveryAmount: float = Field(..., ge=0, le=1000000)


class ReconcileTripInput(BaseModel):
    farmerRecoveries: List[FarmerRecoveryInput] = Field(default_factory=list, max_length=100)
    note: Optional[str] = Field(None, max_length=500)


class RecordRecoveryInput(BaseModel):
    farmerId: str = Field(..., min_length=1)
    amount: float = Field(..., gt=0, le=1000000)
    reference: str = Field(..., min_length=3, max_length=160)
    note: Optional[str] = Field(None, max_length=500)


class HubTripPaymentInput(BaseModel):
    paymentMethod: str = Field(..., pattern="^(upi|bank_transfer|cash)$")
    paymentReference: str = Field(..., min_length=3, max_length=160)
    note: Optional[str] = Field(None, max_length=500)


def _trip_cost(rate, km, fuel):
    extra = max(0.0, float(km) - float(rate.get("includedKm") or 0))
    raw = float(rate.get("fixedBase") or 0) + extra * float(rate.get("extraKmRate") or 0) + float(fuel or 0)
    return round(max(raw, float(rate.get("minimumTripCharge") or 0)), 2)


def _allocations(jobs, total_cost):
    by_farmer = {}
    for job in jobs:
        farmer = str(job.get("farmerId") or "")
        if not farmer:
            raise HTTPException(status_code=422, detail="Every collection job must have a farmer assigned")
        entry = by_farmer.setdefault(farmer, {"farmerId": farmer, "weightKg": 0.0, "collectionJobIds": [], "references": []})
        entry["weightKg"] += float(job.get("quantity") or 0)
        entry["collectionJobIds"].append(str(job["_id"]))
        entry["references"].append(str(job.get("orderNumber") or job.get("collectionReference") or job["_id"]))
    total_weight = sum(row["weightKg"] for row in by_farmer.values())
    if total_weight <= 0:
        raise HTTPException(status_code=422, detail="Selected collection jobs must have a positive total weight")
    rows = list(by_farmer.values())
    allocated = 0.0
    for index, row in enumerate(rows):
        share = round(total_cost - allocated, 2) if index == len(rows) - 1 else round(total_cost * row["weightKg"] / total_weight, 2)
        row["shareAmount"] = share
        row["deductionStatus"] = "pending_admin_approval"
        allocated += share
    return rows, round(total_weight, 2)


@router.get("/warehouse/me/finance/collection-trips")
async def warehouse_collection_trips(current_user: dict = Depends(get_current_user)):
    _warehouse_user(current_user)
    warehouse = await _warehouse(current_user)
    wid = warehouse["_id"]
    rates = await MongoDB.get_collection("collection_vehicle_rates").find({"active": True, "deletedAt": None}).to_list(length=20)
    trips = await MongoDB.get_collection("farm_collection_trips").find({"warehouseId": wid, "deletedAt": None}).sort("createdAt", -1).to_list(length=300)
    expenses = await MongoDB.get_collection("hub_transport_expenses").find({"warehouseId": wid, "deletedAt": None}).to_list(length=500)
    used_ids = {str(job_id) for trip in trips for job_id in trip.get("collectionJobIds", [])}
    used_ids.update(str(row.get("collectionJobId")) for row in expenses if row.get("collectionJobId"))
    jobs = await MongoDB.get_collection("warehouse_collections").find({
        "warehouseId": {"$in": [wid, str(wid)]},
        "status": {"$in": ["arrived_warehouse", "completed", "received"]},
        "farmerId": {"$ne": None},
        "deletedAt": None,
    }).sort("createdAt", -1).to_list(length=500)
    farmer_ids = list({_oid(str(job["farmerId"]), "farmer id") for job in jobs if ObjectId.is_valid(str(job.get("farmerId") or ""))})
    farmers = await MongoDB.get_collection("users").find({"_id": {"$in": farmer_ids}}).to_list(length=500) if farmer_ids else []
    names = {str(row["_id"]): (row.get("name") or row.get("username") or "Farmer") for row in farmers}
    available = [{
        "id": str(job["_id"]), "reference": str(job.get("orderNumber") or job.get("collectionReference") or job["_id"]),
        "farmerId": str(job.get("farmerId") or ""), "farmerName": names.get(str(job.get("farmerId")), "Farmer"),
        "productName": job.get("productName") or "Farm produce", "weightKg": float(job.get("quantity") or 0),
    } for job in jobs if str(job["_id"]) not in used_ids]
    return {"success": True, "data": {"rates": [_safe(row) for row in rates], "trips": [_safe(row) for row in trips], "availableCollectionJobs": available}}


@router.post("/warehouse/me/finance/collection-trips")
async def create_collection_trip(payload: CreateTripInput, current_user: dict = Depends(get_current_user)):
    _warehouse_user(current_user)
    warehouse = await _warehouse(current_user)
    if len(set(payload.collectionJobIds)) != len(payload.collectionJobIds):
        raise HTTPException(status_code=422, detail="A collection job can only be selected once")
    try:
        datetime.strptime(payload.workDate, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="Work date must use YYYY-MM-DD")
    rate = await MongoDB.get_collection("collection_vehicle_rates").find_one({"vehicleType": payload.vehicleType, "active": True, "deletedAt": None})
    if not rate:
        raise HTTPException(status_code=409, detail=f"Admin has not configured an active {payload.vehicleType.replace('_', ' ')} tariff")
    ids = [_oid(value, "collection job id") for value in payload.collectionJobIds]
    jobs = await MongoDB.get_collection("warehouse_collections").find({
        "_id": {"$in": ids}, "warehouseId": {"$in": [warehouse["_id"], str(warehouse["_id"])]},
        "status": {"$in": ["arrived_warehouse", "completed", "received"]}, "deletedAt": None,
    }).to_list(length=100)
    if len(jobs) != len(ids):
        raise HTTPException(status_code=409, detail="One or more selected collections are not completed at this warehouse")
    existing = await MongoDB.get_collection("farm_collection_trips").find_one({"collectionJobIds": {"$in": ids}, "deletedAt": None})
    legacy = await MongoDB.get_collection("hub_transport_expenses").find_one({"collectionJobId": {"$in": ids}, "deletedAt": None})
    if existing or legacy:
        raise HTTPException(status_code=409, detail="At least one selected collection already belongs to a trip or has an individual transport expense")
    total_weight = sum(float(job.get("quantity") or 0) for job in jobs)
    if total_weight > float(rate.get("maxCapacityKg") or 0):
        raise HTTPException(status_code=422, detail=f"Selected load {total_weight:.2f} kg exceeds this vehicle capacity of {float(rate.get('maxCapacityKg') or 0):.2f} kg")
    estimate = _trip_cost(rate, payload.estimatedKm, payload.fuelAdjustment)
    allocations, total_weight = _allocations(jobs, estimate)
    now = datetime.utcnow()
    doc = {
        "warehouseId": warehouse["_id"], "collectionJobIds": ids,
        "collectionReferences": [str(job.get("orderNumber") or job.get("collectionReference") or job["_id"]) for job in jobs],
        "vehicleType": payload.vehicleType, "vehicleLabel": rate.get("vehicleLabel"),
        "rateSnapshot": {key: rate.get(key) for key in ("fixedBase", "includedKm", "extraKmRate", "minimumTripCharge", "maxCapacityKg")},
        "estimatedKm": payload.estimatedKm, "estimatedFuelAdjustment": payload.fuelAdjustment,
        "estimatedCost": estimate, "actualKm": None, "actualFuelAdjustment": None, "actualCost": None,
        "totalWeightKg": total_weight, "farmerAllocations": allocations,
        "transporterName": payload.transporterName.strip(), "workDate": datetime.strptime(payload.workDate, "%Y-%m-%d"),
        "note": payload.note, "status": "pending_admin_approval", "adminApprovalStatus": "pending",
        "paymentStatus": "unpaid", "createdBy": ObjectId(str(current_user["_id"])),
        "createdAt": now, "updatedAt": now, "deletedAt": None,
    }
    result = await MongoDB.get_collection("farm_collection_trips").insert_one(doc)
    return {"success": True, "data": {"id": str(result.inserted_id), "estimatedCost": estimate, "totalWeightKg": total_weight, "farmerAllocations": allocations, "status": doc["status"]}, "message": "Collection trip submitted for Admin approval"}


@router.post("/warehouse/me/finance/collection-trips/{trip_id}/complete")
async def complete_collection_trip(trip_id: str, payload: CompleteTripInput, current_user: dict = Depends(get_current_user)):
    _warehouse_user(current_user)
    warehouse = await _warehouse(current_user)
    trips = MongoDB.get_collection("farm_collection_trips")
    row = await trips.find_one({"_id": _oid(trip_id, "trip id"), "warehouseId": warehouse["_id"], "deletedAt": None})
    if not row:
        raise HTTPException(status_code=404, detail="Collection trip not found")
    if row.get("adminApprovalStatus") != "approved":
        raise HTTPException(status_code=409, detail="Admin must approve the estimated route before the trip can be completed")
    if row.get("actualCost") is not None:
        raise HTTPException(status_code=409, detail="Actual trip cost has already been submitted")
    rate = row.get("rateSnapshot") or {}
    calculated = _trip_cost(rate, payload.actualKm, payload.actualFuelAdjustment)
    actual_cost = round(payload.actualTransporterAmount if payload.actualTransporterAmount is not None else calculated, 2)
    allocations, total_weight = _allocations([
        {"_id": job_id, "farmerId": item["farmerId"], "quantity": item["weightKg"], "orderNumber": ", ".join(item.get("references") or [])}
        for item in row.get("farmerAllocations", []) for job_id in (item.get("collectionJobIds") or [])[:1]
    ], actual_cost) if False else (None, None)
    farmer_allocations = row.get("farmerAllocations") or []
    allocated = 0.0
    for index, item in enumerate(farmer_allocations):
        share = round(actual_cost - allocated, 2) if index == len(farmer_allocations) - 1 else round(actual_cost * float(item.get("weightKg") or 0) / float(row.get("totalWeightKg") or 1), 2)
        item["shareAmount"] = share
        item["deductionStatus"] = "pending_admin_reconciliation"
        allocated += share
    now = datetime.utcnow()
    await trips.update_one({"_id": row["_id"], "actualCost": None}, {"$set": {
        "actualKm": payload.actualKm, "actualFuelAdjustment": payload.actualFuelAdjustment,
        "calculatedActualCost": calculated, "actualCost": actual_cost,
        "actualTransporterAmount": actual_cost, "farmerAllocations": farmer_allocations,
        "handoverReference": payload.handoverReference, "completionNote": payload.note,
        "completedAt": now, "status": "pending_admin_reconciliation", "updatedAt": now,
        "varianceAmount": round(actual_cost - float(row.get("estimatedCost") or 0), 2),
        "recoveryShortfall": 0.0,
    }})
    return {"success": True, "data": {"tripId": trip_id, "estimatedCost": row.get("estimatedCost"), "calculatedActualCost": calculated, "actualCost": actual_cost, "varianceAmount": round(actual_cost - float(row.get("estimatedCost") or 0), 2), "farmerAllocations": farmer_allocations}, "message": "Actual trip details submitted for Admin reconciliation"}


@router.get("/admin/finance/collection-trips")
async def admin_collection_trips(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    rows = await MongoDB.get_collection("farm_collection_trips").find({"deletedAt": None}).sort("createdAt", -1).to_list(length=500)
    return {"success": True, "data": {"trips": [_safe(row) for row in rows]}}


@router.get("/admin/finance/collection-trip-rates")
async def admin_collection_trip_rates(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    rows = await MongoDB.get_collection("collection_vehicle_rates").find({"deletedAt": None}).sort("vehicleType", 1).to_list(length=20)
    return {"success": True, "data": {"rates": [_safe(row) for row in rows]}}


@router.put("/admin/finance/collection-trip-rates")
async def save_admin_collection_trip_rate(payload: VehicleRateInput, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    now = datetime.utcnow()
    rates = MongoDB.get_collection("collection_vehicle_rates")
    result = await rates.find_one_and_update(
        {"vehicleType": payload.vehicleType},
        {"$set": {**payload.model_dump(), "updatedAt": now, "updatedBy": ObjectId(str(current_user["_id"])), "deletedAt": None}, "$setOnInsert": {"createdAt": now}},
        upsert=True, return_document=True,
    )
    return {"success": True, "data": _safe(result), "message": "Farm collection vehicle tariff saved"}


@router.put("/admin/finance/collection-trips/{trip_id}/approve")
async def admin_approve_collection_trip(trip_id: str, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    trips = MongoDB.get_collection("farm_collection_trips")
    row = await trips.find_one({"_id": _oid(trip_id, "trip id"), "deletedAt": None})
    if not row:
        raise HTTPException(status_code=404, detail="Collection trip not found")
    if row.get("status") != "pending_admin_approval":
        raise HTTPException(status_code=409, detail="Only a trip awaiting initial approval can be approved")
    now = datetime.utcnow()
    await trips.update_one({"_id": row["_id"], "status": "pending_admin_approval"}, {"$set": {"adminApprovalStatus": "approved", "approvedBy": ObjectId(str(current_user["_id"])), "approvedAt": now, "status": "approved", "updatedAt": now}})
    return {"success": True, "data": {"id": trip_id, "status": "approved"}, "message": "Estimated farm collection route and transporter amount approved"}


@router.put("/admin/finance/collection-trips/{trip_id}/reconcile")
async def admin_reconcile_collection_trip(trip_id: str, payload: ReconcileTripInput, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    trips = MongoDB.get_collection("farm_collection_trips")
    row = await trips.find_one({"_id": _oid(trip_id, "trip id"), "status": "pending_admin_reconciliation", "deletedAt": None})
    if not row:
        raise HTTPException(status_code=404, detail="Completed trip awaiting reconciliation not found")
    now = datetime.utcnow()
    allocations = row.get("farmerAllocations") or []
    cost = round(float(row.get("actualCost") or 0), 2)
    supplied = {item.farmerId: round(float(item.recoveryAmount), 2) for item in payload.farmerRecoveries}
    known_farmer_ids = {str(item.get("farmerId")) for item in allocations}
    if supplied and set(supplied) != known_farmer_ids:
        raise HTTPException(status_code=422, detail="Provide one recovery amount for every farmer in this trip")
    expected = 0.0
    for item in allocations:
        farmer_id = str(item.get("farmerId") or "")
        share = round(float(item.get("shareAmount") or 0), 2)
        recovery = supplied.get(farmer_id, share)
        if recovery < 0 or recovery > share:
            raise HTTPException(status_code=422, detail=f"Recovery for farmer {farmer_id} cannot exceed their allocated share of ₹{share:.2f}")
        item["approvedRecoveryAmount"] = recovery
        item["recoveredAmount"] = 0.0
        item["remainingRecovery"] = recovery
        item["recoveryStatus"] = "pending" if recovery > 0 else "waived"
        expected += recovery
    expected = round(expected, 2)
    shortfall = round(max(cost - expected, 0), 2)
    await trips.update_one({"_id": row["_id"], "status": "pending_admin_reconciliation"}, {"$set": {
        "status": "reconciled", "adminReconciliationStatus": "approved",
        "adminReconciledBy": ObjectId(str(current_user["_id"])), "adminReconciledAt": now,
        "farmerAllocations": allocations, "farmerRecoveryExpected": expected,
        "farmerRecoveryCollected": 0.0, "recoveryOutstanding": expected,
        "recoveryShortfall": shortfall, "shortfallWarning": shortfall > 0,
        "recoveryNote": payload.note, "updatedAt": now,
    }})
    return {"success": True, "data": {"id": trip_id, "status": "reconciled", "actualCost": cost, "farmerRecoveryExpected": expected, "recoveryOutstanding": expected, "recoveryShortfall": shortfall, "shortfallWarning": shortfall > 0, "farmerAllocations": allocations}, "message": "Actual trip cost reconciled with farmer recovery plan"}


@router.post("/admin/finance/collection-trips/{trip_id}/recoveries")
async def admin_record_collection_trip_recovery(trip_id: str, payload: RecordRecoveryInput, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    trips = MongoDB.get_collection("farm_collection_trips")
    row = await trips.find_one({"_id": _oid(trip_id, "trip id"), "status": "reconciled", "deletedAt": None})
    if not row:
        raise HTTPException(status_code=404, detail="Reconciled collection trip not found")
    allocations = row.get("farmerAllocations") or []
    target = next((item for item in allocations if str(item.get("farmerId")) == payload.farmerId), None)
    if not target:
        raise HTTPException(status_code=404, detail="Farmer is not part of this collection trip")
    remaining = round(float(target.get("remainingRecovery") or 0), 2)
    if payload.amount > remaining:
        raise HTTPException(status_code=422, detail=f"Recovery exceeds the remaining farmer amount of ₹{remaining:.2f}")
    now = datetime.utcnow()
    target["recoveredAmount"] = round(float(target.get("recoveredAmount") or 0) + payload.amount, 2)
    target["remainingRecovery"] = round(remaining - payload.amount, 2)
    target["recoveryStatus"] = "recovered" if target["remainingRecovery"] == 0 else "partially_recovered"
    total_recovered = round(sum(float(item.get("recoveredAmount") or 0) for item in allocations), 2)
    total_expected = round(float(row.get("farmerRecoveryExpected") or 0), 2)
    await trips.update_one({"_id": row["_id"], "status": "reconciled"}, {"$set": {
        "farmerAllocations": allocations, "farmerRecoveryCollected": total_recovered,
        "recoveryOutstanding": round(max(total_expected - total_recovered, 0), 2),
        "lastRecoveryReference": payload.reference.strip(), "lastRecoveryNote": payload.note,
        "lastRecoveryRecordedBy": ObjectId(str(current_user["_id"])), "lastRecoveryRecordedAt": now,
        "updatedAt": now,
    }, "$push": {"recoveryEntries": {
        "farmerId": payload.farmerId, "amount": payload.amount, "reference": payload.reference.strip(),
        "note": payload.note, "recordedBy": ObjectId(str(current_user["_id"])), "createdAt": now,
    }}})
    return {"success": True, "data": {"tripId": trip_id, "farmerId": payload.farmerId, "recoveredAmount": target["recoveredAmount"], "remainingRecovery": target["remainingRecovery"], "tripRecoveryCollected": total_recovered, "tripRecoveryOutstanding": round(max(total_expected-total_recovered,0),2)}, "message": "Farmer collection transport recovery recorded. This records a payment already collected; it does not debit a wallet automatically."}


@router.get("/hub/me/finance/collection-trips")
async def hub_collection_trips(current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse" or current_user.get("facilityType") != "local_hub":
        raise HTTPException(status_code=403, detail="Local Hub access required")
    hub_id = current_user.get("facilityId") or current_user.get("warehouseId")
    if not ObjectId.is_valid(str(hub_id or "")):
        raise HTTPException(status_code=403, detail="Local Hub assignment is missing")
    rows = await MongoDB.get_collection("farm_collection_trips").find({"paymentStatus": "unpaid", "status": "reconciled", "deletedAt": None}).sort("createdAt", -1).to_list(length=300)
    return {"success": True, "data": {"trips": [_safe(row) for row in rows]}}


@router.post("/hub/me/finance/collection-trips/{trip_id}/pay")
async def hub_pay_collection_trip(trip_id: str, payload: HubTripPaymentInput, current_user: dict = Depends(get_current_user)):
    if current_user.get("role") != "warehouse" or current_user.get("facilityType") != "local_hub":
        raise HTTPException(status_code=403, detail="Local Hub access required")
    hub_id = current_user.get("facilityId") or current_user.get("warehouseId")
    trips = MongoDB.get_collection("farm_collection_trips")
    row = await trips.find_one({"_id": _oid(trip_id, "trip id"), "status": "reconciled", "paymentStatus": "unpaid", "deletedAt": None})
    if not row:
        raise HTTPException(status_code=404, detail="Only reconciled, unpaid collection trips can be paid")
    now = datetime.utcnow()
    changed = await trips.update_one({"_id": row["_id"], "paymentStatus": "unpaid"}, {"$set": {
        "paymentStatus": "paid", "paidByHubId": ObjectId(str(hub_id)), "paidBy": ObjectId(str(current_user["_id"])),
        "paidAt": now, "paymentMethod": payload.paymentMethod, "paymentReference": payload.paymentReference.strip(),
        "paymentNote": payload.note, "updatedAt": now,
    }})
    if not changed.modified_count:
        raise HTTPException(status_code=409, detail="This trip has already been paid")
    from app.services.ledger_service import ledger_service
    await ledger_service.record(
        amount=round(float(row.get("actualCost") or 0), 2), direction="debit",
        entry_type="farm_collection_trip_transporter_payout",
        reference=f"farm_collection_trip:{trip_id}",
        metadata={"warehouseId": str(row.get("warehouseId") or ""), "hubId": str(hub_id), "tripId": trip_id, "paymentReference": payload.paymentReference.strip()},
    )
    return {"success": True, "data": {"id": trip_id, "paymentStatus": "paid"}, "message": "Transporter trip payment recorded by Local Hub. Bank/UPI transfer itself must be completed outside AgriConnect."}
