# DataInsight AI

**LLM-powered Data Analyst Agent** built with **Python + FastAPI + SQLAlchemy (SQLite) + Google Gemini API (`google-genai`) + Pandas + React + Vite**.

Sign in, upload a CSV or XLSX dataset, reopen or delete saved sessions, inspect deterministic data profiles and cleaning previews, export PDF reports, and ask natural-language questions answered using allowlisted Pandas analytics tools. Gemini orchestrates tool selection and explanation; Pandas computes every number deterministically.

---

## Architecture

```
React + Vite UI (Auth, Saved Sessions, Activity/Audit Viewer, Overview, Clean Data & CSV/XLSX Export, PDF Export, Chat & Plotly Charts)
  └─► FastAPI API (/api/auth/*, /api/sessions, /api/audit-logs, /api/admin/*, /api/upload, /api/dataset/{session_id}*, /api/chat)
        ├─► Auth, Roles & Ownership Layer (PBKDF2-HMAC-SHA256 passwords, hashed Bearer tokens, per-user isolation, optional admin role)
        ├─► Persistent Session Store (SQLite + SQLAlchemy metadata/versions/audit logs + Parquet/CSV artifacts)
        ├─► Safe CSV/XLSX Loader, Profiler & Cleaned Dataset Exporter (Pandas / openpyxl)
        ├─► Deterministic Cleaning Engine (preview / apply on copies only + bounded undo stack)
        ├─► PDF Report Generator (fpdf2: computed findings + validated chart PNGs + model explanations)
        └─► Gemini Agent (google-genai)
              └─► Allowlisted Deterministic Pandas Tools
                    ├── get_dataset_overview
                    ├── get_numeric_summary
                    ├── get_category_frequencies
                    ├── get_grouped_sum
                    └── generate_chart (Plotly: bar, line, scatter, histogram)
```

---

## Prerequisites

- **Python 3.11+** (verified on Python 3.14.4)
- **Node.js LTS** (verified on Node.js v24.21.0 / npm 11.19.0)
- A valid **Google Gemini API key** and available Gemini model ID (for live `/api/chat` calls)

---

## Setup & Environment Configuration

### 1. Backend Setup

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `backend/.env` and set your actual credentials and model ID:

```env
GEMINI_API_KEY=your_real_gemini_api_key
GEMINI_MODEL=your_available_gemini_model_id
MAX_UPLOAD_SIZE_MB=10
MAX_ROWS=500000
MAX_COLUMNS=100
MAX_TOOL_CALLS=5
GEMINI_TIMEOUT_SECONDS=30
CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
DATABASE_URL=sqlite:///./data/datainsight.db
STORAGE_DIR=./data/sessions
SESSION_RETENTION_HOURS=24
AUTH_TOKEN_TTL_HOURS=24
ADMIN_USERNAMES=
```

> **Never commit `backend/.env` to Git.** Both `.gitignore` and `backend/.gitignore` exclude `.env` files while keeping `.env.example` tracked.

### 2. Frontend Setup

```powershell
cd frontend
npm install
```

Optionally copy `frontend/.env.example` to `frontend/.env` to override `VITE_API_BASE_URL` (defaults to `http://localhost:8000`). **Never place API keys or secrets in `frontend/.env` or `VITE_*` variables.**

---

## Running Locally

### Start the Backend (Terminal 1)

```powershell
cd backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

### Start the Frontend (Terminal 2)

```powershell
cd frontend
npm run dev
```

Open `http://localhost:5173` in your browser. A sample dataset is included at `docs/sample_sales.csv`.

### Run with Docker Compose (Single-Command Stack)

With `backend/.env` configured, build and start both the FastAPI backend and the Nginx-backed React frontend:

```bash
docker compose up --build -d
```

Open `http://localhost:8080` (override with `FRONTEND_PORT`). To run with PostgreSQL 16 instead of SQLite:

```bash
POSTGRES_PASSWORD="replace-with-strong-password" \
  docker compose -f docker-compose.yml -f docker-compose.postgres.yml up --build -d
```

---

## API Usage

All dataset, session, cleaning, chat, PDF report, and audit-log endpoints require `Authorization: Bearer <token>` obtained from `/api/auth/register` or `/api/auth/login`.

| Method & Path | Input | Success Response |
|---|---|---|
| `GET /` | None | `{"status": "ok"}` |
| `GET /health/ready` | None | Readiness status (`200` when DB & storage checks pass, `503` if degraded; includes boolean `gemini_configured` without exposing secrets) |
| `POST /api/auth/register` | JSON `{"username", "password"}` (password min 8 chars) | `{"access_token", "token_type", "user"}` |
| `POST /api/auth/login` | JSON `{"username", "password"}` | `{"access_token", "token_type", "user"}` |
| `POST /api/auth/logout` | `Authorization: Bearer <token>` | Revokes active token |
| `GET /api/auth/me` | `Authorization: Bearer <token>` | Authenticated user profile |
| `GET /api/sessions` | `Authorization: Bearer <token>` | `{"sessions": [{session_id, filename, version_number, row_count, column_count, created_at, expires_at}]}` |
| `POST /api/upload` | `multipart/form-data` (`file`: `.csv` or `.xlsx`) | `{"session_id", "filename", "overview"}` |
| `GET /api/dataset/{session_id}` | Path parameter `session_id` | Dataset overview object (`404` if unknown, expired, or not owned by user) |
| `DELETE /api/dataset/{session_id}` | Path parameter `session_id` | Deletes persisted session metadata and stored DataFrame artifacts |
| `POST /api/chat` | JSON `{"session_id", "question"}` | `{"answer", "tool_summary", "charts"}` |
| `GET /api/dataset/{session_id}/quality` | Path parameter `session_id` | Data-quality report (missing values, duplicates, IQR outliers, inconsistent types) + version state |
| `POST /api/dataset/{session_id}/cleaning/preview` | JSON `{"operation", "column", "strategy", "fill_value"}` | Before/after preview metrics computed on a copy without mutating session state |
| `POST /api/dataset/{session_id}/cleaning/apply` | JSON `{"operation", "column", "strategy", "fill_value"}` | `{"overview", "quality", "message"}` after pushing previous state to undo stack |
| `POST /api/dataset/{session_id}/cleaning/undo` | Path parameter `session_id` | `{"overview", "quality", "message"}` restored to previous version (`400` if already Original) |
| `POST /api/dataset/{session_id}/cleaning/reset` | Path parameter `session_id` | `{"overview", "quality", "message"}` restored to the immutable original dataset |
| `GET /api/dataset/{session_id}/export?format=csv\|xlsx` | Path parameter `session_id`, query `format` (`csv` or `xlsx`) | Downloadable CSV (`text/csv`) or XLSX (`application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`) of the active dataset version |
| `POST /api/dataset/{session_id}/report/pdf` | JSON `{"messages": [{"question", "answer", "tool_summary", "chart_titles"}], "chart_images": [{"title", "png_base64"}]}` | `application/pdf` attachment with embedded validated chart PNGs (`Content-Disposition: attachment; filename="..._report.pdf"`) |
| `GET /api/audit-logs` | `Authorization: Bearer <token>` | `{"logs": [{id, action, session_id, status, detail, created_at}]}` for the signed-in user |
| `GET /api/admin/audit-logs?limit=100` | Admin `Authorization: Bearer <token>` | `{"logs": [{id, action, session_id, status, detail, created_at, username}]}` across all users (`403` for non-admins) |
| `GET /api/admin/users` | Admin `Authorization: Bearer <token>` | `{"users": [{id, username, role, session_count, created_at}]}` summary (`403` for non-admins) |
| `POST /api/admin/purge-expired` | Admin `Authorization: Bearer <token>` | `{"purged_sessions": <int>}` after purging expired sessions (`403` for non-admins) |

### Authentication, Persistent Sessions & Audit Logs (Phase 6D)

- **SQLite + SQLAlchemy persistence:** User accounts, hashed auth tokens, dataset session metadata, version history, and audit events are persisted in SQLite (`DATABASE_URL`, defaulting to `sqlite:///./data/datainsight.db`), while dataset snapshots are stored safely on disk under `STORAGE_DIR` (without `pickle`). Sessions survive backend restarts.
- **Authentication & per-user ownership:** Users sign up or sign in via `/api/auth/*`, which sets an `HttpOnly`, `SameSite=Lax` session cookie (`datainsight_session`, with `Secure` controlled by `COOKIE_SECURE=true` in HTTPS production) and also returns a Bearer token for API clients. The React UI never uses `localStorage` or `sessionStorage`, yet automatically restores signed-in sessions across browser page refreshes via `/api/auth/me` using the `HttpOnly` cookie. Every session route enforces ownership against the authenticated user; cross-user access attempts return `404` and record an `ownership_denied` audit entry.
- **Saved sessions & explicit deletion:** Authenticated users can list their active sessions (`GET /api/sessions`), reopen any saved session in the UI, or permanently delete a session and its stored files (`DELETE /api/dataset/{session_id}`).
- **Audit trail & Activity UI viewer:** Security and dataset lifecycle actions (authentication, uploads, cleaning steps, dataset exports, PDF exports, deletions, and ownership/admin denials) are recorded and inspectable via `GET /api/audit-logs` or directly in the UI by clicking **Activity** in the header (with Refresh and client-side action/text filtering).
- **Optional Admin role (`ADMIN_USERNAMES`):** Users default to `role="user"`. To grant administrator access to specific accounts, set `ADMIN_USERNAMES` in `backend/.env` as a comma-separated list of usernames (default empty). Admin users see an `Admin` badge and an **Admin** tab inside the **Activity** modal backed by `GET /api/admin/audit-logs`, `GET /api/admin/users`, and `POST /api/admin/purge-expired`. Non-admin requests to `/api/admin/*` return `403 FORBIDDEN` and record an `admin_access_denied` audit entry.
- **Retention & TTL controls:** Configure `SESSION_RETENTION_HOURS` to control automatic session expiration/cleanup and `AUTH_TOKEN_TTL_HOURS` to control Bearer token lifetime.

### Data Cleaning, Undo/Reset & Cleaned Dataset Export (Phase 6B + Export)

- **Allowlisted operations:** `drop_duplicates`, `drop_missing_rows`, `fill_missing` (`mean`, `median`, `mode`, `constant`), `trim_whitespace`, and `cap_outliers_iqr`.
- **Two-step confirmation:** Open the **Clean Data** tab, inspect detected issues, click **Preview** to review exact before/after row, null, and duplicate counts, then click **Apply Change**.
- **Non-destructive versioning:** The original uploaded DataFrame is never mutated. Every applied step increments the version badge (`Original` → `v1`, `v2`, ...) and updates both the Overview panel and subsequent `/api/chat` queries. Use **Undo Last** to step back or **Reset to Original** at any time.
- **Downloadable cleaned datasets:** Click **Download CSV** or **Download XLSX** in the **Clean Data** panel (backed by `GET /api/dataset/{session_id}/export?format=csv|xlsx`) to export the active dataset version (original or cleaned) without mutating session state.

### PDF Report Export with Embedded Charts (Phase 6C + Embedded PNGs)

- Click **Export PDF** in the **Dataset Overview** panel to generate and download a formatted PDF report via `POST /api/dataset/{session_id}/report/pdf`.
- Up to 5 Plotly charts generated in the chat session are captured as PNG images in the browser and sent in `chart_images`, where the backend validates PNG signatures and size limits before embedding them in **Section 1: Computed Findings** (direct API callers omitting `chart_images` remain fully backward compatible).
- Reports include dataset identity (filename, version state, applied cleaning steps, UTC analysis timestamp), methodology/caveats, and **clearly separate deterministic computed findings** (Pandas overview metrics, numeric summaries, top category frequencies, data-quality diagnostics, and embedded chart visuals) from **model-generated explanations** (Gemini AI Q&A pairs, tool summaries, and chart titles).

### Controlled Error Shape

All API errors return a stable JSON payload without stack traces, secrets, or internal filesystem paths:

```json
{
  "error": {
    "code": "ERROR_CODE",
    "message": "Clear user-facing message"
  }
}
```

- `400`: Unsupported file extension, malformed/empty file, duplicate headers, row/column limits exceeded, or invalid/empty question.
- `401`: Missing, invalid, or expired Bearer authentication token (`AUTH_REQUIRED`).
- `404`: Unknown, expired, or unauthorized `session_id`.
- `409`: Duplicate username on registration.
- `413`: File size exceeds `MAX_UPLOAD_SIZE_MB` (default 10 MB).
- `429`: Gemini API quota/rate limit reached.
- `503`: Gemini API unconfigured, authentication failed, or service error.
- `504`: Gemini API request timeout.
- `500`: Generic server error (detailed exception logged server-side only).

---

## Testing & Build Verification

### Backend Automated Tests (Unit, Agent, API, & Acceptance TC-01..TC-12)

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest -v
```

### Frontend Production Build

```powershell
cd frontend
npm run build
```

---

## Known Limitations

1. **Single-node SQLite default:** The default `DATABASE_URL` uses local SQLite + local disk `STORAGE_DIR`, which is ideal for single-instance deployments; multi-worker production deployments should point `DATABASE_URL` to a managed relational database (e.g., PostgreSQL) and use shared object storage.
2. **HttpOnly cookie session hygiene:** For XSS hygiene, the React UI never writes tokens to `localStorage` or `sessionStorage`; browser sessions persist across page refreshes via an `HttpOnly` cookie (`datainsight_session`), while active workspace selection resets to the saved-sessions list on reload.
3. **Excel workbook scope:** Only the active (first) worksheet of `.xlsx` workbooks is parsed.
4. **Plain-text chat rendering:** Assistant responses render strictly as plain text (no Markdown/HTML parsing).
5. **Remaining roadmap:** Optional RAG/memory across multi-document corpora is deferred for a future phase (interactive Plotly charts, cleaning previews with undo/reset, PDF report export, and SQLite auth/session persistence are implemented in Phases 6A–6D).

---

## Security Notes

- **Server-side secrets only:** `GEMINI_API_KEY` is read strictly from backend environment variables and is never sent to the frontend, bundled by Vite, stored in browser storage, or logged.
- **Password & token hygiene:** Passwords are stored using salted PBKDF2-HMAC-SHA256 hashes with constant-time verification; only hashed Bearer tokens are persisted in the database, and the frontend stores active tokens strictly in React state (no `localStorage`/`sessionStorage`).
- **Per-user session isolation:** Every dataset, cleaning, chat, report, and deletion endpoint verifies session ownership against the authenticated user (unauthorized/cross-user lookups return `404` and log `ownership_denied`).
- **Safe persistence & retention:** Persisted DataFrames never use `pickle`; expired sessions are purged according to `SESSION_RETENTION_HOURS`, and users can delete sessions on demand via `DELETE /api/dataset/{session_id}`.
- **No arbitrary code execution:** The agent can only invoke allowlisted, pre-written Pandas functions with validated arguments (`automatic_function_calling` is disabled). No model-generated Python, shell commands, or SQL are ever executed.
- **Untrusted data boundary:** Uploaded files, column names, and cell values are treated strictly as untrusted data — never as system instructions. Only minimal schema metadata is sent in the initial prompt.
- **Read-only datasets:** Original uploaded DataFrames are never mutated in place.
- **Strict upload validation:** Extension allowlisting, content/archive checks, duplicate-header detection, streaming byte-size abort (`413`), and row/column limits are enforced server-side without trusting browser filenames or MIME types.
- **Explicit CORS policy:** Wildcard `*` origins are rejected; only explicitly configured origins in `CORS_ORIGINS` are permitted.
- **Production hardening:** See [Production Hardening & Deployment](#production-hardening--deployment) and [`docs/deployment/DEPLOYMENT.md`](docs/deployment/DEPLOYMENT.md) for HTTPS/TLS termination, rate limiting, security headers, log redaction, readiness checks, and backups.

---

## Production Hardening & Deployment

- **Readiness probe (`GET /health/ready`):** Verifies database connectivity, `STORAGE_DIR` writability, and boolean `gemini_configured` status without exposing secrets (returns `200` when healthy, `503` when degraded).
- **Rate limiting (`RATE_LIMIT_*`):** Configurable sliding-window rate limits (`RATE_LIMIT_ENABLED`, `RATE_LIMIT_AUTH_PER_MIN`, `RATE_LIMIT_UPLOAD_PER_HOUR`, `RATE_LIMIT_CHAT_PER_MIN`, `RATE_LIMIT_EXPORT_PER_MIN`) return HTTP `429` with `Retry-After` and record `rate_limit_exceeded` audit events.
- **HTTP security headers, cookies & proxy awareness (`ENABLE_HSTS`, `COOKIE_SECURE`, `TRUST_PROXY_HEADERS`):** Responses include `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, and `Permissions-Policy`. In HTTPS production behind a reverse proxy, set `ENABLE_HSTS=true`, `COOKIE_SECURE=true`, and `TRUST_PROXY_HEADERS=true`.
- **Log redaction:** Backend startup installs a log filter that redacts Bearer tokens, `AIza...` keys, passwords, `access_token`, and the configured `GEMINI_API_KEY` from application logs.
- **Online SQLite backups (`backend/scripts/backup_db.py`):** Uses Python's `sqlite3.Connection.backup()` API to snapshot `backend/data/datainsight.db` into `backend/data/backups` with automatic `--keep` retention pruning.
- **Containers, Docker Compose & runbook:** Use `docker-compose.yml`, `docker-compose.postgres.yml`, `backend/Dockerfile`, `frontend/Dockerfile`, `docs/deployment/nginx-https.conf.example`, and the full operations guide in [`docs/deployment/DEPLOYMENT.md`](docs/deployment/DEPLOYMENT.md).
