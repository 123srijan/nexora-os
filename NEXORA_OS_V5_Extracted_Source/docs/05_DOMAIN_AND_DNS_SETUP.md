# Domain Registrar Recommendation & DNS Setup Guide

> **Status:** `pravyasystems.com` returned 0 indexed pages on Google Search (Dec 2026), but you MUST check live registrar availability before purchasing. **Do not assume availability without checking a registrar.**

## 1. Recommended Registrars (Dec 2026 Verified Pricing)
- **Cloudflare Registrar (Recommended):** At-cost wholesale `.com` pricing (**~$11.17/year** renewal, zero markup, free DNS & WHOIS privacy).
- **Namecheap (Alternative):** ~$12.28 first year, renews higher at ~$20.18/year.
- *Note:* Oracle Cloud Infrastructure provides DNS hosting, NOT public domain registration. Buy the domain at Cloudflare Registrar, then point DNS A records to your OCI VM public IP.

## 2. Exact DNS Records to Configure (Once Domain & OCI IP Are Approved)
| Type | Name / Host | Value | Proxy / TTL |
| :--- | :--- | :--- | :--- |
| `A` | `@` (`pravyasystems.com`) | `<YOUR_OCI_PUBLIC_IP>` | DNS Only (for Caddy SSL) / Auto |
| `CNAME` | `www` | `pravyasystems.com` | DNS Only / Auto |
| `A` | `app` (`app.pravyasystems.com`) | `<YOUR_OCI_PUBLIC_IP>` | DNS Only / Auto |
| `A` | `admin` (`admin.pravyasystems.com`) | `<YOUR_OCI_PUBLIC_IP>` | DNS Only / Auto |
