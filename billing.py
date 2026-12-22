"""NEXORA OS v6.1 Server-Authoritative Trials, Subscriptions, Entitlements & Idempotent Billing."""
from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
from typing import Any

PLANS_PATH = Path(__file__).resolve().parent / "plans_config.json"


def load_plans_config() -> dict[str, Any]:
    return json.loads(PLANS_PATH.read_text(encoding="utf-8"))


def get_plan_by_id(plan_id: str) -> dict[str, Any]:
    cfg = load_plans_config()
    for p in cfg["plans"]:
        if p["id"] == plan_id:
            return p
    return cfg["plans"][0]


def is_live_payments_enabled() -> bool:
    return os.environ.get("NEXORA_LIVE_PAYMENTS_ENABLED", "false").strip().lower() == "true"


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _trial_fingerprint(org_name: str, owner_email: str) -> str:
    """Non-reversible salted fingerprint to deter repeat trials without storing extra PII."""
    domain = owner_email.split("@")[-1].lower().strip() if "@" in owner_email else ""
    free_domains = {"gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com", "proton.me"}
    basis = domain if (domain and domain not in free_domains) else f"{owner_email.lower().strip()}|{org_name.lower().strip()}"
    salt = os.environ.get("NEXORA_JWT_SECRET") or "nexora-trial-salt"
    return hmac.new(salt.encode("utf-8"), f"trial:{basis}".encode("utf-8"), hashlib.sha256).hexdigest()


def ensure_subscription_row(conn, org_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM workspace_subscriptions WHERE org_id = ?", (org_id,)).fetchone()
    if row:
        return dict(row)
    now = _utc_now().isoformat()
    conn.execute(
        "INSERT INTO workspace_subscriptions (org_id, plan_id, billing_cycle, currency, status, updated_at) VALUES (?, 'starter', 'monthly', 'INR', 'starter_limited', ?)",
        (org_id, now),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM workspace_subscriptions WHERE org_id = ?", (org_id,)).fetchone())


def start_workspace_trial(conn, org_id: int, org_name: str, owner_email: str, actor_email: str) -> dict[str, Any]:
    cfg = load_plans_config()
    days = int(cfg["trial_policy"]["trial_days"])
    sub = ensure_subscription_row(conn, org_id)
    if sub["trial_start_at"]:
        raise ValueError("This workspace has already used its 30-day free trial.")
    fp = _trial_fingerprint(org_name, owner_email)
    existing_fp = conn.execute("SELECT first_org_id FROM trial_eligibility_registry WHERE fingerprint_hash = ?", (fp,)).fetchone()
    if existing_fp and int(existing_fp["first_org_id"]) != int(org_id):
        raise ValueError("A 30-day free trial has already been claimed for this company domain or account. Contact support if you need an extension.")

    now = _utc_now()
    end = now + datetime.timedelta(days=days)
    conn.execute(
        """UPDATE workspace_subscriptions
           SET plan_id='growth', status='trialing', trial_start_at=?, trial_end_at=?, current_period_start=?, current_period_end=?, updated_at=?
           WHERE org_id=?""",
        (now.isoformat(), end.isoformat(), now.isoformat(), end.isoformat(), now.isoformat(), org_id),
    )
    conn.execute(
        "INSERT OR IGNORE INTO trial_eligibility_registry (fingerprint_hash, first_org_id, created_at) VALUES (?, ?, ?)",
        (fp, org_id, now.isoformat()),
    )
    conn.execute("UPDATE organisations SET plan='growth' WHERE id=?", (org_id,))
    conn.execute(
        "INSERT INTO audit_logs (org_id, actor_email, action, detail, created_at) VALUES (?, ?, 'BILLING_TRIAL_STARTED', ?, ?)",
        (org_id, actor_email, f"30-day Growth trial started (no card required), ends {end.date().isoformat()}", now.isoformat()),
    )
    conn.commit()
    return get_workspace_subscription_summary(conn, org_id)


def get_workspace_subscription_summary(conn, org_id: int) -> dict[str, Any]:
    cfg = load_plans_config()
    sub = ensure_subscription_row(conn, org_id)
    now = _utc_now()
    days_remaining = 0
    reminder_due = False
    trial_expired = False

    if sub["status"] == "trialing" and sub["trial_end_at"]:
        end_dt = datetime.datetime.fromisoformat(sub["trial_end_at"].replace("Z", "+00:00"))
        if end_dt.tzinfo is None:
            end_dt = end_dt.replace(tzinfo=datetime.timezone.utc)
        delta = (end_dt - now).total_seconds()
        if delta <= 0:
            # Graceful downgrade to starter_limited — NEVER delete workspace data!
            conn.execute(
                "UPDATE workspace_subscriptions SET plan_id='starter', status='starter_limited', updated_at=? WHERE org_id=?",
                (now.isoformat(), org_id),
            )
            conn.execute("UPDATE organisations SET plan='starter' WHERE id=?", (org_id,))
            conn.commit()
            sub["plan_id"] = "starter"
            sub["status"] = "starter_limited"
            trial_expired = True
        else:
            days_remaining = max(1, int(delta // 86400) + (1 if delta % 86400 > 0 else 0))
            reminder_due = days_remaining <= int(cfg["trial_policy"]["reminder_days_before_expiry"])

    plan = get_plan_by_id(sub["plan_id"])
    return {
        "org_id": org_id,
        "plan_id": sub["plan_id"],
        "plan_name": plan["name"],
        "status": sub["status"],
        "billing_cycle": sub["billing_cycle"],
        "currency": sub["currency"],
        "trial_start_at": sub["trial_start_at"],
        "trial_end_at": sub["trial_end_at"],
        "trial_days_remaining": days_remaining,
        "trial_reminder_due": reminder_due,
        "trial_expired": trial_expired,
        "can_start_trial": not bool(sub["trial_start_at"]),
        "cancel_at_period_end": bool(sub["cancel_at_period_end"]),
        "limits": plan["limits"],
        "trial_policy": cfg["trial_policy"],
        "live_payments_enabled": is_live_payments_enabled(),
    }


def enforce_limit(conn, org_id: int, limit_key: str, current_count: int) -> tuple[bool, str]:
    summary = get_workspace_subscription_summary(conn, org_id)
    max_allowed = int(summary["limits"].get(limit_key, 999999))
    if current_count >= max_allowed:
        return False, f"Your {summary['plan_name']} plan allows up to {max_allowed} for '{limit_key}'. Start your 30-day Growth trial or upgrade in Billing."
    return True, "ok"


def create_server_checkout(conn, org_id: int, actor_email: str, plan_id: str, billing_cycle: str, currency: str, provider: str, sandbox: bool = True) -> dict[str, Any]:
    plan = get_plan_by_id(plan_id)
    if plan["id"] == "starter":
        raise ValueError("Starter is free and does not require checkout.")
    if not sandbox and not is_live_payments_enabled():
        return {
            "status": "live_disabled_pending_approval",
            "mode": "disabled",
            "message": "Live payments are disabled by default until merchant approval and owner confirmation. Use sandbox=true to test the billing flow.",
        }
    price_key = f"{billing_cycle}_{currency.lower()}"
    amount = float(plan.get(price_key, plan["monthly_inr"]))
    order_ref = f"{'sbx' if sandbox else 'live'}_{provider}_{secrets.token_hex(6)}"
    now = _utc_now().isoformat()
    conn.execute(
        "INSERT INTO audit_logs (org_id, actor_email, action, detail, created_at) VALUES (?, ?, 'BILLING_CHECKOUT_CREATED', ?, ?)",
        (org_id, actor_email, f"mode={'sandbox' if sandbox else 'live'} provider={provider} plan={plan_id} cycle={billing_cycle} amount={amount} {currency} ref={order_ref}", now),
    )
    conn.commit()
    return {
        "status": "checkout_order_created",
        "mode": "sandbox" if sandbox else "live",
        "is_test_payment": sandbox,
        "provider": provider,
        "order_ref": order_ref,
        "plan_id": plan_id,
        "billing_cycle": billing_cycle,
        "amount": amount,
        "currency": currency,
        "note": "Test/sandbox checkout order created on server. Paid entitlements activate ONLY after a verified server webhook event.",
    }


def verify_webhook_signature(provider: str, raw_body: bytes, signature: str, sandbox_mode: bool = False) -> bool:
    if provider == "razorpay":
        secret = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")
        if not secret and sandbox_mode and os.environ.get("NEXORA_ENV", "development") != "production":
            secret = "sandbox_razorpay_webhook_secret"
        if not secret or not signature:
            return False
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature)
    if provider == "stripe":
        secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
        if not secret and sandbox_mode and os.environ.get("NEXORA_ENV", "development") != "production":
            secret = "sandbox_stripe_webhook_secret"
        if not secret or not signature:
            return False
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature)
    return False


def process_verified_webhook(conn, provider: str, event_id: str, event_type: str, org_id: int, plan_id: str, billing_cycle: str, amount: float, currency: str, mode: str) -> dict[str, Any]:
    # Idempotency check: never process the same provider event twice
    dup = conn.execute("SELECT provider_event_id FROM billing_webhook_events WHERE provider_event_id = ?", (event_id,)).fetchone()
    if dup:
        return {"status": "duplicate_ignored", "event_id": event_id}

    now = _utc_now()
    period_days = 365 if billing_cycle == "yearly" else 30
    period_end = (now + datetime.timedelta(days=period_days)).isoformat()
    ensure_subscription_row(conn, org_id)

    if event_type in ("payment.captured", "subscription.activated"):
        conn.execute(
            """UPDATE workspace_subscriptions
               SET plan_id=?, billing_cycle=?, currency=?, status='active', current_period_start=?, current_period_end=?, cancel_at_period_end=0, provider=?, updated_at=?
               WHERE org_id=?""",
            (plan_id, billing_cycle, currency, now.isoformat(), period_end, provider, now.isoformat(), org_id),
        )
        conn.execute("UPDATE organisations SET plan=? WHERE id=?", (plan_id, org_id))
        conn.execute(
            """INSERT INTO billing_invoices (org_id, provider, provider_ref, plan_id, billing_cycle, amount, currency, status, mode, receipt_url, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'paid', ?, ?, ?)""",
            (org_id, provider, event_id, plan_id, billing_cycle, amount, currency, mode, f"/app/billing?receipt={event_id}", now.isoformat()),
        )
    elif event_type == "payment.failed":
        conn.execute(
            "UPDATE workspace_subscriptions SET status='past_due', updated_at=? WHERE org_id=?",
            (now.isoformat(), org_id),
        )
        conn.execute(
            """INSERT INTO billing_invoices (org_id, provider, provider_ref, plan_id, billing_cycle, amount, currency, status, mode, receipt_url, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'failed', ?, '', ?)""",
            (org_id, provider, event_id, plan_id, billing_cycle, amount, currency, mode, now.isoformat()),
        )
    elif event_type == "subscription.cancelled":
        conn.execute(
            "UPDATE workspace_subscriptions SET status='canceled', cancel_at_period_end=1, updated_at=? WHERE org_id=?",
            (now.isoformat(), org_id),
        )

    conn.execute(
        "INSERT INTO billing_webhook_events (provider_event_id, provider, event_type, org_id, status, received_at) VALUES (?, ?, ?, ?, 'processed', ?)",
        (event_id, provider, event_type, org_id, now.isoformat()),
    )
    conn.execute(
        "INSERT INTO audit_logs (org_id, actor_email, action, detail, created_at) VALUES (?, 'billing-webhook', ?, ?, ?)",
        (org_id, f"WEBHOOK_{event_type.upper()}", f"provider={provider} event={event_id} plan={plan_id} mode={mode}", now.isoformat()),
    )
    conn.commit()
    return {"status": "processed", "event_id": event_id, "event_type": event_type, "org_id": org_id}
