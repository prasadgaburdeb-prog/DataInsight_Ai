# DataInsight AI — Production Deployment & Operations Runbook

This runbook covers container builds, HTTPS/TLS termination, secrets management, scaling beyond single-node SQLite, rate-limit and retention tuning, readiness monitoring, and database backup/restore procedures.

---

## 1. Container Images

### Backend (`backend/Dockerfile`)

Runs FastAPI (`uvicorn app.main:app`) on port `8000` as a non-root user (`appuser`) with a built-in container `HEALTHCHECK`:

```bash
docker build -t datainsight-backend:latest ./backend
docker run -d \
  --name datainsight-backend \
  --env-file /secure/path/backend.env \
  -p 127.0.0.1:8000:8000 \
  -v datainsight_data:/app/data \
  datainsight-backend:latest
```

### Frontend (`frontend/Dockerfile`)

Multi-stage build (`node:24-alpine` -> `nginx:1.27-alpine`) serving the static React bundle with SPA routing:

```bash
docker build \
  --build-arg VITE_API_BASE_URL="" \
  -t datainsight-frontend:latest \
  ./frontend
```

> **Note:** Leave `VITE_API_BASE_URL` empty when serving the SPA and `/api/` from the same HTTPS reverse proxy origin (recommended). Never pass API keys or secrets via `VITE_*` build arguments.

---

## 2. HTTPS / TLS Termination & Security Headers

Terminate TLS at a reverse proxy (Nginx, Caddy, ALB, or Cloud Load Balancer) in front of FastAPI and the static frontend bundle.

1. Start from [`nginx-https.conf.example`](./nginx-https.conf.example), which configures:
   - HTTP -> HTTPS permanent redirect (`301`)
   - TLS 1.2 and TLS 1.3 with modern cipher suites
   - `client_max_body_size 11M` (aligned just above `MAX_UPLOAD_SIZE_MB=10`)
   - Reverse proxying for `/api/` and `/health/` to FastAPI (`127.0.0.1:8000` or your internal service hostname)
   - Security headers (`Strict-Transport-Security`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`)
2. Set `ENABLE_HSTS=true` in the backend production environment so FastAPI emits `Strict-Transport-Security: max-age=31536000; includeSubDomains` directly on API responses.
3. Set `CORS_ORIGINS` strictly to your HTTPS origin(s) (for example, `https://analytics.example.com`). Wildcard `*` origins are rejected by the backend.

---

## 3. Environment & Secrets Management

- **Never commit `.env` files** or bake secrets into Docker images.
- Inject `GEMINI_API_KEY`, `DATABASE_URL`, and `ADMIN_USERNAMES` at runtime via your platform's secret manager (AWS Secrets Manager, GCP Secret Manager, Kubernetes Secrets, Vault, or host-restricted `0600` env files).
- **Log redaction:** The backend automatically installs `SecretRedactingFilter` on startup to scrub Bearer tokens, `AIza...` keys, passwords, `access_token`, and the live `GEMINI_API_KEY` value from application logs. Avoid enabling verbose HTTP request-body debug logging at the proxy layer.
- Rotate `GEMINI_API_KEY` on a regular schedule and immediately if exposure is suspected.

---

## 4. Multi-Worker Scaling (PostgreSQL & Object Storage)

The default SQLite + local disk (`./data/sessions`) configuration is intended for single-instance deployments. For horizontal scaling or multiple Uvicorn workers:

1. **Managed Relational Database:** Point `DATABASE_URL` to a managed PostgreSQL instance (for example, `postgresql+psycopg://user:pass@db-host:5432/datainsight`) with TLS enabled (`sslmode=require`), automated snapshots, and connection pooling.
2. **Isolated Shared Storage:** Mount a shared POSIX volume or migrate session DataFrame artifacts (`STORAGE_DIR`) to isolated object storage (such as S3 or GCS with per-prefix IAM scoping and server-side encryption) so any worker can serve any user session.
3. **Rate Limiting Across Replicas:** The built-in `SlidingWindowRateLimiter` is in-memory per process. When running multiple replicas, enforce complementary edge rate limits at Nginx/WAF/API Gateway or back rate limiting with a shared store (e.g., Redis).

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
| `RETENTION_SWEEP_INTERVAL_MINUTES` | `60` | Interval for the background lifespan task that purges expired sessions |
| `SESSION_RETENTION_HOURS` | `24` | Lifetime of uploaded dataset sessions before automatic purge |
| `AUTH_TOKEN_TTL_HOURS` | `24` | Bearer token expiration window |

---

## 6. Health & Readiness Monitoring

- **Liveness (`GET /`):** Returns `200 {"status": "ok"}` when the ASGI server is responsive. Used by container `HEALTHCHECK`.
- **Readiness (`GET /health/ready`):** Verifies:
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
