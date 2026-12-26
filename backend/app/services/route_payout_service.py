"""Verified route/trip payout calculation and idempotent persistence."""
from datetime import datetime
from typing import Any, Dict
from bson import ObjectId
from pymongo.errors import DuplicateKeyError
import math
from app.repositories.base_repository import BaseRepository
from app.services.financial_rules_service import calculate_route_payout

route_payout_repository = BaseRepository("route_payouts")


class RoutePayoutError(ValueError):
    pass


class RoutePayoutService:
    @staticmethod
    async def create_verified_payout(payload: Dict[str, Any], admin_id: str) -> Dict[str, Any]:
        route_id = str(payload.get("routeId") or "").strip()
        trip_id = str(payload.get("tripId") or "").strip()
        provider_id = str(payload.get("providerId") or "").strip()
        provider_type = str(payload.get("providerType") or "").strip().lower()
        if not route_id or not trip_id or not provider_id:
            raise RoutePayoutError("Route ID, trip ID and provider ID are required.")
        if provider_type not in ("delivery", "transport"):
            raise RoutePayoutError("Provider type must be delivery or transport.")
        if not ObjectId.is_valid(provider_id):
            raise RoutePayoutError("Provider ID is invalid.")
        gps = payload.get("gps") or {}
        points = gps.get("points")
        if not isinstance(points, list) or len(points) < 2:
            raise RoutePayoutError("At least two timestamped GPS track points are required to verify a completed route.")
        def haversine_km(a: Dict[str, Any], b: Dict[str, Any]) -> float:
            lat1, lon1 = math.radians(float(a["lat"])), math.radians(float(a["lng"]))
            lat2, lon2 = math.radians(float(b["lat"])), math.radians(float(b["lng"]))
            dlat, dlon = lat2 - lat1, lon2 - lon1
            h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
            return 6371.0088 * 2 * math.asin(math.sqrt(min(1.0, h)))
        actual_km = 0.0
        for point in points:
            if not isinstance(point, dict) or point.get("lat") is None or point.get("lng") is None:
                raise RoutePayoutError("Every GPS track point must contain latitude and longitude.")
            lat, lng = float(point["lat"]), float(point["lng"])
            if not (-90 <= lat <= 90 and -180 <= lng <= 180):
                raise RoutePayoutError("GPS coordinates are outside valid ranges.")
        for previous, current in zip(points, points[1:]):
            actual_km += haversine_km(previous, current)
        start, completed = points[0], points[-1]
        approved_km = float(payload.get("approvedDistanceKm") or 0)
        if approved_km <= 0 or actual_km <= 0:
            raise RoutePayoutError("Approved and GPS-recorded route distances must be greater than zero.")
        if actual_km > approved_km * 2.5 and not payload.get("detourApproved"):
            raise RoutePayoutError("GPS track is implausibly longer than the approved route; admin review is required.")
        if abs(actual_km - approved_km) / approved_km > 0.15 and not payload.get("detourApproved"):
            raise RoutePayoutError("GPS distance differs from the approved route by more than 15%; admin detour approval is required.")
        rules_doc = await BaseRepository("platform_settings").find_one({"_id": "platform"})
        fees = ((rules_doc or {}).get("data") or {}).get("fees") or {}
        fuel_type = str(payload.get("fuelType") or "petrol").lower()
        vehicle_type = str(payload.get("vehicleType") or "bike").lower()
        mileage_defaults = {
            "bike": fees.get("bikeMileageKmPerUnit", 40),
            "car": fees.get("carMileageKmPerUnit", 15),
            "van": fees.get("vanMileageKmPerUnit", 10),
            "truck": fees.get("truckMileageKmPerUnit", 5),
        }
        fuel_defaults = {
            "petrol": fees.get("petrolPricePerLitre", 100),
            "diesel": fees.get("dieselPricePerLitre", 92),
            "electric": fees.get("evPricePerKwh", 8),
        }
        mileage = float(payload.get("vehicleMileage") or mileage_defaults.get(vehicle_type) or 0)
        fuel_price = float(payload.get("fuelPrice") or fuel_defaults.get(fuel_type) or 0)
        default_base = fees.get(
            "transportBaseRouteAmount" if provider_type == "transport" else "deliveryBaseRouteAmount",
            300 if provider_type == "transport" else 100,
        )
        base_route_amount = float(payload.get("baseRouteAmount") if payload.get("baseRouteAmount") is not None else default_base)
        if mileage <= 0 or fuel_price <= 0:
            raise RoutePayoutError("Admin must configure valid vehicle mileage and fuel price for this vehicle/fuel type.")
        # A unique compound index closes the race between simultaneous retries.
        await route_payout_repository.collection.create_index(
            [("routeId", 1), ("tripId", 1)], unique=True,
            name="uniq_route_payout_route_trip",
        )
        existing = await route_payout_repository.find_one({
            "routeId": route_id, "tripId": trip_id, "deletedAt": None
        })
        if existing:
            return existing
        slabs = payload.get("weightSlabs") or fees.get("weightHandlingSlabs") or []
        weight_kg = float(payload.get("weightKg") or 0)
        payout = calculate_route_payout(
            base_route_amount=base_route_amount,
            approved_distance_km=approved_km,
            vehicle_mileage=mileage,
            fuel_price=fuel_price,
            weight_kg=weight_kg,
            weight_slabs=slabs,
            handling_adjustment=float(payload.get("approvedHandlingAdjustment") or 0),
        )
        provider_user_id = str(payload.get("providerUserId") or "").strip() or None
        if provider_type == "delivery":
            partner_profile = await BaseRepository("delivery_profiles").get_by_id(provider_id)
            if not partner_profile:
                raise RoutePayoutError("Delivery partner profile was not found.")
            provider_user_id = str(partner_profile.get("userId") or provider_user_id or "")
            if not provider_user_id or not ObjectId.is_valid(provider_user_id):
                raise RoutePayoutError("Delivery partner login account could not be resolved.")
        elif provider_type == "transport" and (not provider_user_id or not ObjectId.is_valid(provider_user_id)):
            raise RoutePayoutError("Transport payout requires the provider's verified login user ID.")

        doc = {
            "routeId": route_id,
            "providerUserId": ObjectId(provider_user_id) if provider_user_id else None,
            "tripId": trip_id,
            "providerId": ObjectId(provider_id),
            "providerType": provider_type,
            "vehicleRegistration": str(payload.get("vehicleRegistration") or "").strip(),
            "fuelType": fuel_type,
            "vehicleType": vehicle_type,
            "approvedDistanceKm": approved_km,
            "actualGpsDistanceKm": round(actual_km, 3),
            "vehicleMileage": mileage,
            "fuelPrice": fuel_price,
            "weightKg": weight_kg,
            "weightSlabsSnapshot": slabs,
            "gps": gps,
            "detourApproved": bool(payload.get("detourApproved")),
            "returnJourneyApproved": bool(payload.get("returnJourneyApproved")),
            **payout,
            "status": "approved",
            "approvedBy": ObjectId(admin_id),
            "approvedAt": datetime.utcnow(),
            "createdAt": datetime.utcnow(),
            "updatedAt": datetime.utcnow(),
        }
        try:
            payout_id = await route_payout_repository.create(doc)
        except DuplicateKeyError:
            existing = await route_payout_repository.find_one({
                "routeId": route_id, "tripId": trip_id, "deletedAt": None
            })
            if existing:
                return existing
            raise RoutePayoutError("This route/trip payout has already been recorded.")
        if not payout_id:
            raise RoutePayoutError("Could not save route payout.")
        doc["_id"] = ObjectId(payout_id)
        from app.services.ledger_service import ledger_service
        await ledger_service.record(
            amount=payout["totalPayout"],
            direction="credit",
            entry_type="route_payout",
            user_id=provider_user_id,
            reference=f"route_payout:{route_id}:{trip_id}",
            metadata={
                "routePayoutId": payout_id,
                "providerType": provider_type,
                "baseRoute": payout["baseRoute"],
                "fuelReimbursement": payout["fuelReimbursement"],
                "weightHandling": payout["weightHandling"],
            },
        )
        # Keep the role wallet and the immutable ledger in sync. The route/trip
        # unique reference prevents duplicate wallet credits on a retried request.
        if provider_user_id:
            from app.repositories.wallet_repository import wallet_repository, wallet_transaction_repository
            wallet = await wallet_repository.get_by_user_id(provider_user_id)
            if not wallet:
                wallet_id = await wallet_repository.create_wallet({"userId": ObjectId(provider_user_id)})
                wallet = await wallet_repository.get_by_id(wallet_id) if wallet_id else None
            if wallet:
                already_credited = await wallet_transaction_repository.find_one({
                    "referenceType": "route_payout",
                    "referenceId": f"{route_id}:{trip_id}",
                    "userId": ObjectId(provider_user_id),
                })
                if not already_credited:
                    await wallet_repository.update_balance(str(wallet["_id"]), payout["totalPayout"], "credit")
                    wallet_after = await wallet_repository.get_by_id(str(wallet["_id"]))
                    await wallet_transaction_repository.create_transaction({
                        "walletId": wallet["_id"],
                        "userId": wallet["userId"],
                        "amount": payout["totalPayout"],
                        "type": "credit",
                        "description": f"Verified route payout {route_id}",
                        "referenceId": f"{route_id}:{trip_id}",
                        "referenceType": "route_payout",
                        "balanceAfter": float(wallet_after.get("balance", 0)) if wallet_after else 0,
                    })
        return doc
