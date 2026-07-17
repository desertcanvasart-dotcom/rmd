from pathlib import Path

import pandas as pd
import pytest
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Table, TableStyle
from reportlab.lib.styles import getSampleStyleSheet

from app.financial import FinancialWorkbook


def create_financial_workbook(path: Path) -> None:
    income = pd.DataFrame({
        "Line item": ["Revenue", "Cost of goods sold", "Gross profit", "Selling general and administrative", "Operating profit", "EBITDA", "Interest expense", "Net income"],
        "2023": [1000, 600, 400, 100, 150, 200, 30, 90],
        "2024": [1200, 750, 450, 120, 165, 220, 35, 95],
        "2025": [1400, 910, 490, 150, 170, 230, 40, 100],
    })
    balance = pd.DataFrame({
        "Line item": ["Cash and cash equivalents", "Accounts receivable", "Inventory", "Accounts payable", "Total current assets", "Total current liabilities", "Total debt", "Goodwill", "Intangible assets", "Total assets", "Total liabilities and equity", "Retained earnings"],
        "2023": [80, 150, 100, 90, 400, 250, 300, 30, 20, 1000, 1000, 200],
        "2024": [70, 210, 130, 100, 450, 300, 340, 30, 25, 1100, 1100, 285],
        "2025": [60, 280, 160, 110, 500, 380, 400, 35, 30, 1200, 1200, 375],
    })
    cashflow = pd.DataFrame({
        "Line item": ["Cash from operating activities", "Cash from financing activities", "Net change in cash", "Dividends paid"],
        "2023": [100, 20, -10, 10], "2024": [80, 45, -10, 10], "2025": [70, 70, -10, 10],
    })
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        income.to_excel(writer, sheet_name="Income Statement", index=False)
        balance.to_excel(writer, sheet_name="Balance Sheet", index=False)
        cashflow.to_excel(writer, sheet_name="Cash Flow", index=False)


def create_financial_pdf(path: Path) -> None:
    styles = getSampleStyleSheet()
    statements = [
        ("Income Statement", [
            ["Line item", "2023", "2024", "2025"],
            ["Revenue", "1,000", "1,200", "1,400"],
            ["Cost of goods sold", "600", "750", "910"],
            ["Gross profit", "400", "450", "490"],
            ["Selling general and administrative", "100", "120", "150"],
            ["Operating profit", "150", "165", "170"],
            ["EBITDA", "200", "220", "230"],
            ["Interest expense", "30", "35", "40"],
            ["Net income", "90", "95", "100"],
        ]),
        ("Balance Sheet", [
            ["Line item", "2023", "2024", "2025"],
            ["Cash and cash equivalents", "80", "70", "60"],
            ["Accounts receivable", "150", "210", "280"],
            ["Inventory", "100", "130", "160"],
            ["Accounts payable", "90", "100", "110"],
            ["Total current assets", "400", "450", "500"],
            ["Total current liabilities", "250", "300", "380"],
            ["Total debt", "300", "340", "400"],
            ["Goodwill", "30", "30", "35"],
            ["Intangible assets", "20", "25", "30"],
            ["Total assets", "1,000", "1,100", "1,200"],
            ["Total liabilities and equity", "1,000", "1,100", "1,200"],
            ["Retained earnings", "200", "285", "375"],
        ]),
        ("Cash Flow Statement", [
            ["Line item", "2023", "2024", "2025"],
            ["Cash from operating activities", "100", "80", "70"],
            ["Cash from financing activities", "20", "45", "70"],
            ["Net change in cash", "(10)", "(10)", "(10)"],
            ["Dividends paid", "10", "10", "10"],
        ]),
    ]
    story = []
    for index, (title, rows) in enumerate(statements):
        if index:
            story.append(PageBreak())
        story.append(Paragraph(title, styles["Title"]))
        table = Table(rows, colWidths=[260, 70, 70, 70], repeatRows=1)
        table.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
            ("ALIGN", (1, 1), (-1, -1), "RIGHT"),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("PADDING", (0, 0), (-1, -1), 6),
        ]))
        story.append(table)
    SimpleDocTemplate(str(path), pagesize=letter).build(story)


@pytest.fixture()
def financial_workbook(tmp_path: Path):
    path = tmp_path / "financials.xlsx"
    create_financial_workbook(path)
    workbook = FinancialWorkbook(str(path), "financials.xlsx")
    yield workbook
    workbook.close()


def test_financial_workbook_classifies_three_statements(financial_workbook):
    profile = financial_workbook.profile()
    assert set(profile["sheets"]) == {"income", "balance", "cashflow"}
    assert profile["periods"] == ["2023", "2024", "2025"]


def test_text_pdf_classifies_three_statements_and_reuses_verified_metrics(tmp_path: Path):
    path = tmp_path / "financials.pdf"
    create_financial_pdf(path)
    workbook = FinancialWorkbook(str(path), "financials.pdf")
    try:
        profile = workbook.profile()
        assert profile["source_type"] == "pdf"
        assert set(profile["sheets"]) == {"income", "balance", "cashflow"}
        assert profile["periods"] == ["2023", "2024", "2025"]
        latest = workbook.report()["latest"]
        assert latest["revenue"] == 1400
        assert latest["gross_margin"] == pytest.approx(35.0)
        assert latest["operating_cash_flow"] == 70
    finally:
        workbook.close()


def test_image_only_pdf_is_rejected_with_ocr_guidance(tmp_path: Path):
    from reportlab.pdfgen import canvas

    path = tmp_path / "scan.pdf"
    document = canvas.Canvas(str(path), pagesize=letter)
    document.rect(50, 50, 500, 680, stroke=1, fill=0)
    document.save()
    with pytest.raises(ValueError, match="scanned or image-only"):
        FinancialWorkbook(str(path), "scan.pdf")


def test_financial_diagnostic_calculates_core_ratios(financial_workbook):
    report = financial_workbook.report()
    latest = report["latest"]
    assert latest["gross_margin"] == pytest.approx(35.0)
    assert latest["cash_conversion_gap"] == -30
    assert latest["current_ratio"] == pytest.approx(500 / 380)
    assert latest["quick_ratio"] == pytest.approx(340 / 380)
    assert latest["net_debt_to_ebitda"] == pytest.approx(340 / 230)
    assert latest["interest_coverage"] == pytest.approx(170 / 40)
    assert latest["soft_asset_ratio"] == pytest.approx(65 / 1200 * 100)
    assert latest["cash_conversion_cycle"] is not None


def test_financial_diagnostic_flags_margin_and_cash_deterioration(financial_workbook):
    diagnostics = {item["title"]: item for item in financial_workbook.report()["diagnostics"]}
    assert diagnostics["Gross margin"]["level"] == "warning"
    assert diagnostics["Profit-to-cash conversion"]["level"] == "warning"


def test_financial_questions_cover_margin_cash_and_working_capital(financial_workbook):
    margin = financial_workbook.answer("How has gross margin trended?")
    assert margin["result"]["rows"][-1] == ["2025", 35]
    cash = financial_workbook.answer("What is the difference between net income and operating cash flow?")
    assert cash["result"]["rows"][-1] == ["2025", 100, 70, -30]
    cycle = financial_workbook.answer("What is the cash conversion cycle?")
    assert cycle["result"]["rows"][-1][1] is not None


def test_financial_question_flags_receivables_growth(financial_workbook):
    response = financial_workbook.answer("Are receivables growing faster than sales?")
    assert "collection pressure" in response["summary"]
    assert response["result"]["rows"][-1] == ["2025", 1400, 280]


def test_cash_flow_strength_question_is_supported(financial_workbook):
    response = financial_workbook.answer("How strong is the cash flow?")
    assert "positive but weakening" in response["summary"]
    assert response["result"]["columns"] == [
        "Period", "Operating cash flow", "Net income", "Cash-flow margin (%)"
    ]
    assert response["interpretation"]["metric"] == "operating_cash_flow_strength"


def test_financial_constraint_synthesis_is_evidence_backed(financial_workbook):
    response = financial_workbook.answer("Is the main constraint demand, margin, or cash?")
    assert response["interpretation"]["diagnosis"] == "margin"
    assert len(response["result"]["rows"]) == 3


def test_financial_due_diligence_questions_are_supported(financial_workbook):
    profitability = financial_workbook.answer("Is the business actually making money?")
    assert profitability["summary"].startswith("Yes.")

    leakage = financial_workbook.answer("Which cost lines are growing faster than revenue?")
    assert "grew faster than revenue" in leakage["summary"]
    assert leakage["result"]["rows"][0][0] == "Selling General And Administrative"

    overhead = financial_workbook.answer("What is SG&A as a ratio of gross profit?")
    assert overhead["result"]["rows"][-1][-1] == pytest.approx(150 / 490 * 100)

    funding = financial_workbook.answer("Is the company funding operations from earnings or new financing?")
    assert "larger funding source" in funding["summary"]

    problem_type = financial_workbook.answer("Is the problem structural or operational?")
    assert problem_type["interpretation"]["diagnosis"] == "structural signal"

    unlock = financial_workbook.answer("What single metric unlocks the most?")
    assert unlock["result"] is not None


def test_financial_reconciliation_question_returns_actual_checks(financial_workbook):
    response = financial_workbook.answer("Do the three statements reconcile with each other?")
    assert response["summary"].startswith("Yes.")
    assert len(response["result"]["rows"]) == 3


def test_revenue_durability_question_names_required_data(financial_workbook):
    response = financial_workbook.answer("What is recurring versus one-time revenue?")
    assert response["result"] is None
    assert "transaction-level revenue" in response["clarification"]


def test_financial_unsupported_question_does_not_guess(financial_workbook):
    response = financial_workbook.answer("What customer has the highest concentration?")
    assert response["result"] is None
    assert response["clarification"]


def test_three_statement_reconciliation_passes_with_required_lines(financial_workbook):
    checks = {item["title"]: item for item in financial_workbook.report()["reconciliation"]}
    assert checks["Balance sheet balances"]["status"] == "passed"
    assert checks["Cash movement reconciles"]["status"] == "passed"
    assert checks["Retained earnings rolls forward"]["status"] == "passed"


def test_financial_mapping_can_be_corrected(financial_workbook):
    mapping = financial_workbook.mapping_payload()
    mapping["revenue"] = {"statement": "income", "line": "net sales"}
    financial_workbook.statements["income"]["net sales"] = financial_workbook.statements["income"]["revenue"]
    financial_workbook.set_mapping(mapping)
    assert financial_workbook.mapping_payload()["revenue"]["line"] == "net sales"
    assert financial_workbook.report()["latest"]["revenue"] == 1400


def test_complete_financial_workbook_has_ready_quality_score(financial_workbook):
    quality = financial_workbook.report()["data_quality"]
    assert quality["score"] == 100
    assert quality["status"] == "Ready"
    assert quality["issues"][0]["level"] == "positive"


def test_quality_score_falls_for_missing_mappings_and_periods(financial_workbook):
    mapping = financial_workbook.mapping_payload()
    mapping.pop("receivables")
    financial_workbook.set_mapping(mapping)
    for values in financial_workbook.statements["income"].values():
        values.pop("2024", None)
    quality = financial_workbook.report()["data_quality"]
    titles = {item["title"] for item in quality["issues"]}
    assert quality["score"] < 100
    assert "Missing critical mappings" in titles
    assert "Statement periods do not align" in titles
    assert "Mapped lines have missing values" in titles


def test_quality_report_flags_duplicate_lines(financial_workbook):
    financial_workbook.duplicate_lines.append({"statement": "income", "line": "revenue", "sheet": "Income Statement"})
    quality = financial_workbook.report()["data_quality"]
    assert any(item["title"] == "Duplicate statement lines" for item in quality["issues"])


def test_narrative_notes_surface_one_offs_and_policy_changes(tmp_path: Path):
    path = tmp_path / "financials-with-notes.xlsx"
    create_financial_workbook(path)
    notes = pd.DataFrame([
        {"Topic": "Restructuring", "Disclosure": "A non-recurring restructuring charge of 75 was recognized in 2025."},
        {"Topic": "Accounting policy", "Disclosure": "The company adopted a new revenue accounting policy in 2025."},
    ])
    with pd.ExcelWriter(path, engine="openpyxl", mode="a") as writer:
        notes.to_excel(writer, sheet_name="Notes and Disclosures", index=False)
    workbook = FinancialWorkbook(str(path), path.name)
    try:
        report = workbook.report()
        assert report["disclosure_count"] == 2
        assert {item["category"] for item in report["disclosure_flags"]} == {
            "One-off or exceptional item", "Accounting or classification change"
        }
        one_off = workbook.answer("Are there unusual one-offs or restructuring items?")
        assert one_off["interpretation"]["matches"] == 1
        assert "non-recurring restructuring charge" in one_off["result"]["rows"][0][1]
        policy = workbook.answer("Were there accounting policy changes?")
        assert policy["interpretation"]["matches"] == 1
    finally:
        workbook.close()


def test_supplied_peer_benchmarks_are_compared_with_verified_ratios(tmp_path: Path):
    path = tmp_path / "financials-with-benchmarks.xlsx"
    create_financial_workbook(path)
    benchmarks = pd.DataFrame([
        {"Metric": "Gross margin", "Peer median": 36.0, "Period": 2025, "Industry": "Travel services", "Source": "https://example.com/peers"},
        {"Metric": "Current ratio", "Peer median": 1.2, "Period": 2025, "Industry": "Travel services", "Source": "https://example.com/peers"},
        {"Metric": "Net debt / EBITDA", "Peer median": 1.2, "Period": 2025, "Industry": "Travel services", "Source": "https://example.com/peers"},
    ])
    with pd.ExcelWriter(path, engine="openpyxl", mode="a") as writer:
        benchmarks.to_excel(writer, sheet_name="Industry Peers", index=False)
    workbook = FinancialWorkbook(str(path), path.name)
    try:
        comparisons = workbook.report()["benchmark_comparisons"]
        assert len(comparisons) == 3
        assert sum(not item["favorable"] for item in comparisons) == 2
        assert workbook.report()["benchmark_quality"] == {"status": "Ready", "issues": []}
        assert comparisons[0]["period"] == "2025"
        assert comparisons[0]["industry"] == "Travel services"
        assert comparisons[0]["company_period"] == "2025"
        assert comparisons[0]["methodology"] == {
            "formula": "(Revenue - cost of goods sold) / revenue x 100",
            "unit": "%", "direction": "Higher is favorable",
        }
        assert comparisons[0]["comparability"] == "Comparable"
        assert comparisons[0]["comparability_issues"] == []
        response = workbook.answer("How do we compare with industry peers?")
        assert response["interpretation"]["diagnosis"] == "peer_benchmark"
        assert response["interpretation"]["unfavorable"] == 2
        assert "not independently verified" in response["summary"]
        assert response["interpretation"]["metadata_status"] == "Ready"
    finally:
        workbook.close()


def test_peer_benchmark_comparability_explains_metadata_gaps(tmp_path: Path):
    path = tmp_path / "financials-with-weak-benchmark-metadata.xlsx"
    create_financial_workbook(path)
    benchmarks = pd.DataFrame([
        {"Metric": "Current ratio", "Peer median": 1.2, "Period": 2023},
    ])
    with pd.ExcelWriter(path, engine="openpyxl", mode="a") as writer:
        benchmarks.to_excel(writer, sheet_name="Benchmarks", index=False)
    workbook = FinancialWorkbook(str(path), path.name)
    try:
        comparison = workbook.report()["benchmark_comparisons"][0]
        assert comparison["comparability"] == "Needs review"
        assert comparison["comparability_issues"] == [
            "Benchmark period 2023 differs from company period 2025",
            "Industry or sector is missing",
            "Source reference is missing",
        ]
        assert workbook.report()["benchmark_quality"]["status"] == "Needs review"
        response = workbook.answer("How do we compare with industry peers?")
        assert response["result"]["columns"][10:15] == [
            "Formula", "Unit", "Favorable direction", "Comparability", "Comparability notes"
        ]
    finally:
        workbook.close()
