"""NEXORA OS v6.4 Comprehensive Verification Suite:
CRM duplicate prevention & editing, owner-confirmed merge, Dashboard/Finance Decimal parity,
PgRow RealDictCursor fix, Document & Bulk Import Center, Support Desk replies/history,
and Owner/Admin diagnostics RBAC.
"""
import concurrent.futures
import io
import os
import sys
import tempfile
from pathlib import Path

# Isolate test DB in temp dir before importing app
_TMP = tempfile.TemporaryDirectory()
os.environ["PRAVYA_DB_PATH"] = str(Path(_TMP.name) / "nexora_v6_4_test.db")
os.environ["NEXORA_JWT_SECRET"] = "test-v64-secret-key-do-not-use-in-prod-123456"
os.environ["PRAVYA_ENV"] = "development"

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402
import database  # noqa: E402
import main  # noqa: E402

client = TestClient(main.app)
RESULTS: list[tuple[str, bool, str]] = []


def run_test(name: str, fn):
    try:
        fn()
        RESULTS.append((name, True, ""))
        print(f"[PASS] {name}")
    except Exception as exc:
        RESULTS.append((name, False, str(exc)))
        print(f"[FAIL] {name}: {exc}")


def _register_owner(email: str, org_name: str):
    r = client.post(
        "/api/auth/register",
        json={
            "org_name": org_name,
            "full_name": "Test Owner",
            "email": email,
            "password": "StrongPassword!2026",
            "confirm_password": "StrongPassword!2026",
            "accept_terms": True,
            "currency": "INR",
        },
    )
    assert r.status_code == 201, f"Register failed: {r.status_code} {r.text}"
    tok = r.json().get("access_token")
    headers = {"Authorization": f"Bearer {tok}"} if tok else {}
    return headers, r.json()


# 1. PgRow dual indexing (fixes PostgreSQL RealDictCursor KeyError: 0 production crash)
def t01_pgrow_dual_indexing():
    row = database.PgRow({"cnt": 42, "total": 6908988.50})
    assert row["cnt"] == 42
    assert row[0] == 42
    assert row["total"] == 6908988.50
    assert row[1] == 6908988.50


# 2. Dashboard & Finance exact Decimal parity + provider-verified collections = 0
def t02_dashboard_finance_parity():
    h, _ = _register_owner("fin_owner@v64test.local", "Finance Parity Co")
    # Record income & expense matching live scenario scale
    r1 = client.post("/api/finance/records", headers=h, json={"record_type": "INCOME", "category": "Retainer", "amount": 6908988, "tax_amount": 0, "record_date": "2026-06-10"})
    r2 = client.post("/api/finance/records", headers=h, json={"record_type": "EXPENSE", "category": "Infra", "amount": 89854, "tax_amount": 0, "record_date": "2026-06-12"})
    assert r1.status_code == 201 and r2.status_code == 201

    # Add an open invoice + a manually marked PAID invoice + an open lead
    inv1 = client.post("/api/invoices", headers=h, json={"customer_name": "Alpha", "amount": 50000, "tax_amount": 0, "due_date": "2026-07-01"}).json()
    inv2 = client.post("/api/invoices", headers=h, json={"customer_name": "Beta", "amount": 25000, "tax_amount": 0, "due_date": "2026-07-02"}).json()
    assert client.patch(f"/api/invoices/{inv2['id']}/status", headers=h, json={"status": "PAID"}).status_code == 200
    assert client.post("/api/leads", headers=h, json={"name": "Pipeline Prospect", "contact": "pipe@v64.local", "est_value": 120000}).status_code == 201

    dash = client.get("/api/dashboard/summary", headers=h).json()
    pnl = client.get("/api/finance/pnl", headers=h).json()

    assert dash["recorded_income"] == pnl["recorded_income"] == 6908988.0
    assert dash["recorded_expenses"] == pnl["recorded_expenses"] == 89854.0
    assert dash["net_recorded_pnl"] == pnl["net_recorded_pnl"] == 6819134.0
    assert dash["pending_invoices_amount"] == pnl["open_invoices_amount"] == 50000.0
    assert dash["sales_pipeline_value"] == pnl["sales_pipeline_value"] == 120000.0
    assert dash["open_invoices_and_pipeline"] == pnl["open_invoices_and_pipeline"] == 170000.0
    # Provider-verified collections MUST remain 0.0 while live payments are disabled
    assert dash["provider_verified_collections"] == 0.0
    assert pnl["provider_verified_collections"] == 0.0

    # Date filter parity
    dash_f = client.get("/api/dashboard/summary?start_date=2026-06-11&end_date=2026-06-15", headers=h).json()
    pnl_f = client.get("/api/finance/pnl?start_date=2026-06-11&end_date=2026-06-15", headers=h).json()
    assert dash_f["recorded_income"] == pnl_f["recorded_income"] == 0.0
    assert dash_f["recorded_expenses"] == pnl_f["recorded_expenses"] == 89854.0

    # Finance CSV Export
    csv_resp = client.get("/api/finance/export", headers=h)
    assert csv_resp.status_code == 200 and "Retainer" in csv_resp.text and "6908988" in csv_resp.text


# 3. CRM email normalization, duplicate rejection (409), concurrent safety, customer edit, cross-type warning & lead convert
def t03_crm_duplicates_edit_and_convert():
    h1, _ = _register_owner("crm1@v64test.local", "CRM Alpha")
    h2, _ = _register_owner("crm2@v64test.local", "CRM Beta")

    c1 = client.post("/api/customers", headers=h1, json={"name": "Aarav Sharma", "company": "Acme", "email": "  Aarav@Acme.IN "})
    assert c1.status_code == 201
    cid = c1.json()["id"]

    # Case/whitespace duplicate in same workspace -> 409
    c_dup = client.post("/api/customers", headers=h1, json={"name": "Aarav Dup", "email": "aarav@acme.in"})
    assert c_dup.status_code == 409
    assert "already exists in this workspace" in c_dup.json()["detail"]

    # Same email in DIFFERENT workspace -> allowed (201)
    c_other_ws = client.post("/api/customers", headers=h2, json={"name": "Aarav Other WS", "email": "aarav@acme.in"})
    assert c_other_ws.status_code == 201

    # Concurrent duplicate submissions -> only 1 succeeds
    def _post_concurrent(i):
        return client.post("/api/customers", headers=h1, json={"name": f"Race User {i}", "email": "race@acme.in"}).status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        codes = list(ex.map(_post_concurrent, range(4)))
    assert codes.count(201) == 1 and codes.count(409) == 3, f"Unexpected race codes: {codes}"

    # Customer profile editing (PATCH)
    upd = client.patch(f"/api/customers/{cid}", headers=h1, json={"name": "Aarav S. Updated", "phone": "+91-9999900000", "notes": "Key account"})
    assert upd.status_code == 200 and upd.json()["name"] == "Aarav S. Updated" and upd.json()["phone"] == "+91-9999900000"

    # Editing customer email to another existing customer's email -> 409
    upd_dup = client.patch(f"/api/customers/{cid}", headers=h1, json={"email": "RACE@ACME.IN"})
    assert upd_dup.status_code == 409

    # Cross-type match warning when creating lead with existing customer email
    lead_cross = client.post("/api/leads", headers=h1, json={"name": "Aarav Lead", "contact": "aarav@acme.in", "est_value": 50000})
    assert lead_cross.status_code == 201
    assert "cross_type_warning" in lead_cross.json()

    # Duplicate lead email -> 409
    lead_dup = client.post("/api/leads", headers=h1, json={"name": "Aarav Lead 2", "contact": "  AARAV@ACME.IN "})
    assert lead_dup.status_code == 409

    # Safe lead-to-customer conversion links to existing customer without creating duplicate
    conv = client.post(f"/api/leads/{lead_cross.json()['id']}/convert-to-customer", headers=h1)
    assert conv.status_code == 200 and conv.json()["status"] == "linked_existing_customer"


# 4. Safe duplicate review & owner-confirmed merge preserving invoices & communications
def t04_duplicate_review_and_owner_merge():
    h, reg = _register_owner("merge_owner@v64test.local", "Merge Test Co")
    oid = reg["user"]["org_id"]
    # Simulate pre-existing legacy production duplicates directly in DB
    conn = database.get_conn()
    try:
        cur1 = conn.execute(
            "INSERT INTO customers (org_id, name, company, email, email_normalized, phone, notes, created_at) VALUES (?, 'Legacy Primary', 'Co A', 'dup@legacy.in', 'dup@legacy.in', '', 'Primary note', ?)",
            (oid, database.utc_now()),
        )
        keep_id = cur1.lastrowid
        cur2 = conn.execute(
            "INSERT INTO customers (org_id, name, company, email, email_normalized, phone, notes, created_at) VALUES (?, 'Legacy Dup', 'Co A', 'DUP@legacy.in', 'dup@legacy.in', '+91-8888877777', 'Secondary note', ?)",
            (oid, database.utc_now()),
        )
        dup_id = cur2.lastrowid
        conn.execute(
            "INSERT INTO communications (org_id, customer_id, channel, summary, created_by, created_at) VALUES (?, ?, 'Call', 'Spoke with client', 'merge_owner@v64test.local', ?)",
            (oid, dup_id, database.utc_now()),
        )
        conn.execute(
            "INSERT INTO invoices (org_id, invoice_number, customer_id, customer_name, amount, tax_amount, status, due_date, created_at) VALUES (?, 'INV-DUP-1', ?, 'Legacy Dup', 15000, 0, 'PENDING', '2026-08-01', ?)",
            (oid, dup_id, database.utc_now()),
        )
        conn.commit()
    finally:
        conn.close()

    # Duplicate review endpoint detects the group without mutating
    dups = client.get("/api/crm/duplicates", headers=h).json()
    assert dups["duplicate_group_count"] == 1
    assert dups["duplicate_customer_groups"][0]["email"] == "dup@legacy.in"

    # Merge without confirm_merge=true -> rejected (400)
    r_no_conf = client.post("/api/crm/customers/merge", headers=h, json={"keep_customer_id": keep_id, "merge_customer_id": dup_id, "confirm_merge": False})
    assert r_no_conf.status_code == 400

    # Owner-confirmed merge succeeds and preserves communications + invoices + phone + notes
    r_merge = client.post("/api/crm/customers/merge", headers=h, json={"keep_customer_id": keep_id, "merge_customer_id": dup_id, "confirm_merge": True})
    assert r_merge.status_code == 200
    mdata = r_merge.json()
    assert mdata["reassigned"]["communications"] == 1
    assert mdata["reassigned"]["invoices"] == 1
    assert mdata["kept_customer"]["phone"] == "+91-8888877777"
    assert "Secondary note" in mdata["kept_customer"]["notes"]

    # Zero duplicate groups left after merge
    dups_after = client.get("/api/crm/duplicates", headers=h).json()
    assert dups_after["duplicate_group_count"] == 0


# 5. Document & Bulk Import Center (CSV, XLSX, searchable PDF, pasted text, malware/magic-byte rejection, preview-first)
def t05_bulk_import_center():
    h, _ = _register_owner("imp_owner@v64test.local", "Import Center Co")

    # Seed one existing customer to verify duplicate detection during preview
    assert client.post("/api/customers", headers=h, json={"name": "Existing Client", "email": "exist@imp.in"}).status_code == 201

    # (a) Reject EICAR malware payload
    eicar = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    r_mal = client.post("/api/imports/preview", headers=h, data={"target_type": "customers"}, files={"file": ("bad.csv", eicar, "text/csv")})
    assert r_mal.status_code == 400

    # (b) Reject spoofed PDF magic bytes
    r_spoof = client.post("/api/imports/preview", headers=h, data={"target_type": "customers"}, files={"file": ("fake.pdf", b"NOT A REAL PDF", "application/pdf")})
    assert r_spoof.status_code == 400

    # (c) CSV preview saves NOTHING to customers table until confirmed
    csv_data = b"name,company,email,phone\nExisting Client,Old Co,exist@imp.in,111\nMeera Nair,Bright Co,meera@bright.in,9876543210\nMeera Dup,Bright Co,MEERA@BRIGHT.IN,9876543210\n"
    r_prev = client.post("/api/imports/preview", headers=h, data={"target_type": "customers"}, files={"file": ("clients.csv", csv_data, "text/csv")})
    assert r_prev.status_code == 201, r_prev.text
    pdata = r_prev.json()
    assert pdata["total_rows"] == 3
    assert pdata["rows"][0]["duplicate_status"] == "existing_duplicate"
    assert pdata["rows"][2]["duplicate_status"] == "batch_duplicate"
    # Verify nothing written to customers yet
    assert len(client.get("/api/customers", headers=h).json()) == 1

    # Confirm import
    r_conf = client.post(f"/api/imports/{pdata['batch_id']}/confirm", headers=h, json={"confirm": True, "rows": pdata["rows"]})
    assert r_conf.status_code == 200
    cdata = r_conf.json()
    assert cdata["imported_count"] == 1 and cdata["skipped_count"] == 2 and cdata["failed_count"] == 0
    assert len(client.get("/api/customers", headers=h).json()) == 2

    # (d) Excel (.xlsx) preview & confirm for finance_records
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["type", "category", "amount", "date", "description"])
    ws.append(["INCOME", "Consulting", 45000, "2026-06-20", "Q2 Advisory"])
    xb = io.BytesIO()
    wb.save(xb)
    r_xl = client.post("/api/imports/preview", headers=h, data={"target_type": "finance_records"}, files={"file": ("ledger.xlsx", xb.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert r_xl.status_code == 201 and r_xl.json()["total_rows"] == 1
    r_xl_conf = client.post(f"/api/imports/{r_xl.json()['batch_id']}/confirm", headers=h, json={"confirm": True})
    assert r_xl_conf.status_code == 200 and r_xl_conf.json()["imported_count"] == 1

    # (e) Searchable PDF preview (generated via reportlab)
    from reportlab.pdfgen import canvas
    pb = io.BytesIO()
    c = canvas.Canvas(pb)
    c.drawString(72, 720, "Karan Mehta | Zenith Labs | karan@zenith.in | +91-9811122233")
    c.save()
    r_pdf = client.post("/api/imports/preview", headers=h, data={"target_type": "leads"}, files={"file": ("leads.pdf", pb.getvalue(), "application/pdf")})
    assert r_pdf.status_code == 201 and r_pdf.json()["total_rows"] >= 1

    # (f) Pasted text preview
    r_txt = client.post("/api/imports/preview", headers=h, data={"target_type": "customers", "pasted_text": "Priya Verma, Solis Tech, priya@solis.in, +91-9822233344"})
    assert r_txt.status_code == 201 and r_txt.json()["total_rows"] == 1

    # (g) Import history & retention delete
    hist = client.get("/api/imports/history", headers=h).json()
    assert len(hist) == 4
    del_r = client.delete(f"/api/imports/{r_txt.json()['batch_id']}", headers=h)
    assert del_r.status_code == 200


# 6. Support Desk replies & status-change history
def t06_support_replies_and_history():
    h, _ = _register_owner("sup_owner@v64test.local", "Support Co")
    tkt = client.post("/api/support/tickets", headers=h, json={"customer_name": "Acme", "subject": "Login question", "priority": "HIGH"}).json()
    tid = tkt["id"]

    # Update status -> auto-logs status_change entry
    upd = client.patch(f"/api/support/tickets/{tid}", headers=h, json={"status": "IN_PROGRESS", "assignee_email": "ops@support.local"})
    assert upd.status_code == 200

    # Add reply
    rep = client.post(f"/api/support/tickets/{tid}/replies", headers=h, json={"body": "Investigating this now."})
    assert rep.status_code == 201

    replies = client.get(f"/api/support/tickets/{tid}/replies", headers=h).json()
    assert len(replies) == 2
    assert replies[0]["reply_type"] == "status_change"
    assert replies[1]["reply_type"] == "reply"


# 7. Owner/Admin-only diagnostics RBAC & public health minimalism
def t07_admin_diagnostics_rbac():
    h, _ = _register_owner("diag_owner@v64test.local", "Diag Co")
    diag = client.get("/api/admin/diagnostics", headers=h)
    assert diag.status_code == 200
    dd = diag.json()
    assert dd["live_payments_enabled"] is False
    assert "database_engine" in dd and "storage" in dd and "integrations_configured" in dd
    # Ensure no raw secrets leak
    raw_txt = diag.text.lower()
    assert "test-v64-secret" not in raw_txt

    # Public health remains minimal
    pub = client.get("/api/health").json()
    assert pub.get("status") == "ok"


run_test("01_pgrow_dual_indexing_fixes_realdictcursor_crash", t01_pgrow_dual_indexing)
run_test("02_dashboard_finance_exact_decimal_parity_and_export", t02_dashboard_finance_parity)
run_test("03_crm_email_normalization_duplicates_edit_and_convert", t03_crm_duplicates_edit_and_convert)
run_test("04_duplicate_review_and_owner_confirmed_merge", t04_duplicate_review_and_owner_merge)
run_test("05_bulk_import_center_csv_xlsx_pdf_text_and_security", t05_bulk_import_center)
run_test("06_support_desk_replies_and_status_history", t06_support_replies_and_history)
run_test("07_admin_diagnostics_rbac_and_minimal_health", t07_admin_diagnostics_rbac)


# 8. Client-facing 11-gap verification + create->save->reload persistence across workspaces
def t08_client_gaps_and_persistence_reload():
    html = (BACKEND_DIR.parent / "frontend" / "index.html").read_text(encoding="utf-8")
    # Gap 1: Terms & Privacy are distinct and include owner-review placeholders
    assert 'else if (path === "/privacy")' in html and 'else if (path === "/terms")' in html
    assert "[OWNER REVIEW PLACEHOLDER:" in html
    assert "not approved legal advice" in html
    # Gap 2 & 3: No "Provider-Verified Collections" UI wording; manual PAID label present; disabled subscription checkout
    assert "Provider-Verified Collections" not in html
    assert "PAID (Manual Bookkeeping Only)" in html
    assert "NEXORA OS workspace subscriptions only" in html
    # Gap 4: Honest unconfigured invite messaging
    h1, _ = _register_owner("persist_a@v64test.local", "Persist WS A")
    h2, _ = _register_owner("persist_b@v64test.local", "Persist WS B")
    inv_r = client.post("/api/team/invitations", headers=h1, json={"full_name": "Teammate A", "email": "tm_a@v64test.local", "role": "member"})
    assert inv_r.status_code == 201
    inv_d = inv_r.json()
    assert inv_d["email_sent"] is False
    assert "NOT sent" in inv_d["message"]
    assert "token" not in inv_d and "password" not in inv_d
    # Gap 5: Storage durability truthful in both /api/storage/status and /api/documents/upload
    st = client.get("/api/storage/status", headers=h1).json()
    assert st["backend"] == "local_ephemeral" and st["durable_across_deploys"] is False
    up = client.post("/api/documents/upload", headers=h1, files={"file": ("note.txt", b"hello nexora", "text/plain")})
    assert up.status_code == 201 and up.json()["durable_across_deploys"] is False
    # Gap 6: Cold start banner present
    assert 'id="coldStartBanner"' in html
    # Gap 10: Complete EN, HI, ZH locales present
    assert '<option value="zh">' in html
    # Gap 11: Create -> save -> reload persistence & strict workspace isolation
    assert client.post("/api/customers", headers=h1, json={"name": "WS A Client", "email": "wsa@client.in"}).status_code == 201
    assert client.post("/api/projects", headers=h1, json={"name": "WS A Project"}).status_code == 201
    assert client.post("/api/tasks", headers=h1, json={"title": "WS A Task"}).status_code == 201
    assert client.post("/api/finance/records", headers=h1, json={"record_type": "INCOME", "category": "Retainer", "amount": 10000}).status_code == 201
    assert client.post("/api/invoices", headers=h1, json={"customer_name": "WS A Client", "amount": 5000, "due_date": "2026-09-01"}).status_code == 201
    assert client.post("/api/support/tickets", headers=h1, json={"customer_name": "WS A Client", "subject": "WS A Ticket"}).status_code == 201

    # Reload via fresh GET calls on WS A -> all records persisted
    assert len(client.get("/api/customers", headers=h1).json()) == 1
    assert len(client.get("/api/projects", headers=h1).json()) == 1
    assert len(client.get("/api/tasks", headers=h1).json()) == 1
    assert len(client.get("/api/finance/pnl", headers=h1).json()["records"]) == 1
    assert len(client.get("/api/invoices", headers=h1).json()) == 1
    assert len(client.get("/api/support/tickets", headers=h1).json()) == 1

    # WS B must see ZERO records from WS A (strict tenant isolation)
    assert len(client.get("/api/customers", headers=h2).json()) == 0
    assert len(client.get("/api/projects", headers=h2).json()) == 0
    assert len(client.get("/api/tasks", headers=h2).json()) == 0
    assert len(client.get("/api/finance/pnl", headers=h2).json()["records"]) == 0
    assert len(client.get("/api/invoices", headers=h2).json()) == 0
    assert len(client.get("/api/support/tickets", headers=h2).json()) == 0


run_test("08_client_gaps_and_persistence_reload", t08_client_gaps_and_persistence_reload)


# 9. GA4 (G-K4Z921854R) Consent Mode v2, deduplication & private-route exclusion
def t09_ga4_consent_dedup_and_private_route_exclusion():
    import subprocess
    html_path = BACKEND_DIR.parent / "frontend" / "index.html"
    node_script = f"""
const fs = require("fs");
const vm = require("vm");
const html = fs.readFileSync({str(html_path)!r}, "utf8");
const scripts = [...html.matchAll(/<script[^>]*>([\s\S]*?)<\/script>/g)].map(m => m[1]);
if (scripts.length < 2) throw new Error("Expected head GA4 script and main script");

const appendedScripts = [];
const store = {{}};
const dummyEl = () => ({{
  style: {{}}, textContent: "", innerHTML: "", value: "", classList: {{ add(){{}}, remove(){{}}, toggle(){{}} }},
  setAttribute(){{}}, appendChild(c){{ appendedScripts.push(c); }}, querySelector(){{ return null; }}
}});
const els = {{}};
const getEl = (id) => (els[id] = els[id] || dummyEl());
const sandbox = {{
  window: null,
  document: {{
    title: "NEXORA OS",
    head: {{ appendChild(c) {{ appendedScripts.push(c); }} }},
    documentElement: dummyEl(),
    getElementById: getEl,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: (tag) => ({{ tag, async: false, src: "" }})
  }},
  location: {{ origin: "https://nexora-os-qqx5.onrender.com", pathname: "/", protocol: "https:", search: "" }},
  history: {{ pushState(){{}}, replaceState(){{}} }},
  localStorage: {{ getItem: (k) => store[k] || null, setItem: (k, v) => {{ store[k] = String(v); }} }},
  fetch: async () => ({{ ok: false, status: 401, headers: {{ get: () => "application/json" }}, json: async () => ({{}}) }}),
  setTimeout: () => 1, clearTimeout: () => {{}},
  console
}};
sandbox.window = sandbox;
sandbox.addEventListener = () => {{}};
vm.createContext(sandbox);
vm.runInContext(scripts[0], sandbox);

// Verify default consent denied + send_page_view: false
const dl = sandbox.dataLayer;
const consentDefault = dl.find(a => a[0] === "consent" && a[1] === "default");
const gaConfig = dl.find(a => a[0] === "config" && a[1] === "G-K4Z921854R");
if (!consentDefault || consentDefault[2].analytics_storage !== "denied") throw new Error("Missing default denied consent");
if (!gaConfig || gaConfig[2].send_page_view !== false) throw new Error("Missing send_page_view: false");

// Extract GA helper functions from main script and run behavioral checks
const helperMatch = scripts[1].match(/(const GA_MEASUREMENT_ID = "G-K4Z921854R";[\s\S]*?)function navigate\(/);
if (!helperMatch) throw new Error("GA helpers not found");
sandbox.IS_SERVER = true;
sandbox.STATE = {{ route: "/", analyticsConsent: "", gaScriptLoaded: false, lastTrackedPublicPath: null }};
sandbox.savePref = (k, v) => {{ store[k] = v; }};
sandbox.t = (k) => k;
sandbox.renderCurrentRoute = () => {{}};
vm.runInContext(helperMatch[1], sandbox);

const pageViews = () => sandbox.dataLayer.filter(a => a[0] === "event" && a[1] === "page_view");

// Before consent: zero events, zero external script loads
sandbox.trackPublicPageView("/");
sandbox.trackPublicPageView("/features");
if (pageViews().length !== 0) throw new Error("Fired page_view before consent");
if (appendedScripts.length !== 0) throw new Error("Loaded gtag.js before consent");

// Grant consent -> loads gtag.js once and tracks current public route "/" once
sandbox.setAnalyticsConsent("granted");
if (appendedScripts.length !== 1 || !appendedScripts[0].src.includes("G-K4Z921854R")) throw new Error("gtag.js not loaded on consent");
if (pageViews().length !== 1 || pageViews()[0][2].page_path !== "/") throw new Error("Expected 1 page_view for /");

// Duplicate call on "/" -> prevented
sandbox.trackPublicPageView("/");
sandbox.trackPublicPageView("/?utm_secret=123");
if (pageViews().length !== 1) throw new Error("Duplicate page_view was not prevented");

// Public navigation to /pricing -> fires once, strips query string
sandbox.trackPublicPageView("/pricing?plan=growth");
sandbox.trackPublicPageView("/pricing");
if (pageViews().length !== 2) throw new Error("Expected 2 total page_views after /pricing");
if (pageViews()[1][2].page_location !== "https://nexora-os-qqx5.onrender.com/pricing") throw new Error("Query string leaked into page_location");

// Private workspace & auth routes -> strictly excluded (0 events)
for (const priv of ["/app/dashboard", "/app/finance", "/app/crm", "/login", "/register", "/reset-password?token=secret123"]) {{
  sandbox.trackPublicPageView(priv);
}}
if (pageViews().length !== 2) throw new Error("Private or auth route leaked to GA4!");

// Withdraw consent -> blocks future public tracking
sandbox.setAnalyticsConsent("denied");
sandbox.trackPublicPageView("/features");
if (pageViews().length !== 2) throw new Error("Tracked after consent was withdrawn");
console.log("GA4_BEHAVIOR_OK");
"""
    res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
    assert res.returncode == 0 and "GA4_BEHAVIOR_OK" in res.stdout, f"GA4 Node test failed: {res.stdout} {res.stderr}"


run_test("09_ga4_consent_dedup_and_private_route_exclusion", t09_ga4_consent_dedup_and_private_route_exclusion)

passed = sum(1 for _, ok, _ in RESULTS if ok)
print(f"\nNEXORA OS v6.4 Verification Summary: {passed}/{len(RESULTS)} passed")
_TMP.cleanup()
sys.exit(0 if passed == len(RESULTS) else 1)
