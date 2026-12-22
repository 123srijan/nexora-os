"""NEXORA OS v6.3 Comprehensive Integration & Security Test Suite (Phases 2-5).

Tests real backend logic with mocked HTTP transports for Resend, Google OIDC,
Facebook Graph v27.0, Twilio Verify v2, and OpenRouter (zero live secrets).
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# Isolated temp DB for deterministic testing
_TMP_DB = Path(tempfile.gettempdir()) / "nexora_v6_3_phase2_5_test.db"
if _TMP_DB.exists():
    _TMP_DB.unlink()

os.environ["NEXORA_ENV"] = "development"
os.environ["NEXORA_DB_PATH"] = str(_TMP_DB)
os.environ["NEXORA_JWT_SECRET"] = "test-v6-3-secret-key-at-least-32-chars-long"
os.environ["NEXORA_PUBLIC_URL"] = "https://nexora-os-qqx5.onrender.com"

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402
import ai_agents  # noqa: E402
import auth_providers  # noqa: E402
import database  # noqa: E402
import email_service  # noqa: E402
import main  # noqa: E402
import storage  # noqa: E402

database.init_db()
RESULTS: list[tuple[str, bool, str]] = []


def run_test(name: str, fn):
    try:
        fn()
        RESULTS.append((name, True, ""))
        print(f"[PASS] {name}")
    except Exception as exc:
        RESULTS.append((name, False, f"{type(exc).__name__}: {exc}"))
        print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")


def _reset_provider_env():
    for k in (
        "RESEND_API_KEY", "NEXORA_EMAIL_FROM",
        "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REDIRECT_URI",
        "FACEBOOK_APP_ID", "FACEBOOK_APP_SECRET", "FACEBOOK_REDIRECT_URI",
        "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_VERIFY_SERVICE_SID",
        "NEXORA_AI_PROVIDER", "NEXORA_AI_API_KEY", "NEXORA_AI_MODEL",
        "NEXORA_AI_ALLOW_PAID_MODELS", "NEXORA_STORAGE_BACKEND", "NEXORA_PERSISTENT_DISK",
    ):
        os.environ.pop(k, None)
    email_service.set_http_post_override(None)
    auth_providers.set_http_request_override(None)
    ai_agents.set_http_post_override(None)


def t01_persistence_signout_signin_and_workspace_isolation():
    _reset_provider_env()
    c1 = TestClient(main.app)
    r1 = c1.post("/api/v6/auth/register", json={
        "full_name": "Aarav Mehta", "email": "aarav@tenant-a.test",
        "password": "Password#2026A", "confirm_password": "Password#2026A",
        "company_name": "Tenant A Corp", "industry": "SaaS", "terms_accepted": True,
    })
    assert r1.status_code == 201, r1.text
    assert c1.post("/api/customers", json={"name": "Alpha Client", "company": "Alpha", "email": "alpha@client.test"}).status_code == 201
    assert c1.post("/api/leads", json={"name": "Alpha Lead", "company": "AlphaCo", "est_value": 120000}).status_code == 201

    # Sign out, then sign back in with a fresh client (simulating browser close & re-login)
    assert c1.post("/api/auth/logout").status_code == 200
    assert c1.get("/api/customers").status_code == 401

    c1_re = TestClient(main.app)
    lg = c1_re.post("/api/v6/auth/login", json={"email": "aarav@tenant-a.test", "password": "Password#2026A"})
    assert lg.status_code == 200, lg.text
    me = c1_re.get("/api/auth/me").json()["user"]
    assert me["email"] == "aarav@tenant-a.test" and me["org_name"] == "Tenant A Corp"
    assert len(c1_re.get("/api/customers").json()) == 1
    assert c1_re.get("/api/leads").json()[0]["name"] == "Alpha Lead"

    # Tenant B cannot see any of Tenant A's data
    c2 = TestClient(main.app)
    r2 = c2.post("/api/v6/auth/register", json={
        "full_name": "Neha Singh", "email": "neha@tenant-b.test",
        "password": "Password#2026B", "confirm_password": "Password#2026B",
        "company_name": "Tenant B Corp", "industry": "Retail", "terms_accepted": True,
    })
    assert r2.status_code == 201
    assert c2.get("/api/customers").json() == []
    assert c2.get("/api/leads").json() == []

    # Storage honesty check: ephemeral by default, durable only when persistent disk or S3 is configured
    st_default = storage.StorageService(Path(tempfile.gettempdir()) / "nexora_up_test").status()
    assert st_default["durable_across_deploys"] is False
    os.environ["NEXORA_STORAGE_BACKEND"] = "persistent_disk"
    os.environ["NEXORA_PERSISTENT_DISK"] = "true"
    st_durable = storage.StorageService(Path(tempfile.gettempdir()) / "nexora_up_test").status()
    assert st_durable["durable_across_deploys"] is True
    _reset_provider_env()


def t02_resend_password_reset_and_session_revocation():
    _reset_provider_env()
    os.environ["RESEND_API_KEY"] = "re_test_mock_key"
    os.environ["NEXORA_EMAIL_FROM"] = "NEXORA OS <no-reply@nexora.test>"
    sent_emails: list[dict] = []

    def mock_resend(url, headers, payload, timeout):
        sent_emails.append(payload)
        return 200, {"id": "re_msg_reset_001"}

    email_service.set_http_post_override(mock_resend)

    # Sign in as Aarav and verify active session works
    c_old = TestClient(main.app)
    assert c_old.post("/api/v6/auth/login", json={"email": "aarav@tenant-a.test", "password": "Password#2026A"}).status_code == 200
    assert c_old.get("/api/auth/me").status_code == 200

    # Non-enumerating response for unknown vs real email
    c_anon = TestClient(main.app)
    r_unknown = c_anon.post("/api/auth/password-reset/request", json={"email": "doesnotexist@unknown.test"})
    r_real = c_anon.post("/api/auth/password-reset/request", json={"email": "aarav@tenant-a.test"})
    assert r_unknown.status_code == 200 and r_real.status_code == 200
    assert r_unknown.json()["status"] == r_real.json()["status"]
    assert "dev_reset_token" not in r_real.json()
    assert len(sent_emails) == 1
    m = re.search(r"/reset-password\?token=([A-Za-z0-9_-]+)", sent_emails[0]["text"])
    assert m, "Reset link with token not found in Resend email"
    raw_token = m.group(1)

    # Invalid token rejected
    assert c_anon.post("/api/auth/password-reset/confirm", json={"reset_token": "bad-token-123456", "new_password": "NewPassword#2026"}).status_code == 400

    # Valid token updates password AND revokes old session!
    ok = c_anon.post("/api/auth/password-reset/confirm", json={"reset_token": raw_token, "new_password": "NewPassword#2026"})
    assert ok.status_code == 200 and ok.json()["sessions_revoked"] is True

    # Old session is now immediately invalid (401)
    assert c_old.get("/api/auth/me").status_code == 401

    # Replaying same reset token fails (one-time use)
    assert c_anon.post("/api/auth/password-reset/confirm", json={"reset_token": raw_token, "new_password": "AnotherPassword#2026"}).status_code == 400

    # New password works
    c_new = TestClient(main.app)
    assert c_new.post("/api/v6/auth/login", json={"email": "aarav@tenant-a.test", "password": "NewPassword#2026"}).status_code == 200
    assert c_new.get("/api/auth/me").status_code == 200
    _reset_provider_env()


def t03_resend_team_invitations_rollback_and_resend():
    _reset_provider_env()
    os.environ["RESEND_API_KEY"] = "re_test_mock_key"
    os.environ["NEXORA_EMAIL_FROM"] = "NEXORA OS <no-reply@nexora.test>"

    c_owner = TestClient(main.app)
    assert c_owner.post("/api/v6/auth/login", json={"email": "aarav@tenant-a.test", "password": "NewPassword#2026"}).status_code == 200

    # 1. If Resend fails (HTTP 500), invitation MUST roll back (not left pending!)
    email_service.set_http_post_override(lambda url, h, p, t: (500, {"message": "Upstream error"}))
    fail = c_owner.post("/api/team/invitations", json={
        "full_name": "Failed Invite", "email": "fail@tenant-a.test", "role": "member"
    })
    assert fail.status_code == 502
    assert c_owner.get("/api/team/invitations").json()["invitations"] == []

    # 2. If Resend succeeds, invitation is saved and email link is sent (token never in API JSON)
    sent: list[dict] = []
    email_service.set_http_post_override(lambda url, h, p, t: (sent.append(p) or (200, {"id": f"re_inv_{len(sent)}"})))
    ok = c_owner.post("/api/team/invitations", json={
        "full_name": "Priya Patel", "email": "priya@tenant-a.test", "role": "manager", "department": "Ops"
    })
    assert ok.status_code == 201, ok.text
    d = ok.json()
    assert d["email_sent"] is True and "token" not in d and "token_hash" not in d
    tok1 = re.search(r"/accept-invite\?token=([A-Za-z0-9_-]+)", sent[0]["text"]).group(1)

    # 3. Resend rotates token (invalidating tok1) and sends tok2
    rs = c_owner.post(f"/api/team/invitations/{d['id']}/resend")
    assert rs.status_code == 200 and rs.json()["email_sent"] is True
    tok2 = re.search(r"/accept-invite\?token=([A-Za-z0-9_-]+)", sent[1]["text"]).group(1)
    assert tok1 != tok2

    # Old token tok1 rejected, new token tok2 accepted
    c_inv = TestClient(main.app)
    assert c_inv.post("/api/team/invitations/accept", json={"token": tok1, "password": "PriyaPassword#2026", "confirm_password": "PriyaPassword#2026"}).status_code == 400
    acc = c_inv.post("/api/team/invitations/accept", json={"token": tok2, "password": "PriyaPassword#2026", "confirm_password": "PriyaPassword#2026"})
    assert acc.status_code == 201 and acc.json()["user"]["email"] == "priya@tenant-a.test"
    _reset_provider_env()


def t04_google_oauth_oidc_pkce_and_safe_linking():
    _reset_provider_env()
    os.environ["GOOGLE_CLIENT_ID"] = "google-client-123.apps.googleusercontent.com"
    os.environ["GOOGLE_CLIENT_SECRET"] = "google-secret-xyz"
    os.environ["GOOGLE_REDIRECT_URI"] = "https://nexora-os-qqx5.onrender.com/api/auth/oauth/google/callback"

    c = TestClient(main.app)
    prov = c.get("/api/auth/providers").json()["providers"]
    assert prov["google_oauth"]["available"] is True
    assert prov["google_oauth"]["callback_url"] == "https://nexora-os-qqx5.onrender.com/api/auth/oauth/google/callback"

    st = c.get("/api/auth/oauth/google/start").json()
    parsed = urlparse(st["authorization_url"])
    qs = parse_qs(parsed.query)
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["scope"] == ["openid email profile"]
    state = st["state"]
    nonce = qs["nonce"][0]
    future_exp = int((datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=30)).timestamp())

    # 1. Unverified email rejected
    def mock_google_unverified(method, url, **kw):
        if "oauth2.googleapis.com/token" in url and "tokeninfo" not in url:
            return 200, {"id_token": "fake.id.token", "access_token": "ya29.mock"}
        return 200, {
            "aud": "google-client-123.apps.googleusercontent.com",
            "iss": "https://accounts.google.com",
            "exp": str(future_exp),
            "nonce": nonce,
            "sub": "g-sub-unverified",
            "email": "aarav@tenant-a.test",
            "email_verified": "false",
            "name": "Aarav",
        }

    auth_providers.set_http_request_override(mock_google_unverified)
    r_bad = c.get(f"/api/auth/oauth/google/callback?code=abc&state={state}&format=json")
    assert r_bad.status_code == 409, r_bad.text

    # Replaying consumed state fails
    assert c.get(f"/api/auth/oauth/google/callback?code=abc&state={state}&format=json").status_code == 400

    # 2. Verified Google email safely links to existing Aarav account and sets HttpOnly cookie
    st2 = c.get("/api/auth/oauth/google/start").json()
    nonce2 = parse_qs(urlparse(st2["authorization_url"]).query)["nonce"][0]

    def mock_google_verified(method, url, **kw):
        if "oauth2.googleapis.com/token" in url and "tokeninfo" not in url:
            assert kw["data"]["code_verifier"]
            return 200, {"id_token": "fake.verified.token", "access_token": "ya29.mock"}
        return 200, {
            "aud": "google-client-123.apps.googleusercontent.com",
            "iss": "https://accounts.google.com",
            "exp": str(future_exp),
            "nonce": nonce2,
            "sub": "g-sub-aarav-999",
            "email": "aarav@tenant-a.test",
            "email_verified": "true",
            "name": "Aarav Mehta",
        }

    auth_providers.set_http_request_override(mock_google_verified)
    r_ok = c.get(f"/api/auth/oauth/google/callback?code=goodcode&state={st2['state']}&format=json")
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["user"]["email"] == "aarav@tenant-a.test"
    assert "nexora_session=" in r_ok.headers.get("set-cookie", "")
    assert c.get("/api/auth/me").status_code == 200
    _reset_provider_env()


def t05_facebook_oauth_debug_token_and_no_silent_merge():
    _reset_provider_env()
    os.environ["FACEBOOK_APP_ID"] = "fb_app_98765"
    os.environ["FACEBOOK_APP_SECRET"] = "fb_secret_xyz"
    os.environ["FACEBOOK_REDIRECT_URI"] = "https://nexora-os-qqx5.onrender.com/api/auth/oauth/facebook/callback"

    c = TestClient(main.app)
    st1 = c.get("/api/auth/oauth/facebook/start").json()

    # 1. Existing email account MUST NOT be silently merged by Facebook OAuth
    def mock_fb_existing_email(method, url, **kw):
        if "oauth/access_token" in url:
            return 200, {"access_token": "fb_tok_1"}
        if "debug_token" in url:
            return 200, {"data": {"is_valid": True, "app_id": "fb_app_98765", "user_id": "fb_u_111"}}
        return 200, {"id": "fb_u_111", "name": "Aarav FB", "email": "aarav@tenant-a.test"}

    auth_providers.set_http_request_override(mock_fb_existing_email)
    r_conflict = c.get(f"/api/auth/oauth/facebook/callback?code=fbcode&state={st1['state']}&format=json")
    assert r_conflict.status_code == 409, r_conflict.text

    # 2. Mismatched app_id in debug_token rejected
    st2 = c.get("/api/auth/oauth/facebook/start").json()
    def mock_fb_bad_app(method, url, **kw):
        if "oauth/access_token" in url:
            return 200, {"access_token": "fb_tok_2"}
        return 200, {"data": {"is_valid": True, "app_id": "WRONG_APP_ID", "user_id": "fb_u_222"}}

    auth_providers.set_http_request_override(mock_fb_bad_app)
    assert c.get(f"/api/auth/oauth/facebook/callback?code=fbcode&state={st2['state']}&format=json").status_code == 400

    # 3. Brand-new Facebook user creates workspace and gets HttpOnly session cookie
    st3 = c.get("/api/auth/oauth/facebook/start").json()
    def mock_fb_new_user(method, url, **kw):
        if "oauth/access_token" in url:
            return 200, {"access_token": "fb_tok_3"}
        if "debug_token" in url:
            return 200, {"data": {"is_valid": True, "app_id": "fb_app_98765", "user_id": "fb_u_333"}}
        return 200, {"id": "fb_u_333", "name": "Kiran Rao", "email": "kiran@fb-new.test"}

    auth_providers.set_http_request_override(mock_fb_new_user)
    r_new = c.get(f"/api/auth/oauth/facebook/callback?code=fbcode&state={st3['state']}&format=json")
    assert r_new.status_code == 200, r_new.text
    assert r_new.json()["user"]["email"] == "kiran@fb-new.test"
    assert "nexora_session=" in r_new.headers.get("set-cookie", "")
    _reset_provider_env()


def t06_twilio_verify_sms_otp_flow():
    _reset_provider_env()
    os.environ["TWILIO_ACCOUNT_SID"] = "AC_test_sid"
    os.environ["TWILIO_AUTH_TOKEN"] = "twilio_test_token"
    os.environ["TWILIO_VERIFY_SERVICE_SID"] = "VA_test_service"

    c = TestClient(main.app)
    assert c.post("/api/v6/auth/login", json={"email": "aarav@tenant-a.test", "password": "NewPassword#2026"}).status_code == 200

    # 1. Twilio 500 error -> returns 502 (does not falsely report sent)
    auth_providers.set_http_request_override(lambda m, u, **kw: (500, {"message": "Twilio error"}))
    assert c.post("/api/auth/phone/request-otp", json={"phone": "9876543210"}).status_code == 502

    # 2. Twilio 201 pending -> accepted, never exposes OTP
    def mock_twilio(method, url, **kw):
        if url.endswith("/Verifications"):
            assert kw["data"]["To"] == "+919876543210"
            return 201, {"sid": "VE123", "status": "pending"}
        if url.endswith("/VerificationCheck"):
            code = kw["data"]["Code"]
            return 200, {"status": "approved" if code == "654321" else "pending"}
        return 404, {}

    auth_providers.set_http_request_override(mock_twilio)
    # Clear cooldown for clean test
    main.OTP_COOLDOWN_LIMITER._hits.clear()
    req = c.post("/api/auth/phone/request-otp", json={"phone": "9876543210"})
    assert req.status_code == 200, req.text
    assert req.json()["provider"] == "twilio_verify"
    assert "dev_code_preview" not in req.json()

    # Wrong code rejected
    assert c.post("/api/auth/phone/verify-otp", json={"phone": "9876543210", "code": "000000"}).status_code == 400

    # Correct code links phone and enables phone login
    v_ok = c.post("/api/auth/phone/verify-otp", json={"phone": "9876543210", "code": "654321"})
    assert v_ok.status_code == 200 and v_ok.json()["verified"] is True

    c_phone = TestClient(main.app)
    pl = c_phone.post("/api/auth/phone/login", json={"phone": "+919876543210", "code": "654321"})
    assert pl.status_code == 200 and pl.json()["user"]["email"] == "aarav@tenant-a.test"
    assert "nexora_session=" in pl.headers.get("set-cookie", "")
    _reset_provider_env()


def t07_openrouter_ai_agent_guardrails_fallback_and_confirmation():
    _reset_provider_env()
    c = TestClient(main.app)
    assert c.post("/api/v6/auth/login", json={"email": "aarav@tenant-a.test", "password": "NewPassword#2026"}).status_code == 200

    # 1. Paid model guard: deepseek/deepseek-v4.1-flash blocked when NEXORA_AI_ALLOW_PAID_MODELS=false
    os.environ["NEXORA_AI_PROVIDER"] = "openrouter"
    os.environ["NEXORA_AI_API_KEY"] = "sk-or-test-key"
    os.environ["NEXORA_AI_MODEL"] = "deepseek/deepseek-v4.1-flash"
    os.environ["NEXORA_AI_ALLOW_PAID_MODELS"] = "false"
    st = ai_agents.get_ai_provider_status()
    assert st["paid_model_guard_triggered"] is True and st["provider"] == "local_grounded"

    # 2. Free model route works with mocked OpenRouter + PII minimization check
    os.environ["NEXORA_AI_MODEL"] = "deepseek/deepseek-v4.1-flash:free"
    captured_payloads: list[dict] = []

    def mock_openrouter_ok(url, headers, payload, timeout):
        captured_payloads.append(payload)
        assert url == "https://openrouter.ai/api/v1/chat/completions"
        assert headers["Authorization"] == "Bearer sk-or-test-key"
        return 200, {
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "summary": "You have 1 verified lead worth 120,000 in your workspace.",
                        "suggestions": ["Schedule a discovery call with Alpha Lead this week."],
                    })
                }
            }],
            "usage": {"prompt_tokens": 90, "completion_tokens": 35},
        }

    ai_agents.set_http_post_override(mock_openrouter_ok)
    r_ok = c.post("/api/ai/agents/sales/chat", json={"message": "Summarize my pipeline"})
    assert r_ok.status_code == 200, r_ok.text
    d = r_ok.json()
    assert d["provider"] == "openrouter"
    assert d["model_summary"] == "You have 1 verified lead worth 120,000 in your workspace."
    assert d["real_data"]["top_leads_count"] == 1
    assert "External AI processing notice" in d["external_processing_disclosure"]
    # Verify PII (owner email / customer email) was NOT sent to OpenRouter
    sent_str = json.dumps(captured_payloads[0])
    assert "aarav@tenant-a.test" not in sent_str and "alpha@client.test" not in sent_str

    # 3. Rate limit (429) & malformed JSON both fall back gracefully to local_grounded
    ai_agents.set_http_post_override(lambda u, h, p, t: (429, {"error": "Rate limit exceeded"}))
    r_429 = c.post("/api/ai/agents/sales/chat", json={"message": "Summarize my pipeline"})
    assert r_429.status_code == 200 and r_429.json()["provider"] == "local_grounded"
    assert r_429.json()["fallback_reason"] == "provider_rate_limited"

    ai_agents.set_http_post_override(lambda u, h, p, t: (200, {"choices": [{"message": {"content": "NOT VALID JSON!!!"}}]}))
    r_bad = c.post("/api/ai/agents/sales/chat", json={"message": "Summarize my pipeline"})
    assert r_bad.status_code == 200 and r_bad.json()["provider"] == "local_grounded"
    assert r_bad.json()["fallback_reason"] == "malformed_structured_output"

    # 4. Confirmation gate blocks write action until confirm_action=True
    r_gate = c.post("/api/ai/agents/sales/chat", json={"message": "Create a follow-up task", "require_confirmation": True, "confirm_action": False})
    assert r_gate.status_code == 200
    assert r_gate.json()["actions_taken"] == []
    assert r_gate.json()["pending_confirmation"]["required"] is True

    r_exec = c.post("/api/ai/agents/sales/chat", json={"message": "Create a follow-up task", "require_confirmation": True, "confirm_action": True})
    assert r_exec.status_code == 200 and len(r_exec.json()["actions_taken"]) == 1

    # 5. Search filters return only Tenant A's records (workspace isolation)
    srch = c.get("/api/ai/agents/search?q=Alpha&record_type=leads").json()
    assert len(srch["workspace_matches"]) == 1 and srch["workspace_matches"][0]["title"] == "Alpha Lead"

    c_b = TestClient(main.app)
    assert c_b.post("/api/v6/auth/login", json={"email": "neha@tenant-b.test", "password": "Password#2026B"}).status_code == 200
    srch_b = c_b.get("/api/ai/agents/search?q=Alpha&record_type=leads").json()
    assert srch_b["workspace_matches"] == []
    _reset_provider_env()


if __name__ == "__main__":
    for name, fn in [
        ("01_persistence_signout_signin_and_workspace_isolation", t01_persistence_signout_signin_and_workspace_isolation),
        ("02_resend_password_reset_and_session_revocation", t02_resend_password_reset_and_session_revocation),
        ("03_resend_team_invitations_rollback_and_resend", t03_resend_team_invitations_rollback_and_resend),
        ("04_google_oauth_oidc_pkce_and_safe_linking", t04_google_oauth_oidc_pkce_and_safe_linking),
        ("05_facebook_oauth_debug_token_and_no_silent_merge", t05_facebook_oauth_debug_token_and_no_silent_merge),
        ("06_twilio_verify_sms_otp_flow", t06_twilio_verify_sms_otp_flow),
        ("07_openrouter_ai_agent_guardrails_fallback_and_confirmation", t07_openrouter_ai_agent_guardrails_fallback_and_confirmation),
    ]:
        run_test(name, fn)
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\nPhase 2-5 Integration Summary: {passed}/{len(RESULTS)} passed")
    sys.exit(0 if passed == len(RESULTS) else 1)
