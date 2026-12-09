/**
 * HTTP client for the DataInsight AI FastAPI backend.
 * No API keys or secrets are ever stored or sent from the browser.
 */

const DEFAULT_API_BASE_URL = 'http://localhost:8000';

export const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || DEFAULT_API_BASE_URL
).replace(/\/+$/, '');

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

export async function uploadDataset(file) {
  const formData = new FormData();
  formData.append('file', file);

  let response;
  try {
    response = await fetch(`${API_BASE_URL}/api/upload`, {
      method: 'POST',
      body: formData,
    });
  } catch {
    throw new ApiError(
      `Unable to reach the backend at ${API_BASE_URL}. Ensure the FastAPI server is running.`,
      { status: 0, code: 'NETWORK_ERROR' }
    );
  }
  return handleResponse(response);
}

export async function fetchDatasetOverview(sessionId) {
  let response;
  try {
    response = await fetch(
      `${API_BASE_URL}/api/dataset/${encodeURIComponent(sessionId)}`,
      {
        method: 'GET',
        headers: { Accept: 'application/json' },
      }
    );
  } catch {
    throw new ApiError(
      `Unable to reach the backend at ${API_BASE_URL}. Ensure the FastAPI server is running.`,
      { status: 0, code: 'NETWORK_ERROR' }
    );
  }
  return handleResponse(response);
}

export async function sendChatQuestion(sessionId, question) {
  let response;
  try {
    response = await fetch(`${API_BASE_URL}/api/chat`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify({
        session_id: sessionId,
        question,
      }),
    });
  } catch {
    throw new ApiError(
      `Unable to reach the backend at ${API_BASE_URL}. Ensure the FastAPI server is running.`,
      { status: 0, code: 'NETWORK_ERROR' }
    );
  }
  return handleResponse(response);
}

async function requestJson(url, options = {}) {
  let response;
  try {
    response = await fetch(url, options);
  } catch {
    throw new ApiError(
      `Unable to reach the backend at ${API_BASE_URL}. Ensure the FastAPI server is running.`,
      { status: 0, code: 'NETWORK_ERROR' }
    );
  }
  return handleResponse(response);
}

function buildCleaningBody(payload = {}) {
  return JSON.stringify({
    operation: payload.operation,
    column: payload.column ?? null,
    strategy: payload.strategy ?? null,
    fill_value: payload.fill_value ?? null,
  });
}

export async function fetchDataQuality(sessionId) {
  return requestJson(
    `${API_BASE_URL}/api/dataset/${encodeURIComponent(sessionId)}/quality`,
    {
      method: 'GET',
      headers: { Accept: 'application/json' },
    }
  );
}

export async function previewCleaning(sessionId, payload) {
  return requestJson(
    `${API_BASE_URL}/api/dataset/${encodeURIComponent(sessionId)}/cleaning/preview`,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: buildCleaningBody(payload),
    }
  );
}

export async function applyCleaning(sessionId, payload) {
  return requestJson(
    `${API_BASE_URL}/api/dataset/${encodeURIComponent(sessionId)}/cleaning/apply`,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: buildCleaningBody(payload),
    }
  );
}

export async function undoCleaning(sessionId) {
  return requestJson(
    `${API_BASE_URL}/api/dataset/${encodeURIComponent(sessionId)}/cleaning/undo`,
    {
      method: 'POST',
      headers: { Accept: 'application/json' },
    }
  );
}

export async function resetDatasetToOriginal(sessionId) {
  return requestJson(
    `${API_BASE_URL}/api/dataset/${encodeURIComponent(sessionId)}/cleaning/reset`,
    {
      method: 'POST',
      headers: { Accept: 'application/json' },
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

export async function exportPdfReport(sessionId, messages = []) {
  let response;
  try {
    response = await fetch(
      `${API_BASE_URL}/api/dataset/${encodeURIComponent(sessionId)}/report/pdf`,
      {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/pdf, application/json',
        },
        body: JSON.stringify({ messages }),
      }
    );
  } catch {
    throw new ApiError(
      `Unable to reach the backend at ${API_BASE_URL}. Ensure the FastAPI server is running.`,
      { status: 0, code: 'NETWORK_ERROR' }
    );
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
