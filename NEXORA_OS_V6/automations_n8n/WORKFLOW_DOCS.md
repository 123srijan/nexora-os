# n8n Automation Workflows — Documentation

All 3 workflows are packaged as standard n8n JSON exports (`active: false` by default so nothing runs or messages anyone automatically):
1. `01_lead_intake_and_qualification.json` — Receives webhook enquiries, scores Hot/Warm/Cold, logs to Google Sheets, alerts owner for Hot leads.
2. `02_followup_reminder_engine.json` — Checks every 2 hours for `NEW` uncontacted leads and sends internal staff reminders.
3. `03_daily_owner_mis_report.json` — Pulls daily metrics from LeadPulse Lite `/api/analytics/summary` at 8 PM IST and sends a clean owner digest.

**How to Import (₹0 Cost):**
1. Install n8n Community Edition locally (`npx n8n` or Docker).
2. Open `http://localhost:5678` -> Workflows -> Import from File -> select any `.json` file above.
3. Connect your own Google Sheets / SMTP / Gemini API credentials and test with sample payloads before activating.
