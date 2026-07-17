from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import Any

import pandas as pd

from .domain import normalize


STATEMENT_HINTS = {
    "income": ("income statement", "profit and loss", "p&l", "income"),
    "balance": ("balance sheet", "financial position", "balance"),
    "cashflow": ("cash flow", "cashflow", "cash flows"),
}

LINE_ALIASES = {
    "revenue": ("revenue", "net sales", "sales"),
    "cogs": ("cost of goods sold", "cost of sales", "cogs"),
    "gross_profit": ("gross profit",),
    "operating_profit": ("operating profit", "operating income", "ebit"),
    "ebitda": ("ebitda",),
    "interest_expense": ("interest expense", "finance costs", "finance cost"),
    "net_income": ("net income", "net profit", "profit after tax"),
    "sga": ("selling general and administrative", "sg&a", "sga"),
    "cash": ("cash and cash equivalents", "cash"),
    "receivables": ("accounts receivable", "trade receivables", "receivables"),
    "inventory": ("inventory", "inventories"),
    "payables": ("accounts payable", "trade payables", "payables"),
    "current_assets": ("total current assets", "current assets"),
    "current_liabilities": ("total current liabilities", "current liabilities"),
    "debt": ("total debt", "borrowings", "interest bearing debt"),
    "goodwill": ("goodwill",),
    "intangibles": ("intangible assets", "intangibles"),
    "total_assets": ("total assets",),
    "total_liabilities_equity": ("total liabilities and equity", "total liabilities & equity", "liabilities and shareholders equity"),
    "retained_earnings": ("retained earnings", "accumulated earnings"),
    "dividends": ("dividends paid", "dividends"),
    "operating_cash_flow": ("cash from operating activities", "operating cash flow", "net cash from operations"),
    "financing_cash_flow": ("cash from financing activities", "financing cash flow"),
    "net_cash_change": ("net change in cash", "net increase in cash", "net decrease in cash", "change in cash"),
}

CRITICAL_METRICS = (
    "revenue", "cogs", "operating_profit", "net_income", "cash",
    "receivables", "inventory", "payables", "current_assets",
    "current_liabilities", "debt", "operating_cash_flow",
)

BENCHMARK_METRICS = {
    "gross margin": "gross_margin",
    "current ratio": "current_ratio",
    "quick ratio": "quick_ratio",
    "net debt ebitda": "net_debt_to_ebitda",
    "net debt / ebitda": "net_debt_to_ebitda",
    "net debt to ebitda": "net_debt_to_ebitda",
    "interest coverage": "interest_coverage",
    "cash conversion cycle": "cash_conversion_cycle",
    "soft asset ratio": "soft_asset_ratio",
    "goodwill and intangibles ratio": "soft_asset_ratio",
}

BENCHMARK_METHODS = {
    "gross_margin": {
        "formula": "(Revenue - cost of goods sold) / revenue x 100",
        "unit": "%", "direction": "Higher is favorable",
    },
    "current_ratio": {
        "formula": "Current assets / current liabilities",
        "unit": "x", "direction": "Higher is favorable",
    },
    "quick_ratio": {
        "formula": "(Current assets - inventory) / current liabilities",
        "unit": "x", "direction": "Higher is favorable",
    },
    "net_debt_to_ebitda": {
        "formula": "(Total debt - cash) / EBITDA",
        "unit": "x", "direction": "Lower is favorable",
    },
    "interest_coverage": {
        "formula": "Operating profit / absolute interest expense",
        "unit": "x", "direction": "Higher is favorable",
    },
    "cash_conversion_cycle": {
        "formula": "Inventory days + receivable days - payable days",
        "unit": "days", "direction": "Lower is favorable",
    },
    "soft_asset_ratio": {
        "formula": "(Goodwill + intangible assets) / total assets x 100",
        "unit": "%", "direction": "Lower is favorable",
    },
}


def _number(value: Any) -> float | None:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, str):
        cleaned = value.replace(",", "").replace("$", "").strip()
        negative = cleaned.startswith("(") and cleaned.endswith(")")
        cleaned = cleaned.strip("()")
        try:
            number = float(cleaned)
            return -number if negative else number
        except ValueError:
            return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class FinancialWorkbook:
    def __init__(self, path: str, original_name: str, delete_file: bool = True):
        suffix = Path(original_name).suffix.lower()
        if suffix not in {".xlsx", ".pdf"}:
            raise ValueError("Financial Diagnostic mode requires an XLSX workbook or text-based PDF.")
        self.path = path
        self.original_name = original_name
        self.source_type = "pdf" if suffix == ".pdf" else "xlsx"
        self.delete_file = delete_file
        self.statements: dict[str, dict[str, dict[str, float]]] = {}
        self.sheet_names: dict[str, str] = {}
        self.periods: list[str] = []
        self.metric_mapping: dict[str, tuple[str, str]] = {}
        self.duplicate_lines: list[dict[str, str]] = []
        self.disclosures: list[dict[str, str]] = []
        self.benchmarks: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if self.source_type == "pdf":
            self._load_pdf()
            return
        sheets = pd.read_excel(self.path, sheet_name=None, engine="openpyxl")
        for sheet_name, frame in sheets.items():
            kind = self._statement_kind(sheet_name)
            if not kind:
                normalized_sheet = normalize(sheet_name)
                if any(term in normalized_sheet for term in ("benchmark", "peer")):
                    self._load_benchmarks(sheet_name, frame)
                elif any(term in normalized_sheet for term in ("note", "disclosure", "policy", "management commentary")):
                    self._load_disclosures(sheet_name, frame)
                continue
            if frame.empty or len(frame.columns) < 2:
                continue
            label_column = frame.columns[0]
            values: dict[str, dict[str, float]] = {}
            for _, row in frame.iterrows():
                label = normalize(str(row[label_column]))
                if not label or label == "nan":
                    continue
                period_values = {}
                for column in frame.columns[1:]:
                    value = _number(row[column])
                    if value is not None:
                        period_values[str(column)] = value
                if period_values:
                    if label in values:
                        self.duplicate_lines.append({"statement": kind, "line": label, "sheet": sheet_name})
                    values[label] = period_values
            if values:
                self.statements[kind] = values
                self.sheet_names[kind] = sheet_name
        missing = [name for name in ("income", "balance", "cashflow") if name not in self.statements]
        if missing:
            readable = ", ".join(missing)
            raise ValueError(f"Could not identify required statement sheets: {readable}.")
        all_periods = {period for statement in self.statements.values() for row in statement.values() for period in row}
        self.periods = sorted(all_periods)
        if len(self.periods) < 2:
            raise ValueError("Financial mode requires at least two reporting periods.")
        self.metric_mapping = self._infer_metric_mapping()

    def _load_pdf(self) -> None:
        try:
            import pdfplumber
        except ImportError as exc:
            raise ValueError("PDF extraction is unavailable because pdfplumber is not installed.") from exc
        extracted_text = 0
        try:
            with pdfplumber.open(self.path) as document:
                if not document.pages:
                    raise ValueError("The PDF has no pages.")
                if len(document.pages) > 100:
                    raise ValueError("Financial PDFs are limited to 100 pages.")
                for page_number, page in enumerate(document.pages, start=1):
                    text = (page.extract_text() or "").strip()
                    extracted_text += len(text)
                    kind = self._statement_kind(text[:1000])
                    if kind:
                        self.sheet_names.setdefault(kind, f"PDF pages {page_number}")
                        parsed = False
                        for table in page.extract_tables() or []:
                            parsed = self._load_pdf_table(kind, table, page_number) or parsed
                        if not parsed:
                            self._load_pdf_lines(kind, text, page_number)
                    elif any(term in normalize(text[:1000]) for term in ("note", "disclosure", "accounting policy")):
                        for line in text.splitlines()[:200]:
                            line = line.strip()
                            if line:
                                self.disclosures.append({"sheet": f"PDF page {page_number}", "text": line[:1000]})
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"The PDF could not be parsed safely: {exc}") from exc
        if extracted_text < 40:
            raise ValueError("This PDF appears to be scanned or image-only. OCR extraction is not enabled; upload a text-based PDF or XLSX workbook.")
        missing = [name for name in ("income", "balance", "cashflow") if name not in self.statements]
        if missing:
            raise ValueError(
                "Could not identify required statements in the PDF: " + ", ".join(missing) +
                ". Use separate clearly titled Income Statement, Balance Sheet, and Cash Flow pages."
            )
        all_periods = {period for statement in self.statements.values() for row in statement.values() for period in row}
        self.periods = sorted(all_periods)
        if len(self.periods) < 2:
            raise ValueError("Financial PDF mode requires at least two recognizable reporting periods.")
        self.metric_mapping = self._infer_metric_mapping()

    @staticmethod
    def _pdf_period(value: Any) -> str | None:
        text = " ".join(str(value or "").split())
        years = re.findall(r"(?:19|20)\d{2}", text)
        if years:
            return years[-1]
        return None

    def _load_pdf_table(self, kind: str, table: list[list[Any]], page_number: int) -> bool:
        rows = [[" ".join(str(cell or "").split()) for cell in row] for row in table if row]
        header_index = -1
        period_columns: dict[int, str] = {}
        for index, row in enumerate(rows[:12]):
            candidates = {column: self._pdf_period(value) for column, value in enumerate(row)}
            candidates = {column: period for column, period in candidates.items() if period}
            if len(candidates) >= 2:
                header_index, period_columns = index, candidates
                break
        if header_index < 0:
            return False
        target = self.statements.setdefault(kind, {})
        loaded = False
        first_value_column = min(period_columns)
        for row in rows[header_index + 1:]:
            label = normalize(" ".join(value for value in row[:first_value_column] if value))
            if not label or self._pdf_period(label):
                continue
            values = {}
            for column, period in period_columns.items():
                if column < len(row):
                    value = _number(row[column])
                    if value is not None:
                        values[period] = value
            if values:
                if label in target:
                    self.duplicate_lines.append({"statement": kind, "line": label, "sheet": f"PDF page {page_number}"})
                    target[label].update(values)
                else:
                    target[label] = values
                loaded = True
        return loaded

    def _load_pdf_lines(self, kind: str, text: str, page_number: int) -> bool:
        lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
        header_index = -1
        periods: list[str] = []
        for index, line in enumerate(lines[:20]):
            periods = re.findall(r"(?:19|20)\d{2}", line)
            if len(periods) >= 2:
                header_index = index
                break
        if header_index < 0:
            return False
        target = self.statements.setdefault(kind, {})
        loaded = False
        number_pattern = re.compile(r"(?:\(?[-+$]?\d[\d,]*(?:\.\d+)?\)?|—|-)\s*$")
        for line in lines[header_index + 1:]:
            remaining = line
            raw_values = []
            for _ in periods[::-1]:
                match = number_pattern.search(remaining)
                if not match:
                    raw_values = []
                    break
                raw_values.append(match.group(0).strip())
                remaining = remaining[:match.start()].rstrip()
            if not raw_values:
                continue
            label = normalize(remaining)
            values = {}
            for period, raw in zip(periods, reversed(raw_values)):
                value = _number(raw)
                if value is not None:
                    values[period] = value
            if label and values:
                if label in target:
                    self.duplicate_lines.append({"statement": kind, "line": label, "sheet": f"PDF page {page_number}"})
                    target[label].update(values)
                else:
                    target[label] = values
                loaded = True
        return loaded

    def _load_disclosures(self, sheet_name: str, frame: pd.DataFrame) -> None:
        for _, row in frame.iterrows():
            values = []
            for value in row.tolist():
                if value is not None and not pd.isna(value):
                    text = str(value).strip()
                    if text and text.lower() != "nan":
                        values.append(text)
            if values:
                self.disclosures.append({"sheet": sheet_name, "text": " | ".join(values)[:1000]})

    def _load_benchmarks(self, sheet_name: str, frame: pd.DataFrame) -> None:
        if frame.empty or len(frame.columns) < 2:
            return
        metric_column = frame.columns[0]
        metadata_columns = {
            normalize(str(column)): column for column in frame.columns[1:]
            if normalize(str(column)) in {"period", "benchmark period", "industry", "sector", "source", "source url"}
        }
        for _, row in frame.iterrows():
            raw_metric = normalize(str(row[metric_column]))
            metric = BENCHMARK_METRICS.get(raw_metric)
            if not metric:
                continue
            metadata = {
                "period": self._text_value(row.get(metadata_columns.get("period", metadata_columns.get("benchmark period")))) if ("period" in metadata_columns or "benchmark period" in metadata_columns) else None,
                "industry": self._text_value(row.get(metadata_columns.get("industry", metadata_columns.get("sector")))) if ("industry" in metadata_columns or "sector" in metadata_columns) else None,
                "source": self._text_value(row.get(metadata_columns.get("source", metadata_columns.get("source url")))) if ("source" in metadata_columns or "source url" in metadata_columns) else None,
            }
            for column in frame.columns[1:]:
                if column in metadata_columns.values():
                    continue
                value = _number(row[column])
                if value is not None:
                    if metric in {"gross_margin", "soft_asset_ratio"} and abs(value) <= 1:
                        value *= 100
                    self.benchmarks.append({
                        "metric": metric, "benchmark": str(column), "value": value,
                        "sheet": sheet_name, **metadata,
                    })

    @staticmethod
    def _text_value(value: Any) -> str | None:
        if value is None or pd.isna(value):
            return None
        if isinstance(value, (int, float)) and float(value).is_integer():
            return str(int(value))
        text = str(value).strip()
        return text if text and text.lower() != "nan" else None

    @staticmethod
    def _statement_kind(sheet_name: str) -> str | None:
        name = normalize(sheet_name)
        return next((kind for kind, hints in STATEMENT_HINTS.items() if any(hint in name for hint in hints)), None)

    def _metric(self, key: str, period: str) -> float | None:
        mapped = self.metric_mapping.get(key)
        if mapped:
            return self.statements[mapped[0]].get(mapped[1], {}).get(period)
        aliases = tuple(normalize(alias) for alias in LINE_ALIASES[key])
        for statement in self.statements.values():
            exact = next((values for label, values in statement.items() if label in aliases), None)
            if exact and period in exact:
                return exact[period]
        return None

    def _infer_metric_mapping(self) -> dict[str, tuple[str, str]]:
        mapping = {}
        for key, raw_aliases in LINE_ALIASES.items():
            aliases = tuple(normalize(alias) for alias in raw_aliases)
            for kind, statement in self.statements.items():
                label = next((line for line in statement if line in aliases), None)
                if label:
                    mapping[key] = (kind, label)
                    break
        return mapping

    def set_mapping(self, mapping: dict[str, dict[str, str]]) -> None:
        validated: dict[str, tuple[str, str]] = {}
        for key, target in mapping.items():
            if key not in LINE_ALIASES:
                raise ValueError(f"Unknown financial metric: {key}")
            if not isinstance(target, dict) or "statement" not in target or "line" not in target:
                raise ValueError(f"Invalid mapping for {key}.")
            statement, line = target["statement"], normalize(target["line"])
            if statement not in self.statements or line not in self.statements[statement]:
                raise ValueError(f"Unknown financial statement line for {key}.")
            validated[key] = (statement, line)
        self.metric_mapping = validated

    def mapping_payload(self) -> dict[str, dict[str, str]]:
        return {key: {"statement": statement, "line": line} for key, (statement, line) in self.metric_mapping.items()}

    @staticmethod
    def _ratio(numerator: float | None, denominator: float | None, multiplier: float = 1) -> float | None:
        if numerator is None or denominator in (None, 0):
            return None
        return numerator / denominator * multiplier

    def profile(self) -> dict[str, Any]:
        return {
            "filename": self.original_name,
            "analysis_mode": "financial",
            "source_type": self.source_type,
            "sheets": self.sheet_names,
            "periods": self.periods,
            "recognized_lines": {kind: len(lines) for kind, lines in self.statements.items()},
            "metric_mapping": self.mapping_payload(),
            "available_lines": {kind: list(lines) for kind, lines in self.statements.items()},
            "metric_keys": list(LINE_ALIASES),
            "disclosure_count": len(self.disclosures),
            "benchmark_count": len(self.benchmarks),
        }

    def report(self) -> dict[str, Any]:
        series = []
        for period in self.periods:
            revenue = self._metric("revenue", period)
            cogs = self._metric("cogs", period)
            gross_profit = self._metric("gross_profit", period)
            if gross_profit is None and revenue is not None and cogs is not None:
                gross_profit = revenue - abs(cogs)
            operating_profit = self._metric("operating_profit", period)
            net_income = self._metric("net_income", period)
            cfo = self._metric("operating_cash_flow", period)
            inventory = self._metric("inventory", period)
            receivables = self._metric("receivables", period)
            payables = self._metric("payables", period)
            current_assets = self._metric("current_assets", period)
            current_liabilities = self._metric("current_liabilities", period)
            cash = self._metric("cash", period)
            debt = self._metric("debt", period)
            ebitda = self._metric("ebitda", period)
            interest = self._metric("interest_expense", period)
            sga = self._metric("sga", period)
            financing_cash_flow = self._metric("financing_cash_flow", period)
            assets = self._metric("total_assets", period)
            soft_assets = sum(value or 0 for value in (self._metric("goodwill", period), self._metric("intangibles", period)))
            days_inventory = self._ratio(inventory, abs(cogs) if cogs else None, 365)
            days_receivable = self._ratio(receivables, revenue, 365)
            days_payable = self._ratio(payables, abs(cogs) if cogs else None, 365)
            series.append({
                "period": period, "revenue": revenue, "gross_profit": gross_profit,
                "gross_margin": self._ratio(gross_profit, revenue, 100),
                "operating_profit": operating_profit, "net_income": net_income,
                "operating_cash_flow": cfo, "cash_conversion_gap": None if net_income is None or cfo is None else cfo - net_income,
                "financing_cash_flow": financing_cash_flow, "sga": sga,
                "sga_to_gross_profit": self._ratio(abs(sga) if sga is not None else None, gross_profit, 100),
                "cash_conversion_cycle": None if None in (days_inventory, days_receivable, days_payable) else days_inventory + days_receivable - days_payable,
                "current_ratio": self._ratio(current_assets, current_liabilities),
                "quick_ratio": self._ratio(None if current_assets is None or inventory is None else current_assets - inventory, current_liabilities),
                "net_debt_to_ebitda": self._ratio(None if debt is None or cash is None else debt - cash, ebitda),
                "interest_coverage": self._ratio(operating_profit, abs(interest) if interest else None),
                "soft_asset_ratio": self._ratio(soft_assets, assets, 100),
            })
        latest = series[-1]
        diagnostics = self._diagnostics(series)
        reconciliation = self._reconciliation(series)
        disclosure_flags = self._disclosure_flags()
        benchmark_comparisons = self._benchmark_comparisons(latest)
        benchmark_quality = self._benchmark_quality()
        return {
            "title": "Financial diagnostic",
            "subtitle": f"{len(self.periods)} periods across three financial statements",
            "periods": self.periods, "latest": latest, "series": series,
            "diagnostics": diagnostics, "recognized_sheets": self.sheet_names,
            "metric_mapping": self.mapping_payload(),
            "available_lines": {kind: list(lines) for kind, lines in self.statements.items()},
            "metric_keys": list(LINE_ALIASES),
            "reconciliation": reconciliation,
            "disclosure_flags": disclosure_flags,
            "disclosure_count": len(self.disclosures),
            "benchmark_comparisons": benchmark_comparisons,
            "benchmark_quality": benchmark_quality,
            "data_quality": self._data_quality(reconciliation),
        }

    def _benchmark_comparisons(self, latest: dict[str, Any]) -> list[dict[str, Any]]:
        lower_is_better = {"net_debt_to_ebitda", "cash_conversion_cycle", "soft_asset_ratio"}
        comparisons = []
        for item in self.benchmarks:
            actual = latest.get(item["metric"])
            if actual is None:
                continue
            variance = actual - item["value"]
            favorable = variance <= 0 if item["metric"] in lower_is_better else variance >= 0
            comparability_issues = []
            if not item.get("period"):
                comparability_issues.append("Benchmark period is missing")
            elif item["period"] != latest["period"]:
                comparability_issues.append(f"Benchmark period {item['period']} differs from company period {latest['period']}")
            if not item.get("industry"):
                comparability_issues.append("Industry or sector is missing")
            if not item.get("source"):
                comparability_issues.append("Source reference is missing")
            comparisons.append({
                **item, "actual": actual, "variance": variance, "favorable": favorable,
                "label": item["metric"].replace("_", " ").title(),
                "company_period": latest["period"],
                "methodology": BENCHMARK_METHODS[item["metric"]],
                "comparability": "Comparable" if not comparability_issues else "Needs review",
                "comparability_issues": comparability_issues,
            })
        return comparisons

    def _benchmark_quality(self) -> dict[str, Any]:
        if not self.benchmarks:
            return {"status": "Not provided", "issues": []}
        issues = []
        latest = self.periods[-1]
        missing_period = sum(not item.get("period") for item in self.benchmarks)
        stale_period = sum(bool(item.get("period")) and item["period"] != latest for item in self.benchmarks)
        missing_industry = sum(not item.get("industry") for item in self.benchmarks)
        missing_source = sum(not item.get("source") for item in self.benchmarks)
        for title, count, message in (
            ("Missing benchmark period", missing_period, "comparison(s) have no benchmark period"),
            ("Benchmark period differs", stale_period, f"comparison(s) do not match latest company period {latest}"),
            ("Missing industry", missing_industry, "comparison(s) have no industry or sector"),
            ("Missing source", missing_source, "comparison(s) have no source reference"),
        ):
            if count:
                issues.append({"title": title, "message": f"{count} {message}"})
        return {"status": "Ready" if not issues else "Needs review", "issues": issues}

    def _disclosure_flags(self) -> list[dict[str, str]]:
        categories = {
            "One-off or exceptional item": ("one off", "one-off", "non recurring", "exceptional", "restructuring", "impairment"),
            "Accounting or classification change": ("accounting policy", "reclassif", "restated", "adoption of", "change in estimate"),
            "Related-party disclosure": ("related party", "related-party"),
        }
        flags = []
        for disclosure in self.disclosures:
            normalized = normalize(disclosure["text"])
            for category, keywords in categories.items():
                if any(keyword in normalized for keyword in keywords):
                    flags.append({"category": category, **disclosure})
        return flags

    def _data_quality(self, reconciliation: list[dict[str, Any]]) -> dict[str, Any]:
        issues: list[dict[str, str]] = []
        deductions = 0

        missing_metrics = [key for key in CRITICAL_METRICS if key not in self.metric_mapping]
        if missing_metrics:
            deductions += min(35, len(missing_metrics) * 4)
            issues.append({
                "level": "error", "title": "Missing critical mappings",
                "message": ", ".join(key.replace("_", " ") for key in missing_metrics),
            })

        if self.duplicate_lines:
            deductions += min(20, len(self.duplicate_lines) * 5)
            names = ", ".join(f"{item['statement']}: {item['line']}" for item in self.duplicate_lines)
            issues.append({"level": "error", "title": "Duplicate statement lines", "message": names})

        statement_periods = {
            kind: {period for values in statement.values() for period in values}
            for kind, statement in self.statements.items()
        }
        misaligned = [kind for kind, periods in statement_periods.items() if periods != set(self.periods)]
        if misaligned:
            deductions += 15
            issues.append({
                "level": "error", "title": "Statement periods do not align",
                "message": "Incomplete periods in: " + ", ".join(misaligned),
            })

        missing_values = []
        for key, (statement, line) in self.metric_mapping.items():
            absent = [period for period in self.periods if period not in self.statements[statement][line]]
            if absent:
                missing_values.append(f"{key.replace('_', ' ')} ({', '.join(absent)})")
        if missing_values:
            deductions += min(20, len(missing_values) * 4)
            issues.append({"level": "warning", "title": "Mapped lines have missing values", "message": "; ".join(missing_values)})

        sign_problems = []
        for key in ("revenue", "cash", "receivables", "inventory", "payables", "current_assets", "current_liabilities", "total_assets"):
            if key in self.metric_mapping:
                bad_periods = [period for period in self.periods if (self._metric(key, period) or 0) < 0]
                if bad_periods:
                    sign_problems.append(f"{key.replace('_', ' ')} ({', '.join(bad_periods)})")
        if sign_problems:
            deductions += min(15, len(sign_problems) * 5)
            issues.append({"level": "warning", "title": "Unexpected negative balances", "message": "; ".join(sign_problems)})

        failed = [check["title"] for check in reconciliation if check["status"] == "failed"]
        not_tested = [check["title"] for check in reconciliation if check["status"] == "not_tested"]
        if failed:
            deductions += min(30, len(failed) * 12)
            issues.append({"level": "error", "title": "Reconciliation failures", "message": ", ".join(failed)})
        if not_tested:
            deductions += min(15, len(not_tested) * 5)
            issues.append({"level": "warning", "title": "Reconciliations not testable", "message": ", ".join(not_tested)})

        score = max(0, 100 - deductions)
        if not issues:
            issues.append({"level": "positive", "title": "No material quality issues detected", "message": "All required mappings, periods, signs, and reconciliations passed."})
        status = "Ready" if score >= 85 else ("Needs review" if score >= 60 else "Not reliable")
        return {"score": score, "status": status, "issues": issues}

    def _reconciliation(self, series: list[dict[str, Any]]) -> list[dict[str, Any]]:
        checks: list[dict[str, Any]] = []
        tolerance = 0.01
        balance_rows = []
        for period in self.periods:
            assets = self._metric("total_assets", period)
            liabilities_equity = self._metric("total_liabilities_equity", period)
            if assets is not None and liabilities_equity is not None:
                balance_rows.append([period, assets, liabilities_equity, assets - liabilities_equity])
        checks.append(self._reconciliation_check(
            "Balance sheet balances", balance_rows,
            "Total assets and total liabilities & equity are required.",
            all(abs(row[3]) <= tolerance * max(abs(row[1]), 1) for row in balance_rows) if balance_rows else None,
            ["Period", "Total assets", "Liabilities & equity", "Difference"],
        ))

        cash_rows = []
        for index in range(1, len(self.periods)):
            period, previous_period = self.periods[index], self.periods[index - 1]
            current_cash, previous_cash = self._metric("cash", period), self._metric("cash", previous_period)
            reported_change = self._metric("net_cash_change", period)
            if None not in (current_cash, previous_cash, reported_change):
                actual_change = current_cash - previous_cash
                cash_rows.append([period, actual_change, reported_change, actual_change - reported_change])
        checks.append(self._reconciliation_check(
            "Cash movement reconciles", cash_rows,
            "Cash balances and a net-change-in-cash line are required.",
            all(abs(row[3]) <= tolerance * max(abs(row[1]), 1) for row in cash_rows) if cash_rows else None,
            ["Period", "Balance-sheet change", "Cash-flow change", "Difference"],
        ))

        retained_rows = []
        for index in range(1, len(self.periods)):
            period, previous_period = self.periods[index], self.periods[index - 1]
            current_re, previous_re = self._metric("retained_earnings", period), self._metric("retained_earnings", previous_period)
            net_income, dividends = self._metric("net_income", period), self._metric("dividends", period)
            if None not in (current_re, previous_re, net_income, dividends):
                actual_change = current_re - previous_re
                expected_change = net_income - abs(dividends)
                retained_rows.append([period, actual_change, expected_change, actual_change - expected_change])
        checks.append(self._reconciliation_check(
            "Retained earnings rolls forward", retained_rows,
            "Retained earnings, net income, and dividends are required.",
            all(abs(row[3]) <= tolerance * max(abs(row[1]), 1) for row in retained_rows) if retained_rows else None,
            ["Period", "Actual change", "Income less dividends", "Difference"],
        ))
        return checks

    @staticmethod
    def _reconciliation_check(title, rows, missing_message, passed, columns):
        status = "not_tested" if passed is None else ("passed" if passed else "failed")
        message = missing_message if passed is None else ("The available periods reconcile within tolerance." if passed else "One or more periods do not reconcile.")
        return {"title": title, "status": status, "message": message, "columns": columns, "rows": rows}

    def _diagnostics(self, series: list[dict[str, Any]]) -> list[dict[str, str]]:
        latest, previous = series[-1], series[-2]
        results = []
        if latest["gross_margin"] is not None and previous["gross_margin"] is not None:
            direction = "improved" if latest["gross_margin"] >= previous["gross_margin"] else "declined"
            results.append({"level": "positive" if direction == "improved" else "warning", "title": "Gross margin", "message": f"Gross margin {direction} from {previous['gross_margin']:.1f}% to {latest['gross_margin']:.1f}%."})
        if latest["net_income"] is not None and latest["operating_cash_flow"] is not None:
            gap = latest["operating_cash_flow"] - latest["net_income"]
            results.append({"level": "warning" if gap < 0 else "positive", "title": "Profit-to-cash conversion", "message": f"Operating cash flow is {abs(gap):,.0f} {'below' if gap < 0 else 'above'} net income."})
        if latest["current_ratio"] is not None:
            results.append({"level": "warning" if latest["current_ratio"] < 1 else "positive", "title": "Short-term liquidity", "message": f"Current ratio is {latest['current_ratio']:.2f}."})
        return results

    def answer(self, question: str) -> dict[str, Any]:
        q = normalize(question)
        report = self.report()
        series = report["series"]

        if any(term in q for term in ("actually making money", "business making money", "is it profitable", "is the company profitable")):
            return self._profitability_answer(series)
        if "gross margin" in q:
            return self._series_answer(
                "Gross margin by period.", series, [("Gross margin (%)", "gross_margin")],
                "gross profit / revenue × 100", "percent",
            )
        if ("operating profit" in q or "operating income" in q) and "revenue" in q:
            return self._growth_comparison(series, "operating_profit", "Operating profit", "revenue", "Revenue")
        if "net income" in q and any(term in q for term in ("cash flow", "operating cash", "cash conversion")):
            return self._series_answer(
                "Net income compared with operating cash flow.", series,
                [("Net income", "net_income"), ("Operating cash flow", "operating_cash_flow"), ("Cash gap", "cash_conversion_gap")],
                "operating cash flow − net income", "currency",
            )
        if "cash conversion cycle" in q:
            return self._series_answer(
                "Cash conversion cycle by period.", series, [("Cash conversion cycle (days)", "cash_conversion_cycle")],
                "inventory days + receivable days − payable days", "number",
            )
        if "receivable" in q and any(term in q for term in ("sales", "revenue")):
            return self._receivables_vs_sales()
        if any(term in q for term in ("funding operations", "fund operations", "funding coming", "earnings or debt", "debt or financing", "new financing")):
            return self._funding_source(series)
        if any(term in q for term in ("cost lines", "cost leakage", "money leaking", "costs growing faster", "costs are growing faster")):
            return self._cost_leakage()
        if any(term in q for term in ("sg&a", "sga", "overhead")) and "gross profit" in q:
            return self._series_answer(
                "Overhead relative to gross profit by period.", series,
                [("SG&A", "sga"), ("Gross profit", "gross_profit"), ("SG&A / gross profit (%)", "sga_to_gross_profit")],
                "absolute SG&A / gross profit × 100", "percent",
            )
        if any(term in q for term in ("current ratio", "quick ratio", "liquid assets", "near term obligation")):
            return self._series_answer(
                "Short-term liquidity by period.", series,
                [("Current ratio", "current_ratio"), ("Quick ratio", "quick_ratio")],
                "current assets / current liabilities; (current assets − inventory) / current liabilities", "ratio",
            )
        if any(term in q for term in ("debt load", "net debt", "interest coverage", "leverage")):
            return self._series_answer(
                "Leverage and debt-service capacity by period.", series,
                [("Net debt / EBITDA", "net_debt_to_ebitda"), ("Interest coverage", "interest_coverage")],
                "(debt − cash) / EBITDA; operating profit / interest expense", "ratio",
            )
        if any(term in q for term in ("soft asset", "goodwill", "intangible")):
            return self._series_answer(
                "Goodwill and intangibles as a share of total assets.", series,
                [("Soft assets (%)", "soft_asset_ratio")], "(goodwill + intangibles) / total assets × 100", "percent",
            )
        if any(term in q for term in ("constraint", "demand margin cash", "what is hindering", "what's hindering", "whats hindering")):
            return self._constraint_synthesis(series)
        if "structural" in q and "operational" in q:
            return self._problem_type(series)
        if any(term in q for term in ("single metric", "metric should improve", "metric to improve", "unlocks the most")):
            return self._unlock_metric(series)
        if any(term in q for term in ("cash flow", "cash generation", "generating cash")):
            return self._cash_flow_strength(series)
        if "three statement" in q or "reconcile" in q:
            return self._reconciliation_answer(report["reconciliation"])
        if any(term in q for term in ("revenue concentration", "few customers", "customer concentration", "recurring revenue", "one time revenue", "one-time revenue", "volume price", "new customers")):
            return self._unsupported("This requires transaction-level revenue with customer, recurring/one-time, quantity, and price fields; the current three statements do not contain that detail.")
        if any(term in q for term in ("one off", "one-off", "reclassification", "accounting policy", "impairment", "restructuring", "related party")):
            return self._disclosure_answer(q)
        if any(term in q for term in ("industry peer", "benchmark")):
            return self._benchmark_answer(report["benchmark_comparisons"])
        return self._unsupported(
            "Try ‘How has gross margin trended?’, ‘Operating profit versus revenue growth’, "
            "‘Net income versus operating cash flow’, ‘Cash conversion cycle’, or ‘What is the main constraint?’"
        )

    def _profitability_answer(self, series):
        latest = series[-1]
        operating = latest["operating_profit"]
        net_income = latest["net_income"]
        if operating is None or net_income is None:
            summary = "Operating profit or net income is missing for the latest period."
        elif operating > 0 and net_income > 0:
            summary = f"Yes. The latest period shows operating profit of {operating:,.0f} and net income of {net_income:,.0f}."
        elif operating > 0:
            summary = f"Core operations are profitable at {operating:,.0f}, but the business reports a net loss of {abs(net_income):,.0f}."
        else:
            summary = f"No. The latest period shows an operating loss of {abs(operating):,.0f} and net income of {net_income:,.0f}."
        rows = [[row["period"], row["revenue"], row["gross_profit"], row["operating_profit"], row["net_income"]] for row in series]
        return {"summary": summary, "result": self._result(["Period", "Revenue", "Gross profit", "Operating profit", "Net income"], rows, "reported statement lines"), "chart": {"type": "line", "x": "Period", "y": "Operating profit"}, "interpretation": {"analysis_mode": "financial", "diagnosis": "profitability"}, "clarification": None}

    @staticmethod
    def _result(columns: list[str], rows: list[list[Any]], calculation: str | None = None) -> dict[str, Any]:
        return {"columns": columns, "rows": rows, "sql": calculation, "row_count": len(rows), "error": None}

    def _series_answer(self, summary: str, series: list[dict[str, Any]], metrics: list[tuple[str, str]],
                       calculation: str, value_format: str) -> dict[str, Any]:
        columns = ["Period", *(label for label, _ in metrics)]
        rows = [[row["period"], *(row[key] for _, key in metrics)] for row in series]
        chart = {"type": "line", "x": "Period", "y": metrics[0][0]} if len(series) > 1 else {"type": "none"}
        return {
            "summary": summary, "result": self._result(columns, rows, calculation), "chart": chart,
            "interpretation": {"analysis_mode": "financial", "format": value_format, "calculation": calculation},
            "clarification": None,
        }

    def _growth_comparison(self, series, first_key, first_label, second_key, second_label):
        rows = [[row["period"], row[second_key], row[first_key]] for row in series]
        latest, previous = series[-1], series[-2]
        revenue_growth = self._period_growth(previous[second_key], latest[second_key])
        profit_growth = self._period_growth(previous[first_key], latest[first_key])
        if revenue_growth is None or profit_growth is None:
            summary = "The required values are incomplete for the latest growth comparison."
        else:
            pace = "faster" if profit_growth > revenue_growth else "slower"
            summary = f"{first_label} grew {pace} than revenue in the latest period: {profit_growth:.1f}% versus {revenue_growth:.1f}%."
        return {
            "summary": summary, "result": self._result(["Period", second_label, first_label], rows, "period-over-period growth"),
            "chart": {"type": "line", "x": "Period", "y": second_label},
            "interpretation": {"analysis_mode": "financial", "comparison": "growth_rate"}, "clarification": None,
        }

    def _cash_flow_strength(self, series):
        rows = []
        for row in series:
            margin = self._ratio(row["operating_cash_flow"], row["revenue"], 100)
            rows.append([row["period"], row["operating_cash_flow"], row["net_income"], margin])
        latest, previous = series[-1], series[-2]
        cfo = latest["operating_cash_flow"]
        previous_cfo = previous["operating_cash_flow"]
        margin = self._ratio(cfo, latest["revenue"], 100)
        margin_text = f", with a {margin:.1f}% cash-flow margin" if margin is not None else ""
        gap = latest["cash_conversion_gap"]
        if cfo is None:
            summary = "Operating cash flow is not available for the latest period."
        elif cfo <= 0:
            summary = (
                f"Cash flow is weak: operating cash flow is negative at {cfo:,.0f}"
                f"{margin_text}."
            )
        elif previous_cfo is not None and cfo < previous_cfo:
            summary = (
                f"Cash generation is positive but weakening: operating cash flow fell from "
                f"{previous_cfo:,.0f} to {cfo:,.0f}{margin_text}."
            )
        else:
            summary = f"Cash generation is positive at {cfo:,.0f}{margin_text}."
        if gap is not None:
            summary += f" It is {abs(gap):,.0f} {'below' if gap < 0 else 'above'} net income."
        return {
            "summary": summary,
            "result": self._result(
                ["Period", "Operating cash flow", "Net income", "Cash-flow margin (%)"],
                rows, "operating cash flow / revenue × 100; operating cash flow − net income",
            ),
            "chart": {"type": "line", "x": "Period", "y": "Operating cash flow"},
            "interpretation": {"analysis_mode": "financial", "metric": "operating_cash_flow_strength"},
            "clarification": None,
        }

    @staticmethod
    def _period_growth(previous, latest):
        if previous in (None, 0) or latest is None:
            return None
        return (latest / previous - 1) * 100

    def _receivables_vs_sales(self):
        rows = []
        for period in self.periods:
            rows.append([period, self._metric("revenue", period), self._metric("receivables", period)])
        revenue_growth = self._period_growth(rows[-2][1], rows[-1][1])
        receivable_growth = self._period_growth(rows[-2][2], rows[-1][2])
        if revenue_growth is None or receivable_growth is None:
            summary = "Revenue or receivables are incomplete for the latest comparison."
        else:
            flag = "Receivables are growing faster than sales, which may indicate collection pressure." if receivable_growth > revenue_growth else "Receivables are not growing faster than sales in the latest period."
            summary = f"{flag} Receivables grew {receivable_growth:.1f}% versus revenue growth of {revenue_growth:.1f}%."
        return {"summary": summary, "result": self._result(["Period", "Revenue", "Receivables"], rows, "period-over-period growth"), "chart": {"type": "line", "x": "Period", "y": "Revenue"}, "interpretation": {"analysis_mode": "financial", "comparison": "receivables_vs_revenue"}, "clarification": None}

    def _funding_source(self, series):
        rows = [[row["period"], row["operating_cash_flow"], row["financing_cash_flow"]] for row in series]
        latest = series[-1]
        operating = latest["operating_cash_flow"]
        financing = latest["financing_cash_flow"]
        if operating is None or financing is None:
            summary = "Operating or financing cash flow is missing, so the funding source cannot be verified."
        elif operating > 0 and operating >= max(financing, 0):
            summary = f"Operations are the larger funding source: {operating:,.0f} of operating cash flow versus {financing:,.0f} from financing."
        elif financing > 0:
            summary = f"The latest period relies more on financing: {financing:,.0f} from financing versus {operating:,.0f} from operations."
        else:
            summary = f"Operations generated {operating:,.0f}, while financing used {abs(financing):,.0f}; the business is not currently funding operations through new financing."
        return {"summary": summary, "result": self._result(["Period", "Operating cash flow", "Financing cash flow"], rows, "cash flow statement classification"), "chart": {"type": "line", "x": "Period", "y": "Operating cash flow"}, "interpretation": {"analysis_mode": "financial", "comparison": "operations_vs_financing"}, "clarification": None}

    def _cost_leakage(self):
        revenue_previous = self._metric("revenue", self.periods[-2])
        revenue_latest = self._metric("revenue", self.periods[-1])
        revenue_growth = self._period_growth(revenue_previous, revenue_latest)
        excluded = {self.metric_mapping[key][1] for key in ("revenue", "gross_profit", "operating_profit", "ebitda", "net_income") if key in self.metric_mapping}
        rows = []
        for line, values in self.statements["income"].items():
            if line in excluded:
                continue
            previous, latest = values.get(self.periods[-2]), values.get(self.periods[-1])
            growth = self._period_growth(abs(previous) if previous is not None else None, abs(latest) if latest is not None else None)
            if growth is not None:
                rows.append([line.title(), previous, latest, growth, None if revenue_growth is None else growth - revenue_growth])
        rows.sort(key=lambda row: row[4] if row[4] is not None else -math.inf, reverse=True)
        faster = [row for row in rows if row[4] is not None and row[4] > 0]
        if revenue_growth is None:
            summary = "Revenue growth is incomplete, so cost growth cannot be benchmarked."
        elif faster:
            summary = f"{len(faster)} cost line(s) grew faster than revenue; {faster[0][0]} has the largest growth gap at {faster[0][4]:.1f} percentage points."
        else:
            summary = "No identified income-statement cost line grew faster than revenue in the latest period."
        return {"summary": summary, "result": self._result(["Cost line", self.periods[-2], self.periods[-1], "Cost growth (%)", "Growth above revenue (pp)"], rows, "absolute cost growth minus revenue growth"), "chart": {"type": "bar", "x": "Cost line", "y": "Growth above revenue (pp)"}, "interpretation": {"analysis_mode": "financial", "diagnosis": "cost_leakage"}, "clarification": None}

    def _reconciliation_answer(self, checks):
        failed = [check for check in checks if check["status"] == "failed"]
        untested = [check for check in checks if check["status"] == "not_tested"]
        if failed:
            summary = f"The statements do not fully reconcile: {len(failed)} check(s) failed."
        elif untested:
            summary = f"No tested reconciliation failed, but {len(untested)} check(s) could not be completed from the mapped lines."
        else:
            summary = "Yes. All available three-statement reconciliation checks pass within tolerance."
        rows = [[check["title"], check["status"].replace("_", " "), check["message"]] for check in checks]
        return {"summary": summary, "result": self._result(["Check", "Status", "Evidence"], rows, "statement reconciliation rules"), "chart": {"type": "none"}, "interpretation": {"analysis_mode": "financial", "diagnosis": "reconciliation"}, "clarification": None}

    def _problem_type(self, series):
        margin_changes = [current["gross_margin"] - previous["gross_margin"] for previous, current in zip(series, series[1:]) if previous["gross_margin"] is not None and current["gross_margin"] is not None]
        cash_gaps = [row["cash_conversion_gap"] for row in series if row["cash_conversion_gap"] is not None]
        persistent_margin = len(margin_changes) >= 2 and all(change < 0 for change in margin_changes[-2:])
        persistent_cash = len(cash_gaps) >= 2 and all(gap < 0 for gap in cash_gaps[-2:])
        if persistent_margin or persistent_cash:
            diagnosis = "structural signal"
            reason = "the deterioration persists across multiple periods"
        else:
            diagnosis = "operational or period-specific signal"
            reason = "the available deterioration is not consistently repeated across multiple periods"
        summary = f"The evidence currently points to a {diagnosis}: {reason}. This classification needs operating context before management action."
        rows = [["Consecutive margin declines", sum(change < 0 for change in margin_changes)], ["Periods with negative profit-to-cash gaps", sum(gap < 0 for gap in cash_gaps)]]
        return {"summary": summary, "result": self._result(["Signal", "Observed periods"], rows, "multi-period persistence test"), "chart": {"type": "none"}, "interpretation": {"analysis_mode": "financial", "diagnosis": diagnosis}, "clarification": None}

    def _unlock_metric(self, series):
        latest, previous = series[-1], series[-2]
        candidates = []
        if latest["gross_margin"] is not None and previous["gross_margin"] is not None:
            candidates.append((max(previous["gross_margin"] - latest["gross_margin"], 0), "Gross margin", f"restore the {previous['gross_margin'] - latest['gross_margin']:.1f}-point latest-period decline"))
        if latest["cash_conversion_gap"] is not None and latest["cash_conversion_gap"] < 0:
            candidates.append((abs(latest["cash_conversion_gap"]) / max(abs(latest["net_income"] or 1), 1) * 10, "Operating cash flow", f"close the {abs(latest['cash_conversion_gap']):,.0f} gap to net income"))
        if latest["cash_conversion_cycle"] is not None:
            candidates.append((max(latest["cash_conversion_cycle"], 0) / 30, "Cash conversion cycle", f"release cash currently tied up for {latest['cash_conversion_cycle']:.1f} days"))
        if not candidates:
            return self._unsupported("The mapped statements do not contain enough margin, profit-to-cash, or working-capital evidence to rank an unlock metric.")
        _, metric, reason = max(candidates, key=lambda item: item[0])
        rows = [[name, evidence] for _, name, evidence in sorted(candidates, reverse=True)]
        summary = f"The strongest quantified unlock is {metric}: {reason}. The statements cannot verify why management has not improved it; that requires targets, initiatives, and operating commentary."
        return {"summary": summary, "result": self._result(["Candidate metric", "Why it matters"], rows, "rule-based severity ranking"), "chart": {"type": "none"}, "interpretation": {"analysis_mode": "financial", "diagnosis": metric}, "clarification": None}

    def _disclosure_answer(self, question: str):
        if not self.disclosures:
            return self._unsupported("Add a Notes, Disclosures, Accounting Policies, or Management Commentary sheet to search narrative financial disclosures.")
        if any(term in question for term in ("accounting policy", "reclassification")):
            keywords = ("accounting policy", "reclassif", "restated", "adoption of", "change in estimate")
            topic = "accounting-policy or classification changes"
        elif "related party" in question:
            keywords = ("related party", "related-party")
            topic = "related-party items"
        else:
            keywords = ("one off", "one-off", "non recurring", "exceptional", "restructuring", "impairment")
            topic = "one-off or exceptional items"
        matches = [item for item in self.disclosures if any(keyword in normalize(item["text"]) for keyword in keywords)]
        rows = [[item["sheet"], item["text"]] for item in matches]
        if matches:
            summary = f"I found {len(matches)} disclosure(s) mentioning {topic}. Review the source wording before adjusting reported results."
        else:
            summary = f"I found no disclosure mentioning {topic} in the uploaded narrative sheets. Absence of a match is not evidence that no such item exists."
        return {"summary": summary, "result": self._result(["Source sheet", "Disclosure"], rows, "keyword search across uploaded narrative disclosure sheets"), "chart": {"type": "none"}, "interpretation": {"analysis_mode": "financial", "diagnosis": "disclosure_review", "topic": topic, "matches": len(matches)}, "clarification": None}

    def _benchmark_answer(self, comparisons):
        if not self.benchmarks:
            return self._unsupported("Add a Benchmarks or Industry Peers sheet with a Metric column and one or more benchmark-value columns.")
        if not comparisons:
            return self._unsupported("The uploaded benchmark metrics do not match ratios currently calculable from the mapped statements.")
        unfavorable = [item for item in comparisons if not item["favorable"]]
        quality = self._benchmark_quality()
        summary = f"Compared {len(comparisons)} company metric(s) with supplied peer benchmarks; {len(unfavorable)} comparison(s) are unfavorable. Benchmark metadata status is {quality['status'].lower()}. Values are user-supplied and are not independently verified."
        rows = [[item["label"], item["actual"], item["benchmark"], item["value"], item["variance"], "Favorable" if item["favorable"] else "Unfavorable", item["company_period"], item.get("period"), item.get("industry"), item.get("source"), item["methodology"]["formula"], item["methodology"]["unit"], item["methodology"]["direction"], item["comparability"], "; ".join(item["comparability_issues"]), item["sheet"]] for item in comparisons]
        return {"summary": summary, "result": self._result(["Metric", "Company", "Benchmark", "Peer value", "Variance", "Assessment", "Company period", "Benchmark period", "Industry", "Source", "Formula", "Unit", "Favorable direction", "Comparability", "Comparability notes", "Source sheet"], rows, "company metric minus supplied benchmark; the favorable direction and calculation formula are shown per metric"), "chart": {"type": "none"}, "interpretation": {"analysis_mode": "financial", "diagnosis": "peer_benchmark", "comparisons": len(comparisons), "unfavorable": len(unfavorable), "metadata_status": quality["status"]}, "clarification": None}

    def _constraint_synthesis(self, series):
        latest, previous = series[-1], series[-2]
        revenue_growth = self._period_growth(previous["revenue"], latest["revenue"])
        margin_change = None if latest["gross_margin"] is None or previous["gross_margin"] is None else latest["gross_margin"] - previous["gross_margin"]
        cash_gap = latest["cash_conversion_gap"]
        signals = {
            "demand": abs(min(revenue_growth or 0, 0)),
            "margin": abs(min(margin_change or 0, 0)) * 3,
            "cash": abs(min(cash_gap or 0, 0)) / max(abs(latest["net_income"] or 1), 1) * 10,
        }
        constraint = max(signals, key=signals.get)
        evidence = {
            "demand": f"latest revenue growth is {revenue_growth:.1f}%" if revenue_growth is not None else "revenue growth is unavailable",
            "margin": f"gross margin changed {margin_change:+.1f} points" if margin_change is not None else "margin change is unavailable",
            "cash": f"operating cash flow is {abs(cash_gap):,.0f} below net income" if cash_gap is not None and cash_gap < 0 else "cash conversion is not currently negative",
        }
        summary = f"The strongest current constraint signal is {constraint}: {evidence[constraint]}. This is a rule-based diagnosis and should be validated against operating context."
        rows = [["Demand", evidence["demand"]], ["Margin", evidence["margin"]], ["Cash", evidence["cash"]]]
        return {"summary": summary, "result": self._result(["Constraint", "Evidence"], rows, "latest-period diagnostic signals"), "chart": {"type": "none"}, "interpretation": {"analysis_mode": "financial", "diagnosis": constraint}, "clarification": None}

    @staticmethod
    def _unsupported(message: str) -> dict[str, Any]:
        return {"summary": "I cannot verify that financial question from the current classified lines.", "result": None, "chart": {"type": "none"}, "interpretation": {"analysis_mode": "financial", "supported": False}, "clarification": message}

    def close(self) -> None:
        if not self.delete_file:
            return
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass
