from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .domain import FIELD_BY_KEY, normalize
from .engine import Dataset, QueryResult, quote_identifier
from .semantics import business_scope_where, status_membership


@dataclass
class Answer:
    summary: str
    result: QueryResult | None
    chart: dict[str, str]
    interpretation: dict[str, Any]
    clarification: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "summary": self.summary,
            "result": self.result.to_dict() if self.result else None,
            "chart": self.chart,
            "interpretation": self.interpretation,
            "clarification": self.clarification,
        }


DIMENSIONS = ("package", "market", "salesperson", "lead_source", "status", "booking_date")
MEASURES = ("net_profit", "revenue", "supplier_cost", "pax")


def answer(dataset: Dataset, question: str) -> Answer:
    response = _answer(dataset, question)
    scope = dataset.business_rules.get("reporting_scope", "all")
    if scope != "all" and response.result is not None and response.interpretation.get("metric") != "cancellation_rate":
        response.interpretation["reporting_scope"] = scope
        label = "cancelled bookings excluded" if scope == "exclude_cancelled" else "confirmed bookings only"
        response.summary += f" Management reporting scope: {label}."
    profit_definition = dataset.business_rules.get("profit_definition", "mapped_net_profit")
    if profit_definition == "revenue_minus_supplier_cost" and response.result is not None and (
        "profit" in normalize(question) or response.interpretation.get("metric") in {"net_profit", "profit_per_passenger"}
    ):
        response.interpretation["profit_definition"] = profit_definition
        response.summary += " Profit is calculated as revenue minus supplier cost."
    return response


def _answer(dataset: Dataset, question: str) -> Answer:
    q = normalize(question)
    dimension = _find_field(q, DIMENSIONS, dataset)
    measure = _find_field(q, MEASURES, dataset)
    top_match = re.search(r"\b(?:top|highest|best)\s*(\d+)?", q)
    limit = int(top_match.group(1)) if top_match and top_match.group(1) else (1 if "highest" in q else 10)

    if ("customer" in q and any(term in q for term in ("concentration", "concentrated", "few"))):
        return _customer_concentration(dataset)

    if any(term in q for term in ("recurring revenue", "one time revenue", "one-time revenue", "recurring versus", "recurring vs")):
        return _revenue_type_mix(dataset)

    if any(term in q for term in ("price volume", "volume price", "new customers", "growth drivers", "driving revenue growth")):
        return _growth_driver_decomposition(dataset)

    if any(term in q for term in ("one off", "one-off", "unusual booking", "large booking", "revenue anomaly", "material transaction")):
        return _material_booking_analysis(dataset)

    if any(term in q for term in ("unusual monthly", "monthly anomaly", "trend break", "unexpected month", "month over month anomaly")):
        return _monthly_movement_analysis(dataset)

    if any(term in q for term in ("cancellation rate", "cancelled rate", "canceled rate")):
        return _cancellation_rate(dataset)

    if any(term in q for term in ("conversion rate", "lead conversion", "booking conversion")):
        return _conversion_rate(dataset)

    if dimension and _is_profit_per_passenger(q):
        missing = [key for key in ("net_profit", "pax") if (key == "net_profit" and not _has_profit(dataset)) or (key != "net_profit" and key not in dataset.mapping)]
        if missing:
            labels = ", ".join(FIELD_BY_KEY[key].label for key in missing)
            return Answer(
                f"Profit per passenger needs mapped columns for: {labels}.", None,
                {"type": "none"}, {"dimension": dimension, "metric": "profit_per_passenger"},
                "Complete the field mapping and try again.",
            )
        return _profit_per_passenger(dataset, dimension, limit)

    if dimension and _is_discontinue_question(q):
        if not _has_profit(dataset):
            return Answer(
                f"Identifying the weakest {FIELD_BY_KEY[dimension].label.lower()} needs a mapped net-profit column.",
                None, {"type": "none"}, {"dimension": dimension, "metric": "net_profit"},
                "Map net profit or specify another decision metric.",
            )
        return _discontinue_candidate(dataset, dimension)

    if _is_channel_recommendation(q) and "lead_source" in dataset.mapping:
        if not _has_profit(dataset):
            return Answer(
                "A channel recommendation needs a mapped net-profit column.", None,
                {"type": "none"}, {"dimension": "lead_source", "metric": "net_profit"},
                "Map a net-profit column so I can compare channels on commercial value.",
            )
        return _channel_recommendation(dataset)

    if dimension and not measure and _is_best_dimension_question(q):
        if not _has_profit(dataset):
            return Answer(
                f"Comparing {FIELD_BY_KEY[dimension].label.lower()} needs a mapped net-profit column.",
                None, {"type": "none"}, {"dimension": dimension, "metric": "net_profit"},
                "Map a net-profit column or include another metric in the question, such as revenue or bookings.",
            )
        return _best_dimension_by_profit(dataset, dimension)

    is_count = (not measure and any(term in q for term in ("count", "how many", "number of", "bookings by"))) or "bookings by" in q
    if is_count and dimension:
        return _grouped_count(dataset, dimension, limit)

    aggregate = "avg" if any(term in q for term in ("average", "avg", "mean")) else "sum"
    if dimension and measure:
        return _grouped_measure(dataset, dimension, measure, aggregate, limit)

    if measure and any(term in q for term in ("total", "average", "avg", "mean")):
        return _single_measure(dataset, measure, aggregate)

    missing = [FIELD_BY_KEY[key].label for key in ("package", "revenue", "net_profit") if (key == "net_profit" and not _has_profit(dataset)) or (key != "net_profit" and key not in dataset.mapping)]
    suffix = f" The current file is also missing mapped fields: {', '.join(missing)}." if missing else ""
    return Answer(
        "I couldn't map that question to a verified travel metric.", None, {"type": "none"},
        {"supported": False},
        "Try ‘net profit by package’, ‘bookings by lead source’, or ‘cancellation rate’." + suffix,
    )


def _is_channel_recommendation(question: str) -> bool:
    channel_term = any(term in question for term in ("channel", "lead source", "marketing source"))
    decision_term = any(term in question for term in ("focus", "prioritize", "invest", "best", "recommend"))
    return channel_term and decision_term


def _is_best_dimension_question(question: str) -> bool:
    return any(term in question for term in ("best", "top", "highest performing", "focus on", "prioritize"))


def _is_discontinue_question(question: str) -> bool:
    return any(
        term in question for term in
        ("stop selling", "stop offering", "discontinue", "drop", "remove", "weakest", "worst")
    )


def _discontinue_candidate(dataset: Dataset, dimension: str) -> Answer:
    d = _column(dataset, dimension)
    profit = _profit_expression(dataset)
    label = FIELD_BY_KEY[dimension].label
    select = [(label, d), ("Total net profit", f"sum({profit})")]
    has_pax = "pax" in dataset.mapping
    if has_pax:
        select.append(("Profit per passenger", f"sum({profit}) / nullif(sum({_column(dataset, 'pax')}), 0)"))
    result = _query(dataset,
        select, group_by=d, order_by="Total net profit", descending=False, limit=1,
    )
    if not result.rows:
        summary = f"There is not enough data to compare {label.lower()}."
    else:
        weakest = result.rows[0]
        unit_note = f" and {weakest[2]:,.2f} profit per passenger" if has_pax else ""
        summary = (
            f"Review {weakest[0]} first. It has the lowest total net profit: "
            f"{weakest[1]:,.2f}{unit_note}. This identifies the weakest result in this file, "
            "but demand, strategic value, and fixed costs should be reviewed before discontinuing it."
        )
    return Answer(
        summary, result, {"type": "none"},
        {
            "dimension": dimension, "metric": "net_profit", "aggregation": "sum",
            "decision": "lowest_profit_review_candidate",
        },
    )


def _is_profit_per_passenger(question: str) -> bool:
    has_profit = "profit" in question
    per_person = any(
        term in question for term in
        ("per customer", "per person", "per passenger", "per pax", "per traveller", "per traveler")
    )
    return has_profit and per_person


def _profit_per_passenger(dataset: Dataset, dimension: str, limit: int) -> Answer:
    d = _column(dataset, dimension)
    profit = _profit_expression(dataset)
    pax = _column(dataset, "pax")
    metric = "Profit per passenger"
    expression = f"sum({profit}) / nullif(sum({pax}), 0)"
    result = _query(dataset,
        [(FIELD_BY_KEY[dimension].label, d), (metric, expression)],
        d, metric, limit=limit,
    )
    summary = (
        f"Profit per passenger by {FIELD_BY_KEY[dimension].label.lower()}, calculated as "
        "total net profit divided by total passengers."
    )
    return Answer(
        summary, result,
        {"type": "bar", "x": FIELD_BY_KEY[dimension].label, "y": metric},
        {
            "dimension": dimension, "metric": "profit_per_passenger",
            "calculation": "sum(net_profit) / sum(pax)",
        },
    )


def _best_dimension_by_profit(dataset: Dataset, dimension: str) -> Answer:
    d = _column(dataset, dimension)
    profit = _profit_expression(dataset)
    label = FIELD_BY_KEY[dimension].label
    result = _query(dataset,
        [(label, d), ("Total net profit", f"sum({profit})")],
        d, "Total net profit", limit=1,
    )
    if not result.rows:
        summary = f"There is not enough data to compare {label.lower()}."
    else:
        leader = result.rows[0]
        summary = (
            f"{leader[0]} is the best-performing {label.lower()} by total net profit: "
            f"{leader[1]:,.2f}. ‘Best’ is interpreted as highest profit."
        )
    return Answer(
        summary, result, {"type": "none"},
        {"dimension": dimension, "metric": "net_profit", "aggregation": "sum", "decision": "highest_profit"},
    )


def _channel_recommendation(dataset: Dataset) -> Answer:
    source = _column(dataset, "lead_source")
    profit = _profit_expression(dataset)
    result = _query(dataset,
        [("Lead source", source), ("Total net profit", f"sum({profit})")],
        source, "Total net profit", limit=6,
    )
    if not result.rows:
        summary = "There is not enough data to recommend a channel."
    else:
        leader = result.rows[0]
        summary = (
            f"Focus first on {leader[0]}; it generated the highest total net profit "
            f"in this file: {leader[1]:,.2f}. This recommendation is based on profit, "
            "not advertising cost or conversion rate."
        )
    return Answer(
        summary, result,
        {"type": "bar", "x": "Lead source", "y": "Total net profit"},
        {"dimension": "lead_source", "metric": "net_profit", "aggregation": "sum", "decision": "highest_profit"},
    )


def _find_field(question: str, keys: tuple[str, ...], dataset: Dataset) -> str | None:
    matches: list[tuple[int, str]] = []
    for key in keys:
        if key not in dataset.mapping and not (key == "net_profit" and _has_profit(dataset)):
            continue
        terms = {normalize(key), *(normalize(a) for a in FIELD_BY_KEY[key].aliases)}
        terms |= {term[:-1] for term in terms if term.endswith("s") and len(term) > 3}
        for term in terms:
            suffix = "s?" if " " not in term else ""
            if re.search(rf"\b{re.escape(term)}{suffix}\b", question):
                matches.append((len(term), key))
    return max(matches, default=(0, None))[1]


def _column(dataset: Dataset, field: str) -> str:
    return quote_identifier(dataset.mapping[field])


def _has_profit(dataset: Dataset) -> bool:
    return _profit_expression(dataset) is not None


def _profit_expression(dataset: Dataset) -> str | None:
    definition = dataset.business_rules.get("profit_definition", "mapped_net_profit")
    if definition == "revenue_minus_supplier_cost":
        if all(key in dataset.mapping for key in ("revenue", "supplier_cost")):
            return f"({_column(dataset, 'revenue')} - {_column(dataset, 'supplier_cost')})"
        return None
    return _column(dataset, "net_profit") if "net_profit" in dataset.mapping else None


def _measure_expression(dataset: Dataset, measure: str) -> str:
    if measure == "net_profit":
        expression = _profit_expression(dataset)
        if expression is None:
            raise ValueError("Profit definition cannot be calculated from the mapped fields.")
        return expression
    return _column(dataset, measure)


def _query(dataset: Dataset, *args, **kwargs):
    scope = business_scope_where(dataset)
    existing = kwargs.get("where")
    conditions = [condition for condition in (existing, scope) if condition]
    if conditions:
        kwargs["where"] = (
            " AND ".join(f"({condition[0]})" for condition in conditions),
            [value for condition in conditions for value in condition[1]],
        )
    return dataset.query(*args, **kwargs)


def _grouped_count(dataset: Dataset, dimension: str, limit: int) -> Answer:
    d = _column(dataset, dimension)
    result = _query(dataset, [(FIELD_BY_KEY[dimension].label, d), ("Bookings", "count(*)")], d, "Bookings", limit=limit)
    leader = result.rows[0] if result.rows else ["No data", 0]
    summary = f"{leader[0]} has the most bookings: {leader[1]:,.0f}." if limit == 1 else f"Booking count by {FIELD_BY_KEY[dimension].label.lower()}."
    return Answer(summary, result, {"type": "bar", "x": result.columns[0], "y": "Bookings"}, {"dimension": dimension, "metric": "booking_count", "aggregation": "count"})


def _grouped_measure(dataset: Dataset, dimension: str, measure: str, aggregate: str, limit: int) -> Answer:
    d, m = _column(dataset, dimension), _measure_expression(dataset, measure)
    metric_label = ("Average " if aggregate == "avg" else "Total ") + FIELD_BY_KEY[measure].label
    result = _query(dataset, [(FIELD_BY_KEY[dimension].label, d), (metric_label, f"{aggregate}({m})")], d, metric_label, limit=limit)
    if result.rows:
        leader = result.rows[0]
        summary = f"{leader[0]} has the highest {metric_label.lower()}: {leader[1]:,.2f}." if limit == 1 else f"{metric_label} by {FIELD_BY_KEY[dimension].label.lower()}."
    else:
        summary = "No matching data was found."
    return Answer(summary, result, {"type": "bar", "x": result.columns[0], "y": metric_label}, {"dimension": dimension, "metric": measure, "aggregation": aggregate})


def _single_measure(dataset: Dataset, measure: str, aggregate: str) -> Answer:
    m = _measure_expression(dataset, measure)
    label = ("Average " if aggregate == "avg" else "Total ") + FIELD_BY_KEY[measure].label
    result = _query(dataset, [(label, f"{aggregate}({m})")], limit=1)
    value = result.rows[0][0] if result.rows else 0
    return Answer(f"{label}: {value:,.2f}.", result, {"type": "none"}, {"metric": measure, "aggregation": aggregate})


def _cancellation_rate(dataset: Dataset) -> Answer:
    if "status" not in dataset.mapping:
        return Answer("Cancellation rate needs a mapped booking-status column.", None, {"type": "none"}, {"metric": "cancellation_rate"}, "Map the status column and try again.")
    status = _column(dataset, "status")
    condition = status_membership(status, dataset.business_rules.get("cancelled_statuses", []))
    expression = f"100.0 * sum(CASE WHEN {condition} THEN 1 ELSE 0 END) / nullif(count(*), 0)"
    result = dataset.query([("Cancellation rate (%)", expression)], limit=1)
    value = result.rows[0][0] if result.rows else 0
    definitions = ", ".join(dataset.business_rules.get("cancelled_statuses", [])) or "none"
    return Answer(f"The cancellation rate is {value:.1f}%, using these cancelled statuses: {definitions}.", result, {"type": "none"}, {"metric": "cancellation_rate", "aggregation": "ratio"})


def _conversion_rate(dataset: Dataset) -> Answer:
    if "status" not in dataset.mapping:
        return Answer("Conversion rate needs a mapped booking-status column.", None, {"type": "none"}, {"metric": "conversion_rate"}, "Map Status and define which values mean confirmed.")
    status = _column(dataset, "status")
    confirmed = status_membership(status, dataset.business_rules.get("confirmed_statuses", []))
    definition = dataset.business_rules.get("conversion_definition", "confirmed_bookings_over_all_rows")
    if definition == "confirmed_bookings_over_unique_leads":
        if "lead_id" not in dataset.mapping:
            return Answer("Lead conversion rate needs a mapped Lead ID column.", None, {"type": "none"}, {"metric": "conversion_rate", "conversion_definition": definition}, "Map Lead ID or change the conversion definition to use all rows.")
        lead = _column(dataset, "lead_id")
        numerator = f"count(DISTINCT CASE WHEN {confirmed} THEN {lead} END)"
        denominator = f"count(DISTINCT {lead})"
        denominator_label = "unique leads"
    else:
        numerator = f"sum(CASE WHEN {confirmed} THEN 1 ELSE 0 END)"
        denominator = "count(*)"
        denominator_label = "uploaded rows"
    expression = f"100.0 * {numerator} / nullif({denominator}, 0)"
    result = dataset.query([("Conversion rate (%)", expression)], limit=1)
    value = result.rows[0][0] if result.rows else 0
    confirmed_labels = ", ".join(dataset.business_rules.get("confirmed_statuses", [])) or "none"
    summary = f"The conversion rate is {value:.1f}%: confirmed statuses ({confirmed_labels}) divided by {denominator_label}."
    return Answer(summary, result, {"type": "none"}, {"metric": "conversion_rate", "aggregation": "ratio", "conversion_definition": definition})


def _customer_concentration(dataset: Dataset) -> Answer:
    missing = [FIELD_BY_KEY[key].label for key in ("customer", "revenue") if key not in dataset.mapping]
    if missing:
        return Answer(
            "Customer concentration cannot be calculated from the current mapping.", None,
            {"type": "none"}, {"metric": "customer_revenue_concentration"},
            f"Map these fields and try again: {', '.join(missing)}.",
        )
    customer, revenue = _column(dataset, "customer"), _column(dataset, "revenue")
    total = _query(dataset, [("Total revenue", f"sum({revenue})")], limit=1).rows[0][0]
    result = _query(dataset,
        [("Customer", customer), ("Revenue", f"sum({revenue})"),
         ("Revenue share (%)", f"100.0 * sum({revenue}) / nullif({total}, 0)")],
        group_by=customer, order_by="Revenue", limit=10,
    )
    top_share = result.rows[0][2] if result.rows else 0
    top_five_share = sum(row[2] for row in result.rows[:5])
    risk = "high" if top_share >= 25 or top_five_share >= 60 else "moderate" if top_share >= 15 else "low"
    leader = result.rows[0][0] if result.rows else "No customer"
    summary = f"Customer concentration is {risk}: {leader} contributes {top_share:.1f}% of revenue, and the top five contribute {top_five_share:.1f}%."
    return Answer(summary, result, {"type": "bar", "x": "Customer", "y": "Revenue share (%)"}, {"dimension": "customer", "metric": "customer_revenue_concentration", "risk": risk, "calculation": "customer revenue / total revenue"})


def _revenue_type_mix(dataset: Dataset) -> Answer:
    missing = [FIELD_BY_KEY[key].label for key in ("revenue_type", "revenue") if key not in dataset.mapping]
    if missing:
        return Answer(
            "Recurring versus one-time revenue cannot be calculated from the current mapping.", None,
            {"type": "none"}, {"metric": "revenue_type_mix"},
            f"Map these fields and try again: {', '.join(missing)}.",
        )
    revenue_type, revenue = _column(dataset, "revenue_type"), _column(dataset, "revenue")
    total = _query(dataset, [("Total revenue", f"sum({revenue})")], limit=1).rows[0][0]
    result = _query(dataset,
        [("Revenue type", revenue_type), ("Revenue", f"sum({revenue})"),
         ("Revenue share (%)", f"100.0 * sum({revenue}) / nullif({total}, 0)")],
        group_by=revenue_type, order_by="Revenue", limit=20,
    )
    recurring = sum(row[2] for row in result.rows if "recurr" in str(row[0]).lower())
    summary = f"Recurring-labelled bookings contribute {recurring:.1f}% of total revenue. The table preserves every source category so the classification remains auditable."
    return Answer(summary, result, {"type": "bar", "x": "Revenue type", "y": "Revenue share (%)"}, {"dimension": "revenue_type", "metric": "revenue_type_mix", "calculation": "revenue by source category / total revenue"})


def _growth_driver_decomposition(dataset: Dataset) -> Answer:
    required = ("booking_date", "revenue", "quantity")
    missing = [FIELD_BY_KEY[key].label for key in required if key not in dataset.mapping]
    if missing:
        return Answer(
            "Price-volume growth decomposition cannot be calculated from the current mapping.", None,
            {"type": "none"}, {"metric": "revenue_growth_decomposition"},
            f"Map these fields and try again: {', '.join(missing)}. Customer is additionally required to identify new-customer revenue.",
        )
    date, revenue, quantity = (_column(dataset, key) for key in required)
    parsed = f"coalesce(try_cast({date} AS TIMESTAMP), try_strptime(CAST({date} AS VARCHAR), '%Y-%m'))"
    period = f"strftime({parsed}, '%Y')"
    period_result = _query(dataset,
        [("Period", period), ("Revenue", f"sum({revenue})"), ("Quantity", f"sum({quantity})"),
         ("Average realized price", f"sum({revenue}) / nullif(sum({quantity}), 0)")],
        group_by=period, order_by="Period", descending=False, limit=100,
    )
    usable = [row for row in period_result.rows if row[0] is not None]
    if len(usable) < 2:
        return Answer(
            "At least two dated annual periods are required for growth decomposition.", None,
            {"type": "none"}, {"metric": "revenue_growth_decomposition"},
            "Provide transactions spanning at least two years, or add a reporting-period field.",
        )
    previous, latest = usable[-2], usable[-1]
    volume_effect = (latest[2] - previous[2]) * previous[3]
    price_effect = latest[2] * (latest[3] - previous[3])
    revenue_change = latest[1] - previous[1]
    new_customer_revenue = None
    if "customer" in dataset.mapping:
        customer = _column(dataset, "customer")
        scope = business_scope_where(dataset)
        scope_sql = f" WHERE {scope[0]}" if scope else ""
        sql = (
            f"WITH customer_period AS (SELECT {period} AS period, {customer} AS customer, "
            f"sum({revenue}) AS revenue FROM {dataset.table}{scope_sql} GROUP BY 1, 2) "
            "SELECT coalesce(sum(current.revenue), 0) FROM customer_period current "
            "WHERE current.period = ? AND NOT EXISTS (SELECT 1 FROM customer_period previous "
            "WHERE previous.period = ? AND previous.customer = current.customer)"
        )
        new_customer_revenue = dataset.connection.execute(
            sql, [*(scope[1] if scope else []), latest[0], previous[0]]
        ).fetchone()[0]
    rows = [
        ["Revenue change", revenue_change], ["Volume effect", volume_effect],
        ["Price effect", price_effect], ["New-customer revenue (overlapping lens)", new_customer_revenue],
    ]
    dominant = "volume" if abs(volume_effect) >= abs(price_effect) else "price"
    customer_note = f" Newly appearing customers contributed {new_customer_revenue:,.0f} of latest-period revenue; this overlaps the price-volume bridge and is not additive." if new_customer_revenue is not None else " Map Customer to quantify the new-customer contribution."
    summary = f"Revenue changed by {revenue_change:,.0f} from {previous[0]} to {latest[0]}. The larger bridge effect was {dominant}: volume contributed {volume_effect:,.0f}, while price contributed {price_effect:,.0f}.{customer_note}"
    return Answer(summary, QueryResult(["Driver", "Revenue impact"], rows, "volume effect = (Q1 − Q0) × P0; price effect = Q1 × (P1 − P0)"), {"type": "bar", "x": "Driver", "y": "Revenue impact"}, {"metric": "revenue_growth_decomposition", "comparison": f"{previous[0]}_to_{latest[0]}", "dominant_driver": dominant, "calculation": "sequential price-volume bridge; new-customer revenue shown as an overlapping lens"})


def _material_booking_analysis(dataset: Dataset) -> Answer:
    missing = [FIELD_BY_KEY[key].label for key in ("booking_id", "revenue") if key not in dataset.mapping]
    if missing:
        return Answer(
            "Material one-off bookings cannot be identified from the current mapping.", None,
            {"type": "none"}, {"metric": "material_booking_analysis"},
            f"Map these fields and try again: {', '.join(missing)}.",
        )
    booking, revenue = _column(dataset, "booking_id"), _column(dataset, "revenue")
    total = _query(dataset, [("Total revenue", f"sum({revenue})")], limit=1).rows[0][0]
    result = _query(dataset,
        [("Booking ID", booking), ("Revenue", f"sum({revenue})"),
         ("Revenue share (%)", f"100.0 * sum({revenue}) / nullif({total}, 0)")],
        group_by=booking, order_by="Revenue", limit=100,
    )
    threshold = float(dataset.business_rules.get("materiality_threshold_percent", 20))
    material = [row for row in result.rows if row[2] >= threshold]
    if material:
        summary = f"{len(material)} booking(s) meet the {threshold:.1f}% materiality threshold. The largest, {material[0][0]}, contributes {material[0][2]:.1f}% of revenue. Review these transactions before treating reported growth as recurring."
    else:
        top_share = result.rows[0][2] if result.rows else 0
        summary = f"No booking meets the {threshold:.1f}% materiality threshold. The largest individual booking contributes {top_share:.1f}% of revenue."
    return Answer(summary, result, {"type": "bar", "x": "Booking ID", "y": "Revenue share (%)"}, {"dimension": "booking_id", "metric": "material_booking_analysis", "threshold_percent": threshold, "material_bookings": len(material), "calculation": "booking revenue / total revenue"})


def _monthly_movement_analysis(dataset: Dataset) -> Answer:
    if "booking_date" not in dataset.mapping:
        return Answer(
            "Monthly movement analysis requires a mapped booking date.", None,
            {"type": "none"}, {"metric": "monthly_movement_analysis"},
            "Map Booking date and at least one of Revenue or Net profit.",
        )
    metrics = [key for key in ("revenue", "net_profit") if (key in dataset.mapping or (key == "net_profit" and _has_profit(dataset)))]
    if not metrics:
        return Answer(
            "Monthly movement analysis requires revenue or net profit.", None,
            {"type": "none"}, {"metric": "monthly_movement_analysis"},
            "Map Revenue or Net profit and try again.",
        )
    date = _column(dataset, "booking_date")
    parsed = f"coalesce(try_cast({date} AS TIMESTAMP), try_strptime(CAST({date} AS VARCHAR), '%Y-%m'))"
    month = f"strftime({parsed}, '%Y-%m')"
    select = [("Month", month), *[(FIELD_BY_KEY[key].label, f"sum({_measure_expression(dataset, key)})") for key in metrics]]
    monthly = _query(dataset, select, group_by=month, order_by="Month", descending=False, limit=100)
    threshold = float(dataset.business_rules.get("monthly_change_threshold_percent", 50))
    rows = []
    unusual = []
    for metric_index, key in enumerate(metrics, 1):
        previous = None
        for source in monthly.rows:
            value = source[metric_index]
            change = None if previous in (None, 0) or value is None else (value / previous - 1) * 100
            row = [source[0], FIELD_BY_KEY[key].label, value, previous, change]
            rows.append(row)
            if change is not None and abs(change) >= threshold:
                unusual.append(row)
            previous = value
    unusual.sort(key=lambda row: abs(row[4]), reverse=True)
    if unusual:
        leader = unusual[0]
        summary = f"{len(unusual)} monthly movement(s) meet the {threshold:.1f}% threshold. The largest is {leader[1]} in {leader[0]} at {leader[4]:+.1f}%."
    else:
        summary = f"No monthly revenue or profit movement meets the {threshold:.1f}% threshold."
    return Answer(summary, QueryResult(["Month", "Metric", "Value", "Previous month", "Change (%)"], rows, "(current month / previous month − 1) × 100"), {"type": "bar", "x": "Month", "y": "Change (%)"}, {"metric": "monthly_movement_analysis", "threshold_percent": threshold, "unusual_movements": len(unusual), "calculation": "absolute month-over-month change compared with configured threshold"})
