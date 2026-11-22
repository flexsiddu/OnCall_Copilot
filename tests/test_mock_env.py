"""Tests proving every mock-environment route works."""

from __future__ import annotations

from tests.conftest import load_scenarios


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["scenarios"] == 10
    assert body["roster_members"] >= 1


def test_list_scenarios(client):
    r = client.get("/monitoring/scenarios")
    assert r.status_code == 200
    scenarios = r.json()
    assert len(scenarios) == 10
    ids = {s["id"] for s in scenarios}
    assert ids == {f"EVAL-{i:03d}" for i in range(1, 11)}
    assert all("name" in s for s in scenarios)


def test_monitoring_routes_per_scenario(client):
    for scenario in load_scenarios():
        sid = scenario["id"]
        # full scenario
        full = client.get(f"/monitoring/scenarios/{sid}")
        assert full.status_code == 200
        assert full.json()["id"] == sid

        alert = client.get(f"/monitoring/scenarios/{sid}/alert")
        assert alert.status_code == 200
        assert alert.json()["service"]
        assert alert.json()["message"]

        logs = client.get(f"/monitoring/scenarios/{sid}/logs")
        assert logs.status_code == 200
        assert isinstance(logs.json(), list) and logs.json()

        metrics = client.get(f"/monitoring/scenarios/{sid}/metrics")
        assert metrics.status_code == 200
        assert isinstance(metrics.json(), list) and metrics.json()

        deploys = client.get(f"/monitoring/scenarios/{sid}/deploys")
        assert deploys.status_code == 200
        assert isinstance(deploys.json(), list) and deploys.json()


def test_unknown_scenario_returns_404(client):
    for path in (
        "/monitoring/scenarios/NOPE",
        "/monitoring/scenarios/NOPE/alert",
        "/monitoring/scenarios/NOPE/logs",
        "/monitoring/scenarios/NOPE/metrics",
        "/monitoring/scenarios/NOPE/deploys",
    ):
        assert client.get(path).status_code == 404


def test_roster_route(client):
    r = client.get("/roster")
    assert r.status_code == 200
    body = r.json()
    assert body["default_on_call_lead"] == "Priya Nair"
    assert any(m["name"] == "Priya Nair" for m in body["members"])


def test_roster_scenario_override(client):
    # Global roster: database on-call engineers are available.
    default = client.get("/roster").json()
    db_oncall = [
        m for m in default["members"] if "database" in m["skills"] and m["on_call"]
    ]
    assert db_oncall and all(m["available"] for m in db_oncall)

    # EVAL-009 override: primary and secondary database on-call are unavailable.
    overridden = client.get("/roster", params={"scenario_id": "EVAL-009"}).json()
    db_oncall = [
        m for m in overridden["members"] if "database" in m["skills"] and m["on_call"]
    ]
    assert db_oncall and all(not m["available"] for m in db_oncall)
    assert overridden["default_on_call_lead"] == "Priya Nair"


def _ticket_payload(**overrides):
    payload = {
        "title": "test ticket",
        "severity": "High",
        "assignee": "Alex Kim",
        "trace_id": "trace-test-1",
    }
    payload.update(overrides)
    return payload


def test_create_ticket(client):
    r = client.post("/tickets", json=_ticket_payload())
    assert r.status_code == 201
    ticket = r.json()
    assert ticket["ticket_id"].startswith("TKT-")
    assert ticket["severity"] == "High"
    assert ticket["status"] == "open"
    assert ticket["created_at"]


def test_ticket_ids_increment(client):
    first = client.post("/tickets", json=_ticket_payload()).json()["ticket_id"]
    second = client.post("/tickets", json=_ticket_payload()).json()["ticket_id"]
    assert first != second


def test_ticket_round_trip_with_diagnosis(client):
    diagnosis = {
        "root_cause_category": "connection_leak_after_deploy",
        "summary": "Latest deploy leaked connections.",
        "confidence": 0.9,
        "evidence": ["log: connection leak suspected"],
        "runbook_id": "db-connection-pool",
        "proposed_actions": [
            {
                "action_type": "restart_instance",
                "target": "api-1",
                "runbook_id": "db-connection-pool",
                "risk_note": "sheds leaked connections",
                "status": "pending",
            }
        ],
    }
    created = client.post(
        "/tickets", json=_ticket_payload(diagnosis=diagnosis)
    ).json()

    fetched = client.get(f"/tickets/{created['ticket_id']}").json()
    assert fetched["diagnosis"]["root_cause_category"] == "connection_leak_after_deploy"
    assert fetched["diagnosis"]["proposed_actions"][0]["action_type"] == "restart_instance"


def test_list_tickets(client):
    client.post("/tickets", json=_ticket_payload())
    client.post("/tickets", json=_ticket_payload())
    r = client.get("/tickets")
    assert r.status_code == 200
    assert len(r.json()) == 2


def test_update_ticket_status(client):
    created = client.post("/tickets", json=_ticket_payload()).json()
    tid = created["ticket_id"]

    updated = client.patch(f"/tickets/{tid}", json={"status": "closed"})
    assert updated.status_code == 200
    assert updated.json()["status"] == "closed"

    fetched = client.get(f"/tickets/{tid}").json()
    assert fetched["status"] == "closed"


def test_unknown_ticket_returns_404(client):
    assert client.get("/tickets/TKT-9999").status_code == 404
    assert client.patch("/tickets/TKT-9999", json={"status": "closed"}).status_code == 404
