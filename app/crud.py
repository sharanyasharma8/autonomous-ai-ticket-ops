"""
Data access functions (CRUD).

Used by FastAPI routes and Celery tasks - keeps business logic
out of the request handler so workers can reuse it.
"""
import uuid
from typing import Optional

from sqlalchemy.orm import Session

from app.models import Ticket, TicketStatus
from app.schemas import TicketCreate, TicketUpdate


def create_ticket(db: Session, payload: TicketCreate) -> Ticket:
    """Create a new ticket in OPEN state."""
    ticket = Ticket(
        requester_email=payload.requester_email,
        title=payload.title,
        description=payload.description,
        priority=payload.priority,
        status=TicketStatus.OPEN,
    )
    db.add(ticket)
    db.commit()
    db.refresh(ticket)
    return ticket


def get_ticket(db: Session, ticket_id: uuid.UUID) -> Optional[Ticket]:
    """Fetch the latest committed ticket state, including background-worker updates."""
    return (
        db.query(Ticket)
        .filter(Ticket.id == ticket_id)
        .populate_existing()
        .one_or_none()
    )


def list_tickets(
    db: Session,
    status: Optional[TicketStatus] = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[Ticket]]:
    """
    List tickets with optional status filter and pagination.

    Returns: (total_count, items)
    """
    query = db.query(Ticket)
    if status:
        query = query.filter(Ticket.status == status)
    
    total = query.count()
    items = query.order_by(Ticket.created_at.desc()).limit(limit).offset(offset).all()
    return total, items


def update_ticket(db: Session, ticket: Ticket, payload: TicketUpdate) -> Ticket:
    """Update ticket fields (partial update)."""
    update_data = payload.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(ticket, key, value)
    db.commit()
    db.refresh(ticket)
    return ticket
