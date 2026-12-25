NEXORA OS v6.0
A unified business operating system for growing teams
NEXORA OS brings customer management, projects, finance, support, and AI tools together in one workspace.

Visit the live application
Platform overview
- Public website: 12 pages introducing the product and its features.
- Authentication: 5 account and sign-in pages.
- Onboarding: Guided setup across 9 steps.
- Customer workspace: 12 navigation groups with 44 views.
Technology and capabilities
- Backend: FastAPI with PostgreSQL for production. Production requires DATABASE_URL and does not silently fall back to SQLite.
- Data and access: Versioned database migrations, multi-organization workspaces, and five-tier role-based access control.
- Security: Enforced two-factor authentication and account security controls.
- AI and collaboration: Six specialized AI agents and real-time updates using WebSockets.
- Progressive Web App: Installable PWA support for a more app-like experience.
Deployment
NEXORA OS includes deployment configurations for Render and Oracle Cloud Always Free, including Docker Compose and Caddy setup files.
