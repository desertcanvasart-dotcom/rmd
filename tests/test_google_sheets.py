import pytest

from app.google_sheets import GoogleSheetReference, parse_google_sheet_url


SHEET_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"


def test_google_sheet_url_parser_accepts_docs_links_and_preserves_gid():
    reference = parse_google_sheet_url(
        f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit#gid=12345"
    )

    assert reference == GoogleSheetReference(SHEET_ID, "12345")
    assert reference.export_url == f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=xlsx"
    assert reference.filename.endswith("23456789.xlsx")


@pytest.mark.parametrize("url", [
    "http://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrSt/edit",
    "https://evil.example/spreadsheets/d/1AbCdEfGhIjKlMnOpQrSt/edit",
    "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrSt/edit",
    "https://docs.google.com/spreadsheets/d/short/edit",
    f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit#gid=not-a-number",
])
def test_google_sheet_url_parser_rejects_unsafe_or_malformed_links(url):
    with pytest.raises(ValueError):
        parse_google_sheet_url(url)
