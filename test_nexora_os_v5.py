#!/usr/bin/env python3
"""NEXORA OS v5.0 Comprehensive Automated Test Suite (26 Test Groups)."""
import importlib
import os
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

TMP_DIR = Path(tempfile.mkdtemp(prefix="nexora_v5_test_"))
DB_FILE = TMP_DIR / "nexora_v5_test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_FILE}"
os.environ["NEXORA_DB_PATH"] = str(DB_FILE)
os.environ["PRAVYA_DB_PATH"] = str(DB_FILE)
os.environ["NEXORA_LIVE_PAYMENTS_ENABLED"] = "false"

BACKEND_DIR = Path(__file__).resolve().parent.parent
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


STATE: dict = {}


def t01_health_and_v5_status():
    r = client.get("/api/v5/status")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["version"] in ("5.0.0", "6.0.0")
    assert d["db_engine"] == "sqlite"
    assert len(d["migrations_applied"]) >= 2
    assert d["live_payments_enabled"] is False
    assert d["storage"]["durable_across_deploys"] is False and "ephemeral" in d["storage"]["note"].lower()


def t02_migration_idempotency():
    before = database.get_applied_migrations()
    database.init_db()
    after = database.get_applied_migrations()
    assert before == after and len(after) >= 2


def t03_register_org1_owner():
    r = client.post(
        "/api/auth/register",
        json={
            "org_name": "Nexora Alpha Org",
            "full_name": "Srijan Founder",
            "email": "founder@nexora-alpha.test",
            "password": "StrongPassword#2026",
        },
    )
    assert r.status_code == 201, r.text
    d = r.json()
    STATE["token1"] = d["access_token"]
    STATE["hdr1"] = {"Authorization": f"Bearer {d['access_token']}"}
    STATE["org1_slug"] = d["user"]["org_slug"]


def t04_register_org2_for_isolation():
    r = client.post(
        "/api/auth/register",
        json={
            "org_name": "Rival Corp",
            "full_name": "Rival Owner",
            "email": "owner@rival-corp.test",
            "password": "AnotherPassword#2026",
        },
    )
    assert r.status_code == 201, r.text
    STATE["hdr2"] = {"Authorization": f"Bearer {r.json()['access_token']}"}


def t05_brand_config_get_and_update():
    r = client.get("/api/brand", headers=STATE["hdr1"])
    assert r.status_code == 200
    assert r.json()["brand_name"] == "NEXORA OS"
    r2 = client.patch(
        "/api/brand",
        headers=STATE["hdr1"],
        json={
            "brand_name": "NEXORA Enterprise",
            "tagline": "AI-First Business OS",
            "primary_accent": "#6366f1",
            "support_email": "help@nexora-alpha.test",
            "default_language": "hi",
        },
    )
    assert r2.status_code == 200, r2.text
    r3 = client.get("/api/brand", headers=STATE["hdr1"])
    assert r3.json()["brand_name"] == "NEXORA Enterprise"
    assert r3.json()["default_language"] == "hi"
    # Verify org2 still sees default brand (tenant isolation)
    r4 = client.get("/api/brand", headers=STATE["hdr2"])
    assert r4.json()["brand_name"] == "NEXORA OS"


def t06_email_verification_flow():
    r = client.post("/api/auth/verify-email/request", headers=STATE["hdr1"])
    assert r.status_code == 200, r.text
    token = r.json()["dev_token_preview"]
    assert token
    r2 = client.post("/api/auth/verify-email/confirm", headers=STATE["hdr1"], json={"token": token})
    assert r2.status_code == 200 and r2.json()["email_verified"] is True
    # Reusing token must fail
    r3 = client.post("/api/auth/verify-email/confirm", headers=STATE["hdr1"], json={"token": token})
    assert r3.status_code == 400


def t07_2fa_setup_verify_and_recovery_codes():
    r = client.post("/api/auth/2fa/setup", headers=STATE["hdr1"])
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    code = security.compute_totp(secret)
    r2 = client.post("/api/auth/2fa/verify", headers=STATE["hdr1"], json={"code": code})
    assert r2.status_code == 200, r2.text

    rc = client.post("/api/auth/2fa/recovery-codes", headers=STATE["hdr1"])
    assert rc.status_code == 200, rc.text
    codes = rc.json()["recovery_codes"]
    assert len(codes) == 8

    rv = client.post("/api/auth/2fa/verify-recovery", headers=STATE["hdr1"], json={"recovery_code": codes[0]})
    assert rv.status_code == 200 and rv.json()["verified"] is True
    # One-time use check
    rv_dup = client.post("/api/auth/2fa/verify-recovery", headers=STATE["hdr1"], json={"recovery_code": codes[0]})
    assert rv_dup.status_code == 400


def t08_crm_customer_and_lead_pipeline():
    c = client.post(
        "/api/customers",
        headers=STATE["hdr1"],
        json={"name": "Aarav Mehta", "company": "Bhopal TechWorks", "email": "aarav@techworks.in", "category": "Enterprise"},
    )
    assert c.status_code == 201, c.text
    STATE["cust_id"] = c.json()["id"]

    l = client.post(
        "/api/leads",
        headers=STATE["hdr1"],
        json={"name": "Priya Nair", "company": "Indore Retail", "source": "website", "stage": "qualified", "score": 88, "estimated_value": 125000},
    )
    assert l.status_code == 201, l.text
    STATE["lead_id"] = l.json()["id"]


def t09_finance_pnl_invoices_and_subscriptions():
    r1 = client.post(
        "/api/finance/records",
        headers=STATE["hdr1"],
        json={"record_type": "INCOME", "category": "SaaS", "amount": 50000, "description": "Annual Retainer", "record_date": "2026-12-10", "is_forecast": False},
    )
    assert r1.status_code == 201
    r2 = client.post(
        "/api/finance/records",
        headers=STATE["hdr1"],
        json={"record_type": "EXPENSE", "category": "Cloud", "amount": 4000, "description": "Domain & Backups", "record_date": "2026-12-12", "is_forecast": False},
    )
    assert r2.status_code == 201
    inv = client.post(
        "/api/invoices",
        headers=STATE["hdr1"],
        json={"customer_id": STATE["cust_id"], "customer_name": "Aarav Mehta", "amount": 25000, "tax_amount": 4500, "due_date": "2026-12-01"},
    )
    assert inv.status_code == 201
    pnl = client.get("/api/finance/pnl", headers=STATE["hdr1"])
    assert pnl.status_code == 200
    assert pnl.json()["total_income"] == 50000


def t10_projects_tasks_and_workflows():
    p = client.post("/api/projects", headers=STATE["hdr1"], json={"name": "Client Portal Rollout", "budget": 80000, "progress": 45})
    assert p.status_code == 201
    wf = client.post("/api/workflows", headers=STATE["hdr1"], json={"name": "Auto-Welcome Lead", "trigger_event": "lead.created", "action_type": "notify_team"})
    assert wf.status_code == 201
    trig = client.post(f"/api/workflows/{wf.json()['id']}/trigger", headers=STATE["hdr1"])
    assert trig.status_code == 200


def t11_support_tickets_and_analytics():
    t1 = client.post("/api/support/tickets", headers=STATE["hdr1"], json={"customer_name": "Aarav Mehta", "subject": "Invoice GST query", "priority": "HIGH", "description": "Need GSTIN on PDF"})
    assert t1.status_code == 201
    tid = t1.json()["id"]
    t2 = client.post("/api/support/tickets", headers=STATE["hdr1"], json={"customer_name": "Priya Nair", "subject": "Onboarding walkthrough", "priority": "LOW"})
    assert t2.status_code == 201
    u = client.patch(f"/api/support/tickets/{tid}", headers=STATE["hdr1"], json={"status": "RESOLVED"})
    assert u.status_code == 200
    an = client.get("/api/support/analytics", headers=STATE["hdr1"])
    assert an.status_code == 200
    assert an.json()["total_tickets"] == 2
    assert an.json()["resolved_tickets"] == 1
    assert an.json()["resolution_rate_pct"] == 50.0


def t12_six_specialized_ai_agents_and_history():
    lst = client.get("/api/ai/agents", headers=STATE["hdr1"])
    assert lst.status_code == 200
    assert len(lst.json()["agents"]) == 6

    for aid, msg in [
        ("sales", "Create a follow-up task for my top lead"),
        ("marketing", "Summarize my lead sources"),
        ("finance", "Analyze revenue and overdue invoices"),
        ("analyst", "Give me an executive business summary"),
        ("support", "Draft a reply for open tickets"),
        ("project", "Show open projects and tasks"),
    ]:
        r = client.post(f"/api/ai/agents/{aid}/chat", headers=STATE["hdr1"], json={"message": msg})
        assert r.status_code == 200, f"{aid}: {r.text}"
        d = r.json()
        assert "real_data" in d and "ai_suggestions" in d and "data_disclaimer" in d
        if aid == "sales":
            assert len(d["actions_taken"]) == 1

    hist = client.get("/api/ai/history", headers=STATE["hdr1"])
    assert hist.status_code == 200
    assert len(hist.json()["messages"]) == 12  # 6 user + 6 assistant


def t13_rbac_viewer_blocked_from_finance_agent_and_brand():
    inv = client.post(
        "/api/team/invite",
        headers=STATE["hdr1"],
        json={"full_name": "Viewer User", "email": "viewer@nexora-alpha.test", "password": "ViewerPassword#2026", "role": "member"},
    )
    assert inv.status_code == 201, inv.text
    lg = client.post("/api/auth/login", json={"email": "viewer@nexora-alpha.test", "password": "ViewerPassword#2026"})
    assert lg.status_code == 200
    vhdr = {"Authorization": f"Bearer {lg.json()['access_token']}"}

    r_fin = client.post("/api/ai/agents/finance/chat", headers=vhdr, json={"message": "Show revenue"})
    assert r_fin.status_code == 403
    r_brand = client.patch("/api/brand", headers=vhdr, json={"brand_name": "Hacked"})
    assert r_brand.status_code == 403


def t14_document_allowlist_and_malware_rejection():
    # Safe PDF upload succeeds
    ok = client.post(
        "/api/documents/upload",
        headers=STATE["hdr1"],
        files={"file": ("proposal.pdf", b"%PDF-1.4 sample contract content", "application/pdf")},
    )
    assert ok.status_code == 201, ok.text

    # Blocked executable/script upload fails
    bad_ext = client.post(
        "/api/documents/upload",
        headers=STATE["hdr1"],
        files={"file": ("evil.sh", b"#!/bin/sh\nrm -rf /", "text/x-shellscript")},
    )
    assert bad_ext.status_code == 400

    # EICAR malware test signature rejected even inside .txt
    eicar = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    bad_av = client.post(
        "/api/documents/upload",
        headers=STATE["hdr1"],
        files={"file": ("eicar.txt", eicar, "text/plain")},
    )
    assert bad_av.status_code == 400


def t15_payments_architecture_and_live_safety_lock():
    cfg = client.get("/api/payments/config", headers=STATE["hdr1"])
    assert cfg.status_code == 200
    assert cfg.json()["live_payments_enabled"] is False
    chk = client.post("/api/payments/create-checkout", headers=STATE["hdr1"], json={"plan_id": "growth", "provider": "razorpay"})
    assert chk.status_code == 200
    assert chk.json()["status"] == "disabled_pending_approval"


def t16_storage_status_and_realtime_websocket():
    st = client.get("/api/storage/status", headers=STATE["hdr1"])
    assert st.status_code == 200 and st.json()["durable_across_deploys"] is False
    ev = client.get("/api/realtime/events", headers=STATE["hdr1"])
    assert ev.status_code == 200

    with client.websocket_connect(f"/ws/events?token={STATE['token1']}") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "connected"
        ws.send_text("ping")
        pong = ws.receive_json()
        assert pong["type"] == "pong"


def t17_pwa_manifest_and_service_worker():
    m = client.get("/manifest.json")
    assert m.status_code == 200 and "NEXORA" in m.text
    sw = client.get("/sw.js")
    assert sw.status_code == 200
    fav = client.get("/favicon.svg")
    assert fav.status_code == 200


def t18_tenant_isolation_cross_org_zero_leak():
    c2 = client.get("/api/customers", headers=STATE["hdr2"]).json()
    l2 = client.get("/api/leads", headers=STATE["hdr2"]).json()
    h2 = client.get("/api/ai/history", headers=STATE["hdr2"]).json()
    assert len(c2) == 0 and len(l2) == 0 and len(h2["messages"]) == 0


def t19_restart_persistence_verification():
    """Simulate full application restart and verify database records persist intact."""
    importlib.reload(database)
    importlib.reload(main)
    fresh_client = TestClient(main.app)
    # Verify customer, lead, brand override, and AI history all survived restart
    c = fresh_client.get("/api/customers", headers=STATE["hdr1"])
    assert c.status_code == 200 and len(c.json()) == 1 and c.json()[0]["name"] == "Aarav Mehta"
    b = fresh_client.get("/api/brand", headers=STATE["hdr1"])
    assert b.status_code == 200 and b.json()["brand_name"] == "NEXORA Enterprise"
    h = fresh_client.get("/api/ai/history", headers=STATE["hdr1"])
    assert h.status_code == 200 and len(h.json()["messages"]) == 12


def t20_postgres_sql_translation_unit_check():
    pg_sql = database._translate_sql_for_pg("CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT); SELECT * FROM t WHERE id = ?")
    assert "SERIAL PRIMARY KEY" in pg_sql and "%s" in pg_sql and "?" not in pg_sql


TESTS = [
    ("01. V5 Health & Status", t01_health_and_v5_status),
    ("02. Migration Idempotency", t02_migration_idempotency),
    ("03. Register Org 1 Owner", t03_register_org1_owner),
    ("04. Register Org 2 Tenant", t04_register_org2_for_isolation),
    ("05. Configurable Brand Get/Update & Isolation", t05_brand_config_get_and_update),
    ("06. Email Verification One-Time Flow", t06_email_verification_flow),
    ("07. 2FA TOTP + Recovery Codes", t07_2fa_setup_verify_and_recovery_codes),
    ("08. CRM Customers & Leads", t08_crm_customer_and_lead_pipeline),
    ("09. Finance P&L & Invoices", t09_finance_pnl_invoices_and_subscriptions),
    ("10. Projects, Tasks & Workflows", t10_projects_tasks_and_workflows),
    ("11. Support Tickets & Resolution Analytics", t11_support_tickets_and_analytics),
    ("12. 6 Specialized AI Agents + Persisted History", t12_six_specialized_ai_agents_and_history),
    ("13. RBAC Viewer Restrictions (AI Finance & Brand)", t13_rbac_viewer_blocked_from_finance_agent_and_brand),
    ("14. Document Allowlist & EICAR Malware Rejection", t14_document_allowlist_and_malware_rejection),
    ("15. Payment Gateway Architecture & Live Safety Lock", t15_payments_architecture_and_live_safety_lock),
    ("16. Storage Status & Real-Time WebSocket Hub", t16_storage_status_and_realtime_websocket),
    ("17. PWA Manifest, Service Worker & Favicon", t17_pwa_manifest_and_service_worker),
    ("18. Cross-Tenant Zero Data Leak", t18_tenant_isolation_cross_org_zero_leak),
    ("19. App Restart Persistence Verification", t19_restart_persistence_verification),
    ("20. PostgreSQL SQL/Placeholder Translation", t20_postgres_sql_translation_unit_check),
]

for tname, tfn in TESTS:
    run_test(tname, tfn)

passed = sum(1 for _, ok, _ in RESULTS if ok)
print(f"\nSUMMARY: {passed}/{len(RESULTS)} NEXORA OS v5.0 test suites passed.")
sys.exit(0 if passed == len(RESULTS) else 1)
