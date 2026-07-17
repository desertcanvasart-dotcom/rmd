from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

from .domain import FIELD_BY_KEY, infer_mapping
from .semantics import infer_travel_rules, validate_travel_rules

MAX_RESULT_ROWS = 100


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def json_value(value: Any) -> Any:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if hasattr(value, "item"):
        return value.item()
    return value


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[Any]]
    sql: str

    def to_dict(self) -> dict[str, Any]:
        return {"columns": self.columns, "rows": self.rows, "sql": self.sql, "row_count": len(self.rows)}


class Dataset:
    """An uploaded workbook copied into an isolated in-memory DuckDB table."""

    def __init__(self, path: str, original_name: str, delete_file: bool = True):
        self.path = path
        self.original_name = original_name
        self.delete_file = delete_file
        self.table = "bookings"
        self.connection = duckdb.connect(":memory:")
        self.columns: list[str] = []
        self.types: dict[str, str] = {}
        self.row_count = 0
        self.mapping: dict[str, str] = {}
        self.business_rules: dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        suffix = Path(self.original_name).suffix.lower()
        if suffix in {".csv", ".tsv"}:
            delimiter = "\t" if suffix == ".tsv" else ","
            frame = pd.read_csv(self.path, sep=delimiter, low_memory=False)
        elif suffix == ".xlsx":
            frame = pd.read_excel(self.path, engine="openpyxl")
        else:
            raise ValueError("Only CSV, TSV, and XLSX files are supported in this release.")
        if frame.empty:
            raise ValueError("The uploaded file contains no data rows.")
        if len(frame.columns) > 250:
            raise ValueError("The file has too many columns (maximum 250).")
        frame.columns = self._unique_columns([str(c).strip() or "column" for c in frame.columns])
        self.connection.register("uploaded_frame", frame)
        self.connection.execute(f"CREATE TABLE {self.table} AS SELECT * FROM uploaded_frame")
        self.connection.unregister("uploaded_frame")
        schema = self.connection.execute(f"DESCRIBE {self.table}").fetchall()
        self.columns = [row[0] for row in schema]
        self.types = {row[0]: row[1] for row in schema}
        self.row_count = int(self.connection.execute(f"SELECT count(*) FROM {self.table}").fetchone()[0])
        self.mapping = infer_mapping(self.columns)
        self.business_rules = infer_travel_rules(self)

    @staticmethod
    def _unique_columns(columns: list[str]) -> list[str]:
        seen: dict[str, int] = {}
        result = []
        for column in columns:
            seen[column] = seen.get(column, 0) + 1
            result.append(column if seen[column] == 1 else f"{column}_{seen[column]}")
        return result

    def profile(self) -> dict[str, Any]:
        preview = self.connection.execute(f"SELECT * FROM {self.table} LIMIT 5")
        rows = [[json_value(v) for v in row] for row in preview.fetchall()]
        return {
            "filename": self.original_name,
            "row_count": self.row_count,
            "columns": [{"name": c, "dtype": self.types[c]} for c in self.columns],
            "mapping": self.mapping,
            "status_values": self.status_values(),
            "business_rules": self.business_rules,
            "sample_rows": rows,
        }

    def set_mapping(self, mapping: dict[str, str]) -> None:
        unknown_fields = [field for field in mapping if field not in FIELD_BY_KEY]
        if unknown_fields:
            raise ValueError(f"Unknown travel fields: {', '.join(unknown_fields)}")
        invalid = [column for column in mapping.values() if column not in self.columns]
        if invalid:
            raise ValueError(f"Unknown source columns: {', '.join(invalid)}")
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("Each source column can only be mapped once.")
        self.mapping = dict(mapping)
        self.business_rules = infer_travel_rules(self)

    def status_values(self) -> list[str]:
        if "status" not in self.mapping:
            return []
        column = quote_identifier(self.mapping["status"])
        rows = self.connection.execute(
            f"SELECT DISTINCT CAST({column} AS VARCHAR) FROM {self.table} WHERE {column} IS NOT NULL ORDER BY 1"
        ).fetchall()
        return [row[0] for row in rows]

    def set_business_rules(self, rules: dict[str, Any]) -> None:
        self.business_rules = validate_travel_rules(self, rules)

    def query(self, select: list[tuple[str, str]], group_by: str | None = None,
              order_by: str | None = None, descending: bool = True, limit: int = 10,
              where: tuple[str, list[Any]] | None = None) -> QueryResult:
        """Build SQL only from server-selected columns and expressions."""
        if not 1 <= limit <= MAX_RESULT_ROWS:
            raise ValueError("Invalid result limit.")
        select_sql = ", ".join(f"{expression} AS {quote_identifier(alias)}" for alias, expression in select)
        sql = f"SELECT {select_sql} FROM {self.table}"
        parameters: list[Any] = []
        if where:
            sql += f" WHERE {where[0]}"
            parameters = where[1]
        if group_by:
            sql += f" GROUP BY {group_by}"
        if order_by:
            sql += f" ORDER BY {quote_identifier(order_by)} {'DESC' if descending else 'ASC'}"
        sql += f" LIMIT {limit}"
        cursor = self.connection.execute(sql, parameters)
        columns = [item[0] for item in cursor.description]
        rows = [[json_value(value) for value in row] for row in cursor.fetchall()]
        return QueryResult(columns, rows, sql)

    def close(self) -> None:
        self.connection.close()
        if not self.delete_file:
            return
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass
