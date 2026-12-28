from typing import Optional, Dict, Any, List
from bson import ObjectId
from datetime import datetime
from app.repositories.base_repository import BaseRepository
from app.schemas.payment import WalletTransactionStatus
import logging

logger = logging.getLogger(__name__)

class WalletRepository(BaseRepository):
    """Wallet repository."""
    
    def __init__(self):
        super().__init__("wallets")
    
    async def create_wallet(self, wallet_data: Dict[str, Any]) -> Optional[str]:
        """Create a wallet."""
        wallet_data["createdAt"] = datetime.utcnow()
        wallet_data["updatedAt"] = datetime.utcnow()
        wallet_data["balance"] = 0
        wallet_data["isActive"] = True
        return await self.create(wallet_data)
    
    async def get_by_user_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        """Get wallet by user ID."""
        try:
            return await self.find_one({
                "userId": ObjectId(user_id),
                "deletedAt": None
            })
        except Exception as e:
            logger.error(f"Error getting wallet: {str(e)}")
            return None
    
    async def get_by_id(self, wallet_id: str) -> Optional[Dict[str, Any]]:
        """Get wallet by ID."""
        try:
            obj_id = ObjectId(wallet_id)
            return await self.find_one({"_id": obj_id, "deletedAt": None})
        except Exception as e:
            logger.error(f"Error getting wallet: {str(e)}")
            return None
    
    async def credit_withdrawal_reversal_once(
        self,
        wallet_id: str,
        amount: float,
        withdrawal_id: str,
    ) -> bool:
        """Credit a rejected/failed withdrawal at most once per wallet.

        The marker and balance increment are committed in one MongoDB document
        update, so a retried Admin action or payout webhook cannot refund twice.
        """
        try:
            obj_id = ObjectId(wallet_id)
            withdrawal_oid = ObjectId(withdrawal_id)
            if amount <= 0:
                return False
            result = await self.collection.update_one(
                {
                    "_id": obj_id,
                    "deletedAt": None,
                    "isActive": True,
                    "withdrawalReversals": {"$ne": withdrawal_oid},
                },
                {
                    "$inc": {"balance": amount},
                    "$addToSet": {"withdrawalReversals": withdrawal_oid},
                    "$set": {"updatedAt": datetime.utcnow()},
                },
            )
            if result.modified_count == 1:
                return True
            # An existing marker means this exact reversal was already applied.
            wallet = await self.find_one({
                "_id": obj_id,
                "withdrawalReversals": withdrawal_oid,
                "deletedAt": None,
            })
            return wallet is not None
        except Exception as e:
            logger.error("Error applying one-time withdrawal reversal: %s", e)
            return False

    async def update_balance(
        self,
        wallet_id: str,
        amount: float,
        transaction_type: str
    ) -> bool:
        """Atomically update wallet balance."""
        try:
            obj_id = ObjectId(wallet_id)
            if amount <= 0:
                return False

            if transaction_type == "credit":
                result = await self.collection.update_one(
                    {"_id": obj_id, "deletedAt": None, "isActive": True},
                    {
                        "$inc": {"balance": amount},
                        "$set": {"updatedAt": datetime.utcnow()}
                    }
                )
                return result.modified_count > 0

            if transaction_type == "debit":
                # The balance predicate is part of the atomic MongoDB update.
                # This prevents two concurrent debits from spending the same
                # wallet funds.
                result = await self.collection.update_one(
                    {
                        "_id": obj_id,
                        "deletedAt": None,
                        "isActive": True,
                        "balance": {"$gte": amount},
                    },
                    {
                        "$inc": {"balance": -amount},
                        "$set": {"updatedAt": datetime.utcnow()}
                    }
                )
                return result.modified_count > 0

            return False
        except Exception as e:
            logger.error(f"Error updating balance: {str(e)}")
            return False

class WalletTransactionRepository(BaseRepository):
    """Wallet transaction repository."""
    
    def __init__(self):
        super().__init__("wallet_transactions")
    
    async def create_transaction(self, transaction_data: Dict[str, Any]) -> Optional[str]:
        """Create a wallet transaction idempotently for business references."""
        transaction_data["createdAt"] = datetime.utcnow()
        transaction_data["status"] = WalletTransactionStatus.COMPLETED
        reference_id = transaction_data.get("referenceId")
        reference_type = transaction_data.get("referenceType")
        transaction_type = transaction_data.get("type")
        if reference_id is not None and reference_type and transaction_type:
            query = {
                "referenceId": reference_id,
                "referenceType": reference_type,
                "type": transaction_type,
                "deletedAt": None,
            }
            existing = await self.find_one(query)
            if existing:
                return str(existing["_id"])
            try:
                return await self.create(transaction_data)
            except Exception as e:
                # A concurrent request may have won the unique-index race.
                existing = await self.find_one(query)
                if existing:
                    return str(existing["_id"])
                logger.error("Unable to persist wallet transaction: %s", e)
                return None
        return await self.create(transaction_data)
    
    async def get_by_wallet_id(
        self,
        wallet_id: str,
        skip: int = 0,
        limit: int = 50
    ) -> List[Dict[str, Any]]:
        """Get transactions by wallet ID."""
        try:
            return await self.find_many(
                {
                    "walletId": ObjectId(wallet_id),
                    "deletedAt": None
                },
                skip=skip,
                limit=limit,
                sort=[("createdAt", -1)]
            )
        except Exception as e:
            logger.error(f"Error getting transactions: {str(e)}")
            return []
    
    async def get_by_reference_id(
        self,
        reference_id: str,
        reference_type: str = "payment"
    ) -> Optional[Dict[str, Any]]:
        try:
            return await self.find_one({
                "referenceId": ObjectId(reference_id),
                "referenceType": reference_type,
                "type": "credit",
                "deletedAt": None,
            })
        except Exception as e:
            logger.error(f"Error getting wallet transaction by reference: {str(e)}")
            return None

    async def get_by_user_id(
        self,
        user_id: str,
        skip: int = 0,
        limit: int = 50
    ) -> List[Dict[str, Any]]:
        """Get transactions by user ID."""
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
            logger.error(f"Error getting transactions: {str(e)}")
            return []

# Initialize repositories
wallet_repository = WalletRepository()
wallet_transaction_repository = WalletTransactionRepository()
