import json
from pathlib import Path

import pandas as pd
import pytest

from app.analyst import answer as travel_answer
from app.engine import Dataset
from app.financial import FinancialWorkbook
from tests.test_financial import create_financial_workbook


CASES = json.loads((Path(__file__).parent.parent / "evaluations" / "question_set.json").read_text())


@pytest.fixture(scope="module")
def evaluation_datasets(tmp_path_factory):
    root = tmp_path_factory.mktemp("evaluation")
    travel_path = root / "bookings.csv"
    pd.DataFrame([
        {"booking_id": "B-001", "package": "Nile Cruise", "market": "UK", "customer_id": "Acme", "revenue_type": "Recurring", "quantity": 10, "booking_date": "2024-06-01", "salesperson": "Mona", "lead_source": "Google Ads", "status": "Confirmed", "revenue_usd": 1000, "supplier_cost_usd": 600, "net_profit_usd": 400, "pax": 2},
        {"booking_id": "B-002", "package": "Desert Safari", "market": "US", "customer_id": "Beta", "revenue_type": "One-time", "quantity": 4, "booking_date": "2025-06-01", "salesperson": "Omar", "lead_source": "Referral", "status": "Cancelled", "revenue_usd": 500, "supplier_cost_usd": 350, "net_profit_usd": 150, "pax": 1},
    ]).to_csv(travel_path, index=False)
    financial_path = root / "financials.xlsx"
    create_financial_workbook(financial_path)
    travel = Dataset(str(travel_path), travel_path.name, delete_file=False)
    financial = FinancialWorkbook(str(financial_path), financial_path.name, delete_file=False)
    yield travel, financial
    travel.close()
    financial.close()


@pytest.mark.parametrize("case", CASES, ids=lambda case: f'{case["mode"]}: {case["question"]}')
def test_question_routes_to_expected_verified_interpretation(case, evaluation_datasets):
    travel, financial = evaluation_datasets
    response = travel_answer(travel, case["question"]).to_dict() if case["mode"] == "travel" else financial.answer(case["question"])
    supported = response["result"] is not None
    assert supported is case["supported"]
    if supported:
        for key, expected in case.get("expect", {}).items():
            assert response["interpretation"].get(key) == expected
    else:
        assert response["clarification"]
