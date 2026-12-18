import { useCallback, useEffect, useRef, useState } from 'react';
import Plotly from 'plotly.js-basic-dist-min';
import {
  ApiError,
  deleteSession,
  exportPdfReport,
  fetchCurrentUser,
  fetchDatasetOverview,
  listSessions,
  logoutUser,
  sendChatQuestion,
  uploadDataset,
} from './api/client';
import AuditLogPanel from './components/AuditLogPanel';
import AuthPanel from './components/AuthPanel';
import ChatPanel from './components/ChatPanel';
import CleaningPanel from './components/CleaningPanel';
import DatasetOverview from './components/DatasetOverview';
import UploadPanel from './components/UploadPanel';
import './App.css';

const MAX_REPORT_CHARTS = 5;

async function captureReportChartImages(chatMessages, maxCharts = MAX_REPORT_CHARTS) {
  const candidates = [];
  for (const msg of chatMessages) {
    if (msg?.role !== 'assistant' || !Array.isArray(msg.charts)) continue;
    for (const chart of msg.charts) {
      if (chart && Array.isArray(chart.data) && chart.data.length > 0) {
        candidates.push(chart);
        if (candidates.length >= maxCharts) break;
      }
    }
    if (candidates.length >= maxCharts) break;
  }

  const images = [];
  for (let i = 0; i < candidates.length; i += 1) {
    const chart = candidates[i];
    try {
      const dataUrl = await Plotly.toImage(
        {
          data: chart.data,
          layout: {
            ...(chart.layout || {}),
            autosize: false,
            width: 900,
            height: 480,
          },
        },
        { format: 'png', width: 900, height: 480 }
      );
      if (typeof dataUrl === 'string' && dataUrl.startsWith('data:image/png;base64,')) {
        images.push({
          title: String(chart.title || `Chart ${i + 1}`),
          png_base64: dataUrl,
        });
      }
    } catch {
      // Gracefully skip any chart whose off-screen PNG capture fails
    }
  }
  return images;
}

function buildReportEntries(chatMessages) {
  const entries = [];
  for (let i = 0; i < chatMessages.length; i += 1) {
    const current = chatMessages[i];
    if (current?.role !== 'user') continue;
    const next = chatMessages[i + 1];
    if (next && next.role === 'assistant') {
      entries.push({
        question: current.content || '',
        answer: next.content || '',
        tool_summary: Array.isArray(next.toolSummary) ? next.toolSummary : [],
        chart_titles: Array.isArray(next.charts)
          ? next.charts.map((c) => c?.title).filter(Boolean)
          : [],
      });
      i += 1;
    }
  }
  return entries;
}

function isAuthError(err) {
  return (
    err instanceof ApiError &&
    (err.status === 401 || err.code === 'AUTH_REQUIRED')
  );
}

function formatSessionTimestamp(isoString) {
  if (!isoString) return '';
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export default function App() {
  // Auth token & user identity live strictly in React state (never browser storage);
  // HttpOnly session cookies automatically restore currentUser across page refreshes.
  const [authToken, setAuthToken] = useState(null);
  const [currentUser, setCurrentUser] = useState(null);
  const [isCheckingSession, setIsCheckingSession] = useState(true);
  const [authNotice, setAuthNotice] = useState('');
  const [isSigningOut, setIsSigningOut] = useState(false);
  const [isAuditOpen, setIsAuditOpen] = useState(false);
  const isAuthenticated = Boolean(authToken || currentUser);

  // Saved sessions state
  const [savedSessions, setSavedSessions] = useState([]);
  const [isLoadingSessions, setIsLoadingSessions] = useState(false);
  const [sessionsError, setSessionsError] = useState('');
  const [openingSessionId, setOpeningSessionId] = useState(null);
  const [deletingSessionId, setDeletingSessionId] = useState(null);

  // Active dataset workspace state
  const [sessionId, setSessionId] = useState(null);
  const [filename, setFilename] = useState('');
  const [overview, setOverview] = useState(null);
  const [messages, setMessages] = useState([]);
  const [activeSidebarTab, setActiveSidebarTab] = useState('overview');
  const [isChatOpen, setIsChatOpen] = useState(false);
  const [drawerWidth, setDrawerWidth] = useState(560);
  const [isResizingDrawer, setIsResizingDrawer] = useState(false);

  const [isUploading, setIsUploading] = useState(false);
  const [isSending, setIsSending] = useState(false);
  const [isExportingPdf, setIsExportingPdf] = useState(false);
  const [uploadError, setUploadError] = useState('');
  const [chatError, setChatError] = useState('');
  const [exportError, setExportError] = useState('');

  // Synchronous in-flight guards prevent duplicate submissions on rapid clicks
  const uploadInFlightRef = useRef(false);
  const chatInFlightRef = useRef(false);
  const chatAbortControllerRef = useRef(null);
  const exportInFlightRef = useRef(false);
  const sessionActionInFlightRef = useRef(false);
  const signOutInFlightRef = useRef(false);

  const clearWorkspaceState = useCallback(() => {
    chatAbortControllerRef.current?.abort();
    chatAbortControllerRef.current = null;
    setSessionId(null);
    setFilename('');
    setOverview(null);
    setMessages([]);
    setActiveSidebarTab('overview');
    setIsChatOpen(false);
    setUploadError('');
    setChatError('');
    setExportError('');
  }, []);

  const handleAuthExpired = useCallback(
    (message) => {
      setAuthToken(null);
      setCurrentUser(null);
      setIsAuditOpen(false);
      setSavedSessions([]);
      setSessionsError('');
      setOpeningSessionId(null);
      setDeletingSessionId(null);
      clearWorkspaceState();
      setAuthNotice(
        message ||
          'Your sign-in session has expired or is no longer valid. Please sign in again.'
      );
    },
    [clearWorkspaceState]
  );

  useEffect(() => {
    let cancelled = false;
    const restoreSession = async () => {
      try {
        const user = await fetchCurrentUser();
        if (!cancelled && user) {
          setCurrentUser(user);
        }
      } catch {
        // No active HttpOnly session cookie; show sign-in panel
      } finally {
        if (!cancelled) {
          setIsCheckingSession(false);
        }
      }
    };
    restoreSession();
    return () => {
      cancelled = true;
    };
  }, []);

  const loadSavedSessions = useCallback(
    async (token = null) => {
      setIsLoadingSessions(true);
      setSessionsError('');
      try {
        const data = await listSessions(token);
        setSavedSessions(Array.isArray(data?.sessions) ? data.sessions : []);
      } catch (err) {
        if (isAuthError(err)) {
          handleAuthExpired(err.message);
        } else {
          setSessionsError(
            err instanceof ApiError
              ? err.message
              : 'Unable to load saved sessions.'
          );
        }
      } finally {
        setIsLoadingSessions(false);
      }
    },
    [handleAuthExpired]
  );

  useEffect(() => {
    if (!isChatOpen) return undefined;
    const handleKeyDown = (event) => {
      if (event.key === 'Escape') {
        setIsChatOpen(false);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isChatOpen]);

  useEffect(() => {
    if (isAuthenticated && !sessionId) {
      loadSavedSessions(authToken);
    }
  }, [isAuthenticated, authToken, sessionId, loadSavedSessions]);

  const handleAuthSuccess = (payload) => {
    setAuthToken(payload.access_token || null);
    setCurrentUser(payload.user || null);
    setAuthNotice('');
    setSessionsError('');
    clearWorkspaceState();
  };

  const handleSignOut = async () => {
    if (signOutInFlightRef.current) return;
    signOutInFlightRef.current = true;
    setIsSigningOut(true);

    const tokenToRevoke = authToken;
    try {
      await logoutUser(tokenToRevoke);
    } catch {
      // Clear local auth state even if the session already expired on the server
    } finally {
      setAuthToken(null);
      setCurrentUser(null);
      setIsAuditOpen(false);
      setAuthNotice('');
      setSavedSessions([]);
      setSessionsError('');
      setOpeningSessionId(null);
      setDeletingSessionId(null);
      clearWorkspaceState();
      setIsSigningOut(false);
      signOutInFlightRef.current = false;
    }
  };

  const handleUpload = async (file) => {
    if (!isAuthenticated || uploadInFlightRef.current) return;
    uploadInFlightRef.current = true;
    setIsUploading(true);
    setUploadError('');
    setChatError('');
    setExportError('');

    try {
      const data = await uploadDataset(file, authToken);
      setSessionId(data.session_id);
      setFilename(data.filename);
      setOverview(data.overview);
      setMessages([]);
      setActiveSidebarTab('overview');
    } catch (err) {
      if (isAuthError(err)) {
        handleAuthExpired(err.message);
      } else {
        const msg =
          err instanceof ApiError
            ? err.message
            : 'Unexpected error while uploading the dataset.';
        setUploadError(msg);
      }
    } finally {
      setIsUploading(false);
      uploadInFlightRef.current = false;
    }
  };

  const handleOpenSession = async (session) => {
    if (!isAuthenticated || !session?.session_id || sessionActionInFlightRef.current) {
      return;
    }
    sessionActionInFlightRef.current = true;
    setOpeningSessionId(session.session_id);
    setSessionsError('');
    setUploadError('');
    setChatError('');
    setExportError('');

    try {
      const data = await fetchDatasetOverview(session.session_id, authToken);
      setSessionId(session.session_id);
      setFilename(session.filename);
      setOverview(data);
      setMessages([]);
      setActiveSidebarTab('overview');
    } catch (err) {
      if (isAuthError(err)) {
        handleAuthExpired(err.message);
      } else {
        setSessionsError(
          err instanceof ApiError
            ? err.message
            : 'Unable to open the selected session.'
        );
      }
    } finally {
      setOpeningSessionId(null);
      sessionActionInFlightRef.current = false;
    }
  };

  const handleDeleteSession = async (session) => {
    if (!isAuthenticated || !session?.session_id || sessionActionInFlightRef.current) {
      return;
    }
    sessionActionInFlightRef.current = true;
    setDeletingSessionId(session.session_id);
    setSessionsError('');

    try {
      await deleteSession(session.session_id, authToken);
      setSavedSessions((prev) =>
        prev.filter((item) => item.session_id !== session.session_id)
      );
      await loadSavedSessions(authToken);
    } catch (err) {
      if (isAuthError(err)) {
        handleAuthExpired(err.message);
      } else {
        setSessionsError(
          err instanceof ApiError
            ? err.message
            : 'Unable to delete the selected session.'
        );
      }
    } finally {
      setDeletingSessionId(null);
      sessionActionInFlightRef.current = false;
    }
  };

  const handlePauseChat = useCallback(() => {
    if (chatAbortControllerRef.current) {
      chatAbortControllerRef.current.abort();
      chatAbortControllerRef.current = null;
    }
  }, []);

  const handleDrawerResizeStart = useCallback((event) => {
    event.preventDefault();
    setIsResizingDrawer(true);

    const minWidth = 360;
    const handleMove = (moveEvent) => {
      const maxWidth = Math.min(Math.floor(window.innerWidth * 0.94), 1120);
      const nextWidth = Math.max(
        minWidth,
        Math.min(maxWidth, Math.round(window.innerWidth - moveEvent.clientX))
      );
      setDrawerWidth(nextWidth);
    };

    const handleEnd = () => {
      setIsResizingDrawer(false);
      window.removeEventListener('pointermove', handleMove);
      window.removeEventListener('pointerup', handleEnd);
      window.removeEventListener('pointercancel', handleEnd);
    };

    window.addEventListener('pointermove', handleMove);
    window.addEventListener('pointerup', handleEnd);
    window.addEventListener('pointercancel', handleEnd);
  }, []);

  const handleSendQuestion = async (questionText) => {
    if (!isAuthenticated || !sessionId || chatInFlightRef.current) return;
    chatInFlightRef.current = true;
    setIsSending(true);
    setChatError('');

    const controller = new AbortController();
    chatAbortControllerRef.current = controller;

    const userMsg = {
      id: `user-${Date.now()}`,
      role: 'user',
      content: questionText,
    };
    setMessages((prev) => [...prev, userMsg]);

    try {
      const data = await sendChatQuestion(sessionId, questionText, authToken, {
        signal: controller.signal,
      });
      const assistantMsg = {
        id: `assistant-${Date.now()}`,
        role: 'assistant',
        content: data.answer,
        toolSummary: data.tool_summary || [],
        charts: data.charts || [],
      };
      setMessages((prev) => [...prev, assistantMsg]);
    } catch (err) {
      if (err instanceof ApiError && err.code === 'REQUEST_ABORTED') {
        const pausedMsg = {
          id: `assistant-paused-${Date.now()}`,
          role: 'assistant',
          content: 'Analysis paused. You can adjust your question and send again.',
          toolSummary: [],
          charts: [],
          isPaused: true,
        };
        setMessages((prev) => [...prev, pausedMsg]);
      } else if (isAuthError(err)) {
        handleAuthExpired(err.message);
      } else if (err instanceof ApiError && err.code === 'SESSION_NOT_FOUND') {
        setChatError(
          'Your dataset session expired or was deleted. Please click "New Dataset" and upload or reopen a dataset.'
        );
      } else {
        setChatError(
          err instanceof ApiError
            ? err.message
            : 'Unexpected error while contacting the analysis service.'
        );
      }
    } finally {
      if (chatAbortControllerRef.current === controller) {
        chatAbortControllerRef.current = null;
      }
      setIsSending(false);
      chatInFlightRef.current = false;
    }
  };

  const handleExportPdf = async () => {
    if (!isAuthenticated || !sessionId || exportInFlightRef.current || isSending) return;
    exportInFlightRef.current = true;
    setIsExportingPdf(true);
    setExportError('');

    try {
      const reportEntries = buildReportEntries(messages).slice(-50);
      const chartImages = await captureReportChartImages(messages, MAX_REPORT_CHARTS);
      const { blob, filename: reportFilename } = await exportPdfReport(
        sessionId,
        reportEntries,
        authToken,
        chartImages
      );
      const objectUrl = URL.createObjectURL(blob);
      try {
        const link = document.createElement('a');
        link.href = objectUrl;
        link.download = reportFilename || 'datainsight_report.pdf';
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
      } finally {
        URL.revokeObjectURL(objectUrl);
      }
    } catch (err) {
      if (isAuthError(err)) {
        handleAuthExpired(err.message);
      } else if (err instanceof ApiError && err.code === 'SESSION_NOT_FOUND') {
        setExportError(
          'Your dataset session expired or was deleted. Please click "New Dataset" and upload or reopen a dataset.'
        );
      } else {
        setExportError(
          err instanceof ApiError
            ? err.message
            : 'Unexpected error while exporting the PDF report.'
        );
      }
    } finally {
      setIsExportingPdf(false);
      exportInFlightRef.current = false;
    }
  };

  const handleReset = () => {
    if (isUploading || isSending || isExportingPdf) return;
    clearWorkspaceState();
  };

  const isSessionBusy = Boolean(openingSessionId || deletingSessionId);

  return (
    <div className="app-shell">
      <header className="app-header">
        <div className="app-header-inner">
          <div className="app-header-brand">
            <div className="brand-mark" aria-hidden="true">
              <svg
                width="20"
                height="20"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.1"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <path d="M3 3v18h18" />
                <path d="M7 15l4-4 4 3 5-7" />
              </svg>
            </div>
            <div className="brand-text">
              <h1>DataInsight AI</h1>
              <p className="app-tagline">
                Grounded tabular data analysis powered by Gemini &amp; deterministic Pandas tools
              </p>
            </div>
          </div>

          {isAuthenticated && (
            <div className="header-user">
              <span className="badge user-badge" title="Signed-in account">
                <svg
                  width="14"
                  height="14"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <circle cx="12" cy="8" r="4" />
                  <path d="M4 20c0-4 3.6-6 8-6s8 2 8 6" />
                </svg>
                <span className="user-badge-name">
                  {currentUser?.username || 'Signed in'}
                </span>
              </span>
              {currentUser?.role === 'admin' && (
                <span className="badge admin-role-pill" title="Administrator role">
                  Admin
                </span>
              )}
              <button
                type="button"
                className="btn btn--secondary btn--sm header-activity-btn"
                onClick={() => setIsAuditOpen(true)}
                disabled={isSigningOut}
                aria-label="Open activity and audit logs"
              >
                <svg
                  width="14"
                  height="14"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <polyline points="22 12 18 12 15 21 9 3 6 12 2 12" />
                </svg>
                <span className="header-btn-label">Activity</span>
              </button>
              <button
                type="button"
                className="btn btn--secondary btn--sm btn--signout"
                onClick={handleSignOut}
                disabled={isSigningOut || isUploading || isSending || isExportingPdf}
                aria-label="Sign out"
              >
                <svg
                  width="14"
                  height="14"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
                  <polyline points="16 17 21 12 16 7" />
                  <line x1="21" y1="12" x2="9" y2="12" />
                </svg>
                <span className="header-btn-label">
                  {isSigningOut ? 'Signing Out...' : 'Sign Out'}
                </span>
              </button>
            </div>
          )}
        </div>
      </header>

      {isCheckingSession ? (
        <main className="app-main app-main--auth">
          <section
            className="panel auth-panel"
            aria-label="Restoring session"
            aria-busy="true"
          >
            <p className="cleaning-muted" style={{ textAlign: 'center', margin: '1rem 0' }}>
              Checking session...
            </p>
          </section>
        </main>
      ) : !isAuthenticated ? (
        <main className="app-main app-main--auth">
          <AuthPanel onAuthSuccess={handleAuthSuccess} notice={authNotice} />
        </main>
      ) : (
        <>
          <main className="app-main app-main--single">
            <div className="main-content">
              {!sessionId ? (
                <div className="landing-grid">
                  <UploadPanel
                    onUpload={handleUpload}
                    isUploading={isUploading}
                    error={uploadError}
                  />

                  <section
                    className="panel saved-sessions-panel"
                    aria-label="Saved sessions"
                  >
                    <div className="panel-header">
                      <div className="panel-title-with-icon">
                        <h2>Saved Sessions</h2>
                        {savedSessions.length > 0 && (
                          <span className="count-pill">{savedSessions.length}</span>
                        )}
                      </div>
                      <button
                        type="button"
                        className="btn btn--secondary btn--sm btn--refresh"
                        onClick={() => loadSavedSessions(authToken)}
                        disabled={isLoadingSessions || isSessionBusy || isUploading}
                      >
                        <svg
                          width="13"
                          height="13"
                          viewBox="0 0 24 24"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth="2.1"
                          strokeLinecap="round"
                          strokeLinejoin="round"
                          className={isLoadingSessions ? 'icon-spin' : 'icon-rotate-hover'}
                          aria-hidden="true"
                        >
                          <path d="M21 12a9 9 0 1 1-2.64-6.36" />
                          <polyline points="21 3 21 9 15 9" />
                        </svg>
                        <span>{isLoadingSessions ? 'Refreshing...' : 'Refresh'}</span>
                      </button>
                    </div>

                    {sessionsError && (
                      <div className="alert alert--error sessions-alert" role="alert">
                        {sessionsError}
                      </div>
                    )}

                    {isLoadingSessions && savedSessions.length === 0 ? (
                      <p className="cleaning-muted">Loading saved sessions...</p>
                    ) : savedSessions.length === 0 ? (
                      <div className="empty-state-box">
                        <p className="cleaning-muted">
                          No saved sessions yet. Upload a CSV or XLSX file to create one.
                        </p>
                      </div>
                    ) : (
                      <ul className="saved-sessions-list">
                        {savedSessions.map((session) => {
                          const isOpening = openingSessionId === session.session_id;
                          const isDeleting = deletingSessionId === session.session_id;
                          const versionText =
                            session.version_number > 0
                              ? `v${session.version_number}`
                              : 'Original';
                          const createdLabel = formatSessionTimestamp(
                            session.created_at
                          );

                          return (
                            <li
                              key={session.session_id}
                              className="saved-session-item"
                            >
                              <div className="saved-session-info">
                                <div className="saved-session-header">
                                  <span className="saved-session-title-row">
                                    <svg
                                      width="15"
                                      height="15"
                                      viewBox="0 0 24 24"
                                      fill="none"
                                      stroke="currentColor"
                                      strokeWidth="2"
                                      strokeLinecap="round"
                                      strokeLinejoin="round"
                                      className="saved-session-icon"
                                      aria-hidden="true"
                                    >
                                      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                                      <polyline points="14 2 14 8 20 8" />
                                    </svg>
                                    <span
                                      className="saved-session-name"
                                      title={session.filename}
                                    >
                                      {session.filename}
                                    </span>
                                  </span>
                                  <span
                                    className={`badge ${
                                      session.version_number > 0
                                        ? 'badge--modified'
                                        : 'badge--original'
                                    }`}
                                  >
                                    {versionText}
                                  </span>
                                </div>
                                <div className="saved-session-meta">
                                  <span className="tabular-nums">
                                    {Number(session.row_count || 0).toLocaleString()} rows
                                    {' · '}
                                    {Number(session.column_count || 0).toLocaleString()} cols
                                  </span>
                                  {createdLabel && <span>Saved {createdLabel}</span>}
                                </div>
                              </div>

                              <div className="saved-session-actions">
                                <button
                                  type="button"
                                  className="btn btn--primary btn--sm"
                                  onClick={() => handleOpenSession(session)}
                                  disabled={isSessionBusy || isUploading}
                                >
                                  {isOpening ? 'Opening...' : 'Open'}
                                </button>
                                <button
                                  type="button"
                                  className="btn btn--danger btn--sm"
                                  onClick={() => handleDeleteSession(session)}
                                  disabled={isSessionBusy || isUploading}
                                >
                                  {isDeleting ? 'Deleting...' : 'Delete'}
                                </button>
                              </div>
                            </li>
                          );
                        })}
                      </ul>
                    )}
                  </section>
                </div>
              ) : (
                <div className="workspace-stack">
                  <div className="workspace-toolbar">
                    <div
                      className="sidebar-tabs"
                      role="tablist"
                      aria-label="Dataset workspace tabs"
                    >
                      <button
                        type="button"
                        role="tab"
                        aria-selected={activeSidebarTab === 'overview'}
                        className={`sidebar-tab ${
                          activeSidebarTab === 'overview' ? 'sidebar-tab--active' : ''
                        }`}
                        onClick={() => setActiveSidebarTab('overview')}
                      >
                        Overview &amp; Details
                      </button>
                      <button
                        type="button"
                        role="tab"
                        aria-selected={activeSidebarTab === 'clean'}
                        className={`sidebar-tab ${
                          activeSidebarTab === 'clean' ? 'sidebar-tab--active' : ''
                        }`}
                        onClick={() => setActiveSidebarTab('clean')}
                      >
                        Clean &amp; Export
                      </button>
                    </div>
                  </div>

                  {activeSidebarTab === 'overview' ? (
                    <DatasetOverview
                      filename={filename}
                      overview={overview}
                      onReset={handleReset}
                      onExportPdf={handleExportPdf}
                      onOpenChat={() => setIsChatOpen(true)}
                      isExportingPdf={isExportingPdf}
                      exportError={exportError}
                      disabled={isSending}
                    />
                  ) : (
                    <CleaningPanel
                      sessionId={sessionId}
                      authToken={authToken}
                      onAuthExpired={handleAuthExpired}
                      filename={filename}
                      overview={overview}
                      onOverviewChange={setOverview}
                      disabled={isSending}
                    />
                  )}
                </div>
              )}
            </div>
          </main>

          {/* Always-visible side option button to open the AI Chat Drawer */}
          <button
            type="button"
            className={`chat-side-trigger ${
              isChatOpen ? 'chat-side-trigger--open' : ''
            } ${sessionId ? 'chat-side-trigger--ready' : ''}`}
            onClick={() => setIsChatOpen((prev) => !prev)}
            aria-expanded={isChatOpen}
            aria-controls="ai-chat-drawer"
            aria-label={isChatOpen ? 'Close AI Analyst Chat' : 'Open AI Analyst Chat'}
          >
            <svg
              width="17"
              height="17"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
            </svg>
            <span className="chat-side-trigger-label">Ask AI</span>
            {sessionId && (
              <span className="chat-side-dot" aria-hidden="true" />
            )}
            {messages.length > 0 && (
              <span className="chat-side-count tabular-nums">
                {messages.length}
              </span>
            )}
          </button>

          {/* Slide-over Chat Drawer */}
          {isChatOpen && (
            <div
              className={`chat-drawer-backdrop ${
                isResizingDrawer ? 'chat-drawer-backdrop--resizing' : ''
              }`}
              onClick={(e) => {
                if (e.target === e.currentTarget && !isResizingDrawer) {
                  setIsChatOpen(false);
                }
              }}
            >
              <aside
                id="ai-chat-drawer"
                className={`chat-drawer ${
                  isResizingDrawer ? 'chat-drawer--resizing' : ''
                }`}
                style={{ width: `${drawerWidth}px` }}
                role="dialog"
                aria-modal="true"
                aria-label="Ask DataInsight AI"
              >
                <div
                  className="chat-drawer-resizer"
                  role="separator"
                  aria-orientation="vertical"
                  aria-label="Hold and drag to resize AI chat width"
                  title="Hold and drag to resize (double-click to reset)"
                  onPointerDown={handleDrawerResizeStart}
                  onDoubleClick={() => setDrawerWidth(560)}
                >
                  <span className="chat-drawer-resizer-grip" aria-hidden="true" />
                </div>
                <ChatPanel
                  sessionId={sessionId}
                  overview={overview}
                  messages={messages}
                  isSending={isSending}
                  error={chatError}
                  onSendQuestion={handleSendQuestion}
                  onPause={handlePauseChat}
                  onClose={() => setIsChatOpen(false)}
                />
              </aside>
            </div>
          )}

          <AuditLogPanel
            isOpen={isAuditOpen}
            onClose={() => setIsAuditOpen(false)}
            authToken={authToken}
            currentUser={currentUser}
            onAuthExpired={handleAuthExpired}
          />
        </>
      )}
    </div>
  );
}
