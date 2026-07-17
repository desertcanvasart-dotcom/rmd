from pathlib import Path

import pytest

from app.reputation import ReputationData, answer_reputation, build_reputation_report, reputation_coverage


REPUTATION_CSV = """review_id,review_date,source,customer_segment,market,destination,package,salesperson,topic,status,sentiment,rating,nps_score,response_time_hours,resolved,refund_amount,repeat_customer
R1,2026-01-05,Google,Couple,UK,Cairo,Cairo City Break,Yasmin,Guide,Responded,Positive,5,10,2,Yes,0,Yes
R2,2026-01-12,Tripadvisor,Family,UAE,Hurghada,Red Sea Escape,Omar,Hotel,Pending,Negative,2,4,,No,100,No
R3,2026-02-03,Google,Couple,UK,Aswan,Nile Cruise,Yasmin,Transport,Responded,Positive,4,9,5,Yes,0,Yes
R4,2026-02-18,Direct survey,Solo,Germany,Cairo,Cairo City Break,Mona,Value,Responded,Neutral,3,7,12,Yes,0,No
"""


@pytest.fixture
def reputation_dataset(tmp_path: Path):
    path = tmp_path / "reviews.csv"
    path.write_text(REPUTATION_CSV)
    dataset = ReputationData(str(path), "reviews.csv")
    yield dataset
    dataset.close()


def test_reputation_mapping_report_and_coverage(reputation_dataset: ReputationData):
    assert reputation_dataset.mapping["review_id"] == "review_id"
    assert reputation_dataset.status_values() == ["Pending", "Responded"]
    report = build_reputation_report(reputation_dataset)
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert report["analysis_mode"] == "reputation"
    assert cards["reviews"] == 4
    assert cards["average_rating"] == 3.5
    assert cards["nps"] == 25
    assert cards["positive_rate"] == 50
    assert cards["negative_rate"] == 25
    assert cards["response_rate"] == 75
    assert cards["resolution_rate"] == 75
    assert cards["refunds"] == 100
    assert cards["repeat_share"] == 50
    assert report["trend"]["result"]["rows"][0][0] == "2026-01"
    coverage = reputation_coverage(reputation_dataset)
    assert coverage["mode"] == "reputation"
    assert coverage["ready"] == coverage["total"]


def test_reputation_verified_question_families(reputation_dataset: ReputationData):
    rating = answer_reputation(reputation_dataset, "What is average rating by package?")
    assert rating.interpretation["metric"] == "average_rating"
    assert rating.result.columns == ["Package", "Average rating"]
    nps = answer_reputation(reputation_dataset, "What is NPS by customer segment?")
    assert nps.interpretation["metric"] == "nps"
    negative = answer_reputation(reputation_dataset, "How many negative reviews by topic?")
    assert negative.interpretation["metric"] == "negative_reviews"
    response = answer_reputation(reputation_dataset, "What is response time by source?")
    assert response.interpretation["metric"] == "response_time"
    unsupported = answer_reputation(reputation_dataset, "Write replies to every review")
    assert unsupported.result is None
    assert unsupported.interpretation["supported"] is False


def test_reputation_rejects_invalid_or_duplicate_mapping(reputation_dataset: ReputationData):
    with pytest.raises(ValueError, match="Unknown reputation fields"):
        reputation_dataset.set_mapping({"mystery": "review_id"})
    with pytest.raises(ValueError, match="only be mapped once"):
        reputation_dataset.set_mapping({"review_id": "review_id", "source": "review_id"})
