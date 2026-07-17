from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from .domain import FieldDefinition, normalize
from .engine import Dataset, QueryResult, quote_identifier


REPUTATION_FIELDS = (
    FieldDefinition("review_id", "Review ID", "dimension", ("feedback id", "survey id", "response id"), True),
    FieldDefinition("review_date", "Review date", "date", ("date", "submitted date", "survey date", "created at"), True),
    FieldDefinition("source", "Review source", "dimension", ("platform", "channel", "review site"), True),
    FieldDefinition("customer_segment", "Customer segment", "dimension", ("guest segment", "traveler type", "customer type")),
    FieldDefinition("market", "Market", "dimension", ("country", "region", "source market")),
    FieldDefinition("destination", "Destination", "dimension", ("location", "tour destination")),
    FieldDefinition("package", "Package", "dimension", ("product", "tour", "trip", "service")),
    FieldDefinition("salesperson", "Salesperson", "dimension", ("sales agent", "advisor", "consultant")),
    FieldDefinition("topic", "Feedback topic", "dimension", ("theme", "category", "issue", "complaint reason")),
    FieldDefinition("status", "Response status", "dimension", ("reply status", "review status", "case status")),
    FieldDefinition("sentiment", "Sentiment", "dimension", ("sentiment label", "tone", "polarity")),
    FieldDefinition("rating", "Rating", "measure", ("star rating", "review score", "satisfaction score")),
    FieldDefinition("nps_score", "NPS score", "measure", ("nps", "recommendation score", "likelihood to recommend")),
    FieldDefinition("response_time_hours", "Response time hours", "measure", ("reply time", "hours to respond", "response hours")),
    FieldDefinition("resolved", "Resolved", "dimension", ("issue resolved", "recovered", "closed")),
    FieldDefinition("refund_amount", "Refund amount", "measure", ("refund", "service recovery refund", "money back")),
    FieldDefinition("repeat_customer", "Repeat customer", "dimension", ("returning customer", "repeat guest", "loyal customer")),
)
REPUTATION_FIELD_BY_KEY = {field.key: field for field in REPUTATION_FIELDS}


def infer_reputation_mapping(columns: list[str]) -> dict[str, str]:
    normalized = {column: normalize(column) for column in columns}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for exact_only in (True, False):
        for field in REPUTATION_FIELDS:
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


class ReputationData(Dataset):
    def __init__(self, path: str, original_name: str, delete_file: bool = False):
        super().__init__(path, original_name, delete_file)
        self.mapping = infer_reputation_mapping(self.columns)
        self.business_rules = {}

    def profile(self) -> dict[str, Any]:
        profile = super().profile()
        profile["analysis_mode"] = "reputation"
        profile["semantic_fields"] = [{"key": f.key, "label": f.label, "required": f.required} for f in REPUTATION_FIELDS]
        return profile

    def set_mapping(self, mapping: dict[str, str]) -> None:
        unknown = [field for field in mapping if field not in REPUTATION_FIELD_BY_KEY]
        if unknown:
            raise ValueError(f"Unknown reputation fields: {', '.join(unknown)}")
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
        result = self.query([("Response status", column)], group_by=column, order_by="Response status", descending=False, limit=100)
        return [str(row[0]) for row in result.rows if row[0] is not None]


def reputation_coverage(dataset: ReputationData) -> dict[str, Any]:
    mapped = set(dataset.mapping)
    definitions = [
        ("Rating performance", ["rating"]),
        ("Net Promoter Score", ["nps_score"]),
        ("Positive and negative feedback", ["rating"] if "rating" in mapped else ["sentiment"]),
        ("Feedback themes", ["topic", "rating"]),
        ("Source reputation", ["source", "rating"]),
        ("Package and destination reputation", ["package", "rating"]),
        ("Response performance", ["response_time_hours"]),
        ("Monthly reputation trend", ["review_date", "rating"]),
    ]
    capabilities = []
    for name, required in definitions:
        missing = [field for field in required if field not in mapped]
        capabilities.append({"name": name, "status": "ready" if not missing else "partial", "missing": missing, "optional_missing": []})
    ready = sum(item["status"] == "ready" for item in capabilities)
    return {"mode": "reputation", "ready": ready, "total": len(capabilities), "coverage_percent": round(100 * ready / len(capabilities), 1), "capabilities": capabilities}


def build_reputation_report(dataset: ReputationData, start_date: date | None = None,
                            end_date: date | None = None, status_filter: str | None = None) -> dict[str, Any]:
    where = _where(dataset, start_date, end_date, status_filter)
    cards = [{"key": "reviews", "label": "Reviews and survey responses", "value": _scalar(dataset, "count(*)", where), "format": "integer"}]
    for key, label, metric, fmt in (
        ("average_rating", "Average rating", "average_rating", "number"),
        ("nps", "Net Promoter Score", "nps", "number"),
        ("positive_rate", "Positive review rate", "positive_rate", "percent"),
        ("negative_rate", "Negative review rate", "negative_rate", "percent"),
        ("response_rate", "Response rate", "response_rate", "percent"),
        ("response_time", "Average response time", "response_time", "number"),
        ("resolution_rate", "Recovery resolution rate", "resolution_rate", "percent"),
        ("refunds", "Review-linked refunds", "refunds", "currency"),
        ("repeat_share", "Repeat-customer share", "repeat_share", "percent"),
    ):
        expression = _metric_expression(dataset, metric)
        if expression:
            cards.append({"key": key, "label": label, "value": _scalar(dataset, expression, where), "format": fmt})

    rankings = []
    for dimension, metric, title, fmt in (
        ("topic", "negative_reviews", "Negative reviews by feedback topic", "integer"),
        ("source", "average_rating", "Average rating by review source", "number"),
        ("package", "nps", "Net Promoter Score by package", "number"),
        ("package", "average_rating", "Average rating by package", "number"),
        ("destination", "average_rating", "Average rating by destination", "number"),
        ("salesperson", "average_rating", "Average rating by salesperson", "number"),
        ("customer_segment", "nps", "Net Promoter Score by customer segment", "number"),
        ("market", "negative_rate", "Negative review rate by market", "percent"),
    ):
        if dimension not in dataset.mapping:
            continue
        expression = _metric_expression(dataset, metric)
        if not expression:
            continue
        d = _column(dataset, dimension)
        label = _metric_label(metric)[0]
        result = dataset.query([(REPUTATION_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, limit=8, where=where)
        rankings.append({"key": f"{dimension}_{metric}", "title": title, "format": fmt, "result": result.to_dict()})

    trend = None
    if "review_date" in dataset.mapping and "rating" in dataset.mapping:
        period = f"strftime({_date(dataset, 'review_date')}, '%Y-%m')"
        select = [("Month", period), ("Average rating", _metric_expression(dataset, "average_rating"))]
        if "nps_score" in dataset.mapping:
            select.append(("Net Promoter Score", _metric_expression(dataset, "nps")))
        result = dataset.query(select, period, "Month", descending=False, limit=100, where=where)
        trend = {"title": "Monthly rating and recommendation trend", "result": result.to_dict()}
    limitations = [] if trend else ["Reputation trends require review date and rating fields."]
    return {
        "analysis_mode": "reputation", "title": "Customer reviews and reputation report",
        "subtitle": f"Based on {cards[0]['value'] or 0:,} filtered reviews and survey responses",
        "cards": cards, "rankings": rankings, "trend": trend, "alerts": [], "limitations": limitations,
        "filter_options": _filter_options(dataset),
        "active_filters": {"start_date": start_date.isoformat() if start_date else None, "end_date": end_date.isoformat() if end_date else None, "status": status_filter},
        "business_rules": {},
    }


@dataclass
class ReputationAnswer:
    summary: str
    result: QueryResult | None
    chart: dict[str, str]
    interpretation: dict[str, Any]
    clarification: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"summary": self.summary, "result": self.result.to_dict() if self.result else None, "chart": self.chart, "interpretation": self.interpretation, "clarification": self.clarification}


def answer_reputation(dataset: ReputationData, question: str) -> ReputationAnswer:
    q = normalize(question)
    dimension = next((key for key, terms in {
        "source": ("source", "platform", "channel"), "customer_segment": ("customer segment", "guest segment", "traveler type"),
        "market": ("market", "country", "region"), "destination": ("destination", "location"),
        "package": ("package", "product", "tour", "trip"), "salesperson": ("salesperson", "sales agent", "advisor"),
        "topic": ("topic", "theme", "category", "issue"), "status": ("status", "response status"),
        "sentiment": ("sentiment", "tone"),
    }.items() if key in dataset.mapping and any(term in q for term in terms)), None)

    metric = None
    if any(t in q for t in ("net promoter", "nps", "recommendation score")): metric = "nps"
    elif any(t in q for t in ("negative review", "bad review", "detractor", "complaint count")): metric = "negative_reviews" if any(t in q for t in ("count", "number", "how many", "by topic")) else "negative_rate"
    elif any(t in q for t in ("positive review", "positive rate", "good review")): metric = "positive_rate"
    elif any(t in q for t in ("average rating", "rating", "review score", "star")): metric = "average_rating"
    elif any(t in q for t in ("response time", "reply time", "hours to respond")): metric = "response_time"
    elif any(t in q for t in ("response rate", "reply rate", "reviews answered")): metric = "response_rate"
    elif any(t in q for t in ("resolution rate", "recovery rate", "issues resolved")): metric = "resolution_rate"
    elif any(t in q for t in ("refund", "money back")): metric = "refunds"
    elif any(t in q for t in ("repeat customer", "returning customer", "loyal customer")): metric = "repeat_share"
    elif any(t in q for t in ("review count", "number of reviews", "how many reviews", "survey responses", "reviews")): metric = "reviews"

    if not metric:
        return _unsupported("Try ‘average rating by package’, ‘NPS by customer segment’, ‘negative reviews by topic’, ‘response time by source’, or ‘resolution rate’. ")
    expression = _metric_expression(dataset, metric)
    if not expression:
        return _unsupported(_metric_requirement(metric))
    label, fmt = _metric_label(metric)
    if dimension:
        d = _column(dataset, dimension)
        ascending = any(t in q for t in ("lowest", "worst", "slowest")) and metric in {"average_rating", "nps"}
        result = dataset.query([(REPUTATION_FIELD_BY_KEY[dimension].label, d), (label, expression)], d, label, descending=not ascending, limit=10)
        return ReputationAnswer(f"{label} by {REPUTATION_FIELD_BY_KEY[dimension].label.lower()}.", result, {"type": "bar", "x": result.columns[0], "y": label}, {"dimension": dimension, "metric": metric, "aggregation": _aggregation(metric), "format": fmt})
    result = dataset.query([(label, expression)], limit=1)
    value = result.rows[0][0] if result.rows else None
    summary = f"{label} is {_format_value(value, fmt)}." if value is not None else f"{label} is unavailable."
    return ReputationAnswer(summary, result, {"type": "none"}, {"metric": metric, "aggregation": _aggregation(metric), "format": fmt})


def _unsupported(clarification: str) -> ReputationAnswer:
    return ReputationAnswer("I couldn't map that question to a verified customer-reputation metric.", None, {"type": "none"}, {"analysis_mode": "reputation", "supported": False}, clarification)


def _positive_row(dataset: ReputationData) -> str | None:
    if "rating" in dataset.mapping:
        return f"CASE WHEN {_column(dataset, 'rating')} >= 4 THEN 1 ELSE 0 END"
    if "sentiment" in dataset.mapping:
        return f"CASE WHEN regexp_matches(lower(CAST({_column(dataset, 'sentiment')} AS VARCHAR)), 'positive|good|happy') THEN 1 ELSE 0 END"
    return None


def _negative_row(dataset: ReputationData) -> str | None:
    if "rating" in dataset.mapping:
        return f"CASE WHEN {_column(dataset, 'rating')} <= 2 THEN 1 ELSE 0 END"
    if "sentiment" in dataset.mapping:
        return f"CASE WHEN regexp_matches(lower(CAST({_column(dataset, 'sentiment')} AS VARCHAR)), 'negative|bad|unhappy') THEN 1 ELSE 0 END"
    return None


def _truthy(dataset: ReputationData, key: str) -> str | None:
    if key not in dataset.mapping:
        return None
    return f"regexp_matches(lower(CAST({_column(dataset, key)} AS VARCHAR)), '^(yes|true|1|resolved|closed)$')"


def _metric_expression(dataset: ReputationData, metric: str) -> str | None:
    mapped = set(dataset.mapping)
    if metric == "reviews": return "count(*)"
    if metric == "average_rating" and "rating" in mapped: return f"avg({_column(dataset, 'rating')})"
    if metric == "nps" and "nps_score" in mapped:
        score = _column(dataset, "nps_score")
        return f"100.0 * (sum(CASE WHEN {score} >= 9 THEN 1 ELSE 0 END) - sum(CASE WHEN {score} <= 6 THEN 1 ELSE 0 END)) / nullif(count({score}),0)"
    if metric in {"positive_rate", "negative_rate", "negative_reviews"}:
        row = _positive_row(dataset) if metric == "positive_rate" else _negative_row(dataset)
        if not row: return None
        return f"100.0 * sum({row}) / nullif(count(*),0)" if metric != "negative_reviews" else f"sum({row})"
    if metric == "response_time" and "response_time_hours" in mapped: return f"avg({_column(dataset, 'response_time_hours')})"
    if metric == "response_rate":
        if "response_time_hours" in mapped: return f"100.0 * count({_column(dataset, 'response_time_hours')}) / nullif(count(*),0)"
        if "status" in mapped: return f"100.0 * sum(CASE WHEN regexp_matches(lower(CAST({_column(dataset, 'status')} AS VARCHAR)), 'responded|replied|closed') THEN 1 ELSE 0 END) / nullif(count(*),0)"
    if metric == "resolution_rate":
        condition = _truthy(dataset, "resolved")
        return f"100.0 * sum(CASE WHEN {condition} THEN 1 ELSE 0 END) / nullif(count(*),0)" if condition else None
    if metric == "refunds" and "refund_amount" in mapped: return f"sum(coalesce({_column(dataset, 'refund_amount')},0))"
    if metric == "repeat_share":
        condition = _truthy(dataset, "repeat_customer")
        return f"100.0 * sum(CASE WHEN {condition} THEN 1 ELSE 0 END) / nullif(count(*),0)" if condition else None
    return None


def _metric_requirement(metric: str) -> str:
    return {
        "average_rating": "Map a numeric rating field.", "nps": "Map a 0–10 NPS score.",
        "positive_rate": "Map rating or structured sentiment.", "negative_rate": "Map rating or structured sentiment.",
        "negative_reviews": "Map rating or structured sentiment.", "response_time": "Map response time in hours.",
        "response_rate": "Map response time or response status.", "resolution_rate": "Map a resolved flag.",
        "refunds": "Map refund amount.", "repeat_share": "Map a repeat-customer flag.",
    }.get(metric, "Map the required customer-reputation fields.")


def _metric_label(metric: str) -> tuple[str, str]:
    return {
        "reviews": ("Reviews", "integer"), "average_rating": ("Average rating", "number"),
        "nps": ("Net Promoter Score", "number"), "positive_rate": ("Positive review rate", "percent"),
        "negative_rate": ("Negative review rate", "percent"), "negative_reviews": ("Negative reviews", "integer"),
        "response_time": ("Average response hours", "number"), "response_rate": ("Response rate", "percent"),
        "resolution_rate": ("Recovery resolution rate", "percent"), "refunds": ("Review-linked refunds", "currency"),
        "repeat_share": ("Repeat-customer share", "percent"),
    }[metric]


def _aggregation(metric: str) -> str:
    if metric in {"average_rating", "response_time"}: return "average"
    if metric in {"nps", "positive_rate", "negative_rate", "response_rate", "resolution_rate", "repeat_share"}: return "rate"
    if metric == "refunds": return "sum"
    return "count"


def _format_value(value: Any, fmt: str) -> str:
    if fmt == "currency": return f"{value:,.2f}"
    if fmt == "percent": return f"{value:.1f}%"
    if fmt == "number": return f"{value:,.1f}"
    return f"{value:,.0f}"


def _column(dataset: ReputationData, key: str) -> str:
    return quote_identifier(dataset.mapping[key])


def _date(dataset: ReputationData, key: str) -> str:
    column = _column(dataset, key)
    return f"coalesce(try_cast({column} AS TIMESTAMP), try_strptime(CAST({column} AS VARCHAR), '%Y-%m-%d'))"


def _scalar(dataset: ReputationData, expression: str, where=None):
    result = dataset.query([("value", expression)], limit=1, where=where)
    return result.rows[0][0] if result.rows else None


def _where(dataset: ReputationData, start_date: date | None, end_date: date | None, status: str | None):
    clauses, parameters = [], []
    if start_date or end_date:
        if "review_date" not in dataset.mapping: raise ValueError("Date filters require a mapped review-date column.")
        parsed = _date(dataset, "review_date")
        if start_date: clauses.append(f"CAST({parsed} AS DATE) >= ?"); parameters.append(start_date)
        if end_date: clauses.append(f"CAST({parsed} AS DATE) <= ?"); parameters.append(end_date)
    if status:
        if "status" not in dataset.mapping: raise ValueError("Status filters require a mapped response-status column.")
        clauses.append(f"lower(CAST({_column(dataset, 'status')} AS VARCHAR)) = lower(?)"); parameters.append(status)
    return (" AND ".join(clauses), parameters) if clauses else None


def _filter_options(dataset: ReputationData) -> dict[str, Any]:
    minimum = maximum = None
    if "review_date" in dataset.mapping:
        result = dataset.query([("Minimum", f"min({_date(dataset, 'review_date')})"), ("Maximum", f"max({_date(dataset, 'review_date')})")], limit=1)
        if result.rows:
            minimum, maximum = result.rows[0]
            minimum = str(minimum)[:10] if minimum else None
            maximum = str(maximum)[:10] if maximum else None
    return {"statuses": dataset.status_values(), "min_date": minimum, "max_date": maximum, "status_label": "Response status"}
