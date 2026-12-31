"""
SQLAlchemy ORM models.

Ticket is the core entity - created in OPEN state by the API,
moves to IN_PROGRESS during processing, may pause for human approval,
and reaches RESOLVED only after an approved graph action completes.
"""
import uuid
from datetime import datetime
from enum import Enum

from sqlalchemy import Column, DateTime, Enum as SQLEnum, Float, String, Text, Uuid
from sqlalchemy.sql import func

from app.database import Base


class TicketStatus(str, Enum):
    """Ticket lifecycle states."""
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    ESCALATED = "escalated"
    RESOLVED = "resolved"


class TicketPriority(str, Enum):
    """Ticket urgency."""
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Ticket(Base):
    """
    Support ticket record.

    Lifecycle:
    - OPEN: created by API, waiting for async intake task
    - IN_PROGRESS: intake task moved it here, classification running
    - ESCALATED: classified but confidence below threshold
    - RESOLVED: an approved graph action completed
    """
    __tablename__ = "tickets"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    requester_email = Column(String(255), nullable=False, index=True)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=False)
    priority = Column(SQLEnum(TicketPriority), default=TicketPriority.MEDIUM)
    status = Column(SQLEnum(TicketStatus), default=TicketStatus.OPEN, index=True)
    category = Column(String(50), nullable=True)  # billing, technical, account, general, etc
    confidence_score = Column(Float, nullable=True)  # 0.0-1.0, set by classifier
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)
