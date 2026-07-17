from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from .domain import FieldDefinition, normalize
from .engine import Dataset, QueryResult, quote_identifier


BUDGET_FIELDS = (
    FieldDefinition("budget_id", "Budget record ID", "dimension", ("record id", "plan id", "budget line id"), True),
    FieldDefinition("period", "Period", "date", ("month", "reporting period", "budget period", "date"), True),
    FieldDefinition("line_item", "Budget line item", "dimension", ("account", "category", "expense line", "revenue line"), True),
    FieldDefinition("account_type", "Account type", "dimension", ("type", "revenue or cost", "income expense type")),
    FieldDefinition("department", "Department", "dimension", ("team", "business unit", "function")),
    FieldDefinition("cost_center", "Cost center", "dimension", ("cost centre", "business center", "profit center")),
    FieldDefinition("project", "Project", "dimension", ("initiative", "campaign", "program")),
    FieldDefinition("owner", "Budget owner", "dimension", ("manager", "responsible person", "budget holder")),
    FieldDefinition("market", "Market", "dimension", ("country", "region", "source market")),
    FieldDefinition("destination", "Destination", "dimension", ("location", "route", "tour destination")),
    FieldDefinition("actual_amount", "Actual amount", "measure", ("actual", "actuals", "realized amount")),
    FieldDefinition("budget_amount", "Budget amount", "measure", ("budget", "plan amount", "approved budget")),
    FieldDefinition("forecast_amount", "Forecast amount", "measure", ("latest estimate", "reforecast", "expected amount")),
    FieldDefinition("committed_amount", "Committed amount", "measure", ("commitments", "purchase commitments", "contracted amount")),
    FieldDefinition("prior_year_amount", "Prior-year amount", "measure", ("last year", "previous year amount", "prior actual")),
)
BUDGET_FIELD_BY_KEY = {field.key: field for field in BUDGET_FIELDS}


def infer_budget_mapping(columns: list[str]) -> dict[str, str]:
    normalized = {column: normalize(column) for column in columns}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for exact_only in (True, False):
        for field in BUDGET_FIELDS:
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


class BudgetData(Dataset):
    def __init__(self, path: str, original_name: str, delete_file: bool = False):
        super().__init__(path, original_name, delete_file)
        self.mapping = infer_budget_mapping(self.columns)
        self.business_rules = {}

    def profile(self) -> dict[str, Any]:
        profile = super().profile()
        profile["analysis_mode"] = "budget"
        profile["semantic_fields"] = [{"key": f.key, "label": f.label, "required": f.required} for f in BUDGET_FIELDS]
        return profile

    def set_mapping(self, mapping: dict[str, str]) -> None:
        unknown = [field for field in mapping if field not in BUDGET_FIELD_BY_KEY]
        if unknown:
            raise ValueError(f"Unknown budget fields: {', '.join(unknown)}")
        invalid = [column for column in mapping.values() if column not in self.columns]
        if invalid:
            raise ValueError(f"Unknown source columns: {', '.join(invalid)}")
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("Each source column can only be mapped once.")
        self.mapping = dict(mapping)

    def status_values(self) -> list[str]:
        if "account_type" not in self.mapping:
            return []
        column = _column(self, "account_type")
        result = self.query([("Account type", column)], group_by=column, order_by="Account type", descending=False, limit=100)
        return [str(row[0]) for row in result.rows if row[0] is not None]


def budget_coverage(dataset: BudgetData) -> dict[str, Any]:
    mapped = set(dataset.mapping)
    definitions = [
        ("Budget variance", ["actual_amount", "budget_amount"]),
        ("Budget utilization", ["actual_amount", "budget_amount"]),
        ("Adverse performance", ["account_type", "actual_amount", "budget_amount"]),
        ("Forecast comparison", ["actual_amount", "forecast_amount"]),
        ("Commitment exposure", ["actual_amount", "budget_amount", "committed_amount"]),
        ("Prior-year growth", ["actual_amount", "prior_year_amount"]),
        ("Department accountability", ["department", "actual_amount", "budget_amount"]),
        ("Monthly budget trend", ["period", "actual_amount", "budget_amount"]),
    ]
    capabilities = []
    for name, required in definitions:
        missing = [field for field in required if field not in mapped]
        capabilities.append({"name": name, "status": "ready" if not missing else "partial", "missing": missing, "optional_missing": []})
    ready = sum(item["status"] == "ready" for item in capabilities)
    return {"mode": "budget", "ready": ready, "total": len(capabilities), "coverage_percent": round(100 * ready / len(capabilities), 1), "capabilities": capabilities}


def build_budget_report(dataset: BudgetData, start_date: date | None = None,
                        end_date: date | None = None, status_filter: str | None = None) -> dict[str, Any]:
    where = _where(dataset, start_date, end_date, status_filter)
    cards = [{"key": "records", "label": "Budget records", "value": _scalar(dataset, "count(*)", where), "format": "integer"}]
    if "line_item" in dataset.mapping:
        cards.append({"key": "line_items", "label": "Budget lines represented", "value": _scalar(dataset, f"count(DISTINCT {_column(dataset, 'line_item')})", where), "format": "integer"})
    for key, label, metric, fmt in (
        ("actual", "Actual amount", "actual", "currency"), ("budget", "Approved budget", "budget", "currency"),
        ("variance", "Actual less budget", "variance", "currency"), ("variance_rate", "Budget variance", "variance_rate", "percent"),
        ("utilization", "Budget utilization", "utilization", "percent"), ("adverse", "Adverse variance", "adverse", "currency"),
        ("forecast_gap", "Actual less forecast", "forecast_gap", "currency"),
        ("commitments", "Open commitments", "commitments", "currency"),
        ("budget_pressure", "Actual plus commitments over budget", "budget_pressure", "currency"),
        ("prior_growth", "Actual versus prior year", "prior_growth", "percent"),
    ):
        expression = _metric_expression(dataset, metric)
        if expression:
            cards.append({"key": key, "label": label, "value": _scalar(dataset, expression, where), "format": fmt})

    rankings = []
    for dimension, metric, title, fmt in (
        ("line_item", "adverse", "Adverse variance by line item", "currency"),
        ("line_item", "variance", "Actual less budget by line item", "currency"),
        ("department", "adverse", "Adverse variance by department", "currency"),
        ("department", "utilization", "Budget utilization by department", "percent"),
        ("cost_center", "budget_pressure", "Budget pressure by cost center", "currency"),
        ("project", "variance", "Budget variance by project", "currency"),
        ("owner", "adverse", "Adverse variance by budget owner", "currency"),
        ("market", "variance", "Budget variance by market", "currency"),
        ("destination", "actual", "Actual amount by destination", "currency"),
    ):
        if dimension not in dataset.mapping:
            continue
        expression = _metric_expression(dataset, metric)
        if not expression:
            continue
        d = _column(dataset, dimension)
        label = _metric_label(metric)[0]
        result = dataset.query([(BUDGET_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=8, where=where)
        rankings.append({"key": f"{dimension}_{metric}", "title": title, "format": fmt, "result": result.to_dict()})

    trend = None
    if "period" in dataset.mapping and {"actual_amount", "budget_amount"} <= set(dataset.mapping):
        period = f"strftime({_date(dataset, 'period')}, '%Y-%m')"
        select = [("Month", period), ("Actual", _metric_expression(dataset, "actual")), ("Budget", _metric_expression(dataset, "budget"))]
        if "forecast_amount" in dataset.mapping:
            select.append(("Forecast", _metric_expression(dataset, "forecast")))
        result = dataset.query(select, period, "Month", descending=False, limit=100, where=where)
        trend = {"title": "Monthly actual, budget, and forecast", "result": result.to_dict()}
    limitations = [] if trend else ["Budget trends require period, actual amount, and budget amount."]
    return {
        "analysis_mode": "budget", "title": "Budget versus actual report",
        "subtitle": f"Based on {cards[0]['value'] or 0:,} filtered budget records",
        "cards": cards, "rankings": rankings, "trend": trend, "alerts": [], "limitations": limitations,
        "filter_options": _filter_options(dataset),
        "active_filters": {"start_date": start_date.isoformat() if start_date else None, "end_date": end_date.isoformat() if end_date else None, "status": status_filter},
        "business_rules": {},
    }


@dataclass
class BudgetAnswer:
    summary: str
    result: QueryResult | None
    chart: dict[str, str]
    interpretation: dict[str, Any]
    clarification: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"summary": self.summary, "result": self.result.to_dict() if self.result else None, "chart": self.chart, "interpretation": self.interpretation, "clarification": self.clarification}


def answer_budget(dataset: BudgetData, question: str) -> BudgetAnswer:
    q = normalize(question)
    dimension = next((key for key, terms in {
        "line_item": ("line item", "budget line", "account", "category"), "account_type": ("account type", "revenue or cost", "type"),
        "department": ("department", "team", "business unit"), "cost_center": ("cost center", "cost centre", "profit center"),
        "project": ("project", "initiative", "campaign"), "owner": ("owner", "budget owner", "manager"),
        "market": ("market", "country", "region"), "destination": ("destination", "route", "location"),
    }.items() if key in dataset.mapping and any(term in q for term in terms)), None)

    metric = None
    if any(t in q for t in ("overspend", "over budget", "adverse variance", "revenue shortfall", "behind budget")): metric = "adverse"
    elif any(t in q for t in ("budget utilization", "budget used", "budget attainment")): metric = "utilization"
    elif any(t in q for t in ("variance percentage", "variance rate", "percent variance")): metric = "variance_rate"
    elif any(t in q for t in ("budget variance", "actual versus budget", "actual vs budget", "variance")): metric = "variance"
    elif any(t in q for t in ("forecast gap", "actual versus forecast", "actual vs forecast")): metric = "forecast_gap"
    elif any(t in q for t in ("commitment", "committed spend", "committed cost")): metric = "commitments"
    elif any(t in q for t in ("budget pressure", "actual plus commitments")): metric = "budget_pressure"
    elif any(t in q for t in ("prior year", "last year", "year over year", "year on year")): metric = "prior_growth"
    elif any(t in q for t in ("actual amount", "actual spend", "actual revenue", "actuals")): metric = "actual"
    elif any(t in q for t in ("approved budget", "budget amount", "total budget")): metric = "budget"

    if not metric:
        return _unsupported("Try ‘adverse variance by line item’, ‘budget utilization by department’, ‘actual versus budget by project’, ‘commitments by cost center’, or ‘actual versus prior year’. ")
    expression = _metric_expression(dataset, metric)
    if not expression:
        return _unsupported(_metric_requirement(metric))
    label, fmt = _metric_label(metric)
    if dimension:
        d = _column(dataset, dimension)
        ascending = any(t in q for t in ("lowest", "least", "smallest", "best"))
        result = dataset.query([(BUDGET_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, descending=not ascending, limit=10)
        return BudgetAnswer(f"{label} by {BUDGET_FIELD_BY_KEY[dimension].label.lower()}.", result, {"type": "bar", "x": result.columns[0], "y": label}, {"dimension": dimension, "metric": metric, "aggregation": _aggregation(metric), "format": fmt})
    result = dataset.query([(label, expression)], limit=1)
    value = result.rows[0][0] if result.rows else None
    summary = f"{label} is {_format_value(value, fmt)}." if value is not None else f"{label} is unavailable."
    return BudgetAnswer(summary, result, {"type": "none"}, {"metric": metric, "aggregation": _aggregation(metric), "format": fmt})


def _unsupported(clarification: str) -> BudgetAnswer:
    return BudgetAnswer("I couldn't map that question to a verified budget metric.", None, {"type": "none"}, {"analysis_mode": "budget", "supported": False}, clarification)


def _adverse_row(dataset: BudgetData) -> str | None:
    if not {"account_type", "actual_amount", "budget_amount"} <= set(dataset.mapping): return None
    kind, actual, budget = _column(dataset, "account_type"), _column(dataset, "actual_amount"), _column(dataset, "budget_amount")
    return f"CASE WHEN regexp_matches(lower(CAST({kind} AS VARCHAR)), 'revenue|income|sales') THEN greatest(coalesce({budget},0)-coalesce({actual},0),0) ELSE greatest(coalesce({actual},0)-coalesce({budget},0),0) END"


def _metric_expression(dataset: BudgetData, metric: str) -> str | None:
    mapped = set(dataset.mapping)
    if metric in {"actual", "budget", "forecast", "commitments"}:
        key = {"actual": "actual_amount", "budget": "budget_amount", "forecast": "forecast_amount", "commitments": "committed_amount"}[metric]
        return f"sum(coalesce({_column(dataset, key)},0))" if key in mapped else None
    if metric == "variance" and {"actual_amount", "budget_amount"} <= mapped:
        return f"sum({_column(dataset, 'actual_amount')}) - sum({_column(dataset, 'budget_amount')})"
    if metric == "variance_rate" and {"actual_amount", "budget_amount"} <= mapped:
        return f"100.0 * (sum({_column(dataset, 'actual_amount')}) - sum({_column(dataset, 'budget_amount')})) / nullif(abs(sum({_column(dataset, 'budget_amount')})),0)"
    if metric == "utilization" and {"actual_amount", "budget_amount"} <= mapped:
        return f"100.0 * sum({_column(dataset, 'actual_amount')}) / nullif(sum({_column(dataset, 'budget_amount')}),0)"
    if metric == "adverse":
        row = _adverse_row(dataset)
        return f"sum({row})" if row else None
    if metric == "forecast_gap" and {"actual_amount", "forecast_amount"} <= mapped:
        return f"sum({_column(dataset, 'actual_amount')}) - sum({_column(dataset, 'forecast_amount')})"
    if metric == "budget_pressure" and {"actual_amount", "budget_amount", "committed_amount"} <= mapped:
        return f"greatest(sum({_column(dataset, 'actual_amount')}) + sum({_column(dataset, 'committed_amount')}) - sum({_column(dataset, 'budget_amount')}),0)"
    if metric == "prior_growth" and {"actual_amount", "prior_year_amount"} <= mapped:
        return f"100.0 * (sum({_column(dataset, 'actual_amount')}) - sum({_column(dataset, 'prior_year_amount')})) / nullif(abs(sum({_column(dataset, 'prior_year_amount')})),0)"
    return None


def _metric_requirement(metric: str) -> str:
    return {
        "actual": "Map actual amount.", "budget": "Map budget amount.", "variance": "Map actual and budget amounts.",
        "variance_rate": "Map actual and budget amounts.", "utilization": "Map actual and budget amounts.",
        "adverse": "Map account type, actual amount, and budget amount.",
        "forecast_gap": "Map actual and forecast amounts.", "commitments": "Map committed amount.",
        "budget_pressure": "Map actual, budget, and committed amounts.", "prior_growth": "Map actual and prior-year amounts.",
    }.get(metric, "Map the required budget fields.")


def _metric_label(metric: str) -> tuple[str, str]:
    return {
        "actual": ("Actual amount", "currency"), "budget": ("Approved budget", "currency"),
        "variance": ("Actual less budget", "currency"), "variance_rate": ("Budget variance", "percent"),
        "utilization": ("Budget utilization", "percent"), "adverse": ("Adverse variance", "currency"),
        "forecast_gap": ("Actual less forecast", "currency"), "forecast": ("Forecast", "currency"),
        "commitments": ("Open commitments", "currency"), "budget_pressure": ("Actual plus commitments over budget", "currency"),
        "prior_growth": ("Actual versus prior year", "percent"),
    }[metric]


def _aggregation(metric: str) -> str:
    return "rate" if metric in {"variance_rate", "utilization", "prior_growth"} else "sum"


def _format_value(value: Any, fmt: str) -> str:
    if fmt == "currency": return f"{value:,.2f}"
    if fmt == "percent": return f"{value:.1f}%"
    return f"{value:,.0f}"


def _column(dataset: BudgetData, key: str) -> str:
    return quote_identifier(dataset.mapping[key])


def _date(dataset: BudgetData, key: str) -> str:
    column = _column(dataset, key)
    return f"coalesce(try_cast({column} AS TIMESTAMP), try_strptime(CAST({column} AS VARCHAR), '%Y-%m-%d'))"


def _scalar(dataset: BudgetData, expression: str, where=None):
    result = dataset.query([("value", expression)], limit=1, where=where)
    return result.rows[0][0] if result.rows else None


def _where(dataset: BudgetData, start_date: date | None, end_date: date | None, account_type: str | None):
    clauses, parameters = [], []
    if start_date or end_date:
        if "period" not in dataset.mapping: raise ValueError("Date filters require a mapped period column.")
        parsed = _date(dataset, "period")
        if start_date: clauses.append(f"CAST({parsed} AS DATE) >= ?"); parameters.append(start_date)
        if end_date: clauses.append(f"CAST({parsed} AS DATE) <= ?"); parameters.append(end_date)
    if account_type:
        if "account_type" not in dataset.mapping: raise ValueError("Account-type filters require a mapped account-type column.")
        clauses.append(f"lower(CAST({_column(dataset, 'account_type')} AS VARCHAR)) = lower(?)"); parameters.append(account_type)
    return (" AND ".join(clauses), parameters) if clauses else None


def _filter_options(dataset: BudgetData) -> dict[str, Any]:
    minimum = maximum = None
    if "period" in dataset.mapping:
        result = dataset.query([("Minimum", f"min({_date(dataset, 'period')})"), ("Maximum", f"max({_date(dataset, 'period')})")], limit=1)
        if result.rows:
            minimum, maximum = result.rows[0]; minimum = str(minimum)[:10] if minimum else None; maximum = str(maximum)[:10] if maximum else None
    return {"statuses": dataset.status_values(), "min_date": minimum, "max_date": maximum, "status_label": "Account type"}
