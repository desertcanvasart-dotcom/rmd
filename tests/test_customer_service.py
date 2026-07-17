from pathlib import Path

import pytest

from app.customer_service import ServiceData, answer_service, build_service_report, service_coverage


SERVICE_CSV = """ticket_id,opened_date,status,closed_date,issue_category,channel,priority,agent,destination,resolution_hours,first_response_hours,satisfaction_score,refund_amount,compensation_amount,reopened_count
T1,2026-01-01,Resolved,2026-01-01,Booking change,Email,Low,A,Nile,10,1,5,0,0,0
T2,2026-01-02,Closed,2026-01-03,Refund request,Phone,High,B,Red Sea,20,2,3,100,10,1
T3,2026-01-03,Open,,Payment,Email,High,A,Cairo,,3,,0,0,0
T4,2026-02-01,Pending,,Supplier failure,Phone,Urgent,B,Nile,,4,,0,20,2
"""


@pytest.fixture
def service_dataset(tmp_path: Path):
    path = tmp_path / "tickets.csv"
    path.write_text(SERVICE_CSV)
    dataset = ServiceData(str(path), path.name)
    yield dataset
    dataset.close()


def test_service_mapping_report_and_coverage(service_dataset: ServiceData):
    assert service_dataset.mapping["ticket_id"] == "ticket_id"
    assert service_dataset.business_rules == {
        "closed_statuses": ["Closed", "Resolved"], "open_statuses": ["Open", "Pending"]
    }

    report = build_service_report(service_dataset)
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert report["analysis_mode"] == "service"
    assert cards["tickets"] == 4
    assert cards["open_tickets"] == 2
    assert cards["resolution_rate"] == 50
    assert cards["resolution_hours"] == 15
    assert cards["first_response_hours"] == 2.5
    assert cards["satisfaction"] == 4
    assert cards["refunds"] == 100
    assert cards["compensation"] == 30
    assert cards["reopen_rate"] == 50
    assert report["trend"]["result"]["rows"] == [["2026-01", 3, 2], ["2026-02", 1, 0]]

    coverage = service_coverage(service_dataset)
    assert coverage["mode"] == "service"
    assert coverage["ready"] == coverage["total"]


def test_service_verified_question_families(service_dataset: ServiceData):
    volume = answer_service(service_dataset, "Which issue categories generate the most tickets?")
    assert volume.interpretation["metric"] == "tickets"
    assert {tuple(row) for row in volume.result.rows} == {
        ("Booking change", 1), ("Refund request", 1), ("Payment", 1), ("Supplier failure", 1)
    }

    backlog = answer_service(service_dataset, "How many tickets are still open?")
    assert backlog.result.rows == [[2]]

    resolution = answer_service(service_dataset, "What is average resolution time by service agent?")
    assert resolution.result.rows[:2] == [["B", 20.0], ["A", 10.0]]

    satisfaction = answer_service(service_dataset, "What is customer satisfaction by issue category?")
    assert satisfaction.interpretation["metric"] == "satisfaction"

    refunds = answer_service(service_dataset, "What is refund exposure by destination?")
    assert refunds.result.rows[0] == ["Red Sea", 100]

    unsupported = answer_service(service_dataset, "Predict next year's staffing")
    assert unsupported.interpretation["supported"] is False


def test_service_rejects_invalid_or_duplicate_mapping(service_dataset: ServiceData):
    with pytest.raises(ValueError, match="Unknown service fields"):
        service_dataset.set_mapping({"mystery": "ticket_id"})
    with pytest.raises(ValueError, match="only be mapped once"):
        service_dataset.set_mapping({"ticket_id": "ticket_id", "status": "ticket_id"})
