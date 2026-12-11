import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ApiError,
  deleteSession,
  exportPdfReport,
  fetchDatasetOverview,
  listSessions,
  logoutUser,
  sendChatQuestion,
  uploadDataset,
} from './api/client';
import AuthPanel from './components/AuthPanel';
import ChatPanel from './components/ChatPanel';
import CleaningPanel from './components/CleaningPanel';
import DatasetOverview from './components/DatasetOverview';
import UploadPanel from './components/UploadPanel';
import './App.css';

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
  // Auth token & user identity live strictly in React state (never browser storage)
  const [authToken, setAuthToken] = useState(null);
  const [currentUser, setCurrentUser] = useState(null);
  const [authNotice, setAuthNotice] = useState('');
  const [isSigningOut, setIsSigningOut] = useState(false);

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

  const [isUploading, setIsUploading] = useState(false);
  const [isSending, setIsSending] = useState(false);
  const [isExportingPdf, setIsExportingPdf] = useState(false);
  const [uploadError, setUploadError] = useState('');
  const [chatError, setChatError] = useState('');
  const [exportError, setExportError] = useState('');

  // Synchronous in-flight guards prevent duplicate submissions on rapid clicks
  const uploadInFlightRef = useRef(false);
  const chatInFlightRef = useRef(false);
  const exportInFlightRef = useRef(false);
  const sessionActionInFlightRef = useRef(false);
  const signOutInFlightRef = useRef(false);

  const clearWorkspaceState = useCallback(() => {
    setSessionId(null);
    setFilename('');
    setOverview(null);
    setMessages([]);
    setActiveSidebarTab('overview');
    setUploadError('');
    setChatError('');
    setExportError('');
  }, []);

  const handleAuthExpired = useCallback(
    (message) => {
      setAuthToken(null);
      setCurrentUser(null);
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

  const loadSavedSessions = useCallback(
    async (token) => {
      if (!token) return;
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
    if (authToken && !sessionId) {
      loadSavedSessions(authToken);
    }
  }, [authToken, sessionId, loadSavedSessions]);

  const handleAuthSuccess = (payload) => {
    setAuthToken(payload.access_token);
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
      if (tokenToRevoke) {
        await logoutUser(tokenToRevoke);
      }
    } catch {
      // Clear local auth state even if the token already expired on the server
    } finally {
      setAuthToken(null);
      setCurrentUser(null);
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
    if (!authToken || uploadInFlightRef.current) return;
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
    if (!authToken || !session?.session_id || sessionActionInFlightRef.current) {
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
    if (!authToken || !session?.session_id || sessionActionInFlightRef.current) {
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

  const handleSendQuestion = async (questionText) => {
    if (!authToken || !sessionId || chatInFlightRef.current) return;
    chatInFlightRef.current = true;
    setIsSending(true);
    setChatError('');

    const userMsg = {
      id: `user-${Date.now()}`,
      role: 'user',
      content: questionText,
    };
    setMessages((prev) => [...prev, userMsg]);

    try {
      const data = await sendChatQuestion(sessionId, questionText, authToken);
      const assistantMsg = {
        id: `assistant-${Date.now()}`,
        role: 'assistant',
        content: data.answer,
        toolSummary: data.tool_summary || [],
        charts: data.charts || [],
      };
      setMessages((prev) => [...prev, assistantMsg]);
    } catch (err) {
      if (isAuthError(err)) {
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
      setIsSending(false);
      chatInFlightRef.current = false;
    }
  };

  const handleExportPdf = async () => {
    if (!authToken || !sessionId || exportInFlightRef.current || isSending) return;
    exportInFlightRef.current = true;
    setIsExportingPdf(true);
    setExportError('');

    try {
      const reportEntries = buildReportEntries(messages).slice(-50);
      const { blob, filename: reportFilename } = await exportPdfReport(
        sessionId,
        reportEntries,
        authToken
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
        <div className="app-header-brand">
          <h1>DataInsight AI</h1>
          <p className="app-tagline">
            Grounded tabular data analysis powered by Gemini &amp; deterministic Pandas tools
          </p>
        </div>

        {authToken && (
          <div className="header-user">
            <span className="badge user-badge" title="Signed-in account">
              {currentUser?.username || 'Signed in'}
            </span>
            <button
              type="button"
              className="btn btn--secondary btn--sm"
              onClick={handleSignOut}
              disabled={isSigningOut || isUploading || isSending || isExportingPdf}
            >
              {isSigningOut ? 'Signing Out...' : 'Sign Out'}
            </button>
          </div>
        )}
      </header>

      {!authToken ? (
        <main className="app-main app-main--auth">
          <AuthPanel onAuthSuccess={handleAuthSuccess} notice={authNotice} />
        </main>
      ) : (
        <main className="app-main">
          <aside className="sidebar">
            {!sessionId ? (
              <div className="sidebar-stack">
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
                    <h2>Saved Sessions</h2>
                    <button
                      type="button"
                      className="btn btn--secondary btn--sm"
                      onClick={() => loadSavedSessions(authToken)}
                      disabled={isLoadingSessions || isSessionBusy || isUploading}
                    >
                      {isLoadingSessions ? 'Refreshing...' : 'Refresh'}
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
                    <p className="cleaning-muted">
                      No saved sessions yet. Upload a CSV or XLSX file to create one.
                    </p>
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
                                <span
                                  className="saved-session-name"
                                  title={session.filename}
                                >
                                  {session.filename}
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
                                <span>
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
              <div className="sidebar-stack">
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
                    Overview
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
                    Clean Data
                  </button>
                </div>

                {activeSidebarTab === 'overview' ? (
                  <DatasetOverview
                    filename={filename}
                    overview={overview}
                    onReset={handleReset}
                    onExportPdf={handleExportPdf}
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
          </aside>

          <div className="workspace">
            <ChatPanel
              sessionId={sessionId}
              overview={overview}
              messages={messages}
              isSending={isSending}
              error={chatError}
              onSendQuestion={handleSendQuestion}
            />
          </div>
        </main>
      )}
    </div>
  );
}
