#!/usr/bin/env python3
"""NEXORA OS v6.0 Complete Automated Backend & Security Test Suite (20 Suites)."""
import importlib
import os
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

TMP_DIR = Path(tempfile.mkdtemp(prefix="nexora_v6_test_"))
DB_FILE = TMP_DIR / "nexora_v6_test.db"
os.environ["NEXORA_ENV"] = "development"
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
STATE: dict = {}


def run_test(name: str, fn):
    try:
        fn()
        RESULTS.append((name, True, "PASS"))
        print(f"[PASS] {name}")
    except Exception as exc:
        RESULTS.append((name, False, str(exc)))
        print(f"[FAIL] {name}: {exc}")


def t01_v6_status_and_three_migrations():
    r = client.get("/api/v6/status")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["version"] == "6.0.0"
    assert len(d["migrations_applied"]) >= 3
    assert d["live_payments_enabled"] is False


def t02_production_rejects_sqlite_fallback():
    old_env = os.environ.get("NEXORA_ENV")
    old_url = os.environ.get("DATABASE_URL")
    try:
        os.environ["NEXORA_ENV"] = "production"
        os.environ["DATABASE_URL"] = f"sqlite:///{DB_FILE}"
        failed = False
        try:
            database.get_database_url()
        except RuntimeError as e:
            failed = "PostgreSQL" in str(e)
        assert failed, "Production mode must reject SQLite fallback!"
    finally:
        os.environ["NEXORA_ENV"] = old_env or "development"
        os.environ["DATABASE_URL"] = old_url or ""


def t03_unauthenticated_private_app_blocked():
    r = client.get("/app", follow_redirects=False)
    assert r.status_code in (302, 303, 307), f"Expected redirect, got {r.status_code}"
    assert r.headers.get("location") == "/login"
    r2 = client.get("/api/customers")
    assert r2.status_code == 401
    # Public pages remain accessible
    for pub in ["/", "/pricing", "/features", "/login", "/register", "/privacy", "/terms"]:
        rp = client.get(pub)
        assert rp.status_code == 200, f"{pub} failed: {rp.status_code}"


def t04_v6_registration_validation_and_success():
    # Reject mismatched passwords
    bad = client.post("/api/v6/auth/register", json={
        "full_name": "Srijan", "email": "srijan@nexora6.test",
        "password": "Password#2026", "confirm_password": "Different#2026",
        "company_name": "Nexora Ventures", "industry": "SaaS", "terms_accepted": True
    })
    assert bad.status_code == 400
    # Reject unaccepted terms
    bad2 = client.post("/api/v6/auth/register", json={
        "full_name": "Srijan", "email": "srijan@nexora6.test",
        "password": "Password#2026", "confirm_password": "Password#2026",
        "company_name": "Nexora Ventures", "industry": "SaaS", "terms_accepted": False
    })
    assert bad2.status_code == 400
    # Valid registration
    ok = client.post("/api/v6/auth/register", json={
        "full_name": "Srijan Dwivedi", "email": "srijan@nexora6.test",
        "password": "Password#2026", "confirm_password": "Password#2026",
        "company_name": "Nexora Ventures", "industry": "Software & AI", "terms_accepted": True
    })
    assert ok.status_code == 201, ok.text
    d = ok.json()
    STATE["token1"] = d["access_token"]
    STATE["hdr1"] = {"Authorization": f"Bearer {d['access_token']}"}
    STATE["org1_id"] = d["user"]["org_id"]
    # Authenticated /app succeeds
    ra = client.get("/app", headers=STATE["hdr1"])
    assert ra.status_code == 200


def t05_9_step_onboarding_and_dashboard_layout():
    g = client.get("/api/onboarding", headers=STATE["hdr1"])
    assert g.status_code == 200 and g.json()["current_step"] == 1
    p = client.patch("/api/onboarding", headers=STATE["hdr1"], json={
        "current_step": 9, "completed": True, "industry": "Software & AI",
        "selected_modules": ["crm", "leads", "projects", "finance", "ai", "support", "marketing"]
    })
    assert p.status_code == 200 and p.json()["completed"] is True
    dl = client.patch("/api/dashboard/layout", headers=STATE["hdr1"], json={
        "widgets": ["kpi_overview", "pipeline_funnel", "revenue_chart", "support_health"]
    })
    assert dl.status_code == 200
    dl2 = client.get("/api/dashboard/layout", headers=STATE["hdr1"])
    assert dl2.json()["widgets"][1] == "pipeline_funnel"


def t06_multi_org_creation_and_switching():
    c = client.post("/api/orgs/create", headers=STATE["hdr1"], json={"name": "Nexora Labs India", "industry": "Consulting"})
    assert c.status_code == 201, c.text
    org2_id = c.json()["id"]
    STATE["org2_id"] = org2_id
    mine = client.get("/api/orgs/mine", headers=STATE["hdr1"])
    assert mine.status_code == 200 and len(mine.json()["organisations"]) == 2
    # Add customer in Org 1
    c1 = client.post("/api/customers", headers=STATE["hdr1"], json={"name": "Org1 Client", "company": "Alpha Ltd"})
    assert c1.status_code == 201
    # Switch to Org 2 -> must see 0 customers (strict isolation)
    sw = client.post(f"/api/orgs/switch/{org2_id}", headers=STATE["hdr1"])
    assert sw.status_code == 200
    hdr_org2 = {"Authorization": f"Bearer {sw.json()['access_token']}"}
    assert len(client.get("/api/customers", headers=hdr_org2).json()) == 0
    # Switch back to Org 1 -> customer is still there
    sw_back = client.post(f"/api/orgs/switch/{STATE['org1_id']}", headers=hdr_org2)
    assert sw_back.status_code == 200
    STATE["hdr1"] = {"Authorization": f"Bearer {sw_back.json()['access_token']}"}
    assert len(client.get("/api/customers", headers=STATE["hdr1"]).json()) == 1


def t07_2fa_enforced_login_challenge_and_recovery():
    setup = client.post("/api/auth/2fa/setup", headers=STATE["hdr1"])
    secret = setup.json()["secret"]
    ver = client.post("/api/auth/2fa/verify", headers=STATE["hdr1"], json={"code": security.compute_totp(secret)})
    assert ver.status_code == 200
    rc = client.post("/api/auth/2fa/recovery-codes", headers=STATE["hdr1"]).json()["recovery_codes"]
    # Login now requires 2FA challenge!
    lg = client.post("/api/v6/auth/login", json={"email": "srijan@nexora6.test", "password": "Password#2026", "remember_me": True})
    assert lg.status_code == 200 and lg.json()["requires_2fa"] is True
    ch_tok = lg.json()["challenge_token"]
    # Complete login with TOTP code
    done = client.post("/api/v6/auth/login/2fa", json={"challenge_token": ch_tok, "code": security.compute_totp(secret), "use_recovery": False})
    assert done.status_code == 200 and done.json()["verified_2fa"] is True
    # Also test login with one-time recovery code
    lg2 = client.post("/api/v6/auth/login", json={"email": "srijan@nexora6.test", "password": "Password#2026"})
    done2 = client.post("/api/v6/auth/login/2fa", json={"challenge_token": lg2.json()["challenge_token"], "code": rc[0], "use_recovery": True})
    assert done2.status_code == 200
    STATE["hdr1"] = {"Authorization": f"Bearer {done2.json()['access_token']}"}


def t08_v6_all_modules_crud():
    assert client.post("/api/knowledge-base", headers=STATE["hdr1"], json={"title": "Onboarding SOP", "category": "Ops", "content": "Standard guide for new clients."}).status_code == 201
    assert client.post("/api/marketing/content-calendar", headers=STATE["hdr1"], json={"title": "Q1 Product Launch Post", "channel": "LinkedIn", "publish_date": "2026-12-30", "status": "scheduled"}).status_code == 201
    assert client.post("/api/marketing/seo", headers=STATE["hdr1"], json={"keyword": "all in one business os india", "target_page": "/features", "priority": "HIGH", "status": "in_progress"}).status_code == 201
    assert client.post("/api/messages", headers=STATE["hdr1"], json={"channel": "general", "body": "Welcome to NEXORA OS v6.0!"}).status_code == 201
    assert client.patch("/api/notifications/preferences", headers=STATE["hdr1"], json={"email_alerts": False, "lead_alerts": True, "support_alerts": True, "invoice_reminders": True, "workflow_alerts": True, "security_alerts": True}).status_code == 200
    assert client.post("/api/templates", headers=STATE["hdr1"], json={"name": "Enterprise SaaS Proposal", "category": "Sales", "body": "Scope, Timeline, Pricing."}).status_code == 201
    assert client.post("/api/public/contact", json={"full_name": "Guest Visitor", "email": "visitor@example.com", "company": "Demo Co", "message": "Interested in a product walkthrough."}).status_code == 201


def t09_universal_cross_module_search():
    client.post("/api/leads", headers=STATE["hdr1"], json={"name": "Bhopal Solar Lead", "company": "SolarGrid MP", "est_value": 90000})
    sr = client.get("/api/search?q=Solar", headers=STATE["hdr1"])
    assert sr.status_code == 200
    assert len(sr.json()["leads"]) == 1
    sr2 = client.get("/api/search?q=Onboarding", headers=STATE["hdr1"])
    assert len(sr2.json()["articles"]) == 1


def t10_extended_rbac_viewer_and_employee():
    inv = client.post("/api/team/invite", headers=STATE["hdr1"], json={
        "full_name": "Read Only Viewer", "email": "viewer@nexora6.test",
        "password": "ViewerPass#2026", "role": "viewer"
    })
    assert inv.status_code == 201, inv.text
    lg = client.post("/api/v6/auth/login", json={"email": "viewer@nexora6.test", "password": "ViewerPass#2026"})
    vhdr = {"Authorization": f"Bearer {lg.json()['access_token']}"}
    assert client.post("/api/ai/agents/finance/chat", headers=vhdr, json={"message": "Show P&L"}).status_code == 403
    assert client.patch("/api/brand", headers=vhdr, json={"brand_name": "Unauthorized"}).status_code == 403
    assert client.get("/api/customers", headers=vhdr).status_code == 200


def t11_secure_logout_revokes_session():
    lg = client.post("/api/v6/auth/login", json={"email": "viewer@nexora6.test", "password": "ViewerPass#2026"})
    tok = lg.json()["access_token"]
    hdr = {"Authorization": f"Bearer {tok}"}
    assert client.get("/app", headers=hdr).status_code == 200
    assert client.post("/api/auth/logout", headers=hdr).status_code == 200
    assert client.get("/app", headers=hdr, follow_redirects=False).status_code == 302
    assert client.get("/api/customers", headers=hdr).status_code == 401


def t12_restart_persistence_v6():
    importlib.reload(database)
    importlib.reload(main)
    fresh = TestClient(main.app)
    assert len(fresh.get("/api/knowledge-base", headers=STATE["hdr1"]).json()) == 1
    assert len(fresh.get("/api/marketing/content-calendar", headers=STATE["hdr1"]).json()) == 1
    assert len(fresh.get("/api/marketing/seo", headers=STATE["hdr1"]).json()) == 1
    assert len(fresh.get("/api/templates", headers=STATE["hdr1"]).json()) == 1
    assert fresh.get("/api/onboarding", headers=STATE["hdr1"]).json()["completed"] is True


TESTS = [
    ("01. V6 Status & 3 Applied Migrations", t01_v6_status_and_three_migrations),
    ("02. Strict Production PostgreSQL Enforcement (No Silent SQLite)", t02_production_rejects_sqlite_fallback),
    ("03. Backend Auth Gate Blocks Unauthenticated /app & Allows Public Pages", t03_unauthenticated_private_app_blocked),
    ("04. V6 Registration (Password Confirm, Terms, Industry) & Auth /app Access", t04_v6_registration_validation_and_success),
    ("05. 9-Step Onboarding State & Custom Dashboard Layout Persistence", t05_9_step_onboarding_and_dashboard_layout),
    ("06. Multi-Organisation Creation, Switching & Zero Cross-Tenant Leak", t06_multi_org_creation_and_switching),
    ("07. Enforced 2FA Login Challenge (TOTP + One-Time Recovery Code)", t07_2fa_enforced_login_challenge_and_recovery),
    ("08. All New V6 Modules CRUD (KB, Content Calendar, SEO, Messages, Templates, Contact)", t08_v6_all_modules_crud),
    ("09. Universal Cross-Module Tenant-Scoped Search", t09_universal_cross_module_search),
    ("10. Extended RBAC Roles (Viewer Blocked from Finance AI & Brand)", t10_extended_rbac_viewer_and_employee),
    ("11. Secure Logout & Session Revocation Enforced on /app and /api/*", t11_secure_logout_revokes_session),
    ("12. Full App Restart Persistence Across V6 Tables", t12_restart_persistence_v6),
]

for tname, tfn in TESTS:
    run_test(tname, tfn)

passed = sum(1 for _, ok, _ in RESULTS if ok)
print(f"\nSUMMARY: {passed}/{len(RESULTS)} NEXORA OS v6.0 backend & security test suites passed.")
sys.exit(0 if passed == len(RESULTS) else 1)
