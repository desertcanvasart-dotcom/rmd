from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from .domain import FieldDefinition, normalize
from .engine import Dataset, QueryResult, quote_identifier


PAYMENT_FIELDS = (
    FieldDefinition("payment_id", "Payment record ID", "dimension", ("invoice id", "transaction id", "receivable id"), True),
    FieldDefinition("invoice_date", "Invoice date", "date", ("transaction date", "billing date", "created date"), True),
    FieldDefinition("account", "Customer or account", "dimension", ("customer", "client", "agency", "corporate account"), True),
    FieldDefinition("booking_id", "Booking ID", "dimension", ("reservation id", "order id")),
    FieldDefinition("due_date", "Due date", "date", ("payment due date", "collection due date")),
    FieldDefinition("payment_date", "Payment date", "date", ("paid date", "collection date", "settlement date")),
    FieldDefinition("status", "Payment status", "dimension", ("invoice status", "collection status", "receivable status")),
    FieldDefinition("market", "Market", "dimension", ("source market", "country", "region")),
    FieldDefinition("channel", "Sales channel", "dimension", ("booking channel", "lead source", "distribution channel")),
    FieldDefinition("salesperson", "Salesperson", "dimension", ("account manager", "sales agent", "owner")),
    FieldDefinition("payment_method", "Payment method", "dimension", ("method", "payment type", "tender type")),
    FieldDefinition("currency", "Currency", "dimension", ("currency code", "invoice currency")),
    FieldDefinition("invoice_amount", "Invoice amount", "measure", ("billed amount", "gross amount", "receivable amount")),
    FieldDefinition("amount_paid", "Amount paid", "measure", ("collected amount", "cash received", "paid amount")),
    FieldDefinition("outstanding_amount", "Outstanding amount", "measure", ("balance due", "unpaid amount", "open balance")),
    FieldDefinition("deposit_required", "Deposit required", "measure", ("required deposit", "deposit amount")),
    FieldDefinition("deposit_paid", "Deposit paid", "measure", ("deposit collected", "paid deposit")),
    FieldDefinition("refund_amount", "Refund amount", "measure", ("refunded amount", "refunds")),
    FieldDefinition("days_to_collect", "Days to collect", "measure", ("collection days", "payment delay days", "days sales outstanding")),
)
PAYMENT_FIELD_BY_KEY = {field.key: field for field in PAYMENT_FIELDS}


def infer_payment_mapping(columns: list[str]) -> dict[str, str]:
    normalized = {column: normalize(column) for column in columns}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for exact_only in (True, False):
        for field in PAYMENT_FIELDS:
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


class PaymentData(Dataset):
    def __init__(self, path: str, original_name: str, delete_file: bool = False):
        super().__init__(path, original_name, delete_file)
        self.mapping = infer_payment_mapping(self.columns)
        self.business_rules = self._infer_rules()

    def _infer_rules(self) -> dict[str, list[str]]:
        values = self.status_values()
        return {
            "paid_statuses": [v for v in values if any(t in v.lower() for t in ("paid", "settled", "collected", "closed")) and "part" not in v.lower()],
            "open_statuses": [v for v in values if any(t in v.lower() for t in ("open", "unpaid", "pending", "partial", "overdue", "due"))],
        }

    def profile(self) -> dict[str, Any]:
        profile = super().profile()
        profile["analysis_mode"] = "payments"
        profile["semantic_fields"] = [{"key": f.key, "label": f.label, "required": f.required} for f in PAYMENT_FIELDS]
        return profile

    def set_mapping(self, mapping: dict[str, str]) -> None:
        unknown = [field for field in mapping if field not in PAYMENT_FIELD_BY_KEY]
        if unknown:
            raise ValueError(f"Unknown payment fields: {', '.join(unknown)}")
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
        result = self.query([("Payment status", column)], group_by=column, order_by="Payment status", descending=False, limit=100)
        return [str(row[0]) for row in result.rows if row[0] is not None]


def payment_coverage(dataset: PaymentData) -> dict[str, Any]:
    mapped = set(dataset.mapping)
    definitions = [
        ("Invoiced revenue", ["invoice_amount"]), ("Cash collection", ["amount_paid"]),
        ("Outstanding receivables", ["invoice_amount", "amount_paid"]),
        ("Overdue exposure", ["due_date", "invoice_amount", "amount_paid"]),
        ("Collection rate", ["invoice_amount", "amount_paid"]),
        ("Collection speed", ["invoice_date", "payment_date"]),
        ("Deposit coverage", ["deposit_required", "deposit_paid"]),
        ("Refund exposure", ["refund_amount"]),
        ("Collections trend", ["invoice_date", "invoice_amount", "amount_paid"]),
    ]
    capabilities = []
    for name, required in definitions:
        missing = [field for field in required if field not in mapped]
        if name == "Outstanding receivables" and "outstanding_amount" in mapped:
            missing = []
        if name == "Overdue exposure" and {"due_date", "outstanding_amount"} <= mapped:
            missing = []
        if name == "Collection speed" and "days_to_collect" in mapped:
            missing = []
        capabilities.append({"name": name, "status": "ready" if not missing else "partial", "missing": missing, "optional_missing": []})
    ready = sum(item["status"] == "ready" for item in capabilities)
    return {"mode": "payments", "ready": ready, "total": len(capabilities), "coverage_percent": round(100 * ready / len(capabilities), 1), "capabilities": capabilities}


def build_payment_report(dataset: PaymentData, start_date: date | None = None,
                         end_date: date | None = None, status_filter: str | None = None) -> dict[str, Any]:
    where = _where(dataset, start_date, end_date, status_filter)
    cards = [{"key": "records", "label": "Payment records", "value": _scalar(dataset, "count(*)", where), "format": "integer"}]
    if "account" in dataset.mapping:
        cards.append({"key": "accounts", "label": "Accounts represented", "value": _scalar(dataset, f"count(DISTINCT {_column(dataset, 'account')})", where), "format": "integer"})
    for key, label, metric, fmt in (
        ("invoice_amount", "Total invoiced", "invoice_amount", "currency"),
        ("amount_paid", "Cash collected", "amount_paid", "currency"),
        ("outstanding", "Outstanding balance", "outstanding", "currency"),
        ("collection_rate", "Collection rate", "collection_rate", "percent"),
        ("overdue", "Overdue balance", "overdue", "currency"),
        ("overdue_rate", "Overdue share of receivables", "overdue_rate", "percent"),
        ("deposit_gap", "Deposit shortfall", "deposit_gap", "currency"),
        ("refunds", "Refund exposure", "refunds", "currency"),
        ("collection_days", "Average collection time", "collection_days", "number"),
    ):
        expression = _metric_expression(dataset, metric)
        if expression:
            cards.append({"key": key, "label": label, "value": _scalar(dataset, expression, where), "format": fmt})

    rankings = []
    for dimension, metric, title, fmt in (
        ("account", "outstanding", "Outstanding balance by account", "currency"),
        ("account", "overdue", "Overdue balance by account", "currency"),
        ("account", "collection_rate", "Collection rate by account", "percent"),
        ("channel", "outstanding", "Outstanding balance by channel", "currency"),
        ("salesperson", "overdue", "Overdue balance by salesperson", "currency"),
        ("market", "amount_paid", "Cash collected by market", "currency"),
        ("payment_method", "amount_paid", "Cash collected by payment method", "currency"),
        ("channel", "deposit_gap", "Deposit shortfall by channel", "currency"),
        ("account", "refunds", "Refund exposure by account", "currency"),
    ):
        if dimension not in dataset.mapping:
            continue
        expression = _metric_expression(dataset, metric)
        if not expression:
            continue
        d = _column(dataset, dimension)
        label = _metric_label(metric)[0]
        result = dataset.query([(PAYMENT_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=8, where=where)
        rankings.append({"key": f"{dimension}_{metric}", "title": title, "format": fmt, "result": result.to_dict()})

    trend = None
    if "invoice_date" in dataset.mapping and "invoice_amount" in dataset.mapping and "amount_paid" in dataset.mapping:
        period = f"strftime({_date(dataset, 'invoice_date')}, '%Y-%m')"
        result = dataset.query([("Month", period), ("Invoiced", _metric_expression(dataset, "invoice_amount")), ("Collected", _metric_expression(dataset, "amount_paid")), ("Outstanding", _metric_expression(dataset, "outstanding"))], period, "Month", descending=False, limit=100, where=where)
        trend = {"title": "Monthly invoiced, collected, and outstanding value", "result": result.to_dict()}
    limitations = [] if trend else ["Collections trends require invoice date, invoice amount, and amount paid."]
    return {
        "analysis_mode": "payments", "title": "Payments and collections report",
        "subtitle": f"Based on {cards[0]['value'] or 0:,} filtered payment records",
        "cards": cards, "rankings": rankings, "trend": trend, "alerts": [], "limitations": limitations,
        "filter_options": _filter_options(dataset),
        "active_filters": {"start_date": start_date.isoformat() if start_date else None, "end_date": end_date.isoformat() if end_date else None, "status": status_filter},
        "business_rules": dataset.business_rules,
    }


@dataclass
class PaymentAnswer:
    summary: str
    result: QueryResult | None
    chart: dict[str, str]
    interpretation: dict[str, Any]
    clarification: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"summary": self.summary, "result": self.result.to_dict() if self.result else None, "chart": self.chart, "interpretation": self.interpretation, "clarification": self.clarification}


def answer_payments(dataset: PaymentData, question: str) -> PaymentAnswer:
    q = normalize(question)
    dimension = next((key for key, terms in {
        "account": ("account", "customer", "client", "agency"), "market": ("market", "country", "region"),
        "channel": ("channel", "source"), "salesperson": ("salesperson", "account manager", "sales agent"),
        "payment_method": ("payment method", "method", "card", "bank transfer"), "status": ("status", "payment status"),
    }.items() if key in dataset.mapping and any(term in q for term in terms)), None)

    metric = None
    if any(t in q for t in ("overdue rate", "overdue share", "percentage overdue")): metric = "overdue_rate"
    elif any(t in q for t in ("overdue", "past due", "late payment")): metric = "overdue"
    elif any(t in q for t in ("collection rate", "cash conversion", "collected percentage")): metric = "collection_rate"
    elif any(t in q for t in ("outstanding", "unpaid", "balance due", "receivable")): metric = "outstanding"
    elif any(t in q for t in ("deposit gap", "deposit shortfall", "missing deposit")): metric = "deposit_gap"
    elif any(t in q for t in ("refund", "refunded")): metric = "refunds"
    elif any(t in q for t in ("collection time", "days to collect", "payment delay", "collection days")): metric = "collection_days"
    elif any(t in q for t in ("cash collected", "amount paid", "payments received", "collected")): metric = "amount_paid"
    elif any(t in q for t in ("invoiced", "billed", "invoice amount")): metric = "invoice_amount"

    if not metric:
        return _unsupported("Try ‘outstanding balance by account’, ‘overdue balance by customer’, ‘collection rate by channel’, ‘deposit shortfall’, or ‘average collection time’. ")
    expression = _metric_expression(dataset, metric)
    if not expression:
        return _unsupported(_metric_requirement(metric))
    label, fmt = _metric_label(metric)
    if dimension:
        d = _column(dataset, dimension)
        ascending = any(t in q for t in ("lowest", "least", "best", "fastest")) and metric not in {"collection_rate", "amount_paid"}
        result = dataset.query([(PAYMENT_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, descending=not ascending, limit=10)
        return PaymentAnswer(f"{label} by {PAYMENT_FIELD_BY_KEY[dimension].label.lower()}.", result, {"type": "bar", "x": result.columns[0], "y": label}, {"dimension": dimension, "metric": metric, "aggregation": _aggregation(metric), "format": fmt})
    result = dataset.query([(label, expression)], limit=1)
    value = result.rows[0][0] if result.rows else None
    summary = f"{label} is {_format_value(value, fmt)}." if value is not None else f"{label} is unavailable."
    return PaymentAnswer(summary, result, {"type": "none"}, {"metric": metric, "aggregation": _aggregation(metric), "format": fmt})


def _unsupported(clarification: str) -> PaymentAnswer:
    return PaymentAnswer("I couldn't map that question to a verified payments metric.", None, {"type": "none"}, {"analysis_mode": "payments", "supported": False}, clarification)


def _outstanding_row(dataset: PaymentData) -> str | None:
    if "outstanding_amount" in dataset.mapping:
        return f"coalesce({_column(dataset, 'outstanding_amount')}, 0)"
    if {"invoice_amount", "amount_paid"} <= set(dataset.mapping):
        return f"greatest(coalesce({_column(dataset, 'invoice_amount')}, 0) - coalesce({_column(dataset, 'amount_paid')}, 0), 0)"
    return None


def _collection_days_row(dataset: PaymentData) -> str | None:
    if "days_to_collect" in dataset.mapping:
        return _column(dataset, "days_to_collect")
    if {"invoice_date", "payment_date"} <= set(dataset.mapping):
        return f"date_diff('day', {_date(dataset, 'invoice_date')}, {_date(dataset, 'payment_date')})"
    return None


def _metric_expression(dataset: PaymentData, metric: str) -> str | None:
    outstanding = _outstanding_row(dataset)
    if metric in {"invoice_amount", "amount_paid", "refunds"}:
        key = {"refunds": "refund_amount"}.get(metric, metric)
        return f"sum(coalesce({_column(dataset, key)}, 0))" if key in dataset.mapping else None
    if metric == "outstanding" and outstanding:
        return f"sum({outstanding})"
    if metric == "collection_rate" and {"invoice_amount", "amount_paid"} <= set(dataset.mapping):
        return f"100.0 * sum({_column(dataset, 'amount_paid')}) / nullif(sum({_column(dataset, 'invoice_amount')}), 0)"
    if metric in {"overdue", "overdue_rate"} and outstanding and "due_date" in dataset.mapping:
        overdue = f"CASE WHEN CAST({_date(dataset, 'due_date')} AS DATE) < current_date AND {outstanding} > 0 THEN {outstanding} ELSE 0 END"
        if metric == "overdue": return f"sum({overdue})"
        return f"100.0 * sum({overdue}) / nullif(sum({outstanding}), 0)"
    if metric == "deposit_gap" and {"deposit_required", "deposit_paid"} <= set(dataset.mapping):
        return f"sum(greatest(coalesce({_column(dataset, 'deposit_required')}, 0) - coalesce({_column(dataset, 'deposit_paid')}, 0), 0))"
    if metric == "collection_days":
        row = _collection_days_row(dataset)
        return f"avg({row})" if row else None
    return None


def _metric_requirement(metric: str) -> str:
    return {
        "invoice_amount": "Map invoice amount.", "amount_paid": "Map amount paid.",
        "outstanding": "Map outstanding amount, or invoice amount and amount paid.",
        "collection_rate": "Map invoice amount and amount paid.",
        "overdue": "Map due date and outstanding amount, or due date, invoice amount, and amount paid.",
        "overdue_rate": "Map due date and outstanding amount, or due date, invoice amount, and amount paid.",
        "deposit_gap": "Map deposit required and deposit paid.", "refunds": "Map refund amount.",
        "collection_days": "Map days to collect, or invoice date and payment date.",
    }.get(metric, "Map the required payment fields.")


def _metric_label(metric: str) -> tuple[str, str]:
    return {
        "invoice_amount": ("Total invoiced", "currency"), "amount_paid": ("Cash collected", "currency"),
        "outstanding": ("Outstanding balance", "currency"), "collection_rate": ("Collection rate", "percent"),
        "overdue": ("Overdue balance", "currency"), "overdue_rate": ("Overdue share of receivables", "percent"),
        "deposit_gap": ("Deposit shortfall", "currency"), "refunds": ("Refund exposure", "currency"),
        "collection_days": ("Average collection time", "number"),
    }[metric]


def _aggregation(metric: str) -> str:
    if metric in {"collection_rate", "overdue_rate"}: return "rate"
    if metric == "collection_days": return "average"
    return "sum"


def _format_value(value: Any, fmt: str) -> str:
    if fmt == "currency": return f"{value:,.2f}"
    if fmt == "percent": return f"{value:.1f}%"
    if fmt == "number": return f"{value:,.1f}"
    return f"{value:,.0f}"


def _column(dataset: PaymentData, key: str) -> str:
    return quote_identifier(dataset.mapping[key])


def _date(dataset: PaymentData, key: str) -> str:
    column = _column(dataset, key)
    return f"coalesce(try_cast({column} AS TIMESTAMP), try_strptime(CAST({column} AS VARCHAR), '%Y-%m-%d'))"


def _scalar(dataset: PaymentData, expression: str, where=None):
    result = dataset.query([("value", expression)], limit=1, where=where)
    return result.rows[0][0] if result.rows else None


def _where(dataset: PaymentData, start_date: date | None, end_date: date | None, status: str | None):
    clauses, parameters = [], []
    if start_date or end_date:
        if "invoice_date" not in dataset.mapping: raise ValueError("Date filters require a mapped invoice-date column.")
        parsed = _date(dataset, "invoice_date")
        if start_date: clauses.append(f"CAST({parsed} AS DATE) >= ?"); parameters.append(start_date)
        if end_date: clauses.append(f"CAST({parsed} AS DATE) <= ?"); parameters.append(end_date)
    if status:
        if "status" not in dataset.mapping: raise ValueError("Status filters require a mapped payment-status column.")
        clauses.append(f"lower(CAST({_column(dataset, 'status')} AS VARCHAR)) = lower(?)"); parameters.append(status)
    return (" AND ".join(clauses), parameters) if clauses else None


def _filter_options(dataset: PaymentData) -> dict[str, Any]:
    minimum = maximum = None
    if "invoice_date" in dataset.mapping:
        result = dataset.query([("Minimum", f"min({_date(dataset, 'invoice_date')})"), ("Maximum", f"max({_date(dataset, 'invoice_date')})")], limit=1)
        if result.rows:
            minimum, maximum = result.rows[0]
            minimum = str(minimum)[:10] if minimum else None; maximum = str(maximum)[:10] if maximum else None
    return {"statuses": dataset.status_values(), "min_date": minimum, "max_date": maximum, "status_label": "Payment status"}
