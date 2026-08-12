import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app import crud
from app.database import get_db
from app.models import TicketStatus
from app.schemas import TicketCreate, TicketList, TicketRead, TicketUpdate
from app.tasks import process_new_ticket

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/tickets", tags=["tickets"])


@router.post("", response_model=TicketRead, status_code=201)
def create_ticket(payload: TicketCreate, db: Session = Depends(get_db)):
    ticket = crud.create_ticket(db, payload)

    # Ticket creation must succeed even if the broker/worker infra is
    # down - intake processing is async by design, so a queueing
    # failure degrades to "processed later than intended", not "ticket
    # never created". The ticket simply stays OPEN until reprocessed.
    try:
        process_new_ticket.delay(str(ticket.id))
    except Exception:
        logger.exception("Failed to enqueue process_new_ticket for %s", ticket.id)

    return ticket


@router.get("", response_model=TicketList)
def list_tickets(
    status: TicketStatus | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    total, items = crud.list_tickets(db, status=status, limit=limit, offset=offset)
    return TicketList(total=total, items=items)


@router.get("/{ticket_id}", response_model=TicketRead)
def get_ticket(ticket_id: uuid.UUID, db: Session = Depends(get_db)):
    ticket = crud.get_ticket(db, ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return ticket


@router.patch("/{ticket_id}", response_model=TicketRead)
def update_ticket(
    ticket_id: uuid.UUID, payload: TicketUpdate, db: Session = Depends(get_db)
):
    ticket = crud.get_ticket(db, ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return crud.update_ticket(db, ticket, payload)
