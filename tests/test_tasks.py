import uuid

from app.models import Ticket, TicketApprovalRecord, TicketPriority, TicketStatus
from app.tasks import (
    classify_ticket,
    get_pending_ticket_approval,
    process_new_ticket,
    resume_ticket_approval,
)

HIGH_CONFIDENCE_BILLING = {
    "title": "Refund needed for duplicate charge",
    "description": "I was charged twice - please refund the extra payment on my invoice.",
}
LOW_CONFIDENCE_GENERAL = {
    "title": "Quick question",
    "description": "Just wanted to say thanks for the great support!",
}


def make_ticket_payload(**overrides):
    payload = {
        "requester_email": "user@example.com",
        "priority": "high",
        **HIGH_CONFIDENCE_BILLING,
    }
    payload.update(overrides)
    return payload


def create_db_ticket(db_session, status=TicketStatus.IN_PROGRESS, **payload):
    ticket = Ticket(
        requester_email="user@example.com",
        priority=TicketPriority.LOW,
        status=status,
        **(payload or HIGH_CONFIDENCE_BILLING),
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    return ticket


def test_create_ticket_stays_in_progress_when_classification_confidence_is_high(client):
    response = client.post("/api/v1/tickets", json=make_ticket_payload())
    assert response.status_code == 201

    ticket_id = response.json()["id"]
    follow_up = client.get(f"/api/v1/tickets/{ticket_id}").json()
    assert follow_up["status"] == "in_progress"
    assert follow_up["category"] == "billing"
    assert follow_up["confidence_score"] >= 0.6


def test_create_ticket_is_escalated_when_classification_confidence_is_low(client):
    response = client.post(
        "/api/v1/tickets", json=make_ticket_payload(**LOW_CONFIDENCE_GENERAL)
    )
    assert response.status_code == 201

    ticket_id = response.json()["id"]
    follow_up = client.get(f"/api/v1/tickets/{ticket_id}").json()
    assert follow_up["status"] == "escalated"
    assert follow_up["category"] == "general"
    assert follow_up["confidence_score"] < 0.6


def test_approval_api_requires_the_configured_token(client):
    created = client.post("/api/v1/tickets", json=make_ticket_payload())
    ticket_id = created.json()["id"]
    pending = client.get(
        f"/api/v1/tickets/{ticket_id}/approval",
        headers={"X-Approval-Token": "test-approval-token"},
    ).json()

    approval = client.post(
        f"/api/v1/tickets/{ticket_id}/approval",
        json={
            "approved": True,
            "reviewer": "test-reviewer",
            "approval_nonce": pending["approval"]["approval_nonce"],
        },
    )
    assert approval.status_code == 401


def test_approval_api_resumes_the_paused_tool_execution(client):
    created = client.post("/api/v1/tickets", json=make_ticket_payload())
    assert created.status_code == 201
    ticket_id = created.json()["id"]

    pending = client.get(
        f"/api/v1/tickets/{ticket_id}/approval",
        headers={"X-Approval-Token": "test-approval-token"},
    )
    assert pending.status_code == 200
    assert pending.json()["approval"]["stage"] == "tool_execution"
    assert pending.json()["approval"]["tool_name"] == "create_support_case"

    approval = client.post(
        f"/api/v1/tickets/{ticket_id}/approval",
        headers={"X-Approval-Token": "test-approval-token"},
        json={
            "approved": True,
            "reviewer": "test-reviewer",
            "reason": "The proposed support case was reviewed.",
            "approval_nonce": pending.json()["approval"]["approval_nonce"],
        },
    )
    assert approval.status_code == 202
    assert approval.json()["status"] == "approval_submitted"
    assert approval.json()["approval_id"]

    ticket = client.get(f"/api/v1/tickets/{ticket_id}").json()
    assert ticket["status"] == "resolved"


def test_process_new_ticket_transitions_open_ticket_and_chains_classification(db_session):
    ticket = create_db_ticket(
        db_session,
        status=TicketStatus.OPEN,
        **HIGH_CONFIDENCE_BILLING,
    )
    result = process_new_ticket(str(ticket.id))

    assert result["result"] == "processed"
    assert result["status"] == "in_progress"

    db_session.refresh(ticket)
    assert ticket.status == TicketStatus.IN_PROGRESS
    assert ticket.category == "billing"


def test_process_new_ticket_skips_ticket_not_in_open_state(db_session):
    ticket = create_db_ticket(db_session, status=TicketStatus.RESOLVED)
    result = process_new_ticket(str(ticket.id))

    assert result["result"] == "skipped"
    assert result["status"] == "resolved"
    db_session.refresh(ticket)
    assert ticket.status == TicketStatus.RESOLVED
    assert ticket.category is None


def test_process_new_ticket_handles_unknown_ticket_id_gracefully():
    result = process_new_ticket(str(uuid.uuid4()))
    assert result["result"] == "not_found"


def test_classify_ticket_pauses_for_action_approval(db_session):
    ticket = create_db_ticket(db_session)
    result = classify_ticket(str(ticket.id))

    assert result["result"] == "awaiting_approval"
    assert result["approval_stage"] == "tool_execution"
    assert result["category"] == "billing"


def test_low_confidence_ticket_requires_two_distinct_approvals(db_session):
    ticket = create_db_ticket(db_session, **LOW_CONFIDENCE_GENERAL)

    first_pause = classify_ticket(str(ticket.id))
    assert first_pause["result"] == "awaiting_approval"
    assert first_pause["approval_stage"] == "confidence_review"

    first_pending = get_pending_ticket_approval(str(ticket.id))
    assert first_pending["approval_nonce"]
    second_pause = resume_ticket_approval(
        str(ticket.id),
        True,
        "operations-reviewer",
        "Approved for evidence retrieval.",
        first_pending["approval_nonce"],
    )
    assert second_pause["result"] == "awaiting_approval"
    assert second_pause["approval_stage"] == "tool_execution"

    second_pending = get_pending_ticket_approval(str(ticket.id))
    completed = resume_ticket_approval(
        str(ticket.id),
        True,
        "operations-reviewer",
        "Approved the proposed support follow-up.",
        second_pending["approval_nonce"],
    )
    assert completed["result"] == "resolved"

    db_session.refresh(ticket)
    assert ticket.status == TicketStatus.RESOLVED
    assert db_session.query(TicketApprovalRecord).filter_by(ticket_id=ticket.id).count() == 2


def test_rejected_approval_keeps_ticket_escalated_without_tool_execution(db_session):
    ticket = create_db_ticket(db_session, **LOW_CONFIDENCE_GENERAL)
    classify_ticket(str(ticket.id))
    pending = get_pending_ticket_approval(str(ticket.id))

    rejected = resume_ticket_approval(
        str(ticket.id),
        False,
        "operations-reviewer",
        "Please handle this manually.",
        pending["approval_nonce"],
    )
    assert rejected["result"] == "escalated"
    db_session.refresh(ticket)
    assert ticket.status == TicketStatus.ESCALATED


def test_stale_approval_nonce_cannot_resume_a_different_graph_step(db_session):
    ticket = create_db_ticket(db_session)
    classify_ticket(str(ticket.id))
    pending = get_pending_ticket_approval(str(ticket.id))

    stale = resume_ticket_approval(
        str(ticket.id),
        True,
        "operations-reviewer",
        "Old approval",
        str(uuid.uuid4()),
    )
    assert stale["result"] == "stale_approval"
    db_session.refresh(ticket)
    assert ticket.status == TicketStatus.IN_PROGRESS


def test_classify_ticket_handles_unknown_ticket_id_gracefully():
    result = classify_ticket(str(uuid.uuid4()))
    assert result["result"] == "not_found"
