from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from .domain import FieldDefinition, normalize
from .engine import Dataset, QueryResult, quote_identifier


INVENTORY_FIELDS = (
    FieldDefinition("inventory_id", "Inventory ID", "dimension", ("allotment id", "capacity id", "stock id"), True),
    FieldDefinition("snapshot_date", "Snapshot date", "date", ("date", "reporting date", "inventory date"), True),
    FieldDefinition("product", "Product", "dimension", ("package", "service", "inventory item", "product name"), True),
    FieldDefinition("category", "Inventory category", "dimension", ("product category", "capacity type", "service type")),
    FieldDefinition("destination", "Destination", "dimension", ("location", "route", "tour destination")),
    FieldDefinition("supplier", "Supplier", "dimension", ("vendor", "provider", "hotel", "airline")),
    FieldDefinition("market", "Market", "dimension", ("source market", "country", "region")),
    FieldDefinition("status", "Inventory status", "dimension", ("allotment status", "capacity status", "stock status")),
    FieldDefinition("capacity_units", "Capacity units", "measure", ("capacity", "total units", "allotted units", "inventory units")),
    FieldDefinition("booked_units", "Booked units", "measure", ("sold units", "used units", "occupied units", "bookings")),
    FieldDefinition("committed_units", "Committed units", "measure", ("guaranteed units", "contracted units", "commitment units")),
    FieldDefinition("available_units", "Available units", "measure", ("remaining units", "unsold units", "open units")),
    FieldDefinition("released_units", "Released units", "measure", ("returned units", "release units")),
    FieldDefinition("expired_units", "Expired units", "measure", ("spoiled units", "lost units", "wasted units")),
    FieldDefinition("cancelled_units", "Cancelled units", "measure", ("cancellations", "cancelled bookings")),
    FieldDefinition("unit_cost", "Unit cost", "measure", ("cost per unit", "supplier unit cost", "buy rate")),
    FieldDefinition("selling_price", "Selling price", "measure", ("price per unit", "sell rate", "retail price")),
    FieldDefinition("revenue", "Revenue", "measure", ("sales revenue", "booking revenue", "inventory revenue")),
    FieldDefinition("commitment_cost", "Commitment cost", "measure", ("supplier commitment", "contracted cost", "guarantee cost")),
    FieldDefinition("release_deadline", "Release deadline", "date", ("release date", "cutoff date", "option date")),
)
INVENTORY_FIELD_BY_KEY = {field.key: field for field in INVENTORY_FIELDS}


def infer_inventory_mapping(columns: list[str]) -> dict[str, str]:
    normalized = {column: normalize(column) for column in columns}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for exact_only in (True, False):
        for field in INVENTORY_FIELDS:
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


class InventoryData(Dataset):
    def __init__(self, path: str, original_name: str, delete_file: bool = False):
        super().__init__(path, original_name, delete_file)
        self.mapping = infer_inventory_mapping(self.columns)
        self.business_rules = {}

    def profile(self) -> dict[str, Any]:
        profile = super().profile()
        profile["analysis_mode"] = "inventory"
        profile["semantic_fields"] = [
            {"key": field.key, "label": field.label, "required": field.required}
            for field in INVENTORY_FIELDS
        ]
        return profile

    def set_mapping(self, mapping: dict[str, str]) -> None:
        unknown = [field for field in mapping if field not in INVENTORY_FIELD_BY_KEY]
        if unknown:
            raise ValueError(f"Unknown inventory fields: {', '.join(unknown)}")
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
        result = self.query([("Inventory status", column)], group_by=column, order_by="Inventory status", descending=False, limit=100)
        return [str(row[0]) for row in result.rows if row[0] is not None]


def inventory_coverage(dataset: InventoryData) -> dict[str, Any]:
    mapped = set(dataset.mapping)
    definitions = [
        ("Capacity utilization", ["capacity_units", "booked_units"]),
        ("Available capacity", ["capacity_units", "booked_units"]),
        ("Expired capacity", ["expired_units", "capacity_units"]),
        ("Overbooking", ["booked_units", "capacity_units"]),
        ("Release exposure", ["snapshot_date", "release_deadline", "capacity_units", "booked_units"]),
        ("Supplier commitments", ["committed_units", "unit_cost"]),
        ("Revenue and contribution", ["revenue", "commitment_cost"]),
        ("Pricing", ["booked_units", "revenue"]),
        ("Capacity trends", ["snapshot_date", "capacity_units", "booked_units"]),
    ]
    capabilities = []
    for name, required in definitions:
        missing = [field for field in required if field not in mapped]
        if name == "Supplier commitments" and "commitment_cost" in mapped:
            missing = []
        if name == "Revenue and contribution" and "revenue" in mapped and (
            "commitment_cost" in mapped or {"committed_units", "unit_cost"} <= mapped
        ):
            missing = []
        capabilities.append({"name": name, "status": "ready" if not missing else "partial", "missing": missing, "optional_missing": []})
    ready = sum(item["status"] == "ready" for item in capabilities)
    return {"mode": "inventory", "ready": ready, "total": len(capabilities), "coverage_percent": round(100 * ready / len(capabilities), 1), "capabilities": capabilities}


def build_inventory_report(dataset: InventoryData, start_date: date | None = None,
                           end_date: date | None = None, status_filter: str | None = None) -> dict[str, Any]:
    where = _where(dataset, start_date, end_date, status_filter)
    cards = [{"key": "records", "label": "Inventory records", "value": _scalar(dataset, "count(*)", where), "format": "integer"}]
    limitations: list[str] = []
    if "product" in dataset.mapping:
        cards.append({"key": "products", "label": "Products represented", "value": _scalar(dataset, f"count(DISTINCT {_column(dataset, 'product')})", where), "format": "integer"})
    for key, label, metric, fmt in (
        ("capacity", "Capacity units", "capacity", "integer"),
        ("booked", "Booked units", "booked", "integer"),
        ("available", "Available units", "available", "integer"),
        ("utilization", "Capacity utilization", "utilization", "percent"),
        ("expired_rate", "Expired-capacity rate", "expired_rate", "percent"),
        ("overbooked", "Overbooked units", "overbooked", "integer"),
        ("release_risk", "Units due for release within 7 days", "release_risk", "integer"),
        ("commitment_cost", "Supplier commitment cost", "commitment_cost", "currency"),
        ("revenue", "Inventory revenue", "revenue", "currency"),
        ("margin_contribution", "Revenue less commitment cost", "margin_contribution", "currency"),
    ):
        expression = _metric_expression(dataset, metric)
        if expression:
            cards.append({"key": key, "label": label, "value": _scalar(dataset, expression, where), "format": fmt})

    rankings = []
    for dimension, metric, title, fmt in (
        ("product", "utilization", "Capacity utilization by product", "percent"),
        ("product", "available", "Available units by product", "integer"),
        ("product", "expired_rate", "Expired-capacity rate by product", "percent"),
        ("product", "margin_contribution", "Margin contribution by product", "currency"),
        ("supplier", "commitment_cost", "Commitment cost by supplier", "currency"),
        ("destination", "utilization", "Utilization by destination", "percent"),
        ("category", "available", "Available units by category", "integer"),
    ):
        if dimension not in dataset.mapping:
            continue
        expression = _metric_expression(dataset, metric)
        if not expression:
            continue
        d = _column(dataset, dimension)
        label = _metric_label(metric)[0]
        result = dataset.query([(INVENTORY_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=8, where=where)
        rankings.append({"key": f"{dimension}_{metric}", "title": title, "format": fmt, "result": result.to_dict()})

    trend = None
    if "snapshot_date" in dataset.mapping and {"capacity_units", "booked_units"} <= set(dataset.mapping):
        period = f"strftime({_date(dataset, 'snapshot_date')}, '%Y-%m')"
        select = [
            ("Month", period),
            ("Capacity units", f"sum({_column(dataset, 'capacity_units')})"),
            ("Booked units", f"sum({_column(dataset, 'booked_units')})"),
        ]
        available = _metric_expression(dataset, "available")
        if available:
            select.append(("Available units", available))
        result = dataset.query(select, period, "Month", descending=False, limit=100, where=where)
        trend = {"title": "Monthly capacity, bookings, and availability", "result": result.to_dict()}
    else:
        limitations.append("Capacity trends require snapshot date, capacity units, and booked units.")

    return {
        "analysis_mode": "inventory", "title": "Inventory and capacity report",
        "subtitle": f"Based on {cards[0]['value'] or 0:,} filtered inventory records",
        "cards": cards, "rankings": rankings, "trend": trend, "alerts": [], "limitations": limitations,
        "filter_options": _filter_options(dataset),
        "active_filters": {"start_date": start_date.isoformat() if start_date else None, "end_date": end_date.isoformat() if end_date else None, "status": status_filter},
        "business_rules": {},
    }


@dataclass
class InventoryAnswer:
    summary: str
    result: QueryResult | None
    chart: dict[str, str]
    interpretation: dict[str, Any]
    clarification: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"summary": self.summary, "result": self.result.to_dict() if self.result else None, "chart": self.chart, "interpretation": self.interpretation, "clarification": self.clarification}


def answer_inventory(dataset: InventoryData, question: str) -> InventoryAnswer:
    q = normalize(question)
    dimension = next((key for key, terms in {
        "product": ("product", "package", "inventory item", "service"),
        "category": ("category", "capacity type", "service type"),
        "destination": ("destination", "route", "location"),
        "supplier": ("supplier", "vendor", "provider"),
        "market": ("market", "country", "region"),
        "status": ("status", "inventory status", "allotment status"),
    }.items() if key in dataset.mapping and any(term in q for term in terms)), None)

    metric = None
    if any(term in q for term in ("utilization", "occupancy", "sell through", "sell-through", "used capacity")):
        metric = "utilization"
    elif any(term in q for term in ("available", "unsold", "unused", "remaining capacity", "open units")):
        metric = "available"
    elif any(term in q for term in ("expired", "spoilage", "wasted capacity", "lost units")):
        metric = "expired_rate" if "rate" in q or "percentage" in q else "expired"
    elif any(term in q for term in ("overbook", "oversold")):
        metric = "overbooked"
    elif any(term in q for term in ("release deadline", "due for release", "release risk", "release soon", "return to supplier")):
        metric = "release_risk"
    elif any(term in q for term in ("commitment", "guarantee cost", "contracted cost")):
        metric = "commitment_cost"
    elif any(term in q for term in ("margin", "contribution", "revenue less commitment")):
        metric = "margin_contribution"
    elif any(term in q for term in ("revenue", "sales value")):
        metric = "revenue"
    elif any(term in q for term in ("average price", "selling price", "price per unit")):
        metric = "average_price"
    elif any(term in q for term in ("cost per booked", "cost per unit sold")):
        metric = "cost_per_booked"
    elif any(term in q for term in ("booked units", "sold units", "bookings", "units sold")):
        metric = "booked"
    elif any(term in q for term in ("total capacity", "capacity units", "allotment size")):
        metric = "capacity"

    if not metric:
        return _unsupported("Try ‘capacity utilization by product’, ‘available units by product’, ‘units due for release’, ‘commitment cost by supplier’, or ‘expired-capacity rate’.")
    expression = _metric_expression(dataset, metric)
    if not expression:
        return _unsupported(_metric_requirement(metric))
    label, fmt = _metric_label(metric)
    if dimension:
        d = _column(dataset, dimension)
        descending = not (metric == "utilization" and any(term in q for term in ("lowest", "least", "worst", "underutilized")))
        result = dataset.query([(INVENTORY_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, descending=descending, limit=10)
        return InventoryAnswer(f"{label} by {INVENTORY_FIELD_BY_KEY[dimension].label.lower()}.", result, {"type": "bar", "x": result.columns[0], "y": label}, {"dimension": dimension, "metric": metric, "aggregation": _aggregation(metric), "format": fmt})
    result = dataset.query([(label, expression)], limit=1)
    value = result.rows[0][0] if result.rows else None
    summary = f"{label} is {_format_value(value, fmt)}." if value is not None else f"{label} is unavailable."
    return InventoryAnswer(summary, result, {"type": "none"}, {"metric": metric, "aggregation": _aggregation(metric), "format": fmt})


def _unsupported(clarification: str) -> InventoryAnswer:
    return InventoryAnswer("I couldn't map that question to a verified inventory metric.", None, {"type": "none"}, {"analysis_mode": "inventory", "supported": False}, clarification)


def _available_row(dataset: InventoryData) -> str | None:
    if "available_units" in dataset.mapping:
        return f"coalesce({_column(dataset, 'available_units')}, 0)"
    if {"capacity_units", "booked_units"} <= set(dataset.mapping):
        return f"greatest(coalesce({_column(dataset, 'capacity_units')}, 0) - coalesce({_column(dataset, 'booked_units')}, 0), 0)"
    return None


def _commitment_row(dataset: InventoryData) -> str | None:
    if "commitment_cost" in dataset.mapping:
        return f"coalesce({_column(dataset, 'commitment_cost')}, 0)"
    if {"committed_units", "unit_cost"} <= set(dataset.mapping):
        return f"coalesce({_column(dataset, 'committed_units')}, 0) * coalesce({_column(dataset, 'unit_cost')}, 0)"
    return None


def _metric_expression(dataset: InventoryData, metric: str) -> str | None:
    available = _available_row(dataset)
    commitment = _commitment_row(dataset)
    if metric == "capacity" and "capacity_units" in dataset.mapping:
        return f"sum({_column(dataset, 'capacity_units')})"
    if metric == "booked" and "booked_units" in dataset.mapping:
        return f"sum({_column(dataset, 'booked_units')})"
    if metric == "available" and available:
        return f"sum({available})"
    if metric == "utilization" and {"capacity_units", "booked_units"} <= set(dataset.mapping):
        return f"100.0 * sum({_column(dataset, 'booked_units')}) / nullif(sum({_column(dataset, 'capacity_units')}), 0)"
    if metric == "expired" and "expired_units" in dataset.mapping:
        return f"sum({_column(dataset, 'expired_units')})"
    if metric == "expired_rate" and {"expired_units", "capacity_units"} <= set(dataset.mapping):
        return f"100.0 * sum({_column(dataset, 'expired_units')}) / nullif(sum({_column(dataset, 'capacity_units')}), 0)"
    if metric == "overbooked" and {"capacity_units", "booked_units"} <= set(dataset.mapping):
        return f"sum(greatest(coalesce({_column(dataset, 'booked_units')}, 0) - coalesce({_column(dataset, 'capacity_units')}, 0), 0))"
    if metric == "release_risk" and available and {"snapshot_date", "release_deadline"} <= set(dataset.mapping):
        return f"sum(CASE WHEN date_diff('day', {_date(dataset, 'snapshot_date')}, {_date(dataset, 'release_deadline')}) BETWEEN 0 AND 7 THEN {available} ELSE 0 END)"
    if metric == "commitment_cost" and commitment:
        return f"sum({commitment})"
    if metric == "revenue" and "revenue" in dataset.mapping:
        return f"sum({_column(dataset, 'revenue')})"
    if metric == "margin_contribution" and "revenue" in dataset.mapping and commitment:
        return f"sum({_column(dataset, 'revenue')}) - sum({commitment})"
    if metric == "average_price" and {"revenue", "booked_units"} <= set(dataset.mapping):
        return f"sum({_column(dataset, 'revenue')}) / nullif(sum({_column(dataset, 'booked_units')}), 0)"
    if metric == "average_price" and "selling_price" in dataset.mapping:
        return f"avg({_column(dataset, 'selling_price')})"
    if metric == "cost_per_booked" and commitment and "booked_units" in dataset.mapping:
        return f"sum({commitment}) / nullif(sum({_column(dataset, 'booked_units')}), 0)"
    return None


def _metric_requirement(metric: str) -> str:
    return {
        "capacity": "Map capacity units.", "booked": "Map booked units.",
        "available": "Map available units, or both capacity and booked units.",
        "utilization": "Map capacity units and booked units.",
        "expired": "Map expired units.", "expired_rate": "Map expired units and capacity units.",
        "overbooked": "Map capacity units and booked units.",
        "release_risk": "Map snapshot date, release deadline, and available capacity fields.",
        "commitment_cost": "Map commitment cost, or committed units and unit cost.",
        "revenue": "Map revenue.", "margin_contribution": "Map revenue and commitment cost.",
        "average_price": "Map revenue and booked units, or selling price.",
        "cost_per_booked": "Map booked units and commitment cost.",
    }.get(metric, "Map the required inventory fields.")


def _metric_label(metric: str) -> tuple[str, str]:
    return {
        "capacity": ("Capacity units", "integer"), "booked": ("Booked units", "integer"),
        "available": ("Available units", "integer"), "utilization": ("Capacity utilization", "percent"),
        "expired": ("Expired units", "integer"), "expired_rate": ("Expired-capacity rate", "percent"),
        "overbooked": ("Overbooked units", "integer"), "release_risk": ("Units due for release within 7 days", "integer"),
        "commitment_cost": ("Supplier commitment cost", "currency"), "revenue": ("Inventory revenue", "currency"),
        "margin_contribution": ("Revenue less commitment cost", "currency"), "average_price": ("Average selling price", "currency"),
        "cost_per_booked": ("Commitment cost per booked unit", "currency"),
    }[metric]


def _aggregation(metric: str) -> str:
    if metric in {"utilization", "expired_rate"}:
        return "rate"
    if metric in {"average_price", "cost_per_booked"}:
        return "average"
    return "sum"


def _format_value(value: Any, fmt: str) -> str:
    if fmt == "currency":
        return f"{value:,.2f}"
    if fmt == "percent":
        return f"{value:.1f}%"
    if fmt == "number":
        return f"{value:,.1f}"
    return f"{value:,.0f}"


def _column(dataset: InventoryData, key: str) -> str:
    return quote_identifier(dataset.mapping[key])


def _date(dataset: InventoryData, key: str) -> str:
    column = _column(dataset, key)
    return f"coalesce(try_cast({column} AS TIMESTAMP), try_strptime(CAST({column} AS VARCHAR), '%Y-%m-%d'))"


def _scalar(dataset: InventoryData, expression: str, where=None):
    result = dataset.query([("value", expression)], limit=1, where=where)
    return result.rows[0][0] if result.rows else None


def _where(dataset: InventoryData, start_date: date | None, end_date: date | None, status: str | None):
    clauses, parameters = [], []
    if start_date or end_date:
        if "snapshot_date" not in dataset.mapping:
            raise ValueError("Date filters require a mapped snapshot-date column.")
        parsed = _date(dataset, "snapshot_date")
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


def _filter_options(dataset: InventoryData) -> dict[str, Any]:
    minimum = maximum = None
    if "snapshot_date" in dataset.mapping:
        result = dataset.query([("Minimum", f"min({_date(dataset, 'snapshot_date')})"), ("Maximum", f"max({_date(dataset, 'snapshot_date')})")], limit=1)
        if result.rows:
            minimum, maximum = result.rows[0]
            minimum = str(minimum)[:10] if minimum else None
            maximum = str(maximum)[:10] if maximum else None
    return {"statuses": dataset.status_values(), "min_date": minimum, "max_date": maximum, "status_label": "Inventory status"}
