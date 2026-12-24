"""NEXORA OS v6.3 Multi-Agent Intelligence Engine (6 Specialized Agents + OpenRouter Adapter).

- Strictly separates verified database facts (`real_data`) from advisory suggestions (`ai_suggestions`).
- Optional server-side OpenRouter integration (`NEXORA_AI_PROVIDER=openrouter`, `NEXORA_AI_API_KEY`,
  `NEXORA_AI_MODEL`, `NEXORA_AI_BASE_URL` defaulting to `https://openrouter.ai/api/v1`).
- Never silently switches to paid models: non-`:free` models require `NEXORA_AI_ALLOW_PAID_MODELS=true`.
- Sends only minimized, non-PII workspace metrics to external LLMs and discloses external processing.
- Gracefully falls back to deterministic local DB-grounded mode on missing key, quota limit, timeout,
  provider error, or malformed model output.
"""
from __future__ import annotations

import datetime
import json
import os
from typing import Any, Callable

import httpx

DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_OPENROUTER_MODEL = "deepseek/deepseek-v4.1-flash:free"

# Test hook: optional callable(url, headers, payload, timeout) -> (status_code, json_dict)
_HTTP_POST_OVERRIDE: Callable[[str, dict[str, str], dict[str, Any], float], tuple[int, dict[str, Any]]] | None = None


def set_http_post_override(fn: Callable[[str, dict[str, str], dict[str, Any], float], tuple[int, dict[str, Any]]] | None) -> None:
    global _HTTP_POST_OVERRIDE
    _HTTP_POST_OVERRIDE = fn


AGENTS_CATALOG: dict[str, dict[str, Any]] = {
    "sales": {
        "id": "sales",
        "category": "Revenue",
        "status": "active_db_grounded",
        "capabilities": ["lead_scoring", "pipeline_summary", "proposal_drafting", "task_creation"],
        "record_types": ["leads", "customers", "tasks"],
        "name": "Sales Agent",
        "role": "Lead qualification, pipeline health, proposal drafting & follow-ups",
        "required_permission": "leads:read",
        "write_permission": "leads:write",
        "tools": ["query_leads", "query_customers", "create_followup_task", "draft_proposal"],
    },
    "marketing": {
        "id": "marketing",
        "category": "Growth",
        "status": "active_db_grounded",
        "capabilities": ["campaign_analysis", "lead_attribution", "copy_drafting"],
        "record_types": ["campaigns", "leads"],
        "name": "Marketing Agent",
        "role": "Campaign performance, lead-source attribution & copy drafting",
        "required_permission": "marketing:read",
        "write_permission": "marketing:write",
        "tools": ["query_campaigns", "query_lead_sources", "draft_campaign_copy"],
    },
    "finance": {
        "id": "finance",
        "category": "Finance",
        "status": "active_db_grounded",
        "capabilities": ["pnl_analysis", "overdue_invoices", "mrr_tracking"],
        "record_types": ["financial_records", "invoices", "subscriptions"],
        "name": "Finance Assistant",
        "role": "Revenue, expenses, P&L, cash flow, overdue invoices & MRR analysis",
        "required_permission": "finance:read",
        "write_permission": "finance:write",
        "tools": ["query_pnl", "query_overdue_invoices", "query_subscriptions"],
    },
    "analyst": {
        "id": "analyst",
        "category": "Analytics",
        "status": "active_db_grounded",
        "capabilities": ["executive_summary", "kpi_synthesis", "conversion_metrics"],
        "record_types": ["customers", "leads", "projects", "support_tickets"],
        "name": "Business Analyst",
        "role": "Cross-module KPI synthesis, executive briefings & trend summaries",
        "required_permission": "analytics:read",
        "write_permission": "analytics:read",
        "tools": ["executive_summary", "conversion_metrics"],
    },
    "support": {
        "id": "support",
        "category": "Support",
        "status": "active_db_grounded",
        "capabilities": ["ticket_triage", "reply_drafting", "sla_tracking"],
        "record_types": ["support_tickets"],
        "name": "Customer Support Agent",
        "role": "Ticket triage, SLA prioritization & customer reply drafting",
        "required_permission": "support:read",
        "write_permission": "support:write",
        "tools": ["query_open_tickets", "draft_ticket_reply"],
    },
    "project": {
        "id": "project",
        "category": "Operations",
        "status": "active_db_grounded",
        "capabilities": ["project_tracking", "task_creation", "deadline_monitoring"],
        "record_types": ["projects", "tasks"],
        "name": "Project Management Assistant",
        "role": "Project progress tracking, overdue tasks & automated task creation",
        "required_permission": "projects:read",
        "write_permission": "projects:write",
        "tools": ["query_projects", "query_tasks", "create_task"],
    },
}


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


def _is_paid_model(model_name: str) -> bool:
    return not model_name.strip().lower().endswith(":free")


def get_ai_provider_status() -> dict[str, Any]:
    raw_provider = _env("NEXORA_AI_PROVIDER", "local_grounded").lower()
    api_key = _env("NEXORA_AI_API_KEY")
    base_url = _env("NEXORA_AI_BASE_URL", DEFAULT_OPENROUTER_BASE_URL).rstrip("/") or DEFAULT_OPENROUTER_BASE_URL
    model = _env("NEXORA_AI_MODEL", DEFAULT_OPENROUTER_MODEL if raw_provider == "openrouter" else "nexora-grounded-db-v6")
    allow_paid = _env("NEXORA_AI_ALLOW_PAID_MODELS", "false").lower() in ("1", "true", "yes")
    try:
        daily_limit = max(1, int(_env("NEXORA_AI_DAILY_LIMIT_PER_ORG", "40")))
    except ValueError:
        daily_limit = 40

    external_requested = raw_provider == "openrouter" and bool(api_key)
    paid_blocked = external_requested and _is_paid_model(model) and not allow_paid
    external_active = external_requested and not paid_blocked

    if external_active:
        note = (
            f"Connected to OpenRouter ({model}). Only minimized, non-PII workspace summaries are sent externally. "
            "If OpenRouter is rate-limited or unavailable, NEXORA automatically falls back to local DB-grounded mode."
        )
        disclosure = (
            "External AI processing notice: Your prompt and minimized, non-PII workspace metrics are sent to "
            f"OpenRouter ({model}) to generate advisory suggestions. Passwords, emails, phone numbers, and secrets are never sent."
        )
    elif paid_blocked:
        note = (
            f"Configured model '{model}' is a paid route, but NEXORA_AI_ALLOW_PAID_MODELS is false. "
            "Running in safe local DB-grounded mode so no paid credits are spent unexpectedly. "
            "Use a ':free' model or set NEXORA_AI_ALLOW_PAID_MODELS=true after reviewing OpenRouter pricing."
        )
        disclosure = "Local DB-grounded mode active (no data sent to external AI providers)."
    else:
        note = (
            "Running in local DB-grounded mode (no external AI key configured). "
            "Set NEXORA_AI_PROVIDER=openrouter, NEXORA_AI_API_KEY, and NEXORA_AI_MODEL in Render secrets to enable OpenRouter."
        )
        disclosure = "Local DB-grounded mode active (no data sent to external AI providers)."

    return {
        "provider": "openrouter" if external_active else "local_grounded",
        "external_llm_configured": external_active,
        "base_url": base_url if external_active else "",
        "model": model if external_active else "nexora-grounded-db-v6",
        "paid_model_guard_triggered": paid_blocked,
        "allow_paid_models": allow_paid,
        "daily_limit_per_org": daily_limit,
        "external_processing_disclosure": disclosure,
        "note": note,
    }


def _minimize_for_external_llm(real_data: dict[str, Any]) -> dict[str, Any]:
    """Strip PII fields (email, phone, notes, tokens) before sending workspace context to OpenRouter."""
    blocked_keys = {"email", "phone", "password", "password_hash", "token", "secret", "notes", "assignee_email", "ip_address"}

    def _clean(val: Any) -> Any:
        if isinstance(val, dict):
            return {k: _clean(v) for k, v in val.items() if k.lower() not in blocked_keys}
        if isinstance(val, list):
            return [_clean(item) for item in val[:5]]
        if isinstance(val, str):
            return val[:120]
        return val

    return _clean(real_data)


def _check_daily_org_quota(conn, org_id: int, daily_limit: int) -> bool:
    today_prefix = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM ai_usage_logs WHERE org_id = ? AND provider = 'openrouter' AND fallback_used = 0 AND created_at LIKE ?",
            (org_id, f"{today_prefix}%"),
        ).fetchone()
        return int(row["c"]) < daily_limit
    except Exception:
        return True


def _log_ai_usage(
    conn,
    org_id: int,
    user_id: int,
    agent_id: str,
    provider: str,
    model: str,
    status: str,
    fallback_used: bool,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    utc_now_fn=None,
) -> None:
    try:
        ts = utc_now_fn() if utc_now_fn else datetime.datetime.now(datetime.timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO ai_usage_logs
               (org_id, user_id, agent_id, provider, model, status, fallback_used, prompt_tokens, completion_tokens, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (org_id, user_id, agent_id, provider, model, status, 1 if fallback_used else 0, prompt_tokens, completion_tokens, ts),
        )
    except Exception:
        pass


def _call_openrouter(
    spec: dict[str, Any],
    prompt: str,
    minimized_data: dict[str, Any],
    provider_status: dict[str, Any],
) -> tuple[dict[str, Any] | None, str, dict[str, int]]:
    """Call OpenRouter Chat Completions API. Returns (parsed_result_or_none, status_code_reason, token_usage)."""
    api_key = _env("NEXORA_AI_API_KEY")
    base_url = provider_status["base_url"] or DEFAULT_OPENROUTER_BASE_URL
    model = provider_status["model"]
    url = f"{base_url}/chat/completions"
    public_url = _env("NEXORA_PUBLIC_URL", "https://nexora-os-qqx5.onrender.com")

    system_prompt = (
        f"You are the {spec['name']} inside NEXORA OS. "
        "CRITICAL GROUNDING RULES:\n"
        "1. Only reference numbers and records explicitly present in VERIFIED_DB_FACTS.\n"
        "2. Never invent customers, invoices, amounts, dates, or IDs.\n"
        "3. Return ONLY valid JSON with keys: "
        '{"summary": "<1-3 sentence grounded answer>", "suggestions": ["<actionable suggestion 1>", "<suggestion 2>"]}.'
    )
    user_content = (
        f"USER_PROMPT: {prompt[:600]}\n\n"
        f"VERIFIED_DB_FACTS: {json.dumps(minimized_data, default=str)}"
    )
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": public_url,
        "X-Title": "NEXORA OS",
        "X-OpenRouter-App-Visibility": "hidden",
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        "temperature": 0.2,
        "max_tokens": 350,
    }

    timeout = float(_env("NEXORA_AI_TIMEOUT_SECONDS", "20") or "20")
    if _HTTP_POST_OVERRIDE is not None:
        status_code, data = _HTTP_POST_OVERRIDE(url, headers, payload, timeout)
    else:
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(url, headers=headers, json=payload)
                status_code = resp.status_code
                try:
                    data = resp.json()
                except Exception:
                    return None, "malformed_json_response", {}
        except httpx.TimeoutException:
            return None, "provider_timeout", {}
        except Exception:
            return None, "provider_network_error", {}

    if status_code == 429:
        return None, "provider_rate_limited", {}
    if status_code in (402, 403):
        return None, "provider_credit_or_budget_limit", {}
    if status_code != 200 or not isinstance(data, dict):
        return None, f"provider_http_{status_code}", {}

    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return None, "malformed_choices", {}
    content = (choices[0].get("message") or {}).get("content")
    if not isinstance(content, str) or not content.strip():
        return None, "empty_model_content", {}

    usage_raw = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    usage = {
        "prompt_tokens": int(usage_raw.get("prompt_tokens") or 0),
        "completion_tokens": int(usage_raw.get("completion_tokens") or 0),
    }

    # Parse JSON block safely (strip optional ```json fences)
    cleaned = content.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()
    try:
        parsed = json.loads(cleaned)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("summary"), str):
            return None, "malformed_structured_output", usage
        suggestions = parsed.get("suggestions")
        if not isinstance(suggestions, list):
            suggestions = []
        suggestions_clean = [str(s).strip()[:300] for s in suggestions if str(s).strip()][:4]
        return {"summary": parsed["summary"].strip()[:800], "suggestions": suggestions_clean}, "ok", usage
    except Exception:
        # Reject unparseable / malformed structured output and fall back safely
        return None, "malformed_structured_output", usage


def run_agent(
    conn,
    org_id: int,
    user: dict[str, Any],
    agent_id: str,
    prompt: str,
    can_write: bool,
    utc_now_fn,
    *,
    confirm_action: bool = False,
    require_confirmation: bool = False,
) -> dict[str, Any]:
    spec = AGENTS_CATALOG[agent_id]
    q = prompt.lower().strip()
    real_data: dict[str, Any] = {}
    ai_suggestions: list[str] = []
    actions_taken: list[str] = []
    pending_confirmation: dict[str, Any] | None = None

    # Block destructive/financial write commands without explicit confirmation
    is_destructive_or_financial = any(w in q for w in ("delete", "remove", "drop", "cancel", "refund", "charge", "transfer"))
    if is_destructive_or_financial and not confirm_action:
        pending_confirmation = {
            "required": True,
            "action_type": "destructive_or_financial_blocked",
            "summary": "Destructive or financial actions cannot run automatically. Please perform or explicitly confirm this action.",
        }

    if agent_id == "sales":
        leads = conn.execute(
            "SELECT id, name, company, status, score, est_value FROM leads WHERE org_id = ? ORDER BY score DESC LIMIT 10",
            (org_id,),
        ).fetchall()
        customers = conn.execute("SELECT COUNT(*) AS c FROM customers WHERE org_id = ?", (org_id,)).fetchone()["c"]
        pipeline_val = sum(float(r["est_value"] or 0) for r in leads)
        real_data = {
            "total_customers": customers,
            "top_leads_count": len(leads),
            "pipeline_value": round(pipeline_val, 2),
            "top_leads": [dict(r) for r in leads[:5]],
        }
        if ("create" in q or "follow-up" in q or "follow up" in q) and "task" in q and can_write:
            title = f"Sales follow-up: {leads[0]['name']}" if leads else "Sales follow-up outreach"
            if require_confirmation and not confirm_action:
                pending_confirmation = {
                    "required": True,
                    "action_type": "create_task",
                    "summary": f"Create high-priority task '{title}' in your workspace?",
                }
            else:
                conn.execute(
                    "INSERT INTO tasks (org_id, title, assignee_email, priority, status, due_date, created_at) VALUES (?, ?, ?, 'high', 'todo', '', ?)",
                    (org_id, title, user["email"], utc_now_fn()),
                )
                conn.commit()
                actions_taken.append(f"Created task: {title}")
        if "proposal" in q:
            target = leads[0]["company"] or leads[0]["name"] if leads else "Prospective Client"
            ai_suggestions.append(f"Draft Proposal Outline for {target}: Scope -> Timeline (4 weeks) -> Milestone Billing -> Next Call.")
        else:
            ai_suggestions.append(
                "Prioritize leads with score >= 75 first and log every discovery call in CRM."
                if leads else "Your lead pipeline is currently empty. Add your first real lead or embed the public enquiry form."
            )
        reply = f"[Sales Agent] Verified DB: {customers} customer(s), {len(leads)} active lead(s) worth {pipeline_val:,.2f}."

    elif agent_id == "marketing":
        camps = conn.execute("SELECT id, name, channel, status, budget, leads_generated FROM campaigns WHERE org_id = ?", (org_id,)).fetchall()
        sources = conn.execute("SELECT source, COUNT(*) AS cnt FROM leads WHERE org_id = ? GROUP BY source", (org_id,)).fetchall()
        real_data = {
            "campaigns_count": len(camps),
            "campaigns": [dict(r) for r in camps[:5]],
            "lead_sources": {r["source"]: r["cnt"] for r in sources},
        }
        ai_suggestions.append("Double down on channels generating qualified leads; keep draft campaigns paused until copy is reviewed.")
        reply = f"[Marketing Agent] Verified DB: {len(camps)} campaign(s) tracked across {len(sources)} lead source(s)."

    elif agent_id == "finance":
        rev = conn.execute("SELECT COALESCE(SUM(amount), 0) AS s FROM financial_records WHERE org_id = ? AND UPPER(record_type) IN ('INCOME', 'REVENUE')", (org_id,)).fetchone()["s"]
        exp = conn.execute("SELECT COALESCE(SUM(amount), 0) AS s FROM financial_records WHERE org_id = ? AND UPPER(record_type) = 'EXPENSE'", (org_id,)).fetchone()["s"]
        overdue = conn.execute("SELECT id, invoice_number, amount, due_date FROM invoices WHERE org_id = ? AND status IN ('pending', 'overdue')", (org_id,)).fetchall()
        mrr = conn.execute("SELECT COALESCE(SUM(mrr), 0) AS s FROM subscriptions WHERE org_id = ? AND status = 'active'", (org_id,)).fetchone()["s"]
        real_data = {
            "actual_revenue": round(float(rev), 2),
            "actual_expenses": round(float(exp), 2),
            "actual_net_profit": round(float(rev) - float(exp), 2),
            "active_mrr": round(float(mrr), 2),
            "unpaid_invoices_count": len(overdue),
            "unpaid_invoices_total": round(sum(float(r["amount"]) for r in overdue), 2),
        }
        ai_suggestions.append(
            f"Follow up on {len(overdue)} pending/overdue invoice(s) to improve cash flow."
            if overdue else "No pending or overdue invoices found in database."
        )
        reply = f"[Finance Assistant] Actuals from DB — Revenue: {rev:,.2f}, Expenses: {exp:,.2f}, Net Profit: {rev - exp:,.2f}, Active MRR: {mrr:,.2f}."

    elif agent_id == "analyst":
        cust_c = conn.execute("SELECT COUNT(*) AS c FROM customers WHERE org_id = ?", (org_id,)).fetchone()["c"]
        lead_c = conn.execute("SELECT COUNT(*) AS c FROM leads WHERE org_id = ?", (org_id,)).fetchone()["c"]
        proj_c = conn.execute("SELECT COUNT(*) AS c FROM projects WHERE org_id = ? AND status = 'active'", (org_id,)).fetchone()["c"]
        tkt_c = conn.execute("SELECT COUNT(*) AS c FROM support_tickets WHERE org_id = ? AND status != 'resolved'", (org_id,)).fetchone()["c"]
        real_data = {
            "customers": cust_c,
            "leads": lead_c,
            "active_projects": proj_c,
            "open_tickets": tkt_c,
        }
        ai_suggestions.append("Review weekly conversion from leads to customers and keep open support tickets below 5 per active operator.")
        reply = f"[Business Analyst] Live Workspace Snapshot: {cust_c} customers, {lead_c} leads, {proj_c} active projects, {tkt_c} open tickets."

    elif agent_id == "support":
        tickets = conn.execute("SELECT id, subject, priority, status FROM support_tickets WHERE org_id = ? AND status != 'resolved' ORDER BY id DESC LIMIT 10", (org_id,)).fetchall()
        real_data = {
            "open_tickets_count": len(tickets),
            "open_tickets": [dict(r) for r in tickets[:5]],
        }
        if tickets:
            ai_suggestions.append(f"Suggested Reply Draft for Ticket #{tickets[0]['id']} ({tickets[0]['subject']}): Thank you for reaching out — our team has reviewed your issue and is updating you with next steps.")
        else:
            ai_suggestions.append("Inbox zero on support tickets. No open customer tickets require attention.")
        reply = f"[Customer Support Agent] Verified DB: {len(tickets)} open support ticket(s)."

    else:  # project
        projects = conn.execute("SELECT id, name, status, progress, deadline FROM projects WHERE org_id = ?", (org_id,)).fetchall()
        tasks = conn.execute("SELECT id, title, priority, status FROM tasks WHERE org_id = ? AND status != 'done'", (org_id,)).fetchall()
        real_data = {
            "projects_count": len(projects),
            "open_tasks_count": len(tasks),
            "projects": [dict(r) for r in projects[:5]],
            "open_tasks": [dict(r) for r in tasks[:5]],
        }
        if "create" in q and "task" in q and can_write:
            title = prompt.strip()[:120]
            if require_confirmation and not confirm_action:
                pending_confirmation = {
                    "required": True,
                    "action_type": "create_task",
                    "summary": f"Create medium-priority task '{title}' in your workspace?",
                }
            else:
                conn.execute(
                    "INSERT INTO tasks (org_id, title, assignee_email, priority, status, due_date, created_at) VALUES (?, ?, ?, 'medium', 'todo', '', ?)",
                    (org_id, title, user["email"], utc_now_fn()),
                )
                conn.commit()
                actions_taken.append(f"Created task: {title}")
        ai_suggestions.append("Break projects with progress < 30% into smaller weekly milestones with clear owners.")
        reply = f"[Project Management Assistant] Verified DB: {len(projects)} project(s), {len(tasks)} open task(s)."

    # Optional OpenRouter enrichment with strict guardrails & automatic local fallback
    provider_status = get_ai_provider_status()
    effective_provider = provider_status["provider"]
    effective_model = provider_status["model"]
    fallback_reason: str | None = None
    model_summary: str | None = None

    if provider_status["external_llm_configured"]:
        if not _check_daily_org_quota(conn, org_id, provider_status["daily_limit_per_org"]):
            effective_provider = "local_grounded"
            effective_model = "nexora-grounded-db-v6"
            fallback_reason = "daily_org_quota_reached"
            _log_ai_usage(conn, org_id, user["id"], agent_id, "openrouter", provider_status["model"], "quota_fallback", True, utc_now_fn=utc_now_fn)
        else:
            minimized = _minimize_for_external_llm(real_data)
            llm_out, reason, usage = _call_openrouter(spec, prompt, minimized, provider_status)
            if llm_out is not None:
                model_summary = llm_out["summary"]
                if llm_out["suggestions"]:
                    ai_suggestions = llm_out["suggestions"]
                _log_ai_usage(
                    conn, org_id, user["id"], agent_id, "openrouter", provider_status["model"], "ok", False,
                    prompt_tokens=usage.get("prompt_tokens", 0),
                    completion_tokens=usage.get("completion_tokens", 0),
                    utc_now_fn=utc_now_fn,
                )
            else:
                effective_provider = "local_grounded"
                effective_model = "nexora-grounded-db-v6"
                fallback_reason = reason
                _log_ai_usage(conn, org_id, user["id"], agent_id, "openrouter", provider_status["model"], reason, True, utc_now_fn=utc_now_fn)
    else:
        _log_ai_usage(conn, org_id, user["id"], agent_id, "local_grounded", "nexora-grounded-db-v6", "ok", False, utc_now_fn=utc_now_fn)

    if actions_taken:
        reply += " Actions executed: " + "; ".join(actions_taken) + "."

    records_used = [
        {"record_type": rt, "workspace_scoped": True}
        for rt in spec.get("record_types", [])
    ]
    return {
        "agent_id": agent_id,
        "agent_name": spec["name"],
        "reply": reply,
        "model_summary": model_summary,
        "real_data": real_data,
        "records_used": records_used,
        "ai_suggestions": ai_suggestions,
        "actions_taken": actions_taken,
        "pending_confirmation": pending_confirmation,
        "data_disclaimer": "real_data reflects verified database records; model_summary and ai_suggestions are advisory recommendations and should be verified before acting.",
        "external_processing_disclosure": provider_status["external_processing_disclosure"],
        "provider": effective_provider,
        "model": effective_model,
        "fallback_reason": fallback_reason,
    }
