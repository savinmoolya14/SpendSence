#!/usr/bin/env python3
"""Check production deployment settings without printing their values."""

from __future__ import annotations

import argparse
import base64
import binascii
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parent.parent


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def validate(values: dict[str, str]) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    for key in ("POSTGRES_ADMIN_PASSWORD", "SPENDSENSE_DB_PASSWORD"):
        value = values.get(key, "")
        if not re.fullmatch(r"[0-9a-fA-F]{64}", value):
            errors.append(f"Set {key} to a random 64-character hexadecimal secret.")
    if values.get("POSTGRES_ADMIN_PASSWORD") == values.get("SPENDSENSE_DB_PASSWORD"):
        errors.append("POSTGRES_ADMIN_PASSWORD and SPENDSENSE_DB_PASSWORD must be different.")

    origin = values.get("PUBLIC_ORIGIN", "").strip()
    try:
        parsed = urlsplit(origin)
        local_hosts = {"localhost", "127.0.0.1", "::1"}
        if (parsed.scheme != "https" or not parsed.hostname or parsed.hostname.casefold() in local_hosts
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment or parsed.username or parsed.password):
            raise ValueError
        _ = parsed.port
    except ValueError:
        errors.append("Set PUBLIC_ORIGIN to the remote HTTPS site origin, with no path, query, or fragment.")

    if values.get("COOKIE_SECURE", "").strip().lower() != "true":
        errors.append("Set COOKIE_SECURE=true for the HTTPS deployment.")

    smtp_host = values.get("SMTP_HOST", "").strip()
    smtp_from = values.get("SMTP_FROM", "").strip()
    if not smtp_host or not smtp_from or "@" not in smtp_from:
        errors.append("Set SMTP_HOST and a valid SMTP_FROM address for remote password recovery.")
    try:
        smtp_port = int(values.get("SMTP_PORT", "587"))
        if not 1 <= smtp_port <= 65535:
            raise ValueError
    except ValueError:
        errors.append("Set SMTP_PORT to a valid port number.")
    if bool(values.get("SMTP_USERNAME", "").strip()) != bool(values.get("SMTP_PASSWORD", "").strip()):
        errors.append("Set both SMTP_USERNAME and SMTP_PASSWORD, or leave both blank for an unauthenticated relay.")

    verification = values.get("EMAIL_VERIFICATION_REQUIRED", "false").strip().lower()
    if verification not in {"true", "false"}:
        errors.append("Set EMAIL_VERIFICATION_REQUIRED to true or false.")
    elif verification == "true" and (not smtp_host or not smtp_from):
        errors.append("Email verification requires configured SMTP_HOST and SMTP_FROM.")

    fernet_key = values.get("MFA_ENCRYPTION_KEY", "").strip()
    if fernet_key:
        try:
            decoded = base64.b64decode(fernet_key.encode("ascii"), altchars=b"-_", validate=True)
            if len(decoded) != 32 or len(fernet_key) != 44:
                raise ValueError
        except (ValueError, binascii.Error, UnicodeEncodeError):
            errors.append("MFA_ENCRYPTION_KEY must be a valid Fernet key (URL-safe base64 encoding of 32 bytes).")
    else:
        warnings.append("MFA_ENCRYPTION_KEY is blank; authenticator MFA will be unavailable until it is set.")
    return errors, warnings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env", help="Environment file to check (default: project .env).")
    parser.add_argument("--production", action="store_true", help="Require HTTPS and production-only settings.")
    args = parser.parse_args()
    if not args.production:
        print("No changes made. Pass --production to validate the remote deployment settings.")
        return 0
    if not args.env_file.is_file():
        print(f"Deployment check failed: {args.env_file} does not exist.", file=sys.stderr)
        return 1

    errors, warnings = validate(read_env(args.env_file))
    for warning in warnings:
        print(f"Warning: {warning}")
    for error in errors:
        print(f"Error: {error}", file=sys.stderr)
    if errors:
        print(f"Deployment check failed with {len(errors)} issue(s). Secret values were not displayed.", file=sys.stderr)
        return 1
    print("Production settings look ready. Secret values were not displayed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
