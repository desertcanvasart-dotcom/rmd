from pathlib import Path

import pytest

from app.workforce import WorkforceData, answer_workforce, build_workforce_report, workforce_coverage


WORKFORCE_CSV = """employee_id,hire_date,employment_status,department,role,location,manager,employment_type,termination_date,salary_cost,fte,hours_worked,overtime_hours,scheduled_work_days,absence_days,leave_days,training_hours,performance_score,engagement_score,revenue_supported
E1,2026-01-01,Active,Sales,Consultant,Cairo,M1,Full-time,,100,1,100,10,20,1,2,5,5,90,500
E2,2026-01-02,Resigned,Sales,Consultant,Cairo,M1,Full-time,2026-03-01,200,1,100,20,20,2,3,10,3,60,400
E3,2026-02-01,Active,Operations,Coordinator,Alexandria,M2,Part-time,,150,0.5,50,5,10,1,1,15,4,80,300
E4,2026-02-02,Terminated,Operations,Coordinator,Alexandria,M2,Full-time,2026-04-01,50,1,100,0,20,6,2,0,2,40,100
"""


@pytest.fixture
def workforce_dataset(tmp_path: Path):
    path = tmp_path / "workforce.csv"
    path.write_text(WORKFORCE_CSV)
    dataset = WorkforceData(str(path), path.name)
    yield dataset
    dataset.close()


def test_workforce_mapping_report_and_coverage(workforce_dataset: WorkforceData):
    assert workforce_dataset.mapping["employee_id"] == "employee_id"
    assert workforce_dataset.business_rules == {
        "active_statuses": ["Active"], "terminated_statuses": ["Resigned", "Terminated"]
    }

    report = build_workforce_report(workforce_dataset)
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert report["analysis_mode"] == "workforce"
    assert cards["records"] == 4
    assert cards["employees"] == 4
    assert cards["active_headcount"] == 2
    assert cards["terminations"] == 2
    assert cards["turnover_rate"] == 50
    assert cards["salary_cost"] == 500
    assert cards["fte"] == 3.5
    assert cards["absence_rate"] == pytest.approx(100 * 10 / 70)
    assert cards["overtime_rate"] == 10
    assert cards["performance"] == 3.5
    assert cards["engagement"] == 67.5
    assert cards["training"] == 7.5
    assert report["trend"]["result"]["rows"] == [["2026-01", 2], ["2026-02", 2]]

    coverage = workforce_coverage(workforce_dataset)
    assert coverage["mode"] == "workforce"
    assert coverage["ready"] == coverage["total"]


def test_workforce_verified_question_families(workforce_dataset: WorkforceData):
    headcount = answer_workforce(workforce_dataset, "What is active headcount by department?")
    assert headcount.interpretation["metric"] == "active_headcount"
    assert {tuple(row) for row in headcount.result.rows} == {("Sales", 1), ("Operations", 1)}

    turnover = answer_workforce(workforce_dataset, "What is attrition rate by department?")
    assert turnover.interpretation["metric"] == "turnover_rate"
    assert {tuple(row) for row in turnover.result.rows} == {("Sales", 50.0), ("Operations", 50.0)}

    payroll = answer_workforce(workforce_dataset, "What is payroll cost by department?")
    assert payroll.result.rows == [["Sales", 300], ["Operations", 200]]

    absence = answer_workforce(workforce_dataset, "What is absence rate by department?")
    assert absence.result.rows[0] == ["Operations", pytest.approx(100 * 7 / 30)]

    productivity = answer_workforce(workforce_dataset, "What is revenue per employee by department?")
    assert productivity.interpretation["metric"] == "revenue_per_employee"

    unsupported = answer_workforce(workforce_dataset, "Recommend who should be promoted")
    assert unsupported.interpretation["supported"] is False


def test_workforce_rejects_invalid_or_duplicate_mapping(workforce_dataset: WorkforceData):
    with pytest.raises(ValueError, match="Unknown workforce fields"):
        workforce_dataset.set_mapping({"mystery": "employee_id"})
    with pytest.raises(ValueError, match="only be mapped once"):
        workforce_dataset.set_mapping({"employee_id": "employee_id", "department": "employee_id"})
