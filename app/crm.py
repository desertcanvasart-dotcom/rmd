from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from .domain import FieldDefinition, normalize
from .engine import Dataset, QueryResult, quote_identifier


CRM_FIELDS = (
    FieldDefinition("lead_id", "Lead ID", "dimension", ("enquiry id", "inquiry id", "prospect id", "opportunity id"), True),
    FieldDefinition("created_date", "Created date", "date", ("lead date", "enquiry date", "inquiry date", "created at"), True),
    FieldDefinition("stage", "Pipeline stage", "dimension", ("lead stage", "status", "opportunity stage"), True),
    FieldDefinition("lead_source", "Lead source", "dimension", ("source", "channel", "marketing source")),
    FieldDefinition("salesperson", "Salesperson", "dimension", ("sales rep", "agent", "owner", "consultant")),
    FieldDefinition("market", "Market", "dimension", ("source market", "country", "region")),
    FieldDefinition("destination", "Destination", "dimension", ("package", "tour", "product", "trip")),
    FieldDefinition("customer", "Customer", "dimension", ("account", "client", "customer id")),
    FieldDefinition("quote_value", "Quote value", "measure", ("quoted value", "opportunity value", "deal value", "amount")),
    FieldDefinition("expected_value", "Expected value", "measure", ("weighted value", "forecast value", "expected revenue")),
    FieldDefinition("probability", "Win probability", "measure", ("probability", "likelihood", "win probability")),
    FieldDefinition("won_value", "Won value", "measure", ("booked value", "closed value", "sale value", "won revenue")),
    FieldDefinition("close_date", "Close date", "date", ("won date", "lost date", "closed date")),
    FieldDefinition("lost_reason", "Lost reason", "dimension", ("loss reason", "lost reason", "reason lost")),
)
CRM_FIELD_BY_KEY = {field.key: field for field in CRM_FIELDS}


def infer_crm_mapping(columns: list[str]) -> dict[str, str]:
    normalized = {column: normalize(column) for column in columns}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for exact_only in (True, False):
        for field in CRM_FIELDS:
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


class CRMData(Dataset):
    def __init__(self, path: str, original_name: str, delete_file: bool = False):
        super().__init__(path, original_name, delete_file)
        self.mapping = infer_crm_mapping(self.columns)
        self.business_rules = {
            "won_stages": [value for value in self.status_values() if any(term in value.lower() for term in ("won", "booked", "converted", "closed won"))],
            "lost_stages": [value for value in self.status_values() if any(term in value.lower() for term in ("lost", "closed lost", "rejected", "cancel"))],
        }

    def profile(self) -> dict[str, Any]:
        profile = super().profile()
        profile["analysis_mode"] = "crm"
        profile["semantic_fields"] = [{"key": field.key, "label": field.label, "required": field.required} for field in CRM_FIELDS]
        return profile

    def set_mapping(self, mapping: dict[str, str]) -> None:
        unknown = [field for field in mapping if field not in CRM_FIELD_BY_KEY]
        if unknown:
            raise ValueError(f"Unknown CRM fields: {', '.join(unknown)}")
        invalid = [column for column in mapping.values() if column not in self.columns]
        if invalid:
            raise ValueError(f"Unknown source columns: {', '.join(invalid)}")
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("Each source column can only be mapped once.")
        self.mapping = dict(mapping)
        self.business_rules = {
            "won_stages": [value for value in self.status_values() if any(term in value.lower() for term in ("won", "booked", "converted", "closed won"))],
            "lost_stages": [value for value in self.status_values() if any(term in value.lower() for term in ("lost", "closed lost", "rejected", "cancel"))],
        }

    def status_values(self) -> list[str]:
        if "stage" not in self.mapping:
            return []
        column = _column(self, "stage")
        result = self.query([("Stage", column)], group_by=column, order_by="Stage", descending=False, limit=100)
        return [str(row[0]) for row in result.rows if row[0] is not None]


def crm_coverage(dataset: CRMData) -> dict[str, Any]:
    mapped = set(dataset.mapping)
    definitions = [
        ("Pipeline volume", ["lead_id", "stage"]),
        ("Lead conversion", ["lead_id", "stage"]),
        ("Pipeline value", ["stage", "quote_value"]),
        ("Channel performance", ["lead_source", "stage"]),
        ("Salesperson performance", ["salesperson", "stage"]),
        ("Loss analysis", ["stage", "lost_reason"]),
        ("Sales-cycle duration", ["created_date", "close_date", "stage"]),
        ("Pipeline trends", ["created_date", "stage"]),
    ]
    capabilities = []
    for name, required in definitions:
        missing = [field for field in required if field not in mapped]
        capabilities.append({"name": name, "status": "ready" if not missing else "partial", "missing": missing, "optional_missing": []})
    ready = sum(item["status"] == "ready" for item in capabilities)
    return {"mode": "crm", "ready": ready, "total": len(capabilities), "coverage_percent": round(100 * ready / len(capabilities), 1), "capabilities": capabilities}


def build_crm_report(dataset: CRMData, start_date: date | None = None,
                     end_date: date | None = None, stage_filter: str | None = None) -> dict[str, Any]:
    where = _where(dataset, start_date, end_date, stage_filter)
    won = _stage_condition(dataset, dataset.business_rules.get("won_stages", []))
    lost = _stage_condition(dataset, dataset.business_rules.get("lost_stages", []))
    cards = [{"key": "leads", "label": "Total leads", "value": _scalar(dataset, "count(*)", where), "format": "integer"}]
    limitations: list[str] = []
    if won:
        cards.extend([
            {"key": "won_leads", "label": "Won leads", "value": _scalar(dataset, f"sum(CASE WHEN {won} THEN 1 ELSE 0 END)", where), "format": "integer"},
            {"key": "conversion_rate", "label": "Lead conversion rate", "value": _scalar(dataset, f"100.0 * sum(CASE WHEN {won} THEN 1 ELSE 0 END) / nullif(count(*), 0)", where), "format": "percent"},
        ])
    else:
        limitations.append("Conversion requires a mapped stage with recognizable won values.")
    value_key = "expected_value" if "expected_value" in dataset.mapping else ("quote_value" if "quote_value" in dataset.mapping else None)
    if value_key:
        expression = _column(dataset, value_key)
        open_condition = f"NOT ({won}) AND NOT ({lost})" if won and lost else (f"NOT ({won})" if won else "TRUE")
        cards.append({"key": "pipeline_value", "label": "Open pipeline value", "value": _scalar(dataset, f"sum(CASE WHEN {open_condition} THEN {expression} ELSE 0 END)", where), "format": "currency"})
    if won and ("won_value" in dataset.mapping or "quote_value" in dataset.mapping):
        value = _column(dataset, "won_value" if "won_value" in dataset.mapping else "quote_value")
        cards.append({"key": "won_value", "label": "Won value", "value": _scalar(dataset, f"sum(CASE WHEN {won} THEN {value} ELSE 0 END)", where), "format": "currency"})
    if won and {"created_date", "close_date"} <= set(dataset.mapping):
        cycle = f"date_diff('day', {_date(dataset, 'created_date')}, {_date(dataset, 'close_date')})"
        cards.append({"key": "sales_cycle", "label": "Average sales cycle", "value": _scalar(dataset, f"avg(CASE WHEN {won} THEN {cycle} END)", where), "format": "number"})

    rankings = []
    for dimension, title in (("stage", "Leads by pipeline stage"), ("lead_source", "Leads by source"), ("salesperson", "Leads by salesperson"), ("destination", "Leads by destination"), ("lost_reason", "Most common lost reasons")):
        if dimension in dataset.mapping:
            d = _column(dataset, dimension)
            result = dataset.query([(CRM_FIELD_BY_KEY[dimension].label, d), ("Leads", "count(*)")], d, "Leads", limit=8, where=where)
            rankings.append({"key": dimension, "title": title, "format": "integer", "result": result.to_dict()})

    trend = None
    if "created_date" in dataset.mapping:
        period = f"strftime({_date(dataset, 'created_date')}, '%Y-%m')"
        select = [("Month", period), ("Leads", "count(*)")]
        if won:
            select.append(("Won leads", f"sum(CASE WHEN {won} THEN 1 ELSE 0 END)"))
        result = dataset.query(select, period, "Month", descending=False, limit=100, where=where)
        trend = {"title": "Monthly leads and wins", "result": result.to_dict()}
    else:
        limitations.append("Pipeline trends require a mapped created-date column.")

    return {
        "analysis_mode": "crm",
        "title": "Sales pipeline report", "subtitle": f"Based on {cards[0]['value'] or 0:,} filtered lead rows",
        "cards": cards, "rankings": rankings, "trend": trend, "alerts": [], "limitations": limitations,
        "filter_options": _filter_options(dataset),
        "active_filters": {"start_date": start_date.isoformat() if start_date else None, "end_date": end_date.isoformat() if end_date else None, "status": stage_filter},
        "business_rules": {},
    }


@dataclass
class CRMAnswer:
    summary: str
    result: QueryResult | None
    chart: dict[str, str]
    interpretation: dict[str, Any]
    clarification: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"summary": self.summary, "result": self.result.to_dict() if self.result else None, "chart": self.chart, "interpretation": self.interpretation, "clarification": self.clarification}


def answer_crm(dataset: CRMData, question: str) -> CRMAnswer:
    q = normalize(question)
    won = _stage_condition(dataset, dataset.business_rules.get("won_stages", []))
    lost = _stage_condition(dataset, dataset.business_rules.get("lost_stages", []))
    dimension = next((key for key, terms in {
        "stage": ("stage", "pipeline"), "lead_source": ("lead source", "source", "channel"),
        "salesperson": ("salesperson", "sales rep", "agent"), "destination": ("destination", "package", "product"),
        "market": ("market", "country"), "lost_reason": ("lost reason", "loss reason", "why.*lost"),
    }.items() if key in dataset.mapping and any(re.search(term, q) for term in terms)), None)
    if "conversion" in q or "win rate" in q:
        if not won:
            return _unsupported("Map a stage column containing recognizable won values.")
        if dimension and dimension != "stage":
            d = _column(dataset, dimension)
            result = dataset.query([(CRM_FIELD_BY_KEY[dimension].label, d), ("Conversion rate", f"100.0 * sum(CASE WHEN {won} THEN 1 ELSE 0 END) / nullif(count(*), 0)")], d, "Conversion rate", limit=10)
            return CRMAnswer(f"Conversion rate by {CRM_FIELD_BY_KEY[dimension].label.lower()}.", result, {"type": "bar", "x": result.columns[0], "y": "Conversion rate"}, {"dimension": dimension, "metric": "conversion_rate", "aggregation": "rate"})
        result = dataset.query([("Conversion rate", f"100.0 * sum(CASE WHEN {won} THEN 1 ELSE 0 END) / nullif(count(*), 0)")], limit=1)
        value = result.rows[0][0] if result.rows else None
        return CRMAnswer(f"Lead conversion rate is {value:.1f}%." if value is not None else "Conversion rate is unavailable.", result, {"type": "none"}, {"metric": "conversion_rate", "aggregation": "rate"})
    if any(term in q for term in ("pipeline value", "pipeline worth", "forecast value", "expected value")):
        key = "expected_value" if "expected_value" in dataset.mapping else ("quote_value" if "quote_value" in dataset.mapping else None)
        if not key:
            return _unsupported("Map quote value or expected value to calculate pipeline value.")
        open_condition = f"NOT ({won}) AND NOT ({lost})" if won and lost else (f"NOT ({won})" if won else "TRUE")
        where = (open_condition, [])
        if dimension:
            d = _column(dataset, dimension)
            result = dataset.query([(CRM_FIELD_BY_KEY[dimension].label, d), ("Open pipeline value", f"sum({_column(dataset, key)})")], d, "Open pipeline value", limit=10, where=where)
            return CRMAnswer(f"Open pipeline value by {CRM_FIELD_BY_KEY[dimension].label.lower()}.", result, {"type": "bar", "x": result.columns[0], "y": "Open pipeline value"}, {"dimension": dimension, "metric": "open_pipeline_value", "aggregation": "sum"})
        result = dataset.query([("Open pipeline value", f"sum({_column(dataset, key)})")], limit=1, where=where)
        value = result.rows[0][0] if result.rows else None
        return CRMAnswer(f"Open pipeline value is {value:,.2f}." if value is not None else "Pipeline value is unavailable.", result, {"type": "none"}, {"metric": "open_pipeline_value", "aggregation": "sum"})
    if "lost" in q and ("reason" in q or "why" in q) and "lost_reason" in dataset.mapping:
        d = _column(dataset, "lost_reason")
        where = (lost, []) if lost else None
        result = dataset.query([("Lost reason", d), ("Lost leads", "count(*)")], d, "Lost leads", limit=10, where=where)
        return CRMAnswer("The most common recorded lost-lead reasons are shown below.", result, {"type": "bar", "x": "Lost reason", "y": "Lost leads"}, {"dimension": "lost_reason", "metric": "leads", "aggregation": "count"})
    if any(term in q for term in ("sales cycle", "time to close", "days to close")):
        if not won or not {"created_date", "close_date"} <= set(dataset.mapping):
            return _unsupported("Map created date, close date, and stage to calculate the sales cycle.")
        expression = f"avg(CASE WHEN {won} THEN date_diff('day', {_date(dataset, 'created_date')}, {_date(dataset, 'close_date')}) END)"
        result = dataset.query([("Average days to close", expression)], limit=1)
        value = result.rows[0][0] if result.rows else None
        return CRMAnswer(f"Won leads take {value:.1f} days to close on average." if value is not None else "Sales-cycle duration is unavailable.", result, {"type": "none"}, {"metric": "sales_cycle_days", "aggregation": "average"})
    if dimension and any(term in q for term in ("how many", "count", "leads by", "enquiries by", "inquiries by")):
        d = _column(dataset, dimension)
        result = dataset.query([(CRM_FIELD_BY_KEY[dimension].label, d), ("Leads", "count(*)")], d, "Leads", limit=10)
        return CRMAnswer(f"Lead count by {CRM_FIELD_BY_KEY[dimension].label.lower()}.", result, {"type": "bar", "x": result.columns[0], "y": "Leads"}, {"dimension": dimension, "metric": "leads", "aggregation": "count"})
    return _unsupported("Try ‘conversion rate by lead source’, ‘pipeline value by stage’, ‘why are leads lost?’, or ‘average sales cycle’. ")


def _unsupported(clarification: str) -> CRMAnswer:
    return CRMAnswer("I couldn't map that question to a verified CRM metric.", None, {"type": "none"}, {"analysis_mode": "crm", "supported": False}, clarification)


def _column(dataset: CRMData, key: str) -> str:
    return quote_identifier(dataset.mapping[key])


def _date(dataset: CRMData, key: str) -> str:
    column = _column(dataset, key)
    return f"coalesce(try_cast({column} AS TIMESTAMP), try_strptime(CAST({column} AS VARCHAR), '%Y-%m-%d'))"


def _stage_condition(dataset: CRMData, values: list[str]) -> str | None:
    if "stage" not in dataset.mapping or not values:
        return None
    literals = ", ".join("'" + value.lower().replace("'", "''") + "'" for value in values)
    return f"lower(CAST({_column(dataset, 'stage')} AS VARCHAR)) IN ({literals})"


def _scalar(dataset: CRMData, expression: str, where=None):
    result = dataset.query([("value", expression)], limit=1, where=where)
    return result.rows[0][0] if result.rows else None


def _where(dataset: CRMData, start_date: date | None, end_date: date | None, stage: str | None):
    clauses, parameters = [], []
    if start_date or end_date:
        if "created_date" not in dataset.mapping:
            raise ValueError("Date filters require a mapped created-date column.")
        parsed = _date(dataset, "created_date")
        if start_date:
            clauses.append(f"CAST({parsed} AS DATE) >= ?")
            parameters.append(start_date)
        if end_date:
            clauses.append(f"CAST({parsed} AS DATE) <= ?")
            parameters.append(end_date)
    if stage:
        clauses.append(f"lower(CAST({_column(dataset, 'stage')} AS VARCHAR)) = lower(?)")
        parameters.append(stage)
    return (" AND ".join(clauses), parameters) if clauses else None


def _filter_options(dataset: CRMData) -> dict[str, Any]:
    minimum = maximum = None
    if "created_date" in dataset.mapping:
        result = dataset.query([("Minimum", f"min({_date(dataset, 'created_date')})"), ("Maximum", f"max({_date(dataset, 'created_date')})")], limit=1)
        if result.rows:
            minimum, maximum = result.rows[0]
            minimum = str(minimum)[:10] if minimum else None
            maximum = str(maximum)[:10] if maximum else None
    return {"statuses": dataset.status_values(), "min_date": minimum, "max_date": maximum, "status_label": "Pipeline stage"}
