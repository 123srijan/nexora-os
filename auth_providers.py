"""NEXORA OS v6.1 Multi-Provider Authentication & Account Recovery Engine.
Only reports a provider as available when server-side secrets are actually configured.
Never stores plaintext OTPs or silently merges unverified accounts.
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import os
import re
import secrets
from typing import Any


def _env(key: str) -> str:
    return os.environ.get(key, "").strip()


def get_auth_provider_availability() -> dict[str, Any]:
    sms_ready = bool(_env("SMS_PROVIDER") and _env("SMS_API_KEY"))
    google_ready = bool(_env("GOOGLE_CLIENT_ID") and _env("GOOGLE_CLIENT_SECRET") and _env("GOOGLE_REDIRECT_URI"))
    facebook_ready = bool(_env("FACEBOOK_APP_ID") and _env("FACEBOOK_APP_SECRET") and _env("FACEBOOK_REDIRECT_URI"))
    return {
        "email_password": {"available": True, "label": "Email & Password"},
        "phone_otp": {
            "available": sms_ready,
            "label": "Phone Number (SMS OTP)",
            "setup_needed": None if sms_ready else "Set SMS_PROVIDER and SMS_API_KEY in deployment secrets."
        },
        "google_oauth": {
            "available": google_ready,
            "label": "Google Sign-In",
            "setup_needed": None if google_ready else "Set GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, and GOOGLE_REDIRECT_URI."
        },
        "facebook_oauth": {
            "available": facebook_ready,
            "label": "Facebook Sign-In",
            "setup_needed": None if facebook_ready else "Set FACEBOOK_APP_ID, FACEBOOK_APP_SECRET, and FACEBOOK_REDIRECT_URI."
        },
    }


def normalize_phone_e164(raw_phone: str) -> str:
    """Normalize phone number into E.164 format; defaults 10-digit Indian numbers to +91."""
    digits = re.sub(r"[^\d+]", "", raw_phone.strip())
    if digits.startswith("00"):
        digits = "+" + digits[2:]
    if not digits.startswith("+"):
        only_d = re.sub(r"\D", "", digits)
        if len(only_d) == 10:
            digits = "+91" + only_d
        elif len(only_d) >= 11:
            digits = "+" + only_d
        else:
            raise ValueError("Enter a valid phone number with country code (e.g. +919876543210).")
    if not re.match(r"^\+[1-9]\d{7,14}$", digits):
        raise ValueError("Phone number must follow international E.164 format (e.g. +919876543210).")
    return digits


def mask_phone(e164: str) -> str:
    if len(e164) <= 6:
        return "***"
    return e164[:3] + "****" + e164[-3:]


def hash_identifier(value: str, purpose: str) -> str:
    salt = _env("NEXORA_JWT_SECRET") or _env("PRAVYA_JWT_SECRET") or "nexora-dev-salt"
    return hmac.new(salt.encode("utf-8"), f"{purpose}:{value}".encode("utf-8"), hashlib.sha256).hexdigest()


def generate_numeric_otp(length: int = 6) -> str:
    return "".join(str(secrets.randbelow(10)) for _ in range(length))


def otp_expiry_iso(minutes: int = 5) -> str:
    return (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=minutes)).isoformat()


def is_expired(iso_ts: str) -> bool:
    try:
        dt = datetime.datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return datetime.datetime.now(datetime.timezone.utc) > dt
    except Exception:
        return True
