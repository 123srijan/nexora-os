#!/usr/bin/env python3
"""Focused Regression Tests for NEXORA OS v6.1 Six Targeted Fixes."""
import os
import re
import secrets
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

TMP_DIR = Path(tempfile.mkdtemp(prefix="nexora_6fix_"))
DB_FILE = TMP_DIR / "nexora_6fix.db"
os.environ["NEXORA_ENV"] = "development"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_FILE}"
os.environ["NEXORA_DB_PATH"] = str(DB_FILE)
os.environ["PRAVYA_DB_PATH"] = str(DB_FILE)
os.environ["NEXORA_JWT_SECRET"] = "test-six-issues-secret"
os.environ["NEXORA_LIVE_PAYMENTS_ENABLED"] = "false"

BACKEND_DIR = Path(__file__).resolve().parent.parent
FRONTEND_HTML = BACKEND_DIR.parent / "frontend" / "index.html"
sys.path.insert(0, str(BACKEND_DIR))

import database  # noqa: E402
import main  # noqa: E402
import security  # noqa: E402

database.init_db()
client = TestClient(main.app)
RESULTS: list[tuple[str, bool, str]] = []


def run_test(name: str, fn):
    try:
        fn()
        RESULTS.append((name, True, "PASS"))
        print(f"[PASS] {name}")
    except Exception as exc:
        RESULTS.append((name, False, str(exc)))
        print(f"[FAIL] {name}: {exc}")


def t01_setup_owner_session():
    r = client.post("/api/v6/auth/register", json={
        "full_name": "Founder Owner", "email": "owner@sixfix.in",
        "password": "StrongPassword#2026", "confirm_password": "StrongPassword#2026",
        "company_name": "SixFix Corp", "industry": "SaaS", "terms_accepted": True
    })
    assert r.status_code == 201, r.text
    assert client.get("/api/auth/me").status_code == 200


def t02_ai_agent_chat_and_provider_honesty():
    s = client.get("/api/ai/agents/search")
    assert s.status_code == 200
    d = s.json()
    assert d["provider"]["external_llm_configured"] is False
    assert d["provider"]["provider"] == "local_grounded"

    chat = client.post("/api/ai/agents/sales/chat", json={"message": "Summarize my sales pipeline"})
    assert chat.status_code == 200, chat.text
    cd = chat.json()
    assert "real_data" in cd and "ai_suggestions" in cd and "reply" in cd
    hist = client.get("/api/ai/history?agent_id=sales")
    assert hist.status_code == 200 and len(hist.json()["messages"]) >= 2


def t03_trial_and_billing_persists_across_refresh_and_switch():
    tr = client.post("/api/billing/trial/start")
    assert tr.status_code == 200 and tr.json()["status"] == "trialing"
    # Fresh read (simulates browser refresh)
    sub = client.get("/api/billing/subscription")
    assert sub.status_code == 200 and sub.json()["status"] == "trialing" and sub.json()["plan_id"] == "growth"
    # Sandbox checkout is clearly labeled as test
    sbx = client.post("/api/billing/checkout", json={"plan_id": "growth", "billing_cycle": "monthly", "currency": "INR", "provider": "razorpay", "sandbox": True})
    assert sbx.status_code == 200 and sbx.json()["is_test_payment"] is True
    # Live checkout stays disabled
    live = client.post("/api/billing/checkout", json={"plan_id": "growth", "billing_cycle": "monthly", "currency": "INR", "provider": "razorpay", "sandbox": False})
    assert live.status_code == 200 and live.json()["status"] == "live_disabled_pending_approval"


def t04_crm_projects_tasks_finance_support_workflows():
    # Lead create + update
    ld = client.post("/api/leads", json={"name": "Meera Nair", "company": "Northstar", "email": "meera@northstar.in", "est_value": 45000})
    assert ld.status_code == 201
    lid = ld.json()["id"]
    lupd = client.patch(f"/api/leads/{lid}", json={"status": "QUALIFIED", "assigned_to": "owner@sixfix.in", "followup_at": "2026-12-30"})
    assert lupd.status_code == 200 and lupd.json()["status"] == "QUALIFIED" and lupd.json()["assigned_to"] == "owner@sixfix.in"

    # Project create + update
    pr = client.post("/api/projects", json={"name": "Portal Upgrade", "priority": "HIGH", "deadline": "2027-01-15"})
    assert pr.status_code == 201
    pid = pr.json()["id"]
    pupd = client.patch(f"/api/projects/{pid}", json={"status": "ACTIVE", "progress": 60})
    assert pupd.status_code == 200 and pupd.json()["progress"] == 60

    # Task create + update assignee_email & due_date
    tk = client.post("/api/tasks", json={"title": "Audit API docs", "priority": "MEDIUM"})
    assert tk.status_code == 201
    tid = tk.json()["id"]
    tupd = client.patch(f"/api/tasks/{tid}", json={"status": "IN_PROGRESS", "priority": "HIGH", "assignee_email": "dev@sixfix.in", "due_date": "2027-01-10"})
    assert tupd.status_code == 200
    td = tupd.json()
    assert td["status"] == "IN_PROGRESS" and td["assignee_email"] == "dev@sixfix.in" and td["due_date"] == "2027-01-10"

    # Finance record vs Invoice distinction
    fr = client.post("/api/finance/records", json={"record_type": "INCOME", "category": "Retainer", "amount": 50000})
    assert fr.status_code == 201
    pnl = client.get("/api/finance/pnl").json()
    assert pnl["live_payment_transfers_enabled"] is False and pnl["total_income"] == 50000.0
    inv = client.post("/api/invoices", json={"customer_name": "Northstar", "amount": 50000, "due_date": "2027-01-20"})
    assert inv.status_code == 201 and inv.json()["status"] == "PENDING"
    iupd = client.patch(f"/api/invoices/{inv.json()['id']}/status", json={"status": "OVERDUE"})
    assert iupd.status_code == 200 and iupd.json()["status"] == "OVERDUE"

    # Support ticket create + update
    tkt = client.post("/api/support/tickets", json={"customer_name": "Northstar", "subject": "CSV export question", "priority": "MEDIUM"})
    assert tkt.status_code == 201
    skupd = client.patch(f"/api/support/tickets/{tkt.json()['id']}", json={"status": "IN_PROGRESS", "priority": "HIGH", "assignee_email": "support@sixfix.in"})
    assert skupd.status_code == 200 and skupd.json()["status"] == "IN_PROGRESS" and skupd.json()["assignee_email"] == "support@sixfix.in"


def t05_signin_providers_and_i18n_completeness():
    p = client.get("/api/auth/providers").json()["providers"]
    assert p["email_password"]["available"] is True
    assert p["phone_otp"]["available"] is False and "TWILIO_ACCOUNT_SID" in p["phone_otp"]["setup_needed"]
    assert p["google_oauth"]["available"] is False and "GOOGLE_CLIENT_ID" in p["google_oauth"]["setup_needed"]
    assert p["facebook_oauth"]["available"] is False and "FACEBOOK_APP_ID" in p["facebook_oauth"]["setup_needed"]

    html = FRONTEND_HTML.read_text(encoding="utf-8")
    # Ensure no Chinese or unsupported language options in selectors
    assert '<option value="zh">' not in html
    assert '<option value="en">English</option>' in html
    assert '<option value="hi">हिंदी</option>' in html
    # Verify every en I18N key exists in hi using Node JS object parsing
    import subprocess
    i18n_src = re.search(r"(const I18N = \{[\s\S]*?\n\};)", html).group(1)
    node_check = i18n_src + "\nconst enK = Object.keys(I18N.en); const hiK = new Set(Object.keys(I18N.hi)); const miss = enK.filter(k => !hiK.has(k) || !I18N.hi[k]); if (miss.length) { console.error(miss); process.exit(1); } console.log('I18N_OK:' + enK.length);"
    p_chk = subprocess.run(["node", "-e", node_check], capture_output=True, text=True)
    assert p_chk.returncode == 0, f"I18N check failed: {p_chk.stderr}"


def t06_secure_team_invitations_one_time_and_no_secret_exposure():
    # Create secure invitation (NO password field)
    inv = client.post("/api/team/invitations", json={
        "full_name": "Rohan Verma", "email": "rohan@sixfix.in", "role": "manager", "department": "Delivery"
    })
    assert inv.status_code == 201, inv.text
    d = inv.json()
    assert d["status"] == "pending"
    assert "token" not in d and "token_hash" not in d and "password" not in d

    # Duplicate active invite rejected
    dup = client.post("/api/team/invitations", json={
        "full_name": "Rohan Verma", "email": "rohan@sixfix.in", "role": "manager"
    })
    assert dup.status_code == 409

    # List invitations never exposes token_hash
    lst = client.get("/api/team/invitations").json()["invitations"]
    assert len(lst) == 1 and "token_hash" not in lst[0]

    # Revoke an invitation and verify it cannot be accepted
    inv2 = client.post("/api/team/invitations", json={
        "full_name": "Revoked User", "email": "revoked@sixfix.in", "role": "viewer"
    }).json()
    rev = client.delete(f"/api/team/invitations/{inv2['id']}")
    assert rev.status_code == 200 and rev.json()["status"] == "revoked"

    # Simulate out-of-band delivered token for Rohan by updating token_hash in DB for acceptance test
    raw_tok = secrets.token_urlsafe(32)
    conn = database.get_conn()
    conn.execute("UPDATE team_invitations SET token_hash = ? WHERE id = ?", (security.hash_token(raw_tok), d["id"]))
    conn.commit()
    conn.close()

    invitee_client = TestClient(main.app)
    acc = invitee_client.post("/api/team/invitations/accept", json={
        "token": raw_tok, "password": "InviteePassword#2026", "confirm_password": "InviteePassword#2026"
    })
    assert acc.status_code == 201, acc.text
    assert "nexora_session=" in acc.headers.get("set-cookie", "")
    assert invitee_client.get("/api/auth/me").json()["user"]["email"] == "rohan@sixfix.in"

    # One-time use enforced: replaying same token fails with 400
    replay = TestClient(main.app).post("/api/team/invitations/accept", json={
        "token": raw_tok, "password": "AnotherPassword#2026", "confirm_password": "AnotherPassword#2026"
    })
    assert replay.status_code == 400

    # Verify audit log recorded invitation creation, revocation, and acceptance
    audits = [a["action"] for a in client.get("/api/audit-logs").json()]
    assert "TEAM_INVITATION_CREATED" in audits
    assert "TEAM_INVITATION_REVOKED" in audits
    assert "TEAM_INVITATION_ACCEPTED" in audits


if __name__ == "__main__":
    for name, fn in [
        ("01_setup_owner_session", t01_setup_owner_session),
        ("02_ai_agent_chat_and_provider_honesty", t02_ai_agent_chat_and_provider_honesty),
        ("03_trial_and_billing_persists_across_refresh_and_switch", t03_trial_and_billing_persists_across_refresh_and_switch),
        ("04_crm_projects_tasks_finance_support_workflows", t04_crm_projects_tasks_finance_support_workflows),
        ("05_signin_providers_and_i18n_completeness", t05_signin_providers_and_i18n_completeness),
        ("06_secure_team_invitations_one_time_and_no_secret_exposure", t06_secure_team_invitations_one_time_and_no_secret_exposure),
    ]:
        run_test(name, fn)
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\nSix-Issues Regression Summary: {passed}/{len(RESULTS)} passed")
    sys.exit(0 if passed == len(RESULTS) else 1)
