from pathlib import Path

import pytest

from app.supplier import SupplierData, answer_supplier, build_supplier_report, supplier_coverage


SUPPLIER_CSV = """transaction_id,date,supplier,category,destination,payment_status,purchase_amount,units,revenue_supported,cancellations,service_failures,late_deliveries,total_deliveries,quality_score
P1,2026-01-01,A,Hotel,Nile,Paid,100,10,300,0,0,1,10,5
P2,2026-01-02,B,Transport,Cairo,Pending,200,20,500,1,2,2,20,3
P3,2026-02-01,A,Hotel,Nile,Overdue,100,10,250,0,1,0,10,4
P4,2026-02-02,C,Excursion,Red Sea,Paid,100,5,200,2,0,1,5,5
"""


@pytest.fixture
def supplier_dataset(tmp_path: Path):
    path = tmp_path / "suppliers.csv"
    path.write_text(SUPPLIER_CSV)
    dataset = SupplierData(str(path), path.name)
    yield dataset
    dataset.close()


def test_supplier_mapping_report_and_coverage(supplier_dataset: SupplierData):
    assert supplier_dataset.mapping["transaction_id"] == "transaction_id"
    assert supplier_dataset.business_rules == {
        "paid_statuses": ["Paid"], "unpaid_statuses": ["Overdue", "Pending"]
    }

    report = build_supplier_report(supplier_dataset)
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert report["analysis_mode"] == "supplier"
    assert cards["transactions"] == 4
    assert cards["suppliers"] == 3
    assert cards["spend"] == 500
    assert cards["concentration"] == 40
    assert cards["outstanding"] == 300
    assert cards["on_time_rate"] == pytest.approx(100 * 41 / 45)
    assert cards["failure_rate"] == pytest.approx(100 * 3 / 45)
    assert cards["quality"] == 4.25
    assert cards["margin_contribution"] == 750
    assert report["trend"]["result"]["rows"] == [
        ["2026-01", 300, 800], ["2026-02", 200, 450]
    ]

    coverage = supplier_coverage(supplier_dataset)
    assert coverage["mode"] == "supplier"
    assert coverage["ready"] == coverage["total"]


def test_supplier_verified_question_families(supplier_dataset: SupplierData):
    spend = answer_supplier(supplier_dataset, "What is supplier spend by supplier?")
    assert spend.interpretation["metric"] == "spend"
    assert {tuple(row) for row in spend.result.rows} == {("A", 200), ("B", 200), ("C", 100)}

    concentration = answer_supplier(supplier_dataset, "How concentrated is spend among suppliers?")
    assert concentration.result.rows == [[40.0]]

    outstanding = answer_supplier(supplier_dataset, "What are outstanding payments by supplier?")
    assert outstanding.result.rows[:2] == [["B", 200], ["A", 100]]

    failures = answer_supplier(supplier_dataset, "What is service-failure rate by supplier?")
    assert failures.result.rows[0] == ["B", 10.0]

    contribution = answer_supplier(supplier_dataset, "What is margin contribution by destination?")
    assert contribution.interpretation["metric"] == "margin_contribution"

    unsupported = answer_supplier(supplier_dataset, "Predict next year's contract renewals")
    assert unsupported.interpretation["supported"] is False


def test_supplier_rejects_invalid_or_duplicate_mapping(supplier_dataset: SupplierData):
    with pytest.raises(ValueError, match="Unknown supplier fields"):
        supplier_dataset.set_mapping({"mystery": "supplier"})
    with pytest.raises(ValueError, match="only be mapped once"):
        supplier_dataset.set_mapping({"transaction_id": "transaction_id", "supplier": "transaction_id"})
