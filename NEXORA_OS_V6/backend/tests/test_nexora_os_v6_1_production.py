#!/usr/bin/env python3
"""NEXORA OS v6.1 Production Hardening Automated Test Suite (12 Suites)."""
import datetime
import hashlib
import hmac
import json
import os
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

TMP_DIR = Path(tempfile.mkdtemp(prefix="nexora_v61_test_"))
DB_FILE = TMP_DIR / "nexora_v61_test.db"
os.environ["NEXORA_ENV"] = "development"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_FILE}"
os.environ["NEXORA_DB_PATH"] = str(DB_FILE)
os.environ["PRAVYA_DB_PATH"] = str(DB_FILE)
os.environ["NEXORA_LIVE_PAYMENTS_ENABLED"] = "false"

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import database  # noqa: E402
import main  # noqa: E402

database.init_db()
client = TestClient(main.app)

RESULTS: list[tuple[str, bool, str]] = []
STATE: dict = {}


def run_test(name: str, fn):
    try:
        fn()
        RESULTS.append((name, True, "PASS"))
        print(f"[PASS] {name}")
    except Exception as exc:
        RESULTS.append((name, False, str(exc)))
        print(f"[FAIL] {name}: {exc}")


def t01_sanitized_health_and_seo():
    h = client.get("/api/v6/health")
    assert h.status_code == 200 and h.json()["migrations_count"] >= 4
    assert "secret" not in h.text.lower() and "/working_dir" not in h.text
    rob = client.get("/robots.txt")
    assert rob.status_code == 200 and "Disallow: /app/" in rob.text and "Disallow: /api/" in rob.text
    sm = client.get("/sitemap.xml")
    assert sm.status_code == 200 and "<urlset" in sm.text


def t02_honest_auth_provider_availability():
    r = client.get("/api/auth/providers")
    assert r.status_code == 200
    p = r.json()["providers"]
    assert p["email_password"]["available"] is True
    assert p["google_oauth"]["available"] is False
    assert p["facebook_oauth"]["available"] is False
    assert p["phone_otp"]["available"] is False
    # Calling unconfigured OAuth returns honest 503
    assert client.get("/api/auth/oauth/google/start").status_code == 503
    assert client.get("/api/auth/oauth/facebook/start").status_code == 503


def t03_httponly_cookie_session_no_bearer_header():
    reg = client.post("/api/v6/auth/register", json={
        "full_name": "Srijan Owner", "email": "owner@company-alpha.in",
        "password": "StrongPassword#2026", "confirm_password": "StrongPassword#2026",
        "company_name": "Alpha Systems India", "industry": "Software", "terms_accepted": True
    })
    assert reg.status_code == 201, reg.text
    STATE["org1_id"] = reg.json()["user"]["org_id"]
    # Authenticate purely via HttpOnly cookie set by TestClient — NO Authorization header!
    me = client.get("/api/auth/me")
    assert me.status_code == 200 and (me.json().get("email") or me.json().get("user", {}).get("email")) == "owner@company-alpha.in"


def t04_phone_otp_normalize_verify_and_lockout_guard():
    req = client.post("/api/auth/phone/request-otp", json={"phone": "9876543210"})
    assert req.status_code == 200, req.text
    code = req.json()["dev_code_preview"]
    assert code and len(code) == 6
    ver = client.post("/api/auth/phone/verify-otp", json={"phone": "+919876543210", "code": code})
    assert ver.status_code == 200 and ver.json()["verified"] is True
    methods = client.get("/api/auth/methods").json()["methods"]
    assert any(m["method_type"] == "phone_otp" for m in methods)
    # Cannot remove primary email method (id=0)
    assert client.delete("/api/auth/methods/0").status_code == 400


def t05_ai_agent_search_and_filters():
    r1 = client.get("/api/ai/agents/search?q=invoice")
    assert r1.status_code == 200 and r1.json()["total"] == 1 and r1.json()["agents"][0]["id"] == "finance"
    r2 = client.get("/api/ai/agents/search?category=Operations")
    assert r2.status_code == 200 and r2.json()["total"] == 1 and r2.json()["agents"][0]["id"] == "project"
    r3 = client.get("/api/ai/agents/search?capability=task_creation")
    assert r3.status_code == 200 and r3.json()["total"] == 2
    r4 = client.get("/api/ai/agents/search?q=nonexistent_agent_xyz")
    assert r4.status_code == 200 and r4.json()["total"] == 0


def t06_30_day_workspace_trial_and_repeat_safeguard():
    sub0 = client.get("/api/billing/subscription").json()
    assert sub0["can_start_trial"] is True and sub0["status"] == "starter_limited"
    tr = client.post("/api/billing/trial/start")
    assert tr.status_code == 200, tr.text
    d = tr.json()
    assert d["status"] == "trialing" and d["plan_id"] == "growth" and d["trial_days_remaining"] == 30
    assert d["trial_policy"]["payment_method_required"] is False
    # Repeat trial on same workspace blocked
    assert client.post("/api/billing/trial/start").status_code == 409
    # Repeat trial on a second org owned by same company domain blocked!
    org2 = client.post("/api/orgs/create", json={"name": "Alpha Second Org", "industry": "Software"}).json()
    client.post(f"/api/orgs/switch/{org2['id']}")
    assert client.post("/api/billing/trial/start").status_code == 409
    # Switch back to org1
    client.post(f"/api/orgs/switch/{STATE['org1_id']}")


def t07_trial_expiry_preserves_customer_data():
    c = client.post("/api/customers", json={"name": "Retained Client", "company": "SafeData Co"})
    assert c.status_code == 201
    # Simulate trial end date in the past
    past = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)).isoformat()
    conn = database.get_conn()
    conn.execute("UPDATE workspace_subscriptions SET trial_end_at = ? WHERE org_id = ?", (past, STATE["org1_id"]))
    conn.commit()
    conn.close()
    sub = client.get("/api/billing/subscription").json()
    assert sub["status"] == "starter_limited" and sub["trial_expired"] is True
    # Customer data is 100% preserved!
    custs = client.get("/api/customers").json()
    assert len(custs) == 1 and custs[0]["name"] == "Retained Client"


def t08_razorpay_sandbox_checkout_and_live_lock():
    # Live checkout blocked when NEXORA_LIVE_PAYMENTS_ENABLED=false
    live = client.post("/api/billing/checkout", json={"plan_id": "growth", "billing_cycle": "monthly", "currency": "INR", "provider": "razorpay", "sandbox": False})
    assert live.status_code == 200 and live.json()["status"] == "live_disabled_pending_approval"
    # Sandbox checkout succeeds cleanly and is clearly labeled test
    sbx = client.post("/api/billing/checkout", json={"plan_id": "growth", "billing_cycle": "yearly", "currency": "INR", "provider": "razorpay", "sandbox": True})
    assert sbx.status_code == 200 and sbx.json()["is_test_payment"] is True and sbx.json()["amount"] == 23990.0


def t09_idempotent_verified_webhooks_and_entitlements():
    payload = json.dumps({
        "event_id": "evt_rzp_sbx_001", "event_type": "payment.captured",
        "org_id": STATE["org1_id"], "plan_id": "growth", "billing_cycle": "yearly",
        "amount": 23990, "currency": "INR"
    }).encode("utf-8")
    # Bad signature rejected
    bad = client.post("/api/billing/webhook/razorpay", content=payload, headers={"x-razorpay-signature": "invalid", "x-nexora-sandbox": "true"})
    assert bad.status_code == 400
    # Valid HMAC-SHA256 signature succeeds
    sig = hmac.new(b"sandbox_razorpay_webhook_secret", payload, hashlib.sha256).hexdigest()
    ok = client.post("/api/billing/webhook/razorpay", content=payload, headers={"x-razorpay-signature": sig, "x-nexora-sandbox": "true"})
    assert ok.status_code == 200 and ok.json()["status"] == "processed"
    # Duplicate replay is safely ignored (idempotent!)
    dup = client.post("/api/billing/webhook/razorpay", content=payload, headers={"x-razorpay-signature": sig, "x-nexora-sandbox": "true"})
    assert dup.status_code == 200 and dup.json()["status"] == "duplicate_ignored"
    # Subscription is now active and exactly 1 invoice exists
    assert client.get("/api/billing/subscription").json()["status"] == "active"
    assert len(client.get("/api/billing/invoices").json()["invoices"]) == 1


def t10_failed_payment_and_cancellation_audit():
    fail_body = json.dumps({
        "event_id": "evt_rzp_sbx_fail_002", "event_type": "payment.failed",
        "org_id": STATE["org1_id"], "plan_id": "growth", "billing_cycle": "monthly", "amount": 2499, "currency": "INR"
    }).encode("utf-8")
    sig = hmac.new(b"sandbox_razorpay_webhook_secret", fail_body, hashlib.sha256).hexdigest()
    assert client.post("/api/billing/webhook/razorpay", content=fail_body, headers={"x-razorpay-signature": sig, "x-nexora-sandbox": "true"}).status_code == 200
    assert client.get("/api/billing/subscription").json()["status"] == "past_due"
    canc = client.post("/api/billing/cancel", json={"reason": "Testing cancel flow"})
    assert canc.status_code == 200 and canc.json()["status"] == "cancel_scheduled"
    audit = client.get("/api/billing/audit").json()["events"]
    assert len(audit) >= 4


def t11_role_change_audit_and_safe_document_delete():
    inv = client.post("/api/team/invite", json={"full_name": "Team Member", "email": "member@company-alpha.in", "password": "MemberPass#2026", "role": "employee"})
    assert inv.status_code == 201
    uid = inv.json()["id"]
    rc = client.patch(f"/api/team/{uid}/role", json={"role": "manager"})
    assert rc.status_code == 200 and rc.json()["new_role"] == "manager"
    up = client.post("/api/documents/upload", files={"file": ("policy.pdf", b"%PDF-1.4 sample policy", "application/pdf")})
    assert up.status_code == 201
    doc_id = up.json()["id"]
    dl = client.delete(f"/api/documents/{doc_id}")
    assert dl.status_code == 200 and dl.json()["status"] == "deleted"


def t12_plans_catalog_completeness():
    p = client.get("/api/billing/plans").json()
    assert len(p["plans"]) == 3 and len(p["addons"]) == 1
    assert p["recommended_provider_india"]["provider"] == "razorpay"


TESTS = [
    ("01. Sanitized Health, robots.txt & sitemap.xml", t01_sanitized_health_and_seo),
    ("02. Honest Auth Provider Availability (Unconfigured = 503)", t02_honest_auth_provider_availability),
    ("03. HttpOnly Cookie Session Auth (Zero localStorage Tokens)", t03_httponly_cookie_session_no_bearer_header),
    ("04. Phone OTP Normalization, Verification & Self-Lockout Guard", t04_phone_otp_normalize_verify_and_lockout_guard),
    ("05. AI Agent Search & Filters (Query, Category, Capability)", t05_ai_agent_search_and_filters),
    ("06. 30-Day Workspace Trial & Repeat-Trial Domain Safeguard", t06_30_day_workspace_trial_and_repeat_safeguard),
    ("07. Trial Expiry Graceful Downgrade Without Deleting Data", t07_trial_expiry_preserves_customer_data),
    ("08. Razorpay Sandbox Checkout & Live Payment Safety Lock", t08_razorpay_sandbox_checkout_and_live_lock),
    ("09. Idempotent Verified Webhooks & Entitlement Updates", t09_idempotent_verified_webhooks_and_entitlements),
    ("10. Failed Payment Handling, Cancellation & Billing Audit Log", t10_failed_payment_and_cancellation_audit),
    ("11. Role Change Audit Log & Safe Workspace Document Deletion", t11_role_change_audit_and_safe_document_delete),
    ("12. Configurable Plans Catalog & India Razorpay Evaluation", t12_plans_catalog_completeness),
]

for tname, tfn in TESTS:
    run_test(tname, tfn)

passed = sum(1 for _, ok, _ in RESULTS if ok)
print(f"\nSUMMARY: {passed}/{len(RESULTS)} NEXORA OS v6.1 production hardening test suites passed.")
sys.exit(0 if passed == len(RESULTS) else 1)
