"""
Celery tasks.

A task opens its own DB session rather than reusing a FastAPI
request-scoped one - the worker process is separate from the API
process and must not depend on request lifecycle.

`process_new_ticket` moves ticket intake off the request path, then
chains into `classify_ticket`, which runs the classification/routing
graph (app.agents.graph) and persists category/confidence/escalation.
Neither task attempts resolution - that's Phase 3's Retrieval Agent.
"""
import uuid

from app.celery_app import celery_app
from app.database import SessionLocal
from app.models import Ticket, TicketStatus


@celery_app.task(name="app.tasks.process_new_ticket")
def process_new_ticket(ticket_id: str) -> dict:
    db = SessionLocal()
    try:
        ticket = db.get(Ticket, uuid.UUID(ticket_id))

        if ticket is None:
            return {"ticket_id": ticket_id, "result": "not_found"}

        if ticket.status != TicketStatus.OPEN:
            # Already moved on (e.g. task retried, or manually updated
            # in the window between enqueue and execution) - no-op
            # rather than clobbering a later state.
            return {"ticket_id": ticket_id, "result": "skipped", "status": ticket.status.value}

        ticket.status = TicketStatus.IN_PROGRESS
        db.commit()
    finally:
        db.close()

    classify_ticket.delay(ticket_id)
    return {"ticket_id": ticket_id, "result": "processed", "status": TicketStatus.IN_PROGRESS.value}


@celery_app.task(name="app.tasks.classify_ticket")
def classify_ticket(ticket_id: str) -> dict:
    """
    Run the classification/routing graph against a ticket and persist
    the result. Does not attempt resolution - that's Phase 3. A ticket
    below the confidence threshold is escalated; otherwise it's left
    in_progress (nothing can act on it further yet).
    """
    from app.agents.graph import ticket_graph  # local import: keep Celery task registration fast/cheap

    db = SessionLocal()
    try:
        ticket = db.get(Ticket, uuid.UUID(ticket_id))
        if ticket is None:
            return {"ticket_id": ticket_id, "result": "not_found"}

        result = ticket_graph.invoke(
            {
                "ticket_id": ticket_id,
                "title": ticket.title,
                "description": ticket.description,
                "category": None,
                "confidence": None,
                "decision": None,
            }
        )

        ticket.category = result["category"]
        ticket.confidence_score = result["confidence"]
        if result["decision"] == "escalate":
            ticket.status = TicketStatus.ESCALATED

        db.commit()
        return {
            "ticket_id": ticket_id,
            "result": "classified",
            "category": ticket.category,
            "confidence": ticket.confidence_score,
            "decision": result["decision"],
        }
    finally:
        db.close()
