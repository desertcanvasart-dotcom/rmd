from pathlib import Path

from fastapi.testclient import TestClient

from app import server
from app.server import app, sessions
from app.storage import WorkspaceStore


def test_distribution_intelligence_registry_comparisons_and_templates(tmp_path: Path, monkeypatch):
    store = WorkspaceStore(tmp_path / "data", "intelligence-key")
    monkeypatch.setattr(server, "workspace_store", store)
    sessions.clear()
    client = TestClient(app)

    upload = client.post(
        "/api/upload",
        files={"file": ("travel.csv", (
            b"booking_id,package,market,status,revenue_usd,net_profit_usd,pax,booking_date,customer\n"
            b"B-1,Nile Discovery,UK,Confirmed,4000,1200,4,2026-01-01,Client A\n"
            b"B-2,Nile Discovery,UK,Cancelled,2000,400,2,2026-01-02,Client B\n"
            b"B-3,Red Sea Escape,DE,Confirmed,3000,600,3,2026-01-03,Client C\n"
        ), "text/csv")},
        data={"analysis_mode": "travel"},
    )
    assert upload.status_code == 200
    session_id = upload.json()["session_id"]

    benchmark = client.post("/api/travel-benchmarks", data={
        "name": "2026 planning target", "market": "Europe", "segment": "Leisure",
        "period_label": "2026", "source_label": "Board-approved plan",
        "profit_margin_percent": "20", "cancellation_rate_percent": "15",
        "conversion_rate_percent": "70", "profit_per_passenger": "200",
        "top_customer_share_percent": "40",
    })
    assert benchmark.status_code == 200
    benchmark_id = benchmark.json()["id"]
    comparison = client.post("/api/travel-benchmarks/compare", data={
        "session_id": session_id, "benchmark_id": benchmark_id,
    })
    assert comparison.status_code == 200
    assert comparison.json()["coverage"] >= 4
    assert {item["metric"] for item in comparison.json()["comparisons"]} >= {
        "profit_margin", "cancellation_rate", "profit_per_passenger",
    }

    enrichment = client.post("/api/travel-enrichments", data={
        "key_type": "package", "key_value": "Nile Discovery", "region": "Upper Egypt",
        "season": "Peak Oct–Apr", "risk_level": "elevated",
        "notes": "Monitor berth allocation.", "source_url": "https://agency.example/risk",
    })
    assert enrichment.status_code == 200
    match = client.post("/api/travel-enrichments/match", data={"session_id": session_id})
    assert match.status_code == 200
    assert match.json()["match_count"] == 1
    assert match.json()["matches"][0]["matched_rows"] == 2

    observation = client.post("/api/competitor-observations", data={
        "competitor": "Example Holidays", "package": "Nile Discovery", "market": "UK",
        "observed_on": "2026-01-20", "price": "1100", "currency": "USD",
        "availability": "limited", "source_url": "https://agency.example/competitor",
    })
    assert observation.status_code == 200
    competitor = client.post(
        "/api/competitor-observations/compare", data={"session_id": session_id},
    )
    assert competitor.status_code == 200
    assert competitor.json()["comparison_count"] == 1
    assert competitor.json()["comparisons"][0]["own_price_per_passenger"] == 1000
    assert competitor.json()["comparisons"][0]["price_gap"] == 100

    library = client.get("/api/distribution-intelligence").json()
    assert len(library["benchmarks"]) == 1
    assert len(library["enrichments"]) == 1
    assert len(library["competitors"]) == 1
    assert len(library["industry_templates"]) == 4
    for template in library["industry_templates"]:
        download = client.get(f'/api/templates/industries/{template["slug"]}')
        assert download.status_code == 200
        assert download.content.startswith(b"PK")

    assert client.delete(f"/api/distribution-intelligence/benchmarks/{benchmark_id}").status_code == 200
    assert client.delete(f"/api/distribution-intelligence/enrichments/{enrichment.json()['id']}").status_code == 200
    assert client.delete(f"/api/distribution-intelligence/competitors/{observation.json()['id']}").status_code == 200


def test_distribution_intelligence_rejects_untraceable_inputs(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(server, "workspace_store", WorkspaceStore(tmp_path / "data"))
    client = TestClient(app)
    assert client.post("/api/travel-benchmarks", data={
        "name": "Empty", "source_label": "Unknown",
    }).status_code == 400
    assert client.post("/api/travel-enrichments", data={
        "key_type": "destination", "key_value": "Cairo", "risk_level": "standard",
    }).status_code == 400
    assert client.post("/api/competitor-observations", data={
        "competitor": "Example", "package": "Cairo", "observed_on": "not-a-date",
        "price": "100", "currency": "USD",
    }).status_code == 400

