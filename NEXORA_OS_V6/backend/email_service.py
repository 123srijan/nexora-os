"""NEXORA OS v6.3 Server-Side Transactional Email Service (Resend).

- Uses Resend REST API (POST https://api.resend.com/emails) with server-side RESEND_API_KEY.
- Never logs or exposes raw tokens, reset links, invite links, or API keys.
- Supports pluggable HTTP transport for deterministic automated tests.
"""
from __future__ import annotations

import html
import os
from typing import Any, Callable
import httpx

RESEND_API_URL = "https://api.resend.com/emails"

# Test hook: optional callable(url, headers, payload, timeout) -> (status_code, json_dict)
_HTTP_POST_OVERRIDE: Callable[[str, dict[str, str], dict[str, Any], float], tuple[int, dict[str, Any]]] | None = None


def set_http_post_override(fn: Callable[[str, dict[str, str], dict[str, Any], float], tuple[int, dict[str, Any]]] | None) -> None:
    global _HTTP_POST_OVERRIDE
    _HTTP_POST_OVERRIDE = fn


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


def get_public_base_url() -> str:
    url = _env("NEXORA_PUBLIC_URL", "https://nexora-os-qqx5.onrender.com").rstrip("/")
    return url or "https://nexora-os-qqx5.onrender.com"


def get_email_provider_status() -> dict[str, Any]:
    api_key = _env("RESEND_API_KEY")
    sender = _env("NEXORA_EMAIL_FROM")
    configured = bool(api_key and sender)
    return {
        "provider": "resend" if configured else "unconfigured",
        "configured": configured,
        "from_configured": bool(sender),
        "public_url": get_public_base_url(),
        "setup_needed": None if configured else (
            "Set RESEND_API_KEY and NEXORA_EMAIL_FROM (using a verified domain in Resend) in deployment secrets."
        ),
    }


def is_email_configured() -> bool:
    return bool(_env("RESEND_API_KEY") and _env("NEXORA_EMAIL_FROM"))


def send_transactional_email(
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Send an email via Resend. Raises RuntimeError on missing config or provider rejection."""
    api_key = _env("RESEND_API_KEY")
    sender = _env("NEXORA_EMAIL_FROM")
    if not api_key or not sender:
        raise RuntimeError("Email delivery is not configured. Set RESEND_API_KEY and NEXORA_EMAIL_FROM.")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": "NEXORA-OS/6.3",
    }
    payload = {
        "from": sender,
        "to": [to_email.strip().lower()],
        "subject": subject,
        "html": html_body,
        "text": text_body,
    }

    if _HTTP_POST_OVERRIDE is not None:
        status_code, data = _HTTP_POST_OVERRIDE(RESEND_API_URL, headers, payload, timeout)
    else:
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(RESEND_API_URL, headers=headers, json=payload)
                status_code = resp.status_code
                try:
                    data = resp.json()
                except Exception:
                    data = {"message": resp.text[:200]}
        except httpx.TimeoutException:
            raise RuntimeError("Email provider timed out before accepting the message.")
        except Exception:
            raise RuntimeError("Could not reach email provider.")

    if status_code not in (200, 201, 202) or not isinstance(data, dict) or not data.get("id"):
        err_msg = ""
        if isinstance(data, dict):
            err_msg = str(data.get("message") or data.get("error") or "")[:160]
        raise RuntimeError(f"Email provider rejected delivery (HTTP {status_code}). {err_msg}".strip())

    return {"accepted": True, "provider": "resend", "message_id": str(data["id"])}


def send_password_reset_email(to_email: str, raw_token: str, expires_minutes: int = 15) -> dict[str, Any]:
    reset_url = f"{get_public_base_url()}/reset-password?token={raw_token}"
    safe_url = html.escape(reset_url, quote=True)
    subject = "Reset your NEXORA OS password"
    html_body = (
        "<div style='font-family:Inter,Arial,sans-serif;max-width:560px;margin:0 auto;padding:24px;'>"
        "<h2 style='margin:0 0 12px;color:#0f172a;'>Reset your NEXORA OS password</h2>"
        f"<p style='color:#334155;line-height:1.6;'>We received a request to reset your password. "
        f"This single-use link expires in {expires_minutes} minutes.</p>"
        f"<p style='margin:24px 0;'><a href='{safe_url}' style='background:#4f46e5;color:#ffffff;"
        "padding:12px 20px;border-radius:8px;text-decoration:none;font-weight:600;display:inline-block;'>"
        "Reset Password</a></p>"
        "<p style='color:#64748b;font-size:13px;'>If you did not request this, you can safely ignore this email. "
        "Your existing password will remain unchanged.</p>"
        "</div>"
    )
    text_body = (
        f"Reset your NEXORA OS password\n\n"
        f"Use this single-use link (expires in {expires_minutes} minutes):\n{reset_url}\n\n"
        "If you did not request a password reset, you can safely ignore this email."
    )
    return send_transactional_email(to_email, subject, html_body, text_body)


def send_team_invitation_email(
    to_email: str,
    invitee_name: str,
    org_name: str,
    role: str,
    invited_by: str,
    raw_token: str,
    expires_hours: int = 48,
) -> dict[str, Any]:
    accept_url = f"{get_public_base_url()}/accept-invite?token={raw_token}"
    safe_url = html.escape(accept_url, quote=True)
    safe_name = html.escape(invitee_name or "there")
    safe_org = html.escape(org_name or "NEXORA OS Workspace")
    safe_role = html.escape(role)
    safe_inviter = html.escape(invited_by)
    subject = f"You're invited to join {org_name or 'NEXORA OS'}"
    html_body = (
        "<div style='font-family:Inter,Arial,sans-serif;max-width:560px;margin:0 auto;padding:24px;'>"
        f"<h2 style='margin:0 0 12px;color:#0f172a;'>Join {safe_org} on NEXORA OS</h2>"
        f"<p style='color:#334155;line-height:1.6;'>Hi {safe_name}, {safe_inviter} invited you to join "
        f"<strong>{safe_org}</strong> as a <strong>{safe_role}</strong>.</p>"
        f"<p style='margin:24px 0;'><a href='{safe_url}' style='background:#4f46e5;color:#ffffff;"
        "padding:12px 20px;border-radius:8px;text-decoration:none;font-weight:600;display:inline-block;'>"
        "Accept Invitation &amp; Set Password</a></p>"
        f"<p style='color:#64748b;font-size:13px;'>This single-use invitation expires in {expires_hours} hours. "
        "You will choose your own password when joining.</p>"
        "</div>"
    )
    text_body = (
        f"Hi {invitee_name or 'there'},\n\n"
        f"{invited_by} invited you to join {org_name or 'NEXORA OS'} as {role}.\n"
        f"Accept your invitation and set your password (expires in {expires_hours} hours):\n{accept_url}\n"
    )
    return send_transactional_email(to_email, subject, html_body, text_body)
