from __future__ import annotations

from typing import Any


STATUS_RULE_KEYS = ("confirmed_statuses", "cancelled_statuses", "deposit_pending_statuses")


def infer_travel_rules(dataset) -> dict[str, Any]:
    statuses = dataset.status_values()
    return {
        "confirmed_statuses": [value for value in statuses if any(term in value.lower() for term in ("confirm", "booked", "complete", "paid"))],
        "cancelled_statuses": [value for value in statuses if "cancel" in value.lower()],
        "deposit_pending_statuses": [value for value in statuses if "deposit" in value.lower() and any(term in value.lower() for term in ("pending", "await", "due"))],
        "materiality_threshold_percent": 20.0,
        "monthly_change_threshold_percent": 50.0,
        "trend_granularity": "monthly",
        "fiscal_year_start_month": 1,
        "reporting_scope": "all",
        "profit_definition": "mapped_net_profit",
        "conversion_definition": "confirmed_bookings_over_all_rows",
    }


def validate_travel_rules(dataset, rules: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(rules, dict):
        raise ValueError("Business definitions must be an object.")
    available = set(dataset.status_values())
    validated: dict[str, Any] = {}
    for key in STATUS_RULE_KEYS:
        values = rules.get(key, [])
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            raise ValueError(f"{key.replace('_', ' ').title()} must be a list of status values.")
        unknown = [value for value in values if value not in available]
        if unknown:
            raise ValueError(f"Unknown booking status: {', '.join(unknown)}")
        validated[key] = list(dict.fromkeys(values))
    threshold = rules.get("materiality_threshold_percent", 20)
    if not isinstance(threshold, (int, float)) or isinstance(threshold, bool) or not 1 <= threshold <= 100:
        raise ValueError("Materiality threshold must be between 1 and 100 percent.")
    validated["materiality_threshold_percent"] = float(threshold)
    monthly_threshold = rules.get("monthly_change_threshold_percent", 50)
    if not isinstance(monthly_threshold, (int, float)) or isinstance(monthly_threshold, bool) or not 10 <= monthly_threshold <= 500:
        raise ValueError("Monthly-change threshold must be between 10 and 500 percent.")
    validated["monthly_change_threshold_percent"] = float(monthly_threshold)
    granularity = rules.get("trend_granularity", "monthly")
    if granularity not in {"monthly", "quarterly", "yearly"}:
        raise ValueError("Trend granularity must be monthly, quarterly, or yearly.")
    validated["trend_granularity"] = granularity
    fiscal_month = rules.get("fiscal_year_start_month", 1)
    if not isinstance(fiscal_month, int) or isinstance(fiscal_month, bool) or not 1 <= fiscal_month <= 12:
        raise ValueError("Fiscal-year start month must be between 1 and 12.")
    validated["fiscal_year_start_month"] = fiscal_month
    reporting_scope = rules.get("reporting_scope", "all")
    if reporting_scope not in {"all", "exclude_cancelled", "confirmed_only"}:
        raise ValueError("Reporting scope must be all, exclude_cancelled, or confirmed_only.")
    validated["reporting_scope"] = reporting_scope
    profit_definition = rules.get("profit_definition", "mapped_net_profit")
    if profit_definition not in {"mapped_net_profit", "revenue_minus_supplier_cost"}:
        raise ValueError("Profit definition must use mapped net profit or revenue minus supplier cost.")
    validated["profit_definition"] = profit_definition
    conversion_definition = rules.get("conversion_definition", "confirmed_bookings_over_all_rows")
    if conversion_definition not in {"confirmed_bookings_over_all_rows", "confirmed_bookings_over_unique_leads"}:
        raise ValueError("Conversion definition must use all rows or unique leads as the denominator.")
    validated["conversion_definition"] = conversion_definition
    return validated


def status_membership(column: str, values: list[str]) -> str:
    if not values:
        return "FALSE"
    literals = ", ".join("'" + value.lower().replace("'", "''") + "'" for value in values)
    return f"lower(CAST({column} AS VARCHAR)) IN ({literals})"


def business_scope_where(dataset) -> tuple[str, list[Any]] | None:
    if "status" not in dataset.mapping:
        return None
    scope = dataset.business_rules.get("reporting_scope", "all")
    column = '"' + dataset.mapping["status"].replace('"', '""') + '"'
    if scope == "confirmed_only":
        condition = status_membership(column, dataset.business_rules.get("confirmed_statuses", []))
        return (condition, [])
    if scope == "exclude_cancelled":
        condition = status_membership(column, dataset.business_rules.get("cancelled_statuses", []))
        return (f"NOT ({condition})", [])
    return None
