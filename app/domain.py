from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FieldDefinition:
    key: str
    label: str
    kind: str
    aliases: tuple[str, ...]
    required: bool = False


TRAVEL_FIELDS = (
    FieldDefinition("booking_id", "Booking ID", "dimension", ("booking id", "reservation id", "reference")),
    FieldDefinition("lead_id", "Lead ID", "dimension", ("lead id", "enquiry id", "inquiry id", "prospect id")),
    FieldDefinition("package", "Package", "dimension", ("tour", "trip", "product"), True),
    FieldDefinition("market", "Market", "dimension", ("country", "source market", "nationality")),
    FieldDefinition("customer", "Customer", "dimension", ("customer", "customer name", "customer id", "client", "account")),
    FieldDefinition("revenue_type", "Revenue type", "dimension", ("revenue type", "booking type", "sale type", "recurring type")),
    FieldDefinition("quantity", "Quantity", "measure", ("quantity", "units", "units sold", "room nights", "tickets")),
    FieldDefinition("salesperson", "Salesperson", "dimension", ("sales rep", "agent", "consultant")),
    FieldDefinition("lead_source", "Lead source", "dimension", ("lead source", "channel", "source")),
    FieldDefinition("status", "Booking status", "dimension", ("booking status", "stage")),
    FieldDefinition("revenue", "Revenue", "measure", ("revenue", "sales", "booking value", "total price"), True),
    FieldDefinition("supplier_cost", "Supplier cost", "measure", ("supplier cost", "cost", "direct cost")),
    FieldDefinition("net_profit", "Net profit", "measure", ("net profit", "profit", "margin"), True),
    FieldDefinition("pax", "Passengers", "measure", ("pax", "passengers", "travellers", "travelers")),
    FieldDefinition("booking_date", "Booking date", "date", ("booking date", "created date", "booking month")),
)


FIELD_BY_KEY = {field.key: field for field in TRAVEL_FIELDS}


def normalize(text: str) -> str:
    return " ".join(text.lower().replace("_", " ").replace("-", " ").split())


def infer_mapping(columns: list[str]) -> dict[str, str]:
    """Map common travel spreadsheet headings to stable business concepts."""
    normalized = {column: normalize(column) for column in columns}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    # Claim exact semantic matches first so optional fuzzy fields cannot steal
    # canonical columns (for example, "revenue type" claiming "revenue").
    for field in TRAVEL_FIELDS:
        candidates = (normalize(field.key), *map(normalize, field.aliases))
        exact = next((c for c, n in normalized.items() if c not in used and n in candidates), None)
        if exact:
            mapping[field.key] = exact
            used.add(exact)
    for field in TRAVEL_FIELDS:
        if field.key in mapping:
            continue
        candidates = (normalize(field.key), *map(normalize, field.aliases))
        fuzzy = next(
            (c for c, n in normalized.items() if c not in used and any(a in n or n in a for a in candidates)),
            None,
        )
        if fuzzy:
            mapping[field.key] = fuzzy
            used.add(fuzzy)
    return mapping
