# DataInsight AI — Production Deployment & Operations Runbook

This runbook covers container builds, HTTPS/TLS termination, secrets management, scaling beyond single-node SQLite, rate-limit and retention tuning, readiness monitoring, and database backup/restore procedures.

---

## 1. Container Images & Docker Compose

### Quick Start with Docker Compose (Recommended)

Ensure `backend/.env` is configured (copied from `backend/.env.example` with a valid `GEMINI_API_KEY` and `GEMINI_MODEL`), then launch both services with a single command:

```bash
docker compose up --build -d
```

- **`backend` (`backend/Dockerfile`):** Runs FastAPI (`uvicorn app.main:app`) on port `8000` as non-root `appuser`, persists SQLite + session artifacts to the named volume `datainsight_data:/app/data`, and probes `GET /health/ready` for container health.
- **`frontend` (`frontend/Dockerfile`):** Builds the React + Vite SPA with `VITE_API_BASE_URL=""` (same-origin `/api/...`) and serves it via Nginx on `${FRONTEND_PORT:-8080}` with security headers and reverse proxying for `/api/` and `/health/` to `http://backend:8000`.
- Both `backend/.dockerignore` and `frontend/.dockerignore` exclude local `.env` files, `.venv/`, `node_modules/`, `dist/`, tests, and local runtime data from build contexts.

### PostgreSQL Overlay (Multi-Worker Ready)

To run with PostgreSQL 16 instead of SQLite, combine `docker-compose.yml` with `docker-compose.postgres.yml` (set a strong `POSTGRES_PASSWORD` in your shell or deployment environment):

```bash
POSTGRES_PASSWORD="replace-with-strong-password" \
  docker compose -f docker-compose.yml -f docker-compose.postgres.yml up --build -d
```

This adds a `postgres:16-alpine` service with persistent `datainsight_pgdata` storage and wires `DATABASE_URL` into `backend` once PostgreSQL passes `pg_isready`.

### Standalone Container Builds

#### Backend (`backend/Dockerfile`)

Runs FastAPI (`uvicorn app.main:app`) on port `8000` as a non-root user (`appuser`) with a built-in `/health/ready` container `HEALTHCHECK`:

```bash
docker build -t datainsight-backend:latest ./backend
docker run -d \
  --name datainsight-backend \
  --env-file /secure/path/backend.env \
  -p 127.0.0.1:8000:8000 \
  -v datainsight_data:/app/data \
  datainsight-backend:latest
```

#### Frontend (`frontend/Dockerfile`)

Multi-stage build (`node:24-alpine` -> `nginx:1.27-alpine`) serving the static React bundle with SPA routing, security headers, and `/api/` + `/health/` reverse proxying:

```bash
docker build \
  --build-arg VITE_API_BASE_URL="" \
  -t datainsight-frontend:latest \
  ./frontend
```

> **Note:** Leave `VITE_API_BASE_URL` empty when serving the SPA and `/api/` from the same origin (Docker Compose or HTTPS reverse proxy). Never pass API keys or secrets via `VITE_*` build arguments.

---

## 2. HTTPS / TLS Termination & Security Headers

Terminate TLS at a reverse proxy (Nginx, Caddy, ALB, or Cloud Load Balancer) in front of FastAPI and the static frontend bundle.

1. Start from [`nginx-https.conf.example`](./nginx-https.conf.example), which configures:
   - HTTP -> HTTPS permanent redirect (`301`)
   - TLS 1.2 and TLS 1.3 with modern cipher suites
   - `client_max_body_size 11M` (aligned just above `MAX_UPLOAD_SIZE_MB=10`)
   - Reverse proxying for `/api/` and `/health/` to FastAPI (`127.0.0.1:8000` or your internal service hostname)
   - Security headers (`Strict-Transport-Security`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`)
2. Set `ENABLE_HSTS=true` and `COOKIE_SECURE=true` in the backend production environment so FastAPI emits `Strict-Transport-Security: max-age=31536000; includeSubDomains` and marks the `HttpOnly` `datainsight_session` cookie with the `Secure` flag (required for HTTPS).
3. Set `TRUST_PROXY_HEADERS=true` when FastAPI runs behind a trusted reverse proxy (Nginx, Caddy, ALB, or Cloudflare) so per-IP rate limiting extracts the real client IP from `X-Forwarded-For` instead of the proxy loopback address. Leave `TRUST_PROXY_HEADERS=false` when exposing FastAPI directly without a trusted proxy.
4. Set `CORS_ORIGINS` strictly to your HTTPS origin(s) (for example, `https://analytics.example.com`). Wildcard `*` origins are rejected by the backend. Because browser sessions use `HttpOnly` cookies with `credentials: 'include'`, `CORS_ORIGINS` must match the exact frontend origin when frontend and backend are on different origins.

---

## 3. Environment & Secrets Management

- **Never commit `.env` files** or bake secrets into Docker images.
- Inject `GEMINI_API_KEY`, `DATABASE_URL`, and `ADMIN_USERNAMES` at runtime via your platform's secret manager (AWS Secrets Manager, GCP Secret Manager, Kubernetes Secrets, Vault, or host-restricted `0600` env files).
- **Log redaction:** The backend automatically installs `SecretRedactingFilter` on startup to scrub Bearer tokens, `AIza...` keys, passwords, `access_token`, and the live `GEMINI_API_KEY` value from application logs. Avoid enabling verbose HTTP request-body debug logging at the proxy layer.
- Rotate `GEMINI_API_KEY` on a regular schedule and immediately if exposure is suspected.

---

## 4. Multi-Worker Scaling (PostgreSQL & Object Storage)

The default SQLite + local disk (`./data/sessions`) configuration is intended for single-instance deployments. For horizontal scaling or multiple Uvicorn workers:

1. **Managed Relational Database:** Point `DATABASE_URL` to a managed PostgreSQL instance (for example, `postgresql+psycopg://user:pass@db-host:5432/datainsight`) with TLS enabled (`sslmode=require`), automated snapshots, and connection pooling (`pool_pre_ping=True` is enabled automatically for PostgreSQL). You can also test locally with `docker compose -f docker-compose.yml -f docker-compose.postgres.yml up --build -d`.
2. **Isolated Shared Storage:** Mount a shared POSIX volume or migrate session DataFrame artifacts (`STORAGE_DIR`) to isolated object storage (such as S3 or GCS with per-prefix IAM scoping and server-side encryption) so any worker can serve any user session.
3. **Rate Limiting Across Replicas:** Production deployments persist rate-limit windows in SQLAlchemy (`rate_limit_events`), providing multi-worker consistency on PostgreSQL without requiring Redis. Enforce complementary edge rate limits at Nginx/WAF/API Gateway for volumetric DDoS protection.

---

## 5. Rate-Limit & Retention Tuning

Configure production thresholds in `backend/.env` (or environment variables):

| Variable | Default | Purpose |
|---|---|---|
| `RATE_LIMIT_ENABLED` | `true` | Enables/disables per-IP and per-user sliding-window rate limits (`429` + `Retry-After` + `rate_limit_exceeded` audit event) |
| `RATE_LIMIT_AUTH_PER_MIN` | `10` | Max `/api/auth/login` and `/api/auth/register` attempts per client IP per minute |
| `RATE_LIMIT_UPLOAD_PER_HOUR` | `20` | Max `/api/upload` requests per user (or IP) per hour |
| `RATE_LIMIT_CHAT_PER_MIN` | `15` | Max `/api/chat` requests per user (or IP) per minute |
| `RATE_LIMIT_EXPORT_PER_MIN` | `10` | Max CSV/XLSX export and PDF report requests per user (or IP) per minute |
| `ENABLE_HSTS` | `false` | Set `true` behind HTTPS to emit `Strict-Transport-Security` |
| `COOKIE_SECURE` | `false` | Set `true` in production HTTPS so the `HttpOnly` `datainsight_session` cookie is only sent over TLS |
| `TRUST_PROXY_HEADERS` | `false` | Set `true` behind a trusted reverse proxy so rate limiting reads the leftmost client IP from `X-Forwarded-For` |
| `RETENTION_SWEEP_INTERVAL_MINUTES` | `60` | Interval for the background lifespan task that purges expired sessions |
| `SESSION_RETENTION_HOURS` | `24` | Lifetime of uploaded dataset sessions before automatic purge |
| `AUTH_TOKEN_TTL_HOURS` | `24` | Session cookie and Bearer token expiration window |

---

## 6. Health & Readiness Monitoring

- **Liveness (`GET /`):** Returns `200 {"status": "ok"}` when the ASGI server is responsive.
- **Readiness (`GET /health/ready`):** Used by container `HEALTHCHECK` and Docker Compose `depends_on: condition: service_healthy`. Verifies:
  1. Database connectivity (`SELECT 1`)
  2. Writable `STORAGE_DIR`
  3. Boolean `gemini_configured` status (never exposes `GEMINI_API_KEY`)
  Returns HTTP `200` when healthy and HTTP `503` if database or storage checks fail. Point load-balancer readiness probes and uptime monitors at `GET /health/ready`.

---

## 7. SQLite Backup & Restore Procedure

For single-node SQLite deployments, use `backend/scripts/backup_db.py`, which performs a safe online backup using Python's `sqlite3.Connection.backup()` API and prunes old snapshots automatically.

### Manual Backup

```bash
python backend/scripts/backup_db.py \
  --source backend/data/datainsight.db \
  --dest backend/data/backups \
  --keep 7
```

Backups are written as `datainsight_backup_YYYYMMDDTHHMMSSZ.db` (UTC). The script exits `0` on success and non-zero with a clear error message if the source database is missing.

### Scheduled Backups

- **Linux (`cron`):** Run daily at 02:00 UTC:
  ```cron
  0 2 * * * /app/.venv/bin/python /app/scripts/backup_db.py --source /app/data/datainsight.db --dest /app/data/backups --keep 14 >> /var/log/datainsight-backup.log 2>&1
  ```
- **Windows (Task Scheduler):** Schedule `backend\.venv\Scripts\python.exe` with arguments `backend\scripts\backup_db.py --keep 14`.
- Copy the backup directory off-host (e.g., encrypted object storage) for disaster recovery.

### Restore Procedure

1. Stop the backend service so no active writes occur during restoration.
2. Preserve the existing database file (if present) as a safety copy:
   ```bash
   cp backend/data/datainsight.db backend/data/datainsight.db.pre-restore
   ```
3. Copy the chosen verified backup into place:
   ```bash
   cp backend/data/backups/datainsight_backup_20261211T020000Z.db backend/data/datainsight.db
   ```
4. Verify SQLite integrity before starting the service:
   ```bash
   python -c "import sqlite3; c = sqlite3.connect('backend/data/datainsight.db'); print(c.execute('PRAGMA integrity_check;').fetchall()); c.close()"
   ```
   Expected output: `[('ok',)]`.
5. Start the backend service and verify `GET /health/ready` returns HTTP `200`.
