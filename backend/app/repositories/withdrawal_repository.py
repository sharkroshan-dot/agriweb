from typing import Optional, Dict, Any, List
from bson import ObjectId
from datetime import datetime
from app.repositories.base_repository import BaseRepository
import logging

logger = logging.getLogger(__name__)


class WithdrawalRepository(BaseRepository):
    """Withdrawal request repository."""

    def __init__(self):
        super().__init__("withdrawals")

    async def get_by_id(self, withdrawal_id: str) -> Optional[Dict[str, Any]]:
        """Get a withdrawal by ID."""
        try:
            return await self.find_one({"_id": ObjectId(withdrawal_id), "deletedAt": None})
        except Exception as e:
            logger.error(f"Error getting withdrawal: {str(e)}")
            return None

    async def get_by_user_id(
        self,
        user_id: str,
        skip: int = 0,
        limit: int = 100
    ) -> List[Dict[str, Any]]:
        """Get withdrawals by user ID."""
        try:
            return await self.find_many(
                {
                    "userId": ObjectId(user_id),
                    "deletedAt": None
                },
                skip=skip,
                limit=limit,
                sort=[("createdAt", -1)]
            )
        except Exception as e:
            logger.error(f"Error getting withdrawals: {str(e)}")
            return []

    async def get_pending_total(self, user_id: str) -> float:
        """Sum of withdrawals that are not failed or cancelled."""
        try:
            pipeline = [
                {
                    "$match": {
                        "userId": ObjectId(user_id),
                        "deletedAt": None,
                        "status": {"$in": ["pending", "pending_admin_review", "approved", "processing", "completed"]}
                    }
                },
                {"$group": {"_id": None, "total": {"$sum": "$amount"}}}
            ]
            result = await self.aggregate(pipeline)
            return float(result[0]["total"]) if result else 0.0
        except Exception as e:
            logger.error(f"Error summing withdrawals: {str(e)}")
            return 0.0

    async def get_by_razorpay_payout_id(self, payout_id: str) -> Optional[Dict[str, Any]]:
        """Get a withdrawal by its Razorpay payout id."""
        try:
            return await self.find_one({
                "razorpayPayoutId": payout_id,
                "deletedAt": None
            })
        except Exception as e:
            logger.error(f"Error getting withdrawal by payout id: {str(e)}")
            return None

    async def update_status(
        self,
        withdrawal_id: str,
        status: str,
        extra: Optional[Dict[str, Any]] = None,
        expected_status: Optional[str] = None,
    ) -> bool:
        """Update a withdrawal, optionally requiring an atomic current-status match.

        Supplying expected_status turns this into compare-and-set. This is
        required for money-moving transitions so concurrent Admin requests or
        duplicate provider callbacks cannot both claim the same withdrawal.
        """
        try:
            obj_id = ObjectId(withdrawal_id)
            query: Dict[str, Any] = {"_id": obj_id, "deletedAt": None}
            if expected_status is not None:
                query["status"] = expected_status
            data: Dict[str, Any] = {
                "status": status,
                "updatedAt": datetime.utcnow(),
            }
            if extra:
                data.update(extra)
            result = await self.collection.update_one(query, {"$set": data})
            return result.modified_count == 1
        except Exception as e:
            logger.error("Error updating withdrawal status: %s", e)
            return False


withdrawal_repository = WithdrawalRepository()
