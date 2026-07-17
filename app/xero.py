from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import date
from io import BytesIO
import math
import os
from typing import Any
from urllib.parse import urlencode

import httpx
from openpyxl import Workbook


AUTHORIZATION_ENDPOINT = "https://login.xero.com/identity/connect/authorize"
TOKEN_ENDPOINT = "https://identity.xero.com/connect/token"
REVOCATION_ENDPOINT = "https://identity.xero.com/connect/revocation"
CONNECTIONS_ENDPOINT = "https://api.xero.com/connections"
API_BASE = "https://api.xero.com/api.xro/2.0"
MAX_IMPORT_YEARS = 5
SCOPES = (
    "offline_access",
    "app.connections",
    "accounting.settings.read",
    "accounting.reports.profitandloss.read",
    "accounting.reports.balancesheet.read",
    "accounting.reports.banksummary.read",
)
ACCOUNTING_SCOPE = " ".join(SCOPES)
REPORTS = {
    "income": ("Income Statement", "ProfitAndLoss"),
    "balance": ("Balance Sheet", "BalanceSheet"),
    "cashflow": ("Cash Flow", "BankSummary"),
}


@dataclass(frozen=True)
class XeroSettings:
    client_id: str
    client_secret: str
    redirect_uri: str

    @classmethod
    def from_env(cls) -> "XeroSettings":
        return cls(
            os.getenv("READMYDATA_XERO_CLIENT_ID", "").strip(),
            os.getenv("READMYDATA_XERO_CLIENT_SECRET", "").strip(),
            os.getenv("READMYDATA_XERO_REDIRECT_URI", "").strip(),
        )

    @property
    def configured(self) -> bool:
        return bool(
            self.client_id and self.client_secret and self.redirect_uri
            and self.redirect_uri.startswith(("http://localhost", "http://127.0.0.1", "https://"))
        )

    def authorization_url(self, state: str) -> str:
        if not self.configured:
            raise ValueError("Xero connector credentials are not configured.")
        return AUTHORIZATION_ENDPOINT + "?" + urlencode({
            "response_type": "code", "client_id": self.client_id,
            "redirect_uri": self.redirect_uri, "scope": ACCOUNTING_SCOPE,
            "state": state,
        })


def validate_year_range(start_year: int, end_year: int) -> tuple[int, int]:
    current = date.today().year
    if start_year > end_year:
        raise ValueError("Start year must not be after end year.")
    if start_year < 2000 or end_year > current + 1:
        raise ValueError(f"Choose years between 2000 and {current + 1}.")
    if end_year - start_year + 1 > MAX_IMPORT_YEARS:
        raise ValueError(f"Xero imports are limited to {MAX_IMPORT_YEARS} reporting years at a time.")
    return start_year, end_year


async def exchange_authorization_code(settings: XeroSettings, code: str) -> dict[str, Any]:
    if not code or len(code) > 512:
        raise ValueError("Xero returned an invalid authorization code.")
    return await _token_request(settings, {
        "grant_type": "authorization_code", "code": code,
        "redirect_uri": settings.redirect_uri,
    })


async def refresh_access_token(settings: XeroSettings, refresh_token: str) -> dict[str, Any]:
    if not refresh_token:
        raise ValueError("The Xero refresh token is missing.")
    return await _token_request(settings, {
        "grant_type": "refresh_token", "refresh_token": refresh_token,
    })


async def _token_request(settings: XeroSettings, form: dict[str, str]) -> dict[str, Any]:
    credentials = base64.b64encode(f"{settings.client_id}:{settings.client_secret}".encode()).decode()
    async with httpx.AsyncClient(timeout=20, follow_redirects=False, trust_env=False) as client:
        response = await client.post(
            TOKEN_ENDPOINT, data=form,
            headers={"Authorization": f"Basic {credentials}", "Accept": "application/json"},
        )
    if response.status_code != 200:
        raise ValueError(_api_error(response, "Xero token exchange failed"))
    payload = response.json()
    if not payload.get("access_token") or not payload.get("refresh_token"):
        raise ValueError("Xero did not return the required access and refresh tokens.")
    return payload


async def fetch_connections(access_token: str) -> list[dict[str, str]]:
    payload = await _request_json(CONNECTIONS_ENDPOINT, access_token)
    if not isinstance(payload, list):
        raise ValueError("Xero returned an invalid tenant list.")
    output = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        tenant_id = str(item.get("tenantId") or "").strip()
        connection_id = str(item.get("id") or "").strip()
        if tenant_id and connection_id:
            output.append({
                "tenant_id": tenant_id, "connection_id": connection_id,
                "tenant_name": str(item.get("tenantName") or "Xero organisation").strip()[:200],
                "tenant_type": str(item.get("tenantType") or "ORGANISATION").strip()[:50],
            })
    return output


async def disconnect_tenant(access_token: str, connection_id: str) -> None:
    if not connection_id or len(connection_id) > 100:
        raise ValueError("The Xero connection identifier is invalid.")
    async with httpx.AsyncClient(timeout=20, follow_redirects=False, trust_env=False) as client:
        response = await client.delete(
            f"{CONNECTIONS_ENDPOINT}/{connection_id}",
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )
    if response.status_code != 204:
        raise ValueError(_api_error(response, "Xero tenant disconnect failed"))


async def revoke_token(settings: XeroSettings, refresh_token: str) -> None:
    credentials = base64.b64encode(f"{settings.client_id}:{settings.client_secret}".encode()).decode()
    async with httpx.AsyncClient(timeout=20, follow_redirects=False, trust_env=False) as client:
        response = await client.post(
            REVOCATION_ENDPOINT, data={"token": refresh_token},
            headers={"Authorization": f"Basic {credentials}", "Accept": "application/json"},
        )
    if response.status_code != 200:
        raise ValueError(_api_error(response, "Xero token revocation failed"))


async def fetch_financial_reports(tenant_id: str, access_token: str,
                                  start_year: int, end_year: int) -> dict[str, dict[int, dict[str, Any]]]:
    validate_year_range(start_year, end_year)
    result: dict[str, dict[int, dict[str, Any]]] = {kind: {} for kind in REPORTS}
    headers = {"xero-tenant-id": tenant_id}
    for year in range(start_year, end_year + 1):
        start, end = f"{year}-01-01", f"{year}-12-31"
        result["income"][year] = await _request_json(
            f"{API_BASE}/Reports/ProfitAndLoss", access_token,
            {"fromDate": start, "toDate": end, "standardLayout": "true"}, headers,
        )
        result["balance"][year] = await _request_json(
            f"{API_BASE}/Reports/BalanceSheet", access_token,
            {"date": end, "standardLayout": "true"}, headers,
        )
        result["cashflow"][year] = await _request_json(
            f"{API_BASE}/Reports/BankSummary", access_token,
            {"fromDate": start, "toDate": end}, headers,
        )
    return result


async def _request_json(url: str, access_token: str,
                        params: dict[str, str] | None = None,
                        extra_headers: dict[str, str] | None = None) -> Any:
    headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
    headers.update(extra_headers or {})
    async with httpx.AsyncClient(timeout=30, follow_redirects=False, trust_env=False) as client:
        response = await client.get(url, params=params, headers=headers)
    if response.status_code != 200:
        raise ValueError(_api_error(response, "Xero API request failed"))
    try:
        return response.json()
    except ValueError as exc:
        raise ValueError("Xero returned an invalid JSON response.") from exc


def _api_error(response: httpx.Response, prefix: str) -> str:
    request_id = (response.headers.get("xero-correlation-id") or "")[:100]
    detail = ""
    try:
        payload = response.json()
        if isinstance(payload, dict):
            detail = str(payload.get("Message") or payload.get("message") or payload.get("Title") or "")[:300]
            if not detail and isinstance(payload.get("Elements"), list) and payload["Elements"]:
                detail = str(payload["Elements"][0].get("ValidationErrors") or "")[:300]
    except (ValueError, AttributeError):
        pass
    suffix = f": {detail}" if detail else f" with status {response.status_code}"
    if request_id:
        suffix += f" (Xero request {request_id})"
    return prefix + suffix


def reports_to_workbook(reports: dict[str, dict[int, dict[str, Any]]]) -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)
    for kind, (sheet_name, _) in REPORTS.items():
        years = sorted(reports.get(kind, {}))
        if len(years) < 2:
            raise ValueError(f"Xero did not return at least two periods for {sheet_name}.")
        values_by_line: dict[str, dict[int, float]] = {}
        display_names: dict[str, str] = {}
        for year in years:
            rows = bank_summary_rows(reports[kind][year]) if kind == "cashflow" else flatten_report_rows(reports[kind][year])
            for label, value in rows:
                normalized = " ".join(label.lower().split())
                if not normalized:
                    continue
                if kind == "cashflow" and normalized in {"net movement", "net cash movement", "total net movement"}:
                    normalized, label = "net change in cash", "Net change in cash"
                display_names.setdefault(normalized, label.strip())
                values_by_line.setdefault(normalized, {})[year] = value
        if not values_by_line:
            raise ValueError(f"Xero returned no usable values for {sheet_name}.")
        sheet = workbook.create_sheet(sheet_name)
        sheet.append(["Line item", *years])
        for key, values in values_by_line.items():
            sheet.append([display_names[key], *[values.get(year) for year in years]])
        sheet.freeze_panes = "B2"
        sheet.auto_filter.ref = sheet.dimensions
        sheet.column_dimensions["A"].width = 42
        for column in range(2, len(years) + 2):
            sheet.column_dimensions[sheet.cell(1, column).column_letter].width = 16
            for row in range(2, sheet.max_row + 1):
                sheet.cell(row, column).number_format = '#,##0.00;[Red](#,##0.00);-'
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def flatten_report_rows(payload: dict[str, Any]) -> list[tuple[str, float]]:
    reports = payload.get("Reports") if isinstance(payload, dict) else None
    report = reports[0] if isinstance(reports, list) and reports and isinstance(reports[0], dict) else {}
    output: list[tuple[str, float]] = []

    def visit(rows: Any) -> None:
        if not isinstance(rows, list):
            return
        for row in rows:
            if not isinstance(row, dict):
                continue
            parsed = _report_row_value(row.get("Cells"))
            if parsed:
                output.append(parsed)
            visit(row.get("Rows"))

    visit(report.get("Rows"))
    return output


def bank_summary_rows(payload: dict[str, Any]) -> list[tuple[str, float]]:
    """Convert Xero's column-oriented Bank Summary into explicit cash-movement lines."""
    reports = payload.get("Reports") if isinstance(payload, dict) else None
    report = reports[0] if isinstance(reports, list) and reports and isinstance(reports[0], dict) else {}
    header: list[str] = []
    summary_values: list[float | None] | None = None
    data_values: list[list[float | None]] = []

    def numeric_cells(cells: Any) -> list[float | None]:
        if not isinstance(cells, list):
            return []
        return [_cell_number(cell) for cell in cells[1:]]

    def visit(rows: Any) -> None:
        nonlocal header, summary_values
        if not isinstance(rows, list):
            return
        for row in rows:
            if not isinstance(row, dict):
                continue
            cells = row.get("Cells")
            row_type = str(row.get("RowType") or "")
            if row_type == "Header" and isinstance(cells, list):
                header = [str((cell or {}).get("Value") or "").strip() for cell in cells[1:]]
            elif row_type == "SummaryRow" and isinstance(cells, list):
                label = str((cells[0] or {}).get("Value") or "").strip().lower()
                if label.startswith("total"):
                    summary_values = numeric_cells(cells)
            elif row_type == "Row" and isinstance(cells, list):
                values = numeric_cells(cells)
                if any(value is not None for value in values):
                    data_values.append(values)
            visit(row.get("Rows"))

    visit(report.get("Rows"))
    if header:
        values = summary_values
        if values is None and data_values:
            width = max(len(row) for row in data_values)
            values = [
                sum(row[index] or 0 for row in data_values if index < len(row))
                for index in range(width)
            ]
        if values:
            mapped: dict[str, float] = {}
            for label, value in zip(header, values):
                if value is None:
                    continue
                normalized = " ".join(label.lower().split())
                if "opening" in normalized and "balance" in normalized:
                    mapped["Opening cash balance"] = value
                elif "closing" in normalized and "balance" in normalized:
                    mapped["Closing cash balance"] = value
                elif any(term in normalized for term in ("cash received", "received", "inflow")):
                    mapped["Cash received"] = value
                elif any(term in normalized for term in ("cash spent", "spent", "outflow")):
                    mapped["Cash spent"] = value
                elif "net" in normalized and any(term in normalized for term in ("movement", "change")):
                    mapped["Net change in cash"] = value
            if "Net change in cash" not in mapped and {"Opening cash balance", "Closing cash balance"} <= mapped.keys():
                mapped["Net change in cash"] = round(
                    mapped["Closing cash balance"] - mapped["Opening cash balance"], 2,
                )
            if mapped:
                return list(mapped.items())
    return flatten_report_rows(payload)


def _report_row_value(cells: Any) -> tuple[str, float] | None:
    if not isinstance(cells, list) or len(cells) < 2:
        return None
    label = str((cells[0] or {}).get("Value") or "").strip()
    if not label:
        return None
    for cell in cells[1:]:
        value = _cell_number(cell)
        if value is not None:
            return label, value
    return None


def _cell_number(cell: Any) -> float | None:
    raw = str((cell or {}).get("Value") or "").strip().replace(",", "")
    if not raw:
        return None
    negative = raw.startswith("(") and raw.endswith(")")
    raw = raw.strip("()$ ")
    try:
        value = float(raw)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    return -value if negative else value
