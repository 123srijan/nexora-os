# NEXORA OS v6.0 — Complete Redesign & UI/UX Architecture

## Multi-Surface SaaS Architecture
1. **Public Marketing Website (12 Pages)**: Home, About Us, Products, AI Solutions, Business Solutions, Features, Pricing, Industries, Contact (wired to `POST /api/public/contact`), Help Centre, Privacy Policy, Terms & Conditions. Zero fake testimonials, logos, or fabricated metrics.
2. **Animated Authentication Suite (5 Dedicated Pages)**: Obsidian glass Login (Remember Me, Show/Hide Password, Google OAuth status, Enforced 2FA Challenge), Split-Screen Registration (Confirm Password, Industry, Terms), Forgot Password, Email Verification, and 2FA Verification.
3. **9-Step Guided First-Time Onboarding**: Automatically launches after registration to configure workspace, theme/accent, language (`EN / हिंदी`), modules, team, and first real customer.
4. **Private Authenticated Workspace (12 Navigation Groups / 44 Module Views)**: Backend-enforced `/app` route gate; customizable dashboard widgets, Kanban project board, Central AI Command Centre with sensitive-action confirmation, multi-organisation switcher, and `Ctrl+K` universal command palette.
