from pathlib import Path

import pytest

from app.loyalty import LoyaltyData, answer_loyalty, build_loyalty_report, loyalty_coverage


LOYALTY_CSV = """customer_id,first_booking_date,last_booking_date,status,segment,market,loyalty_tier,acquisition_source,preferred_destination,account_manager,bookings_count,completed_bookings,cancelled_bookings,revenue,net_profit,pax,points_earned,points_redeemed,days_since_last_booking
C001,2024-01-05,2026-03-01,Active,Couple,UK,Gold,Referral,Egypt,Yasmin,3,3,0,3000,900,6,1000,500,30
C002,2025-05-10,2025-09-12,At risk,Family,UAE,Silver,Google Ads,Turkey,Omar,1,1,0,1000,200,4,500,0,200
C003,2025-02-15,2025-12-01,Active,Corporate,Germany,Gold,Travel Fair,Egypt,Mona,2,1,1,1800,400,5,800,400,90
C004,2023-06-20,2025-07-18,Dormant,Solo,France,Platinum,Referral,Greece,Nour,4,3,1,4000,1000,7,1500,750,250
"""


@pytest.fixture
def loyalty_dataset(tmp_path: Path):
    path = tmp_path / "loyalty.csv"
    path.write_text(LOYALTY_CSV)
    dataset = LoyaltyData(str(path), "loyalty.csv")
    yield dataset
    dataset.close()


def test_loyalty_mapping_report_and_coverage(loyalty_dataset: LoyaltyData):
    assert loyalty_dataset.mapping["customer_id"] == "customer_id"
    assert loyalty_dataset.status_values() == ["Active", "At risk", "Dormant"]
    report = build_loyalty_report(loyalty_dataset)
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert report["analysis_mode"] == "loyalty"
    assert cards["customers"] == 4
    assert cards["repeat_rate"] == 75
    assert cards["active_rate"] == 50
    assert cards["at_risk"] == 2
    assert cards["average_bookings"] == 2.5
    assert cards["revenue_per_customer"] == 2450
    assert cards["profit_per_customer"] == 625
    assert cards["profit_margin"] == pytest.approx(100 * 2500 / 9800)
    assert cards["cancellation_rate"] == 20
    assert cards["redemption_rate"] == pytest.approx(100 * 1650 / 3800)
    assert cards["at_risk_revenue"] == 5000
    assert report["trend"] is not None
    coverage = loyalty_coverage(loyalty_dataset)
    assert coverage["mode"] == "loyalty"
    assert coverage["ready"] == coverage["total"]


def test_loyalty_verified_question_families(loyalty_dataset: LoyaltyData):
    repeat = answer_loyalty(loyalty_dataset, "What is repeat-customer rate by segment?")
    assert repeat.interpretation["metric"] == "repeat_rate"
    value = answer_loyalty(loyalty_dataset, "What is revenue per customer by loyalty tier?")
    assert value.interpretation["metric"] == "revenue_per_customer"
    risk = answer_loyalty(loyalty_dataset, "How many at-risk customers by market?")
    assert risk.interpretation["metric"] == "at_risk"
    redemption = answer_loyalty(loyalty_dataset, "What is the points redemption rate?")
    assert redemption.interpretation["metric"] == "redemption_rate"
    unsupported = answer_loyalty(loyalty_dataset, "Predict which customer will book tomorrow")
    assert unsupported.result is None
    assert unsupported.interpretation["supported"] is False


def test_loyalty_rejects_invalid_or_duplicate_mapping(loyalty_dataset: LoyaltyData):
    with pytest.raises(ValueError, match="Unknown loyalty fields"):
        loyalty_dataset.set_mapping({"mystery": "customer_id"})
    with pytest.raises(ValueError, match="only be mapped once"):
        loyalty_dataset.set_mapping({"customer_id": "customer_id", "segment": "customer_id"})
