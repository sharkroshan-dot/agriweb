from pydantic import BaseModel, Field, model_validator
from typing import Optional, List, Dict, Any
from datetime import datetime
from enum import Enum


class StorageType(str, Enum):
    AMBIENT = "ambient"
    CHILLED = "chilled"
    FROZEN = "frozen"
    CONTROLLED = "controlled_atmosphere"


class StockStatus(str, Enum):
    IN_STOCK = "in_stock"
    LOW_STOCK = "low_stock"
    OUT_OF_STOCK = "out_of_stock"
    EXPIRED = "expired"
    RESERVED = "reserved"
    DAMAGED = "damaged"
    QUARANTINED = "quarantined"
    TRANSFERRED = "transferred"


class IncomingStatus(str, Enum):
    SCHEDULED = "scheduled"
    IN_TRANSIT = "in_transit"
    RECEIVED = "received"
    QUALITY_CHECK = "quality_check"
    STORED = "stored"
    REJECTED = "rejected"


class OutgoingStatus(str, Enum):
    PENDING = "pending"
    PACKED = "packed"
    DISPATCHED = "dispatched"


class WarehouseBase(BaseModel):
    name: str
    location: Dict[str, Any]
    address: Dict[str, str]
    totalCapacity: float = Field(ge=0)
    coldStorageCapacity: Optional[float] = Field(0, ge=0)
    # General logistics/service coverage; independent from farm collection coverage.
    serviceAreas: List[str] = Field(default_factory=list)
    # Explicit districts whose farm pickup jobs appear in this warehouse's Farm Collection queue.
    farmCollectionDistricts: List[str] = Field(default_factory=list)
    supportedStorageTypes: List[str] = Field(default_factory=list)
    managerId: Optional[str] = None
    isActive: bool = True


class WarehouseCreate(WarehouseBase):
    pass


class WarehouseUpdate(BaseModel):
    name: Optional[str] = None
    location: Optional[Dict[str, Any]] = None
    address: Optional[Dict[str, str]] = None
    totalCapacity: Optional[float] = Field(None, ge=0)
    coldStorageCapacity: Optional[float] = Field(None, ge=0)
    serviceAreas: Optional[List[str]] = None
    farmCollectionDistricts: Optional[List[str]] = None
    supportedStorageTypes: Optional[List[str]] = None
    managerId: Optional[str] = None
    isActive: Optional[bool] = None


class WarehouseResponse(WarehouseBase):
    id: str
    usedCapacity: float = 0
    coldStorageUsed: float = 0
    serviceAreas: List[str] = Field(default_factory=list)
    supportedStorageTypes: List[str] = Field(default_factory=list)
    createdAt: datetime
    updatedAt: datetime

    @model_validator(mode="before")
    @classmethod
    def normalize_mongo_document(cls, value):
        if isinstance(value, dict):
            value = dict(value)
            if "id" not in value and "_id" in value:
                value["id"] = str(value["_id"])
            elif value.get("id") is not None:
                value["id"] = str(value["id"])

            if value.get("managerId") is not None:
                value["managerId"] = str(value["managerId"])
        return value

    class Config:
        from_attributes = True


class WarehouseStockBase(BaseModel):
    warehouseId: str
    productId: str
    variantId: Optional[str] = None
    quantity: int = Field(ge=0)
    reservedQuantity: int = Field(0, ge=0)
    minThreshold: int = Field(10, ge=0)
    maxThreshold: Optional[int] = Field(None, ge=0)
    locationInWarehouse: Optional[str] = None
    batchNumber: Optional[str] = None
    expiryDate: Optional[datetime] = None
    storageType: StorageType = StorageType.AMBIENT


class WarehouseStockCreate(WarehouseStockBase):
    pass


class WarehouseStockUpdate(BaseModel):
    quantity: Optional[int] = Field(None, ge=0)
    reservedQuantity: Optional[int] = Field(None, ge=0)
    minThreshold: Optional[int] = Field(None, ge=0)
    maxThreshold: Optional[int] = Field(None, ge=0)
    locationInWarehouse: Optional[str] = None
    batchNumber: Optional[str] = None
    expiryDate: Optional[datetime] = None
    storageType: Optional[StorageType] = None
    status: Optional[StockStatus] = None


class WarehouseStockResponse(WarehouseStockBase):
    id: str
    status: StockStatus
    lastRestocked: Optional[datetime]
    updatedAt: datetime

    class Config:
        from_attributes = True


class IncomingStockBase(BaseModel):
    warehouseId: str
    productId: str
    variantId: Optional[str] = None
    farmerId: str
    orderId: Optional[str] = None
    quantity: int = Field(ge=1)
    expectedDate: datetime
    batchNumber: Optional[str] = None
    qualityGrade: Optional[str] = None
    storageType: StorageType = StorageType.AMBIENT


class IncomingStockCreate(IncomingStockBase):
    pass


class IncomingStockUpdate(BaseModel):
    status: Optional[IncomingStatus] = None
    receivedDate: Optional[datetime] = None
    qualityCheck: Optional[str] = None
    qualityNotes: Optional[str] = None
    storageLocation: Optional[str] = None


class IncomingStockResponse(IncomingStockBase):
    id: str
    status: IncomingStatus
    receivedDate: Optional[datetime] = None
    qualityCheck: str = "pending"
    qualityNotes: Optional[str] = None
    storageLocation: Optional[str] = None
    createdAt: datetime
    updatedAt: datetime

    class Config:
        from_attributes = True


class OutgoingStockBase(BaseModel):
    warehouseId: str
    productId: str
    variantId: Optional[str] = None
    orderId: str
    quantity: int = Field(ge=1)
    batchNumber: Optional[str] = None


class OutgoingStockCreate(OutgoingStockBase):
    pass


class OutgoingStockUpdate(BaseModel):
    status: Optional[OutgoingStatus] = None
    dispatchDate: Optional[datetime] = None
    deliveryPartnerId: Optional[str] = None
    notes: Optional[str] = None


class OutgoingStockResponse(OutgoingStockBase):
    id: str
    status: OutgoingStatus
    dispatchDate: Optional[datetime] = None
    deliveryPartnerId: Optional[str] = None
    notes: Optional[str] = None
    createdAt: datetime
    updatedAt: datetime

    class Config:
        from_attributes = True


class ColdStorageBase(BaseModel):
    # The warehouse is always assigned by the authenticated warehouse API.
    warehouseId: Optional[str] = None
    # IDs are optional because staff can manually register a product when its
    # source records are not immediately available. Source labels remain required
    # on the UI for clear physical identification.
    productId: Optional[str] = None
    variantId: Optional[str] = None
    quantity: float = Field(gt=0)
    temperature: Optional[float] = None
    humidity: Optional[float] = Field(None, ge=0, le=100)
    storageType: str = "chilled"
    optimalTemperature: Optional[float] = None
    optimalHumidity: Optional[float] = Field(None, ge=0, le=100)
    productName: Optional[str] = None
    variantName: Optional[str] = None
    farmerId: Optional[str] = None
    farmerName: Optional[str] = None
    orderId: Optional[str] = None
    orderItemId: Optional[str] = None
    lotNumber: Optional[str] = None
    unit: str = "kg"
    condition: str = "losing_freshness"
    conditionNotes: Optional[str] = None
    chamber: Optional[str] = None
    storageLocation: Optional[str] = None
    reviewDate: Optional[datetime] = None
    expectedExpiry: Optional[datetime] = None
    status: str = "in_storage"
    inspectionStatus: str = "pending"
    inspectionNotes: Optional[str] = None
    lastInspectionAt: Optional[datetime] = None
    releasedQuantity: float = 0
    disposedQuantity: float = 0
    releaseDestination: Optional[str] = None


class ColdStorageCreate(ColdStorageBase):
    productName: str = Field(min_length=2, max_length=120)
    farmerName: str = Field(min_length=2, max_length=120)
    # Use the actual order number, or a unique MANUAL-... reference when
    # the goods were not received against a customer/farmer order.
    orderId: str = Field(min_length=4, max_length=120)


class ColdStorageUpdate(BaseModel):
    productName: Optional[str] = None
    variantName: Optional[str] = None
    productId: Optional[str] = None
    variantId: Optional[str] = None
    farmerName: Optional[str] = None
    farmerId: Optional[str] = None
    orderId: Optional[str] = None
    orderItemId: Optional[str] = None
    lotNumber: Optional[str] = None
    unit: Optional[str] = None
    condition: Optional[str] = None
    conditionNotes: Optional[str] = None
    storageType: Optional[str] = None
    chamber: Optional[str] = None
    storageLocation: Optional[str] = None
    temperature: Optional[float] = None
    humidity: Optional[float] = Field(None, ge=0, le=100)
    optimalTemperature: Optional[float] = None
    optimalHumidity: Optional[float] = Field(None, ge=0, le=100)
    reviewDate: Optional[datetime] = None
    expectedExpiry: Optional[datetime] = None
    inspectionStatus: Optional[str] = None
    inspectionNotes: Optional[str] = None


class ColdStorageQuantityAction(BaseModel):
    quantity: float = Field(gt=0)
    notes: Optional[str] = None
    destination: Optional[str] = None


class ColdStorageResponse(ColdStorageBase):
    id: str
    storageCode: Optional[str] = None
    addedDate: Optional[datetime] = None
    expectedRemoval: Optional[datetime] = None
    createdAt: Optional[datetime] = None
    updatedAt: Optional[datetime] = None

    class Config:
        from_attributes = True


class WarehouseTransferBase(BaseModel):
    fromWarehouseId: str
    toWarehouseId: str
    productId: str
    variantId: Optional[str] = None
    quantity: int = Field(ge=1)
    reason: str
    batchNumber: Optional[str] = None


class WarehouseTransferCreate(WarehouseTransferBase):
    pass


class WarehouseTransferUpdate(BaseModel):
    status: Optional[str] = None
    transferredBy: Optional[str] = None
    receivedBy: Optional[str] = None


class WarehouseTransferResponse(WarehouseTransferBase):
    id: str
    status: str
    transferredBy: Optional[str] = None
    transferredAt: Optional[datetime] = None
    receivedBy: Optional[str] = None
    receivedAt: Optional[datetime] = None
    createdAt: datetime
    updatedAt: datetime

    class Config:
        from_attributes = True


class WarehouseDashboardResponse(BaseModel):
    warehouse: WarehouseResponse
    stockSummary: Dict[str, Any]
    capacityUtilization: float
    coldStorageUtilization: float
    incomingToday: int
    outgoingToday: int
    lowStockItems: List[Dict[str, Any]]
    recentActivities: List[Dict[str, Any]]
