import hmac
from typing import Any
import datetime
import json
import os
import secrets
from fastapi.responses import JSONResponse, RedirectResponse, Response
import ai_agents
import payments
import auth_providers
import email_service
import billing
import storage as storage_mod
import import_service
import logging
import threading
from decimal import Decimal, ROUND_HALF_UP

_API_LOGGER = logging.getLogger("nexora.api")
_CRM_EMAIL_LOCK = threading.Lock()


def _d2(val) -> Decimal:
    try:
        return Decimal(str(val if val is not None else 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal("0.00")


def _norm_email(val: str | None) -> str:
    return (val or "").strip().lower()


def _extract_lead_email(contact: str | None) -> str:
    c = (contact or "").strip()
    return c.lower() if "@" in c else ""


def _compute_workspace_finance_metrics(conn, org_id: int, start_date: str | None = None, end_date: str | None = None) -> dict:
    """Single source of truth for Dashboard & Finance using safe Decimal math."""
    fr_sql = "SELECT record_type, amount, tax_amount, record_date FROM financial_records WHERE org_id = ?"
    fr_params: list = [org_id]
    if start_date:
        fr_sql += " AND record_date >= ?"
        fr_params.append(start_date[:10])
    if end_date:
        fr_sql += " AND record_date <= ?"
        fr_params.append(end_date[:10])
    fr_rows = conn.execute(fr_sql, fr_params).fetchall()

    rec_income = Decimal("0.00")
    rec_expenses = Decimal("0.00")
    tax_total = Decimal("0.00")
    for r in fr_rows:
        amt = _d2(r["amount"])
        tx = _d2(r["tax_amount"])
        tax_total += tx
        if str(r["record_type"]).upper() == "INCOME":
            rec_income += amt
        elif str(r["record_type"]).upper() == "EXPENSE":
            rec_expenses += amt
    net_pnl = (rec_income - rec_expenses).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    inv_sql = "SELECT status, amount, due_date FROM invoices WHERE org_id = ?"
    inv_params: list = [org_id]
    if start_date:
        inv_sql += " AND due_date >= ?"
        inv_params.append(start_date[:10])
    if end_date:
        inv_sql += " AND due_date <= ?"
        inv_params.append(end_date[:10])
    inv_rows = conn.execute(inv_sql, inv_params).fetchall()

    today_iso = date.today().isoformat()
    open_inv_amt = Decimal("0.00")
    open_inv_cnt = 0
    overdue_inv_cnt = 0
    for r in inv_rows:
        st = str(r["status"]).upper()
        if st in ("PENDING", "OVERDUE"):
            open_inv_amt += _d2(r["amount"])
            open_inv_cnt += 1
        if st not in ("PAID", "CANCELLED") and str(r["due_date"] or "") < today_iso:
            overdue_inv_cnt += 1

    lead_rows = conn.execute(
        "SELECT est_value FROM leads WHERE org_id = ? AND status NOT IN ('WON', 'LOST')",
        (org_id,),
    ).fetchall()
    pipeline_val = sum((_d2(r["est_value"]) for r in lead_rows), Decimal("0.00"))
    open_inv_and_pipeline = (open_inv_amt + pipeline_val).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    sub_rows = conn.execute("SELECT mrr FROM subscriptions WHERE org_id = ? AND status = 'ACTIVE'", (org_id,)).fetchall()
    sub_mrr = sum((_d2(r["mrr"]) for r in sub_rows), Decimal("0.00"))

    # Payment-provider-verified collections are strictly 0.0 while live payments are disabled.
    # Never derive provider-verified collections from manual bookkeeping entries or manual invoice status.
    provider_verified = Decimal("0.00")

    return {
        "recorded_income": float(rec_income),
        "recorded_expenses": float(rec_expenses),
        "net_recorded_pnl": float(net_pnl),
        "open_invoices_count": open_inv_cnt,
        "open_invoices_amount": float(open_inv_amt),
        "overdue_invoices_count": overdue_inv_cnt,
        "sales_pipeline_value": float(pipeline_val),
        "open_invoices_and_pipeline": float(open_inv_and_pipeline),
        "provider_verified_collections": float(provider_verified),
        "total_tax_recorded": float(tax_total),
        "subscription_mrr": float(sub_mrr),
        "live_payment_transfers_enabled": False,
        "date_range": {"start_date": start_date or "", "end_date": end_date or ""},
    }
from fastapi import WebSocket, WebSocketDisconnect
from pathlib import Path
import security
import database

BRAND_CONFIG_PATH = Path(__file__).resolve().parent / "brand_config.json"
STORAGE_SVC = storage_mod.StorageService(Path(__file__).resolve().parent / "uploads")

class RealtimeHub:
    def __init__(self) -> None:
        self.connections: dict[int, list[WebSocket]] = {}

    async def connect(self, org_id: int, ws: WebSocket) -> None:
        await ws.accept()
        self.connections.setdefault(org_id, []).append(ws)

    def disconnect(self, org_id: int, ws: WebSocket) -> None:
        conns = self.connections.get(org_id, [])
        if ws in conns:
            conns.remove(ws)

    async def broadcast(self, org_id: int, event: dict) -> None:
        dead = []
        for ws in self.connections.get(org_id, []):
            try:
                await ws.send_json(event)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(org_id, ws)

REALTIME_HUB = RealtimeHub()
"""PRAVYA SYSTEMS OS — Unified All-in-One Business Operating System API.
One application, one authentication system, one database, 14 integrated modules.
"""
import csv
from datetime import date
import io
import os
from pathlib import Path
import re
import secrets
from typing import Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from database import get_conn, init_db, utc_now
from security import (
    ROLE_PERMISSIONS,
    SlidingWindowRateLimiter,
    create_access_token,
    decode_access_token,
    has_permission,
    hash_password,
    sanitize_filename,
    sanitize_text,
    compute_totp,
    generate_totp_secret,
    verify_password,
    verify_totp,
)

init_db()

app = FastAPI(
    title="PRAVYA SYSTEMS OS",
    version="6.0.0",
    description="Unified All-in-One Business Operating System (app.pravyasystems.com)",
)

CORS_ORIGINS = [o.strip() for o in os.environ.get("PRAVYA_CORS_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

rate_limiter = SlidingWindowRateLimiter(max_requests=240, window_seconds=60)
UPLOAD_ROOT = Path(__file__).resolve().parent / "uploads"
UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
FRONTEND_INDEX = Path(__file__).resolve().parent / "index.html"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB


@app.middleware("http")
async def security_headers_and_rate_limit(request: Request, call_next):
    client_ip = request.client.host if request.client else "unknown"
    if not rate_limiter.allow(f"{client_ip}:{request.url.path}"):
        return JSONResponse(status_code=429, content={"detail": "Rate limit exceeded. Try again shortly."})
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


@app.exception_handler(Exception)
async def sanitized_unhandled_exception_handler(request: Request, exc: Exception):
    req_id = secrets.token_hex(6)
    _API_LOGGER.error(
        "Unhandled API error request_id=%s method=%s path=%s err_type=%s",
        req_id,
        request.method,
        request.url.path,
        type(exc).__name__,
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": "An internal error occurred while loading this section. Please retry.",
            "request_id": req_id,
        },
        headers={"X-Request-Id": req_id},
    )


# ── Helpers ───────────────────────────────────────────────────────────────────
def write_audit(conn, org_id: int, actor: str, action: str, detail: str) -> None:
    conn.execute(
        "INSERT INTO audit_logs (org_id, actor_email, action, detail, created_at) VALUES (?, ?, ?, ?, ?)",
        (org_id, actor, action, sanitize_text(detail)[:300], utc_now()),
    )


def push_notification(conn, org_id: int, category: str, message: str) -> None:
    conn.execute(
        "INSERT INTO notifications (org_id, category, message, is_read, created_at) VALUES (?, ?, ?, 0, ?)",
        (org_id, category, sanitize_text(message)[:300], utc_now()),
    )


def qualify_lead(name: str, message: str, est_value: float = 0.0) -> tuple[int, str, str]:
    txt = (message or "").lower()
    score = 45
    for kw, pts in [
        ("urgent", 18), ("asap", 15), ("budget", 14), ("whatsapp", 12),
        ("automate", 12), ("automation", 12), ("crm", 10), ("dashboard", 10),
        ("quote", 12), ("proposal", 12), ("demo", 10), ("monthly", 8),
    ]:
        if kw in txt:
            score += pts
    if est_value >= 40000:
        score += 12
    elif est_value >= 15000:
        score += 6
    score = min(99, max(15, score))
    tier = "HOT" if score >= 75 else ("WARM" if score >= 55 else "COLD")
    draft = (
        f"Hi {name}, thank you for contacting Pravya Systems. Based on your enquiry, "
        f"we can configure an integrated workflow & CRM setup tailored to your team. "
        f"Would you be available for a brief 15-minute scoping call?"
    )
    return score, tier, draft


def _is_secure_request(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").split(",")[0].strip().lower()
    return proto == "https"


def _set_session_cookie(resp: Response, token: str, request: Request, max_age: int = 7200) -> None:
    resp.set_cookie(
        key="nexora_session",
        value=token,
        httponly=True,
        secure=_is_secure_request(request),
        samesite="lax",
        path="/",
        max_age=max_age,
    )


def _clear_session_cookie(resp: Response, request: Request) -> None:
    resp.delete_cookie(
        key="nexora_session",
        path="/",
        httponly=True,
        secure=_is_secure_request(request),
        samesite="lax",
    )


def get_current_user(request: Request, authorization: Optional[str] = Header(default=None)) -> dict:
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
    elif request.cookies.get("nexora_session"):
        token = request.cookies.get("nexora_session", "").strip()
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required. Please sign in.")
    payload = decode_access_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    conn = get_conn()
    try:
        if conn.execute("SELECT 1 FROM revoked_tokens WHERE jti = ?", (payload["jti"],)).fetchone():
            raise HTTPException(status_code=401, detail="Token has been revoked")
        row = conn.execute(
            """SELECT u.id, u.org_id, u.full_name, u.email, u.role, u.department, u.is_active,
                      u.session_version,
                      o.name AS org_name, o.slug AS org_slug, o.currency, o.timezone, o.theme, o.plan
               FROM users u JOIN organisations o ON o.id = u.org_id
               WHERE u.id = ? AND u.org_id = ?""",
            (int(payload["sub"]), int(payload["oid"])),
        ).fetchone()
        if not row or not row["is_active"]:
            raise HTTPException(status_code=401, detail="User account inactive or missing")
        token_sv = int(payload.get("sv", 1))
        db_sv = int(row["session_version"]) if row["session_version"] is not None else 1
        if token_sv != db_sv:
            raise HTTPException(status_code=401, detail="Session has been invalidated. Please sign in again.")
        user = dict(row)
        user["jti"] = payload["jti"]
        user["exp"] = payload["exp"]
        return user
    finally:
        conn.close()


def require_perm(perm: str):
    def _checker(user: dict = Depends(get_current_user)) -> dict:
        if not has_permission(user["role"], perm):
            raise HTTPException(status_code=403, detail=f"Missing permission: {perm}")
        return user
    return _checker


# ── Pydantic Schemas ──────────────────────────────────────────────────────────
class RegisterRequest(BaseModel):
    org_name: str = Field(..., min_length=2, max_length=100)
    full_name: str = Field(..., min_length=2, max_length=100)
    email: str = Field(..., pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(..., min_length=8, max_length=128)
    currency: str = "INR"


class LoginRequest(BaseModel):
    email: str = Field(..., pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str
    totp_code: Optional[str] = None


class CustomerCreate(BaseModel):
    name: str = Field(..., min_length=2)
    company: str = ""
    email: str = ""
    phone: str = ""
    category: str = "SMB"
    notes: str = ""


class CommCreate(BaseModel):
    channel: str = "Email"
    summary: str = Field(..., min_length=2)


class LeadCreate(BaseModel):
    name: str = Field(..., min_length=2)
    company: str = ""
    contact: str = ""
    source: str = "Website"
    message: str = ""
    est_value: float = 0.0
    assigned_to: str = ""
    followup_at: str = ""


class LeadUpdate(BaseModel):
    status: Optional[str] = None
    assigned_to: Optional[str] = None
    followup_at: Optional[str] = None


class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=2)
    customer_id: Optional[int] = None
    priority: str = "MEDIUM"
    deadline: str = ""
    owner_email: str = ""


class ProjectUpdate(BaseModel):
    status: Optional[str] = None
    progress: Optional[int] = Field(default=None, ge=0, le=100)


class TaskCreate(BaseModel):
    title: str = Field(..., min_length=2)
    project_id: Optional[int] = None
    priority: str = "MEDIUM"
    assignee_email: str = ""
    due_date: str = ""


class TaskUpdate(BaseModel):
    status: Optional[str] = None
    priority: Optional[str] = None
    assignee_email: Optional[str] = None
    due_date: Optional[str] = None


class WorkflowCreate(BaseModel):
    name: str = Field(..., min_length=2)
    trigger_type: str = "webhook"
    n8n_webhook_url: str = ""


class FinanceRecordCreate(BaseModel):
    record_type: str = Field(..., pattern="^(INCOME|EXPENSE)$")
    category: str = Field(..., min_length=2)
    amount: float = Field(..., gt=0)
    tax_amount: float = Field(default=0.0, ge=0)
    description: str = ""
    record_date: str = ""


class InvoiceCreate(BaseModel):
    customer_id: Optional[int] = None
    customer_name: str = Field(..., min_length=2)
    amount: float = Field(..., gt=0)
    tax_amount: float = Field(default=0.0, ge=0)
    due_date: str = Field(..., min_length=8)


class InvoiceStatusUpdate(BaseModel):
    status: str = Field(..., pattern="^(PENDING|PAID|OVERDUE|CANCELLED)$")


class CampaignCreate(BaseModel):
    name: str = Field(..., min_length=2)
    channel: str = "LinkedIn"
    campaign_type: str = "Content"
    budget: float = Field(default=0.0, ge=0)
    scheduled_date: str = ""


class CampaignUpdate(BaseModel):
    status: Optional[str] = None
    leads_generated: Optional[int] = Field(default=None, ge=0)


class ProductCreate(BaseModel):
    name: str = Field(..., min_length=2)
    plan_tier: str = "Starter"
    monthly_price: float = Field(..., ge=0)
    currency: str = "INR"


class SubscriptionCreate(BaseModel):
    customer_id: Optional[int] = None
    product_id: Optional[int] = None
    customer_name: str = Field(..., min_length=2)
    product_name: str = Field(..., min_length=2)
    mrr: float = Field(..., ge=0)
    renewal_date: str = ""


class TeamInviteCreate(BaseModel):
    full_name: str = Field(..., min_length=2)
    email: str = Field(..., pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(..., min_length=8)
    role: str = Field(default="member", pattern="^(admin|manager|employee|member|viewer)$")
    department: str = "Operations"


class SettingsUpdate(BaseModel):
    org_name: Optional[str] = None
    currency: Optional[str] = None
    timezone: Optional[str] = None
    theme: Optional[str] = None


class AICommandRequest(BaseModel):
    command: str = Field(..., min_length=2, max_length=1000)


# ── Health & Single-App Root ──────────────────────────────────────────────────
@app.get("/api/health")
def api_health():
    return {"status": "ok", "application": "PRAVYA SYSTEMS OS", "version": "3.0.0"}


@app.get("/", include_in_schema=False)
def serve_os_frontend():
    if FRONTEND_INDEX.exists():
        return FileResponse(FRONTEND_INDEX)
    return {"status": "ok", "application": "PRAVYA SYSTEMS OS"}


# ── 1. Authentication & Session Management ────────────────────────────────────
@app.post("/api/auth/register", status_code=201)
def register(payload: RegisterRequest, request: Request):
    email = payload.email.strip().lower()
    slug_base = re.sub(r"[^a-z0-9]+", "-", payload.org_name.lower()).strip("-") or "org"
    slug = f"{slug_base}-{secrets.token_hex(3)}"
    conn = get_conn()
    try:
        if conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            raise HTTPException(status_code=409, detail="Email already registered")
        cur_o = conn.execute(
            "INSERT INTO organisations (name, slug, currency, created_at) VALUES (?, ?, ?, ?)",
            (sanitize_text(payload.org_name), slug, payload.currency.upper(), utc_now()),
        )
        org_id = cur_o.lastrowid
        cur_u = conn.execute(
            "INSERT INTO users (org_id, full_name, email, password_hash, role, department, is_active, created_at) VALUES (?, ?, ?, ?, 'owner', 'Executive', 1, ?)",
            (org_id, sanitize_text(payload.full_name), email, hash_password(payload.password), utc_now()),
        )
        user_id = cur_u.lastrowid
        # Register the 3 standard n8n workflows in safe inactive state
        for wf_name, trig in [
            ("01_lead_intake_and_qualification", "webhook"),
            ("02_followup_reminder_engine", "schedule_daily_0900"),
            ("03_daily_owner_mis_report", "schedule_daily_2000"),
        ]:
            conn.execute(
                "INSERT INTO workflows (org_id, name, trigger_type, is_active, created_at) VALUES (?, ?, ?, 0, ?)",
                (org_id, wf_name, trig, utc_now()),
            )
        push_notification(conn, org_id, "SYSTEM", f"Welcome to PRAVYA SYSTEMS OS, {payload.full_name}.")
        write_audit(conn, org_id, email, "ORG_REGISTERED", f"Created organisation {payload.org_name}")
        conn.commit()
        token, _, exp = create_access_token(user_id, org_id, email, "owner")
        resp = JSONResponse(
            status_code=201,
            content={
                "access_token": token,
                "token_type": "bearer",
                "expires_at": exp,
                "user": {"id": user_id, "org_id": org_id, "org_name": payload.org_name, "org_slug": slug, "full_name": payload.full_name, "email": email, "role": "owner"},
            },
        )
        _set_session_cookie(resp, token, request, max_age=7200)
        return resp
    finally:
        conn.close()


@app.post("/api/auth/login")
def login(payload: LoginRequest, request: Request):
    email = payload.email.strip().lower()
    conn = get_conn()
    try:
        row = conn.execute(
            """SELECT u.*, o.name AS org_name, o.slug AS org_slug
               FROM users u JOIN organisations o ON o.id = u.org_id WHERE u.email = ?""",
            (email,),
        ).fetchone()
        if not row or not verify_password(payload.password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="Invalid email or password")
        if not row["is_active"]:
            raise HTTPException(status_code=403, detail="Account disabled")
        if row["totp_enabled"] and not verify_totp(row["totp_secret"], payload.totp_code or ""):
            conn.execute("INSERT INTO login_history (org_id, user_email, ip_address, status, created_at) VALUES (?, ?, 'client', '2FA_FAILED', ?)", (row["org_id"], row["email"], utc_now()))
            conn.commit()
            raise HTTPException(status_code=401, detail="Valid 2FA TOTP code required")
        token, _, exp = create_access_token(row["id"], row["org_id"], row["email"], row["role"], session_version=int(row["session_version"] if "session_version" in row.keys() and row["session_version"] is not None else 1))
        conn.execute("INSERT INTO login_history (org_id, user_email, ip_address, status, created_at) VALUES (?, ?, 'client', 'SUCCESS', ?)", (row["org_id"], row["email"], utc_now()))
        write_audit(conn, row["org_id"], row["email"], "USER_LOGIN", "Session started")
        conn.commit()
        resp = JSONResponse(content={
            "access_token": token,
            "token_type": "bearer",
            "expires_at": exp,
            "user": {
                "id": row["id"], "org_id": row["org_id"], "org_name": row["org_name"],
                "org_slug": row["org_slug"], "full_name": row["full_name"],
                "email": row["email"], "role": row["role"],
            },
        })
        _set_session_cookie(resp, token, request, max_age=7200)
        return resp
    finally:
        conn.close()


@app.post("/api/auth/logout")
def logout(request: Request, user: dict = Depends(get_current_user)):
    conn = get_conn()
    try:
        conn.execute("INSERT OR IGNORE INTO revoked_tokens (jti, exp) VALUES (?, ?)", (user["jti"], user["exp"]))
        write_audit(conn, user["org_id"], user["email"], "USER_LOGOUT", "Token revoked")
        conn.commit()
        resp = JSONResponse(content={"status": "logged_out"})
        _clear_session_cookie(resp, request)
        return resp
    finally:
        conn.close()


@app.get("/api/auth/me")
def me(user: dict = Depends(get_current_user)):
    return {
        "user": {k: v for k, v in user.items() if k not in ("jti", "exp")},
        "permissions": sorted(ROLE_PERMISSIONS.get(user["role"], set())),
    }


# ── 2. Central Command Dashboard (100% Live Database Records) ─────────────────
@app.get("/api/dashboard/summary")
def dashboard_summary(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    user: dict = Depends(require_perm("dashboard:read")),
):
    oid = user["org_id"]
    conn = get_conn()
    try:
        total_customers = int(conn.execute("SELECT COUNT(*) AS cnt FROM customers WHERE org_id = ?", (oid,)).fetchone()["cnt"])
        total_leads = int(conn.execute("SELECT COUNT(*) AS cnt FROM leads WHERE org_id = ?", (oid,)).fetchone()["cnt"])
        new_enquiries = int(conn.execute("SELECT COUNT(*) AS cnt FROM leads WHERE org_id = ? AND status = 'NEW'", (oid,)).fetchone()["cnt"])
        active_projects = int(conn.execute("SELECT COUNT(*) AS cnt FROM projects WHERE org_id = ? AND status != 'COMPLETED'", (oid,)).fetchone()["cnt"])
        completed_projects = int(conn.execute("SELECT COUNT(*) AS cnt FROM projects WHERE org_id = ? AND status = 'COMPLETED'", (oid,)).fetchone()["cnt"])
        fin = _compute_workspace_finance_metrics(conn, oid, start_date=start_date, end_date=end_date)
        upcoming_tasks = [dict(r) for r in conn.execute("SELECT * FROM tasks WHERE org_id = ? AND status != 'DONE' ORDER BY due_date ASC LIMIT 6", (oid,)).fetchall()]
        recent_activities = [dict(r) for r in conn.execute("SELECT * FROM audit_logs WHERE org_id = ? ORDER BY id DESC LIMIT 8", (oid,)).fetchall()]
        unread_alerts = [dict(r) for r in conn.execute("SELECT * FROM notifications WHERE org_id = ? AND is_read = 0 ORDER BY id DESC LIMIT 6", (oid,)).fetchall()]
        return {
            "currency": user.get("currency", "INR"),
            "total_customers": total_customers,
            "total_leads": total_leads,
            "new_enquiries": new_enquiries,
            "active_projects": active_projects,
            "completed_projects": completed_projects,
            # Legacy keys preserved for backward compatibility
            "revenue": fin["recorded_income"],
            "expenses": fin["recorded_expenses"],
            "net_profit": fin["net_recorded_pnl"],
            "pending_invoices_count": fin["open_invoices_count"],
            "pending_invoices_amount": fin["open_invoices_amount"],
            "overdue_invoices_count": fin["overdue_invoices_count"],
            "subscription_mrr": fin["subscription_mrr"],
            # Explicit v6.4 separated financial metrics (exact parity with /api/finance/pnl)
            "recorded_income": fin["recorded_income"],
            "recorded_expenses": fin["recorded_expenses"],
            "net_recorded_pnl": fin["net_recorded_pnl"],
            "sales_pipeline_value": fin["sales_pipeline_value"],
            "open_invoices_and_pipeline": fin["open_invoices_and_pipeline"],
            "provider_verified_collections": fin["provider_verified_collections"],
            "live_payment_transfers_enabled": False,
            "date_range": fin["date_range"],
            "upcoming_tasks": upcoming_tasks,
            "recent_activities": recent_activities,
            "business_alerts": unread_alerts,
            "hypothetical_forecast_note": "Recorded bookkeeping totals are separated from open invoices/pipeline and payment-provider-verified collections.",
        }
    finally:
        conn.close()


# ── 3. Central AI Assistant (Real DB Queries + Permission-Checked Actions) ────
@app.post("/api/ai/command")
def ai_command(payload: AICommandRequest, user: dict = Depends(require_perm("ai:execute"))):
    cmd = payload.command.strip()
    low = cmd.lower()
    oid = user["org_id"]
    engine = "live_llm_configured" if (os.environ.get("GEMINI_API_KEY") or os.environ.get("OPENAI_API_KEY")) else "internal_rule_engine"
    conn = get_conn()
    try:
        if "follow-up" in low or "follow up" in low:
            if "create" not in low:
                rows = [dict(r) for r in conn.execute("SELECT id, name, company, tier, score, status FROM leads WHERE org_id = ? AND (followup_at = '' OR followup_at IS NULL) ORDER BY score DESC LIMIT 20", (oid,)).fetchall()]
                msg = f"Found {len(rows)} lead(s) without a scheduled follow-up." if rows else "All leads currently have a follow-up scheduled."
                return {"engine": engine, "intent": "leads_no_followup", "message": msg, "data": rows, "suggested_action": "confirm_create_followup_tasks" if rows else None}

        if "new customer" in low or "show my customer" in low or "list customer" in low:
            rows = [dict(r) for r in conn.execute("SELECT id, name, company, category, status, created_at FROM customers WHERE org_id = ? ORDER BY id DESC LIMIT 10", (oid,)).fetchall()]
            msg = f"Found {len(rows)} customer(s) in your live CRM database." if rows else "No customers recorded yet in your CRM database."
            return {"engine": engine, "intent": "crm_lookup", "message": msg, "data": rows}

        if "overdue invoice" in low or "pending invoice" in low:
            today_iso = date.today().isoformat()
            rows = [dict(r) for r in conn.execute("SELECT invoice_number, customer_name, amount, status, due_date FROM invoices WHERE org_id = ? AND status IN ('PENDING','OVERDUE') AND due_date <= ? ORDER BY due_date ASC", (oid, today_iso)).fetchall()]
            total = sum(float(r["amount"]) for r in rows)
            msg = f"Found {len(rows)} overdue/due invoice(s) totaling {user['currency']} {total:,.2f}." if rows else "No overdue invoices found."
            return {"engine": engine, "intent": "invoice_lookup", "message": msg, "data": rows}

        if "revenue" in low or "profit" in low or "financial" in low:
            rev = float(conn.execute("SELECT COALESCE(SUM(amount), 0) FROM financial_records WHERE org_id = ? AND record_type = 'INCOME'", (oid,)).fetchone()[0])
            exp = float(conn.execute("SELECT COALESCE(SUM(amount), 0) FROM financial_records WHERE org_id = ? AND record_type = 'EXPENSE'", (oid,)).fetchone()[0])
            mrr = float(conn.execute("SELECT COALESCE(SUM(mrr), 0) FROM subscriptions WHERE org_id = ? AND status = 'ACTIVE'", (oid,)).fetchone()[0])
            return {
                "engine": engine,
                "intent": "finance_analysis",
                "message": f"Verified Ledger: Revenue {user['currency']} {rev:,.2f}, Expenses {user['currency']} {exp:,.2f}, Net Profit {user['currency']} {rev - exp:,.2f}, Active Subscription MRR {user['currency']} {mrr:,.2f}.",
                "data": {"revenue": rev, "expenses": exp, "net_profit": rev - exp, "mrr": mrr},
            }

        if "create" in low and "task" in low:
            if not has_permission(user["role"], "projects:write"):
                raise HTTPException(status_code=403, detail="Your role cannot create tasks via AI Assistant")
            title = cmd.split(":", 1)[1].strip() if ":" in cmd else cmd.replace("create a follow-up task", "").replace("create task", "").strip() or "AI Follow-up Task"
            cur = conn.execute(
                "INSERT INTO tasks (org_id, title, status, priority, assignee_email, due_date, created_at) VALUES (?, ?, 'TODO', 'HIGH', ?, ?, ?)",
                (oid, sanitize_text(title), user["email"], date.today().isoformat(), utc_now()),
            )
            push_notification(conn, oid, "TASK", f"AI Assistant created task: {title}")
            write_audit(conn, oid, user["email"], "AI_TASK_CREATED", title)
            conn.commit()
            return {"engine": engine, "intent": "task_created", "message": f"Created task #{cur.lastrowid}: '{title}'.", "data": {"task_id": cur.lastrowid, "title": title}}

        if "proposal" in low:
            return {
                "engine": engine,
                "intent": "proposal_draft",
                "message": (
                    f"Sales Proposal Outline ({user['org_name']}):\n"
                    "1. Problem Statement: Manual enquiry tracking and delayed follow-ups.\n"
                    "2. Proposed Solution: Unified PRAVYA SYSTEMS OS CRM + n8n WhatsApp/Email automation + Live MIS.\n"
                    "3. Delivery Timeline: 7–14 days implementation + 30-day pilot support.\n"
                    "4. Commercials: Insert agreed setup & monthly retainer before sending."
                ),
                "data": {},
            }

        # Default: real business performance summary from DB
        leads_c = int(conn.execute("SELECT COUNT(*) AS cnt FROM leads WHERE org_id = ?", (oid,)).fetchone()["cnt"])
        cust_c = int(conn.execute("SELECT COUNT(*) AS cnt FROM customers WHERE org_id = ?", (oid,)).fetchone()["cnt"])
        proj_c = int(conn.execute("SELECT COUNT(*) AS cnt FROM projects WHERE org_id = ? AND status != 'COMPLETED'", (oid,)).fetchone()["cnt"])
        open_t = int(conn.execute("SELECT COUNT(*) AS cnt FROM tasks WHERE org_id = ? AND status != 'DONE'", (oid,)).fetchone()["cnt"])
        return {
            "engine": engine,
            "intent": "business_summary",
            "message": f"Live Snapshot for {user['org_name']}: {cust_c} customers, {leads_c} leads, {proj_c} active projects, and {open_t} open tasks. Try commands like 'Show my new customers', 'Analyse this month\\'s revenue', 'Find overdue invoices', or 'Create a follow-up task: Call pilot lead'.",
            "data": {"customers": cust_c, "leads": leads_c, "active_projects": proj_c, "open_tasks": open_t},
        }
    finally:
        conn.close()


# ── 4. CRM Module ─────────────────────────────────────────────────────────────
class CustomerUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2)
    company: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    category: Optional[str] = None
    status: Optional[str] = None
    notes: Optional[str] = None


@app.post("/api/customers", status_code=201)
def create_customer(payload: CustomerCreate, user: dict = Depends(require_perm("crm:write"))):
    oid = user["org_id"]
    clean_email = sanitize_text(payload.email).strip()
    email_norm = _norm_email(clean_email)
    with _CRM_EMAIL_LOCK:
        conn = get_conn()
        try:
            cross_warning = None
            if email_norm:
                dup = conn.execute(
                    "SELECT id FROM customers WHERE org_id = ? AND (email_normalized = ? OR LOWER(TRIM(email)) = ?) LIMIT 1",
                    (oid, email_norm, email_norm),
                ).fetchone()
                if dup:
                    raise HTTPException(status_code=409, detail="This email already exists in this workspace.")
                lead_match = conn.execute(
                    "SELECT id, name FROM leads WHERE org_id = ? AND (email_normalized = ? OR LOWER(TRIM(contact)) = ?) LIMIT 1",
                    (oid, email_norm, email_norm),
                ).fetchone()
                if lead_match:
                    cross_warning = f"Note: {clean_email} also matches lead #{lead_match['id']} ({lead_match['name']}). You can convert or link that lead in CRM."
            cur = conn.execute(
                "INSERT INTO customers (org_id, name, company, email, email_normalized, phone, category, notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (oid, sanitize_text(payload.name), sanitize_text(payload.company), clean_email, email_norm, sanitize_text(payload.phone), sanitize_text(payload.category), sanitize_text(payload.notes), utc_now()),
            )
            push_notification(conn, oid, "CRM", f"New customer added: {payload.name}")
            write_audit(conn, oid, user["email"], "CUSTOMER_CREATED", f"{payload.name} ({clean_email})")
            conn.commit()
            res = dict(conn.execute("SELECT * FROM customers WHERE id = ?", (cur.lastrowid,)).fetchone())
            if cross_warning:
                res["cross_type_warning"] = cross_warning
            return res
        finally:
            conn.close()


@app.patch("/api/customers/{customer_id}")
def update_customer(customer_id: int, payload: CustomerUpdate, user: dict = Depends(require_perm("crm:write"))):
    oid = user["org_id"]
    with _CRM_EMAIL_LOCK:
        conn = get_conn()
        try:
            row = conn.execute("SELECT * FROM customers WHERE id = ? AND org_id = ?", (customer_id, oid)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Customer not found")
            new_name = sanitize_text(payload.name) if payload.name is not None else row["name"]
            new_company = sanitize_text(payload.company) if payload.company is not None else row["company"]
            new_email = sanitize_text(payload.email).strip() if payload.email is not None else row["email"]
            new_email_norm = _norm_email(new_email)
            new_phone = sanitize_text(payload.phone) if payload.phone is not None else row["phone"]
            new_cat = sanitize_text(payload.category) if payload.category is not None else row["category"]
            new_status = sanitize_text(payload.status).upper() if payload.status is not None else row["status"]
            new_notes = sanitize_text(payload.notes) if payload.notes is not None else row["notes"]

            cross_warning = None
            if new_email_norm:
                dup = conn.execute(
                    "SELECT id FROM customers WHERE org_id = ? AND id != ? AND (email_normalized = ? OR LOWER(TRIM(email)) = ?) LIMIT 1",
                    (oid, customer_id, new_email_norm, new_email_norm),
                ).fetchone()
                if dup:
                    raise HTTPException(status_code=409, detail="This email already exists in this workspace.")
                lead_match = conn.execute(
                    "SELECT id, name FROM leads WHERE org_id = ? AND (email_normalized = ? OR LOWER(TRIM(contact)) = ?) LIMIT 1",
                    (oid, new_email_norm, new_email_norm),
                ).fetchone()
                if lead_match:
                    cross_warning = f"Note: {new_email} also matches lead #{lead_match['id']} ({lead_match['name']})."

            conn.execute(
                "UPDATE customers SET name = ?, company = ?, email = ?, email_normalized = ?, phone = ?, category = ?, status = ?, notes = ? WHERE id = ? AND org_id = ?",
                (new_name, new_company, new_email, new_email_norm, new_phone, new_cat, new_status, new_notes, customer_id, oid),
            )
            write_audit(conn, oid, user["email"], "CUSTOMER_UPDATED", f"customer:{customer_id} ({new_name})")
            conn.commit()
            res = dict(conn.execute("SELECT * FROM customers WHERE id = ?", (customer_id,)).fetchone())
            if cross_warning:
                res["cross_type_warning"] = cross_warning
            return res
        finally:
            conn.close()


@app.get("/api/customers")
def list_customers(q: Optional[str] = None, category: Optional[str] = None, user: dict = Depends(require_perm("crm:read"))):
    conn = get_conn()
    try:
        sql = "SELECT * FROM customers WHERE org_id = ?"
        params: list = [user["org_id"]]
        if category:
            sql += " AND category = ?"
            params.append(category)
        if q:
            sql += " AND (LOWER(name) LIKE ? OR LOWER(company) LIKE ? OR LOWER(email) LIKE ?)"
            like = f"%{q.lower()}%"
            params.extend([like, like, like])
        sql += " ORDER BY id DESC"
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


@app.post("/api/customers/{customer_id}/communications", status_code=201)
def add_communication(customer_id: int, payload: CommCreate, user: dict = Depends(require_perm("crm:write"))):
    conn = get_conn()
    try:
        if not conn.execute("SELECT 1 FROM customers WHERE id = ? AND org_id = ?", (customer_id, user["org_id"])).fetchone():
            raise HTTPException(status_code=404, detail="Customer not found")
        cur = conn.execute(
            "INSERT INTO communications (org_id, customer_id, channel, summary, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user["org_id"], customer_id, sanitize_text(payload.channel), sanitize_text(payload.summary), user["email"], utc_now()),
        )
        conn.commit()
        return dict(conn.execute("SELECT * FROM communications WHERE id = ?", (cur.lastrowid,)).fetchone())
    finally:
        conn.close()


@app.get("/api/customers/export")
def export_customers_csv(user: dict = Depends(require_perm("crm:read"))):
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM customers WHERE org_id = ? ORDER BY id DESC", (user["org_id"],)).fetchall()
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["id", "name", "company", "email", "phone", "category", "status", "created_at"])
        for r in rows:
            w.writerow([r["id"], r["name"], r["company"], r["email"], r["phone"], r["category"], r["status"], r["created_at"]])
        buf.seek(0)
        return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=pravya_customers.csv"})
    finally:
        conn.close()


# ── 5. Lead Management (LeadPulse Lite Integrated) ────────────────────────────
@app.post("/api/public/enquiry/{org_slug}", status_code=201)
def public_enquiry(org_slug: str, payload: LeadCreate):
    conn = get_conn()
    try:
        org = conn.execute("SELECT id FROM organisations WHERE slug = ? AND status = 'active'", (org_slug,)).fetchone()
        if not org:
            raise HTTPException(status_code=404, detail="Organisation not found")
        score, tier, draft = qualify_lead(payload.name, payload.message, payload.est_value)
        cur = conn.execute(
            "INSERT INTO leads (org_id, name, company, contact, source, message, score, tier, status, est_value, ai_draft, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'NEW', ?, ?, ?)",
            (org["id"], sanitize_text(payload.name), sanitize_text(payload.company), sanitize_text(payload.contact), sanitize_text(payload.source), sanitize_text(payload.message), score, tier, payload.est_value, draft, utc_now()),
        )
        push_notification(conn, org["id"], "LEAD", f"New {tier} public enquiry from {payload.name}")
        conn.commit()
        return {"id": cur.lastrowid, "score": score, "tier": tier, "status": "received"}
    finally:
        conn.close()


@app.post("/api/leads", status_code=201)
def create_lead(payload: LeadCreate, user: dict = Depends(require_perm("leads:write"))):
    oid = user["org_id"]
    clean_contact = sanitize_text(payload.contact).strip()
    email_norm = _extract_lead_email(clean_contact)
    score, tier, draft = qualify_lead(payload.name, payload.message, payload.est_value)
    with _CRM_EMAIL_LOCK:
        conn = get_conn()
        try:
            cross_warning = None
            if email_norm:
                dup = conn.execute(
                    "SELECT id FROM leads WHERE org_id = ? AND (email_normalized = ? OR LOWER(TRIM(contact)) = ?) LIMIT 1",
                    (oid, email_norm, email_norm),
                ).fetchone()
                if dup:
                    raise HTTPException(status_code=409, detail="This email already exists in this workspace.")
                cust_match = conn.execute(
                    "SELECT id, name FROM customers WHERE org_id = ? AND (email_normalized = ? OR LOWER(TRIM(email)) = ?) LIMIT 1",
                    (oid, email_norm, email_norm),
                ).fetchone()
                if cust_match:
                    cross_warning = f"Note: {clean_contact} already belongs to customer #{cust_match['id']} ({cust_match['name']})."
            cur = conn.execute(
                "INSERT INTO leads (org_id, name, company, contact, email_normalized, source, message, score, tier, status, assigned_to, est_value, followup_at, ai_draft, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'NEW', ?, ?, ?, ?, ?)",
                (oid, sanitize_text(payload.name), sanitize_text(payload.company), clean_contact, email_norm, sanitize_text(payload.source), sanitize_text(payload.message), score, tier, sanitize_text(payload.assigned_to), payload.est_value, sanitize_text(payload.followup_at), draft, utc_now()),
            )
            push_notification(conn, oid, "LEAD", f"New {tier} lead: {payload.name} (Score {score})")
            write_audit(conn, oid, user["email"], "LEAD_CREATED", f"{payload.name} ({tier})")
            conn.commit()
            res = dict(conn.execute("SELECT * FROM leads WHERE id = ?", (cur.lastrowid,)).fetchone())
            if cross_warning:
                res["cross_type_warning"] = cross_warning
            return res
        finally:
            conn.close()


@app.get("/api/leads")
def list_leads(tier: Optional[str] = None, status_filter: Optional[str] = None, q: Optional[str] = None, user: dict = Depends(require_perm("leads:read"))):
    conn = get_conn()
    try:
        sql = "SELECT * FROM leads WHERE org_id = ?"
        params: list = [user["org_id"]]
        if tier:
            sql += " AND tier = ?"
            params.append(tier.upper())
        if status_filter:
            sql += " AND status = ?"
            params.append(status_filter.upper())
        if q:
            sql += " AND (LOWER(name) LIKE ? OR LOWER(company) LIKE ? OR LOWER(message) LIKE ?)"
            like = f"%{q.lower()}%"
            params.extend([like, like, like])
        sql += " ORDER BY id DESC"
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


@app.patch("/api/leads/{lead_id}")
def update_lead(lead_id: int, payload: LeadUpdate, user: dict = Depends(require_perm("leads:write"))):
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM leads WHERE id = ? AND org_id = ?", (lead_id, user["org_id"])).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Lead not found")
        new_status = payload.status or row["status"]
        new_assign = sanitize_text(payload.assigned_to) if payload.assigned_to is not None else row["assigned_to"]
        new_fu = sanitize_text(payload.followup_at) if payload.followup_at is not None else row["followup_at"]
        conn.execute("UPDATE leads SET status = ?, assigned_to = ?, followup_at = ? WHERE id = ? AND org_id = ?", (new_status, new_assign, new_fu, lead_id, user["org_id"]))
        write_audit(conn, user["org_id"], user["email"], "LEAD_UPDATED", f"lead:{lead_id}->{new_status}")
        conn.commit()
        return dict(conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone())
    finally:
        conn.close()


@app.delete("/api/leads/{lead_id}")
def delete_lead(lead_id: int, user: dict = Depends(require_perm("leads:write"))):
    conn = get_conn()
    try:
        cur = conn.execute("DELETE FROM leads WHERE id = ? AND org_id = ?", (lead_id, user["org_id"]))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Lead not found")
        write_audit(conn, user["org_id"], user["email"], "LEAD_DELETED", f"lead:{lead_id}")
        conn.commit()
        return {"deleted": True, "id": lead_id}
    finally:
        conn.close()


@app.get("/api/leads/export")
def export_leads_csv(user: dict = Depends(require_perm("leads:read"))):
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM leads WHERE org_id = ? ORDER BY id DESC", (user["org_id"],)).fetchall()
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["id", "name", "company", "contact", "source", "score", "tier", "status", "est_value", "created_at"])
        for r in rows:
            w.writerow([r["id"], r["name"], r["company"], r["contact"], r["source"], r["score"], r["tier"], r["status"], r["est_value"], r["created_at"]])
        buf.seek(0)
        return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=pravya_leads.csv"})
    finally:
        conn.close()


# ── 6. Projects & Tasks ───────────────────────────────────────────────────────
@app.post("/api/projects", status_code=201)
def create_project(payload: ProjectCreate, user: dict = Depends(require_perm("projects:write"))):
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO projects (org_id, name, customer_id, status, priority, progress, deadline, owner_email, created_at) VALUES (?, ?, ?, 'ACTIVE', ?, 0, ?, ?, ?)",
            (user["org_id"], sanitize_text(payload.name), payload.customer_id, payload.priority.upper(), sanitize_text(payload.deadline), sanitize_text(payload.owner_email or user["email"]), utc_now()),
        )
        write_audit(conn, user["org_id"], user["email"], "PROJECT_CREATED", payload.name)
        conn.commit()
        return dict(conn.execute("SELECT * FROM projects WHERE id = ?", (cur.lastrowid,)).fetchone())
    finally:
        conn.close()


@app.get("/api/projects")
def list_projects(user: dict = Depends(require_perm("projects:read"))):
    conn = get_conn()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM projects WHERE org_id = ? ORDER BY id DESC", (user["org_id"],)).fetchall()]
    finally:
        conn.close()


@app.patch("/api/projects/{project_id}")
def update_project(project_id: int, payload: ProjectUpdate, user: dict = Depends(require_perm("projects:write"))):
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM projects WHERE id = ? AND org_id = ?", (project_id, user["org_id"])).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Project not found")
        new_status = payload.status.upper() if payload.status else row["status"]
        new_prog = payload.progress if payload.progress is not None else (100 if new_status == "COMPLETED" else row["progress"])
        conn.execute("UPDATE projects SET status = ?, progress = ? WHERE id = ? AND org_id = ?", (new_status, new_prog, project_id, user["org_id"]))
        conn.commit()
        return dict(conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone())
    finally:
        conn.close()


@app.post("/api/tasks", status_code=201)
def create_task(payload: TaskCreate, user: dict = Depends(require_perm("projects:write"))):
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO tasks (org_id, project_id, title, status, priority, assignee_email, due_date, created_at) VALUES (?, ?, ?, 'TODO', ?, ?, ?, ?)",
            (user["org_id"], payload.project_id, sanitize_text(payload.title), payload.priority.upper(), sanitize_text(payload.assignee_email or user["email"]), sanitize_text(payload.due_date), utc_now()),
        )
        push_notification(conn, user["org_id"], "TASK", f"Task assigned: {payload.title}")
        conn.commit()
        return dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (cur.lastrowid,)).fetchone())
    finally:
        conn.close()


@app.get("/api/tasks")
def list_tasks(user: dict = Depends(require_perm("projects:read"))):
    conn = get_conn()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM tasks WHERE org_id = ? ORDER BY id DESC", (user["org_id"],)).fetchall()]
    finally:
        conn.close()


@app.patch("/api/tasks/{task_id}")
def update_task(task_id: int, payload: TaskUpdate, user: dict = Depends(require_perm("projects:write"))):
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM tasks WHERE id = ? AND org_id = ?", (task_id, user["org_id"])).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Task not found")
        conn.execute(
            "UPDATE tasks SET status = ?, priority = ?, assignee_email = ?, due_date = ? WHERE id = ? AND org_id = ?",
            (
                payload.status.upper() if payload.status else row["status"],
                payload.priority.upper() if payload.priority else row["priority"],
                sanitize_text(payload.assignee_email) if payload.assignee_email is not None else row["assignee_email"],
                sanitize_text(payload.due_date) if payload.due_date is not None else row["due_date"],
                task_id,
                user["org_id"],
            ),
        )
        conn.commit()
        return dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone())
    finally:
        conn.close()


# ── 7. Automation Module (n8n Integrated) ─────────────────────────────────────
@app.get("/api/workflows")
def list_workflows(user: dict = Depends(require_perm("automation:read"))):
    conn = get_conn()
    try:
        wfs = [dict(r) for r in conn.execute("SELECT * FROM workflows WHERE org_id = ? ORDER BY id ASC", (user["org_id"],)).fetchall()]
        runs = [dict(r) for r in conn.execute("SELECT * FROM workflow_runs WHERE org_id = ? ORDER BY id DESC LIMIT 20", (user["org_id"],)).fetchall()]
        return {"workflows": wfs, "recent_runs": runs}
    finally:
        conn.close()


@app.post("/api/workflows", status_code=201)
def create_workflow(payload: WorkflowCreate, user: dict = Depends(require_perm("automation:write"))):
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO workflows (org_id, name, trigger_type, n8n_webhook_url, is_active, created_at) VALUES (?, ?, ?, ?, 0, ?)",
            (user["org_id"], sanitize_text(payload.name), sanitize_text(payload.trigger_type), sanitize_text(payload.n8n_webhook_url), utc_now()),
        )
        conn.commit()
        return dict(conn.execute("SELECT * FROM workflows WHERE id = ?", (cur.lastrowid,)).fetchone())
    finally:
        conn.close()


@app.post("/api/workflows/{wf_id}/toggle")
def toggle_workflow(wf_id: int, user: dict = Depends(require_perm("automation:write"))):
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM workflows WHERE id = ? AND org_id = ?", (wf_id, user["org_id"])).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Workflow not found")
        nxt = 0 if row["is_active"] else 1
        conn.execute("UPDATE workflows SET is_active = ? WHERE id = ? AND org_id = ?", (nxt, wf_id, user["org_id"]))
        write_audit(conn, user["org_id"], user["email"], "WORKFLOW_TOGGLED", f"{row['name']} -> {'ACTIVE' if nxt else 'PAUSED'}")
        conn.commit()
        return dict(conn.execute("SELECT * FROM workflows WHERE id = ?", (wf_id,)).fetchone())
    finally:
        conn.close()


@app.post("/api/workflows/{wf_id}/trigger")
def trigger_workflow(wf_id: int, user: dict = Depends(require_perm("automation:write"))):
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM workflows WHERE id = ? AND org_id = ?", (wf_id, user["org_id"])).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Workflow not found")
        detail = f"Executed local trigger for {row['name']} (n8n webhook: {row['n8n_webhook_url'] or 'not configured'})"
        conn.execute("UPDATE workflows SET runs_count = runs_count + 1, last_status = 'SUCCESS' WHERE id = ?", (wf_id,))
        conn.execute("INSERT INTO workflow_runs (org_id, workflow_id, status, detail, executed_at) VALUES (?, ?, 'SUCCESS', ?, ?)", (user["org_id"], wf_id, detail, utc_now()))
        conn.commit()
        return {"status": "SUCCESS", "detail": detail}
    finally:
        conn.close()


# ── 8. Finance & Invoices Module (No Real Payment Transfers) ──────────────────
@app.post("/api/finance/records", status_code=201)
def create_finance_record(payload: FinanceRecordCreate, user: dict = Depends(require_perm("finance:write"))):
    conn = get_conn()
    try:
        rec_date = payload.record_date or date.today().isoformat()
        cur = conn.execute(
            "INSERT INTO financial_records (org_id, record_type, category, amount, tax_amount, description, record_date, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user["org_id"], payload.record_type, sanitize_text(payload.category), payload.amount, payload.tax_amount, sanitize_text(payload.description), rec_date, utc_now()),
        )
        write_audit(conn, user["org_id"], user["email"], "FINANCE_RECORDED", f"{payload.record_type} {payload.amount} ({payload.category})")
        conn.commit()
        return dict(conn.execute("SELECT * FROM financial_records WHERE id = ?", (cur.lastrowid,)).fetchone())
    finally:
        conn.close()


@app.get("/api/finance/pnl")
def finance_pnl(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    record_type: Optional[str] = None,
    category: Optional[str] = None,
    user: dict = Depends(require_perm("finance:read")),
):
    oid = user["org_id"]
    conn = get_conn()
    try:
        fin = _compute_workspace_finance_metrics(conn, oid, start_date=start_date, end_date=end_date)
        sql = "SELECT * FROM financial_records WHERE org_id = ?"
        params: list = [oid]
        if start_date:
            sql += " AND record_date >= ?"
            params.append(start_date[:10])
        if end_date:
            sql += " AND record_date <= ?"
            params.append(end_date[:10])
        if record_type and record_type.upper() in ("INCOME", "EXPENSE"):
            sql += " AND record_type = ?"
            params.append(record_type.upper())
        if category:
            sql += " AND LOWER(category) LIKE ?"
            params.append(f"%{category.strip().lower()}%")
        sql += " ORDER BY record_date DESC, id DESC"
        records = [dict(r) for r in conn.execute(sql, params).fetchall()]
        return {
            "currency": user.get("currency", "INR"),
            "total_income": fin["recorded_income"],
            "total_expenses": fin["recorded_expenses"],
            "net_profit": fin["net_recorded_pnl"],
            "recorded_income": fin["recorded_income"],
            "recorded_expenses": fin["recorded_expenses"],
            "net_recorded_pnl": fin["net_recorded_pnl"],
            "open_invoices_count": fin["open_invoices_count"],
            "open_invoices_amount": fin["open_invoices_amount"],
            "sales_pipeline_value": fin["sales_pipeline_value"],
            "open_invoices_and_pipeline": fin["open_invoices_and_pipeline"],
            "provider_verified_collections": fin["provider_verified_collections"],
            "total_tax_recorded": fin["total_tax_recorded"],
            "subscription_mrr": fin["subscription_mrr"],
            "live_payment_transfers_enabled": False,
            "date_range": fin["date_range"],
            "records": records,
        }
    finally:
        conn.close()


@app.get("/api/finance/export")
def export_finance_csv(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    user: dict = Depends(require_perm("finance:read")),
):
    conn = get_conn()
    try:
        sql = "SELECT id, record_type, category, amount, tax_amount, description, record_date, created_at FROM financial_records WHERE org_id = ?"
        params: list = [user["org_id"]]
        if start_date:
            sql += " AND record_date >= ?"
            params.append(start_date[:10])
        if end_date:
            sql += " AND record_date <= ?"
            params.append(end_date[:10])
        sql += " ORDER BY record_date DESC, id DESC"
        rows = conn.execute(sql, params).fetchall()
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["id", "record_type", "category", "amount", "tax_amount", "description", "record_date", "created_at"])
        for r in rows:
            w.writerow([r["id"], r["record_type"], r["category"], r["amount"], r["tax_amount"], r["description"], r["record_date"], r["created_at"]])
        buf.seek(0)
        return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=nexora_finance_ledger.csv"})
    finally:
        conn.close()


@app.post("/api/invoices", status_code=201)
def create_invoice(payload: InvoiceCreate, user: dict = Depends(require_perm("finance:write"))):
    conn = get_conn()
    try:
        cnt = int(conn.execute("SELECT COUNT(*) AS cnt FROM invoices WHERE org_id = ?", (user["org_id"],)).fetchone()["cnt"]) + 1
        inv_no = f"INV-{date.today().year}-{cnt:04d}"
        cur = conn.execute(
            "INSERT INTO invoices (org_id, invoice_number, customer_id, customer_name, amount, tax_amount, status, due_date, created_at) VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)",
            (user["org_id"], inv_no, payload.customer_id, sanitize_text(payload.customer_name), payload.amount, payload.tax_amount, sanitize_text(payload.due_date), utc_now()),
        )
        push_notification(conn, user["org_id"], "INVOICE", f"Created invoice {inv_no} for {payload.customer_name} (due {payload.due_date})")
        conn.commit()
        return dict(conn.execute("SELECT * FROM invoices WHERE id = ?", (cur.lastrowid,)).fetchone())
    finally:
        conn.close()


@app.get("/api/invoices")
def list_invoices(user: dict = Depends(require_perm("finance:read"))):
    conn = get_conn()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM invoices WHERE org_id = ? ORDER BY id DESC", (user["org_id"],)).fetchall()]
    finally:
        conn.close()


@app.patch("/api/invoices/{invoice_id}/status")
def update_invoice_status(invoice_id: int, payload: InvoiceStatusUpdate, user: dict = Depends(require_perm("finance:write"))):
    conn = get_conn()
    try:
        cur = conn.execute("UPDATE invoices SET status = ? WHERE id = ? AND org_id = ?", (payload.status, invoice_id, user["org_id"]))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Invoice not found")
        write_audit(conn, user["org_id"], user["email"], "INVOICE_STATUS", f"invoice:{invoice_id}->{payload.status}")
        conn.commit()
        return dict(conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone())
    finally:
        conn.close()


# ── 9. Marketing Module (No Auto-Sending Without Approval) ────────────────────
@app.post("/api/marketing/campaigns", status_code=201)
def create_campaign(payload: CampaignCreate, user: dict = Depends(require_perm("marketing:write"))):
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO campaigns (org_id, name, channel, campaign_type, status, budget, leads_generated, scheduled_date, created_at) VALUES (?, ?, ?, ?, 'DRAFT', ?, 0, ?, ?)",
            (user["org_id"], sanitize_text(payload.name), sanitize_text(payload.channel), sanitize_text(payload.campaign_type), payload.budget, sanitize_text(payload.scheduled_date), utc_now()),
        )
        conn.commit()
        return dict(conn.execute("SELECT * FROM campaigns WHERE id = ?", (cur.lastrowid,)).fetchone())
    finally:
        conn.close()


@app.get("/api/marketing/campaigns")
def list_campaigns(user: dict = Depends(require_perm("marketing:read"))):
    conn = get_conn()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM campaigns WHERE org_id = ? ORDER BY id DESC", (user["org_id"],)).fetchall()]
    finally:
        conn.close()


@app.patch("/api/marketing/campaigns/{camp_id}")
def update_campaign(camp_id: int, payload: CampaignUpdate, user: dict = Depends(require_perm("marketing:write"))):
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM campaigns WHERE id = ? AND org_id = ?", (camp_id, user["org_id"])).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Campaign not found")
        conn.execute(
            "UPDATE campaigns SET status = ?, leads_generated = ? WHERE id = ? AND org_id = ?",
            (payload.status.upper() if payload.status else row["status"], payload.leads_generated if payload.leads_generated is not None else row["leads_generated"], camp_id, user["org_id"]),
        )
        conn.commit()
        return dict(conn.execute("SELECT * FROM campaigns WHERE id = ?", (camp_id,)).fetchone())
    finally:
        conn.close()


# ── 10. Products & Subscriptions (Live Payments Disabled Pending Approval) ────
@app.post("/api/products", status_code=201)
def create_product(payload: ProductCreate, user: dict = Depends(require_perm("products:write"))):
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO products (org_id, name, plan_tier, monthly_price, currency, status, created_at) VALUES (?, ?, ?, ?, ?, 'ACTIVE', ?)",
            (user["org_id"], sanitize_text(payload.name), sanitize_text(payload.plan_tier), payload.monthly_price, payload.currency.upper(), utc_now()),
        )
        conn.commit()
        return dict(conn.execute("SELECT * FROM products WHERE id = ?", (cur.lastrowid,)).fetchone())
    finally:
        conn.close()


@app.get("/api/products")
def list_products(user: dict = Depends(require_perm("products:read"))):
    conn = get_conn()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM products WHERE org_id = ? ORDER BY id DESC", (user["org_id"],)).fetchall()]
    finally:
        conn.close()


@app.post("/api/subscriptions", status_code=201)
def create_subscription(payload: SubscriptionCreate, user: dict = Depends(require_perm("products:write"))):
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO subscriptions (org_id, customer_id, product_id, customer_name, product_name, mrr, status, renewal_date, created_at) VALUES (?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?)",
            (user["org_id"], payload.customer_id, payload.product_id, sanitize_text(payload.customer_name), sanitize_text(payload.product_name), payload.mrr, sanitize_text(payload.renewal_date), utc_now()),
        )
        conn.commit()
        return dict(conn.execute("SELECT * FROM subscriptions WHERE id = ?", (cur.lastrowid,)).fetchone())
    finally:
        conn.close()


@app.get("/api/subscriptions")
def list_subscriptions(user: dict = Depends(require_perm("products:read"))):
    conn = get_conn()
    try:
        subs = [dict(r) for r in conn.execute("SELECT * FROM subscriptions WHERE org_id = ? ORDER BY id DESC", (user["org_id"],)).fetchall()]
        return {"live_payment_gateway_enabled": False, "total_mrr": sum(float(s["mrr"]) for s in subs if s["status"] == "ACTIVE"), "subscriptions": subs}
    finally:
        conn.close()


# ── 11. Analytics & BI Module ─────────────────────────────────────────────────
@app.get("/api/analytics/full")
def analytics_full(user: dict = Depends(require_perm("analytics:read"))):
    oid = user["org_id"]
    conn = get_conn()
    try:
        leads = conn.execute("SELECT tier, status, source, est_value FROM leads WHERE org_id = ?", (oid,)).fetchall()
        by_tier = {"HOT": 0, "WARM": 0, "COLD": 0}
        by_source: dict[str, int] = {}
        won = 0
        for l in leads:
            by_tier[l["tier"]] = by_tier.get(l["tier"], 0) + 1
            by_source[l["source"]] = by_source.get(l["source"], 0) + 1
            if l["status"] == "WON":
                won += 1
        conv_rate = round((won / len(leads)) * 100, 1) if leads else 0.0
        fin = _compute_workspace_finance_metrics(conn, oid)
        rev = fin["recorded_income"]
        exp = fin["recorded_expenses"]
        mrr = fin["subscription_mrr"]
        camp_leads = int(conn.execute("SELECT COALESCE(SUM(leads_generated), 0) AS cnt FROM campaigns WHERE org_id = ?", (oid,)).fetchone()["cnt"])
        proj_done = int(conn.execute("SELECT COUNT(*) AS cnt FROM projects WHERE org_id = ? AND status = 'COMPLETED'", (oid,)).fetchone()["cnt"])
        proj_all = int(conn.execute("SELECT COUNT(*) AS cnt FROM projects WHERE org_id = ?", (oid,)).fetchone()["cnt"])
        return {
            "lead_conversion_pct": conv_rate,
            "leads_by_tier": by_tier,
            "leads_by_source": by_source,
            "total_revenue": round(rev, 2),
            "total_expenses": round(exp, 2),
            "net_profit": round(rev - exp, 2),
            "subscription_mrr": round(mrr, 2),
            "marketing_leads_generated": camp_leads,
            "projects_completed": proj_done,
            "projects_total": proj_all,
        }
    finally:
        conn.close()


# ── 12. Document Management (Real Upload & Download) ──────────────────────────
@app.post("/api/documents/upload", status_code=201)
async def upload_document(
    file: UploadFile = File(...),
    folder: str = Form(default="General"),
    customer_id: Optional[int] = Form(default=None),
    project_id: Optional[int] = Form(default=None),
    user: dict = Depends(require_perm("documents:write")),
):
    content = await file.read()
    ok_file, err_file = security.validate_file_upload(file.filename or "", content)
    if not ok_file:
        raise HTTPException(status_code=400, detail=err_file)
    ok_scan, err_scan = STORAGE_SVC.scanner.scan_bytes(content, file.filename or "upload")
    if not ok_scan:
        raise HTTPException(status_code=400, detail=err_scan)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 10 MB limit")
    safe_name = sanitize_filename(file.filename or "upload.bin")
    org_dir = UPLOAD_ROOT / f"org_{user['org_id']}"
    org_dir.mkdir(parents=True, exist_ok=True)
    disk_name = f"{secrets.token_hex(8)}_{safe_name}"
    dest = org_dir / disk_name
    dest.write_bytes(content)

    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO documents (org_id, folder, filename, stored_path, mime_type, size_bytes, customer_id, project_id, uploaded_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user["org_id"], sanitize_text(folder), safe_name, str(dest), file.content_type or "application/octet-stream", len(content), customer_id, project_id, user["email"], utc_now()),
        )
        write_audit(conn, user["org_id"], user["email"], "DOCUMENT_UPLOADED", f"{folder}/{safe_name}")
        conn.commit()
        doc_row = dict(conn.execute("SELECT id, folder, filename, mime_type, size_bytes, customer_id, project_id, uploaded_by, created_at FROM documents WHERE id = ?", (cur.lastrowid,)).fetchone())
        st_info = STORAGE_SVC.status()
        doc_row["storage_backend"] = st_info["backend"]
        doc_row["durable_across_deploys"] = st_info["durable_across_deploys"]
        return doc_row
    finally:
        conn.close()


@app.get("/api/documents")
def list_documents(folder: Optional[str] = None, q: Optional[str] = None, user: dict = Depends(require_perm("documents:read"))):
    conn = get_conn()
    try:
        sql = "SELECT id, folder, filename, mime_type, size_bytes, customer_id, project_id, uploaded_by, created_at FROM documents WHERE org_id = ?"
        params: list = [user["org_id"]]
        if folder:
            sql += " AND folder = ?"
            params.append(folder)
        if q:
            sql += " AND LOWER(filename) LIKE ?"
            params.append(f"%{q.lower()}%")
        sql += " ORDER BY id DESC"
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


@app.get("/api/documents/{doc_id}/download")
def download_document(doc_id: int, user: dict = Depends(require_perm("documents:read"))):
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM documents WHERE id = ? AND org_id = ?", (doc_id, user["org_id"])).fetchone()
        if not row or not Path(row["stored_path"]).exists():
            raise HTTPException(status_code=404, detail="Document not found")
        return FileResponse(row["stored_path"], filename=row["filename"], media_type=row["mime_type"])
    finally:
        conn.close()


# ── 13. Team Management, Notifications, Settings & Audit Logs ─────────────────
@app.get("/api/team")
def list_team(user: dict = Depends(require_perm("team:read"))):
    conn = get_conn()
    try:
        return [dict(r) for r in conn.execute("SELECT id, full_name, email, role, department, is_active, created_at FROM users WHERE org_id = ? ORDER BY id ASC", (user["org_id"],)).fetchall()]
    finally:
        conn.close()


@app.post("/api/team/invite", status_code=201)
def invite_team(payload: TeamInviteCreate, user: dict = Depends(require_perm("team:write"))):
    email = payload.email.strip().lower()
    conn = get_conn()
    try:
        if conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            raise HTTPException(status_code=409, detail="Email already registered")
        cur = conn.execute(
            "INSERT INTO users (org_id, full_name, email, password_hash, role, department, is_active, created_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
            (user["org_id"], sanitize_text(payload.full_name), email, hash_password(payload.password), payload.role, sanitize_text(payload.department), utc_now()),
        )
        write_audit(conn, user["org_id"], user["email"], "TEAM_INVITED", f"{email} ({payload.role})")
        conn.commit()
        return {"id": cur.lastrowid, "full_name": payload.full_name, "email": email, "role": payload.role, "department": payload.department}
    finally:
        conn.close()


@app.get("/api/notifications")
def list_notifications(user: dict = Depends(require_perm("notifications:read"))):
    conn = get_conn()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM notifications WHERE org_id = ? ORDER BY id DESC LIMIT 40", (user["org_id"],)).fetchall()]
    finally:
        conn.close()


@app.patch("/api/notifications/{notif_id}/read")
def mark_notification_read(notif_id: int, user: dict = Depends(require_perm("notifications:read"))):
    conn = get_conn()
    try:
        conn.execute("UPDATE notifications SET is_read = 1 WHERE id = ? AND org_id = ?", (notif_id, user["org_id"]))
        conn.commit()
        return {"id": notif_id, "is_read": True}
    finally:
        conn.close()


@app.patch("/api/settings")
def update_settings(payload: SettingsUpdate, user: dict = Depends(require_perm("settings:write"))):
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM organisations WHERE id = ?", (user["org_id"],)).fetchone()
        conn.execute(
            "UPDATE organisations SET name = ?, currency = ?, timezone = ?, theme = ? WHERE id = ?",
            (
                sanitize_text(payload.org_name) if payload.org_name else row["name"],
                payload.currency.upper() if payload.currency else row["currency"],
                sanitize_text(payload.timezone) if payload.timezone else row["timezone"],
                payload.theme if payload.theme in ("dark", "light") else row["theme"],
                user["org_id"],
            ),
        )
        write_audit(conn, user["org_id"], user["email"], "SETTINGS_UPDATED", "Updated organisation settings")
        conn.commit()
        return dict(conn.execute("SELECT id, name, slug, currency, timezone, theme, plan FROM organisations WHERE id = ?", (user["org_id"],)).fetchone())
    finally:
        conn.close()


@app.get("/api/audit-logs")
def get_audit_logs(user: dict = Depends(require_perm("audit:read"))):
    conn = get_conn()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM audit_logs WHERE org_id = ? ORDER BY id DESC LIMIT 100", (user["org_id"],)).fetchall()]
    finally:
        conn.close()


# ── 14. Customer Support Centre (Merged & Upgraded from v2) ──────────────────
class TicketCreateV4(BaseModel):
    customer_name: str = Field(..., min_length=2)
    category: str = "Technical"
    priority: str = Field(default="MEDIUM", pattern="^(LOW|MEDIUM|HIGH|URGENT)$")
    subject: str = Field(..., min_length=3)
    description: str = ""
    assignee_email: str = ""


class TicketUpdateV4(BaseModel):
    status: Optional[str] = Field(default=None, pattern="^(OPEN|IN_PROGRESS|RESOLVED|CLOSED)$")
    priority: Optional[str] = None
    assignee_email: Optional[str] = None


@app.post("/api/support/tickets", status_code=201)
def create_support_ticket(payload: TicketCreateV4, user: dict = Depends(require_perm("support:write"))):
    conn = get_conn()
    try:
        cnt = int(conn.execute("SELECT COUNT(*) AS cnt FROM support_tickets WHERE org_id = ?", (user["org_id"],)).fetchone()["cnt"]) + 1
        tno = f"TKT-{cnt:04d}"
        ai_sug = f"Suggested reply to {payload.customer_name}: Thank you for reporting '{payload.subject}'. Our team has logged ticket {tno} ({payload.priority} priority) and will share an update shortly."
        cur = conn.execute(
            "INSERT INTO support_tickets (org_id, ticket_number, customer_name, category, priority, status, subject, description, assignee_email, ai_suggestion, created_at) VALUES (?, ?, ?, ?, ?, 'OPEN', ?, ?, ?, ?, ?)",
            (user["org_id"], tno, sanitize_text(payload.customer_name), sanitize_text(payload.category), payload.priority, sanitize_text(payload.subject), sanitize_text(payload.description), sanitize_text(payload.assignee_email or user["email"]), ai_sug, utc_now()),
        )
        push_notification(conn, user["org_id"], "SUPPORT", f"New {payload.priority} ticket {tno}: {payload.subject}")
        write_audit(conn, user["org_id"], user["email"], "TICKET_CREATED", f"{tno}: {payload.subject}")
        conn.commit()
        return dict(conn.execute("SELECT * FROM support_tickets WHERE id = ?", (cur.lastrowid,)).fetchone())
    finally:
        conn.close()


@app.get("/api/support/tickets")
def list_support_tickets(limit: int = 50, offset: int = 0, user: dict = Depends(require_perm("support:read"))):
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM support_tickets WHERE org_id = ? ORDER BY id DESC LIMIT ? OFFSET ?", (user["org_id"], min(limit, 200), max(offset, 0))).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@app.patch("/api/support/tickets/{ticket_id}")
def update_support_ticket(ticket_id: int, payload: TicketUpdateV4, user: dict = Depends(require_perm("support:write"))):
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM support_tickets WHERE id = ? AND org_id = ?", (ticket_id, user["org_id"])).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Ticket not found")
        new_status = payload.status or row["status"]
        new_priority = payload.priority or row["priority"]
        new_assignee = sanitize_text(payload.assignee_email) if payload.assignee_email is not None else row["assignee_email"]
        conn.execute(
            "UPDATE support_tickets SET status = ?, priority = ?, assignee_email = ? WHERE id = ? AND org_id = ?",
            (new_status, new_priority, new_assignee, ticket_id, user["org_id"]),
        )
        changes = []
        if new_status != row["status"]:
            changes.append(f"Status: {row['status']} -> {new_status}")
        if new_priority != row["priority"]:
            changes.append(f"Priority: {row['priority']} -> {new_priority}")
        if new_assignee != row["assignee_email"]:
            changes.append(f"Assignee: {row['assignee_email'] or 'Unassigned'} -> {new_assignee or 'Unassigned'}")
        if changes:
            summary_txt = "; ".join(changes)
            conn.execute(
                "INSERT INTO ticket_replies (org_id, ticket_id, author_email, reply_type, body, created_at) VALUES (?, ?, ?, 'status_change', ?, ?)",
                (user["org_id"], ticket_id, user["email"], summary_txt, utc_now()),
            )
            push_notification(conn, user["org_id"], "SUPPORT", f"Ticket {row['ticket_number']} updated: {summary_txt}")
            write_audit(conn, user["org_id"], user["email"], "TICKET_UPDATED", f"{row['ticket_number']}: {summary_txt}")
        conn.commit()
        return dict(conn.execute("SELECT * FROM support_tickets WHERE id = ?", (ticket_id,)).fetchone())
    finally:
        conn.close()


# ── 15. Security Hardening: TOTP 2FA, Password Recovery & Login History ───────
class Verify2FARequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=8)


class PasswordResetReq(BaseModel):
    email: str = Field(..., pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class PasswordResetConfirm(BaseModel):
    reset_token: str = Field(..., min_length=16)
    new_password: str = Field(..., min_length=8, max_length=128)


@app.post("/api/auth/2fa/setup")
def setup_2fa(user: dict = Depends(get_current_user)):
    secret = generate_totp_secret()
    conn = get_conn()
    try:
        conn.execute("UPDATE users SET totp_secret = ?, totp_enabled = 0 WHERE id = ?", (secret, user["id"]))
        conn.commit()
        uri = f"otpauth://totp/PravyaSystemsOS:{user['email']}?secret={secret}&issuer=PravyaSystemsOS"
        return {"secret": secret, "otpauth_uri": uri, "status": "pending_verification"}
    finally:
        conn.close()


@app.post("/api/auth/2fa/verify")
def confirm_2fa(payload: Verify2FARequest, user: dict = Depends(get_current_user)):
    conn = get_conn()
    try:
        row = conn.execute("SELECT totp_secret FROM users WHERE id = ?", (user["id"],)).fetchone()
        if not row or not row["totp_secret"] or not verify_totp(row["totp_secret"], payload.code):
            raise HTTPException(status_code=400, detail="Invalid 2FA verification code")
        conn.execute("UPDATE users SET totp_enabled = 1 WHERE id = ?", (user["id"],))
        push_notification(conn, user["org_id"], "SECURITY", "Two-Factor Authentication (2FA) enabled on your account.")
        write_audit(conn, user["org_id"], user["email"], "2FA_ENABLED", "TOTP 2FA activated")
        conn.commit()
        return {"totp_enabled": True}
    finally:
        conn.close()


RESET_LIMITER = SlidingWindowRateLimiter(max_requests=5, window_seconds=300)
INVITE_LIMITER = SlidingWindowRateLimiter(max_requests=20, window_seconds=300)
AI_CHAT_LIMITER = SlidingWindowRateLimiter(max_requests=30, window_seconds=60)


@app.post("/api/auth/password-reset/request")
def request_password_reset(payload: PasswordResetReq, request: Request):
    import hashlib, time
    email = payload.email.strip().lower()
    is_prod = os.environ.get("NEXORA_ENV", "development").strip().lower() == "production"
    client_ip = request.client.host if request.client else "local"
    if not RESET_LIMITER.allow(f"pwreset:{client_ip}:{hashlib.sha256(email.encode()).hexdigest()[:16]}"):
        raise HTTPException(status_code=429, detail="Too many password reset requests. Please wait a few minutes and try again.")
    conn = get_conn()
    try:
        row = conn.execute("SELECT id, org_id FROM users WHERE email = ?", (email,)).fetchone()
        dev_token = None
        if row:
            raw_tok = secrets.token_urlsafe(32)
            tok_hash = hashlib.sha256(raw_tok.encode()).hexdigest()
            conn.execute("DELETE FROM password_reset_tokens WHERE user_id = ?", (row["id"],))
            conn.execute(
                "INSERT INTO password_reset_tokens (token_hash, user_id, exp) VALUES (?, ?, ?)",
                (tok_hash, row["id"], int(time.time()) + 900),
            )
            if email_service.is_email_configured():
                try:
                    sent = email_service.send_password_reset_email(email, raw_tok, expires_minutes=15)
                    conn.execute(
                        "INSERT INTO email_delivery_logs (org_id, email_type, recipient_hash, provider, provider_message_id, status, created_at) VALUES (?, 'password_reset', ?, 'resend', ?, 'sent', ?)",
                        (row["org_id"], auth_providers.hash_identifier(email, "email"), sent["message_id"], utc_now()),
                    )
                    write_audit(conn, row["org_id"], email, "PASSWORD_RESET_REQUESTED", "15-min reset link sent via Resend")
                    conn.commit()
                except Exception:
                    conn.rollback()
                    # Never leak whether email exists; fail safely without leaving orphan token
            else:
                write_audit(conn, row["org_id"], email, "PASSWORD_RESET_REQUESTED", "15-min reset token issued (email provider not configured)")
                conn.commit()
                if not is_prod and os.environ.get("PRAVYA_DEV_EXPOSE_RESET") == "1":
                    dev_token = raw_tok
        res: dict[str, Any] = {
            "status": "If that account exists, a password recovery link has been issued.",
            "email_delivery_configured": email_service.is_email_configured(),
        }
        if dev_token:
            res["dev_reset_token"] = dev_token
        return res
    finally:
        conn.close()


@app.post("/api/auth/password-reset/confirm")
def confirm_password_reset(payload: PasswordResetConfirm, request: Request):
    import hashlib, time
    tok_hash = hashlib.sha256(payload.reset_token.strip().encode()).hexdigest()
    conn = get_conn()
    try:
        row = conn.execute("SELECT user_id, exp FROM password_reset_tokens WHERE token_hash = ?", (tok_hash,)).fetchone()
        if not row or int(row["exp"]) < int(time.time()):
            raise HTTPException(status_code=400, detail="Invalid or expired reset token")
        u_row = conn.execute("SELECT id, org_id, email FROM users WHERE id = ?", (row["user_id"],)).fetchone()
        conn.execute(
            "UPDATE users SET password_hash = ?, session_version = COALESCE(session_version, 1) + 1 WHERE id = ?",
            (hash_password(payload.new_password), row["user_id"]),
        )
        conn.execute("DELETE FROM password_reset_tokens WHERE user_id = ?", (row["user_id"],))
        if u_row:
            write_audit(conn, u_row["org_id"], u_row["email"], "PASSWORD_RESET_COMPLETED", "Password updated and prior sessions invalidated")
        conn.commit()
        resp = JSONResponse(content={"status": "password_updated", "sessions_revoked": True})
        _clear_session_cookie(resp, request)
        return resp
    finally:
        conn.close()


@app.get("/api/security/login-history")
def get_login_history(user: dict = Depends(require_perm("audit:read"))):
    conn = get_conn()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM login_history WHERE org_id = ? ORDER BY id DESC LIMIT 50", (user["org_id"],)).fetchall()]
    finally:
        conn.close()


@app.post("/api/workflows/{wf_id}/retry")
def retry_workflow(wf_id: int, user: dict = Depends(require_perm("automation:write"))):
    return trigger_workflow(wf_id, user)


# =====================================================================
# NEXORA OS v5.0 ENTERPRISE ENDPOINTS
# =====================================================================

class BrandUpdateReq(BaseModel):
    brand_name: str = Field(min_length=2, max_length=60)
    tagline: str = Field(default="Unified Business Operating System", max_length=120)
    primary_accent: str = Field(default="#7c5cff", max_length=20)
    support_email: str = Field(default="support@nexora-os.local", max_length=120)
    default_language: str = Field(default="en", pattern="^(en|hi)$")


class AgentChatReq(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    confirm_action: bool = Field(default=False)
    require_confirmation: bool = Field(default=False)


class RecoveryVerifyReq(BaseModel):
    recovery_code: str = Field(min_length=6, max_length=20)


class EmailVerifyConfirmReq(BaseModel):
    token: str = Field(min_length=8, max_length=128)


class CheckoutReq(BaseModel):
    plan_id: str = Field(default="growth")
    provider: str = Field(default="razorpay", pattern="^(razorpay|stripe)$")


def _load_default_brand() -> dict[str, Any]:
    if BRAND_CONFIG_PATH.exists():
        return json.loads(BRAND_CONFIG_PATH.read_text(encoding="utf-8"))
    return {"brand_name": "NEXORA OS", "tagline": "Unified Business Operating System", "version": "6.0.0"}


@app.get("/api/v5/status")
def v5_system_status():
    return {
        "status": "ok",
        "version": "6.0.0",
        "brand": _load_default_brand()["brand_name"],
        "db_engine": database.get_db_engine(),
        "migrations_applied": database.get_applied_migrations(),
        "storage": STORAGE_SVC.status(),
        "ai_provider": ai_agents.get_ai_provider_status(),
        "live_payments_enabled": payments.is_live_payments_enabled(),
    }


@app.get("/api/brand")
def get_brand_config(user: dict[str, Any] = Depends(get_current_user)):
    cfg = _load_default_brand()
    conn = database.get_conn()
    try:
        row = conn.execute("SELECT * FROM brand_overrides WHERE org_id = ?", (user["org_id"],)).fetchone()
        if row:
            cfg["brand_name"] = row["brand_name"]
            cfg["tagline"] = row["tagline"]
            cfg["theme"]["primary_accent"] = row["primary_accent"]
            cfg["support_email"] = row["support_email"]
            cfg["default_language"] = row["default_language"]
    finally:
        conn.close()
    return cfg


@app.patch("/api/brand")
def update_brand_config(payload: BrandUpdateReq, user: dict[str, Any] = Depends(get_current_user)):
    if not security.has_permission(user["role"], "settings:write"):
        raise HTTPException(status_code=403, detail="Only owners/admins can update workspace branding.")
    conn = database.get_conn()
    try:
        now = database.utc_now()
        exists = conn.execute("SELECT org_id FROM brand_overrides WHERE org_id = ?", (user["org_id"],)).fetchone()
        if exists:
            conn.execute(
                "UPDATE brand_overrides SET brand_name=?, tagline=?, primary_accent=?, support_email=?, default_language=?, updated_at=? WHERE org_id=?",
                (
                    security.sanitize_text(payload.brand_name),
                    security.sanitize_text(payload.tagline),
                    security.sanitize_text(payload.primary_accent),
                    security.sanitize_text(payload.support_email),
                    payload.default_language,
                    now,
                    user["org_id"],
                ),
            )
        else:
            conn.execute(
                "INSERT INTO brand_overrides (org_id, brand_name, tagline, primary_accent, support_email, default_language, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    user["org_id"],
                    security.sanitize_text(payload.brand_name),
                    security.sanitize_text(payload.tagline),
                    security.sanitize_text(payload.primary_accent),
                    security.sanitize_text(payload.support_email),
                    payload.default_language,
                    now,
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return {"status": "updated", "brand_name": security.sanitize_text(payload.brand_name), "default_language": payload.default_language}


@app.get("/api/ai/agents")
def list_ai_agents(user: dict[str, Any] = Depends(get_current_user)):
    agents = []
    for a in ai_agents.AGENTS_CATALOG.values():
        allowed = security.has_permission(user["role"], a["required_permission"])
        agents.append({**a, "accessible_for_user": allowed})
    return {"agents": agents, "provider": ai_agents.get_ai_provider_status()}


@app.post("/api/ai/agents/{agent_id}/chat")
def chat_with_agent(agent_id: str, payload: AgentChatReq, user: dict[str, Any] = Depends(get_current_user)):
    if agent_id not in ai_agents.AGENTS_CATALOG:
        raise HTTPException(status_code=404, detail="Unknown AI agent.")
    if not AI_CHAT_LIMITER.allow(f"aichat:{user['org_id']}:{user['id']}"):
        raise HTTPException(status_code=429, detail="Too many AI requests. Please wait a minute before trying again.")
    spec = ai_agents.AGENTS_CATALOG[agent_id]
    if not security.has_permission(user["role"], spec["required_permission"]):
        raise HTTPException(status_code=403, detail=f"Your role '{user['role']}' does not have permission for {spec['name']}.")
    can_write = security.has_permission(user["role"], spec["write_permission"])
    clean_msg = security.sanitize_text(payload.message)
    conn = database.get_conn()
    try:
        now = database.utc_now()
        conn.execute(
            "INSERT INTO ai_conversations (org_id, user_id, agent_id, role, message, metadata_json, created_at) VALUES (?, ?, ?, 'user', ?, '{}', ?)",
            (user["org_id"], user["id"], agent_id, clean_msg, now),
        )
        result = ai_agents.run_agent(
            conn, user["org_id"], user, agent_id, clean_msg, can_write, database.utc_now,
            confirm_action=payload.confirm_action,
            require_confirmation=payload.require_confirmation,
        )
        conn.execute(
            "INSERT INTO ai_conversations (org_id, user_id, agent_id, role, message, metadata_json, created_at) VALUES (?, ?, ?, 'assistant', ?, ?, ?)",
            (user["org_id"], user["id"], agent_id, result["reply"], json.dumps({"actions": result["actions_taken"]}), database.utc_now()),
        )
        conn.commit()
    finally:
        conn.close()
    return result


@app.get("/api/ai/history")
def get_ai_history(agent_id: str | None = None, limit: int = 30, user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        if agent_id:
            rows = conn.execute(
                "SELECT id, agent_id, role, message, created_at FROM ai_conversations WHERE org_id = ? AND user_id = ? AND agent_id = ? ORDER BY id DESC LIMIT ?",
                (user["org_id"], user["id"], agent_id, min(limit, 100)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, agent_id, role, message, created_at FROM ai_conversations WHERE org_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?",
                (user["org_id"], user["id"], min(limit, 100)),
            ).fetchall()
        return {"messages": [dict(r) for r in reversed(rows)]}
    finally:
        conn.close()


@app.post("/api/auth/2fa/recovery-codes")
def generate_2fa_recovery_codes(user: dict[str, Any] = Depends(get_current_user)):
    codes = security.generate_recovery_codes(8)
    conn = database.get_conn()
    try:
        conn.execute("DELETE FROM twofa_recovery_codes WHERE user_id = ?", (user["id"],))
        now = database.utc_now()
        for c in codes:
            conn.execute(
                "INSERT INTO twofa_recovery_codes (user_id, code_hash, used, created_at) VALUES (?, ?, 0, ?)",
                (user["id"], security.hash_token(c), now),
            )
        conn.commit()
    finally:
        conn.close()
    return {"recovery_codes": codes, "note": "Store these one-time recovery codes safely. They will not be shown again."}


@app.post("/api/auth/2fa/verify-recovery")
def verify_2fa_recovery_code(payload: RecoveryVerifyReq, user: dict[str, Any] = Depends(get_current_user)):
    h = security.hash_token(payload.recovery_code.upper())
    conn = database.get_conn()
    try:
        row = conn.execute(
            "SELECT id FROM twofa_recovery_codes WHERE user_id = ? AND code_hash = ? AND used = 0",
            (user["id"], h),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=400, detail="Invalid or already used recovery code.")
        conn.execute("UPDATE twofa_recovery_codes SET used = 1, used_at = ? WHERE id = ?", (database.utc_now(), row["id"]))
        conn.commit()
    finally:
        conn.close()
    return {"verified": True, "message": "Recovery code accepted and marked as used."}


@app.post("/api/auth/verify-email/request")
def request_email_verification(user: dict[str, Any] = Depends(get_current_user)):
    token = secrets.token_urlsafe(24)
    exp = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=24)).isoformat()
    conn = database.get_conn()
    try:
        conn.execute(
            "INSERT INTO email_verifications (user_id, token_hash, expires_at, verified, created_at) VALUES (?, ?, ?, 0, ?)",
            (user["id"], security.hash_token(token), exp, database.utc_now()),
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "status": "verification_token_created",
        "email": user["email"],
        "dev_token_preview": token if os.environ.get("NEXORA_ENV", "dev") != "production" else None,
        "note": "Configure SMTP env vars to deliver verification emails automatically.",
    }


@app.post("/api/auth/verify-email/confirm")
def confirm_email_verification(payload: EmailVerifyConfirmReq, user: dict[str, Any] = Depends(get_current_user)):
    h = security.hash_token(payload.token)
    conn = database.get_conn()
    try:
        row = conn.execute(
            "SELECT id FROM email_verifications WHERE user_id = ? AND token_hash = ? AND verified = 0",
            (user["id"], h),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=400, detail="Invalid or expired verification token.")
        conn.execute("UPDATE email_verifications SET verified = 1 WHERE id = ?", (row["id"],))
        conn.execute("UPDATE users SET email_verified = 1 WHERE id = ?", (user["id"],))
        conn.commit()
    finally:
        conn.close()
    return {"email_verified": True}


@app.get("/api/payments/config")
def get_payments_config(user: dict[str, Any] = Depends(get_current_user)):
    return payments.get_payment_config()


@app.post("/api/payments/create-checkout")
def create_payment_checkout(payload: CheckoutReq, user: dict[str, Any] = Depends(get_current_user)):
    if not payments.is_live_payments_enabled():
        return {
            "status": "disabled_pending_approval",
            "provider": payload.provider,
            "plan_id": payload.plan_id,
            "message": "Live payment processing is disabled pending founder approval and gateway credentials.",
        }
    return {"status": "ready", "provider": payload.provider, "plan_id": payload.plan_id}


@app.get("/api/support/analytics")
def get_support_analytics(user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        rows = conn.execute("SELECT priority, status FROM support_tickets WHERE org_id = ?", (user["org_id"],)).fetchall()
        total = len(rows)
        resolved = sum(1 for r in rows if str(r["status"]).lower() == "resolved")
        open_cnt = total - resolved
        by_priority = {"high": 0, "medium": 0, "low": 0}
        for r in rows:
            p = str(r["priority"]).lower() if str(r["priority"]).lower() in by_priority else "medium"
            by_priority[p] += 1
        return {
            "total_tickets": total,
            "open_tickets": open_cnt,
            "resolved_tickets": resolved,
            "resolution_rate_pct": round((resolved / total) * 100, 1) if total else 0.0,
            "by_priority": by_priority,
        }
    finally:
        conn.close()


@app.get("/api/storage/status")
def get_storage_status(user: dict[str, Any] = Depends(get_current_user)):
    return STORAGE_SVC.status()


@app.get("/api/realtime/events")
def get_realtime_events_snapshot(user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        notifs = conn.execute(
            "SELECT id, category, message, is_read, created_at FROM notifications WHERE org_id = ? ORDER BY id DESC LIMIT 10",
            (user["org_id"],),
        ).fetchall()
        return {"transport": "websocket_with_polling_fallback", "events": [dict(r) for r in notifs]}
    finally:
        conn.close()


@app.websocket("/ws/events")
async def websocket_events(ws: WebSocket, token: str = ""):
    payload = security.decode_access_token(token) if token else None
    if not payload:
        await ws.close(code=4401)
        return
    org_id = int(payload["oid"])
    await REALTIME_HUB.connect(org_id, ws)
    try:
        await ws.send_json({"type": "connected", "org_id": org_id, "message": "NEXORA OS real-time channel active."})
        while True:
            msg = await ws.receive_text()
            if msg == "ping":
                await ws.send_json({"type": "pong", "ts": database.utc_now()})
    except WebSocketDisconnect:
        REALTIME_HUB.disconnect(org_id, ws)


@app.get("/manifest.json", include_in_schema=False)
def serve_pwa_manifest():
    p = Path(__file__).resolve().parent.parent / "frontend" / "manifest.json"
    if p.exists():
        return JSONResponse(content=json.loads(p.read_text(encoding="utf-8")))
    return JSONResponse(content={"name": "NEXORA OS", "short_name": "NEXORA", "start_url": "/", "display": "standalone"})


@app.get("/sw.js", include_in_schema=False)
def serve_service_worker():
    p = Path(__file__).resolve().parent.parent / "frontend" / "sw.js"
    code = p.read_text(encoding="utf-8") if p.exists() else "self.addEventListener('install',()=>self.skipWaiting());"
    return Response(content=code, media_type="application/javascript")


@app.get("/favicon.svg", include_in_schema=False)
def serve_favicon():
    p = Path(__file__).resolve().parent.parent / "frontend" / "favicon.svg"
    svg = p.read_text(encoding="utf-8") if p.exists() else "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'><rect width='64' height='64' rx='16' fill='#7c5cff'/></svg>"
    return Response(content=svg, media_type="image/svg+xml")


# =====================================================================
# NEXORA OS v6.0 COMMERCIAL SAAS ENDPOINTS & SERVER-ENFORCED ROUTING
# =====================================================================

class RegisterV6Req(BaseModel):
    full_name: str = Field(min_length=2, max_length=100)
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)
    company_name: str = Field(min_length=2, max_length=120)
    industry: str = Field(default="Technology", max_length=80)
    terms_accepted: bool = Field(default=True)


class LoginV6Req(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=1, max_length=128)
    remember_me: bool = Field(default=False)


class Login2FAVerifyReq(BaseModel):
    challenge_token: str = Field(min_length=10)
    code: str = Field(min_length=6, max_length=20)
    use_recovery: bool = Field(default=False)


class CreateOrgReq(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    industry: str = Field(default="Technology", max_length=80)


class OnboardingUpdateReq(BaseModel):
    current_step: int = Field(ge=1, le=9)
    completed: bool = False
    industry: str = ""
    selected_modules: list[str] = Field(default_factory=lambda: ["crm", "leads", "projects", "finance", "ai", "support"])


class DashboardLayoutReq(BaseModel):
    widgets: list[str] = Field(min_length=1, max_length=20)


class KBArticleReq(BaseModel):
    title: str = Field(min_length=2, max_length=160)
    category: str = Field(default="General", max_length=60)
    content: str = Field(min_length=4, max_length=10000)


class ContentCalendarReq(BaseModel):
    title: str = Field(min_length=2, max_length=160)
    channel: str = Field(default="LinkedIn", max_length=50)
    publish_date: str = Field(default="", max_length=32)
    status: str = Field(default="planned", pattern="^(planned|draft|scheduled|published)$")
    notes: str = Field(default="", max_length=1000)


class SEOTaskReq(BaseModel):
    keyword: str = Field(min_length=2, max_length=120)
    target_page: str = Field(default="/", max_length=120)
    priority: str = Field(default="MEDIUM", pattern="^(LOW|MEDIUM|HIGH)$")
    status: str = Field(default="todo", pattern="^(todo|in_progress|done)$")


class MessageReq(BaseModel):
    channel: str = Field(default="general", max_length=50)
    body: str = Field(min_length=1, max_length=2000)


class NotifPrefReq(BaseModel):
    email_alerts: bool = False
    lead_alerts: bool = True
    support_alerts: bool = True
    invoice_reminders: bool = True
    workflow_alerts: bool = True
    security_alerts: bool = True


class TemplateReq(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    category: str = Field(default="Proposal", max_length=60)
    body: str = Field(min_length=4, max_length=10000)


class PublicContactReq(BaseModel):
    full_name: str = Field(min_length=2, max_length=100)
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    company: str = Field(default="", max_length=120)
    message: str = Field(min_length=5, max_length=3000)


def _serve_frontend_html() -> Response:
    p = Path(__file__).resolve().parent.parent / "frontend" / "index.html"
    if p.exists():
        return Response(content=p.read_text(encoding="utf-8"), media_type="text/html")
    return Response(content="<h1>NEXORA OS v6.0</h1>", media_type="text/html")


# Public marketing & auth routes (safe, no private data)
for _pub_route in [
    "/about", "/products", "/ai-solutions", "/solutions", "/features",
    "/pricing", "/industries", "/contact", "/help", "/privacy", "/terms",
    "/login", "/register", "/forgot-password", "/reset-password", "/verify-email", "/2fa", "/accept-invite"
]:
    app.add_api_route(_pub_route, _serve_frontend_html, methods=["GET"], include_in_schema=False)


@app.get("/app", include_in_schema=False)
@app.get("/app/{subpath:path}", include_in_schema=False)
def serve_private_app_shell(request: Request, subpath: str = ""):
    """Backend-enforced authentication gate for /app routes.
    Direct GET requests without a valid, active, non-revoked session redirect to /login.
    Protected /api/* endpoints continue returning 401 JSON.
    """
    has_cookie = bool(request.cookies.get("nexora_session"))
    token = request.cookies.get("nexora_session", "").strip()
    auth_hdr = request.headers.get("authorization", "")
    if not token and auth_hdr.lower().startswith("bearer "):
        token = auth_hdr.split(" ", 1)[1].strip()
    payload = security.decode_access_token(token) if token else None
    if not payload:
        resp = RedirectResponse(url="/login", status_code=302)
        if has_cookie:
            _clear_session_cookie(resp, request)
        return resp
    conn = database.get_conn()
    try:
        rev = conn.execute("SELECT jti FROM revoked_tokens WHERE jti = ?", (payload.get("jti", ""),)).fetchone()
        if rev:
            resp = RedirectResponse(url="/login", status_code=302)
            if has_cookie:
                _clear_session_cookie(resp, request)
            return resp
        active_user = conn.execute(
            "SELECT id FROM users WHERE id = ? AND org_id = ? AND is_active = 1",
            (int(payload["sub"]), int(payload["oid"])),
        ).fetchone()
        if not active_user:
            resp = RedirectResponse(url="/login", status_code=302)
            if has_cookie:
                _clear_session_cookie(resp, request)
            return resp
    finally:
        conn.close()
    return _serve_frontend_html()


@app.get("/api/v6/status")
def v6_system_status():
    return {
        "status": "ok",
        "version": "6.0.0",
        "brand": _load_default_brand()["brand_name"],
        "db_engine": database.get_db_engine(),
        "migrations_applied": database.get_applied_migrations(),
        "google_oauth_configured": bool(os.environ.get("GOOGLE_CLIENT_ID") and os.environ.get("GOOGLE_CLIENT_SECRET")),
        "live_payments_enabled": payments.is_live_payments_enabled(),
        "storage": STORAGE_SVC.status(),
        "ai_provider": ai_agents.get_ai_provider_status(),
    }


@app.post("/api/v6/auth/register", status_code=201)
def register_v6(payload: RegisterV6Req, request: Request):
    if not payload.terms_accepted:
        raise HTTPException(status_code=400, detail="You must accept the Terms and Conditions to register.")
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Password and Confirm Password do not match.")
    email = payload.email.strip().lower()
    conn = database.get_conn()
    try:
        if conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
            raise HTTPException(status_code=409, detail="An account with this email already exists.")
        now = database.utc_now()
        slug = re.sub(r"[^a-z0-9]+", "-", payload.company_name.lower()).strip("-")[:40] + "-" + secrets.token_hex(2)
        org_cur = conn.execute(
            "INSERT INTO organisations (name, slug, currency, timezone, theme, plan, status, industry, created_at) VALUES (?, ?, 'INR', 'Asia/Kolkata', 'dark', 'starter', 'active', ?, ?)",
            (security.sanitize_text(payload.company_name), slug, security.sanitize_text(payload.industry), now),
        )
        org_id = org_cur.lastrowid
        pw_hash = security.hash_password(payload.password)
        u_cur = conn.execute(
            "INSERT INTO users (org_id, full_name, email, password_hash, role, department, is_active, totp_enabled, email_verified, created_at) VALUES (?, ?, ?, ?, 'owner', 'Executive', 1, 0, 0, ?)",
            (org_id, security.sanitize_text(payload.full_name), email, pw_hash, now),
        )
        user_id = u_cur.lastrowid
        conn.execute(
            "INSERT INTO org_memberships (user_id, org_id, role, created_at) VALUES (?, ?, 'owner', ?)",
            (user_id, org_id, now),
        )
        conn.execute(
            "INSERT INTO onboarding_state (org_id, current_step, completed, industry, updated_at) VALUES (?, 1, 0, ?, ?)",
            (org_id, security.sanitize_text(payload.industry), now),
        )
        conn.commit()
    except HTTPException:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        raise HTTPException(
            status_code=500,
            detail="Unable to complete registration right now due to a server error. Please try again in a moment.",
        )
    finally:
        conn.close()
    token, jti, exp = security.create_access_token(user_id, org_id, email, "owner")
    resp = JSONResponse(
        status_code=201,
        content={
            "access_token": token,
            "token_type": "bearer",
            "user": {"id": user_id, "org_id": org_id, "org_name": payload.company_name, "org_slug": slug, "full_name": payload.full_name, "email": email, "role": "owner", "industry": payload.industry},
            "onboarding_required": True,
        },
    )
    _set_session_cookie(resp, token, request, max_age=7200)
    return resp


@app.post("/api/v6/auth/login")
def login_v6(payload: LoginV6Req, request: Request):
    email = payload.email.strip().lower()
    conn = database.get_conn()
    try:
        user = conn.execute("SELECT * FROM users WHERE email = ? AND is_active = 1", (email,)).fetchone()
        if not user or not security.verify_password(payload.password, user["password_hash"]):
            raise HTTPException(status_code=401, detail="Invalid email or password.")
        org = conn.execute("SELECT name, slug, industry FROM organisations WHERE id = ?", (user["org_id"],)).fetchone()
        conn.execute(
            "INSERT INTO login_history (org_id, user_email, ip_address, status, created_at) VALUES (?, ?, ?, 'SUCCESS', ?)",
            (user["org_id"], email, request.client.host if request.client else "unknown", database.utc_now()),
        )
        conn.commit()
        if user["totp_enabled"]:
            ch_token, _, _ = security.create_access_token(user["id"], user["org_id"], email, "2fa_pending")
            return {"requires_2fa": True, "challenge_token": ch_token, "message": "Enter your 6-digit authenticator code or a one-time recovery code."}
        max_age = 86400 * 14 if payload.remember_me else 7200
        token, _, _ = security.create_access_token(user["id"], user["org_id"], email, user["role"], ttl_seconds=max_age, session_version=int(user["session_version"] if "session_version" in user.keys() and user["session_version"] is not None else 1))
        resp = JSONResponse(content={
            "requires_2fa": False,
            "access_token": token,
            "token_type": "bearer",
            "user": {"id": user["id"], "org_id": user["org_id"], "org_name": org["name"] if org else "", "full_name": user["full_name"], "email": email, "role": user["role"], "email_verified": bool(user["email_verified"])},
        })
        _set_session_cookie(resp, token, request, max_age=max_age)
        return resp
    finally:
        conn.close()


@app.post("/api/v6/auth/login/2fa")
def login_v6_2fa(payload: Login2FAVerifyReq, request: Request):
    ch = security.decode_access_token(payload.challenge_token)
    if not ch or ch.get("role") != "2fa_pending":
        raise HTTPException(status_code=401, detail="Invalid or expired 2FA challenge.")
    uid = int(ch["sub"])
    conn = database.get_conn()
    try:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        if not user:
            raise HTTPException(status_code=404, detail="User not found.")
        if payload.use_recovery:
            h = security.hash_token(payload.code.upper())
            row = conn.execute("SELECT id FROM twofa_recovery_codes WHERE user_id = ? AND code_hash = ? AND used = 0", (uid, h)).fetchone()
            if not row:
                raise HTTPException(status_code=400, detail="Invalid or already used recovery code.")
            conn.execute("UPDATE twofa_recovery_codes SET used = 1, used_at = ? WHERE id = ?", (database.utc_now(), row["id"]))
            conn.commit()
        else:
            if not user["totp_secret"] or not security.verify_totp(user["totp_secret"], payload.code):
                raise HTTPException(status_code=400, detail="Invalid 6-digit TOTP code.")
        token, _, _ = security.create_access_token(user["id"], user["org_id"], user["email"], user["role"], session_version=int(user["session_version"] if "session_version" in user.keys() and user["session_version"] is not None else 1))
        resp = JSONResponse(content={"access_token": token, "token_type": "bearer", "verified_2fa": True})
        _set_session_cookie(resp, token, request, max_age=7200)
        return resp
    finally:
        conn.close()


@app.get("/api/orgs/mine")
def list_my_orgs(user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        rows = conn.execute(
            """SELECT o.id, o.name, o.slug, o.plan, o.industry, m.role
               FROM org_memberships m JOIN organisations o ON o.id = m.org_id
               WHERE m.user_id = ? ORDER BY o.id""",
            (user["id"],),
        ).fetchall()
        if not rows:
            org = conn.execute("SELECT id, name, slug, plan, industry FROM organisations WHERE id = ?", (user["org_id"],)).fetchone()
            return {"active_org_id": user["org_id"], "organisations": [{**dict(org), "role": user["role"]}] if org else []}
        return {"active_org_id": user["org_id"], "organisations": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.post("/api/orgs/create", status_code=201)
def create_additional_org(payload: CreateOrgReq, user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        now = database.utc_now()
        slug = re.sub(r"[^a-z0-9]+", "-", payload.name.lower()).strip("-")[:40] + "-" + secrets.token_hex(2)
        cur = conn.execute(
            "INSERT INTO organisations (name, slug, currency, timezone, theme, plan, status, industry, created_at) VALUES (?, ?, 'INR', 'Asia/Kolkata', 'dark', 'starter', 'active', ?, ?)",
            (security.sanitize_text(payload.name), slug, security.sanitize_text(payload.industry), now),
        )
        new_oid = cur.lastrowid
        conn.execute("INSERT INTO org_memberships (user_id, org_id, role, created_at) VALUES (?, ?, 'owner', ?)", (user["id"], new_oid, now))
        conn.execute("INSERT INTO onboarding_state (org_id, current_step, completed, industry, updated_at) VALUES (?, 1, 0, ?, ?)", (new_oid, security.sanitize_text(payload.industry), now))
        conn.commit()
        return {"id": new_oid, "name": payload.name, "slug": slug, "role": "owner"}
    finally:
        conn.close()


@app.post("/api/orgs/switch/{org_id}")
def switch_active_org(org_id: int, request: Request, user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        mem = conn.execute("SELECT role FROM org_memberships WHERE user_id = ? AND org_id = ?", (user["id"], org_id)).fetchone()
        if not mem:
            raise HTTPException(status_code=403, detail="You do not belong to the requested organisation.")
        conn.execute("UPDATE users SET org_id = ?, role = ? WHERE id = ?", (org_id, mem["role"], user["id"]))
        conn.commit()
    finally:
        conn.close()
    token, _, _ = security.create_access_token(user["id"], org_id, user["email"], mem["role"], session_version=int(user.get("session_version") or 1))
    resp = JSONResponse(content={"status": "switched", "active_org_id": org_id, "role": mem["role"], "access_token": token})
    _set_session_cookie(resp, token, request, max_age=7200)
    return resp


@app.get("/api/onboarding")
def get_onboarding(user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        row = conn.execute("SELECT * FROM onboarding_state WHERE org_id = ?", (user["org_id"],)).fetchone()
        if not row:
            return {"current_step": 1, "completed": False, "industry": "", "selected_modules": ["crm", "leads", "projects", "finance", "ai", "support"]}
        return {"current_step": row["current_step"], "completed": bool(row["completed"]), "industry": row["industry"], "selected_modules": json.loads(row["selected_modules_json"] or "[]")}
    finally:
        conn.close()


@app.patch("/api/onboarding")
def update_onboarding(payload: OnboardingUpdateReq, user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        now = database.utc_now()
        exists = conn.execute("SELECT org_id FROM onboarding_state WHERE org_id = ?", (user["org_id"],)).fetchone()
        if exists:
            conn.execute(
                "UPDATE onboarding_state SET current_step=?, completed=?, industry=?, selected_modules_json=?, updated_at=? WHERE org_id=?",
                (payload.current_step, int(payload.completed), security.sanitize_text(payload.industry), json.dumps(payload.selected_modules), now, user["org_id"]),
            )
        else:
            conn.execute(
                "INSERT INTO onboarding_state (org_id, current_step, completed, industry, selected_modules_json, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (user["org_id"], payload.current_step, int(payload.completed), security.sanitize_text(payload.industry), json.dumps(payload.selected_modules), now),
            )
        conn.commit()
        return {"status": "saved", "current_step": payload.current_step, "completed": payload.completed}
    finally:
        conn.close()


@app.get("/api/dashboard/layout")
def get_dashboard_layout(user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        row = conn.execute("SELECT widgets_json FROM dashboard_layouts WHERE user_id = ?", (user["id"],)).fetchone()
        default_w = ["kpi_overview", "revenue_chart", "pipeline_funnel", "recent_activity", "upcoming_tasks", "support_health"]
        return {"widgets": json.loads(row["widgets_json"]) if row else default_w}
    finally:
        conn.close()


@app.patch("/api/dashboard/layout")
def save_dashboard_layout(payload: DashboardLayoutReq, user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        now = database.utc_now()
        exists = conn.execute("SELECT user_id FROM dashboard_layouts WHERE user_id = ?", (user["id"],)).fetchone()
        if exists:
            conn.execute("UPDATE dashboard_layouts SET widgets_json=?, updated_at=? WHERE user_id=?", (json.dumps(payload.widgets), now, user["id"]))
        else:
            conn.execute("INSERT INTO dashboard_layouts (user_id, widgets_json, updated_at) VALUES (?, ?, ?)", (user["id"], json.dumps(payload.widgets), now))
        conn.commit()
        return {"status": "saved", "widgets": payload.widgets}
    finally:
        conn.close()


@app.get("/api/knowledge-base")
def list_kb_articles(user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        rows = conn.execute("SELECT * FROM knowledge_base_articles WHERE org_id = ? ORDER BY id DESC", (user["org_id"],)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@app.post("/api/knowledge-base", status_code=201)
def create_kb_article(payload: KBArticleReq, user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO knowledge_base_articles (org_id, title, category, content, author_email, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user["org_id"], security.sanitize_text(payload.title), security.sanitize_text(payload.category), security.sanitize_text(payload.content), user["email"], database.utc_now()),
        )
        conn.commit()
        return {"id": cur.lastrowid, "title": payload.title, "category": payload.category}
    finally:
        conn.close()


@app.get("/api/marketing/content-calendar")
def list_content_calendar(user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        rows = conn.execute("SELECT * FROM content_calendar WHERE org_id = ? ORDER BY id DESC", (user["org_id"],)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@app.post("/api/marketing/content-calendar", status_code=201)
def create_content_item(payload: ContentCalendarReq, user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO content_calendar (org_id, title, channel, publish_date, status, notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user["org_id"], security.sanitize_text(payload.title), security.sanitize_text(payload.channel), security.sanitize_text(payload.publish_date), payload.status, security.sanitize_text(payload.notes), database.utc_now()),
        )
        conn.commit()
        return {"id": cur.lastrowid, "title": payload.title, "channel": payload.channel}
    finally:
        conn.close()


@app.get("/api/marketing/seo")
def list_seo_tasks(user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        rows = conn.execute("SELECT * FROM seo_tasks WHERE org_id = ? ORDER BY id DESC", (user["org_id"],)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@app.post("/api/marketing/seo", status_code=201)
def create_seo_task(payload: SEOTaskReq, user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO seo_tasks (org_id, keyword, target_page, priority, status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user["org_id"], security.sanitize_text(payload.keyword), security.sanitize_text(payload.target_page), payload.priority, payload.status, database.utc_now()),
        )
        conn.commit()
        return {"id": cur.lastrowid, "keyword": payload.keyword}
    finally:
        conn.close()


@app.get("/api/messages")
def list_messages(channel: str = "general", user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        rows = conn.execute("SELECT * FROM internal_messages WHERE org_id = ? AND channel = ? ORDER BY id DESC LIMIT 50", (user["org_id"], channel)).fetchall()
        return [dict(r) for r in reversed(rows)]
    finally:
        conn.close()


@app.post("/api/messages", status_code=201)
def post_message(payload: MessageReq, user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO internal_messages (org_id, sender_email, channel, body, created_at) VALUES (?, ?, ?, ?, ?)",
            (user["org_id"], user["email"], security.sanitize_text(payload.channel), security.sanitize_text(payload.body), database.utc_now()),
        )
        conn.commit()
        return {"id": cur.lastrowid, "channel": payload.channel, "body": payload.body}
    finally:
        conn.close()


@app.get("/api/notifications/preferences")
def get_notif_prefs(user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        row = conn.execute("SELECT * FROM notification_preferences WHERE user_id = ?", (user["id"],)).fetchone()
        if not row:
            return {"email_alerts": False, "lead_alerts": True, "support_alerts": True, "invoice_reminders": True, "workflow_alerts": True, "security_alerts": True}
        return {k: bool(row[k]) for k in ["email_alerts", "lead_alerts", "support_alerts", "invoice_reminders", "workflow_alerts", "security_alerts"]}
    finally:
        conn.close()


@app.patch("/api/notifications/preferences")
def update_notif_prefs(payload: NotifPrefReq, user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        now = database.utc_now()
        exists = conn.execute("SELECT user_id FROM notification_preferences WHERE user_id = ?", (user["id"],)).fetchone()
        vals = (int(payload.email_alerts), int(payload.lead_alerts), int(payload.support_alerts), int(payload.invoice_reminders), int(payload.workflow_alerts), int(payload.security_alerts), now, user["id"])
        if exists:
            conn.execute("UPDATE notification_preferences SET email_alerts=?, lead_alerts=?, support_alerts=?, invoice_reminders=?, workflow_alerts=?, security_alerts=?, updated_at=? WHERE user_id=?", vals)
        else:
            conn.execute("INSERT INTO notification_preferences (email_alerts, lead_alerts, support_alerts, invoice_reminders, workflow_alerts, security_alerts, updated_at, user_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", vals)
        conn.commit()
        return {"status": "updated"}
    finally:
        conn.close()


@app.get("/api/templates")
def list_templates(user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        rows = conn.execute("SELECT * FROM resource_templates WHERE org_id = ? ORDER BY id DESC", (user["org_id"],)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@app.post("/api/templates", status_code=201)
def create_template(payload: TemplateReq, user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO resource_templates (org_id, name, category, body, created_at) VALUES (?, ?, ?, ?, ?)",
            (user["org_id"], security.sanitize_text(payload.name), security.sanitize_text(payload.category), security.sanitize_text(payload.body), database.utc_now()),
        )
        conn.commit()
        return {"id": cur.lastrowid, "name": payload.name}
    finally:
        conn.close()


@app.post("/api/public/contact", status_code=201)
def submit_public_contact(payload: PublicContactReq):
    conn = database.get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO public_contact_submissions (full_name, email, company, message, created_at) VALUES (?, ?, ?, ?, ?)",
            (security.sanitize_text(payload.full_name), payload.email.strip().lower(), security.sanitize_text(payload.company), security.sanitize_text(payload.message), database.utc_now()),
        )
        conn.commit()
        return {"id": cur.lastrowid, "status": "received", "message": "Thank you. Your enquiry has been recorded."}
    finally:
        conn.close()


@app.get("/api/search")
def universal_search(q: str = "", user: dict[str, Any] = Depends(get_current_user)):
    term = f"%{q.strip()}%"
    if not q.strip():
        return {"customers": [], "leads": [], "projects": [], "tasks": [], "tickets": [], "articles": []}
    oid = user["org_id"]
    conn = database.get_conn()
    try:
        return {
            "customers": [dict(r) for r in conn.execute("SELECT id, name, company FROM customers WHERE org_id=? AND (name LIKE ? OR company LIKE ?) LIMIT 10", (oid, term, term)).fetchall()],
            "leads": [dict(r) for r in conn.execute("SELECT id, name, company, status FROM leads WHERE org_id=? AND (name LIKE ? OR company LIKE ?) LIMIT 10", (oid, term, term)).fetchall()],
            "projects": [dict(r) for r in conn.execute("SELECT id, name, status FROM projects WHERE org_id=? AND name LIKE ? LIMIT 10", (oid, term)).fetchall()],
            "tasks": [dict(r) for r in conn.execute("SELECT id, title, status FROM tasks WHERE org_id=? AND title LIKE ? LIMIT 10", (oid, term)).fetchall()],
            "tickets": [dict(r) for r in conn.execute("SELECT id, subject, status FROM support_tickets WHERE org_id=? AND subject LIKE ? LIMIT 10", (oid, term)).fetchall()],
            "articles": [dict(r) for r in conn.execute("SELECT id, title, category FROM knowledge_base_articles WHERE org_id=? AND title LIKE ? LIMIT 10", (oid, term)).fetchall()],
        }
    finally:
        conn.close()


# =====================================================================
# NEXORA OS v6.1 PRODUCTION HARDENING, MULTI-AUTH, TRIALS, BILLING & SEO
# =====================================================================

class PhoneOTPRequest(BaseModel):
    phone: str = Field(min_length=7, max_length=24)


class PhoneOTPVerify(BaseModel):
    phone: str = Field(min_length=7, max_length=24)
    code: str = Field(min_length=6, max_length=8)


class RoleUpdateReq(BaseModel):
    role: str = Field(pattern="^(admin|manager|employee|member|viewer)$")


class CheckoutV61Req(BaseModel):
    plan_id: str = Field(pattern="^(growth|scale)$")
    billing_cycle: str = Field(default="monthly", pattern="^(monthly|yearly)$")
    currency: str = Field(default="INR", pattern="^(INR|USD)$")
    provider: str = Field(default="razorpay", pattern="^(razorpay|stripe)$")
    sandbox: bool = Field(default=True)


class CancelSubReq(BaseModel):
    reason: str = Field(default="", max_length=400)


OTP_LIMITER = security.SlidingWindowRateLimiter(max_requests=5, window_seconds=300)


@app.get("/robots.txt", include_in_schema=False)
def serve_robots_txt():
    txt = """User-agent: *
Allow: /
Allow: /features
Allow: /pricing
Allow: /help
Allow: /contact
Allow: /privacy
Allow: /terms
Disallow: /app/
Disallow: /api/
Disallow: /login
Disallow: /register
Sitemap: /sitemap.xml
"""
    return Response(content=txt, media_type="text/plain")


@app.get("/sitemap.xml", include_in_schema=False)
def serve_sitemap_xml():
    base_url = os.environ.get("NEXORA_PUBLIC_URL", "https://nexora-os-qqx5.onrender.com").rstrip("/")
    pages = ["", "/about", "/products", "/ai-solutions", "/solutions", "/features", "/pricing", "/industries", "/help", "/contact", "/privacy", "/terms"]
    items = "".join(f"<url><loc>{base_url}{p}</loc></url>" for p in pages)
    xml = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{items}</urlset>'
    return Response(content=xml, media_type="application/xml")


@app.get("/api/v6/health")
def sanitized_health_check():
    """Monitoring-friendly health check without exposing secrets or internal file paths."""
    return {
        "status": "ok",
        "version": "6.1.0",
        "db_engine": database.get_db_engine(),
        "migrations_count": len(database.get_applied_migrations()),
        "live_payments_enabled": billing.is_live_payments_enabled(),
    }


@app.get("/api/auth/providers")
def list_auth_providers():
    return {"providers": auth_providers.get_auth_provider_availability()}


@app.get("/api/auth/methods")
def list_connected_auth_methods(user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        rows = conn.execute(
            "SELECT id, method_type, identifier_masked, verified, created_at FROM user_auth_methods WHERE user_id = ? ORDER BY id",
            (user["id"],),
        ).fetchall()
        methods = [dict(r) for r in rows]
        if not any(m["method_type"] == "email_password" for m in methods):
            methods.insert(0, {"id": 0, "method_type": "email_password", "identifier_masked": user["email"], "verified": True, "created_at": ""})
        return {"methods": methods}
    finally:
        conn.close()


@app.delete("/api/auth/methods/{method_id}")
def unlink_auth_method(method_id: int, user: dict[str, Any] = Depends(get_current_user)):
    if method_id == 0:
        raise HTTPException(status_code=400, detail="You cannot remove your primary email sign-in unless another verified sign-in method is connected.")
    conn = database.get_conn()
    try:
        rows = conn.execute("SELECT id FROM user_auth_methods WHERE user_id = ?", (user["id"],)).fetchall()
        cur = conn.execute("DELETE FROM user_auth_methods WHERE id = ? AND user_id = ?", (method_id, user["id"]))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Sign-in method not found.")
        conn.execute(
            "INSERT INTO audit_logs (org_id, actor_email, action, detail, created_at) VALUES (?, ?, 'AUTH_METHOD_UNLINKED', ?, ?)",
            (user["org_id"], user["email"], f"Unlinked auth method id={method_id}", database.utc_now()),
        )
        conn.commit()
        return {"status": "unlinked"}
    finally:
        conn.close()


OTP_COOLDOWN_LIMITER = security.SlidingWindowRateLimiter(max_requests=1, window_seconds=60)


def _optional_current_user_id(request: Request) -> int | None:
    tok = request.cookies.get("nexora_session", "").strip()
    if not tok:
        return None
    pl = security.decode_access_token(tok)
    if not pl:
        return None
    try:
        return int(pl["sub"])
    except Exception:
        return None


def _verify_phone_code_internal(conn, e164: str, p_hash: str, code: str) -> None:
    """Verify OTP either via Twilio Verify v2 (when configured) or local hashed dev challenge."""
    if auth_providers.is_twilio_verify_configured():
        try:
            approved = auth_providers.check_twilio_verify_otp(e164, code)
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        if not approved:
            raise HTTPException(status_code=400, detail="Verification code is incorrect or expired.")
        return

    is_prod = os.environ.get("NEXORA_ENV", "development").strip().lower() == "production"
    if is_prod:
        raise HTTPException(status_code=503, detail="Phone sign-in is not configured yet.")
    c_hash = auth_providers.hash_identifier(code.strip(), "otp")
    row = conn.execute(
        "SELECT * FROM phone_otp_challenges WHERE phone_hash = ? AND used = 0 ORDER BY id DESC LIMIT 1",
        (p_hash,),
    ).fetchone()
    if not row or auth_providers.is_expired(row["expires_at"]) or int(row["attempts"]) >= 5:
        raise HTTPException(status_code=400, detail="Verification code is invalid or expired. Please request a new code.")
    if not hmac.compare_digest(row["code_hash"], c_hash):
        conn.execute("UPDATE phone_otp_challenges SET attempts = attempts + 1 WHERE id = ?", (row["id"],))
        conn.commit()
        raise HTTPException(status_code=400, detail="Verification code is incorrect.")
    conn.execute("UPDATE phone_otp_challenges SET used = 1 WHERE id = ?", (row["id"],))


@app.post("/api/auth/phone/request-otp")
def request_phone_otp(payload: PhoneOTPRequest, request: Request):
    twilio_ready = auth_providers.is_twilio_verify_configured()
    is_dev = os.environ.get("NEXORA_ENV", "development").strip().lower() != "production"
    if not twilio_ready and not is_dev:
        raise HTTPException(
            status_code=503,
            detail="Phone sign-in is not configured yet. Configure TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, and TWILIO_VERIFY_SERVICE_SID in deployment secrets.",
        )
    try:
        e164 = auth_providers.normalize_phone_e164(payload.phone)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    p_hash = auth_providers.hash_identifier(e164, "phone")
    rate_key = f"otp:{request.client.host if request.client else 'local'}:{p_hash}"
    if not OTP_LIMITER.allow(rate_key):
        raise HTTPException(status_code=429, detail="Too many code requests. Please wait 5 minutes before trying again.")
    if twilio_ready and not OTP_COOLDOWN_LIMITER.allow(f"cooldown:{p_hash}"):
        raise HTTPException(status_code=429, detail="Please wait 60 seconds before requesting another verification code.")

    if twilio_ready:
        try:
            auth_providers.send_twilio_verify_otp(e164)
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        return {
            "status": "accepted",
            "provider": "twilio_verify",
            "message": "If this phone number is eligible, a 6-digit verification code has been sent via SMS.",
        }

    # Local dev/test fallback only (never active in production)
    code = auth_providers.generate_numeric_otp(6)
    c_hash = auth_providers.hash_identifier(code, "otp")
    conn = database.get_conn()
    try:
        conn.execute(
            "INSERT INTO phone_otp_challenges (phone_hash, code_hash, expires_at, attempts, used, created_at) VALUES (?, ?, ?, 0, 0, ?)",
            (p_hash, c_hash, auth_providers.otp_expiry_iso(5), database.utc_now()),
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "status": "accepted",
        "provider": "dev_local",
        "message": "If this phone number is eligible, a 6-digit verification code has been sent. It expires in 5 minutes.",
        "dev_code_preview": code,
    }


@app.post("/api/auth/phone/verify-otp")
def verify_phone_otp(payload: PhoneOTPVerify, user: dict[str, Any] = Depends(get_current_user)):
    """Verify a 6-digit SMS code and safely link the verified phone number to the signed-in account."""
    try:
        e164 = auth_providers.normalize_phone_e164(payload.phone)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    p_hash = auth_providers.hash_identifier(e164, "phone")
    conn = database.get_conn()
    try:
        _verify_phone_code_internal(conn, e164, p_hash, payload.code)
        conn.execute(
            """INSERT OR IGNORE INTO user_auth_methods (user_id, method_type, identifier_masked, provider_subject_hash, verified, created_at)
               VALUES (?, 'phone_otp', ?, ?, 1, ?)""",
            (user["id"], auth_providers.mask_phone(e164), p_hash, database.utc_now()),
        )
        conn.execute(
            "INSERT INTO audit_logs (org_id, actor_email, action, detail, created_at) VALUES (?, ?, 'PHONE_OTP_LINKED', ?, ?)",
            (user["org_id"], user["email"], f"Linked verified phone {auth_providers.mask_phone(e164)}", database.utc_now()),
        )
        conn.commit()
        return {"verified": True, "masked_phone": auth_providers.mask_phone(e164)}
    finally:
        conn.close()


@app.post("/api/auth/phone/login")
def login_with_phone_otp(payload: PhoneOTPVerify, request: Request):
    """Sign in using a verified phone number already linked to an existing NEXORA account."""
    try:
        e164 = auth_providers.normalize_phone_e164(payload.phone)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    p_hash = auth_providers.hash_identifier(e164, "phone")
    conn = database.get_conn()
    try:
        _verify_phone_code_internal(conn, e164, p_hash, payload.code)
        method = conn.execute(
            "SELECT user_id FROM user_auth_methods WHERE method_type = 'phone_otp' AND provider_subject_hash = ? AND verified = 1",
            (p_hash,),
        ).fetchone()
        if not method:
            raise HTTPException(status_code=404, detail="No account is linked to this phone number. Sign in with email first to link your phone.")
        u = conn.execute(
            """SELECT u.id, u.org_id, u.full_name, u.email, u.role, u.is_active, u.session_version, o.name AS org_name
               FROM users u JOIN organisations o ON o.id = u.org_id WHERE u.id = ?""",
            (method["user_id"],),
        ).fetchone()
        if not u or not u["is_active"]:
            raise HTTPException(status_code=403, detail="Account is disabled or unavailable.")
        conn.execute(
            "INSERT INTO login_history (org_id, user_email, ip_address, status, created_at) VALUES (?, ?, ?, 'PHONE_OTP_SUCCESS', ?)",
            (u["org_id"], u["email"], request.client.host if request.client else "unknown", database.utc_now()),
        )
        conn.commit()
        sv = int(u["session_version"]) if u["session_version"] is not None else 1
        token, _, _ = security.create_access_token(u["id"], u["org_id"], u["email"], u["role"], session_version=sv)
        resp = JSONResponse(content={
            "status": "signed_in",
            "user": {"id": u["id"], "org_id": u["org_id"], "org_name": u["org_name"], "full_name": u["full_name"], "email": u["email"], "role": u["role"]},
        })
        _set_session_cookie(resp, token, request, max_age=7200)
        return resp
    finally:
        conn.close()


@app.get("/api/auth/oauth/{provider}/start")
def oauth_start(provider: str, request: Request, redirect: int = 0):
    if provider not in ("google", "facebook"):
        raise HTTPException(status_code=404, detail="Unsupported OAuth provider.")
    avail = auth_providers.get_auth_provider_availability()[f"{provider}_oauth"]
    if not avail["available"]:
        raise HTTPException(status_code=503, detail=f"{avail['label']} is not configured yet. {avail['setup_needed']}")
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(24) if provider == "google" else ""
    code_verifier = ""
    if provider == "google":
        code_verifier, code_challenge = auth_providers.generate_pkce_pair()
        redirect_uri = auth_providers.get_google_redirect_uri()
        auth_url = auth_providers.build_google_authorize_url(state, nonce, code_challenge)
    else:
        redirect_uri = auth_providers.get_facebook_redirect_uri()
        auth_url = auth_providers.build_facebook_authorize_url(state)

    linked_user_id = _optional_current_user_id(request)
    conn = database.get_conn()
    try:
        conn.execute(
            """INSERT INTO oauth_states (state_token, provider, user_id, redirect_to, expires_at, created_at, code_verifier, nonce, redirect_uri)
               VALUES (?, ?, ?, '/app/dashboard', ?, ?, ?, ?, ?)""",
            (state, provider, linked_user_id, auth_providers.otp_expiry_iso(10), database.utc_now(), code_verifier, nonce, redirect_uri),
        )
        conn.commit()
    finally:
        conn.close()
    if redirect == 1:
        return RedirectResponse(url=auth_url, status_code=302)
    return {
        "provider": provider,
        "state": state,
        "authorization_url": auth_url,
        "callback_url": redirect_uri,
        "status": "state_issued",
    }


@app.get("/api/auth/oauth/{provider}/callback")
def oauth_callback(
    provider: str,
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
    format: str = "",
):
    def oauth_failure(status_code: int, error_code: str, detail: str):
        if format == "json":
            raise HTTPException(status_code=status_code, detail=detail)
        return RedirectResponse(url=f"/login?oauth_error={error_code}", status_code=302)

    if provider not in ("google", "facebook"):
        raise HTTPException(status_code=404, detail="Unsupported OAuth provider.")
    if error:
        if format == "json":
            raise HTTPException(status_code=400, detail=f"Sign-in cancelled or denied by {provider}.")
        return RedirectResponse(url=f"/login?oauth_error={provider}_denied", status_code=302)
    if not code or not state:
        return oauth_failure(400, "missing_parameters", "Missing OAuth code or state parameter.")

    conn = database.get_conn()
    try:
        st_row = conn.execute(
            "SELECT * FROM oauth_states WHERE state_token = ? AND provider = ?",
            (state, provider),
        ).fetchone()
        if not st_row:
            return oauth_failure(400, "state_invalid", "Invalid or already-used OAuth state. Start Google sign-in again.")
        # Consume state immediately (single-use)
        conn.execute("DELETE FROM oauth_states WHERE state_token = ?", (state,))
        conn.commit()
        if auth_providers.is_expired(st_row["expires_at"]):
            return oauth_failure(400, "state_expired", "OAuth sign-in session expired. Please try again.")

        redirect_uri = st_row["redirect_uri"] or (
            auth_providers.get_google_redirect_uri() if provider == "google" else auth_providers.get_facebook_redirect_uri()
        )
        linked_user_id = st_row["user_id"]

        if provider == "google":
            try:
                tok_resp = auth_providers.exchange_google_code(code, st_row["code_verifier"] or "", redirect_uri)
                claims = auth_providers.verify_google_id_token(tok_resp["id_token"], st_row["nonce"] or "")
            except ValueError as exc:
                return oauth_failure(400, "provider_exchange", str(exc))
            method_type = "google_oauth"
            subject_hash = auth_providers.hash_identifier(claims["sub"], "google_sub")
            email = claims["email"]
            full_name = claims["name"]
            email_verified = bool(claims["email_verified"])
            masked_id = email
        else:
            try:
                fb = auth_providers.exchange_and_verify_facebook_code(code, redirect_uri)
            except ValueError as exc:
                return oauth_failure(400, "provider_exchange", str(exc))
            method_type = "facebook_oauth"
            subject_hash = auth_providers.hash_identifier(fb["fb_user_id"], "facebook_sub")
            email = fb["email"]
            full_name = fb["name"]
            email_verified = False  # Never assume Facebook email is verified for silent account merging
            masked_id = email or f"fb:{fb['fb_user_id'][-4:]}"

        now = database.utc_now()
        user_row = None

        # 1. Explicit authenticated link flow
        if linked_user_id:
            existing_link = conn.execute(
                "SELECT user_id FROM user_auth_methods WHERE method_type = ? AND provider_subject_hash = ?",
                (method_type, subject_hash),
            ).fetchone()
            if existing_link and int(existing_link["user_id"]) != int(linked_user_id):
                raise HTTPException(status_code=409, detail=f"This {provider.title()} account is already linked to another NEXORA user.")
            conn.execute(
                """INSERT OR IGNORE INTO user_auth_methods (user_id, method_type, identifier_masked, provider_subject_hash, verified, created_at)
                   VALUES (?, ?, ?, ?, 1, ?)""",
                (linked_user_id, method_type, masked_id, subject_hash, now),
            )
            user_row = conn.execute("SELECT * FROM users WHERE id = ?", (linked_user_id,)).fetchone()
            if user_row:
                write_audit(conn, user_row["org_id"], user_row["email"], "OAUTH_ACCOUNT_LINKED", f"Linked {provider} sign-in")
            conn.commit()
        else:
            # 2. Returning user matched by verified provider subject ID
            existing_link = conn.execute(
                "SELECT user_id FROM user_auth_methods WHERE method_type = ? AND provider_subject_hash = ?",
                (method_type, subject_hash),
            ).fetchone()
            if existing_link:
                user_row = conn.execute("SELECT * FROM users WHERE id = ?", (existing_link["user_id"],)).fetchone()
            else:
                # 3. Check if email already belongs to an existing NEXORA account
                existing_by_email = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone() if email else None
                if existing_by_email:
                    if not email_verified:
                        # Safe linking rule: NEVER silently merge on unverified email
                        if format == "json":
                            raise HTTPException(
                                status_code=409,
                                detail="An account with this email already exists. Sign in with your existing method first, then link this provider from Security settings.",
                            )
                        return RedirectResponse(url="/login?oauth_error=link_required", status_code=302)
                    conn.execute(
                        """INSERT OR IGNORE INTO user_auth_methods (user_id, method_type, identifier_masked, provider_subject_hash, verified, created_at)
                           VALUES (?, ?, ?, ?, 1, ?)""",
                        (existing_by_email["id"], method_type, masked_id, subject_hash, now),
                    )
                    user_row = existing_by_email
                    write_audit(conn, user_row["org_id"], user_row["email"], "OAUTH_VERIFIED_LINK", f"Safely linked verified {provider} identity")
                    conn.commit()
                else:
                    # 4. Brand-new user via OAuth
                    if provider == "google" and not email_verified:
                        raise HTTPException(status_code=400, detail="Your Google account email must be verified before creating a workspace.")
                    effective_email = email or f"fb_{subject_hash[:12]}@users.nexora.local"
                    org_name = f"{full_name}'s Workspace"
                    slug_base = re.sub(r"[^a-z0-9]+", "-", org_name.lower()).strip("-") or "workspace"
                    org_slug = f"{slug_base[:36]}-{secrets.token_hex(3)}"
                    o_cur = conn.execute(
                        "INSERT INTO organisations (name, slug, currency, timezone, theme, plan, status, industry, created_at) VALUES (?, ?, 'INR', 'Asia/Kolkata', 'dark', 'starter', 'active', 'Technology', ?)",
                        (sanitize_text(org_name), org_slug, now),
                    )
                    org_id = o_cur.lastrowid
                    random_pw_hash = security.hash_password(secrets.token_urlsafe(32))
                    u_cur = conn.execute(
                        "INSERT INTO users (org_id, full_name, email, password_hash, role, department, is_active, totp_enabled, email_verified, created_at) VALUES (?, ?, ?, ?, 'owner', 'Executive', 1, 0, ?, ?)",
                        (org_id, sanitize_text(full_name), effective_email, random_pw_hash, 1 if email_verified else 0, now),
                    )
                    new_uid = u_cur.lastrowid
                    conn.execute(
                        "INSERT OR IGNORE INTO org_memberships (user_id, org_id, role, created_at) VALUES (?, ?, 'owner', ?)",
                        (new_uid, org_id, now),
                    )
                    conn.execute(
                        """INSERT OR IGNORE INTO user_auth_methods (user_id, method_type, identifier_masked, provider_subject_hash, verified, created_at)
                           VALUES (?, ?, ?, ?, 1, ?)""",
                        (new_uid, method_type, masked_id, subject_hash, now),
                    )
                    write_audit(conn, org_id, effective_email, "OAUTH_WORKSPACE_CREATED", f"Created workspace via {provider}")
                    conn.commit()
                    user_row = conn.execute("SELECT * FROM users WHERE id = ?", (new_uid,)).fetchone()

        if not user_row or not user_row["is_active"]:
            raise HTTPException(status_code=403, detail="Account is disabled or unavailable.")

        conn.execute(
            "INSERT INTO login_history (org_id, user_email, ip_address, status, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_row["org_id"], user_row["email"], request.client.host if request.client else "unknown", f"OAUTH_{provider.upper()}_SUCCESS", now),
        )
        conn.commit()
        sv = int(user_row["session_version"]) if "session_version" in user_row.keys() and user_row["session_version"] is not None else 1
        token, _, _ = security.create_access_token(user_row["id"], user_row["org_id"], user_row["email"], user_row["role"], session_version=sv)
        if format == "json" or "application/json" in (request.headers.get("accept") or "").lower():
            resp = JSONResponse(content={
                "status": "signed_in",
                "provider": provider,
                "user": {"id": user_row["id"], "org_id": user_row["org_id"], "full_name": user_row["full_name"], "email": user_row["email"], "role": user_row["role"]},
            })
        else:
            resp = RedirectResponse(url="/app/dashboard", status_code=302)
        _set_session_cookie(resp, token, request, max_age=7200)
        return resp
    finally:
        conn.close()


@app.get("/api/ai/agents/search")
def search_ai_agents(
    q: str = "",
    category: str = "",
    status: str = "",
    capability: str = "",
    record_type: str = "",
    date_from: str = "",
    date_to: str = "",
    user: dict[str, Any] = Depends(get_current_user),
):
    term = q.strip().lower()
    cat = category.strip().lower()
    st = status.strip().lower()
    cap = capability.strip().lower()
    rtype = record_type.strip().lower()
    matched = []
    for a in ai_agents.AGENTS_CATALOG.values():
        allowed = security.has_permission(user["role"], a["required_permission"])
        caps = a.get("capabilities", [])
        rtypes = [r.lower() for r in a.get("record_types", [])]
        if term:
            hay = " ".join([a["name"], a["role"], a.get("category", ""), " ".join(caps)]).lower()
            if term not in hay:
                continue
        if cat and a.get("category", "").lower() != cat:
            continue
        if st and a.get("status", "").lower() != st:
            continue
        if cap and cap not in [c.lower() for c in caps]:
            continue
        if rtype and rtype not in rtypes:
            continue
        matched.append({**a, "accessible_for_user": allowed})

    # Optional RBAC-scoped workspace record matches when searching with q/record_type/date filters
    workspace_matches: list[dict[str, Any]] = []
    if term or rtype or date_from or date_to:
        conn = database.get_conn()
        try:
            def _date_ok(ts: str) -> bool:
                d = (ts or "")[:10]
                if date_from and d and d < date_from[:10]:
                    return False
                if date_to and d and d > date_to[:10]:
                    return False
                return True

            if (not rtype or rtype == "leads") and security.has_permission(user["role"], "leads:read"):
                for r in conn.execute("SELECT id, name, company, status, created_at FROM leads WHERE org_id = ? ORDER BY id DESC LIMIT 20", (user["org_id"],)).fetchall():
                    if _date_ok(r["created_at"]) and (not term or term in f"{r['name']} {r['company']} {r['status']}".lower()):
                        workspace_matches.append({"record_type": "leads", "id": r["id"], "title": r["name"], "status": r["status"], "created_at": r["created_at"]})
            if (not rtype or rtype == "projects") and security.has_permission(user["role"], "projects:read"):
                for r in conn.execute("SELECT id, name, status, created_at FROM projects WHERE org_id = ? ORDER BY id DESC LIMIT 20", (user["org_id"],)).fetchall():
                    if _date_ok(r["created_at"]) and (not term or term in f"{r['name']} {r['status']}".lower()):
                        workspace_matches.append({"record_type": "projects", "id": r["id"], "title": r["name"], "status": r["status"], "created_at": r["created_at"]})
            if (not rtype or rtype == "invoices") and security.has_permission(user["role"], "finance:read"):
                for r in conn.execute("SELECT id, invoice_number, status, amount, created_at FROM invoices WHERE org_id = ? ORDER BY id DESC LIMIT 20", (user["org_id"],)).fetchall():
                    if _date_ok(r["created_at"]) and (not term or term in f"{r['invoice_number']} {r['status']}".lower()):
                        workspace_matches.append({"record_type": "invoices", "id": r["id"], "title": r["invoice_number"], "status": r["status"], "created_at": r["created_at"]})
            if (not rtype or rtype == "support_tickets") and security.has_permission(user["role"], "support:read"):
                for r in conn.execute("SELECT id, subject, status, created_at FROM support_tickets WHERE org_id = ? ORDER BY id DESC LIMIT 20", (user["org_id"],)).fetchall():
                    if _date_ok(r["created_at"]) and (not term or term in f"{r['subject']} {r['status']}".lower()):
                        workspace_matches.append({"record_type": "support_tickets", "id": r["id"], "title": r["subject"], "status": r["status"], "created_at": r["created_at"]})
        finally:
            conn.close()

    return {
        "agents": matched,
        "total": len(matched),
        "workspace_matches": workspace_matches[:25],
        "filters_applied": {
            "q": q, "category": category, "status": status,
            "capability": capability, "record_type": record_type,
            "date_from": date_from, "date_to": date_to,
        },
        "provider": ai_agents.get_ai_provider_status(),
    }


@app.patch("/api/team/{target_user_id}/role")
def update_team_member_role(target_user_id: int, payload: RoleUpdateReq, user: dict[str, Any] = Depends(get_current_user)):
    if not security.has_permission(user["role"], "team:write"):
        raise HTTPException(status_code=403, detail="Only workspace owners and admins can change member roles.")
    if target_user_id == user["id"]:
        raise HTTPException(status_code=400, detail="You cannot change your own role to prevent accidental workspace lockout.")
    conn = database.get_conn()
    try:
        target = conn.execute("SELECT id, email, role FROM users WHERE id = ? AND org_id = ?", (target_user_id, user["org_id"])).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="Team member not found in your workspace.")
        conn.execute("UPDATE users SET role = ? WHERE id = ? AND org_id = ?", (payload.role, target_user_id, user["org_id"]))
        conn.execute("UPDATE org_memberships SET role = ? WHERE user_id = ? AND org_id = ?", (payload.role, target_user_id, user["org_id"]))
        conn.execute(
            "INSERT INTO audit_logs (org_id, actor_email, action, detail, created_at) VALUES (?, ?, 'ROLE_CHANGED', ?, ?)",
            (user["org_id"], user["email"], f"Changed {target['email']} from {target['role']} to {payload.role}", database.utc_now()),
        )
        conn.commit()
        return {"status": "updated", "user_id": target_user_id, "new_role": payload.role}
    finally:
        conn.close()


@app.delete("/api/documents/{doc_id}")
def delete_document_safe(doc_id: int, user: dict[str, Any] = Depends(get_current_user)):
    if not security.has_permission(user["role"], "documents:write"):
        raise HTTPException(status_code=403, detail="You do not have permission to delete documents.")
    conn = database.get_conn()
    try:
        row = conn.execute("SELECT id, filename, stored_path FROM documents WHERE id = ? AND org_id = ?", (doc_id, user["org_id"])).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Document not found in your workspace.")
        try:
            p = Path(row["stored_path"])
            if p.exists():
                p.unlink()
        except Exception:
            pass
        conn.execute("DELETE FROM documents WHERE id = ? AND org_id = ?", (doc_id, user["org_id"]))
        conn.execute(
            "INSERT INTO audit_logs (org_id, actor_email, action, detail, created_at) VALUES (?, ?, 'DOCUMENT_DELETED', ?, ?)",
            (user["org_id"], user["email"], f"Deleted document {row['filename']} (id={doc_id})", database.utc_now()),
        )
        conn.commit()
        return {"status": "deleted", "id": doc_id}
    finally:
        conn.close()


# --- 30-Day Workspace Trials & Server-Verified Billing ---
@app.get("/api/billing/plans")
def get_billing_plans():
    return billing.load_plans_config()


@app.get("/api/billing/subscription")
def get_current_subscription(user: dict[str, Any] = Depends(get_current_user)):
    conn = database.get_conn()
    try:
        return billing.get_workspace_subscription_summary(conn, user["org_id"])
    finally:
        conn.close()


@app.post("/api/billing/trial/start")
def start_free_trial(user: dict[str, Any] = Depends(get_current_user)):
    if not security.has_permission(user["role"], "settings:write"):
        raise HTTPException(status_code=403, detail="Only workspace owners or admins can start the workspace free trial.")
    conn = database.get_conn()
    try:
        org = conn.execute("SELECT name FROM organisations WHERE id = ?", (user["org_id"],)).fetchone()
        try:
            return billing.start_workspace_trial(conn, user["org_id"], org["name"] if org else "Workspace", user["email"], user["email"])
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e))
    finally:
        conn.close()


@app.post("/api/billing/checkout")
def create_billing_checkout(payload: CheckoutV61Req, user: dict[str, Any] = Depends(get_current_user)):
    if not security.has_permission(user["role"], "settings:write"):
        raise HTTPException(status_code=403, detail="Only workspace owners or admins can manage billing.")
    conn = database.get_conn()
    try:
        return billing.create_server_checkout(
            conn, user["org_id"], user["email"], payload.plan_id, payload.billing_cycle, payload.currency, payload.provider, payload.sandbox
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        conn.close()


@app.post("/api/billing/cancel")
def cancel_workspace_subscription(payload: CancelSubReq, user: dict[str, Any] = Depends(get_current_user)):
    if not security.has_permission(user["role"], "settings:write"):
        raise HTTPException(status_code=403, detail="Only workspace owners or admins can cancel a subscription.")
    conn = database.get_conn()
    try:
        billing.ensure_subscription_row(conn, user["org_id"])
        conn.execute(
            "UPDATE workspace_subscriptions SET cancel_at_period_end = 1, updated_at = ? WHERE org_id = ?",
            (database.utc_now(), user["org_id"]),
        )
        conn.execute(
            "INSERT INTO audit_logs (org_id, actor_email, action, detail, created_at) VALUES (?, ?, 'BILLING_CANCEL_SCHEDULED', ?, ?)",
            (user["org_id"], user["email"], f"Cancel at period end requested. Reason: {security.sanitize_text(payload.reason)}", database.utc_now()),
        )
        conn.commit()
        return {"status": "cancel_scheduled", "message": "Your subscription will not renew. Your workspace data will remain intact."}
    finally:
        conn.close()


@app.get("/api/billing/invoices")
def list_billing_invoices(user: dict[str, Any] = Depends(get_current_user)):
    if not security.has_permission(user["role"], "finance:read"):
        raise HTTPException(status_code=403, detail="You do not have permission to view billing history.")
    conn = database.get_conn()
    try:
        rows = conn.execute("SELECT * FROM billing_invoices WHERE org_id = ? ORDER BY id DESC", (user["org_id"],)).fetchall()
        return {"invoices": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.get("/api/billing/audit")
def list_billing_audit(user: dict[str, Any] = Depends(get_current_user)):
    if not security.has_permission(user["role"], "audit:read"):
        raise HTTPException(status_code=403, detail="Admin audit permission required.")
    conn = database.get_conn()
    try:
        rows = conn.execute(
            "SELECT id, actor_email, action, detail, created_at FROM audit_logs WHERE org_id = ? AND (action LIKE 'BILLING_%' OR action LIKE 'WEBHOOK_%' OR action = 'ROLE_CHANGED') ORDER BY id DESC LIMIT 50",
            (user["org_id"],),
        ).fetchall()
        return {"events": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.post("/api/billing/webhook/{provider}")
async def billing_webhook(provider: str, request: Request):
    if provider not in ("razorpay", "stripe"):
        raise HTTPException(status_code=404, detail="Unsupported payment provider.")
    raw = await request.body()
    sig = request.headers.get("x-razorpay-signature") or request.headers.get("x-stripe-signature") or ""
    sandbox_hdr = request.headers.get("x-nexora-sandbox", "false").lower() == "true"
    if not billing.verify_webhook_signature(provider, raw, sig, sandbox_mode=sandbox_hdr):
        raise HTTPException(status_code=400, detail="Invalid webhook signature.")
    data = json.loads(raw.decode("utf-8"))
    conn = database.get_conn()
    try:
        return billing.process_verified_webhook(
            conn,
            provider=provider,
            event_id=str(data.get("event_id", "")),
            event_type=str(data.get("event_type", "")),
            org_id=int(data.get("org_id", 0)),
            plan_id=str(data.get("plan_id", "growth")),
            billing_cycle=str(data.get("billing_cycle", "monthly")),
            amount=float(data.get("amount", 0)),
            currency=str(data.get("currency", "INR")),
            mode="sandbox" if sandbox_hdr else "live",
        )
    finally:
        conn.close()


# ── 18. Secure One-Time Team Invitations (No Temporary Passwords) ─────────────
class TeamInvitationCreateReq(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=120)
    email: str = Field(..., pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    role: str = Field(default="member", pattern="^(admin|manager|employee|member|viewer)$")
    department: str = Field(default="Operations", max_length=80)


class TeamInvitationAcceptReq(BaseModel):
    token: str = Field(..., min_length=16, max_length=256)
    password: str = Field(..., min_length=8, max_length=128)
    confirm_password: str = Field(..., min_length=8, max_length=128)


@app.get("/api/team/invitations")
def list_team_invitations(user: dict = Depends(require_perm("team:read"))):
    conn = get_conn()
    try:
        rows = conn.execute(
            """SELECT id, org_id, email, full_name, role, department, invited_by,
                      expires_at, accepted_at, revoked_at, created_at
               FROM team_invitations WHERE org_id = ? ORDER BY id DESC LIMIT 100""",
            (user["org_id"],),
        ).fetchall()
        now_iso = utc_now()
        out = []
        for r in rows:
            item = dict(r)
            if item["accepted_at"]:
                item["status"] = "accepted"
            elif item["revoked_at"]:
                item["status"] = "revoked"
            elif item["expires_at"] < now_iso:
                item["status"] = "expired"
            else:
                item["status"] = "pending"
            out.append(item)
        return {
            "invitations": out,
            "email_delivery_configured": email_service.is_email_configured(),
            "email_provider": email_service.get_email_provider_status(),
        }
    finally:
        conn.close()


@app.post("/api/team/invitations", status_code=201)
def create_team_invitation(payload: TeamInvitationCreateReq, user: dict = Depends(require_perm("team:write"))):
    """Create an expiring, hashed one-time team invitation and send via Resend when configured.
    Never creates or returns a temporary password or raw token. Rolls back if Resend rejects delivery.
    """
    if not INVITE_LIMITER.allow(f"invite:{user['org_id']}:{user['id']}"):
        raise HTTPException(status_code=429, detail="Too many invitations sent recently. Please wait a few minutes.")
    email = payload.email.strip().lower()
    conn = get_conn()
    try:
        if conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            raise HTTPException(status_code=409, detail="An account with this email is already registered.")
        now_dt = datetime.datetime.now(datetime.timezone.utc)
        now_iso = now_dt.isoformat()
        existing_pending = conn.execute(
            "SELECT id FROM team_invitations WHERE org_id = ? AND email = ? AND accepted_at IS NULL AND revoked_at IS NULL AND expires_at > ?",
            (user["org_id"], email, now_iso),
        ).fetchone()
        if existing_pending:
            raise HTTPException(status_code=409, detail="An active invitation for this email is already pending.")
        raw_token = secrets.token_urlsafe(32)
        tok_hash = security.hash_token(raw_token)
        expires_at = (now_dt + datetime.timedelta(hours=48)).isoformat()
        clean_name = sanitize_text(payload.full_name)
        clean_dept = sanitize_text(payload.department)
        cur = conn.execute(
            """INSERT INTO team_invitations
               (org_id, email, full_name, role, department, token_hash, invited_by, expires_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (user["org_id"], email, clean_name, payload.role, clean_dept, tok_hash, user["email"], expires_at, now_iso),
        )
        invite_id = cur.lastrowid
        email_configured = email_service.is_email_configured()
        email_sent = False
        if email_configured:
            try:
                sent = email_service.send_team_invitation_email(
                    to_email=email,
                    invitee_name=clean_name,
                    org_name=user.get("org_name") or "NEXORA OS",
                    role=payload.role,
                    invited_by=user["email"],
                    raw_token=raw_token,
                    expires_hours=48,
                )
                email_sent = True
                conn.execute(
                    "INSERT INTO email_delivery_logs (org_id, email_type, recipient_hash, provider, provider_message_id, status, created_at) VALUES (?, 'team_invitation', ?, 'resend', ?, 'sent', ?)",
                    (user["org_id"], auth_providers.hash_identifier(email, "email"), sent["message_id"], now_iso),
                )
                write_audit(conn, user["org_id"], user["email"], "TEAM_INVITATION_SENT", f"Sent invite email to {email} as {payload.role}")
            except RuntimeError as exc:
                conn.rollback()
                raise HTTPException(status_code=502, detail=f"Invitation was not saved because email delivery failed: {exc}")
        else:
            write_audit(conn, user["org_id"], user["email"], "TEAM_INVITATION_CREATED", f"Invited {email} as {payload.role} (email provider not configured)")
        conn.commit()
        return {
            "id": invite_id,
            "email": email,
            "full_name": clean_name,
            "role": payload.role,
            "department": clean_dept,
            "status": "pending",
            "expires_at": expires_at,
            "email_delivery_configured": email_configured,
            "email_sent": email_sent,
            "message": (
                "Invitation email sent via Resend (expires in 48 hours)."
                if email_sent
                else "Invitation created securely (expires in 48 hours), but email was NOT sent because RESEND_API_KEY and NEXORA_EMAIL_FROM are not configured in server secrets."
            ),
        }
    finally:
        conn.close()


@app.post("/api/team/invitations/{invite_id}/resend")
def resend_team_invitation(invite_id: int, user: dict = Depends(require_perm("team:write"))):
    """Rotate token and resend a pending invitation via Resend."""
    if not email_service.is_email_configured():
        raise HTTPException(status_code=503, detail="Email delivery is not configured. Set RESEND_API_KEY and NEXORA_EMAIL_FROM in Render secrets.")
    if not INVITE_LIMITER.allow(f"invite_resend:{user['org_id']}:{invite_id}"):
        raise HTTPException(status_code=429, detail="Too many resend attempts. Please wait a few minutes.")
    conn = get_conn()
    try:
        inv = conn.execute(
            "SELECT * FROM team_invitations WHERE id = ? AND org_id = ?",
            (invite_id, user["org_id"]),
        ).fetchone()
        if not inv:
            raise HTTPException(status_code=404, detail="Invitation not found.")
        if inv["accepted_at"]:
            raise HTTPException(status_code=400, detail="Invitation has already been accepted.")
        if inv["revoked_at"]:
            raise HTTPException(status_code=400, detail="Cannot resend a revoked invitation.")
        now_dt = datetime.datetime.now(datetime.timezone.utc)
        now_iso = now_dt.isoformat()
        raw_token = secrets.token_urlsafe(32)
        tok_hash = security.hash_token(raw_token)
        new_expires = (now_dt + datetime.timedelta(hours=48)).isoformat()
        conn.execute(
            "UPDATE team_invitations SET token_hash = ?, expires_at = ? WHERE id = ? AND org_id = ?",
            (tok_hash, new_expires, invite_id, user["org_id"]),
        )
        try:
            sent = email_service.send_team_invitation_email(
                to_email=inv["email"],
                invitee_name=inv["full_name"],
                org_name=user.get("org_name") or "NEXORA OS",
                role=inv["role"],
                invited_by=user["email"],
                raw_token=raw_token,
                expires_hours=48,
            )
            conn.execute(
                "INSERT INTO email_delivery_logs (org_id, email_type, recipient_hash, provider, provider_message_id, status, created_at) VALUES (?, 'team_invitation_resend', ?, 'resend', ?, 'sent', ?)",
                (user["org_id"], auth_providers.hash_identifier(inv["email"], "email"), sent["message_id"], now_iso),
            )
            write_audit(conn, user["org_id"], user["email"], "TEAM_INVITATION_RESENT", f"Resent invite #{invite_id} to {inv['email']}")
            conn.commit()
        except RuntimeError as exc:
            conn.rollback()
            raise HTTPException(status_code=502, detail=f"Could not resend invitation email: {exc}")
        return {"status": "resent", "id": invite_id, "expires_at": new_expires, "email_sent": True}
    finally:
        conn.close()


@app.delete("/api/team/invitations/{invite_id}")
def revoke_team_invitation(invite_id: int, user: dict = Depends(require_perm("team:write"))):
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, email, accepted_at, revoked_at FROM team_invitations WHERE id = ? AND org_id = ?",
            (invite_id, user["org_id"]),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Invitation not found.")
        if row["accepted_at"]:
            raise HTTPException(status_code=400, detail="Cannot revoke an invitation that has already been accepted.")
        if row["revoked_at"]:
            return {"status": "already_revoked", "id": invite_id}
        now_iso = utc_now()
        conn.execute("UPDATE team_invitations SET revoked_at = ? WHERE id = ? AND org_id = ?", (now_iso, invite_id, user["org_id"]))
        write_audit(conn, user["org_id"], user["email"], "TEAM_INVITATION_REVOKED", f"Revoked invitation for {row['email']}")
        conn.commit()
        return {"status": "revoked", "id": invite_id}
    finally:
        conn.close()


@app.post("/api/team/invitations/accept", status_code=201)
def accept_team_invitation(payload: TeamInvitationAcceptReq, request: Request):
    """One-time acceptance endpoint where the invitee sets their own password."""
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Password and Confirm Password do not match.")
    tok_hash = security.hash_token(payload.token.strip())
    now_iso = utc_now()
    conn = get_conn()
    try:
        inv = conn.execute(
            "SELECT * FROM team_invitations WHERE token_hash = ?",
            (tok_hash,),
        ).fetchone()
        if not inv or inv["accepted_at"] or inv["revoked_at"] or inv["expires_at"] < now_iso:
            raise HTTPException(status_code=400, detail="Invitation is invalid, expired, or already used.")
        if conn.execute("SELECT 1 FROM users WHERE email = ?", (inv["email"],)).fetchone():
            raise HTTPException(status_code=409, detail="An account with this email already exists.")
        pw_hash = security.hash_password(payload.password)
        u_cur = conn.execute(
            "INSERT INTO users (org_id, full_name, email, password_hash, role, department, is_active, totp_enabled, email_verified, created_at) VALUES (?, ?, ?, ?, ?, ?, 1, 0, 1, ?)",
            (inv["org_id"], inv["full_name"], inv["email"], pw_hash, inv["role"], inv["department"], now_iso),
        )
        user_id = u_cur.lastrowid
        conn.execute(
            "INSERT OR IGNORE INTO org_memberships (user_id, org_id, role, created_at) VALUES (?, ?, ?, ?)",
            (user_id, inv["org_id"], inv["role"], now_iso),
        )
        conn.execute(
            "UPDATE team_invitations SET accepted_at = ? WHERE id = ?",
            (now_iso, inv["id"]),
        )
        write_audit(conn, inv["org_id"], inv["email"], "TEAM_INVITATION_ACCEPTED", f"Accepted invite #{inv['id']} as {inv['role']}")
        conn.commit()
        org = conn.execute("SELECT name, slug FROM organisations WHERE id = ?", (inv["org_id"],)).fetchone()
    except HTTPException:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        raise HTTPException(status_code=500, detail="Unable to accept invitation right now. Please try again.")
    finally:
        conn.close()
    token, _, _ = security.create_access_token(user_id, inv["org_id"], inv["email"], inv["role"])
    resp = JSONResponse(
        status_code=201,
        content={
            "status": "accepted",
            "user": {
                "id": user_id,
                "org_id": inv["org_id"],
                "org_name": org["name"] if org else "",
                "full_name": inv["full_name"],
                "email": inv["email"],
                "role": inv["role"],
            },
        },
    )
    _set_session_cookie(resp, token, request, max_age=7200)
    return resp


# ── 24. NEXORA OS v6.4 — CRM Duplicate Review, Owner-Confirmed Merge & Lead Conversion ──
class CustomerMergeRequest(BaseModel):
    keep_customer_id: int
    merge_customer_id: int
    confirm_merge: bool = False


class TicketReplyCreate(BaseModel):
    body: str = Field(..., min_length=1, max_length=4000)


class ImportConfirmRequest(BaseModel):
    confirm: bool = False
    rows: Optional[list[dict[str, Any]]] = None


@app.get("/api/crm/duplicates")
def list_crm_duplicates(user: dict = Depends(require_perm("crm:read"))):
    """Inspect existing duplicate customer emails and cross-type customer/lead email matches without mutating data."""
    oid = user["org_id"]
    conn = get_conn()
    try:
        custs = [dict(r) for r in conn.execute("SELECT * FROM customers WHERE org_id = ? ORDER BY id ASC", (oid,)).fetchall()]
        leads = [dict(r) for r in conn.execute("SELECT * FROM leads WHERE org_id = ? ORDER BY id ASC", (oid,)).fetchall()]

        by_email: dict[str, list[dict]] = {}
        for c in custs:
            em = _norm_email(c.get("email_normalized") or c.get("email"))
            if em:
                by_email.setdefault(em, []).append(c)
        dup_groups = [
            {"email": em, "count": len(items), "customers": items}
            for em, items in by_email.items()
            if len(items) > 1
        ]

        lead_by_email: dict[str, list[dict]] = {}
        for l in leads:
            em = _norm_email(l.get("email_normalized") or _extract_lead_email(l.get("contact")))
            if em:
                lead_by_email.setdefault(em, []).append(l)
        cross_matches = []
        for em, l_items in lead_by_email.items():
            if em in by_email:
                cross_matches.append({
                    "email": em,
                    "customers": by_email[em],
                    "leads": l_items,
                })
        return {
            "duplicate_customer_groups": dup_groups,
            "duplicate_group_count": len(dup_groups),
            "cross_type_matches": cross_matches,
        }
    finally:
        conn.close()


@app.post("/api/crm/customers/merge")
def merge_duplicate_customers(payload: CustomerMergeRequest, user: dict = Depends(require_perm("crm:write"))):
    """Safely merge two customer records in the same workspace after explicit owner/admin confirmation."""
    if user.get("role") not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only workspace owners or admins can merge duplicate customers.")
    if not payload.confirm_merge:
        raise HTTPException(status_code=400, detail="Explicit confirmation (confirm_merge=true) is required to merge customers.")
    if payload.keep_customer_id == payload.merge_customer_id:
        raise HTTPException(status_code=400, detail="keep_customer_id and merge_customer_id must be different.")

    oid = user["org_id"]
    with _CRM_EMAIL_LOCK:
        conn = get_conn()
        try:
            keep = conn.execute("SELECT * FROM customers WHERE id = ? AND org_id = ?", (payload.keep_customer_id, oid)).fetchone()
            dup = conn.execute("SELECT * FROM customers WHERE id = ? AND org_id = ?", (payload.merge_customer_id, oid)).fetchone()
            if not keep or not dup:
                raise HTTPException(status_code=404, detail="One or both customer records were not found in this workspace.")

            merged_company = keep["company"] or dup["company"]
            merged_phone = keep["phone"] or dup["phone"]
            merged_email = keep["email"] or dup["email"]
            merged_email_norm = _norm_email(merged_email)
            notes_parts = [p for p in [keep["notes"], f"[Merged from customer #{dup['id']} ({dup['name']}): {dup['notes']}]" if dup["notes"] else f"[Merged duplicate customer #{dup['id']} ({dup['name']})]"] if p]
            merged_notes = "\n".join(notes_parts)[:4000]

            conn.execute(
                "UPDATE customers SET company = ?, phone = ?, email = ?, email_normalized = ?, notes = ? WHERE id = ? AND org_id = ?",
                (merged_company, merged_phone, merged_email, merged_email_norm, merged_notes, keep["id"], oid),
            )

            # Reassign related records so no history, invoices, communications, projects, or documents are lost
            reassigned = {}
            for tbl in ("communications", "invoices", "projects", "subscriptions", "documents"):
                cur = conn.execute(
                    f"UPDATE {tbl} SET customer_id = ? WHERE customer_id = ? AND org_id = ?",
                    (keep["id"], dup["id"], oid),
                )
                reassigned[tbl] = cur.rowcount

            details = {
                "kept_name": keep["name"],
                "merged_name": dup["name"],
                "merged_email": dup["email"],
                "reassigned": reassigned,
            }
            conn.execute(
                "INSERT INTO customer_merge_history (org_id, kept_customer_id, merged_customer_id, merged_by, details_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (oid, keep["id"], dup["id"], user["email"], json.dumps(details), utc_now()),
            )
            conn.execute("DELETE FROM customers WHERE id = ? AND org_id = ?", (dup["id"], oid))
            write_audit(conn, oid, user["email"], "CUSTOMERS_MERGED", f"Kept #{keep['id']}, merged #{dup['id']} ({dup['email']})")
            conn.commit()
            kept_row = dict(conn.execute("SELECT * FROM customers WHERE id = ?", (keep["id"],)).fetchone())
            return {"status": "merged", "kept_customer": kept_row, "reassigned": reassigned}
        except HTTPException:
            conn.rollback()
            raise
        finally:
            conn.close()


@app.post("/api/leads/{lead_id}/convert-to-customer")
def convert_lead_to_customer(lead_id: int, user: dict = Depends(require_perm("crm:write"))):
    """Safely convert a lead to a customer, or link to an existing customer if the email already exists."""
    oid = user["org_id"]
    with _CRM_EMAIL_LOCK:
        conn = get_conn()
        try:
            lead = conn.execute("SELECT * FROM leads WHERE id = ? AND org_id = ?", (lead_id, oid)).fetchone()
            if not lead:
                raise HTTPException(status_code=404, detail="Lead not found")
            lead_email = _extract_lead_email(lead["contact"])
            phone_val = "" if lead_email else (lead["contact"] or "")
            existing = None
            if lead_email:
                existing = conn.execute(
                    "SELECT * FROM customers WHERE org_id = ? AND (email_normalized = ? OR LOWER(TRIM(email)) = ?) LIMIT 1",
                    (oid, lead_email, lead_email),
                ).fetchone()
            if existing:
                conn.execute("UPDATE leads SET status = 'WON' WHERE id = ? AND org_id = ?", (lead_id, oid))
                write_audit(conn, oid, user["email"], "LEAD_LINKED_TO_CUSTOMER", f"lead:{lead_id}->customer:{existing['id']}")
                conn.commit()
                return {"status": "linked_existing_customer", "customer": dict(existing), "lead_id": lead_id}

            cur = conn.execute(
                "INSERT INTO customers (org_id, name, company, email, email_normalized, phone, category, notes, created_at) VALUES (?, ?, ?, ?, ?, ?, 'SMB', ?, ?)",
                (oid, lead["name"], lead["company"], lead_email, lead_email, phone_val, f"Converted from lead #{lead_id}: {lead['message']}", utc_now()),
            )
            conn.execute("UPDATE leads SET status = 'WON' WHERE id = ? AND org_id = ?", (lead_id, oid))
            push_notification(conn, oid, "CRM", f"Lead '{lead['name']}' converted to customer.")
            write_audit(conn, oid, user["email"], "LEAD_CONVERTED", f"lead:{lead_id}->customer:{cur.lastrowid}")
            conn.commit()
            return {"status": "created_customer", "customer": dict(conn.execute("SELECT * FROM customers WHERE id = ?", (cur.lastrowid,)).fetchone()), "lead_id": lead_id}
        finally:
            conn.close()


# ── 25. Support Desk Replies & Status History ─────────────────────────────────
@app.get("/api/support/tickets/{ticket_id}/replies")
def list_ticket_replies(ticket_id: int, user: dict = Depends(require_perm("support:read"))):
    oid = user["org_id"]
    conn = get_conn()
    try:
        tkt = conn.execute("SELECT id FROM support_tickets WHERE id = ? AND org_id = ?", (ticket_id, oid)).fetchone()
        if not tkt:
            raise HTTPException(status_code=404, detail="Ticket not found")
        rows = conn.execute(
            "SELECT * FROM ticket_replies WHERE ticket_id = ? AND org_id = ? ORDER BY id ASC",
            (ticket_id, oid),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@app.post("/api/support/tickets/{ticket_id}/replies", status_code=201)
def add_ticket_reply(ticket_id: int, payload: TicketReplyCreate, user: dict = Depends(require_perm("support:write"))):
    oid = user["org_id"]
    conn = get_conn()
    try:
        tkt = conn.execute("SELECT * FROM support_tickets WHERE id = ? AND org_id = ?", (ticket_id, oid)).fetchone()
        if not tkt:
            raise HTTPException(status_code=404, detail="Ticket not found")
        cur = conn.execute(
            "INSERT INTO ticket_replies (org_id, ticket_id, author_email, reply_type, body, created_at) VALUES (?, ?, ?, 'reply', ?, ?)",
            (oid, ticket_id, user["email"], sanitize_text(payload.body), utc_now()),
        )
        push_notification(conn, oid, "SUPPORT", f"New reply on {tkt['ticket_number']} by {user['email']}")
        write_audit(conn, oid, user["email"], "TICKET_REPLY_ADDED", f"{tkt['ticket_number']}")
        conn.commit()
        return dict(conn.execute("SELECT * FROM ticket_replies WHERE id = ?", (cur.lastrowid,)).fetchone())
    finally:
        conn.close()


# ── 26. Document & Bulk Import Center (Preview-First, Workspace-Scoped) ───────
def _require_import_perm(target_type: str, user: dict) -> None:
    needed = "crm:write" if target_type in ("customers", "leads") else "finance:write"
    if not has_permission(user["role"], needed):
        raise HTTPException(status_code=403, detail=f"Missing permission '{needed}' to import {target_type}.")


@app.post("/api/imports/preview", status_code=201)
async def preview_bulk_import(
    target_type: str = Form(...),
    pasted_text: str = Form(default=""),
    file: Optional[UploadFile] = File(default=None),
    user: dict = Depends(get_current_user),
):
    """Parse PDF, image (OCR), CSV, Excel, or pasted text into an editable preview batch. Saves NOTHING to business tables."""
    target = target_type.strip().lower()
    if target not in import_service.VALID_TARGETS:
        raise HTTPException(status_code=400, detail=f"Unsupported target_type '{target}'. Choose customers, leads, invoices, or finance_records.")
    _require_import_perm(target, user)

    file_bytes = None
    filename = ""
    source_type = "pasted_text"
    if file is not None and (file.filename or "").strip():
        filename = sanitize_filename(file.filename or "upload")
        file_bytes = await file.read()
        ok_scan, err_scan = STORAGE_SVC.scanner.scan_bytes(file_bytes, filename)
        if not ok_scan:
            raise HTTPException(status_code=400, detail=err_scan)
        source_type = Path(filename).suffix.lower().lstrip(".") or "file"

    try:
        rows, meta = import_service.extract_preview_rows(
            target_type=target,
            filename=filename,
            file_bytes=file_bytes,
            pasted_text=pasted_text,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    oid = user["org_id"]
    conn = get_conn()
    try:
        rows = import_service.annotate_duplicates(conn, oid, target, rows)
        cur = conn.execute(
            "INSERT INTO import_batches (org_id, created_by, source_type, source_filename, target_type, status, total_rows, rows_json, summary_json, created_at) VALUES (?, ?, ?, ?, ?, 'preview', ?, ?, ?, ?)",
            (oid, user["email"], source_type, filename, target, len(rows), json.dumps(rows), json.dumps(meta), utc_now()),
        )
        write_audit(conn, oid, user["email"], "IMPORT_PREVIEW_CREATED", f"batch:{cur.lastrowid} target={target} rows={len(rows)}")
        conn.commit()
        return {
            "batch_id": cur.lastrowid,
            "status": "preview",
            "target_type": target,
            "source_type": source_type,
            "source_filename": filename,
            "total_rows": len(rows),
            "meta": meta,
            "rows": rows,
        }
    finally:
        conn.close()


@app.post("/api/imports/{batch_id}/confirm")
def confirm_bulk_import(batch_id: int, payload: ImportConfirmRequest, user: dict = Depends(get_current_user)):
    """Commit approved preview rows into workspace tables after explicit user confirmation."""
    if not payload.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation (confirm=true) is required before importing records.")

    oid = user["org_id"]
    with _CRM_EMAIL_LOCK:
        conn = get_conn()
        try:
            batch = conn.execute("SELECT * FROM import_batches WHERE id = ? AND org_id = ?", (batch_id, oid)).fetchone()
            if not batch:
                raise HTTPException(status_code=404, detail="Import batch not found.")
            if batch["status"] == "committed":
                raise HTTPException(status_code=409, detail="This import batch has already been committed.")

            target = batch["target_type"]
            _require_import_perm(target, user)
            rows = payload.rows if payload.rows is not None else json.loads(batch["rows_json"] or "[]")

            imported = 0
            skipped = 0
            failed = 0
            report_rows = []
            now_iso = utc_now()

            for idx, r in enumerate(rows):
                if r.get("exclude"):
                    skipped += 1
                    report_rows.append({"row_index": idx, "status": "skipped", "reason": r.get("duplicate_note") or "Excluded by user"})
                    continue
                fields = r.get("fields") or {}
                try:
                    if target == "customers":
                        name = sanitize_text(str(fields.get("name") or "")).strip()
                        email = sanitize_text(str(fields.get("email") or "")).strip()
                        em_norm = _norm_email(email)
                        if len(name) < 2:
                            failed += 1
                            report_rows.append({"row_index": idx, "status": "failed", "reason": "Name is required (min 2 chars)."})
                            continue
                        if em_norm and conn.execute("SELECT 1 FROM customers WHERE org_id = ? AND (email_normalized = ? OR LOWER(TRIM(email)) = ?)", (oid, em_norm, em_norm)).fetchone():
                            skipped += 1
                            report_rows.append({"row_index": idx, "status": "skipped", "reason": "This email already exists in this workspace."})
                            continue
                        conn.execute(
                            "INSERT INTO customers (org_id, name, company, email, email_normalized, phone, category, notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (oid, name, sanitize_text(str(fields.get("company") or "")), email, em_norm, sanitize_text(str(fields.get("phone") or "")), sanitize_text(str(fields.get("category") or "SMB")), sanitize_text(str(fields.get("notes") or "")), now_iso),
                        )
                        imported += 1
                        report_rows.append({"row_index": idx, "status": "imported"})
                    elif target == "leads":
                        name = sanitize_text(str(fields.get("name") or "")).strip()
                        contact = sanitize_text(str(fields.get("email") or fields.get("contact") or fields.get("phone") or "")).strip()
                        em_norm = _extract_lead_email(contact)
                        if len(name) < 2:
                            failed += 1
                            report_rows.append({"row_index": idx, "status": "failed", "reason": "Lead name is required (min 2 chars)."})
                            continue
                        if em_norm and conn.execute("SELECT 1 FROM leads WHERE org_id = ? AND (email_normalized = ? OR LOWER(TRIM(contact)) = ?)", (oid, em_norm, em_norm)).fetchone():
                            skipped += 1
                            report_rows.append({"row_index": idx, "status": "skipped", "reason": "This email already exists in this workspace."})
                            continue
                        est_val = float(_d2(fields.get("est_value") or 0))
                        msg = sanitize_text(str(fields.get("message") or ""))
                        score, tier, draft = qualify_lead(name, msg, est_val)
                        conn.execute(
                            "INSERT INTO leads (org_id, name, company, contact, email_normalized, source, message, score, tier, status, assigned_to, est_value, followup_at, ai_draft, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'NEW', '', ?, '', ?, ?)",
                            (oid, name, sanitize_text(str(fields.get("company") or "")), contact, em_norm, sanitize_text(str(fields.get("source") or "Import")), msg, score, tier, est_val, draft, now_iso),
                        )
                        imported += 1
                        report_rows.append({"row_index": idx, "status": "imported"})
                    elif target == "invoices":
                        cname = sanitize_text(str(fields.get("customer_name") or "")).strip()
                        amt = float(_d2(fields.get("amount") or 0))
                        tax = float(_d2(fields.get("tax_amount") or 0))
                        due = sanitize_text(str(fields.get("due_date") or date.today().isoformat()))[:10]
                        if len(cname) < 2 or amt <= 0:
                            failed += 1
                            report_rows.append({"row_index": idx, "status": "failed", "reason": "Customer name and positive amount are required."})
                            continue
                        cnt = int(conn.execute("SELECT COUNT(*) AS cnt FROM invoices WHERE org_id = ?", (oid,)).fetchone()["cnt"]) + 1
                        inv_no = sanitize_text(str(fields.get("invoice_number") or "")) or f"INV-{date.today().year}-{cnt:04d}"
                        # Imported invoices always start as PENDING (never payment-provider verified)
                        conn.execute(
                            "INSERT INTO invoices (org_id, invoice_number, customer_id, customer_name, amount, tax_amount, status, due_date, created_at) VALUES (?, ?, NULL, ?, ?, ?, 'PENDING', ?, ?)",
                            (oid, inv_no, cname, amt, tax, due, now_iso),
                        )
                        imported += 1
                        report_rows.append({"row_index": idx, "status": "imported"})
                    elif target == "finance_records":
                        rtype = str(fields.get("record_type") or "INCOME").strip().upper()
                        if rtype not in ("INCOME", "EXPENSE"):
                            rtype = "INCOME"
                        cat = sanitize_text(str(fields.get("category") or "Imported Entry")).strip()
                        amt = float(_d2(fields.get("amount") or 0))
                        tax = float(_d2(fields.get("tax_amount") or 0))
                        rdate = sanitize_text(str(fields.get("record_date") or date.today().isoformat()))[:10]
                        desc = sanitize_text(str(fields.get("description") or ""))
                        if amt <= 0:
                            failed += 1
                            report_rows.append({"row_index": idx, "status": "failed", "reason": "Positive amount is required."})
                            continue
                        conn.execute(
                            "INSERT INTO financial_records (org_id, record_type, category, amount, tax_amount, description, record_date, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (oid, rtype, cat, amt, tax, desc, rdate, now_iso),
                        )
                        imported += 1
                        report_rows.append({"row_index": idx, "status": "imported"})
                except Exception as exc:
                    failed += 1
                    report_rows.append({"row_index": idx, "status": "failed", "reason": str(exc)[:120]})

            summary = {"imported": imported, "skipped": skipped, "failed": failed, "details": report_rows[:200]}
            conn.execute(
                "UPDATE import_batches SET status = 'committed', imported_count = ?, skipped_count = ?, failed_count = ?, summary_json = ?, committed_at = ? WHERE id = ? AND org_id = ?",
                (imported, skipped, failed, json.dumps(summary), now_iso, batch_id, oid),
            )
            push_notification(conn, oid, "IMPORT", f"Import #{batch_id} ({target}): {imported} imported, {skipped} skipped, {failed} failed.")
            write_audit(conn, oid, user["email"], "IMPORT_COMMITTED", f"batch:{batch_id} target={target} imported={imported} skipped={skipped} failed={failed}")
            conn.commit()
            return {
                "batch_id": batch_id,
                "status": "committed",
                "target_type": target,
                "imported_count": imported,
                "skipped_count": skipped,
                "failed_count": failed,
                "details": report_rows,
            }
        finally:
            conn.close()


@app.get("/api/imports/history")
def list_import_history(user: dict = Depends(get_current_user)):
    oid = user["org_id"]
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, created_by, source_type, source_filename, target_type, status, total_rows, imported_count, skipped_count, failed_count, created_at, committed_at FROM import_batches WHERE org_id = ? ORDER BY id DESC LIMIT 50",
            (oid,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@app.delete("/api/imports/{batch_id}")
def delete_import_batch(batch_id: int, user: dict = Depends(get_current_user)):
    oid = user["org_id"]
    conn = get_conn()
    try:
        row = conn.execute("SELECT id, target_type FROM import_batches WHERE id = ? AND org_id = ?", (batch_id, oid)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Import batch not found.")
        _require_import_perm(row["target_type"], user)
        conn.execute("DELETE FROM import_batches WHERE id = ? AND org_id = ?", (batch_id, oid))
        write_audit(conn, oid, user["email"], "IMPORT_BATCH_DELETED", f"batch:{batch_id}")
        conn.commit()
        return {"status": "deleted", "batch_id": batch_id}
    finally:
        conn.close()


# ── 27. Owner/Admin-Only Diagnostics (No Secrets/PII; Public Health Stays Minimal) ──
@app.get("/api/admin/diagnostics")
def admin_diagnostics(user: dict = Depends(get_current_user)):
    if user.get("role") not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only workspace owners or admins can access diagnostics.")
    import shutil
    oid = user["org_id"]
    conn = get_conn()
    try:
        counts = {
            "customers": int(conn.execute("SELECT COUNT(*) AS cnt FROM customers WHERE org_id = ?", (oid,)).fetchone()["cnt"]),
            "leads": int(conn.execute("SELECT COUNT(*) AS cnt FROM leads WHERE org_id = ?", (oid,)).fetchone()["cnt"]),
            "invoices": int(conn.execute("SELECT COUNT(*) AS cnt FROM invoices WHERE org_id = ?", (oid,)).fetchone()["cnt"]),
            "financial_records": int(conn.execute("SELECT COUNT(*) AS cnt FROM financial_records WHERE org_id = ?", (oid,)).fetchone()["cnt"]),
            "import_batches": int(conn.execute("SELECT COUNT(*) AS cnt FROM import_batches WHERE org_id = ?", (oid,)).fetchone()["cnt"]),
        }
    finally:
        conn.close()
    return {
        "database_engine": database.get_db_engine(),
        "storage": STORAGE_SVC.status(),
        "ocr_available": bool(shutil.which("tesseract")),
        "pdf_rasterizer_available": bool(shutil.which("pdftoppm")),
        "live_payments_enabled": False,
        "integrations_configured": {
            "resend_email": bool(os.environ.get("RESEND_API_KEY") and os.environ.get("NEXORA_EMAIL_FROM")),
            "google_oauth": bool(os.environ.get("GOOGLE_CLIENT_ID") and os.environ.get("GOOGLE_CLIENT_SECRET")),
            "facebook_oauth": bool(os.environ.get("FACEBOOK_APP_ID") and os.environ.get("FACEBOOK_APP_SECRET")),
            "twilio_verify": bool(os.environ.get("TWILIO_ACCOUNT_SID") and os.environ.get("TWILIO_AUTH_TOKEN")),
            "openrouter_ai": bool(os.environ.get("OPENROUTER_API_KEY")),
        },
        "workspace_counts": counts,
    }
