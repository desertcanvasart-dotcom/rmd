from pathlib import Path

import pytest

from app.pricing import PricingData, answer_pricing, build_pricing_report, pricing_coverage


PRICING_CSV = """pricing_id,date,product,category,destination,market,channel,customer_segment,booking_status,list_price,quoted_price,selling_price,discount_amount,units,capacity_units,revenue,variable_cost,net_profit,competitor_price,booking_lead_days
P1,2026-01-01,Nile Cruise,Cruise,Nile,UK,Direct,Leisure,Confirmed,500,470,450,50,10,20,4500,3000,1500,460,60
P2,2026-01-05,Desert Safari,Excursion,Cairo,UAE,Agent,Family,Confirmed,200,180,170,30,20,30,3400,2400,1000,185,14
P3,2026-02-01,Nile Cruise,Cruise,Nile,UK,Agent,Leisure,Cancelled,500,450,425,75,5,20,0,0,0,465,45
P4,2026-02-10,Red Sea Diving,Activity,Red Sea,Germany,Direct,Adventure,Confirmed,300,285,270,30,10,15,2700,1800,900,280,21
"""


@pytest.fixture
def pricing_dataset(tmp_path: Path):
    path = tmp_path / "pricing.csv"
    path.write_text(PRICING_CSV)
    dataset = PricingData(str(path), path.name)
    yield dataset
    dataset.close()


def test_pricing_mapping_report_and_coverage(pricing_dataset: PricingData):
    assert pricing_dataset.mapping["pricing_id"] == "pricing_id"
    assert pricing_dataset.status_values() == ["Cancelled", "Confirmed"]
    report = build_pricing_report(pricing_dataset)
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert report["analysis_mode"] == "pricing"
    assert cards["records"] == 4
    assert cards["products"] == 3
    assert cards["units"] == 45
    assert cards["revenue"] == 10600
    assert cards["average_selling_price"] == pytest.approx(12725 / 45)
    assert cards["pricing_leakage"] == 1775
    assert cards["discount_rate"] == pytest.approx(100 * 1775 / 14500)
    assert cards["price_realization"] == pytest.approx(100 * 12725 / 14500)
    assert cards["margin_contribution"] == 3400
    assert cards["profit_margin"] == pytest.approx(100 * 3400 / 10600)
    assert cards["yield_per_capacity"] == pytest.approx(10600 / 85)
    assert cards["cancellation_rate"] == 25
    assert report["trend"]["result"]["rows"] == [
        ["2026-01", 9000, 7900, 7900], ["2026-02", 5500, 4825, 2700]
    ]
    coverage = pricing_coverage(pricing_dataset)
    assert coverage["mode"] == "pricing"
    assert coverage["ready"] == coverage["total"]


def test_pricing_verified_question_families(pricing_dataset: PricingData):
    leakage = answer_pricing(pricing_dataset, "What is pricing leakage by channel?")
    assert leakage.interpretation["metric"] == "pricing_leakage"
    assert leakage.result.rows[0] == ["Agent", 975]

    yield_answer = answer_pricing(pricing_dataset, "What is capacity yield by product?")
    assert yield_answer.interpretation["metric"] == "yield_per_capacity"
    assert yield_answer.result.rows[0] == ["Red Sea Diving", 180]

    underpriced = answer_pricing(pricing_dataset, "Which product is most underpriced versus competitors?")
    assert underpriced.interpretation["metric"] == "competitor_gap"
    assert underpriced.result.rows[0][0] == "Desert Safari"

    margin = answer_pricing(pricing_dataset, "What is profit margin by product?")
    assert margin.interpretation["metric"] == "profit_margin"

    unsupported = answer_pricing(pricing_dataset, "Forecast prices for next summer")
    assert unsupported.interpretation["supported"] is False


def test_pricing_rejects_invalid_or_duplicate_mapping(pricing_dataset: PricingData):
    with pytest.raises(ValueError, match="Unknown pricing fields"):
        pricing_dataset.set_mapping({"mystery": "pricing_id"})
    with pytest.raises(ValueError, match="only be mapped once"):
        pricing_dataset.set_mapping({"pricing_id": "pricing_id", "product": "pricing_id"})
