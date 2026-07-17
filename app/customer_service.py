from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from .domain import FieldDefinition, normalize
from .engine import Dataset, QueryResult, quote_identifier


SERVICE_FIELDS = (
    FieldDefinition("ticket_id", "Ticket ID", "dimension", ("case id", "complaint id", "request id"), True),
    FieldDefinition("opened_date", "Opened date", "date", ("created date", "ticket date", "opened at"), True),
    FieldDefinition("status", "Ticket status", "dimension", ("case status", "complaint status"), True),
    FieldDefinition("closed_date", "Closed date", "date", ("resolved date", "completed date", "closed at")),
    FieldDefinition("issue_category", "Issue category", "dimension", ("category", "issue type", "complaint type", "reason")),
    FieldDefinition("subcategory", "Subcategory", "dimension", ("issue subcategory", "sub category")),
    FieldDefinition("channel", "Contact channel", "dimension", ("contact channel", "source", "ticket channel")),
    FieldDefinition("priority", "Priority", "dimension", ("severity", "urgency")),
    FieldDefinition("agent", "Service agent", "dimension", ("owner", "assignee", "support agent", "advisor")),
    FieldDefinition("market", "Market", "dimension", ("country", "region", "source market")),
    FieldDefinition("destination", "Destination", "dimension", ("package", "tour", "product", "trip")),
    FieldDefinition("booking_id", "Booking ID", "dimension", ("reservation id", "booking reference")),
    FieldDefinition("resolution_hours", "Resolution hours", "measure", ("time to resolve", "resolution time", "handling hours")),
    FieldDefinition("first_response_hours", "First-response hours", "measure", ("first response time", "response hours")),
    FieldDefinition("satisfaction_score", "Satisfaction score", "measure", ("csat", "customer satisfaction", "rating")),
    FieldDefinition("refund_amount", "Refund amount", "measure", ("refund", "refunded value")),
    FieldDefinition("compensation_amount", "Compensation amount", "measure", ("compensation", "service recovery cost", "voucher value")),
    FieldDefinition("reopened_count", "Reopened count", "measure", ("reopens", "reopened", "repeat contacts")),
)
SERVICE_FIELD_BY_KEY = {field.key: field for field in SERVICE_FIELDS}


def infer_service_mapping(columns: list[str]) -> dict[str, str]:
    normalized = {column: normalize(column) for column in columns}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for exact_only in (True, False):
        for field in SERVICE_FIELDS:
            if field.key in mapping:
                continue
            candidates = (normalize(field.key), *map(normalize, field.aliases))
            match = next((
                column for column, value in normalized.items()
                if column not in used and (
                    value in candidates if exact_only else any(alias in value or value in alias for alias in candidates)
                )
            ), None)
            if match:
                mapping[field.key] = match
                used.add(match)
    return mapping


class ServiceData(Dataset):
    def __init__(self, path: str, original_name: str, delete_file: bool = False):
        super().__init__(path, original_name, delete_file)
        self.mapping = infer_service_mapping(self.columns)
        self.business_rules = self._infer_rules()

    def _infer_rules(self) -> dict[str, list[str]]:
        values = self.status_values()
        return {
            "closed_statuses": [value for value in values if any(term in value.lower() for term in ("closed", "resolved", "completed", "done"))],
            "open_statuses": [value for value in values if any(term in value.lower() for term in ("open", "new", "pending", "progress", "escalated", "waiting"))],
        }

    def profile(self) -> dict[str, Any]:
        profile = super().profile()
        profile["analysis_mode"] = "service"
        profile["semantic_fields"] = [
            {"key": field.key, "label": field.label, "required": field.required}
            for field in SERVICE_FIELDS
        ]
        return profile

    def set_mapping(self, mapping: dict[str, str]) -> None:
        unknown = [field for field in mapping if field not in SERVICE_FIELD_BY_KEY]
        if unknown:
            raise ValueError(f"Unknown service fields: {', '.join(unknown)}")
        invalid = [column for column in mapping.values() if column not in self.columns]
        if invalid:
            raise ValueError(f"Unknown source columns: {', '.join(invalid)}")
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("Each source column can only be mapped once.")
        self.mapping = dict(mapping)
        self.business_rules = self._infer_rules()

    def status_values(self) -> list[str]:
        if "status" not in self.mapping:
            return []
        column = _column(self, "status")
        result = self.query([("Status", column)], group_by=column, order_by="Status", descending=False, limit=100)
        return [str(row[0]) for row in result.rows if row[0] is not None]


def service_coverage(dataset: ServiceData) -> dict[str, Any]:
    mapped = set(dataset.mapping)
    definitions = [
        ("Ticket volume", ["ticket_id", "opened_date", "status"]),
        ("Issue analysis", ["issue_category"]),
        ("Resolution performance", ["status", "resolution_hours"]),
        ("First-response performance", ["first_response_hours"]),
        ("Customer satisfaction", ["satisfaction_score"]),
        ("Refund exposure", ["refund_amount"]),
        ("Repeat contacts", ["reopened_count"]),
        ("Service trends", ["opened_date", "status"]),
    ]
    capabilities = []
    for name, required in definitions:
        missing = [field for field in required if field not in mapped]
        if name == "Resolution performance" and {"opened_date", "closed_date", "status"} <= mapped:
            missing = []
        capabilities.append({"name": name, "status": "ready" if not missing else "partial", "missing": missing, "optional_missing": []})
    ready = sum(item["status"] == "ready" for item in capabilities)
    return {"mode": "service", "ready": ready, "total": len(capabilities), "coverage_percent": round(100 * ready / len(capabilities), 1), "capabilities": capabilities}


def build_service_report(dataset: ServiceData, start_date: date | None = None,
                         end_date: date | None = None, status_filter: str | None = None) -> dict[str, Any]:
    where = _where(dataset, start_date, end_date, status_filter)
    closed = _status_condition(dataset, dataset.business_rules.get("closed_statuses", []))
    open_condition = _status_condition(dataset, dataset.business_rules.get("open_statuses", [])) or (f"NOT ({closed})" if closed else None)
    cards = [{"key": "tickets", "label": "Total tickets", "value": _scalar(dataset, "count(*)", where), "format": "integer"}]
    limitations: list[str] = []
    if open_condition:
        cards.append({"key": "open_tickets", "label": "Open tickets", "value": _scalar(dataset, f"sum(CASE WHEN {open_condition} THEN 1 ELSE 0 END)", where), "format": "integer"})
    if closed:
        cards.append({"key": "resolution_rate", "label": "Resolution rate", "value": _scalar(dataset, f"100.0 * sum(CASE WHEN {closed} THEN 1 ELSE 0 END) / nullif(count(*), 0)", where), "format": "percent"})
    resolution = _resolution_expression(dataset, closed)
    if resolution:
        cards.append({"key": "resolution_hours", "label": "Average resolution time", "value": _scalar(dataset, resolution, where), "format": "number"})
    else:
        limitations.append("Resolution time requires resolution hours or opened and closed dates.")
    for key, label, field, fmt, expression in (
        ("first_response_hours", "Average first-response time", "first_response_hours", "number", "avg({field})"),
        ("satisfaction", "Average satisfaction score", "satisfaction_score", "number", "avg({field})"),
        ("refunds", "Refund exposure", "refund_amount", "currency", "sum({field})"),
        ("compensation", "Compensation cost", "compensation_amount", "currency", "sum({field})"),
        ("reopen_rate", "Reopened-ticket rate", "reopened_count", "percent", "100.0 * sum(CASE WHEN {field} > 0 THEN 1 ELSE 0 END) / nullif(count(*), 0)"),
    ):
        if field in dataset.mapping:
            cards.append({"key": key, "label": label, "value": _scalar(dataset, expression.format(field=_column(dataset, field)), where), "format": fmt})

    rankings = []
    for dimension, metric, title, fmt in (
        ("issue_category", "tickets", "Tickets by issue category", "integer"),
        ("priority", "tickets", "Tickets by priority", "integer"),
        ("channel", "tickets", "Tickets by contact channel", "integer"),
        ("agent", "tickets", "Tickets by service agent", "integer"),
        ("destination", "tickets", "Tickets by destination", "integer"),
        ("issue_category", "refunds", "Refund exposure by issue category", "currency"),
    ):
        if dimension not in dataset.mapping:
            continue
        expression = _metric_expression(dataset, metric, closed)
        if not expression:
            continue
        d = _column(dataset, dimension)
        label = _metric_label(metric)[0]
        result = dataset.query([(SERVICE_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=8, where=where)
        rankings.append({"key": f"{dimension}_{metric}", "title": title, "format": fmt, "result": result.to_dict()})

    trend = None
    if "opened_date" in dataset.mapping:
        period = f"strftime({_date(dataset, 'opened_date')}, '%Y-%m')"
        select = [("Month", period), ("Tickets", "count(*)")]
        if closed:
            select.append(("Resolved tickets", f"sum(CASE WHEN {closed} THEN 1 ELSE 0 END)"))
        result = dataset.query(select, period, "Month", descending=False, limit=100, where=where)
        trend = {"title": "Monthly tickets and resolutions", "result": result.to_dict()}
    else:
        limitations.append("Service trends require a mapped opened-date column.")

    return {
        "analysis_mode": "service", "title": "Customer service report",
        "subtitle": f"Based on {cards[0]['value'] or 0:,} filtered service tickets",
        "cards": cards, "rankings": rankings, "trend": trend, "alerts": [], "limitations": limitations,
        "filter_options": _filter_options(dataset),
        "active_filters": {"start_date": start_date.isoformat() if start_date else None, "end_date": end_date.isoformat() if end_date else None, "status": status_filter},
        "business_rules": {},
    }


@dataclass
class ServiceAnswer:
    summary: str
    result: QueryResult | None
    chart: dict[str, str]
    interpretation: dict[str, Any]
    clarification: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"summary": self.summary, "result": self.result.to_dict() if self.result else None, "chart": self.chart, "interpretation": self.interpretation, "clarification": self.clarification}


def answer_service(dataset: ServiceData, question: str) -> ServiceAnswer:
    q = normalize(question)
    closed = _status_condition(dataset, dataset.business_rules.get("closed_statuses", []))
    dimension = next((key for key, terms in {
        "issue_category": ("issue", "category", "complaint reason", "problem"),
        "channel": ("channel", "source", "contact method"), "priority": ("priority", "severity"),
        "agent": ("agent", "advisor", "assignee"), "market": ("market", "country", "region"),
        "destination": ("destination", "package", "product"), "status": ("status",),
    }.items() if key in dataset.mapping and any(term in q for term in terms)), None)

    metric = None
    if any(term in q for term in ("resolution time", "time to resolve", "handling time")):
        metric = "resolution_hours"
    elif any(term in q for term in ("first response", "response time")):
        metric = "first_response_hours"
    elif any(term in q for term in ("satisfaction", "csat", "rating")):
        metric = "satisfaction"
    elif any(term in q for term in ("refund", "money back")):
        metric = "refunds"
    elif "compensation" in q or "service recovery cost" in q:
        metric = "compensation"
    elif "reopen" in q or "repeat contact" in q:
        metric = "reopen_rate"
    elif "resolution rate" in q or "resolved rate" in q:
        metric = "resolution_rate"
    elif "open ticket" in q or "backlog" in q or "still open" in q:
        metric = "open_tickets"
    elif any(term in q for term in ("ticket", "complaint", "issue", "case")):
        metric = "tickets"

    if not metric:
        return _unsupported("Try ‘tickets by issue category’, ‘average resolution time by agent’, ‘refund exposure by destination’, or ‘customer satisfaction by channel’. ")
    expression = _metric_expression(dataset, metric, closed)
    if not expression:
        return _unsupported(_metric_requirement(metric))
    label, fmt = _metric_label(metric)
    if dimension:
        d = _column(dataset, dimension)
        result = dataset.query([(SERVICE_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=10)
        return ServiceAnswer(f"{label} by {SERVICE_FIELD_BY_KEY[dimension].label.lower()}.", result, {"type": "bar", "x": result.columns[0], "y": label}, {"dimension": dimension, "metric": metric, "aggregation": "average" if metric in {"resolution_hours", "first_response_hours", "satisfaction"} else "rate" if metric in {"resolution_rate", "reopen_rate"} else "sum" if metric in {"refunds", "compensation"} else "count", "format": fmt})
    result = dataset.query([(label, expression)], limit=1)
    value = result.rows[0][0] if result.rows else None
    summary = f"{label} is {_format_value(value, fmt)}." if value is not None else f"{label} is unavailable."
    return ServiceAnswer(summary, result, {"type": "none"}, {"metric": metric, "aggregation": "average" if metric in {"resolution_hours", "first_response_hours", "satisfaction"} else "rate" if metric in {"resolution_rate", "reopen_rate"} else "sum" if metric in {"refunds", "compensation"} else "count", "format": fmt})


def _unsupported(clarification: str) -> ServiceAnswer:
    return ServiceAnswer("I couldn't map that question to a verified customer-service metric.", None, {"type": "none"}, {"analysis_mode": "service", "supported": False}, clarification)


def _metric_expression(dataset: ServiceData, metric: str, closed: str | None) -> str | None:
    if metric == "tickets":
        return "count(*)"
    if metric == "open_tickets":
        open_condition = _status_condition(dataset, dataset.business_rules.get("open_statuses", [])) or (f"NOT ({closed})" if closed else None)
        return f"sum(CASE WHEN {open_condition} THEN 1 ELSE 0 END)" if open_condition else None
    if metric == "resolution_rate":
        return f"100.0 * sum(CASE WHEN {closed} THEN 1 ELSE 0 END) / nullif(count(*), 0)" if closed else None
    if metric == "resolution_hours":
        return _resolution_expression(dataset, closed)
    expressions = {
        "first_response_hours": ("first_response_hours", "avg({field})"),
        "satisfaction": ("satisfaction_score", "avg({field})"),
        "refunds": ("refund_amount", "sum({field})"),
        "compensation": ("compensation_amount", "sum({field})"),
        "reopen_rate": ("reopened_count", "100.0 * sum(CASE WHEN {field} > 0 THEN 1 ELSE 0 END) / nullif(count(*), 0)"),
    }
    spec = expressions.get(metric)
    if not spec or spec[0] not in dataset.mapping:
        return None
    return spec[1].format(field=_column(dataset, spec[0]))


def _resolution_expression(dataset: ServiceData, closed: str | None) -> str | None:
    if "resolution_hours" in dataset.mapping:
        return f"avg({_column(dataset, 'resolution_hours')})"
    if {"opened_date", "closed_date"} <= set(dataset.mapping):
        duration = f"date_diff('hour', {_date(dataset, 'opened_date')}, {_date(dataset, 'closed_date')})"
        return f"avg(CASE WHEN {closed} THEN {duration} END)" if closed else f"avg({duration})"
    return None


def _metric_requirement(metric: str) -> str:
    return {
        "open_tickets": "Map status with recognizable open or closed values.",
        "resolution_rate": "Map status with recognizable resolved or closed values.",
        "resolution_hours": "Map resolution hours or both opened and closed dates.",
        "first_response_hours": "Map first-response hours.", "satisfaction": "Map a satisfaction or CSAT score.",
        "refunds": "Map refund amount.", "compensation": "Map compensation amount.",
        "reopen_rate": "Map reopened count.",
    }.get(metric, "Map the required customer-service fields.")


def _metric_label(metric: str) -> tuple[str, str]:
    return {
        "tickets": ("Tickets", "integer"), "open_tickets": ("Open tickets", "integer"),
        "resolution_rate": ("Resolution rate", "percent"), "resolution_hours": ("Average resolution hours", "number"),
        "first_response_hours": ("Average first-response hours", "number"), "satisfaction": ("Average satisfaction score", "number"),
        "refunds": ("Refund exposure", "currency"), "compensation": ("Compensation cost", "currency"),
        "reopen_rate": ("Reopened-ticket rate", "percent"),
    }[metric]


def _format_value(value: Any, fmt: str) -> str:
    if fmt == "currency":
        return f"{value:,.2f}"
    if fmt == "percent":
        return f"{value:.1f}%"
    if fmt == "number":
        return f"{value:,.1f}"
    return f"{value:,.0f}"


def _column(dataset: ServiceData, key: str) -> str:
    return quote_identifier(dataset.mapping[key])


def _date(dataset: ServiceData, key: str) -> str:
    column = _column(dataset, key)
    return f"coalesce(try_cast({column} AS TIMESTAMP), try_strptime(CAST({column} AS VARCHAR), '%Y-%m-%d'))"


def _status_condition(dataset: ServiceData, values: list[str]) -> str | None:
    if "status" not in dataset.mapping or not values:
        return None
    literals = ", ".join("'" + value.lower().replace("'", "''") + "'" for value in values)
    return f"lower(CAST({_column(dataset, 'status')} AS VARCHAR)) IN ({literals})"


def _scalar(dataset: ServiceData, expression: str, where=None):
    result = dataset.query([("value", expression)], limit=1, where=where)
    return result.rows[0][0] if result.rows else None


def _where(dataset: ServiceData, start_date: date | None, end_date: date | None, status: str | None):
    clauses, parameters = [], []
    if start_date or end_date:
        if "opened_date" not in dataset.mapping:
            raise ValueError("Date filters require a mapped opened-date column.")
        parsed = _date(dataset, "opened_date")
        if start_date:
            clauses.append(f"CAST({parsed} AS DATE) >= ?")
            parameters.append(start_date)
        if end_date:
            clauses.append(f"CAST({parsed} AS DATE) <= ?")
            parameters.append(end_date)
    if status:
        clauses.append(f"lower(CAST({_column(dataset, 'status')} AS VARCHAR)) = lower(?)")
        parameters.append(status)
    return (" AND ".join(clauses), parameters) if clauses else None


def _filter_options(dataset: ServiceData) -> dict[str, Any]:
    minimum = maximum = None
    if "opened_date" in dataset.mapping:
        result = dataset.query([("Minimum", f"min({_date(dataset, 'opened_date')})"), ("Maximum", f"max({_date(dataset, 'opened_date')})")], limit=1)
        if result.rows:
            minimum, maximum = result.rows[0]
            minimum = str(minimum)[:10] if minimum else None
            maximum = str(maximum)[:10] if maximum else None
    return {"statuses": dataset.status_values(), "min_date": minimum, "max_date": maximum, "status_label": "Ticket status"}
