from email.message import EmailMessage

import pytest

from app import email_delivery
from app.email_delivery import SMTPSettings, send_report_email, validate_email_address, validate_public_base_url


def test_email_and_public_url_validation():
    assert validate_email_address("manager@example.com") == "manager@example.com"
    assert validate_public_base_url("https://reports.example.com") == "https://reports.example.com"
    assert validate_public_base_url("http://localhost:8000") == "http://localhost:8000"
    for invalid in ("Manager <manager@example.com>", "a@localhost", "bad\n@example.com"):
        with pytest.raises(ValueError):
            validate_email_address(invalid)
    for invalid in ("http://reports.example.com", "https://reports.example.com/path", "ftp://reports.example.com"):
        with pytest.raises(ValueError):
            validate_public_base_url(invalid)


def test_smtp_settings_and_message_delivery(monkeypatch):
    monkeypatch.setenv("READMYDATA_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("READMYDATA_SMTP_PORT", "587")
    monkeypatch.setenv("READMYDATA_SMTP_USERNAME", "mailer")
    monkeypatch.setenv("READMYDATA_SMTP_PASSWORD", "secret")
    monkeypatch.setenv("READMYDATA_EMAIL_FROM", "reports@example.com")
    monkeypatch.setenv("READMYDATA_PUBLIC_BASE_URL", "https://reports.example.com")
    settings = SMTPSettings.from_env()
    assert settings.host == "smtp.example.com"
    assert settings.public_base_url == "https://reports.example.com"

    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port, timeout))

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def starttls(self):
            calls.append(("starttls",))

        def login(self, username, password):
            calls.append(("login", username, password))

        def send_message(self, message: EmailMessage):
            calls.append(("send", message["To"], message["Subject"], message.get_content()))

    monkeypatch.setattr(email_delivery.smtplib, "SMTP", FakeSMTP)
    send_report_email(
        settings, "manager@example.com", "Weekly Review",
        "https://reports.example.com/shared/reports/token", 7, 10,
    )
    assert calls[0] == ("connect", "smtp.example.com", 587, 15)
    assert ("starttls",) in calls
    assert ("login", "mailer", "secret") in calls
    assert calls[-1][0:3] == ("send", "manager@example.com", "Read My Data report: Weekly Review")
    assert "shared/reports/token" in calls[-1][3]
