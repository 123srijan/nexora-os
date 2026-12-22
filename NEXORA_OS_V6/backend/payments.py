"""NEXORA OS v5.0 Payment Gateway Architecture (Razorpay & Stripe).
Live payment processing is disabled by default until explicit founder approval and API keys are configured.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from typing import Any


def is_live_payments_enabled() -> bool:
    return os.environ.get("NEXORA_LIVE_PAYMENTS_ENABLED", "false").lower() == "true"


def get_payment_config() -> dict[str, Any]:
    live = is_live_payments_enabled()
    return {
        "live_payments_enabled": live,
        "approval_required": not live,
        "default_currency": "INR",
        "gateways": {
            "razorpay": {
                "name": "Razorpay (India UPI, Cards, NetBanking)",
                "configured": bool(os.environ.get("RAZORPAY_KEY_ID") and os.environ.get("RAZORPAY_KEY_SECRET")),
                "mode": "live" if (live and os.environ.get("RAZORPAY_KEY_ID", "").startswith("rzp_live_")) else "disabled_pending_approval",
            },
            "stripe": {
                "name": "Stripe (International Cards & Subscriptions)",
                "configured": bool(os.environ.get("STRIPE_SECRET_KEY") and os.environ.get("STRIPE_WEBHOOK_SECRET")),
                "mode": "live" if (live and os.environ.get("STRIPE_SECRET_KEY", "").startswith("sk_live_")) else "disabled_pending_approval",
            },
        },
        "plans": [
            {"id": "starter", "name": "Starter", "price_inr": 0, "price_usd": 0, "billing": "monthly"},
            {"id": "growth", "name": "Growth", "price_inr": 2499, "price_usd": 29, "billing": "monthly"},
            {"id": "scale", "name": "Scale", "price_inr": 6999, "price_usd": 79, "billing": "monthly"},
        ],
    }


def verify_razorpay_signature(payload_body: bytes, signature: str, secret: str) -> bool:
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode("utf-8"), payload_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def verify_stripe_signature(payload_body: bytes, signature_header: str, secret: str) -> bool:
    if not secret or not signature_header:
        return False
    parts = dict(item.split("=", 1) for item in signature_header.split(",") if "=" in item)
    ts = parts.get("t", "")
    v1 = parts.get("v1", "")
    if not ts or not v1:
        return False
    signed = f"{ts}.".encode("utf-8") + payload_body
    expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, v1)
