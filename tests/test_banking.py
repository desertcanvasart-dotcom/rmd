from pathlib import Path

import pytest

from app.banking import BankStatementData, answer_banking, bank_coverage, build_bank_report


def create_bank_csv(path: Path) -> None:
    path.write_text(
        "transaction_id,transaction_date,account,description,counterparty,category,transaction_type,currency,amount,balance\n"
        "B-001,2026-01-01,Operating,Opening funding,Owner,Financing,Credit,USD,10000,10000\n"
        "B-002,2026-01-03,Operating,Customer receipt,Corporate client,Customer receipts,Credit,USD,5000,15000\n"
        "B-003,2026-01-05,Operating,Hotel payment,Nile Hotel,Supplier payments,Debit,USD,4000,11000\n"
        "B-004,2026-01-10,Operating,Payroll,Team,Payroll,Debit,USD,3000,8000\n"
        "B-005,2026-02-02,Operating,Customer receipt,Retail customers,Customer receipts,Credit,USD,7000,15000\n"
        "B-006,2026-02-07,Operating,Airline payment,Egypt Air,Supplier payments,Debit,USD,6000,9000\n"
        "B-007,2026-02-12,Operating,Bank service fee,Main Bank,Bank fees,Debit,USD,100,8900\n",
        encoding="utf-8",
    )


@pytest.fixture()
def bank_data(tmp_path: Path):
    path = tmp_path / "bank.csv"
    create_bank_csv(path)
    dataset = BankStatementData(str(path), path.name)
    yield dataset
    dataset.close()


def test_bank_mapping_report_and_cash_metrics(bank_data):
    assert {"transaction_id", "transaction_date", "description", "amount", "balance"} <= set(bank_data.mapping)
    report = build_bank_report(bank_data)
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert cards["inflows"] == 22000
    assert cards["outflows"] == 13100
    assert cards["net_movement"] == 8900
    assert cards["ending_balance"] == 8900
    assert cards["lowest_balance"] == 8000
    assert cards["overdraft_days"] == 0
    assert report["trend"]["result"]["rows"] == [["2026-01", 15000, 7000, 8000], ["2026-02", 7000, 6100, 900]]


def test_bank_verified_questions_and_coverage(bank_data):
    by_category = answer_banking(bank_data, "What are cash outflows by category?").to_dict()
    assert by_category["result"]["rows"][0] == ["Supplier payments", 10000]
    assert by_category["interpretation"]["metric"] == "outflows"
    balance = answer_banking(bank_data, "What is the latest balance?").to_dict()
    assert balance["result"]["rows"] == [[8900]]
    unsupported = answer_banking(bank_data, "Which hotel contract should we renew?").to_dict()
    assert unsupported["result"] is None
    assert unsupported["interpretation"]["supported"] is False
    coverage = bank_coverage(bank_data)
    assert coverage["coverage_percent"] == 100


def test_separate_debit_and_credit_columns_are_supported(tmp_path: Path):
    path = tmp_path / "debit-credit.csv"
    path.write_text(
        "id,date,details,debit,credit,balance\n"
        "1,2026-01-01,Receipt,,1000,1000\n"
        "2,2026-01-02,Supplier,250,,750\n",
        encoding="utf-8",
    )
    dataset = BankStatementData(str(path), path.name)
    try:
        report = build_bank_report(dataset)
        cards = {card["key"]: card["value"] for card in report["cards"]}
        assert cards["inflows"] == 1000
        assert cards["outflows"] == 250
        assert cards["net_movement"] == 750
    finally:
        dataset.close()
