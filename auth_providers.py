"""NEXORA OS v6.3 Multi-Provider Authentication & Account Recovery Engine.

- Google OAuth 2.0 / OpenID Connect (Authorization Code + PKCE S256 + state + nonce + ID token verification)
- Meta / Facebook Login (Graph API v27.0 code exchange + server-side debug_token verification)
- Twilio Verify v2 SMS OTP (Verifications + VerificationCheck with E.164 normalization)
- Only reports a provider as available when all required server-side secrets are configured.
- Never stores plaintext OTPs, never returns OTPs in production, and never silently merges unverified accounts.
"""
from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
from typing import Any, Callable
from urllib.parse import urlencode

import httpx

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"

FACEBOOK_GRAPH_VERSION = "v27.0"
FACEBOOK_AUTH_URL = f"https://www.facebook.com/{FACEBOOK_GRAPH_VERSION}/dialog/oauth"
FACEBOOK_TOKEN_URL = f"https://graph.facebook.com/{FACEBOOK_GRAPH_VERSION}/oauth/access_token"
FACEBOOK_DEBUG_TOKEN_URL = "https://graph.facebook.com/debug_token"
FACEBOOK_ME_URL = f"https://graph.facebook.com/{FACEBOOK_GRAPH_VERSION}/me"

TWILIO_VERIFY_BASE = "https://verify.twilio.com/v2/Services"

# Test hook: optional callable(method, url, headers, data, params, auth, timeout) -> (status_code, json_dict)
_HTTP_REQUEST_OVERRIDE: Callable[..., tuple[int, dict[str, Any]]] | None = None


def set_http_request_override(fn: Callable[..., tuple[int, dict[str, Any]]] | None) -> None:
    global _HTTP_REQUEST_OVERRIDE
    _HTTP_REQUEST_OVERRIDE = fn


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


def _public_base_url() -> str:
    return (_env("NEXORA_PUBLIC_URL", "https://nexora-os-qqx5.onrender.com").rstrip("/")
            or "https://nexora-os-qqx5.onrender.com")


def get_google_redirect_uri() -> str:
    return _env("GOOGLE_REDIRECT_URI") or f"{_public_base_url()}/api/auth/oauth/google/callback"


def get_facebook_redirect_uri() -> str:
    return _env("FACEBOOK_REDIRECT_URI") or f"{_public_base_url()}/api/auth/oauth/facebook/callback"


def is_twilio_verify_configured() -> bool:
    return bool(
        _env("TWILIO_ACCOUNT_SID")
        and _env("TWILIO_AUTH_TOKEN")
        and _env("TWILIO_VERIFY_SERVICE_SID")
    )


def get_auth_provider_availability() -> dict[str, Any]:
    twilio_ready = is_twilio_verify_configured()
    google_ready = bool(_env("GOOGLE_CLIENT_ID") and _env("GOOGLE_CLIENT_SECRET"))
    facebook_ready = bool(_env("FACEBOOK_APP_ID") and _env("FACEBOOK_APP_SECRET"))
    return {
        "email_password": {"available": True, "label": "Email & Password"},
        "phone_otp": {
            "available": twilio_ready,
            "provider": "twilio_verify" if twilio_ready else "unconfigured",
            "label": "Phone Number (SMS OTP)",
            "setup_needed": None if twilio_ready else (
                "Set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, and TWILIO_VERIFY_SERVICE_SID in deployment secrets."
            ),
        },
        "google_oauth": {
            "available": google_ready,
            "label": "Google Sign-In",
            "callback_url": get_google_redirect_uri(),
            "setup_needed": None if google_ready else (
                "Set GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, and register callback URL in Google Cloud Console."
            ),
        },
        "facebook_oauth": {
            "available": facebook_ready,
            "label": "Facebook Sign-In",
            "callback_url": get_facebook_redirect_uri(),
            "setup_needed": None if facebook_ready else (
                "Set FACEBOOK_APP_ID, FACEBOOK_APP_SECRET, and register callback URL in Meta Developer Console."
            ),
        },
    }


def _http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    data: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    auth: tuple[str, str] | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict[str, Any]]:
    if _HTTP_REQUEST_OVERRIDE is not None:
        return _HTTP_REQUEST_OVERRIDE(method, url, headers=headers, data=data, params=params, auth=auth, timeout=timeout)
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.request(method, url, headers=headers, data=data, params=params, auth=auth)
            try:
                body = resp.json()
            except Exception:
                body = {"error": resp.text[:200]}
            return resp.status_code, body if isinstance(body, dict) else {"data": body}
    except httpx.TimeoutException:
        return 504, {"error": "Upstream authentication provider timed out."}
    except Exception:
        return 502, {"error": "Unable to reach upstream authentication provider."}


# ── PKCE & OAuth URL Builders ─────────────────────────────────────────────────

def generate_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_google_authorize_url(state: str, nonce: str, code_challenge: str) -> str:
    params = {
        "client_id": _env("GOOGLE_CLIENT_ID"),
        "redirect_uri": get_google_redirect_uri(),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "access_type": "online",
        "prompt": "select_account",
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def exchange_google_code(code: str, code_verifier: str, redirect_uri: str) -> dict[str, Any]:
    status, data = _http_json(
        "POST",
        GOOGLE_TOKEN_URL,
        data={
            "code": code,
            "client_id": _env("GOOGLE_CLIENT_ID"),
            "client_secret": _env("GOOGLE_CLIENT_SECRET"),
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": code_verifier,
        },
        headers={"Accept": "application/json"},
    )
    if status != 200 or not data.get("id_token"):
        raise ValueError("Google token exchange failed.")
    return data


def verify_google_id_token(id_token: str, expected_nonce: str) -> dict[str, Any]:
    """Verify Google ID token via Google's server-side tokeninfo endpoint + strict aud/iss/exp/nonce/email_verified checks."""
    status, claims = _http_json("GET", GOOGLE_TOKENINFO_URL, params={"id_token": id_token})
    if status != 200 or not isinstance(claims, dict):
        raise ValueError("Google ID token verification failed.")
    expected_aud = _env("GOOGLE_CLIENT_ID")
    if claims.get("aud") != expected_aud:
        raise ValueError("Google ID token audience mismatch.")
    if claims.get("iss") not in ("https://accounts.google.com", "accounts.google.com"):
        raise ValueError("Google ID token issuer mismatch.")
    try:
        exp = int(claims.get("exp", 0))
    except Exception:
        exp = 0
    now_ts = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
    if exp <= now_ts:
        raise ValueError("Google ID token is expired.")
    if expected_nonce and claims.get("nonce") != expected_nonce:
        raise ValueError("Google ID token nonce mismatch.")
    email = str(claims.get("email") or "").strip().lower()
    email_verified_raw = claims.get("email_verified")
    email_verified = email_verified_raw is True or str(email_verified_raw).lower() == "true"
    sub = str(claims.get("sub") or "").strip()
    if not sub or not email:
        raise ValueError("Google ID token is missing required identity claims.")
    return {
        "sub": sub,
        "email": email,
        "email_verified": email_verified,
        "name": str(claims.get("name") or email.split("@")[0]).strip()[:100],
    }


def build_facebook_authorize_url(state: str) -> str:
    params = {
        "client_id": _env("FACEBOOK_APP_ID"),
        "redirect_uri": get_facebook_redirect_uri(),
        "state": state,
        "response_type": "code",
        "scope": "email,public_profile",
    }
    return f"{FACEBOOK_AUTH_URL}?{urlencode(params)}"


def exchange_and_verify_facebook_code(code: str, redirect_uri: str) -> dict[str, Any]:
    app_id = _env("FACEBOOK_APP_ID")
    app_secret = _env("FACEBOOK_APP_SECRET")
    status, tok_data = _http_json(
        "GET",
        FACEBOOK_TOKEN_URL,
        params={
            "client_id": app_id,
            "redirect_uri": redirect_uri,
            "client_secret": app_secret,
            "code": code,
        },
    )
    access_token = tok_data.get("access_token") if status == 200 else None
    if not access_token:
        raise ValueError("Facebook token exchange failed.")

    dbg_status, dbg_resp = _http_json(
        "GET",
        FACEBOOK_DEBUG_TOKEN_URL,
        params={
            "input_token": access_token,
            "access_token": f"{app_id}|{app_secret}",
        },
    )
    dbg = dbg_resp.get("data") if isinstance(dbg_resp, dict) else None
    if dbg_status != 200 or not isinstance(dbg, dict):
        raise ValueError("Facebook token inspection failed.")
    if not dbg.get("is_valid") or str(dbg.get("app_id")) != app_id or not dbg.get("user_id"):
        raise ValueError("Facebook token validation failed (invalid app_id or user_id).")

    me_status, profile = _http_json(
        "GET",
        FACEBOOK_ME_URL,
        params={"fields": "id,name,email", "access_token": access_token},
    )
    if me_status != 200 or str(profile.get("id")) != str(dbg.get("user_id")):
        raise ValueError("Facebook profile verification failed.")
    return {
        "fb_user_id": str(profile["id"]),
        "name": str(profile.get("name") or "Facebook User").strip()[:100],
        "email": str(profile.get("email") or "").strip().lower(),
    }


# ── Twilio Verify v2 SMS OTP ──────────────────────────────────────────────────

def send_twilio_verify_otp(e164_phone: str) -> dict[str, Any]:
    sid = _env("TWILIO_ACCOUNT_SID")
    token = _env("TWILIO_AUTH_TOKEN")
    service_sid = _env("TWILIO_VERIFY_SERVICE_SID")
    if not (sid and token and service_sid):
        raise RuntimeError("Twilio Verify is not configured.")
    url = f"{TWILIO_VERIFY_BASE}/{service_sid}/Verifications"
    status, data = _http_json(
        "POST",
        url,
        data={"To": e164_phone, "Channel": "sms"},
        auth=(sid, token),
    )
    if status not in (200, 201) or data.get("status") not in ("pending", "sent"):
        raise RuntimeError(f"SMS provider could not send verification code (HTTP {status}).")
    return {"accepted": True, "provider": "twilio_verify", "sid": str(data.get("sid") or "")}


def check_twilio_verify_otp(e164_phone: str, code: str) -> bool:
    sid = _env("TWILIO_ACCOUNT_SID")
    token = _env("TWILIO_AUTH_TOKEN")
    service_sid = _env("TWILIO_VERIFY_SERVICE_SID")
    if not (sid and token and service_sid):
        raise RuntimeError("Twilio Verify is not configured.")
    url = f"{TWILIO_VERIFY_BASE}/{service_sid}/VerificationCheck"
    status, data = _http_json(
        "POST",
        url,
        data={"To": e164_phone, "Code": code.strip()},
        auth=(sid, token),
    )
    return status == 200 and data.get("status") == "approved"


# ── Phone Normalization & Token Utilities ─────────────────────────────────────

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
