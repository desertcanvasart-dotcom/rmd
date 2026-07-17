from pathlib import Path
from io import BytesIO
import base64
import hashlib
import json
import zipfile
import pytest

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app import server
from app.server import app, sessions
from app.google_sheets import GoogleSheetReference
from app.storage import WorkspaceStore
from tests.test_financial import create_financial_pdf, create_financial_workbook
from tests.test_banking import create_bank_csv


client = TestClient(app)


@pytest.fixture(autouse=True)
def isolated_workspace_store(tmp_path: Path, monkeypatch):
    sessions.clear()
    client.cookies.clear()
    server.login_attempts.clear()
    monkeypatch.setattr(server, "workspace_store", WorkspaceStore(tmp_path / "data"))
    yield
    for session in sessions.values():
        session.dataset.close()
    sessions.clear()


def test_security_headers_are_applied():
    response = client.get("/api/health", headers={"X-Request-ID": "test-request-id"})
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-request-id"] == "test-request-id"


def test_public_site_pages_and_application_route_are_available():
    expected = {
        "/": "Your numbers.",
        "/product": "One analytical layer",
        "/walkthrough": "five steps",
        "/docs": "Use the app with confidence",
        "/app": "Agency workspace",
    }
    for path, phrase in expected.items():
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        assert phrase in response.text


def test_connected_view_discovers_safe_record_links_and_aggregate_dimensions():
    travel = (
        b"booking_id,package,revenue,net_profit\n"
        b"B-1,Nile Cruise,1000,300\nB-2,Nile Cruise,800,200\nB-3,Desert Safari,500,50\n"
    )
    service = (
        b"ticket_id,opened_date,status,booking_id,destination\n"
        b"T-1,2026-01-01,Closed,B-1,Nile Cruise\n"
        b"T-2,2026-01-02,Open,B-2,Nile Cruise\n"
    )
    assert client.post(
        "/api/upload", files={"file": ("bookings.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    ).status_code == 200
    assert client.post(
        "/api/upload", files={"file": ("service.csv", service, "text/csv")},
        data={"analysis_mode": "service"},
    ).status_code == 200

    response = client.get("/api/connected-view")
    assert response.status_code == 200
    payload = response.json()
    assert payload["workspace_count"] == 2
    assert payload["mode_count"] == 2
    booking = next(item for item in payload["relationships"] if item["entity"] == "booking")
    assert booking["safe_for_join"] is True
    assert booking["use"] == "record_link"
    assert booking["matched_distinct_values"] == 2
    assert {booking["left_match_percent"], booking["right_match_percent"]} == {66.7, 100.0}
    package = next(item for item in payload["relationships"] if item["entity"] == "package")
    assert package["safe_for_join"] is False
    assert package["use"] == "aggregate_comparison"
    assert package["warning"]


def test_connected_view_does_not_expose_another_users_datasets(monkeypatch):
    monkeypatch.setattr(server, "AUTH_PASSWORD", None)
    monkeypatch.setattr(server, "AUTH_USERS", {"alice": "alice-secret", "bob": "bob-secret"})
    monkeypatch.setattr(server, "AUTH_USER_HASHES", {})
    monkeypatch.setattr(server, "AUTH_SECRET", b"connected-view-secret")
    client.post("/api/auth/login", data={"username": "alice", "password": "alice-secret"})
    client.post(
        "/api/upload", files={"file": ("alice.csv", b"package,revenue,net_profit\nNile,100,20\n", "text/csv")},
        data={"analysis_mode": "travel"},
    )
    client.post("/api/auth/logout")
    client.post("/api/auth/login", data={"username": "bob", "password": "bob-secret"})
    payload = client.get("/api/connected-view").json()
    assert payload["workspace_count"] == 0
    assert payload["relationships"] == []


def test_booking_to_cash_links_verified_booking_ids_without_hiding_unmatched_records():
    travel = (
        b"booking_id,package,revenue,net_profit\n"
        b"B-1,Nile Cruise,1000,300\nB-2,Nile Cruise,800,200\nB-3,Desert Safari,500,50\n"
    )
    payments = (
        b"payment_id,invoice_date,account,booking_id,invoice_amount,amount_paid,outstanding_amount,deposit_required,deposit_paid,refund_amount\n"
        b"P-1,2026-01-01,C-1,B-1,1000,800,200,300,300,0\n"
        b"P-2,2026-01-02,C-2,B-2,800,800,0,200,100,50\n"
        b"P-3,2026-01-03,C-3,B-9,500,0,500,100,0,0\n"
    )
    travel_id = client.post(
        "/api/upload", files={"file": ("travel.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    ).json()["session_id"]
    payments_id = client.post(
        "/api/upload", files={"file": ("payments.csv", payments, "text/csv")},
        data={"analysis_mode": "payments"},
    ).json()["session_id"]

    connected = client.get("/api/connected-view").json()
    booking_insight = next(item for item in connected["insights"] if item["title"] == "Booking to cash")
    assert booking_insight["status"] == "ready"
    assert booking_insight["action"] == {
        "type": "booking_to_cash",
        "travel_workspace_id": travel_id,
        "payments_workspace_id": payments_id,
    }

    response = client.post("/api/connected/booking-to-cash", data={
        "travel_workspace_id": travel_id, "payments_workspace_id": payments_id,
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["linkage"] == {
        "matched_booking_ids": 2,
        "travel_booking_ids": 3,
        "payments_booking_ids": 3,
        "travel_match_percent": 66.7,
        "payments_match_percent": 66.7,
        "unmatched_travel_booking_ids": 1,
        "unmatched_payment_booking_ids": 1,
        "confidence": "medium",
    }
    cards = {item["label"]: item for item in payload["cards"]}
    assert cards["Booked revenue"]["value"] == 1800
    assert cards["Amount collected"]["value"] == 1600
    assert cards["Outstanding"]["value"] == 700
    assert cards["Deposit gap"]["value"] == 200
    assert cards["Refund exposure"]["value"] == 50
    assert payload["table"]["rows"][0][:4] == ["Nile Cruise", 2, 1800, 1600]
    assert payload["warnings"]


def test_booking_to_cash_refuses_low_coverage_join():
    travel = b"booking_id,package,revenue,net_profit\nB-1,Nile,100,20\nB-2,Nile,100,20\nB-3,Nile,100,20\n"
    payments = (
        b"payment_id,invoice_date,account,booking_id,invoice_amount,amount_paid\n"
        b"P-1,2026-01-01,C-1,B-1,100,100\nP-2,2026-01-02,C-2,X-2,100,100\nP-3,2026-01-03,C-3,X-3,100,100\n"
    )
    travel_id = client.post(
        "/api/upload", files={"file": ("travel.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    ).json()["session_id"]
    payments_id = client.post(
        "/api/upload", files={"file": ("payments.csv", payments, "text/csv")},
        data={"analysis_mode": "payments"},
    ).json()["session_id"]
    response = client.post("/api/connected/booking-to-cash", data={
        "travel_workspace_id": travel_id, "payments_workspace_id": payments_id,
    })
    assert response.status_code == 400
    assert "less than 50%" in response.json()["detail"]


def test_profit_after_service_recovery_aggregates_tickets_before_joining_profit():
    travel = (
        b"booking_id,package,revenue,net_profit\n"
        b"B-1,Nile Cruise,1000,300\nB-2,Nile Cruise,800,200\nB-3,Desert Safari,500,50\n"
    )
    service = (
        b"ticket_id,opened_date,status,booking_id,refund_amount,compensation_amount,satisfaction_score,resolution_hours,reopened_count\n"
        b"T-1,2026-01-01,Closed,B-1,100,20,3,10,0\n"
        b"T-2,2026-01-02,Closed,B-1,50,0,4,6,1\n"
        b"T-3,2026-01-03,Closed,B-2,0,30,5,4,0\n"
        b"T-4,2026-01-04,Closed,B-9,40,10,2,20,0\n"
    )
    travel_id = client.post(
        "/api/upload", files={"file": ("travel.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    ).json()["session_id"]
    service_id = client.post(
        "/api/upload", files={"file": ("service.csv", service, "text/csv")},
        data={"analysis_mode": "service"},
    ).json()["session_id"]

    connected = client.get("/api/connected-view").json()
    insight = next(item for item in connected["insights"] if item["title"] == "Profit after service recovery")
    assert insight["status"] == "ready"
    assert insight["action"] == {
        "type": "profit_after_service_recovery",
        "travel_workspace_id": travel_id,
        "service_workspace_id": service_id,
    }

    response = client.post("/api/connected/profit-after-service-recovery", data={
        "travel_workspace_id": travel_id, "service_workspace_id": service_id,
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["linkage"] == {
        "matched_booking_ids": 2,
        "travel_booking_ids": 3,
        "service_booking_ids": 3,
        "travel_match_percent": 66.7,
        "service_match_percent": 66.7,
        "unmatched_travel_booking_ids": 1,
        "unmatched_service_booking_ids": 1,
        "confidence": "medium",
    }
    cards = {item["label"]: item for item in payload["cards"]}
    assert cards["Service tickets"]["value"] == 3
    # B-1 has two tickets, but its 300 profit must be counted only once.
    assert cards["Matched net profit"]["value"] == 500
    assert cards["Recovery cost"]["value"] == 200
    assert cards["Adjusted contribution"]["value"] == 300
    assert cards["Profit consumed"]["value"] == 0.4
    assert cards["Tickets per booking"]["value"] == 1.5
    assert payload["table"]["rows"][0][:7] == ["Nile Cruise", 2, 3, 500, 200, 300, 40.0]
    assert any("unmatched" in warning.lower() for warning in payload["warnings"])


def test_customer_lifetime_economics_links_only_stable_customer_ids():
    travel = (
        b"booking_id,customer_id,package,revenue,net_profit\n"
        b"B-1,C-1,Nile Cruise,1000,300\nB-2,C-1,Nile Cruise,800,200\n"
        b"B-3,C-2,Desert Safari,500,50\nB-4,C-3,Red Sea Diving,700,100\n"
    )
    loyalty = (
        b"customer_id,first_booking_date,last_booking_date,segment,bookings_count,revenue,net_profit,days_since_last_booking\n"
        b"C-1,2024-01-01,2026-06-01,VIP,2,1800,500,30\n"
        b"C-2,2025-03-01,2025-12-01,Standard,1,500,50,200\n"
        b"C-4,2023-02-01,2025-11-01,VIP,3,2000,600,190\n"
    )
    travel_id = client.post(
        "/api/upload", files={"file": ("travel.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    ).json()["session_id"]
    loyalty_id = client.post(
        "/api/upload", files={"file": ("loyalty.csv", loyalty, "text/csv")},
        data={"analysis_mode": "loyalty"},
    ).json()["session_id"]

    connected = client.get("/api/connected-view").json()
    insight = next(item for item in connected["insights"] if item["title"] == "Customer lifetime economics")
    assert insight["status"] == "ready"
    assert insight["action"] == {
        "type": "customer_lifetime_economics",
        "travel_workspace_id": travel_id,
        "loyalty_workspace_id": loyalty_id,
    }
    response = client.post("/api/connected/customer-lifetime-economics", data={
        "travel_workspace_id": travel_id, "loyalty_workspace_id": loyalty_id,
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["linkage"] == {
        "matched_customer_ids": 2,
        "travel_customer_ids": 3,
        "loyalty_customer_ids": 3,
        "travel_match_percent": 66.7,
        "loyalty_match_percent": 66.7,
        "unmatched_travel_customer_ids": 1,
        "unmatched_loyalty_customer_ids": 1,
        "loyalty_unique_percent": 100.0,
        "confidence": "medium",
    }
    cards = {item["label"]: item for item in payload["cards"]}
    assert cards["Matched customers"]["value"] == 2
    assert cards["Current revenue"]["value"] == 2300
    assert cards["Current profit"]["value"] == 550
    assert cards["Lifetime profit"]["value"] == 550
    assert cards["Profit per customer"]["value"] == 275
    assert cards["Repeat-customer rate"]["value"] == 0.5
    assert cards["At-risk customers"]["value"] == 1
    assert payload["table"]["rows"][0][:8] == ["VIP", 1, 2, 1800, 500, 1800, 500, 500]


def test_customer_lifetime_economics_refuses_customer_names_as_join_keys():
    travel = (
        b"booking_id,customer,package,revenue,net_profit\n"
        b"B-1,Alice,Nile,100,20\nB-2,Bob,Nile,100,20\n"
    )
    loyalty = (
        b"customer_id,first_booking_date,last_booking_date,bookings_count,revenue,net_profit\n"
        b"Alice,2025-01-01,2026-01-01,2,100,20\nBob,2025-01-01,2026-01-01,2,100,20\n"
    )
    travel_id = client.post(
        "/api/upload", files={"file": ("travel.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    ).json()["session_id"]
    loyalty_id = client.post(
        "/api/upload", files={"file": ("loyalty.csv", loyalty, "text/csv")},
        data={"analysis_mode": "loyalty"},
    ).json()["session_id"]
    connected = client.get("/api/connected-view").json()
    insight = next(item for item in connected["insights"] if item["title"] == "Customer lifetime economics")
    assert insight["status"] == "needs_connection"
    assert "action" not in insight
    response = client.post("/api/connected/customer-lifetime-economics", data={
        "travel_workspace_id": travel_id, "loyalty_workspace_id": loyalty_id,
    })
    assert response.status_code == 400
    assert "names are not approved" in response.json()["detail"]


def test_acquisition_quality_compares_shared_channels_without_row_joining():
    marketing = (
        b"campaign,date,channel,spend,leads,bookings,revenue\n"
        b"Search,2026-01-01,Google Ads,100,10,4,1000\n"
        b"Partners,2026-01-01,Referral,50,5,2,400\n"
        b"Social,2026-01-01,Meta Ads,200,20,2,500\n"
    )
    crm = (
        b"lead_id,created_date,stage,lead_source,quote_value\n"
        b"L-1,2026-01-02,Won,Google Ads,600\n"
        b"L-2,2026-01-03,Lost,Google Ads,200\n"
        b"L-3,2026-01-04,Won,Referral,400\n"
        b"L-4,2026-01-05,Lost,Direct,100\n"
    )
    marketing_id = client.post(
        "/api/upload", files={"file": ("marketing.csv", marketing, "text/csv")},
        data={"analysis_mode": "marketing"},
    ).json()["session_id"]
    crm_id = client.post(
        "/api/upload", files={"file": ("crm.csv", crm, "text/csv")},
        data={"analysis_mode": "crm"},
    ).json()["session_id"]

    connected = client.get("/api/connected-view").json()
    insight = next(item for item in connected["insights"] if item["title"] == "Acquisition quality")
    assert insight["status"] == "ready"
    assert insight["action"] == {
        "type": "acquisition_quality",
        "marketing_workspace_id": marketing_id,
        "crm_workspace_id": crm_id,
    }

    response = client.post("/api/connected/acquisition-quality", data={
        "marketing_workspace_id": marketing_id, "crm_workspace_id": crm_id,
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["linkage"] == {
        "matched_channels": 2,
        "marketing_channels": 3,
        "crm_channels": 3,
        "marketing_match_percent": 66.7,
        "crm_match_percent": 66.7,
        "unmatched_marketing_channels": 1,
        "unmatched_crm_channels": 1,
        "unmatched_marketing_spend": 200,
        "confidence": "medium",
    }
    cards = {item["label"]: item for item in payload["cards"]}
    assert cards["Shared-channel spend"]["value"] == 150
    assert cards["Marketing-reported leads"]["value"] == 15
    assert cards["Tracked CRM leads"]["value"] == 3
    assert cards["Won CRM leads"]["value"] == 2
    assert cards["CRM conversion rate"]["value"] == pytest.approx(2 / 3)
    assert cards["Cost per tracked lead"]["value"] == 50
    assert cards["Cost per won lead"]["value"] == 75
    assert cards["Attributed revenue"]["value"] == 1400
    assert cards["ROAS"]["value"] == pytest.approx(1400 / 150)
    assert cards["CRM / marketing leads"]["value"] == 0.2
    assert cards["Pipeline value"]["value"] == 1200
    assert cards["Won value"]["value"] == 1000
    assert payload["table"]["rows"][0] == ["Google Ads", 100, 10, 2, 1, 50.0, 100, 1000, 10, -8]
    assert any("channel-level" in warning for warning in payload["warnings"])
    assert any("unmatched" in warning.lower() for warning in payload["warnings"])


def test_acquisition_quality_refuses_low_channel_coverage():
    marketing = (
        b"campaign,date,channel,spend,leads\n"
        b"One,2026-01-01,Google Ads,100,10\n"
        b"Two,2026-01-01,Meta Ads,100,10\n"
        b"Three,2026-01-01,Referral,100,10\n"
    )
    crm = (
        b"lead_id,created_date,stage,lead_source\n"
        b"L-1,2026-01-02,Won,Google Ads\n"
        b"L-2,2026-01-03,Lost,Direct\n"
        b"L-3,2026-01-04,Lost,Travel Fair\n"
    )
    marketing_id = client.post(
        "/api/upload", files={"file": ("marketing.csv", marketing, "text/csv")},
        data={"analysis_mode": "marketing"},
    ).json()["session_id"]
    crm_id = client.post(
        "/api/upload", files={"file": ("crm.csv", crm, "text/csv")},
        data={"analysis_mode": "crm"},
    ).json()["session_id"]

    connected = client.get("/api/connected-view").json()
    insight = next(item for item in connected["insights"] if item["title"] == "Acquisition quality")
    assert insight["status"] == "needs_connection"
    assert "action" not in insight
    response = client.post("/api/connected/acquisition-quality", data={
        "marketing_workspace_id": marketing_id, "crm_workspace_id": crm_id,
    })
    assert response.status_code == 400
    assert "Fewer than 50%" in response.json()["detail"]


def test_acquisition_to_realized_revenue_compares_channel_aggregates():
    marketing = (
        b"campaign,date,channel,spend,leads,bookings,revenue\n"
        b"Search,2026-01-01,Google Ads,100,10,4,1000\n"
        b"Partners,2026-01-01,Referral,50,5,2,400\n"
        b"Social,2026-01-01,Meta Ads,200,20,2,500\n"
    )
    travel = (
        b"booking_id,booking_date,lead_source,status,package,revenue,net_profit,pax\n"
        b"B-1,2026-01-02,Google Ads,Confirmed,Nile,700,200,2\n"
        b"B-2,2026-01-03,Google Ads,Cancelled,Cairo,300,50,1\n"
        b"B-3,2026-01-04,Referral,Confirmed,Desert,400,100,2\n"
        b"B-4,2026-01-05,Direct,Confirmed,Red Sea,500,120,2\n"
    )
    marketing_id = client.post(
        "/api/upload", files={"file": ("marketing.csv", marketing, "text/csv")},
        data={"analysis_mode": "marketing"},
    ).json()["session_id"]
    travel_id = client.post(
        "/api/upload", files={"file": ("travel.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    ).json()["session_id"]

    connected = client.get("/api/connected-view").json()
    insight = next(item for item in connected["insights"] if item["title"] == "Acquisition to realized revenue")
    assert insight["status"] == "ready"
    assert insight["action"] == {
        "type": "acquisition_to_realized_revenue",
        "marketing_workspace_id": marketing_id,
        "travel_workspace_id": travel_id,
    }

    response = client.post("/api/connected/acquisition-to-realized-revenue", data={
        "marketing_workspace_id": marketing_id, "travel_workspace_id": travel_id,
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["linkage"] == {
        "matched_channels": 2,
        "marketing_channels": 3,
        "travel_channels": 3,
        "marketing_match_percent": 66.7,
        "travel_match_percent": 66.7,
        "unmatched_marketing_channels": 1,
        "unmatched_travel_channels": 1,
        "unmatched_marketing_spend": 200,
        "unmatched_travel_revenue": 500,
        "confidence": "medium",
    }
    cards = {item["label"]: item for item in payload["cards"]}
    assert cards["Shared-channel spend"]["value"] == 150
    assert cards["Marketing bookings"]["value"] == 6
    assert cards["Travel bookings"]["value"] == 3
    assert cards["Marketing-attributed revenue"]["value"] == 1400
    assert cards["Travel revenue"]["value"] == 1400
    assert cards["Travel net profit"]["value"] == 350
    assert cards["Observed profit after spend"]["value"] == 200
    assert cards["Marketing ROAS"]["value"] == pytest.approx(1400 / 150)
    assert cards["Travel revenue / spend"]["value"] == pytest.approx(1400 / 150)
    assert cards["Travel profit / spend"]["value"] == pytest.approx(350 / 150)
    assert cards["Travel contribution margin"]["value"] == 0.25
    assert cards["Cost per Travel booking"]["value"] == 50
    assert cards["Travel / marketing bookings"]["value"] == 0.5
    assert cards["Travel / attributed revenue"]["value"] == 1
    assert cards["Passengers"]["value"] == 5
    assert payload["table"]["rows"][0] == [
        "Google Ads", 100, 4, 2, 1000, 1000, 250, 10, 25.0, -2, 0, 150,
    ]
    assert any("not customer or booking attribution" in warning for warning in payload["warnings"])


def test_acquisition_to_realized_revenue_refuses_low_channel_coverage():
    marketing = (
        b"campaign,date,channel,spend\n"
        b"One,2026-01-01,Google Ads,100\n"
        b"Two,2026-01-01,Meta Ads,100\n"
        b"Three,2026-01-01,Referral,100\n"
    )
    travel = (
        b"booking_id,lead_source,package,revenue,net_profit\n"
        b"B-1,Google Ads,Nile,100,20\n"
        b"B-2,Direct,Cairo,100,20\n"
        b"B-3,Travel Fair,Desert,100,20\n"
    )
    marketing_id = client.post(
        "/api/upload", files={"file": ("marketing.csv", marketing, "text/csv")},
        data={"analysis_mode": "marketing"},
    ).json()["session_id"]
    travel_id = client.post(
        "/api/upload", files={"file": ("travel.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    ).json()["session_id"]

    connected = client.get("/api/connected-view").json()
    insight = next(item for item in connected["insights"] if item["title"] == "Acquisition to realized revenue")
    assert insight["status"] == "needs_connection"
    assert "action" not in insight
    response = client.post("/api/connected/acquisition-to-realized-revenue", data={
        "marketing_workspace_id": marketing_id, "travel_workspace_id": travel_id,
    })
    assert response.status_code == 400
    assert "Fewer than 50%" in response.json()["detail"]


def test_capacity_adjusted_package_performance_uses_latest_product_snapshot():
    travel = (
        b"booking_id,package,status,revenue,net_profit,pax\n"
        b"B-1,Nile Cruise,Confirmed,1000,300,3\n"
        b"B-2,Nile Cruise,Confirmed,800,200,2\n"
        b"B-3,Desert Safari,Confirmed,500,50,2\n"
        b"B-4,Cairo,Confirmed,400,40,1\n"
    )
    inventory = (
        b"inventory_id,snapshot_date,product,capacity_units,booked_units,committed_units,available_units,expired_units,commitment_cost\n"
        b"I-OLD,2025-12-01,Nile Cruise,90,50,70,40,4,700\n"
        b"I-1,2026-01-01,Nile Cruise,100,60,80,40,5,800\n"
        b"I-2,2026-01-01,Desert Safari,50,20,40,30,10,400\n"
        b"I-3,2026-01-01,Red Sea Diving,30,10,20,20,3,300\n"
    )
    travel_id = client.post(
        "/api/upload", files={"file": ("travel.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    ).json()["session_id"]
    inventory_id = client.post(
        "/api/upload", files={"file": ("inventory.csv", inventory, "text/csv")},
        data={"analysis_mode": "inventory"},
    ).json()["session_id"]

    connected = client.get("/api/connected-view").json()
    insight = next(
        item for item in connected["insights"] if item["title"] == "Capacity-adjusted package performance"
    )
    assert insight["status"] == "ready"
    assert insight["action"] == {
        "type": "capacity_adjusted_package_performance",
        "travel_workspace_id": travel_id,
        "inventory_workspace_id": inventory_id,
    }

    response = client.post("/api/connected/capacity-adjusted-package-performance", data={
        "travel_workspace_id": travel_id, "inventory_workspace_id": inventory_id,
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["linkage"] == {
        "matched_packages": 2,
        "travel_packages": 3,
        "inventory_packages": 3,
        "travel_match_percent": 66.7,
        "inventory_match_percent": 66.7,
        "unmatched_travel_packages": 1,
        "unmatched_inventory_packages": 1,
        "unmatched_travel_revenue": 400,
        "unmatched_inventory_capacity": 30,
        "latest_inventory_snapshot": "2026-01-01",
        "confidence": "medium",
    }
    cards = {item["label"]: item for item in payload["cards"]}
    assert cards["Travel bookings"]["value"] == 3
    assert cards["Travel revenue"]["value"] == 2300
    assert cards["Travel net profit"]["value"] == 550
    assert cards["Capacity units"]["value"] == 150
    assert cards["Booked units"]["value"] == 80
    assert cards["Available units"]["value"] == 70
    assert cards["Capacity utilization"]["value"] == pytest.approx(80 / 150)
    assert cards["Committed units"]["value"] == 120
    assert cards["Expired units"]["value"] == 15
    assert cards["Expiry rate"]["value"] == 0.1
    assert cards["Commitment cost"]["value"] == 1200
    assert cards["Profit per capacity unit"]["value"] == pytest.approx(550 / 150)
    assert cards["Profit per booked unit"]["value"] == pytest.approx(550 / 80)
    assert cards["Commitment coverage"]["value"] == pytest.approx(550 / 1200)
    assert cards["Profit less commitment"]["value"] == -650
    assert payload["table"]["rows"][0] == [
        "Nile Cruise", 2, 1800, 500, 100, 60, 60.0, 40, 5, 5.0, 800, 5, 0.62, -300,
    ]
    assert any("latest Inventory snapshot" in warning for warning in payload["warnings"])


def test_capacity_adjusted_package_performance_refuses_low_package_coverage():
    travel = (
        b"booking_id,package,revenue,net_profit\n"
        b"B-1,Nile,100,20\nB-2,Cairo,100,20\nB-3,Desert,100,20\n"
    )
    inventory = (
        b"inventory_id,snapshot_date,product,capacity_units,booked_units\n"
        b"I-1,2026-01-01,Nile,10,5\nI-2,2026-01-01,Red Sea,10,5\nI-3,2026-01-01,Alexandria,10,5\n"
    )
    travel_id = client.post(
        "/api/upload", files={"file": ("travel.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    ).json()["session_id"]
    inventory_id = client.post(
        "/api/upload", files={"file": ("inventory.csv", inventory, "text/csv")},
        data={"analysis_mode": "inventory"},
    ).json()["session_id"]

    connected = client.get("/api/connected-view").json()
    insight = next(
        item for item in connected["insights"] if item["title"] == "Capacity-adjusted package performance"
    )
    assert insight["status"] == "needs_connection"
    assert "action" not in insight
    response = client.post("/api/connected/capacity-adjusted-package-performance", data={
        "travel_workspace_id": travel_id, "inventory_workspace_id": inventory_id,
    })
    assert response.status_code == 400
    assert "Fewer than 50%" in response.json()["detail"]


def test_supplier_and_capacity_risk_combines_reliability_with_latest_capacity():
    supplier = (
        b"transaction_id,date,supplier,payment_status,purchase_amount,late_deliveries,total_deliveries,service_failures,quality_score,revenue_supported\n"
        b"T-1,2026-01-01,Alpha Beds,Unpaid,1000,2,10,1,4.2,3000\n"
        b"T-2,2026-01-02,Alpha Beds,Paid,500,0,5,0,4.6,1500\n"
        b"T-3,2026-01-02,Beta Air,Paid,800,0,10,0,4.8,2500\n"
        b"T-4,2026-01-03,Gamma Tours,Pending,400,1,4,1,3.0,800\n"
    )
    inventory = (
        b"inventory_id,snapshot_date,product,supplier,capacity_units,booked_units,committed_units,available_units,expired_units,commitment_cost\n"
        b"I-OLD,2025-12-01,Rooms,Alpha Beds,80,60,70,20,3,700\n"
        b"I-1,2026-01-01,Rooms,Alpha Beds,100,50,80,50,5,800\n"
        b"I-2,2026-01-01,Flights,Beta Air,100,90,90,10,2,900\n"
        b"I-3,2026-01-01,Tours,Delta Tours,50,10,40,40,10,500\n"
    )
    supplier_id = client.post(
        "/api/upload", files={"file": ("supplier.csv", supplier, "text/csv")},
        data={"analysis_mode": "supplier"},
    ).json()["session_id"]
    inventory_id = client.post(
        "/api/upload", files={"file": ("inventory.csv", inventory, "text/csv")},
        data={"analysis_mode": "inventory"},
    ).json()["session_id"]

    connected = client.get("/api/connected-view").json()
    insight = next(item for item in connected["insights"] if item["title"] == "Supplier and capacity risk")
    assert insight["status"] == "ready"
    assert insight["action"] == {
        "type": "supplier_and_capacity_risk",
        "supplier_workspace_id": supplier_id,
        "inventory_workspace_id": inventory_id,
    }

    response = client.post("/api/connected/supplier-and-capacity-risk", data={
        "supplier_workspace_id": supplier_id, "inventory_workspace_id": inventory_id,
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["linkage"] == {
        "matched_suppliers": 2,
        "supplier_records": 3,
        "inventory_suppliers": 3,
        "supplier_match_percent": 66.7,
        "inventory_match_percent": 66.7,
        "unmatched_supplier_records": 1,
        "unmatched_inventory_suppliers": 1,
        "unmatched_supplier_spend": 400,
        "unmatched_inventory_capacity": 50,
        "latest_inventory_snapshot": "2026-01-01",
        "confidence": "medium",
    }
    cards = {item["label"]: item for item in payload["cards"]}
    assert cards["Supplier spend"]["value"] == 2300
    assert cards["Outstanding payments"]["value"] == 1000
    assert cards["Unpaid spend share"]["value"] == pytest.approx(1000 / 2300)
    assert cards["On-time delivery rate"]["value"] == 0.92
    assert cards["Service-failure rate"]["value"] == 0.04
    assert cards["Capacity units"]["value"] == 200
    assert cards["Booked units"]["value"] == 140
    assert cards["Available units"]["value"] == 60
    assert cards["Capacity utilization"]["value"] == 0.7
    assert cards["Expired units"]["value"] == 7
    assert cards["Expiry rate"]["value"] == 0.035
    assert cards["Commitment cost"]["value"] == 1700
    assert cards["Capacity-weighted risk"]["value"] == pytest.approx((28.3333333333 + 2.4) / 2)
    assert payload["table"]["rows"][0] == [
        "Alpha Beds", 1500, 1000, 86.7, 6.7, 4.4, 100, 50, 50.0, 50, 5, 5.0, 800, 28.3,
    ]
    assert any("diagnostic risk score" in warning for warning in payload["warnings"])


def test_supplier_and_capacity_risk_refuses_low_supplier_coverage():
    supplier = (
        b"transaction_id,date,supplier,purchase_amount\n"
        b"T-1,2026-01-01,Alpha,100\nT-2,2026-01-01,Beta,100\nT-3,2026-01-01,Gamma,100\n"
    )
    inventory = (
        b"inventory_id,snapshot_date,product,supplier,capacity_units,booked_units\n"
        b"I-1,2026-01-01,Rooms,Alpha,10,5\nI-2,2026-01-01,Flights,Delta,10,5\nI-3,2026-01-01,Tours,Epsilon,10,5\n"
    )
    supplier_id = client.post(
        "/api/upload", files={"file": ("supplier.csv", supplier, "text/csv")},
        data={"analysis_mode": "supplier"},
    ).json()["session_id"]
    inventory_id = client.post(
        "/api/upload", files={"file": ("inventory.csv", inventory, "text/csv")},
        data={"analysis_mode": "inventory"},
    ).json()["session_id"]

    connected = client.get("/api/connected-view").json()
    insight = next(item for item in connected["insights"] if item["title"] == "Supplier and capacity risk")
    assert insight["status"] == "needs_connection"
    assert "action" not in insight
    response = client.post("/api/connected/supplier-and-capacity-risk", data={
        "supplier_workspace_id": supplier_id, "inventory_workspace_id": inventory_id,
    })
    assert response.status_code == 400
    assert "Fewer than 50%" in response.json()["detail"]


def test_price_realization_and_contribution_uses_confirmed_unit_weighted_pricing():
    pricing = (
        b"pricing_id,date,product,booking_status,list_price,quoted_price,selling_price,units,revenue,variable_cost,net_profit,competitor_price\n"
        b"P-1,2026-01-01,Nile Cruise,Confirmed,500,480,450,2,900,600,300,460\n"
        b"P-2,2026-01-02,Nile Cruise,Confirmed,500,470,400,1,400,300,100,450\n"
        b"P-X,2026-01-03,Nile Cruise,Cancelled,500,450,350,10,3500,3000,500,440\n"
        b"P-3,2026-01-02,Desert Safari,Confirmed,300,290,270,2,540,440,100,280\n"
        b"P-4,2026-01-02,Red Sea Diving,Confirmed,400,390,380,1,380,300,80,390\n"
    )
    travel = (
        b"booking_id,package,revenue,net_profit,pax\n"
        b"B-1,Nile Cruise,1000,300,2\nB-2,Nile Cruise,800,200,1\n"
        b"B-3,Desert Safari,600,120,2\nB-4,Cairo,500,80,1\n"
    )
    pricing_id = client.post(
        "/api/upload", files={"file": ("pricing.csv", pricing, "text/csv")},
        data={"analysis_mode": "pricing"},
    ).json()["session_id"]
    travel_id = client.post(
        "/api/upload", files={"file": ("travel.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    ).json()["session_id"]

    connected = client.get("/api/connected-view").json()
    insight = next(item for item in connected["insights"] if item["title"] == "Price realization and contribution")
    assert insight["status"] == "ready"
    assert insight["action"] == {
        "type": "price_realization_and_contribution",
        "pricing_workspace_id": pricing_id,
        "travel_workspace_id": travel_id,
    }

    response = client.post("/api/connected/price-realization-and-contribution", data={
        "pricing_workspace_id": pricing_id, "travel_workspace_id": travel_id,
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["linkage"] == {
        "matched_packages": 2,
        "pricing_products": 3,
        "travel_packages": 3,
        "pricing_match_percent": 66.7,
        "travel_match_percent": 66.7,
        "unmatched_pricing_products": 1,
        "unmatched_travel_packages": 1,
        "unmatched_pricing_selling_value": 380,
        "unmatched_travel_revenue": 500,
        "confidence": "medium",
    }
    cards = {item["label"]: item for item in payload["cards"]}
    assert cards["Pricing units"]["value"] == 5
    assert cards["List value"]["value"] == 2100
    assert cards["Selling value"]["value"] == 1840
    assert cards["Average selling price"]["value"] == 368
    assert cards["Price realization"]["value"] == pytest.approx(1840 / 2100)
    assert cards["Pricing leakage"]["value"] == 260
    assert cards["Weighted discount rate"]["value"] == pytest.approx(260 / 2100)
    assert cards["Pricing revenue"]["value"] == 1840
    assert cards["Travel bookings"]["value"] == 3
    assert cards["Travel revenue"]["value"] == 2400
    assert cards["Travel net profit"]["value"] == 620
    assert cards["Travel margin"]["value"] == pytest.approx(620 / 2400)
    assert cards["Travel revenue per pricing unit"]["value"] == 480
    assert cards["Travel profit per pricing unit"]["value"] == 124
    assert cards["Revenue gap"]["value"] == 560
    assert cards["Contribution gap"]["value"] == 120
    assert cards["Price vs competitor"]["value"] == pytest.approx(-90 / 1930)
    assert cards["Passengers"]["value"] == 5
    assert payload["table"]["rows"][0] == [
        "Nile Cruise", 3, 500, 433.33, 86.7, 200, 1300, 2, 1800, 500, 27.8, 500, 400, 100, -5.1,
    ]
    assert any("confirmed pricing rows" in warning for warning in payload["warnings"])


def test_price_realization_and_contribution_refuses_low_package_coverage():
    pricing = (
        b"pricing_id,date,product,list_price,selling_price,units\n"
        b"P-1,2026-01-01,Nile,100,90,1\nP-2,2026-01-01,Red Sea,100,90,1\n"
        b"P-3,2026-01-01,Alexandria,100,90,1\n"
    )
    travel = (
        b"booking_id,package,revenue,net_profit\n"
        b"B-1,Nile,100,20\nB-2,Cairo,100,20\nB-3,Desert,100,20\n"
    )
    pricing_id = client.post(
        "/api/upload", files={"file": ("pricing.csv", pricing, "text/csv")},
        data={"analysis_mode": "pricing"},
    ).json()["session_id"]
    travel_id = client.post(
        "/api/upload", files={"file": ("travel.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    ).json()["session_id"]

    connected = client.get("/api/connected-view").json()
    insight = next(item for item in connected["insights"] if item["title"] == "Price realization and contribution")
    assert insight["status"] == "needs_connection"
    assert "action" not in insight
    response = client.post("/api/connected/price-realization-and-contribution", data={
        "pricing_workspace_id": pricing_id, "travel_workspace_id": travel_id,
    })
    assert response.status_code == 400
    assert "Fewer than 50%" in response.json()["detail"]


def test_connected_executive_synthesis_prioritizes_verified_cash_constraint():
    travel = (
        b"booking_id,package,revenue,net_profit\n"
        b"B-1,Nile Cruise,1000,300\nB-2,Desert Safari,1000,200\n"
    )
    payments = (
        b"payment_id,invoice_date,account,booking_id,invoice_amount,amount_paid\n"
        b"P-1,2026-01-01,C-1,B-1,1000,200\n"
        b"P-2,2026-01-02,C-2,B-2,1000,400\n"
    )
    client.post(
        "/api/upload", files={"file": ("travel.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    )
    client.post(
        "/api/upload", files={"file": ("payments.csv", payments, "text/csv")},
        data={"analysis_mode": "payments"},
    )

    response = client.post("/api/connected/executive-synthesis")
    assert response.status_code == 200
    payload = response.json()
    assert payload["analysis"] == "connected_executive_synthesis"
    assert payload["readiness"] == {
        "completed_analyses": 1,
        "total_analyses": 8,
        "coverage_percent": 12.5,
        "datasets": 2,
        "business_aspects": 2,
        "relationships": 1,
        "failed_analyses": 0,
    }
    assert payload["constraint"]["primary"] == "Cash"
    assert payload["constraint"]["title"] == "Collections are the primary cash constraint"
    assert payload["constraint"]["classification"] == "Operational evidence"
    assert payload["findings"][0]["pillar"] == "Cash"
    assert payload["findings"][0]["severity"] == "high"
    assert "30.0%" in payload["findings"][0]["evidence"]
    cards = {item["label"]: item for item in payload["cards"]}
    assert cards["Collection rate"]["value"] == 0.3
    assert cards["Outstanding"]["value"] == 1400
    assert cards["Collection rate"]["source"] == "Booking to Cash"
    assert payload["pillars"] == [
        {"name": "Demand", "status": "not_available", "finding_count": 0,
         "summary": "No verified connected signal is available for this pillar."},
        {"name": "Margin", "status": "not_available", "finding_count": 0,
         "summary": "No verified connected signal is available for this pillar."},
        {"name": "Cash", "status": "high", "finding_count": 1,
         "summary": payload["findings"][0]["evidence"]},
        {"name": "Operations", "status": "not_available", "finding_count": 0,
         "summary": "No verified connected signal is available for this pillar."},
    ]
    assert len(payload["source_analyses"]) == 1
    assert payload["source_analyses"][0]["analysis"] == "booking_to_cash"
    assert payload["source_analyses"][0]["action"]["type"] == "booking_to_cash"
    assert len(payload["gaps"]) == 7
    assert "opaque blended health score" in payload["methodology"]["priority"]


def test_connected_executive_synthesis_exposes_failed_eligible_analysis():
    travel = b"booking_id,package,revenue,net_profit\nB-1,Nile,100,20\nB-2,Cairo,100,20\n"
    payments = (
        b"payment_id,invoice_date,account,booking_id\n"
        b"P-1,2026-01-01,C-1,B-1\nP-2,2026-01-02,C-2,B-2\n"
    )
    client.post(
        "/api/upload", files={"file": ("travel.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    )
    client.post(
        "/api/upload", files={"file": ("payments.csv", payments, "text/csv")},
        data={"analysis_mode": "payments"},
    )

    payload = client.post("/api/connected/executive-synthesis").json()
    assert payload["readiness"]["completed_analyses"] == 0
    assert payload["readiness"]["failed_analyses"] == 1
    assert payload["constraint"]["primary"] == "Not determined"
    failed = next(item for item in payload["gaps"] if item["status"] == "calculation_failed")
    assert failed["title"] == "Booking to cash"
    assert "payment amount" in failed["reason"]


def test_connected_executive_snapshot_history_comparison_and_pdf_export():
    travel = (
        b"booking_id,package,revenue,net_profit\n"
        b"B-1,Nile Cruise,1000,300\nB-2,Desert Safari,1000,200\n"
    )
    payments = (
        b"payment_id,invoice_date,account,booking_id,invoice_amount,amount_paid\n"
        b"P-1,2026-01-01,C-1,B-1,1000,200\n"
        b"P-2,2026-01-02,C-2,B-2,1000,400\n"
    )
    client.post(
        "/api/upload", files={"file": ("travel.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    )
    client.post(
        "/api/upload", files={"file": ("payments.csv", payments, "text/csv")},
        data={"analysis_mode": "payments"},
    )

    created = client.post(
        "/api/connected/executive-snapshots", data={"name": "July board baseline"},
    )
    assert created.status_code == 200
    snapshot = created.json()
    assert snapshot["name"] == "July board baseline"
    assert snapshot["primary_constraint"] == "Cash"
    assert snapshot["completed_analyses"] == 1
    assert snapshot["payload"]["constraint"]["primary"] == "Cash"

    duplicate = client.post(
        "/api/connected/executive-snapshots", data={"name": "JULY BOARD BASELINE"},
    )
    assert duplicate.status_code == 409
    listed = client.get("/api/connected/executive-snapshots").json()["snapshots"]
    assert len(listed) == 1
    assert "payload" not in listed[0]
    assert listed[0]["coverage_percent"] == 12.5
    fetched = client.get(f"/api/connected/executive-snapshots/{snapshot['id']}")
    assert fetched.status_code == 200

    compared = client.post(
        "/api/connected/executive-comparison",
        data={"baseline_snapshot_id": snapshot["id"]},
    )
    assert compared.status_code == 200
    comparison = compared.json()
    assert comparison["baseline"]["name"] == "July board baseline"
    assert comparison["comparison"]["name"] == "Current connected view"
    assert comparison["result"]["constraint"]["changed"] is False
    assert all(item["delta"] == 0 for item in comparison["result"]["metric_changes"])
    assert "same label and source analysis" in comparison["result"]["methodology"]

    exported = client.post(
        "/api/connected/executive-synthesis/pdf", data={"snapshot_id": snapshot["id"]},
    )
    assert exported.status_code == 200
    assert exported.headers["content-type"] == "application/pdf"
    assert "july-board-baseline.pdf" in exported.headers["content-disposition"]
    assert exported.content.startswith(b"%PDF")
    assert len(exported.content) > 5_000

    deleted = client.delete(f"/api/connected/executive-snapshots/{snapshot['id']}")
    assert deleted.status_code == 200
    assert client.get(f"/api/connected/executive-snapshots/{snapshot['id']}").status_code == 404


def test_recurring_executive_synthesis_refreshes_and_issues_bounded_pdf_link():
    travel = (
        b"booking_id,package,revenue,net_profit\n"
        b"B-1,Nile Cruise,1000,300\nB-2,Desert Safari,1000,200\n"
    )
    payments = (
        b"payment_id,invoice_date,account,booking_id,invoice_amount,amount_paid\n"
        b"P-1,2026-01-01,C-1,B-1,1000,200\n"
        b"P-2,2026-01-02,C-2,B-2,1000,400\n"
    )
    client.post(
        "/api/upload", files={"file": ("travel.csv", travel, "text/csv")},
        data={"analysis_mode": "travel"},
    )
    client.post(
        "/api/upload", files={"file": ("payments.csv", payments, "text/csv")},
        data={"analysis_mode": "payments"},
    )

    created = client.post("/api/connected/executive-schedules", data={
        "name": "Weekly management pack", "cadence": "weekly",
        "time_of_day": "09:00", "timezone": "UTC", "weekday": "0",
        "enabled": "true", "expires_in_days": "1", "max_downloads": "1",
        "approval_required": "false",
    })
    assert created.status_code == 200
    schedule = created.json()
    assert schedule["name"] == "Weekly management pack"
    assert schedule["cadence"] == "weekly"
    assert schedule["enabled"] is True
    assert schedule["next_run_at"] is not None
    assert schedule["last_status"] == "never_run"

    duplicate = client.post("/api/connected/executive-schedules", data={
        "name": "WEEKLY MANAGEMENT PACK", "cadence": "weekly",
        "time_of_day": "09:00", "timezone": "UTC", "weekday": "0",
    })
    assert duplicate.status_code == 409
    listed = client.get("/api/connected/executive-schedules").json()["schedules"]
    assert len(listed) == 1

    run = client.post(
        "/api/connected/executive-schedules/run", data={"schedule_id": schedule["id"]},
    )
    assert run.status_code == 200
    run_payload = run.json()
    assert run_payload["schedule"]["last_status"] == "success"
    assert run_payload["schedule"]["run_count"] == 1
    assert run_payload["schedule"]["latest_snapshot_id"]
    assert run_payload["schedule"]["latest_delivery_id"]
    assert run_payload["synthesis"]["constraint"]["primary"] == "Cash"
    assert run_payload["url_path"].startswith("/shared/executive/")
    snapshots = client.get("/api/connected/executive-snapshots").json()["snapshots"]
    assert len(snapshots) == 1
    assert snapshots[0]["name"].startswith("Weekly management pack - ")

    first_download = client.get(run_payload["url_path"])
    assert first_download.status_code == 200
    assert first_download.headers["content-type"] == "application/pdf"
    assert first_download.content.startswith(b"%PDF")
    assert client.get(run_payload["url_path"]).status_code == 404

    paused = client.post("/api/connected/executive-schedules/toggle", data={
        "schedule_id": schedule["id"], "enabled": "false",
    })
    assert paused.status_code == 200
    assert paused.json()["enabled"] is False
    assert paused.json()["next_run_at"] is None

    delivery = server.workspace_store.list_executive_deliveries("local", schedule["id"])[0]
    artifact = Path(delivery["artifact_path"])
    assert artifact.exists()
    deleted = client.delete(f"/api/connected/executive-schedules/{schedule['id']}")
    assert deleted.status_code == 200
    assert not artifact.exists()
    assert client.get("/api/connected/executive-schedules").json()["schedules"] == []


def test_recurring_executive_synthesis_can_email_its_secure_link(monkeypatch):
    settings = server.SMTPSettings(
        host="smtp.example.test", port=587, from_address="reports@example.test",
        public_base_url="https://reports.example.test",
    )
    monkeypatch.setattr(
        server.SMTPSettings, "from_env", classmethod(lambda cls: settings),
    )
    sent = []
    monkeypatch.setattr(
        server, "send_report_email",
        lambda smtp, recipient, name, url, days, downloads:
        sent.append((smtp, recipient, name, url, days, downloads)),
    )
    created = client.post("/api/connected/executive-schedules", data={
        "name": "Monthly owners pack", "cadence": "monthly",
        "time_of_day": "08:30", "timezone": "UTC", "day_of_month": "5",
        "recipient": "owner@example.test", "expires_in_days": "7",
        "max_downloads": "4", "approval_required": "false",
    })
    assert created.status_code == 200
    schedule = created.json()
    assert schedule["recipient"] == "owner@example.test"
    assert schedule["public_base_url"] == "https://reports.example.test"

    run = client.post(
        "/api/connected/executive-schedules/run", data={"schedule_id": schedule["id"]},
    )
    assert run.status_code == 200
    assert len(sent) == 1
    assert sent[0][1:] == (
        "owner@example.test", "Monthly owners pack",
        f"https://reports.example.test{run.json()['url_path']}", 7, 4,
    )


def test_executive_approval_gate_records_decisions_before_release():
    created = client.post("/api/connected/executive-schedules", data={
        "name": "Board approval pack", "cadence": "monthly",
        "time_of_day": "09:00", "timezone": "UTC", "day_of_month": "1",
        "expires_in_days": "7", "max_downloads": "3",
    })
    assert created.status_code == 200
    schedule = created.json()
    assert schedule["approval_required"] is True

    run = client.post(
        "/api/connected/executive-schedules/run", data={"schedule_id": schedule["id"]},
    )
    assert run.status_code == 200
    assert run.json()["url_path"] is None
    assert run.json()["schedule"]["last_status"] == "awaiting_approval"
    snapshot_id = run.json()["schedule"]["latest_snapshot_id"]
    snapshot = client.get(f"/api/connected/executive-snapshots/{snapshot_id}").json()
    assert snapshot["review_status"] == "draft"
    assert snapshot["origin_schedule_id"] == schedule["id"]
    assert snapshot["review_events"] == []
    assert client.post(
        f"/api/connected/executive-snapshots/{snapshot_id}/release",
    ).status_code == 409
    assert client.post(
        f"/api/connected/executive-snapshots/{snapshot_id}/review",
        data={"action": "approve"},
    ).status_code == 409

    submitted = client.post(
        f"/api/connected/executive-snapshots/{snapshot_id}/review",
        data={"action": "submit"},
    )
    assert submitted.status_code == 200
    assert submitted.json()["review_status"] == "in_review"
    assert client.post(
        f"/api/connected/executive-snapshots/{snapshot_id}/review",
        data={"action": "reject"},
    ).status_code == 400
    rejected = client.post(
        f"/api/connected/executive-snapshots/{snapshot_id}/review",
        data={"action": "reject", "note": "Collection evidence needs reconciliation."},
    )
    assert rejected.status_code == 200
    assert rejected.json()["review_status"] == "rejected"
    assert rejected.json()["review_note"] == "Collection evidence needs reconciliation."
    assert client.post(
        f"/api/connected/executive-snapshots/{snapshot_id}/review",
        data={"action": "submit"},
    ).json()["review_status"] == "in_review"
    approved = client.post(
        f"/api/connected/executive-snapshots/{snapshot_id}/review",
        data={"action": "approve", "note": "Reconciled and approved for the board."},
    )
    assert approved.status_code == 200
    assert approved.json()["review_status"] == "approved"
    assert approved.json()["reviewed_by"] == "local"
    assert approved.json()["approved_at"] is not None
    assert [event["to_status"] for event in approved.json()["review_events"]] == [
        "in_review", "rejected", "in_review", "approved",
    ]

    released = client.post(f"/api/connected/executive-snapshots/{snapshot_id}/release")
    assert released.status_code == 200
    assert released.json()["released"] is True
    assert released.json()["url_path"].startswith("/shared/executive/")
    released_url = released.json()["url_path"]
    download = client.get(released_url)
    assert download.status_code == 200
    assert download.content.startswith(b"%PDF")
    refreshed_schedule = client.get("/api/connected/executive-schedules").json()["schedules"][0]
    assert refreshed_schedule["last_status"] == "success"
    assert refreshed_schedule["run_count"] == 1

    reopened = client.post(
        f"/api/connected/executive-snapshots/{snapshot_id}/review",
        data={"action": "reopen", "note": "Material source data changed."},
    )
    assert reopened.status_code == 200
    assert reopened.json()["review_status"] == "in_review"
    assert client.get(released_url).status_code == 404
    assert client.post(
        f"/api/connected/executive-snapshots/{snapshot_id}/release",
    ).status_code == 409
    reopened_schedule = client.get("/api/connected/executive-schedules").json()["schedules"][0]
    assert reopened_schedule["last_status"] == "awaiting_approval"
    assert reopened_schedule["latest_delivery_id"] is None


def test_monthly_close_playbook_gates_review_approval_and_final_release(tmp_path: Path):
    workbook_path = tmp_path / "monthly-close-financials.xlsx"
    create_financial_workbook(workbook_path)
    with workbook_path.open("rb") as source:
        uploaded = client.post(
            "/api/upload",
            files={"file": (workbook_path.name, source.read(),
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"analysis_mode": "financial"},
        )
    assert uploaded.status_code == 200
    financial_id = uploaded.json()["session_id"]

    created = client.post("/api/monthly-close", data={
        "period": "2026-06", "name": "June 2026 close",
        "financial_workspace_id": financial_id,
    })
    assert created.status_code == 200
    cycle = created.json()
    cycle_id = cycle["id"]
    assert cycle["status"] == "open"
    assert cycle["period"] == "2026-06"
    assert cycle["required_count"] == 11
    tasks = {task["task_key"]: task for task in cycle["tasks"]}
    assert tasks["financial_workbook"]["status"] == "passed"
    assert tasks["financial_quality"]["status"] == "passed"
    assert tasks["balance_sheet_reconciliation"]["status"] == "passed"
    assert tasks["cash_movement_reconciliation"]["status"] == "passed"
    assert tasks["retained_earnings_reconciliation"]["status"] == "passed"
    assert tasks["bank_data"]["status"] == "not_applicable"
    assert tasks["executive_pack"]["status"] == "pending"
    assert client.post("/api/monthly-close", data={
        "period": "2026-06", "financial_workspace_id": financial_id,
    }).status_code == 409
    blocked = client.post(
        f"/api/monthly-close/{cycle_id}/transition", data={"action": "submit"},
    )
    assert blocked.status_code == 409
    assert "Bank-to-book reconciliation documented" in blocked.json()["detail"]
    automatic_edit = client.post(
        f"/api/monthly-close/{cycle_id}/tasks/financial_quality",
        data={"status": "completed", "evidence": "Manually forced."},
    )
    assert automatic_edit.status_code == 400

    manual_evidence = {
        "bank_reconciliation": "Bank balance and book cash agreed; two timing items documented.",
        "mapping_review": "All corrected mappings reviewed by the finance lead.",
        "exceptions_review": "Material movements and one-offs documented in the close file.",
        "policy_review": "No new policy changes; classification review completed.",
        "management_commentary": "Management reviewed demand, margin, cash, and operating actions.",
    }
    for task_key, evidence in manual_evidence.items():
        response = client.post(
            f"/api/monthly-close/{cycle_id}/tasks/{task_key}",
            data={"status": "completed", "evidence": evidence},
        )
        assert response.status_code == 200
        assert response.json()["task"]["completed_by"] == "local"

    prepared = client.post(f"/api/monthly-close/{cycle_id}/prepare-pack")
    assert prepared.status_code == 200
    assert prepared.json()["snapshot"]["review_status"] == "draft"
    assert next(task for task in prepared.json()["tasks"]
                if task["task_key"] == "executive_pack")["status"] == "passed"
    submitted = client.post(
        f"/api/monthly-close/{cycle_id}/transition",
        data={"action": "submit", "notes": "Ready for finance review."},
    )
    assert submitted.status_code == 200
    assert submitted.json()["status"] == "ready_for_review"
    assert submitted.json()["snapshot"]["review_status"] == "in_review"
    assert submitted.json()["progress_percent"] == 100.0
    assert client.post(
        f"/api/monthly-close/{cycle_id}/tasks/mapping_review",
        data={"status": "pending"},
    ).status_code == 409

    approved = client.post(
        f"/api/monthly-close/{cycle_id}/transition",
        data={"action": "approve", "notes": "Approved by finance leadership."},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    assert approved.json()["snapshot"]["review_status"] == "approved"
    assert approved.json()["approver_id"] == "local"

    closed = client.post(
        f"/api/monthly-close/{cycle_id}/transition",
        data={"action": "close", "notes": "June close released.",
              "expires_in_days": "7", "max_downloads": "2"},
    )
    assert closed.status_code == 200
    assert closed.json()["cycle"]["status"] == "closed"
    assert closed.json()["cycle"]["closed_at"] is not None
    final_url = closed.json()["url_path"]
    final_pdf = client.get(final_url)
    assert final_pdf.status_code == 200
    assert final_pdf.content.startswith(b"%PDF")
    assert client.post(f"/api/monthly-close/{cycle_id}/refresh").status_code == 409

    reopened = client.post(
        f"/api/monthly-close/{cycle_id}/transition",
        data={"action": "reopen", "notes": "A post-close adjustment was received."},
    )
    assert reopened.status_code == 200
    assert reopened.json()["status"] == "open"
    assert reopened.json()["snapshot"]["review_status"] == "in_review"
    assert client.get(final_url).status_code == 404
    event_types = [event["event_type"] for event in reopened.json()["events"]]
    assert "automated_checks_refreshed" in event_types
    assert "management_pack_prepared" in event_types
    assert "status:ready_for_review" in event_types
    assert "status:approved" in event_types
    assert "final_pack_released" in event_types
    assert "status:closed" in event_types
    assert "status:open" in event_types


def test_monthly_close_open_period_can_be_deleted():
    created = client.post("/api/monthly-close", data={"period": "2098-01"})
    assert created.status_code == 200
    cycle_id = created.json()["id"]
    deleted = client.delete(f"/api/monthly-close/{cycle_id}")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "id": cycle_id}
    assert client.get(f"/api/monthly-close/{cycle_id}").status_code == 404


def test_operational_readiness_and_prometheus_metrics_are_public():
    readiness = client.get("/api/ready")
    assert readiness.status_code == 200
    assert readiness.json()["ok"] is True
    assert readiness.json()["schema_version"] == WorkspaceStore.LATEST_SCHEMA_VERSION
    assert readiness.json()["templates"] == {
        "travel": True, "crm": True, "marketing": True, "service": True,
        "supplier": True, "workforce": True, "inventory": True, "pricing": True,
        "payments": True, "banking": True, "budget": True, "reputation": True,
        "loyalty": True, "financial": True, "industry_tour_operator": True,
        "industry_hotel_operations": True, "industry_dmc_suppliers": True,
        "industry_corporate_travel": True,
    }

    metrics = client.get("/api/metrics")
    assert metrics.status_code == 200
    assert metrics.headers["content-type"].startswith("text/plain")
    assert "readmydata_requests_total" in metrics.text
    assert f"readmydata_schema_version {WorkspaceStore.LATEST_SCHEMA_VERSION}" in metrics.text


def test_optional_password_authentication_protects_workspace_endpoints(monkeypatch):
    monkeypatch.setattr(server, "AUTH_PASSWORD", "correct horse")
    monkeypatch.setattr(server, "AUTH_SECRET", b"test-secret")
    protected = client.get("/api/workspaces")
    assert protected.status_code == 401
    status = client.get("/api/auth/status").json()
    assert status == {"required": True, "authenticated": False}
    wrong = client.post("/api/auth/login", data={"password": "wrong"})
    assert wrong.status_code == 401
    login = client.post("/api/auth/login", data={"password": "correct horse"})
    assert login.status_code == 200
    cookie = login.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie
    assert client.get("/api/workspaces").status_code == 200
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/workspaces").status_code == 401


def test_login_rate_limit_blocks_repeated_failures(monkeypatch):
    monkeypatch.setattr(server, "AUTH_PASSWORD", "secret")
    for _ in range(server.MAX_LOGIN_ATTEMPTS):
        assert client.post("/api/auth/login", data={"password": "wrong"}).status_code == 401
    limited = client.post("/api/auth/login", data={"password": "secret"})
    assert limited.status_code == 429


def test_multi_user_accounts_isolate_workspaces_activity_and_storage(monkeypatch):
    monkeypatch.setattr(server, "AUTH_PASSWORD", None)
    monkeypatch.setattr(server, "AUTH_USERS", {"alice": "alice-secret", "bob": "bob-secret"})
    monkeypatch.setattr(server, "AUTH_SECRET", b"multi-user-test-secret")

    alice_login = client.post("/api/auth/login", data={"username": "alice", "password": "alice-secret"})
    assert alice_login.status_code == 200
    content = b"package,revenue,net_profit\nNile,100,40\n"
    workspace_id = client.post("/api/upload", files={"file": ("alice.csv", content, "text/csv")}).json()["session_id"]
    assert client.get("/api/storage/status").json()["workspace_count"] == 1
    client.post("/api/auth/logout")

    bob_login = client.post("/api/auth/login", data={"username": "bob", "password": "bob-secret"})
    assert bob_login.status_code == 200
    assert client.get("/api/workspaces").json()["workspaces"] == []
    assert client.get("/api/storage/status").json()["workspace_count"] == 0
    assert client.post("/api/workspaces/open", data={"workspace_id": workspace_id}).status_code == 404
    assert client.post("/api/report", data={"session_id": workspace_id}).status_code == 404
    assert all(event["owner_id"] == "bob" for event in client.get("/api/audit").json()["events"])

    client.post("/api/auth/logout")
    client.post("/api/auth/login", data={"username": "alice", "password": "alice-secret"})
    workspaces = client.get("/api/workspaces").json()["workspaces"]
    assert [item["id"] for item in workspaces] == [workspace_id]
    assert client.post("/api/workspaces/open", data={"workspace_id": workspace_id}).status_code == 200


def test_team_workspace_roles_control_shared_access(monkeypatch):
    monkeypatch.setattr(server, "AUTH_PASSWORD", None)
    monkeypatch.setattr(server, "AUTH_USERS", {"alice": "alice-secret", "bob": "bob-secret"})
    monkeypatch.setattr(server, "AUTH_USER_HASHES", {})
    monkeypatch.setattr(server, "AUTH_SECRET", b"team-workspace-test-secret")

    assert client.post(
        "/api/auth/login", data={"username": "alice", "password": "alice-secret"}
    ).status_code == 200
    content = b"package,revenue,net_profit\nNile,100,40\nLuxor,75,20\n"
    uploaded = client.post(
        "/api/upload", files={"file": ("team-bookings.csv", content, "text/csv")}
    ).json()
    workspace_id = uploaded["session_id"]
    mapping = uploaded["mapping"]

    created = client.post("/api/teams", data={"name": "Agency leadership"})
    assert created.status_code == 200
    team_id = created.json()["id"]
    assert client.post("/api/teams", data={"name": "Agency leadership"}).status_code == 409
    assert client.post(
        "/api/teams/members", data={"team_id": team_id, "username": "unknown", "role": "viewer"}
    ).status_code == 400
    assert client.post(
        "/api/teams/members", data={"team_id": team_id, "username": "alice", "role": "viewer"}
    ).status_code == 400
    assert client.post(
        "/api/teams/members", data={"team_id": team_id, "username": "bob", "role": "viewer"}
    ).status_code == 200
    assert client.post(
        "/api/teams/workspaces/share", data={"team_id": team_id, "workspace_id": workspace_id}
    ).status_code == 200

    client.post("/api/auth/logout")
    assert client.post(
        "/api/auth/login", data={"username": "bob", "password": "bob-secret"}
    ).status_code == 200
    shared = client.get("/api/workspaces").json()["workspaces"]
    assert len(shared) == 1
    assert shared[0]["id"] == workspace_id
    assert shared[0]["team_name"] == "Agency leadership"
    assert shared[0]["access_role"] == "viewer"
    assert shared[0]["owned"] is False
    assert client.post("/api/workspaces/open", data={"workspace_id": workspace_id}).status_code == 200
    assert client.post("/api/report", data={"session_id": workspace_id}).status_code == 200
    assert client.post("/api/export", data={"session_id": workspace_id}).status_code == 200
    assert client.post(
        "/api/mapping", data={"session_id": workspace_id, "mapping_json": json.dumps(mapping)}
    ).status_code == 403
    assert client.post("/api/workspaces/delete", data={"workspace_id": workspace_id}).status_code == 403
    assert client.post(
        "/api/teams/members", data={"team_id": team_id, "username": "bob", "role": "admin"}
    ).status_code == 403

    client.post("/api/auth/logout")
    client.post("/api/auth/login", data={"username": "alice", "password": "alice-secret"})
    assert client.post(
        "/api/teams/members", data={"team_id": team_id, "username": "bob", "role": "editor"}
    ).status_code == 200

    client.post("/api/auth/logout")
    client.post("/api/auth/login", data={"username": "bob", "password": "bob-secret"})
    assert client.post(
        "/api/mapping", data={"session_id": workspace_id, "mapping_json": json.dumps(mapping)}
    ).status_code == 200
    assert client.post("/api/workspaces/delete", data={"workspace_id": workspace_id}).status_code == 403

    client.post("/api/auth/logout")
    client.post("/api/auth/login", data={"username": "alice", "password": "alice-secret"})
    assert client.post(
        "/api/teams/members", data={"team_id": team_id, "username": "bob", "role": "admin"}
    ).status_code == 200

    client.post("/api/auth/logout")
    client.post("/api/auth/login", data={"username": "bob", "password": "bob-secret"})
    assert client.post("/api/teams/delete", data={"team_id": team_id}).status_code == 403
    assert client.post("/api/workspaces/delete", data={"workspace_id": workspace_id}).status_code == 200

    client.post("/api/auth/logout")
    client.post("/api/auth/login", data={"username": "alice", "password": "alice-secret"})
    assert client.post("/api/teams/delete", data={"team_id": team_id}).status_code == 200
    actions = {event["action"] for event in client.get("/api/audit").json()["events"]}
    assert {"team_created", "team_member_updated", "workspace_shared_with_team", "team_deleted"} <= actions


def test_hashed_user_credentials_and_expiring_sessions(monkeypatch):
    salt = b"0123456789abcdef"
    rounds = 100_000
    digest = hashlib.pbkdf2_hmac("sha256", b"a-strong-production-password", salt, rounds)
    encoded = "pbkdf2_sha256${}${}${}".format(
        rounds, base64.urlsafe_b64encode(salt).decode(), base64.urlsafe_b64encode(digest).decode()
    )
    monkeypatch.setattr(server, "AUTH_PASSWORD", None)
    monkeypatch.setattr(server, "AUTH_USERS", {})
    monkeypatch.setattr(server, "AUTH_USER_HASHES", {"analyst": encoded})
    monkeypatch.setattr(server, "AUTH_SECRET", b"hashed-user-test-secret")
    monkeypatch.setattr(server, "AUTH_SESSION_SECONDS", 600)
    clock = {"now": 1_000_000}
    monkeypatch.setattr(server.time, "time", lambda: clock["now"])

    wrong = client.post("/api/auth/login", data={"username": "analyst", "password": "wrong-password"})
    assert wrong.status_code == 401
    login = client.post("/api/auth/login", data={
        "username": "analyst", "password": "a-strong-production-password"
    })
    assert login.status_code == 200
    assert client.get("/api/workspaces").status_code == 200
    assert "Max-Age=600" in login.headers["set-cookie"]

    clock["now"] += 601
    assert client.get("/api/workspaces").status_code == 401


def test_cross_origin_mutating_requests_are_rejected():
    content = b"package,revenue,net_profit\nNile,100,40\n"
    rejected = client.post(
        "/api/upload", headers={"Origin": "https://attacker.example"},
        files={"file": ("bookings.csv", content, "text/csv")},
    )
    assert rejected.status_code == 403
    accepted = client.post(
        "/api/upload", headers={"Origin": "http://testserver"},
        files={"file": ("bookings.csv", content, "text/csv")},
    )
    assert accepted.status_code == 200


def test_security_readiness_reports_missing_and_enabled_controls(monkeypatch):
    monkeypatch.setattr(server, "AUTH_USER_HASHES", {"analyst": "pbkdf2_sha256$100000$c2FsdA==$ZGlnZXN0"})
    monkeypatch.setattr(server, "AUTH_USERS", {})
    monkeypatch.setattr(server, "AUTH_PASSWORD", None)
    monkeypatch.setattr(server, "AUTH_SECRET_CONFIGURED", True)
    monkeypatch.setattr(server, "COOKIE_SECURE", True)
    monkeypatch.setattr(server, "RETENTION_DAYS", 90)
    monkeypatch.setattr(server.workspace_store, "_fernet", object())
    response = client.get("/api/security/status")
    assert response.status_code == 401
    client.cookies.set(server.AUTH_COOKIE, server.auth_token("analyst"))
    data = client.get("/api/security/status").json()
    assert data["auth_mode"] == "hashed_users"
    assert data["production_baseline_ready"] is True
    assert data["recommendations"] == []


def test_upload_and_ask(tmp_path: Path):
    content = b"package,status,revenue_usd,net_profit_usd\nNile,Confirmed,100,40\nDesert,Cancelled,90,20\n"
    upload = client.post("/api/upload", files={"file": ("bookings.csv", content, "text/csv")})
    assert upload.status_code == 200
    payload = upload.json()
    assert payload["mapping"]["net_profit"] == "net_profit_usd"
    response = client.post("/api/ask", data={"session_id": payload["session_id"], "question": "highest net profit by package"})
    assert response.status_code == 200
    assert response.json()["result"]["rows"] == [["Nile", 40]]


def test_uploaded_workspace_exposes_analysis_coverage():
    content = b"package,status,revenue_usd,net_profit_usd\nNile,Confirmed,100,40\n"
    payload = client.post("/api/upload", files={"file": ("bookings.csv", content, "text/csv")}).json()
    response = client.post("/api/coverage", data={"session_id": payload["session_id"]})
    assert response.status_code == 200
    result = response.json()
    assert result["mode"] == "travel"
    assert result["ready"] < result["total"]
    assert any(item["name"] == "Commercial performance" and item["status"] == "ready"
               for item in result["capabilities"])


def test_onboarding_templates_download_and_upload_without_remapping():
    travel_template = client.get("/api/templates/travel")
    assert travel_template.status_code == 200
    assert "read-my-data-travel-template.xlsx" in travel_template.headers["content-disposition"]
    travel_book = load_workbook(BytesIO(travel_template.content), read_only=True)
    assert travel_book.sheetnames[:2] == ["Bookings", "Instructions"]
    travel_upload = client.post("/api/upload", data={"analysis_mode": "travel"}, files={
        "file": ("travel-template.xlsx", travel_template.content, travel_template.headers["content-type"])
    })
    assert travel_upload.status_code == 200
    assert travel_upload.json()["mapping"]["booking_date"] == "booking_date"
    assert travel_upload.json()["mapping"]["net_profit"] == "net_profit_usd"

    crm_template = client.get("/api/templates/crm")
    assert crm_template.status_code == 200
    assert "read-my-data-crm-template.xlsx" in crm_template.headers["content-disposition"]
    crm_book = load_workbook(BytesIO(crm_template.content), read_only=True)
    assert crm_book.sheetnames[:2] == ["Leads", "Instructions"]
    crm_upload = client.post("/api/upload", data={"analysis_mode": "crm"}, files={
        "file": ("crm-template.xlsx", crm_template.content, crm_template.headers["content-type"])
    })
    assert crm_upload.status_code == 200
    assert crm_upload.json()["mapping"]["lead_id"] == "lead_id"
    assert crm_upload.json()["mapping"]["created_date"] == "created_date"
    assert crm_upload.json()["mapping"]["stage"] == "stage"

    marketing_template = client.get("/api/templates/marketing")
    assert marketing_template.status_code == 200
    assert "read-my-data-marketing-template.xlsx" in marketing_template.headers["content-disposition"]
    marketing_book = load_workbook(BytesIO(marketing_template.content), read_only=True)
    assert marketing_book.sheetnames[:2] == ["Campaign Performance", "Instructions"]
    marketing_upload = client.post("/api/upload", data={"analysis_mode": "marketing"}, files={
        "file": ("marketing-template.xlsx", marketing_template.content, marketing_template.headers["content-type"])
    })
    assert marketing_upload.status_code == 200
    assert marketing_upload.json()["mapping"]["campaign"] == "campaign"
    assert marketing_upload.json()["mapping"]["date"] == "date"
    assert marketing_upload.json()["mapping"]["channel"] == "channel"

    service_template = client.get("/api/templates/service")
    assert service_template.status_code == 200
    assert "read-my-data-service-template.xlsx" in service_template.headers["content-disposition"]
    service_book = load_workbook(BytesIO(service_template.content), read_only=True)
    assert service_book.sheetnames[:2] == ["Service Tickets", "Instructions"]
    service_upload = client.post("/api/upload", data={"analysis_mode": "service"}, files={
        "file": ("service-template.xlsx", service_template.content, service_template.headers["content-type"])
    })
    assert service_upload.status_code == 200
    assert service_upload.json()["mapping"]["ticket_id"] == "ticket_id"
    assert service_upload.json()["mapping"]["opened_date"] == "opened_date"
    assert service_upload.json()["mapping"]["status"] == "status"

    supplier_template = client.get("/api/templates/supplier")
    assert supplier_template.status_code == 200
    assert "read-my-data-supplier-template.xlsx" in supplier_template.headers["content-disposition"]
    supplier_book = load_workbook(BytesIO(supplier_template.content), read_only=True)
    assert supplier_book.sheetnames[:2] == ["Supplier Transactions", "Instructions"]
    supplier_upload = client.post("/api/upload", data={"analysis_mode": "supplier"}, files={
        "file": ("supplier-template.xlsx", supplier_template.content, supplier_template.headers["content-type"])
    })
    assert supplier_upload.status_code == 200
    assert supplier_upload.json()["mapping"]["transaction_id"] == "transaction_id"
    assert supplier_upload.json()["mapping"]["date"] == "date"
    assert supplier_upload.json()["mapping"]["supplier"] == "supplier"

    workforce_template = client.get("/api/templates/workforce")
    assert workforce_template.status_code == 200
    assert "read-my-data-workforce-template.xlsx" in workforce_template.headers["content-disposition"]
    workforce_book = load_workbook(BytesIO(workforce_template.content), read_only=True)
    assert workforce_book.sheetnames[:2] == ["Workforce Records", "Instructions"]
    workforce_upload = client.post("/api/upload", data={"analysis_mode": "workforce"}, files={
        "file": ("workforce-template.xlsx", workforce_template.content, workforce_template.headers["content-type"])
    })
    assert workforce_upload.status_code == 200
    assert workforce_upload.json()["mapping"]["employee_id"] == "employee_id"
    assert workforce_upload.json()["mapping"]["hire_date"] == "hire_date"
    assert workforce_upload.json()["mapping"]["employment_status"] == "employment_status"

    inventory_template = client.get("/api/templates/inventory")
    assert inventory_template.status_code == 200
    assert "read-my-data-inventory-template.xlsx" in inventory_template.headers["content-disposition"]
    inventory_book = load_workbook(BytesIO(inventory_template.content), read_only=True)
    assert inventory_book.sheetnames[:2] == ["Inventory Capacity", "Instructions"]
    inventory_upload = client.post("/api/upload", data={"analysis_mode": "inventory"}, files={
        "file": ("inventory-template.xlsx", inventory_template.content, inventory_template.headers["content-type"])
    })
    assert inventory_upload.status_code == 200
    assert inventory_upload.json()["mapping"]["inventory_id"] == "inventory_id"
    assert inventory_upload.json()["mapping"]["snapshot_date"] == "snapshot_date"
    assert inventory_upload.json()["mapping"]["product"] == "product"

    pricing_template = client.get("/api/templates/pricing")
    assert pricing_template.status_code == 200
    assert "read-my-data-pricing-template.xlsx" in pricing_template.headers["content-disposition"]
    pricing_book = load_workbook(BytesIO(pricing_template.content), read_only=True)
    assert pricing_book.sheetnames[:2] == ["Pricing Records", "Instructions"]
    pricing_upload = client.post("/api/upload", data={"analysis_mode": "pricing"}, files={
        "file": ("pricing-template.xlsx", pricing_template.content, pricing_template.headers["content-type"])
    })
    assert pricing_upload.status_code == 200
    assert pricing_upload.json()["mapping"]["pricing_id"] == "pricing_id"
    assert pricing_upload.json()["mapping"]["date"] == "date"
    assert pricing_upload.json()["mapping"]["product"] == "product"

    payments_template = client.get("/api/templates/payments")
    assert payments_template.status_code == 200
    assert "read-my-data-payments-template.xlsx" in payments_template.headers["content-disposition"]
    payments_book = load_workbook(BytesIO(payments_template.content), read_only=True)
    assert payments_book.sheetnames[:2] == ["Payment Records", "Instructions"]
    payments_upload = client.post("/api/upload", data={"analysis_mode": "payments"}, files={
        "file": ("payments-template.xlsx", payments_template.content, payments_template.headers["content-type"])
    })
    assert payments_upload.status_code == 200
    assert payments_upload.json()["mapping"]["payment_id"] == "payment_id"
    assert payments_upload.json()["mapping"]["invoice_date"] == "invoice_date"
    assert payments_upload.json()["mapping"]["account"] == "account"

    budget_template = client.get("/api/templates/budget")
    assert budget_template.status_code == 200
    assert "read-my-data-budget-template.xlsx" in budget_template.headers["content-disposition"]
    budget_book = load_workbook(BytesIO(budget_template.content), read_only=True)
    assert budget_book.sheetnames[:2] == ["Budget Performance", "Instructions"]
    budget_upload = client.post("/api/upload", data={"analysis_mode": "budget"}, files={
        "file": ("budget-template.xlsx", budget_template.content, budget_template.headers["content-type"])
    })
    assert budget_upload.status_code == 200
    assert budget_upload.json()["mapping"]["budget_id"] == "budget_id"
    assert budget_upload.json()["mapping"]["period"] == "period"
    assert budget_upload.json()["mapping"]["line_item"] == "line_item"

    reputation_template = client.get("/api/templates/reputation")
    assert reputation_template.status_code == 200
    assert "read-my-data-reputation-template.xlsx" in reputation_template.headers["content-disposition"]
    reputation_book = load_workbook(BytesIO(reputation_template.content), read_only=True)
    assert reputation_book.sheetnames[:2] == ["Customer Reviews", "Instructions"]
    reputation_upload = client.post("/api/upload", data={"analysis_mode": "reputation"}, files={
        "file": ("reputation-template.xlsx", reputation_template.content, reputation_template.headers["content-type"])
    })
    assert reputation_upload.status_code == 200
    assert reputation_upload.json()["mapping"]["review_id"] == "review_id"
    assert reputation_upload.json()["mapping"]["review_date"] == "review_date"
    assert reputation_upload.json()["mapping"]["source"] == "source"

    loyalty_template = client.get("/api/templates/loyalty")
    assert loyalty_template.status_code == 200
    assert "read-my-data-loyalty-template.xlsx" in loyalty_template.headers["content-disposition"]
    loyalty_book = load_workbook(BytesIO(loyalty_template.content), read_only=True)
    assert loyalty_book.sheetnames[:2] == ["Customer Loyalty", "Instructions"]
    loyalty_upload = client.post("/api/upload", data={"analysis_mode": "loyalty"}, files={
        "file": ("loyalty-template.xlsx", loyalty_template.content, loyalty_template.headers["content-type"])
    })
    assert loyalty_upload.status_code == 200
    assert loyalty_upload.json()["mapping"]["customer_id"] == "customer_id"
    assert loyalty_upload.json()["mapping"]["first_booking_date"] == "first_booking_date"
    assert loyalty_upload.json()["mapping"]["last_booking_date"] == "last_booking_date"

    financial_template = client.get("/api/templates/financial")
    assert financial_template.status_code == 200
    financial_book = load_workbook(BytesIO(financial_template.content), read_only=True)
    assert financial_book.sheetnames[:3] == ["Income Statement", "Balance Sheet", "Cash Flow"]
    financial_upload = client.post("/api/upload", data={"analysis_mode": "financial"}, files={
        "file": ("financial-template.xlsx", financial_template.content, financial_template.headers["content-type"])
    })
    assert financial_upload.status_code == 200
    assert financial_upload.json()["periods"] == ["2023", "2024", "2025"]
    report = client.post("/api/financial-report", data={"session_id": financial_upload.json()["session_id"]})
    assert report.status_code == 200
    assert report.json()["data_quality"]["status"] == "Ready"
    assert report.json()["benchmark_quality"]["status"] == "Needs review"

    bank_template = client.get("/api/templates/banking")
    assert bank_template.status_code == 200
    bank_book = load_workbook(BytesIO(bank_template.content), read_only=True)
    assert bank_book.sheetnames == ["Bank Transactions", "Instructions"]
    bank_upload = client.post("/api/upload", data={"analysis_mode": "banking"}, files={
        "file": ("bank-template.xlsx", bank_template.content, bank_template.headers["content-type"])
    })
    assert bank_upload.status_code == 200
    assert bank_upload.json()["mapping"]["transaction_id"] == "transaction_id"
    assert bank_upload.json()["mapping"]["amount"] == "amount"

    assert client.get("/api/templates/unknown").status_code == 404
    actions = [event["action"] for event in client.get("/api/audit").json()["events"]]
    assert actions.count("template_downloaded") == 14


def test_financial_pdf_upload_report_and_workspace_restore(tmp_path: Path):
    path = tmp_path / "financial-statements.pdf"
    create_financial_pdf(path)
    with path.open("rb") as source:
        upload = client.post("/api/upload", data={"analysis_mode": "financial"}, files={
            "file": (path.name, source, "application/pdf")
        })
    assert upload.status_code == 200
    payload = upload.json()
    assert payload["source_type"] == "pdf"
    assert payload["periods"] == ["2023", "2024", "2025"]
    workspace_id = payload["session_id"]
    report = client.post("/api/financial-report", data={"session_id": workspace_id})
    assert report.status_code == 200
    assert report.json()["latest"]["revenue"] == 1400

    sessions.pop(workspace_id).dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert reopened.status_code == 200
    assert reopened.json()["source_type"] == "pdf"

    invalid = client.post("/api/upload", data={"analysis_mode": "financial"}, files={
        "file": ("invalid.pdf", b"not a pdf", "application/pdf")
    })
    assert invalid.status_code == 400
    assert "signature" in invalid.json()["detail"].lower()


def test_crm_pipeline_end_to_end_and_workspace_restore():
    content = b"lead_id,created_date,stage,lead_source,quote_value,expected_value,won_value,close_date,lost_reason\nL-1,2026-01-01,Won,Referral,1000,1000,1000,2026-01-10,\nL-2,2026-01-02,Lost,Google Ads,500,0,0,2026-01-15,Price\nL-3,2026-01-03,Qualified,Google Ads,800,480,0,,\n"
    upload = client.post("/api/upload", data={"analysis_mode": "crm"}, files={
        "file": ("pipeline.csv", content, "text/csv")
    })
    assert upload.status_code == 200
    workspace_id = upload.json()["session_id"]

    report = client.post("/api/report", data={"session_id": workspace_id})
    assert report.status_code == 200
    cards = {item["key"]: item["value"] for item in report.json()["cards"]}
    assert cards["conversion_rate"] == pytest.approx(100 / 3)
    assert cards["pipeline_value"] == 480

    answer = client.post("/api/ask", data={
        "session_id": workspace_id, "question": "What is conversion rate by lead source?"
    })
    assert answer.status_code == 200
    assert answer.json()["interpretation"]["metric"] == "conversion_rate"

    coverage = client.post("/api/coverage", data={"session_id": workspace_id})
    assert coverage.status_code == 200
    assert coverage.json()["mode"] == "crm"

    exported = client.post("/api/export", data={"session_id": workspace_id})
    assert exported.status_code == 200
    assert "sales-pipeline-report.xlsx" in exported.headers["content-disposition"]
    exported_book = load_workbook(BytesIO(exported.content), read_only=True)
    summary_values = [cell.value for row in exported_book["Executive Summary"].iter_rows() for cell in row]
    assert "Management scope" not in summary_values
    assert "Lead conversion rate" in summary_values

    sessions.pop(workspace_id).dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert reopened.status_code == 200
    assert reopened.json()["analysis_mode"] == "crm"
    assert reopened.json()["mapping"]["stage"] == "stage"


def test_marketing_end_to_end_and_workspace_restore():
    content = b"campaign,date,channel,platform,spend,impressions,clicks,leads,bookings,revenue\nA,2026-01-01,Paid Search,Google Ads,100,1000,100,10,2,500\nB,2026-01-01,Paid Social,Meta Ads,200,2000,100,20,4,600\nA,2026-02-01,Paid Search,Google Ads,100,1000,50,10,1,300\n"
    upload = client.post("/api/upload", data={"analysis_mode": "marketing"}, files={
        "file": ("campaigns.csv", content, "text/csv")
    })
    assert upload.status_code == 200
    workspace_id = upload.json()["session_id"]

    report = client.post("/api/report", data={"session_id": workspace_id})
    assert report.status_code == 200
    cards = {item["key"]: item["value"] for item in report.json()["cards"]}
    assert cards["roas"] == 350
    assert cards["cost_per_booking"] == pytest.approx(400 / 7)

    answer = client.post("/api/ask", data={
        "session_id": workspace_id, "question": "What is ROAS by channel?"
    })
    assert answer.status_code == 200
    assert answer.json()["interpretation"]["metric"] == "roas"

    coverage = client.post("/api/coverage", data={"session_id": workspace_id})
    assert coverage.status_code == 200
    assert coverage.json()["mode"] == "marketing"

    exported = client.post("/api/export", data={"session_id": workspace_id})
    assert exported.status_code == 200
    assert "marketing-performance-report.xlsx" in exported.headers["content-disposition"]
    exported_book = load_workbook(BytesIO(exported.content), read_only=True)
    summary_values = [cell.value for row in exported_book["Executive Summary"].iter_rows() for cell in row]
    assert "Return on ad spend" in summary_values
    assert "Management scope" not in summary_values

    sessions.pop(workspace_id).dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert reopened.status_code == 200
    assert reopened.json()["analysis_mode"] == "marketing"
    assert reopened.json()["mapping"]["campaign"] == "campaign"


def test_customer_service_end_to_end_and_workspace_restore():
    content = b"ticket_id,opened_date,status,closed_date,issue_category,channel,agent,destination,resolution_hours,first_response_hours,satisfaction_score,refund_amount,reopened_count\nT1,2026-01-01,Resolved,2026-01-01,Booking change,Email,A,Nile,10,1,5,0,0\nT2,2026-01-02,Closed,2026-01-03,Refund request,Phone,B,Red Sea,20,2,3,100,1\nT3,2026-01-03,Open,,Payment,Email,A,Cairo,,3,,0,0\nT4,2026-02-01,Pending,,Supplier failure,Phone,B,Nile,,4,,0,2\n"
    upload = client.post("/api/upload", data={"analysis_mode": "service"}, files={
        "file": ("service.csv", content, "text/csv")
    })
    assert upload.status_code == 200
    workspace_id = upload.json()["session_id"]

    report = client.post("/api/report", data={"session_id": workspace_id})
    assert report.status_code == 200
    cards = {item["key"]: item["value"] for item in report.json()["cards"]}
    assert cards["open_tickets"] == 2
    assert cards["resolution_hours"] == 15
    assert cards["refunds"] == 100

    answer = client.post("/api/ask", data={
        "session_id": workspace_id, "question": "What is average resolution time by service agent?"
    })
    assert answer.status_code == 200
    assert answer.json()["interpretation"]["metric"] == "resolution_hours"

    coverage = client.post("/api/coverage", data={"session_id": workspace_id})
    assert coverage.status_code == 200
    assert coverage.json()["mode"] == "service"

    exported = client.post("/api/export", data={"session_id": workspace_id})
    assert exported.status_code == 200
    assert "customer-service-report.xlsx" in exported.headers["content-disposition"]
    exported_book = load_workbook(BytesIO(exported.content), read_only=True)
    summary_values = [cell.value for row in exported_book["Executive Summary"].iter_rows() for cell in row]
    assert "Open tickets" in summary_values
    assert "Management scope" not in summary_values

    sessions.pop(workspace_id).dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert reopened.status_code == 200
    assert reopened.json()["analysis_mode"] == "service"
    assert reopened.json()["mapping"]["ticket_id"] == "ticket_id"


def test_supplier_performance_end_to_end_and_workspace_restore():
    content = b"transaction_id,date,supplier,category,payment_status,purchase_amount,revenue_supported,service_failures,late_deliveries,total_deliveries,quality_score\nP1,2026-01-01,A,Hotel,Paid,100,300,0,1,10,5\nP2,2026-01-02,B,Transport,Pending,200,500,2,2,20,3\nP3,2026-02-01,A,Hotel,Overdue,100,250,1,0,10,4\n"
    upload = client.post("/api/upload", data={"analysis_mode": "supplier"}, files={
        "file": ("suppliers.csv", content, "text/csv")
    })
    assert upload.status_code == 200
    workspace_id = upload.json()["session_id"]

    report = client.post("/api/report", data={"session_id": workspace_id})
    assert report.status_code == 200
    cards = {item["key"]: item["value"] for item in report.json()["cards"]}
    assert cards["spend"] == 400
    assert cards["concentration"] == 50
    assert cards["outstanding"] == 300

    answer = client.post("/api/ask", data={
        "session_id": workspace_id, "question": "What is service-failure rate by supplier?"
    })
    assert answer.status_code == 200
    assert answer.json()["interpretation"]["metric"] == "failure_rate"

    coverage = client.post("/api/coverage", data={"session_id": workspace_id})
    assert coverage.status_code == 200
    assert coverage.json()["mode"] == "supplier"

    exported = client.post("/api/export", data={"session_id": workspace_id})
    assert exported.status_code == 200
    assert "supplier-performance-report.xlsx" in exported.headers["content-disposition"]
    exported_book = load_workbook(BytesIO(exported.content), read_only=True)
    summary_values = [cell.value for row in exported_book["Executive Summary"].iter_rows() for cell in row]
    assert "Supplier spend" in summary_values
    assert "Management scope" not in summary_values

    sessions.pop(workspace_id).dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert reopened.status_code == 200
    assert reopened.json()["analysis_mode"] == "supplier"
    assert reopened.json()["mapping"]["supplier"] == "supplier"


def test_workforce_performance_end_to_end_and_workspace_restore():
    content = b"employee_id,hire_date,employment_status,department,termination_date,salary_cost,hours_worked,overtime_hours,scheduled_work_days,absence_days,training_hours,performance_score,engagement_score\nE1,2026-01-01,Active,Sales,,100,100,10,20,1,5,5,90\nE2,2026-01-02,Resigned,Sales,2026-03-01,200,100,20,20,2,10,3,60\nE3,2026-02-01,Active,Operations,,150,50,5,10,1,15,4,80\n"
    upload = client.post("/api/upload", data={"analysis_mode": "workforce"}, files={
        "file": ("workforce.csv", content, "text/csv")
    })
    assert upload.status_code == 200
    workspace_id = upload.json()["session_id"]

    report = client.post("/api/report", data={"session_id": workspace_id})
    assert report.status_code == 200
    cards = {item["key"]: item["value"] for item in report.json()["cards"]}
    assert cards["active_headcount"] == 2
    assert cards["turnover_rate"] == pytest.approx(100 / 3)
    assert cards["salary_cost"] == 450

    answer = client.post("/api/ask", data={
        "session_id": workspace_id, "question": "What is performance by department?"
    })
    assert answer.status_code == 200
    assert answer.json()["interpretation"]["metric"] == "performance"

    coverage = client.post("/api/coverage", data={"session_id": workspace_id})
    assert coverage.status_code == 200
    assert coverage.json()["mode"] == "workforce"

    exported = client.post("/api/export", data={"session_id": workspace_id})
    assert exported.status_code == 200
    assert "workforce-performance-report.xlsx" in exported.headers["content-disposition"]
    exported_book = load_workbook(BytesIO(exported.content), read_only=True)
    summary_values = [cell.value for row in exported_book["Executive Summary"].iter_rows() for cell in row]
    assert "Active headcount" in summary_values
    assert "Management scope" not in summary_values

    sessions.pop(workspace_id).dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert reopened.status_code == 200
    assert reopened.json()["analysis_mode"] == "workforce"
    assert reopened.json()["mapping"]["employee_id"] == "employee_id"


def test_inventory_capacity_end_to_end_and_workspace_restore():
    content = b"inventory_id,snapshot_date,product,supplier,status,capacity_units,booked_units,available_units,expired_units,revenue,commitment_cost,release_deadline\nI1,2026-01-01,A,S1,Open,100,80,15,2,1600,900,2026-01-05\nI2,2026-01-02,B,S2,Overbooked,50,55,0,0,1100,500,2026-01-20\nI3,2026-02-01,A,S1,Release soon,100,40,50,5,800,800,2026-02-07\n"
    upload = client.post("/api/upload", data={"analysis_mode": "inventory"}, files={
        "file": ("inventory.csv", content, "text/csv")
    })
    assert upload.status_code == 200
    workspace_id = upload.json()["session_id"]

    report = client.post("/api/report", data={"session_id": workspace_id})
    assert report.status_code == 200
    cards = {item["key"]: item["value"] for item in report.json()["cards"]}
    assert cards["capacity"] == 250
    assert cards["utilization"] == 70
    assert cards["overbooked"] == 5

    answer = client.post("/api/ask", data={
        "session_id": workspace_id, "question": "What available units remain by product?"
    })
    assert answer.status_code == 200
    assert answer.json()["interpretation"]["metric"] == "available"

    coverage = client.post("/api/coverage", data={"session_id": workspace_id})
    assert coverage.status_code == 200
    assert coverage.json()["mode"] == "inventory"

    exported = client.post("/api/export", data={"session_id": workspace_id})
    assert exported.status_code == 200
    assert "inventory-capacity-report.xlsx" in exported.headers["content-disposition"]
    exported_book = load_workbook(BytesIO(exported.content), read_only=True)
    summary_values = [cell.value for row in exported_book["Executive Summary"].iter_rows() for cell in row]
    assert "Capacity utilization" in summary_values
    assert "Management scope" not in summary_values

    sessions.pop(workspace_id).dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert reopened.status_code == 200
    assert reopened.json()["analysis_mode"] == "inventory"
    assert reopened.json()["mapping"]["inventory_id"] == "inventory_id"


def test_pricing_yield_end_to_end_and_workspace_restore():
    content = b"pricing_id,date,product,market,channel,customer_segment,booking_status,list_price,selling_price,units,capacity_units,revenue,variable_cost,net_profit,competitor_price,booking_lead_days\nP1,2026-01-01,A,UK,Direct,Leisure,Confirmed,500,450,10,20,4500,3000,1500,460,60\nP2,2026-01-02,B,UAE,Agent,Family,Confirmed,200,170,20,30,3400,2400,1000,185,14\nP3,2026-02-01,A,UK,Agent,Leisure,Cancelled,500,425,5,20,0,0,0,465,45\n"
    upload = client.post("/api/upload", data={"analysis_mode": "pricing"}, files={
        "file": ("pricing.csv", content, "text/csv")
    })
    assert upload.status_code == 200
    workspace_id = upload.json()["session_id"]

    report = client.post("/api/report", data={"session_id": workspace_id})
    assert report.status_code == 200
    cards = {item["key"]: item["value"] for item in report.json()["cards"]}
    assert cards["pricing_leakage"] == 1475
    assert cards["cancellation_rate"] == pytest.approx(100 / 3)

    answer_response = client.post("/api/ask", data={
        "session_id": workspace_id, "question": "What is pricing leakage by channel?"
    })
    assert answer_response.status_code == 200
    assert answer_response.json()["interpretation"]["metric"] == "pricing_leakage"

    coverage = client.post("/api/coverage", data={"session_id": workspace_id})
    assert coverage.status_code == 200
    assert coverage.json()["mode"] == "pricing"

    exported = client.post("/api/export", data={"session_id": workspace_id})
    assert exported.status_code == 200
    assert "pricing-yield-report.xlsx" in exported.headers["content-disposition"]

    sessions.pop(workspace_id).dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert reopened.status_code == 200
    assert reopened.json()["analysis_mode"] == "pricing"
    assert reopened.json()["mapping"]["pricing_id"] == "pricing_id"


def test_payments_collections_end_to_end_and_workspace_restore():
    content = b"payment_id,invoice_date,account,due_date,payment_date,status,market,channel,invoice_amount,amount_paid,outstanding_amount,deposit_required,deposit_paid,refund_amount,days_to_collect\nPY1,2026-01-01,Alpha,2026-01-15,2026-01-10,Paid,UK,Direct,1000,1000,0,300,300,0,9\nPY2,2026-01-05,Beta,2026-01-20,2026-01-20,Partially paid,UAE,Agent,2000,800,1200,600,300,0,15\nPY3,2026-02-01,Gamma,2026-12-31,,Open,Germany,Agent,500,0,500,150,0,50,\n"
    upload = client.post("/api/upload", data={"analysis_mode": "payments"}, files={
        "file": ("payments.csv", content, "text/csv")
    })
    assert upload.status_code == 200
    workspace_id = upload.json()["session_id"]
    report = client.post("/api/report", data={"session_id": workspace_id})
    assert report.status_code == 200
    cards = {item["key"]: item["value"] for item in report.json()["cards"]}
    assert cards["outstanding"] == 1700
    assert cards["overdue"] == 1200
    answer_response = client.post("/api/ask", data={"session_id": workspace_id, "question": "What is outstanding balance by account?"})
    assert answer_response.status_code == 200
    assert answer_response.json()["interpretation"]["metric"] == "outstanding"
    coverage = client.post("/api/coverage", data={"session_id": workspace_id})
    assert coverage.json()["mode"] == "payments"
    exported = client.post("/api/export", data={"session_id": workspace_id})
    assert "payments-collections-report.xlsx" in exported.headers["content-disposition"]
    sessions.pop(workspace_id).dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert reopened.json()["analysis_mode"] == "payments"
    assert reopened.json()["mapping"]["payment_id"] == "payment_id"


def test_budget_actual_end_to_end_and_workspace_restore():
    content = b"budget_id,period,line_item,account_type,department,cost_center,actual_amount,budget_amount,forecast_amount,committed_amount,prior_year_amount\nB1,2026-01-01,Revenue,Revenue,Sales,CC1,120,100,115,0,90\nB2,2026-01-01,Marketing,Cost,Marketing,CC2,50,40,45,5,35\nB3,2026-02-01,Revenue,Revenue,Sales,CC1,80,100,90,0,85\n"
    upload = client.post("/api/upload", data={"analysis_mode": "budget"}, files={"file": ("budget.csv", content, "text/csv")})
    assert upload.status_code == 200
    workspace_id = upload.json()["session_id"]
    report = client.post("/api/report", data={"session_id": workspace_id})
    assert report.status_code == 200
    cards = {item["key"]: item["value"] for item in report.json()["cards"]}
    assert cards["variance"] == 10
    assert cards["adverse"] == 30
    answer_response = client.post("/api/ask", data={"session_id": workspace_id, "question": "What is adverse variance by department?"})
    assert answer_response.status_code == 200
    assert answer_response.json()["interpretation"]["metric"] == "adverse"
    coverage = client.post("/api/coverage", data={"session_id": workspace_id})
    assert coverage.json()["mode"] == "budget"
    exported = client.post("/api/export", data={"session_id": workspace_id})
    assert "budget-versus-actual-report.xlsx" in exported.headers["content-disposition"]
    sessions.pop(workspace_id).dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert reopened.json()["analysis_mode"] == "budget"
    assert reopened.json()["mapping"]["budget_id"] == "budget_id"


def test_bank_statement_end_to_end_and_workspace_restore(tmp_path: Path):
    path = tmp_path / "bank.csv"
    create_bank_csv(path)
    with path.open("rb") as source:
        upload = client.post("/api/upload", data={"analysis_mode": "banking"}, files={
            "file": (path.name, source, "text/csv")
        })
    assert upload.status_code == 200
    payload = upload.json()
    assert payload["analysis_mode"] == "banking"
    assert payload["mapping"]["transaction_date"] == "transaction_date"
    workspace_id = payload["session_id"]
    report = client.post("/api/report", data={"session_id": workspace_id})
    assert report.status_code == 200
    cards = {item["key"]: item["value"] for item in report.json()["cards"]}
    assert cards["net_movement"] == 8900
    answer_response = client.post("/api/ask", data={
        "session_id": workspace_id, "question": "What are cash outflows by category?"
    })
    assert answer_response.status_code == 200
    assert answer_response.json()["interpretation"]["metric"] == "outflows"
    coverage = client.post("/api/coverage", data={"session_id": workspace_id})
    assert coverage.json()["mode"] == "banking"
    exported = client.post("/api/export", data={"session_id": workspace_id})
    assert "bank-cash-flow-report.xlsx" in exported.headers["content-disposition"]
    sessions.pop(workspace_id).dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert reopened.status_code == 200
    assert reopened.json()["analysis_mode"] == "banking"
    assert reopened.json()["mapping"]["transaction_id"] == "transaction_id"


def test_customer_reputation_end_to_end_and_workspace_restore():
    content = b"review_id,review_date,source,customer_segment,package,topic,status,rating,nps_score,response_time_hours,resolved,refund_amount,repeat_customer\nR1,2026-01-01,Google,Couple,Nile Cruise,Guide,Responded,5,10,2,Yes,0,Yes\nR2,2026-01-02,Tripadvisor,Family,Red Sea,Hotel,Pending,2,4,,No,100,No\nR3,2026-02-01,Google,Couple,Nile Cruise,Transport,Responded,4,9,5,Yes,0,Yes\n"
    upload = client.post("/api/upload", data={"analysis_mode": "reputation"}, files={"file": ("reviews.csv", content, "text/csv")})
    assert upload.status_code == 200
    workspace_id = upload.json()["session_id"]
    report = client.post("/api/report", data={"session_id": workspace_id})
    assert report.status_code == 200
    cards = {item["key"]: item["value"] for item in report.json()["cards"]}
    assert cards["average_rating"] == pytest.approx(11 / 3)
    assert cards["nps"] == pytest.approx(100 / 3)
    answer_response = client.post("/api/ask", data={"session_id": workspace_id, "question": "What is average rating by package?"})
    assert answer_response.status_code == 200
    assert answer_response.json()["interpretation"]["metric"] == "average_rating"
    coverage = client.post("/api/coverage", data={"session_id": workspace_id})
    assert coverage.json()["mode"] == "reputation"
    exported = client.post("/api/export", data={"session_id": workspace_id})
    assert "customer-reputation-report.xlsx" in exported.headers["content-disposition"]
    sessions.pop(workspace_id).dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert reopened.json()["analysis_mode"] == "reputation"
    assert reopened.json()["mapping"]["review_id"] == "review_id"


def test_customer_loyalty_end_to_end_and_workspace_restore():
    content = b"customer_id,first_booking_date,last_booking_date,status,segment,loyalty_tier,acquisition_source,bookings_count,cancelled_bookings,revenue,net_profit,points_earned,points_redeemed,days_since_last_booking\nC1,2024-01-01,2026-03-01,Active,Couple,Gold,Referral,3,0,3000,900,1000,500,30\nC2,2025-05-01,2025-09-01,At risk,Family,Silver,Google Ads,1,0,1000,200,500,0,200\nC3,2025-02-01,2025-12-01,Active,Corporate,Gold,Travel Fair,2,1,1800,400,800,400,90\n"
    upload = client.post("/api/upload", data={"analysis_mode": "loyalty"}, files={"file": ("loyalty.csv", content, "text/csv")})
    assert upload.status_code == 200
    workspace_id = upload.json()["session_id"]
    report = client.post("/api/report", data={"session_id": workspace_id})
    assert report.status_code == 200
    cards = {item["key"]: item["value"] for item in report.json()["cards"]}
    assert cards["repeat_rate"] == pytest.approx(200 / 3)
    assert cards["at_risk"] == 1
    answer_response = client.post("/api/ask", data={"session_id": workspace_id, "question": "What is repeat-customer rate by segment?"})
    assert answer_response.status_code == 200
    assert answer_response.json()["interpretation"]["metric"] == "repeat_rate"
    coverage = client.post("/api/coverage", data={"session_id": workspace_id})
    assert coverage.json()["mode"] == "loyalty"
    exported = client.post("/api/export", data={"session_id": workspace_id})
    assert "customer-loyalty-report.xlsx" in exported.headers["content-disposition"]
    sessions.pop(workspace_id).dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert reopened.json()["analysis_mode"] == "loyalty"
    assert reopened.json()["mapping"]["customer_id"] == "customer_id"


def test_controlled_analysis_planner_builds_and_runs_only_allowlisted_steps():
    content = b"package,revenue,net_profit,pax,lead_source,status\nNile,1000,400,4,Referral,Confirmed\nDesert,800,120,5,Google Ads,Cancelled\n"
    upload = client.post("/api/upload", files={"file": ("planner.csv", content, "text/csv")})
    assert upload.status_code == 200
    workspace_id = upload.json()["session_id"]

    planned = client.post("/api/analysis-plan", data={
        "session_id": workspace_id,
        "objective": "Where are we losing profit and which products need attention?",
        "limit": 4,
    })
    assert planned.status_code == 200
    plan = planned.json()
    assert plan["mode"] == "travel"
    assert plan["control"] == "allowlisted_verified_questions_only"
    assert plan["steps"][0]["step_id"] in {"profitability", "portfolio_action", "unit_economics"}
    assert all(step["question"] in {task["question"] for task in server.PILOT_TASKS["travel"]} for step in plan["steps"])

    ready_step = next(step for step in plan["steps"] if step["status"] == "ready")
    executed = client.post("/api/analysis-plan/run", data={
        "session_id": workspace_id, "step_id": ready_step["step_id"],
    })
    assert executed.status_code == 200
    assert executed.json()["answer"]["result"] is not None
    assert client.post("/api/analysis-plan/run", data={
        "session_id": workspace_id, "step_id": "generated_sql",
    }).status_code == 400
    assert client.post("/api/analysis-plan", data={
        "session_id": workspace_id, "objective": "test", "limit": 7,
    }).status_code == 400

    actions = [event["action"] for event in client.get("/api/audit").json()["events"]]
    assert "analysis_plan_created" in actions
    assert "analysis_plan_step_run" in actions


def test_google_sheets_import_uses_standard_workspace_pipeline(monkeypatch):
    sheet_id = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
    workbook = (Path(server.__file__).parent.parent / "static" / "templates" / "read-my-data-travel-template.xlsx").read_bytes()

    async def fake_fetch(sheet_url, max_bytes):
        assert sheet_url.endswith("#gid=42")
        assert max_bytes == server.MAX_UPLOAD_BYTES
        return GoogleSheetReference(sheet_id, "42"), workbook

    monkeypatch.setattr(server, "fetch_google_sheet", fake_fetch)
    response = client.post("/api/google-sheets/import", data={
        "sheet_url": f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit#gid=42",
        "analysis_mode": "travel",
    })

    assert response.status_code == 200
    payload = response.json()
    assert payload["source"] == "google_sheets"
    assert payload["worksheet_gid"] == "42"
    assert payload["mapping"]["package"] == "package"
    assert payload["mapping"]["revenue"] == "revenue_usd"
    assert client.post("/api/report", data={"session_id": payload["session_id"]}).status_code == 200
    assert client.post("/api/analysis-plan", data={
        "session_id": payload["session_id"], "objective": "Find profit risks",
    }).status_code == 200
    workspace = client.post("/api/workspaces/open", data={"workspace_id": payload["session_id"]})
    assert workspace.status_code == 200
    assert workspace.json()["filename"].startswith("google-sheet-")
    actions = [event["action"] for event in client.get("/api/audit").json()["events"]]
    assert "google_sheet_imported" in actions


def test_google_sheets_import_rejects_non_google_links_without_fetching():
    response = client.post("/api/google-sheets/import", data={
        "sheet_url": "https://attacker.example/sheet.xlsx", "analysis_mode": "travel",
    })
    assert response.status_code == 400
    assert "docs.google.com" in response.json()["detail"]


def test_saved_recurring_reports_persist_filters_rerun_and_delete():
    content = b"booking_id,package,status,revenue,net_profit,booking_date\nB1,Nile,Confirmed,1000,400,2026-01-05\nB2,Desert,Cancelled,700,50,2026-02-05\nB3,Nile,Confirmed,1200,500,2026-03-05\n"
    upload = client.post("/api/upload", files={"file": ("recurring.csv", content, "text/csv")})
    assert upload.status_code == 200
    workspace_id = upload.json()["session_id"]

    created = client.post("/api/saved-reports", data={
        "session_id": workspace_id, "name": "Quarterly confirmed bookings",
        "start_date": "2026-01-01", "end_date": "2026-03-31", "status": "Confirmed",
    })
    assert created.status_code == 200
    report_id = created.json()["id"]
    assert created.json()["filters"] == {
        "start_date": "2026-01-01", "end_date": "2026-03-31", "status": "Confirmed",
    }
    assert created.json()["run_count"] == 0
    duplicate = client.post("/api/saved-reports", data={
        "session_id": workspace_id, "name": "quarterly confirmed bookings",
    })
    assert duplicate.status_code == 409

    listed = client.get("/api/saved-reports", params={"workspace_id": workspace_id}).json()["reports"]
    assert [item["id"] for item in listed] == [report_id]
    updated = client.post("/api/saved-reports/update", data={
        "report_id": report_id, "name": "Confirmed booking review",
        "start_date": "2026-01-01", "end_date": "2026-03-31", "status": "Confirmed",
    })
    assert updated.status_code == 200
    assert updated.json()["name"] == "Confirmed booking review"

    sessions.pop(workspace_id).dataset.close()
    executed = client.post("/api/saved-reports/run", data={"report_id": report_id})
    assert executed.status_code == 200
    assert executed.json()["report"]["active_filters"]["status"] == "Confirmed"
    assert executed.json()["saved_report"]["run_count"] == 1
    assert executed.json()["saved_report"]["last_run_at"] is not None

    assert client.post("/api/saved-reports/delete", data={"report_id": report_id}).status_code == 200
    assert client.get("/api/saved-reports", params={"workspace_id": workspace_id}).json()["reports"] == []
    assert client.post("/api/saved-reports/run", data={"report_id": report_id}).status_code == 404
    actions = [event["action"] for event in client.get("/api/audit").json()["events"]]
    assert {"saved_report_created", "saved_report_updated", "saved_report_run", "saved_report_deleted"} <= set(actions)


def test_saved_report_schedules_can_run_pause_update_and_delete():
    content = b"booking_id,package,status,revenue,net_profit,booking_date\nB1,Nile,Confirmed,1000,400,2026-01-05\n"
    upload = client.post("/api/upload", files={"file": ("scheduled.csv", content, "text/csv")})
    workspace_id = upload.json()["session_id"]
    report = client.post("/api/saved-reports", data={
        "session_id": workspace_id, "name": "Daily agency pulse",
    }).json()

    created = client.post("/api/report-schedules", data={
        "report_id": report["id"], "cadence": "daily", "time_of_day": "09:00",
        "timezone": "Africa/Cairo", "enabled": "true",
    })
    assert created.status_code == 200
    schedule = created.json()
    assert schedule["enabled"] is True
    assert schedule["next_run_at"] is not None
    assert schedule["last_status"] == "never_run"

    listed = client.get("/api/report-schedules", params={"workspace_id": workspace_id}).json()["schedules"]
    assert [item["id"] for item in listed] == [schedule["id"]]
    run = client.post("/api/report-schedules/run", data={"schedule_id": schedule["id"]})
    assert run.status_code == 200
    assert run.json()["schedule"]["last_status"] == "success"
    assert run.json()["schedule"]["run_count"] == 1
    saved = client.get("/api/saved-reports").json()["reports"][0]
    assert saved["run_count"] == 1

    server.workspace_store.upsert_report_schedule(
        schedule["id"], report["id"], workspace_id, "local",
        {"cadence": "daily", "time_of_day": "09:00", "timezone": "Africa/Cairo",
         "weekday": None, "day_of_month": None}, True, 0,
    )
    assert server.run_due_report_schedules() == 1
    refreshed = client.get("/api/report-schedules").json()["schedules"][0]
    assert refreshed["run_count"] == 2
    assert refreshed["last_status"] == "success"

    paused = client.post("/api/report-schedules/toggle", data={
        "schedule_id": schedule["id"], "enabled": "false",
    }).json()
    assert paused["enabled"] is False
    assert paused["next_run_at"] is None

    updated = client.post("/api/report-schedules", data={
        "report_id": report["id"], "cadence": "weekly", "time_of_day": "10:15",
        "timezone": "UTC", "weekday": "2", "enabled": "true",
    }).json()
    assert updated["id"] == schedule["id"]
    assert updated["cadence"] == "weekly"
    assert updated["weekday"] == 2
    assert client.post("/api/report-schedules/delete", data={
        "schedule_id": schedule["id"],
    }).status_code == 200
    assert client.get("/api/report-schedules").json()["schedules"] == []


def test_report_schedule_validation_and_cascade_delete():
    content = b"booking_id,package,status,revenue,net_profit,booking_date\nB1,Nile,Confirmed,1000,400,2026-01-05\n"
    workspace_id = client.post(
        "/api/upload", files={"file": ("schedule-validation.csv", content, "text/csv")},
    ).json()["session_id"]
    report = client.post("/api/saved-reports", data={
        "session_id": workspace_id, "name": "Monthly review",
    }).json()
    invalid = client.post("/api/report-schedules", data={
        "report_id": report["id"], "cadence": "monthly", "time_of_day": "09:00",
        "timezone": "UTC", "day_of_month": "31",
    })
    assert invalid.status_code == 400
    valid = client.post("/api/report-schedules", data={
        "report_id": report["id"], "cadence": "monthly", "time_of_day": "09:00",
        "timezone": "UTC", "day_of_month": "15",
    })
    assert valid.status_code == 200
    assert client.post("/api/saved-reports/delete", data={"report_id": report["id"]}).status_code == 200
    assert client.get("/api/report-schedules").json()["schedules"] == []


def test_secure_report_delivery_link_download_limit_rotation_and_revocation(monkeypatch):
    content = b"booking_id,package,status,revenue,net_profit,booking_date\nB1,Nile,Confirmed,1000,400,2026-01-05\n"
    workspace_id = client.post(
        "/api/upload", files={"file": ("delivery.csv", content, "text/csv")},
    ).json()["session_id"]
    report = client.post("/api/saved-reports", data={
        "session_id": workspace_id, "name": "Board / Weekly Review",
    }).json()

    created = client.post("/api/report-deliveries", data={
        "report_id": report["id"], "expires_in_days": "7", "max_downloads": "1",
    })
    assert created.status_code == 200
    payload = created.json()
    assert payload["url_path"].startswith("/shared/reports/")
    assert "artifact_path" not in payload["delivery"]
    assert "owner_id" not in payload["delivery"]
    assert payload["delivery"]["filename"] == "Board-Weekly-Review.xlsx"

    monkeypatch.setattr(server, "AUTH_PASSWORD", "delivery-password")
    client.cookies.clear()
    downloaded = client.get(payload["url_path"])
    assert downloaded.status_code == 200
    assert downloaded.content.startswith(b"PK")
    assert "Board-Weekly-Review.xlsx" in downloaded.headers["content-disposition"]
    assert downloaded.headers["cache-control"] == "no-store, private"
    assert client.get(payload["url_path"]).status_code == 410
    monkeypatch.setattr(server, "AUTH_PASSWORD", None)

    listed = client.get("/api/report-deliveries").json()["deliveries"]
    assert listed[0]["download_count"] == 1
    assert "token" not in json.dumps(listed)

    rotated = client.post("/api/report-deliveries", data={
        "report_id": report["id"], "expires_in_days": "1", "max_downloads": "2",
    }).json()
    assert rotated["url_path"] != payload["url_path"]
    old = client.get("/api/report-deliveries").json()["deliveries"]
    assert old[1]["revoked"] is True
    assert client.post("/api/report-deliveries/revoke", data={
        "delivery_id": rotated["delivery"]["id"],
    }).status_code == 200
    assert client.get(rotated["url_path"]).status_code == 410


def test_secure_report_delivery_validation_and_workspace_cleanup():
    content = b"booking_id,package,status,revenue,net_profit,booking_date\nB1,Nile,Confirmed,1000,400,2026-01-05\n"
    workspace_id = client.post(
        "/api/upload", files={"file": ("delivery-cleanup.csv", content, "text/csv")},
    ).json()["session_id"]
    report = client.post("/api/saved-reports", data={
        "session_id": workspace_id, "name": "Cleanup report",
    }).json()
    invalid = client.post("/api/report-deliveries", data={
        "report_id": report["id"], "expires_in_days": "31", "max_downloads": "0",
    })
    assert invalid.status_code == 400
    created = client.post("/api/report-deliveries", data={
        "report_id": report["id"], "expires_in_days": "7", "max_downloads": "5",
    }).json()
    internal = server.workspace_store.get_report_delivery(created["delivery"]["id"], "local")
    artifact = Path(internal["artifact_path"])
    assert artifact.is_file()
    assert client.post("/api/workspaces/delete", data={"workspace_id": workspace_id}).status_code == 200
    assert not artifact.exists()
    assert client.get("/api/report-deliveries").json()["deliveries"] == []
    assert client.get(created["url_path"]).status_code == 410


def test_email_report_delivery_configuration_success_and_failure(monkeypatch):
    content = b"booking_id,package,status,revenue,net_profit,booking_date\nB1,Nile,Confirmed,1000,400,2026-01-05\n"
    workspace_id = client.post(
        "/api/upload", files={"file": ("email-delivery.csv", content, "text/csv")},
    ).json()["session_id"]
    report = client.post("/api/saved-reports", data={
        "session_id": workspace_id, "name": "Email management report",
    }).json()
    assert client.get("/api/report-deliveries/email/status").json()["configured"] is False
    unconfigured = client.post("/api/report-deliveries/email", data={
        "report_id": report["id"], "recipient": "manager@example.com",
    })
    assert unconfigured.status_code == 503

    monkeypatch.setenv("READMYDATA_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("READMYDATA_EMAIL_FROM", "reports@example.com")
    monkeypatch.setenv("READMYDATA_PUBLIC_BASE_URL", "https://reports.example.com")
    sent = []
    monkeypatch.setattr(server, "send_report_email", lambda *args: sent.append(args))
    response = client.post("/api/report-deliveries/email", data={
        "report_id": report["id"], "recipient": "manager@example.com",
        "expires_in_days": "7", "max_downloads": "4",
    })
    assert response.status_code == 200
    assert response.json()["sent"] is True
    assert sent[0][1] == "manager@example.com"
    assert sent[0][2] == "Email management report"
    assert sent[0][3].startswith("https://reports.example.com/shared/reports/")
    assert sent[0][4:] == (7, 4)
    assert len(client.get("/api/report-deliveries").json()["deliveries"]) == 1

    invalid = client.post("/api/report-deliveries/email", data={
        "report_id": report["id"], "recipient": "Manager <manager@example.com>",
    })
    assert invalid.status_code == 400

    def fail(*_):
        raise OSError("SMTP unavailable")

    monkeypatch.setattr(server, "send_report_email", fail)
    failed = client.post("/api/report-deliveries/email", data={
        "report_id": report["id"], "recipient": "manager@example.com",
    })
    assert failed.status_code == 502
    deliveries = client.get("/api/report-deliveries").json()["deliveries"]
    assert len(deliveries) == 1
    assert deliveries[0]["revoked"] is False
    actions = [event["action"] for event in client.get("/api/audit").json()["events"]]
    assert "report_email_sent" in actions
    assert "report_email_failed" in actions


def test_persistent_management_dashboard_combines_refreshes_and_cleans_up_reports():
    first_content = b"booking_id,package,status,revenue,net_profit,booking_date\nB1,Nile,Confirmed,1000,400,2026-01-05\n"
    second_content = b"booking_id,package,status,revenue,net_profit,booking_date\nB2,Desert,Confirmed,800,200,2026-02-05\n"
    first_workspace = client.post(
        "/api/upload", files={"file": ("north.csv", first_content, "text/csv")},
    ).json()["session_id"]
    second_workspace = client.post(
        "/api/upload", files={"file": ("south.csv", second_content, "text/csv")},
    ).json()["session_id"]
    first_report = client.post("/api/saved-reports", data={
        "session_id": first_workspace, "name": "North agency pulse",
    }).json()
    second_report = client.post("/api/saved-reports", data={
        "session_id": second_workspace, "name": "South agency pulse",
    }).json()

    created = client.post("/api/management-dashboards", data={"name": "Executive overview"})
    assert created.status_code == 200
    dashboard_id = created.json()["id"]
    duplicate = client.post("/api/management-dashboards", data={"name": "executive overview"})
    assert duplicate.status_code == 409
    assert client.get("/api/management-dashboards").json()["dashboards"][0]["item_count"] == 0

    first_add = client.post("/api/management-dashboards/items", data={
        "dashboard_id": dashboard_id, "report_id": first_report["id"],
    })
    assert first_add.status_code == 200
    first_item = first_add.json()["items"][0]
    assert first_item["last_status"] == "success"
    assert first_item["snapshot"]["cards"]
    assert first_item["workspace_filename"] == "north.csv"
    assert client.post("/api/management-dashboards/items", data={
        "dashboard_id": dashboard_id, "report_id": first_report["id"],
    }).status_code == 409

    second_add = client.post("/api/management-dashboards/items", data={
        "dashboard_id": dashboard_id, "report_id": second_report["id"],
    })
    assert second_add.status_code == 200
    assert len(second_add.json()["items"]) == 2
    before = second_add.json()["items"][0]["refreshed_at"]
    refreshed = client.post("/api/management-dashboards/refresh", data={
        "dashboard_id": dashboard_id,
    })
    assert refreshed.status_code == 200
    assert all(item["last_status"] == "success" for item in refreshed.json()["items"])
    assert refreshed.json()["items"][0]["refreshed_at"] >= before

    renamed = client.post("/api/management-dashboards/update", data={
        "dashboard_id": dashboard_id, "name": "Owner briefing",
    })
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Owner briefing"

    assert client.post("/api/workspaces/delete", data={"workspace_id": first_workspace}).status_code == 200
    remaining = client.get(f"/api/management-dashboards/{dashboard_id}").json()["items"]
    assert len(remaining) == 1
    assert remaining[0]["saved_report_id"] == second_report["id"]
    assert client.post("/api/management-dashboards/items/delete", data={
        "item_id": remaining[0]["id"],
    }).status_code == 200
    assert client.get(f"/api/management-dashboards/{dashboard_id}").json()["items"] == []
    assert client.post("/api/management-dashboards/delete", data={
        "dashboard_id": dashboard_id,
    }).status_code == 200
    assert client.get("/api/management-dashboards").json()["dashboards"] == []
    actions = [event["action"] for event in client.get("/api/audit").json()["events"]]
    assert {"management_dashboard_created", "management_dashboard_item_added",
            "management_dashboard_refreshed", "management_dashboard_deleted"} <= set(actions)


def test_rejects_unsupported_file_type():
    response = client.post("/api/upload", files={"file": ("notes.txt", b"hello", "text/plain")})
    assert response.status_code == 400


def test_rejects_malformed_xlsx_before_parsing():
    response = client.post("/api/upload", files={
        "file": ("broken.xlsx", b"not an excel archive", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    })
    assert response.status_code == 400
    assert "not a valid Excel archive" in response.json()["detail"]


def test_rejects_xlsx_with_excessive_expansion(monkeypatch):
    stream = BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types />")
        archive.writestr("xl/worksheets/sheet1.xml", "0" * 2_000)
    monkeypatch.setattr(server, "MAX_XLSX_UNCOMPRESSED_BYTES", 1_000)
    response = client.post("/api/upload", files={
        "file": ("expanded.xlsx", stream.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    })
    assert response.status_code == 400
    assert "safety limit" in response.json()["detail"]


def test_rejects_xlsx_with_unsafe_internal_path():
    stream = BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types />")
        archive.writestr("../outside.xml", "unsafe")
    response = client.post("/api/upload", files={
        "file": ("unsafe.xlsx", stream.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    })
    assert response.status_code == 400
    assert "unsafe internal path" in response.json()["detail"]


def test_rejects_zip_file_disguised_as_csv():
    response = client.post("/api/upload", files={
        "file": ("disguised.csv", b"PK\x03\x04not really csv", "text/csv")
    })
    assert response.status_code == 400
    assert "do not match" in response.json()["detail"]


def test_mapping_can_be_corrected_before_analysis():
    content = b"tour_name,booking_state,sales_value,margin_value\nNile,Confirmed,100,40\nDesert,Cancelled,90,20\n"
    upload = client.post("/api/upload", files={"file": ("custom.csv", content, "text/csv")})
    payload = upload.json()
    mapping = {"package": "tour_name", "status": "booking_state", "revenue": "sales_value", "net_profit": "margin_value"}
    update = client.post("/api/mapping", data={"session_id": payload["session_id"], "mapping_json": json.dumps(mapping)})
    assert update.status_code == 200
    response = client.post("/api/ask", data={"session_id": payload["session_id"], "question": "highest net profit by package"})
    assert response.json()["result"]["rows"] == [["Nile", 40]]


def test_business_status_definitions_are_saved_and_restored():
    content = b"package,status,revenue,net_profit\nNile,Won,100,40\nDesert,Lost,80,10\n"
    payload = client.post("/api/upload", files={"file": ("statuses.csv", content, "text/csv")}).json()
    rules = {
        "confirmed_statuses": ["Won"], "cancelled_statuses": ["Lost"],
        "deposit_pending_statuses": [], "materiality_threshold_percent": 20.0,
        "monthly_change_threshold_percent": 50.0,
        "trend_granularity": "monthly", "fiscal_year_start_month": 1,
        "reporting_scope": "all",
        "profit_definition": "mapped_net_profit",
        "conversion_definition": "confirmed_bookings_over_all_rows",
    }
    saved = client.post("/api/travel-rules", data={
        "session_id": payload["session_id"], "rules_json": json.dumps(rules)
    })
    assert saved.status_code == 200
    sessions.pop(payload["session_id"]).dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": payload["session_id"]})
    assert reopened.json()["business_rules"] == rules
    report = client.post("/api/report", data={"session_id": payload["session_id"]}).json()
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert cards["cancellation_rate"] == 50


def test_health_report_endpoint():
    content = b"package,status,revenue_usd,net_profit_usd,pax,booking_date\nNile,Confirmed,100,40,2,2026-01-01\nDesert,Cancelled,90,20,1,2026-02-01\n"
    upload = client.post("/api/upload", files={"file": ("agency.csv", content, "text/csv")}).json()
    response = client.post("/api/report", data={"session_id": upload["session_id"]})
    assert response.status_code == 200
    cards = {card["key"]: card["value"] for card in response.json()["cards"]}
    assert cards["revenue"] == 190
    assert cards["net_profit"] == 60


def test_health_report_endpoint_validates_date_range():
    content = b"package,revenue_usd,net_profit_usd,booking_date\nNile,100,40,2026-01-01\n"
    upload = client.post("/api/upload", files={"file": ("agency.csv", content, "text/csv")}).json()
    response = client.post("/api/report", data={
        "session_id": upload["session_id"], "start_date": "2026-02-01", "end_date": "2026-01-01"
    })
    assert response.status_code == 400
    assert "Start date" in response.json()["detail"]


def test_travel_report_exports_filtered_excel_workbook():
    content = b"package,status,revenue_usd,net_profit_usd,pax,booking_date\nNile,Confirmed,100,40,2,2026-01-01\nDesert,Cancelled,90,20,1,2026-02-01\n"
    upload = client.post("/api/upload", files={"file": ("agency.csv", content, "text/csv")}).json()
    response = client.post("/api/export", data={
        "session_id": upload["session_id"], "status": "Confirmed"
    })
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/vnd.openxmlformats")
    workbook = load_workbook(BytesIO(response.content), data_only=False)
    assert "Executive Summary" in workbook.sheetnames
    assert "Performance Trend" in workbook.sheetnames
    assert workbook["Executive Summary"]["B5"].value == 1
    assert workbook["Performance Trend"]._charts


def test_excel_export_neutralizes_formula_like_uploaded_text():
    content = b"package,revenue,net_profit\n=2+2,100,40\n@malicious,50,10\n"
    upload = client.post("/api/upload", files={"file": ("formula.csv", content, "text/csv")}).json()
    response = client.post("/api/export", data={"session_id": upload["session_id"]})
    assert response.status_code == 200
    workbook = load_workbook(BytesIO(response.content), data_only=False)
    sheet = workbook["Packages by total profit"]
    values = {sheet["A5"].value, sheet["A6"].value}
    assert values == {"'=2+2", "'@malicious"}
    assert sheet["A5"].data_type == "s"
    assert sheet["A6"].data_type == "s"


def test_uploaded_workspace_can_be_listed_restored_and_deleted():
    content = b"package,revenue_usd,net_profit_usd\nNile,100,40\n"
    payload = client.post(
        "/api/upload", files={"file": ("saved-agency.csv", content, "text/csv")}
    ).json()
    workspace_id = payload["session_id"]

    listed = client.get("/api/workspaces")
    assert any(item["id"] == workspace_id for item in listed.json()["workspaces"])

    session = sessions.pop(workspace_id)
    session.dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert reopened.status_code == 200
    assert reopened.json()["filename"] == "saved-agency.csv"
    report = client.post("/api/report", data={"session_id": workspace_id})
    assert report.status_code == 200

    deleted = client.post("/api/workspaces/delete", data={"workspace_id": workspace_id})
    assert deleted.status_code == 200
    missing = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert missing.status_code == 404


def test_encrypted_workspace_is_materialized_only_while_open(tmp_path: Path, monkeypatch):
    encrypted_store = WorkspaceStore(tmp_path / "encrypted-data", "test encryption passphrase")
    monkeypatch.setattr(server, "workspace_store", encrypted_store)
    content = b"package,revenue,net_profit\nNile,100,40\n"
    payload = client.post("/api/upload", files={
        "file": ("private.csv", content, "text/csv")
    }).json()
    workspace_id = payload["session_id"]
    record = encrypted_store.get(workspace_id)
    stored = Path(record["file_path"])
    assert stored.suffix == ".enc"
    assert stored.exists()
    assert b"Nile" not in stored.read_bytes()
    assert not (encrypted_store.upload_dir / f"{workspace_id}.csv").exists()

    sessions.pop(workspace_id).dataset.close()
    reopened = client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    assert reopened.status_code == 200
    runtime_path = Path(sessions[workspace_id].dataset.path)
    assert runtime_path.parent == encrypted_store.runtime_dir
    assert runtime_path.exists()

    deleted = client.post("/api/workspaces/delete", data={"workspace_id": workspace_id})
    assert deleted.status_code == 200
    assert not stored.exists()
    assert not runtime_path.exists()


def test_encrypted_store_removes_stale_runtime_files_on_startup(tmp_path: Path):
    root = tmp_path / "encrypted-data"
    runtime = root / "runtime"
    runtime.mkdir(parents=True)
    stale = runtime / "stale.csv"
    stale.write_text("plaintext")
    WorkspaceStore(root, "test encryption passphrase")
    assert not stale.exists()


def test_audit_trail_records_workspace_actions_without_row_data():
    content = b"package,revenue,net_profit\nNile,100,40\n"
    payload = client.post("/api/upload", files={
        "file": ("audited.csv", content, "text/csv")
    }).json()
    workspace_id = payload["session_id"]
    client.post("/api/export", data={"session_id": workspace_id})
    client.post("/api/workspaces/open", data={"workspace_id": workspace_id})
    client.post("/api/workspaces/delete", data={"workspace_id": workspace_id})
    response = client.get("/api/audit")
    assert response.status_code == 200
    events = response.json()["events"]
    actions = {event["action"] for event in events}
    assert {"workspace_uploaded", "report_exported", "workspace_opened", "workspace_deleted"} <= actions
    serialized = json.dumps(events)
    assert '"Nile"' not in serialized
    assert all("password" not in event["details"] for event in events)


def test_retention_policy_deletes_inactive_old_workspaces(monkeypatch):
    content = b"package,revenue,net_profit\nNile,100,40\n"
    payload = client.post("/api/upload", files={
        "file": ("expired.csv", content, "text/csv")
    }).json()
    workspace_id = payload["session_id"]
    stored = Path(server.workspace_store.get(workspace_id)["file_path"])
    sessions.pop(workspace_id).dataset.close()
    old_timestamp = 1_600_000_000
    with server.workspace_store._connect() as connection:
        connection.execute(
            "UPDATE workspaces SET updated_at = ? WHERE id = ?",
            (old_timestamp, workspace_id),
        )
    monkeypatch.setattr(server, "RETENTION_DAYS", 30)
    listed = client.get("/api/workspaces")
    assert listed.json()["workspaces"] == []
    assert not stored.exists()
    actions = {event["action"] for event in client.get("/api/audit").json()["events"]}
    assert "workspace_retention_deleted" in actions


def test_storage_status_reports_policy_and_usage(monkeypatch):
    monkeypatch.setattr(server, "RETENTION_DAYS", 45)
    content = b"package,revenue,net_profit\nNile,100,40\n"
    client.post("/api/upload", files={"file": ("stored.csv", content, "text/csv")})
    response = client.get("/api/storage/status")
    assert response.status_code == 200
    data = response.json()
    assert data["workspace_count"] == 1
    assert data["stored_bytes"] > 0
    assert data["retention_days"] == 45


def test_explicit_answer_feedback_is_saved_and_exported_safely():
    content = b"package,revenue,net_profit\nNile,100,40\n"
    payload = client.post("/api/upload", files={
        "file": ("pilot.csv", content, "text/csv")
    }).json()
    saved = client.post("/api/feedback", data={
        "session_id": payload["session_id"], "question": "=2+2",
        "rating": "needs_review", "notes": "@review this",
        "review_category": "wrong_metric",
        "interpretation_json": json.dumps({"metric": "net_profit"}),
    })
    assert saved.status_code == 200
    assert saved.json()["feedback_id"] > 0
    feedback = server.workspace_store.list_feedback()
    assert feedback[0]["question"] == "=2+2"
    assert feedback[0]["interpretation"] == {"metric": "net_profit"}
    assert feedback[0]["review_category"] == "wrong_metric"
    client.post("/api/feedback", data={
        "session_id": payload["session_id"], "question": "profit by package",
        "rating": "correct", "notes": "", "interpretation_json": json.dumps({"metric": "net_profit"}),
    })
    summary = client.get("/api/feedback/summary")
    assert summary.status_code == 200
    assert summary.json() == {
        "total": 2, "correct": 1, "needs_review": 1, "correct_rate": 50.0,
        "needs_review_rate": 50.0,
        "categorized_review_count": 1,
        "uncategorized_review_count": 0,
        "interpretation_error_count": 1,
        "interpretation_error_rate": 50.0,
        "review_categories": [{"category": "wrong_metric", "count": 1}],
        "terminology": {
            "confusion_count": 0,
            "identified_term_count": 0,
            "unidentified_term_count": 0,
            "terms": [],
            "by_mode": {},
        },
        "by_mode": {"travel": {
            "total": 2, "correct": 1, "needs_review": 1, "interpretation_errors": 1,
        }},
        "top_review_metrics": [{"metric": "net_profit", "count": 1}],
        "regression_candidate_count": 1,
        "first_use": {
            "workspace_count": 1,
            "workspaces_with_successful_answer": 0,
            "workspaces_without_successful_answer": 1,
            "median_upload_to_first_successful_answer_seconds": None,
            "pilot_run_count": 0,
            "pilot_runs_with_successful_answer": 0,
            "pilot_runs_without_successful_answer": 0,
            "pilot_first_answer_rate": None,
            "median_pilot_to_first_successful_answer_seconds": None,
            "by_mode": {},
        },
            "mapping_reliability": {
            "evaluated_workspaces": 1,
            "complete_on_upload": 1,
            "automatic_complete_rate": 100.0,
            "workspaces_manually_corrected": 0,
            "manual_correction_rate": 0.0,
            "correction_events": 0,
            "corrected_field_total": 0,
            "failed_mapping_attempts": 0,
            "most_corrected_fields": [],
            "most_missing_initial_fields": [],
            "failure_reasons": [],
            "by_mode": {"travel": {
                "evaluated_workspaces": 1,
                "complete_on_upload": 1,
                "corrected_workspaces": 0,
                "failed_attempts": 0,
                "automatic_complete_rate": 100.0,
                "manual_correction_rate": 0.0,
                }},
            },
            "question_coverage": {
                "total_questions": 0,
                "supported_questions": 0,
                "unsupported_questions": 0,
                "unsupported_rate": None,
                "unique_unsupported_questions": 0,
                "unsupported_families": [],
                "top_unsupported_questions": [],
                "by_mode": {},
            },
        }

    exported = client.get("/api/feedback/export")
    assert exported.status_code == 200
    text = exported.content.decode("utf-8-sig")
    assert "'=2+2" in text
    assert "'@review this" in text
    assert "review_category" in text.splitlines()[0]
    assert "review_term" in text.splitlines()[0]
    assert "wrong_metric" in text
    candidates = client.get("/api/feedback/regression-export")
    assert candidates.status_code == 200
    assert candidates.json() == [{
        "mode": "travel", "question": "profit by package", "supported": True,
        "expect": {"metric": "net_profit"},
    }]


def test_feedback_rejects_invalid_rating():
    content = b"package,revenue,net_profit\nNile,100,40\n"
    payload = client.post("/api/upload", files={
        "file": ("pilot.csv", content, "text/csv")
    }).json()
    response = client.post("/api/feedback", data={
        "session_id": payload["session_id"], "question": "profit by package",
        "rating": "maybe", "interpretation_json": "{}",
    })
    assert response.status_code == 400

    invalid_category = client.post("/api/feedback", data={
        "session_id": payload["session_id"], "question": "profit by package",
        "rating": "needs_review", "review_category": "not-a-category",
        "interpretation_json": "{}",
    })
    assert invalid_category.status_code == 400

    missing_term = client.post("/api/feedback", data={
        "session_id": payload["session_id"], "question": "What is margin?",
        "rating": "needs_review", "review_category": "terminology_confusion",
        "interpretation_json": "{}",
    })
    assert missing_term.status_code == 400


def test_terminology_confusion_ranks_normalized_terms_by_mode():
    content = b"package,revenue,net_profit\nNile,100,40\n"
    payload = client.post("/api/upload", files={
        "file": ("terminology.csv", content, "text/csv"),
    }).json()
    for term in ("Gross Margin", "  gross   margin  "):
        saved = client.post("/api/feedback", data={
            "session_id": payload["session_id"], "question": "Is the margin healthy?",
            "rating": "needs_review", "review_category": "terminology_confusion",
            "review_term": term, "notes": "Use plain language.",
            "interpretation_json": json.dumps({"metric": "gross_margin"}),
        })
        assert saved.status_code == 200

    items = server.workspace_store.list_feedback()
    assert items[0]["review_term"] == "gross margin"
    summary = client.get("/api/feedback/summary").json()
    assert summary["terminology"] == {
        "confusion_count": 2,
        "identified_term_count": 2,
        "unidentified_term_count": 0,
        "terms": [{"term": "gross margin", "count": 2}],
        "by_mode": {"travel": [{"term": "gross margin", "count": 2}]},
    }
    exported = client.get("/api/feedback/export").content.decode("utf-8-sig")
    assert "terminology_confusion,gross margin" in exported


def test_pilot_release_scorecard_uses_pilot_only_data_and_versioned_gates():
    empty = client.get("/api/pilot/scorecard")
    assert empty.status_code == 200
    assert empty.json()["scorecards"]["overall"]["release_status"] == "insufficient_data"

    content = b"package,revenue,net_profit\nNile,100,40\n"
    for index in range(5):
        payload = client.post("/api/upload", files={
            "file": (f"pilot-{index}.csv", content, "text/csv"),
        }).json()
        workspace_id = payload["session_id"]
        run = server.workspace_store.create_pilot_run(
            f"release-run-{index}", workspace_id, "local", "travel",
            f"AGENCY-{index}", "travel_agency", "real_anonymized", "passed",
        )
        server.workspace_store.mark_first_successful_answer(workspace_id, "local", run["id"])
        for task in server.PILOT_TASKS["travel"]:
            server.workspace_store.record_feedback(
                workspace_id, "travel", task["question"], "correct", "", {"supported": True},
                owner_id="local", pilot_run_id=run["id"], pilot_task=task["key"],
            )
            server.workspace_store.record_question_event(
                workspace_id, "local", "travel", task["question"], task["question"].lower(),
                task["key"], True, "", {"supported": True}, run["id"],
            )
        server.workspace_store.complete_pilot_run(run["id"], "local")

    synthetic_payload = client.post("/api/upload", files={
        "file": ("synthetic.csv", content, "text/csv"),
    }).json()
    synthetic_run = server.workspace_store.create_pilot_run(
        "synthetic-run", synthetic_payload["session_id"], "local", "travel",
        "SYNTHETIC", "travel_agency", "synthetic",
    )
    server.workspace_store.record_feedback(
        synthetic_payload["session_id"], "travel", "Bad synthetic answer", "needs_review", "",
        {"supported": False}, owner_id="local", pilot_run_id=synthetic_run["id"],
        pilot_task=server.PILOT_TASKS["travel"][0]["key"], review_category="wrong_metric",
    )
    server.workspace_store.record_question_event(
        synthetic_payload["session_id"], "local", "travel", "Unsupported synthetic request",
        "unsupported synthetic request", "other_travel", False, "", {"supported": False},
        synthetic_run["id"],
    )
    server.workspace_store.complete_pilot_run(synthetic_run["id"], "local")

    response = client.get("/api/pilot/scorecard")
    assert response.status_code == 200
    result = response.json()
    assert result["thresholds_version"] == 1
    overall = result["scorecards"]["overall"]
    assert overall["release_status"] == "ready"
    assert overall["observed_runs"] == 6
    assert overall["started_runs"] == 5
    assert overall["excluded_runs"] == 1
    assert overall["evidence_by_origin"] == {"real_anonymized": 5, "synthetic": 1}
    assert overall["completed_runs"] == 5
    assert overall["rated_answers"] == 30
    assert overall["tracked_questions"] == 30
    assert overall["evaluated_workspaces"] == 5
    assert overall["blocking_metrics"] == []
    assert all(gate["status"] == "pass" for gate in overall["gates"])
    assert result["scorecards"]["travel"]["release_status"] == "ready"
    assert "financial" not in result["scorecards"]

    exported = client.get("/api/pilot/scorecard/export")
    assert exported.status_code == 200
    text = exported.content.decode("utf-8-sig")
    assert "thresholds_version,scope,release_status,observed_runs,qualified_runs" in text.splitlines()[0]
    assert "overall,ready" in text
    assert "answer_correct_rate,100.0,85.0,minimum,percent,pass" in text


def test_real_pilot_privacy_check_blocks_direct_identifier_headers():
    content = b"package,revenue,net_profit,customer_email,passenger_name\nNile,100,40,a@example.com,Alice\n"
    payload = client.post("/api/upload", files={
        "file": ("identified.csv", content, "text/csv"),
    }).json()
    session_id = payload["session_id"]

    assessment = client.post("/api/pilot/privacy-check", data={"session_id": session_id})
    assert assessment.status_code == 200
    assert assessment.json()["status"] == "review_required"
    assert assessment.json()["scope"] == "headers_and_statement_labels_only"
    assert {item["field"] for item in assessment.json()["flagged_fields"]} == {
        "customer_email", "passenger_name",
    }

    real = client.post("/api/pilot/start", data={
        "session_id": session_id, "participant_code": "REAL-PII",
        "business_type": "travel_agency", "data_origin": "real_anonymized",
        "consent_confirmed": "true", "anonymized_confirmed": "true",
    })
    assert real.status_code == 400
    assert "privacy intake check" in real.json()["detail"]

    synthetic = client.post("/api/pilot/start", data={
        "session_id": session_id, "participant_code": "SYNTHETIC-PII",
        "business_type": "travel_agency", "data_origin": "synthetic",
        "consent_confirmed": "true", "anonymized_confirmed": "true",
    })
    assert synthetic.status_code == 200
    assert synthetic.json()["run"]["privacy_status"] == "review_required"
    assert synthetic.json()["run"]["privacy_flags"] == ["customer_email", "passenger_name"]


def test_mapping_reliability_tracks_initial_gaps_corrections_and_failed_attempts():
    complete = b"package,revenue,net_profit\nNile,100,40\n"
    assert client.post("/api/upload", files={
        "file": ("complete.csv", complete, "text/csv")
    }).status_code == 200

    incomplete = b"col_a,col_b,col_c\nNile,100,40\n"
    payload = client.post("/api/upload", files={
        "file": ("unusual.csv", incomplete, "text/csv")
    }).json()
    session_id = payload["session_id"]
    assert payload["mapping"] == {}

    corrected = client.post("/api/mapping", data={
        "session_id": session_id,
        "mapping_json": json.dumps({
            "package": "col_a", "revenue": "col_b", "net_profit": "col_c",
        }),
    })
    assert corrected.status_code == 200
    failed = client.post("/api/mapping", data={
        "session_id": session_id,
        "mapping_json": json.dumps({"package": "col_a", "revenue": "col_a"}),
    })
    assert failed.status_code == 400

    response = client.get("/api/mapping/reliability")
    assert response.status_code == 200
    summary = response.json()
    assert summary["evaluated_workspaces"] == 2
    assert summary["complete_on_upload"] == 1
    assert summary["automatic_complete_rate"] == 50.0
    assert summary["workspaces_manually_corrected"] == 1
    assert summary["manual_correction_rate"] == 50.0
    assert summary["correction_events"] == 1
    assert summary["corrected_field_total"] == 3
    assert summary["failed_mapping_attempts"] == 1
    assert summary["most_corrected_fields"] == [
        {"field": "net_profit", "count": 1},
        {"field": "package", "count": 1},
        {"field": "revenue", "count": 1},
    ]
    assert summary["most_missing_initial_fields"] == summary["most_corrected_fields"]
    assert summary["failure_reasons"] == [{"reason": "duplicate_source_column", "count": 1}]


def test_structured_pilot_run_requires_consent_tracks_tasks_and_completes():
    content = (
        b"booking_id,package,status,revenue,net_profit,pax,booking_date,lead_source,customer\n"
        b"B1,Nile,Confirmed,100,40,2,2025-01-01,Direct,C1\n"
    )
    payload = client.post("/api/upload", files={"file": ("pilot.csv", content, "text/csv")}).json()
    session_id = payload["session_id"]

    rejected = client.post("/api/pilot/start", data={
        "session_id": session_id, "participant_code": "PILOT-01", "business_type": "travel_agency",
        "data_origin": "real_anonymized",
        "consent_confirmed": "false", "anonymized_confirmed": "true",
    })
    assert rejected.status_code == 400

    started = client.post("/api/pilot/start", data={
        "session_id": session_id, "participant_code": "PILOT-01", "business_type": "travel_agency",
        "data_origin": "real_anonymized",
        "consent_confirmed": "true", "anonymized_confirmed": "true",
    })
    assert started.status_code == 200
    pilot = started.json()
    assert pilot["run"]["participant_code"] == "PILOT-01"
    assert pilot["run"]["data_origin"] == "real_anonymized"
    assert pilot["run"]["status"] == "active"
    assert pilot["total"] == 6 and pilot["completed"] == 0
    assert client.post("/api/pilot/complete", data={"session_id": session_id}).status_code == 400

    for index, task in enumerate(pilot["tasks"]):
        rating = "needs_review" if index == 0 else "correct"
        response = client.post("/api/feedback", data={
            "session_id": session_id, "question": task["question"], "rating": rating,
            "notes": "check formula" if index == 0 else "", "pilot_task": task["key"],
            "interpretation_json": json.dumps({"metric": task["key"]}),
        })
        assert response.status_code == 200
        assert response.json()["pilot"]["completed"] == index + 1

    status = client.post("/api/pilot/status", data={"session_id": session_id}).json()
    assert status["completed"] == 6
    assert status["correct"] == 5
    assert status["needs_review"] == 1
    completed = client.post("/api/pilot/complete", data={"session_id": session_id})
    assert completed.status_code == 200
    assert completed.json()["run"]["status"] == "completed"
    assert completed.json()["run"]["completed_at"] is not None

    exported = client.get("/api/feedback/export").content.decode("utf-8-sig")
    assert "pilot_run_id,pilot_task" in exported.splitlines()[0]
    assert "portfolio_action" in exported
    actions = {event["action"] for event in client.get("/api/audit").json()["events"]}
    assert {"pilot_run_started", "pilot_run_completed"} <= actions


def test_first_successful_answer_timing_ignores_unsupported_questions_and_is_recorded_once(monkeypatch):
    clock = {"now": 1_000.0}
    monkeypatch.setattr(server.time, "time", lambda: clock["now"])
    content = b"package,revenue,net_profit\nNile,100,40\n"
    payload = client.post("/api/upload", files={"file": ("timing.csv", content, "text/csv")}).json()
    session_id = payload["session_id"]

    clock["now"] = 1_010.0
    started = client.post("/api/pilot/start", data={
        "session_id": session_id, "participant_code": "TIMING-01", "business_type": "travel_agency",
        "data_origin": "real_anonymized",
        "consent_confirmed": "true", "anonymized_confirmed": "true",
    })
    assert started.status_code == 200
    assert started.json()["run"]["time_to_first_successful_answer_seconds"] is None

    clock["now"] = 1_020.0
    unsupported = client.post("/api/ask", data={
        "session_id": session_id, "question": "Predict next year's weather",
    })
    assert unsupported.status_code == 200
    assert unsupported.json()["result"] is None
    assert client.post("/api/pilot/status", data={"session_id": session_id}).json()["run"][
        "time_to_first_successful_answer_seconds"
    ] is None

    clock["now"] = 1_040.0
    supported = client.post("/api/ask", data={
        "session_id": session_id, "question": "Which package produced the highest net profit?",
    })
    assert supported.status_code == 200
    assert supported.json()["result"] is not None
    run = client.post("/api/pilot/status", data={"session_id": session_id}).json()["run"]
    assert run["time_to_first_successful_answer_seconds"] == 30.0

    clock["now"] = 1_100.0
    client.post("/api/ask", data={
        "session_id": session_id, "question": "Total revenue by package",
    })
    summary = client.get("/api/feedback/summary").json()["first_use"]
    assert summary == {
        "workspace_count": 1,
        "workspaces_with_successful_answer": 1,
        "workspaces_without_successful_answer": 0,
        "median_upload_to_first_successful_answer_seconds": 40.0,
        "pilot_run_count": 1,
        "pilot_runs_with_successful_answer": 1,
        "pilot_runs_without_successful_answer": 0,
        "pilot_first_answer_rate": 100.0,
        "median_pilot_to_first_successful_answer_seconds": 30.0,
        "by_mode": {"travel": {
            "total_runs": 1, "answered_runs": 1, "median_seconds": 30.0, "answer_rate": 100.0,
        }},
    }
    timing_events = [
        event for event in server.workspace_store.list_events()
        if event["action"] == "first_successful_answer"
    ]
    assert len(timing_events) == 1
    assert timing_events[0]["details"]["pilot_to_first_answer_seconds"] == 30.0


def test_question_coverage_tracks_and_groups_unsupported_requests(tmp_path: Path):
    content = b"package,revenue,net_profit\nNile,100,40\n"
    travel = client.post("/api/upload", files={
        "file": ("coverage.csv", content, "text/csv"),
    }).json()
    session_id = travel["session_id"]

    supported = client.post("/api/ask", data={
        "session_id": session_id, "question": "Highest net profit by package",
    })
    assert supported.status_code == 200
    assert supported.json()["result"] is not None
    for question in ("Predict next year's weather", "PREDICT next year's weather!"):
        response = client.post("/api/ask", data={
            "session_id": session_id, "question": question,
        })
        assert response.status_code == 200
        assert response.json()["result"] is None

    financial_path = tmp_path / "coverage-financials.xlsx"
    create_financial_workbook(financial_path)
    with financial_path.open("rb") as workbook:
        financial = client.post("/api/upload", data={"analysis_mode": "financial"}, files={
            "file": ("coverage-financials.xlsx", workbook,
                     "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        }).json()
    financial_answer = client.post("/api/financial-ask", data={
        "session_id": financial["session_id"],
        "question": "What percentage of revenue is recurring?",
    })
    assert financial_answer.status_code == 200
    assert financial_answer.json()["result"] is None

    response = client.get("/api/questions/coverage-gaps")
    assert response.status_code == 200
    summary = response.json()
    assert summary["total_questions"] == 4
    assert summary["supported_questions"] == 1
    assert summary["unsupported_questions"] == 3
    assert summary["unsupported_rate"] == 75.0
    assert summary["unique_unsupported_questions"] == 2
    assert summary["by_mode"] == {
        "travel": {
            "total_questions": 3, "supported_questions": 1,
            "unsupported_questions": 2, "unsupported_rate": 66.7,
        },
        "financial": {
            "total_questions": 1, "supported_questions": 0,
            "unsupported_questions": 1, "unsupported_rate": 100.0,
        },
    }
    assert summary["unsupported_families"][0] == {
        "family": "forecasting_and_planning", "count": 2,
        "share_of_unsupported": 66.7,
        "examples": ["PREDICT next year's weather!", "Predict next year's weather"],
    }
    assert summary["top_unsupported_questions"][0]["count"] == 2
    assert summary["top_unsupported_questions"][0]["family"] == "forecasting_and_planning"
    assert client.get("/api/feedback/summary").json()["question_coverage"] == summary

    exported = client.get("/api/questions/unsupported-export")
    assert exported.status_code == 200
    csv_text = exported.content.decode("utf-8-sig")
    assert "family,question,clarification" in csv_text.splitlines()[0]
    assert "forecasting_and_planning" in csv_text
    assert "revenue_drivers_and_durability" in csv_text
    assert "Highest net profit by package" not in csv_text


def test_financial_mode_upload_and_report(tmp_path: Path):
    path = tmp_path / "financials.xlsx"
    create_financial_workbook(path)
    with path.open("rb") as workbook:
        upload = client.post("/api/upload", data={"analysis_mode": "financial"}, files={
            "file": ("financials.xlsx", workbook, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        })
    assert upload.status_code == 200
    payload = upload.json()
    assert payload["analysis_mode"] == "financial"
    report = client.post("/api/financial-report", data={"session_id": payload["session_id"]})
    assert report.status_code == 200
    assert report.json()["latest"]["gross_margin"] == pytest.approx(35.0)
    assert report.json()["data_quality"]["status"] == "Ready"
    answer = client.post("/api/financial-ask", data={
        "session_id": payload["session_id"], "question": "How has gross margin trended?"
    })
    assert answer.status_code == 200
    assert answer.json()["result"]["rows"][-1] == ["2025", 35.0]
    mapping = payload["metric_mapping"]
    update = client.post("/api/financial-mapping", data={
        "session_id": payload["session_id"], "mapping_json": json.dumps(mapping)
    })
    assert update.status_code == 200
    exported = client.post("/api/export", data={"session_id": payload["session_id"]})
    assert exported.status_code == 200
    workbook = load_workbook(BytesIO(exported.content), data_only=False)
    assert workbook.sheetnames == [
        "Executive Summary", "Profitability Trend", "Reconciliation", "Line Mapping"
    ]
    assert workbook["Profitability Trend"]._charts
