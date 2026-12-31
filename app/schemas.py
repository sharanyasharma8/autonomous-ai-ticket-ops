"""Pydantic request/response schemas for the ticket API."""
from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field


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


class TicketApproval(BaseModel):
    """Human decision bound to the nonce shown by the pending approval endpoint."""

    approved: bool
    reviewer: str = Field(..., min_length=1, max_length=120)
    approval_nonce: str = Field(..., min_length=16, max_length=64)
    reason: Optional[str] = Field(default=None, max_length=1000)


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

    model_config = ConfigDict(from_attributes=True)


class TicketList(BaseModel):
    """List response wrapper."""

    total: int
    items: list[TicketRead]
