from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from .engine import Dataset, quote_identifier
from .semantics import business_scope_where, status_membership


@dataclass(frozen=True)
class ReportFilters:
    start_date: date | None = None
    end_date: date | None = None
    status: str | None = None


def build_health_report(dataset: Dataset, filters: ReportFilters | None = None) -> dict[str, Any]:
    """Build a deterministic management overview from mapped travel fields."""
    filters = filters or ReportFilters()
    filter_where = _where(dataset, filters)
    where = _combine_where(filter_where, business_scope_where(dataset))
    cards: list[dict[str, Any]] = []
    rankings: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []
    limitations: list[str] = []
    profit = _profit_expression(dataset)

    cards.append(_card(dataset, "bookings", "Bookings", "count(*)", "integer", where))

    if "revenue" in dataset.mapping:
        revenue = _column(dataset, "revenue")
        cards.append(_card(dataset, "revenue", "Total revenue", f"sum({revenue})", "currency", where))
    else:
        limitations.append("Revenue is unavailable because no revenue column is mapped.")

    if profit:
        cards.append(_card(dataset, "net_profit", "Total net profit", f"sum({profit})", "currency", where))
    else:
        limitations.append("Profit is unavailable because no net-profit column is mapped.")

    if "pax" in dataset.mapping:
        pax = _column(dataset, "pax")
        cards.append(_card(dataset, "pax", "Passengers", f"sum({pax})", "integer", where))

    if "revenue" in dataset.mapping and profit:
        margin = f"100.0 * sum({profit}) / nullif(sum({_column(dataset, 'revenue')}), 0)"
        cards.append(_card(dataset, "profit_margin", "Profit margin", margin, "percent", where))

    if "status" in dataset.mapping:
        status = _column(dataset, "status")
        rules = dataset.business_rules
        confirmed_condition = status_membership(status, rules.get("confirmed_statuses", []))
        cancelled_condition = status_membership(status, rules.get("cancelled_statuses", []))
        pending_condition = status_membership(status, rules.get("deposit_pending_statuses", []))
        confirmed = _scalar(dataset, f"sum(CASE WHEN {confirmed_condition} THEN 1 ELSE 0 END)", filter_where)
        cards.append({"key": "confirmed_bookings", "label": "Confirmed bookings", "value": confirmed, "format": "integer"})
        confirmed_rate = f"100.0 * sum(CASE WHEN {confirmed_condition} THEN 1 ELSE 0 END) / nullif(count(*), 0)"
        cards.append(_card(dataset, "confirmed_booking_rate", "Confirmed booking rate", confirmed_rate, "percent", filter_where))
        conversion_definition = rules.get("conversion_definition", "confirmed_bookings_over_all_rows")
        if conversion_definition == "confirmed_bookings_over_unique_leads" and "lead_id" in dataset.mapping:
            lead = _column(dataset, "lead_id")
            numerator = f"count(DISTINCT CASE WHEN {confirmed_condition} THEN {lead} END)"
            denominator = f"count(DISTINCT {lead})"
            conversion_label = "Lead conversion rate"
        else:
            numerator = f"sum(CASE WHEN {confirmed_condition} THEN 1 ELSE 0 END)"
            denominator = "count(*)"
            conversion_label = "Booking conversion rate"
        conversion = f"100.0 * {numerator} / nullif({denominator}, 0)"
        cards.append(_card(dataset, "conversion_rate", conversion_label, conversion, "percent", filter_where))
        cancellation = f"100.0 * sum(CASE WHEN {cancelled_condition} THEN 1 ELSE 0 END) / nullif(count(*), 0)"
        cards.append(_card(dataset, "cancellation_rate", "Cancellation rate", cancellation, "percent", filter_where))
        cancelled = _scalar(dataset, f"sum(CASE WHEN {cancelled_condition} THEN 1 ELSE 0 END)", filter_where)
        pending = _scalar(dataset, f"sum(CASE WHEN {pending_condition} THEN 1 ELSE 0 END)", filter_where)
        if pending:
            alerts.append({"level": "warning", "label": "Bookings awaiting a deposit", "value": pending})
        if cancelled:
            alerts.append({"level": "attention", "label": "Cancelled bookings", "value": cancelled})
    else:
        limitations.append("Cancellation and deposit alerts require a mapped status column.")

    if all(key in dataset.mapping for key in ("customer", "revenue")):
        customer, revenue = _column(dataset, "customer"), _column(dataset, "revenue")
        total_revenue = _scalar(dataset, f"sum({revenue})", where)
        top_customer = dataset.query(
            [("Customer", customer), ("Revenue", f"sum({revenue})")],
            group_by=customer, order_by="Revenue", limit=1, where=where,
        )
        top_share = None
        if total_revenue and top_customer.rows:
            top_share = 100.0 * top_customer.rows[0][1] / total_revenue
            cards.append({"key": "top_customer_share", "label": "Top customer revenue share", "value": top_share, "format": "percent"})
            if top_share >= 25:
                alerts.append({"level": "attention", "label": f"Revenue from top customer ({top_customer.rows[0][0]})", "value": top_share})

    if all(key in dataset.mapping for key in ("booking_id", "revenue")):
        booking, revenue = _column(dataset, "booking_id"), _column(dataset, "revenue")
        total_revenue = _scalar(dataset, f"sum({revenue})", where)
        largest = dataset.query(
            [("Booking ID", booking), ("Revenue", f"sum({revenue})")],
            group_by=booking, order_by="Revenue", limit=1, where=where,
        )
        if total_revenue and largest.rows:
            largest_share = 100.0 * largest.rows[0][1] / total_revenue
            threshold = float(dataset.business_rules.get("materiality_threshold_percent", 20))
            if largest_share >= threshold:
                alerts.append({"level": "attention", "label": f"Revenue from material booking ({largest.rows[0][0]})", "value": largest_share})

    if profit:
        for dimension, title in (
            ("package", "Packages by total profit"),
            ("salesperson", "Salespeople by total profit"),
            ("lead_source", "Lead sources by total profit"),
        ):
            if dimension in dataset.mapping:
                rankings.append(_ranking(dataset, dimension, title, f"sum({profit})", "Total net profit", "currency", where))

    if all(key in dataset.mapping for key in ("customer", "revenue")):
        rankings.append(_ranking(dataset, "customer", "Customers by total revenue", f"sum({_column(dataset, 'revenue')})", "Total revenue", "currency", where))

    if all(key in dataset.mapping for key in ("revenue_type", "revenue")):
        rankings.append(_ranking(dataset, "revenue_type", "Revenue by type", f"sum({_column(dataset, 'revenue')})", "Total revenue", "currency", where))

    if "package" in dataset.mapping and "pax" in dataset.mapping and profit:
        expression = f"sum({profit}) / nullif(sum({_column(dataset, 'pax')}), 0)"
        rankings.append(_ranking(dataset, "package", "Packages by profit per passenger", expression, "Profit per passenger", "currency", where))

    trend = None
    if "booking_date" in dataset.mapping and ("revenue" in dataset.mapping or profit):
        trend = _period_trend(dataset, where)
        threshold = float(dataset.business_rules.get("monthly_change_threshold_percent", 50))
        unusual = []
        result = trend["result"]
        for column_index, label in enumerate(result["columns"][1:], 1):
            previous = None
            for row in result["rows"]:
                value = row[column_index]
                if previous not in (None, 0) and value is not None:
                    change = (value / previous - 1) * 100
                    if abs(change) >= threshold:
                        unusual.append((abs(change), row[0], label, change))
                previous = value
        if unusual:
            _, month_label, metric_label, change = max(unusual)
            alerts.append({"level": "attention", "label": f"Unusual {metric_label.lower()} movement in {month_label} ({change:+.1f}%)", "value": abs(change)})
    else:
        limitations.append("Monthly trends require a booking-date column and revenue or profit.")

    filtered_rows = next(card["value"] for card in cards if card["key"] == "bookings") or 0
    return {
        "title": "Agency health report",
        "subtitle": f"Based on {filtered_rows:,} of {dataset.row_count:,} uploaded booking rows",
        "cards": cards,
        "rankings": rankings,
        "trend": trend,
        "alerts": alerts,
        "limitations": limitations,
        "filter_options": _filter_options(dataset),
        "active_filters": {
            "start_date": filters.start_date.isoformat() if filters.start_date else None,
            "end_date": filters.end_date.isoformat() if filters.end_date else None,
            "status": filters.status,
            "reporting_scope": dataset.business_rules.get("reporting_scope", "all"),
        },
        "business_rules": dataset.business_rules,
    }


def _column(dataset: Dataset, key: str) -> str:
    return quote_identifier(dataset.mapping[key])


def _profit_expression(dataset: Dataset) -> str | None:
    definition = dataset.business_rules.get("profit_definition", "mapped_net_profit")
    if definition == "revenue_minus_supplier_cost":
        if all(key in dataset.mapping for key in ("revenue", "supplier_cost")):
            return f"({_column(dataset, 'revenue')} - {_column(dataset, 'supplier_cost')})"
        return None
    return _column(dataset, "net_profit") if "net_profit" in dataset.mapping else None


def _scalar(dataset: Dataset, expression: str, where=None) -> Any:
    result = dataset.query([("value", expression)], limit=1, where=where)
    return result.rows[0][0] if result.rows else None


def _card(dataset: Dataset, key: str, label: str, expression: str, value_format: str, where=None) -> dict[str, Any]:
    return {"key": key, "label": label, "value": _scalar(dataset, expression, where), "format": value_format}


def _ranking(dataset: Dataset, dimension: str, title: str, expression: str,
             metric_label: str, value_format: str, where=None) -> dict[str, Any]:
    d = _column(dataset, dimension)
    result = dataset.query(
        [(dimension.replace("_", " ").title(), d), (metric_label, expression)],
        d, metric_label, limit=6, where=where,
    )
    return {"key": dimension, "title": title, "format": value_format, "result": result.to_dict()}


def _date_expression(dataset: Dataset) -> str:
    date_column = _column(dataset, "booking_date")
    return (
        f"coalesce(try_cast({date_column} AS TIMESTAMP), "
        f"try_strptime(CAST({date_column} AS VARCHAR), '%Y-%m'))"
    )


def _period_trend(dataset: Dataset, where=None) -> dict[str, Any]:
    parsed_date = _date_expression(dataset)
    granularity = dataset.business_rules.get("trend_granularity", "monthly")
    fiscal_start = int(dataset.business_rules.get("fiscal_year_start_month", 1))
    if granularity == "quarterly":
        shifted = f"({parsed_date} - INTERVAL '{fiscal_start - 1} months')"
        period = f"'FY' || strftime({shifted}, '%Y') || ' Q' || CAST(quarter({shifted}) AS VARCHAR)"
        label, title = "Fiscal quarter", "Quarterly revenue and profit"
    elif granularity == "yearly":
        shifted = f"({parsed_date} - INTERVAL '{fiscal_start - 1} months')"
        period = f"'FY' || strftime({shifted}, '%Y')"
        label, title = "Fiscal year", "Annual revenue and profit"
    else:
        period = f"strftime({parsed_date}, '%Y-%m')"
        label, title = "Month", "Monthly revenue and profit"
    select = [(label, period)]
    if "revenue" in dataset.mapping:
        select.append(("Revenue", f"sum({_column(dataset, 'revenue')})"))
    profit = _profit_expression(dataset)
    if profit:
        select.append(("Net profit", f"sum({profit})"))
    result = dataset.query(select, group_by=period, order_by=label, descending=False, limit=100, where=where)
    return {"title": title, "granularity": granularity, "fiscal_year_start_month": fiscal_start, "result": result.to_dict()}


def _where(dataset: Dataset, filters: ReportFilters):
    clauses: list[str] = []
    parameters: list[Any] = []
    if filters.start_date or filters.end_date:
        if "booking_date" not in dataset.mapping:
            raise ValueError("Date filters require a mapped booking-date column.")
        parsed = _date_expression(dataset)
        if filters.start_date:
            clauses.append(f"CAST({parsed} AS DATE) >= ?")
            parameters.append(filters.start_date)
        if filters.end_date:
            clauses.append(f"CAST({parsed} AS DATE) <= ?")
            parameters.append(filters.end_date)
    if filters.status:
        if "status" not in dataset.mapping:
            raise ValueError("Status filters require a mapped status column.")
        clauses.append(f"lower(CAST({_column(dataset, 'status')} AS VARCHAR)) = lower(?)")
        parameters.append(filters.status)
    return (" AND ".join(clauses), parameters) if clauses else None


def _combine_where(*conditions):
    active = [condition for condition in conditions if condition]
    if not active:
        return None
    return (" AND ".join(f"({condition[0]})" for condition in active), [value for condition in active for value in condition[1]])


def _filter_options(dataset: Dataset) -> dict[str, Any]:
    statuses: list[str] = []
    if "status" in dataset.mapping:
        status = _column(dataset, "status")
        result = dataset.query([("Status", status)], group_by=status, order_by="Status", descending=False, limit=100)
        statuses = [str(row[0]) for row in result.rows if row[0] is not None]
    minimum = maximum = None
    if "booking_date" in dataset.mapping:
        parsed = _date_expression(dataset)
        result = dataset.query([("Minimum", f"min({parsed})"), ("Maximum", f"max({parsed})")], limit=1)
        if result.rows:
            minimum, maximum = result.rows[0]
            minimum = minimum[:10] if minimum else None
            maximum = maximum[:10] if maximum else None
    return {"statuses": statuses, "min_date": minimum, "max_date": maximum}
