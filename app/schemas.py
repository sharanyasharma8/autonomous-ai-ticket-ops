"""
Pydantic request/response schemas.

Separate from ORM models to allow independent evolution
and to validate/coerce incoming data.
"""
from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field


class TicketCreate(BaseModel):
    """Incoming ticket creation request."""
    requester_email: EmailStr
    title: str = Field(..., min_length=1, max_length=255)
    description: str = Field(..., min_length=1)
    priority: str = Field(default="medium", pattern="^(low|medium|high)$")


class TicketUpdate(BaseModel):
    """Partial ticket update."""
    priority: Optional[str] = Field(None, pattern="^(low|medium|high)$")
    status: Optional[str] = Field(None, pattern="^(open|in_progress|escalated|resolved)$")
    category: Optional[str] = None
    confidence_score: Optional[float] = None


class TicketRead(BaseModel):
    """Ticket response model."""
    id: UUID
    requester_email: str
    title: str
    description: str
    priority: str
    status: str
    category: Optional[str]
    confidence_score: Optional[float]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class TicketList(BaseModel):
    """List response wrapper."""
    total: int
    items: list[TicketRead]
