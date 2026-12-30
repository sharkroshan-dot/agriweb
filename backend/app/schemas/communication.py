"""Schemas for AgriConnect's zero-cost manual WhatsApp communication flow."""
from datetime import datetime
from typing import Any, Dict, Optional
from pydantic import BaseModel, Field


class CommunicationCreate(BaseModel):
    event_id: str = Field(min_length=3, max_length=160)
    order_id: Optional[str] = None
    order_number: Optional[str] = Field(default=None, max_length=80)
    recipient_id: str = Field(min_length=1)
    recipient_role: str = Field(min_length=2, max_length=40)
    event_type: str = Field(min_length=3, max_length=100)
    message: str = Field(min_length=1, max_length=4000)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class CommunicationResponse(BaseModel):
    id: str
    eventId: str
    orderId: Optional[str] = None
    orderNumber: Optional[str] = None
    recipientId: str
    recipientRole: str
    channel: str = "whatsapp"
    eventType: str
    message: str
    status: str
    createdAt: datetime
    openedAt: Optional[datetime] = None
    manuallyConfirmedSentAt: Optional[datetime] = None
