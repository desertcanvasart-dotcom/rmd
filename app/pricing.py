from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from .domain import FieldDefinition, normalize
from .engine import Dataset, QueryResult, quote_identifier


PRICING_FIELDS = (
    FieldDefinition("pricing_id", "Pricing record ID", "dimension", ("quote id", "rate id", "record id"), True),
    FieldDefinition("date", "Date", "date", ("pricing date", "quote date", "booking date"), True),
    FieldDefinition("product", "Product", "dimension", ("package", "service", "tour", "product name"), True),
    FieldDefinition("category", "Category", "dimension", ("product category", "package type", "service type")),
    FieldDefinition("destination", "Destination", "dimension", ("location", "route", "tour destination")),
    FieldDefinition("market", "Market", "dimension", ("source market", "country", "region")),
    FieldDefinition("channel", "Sales channel", "dimension", ("booking channel", "source", "distribution channel")),
    FieldDefinition("customer_segment", "Customer segment", "dimension", ("segment", "traveller segment", "customer type")),
    FieldDefinition("booking_status", "Booking status", "dimension", ("status", "quote status", "reservation status")),
    FieldDefinition("list_price", "List price", "measure", ("rack rate", "published price", "base price")),
    FieldDefinition("quoted_price", "Quoted price", "measure", ("offer price", "quote price")),
    FieldDefinition("selling_price", "Selling price", "measure", ("realized price", "sold price", "net price")),
    FieldDefinition("discount_amount", "Discount amount", "measure", ("discount", "markdown amount")),
    FieldDefinition("units", "Units sold", "measure", ("passengers", "pax", "quantity", "room nights")),
    FieldDefinition("capacity_units", "Capacity units", "measure", ("available capacity", "total capacity", "inventory units")),
    FieldDefinition("revenue", "Revenue", "measure", ("sales revenue", "booking revenue", "net revenue")),
    FieldDefinition("variable_cost", "Variable cost", "measure", ("direct cost", "supplier cost", "cost of sales")),
    FieldDefinition("net_profit", "Net profit", "measure", ("contribution", "gross profit", "margin contribution")),
    FieldDefinition("competitor_price", "Competitor price", "measure", ("market price", "benchmark price", "competitive rate")),
    FieldDefinition("booking_lead_days", "Booking lead days", "measure", ("lead time", "days before travel", "advance purchase days")),
)
PRICING_FIELD_BY_KEY = {field.key: field for field in PRICING_FIELDS}


def infer_pricing_mapping(columns: list[str]) -> dict[str, str]:
    normalized = {column: normalize(column) for column in columns}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for exact_only in (True, False):
        for field in PRICING_FIELDS:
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


class PricingData(Dataset):
    def __init__(self, path: str, original_name: str, delete_file: bool = False):
        super().__init__(path, original_name, delete_file)
        self.mapping = infer_pricing_mapping(self.columns)
        self.business_rules = self._infer_rules()

    def _infer_rules(self) -> dict[str, list[str]]:
        values = self.status_values()
        return {
            "confirmed_statuses": [v for v in values if any(t in v.lower() for t in ("confirmed", "booked", "won", "completed", "paid"))],
            "cancelled_statuses": [v for v in values if any(t in v.lower() for t in ("cancelled", "canceled", "lost", "declined", "expired"))],
        }

    def profile(self) -> dict[str, Any]:
        profile = super().profile()
        profile["analysis_mode"] = "pricing"
        profile["semantic_fields"] = [{"key": f.key, "label": f.label, "required": f.required} for f in PRICING_FIELDS]
        return profile

    def set_mapping(self, mapping: dict[str, str]) -> None:
        unknown = [field for field in mapping if field not in PRICING_FIELD_BY_KEY]
        if unknown:
            raise ValueError(f"Unknown pricing fields: {', '.join(unknown)}")
        invalid = [column for column in mapping.values() if column not in self.columns]
        if invalid:
            raise ValueError(f"Unknown source columns: {', '.join(invalid)}")
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("Each source column can only be mapped once.")
        self.mapping = dict(mapping)
        self.business_rules = self._infer_rules()

    def status_values(self) -> list[str]:
        if "booking_status" not in self.mapping:
            return []
        column = _column(self, "booking_status")
        result = self.query([("Booking status", column)], group_by=column, order_by="Booking status", descending=False, limit=100)
        return [str(row[0]) for row in result.rows if row[0] is not None]


def pricing_coverage(dataset: PricingData) -> dict[str, Any]:
    mapped = set(dataset.mapping)
    definitions = [
        ("Price realization", ["list_price", "selling_price", "units"]),
        ("Pricing leakage", ["list_price", "selling_price", "units"]),
        ("Revenue", ["revenue"]),
        ("Margin contribution", ["revenue", "variable_cost"]),
        ("Capacity yield", ["revenue", "capacity_units"]),
        ("Competitive position", ["selling_price", "competitor_price", "units"]),
        ("Cancellation performance", ["booking_status"]),
        ("Booking lead time", ["booking_lead_days"]),
        ("Pricing trends", ["date", "list_price", "selling_price", "units"]),
    ]
    capabilities = []
    for name, required in definitions:
        missing = [field for field in required if field not in mapped]
        if name == "Margin contribution" and "net_profit" in mapped:
            missing = []
        capabilities.append({"name": name, "status": "ready" if not missing else "partial", "missing": missing, "optional_missing": []})
    ready = sum(item["status"] == "ready" for item in capabilities)
    return {"mode": "pricing", "ready": ready, "total": len(capabilities), "coverage_percent": round(100 * ready / len(capabilities), 1), "capabilities": capabilities}


def build_pricing_report(dataset: PricingData, start_date: date | None = None,
                         end_date: date | None = None, status_filter: str | None = None) -> dict[str, Any]:
    where = _where(dataset, start_date, end_date, status_filter)
    cards = [{"key": "records", "label": "Pricing records", "value": _scalar(dataset, "count(*)", where), "format": "integer"}]
    limitations: list[str] = []
    if "product" in dataset.mapping:
        cards.append({"key": "products", "label": "Products represented", "value": _scalar(dataset, f"count(DISTINCT {_column(dataset, 'product')})", where), "format": "integer"})
    for key, label, metric, fmt in (
        ("units", "Units sold", "units", "integer"), ("revenue", "Revenue", "revenue", "currency"),
        ("average_selling_price", "Average selling price", "average_selling_price", "currency"),
        ("price_realization", "Price realization", "price_realization", "percent"),
        ("pricing_leakage", "Pricing leakage", "pricing_leakage", "currency"),
        ("discount_rate", "Weighted discount rate", "discount_rate", "percent"),
        ("margin_contribution", "Margin contribution", "margin_contribution", "currency"),
        ("profit_margin", "Profit margin", "profit_margin", "percent"),
        ("yield_per_capacity", "Revenue per capacity unit", "yield_per_capacity", "currency"),
        ("competitor_gap", "Price versus competitor", "competitor_gap", "percent"),
        ("cancellation_rate", "Cancellation rate", "cancellation_rate", "percent"),
        ("booking_lead_days", "Average booking lead time", "booking_lead_days", "number"),
    ):
        expression = _metric_expression(dataset, metric)
        if expression:
            cards.append({"key": key, "label": label, "value": _scalar(dataset, expression, where), "format": fmt})

    rankings = []
    for dimension, metric, title, fmt in (
        ("product", "discount_rate", "Discount rate by product", "percent"),
        ("product", "pricing_leakage", "Pricing leakage by product", "currency"),
        ("product", "average_selling_price", "Average selling price by product", "currency"),
        ("product", "yield_per_capacity", "Capacity yield by product", "currency"),
        ("product", "profit_margin", "Profit margin by product", "percent"),
        ("channel", "pricing_leakage", "Pricing leakage by channel", "currency"),
        ("customer_segment", "discount_rate", "Discount rate by customer segment", "percent"),
        ("market", "competitor_gap", "Price position by market", "percent"),
        ("destination", "revenue", "Revenue by destination", "currency"),
    ):
        if dimension not in dataset.mapping:
            continue
        expression = _metric_expression(dataset, metric)
        if not expression:
            continue
        d = _column(dataset, dimension)
        label = _metric_label(metric)[0]
        result = dataset.query([(PRICING_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=8, where=where)
        rankings.append({"key": f"{dimension}_{metric}", "title": title, "format": fmt, "result": result.to_dict()})

    trend = None
    if "date" in dataset.mapping and _selling_value_row(dataset) and _list_value_row(dataset):
        period = f"strftime({_date(dataset, 'date')}, '%Y-%m')"
        select = [("Month", period), ("List value", f"sum({_list_value_row(dataset)})"), ("Realized selling value", f"sum({_selling_value_row(dataset)})")]
        revenue = _metric_expression(dataset, "revenue")
        if revenue:
            select.append(("Revenue", revenue))
        result = dataset.query(select, period, "Month", descending=False, limit=100, where=where)
        trend = {"title": "Monthly list value, realized selling value, and revenue", "result": result.to_dict()}
    else:
        limitations.append("Pricing trends require date, list price, selling price, and units.")

    return {
        "analysis_mode": "pricing", "title": "Pricing and yield report",
        "subtitle": f"Based on {cards[0]['value'] or 0:,} filtered pricing records",
        "cards": cards, "rankings": rankings, "trend": trend, "alerts": [], "limitations": limitations,
        "filter_options": _filter_options(dataset),
        "active_filters": {"start_date": start_date.isoformat() if start_date else None, "end_date": end_date.isoformat() if end_date else None, "status": status_filter},
        "business_rules": dataset.business_rules,
    }


@dataclass
class PricingAnswer:
    summary: str
    result: QueryResult | None
    chart: dict[str, str]
    interpretation: dict[str, Any]
    clarification: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"summary": self.summary, "result": self.result.to_dict() if self.result else None, "chart": self.chart, "interpretation": self.interpretation, "clarification": self.clarification}


def answer_pricing(dataset: PricingData, question: str) -> PricingAnswer:
    q = normalize(question)
    dimension = next((key for key, terms in {
        "product": ("product", "package", "tour", "service"), "category": ("category", "package type"),
        "destination": ("destination", "route", "location"), "market": ("market", "country", "region"),
        "channel": ("channel", "source", "distribution"), "customer_segment": ("segment", "customer type", "traveller type"),
        "booking_status": ("status", "booking status", "quote status"),
    }.items() if key in dataset.mapping and any(term in q for term in terms)), None)

    metric = None
    if any(term in q for term in ("pricing leakage", "revenue leakage", "discount amount", "markdown amount")):
        metric = "pricing_leakage"
    elif any(term in q for term in ("price realization", "realisation", "list price captured")):
        metric = "price_realization"
    elif any(term in q for term in ("discount", "markdown")):
        metric = "discount_rate"
    elif any(term in q for term in ("average selling price", "realized price", "realised price", "average price")):
        metric = "average_selling_price"
    elif any(term in q for term in ("yield", "revenue per capacity")):
        metric = "yield_per_capacity"
    elif any(term in q for term in ("competitor", "underpriced", "overpriced", "price gap", "market price")):
        metric = "competitor_gap"
    elif any(term in q for term in ("cancellation", "cancelled", "canceled")):
        metric = "cancellation_rate"
    elif any(term in q for term in ("lead time", "days before", "advance purchase")):
        metric = "booking_lead_days"
    elif any(term in q for term in ("profit margin", "margin rate", "margin percentage")):
        metric = "profit_margin"
    elif any(term in q for term in ("margin contribution", "contribution", "profit amount")):
        metric = "margin_contribution"
    elif any(term in q for term in ("revenue", "sales value")):
        metric = "revenue"
    elif any(term in q for term in ("units", "volume", "passengers", "pax")):
        metric = "units"

    if not metric:
        return _unsupported("Try ‘discount rate by product’, ‘pricing leakage by channel’, ‘capacity yield by product’, ‘price versus competitor by market’, or ‘profit margin by product’. ")
    expression = _metric_expression(dataset, metric)
    if not expression:
        return _unsupported(_metric_requirement(metric))
    label, fmt = _metric_label(metric)
    if dimension:
        d = _column(dataset, dimension)
        ascending = any(term in q for term in ("lowest", "least", "worst", "underpriced", "lower"))
        result = dataset.query([(PRICING_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, descending=not ascending, limit=10)
        return PricingAnswer(f"{label} by {PRICING_FIELD_BY_KEY[dimension].label.lower()}.", result, {"type": "bar", "x": result.columns[0], "y": label}, {"dimension": dimension, "metric": metric, "aggregation": _aggregation(metric), "format": fmt})
    result = dataset.query([(label, expression)], limit=1)
    value = result.rows[0][0] if result.rows else None
    summary = f"{label} is {_format_value(value, fmt)}." if value is not None else f"{label} is unavailable."
    return PricingAnswer(summary, result, {"type": "none"}, {"metric": metric, "aggregation": _aggregation(metric), "format": fmt})


def _unsupported(clarification: str) -> PricingAnswer:
    return PricingAnswer("I couldn't map that question to a verified pricing metric.", None, {"type": "none"}, {"analysis_mode": "pricing", "supported": False}, clarification)


def _units_row(dataset: PricingData) -> str | None:
    return f"coalesce({_column(dataset, 'units')}, 0)" if "units" in dataset.mapping else None


def _list_value_row(dataset: PricingData) -> str | None:
    units = _units_row(dataset)
    return f"coalesce({_column(dataset, 'list_price')}, 0) * {units}" if units and "list_price" in dataset.mapping else None


def _selling_value_row(dataset: PricingData) -> str | None:
    units = _units_row(dataset)
    price_key = "selling_price" if "selling_price" in dataset.mapping else "quoted_price" if "quoted_price" in dataset.mapping else None
    return f"coalesce({_column(dataset, price_key)}, 0) * {units}" if units and price_key else None


def _revenue_row(dataset: PricingData) -> str | None:
    return f"coalesce({_column(dataset, 'revenue')}, 0)" if "revenue" in dataset.mapping else _selling_value_row(dataset)


def _profit_row(dataset: PricingData) -> str | None:
    if "net_profit" in dataset.mapping:
        return f"coalesce({_column(dataset, 'net_profit')}, 0)"
    revenue = _revenue_row(dataset)
    if revenue and "variable_cost" in dataset.mapping:
        return f"({revenue}) - coalesce({_column(dataset, 'variable_cost')}, 0)"
    return None


def _status_condition(dataset: PricingData, statuses: list[str]) -> str | None:
    if not statuses or "booking_status" not in dataset.mapping:
        return None
    values = ", ".join("'" + value.replace("'", "''").lower() + "'" for value in statuses)
    return f"lower(CAST({_column(dataset, 'booking_status')} AS VARCHAR)) IN ({values})"


def _metric_expression(dataset: PricingData, metric: str) -> str | None:
    units, list_value, selling_value = _units_row(dataset), _list_value_row(dataset), _selling_value_row(dataset)
    revenue, profit = _revenue_row(dataset), _profit_row(dataset)
    if metric == "units" and units:
        return f"sum({units})"
    if metric == "revenue" and revenue:
        return f"sum({revenue})"
    if metric == "average_selling_price" and selling_value and units:
        return f"sum({selling_value}) / nullif(sum({units}), 0)"
    if metric == "price_realization" and list_value and selling_value:
        return f"100.0 * sum({selling_value}) / nullif(sum({list_value}), 0)"
    if metric == "pricing_leakage" and list_value and selling_value:
        return f"sum({list_value}) - sum({selling_value})"
    if metric == "discount_rate" and list_value and selling_value:
        return f"100.0 * (sum({list_value}) - sum({selling_value})) / nullif(sum({list_value}), 0)"
    if metric == "margin_contribution" and profit:
        return f"sum({profit})"
    if metric == "profit_margin" and profit and revenue:
        return f"100.0 * sum({profit}) / nullif(sum({revenue}), 0)"
    if metric == "yield_per_capacity" and revenue and "capacity_units" in dataset.mapping:
        return f"sum({revenue}) / nullif(sum({_column(dataset, 'capacity_units')}), 0)"
    if metric == "competitor_gap" and selling_value and units and "competitor_price" in dataset.mapping:
        competitor = f"coalesce({_column(dataset, 'competitor_price')}, 0) * {units}"
        return f"100.0 * (sum({selling_value}) - sum({competitor})) / nullif(sum({competitor}), 0)"
    if metric == "cancellation_rate":
        cancelled = _status_condition(dataset, dataset.business_rules.get("cancelled_statuses", []))
        if cancelled:
            return f"100.0 * sum(CASE WHEN {cancelled} THEN 1 ELSE 0 END) / nullif(count(*), 0)"
    if metric == "booking_lead_days" and "booking_lead_days" in dataset.mapping:
        return f"avg({_column(dataset, 'booking_lead_days')})"
    return None


def _metric_requirement(metric: str) -> str:
    return {
        "units": "Map units sold.", "revenue": "Map revenue, or selling price and units.",
        "average_selling_price": "Map selling price and units.",
        "price_realization": "Map list price, selling price, and units.",
        "pricing_leakage": "Map list price, selling price, and units.",
        "discount_rate": "Map list price, selling price, and units.",
        "margin_contribution": "Map net profit, or revenue and variable cost.",
        "profit_margin": "Map revenue and net profit, or revenue and variable cost.",
        "yield_per_capacity": "Map revenue and capacity units.",
        "competitor_gap": "Map selling price, competitor price, and units.",
        "cancellation_rate": "Map booking status with recognizable cancelled values.",
        "booking_lead_days": "Map booking lead days.",
    }.get(metric, "Map the required pricing fields.")


def _metric_label(metric: str) -> tuple[str, str]:
    return {
        "units": ("Units sold", "integer"), "revenue": ("Revenue", "currency"),
        "average_selling_price": ("Average selling price", "currency"),
        "price_realization": ("Price realization", "percent"), "pricing_leakage": ("Pricing leakage", "currency"),
        "discount_rate": ("Weighted discount rate", "percent"), "margin_contribution": ("Margin contribution", "currency"),
        "profit_margin": ("Profit margin", "percent"), "yield_per_capacity": ("Revenue per capacity unit", "currency"),
        "competitor_gap": ("Price versus competitor", "percent"), "cancellation_rate": ("Cancellation rate", "percent"),
        "booking_lead_days": ("Average booking lead time", "number"),
    }[metric]


def _aggregation(metric: str) -> str:
    if metric in {"price_realization", "discount_rate", "profit_margin", "competitor_gap", "cancellation_rate"}:
        return "rate"
    if metric in {"average_selling_price", "yield_per_capacity", "booking_lead_days"}:
        return "average"
    return "sum"


def _format_value(value: Any, fmt: str) -> str:
    if fmt == "currency": return f"{value:,.2f}"
    if fmt == "percent": return f"{value:.1f}%"
    if fmt == "number": return f"{value:,.1f}"
    return f"{value:,.0f}"


def _column(dataset: PricingData, key: str) -> str:
    return quote_identifier(dataset.mapping[key])


def _date(dataset: PricingData, key: str) -> str:
    column = _column(dataset, key)
    return f"coalesce(try_cast({column} AS TIMESTAMP), try_strptime(CAST({column} AS VARCHAR), '%Y-%m-%d'))"


def _scalar(dataset: PricingData, expression: str, where=None):
    result = dataset.query([("value", expression)], limit=1, where=where)
    return result.rows[0][0] if result.rows else None


def _where(dataset: PricingData, start_date: date | None, end_date: date | None, status: str | None):
    clauses, parameters = [], []
    if start_date or end_date:
        if "date" not in dataset.mapping:
            raise ValueError("Date filters require a mapped date column.")
        parsed = _date(dataset, "date")
        if start_date:
            clauses.append(f"CAST({parsed} AS DATE) >= ?"); parameters.append(start_date)
        if end_date:
            clauses.append(f"CAST({parsed} AS DATE) <= ?"); parameters.append(end_date)
    if status:
        if "booking_status" not in dataset.mapping:
            raise ValueError("Status filters require a mapped booking-status column.")
        clauses.append(f"lower(CAST({_column(dataset, 'booking_status')} AS VARCHAR)) = lower(?)"); parameters.append(status)
    return (" AND ".join(clauses), parameters) if clauses else None


def _filter_options(dataset: PricingData) -> dict[str, Any]:
    minimum = maximum = None
    if "date" in dataset.mapping:
        result = dataset.query([("Minimum", f"min({_date(dataset, 'date')})"), ("Maximum", f"max({_date(dataset, 'date')})")], limit=1)
        if result.rows:
            minimum, maximum = result.rows[0]
            minimum = str(minimum)[:10] if minimum else None
            maximum = str(maximum)[:10] if maximum else None
    return {"statuses": dataset.status_values(), "min_date": minimum, "max_date": maximum, "status_label": "Booking status"}
