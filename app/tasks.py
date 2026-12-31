"""Celery tasks for ticket intake, graph execution, and approval resumption."""
import hashlib
import json
import secrets
import uuid

from langgraph.types import Command
from sqlalchemy.exc import IntegrityError

from app.agents.checkpointing import open_ticket_graph
from app.celery_app import celery_app
from app.database import SessionLocal
from app.models import Ticket, TicketApprovalRecord, TicketStatus


def _thread_config(ticket_id: str) -> dict[str, dict[str, str]]:
    return {"configurable": {"thread_id": f"ticket:{ticket_id}"}}


def _has_pending_interrupt(snapshot) -> bool:
    """Require an actual LangGraph interrupt, not merely an approval node queued next."""
    return any(bool(getattr(task, "interrupts", ())) for task in (snapshot.tasks or ()))


def _approved_arguments_hash(tool_name: str, arguments: dict[str, object]) -> str:
    """Canonical hash shared with the MCP resource server for approval binding."""
    material = json.dumps(
        {"tool_name": tool_name, "arguments": arguments},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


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

    return {
        "ticket_id": str(ticket.id),
        "result": outcome,
        "status": ticket.status.value,
        "category": ticket.category,
        "confidence": ticket.confidence_score,
        "decision": decision,
        "approval_stage": graph_result.get("approval_stage"),
        "resolution_summary": graph_result.get("resolution_summary"),
        "tool_result": graph_result.get("tool_result"),
        "escalation_reason": graph_result.get("escalation_reason"),
    }


def get_pending_ticket_approval(ticket_id: str) -> dict | None:
    """Read the pending approval request from its exact persisted graph checkpoint."""
    config = _thread_config(ticket_id)
    with open_ticket_graph() as graph:
        snapshot = graph.get_state(config)
        if (
            snapshot is None
            or not snapshot.next
            or not snapshot.values.get("approval_stage")
            or not _has_pending_interrupt(snapshot)
        ):
            return None

        values = snapshot.values
        stage = values.get("approval_stage")
        common = {
            "stage": stage,
            "approval_nonce": values.get("approval_nonce"),
            "category": values.get("category"),
            "confidence": values.get("confidence"),
            "message": (
                "Approve to continue to evidence retrieval, or reject to keep the ticket escalated."
                if stage == "confidence_review"
                else "Approve this proposed operation before the tool is executed."
            ),
        }
        if stage == "confidence_review":
            common["reason"] = values.get("escalation_reason")
            return common

        common.update(
            {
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
            }
        )
        return common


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
            if (
                snapshot
                and snapshot.next
                and snapshot.values.get("approval_stage")
                and _has_pending_interrupt(snapshot)
            ):
                result = _persist_graph_outcome(ticket, snapshot.values, paused=True)
                db.commit()
                return result

            if snapshot and snapshot.next:
                # Recover a worker interruption after approval but before graph completion.
                # The MCP executor reuses the checkpointed approval ID and idempotency key.
                result = graph.invoke(None, config=config)
                outcome = _persist_graph_outcome(ticket, result)
                db.commit()
                return outcome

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
    approval_nonce: str | None = None,
    approval_id: str | None = None,
) -> dict:
    """Persist a single-use decision and resume only the matching graph interrupt."""
    db = SessionLocal()
    try:
        parsed_ticket_id = uuid.UUID(ticket_id)
        ticket = db.get(Ticket, parsed_ticket_id)
        if ticket is None:
            return {"ticket_id": ticket_id, "result": "not_found"}

        if not approval_nonce:
            return {
                "ticket_id": ticket_id,
                "result": "invalid_approval",
                "status": ticket.status.value,
            }
        try:
            parsed_approval_id = uuid.UUID(approval_id) if approval_id else uuid.uuid4()
        except (TypeError, ValueError):
            return {
                "ticket_id": ticket_id,
                "result": "invalid_approval",
                "status": ticket.status.value,
            }

        config = _thread_config(ticket_id)
        with open_ticket_graph() as graph:
            snapshot = graph.get_state(config)
            if (
                snapshot is None
                or not snapshot.next
                or not snapshot.values.get("approval_stage")
                or not _has_pending_interrupt(snapshot)
            ):
                return {
                    "ticket_id": ticket_id,
                    "result": "not_waiting_for_approval",
                    "status": ticket.status.value,
                }

            state = snapshot.values
            expected_nonce = state.get("approval_nonce")
            if (
                not isinstance(expected_nonce, str)
                or not secrets.compare_digest(expected_nonce, approval_nonce)
            ):
                return {
                    "ticket_id": ticket_id,
                    "result": "stale_approval",
                    "status": ticket.status.value,
                }

            stage = str(state["approval_stage"])
            tool_name = state.get("tool_name") if stage == "tool_execution" else None

            tool_input = state.get("tool_input", {}) if stage == "tool_execution" else None
            approved_payload_hash = (
                _approved_arguments_hash(str(tool_name), dict(tool_input))
                if isinstance(tool_name, str) and isinstance(tool_input, dict)
                else None
            )
            existing_id = db.get(TicketApprovalRecord, parsed_approval_id)
            if existing_id is not None:
                if (
                    existing_id.ticket_id != parsed_ticket_id
                    or existing_id.approval_nonce != approval_nonce
                    or existing_id.approved is not (approved is True)
                    or existing_id.stage != stage
                    or existing_id.tool_name != tool_name
                    or existing_id.approved_payload_hash != approved_payload_hash
                ):
                    return {
                        "ticket_id": ticket_id,
                        "result": "approval_conflict",
                        "status": ticket.status.value,
                    }
                approval_record = existing_id
            else:
                approval_record = TicketApprovalRecord(
                    id=parsed_approval_id,
                    ticket_id=parsed_ticket_id,
                    approval_nonce=approval_nonce,
                    stage=stage,
                    tool_name=tool_name,
                    approved_payload_hash=approved_payload_hash,
                    approved=approved is True,
                    reviewer=reviewer,
                    reason=reason,
                )
                db.add(approval_record)
                try:
                    db.commit()
                except IntegrityError:
                    db.rollback()
                    return {
                        "ticket_id": ticket_id,
                        "result": "approval_already_submitted",
                        "status": ticket.status.value,
                    }

            result = graph.invoke(
                Command(
                    resume={
                        "approved": approved is True,
                        "reviewer": reviewer,
                        "reason": reason,
                        "approval_id": str(parsed_approval_id),
                    }
                ),
                config=config,
            )
            outcome = _persist_graph_outcome(ticket, result)
            db.commit()
            return outcome
    finally:
        db.close()
