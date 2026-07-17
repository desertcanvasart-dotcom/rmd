from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from .domain import FieldDefinition, normalize
from .engine import Dataset, QueryResult, quote_identifier


BANK_FIELDS = (
    FieldDefinition("transaction_id", "Transaction ID", "dimension", ("id", "bank transaction id", "entry id"), True),
    FieldDefinition("transaction_date", "Transaction date", "date", ("date", "posting date", "value date", "booked date"), True),
    FieldDefinition("account", "Bank account", "dimension", ("account name", "account number", "iban")),
    FieldDefinition("bank", "Bank", "dimension", ("bank name", "financial institution")),
    FieldDefinition("description", "Description", "dimension", ("narrative", "memo", "details", "transaction description"), True),
    FieldDefinition("counterparty", "Counterparty", "dimension", ("merchant", "beneficiary", "payer", "payee", "vendor")),
    FieldDefinition("category", "Cash-flow category", "dimension", ("expense category", "transaction category", "classification")),
    FieldDefinition("transaction_type", "Transaction type", "dimension", ("type", "debit credit", "credit debit", "direction")),
    FieldDefinition("reference", "Reference", "dimension", ("payment reference", "bank reference", "check number")),
    FieldDefinition("currency", "Currency", "dimension", ("currency code",)),
    FieldDefinition("amount", "Signed amount", "measure", ("transaction amount", "net amount", "signed amount")),
    FieldDefinition("debit", "Debit amount", "measure", ("withdrawal", "money out", "debit amount")),
    FieldDefinition("credit", "Credit amount", "measure", ("deposit", "money in", "credit amount")),
    FieldDefinition("balance", "Running balance", "measure", ("account balance", "closing balance", "available balance")),
)
BANK_FIELD_BY_KEY = {field.key: field for field in BANK_FIELDS}


def infer_bank_mapping(columns: list[str]) -> dict[str, str]:
    normalized = {column: normalize(column) for column in columns}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for exact_only in (True, False):
        for field in BANK_FIELDS:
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


class BankStatementData(Dataset):
    def __init__(self, path: str, original_name: str, delete_file: bool = False):
        super().__init__(path, original_name, delete_file)
        self.mapping = infer_bank_mapping(self.columns)
        self.business_rules = {}

    def profile(self) -> dict[str, Any]:
        profile = super().profile()
        profile["analysis_mode"] = "banking"
        profile["semantic_fields"] = [
            {"key": field.key, "label": field.label, "required": field.required} for field in BANK_FIELDS
        ]
        return profile

    def set_mapping(self, mapping: dict[str, str]) -> None:
        unknown = [field for field in mapping if field not in BANK_FIELD_BY_KEY]
        if unknown:
            raise ValueError(f"Unknown bank-statement fields: {', '.join(unknown)}")
        invalid = [column for column in mapping.values() if column not in self.columns]
        if invalid:
            raise ValueError(f"Unknown source columns: {', '.join(invalid)}")
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("Each source column can only be mapped once.")
        self.mapping = dict(mapping)

    def status_values(self) -> list[str]:
        if "transaction_type" not in self.mapping:
            return []
        column = _column(self, "transaction_type")
        result = self.query([("Transaction type", column)], group_by=column, order_by="Transaction type", descending=False, limit=100)
        return [str(row[0]) for row in result.rows if row[0] is not None]


def bank_coverage(dataset: BankStatementData) -> dict[str, Any]:
    mapped = set(dataset.mapping)
    has_amount = "amount" in mapped or {"debit", "credit"} <= mapped
    definitions = [
        ("Cash inflows and outflows", has_amount, ["amount or debit and credit"]),
        ("Net cash movement", has_amount, ["amount or debit and credit"]),
        ("Monthly cash trend", has_amount and "transaction_date" in mapped, ["transaction_date", "amount or debit and credit"]),
        ("Counterparty exposure", has_amount and "counterparty" in mapped, ["counterparty", "amount or debit and credit"]),
        ("Spending categories", has_amount and "category" in mapped, ["category", "amount or debit and credit"]),
        ("Balance monitoring", "balance" in mapped and "transaction_date" in mapped, ["balance", "transaction_date"]),
        ("Overdraft days", "balance" in mapped and "transaction_date" in mapped, ["balance", "transaction_date"]),
        ("Unusual outflows", has_amount and "description" in mapped, ["description", "amount or debit and credit"]),
    ]
    capabilities = []
    for name, ready, requirements in definitions:
        capabilities.append({"name": name, "status": "ready" if ready else "partial", "missing": [] if ready else requirements, "optional_missing": []})
    ready_count = sum(item["status"] == "ready" for item in capabilities)
    return {"mode": "banking", "ready": ready_count, "total": len(capabilities), "coverage_percent": round(100 * ready_count / len(capabilities), 1), "capabilities": capabilities}


def build_bank_report(dataset: BankStatementData, start_date: date | None = None,
                      end_date: date | None = None, status_filter: str | None = None) -> dict[str, Any]:
    where = _where(dataset, start_date, end_date, status_filter)
    signed = _signed_row(dataset)
    cards = [{"key": "transactions", "label": "Transactions", "value": _scalar(dataset, "count(*)", where), "format": "integer"}]
    if signed:
        for key, label, expression in (
            ("inflows", "Cash inflows", f"sum(greatest({signed}, 0))"),
            ("outflows", "Cash outflows", f"sum(abs(least({signed}, 0)))"),
            ("net_movement", "Net cash movement", f"sum({signed})"),
        ):
            cards.append({"key": key, "label": label, "value": _scalar(dataset, expression, where), "format": "currency"})
    if "balance" in dataset.mapping and "transaction_date" in dataset.mapping:
        balance = _column(dataset, "balance")
        parsed = _date(dataset)
        cards.extend([
            {"key": "ending_balance", "label": "Latest balance", "value": _scalar(dataset, f"arg_max({balance}, {parsed})", where), "format": "currency"},
            {"key": "lowest_balance", "label": "Lowest balance", "value": _scalar(dataset, f"min({balance})", where), "format": "currency"},
            {"key": "overdraft_days", "label": "Overdraft days", "value": _scalar(dataset, f"count(DISTINCT CASE WHEN {balance} < 0 THEN CAST({parsed} AS DATE) END)", where), "format": "integer"},
        ])

    rankings = []
    if signed:
        for dimension, title in (("category", "Cash outflows by category"), ("counterparty", "Cash outflows by counterparty"), ("description", "Cash outflows by description"), ("account", "Net cash movement by account")):
            if dimension not in dataset.mapping:
                continue
            d = _column(dataset, dimension)
            expression = f"sum({signed})" if dimension == "account" else f"sum(abs(least({signed}, 0)))"
            label = "Net cash movement" if dimension == "account" else "Cash outflows"
            result = dataset.query([(BANK_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=8, where=where)
            rankings.append({"key": dimension, "title": title, "format": "currency", "result": result.to_dict()})

    trend = None
    if signed and "transaction_date" in dataset.mapping:
        period = f"strftime({_date(dataset)}, '%Y-%m')"
        result = dataset.query([
            ("Month", period), ("Cash inflows", f"sum(greatest({signed}, 0))"),
            ("Cash outflows", f"sum(abs(least({signed}, 0)))"), ("Net cash movement", f"sum({signed})"),
        ], period, "Month", descending=False, limit=100, where=where)
        trend = {"title": "Monthly cash inflows, outflows, and net movement", "result": result.to_dict()}

    alerts = []
    if signed:
        outflow_average = _scalar(dataset, f"avg(CASE WHEN {signed} < 0 THEN abs({signed}) END)", where)
        unusual = _scalar(dataset, f"count(*) FILTER (WHERE {signed} < 0 AND abs({signed}) > 3 * (SELECT avg(abs({signed})) FROM {dataset.table} WHERE {signed} < 0))", where)
        if unusual:
            alerts.append({"label": "Unusually large outflows", "value": f"{unusual:,} transaction(s) above 3x average outflow"})
        if outflow_average is not None:
            alerts.append({"label": "Average cash outflow", "value": outflow_average})
    limitations = []
    if not signed:
        limitations.append("Cash analysis requires a signed amount column or separate debit and credit columns.")
    if "balance" not in dataset.mapping:
        limitations.append("Balance and overdraft diagnostics require a running-balance column.")
    if "currency" in dataset.mapping:
        currency_count = _scalar(dataset, f"count(DISTINCT {_column(dataset, 'currency')})", where)
        if currency_count and currency_count > 1:
            limitations.append(
                "Multiple currencies are present. Monetary totals combine them without exchange-rate conversion; "
                "filter or convert the statement to one reporting currency before management use."
            )
    return {
        "analysis_mode": "banking", "title": "Bank cash-flow report",
        "subtitle": f"Based on {cards[0]['value'] or 0:,} filtered bank transactions",
        "cards": cards, "rankings": rankings, "trend": trend, "alerts": alerts, "limitations": limitations,
        "filter_options": _filter_options(dataset),
        "active_filters": {"start_date": start_date.isoformat() if start_date else None, "end_date": end_date.isoformat() if end_date else None, "status": status_filter},
        "business_rules": {},
    }


@dataclass
class BankAnswer:
    summary: str
    result: QueryResult | None
    chart: dict[str, str]
    interpretation: dict[str, Any]
    clarification: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"summary": self.summary, "result": self.result.to_dict() if self.result else None, "chart": self.chart, "interpretation": self.interpretation, "clarification": self.clarification}


def answer_banking(dataset: BankStatementData, question: str) -> BankAnswer:
    q = normalize(question)
    dimension = next((key for key, terms in {
        "account": ("account", "bank account"), "bank": ("bank",), "counterparty": ("counterparty", "merchant", "vendor", "payee", "payer"),
        "category": ("category", "type of spending", "expense type"), "description": ("description", "payment", "transaction"),
    }.items() if key in dataset.mapping and any(term in q for term in terms)), None)
    metric = None
    if any(term in q for term in ("overdraft days", "days overdrawn", "negative balance days")): metric = "overdraft_days"
    elif any(term in q for term in ("lowest balance", "minimum balance", "cash low point")): metric = "lowest_balance"
    elif any(term in q for term in ("ending balance", "latest balance", "current balance", "closing balance")): metric = "ending_balance"
    elif any(term in q for term in ("average balance", "mean balance")): metric = "average_balance"
    elif any(term in q for term in ("net cash", "net movement", "cash movement")): metric = "net_movement"
    elif any(term in q for term in ("cash inflow", "money in", "cash received", "deposit")): metric = "inflows"
    elif any(term in q for term in ("cash outflow", "money out", "spending", "expense", "withdrawal", "largest payment", "largest transaction")): metric = "outflows"
    elif any(term in q for term in ("bank charge", "bank fee", "fees")): metric, dimension = "outflows", "category" if "category" in dataset.mapping else dimension
    if not metric:
        return _unsupported("Try 'cash inflows versus outflows', 'net cash movement', 'largest payments', 'spending by category', 'latest balance', or 'overdraft days'.")
    expression = _metric_expression(dataset, metric)
    if not expression:
        return _unsupported(_metric_requirement(metric))
    label, fmt = _metric_label(metric)
    if dimension and metric not in {"ending_balance", "lowest_balance", "average_balance", "overdraft_days"}:
        d = _column(dataset, dimension)
        result = dataset.query([(BANK_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=10)
        return BankAnswer(f"{label} by {BANK_FIELD_BY_KEY[dimension].label.lower()}.", result, {"type": "bar", "x": result.columns[0], "y": label}, {"dimension": dimension, "metric": metric, "aggregation": _aggregation(metric), "format": fmt})
    result = dataset.query([(label, expression)], limit=1)
    value = result.rows[0][0] if result.rows else None
    summary = f"{label} is {_format_value(value, fmt)}." if value is not None else f"{label} is unavailable."
    return BankAnswer(summary, result, {"type": "none"}, {"metric": metric, "aggregation": _aggregation(metric), "format": fmt})


def _unsupported(clarification: str) -> BankAnswer:
    return BankAnswer("I couldn't map that question to a verified bank-statement metric.", None, {"type": "none"}, {"analysis_mode": "banking", "supported": False}, clarification)


def _signed_row(dataset: BankStatementData) -> str | None:
    if "amount" in dataset.mapping:
        amount = f"coalesce({_column(dataset, 'amount')}, 0)"
        if "transaction_type" in dataset.mapping:
            kind = f"lower(CAST({_column(dataset, 'transaction_type')} AS VARCHAR))"
            return f"CASE WHEN {kind} LIKE '%debit%' OR {kind} LIKE '%withdraw%' OR {kind} LIKE '%payment%' THEN -abs({amount}) WHEN {kind} LIKE '%credit%' OR {kind} LIKE '%deposit%' THEN abs({amount}) ELSE {amount} END"
        return amount
    if {"debit", "credit"} <= set(dataset.mapping):
        return f"coalesce({_column(dataset, 'credit')}, 0) - coalesce({_column(dataset, 'debit')}, 0)"
    return None


def _metric_expression(dataset: BankStatementData, metric: str) -> str | None:
    signed = _signed_row(dataset)
    if metric == "inflows" and signed: return f"sum(greatest({signed}, 0))"
    if metric == "outflows" and signed: return f"sum(abs(least({signed}, 0)))"
    if metric == "net_movement" and signed: return f"sum({signed})"
    if metric in {"ending_balance", "lowest_balance", "average_balance", "overdraft_days"} and "balance" in dataset.mapping:
        balance = _column(dataset, "balance")
        if metric == "ending_balance" and "transaction_date" in dataset.mapping: return f"arg_max({balance}, {_date(dataset)})"
        if metric == "lowest_balance": return f"min({balance})"
        if metric == "average_balance": return f"avg({balance})"
        if metric == "overdraft_days" and "transaction_date" in dataset.mapping: return f"count(DISTINCT CASE WHEN {balance} < 0 THEN CAST({_date(dataset)} AS DATE) END)"
    return None


def _metric_requirement(metric: str) -> str:
    if metric in {"inflows", "outflows", "net_movement"}:
        return "Map signed amount, or both debit and credit amount columns."
    if metric in {"ending_balance", "overdraft_days"}:
        return "Map transaction date and running balance."
    return "Map the running-balance column."


def _metric_label(metric: str) -> tuple[str, str]:
    return {
        "inflows": ("Cash inflows", "currency"), "outflows": ("Cash outflows", "currency"),
        "net_movement": ("Net cash movement", "currency"), "ending_balance": ("Latest balance", "currency"),
        "lowest_balance": ("Lowest balance", "currency"), "average_balance": ("Average balance", "currency"),
        "overdraft_days": ("Overdraft days", "integer"),
    }[metric]


def _aggregation(metric: str) -> str:
    if metric == "average_balance": return "average"
    if metric == "ending_balance": return "latest"
    if metric == "lowest_balance": return "minimum"
    if metric == "overdraft_days": return "distinct_day_count"
    return "sum"


def _format_value(value: Any, fmt: str) -> str:
    if fmt == "currency": return f"{value:,.2f}"
    return f"{value:,.0f}"


def _column(dataset: BankStatementData, key: str) -> str:
    return quote_identifier(dataset.mapping[key])


def _date(dataset: BankStatementData) -> str:
    column = _column(dataset, "transaction_date")
    return f"coalesce(try_cast({column} AS TIMESTAMP), try_strptime(CAST({column} AS VARCHAR), '%Y-%m-%d'))"


def _scalar(dataset: BankStatementData, expression: str, where=None):
    result = dataset.query([("value", expression)], limit=1, where=where)
    return result.rows[0][0] if result.rows else None


def _where(dataset: BankStatementData, start_date: date | None, end_date: date | None, status: str | None):
    clauses, parameters = [], []
    if start_date or end_date:
        if "transaction_date" not in dataset.mapping:
            raise ValueError("Date filters require a mapped transaction-date column.")
        parsed = _date(dataset)
        if start_date: clauses.append(f"CAST({parsed} AS DATE) >= ?"); parameters.append(start_date)
        if end_date: clauses.append(f"CAST({parsed} AS DATE) <= ?"); parameters.append(end_date)
    if status:
        if "transaction_type" not in dataset.mapping:
            raise ValueError("Type filters require a mapped transaction-type column.")
        clauses.append(f"lower(CAST({_column(dataset, 'transaction_type')} AS VARCHAR)) = lower(?)"); parameters.append(status)
    return (" AND ".join(clauses), parameters) if clauses else None


def _filter_options(dataset: BankStatementData) -> dict[str, Any]:
    minimum = maximum = None
    if "transaction_date" in dataset.mapping:
        result = dataset.query([("Minimum", f"min({_date(dataset)})"), ("Maximum", f"max({_date(dataset)})")], limit=1)
        if result.rows:
            minimum, maximum = result.rows[0]
            minimum = str(minimum)[:10] if minimum else None
            maximum = str(maximum)[:10] if maximum else None
    return {"statuses": dataset.status_values(), "min_date": minimum, "max_date": maximum, "status_label": "Transaction type"}
