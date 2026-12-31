import logging
import uuid
from secrets import compare_digest

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy.orm import Session

from app import crud
from app.config import get_settings
from app.database import get_db
from app.models import TicketStatus
from app.schemas import TicketApproval, TicketCreate, TicketList, TicketRead, TicketUpdate
from app.tasks import get_pending_ticket_approval, process_new_ticket, resume_ticket_approval

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/tickets", tags=["tickets"])


def _require_approval_token(approval_token: str | None) -> None:
    """Fail closed unless the configured shared approval token is presented."""
    configured_secret = get_settings().approval_api_token
    configured_token = configured_secret.get_secret_value() if configured_secret else None
    if not configured_token:
        raise HTTPException(
            status_code=503,
            detail="Approval API is disabled until APPROVAL_API_TOKEN is configured.",
        )
    if not approval_token or not compare_digest(approval_token, configured_token):
        raise HTTPException(status_code=401, detail="Invalid approval token.")


@router.post("", response_model=TicketRead, status_code=201)
def create_ticket(payload: TicketCreate, db: Session = Depends(get_db)):
    ticket = crud.create_ticket(db, payload)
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


@router.get("/{ticket_id}/approval")
def read_pending_approval(
    ticket_id: uuid.UUID,
    approval_token: str | None = Header(default=None, alias="X-Approval-Token"),
    db: Session = Depends(get_db),
):
    """Return the exact checkpointed request being presented to the reviewer."""
    _require_approval_token(approval_token)
    ticket = crud.get_ticket(db, ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")

    approval = get_pending_ticket_approval(str(ticket_id))
    if approval is None:
        raise HTTPException(status_code=409, detail="Ticket has no pending graph approval.")
    return {"ticket_id": str(ticket_id), "approval": approval}


@router.post("/{ticket_id}/approval", status_code=status.HTTP_202_ACCEPTED)
def submit_ticket_approval(
    ticket_id: uuid.UUID,
    payload: TicketApproval,
    approval_token: str | None = Header(default=None, alias="X-Approval-Token"),
    db: Session = Depends(get_db),
):
    """Submit a human decision and resume the exact saved graph interrupt."""
    _require_approval_token(approval_token)
    ticket = crud.get_ticket(db, ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")

    if ticket.status not in {TicketStatus.IN_PROGRESS, TicketStatus.ESCALATED}:
        raise HTTPException(
            status_code=409,
            detail="Ticket is not awaiting a graph approval.",
        )

    approval_id = str(uuid.uuid4())
    task = resume_ticket_approval.delay(
        str(ticket_id),
        payload.approved,
        payload.reviewer,
        payload.reason,
        payload.approval_nonce,
        approval_id,
    )
    return {
        "ticket_id": str(ticket_id),
        "status": "approval_submitted",
        "approval_id": approval_id,
        "task_id": task.id,
    }


@router.patch("/{ticket_id}", response_model=TicketRead)
def update_ticket(
    ticket_id: uuid.UUID, payload: TicketUpdate, db: Session = Depends(get_db)
):
    ticket = crud.get_ticket(db, ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return crud.update_ticket(db, ticket, payload)
