# Find Ship — Team Fleet Web

Find Ship is a team-based fleet management web app focused on Northeast Asia. It supports team registration, JWT login, team member creation, a team-scoped vessel list, manual vessel registration, a Leaflet map, vessel details, and a local vessel catalogue search.

## Important data limitation

**This release does not include live AIS data or a worldwide vessel catalogue.** Search only finds vessels already in the Find Ship database. Map positions come from manually entered coordinates or clearly labelled demo seed data. Never use demo/manual positions for navigation, collision avoidance, or safety decisions.

A free global AIS feed cannot be assumed to exist with unrestricted commercial use, stable coverage, or redistribution rights. AISHub access is conditional on receiver/data-sharing eligibility and its terms. Before enabling a provider, obtain permission, confirm the API terms, coverage, update limits, retention and redistribution rights. Keep provider credentials on the server. The `AIS_PROVIDER=demo` mode intentionally reports that live tracking is unavailable. The provider integration must be completed and tested against an authorized feed before claiming live service. An upstream adapter can submit normalized observations to `POST /api/ingest/ais` using the `X-Ingest-Token` header. Set a unique `AIS_INGEST_TOKEN` in the server environment; never expose it in browser code. Payload shape: `{"items":[{"mmsi":"440123456","name":"VESSEL NAME","lat":35.1,"lon":129.1,"sog":12.3,"cog":45,"observed_at":"2026-12-02T04:00:00Z"}]}`. This endpoint is an ingestion interface, not an AIS source: you still need a permitted upstream feed/receiver and a connector that forwards its messages.

## Easiest local run (Windows)

1. Install Python 3.11 or newer.
2. Extract this ZIP to a folder such as `C:\FindShip`.
3. Open the folder in File Explorer, click the address bar, type `cmd`, and press Enter.
4. Run:

```bat
py -m venv .venv
.venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
copy .env.example .env
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

5. Open http://127.0.0.1:8000
6. Create your team and administrator account. Use a unique password with at least 10 characters.
7. Click **예시 선박 5척 불러오기** to test the map. These are illustrative sample positions, not live vessels.

Stop the local server with `Ctrl+C`. The local SQLite database is `findship.db` in the project folder.

## Internet deployment (Render Blueprint)

The included `render.yaml` describes a Docker web service and a persistent PostgreSQL database in the Singapore region.

1. Create a GitHub account if you do not already have one.
2. Create a **private** GitHub repository named `find-ship`.
3. Upload the extracted project files to that repository (do not upload `.env`, passwords, API keys, or database files).
4. Create a Render account and connect GitHub.
5. In Render, choose **New → Blueprint**, select the `find-ship` repository, review the services and database, then approve creation.
6. Wait for the web service to become **Live**. Open its `https://...onrender.com` address.
7. Register your team administrator account. Add team members from the **팀원 관리** panel.

**Hosting is not guaranteed to be free.** Render may charge for the always-on web service and persistent database; review the current price shown in your own account before approving deployment. Do not select an ephemeral filesystem for the database. The Singapore region is selected as a practical starting point for users in Korea, not a guarantee of latency.

## Docker Compose alternative

```bash
cp .env.example .env
# Set JWT_SECRET and POSTGRES_PASSWORD to unique random values before starting.
# Example values must not be reused in production.
docker compose up --build -d
```

Open http://localhost:8000. PostgreSQL data persists in the named Docker volume.

## Team usage

- First registration creates a team and its administrator.
- The administrator signs in and uses **팀원 관리** to create member accounts.
- Give each teammate their login email and a temporary password through a secure channel. They should change it after first login (a self-service password change flow is not included yet).
- Team members see only their team's Fleet entries. Vessel master records are shared by MMSI.

## Included API

- `POST /api/auth/register` — create a team and first admin
- `POST /api/auth/login` — login and receive JWT
- `GET /api/me` — current account/team
- `GET /api/team/members` — list team members
- `POST /api/team/members` — admin creates a member
- `GET /api/fleet` — current team's fleet
- `POST /api/fleet` — add a vessel (MMSI required; optional manual position)
- `PATCH /api/fleet/{mmsi}/nickname` — update team-specific nickname
- `DELETE /api/fleet/{mmsi}` — remove from current team's fleet
- `GET /api/vessels/search?q=` — search local vessel catalogue only
- `GET /api/vessels/{mmsi}` — vessel detail
- `GET /api/vessels/{mmsi}/track` — stored positions
- `GET /api/map/positions` — current team's map positions
- `GET /api/provider/status` — AIS provider readiness
- `POST /api/ingest/ais` — authenticated normalized AIS batch ingestion (requires `AIS_INGEST_TOKEN`)
- `POST /api/admin/demo-seed` — add illustrative demo ships
- `GET /api/health` — health check

API docs: `/docs`.

## Configuration

See `.env.example`. In production, set `APP_ENV=production`, use a unique `JWT_SECRET` with at least 32 characters, use PostgreSQL, and serve only over HTTPS. Never commit `.env` or credentials.

## Before calling it production-ready

This is a deployable MVP, not a safety-certified maritime product or fully audited SaaS. Before real operational use, complete: authorized live AIS provider adapter/worker, global vessel catalogue ingestion, email verification and password reset, password-change flow, rate limiting, audit logs, stricter registration controls, database migrations, automated backups and restore tests, monitoring/alerts, security review, and provider licensing review. Add PostGIS geometry/indexes and retention controls when scale requires them.

## Tests

```bash
pip install -r requirements.txt
pip install pytest
pytest -q
```
