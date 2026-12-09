# DataInsight AI

**LLM-powered Data Analyst Agent** built with **Python + FastAPI + Google Gemini API (`google-genai`) + Pandas + React + Vite**.

Upload a CSV or XLSX dataset, inspect its deterministic profile (dimensions, columns, data types, missing values, duplicates), and ask natural-language questions answered using allowlisted Pandas analytics tools. Gemini orchestrates tool selection and explanation; Pandas computes every number deterministically.

---

## Architecture

```
React + Vite UI (Overview, Clean Data, PDF Export, Chat & Plotly Charts)
  └─► FastAPI API (/api/upload, /api/dataset/{session_id}, /api/dataset/{session_id}/quality, /api/dataset/{session_id}/cleaning/*, /api/dataset/{session_id}/report/pdf, /api/chat)
        ├─► Safe CSV/XLSX Loader & Profiler (Pandas / openpyxl)
        ├─► Deterministic Cleaning Engine (preview / apply on copies only)
        ├─► PDF Report Generator (fpdf2: computed findings + model explanations)
        ├─► Versioned In-Memory Session Store (immutable original + bounded undo stack)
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

---

## API Usage (MVP Contract)

| Method & Path | Input | Success Response |
|---|---|---|
| `GET /` | None | `{"status": "ok"}` |
| `POST /api/upload` | `multipart/form-data` (`file`: `.csv` or `.xlsx`) | `{"session_id", "filename", "overview"}` |
| `GET /api/dataset/{session_id}` | Path parameter `session_id` | Dataset overview object (`404` if unknown/expired) |
| `POST /api/chat` | JSON `{"session_id", "question"}` | `{"answer", "tool_summary", "charts"}` |
| `GET /api/dataset/{session_id}/quality` | Path parameter `session_id` | Data-quality report (missing values, duplicates, IQR outliers, inconsistent types) + version state |
| `POST /api/dataset/{session_id}/cleaning/preview` | JSON `{"operation", "column", "strategy", "fill_value"}` | Before/after preview metrics computed on a copy without mutating session state |
| `POST /api/dataset/{session_id}/cleaning/apply` | JSON `{"operation", "column", "strategy", "fill_value"}` | `{"overview", "quality", "message"}` after pushing previous state to undo stack |
| `POST /api/dataset/{session_id}/cleaning/undo` | Path parameter `session_id` | `{"overview", "quality", "message"}` restored to previous version (`400` if already Original) |
| `POST /api/dataset/{session_id}/cleaning/reset` | Path parameter `session_id` | `{"overview", "quality", "message"}` restored to the immutable original dataset |
| `POST /api/dataset/{session_id}/report/pdf` | JSON `{"messages": [{"question", "answer", "tool_summary", "chart_titles"}]}` | `application/pdf` attachment (`Content-Disposition: attachment; filename="..._report.pdf"`) |

### Data Cleaning & Undo/Reset Workflow (Phase 6B)

- **Allowlisted operations:** `drop_duplicates`, `drop_missing_rows`, `fill_missing` (`mean`, `median`, `mode`, `constant`), `trim_whitespace`, and `cap_outliers_iqr`.
- **Two-step confirmation:** Open the **Clean Data** tab, inspect detected issues, click **Preview** to review exact before/after row, null, and duplicate counts, then click **Apply Change**.
- **Non-destructive versioning:** The original uploaded DataFrame is never mutated. Every applied step increments the version badge (`Original` → `v1`, `v2`, ...) and updates both the Overview panel and subsequent `/api/chat` queries. Use **Undo Last** to step back or **Reset to Original** at any time.

### PDF Report Export (Phase 6C)

- Click **Export PDF** in the **Dataset Overview** panel to generate and download a formatted PDF report via `POST /api/dataset/{session_id}/report/pdf`.
- Reports include dataset identity (filename, version state, applied cleaning steps, UTC analysis timestamp), methodology/caveats, and **clearly separate deterministic computed findings** (Pandas overview metrics, numeric summaries, top category frequencies, and data-quality diagnostics) from **model-generated explanations** (Gemini AI Q&A pairs, tool summaries, and chart titles).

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
- `404`: Unknown or expired `session_id`.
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

## Known Limitations (MVP)

1. **Temporary in-memory session store:** Uploaded datasets and session IDs are kept in process memory (`InMemorySessionStore`) and are lost when the backend restarts. This is unsuitable for multi-worker or multi-user production deployments.
2. **Single-user local scope:** Authentication, authorization, and per-user session ownership are not yet implemented in the MVP.
3. **Excel workbook scope:** Only the active (first) worksheet of `.xlsx` workbooks is parsed.
4. **Plain-text chat rendering:** Assistant responses render strictly as plain text (no Markdown/HTML parsing).
5. **Remaining post-MVP roadmap:** Persistent database-backed sessions and optional RAG/memory are deferred for later phases (interactive Plotly charts, cleaning previews with undo/reset, and PDF report export are implemented in Phases 6A, 6B, and 6C).

---

## Security Notes

- **Server-side secrets only:** `GEMINI_API_KEY` is read strictly from backend environment variables and is never sent to the frontend, bundled by Vite, stored in browser storage, or logged.
- **No arbitrary code execution:** The agent can only invoke 4 allowlisted, pre-written Pandas functions with validated arguments (`automatic_function_calling` is disabled). No model-generated Python, shell commands, or SQL are ever executed.
- **Untrusted data boundary:** Uploaded files, column names, and cell values are treated strictly as untrusted data — never as system instructions. Only minimal schema metadata is sent in the initial prompt.
- **Read-only datasets:** Original uploaded DataFrames are never mutated in place.
- **Strict upload validation:** Extension allowlisting, content/archive checks, duplicate-header detection, streaming byte-size abort (`413`), and row/column limits are enforced server-side without trusting browser filenames or MIME types.
- **Explicit CORS policy:** Wildcard `*` origins are rejected; only explicitly configured origins in `CORS_ORIGINS` are permitted.
- **Production readiness:** Before exposing to multiple users, implement authentication, per-user session ownership (a session ID must never act as an authorization credential), persistent isolated storage, rate limiting, HTTPS, and retention/deletion controls.
