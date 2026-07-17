from pathlib import Path

import pytest

from app.budget import BudgetData, answer_budget, build_budget_report, budget_coverage


BUDGET_CSV = """budget_id,period,line_item,account_type,department,cost_center,project,owner,market,destination,actual_amount,budget_amount,forecast_amount,committed_amount,prior_year_amount
B1,2026-01-01,Package revenue,Revenue,Sales,CC1,Growth,Omar,UK,Nile,120,100,115,0,90
B2,2026-01-01,Digital marketing,Cost,Marketing,CC2,Growth,Mona,UK,Cairo,50,40,45,5,35
B3,2026-02-01,Package revenue,Revenue,Sales,CC1,Growth,Omar,UAE,Red Sea,80,100,90,0,85
B4,2026-02-01,Payroll,Cost,Operations,CC3,Core,Yasmin,UAE,Cairo,70,65,68,10,60
"""


@pytest.fixture
def budget_dataset(tmp_path: Path):
    path = tmp_path / "budget.csv"
    path.write_text(BUDGET_CSV)
    dataset = BudgetData(str(path), path.name)
    yield dataset
    dataset.close()


def test_budget_mapping_report_and_coverage(budget_dataset: BudgetData):
    assert budget_dataset.mapping["budget_id"] == "budget_id"
    assert budget_dataset.status_values() == ["Cost", "Revenue"]
    report = build_budget_report(budget_dataset)
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert report["analysis_mode"] == "budget"
    assert cards["records"] == 4
    assert cards["line_items"] == 3
    assert cards["actual"] == 320
    assert cards["budget"] == 305
    assert cards["variance"] == 15
    assert cards["variance_rate"] == pytest.approx(100 * 15 / 305)
    assert cards["utilization"] == pytest.approx(100 * 320 / 305)
    assert cards["adverse"] == 35
    assert cards["forecast_gap"] == 2
    assert cards["commitments"] == 15
    assert cards["budget_pressure"] == 30
    assert cards["prior_growth"] == pytest.approx(100 * 50 / 270)
    assert report["trend"]["result"]["rows"] == [
        ["2026-01", 170, 140, 160], ["2026-02", 150, 165, 158]
    ]
    coverage = budget_coverage(budget_dataset)
    assert coverage["mode"] == "budget"
    assert coverage["ready"] == coverage["total"]


def test_budget_verified_question_families(budget_dataset: BudgetData):
    adverse = answer_budget(budget_dataset, "What is adverse variance by department?")
    assert adverse.interpretation["metric"] == "adverse"
    assert adverse.result.rows[0] == ["Sales", 20]

    variance = answer_budget(budget_dataset, "What is actual versus budget by line item?")
    assert variance.interpretation["metric"] == "variance"

    utilization = answer_budget(budget_dataset, "What is budget utilization by department?")
    assert utilization.interpretation["metric"] == "utilization"

    commitments = answer_budget(budget_dataset, "What are commitments by cost center?")
    assert commitments.interpretation["metric"] == "commitments"

    unsupported = answer_budget(budget_dataset, "Create next year's budget forecast")
    assert unsupported.interpretation["supported"] is False


def test_budget_rejects_invalid_or_duplicate_mapping(budget_dataset: BudgetData):
    with pytest.raises(ValueError, match="Unknown budget fields"):
        budget_dataset.set_mapping({"mystery": "budget_id"})
    with pytest.raises(ValueError, match="only be mapped once"):
        budget_dataset.set_mapping({"budget_id": "budget_id", "line_item": "budget_id"})
