from pathlib import Path

import pytest

from app.marketing import MarketingData, answer_marketing, build_marketing_report, marketing_coverage


MARKETING_CSV = """campaign,date,channel,platform,market,destination,spend,impressions,clicks,leads,bookings,revenue,new_customers
A,2026-01-01,Paid Search,Google Ads,UK,Nile,100,1000,100,10,2,500,2
B,2026-01-01,Paid Social,Meta Ads,DE,Red Sea,200,2000,100,20,4,600,3
A,2026-02-01,Paid Search,Google Ads,UK,Nile,100,1000,50,10,1,300,1
"""


@pytest.fixture
def marketing_dataset(tmp_path: Path):
    path = tmp_path / "campaigns.csv"
    path.write_text(MARKETING_CSV)
    dataset = MarketingData(str(path), path.name)
    yield dataset
    dataset.close()


def test_marketing_mapping_report_and_coverage(marketing_dataset: MarketingData):
    assert marketing_dataset.mapping["campaign"] == "campaign"
    assert marketing_dataset.mapping["date"] == "date"
    assert marketing_dataset.mapping["channel"] == "channel"

    report = build_marketing_report(marketing_dataset)
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert report["analysis_mode"] == "marketing"
    assert cards["spend"] == 400
    assert cards["revenue"] == 1400
    assert cards["leads"] == 40
    assert cards["bookings"] == 7
    assert cards["roas"] == 350
    assert cards["cost_per_lead"] == 10
    assert cards["cost_per_booking"] == pytest.approx(400 / 7)
    assert cards["lead_conversion"] == 17.5
    assert cards["ctr"] == 6.25
    assert report["trend"]["result"]["rows"] == [["2026-01", 300, 1100], ["2026-02", 100, 300]]

    coverage = marketing_coverage(marketing_dataset)
    assert coverage["mode"] == "marketing"
    assert coverage["ready"] == coverage["total"]


def test_marketing_verified_question_families(marketing_dataset: MarketingData):
    roas = answer_marketing(marketing_dataset, "What is ROAS by channel?")
    assert roas.interpretation == {"dimension": "channel", "metric": "roas", "aggregation": "ratio", "format": "percent"}
    assert roas.result.rows == [["Paid Search", 400.0], ["Paid Social", 300.0]]

    cpl = answer_marketing(marketing_dataset, "What is cost per lead by campaign?")
    assert cpl.result.rows == [["A", 10.0], ["B", 10.0]]

    revenue = answer_marketing(marketing_dataset, "Which campaign generated the most revenue?")
    assert revenue.interpretation["metric"] == "revenue"
    assert revenue.result.rows == [["A", 800], ["B", 600]]

    conversion = answer_marketing(marketing_dataset, "What is the lead-to-booking conversion rate?")
    assert conversion.result.rows == [[17.5]]

    unsupported = answer_marketing(marketing_dataset, "Predict next year's advertising budget")
    assert unsupported.interpretation["supported"] is False


def test_marketing_rejects_invalid_or_duplicate_mapping(marketing_dataset: MarketingData):
    with pytest.raises(ValueError, match="Unknown marketing fields"):
        marketing_dataset.set_mapping({"mystery": "campaign"})
    with pytest.raises(ValueError, match="only be mapped once"):
        marketing_dataset.set_mapping({"campaign": "campaign", "channel": "campaign"})
