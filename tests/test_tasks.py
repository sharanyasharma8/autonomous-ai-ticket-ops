import uuid

from app.models import Ticket, TicketPriority, TicketStatus
from app.tasks import classify_ticket, process_new_ticket

# In eager mode both process_new_ticket AND the classify_ticket task it
# chains into run synchronously before .delay() returns. Ticket text
# below is deliberately chosen so the resulting classification
# confidence is unambiguously above or below the 0.6 default threshold
# (see app/agents/classifier.py's scoring) - avoids tests that are
# accidentally coupled to exact heuristic scoring.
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


def test_create_ticket_stays_in_progress_when_classification_confidence_is_high(client):
    response = client.post("/api/v1/tickets", json=make_ticket_payload())
    assert response.status_code == 201

    ticket_id = response.json()["id"]
    follow_up = client.get(f"/api/v1/tickets/{ticket_id}").json()
    assert follow_up["status"] == "in_progress"
    assert follow_up["category"] == "billing"
    assert follow_up["confidence_score"] >= 0.6


def test_create_ticket_is_escalated_when_classification_confidence_is_low(client):
    response = client.post("/api/v1/tickets", json=make_ticket_payload(**LOW_CONFIDENCE_GENERAL))
    assert response.status_code == 201

    ticket_id = response.json()["id"]
    follow_up = client.get(f"/api/v1/tickets/{ticket_id}").json()
    assert follow_up["status"] == "escalated"
    assert follow_up["category"] == "general"
    assert follow_up["confidence_score"] < 0.6


def test_process_new_ticket_transitions_open_ticket_and_chains_classification(db_session):
    ticket = Ticket(
        requester_email="user@example.com",
        priority=TicketPriority.LOW,
        status=TicketStatus.OPEN,
        **HIGH_CONFIDENCE_BILLING,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)

    result = process_new_ticket(str(ticket.id))

    assert result["result"] == "processed"
    assert result["status"] == "in_progress"  # process_new_ticket's own contract

    db_session.refresh(ticket)
    # Final DB state also reflects the chained classify_ticket task,
    # since eager mode ran it synchronously within .delay().
    assert ticket.status == TicketStatus.IN_PROGRESS
    assert ticket.category == "billing"


def test_process_new_ticket_skips_ticket_not_in_open_state(db_session):
    ticket = Ticket(
        requester_email="user@example.com",
        priority=TicketPriority.LOW,
        status=TicketStatus.RESOLVED,
        **HIGH_CONFIDENCE_BILLING,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)

    result = process_new_ticket(str(ticket.id))

    assert result["result"] == "skipped"
    assert result["status"] == "resolved"

    db_session.refresh(ticket)
    assert ticket.status == TicketStatus.RESOLVED  # unchanged
    assert ticket.category is None  # classification never ran


def test_process_new_ticket_handles_unknown_ticket_id_gracefully(db_session):
    result = process_new_ticket(str(uuid.uuid4()))
    assert result["result"] == "not_found"


def test_classify_ticket_direct_call_sets_category_and_confidence(db_session):
    ticket = Ticket(
        requester_email="user@example.com",
        priority=TicketPriority.LOW,
        status=TicketStatus.IN_PROGRESS,
        **HIGH_CONFIDENCE_BILLING,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)

    result = classify_ticket(str(ticket.id))

    assert result["result"] == "classified"
    assert result["category"] == "billing"
    assert result["decision"] == "continue"

    db_session.refresh(ticket)
    assert ticket.category == "billing"
    assert ticket.status == TicketStatus.IN_PROGRESS  # decision was "continue", left as-is


def test_classify_ticket_escalates_low_confidence_ticket(db_session):
    ticket = Ticket(
        requester_email="user@example.com",
        priority=TicketPriority.LOW,
        status=TicketStatus.IN_PROGRESS,
        **LOW_CONFIDENCE_GENERAL,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)

    result = classify_ticket(str(ticket.id))

    assert result["decision"] == "escalate"

    db_session.refresh(ticket)
    assert ticket.status == TicketStatus.ESCALATED


def test_classify_ticket_handles_unknown_ticket_id_gracefully(db_session):
    result = classify_ticket(str(uuid.uuid4()))
    assert result["result"] == "not_found"
