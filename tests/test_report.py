from pathlib import Path

import pandas as pd
import pytest

from app.engine import Dataset
from datetime import date

from app.report import ReportFilters, build_health_report


@pytest.fixture()
def report_dataset(tmp_path: Path):
    path = tmp_path / "agency.csv"
    pd.DataFrame([
        {"package":"Nile","market":"UK","salesperson":"Mona","lead_source":"Google Ads","status":"Confirmed","revenue_usd":1000,"net_profit_usd":400,"pax":2,"booking_date":"2026-01-12"},
        {"package":"Nile","market":"US","salesperson":"Omar","lead_source":"Referral","status":"Cancelled","revenue_usd":800,"net_profit_usd":300,"pax":2,"booking_date":"2026-01-20"},
        {"package":"Desert","market":"UK","salesperson":"Mona","lead_source":"Google Ads","status":"Deposit Pending","revenue_usd":500,"net_profit_usd":150,"pax":1,"booking_date":"2026-02-02"},
    ]).to_csv(path, index=False)
    dataset = Dataset(str(path), "agency.csv")
    yield dataset
    dataset.close()


def test_health_report_core_kpis_are_reconciled(report_dataset):
    report = build_health_report(report_dataset)
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert cards["bookings"] == 3
    assert cards["revenue"] == 2300
    assert cards["net_profit"] == 850
    assert cards["pax"] == 5
    assert cards["profit_margin"] == pytest.approx(850 / 2300 * 100)
    assert cards["cancellation_rate"] == pytest.approx(100 / 3)


def test_health_report_rankings_and_alerts(report_dataset):
    report = build_health_report(report_dataset)
    rankings = {item["title"]: item["result"]["rows"] for item in report["rankings"]}
    assert rankings["Packages by total profit"][0] == ["Nile", 700]
    assert rankings["Packages by profit per passenger"][0] == ["Nile", 175]
    alerts = {item["label"]: item["value"] for item in report["alerts"]}
    assert alerts["Cancelled bookings"] == 1
    assert alerts["Bookings awaiting a deposit"] == 1


def test_health_report_monthly_trend(report_dataset):
    trend = build_health_report(report_dataset)["trend"]["result"]
    assert trend["columns"] == ["Month", "Revenue", "Net profit"]
    assert trend["rows"] == [["2026-01", 1800, 700], ["2026-02", 500, 150]]


def test_health_report_explains_missing_metrics(tmp_path: Path):
    path = tmp_path / "minimal.csv"
    pd.DataFrame([{"package": "Nile"}, {"package": "Desert"}]).to_csv(path, index=False)
    dataset = Dataset(str(path), "minimal.csv")
    try:
        report = build_health_report(dataset)
        assert [card["key"] for card in report["cards"]] == ["bookings"]
        assert any("Revenue is unavailable" in message for message in report["limitations"])
        assert report["trend"] is None
    finally:
        dataset.close()


def test_monthly_trend_accepts_year_month_text(tmp_path: Path):
    path = tmp_path / "monthly.csv"
    pd.DataFrame([
        {"package": "Nile", "revenue_usd": 100, "net_profit_usd": 40, "booking_month": "2026-01"},
        {"package": "Nile", "revenue_usd": 120, "net_profit_usd": 50, "booking_month": "2026-02"},
    ]).to_csv(path, index=False)
    dataset = Dataset(str(path), "monthly.csv")
    try:
        rows = build_health_report(dataset)["trend"]["result"]["rows"]
        assert rows == [["2026-01", 100, 40], ["2026-02", 120, 50]]
    finally:
        dataset.close()


def test_report_filters_every_metric_by_date_and_status(report_dataset):
    filters = ReportFilters(date(2026, 1, 1), date(2026, 1, 31), "Confirmed")
    report = build_health_report(report_dataset, filters)
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert cards["bookings"] == 1
    assert cards["revenue"] == 1000
    assert cards["net_profit"] == 400
    assert cards["pax"] == 2
    assert report["rankings"][0]["result"]["rows"] == [["Nile", 400]]
    assert report["trend"]["result"]["rows"] == [["2026-01", 1000, 400]]
    assert report["active_filters"] == {
        "start_date": "2026-01-01", "end_date": "2026-01-31", "status": "Confirmed",
        "reporting_scope": "all",
    }


def test_report_returns_filter_options(report_dataset):
    options = build_health_report(report_dataset)["filter_options"]
    assert options["statuses"] == ["Cancelled", "Confirmed", "Deposit Pending"]
    assert options["min_date"] == "2026-01-12"
    assert options["max_date"] == "2026-02-02"


def test_custom_status_definitions_control_confirmed_and_cancelled_kpis(tmp_path: Path):
    path = tmp_path / "custom-statuses.csv"
    pd.DataFrame([
        {"package": "Nile", "status": "Won", "revenue": 100, "net_profit": 40},
        {"package": "Desert", "status": "Lost", "revenue": 80, "net_profit": 10},
        {"package": "Coast", "status": "Awaiting Money", "revenue": 50, "net_profit": 5},
    ]).to_csv(path, index=False)
    dataset = Dataset(str(path), path.name)
    try:
        dataset.set_business_rules({
            "confirmed_statuses": ["Won"],
            "cancelled_statuses": ["Lost"],
            "deposit_pending_statuses": ["Awaiting Money"],
        })
        report = build_health_report(dataset)
        cards = {card["key"]: card["value"] for card in report["cards"]}
        assert cards["confirmed_bookings"] == 1
        assert cards["confirmed_booking_rate"] == pytest.approx(100 / 3)
        assert cards["cancellation_rate"] == pytest.approx(100 / 3)
        assert {alert["label"] for alert in report["alerts"]} == {
            "Bookings awaiting a deposit", "Cancelled bookings"
        }
    finally:
        dataset.close()


def test_quarterly_trend_uses_configured_fiscal_year(report_dataset):
    rules = dict(report_dataset.business_rules)
    rules.update({"trend_granularity": "quarterly", "fiscal_year_start_month": 7})
    report_dataset.set_business_rules(rules)
    trend = build_health_report(report_dataset)["trend"]
    assert trend["title"] == "Quarterly revenue and profit"
    assert trend["granularity"] == "quarterly"
    assert trend["fiscal_year_start_month"] == 7
    assert trend["result"]["rows"] == [["FY2025 Q3", 2300, 850]]


def test_reporting_scope_excludes_cancelled_from_commercial_kpis_but_not_rate(report_dataset):
    rules = dict(report_dataset.business_rules)
    rules["reporting_scope"] = "exclude_cancelled"
    report_dataset.set_business_rules(rules)
    report = build_health_report(report_dataset)
    cards = {card["key"]: card["value"] for card in report["cards"]}
    assert cards["bookings"] == 2
    assert cards["revenue"] == 1500
    assert cards["net_profit"] == 550
    assert cards["cancellation_rate"] == pytest.approx(100 / 3)
    assert report["active_filters"]["reporting_scope"] == "exclude_cancelled"
