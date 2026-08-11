"""
Pydantic schemas (API boundary). Kept separate from ORM models
(app.models) on purpose - the API contract and the DB schema are
allowed to diverge as the project grows (e.g. hiding internal fields,
adding computed fields for the eventual dashboard).
"""
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models import TicketPriority, TicketStatus


class TicketCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1)
    requester_email: EmailStr
    priority: TicketPriority = TicketPriority.MEDIUM


class TicketUpdate(BaseModel):
    """Partial update. All fields optional; only provided fields change."""

    status: TicketStatus | None = None
    priority: TicketPriority | None = None
    category: str | None = None


class TicketRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    description: str
    requester_email: str
    status: TicketStatus
    priority: TicketPriority
    category: str | None
    confidence_score: float | None
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None


class TicketList(BaseModel):
    total: int
    items: list[TicketRead]
