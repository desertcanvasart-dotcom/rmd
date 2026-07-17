from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urljoin, urlparse

import httpx


SHEET_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{20,}$")
REDIRECT_HOSTS = {"docs.google.com", "drive.usercontent.google.com"}


@dataclass(frozen=True)
class GoogleSheetReference:
    spreadsheet_id: str
    gid: str | None

    @property
    def export_url(self) -> str:
        return f"https://docs.google.com/spreadsheets/d/{self.spreadsheet_id}/export?format=xlsx"

    @property
    def filename(self) -> str:
        return f"google-sheet-{self.spreadsheet_id[-8:]}.xlsx"


def parse_google_sheet_url(value: str) -> GoogleSheetReference:
    parsed = urlparse(value.strip())
    if parsed.scheme != "https" or parsed.hostname != "docs.google.com":
        raise ValueError("Use a full HTTPS Google Sheets link from docs.google.com.")
    match = re.fullmatch(r"/spreadsheets/d/([^/]+)(?:/.*)?", parsed.path)
    if not match or not SHEET_ID_PATTERN.fullmatch(match.group(1)):
        raise ValueError("The Google Sheets link does not contain a valid spreadsheet ID.")
    query = parse_qs(parsed.query)
    fragment = parse_qs(parsed.fragment)
    gid = (query.get("gid") or fragment.get("gid") or [None])[0]
    if gid is not None and not gid.isdigit():
        raise ValueError("The worksheet gid in the Google Sheets link is invalid.")
    return GoogleSheetReference(match.group(1), gid)


def _redirect_allowed(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and (
        host in REDIRECT_HOSTS or host.endswith(".googleusercontent.com")
    )


async def fetch_google_sheet(value: str, max_bytes: int, timeout_seconds: float = 20.0) -> tuple[GoogleSheetReference, bytes]:
    reference = parse_google_sheet_url(value)
    current_url = reference.export_url
    timeout = httpx.Timeout(timeout_seconds, connect=min(timeout_seconds, 10.0))
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client:
        for _ in range(5):
            async with client.stream("GET", current_url, headers={"Accept": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        raise ValueError("Google Sheets returned an invalid redirect.")
                    redirected = urljoin(current_url, location)
                    if not _redirect_allowed(redirected):
                        raise ValueError("This sheet is not available through a secure Google export link. Check its sharing settings.")
                    current_url = redirected
                    continue
                if response.status_code in {401, 403}:
                    raise ValueError("Google denied access. Set the sheet to link-accessible or use an approved shared export.")
                if response.status_code == 404:
                    raise ValueError("Google Sheets could not find that spreadsheet.")
                if response.status_code != 200:
                    raise ValueError(f"Google Sheets export failed with status {response.status_code}.")
                chunks = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError("The Google Sheets export exceeds the 25 MB limit.")
                    chunks.append(chunk)
                content = b"".join(chunks)
                if not content.startswith(b"PK"):
                    raise ValueError("Google did not return an XLSX workbook. Check that the link is accessible without an interactive sign-in.")
                return reference, content
    raise ValueError("Google Sheets returned too many redirects.")
