#!/usr/bin/env python3
"""Generate a Read My Data PBKDF2 password hash without storing plaintext."""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import secrets


def hash_password(password: str, rounds: int = 600_000) -> str:
    if len(password) < 12:
        raise ValueError("Use a password with at least 12 characters.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)
    encoded_salt = base64.urlsafe_b64encode(salt).decode()
    encoded_digest = base64.urlsafe_b64encode(digest).decode()
    return f"pbkdf2_sha256${rounds}${encoded_salt}${encoded_digest}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate a READMYDATA_USER_HASHES credential value.")
    parser.add_argument("--rounds", type=int, default=600_000)
    args = parser.parse_args()
    if not 100_000 <= args.rounds <= 2_000_000:
        parser.error("--rounds must be between 100000 and 2000000")
    password = getpass.getpass("Password: ")
    confirmation = getpass.getpass("Confirm password: ")
    if password != confirmation:
        parser.error("Passwords do not match")
    try:
        print(hash_password(password, args.rounds))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
