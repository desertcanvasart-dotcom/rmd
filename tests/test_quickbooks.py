from __future__ import annotations

from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app import quickbooks, server
from app.financial import FinancialWorkbook
from app.storage import WorkspaceStore
from app.server import app


def qbo_report(rows: dict[str, float]) -> dict:
    return {
        "Rows": {"Row": [
            {"ColData": [{"value": label}, {"value": f"{value:.2f}"}]}
            for label, value in rows.items()
        ]}
    }


def sample_reports() -> dict[str, dict[int, dict]]:
    reports = {kind: {} for kind in quickbooks.REPORTS}
    for year, growth in ((2024, 1.0), (2025, 1.1)):
        reports["income"][year] = qbo_report({
            "Revenue": 1_000_000 * growth,
            "Cost of goods sold": 650_000 * growth,
            "Gross profit": 350_000 * growth,
            "Operating expenses": 240_000 * growth,
            "Operating profit": 110_000 * growth,
            "Interest expense": 20_000,
            "Net income": 75_000 * growth,
        })
        reports["balance"][year] = qbo_report({
            "Cash": 180_000 * growth,
            "Accounts receivable": 120_000 * growth,
            "Inventory": 80_000,
            "Accounts payable": 90_000,
            "Total current assets": 420_000 * growth,
            "Total current liabilities": 190_000,
            "Total debt": 250_000,
            "Goodwill": 25_000,
            "Intangible assets": 10_000,
            "Total assets": 900_000 * growth,
            "Total liabilities and equity": 900_000 * growth,
            "Retained earnings": 210_000 * growth,
        })
        reports["cashflow"][year] = qbo_report({
            "Net income": 75_000 * growth,
            "Depreciation and amortization": 30_000,
            "Cash from operating activities": 125_000 * growth,
            "Capital expenditures": -45_000,
            "Cash from investing activities": -45_000,
            "Debt issued": 10_000,
            "Dividends paid": -15_000,
            "Cash from financing activities": -5_000,
            "Net change in cash": 75_000 * growth,
        })
    return reports


def test_quickbooks_authorization_url_and_year_limits():
    settings = quickbooks.QuickBooksSettings(
        "client", "secret", "http://localhost:8000/api/connectors/quickbooks/callback", "sandbox",
    )
    parsed = urlparse(settings.authorization_url("one-time-state"))
    query = parse_qs(parsed.query)
    assert parsed.netloc == "appcenter.intuit.com"
    assert query["scope"] == [quickbooks.ACCOUNTING_SCOPE]
    assert query["state"] == ["one-time-state"]
    assert quickbooks.validate_year_range(2022, 2025) == (2022, 2025)
    try:
        quickbooks.validate_year_range(2020, 2025)
    except ValueError as exc:
        assert "limited to 5" in str(exc)
    else:
        raise AssertionError("Expected the six-year range to be rejected")


def test_quickbooks_reports_become_verified_financial_workbook(tmp_path: Path):
    content = quickbooks.reports_to_workbook(sample_reports())
    book = load_workbook(BytesIO(content), read_only=True)
    assert book.sheetnames == ["Income Statement", "Balance Sheet", "Cash Flow"]
    path = tmp_path / "quickbooks-financials.xlsx"
    path.write_bytes(content)
    workbook = FinancialWorkbook(str(path), path.name, delete_file=False)
    try:
        assert workbook.periods == ["2024", "2025"]
        report = workbook.report()
        assert report["latest"]["revenue"] == 1_100_000
        assert report["latest"]["operating_cash_flow"] == 137_500
    finally:
        workbook.close()


def test_accounting_connection_tokens_are_encrypted_and_owner_scoped(tmp_path: Path):
    store = WorkspaceStore(tmp_path / "data", "test-encryption-key")
    store.upsert_accounting_connection(
        "connection", "alice", "quickbooks", "123456", "Agency Books", "sandbox",
        quickbooks.ACCOUNTING_SCOPE, "access-secret", "refresh-secret", 1000, 2000,
    )
    public = store.get_accounting_connection("alice")
    private = store.get_accounting_connection("alice", include_tokens=True)
    assert public and "access_token" not in public
    assert private and private["access_token"] == "access-secret"
    assert private["refresh_token"] == "refresh-secret"
    assert store.get_accounting_connection("bob") is None
    raw_database = store.database.read_bytes()
    assert b"access-secret" not in raw_database and b"refresh-secret" not in raw_database


def test_quickbooks_api_connection_import_and_disconnect(tmp_path: Path, monkeypatch):
    client = TestClient(app)
    server.sessions.clear()
    server.quickbooks_oauth_states.clear()
    monkeypatch.setattr(server, "workspace_store", WorkspaceStore(tmp_path / "data", "connector-key"))
    monkeypatch.setenv("READMYDATA_QUICKBOOKS_CLIENT_ID", "client")
    monkeypatch.setenv("READMYDATA_QUICKBOOKS_CLIENT_SECRET", "secret")
    monkeypatch.setenv(
        "READMYDATA_QUICKBOOKS_REDIRECT_URI",
        "http://localhost:8000/api/connectors/quickbooks/callback",
    )
    monkeypatch.setenv("READMYDATA_QUICKBOOKS_ENVIRONMENT", "sandbox")

    async def fake_exchange(settings, code):
        assert code == "authorization-code"
        return {
            "access_token": "access", "refresh_token": "refresh", "expires_in": 3600,
            "x_refresh_token_expires_in": 86400, "scope": quickbooks.ACCOUNTING_SCOPE,
        }

    async def fake_company(settings, realm_id, access_token):
        assert realm_id == "123456789" and access_token == "access"
        return {"name": "Compass Travel", "country": "EG"}

    async def fake_reports(settings, realm_id, access_token, start_year, end_year):
        assert (start_year, end_year) == (2024, 2025)
        return sample_reports()

    async def fake_revoke(settings, token):
        assert token == "refresh"

    monkeypatch.setattr(quickbooks, "exchange_authorization_code", fake_exchange)
    monkeypatch.setattr(quickbooks, "fetch_company_info", fake_company)
    monkeypatch.setattr(quickbooks, "fetch_financial_reports", fake_reports)
    monkeypatch.setattr(quickbooks, "revoke_token", fake_revoke)

    initial = client.get("/api/connectors/quickbooks/status").json()
    assert initial["configured"] is True and initial["connected"] is False
    connect = client.post("/api/connectors/quickbooks/connect")
    assert connect.status_code == 200
    state = parse_qs(urlparse(connect.json()["authorization_url"]).query)["state"][0]
    callback = client.get(
        "/api/connectors/quickbooks/callback",
        params={"code": "authorization-code", "state": state, "realmId": "123456789"},
        follow_redirects=False,
    )
    assert callback.status_code == 303
    assert callback.headers["location"] == "/?quickbooks=connected"
    assert client.get("/api/connectors/quickbooks/status").json()["company_name"] == "Compass Travel"

    imported = client.post(
        "/api/connectors/quickbooks/import", data={"start_year": 2024, "end_year": 2025},
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["analysis_mode"] == "financial"
    assert imported.json()["source"] == "quickbooks"
    report = client.post(
        "/api/financial-report", data={"session_id": imported.json()["session_id"]},
    )
    assert report.status_code == 200
    assert report.json()["latest"]["revenue"] == 1_100_000

    disconnected = client.post("/api/connectors/quickbooks/disconnect")
    assert disconnected.status_code == 200
    assert client.get("/api/connectors/quickbooks/status").json()["connected"] is False
    for session in server.sessions.values():
        session.dataset.close()
    server.sessions.clear()
