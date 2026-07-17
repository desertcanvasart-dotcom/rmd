from __future__ import annotations

import os
import re
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import parseaddr
from urllib.parse import urlparse


@dataclass(frozen=True)
class SMTPSettings:
    host: str
    port: int
    from_address: str
    username: str = ""
    password: str = ""
    use_starttls: bool = True
    use_ssl: bool = False
    public_base_url: str = ""

    @classmethod
    def from_env(cls) -> "SMTPSettings | None":
        host = os.getenv("READMYDATA_SMTP_HOST", "").strip()
        from_address = os.getenv("READMYDATA_EMAIL_FROM", "").strip()
        if not host or not from_address:
            return None
        use_ssl = _env_bool("READMYDATA_SMTP_SSL", False)
        port = int(os.getenv("READMYDATA_SMTP_PORT", "465" if use_ssl else "587"))
        username = os.getenv("READMYDATA_SMTP_USERNAME", "").strip()
        password = os.getenv("READMYDATA_SMTP_PASSWORD", "")
        if bool(username) != bool(password):
            raise ValueError("SMTP username and password must be configured together.")
        validate_email_address(from_address)
        public_base_url = os.getenv("READMYDATA_PUBLIC_BASE_URL", "").strip().rstrip("/")
        if public_base_url:
            validate_public_base_url(public_base_url)
        return cls(
            host=host, port=port, from_address=from_address, username=username,
            password=password, use_starttls=_env_bool("READMYDATA_SMTP_STARTTLS", not use_ssl),
            use_ssl=use_ssl, public_base_url=public_base_url,
        )


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def validate_email_address(address: str) -> str:
    address = address.strip()
    display_name, parsed = parseaddr(address)
    if display_name or parsed != address or len(address) > 254 or "\n" in address or "\r" in address:
        raise ValueError("Enter one valid recipient email address.")
    if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", address):
        raise ValueError("Enter one valid recipient email address.")
    return address


def validate_public_base_url(value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("READMYDATA_PUBLIC_BASE_URL must be an HTTP(S) origin.")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError("READMYDATA_PUBLIC_BASE_URL must not include a path, query, or fragment.")
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Public email links must use HTTPS outside localhost.")
    return value.rstrip("/")


def send_report_email(settings: SMTPSettings, recipient: str, report_name: str,
                      secure_url: str, expires_in_days: int,
                      max_downloads: int) -> None:
    recipient = validate_email_address(recipient)
    message = EmailMessage()
    message["From"] = settings.from_address
    message["To"] = recipient
    message["Subject"] = f"Read My Data report: {report_name}"
    message.set_content(
        f"A secure report snapshot is ready: {report_name}\n\n"
        f"Download: {secure_url}\n\n"
        f"This link expires in {expires_in_days} day(s) and permits up to "
        f"{max_downloads} download(s). If you were not expecting this report, ignore this email.\n"
    )
    smtp_class = smtplib.SMTP_SSL if settings.use_ssl else smtplib.SMTP
    with smtp_class(settings.host, settings.port, timeout=15) as smtp:
        if settings.use_starttls and not settings.use_ssl:
            smtp.starttls()
        if settings.username:
            smtp.login(settings.username, settings.password)
        smtp.send_message(message)
