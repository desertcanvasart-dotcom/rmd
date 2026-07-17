from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from .domain import FieldDefinition, normalize
from .engine import Dataset, QueryResult, quote_identifier


LOYALTY_FIELDS = (
    FieldDefinition("customer_id", "Anonymous customer ID", "dimension", ("customer key", "guest id", "client id", "member id"), True),
    FieldDefinition("first_booking_date", "First booking date", "date", ("customer since", "acquisition date", "first purchase date"), True),
    FieldDefinition("last_booking_date", "Last booking date", "date", ("last purchase date", "most recent booking", "last activity date"), True),
    FieldDefinition("status", "Customer status", "dimension", ("member status", "retention status", "lifecycle status")),
    FieldDefinition("segment", "Customer segment", "dimension", ("guest segment", "customer type", "traveler type")),
    FieldDefinition("market", "Market", "dimension", ("country", "region", "source market")),
    FieldDefinition("loyalty_tier", "Loyalty tier", "dimension", ("member tier", "membership level", "loyalty level")),
    FieldDefinition("acquisition_source", "Acquisition source", "dimension", ("lead source", "first source", "acquisition channel")),
    FieldDefinition("preferred_destination", "Preferred destination", "dimension", ("top destination", "favorite destination", "preferred product")),
    FieldDefinition("account_manager", "Account manager", "dimension", ("salesperson", "advisor", "relationship manager")),
    FieldDefinition("bookings_count", "Bookings", "measure", ("total bookings", "booking count", "orders")),
    FieldDefinition("completed_bookings", "Completed bookings", "measure", ("completed trips", "fulfilled bookings")),
    FieldDefinition("cancelled_bookings", "Cancelled bookings", "measure", ("cancellations", "canceled bookings")),
    FieldDefinition("revenue", "Customer revenue", "measure", ("lifetime revenue", "sales", "customer value")),
    FieldDefinition("net_profit", "Customer net profit", "measure", ("lifetime profit", "contribution", "customer profit")),
    FieldDefinition("pax", "Passengers", "measure", ("travelers", "passenger count", "guests")),
    FieldDefinition("points_earned", "Points earned", "measure", ("loyalty points earned", "issued points")),
    FieldDefinition("points_redeemed", "Points redeemed", "measure", ("loyalty points used", "redeemed points")),
    FieldDefinition("days_since_last_booking", "Days since last booking", "measure", ("recency days", "days inactive", "days since purchase")),
)
LOYALTY_FIELD_BY_KEY = {field.key: field for field in LOYALTY_FIELDS}


def infer_loyalty_mapping(columns: list[str]) -> dict[str, str]:
    normalized = {column: normalize(column) for column in columns}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for exact_only in (True, False):
        for field in LOYALTY_FIELDS:
            if field.key in mapping:
                continue
            candidates = (normalize(field.key), *map(normalize, field.aliases))
            match = next((column for column, value in normalized.items() if column not in used and (
                value in candidates if exact_only else any(alias in value or value in alias for alias in candidates)
            )), None)
            if match:
                mapping[field.key] = match
                used.add(match)
    return mapping


class LoyaltyData(Dataset):
    def __init__(self, path: str, original_name: str, delete_file: bool = False):
        super().__init__(path, original_name, delete_file)
        self.mapping = infer_loyalty_mapping(self.columns)
        self.business_rules = {"at_risk_days": 180}

    def profile(self) -> dict[str, Any]:
        profile = super().profile()
        profile["analysis_mode"] = "loyalty"
        profile["semantic_fields"] = [{"key": f.key, "label": f.label, "required": f.required} for f in LOYALTY_FIELDS]
        return profile

    def set_mapping(self, mapping: dict[str, str]) -> None:
        unknown = [field for field in mapping if field not in LOYALTY_FIELD_BY_KEY]
        if unknown:
            raise ValueError(f"Unknown loyalty fields: {', '.join(unknown)}")
        invalid = [column for column in mapping.values() if column not in self.columns]
        if invalid:
            raise ValueError(f"Unknown source columns: {', '.join(invalid)}")
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("Each source column can only be mapped once.")
        self.mapping = dict(mapping)

    def status_values(self) -> list[str]:
        if "status" not in self.mapping:
            return []
        column = _column(self, "status")
        result = self.query([("Customer status", column)], group_by=column, order_by="Customer status", descending=False, limit=100)
        return [str(row[0]) for row in result.rows if row[0] is not None]


def loyalty_coverage(dataset: LoyaltyData) -> dict[str, Any]:
    mapped = set(dataset.mapping)
    definitions = [
        ("Repeat behavior", ["bookings_count"]),
        ("Customer value", ["revenue", "net_profit"]),
        ("Recency risk", ["days_since_last_booking"]),
        ("Customer status", ["status"]),
        ("Cancellation behavior", ["bookings_count", "cancelled_bookings"]),
        ("Loyalty points", ["points_earned", "points_redeemed"]),
        ("Segment performance", ["segment", "revenue"]),
        ("Acquisition cohort view", ["first_booking_date", "revenue"]),
    ]
    capabilities = []
    for name, required in definitions:
        missing = [field for field in required if field not in mapped]
        capabilities.append({"name": name, "status": "ready" if not missing else "partial", "missing": missing, "optional_missing": []})
    ready = sum(item["status"] == "ready" for item in capabilities)
    return {"mode": "loyalty", "ready": ready, "total": len(capabilities), "coverage_percent": round(100 * ready / len(capabilities), 1), "capabilities": capabilities}


def build_loyalty_report(dataset: LoyaltyData, start_date: date | None = None,
                         end_date: date | None = None, status_filter: str | None = None) -> dict[str, Any]:
    where = _where(dataset, start_date, end_date, status_filter)
    cards = [{"key": "customers", "label": "Customers represented", "value": _scalar(dataset, _metric_expression(dataset, "customers"), where), "format": "integer"}]
    for key, label, metric, fmt in (
        ("repeat_rate", "Repeat-customer rate", "repeat_rate", "percent"),
        ("active_rate", "Active-customer share", "active_rate", "percent"),
        ("at_risk", "At-risk customers", "at_risk", "integer"),
        ("average_bookings", "Average bookings per customer", "average_bookings", "number"),
        ("revenue_per_customer", "Revenue per customer", "revenue_per_customer", "currency"),
        ("profit_per_customer", "Net profit per customer", "profit_per_customer", "currency"),
        ("profit_margin", "Customer profit margin", "profit_margin", "percent"),
        ("cancellation_rate", "Booking cancellation rate", "cancellation_rate", "percent"),
        ("redemption_rate", "Points redemption rate", "redemption_rate", "percent"),
        ("at_risk_revenue", "Historical revenue from at-risk customers", "at_risk_revenue", "currency"),
    ):
        expression = _metric_expression(dataset, metric)
        if expression:
            cards.append({"key": key, "label": label, "value": _scalar(dataset, expression, where), "format": fmt})

    rankings = []
    for dimension, metric, title, fmt in (
        ("segment", "repeat_rate", "Repeat-customer rate by segment", "percent"),
        ("loyalty_tier", "revenue_per_customer", "Revenue per customer by loyalty tier", "currency"),
        ("acquisition_source", "profit_per_customer", "Net profit per customer by acquisition source", "currency"),
        ("market", "at_risk", "At-risk customers by market", "integer"),
        ("preferred_destination", "revenue", "Customer revenue by preferred destination", "currency"),
        ("account_manager", "at_risk", "At-risk customers by account manager", "integer"),
        ("status", "customers", "Customers by lifecycle status", "integer"),
    ):
        if dimension not in dataset.mapping:
            continue
        expression = _metric_expression(dataset, metric)
        if not expression:
            continue
        d = _column(dataset, dimension)
        label = _metric_label(metric)[0]
        result = dataset.query([(LOYALTY_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=8, where=where)
        rankings.append({"key": f"{dimension}_{metric}", "title": title, "format": fmt, "result": result.to_dict()})

    trend = None
    if "first_booking_date" in dataset.mapping:
        period = f"strftime({_date(dataset, 'first_booking_date')}, '%Y-%m')"
        select = [("Acquisition month", period), ("Customers acquired", _metric_expression(dataset, "customers"))]
        if "revenue" in dataset.mapping:
            select.append(("Lifetime revenue represented", _metric_expression(dataset, "revenue")))
        result = dataset.query(select, period, "Acquisition month", descending=False, limit=100, where=where)
        trend = {"title": "Customer acquisition cohorts and value represented", "result": result.to_dict()}
    limitations = ["True period-over-period retention requires customer-status snapshots for each reporting period; this summary uses repeat behavior, status, and recency signals."]
    return {
        "analysis_mode": "loyalty", "title": "Customer loyalty and retention signals",
        "subtitle": f"Based on {cards[0]['value'] or 0:,} filtered anonymized customer records",
        "cards": cards, "rankings": rankings, "trend": trend, "alerts": [], "limitations": limitations,
        "filter_options": _filter_options(dataset),
        "active_filters": {"start_date": start_date.isoformat() if start_date else None, "end_date": end_date.isoformat() if end_date else None, "status": status_filter},
        "business_rules": dataset.business_rules,
    }


@dataclass
class LoyaltyAnswer:
    summary: str
    result: QueryResult | None
    chart: dict[str, str]
    interpretation: dict[str, Any]
    clarification: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"summary": self.summary, "result": self.result.to_dict() if self.result else None, "chart": self.chart, "interpretation": self.interpretation, "clarification": self.clarification}


def answer_loyalty(dataset: LoyaltyData, question: str) -> LoyaltyAnswer:
    q = normalize(question)
    dimension = next((key for key, terms in {
        "segment": ("segment", "customer type", "traveler type"), "market": ("market", "country", "region"),
        "loyalty_tier": ("loyalty tier", "member tier", "membership level"),
        "acquisition_source": ("acquisition source", "lead source", "source", "channel"),
        "preferred_destination": ("preferred destination", "destination", "product"),
        "account_manager": ("account manager", "salesperson", "advisor"), "status": ("status", "lifecycle"),
    }.items() if key in dataset.mapping and any(term in q for term in terms)), None)

    metric = None
    if any(t in q for t in ("repeat rate", "repeat customer", "returning customer", "repeat booking")): metric = "repeat_rate"
    elif any(t in q for t in ("active customer", "active share", "engaged customer")): metric = "active_rate"
    elif any(t in q for t in ("at risk", "dormant", "inactive", "churn risk")): metric = "at_risk_revenue" if "revenue" in q or "value" in q else "at_risk"
    elif any(t in q for t in ("revenue per customer", "customer value", "average revenue")): metric = "revenue_per_customer"
    elif any(t in q for t in ("profit per customer", "customer profit")): metric = "profit_per_customer"
    elif any(t in q for t in ("profit margin", "margin")): metric = "profit_margin"
    elif any(t in q for t in ("average bookings", "bookings per customer", "booking frequency")): metric = "average_bookings"
    elif any(t in q for t in ("cancellation rate", "cancel rate")): metric = "cancellation_rate"
    elif any(t in q for t in ("redemption rate", "points redeemed", "points utilization")): metric = "redemption_rate"
    elif any(t in q for t in ("customer revenue", "total revenue", "revenue by")): metric = "revenue"
    elif any(t in q for t in ("customer count", "how many customers", "customers by")): metric = "customers"

    if not metric:
        return _unsupported("Try ‘repeat-customer rate by segment’, ‘revenue per customer by loyalty tier’, ‘at-risk customers by market’, ‘points redemption rate’, or ‘booking cancellation rate’. ")
    expression = _metric_expression(dataset, metric)
    if not expression:
        return _unsupported(_metric_requirement(metric))
    label, fmt = _metric_label(metric)
    if dimension:
        d = _column(dataset, dimension)
        ascending = any(t in q for t in ("lowest", "least", "smallest"))
        result = dataset.query([(LOYALTY_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, descending=not ascending, limit=10)
        return LoyaltyAnswer(f"{label} by {LOYALTY_FIELD_BY_KEY[dimension].label.lower()}.", result, {"type": "bar", "x": result.columns[0], "y": label}, {"dimension": dimension, "metric": metric, "aggregation": _aggregation(metric), "format": fmt})
    result = dataset.query([(label, expression)], limit=1)
    value = result.rows[0][0] if result.rows else None
    summary = f"{label} is {_format_value(value, fmt)}." if value is not None else f"{label} is unavailable."
    return LoyaltyAnswer(summary, result, {"type": "none"}, {"metric": metric, "aggregation": _aggregation(metric), "format": fmt})


def _unsupported(clarification: str) -> LoyaltyAnswer:
    return LoyaltyAnswer("I couldn't map that question to a verified customer-loyalty metric.", None, {"type": "none"}, {"analysis_mode": "loyalty", "supported": False}, clarification)


def _at_risk_condition(dataset: LoyaltyData) -> str | None:
    clauses = []
    if "days_since_last_booking" in dataset.mapping:
        clauses.append(f"coalesce({_column(dataset, 'days_since_last_booking')},0) >= {int(dataset.business_rules.get('at_risk_days', 180))}")
    if "status" in dataset.mapping:
        clauses.append(f"regexp_matches(lower(CAST({_column(dataset, 'status')} AS VARCHAR)), 'at risk|dormant|inactive|churned')")
    return " OR ".join(f"({clause})" for clause in clauses) if clauses else None


def _metric_expression(dataset: LoyaltyData, metric: str) -> str | None:
    mapped = set(dataset.mapping)
    customers = f"count(DISTINCT {_column(dataset, 'customer_id')})" if "customer_id" in mapped else "count(*)"
    if metric == "customers": return customers
    if metric == "repeat_rate" and "bookings_count" in mapped: return f"100.0 * sum(CASE WHEN {_column(dataset, 'bookings_count')} >= 2 THEN 1 ELSE 0 END) / nullif(count(*),0)"
    if metric == "active_rate" and "status" in mapped: return f"100.0 * sum(CASE WHEN regexp_matches(lower(CAST({_column(dataset, 'status')} AS VARCHAR)), 'active|engaged') THEN 1 ELSE 0 END) / nullif(count(*),0)"
    if metric == "at_risk":
        condition = _at_risk_condition(dataset)
        return f"sum(CASE WHEN {condition} THEN 1 ELSE 0 END)" if condition else None
    if metric == "average_bookings" and "bookings_count" in mapped: return f"avg({_column(dataset, 'bookings_count')})"
    if metric == "revenue" and "revenue" in mapped: return f"sum(coalesce({_column(dataset, 'revenue')},0))"
    if metric == "revenue_per_customer" and "revenue" in mapped: return f"sum(coalesce({_column(dataset, 'revenue')},0)) / nullif({customers},0)"
    if metric == "profit_per_customer" and "net_profit" in mapped: return f"sum(coalesce({_column(dataset, 'net_profit')},0)) / nullif({customers},0)"
    if metric == "profit_margin" and {"net_profit", "revenue"} <= mapped: return f"100.0 * sum({_column(dataset, 'net_profit')}) / nullif(sum({_column(dataset, 'revenue')}),0)"
    if metric == "cancellation_rate" and {"cancelled_bookings", "bookings_count"} <= mapped: return f"100.0 * sum({_column(dataset, 'cancelled_bookings')}) / nullif(sum({_column(dataset, 'bookings_count')}),0)"
    if metric == "redemption_rate" and {"points_redeemed", "points_earned"} <= mapped: return f"100.0 * sum({_column(dataset, 'points_redeemed')}) / nullif(sum({_column(dataset, 'points_earned')}),0)"
    if metric == "at_risk_revenue" and "revenue" in mapped:
        condition = _at_risk_condition(dataset)
        return f"sum(CASE WHEN {condition} THEN coalesce({_column(dataset, 'revenue')},0) ELSE 0 END)" if condition else None
    return None


def _metric_requirement(metric: str) -> str:
    return {
        "repeat_rate": "Map total bookings.", "active_rate": "Map customer status.",
        "at_risk": "Map days since last booking or customer status.", "average_bookings": "Map total bookings.",
        "revenue": "Map customer revenue.", "revenue_per_customer": "Map customer revenue.",
        "profit_per_customer": "Map customer net profit.", "profit_margin": "Map customer revenue and net profit.",
        "cancellation_rate": "Map total and cancelled bookings.", "redemption_rate": "Map points earned and redeemed.",
        "at_risk_revenue": "Map customer revenue plus recency days or status.",
    }.get(metric, "Map the required customer-loyalty fields.")


def _metric_label(metric: str) -> tuple[str, str]:
    return {
        "customers": ("Customers", "integer"), "repeat_rate": ("Repeat-customer rate", "percent"),
        "active_rate": ("Active-customer share", "percent"), "at_risk": ("At-risk customers", "integer"),
        "average_bookings": ("Average bookings per customer", "number"), "revenue": ("Customer revenue", "currency"),
        "revenue_per_customer": ("Revenue per customer", "currency"), "profit_per_customer": ("Net profit per customer", "currency"),
        "profit_margin": ("Customer profit margin", "percent"), "cancellation_rate": ("Booking cancellation rate", "percent"),
        "redemption_rate": ("Points redemption rate", "percent"), "at_risk_revenue": ("Historical revenue from at-risk customers", "currency"),
    }[metric]


def _aggregation(metric: str) -> str:
    if metric in {"repeat_rate", "active_rate", "profit_margin", "cancellation_rate", "redemption_rate"}: return "rate"
    if metric in {"average_bookings", "revenue_per_customer", "profit_per_customer"}: return "average"
    if metric in {"revenue", "at_risk_revenue"}: return "sum"
    return "count"


def _format_value(value: Any, fmt: str) -> str:
    if fmt == "currency": return f"{value:,.2f}"
    if fmt == "percent": return f"{value:.1f}%"
    if fmt == "number": return f"{value:,.1f}"
    return f"{value:,.0f}"


def _column(dataset: LoyaltyData, key: str) -> str:
    return quote_identifier(dataset.mapping[key])


def _date(dataset: LoyaltyData, key: str) -> str:
    column = _column(dataset, key)
    return f"coalesce(try_cast({column} AS TIMESTAMP), try_strptime(CAST({column} AS VARCHAR), '%Y-%m-%d'))"


def _scalar(dataset: LoyaltyData, expression: str, where=None):
    result = dataset.query([("value", expression)], limit=1, where=where)
    return result.rows[0][0] if result.rows else None


def _where(dataset: LoyaltyData, start_date: date | None, end_date: date | None, status: str | None):
    clauses, parameters = [], []
    if start_date or end_date:
        if "last_booking_date" not in dataset.mapping: raise ValueError("Date filters require a mapped last-booking-date column.")
        parsed = _date(dataset, "last_booking_date")
        if start_date: clauses.append(f"CAST({parsed} AS DATE) >= ?"); parameters.append(start_date)
        if end_date: clauses.append(f"CAST({parsed} AS DATE) <= ?"); parameters.append(end_date)
    if status:
        if "status" not in dataset.mapping: raise ValueError("Status filters require a mapped customer-status column.")
        clauses.append(f"lower(CAST({_column(dataset, 'status')} AS VARCHAR)) = lower(?)"); parameters.append(status)
    return (" AND ".join(clauses), parameters) if clauses else None


def _filter_options(dataset: LoyaltyData) -> dict[str, Any]:
    minimum = maximum = None
    if "last_booking_date" in dataset.mapping:
        result = dataset.query([("Minimum", f"min({_date(dataset, 'last_booking_date')})"), ("Maximum", f"max({_date(dataset, 'last_booking_date')})")], limit=1)
        if result.rows:
            minimum, maximum = result.rows[0]
            minimum = str(minimum)[:10] if minimum else None
            maximum = str(maximum)[:10] if maximum else None
    return {"statuses": dataset.status_values(), "min_date": minimum, "max_date": maximum, "status_label": "Customer status"}
