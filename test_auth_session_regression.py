#!/usr/bin/env python3
"""Focused Regression Suite: NEXORA OS v6.1 Registration, HttpOnly Session, Redirects & SPA 401 Handling."""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

TMP_DIR = Path(tempfile.mkdtemp(prefix="nexora_auth_reg_"))
DB_FILE = TMP_DIR / "nexora_auth_reg.db"
os.environ["NEXORA_ENV"] = "development"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_FILE}"
os.environ["NEXORA_DB_PATH"] = str(DB_FILE)
os.environ["PRAVYA_DB_PATH"] = str(DB_FILE)
os.environ["NEXORA_JWT_SECRET"] = "test-nexora-secret-regression-only"
os.environ["NEXORA_LIVE_PAYMENTS_ENABLED"] = "false"

BACKEND_DIR = Path(__file__).resolve().parent.parent
FRONTEND_INDEX = BACKEND_DIR.parent / "frontend" / "index.html"
sys.path.insert(0, str(BACKEND_DIR))

import database  # noqa: E402
import main  # noqa: E402
import security  # noqa: E402

database.init_db()

RESULTS: list[tuple[str, bool, str]] = []


def run_test(name: str, fn):
    try:
        fn()
        RESULTS.append((name, True, "PASS"))
        print(f"[PASS] {name}")
    except Exception as exc:
        RESULTS.append((name, False, str(exc)))
        print(f"[FAIL] {name}: {exc}")


def t01_jwt_secret_honors_nexora_env():
    assert security.JWT_SECRET == "test-nexora-secret-regression-only", (
        "security.py must read NEXORA_JWT_SECRET"
    )


def t02_pg_translation_preserves_tables_without_id():
    # Regression check for the exact PostgreSQL bug in register_v6 (onboarding_state has no id col)
    sql_onb = "INSERT INTO onboarding_state (org_id, current_step, completed, industry, updated_at) VALUES (?, 1, 0, ?, ?)"
    assert database._extract_insert_table(sql_onb) == "onboarding_state"
    assert "onboarding_state" in database._TABLES_WITHOUT_ID
    assert "revoked_tokens" in database._TABLES_WITHOUT_ID
    assert "schema_migrations" in database._TABLES_WITHOUT_ID

    sql_ignore = "INSERT OR IGNORE INTO revoked_tokens (jti, exp) VALUES (?, ?)"
    pg_ignore = database._translate_sql_for_pg(sql_ignore)
    assert "INSERT OR IGNORE" not in pg_ignore.upper()
    assert "ON CONFLICT DO NOTHING" in pg_ignore.upper()
    assert "%s" in pg_ignore and "?" not in pg_ignore


def t03_registration_sets_httponly_cookie_and_loads_auth_me():
    c = TestClient(main.app)
    r = c.post(
        "/api/v6/auth/register",
        json={
            "full_name": "Ananya Sharma",
            "email": "ananya@nexora-reg.in",
            "password": "StrongPassword#2026",
            "confirm_password": "StrongPassword#2026",
            "company_name": "Apex Studio India",
            "industry": "Services",
            "terms_accepted": True,
        },
    )
    assert r.status_code == 201, r.text
    set_cookie = r.headers.get("set-cookie", "")
    assert "nexora_session=" in set_cookie
    assert "httponly" in set_cookie.lower()
    assert "samesite=lax" in set_cookie.lower()
    assert "path=/" in set_cookie.lower()

    # Cookie-only call to /api/auth/me (zero Authorization header)
    me = c.get("/api/auth/me")
    assert me.status_code == 200, me.text
    assert me.json()["user"]["email"] == "ananya@nexora-reg.in"
    assert me.json()["user"]["org_name"] == "Apex Studio India"


def t04_login_survives_refresh_and_loads_dashboard_and_projects():
    c = TestClient(main.app)
    login = c.post(
        "/api/v6/auth/login",
        json={
            "email": "ananya@nexora-reg.in",
            "password": "StrongPassword#2026",
            "remember_me": True,
        },
    )
    assert login.status_code == 200, login.text
    assert "nexora_session=" in login.headers.get("set-cookie", "")

    # Simulate direct browser refresh on /app/dashboard and /app/projects using stored cookie
    r_dash_page = c.get("/app/dashboard", follow_redirects=False)
    assert r_dash_page.status_code == 200
    r_proj_page = c.get("/app/projects", follow_redirects=False)
    assert r_proj_page.status_code == 200

    # Authenticated user can load /api/auth/me, dashboard summary, and create + load Projects
    assert c.get("/api/auth/me").status_code == 200
    dash = c.get("/api/dashboard/summary")
    assert dash.status_code == 200, dash.text
    assert "total_customers" in dash.json() and "active_projects" in dash.json()

    created = c.post("/api/projects", json={"name": "Q1 Client Rollout", "status": "ACTIVE"})
    assert created.status_code == 201, created.text
    projs = c.get("/api/projects")
    assert projs.status_code == 200
    assert any(p["name"] == "Q1 Client Rollout" for p in projs.json())


def t05_missing_or_expired_session_redirects_app_and_401s_api():
    anon = TestClient(main.app)
    for app_path in ["/app", "/app/dashboard", "/app/projects"]:
        res = anon.get(app_path, follow_redirects=False)
        assert res.status_code == 302, f"{app_path} expected 302, got {res.status_code}"
        assert res.headers.get("location") == "/login"

    # Protected APIs must still return 401
    for api_path in ["/api/auth/me", "/api/dashboard/summary", "/api/projects"]:
        res = anon.get(api_path)
        assert res.status_code == 401, f"{api_path} expected 401, got {res.status_code}"

    # Expired / tampered cookie on /app/projects redirects and clears cookie
    anon.cookies.set("nexora_session", "invalid.expired.token")
    res_bad = anon.get("/app/projects", follow_redirects=False)
    assert res_bad.status_code == 302 and res_bad.headers.get("location") == "/login"

    # Logout revokes token, clears cookie, and subsequent /app/dashboard redirects to /login
    authed = TestClient(main.app)
    authed.post("/api/v6/auth/login", json={"email": "ananya@nexora-reg.in", "password": "StrongPassword#2026"})
    assert authed.get("/api/auth/me").status_code == 200
    lo = authed.post("/api/auth/logout")
    assert lo.status_code == 200
    assert "max-age=0" in lo.headers.get("set-cookie", "").lower() or "expires=" in lo.headers.get("set-cookie", "").lower()
    assert authed.get("/app/dashboard", follow_redirects=False).status_code == 302
    assert authed.get("/api/projects").status_code == 401


def t06_frontend_spa_registration_failure_refresh_and_401_behavior():
    html = FRONTEND_INDEX.read_text(encoding="utf-8")
    m = re.search(r"<script>([\s\S]*?)</script>", html)
    assert m, "Could not extract inline script from frontend/index.html"
    js_code = m.group(1)

    # Verify zero token storage in localStorage
    assert "localStorage.setItem(\"nexora_token" not in js_code
    assert "localStorage.setItem('nexora_token" not in js_code

    harness = r'''
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const scriptCode = fs.readFileSync(process.argv[2], "utf8");

function createHarness(initialPath, fetchImpl) {
  const elements = {};
  function makeEl(id) {
    if (!elements[id]) {
      elements[id] = {
        id,
        value: "",
        textContent: "",
        innerHTML: "",
        disabled: false,
        style: { display: "" },
        classList: {
          _set: new Set(),
          add(c) { this._set.add(c); },
          remove(c) { this._set.delete(c); },
          toggle(c) { this._set.has(c) ? this._set.delete(c) : this._set.add(c); },
          contains(c) { return this._set.has(c); }
        },
        children: [],
        appendChild(ch) { this.children.push(ch); },
        remove() {},
        setAttribute() {}
      };
    }
    return elements[id];
  }
  const toasts = [];
  const toastWrap = makeEl("toastWrap");
  toastWrap.appendChild = (ch) => { toasts.push(ch.textContent); };

  const store = {};
  const historyCalls = [];
  const ctx = {
    console,
    setTimeout: (fn) => { return 1; },
    clearTimeout: () => {},
    AbortController,
    location: { protocol: "https:", host: "nexora-os-qqx5.onrender.com", pathname: initialPath },
    history: {
      pushState(_s, _t, p) { historyCalls.push(["push", p]); ctx.location.pathname = p; },
      replaceState(_s, _t, p) { historyCalls.push(["replace", p]); ctx.location.pathname = p; }
    },
    localStorage: {
      getItem: (k) => (k in store ? store[k] : null),
      setItem: (k, v) => { store[k] = String(v); }
    },
    document: {
      title: "",
      documentElement: { lang: "en", setAttribute() {} },
      getElementById: makeEl,
      querySelectorAll: () => [makeEl("surface-public"), makeEl("surface-auth"), makeEl("surface-app")],
      createElement: () => ({ className: "", textContent: "", remove() {} })
    },
    window: {
      addEventListener() {},
      scrollTo() {}
    },
    fetch: fetchImpl
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(scriptCode + "\nglobalThis.__STATE__ = STATE;", ctx);
  return { ctx, elements, toasts, store, historyCalls };
}

(async () => {
  // 1. Registration server 500 / non-JSON error MUST NOT claim "Workspace created!" or authenticate
  const calls1 = [];
  const h1 = createHarness("/register", async (url, opts) => {
    calls1.push({ url, opts });
    if (url === "/api/auth/providers") {
      return { ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => ({ providers: {} }) };
    }
    if (url === "/api/v6/auth/register") {
      return { ok: false, status: 500, headers: { get: () => "text/plain" }, text: async () => "Internal Server Error" };
    }
    throw new Error("Unexpected fetch: " + url);
  });
  await new Promise(r => setImmediate(r));
  h1.ctx.document.getElementById("rName").value = "Test User";
  h1.ctx.document.getElementById("rComp").value = "Test Co";
  h1.ctx.document.getElementById("rEmail").value = "fail@test.in";
  h1.ctx.document.getElementById("rPass").value = "StrongPass#2026";
  h1.ctx.document.getElementById("rPass2").value = "StrongPass#2026";
  await h1.ctx.doRegister();
  assert.strictEqual(h1.ctx.__STATE__.authenticated, false, "Must remain unauthenticated on 500");
  assert.strictEqual(h1.ctx.__STATE__.route, "/register", "Must stay on /register on 500");
  assert.ok(!h1.toasts.includes("Workspace created!"), "Must NEVER toast Workspace created! on error");
  assert.ok(h1.ctx.document.getElementById("authAlert").textContent.length > 0, "Must show clear error alert");
  const regCall1 = calls1.find(c => c.url === "/api/v6/auth/register");
  assert.strictEqual(regCall1.opts.credentials, "same-origin", "Must send same-origin credentials");
  assert.strictEqual(Object.keys(h1.store).length, 0, "Must not store tokens or passwords in localStorage");

  // 2. Registration network failure MUST NOT claim success
  const h2 = createHarness("/register", async (url) => {
    if (url === "/api/auth/providers") {
      return { ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => ({ providers: {} }) };
    }
    throw new TypeError("Failed to fetch");
  });
  await new Promise(r => setImmediate(r));
  h2.ctx.document.getElementById("rName").value = "Net User";
  h2.ctx.document.getElementById("rComp").value = "Net Co";
  h2.ctx.document.getElementById("rEmail").value = "net@test.in";
  h2.ctx.document.getElementById("rPass").value = "StrongPass#2026";
  h2.ctx.document.getElementById("rPass2").value = "StrongPass#2026";
  await h2.ctx.doRegister();
  assert.strictEqual(h2.ctx.__STATE__.authenticated, false);
  assert.ok(!h2.toasts.includes("Workspace created!"));
  assert.ok(h2.ctx.document.getElementById("authAlert").textContent.toLowerCase().includes("server"), "Must show retry-friendly server message");

  // 3. Startup on /app/projects with expired/missing session (401 on /api/auth/me) redirects to /login
  const h3 = createHarness("/app/projects", async (url) => {
    if (url === "/api/auth/providers") {
      return { ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => ({ providers: {} }) };
    }
    if (url === "/api/auth/me") {
      return { ok: false, status: 401, headers: { get: () => "application/json" }, json: async () => ({ detail: "Authentication required. Please sign in." }) };
    }
    throw new Error("Unexpected fetch: " + url);
  });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  assert.strictEqual(h3.ctx.__STATE__.authenticated, false);
  assert.strictEqual(h3.ctx.__STATE__.route, "/login");

  // 4. Protected API 401 while inside /app/projects clears auth state and navigates to /login
  const h4 = createHarness("/app/dashboard", async (url) => {
    if (url === "/api/auth/providers") return { ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => ({ providers: {} }) };
    if (url === "/api/auth/me") return { ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => ({ user: { id: 1, org_id: 1, org_name: "Alpha", email: "a@b.in", role: "owner" } }) };
    if (url === "/api/orgs/mine") return { ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => ({ active_org_id: 1, organisations: [{ id: 1, name: "Alpha", role: "owner" }] }) };
    if (url === "/api/dashboard/summary") return { ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => ({ total_customers: 2, total_leads: 3, active_projects: 1, net_profit: 50000 }) };
    if (url === "/api/billing/subscription") return { ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => ({ status: "starter_limited", plan_id: "starter", can_start_trial: true }) };
    if (url === "/api/projects" || url === "/api/tasks") return { ok: false, status: 401, headers: { get: () => "application/json" }, json: async () => ({ detail: "Token has been revoked" }) };
    return { ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => ({}) };
  });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  assert.strictEqual(h4.ctx.__STATE__.authenticated, true, "Valid /api/auth/me must authenticate on refresh");
  assert.strictEqual(h4.ctx.__STATE__.route, "/app/dashboard");
  h4.ctx.navigate("/app/projects");
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  assert.strictEqual(h4.ctx.__STATE__.authenticated, false, "401 on /api/projects must clear auth state");
  assert.strictEqual(h4.ctx.__STATE__.user, null, "401 must clear user");
  assert.strictEqual(h4.ctx.__STATE__.route, "/login", "401 must redirect to /login");

  console.log("NODE_SPA_TESTS_OK");
})().catch(err => {
  console.error(err);
  process.exit(1);
});
'''
    script_file = TMP_DIR / "frontend_script.js"
    harness_file = TMP_DIR / "run_spa_checks.js"
    script_file.write_text(js_code, encoding="utf-8")
    harness_file.write_text(harness, encoding="utf-8")

    proc = subprocess.run(["node", str(harness_file), str(script_file)], capture_output=True, text=True)
    assert proc.returncode == 0, f"Node SPA test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "NODE_SPA_TESTS_OK" in proc.stdout


if __name__ == "__main__":
    tests = [
        ("01_jwt_secret_honors_nexora_env", t01_jwt_secret_honors_nexora_env),
        ("02_pg_translation_preserves_tables_without_id", t02_pg_translation_preserves_tables_without_id),
        ("03_registration_sets_httponly_cookie_and_loads_auth_me", t03_registration_sets_httponly_cookie_and_loads_auth_me),
        ("04_login_survives_refresh_and_loads_dashboard_and_projects", t04_login_survives_refresh_and_loads_dashboard_and_projects),
        ("05_missing_or_expired_session_redirects_app_and_401s_api", t05_missing_or_expired_session_redirects_app_and_401s_api),
        ("06_frontend_spa_registration_failure_refresh_and_401_behavior", t06_frontend_spa_registration_failure_refresh_and_401_behavior),
    ]
    for name, fn in tests:
        run_test(name, fn)
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\nAuth & Session Regression Summary: {passed}/{len(RESULTS)} passed")
    sys.exit(0 if passed == len(RESULTS) else 1)
