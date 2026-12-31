"""SQLAlchemy models for tickets, approvals, support cases, and MCP tool audit records."""
import uuid
from enum import Enum

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Enum as SQLEnum,
    Float,
    ForeignKey,
    JSON,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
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
    """Support ticket record."""

    __tablename__ = "tickets"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    requester_email = Column(String(255), nullable=False, index=True)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=False)
    priority = Column(SQLEnum(TicketPriority), default=TicketPriority.MEDIUM)
    status = Column(SQLEnum(TicketStatus), default=TicketStatus.OPEN, index=True)
    category = Column(String(50), nullable=True)
    confidence_score = Column(Float, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)


class TicketApprovalRecord(Base):
    """Durable human decision bound to one graph interrupt and exact proposed arguments."""

    __tablename__ = "ticket_approval_records"
    __table_args__ = (
        UniqueConstraint("approval_nonce", name="uq_ticket_approval_records_nonce"),
    )

    id = Column(Uuid(as_uuid=True), primary_key=True)
    ticket_id = Column(Uuid(as_uuid=True), ForeignKey("tickets.id"), nullable=False, index=True)
    approval_nonce = Column(String(64), nullable=False)
    stage = Column(String(40), nullable=False)
    tool_name = Column(String(100), nullable=True)
    approved_payload_hash = Column(String(64), nullable=True)
    approved = Column(Boolean, nullable=False)
    reviewer = Column(String(120), nullable=False)
    reason = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    consumed_at = Column(DateTime, nullable=True)


class SupportCase(Base):
    """Internal support case created by the MCP case-creation tool."""

    __tablename__ = "support_cases"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    ticket_id = Column(Uuid(as_uuid=True), ForeignKey("tickets.id"), nullable=False, index=True)
    category = Column(String(50), nullable=False)
    summary = Column(Text, nullable=False)
    evidence_ids = Column(JSON, nullable=False, default=list)
    status = Column(String(30), nullable=False, default="open")
    created_by = Column(String(160), nullable=False)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)


class TicketToolAction(Base):
    """Idempotent audit record for an MCP tool invocation."""

    __tablename__ = "ticket_tool_actions"
    __table_args__ = (
        UniqueConstraint("approval_id", name="uq_ticket_tool_actions_approval_id"),
        UniqueConstraint("idempotency_key", name="uq_ticket_tool_actions_idempotency_key"),
    )

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    ticket_id = Column(Uuid(as_uuid=True), ForeignKey("tickets.id"), nullable=False, index=True)
    approval_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("ticket_approval_records.id"),
        nullable=False,
    )
    idempotency_key = Column(String(160), nullable=False)
    arguments_hash = Column(String(64), nullable=False)
    tool_name = Column(String(100), nullable=False)
    invoked_by = Column(String(160), nullable=False)
    status = Column(String(30), nullable=False)
    result = Column(JSON, nullable=False)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
