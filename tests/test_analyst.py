from pathlib import Path

import pandas as pd
import pytest

from app.analyst import answer
from app.engine import Dataset, quote_identifier
from app.report import build_health_report


@pytest.fixture()
def dataset(tmp_path: Path):
    path = tmp_path / "bookings.csv"
    pd.DataFrame([
        {"package":"Nile Cruise","market":"UK","salesperson":"Mona","lead_source":"Google Ads","status":"Confirmed","revenue_usd":1000,"supplier_cost_usd":600,"net_profit_usd":400,"pax":2},
        {"package":"Nile Cruise","market":"US","salesperson":"Omar","lead_source":"Referral","status":"Cancelled","revenue_usd":800,"supplier_cost_usd":500,"net_profit_usd":300,"pax":2},
        {"package":"Desert Safari","market":"UK","salesperson":"Mona","lead_source":"Google Ads","status":"Confirmed","revenue_usd":500,"supplier_cost_usd":350,"net_profit_usd":150,"pax":1},
    ]).to_csv(path, index=False)
    value = Dataset(str(path), "bookings.csv")
    yield value
    value.close()


def test_highest_profit_returns_one_direct_answer(dataset):
    response = answer(dataset, "Which package produced the highest net profit?")
    assert response.result.rows == [["Nile Cruise", 700]]
    assert "Nile Cruise" in response.summary
    assert response.interpretation == {"dimension": "package", "metric": "net_profit", "aggregation": "sum"}


def test_spaced_alias_matches_underscored_column(dataset):
    response = answer(dataset, "Bookings by lead source")
    assert response.result.rows[0] == ["Google Ads", 2]
    assert response.interpretation["dimension"] == "lead_source"


def test_cancellation_rate(dataset):
    response = answer(dataset, "What is the cancellation rate?")
    assert response.result.rows[0][0] == pytest.approx(100 / 3)
    assert "33.3%" in response.summary


def test_unsupported_question_does_not_run_a_substitute_query(dataset):
    response = answer(dataset, "Why did sales decline?")
    assert response.result is None
    assert response.clarification


def test_channel_focus_question_uses_profit_and_states_criterion(dataset):
    response = answer(dataset, "Which channel should I focus on?")
    assert response.result.rows[0] == ["Google Ads", 550]
    assert "Google Ads" in response.summary
    assert "based on profit" in response.summary
    assert response.interpretation["decision"] == "highest_profit"


def test_best_salesperson_defaults_transparently_to_total_profit(dataset):
    response = answer(dataset, "Which salesperson was the best?")
    assert response.result.rows == [["Mona", 550]]
    assert "best-performing salesperson" in response.summary
    assert "interpreted as highest profit" in response.summary
    assert response.interpretation == {
        "dimension": "salesperson", "metric": "net_profit",
        "aggregation": "sum", "decision": "highest_profit",
    }


def test_profit_per_customer_by_package_uses_profit_divided_by_pax(dataset):
    response = answer(dataset, "What is profit per customer per package type?")
    assert response.result.rows[0] == ["Nile Cruise", 175]
    assert response.result.rows[1] == ["Desert Safari", 150]
    assert "total net profit divided by total passengers" in response.summary
    assert response.interpretation["calculation"] == "sum(net_profit) / sum(pax)"


def test_stop_selling_question_returns_lowest_not_highest_profit_package(dataset):
    response = answer(dataset, "Which package should I stop selling?")
    assert response.result.rows == [["Desert Safari", 150, 150]]
    assert "Review Desert Safari first" in response.summary
    assert "before discontinuing it" in response.summary
    assert response.interpretation["decision"] == "lowest_profit_review_candidate"


def test_management_scope_is_applied_to_commercial_questions_not_cancellation_rate(dataset):
    rules = dict(dataset.business_rules)
    rules["reporting_scope"] = "exclude_cancelled"
    dataset.set_business_rules(rules)
    profit = answer(dataset, "Which package produced the highest net profit?")
    assert profit.result.rows == [["Nile Cruise", 400]]
    assert profit.interpretation["reporting_scope"] == "exclude_cancelled"
    assert "cancelled bookings excluded" in profit.summary
    cancellation = answer(dataset, "What is the cancellation rate?")
    assert cancellation.result.rows[0][0] == pytest.approx(100 / 3)


def test_profit_definition_can_recalculate_from_revenue_and_supplier_cost(tmp_path: Path):
    path = tmp_path / "profit-definition.csv"
    pd.DataFrame([
        {"package": "Nile", "revenue": 100, "supplier_cost": 60, "net_profit": 999},
        {"package": "Desert", "revenue": 80, "supplier_cost": 70, "net_profit": 999},
    ]).to_csv(path, index=False)
    recalculated = Dataset(str(path), path.name)
    try:
        rules = dict(recalculated.business_rules)
        rules["profit_definition"] = "revenue_minus_supplier_cost"
        recalculated.set_business_rules(rules)
        response = answer(recalculated, "Net profit by package")
        assert response.result.rows == [["Nile", 40], ["Desert", 10]]
        assert response.interpretation["profit_definition"] == "revenue_minus_supplier_cost"
        assert "revenue minus supplier cost" in response.summary
        report = build_health_report(recalculated)
        cards = {card["key"]: card["value"] for card in report["cards"]}
        assert cards["net_profit"] == 50
        assert cards["profit_margin"] == pytest.approx(50 / 180 * 100)
    finally:
        recalculated.close()


def test_conversion_can_use_unique_leads_as_denominator(tmp_path: Path):
    path = tmp_path / "conversion.csv"
    pd.DataFrame([
        {"lead_id": "L-1", "package": "Nile", "status": "Confirmed", "revenue": 100, "net_profit": 40},
        {"lead_id": "L-1", "package": "Nile", "status": "Deposit Pending", "revenue": 0, "net_profit": 0},
        {"lead_id": "L-2", "package": "Desert", "status": "Cancelled", "revenue": 0, "net_profit": 0},
    ]).to_csv(path, index=False)
    conversion = Dataset(str(path), path.name)
    try:
        rules = dict(conversion.business_rules)
        rules["conversion_definition"] = "confirmed_bookings_over_unique_leads"
        conversion.set_business_rules(rules)
        response = answer(conversion, "What is the lead conversion rate?")
        assert response.result.rows[0][0] == 50
        assert "divided by unique leads" in response.summary
        cards = {card["key"]: card["value"] for card in build_health_report(conversion)["cards"]}
        assert cards["confirmed_booking_rate"] == pytest.approx(100 / 3)
        assert cards["conversion_rate"] == 50
    finally:
        conversion.close()


def test_customer_concentration_and_revenue_mix_are_verified(tmp_path: Path):
    path = tmp_path / "durability.csv"
    pd.DataFrame([
        {"package": "Nile", "customer_id": "Acme", "revenue_type": "Recurring", "revenue": 600, "net_profit": 200},
        {"package": "Nile", "customer_id": "Acme", "revenue_type": "One-time", "revenue": 200, "net_profit": 60},
        {"package": "Desert", "customer_id": "Beta", "revenue_type": "Recurring", "revenue": 200, "net_profit": 80},
    ]).to_csv(path, index=False)
    durability = Dataset(str(path), path.name)
    try:
        concentration = answer(durability, "How concentrated is revenue among customers?")
        assert concentration.result.rows[0] == ["Acme", 800, 80]
        assert concentration.interpretation["risk"] == "high"
        recurring = answer(durability, "What is recurring versus one-time revenue?")
        assert recurring.interpretation["metric"] == "revenue_type_mix"
        assert "80.0%" in recurring.summary
    finally:
        durability.close()


def test_growth_is_decomposed_into_price_volume_and_new_customers(tmp_path: Path):
    path = tmp_path / "growth.csv"
    pd.DataFrame([
        {"package": "Nile", "customer": "Acme", "booking_date": "2024-06-01", "quantity": 10, "revenue": 1000, "net_profit": 300},
        {"package": "Nile", "customer": "Acme", "booking_date": "2025-04-01", "quantity": 12, "revenue": 1440, "net_profit": 400},
        {"package": "Desert", "customer": "Beta", "booking_date": "2025-07-01", "quantity": 3, "revenue": 360, "net_profit": 100},
    ]).to_csv(path, index=False)
    growth = Dataset(str(path), path.name)
    try:
        assert growth.mapping["revenue"] == "revenue"
        assert "revenue_type" not in growth.mapping
        response = answer(growth, "Was growth driven by price, volume, or new customers?")
        assert response.interpretation["dominant_driver"] == "volume"
        assert response.result.rows == [
            ["Revenue change", 800], ["Volume effect", 500],
            ["Price effect", 300], ["New-customer revenue (overlapping lens)", 360],
        ]
    finally:
        growth.close()


def test_material_booking_threshold_flags_one_off_revenue(tmp_path: Path):
    path = tmp_path / "one-offs.csv"
    pd.DataFrame([
        {"booking_id": "B-001", "package": "Nile", "revenue": 700, "net_profit": 200},
        {"booking_id": "B-002", "package": "Desert", "revenue": 200, "net_profit": 60},
        {"booking_id": "B-003", "package": "Coast", "revenue": 100, "net_profit": 30},
    ]).to_csv(path, index=False)
    one_offs = Dataset(str(path), path.name)
    try:
        one_offs.set_business_rules({
            "confirmed_statuses": [], "cancelled_statuses": [], "deposit_pending_statuses": [],
            "materiality_threshold_percent": 25,
        })
        response = answer(one_offs, "Are there unusual large bookings or one-offs?")
        assert response.result.rows[0] == ["B-001", 700, 70]
        assert response.interpretation["material_bookings"] == 1
        assert "25.0% materiality threshold" in response.summary
    finally:
        one_offs.close()


def test_monthly_threshold_flags_trend_breaks(tmp_path: Path):
    path = tmp_path / "monthly.csv"
    pd.DataFrame([
        {"package": "Nile", "booking_date": "2025-01-01", "revenue": 100, "net_profit": 20},
        {"package": "Nile", "booking_date": "2025-02-01", "revenue": 110, "net_profit": 22},
        {"package": "Nile", "booking_date": "2025-03-01", "revenue": 220, "net_profit": 25},
    ]).to_csv(path, index=False)
    monthly = Dataset(str(path), path.name)
    try:
        monthly.set_business_rules({
            "confirmed_statuses": [], "cancelled_statuses": [], "deposit_pending_statuses": [],
            "materiality_threshold_percent": 20, "monthly_change_threshold_percent": 40,
        })
        response = answer(monthly, "Are there unusual monthly movements or trend breaks?")
        assert response.interpretation["unusual_movements"] == 1
        assert response.result.rows[2] == ["2025-03", "Revenue", 220, 110, 100]
        assert "largest is Revenue in 2025-03" in response.summary
    finally:
        monthly.close()


def test_identifier_quoting():
    assert quote_identifier('profit"usd') == '"profit""usd"'


def test_mapping_rejects_unknown_semantic_field(dataset):
    with pytest.raises(ValueError, match="Unknown travel fields"):
        dataset.set_mapping({"secret_metric": "net_profit_usd"})


def test_mapping_rejects_duplicate_source_columns(dataset):
    with pytest.raises(ValueError, match="only be mapped once"):
        dataset.set_mapping({"revenue": "revenue_usd", "net_profit": "revenue_usd"})
