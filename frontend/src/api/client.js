/**
 * HTTP client for the DataInsight AI FastAPI backend.
 * No API keys or secrets are ever stored or sent from the browser.
 */

const DEFAULT_API_BASE_URL = 'http://localhost:8000';

const rawApiBaseUrl = import.meta.env.VITE_API_BASE_URL;
export const API_BASE_URL = (
  rawApiBaseUrl === undefined ? DEFAULT_API_BASE_URL : String(rawApiBaseUrl)
).replace(/\/+$/, '');

function networkErrorMessage() {
  const target = API_BASE_URL || 'the backend server';
  return `Unable to reach the backend at ${target}. Ensure the FastAPI server is running.`;
}

export class ApiError extends Error {
  constructor(message, { status = 0, code = 'API_ERROR' } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

async function parseJsonSafely(response) {
  try {
    return await response.json();
  } catch {
    return null;
  }
}

async function handleResponse(response) {
  const data = await parseJsonSafely(response);
  if (!response.ok) {
    const code = data?.error?.code || `HTTP_${response.status}`;
    const message =
      data?.error?.message ||
      `Request failed with status ${response.status}. Please try again.`;
    throw new ApiError(message, { status: response.status, code });
  }
  return data;
}

function buildHeaders(baseHeaders = {}, token = null) {
  const headers = { ...baseHeaders };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  return headers;
}

async function requestJson(url, options = {}) {
  let response;
  try {
    response = await fetch(url, {
      credentials: 'include',
      ...options,
    });
  } catch (err) {
    if (err?.name === 'AbortError') {
      throw new ApiError('Response paused.', {
        status: 0,
        code: 'REQUEST_ABORTED',
      });
    }
    throw new ApiError(networkErrorMessage(), {
      status: 0,
      code: 'NETWORK_ERROR',
    });
  }
  return handleResponse(response);
}

export async function registerUser(username, password) {
  return requestJson(`${API_BASE_URL}/api/auth/register`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify({ username, password }),
  });
}

export async function loginUser(username, password) {
  return requestJson(`${API_BASE_URL}/api/auth/login`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify({ username, password }),
  });
}

export async function logoutUser(token = null) {
  return requestJson(`${API_BASE_URL}/api/auth/logout`, {
    method: 'POST',
    headers: buildHeaders({ Accept: 'application/json' }, token),
  });
}

export async function fetchCurrentUser(token = null) {
  return requestJson(`${API_BASE_URL}/api/auth/me`, {
    method: 'GET',
    headers: buildHeaders({ Accept: 'application/json' }, token),
  });
}

export async function listSessions(token = null) {
  return requestJson(`${API_BASE_URL}/api/sessions`, {
    method: 'GET',
    headers: buildHeaders({ Accept: 'application/json' }, token),
  });
}

export async function deleteSession(sessionId, token = null) {
  return requestJson(
    `${API_BASE_URL}/api/dataset/${encodeURIComponent(sessionId)}`,
    {
      method: 'DELETE',
      headers: buildHeaders({ Accept: 'application/json' }, token),
    }
  );
}

export async function fetchAuditLogs(token = null) {
  return requestJson(`${API_BASE_URL}/api/audit-logs`, {
    method: 'GET',
    headers: buildHeaders({ Accept: 'application/json' }, token),
  });
}

export async function fetchAdminAuditLogs(token = null, limit = 100) {
  return requestJson(
    `${API_BASE_URL}/api/admin/audit-logs?limit=${encodeURIComponent(limit)}`,
    {
      method: 'GET',
      headers: buildHeaders({ Accept: 'application/json' }, token),
    }
  );
}

export async function fetchAdminUsers(token = null) {
  return requestJson(`${API_BASE_URL}/api/admin/users`, {
    method: 'GET',
    headers: buildHeaders({ Accept: 'application/json' }, token),
  });
}

export async function triggerAdminPurgeExpired(token = null) {
  return requestJson(`${API_BASE_URL}/api/admin/purge-expired`, {
    method: 'POST',
    headers: buildHeaders({ Accept: 'application/json' }, token),
  });
}

export async function uploadDataset(file, token = null) {
  const formData = new FormData();
  formData.append('file', file);

  return requestJson(`${API_BASE_URL}/api/upload`, {
    method: 'POST',
    headers: buildHeaders({ Accept: 'application/json' }, token),
    body: formData,
  });
}

export async function fetchDatasetOverview(sessionId, token = null) {
  return requestJson(
    `${API_BASE_URL}/api/dataset/${encodeURIComponent(sessionId)}`,
    {
      method: 'GET',
      headers: buildHeaders({ Accept: 'application/json' }, token),
    }
  );
}

export async function sendChatQuestion(
  sessionId,
  question,
  token = null,
  { signal } = {}
) {
  return requestJson(`${API_BASE_URL}/api/chat`, {
    method: 'POST',
    headers: buildHeaders(
      {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      token
    ),
    body: JSON.stringify({
      session_id: sessionId,
      question,
    }),
    signal,
  });
}

function buildCleaningBody(payload = {}) {
  return JSON.stringify({
    operation: payload.operation,
    column: payload.column ?? null,
    strategy: payload.strategy ?? null,
    fill_value: payload.fill_value ?? null,
  });
}

export async function fetchDataQuality(sessionId, token = null) {
  return requestJson(
    `${API_BASE_URL}/api/dataset/${encodeURIComponent(sessionId)}/quality`,
    {
      method: 'GET',
      headers: buildHeaders({ Accept: 'application/json' }, token),
    }
  );
}

export async function previewCleaning(sessionId, payload, token = null) {
  return requestJson(
    `${API_BASE_URL}/api/dataset/${encodeURIComponent(sessionId)}/cleaning/preview`,
    {
      method: 'POST',
      headers: buildHeaders(
        {
          'Content-Type': 'application/json',
          Accept: 'application/json',
        },
        token
      ),
      body: buildCleaningBody(payload),
    }
  );
}

export async function applyCleaning(sessionId, payload, token = null) {
  return requestJson(
    `${API_BASE_URL}/api/dataset/${encodeURIComponent(sessionId)}/cleaning/apply`,
    {
      method: 'POST',
      headers: buildHeaders(
        {
          'Content-Type': 'application/json',
          Accept: 'application/json',
        },
        token
      ),
      body: buildCleaningBody(payload),
    }
  );
}

export async function undoCleaning(sessionId, token = null) {
  return requestJson(
    `${API_BASE_URL}/api/dataset/${encodeURIComponent(sessionId)}/cleaning/undo`,
    {
      method: 'POST',
      headers: buildHeaders({ Accept: 'application/json' }, token),
    }
  );
}

export async function resetDatasetToOriginal(sessionId, token = null) {
  return requestJson(
    `${API_BASE_URL}/api/dataset/${encodeURIComponent(sessionId)}/cleaning/reset`,
    {
      method: 'POST',
      headers: buildHeaders({ Accept: 'application/json' }, token),
    }
  );
}

function extractFilenameFromDisposition(headerValue, fallback = 'datainsight_report.pdf') {
  if (!headerValue || typeof headerValue !== 'string') {
    return fallback;
  }
  const quotedMatch = headerValue.match(/filename="([^"]+)"/i);
  const plainMatch = headerValue.match(/filename=([^;\s]+)/i);
  const raw = (quotedMatch?.[1] || plainMatch?.[1] || '').trim();
  const sanitized = raw.replace(/[/\\]/g, '');
  return sanitized || fallback;
}

export async function exportCleanedDataset(
  sessionId,
  format = 'csv',
  token = null
) {
  let response;
  try {
    response = await fetch(
      `${API_BASE_URL}/api/dataset/${encodeURIComponent(
        sessionId
      )}/export?format=${encodeURIComponent(format)}`,
      {
        method: 'GET',
        credentials: 'include',
        headers: buildHeaders(
          {
            Accept:
              'text/csv, application/vnd.openxmlformats-officedocument.spreadsheetml.sheet, application/json',
          },
          token
        ),
      }
    );
  } catch {
    throw new ApiError(networkErrorMessage(), {
      status: 0,
      code: 'NETWORK_ERROR',
    });
  }

  if (!response.ok) {
    const data = await parseJsonSafely(response);
    const code = data?.error?.code || `HTTP_${response.status}`;
    const message =
      data?.error?.message ||
      `Request failed with status ${response.status}. Please try again.`;
    throw new ApiError(message, { status: response.status, code });
  }

  const blob = await response.blob();
  const fallbackExt = format === 'xlsx' ? 'xlsx' : 'csv';
  const filename = extractFilenameFromDisposition(
    response.headers.get('Content-Disposition'),
    `dataset_export.${fallbackExt}`
  );
  return { blob, filename };
}

export async function exportPdfReport(
  sessionId,
  messages = [],
  token = null,
  chartImages = []
) {
  let response;
  try {
    response = await fetch(
      `${API_BASE_URL}/api/dataset/${encodeURIComponent(sessionId)}/report/pdf`,
      {
        method: 'POST',
        credentials: 'include',
        headers: buildHeaders(
          {
            'Content-Type': 'application/json',
            Accept: 'application/pdf, application/json',
          },
          token
        ),
        body: JSON.stringify({
          messages,
          chart_images: Array.isArray(chartImages) ? chartImages : [],
        }),
      }
    );
  } catch {
    throw new ApiError(networkErrorMessage(), {
      status: 0,
      code: 'NETWORK_ERROR',
    });
  }

  if (!response.ok) {
    const data = await parseJsonSafely(response);
    const code = data?.error?.code || `HTTP_${response.status}`;
    const message =
      data?.error?.message ||
      `Request failed with status ${response.status}. Please try again.`;
    throw new ApiError(message, { status: response.status, code });
  }

  const blob = await response.blob();
  const filename = extractFilenameFromDisposition(
    response.headers.get('Content-Disposition'),
    'datainsight_report.pdf'
  );
  return { blob, filename };
}
