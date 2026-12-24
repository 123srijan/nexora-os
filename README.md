### NEXORA OS v6.0

[Visit the live NEXORA OS website](https://nexora-os-qqx5.onrender.com/)

A SaaS business operating system designed to bring customer management, projects, finance, support, and AI tools into one workspace.

**Product experience**
- 12-page public website and a five-page animated authentication suite
- Guided nine-step onboarding
- Authenticated customer workspace with 12 navigation groups and 44 views

**Platform**
- FastAPI backend with PostgreSQL configured through `DATABASE_URL`
- Three versioned database migrations
- Multi-organization switching and five-tier role-based access control
- Enforced two-factor authentication
- Six specialized AI agents, WebSockets, and PWA support

**Deployment**
- Render configuration in `render.yaml`
- Oracle Cloud deployment files in `infra/docker-compose.yml` and `Caddyfile`
