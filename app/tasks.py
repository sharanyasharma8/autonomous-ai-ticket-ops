"""Celery tasks for ticket intake, graph execution, and approval resumption."""
import uuid

from langgraph.types import Command

from app.agents.checkpointing import open_ticket_graph
from app.celery_app import celery_app
from app.database import SessionLocal
from app.models import Ticket, TicketStatus


def _thread_config(ticket_id: str) -> dict[str, dict[str, str]]:
    return {"configurable": {"thread_id": f"ticket:{ticket_id}"}}


def _persist_graph_outcome(
    ticket: Ticket, graph_result: dict, paused: bool | None = None
) -> dict:
    """Persist the durable graph outcome to the ticket's existing lifecycle fields."""
    is_paused = bool(graph_result.get("__interrupt__")) if paused is None else paused
    ticket.category = graph_result.get("category")
    ticket.confidence_score = graph_result.get("confidence")

    if is_paused:
        approval_stage = graph_result.get("approval_stage")
        ticket.status = (
            TicketStatus.ESCALATED
            if approval_stage == "confidence_review"
            else TicketStatus.IN_PROGRESS
        )
        outcome = "awaiting_approval"
        decision = "awaiting_approval"
    elif graph_result.get("decision") == "resolved":
        ticket.status = TicketStatus.RESOLVED
        outcome = "resolved"
        decision = "resolved"
    else:
        ticket.status = TicketStatus.ESCALATED
        outcome = "escalated"
        decision = "escalate"

    ticket_db_status = ticket.status.value
    return {
        "ticket_id": str(ticket.id),
        "result": outcome,
        "status": ticket_db_status,
        "category": ticket.category,
        "confidence": ticket.confidence_score,
        "decision": decision,
        "approval_stage": graph_result.get("approval_stage"),
        "resolution_summary": graph_result.get("resolution_summary"),
        "tool_result": graph_result.get("tool_result"),
        "escalation_reason": graph_result.get("escalation_reason"),
    }



def get_pending_ticket_approval(ticket_id: str) -> dict | None:
    """Read the approval request represented by the current checkpoint."""
    config = _thread_config(ticket_id)
    with open_ticket_graph() as graph:
        snapshot = graph.get_state(config)
        if (
            snapshot is None
            or not snapshot.next
            or not snapshot.values.get("approval_stage")
        ):
            return None

        values = snapshot.values
        stage = values.get("approval_stage")
        if stage == "confidence_review":
            return {
                "stage": stage,
                "category": values.get("category"),
                "confidence": values.get("confidence"),
                "reason": values.get("escalation_reason"),
                "message": (
                    "Approve to continue to evidence retrieval, or reject to keep "
                    "the ticket escalated."
                ),
            }

        return {
            "stage": "tool_execution",
            "category": values.get("category"),
            "tool_name": values.get("tool_name"),
            "tool_input": values.get("tool_input", {}),
            "resolution_summary": values.get("resolution_summary"),
            "response_draft": values.get("response_draft"),
            "evidence": [
                {
                    "id": document.get("id"),
                    "title": document.get("title"),
                    "source": document.get("source"),
                }
                for document in values.get("retrieved_documents", [])
            ],
            "message": "Approve this proposed operation before the tool is executed.",
        }


@celery_app.task(name="app.tasks.process_new_ticket")
def process_new_ticket(ticket_id: str) -> dict:
    db = SessionLocal()
    try:
        ticket = db.get(Ticket, uuid.UUID(ticket_id))

        if ticket is None:
            return {"ticket_id": ticket_id, "result": "not_found"}

        if ticket.status != TicketStatus.OPEN:
            return {
                "ticket_id": ticket_id,
                "result": "skipped",
                "status": ticket.status.value,
            }

        ticket.status = TicketStatus.IN_PROGRESS
        db.commit()
    finally:
        db.close()

    classify_ticket.delay(ticket_id)
    return {
        "ticket_id": ticket_id,
        "result": "processed",
        "status": TicketStatus.IN_PROGRESS.value,
    }


@celery_app.task(name="app.tasks.classify_ticket")
def classify_ticket(ticket_id: str) -> dict:
    """Start or safely recognize an already-paused checkpointed graph run."""
    db = SessionLocal()
    try:
        ticket = db.get(Ticket, uuid.UUID(ticket_id))
        if ticket is None:
            return {"ticket_id": ticket_id, "result": "not_found"}

        config = _thread_config(ticket_id)
        with open_ticket_graph() as graph:
            snapshot = graph.get_state(config)
            if snapshot and snapshot.next and snapshot.values.get("approval_stage"):
                result = _persist_graph_outcome(ticket, snapshot.values, paused=True)
                db.commit()
                return result

            if ticket.status in {TicketStatus.RESOLVED, TicketStatus.ESCALATED}:
                return {
                    "ticket_id": ticket_id,
                    "result": "skipped",
                    "status": ticket.status.value,
                }

            initial_state = {
                "ticket_id": ticket_id,
                "title": ticket.title,
                "description": ticket.description,
                "category": "",
                "confidence": 0.0,
                "decision": "",
            }
            result = graph.invoke(initial_state, config=config)
            outcome = _persist_graph_outcome(ticket, result)
            db.commit()
            return outcome
    finally:
        db.close()


@celery_app.task(name="app.tasks.resume_ticket_approval")
def resume_ticket_approval(
    ticket_id: str,
    approved: bool,
    reviewer: str,
    reason: str | None = None,
) -> dict:
    """Resume the paused graph from its last checkpoint using a human decision."""
    db = SessionLocal()
    try:
        ticket = db.get(Ticket, uuid.UUID(ticket_id))
        if ticket is None:
            return {"ticket_id": ticket_id, "result": "not_found"}

        config = _thread_config(ticket_id)
        with open_ticket_graph() as graph:
            snapshot = graph.get_state(config)
            if (
                snapshot is None
                or not snapshot.next
                or not snapshot.values.get("approval_stage")
            ):
                return {
                    "ticket_id": ticket_id,
                    "result": "not_waiting_for_approval",
                    "status": ticket.status.value,
                }

            result = graph.invoke(
                Command(
                    resume={
                        "approved": approved is True,
                        "reviewer": reviewer,
                        "reason": reason,
                    }
                ),
                config=config,
            )
            outcome = _persist_graph_outcome(ticket, result)
            db.commit()
            return outcome
    finally:
        db.close()
