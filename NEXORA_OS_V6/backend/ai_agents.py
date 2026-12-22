"""NEXORA OS v5.0 Multi-Agent Intelligence Engine (6 Specialized Agents).
Strictly separates real database facts from AI-generated advisory suggestions.
"""
from __future__ import annotations

import os
from typing import Any

AGENTS_CATALOG: dict[str, dict[str, Any]] = {
    "sales": {
        "id": "sales",
        "category": "Revenue",
        "status": "active_db_grounded",
        "capabilities": ["lead_scoring", "pipeline_summary", "proposal_drafting", "task_creation"],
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
        "name": "Project Management Assistant",
        "role": "Project progress tracking, overdue tasks & automated task creation",
        "required_permission": "projects:read",
        "write_permission": "projects:write",
        "tools": ["query_projects", "query_tasks", "create_task"],
    },
}


def get_ai_provider_status() -> dict[str, Any]:
    provider = os.environ.get("NEXORA_AI_PROVIDER", "local_grounded")
    has_key = bool(os.environ.get("NEXORA_AI_API_KEY"))
    return {
        "provider": provider if has_key else "local_grounded",
        "external_llm_configured": has_key,
        "model": os.environ.get("NEXORA_AI_MODEL", "nexora-grounded-db-v5"),
        "note": "No API keys are hardcoded. Set NEXORA_AI_PROVIDER and NEXORA_AI_API_KEY in environment to connect an external LLM.",
    }


def run_agent(
    conn,
    org_id: int,
    user: dict[str, Any],
    agent_id: str,
    prompt: str,
    can_write: bool,
    utc_now_fn,
) -> dict[str, Any]:
    spec = AGENTS_CATALOG[agent_id]
    q = prompt.lower().strip()
    real_data: dict[str, Any] = {}
    ai_suggestions: list[str] = []
    actions_taken: list[str] = []

    if agent_id == "sales":
        leads = conn.execute("SELECT id, name, company, status, score, est_value FROM leads WHERE org_id = ? ORDER BY score DESC LIMIT 10", (org_id,)).fetchall()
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
            conn.execute(
                "INSERT INTO tasks (org_id, title, assignee_email, priority, status, due_date, created_at) VALUES (?, ?, ?, 'medium', 'todo', '', ?)",
                (org_id, title, user["email"], utc_now_fn()),
            )
            conn.commit()
            actions_taken.append(f"Created task: {title}")
        ai_suggestions.append("Break projects with progress < 30% into smaller weekly milestones with clear owners.")
        reply = f"[Project Management Assistant] Verified DB: {len(projects)} project(s), {len(tasks)} open task(s)."

    if actions_taken:
        reply += " Actions executed: " + "; ".join(actions_taken) + "."

    return {
        "agent_id": agent_id,
        "agent_name": spec["name"],
        "reply": reply,
        "real_data": real_data,
        "ai_suggestions": ai_suggestions,
        "actions_taken": actions_taken,
        "data_disclaimer": "real_data reflects verified database records; ai_suggestions are advisory recommendations.",
        "provider": get_ai_provider_status()["provider"],
    }
