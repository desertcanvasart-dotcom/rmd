from __future__ import annotations

import os
import asyncio
import json
import logging
import re
import base64
import hashlib
import hmac
import html
import io
import secrets
import sqlite3
import threading
import time
import uuid
import zipfile
from contextvars import ContextVar
from contextlib import ExitStack, asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from PIL import Image, UnidentifiedImageError

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.responses import JSONResponse
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles

from .analyst import answer
from .engine import Dataset, quote_identifier
from .financial import CRITICAL_METRICS, FinancialWorkbook
from .coverage import financial_coverage, travel_coverage
from .connected import (
    acquisition_quality_analysis, acquisition_to_realized_revenue_analysis,
    booking_to_cash_analysis, build_connected_executive_synthesis, build_connected_view,
    compare_connected_executive_syntheses,
    capacity_adjusted_package_performance_analysis,
    customer_lifetime_economics_analysis, price_realization_and_contribution_analysis,
    profit_after_service_recovery_analysis,
    supplier_and_capacity_risk_analysis, workspace_entity_profile,
)
from .executive_pdf import build_executive_synthesis_pdf
from .crm import CRMData, answer_crm, build_crm_report, crm_coverage
from .marketing import MarketingData, answer_marketing, build_marketing_report, marketing_coverage
from .customer_service import ServiceData, answer_service, build_service_report, service_coverage
from .supplier import SupplierData, answer_supplier, build_supplier_report, supplier_coverage
from .workforce import WorkforceData, answer_workforce, build_workforce_report, workforce_coverage
from .inventory import InventoryData, answer_inventory, build_inventory_report, inventory_coverage
from .pricing import PricingData, answer_pricing, build_pricing_report, pricing_coverage
from .payments import PaymentData, answer_payments, build_payment_report, payment_coverage
from .banking import BankStatementData, answer_banking, build_bank_report, bank_coverage
from .budget import BudgetData, answer_budget, build_budget_report, budget_coverage
from .reputation import ReputationData, answer_reputation, build_reputation_report, reputation_coverage
from .loyalty import LoyaltyData, answer_loyalty, build_loyalty_report, loyalty_coverage
from .google_sheets import fetch_google_sheet
from .exporter import export_financial_report, export_travel_report
from .report import ReportFilters, build_health_report
from .question_families import normalize_question, question_family
from .planner import build_analysis_plan, task_for_step
from .storage import WorkspaceStore
from .scheduling import next_run_at, validate_schedule
from .email_delivery import SMTPSettings, send_report_email, validate_email_address, validate_public_base_url
from . import quickbooks, xero

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_XLSX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
MAX_XLSX_ENTRIES = 5_000
SESSION_TTL_SECONDS = 60 * 60
ALLOWED_SUFFIXES = {".csv", ".tsv", ".xlsx", ".pdf"}
PILOT_TASKS = {
    "travel": [
        {"key": "profitability", "label": "Package profitability", "question": "Which package produced the highest net profit?"},
        {"key": "portfolio_action", "label": "Portfolio decision", "question": "Which package should I stop selling?"},
        {"key": "unit_economics", "label": "Unit economics", "question": "What is profit per passenger per package?"},
        {"key": "channel", "label": "Channel performance", "question": "Which lead source should I focus on?"},
        {"key": "concentration", "label": "Customer concentration", "question": "How concentrated is revenue among customers?"},
        {"key": "trend_risk", "label": "Trend and risk", "question": "Are there unusual monthly movements or trend breaks?"},
    ],
    "financial": [
        {"key": "profitability", "label": "Profitability", "question": "Is the business actually making money?"},
        {"key": "margin_trend", "label": "Margin trend", "question": "How has gross margin trended?"},
        {"key": "operating_leverage", "label": "Operating leverage", "question": "Is operating profit growing faster or slower than revenue?"},
        {"key": "cash_conversion", "label": "Profit to cash", "question": "What is the difference between net income and operating cash flow?"},
        {"key": "working_capital", "label": "Working capital", "question": "What is the cash conversion cycle?"},
        {"key": "constraint", "label": "Diagnostic synthesis", "question": "Is the main constraint demand, margin, or cash?"},
    ],
    "crm": [
        {"key": "conversion", "label": "Lead conversion", "question": "What is the lead conversion rate?"},
        {"key": "channel", "label": "Source performance", "question": "What is conversion rate by lead source?"},
        {"key": "pipeline", "label": "Pipeline value", "question": "What is pipeline value by stage?"},
        {"key": "salesperson", "label": "Sales performance", "question": "How many leads are handled by each salesperson?"},
        {"key": "loss", "label": "Lost reasons", "question": "Why are leads lost?"},
        {"key": "cycle", "label": "Sales cycle", "question": "What is the average sales cycle?"},
    ],
    "marketing": [
        {"key": "roas", "label": "Advertising return", "question": "What is ROAS by channel?"},
        {"key": "cpl", "label": "Lead acquisition", "question": "What is cost per lead by campaign?"},
        {"key": "cpa", "label": "Booking acquisition", "question": "What is cost per booking by channel?"},
        {"key": "conversion", "label": "Funnel conversion", "question": "What is the lead-to-booking conversion rate?"},
        {"key": "revenue", "label": "Attributed revenue", "question": "Which campaign generated the most revenue?"},
        {"key": "destination", "label": "Destination demand", "question": "What is attributed revenue by destination?"},
    ],
    "service": [
        {"key": "volume", "label": "Ticket volume", "question": "Which issue categories generate the most tickets?"},
        {"key": "backlog", "label": "Open backlog", "question": "How many tickets are still open?"},
        {"key": "resolution", "label": "Resolution speed", "question": "What is average resolution time by service agent?"},
        {"key": "response", "label": "First response", "question": "What is average first-response time by contact channel?"},
        {"key": "satisfaction", "label": "Customer satisfaction", "question": "What is customer satisfaction by issue category?"},
        {"key": "refunds", "label": "Refund exposure", "question": "What is refund exposure by destination?"},
    ],
    "supplier": [
        {"key": "spend", "label": "Supplier spend", "question": "What is supplier spend by supplier?"},
        {"key": "concentration", "label": "Supplier concentration", "question": "How concentrated is spend among suppliers?"},
        {"key": "payments", "label": "Payment exposure", "question": "What outstanding payments do we have by supplier?"},
        {"key": "delivery", "label": "Delivery reliability", "question": "What is on-time delivery rate by supplier?"},
        {"key": "failures", "label": "Service failures", "question": "What is service-failure rate by supplier?"},
        {"key": "margin", "label": "Margin contribution", "question": "What is revenue less supplier cost by destination?"},
    ],
    "workforce": [
        {"key": "headcount", "label": "Active headcount", "question": "What is active headcount by department?"},
        {"key": "turnover", "label": "Employee turnover", "question": "What is turnover rate by department?"},
        {"key": "cost", "label": "Workforce cost", "question": "What is salary cost by department?"},
        {"key": "attendance", "label": "Attendance", "question": "What is absence rate by department?"},
        {"key": "performance", "label": "Performance", "question": "What is performance by department?"},
        {"key": "engagement", "label": "Engagement", "question": "What is employee engagement by department?"},
    ],
    "inventory": [
        {"key": "utilization", "label": "Capacity utilization", "question": "What is capacity utilization by product?"},
        {"key": "availability", "label": "Available capacity", "question": "What available units remain by product?"},
        {"key": "expiry", "label": "Expired capacity", "question": "What is expired-capacity rate by product?"},
        {"key": "release", "label": "Release exposure", "question": "Which units are due for release within 7 days?"},
        {"key": "commitment", "label": "Supplier commitments", "question": "What is commitment cost by supplier?"},
        {"key": "contribution", "label": "Inventory contribution", "question": "What is revenue less commitment cost by product?"},
    ],
    "pricing": [
        {"key": "realization", "label": "Price realization", "question": "What is price realization by product?"},
        {"key": "leakage", "label": "Pricing leakage", "question": "What is pricing leakage by channel?"},
        {"key": "discount", "label": "Discount discipline", "question": "What is discount rate by customer segment?"},
        {"key": "yield", "label": "Capacity yield", "question": "What is capacity yield by product?"},
        {"key": "competition", "label": "Competitive position", "question": "How does our price compare with competitors by market?"},
        {"key": "margin", "label": "Margin performance", "question": "What is profit margin by product?"},
    ],
    "payments": [
        {"key": "outstanding", "label": "Outstanding balances", "question": "What is outstanding balance by account?"},
        {"key": "overdue", "label": "Overdue exposure", "question": "What is overdue balance by customer?"},
        {"key": "collection", "label": "Collection rate", "question": "What is collection rate by channel?"},
        {"key": "speed", "label": "Collection speed", "question": "What is average collection time by account?"},
        {"key": "deposit", "label": "Deposit coverage", "question": "What is deposit shortfall by channel?"},
        {"key": "refund", "label": "Refund exposure", "question": "What is refund exposure by account?"},
    ],
    "banking": [
        {"key": "cash_flow", "label": "Cash movement", "question": "What is net cash movement?"},
        {"key": "inflows", "label": "Cash inflows", "question": "What are cash inflows by counterparty?"},
        {"key": "outflows", "label": "Cash outflows", "question": "What are cash outflows by category?"},
        {"key": "payments", "label": "Largest payments", "question": "What are the largest payments by description?"},
        {"key": "balance", "label": "Cash balance", "question": "What is the latest balance?"},
        {"key": "overdraft", "label": "Overdraft exposure", "question": "How many overdraft days were there?"},
    ],
    "budget": [
        {"key": "variance", "label": "Budget variance", "question": "What is actual versus budget by line item?"},
        {"key": "adverse", "label": "Adverse performance", "question": "What is adverse variance by department?"},
        {"key": "utilization", "label": "Budget utilization", "question": "What is budget utilization by department?"},
        {"key": "forecast", "label": "Forecast comparison", "question": "What is actual versus forecast by line item?"},
        {"key": "commitment", "label": "Commitment exposure", "question": "What are commitments by cost center?"},
        {"key": "growth", "label": "Prior-year growth", "question": "What is actual versus prior year by department?"},
    ],
    "reputation": [
        {"key": "rating", "label": "Customer rating", "question": "What is average rating by package?"},
        {"key": "nps", "label": "Recommendation", "question": "What is NPS by customer segment?"},
        {"key": "negative", "label": "Negative themes", "question": "How many negative reviews are there by topic?"},
        {"key": "source", "label": "Source reputation", "question": "What is average rating by review source?"},
        {"key": "response", "label": "Response performance", "question": "What is response time by source?"},
        {"key": "recovery", "label": "Service recovery", "question": "What is the recovery resolution rate?"},
    ],
    "loyalty": [
        {"key": "repeat", "label": "Repeat behavior", "question": "What is repeat-customer rate by segment?"},
        {"key": "value", "label": "Customer value", "question": "What is revenue per customer by loyalty tier?"},
        {"key": "profit", "label": "Customer profitability", "question": "What is net profit per customer by acquisition source?"},
        {"key": "risk", "label": "Recency risk", "question": "How many at-risk customers are there by market?"},
        {"key": "points", "label": "Loyalty points", "question": "What is the points redemption rate?"},
        {"key": "cancellation", "label": "Cancellation behavior", "question": "What is booking cancellation rate by segment?"},
    ],
}
MONTHLY_CLOSE_TASKS = [
    {"key": "financial_workbook", "category": "Data collection", "title": "Financial workbook loaded",
     "description": "A mapped financial workbook is linked to this close period.", "kind": "automatic", "required": True},
    {"key": "bank_data", "category": "Data collection", "title": "Bank statement data available",
     "description": "At least one bank-statement workspace is available for cash review.", "kind": "automatic", "required": False},
    {"key": "financial_quality", "category": "Data collection", "title": "Financial data quality is ready",
     "description": "Mapping, periods, signs, missing values, and duplicate lines pass the readiness threshold.", "kind": "automatic", "required": True},
    {"key": "balance_sheet_reconciliation", "category": "Reconciliation", "title": "Balance sheet balances",
     "description": "Total assets reconcile to total liabilities and equity within tolerance.", "kind": "automatic", "required": True},
    {"key": "cash_movement_reconciliation", "category": "Reconciliation", "title": "Cash movement reconciles",
     "description": "The balance-sheet cash movement agrees with the cash-flow statement.", "kind": "automatic", "required": True},
    {"key": "retained_earnings_reconciliation", "category": "Reconciliation", "title": "Retained earnings rolls forward",
     "description": "Opening retained earnings plus income less dividends reconciles to closing retained earnings.", "kind": "automatic", "required": True},
    {"key": "bank_reconciliation", "category": "Reconciliation", "title": "Bank-to-book reconciliation documented",
     "description": "Confirm bank balances, book cash, outstanding items, and the responsible reviewer.", "kind": "manual", "required": True},
    {"key": "mapping_review", "category": "Exceptions", "title": "Mappings and classifications reviewed",
     "description": "Confirm corrected mappings, unusual classifications, and unresolved source issues.", "kind": "manual", "required": True},
    {"key": "exceptions_review", "category": "Exceptions", "title": "Material exceptions resolved",
     "description": "Document unusual movements, one-offs, failed checks, and accepted residual risks.", "kind": "manual", "required": True},
    {"key": "policy_review", "category": "Exceptions", "title": "Policy and reclassification changes reviewed",
     "description": "Confirm accounting-policy, estimate, and reclassification changes for the period.", "kind": "manual", "required": True},
    {"key": "management_commentary", "category": "Management review", "title": "Management commentary completed",
     "description": "Explain the period's demand, margin, cash, and operational constraints and agreed actions.", "kind": "manual", "required": True},
    {"key": "executive_pack", "category": "Management review", "title": "Draft management pack prepared",
     "description": "Generate the period's connected Executive Synthesis for review and approval.", "kind": "automatic", "required": True},
]
REVIEW_CATEGORIES = {
    "wrong_metric", "wrong_dimension", "wrong_aggregation", "wrong_scope_or_filter",
    "wrong_formula", "terminology_confusion", "unsupported_false_positive",
    "incomplete_answer", "data_or_mapping_issue", "other",
}
PILOT_RELEASE_THRESHOLDS = {
    "minimum_completed_runs": {"target": 5, "direction": "minimum", "unit": "runs"},
    "run_completion_rate": {"target": 80.0, "direction": "minimum", "unit": "percent"},
    "answer_correct_rate": {"target": 85.0, "direction": "minimum", "unit": "percent"},
    "interpretation_error_rate": {"target": 10.0, "direction": "maximum", "unit": "percent"},
    "automatic_mapping_rate": {"target": 80.0, "direction": "minimum", "unit": "percent"},
    "manual_correction_rate": {"target": 20.0, "direction": "maximum", "unit": "percent"},
    "unsupported_question_rate": {"target": 15.0, "direction": "maximum", "unit": "percent"},
    "median_time_to_first_answer_seconds": {"target": 120.0, "direction": "maximum", "unit": "seconds"},
}
AUTH_PASSWORD = os.getenv("READMYDATA_PASSWORD")
try:
    AUTH_USERS = json.loads(os.getenv("READMYDATA_USERS", "{}"))
    if not isinstance(AUTH_USERS, dict) or not all(isinstance(key, str) and isinstance(value, str) for key, value in AUTH_USERS.items()):
        AUTH_USERS = {}
except json.JSONDecodeError:
    AUTH_USERS = {}
try:
    AUTH_USER_HASHES = json.loads(os.getenv("READMYDATA_USER_HASHES", "{}"))
    if not isinstance(AUTH_USER_HASHES, dict) or not all(isinstance(key, str) and isinstance(value, str) for key, value in AUTH_USER_HASHES.items()):
        AUTH_USER_HASHES = {}
except json.JSONDecodeError:
    AUTH_USER_HASHES = {}
AUTH_SECRET = os.getenv("READMYDATA_SECRET", secrets.token_hex(32)).encode()
AUTH_SECRET_CONFIGURED = bool(os.getenv("READMYDATA_SECRET"))
AUTH_COOKIE = "readmydata_session"
try:
    AUTH_SESSION_SECONDS = max(300, int(os.getenv("READMYDATA_SESSION_SECONDS", str(12 * 60 * 60))))
except ValueError:
    AUTH_SESSION_SECONDS = 12 * 60 * 60
COOKIE_SECURE = os.getenv("READMYDATA_COOKIE_SECURE", "").lower() in {"1", "true", "yes"}
LOGIN_WINDOW_SECONDS = 5 * 60
MAX_LOGIN_ATTEMPTS = 5
try:
    RETENTION_DAYS = max(0, int(os.getenv("READMYDATA_RETENTION_DAYS", "0")))
except ValueError:
    RETENTION_DAYS = 0
login_attempts: dict[str, list[float]] = {}
login_lock = threading.Lock()
request_owner: ContextVar[str] = ContextVar("request_owner", default="local")
started_at = time.time()
metrics_lock = threading.Lock()
request_metrics = {
    "requests_total": 0,
    "errors_total": 0,
    "duration_seconds_total": 0.0,
}
logging.basicConfig(
    level=getattr(logging, os.getenv("READMYDATA_LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(message)s",
)
request_logger = logging.getLogger("readmydata.requests")


@dataclass
class Session:
    dataset: Any
    mode: str = "travel"
    owner_id: str = "local"
    pilot_run_id: str | None = None
    touched_at: float = field(default_factory=time.time)
    lock: threading.Lock = field(default_factory=threading.Lock)


@asynccontextmanager
async def lifespan(_app):
    stop = asyncio.Event()
    worker = asyncio.create_task(schedule_worker(stop))
    try:
        yield
    finally:
        stop.set()
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker
        for session in list(sessions.values()):
            session.dataset.close()
        sessions.clear()


app = FastAPI(
    title="Read My Data", version="0.1.0", lifespan=lifespan,
    docs_url="/api/docs", redoc_url="/api/redoc", openapi_url="/api/openapi.json",
)
sessions: dict[str, Session] = {}
static_dir = Path(__file__).parent.parent / "static"
data_dir = Path(os.getenv("READMYDATA_DATA_DIR", Path(__file__).parent.parent / "data"))
workspace_store = WorkspaceStore(data_dir, os.getenv("READMYDATA_ENCRYPTION_KEY"))
quickbooks_oauth_states: dict[str, dict[str, Any]] = {}
xero_oauth_states: dict[str, dict[str, Any]] = {}
xero_pending_tenants: dict[str, dict[str, Any]] = {}


def auth_required() -> bool:
    return bool(AUTH_USER_HASHES or AUTH_USERS or AUTH_PASSWORD)


def auth_token(username: str = "legacy", issued_at: int | None = None) -> str:
    issued = int(time.time()) if issued_at is None else int(issued_at)
    body = f"{username}.{issued}"
    signature = hmac.new(AUTH_SECRET, f"readmydata:{body}".encode(), hashlib.sha256).hexdigest()
    return f"{body}.{signature}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, rounds_text, salt_text, expected_text = encoded.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        rounds = int(rounds_text)
        if not 100_000 <= rounds <= 2_000_000:
            return False
        salt = base64.urlsafe_b64decode(salt_text.encode())
        expected = base64.urlsafe_b64decode(expected_text.encode())
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def authenticated_user(request: Request) -> str | None:
    if not auth_required():
        return "local"
    supplied = request.cookies.get(AUTH_COOKIE, "")
    if supplied.count(".") < 2:
        return None
    username, issued_text, signature = supplied.rsplit(".", 2)
    try:
        issued_at = int(issued_text)
    except ValueError:
        return None
    now = int(time.time())
    if issued_at > now + 60 or now - issued_at > AUTH_SESSION_SECONDS:
        return None
    if not hmac.compare_digest(supplied, auth_token(username, issued_at)):
        return None
    if AUTH_USER_HASHES or AUTH_USERS:
        return username if username in AUTH_USER_HASHES or username in AUTH_USERS else None
    return "legacy" if username == "legacy" else None


def is_authenticated(request: Request) -> bool:
    return authenticated_user(request) is not None


def current_owner() -> str:
    return request_owner.get()


ROLE_LEVEL = {"viewer": 1, "editor": 2, "admin": 3}


def require_workspace_role(workspace_id: str, minimum: str) -> str:
    role = workspace_store.workspace_role(workspace_id, current_owner())
    if role is None:
        raise HTTPException(404, "Workspace not found.")
    if ROLE_LEVEL[role] < ROLE_LEVEL[minimum]:
        raise HTTPException(403, f"This action requires the {minimum} role.")
    return role


def require_team_admin(team_id: str) -> dict[str, Any]:
    team = workspace_store.get_team(team_id, current_owner())
    if not team:
        raise HTTPException(404, "Team not found.")
    if team["role"] != "admin":
        raise HTTPException(403, "This action requires the team admin role.")
    return team


def known_account_ids() -> set[str]:
    configured = set(AUTH_USER_HASHES) | set(AUTH_USERS)
    return configured or {current_owner()}


@app.middleware("http")
async def require_authentication(request: Request, call_next):
    public_api = {
        "/api/health", "/api/ready", "/api/metrics",
        "/api/auth/status", "/api/auth/login", "/api/auth/logout",
        "/api/connectors/quickbooks/callback",
        "/api/connectors/xero/callback",
    }
    user = authenticated_user(request)
    if request.url.path.startswith("/api/") and request.url.path not in public_api and user is None:
        return JSONResponse({"detail": "Authentication required."}, status_code=401)
    token = request_owner.set(user or "anonymous")
    try:
        return await call_next(request)
    finally:
        request_owner.reset(token)


@app.middleware("http")
async def reject_cross_origin_mutations(request: Request, call_next):
    if request.method not in {"GET", "HEAD", "OPTIONS"} and request.url.path.startswith("/api/"):
        origin = request.headers.get("origin")
        if origin:
            expected = f"{request.url.scheme}://{request.headers.get('host', request.url.netloc)}"
            if origin.rstrip("/") != expected.rstrip("/"):
                return JSONResponse({"detail": "Cross-origin request rejected."}, status_code=403)
    return await call_next(request)


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    allow_embedding = response.headers.get("X-ReadMyData-Allow-Embedding") == "1"
    if "X-ReadMyData-Allow-Embedding" in response.headers:
        del response.headers["X-ReadMyData-Allow-Embedding"]
    if "X-Content-Type-Options" not in response.headers:
        response.headers["X-Content-Type-Options"] = "nosniff"
    if allow_embedding:
        if "X-Frame-Options" in response.headers:
            del response.headers["X-Frame-Options"]
    elif "X-Frame-Options" not in response.headers:
        response.headers["X-Frame-Options"] = "DENY"
    if "Referrer-Policy" not in response.headers:
        response.headers["Referrer-Policy"] = "no-referrer"
    if "Permissions-Policy" not in response.headers:
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if "Content-Security-Policy" not in response.headers:
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; "
            "font-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        )
    return response


@app.middleware("http")
async def observe_requests(request: Request, call_next):
    request_id = request.headers.get("x-request-id", "").strip()[:128] or uuid.uuid4().hex
    began = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
    except Exception:
        duration = time.perf_counter() - began
        with metrics_lock:
            request_metrics["requests_total"] += 1
            request_metrics["errors_total"] += 1
            request_metrics["duration_seconds_total"] += duration
        request_logger.exception(json.dumps({
            "event": "http_request", "request_id": request_id,
            "method": request.method, "path": request.url.path,
            "status": 500, "duration_ms": round(duration * 1000, 2),
        }, separators=(",", ":")))
        raise
    duration = time.perf_counter() - began
    with metrics_lock:
        request_metrics["requests_total"] += 1
        request_metrics["errors_total"] += int(status_code >= 500)
        request_metrics["duration_seconds_total"] += duration
    response.headers["X-Request-ID"] = request_id
    request_logger.info(json.dumps({
        "event": "http_request", "request_id": request_id,
        "method": request.method, "path": request.url.path,
        "status": status_code, "duration_ms": round(duration * 1000, 2),
    }, separators=(",", ":")))
    return response


def validate_uploaded_file(path: Path, suffix: str) -> None:
    if path.stat().st_size == 0:
        raise ValueError("The uploaded file is empty.")
    if suffix == ".pdf":
        with path.open("rb") as source:
            if source.read(5) != b"%PDF-":
                raise ValueError("The PDF file signature is invalid.")
        return
    if suffix != ".xlsx":
        with path.open("rb") as source:
            if source.read(4).startswith(b"PK\x03\x04"):
                raise ValueError("The file contents do not match the CSV/TSV extension.")
        return
    if not zipfile.is_zipfile(path):
        raise ValueError("The XLSX file is not a valid Excel archive.")
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_XLSX_ENTRIES:
            raise ValueError(f"The XLSX archive contains too many entries (maximum {MAX_XLSX_ENTRIES:,}).")
        total_size = sum(entry.file_size for entry in entries)
        if total_size > MAX_XLSX_UNCOMPRESSED_BYTES:
            raise ValueError("The XLSX archive expands beyond the 200 MB safety limit.")
        for entry in entries:
            parts = Path(entry.filename).parts
            if entry.filename.startswith(("/", "\\")) or ".." in parts:
                raise ValueError("The XLSX archive contains an unsafe internal path.")
        if "[Content_Types].xml" not in archive.namelist():
            raise ValueError("The XLSX archive is missing required workbook metadata.")


@app.get("/api/auth/status")
async def auth_status(request: Request):
    user = authenticated_user(request)
    result = {"required": auth_required(), "authenticated": user is not None}
    if AUTH_USER_HASHES or AUTH_USERS:
        result.update({"multi_user": True, "user": user})
    return result


@app.post("/api/auth/login")
async def auth_login(request: Request, password: str = Form(...), username: str = Form("")):
    if not auth_required():
        return {"authenticated": True}
    client = request.client.host if request.client else "unknown"
    now = time.time()
    with login_lock:
        attempts = [stamp for stamp in login_attempts.get(client, []) if now - stamp < LOGIN_WINDOW_SECONDS]
        if len(attempts) >= MAX_LOGIN_ATTEMPTS:
            workspace_store.record_event("login_rate_limited", details={"client": client}, owner_id=username.strip() or "anonymous")
            raise HTTPException(429, "Too many login attempts. Try again in five minutes.")
        normalized_user = username.strip()
        encoded_password = AUTH_USER_HASHES.get(normalized_user)
        expected_password = AUTH_USERS.get(normalized_user) if AUTH_USER_HASHES or AUTH_USERS else AUTH_PASSWORD
        valid_password = verify_password(password, encoded_password) if encoded_password else bool(expected_password and hmac.compare_digest(password, expected_password))
        if not valid_password:
            attempts.append(now)
            login_attempts[client] = attempts
            workspace_store.record_event(
                "login_failed", details={"client": client}, owner_id=normalized_user or "anonymous"
            )
            raise HTTPException(401, "Incorrect password.")
        login_attempts.pop(client, None)
    owner_id = normalized_user if AUTH_USER_HASHES or AUTH_USERS else "legacy"
    workspace_store.record_event("login_succeeded", details={"client": client}, owner_id=owner_id)
    response = JSONResponse({"authenticated": True, "user": owner_id})
    response.set_cookie(
        AUTH_COOKIE, auth_token(owner_id), httponly=True, samesite="strict",
        secure=COOKIE_SECURE or request.url.scheme == "https", max_age=AUTH_SESSION_SECONDS,
    )
    return response


@app.post("/api/auth/logout")
async def auth_logout(request: Request):
    owner_id = authenticated_user(request) or "anonymous"
    workspace_store.record_event("logout", owner_id=owner_id)
    response = JSONResponse({"authenticated": False})
    response.delete_cookie(AUTH_COOKIE, samesite="strict")
    return response


def cleanup_sessions() -> None:
    cutoff = time.time() - SESSION_TTL_SECONDS
    for session_id, session in list(sessions.items()):
        if session.touched_at < cutoff and session.lock.acquire(blocking=False):
            try:
                sessions.pop(session_id, None)
                session.dataset.close()
            finally:
                session.lock.release()
    if RETENTION_DAYS:
        retention_cutoff = time.time() - RETENTION_DAYS * 24 * 60 * 60
        for workspace in workspace_store.list_older_than(retention_cutoff):
            if workspace["id"] in sessions:
                workspace_store.touch(workspace["id"])
                continue
            deleted = workspace_store.delete(workspace["id"])
            if deleted:
                workspace_store.record_event("workspace_retention_deleted", workspace["id"], {
                    "filename": workspace["filename"], "mode": workspace["mode"],
                    "retention_days": RETENTION_DAYS,
                }, owner_id=workspace["owner_id"])


def get_session(session_id: str, owner_id: str | None = None) -> Session | None:
    owner_id = owner_id or current_owner()
    session = sessions.get(session_id)
    if session:
        return session if workspace_store.workspace_role(session_id, owner_id) else None
    workspace = workspace_store.get(session_id, owner_id=owner_id)
    if not workspace or not Path(workspace["file_path"]).exists():
        return None
    materialized_path = None
    ephemeral = False
    try:
        materialized_path, ephemeral = workspace_store.materialize(workspace)
        if workspace["mode"] == "financial":
            dataset = FinancialWorkbook(str(materialized_path), workspace["filename"], delete_file=ephemeral)
            if workspace["mapping"]:
                dataset.set_mapping(workspace["mapping"])
        elif workspace["mode"] == "crm":
            dataset = CRMData(str(materialized_path), workspace["filename"], delete_file=ephemeral)
            if workspace["mapping"]:
                dataset.set_mapping(workspace["mapping"])
        elif workspace["mode"] == "marketing":
            dataset = MarketingData(str(materialized_path), workspace["filename"], delete_file=ephemeral)
            if workspace["mapping"]:
                dataset.set_mapping(workspace["mapping"])
        elif workspace["mode"] == "service":
            dataset = ServiceData(str(materialized_path), workspace["filename"], delete_file=ephemeral)
            if workspace["mapping"]:
                dataset.set_mapping(workspace["mapping"])
        elif workspace["mode"] == "supplier":
            dataset = SupplierData(str(materialized_path), workspace["filename"], delete_file=ephemeral)
            if workspace["mapping"]:
                dataset.set_mapping(workspace["mapping"])
        elif workspace["mode"] == "workforce":
            dataset = WorkforceData(str(materialized_path), workspace["filename"], delete_file=ephemeral)
            if workspace["mapping"]:
                dataset.set_mapping(workspace["mapping"])
        elif workspace["mode"] == "inventory":
            dataset = InventoryData(str(materialized_path), workspace["filename"], delete_file=ephemeral)
            if workspace["mapping"]:
                dataset.set_mapping(workspace["mapping"])
        elif workspace["mode"] == "pricing":
            dataset = PricingData(str(materialized_path), workspace["filename"], delete_file=ephemeral)
            if workspace["mapping"]:
                dataset.set_mapping(workspace["mapping"])
        elif workspace["mode"] == "payments":
            dataset = PaymentData(str(materialized_path), workspace["filename"], delete_file=ephemeral)
            if workspace["mapping"]:
                dataset.set_mapping(workspace["mapping"])
        elif workspace["mode"] == "banking":
            dataset = BankStatementData(str(materialized_path), workspace["filename"], delete_file=ephemeral)
            if workspace["mapping"]:
                dataset.set_mapping(workspace["mapping"])
        elif workspace["mode"] == "budget":
            dataset = BudgetData(str(materialized_path), workspace["filename"], delete_file=ephemeral)
            if workspace["mapping"]:
                dataset.set_mapping(workspace["mapping"])
        elif workspace["mode"] == "reputation":
            dataset = ReputationData(str(materialized_path), workspace["filename"], delete_file=ephemeral)
            if workspace["mapping"]:
                dataset.set_mapping(workspace["mapping"])
        elif workspace["mode"] == "loyalty":
            dataset = LoyaltyData(str(materialized_path), workspace["filename"], delete_file=ephemeral)
            if workspace["mapping"]:
                dataset.set_mapping(workspace["mapping"])
        else:
            dataset = Dataset(str(materialized_path), workspace["filename"], delete_file=ephemeral)
            if workspace["mapping"]:
                dataset.set_mapping(workspace["mapping"])
            if workspace.get("settings"):
                dataset.set_business_rules(workspace["settings"])
    except Exception:
        if ephemeral and materialized_path:
            try:
                materialized_path.unlink()
            except FileNotFoundError:
                pass
        return None
    active_pilot = workspace_store.active_pilot_run(session_id, owner_id)
    session = Session(dataset, workspace["mode"], owner_id, active_pilot["id"] if active_pilot else None)
    sessions[session_id] = session
    return session


def record_first_successful_answer(session_id: str, session: Session,
                                   payload: dict[str, Any]) -> None:
    interpretation = payload.get("interpretation") or {}
    if payload.get("result") is None or interpretation.get("supported") is False:
        return
    timing = workspace_store.mark_first_successful_answer(
        session_id, current_owner(), session.pilot_run_id,
    )
    if timing["workspace_marked"] or timing["pilot_marked"]:
        workspace_store.record_event(
            "first_successful_answer", session_id,
            {
                "mode": session.mode,
                "pilot_run_id": session.pilot_run_id,
                "upload_to_first_answer_seconds": timing["upload_to_first_answer_seconds"],
                "pilot_to_first_answer_seconds": timing["pilot_to_first_answer_seconds"],
            },
            owner_id=current_owner(),
        )


def record_question_coverage(session_id: str, session: Session, question: str,
                             payload: dict[str, Any]) -> None:
    interpretation = payload.get("interpretation") or {}
    supported = payload.get("result") is not None and interpretation.get("supported") is not False
    workspace_store.record_question_event(
        session_id, current_owner(), session.mode, question.strip(),
        normalize_question(question), question_family(session.mode, question), supported,
        str(payload.get("clarification") or ""), interpretation, session.pilot_run_id,
    )


def required_mapping_fields(mode: str) -> tuple[str, ...]:
    if mode == "financial":
        return tuple(CRITICAL_METRICS)
    if mode == "crm":
        return ("lead_id", "created_date", "stage")
    if mode == "marketing":
        return ("campaign", "date", "channel")
    if mode == "service":
        return ("ticket_id", "opened_date", "status")
    if mode == "supplier":
        return ("transaction_id", "date", "supplier")
    if mode == "workforce":
        return ("employee_id", "hire_date", "employment_status")
    if mode == "inventory":
        return ("inventory_id", "snapshot_date", "product")
    if mode == "pricing":
        return ("pricing_id", "date", "product")
    if mode == "payments":
        return ("payment_id", "invoice_date", "account")
    if mode == "banking":
        return ("transaction_id", "transaction_date", "description")
    if mode == "budget":
        return ("budget_id", "period", "line_item")
    if mode == "reputation":
        return ("review_id", "review_date", "source")
    if mode == "loyalty":
        return ("customer_id", "first_booking_date", "last_booking_date")
    return ("package", "revenue", "net_profit")


def record_initial_mapping_assessment(session_id: str, owner_id: str, mode: str,
                                      mapping: dict[str, Any]) -> None:
    required = required_mapping_fields(mode)
    mapped_fields = sorted(mapping)
    missing_fields = [field for field in required if field not in mapping]
    workspace_store.record_mapping_evaluation(session_id, owner_id, mode, "initial", {
        "mapped_fields": mapped_fields,
        "mapped_count": len(mapped_fields),
        "required_count": len(required),
        "missing_fields": missing_fields,
        "complete": not missing_fields,
    })


def mapping_change_details(previous: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    changed_fields = sorted(
        field for field in set(previous) | set(current)
        if previous.get(field) != current.get(field)
    )
    return {
        "changed_fields": changed_fields,
        "added_fields": sorted(field for field in changed_fields if field not in previous),
        "removed_fields": sorted(field for field in changed_fields if field not in current),
        "reassigned_fields": sorted(
            field for field in changed_fields if field in previous and field in current
        ),
        "corrected_field_count": len(changed_fields),
    }


def mapping_failure_reason(exc: Exception) -> str:
    message = str(exc).lower()
    if "json" in message or "expecting" in message:
        return "invalid_json"
    if "only be mapped once" in message or "only be used once" in message:
        return "duplicate_source_column"
    if "unknown source" in message or "unknown column" in message:
        return "unknown_source_column"
    if "unknown travel field" in message or "unknown crm field" in message or "unknown marketing field" in message or "unknown service field" in message or "unknown supplier field" in message or "unknown workforce field" in message or "unknown inventory field" in message or "unknown pricing field" in message or "unknown payment field" in message or "unknown bank-statement field" in message or "unknown budget field" in message or "unknown reputation field" in message or "unknown loyalty field" in message or "unknown metric" in message:
        return "unknown_semantic_field"
    return "validation_error"


@app.post("/api/upload")
async def upload(file: UploadFile = File(...), analysis_mode: str = Form("travel")):
    cleanup_sessions()
    original_name = Path(file.filename or "upload").name
    suffix = Path(original_name).suffix.lower()
    if analysis_mode not in {"travel", "financial", "crm", "marketing", "service", "supplier", "workforce", "inventory", "pricing", "payments", "banking", "budget", "reputation", "loyalty"}:
        raise HTTPException(400, "Unknown analysis mode.")
    if suffix not in ALLOWED_SUFFIXES:
        raise HTTPException(400, "Upload a CSV, TSV, XLSX, or financial PDF file.")
    if suffix == ".pdf" and analysis_mode != "financial":
        raise HTTPException(400, "PDF upload is available only in Financial Diagnostic mode.")
    if analysis_mode == "financial" and suffix not in {".xlsx", ".pdf"}:
        raise HTTPException(400, "Financial Diagnostic mode requires an XLSX workbook or text-based PDF.")
    session_id = uuid.uuid4().hex
    path = workspace_store.upload_dir / f"{session_id}{suffix}"
    size = 0
    dataset = None
    try:
        with path.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(400, "File exceeds the 25 MB limit.")
                output.write(chunk)
        validate_uploaded_file(path, suffix)
        if analysis_mode == "financial":
            dataset = FinancialWorkbook(str(path), original_name, delete_file=False)
        elif analysis_mode == "crm":
            dataset = CRMData(str(path), original_name, delete_file=False)
        elif analysis_mode == "marketing":
            dataset = MarketingData(str(path), original_name, delete_file=False)
        elif analysis_mode == "service":
            dataset = ServiceData(str(path), original_name, delete_file=False)
        elif analysis_mode == "supplier":
            dataset = SupplierData(str(path), original_name, delete_file=False)
        elif analysis_mode == "workforce":
            dataset = WorkforceData(str(path), original_name, delete_file=False)
        elif analysis_mode == "inventory":
            dataset = InventoryData(str(path), original_name, delete_file=False)
        elif analysis_mode == "pricing":
            dataset = PricingData(str(path), original_name, delete_file=False)
        elif analysis_mode == "payments":
            dataset = PaymentData(str(path), original_name, delete_file=False)
        elif analysis_mode == "banking":
            dataset = BankStatementData(str(path), original_name, delete_file=False)
        elif analysis_mode == "budget":
            dataset = BudgetData(str(path), original_name, delete_file=False)
        elif analysis_mode == "reputation":
            dataset = ReputationData(str(path), original_name, delete_file=False)
        elif analysis_mode == "loyalty":
            dataset = LoyaltyData(str(path), original_name, delete_file=False)
        else:
            dataset = Dataset(str(path), original_name, delete_file=False)
        stored_path = workspace_store.protect_upload(path)
    except Exception as exc:
        if dataset is not None:
            dataset.close()
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(400, f"Could not read the file: {exc}") from exc
    owner_id = current_owner()
    sessions[session_id] = Session(dataset, analysis_mode, owner_id)
    mapping = dataset.mapping_payload() if analysis_mode == "financial" else dataset.mapping
    settings = dataset.business_rules if analysis_mode in {"travel", "crm", "marketing", "service", "supplier", "workforce", "inventory", "pricing", "payments", "banking", "budget", "reputation", "loyalty"} else {}
    workspace_store.create(session_id, analysis_mode, original_name, str(stored_path), mapping, settings, owner_id)
    record_initial_mapping_assessment(session_id, owner_id, analysis_mode, mapping)
    workspace_store.record_event("workspace_uploaded", session_id, {
        "filename": original_name, "mode": analysis_mode,
    }, owner_id=owner_id)
    return {"session_id": session_id, **dataset.profile()}


@app.post("/api/google-sheets/import")
async def import_google_sheet(sheet_url: str = Form(...), analysis_mode: str = Form("travel")):
    if len(sheet_url) > 2_000:
        raise HTTPException(400, "The Google Sheets link is too long.")
    try:
        reference, content = await fetch_google_sheet(sheet_url, MAX_UPLOAD_BYTES)
        result = await upload(
            UploadFile(file=io.BytesIO(content), filename=reference.filename),
            analysis_mode,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "Google Sheets did not respond before the import timeout.") from exc
    except httpx.RequestError as exc:
        raise HTTPException(502, "The app could not reach Google Sheets.") from exc
    workspace_store.record_event(
        "google_sheet_imported", result["session_id"],
        {"mode": analysis_mode, "source": "google_sheets", "worksheet_gid": reference.gid},
        owner_id=current_owner(),
    )
    return {**result, "source": "google_sheets", "worksheet_gid": reference.gid}


def quickbooks_connection_payload(owner_id: str) -> dict[str, Any]:
    settings = quickbooks.QuickBooksSettings.from_env()
    connection = workspace_store.get_accounting_connection(owner_id, "quickbooks")
    payload = {
        "provider": "quickbooks", "configured": settings.configured,
        "encrypted_storage": workspace_store.encryption_enabled,
        "connected": connection is not None,
        "environment": settings.environment,
    }
    if connection:
        payload.update({
            "company_name": connection["company_name"],
            "realm_id_suffix": connection["realm_id"][-4:],
            "scope": connection["scope"], "last_sync_at": connection["last_sync_at"],
            "last_error": connection["last_error"],
        })
    return payload


@app.get("/api/connectors/quickbooks/status")
async def quickbooks_status():
    return quickbooks_connection_payload(current_owner())


@app.post("/api/connectors/quickbooks/connect")
async def quickbooks_connect():
    settings = quickbooks.QuickBooksSettings.from_env()
    if not settings.configured:
        raise HTTPException(503, "Configure the QuickBooks client ID, secret, and redirect URI first.")
    if not workspace_store.encryption_enabled:
        raise HTTPException(503, "QuickBooks connections require READMYDATA_ENCRYPTION_KEY.")
    now = time.time()
    for pending_state, item in list(quickbooks_oauth_states.items()):
        if item["expires_at"] < now:
            quickbooks_oauth_states.pop(pending_state, None)
    state = secrets.token_urlsafe(32)
    quickbooks_oauth_states[state] = {"owner_id": current_owner(), "expires_at": now + 600}
    workspace_store.record_event(
        "quickbooks_authorization_started", details={"environment": settings.environment},
        owner_id=current_owner(),
    )
    return {"authorization_url": settings.authorization_url(state), "expires_in": 600}


@app.get("/api/connectors/quickbooks/callback")
async def quickbooks_callback(code: str = "", state: str = "", realmId: str = "",
                              error: str = ""):
    pending = quickbooks_oauth_states.pop(state, None) if state else None
    if not pending or pending["expires_at"] < time.time():
        raise HTTPException(400, "The QuickBooks authorization request is invalid or expired.")
    owner_id = pending["owner_id"]
    if error:
        workspace_store.record_event(
            "quickbooks_authorization_denied", details={"reason": error[:100]}, owner_id=owner_id,
        )
        return RedirectResponse("/?quickbooks=denied", status_code=303)
    if not realmId.isdigit() or len(realmId) > 32:
        raise HTTPException(400, "QuickBooks returned an invalid company identifier.")
    settings = quickbooks.QuickBooksSettings.from_env()
    if not settings.configured or not workspace_store.encryption_enabled:
        raise HTTPException(503, "The QuickBooks connector is no longer configured.")
    try:
        tokens = await quickbooks.exchange_authorization_code(settings, code)
        company = await quickbooks.fetch_company_info(settings, realmId, tokens["access_token"])
    except (ValueError, httpx.RequestError, httpx.TimeoutException) as exc:
        workspace_store.record_event(
            "quickbooks_authorization_failed", details={"reason": str(exc)[:300]}, owner_id=owner_id,
        )
        return RedirectResponse("/?quickbooks=error", status_code=303)
    now = time.time()
    workspace_store.upsert_accounting_connection(
        uuid.uuid4().hex, owner_id, "quickbooks", realmId, company["name"],
        settings.environment, tokens.get("scope", quickbooks.ACCOUNTING_SCOPE),
        tokens["access_token"], tokens["refresh_token"],
        now + int(tokens.get("expires_in", 3600)),
        now + int(tokens["x_refresh_token_expires_in"])
        if tokens.get("x_refresh_token_expires_in") else None,
    )
    workspace_store.record_event(
        "quickbooks_connected", details={"company_name": company["name"], "environment": settings.environment},
        owner_id=owner_id,
    )
    return RedirectResponse("/?quickbooks=connected", status_code=303)


async def current_quickbooks_connection(owner_id: str) -> tuple[quickbooks.QuickBooksSettings, dict[str, Any]]:
    settings = quickbooks.QuickBooksSettings.from_env()
    if not settings.configured:
        raise HTTPException(503, "The QuickBooks connector is not configured.")
    try:
        connection = workspace_store.get_accounting_connection(
            owner_id, "quickbooks", include_tokens=True,
        )
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from exc
    if not connection:
        raise HTTPException(404, "Connect a QuickBooks company first.")
    if connection["environment"] != settings.environment:
        raise HTTPException(409, "The saved QuickBooks company uses a different environment. Reconnect it.")
    if connection["access_expires_at"] <= time.time() + 90:
        try:
            tokens = await quickbooks.refresh_access_token(settings, connection["refresh_token"])
            now = time.time()
            connection = workspace_store.update_accounting_tokens(
                owner_id, "quickbooks", tokens["access_token"], tokens["refresh_token"],
                now + int(tokens.get("expires_in", 3600)),
                now + int(tokens["x_refresh_token_expires_in"])
                if tokens.get("x_refresh_token_expires_in") else connection["refresh_expires_at"],
            ) or connection
        except (ValueError, httpx.RequestError, httpx.TimeoutException) as exc:
            workspace_store.mark_accounting_sync(owner_id, "quickbooks", str(exc))
            raise HTTPException(502, f"QuickBooks token refresh failed: {exc}") from exc
    return settings, connection


@app.post("/api/connectors/quickbooks/import")
async def quickbooks_import(start_year: int = Form(0), end_year: int = Form(0)):
    owner_id = current_owner()
    current_year = date.today().year
    start_year = start_year or current_year - 4
    end_year = end_year or current_year
    try:
        quickbooks.validate_year_range(start_year, end_year)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    settings, connection = await current_quickbooks_connection(owner_id)
    try:
        reports = await quickbooks.fetch_financial_reports(
            settings, connection["realm_id"], connection["access_token"], start_year, end_year,
        )
        content = quickbooks.reports_to_workbook(reports)
        safe_company = re.sub(r"[^A-Za-z0-9_-]+", "-", connection["company_name"]).strip("-")[:60] or "company"
        result = await upload(
            UploadFile(file=io.BytesIO(content), filename=f"quickbooks-{safe_company}-{start_year}-{end_year}.xlsx"),
            "financial",
        )
    except HTTPException:
        raise
    except (ValueError, httpx.RequestError, httpx.TimeoutException) as exc:
        workspace_store.mark_accounting_sync(owner_id, "quickbooks", str(exc))
        raise HTTPException(502, f"QuickBooks financial import failed: {exc}") from exc
    workspace_store.mark_accounting_sync(owner_id, "quickbooks")
    workspace_store.record_event(
        "quickbooks_financials_imported", result["session_id"],
        {"company_name": connection["company_name"], "start_year": start_year, "end_year": end_year},
        owner_id=owner_id,
    )
    return {**result, "source": "quickbooks", "company_name": connection["company_name"]}


@app.post("/api/connectors/quickbooks/disconnect")
async def quickbooks_disconnect():
    owner_id = current_owner()
    settings, connection = await current_quickbooks_connection(owner_id)
    try:
        await quickbooks.revoke_token(settings, connection["refresh_token"])
    except (ValueError, httpx.RequestError, httpx.TimeoutException) as exc:
        raise HTTPException(502, f"QuickBooks disconnect failed: {exc}") from exc
    deleted = workspace_store.delete_accounting_connection(owner_id, "quickbooks")
    workspace_store.record_event(
        "quickbooks_disconnected", details={"company_name": deleted["company_name"] if deleted else ""},
        owner_id=owner_id,
    )
    return {"disconnected": True}


def xero_connection_payload(owner_id: str) -> dict[str, Any]:
    settings = xero.XeroSettings.from_env()
    connection = workspace_store.get_accounting_connection(owner_id, "xero")
    payload = {
        "provider": "xero", "configured": settings.configured,
        "encrypted_storage": workspace_store.encryption_enabled,
        "connected": connection is not None, "environment": "production",
        "cash_flow_scope": "bank_summary",
    }
    if connection:
        payload.update({
            "company_name": connection["company_name"],
            "tenant_id_suffix": connection["realm_id"][-4:],
            "scope": connection["scope"], "last_sync_at": connection["last_sync_at"],
            "last_error": connection["last_error"],
        })
    return payload


def _cleanup_xero_oauth_state() -> None:
    now = time.time()
    for state, item in list(xero_oauth_states.items()):
        if item["expires_at"] < now:
            xero_oauth_states.pop(state, None)
    for token, item in list(xero_pending_tenants.items()):
        if item["expires_at"] < now:
            xero_pending_tenants.pop(token, None)


def _store_xero_connection(owner_id: str, tenant: dict[str, str],
                           tokens: dict[str, Any]) -> dict[str, Any]:
    now = time.time()
    return workspace_store.upsert_accounting_connection(
        uuid.uuid4().hex, owner_id, "xero", tenant["tenant_id"], tenant["tenant_name"],
        "production", tokens.get("scope", xero.ACCOUNTING_SCOPE),
        tokens["access_token"], tokens["refresh_token"],
        now + int(tokens.get("expires_in", 1800)), now + 60 * 24 * 60 * 60,
    )


@app.get("/api/connectors/xero/status")
async def xero_status():
    return xero_connection_payload(current_owner())


@app.post("/api/connectors/xero/connect")
async def xero_connect():
    settings = xero.XeroSettings.from_env()
    if not settings.configured:
        raise HTTPException(503, "Configure the Xero client ID, secret, and redirect URI first.")
    if not workspace_store.encryption_enabled:
        raise HTTPException(503, "Xero connections require READMYDATA_ENCRYPTION_KEY.")
    _cleanup_xero_oauth_state()
    state = secrets.token_urlsafe(32)
    xero_oauth_states[state] = {"owner_id": current_owner(), "expires_at": time.time() + 600}
    workspace_store.record_event(
        "xero_authorization_started", details={"environment": "production"},
        owner_id=current_owner(),
    )
    return {"authorization_url": settings.authorization_url(state), "expires_in": 600}


@app.get("/api/connectors/xero/callback")
async def xero_callback(code: str = "", state: str = "", error: str = "",
                        error_description: str = ""):
    pending = xero_oauth_states.pop(state, None) if state else None
    if not pending or pending["expires_at"] < time.time():
        raise HTTPException(400, "The Xero authorization request is invalid or expired.")
    owner_id = pending["owner_id"]
    if error:
        workspace_store.record_event(
            "xero_authorization_denied",
            details={"reason": (error_description or error)[:200]}, owner_id=owner_id,
        )
        return RedirectResponse("/app?xero=denied", status_code=303)
    settings = xero.XeroSettings.from_env()
    if not settings.configured or not workspace_store.encryption_enabled:
        raise HTTPException(503, "The Xero connector is no longer configured.")
    try:
        tokens = await xero.exchange_authorization_code(settings, code)
        tenants = await xero.fetch_connections(tokens["access_token"])
    except (ValueError, httpx.RequestError, httpx.TimeoutException) as exc:
        workspace_store.record_event(
            "xero_authorization_failed", details={"reason": str(exc)[:300]}, owner_id=owner_id,
        )
        return RedirectResponse("/app?xero=error", status_code=303)
    if not tenants:
        workspace_store.record_event(
            "xero_authorization_failed", details={"reason": "No Xero organisations were available."},
            owner_id=owner_id,
        )
        return RedirectResponse("/app?xero=no_tenant", status_code=303)
    if len(tenants) == 1:
        _store_xero_connection(owner_id, tenants[0], tokens)
        workspace_store.record_event(
            "xero_connected", details={"company_name": tenants[0]["tenant_name"]}, owner_id=owner_id,
        )
        return RedirectResponse("/app?xero=connected", status_code=303)
    selection_token = secrets.token_urlsafe(24)
    xero_pending_tenants[selection_token] = {
        "owner_id": owner_id, "expires_at": time.time() + 600,
        "tokens": tokens, "tenants": tenants,
    }
    return RedirectResponse(f"/app?xero=select&selection={selection_token}", status_code=303)


@app.get("/api/connectors/xero/pending")
async def xero_pending(selection_token: str = ""):
    _cleanup_xero_oauth_state()
    pending = xero_pending_tenants.get(selection_token)
    if not pending or pending["owner_id"] != current_owner():
        raise HTTPException(404, "The Xero organisation selection expired. Connect again.")
    return {
        "selection_token": selection_token,
        "tenants": [{"tenant_id": item["tenant_id"], "tenant_name": item["tenant_name"],
                     "tenant_type": item["tenant_type"]} for item in pending["tenants"]],
        "expires_at": pending["expires_at"],
    }


@app.post("/api/connectors/xero/select")
async def xero_select_tenant(selection_token: str = Form(...), tenant_id: str = Form(...)):
    _cleanup_xero_oauth_state()
    pending = xero_pending_tenants.get(selection_token)
    if not pending or pending["owner_id"] != current_owner():
        raise HTTPException(404, "The Xero organisation selection expired. Connect again.")
    tenant = next((item for item in pending["tenants"] if item["tenant_id"] == tenant_id), None)
    if not tenant:
        raise HTTPException(400, "Choose an organisation returned by Xero.")
    _store_xero_connection(current_owner(), tenant, pending["tokens"])
    xero_pending_tenants.pop(selection_token, None)
    workspace_store.record_event(
        "xero_connected", details={"company_name": tenant["tenant_name"]}, owner_id=current_owner(),
    )
    return xero_connection_payload(current_owner())


async def current_xero_connection(owner_id: str) -> tuple[xero.XeroSettings, dict[str, Any]]:
    settings = xero.XeroSettings.from_env()
    if not settings.configured:
        raise HTTPException(503, "The Xero connector is not configured.")
    try:
        connection = workspace_store.get_accounting_connection(owner_id, "xero", include_tokens=True)
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from exc
    if not connection:
        raise HTTPException(404, "Connect a Xero organisation first.")
    if connection["access_expires_at"] <= time.time() + 90:
        try:
            tokens = await xero.refresh_access_token(settings, connection["refresh_token"])
            now = time.time()
            connection = workspace_store.update_accounting_tokens(
                owner_id, "xero", tokens["access_token"], tokens["refresh_token"],
                now + int(tokens.get("expires_in", 1800)), now + 60 * 24 * 60 * 60,
            ) or connection
        except (ValueError, httpx.RequestError, httpx.TimeoutException) as exc:
            workspace_store.mark_accounting_sync(owner_id, "xero", str(exc))
            raise HTTPException(502, f"Xero token refresh failed: {exc}") from exc
    return settings, connection


@app.post("/api/connectors/xero/import")
async def xero_import(start_year: int = Form(0), end_year: int = Form(0)):
    owner_id = current_owner()
    current_year = date.today().year
    start_year = start_year or current_year - 4
    end_year = end_year or current_year
    try:
        xero.validate_year_range(start_year, end_year)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    _, connection = await current_xero_connection(owner_id)
    try:
        reports = await xero.fetch_financial_reports(
            connection["realm_id"], connection["access_token"], start_year, end_year,
        )
        content = xero.reports_to_workbook(reports)
        safe_company = re.sub(r"[^A-Za-z0-9_-]+", "-", connection["company_name"]).strip("-")[:60] or "company"
        result = await upload(
            UploadFile(file=io.BytesIO(content), filename=f"xero-{safe_company}-{start_year}-{end_year}.xlsx"),
            "financial",
        )
    except HTTPException:
        raise
    except (ValueError, httpx.RequestError, httpx.TimeoutException) as exc:
        workspace_store.mark_accounting_sync(owner_id, "xero", str(exc))
        raise HTTPException(502, f"Xero financial import failed: {exc}") from exc
    workspace_store.mark_accounting_sync(owner_id, "xero")
    workspace_store.record_event(
        "xero_financials_imported", result["session_id"],
        {"company_name": connection["company_name"], "start_year": start_year,
         "end_year": end_year, "cash_flow_scope": "bank_summary"}, owner_id=owner_id,
    )
    return {
        **result, "source": "xero", "company_name": connection["company_name"],
        "source_note": "Cash movement is sourced from Xero Bank Summary; it is not classified as operating cash flow.",
    }


@app.post("/api/connectors/xero/disconnect")
async def xero_disconnect():
    owner_id = current_owner()
    _, connection = await current_xero_connection(owner_id)
    try:
        connections = await xero.fetch_connections(connection["access_token"])
        match = next((item for item in connections if item["tenant_id"] == connection["realm_id"]), None)
        if match:
            await xero.disconnect_tenant(connection["access_token"], match["connection_id"])
    except (ValueError, httpx.RequestError, httpx.TimeoutException) as exc:
        raise HTTPException(502, f"Xero disconnect failed: {exc}") from exc
    deleted = workspace_store.delete_accounting_connection(owner_id, "xero")
    workspace_store.record_event(
        "xero_disconnected", details={"company_name": deleted["company_name"] if deleted else ""},
        owner_id=owner_id,
    )
    return {"disconnected": True}


@app.post("/api/mapping")
async def update_mapping(session_id: str = Form(...), mapping_json: str = Form(...)):
    import json
    cleanup_sessions()
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Session expired. Upload the file again.")
    require_workspace_role(session_id, "editor")
    if session.mode not in {"travel", "crm", "marketing", "service", "supplier", "workforce", "inventory", "pricing", "payments", "banking", "budget", "reputation", "loyalty"}:
        raise HTTPException(400, "Field mapping is available for all operational analysis modes.")
    previous_mapping = dict(session.dataset.mapping)
    try:
        mapping = json.loads(mapping_json)
        session.dataset.set_mapping(mapping)
    except (ValueError, TypeError) as exc:
        workspace_store.record_mapping_evaluation(
            session_id, current_owner(), session.mode, "failed",
            {"reason": mapping_failure_reason(exc)},
        )
        raise HTTPException(400, str(exc)) from exc
    session.touched_at = time.time()
    workspace_store.update_mapping(session_id, session.dataset.mapping)
    workspace_store.update_settings(session_id, session.dataset.business_rules)
    changes = mapping_change_details(previous_mapping, session.dataset.mapping)
    workspace_store.record_mapping_evaluation(
        session_id, current_owner(), session.mode, "correction", changes,
    )
    workspace_store.record_event(
        f"{session.mode}_mapping_updated", session_id,
        {"corrected_field_count": changes["corrected_field_count"]}, owner_id=current_owner(),
    )
    return {
        "mapping": session.dataset.mapping,
        "status_values": session.dataset.status_values(),
        "business_rules": session.dataset.business_rules,
    }


@app.post("/api/travel-rules")
async def update_travel_rules(session_id: str = Form(...), rules_json: str = Form(...)):
    import json
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Session expired. Reopen or upload the file again.")
    require_workspace_role(session_id, "editor")
    if session.mode != "travel":
        raise HTTPException(400, "Business status definitions are only available in Travel mode.")
    try:
        rules = json.loads(rules_json)
        session.dataset.set_business_rules(rules)
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    session.touched_at = time.time()
    workspace_store.update_settings(session_id, session.dataset.business_rules)
    workspace_store.record_event("business_definitions_updated", session_id, owner_id=current_owner())
    return {"business_rules": session.dataset.business_rules}


@app.post("/api/ask")
async def ask(session_id: str = Form(...), question: str = Form(...)):
    cleanup_sessions()
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Session expired. Upload the file again.")
    if session.mode not in {"travel", "crm", "marketing", "service", "supplier", "workforce", "inventory", "pricing", "payments", "banking", "budget", "reputation", "loyalty"}:
        raise HTTPException(400, "Use the financial question endpoint for financial workbooks.")
    if not question.strip() or len(question) > 500:
        raise HTTPException(400, "Question must contain 1–500 characters.")
    with session.lock:
        session.touched_at = time.time()
        payload = run_verified_question(session, question)
    record_question_coverage(session_id, session, question, payload)
    record_first_successful_answer(session_id, session, payload)
    return payload


def run_verified_question(session: Session, question: str) -> dict[str, Any]:
    if session.mode == "financial":
        return session.dataset.answer(question)
    responders = {
        "crm": answer_crm,
        "marketing": answer_marketing,
        "service": answer_service,
        "supplier": answer_supplier,
        "workforce": answer_workforce,
        "inventory": answer_inventory,
        "pricing": answer_pricing,
        "payments": answer_payments,
        "banking": answer_banking,
        "budget": answer_budget,
        "reputation": answer_reputation,
        "loyalty": answer_loyalty,
        "travel": answer,
    }
    return responders[session.mode](session.dataset, question).to_dict()


@app.post("/api/analysis-plan")
async def analysis_plan(
    session_id: str = Form(...), objective: str = Form(""), limit: int = Form(4),
):
    cleanup_sessions()
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Workspace not found. Reopen or upload the file again.")
    if len(objective) > 500:
        raise HTTPException(400, "The analysis objective must not exceed 500 characters.")
    if not 1 <= limit <= 6:
        raise HTTPException(400, "Choose between 1 and 6 analysis steps.")
    with session.lock:
        session.touched_at = time.time()
        plan = build_analysis_plan(
            session.mode, objective, PILOT_TASKS[session.mode],
            lambda question: run_verified_question(session, question), limit,
        )
    workspace_store.record_event(
        "analysis_plan_created", session_id,
        {"mode": session.mode, "ready": plan["ready"], "blocked": plan["blocked"]},
        owner_id=current_owner(),
    )
    return plan


@app.post("/api/analysis-plan/run")
async def run_analysis_plan_step(session_id: str = Form(...), step_id: str = Form(...)):
    cleanup_sessions()
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Workspace not found. Reopen or upload the file again.")
    task = task_for_step(PILOT_TASKS[session.mode], step_id)
    if not task:
        raise HTTPException(400, "That analysis step is not allowlisted for this workspace mode.")
    with session.lock:
        session.touched_at = time.time()
        payload = run_verified_question(session, task["question"])
    if (payload.get("interpretation") or {}).get("supported") is False or payload.get("result") is None:
        raise HTTPException(409, payload.get("clarification") or "This step is blocked by the current mapping.")
    record_question_coverage(session_id, session, task["question"], payload)
    record_first_successful_answer(session_id, session, payload)
    workspace_store.record_event(
        "analysis_plan_step_run", session_id,
        {"mode": session.mode, "step_id": task["key"]}, owner_id=current_owner(),
    )
    return {"step_id": task["key"], "question": task["question"], "answer": payload}


@app.post("/api/report")
async def health_report(
    session_id: str = Form(...), start_date: str = Form(""),
    end_date: str = Form(""), status: str = Form(""),
):
    cleanup_sessions()
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Session expired. Upload the file again.")
    if session.mode not in {"travel", "crm", "marketing", "service", "supplier", "workforce", "inventory", "pricing", "payments", "banking", "budget", "reputation", "loyalty"}:
        raise HTTPException(400, "Use the financial report endpoint for this workbook.")
    try:
        filters = parse_saved_report_filters(session.mode, start_date, end_date, status)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    with session.lock:
        session.touched_at = time.time()
        try:
            return build_session_report(session, filters)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc


def parse_saved_report_filters(mode: str, start_date: str = "", end_date: str = "",
                               status: str = "") -> dict[str, str]:
    from datetime import date
    if mode == "financial":
        if start_date or end_date or status:
            raise ValueError("Financial saved reports do not use operational date or status filters.")
        return {"start_date": "", "end_date": "", "status": ""}
    start = date.fromisoformat(start_date) if start_date else None
    end = date.fromisoformat(end_date) if end_date else None
    if start and end and start > end:
        raise ValueError("Start date must be on or before the end date.")
    if len(status) > 200:
        raise ValueError("The saved report status filter is too long.")
    return {"start_date": start.isoformat() if start else "", "end_date": end.isoformat() if end else "", "status": status.strip()}


def build_session_report(session: Session, filters: dict[str, str]) -> dict[str, Any]:
    if session.mode == "financial":
        return session.dataset.report()
    from datetime import date
    start = date.fromisoformat(filters["start_date"]) if filters.get("start_date") else None
    end = date.fromisoformat(filters["end_date"]) if filters.get("end_date") else None
    status = filters.get("status") or None
    builders = {
        "crm": build_crm_report, "marketing": build_marketing_report,
        "service": build_service_report, "supplier": build_supplier_report,
        "workforce": build_workforce_report, "inventory": build_inventory_report,
        "pricing": build_pricing_report, "payments": build_payment_report,
        "banking": build_bank_report,
        "budget": build_budget_report, "reputation": build_reputation_report,
        "loyalty": build_loyalty_report,
    }
    if session.mode in builders:
        return builders[session.mode](session.dataset, start, end, status)
    return build_health_report(session.dataset, ReportFilters(start, end, status))


def normalize_saved_report_name(name: str) -> str:
    normalized = " ".join(name.split())
    if not 1 <= len(normalized) <= 80:
        raise ValueError("Saved report names must contain 1–80 characters.")
    if any(ord(character) < 32 for character in normalized):
        raise ValueError("Saved report names cannot contain control characters.")
    return normalized


def normalize_dashboard_name(name: str) -> str:
    normalized = " ".join(name.split())
    if not 1 <= len(normalized) <= 80:
        raise ValueError("Dashboard names must contain 1–80 characters.")
    if any(ord(character) < 32 for character in normalized):
        raise ValueError("Dashboard names cannot contain control characters.")
    return normalized


def normalize_team_name(name: str) -> str:
    normalized = " ".join(name.split())
    if not 1 <= len(normalized) <= 80:
        raise ValueError("Team names must contain 1–80 characters.")
    if any(ord(character) < 32 for character in normalized):
        raise ValueError("Team names cannot contain control characters.")
    return normalized


def execute_saved_report(report: dict[str, Any], owner_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    session = get_session(report["workspace_id"], owner_id)
    if not session:
        raise ValueError("The source workspace is unavailable.")
    with session.lock:
        session.touched_at = time.time()
        payload = build_session_report(session, report["filters"])
    updated = workspace_store.mark_saved_report_run(report["id"], owner_id)
    workspace_store.update_dashboard_items_for_report(
        report["id"], owner_id, dashboard_snapshot(payload, report),
    )
    return payload, updated


def export_saved_report_snapshot(report: dict[str, Any], owner_id: str) -> tuple[bytes, str]:
    payload, _ = execute_saved_report(report, owner_id)
    content = export_financial_report(payload) if report["mode"] == "financial" else export_travel_report(payload)
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", report["name"]).strip("-.") or "report"
    return content, f"{base[:80]}.xlsx"


def public_delivery(delivery: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in delivery.items() if key not in {"artifact_path", "owner_id"}}


def dashboard_snapshot(payload: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    if report["mode"] == "financial":
        latest = payload["latest"]
        cards = [
            {"label": "Revenue", "value": latest.get("revenue"), "format": "currency"},
            {"label": "Gross margin", "value": latest.get("gross_margin"), "format": "percent"},
            {"label": "Operating profit", "value": latest.get("operating_profit"), "format": "currency"},
            {"label": "Net income", "value": latest.get("net_income"), "format": "currency"},
            {"label": "Operating cash flow", "value": latest.get("operating_cash_flow"), "format": "currency"},
            {"label": "Current ratio", "value": latest.get("current_ratio"), "format": "ratio"},
        ]
        alerts = [
            {"label": item.get("title", "Diagnostic"), "message": item.get("message", ""),
             "level": item.get("level", "info")}
            for item in payload.get("diagnostics", [])[:5]
        ]
        period = payload.get("periods", [None])[-1]
    else:
        cards = [
            {"label": item.get("label", "Metric"), "value": item.get("value"),
             "format": item.get("format", "number")}
            for item in payload.get("cards", [])[:9]
        ]
        alerts = [
            {"label": item.get("label", "Alert"), "value": item.get("value"),
             "level": item.get("level", "info")}
            for item in payload.get("alerts", [])[:5]
        ]
        period = None
    return {
        "title": payload.get("title", report["name"]),
        "subtitle": payload.get("subtitle", ""), "mode": report["mode"],
        "period": period, "cards": cards, "alerts": alerts,
    }


def management_dashboard_payload(dashboard_id: str, owner_id: str) -> dict[str, Any] | None:
    dashboard = workspace_store.get_management_dashboard(dashboard_id, owner_id)
    if not dashboard:
        return None
    dashboard["items"] = workspace_store.list_dashboard_items(dashboard_id, owner_id)
    return dashboard


def create_delivery_snapshot(report: dict[str, Any], owner_id: str,
                             expires_in_days: int, max_downloads: int,
                             rotate_previous: bool = True) -> tuple[dict[str, Any], str]:
    if not 1 <= expires_in_days <= 30:
        raise ValueError("Secure links must expire in 1–30 days.")
    if not 1 <= max_downloads <= 100:
        raise ValueError("Download limits must be between 1 and 100.")
    content, filename = export_saved_report_snapshot(report, owner_id)
    delivery_id = uuid.uuid4().hex
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    artifact = workspace_store.delivery_dir / f"{delivery_id}.xlsx"
    temporary = artifact.with_suffix(".tmp")
    try:
        temporary.write_bytes(content)
        temporary.chmod(0o600)
        temporary.replace(artifact)
        delivery = workspace_store.create_report_delivery(
            delivery_id, token_hash, report["id"], report["workspace_id"], owner_id,
            str(artifact), filename, time.time() + expires_in_days * 86400, max_downloads,
        )
        if rotate_previous:
            rotate_report_deliveries(report["id"], owner_id, delivery_id)
    except Exception:
        temporary.unlink(missing_ok=True)
        artifact.unlink(missing_ok=True)
        raise
    return delivery, token


def rotate_report_deliveries(report_id: str, owner_id: str, keep_id: str) -> None:
    for previous in workspace_store.list_report_deliveries(owner_id, report_id):
        if previous["id"] != keep_id and not previous["revoked"]:
            workspace_store.revoke_report_delivery(previous["id"], owner_id)


def run_report_schedule(schedule: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    owner_id = schedule["owner_id"]
    following = next_run_at(schedule, time.time()) if schedule["enabled"] else None
    try:
        report = workspace_store.get_saved_report(schedule["saved_report_id"], owner_id)
        if not report:
            raise ValueError("The saved report no longer exists.")
        payload, _ = execute_saved_report(report, owner_id)
        updated = workspace_store.complete_report_schedule_run(
            schedule["id"], owner_id, "success", following,
        )
        workspace_store.record_event(
            "report_schedule_run", report["workspace_id"],
            {"schedule_id": schedule["id"], "report_id": report["id"], "status": "success"},
            owner_id=owner_id,
        )
        return payload, updated
    except Exception as exc:
        updated = workspace_store.complete_report_schedule_run(
            schedule["id"], owner_id, "failed", following, str(exc),
        )
        workspace_store.record_event(
            "report_schedule_run", schedule["workspace_id"],
            {"schedule_id": schedule["id"], "report_id": schedule["saved_report_id"],
             "status": "failed", "error": str(exc)[:200]}, owner_id=owner_id,
        )
        return None, updated


def public_executive_delivery(delivery: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in delivery.items() if key not in {"artifact_path", "owner_id"}}


def create_executive_delivery_snapshot(
    schedule: dict[str, Any], snapshot: dict[str, Any], payload: dict[str, Any], owner_id: str,
) -> tuple[dict[str, Any], str]:
    delivery_id = uuid.uuid4().hex
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    filename_base = re.sub(r"[^A-Za-z0-9._-]+", "-", schedule["name"]).strip("-.") or "executive-synthesis"
    filename = f"{filename_base[:70]}.pdf"
    artifact = workspace_store.delivery_dir / f"{delivery_id}.pdf"
    temporary = artifact.with_suffix(".tmp")
    content = build_executive_synthesis_pdf(
        payload, snapshot_name=snapshot["name"], review_status=snapshot["review_status"],
        reviewed_by=snapshot["reviewed_by"], review_note=snapshot["review_note"],
    )
    try:
        temporary.write_bytes(content)
        temporary.chmod(0o600)
        temporary.replace(artifact)
        delivery = workspace_store.create_executive_delivery(
            delivery_id, schedule["id"], snapshot["id"], token_hash, owner_id,
            str(artifact), filename, time.time() + schedule["expires_in_days"] * 86400,
            schedule["max_downloads"],
        )
        if schedule.get("id"):
            for previous in workspace_store.list_executive_deliveries(owner_id, schedule["id"]):
                if previous["id"] != delivery_id and not previous["revoked"]:
                    workspace_store.revoke_executive_delivery(previous["id"], owner_id)
    except Exception:
        temporary.unlink(missing_ok=True)
        artifact.unlink(missing_ok=True)
        raise
    return delivery, token


def run_executive_schedule(
    schedule: dict[str, Any], issue_link: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any], str | None]:
    owner_id = schedule["owner_id"]
    following = next_run_at(schedule, time.time()) if schedule["enabled"] else None
    snapshot = None
    delivery = None
    token = None
    try:
        payload = _build_current_connected_synthesis(owner_id)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        snapshot_name = f"{schedule['name'][:48]} - {stamp} - {uuid.uuid4().hex[:6]}"
        snapshot = workspace_store.create_executive_snapshot(
            str(uuid.uuid4()), owner_id, snapshot_name, payload, schedule["id"],
        )
        if not schedule["approval_required"]:
            snapshot = workspace_store.transition_executive_snapshot_review(
                snapshot["id"], owner_id, "system", "draft", "approved",
                "Approval was not required by this schedule.",
            )
        if not schedule["approval_required"] and (issue_link or schedule["recipient"]):
            delivery, token = create_executive_delivery_snapshot(schedule, snapshot, payload, owner_id)
        if not schedule["approval_required"] and schedule["recipient"]:
            settings = SMTPSettings.from_env()
            if settings is None:
                raise ValueError("Email delivery is not configured.")
            secure_url = f"{schedule['public_base_url']}/shared/executive/{token}"
            send_report_email(
                settings, schedule["recipient"], schedule["name"], secure_url,
                schedule["expires_in_days"], schedule["max_downloads"],
            )
        run_status = "awaiting_approval" if schedule["approval_required"] else "success"
        updated = workspace_store.complete_executive_schedule_run(
            schedule["id"], owner_id, run_status, following,
            snapshot_id=snapshot["id"], delivery_id=delivery["id"] if delivery else None,
        )
        workspace_store.record_event(
            "executive_schedule_run",
            details={"schedule_id": schedule["id"], "status": run_status,
                     "snapshot_id": snapshot["id"], "delivery_id": delivery["id"] if delivery else None,
                     "emailed": bool(schedule["recipient"] and not schedule["approval_required"]),
                     "approval_required": schedule["approval_required"]}, owner_id=owner_id,
        )
        return payload, updated, token
    except Exception as exc:
        if delivery:
            workspace_store.revoke_executive_delivery(delivery["id"], owner_id)
        updated = workspace_store.complete_executive_schedule_run(
            schedule["id"], owner_id, "failed", following, str(exc),
            snapshot_id=snapshot["id"] if snapshot else None,
            delivery_id=delivery["id"] if delivery else None,
        )
        workspace_store.record_event(
            "executive_schedule_run",
            details={"schedule_id": schedule["id"], "status": "failed",
                     "error": str(exc)[:200]}, owner_id=owner_id,
        )
        return None, updated, None


def run_due_report_schedules() -> int:
    due = workspace_store.due_report_schedules(time.time())
    for schedule in due:
        run_report_schedule(schedule)
    executive_due = workspace_store.due_executive_schedules(time.time())
    for schedule in executive_due:
        run_executive_schedule(schedule)
    return len(due) + len(executive_due)


async def schedule_worker(stop: asyncio.Event) -> None:
    while not stop.is_set():
        await asyncio.to_thread(run_due_report_schedules)
        try:
            await asyncio.wait_for(stop.wait(), timeout=60)
        except asyncio.TimeoutError:
            pass


@app.post("/api/saved-reports")
async def create_saved_report(
    session_id: str = Form(...), name: str = Form(...), start_date: str = Form(""),
    end_date: str = Form(""), status: str = Form(""),
):
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Workspace not found. Reopen or upload the file again.")
    try:
        normalized_name = normalize_saved_report_name(name)
        filters = parse_saved_report_filters(session.mode, start_date, end_date, status)
        report = workspace_store.create_saved_report(
            uuid.uuid4().hex, session_id, current_owner(), normalized_name, session.mode, filters,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "A saved report with that name already exists for this workspace.") from exc
    workspace_store.record_event(
        "saved_report_created", session_id, {"report_id": report["id"], "name": report["name"], "mode": session.mode},
        owner_id=current_owner(),
    )
    return report


@app.get("/api/saved-reports")
async def list_saved_reports(workspace_id: str = ""):
    return {"reports": workspace_store.list_saved_reports(current_owner(), workspace_id or None)}


@app.post("/api/saved-reports/update")
async def update_saved_report(
    report_id: str = Form(...), name: str = Form(...), start_date: str = Form(""),
    end_date: str = Form(""), status: str = Form(""),
):
    existing = workspace_store.get_saved_report(report_id, current_owner())
    if not existing:
        raise HTTPException(404, "Saved report not found.")
    try:
        normalized_name = normalize_saved_report_name(name)
        filters = parse_saved_report_filters(existing["mode"], start_date, end_date, status)
        report = workspace_store.update_saved_report(report_id, current_owner(), normalized_name, filters)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "A saved report with that name already exists for this workspace.") from exc
    workspace_store.record_event(
        "saved_report_updated", existing["workspace_id"], {"report_id": report_id, "name": report["name"]},
        owner_id=current_owner(),
    )
    return report


@app.post("/api/saved-reports/run")
async def run_saved_report(report_id: str = Form(...)):
    report = workspace_store.get_saved_report(report_id, current_owner())
    if not report:
        raise HTTPException(404, "Saved report not found.")
    try:
        payload, updated = execute_saved_report(report, current_owner())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    workspace_store.record_event(
        "saved_report_run", report["workspace_id"], {"report_id": report_id, "name": report["name"]},
        owner_id=current_owner(),
    )
    return {"saved_report": updated, "report": payload}


@app.post("/api/report-schedules")
async def save_report_schedule(
    report_id: str = Form(...), cadence: str = Form(...), time_of_day: str = Form(...),
    timezone: str = Form(...), weekday: str = Form(""), day_of_month: str = Form(""),
    enabled: bool = Form(True),
):
    owner_id = current_owner()
    report = workspace_store.get_saved_report(report_id, owner_id)
    if not report:
        raise HTTPException(404, "Saved report not found.")
    try:
        config = validate_schedule(
            cadence, time_of_day, timezone,
            int(weekday) if weekday != "" else None,
            int(day_of_month) if day_of_month != "" else None,
        )
        following = next_run_at(config, time.time()) if enabled else None
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    schedule = workspace_store.upsert_report_schedule(
        uuid.uuid4().hex, report_id, report["workspace_id"], owner_id,
        config, enabled, following,
    )
    workspace_store.record_event(
        "report_schedule_saved", report["workspace_id"],
        {"schedule_id": schedule["id"], "report_id": report_id,
         "cadence": schedule["cadence"], "enabled": schedule["enabled"]}, owner_id=owner_id,
    )
    return schedule


@app.get("/api/report-schedules")
async def list_report_schedules(workspace_id: str = ""):
    return {"schedules": workspace_store.list_report_schedules(
        current_owner(), workspace_id or None,
    )}


@app.post("/api/report-schedules/toggle")
async def toggle_report_schedule(schedule_id: str = Form(...), enabled: bool = Form(...)):
    owner_id = current_owner()
    schedule = workspace_store.get_report_schedule(schedule_id, owner_id)
    if not schedule:
        raise HTTPException(404, "Report schedule not found.")
    following = next_run_at(schedule, time.time()) if enabled else None
    updated = workspace_store.set_report_schedule_enabled(
        schedule_id, owner_id, enabled, following,
    )
    workspace_store.record_event(
        "report_schedule_toggled", schedule["workspace_id"],
        {"schedule_id": schedule_id, "enabled": enabled}, owner_id=owner_id,
    )
    return updated


@app.post("/api/report-schedules/run")
async def run_schedule_now(schedule_id: str = Form(...)):
    schedule = workspace_store.get_report_schedule(schedule_id, current_owner())
    if not schedule:
        raise HTTPException(404, "Report schedule not found.")
    payload, updated = run_report_schedule(schedule)
    if updated and updated["last_status"] == "failed":
        raise HTTPException(400, updated["last_error"] or "Scheduled refresh failed.")
    return {"schedule": updated, "report": payload}


@app.post("/api/report-schedules/delete")
async def delete_report_schedule(schedule_id: str = Form(...)):
    schedule = workspace_store.delete_report_schedule(schedule_id, current_owner())
    if not schedule:
        raise HTTPException(404, "Report schedule not found.")
    workspace_store.record_event(
        "report_schedule_deleted", schedule["workspace_id"],
        {"schedule_id": schedule_id, "report_id": schedule["saved_report_id"]},
        owner_id=current_owner(),
    )
    return {"deleted": True, "schedule_id": schedule_id}


@app.post("/api/report-deliveries")
async def create_report_delivery(
    report_id: str = Form(...), expires_in_days: int = Form(7),
    max_downloads: int = Form(10),
):
    owner_id = current_owner()
    report = workspace_store.get_saved_report(report_id, owner_id)
    if not report:
        raise HTTPException(404, "Saved report not found.")
    try:
        delivery, token = create_delivery_snapshot(
            report, owner_id, expires_in_days, max_downloads,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    workspace_store.record_event(
        "report_delivery_created", report["workspace_id"],
        {"delivery_id": delivery["id"], "report_id": report_id,
         "expires_in_days": expires_in_days, "max_downloads": max_downloads}, owner_id=owner_id,
    )
    return {"delivery": public_delivery(delivery), "url_path": f"/shared/reports/{token}"}


@app.get("/api/report-deliveries/email/status")
async def email_delivery_status():
    try:
        settings = SMTPSettings.from_env()
    except (ValueError, TypeError) as exc:
        return {"configured": False, "error": str(exc)}
    return {
        "configured": settings is not None,
        "from_address": settings.from_address if settings else None,
        "public_base_url_configured": bool(settings and settings.public_base_url),
    }


@app.post("/api/report-deliveries/email")
async def email_report_delivery(
    request: Request, report_id: str = Form(...), recipient: str = Form(...),
    expires_in_days: int = Form(7), max_downloads: int = Form(10),
):
    owner_id = current_owner()
    report = workspace_store.get_saved_report(report_id, owner_id)
    if not report:
        raise HTTPException(404, "Saved report not found.")
    try:
        settings = SMTPSettings.from_env()
        if settings is None:
            raise HTTPException(503, "Email delivery is not configured. Add the SMTP environment settings first.")
        recipient = validate_email_address(recipient)
        base_url = settings.public_base_url or str(request.base_url).rstrip("/")
        validate_public_base_url(base_url)
        delivery, token = create_delivery_snapshot(
            report, owner_id, expires_in_days, max_downloads, rotate_previous=False,
        )
    except HTTPException:
        raise
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    secure_url = f"{base_url}/shared/reports/{token}"
    try:
        await asyncio.to_thread(
            send_report_email, settings, recipient, report["name"], secure_url,
            expires_in_days, max_downloads,
        )
    except Exception as exc:
        workspace_store.delete_report_delivery(delivery["id"], owner_id)
        workspace_store.record_event(
            "report_email_failed", report["workspace_id"],
            {"report_id": report_id, "recipient_domain": recipient.rsplit("@", 1)[-1],
             "error_type": type(exc).__name__}, owner_id=owner_id,
        )
        raise HTTPException(502, "Email delivery failed. Check the SMTP configuration and try again.") from exc
    workspace_store.record_event(
        "report_email_sent", report["workspace_id"],
        {"delivery_id": delivery["id"], "report_id": report_id,
         "recipient_domain": recipient.rsplit("@", 1)[-1]}, owner_id=owner_id,
    )
    rotate_report_deliveries(report_id, owner_id, delivery["id"])
    return {"sent": True, "delivery": public_delivery(delivery)}


@app.get("/api/report-deliveries")
async def list_report_deliveries(report_id: str = ""):
    deliveries = workspace_store.list_report_deliveries(current_owner(), report_id or None)
    return {"deliveries": [public_delivery(item) for item in deliveries]}


@app.post("/api/report-deliveries/revoke")
async def revoke_report_delivery(delivery_id: str = Form(...)):
    delivery = workspace_store.revoke_report_delivery(delivery_id, current_owner())
    if not delivery:
        raise HTTPException(404, "Secure report link not found.")
    workspace_store.record_event(
        "report_delivery_revoked", delivery["workspace_id"],
        {"delivery_id": delivery_id, "report_id": delivery["saved_report_id"]},
        owner_id=current_owner(),
    )
    return public_delivery(delivery)


@app.post("/api/report-deliveries/delete")
async def delete_report_delivery(delivery_id: str = Form(...)):
    delivery = workspace_store.delete_report_delivery(delivery_id, current_owner())
    if not delivery:
        raise HTTPException(404, "Secure report link not found.")
    workspace_store.record_event(
        "report_delivery_deleted", delivery["workspace_id"],
        {"delivery_id": delivery_id, "report_id": delivery["saved_report_id"]},
        owner_id=current_owner(),
    )
    return {"deleted": True, "delivery_id": delivery_id}


@app.get("/shared/reports/{token}")
async def download_shared_report(token: str):
    if not 20 <= len(token) <= 100 or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        raise HTTPException(404, "Secure report link not found.")
    delivery = workspace_store.consume_report_delivery(
        hashlib.sha256(token.encode()).hexdigest(), time.time(),
    )
    if not delivery:
        raise HTTPException(410, "This secure report link has expired, was revoked, or reached its download limit.")
    artifact = Path(delivery["artifact_path"])
    if not artifact.is_file():
        raise HTTPException(410, "This report snapshot is no longer available.")
    workspace_store.record_event(
        "report_delivery_downloaded", delivery["workspace_id"],
        {"delivery_id": delivery["id"], "report_id": delivery["saved_report_id"],
         "download_count": delivery["download_count"]}, owner_id=delivery["owner_id"],
    )
    return FileResponse(
        artifact,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=delivery["filename"],
        headers={"Cache-Control": "no-store, private", "X-Robots-Tag": "noindex, nofollow"},
    )


@app.post("/api/saved-reports/delete")
async def delete_saved_report(report_id: str = Form(...)):
    report = workspace_store.delete_saved_report(report_id, current_owner())
    if not report:
        raise HTTPException(404, "Saved report not found.")
    workspace_store.record_event(
        "saved_report_deleted", report["workspace_id"], {"report_id": report_id, "name": report["name"]},
        owner_id=current_owner(),
    )
    return {"deleted": True, "report_id": report_id}


@app.post("/api/management-dashboards")
async def create_management_dashboard(name: str = Form(...)):
    owner_id = current_owner()
    try:
        dashboard = workspace_store.create_management_dashboard(
            uuid.uuid4().hex, owner_id, normalize_dashboard_name(name),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "A management dashboard with that name already exists.") from exc
    workspace_store.record_event(
        "management_dashboard_created", details={"dashboard_id": dashboard["id"], "name": dashboard["name"]},
        owner_id=owner_id,
    )
    return dashboard


@app.get("/api/management-dashboards")
async def list_management_dashboards():
    return {"dashboards": workspace_store.list_management_dashboards(current_owner())}


@app.get("/api/management-dashboards/{dashboard_id}")
async def get_management_dashboard(dashboard_id: str):
    dashboard = management_dashboard_payload(dashboard_id, current_owner())
    if not dashboard:
        raise HTTPException(404, "Management dashboard not found.")
    return dashboard


@app.post("/api/management-dashboards/update")
async def update_management_dashboard(dashboard_id: str = Form(...), name: str = Form(...)):
    try:
        dashboard = workspace_store.update_management_dashboard(
            dashboard_id, current_owner(), normalize_dashboard_name(name),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "A management dashboard with that name already exists.") from exc
    if not dashboard:
        raise HTTPException(404, "Management dashboard not found.")
    workspace_store.record_event(
        "management_dashboard_updated", details={"dashboard_id": dashboard_id, "name": dashboard["name"]},
        owner_id=current_owner(),
    )
    return dashboard


@app.post("/api/management-dashboards/delete")
async def delete_management_dashboard(dashboard_id: str = Form(...)):
    dashboard = workspace_store.delete_management_dashboard(dashboard_id, current_owner())
    if not dashboard:
        raise HTTPException(404, "Management dashboard not found.")
    workspace_store.record_event(
        "management_dashboard_deleted", details={"dashboard_id": dashboard_id, "name": dashboard["name"]},
        owner_id=current_owner(),
    )
    return {"deleted": True, "dashboard_id": dashboard_id}


@app.post("/api/management-dashboards/items")
async def add_management_dashboard_item(
    dashboard_id: str = Form(...), report_id: str = Form(...),
):
    owner_id = current_owner()
    dashboard = workspace_store.get_management_dashboard(dashboard_id, owner_id)
    report = workspace_store.get_saved_report(report_id, owner_id)
    if not dashboard:
        raise HTTPException(404, "Management dashboard not found.")
    if not report:
        raise HTTPException(404, "Saved report not found.")
    try:
        item = workspace_store.add_dashboard_item(
            uuid.uuid4().hex, dashboard_id, report_id, report["workspace_id"], owner_id,
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "That saved report is already on this dashboard.") from exc
    try:
        execute_saved_report(report, owner_id)
    except Exception as exc:
        workspace_store.update_dashboard_item_snapshot(
            item["id"], owner_id, "failed", None, str(exc),
        )
    workspace_store.record_event(
        "management_dashboard_item_added", report["workspace_id"],
        {"dashboard_id": dashboard_id, "report_id": report_id}, owner_id=owner_id,
    )
    return management_dashboard_payload(dashboard_id, owner_id)


@app.post("/api/management-dashboards/items/delete")
async def delete_management_dashboard_item(item_id: str = Form(...)):
    item = workspace_store.delete_dashboard_item(item_id, current_owner())
    if not item:
        raise HTTPException(404, "Dashboard item not found.")
    workspace_store.record_event(
        "management_dashboard_item_deleted", item["workspace_id"],
        {"dashboard_id": item["dashboard_id"], "report_id": item["saved_report_id"]},
        owner_id=current_owner(),
    )
    return {"deleted": True, "item_id": item_id}


@app.post("/api/management-dashboards/refresh")
async def refresh_management_dashboard(dashboard_id: str = Form(...)):
    owner_id = current_owner()
    dashboard = workspace_store.get_management_dashboard(dashboard_id, owner_id)
    if not dashboard:
        raise HTTPException(404, "Management dashboard not found.")
    for item in workspace_store.list_dashboard_items(dashboard_id, owner_id):
        report = workspace_store.get_saved_report(item["saved_report_id"], owner_id)
        if not report:
            workspace_store.update_dashboard_item_snapshot(
                item["id"], owner_id, "failed", None, "The saved report no longer exists.",
            )
            continue
        try:
            execute_saved_report(report, owner_id)
        except Exception as exc:
            workspace_store.update_dashboard_item_snapshot(
                item["id"], owner_id, "failed", item.get("snapshot"), str(exc),
            )
    result = management_dashboard_payload(dashboard_id, owner_id)
    workspace_store.record_event(
        "management_dashboard_refreshed",
        details={"dashboard_id": dashboard_id, "item_count": len(result["items"])}, owner_id=owner_id,
    )
    return result


@app.post("/api/financial-report")
async def financial_report(session_id: str = Form(...)):
    cleanup_sessions()
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Session expired. Upload the workbook again.")
    if session.mode != "financial":
        raise HTTPException(400, "Upload a workbook in Financial Diagnostic mode.")
    with session.lock:
        session.touched_at = time.time()
        return session.dataset.report()


@app.post("/api/export")
async def export_report(
    session_id: str = Form(...), start_date: str = Form(""),
    end_date: str = Form(""), status: str = Form(""),
):
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Session expired. Reopen or upload the file again.")
    with session.lock:
        session.touched_at = time.time()
        try:
            if session.mode == "financial":
                content = export_financial_report(session.dataset.report())
                name = "financial-diagnostic.xlsx"
            else:
                from datetime import date
                start = date.fromisoformat(start_date) if start_date else None
                end = date.fromisoformat(end_date) if end_date else None
                if start and end and start > end:
                    raise ValueError("Start date must be on or before the end date.")
                if session.mode == "crm":
                    report = build_crm_report(session.dataset, start, end, status or None)
                elif session.mode == "marketing":
                    report = build_marketing_report(session.dataset, start, end, status or None)
                elif session.mode == "service":
                    report = build_service_report(session.dataset, start, end, status or None)
                elif session.mode == "supplier":
                    report = build_supplier_report(session.dataset, start, end, status or None)
                elif session.mode == "workforce":
                    report = build_workforce_report(session.dataset, start, end, status or None)
                elif session.mode == "inventory":
                    report = build_inventory_report(session.dataset, start, end, status or None)
                elif session.mode == "pricing":
                    report = build_pricing_report(session.dataset, start, end, status or None)
                elif session.mode == "payments":
                    report = build_payment_report(session.dataset, start, end, status or None)
                elif session.mode == "budget":
                    report = build_budget_report(session.dataset, start, end, status or None)
                elif session.mode == "reputation":
                    report = build_reputation_report(session.dataset, start, end, status or None)
                elif session.mode == "loyalty":
                    report = build_loyalty_report(session.dataset, start, end, status or None)
                else:
                    report = build_health_report(session.dataset, ReportFilters(start, end, status or None))
                content = export_travel_report(report)
                name = {"crm": "sales-pipeline-report.xlsx", "marketing": "marketing-performance-report.xlsx", "service": "customer-service-report.xlsx", "supplier": "supplier-performance-report.xlsx", "workforce": "workforce-performance-report.xlsx", "inventory": "inventory-capacity-report.xlsx", "pricing": "pricing-yield-report.xlsx", "payments": "payments-collections-report.xlsx", "banking": "bank-cash-flow-report.xlsx", "budget": "budget-versus-actual-report.xlsx", "reputation": "customer-reputation-report.xlsx", "loyalty": "customer-loyalty-report.xlsx"}.get(session.mode, "agency-health-report.xlsx")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    workspace_store.record_event("report_exported", session_id, {
        "mode": session.mode, "format": "xlsx",
    }, owner_id=current_owner())
    return StreamingResponse(
        iter([content]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@app.post("/api/financial-ask")
async def financial_ask(session_id: str = Form(...), question: str = Form(...)):
    cleanup_sessions()
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Session expired. Upload the workbook again.")
    if session.mode != "financial":
        raise HTTPException(400, "Upload a workbook in Financial Diagnostic mode.")
    if not question.strip() or len(question) > 500:
        raise HTTPException(400, "Question must contain 1–500 characters.")
    with session.lock:
        session.touched_at = time.time()
        payload = run_verified_question(session, question)
    record_question_coverage(session_id, session, question, payload)
    record_first_successful_answer(session_id, session, payload)
    return payload


@app.post("/api/financial-mapping")
async def financial_mapping(session_id: str = Form(...), mapping_json: str = Form(...)):
    import json
    cleanup_sessions()
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Session expired. Upload the workbook again.")
    require_workspace_role(session_id, "editor")
    if session.mode != "financial":
        raise HTTPException(400, "Upload a workbook in Financial Diagnostic mode.")
    previous_mapping = session.dataset.mapping_payload()
    try:
        mapping = json.loads(mapping_json)
        session.dataset.set_mapping(mapping)
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        workspace_store.record_mapping_evaluation(
            session_id, current_owner(), session.mode, "failed",
            {"reason": mapping_failure_reason(exc)},
        )
        raise HTTPException(400, str(exc)) from exc
    session.touched_at = time.time()
    current_mapping = session.dataset.mapping_payload()
    workspace_store.update_mapping(session_id, current_mapping)
    changes = mapping_change_details(previous_mapping, current_mapping)
    workspace_store.record_mapping_evaluation(
        session_id, current_owner(), session.mode, "correction", changes,
    )
    workspace_store.record_event(
        "financial_mapping_updated", session_id,
        {"corrected_field_count": changes["corrected_field_count"]}, owner_id=current_owner(),
    )
    return {"metric_mapping": current_mapping}


@app.post("/api/teams")
async def create_team(name: str = Form(...)):
    try:
        team = workspace_store.create_team(
            uuid.uuid4().hex, current_owner(), normalize_team_name(name),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "A team with that name already exists.") from exc
    workspace_store.record_event(
        "team_created", details={"team_id": team["id"], "name": team["name"]},
        owner_id=current_owner(),
    )
    return team


@app.get("/api/teams")
async def list_teams():
    return {
        "teams": workspace_store.list_teams(current_owner()),
        "named_accounts_configured": bool(AUTH_USER_HASHES or AUTH_USERS),
    }


@app.get("/api/teams/{team_id}")
async def get_team(team_id: str):
    team = workspace_store.get_team(team_id, current_owner())
    if not team:
        raise HTTPException(404, "Team not found.")
    workspaces = [
        {"id": item["id"], "filename": item["filename"], "mode": item["mode"],
         "access_role": item["access_role"], "owned": item["owner_id"] == current_owner()}
        for item in workspace_store.list(limit=200, owner_id=current_owner())
        if item.get("team_id") == team_id
    ]
    return {
        **team, "members": workspace_store.list_team_members(team_id, current_owner()),
        "workspaces": workspaces,
    }


@app.post("/api/teams/members")
async def set_team_member(
    team_id: str = Form(...), username: str = Form(...), role: str = Form(...),
):
    team = require_team_admin(team_id)
    username = username.strip()
    if role not in ROLE_LEVEL:
        raise HTTPException(400, "Role must be viewer, editor, or admin.")
    if username not in known_account_ids():
        raise HTTPException(400, "That username is not a configured Read My Data account.")
    if username == team["owner_id"] and role != "admin":
        raise HTTPException(400, "The team owner must remain an admin.")
    member = workspace_store.set_team_member(team_id, username, role)
    workspace_store.record_event(
        "team_member_updated", details={"team_id": team_id, "member": username, "role": role},
        owner_id=current_owner(),
    )
    return member


@app.post("/api/teams/members/remove")
async def remove_team_member(team_id: str = Form(...), username: str = Form(...)):
    team = require_team_admin(team_id)
    username = username.strip()
    if username == team["owner_id"]:
        raise HTTPException(400, "The team owner cannot be removed.")
    if not workspace_store.remove_team_member(team_id, username):
        raise HTTPException(404, "Team member not found.")
    workspace_store.record_event(
        "team_member_removed", details={"team_id": team_id, "member": username},
        owner_id=current_owner(),
    )
    return {"removed": True, "username": username}


@app.post("/api/teams/workspaces/share")
async def share_workspace_with_team(
    team_id: str = Form(...), workspace_id: str = Form(...),
):
    require_team_admin(team_id)
    workspace = workspace_store.get(workspace_id, owner_id=current_owner())
    if not workspace:
        raise HTTPException(404, "Workspace not found.")
    if workspace.get("team_id") and workspace["team_id"] != team_id:
        raise HTTPException(409, "Remove this workspace from its current team before sharing it elsewhere.")
    if not workspace.get("team_id") and workspace["owner_id"] != current_owner():
        raise HTTPException(403, "Only the workspace owner can share a personal workspace.")
    workspace_store.assign_workspace_team(workspace_id, team_id)
    workspace_store.record_event(
        "workspace_shared_with_team", workspace_id, {"team_id": team_id}, owner_id=current_owner(),
    )
    return {"shared": True, "workspace_id": workspace_id, "team_id": team_id}


@app.post("/api/teams/workspaces/unshare")
async def unshare_workspace_from_team(workspace_id: str = Form(...)):
    workspace = workspace_store.get(workspace_id, owner_id=current_owner())
    if not workspace:
        raise HTTPException(404, "Workspace not found.")
    if not workspace.get("team_id"):
        raise HTTPException(400, "Workspace is not shared with a team.")
    require_team_admin(workspace["team_id"])
    workspace_store.assign_workspace_team(workspace_id, None)
    workspace_store.record_event(
        "workspace_unshared_from_team", workspace_id,
        {"team_id": workspace["team_id"]}, owner_id=current_owner(),
    )
    return {"shared": False, "workspace_id": workspace_id}


@app.post("/api/teams/delete")
async def delete_team(team_id: str = Form(...)):
    team = workspace_store.delete_team(team_id, current_owner())
    if not team:
        raise HTTPException(403, "Only the team owner can delete this team.")
    workspace_store.record_event(
        "team_deleted", details={"team_id": team_id, "name": team["name"]}, owner_id=current_owner(),
    )
    return {"deleted": True, "team_id": team_id}


@app.get("/api/workspaces")
async def list_workspaces():
    cleanup_sessions()
    items = workspace_store.list(owner_id=current_owner())
    return {"workspaces": [
        {
            "id": item["id"], "mode": item["mode"], "filename": item["filename"],
            "created_at": item["created_at"], "updated_at": item["updated_at"],
            "team_id": item.get("team_id"), "team_name": item.get("team_name"),
            "access_role": item.get("access_role"), "owned": item["owner_id"] == current_owner(),
        }
        for item in items if Path(item["file_path"]).exists()
    ]}


@app.get("/api/connected-view")
async def connected_business_view():
    """Discover safe relationships across the current owner's persisted datasets."""
    cleanup_sessions()
    profiles = []
    for workspace in workspace_store.list(limit=50, owner_id=current_owner()):
        if not Path(workspace["file_path"]).exists():
            continue
        session = get_session(workspace["id"])
        if not session:
            continue
        if session.mode == "financial":
            profiles.append({
                "id": workspace["id"], "mode": session.mode, "filename": workspace["filename"],
                "row_count": 0, "entities": [], "_values": {},
            })
            continue
        with session.lock:
            profiles.append(workspace_entity_profile(workspace, session.dataset))
    return build_connected_view(profiles)


def _build_current_connected_synthesis(owner_id: str | None = None) -> dict[str, Any]:
    """Run every currently eligible connected analysis and prioritize its evidence."""
    owner_id = owner_id or current_owner()
    cleanup_sessions()
    profiles = []
    for workspace in workspace_store.list(limit=50, owner_id=owner_id):
        if not Path(workspace["file_path"]).exists():
            continue
        session = get_session(workspace["id"], owner_id)
        if not session:
            continue
        if session.mode == "financial":
            profiles.append({
                "id": workspace["id"], "mode": session.mode, "filename": workspace["filename"],
                "row_count": 0, "entities": [], "_values": {},
            })
            continue
        with session.lock:
            profiles.append(workspace_entity_profile(workspace, session.dataset))
    connected_view = build_connected_view(profiles)
    results = []
    failures = []

    for insight in connected_view["insights"]:
        action = insight.get("action")
        if not action:
            continue
        action_type = action["type"]
        try:
            if action_type == "booking_to_cash":
                pairs = [
                    (action["travel_workspace_id"], "travel"),
                    (action["payments_workspace_id"], "payments"),
                ]
                function = booking_to_cash_analysis
            elif action_type == "profit_after_service_recovery":
                pairs = [
                    (action["travel_workspace_id"], "travel"),
                    (action["service_workspace_id"], "service"),
                ]
                function = profit_after_service_recovery_analysis
            elif action_type == "customer_lifetime_economics":
                pairs = [
                    (action["travel_workspace_id"], "travel"),
                    (action["loyalty_workspace_id"], "loyalty"),
                ]
                function = customer_lifetime_economics_analysis
            elif action_type == "acquisition_quality":
                pairs = [
                    (action["marketing_workspace_id"], "marketing"),
                    (action["crm_workspace_id"], "crm"),
                ]
                function = acquisition_quality_analysis
            elif action_type == "acquisition_to_realized_revenue":
                pairs = [
                    (action["marketing_workspace_id"], "marketing"),
                    (action["travel_workspace_id"], "travel"),
                ]
                function = acquisition_to_realized_revenue_analysis
            elif action_type == "capacity_adjusted_package_performance":
                pairs = [
                    (action["travel_workspace_id"], "travel"),
                    (action["inventory_workspace_id"], "inventory"),
                ]
                function = capacity_adjusted_package_performance_analysis
            elif action_type == "supplier_and_capacity_risk":
                pairs = [
                    (action["supplier_workspace_id"], "supplier"),
                    (action["inventory_workspace_id"], "inventory"),
                ]
                function = supplier_and_capacity_risk_analysis
            elif action_type == "price_realization_and_contribution":
                pairs = [
                    (action["pricing_workspace_id"], "pricing"),
                    (action["travel_workspace_id"], "travel"),
                ]
                function = price_realization_and_contribution_analysis
            else:
                continue

            selected = []
            for workspace_id, expected_mode in pairs:
                session = get_session(workspace_id, owner_id)
                if not session:
                    raise ValueError("A source workspace is unavailable.")
                if session.mode != expected_mode:
                    raise ValueError(f"Expected a {expected_mode} workspace.")
                selected.append((workspace_id, session))
            with ExitStack() as stack:
                for _, session in sorted(selected, key=lambda item: item[0]):
                    stack.enter_context(session.lock)
                results.append(function(*(session.dataset for _, session in selected)))
        except (ValueError, KeyError) as exc:
            failures.append({"title": insight["title"], "analysis": action_type, "reason": str(exc)})

    return build_connected_executive_synthesis(connected_view, results, failures)


@app.post("/api/connected/executive-synthesis")
async def connected_executive_synthesis():
    """Run every currently eligible connected analysis and prioritize its evidence."""
    result = _build_current_connected_synthesis()
    workspace_store.record_event(
        "connected_executive_synthesis_run",
        details={
            "completed_analyses": result["readiness"]["completed_analyses"],
            "failed_analyses": result["readiness"]["failed_analyses"],
            "primary_constraint": result["constraint"]["primary"],
        },
        owner_id=current_owner(),
    )
    return result


@app.post("/api/connected/executive-snapshots")
async def create_connected_executive_snapshot(name: str = Form(...)):
    snapshot_name = name.strip()
    if not snapshot_name or len(snapshot_name) > 80:
        raise HTTPException(400, "Snapshot name must contain 1 to 80 characters.")
    payload = _build_current_connected_synthesis()
    try:
        snapshot = workspace_store.create_executive_snapshot(
            str(uuid.uuid4()), current_owner(), snapshot_name, payload,
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "A snapshot with this name already exists.") from exc
    workspace_store.record_event(
        "connected_executive_snapshot_created",
        details={"snapshot_id": snapshot["id"], "name": snapshot_name},
        owner_id=current_owner(),
    )
    return snapshot


@app.get("/api/connected/executive-snapshots")
async def list_connected_executive_snapshots():
    return {"snapshots": workspace_store.list_executive_snapshots(current_owner())}


@app.get("/api/connected/executive-snapshots/{snapshot_id}")
async def get_connected_executive_snapshot(snapshot_id: str):
    snapshot = workspace_store.get_executive_snapshot(snapshot_id, current_owner())
    if not snapshot:
        raise HTTPException(404, "Executive snapshot not found.")
    snapshot["review_events"] = workspace_store.list_executive_review_events(
        snapshot_id, current_owner(),
    )
    return snapshot


@app.post("/api/connected/executive-snapshots/{snapshot_id}/review")
async def review_connected_executive_snapshot(
    snapshot_id: str, action: str = Form(...), note: str = Form(""),
):
    owner_id = current_owner()
    snapshot = workspace_store.get_executive_snapshot(snapshot_id, owner_id)
    if not snapshot:
        raise HTTPException(404, "Executive snapshot not found.")
    normalized_note = " ".join(note.split())
    if len(normalized_note) > 500:
        raise HTTPException(400, "Review notes cannot exceed 500 characters.")
    transitions = {
        "submit": {"draft": "in_review", "rejected": "in_review"},
        "approve": {"in_review": "approved"},
        "reject": {"in_review": "rejected"},
        "reopen": {"approved": "in_review", "rejected": "in_review"},
    }
    if action not in transitions or snapshot["review_status"] not in transitions[action]:
        raise HTTPException(
            409, f"Cannot {action} a snapshot in {snapshot['review_status']} status.",
        )
    if action in {"reject", "reopen"} and not normalized_note:
        raise HTTPException(400, "Add a review note explaining this decision.")
    updated = workspace_store.transition_executive_snapshot_review(
        snapshot_id, owner_id, owner_id, snapshot["review_status"],
        transitions[action][snapshot["review_status"]], normalized_note,
    )
    if not updated:
        raise HTTPException(409, "The snapshot review status changed. Refresh and try again.")
    revoked_deliveries = 0
    if snapshot["review_status"] == "approved" and updated["review_status"] != "approved":
        revoked_deliveries = workspace_store.revoke_executive_deliveries_for_snapshot(
            snapshot_id, owner_id,
        )
        if snapshot["origin_schedule_id"]:
            workspace_store.mark_executive_schedule_awaiting_approval(
                snapshot["origin_schedule_id"], owner_id,
            )
    workspace_store.record_event(
        "executive_snapshot_reviewed",
        details={"snapshot_id": snapshot_id, "action": action,
                 "from_status": snapshot["review_status"],
                 "to_status": updated["review_status"],
                 "revoked_deliveries": revoked_deliveries}, owner_id=owner_id,
    )
    updated["review_events"] = workspace_store.list_executive_review_events(snapshot_id, owner_id)
    return updated


@app.post("/api/connected/executive-snapshots/{snapshot_id}/release")
async def release_connected_executive_snapshot(snapshot_id: str):
    owner_id = current_owner()
    snapshot = workspace_store.get_executive_snapshot(snapshot_id, owner_id)
    if not snapshot:
        raise HTTPException(404, "Executive snapshot not found.")
    if snapshot["review_status"] != "approved":
        raise HTTPException(409, "Only an approved executive snapshot can be released.")
    if not snapshot["origin_schedule_id"]:
        raise HTTPException(400, "This snapshot is not associated with a recurring management pack.")
    schedule = workspace_store.get_executive_schedule(snapshot["origin_schedule_id"], owner_id)
    if not schedule:
        raise HTTPException(404, "The originating executive schedule no longer exists.")
    try:
        delivery, token = await asyncio.to_thread(
            create_executive_delivery_snapshot, schedule, snapshot, snapshot["payload"], owner_id,
        )
        if schedule["recipient"]:
            settings = SMTPSettings.from_env()
            if settings is None:
                raise ValueError("Email delivery is not configured.")
            secure_url = f"{schedule['public_base_url']}/shared/executive/{token}"
            await asyncio.to_thread(
                send_report_email, settings, schedule["recipient"], schedule["name"], secure_url,
                schedule["expires_in_days"], schedule["max_downloads"],
            )
    except Exception as exc:
        if "delivery" in locals():
            workspace_store.revoke_executive_delivery(delivery["id"], owner_id)
        raise HTTPException(502, "Approved pack release failed. Check delivery configuration.") from exc
    workspace_store.mark_executive_schedule_released(schedule["id"], owner_id, delivery["id"])
    workspace_store.record_event(
        "executive_snapshot_released",
        details={"snapshot_id": snapshot_id, "schedule_id": schedule["id"],
                 "delivery_id": delivery["id"], "emailed": bool(schedule["recipient"])},
        owner_id=owner_id,
    )
    return {
        "released": True, "delivery": public_executive_delivery(delivery),
        "url_path": f"/shared/executive/{token}",
    }


@app.delete("/api/connected/executive-snapshots/{snapshot_id}")
async def delete_connected_executive_snapshot(snapshot_id: str):
    snapshot = workspace_store.delete_executive_snapshot(snapshot_id, current_owner())
    if not snapshot:
        raise HTTPException(404, "Executive snapshot not found.")
    workspace_store.record_event(
        "connected_executive_snapshot_deleted",
        details={"snapshot_id": snapshot_id, "name": snapshot["name"]},
        owner_id=current_owner(),
    )
    return {"deleted": True, "snapshot_id": snapshot_id}


@app.post("/api/connected/executive-comparison")
async def compare_connected_executive_snapshot(
    baseline_snapshot_id: str = Form(...), comparison_snapshot_id: str | None = Form(None),
):
    baseline = workspace_store.get_executive_snapshot(baseline_snapshot_id, current_owner())
    if not baseline:
        raise HTTPException(404, "Baseline executive snapshot not found.")
    if comparison_snapshot_id:
        comparison_snapshot = workspace_store.get_executive_snapshot(
            comparison_snapshot_id, current_owner(),
        )
        if not comparison_snapshot:
            raise HTTPException(404, "Comparison executive snapshot not found.")
        comparison_payload = comparison_snapshot["payload"]
        comparison_meta = {
            "id": comparison_snapshot["id"], "name": comparison_snapshot["name"],
            "created_at": comparison_snapshot["created_at"],
        }
    else:
        comparison_payload = _build_current_connected_synthesis()
        comparison_meta = {"id": None, "name": "Current connected view", "created_at": time.time()}
    return {
        "baseline": {"id": baseline["id"], "name": baseline["name"], "created_at": baseline["created_at"]},
        "comparison": comparison_meta,
        "result": compare_connected_executive_syntheses(baseline["payload"], comparison_payload),
    }


@app.post("/api/connected/executive-synthesis/pdf")
async def export_connected_executive_synthesis_pdf(snapshot_id: str | None = Form(None)):
    if snapshot_id:
        snapshot = workspace_store.get_executive_snapshot(snapshot_id, current_owner())
        if not snapshot:
            raise HTTPException(404, "Executive snapshot not found.")
        payload = snapshot["payload"]
        display_name = snapshot["name"]
        review_status = snapshot["review_status"]
        reviewed_by = snapshot["reviewed_by"]
        review_note = snapshot["review_note"]
    else:
        payload = _build_current_connected_synthesis()
        display_name = "Current connected view"
        review_status = "live"
        reviewed_by = ""
        review_note = ""
    pdf = build_executive_synthesis_pdf(
        payload, snapshot_name=display_name, review_status=review_status,
        reviewed_by=reviewed_by, review_note=review_note,
    )
    safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "-", display_name).strip("-").lower() or "executive-synthesis"
    workspace_store.record_event(
        "connected_executive_pdf_exported",
        details={"snapshot_id": snapshot_id, "name": display_name}, owner_id=current_owner(),
    )
    return StreamingResponse(
        io.BytesIO(pdf), media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.pdf"'},
    )


@app.post("/api/connected/executive-schedules")
async def save_connected_executive_schedule(
    request: Request, name: str = Form(...), cadence: str = Form(...),
    time_of_day: str = Form(...), timezone: str = Form(...), weekday: str = Form(""),
    day_of_month: str = Form(""), enabled: bool = Form(True), recipient: str = Form(""),
    expires_in_days: int = Form(7), max_downloads: int = Form(10),
    schedule_id: str = Form(""), approval_required: bool = Form(True),
):
    owner_id = current_owner()
    try:
        normalized_name = normalize_saved_report_name(name)
        config = validate_schedule(
            cadence, time_of_day, timezone,
            int(weekday) if weekday != "" else None,
            int(day_of_month) if day_of_month != "" else None,
        )
        if not 1 <= expires_in_days <= 30:
            raise ValueError("Secure links must expire in 1-30 days.")
        if not 1 <= max_downloads <= 100:
            raise ValueError("Download limits must be between 1 and 100.")
        normalized_recipient = validate_email_address(recipient) if recipient.strip() else ""
        public_base_url = ""
        if normalized_recipient:
            settings = SMTPSettings.from_env()
            if settings is None:
                raise HTTPException(503, "Email delivery is not configured. Add SMTP settings first.")
            public_base_url = settings.public_base_url or str(request.base_url).rstrip("/")
            validate_public_base_url(public_base_url)
        following = next_run_at(config, time.time()) if enabled else None
    except HTTPException:
        raise
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    if schedule_id and not workspace_store.get_executive_schedule(schedule_id, owner_id):
        raise HTTPException(404, "Executive schedule not found.")
    try:
        schedule = workspace_store.upsert_executive_schedule(
            schedule_id or uuid.uuid4().hex, owner_id, normalized_name, config, enabled,
            following, normalized_recipient, public_base_url, expires_in_days, max_downloads,
            approval_required,
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "An executive schedule with this name already exists.") from exc
    workspace_store.record_event(
        "executive_schedule_saved",
        details={"schedule_id": schedule["id"], "name": schedule["name"],
                 "cadence": schedule["cadence"], "enabled": schedule["enabled"],
                 "email_delivery": bool(schedule["recipient"])}, owner_id=owner_id,
    )
    return schedule


@app.get("/api/connected/executive-schedules")
async def list_connected_executive_schedules():
    return {"schedules": workspace_store.list_executive_schedules(current_owner())}


@app.post("/api/connected/executive-schedules/toggle")
async def toggle_connected_executive_schedule(
    schedule_id: str = Form(...), enabled: bool = Form(...),
):
    owner_id = current_owner()
    schedule = workspace_store.get_executive_schedule(schedule_id, owner_id)
    if not schedule:
        raise HTTPException(404, "Executive schedule not found.")
    following = next_run_at(schedule, time.time()) if enabled else None
    return workspace_store.set_executive_schedule_enabled(
        schedule_id, owner_id, enabled, following,
    )


@app.post("/api/connected/executive-schedules/run")
async def run_connected_executive_schedule(schedule_id: str = Form(...)):
    schedule = workspace_store.get_executive_schedule(schedule_id, current_owner())
    if not schedule:
        raise HTTPException(404, "Executive schedule not found.")
    payload, updated, token = await asyncio.to_thread(run_executive_schedule, schedule, True)
    if not payload or updated["last_status"] == "failed":
        raise HTTPException(400, updated["last_error"] or "Executive schedule failed.")
    return {
        "schedule": updated, "synthesis": payload,
        "url_path": f"/shared/executive/{token}" if token else None,
    }


@app.delete("/api/connected/executive-schedules/{schedule_id}")
async def delete_connected_executive_schedule(schedule_id: str):
    schedule = workspace_store.delete_executive_schedule(schedule_id, current_owner())
    if not schedule:
        raise HTTPException(404, "Executive schedule not found.")
    workspace_store.record_event(
        "executive_schedule_deleted",
        details={"schedule_id": schedule_id, "name": schedule["name"]},
        owner_id=current_owner(),
    )
    return {"deleted": True, "schedule_id": schedule_id}


@app.get("/shared/executive/{token}")
async def download_shared_executive_synthesis(token: str):
    if not 20 <= len(token) <= 200:
        raise HTTPException(404, "This secure report link is invalid or no longer available.")
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    delivery = workspace_store.consume_executive_delivery(token_hash, time.time())
    if not delivery:
        raise HTTPException(404, "This secure report link is invalid or no longer available.")
    artifact = Path(delivery["artifact_path"])
    if not artifact.exists():
        raise HTTPException(410, "This report snapshot is no longer stored.")
    workspace_store.record_event(
        "executive_delivery_downloaded",
        details={"delivery_id": delivery["id"], "snapshot_id": delivery["snapshot_id"],
                 "download_count": delivery["download_count"]}, owner_id=delivery["owner_id"],
    )
    return FileResponse(
        artifact, media_type="application/pdf", filename=delivery["filename"],
        headers={"Cache-Control": "no-store, private", "X-Robots-Tag": "noindex, nofollow"},
    )


PORTAL_SLUG_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,48}[a-z0-9])$")
PORTAL_COLOR_PATTERN = re.compile(r"^#[0-9a-fA-F]{6}$")
PORTAL_DOMAIN_PATTERN = re.compile(
    r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)
MAX_PORTAL_LOGO_BYTES = 1024 * 1024


def normalize_portal_slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    if len(slug) < 3 or len(slug) > 50 or not PORTAL_SLUG_PATTERN.fullmatch(slug):
        raise ValueError("Portal slugs must contain 3–50 lowercase letters, numbers, or internal hyphens.")
    return slug


def normalize_portal_domain(value: str) -> str | None:
    domain = value.strip().lower().rstrip(".")
    if not domain:
        return None
    if "://" in domain or "/" in domain or not PORTAL_DOMAIN_PATTERN.fullmatch(domain):
        raise ValueError("Custom domains must be a hostname such as insights.example.com.")
    return domain


def normalize_portal_origins(raw: str) -> list[str]:
    if not raw.strip():
        return []
    try:
        values = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("Allowed embed origins must be a JSON list.") from exc
    if not isinstance(values, list) or len(values) > 10:
        raise ValueError("Choose no more than 10 allowed embed origins.")
    output = []
    for value in values:
        if not isinstance(value, str):
            raise ValueError("Each allowed embed origin must be a URL origin.")
        parsed = urlparse(value.strip())
        local = parsed.hostname in {"localhost", "127.0.0.1"}
        if parsed.scheme not in ({"http", "https"} if local else {"https"}) or not parsed.hostname or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise ValueError("Embed origins must be HTTPS origins without paths; localhost may use HTTP.")
        origin = f"{parsed.scheme}://{parsed.netloc.lower()}"
        if origin not in output:
            output.append(origin)
    return output


def white_label_portal_payload(portal_id: str, owner_id: str) -> dict[str, Any] | None:
    portal = workspace_store.get_white_label_portal(portal_id, owner_id)
    if not portal:
        return None
    portal["publications"] = workspace_store.list_portal_publications(portal_id, owner_id)
    portal["access_links"] = workspace_store.list_portal_access_links(portal_id, owner_id)
    portal["available_dashboards"] = workspace_store.list_management_dashboards(owner_id)
    portal["available_snapshots"] = [
        item for item in workspace_store.list_executive_snapshots(owner_id)
        if item["review_status"] == "approved"
    ]
    portal["public_path"] = f"/portal/{portal['slug']}" if portal["access_mode"] == "public" else None
    portal["custom_domain_ready"] = bool(portal["custom_domain"] and portal["status"] == "published")
    return portal


def _portal_metric(value: Any, format_name: str = "") -> str:
    if value is None:
        return "—"
    if not isinstance(value, (int, float)):
        return str(value)[:100]
    if format_name == "currency":
        return f"${value:,.0f}"
    if format_name == "percent":
        return f"{value:,.1f}%"
    if format_name == "ratio":
        return f"{value:,.2f}×"
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"


def portal_publications_payload(portal: dict[str, Any]) -> list[dict[str, Any]]:
    result = []
    for publication in workspace_store.list_portal_publications(portal["id"]):
        if publication["resource_type"] == "dashboard":
            dashboard = management_dashboard_payload(publication["resource_id"], portal["owner_id"])
            if not dashboard:
                continue
            items = []
            for item in dashboard["items"]:
                snapshot = item.get("snapshot") or {}
                items.append({
                    "title": snapshot.get("title") or item["saved_report_name"],
                    "subtitle": snapshot.get("subtitle", ""), "mode": item["mode"],
                    "cards": [
                        {"label": card.get("label", "Metric"), "value": card.get("value"),
                         "format": card.get("format", "")}
                        for card in snapshot.get("cards", [])[:6]
                    ],
                    "alerts": [
                        {"label": alert.get("label", "Alert"), "value": alert.get("value")}
                        for alert in snapshot.get("alerts", [])[:5]
                    ],
                })
            result.append({"type": "dashboard", "title": publication["title"], "items": items})
        elif publication["resource_type"] == "executive_snapshot":
            snapshot = workspace_store.get_executive_snapshot(publication["resource_id"], portal["owner_id"])
            if not snapshot or snapshot["review_status"] != "approved":
                continue
            payload = snapshot["payload"]
            constraint = payload.get("constraint", {})
            result.append({
                "type": "executive_snapshot", "title": publication["title"],
                "summary": payload.get("summary", ""),
                "constraint": {
                    "primary": constraint.get("primary", "Not determined"),
                    "title": constraint.get("title", "Primary constraint"),
                    "rationale": constraint.get("rationale", ""),
                    "classification": constraint.get("classification", ""),
                },
                "cards": [
                    {"label": card.get("label", "Metric"), "value": card.get("value"),
                     "format": card.get("format", "")}
                    for card in payload.get("cards", [])[:8]
                ],
                "findings": [
                    {"severity": finding.get("severity", "info"),
                     "title": finding.get("title", "Finding"),
                     "evidence": finding.get("evidence", ""),
                     "action": finding.get("recommended_action", "")}
                    for finding in payload.get("findings", [])[:8]
                ],
            })
    return result


def _portal_action_html(item: dict[str, Any], escape) -> str:
    action = item.get("action")
    return f"<small>Next action · {escape(action)}</small>" if action else ""


def render_white_label_portal(portal: dict[str, Any], embedded: bool = False) -> HTMLResponse:
    publications = portal_publications_payload(portal)
    escape = lambda value: html.escape(str(value or ""), quote=True)
    logo = (
        f'<img src="/portal/{escape(portal["slug"])}/logo" alt="{escape(portal["brand_name"])} logo">'
        if portal.get("logo_path") and Path(portal["logo_path"]).exists()
        else f'<span>{escape("".join(word[0] for word in portal["brand_name"].split()[:2]).upper() or "A")}</span>'
    )
    sections = []
    for publication in publications:
        if publication["type"] == "dashboard":
            cards = []
            for item in publication["items"]:
                metrics = "".join(
                    f'<div class="metric"><small>{escape(card["label"])}</small><strong>{escape(_portal_metric(card["value"], card["format"]))}</strong></div>'
                    for card in item["cards"]
                )
                alerts = "".join(
                    f'<li>{escape(alert["label"])} · {escape(alert["value"])}</li>' for alert in item["alerts"]
                )
                alerts_html = f"<ul>{alerts}</ul>" if alerts else ""
                cards.append(f'<article class="report"><div class="report-head"><div><span>{escape(item["mode"])}</span><h3>{escape(item["title"])}</h3></div></div><p>{escape(item["subtitle"])}</p><div class="metrics">{metrics}</div>{alerts_html}</article>')
            sections.append(f'<section><div class="section-head"><h2>{escape(publication["title"])}</h2><span>Management dashboard</span></div><div class="report-grid">{"".join(cards) or "<p>No refreshed views are available yet.</p>"}</div></section>')
        else:
            constraint = publication["constraint"]
            metrics = "".join(
                f'<div class="metric"><small>{escape(card["label"])}</small><strong>{escape(_portal_metric(card["value"], card["format"]))}</strong></div>'
                for card in publication["cards"]
            )
            findings = "".join(
                f'<article class="finding {escape(item["severity"])}"><span>{escape(item["severity"])}</span><div><h3>{escape(item["title"])}</h3><p>{escape(item["evidence"])}</p>{_portal_action_html(item, escape)}</div></article>'
                for item in publication["findings"]
            )
            sections.append(f'<section><div class="section-head"><h2>{escape(publication["title"])}</h2><span>Approved management pack</span></div><div class="constraint"><small>Primary constraint · {escape(constraint["primary"])}</small><h3>{escape(constraint["title"])}</h3><p>{escape(constraint["rationale"])}</p></div><div class="metrics wide">{metrics}</div><div class="findings">{findings}</div></section>')
    support = f'<a href="mailto:{escape(portal["support_email"])}">Contact support</a>' if portal["support_email"] else ""
    main_html = "".join(sections) if sections else (
        '<section class="report"><h2>No reports published yet</h2>'
        '<p>This portal is ready. Published insights will appear here.</p></section>'
    )
    body = f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow"><title>{escape(portal["brand_name"])} insights</title><style>
*{{box-sizing:border-box}}:root{{--primary:{portal["primary_color"]};--accent:{portal["accent_color"]};--paper:#fbf8f2;--ink:#172322;--muted:#687472;--line:#e2dbcf}}body{{margin:0;background:var(--paper);color:var(--ink);font:15px system-ui,-apple-system,sans-serif}}header{{background:var(--primary);color:white;padding:28px max(22px,calc((100% - 1120px)/2))}}body.embedded header{{padding-top:16px;padding-bottom:16px}}.brand{{display:flex;gap:14px;align-items:center}}.logo{{display:grid;place-items:center;width:48px;height:48px;border:1px solid #ffffff55;border-radius:12px;background:#ffffff12;font:700 18px Georgia}}body.embedded .logo{{width:38px;height:38px}}.logo img{{max-width:38px;max-height:38px}}h1,h2,h3,p{{margin-top:0}}h1{{margin-bottom:4px;font:700 30px Georgia}}body.embedded h1{{font-size:23px}}header p{{margin:0;color:#ffffffb8}}main{{max-width:1120px;margin:auto;padding:34px 22px 70px}}body.embedded main{{padding-top:22px;padding-bottom:30px}}section{{margin-bottom:24px}}.section-head{{display:flex;justify-content:space-between;gap:12px;align-items:end;margin-bottom:12px}}.section-head h2{{font:700 27px Georgia;margin:0}}.section-head span{{color:var(--muted);font-size:12px}}.report-grid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}}.report,.constraint{{background:white;border:1px solid var(--line);border-radius:14px;padding:18px;box-shadow:0 8px 30px #263c3410}}.report-head span,.constraint small{{color:var(--accent);font-size:10px;text-transform:uppercase;font-weight:700;letter-spacing:.7px}}.report h3,.constraint h3{{margin:4px 0 8px;font:700 20px Georgia}}.report p,.constraint p{{color:var(--muted)}}.metrics{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:7px}}.metrics.wide{{grid-template-columns:repeat(4,minmax(0,1fr));margin:12px 0}}.metric{{min-width:0;border-radius:9px;background:#f3eee5;padding:11px}}.metric small,.metric strong{{display:block;overflow:hidden;text-overflow:ellipsis}}.metric small{{color:var(--muted);text-transform:uppercase;font-size:9px}}.metric strong{{margin-top:5px;color:var(--primary);font:700 20px Georgia}}ul{{padding-left:18px;color:var(--muted)}}.findings{{display:grid;gap:8px}}.finding{{display:grid;grid-template-columns:64px 1fr;gap:12px;padding:14px;border:1px solid var(--line);border-left:4px solid var(--accent);border-radius:10px;background:white}}.finding>span{{text-transform:uppercase;font-size:9px;font-weight:700;color:var(--accent)}}.finding h3{{margin-bottom:5px}}.finding p{{color:var(--muted);margin-bottom:5px}}.finding small{{color:var(--primary);font-weight:600}}footer{{max-width:1120px;margin:auto;padding:20px 22px;border-top:1px solid var(--line);display:flex;justify-content:space-between;color:var(--muted);font-size:12px}}body.embedded footer{{padding-top:12px;padding-bottom:12px}}footer a{{color:var(--primary)}}@media(max-width:720px){{.report-grid,.metrics.wide{{grid-template-columns:1fr}}.section-head,footer{{align-items:start;flex-direction:column}}.finding{{grid-template-columns:1fr}}}}
</style></head><body class="{'embedded' if embedded else ''}"><header><div class="brand"><div class="logo">{logo}</div><div><h1>{escape(portal["brand_name"])}</h1><p>{escape(portal["tagline"])}</p></div></div></header><main>{main_html}</main><footer><span>{escape(portal["brand_name"])} · secure insights portal</span>{support}</footer></body></html>'''
    response = HTMLResponse(body)
    frame_ancestors = " ".join(portal.get("allowed_origins", [])) if embedded else "'none'"
    response.headers.update({
        "Cache-Control": "private, no-store, max-age=0", "Pragma": "no-cache",
        "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": f"default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors {frame_ancestors}",
    })
    if embedded:
        response.headers["X-ReadMyData-Allow-Embedding"] = "1"
    else:
        response.headers["X-Frame-Options"] = "DENY"
    return response


@app.get("/api/portals")
async def list_white_label_portals():
    return {"portals": workspace_store.list_white_label_portals(current_owner())}


@app.post("/api/portals")
async def create_white_label_portal(
    name: str = Form(...), slug: str = Form(...), brand_name: str = Form(...),
    tagline: str = Form(""),
):
    owner_id = current_owner()
    clean_name, clean_brand = " ".join(name.split()), " ".join(brand_name.split())
    clean_tagline = " ".join(tagline.split())
    if not 2 <= len(clean_name) <= 80 or not 2 <= len(clean_brand) <= 80 or len(clean_tagline) > 160:
        raise HTTPException(400, "Portal and brand names must be 2–80 characters; taglines may use 160.")
    try:
        clean_slug = normalize_portal_slug(slug)
        portal = workspace_store.create_white_label_portal(
            uuid.uuid4().hex, owner_id, clean_name, clean_slug, clean_brand, clean_tagline,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "That portal slug is already in use.") from exc
    workspace_store.record_event("white_label_portal_created", details={"portal_id": portal["id"], "slug": clean_slug}, owner_id=owner_id)
    return white_label_portal_payload(portal["id"], owner_id)


@app.get("/api/portals/{portal_id}")
async def get_white_label_portal(portal_id: str):
    payload = white_label_portal_payload(portal_id, current_owner())
    if not payload:
        raise HTTPException(404, "Portal not found.")
    return payload


@app.post("/api/portals/{portal_id}")
async def update_white_label_portal(
    portal_id: str, name: str = Form(...), slug: str = Form(...),
    brand_name: str = Form(...), tagline: str = Form(""),
    primary_color: str = Form("#173f3d"), accent_color: str = Form("#c85a35"),
    support_email: str = Form(""), custom_domain: str = Form(""),
    access_mode: str = Form("private"), status: str = Form("draft"),
    allowed_origins_json: str = Form("[]"),
):
    owner_id = current_owner()
    existing = workspace_store.get_white_label_portal(portal_id, owner_id)
    if not existing:
        raise HTTPException(404, "Portal not found.")
    clean_name, clean_brand = " ".join(name.split()), " ".join(brand_name.split())
    clean_tagline, clean_email = " ".join(tagline.split()), support_email.strip().lower()
    if not 2 <= len(clean_name) <= 80 or not 2 <= len(clean_brand) <= 80 or len(clean_tagline) > 160:
        raise HTTPException(400, "Portal and brand names must be 2–80 characters; taglines may use 160.")
    if not PORTAL_COLOR_PATTERN.fullmatch(primary_color) or not PORTAL_COLOR_PATTERN.fullmatch(accent_color):
        raise HTTPException(400, "Brand colors must use six-digit hexadecimal values.")
    if access_mode not in {"private", "public"} or status not in {"draft", "published"}:
        raise HTTPException(400, "Unknown portal access mode or publishing status.")
    if clean_email:
        try:
            clean_email = validate_email_address(clean_email)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    if status == "published" and not workspace_store.list_portal_publications(portal_id, owner_id):
        raise HTTPException(409, "Publish at least one dashboard or approved management pack first.")
    try:
        values = {
            "name": clean_name, "slug": normalize_portal_slug(slug), "brand_name": clean_brand,
            "tagline": clean_tagline, "primary_color": primary_color.lower(),
            "accent_color": accent_color.lower(), "support_email": clean_email,
            "custom_domain": normalize_portal_domain(custom_domain),
            "access_mode": access_mode, "status": status,
            "allowed_origins_json": json.dumps(normalize_portal_origins(allowed_origins_json)),
        }
        updated = workspace_store.update_white_label_portal(portal_id, owner_id, values)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "That slug or custom domain is already assigned to another portal.") from exc
    workspace_store.record_event("white_label_portal_updated", details={"portal_id": portal_id, "status": status, "access_mode": access_mode}, owner_id=owner_id)
    return white_label_portal_payload(updated["id"], owner_id)


@app.delete("/api/portals/{portal_id}")
async def delete_white_label_portal(portal_id: str):
    owner_id = current_owner()
    deleted = workspace_store.delete_white_label_portal(portal_id, owner_id)
    if not deleted:
        raise HTTPException(404, "Portal not found.")
    workspace_store.record_event("white_label_portal_deleted", details={"portal_id": portal_id}, owner_id=owner_id)
    return {"deleted": True, "id": portal_id}


@app.post("/api/portals/{portal_id}/logo")
async def upload_white_label_portal_logo(portal_id: str, file: UploadFile = File(...)):
    owner_id = current_owner()
    portal = workspace_store.get_white_label_portal(portal_id, owner_id)
    if not portal:
        raise HTTPException(404, "Portal not found.")
    content = await file.read(MAX_PORTAL_LOGO_BYTES + 1)
    if not content or len(content) > MAX_PORTAL_LOGO_BYTES:
        raise HTTPException(400, "Portal logos must be PNG, JPEG, or WebP files no larger than 1 MB.")
    try:
        with Image.open(io.BytesIO(content)) as source:
            source.verify()
        with Image.open(io.BytesIO(content)) as source:
            if source.format not in {"PNG", "JPEG", "WEBP"} or source.width > 4096 or source.height > 4096 or source.width * source.height > 4_000_000:
                raise ValueError("Unsupported logo dimensions or format.")
            image = source.convert("RGBA")
            image.thumbnail((512, 512))
            asset_dir = data_dir / "portal-assets"
            asset_dir.mkdir(parents=True, exist_ok=True)
            path = asset_dir / f"{portal_id}.png"
            temporary = path.with_suffix(".tmp")
            image.save(temporary, format="PNG", optimize=True)
            temporary.chmod(0o600)
            temporary.replace(path)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(400, "The logo is not a valid PNG, JPEG, or WebP image.") from exc
    workspace_store.update_white_label_portal(portal_id, owner_id, {"logo_path": str(path)})
    workspace_store.record_event("white_label_logo_updated", details={"portal_id": portal_id}, owner_id=owner_id)
    return white_label_portal_payload(portal_id, owner_id)


@app.get("/api/portals/{portal_id}/logo")
async def get_private_white_label_portal_logo(portal_id: str):
    portal = workspace_store.get_white_label_portal(portal_id, current_owner())
    if not portal or not portal["logo_path"] or not Path(portal["logo_path"]).exists():
        raise HTTPException(404, "Portal logo not found.")
    return FileResponse(portal["logo_path"], media_type="image/png", headers={"Cache-Control": "private, no-store"})


@app.post("/api/portals/{portal_id}/publications")
async def create_portal_publication(
    portal_id: str, resource_type: str = Form(...), resource_id: str = Form(...),
    title: str = Form(""),
):
    owner_id = current_owner()
    portal = workspace_store.get_white_label_portal(portal_id, owner_id)
    if not portal:
        raise HTTPException(404, "Portal not found.")
    if resource_type == "dashboard":
        resource = workspace_store.get_management_dashboard(resource_id, owner_id)
    elif resource_type == "executive_snapshot":
        resource = workspace_store.get_executive_snapshot(resource_id, owner_id)
        if resource and resource["review_status"] != "approved":
            raise HTTPException(409, "Only approved management packs can be published.")
    else:
        raise HTTPException(400, "Portals support management dashboards and approved management packs.")
    if not resource:
        raise HTTPException(404, "The selected publication resource was not found.")
    clean_title = " ".join(title.split()) or resource["name"]
    if len(clean_title) > 100:
        raise HTTPException(400, "Publication titles cannot exceed 100 characters.")
    try:
        publication = workspace_store.create_portal_publication(
            uuid.uuid4().hex, portal_id, owner_id, resource_type, resource_id, clean_title,
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "That resource is already published in this portal.") from exc
    workspace_store.record_event("portal_resource_published", details={"portal_id": portal_id, "resource_type": resource_type}, owner_id=owner_id)
    return {"publication": publication, "portal": white_label_portal_payload(portal_id, owner_id)}


@app.delete("/api/portals/{portal_id}/publications/{publication_id}")
async def delete_portal_publication(portal_id: str, publication_id: str):
    owner_id = current_owner()
    publication = workspace_store.get_portal_publication(publication_id, owner_id)
    if not publication or publication["portal_id"] != portal_id:
        raise HTTPException(404, "Portal publication not found.")
    workspace_store.delete_portal_publication(publication_id, owner_id)
    workspace_store.record_event("portal_resource_unpublished", details={"portal_id": portal_id, "resource_type": publication["resource_type"]}, owner_id=owner_id)
    return {"deleted": True, "id": publication_id}


@app.post("/api/portals/{portal_id}/access-links")
async def create_portal_access_link(
    portal_id: str, label: str = Form(""), expires_in_days: int = Form(30),
    max_views: int = Form(100),
):
    owner_id = current_owner()
    portal = workspace_store.get_white_label_portal(portal_id, owner_id)
    if not portal:
        raise HTTPException(404, "Portal not found.")
    if portal["status"] != "published" or portal["access_mode"] != "private":
        raise HTTPException(409, "Secure access links require a published private portal.")
    if not 1 <= expires_in_days <= 365 or not 1 <= max_views <= 10_000:
        raise HTTPException(400, "Portal links may last 1–365 days and allow 1–10,000 views.")
    clean_label = " ".join(label.split())[:80]
    token = secrets.token_urlsafe(32)
    link = workspace_store.create_portal_access_link(
        uuid.uuid4().hex, portal_id, owner_id, hashlib.sha256(token.encode()).hexdigest(),
        clean_label, time.time() + expires_in_days * 86400, max_views,
    )
    workspace_store.record_event("portal_access_link_created", details={"portal_id": portal_id, "expires_in_days": expires_in_days, "max_views": max_views}, owner_id=owner_id)
    return {
        "link": link, "url_path": f"/portal/{portal['slug']}/access/{token}",
        "embed_url_path": (
            f"/embed/{portal['slug']}/access/{token}" if portal["allowed_origins"] else None
        ),
    }


@app.post("/api/portals/{portal_id}/access-links/{link_id}/revoke")
async def revoke_portal_access_link(portal_id: str, link_id: str):
    owner_id = current_owner()
    link = workspace_store.get_portal_access_link(link_id, owner_id)
    if not link or link["portal_id"] != portal_id:
        raise HTTPException(404, "Portal access link not found.")
    updated = workspace_store.revoke_portal_access_link(link_id, owner_id)
    workspace_store.record_event("portal_access_link_revoked", details={"portal_id": portal_id, "link_id": link_id}, owner_id=owner_id)
    return updated


@app.get("/api/portals/{portal_id}/embed")
async def get_portal_embed_configuration(portal_id: str):
    portal = workspace_store.get_white_label_portal(portal_id, current_owner())
    if not portal:
        raise HTTPException(404, "Portal not found.")
    if portal["status"] != "published":
        raise HTTPException(409, "Publish the portal before embedding it.")
    if not portal["allowed_origins"]:
        raise HTTPException(409, "Add at least one allowed embed origin first.")
    public_path = f"/embed/{portal['slug']}" if portal["access_mode"] == "public" else None
    return {
        "access_mode": portal["access_mode"], "allowed_origins": portal["allowed_origins"],
        "url_path": public_path,
        "iframe_html": (
            f'<iframe src="{public_path}" title="{html.escape(portal["brand_name"], quote=True)} insights" '
            'width="100%" height="720" loading="lazy" style="border:0;border-radius:12px"></iframe>'
            if public_path else None
        ),
        "message": (
            "Create a secure access link to receive its one-time private embed URL."
            if portal["access_mode"] == "private" else "Public embed code is ready."
        ),
    }


def validate_portal_embed_request(portal: dict[str, Any], request: Request) -> None:
    allowed = set(portal.get("allowed_origins", []))
    if not allowed:
        raise HTTPException(404, "Embedded portal not found.")
    supplied = request.headers.get("origin", "").strip()
    referer = request.headers.get("referer", "").strip()
    candidate = supplied or referer
    if candidate:
        parsed = urlparse(candidate)
        origin = f"{parsed.scheme}://{parsed.netloc.lower()}" if parsed.scheme and parsed.netloc else ""
        if origin not in allowed:
            raise HTTPException(403, "This site is not allowed to embed the portal.")


@app.get("/embed/{slug}")
async def public_embedded_portal(slug: str, request: Request):
    portal = workspace_store.get_white_label_portal_by_slug(slug)
    if not portal or portal["status"] != "published" or portal["access_mode"] != "public":
        raise HTTPException(404, "Embedded portal not found.")
    validate_portal_embed_request(portal, request)
    workspace_store.record_event(
        "portal_embedded", details={"portal_id": portal["id"], "access_mode": "public"},
        owner_id=portal["owner_id"],
    )
    return render_white_label_portal(portal, embedded=True)


@app.get("/embed/{slug}/access/{token}")
async def private_embedded_portal(slug: str, token: str, request: Request):
    portal = workspace_store.get_white_label_portal_by_slug(slug)
    if not portal or portal["status"] != "published" or portal["access_mode"] != "private" or len(token) > 200:
        raise HTTPException(404, "Embedded portal not found.")
    validate_portal_embed_request(portal, request)
    resolved = workspace_store.resolve_portal_access(slug, hashlib.sha256(token.encode()).hexdigest())
    if not resolved:
        raise HTTPException(404, "Embedded portal not found.")
    workspace_store.record_event(
        "portal_embedded", details={"portal_id": portal["id"], "link_id": resolved["link"]["id"]},
        owner_id=portal["owner_id"],
    )
    return render_white_label_portal(portal, embedded=True)


@app.get("/portal/{slug}")
async def public_white_label_portal(slug: str):
    portal = workspace_store.get_white_label_portal_by_slug(slug)
    if not portal or portal["status"] != "published" or portal["access_mode"] != "public":
        raise HTTPException(404, "Portal not found.")
    return render_white_label_portal(portal)


@app.get("/portal/{slug}/access/{token}")
async def private_white_label_portal(slug: str, token: str):
    if len(token) > 200:
        raise HTTPException(404, "Portal not found.")
    resolved = workspace_store.resolve_portal_access(slug, hashlib.sha256(token.encode()).hexdigest())
    if not resolved or resolved["portal"]["access_mode"] != "private":
        raise HTTPException(404, "Portal not found.")
    workspace_store.record_event(
        "portal_viewed", details={"portal_id": resolved["portal"]["id"], "link_id": resolved["link"]["id"]},
        owner_id=resolved["portal"]["owner_id"],
    )
    return render_white_label_portal(resolved["portal"])


@app.get("/portal/{slug}/logo")
async def public_white_label_portal_logo(slug: str):
    portal = workspace_store.get_white_label_portal_by_slug(slug)
    if not portal or portal["status"] != "published" or not portal["logo_path"] or not Path(portal["logo_path"]).exists():
        raise HTTPException(404, "Portal logo not found.")
    return FileResponse(portal["logo_path"], media_type="image/png", headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"})


INDUSTRY_TEMPLATES = {
    "tour-operator": {"name": "Tour operator bookings", "mode": "Travel", "filename": "tour-operator-template.xlsx"},
    "hotel-operations": {"name": "Hotel capacity operations", "mode": "Capacity", "filename": "hotel-operations-template.xlsx"},
    "dmc-suppliers": {"name": "DMC supplier control", "mode": "Suppliers", "filename": "dmc-supplier-template.xlsx"},
    "corporate-travel": {"name": "Corporate travel CRM", "mode": "CRM", "filename": "corporate-travel-crm-template.xlsx"},
}


def _clean_distribution_text(value: str, label: str, maximum: int = 160) -> str:
    cleaned = " ".join(value.split())
    if not cleaned or len(cleaned) > maximum:
        raise HTTPException(400, f"{label} is required and may use up to {maximum} characters.")
    return cleaned


def _optional_number(value: str, label: str, minimum: float = 0, maximum: float = 1_000_000) -> float | None:
    if not value.strip():
        return None
    try:
        number = float(value)
    except ValueError as exc:
        raise HTTPException(400, f"{label} must be numeric.") from exc
    if not minimum <= number <= maximum:
        raise HTTPException(400, f"{label} must be between {minimum:g} and {maximum:g}.")
    return number


@app.get("/api/distribution-intelligence")
async def distribution_intelligence_library():
    owner_id = current_owner()
    return {
        "benchmarks": workspace_store.list_distribution_intelligence_records(owner_id, "benchmark"),
        "enrichments": workspace_store.list_distribution_intelligence_records(owner_id, "enrichment"),
        "competitors": workspace_store.list_distribution_intelligence_records(owner_id, "competitor"),
        "industry_templates": [{"slug": slug, **item} for slug, item in INDUSTRY_TEMPLATES.items()],
    }


@app.post("/api/travel-benchmarks")
async def create_travel_benchmark(
    name: str = Form(...), market: str = Form(""), segment: str = Form(""),
    period_label: str = Form(""), source_label: str = Form("Agency planning assumption"),
    profit_margin_percent: str = Form(""), cancellation_rate_percent: str = Form(""),
    conversion_rate_percent: str = Form(""), profit_per_passenger: str = Form(""),
    top_customer_share_percent: str = Form(""),
):
    owner_id = current_owner()
    payload = {
        "market": " ".join(market.split())[:80], "segment": " ".join(segment.split())[:80],
        "period_label": " ".join(period_label.split())[:40],
        "source_label": _clean_distribution_text(source_label, "Benchmark source", 160),
        "metrics": {
            "profit_margin": _optional_number(profit_margin_percent, "Profit margin", 0, 100),
            "cancellation_rate": _optional_number(cancellation_rate_percent, "Cancellation rate", 0, 100),
            "conversion_rate": _optional_number(conversion_rate_percent, "Conversion rate", 0, 100),
            "profit_per_passenger": _optional_number(profit_per_passenger, "Profit per passenger"),
            "top_customer_share": _optional_number(top_customer_share_percent, "Top customer share", 0, 100),
        },
    }
    if not any(value is not None for value in payload["metrics"].values()):
        raise HTTPException(400, "Enter at least one benchmark metric.")
    record = workspace_store.create_distribution_intelligence_record(
        uuid.uuid4().hex, owner_id, "benchmark", _clean_distribution_text(name, "Benchmark name", 80),
        payload["market"] or payload["segment"], payload,
    )
    workspace_store.record_event("travel_benchmark_created", details={"record_id": record["id"]}, owner_id=owner_id)
    return record


@app.post("/api/travel-enrichments")
async def create_travel_enrichment(
    key_type: str = Form(...), key_value: str = Form(...), region: str = Form(""),
    season: str = Form(""), risk_level: str = Form("standard"), notes: str = Form(""),
    source_url: str = Form(""),
):
    if key_type not in {"package", "market"} or risk_level not in {"low", "standard", "elevated", "high"}:
        raise HTTPException(400, "Unknown enrichment key or risk level.")
    if source_url and not urlparse(source_url).scheme in {"http", "https"}:
        raise HTTPException(400, "Enrichment sources must use an HTTP or HTTPS URL.")
    owner_id = current_owner()
    clean_key = _clean_distribution_text(key_value, "Package or market", 100)
    payload = {
        "key_type": key_type, "key_value": clean_key, "region": " ".join(region.split())[:80],
        "season": " ".join(season.split())[:80], "risk_level": risk_level,
        "notes": " ".join(notes.split())[:500], "source_url": source_url.strip()[:500],
    }
    record = workspace_store.create_distribution_intelligence_record(
        uuid.uuid4().hex, owner_id, "enrichment", clean_key, f"{key_type}:{clean_key.casefold()}", payload,
    )
    workspace_store.record_event("travel_enrichment_created", details={"record_id": record["id"]}, owner_id=owner_id)
    return record


@app.post("/api/competitor-observations")
async def create_competitor_observation(
    competitor: str = Form(...), package: str = Form(...), market: str = Form(""),
    observed_on: str = Form(...), price: str = Form(...), currency: str = Form("USD"),
    availability: str = Form("available"), source_url: str = Form(""), notes: str = Form(""),
):
    try:
        date.fromisoformat(observed_on)
    except ValueError as exc:
        raise HTTPException(400, "Observation date must use YYYY-MM-DD.") from exc
    if availability not in {"available", "limited", "sold_out", "unknown"}:
        raise HTTPException(400, "Unknown competitor availability status.")
    if source_url and urlparse(source_url).scheme not in {"http", "https"}:
        raise HTTPException(400, "Competitor sources must use an HTTP or HTTPS URL.")
    owner_id = current_owner()
    clean_competitor = _clean_distribution_text(competitor, "Competitor", 100)
    clean_package = _clean_distribution_text(package, "Competitor package", 100)
    payload = {
        "competitor": clean_competitor, "package": clean_package,
        "market": " ".join(market.split())[:80], "observed_on": observed_on,
        "price": _optional_number(price, "Competitor price", 0.01) or 0,
        "currency": re.sub(r"[^A-Z]", "", currency.upper())[:3] or "USD",
        "availability": availability, "source_url": source_url.strip()[:500],
        "notes": " ".join(notes.split())[:500],
    }
    record = workspace_store.create_distribution_intelligence_record(
        uuid.uuid4().hex, owner_id, "competitor", clean_competitor,
        f"{clean_package.casefold()}:{observed_on}", payload,
    )
    workspace_store.record_event("competitor_observation_created", details={"record_id": record["id"]}, owner_id=owner_id)
    return record


@app.delete("/api/distribution-intelligence/{kind}/{record_id}")
async def delete_distribution_intelligence(kind: str, record_id: str):
    normalized = {"benchmarks": "benchmark", "enrichments": "enrichment", "competitors": "competitor"}.get(kind)
    if not normalized:
        raise HTTPException(404, "Intelligence record not found.")
    deleted = workspace_store.delete_distribution_intelligence_record(record_id, current_owner(), normalized)
    if not deleted:
        raise HTTPException(404, "Intelligence record not found.")
    return {"deleted": True, "id": record_id}


@app.post("/api/travel-benchmarks/compare")
async def compare_travel_benchmark(session_id: str = Form(...), benchmark_id: str = Form(...)):
    owner_id = current_owner()
    session = get_session(session_id, owner_id)
    benchmark = workspace_store.get_distribution_intelligence_record(benchmark_id, owner_id)
    if not session or session.mode != "travel" or not benchmark or benchmark["kind"] != "benchmark":
        raise HTTPException(404, "Travel workspace or benchmark not found.")
    report = build_health_report(session.dataset, ReportFilters())
    actual = {card["key"]: card["value"] for card in report["cards"]}
    if actual.get("net_profit") is not None and actual.get("pax"):
        actual["profit_per_passenger"] = actual["net_profit"] / actual["pax"]
    lower_is_better = {"cancellation_rate", "top_customer_share"}
    comparisons = []
    for metric, target in benchmark["payload"]["metrics"].items():
        value = actual.get(metric)
        if target is None or value is None:
            continue
        variance = value - target
        favorable = variance <= 0 if metric in lower_is_better else variance >= 0
        tolerance = max(abs(target) * 0.03, 0.5)
        status = "near benchmark" if abs(variance) <= tolerance else ("ahead" if favorable else "behind")
        comparisons.append({"metric": metric, "actual": value, "benchmark": target, "variance": variance, "status": status})
    return {"benchmark": benchmark, "comparisons": comparisons, "coverage": len(comparisons)}


@app.post("/api/travel-enrichments/match")
async def match_travel_enrichments(session_id: str = Form(...)):
    owner_id = current_owner()
    session = get_session(session_id, owner_id)
    if not session or session.mode != "travel":
        raise HTTPException(404, "Travel workspace not found.")
    records = workspace_store.list_distribution_intelligence_records(owner_id, "enrichment")
    matches = []
    for record in records:
        key_type = record["payload"]["key_type"]
        if key_type not in session.dataset.mapping:
            continue
        column = quote_identifier(session.dataset.mapping[key_type])
        result = session.dataset.query(
            [(key_type.title(), column), ("Rows", "count(*)")], group_by=column, limit=100,
        )
        values = {str(row[0]).strip().casefold(): row[1] for row in result.rows if row[0] is not None}
        count = values.get(record["payload"]["key_value"].casefold())
        if count:
            matches.append({"record": record, "matched_rows": count})
    return {"matches": matches, "match_count": len(matches), "configured_count": len(records)}


@app.post("/api/competitor-observations/compare")
async def compare_competitor_observations(session_id: str = Form(...)):
    owner_id = current_owner()
    session = get_session(session_id, owner_id)
    required = {"package", "revenue", "pax"}
    if not session or session.mode != "travel" or not required.issubset(session.dataset.mapping):
        raise HTTPException(409, "Competitor comparison requires mapped package, revenue, and passenger fields.")
    package = quote_identifier(session.dataset.mapping["package"])
    own = session.dataset.query(
        [("Package", package), ("Price per passenger", f"sum({quote_identifier(session.dataset.mapping['revenue'])}) / nullif(sum({quote_identifier(session.dataset.mapping['pax'])}), 0)")],
        group_by=package, limit=100,
    )
    own_prices = {str(row[0]).strip().casefold(): row[1] for row in own.rows if row[0] is not None}
    rows = []
    for record in workspace_store.list_distribution_intelligence_records(owner_id, "competitor"):
        observed = record["payload"]
        own_price = own_prices.get(observed["package"].casefold())
        rows.append({
            "record": record, "own_price_per_passenger": own_price,
            "price_gap": observed["price"] - own_price if own_price is not None and observed["currency"] == "USD" else None,
            "comparison_note": "Comparable in USD" if observed["currency"] == "USD" else "Currency conversion required",
        })
    return {"comparisons": rows, "comparison_count": sum(item["price_gap"] is not None for item in rows)}


@app.get("/api/templates/industries")
async def list_industry_templates():
    return {"templates": [{"slug": slug, **item} for slug, item in INDUSTRY_TEMPLATES.items()]}


@app.get("/api/templates/industries/{slug}")
async def download_industry_template(slug: str):
    item = INDUSTRY_TEMPLATES.get(slug)
    if not item:
        raise HTTPException(404, "Industry template not found.")
    path = static_dir / "templates" / item["filename"]
    if not path.is_file():
        raise HTTPException(503, "Industry template is not installed.")
    workspace_store.record_event("industry_template_downloaded", details={"slug": slug}, owner_id=current_owner())
    return FileResponse(path, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", filename=item["filename"])


def custom_domain_portal(request: Request) -> dict[str, Any] | None:
    hostname = (request.url.hostname or "").lower().rstrip(".")
    if not hostname:
        return None
    return workspace_store.get_white_label_portal_by_domain(hostname)


@app.get("/access/{token}")
async def custom_domain_private_portal(request: Request, token: str):
    portal = custom_domain_portal(request)
    if not portal or portal["status"] != "published" or portal["access_mode"] != "private" or len(token) > 200:
        raise HTTPException(404, "Portal not found.")
    resolved = workspace_store.resolve_portal_access(
        portal["slug"], hashlib.sha256(token.encode()).hexdigest(),
    )
    if not resolved:
        raise HTTPException(404, "Portal not found.")
    workspace_store.record_event(
        "portal_viewed", details={
            "portal_id": portal["id"], "link_id": resolved["link"]["id"],
            "custom_domain": portal["custom_domain"],
        }, owner_id=portal["owner_id"],
    )
    return render_white_label_portal(portal)


@app.get("/logo")
async def custom_domain_portal_logo(request: Request):
    portal = custom_domain_portal(request)
    if not portal or portal["status"] != "published" or not portal["logo_path"] or not Path(portal["logo_path"]).exists():
        raise HTTPException(404, "Portal logo not found.")
    return FileResponse(
        portal["logo_path"], media_type="image/png",
        headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"},
    )


def monthly_close_payload(cycle_id: str, owner_id: str) -> dict[str, Any] | None:
    cycle = workspace_store.get_monthly_close_cycle(cycle_id, owner_id)
    if not cycle:
        return None
    cycle["tasks"] = workspace_store.list_monthly_close_tasks(cycle_id, owner_id)
    cycle["events"] = workspace_store.list_monthly_close_events(cycle_id, owner_id)
    cycle["snapshot"] = (
        workspace_store.get_executive_snapshot(cycle["executive_snapshot_id"], owner_id)
        if cycle["executive_snapshot_id"] else None
    )
    return cycle


def refresh_monthly_close_checks(cycle: dict[str, Any], owner_id: str) -> dict[str, Any]:
    actor = "system"
    financial_report = None
    financial_error = "No financial workbook is linked to this close period."
    if cycle.get("financial_workspace_id"):
        session = get_session(cycle["financial_workspace_id"], owner_id)
        if session and session.mode == "financial":
            try:
                with session.lock:
                    financial_report = session.dataset.report()
                financial_error = ""
            except Exception as exc:
                financial_error = f"Financial workbook could not be evaluated: {exc}"
        else:
            financial_error = "The linked financial workspace is unavailable."

    workspace_store.update_monthly_close_task(
        cycle["id"], owner_id, "financial_workbook",
        "passed" if financial_report else "failed",
        (f"Financial workbook evaluated across {len(financial_report['periods'])} reporting period(s); "
         f"latest period {financial_report['periods'][-1]}." if financial_report else financial_error), actor,
    )
    quality = financial_report.get("data_quality", {}) if financial_report else {}
    quality_ready = bool(financial_report and quality.get("score", 0) >= 85)
    workspace_store.update_monthly_close_task(
        cycle["id"], owner_id, "financial_quality", "passed" if quality_ready else "failed",
        (f"Quality score {quality.get('score', 0)}/100 - {quality.get('status', 'not available')}."
         if financial_report else financial_error), actor,
    )
    check_map = {item["title"]: item for item in financial_report.get("reconciliation", [])} if financial_report else {}
    reconciliation_tasks = {
        "balance_sheet_reconciliation": "Balance sheet balances",
        "cash_movement_reconciliation": "Cash movement reconciles",
        "retained_earnings_reconciliation": "Retained earnings rolls forward",
    }
    for task_key, check_title in reconciliation_tasks.items():
        check = check_map.get(check_title)
        passed = bool(check and check["status"] == "passed")
        evidence = (
            f"{check['status'].replace('_', ' ').title()}: {check['message']}"
            if check else financial_error or "The reconciliation check was not available."
        )
        workspace_store.update_monthly_close_task(
            cycle["id"], owner_id, task_key, "passed" if passed else "failed", evidence, actor,
        )

    bank_workspaces = [
        item for item in workspace_store.list(limit=100, owner_id=owner_id)
        if item["mode"] == "banking" and Path(item["file_path"]).exists()
    ]
    workspace_store.update_monthly_close_task(
        cycle["id"], owner_id, "bank_data", "passed" if bank_workspaces else "not_applicable",
        (f"{len(bank_workspaces)} bank-statement workspace(s) available."
         if bank_workspaces else "No bank-statement workspace supplied; document the bank-to-book review manually."), actor,
    )
    snapshot = (
        workspace_store.get_executive_snapshot(cycle["executive_snapshot_id"], owner_id)
        if cycle.get("executive_snapshot_id") else None
    )
    workspace_store.update_monthly_close_task(
        cycle["id"], owner_id, "executive_pack", "passed" if snapshot else "pending",
        (f"Draft management pack {snapshot['name']} is {snapshot['review_status'].replace('_', ' ')}."
         if snapshot else "Prepare the connected Executive Synthesis after resolving close exceptions."), actor,
    )
    workspace_store.record_monthly_close_event(
        cycle["id"], owner_id, actor, "automated_checks_refreshed",
        {"financial_ready": bool(financial_report), "quality_ready": quality_ready,
         "bank_workspaces": len(bank_workspaces)},
    )
    return monthly_close_payload(cycle["id"], owner_id)


@app.get("/api/monthly-close")
async def list_monthly_close_playbooks():
    owner_id = current_owner()
    financial_workspaces = [
        {"id": item["id"], "filename": item["filename"], "updated_at": item["updated_at"]}
        for item in workspace_store.list(limit=100, owner_id=owner_id)
        if item["mode"] == "financial" and Path(item["file_path"]).exists()
    ]
    return {
        "cycles": workspace_store.list_monthly_close_cycles(owner_id),
        "financial_workspaces": financial_workspaces,
    }


@app.post("/api/monthly-close")
async def create_monthly_close_playbook(
    period: str = Form(...), name: str = Form(""), financial_workspace_id: str = Form(""),
):
    owner_id = current_owner()
    try:
        parsed_period = datetime.strptime(period, "%Y-%m")
    except ValueError as exc:
        raise HTTPException(400, "Close period must use YYYY-MM format.") from exc
    normalized_name = " ".join(name.split()) or parsed_period.strftime("%B %Y monthly close")
    if len(normalized_name) > 80:
        raise HTTPException(400, "Monthly close names cannot exceed 80 characters.")
    linked_workspace = financial_workspace_id or None
    if linked_workspace:
        workspace = workspace_store.get(linked_workspace, owner_id=owner_id)
        if not workspace or workspace["mode"] != "financial":
            raise HTTPException(400, "Choose an available financial workspace.")
    tasks = [{**task, "id": uuid.uuid4().hex} for task in MONTHLY_CLOSE_TASKS]
    try:
        cycle = workspace_store.create_monthly_close_cycle(
            uuid.uuid4().hex, owner_id, period, normalized_name,
            linked_workspace, owner_id, tasks,
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "A monthly close already exists for this period.") from exc
    return refresh_monthly_close_checks(cycle, owner_id)


@app.get("/api/monthly-close/{cycle_id}")
async def get_monthly_close_playbook(cycle_id: str):
    payload = monthly_close_payload(cycle_id, current_owner())
    if not payload:
        raise HTTPException(404, "Monthly close not found.")
    return payload


@app.delete("/api/monthly-close/{cycle_id}")
async def delete_monthly_close_playbook(cycle_id: str):
    owner_id = current_owner()
    cycle = workspace_store.get_monthly_close_cycle(cycle_id, owner_id)
    if not cycle:
        raise HTTPException(404, "Monthly close not found.")
    if cycle["status"] != "open":
        raise HTTPException(409, "Only an open monthly close can be deleted. Reopen it first if correction is required.")
    snapshot_id = cycle.get("executive_snapshot_id")
    if not workspace_store.delete_monthly_close_cycle(cycle_id, owner_id):
        raise HTTPException(409, "The monthly close changed before it could be deleted.")
    if snapshot_id:
        workspace_store.delete_executive_snapshot(snapshot_id, owner_id)
    return {"deleted": True, "id": cycle_id}


@app.post("/api/monthly-close/{cycle_id}/refresh")
async def refresh_monthly_close_playbook(cycle_id: str):
    cycle = workspace_store.get_monthly_close_cycle(cycle_id, current_owner())
    if not cycle:
        raise HTTPException(404, "Monthly close not found.")
    if cycle["status"] == "closed":
        raise HTTPException(409, "Reopen the closed period before refreshing its checks.")
    return refresh_monthly_close_checks(cycle, current_owner())


@app.post("/api/monthly-close/{cycle_id}/tasks/{task_key}")
async def update_monthly_close_manual_task(
    cycle_id: str, task_key: str, status: str = Form(...), evidence: str = Form(""),
):
    owner_id = current_owner()
    cycle = workspace_store.get_monthly_close_cycle(cycle_id, owner_id)
    if not cycle:
        raise HTTPException(404, "Monthly close not found.")
    if cycle["status"] != "open":
        raise HTTPException(409, "Manual close tasks can only change while the period is open.")
    task = next((item for item in workspace_store.list_monthly_close_tasks(cycle_id, owner_id)
                 if item["task_key"] == task_key), None)
    if not task:
        raise HTTPException(404, "Monthly close task not found.")
    if task["kind"] != "manual":
        raise HTTPException(400, "Automatic checks must be refreshed from their source data.")
    if status not in {"completed", "pending"}:
        raise HTTPException(400, "Manual tasks may be completed or returned to pending.")
    normalized_evidence = " ".join(evidence.split())
    if status == "completed" and len(normalized_evidence) < 3:
        raise HTTPException(400, "Add concise evidence before completing this task.")
    if len(normalized_evidence) > 1000:
        raise HTTPException(400, "Task evidence cannot exceed 1,000 characters.")
    updated = workspace_store.update_monthly_close_task(
        cycle_id, owner_id, task_key, status, normalized_evidence, owner_id,
    )
    workspace_store.record_monthly_close_event(
        cycle_id, owner_id, owner_id, "manual_task_updated",
        {"task_key": task_key, "status": status},
    )
    return {"task": updated, "cycle": monthly_close_payload(cycle_id, owner_id)}


@app.post("/api/monthly-close/{cycle_id}/prepare-pack")
async def prepare_monthly_close_management_pack(cycle_id: str):
    owner_id = current_owner()
    cycle = workspace_store.get_monthly_close_cycle(cycle_id, owner_id)
    if not cycle:
        raise HTTPException(404, "Monthly close not found.")
    if cycle["status"] != "open":
        raise HTTPException(409, "Management packs can only be prepared while the period is open.")
    payload = _build_current_connected_synthesis(owner_id)
    snapshot_name = f"{cycle['period']} monthly close pack - {uuid.uuid4().hex[:6]}"
    snapshot = workspace_store.create_executive_snapshot(
        str(uuid.uuid4()), owner_id, snapshot_name, payload,
    )
    workspace_store.set_monthly_close_snapshot(cycle_id, owner_id, snapshot["id"])
    workspace_store.update_monthly_close_task(
        cycle_id, owner_id, "executive_pack", "passed",
        f"Draft management pack {snapshot_name} prepared with {payload['readiness']['coverage_percent']}% connected-analysis coverage.",
        owner_id,
    )
    workspace_store.record_monthly_close_event(
        cycle_id, owner_id, owner_id, "management_pack_prepared",
        {"snapshot_id": snapshot["id"], "coverage_percent": payload["readiness"]["coverage_percent"]},
    )
    return monthly_close_payload(cycle_id, owner_id)


@app.post("/api/monthly-close/{cycle_id}/transition")
async def transition_monthly_close_playbook(
    cycle_id: str, action: str = Form(...), notes: str = Form(""),
    expires_in_days: int = Form(30), max_downloads: int = Form(20),
):
    owner_id = current_owner()
    cycle = workspace_store.get_monthly_close_cycle(cycle_id, owner_id)
    if not cycle:
        raise HTTPException(404, "Monthly close not found.")
    normalized_notes = " ".join(notes.split())
    snapshot = (
        workspace_store.get_executive_snapshot(cycle["executive_snapshot_id"], owner_id)
        if cycle["executive_snapshot_id"] else None
    )
    if action == "submit":
        if cycle["status"] != "open":
            raise HTTPException(409, "Only an open monthly close can be submitted.")
        cycle = refresh_monthly_close_checks(cycle, owner_id)
        incomplete = [task["title"] for task in cycle["tasks"]
                      if task["required"] and task["status"] not in {"passed", "completed"}]
        if incomplete:
            raise HTTPException(409, "Complete required tasks first: " + "; ".join(incomplete))
        snapshot = cycle["snapshot"]
        if not snapshot:
            raise HTTPException(409, "Prepare the draft management pack before review.")
        if snapshot["review_status"] in {"draft", "rejected"}:
            snapshot = workspace_store.transition_executive_snapshot_review(
                snapshot["id"], owner_id, owner_id, snapshot["review_status"], "in_review",
                "Submitted through the monthly close playbook.",
            )
        updated = workspace_store.transition_monthly_close_cycle(
            cycle_id, owner_id, owner_id, "open", "ready_for_review", normalized_notes,
        )
        return monthly_close_payload(cycle_id, owner_id) if updated else None
    if action == "approve":
        if cycle["status"] != "ready_for_review" or not snapshot:
            raise HTTPException(409, "Submit a complete monthly close before approval.")
        if snapshot["review_status"] != "in_review":
            raise HTTPException(409, "The management pack is not awaiting approval.")
        workspace_store.transition_executive_snapshot_review(
            snapshot["id"], owner_id, owner_id, "in_review", "approved",
            normalized_notes or "Approved through the monthly close playbook.",
        )
        workspace_store.transition_monthly_close_cycle(
            cycle_id, owner_id, owner_id, "ready_for_review", "approved", normalized_notes,
        )
        return monthly_close_payload(cycle_id, owner_id)
    if action == "close":
        if cycle["status"] != "approved" or not snapshot or snapshot["review_status"] != "approved":
            raise HTTPException(409, "Approve the monthly close and management pack before release.")
        if not 1 <= expires_in_days <= 30 or not 1 <= max_downloads <= 100:
            raise HTTPException(400, "Secure-link limits are outside the supported range.")
        release_config = {
            "id": None, "name": f"{cycle['name']} final pack",
            "expires_in_days": expires_in_days, "max_downloads": max_downloads,
        }
        delivery, token = await asyncio.to_thread(
            create_executive_delivery_snapshot, release_config, snapshot,
            snapshot["payload"], owner_id,
        )
        workspace_store.transition_monthly_close_cycle(
            cycle_id, owner_id, owner_id, "approved", "closed", normalized_notes,
        )
        workspace_store.record_monthly_close_event(
            cycle_id, owner_id, owner_id, "final_pack_released",
            {"delivery_id": delivery["id"], "snapshot_id": snapshot["id"]},
        )
        return {
            "cycle": monthly_close_payload(cycle_id, owner_id),
            "url_path": f"/shared/executive/{token}",
            "delivery": public_executive_delivery(delivery),
        }
    if action == "reopen":
        if cycle["status"] not in {"ready_for_review", "approved", "closed"}:
            raise HTTPException(409, "Only a submitted, approved, or closed period can be reopened.")
        if not normalized_notes:
            raise HTTPException(400, "Explain why the monthly close is being reopened.")
        if snapshot and snapshot["review_status"] == "approved":
            workspace_store.transition_executive_snapshot_review(
                snapshot["id"], owner_id, owner_id, "approved", "in_review", normalized_notes,
            )
            workspace_store.revoke_executive_deliveries_for_snapshot(snapshot["id"], owner_id)
        workspace_store.transition_monthly_close_cycle(
            cycle_id, owner_id, owner_id, cycle["status"], "open", normalized_notes,
        )
        return monthly_close_payload(cycle_id, owner_id)
    raise HTTPException(400, "Unknown monthly close action.")


@app.post("/api/connected/booking-to-cash")
async def connected_booking_to_cash(
    travel_workspace_id: str = Form(...), payments_workspace_id: str = Form(...),
):
    if travel_workspace_id == payments_workspace_id:
        raise HTTPException(400, "Choose separate Travel and Payments workspaces.")
    travel_session = get_session(travel_workspace_id)
    payments_session = get_session(payments_workspace_id)
    if not travel_session or not payments_session:
        raise HTTPException(404, "One of the selected workspaces is unavailable.")
    if travel_session.mode != "travel" or payments_session.mode != "payments":
        raise HTTPException(400, "Booking to Cash requires one Travel workspace and one Payments workspace.")
    try:
        ordered = sorted(
            ((travel_workspace_id, travel_session), (payments_workspace_id, payments_session)),
            key=lambda item: item[0],
        )
        with ExitStack() as stack:
            for _, session in ordered:
                stack.enter_context(session.lock)
            result = booking_to_cash_analysis(travel_session.dataset, payments_session.dataset)
            result["source_workspaces"] = {
                "travel_workspace_id": travel_workspace_id,
                "payments_workspace_id": payments_workspace_id,
            }
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    workspace_store.record_event(
        "connected_booking_to_cash_run", travel_workspace_id,
        {"payments_workspace_id": payments_workspace_id,
         "matched_booking_ids": result["linkage"]["matched_booking_ids"],
         "confidence": result["linkage"]["confidence"]},
        owner_id=current_owner(),
    )
    return result


@app.post("/api/connected/profit-after-service-recovery")
async def connected_profit_after_service_recovery(
    travel_workspace_id: str = Form(...), service_workspace_id: str = Form(...),
):
    if travel_workspace_id == service_workspace_id:
        raise HTTPException(400, "Choose separate Travel and Customer Service workspaces.")
    travel_session = get_session(travel_workspace_id)
    service_session = get_session(service_workspace_id)
    if not travel_session or not service_session:
        raise HTTPException(404, "One of the selected workspaces is unavailable.")
    if travel_session.mode != "travel" or service_session.mode != "service":
        raise HTTPException(400, "This analysis requires one Travel workspace and one Customer Service workspace.")
    try:
        ordered = sorted(
            ((travel_workspace_id, travel_session), (service_workspace_id, service_session)),
            key=lambda item: item[0],
        )
        with ExitStack() as stack:
            for _, session in ordered:
                stack.enter_context(session.lock)
            result = profit_after_service_recovery_analysis(
                travel_session.dataset, service_session.dataset,
            )
            result["source_workspaces"] = {
                "travel_workspace_id": travel_workspace_id,
                "service_workspace_id": service_workspace_id,
            }
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    workspace_store.record_event(
        "connected_service_recovery_run", travel_workspace_id,
        {"service_workspace_id": service_workspace_id,
         "matched_booking_ids": result["linkage"]["matched_booking_ids"],
         "confidence": result["linkage"]["confidence"]},
        owner_id=current_owner(),
    )
    return result


@app.post("/api/connected/customer-lifetime-economics")
async def connected_customer_lifetime_economics(
    travel_workspace_id: str = Form(...), loyalty_workspace_id: str = Form(...),
):
    if travel_workspace_id == loyalty_workspace_id:
        raise HTTPException(400, "Choose separate Travel and Loyalty workspaces.")
    travel_session = get_session(travel_workspace_id)
    loyalty_session = get_session(loyalty_workspace_id)
    if not travel_session or not loyalty_session:
        raise HTTPException(404, "One of the selected workspaces is unavailable.")
    if travel_session.mode != "travel" or loyalty_session.mode != "loyalty":
        raise HTTPException(400, "This analysis requires one Travel workspace and one Loyalty workspace.")
    try:
        ordered = sorted(
            ((travel_workspace_id, travel_session), (loyalty_workspace_id, loyalty_session)),
            key=lambda item: item[0],
        )
        with ExitStack() as stack:
            for _, session in ordered:
                stack.enter_context(session.lock)
            result = customer_lifetime_economics_analysis(
                travel_session.dataset, loyalty_session.dataset,
            )
            result["source_workspaces"] = {
                "travel_workspace_id": travel_workspace_id,
                "loyalty_workspace_id": loyalty_workspace_id,
            }
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    workspace_store.record_event(
        "connected_customer_lifetime_run", travel_workspace_id,
        {"loyalty_workspace_id": loyalty_workspace_id,
         "matched_customer_ids": result["linkage"]["matched_customer_ids"],
         "confidence": result["linkage"]["confidence"]},
        owner_id=current_owner(),
    )
    return result


@app.post("/api/connected/acquisition-quality")
async def connected_acquisition_quality(
    marketing_workspace_id: str = Form(...), crm_workspace_id: str = Form(...),
):
    if marketing_workspace_id == crm_workspace_id:
        raise HTTPException(400, "Choose separate Marketing and CRM workspaces.")
    marketing_session = get_session(marketing_workspace_id)
    crm_session = get_session(crm_workspace_id)
    if not marketing_session or not crm_session:
        raise HTTPException(404, "One of the selected workspaces is unavailable.")
    if marketing_session.mode != "marketing" or crm_session.mode != "crm":
        raise HTTPException(400, "This analysis requires one Marketing workspace and one CRM workspace.")
    try:
        ordered = sorted(
            ((marketing_workspace_id, marketing_session), (crm_workspace_id, crm_session)),
            key=lambda item: item[0],
        )
        with ExitStack() as stack:
            for _, session in ordered:
                stack.enter_context(session.lock)
            result = acquisition_quality_analysis(marketing_session.dataset, crm_session.dataset)
            result["source_workspaces"] = {
                "marketing_workspace_id": marketing_workspace_id,
                "crm_workspace_id": crm_workspace_id,
            }
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    workspace_store.record_event(
        "connected_acquisition_quality_run", marketing_workspace_id,
        {"crm_workspace_id": crm_workspace_id,
         "matched_channels": result["linkage"]["matched_channels"],
         "confidence": result["linkage"]["confidence"]},
        owner_id=current_owner(),
    )
    return result


@app.post("/api/connected/acquisition-to-realized-revenue")
async def connected_acquisition_to_realized_revenue(
    marketing_workspace_id: str = Form(...), travel_workspace_id: str = Form(...),
):
    if marketing_workspace_id == travel_workspace_id:
        raise HTTPException(400, "Choose separate Marketing and Travel workspaces.")
    marketing_session = get_session(marketing_workspace_id)
    travel_session = get_session(travel_workspace_id)
    if not marketing_session or not travel_session:
        raise HTTPException(404, "One of the selected workspaces is unavailable.")
    if marketing_session.mode != "marketing" or travel_session.mode != "travel":
        raise HTTPException(400, "This analysis requires one Marketing workspace and one Travel workspace.")
    try:
        ordered = sorted(
            ((marketing_workspace_id, marketing_session), (travel_workspace_id, travel_session)),
            key=lambda item: item[0],
        )
        with ExitStack() as stack:
            for _, session in ordered:
                stack.enter_context(session.lock)
            result = acquisition_to_realized_revenue_analysis(
                marketing_session.dataset, travel_session.dataset,
            )
            result["source_workspaces"] = {
                "marketing_workspace_id": marketing_workspace_id,
                "travel_workspace_id": travel_workspace_id,
            }
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    workspace_store.record_event(
        "connected_acquisition_revenue_run", marketing_workspace_id,
        {"travel_workspace_id": travel_workspace_id,
         "matched_channels": result["linkage"]["matched_channels"],
         "confidence": result["linkage"]["confidence"]},
        owner_id=current_owner(),
    )
    return result


@app.post("/api/connected/capacity-adjusted-package-performance")
async def connected_capacity_adjusted_package_performance(
    travel_workspace_id: str = Form(...), inventory_workspace_id: str = Form(...),
):
    if travel_workspace_id == inventory_workspace_id:
        raise HTTPException(400, "Choose separate Travel and Inventory workspaces.")
    travel_session = get_session(travel_workspace_id)
    inventory_session = get_session(inventory_workspace_id)
    if not travel_session or not inventory_session:
        raise HTTPException(404, "One of the selected workspaces is unavailable.")
    if travel_session.mode != "travel" or inventory_session.mode != "inventory":
        raise HTTPException(400, "This analysis requires one Travel workspace and one Inventory workspace.")
    try:
        ordered = sorted(
            ((travel_workspace_id, travel_session), (inventory_workspace_id, inventory_session)),
            key=lambda item: item[0],
        )
        with ExitStack() as stack:
            for _, session in ordered:
                stack.enter_context(session.lock)
            result = capacity_adjusted_package_performance_analysis(
                travel_session.dataset, inventory_session.dataset,
            )
            result["source_workspaces"] = {
                "travel_workspace_id": travel_workspace_id,
                "inventory_workspace_id": inventory_workspace_id,
            }
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    workspace_store.record_event(
        "connected_capacity_adjusted_performance_run", travel_workspace_id,
        {"inventory_workspace_id": inventory_workspace_id,
         "matched_packages": result["linkage"]["matched_packages"],
         "confidence": result["linkage"]["confidence"]},
        owner_id=current_owner(),
    )
    return result


@app.post("/api/connected/supplier-and-capacity-risk")
async def connected_supplier_and_capacity_risk(
    supplier_workspace_id: str = Form(...), inventory_workspace_id: str = Form(...),
):
    if supplier_workspace_id == inventory_workspace_id:
        raise HTTPException(400, "Choose separate Supplier and Inventory workspaces.")
    supplier_session = get_session(supplier_workspace_id)
    inventory_session = get_session(inventory_workspace_id)
    if not supplier_session or not inventory_session:
        raise HTTPException(404, "One of the selected workspaces is unavailable.")
    if supplier_session.mode != "supplier" or inventory_session.mode != "inventory":
        raise HTTPException(400, "This analysis requires one Supplier workspace and one Inventory workspace.")
    try:
        ordered = sorted(
            ((supplier_workspace_id, supplier_session), (inventory_workspace_id, inventory_session)),
            key=lambda item: item[0],
        )
        with ExitStack() as stack:
            for _, session in ordered:
                stack.enter_context(session.lock)
            result = supplier_and_capacity_risk_analysis(
                supplier_session.dataset, inventory_session.dataset,
            )
            result["source_workspaces"] = {
                "supplier_workspace_id": supplier_workspace_id,
                "inventory_workspace_id": inventory_workspace_id,
            }
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    workspace_store.record_event(
        "connected_supplier_capacity_risk_run", supplier_workspace_id,
        {"inventory_workspace_id": inventory_workspace_id,
         "matched_suppliers": result["linkage"]["matched_suppliers"],
         "confidence": result["linkage"]["confidence"]},
        owner_id=current_owner(),
    )
    return result


@app.post("/api/connected/price-realization-and-contribution")
async def connected_price_realization_and_contribution(
    pricing_workspace_id: str = Form(...), travel_workspace_id: str = Form(...),
):
    if pricing_workspace_id == travel_workspace_id:
        raise HTTPException(400, "Choose separate Pricing and Travel workspaces.")
    pricing_session = get_session(pricing_workspace_id)
    travel_session = get_session(travel_workspace_id)
    if not pricing_session or not travel_session:
        raise HTTPException(404, "One of the selected workspaces is unavailable.")
    if pricing_session.mode != "pricing" or travel_session.mode != "travel":
        raise HTTPException(400, "This analysis requires one Pricing workspace and one Travel workspace.")
    try:
        ordered = sorted(
            ((pricing_workspace_id, pricing_session), (travel_workspace_id, travel_session)),
            key=lambda item: item[0],
        )
        with ExitStack() as stack:
            for _, session in ordered:
                stack.enter_context(session.lock)
            result = price_realization_and_contribution_analysis(
                pricing_session.dataset, travel_session.dataset,
            )
            result["source_workspaces"] = {
                "pricing_workspace_id": pricing_workspace_id,
                "travel_workspace_id": travel_workspace_id,
            }
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    workspace_store.record_event(
        "connected_price_realization_run", pricing_workspace_id,
        {"travel_workspace_id": travel_workspace_id,
         "matched_packages": result["linkage"]["matched_packages"],
         "confidence": result["linkage"]["confidence"]},
        owner_id=current_owner(),
    )
    return result


@app.get("/api/audit")
async def audit_events(limit: int = 50):
    cleanup_sessions()
    return {"events": workspace_store.list_events(limit, owner_id=current_owner())}


@app.get("/api/storage/status")
async def storage_status():
    cleanup_sessions()
    return {
        **workspace_store.storage_summary(owner_id=current_owner()),
        "retention_days": RETENTION_DAYS or None,
    }


@app.get("/api/security/status")
async def security_status():
    auth_mode = "hashed_users" if AUTH_USER_HASHES else ("plaintext_pilot_users" if AUTH_USERS else ("shared_password" if AUTH_PASSWORD else "open_local"))
    checks = {
        "hashed_credentials": bool(AUTH_USER_HASHES),
        "stable_signing_secret": AUTH_SECRET_CONFIGURED,
        "encrypted_storage": workspace_store.encryption_enabled,
        "secure_cookie": COOKIE_SECURE,
        "retention_policy": bool(RETENTION_DAYS),
        "origin_protection": True,
        "expiring_sessions": True,
    }
    recommendations = []
    if not checks["hashed_credentials"]:
        recommendations.append("Configure READMYDATA_USER_HASHES for named accounts with PBKDF2 password hashes.")
    if not checks["stable_signing_secret"]:
        recommendations.append("Configure a stable random READMYDATA_SECRET.")
    if not checks["encrypted_storage"]:
        recommendations.append("Configure READMYDATA_ENCRYPTION_KEY for encrypted uploads at rest.")
    if not checks["secure_cookie"]:
        recommendations.append("Enable HTTPS and set READMYDATA_COOKIE_SECURE=true.")
    if not checks["retention_policy"]:
        recommendations.append("Set READMYDATA_RETENTION_DAYS to an approved retention period.")
    required_checks = ("hashed_credentials", "stable_signing_secret", "encrypted_storage", "secure_cookie", "retention_policy")
    return {
        "auth_mode": auth_mode, "session_seconds": AUTH_SESSION_SECONDS,
        "checks": checks, "production_baseline_ready": all(checks[key] for key in required_checks),
        "recommendations": recommendations,
    }


@app.get("/api/templates/{mode}")
async def download_onboarding_template(mode: str):
    filenames = {
        "travel": "read-my-data-travel-template.xlsx",
        "crm": "read-my-data-crm-template.xlsx",
        "marketing": "read-my-data-marketing-template.xlsx",
        "service": "read-my-data-service-template.xlsx",
        "supplier": "read-my-data-supplier-template.xlsx",
        "workforce": "read-my-data-workforce-template.xlsx",
        "inventory": "read-my-data-inventory-template.xlsx",
        "pricing": "read-my-data-pricing-template.xlsx",
        "payments": "read-my-data-payments-template.xlsx",
        "banking": "read-my-data-bank-statement-template.xlsx",
        "budget": "read-my-data-budget-template.xlsx",
        "reputation": "read-my-data-reputation-template.xlsx",
        "loyalty": "read-my-data-loyalty-template.xlsx",
        "financial": "read-my-data-financial-template.xlsx",
    }
    filename = filenames.get(mode)
    if not filename:
        raise HTTPException(404, "Template not found.")
    template = static_dir / "templates" / filename
    if not template.exists():
        raise HTTPException(404, "Template file is unavailable.")
    workspace_store.record_event(
        "template_downloaded", details={"mode": mode, "filename": filename}, owner_id=current_owner()
    )
    return FileResponse(
        template,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=filename,
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/coverage")
async def analysis_coverage(session_id: str = Form(...)):
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Workspace not found. Reopen or upload the file again.")
    if session.mode == "financial":
        return financial_coverage(session.dataset)
    if session.mode == "crm":
        return crm_coverage(session.dataset)
    if session.mode == "marketing":
        return marketing_coverage(session.dataset)
    if session.mode == "service":
        return service_coverage(session.dataset)
    if session.mode == "supplier":
        return supplier_coverage(session.dataset)
    if session.mode == "workforce":
        return workforce_coverage(session.dataset)
    if session.mode == "inventory":
        return inventory_coverage(session.dataset)
    if session.mode == "pricing":
        return pricing_coverage(session.dataset)
    if session.mode == "payments":
        return payment_coverage(session.dataset)
    if session.mode == "banking":
        return bank_coverage(session.dataset)
    if session.mode == "budget":
        return budget_coverage(session.dataset)
    if session.mode == "reputation":
        return reputation_coverage(session.dataset)
    if session.mode == "loyalty":
        return loyalty_coverage(session.dataset)
    return travel_coverage(session.dataset)


def pilot_payload(run: dict[str, Any] | None) -> dict[str, Any]:
    if not run:
        return {"run": None, "tasks": [], "completed": 0, "total": 0, "correct": 0, "needs_review": 0}
    feedback = workspace_store.pilot_feedback(run["id"], run["owner_id"])
    latest_by_task = {}
    for item in feedback:
        if item.get("pilot_task"):
            latest_by_task[item["pilot_task"]] = item
    tasks = []
    for task in PILOT_TASKS[run["mode"]]:
        item = latest_by_task.get(task["key"])
        tasks.append({
            **task, "rating": item["rating"] if item else None,
            "notes": item["notes"] if item else "",
            "review_category": item["review_category"] if item else None,
            "review_term": item["review_term"] if item else None,
        })
    rated = [task for task in tasks if task["rating"]]
    run_payload = dict(run)
    run_payload["time_to_first_successful_answer_seconds"] = workspace_store._elapsed(
        run["started_at"], run["first_successful_answer_at"]
    )
    return {
        "run": run_payload, "tasks": tasks, "completed": len(rated), "total": len(tasks),
        "correct": sum(task["rating"] == "correct" for task in rated),
        "needs_review": sum(task["rating"] == "needs_review" for task in rated),
    }


def pilot_privacy_assessment(session: Session) -> dict[str, Any]:
    if session.mode in {"travel", "crm", "marketing", "service", "supplier", "workforce", "inventory", "pricing", "payments", "banking", "budget", "reputation", "loyalty"}:
        labels = list(session.dataset.columns)
    else:
        profile = session.dataset.profile()
        labels = list(profile.get("sheets", {}).values())
        for lines in profile.get("available_lines", {}).values():
            labels.extend(lines)
    direct_identifier_patterns = {
        "email": r"\b(e[ -]?mail|email address)\b",
        "phone": r"\b(phone|mobile|telephone|whatsapp)\b",
        "passport": r"\bpassport\b",
        "national_id": r"\b(national id|social security|ssn|tax id)\b",
        "personal_name": r"\b(full name|customer name|client name|passenger name|travell?er name|guest name|employee name|staff name|worker name)\b",
        "address": r"\b(home address|street address|postal address)\b",
        "date_of_birth": r"\b(date of birth|birth date|dob)\b",
    }
    flags = []
    for label in labels:
        normalized = re.sub(r"[^a-z0-9]+", " ", str(label).lower()).strip()
        matches = [key for key, pattern in direct_identifier_patterns.items() if re.search(pattern, normalized)]
        if matches:
            flags.append({"field": str(label), "risks": matches})
    return {
        "status": "passed" if not flags else "review_required",
        "scanned_label_count": len(labels),
        "flagged_fields": flags,
        "scope": "headers_and_statement_labels_only",
        "message": (
            "No obvious direct-identifier fields were detected. This is not a guarantee that cell values are anonymous."
            if not flags else
            "Remove, pseudonymize, or rename the flagged direct-identifier fields before qualifying this as real pilot evidence."
        ),
    }


@app.post("/api/pilot/privacy-check")
async def pilot_privacy_check(session_id: str = Form(...)):
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Workspace not found. Reopen or upload the file again.")
    return pilot_privacy_assessment(session)


@app.post("/api/pilot/start")
async def start_pilot_run(
    session_id: str = Form(...), participant_code: str = Form(...), business_type: str = Form(...),
    data_origin: str = Form(...),
    consent_confirmed: bool = Form(False), anonymized_confirmed: bool = Form(False),
):
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Workspace not found. Reopen or upload the file again.")
    code = participant_code.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{2,40}", code):
        raise HTTPException(400, "Use a 2–40 character anonymous participant code containing letters, numbers, dashes, or underscores.")
    allowed_types = {"travel_agency", "tour_operator", "corporate_finance", "other"}
    if business_type not in allowed_types:
        raise HTTPException(400, "Choose a valid business type.")
    allowed_origins = {"real_anonymized", "synthetic", "demo"}
    if data_origin not in allowed_origins:
        raise HTTPException(400, "Choose whether this pilot uses real anonymized, synthetic, or demo data.")
    if not consent_confirmed or not anonymized_confirmed:
        raise HTTPException(400, "Confirm participant consent and anonymized data before starting the pilot.")
    privacy = pilot_privacy_assessment(session)
    if data_origin == "real_anonymized" and privacy["status"] != "passed":
        fields = ", ".join(item["field"] for item in privacy["flagged_fields"][:5])
        raise HTTPException(400, f"Real pilot data failed the privacy intake check. Review: {fields}.")
    owner_id = current_owner()
    run = workspace_store.create_pilot_run(
        uuid.uuid4().hex, session_id, owner_id, session.mode, code, business_type, data_origin,
        privacy["status"], [item["field"] for item in privacy["flagged_fields"]],
    )
    session.pilot_run_id = run["id"]
    workspace_store.record_event(
        "pilot_run_started", session_id,
        {"participant_code": code, "mode": session.mode, "business_type": business_type,
         "data_origin": data_origin, "privacy_status": privacy["status"]}, owner_id=owner_id,
    )
    return pilot_payload(run)


@app.post("/api/pilot/status")
async def pilot_run_status(session_id: str = Form(...)):
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Workspace not found. Reopen or upload the file again.")
    run = workspace_store.latest_pilot_run(session_id, current_owner())
    if run and run["status"] == "active":
        session.pilot_run_id = run["id"]
    return pilot_payload(run)


@app.post("/api/pilot/complete")
async def complete_pilot_run(session_id: str = Form(...)):
    session = get_session(session_id)
    if not session or not session.pilot_run_id:
        raise HTTPException(404, "No active pilot run was found for this workspace.")
    run = workspace_store.get_pilot_run(session.pilot_run_id, current_owner())
    progress = pilot_payload(run)
    if progress["completed"] < progress["total"]:
        raise HTTPException(400, f"Rate all {progress['total']} pilot questions before completing the run.")
    completed = workspace_store.complete_pilot_run(run["id"], current_owner())
    session.pilot_run_id = None
    workspace_store.record_event(
        "pilot_run_completed", session_id,
        {"participant_code": run["participant_code"], "correct": progress["correct"], "needs_review": progress["needs_review"]},
        owner_id=current_owner(),
    )
    return pilot_payload(completed)


@app.post("/api/feedback")
async def submit_feedback(
    session_id: str = Form(...), question: str = Form(...), rating: str = Form(...),
    notes: str = Form(""), interpretation_json: str = Form("{}"), pilot_task: str = Form(""),
    review_category: str = Form(""), review_term: str = Form(""),
):
    import json
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Workspace not found. Reopen or upload the file again.")
    if rating not in {"correct", "needs_review"}:
        raise HTTPException(400, "Rating must be correct or needs_review.")
    if not question.strip() or len(question) > 500:
        raise HTTPException(400, "Question must contain 1–500 characters.")
    if len(notes) > 1_000:
        raise HTTPException(400, "Feedback notes must not exceed 1,000 characters.")
    if len(review_term) > 100:
        raise HTTPException(400, "The confusing term must not exceed 100 characters.")
    normalized_category = review_category.strip() or None
    if normalized_category and normalized_category not in REVIEW_CATEGORIES:
        raise HTTPException(400, "Choose a valid review category.")
    if rating == "correct":
        normalized_category = None
    normalized_term = " ".join(review_term.strip().split()) or None
    if normalized_category == "terminology_confusion" and not normalized_term:
        raise HTTPException(400, "Identify the term or phrase that was confusing.")
    if normalized_category != "terminology_confusion":
        normalized_term = None
    try:
        interpretation = json.loads(interpretation_json)
        if not isinstance(interpretation, dict):
            raise ValueError("Interpretation must be an object.")
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    normalized_task = pilot_task.strip() or None
    valid_tasks = {item["key"] for item in PILOT_TASKS[session.mode]}
    if normalized_task and (normalized_task not in valid_tasks or not session.pilot_run_id):
        raise HTTPException(400, "Pilot task is not valid for the active run.")
    feedback_id = workspace_store.record_feedback(
        session_id, session.mode, question.strip(), rating, notes.strip(), interpretation,
        owner_id=current_owner(),
        pilot_run_id=session.pilot_run_id if normalized_task else None, pilot_task=normalized_task,
        review_category=normalized_category,
        review_term=normalized_term,
    )
    workspace_store.record_event(
        "answer_feedback_submitted", session_id,
        {"rating": rating, "review_category": normalized_category, "review_term": normalized_term},
        owner_id=current_owner(),
    )
    run = workspace_store.get_pilot_run(session.pilot_run_id, current_owner()) if session.pilot_run_id else None
    return {"saved": True, "feedback_id": feedback_id, "pilot": pilot_payload(run) if run else None}


@app.get("/api/feedback/export")
async def export_feedback():
    import csv
    import io
    import json

    def safe_csv(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["feedback_id", "created_at", "workspace_id", "pilot_run_id", "pilot_task", "mode", "rating", "review_category", "review_term", "question", "notes", "interpretation_json"])
    for item in reversed(workspace_store.list_feedback(owner_id=current_owner())):
        writer.writerow([
            item["id"], item["created_at"], item["workspace_id"], item.get("pilot_run_id"), item.get("pilot_task"), item["mode"], item["rating"], item.get("review_category"), item.get("review_term"),
            safe_csv(item["question"]), safe_csv(item["notes"]),
            safe_csv(json.dumps(item["interpretation"], sort_keys=True)),
        ])
    workspace_store.record_event("feedback_exported", details={"format": "csv"}, owner_id=current_owner())
    return StreamingResponse(
        iter([output.getvalue().encode("utf-8-sig")]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="pilot-feedback.csv"'},
    )


@app.get("/api/feedback/summary")
async def feedback_summary():
    return workspace_store.feedback_summary(owner_id=current_owner())


@app.get("/api/mapping/reliability")
async def mapping_reliability():
    return workspace_store.mapping_reliability_summary(owner_id=current_owner())


@app.get("/api/questions/coverage-gaps")
async def question_coverage_gaps():
    return workspace_store.question_coverage_summary(owner_id=current_owner())


@app.get("/api/questions/unsupported-export")
async def export_unsupported_questions():
    import csv
    import io

    def safe_csv(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "question_event_id", "created_at", "workspace_id", "mode", "family",
        "question", "clarification",
    ])
    items = workspace_store.list_question_events(owner_id=current_owner())
    for item in reversed(items):
        if item["supported"]:
            continue
        writer.writerow([
            item["id"], item["created_at"], item["workspace_id"], item["mode"], item["family"],
            safe_csv(item["question"]), safe_csv(item["clarification"]),
        ])
    workspace_store.record_event(
        "unsupported_questions_exported", details={
            "question_count": sum(not item["supported"] for item in items), "format": "csv",
        }, owner_id=current_owner(),
    )
    return StreamingResponse(
        iter([output.getvalue().encode("utf-8-sig")]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="unsupported-questions.csv"'},
    )


@app.get("/api/pilot/scorecard")
async def pilot_release_scorecard():
    return workspace_store.pilot_scorecard(current_owner(), PILOT_RELEASE_THRESHOLDS)


@app.get("/api/pilot/scorecard/export")
async def export_pilot_release_scorecard():
    import csv
    import io

    scorecard = workspace_store.pilot_scorecard(current_owner(), PILOT_RELEASE_THRESHOLDS)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "thresholds_version", "scope", "release_status", "observed_runs", "qualified_runs",
        "excluded_runs", "completed_runs",
        "rated_answers", "tracked_questions", "evaluated_workspaces", "metric", "value",
        "target", "direction", "unit", "gate_status",
    ])
    for scope, card in scorecard["scorecards"].items():
        for gate in card["gates"]:
            writer.writerow([
                scorecard["thresholds_version"], scope, card["release_status"],
                card["observed_runs"], card["started_runs"], card["excluded_runs"],
                card["completed_runs"], card["rated_answers"],
                card["tracked_questions"], card["evaluated_workspaces"], gate["metric"],
                gate["value"], gate["target"], gate["direction"], gate["unit"], gate["status"],
            ])
    workspace_store.record_event(
        "pilot_scorecard_exported", details={
            "release_status": scorecard["scorecards"].get("overall", {}).get("release_status"),
            "format": "csv",
        }, owner_id=current_owner(),
    )
    return StreamingResponse(
        iter([output.getvalue().encode("utf-8-sig")]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="pilot-release-scorecard.csv"'},
    )


@app.get("/api/feedback/regression-export")
async def export_regression_candidates():
    import json
    stable_keys = {
        "dimension", "metric", "aggregation", "decision", "comparison",
        "diagnosis", "format", "supported", "conversion_definition",
        "reporting_scope", "profit_definition", "risk", "dominant_driver",
    }
    cases = []
    seen = set()
    for item in workspace_store.list_feedback(limit=10_000, owner_id=current_owner()):
        identity = (item["mode"], item["question"].strip().lower())
        if item["rating"] != "correct" or identity in seen:
            continue
        seen.add(identity)
        interpretation = item["interpretation"]
        supported = interpretation.get("supported") is not False
        case = {"mode": item["mode"], "question": item["question"], "supported": supported}
        expected = {key: value for key, value in interpretation.items() if key in stable_keys and key != "supported"}
        if supported and expected:
            case["expect"] = expected
        cases.append(case)
    cases.sort(key=lambda item: (item["mode"], item["question"].lower()))
    workspace_store.record_event("regression_candidates_exported", details={"case_count": len(cases)}, owner_id=current_owner())
    content = (json.dumps(cases, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return StreamingResponse(
        iter([content]), media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="pilot-regression-candidates.json"'},
    )


@app.post("/api/workspaces/open")
async def open_workspace(workspace_id: str = Form(...)):
    session = get_session(workspace_id)
    if not session:
        raise HTTPException(404, "Workspace file is missing or could not be reopened.")
    workspace_store.touch(workspace_id)
    workspace_store.record_event("workspace_opened", workspace_id, {
        "filename": session.dataset.original_name, "mode": session.mode,
    }, owner_id=current_owner())
    workspace = workspace_store.get(workspace_id, owner_id=current_owner())
    return {
        "session_id": workspace_id, "analysis_mode": session.mode,
        "team_id": workspace.get("team_id"), "team_name": workspace.get("team_name"),
        "access_role": workspace.get("access_role"), **session.dataset.profile(),
    }


@app.post("/api/workspaces/delete")
async def delete_workspace(workspace_id: str = Form(...)):
    require_workspace_role(workspace_id, "admin")
    session = sessions.pop(workspace_id, None)
    if session:
        session.dataset.close()
    deleted = workspace_store.delete(workspace_id, owner_id=None)
    if not deleted:
        raise HTTPException(404, "Workspace not found.")
    workspace_store.record_event("workspace_deleted", workspace_id, {
        "filename": deleted["filename"], "mode": deleted["mode"],
    }, owner_id=current_owner())
    return {"deleted": True}


@app.get("/api/health")
async def health():
    return {"ok": True, "version": app.version, "sessions": len(sessions)}


def operational_readiness() -> dict[str, Any]:
    storage = workspace_store.integrity_status()
    schema_version = workspace_store.schema_version()
    templates = {
        mode: (static_dir / "templates" / filename).is_file()
        for mode, filename in {
            "travel": "read-my-data-travel-template.xlsx",
            "crm": "read-my-data-crm-template.xlsx",
            "marketing": "read-my-data-marketing-template.xlsx",
            "service": "read-my-data-service-template.xlsx",
            "supplier": "read-my-data-supplier-template.xlsx",
            "workforce": "read-my-data-workforce-template.xlsx",
            "inventory": "read-my-data-inventory-template.xlsx",
            "pricing": "read-my-data-pricing-template.xlsx",
            "payments": "read-my-data-payments-template.xlsx",
            "banking": "read-my-data-bank-statement-template.xlsx",
            "budget": "read-my-data-budget-template.xlsx",
            "reputation": "read-my-data-reputation-template.xlsx",
            "loyalty": "read-my-data-loyalty-template.xlsx",
            "financial": "read-my-data-financial-template.xlsx",
            "industry_tour_operator": "tour-operator-template.xlsx",
            "industry_hotel_operations": "hotel-operations-template.xlsx",
            "industry_dmc_suppliers": "dmc-supplier-template.xlsx",
            "industry_corporate_travel": "corporate-travel-crm-template.xlsx",
        }.items()
    }
    checks = {
        "storage": storage["ok"],
        "schema_current": schema_version == WorkspaceStore.LATEST_SCHEMA_VERSION,
        "templates": all(templates.values()),
    }
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "storage": storage,
        "schema_version": schema_version,
        "latest_schema_version": WorkspaceStore.LATEST_SCHEMA_VERSION,
        "templates": templates,
    }


@app.get("/api/ready")
async def ready():
    result = operational_readiness()
    return JSONResponse(result, status_code=200 if result["ok"] else 503)


@app.get("/api/metrics", response_class=PlainTextResponse)
async def metrics():
    with metrics_lock:
        snapshot = dict(request_metrics)
    storage = workspace_store.storage_summary()
    uptime = max(0.0, time.time() - started_at)
    lines = [
        "# HELP readmydata_requests_total Total HTTP requests handled.",
        "# TYPE readmydata_requests_total counter",
        f'readmydata_requests_total {snapshot["requests_total"]}',
        "# HELP readmydata_request_errors_total Total HTTP responses or exceptions with status 500 or greater.",
        "# TYPE readmydata_request_errors_total counter",
        f'readmydata_request_errors_total {snapshot["errors_total"]}',
        "# HELP readmydata_request_duration_seconds_total Cumulative HTTP request duration.",
        "# TYPE readmydata_request_duration_seconds_total counter",
        f'readmydata_request_duration_seconds_total {snapshot["duration_seconds_total"]:.6f}',
        "# HELP readmydata_active_sessions Current in-memory analysis sessions.",
        "# TYPE readmydata_active_sessions gauge",
        f"readmydata_active_sessions {len(sessions)}",
        "# HELP readmydata_workspaces_total Persisted workspaces.",
        "# TYPE readmydata_workspaces_total gauge",
        f'readmydata_workspaces_total {storage["workspace_count"]}',
        "# HELP readmydata_schema_version Applied SQLite schema version.",
        "# TYPE readmydata_schema_version gauge",
        f"readmydata_schema_version {workspace_store.schema_version()}",
        "# HELP readmydata_uptime_seconds Process uptime in seconds.",
        "# TYPE readmydata_uptime_seconds gauge",
        f"readmydata_uptime_seconds {uptime:.3f}",
    ]
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")


def static_page(filename: str):
    return FileResponse(
        static_dir / filename,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
        },
    )


@app.get("/")
async def homepage(request: Request):
    portal = custom_domain_portal(request)
    if portal:
        if portal["status"] == "published" and portal["access_mode"] == "public":
            workspace_store.record_event(
                "portal_viewed", details={
                    "portal_id": portal["id"], "custom_domain": portal["custom_domain"],
                    "access_mode": "public",
                }, owner_id=portal["owner_id"],
            )
            return render_white_label_portal(portal)
        raise HTTPException(404, "Portal not found.")
    return static_page("landing.html")


@app.get("/product")
async def product_page():
    return static_page("product.html")


@app.get("/walkthrough")
async def walkthrough_page():
    return static_page("walkthrough.html")


@app.get("/docs")
async def docs_page():
    return static_page("docs.html")


@app.get("/app")
async def application_page():
    return static_page("index.html")


app.mount("/static", StaticFiles(directory=static_dir), name="static")
