from __future__ import annotations

from io import BytesIO
import re
from typing import Any

from openpyxl import Workbook
from openpyxl.chart import LineChart, Reference
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter


DEEP = "234746"
CLAY = "B95538"
GOLD = "D39832"
SAND = "F3EEE5"
MUTED = "756F66"
WHITE = "FFFFFF"
LIGHT_LINE = "E1D8CA"
ILLEGAL_EXCEL_CHARACTERS = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F]")


def export_travel_report(report: dict[str, Any]) -> bytes:
    workbook = _workbook()
    summary = workbook.active
    summary.title = "Executive Summary"
    _title(summary, report["title"], report["subtitle"])
    row = 4
    summary.cell(row, 1, "Key metric")
    summary.cell(row, 2, "Value")
    _header(summary, row, 1, 2)
    for card in report["cards"]:
        row += 1
        _set(summary, row, 1, card["label"])
        cell = _set(summary, row, 2, card["value"])
        _number_format(cell, card["format"])
    if report.get("alerts"):
        row += 2
        summary.cell(row, 1, "Alerts")
        _section(summary, row, 1, 2)
        for alert in report["alerts"]:
            row += 1
            _set(summary, row, 1, alert["label"])
            _set(summary, row, 2, alert["value"])
    active = report.get("active_filters", {})
    row += 2
    summary.cell(row, 1, "Applied filters")
    _section(summary, row, 1, 2)
    for label, key in (("From", "start_date"), ("To", "end_date"), ("Status", "status")):
        row += 1
        summary.cell(row, 1, label)
        _set(summary, row, 2, active.get(key) or "All")
    rules = report.get("business_rules", {})
    if report.get("analysis_mode") not in {"crm", "marketing", "service", "supplier", "workforce", "inventory", "pricing", "payments", "banking", "budget", "reputation", "loyalty"}:
        for label, value in (
            ("Management scope", rules.get("reporting_scope", "all").replace("_", " ").title()),
            ("Profit definition", rules.get("profit_definition", "mapped_net_profit").replace("_", " ").title()),
            ("Conversion definition", rules.get("conversion_definition", "confirmed_bookings_over_all_rows").replace("_", " ").title()),
        ):
            row += 1
            summary.cell(row, 1, label)
            _set(summary, row, 2, value)
    _finish(summary, {1: 28, 2: 22})

    trend = report.get("trend")
    if trend:
        _result_sheet(workbook, "Performance Trend", trend["result"], chart_title=trend["title"])
    for index, ranking in enumerate(report.get("rankings", []), 1):
        name = _sheet_name(ranking["title"], index)
        _result_sheet(workbook, name, ranking["result"], value_format=ranking.get("format"))
    return _save(workbook)


def export_financial_report(report: dict[str, Any]) -> bytes:
    workbook = _workbook()
    summary = workbook.active
    summary.title = "Executive Summary"
    _title(summary, report["title"], report["subtitle"])
    quality = report["data_quality"]
    summary.cell(4, 1, "Data quality")
    summary.cell(4, 2, f'{quality["score"]}/100 · {quality["status"]}')
    _section(summary, 4, 1, 2)
    row = 6
    summary.cell(row, 1, "Latest-period metric")
    summary.cell(row, 2, report["periods"][-1])
    _header(summary, row, 1, 2)
    formats = {
        "gross_margin": "percent", "current_ratio": "ratio", "quick_ratio": "ratio",
        "cash_conversion_cycle": "number", "interest_coverage": "ratio",
    }
    for key, value in report["latest"].items():
        row += 1
        summary.cell(row, 1, key.replace("_", " ").title())
        cell = summary.cell(row, 2, value)
        _number_format(cell, formats.get(key, "currency"))
    row += 2
    summary.cell(row, 1, "Diagnostic")
    summary.cell(row, 2, "Assessment")
    _header(summary, row, 1, 2)
    for item in report.get("diagnostics", []):
        row += 1
        _set(summary, row, 1, item["title"])
        _set(summary, row, 2, item["message"])
    _finish(summary, {1: 30, 2: 68})

    series = report["series"]
    columns = ["Period", "Revenue", "Gross profit", "Operating profit", "Net income", "Operating cash flow"]
    keys = ["period", "revenue", "gross_profit", "operating_profit", "net_income", "operating_cash_flow"]
    result = {"columns": columns, "rows": [[row.get(key) for key in keys] for row in series]}
    _result_sheet(workbook, "Profitability Trend", result, chart_title="Profitability trend")

    reconciliation = workbook.create_sheet("Reconciliation")
    _title(reconciliation, "Statement reconciliation", "Checks produced from the mapped financial lines")
    row = 4
    for check in report.get("reconciliation", []):
        reconciliation.cell(row, 1, check["title"])
        reconciliation.cell(row, 2, check["status"].replace("_", " ").title())
        _section(reconciliation, row, 1, max(2, len(check["columns"])))
        row += 1
        for col, value in enumerate(check["columns"], 1):
            _set(reconciliation, row, col, value)
        _header(reconciliation, row, 1, len(check["columns"]))
        for values in check["rows"]:
            row += 1
            for col, value in enumerate(values, 1):
                _set(reconciliation, row, col, value)
        row += 2
    _finish(reconciliation)

    if report.get("disclosure_flags"):
        disclosure_result = {
            "columns": ["Category", "Source sheet", "Disclosure"],
            "rows": [[item["category"], item["sheet"], item["text"]] for item in report["disclosure_flags"]],
        }
        _result_sheet(workbook, "Disclosure Flags", disclosure_result)

    if report.get("benchmark_comparisons"):
        benchmark_result = {
            "columns": ["Metric", "Company", "Benchmark", "Peer value", "Variance", "Assessment", "Company period", "Benchmark period", "Industry", "Source", "Formula", "Unit", "Favorable direction", "Comparability", "Comparability notes", "Source sheet"],
            "rows": [[item["label"], item["actual"], item["benchmark"], item["value"], item["variance"], "Favorable" if item["favorable"] else "Unfavorable", item["company_period"], item.get("period"), item.get("industry"), item.get("source"), item["methodology"]["formula"], item["methodology"]["unit"], item["methodology"]["direction"], item["comparability"], "; ".join(item["comparability_issues"]), item["sheet"]] for item in report["benchmark_comparisons"]],
        }
        _result_sheet(workbook, "Peer Benchmarks", benchmark_result)

    mapping = workbook.create_sheet("Line Mapping")
    _title(mapping, "Verified line mapping", "Source lines used for each financial metric")
    mapping.append([])
    mapping.append(["Metric", "Statement", "Source line"])
    _header(mapping, 4, 1, 3)
    for metric, source in report.get("metric_mapping", {}).items():
        row = mapping.max_row + 1
        _set(mapping, row, 1, metric.replace("_", " ").title())
        _set(mapping, row, 2, source["statement"].title())
        _set(mapping, row, 3, source["line"])
    _finish(mapping, {1: 30, 2: 18, 3: 42})
    return _save(workbook)


def _workbook() -> Workbook:
    workbook = Workbook()
    workbook.calculation.fullCalcOnLoad = True
    return workbook


def _title(sheet, title: str, subtitle: str) -> None:
    sheet.merge_cells("A1:F1")
    sheet["A1"] = title
    sheet["A1"].font = Font(name="Georgia", size=20, bold=True, color=DEEP)
    sheet.merge_cells("A2:F2")
    sheet["A2"] = subtitle
    sheet["A2"].font = Font(size=10, color=MUTED)


def _header(sheet, row: int, start: int, end: int) -> None:
    for cell in sheet.iter_cols(min_col=start, max_col=end, min_row=row, max_row=row):
        cell[0].fill = PatternFill("solid", fgColor=DEEP)
        cell[0].font = Font(bold=True, color=WHITE)
        cell[0].alignment = Alignment(vertical="center")
    sheet.row_dimensions[row].height = 24


def _section(sheet, row: int, start: int, end: int) -> None:
    for col in range(start, end + 1):
        cell = sheet.cell(row, col)
        cell.fill = PatternFill("solid", fgColor=SAND)
        cell.font = Font(bold=True, color=DEEP)


def _number_format(cell, value_format: str | None) -> None:
    if value_format == "currency":
        cell.number_format = '$#,##0;[Red]-$#,##0'
    elif value_format == "percent":
        cell.number_format = '0.0"%"'
    elif value_format == "ratio":
        cell.number_format = '0.00"x"'
    elif value_format == "number":
        cell.number_format = "#,##0.0"
    else:
        cell.number_format = "#,##0"


def _result_sheet(workbook: Workbook, name: str, result: dict[str, Any],
                  value_format: str | None = None, chart_title: str | None = None) -> None:
    sheet = workbook.create_sheet(name[:31])
    _title(sheet, chart_title or name, f'{result.get("row_count", len(result["rows"]))} verified rows')
    for col, value in enumerate(result["columns"], 1):
        _set(sheet, 4, col, value)
    _header(sheet, 4, 1, len(result["columns"]))
    for row_index, values in enumerate(result["rows"], 5):
        for col, value in enumerate(values, 1):
            cell = _set(sheet, row_index, col, value)
            if col > 1 and isinstance(value, (int, float)):
                _number_format(cell, value_format or "currency")
    if chart_title and result["rows"] and len(result["columns"]) > 1:
        chart = LineChart()
        chart.title = chart_title
        chart.style = 13
        chart.height = 8
        chart.width = 16
        data = Reference(sheet, min_col=2, max_col=len(result["columns"]), min_row=4, max_row=4 + len(result["rows"]))
        categories = Reference(sheet, min_col=1, min_row=5, max_row=4 + len(result["rows"]))
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(categories)
        chart.y_axis.numFmt = "$#,##0"
        sheet.add_chart(chart, f"{get_column_letter(len(result['columns']) + 2)}4")
    _finish(sheet)


def _finish(sheet, widths: dict[int, float] | None = None) -> None:
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "A5"
    sheet.auto_filter.ref = sheet.dimensions
    thin = Side(style="thin", color=LIGHT_LINE)
    for row in sheet.iter_rows(min_row=5):
        for cell in row:
            if cell.value is not None:
                cell.border = Border(bottom=thin)
                cell.alignment = Alignment(vertical="top", wrap_text=True)
    for col in range(1, sheet.max_column + 1):
        if widths and col in widths:
            width = widths[col]
        else:
            values = [str(sheet.cell(row, col).value or "") for row in range(1, sheet.max_row + 1)]
            width = min(38, max(12, max(map(len, values), default=10) + 2))
        sheet.column_dimensions[get_column_letter(col)].width = width
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_view.zoomScale = 90


def _sheet_name(title: str, index: int) -> str:
    cleaned = "".join(character for character in title if character not in "[]:*?/\\")
    return (cleaned or f"Ranking {index}")[:31]


def _set(sheet, row: int, column: int, value: Any):
    cell = sheet.cell(row, column)
    cell.value = _safe_excel_value(value)
    return cell


def _safe_excel_value(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    cleaned = ILLEGAL_EXCEL_CHARACTERS.sub("", value)[:32767]
    if cleaned.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + cleaned
    return cleaned


def _save(workbook: Workbook) -> bytes:
    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()
