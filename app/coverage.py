from __future__ import annotations

from typing import Any


def travel_coverage(dataset) -> dict[str, Any]:
    mapped = set(dataset.mapping)
    conversion_required = ["status", "lead_id"] if (
        dataset.business_rules.get("conversion_definition") == "confirmed_bookings_over_unique_leads"
    ) else ["status"]
    profit_ready = "net_profit" in mapped or (
        dataset.business_rules.get("profit_definition") == "revenue_minus_supplier_cost"
        and {"revenue", "supplier_cost"} <= mapped
    )
    capabilities = [
        _capability("Commercial performance", ["package", "revenue"], mapped, extra_ready=profit_ready,
                    extra_missing=[] if profit_ready else ["net_profit or revenue + supplier_cost"]),
        _capability("Status and cancellations", ["status"], mapped),
        _capability("Lead conversion", conversion_required, mapped),
        _capability("Customer concentration", ["customer", "revenue"], mapped),
        _capability("Recurring revenue mix", ["revenue_type", "revenue"], mapped),
        _capability("Price-volume growth", ["booking_date", "revenue", "quantity"], mapped, optional=["customer"]),
        _capability("Material one-off bookings", ["booking_id", "revenue"], mapped),
        _capability("Time trends and anomalies", ["booking_date"], mapped,
                    extra_ready="revenue" in mapped or profit_ready,
                    extra_missing=[] if "revenue" in mapped or profit_ready else ["revenue or profit"]),
        _capability("Sales and channel performance", ["lead_source"], mapped,
                    extra_ready=profit_ready, extra_missing=[] if profit_ready else ["profit"]),
    ]
    return _summary("travel", capabilities)


def financial_coverage(workbook) -> dict[str, Any]:
    mapped = set(workbook.metric_mapping)
    capabilities = [
        _capability("Profitability and margins", ["revenue", "cogs", "operating_profit", "net_income"], mapped),
        _capability("Profit-to-cash conversion", ["net_income", "operating_cash_flow"], mapped),
        _capability("Working-capital cycle", ["revenue", "cogs", "inventory", "receivables", "payables"], mapped),
        _capability("Liquidity", ["current_assets", "current_liabilities", "inventory"], mapped),
        _capability("Leverage and debt service", ["debt", "cash", "ebitda", "operating_profit", "interest_expense"], mapped),
        _capability("Balance-sheet softness", ["total_assets", "goodwill", "intangibles"], mapped),
        _capability("Three-statement reconciliation", ["total_assets", "total_liabilities_equity", "cash", "net_cash_change", "retained_earnings", "net_income", "dividends"], mapped),
        _optional_capability("Narrative disclosures", bool(workbook.disclosures), "Notes or Disclosures sheet"),
        _optional_capability("Peer benchmarking", bool(workbook.benchmarks), "Benchmarks or Industry Peers sheet"),
    ]
    return _summary("financial", capabilities)


def _capability(name: str, required: list[str], available: set[str], optional: list[str] | None = None,
                extra_ready: bool = True, extra_missing: list[str] | None = None) -> dict[str, Any]:
    missing = [key for key in required if key not in available]
    missing.extend(extra_missing or [])
    ready = not missing and extra_ready
    optional_missing = [key for key in (optional or []) if key not in available]
    status = "ready" if ready else ("partial" if len(missing) < len(required) + len(extra_missing or []) else "missing")
    return {"name": name, "status": status, "missing": missing, "optional_missing": optional_missing}


def _optional_capability(name: str, ready: bool, missing_label: str) -> dict[str, Any]:
    return {"name": name, "status": "ready" if ready else "optional", "missing": [] if ready else [missing_label], "optional_missing": []}


def _summary(mode: str, capabilities: list[dict[str, Any]]) -> dict[str, Any]:
    required = [item for item in capabilities if item["status"] != "optional"]
    ready = sum(item["status"] == "ready" for item in required)
    return {
        "mode": mode, "ready": ready, "total": len(required),
        "coverage_percent": 0 if not required else round(100 * ready / len(required), 1),
        "capabilities": capabilities,
    }
