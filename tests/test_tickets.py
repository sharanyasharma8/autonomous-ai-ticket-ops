import uuid


def make_ticket_payload(**overrides):
    payload = {
        "title": "Cannot log in to dashboard",
        "description": "Getting a 500 error on the login page since this morning.",
        "requester_email": "user@example.com",
        "priority": "high",
    }
    payload.update(overrides)
    return payload


def test_health_check(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_create_ticket(client):
    response = client.post("/api/v1/tickets", json=make_ticket_payload())
    assert response.status_code == 201

    body = response.json()
    assert body["title"] == "Cannot log in to dashboard"
    assert body["status"] == "open"
    assert body["priority"] == "high"
    assert body["category"] is None
    assert body["resolved_at"] is None
    uuid.UUID(body["id"])  # raises if not a valid UUID


def test_create_ticket_rejects_invalid_email(client):
    response = client.post(
        "/api/v1/tickets", json=make_ticket_payload(requester_email="not-an-email")
    )
    assert response.status_code == 422


def test_create_ticket_rejects_empty_title(client):
    response = client.post("/api/v1/tickets", json=make_ticket_payload(title=""))
    assert response.status_code == 422


def test_create_ticket_defaults_priority_to_medium(client):
    payload = make_ticket_payload()
    del payload["priority"]
    response = client.post("/api/v1/tickets", json=payload)
    assert response.status_code == 201
    assert response.json()["priority"] == "medium"


def test_get_ticket(client):
    created = client.post("/api/v1/tickets", json=make_ticket_payload()).json()

    response = client.get(f"/api/v1/tickets/{created['id']}")
    assert response.status_code == 200
    assert response.json()["id"] == created["id"]


def test_get_ticket_not_found(client):
    response = client.get(f"/api/v1/tickets/{uuid.uuid4()}")
    assert response.status_code == 404


def test_list_tickets_returns_created_tickets(client):
    client.post("/api/v1/tickets", json=make_ticket_payload(title="Ticket A"))
    client.post("/api/v1/tickets", json=make_ticket_payload(title="Ticket B"))

    response = client.get("/api/v1/tickets")
    assert response.status_code == 200

    body = response.json()
    assert body["total"] == 2
    titles = {item["title"] for item in body["items"]}
    assert titles == {"Ticket A", "Ticket B"}


def test_list_tickets_filters_by_status(client):
    client.post("/api/v1/tickets", json=make_ticket_payload(title="Still open"))

    response = client.get("/api/v1/tickets", params={"status": "resolved"})
    assert response.status_code == 200
    assert response.json()["total"] == 0

    response = client.get("/api/v1/tickets", params={"status": "open"})
    assert response.status_code == 200
    assert response.json()["total"] == 1


def test_update_ticket_status_sets_resolved_at(client):
    created = client.post("/api/v1/tickets", json=make_ticket_payload()).json()
    assert created["resolved_at"] is None

    response = client.patch(
        f"/api/v1/tickets/{created['id']}", json={"status": "resolved"}
    )
    assert response.status_code == 200

    body = response.json()
    assert body["status"] == "resolved"
    assert body["resolved_at"] is not None


def test_update_ticket_reopen_clears_resolved_at(client):
    created = client.post("/api/v1/tickets", json=make_ticket_payload()).json()
    ticket_id = created["id"]

    client.patch(f"/api/v1/tickets/{ticket_id}", json={"status": "resolved"})
    response = client.patch(
        f"/api/v1/tickets/{ticket_id}", json={"status": "open"}
    )

    assert response.status_code == 200
    assert response.json()["resolved_at"] is None


def test_update_ticket_not_found(client):
    response = client.patch(
        f"/api/v1/tickets/{uuid.uuid4()}", json={"status": "resolved"}
    )
    assert response.status_code == 404


def test_update_ticket_partial_update_only_changes_given_fields(client):
    created = client.post(
        "/api/v1/tickets", json=make_ticket_payload(priority="low")
    ).json()

    response = client.patch(
        f"/api/v1/tickets/{created['id']}", json={"category": "billing"}
    )
    assert response.status_code == 200

    body = response.json()
    assert body["category"] == "billing"
    assert body["priority"] == "low"  # unchanged
    assert body["status"] == "open"  # unchanged
