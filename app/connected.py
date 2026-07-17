from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from typing import Any

import pandas as pd

from .engine import quote_identifier


@dataclass(frozen=True)
class EntityField:
    entity: str
    label: str
    kind: str


# These mappings are deliberately conservative. Record keys may support a row-level
# relationship; descriptive dimensions are explicitly restricted to aggregate use.
ENTITY_FIELDS: dict[str, dict[str, EntityField]] = {
    "travel": {
        "booking_id": EntityField("booking", "Booking", "record_key"),
        "lead_id": EntityField("lead", "Lead", "record_key"),
        "customer": EntityField("customer", "Customer", "entity_key"),
        "package": EntityField("package", "Package", "aggregate_dimension"),
        "market": EntityField("market", "Market", "aggregate_dimension"),
        "salesperson": EntityField("salesperson", "Salesperson", "aggregate_dimension"),
        "lead_source": EntityField("channel", "Channel", "aggregate_dimension"),
    },
    "crm": {
        "lead_id": EntityField("lead", "Lead", "record_key"),
        "customer": EntityField("customer", "Customer", "entity_key"),
        "destination": EntityField("package", "Package", "aggregate_dimension"),
        "market": EntityField("market", "Market", "aggregate_dimension"),
        "salesperson": EntityField("salesperson", "Salesperson", "aggregate_dimension"),
        "lead_source": EntityField("channel", "Channel", "aggregate_dimension"),
    },
    "marketing": {
        "campaign": EntityField("campaign", "Campaign", "entity_key"),
        "destination": EntityField("package", "Package", "aggregate_dimension"),
        "market": EntityField("market", "Market", "aggregate_dimension"),
        "channel": EntityField("channel", "Channel", "aggregate_dimension"),
    },
    "service": {
        "booking_id": EntityField("booking", "Booking", "record_key"),
        "destination": EntityField("package", "Package", "aggregate_dimension"),
        "market": EntityField("market", "Market", "aggregate_dimension"),
    },
    "supplier": {
        "supplier": EntityField("supplier", "Supplier", "entity_key"),
        "destination": EntityField("package", "Package", "aggregate_dimension"),
        "market": EntityField("market", "Market", "aggregate_dimension"),
    },
    "inventory": {
        "supplier": EntityField("supplier", "Supplier", "entity_key"),
        "product": EntityField("package", "Package", "aggregate_dimension"),
        "market": EntityField("market", "Market", "aggregate_dimension"),
    },
    "pricing": {
        "product": EntityField("package", "Package", "aggregate_dimension"),
        "market": EntityField("market", "Market", "aggregate_dimension"),
        "channel": EntityField("channel", "Channel", "aggregate_dimension"),
    },
    "payments": {
        "booking_id": EntityField("booking", "Booking", "record_key"),
        "account": EntityField("customer", "Customer", "entity_key"),
        "market": EntityField("market", "Market", "aggregate_dimension"),
        "channel": EntityField("channel", "Channel", "aggregate_dimension"),
        "salesperson": EntityField("salesperson", "Salesperson", "aggregate_dimension"),
    },
    "banking": {
        "counterparty": EntityField("counterparty", "Counterparty", "entity_key"),
        "reference": EntityField("payment_reference", "Payment reference", "entity_key"),
    },
    "reputation": {
        "package": EntityField("package", "Package", "aggregate_dimension"),
        "market": EntityField("market", "Market", "aggregate_dimension"),
        "salesperson": EntityField("salesperson", "Salesperson", "aggregate_dimension"),
        "source": EntityField("channel", "Channel", "aggregate_dimension"),
    },
    "loyalty": {
        "customer_id": EntityField("customer", "Customer", "entity_key"),
        "market": EntityField("market", "Market", "aggregate_dimension"),
        "acquisition_source": EntityField("channel", "Channel", "aggregate_dimension"),
        "preferred_destination": EntityField("package", "Package", "aggregate_dimension"),
        "account_manager": EntityField("salesperson", "Salesperson", "aggregate_dimension"),
    },
}

MAX_DISTINCT_VALUES = 50_000


def _normalized_values(dataset: Any, source_column: str) -> dict[str, Any]:
    column = quote_identifier(source_column)
    rows = dataset.connection.execute(
        f"SELECT lower(trim(CAST({column} AS VARCHAR))) AS value, count(*) AS uses "
        f"FROM {dataset.table} WHERE {column} IS NOT NULL "
        f"AND trim(CAST({column} AS VARCHAR)) <> '' GROUP BY 1 LIMIT {MAX_DISTINCT_VALUES + 1}"
    ).fetchall()
    truncated = len(rows) > MAX_DISTINCT_VALUES
    rows = rows[:MAX_DISTINCT_VALUES]
    values = {str(row[0]) for row in rows}
    non_null = sum(int(row[1]) for row in rows)
    return {
        "values": values,
        "distinct": len(values),
        "non_null": non_null,
        "unique_ratio": round(len(values) / non_null, 4) if non_null else 0,
        "truncated": truncated,
    }


def workspace_entity_profile(workspace: dict[str, Any], dataset: Any) -> dict[str, Any]:
    definitions = ENTITY_FIELDS.get(workspace["mode"], {})
    mapped = []
    value_profiles: dict[str, dict[str, Any]] = {}
    for semantic_field, definition in definitions.items():
        source_column = dataset.mapping.get(semantic_field)
        if not source_column:
            continue
        stats = _normalized_values(dataset, source_column)
        mapped.append({
            "entity": definition.entity,
            "label": definition.label,
            "kind": definition.kind,
            "semantic_field": semantic_field,
            "source_column": source_column,
            "distinct_values": stats["distinct"],
            "non_null_values": stats["non_null"],
            "unique_ratio": stats["unique_ratio"],
            "truncated": stats["truncated"],
        })
        value_profiles[definition.entity] = {**stats, "definition": definition, "semantic_field": semantic_field,
                                             "source_column": source_column}
    return {
        "id": workspace["id"], "mode": workspace["mode"], "filename": workspace["filename"],
        "row_count": dataset.row_count, "entities": mapped, "_values": value_profiles,
    }


def relationship(left: dict[str, Any], right: dict[str, Any], entity: str) -> dict[str, Any] | None:
    left_values = left["_values"][entity]
    right_values = right["_values"][entity]
    shared = left_values["values"] & right_values["values"]
    if not shared:
        return None
    definition: EntityField = left_values["definition"]
    left_coverage = len(shared) / left_values["distinct"] if left_values["distinct"] else 0
    right_coverage = len(shared) / right_values["distinct"] if right_values["distinct"] else 0
    minimum_coverage = min(left_coverage, right_coverage)
    safe_for_join = definition.kind == "record_key" and minimum_coverage >= 0.5
    if entity == "customer" and minimum_coverage >= 0.5:
        loyalty_values = left_values if left["mode"] == "loyalty" else right_values if right["mode"] == "loyalty" else None
        other_values = right_values if left["mode"] == "loyalty" else left_values if right["mode"] == "loyalty" else None
        if loyalty_values and other_values:
            source_tokens = set(
                str(other_values["source_column"]).lower().replace("-", "_").replace(" ", "_").split("_")
            )
            safe_for_join = (
                loyalty_values["semantic_field"] == "customer_id" and
                loyalty_values["unique_ratio"] >= 0.95 and
                bool(source_tokens & {"id", "key", "code"})
            )
    if safe_for_join and minimum_coverage >= 0.8:
        confidence = "high"
    elif definition.kind == "aggregate_dimension" or minimum_coverage >= 0.3:
        confidence = "medium"
    else:
        confidence = "low"
    return {
        "id": f'{left["id"]}:{right["id"]}:{entity}',
        "entity": entity, "label": definition.label, "kind": definition.kind,
        "left_workspace_id": left["id"], "left_filename": left["filename"], "left_mode": left["mode"],
        "left_field": left_values["semantic_field"], "left_source_column": left_values["source_column"],
        "left_distinct": left_values["distinct"], "left_match_percent": round(left_coverage * 100, 1),
        "right_workspace_id": right["id"], "right_filename": right["filename"], "right_mode": right["mode"],
        "right_field": right_values["semantic_field"], "right_source_column": right_values["source_column"],
        "right_distinct": right_values["distinct"], "right_match_percent": round(right_coverage * 100, 1),
        "matched_distinct_values": len(shared), "confidence": confidence,
        "safe_for_join": safe_for_join,
        "use": "record_link" if safe_for_join else "aggregate_comparison",
        "warning": None if safe_for_join else (
            "This dimension can support grouped comparisons, but it is not approved for row-level joins."
        ),
    }


def suggested_insights(profiles: list[dict[str, Any]], relationships: list[dict[str, Any]]) -> list[dict[str, Any]]:
    modes = {profile["mode"] for profile in profiles}
    def matching_relationship(required_modes: set[str], entity: str, record_link: bool = False):
        return next((item for item in relationships if
                     {item["left_mode"], item["right_mode"]} == required_modes and
                     item["entity"] == entity and (not record_link or item["safe_for_join"])), None)
    recipes = [
        ({"travel", "payments"}, "booking", True, "Booking to cash", "Connect booked revenue with collections, deposits, refunds, and overdue balances."),
        ({"travel", "service"}, "booking", True, "Profit after service recovery", "Compare package profit with complaints, refunds, and compensation exposure."),
        ({"travel", "loyalty"}, "customer", True, "Customer lifetime economics", "Connect booking contribution with repeat behavior, recency, and lifetime value."),
        ({"marketing", "crm"}, "channel", False, "Acquisition quality", "Follow marketing channels into lead conversion and pipeline value."),
        ({"marketing", "travel"}, "channel", False, "Acquisition to realized revenue", "Compare attributed demand with actual bookings, revenue, and contribution."),
        ({"travel", "inventory"}, "package", False, "Capacity-adjusted package performance", "Explain package contribution alongside utilization, commitments, and expiry risk."),
        ({"supplier", "inventory"}, "supplier", False, "Supplier and capacity risk", "Relate supplier reliability and cost to committed capacity and utilization."),
        ({"pricing", "travel"}, "package", False, "Price realization and contribution", "Connect selling-price decisions with realized revenue and package profit."),
    ]
    results = []
    for required, entity, record_link, title, description in recipes:
        available = required <= modes
        relation = matching_relationship(required, entity, record_link) if available else None
        if title in {
            "Acquisition quality", "Acquisition to realized revenue", "Capacity-adjusted package performance",
            "Supplier and capacity risk", "Price realization and contribution",
        } and relation and min(
            relation["left_match_percent"], relation["right_match_percent"]
        ) < 50:
            relation = None
        item = {
            "title": title, "description": description,
            "required_modes": sorted(required), "required_entity": entity,
            "status": "ready" if relation else "needs_connection" if available else "needs_data",
        }
        if relation and title == "Booking to cash":
            travel_is_left = relation["left_mode"] == "travel"
            item["action"] = {
                "type": "booking_to_cash",
                "travel_workspace_id": relation["left_workspace_id"] if travel_is_left else relation["right_workspace_id"],
                "payments_workspace_id": relation["right_workspace_id"] if travel_is_left else relation["left_workspace_id"],
            }
        elif relation and title == "Profit after service recovery":
            travel_is_left = relation["left_mode"] == "travel"
            item["action"] = {
                "type": "profit_after_service_recovery",
                "travel_workspace_id": relation["left_workspace_id"] if travel_is_left else relation["right_workspace_id"],
                "service_workspace_id": relation["right_workspace_id"] if travel_is_left else relation["left_workspace_id"],
            }
        elif relation and title == "Customer lifetime economics":
            travel_is_left = relation["left_mode"] == "travel"
            item["action"] = {
                "type": "customer_lifetime_economics",
                "travel_workspace_id": relation["left_workspace_id"] if travel_is_left else relation["right_workspace_id"],
                "loyalty_workspace_id": relation["right_workspace_id"] if travel_is_left else relation["left_workspace_id"],
            }
        elif relation and title == "Acquisition quality":
            marketing_is_left = relation["left_mode"] == "marketing"
            item["action"] = {
                "type": "acquisition_quality",
                "marketing_workspace_id": relation["left_workspace_id"] if marketing_is_left else relation["right_workspace_id"],
                "crm_workspace_id": relation["right_workspace_id"] if marketing_is_left else relation["left_workspace_id"],
            }
        elif relation and title == "Acquisition to realized revenue":
            marketing_is_left = relation["left_mode"] == "marketing"
            item["action"] = {
                "type": "acquisition_to_realized_revenue",
                "marketing_workspace_id": relation["left_workspace_id"] if marketing_is_left else relation["right_workspace_id"],
                "travel_workspace_id": relation["right_workspace_id"] if marketing_is_left else relation["left_workspace_id"],
            }
        elif relation and title == "Capacity-adjusted package performance":
            travel_is_left = relation["left_mode"] == "travel"
            item["action"] = {
                "type": "capacity_adjusted_package_performance",
                "travel_workspace_id": relation["left_workspace_id"] if travel_is_left else relation["right_workspace_id"],
                "inventory_workspace_id": relation["right_workspace_id"] if travel_is_left else relation["left_workspace_id"],
            }
        elif relation and title == "Supplier and capacity risk":
            supplier_is_left = relation["left_mode"] == "supplier"
            item["action"] = {
                "type": "supplier_and_capacity_risk",
                "supplier_workspace_id": relation["left_workspace_id"] if supplier_is_left else relation["right_workspace_id"],
                "inventory_workspace_id": relation["right_workspace_id"] if supplier_is_left else relation["left_workspace_id"],
            }
        elif relation and title == "Price realization and contribution":
            pricing_is_left = relation["left_mode"] == "pricing"
            item["action"] = {
                "type": "price_realization_and_contribution",
                "pricing_workspace_id": relation["left_workspace_id"] if pricing_is_left else relation["right_workspace_id"],
                "travel_workspace_id": relation["right_workspace_id"] if pricing_is_left else relation["left_workspace_id"],
            }
        results.append(item)
    return results


def _analysis_frame(dataset: Any, fields: list[str]) -> pd.DataFrame:
    selected = [(field, dataset.mapping[field]) for field in fields if field in dataset.mapping]
    if not selected:
        return pd.DataFrame()
    sql = "SELECT " + ", ".join(
        f"{quote_identifier(column)} AS {quote_identifier(field)}" for field, column in selected
    ) + f" FROM {dataset.table}"
    return dataset.connection.execute(sql).fetchdf()


def _clean_entity_ids(frame: pd.DataFrame, field: str) -> pd.DataFrame:
    frame = frame.copy()
    frame[field] = frame[field].astype("string").str.strip().str.lower()
    return frame[frame[field].notna() & frame[field].ne("")]


def _clean_booking_ids(frame: pd.DataFrame) -> pd.DataFrame:
    return _clean_entity_ids(frame, "booking_id")


def _numeric(frame: pd.DataFrame, field: str) -> pd.Series:
    if field not in frame:
        return pd.Series(0.0, index=frame.index, dtype="float64")
    return pd.to_numeric(frame[field], errors="coerce").fillna(0.0)


def profit_after_service_recovery_analysis(travel: Any, service: Any) -> dict[str, Any]:
    if "booking_id" not in travel.mapping or "booking_id" not in service.mapping:
        raise ValueError("Profit after Service Recovery requires a mapped Booking ID in both datasets.")
    if "net_profit" not in travel.mapping:
        raise ValueError("Map Net profit in the Travel dataset before running this analysis.")
    recovery_fields = {"refund_amount", "compensation_amount"} & set(service.mapping)
    if not recovery_fields:
        raise ValueError("Map Refund amount or Compensation amount in Customer Service before running this analysis.")

    travel_frame = _clean_booking_ids(_analysis_frame(
        travel, ["booking_id", "package", "revenue", "net_profit"]
    ))
    service_fields = [
        "booking_id", "ticket_id", "refund_amount", "compensation_amount",
        "satisfaction_score", "resolution_hours", "reopened_count",
    ]
    service_frame = _clean_booking_ids(_analysis_frame(service, service_fields))
    if travel_frame.empty or service_frame.empty:
        raise ValueError("The mapped Booking ID columns do not contain usable values.")

    travel_frame["revenue"] = _numeric(travel_frame, "revenue")
    travel_frame["net_profit"] = _numeric(travel_frame, "net_profit")
    if "package" not in travel_frame:
        travel_frame["package"] = "Unassigned package"
    travel_frame["package"] = travel_frame["package"].fillna("Unassigned package").astype(str)
    travel_by_booking = travel_frame.groupby("booking_id", as_index=False).agg(
        package=("package", "first"), booked_revenue=("revenue", "sum"),
        net_profit=("net_profit", "sum"), travel_rows=("booking_id", "size"),
    )

    if "ticket_id" not in service_frame:
        service_frame["ticket_id"] = service_frame.index.astype(str)
    service_frame["ticket_id"] = service_frame["ticket_id"].astype("string")
    for field in ("refund_amount", "compensation_amount", "reopened_count"):
        service_frame[field] = _numeric(service_frame, field)
    for field in ("satisfaction_score", "resolution_hours"):
        if field in service.mapping:
            service_frame[field] = pd.to_numeric(service_frame[field], errors="coerce")
        else:
            service_frame[field] = pd.Series(float("nan"), index=service_frame.index)
    service_by_booking = service_frame.groupby("booking_id", as_index=False).agg(
        tickets=("ticket_id", "nunique"), refunds=("refund_amount", "sum"),
        compensation=("compensation_amount", "sum"), reopened=("reopened_count", "sum"),
        satisfaction=("satisfaction_score", "mean"), resolution_hours=("resolution_hours", "mean"),
    )
    service_by_booking["recovery_cost"] = service_by_booking["refunds"] + service_by_booking["compensation"]

    merged = travel_by_booking.merge(service_by_booking, on="booking_id", how="outer", indicator=True)
    matched = merged[merged["_merge"].eq("both")].copy()
    travel_distinct = len(travel_by_booking)
    service_distinct = len(service_by_booking)
    matched_distinct = len(matched)
    travel_coverage = matched_distinct / travel_distinct if travel_distinct else 0
    service_coverage = matched_distinct / service_distinct if service_distinct else 0
    minimum_coverage = min(travel_coverage, service_coverage)
    if minimum_coverage < 0.5:
        raise ValueError(
            "Booking IDs overlap by less than 50% in at least one dataset. Correct the mappings before joining service costs to profit."
        )

    linked_profit = float(matched["net_profit"].sum())
    linked_revenue = float(matched["booked_revenue"].sum())
    matched_recovery_cost = float(matched["recovery_cost"].sum())
    adjusted_contribution = linked_profit - matched_recovery_cost
    recovery_cost_ratio = matched_recovery_cost / linked_profit if linked_profit else None
    matched_tickets = int(matched["tickets"].sum())
    tickets_per_booking = matched_tickets / matched_distinct if matched_distinct else None
    satisfaction = float(matched["satisfaction"].mean()) if matched["satisfaction"].notna().any() else None
    resolution_hours = float(matched["resolution_hours"].mean()) if matched["resolution_hours"].notna().any() else None
    reopened = int(matched["reopened"].sum())

    package_rows = []
    if not matched.empty:
        package_summary = matched.groupby("package", as_index=False).agg(
            affected_bookings=("booking_id", "nunique"), tickets=("tickets", "sum"),
            net_profit=("net_profit", "sum"), recovery_cost=("recovery_cost", "sum"),
            satisfaction=("satisfaction", "mean"),
        )
        package_summary["adjusted_contribution"] = package_summary["net_profit"] - package_summary["recovery_cost"]
        package_summary["recovery_cost_percent"] = package_summary.apply(
            lambda row: row["recovery_cost"] / row["net_profit"] if row["net_profit"] else None, axis=1
        )
        package_summary = package_summary.sort_values(
            ["recovery_cost_percent", "recovery_cost"], ascending=[False, False], na_position="last"
        )
        for row in package_summary.head(20).to_dict("records"):
            score = row["satisfaction"]
            package_rows.append([
                row["package"], int(row["affected_bookings"]), int(row["tickets"]),
                round(float(row["net_profit"]), 2), round(float(row["recovery_cost"]), 2),
                round(float(row["adjusted_contribution"]), 2),
                round(float(row["recovery_cost_percent"]) * 100, 1) if row["recovery_cost_percent"] is not None else None,
                round(float(score), 2) if pd.notna(score) else None,
            ])

    warnings = []
    if travel_coverage < 0.8:
        warnings.append(
            f"Only {travel_coverage:.1%} of Travel booking IDs have service records; unaffected bookings are outside this recovery-cost view."
        )
    if service_coverage < 0.8:
        warnings.append(f"Only {service_coverage:.1%} of Service booking IDs match Travel records.")
    unmatched_service_cost = float(
        merged.loc[merged["_merge"].eq("right_only"), "recovery_cost"].fillna(0).sum()
    )
    if unmatched_service_cost:
        warnings.append("Recovery costs on unmatched service bookings are excluded from adjusted contribution.")
    if recovery_cost_ratio is None:
        summary = "Service recovery costs are linked, but matched net profit is zero, so cost pressure cannot be expressed as a ratio."
    elif recovery_cost_ratio >= 0.25:
        summary = "Service recovery is materially eroding profit; refunds and compensation consume at least one quarter of matched net profit."
    elif recovery_cost_ratio >= 0.1:
        summary = "Service recovery costs are noticeable and should be investigated by package before they become structural margin leakage."
    else:
        summary = "Service recovery costs currently consume a limited share of matched net profit, though package-level outliers still require review."

    return {
        "analysis": "profit_after_service_recovery",
        "title": "Profit after Service Recovery", "summary": summary,
        "linkage": {
            "matched_booking_ids": matched_distinct,
            "travel_booking_ids": travel_distinct, "service_booking_ids": service_distinct,
            "travel_match_percent": round(travel_coverage * 100, 1),
            "service_match_percent": round(service_coverage * 100, 1),
            "unmatched_travel_booking_ids": int((merged["_merge"] == "left_only").sum()),
            "unmatched_service_booking_ids": int((merged["_merge"] == "right_only").sum()),
            "confidence": "high" if minimum_coverage >= 0.8 else "medium",
        },
        "cards": [
            {"label": "Affected bookings", "value": matched_distinct, "format": "integer", "scope": "Matched IDs"},
            {"label": "Service tickets", "value": matched_tickets, "format": "integer", "scope": "Matched bookings"},
            {"label": "Matched net profit", "value": linked_profit, "format": "currency", "scope": "Before recovery cost"},
            {"label": "Recovery cost", "value": matched_recovery_cost, "format": "currency", "scope": "Refunds + compensation"},
            {"label": "Adjusted contribution", "value": adjusted_contribution, "format": "currency", "scope": "Net profit less recovery cost"},
            {"label": "Profit consumed", "value": recovery_cost_ratio, "format": "percent", "scope": "Recovery cost / net profit"},
            {"label": "Tickets per booking", "value": tickets_per_booking, "format": "decimal", "scope": "Matched bookings"},
            {"label": "Satisfaction", "value": satisfaction, "format": "decimal", "scope": "Average matched score"},
            {"label": "Resolution hours", "value": resolution_hours, "format": "decimal", "scope": "Average matched tickets"},
            {"label": "Reopened contacts", "value": reopened, "format": "integer", "scope": "Matched bookings"},
            {"label": "Matched revenue", "value": linked_revenue, "format": "currency", "scope": "Affected bookings"},
        ],
        "warnings": warnings,
        "table": {
            "title": "Package contribution after service recovery · matched bookings only",
            "columns": [
                "Package", "Affected bookings", "Tickets", "Net profit", "Recovery cost",
                "Adjusted contribution", "Profit consumed %", "Satisfaction",
            ],
            "rows": package_rows,
        },
        "definitions": {
            "recovery_cost": "Refund amount plus compensation amount on matched service booking IDs.",
            "adjusted_contribution": "Travel net profit on matched booking IDs less their linked recovery cost.",
            "duplication_control": "Travel records and service tickets are each aggregated to Booking ID before joining, preventing multiple tickets from multiplying booking profit.",
            "scope_rule": "Cross-dataset metrics use matched booking IDs only; unmatched recovery costs remain visible as a warning and are not silently allocated.",
        },
    }


def booking_to_cash_analysis(travel: Any, payments: Any) -> dict[str, Any]:
    if "booking_id" not in travel.mapping or "booking_id" not in payments.mapping:
        raise ValueError("Booking to Cash requires a mapped Booking ID in both datasets.")
    if "revenue" not in travel.mapping:
        raise ValueError("Booking to Cash requires mapped Revenue in the Travel dataset.")
    payment_measures = {
        "invoice_amount", "amount_paid", "outstanding_amount", "deposit_required",
        "deposit_paid", "refund_amount",
    }
    available_payment_measures = sorted(payment_measures & set(payments.mapping))
    if not available_payment_measures:
        raise ValueError("Map at least one payment amount before running Booking to Cash.")

    travel_fields = ["booking_id", "package", "revenue", "net_profit"]
    payment_fields = ["booking_id", *available_payment_measures]
    travel_frame = _clean_booking_ids(_analysis_frame(travel, travel_fields))
    payment_frame = _clean_booking_ids(_analysis_frame(payments, payment_fields))
    if travel_frame.empty or payment_frame.empty:
        raise ValueError("The mapped Booking ID columns do not contain usable values.")

    travel_frame["revenue"] = _numeric(travel_frame, "revenue")
    travel_frame["net_profit"] = _numeric(travel_frame, "net_profit")
    if "package" not in travel_frame:
        travel_frame["package"] = "Unassigned package"
    travel_frame["package"] = travel_frame["package"].fillna("Unassigned package").astype(str)
    travel_by_booking = travel_frame.groupby("booking_id", as_index=False).agg(
        package=("package", "first"), booked_revenue=("revenue", "sum"),
        net_profit=("net_profit", "sum"), travel_rows=("booking_id", "size"),
    )

    for field in payment_measures:
        payment_frame[field] = _numeric(payment_frame, field)
    payment_by_booking = payment_frame.groupby("booking_id", as_index=False).agg(
        invoice_amount=("invoice_amount", "sum"), amount_paid=("amount_paid", "sum"),
        outstanding_amount=("outstanding_amount", "sum"),
        deposit_required=("deposit_required", "sum"), deposit_paid=("deposit_paid", "sum"),
        refund_amount=("refund_amount", "sum"), payment_rows=("booking_id", "size"),
    )
    if "outstanding_amount" not in payments.mapping and {"invoice_amount", "amount_paid"} <= set(payments.mapping):
        payment_by_booking["outstanding_amount"] = (
            payment_by_booking["invoice_amount"] - payment_by_booking["amount_paid"]
        ).clip(lower=0)

    merged = travel_by_booking.merge(payment_by_booking, on="booking_id", how="outer", indicator=True)
    matched = merged[merged["_merge"].eq("both")].copy()
    travel_distinct = len(travel_by_booking)
    payment_distinct = len(payment_by_booking)
    matched_distinct = len(matched)
    travel_coverage = matched_distinct / travel_distinct if travel_distinct else 0
    payment_coverage = matched_distinct / payment_distinct if payment_distinct else 0
    minimum_coverage = min(travel_coverage, payment_coverage)
    if minimum_coverage < 0.5:
        raise ValueError(
            "Booking IDs overlap by less than 50% in at least one dataset. Correct the mappings or references before joining."
        )

    linked_revenue = float(matched["booked_revenue"].sum())
    invoice_amount = float(payment_by_booking["invoice_amount"].sum())
    amount_paid = float(payment_by_booking["amount_paid"].sum())
    outstanding = float(payment_by_booking["outstanding_amount"].sum())
    refunds = float(payment_by_booking["refund_amount"].sum())
    deposit_required = float(payment_by_booking["deposit_required"].sum())
    deposit_paid = float(payment_by_booking["deposit_paid"].sum())
    deposit_gap = max(deposit_required - deposit_paid, 0)
    collection_rate = amount_paid / invoice_amount if invoice_amount else None
    cash_realization = float(matched["amount_paid"].sum()) / linked_revenue if linked_revenue else None
    unmatched_travel = merged[merged["_merge"].eq("left_only")]
    unmatched_payments = merged[merged["_merge"].eq("right_only")]

    package_rows = []
    if not matched.empty:
        package_summary = matched.groupby("package", as_index=False).agg(
            bookings=("booking_id", "nunique"), booked_revenue=("booked_revenue", "sum"),
            net_profit=("net_profit", "sum"), invoiced=("invoice_amount", "sum"),
            collected=("amount_paid", "sum"), outstanding=("outstanding_amount", "sum"),
            refunds=("refund_amount", "sum"),
        )
        package_summary["collection_rate"] = package_summary.apply(
            lambda row: row["collected"] / row["invoiced"] if row["invoiced"] else None, axis=1
        )
        package_summary = package_summary.sort_values(["outstanding", "booked_revenue"], ascending=[False, False])
        for row in package_summary.head(20).to_dict("records"):
            package_rows.append([
                row["package"], int(row["bookings"]), round(float(row["booked_revenue"]), 2),
                round(float(row["collected"]), 2), round(float(row["outstanding"]), 2),
                round(float(row["refunds"]), 2),
                round(float(row["collection_rate"]) * 100, 1) if row["collection_rate"] is not None else None,
            ])

    warnings = []
    if travel_coverage < 0.8:
        warnings.append(f"Only {travel_coverage:.1%} of Travel booking IDs have payment records.")
    if payment_coverage < 0.8:
        warnings.append(f"Only {payment_coverage:.1%} of Payment booking IDs match Travel records.")
    if unmatched_travel["booked_revenue"].fillna(0).sum() > 0:
        warnings.append("Unmatched booked revenue is excluded from cash-realization calculations.")
    if collection_rate is None:
        summary = "Collections are linked to bookings, but invoice amounts are unavailable for a collection-rate calculation."
    elif collection_rate >= 0.95 and outstanding <= invoice_amount * 0.05:
        summary = "Booking-to-cash conversion is strong: collections are close to invoiced value and outstanding exposure is limited."
    elif collection_rate >= 0.8:
        summary = "Most invoiced value has been collected, but remaining receivables still require attention."
    else:
        summary = "Cash conversion is weak: a material share of invoiced booking value remains uncollected."

    cards = [
        {"label": "Linked bookings", "value": matched_distinct, "format": "integer", "scope": "Matched IDs"},
        {"label": "Booked revenue", "value": linked_revenue, "format": "currency", "scope": "Matched Travel bookings"},
        {"label": "Amount collected", "value": amount_paid, "format": "currency", "scope": "All Payment records"},
        {"label": "Outstanding", "value": outstanding, "format": "currency", "scope": "All Payment records"},
        {"label": "Collection rate", "value": collection_rate, "format": "percent", "scope": "Collected / invoiced"},
        {"label": "Cash realization", "value": cash_realization, "format": "percent", "scope": "Matched collected / booked revenue"},
        {"label": "Deposit gap", "value": deposit_gap, "format": "currency", "scope": "Required less paid"},
        {"label": "Refund exposure", "value": refunds, "format": "currency", "scope": "All Payment records"},
    ]
    return {
        "analysis": "booking_to_cash", "title": "Booking to Cash", "summary": summary,
        "linkage": {
            "matched_booking_ids": matched_distinct,
            "travel_booking_ids": travel_distinct, "payments_booking_ids": payment_distinct,
            "travel_match_percent": round(travel_coverage * 100, 1),
            "payments_match_percent": round(payment_coverage * 100, 1),
            "unmatched_travel_booking_ids": int((merged["_merge"] == "left_only").sum()),
            "unmatched_payment_booking_ids": int((merged["_merge"] == "right_only").sum()),
            "confidence": "high" if minimum_coverage >= 0.8 else "medium",
        },
        "cards": cards, "warnings": warnings,
        "table": {
            "title": "Package cash performance · matched bookings only",
            "columns": ["Package", "Bookings", "Booked revenue", "Collected", "Outstanding", "Refunds", "Collection rate %"],
            "rows": package_rows,
        },
        "definitions": {
            "collection_rate": "Total collected across Payment records divided by total invoiced amount.",
            "cash_realization": "Collected value on matched booking IDs divided by booked revenue on those same IDs.",
            "scope_rule": "Cross-dataset metrics use matched booking IDs only; standalone payment totals retain their full Payment scope.",
        },
    }


def customer_lifetime_economics_analysis(travel: Any, loyalty: Any) -> dict[str, Any]:
    if "customer" not in travel.mapping or "customer_id" not in loyalty.mapping:
        raise ValueError("Customer Lifetime Economics requires mapped customer IDs in Travel and Loyalty.")
    travel_source = str(travel.mapping["customer"])
    source_tokens = set(travel_source.lower().replace("-", "_").replace(" ", "_").split("_"))
    if not source_tokens & {"id", "key", "code"}:
        raise ValueError(
            "The Travel customer field must be an ID, key, or code column. Customer names are not approved for automatic linking."
        )
    if not {"bookings_count", "net_profit"} <= set(loyalty.mapping):
        raise ValueError("Map Bookings and Customer net profit in Loyalty before running this analysis.")

    travel_fields = ["customer", "booking_id", "revenue", "net_profit"]
    loyalty_fields = [
        "customer_id", "segment", "loyalty_tier", "acquisition_source", "status",
        "bookings_count", "completed_bookings", "cancelled_bookings", "revenue",
        "net_profit", "days_since_last_booking",
    ]
    travel_frame = _analysis_frame(travel, travel_fields).rename(columns={"customer": "customer_id"})
    travel_frame = _clean_entity_ids(travel_frame, "customer_id")
    loyalty_frame = _clean_entity_ids(_analysis_frame(loyalty, loyalty_fields), "customer_id")
    if travel_frame.empty or loyalty_frame.empty:
        raise ValueError("The mapped customer ID columns do not contain usable values.")

    loyalty_unique_ratio = loyalty_frame["customer_id"].nunique() / len(loyalty_frame)
    if loyalty_unique_ratio < 0.95:
        raise ValueError(
            "Loyalty must contain approximately one row per customer before it can be linked safely."
        )

    travel_frame["current_revenue"] = _numeric(travel_frame, "revenue")
    travel_frame["current_profit"] = _numeric(travel_frame, "net_profit")
    if "booking_id" in travel_frame:
        travel_frame["booking_marker"] = travel_frame["booking_id"].astype("string")
    else:
        travel_frame["booking_marker"] = travel_frame.index.astype(str)
    travel_by_customer = travel_frame.groupby("customer_id", as_index=False).agg(
        travel_bookings=("booking_marker", "nunique"),
        current_revenue=("current_revenue", "sum"), current_profit=("current_profit", "sum"),
    )

    numeric_fields = (
        "bookings_count", "completed_bookings", "cancelled_bookings", "revenue",
        "net_profit", "days_since_last_booking",
    )
    for field in numeric_fields:
        loyalty_frame[field] = _numeric(loyalty_frame, field)
    for field in ("segment", "loyalty_tier", "acquisition_source", "status"):
        if field not in loyalty_frame:
            loyalty_frame[field] = "Unspecified"
        loyalty_frame[field] = loyalty_frame[field].fillna("Unspecified").astype(str)
    loyalty_by_customer = loyalty_frame.groupby("customer_id", as_index=False).agg(
        segment=("segment", "first"), loyalty_tier=("loyalty_tier", "first"),
        acquisition_source=("acquisition_source", "first"), status=("status", "first"),
        lifetime_bookings=("bookings_count", "max"), completed_bookings=("completed_bookings", "max"),
        cancelled_bookings=("cancelled_bookings", "max"), lifetime_revenue=("revenue", "max"),
        lifetime_profit=("net_profit", "max"), days_since_last_booking=("days_since_last_booking", "max"),
    )

    merged = travel_by_customer.merge(loyalty_by_customer, on="customer_id", how="outer", indicator=True)
    matched = merged[merged["_merge"].eq("both")].copy()
    travel_customers = len(travel_by_customer)
    loyalty_customers = len(loyalty_by_customer)
    matched_customers = len(matched)
    travel_coverage = matched_customers / travel_customers if travel_customers else 0
    loyalty_coverage = matched_customers / loyalty_customers if loyalty_customers else 0
    minimum_coverage = min(travel_coverage, loyalty_coverage)
    if minimum_coverage < 0.5:
        raise ValueError(
            "Customer IDs overlap by less than 50% in at least one dataset. Correct the identifiers before linking customer economics."
        )

    at_risk_days = int(loyalty.business_rules.get("at_risk_days", 180))
    matched["repeat_customer"] = matched["lifetime_bookings"] > 1
    matched["at_risk"] = matched["days_since_last_booking"] >= at_risk_days
    matched["negative_value"] = matched["lifetime_profit"] < 0
    current_revenue = float(matched["current_revenue"].sum())
    current_profit = float(matched["current_profit"].sum())
    lifetime_revenue = float(matched["lifetime_revenue"].sum())
    lifetime_profit = float(matched["lifetime_profit"].sum())
    average_lifetime_profit = lifetime_profit / matched_customers if matched_customers else None
    repeat_rate = float(matched["repeat_customer"].mean()) if matched_customers else None
    at_risk_customers = int(matched["at_risk"].sum())
    at_risk_profit = float(matched.loc[matched["at_risk"], "lifetime_profit"].sum())
    negative_customers = int(matched["negative_value"].sum())

    dimension = next(
        (field for field in ("segment", "loyalty_tier", "acquisition_source") if field in loyalty.mapping),
        "segment",
    )
    dimension_label = {
        "segment": "Customer segment", "loyalty_tier": "Loyalty tier",
        "acquisition_source": "Acquisition source",
    }[dimension]
    summary_frame = matched.groupby(dimension, as_index=False).agg(
        customers=("customer_id", "nunique"), travel_bookings=("travel_bookings", "sum"),
        current_revenue=("current_revenue", "sum"), current_profit=("current_profit", "sum"),
        lifetime_revenue=("lifetime_revenue", "sum"), lifetime_profit=("lifetime_profit", "sum"),
        repeat_customers=("repeat_customer", "sum"), at_risk_customers=("at_risk", "sum"),
    )
    summary_frame["average_lifetime_profit"] = summary_frame["lifetime_profit"] / summary_frame["customers"]
    summary_frame["repeat_rate"] = summary_frame["repeat_customers"] / summary_frame["customers"]
    summary_frame = summary_frame.sort_values("lifetime_profit", ascending=False)
    rows = []
    for row in summary_frame.head(20).to_dict("records"):
        rows.append([
            row[dimension], int(row["customers"]), int(row["travel_bookings"]),
            round(float(row["current_revenue"]), 2), round(float(row["current_profit"]), 2),
            round(float(row["lifetime_revenue"]), 2), round(float(row["lifetime_profit"]), 2),
            round(float(row["average_lifetime_profit"]), 2), round(float(row["repeat_rate"]) * 100, 1),
            int(row["at_risk_customers"]),
        ])

    warnings = []
    if travel_coverage < 0.8:
        warnings.append(f"Only {travel_coverage:.1%} of Travel customer IDs match Loyalty records.")
    if loyalty_coverage < 0.8:
        warnings.append(f"Only {loyalty_coverage:.1%} of Loyalty customer IDs appear in the Travel dataset.")
    if loyalty_unique_ratio < 1:
        warnings.append("A small number of duplicate Loyalty customer IDs were reduced to one customer record.")
    if at_risk_customers and at_risk_profit > 0:
        summary = f"{at_risk_customers} matched customers carrying positive lifetime profit are at risk based on {at_risk_days}-day recency."
    elif negative_customers:
        summary = f"{negative_customers} matched customers have negative lifetime profit and should be reviewed by {dimension_label.lower()}."
    else:
        summary = "Matched customers show positive lifetime economics without a material recency-risk signal in the available Loyalty data."

    return {
        "analysis": "customer_lifetime_economics", "title": "Customer Lifetime Economics",
        "summary": summary,
        "linkage": {
            "matched_customer_ids": matched_customers,
            "travel_customer_ids": travel_customers, "loyalty_customer_ids": loyalty_customers,
            "travel_match_percent": round(travel_coverage * 100, 1),
            "loyalty_match_percent": round(loyalty_coverage * 100, 1),
            "unmatched_travel_customer_ids": int((merged["_merge"] == "left_only").sum()),
            "unmatched_loyalty_customer_ids": int((merged["_merge"] == "right_only").sum()),
            "loyalty_unique_percent": round(loyalty_unique_ratio * 100, 1),
            "confidence": "high" if minimum_coverage >= 0.8 and loyalty_unique_ratio == 1 else "medium",
        },
        "cards": [
            {"label": "Matched customers", "value": matched_customers, "format": "integer", "scope": "Verified customer IDs"},
            {"label": "Current revenue", "value": current_revenue, "format": "currency", "scope": "Matched Travel records"},
            {"label": "Current profit", "value": current_profit, "format": "currency", "scope": "Matched Travel records"},
            {"label": "Lifetime revenue", "value": lifetime_revenue, "format": "currency", "scope": "Loyalty summary"},
            {"label": "Lifetime profit", "value": lifetime_profit, "format": "currency", "scope": "Loyalty summary"},
            {"label": "Profit per customer", "value": average_lifetime_profit, "format": "currency", "scope": "Matched customers"},
            {"label": "Repeat-customer rate", "value": repeat_rate, "format": "percent", "scope": "Lifetime bookings > 1"},
            {"label": "At-risk customers", "value": at_risk_customers, "format": "integer", "scope": f"Inactive {at_risk_days}+ days"},
            {"label": "At-risk lifetime profit", "value": at_risk_profit, "format": "currency", "scope": "Positive and negative value combined"},
            {"label": "Negative-value customers", "value": negative_customers, "format": "integer", "scope": "Lifetime profit below zero"},
        ],
        "warnings": warnings,
        "table": {
            "title": f"Lifetime economics by {dimension_label.lower()} · matched customers only",
            "columns": [
                dimension_label, "Customers", "Travel bookings", "Current revenue", "Current profit",
                "Lifetime revenue", "Lifetime profit", "Profit per customer", "Repeat rate %", "At risk",
            ],
            "rows": rows,
        },
        "definitions": {
            "current_metrics": "Revenue and profit calculated from matched Travel records in the uploaded Travel dataset.",
            "lifetime_metrics": "Customer-level revenue, profit, bookings, and recency supplied by the Loyalty dataset; they are not added to current Travel values.",
            "identity_rule": "Automatic linking requires a Travel ID/key/code column and an approximately unique Loyalty customer ID.",
            "scope_rule": "Cross-dataset metrics include matched customer IDs only; unmatched customers remain visible in linkage coverage.",
        },
    }


def acquisition_quality_analysis(marketing: Any, crm: Any) -> dict[str, Any]:
    """Compare channel aggregates without implying campaign-to-lead identity."""
    if not {"channel", "spend"} <= set(marketing.mapping):
        raise ValueError("Acquisition Quality requires mapped Channel and Spend fields in Marketing.")
    if not {"lead_id", "stage", "lead_source"} <= set(crm.mapping):
        raise ValueError("Acquisition Quality requires mapped Lead ID, Pipeline stage, and Lead source fields in CRM.")

    marketing_frame = _clean_entity_ids(
        _analysis_frame(marketing, ["channel", "date", "spend", "leads", "revenue"]), "channel"
    )
    crm_frame = _analysis_frame(
        crm, ["lead_id", "created_date", "stage", "lead_source", "quote_value", "expected_value", "won_value"]
    ).rename(columns={"lead_source": "channel"})
    crm_frame = _clean_entity_ids(crm_frame, "channel")
    if marketing_frame.empty or crm_frame.empty:
        raise ValueError("The mapped channel fields do not contain usable values.")

    marketing_channels = set(marketing_frame["channel"].unique())
    crm_channels = set(crm_frame["channel"].unique())
    shared_channels = marketing_channels & crm_channels
    marketing_coverage = len(shared_channels) / len(marketing_channels) if marketing_channels else 0
    crm_coverage = len(shared_channels) / len(crm_channels) if crm_channels else 0
    if not shared_channels or min(marketing_coverage, crm_coverage) < 0.5:
        raise ValueError(
            "Fewer than 50% of distinct channel labels align across Marketing and CRM. "
            "Standardize the channel mappings before running this aggregate comparison."
        )

    marketing_frame["spend_value"] = _numeric(marketing_frame, "spend")
    marketing_frame["marketing_leads"] = _numeric(marketing_frame, "leads")
    marketing_frame["attributed_revenue"] = _numeric(marketing_frame, "revenue")
    marketing_grouped = marketing_frame.groupby("channel", as_index=False).agg(
        spend=("spend_value", "sum"),
        marketing_leads=("marketing_leads", "sum"),
        attributed_revenue=("attributed_revenue", "sum"),
    )

    won_stages = {
        str(value).strip().lower() for value in crm.business_rules.get("won_stages", []) if str(value).strip()
    }
    crm_frame["stage_normalized"] = crm_frame["stage"].astype("string").str.strip().str.lower()
    crm_frame["won_marker"] = crm_frame["stage_normalized"].isin(won_stages).astype(int)
    crm_frame["lead_marker"] = crm_frame["lead_id"].astype("string").str.strip().str.lower()
    value_field = "expected_value" if "expected_value" in crm_frame else (
        "quote_value" if "quote_value" in crm_frame else None
    )
    won_value_field = "won_value" if "won_value" in crm_frame else (
        "quote_value" if "quote_value" in crm_frame else None
    )
    crm_frame["pipeline_value"] = _numeric(crm_frame, value_field) if value_field else 0.0
    crm_frame["won_value_metric"] = (
        _numeric(crm_frame, won_value_field) * crm_frame["won_marker"] if won_value_field else 0.0
    )
    crm_by_lead = crm_frame.groupby(["channel", "lead_marker"], as_index=False).agg(
        won_marker=("won_marker", "max"),
        pipeline_value=("pipeline_value", "max"),
        won_value_metric=("won_value_metric", "max"),
    )
    crm_grouped = crm_by_lead.groupby("channel", as_index=False).agg(
        crm_leads=("lead_marker", "nunique"),
        won_leads=("won_marker", "sum"),
        pipeline_value=("pipeline_value", "sum"),
        won_value=("won_value_metric", "sum"),
    )

    aligned = marketing_grouped.merge(crm_grouped, on="channel", how="inner")
    aligned["conversion_rate"] = aligned["won_leads"] / aligned["crm_leads"].replace(0, pd.NA)
    aligned["cost_per_tracked_lead"] = aligned["spend"] / aligned["crm_leads"].replace(0, pd.NA)
    aligned["cost_per_won_lead"] = aligned["spend"] / aligned["won_leads"].replace(0, pd.NA)
    aligned["roas"] = aligned["attributed_revenue"] / aligned["spend"].replace(0, pd.NA)
    aligned["lead_count_gap"] = aligned["crm_leads"] - aligned["marketing_leads"]

    spend = float(aligned["spend"].sum())
    marketing_leads = float(aligned["marketing_leads"].sum())
    crm_leads = int(aligned["crm_leads"].sum())
    won_leads = int(aligned["won_leads"].sum())
    attributed_revenue = float(aligned["attributed_revenue"].sum())
    pipeline_value = float(aligned["pipeline_value"].sum())
    won_value = float(aligned["won_value"].sum())
    conversion_rate = won_leads / crm_leads if crm_leads else None
    cost_per_tracked_lead = spend / crm_leads if crm_leads else None
    cost_per_won_lead = spend / won_leads if won_leads else None
    roas = attributed_revenue / spend if spend else None
    lead_tracking_ratio = crm_leads / marketing_leads if marketing_leads else None
    unmatched_marketing_spend = float(
        marketing_grouped.loc[~marketing_grouped["channel"].isin(shared_channels), "spend"].sum()
    )

    def optional_number(value: Any, digits: int = 2) -> float | None:
        return None if pd.isna(value) else round(float(value), digits)

    rows = []
    for row in aligned.sort_values(["won_leads", "roas"], ascending=[False, False]).itertuples():
        rows.append([
            str(row.channel).title(), round(float(row.spend), 2), round(float(row.marketing_leads), 0),
            int(row.crm_leads), int(row.won_leads), optional_number(row.conversion_rate * 100, 1),
            optional_number(row.cost_per_won_lead), round(float(row.attributed_revenue), 2),
            optional_number(row.roas), round(float(row.lead_count_gap), 0),
        ])

    warnings = [
        "This is a channel-level comparison, not a row-level join; no campaign is treated as the identity of a CRM lead.",
        "Marketing and CRM lead counts can use different attribution windows and definitions. The lead tracking ratio is a diagnostic, not a reconciliation.",
        "Confirm that the Marketing and CRM exports cover comparable periods before acting on conversion or acquisition-cost differences.",
    ]
    unmatched_marketing = sorted(marketing_channels - shared_channels)
    unmatched_crm = sorted(crm_channels - shared_channels)
    if unmatched_marketing:
        warnings.append(
            f"{len(unmatched_marketing)} Marketing channel(s) are unmatched, representing {unmatched_marketing_spend:,.2f} of spend."
        )
    if unmatched_crm:
        warnings.append(f"{len(unmatched_crm)} CRM channel(s) are unmatched and excluded from cross-dataset metrics.")

    strongest = aligned.sort_values(["won_leads", "roas"], ascending=[False, False]).iloc[0]
    if won_leads:
        summary = (
            f"{str(strongest['channel']).title()} is the strongest shared channel by won leads; "
            f"the aligned channels converted {conversion_rate:.1%} of tracked CRM leads."
        )
    else:
        summary = "The shared channels contain CRM leads but no recognized won stages; review stage classification and acquisition quality."

    return {
        "analysis": "acquisition_quality", "title": "Acquisition Quality", "summary": summary,
        "linkage": {
            "matched_channels": len(shared_channels),
            "marketing_channels": len(marketing_channels), "crm_channels": len(crm_channels),
            "marketing_match_percent": round(marketing_coverage * 100, 1),
            "crm_match_percent": round(crm_coverage * 100, 1),
            "unmatched_marketing_channels": len(unmatched_marketing),
            "unmatched_crm_channels": len(unmatched_crm),
            "unmatched_marketing_spend": round(unmatched_marketing_spend, 2),
            "confidence": "high" if min(marketing_coverage, crm_coverage) >= 0.8 else "medium",
        },
        "cards": [
            {"label": "Shared-channel spend", "value": spend, "format": "currency", "scope": "Matched channel labels"},
            {"label": "Marketing-reported leads", "value": marketing_leads, "format": "integer", "scope": "Shared channels"},
            {"label": "Tracked CRM leads", "value": crm_leads, "format": "integer", "scope": "Distinct lead IDs"},
            {"label": "Won CRM leads", "value": won_leads, "format": "integer", "scope": "Recognized won stages"},
            {"label": "CRM conversion rate", "value": conversion_rate, "format": "percent", "scope": "Won / tracked CRM leads"},
            {"label": "Cost per tracked lead", "value": cost_per_tracked_lead, "format": "currency", "scope": "Spend / CRM leads"},
            {"label": "Cost per won lead", "value": cost_per_won_lead, "format": "currency", "scope": "Spend / won CRM leads"},
            {"label": "Attributed revenue", "value": attributed_revenue, "format": "currency", "scope": "Marketing attribution"},
            {"label": "ROAS", "value": roas, "format": "number", "scope": "Attributed revenue / spend"},
            {"label": "CRM / marketing leads", "value": lead_tracking_ratio, "format": "percent", "scope": "Diagnostic ratio"},
            {"label": "Pipeline value", "value": pipeline_value, "format": "currency", "scope": "CRM shared channels"},
            {"label": "Won value", "value": won_value, "format": "currency", "scope": "CRM recognized wins"},
        ],
        "warnings": warnings,
        "table": {
            "title": "Channel acquisition quality · shared channel labels only",
            "columns": [
                "Channel", "Spend", "Marketing leads", "CRM leads", "Won leads", "CRM conversion %",
                "Cost per won", "Attributed revenue", "ROAS", "Lead-count gap",
            ],
            "rows": rows,
        },
        "definitions": {
            "channel_alignment": "Channels are normalized for case and surrounding whitespace, aggregated separately, then compared by shared label.",
            "conversion_rate": "Recognized won CRM leads divided by distinct CRM lead IDs on shared channels.",
            "lead_tracking_ratio": "CRM lead IDs divided by Marketing-reported leads; differences can reflect attribution windows, deduplication, and definitions.",
            "scope_rule": "Cross-dataset metrics use shared channel labels only; unmatched channels and Marketing spend remain visible in linkage coverage.",
        },
    }


def acquisition_to_realized_revenue_analysis(marketing: Any, travel: Any) -> dict[str, Any]:
    """Compare channel-level marketing attribution with observed Travel outcomes."""
    if not {"channel", "spend"} <= set(marketing.mapping):
        raise ValueError("Acquisition to Realized Revenue requires mapped Channel and Spend fields in Marketing.")
    if not {"lead_source", "revenue", "net_profit"} <= set(travel.mapping):
        raise ValueError("Map Lead source, Revenue, and Net profit in Travel before running this analysis.")

    marketing_frame = _clean_entity_ids(
        _analysis_frame(marketing, ["channel", "date", "spend", "leads", "bookings", "revenue"]), "channel"
    )
    travel_frame = _analysis_frame(
        travel, ["lead_source", "booking_id", "booking_date", "status", "revenue", "net_profit", "pax"]
    ).rename(columns={"lead_source": "channel"})
    travel_frame = _clean_entity_ids(travel_frame, "channel")
    if marketing_frame.empty or travel_frame.empty:
        raise ValueError("The mapped channel fields do not contain usable values.")

    scope = travel.business_rules.get("reporting_scope", "all")
    if "status" in travel_frame and scope != "all":
        statuses = travel_frame["status"].astype("string").str.strip().str.lower()
        confirmed = {
            str(value).strip().lower() for value in travel.business_rules.get("confirmed_statuses", [])
        }
        cancelled = {
            str(value).strip().lower() for value in travel.business_rules.get("cancelled_statuses", [])
        }
        if scope == "confirmed_only":
            travel_frame = travel_frame.loc[statuses.isin(confirmed)].copy()
        elif scope == "exclude_cancelled":
            travel_frame = travel_frame.loc[~statuses.isin(cancelled)].copy()
    if travel_frame.empty:
        raise ValueError("No Travel rows remain after applying the configured reporting scope.")

    marketing_channels = set(marketing_frame["channel"].unique())
    travel_channels = set(travel_frame["channel"].unique())
    shared_channels = marketing_channels & travel_channels
    marketing_coverage = len(shared_channels) / len(marketing_channels) if marketing_channels else 0
    travel_coverage = len(shared_channels) / len(travel_channels) if travel_channels else 0
    if not shared_channels or min(marketing_coverage, travel_coverage) < 0.5:
        raise ValueError(
            "Fewer than 50% of distinct channel labels align across Marketing and Travel. "
            "Standardize Lead source and Marketing channel labels before running this comparison."
        )

    marketing_frame["spend_value"] = _numeric(marketing_frame, "spend")
    marketing_frame["marketing_leads"] = _numeric(marketing_frame, "leads")
    marketing_frame["marketing_bookings"] = _numeric(marketing_frame, "bookings")
    marketing_frame["attributed_revenue"] = _numeric(marketing_frame, "revenue")
    marketing_grouped = marketing_frame.groupby("channel", as_index=False).agg(
        spend=("spend_value", "sum"), marketing_leads=("marketing_leads", "sum"),
        marketing_bookings=("marketing_bookings", "sum"), attributed_revenue=("attributed_revenue", "sum"),
    )

    travel_frame["travel_revenue"] = _numeric(travel_frame, "revenue")
    travel_frame["travel_profit"] = _numeric(travel_frame, "net_profit")
    travel_frame["passengers"] = _numeric(travel_frame, "pax")
    if "booking_id" in travel_frame:
        booking_ids = travel_frame["booking_id"].astype("string").str.strip().str.lower()
        valid_ids = booking_ids.notna() & booking_ids.ne("")
        travel_frame["booking_marker"] = booking_ids.where(valid_ids, "row-" + travel_frame.index.astype(str))
    else:
        travel_frame["booking_marker"] = "row-" + travel_frame.index.astype(str)
    travel_grouped = travel_frame.groupby("channel", as_index=False).agg(
        travel_bookings=("booking_marker", "nunique"), travel_revenue=("travel_revenue", "sum"),
        travel_profit=("travel_profit", "sum"), passengers=("passengers", "sum"),
    )

    aligned = marketing_grouped.merge(travel_grouped, on="channel", how="inner")
    aligned["marketing_roas"] = aligned["attributed_revenue"] / aligned["spend"].replace(0, pd.NA)
    aligned["revenue_to_spend"] = aligned["travel_revenue"] / aligned["spend"].replace(0, pd.NA)
    aligned["profit_to_spend"] = aligned["travel_profit"] / aligned["spend"].replace(0, pd.NA)
    aligned["contribution_margin"] = aligned["travel_profit"] / aligned["travel_revenue"].replace(0, pd.NA)
    aligned["cost_per_travel_booking"] = aligned["spend"] / aligned["travel_bookings"].replace(0, pd.NA)
    aligned["booking_gap"] = aligned["travel_bookings"] - aligned["marketing_bookings"]
    aligned["revenue_gap"] = aligned["travel_revenue"] - aligned["attributed_revenue"]
    aligned["observed_profit_after_spend"] = aligned["travel_profit"] - aligned["spend"]

    spend = float(aligned["spend"].sum())
    marketing_bookings = float(aligned["marketing_bookings"].sum())
    attributed_revenue = float(aligned["attributed_revenue"].sum())
    travel_bookings = int(aligned["travel_bookings"].sum())
    travel_revenue = float(aligned["travel_revenue"].sum())
    travel_profit = float(aligned["travel_profit"].sum())
    passengers = float(aligned["passengers"].sum())
    marketing_roas = attributed_revenue / spend if spend else None
    revenue_to_spend = travel_revenue / spend if spend else None
    profit_to_spend = travel_profit / spend if spend else None
    contribution_margin = travel_profit / travel_revenue if travel_revenue else None
    cost_per_travel_booking = spend / travel_bookings if travel_bookings else None
    booking_tracking_ratio = travel_bookings / marketing_bookings if marketing_bookings else None
    revenue_realization_ratio = travel_revenue / attributed_revenue if attributed_revenue else None
    observed_profit_after_spend = travel_profit - spend
    unmatched_marketing_spend = float(
        marketing_grouped.loc[~marketing_grouped["channel"].isin(shared_channels), "spend"].sum()
    )
    unmatched_travel_revenue = float(
        travel_grouped.loc[~travel_grouped["channel"].isin(shared_channels), "travel_revenue"].sum()
    )

    def optional_number(value: Any, digits: int = 2) -> float | None:
        return None if pd.isna(value) else round(float(value), digits)

    rows = []
    for row in aligned.sort_values(["observed_profit_after_spend", "travel_revenue"], ascending=False).itertuples():
        rows.append([
            str(row.channel).title(), round(float(row.spend), 2), round(float(row.marketing_bookings), 0),
            int(row.travel_bookings), round(float(row.attributed_revenue), 2), round(float(row.travel_revenue), 2),
            round(float(row.travel_profit), 2), optional_number(row.revenue_to_spend),
            optional_number(row.contribution_margin * 100, 1), round(float(row.booking_gap), 0),
            round(float(row.revenue_gap), 2), round(float(row.observed_profit_after_spend), 2),
        ])

    unmatched_marketing = sorted(marketing_channels - shared_channels)
    unmatched_travel = sorted(travel_channels - shared_channels)
    warnings = [
        "This is a channel-level comparison, not customer or booking attribution. Shared labels show correlation and do not prove that Marketing caused a Travel booking.",
        "Marketing-attributed bookings and revenue may use different windows and attribution models from Travel records. Confirm comparable reporting periods before acting.",
        f"Travel values follow the configured reporting scope: {scope.replace('_', ' ')}.",
    ]
    if unmatched_marketing:
        warnings.append(
            f"{len(unmatched_marketing)} Marketing channel(s) are unmatched, representing {unmatched_marketing_spend:,.2f} of spend."
        )
    if unmatched_travel:
        warnings.append(
            f"{len(unmatched_travel)} Travel channel(s) are unmatched, representing {unmatched_travel_revenue:,.2f} of revenue."
        )

    strongest = aligned.sort_values(["observed_profit_after_spend", "travel_revenue"], ascending=False).iloc[0]
    summary = (
        f"{str(strongest['channel']).title()} has the strongest observed Travel profit after Marketing spend "
        f"among shared channels. Overall, shared-channel Travel revenue was {revenue_to_spend:.2f}× spend."
        if revenue_to_spend is not None else
        "Shared channels are aligned, but zero Marketing spend prevents revenue-to-spend analysis."
    )

    return {
        "analysis": "acquisition_to_realized_revenue", "title": "Acquisition to Realized Revenue",
        "summary": summary,
        "linkage": {
            "matched_channels": len(shared_channels),
            "marketing_channels": len(marketing_channels), "travel_channels": len(travel_channels),
            "marketing_match_percent": round(marketing_coverage * 100, 1),
            "travel_match_percent": round(travel_coverage * 100, 1),
            "unmatched_marketing_channels": len(unmatched_marketing),
            "unmatched_travel_channels": len(unmatched_travel),
            "unmatched_marketing_spend": round(unmatched_marketing_spend, 2),
            "unmatched_travel_revenue": round(unmatched_travel_revenue, 2),
            "confidence": "high" if min(marketing_coverage, travel_coverage) >= 0.8 else "medium",
        },
        "cards": [
            {"label": "Shared-channel spend", "value": spend, "format": "currency", "scope": "Matched channel labels"},
            {"label": "Marketing bookings", "value": marketing_bookings, "format": "integer", "scope": "Marketing attribution"},
            {"label": "Travel bookings", "value": travel_bookings, "format": "integer", "scope": "Distinct booking IDs or rows"},
            {"label": "Marketing-attributed revenue", "value": attributed_revenue, "format": "currency", "scope": "Shared channels"},
            {"label": "Travel revenue", "value": travel_revenue, "format": "currency", "scope": "Shared channels"},
            {"label": "Travel net profit", "value": travel_profit, "format": "currency", "scope": "Shared channels"},
            {"label": "Observed profit after spend", "value": observed_profit_after_spend, "format": "currency", "scope": "Travel profit less Marketing spend"},
            {"label": "Marketing ROAS", "value": marketing_roas, "format": "number", "scope": "Attributed revenue / spend"},
            {"label": "Travel revenue / spend", "value": revenue_to_spend, "format": "number", "scope": "Observed ratio, not causal ROAS"},
            {"label": "Travel profit / spend", "value": profit_to_spend, "format": "number", "scope": "Observed ratio"},
            {"label": "Travel contribution margin", "value": contribution_margin, "format": "percent", "scope": "Net profit / revenue"},
            {"label": "Cost per Travel booking", "value": cost_per_travel_booking, "format": "currency", "scope": "Spend / Travel bookings"},
            {"label": "Travel / marketing bookings", "value": booking_tracking_ratio, "format": "percent", "scope": "Diagnostic ratio"},
            {"label": "Travel / attributed revenue", "value": revenue_realization_ratio, "format": "percent", "scope": "Diagnostic ratio"},
            {"label": "Passengers", "value": passengers, "format": "integer", "scope": "Shared Travel channels"},
        ],
        "warnings": warnings,
        "table": {
            "title": "Observed channel economics · shared channel labels only",
            "columns": [
                "Channel", "Spend", "Marketing bookings", "Travel bookings", "Attributed revenue",
                "Travel revenue", "Travel net profit", "Revenue / spend", "Margin %", "Booking gap",
                "Revenue gap", "Profit after spend",
            ],
            "rows": rows,
        },
        "definitions": {
            "channel_alignment": "Marketing and Travel are aggregated separately after channel labels are normalized for case and surrounding whitespace.",
            "travel_booking_count": "Distinct mapped booking IDs are counted when available; otherwise each Travel row counts as one booking record.",
            "observed_profit_after_spend": "Travel net profit less Marketing spend on the same shared channel label; this is not incremental profit attribution.",
            "scope_rule": "Cross-dataset metrics use shared channel labels only; unmatched spend and Travel revenue remain visible in linkage coverage.",
        },
    }


def capacity_adjusted_package_performance_analysis(travel: Any, inventory: Any) -> dict[str, Any]:
    """Compare Travel package economics with the latest available capacity snapshot."""
    if not {"package", "revenue", "net_profit"} <= set(travel.mapping):
        raise ValueError("Capacity-adjusted performance requires mapped Package, Revenue, and Net profit in Travel.")
    if not {"product", "capacity_units", "booked_units"} <= set(inventory.mapping):
        raise ValueError("Map Product, Capacity units, and Booked units in Inventory before running this analysis.")

    travel_frame = _clean_entity_ids(
        _analysis_frame(travel, ["package", "booking_id", "status", "revenue", "net_profit", "pax"]), "package"
    )
    inventory_frame = _analysis_frame(
        inventory, [
            "product", "snapshot_date", "capacity_units", "booked_units", "committed_units",
            "available_units", "released_units", "expired_units", "cancelled_units", "unit_cost",
            "revenue", "commitment_cost",
        ],
    ).rename(columns={"product": "package"})
    inventory_frame = _clean_entity_ids(inventory_frame, "package")
    if travel_frame.empty or inventory_frame.empty:
        raise ValueError("The mapped package/product fields do not contain usable values.")

    scope = travel.business_rules.get("reporting_scope", "all")
    if "status" in travel_frame and scope != "all":
        statuses = travel_frame["status"].astype("string").str.strip().str.lower()
        confirmed = {
            str(value).strip().lower() for value in travel.business_rules.get("confirmed_statuses", [])
        }
        cancelled = {
            str(value).strip().lower() for value in travel.business_rules.get("cancelled_statuses", [])
        }
        if scope == "confirmed_only":
            travel_frame = travel_frame.loc[statuses.isin(confirmed)].copy()
        elif scope == "exclude_cancelled":
            travel_frame = travel_frame.loc[~statuses.isin(cancelled)].copy()
    if travel_frame.empty:
        raise ValueError("No Travel rows remain after applying the configured reporting scope.")

    latest_snapshot = None
    if "snapshot_date" in inventory_frame:
        parsed_snapshots = pd.to_datetime(inventory_frame["snapshot_date"], errors="coerce")
        if parsed_snapshots.notna().any():
            latest_snapshot = parsed_snapshots.max()
            latest_by_package = parsed_snapshots.groupby(inventory_frame["package"]).transform("max")
            inventory_frame = inventory_frame.loc[parsed_snapshots.eq(latest_by_package)].copy()

    travel_packages = set(travel_frame["package"].unique())
    inventory_packages = set(inventory_frame["package"].unique())
    shared_packages = travel_packages & inventory_packages
    travel_coverage = len(shared_packages) / len(travel_packages) if travel_packages else 0
    inventory_coverage = len(shared_packages) / len(inventory_packages) if inventory_packages else 0
    if not shared_packages or min(travel_coverage, inventory_coverage) < 0.5:
        raise ValueError(
            "Fewer than 50% of distinct package labels align across Travel and Inventory. "
            "Standardize Package and Product labels before running this comparison."
        )

    travel_frame["travel_revenue"] = _numeric(travel_frame, "revenue")
    travel_frame["travel_profit"] = _numeric(travel_frame, "net_profit")
    travel_frame["passengers"] = _numeric(travel_frame, "pax")
    if "booking_id" in travel_frame:
        booking_ids = travel_frame["booking_id"].astype("string").str.strip().str.lower()
        valid_ids = booking_ids.notna() & booking_ids.ne("")
        travel_frame["booking_marker"] = booking_ids.where(valid_ids, "row-" + travel_frame.index.astype(str))
    else:
        travel_frame["booking_marker"] = "row-" + travel_frame.index.astype(str)
    travel_grouped = travel_frame.groupby("package", as_index=False).agg(
        travel_bookings=("booking_marker", "nunique"), travel_revenue=("travel_revenue", "sum"),
        travel_profit=("travel_profit", "sum"), passengers=("passengers", "sum"),
    )

    for field in (
        "capacity_units", "booked_units", "committed_units", "available_units", "released_units",
        "expired_units", "cancelled_units", "unit_cost", "revenue", "commitment_cost",
    ):
        inventory_frame[field] = _numeric(inventory_frame, field)
    if "commitment_cost" not in inventory.mapping and {"committed_units", "unit_cost"} <= set(inventory.mapping):
        inventory_frame["commitment_cost"] = inventory_frame["committed_units"] * inventory_frame["unit_cost"]
    inventory_grouped = inventory_frame.groupby("package", as_index=False).agg(
        capacity_units=("capacity_units", "sum"), booked_units=("booked_units", "sum"),
        committed_units=("committed_units", "sum"), available_units=("available_units", "sum"),
        released_units=("released_units", "sum"), expired_units=("expired_units", "sum"),
        cancelled_units=("cancelled_units", "sum"), commitment_cost=("commitment_cost", "sum"),
        inventory_revenue=("revenue", "sum"),
    )
    missing_available = "available_units" not in inventory.mapping
    if missing_available:
        inventory_grouped["available_units"] = (
            inventory_grouped["capacity_units"] - inventory_grouped["booked_units"]
        ).clip(lower=0)

    aligned = travel_grouped.merge(inventory_grouped, on="package", how="inner")
    aligned["utilization"] = aligned["booked_units"] / aligned["capacity_units"].replace(0, pd.NA)
    aligned["expiry_rate"] = aligned["expired_units"] / aligned["capacity_units"].replace(0, pd.NA)
    aligned["commitment_utilization"] = aligned["booked_units"] / aligned["committed_units"].replace(0, pd.NA)
    aligned["profit_per_capacity_unit"] = aligned["travel_profit"] / aligned["capacity_units"].replace(0, pd.NA)
    aligned["profit_per_booked_unit"] = aligned["travel_profit"] / aligned["booked_units"].replace(0, pd.NA)
    aligned["commitment_coverage"] = aligned["travel_profit"] / aligned["commitment_cost"].replace(0, pd.NA)
    aligned["profit_less_commitment"] = aligned["travel_profit"] - aligned["commitment_cost"]

    capacity = float(aligned["capacity_units"].sum())
    booked_units = float(aligned["booked_units"].sum())
    available_units = float(aligned["available_units"].sum())
    committed_units = float(aligned["committed_units"].sum())
    expired_units = float(aligned["expired_units"].sum())
    travel_bookings = int(aligned["travel_bookings"].sum())
    travel_revenue = float(aligned["travel_revenue"].sum())
    travel_profit = float(aligned["travel_profit"].sum())
    commitment_cost = float(aligned["commitment_cost"].sum())
    utilization = booked_units / capacity if capacity else None
    expiry_rate = expired_units / capacity if capacity else None
    profit_per_capacity = travel_profit / capacity if capacity else None
    profit_per_booked = travel_profit / booked_units if booked_units else None
    commitment_coverage = travel_profit / commitment_cost if commitment_cost else None
    profit_less_commitment = travel_profit - commitment_cost
    unmatched_travel_revenue = float(
        travel_grouped.loc[~travel_grouped["package"].isin(shared_packages), "travel_revenue"].sum()
    )
    unmatched_inventory_capacity = float(
        inventory_grouped.loc[~inventory_grouped["package"].isin(shared_packages), "capacity_units"].sum()
    )

    def optional_number(value: Any, digits: int = 2) -> float | None:
        return None if pd.isna(value) else round(float(value), digits)

    rows = []
    for row in aligned.sort_values(["profit_per_capacity_unit", "travel_profit"], ascending=False).itertuples():
        rows.append([
            str(row.package).title(), int(row.travel_bookings), round(float(row.travel_revenue), 2),
            round(float(row.travel_profit), 2), round(float(row.capacity_units), 0),
            round(float(row.booked_units), 0), optional_number(row.utilization * 100, 1),
            round(float(row.available_units), 0), round(float(row.expired_units), 0),
            optional_number(row.expiry_rate * 100, 1), round(float(row.commitment_cost), 2),
            optional_number(row.profit_per_capacity_unit), optional_number(row.commitment_coverage),
            round(float(row.profit_less_commitment), 2),
        ])

    unmatched_travel = sorted(travel_packages - shared_packages)
    unmatched_inventory = sorted(inventory_packages - shared_packages)
    warnings = [
        "This is a package-level comparison, not a row-level join. Travel bookings are not treated as individual inventory records.",
        f"Travel values follow the configured reporting scope: {scope.replace('_', ' ')}.",
        "Profit less commitment cost is a diagnostic exposure measure. Do not treat it as adjusted accounting profit if Travel net profit already includes supplier or inventory costs.",
    ]
    if latest_snapshot is not None:
        warnings.append(
            f"Capacity metrics use each product's latest Inventory snapshot; the newest date is {latest_snapshot.date().isoformat()}."
        )
    else:
        warnings.append("Inventory has no usable snapshot date, so capacity metrics aggregate all uploaded Inventory rows.")
    if unmatched_travel:
        warnings.append(
            f"{len(unmatched_travel)} Travel package(s) are unmatched, representing {unmatched_travel_revenue:,.2f} of revenue."
        )
    if unmatched_inventory:
        warnings.append(
            f"{len(unmatched_inventory)} Inventory product(s) are unmatched, representing {unmatched_inventory_capacity:,.0f} capacity units."
        )

    risk_rows = aligned.loc[(aligned["utilization"].fillna(0) < 0.7) & (aligned["commitment_cost"] > 0)]
    if not risk_rows.empty:
        risk = risk_rows.sort_values(["commitment_cost", "available_units"], ascending=False).iloc[0]
        summary = (
            f"{str(risk['package']).title()} has the largest commitment exposure among packages below 70% utilization. "
            f"Shared packages are {utilization:.1%} utilized overall."
        )
    else:
        strongest = aligned.sort_values(["profit_per_capacity_unit", "travel_profit"], ascending=False).iloc[0]
        summary = (
            f"{str(strongest['package']).title()} generates the highest Travel profit per available capacity unit. "
            f"Shared packages are {utilization:.1%} utilized overall."
        ) if utilization is not None else "Shared packages are aligned, but zero capacity prevents utilization analysis."

    return {
        "analysis": "capacity_adjusted_package_performance",
        "title": "Capacity-adjusted Package Performance", "summary": summary,
        "linkage": {
            "matched_packages": len(shared_packages),
            "travel_packages": len(travel_packages), "inventory_packages": len(inventory_packages),
            "travel_match_percent": round(travel_coverage * 100, 1),
            "inventory_match_percent": round(inventory_coverage * 100, 1),
            "unmatched_travel_packages": len(unmatched_travel),
            "unmatched_inventory_packages": len(unmatched_inventory),
            "unmatched_travel_revenue": round(unmatched_travel_revenue, 2),
            "unmatched_inventory_capacity": round(unmatched_inventory_capacity, 2),
            "latest_inventory_snapshot": latest_snapshot.date().isoformat() if latest_snapshot is not None else None,
            "confidence": "high" if min(travel_coverage, inventory_coverage) >= 0.8 else "medium",
        },
        "cards": [
            {"label": "Travel bookings", "value": travel_bookings, "format": "integer", "scope": "Shared packages"},
            {"label": "Travel revenue", "value": travel_revenue, "format": "currency", "scope": "Shared packages"},
            {"label": "Travel net profit", "value": travel_profit, "format": "currency", "scope": "Shared packages"},
            {"label": "Capacity units", "value": capacity, "format": "integer", "scope": "Latest Inventory snapshot"},
            {"label": "Booked units", "value": booked_units, "format": "integer", "scope": "Latest Inventory snapshot"},
            {"label": "Available units", "value": available_units, "format": "integer", "scope": "Mapped or derived"},
            {"label": "Capacity utilization", "value": utilization, "format": "percent", "scope": "Booked / capacity"},
            {"label": "Committed units", "value": committed_units, "format": "integer", "scope": "Shared packages"},
            {"label": "Expired units", "value": expired_units, "format": "integer", "scope": "Shared packages"},
            {"label": "Expiry rate", "value": expiry_rate, "format": "percent", "scope": "Expired / capacity"},
            {"label": "Commitment cost", "value": commitment_cost, "format": "currency", "scope": "Mapped or derived"},
            {"label": "Profit per capacity unit", "value": profit_per_capacity, "format": "currency", "scope": "Travel profit / capacity"},
            {"label": "Profit per booked unit", "value": profit_per_booked, "format": "currency", "scope": "Travel profit / booked units"},
            {"label": "Commitment coverage", "value": commitment_coverage, "format": "number", "scope": "Travel profit / commitment cost"},
            {"label": "Profit less commitment", "value": profit_less_commitment, "format": "currency", "scope": "Diagnostic exposure only"},
        ],
        "warnings": warnings,
        "table": {
            "title": "Package economics and capacity · shared package labels only",
            "columns": [
                "Package", "Travel bookings", "Travel revenue", "Travel profit", "Capacity", "Booked units",
                "Utilization %", "Available", "Expired", "Expiry %", "Commitment cost",
                "Profit / capacity", "Commitment coverage", "Profit less commitment",
            ],
            "rows": rows,
        },
        "definitions": {
            "snapshot_rule": "When Snapshot date is mapped, only each product's latest available snapshot is used so repeated snapshots are not added together.",
            "available_units": "Uses mapped Available units; otherwise capacity less booked units, floored at zero.",
            "commitment_cost": "Uses mapped Commitment cost; otherwise committed units multiplied by unit cost when both are available.",
            "scope_rule": "Cross-dataset metrics use shared package labels only; unmatched Travel revenue and Inventory capacity remain visible.",
        },
    }


def supplier_and_capacity_risk_analysis(supplier: Any, inventory: Any) -> dict[str, Any]:
    """Compare supplier performance aggregates with current capacity exposure."""
    if not {"supplier", "purchase_amount"} <= set(supplier.mapping):
        raise ValueError("Supplier and Capacity Risk requires mapped Supplier and Purchase amount fields.")
    if not {"supplier", "capacity_units", "booked_units"} <= set(inventory.mapping):
        raise ValueError("Map Supplier, Capacity units, and Booked units in Inventory before running this analysis.")

    supplier_frame = _clean_entity_ids(
        _analysis_frame(supplier, [
            "supplier", "purchase_amount", "payment_status", "late_deliveries", "total_deliveries",
            "service_failures", "quality_score", "revenue_supported",
        ]), "supplier",
    )
    inventory_frame = _clean_entity_ids(
        _analysis_frame(inventory, [
            "supplier", "snapshot_date", "capacity_units", "booked_units", "committed_units",
            "available_units", "expired_units", "unit_cost", "commitment_cost",
        ]), "supplier",
    )
    if supplier_frame.empty or inventory_frame.empty:
        raise ValueError("The mapped supplier fields do not contain usable values.")

    latest_snapshot = None
    if "snapshot_date" in inventory_frame:
        parsed_snapshots = pd.to_datetime(inventory_frame["snapshot_date"], errors="coerce")
        if parsed_snapshots.notna().any():
            latest_snapshot = parsed_snapshots.max()
            latest_by_supplier = parsed_snapshots.groupby(inventory_frame["supplier"]).transform("max")
            inventory_frame = inventory_frame.loc[parsed_snapshots.eq(latest_by_supplier)].copy()

    supplier_names = set(supplier_frame["supplier"].unique())
    inventory_suppliers = set(inventory_frame["supplier"].unique())
    shared_suppliers = supplier_names & inventory_suppliers
    supplier_coverage = len(shared_suppliers) / len(supplier_names) if supplier_names else 0
    inventory_coverage = len(shared_suppliers) / len(inventory_suppliers) if inventory_suppliers else 0
    if not shared_suppliers or min(supplier_coverage, inventory_coverage) < 0.5:
        raise ValueError(
            "Fewer than 50% of distinct supplier labels align across Supplier and Inventory data. "
            "Standardize supplier names or codes before running this comparison."
        )

    supplier_frame["supplier_spend"] = _numeric(supplier_frame, "purchase_amount")
    supplier_frame["late_deliveries"] = _numeric(supplier_frame, "late_deliveries")
    supplier_frame["total_deliveries"] = _numeric(supplier_frame, "total_deliveries")
    supplier_frame["service_failures"] = _numeric(supplier_frame, "service_failures")
    supplier_frame["quality_score"] = pd.to_numeric(
        supplier_frame["quality_score"], errors="coerce"
    ) if "quality_score" in supplier_frame else pd.Series(float("nan"), index=supplier_frame.index)
    supplier_frame["revenue_supported"] = _numeric(supplier_frame, "revenue_supported")
    unpaid_statuses = {
        str(value).strip().lower() for value in supplier.business_rules.get("unpaid_statuses", [])
    }
    payment_available = "payment_status" in supplier_frame and bool(unpaid_statuses)
    if payment_available:
        payment_values = supplier_frame["payment_status"].astype("string").str.strip().str.lower()
        supplier_frame["unpaid_amount"] = supplier_frame["supplier_spend"] * payment_values.isin(unpaid_statuses)
    else:
        supplier_frame["unpaid_amount"] = 0.0
    supplier_grouped = supplier_frame.groupby("supplier", as_index=False).agg(
        supplier_spend=("supplier_spend", "sum"), unpaid_amount=("unpaid_amount", "sum"),
        late_deliveries=("late_deliveries", "sum"), total_deliveries=("total_deliveries", "sum"),
        service_failures=("service_failures", "sum"), quality_score=("quality_score", "mean"),
        revenue_supported=("revenue_supported", "sum"),
    )

    for field in (
        "capacity_units", "booked_units", "committed_units", "available_units", "expired_units",
        "unit_cost", "commitment_cost",
    ):
        inventory_frame[field] = _numeric(inventory_frame, field)
    if "commitment_cost" not in inventory.mapping and {"committed_units", "unit_cost"} <= set(inventory.mapping):
        inventory_frame["commitment_cost"] = inventory_frame["committed_units"] * inventory_frame["unit_cost"]
    inventory_grouped = inventory_frame.groupby("supplier", as_index=False).agg(
        capacity_units=("capacity_units", "sum"), booked_units=("booked_units", "sum"),
        committed_units=("committed_units", "sum"), available_units=("available_units", "sum"),
        expired_units=("expired_units", "sum"), commitment_cost=("commitment_cost", "sum"),
    )
    if "available_units" not in inventory.mapping:
        inventory_grouped["available_units"] = (
            inventory_grouped["capacity_units"] - inventory_grouped["booked_units"]
        ).clip(lower=0)

    aligned = supplier_grouped.merge(inventory_grouped, on="supplier", how="inner")
    aligned["utilization"] = aligned["booked_units"] / aligned["capacity_units"].replace(0, pd.NA)
    delivery_available = {"late_deliveries", "total_deliveries"} <= set(supplier.mapping)
    failure_available = {"service_failures", "total_deliveries"} <= set(supplier.mapping)
    expiry_available = "expired_units" in inventory.mapping
    aligned["late_rate"] = (
        aligned["late_deliveries"] / aligned["total_deliveries"].replace(0, pd.NA)
        if delivery_available else float("nan")
    )
    aligned["failure_rate"] = (
        aligned["service_failures"] / aligned["total_deliveries"].replace(0, pd.NA)
        if failure_available else float("nan")
    )
    aligned["expiry_rate"] = (
        aligned["expired_units"] / aligned["capacity_units"].replace(0, pd.NA)
        if expiry_available else float("nan")
    )
    aligned["unpaid_share"] = (
        aligned["unpaid_amount"] / aligned["supplier_spend"].replace(0, pd.NA)
        if payment_available else float("nan")
    )
    aligned["on_time_rate"] = 1 - aligned["late_rate"]
    risk_components = [(1 - aligned["utilization"]).clip(lower=0, upper=1)]
    for available, column in (
        (delivery_available, "late_rate"), (failure_available, "failure_rate"),
        (expiry_available, "expiry_rate"), (payment_available, "unpaid_share"),
    ):
        if available:
            risk_components.append(aligned[column].clip(lower=0, upper=1))
    aligned["risk_score"] = pd.concat(risk_components, axis=1).mean(axis=1, skipna=True) * 100

    supplier_spend = float(aligned["supplier_spend"].sum())
    unpaid_amount = float(aligned["unpaid_amount"].sum())
    total_deliveries = float(aligned["total_deliveries"].sum())
    late_deliveries = float(aligned["late_deliveries"].sum())
    service_failures = float(aligned["service_failures"].sum())
    capacity = float(aligned["capacity_units"].sum())
    booked = float(aligned["booked_units"].sum())
    available = float(aligned["available_units"].sum())
    expired = float(aligned["expired_units"].sum())
    commitment_cost = float(aligned["commitment_cost"].sum())
    on_time_rate = 1 - late_deliveries / total_deliveries if delivery_available and total_deliveries else None
    failure_rate = service_failures / total_deliveries if failure_available and total_deliveries else None
    utilization = booked / capacity if capacity else None
    expiry_rate = expired / capacity if expiry_available and capacity else None
    unpaid_share = unpaid_amount / supplier_spend if payment_available and supplier_spend else None
    weighted_risk = (
        float((aligned["risk_score"] * aligned["capacity_units"]).sum() / capacity)
        if capacity else float(aligned["risk_score"].mean())
    )
    unmatched_supplier_spend = float(
        supplier_grouped.loc[~supplier_grouped["supplier"].isin(shared_suppliers), "supplier_spend"].sum()
    )
    unmatched_inventory_capacity = float(
        inventory_grouped.loc[~inventory_grouped["supplier"].isin(shared_suppliers), "capacity_units"].sum()
    )

    def optional_number(value: Any, digits: int = 2) -> float | None:
        return None if pd.isna(value) else round(float(value), digits)

    rows = []
    for row in aligned.sort_values(["risk_score", "capacity_units"], ascending=False).itertuples():
        rows.append([
            str(row.supplier).title(), round(float(row.supplier_spend), 2),
            round(float(row.unpaid_amount), 2) if payment_available else None,
            optional_number(row.on_time_rate * 100, 1), optional_number(row.failure_rate * 100, 1),
            optional_number(row.quality_score, 1), round(float(row.capacity_units), 0),
            round(float(row.booked_units), 0), optional_number(row.utilization * 100, 1),
            round(float(row.available_units), 0), round(float(row.expired_units), 0) if expiry_available else None,
            optional_number(row.expiry_rate * 100, 1), round(float(row.commitment_cost), 2),
            optional_number(row.risk_score, 1),
        ])

    unmatched_supplier = sorted(supplier_names - shared_suppliers)
    unmatched_inventory = sorted(inventory_suppliers - shared_suppliers)
    warnings = [
        "This is a supplier-level comparison, not a transaction-to-inventory join.",
        "Confirm that Supplier transactions and the Inventory snapshot cover compatible business periods before acting on the comparison.",
        "The diagnostic risk score equally weights capacity underutilization and each available signal: late deliveries, service failures, expiry, and unpaid exposure.",
    ]
    if latest_snapshot is not None:
        warnings.append(
            f"Capacity metrics use each supplier's latest Inventory snapshot; the newest date is {latest_snapshot.date().isoformat()}."
        )
    else:
        warnings.append("Inventory has no usable snapshot date, so capacity metrics aggregate all uploaded rows.")
    missing_signals = []
    if not delivery_available:
        missing_signals.append("delivery reliability")
    if not failure_available:
        missing_signals.append("service failures")
    if not expiry_available:
        missing_signals.append("expired capacity")
    if not payment_available:
        missing_signals.append("payment exposure")
    if missing_signals:
        warnings.append(f"Risk scoring excludes unavailable signals: {', '.join(missing_signals)}.")
    if unmatched_supplier:
        warnings.append(
            f"{len(unmatched_supplier)} Supplier record label(s) are unmatched, representing {unmatched_supplier_spend:,.2f} of spend."
        )
    if unmatched_inventory:
        warnings.append(
            f"{len(unmatched_inventory)} Inventory supplier(s) are unmatched, representing {unmatched_inventory_capacity:,.0f} capacity units."
        )

    riskiest = aligned.sort_values(["risk_score", "capacity_units"], ascending=False).iloc[0]
    summary = (
        f"{str(riskiest['supplier']).title()} has the highest diagnostic supplier-capacity risk score "
        f"({float(riskiest['risk_score']):.1f}/100). Shared capacity is {utilization:.1%} utilized overall."
        if utilization is not None else
        f"{str(riskiest['supplier']).title()} has the highest diagnostic risk score, but zero capacity prevents utilization analysis."
    )

    return {
        "analysis": "supplier_and_capacity_risk", "title": "Supplier and Capacity Risk", "summary": summary,
        "linkage": {
            "matched_suppliers": len(shared_suppliers),
            "supplier_records": len(supplier_names), "inventory_suppliers": len(inventory_suppliers),
            "supplier_match_percent": round(supplier_coverage * 100, 1),
            "inventory_match_percent": round(inventory_coverage * 100, 1),
            "unmatched_supplier_records": len(unmatched_supplier),
            "unmatched_inventory_suppliers": len(unmatched_inventory),
            "unmatched_supplier_spend": round(unmatched_supplier_spend, 2),
            "unmatched_inventory_capacity": round(unmatched_inventory_capacity, 2),
            "latest_inventory_snapshot": latest_snapshot.date().isoformat() if latest_snapshot is not None else None,
            "confidence": "high" if min(supplier_coverage, inventory_coverage) >= 0.8 else "medium",
        },
        "cards": [
            {"label": "Supplier spend", "value": supplier_spend, "format": "currency", "scope": "Shared suppliers"},
            {"label": "Outstanding payments", "value": unpaid_amount if payment_available else None, "format": "currency", "scope": "Recognized unpaid statuses"},
            {"label": "Unpaid spend share", "value": unpaid_share, "format": "percent", "scope": "Outstanding / spend"},
            {"label": "On-time delivery rate", "value": on_time_rate, "format": "percent", "scope": "Recognized delivery totals"},
            {"label": "Service-failure rate", "value": failure_rate, "format": "percent", "scope": "Failures / deliveries"},
            {"label": "Capacity units", "value": capacity, "format": "integer", "scope": "Latest supplier snapshots"},
            {"label": "Booked units", "value": booked, "format": "integer", "scope": "Shared suppliers"},
            {"label": "Available units", "value": available, "format": "integer", "scope": "Mapped or derived"},
            {"label": "Capacity utilization", "value": utilization, "format": "percent", "scope": "Booked / capacity"},
            {"label": "Expired units", "value": expired if expiry_available else None, "format": "integer", "scope": "Shared suppliers"},
            {"label": "Expiry rate", "value": expiry_rate, "format": "percent", "scope": "Expired / capacity"},
            {"label": "Commitment cost", "value": commitment_cost, "format": "currency", "scope": "Mapped or derived"},
            {"label": "Capacity-weighted risk", "value": weighted_risk, "format": "number", "scope": "Diagnostic score / 100"},
        ],
        "warnings": warnings,
        "table": {
            "title": "Supplier reliability and capacity exposure · shared suppliers only",
            "columns": [
                "Supplier", "Spend", "Outstanding", "On-time %", "Failure %", "Quality", "Capacity",
                "Booked", "Utilization %", "Available", "Expired", "Expiry %", "Commitment cost", "Risk / 100",
            ],
            "rows": rows,
        },
        "definitions": {
            "snapshot_rule": "When Snapshot date is mapped, only each supplier's latest Inventory snapshot is used.",
            "risk_score": "Equal-weight average of mapped rates after capping each at 100%: underutilization, late delivery, failure, expiry, and unpaid exposure.",
            "payment_exposure": "Purchase amount on Supplier rows whose payment status matches configured unpaid statuses.",
            "scope_rule": "Cross-dataset metrics use shared supplier labels only; unmatched spend and capacity remain visible.",
        },
    }


def price_realization_and_contribution_analysis(pricing: Any, travel: Any) -> dict[str, Any]:
    """Compare package-level pricing realization with observed Travel contribution."""
    if not {"product", "list_price", "selling_price", "units"} <= set(pricing.mapping):
        raise ValueError("Price Realization requires mapped Product, List price, Selling price, and Units in Pricing.")
    if not {"package", "revenue", "net_profit"} <= set(travel.mapping):
        raise ValueError("Map Package, Revenue, and Net profit in Travel before running this analysis.")

    pricing_frame = _analysis_frame(pricing, [
        "product", "date", "booking_status", "list_price", "quoted_price", "selling_price",
        "units", "revenue", "variable_cost", "net_profit", "competitor_price",
    ]).rename(columns={"product": "package"})
    pricing_frame = _clean_entity_ids(pricing_frame, "package")
    travel_frame = _clean_entity_ids(
        _analysis_frame(travel, ["package", "booking_id", "status", "revenue", "net_profit", "pax"]), "package"
    )
    if pricing_frame.empty or travel_frame.empty:
        raise ValueError("The mapped product/package fields do not contain usable values.")

    pricing_scope = "all pricing rows"
    confirmed_pricing = {
        str(value).strip().lower() for value in pricing.business_rules.get("confirmed_statuses", [])
    }
    if "booking_status" in pricing_frame and confirmed_pricing:
        statuses = pricing_frame["booking_status"].astype("string").str.strip().str.lower()
        pricing_frame = pricing_frame.loc[statuses.isin(confirmed_pricing)].copy()
        pricing_scope = "recognized confirmed pricing rows"
    if pricing_frame.empty:
        raise ValueError("No Pricing rows remain after applying recognized confirmed statuses.")

    travel_scope = travel.business_rules.get("reporting_scope", "all")
    if "status" in travel_frame and travel_scope != "all":
        statuses = travel_frame["status"].astype("string").str.strip().str.lower()
        confirmed_travel = {
            str(value).strip().lower() for value in travel.business_rules.get("confirmed_statuses", [])
        }
        cancelled_travel = {
            str(value).strip().lower() for value in travel.business_rules.get("cancelled_statuses", [])
        }
        if travel_scope == "confirmed_only":
            travel_frame = travel_frame.loc[statuses.isin(confirmed_travel)].copy()
        elif travel_scope == "exclude_cancelled":
            travel_frame = travel_frame.loc[~statuses.isin(cancelled_travel)].copy()
    if travel_frame.empty:
        raise ValueError("No Travel rows remain after applying the configured reporting scope.")

    pricing_packages = set(pricing_frame["package"].unique())
    travel_packages = set(travel_frame["package"].unique())
    shared_packages = pricing_packages & travel_packages
    pricing_coverage = len(shared_packages) / len(pricing_packages) if pricing_packages else 0
    travel_coverage = len(shared_packages) / len(travel_packages) if travel_packages else 0
    if not shared_packages or min(pricing_coverage, travel_coverage) < 0.5:
        raise ValueError(
            "Fewer than 50% of distinct package labels align across Pricing and Travel. "
            "Standardize Product and Package labels before running this comparison."
        )

    pricing_frame["units_value"] = _numeric(pricing_frame, "units")
    pricing_frame["list_value"] = _numeric(pricing_frame, "list_price") * pricing_frame["units_value"]
    pricing_frame["selling_value"] = _numeric(pricing_frame, "selling_price") * pricing_frame["units_value"]
    pricing_frame["quoted_value"] = _numeric(pricing_frame, "quoted_price") * pricing_frame["units_value"]
    pricing_frame["competitor_value"] = _numeric(pricing_frame, "competitor_price") * pricing_frame["units_value"]
    pricing_frame["pricing_revenue"] = (
        _numeric(pricing_frame, "revenue") if "revenue" in pricing.mapping else pricing_frame["selling_value"]
    )
    if "net_profit" in pricing.mapping:
        pricing_frame["pricing_profit"] = _numeric(pricing_frame, "net_profit")
        pricing_profit_available = True
    elif "variable_cost" in pricing.mapping:
        pricing_frame["pricing_profit"] = pricing_frame["pricing_revenue"] - _numeric(pricing_frame, "variable_cost")
        pricing_profit_available = True
    else:
        pricing_frame["pricing_profit"] = 0.0
        pricing_profit_available = False
    pricing_grouped = pricing_frame.groupby("package", as_index=False).agg(
        pricing_units=("units_value", "sum"), list_value=("list_value", "sum"),
        quoted_value=("quoted_value", "sum"), selling_value=("selling_value", "sum"),
        competitor_value=("competitor_value", "sum"), pricing_revenue=("pricing_revenue", "sum"),
        pricing_profit=("pricing_profit", "sum"),
    )

    travel_frame["travel_revenue"] = _numeric(travel_frame, "revenue")
    travel_frame["travel_profit"] = _numeric(travel_frame, "net_profit")
    travel_frame["passengers"] = _numeric(travel_frame, "pax")
    if "booking_id" in travel_frame:
        booking_ids = travel_frame["booking_id"].astype("string").str.strip().str.lower()
        valid_ids = booking_ids.notna() & booking_ids.ne("")
        travel_frame["booking_marker"] = booking_ids.where(valid_ids, "row-" + travel_frame.index.astype(str))
    else:
        travel_frame["booking_marker"] = "row-" + travel_frame.index.astype(str)
    travel_grouped = travel_frame.groupby("package", as_index=False).agg(
        travel_bookings=("booking_marker", "nunique"), travel_revenue=("travel_revenue", "sum"),
        travel_profit=("travel_profit", "sum"), passengers=("passengers", "sum"),
    )

    aligned = pricing_grouped.merge(travel_grouped, on="package", how="inner")
    aligned["average_list_price"] = aligned["list_value"] / aligned["pricing_units"].replace(0, pd.NA)
    aligned["average_selling_price"] = aligned["selling_value"] / aligned["pricing_units"].replace(0, pd.NA)
    aligned["price_realization"] = aligned["selling_value"] / aligned["list_value"].replace(0, pd.NA)
    aligned["pricing_leakage"] = aligned["list_value"] - aligned["selling_value"]
    aligned["discount_rate"] = aligned["pricing_leakage"] / aligned["list_value"].replace(0, pd.NA)
    aligned["travel_margin"] = aligned["travel_profit"] / aligned["travel_revenue"].replace(0, pd.NA)
    aligned["travel_revenue_per_unit"] = aligned["travel_revenue"] / aligned["pricing_units"].replace(0, pd.NA)
    aligned["travel_profit_per_unit"] = aligned["travel_profit"] / aligned["pricing_units"].replace(0, pd.NA)
    aligned["revenue_gap"] = aligned["travel_revenue"] - aligned["pricing_revenue"]
    aligned["profit_gap"] = aligned["travel_profit"] - aligned["pricing_profit"]
    competitor_available = "competitor_price" in pricing.mapping
    aligned["competitor_gap"] = (
        (aligned["selling_value"] - aligned["competitor_value"]) /
        aligned["competitor_value"].replace(0, pd.NA)
        if competitor_available else float("nan")
    )

    units = float(aligned["pricing_units"].sum())
    list_value = float(aligned["list_value"].sum())
    selling_value = float(aligned["selling_value"].sum())
    pricing_revenue = float(aligned["pricing_revenue"].sum())
    pricing_profit = float(aligned["pricing_profit"].sum())
    travel_bookings = int(aligned["travel_bookings"].sum())
    travel_revenue = float(aligned["travel_revenue"].sum())
    travel_profit = float(aligned["travel_profit"].sum())
    passengers = float(aligned["passengers"].sum())
    price_realization = selling_value / list_value if list_value else None
    pricing_leakage = list_value - selling_value
    discount_rate = pricing_leakage / list_value if list_value else None
    average_selling_price = selling_value / units if units else None
    travel_margin = travel_profit / travel_revenue if travel_revenue else None
    travel_revenue_per_unit = travel_revenue / units if units else None
    travel_profit_per_unit = travel_profit / units if units else None
    revenue_gap = travel_revenue - pricing_revenue
    profit_gap = travel_profit - pricing_profit if pricing_profit_available else None
    competitor_gap = (
        (selling_value - float(aligned["competitor_value"].sum())) /
        float(aligned["competitor_value"].sum())
        if competitor_available and float(aligned["competitor_value"].sum()) else None
    )
    unmatched_pricing_value = float(
        pricing_grouped.loc[~pricing_grouped["package"].isin(shared_packages), "selling_value"].sum()
    )
    unmatched_travel_revenue = float(
        travel_grouped.loc[~travel_grouped["package"].isin(shared_packages), "travel_revenue"].sum()
    )

    def optional_number(value: Any, digits: int = 2) -> float | None:
        return None if pd.isna(value) else round(float(value), digits)

    rows = []
    for row in aligned.sort_values(["pricing_leakage", "travel_profit"], ascending=[False, False]).itertuples():
        rows.append([
            str(row.package).title(), round(float(row.pricing_units), 0),
            optional_number(row.average_list_price), optional_number(row.average_selling_price),
            optional_number(row.price_realization * 100, 1), round(float(row.pricing_leakage), 2),
            round(float(row.pricing_revenue), 2), int(row.travel_bookings),
            round(float(row.travel_revenue), 2), round(float(row.travel_profit), 2),
            optional_number(row.travel_margin * 100, 1), round(float(row.revenue_gap), 2),
            round(float(row.pricing_profit), 2) if pricing_profit_available else None,
            round(float(row.profit_gap), 2) if pricing_profit_available else None,
            optional_number(row.competitor_gap * 100, 1),
        ])

    unmatched_pricing = sorted(pricing_packages - shared_packages)
    unmatched_travel = sorted(travel_packages - shared_packages)
    warnings = [
        "This is a package-level comparison, not a price-record-to-booking join. It does not prove which quoted price produced a specific Travel booking.",
        "Confirm that Pricing and Travel exports cover compatible periods, currencies, taxes, and unit definitions before interpreting revenue gaps.",
        f"Pricing values use {pricing_scope}; Travel values use the {travel_scope.replace('_', ' ')} reporting scope.",
    ]
    if "booking_status" not in pricing_frame or not confirmed_pricing:
        warnings.append("Pricing has no recognizable confirmed-status filter, so realization includes all uploaded Pricing rows.")
    if not pricing_profit_available:
        warnings.append("Pricing profit is unavailable; map Net profit or Variable cost to compare planned and observed contribution.")
    if unmatched_pricing:
        warnings.append(
            f"{len(unmatched_pricing)} Pricing product(s) are unmatched, representing {unmatched_pricing_value:,.2f} of selling value."
        )
    if unmatched_travel:
        warnings.append(
            f"{len(unmatched_travel)} Travel package(s) are unmatched, representing {unmatched_travel_revenue:,.2f} of revenue."
        )

    leakage_leader = aligned.sort_values(["pricing_leakage", "travel_profit"], ascending=[False, False]).iloc[0]
    summary = (
        f"{str(leakage_leader['package']).title()} has the largest pricing leakage among shared packages. "
        f"Overall selling-price realization is {price_realization:.1%}, while observed Travel margin is {travel_margin:.1%}."
        if price_realization is not None and travel_margin is not None else
        "Shared packages are aligned, but zero list value or Travel revenue prevents realization and margin analysis."
    )

    return {
        "analysis": "price_realization_and_contribution", "title": "Price Realization and Contribution",
        "summary": summary,
        "linkage": {
            "matched_packages": len(shared_packages),
            "pricing_products": len(pricing_packages), "travel_packages": len(travel_packages),
            "pricing_match_percent": round(pricing_coverage * 100, 1),
            "travel_match_percent": round(travel_coverage * 100, 1),
            "unmatched_pricing_products": len(unmatched_pricing),
            "unmatched_travel_packages": len(unmatched_travel),
            "unmatched_pricing_selling_value": round(unmatched_pricing_value, 2),
            "unmatched_travel_revenue": round(unmatched_travel_revenue, 2),
            "confidence": "high" if min(pricing_coverage, travel_coverage) >= 0.8 else "medium",
        },
        "cards": [
            {"label": "Pricing units", "value": units, "format": "integer", "scope": "Shared products"},
            {"label": "List value", "value": list_value, "format": "currency", "scope": "List price × units"},
            {"label": "Selling value", "value": selling_value, "format": "currency", "scope": "Selling price × units"},
            {"label": "Average selling price", "value": average_selling_price, "format": "currency", "scope": "Weighted by units"},
            {"label": "Price realization", "value": price_realization, "format": "percent", "scope": "Selling / list value"},
            {"label": "Pricing leakage", "value": pricing_leakage, "format": "currency", "scope": "List less selling value"},
            {"label": "Weighted discount rate", "value": discount_rate, "format": "percent", "scope": "Leakage / list value"},
            {"label": "Pricing revenue", "value": pricing_revenue, "format": "currency", "scope": "Mapped revenue or selling value"},
            {"label": "Travel bookings", "value": travel_bookings, "format": "integer", "scope": "Shared packages"},
            {"label": "Travel revenue", "value": travel_revenue, "format": "currency", "scope": "Shared packages"},
            {"label": "Travel net profit", "value": travel_profit, "format": "currency", "scope": "Shared packages"},
            {"label": "Travel margin", "value": travel_margin, "format": "percent", "scope": "Profit / Travel revenue"},
            {"label": "Travel revenue per pricing unit", "value": travel_revenue_per_unit, "format": "currency", "scope": "Diagnostic unit comparison"},
            {"label": "Travel profit per pricing unit", "value": travel_profit_per_unit, "format": "currency", "scope": "Diagnostic unit comparison"},
            {"label": "Revenue gap", "value": revenue_gap, "format": "currency", "scope": "Travel less Pricing revenue"},
            {"label": "Contribution gap", "value": profit_gap, "format": "currency", "scope": "Travel less Pricing profit"},
            {"label": "Price vs competitor", "value": competitor_gap, "format": "percent", "scope": "Weighted selling-price gap"},
            {"label": "Passengers", "value": passengers, "format": "integer", "scope": "Shared Travel packages"},
        ],
        "warnings": warnings,
        "table": {
            "title": "Price realization and observed contribution · shared packages only",
            "columns": [
                "Package", "Pricing units", "Avg list price", "Avg selling price", "Realization %",
                "Pricing leakage", "Pricing revenue", "Travel bookings", "Travel revenue", "Travel profit",
                "Travel margin %", "Revenue gap", "Pricing profit", "Contribution gap", "Competitor gap %",
            ],
            "rows": rows,
        },
        "definitions": {
            "price_realization": "Unit-weighted selling value divided by unit-weighted list value.",
            "pricing_leakage": "List value less selling value; it is not automatically recoverable revenue.",
            "revenue_gap": "Observed Travel revenue less Pricing revenue on the same shared package label; differences may reflect scope, units, taxes, or timing.",
            "scope_rule": "Cross-dataset metrics use shared package labels only; unmatched Pricing value and Travel revenue remain visible.",
        },
    }


def build_connected_executive_synthesis(
    connected_view: dict[str, Any], results: list[dict[str, Any]], failures: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Prioritize explicit signals from connected analyses without blending incompatible scopes."""
    failures = failures or []
    by_analysis = {result["analysis"]: result for result in results}
    action_by_type = {
        item["action"]["type"]: item["action"] for item in connected_view.get("insights", []) if item.get("action")
    }

    def card(analysis: str, label: str) -> dict[str, Any] | None:
        result = by_analysis.get(analysis)
        if not result:
            return None
        item = next((candidate for candidate in result.get("cards", []) if candidate["label"] == label), None)
        return {**item, "source": result["title"]} if item else None

    executive_cards = [item for item in (
        card("booking_to_cash", "Collection rate"),
        card("booking_to_cash", "Outstanding"),
        card("acquisition_quality", "CRM conversion rate"),
        card("acquisition_to_realized_revenue", "Observed profit after spend"),
        card("profit_after_service_recovery", "Profit consumed"),
        card("customer_lifetime_economics", "At-risk customers"),
        card("capacity_adjusted_package_performance", "Capacity utilization"),
        card("capacity_adjusted_package_performance", "Expiry rate"),
        card("supplier_and_capacity_risk", "Capacity-weighted risk"),
        card("price_realization_and_contribution", "Price realization"),
        card("price_realization_and_contribution", "Travel margin"),
    ) if item is not None]

    findings: list[dict[str, Any]] = []

    def add_finding(
        pillar: str, severity: str, score: int, title: str, evidence: str, action: str, source: str,
    ) -> None:
        findings.append({
            "pillar": pillar, "severity": severity, "priority_score": score, "title": title,
            "evidence": evidence, "recommended_action": action, "source_analysis": source,
        })

    collection = card("booking_to_cash", "Collection rate")
    outstanding = card("booking_to_cash", "Outstanding")
    if collection and collection["value"] is not None:
        value = float(collection["value"])
        if value < 0.8:
            add_finding("Cash", "high", 95, "Collections are the primary cash constraint",
                        f"Only {value:.1%} of invoiced value is collected; outstanding exposure is {float(outstanding['value'] or 0):,.0f}.",
                        "Prioritize overdue balances, deposits, and payment follow-up by booking before increasing acquisition spend.", collection["source"])
        elif value < 0.95:
            add_finding("Cash", "medium", 65, "Collections require tighter control",
                        f"Collection rate is {value:.1%}, leaving a material gap between invoicing and cash.",
                        "Review ageing, deposit compliance, and the largest unmatched or outstanding bookings.", collection["source"])
        else:
            add_finding("Cash", "positive", 10, "Collections are converting strongly",
                        f"Collection rate is {value:.1%} in the linked booking and payment scope.",
                        "Maintain collection discipline and monitor unmatched payment records.", collection["source"])

    conversion = card("acquisition_quality", "CRM conversion rate")
    if conversion and conversion["value"] is not None:
        value = float(conversion["value"])
        if value < 0.15:
            add_finding("Demand", "high", 85, "Acquisition is not converting into wins",
                        f"Only {value:.1%} of tracked CRM leads on shared channels reach a recognized won stage.",
                        "Inspect source-level qualification, response time, loss reasons, and sales ownership before adding spend.", conversion["source"])
        elif value < 0.3:
            add_finding("Demand", "medium", 55, "Lead conversion is a growth constraint",
                        f"CRM conversion on shared channels is {value:.1%}.",
                        "Compare the lowest-converting channels with lead quality and salesperson follow-up.", conversion["source"])
        else:
            add_finding("Demand", "positive", 10, "Tracked lead conversion is healthy",
                        f"CRM conversion on shared channels is {value:.1%}.",
                        "Protect the best-converting channel mix and verify period alignment before scaling.", conversion["source"])

    observed_profit = card("acquisition_to_realized_revenue", "Observed profit after spend")
    if observed_profit and observed_profit["value"] is not None and float(observed_profit["value"]) < 0:
        add_finding("Demand", "high", 90, "Shared-channel acquisition is not covering contribution",
                    f"Observed Travel profit less Marketing spend is {float(observed_profit['value']):,.0f} across shared channels.",
                    "Reallocate spend using Travel contribution and verify attribution periods before scaling channels.", observed_profit["source"])

    profit_consumed = card("profit_after_service_recovery", "Profit consumed")
    if profit_consumed and profit_consumed["value"] is not None:
        value = float(profit_consumed["value"])
        if value > 0.3:
            add_finding("Margin", "high", 90, "Service recovery is consuming package contribution",
                        f"Refunds and compensation consume {value:.1%} of matched booking net profit.",
                        "Prioritize root causes and suppliers behind repeat tickets, refunds, and compensation.", profit_consumed["source"])
        elif value > 0.15:
            add_finding("Margin", "medium", 60, "Service leakage is material",
                        f"Service recovery consumes {value:.1%} of matched booking profit.",
                        "Review high-cost complaints and packages before the leakage becomes structural.", profit_consumed["source"])

    travel_margin = card("price_realization_and_contribution", "Travel margin")
    if travel_margin and travel_margin["value"] is not None:
        value = float(travel_margin["value"])
        if value < 0.15:
            add_finding("Margin", "high", 82, "Observed package margin is thin",
                        f"Travel net profit is {value:.1%} of revenue across shared Pricing packages.",
                        "Review selling prices, direct costs, discount authority, and low-margin packages.", travel_margin["source"])
        elif value < 0.25:
            add_finding("Margin", "medium", 52, "Package margin has limited headroom",
                        f"Observed Travel margin is {value:.1%} across shared Pricing packages.",
                        "Focus pricing and cost action on packages with the largest leakage and weakest contribution.", travel_margin["source"])

    realization = card("price_realization_and_contribution", "Price realization")
    if realization and realization["value"] is not None:
        value = float(realization["value"])
        if value < 0.85:
            add_finding("Margin", "high", 80, "Discounting is eroding price realization",
                        f"Unit-weighted selling value captures only {value:.1%} of list value.",
                        "Audit discount drivers, approval thresholds, customer segments, and package-level leakage.", realization["source"])
        elif value < 0.95:
            add_finding("Margin", "medium", 50, "Price realization can be improved",
                        f"Unit-weighted price realization is {value:.1%}.",
                        "Target the packages with the highest leakage while protecting conversion.", realization["source"])

    utilization = card("capacity_adjusted_package_performance", "Capacity utilization")
    expiry = card("capacity_adjusted_package_performance", "Expiry rate")
    if utilization and utilization["value"] is not None:
        value = float(utilization["value"])
        if value < 0.6:
            add_finding("Operations", "high", 84, "Committed capacity is materially underused",
                        f"Only {value:.1%} of shared package capacity is booked.",
                        "Reduce or release weak commitments and redirect demand toward underused profitable packages.", utilization["source"])
        elif value < 0.75:
            add_finding("Operations", "medium", 58, "Capacity utilization is below a comfortable level",
                        f"Shared package utilization is {value:.1%}.",
                        "Review release deadlines, package demand, and commitment terms before expiry.", utilization["source"])
    if expiry and expiry["value"] is not None and float(expiry["value"]) > 0.1:
        add_finding("Operations", "medium", 62, "Capacity expiry is creating avoidable leakage",
                    f"Expired units represent {float(expiry['value']):.1%} of shared capacity.",
                    "Identify suppliers and packages driving expiry and move release decisions earlier.", expiry["source"])

    supplier_risk = card("supplier_and_capacity_risk", "Capacity-weighted risk")
    if supplier_risk and supplier_risk["value"] is not None:
        value = float(supplier_risk["value"])
        if value > 30:
            add_finding("Operations", "high", 83, "Supplier-capacity exposure is elevated",
                        f"The capacity-weighted diagnostic supplier risk score is {value:.1f}/100.",
                        "Review the riskiest suppliers across reliability, unpaid exposure, expiry, and underutilization.", supplier_risk["source"])
        elif value > 15:
            add_finding("Operations", "medium", 54, "Supplier-capacity risk needs monitoring",
                        f"The capacity-weighted diagnostic risk score is {value:.1f}/100.",
                        "Focus contract and capacity reviews on suppliers with multiple risk signals.", supplier_risk["source"])

    at_risk = card("customer_lifetime_economics", "At-risk customers")
    if at_risk and at_risk["value"] is not None and float(at_risk["value"]) > 0:
        add_finding("Demand", "medium", 45, "Profitable customers show recency risk",
                    f"{int(float(at_risk['value']))} matched customers meet the configured at-risk recency threshold.",
                    "Prioritize retention using lifetime profit, recency, and segment rather than broad discounting.", at_risk["source"])

    findings.sort(key=lambda item: (-item["priority_score"], item["title"]))
    adverse = [item for item in findings if item["severity"] in {"high", "medium"}]
    if adverse:
        primary = adverse[0]
        constraint = {
            "primary": primary["pillar"], "title": primary["title"], "rationale": primary["evidence"],
            "classification": "Operational evidence",
            "classification_note": "The uploaded cross-sectional data supports an operational diagnosis. A structural conclusion requires consistent multi-period evidence.",
        }
        summary = f"The strongest current constraint is {primary['pillar'].lower()}: {primary['title'].lower()}."
    elif results:
        constraint = {
            "primary": "No dominant adverse signal", "title": "Available connected indicators are broadly stable",
            "rationale": "No configured high- or medium-severity threshold was triggered in the analyses that could run.",
            "classification": "Insufficient evidence for a structural constraint",
            "classification_note": "Continue monitoring and add the missing datasets before treating this as a clean bill of health.",
        }
        summary = "The available connected analyses do not show one dominant adverse constraint, but coverage gaps remain."
    else:
        constraint = {
            "primary": "Not determined", "title": "No connected analysis could be completed",
            "rationale": "More compatible datasets, mappings, or overlapping keys are required.",
            "classification": "Insufficient evidence", "classification_note": "No structural or operational diagnosis is supported yet.",
        }
        summary = "The data foundation is not yet sufficient for an executive synthesis."

    pillar_names = ("Demand", "Margin", "Cash", "Operations")
    pillars = []
    for name in pillar_names:
        relevant = [item for item in findings if item["pillar"] == name]
        if any(item["severity"] == "high" for item in relevant):
            status = "high"
        elif any(item["severity"] == "medium" for item in relevant):
            status = "medium"
        elif relevant:
            status = "stable"
        else:
            status = "not_available"
        pillars.append({
            "name": name, "status": status, "finding_count": len(relevant),
            "summary": relevant[0]["evidence"] if relevant else "No verified connected signal is available for this pillar.",
        })

    source_analyses = []
    for result in results:
        source_analyses.append({
            "analysis": result["analysis"], "title": result["title"], "summary": result["summary"],
            "confidence": result.get("linkage", {}).get("confidence"),
            "warning_count": len(result.get("warnings", [])),
            "action": action_by_type.get(result["analysis"]),
        })

    gaps = []
    for insight in connected_view.get("insights", []):
        if not insight.get("action"):
            gaps.append({
                "title": insight["title"], "status": insight["status"],
                "required_modes": insight["required_modes"], "required_entity": insight["required_entity"],
            })
    for failure in failures:
        gaps.append({"title": failure["title"], "status": "calculation_failed", "reason": failure["reason"]})

    total_analyses = len(connected_view.get("insights", []))
    return {
        "analysis": "connected_executive_synthesis", "title": "Connected Executive Synthesis",
        "summary": summary,
        "readiness": {
            "completed_analyses": len(results), "total_analyses": total_analyses,
            "coverage_percent": round(100 * len(results) / total_analyses, 1) if total_analyses else 0,
            "datasets": connected_view.get("workspace_count", 0),
            "business_aspects": connected_view.get("mode_count", 0),
            "relationships": connected_view.get("relationship_count", 0),
            "failed_analyses": len(failures),
        },
        "constraint": constraint, "cards": executive_cards, "pillars": pillars,
        "findings": findings, "source_analyses": source_analyses, "gaps": gaps,
        "methodology": {
            "priority": "Findings are ordered by explicit rule severity; no opaque blended health score is calculated.",
            "scope": "Each metric retains the matched scope and definitions of its source analysis; totals from different scopes are not added together.",
            "causality": "Aggregate relationships support diagnostic comparisons, not claims that one record or activity caused another.",
            "classification": "Structural conclusions require repeated multi-period evidence; this synthesis defaults to operational evidence.",
        },
    }


def compare_connected_executive_syntheses(
    baseline: dict[str, Any], comparison: dict[str, Any],
) -> dict[str, Any]:
    """Compare like-for-like synthesis evidence while preserving each source scope."""
    baseline_cards = {
        (item.get("source"), item.get("label")): item for item in baseline.get("cards", [])
        if item.get("value") is not None
    }
    comparison_cards = {
        (item.get("source"), item.get("label")): item for item in comparison.get("cards", [])
        if item.get("value") is not None
    }
    metric_changes = []
    for key in sorted(set(baseline_cards) & set(comparison_cards), key=lambda value: str(value)):
        before = baseline_cards[key]
        after = comparison_cards[key]
        try:
            baseline_value = float(before["value"])
            comparison_value = float(after["value"])
        except (TypeError, ValueError):
            continue
        delta = comparison_value - baseline_value
        metric_changes.append({
            "source": key[0], "label": key[1], "format": after.get("format", before.get("format")),
            "baseline": baseline_value, "comparison": comparison_value, "delta": delta,
            "direction": "up" if delta > 0 else "down" if delta < 0 else "unchanged",
            "scope_note": "Compared only because the metric label and source analysis match.",
        })

    status_rank = {"not_available": 0, "stable": 1, "medium": 2, "high": 3}
    baseline_pillars = {item["name"]: item for item in baseline.get("pillars", [])}
    comparison_pillars = {item["name"]: item for item in comparison.get("pillars", [])}
    pillar_changes = []
    for name in sorted(set(baseline_pillars) | set(comparison_pillars)):
        before = baseline_pillars.get(name, {"status": "not_available"})
        after = comparison_pillars.get(name, {"status": "not_available"})
        before_rank = status_rank.get(before.get("status"), 0)
        after_rank = status_rank.get(after.get("status"), 0)
        change = "worsened" if after_rank > before_rank else "improved" if after_rank < before_rank else "unchanged"
        pillar_changes.append({
            "name": name, "baseline_status": before.get("status"),
            "comparison_status": after.get("status"), "change": change,
        })

    baseline_findings = {item.get("title") for item in baseline.get("findings", [])}
    comparison_findings = {item.get("title") for item in comparison.get("findings", [])}
    baseline_ready = baseline.get("readiness", {})
    comparison_ready = comparison.get("readiness", {})
    baseline_constraint = baseline.get("constraint", {})
    comparison_constraint = comparison.get("constraint", {})
    before_coverage = float(baseline_ready.get("coverage_percent", 0) or 0)
    after_coverage = float(comparison_ready.get("coverage_percent", 0) or 0)
    return {
        "analysis": "connected_executive_comparison",
        "constraint": {
            "baseline": baseline_constraint.get("primary", "Not determined"),
            "comparison": comparison_constraint.get("primary", "Not determined"),
            "changed": baseline_constraint.get("primary") != comparison_constraint.get("primary"),
            "comparison_title": comparison_constraint.get("title"),
        },
        "readiness": {
            "baseline_coverage_percent": before_coverage,
            "comparison_coverage_percent": after_coverage,
            "coverage_delta": after_coverage - before_coverage,
        },
        "metric_changes": metric_changes,
        "pillar_changes": pillar_changes,
        "new_findings": sorted(item for item in comparison_findings - baseline_findings if item),
        "resolved_findings": sorted(item for item in baseline_findings - comparison_findings if item),
        "methodology": "Only metrics with the same label and source analysis are compared; incompatible matched scopes are never blended.",
    }


def build_connected_view(profiles: list[dict[str, Any]]) -> dict[str, Any]:
    relationships = []
    for left, right in combinations(profiles, 2):
        shared_entities = set(left["_values"]) & set(right["_values"])
        for entity in sorted(shared_entities):
            item = relationship(left, right, entity)
            if item:
                relationships.append(item)
    relationships.sort(key=lambda item: (
        not item["safe_for_join"], {"high": 0, "medium": 1, "low": 2}[item["confidence"]],
        -item["matched_distinct_values"], item["label"],
    ))
    public_profiles = [{key: value for key, value in profile.items() if key != "_values"} for profile in profiles]
    return {
        "workspace_count": len(public_profiles),
        "mode_count": len({item["mode"] for item in public_profiles}),
        "relationship_count": len(relationships),
        "verified_join_count": sum(item["safe_for_join"] for item in relationships),
        "workspaces": public_profiles,
        "relationships": relationships,
        "insights": suggested_insights(profiles, relationships),
        "method": {
            "record_links": "Only stable record IDs with at least 50% coverage are approved for row-level linking.",
            "aggregate_links": "Packages, markets, channels, and similar labels are limited to grouped comparisons.",
            "normalization": "Values are matched case-insensitively after surrounding whitespace is removed.",
        },
    }
