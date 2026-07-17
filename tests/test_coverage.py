from pathlib import Path

import pandas as pd

from app.coverage import financial_coverage, travel_coverage
from app.engine import Dataset
from tests.test_financial import financial_workbook


def test_travel_coverage_distinguishes_ready_and_missing_capabilities(tmp_path: Path):
    path = tmp_path / "bookings.csv"
    pd.DataFrame([
        {"package": "Nile", "status": "Confirmed", "revenue": 100, "net_profit": 40},
    ]).to_csv(path, index=False)
    dataset = Dataset(str(path), path.name)
    try:
        result = travel_coverage(dataset)
        capabilities = {item["name"]: item for item in result["capabilities"]}
        assert result["mode"] == "travel"
        assert capabilities["Commercial performance"]["status"] == "ready"
        assert capabilities["Lead conversion"]["status"] == "ready"
        assert capabilities["Customer concentration"]["status"] == "partial"
        assert capabilities["Customer concentration"]["missing"] == ["customer"]
        assert result["ready"] < result["total"]
    finally:
        dataset.close()


def test_unique_lead_conversion_coverage_requires_lead_id(tmp_path: Path):
    path = tmp_path / "bookings.csv"
    pd.DataFrame([{"status": "Confirmed"}]).to_csv(path, index=False)
    dataset = Dataset(str(path), path.name)
    try:
        dataset.business_rules["conversion_definition"] = "confirmed_bookings_over_unique_leads"
        capabilities = {item["name"]: item for item in travel_coverage(dataset)["capabilities"]}
        assert capabilities["Lead conversion"]["status"] == "partial"
        assert capabilities["Lead conversion"]["missing"] == ["lead_id"]
    finally:
        dataset.close()


def test_financial_coverage_marks_optional_sources_separately(financial_workbook):
    result = financial_coverage(financial_workbook)
    capabilities = {item["name"]: item for item in result["capabilities"]}
    assert result["mode"] == "financial"
    assert capabilities["Profitability and margins"]["status"] == "ready"
    assert capabilities["Three-statement reconciliation"]["status"] == "ready"
    assert capabilities["Narrative disclosures"]["status"] == "optional"
    assert capabilities["Peer benchmarking"]["status"] == "optional"
    assert result["total"] == 7
