from pathlib import Path

import pytest

from app.payments import PaymentData, answer_payments, build_payment_report, payment_coverage


PAYMENTS_CSV = """payment_id,invoice_date,account,booking_id,due_date,payment_date,status,market,channel,salesperson,payment_method,currency,invoice_amount,amount_paid,outstanding_amount,deposit_required,deposit_paid,refund_amount,days_to_collect
PY1,2026-01-01,Alpha Travel,B1,2026-01-15,2026-01-11,Paid,UK,Agent,Omar,Bank transfer,USD,1000,1000,0,300,300,0,10
PY2,2026-01-05,Beta Corp,B2,2026-01-20,2026-01-20,Partially paid,UAE,Corporate,Mona,Card,USD,2000,800,1200,600,300,0,15
PY3,2026-02-01,Gamma Tours,B3,2026-12-31,,Open,Germany,Agent,Omar,Bank transfer,USD,500,0,500,150,0,0,
PY4,2026-02-10,Alpha Travel,B4,2026-02-20,2026-02-15,Paid,UK,Direct,Mona,Card,USD,400,400,0,100,100,50,5
"""


@pytest.fixture
def payment_dataset(tmp_path: Path):
    path = tmp_path / "payments.csv"
    path.write_text(PAYMENTS_CSV)
    dataset = PaymentData(str(path), path.name)
    yield dataset
    dataset.close()


def test_payment_mapping_report_and_coverage(payment_dataset: PaymentData):
    assert payment_dataset.mapping["payment_id"] == "payment_id"
    assert payment_dataset.status_values() == ["Open", "Paid", "Partially paid"]
    report = build_payment_report(payment_dataset)
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert report["analysis_mode"] == "payments"
    assert cards["records"] == 4
    assert cards["accounts"] == 3
    assert cards["invoice_amount"] == 3900
    assert cards["amount_paid"] == 2200
    assert cards["outstanding"] == 1700
    assert cards["collection_rate"] == pytest.approx(100 * 2200 / 3900)
    assert cards["overdue"] == 1200
    assert cards["overdue_rate"] == pytest.approx(100 * 1200 / 1700)
    assert cards["deposit_gap"] == 450
    assert cards["refunds"] == 50
    assert cards["collection_days"] == 10
    assert report["trend"]["result"]["rows"] == [
        ["2026-01", 3000, 1800, 1200], ["2026-02", 900, 400, 500]
    ]
    coverage = payment_coverage(payment_dataset)
    assert coverage["mode"] == "payments"
    assert coverage["ready"] == coverage["total"]


def test_payment_verified_question_families(payment_dataset: PaymentData):
    overdue = answer_payments(payment_dataset, "What is overdue balance by customer?")
    assert overdue.interpretation["metric"] == "overdue"
    assert overdue.result.rows[0] == ["Beta Corp", 1200]

    outstanding = answer_payments(payment_dataset, "What is outstanding balance by account?")
    assert outstanding.result.rows[0] == ["Beta Corp", 1200]

    collection = answer_payments(payment_dataset, "What is collection rate by channel?")
    assert collection.interpretation["metric"] == "collection_rate"

    deposits = answer_payments(payment_dataset, "What is deposit shortfall by channel?")
    assert deposits.interpretation["metric"] == "deposit_gap"

    unsupported = answer_payments(payment_dataset, "Forecast next year's cash receipts")
    assert unsupported.interpretation["supported"] is False


def test_payment_rejects_invalid_or_duplicate_mapping(payment_dataset: PaymentData):
    with pytest.raises(ValueError, match="Unknown payment fields"):
        payment_dataset.set_mapping({"mystery": "payment_id"})
    with pytest.raises(ValueError, match="only be mapped once"):
        payment_dataset.set_mapping({"payment_id": "payment_id", "account": "payment_id"})
