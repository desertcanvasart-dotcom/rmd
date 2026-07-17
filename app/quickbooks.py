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


AUTHORIZATION_ENDPOINT = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_ENDPOINT = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
REVOCATION_ENDPOINT = "https://developer.api.intuit.com/v2/oauth2/tokens/revoke"
ACCOUNTING_SCOPE = "com.intuit.quickbooks.accounting"
MINOR_VERSION = "75"
MAX_IMPORT_YEARS = 5
REPORTS = {
    "income": ("Income Statement", "ProfitAndLoss"),
    "balance": ("Balance Sheet", "BalanceSheet"),
    "cashflow": ("Cash Flow", "CashFlow"),
}


@dataclass(frozen=True)
class QuickBooksSettings:
    client_id: str
    client_secret: str
    redirect_uri: str
    environment: str = "sandbox"

    @classmethod
    def from_env(cls) -> "QuickBooksSettings":
        return cls(
            os.getenv("READMYDATA_QUICKBOOKS_CLIENT_ID", "").strip(),
            os.getenv("READMYDATA_QUICKBOOKS_CLIENT_SECRET", "").strip(),
            os.getenv("READMYDATA_QUICKBOOKS_REDIRECT_URI", "").strip(),
            os.getenv("READMYDATA_QUICKBOOKS_ENVIRONMENT", "sandbox").strip().lower(),
        )

    @property
    def configured(self) -> bool:
        return bool(
            self.client_id and self.client_secret and self.redirect_uri
            and self.environment in {"sandbox", "production"}
            and self.redirect_uri.startswith(("http://localhost", "http://127.0.0.1", "https://"))
        )

    @property
    def api_base(self) -> str:
        if self.environment == "production":
            return "https://quickbooks.api.intuit.com"
        return "https://sandbox-quickbooks.api.intuit.com"

    def authorization_url(self, state: str) -> str:
        if not self.configured:
            raise ValueError("QuickBooks connector credentials are not configured.")
        return AUTHORIZATION_ENDPOINT + "?" + urlencode({
            "client_id": self.client_id,
            "response_type": "code",
            "scope": ACCOUNTING_SCOPE,
            "redirect_uri": self.redirect_uri,
            "state": state,
        })


def validate_year_range(start_year: int, end_year: int) -> tuple[int, int]:
    current = date.today().year
    if start_year > end_year:
        raise ValueError("Start year must not be after end year.")
    if start_year < 2000 or end_year > current + 1:
        raise ValueError(f"Choose years between 2000 and {current + 1}.")
    if end_year - start_year + 1 > MAX_IMPORT_YEARS:
        raise ValueError(f"QuickBooks imports are limited to {MAX_IMPORT_YEARS} reporting years at a time.")
    return start_year, end_year


async def exchange_authorization_code(settings: QuickBooksSettings, code: str) -> dict[str, Any]:
    if not code or len(code) > 512:
        raise ValueError("QuickBooks returned an invalid authorization code.")
    return await _token_request(settings, {
        "grant_type": "authorization_code", "code": code, "redirect_uri": settings.redirect_uri,
    })


async def refresh_access_token(settings: QuickBooksSettings, refresh_token: str) -> dict[str, Any]:
    if not refresh_token:
        raise ValueError("The QuickBooks refresh token is missing.")
    return await _token_request(settings, {
        "grant_type": "refresh_token", "refresh_token": refresh_token,
    })


async def _token_request(settings: QuickBooksSettings, form: dict[str, str]) -> dict[str, Any]:
    credentials = base64.b64encode(f"{settings.client_id}:{settings.client_secret}".encode()).decode()
    async with httpx.AsyncClient(timeout=20, follow_redirects=False, trust_env=False) as client:
        response = await client.post(
            TOKEN_ENDPOINT,
            data=form,
            headers={"Authorization": f"Basic {credentials}", "Accept": "application/json"},
        )
    if response.status_code != 200:
        raise ValueError(_api_error(response, "QuickBooks token exchange failed"))
    payload = response.json()
    if not payload.get("access_token") or not payload.get("refresh_token"):
        raise ValueError("QuickBooks did not return the required access and refresh tokens.")
    return payload


async def revoke_token(settings: QuickBooksSettings, token: str) -> None:
    credentials = base64.b64encode(f"{settings.client_id}:{settings.client_secret}".encode()).decode()
    async with httpx.AsyncClient(timeout=20, follow_redirects=False, trust_env=False) as client:
        response = await client.post(
            REVOCATION_ENDPOINT,
            json={"token": token},
            headers={"Authorization": f"Basic {credentials}", "Accept": "application/json"},
        )
    if response.status_code not in {200, 201, 204}:
        raise ValueError(_api_error(response, "QuickBooks token revocation failed"))


async def fetch_company_info(settings: QuickBooksSettings, realm_id: str, access_token: str) -> dict[str, Any]:
    payload = await _get_json(
        f"{settings.api_base}/v3/company/{realm_id}/companyinfo/{realm_id}", access_token,
        {"minorversion": MINOR_VERSION},
    )
    company = payload.get("CompanyInfo") or {}
    return {
        "name": company.get("CompanyName") or company.get("LegalName") or "QuickBooks company",
        "country": company.get("Country") or "",
    }


async def fetch_financial_reports(settings: QuickBooksSettings, realm_id: str,
                                  access_token: str, start_year: int,
                                  end_year: int) -> dict[str, dict[int, dict[str, Any]]]:
    validate_year_range(start_year, end_year)
    result: dict[str, dict[int, dict[str, Any]]] = {kind: {} for kind in REPORTS}
    for year in range(start_year, end_year + 1):
        for kind, (_, endpoint) in REPORTS.items():
            result[kind][year] = await _get_json(
                f"{settings.api_base}/v3/company/{realm_id}/reports/{endpoint}", access_token,
                {
                    "start_date": f"{year}-01-01", "end_date": f"{year}-12-31",
                    "accounting_method": "Accrual", "minorversion": MINOR_VERSION,
                },
            )
    return result


async def _get_json(url: str, access_token: str, params: dict[str, str]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=30, follow_redirects=False, trust_env=False) as client:
        response = await client.get(
            url, params=params,
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )
    if response.status_code != 200:
        raise ValueError(_api_error(response, "QuickBooks API request failed"))
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("QuickBooks returned an invalid report response.")
    return payload


def _api_error(response: httpx.Response, prefix: str) -> str:
    request_id = response.headers.get("intuit_tid", "")[:100]
    detail = ""
    try:
        fault = response.json().get("Fault", {})
        errors = fault.get("Error") or []
        if errors:
            detail = str(errors[0].get("Message") or errors[0].get("Detail") or "")[:300]
    except (ValueError, AttributeError):
        pass
    suffix = f": {detail}" if detail else f" with status {response.status_code}"
    if request_id:
        suffix += f" (Intuit request {request_id})"
    return prefix + suffix


def reports_to_workbook(reports: dict[str, dict[int, dict[str, Any]]]) -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)
    for kind, (sheet_name, _) in REPORTS.items():
        years = sorted(reports.get(kind, {}))
        if len(years) < 2:
            raise ValueError(f"QuickBooks did not return at least two periods for {sheet_name}.")
        values_by_line: dict[str, dict[int, float]] = {}
        display_names: dict[str, str] = {}
        for year in years:
            for label, value in flatten_report_rows(reports[kind][year]):
                key = " ".join(label.lower().split())
                if not key:
                    continue
                display_names.setdefault(key, label.strip())
                values_by_line.setdefault(key, {})[year] = value
        if not values_by_line:
            raise ValueError(f"QuickBooks returned no usable values for {sheet_name}.")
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
    output: list[tuple[str, float]] = []

    def visit(rows: Any) -> None:
        if not isinstance(rows, list):
            return
        for row in rows:
            if not isinstance(row, dict):
                continue
            data = row.get("Summary", {}).get("ColData") or row.get("ColData") or []
            parsed = _report_row_value(data)
            if parsed:
                output.append(parsed)
            visit((row.get("Rows") or {}).get("Row"))

    visit((payload.get("Rows") or {}).get("Row"))
    return output


def _report_row_value(columns: Any) -> tuple[str, float] | None:
    if not isinstance(columns, list) or len(columns) < 2:
        return None
    label = str((columns[0] or {}).get("value") or "").strip()
    if not label:
        return None
    for column in reversed(columns[1:]):
        raw = str((column or {}).get("value") or "").strip().replace(",", "")
        if not raw:
            continue
        negative = raw.startswith("(") and raw.endswith(")")
        raw = raw.strip("()$ ")
        try:
            value = float(raw)
        except ValueError:
            continue
        if not math.isfinite(value):
            continue
        return label, -value if negative else value
    return None
