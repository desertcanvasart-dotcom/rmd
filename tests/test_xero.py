from __future__ import annotations

from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app import server, xero
from app.financial import FinancialWorkbook
from app.server import app
from app.storage import WorkspaceStore


def xero_report(rows: dict[str, float]) -> dict:
    return {
        "Reports": [{"Rows": [{
            "RowType": "Section", "Title": "Report",
            "Rows": [{"RowType": "Row", "Cells": [
                {"Value": label}, {"Value": f"{value:.2f}"},
            ]} for label, value in rows.items()],
        }]}],
    }


def xero_bank_summary(opening: float, received: float, spent: float, closing: float) -> dict:
    return {"Reports": [{"Rows": [
        {"RowType": "Header", "Cells": [
            {"Value": "Bank account"}, {"Value": "Opening Balance"},
            {"Value": "Cash Received"}, {"Value": "Cash Spent"},
            {"Value": "Closing Balance"},
        ]},
        {"RowType": "Section", "Rows": [{"RowType": "SummaryRow", "Cells": [
            {"Value": "Total"}, {"Value": str(opening)}, {"Value": str(received)},
            {"Value": str(spent)}, {"Value": str(closing)},
        ]}]},
    ]}]}


def sample_reports() -> dict[str, dict[int, dict]]:
    reports = {kind: {} for kind in xero.REPORTS}
    for year, growth in ((2024, 1.0), (2025, 1.1)):
        reports["income"][year] = xero_report({
            "Revenue": 1_000_000 * growth,
            "Cost of goods sold": 650_000 * growth,
            "Gross profit": 350_000 * growth,
            "Operating profit": 110_000 * growth,
            "Interest expense": 20_000,
            "Net income": 75_000 * growth,
        })
        reports["balance"][year] = xero_report({
            "Cash": 180_000 * growth,
            "Accounts receivable": 120_000 * growth,
            "Inventory": 80_000,
            "Accounts payable": 90_000,
            "Total current assets": 420_000 * growth,
            "Total current liabilities": 190_000,
            "Total debt": 250_000,
            "Total assets": 900_000 * growth,
            "Total liabilities and equity": 900_000 * growth,
            "Retained earnings": 210_000 * growth,
        })
        reports["cashflow"][year] = xero_bank_summary(
            180_000 * growth, 1_050_000 * growth, -975_000 * growth, 255_000 * growth,
        )
    return reports


def test_xero_authorization_url_uses_current_granular_read_scopes():
    settings = xero.XeroSettings(
        "client", "secret", "http://localhost:8000/api/connectors/xero/callback",
    )
    parsed = urlparse(settings.authorization_url("one-time-state"))
    query = parse_qs(parsed.query)
    assert parsed.netloc == "login.xero.com"
    assert query["scope"] == [xero.ACCOUNTING_SCOPE]
    assert query["state"] == ["one-time-state"]
    assert "accounting.reports.profitandloss.read" in xero.SCOPES
    assert "accounting.reports.balancesheet.read" in xero.SCOPES
    assert "accounting.reports.banksummary.read" in xero.SCOPES
    assert xero.validate_year_range(2022, 2025) == (2022, 2025)


def test_xero_reports_preserve_bank_summary_as_cash_movement(tmp_path: Path):
    content = xero.reports_to_workbook(sample_reports())
    book = load_workbook(BytesIO(content), read_only=True)
    assert book.sheetnames == ["Income Statement", "Balance Sheet", "Cash Flow"]
    cash_rows = list(book["Cash Flow"].iter_rows(values_only=True))
    assert ("Net change in cash", 75_000, 82_500) in cash_rows
    assert not any(row[0] == "Cash from operating activities" for row in cash_rows)
    path = tmp_path / "xero-financials.xlsx"
    path.write_bytes(content)
    workbook = FinancialWorkbook(str(path), path.name, delete_file=False)
    try:
        report = workbook.report()
        assert report["latest"]["revenue"] == 1_100_000
        assert workbook.mapping_payload()["net_cash_change"]["line"] == "net change in cash"
        assert workbook._metric("net_cash_change", "2025") == 82_500
        assert report["latest"]["operating_cash_flow"] is None
    finally:
        workbook.close()


def test_xero_balance_sheet_uses_requested_period_not_prior_comparison():
    payload = {"Reports": [{"Rows": [
        {"RowType": "Header", "Cells": [
            {"Value": ""}, {"Value": "31 Dec 2025"}, {"Value": "31 Dec 2024"},
        ]},
        {"RowType": "Row", "Cells": [
            {"Value": "Total Assets"}, {"Value": "900"}, {"Value": "700"},
        ]},
    ]}]}
    assert xero.flatten_report_rows(payload) == [("Total Assets", 900.0)]


def test_xero_api_multi_tenant_selection_import_and_disconnect(tmp_path: Path, monkeypatch):
    client = TestClient(app)
    server.sessions.clear()
    server.xero_oauth_states.clear()
    server.xero_pending_tenants.clear()
    monkeypatch.setattr(server, "workspace_store", WorkspaceStore(tmp_path / "data", "connector-key"))
    monkeypatch.setenv("READMYDATA_XERO_CLIENT_ID", "client")
    monkeypatch.setenv("READMYDATA_XERO_CLIENT_SECRET", "secret")
    monkeypatch.setenv(
        "READMYDATA_XERO_REDIRECT_URI",
        "http://localhost:8000/api/connectors/xero/callback",
    )

    async def fake_exchange(settings, code):
        assert code == "authorization-code"
        return {
            "access_token": "access", "refresh_token": "refresh",
            "expires_in": 1800, "scope": xero.ACCOUNTING_SCOPE,
        }

    tenants = [
        {"tenant_id": "tenant-one", "connection_id": "connection-one",
         "tenant_name": "First Books", "tenant_type": "ORGANISATION"},
        {"tenant_id": "tenant-two", "connection_id": "connection-two",
         "tenant_name": "Compass Travel", "tenant_type": "ORGANISATION"},
    ]

    async def fake_connections(access_token):
        assert access_token == "access"
        return tenants

    async def fake_reports(tenant_id, access_token, start_year, end_year):
        assert tenant_id == "tenant-two" and access_token == "access"
        assert (start_year, end_year) == (2024, 2025)
        return sample_reports()

    disconnected = []

    async def fake_disconnect(access_token, connection_id):
        disconnected.append((access_token, connection_id))

    monkeypatch.setattr(xero, "exchange_authorization_code", fake_exchange)
    monkeypatch.setattr(xero, "fetch_connections", fake_connections)
    monkeypatch.setattr(xero, "fetch_financial_reports", fake_reports)
    monkeypatch.setattr(xero, "disconnect_tenant", fake_disconnect)

    initial = client.get("/api/connectors/xero/status").json()
    assert initial["configured"] is True and initial["connected"] is False
    connect = client.post("/api/connectors/xero/connect")
    assert connect.status_code == 200
    state = parse_qs(urlparse(connect.json()["authorization_url"]).query)["state"][0]
    callback = client.get(
        "/api/connectors/xero/callback",
        params={"code": "authorization-code", "state": state}, follow_redirects=False,
    )
    assert callback.status_code == 303
    redirect = urlparse(callback.headers["location"])
    assert redirect.path == "/app"
    selection = parse_qs(redirect.query)["selection"][0]
    pending = client.get("/api/connectors/xero/pending", params={"selection_token": selection})
    assert [item["tenant_name"] for item in pending.json()["tenants"]] == ["First Books", "Compass Travel"]
    selected = client.post("/api/connectors/xero/select", data={
        "selection_token": selection, "tenant_id": "tenant-two",
    })
    assert selected.status_code == 200
    assert selected.json()["company_name"] == "Compass Travel"
    assert client.get("/api/connectors/xero/pending", params={"selection_token": selection}).status_code == 404

    imported = client.post("/api/connectors/xero/import", data={"start_year": 2024, "end_year": 2025})
    assert imported.status_code == 200, imported.text
    assert imported.json()["source"] == "xero"
    assert "not classified as operating cash flow" in imported.json()["source_note"]
    report = client.post("/api/financial-report", data={"session_id": imported.json()["session_id"]})
    assert report.status_code == 200
    assert report.json()["latest"]["revenue"] == 1_100_000
    assert report.json()["latest"]["operating_cash_flow"] is None

    removed = client.post("/api/connectors/xero/disconnect")
    assert removed.status_code == 200
    assert disconnected == [("access", "connection-two")]
    assert client.get("/api/connectors/xero/status").json()["connected"] is False
    for session in server.sessions.values():
        session.dataset.close()
    server.sessions.clear()
