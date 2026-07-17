from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from .domain import FieldDefinition, normalize
from .engine import Dataset, QueryResult, quote_identifier


WORKFORCE_FIELDS = (
    FieldDefinition("employee_id", "Employee ID", "dimension", ("staff id", "worker id", "person id"), True),
    FieldDefinition("hire_date", "Hire date", "date", ("start date", "joining date", "employment date"), True),
    FieldDefinition("employment_status", "Employment status", "dimension", ("employee status", "staff status", "work status"), True),
    FieldDefinition("department", "Department", "dimension", ("team", "business unit", "function")),
    FieldDefinition("role", "Role", "dimension", ("job title", "position", "job role")),
    FieldDefinition("location", "Location", "dimension", ("office", "branch", "work location")),
    FieldDefinition("manager", "Manager", "dimension", ("line manager", "supervisor", "team lead")),
    FieldDefinition("employment_type", "Employment type", "dimension", ("contract type", "worker type", "full time part time")),
    FieldDefinition("termination_date", "Termination date", "date", ("exit date", "leaving date", "end date")),
    FieldDefinition("salary_cost", "Salary cost", "measure", ("payroll cost", "compensation", "salary", "employee cost")),
    FieldDefinition("fte", "FTE", "measure", ("full time equivalent", "fte value")),
    FieldDefinition("hours_worked", "Hours worked", "measure", ("worked hours", "total hours")),
    FieldDefinition("overtime_hours", "Overtime hours", "measure", ("overtime", "extra hours")),
    FieldDefinition("scheduled_work_days", "Scheduled work days", "measure", ("scheduled days", "available work days", "working days")),
    FieldDefinition("absence_days", "Absence days", "measure", ("sick days", "absent days", "unplanned absence")),
    FieldDefinition("leave_days", "Leave days", "measure", ("annual leave", "vacation days", "paid leave")),
    FieldDefinition("training_hours", "Training hours", "measure", ("learning hours", "development hours")),
    FieldDefinition("performance_score", "Performance score", "measure", ("performance rating", "appraisal score")),
    FieldDefinition("engagement_score", "Engagement score", "measure", ("employee engagement", "engagement rating", "survey score")),
    FieldDefinition("revenue_supported", "Revenue supported", "measure", ("revenue contribution", "supported revenue", "attributed revenue")),
)
WORKFORCE_FIELD_BY_KEY = {field.key: field for field in WORKFORCE_FIELDS}


def infer_workforce_mapping(columns: list[str]) -> dict[str, str]:
    normalized = {column: normalize(column) for column in columns}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for exact_only in (True, False):
        for field in WORKFORCE_FIELDS:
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


class WorkforceData(Dataset):
    def __init__(self, path: str, original_name: str, delete_file: bool = False):
        super().__init__(path, original_name, delete_file)
        self.mapping = infer_workforce_mapping(self.columns)
        self.business_rules = self._infer_rules()

    def _infer_rules(self) -> dict[str, list[str]]:
        values = self.status_values()
        return {
            "active_statuses": [value for value in values if any(term in value.lower() for term in ("active", "employed", "probation")) and "inactive" not in value.lower()],
            "terminated_statuses": [value for value in values if any(term in value.lower() for term in ("terminated", "resigned", "left", "leaver", "dismissed", "retired", "inactive"))],
        }

    def profile(self) -> dict[str, Any]:
        profile = super().profile()
        profile["analysis_mode"] = "workforce"
        profile["semantic_fields"] = [
            {"key": field.key, "label": field.label, "required": field.required}
            for field in WORKFORCE_FIELDS
        ]
        return profile

    def set_mapping(self, mapping: dict[str, str]) -> None:
        unknown = [field for field in mapping if field not in WORKFORCE_FIELD_BY_KEY]
        if unknown:
            raise ValueError(f"Unknown workforce fields: {', '.join(unknown)}")
        invalid = [column for column in mapping.values() if column not in self.columns]
        if invalid:
            raise ValueError(f"Unknown source columns: {', '.join(invalid)}")
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("Each source column can only be mapped once.")
        self.mapping = dict(mapping)
        self.business_rules = self._infer_rules()

    def status_values(self) -> list[str]:
        if "employment_status" not in self.mapping:
            return []
        column = _column(self, "employment_status")
        result = self.query([("Employment status", column)], group_by=column, order_by="Employment status", descending=False, limit=100)
        return [str(row[0]) for row in result.rows if row[0] is not None]


def workforce_coverage(dataset: WorkforceData) -> dict[str, Any]:
    mapped = set(dataset.mapping)
    definitions = [
        ("Headcount", ["employee_id", "employment_status"]),
        ("Turnover and retention", ["employee_id", "employment_status", "termination_date"]),
        ("Workforce cost", ["employee_id", "salary_cost"]),
        ("Capacity", ["fte"]),
        ("Attendance", ["absence_days", "scheduled_work_days"]),
        ("Overtime", ["overtime_hours", "hours_worked"]),
        ("Performance", ["performance_score"]),
        ("Engagement", ["engagement_score"]),
        ("Learning and development", ["training_hours", "employee_id"]),
        ("Hiring trend", ["hire_date", "employee_id"]),
    ]
    capabilities = []
    for name, required in definitions:
        missing = [field for field in required if field not in mapped]
        capabilities.append({"name": name, "status": "ready" if not missing else "partial", "missing": missing, "optional_missing": []})
    ready = sum(item["status"] == "ready" for item in capabilities)
    return {"mode": "workforce", "ready": ready, "total": len(capabilities), "coverage_percent": round(100 * ready / len(capabilities), 1), "capabilities": capabilities}


def build_workforce_report(dataset: WorkforceData, start_date: date | None = None,
                           end_date: date | None = None, status_filter: str | None = None) -> dict[str, Any]:
    where = _where(dataset, start_date, end_date, status_filter)
    active = _status_condition(dataset, dataset.business_rules.get("active_statuses", []))
    terminated = _termination_condition(dataset)
    employees = _column(dataset, "employee_id") if "employee_id" in dataset.mapping else None
    cards = [{"key": "records", "label": "Workforce records", "value": _scalar(dataset, "count(*)", where), "format": "integer"}]
    limitations: list[str] = []
    if employees:
        cards.append({"key": "employees", "label": "Employees represented", "value": _scalar(dataset, f"count(DISTINCT {employees})", where), "format": "integer"})
        if active:
            cards.append({"key": "active_headcount", "label": "Active headcount", "value": _scalar(dataset, f"count(DISTINCT CASE WHEN {active} THEN {employees} END)", where), "format": "integer"})
        if terminated:
            cards.append({"key": "terminations", "label": "Employees exited", "value": _scalar(dataset, f"count(DISTINCT CASE WHEN {terminated} THEN {employees} END)", where), "format": "integer"})
    for key, label, metric, fmt in (
        ("turnover_rate", "Employee turnover rate", "turnover_rate", "percent"),
        ("salary_cost", "Total salary cost", "salary_cost", "currency"),
        ("fte", "Total FTE", "fte", "number"),
        ("absence_rate", "Absence rate", "absence_rate", "percent"),
        ("overtime_rate", "Overtime share of hours", "overtime_rate", "percent"),
        ("performance", "Average performance score", "performance", "number"),
        ("engagement", "Average engagement score", "engagement", "number"),
        ("training", "Training hours per employee", "training_per_employee", "number"),
    ):
        expression = _metric_expression(dataset, metric, active, terminated)
        if expression:
            cards.append({"key": key, "label": label, "value": _scalar(dataset, expression, where), "format": fmt})

    rankings = []
    for dimension, metric, title, fmt in (
        ("department", "active_headcount", "Active headcount by department", "integer"),
        ("department", "salary_cost", "Salary cost by department", "currency"),
        ("department", "turnover_rate", "Turnover rate by department", "percent"),
        ("department", "absence_rate", "Absence rate by department", "percent"),
        ("department", "performance", "Performance by department", "number"),
        ("location", "active_headcount", "Active headcount by location", "integer"),
        ("employment_type", "active_headcount", "Headcount by employment type", "integer"),
        ("manager", "active_headcount", "Team size by manager", "integer"),
    ):
        if dimension not in dataset.mapping:
            continue
        expression = _metric_expression(dataset, metric, active, terminated)
        if not expression:
            continue
        d = _column(dataset, dimension)
        label = _metric_label(metric)[0]
        result = dataset.query([(WORKFORCE_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=8, where=where)
        rankings.append({"key": f"{dimension}_{metric}", "title": title, "format": fmt, "result": result.to_dict()})

    trend = None
    if "hire_date" in dataset.mapping and employees:
        period = f"strftime({_date(dataset, 'hire_date')}, '%Y-%m')"
        result = dataset.query([("Month", period), ("Employees hired", f"count(DISTINCT {employees})")], period, "Month", descending=False, limit=100, where=where)
        trend = {"title": "Monthly hiring trend", "result": result.to_dict()}
    else:
        limitations.append("Hiring trends require employee ID and hire date.")

    return {
        "analysis_mode": "workforce", "title": "Workforce performance report",
        "subtitle": f"Based on {cards[0]['value'] or 0:,} filtered workforce records",
        "cards": cards, "rankings": rankings, "trend": trend, "alerts": [], "limitations": limitations,
        "filter_options": _filter_options(dataset),
        "active_filters": {"start_date": start_date.isoformat() if start_date else None, "end_date": end_date.isoformat() if end_date else None, "status": status_filter},
        "business_rules": {},
    }


@dataclass
class WorkforceAnswer:
    summary: str
    result: QueryResult | None
    chart: dict[str, str]
    interpretation: dict[str, Any]
    clarification: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"summary": self.summary, "result": self.result.to_dict() if self.result else None, "chart": self.chart, "interpretation": self.interpretation, "clarification": self.clarification}


def answer_workforce(dataset: WorkforceData, question: str) -> WorkforceAnswer:
    q = normalize(question)
    active = _status_condition(dataset, dataset.business_rules.get("active_statuses", []))
    terminated = _termination_condition(dataset)
    dimension = next((key for key, terms in {
        "department": ("department", "team", "business unit"), "role": ("role", "job title", "position"),
        "location": ("location", "office", "branch"), "manager": ("manager", "supervisor", "team lead"),
        "employment_type": ("employment type", "contract type", "worker type"),
        "employment_status": ("employment status", "employee status", "status"),
    }.items() if key in dataset.mapping and any(term in q for term in terms)), None)

    metric = None
    if any(term in q for term in ("turnover", "attrition", "churn", "retention")):
        metric = "retention_rate" if "retention" in q else "turnover_rate"
    elif any(term in q for term in ("headcount", "how many employees", "employee count", "active employees", "staff count", "team size", "workforce size")):
        metric = "active_headcount" if active else "employees"
    elif any(term in q for term in ("salary", "payroll", "workforce cost", "staff cost", "employee cost")):
        metric = "salary_cost"
    elif "fte" in q or "full time equivalent" in q:
        metric = "fte"
    elif any(term in q for term in ("absence", "absenteeism", "sick days")):
        metric = "absence_rate"
    elif any(term in q for term in ("overtime", "extra hours")):
        metric = "overtime_rate"
    elif any(term in q for term in ("performance", "best performing", "appraisal")):
        metric = "performance"
    elif any(term in q for term in ("engagement", "employee survey", "morale")):
        metric = "engagement"
    elif any(term in q for term in ("training", "learning", "development hours")):
        metric = "training_per_employee"
    elif any(term in q for term in ("revenue per employee", "productivity", "revenue supported")):
        metric = "revenue_per_employee"
    elif any(term in q for term in ("tenure", "time to exit", "length of service")):
        metric = "tenure_days"
    elif any(term in q for term in ("exit", "termination", "leaver", "resigned")):
        metric = "terminations"

    if not metric:
        return _unsupported("Try ‘active headcount by department’, ‘turnover rate by department’, ‘salary cost by department’, ‘absence rate’, or ‘performance by team’.")
    expression = _metric_expression(dataset, metric, active, terminated)
    if not expression:
        return _unsupported(_metric_requirement(metric))
    label, fmt = _metric_label(metric)
    if dimension:
        d = _column(dataset, dimension)
        result = dataset.query([(WORKFORCE_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=10)
        return WorkforceAnswer(f"{label} by {WORKFORCE_FIELD_BY_KEY[dimension].label.lower()}.", result, {"type": "bar", "x": result.columns[0], "y": label}, {"dimension": dimension, "metric": metric, "aggregation": _aggregation(metric), "format": fmt})
    result = dataset.query([(label, expression)], limit=1)
    value = result.rows[0][0] if result.rows else None
    summary = f"{label} is {_format_value(value, fmt)}." if value is not None else f"{label} is unavailable."
    return WorkforceAnswer(summary, result, {"type": "none"}, {"metric": metric, "aggregation": _aggregation(metric), "format": fmt})


def _unsupported(clarification: str) -> WorkforceAnswer:
    return WorkforceAnswer("I couldn't map that question to a verified workforce metric.", None, {"type": "none"}, {"analysis_mode": "workforce", "supported": False}, clarification)


def _metric_expression(dataset: WorkforceData, metric: str, active: str | None, terminated: str | None) -> str | None:
    employees = _column(dataset, "employee_id") if "employee_id" in dataset.mapping else None
    if metric == "employees" and employees:
        return f"count(DISTINCT {employees})"
    if metric == "active_headcount" and employees and active:
        return f"count(DISTINCT CASE WHEN {active} THEN {employees} END)"
    if metric == "terminations" and employees and terminated:
        return f"count(DISTINCT CASE WHEN {terminated} THEN {employees} END)"
    if metric in {"turnover_rate", "retention_rate"} and employees and terminated:
        turnover = f"100.0 * count(DISTINCT CASE WHEN {terminated} THEN {employees} END) / nullif(count(DISTINCT {employees}), 0)"
        return f"100.0 - ({turnover})" if metric == "retention_rate" else turnover
    if metric == "salary_cost" and "salary_cost" in dataset.mapping:
        return f"sum({_column(dataset, 'salary_cost')})"
    if metric == "fte" and "fte" in dataset.mapping:
        return f"sum({_column(dataset, 'fte')})"
    if metric == "absence_rate" and {"absence_days", "scheduled_work_days"} <= set(dataset.mapping):
        return f"100.0 * sum({_column(dataset, 'absence_days')}) / nullif(sum({_column(dataset, 'scheduled_work_days')}), 0)"
    if metric == "overtime_rate" and {"overtime_hours", "hours_worked"} <= set(dataset.mapping):
        return f"100.0 * sum({_column(dataset, 'overtime_hours')}) / nullif(sum({_column(dataset, 'hours_worked')}), 0)"
    if metric == "performance" and "performance_score" in dataset.mapping:
        return f"avg({_column(dataset, 'performance_score')})"
    if metric == "engagement" and "engagement_score" in dataset.mapping:
        return f"avg({_column(dataset, 'engagement_score')})"
    if metric == "training_per_employee" and employees and "training_hours" in dataset.mapping:
        return f"sum({_column(dataset, 'training_hours')}) / nullif(count(DISTINCT {employees}), 0)"
    if metric == "revenue_per_employee" and employees and "revenue_supported" in dataset.mapping:
        return f"sum({_column(dataset, 'revenue_supported')}) / nullif(count(DISTINCT {employees}), 0)"
    if metric == "tenure_days" and {"hire_date", "termination_date"} <= set(dataset.mapping):
        return f"avg(date_diff('day', {_date(dataset, 'hire_date')}, {_date(dataset, 'termination_date')}))"
    return None


def _metric_requirement(metric: str) -> str:
    return {
        "employees": "Map employee ID.", "active_headcount": "Map employee ID and employment status with active values.",
        "terminations": "Map employee ID plus termination date or terminated statuses.",
        "turnover_rate": "Map employee ID plus termination date or terminated statuses.",
        "retention_rate": "Map employee ID plus termination date or terminated statuses.",
        "salary_cost": "Map salary cost.", "fte": "Map FTE.",
        "absence_rate": "Map absence days and scheduled work days.",
        "overtime_rate": "Map overtime hours and hours worked.", "performance": "Map performance score.",
        "engagement": "Map engagement score.", "training_per_employee": "Map training hours and employee ID.",
        "revenue_per_employee": "Map revenue supported and employee ID.",
        "tenure_days": "Map hire date and termination date.",
    }.get(metric, "Map the required workforce fields.")


def _metric_label(metric: str) -> tuple[str, str]:
    return {
        "employees": ("Employees represented", "integer"), "active_headcount": ("Active headcount", "integer"),
        "terminations": ("Employees exited", "integer"), "turnover_rate": ("Employee turnover rate", "percent"),
        "retention_rate": ("Employee retention rate", "percent"), "salary_cost": ("Salary cost", "currency"),
        "fte": ("FTE", "number"), "absence_rate": ("Absence rate", "percent"),
        "overtime_rate": ("Overtime share of hours", "percent"), "performance": ("Average performance score", "number"),
        "engagement": ("Average engagement score", "number"), "training_per_employee": ("Training hours per employee", "number"),
        "revenue_per_employee": ("Revenue supported per employee", "currency"), "tenure_days": ("Average tenure at exit (days)", "number"),
    }[metric]


def _aggregation(metric: str) -> str:
    if metric in {"turnover_rate", "retention_rate", "absence_rate", "overtime_rate"}:
        return "rate"
    if metric in {"performance", "engagement", "training_per_employee", "revenue_per_employee", "tenure_days"}:
        return "average"
    if metric in {"employees", "active_headcount", "terminations"}:
        return "distinct_count"
    return "sum"


def _format_value(value: Any, fmt: str) -> str:
    if fmt == "currency":
        return f"{value:,.2f}"
    if fmt == "percent":
        return f"{value:.1f}%"
    if fmt == "number":
        return f"{value:,.1f}"
    return f"{value:,.0f}"


def _column(dataset: WorkforceData, key: str) -> str:
    return quote_identifier(dataset.mapping[key])


def _date(dataset: WorkforceData, key: str) -> str:
    column = _column(dataset, key)
    return f"coalesce(try_cast({column} AS TIMESTAMP), try_strptime(CAST({column} AS VARCHAR), '%Y-%m-%d'))"


def _status_condition(dataset: WorkforceData, values: list[str]) -> str | None:
    if "employment_status" not in dataset.mapping or not values:
        return None
    literals = ", ".join("'" + value.lower().replace("'", "''") + "'" for value in values)
    return f"lower(CAST({_column(dataset, 'employment_status')} AS VARCHAR)) IN ({literals})"


def _termination_condition(dataset: WorkforceData) -> str | None:
    conditions = []
    statuses = _status_condition(dataset, dataset.business_rules.get("terminated_statuses", []))
    if statuses:
        conditions.append(statuses)
    if "termination_date" in dataset.mapping:
        conditions.append(f"{_date(dataset, 'termination_date')} IS NOT NULL")
    return "(" + " OR ".join(conditions) + ")" if conditions else None


def _scalar(dataset: WorkforceData, expression: str, where=None):
    result = dataset.query([("value", expression)], limit=1, where=where)
    return result.rows[0][0] if result.rows else None


def _where(dataset: WorkforceData, start_date: date | None, end_date: date | None, status: str | None):
    clauses, parameters = [], []
    if start_date or end_date:
        if "hire_date" not in dataset.mapping:
            raise ValueError("Date filters require a mapped hire-date column.")
        parsed = _date(dataset, "hire_date")
        if start_date:
            clauses.append(f"CAST({parsed} AS DATE) >= ?")
            parameters.append(start_date)
        if end_date:
            clauses.append(f"CAST({parsed} AS DATE) <= ?")
            parameters.append(end_date)
    if status:
        clauses.append(f"lower(CAST({_column(dataset, 'employment_status')} AS VARCHAR)) = lower(?)")
        parameters.append(status)
    return (" AND ".join(clauses), parameters) if clauses else None


def _filter_options(dataset: WorkforceData) -> dict[str, Any]:
    minimum = maximum = None
    if "hire_date" in dataset.mapping:
        result = dataset.query([("Minimum", f"min({_date(dataset, 'hire_date')})"), ("Maximum", f"max({_date(dataset, 'hire_date')})")], limit=1)
        if result.rows:
            minimum, maximum = result.rows[0]
            minimum = str(minimum)[:10] if minimum else None
            maximum = str(maximum)[:10] if maximum else None
    return {"statuses": dataset.status_values(), "min_date": minimum, "max_date": maximum, "status_label": "Employment status"}
