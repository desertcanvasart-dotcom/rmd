from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from .domain import FieldDefinition, normalize
from .engine import Dataset, QueryResult, quote_identifier


SUPPLIER_FIELDS = (
    FieldDefinition("transaction_id", "Transaction ID", "dimension", ("purchase id", "invoice id", "order id", "procurement id"), True),
    FieldDefinition("date", "Transaction date", "date", ("purchase date", "invoice date", "order date"), True),
    FieldDefinition("supplier", "Supplier", "dimension", ("vendor", "supplier name", "vendor name"), True),
    FieldDefinition("category", "Purchase category", "dimension", ("supplier category", "expense category", "cost category")),
    FieldDefinition("service_type", "Service type", "dimension", ("service", "product type", "component")),
    FieldDefinition("destination", "Destination", "dimension", ("package", "tour", "product", "trip")),
    FieldDefinition("market", "Market", "dimension", ("country", "region", "source market")),
    FieldDefinition("contract_status", "Contract status", "dimension", ("agreement status", "supplier status")),
    FieldDefinition("payment_status", "Payment status", "dimension", ("invoice status", "payable status", "paid status")),
    FieldDefinition("purchase_amount", "Purchase amount", "measure", ("supplier cost", "spend", "cost", "invoice amount", "purchase value")),
    FieldDefinition("units", "Units purchased", "measure", ("quantity", "units", "room nights", "seats", "services")),
    FieldDefinition("revenue_supported", "Revenue supported", "measure", ("linked revenue", "booking revenue", "revenue")),
    FieldDefinition("cancellations", "Cancellations", "measure", ("cancelled units", "supplier cancellations")),
    FieldDefinition("service_failures", "Service failures", "measure", ("failures", "incidents", "quality failures")),
    FieldDefinition("late_deliveries", "Late deliveries", "measure", ("late services", "delays", "late orders")),
    FieldDefinition("total_deliveries", "Total deliveries", "measure", ("deliveries", "completed services", "orders delivered")),
    FieldDefinition("quality_score", "Quality score", "measure", ("supplier score", "service quality", "rating")),
    FieldDefinition("payment_due_date", "Payment due date", "date", ("due date", "invoice due date")),
    FieldDefinition("payment_date", "Payment date", "date", ("paid date", "settlement date")),
)
SUPPLIER_FIELD_BY_KEY = {field.key: field for field in SUPPLIER_FIELDS}


def infer_supplier_mapping(columns: list[str]) -> dict[str, str]:
    normalized = {column: normalize(column) for column in columns}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for exact_only in (True, False):
        for field in SUPPLIER_FIELDS:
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


class SupplierData(Dataset):
    def __init__(self, path: str, original_name: str, delete_file: bool = False):
        super().__init__(path, original_name, delete_file)
        self.mapping = infer_supplier_mapping(self.columns)
        self.business_rules = self._infer_rules()

    def _infer_rules(self) -> dict[str, list[str]]:
        values = self.status_values()
        return {
            "paid_statuses": [value for value in values if any(term in value.lower() for term in ("paid", "settled", "cleared")) and "unpaid" not in value.lower()],
            "unpaid_statuses": [value for value in values if any(term in value.lower() for term in ("unpaid", "pending", "overdue", "due", "open"))],
        }

    def profile(self) -> dict[str, Any]:
        profile = super().profile()
        profile["analysis_mode"] = "supplier"
        profile["semantic_fields"] = [
            {"key": field.key, "label": field.label, "required": field.required}
            for field in SUPPLIER_FIELDS
        ]
        return profile

    def set_mapping(self, mapping: dict[str, str]) -> None:
        unknown = [field for field in mapping if field not in SUPPLIER_FIELD_BY_KEY]
        if unknown:
            raise ValueError(f"Unknown supplier fields: {', '.join(unknown)}")
        invalid = [column for column in mapping.values() if column not in self.columns]
        if invalid:
            raise ValueError(f"Unknown source columns: {', '.join(invalid)}")
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("Each source column can only be mapped once.")
        self.mapping = dict(mapping)
        self.business_rules = self._infer_rules()

    def status_values(self) -> list[str]:
        if "payment_status" not in self.mapping:
            return []
        column = _column(self, "payment_status")
        result = self.query([("Payment status", column)], group_by=column, order_by="Payment status", descending=False, limit=100)
        return [str(row[0]) for row in result.rows if row[0] is not None]


def supplier_coverage(dataset: SupplierData) -> dict[str, Any]:
    mapped = set(dataset.mapping)
    definitions = [
        ("Supplier spend", ["transaction_id", "date", "supplier", "purchase_amount"]),
        ("Supplier concentration", ["supplier", "purchase_amount"]),
        ("Payment exposure", ["payment_status", "purchase_amount"]),
        ("Delivery reliability", ["late_deliveries", "total_deliveries"]),
        ("Service failures", ["service_failures", "total_deliveries"]),
        ("Supplier quality", ["quality_score"]),
        ("Margin contribution", ["purchase_amount", "revenue_supported"]),
        ("Procurement trends", ["date", "purchase_amount"]),
    ]
    capabilities = []
    for name, required in definitions:
        missing = [field for field in required if field not in mapped]
        capabilities.append({"name": name, "status": "ready" if not missing else "partial", "missing": missing, "optional_missing": []})
    ready = sum(item["status"] == "ready" for item in capabilities)
    return {"mode": "supplier", "ready": ready, "total": len(capabilities), "coverage_percent": round(100 * ready / len(capabilities), 1), "capabilities": capabilities}


def build_supplier_report(dataset: SupplierData, start_date: date | None = None,
                          end_date: date | None = None, payment_filter: str | None = None) -> dict[str, Any]:
    where = _where(dataset, start_date, end_date, payment_filter)
    cards = [{"key": "transactions", "label": "Purchase transactions", "value": _scalar(dataset, "count(*)", where), "format": "integer"}]
    limitations: list[str] = []
    if "supplier" in dataset.mapping:
        cards.append({"key": "suppliers", "label": "Active suppliers", "value": _scalar(dataset, f"count(DISTINCT {_column(dataset, 'supplier')})", where), "format": "integer"})
    if "purchase_amount" in dataset.mapping:
        spend = _scalar(dataset, f"sum({_column(dataset, 'purchase_amount')})", where)
        cards.append({"key": "spend", "label": "Supplier spend", "value": spend, "format": "currency"})
        concentration = _concentration(dataset, where)
        if concentration is not None:
            cards.append({"key": "concentration", "label": "Top-supplier spend share", "value": concentration, "format": "percent"})
    unpaid = _payment_condition(dataset, dataset.business_rules.get("unpaid_statuses", []))
    if unpaid and "purchase_amount" in dataset.mapping:
        cards.append({"key": "outstanding", "label": "Outstanding payments", "value": _scalar(dataset, f"sum(CASE WHEN {unpaid} THEN {_column(dataset, 'purchase_amount')} ELSE 0 END)", where), "format": "currency"})
    for key, label, metric, fmt in (
        ("on_time_rate", "On-time delivery rate", "on_time_rate", "percent"),
        ("failure_rate", "Service-failure rate", "failure_rate", "percent"),
        ("quality", "Average supplier quality", "quality", "number"),
        ("margin_contribution", "Revenue less supplier cost", "margin_contribution", "currency"),
    ):
        expression = _metric_expression(dataset, metric, unpaid)
        if expression:
            cards.append({"key": key, "label": label, "value": _scalar(dataset, expression, where), "format": fmt})

    rankings = []
    for dimension, metric, title, fmt in (
        ("supplier", "spend", "Spend by supplier", "currency"),
        ("supplier", "outstanding", "Outstanding payments by supplier", "currency"),
        ("supplier", "failure_rate", "Service-failure rate by supplier", "percent"),
        ("supplier", "on_time_rate", "On-time delivery rate by supplier", "percent"),
        ("category", "spend", "Spend by purchase category", "currency"),
        ("destination", "margin_contribution", "Margin contribution by destination", "currency"),
    ):
        if dimension not in dataset.mapping:
            continue
        expression = _metric_expression(dataset, metric, unpaid)
        if not expression:
            continue
        d = _column(dataset, dimension)
        label = _metric_label(metric)[0]
        result = dataset.query([(SUPPLIER_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=8, where=where)
        rankings.append({"key": f"{dimension}_{metric}", "title": title, "format": fmt, "result": result.to_dict()})

    trend = None
    if "date" in dataset.mapping and "purchase_amount" in dataset.mapping:
        period = f"strftime({_date(dataset, 'date')}, '%Y-%m')"
        select = [("Month", period), ("Supplier spend", f"sum({_column(dataset, 'purchase_amount')})")]
        if "revenue_supported" in dataset.mapping:
            select.append(("Revenue supported", f"sum({_column(dataset, 'revenue_supported')})"))
        result = dataset.query(select, period, "Month", descending=False, limit=100, where=where)
        trend = {"title": "Monthly supplier spend and supported revenue", "result": result.to_dict()}
    else:
        limitations.append("Procurement trends require transaction date and purchase amount.")

    return {
        "analysis_mode": "supplier", "title": "Supplier performance report",
        "subtitle": f"Based on {cards[0]['value'] or 0:,} filtered purchase transactions",
        "cards": cards, "rankings": rankings, "trend": trend, "alerts": [], "limitations": limitations,
        "filter_options": _filter_options(dataset),
        "active_filters": {"start_date": start_date.isoformat() if start_date else None, "end_date": end_date.isoformat() if end_date else None, "status": payment_filter},
        "business_rules": {},
    }


@dataclass
class SupplierAnswer:
    summary: str
    result: QueryResult | None
    chart: dict[str, str]
    interpretation: dict[str, Any]
    clarification: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"summary": self.summary, "result": self.result.to_dict() if self.result else None, "chart": self.chart, "interpretation": self.interpretation, "clarification": self.clarification}


def answer_supplier(dataset: SupplierData, question: str) -> SupplierAnswer:
    q = normalize(question)
    unpaid = _payment_condition(dataset, dataset.business_rules.get("unpaid_statuses", []))
    dimension = next((key for key, terms in {
        "supplier": ("supplier", "vendor"), "category": ("category", "cost type"),
        "service_type": ("service type", "service", "component"), "destination": ("destination", "package", "product"),
        "market": ("market", "country", "region"), "payment_status": ("payment status", "invoice status"),
    }.items() if key in dataset.mapping and any(term in q for term in terms)), None)

    if any(term in q for term in ("concentration", "concentrated", "dependent", "dependency", "top supplier share")):
        value = _concentration(dataset, None)
        if value is None:
            return _unsupported("Map supplier and purchase amount to calculate supplier concentration.")
        result = QueryResult(["Top-supplier spend share"], [[value]], "Verified grouped supplier spend divided by total spend")
        return SupplierAnswer(f"The largest supplier represents {value:.1f}% of supplier spend.", result, {"type": "none"}, {"metric": "supplier_concentration", "aggregation": "share", "format": "percent"})

    metric = None
    if any(term in q for term in ("outstanding", "unpaid", "overdue", "still owe")):
        metric = "outstanding"
    elif any(term in q for term in ("on time", "on-time", "delivery reliability", "late delivery")):
        metric = "on_time_rate"
    elif any(term in q for term in ("failure rate", "service failure", "supplier failure", "incident rate")):
        metric = "failure_rate"
    elif "quality" in q or "supplier score" in q or "rating" in q:
        metric = "quality"
    elif "margin" in q or "revenue less" in q or "contribution" in q:
        metric = "margin_contribution"
    elif "cost per" in q or "unit cost" in q:
        metric = "cost_per_unit"
    elif "cancel" in q:
        metric = "cancellations"
    elif any(term in q for term in ("spend", "supplier cost", "purchase amount", "most expensive", "cost by")):
        metric = "spend"
    elif "transaction" in q or "purchase" in q or "order" in q:
        metric = "transactions"

    if not metric:
        return _unsupported("Try ‘supplier spend by supplier’, ‘outstanding payments by supplier’, ‘service-failure rate by supplier’, or ‘supplier concentration’. ")
    expression = _metric_expression(dataset, metric, unpaid)
    if not expression:
        return _unsupported(_metric_requirement(metric))
    label, fmt = _metric_label(metric)
    if dimension:
        d = _column(dataset, dimension)
        result = dataset.query([(SUPPLIER_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=10)
        return SupplierAnswer(f"{label} by {SUPPLIER_FIELD_BY_KEY[dimension].label.lower()}.", result, {"type": "bar", "x": result.columns[0], "y": label}, {"dimension": dimension, "metric": metric, "aggregation": "rate" if metric in {"on_time_rate", "failure_rate"} else "average" if metric in {"quality", "cost_per_unit"} else "sum", "format": fmt})
    result = dataset.query([(label, expression)], limit=1)
    value = result.rows[0][0] if result.rows else None
    summary = f"{label} is {_format_value(value, fmt)}." if value is not None else f"{label} is unavailable."
    return SupplierAnswer(summary, result, {"type": "none"}, {"metric": metric, "aggregation": "rate" if metric in {"on_time_rate", "failure_rate"} else "average" if metric in {"quality", "cost_per_unit"} else "sum", "format": fmt})


def _unsupported(clarification: str) -> SupplierAnswer:
    return SupplierAnswer("I couldn't map that question to a verified supplier metric.", None, {"type": "none"}, {"analysis_mode": "supplier", "supported": False}, clarification)


def _metric_expression(dataset: SupplierData, metric: str, unpaid: str | None) -> str | None:
    if metric == "transactions":
        return "count(*)"
    if metric == "spend" and "purchase_amount" in dataset.mapping:
        return f"sum({_column(dataset, 'purchase_amount')})"
    if metric == "outstanding" and unpaid and "purchase_amount" in dataset.mapping:
        return f"sum(CASE WHEN {unpaid} THEN {_column(dataset, 'purchase_amount')} ELSE 0 END)"
    if metric == "on_time_rate" and {"late_deliveries", "total_deliveries"} <= set(dataset.mapping):
        return f"100.0 * (sum({_column(dataset, 'total_deliveries')}) - sum({_column(dataset, 'late_deliveries')})) / nullif(sum({_column(dataset, 'total_deliveries')}), 0)"
    if metric == "failure_rate" and {"service_failures", "total_deliveries"} <= set(dataset.mapping):
        return f"100.0 * sum({_column(dataset, 'service_failures')}) / nullif(sum({_column(dataset, 'total_deliveries')}), 0)"
    if metric == "quality" and "quality_score" in dataset.mapping:
        return f"avg({_column(dataset, 'quality_score')})"
    if metric == "margin_contribution" and {"revenue_supported", "purchase_amount"} <= set(dataset.mapping):
        return f"sum({_column(dataset, 'revenue_supported')}) - sum({_column(dataset, 'purchase_amount')})"
    if metric == "cost_per_unit" and {"purchase_amount", "units"} <= set(dataset.mapping):
        return f"sum({_column(dataset, 'purchase_amount')}) / nullif(sum({_column(dataset, 'units')}), 0)"
    if metric == "cancellations" and "cancellations" in dataset.mapping:
        return f"sum({_column(dataset, 'cancellations')})"
    return None


def _concentration(dataset: SupplierData, where) -> float | None:
    if not {"supplier", "purchase_amount"} <= set(dataset.mapping):
        return None
    supplier = _column(dataset, "supplier")
    amount = _column(dataset, "purchase_amount")
    parameters: list[Any] = []
    inner = f"SELECT {supplier}, sum({amount}) AS spend FROM {dataset.table}"
    if where:
        inner += f" WHERE {where[0]}"
        parameters = where[1]
    inner += f" GROUP BY {supplier}"
    row = dataset.connection.execute(
        f"SELECT 100.0 * max(spend) / nullif(sum(spend), 0) FROM ({inner}) supplier_spend",
        parameters,
    ).fetchone()
    return float(row[0]) if row and row[0] is not None else None


def _metric_requirement(metric: str) -> str:
    return {
        "spend": "Map purchase amount.", "outstanding": "Map purchase amount and payment status with unpaid values.",
        "on_time_rate": "Map late deliveries and total deliveries.", "failure_rate": "Map service failures and total deliveries.",
        "quality": "Map supplier quality score.", "margin_contribution": "Map purchase amount and revenue supported.",
        "cost_per_unit": "Map purchase amount and units.", "cancellations": "Map cancellations.",
    }.get(metric, "Map the required procurement fields.")


def _metric_label(metric: str) -> tuple[str, str]:
    return {
        "transactions": ("Transactions", "integer"), "spend": ("Supplier spend", "currency"),
        "outstanding": ("Outstanding payments", "currency"), "on_time_rate": ("On-time delivery rate", "percent"),
        "failure_rate": ("Service-failure rate", "percent"), "quality": ("Average quality score", "number"),
        "margin_contribution": ("Revenue less supplier cost", "currency"), "cost_per_unit": ("Cost per unit", "currency"),
        "cancellations": ("Cancellations", "integer"),
    }[metric]


def _format_value(value: Any, fmt: str) -> str:
    if fmt == "currency":
        return f"{value:,.2f}"
    if fmt == "percent":
        return f"{value:.1f}%"
    if fmt == "number":
        return f"{value:,.1f}"
    return f"{value:,.0f}"


def _column(dataset: SupplierData, key: str) -> str:
    return quote_identifier(dataset.mapping[key])


def _date(dataset: SupplierData, key: str) -> str:
    column = _column(dataset, key)
    return f"coalesce(try_cast({column} AS TIMESTAMP), try_strptime(CAST({column} AS VARCHAR), '%Y-%m-%d'))"


def _payment_condition(dataset: SupplierData, values: list[str]) -> str | None:
    if "payment_status" not in dataset.mapping or not values:
        return None
    literals = ", ".join("'" + value.lower().replace("'", "''") + "'" for value in values)
    return f"lower(CAST({_column(dataset, 'payment_status')} AS VARCHAR)) IN ({literals})"


def _scalar(dataset: SupplierData, expression: str, where=None):
    result = dataset.query([("value", expression)], limit=1, where=where)
    return result.rows[0][0] if result.rows else None


def _where(dataset: SupplierData, start_date: date | None, end_date: date | None, payment_status: str | None):
    clauses, parameters = [], []
    if start_date or end_date:
        if "date" not in dataset.mapping:
            raise ValueError("Date filters require a mapped transaction-date column.")
        parsed = _date(dataset, "date")
        if start_date:
            clauses.append(f"CAST({parsed} AS DATE) >= ?")
            parameters.append(start_date)
        if end_date:
            clauses.append(f"CAST({parsed} AS DATE) <= ?")
            parameters.append(end_date)
    if payment_status:
        clauses.append(f"lower(CAST({_column(dataset, 'payment_status')} AS VARCHAR)) = lower(?)")
        parameters.append(payment_status)
    return (" AND ".join(clauses), parameters) if clauses else None


def _filter_options(dataset: SupplierData) -> dict[str, Any]:
    minimum = maximum = None
    if "date" in dataset.mapping:
        result = dataset.query([("Minimum", f"min({_date(dataset, 'date')})"), ("Maximum", f"max({_date(dataset, 'date')})")], limit=1)
        if result.rows:
            minimum, maximum = result.rows[0]
            minimum = str(minimum)[:10] if minimum else None
            maximum = str(maximum)[:10] if maximum else None
    return {"statuses": dataset.status_values(), "min_date": minimum, "max_date": maximum, "status_label": "Payment status"}
