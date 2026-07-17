from pathlib import Path

import pytest

from app.crm import CRMData, answer_crm, build_crm_report, crm_coverage


CRM_CSV = """lead_id,created_date,stage,lead_source,salesperson,destination,quote_value,expected_value,won_value,close_date,lost_reason
L-1,2026-01-01,Won,Referral,A,Nile,1000,1000,1000,2026-01-10,
L-2,2026-01-02,Lost,Google Ads,B,Red Sea,500,0,0,2026-01-15,Price
L-3,2026-01-03,Qualified,Google Ads,A,Cairo,800,480,0,,
"""


@pytest.fixture
def crm_dataset(tmp_path: Path):
    path = tmp_path / "leads.csv"
    path.write_text(CRM_CSV)
    dataset = CRMData(str(path), path.name)
    yield dataset
    dataset.close()


def test_crm_mapping_report_and_coverage(crm_dataset: CRMData):
    assert crm_dataset.mapping["lead_id"] == "lead_id"
    assert crm_dataset.mapping["stage"] == "stage"
    assert crm_dataset.business_rules == {"won_stages": ["Won"], "lost_stages": ["Lost"]}

    report = build_crm_report(crm_dataset)
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert report["analysis_mode"] == "crm"
    assert cards["leads"] == 3
    assert cards["won_leads"] == 1
    assert cards["conversion_rate"] == pytest.approx(100 / 3)
    assert cards["pipeline_value"] == 480
    assert cards["won_value"] == 1000
    assert cards["sales_cycle"] == 9
    assert report["trend"]["result"]["rows"] == [["2026-01", 3, 1]]

    coverage = crm_coverage(crm_dataset)
    assert coverage["mode"] == "crm"
    assert coverage["ready"] == coverage["total"]


def test_crm_verified_question_families(crm_dataset: CRMData):
    conversion = answer_crm(crm_dataset, "What is conversion rate by lead source?")
    assert conversion.interpretation["metric"] == "conversion_rate"
    assert conversion.result.rows == [["Referral", 100.0], ["Google Ads", 0.0]]

    pipeline = answer_crm(crm_dataset, "What is the pipeline value by stage?")
    assert pipeline.interpretation["metric"] == "open_pipeline_value"
    assert pipeline.result.rows == [["Qualified", 480]]

    losses = answer_crm(crm_dataset, "Why are leads lost?")
    assert losses.result.rows == [["Price", 1]]

    cycle = answer_crm(crm_dataset, "What is the average sales cycle?")
    assert cycle.result.rows == [[9.0]]

    unsupported = answer_crm(crm_dataset, "Predict next year's sales")
    assert unsupported.interpretation["supported"] is False


def test_crm_rejects_invalid_or_duplicate_mapping(crm_dataset: CRMData):
    with pytest.raises(ValueError, match="Unknown CRM fields"):
        crm_dataset.set_mapping({"mystery": "lead_id"})
    with pytest.raises(ValueError, match="only be mapped once"):
        crm_dataset.set_mapping({"lead_id": "lead_id", "stage": "lead_id"})
