"""
Data-access layer. Route handlers call these functions instead of
touching the SQLAlchemy session directly - keeps app/routers thin and
makes this logic reusable from the future Celery workers / LangGraph
nodes without importing FastAPI.
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Ticket, TicketStatus
from app.schemas import TicketCreate, TicketUpdate

_RESOLVED_STATUSES = {
    TicketStatus.RESOLVED,
    TicketStatus.AUTO_RESOLVED,
    TicketStatus.CLOSED,
}


def create_ticket(db: Session, payload: TicketCreate) -> Ticket:
    ticket = Ticket(
        title=payload.title,
        description=payload.description,
        requester_email=payload.requester_email,
        priority=payload.priority,
    )
    db.add(ticket)
    db.commit()
    db.refresh(ticket)
    return ticket


def get_ticket(db: Session, ticket_id: uuid.UUID) -> Ticket | None:
    return db.get(Ticket, ticket_id)


def list_tickets(
    db: Session,
    status: TicketStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[Ticket]]:
    stmt = select(Ticket)
    count_stmt = select(func.count()).select_from(Ticket)

    if status is not None:
        stmt = stmt.where(Ticket.status == status)
        count_stmt = count_stmt.where(Ticket.status == status)

    total = db.scalar(count_stmt) or 0
    stmt = stmt.order_by(Ticket.created_at.desc()).limit(limit).offset(offset)
    items = list(db.scalars(stmt))
    return total, items


def update_ticket(
    db: Session, ticket: Ticket, payload: TicketUpdate
) -> Ticket:
    data = payload.model_dump(exclude_unset=True)

    for field, value in data.items():
        setattr(ticket, field, value)

    if "status" in data and data["status"] in _RESOLVED_STATUSES:
        ticket.resolved_at = datetime.now(timezone.utc)
    elif "status" in data and data["status"] not in _RESOLVED_STATUSES:
        ticket.resolved_at = None

    db.commit()
    db.refresh(ticket)
    return ticket
