from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from .domain import FieldDefinition, normalize
from .engine import Dataset, QueryResult, quote_identifier


MARKETING_FIELDS = (
    FieldDefinition("campaign", "Campaign", "dimension", ("campaign name", "campaign id"), True),
    FieldDefinition("date", "Date", "date", ("report date", "day", "month", "period"), True),
    FieldDefinition("channel", "Channel", "dimension", ("marketing channel", "source", "lead source"), True),
    FieldDefinition("platform", "Platform", "dimension", ("ad platform", "network", "publisher")),
    FieldDefinition("market", "Market", "dimension", ("country", "region", "source market")),
    FieldDefinition("destination", "Destination", "dimension", ("package", "tour", "product", "trip")),
    FieldDefinition("spend", "Spend", "measure", ("ad spend", "cost", "marketing cost", "media spend")),
    FieldDefinition("impressions", "Impressions", "measure", ("ad impressions", "views")),
    FieldDefinition("clicks", "Clicks", "measure", ("link clicks", "website clicks")),
    FieldDefinition("leads", "Leads", "measure", ("enquiries", "inquiries", "prospects")),
    FieldDefinition("bookings", "Bookings", "measure", ("conversions", "sales", "orders")),
    FieldDefinition("revenue", "Attributed revenue", "measure", ("revenue", "booking revenue", "conversion value", "sales value")),
    FieldDefinition("new_customers", "New customers", "measure", ("customers", "new clients", "first time customers")),
)
MARKETING_FIELD_BY_KEY = {field.key: field for field in MARKETING_FIELDS}


def infer_marketing_mapping(columns: list[str]) -> dict[str, str]:
    normalized = {column: normalize(column) for column in columns}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for exact_only in (True, False):
        for field in MARKETING_FIELDS:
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


class MarketingData(Dataset):
    def __init__(self, path: str, original_name: str, delete_file: bool = False):
        super().__init__(path, original_name, delete_file)
        self.mapping = infer_marketing_mapping(self.columns)
        self.business_rules = {}

    def profile(self) -> dict[str, Any]:
        profile = super().profile()
        profile["analysis_mode"] = "marketing"
        profile["semantic_fields"] = [
            {"key": field.key, "label": field.label, "required": field.required}
            for field in MARKETING_FIELDS
        ]
        return profile

    def set_mapping(self, mapping: dict[str, str]) -> None:
        unknown = [field for field in mapping if field not in MARKETING_FIELD_BY_KEY]
        if unknown:
            raise ValueError(f"Unknown marketing fields: {', '.join(unknown)}")
        invalid = [column for column in mapping.values() if column not in self.columns]
        if invalid:
            raise ValueError(f"Unknown source columns: {', '.join(invalid)}")
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("Each source column can only be mapped once.")
        self.mapping = dict(mapping)

    def status_values(self) -> list[str]:
        if "channel" not in self.mapping:
            return []
        column = _column(self, "channel")
        result = self.query([("Channel", column)], group_by=column, order_by="Channel", descending=False, limit=100)
        return [str(row[0]) for row in result.rows if row[0] is not None]


def marketing_coverage(dataset: MarketingData) -> dict[str, Any]:
    mapped = set(dataset.mapping)
    definitions = [
        ("Campaign investment", ["campaign", "date", "channel", "spend"]),
        ("Return on ad spend", ["spend", "revenue"]),
        ("Lead generation efficiency", ["spend", "leads"]),
        ("Booking acquisition cost", ["spend", "bookings"]),
        ("Lead-to-booking conversion", ["leads", "bookings"]),
        ("Click-through performance", ["impressions", "clicks"]),
        ("Channel comparison", ["channel", "spend", "revenue"]),
        ("Campaign trends", ["date", "spend", "revenue"]),
    ]
    capabilities = []
    for name, required in definitions:
        missing = [field for field in required if field not in mapped]
        capabilities.append({"name": name, "status": "ready" if not missing else "partial", "missing": missing, "optional_missing": []})
    ready = sum(item["status"] == "ready" for item in capabilities)
    return {"mode": "marketing", "ready": ready, "total": len(capabilities), "coverage_percent": round(100 * ready / len(capabilities), 1), "capabilities": capabilities}


def build_marketing_report(dataset: MarketingData, start_date: date | None = None,
                           end_date: date | None = None, channel_filter: str | None = None) -> dict[str, Any]:
    where = _where(dataset, start_date, end_date, channel_filter)
    cards: list[dict[str, Any]] = []
    limitations: list[str] = []

    for key, label, field, fmt in (
        ("spend", "Marketing spend", "spend", "currency"),
        ("revenue", "Attributed revenue", "revenue", "currency"),
        ("leads", "Generated leads", "leads", "integer"),
        ("bookings", "Attributed bookings", "bookings", "integer"),
    ):
        if field in dataset.mapping:
            cards.append({"key": key, "label": label, "value": _scalar(dataset, f"sum({_column(dataset, field)})", where), "format": fmt})

    ratio_cards = (
        ("roas", "Return on ad spend", "100.0 * sum({revenue}) / nullif(sum({spend}), 0)", ("revenue", "spend"), "percent"),
        ("cost_per_lead", "Cost per lead", "sum({spend}) / nullif(sum({leads}), 0)", ("spend", "leads"), "currency"),
        ("cost_per_booking", "Cost per booking", "sum({spend}) / nullif(sum({bookings}), 0)", ("spend", "bookings"), "currency"),
        ("lead_conversion", "Lead-to-booking conversion", "100.0 * sum({bookings}) / nullif(sum({leads}), 0)", ("bookings", "leads"), "percent"),
        ("ctr", "Click-through rate", "100.0 * sum({clicks}) / nullif(sum({impressions}), 0)", ("clicks", "impressions"), "percent"),
    )
    for key, label, template, required, fmt in ratio_cards:
        if set(required) <= set(dataset.mapping):
            expression = template.format(**{field: _column(dataset, field) for field in required})
            cards.append({"key": key, "label": label, "value": _scalar(dataset, expression, where), "format": fmt})

    rankings = []
    ranking_specs = (
        ("channel", "revenue", "Revenue by channel", "currency"),
        ("channel", "roas", "ROAS by channel", "percent"),
        ("campaign", "bookings", "Bookings by campaign", "integer"),
        ("platform", "spend", "Spend by platform", "currency"),
        ("destination", "revenue", "Revenue by destination", "currency"),
    )
    for dimension, metric, title, fmt in ranking_specs:
        if dimension not in dataset.mapping:
            continue
        expression = _metric_expression(dataset, metric)
        if not expression:
            continue
        d = _column(dataset, dimension)
        label = "ROAS" if metric == "roas" else MARKETING_FIELD_BY_KEY[metric].label
        result = dataset.query([(MARKETING_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=8, where=where)
        rankings.append({"key": f"{dimension}_{metric}", "title": title, "format": fmt, "result": result.to_dict()})

    trend = None
    if "date" in dataset.mapping and ("spend" in dataset.mapping or "revenue" in dataset.mapping):
        period = f"strftime({_date(dataset)}, '%Y-%m')"
        select = [("Month", period)]
        if "spend" in dataset.mapping:
            select.append(("Spend", f"sum({_column(dataset, 'spend')})"))
        if "revenue" in dataset.mapping:
            select.append(("Revenue", f"sum({_column(dataset, 'revenue')})"))
        result = dataset.query(select, period, "Month", descending=False, limit=100, where=where)
        trend = {"title": "Monthly marketing spend and attributed revenue", "result": result.to_dict()}
    else:
        limitations.append("Campaign trends require a mapped date plus spend or revenue.")

    if not cards:
        cards.append({"key": "rows", "label": "Campaign rows", "value": dataset.row_count, "format": "integer"})
    return {
        "analysis_mode": "marketing",
        "title": "Marketing performance report",
        "subtitle": f"Based on {dataset.row_count:,} campaign-performance rows",
        "cards": cards, "rankings": rankings, "trend": trend, "alerts": [], "limitations": limitations,
        "filter_options": _filter_options(dataset),
        "active_filters": {"start_date": start_date.isoformat() if start_date else None, "end_date": end_date.isoformat() if end_date else None, "status": channel_filter},
        "business_rules": {},
    }


@dataclass
class MarketingAnswer:
    summary: str
    result: QueryResult | None
    chart: dict[str, str]
    interpretation: dict[str, Any]
    clarification: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"summary": self.summary, "result": self.result.to_dict() if self.result else None, "chart": self.chart, "interpretation": self.interpretation, "clarification": self.clarification}


def answer_marketing(dataset: MarketingData, question: str) -> MarketingAnswer:
    q = normalize(question)
    dimension = next((key for key, terms in {
        "campaign": ("campaign",), "channel": ("channel", "source"), "platform": ("platform", "network"),
        "market": ("market", "country", "region"), "destination": ("destination", "package", "product"),
    }.items() if key in dataset.mapping and any(term in q for term in terms)), None)

    metric = None
    if any(term in q for term in ("roas", "return on ad spend", "return from advertising")):
        metric = "roas"
    elif any(term in q for term in ("cost per lead", "cpl", "lead acquisition cost")):
        metric = "cost_per_lead"
    elif any(term in q for term in ("cost per booking", "cost per acquisition", "cpa", "customer acquisition cost")):
        metric = "cost_per_booking"
    elif any(term in q for term in ("lead to booking", "lead conversion", "booking conversion")):
        metric = "lead_conversion"
    elif any(term in q for term in ("click through", "click-through", "ctr")):
        metric = "ctr"
    elif "spend" in q or "marketing cost" in q or "ad cost" in q:
        metric = "spend"
    elif "revenue" in q or "sales value" in q:
        metric = "revenue"
    elif "booking" in q or "conversion" in q:
        metric = "bookings"
    elif "lead" in q or "enquir" in q or "inquir" in q:
        metric = "leads"

    if not metric:
        return _unsupported("Try ‘ROAS by channel’, ‘cost per lead by campaign’, ‘lead-to-booking conversion’, or ‘revenue by destination’. ")
    expression = _metric_expression(dataset, metric)
    if not expression:
        return _unsupported(_metric_requirement(metric))
    label, fmt = _metric_label(metric)
    if dimension:
        d = _column(dataset, dimension)
        result = dataset.query([(MARKETING_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=10)
        return MarketingAnswer(f"{label} by {MARKETING_FIELD_BY_KEY[dimension].label.lower()}.", result, {"type": "bar", "x": result.columns[0], "y": label}, {"dimension": dimension, "metric": metric, "aggregation": "ratio" if metric in {"roas", "cost_per_lead", "cost_per_booking", "lead_conversion", "ctr"} else "sum", "format": fmt})
    result = dataset.query([(label, expression)], limit=1)
    value = result.rows[0][0] if result.rows else None
    summary = f"{label} is {_format_value(value, fmt)}." if value is not None else f"{label} is unavailable."
    return MarketingAnswer(summary, result, {"type": "none"}, {"metric": metric, "aggregation": "ratio" if metric in {"roas", "cost_per_lead", "cost_per_booking", "lead_conversion", "ctr"} else "sum", "format": fmt})


def _unsupported(clarification: str) -> MarketingAnswer:
    return MarketingAnswer("I couldn't map that question to a verified marketing metric.", None, {"type": "none"}, {"analysis_mode": "marketing", "supported": False}, clarification)


def _metric_expression(dataset: MarketingData, metric: str) -> str | None:
    if metric in MARKETING_FIELD_BY_KEY and metric in dataset.mapping:
        return f"sum({_column(dataset, metric)})"
    requirements = {
        "roas": ("revenue", "spend", "100.0 * sum({revenue}) / nullif(sum({spend}), 0)"),
        "cost_per_lead": ("spend", "leads", "sum({spend}) / nullif(sum({leads}), 0)"),
        "cost_per_booking": ("spend", "bookings", "sum({spend}) / nullif(sum({bookings}), 0)"),
        "lead_conversion": ("bookings", "leads", "100.0 * sum({bookings}) / nullif(sum({leads}), 0)"),
        "ctr": ("clicks", "impressions", "100.0 * sum({clicks}) / nullif(sum({impressions}), 0)"),
    }
    spec = requirements.get(metric)
    if not spec or not set(spec[:2]) <= set(dataset.mapping):
        return None
    return spec[2].format(**{field: _column(dataset, field) for field in spec[:2]})


def _metric_requirement(metric: str) -> str:
    return {
        "roas": "Map spend and attributed revenue to calculate ROAS.",
        "cost_per_lead": "Map spend and leads to calculate cost per lead.",
        "cost_per_booking": "Map spend and bookings to calculate acquisition cost.",
        "lead_conversion": "Map leads and bookings to calculate conversion.",
        "ctr": "Map impressions and clicks to calculate click-through rate.",
    }.get(metric, f"Map {metric.replace('_', ' ')} to answer this question.")


def _metric_label(metric: str) -> tuple[str, str]:
    return {
        "roas": ("Return on ad spend", "percent"),
        "cost_per_lead": ("Cost per lead", "currency"),
        "cost_per_booking": ("Cost per booking", "currency"),
        "lead_conversion": ("Lead-to-booking conversion", "percent"),
        "ctr": ("Click-through rate", "percent"),
        "spend": ("Marketing spend", "currency"),
        "revenue": ("Attributed revenue", "currency"),
        "bookings": ("Attributed bookings", "integer"),
        "leads": ("Generated leads", "integer"),
    }[metric]


def _format_value(value: Any, fmt: str) -> str:
    if fmt == "currency":
        return f"{value:,.2f}"
    if fmt == "percent":
        return f"{value:.1f}%"
    return f"{value:,.0f}"


def _column(dataset: MarketingData, key: str) -> str:
    return quote_identifier(dataset.mapping[key])


def _date(dataset: MarketingData) -> str:
    column = _column(dataset, "date")
    return f"coalesce(try_cast({column} AS TIMESTAMP), try_strptime(CAST({column} AS VARCHAR), '%Y-%m-%d'))"


def _scalar(dataset: MarketingData, expression: str, where=None):
    result = dataset.query([("value", expression)], limit=1, where=where)
    return result.rows[0][0] if result.rows else None


def _where(dataset: MarketingData, start_date: date | None, end_date: date | None, channel: str | None):
    clauses, parameters = [], []
    if start_date or end_date:
        if "date" not in dataset.mapping:
            raise ValueError("Date filters require a mapped campaign-date column.")
        parsed = _date(dataset)
        if start_date:
            clauses.append(f"CAST({parsed} AS DATE) >= ?")
            parameters.append(start_date)
        if end_date:
            clauses.append(f"CAST({parsed} AS DATE) <= ?")
            parameters.append(end_date)
    if channel:
        clauses.append(f"lower(CAST({_column(dataset, 'channel')} AS VARCHAR)) = lower(?)")
        parameters.append(channel)
    return (" AND ".join(clauses), parameters) if clauses else None


def _filter_options(dataset: MarketingData) -> dict[str, Any]:
    minimum = maximum = None
    if "date" in dataset.mapping:
        result = dataset.query([("Minimum", f"min({_date(dataset)})"), ("Maximum", f"max({_date(dataset)})")], limit=1)
        if result.rows:
            minimum, maximum = result.rows[0]
            minimum = str(minimum)[:10] if minimum else None
            maximum = str(maximum)[:10] if maximum else None
    return {"statuses": dataset.status_values(), "min_date": minimum, "max_date": maximum, "status_label": "Channel"}
